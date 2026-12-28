# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/cxx_value_flow.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/cli.py, packages/hypergumbo-core/src/hypergumbo_core/commands/verify_claims.py, packages/hypergumbo-core/src/hypergumbo_core/commands/io_catalogs.py, packages/hypergumbo-core/src/hypergumbo_core/commands/taint_coverage.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/taint.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/verify_claims.py
"""C++ value flow: an IPC read's out-argument to the position that uses it.

Every reported shape has a control beside it that differs in the one thing
that makes it safe, and the reverse: ``UNCHECKED`` bodies must report exactly
the zones named, ``SAFE`` bodies nothing. A body is one function whose text
begins on line 1, so the expected lines can be read off it.
"""
from __future__ import annotations

import itertools
import json
import re
from collections.abc import Sequence
from pathlib import Path

import pytest

from hypergumbo_core import cxx_value_flow
from hypergumbo_core.cli import cmd_verify_claims
from hypergumbo_core.cxx_value_flow import (
    ValueFlowReport,
    analyze_value_flow,
    apply_value_flow,
    arbitrate,
    load_value_flow_rows,
    value_escapes,
    value_findings,
)
from hypergumbo_core.schema import SCHEMA_VERSION
from hypergumbo_core.taint import TaintFlowFinding, overlays_declaring

ROWS = load_value_flow_rows(["gecko_ipc"])[0]
READ = "if (!ReadParam(aReader, &len)) return false;"
COPY, ALLOC = "raw_memory_copy", "allocation_size"
INDEX, PTR = "raw_index", "pointer_arithmetic"


def _symbol(name: str, start: int, end: int, path: str = "a.cpp") -> dict:
    return {
        "id": f"cpp:{path}:{start}-{end}:{name.replace('::', '..')}:function",
        "language": "cpp", "kind": "function", "path": path, "name": name,
        "qualified_name": name, "span": {"start_line": start, "end_line": end},
    }


def _analyze(root: Path, source: str, names: Sequence[str] = ("Read",), edges=()):
    """Functions of ``source`` are the brace blocks starting in column 0."""
    (root / "a.cpp").write_text(source)
    nodes, start = [], None
    for n, line in enumerate(source.splitlines(), 1):
        if start is None and re.match(r"[\w:<>*& ]+\(", line):
            start = n
        if start is not None and line == "}":
            nodes.append(_symbol(names[len(nodes)], start, n))
            start = None
    assert len(nodes) == len(names)
    result = analyze_value_flow(root, nodes, list(edges), ROWS)
    return nodes, result


def _body(*lines: str, params: str = "MessageReader* aReader, char* dst, char* src, bool* aOk") -> str:
    return "\n".join([f"bool Read({params}) {{", "  uint32_t len = 0;", *(f"  {t}" for t in lines), "}", ""])


def _zones(result) -> list[str]:
    return sorted(u.zone for f in result.facts.values() for u in f.uses)


UNCHECKED = {
    "length of memcpy": ([READ, "memcpy(dst, src, len);"], [COPY]),
    "element count of PodCopy": ([READ, "mozilla::PodCopy(dst, src, len);"], [COPY]),
    "std::memmove": ([READ, "std::memmove(dst, src, size_t(len) * 4);"], [COPY]),
    "an address read as an integer": (
        ["uintptr_t p;", "if (!ReadParam(aReader, &p)) return false;",
         "memcpy(dst, reinterpret_cast<void*>(p), 4);"], [COPY]),
    "allocation": ([READ, "void* p = malloc(len * sizeof(int));"], [ALLOC]),
    "calloc count": ([READ, "void* p = calloc(len, 4);"], [ALLOC]),
    "new[]": ([READ, "auto* p = new char[len];"], [ALLOC]),
    "index of a local array": ([READ, "int table[8];", "return table[len];"], [INDEX]),
    "index of a pointer parameter": ([READ, "return dst[len];"], [INDEX]),
    "pointer arithmetic": ([READ, "char* end = dst + len;"], [PTR]),
    "pointer arithmetic, value first": ([READ, "char* end = len + dst;"], [PTR]),
    "pointer advanced": ([READ, "dst += len;"], [PTR]),
    "reader method": (["if (!aReader->ReadUInt32(&len)) return false;",
                       "memcpy(dst, src, len);"], [COPY]),
    "returned by ReadParam<T>": (["auto n = IPC::ReadParam<uint32_t>(aReader);",
                                  "if (!n) return false;", "memcpy(dst, src, *n);"], [COPY]),
    "returned, unwrapped by a call": (["auto n = ReadParam<uint32_t>(aReader);",
                                       "memcpy(dst, src, n.value());"], [COPY]),
    "through a local, a cast and arithmetic": (
        [READ, "size_t n = static_cast<size_t>(len) + 4;", "n <<= 1;", "memcpy(dst, src, n);"],
        [COPY]),
    "through a pointer variable": (["uint32_t* p = &len;", "if (!ReadParam(aReader, p)) return false;",
                                    "memcpy(dst, src, *p);"], [COPY]),
    "non-zero is not a bound": ([READ, "if (len == 0) return true;", "if (!len) return true;",
                                 "memcpy(dst, src, len);"], [COPY]),
    "a lower bound": ([READ, "if (len < 4) return false;", "memcpy(dst, src, len);"], [COPY]),
    "a check that only warns": ([READ, "if (len > 64) { NS_WARNING(\"big\"); }",
                                 "memcpy(dst, src, len);"], [COPY]),
    "a check on one branch only": ([READ, "if (src) { if (len > 64) return false; }",
                                    "memcpy(dst, src, len);"], [COPY]),
    "a debug-only assertion": ([READ, "MOZ_ASSERT(len <= 64);", "memcpy(dst, src, len);"], [COPY]),
    "an assertion of pre-release builds": (
        [READ, "MOZ_DIAGNOSTIC_ASSERT(len <= 64);", "memcpy(dst, src, len);"], [COPY]),
    "a 16-bit length into a smaller array": (
        ["char out[256]; uint16_t n;", "if (!ReadParam(aReader, &n)) return false;",
         "memcpy(out, src, n);"], [COPY]),
    "a narrow length into a buffer of unknown size": (
        ["uint8_t n;", "if (!ReadParam(aReader, &n)) return false;", "memcpy(dst, src, n);"], [COPY]),
    "a byte index into an array of 255": (
        ["int table[0xFF]; uint8_t i;", "if (!ReadParam(aReader, &i)) return false;",
         "return table[i];"], [INDEX]),
    "a scaled byte index": (
        ["int table[256]; uint8_t i;", "if (!ReadParam(aReader, &i)) return false;",
         "return table[i * 4 + 1];"], [INDEX]),
    "an array of counted elements": (
        ["uint16_t out[256]; uint16_t n;", "if (!ReadParam(aReader, &n)) return false;",
         "PodCopy(out, src, n);"], [COPY]),
    "an array initialised with its elements": (
        ["int table[] = {1, /* two */ 2}; uint8_t i;", "if (!ReadParam(aReader, &i)) return false;",
         "return table[i];"], [INDEX]),
    "a signed narrow size": (
        ["int8_t n;", "if (!ReadParam(aReader, &n)) return false;", "void* p = malloc(n);"], [ALLOC]),
    "an array whose extent is no literal": (
        ["int table[kCount]; uint8_t i;", "if (!ReadParam(aReader, &i)) return false;",
         "return table[i];"], [INDEX]),
    "a table of two dimensions, the first too small": (
        ["int table[4][256]; uint8_t i;", "if (!ReadParam(aReader, &i)) return false;",
         "return table[i][0];"], [INDEX]),
    "an array sized by its string": (
        ["char s[] = \"abc\"; uint8_t i;", "if (!ReadParam(aReader, &i)) return false;",
         "return s[i];"], [INDEX]),
    "an array of binary size": (
        ["char s[0b100]; uint8_t i;", "if (!ReadParam(aReader, &i)) return false;",
         "return s[i];"], [INDEX]),
    "a check of the name's shadow": (
        [READ, "{ uint32_t len = 4; if (len > 64) return false; }", "memcpy(dst, src, len);"], [COPY]),
    "the loop counter is bounded, the value is not": (
        [READ, "for (uint32_t i = 0; i < len; ++i) { Use(i); }", "memcpy(dst, src, len);"], [COPY]),
    "checked, then read again": ([READ, "if (len > 64) return false;", READ,
                                  "memcpy(dst, src, len);"], [COPY]),
    "a check in the wrong arm of &&": ([READ, "if (src && len > 64) return false;",
                                        "memcpy(dst, src, len);"], [COPY]),
    "a check under #ifdef": ([READ, "#ifdef DEBUG", "if (len > 64) return false;", "#endif",
                              "memcpy(dst, src, len);"], [COPY]),
    "either arm of ?:": ([READ, "memcpy(dst, src, src ? len : 4);"], [COPY]),
    "inside a lambda that reads": (["auto f = [&](int x) {", READ, "memcpy(dst, src, len);",
                                    "return true; };", "return f(1);"], [COPY]),
    "in a loop, a switch, a try and a do": (
        ["while (more()) {", READ, "switch (kind) { case 1: memcpy(dst, src, len); break;",
         "default: continue; }", "}", "do { " + READ + " } while (src);",
         "try { dst[len] = 0; } catch (...) { throw; }"], [INDEX, COPY]),
    "a loop carries it round": (
        ["uint32_t n = 0;", "for (;;) { memcpy(dst, src, n);", READ, "n = len;",
         "if (src) { break; } }"], [COPY]),
    "a range loop": (["for (auto& c : chunks) { memcpy(dst, src, len);", READ, "}"], [COPY]),
    "a nested name does not hide it": ([READ, "{ uint32_t len2 = 4; Use(len2); }",
                                        "memcpy(dst, src, len);"], [COPY]),
    "an unrelated min": ([READ, "memcpy(dst, src, std::min(len, len));"], [COPY]),
    "a C cast and a macro": (
        [READ, "/* why */ typedef int T;", "memcpy((dst), src, MOZ_LIKELY((size_t)len));"], [COPY]),
    "read through a cast of the argument": (
        ["if (!ReadParam(aReader, (uint32_t*)(&len))) return false;", "memcpy(dst, src, len);"],
        [COPY]),
    "read through static_cast": (
        ["if (!ReadParam(aReader, static_cast<uint32_t*>(&len))) return false;",
         "memcpy(dst, src, len);"], [COPY]),
    "an #else": ([READ, "#if A", "Use(1);", "#else", "memcpy(dst, src, len);", "#endif"], [COPY]),
    "an outer loop variable and parentheses": (
        ["uint32_t i;", "for (i = 0; i < 4; i++) { ReadParam(aReader, &(len)); }",
         "memcpy(dst, src, (len));"], [COPY]),
    "GNU ?:": ([READ, "memcpy(dst, src, len ?: 4);"], [COPY]),
    "a declaration behind a macro": (
        [READ, "void PRIV(Set)(char* a, size_t b);", "memcpy(dst, src, len);"], [COPY]),
    "comma and unary": ([READ, "memcpy(dst, src, (Use(1), +len));"], [COPY]),
    "a braced initializer": ([READ, "size_t n{len};", "memcpy(dst, src, uint64_t{n});"], [COPY]),
    "if with an initializer": (["if (uint32_t n = 0; ReadParam(aReader, &n)) memcpy(dst, src, n);"],
                               [COPY]),
    "an implicit method of the reader": (
        ["if (!ReadUInt32(&len)) return false;", "memcpy(dst, src, len);"], [COPY]),
}


