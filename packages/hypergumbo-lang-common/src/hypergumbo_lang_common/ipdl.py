# SPDX-License-Identifier: AGPL-3.0-or-later
"""IPDL (Gecko inter-process protocol) analyzer: a hand-written parser.

An ``.ipdl`` file declares a protocol between two processes; a build turns it
into C++: two base classes (``PFooParent``, ``PFooChild``), a ``SendBar``
method on the side that may send ``Bar``, and the dispatch that calls
``RecvBar`` on the other side. Without the build that C++ is not in the tree,
so a C++ analyzer sees a ``RecvBar`` nobody calls and a class whose base does
not exist. This analyzer reads the declarations themselves.

What it emits
-------------
- ``protocol``: one per protocol, named as written (``PFoo``).
- ``method``: one per message, named ``PFoo::Bar``. Its
  ``meta["idl"]`` holds ``received_by`` (the sides whose ``Recv`` runs:
  ``parent`` for a message of a ``parent:`` block, both for ``both:``), the
  ``sync`` keyword, the ``returns`` types, ``cpp_types`` (the C++ type of each
  parameter and return value, read through the file's ``using`` lines) and,
  for a message named after a protocol (``async PFooOp(...)``: the
  constructor of a managed actor), ``constructs``. A ``[Tainted]`` message has
  that in ``meta["access_attributes"]``.
- ``struct`` / ``union``, with their fields in the signature.
- ``class``, in C++: the two generated base classes of each protocol, at the
  protocol's line, with ``meta["generated_from"]`` naming the protocol. They
  are C++ declarations whose only text is the ``.ipdl`` file, and they are
  what ``class FooParent : public PFooParent`` derives from: the
  inheritance linker binds the base by name.
- ``contains`` edges from a protocol to its messages, and ``imports`` edges
  for ``include protocol PFoo;`` / ``include Foo;`` / ``include "x.h";``.

The edges between messages and C++ code are the linker's
(``linkers/ipdl_actor.py``), which reads ``meta["idl"]``.

How It Works
------------
:func:`parse_ipdl` is a recursive-descent parser over
:mod:`._idl_text` tokens: no tree-sitter grammar for IPDL ships in the
language pack, and the language is small (a preamble, namespaces, and three
kinds of block). Keywords that only modify a declaration (``nested(upto
inside_cpow)``, ``prio(high)``, ``[ManualDealloc]``) are read past or kept as
attributes. A statement the parser does not know is skipped to its ``;``, so a
newer keyword costs one message, not the file. Both branches of a ``#if`` are
read (:mod:`._idl_text`).

An ``include`` names a file by base name alone; the search path is the
build's. It binds by :func:`._idl_text.included_file`, else to the stand-in for
the name as written.
"""
from __future__ import annotations

import posixpath
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional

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
    declared_arity_stable_id,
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

PASS_ID = make_pass_id("ipdl")

#: The message keywords; ``intr`` and ``rpc`` are historical spellings.
_SYNC = frozenset({"async", "sync", "intr", "rpc"})
#: Words that may stand before ``protocol`` or a message and take no name.
_MODIFIERS = frozenset({"nested", "prio", "compress", "tainted", "replyprio", "refcounted"})
#: Which sides RECEIVE the messages of each block.
_RECEIVERS = {"parent": ("parent",), "child": ("child",), "both": ("parent", "child")}


@dataclass
class IpdlMessage:
    """One message: its name, parameters and return values as (type, name)."""

    name: str
    sync: str
    received_by: tuple[str, ...]
    params: list[tuple[str, str]]
    returns: list[tuple[str, str]]
    first: Token
    last: Token
    #: ``Tainted`` or the older ``tainted``: the receiver must validate it.
    access: list[str] = field(default_factory=list)


@dataclass
class IpdlBlock:
    """A ``protocol``, ``struct`` or ``union``."""

    kind: str
    name: str
    namespace: tuple[str, ...]
    attributes: dict[str, str]
    first: Token
    last: Token
    managers: list[str] = field(default_factory=list)
    manages: list[str] = field(default_factory=list)
    messages: list[IpdlMessage] = field(default_factory=list)
    fields: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class IpdlInclude:
    """One ``include``: the file name it means, and its line."""

    target: str
    line: int


@dataclass
class IpdlFile:
    """What one ``.ipdl`` / ``.ipdlh`` file declares."""

    blocks: list[IpdlBlock] = field(default_factory=list)
    includes: list[IpdlInclude] = field(default_factory=list)
    #: ``using mozilla::TimeDuration from ...``: the C++ type each short name
    #: is, a ``[RefCounted]`` one as the pointer its serializer is written for.
    cpp_types: dict[str, str] = field(default_factory=dict)


