# SPDX-License-Identifier: AGPL-3.0-or-later
"""XPIDL (XPCOM interface) analyzer: a hand-written parser.

An ``.idl`` file of Gecko declares an XPCOM interface (``nsIFoo``);
the build writes the C++ header with the abstract class of the same name, which
C++ classes derive from and script calls through. Without the build that class
is not in the tree: ``class nsFoo : public nsIFoo`` has
no base, and no declaration says what ``GetBar`` implements.

What it emits
-------------
- ``interface``: one per declaration, with ``base_classes`` (its one base).
- ``class``, in C++: the generated abstract class, same name, spanning
  the ``interface`` keyword of the declaration's head,
  with ``meta["generated_from"]``, so the inheritance linker has a base to
  bind ``: public nsIFoo`` to. It carries ``base_classes`` too, and
  so ``nsIFoo`` reaches ``nsISupports``.
- ``method`` / ``attribute``: the members, named ``nsIFoo.bar``.
  ``meta["idl"]`` holds ``calls``, the C++ methods each one is (one for a
  method, a getter and a setter for an attribute), and ``argument_counts``, how
  many parameters each of those takes; both by the rules of the XPIDL header
  generator (``xpcom/idl-parser/xpidl/header.py``): the first letter is
  capitalized or the ``binaryname`` is taken, an attribute becomes ``GetX`` and
  ``SetX``, a result comes back through a last out parameter (unless
  ``notxpcom``), ``implicit_jscontext`` and ``optional_argc`` add one each.
- ``contains`` edges, and ``imports`` edges for ``#include "nsIFoo.idl"``.

Constants, ``cenum``, ``native`` and ``typedef`` lines and forward declarations
get no symbol.

Which ``.idl`` files
--------------------
The extension is shared with Microsoft's MIDL (Gecko has some), CORBA and
Blink's WebIDL. A file is read when it has a ``uuid(...)`` attribute or a
``%{C++`` block, which CORBA and WebIDL lack, and none of MIDL's own marks (``import "x.idl";``,
``cpp_quote``, ``HRESULT``, ``library``) or of DCE RPC's (the attributes
``object``, ``version(1.0)``, ``pointer_default(unique)``), comments and
``%{C++`` blocks not counted. For the same reason the language has
no file pattern in the taxonomy: ``*.idl`` does not say XPIDL.

How It Works
------------
:func:`parse_xpidl` is a recursive-descent parser over :mod:`._idl_text`
tokens. ``%{C++ ... %}`` blocks hold C++ for the header and are blanked first,
line for line, so positions stay the author's.
"""
from __future__ import annotations

import posixpath
import re
import time
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    claim_declaration_silence,
    make_file_id,
    make_module_import_dst,
    make_symbol_id,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.discovery import find_files
from hypergumbo_core.ir import (
    PASS_VERSION,
    AnalysisRun,
    Edge,
    Span,
    StableId,
    Symbol,
    make_pass_id,
)
from hypergumbo_core.overload_arity import (
    declared_arity,
    parameter_entry,
    scoped_stable_id,
    scoped_table_stable_id,
)

from ._idl_text import (
    Token,
    TokenReader,
    each_file,
    included_file,
    joined,
    read_files,
    split_at_commas,
    tokenize,
)

PASS_ID = make_pass_id("xpidl")

_RAW_CPP = re.compile(r"%\{.*?(?:%\}[^\n]*|\Z)", re.DOTALL)
_INCLUDE = re.compile(r'^[ \t]*#[ \t]*include[ \t]+"([^"\n]+\.idl)"', re.MULTILINE)
_XPIDL = re.compile(r"\buuid\s*\(|%\{\s*C\+\+")
_COMMENT = re.compile(r"//[^\n]*|/\*.*?(?:\*/|\Z)", re.DOTALL)
_MIDL = re.compile(
    r'\bimport\s*"|\bcpp_quote\b|\bHRESULT\b|^[ \t]*library\b'
    # An attribute of MIDL's or of DCE RPC's, at its place in the brackets.
    r"|[\[,]\s*(?:object\s*[,\]]|(?:version|pointer_default)\s*\()",
    re.MULTILINE,
)


@dataclass
class XpidlMember:
    """A method or an attribute."""

    kind: str
    name: str
    type: str
    attributes: dict[str, str]
    first: Token
    last: Token
    #: ``(direction, type, name)`` of each parameter.
    parameters: list[tuple[str, str, str]] = field(default_factory=list)
    readonly: bool = False


@dataclass
class XpidlInterface:
    """One interface declaration."""

    name: str
    base: str
    attributes: dict[str, str]
    first: Token
    last: Token
    members: list[XpidlMember] = field(default_factory=list)