@pytest.mark.parametrize("name", UNCHECKED)
def test_an_unchecked_value_is_reported(tmp_path: Path, name: str) -> None:
    lines, zones = UNCHECKED[name]
    owner = "Pickle::Read" if "implicit" in name else "Read"
    _, result = _analyze(tmp_path, _body(*lines), [owner])
    assert [f.uncovered for f in result.facts.values()] in (
        [""], ["a read inside a lambda"])
    assert _zones(result) == sorted(zones)


SAFE = {
    # Not declared an integer: what reads the struct may have validated it.
    "a field of a struct": ["Params p;", "if (!ReadParam(aReader, &p)) return false;",
                            "memcpy(dst, src, p.mLength); void* q = malloc(p.mLength);",
                            "char* end = dst + p.mLength;"],
    "into a field, through the out-parameter": [
        "if (!ReadParam(aReader, &aResult->mLen)) return false;",
        "aResult->mBuf = malloc(aResult->mLen);"],
    "an enumerator as a size": ["Kind k;", "if (!ReadParam(aReader, &k)) return false;",
                                "void* p = malloc(static_cast<size_t>(k));"],
    "a byte index into an array of 256": [
        "int table[256]; uint8_t i;", "if (!ReadParam(aReader, &i)) return false;", "return table[i];"],
    "a byte index into a table of two dimensions": [
        "int table[256][4]; uint8_t i;", "if (!ReadParam(aReader, &i)) return false;",
        "return table[i][0];"],
    "a byte length into rows that hold it": [
        "char rows[16][64]; uint8_t n;", "if (!ReadParam(aReader, &n)) return false;",
        "memcpy(rows, src, n);"],
    "an index cast to a byte": [READ, "int table[256];", "return table[static_cast<uint8_t>(len)];"],
    "an index cast to a byte, C style": [READ, "int table[256];", "return table[(uint8_t)(len)];"],
    "an index built as a byte": [READ, "int table[256];", "return table[uint8_t(len)];"],
    "a narrow allocation": ["uint16_t n;", "if (!ReadParam(aReader, &n)) return false;",
                            "void* p = malloc(n); auto* q = new char[n * 4 + 1];"],
    "a narrow allocation, through a variable": [
        "uint16_t n;", "if (!ReadParam(aReader, &n)) return false;", "size_t m = n;",
        "void* p = malloc(m);"],
    "a 16-bit length into a buffer that holds it": [
        "char out[65536]; uint16_t n;", "if (!ReadParam(aReader, &n)) return false;",
        "memcpy(out, src, n);"],
    "a byte length into an array of wide elements": [
        "uint32_t out[0x40]; uint8_t n;", "if (!ReadParam(aReader, &n)) return false;",
        "memcpy(out, src, n);"],
    "a byte offset into an array of 256": [
        "char out[256]; uint8_t n;", "if (!ReadParam(aReader, &n)) return false;", "char* e = out + n;"],
    "a narrow value returned by the read": [
        "int table[256];", "auto i = ReadParam<uint8_t>(aReader);", "return table[*i];"],
    "read after the copy": ["memcpy(dst, src, len);", READ],
    "upper bound rejects": [READ, "if (len > 64) return false;", "memcpy(dst, src, len);"],
    "upper bound rejects, reversed": [READ, "if (64 < len) { return false; }", "memcpy(dst, src, len);"],
    "bound in the read's own condition": [
        "if (!ReadParam(aReader, &len) || len > 64) return false;", "memcpy(dst, src, len);"],
    "bound guards the use": [READ, "if (len <= 64) { memcpy(dst, src, len); }"],
    "bound guards the index": [READ, "int table[8];", "return len < 8 && table[len];"],
    "equality": [READ, "if (len != Expected()) return false;", "memcpy(dst, src, len);"],
    "known values": [READ, "switch (len) { case 4: memcpy(dst, src, len); }"],
    "release assertion": [READ, "MOZ_RELEASE_ASSERT(len <= 64);", "memcpy(dst, src, len);"],
    "returning macro": [READ, "NS_ENSURE_TRUE(len <= 64, false);", "memcpy(dst, src, len);"],
    "wrapped condition": [READ, "if (NS_WARN_IF(len > 64)) return false;", "memcpy(dst, src, len);"],
    "crash, not return": [READ, "if (len > 64) { MOZ_CRASH(\"big\"); }", "memcpy(dst, src, len);"],
    "named predicate": [READ, "if (!IsLegalValue(len)) return false;", "memcpy(dst, src, len);"],
    "the reader's own predicate": [
        READ, "if (!aReader->HasBytesAvailable(aReader, len)) return false;", "memcpy(dst, src, len);"],
    "predicate kept in a bool": [READ, "bool ok = len <= 64;", "if (!ok) return false;",
                                 "memcpy(dst, src, len);"],
    "validating statement": [READ, "ValidateLength(len);", "memcpy(dst, src, len);"],
    "bounded in place": [READ, "Fix(&len);", "memcpy(dst, src, len);"],
    "min": [READ, "memcpy(dst, src, std::min<size_t>(len, 64));"],
    "clamped by ?:": [READ, "memcpy(dst, src, len > 64 ? 64 : len);"],
    "clamped by assignment": [READ, "if (len > 64) { len = 64; }", "memcpy(dst, src, len);"],
    "a loop that ends below a fixed bound": [
        READ, "while (len > 64) { Use(dst); len -= 64; }", "memcpy(dst, src, len);"],
    "an else arm that bounds": [
        READ, "if (len <= 64) { Use(dst); } else { len = 64; }", "memcpy(dst, src, len);"],
    "a declaration as the condition": [
        READ, "if (void* p = Find(dst)) { return false; }", "if (len > 64) return false;",
        "memcpy(dst, src, len);"],
    "a most vexing parse": [READ, "Table t(len);", "dst[len] = 0;"],
    "a container built in an expression": [READ, "Keep(Table{len});", "dst[len] = 0;"],
    "a conversion helper of two arguments": [READ, "memcpy(dst, src, bit_cast(len, 4));"],
    "pointers no name follows": [READ, "Make(dst)->mLen = 3;", "memcpy(dst, Make(dst)->mBuf, 4);"],
    "a structured binding": [READ, "auto [a, b] = Split(len);", "memcpy(dst, src, a);"],
    "a braced argument": [READ, "Keep({len});", "memcpy(dst, src, 4);"],
    "a comment among the cases": [
        READ, "switch (len) { /* why */ case 4: memcpy(dst, src, len); }"],
    "a use only a debug build has": [READ, "DCHECK_EQ(0, dst[len]);"],
    "modulo": [READ, "return dst[len % 64];"],
    "masked in place": [READ, "len &= 63;", "return dst[len];"],
    "CheckedInt": [READ, "CheckedInt<size_t> n(len);", "n *= 4;", "if (!n.isValid()) return false;",
                   "memcpy(dst, src, n.value());", "memcpy(dst, src, len);"],
    "CheckedInt assigned": [READ, "CheckedUint32 n;", "n = len;", "memcpy(dst, src, n.value());"],
    "CheckedInt literal": [READ, "auto n = CheckedUint32{len} + 4;",
                           "if (!n.isValid() || n.value() > 64) return false;", "memcpy(dst, src, len);"],
    "bound on what was computed from it": [READ, "size_t total = len * 4;", "if (total > 64) return false;",
                                           "memcpy(dst, src, len);"],
    "bound on a function of it": [READ, "size_t need = RoundedUp(len);",
                                  "if (Space(dst) != need) return false;", "memcpy(dst, src, len);"],
    "size of, not value of": [READ, "memcpy(dst, &len, sizeof(len));"],
    "destination is the variable": [READ, "memcpy(&len, src, 4);"],
    "a buffer sized by the value": [READ, "nsCString s;", "s.SetLength(len);", "memcpy(s.Data(), src, len);"],
    "a buffer sized by what was computed from it": [
        READ, "char* p = (char*)malloc(Needed(len));", "memcpy(p, src, len);"],
    "a buffer constructed from it": [READ, "std::vector<char> v(len);", "memcpy(v.data(), src, len);"],
    "checked container index": [READ, "nsTArray<int> table;", "return table[len];"],
    "index of a member of unknown type": [READ, "return mTable[len];"],
    "an enumerator as an index": ["Kind k;", "if (!ReadParam(aReader, &k)) return false;",
                                  "return dst[static_cast<size_t>(k)];"],
    "a bool": ["bool b;", "if (!ReadParam(aReader, &b)) return false;", "memcpy(dst, src, b);"],
    "overwritten": [READ, "len = 4;", "memcpy(dst, src, len);"],
    "a shadowing name": ["{ uint32_t len;", READ, "}", "memcpy(dst, src, len);"],
    "handed to a lambda": [READ, "auto f = [&] { Check(len); };", "memcpy(dst, src, len);"],
    "an ordinary call's result": [READ, "memcpy(dst, src, Lookup(len));"],
    "a comparison's result": [READ, "memcpy(dst, src, len > 3);"],
    "an element no name follows": ["if (!ReadParam(aReader, &v[len])) return false;",
                                   "memcpy(dst, src, v[0]);"],
    "another class's ReadUInt32": ["Other other;", "other.ReadUInt32(&len);", "memcpy(dst, src, len);"],
    "an implicit method of another class": ["ReadUInt32(&len);", "memcpy(dst, src, len);", READ],
}