def _attributes(reader: TokenReader) -> dict[str, str]:
    """Every ``[Name, Name=value]`` list at the cursor, strings unquoted."""
    found: dict[str, str] = {}
    while reader.peek() == "[":
        for part in split_at_commas(reader.group()):
            value = joined(part[2:]).strip('"') if len(part) > 2 else ""
            found[part[0].text] = value
    return found


def _typed_names(tokens: list[Token]) -> list[tuple[str, str]]:
    """``nsID aId, bool? b`` as ``[("nsID", "aId"), ("bool?", "b")]``."""
    pairs: list[tuple[str, str]] = []
    for part in split_at_commas(tokens):
        reader = TokenReader(part)
        _attributes(reader)  # ``[NoTaint=allvalid] int32_t aX``
        reader.take("nullable")
        start = reader.at
        reader.qualified_name()
        if reader.peek() == "<":
            reader.group()
        while reader.peek() in ("[", "?"):
            if reader.peek() == "[":
                reader.group()
            else:
                reader.next()
        written = joined(part[start:reader.at])
        name = reader.word()
        pairs.append((written, name.text if name else ""))
    return pairs


def _message(
    reader: TokenReader, received_by: tuple[str, ...],
) -> Optional[IpdlMessage]:
    """The message at the cursor, read to its ``;``; ``None`` when the
    statement is not one (it is skipped)."""
    access = [name for name in _attributes(reader) if name == "Tainted"]
    first = reader.tokens[reader.at] if reader.more else reader.last
    sync = ""
    while reader.peek() in _SYNC or reader.peek() in _MODIFIERS:
        word = reader.next().text
        if word in _SYNC:
            sync = word
        elif word == "tainted":
            access.append(word)
        elif reader.peek() == "(":
            reader.group()
    name = reader.word()
    if not sync or name is None or reader.peek() != "(":
        reader.skip_statement()
        return None
    params = _typed_names(reader.group())
    returns: list[tuple[str, str]] = []
    if reader.take("returns") and reader.peek() == "(":
        returns = _typed_names(reader.group())
    reader.until(";", "}")
    reader.take(";")
    return IpdlMessage(
        name.text, sync, received_by, params, returns, first, reader.last, access,
    )


def _protocol_body(block: IpdlBlock, reader: TokenReader) -> None:
    """Fill ``block`` from the tokens between a protocol's braces."""
    received_by: tuple[str, ...] = ()
    while reader.more:
        head = reader.peek()
        if head in _RECEIVERS and reader.peek(1) == ":":
            received_by = _RECEIVERS[head]
            reader.at += 2
        elif head in ("manager", "managers"):
            reader.next()
            names = joined(reader.until(";")).split(" or ")
            block.managers.extend(name.strip() for name in names)
            reader.take(";")
        elif head == "manages":
            reader.next()
            block.manages.append(joined(reader.until(";")))
            reader.take(";")
        else:
            message = _message(reader, received_by)
            if message is not None:
                block.messages.append(message)


def _members(kind: str, reader: TokenReader) -> list[tuple[str, str]]:
    """A struct's ``type name;`` fields, or a union's ``type;`` arms."""
    fields: list[tuple[str, str]] = []
    while reader.more:
        _attributes(reader)
        fields.extend(_typed_names(reader.until(";")))
        reader.take(";")
    return fields if kind == "struct" else [(type_, "") for type_, _name in fields]


def _using(reader: TokenReader, attributes: dict[str, str], parsed: IpdlFile) -> None:
    """``using class mozilla::X from "X.h";``, from the word after ``using``."""
    if reader.peek() in ("class", "struct", "union") and reader.peek(1) != "from":
        reader.next()
    written = reader.qualified_name().removeprefix("::")
    if reader.peek() == "from" and written:
        parsed.cpp_types[written.rpartition("::")[2]] = (
            written + ("*" if "RefCounted" in attributes else "")
        )
    reader.skip_statement()


