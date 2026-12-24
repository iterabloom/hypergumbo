# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/taint.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/cli.py, packages/hypergumbo-core/src/hypergumbo_core/cli_parser.py, packages/hypergumbo-core/src/hypergumbo_core/commands/verify_claims.py, packages/hypergumbo-core/src/hypergumbo_core/commands/io_catalogs.py, packages/hypergumbo-core/src/hypergumbo_core/commands/taint_coverage.py
"""The opt-in Gecko IPC taint overlay, and the C++ callee spelling it relies on.

The overlay (``taint_sources/overlays/gecko_ipc.yaml`` and
``taint_sinks/overlays/gecko_ipc.yaml``) treats a value read from a Gecko IPC
message as an ``ipc_message`` source and a raw copy as a ``raw_memory_copy``
sink. Three things are pinned here:

* it is NOT loaded unless a run names it (``--taint-overlay gecko_ipc``), so a
  repository that does not ask sees no new label, zone or flow;
* its rows reach the call shapes Gecko writes: ``ReadParam`` /
  ``IPC::ReadParam`` through the file's include closure, and
  ``ParamTraits<T>::Read`` whether the analyzer spells the callee with its
  template arguments (``ParamTraits<nsresult>::Read``) or without them;
* an unknown overlay name is bad input, not an empty overlay.

The edges copy the slice's shapes: a cpp symbol id escapes ``::`` as ``..``,
an unresolved call carries its file's include list in ``dst_ref.module_path``,
and a call to an in-repo specialisation is resolved to its definition.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from hypergumbo_core.cli import cmd_verify_claims
from hypergumbo_core.schema import SCHEMA_VERSION
from hypergumbo_core.taint import (
    TaintCatalogError,
    find_source_callers,
    load_full_taint_catalog,
    overlays_declaring,
    propagate_taint_structural,
    shipped_taint_overlay_paths,
    shipped_taint_overlays,
)

_IPC_HEADERS = "chrome/common/ipc_message_utils.h,string.h,mozilla/Assertions.h"


def _overlay_catalog():
    sources, sinks = shipped_taint_overlay_paths(["gecko_ipc"])
    return load_full_taint_catalog(cli_source_paths=sources, cli_sink_paths=sinks)


def _ipc_rows():
    catalog = _overlay_catalog()
    sources = [s for s in catalog.sources_for_language("cpp")
               if s.taint_label == "ipc_message"]
    sinks = [s for s in catalog.sinks_for_language("cpp")
             if s.zone == "raw_memory_copy"]
    return sources, sinks


def _external(caller: str, name: str, line: int, headers: str) -> dict:
    """An unresolved free-function call, as cpp.py writes it."""
    return {
        "src": caller,
        "dst": f"cpp:external:0-0:{name}:external_symbol",
        "type": "calls", "line": line, "is_resolved": False,
        "dst_ref": {"lang": "cpp", "module_path": headers,
                    "name": name.replace("..", "::")},
        "meta": {"callee_name": name.replace("..", "::"), "argument_count": 3},
    }


def _resolved(caller: str, callee: str, line: int) -> dict:
    return {"src": caller, "dst": callee, "type": "calls", "line": line,
            "is_resolved": True, "meta": {}}


_READ_BUFFER = "cpp:x/Buf.cpp:10-30:ReadBuffer:function"
_COPY_ONLY = "cpp:x/Buf.cpp:40-45:CopyOnly:function"
_NO_HEADER = "cpp:x/Other.cpp:5-9:ReadElsewhere:function"
_NEW_SPELLING = "cpp:x/A.cpp:1-9:ReadResult:function"
_OLD_SPELLING = "cpp:x/B.cpp:1-9:ReadIntro:function"
_SPECIALISED = "cpp:x/Traits.h:20-30:ParamTraits<nsresult>..Read:method"
_UNSPECIALISED = "cpp:x/Node.cpp:40-48:IPC..ParamTraits..Read:method"


def _edges() -> list[dict]:
    return [
        # ReadParam(aReader, &len) then memcpy(dst, src, len): the reach case.
        _external(_READ_BUFFER, "ReadParam", 12, _IPC_HEADERS),
        _external(_READ_BUFFER, "memcpy", 20, _IPC_HEADERS),
        # A copy with no IPC read anywhere upstream: the control.
        _external(_COPY_ONLY, "memcpy", 42, _IPC_HEADERS),
        # IPC::ReadParam in a file whose closure never reaches a declaring
        # header: the include gate refuses it.
        _external(_NO_HEADER, "IPC..ReadParam", 6, "foo.h,string.h"),
        _external(_NO_HEADER, "memcpy", 7, "foo.h,string.h"),
        # Direct calls to ParamTraits<T>::Read, both spellings.
        _resolved(_NEW_SPELLING, _SPECIALISED, 3),
        _resolved(_OLD_SPELLING, _UNSPECIALISED, 3),
    ]


def test_overlay_is_not_loaded_unless_named() -> None:
    """The default catalogue has no ipc_message label and no raw_memory_copy
    zone; naming the overlay adds both."""
    default = load_full_taint_catalog()
    assert "ipc_message" not in default.all_source_labels()
    assert "raw_memory_copy" not in default.all_sink_zones()
    named = _overlay_catalog()
    assert "ipc_message" in named.all_source_labels()
    assert "raw_memory_copy" in named.all_sink_zones()


def test_shipped_overlays_lists_gecko_ipc_with_both_halves() -> None:
    sources, sinks = shipped_taint_overlays()["gecko_ipc"]
    assert [p.name for p in sources] == ["gecko_ipc.yaml"]
    assert [p.name for p in sinks] == ["gecko_ipc.yaml"]
    assert sources[0].parent.name == sinks[0].parent.name == "overlays"


def test_overlay_files_are_community() -> None:
    """Third-party rows: provenance community, dated (ADR-0061)."""
    for path in [*shipped_taint_overlay_paths(["gecko_ipc"])[0],
                 *shipped_taint_overlay_paths(["gecko_ipc"])[1]]:
        data = yaml.safe_load(path.read_text())
        assert data["provenance"] == "community"
        assert data["retrieved"]


def test_unknown_overlay_is_refused_naming_the_shipped_ones() -> None:
    with pytest.raises(TaintCatalogError, match="gecko_ipc"):
        shipped_taint_overlay_paths(["gekko_ipc"])


def test_sources_mint_where_gecko_reads() -> None:
    sources, _ = _ipc_rows()
    minted = {(caller, row.name)
              for caller, _, row in find_source_callers(
                  _edges(), sources, frozenset(), "cpp")}
    assert (_READ_BUFFER, "ReadParam") in minted
    # Both spellings of a direct ParamTraits<T>::Read call.
    assert (_NEW_SPELLING, "ParamTraits::Read") in minted
    assert (_OLD_SPELLING, "IPC::ParamTraits::Read") in minted
    # Controls: no read in CopyOnly; the include gate refuses ReadElsewhere.
    callers = {caller for caller, _ in minted}
    assert _COPY_ONLY not in callers
    assert _NO_HEADER not in callers


def test_read_then_copy_is_one_flow_and_the_bare_copy_is_none() -> None:
    sources, sinks = _ipc_rows()
    findings = propagate_taint_structural(
        _edges(), sources, sinks, [], language="cpp")
    assert {(f.source_symbol, f.sink_primitive) for f in findings} == {
        (_READ_BUFFER, "memcpy")}


def _bmap(tmp_path: Path) -> Path:
    nodes = [
        {"id": sym, "name": sym.split(":")[3].replace("..", "::"),
         "kind": sym.rsplit(":", 1)[1], "language": "cpp",
         "path": sym.split(":")[1],
         "span": {"start_line": 1, "end_line": 9}}
        for sym in (_READ_BUFFER, _COPY_ONLY)
    ]
    path = tmp_path / "hg.json"
    path.write_text(json.dumps({
        "schema_version": SCHEMA_VERSION, "nodes": nodes,
        "edges": _edges()[:3],
    }))
    return path


class _Args:
    pass


def _run(tmp_path: Path, overlays: list[str] | None,
         no_default_overlays: bool = False) -> int:
    claims = tmp_path / "claims.yaml"
    claims.write_text(yaml.dump({"claims": [{
        "id": "GECKO-IPC-1",
        "text": "No value read from an IPC message reaches a raw memory copy",
        "constraint": {"taint_flow": {
            "source_taint": "ipc_message",
            "prohibited_sink_zone": "raw_memory_copy"}},
    }]}))
    args = _Args()
    args.path = str(tmp_path)
    args.input = str(_bmap(tmp_path))
    args.claims = str(claims)
    args.json_output = False
    args.taint_overlay = overlays
    args.no_default_overlays = no_default_overlays
    return cmd_verify_claims(args)


def test_cli_overlay_flag_finds_the_flow(tmp_path: Path, capsys) -> None:
    (tmp_path / "x").mkdir()
    (tmp_path / "x/Buf.cpp").write_text(
        "bool ReadBuffer(MessageReader* aReader, char* aOut) {\n  uint32_t len;\n"
        "  if (!ReadParam(aReader, &len)) return false;\n  memcpy(aOut, kSrc, len);\n"
        "  Done();\n  Done();\n  Done();\n  return true;\n}\n")
    rc = _run(tmp_path, ["gecko_ipc"])
    out = capsys.readouterr()
    assert rc == 1, out
    assert "used as length at x/Buf.cpp:4 memcpy(aOut, kSrc, len)" in out.out
    # Disclosed as community rows named by flag.
    assert "provenance: community" in out.err


def test_cli_overlay_without_the_source_claims_nothing(tmp_path: Path, capsys) -> None:
    """A map whose source is gone: a call path alone is listed, not reported."""
    rc = _run(tmp_path, ["gecko_ipc"])
    out = capsys.readouterr().out
    assert rc == 4
    assert "By call path only: 1 function(s)" in out and "ReadBuffer:function" in out


def test_cli_without_the_flag_cannot_express_the_claim(tmp_path: Path, capsys) -> None:
    """Control: the label and zone exist only in the overlay."""
    assert _run(tmp_path, None) == 2
    err = capsys.readouterr().err
    assert "ipc_message" in err
    # The refusal names the overlay that declares the label.
    assert "--taint-overlay gecko_ipc" in err


def test_overlays_declaring_names_only_the_declaring_overlay() -> None:
    assert overlays_declaring({"raw_memory_copy"}) == ["gecko_ipc"]
    assert overlays_declaring({"ipc_message", "x"}) == ["gecko_ipc"]
    assert overlays_declaring({"plaintext", "host_fs"}) == []


def test_cli_unknown_overlay_is_bad_input(tmp_path: Path, capsys) -> None:
    assert _run(tmp_path, ["gekko_ipc"]) == 2
    assert "gecko_ipc" in capsys.readouterr().err


def test_parser_takes_repeatable_taint_overlay() -> None:
    from hypergumbo_core.cli import build_parser
    args = build_parser().parse_args([
        "verify-claims", "--claims", "c.yaml",
        "--taint-overlay", "gecko_ipc", "--taint-overlay", "other"])
    assert args.taint_overlay == ["gecko_ipc", "other"]


def test_cli_overlay_with_no_default_overlays_says_why(tmp_path: Path, capsys) -> None:
    """A community overlay named alongside --no-default-overlays is omitted;
    the refusal says so instead of asking for the flag already given."""
    assert _run(tmp_path, ["gecko_ipc"], no_default_overlays=True) == 2
    err = capsys.readouterr().err
    assert "--no-default-overlays omits" in err
    assert "pass --taint-overlay" not in err