@pytest.mark.parametrize("name", SAFE)
def test_a_checked_or_unrelated_value_is_not(tmp_path: Path, name: str) -> None:
    """Each body holds a read and a use the walk covers; nothing is reported."""
    _, result = _analyze(tmp_path, _body(*SAFE[name]))
    assert [f.uncovered for f in result.facts.values()] in ([""], [])
    if "another class" not in name:
        assert len(result.facts) == 1
    assert _zones(result) == []


def test_a_use_names_its_own_lines(tmp_path: Path) -> None:
    nodes, result = _analyze(tmp_path, _body(READ, "", "memcpy(dst, src, len);"))
    (finding,) = value_findings(result)
    assert finding.value_route == (
        "read at a.cpp:3 ReadParam(aReader, &len)",
        "used as length at a.cpp:5 memcpy(dst, src, len)",
    )
    assert finding.source_symbol == finding.sink_symbol == nodes[0]["id"]
    assert finding.path == [nodes[0]["id"]]
    assert (finding.confidence, finding.analysis_method) == ("followed", "cxx_value_flow")
    assert finding.walk_verdict == ""
    assert finding.source_primitives == ("chrome/common/ipc_message_utils.ReadParam",)
    assert finding.to_dict()["value_route"] == list(finding.value_route)


def test_a_table_at_file_scope_is_a_raw_array(tmp_path: Path) -> None:
    table = "namespace ns {\nstatic const char* const kNames[] = {\"a\"};\nstd::array<int, 4> kOk;\n}\n"
    _, raw = _analyze(tmp_path, table + _body(READ, "return kNames[len];"))
    assert _zones(raw) == [INDEX]
    _, checked = _analyze(tmp_path, table + _body(READ, "return kOk[len];"))
    assert _zones(checked) == []


def test_an_extent_may_be_a_constant_of_the_file(tmp_path: Path) -> None:
    """A byte cannot pass 256 elements; it can pass 255."""
    read = ["uint8_t i;", "if (!ReadParam(aReader, &i)) return false;", "return kTable[i];"]
    for size, zones in ((256, []), (255, [INDEX])):
        scope = (f"static int kTable[kSize];\nstatic const size_t kSize = {size};\n"
                 "static const size_t kOther = kSize * 2;\nstatic const int kUnset;\n")
        _, result = _analyze(tmp_path, scope + _body(*read))
        assert _zones(result) == zones
    _, clamped = _analyze(tmp_path, "constexpr int kOne = 1;\n" + _body(
        "int wide[256]; uint8_t i;", "if (!ReadParam(aReader, &i)) return false;",
        "return wide[i + kElsewhere] + wide[i + 0] + wide[i + kOne];"))
    assert [u.text for f in clamped.facts.values() for u in f.uses] == ["wide[i + kOne]"]


# -- callees ----------------------------------------------------------------

_CALLEE = """void Fill(char* out, size_t n) {
  memcpy(out, kZero, n);
}
"""


def _call(caller: dict, callee: dict, line: int, **meta) -> dict:
    return {"src": caller["id"], "dst": callee["id"], "type": "calls", "line": line,
            "is_resolved": True, "meta": meta}


def _with_callee(root: Path, callee: str, *lines: str, names=("Fill", "Read"), **meta):
    source = callee + _body(*lines)
    at = next(n for n, text in enumerate(source.splitlines(), 1) if text.startswith("  Fill(dst"))
    nodes, _ = _analyze(root, source, list(names))
    return _analyze(root, source, list(names), [_call(nodes[-1], nodes[0], at, **meta)])


def test_a_value_is_followed_into_a_resolved_callee(tmp_path: Path) -> None:
    nodes, result = _with_callee(tmp_path, _CALLEE, READ, "Fill(dst, len);")
    (finding,) = value_findings(result)
    assert finding.value_route == (
        "read at a.cpp:6 ReadParam(aReader, &len)",
        "passed at a.cpp:7",
        "used as length at a.cpp:2 memcpy(out, kZero, n)",
    )
    assert finding.path == [nodes[1]["id"], nodes[0]["id"]]


@pytest.mark.parametrize(("callee", "lines", "meta"), [
    pytest.param(_CALLEE.replace("  memcpy", "  if (n > 8) return;\n  memcpy"),
                 [READ, "Fill(dst, len);"], {}, id="the callee checks"),
    pytest.param(_CALLEE, [READ, "if (len > 8) return false;", "Fill(dst, len);"], {},
                 id="the caller checks"),
    pytest.param(_CALLEE, [READ, "nsCString s;", "s.SetLength(len);", "Fill(dst, len);"], {},
                 id="the caller sized the buffer"),
    pytest.param(_CALLEE, [READ, "Fill(dst, len);"], {"resolution_quality": "recovery"},
                 id="the call was bound by a guess"),
    pytest.param(_CALLEE.replace("size_t n", "size_t n, int"), [READ, "Fill(dst, len);"], {},
                 id="another arity"),
    pytest.param(_CALLEE.replace("size_t n", "CheckedInt<size_t> n"), [READ, "Fill(dst, len);"], {},
                 id="a CheckedInt parameter"),
    pytest.param(_CALLEE.replace("  memcpy", "  goto out;\n  memcpy"), [READ, "Fill(dst, len);"], {},
                 id="a callee with a goto"),
    pytest.param(_CALLEE, ["Kind k;", "if (!ReadParam(aReader, &k)) return false;", "Fill(dst, k);"],
                 {}, id="not an integer in the caller"),
    pytest.param(_CALLEE.replace("memcpy(out, kZero, n)", "mBuf = malloc(n)"),
                 ["uint8_t b;", "if (!ReadParam(aReader, &b)) return false;", "Fill(dst, b);"], {},
                 id="a byte, to a callee that allocates"),
    pytest.param("void Fill(char* out, size_t n) {\n  char all[256];\n  memcpy(all, kZero, n);\n}\n",
                 ["uint8_t b;", "if (!ReadParam(aReader, &b)) return false;", "Fill(dst, b);"], {},
                 id="a byte, to a callee with room for it"),
])
def test_a_callee_that_is_safe_or_unsure_reports_nothing(
    tmp_path: Path, callee: str, lines: list[str], meta: dict,
) -> None:
    _, result = _with_callee(tmp_path, callee, *lines, **meta)
    assert len(result.facts) == 1
    assert _zones(result) == []


_LIMIT = "void Fill(char* out, {param}) {{\n{body}}}\n"