def _block(
    reader: TokenReader, namespace: tuple[str, ...], attributes: dict[str, str],
) -> Optional[IpdlBlock]:
    """The block at the cursor, or ``None`` when it is not one (skipped)."""
    first = reader.tokens[reader.at] if reader.more else reader.last
    while reader.peek() in _SYNC or reader.peek() in _MODIFIERS:
        reader.next()
        if reader.peek() == "(":
            reader.group()
    kind = reader.peek()
    if kind not in ("protocol", "struct", "union") or reader.peek(2) != "{":
        reader.skip_statement()
        return None
    reader.next()
    block = IpdlBlock(
        kind, reader.next().text, namespace, attributes, first, reader.last,
    )
    body = TokenReader(reader.group())
    if kind == "protocol":
        _protocol_body(block, body)
    else:
        block.fields = _members(kind, body)
    block.last = reader.last
    reader.take(";")
    return block


def _include(reader: TokenReader) -> IpdlInclude:
    """``include protocol PFoo;`` (PFoo.ipdl), ``include Foo;`` (Foo.ipdlh) or
    ``include "x.h";``, from the word after ``include``."""
    line = reader.last.line
    suffix = ".ipdl" if reader.take("protocol") else ".ipdlh"
    written = joined(reader.until(";"))
    reader.take(";")
    return IpdlInclude(written.strip('"') if written.startswith('"') else written + suffix, line)


def parse_ipdl(source: str) -> IpdlFile:
    """The declarations of one IPDL file (module docstring)."""
    parsed = IpdlFile()
    reader = TokenReader(tokenize(source))
    scopes: list[tuple[str, ...]] = []
    while reader.more:
        if reader.take("include"):
            parsed.includes.append(_include(reader))
        elif reader.take("namespace"):
            scopes.append(tuple(reader.qualified_name().split("::")))
            reader.take("{")
        elif reader.take("}"):
            if scopes:
                scopes.pop()
            reader.take(";")
        else:
            attributes = _attributes(reader)
            if reader.take("using"):
                _using(reader, attributes, parsed)
                continue
            block = _block(
                reader, tuple(name for scope in scopes for name in scope), attributes,
            )
            if block is not None:
                parsed.blocks.append(block)
    return parsed


def find_ipdl_files(repo_root: Path) -> Iterator[Path]:
    """Yield every ``.ipdl`` and ``.ipdlh`` file of the repository."""
    yield from find_files(repo_root, ["*.ipdl", "*.ipdlh"])


def _written(pairs: list[tuple[str, str]]) -> str:
    """``(nsID aId, bool ok)`` for a signature."""
    return "(" + ", ".join(f"{type_} {name}".rstrip() for type_, name in pairs) + ")"