def is_xpidl(source: str) -> bool:
    """Is this ``.idl`` text XPIDL (module docstring)?"""
    text = _COMMENT.sub("", source)
    return _XPIDL.search(text) is not None and _MIDL.search(_RAW_CPP.sub("", text)) is None


def _attributes(reader: TokenReader) -> dict[str, str]:
    """``[scriptable, uuid(...), binaryname(X)]``: name to bracketed value."""
    found: dict[str, str] = {}
    while reader.peek() == "[":
        for part in split_at_commas(reader.group()):
            found[part[0].text] = joined(part[2:-1])
    return found


def _type(reader: TokenReader) -> str:
    """The type at the cursor: ``unsigned long long``, ``Array<nsIFoo>``."""
    start = reader.at
    while (word := reader.word()) is not None:
        if word.text != "unsigned" and (word.text != "long" or reader.peek() != "long"):
            break
    if reader.peek() == "<":
        reader.group()
    return joined(reader.tokens[start:reader.at])


def _parameters(tokens: list[Token]) -> list[tuple[str, str, str]]:
    """``in AString aName, [retval] out nsIFoo aResult``."""
    found: list[tuple[str, str, str]] = []
    for part in split_at_commas(tokens):
        reader = TokenReader(part)
        _attributes(reader)
        direction = reader.next().text if reader.peek() in ("in", "out", "inout") else ""
        written = _type(reader)
        name = reader.word()
        found.append((direction, written, name.text if name else ""))
    return found


def _member(reader: TokenReader) -> Optional[XpidlMember]:
    """The member at the cursor, read past its ``;``; ``None`` for one that
    gets no symbol."""
    attributes = _attributes(reader)
    if reader.peek() in ("const", "cenum", ""):
        if reader.more:
            reader.skip_statement()
        return None
    first = reader.tokens[reader.at]
    readonly = reader.take("readonly")
    kind = "attribute" if reader.take("attribute") else "method"
    written = _type(reader)
    name = reader.word()
    if name is None or (kind == "method") != (reader.peek() == "("):
        reader.skip_statement()
        return None
    member = XpidlMember(kind, name.text, written, attributes, first, name, readonly=readonly)
    if kind == "method":
        member.parameters = _parameters(reader.group())
    reader.until(";")  # ``raises (NS_ERROR_FAILURE)``
    reader.take(";")
    member.last = reader.last
    return member


def parse_xpidl(source: str) -> list[XpidlInterface]:
    """The interfaces of one XPIDL file (module docstring)."""
    blanked = _RAW_CPP.sub(lambda m: "\n" * m.group().count("\n"), source)
    reader = TokenReader(tokenize(blanked))
    interfaces: list[XpidlInterface] = []
    while reader.more:
        attributes = _attributes(reader)
        if reader.peek() != "interface" or reader.peek(2) not in (":", "{"):
            if reader.more:
                reader.skip_statement()
            continue
        first = reader.next()
        name = reader.next()
        base = joined(reader.until("{", ";")) if reader.take(":") else ""
        interface = XpidlInterface(name.text, base, attributes, first, name)
        if reader.peek() == "{":
            body = TokenReader(reader.group())
            interface.last = reader.last
            while body.more:
                member = _member(body)
                if member is not None:
                    interface.members.append(member)
            interfaces.append(interface)
        reader.take(";")
    return interfaces


def _calls(member: XpidlMember) -> tuple[list[list[str]], list[int]]:
    """The C++ methods ``member`` is, and the parameter count of each."""
    native = member.attributes.get("binaryname") or member.name[0].upper() + member.name[1:]
    extra = sum(flag in member.attributes for flag in ("implicit_jscontext", "optional_argc"))
    returned = int("notxpcom" not in member.attributes)
    if member.kind == "attribute":
        names, counts = [[f"Get{native}"]], [returned + extra]
        if not member.readonly:
            names.append([f"Set{native}"])
            counts.append(1 + extra)
        return names, counts
    if member.type == "void":
        returned = 0
    return [[native]], [len(member.parameters) + extra + returned]


def find_xpidl_files(repo_root: Path) -> Iterator[Path]:
    """Yield every ``.idl`` file of the repository, whatever its dialect."""
    yield from find_files(repo_root, ["*.idl"])