@pytest.mark.parametrize(("param", "body", "lines", "zones"), [
    pytest.param("size_t n", "  if (n > 8) MOZ_CRASH();\n", ["Fill(dst, len);"], [],
                 id="crashes when too large"),
    pytest.param("size_t n", "  if (!out) { NS_ENSURE_TRUE_VOID(n < 8); return; }\n  MOZ_RELEASE_ASSERT(n < 8);\n",
                 ["Fill(dst, len);"], [COPY], id="one way out through a returning macro"),
    pytest.param("size_t n", "  if (!out) return;\n  if (n > 8) MOZ_CRASH();\n", ["Fill(dst, len);"],
                 [COPY], id="checks on one way out only"),
    pytest.param("size_t n", "  if (n > 8) Log(n);\n", ["Fill(dst, len);"], [COPY], id="only logs"),
    pytest.param("size_t& n", "  Elsewhere(n);\n", ["Fill(dst, len);"], [], id="may change it"),
    pytest.param("const size_t& n", "  Elsewhere(n);\n", ["Fill(dst, len);"], [COPY],
                 id="cannot change it"),
    pytest.param("size_t n", "  return n <= 8;\n", ["if (!Fill(dst, len)) return false;"], [],
                 id="its answer is the check"),
    pytest.param("size_t n", "  return n <= 8;\n", ["bool ok = true;", "ok = Fill(dst, len);",
                                                  "if (!ok) return false;"], [],
                 id="its answer, kept"),
])
def test_a_check_made_by_the_callee_counts_in_the_caller(
    tmp_path: Path, param: str, body: str, lines: list[str], zones: list[str],
) -> None:
    callee = _LIMIT.format(param=param, body=body)
    source = callee + _body(READ, *lines, "memcpy(dst, src, len);")
    at = next(n for n, t in enumerate(source.splitlines(), 1) if "Fill(dst" in t)
    nodes, _ = _analyze(tmp_path, source, ["Fill", "Read"])
    _, result = _analyze(tmp_path, source, ["Fill", "Read"], [_call(nodes[1], nodes[0], at)])
    assert _zones(result) == zones


def test_two_candidates_one_of_which_may_change_it(tmp_path: Path) -> None:
    """Overloads the map could not tell apart: no body is followed, and the
    value is not called unchecked after a call that may have bounded it."""
    for second, zones in (("size_t&", []), ("size_t", [COPY])):
        source = (
            "void Fill(char* out, size_t n) {\n  mLength = n;\n}\n"
            f"void Fill(char* out, {second} n) {{\n  mOther = n;\n}}\n"
            + _body(READ, "Fill(dst, len);", "memcpy(dst, src, len);"))
        names = ["Fill", "Fill", "Read"]
        nodes, _ = _analyze(tmp_path, source, names)
        _, result = _analyze(tmp_path, source, names, [
            _call(nodes[2], nodes[0], 10), _call(nodes[2], nodes[1], 10)])
        assert _zones(result) == zones


def test_a_value_a_callee_keeps_has_left(tmp_path: Path) -> None:
    """``Fill`` stores it in a member: nobody looked where it goes next."""
    kept = _CALLEE.replace("  memcpy(out, kZero, n);", "  mLength = n;")
    dropped = _CALLEE.replace("  memcpy(out, kZero, n);", "  if (n == 0) return;")
    for callee, leaves in ((kept, 1), (dropped, 0)):
        _, result = _with_callee(tmp_path, callee, READ, "Fill(dst, len);")
        assert len(result.facts) == 1 and _zones(result) == []
        assert len(value_escapes(result)) == leaves


def test_recursion_and_depth_end(tmp_path: Path) -> None:
    loop = "void Fill(char* out, size_t n) {\n  Fill(out, n);\n  memcpy(out, kZero, n);\n}\n"
    source = loop + _body(READ, "Fill(dst, len);")
    nodes, _ = _analyze(tmp_path, source, ["Fill", "Read"])
    _, result = _analyze(tmp_path, source, ["Fill", "Read"], [
        _call(nodes[1], nodes[0], 8), _call(nodes[0], nodes[0], 2)])
    (finding,) = value_findings(result)  # one place, by its shortest route
    assert finding.path == [nodes[1]["id"], nodes[0]["id"]]


def test_a_param_traits_typedef_names_the_callee(tmp_path: Path) -> None:
    """``typedef ns::Parcel paramType;`` then
    ``aResult->Allocate(n)``: no resolver followed the typedef, and the map
    holds exactly one ``Parcel::Allocate``."""
    (tmp_path / "Parcel.h").write_text(
        "bool Allocate(size_t n) {\n  mData = malloc(n);\n  return true;\n}\n")
    source = (
        "template <> struct ParamTraits<Parcel> {{\n  {alias}\n"
        "  static bool Read(MessageReader* aReader, paramType* aResult) {{\n"
        "    uint32_t len;\n    {read}\n    return aResult->Allocate(len);\n  }}\n}};\n")
    nodes = [_symbol("ns::Parcel::Allocate", 1, 4, "Parcel.h"), _symbol("Read", 3, 7)]
    for alias, expected in (
        ("typedef ns::Parcel paramType;", [ALLOC]),
        ("using paramType = ns::Parcel;", [ALLOC]),
        ("typedef ns::Other paramType;", []),
        ("int mUnrelated;", []),
    ):
        (tmp_path / "a.cpp").write_text(source.format(alias=alias, read=READ))
        result = analyze_value_flow(tmp_path, nodes, [], ROWS)
        assert _zones(result) == expected, alias


# -- what was not walked ----------------------------------------------------


@pytest.mark.parametrize(("lines", "why"), [
    ([READ, "goto out;", "out:", "memcpy(dst, src, len);"], "goto"),
    ([READ, "len = = 3;", "memcpy(dst, src, len);"], "a parse error"),
])
def test_an_unwalked_function_says_so(tmp_path: Path, lines: list[str], why: str) -> None:
    _, result = _analyze(tmp_path, _body(*lines))
    assert [f.uncovered for f in result.facts.values()] == [why]
    assert value_findings(result) == []  # nor what was found before it gave up
    (escape,) = [e for e in value_escapes(result) if e.construct == "unwalked_function"]
    assert (escape.source, escape.site_line) == (f"not walked: {why}", 3)


@pytest.mark.parametrize(("lines", "leaves"), [
    (["if (!ReadParam(aReader, aOut)) return false;"], True),
    (["if (!ReadParam(aReader, &mLen)) return false;"], True),
    (["if (!ReadParam(aReader, &len)) return false;", "mCount = len;"], True),
    (["if (!ReadParam(aReader, &len)) return false;", "aOut[0] = len;"], True),
    (["if (!ReadParam(aReader, &len)) return false;", "return len;"], True),
    (["if (!ReadParam(aReader, &len)) return false;", "Elsewhere(len);"], True),
    (["if (!ReadParam(aReader, &len)) return false;", "*aOut = new Table(len);"], True),
    (["if (!ReadParam(aReader, &len)) return false;", "*aOut = Table{len};"], True),
    ([READ, "len = 0;"], False),
])
def test_a_value_that_leaves_withholds_a_clean_verdict(
    tmp_path: Path, lines: list[str], leaves: bool,
) -> None:
    _, result = _analyze(tmp_path, _body(*lines))
    assert len(result.facts) == 1 and _zones(result) == []
    assert [e.construct for e in value_escapes(result)] == ["value_leaves_function"] * leaves


def test_an_expression_past_pythons_stack_is_not_walked(tmp_path: Path) -> None:
    deep = "(" * 3000 + "len" + ")" * 3000
    _, result = _analyze(tmp_path, _body(READ, f"memcpy(dst, src, {deep});"))
    assert [f.uncovered for f in result.facts.values()] == ["nested too deeply"]
    assert [f.unread_lines for f in result.facts.values()] == [{3}]
    assert value_findings(result) == []
    assert [e.construct for e in value_escapes(result)] == ["unwalked_function"]


def test_the_work_on_one_function_is_bounded(tmp_path: Path, monkeypatch) -> None:
    """Past the bound a function is not walked, and listed as that."""
    source = _body(*[f"uint32_t v{i}; ReadParam(aReader, &v{i}); bool b{i} = v{i} < 9;"
                     for i in range(40)], READ, "memcpy(dst, src, len);")
    _, walked = _analyze(tmp_path, source)
    assert _zones(walked) == [COPY]
    monkeypatch.setattr(cxx_value_flow, "MAX_WORK", 2000)
    _, bounded = _analyze(tmp_path, source)
    assert [f.uncovered for f in bounded.facts.values()] == ["too large"]
    assert _zones(bounded) == [] and len(value_escapes(bounded)) == 1


def test_a_comparison_costs_no_more_than_the_state_it_splits(tmp_path: Path) -> None:
    """``bool b = v < 9;`` with n reads held: work grows as n squared, not cubed.

    Counted in the walk's own units, which include the paths touched.
    """
    def work(n: int) -> int:
        spent = []

        class Counting(cxx_value_flow._Walk):
            def _exit(self, st) -> None:
                spent.append(self.spent)
                super()._exit(st)

        body = _body(*[f"uint32_t v{i}; ReadParam(aReader, &v{i}); bool b{i} = v{i} < 9;"
                       for i in range(n)])
        original, cxx_value_flow._Walk = cxx_value_flow._Walk, Counting
        try:
            _analyze(tmp_path, body)
        finally:
            cxx_value_flow._Walk = original
        return spent[-1]

    assert work(160) < 5 * work(80)


def test_a_missing_file_is_no_error(tmp_path: Path) -> None:
    nodes, result = _analyze(tmp_path, _body(READ, "Fill(dst, len);"))
    gone = _symbol("Fill", 1, 3, "gone.cpp")
    again = analyze_value_flow(tmp_path, [*nodes, gone], [_call(nodes[0], gone, 4)], ROWS)
    assert list(again.facts) == list(result.facts)