class _FileEmitter:
    """The symbols and edges of one parsed file."""

    def __init__(self, rel_path: str, run_id: str, cpp_types: dict[str, str]) -> None:
        self.rel_path = rel_path
        self.cpp_types = cpp_types
        self.run_id = run_id
        self.declared = FileAnalysis()
        self.edges: list[Edge] = []

    def _symbol(
        self, *, name: str, qualified_name: str, kind: str, stable_id: StableId,
        first: Token, last: Token, language: str = "ipdl",
        signature: Optional[str] = None, meta: Optional[dict[str, object]] = None,
    ) -> Symbol:
        return self.declared.add_symbol(Symbol(
            id=make_symbol_id(language, self.rel_path, first.line, last.line, name, kind),
            stable_id=stable_id,
            name=name,
            qualified_name=qualified_name,
            kind=kind,
            language=language,
            path=self.rel_path,
            span=Span(first.line, last.line, first.col, last.end_col),
            origin=PASS_ID,
            origin_run_id=self.run_id,
            signature=signature,
            meta=meta,
        ))

    def _block_id(self, block: IpdlBlock) -> StableId:
        return scoped_stable_id(
            kind=block.kind, lang="ipdl", path=self.rel_path, name=block.name,
            scope=block.namespace,
        )

    def emit_block(self, block: IpdlBlock, protocol_names: frozenset[str]) -> None:
        """The symbol of one block; for a protocol also its messages, its two
        generated base classes and the ``contains`` edges."""
        qualified = "::".join((*block.namespace, block.name))
        if block.kind != "protocol":
            self._symbol(
                name=block.name, qualified_name=qualified, kind=block.kind,
                stable_id=self._block_id(block),
                first=block.first, last=block.last,
                signature=_written(block.fields),
            )
            return
        protocol = self._symbol(
            name=block.name, qualified_name=qualified, kind="protocol",
            stable_id=self._block_id(block),
            first=block.first, last=block.last,
            meta={"idl": {
                "managers": block.managers,
                "manages": block.manages,
                "parent_impl": block.attributes.get("ParentImpl", ""),
                "child_impl": block.attributes.get("ChildImpl", ""),
            }},
        )
        for side in ("Parent", "Child"):
            name = block.name + side
            self._symbol(
                name=name, qualified_name=qualified + side, kind="class",
                stable_id=scoped_table_stable_id(
                    kind="class", lang="cpp", path=self.rel_path, name=name,
                    scope=block.namespace,
                ),
                first=block.first, last=block.first, language="cpp",
                meta={"generated_from": qualified},
            )
        for message in block.messages:
            self._message(protocol, qualified, message, protocol_names)

    def _message(
        self, protocol: Symbol, scope: str, message: IpdlMessage,
        protocol_names: frozenset[str],
    ) -> None:
        idl: dict[str, object] = {
            "received_by": list(message.received_by),
            "sync": message.sync,
            "returns": [type_ for type_, _name in message.returns],
            # What a serializer is written for: the type itself. ``T?`` and
            # ``T[]`` are serialized as a Maybe / an array of it.
            "cpp_types": list(dict.fromkeys(
                self.cpp_types.get(type_, type_)
                for type_, _name in (*message.params, *message.returns)
                if not type_.endswith(("?", "]"))
            )),
        }
        if message.name in protocol_names:
            idl["constructs"] = message.name
        meta: dict[str, object] = {
            "parameters": [parameter_entry(name, type_) for type_, name in message.params],
            "idl": idl,
        }
        if message.access:
            meta["access_attributes"] = message.access
        signature = _written(message.params)
        if message.returns:
            signature += " returns " + _written(message.returns)
        qualified = f"{scope}::{message.name}"
        symbol = self._symbol(
            name=f"{protocol.name}::{message.name}", qualified_name=qualified,
            kind="method",
            stable_id=declared_arity_stable_id(
                kind="method", lang="ipdl", path=self.rel_path, name=message.name,
                qualified_name=qualified, arity=declared_arity(meta),
            ),
            first=message.first, last=message.last, signature=signature, meta=meta,
        )
        self.edges.append(Edge.create(
            src=protocol.id, dst=symbol.id, edge_type="contains",
            evidence_type="enclosing_scope", line=message.first.line,
            origin=PASS_ID, origin_run_id=self.run_id,
        ))

    def emit_include(self, include: IpdlInclude, by_name: dict[str, list[str]]) -> None:
        """The ``imports`` edge of one include (module docstring)."""
        found = included_file(self.rel_path, include.target, by_name)
        self.edges.append(Edge.create(
            src=make_file_id("ipdl", self.rel_path),
            dst=make_file_id("ipdl", found) if found
            else make_module_import_dst("ipdl", include.target),
            edge_type="imports", evidence_type="ast_import", line=include.line,
            is_resolved=found is not None, origin=PASS_ID, origin_run_id=self.run_id,
        ))


@register_analyzer("ipdl")
def analyze_ipdl(repo_root: Path) -> AnalysisResult:
    """Analyze every IPDL file of a repository (module docstring)."""
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)
    started = time.monotonic()
    files = each_file(
        run, read_files(run, find_ipdl_files(repo_root), repo_root),
        lambda _path, text: parse_ipdl(text),
    )
    by_name: dict[str, list[str]] = defaultdict(list)
    for rel_path in files:
        by_name[posixpath.basename(rel_path)].append(rel_path)
    symbols: list[Symbol] = []
    edges: list[Edge] = []

    def emitted(rel_path: str, parsed: IpdlFile) -> _FileEmitter:
        emitter = _FileEmitter(rel_path, run.execution_id, parsed.cpp_types)
        # A constructor message is named after a protocol of this file or one
        # it includes; the include alone is enough, the file may be elsewhere.
        protocol_names = frozenset(
            block.name for block in parsed.blocks if block.kind == "protocol"
        ) | frozenset(
            posixpath.splitext(include.target)[0] for include in parsed.includes
            if include.target.endswith(".ipdl")
        )
        for include in parsed.includes:
            emitter.emit_include(include, by_name)
        for block in parsed.blocks:
            emitter.emit_block(block, protocol_names)
        return emitter

    emitters = each_file(run, files, emitted)
    for emitter in emitters.values():
        symbols.extend(emitter.declared.symbols)
        edges.extend(emitter.edges)

    run.files_analyzed = len(emitters)
    run.duration_ms = int((time.monotonic() - started) * 1000)
    claim_declaration_silence(run, symbols, symbols, edges)
    return AnalysisResult(symbols=symbols, edges=edges, run=run)