class _FileEmitter:
    """The symbols and edges of one XPIDL file."""

    def __init__(self, rel_path: str, run_id: str) -> None:
        self.rel_path = rel_path
        self.run_id = run_id
        self.declared = FileAnalysis()
        self.edges: list[Edge] = []

    def _symbol(
        self, kind: str, name: str, first: Token, last: Token, stable_id: StableId,
        meta: dict[str, object], *, language: str = "xpidl", signature: Optional[str] = None,
    ) -> Symbol:
        return self.declared.add_symbol(Symbol(
            id=make_symbol_id(language, self.rel_path, first.line, last.line, name, kind),
            stable_id=stable_id,
            name=name,
            qualified_name=name,
            kind=kind,
            language=language,
            path=self.rel_path,
            span=Span(first.line, last.line, first.col, last.end_col),
            origin=PASS_ID,
            origin_run_id=self.run_id,
            signature=signature,
            meta=meta or None,
        ))

    def interface(self, interface: XpidlInterface) -> None:
        """The interface, its generated C++ class, its members and edges."""
        bases: dict[str, object] = {"base_classes": [interface.base]} if interface.base else {}
        declared = self._symbol(
            "interface", interface.name, interface.first, interface.last,
            scoped_stable_id(
                kind="interface", lang="xpidl", path=self.rel_path, name=interface.name,
            ),
            dict(bases),
        )
        self._symbol(
            "class", interface.name, interface.first, interface.first,
            scoped_table_stable_id(
                kind="class", lang="cpp", path=self.rel_path, name=interface.name,
            ),
            {**bases, "generated_from": interface.name}, language="cpp",
        )
        for member in interface.members:
            self._member(declared, member)

    def _member(self, interface: Symbol, member: XpidlMember) -> None:
        calls, counts = _calls(member)
        meta: dict[str, object] = {"idl": {"calls": calls, "argument_counts": counts}}
        signature = ("readonly " if member.readonly else "") + member.type
        if member.kind == "method":
            meta["parameters"] = [
                parameter_entry(name, type_) for _direction, type_, name in member.parameters
            ]
            written = ", ".join(" ".join(filter(None, p)) for p in member.parameters)
            signature = f"({written}) {member.type}"
        symbol = self._symbol(
            member.kind, f"{interface.name}.{member.name}", member.first, member.last,
            scoped_stable_id(
                kind=member.kind, lang="xpidl", path=self.rel_path, name=member.name,
                scope=(interface.name,), arity=declared_arity(meta),
            ),
            meta, signature=signature,
        )
        self.edges.append(Edge.create(
            src=interface.id, dst=symbol.id, edge_type="contains",
            evidence_type="enclosing_scope", line=member.first.line,
            origin=PASS_ID, origin_run_id=self.run_id,
        ))

    def includes(self, source: str, by_name: dict[str, list[str]]) -> None:
        """The ``imports`` edges of the file's ``#include`` lines.

        Each line number counts on from the previous include's, so the text is
        counted once however many includes it has."""
        line, counted = 1, 0
        for match in _INCLUDE.finditer(source):
            line += source.count("\n", counted, match.start(1))
            counted = match.start(1)
            found = included_file(self.rel_path, match[1], by_name)
            self.edges.append(Edge.create(
                src=make_file_id("xpidl", self.rel_path),
                dst=make_file_id("xpidl", found) if found
                else make_module_import_dst("xpidl", match[1]),
                edge_type="imports", evidence_type="ast_import",
                line=line,
                is_resolved=found is not None, origin=PASS_ID, origin_run_id=self.run_id,
            ))


@register_analyzer("xpidl", language_state="no_taxonomy_spec")
def analyze_xpidl(repo_root: Path) -> AnalysisResult:
    """Analyze every XPIDL file of a repository (module docstring)."""
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)
    started = time.monotonic()
    sources = {
        path: source
        for path, source in read_files(run, find_xpidl_files(repo_root), repo_root).items()
        if is_xpidl(source)
    }
    by_name: dict[str, list[str]] = defaultdict(list)
    for rel_path in sources:
        by_name[posixpath.basename(rel_path)].append(rel_path)
    symbols: list[Symbol] = []
    edges: list[Edge] = []

    def emitted(rel_path: str, source: str) -> _FileEmitter:
        emitter = _FileEmitter(rel_path, run.execution_id)
        emitter.includes(source, by_name)
        for interface in parse_xpidl(source):
            emitter.interface(interface)
        return emitter

    emitters = each_file(run, sources, emitted)
    for emitter in emitters.values():
        symbols.extend(emitter.declared.symbols)
        edges.extend(emitter.edges)
    run.files_analyzed = len(emitters)
    run.duration_ms = int((time.monotonic() - started) * 1000)
    claim_declaration_silence(run, symbols, symbols, edges)
    return AnalysisResult(symbols=symbols, edges=edges, run=run)