# -- arbitration ------------------------------------------------------------


def _structural(source: dict, caller: str, callee: str, zone: str = COPY) -> TaintFlowFinding:
    return TaintFlowFinding(
        taint_label="ipc_message", source_symbol=source["id"], source_primitive="ReadParam",
        sink_symbol=callee, sink_primitive="memcpy", sink_zone=zone, sanitized=False,
        confidence="approximate", analysis_method="structural",
        path=[source["id"], caller], sink_call_sites=((caller, callee),),
    )


_MEMCPY = "cpp:external:0-0:memcpy:external_symbol"


@pytest.mark.parametrize(("lines", "zone", "kept"), [
    # Flush() copies before anything is read.
    (["if (!Flush(dst)) return false;", READ, "Use(len);"], COPY, False),
    (["if (!Flush(dst)) return false;", READ, "Use(len);"], "network", False),
    # Controls: the value enters the call, or sits where the call may look.
    ([READ, "Flush(dst, len);"], COPY, True),
    (["if (!ReadParam(aReader, &mLen)) return false;", "Flush(dst);"], COPY, True),
    ([READ, "Flush(dst);"], COPY, False),
    # A bounds check does not stop a value from being sent.
    ([READ, "if (len > 64) return false;", "Flush(dst, len);"], "network", True),
    ([READ, "if (len > 64) return false;", "Flush(dst, len);"], COPY, False),
    ([READ, "if (len > 64) return false;", "mLen = len;", "Flush(dst);"], "network", True),
    ([READ, "Flush(dst, Hash(len));"], "network", True),
    (["bool ok;", "if (!ReadParam(aReader, &ok)) return false;", "Flush(dst, ok);"],
     "network", True),
    (["if (!ReadParam(aReader, &mOk)) return false;", "Flush(dst);"], "network", True),
    (["Key k;", "if (!ReadParam(aReader, &k)) return false;", "Flush(dst, k.mBytes[0]);"],
     "network", True),
    (["if (!ReadParam(aReader, aOk)) return false;", "Flush(dst);"], "network", True),
    # Filled through something the walk has no name for: any call may have it.
    (["if (!ReadParam(aReader, &v[3])) return false;", "Flush(v);"], COPY, True),
    (["if (!ReadParam(aReader, &len)) { Flush(dst); return false; }"], "network", False),
    # Read before the call only on the next turn of the loop: still before it.
    (["uint32_t n = 0;", "while (src) { Flush(n);", READ, "n = len; }"], COPY, True),
    # Not walked: the reachability answer stands.
    (["if (!Flush(dst)) return false;", READ, "goto out;"], COPY, True),
])
def test_reachability_is_kept_only_from_a_call_the_value_enters(
    tmp_path: Path, lines: list[str], zone: str, kept: bool,
) -> None:
    source = _body(*lines)
    flush = _symbol("Flush", 1, 9, "flush.cpp")
    nodes, _ = _analyze(tmp_path, source)
    at = next(n for n, t in enumerate(source.splitlines(), 1) if "Flush(" in t)
    edges = [_call(nodes[0], flush, at),
             {"src": flush["id"], "dst": _MEMCPY, "type": "calls", "line": 5}]
    result = analyze_value_flow(tmp_path, nodes, edges, ROWS)
    before = _structural(nodes[0], flush["id"], _MEMCPY, zone)
    after = arbitrate([before], result, edges, {nodes[0]["id"]: set()})
    assert [f.path for f in after] == ([[nodes[0]["id"], flush["id"]]] if kept else [])


def test_arbitration_leaves_what_it_cannot_decide(tmp_path: Path) -> None:
    """A read the walk did not see, another label, a returned source."""
    nodes, result = _analyze(tmp_path, _body("memcpy(dst, src, 4);", READ))
    flow = _structural(nodes[0], nodes[0]["id"], _MEMCPY)
    seen = {nodes[0]["id"]: {4}}
    assert arbitrate([flow], result, [], seen) == []
    assert arbitrate([flow], result, [], {nodes[0]["id"]: {4, 99}}) == [flow]
    other = _structural(nodes[0], nodes[0]["id"], _MEMCPY)
    other.taint_label = "untrusted_input"
    assert arbitrate([other, flow], result, [], seen) == [other]


def test_a_sink_the_function_calls_in_another_zone(tmp_path: Path) -> None:
    """``send(len)`` in the reading function: no rows name its positions, so
    only a value that cannot be in the call can contradict it."""
    send = "cpp:external:0-0:send:external_symbol"
    for lines, kept in (([READ, "send(fd, &len, 4);"], 1), (["send(fd, dst, 4);", READ], 0)):
        source = _body(*lines)
        nodes, result = _analyze(tmp_path, source)
        at = next(n for n, t in enumerate(source.splitlines(), 1) if t.startswith("  send("))
        edges = [{"src": nodes[0]["id"], "dst": send, "type": "calls", "line": at}]
        flow = _structural(nodes[0], nodes[0]["id"], send, "network")
        assert len(arbitrate([flow], result, edges, {})) == kept


# -- verify-claims ----------------------------------------------------------


def _verify(root: Path, capsys, source: str, zone: str, *, overlay=("gecko_ipc",), **args):
    from argparse import Namespace

    nodes, _ = _analyze(root, source, ["Flush", "Read"])
    at = {name: next(n for n, t in enumerate(source.splitlines(), 1) if name in t)
          for name in ("memcpy(", "ReadParam(", "!Flush(")}

    def external(src: dict, name: str, line: int) -> dict:
        return {"src": src["id"], "dst": f"cpp:external:0-0:{name}:external_symbol",
                "type": "calls", "line": line, "is_resolved": False, "meta": {"callee_name": name},
                "dst_ref": {"lang": "cpp", "name": name,
                            "module_path": "chrome/common/ipc_message_utils.h,string.h"}}

    edges = [external(nodes[0], "memcpy", at["memcpy("]),
             external(nodes[1], "ReadParam", at["ReadParam("]),
             _call(nodes[1], nodes[0], at["!Flush("])]
    map_path = root / "map.json"
    map_path.write_text(json.dumps({
        "schema_version": SCHEMA_VERSION, "view": "behavior_map", "nodes": nodes, "edges": edges}))
    claims = root / "claims.yaml"
    claims.write_text(
        "claims:\n  - id: C\n    text: t\n    constraint:\n      taint_flow:\n"
        f"        source_taint: ipc_message\n        prohibited_sink_zone: {zone}\n")
    rc = cmd_verify_claims(Namespace(
        path=str(root), input=str(map_path), claims=str(claims), format=None,
        taint_overlay=list(overlay), taint_sources=None, taint_sinks=None, taint_sanitizers=None,
        **args))
    out = capsys.readouterr()
    return rc, out.out, out.err


_FLUSH = "bool Flush(char* p) {\n  memcpy(p, kEmpty, 4);\n  return true;\n}\n"


def test_the_flow_that_runs_backwards_is_gone_and_the_claim_not_confirmed(
    tmp_path: Path, capsys,
) -> None:
    """Reachability alone reports this pair (the control drops the rows)."""
    source = _FLUSH + _body("if (!Flush(dst)) return false;",
                           "if (!ReadParam(aReader, aOut)) return false;")
    rc, out, _ = _verify(tmp_path, capsys, source, COPY)
    assert rc == 4 and "Verdict: inconclusive" in out
    assert ("No value read from an IPC message was found used as the length or a pointer "
            "of a raw copy without an upper-bound check.") in out
    assert "1 function(s) that read such a value were walked; 0 use(s)" in out
    assert "1 call-graph flow(s) it contradicts removed." in out
    assert "NOT walked" not in out and "By call path only" not in out


def test_a_function_not_walked_is_listed_apart_from_the_followed_flows(
    tmp_path: Path, capsys,
) -> None:
    """Its call path to a copy is no finding beside a followed one."""
    source = _FLUSH + _body("if (!Flush(dst)) return false;", READ, "goto out;", "out:", "return true;")
    rc, out, _ = _verify(tmp_path, capsys, source, COPY)
    assert rc == 4 and "Verdict: inconclusive" in out
    _, listed = out.split("NOT walked: 1 function(s)")
    assert ":Read:function (goto)" in listed
    assert "By call path only: 1 function(s)" in listed
    assert ":Read:function -> string.memcpy" in listed
    assert "unsanitized ipc_message" not in out


def test_json_carries_the_route_the_method_and_what_was_not_walked(
    tmp_path: Path, capsys,
) -> None:
    source = _FLUSH + _body("if (!Flush(dst)) return false;", READ,
                            *["memcpy(dst, src, len);"] * 12)
    rc, out, _ = _verify(tmp_path, capsys, source, COPY, json_output=True)
    report = json.loads(out)
    (verdict,) = report["verdicts"]
    assert rc == 1 and "And 2 more, in --json." in verdict["details"]
    assert len(verdict["evidence"]) == 12
    assert {(e["confidence"], e["analysis_method"]) for e in verdict["evidence"]} == {
        ("followed", "cxx_value_flow")}
    assert all(e["value_route"] for e in verdict["evidence"])
    scope = report["dataflow_coverage"]
    assert scope["walk_verdicts"]["unrecorded"] == 0
    (run,) = scope["cxx_value_flow"]
    assert (run["functions_walked"], run["uses_found"], run["not_walked"]) == (1, 12, [])
    assert "except cxx_value_flow" in scope["inclusion_decided_by"]


def test_a_non_call_sink_is_a_zone_a_claim_can_name(tmp_path: Path, capsys) -> None:
    source = _FLUSH + _body("if (!Flush(dst)) return false;", READ, "char* end = dst + len;")
    rc, out, _ = _verify(tmp_path, capsys, source, PTR)
    assert rc == 1
    assert "read at a.cpp:8 ReadParam(aReader, &len)" in out
    assert "used as offset at a.cpp:9 dst + len" in out
    assert ("1 place(s) where a value read from an IPC message is used as an offset added to a "
            "raw pointer with no upper-bound check found between the read and the use (followed "
            "through the code): (1) read at") in out
    assert "unsanitized ipc_message" not in out and "precise" not in out
    rc, _, err = _verify(tmp_path, capsys, source, PTR, overlay=())
    assert rc == 2 and "pass --taint-overlay gecko_ipc" in err
    rc, _, _ = _verify(tmp_path, capsys, source, PTR, no_default_overlays=True)
    assert rc == 2
    assert overlays_declaring({PTR}) == ["gecko_ipc"]


def test_without_the_rows_the_backwards_flow_is_reported(tmp_path: Path) -> None:
    """The control of the two above, at the seam: same findings in, kept out."""
    nodes, _ = _analyze(tmp_path, _FLUSH + _body("if (!Flush(dst)) return false;", READ),
                        ["Flush", "Read"])
    edges = [_call(nodes[1], nodes[0], 7),
             {"src": nodes[0]["id"], "dst": _MEMCPY, "type": "calls", "line": 2}]
    flow = _structural(nodes[1], nodes[0]["id"], _MEMCPY)
    args = (tmp_path, nodes, edges)
    assert apply_value_flow(*args, [], [flow], [], frozenset(), [], ValueFlowReport()) == [flow]
    assert apply_value_flow(*args, [ROWS], [flow], [], frozenset(), [], ValueFlowReport()) == []


def test_on_the_real_analyzer_map(tmp_path: Path) -> None:
    """The ids, spans and resolved calls cpp.py writes are the ones the walk
    looks functions up by: a map written by hand cannot show that."""
    from hypergumbo_lang_mainstream.cpp import analyze_cpp

    (tmp_path / "buf.cpp").write_text("""\
namespace ipc {
static void Fill(char* aOut, const char* aIn, size_t aLen) {
  memcpy(aOut, aIn, aLen);
}

bool Reader::ReadBuffer(MessageReader* aReader, char* aOut) {
  uint32_t length = 0;
  if (!ReadParam(aReader, &length)) {
    return false;
  }
  Fill(aOut, Data(), length);
  return true;
}

bool Reader::ReadChecked(MessageReader* aReader, char* aOut) {
  uint32_t length = 0;
  if (!ReadParam(aReader, &length) || length > kMax) {
    return false;
  }
  Fill(aOut, Data(), length);
  return true;
}
}  // namespace ipc
""")
    found = analyze_cpp(tmp_path)
    result = analyze_value_flow(
        tmp_path,
        # The map stores repo-relative paths; the analyzer alone does not.
        [{**s.to_dict(), "path": "buf.cpp"} for s in found.symbols],
        [e.to_dict() for e in found.edges], ROWS)
    assert len(result.facts) == 2
    (finding,) = value_findings(result)
    assert finding.value_route == (
        "read at buf.cpp:8 ReadParam(aReader, &length)",
        "passed at buf.cpp:11",
        "used as length at buf.cpp:3 memcpy(aOut, aIn, aLen)",
    )


# -- a removal needs proof ----------------------------------------------------


def test_a_route_through_another_language_is_kept(tmp_path: Path) -> None:
    """cpp -> rust -> cpp -> sink: the call-graph arm walks every edge with a
    C++ end, so the walk's arbitration must see the same edges."""
    nodes, _ = _analyze(tmp_path, _body(READ, "Store(len);"))
    rust = "rust:lib.rs:1-5:store:function"
    back = "cpp:out.cpp:1-9:WriteOut:function"
    edges = [{"src": nodes[0]["id"], "dst": rust, "type": "calls", "line": 4, "is_resolved": True},
             {"src": rust, "dst": back, "type": "calls", "line": 3, "is_resolved": True},
             {"src": back, "dst": _MEMCPY, "type": "calls", "line": 5}]
    flow = _structural(nodes[0], back, _MEMCPY, "network")
    flow.path = [nodes[0]["id"], rust, back]
    kept = apply_value_flow(tmp_path, nodes, edges, [ROWS], [flow], [], frozenset(), [],
                            ValueFlowReport())
    assert [f.path for f in kept] == [[nodes[0]["id"], rust, back]]


_KEEP = "Keep(Holder* h, uint32_t n) {\n  h->mN = n;\n}\n"


@pytest.mark.parametrize(("lines", "zone", "kept"), [
    # Aggregates: a field holds the read, the object goes into the call.
    pytest.param(["Request req;", "if (!ReadParam(aReader, &req.cmd)) return false;", "Flush(&req);"],
                 "network", True, id="a field, the object by address"),
    pytest.param(["Request req;", "if (!ReadParam(aReader, &req.cmd)) return false;", "Flush(req);"],
                 "network", True, id="a field, the object by value"),
    pytest.param(["Request req;", "if (!ReadParam(aReader, &req.cmd)) return false;", "req.Flush();"],
                 "network", True, id="a field, the object as receiver"),
    pytest.param(["Request req;", READ, "req.n = len;", "Flush(&req);"], COPY, True,
                 id="an integer stored in a field"),
    pytest.param(["Request req;", "if (!ReadParam(aReader, &req.cmd)) return false;", "Request other;",
                  "Flush(&other);"], "network", False, id="control: another object"),
    # Containers and holders: a call that was not followed may keep it.
    pytest.param([READ, "nsTArray<uint32_t> ids;", "ids.AppendElement(len);", "Flush(ids);"],
                 "network", True, id="into a container, the container passed"),
    pytest.param([READ, "if (len > 64) return false;", "Holder h;", "Remember(&h, len);", "Flush(h);"],
                 "network", True, id="a checked value kept by a call"),
    pytest.param([READ, "if (len > 64) return false;", "Holder h;", "Remember(&h, len);",
                  "Flush(dst);"], COPY, False, id="control: a checked value kept, in a copy zone"),
    pytest.param([READ, "char buf[4];", "memcpy(buf, &len, 4);", "Flush(buf);"],
                 "network", True, id="copied into a buffer"),
    # Pointers and references kept in an object.
    pytest.param([READ, "uint32_t* p = &len;", "Holder h;", "h.mP = p;", "Flush(h);"],
                 "network", True, id="a pointer to it in a field"),
    pytest.param([READ, "uint32_t& r = len;", "Holder h{r};", "Flush(h);"],
                 "network", True, id="a reference to it in an object"),
    # A lambda's body runs at a time the walk does not know.
    pytest.param([READ, "auto f = [=] {", "Flush(len);", "};", "Dispatch(f);"],
                 "network", True, id="captured, used in the lambda"),
    pytest.param([READ, "auto f = [&] {", "Flush(dst);", "};", "Dispatch(f);"],
                 "network", True, id="captured by reference, any call in the lambda"),
    # Not followed, so a sink called here is not settled by the walk.
    pytest.param(["Request req;", "if (!ReadParam(aReader, &req.cmd)) return false;",
                  "memcpy(dst, src, req.cmd);"], COPY, True, id="a field at a sink"),
])
def test_what_the_walk_does_not_follow_keeps_the_flow(
    tmp_path: Path, lines: list[str], zone: str, kept: bool,
) -> None:
    """A removal needs proof that the value does not get there. A field, a
    container, a call that keeps it, a lambda: none of these is followed, so
    the call-graph flow stays (and the escape is recorded)."""
    source = _body(*lines)
    flush = _symbol("Flush", 1, 9, "flush.cpp")
    nodes, _ = _analyze(tmp_path, source)
    direct = "memcpy(dst, src, req.cmd)" in source  # the sink is called here
    at = next(n for n, t in enumerate(source.splitlines(), 1)
              if ("memcpy(dst" if direct else "Flush(") in t)
    edges = [_call(nodes[0], flush, at),
             {"src": flush["id"], "dst": _MEMCPY, "type": "calls", "line": 5}]
    if direct:
        edges = [{"src": nodes[0]["id"], "dst": _MEMCPY, "type": "calls", "line": at}]
    result = analyze_value_flow(tmp_path, nodes, edges, ROWS)
    before = _structural(nodes[0], nodes[0]["id"] if direct else flush["id"], _MEMCPY, zone)
    assert len(arbitrate([before], result, edges, {nodes[0]["id"]: set()})) == kept


def test_a_callee_that_keeps_the_value_keeps_the_flow(tmp_path: Path) -> None:
    """``Keep(&h, len)`` is followed and stores the value: what is passed on later may hold it."""
    source = "void " + _KEEP + _body(READ, "Holder h;", "Keep(&h, len);", "Flush(&h);")
    nodes, _ = _analyze(tmp_path, source, ["Keep", "Read"])
    flush = _symbol("Flush", 1, 9, "flush.cpp")
    lines = source.splitlines()
    keep_at = next(n for n, t in enumerate(lines, 1) if "  Keep(&h" in t)
    flush_at = next(n for n, t in enumerate(lines, 1) if "Flush(" in t)
    edges = [_call(nodes[1], nodes[0], keep_at), _call(nodes[1], flush, flush_at),
             {"src": flush["id"], "dst": _MEMCPY, "type": "calls", "line": 5}]
    result = analyze_value_flow(tmp_path, nodes, edges, ROWS)
    flow = _structural(nodes[1], flush["id"], _MEMCPY, COPY)
    assert len(arbitrate([flow], result, edges, {nodes[1]["id"]: set()})) == 1


@pytest.mark.parametrize("lines", [
    ["Request req;", "if (!ReadParam(aReader, &req.cmd)) return false;", "return req;"],
    ["Request req;", READ, "req.n = len;", "*aOut = req;"],
])
def test_an_object_holding_it_that_leaves_is_an_escape(tmp_path: Path, lines: list[str]) -> None:
    _, result = _analyze(tmp_path, _body(*lines, params="MessageReader* aReader, Request* aOut"))
    assert "value_leaves_function" in [e.construct for e in value_escapes(result)]


def test_one_search_per_reading_function_and_zone_kind(tmp_path: Path, monkeypatch) -> None:
    """Findings of one source function share one search of the call graph,
    which stops once every sink caller it was asked for is found."""
    nodes, _ = _analyze(tmp_path, _body(READ, "Flush(len);"))
    chain = [f"cpp:c.cpp:{i}-{i}:f{i}:function" for i in range(50)]
    flush = chain[0]
    edges = [_call(nodes[0], {"id": flush}, 4)] + [
        {"src": a, "dst": b, "type": "calls", "line": 1} for a, b in itertools.pairwise(chain)]
    result = analyze_value_flow(tmp_path, nodes, edges, ROWS)
    searched = []
    real = cxx_value_flow._routes

    def counting(start, enters, forward, wanted):
        parent = real(start, enters, forward, wanted)
        searched.append((start, len(parent)))
        return parent

    monkeypatch.setattr(cxx_value_flow, "_routes", counting)
    flows = [_structural(nodes[0], chain[3], _MEMCPY, zone) for zone in (COPY, COPY, "network")]
    kept = arbitrate(flows, result, edges, {nodes[0]["id"]: set()})
    assert [f.path for f in kept] == [[nodes[0]["id"], *chain[:4]]] * 3
    assert searched == [(nodes[0]["id"], 4), (nodes[0]["id"], 4)]


@pytest.mark.parametrize(("source", "names", "recognised"), [
    pytest.param("using Rdr = IPC::MessageReader;\n" + _body(
        "if (!aReader->ReadUInt32(&len)) return false;", "char t[16];", "t[len] = 0;",
        params="Rdr* aReader"), ["Read"], True, id="a file-scope alias of the reader"),
    pytest.param(_body("auto* r = aReader;", "if (!r->ReadUInt32(&len)) return false;",
                       "char t[16];", "t[len] = 0;"), ["Read"], False, id="an auto receiver"),
    pytest.param(_body("if (!mReader->ReadUInt32(&len)) return false;", "char t[16];",
                       "t[len] = 0;"), ["Read"], False, id="a member receiver"),
    pytest.param(_body("if (!ReadUInt32(&len)) return false;", "char t[16];", "t[len] = 0;"),
                 ["Parser::Parse"], False, id="an implicit method of a class not known"),
])
def test_a_read_on_a_receiver_the_walk_cannot_type(
    tmp_path: Path, source: str, names: list[str], recognised: bool,
) -> None:
    """Reported where the walk can tell the receiver is a reader; where it
    cannot, the read is an escape and no flow of that function is removed."""
    nodes, result = _analyze(tmp_path, source.replace("bool Read(", f"bool {names[0]}("), names)
    escapes = [e.construct for e in value_escapes(result)]
    if recognised:
        assert _zones(result) == [INDEX] and "read_not_followed" not in escapes
        return
    assert _zones(result) == [] and escapes == ["read_not_followed"]
    flow = _structural(nodes[0], "cpp:f.cpp:1-9:Flush:function", _MEMCPY, "network")
    assert arbitrate([flow], result, [], {nodes[0]["id"]: set()}) == [flow]


_ONE = "bool {name}(MessageReader* aReader) {{ uint32_t {v} = 0; if (!ReadParam(aReader, &{v})) return false; char t[4]; t[{v}] = 1; return true; }}"


def test_two_functions_on_one_line_are_told_apart_by_name(tmp_path: Path) -> None:
    (tmp_path / "a.cpp").write_text(_ONE.format(name="OneLine", v="len") + " "
                                    + _ONE.format(name="Two", v="n").replace("bool Two", "bool* Two")
                                    + "\n")
    nodes = [_symbol("OneLine", 1, 1), _symbol("Two", 1, 1)]
    result = analyze_value_flow(tmp_path, nodes, [], ROWS)
    found = {f.source_symbol: f.value_route[0] for f in value_findings(result)}
    assert found == {nodes[0]["id"]: "read at a.cpp:1 ReadParam(aReader, &len)",
                     nodes[1]["id"]: "read at a.cpp:1 ReadParam(aReader, &n)"}


def test_two_functions_one_line_one_name_are_not_walked(tmp_path: Path) -> None:
    """Overloads on one line: which body is which symbol is not known, so
    neither is walked, and both say so."""
    (tmp_path / "a.cpp").write_text(_ONE.format(name="F", v="len") + " "
                                    + _ONE.format(name="F", v="n").replace("(Message", "(int x, Message") + "\n")
    nodes = [_symbol("F", 1, 1), {**_symbol("F", 1, 1), "id": "cpp:a.cpp:1-1:F:function#2"}]
    result = analyze_value_flow(tmp_path, nodes, [], ROWS)
    assert value_findings(result) == []
    assert sorted((e.source_symbol, e.construct) for e in value_escapes(result)) == sorted(
        (n["id"], "unwalked_function") for n in nodes)


@pytest.mark.parametrize("sizing", ["nsCString other;", "other.SetLength(len);",
                                    "std::vector<char> other(len);"])
def test_sizing_another_buffer_does_not_hide_a_fixed_array(tmp_path: Path, sizing: str) -> None:
    """``other`` may be exactly ``len`` long; ``fixed`` is 16 whatever happened."""
    lines = [READ, *([] if sizing.startswith("std") else ["nsCString other;"]),
             sizing, "char fixed[16];", "memcpy(fixed, src, len);", "fixed[len] = 0;"]
    _, result = _analyze(tmp_path, _body(*dict.fromkeys(lines)))
    assert _zones(result) == sorted([COPY, INDEX])



# -- only what is read is built ---------------------------------------------


def _chain(root: Path) -> tuple[list[dict], list[dict]]:
    """a.cpp reads (Read calls Fill); d.cpp holds D1 -> ... -> D5 called from
    Fill; lone.cpp holds Lone, which nothing reading reaches."""
    (root / "a.cpp").write_text(_CALLEE + _body(READ, "Fill(dst, len);") + "void Plain() {\n}\n")
    (root / "d.cpp").write_text("".join(f"void D{i}() {{ D{i + 1}(); }}\n" for i in range(1, 6)))
    (root / "lone.cpp").write_text("void Lone() { D1(); }\n")
    end = 3 + len(_body(READ, "Fill(dst, len);").splitlines())
    fill, read, plain = _symbol("Fill", 1, 3), _symbol("Read", 4, end), _symbol("Plain", end + 1, end + 2)
    ds = [_symbol(f"D{i}", i, i, "d.cpp") for i in range(1, 7)]
    lone = _symbol("Lone", 1, 1, "lone.cpp")
    edges = [_call(read, fill, end - 1), _call(fill, ds[0], 2), _call(lone, ds[0], 1)] + [
        _call(a, b, n) for n, (a, b) in enumerate(itertools.pairwise(ds), 1)]
    return [fill, read, plain, *ds, lone], edges


def test_calls_are_indexed_only_from_what_reads_and_what_it_reaches(tmp_path: Path) -> None:
    nodes, edges = _chain(tmp_path)
    repo = cxx_value_flow._Repo(tmp_path, nodes, edges, ROWS)
    sources = {src for src, _ in repo.callees}
    by_name = {n["name"]: n["id"] for n in nodes}
    assert sources == {by_name[n] for n in ("Read", "Fill", "D1", "D2")}
    assert by_name["Lone"] not in sources and repo.reading == ["a.cpp"]


def test_only_a_function_that_names_a_read_is_walked_from_the_top(
    tmp_path: Path, monkeypatch,
) -> None:
    nodes, edges = _chain(tmp_path)
    walked = []
    real = cxx_value_flow._Repo.facts

    def spy(self, fn, depth, *rest, **kw):
        if depth == cxx_value_flow.MAX_DEPTH:
            walked.append(fn.symbol_id.split(":")[3])
        return real(self, fn, depth, *rest, **kw)

    monkeypatch.setattr(cxx_value_flow._Repo, "facts", spy)
    result = analyze_value_flow(tmp_path, nodes, edges, ROWS)
    assert walked == ["Read"] and _zones(result) == [COPY]


def test_a_callee_reached_through_an_alias_has_its_calls_indexed(tmp_path: Path) -> None:
    """``Allocate`` is reached by the class's typedef, not by an edge: its own
    calls are indexed when it is asked, so ``Grow``'s allocation is seen."""
    (tmp_path / "Parcel.h").write_text(
        "bool Allocate(size_t n) {\n  return Grow(n);\n}\n"
        "bool Grow(size_t m) {\n  mData = malloc(m);\n  return true;\n}\n")
    (tmp_path / "a.cpp").write_text(
        "template <> struct ParamTraits<Parcel> {\n  typedef ns::Parcel paramType;\n"
        "  static bool Read(MessageReader* aReader, paramType* aResult) {\n"
        f"    uint32_t len;\n    {READ}\n    return aResult->Allocate(len);\n  }}\n}};\n")
    allocate = _symbol("ns::Parcel::Allocate", 1, 3, "Parcel.h")
    grow = _symbol("ns::Parcel::Grow", 4, 7, "Parcel.h")
    nodes = [allocate, grow, _symbol("Read", 3, 7)]
    result = analyze_value_flow(tmp_path, nodes, [_call(allocate, grow, 2)], ROWS)
    assert _zones(result) == [ALLOC]


def test_source_calls_are_matched_only_where_a_finding_or_a_walk_is(
    tmp_path: Path, monkeypatch,
) -> None:
    from hypergumbo_core import taint

    nodes, edges = _chain(tmp_path)
    asked = []
    real = taint.find_source_callers

    def spy(edges, *rest):
        asked.extend(e["src"] for e in edges)
        return real(edges, *rest)

    monkeypatch.setattr(taint, "find_source_callers", spy)
    apply_value_flow(tmp_path, nodes, edges, [ROWS], [], [], frozenset(), [], ValueFlowReport())
    assert set(asked) == {nodes[1]["id"]}


def test_at_most_a_few_parsed_files_are_kept(tmp_path: Path, monkeypatch) -> None:
    """Trees cost ~40 bytes per source byte: the walk keeps the last
    ``MAX_FILES`` parses and parses a file again when it comes back to it."""
    monkeypatch.setattr(cxx_value_flow, "MAX_FILES", 2)
    nodes = []
    for i in range(3):
        (tmp_path / f"f{i}.cpp").write_text(f"void F{i}() {{}}\n")
        nodes.append(_symbol(f"F{i}", 1, 1, f"f{i}.cpp"))
    repo = cxx_value_flow._Repo(tmp_path, nodes, [], ROWS)
    parses = []
    real = repo._parser.parse
    monkeypatch.setattr(repo, "_parser", type("P", (), {
        "parse": staticmethod(lambda b: parses.append(b) or real(b))})())
    for rel in ("f0.cpp", "f1.cpp", "f0.cpp", "f2.cpp", "f1.cpp", "f0.cpp"):
        assert set(repo.functions(rel)) == {nodes[int(rel[1])]["id"]}
    assert len(repo._files) == 2 and len(parses) == 5  # f1 and f0 parsed again


def test_one_kept_file_gives_the_same_answer(tmp_path: Path, monkeypatch) -> None:
    """A callee in another file, the caller's tree evicted while it is walked."""
    (tmp_path / "b.cpp").write_text(_CALLEE)
    source = _body(READ, "Fill(dst, len);")
    fill = _symbol("Fill", 1, 3, "b.cpp")
    at = next(n for n, t in enumerate(source.splitlines(), 1) if "Fill(dst" in t)
    (tmp_path / "a.cpp").write_text(source)
    read = _symbol("Read", 1, len(source.splitlines()))
    want = _zones(analyze_value_flow(tmp_path, [fill, read], [_call(read, fill, at)], ROWS))
    monkeypatch.setattr(cxx_value_flow, "MAX_FILES", 1)
    got = _zones(analyze_value_flow(tmp_path, [fill, read], [_call(read, fill, at)], ROWS))
    assert got == want == [COPY]


class _NoWholeFileSplit(bytes):
    """A file's bytes that refuse to be split whole."""

    def split(self, *args, **kwargs):
        raise AssertionError("split the whole file")


def test_a_receiver_type_reads_only_its_own_function(tmp_path: Path) -> None:
    """Its line is cut from the function's own bytes, never by splitting the file,
    which cost the whole file per followed call."""
    head = "// filler\n" * 5
    text = head + ("bool Read(MessageReader* aReader, paramType* aResult) {\n"
                   "  return aResult->Allocate(len);\n}\n")
    tree = cxx_value_flow._Repo(tmp_path, [], [], ROWS)._parser.parse(text.encode())
    node = next(n for n in tree.root_node.named_children if n.type == "function_definition")
    fn = cxx_value_flow._Function(
        "cpp:a.cpp:6-8:Read:function", "a.cpp", _NoWholeFileSplit(text.encode()), node,
        cxx_value_flow._Scope({}, {}), {})
    repo = cxx_value_flow._Repo(tmp_path, [], [], ROWS)
    assert repo._receiver_type(fn, 7, "Allocate") == "paramType"
    assert repo._receiver_type(fn, 6, "Allocate") == ""


# -- a store another name can reach ------------------------------------------


@pytest.mark.parametrize(("lines", "escapes"), [
    pytest.param(["gLen = len;"], True, id="a global"),
    pytest.param(["Holder::sLen = len;"], True, id="a static member"),
    pytest.param(["this->mLen = len;"], True, id="a member of this"),
    pytest.param(["mLen = len;"], True, id="a member of this, implicitly"),
    pytest.param(["uint32_t* p = &gLen;", "*p = len;"], True, id="through a pointer to a global"),
    pytest.param(["uint32_t& r = gLen;", "r = len;"], True, id="through a reference to a global"),
    pytest.param(["uint32_t* p = &mLen;", "*p = len;"], True, id="through a pointer to a member"),
    pytest.param(["uint32_t& r = this->mLen;", "r = len;"], True,
                 id="through a reference to a member"),
    pytest.param(["uint32_t* p = aSlot;", "*p = len;"], True, id="through a pointer parameter"),
    pytest.param(["uint32_t slot = 0;", "Register(&slot);", "slot = len;"], True,
                 id="a local whose address was handed out"),
    pytest.param(["uint32_t slot = 0;", "uint32_t* p = &slot;", "Register(p);", "*p = len;"], True,
                 id="through a pointer to a local handed out"),
    pytest.param(["uint32_t slot = 0;", "uint32_t& r = slot;", "Register(&r);", "r = len;"], True,
                 id="through a reference to a local handed out"),
    pytest.param(["uint32_t slot = 0;", "Register(slot);", "slot = len;"], True,
                 id="a local a reference parameter may have bound"),
    pytest.param(["Holder h;", "h.Attach();", "h.mN = len;"], True,
                 id="a member of a local object handed out as this"),
    pytest.param(["uint32_t slot = 0;", "auto f = [&] { Use(slot); };", "Dispatch(f);",
                  "slot = len;"], True, id="a local a lambda captured by reference"),
    pytest.param(["uint32_t slot = 0;", "Register(&slot);", "ReadParam(aReader, &slot);"], True,
                 id="read straight into a local whose address was handed out"),
    pytest.param(["uint32_t copy = len;"], False, id="control: a local"),
    pytest.param(["uint32_t slot = 0;", "Log(slot + 1);", "slot = len;"], False,
                 id="control: a local only computed from in a call"),
    pytest.param(["uint32_t slot = 0;", "auto f = [=] { Use(slot); };", "Dispatch(f);",
                  "slot = len;"], False, id="control: a local a lambda captured by value"),
    # Not proof either way: where a local pointer or reference points is not
    # tracked, so a store through one counts as leaving (over-reported).
    pytest.param(["uint32_t slot = 0;", "uint32_t* p = &slot;", "*p = len;"], True,
                 id="through a pointer to a local nobody else names"),
    pytest.param(["uint32_t slot = 0;", "uint32_t& r = slot;", "r = len;"], True,
                 id="through a reference to a local nobody else names"),
])
@pytest.mark.parametrize("zone", [COPY, "network"])
def test_a_store_another_name_can_reach_keeps_the_flow(
    tmp_path: Path, lines: list[str], escapes: bool, zone: str,
) -> None:
    """Stored where a later call or another function can read it: the value
    has left. The escape is recorded and the call-graph flow through a later
    call stays; only a store nobody else can name settles anything."""
    source = _body(READ, *lines, "Flush(dst);",
                   params="MessageReader* aReader, char* dst, uint32_t* aSlot")
    nodes, result = _analyze(tmp_path, source, ["Parser::Read"])
    flush = _symbol("Flush", 1, 9, "flush.cpp")
    at = next(n for n, t in enumerate(source.splitlines(), 1) if "Flush(" in t)
    edges = [_call(nodes[0], flush, at),
             {"src": flush["id"], "dst": _MEMCPY, "type": "calls", "line": 5}]
    result = analyze_value_flow(tmp_path, nodes, edges, ROWS)
    found = [e.construct for e in value_escapes(result)]
    assert ("value_leaves_function" in found) == escapes, found
    flow = _structural(nodes[0], flush["id"], _MEMCPY, zone)
    assert len(arbitrate([flow], result, edges, {nodes[0]["id"]: set()})) == escapes
