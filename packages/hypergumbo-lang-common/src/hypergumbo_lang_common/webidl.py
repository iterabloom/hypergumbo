# SPDX-License-Identifier: AGPL-3.0-or-later
"""WebIDL analyzer: a hand-written parser, and the C++ names Gecko binds to.

A ``.webidl`` file declares what script sees (``foo.open(name)``); a build
generates the C++ between the script engine and the class that implements it.
Without the build no line of the tree calls ``Foo::Open``. This
analyzer reads the declarations and works out, by the generator's own naming
rules, which C++ method each member runs; the linker
(``linkers/webidl_binding.py``) looks those methods up.

What it emits
-------------
- ``interface`` (a ``callback interface`` too), ``mixin``, ``namespace``: one
  symbol per declaration, a ``partial`` one included, and an ``extends`` edge
  for ``interface A : B`` (:func:`_extends_edges`). The edge is made here and
  not from ``base_classes`` by the inheritance linker: a name has one whole
  declaration and any number of partial ones, which only this pass tells apart.
- ``method`` / ``attribute`` / ``constructor``: the members, named
  ``Foo.open``.
- ``struct`` for a dictionary and ``enum`` for an enum.
- ``contains`` edges from a container to its members.

Constants, ``iterable`` / ``maplike`` / ``setlike`` declarations, typedefs and
callback types get no symbol.

The C++ side of a member
------------------------
``meta["idl"]`` holds, on a container, ``native_types``: the C++ classes whose
methods its members run. That is ``nativeType`` from ``Bindings.conf`` when the
interface has an entry, else ``mozilla::dom::<Interface>``; for a mixin, the
class of every interface that includes it. It is empty, so nothing links, for a
callback interface and a ``[JSImplementation]`` one (no C++ class), for an
entry whose ``nativeType`` is not a literal, and for a name two files of
production code both declare.

On a member, ``calls``: one list of names per C++ call, by the rules of
``dom/bindings/Codegen.py``:

- an operation ``match`` runs ``Match``; ``[BinaryName="x"]`` replaces the name
  before it is capitalized;
- an attribute getter ``foo`` runs ``GetFoo`` when its type is nullable, when
  it can throw (``[Throws]``, ``[GetterThrows]``, ``[CanOOM]``, ``[GetterCanOOM]``), or when the value comes back
  through an out parameter (a string, sequence, record, union, dictionary,
  ``any``, ``object``, buffer); otherwise ``Foo``. A type no file of the tree
  declares may be either, and the list then holds both names;
- a writable attribute also runs ``SetFoo``;
- a constructor runs the static ``Constructor``, except ``[HTMLConstructor]``;
- ``stringifier`` runs ``Stringify``; an unnamed ``getter`` / ``setter`` /
  ``deleter`` runs ``IndexedGetter`` or ``NamedGetter`` (and so on) by its
  first parameter. A named one is an ordinary operation.

``arg_types`` (typedefs resolved; an attribute's one type, which its setter
takes), ``results`` (:meth:`_Names.results`, one per call) and ``static`` let
the linker tell whether a C++ method can be the one called.

Typedefs and the kinds of declarations are read per file
(:meth:`_Bindings.names`): a production member reads production files only,
and a test file its own first, then production's, then the other test files'.
WebIDL has one global name space, but test files are a build of their own, and
a ``typedef long Label;`` there does not rename a production getter.

``Bindings.conf`` is a Python program. It is parsed (``ast``), never run: the
literal dictionaries assigned to or merged into ``DOMInterfaces`` are read, in
whatever branch they stand.

Who may call it
---------------
``meta["access_attributes"]`` holds ``[ChromeOnly]``, ``[Pref]``, ``[Func]``,
``[SecureContext]``, ``[Exposed]``, ``[NeedsCallerType]``,
``[NeedsSubjectPrincipal]``, ``[GetterNeedsSubjectPrincipal]`` and
``[SetterNeedsSubjectPrincipal]`` as written (:meth:`_Bindings.member_access`). What
``Bindings.conf`` or the C++ adds is not there.

How It Works
------------
:func:`parse_webidl` is a recursive-descent parser over :mod:`._idl_text`
tokens (no WebIDL grammar ships in the language pack). All files are parsed
first, since a typedef, a dictionary or an ``includes`` statement in one file
decides the C++ names of a member in another. An unknown statement is skipped
to its ``;``.
"""
from __future__ import annotations

import ast
import time
from collections import ChainMap, defaultdict
from collections.abc import Iterator, MutableMapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    claim_declaration_silence,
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
)
from hypergumbo_core.paths import is_test_file

from ._idl_text import (
    Token,
    TokenReader,
    each_file,
    joined,
    read_files,
    split_at_commas,
    tokenize,
)

PASS_ID = make_pass_id("webidl")

_SPECIAL = frozenset({"getter", "setter", "deleter", "legacycaller"})
_COLLECTIONS = frozenset({"iterable", "async_iterable", "maplike", "setlike"})
_CONTAINERS = {"interface": "interface", "mixin": "mixin", "namespace": "namespace"}
#: Built-in types whose C++ getter returns the value itself.
_RETURNED = frozenset({
    "boolean", "byte", "octet", "bigint", "short", "unsigned short", "long",
    "unsigned long", "long long", "unsigned long long", "float", "double",
    "unrestricted float", "unrestricted double", "undefined", "Promise",
})
#: Built-in types whose C++ getter fills an out parameter.
_FILLED = frozenset({
    "DOMString", "USVString", "UTF8String", "ByteString", "any", "object",
    "sequence", "record", "ObservableArray", "FrozenArray", "ArrayBuffer",
    "ArrayBufferView", "BufferSource", "Uint8Array", "Uint8ClampedArray",
    "Uint16Array", "Uint32Array", "Int8Array", "Int16Array", "Int32Array",
    "Float32Array", "Float64Array", "BigInt64Array", "BigUint64Array",
    "DataView",
})


#: Of those, the ones some C++ returns as a pointer to a script object.
_HANDLES = frozenset({
    "object", "ArrayBuffer", "ArrayBufferView", "BufferSource", "DataView", "Uint8Array",
    "Uint8ClampedArray", "Uint16Array", "Uint32Array", "Int8Array", "Int16Array", "Int32Array",
    "Float32Array", "Float64Array", "BigInt64Array", "BigUint64Array",
})
#: The attributes that say who may call a declaration.
_ACCESS = (
    "ChromeOnly", "Pref", "Func", "SecureContext", "Exposed", "NeedsCallerType",
    "NeedsSubjectPrincipal", "GetterNeedsSubjectPrincipal", "SetterNeedsSubjectPrincipal",
)
#: Of those, what an interface hands down to its members.
_HANDED_DOWN = ("SecureContext", "Exposed")
#: What makes the generated getter report a failure, and so ``GetFoo``.
_MAY_FAIL = frozenset({"Throws", "GetterThrows", "CanOOM", "GetterCanOOM"})


@dataclass
class IdlArgument:
    """One operation argument."""

    type: str
    name: str
    default: bool
    variadic: bool


@dataclass
class IdlMember:
    """An operation, attribute or constructor."""

    kind: str
    name: str
    type: str
    attributes: dict[str, str]
    first: Token
    last: Token
    arguments: list[IdlArgument] = field(default_factory=list)
    static: bool = False
    readonly: bool = False
    special: str = ""


@dataclass
class IdlDeclaration:
    """An interface, mixin, namespace, dictionary or enum."""

    kind: str
    name: str
    attributes: dict[str, str]
    first: Token
    last: Token
    partial: bool = False
    callback: bool = False
    base: str = ""
    members: list[IdlMember] = field(default_factory=list)
    fields: list[str] = field(default_factory=list)


@dataclass
class IdlFile:
    """What one ``.webidl`` file declares."""

    declarations: list[IdlDeclaration] = field(default_factory=list)
    typedefs: dict[str, str] = field(default_factory=dict)
    #: ``(interface, mixin)`` of each ``A includes B;``.
    includes: list[tuple[str, str]] = field(default_factory=list)


def _attributes(reader: TokenReader) -> dict[str, str]:
    """The ``[Name, Name=value]`` lists at the cursor, strings unquoted."""
    found: dict[str, str] = {}
    while reader.peek() == "[":
        for part in split_at_commas(reader.group()):
            found[part[0].text] = joined(part[2:]).strip('"')
    return found


def _type(reader: TokenReader) -> str:
    """The type at the cursor, as written: ``sequence<Foo>?``, ``(A or B)``."""
    _attributes(reader)
    start = reader.at
    if reader.peek() == "(":
        reader.group()
    else:
        while (word := reader.word()) is not None:
            if word.text not in ("unsigned", "unrestricted") and (
                word.text != "long" or reader.peek() != "long"
            ):
                break
        if reader.peek() == "<":
            reader.group()
    reader.take("?")
    return joined(reader.tokens[start:reader.at])


def _arguments(tokens: list[Token]) -> list[IdlArgument]:
    """``optional DOMString name = "", any... rest``."""
    found: list[IdlArgument] = []
    for part in split_at_commas(tokens):
        reader = TokenReader(part)
        _attributes(reader)
        optional = reader.take("optional")
        written = _type(reader)
        variadic = reader.take("...")
        name = reader.word()
        found.append(IdlArgument(written, name.text if name else "", optional, variadic))
    return found


def _member(reader: TokenReader) -> Optional[IdlMember]:
    """The member at the cursor, read past its ``;``; ``None`` for one that
    gets no symbol (a constant, ``iterable<>``) or is not understood."""
    attributes = _attributes(reader)
    if not reader.more:
        return None
    first = reader.tokens[reader.at]
    if reader.peek() == "constructor" and reader.peek(1) == "(":
        reader.next()
        member = IdlMember("constructor", "constructor", "", attributes, first, first)
        member.arguments = _arguments(reader.group())
        member.static = True
        return _finished(reader, member)
    static = readonly = False
    special = ""
    while True:
        head = reader.peek()
        if head in _COLLECTIONS or head in ("const", "async"):
            reader.skip_statement()
            return None
        if head == "static":
            static = True
        elif head == "readonly":
            readonly = True
        elif head in _SPECIAL or head == "stringifier":
            special = head
        elif head != "inherit":
            break
        reader.next()
    member = IdlMember("method", "", "", attributes, first, first, static=static, special=special)
    if reader.take("attribute"):
        member.kind, member.readonly = "attribute", readonly
        member.type = _type(reader)
        # ``stringifier attribute``: the attribute, which is also the string.
        member.special = ""
        name = reader.word()
        member.name = name.text if name else ""
        return _finished(reader, member)
    if special != "stringifier" or reader.peek() != ";":
        member.type = _type(reader)
        name = reader.word()
        member.name = name.text if name else ""
        if reader.peek() != "(":
            reader.skip_statement()
            return None
        member.arguments = _arguments(reader.group())
    return _finished(reader, member)


def _finished(reader: TokenReader, member: IdlMember) -> Optional[IdlMember]:
    """``member`` with its end, the cursor past the ``;``."""
    reader.until(";")
    reader.take(";")
    member.last = reader.last
    # An escaped identifier (``_interface``) is the name without the mark.
    member.name = member.name.removeprefix("_")
    return member if member.name or member.special else None


def _declaration(reader: TokenReader, parsed: IdlFile) -> None:
    """One top-level definition, added to ``parsed`` (or skipped)."""
    attributes = _attributes(reader)
    if not reader.more:
        return
    first = reader.tokens[reader.at]
    partial = reader.take("partial")
    callback = reader.peek(1) == "interface" and reader.take("callback")
    kind = reader.peek()
    if kind == "typedef":
        reader.next()
        written = _type(reader)
        if (name := reader.word()) is not None:
            parsed.typedefs[name.text] = written
        reader.skip_statement()
        return
    if reader.peek(1) == "includes":
        parsed.includes.append((kind, reader.peek(2)))
        reader.skip_statement()
        return
    if kind not in ("interface", "namespace", "dictionary", "enum") or reader.peek(2) == ";":
        reader.skip_statement()
        return
    reader.next()
    if kind == "interface" and reader.peek() == "mixin" and reader.peek(1) != "{":
        kind = reader.next().text
    name_token = reader.word()
    if name_token is None:
        reader.skip_statement()
        return
    declaration = IdlDeclaration(
        kind, name_token.text, attributes, first, name_token,
        partial=partial, callback=callback,
    )
    if reader.take(":"):
        declaration.base = joined(reader.until("{", ";"))
    if reader.peek() != "{":
        reader.skip_statement()
        return
    body = TokenReader(reader.group())
    declaration.last = reader.last
    reader.take(";")
    if kind == "enum":
        declaration.fields = [joined(part) for part in split_at_commas(body.tokens)]
    elif kind == "dictionary":
        while body.more:
            _attributes(body)
            body.take("required")
            declaration.fields.append(joined(body.until("=", ";")))
            body.until(";")
            body.take(";")
    else:
        while body.more:
            member = _member(body)
            if member is not None:
                member.static = member.static or kind == "namespace"
                declaration.members.append(member)
    parsed.declarations.append(declaration)


def parse_webidl(source: str) -> IdlFile:
    """The declarations of one WebIDL file (module docstring)."""
    parsed = IdlFile()
    reader = TokenReader(tokenize(source))
    while reader.more:
        _declaration(reader, parsed)
    return parsed


def read_bindings_conf(source: str) -> dict[str, Optional[str]]:
    """Interface name to ``nativeType`` of every ``DOMInterfaces`` entry.

    ``None`` is an entry whose ``nativeType`` is an expression; an entry with no
    ``nativeType`` is left out, since the default applies to it. The file is
    parsed and not run (module docstring); one that is not Python reads as
    empty.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {}
    found: dict[str, Optional[str]] = {}
    for node in ast.walk(tree):
        table: Optional[ast.expr] = None
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == "DOMInterfaces" for t in node.targets):
                table = node.value
        elif (
            isinstance(node, ast.Call) and node.args
            and isinstance(node.func, ast.Attribute) and node.func.attr == "update"
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "DOMInterfaces"
        ):
            table = node.args[0]
        for name, entry in _literal_items(table):
            for key, value in _literal_items(entry):
                if key == "nativeType":
                    literal = isinstance(value, ast.Constant) and isinstance(value.value, str)
                    found[name] = value.value if literal else None  # type: ignore[attr-defined]
    return found


def _literal_items(table: Optional[ast.expr]) -> Iterator[tuple[str, ast.expr]]:
    """The string-keyed items of a dict display."""
    if isinstance(table, ast.Dict):
        for key, value in zip(table.keys, table.values, strict=True):
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                yield key.value, value


def find_webidl_files(repo_root: Path) -> Iterator[Path]:
    """Yield every ``.webidl`` file of the repository."""
    yield from find_files(repo_root, ["*.webidl"])


def _access(attributes: dict[str, str]) -> dict[str, object]:
    """The ``access_attributes`` fact of a declaration, if it has one."""
    written = [
        name if not value
        else f'{name}="{value}"' if name in ("Pref", "Func") else f"{name}={value}"
        for name, value in attributes.items() if name in _ACCESS
    ]
    return {"access_attributes": written} if written else {}


class _Bindings:
    """What all files together say of the C++ side (module docstring)."""

    def __init__(self, files: dict[str, IdlFile], native: dict[str, Optional[str]]) -> None:
        self.native = native
        self.including: dict[str, list[str]] = defaultdict(list)
        self._whole: dict[str, list[IdlDeclaration]] = defaultdict(list)
        self._declared: dict[str, int] = defaultdict(int)
        self._no_class: set[str] = set()
        # Typedefs and kinds, of production files and of test files apart,
        # and each test file's own (:meth:`names`).
        production = _Names({}, {})
        tests = _Names({}, {})
        self._own: dict[str, _Names] = {}
        for path, parsed in files.items():
            in_test = is_test_file(path)
            shared = tests if in_test else production
            own = _Names(parsed.typedefs, {})
            shared.typedefs.update(parsed.typedefs)
            for interface, mixin in parsed.includes:
                self.including[mixin].append(interface)
            for declaration in parsed.declarations:
                shared.kinds.setdefault(declaration.name, declaration.kind)
                own.kinds.setdefault(declaration.name, declaration.kind)
                if declaration.callback or "JSImplementation" in declaration.attributes:
                    self._no_class.add(declaration.name)
                if not declaration.partial:
                    self._whole[declaration.name].append(declaration)
                    self._declared[declaration.name] += not in_test
            if in_test:
                self._own[path] = own
        self._production = production
        self._tests = tests

    def names(self, path: str) -> "_Names":
        """The typedefs and kinds the file ``path`` reads.

        A production file reads production files' only: a test file's
        ``typedef long Label;`` does not rename a production member. A test
        file reads its own first, then production's, then the other test
        files'.
        """
        own = self._own.get(path)
        if own is None:
            return self._production
        layers = (own, self._production, self._tests)
        return _Names(
            ChainMap(*(layer.typedefs for layer in layers)),
            ChainMap(*(layer.kinds for layer in layers)),
        )

    def member_access(
        self, declaration: IdlDeclaration, member: IdlMember,
    ) -> dict[str, object]:
        """The ``access_attributes`` of a member: its own, then what it has from
        the declaration it stands in, then, in a ``partial`` one, from the whole
        interface (``dom/bindings/parser/WebIDL.py``). A condition on the
        interface itself (``[ChromeOnly]``, ``[Pref]``) is not a member's."""
        whole = self._whole[declaration.name] if declaration.partial else []
        sources = [declaration, *(whole if len(whole) == 1 else [])]
        attributes = dict(member.attributes)
        for source in sources:
            for name in _HANDED_DOWN:
                if name in source.attributes:
                    attributes.setdefault(name, source.attributes[name])
        return _access(attributes)

    def native_types(self, declaration: IdlDeclaration) -> list[str]:
        """The C++ classes the members of ``declaration`` run on."""
        names = (
            self.including[declaration.name] if declaration.kind == "mixin"
            else [declaration.name]
        )
        return [
            native for name in dict.fromkeys(names)
            if name not in self._no_class and self._declared[name] < 2
            and (native := self.native.get(name, f"mozilla::dom::{name}")) is not None
        ]



class _Names:
    """The typedefs and the kinds of declarations one file reads
    (:meth:`_Bindings.names`), and the C++ names they give its members."""

    def __init__(self, typedefs: MutableMapping[str, str], kinds: MutableMapping[str, str]) -> None:
        self.typedefs = typedefs
        self.kinds = kinds

    def resolved(self, written: str) -> str:
        """``written`` with its typedefs read through, ``?`` kept."""
        seen: set[str] = set()
        while (name := written.rstrip("?")) in self.typedefs and name not in seen:
            seen.add(name)
            written = self.typedefs[name] + ("?" if written.endswith("?") else "")
        return written

    def _getter_is_filled(self, written: str) -> Optional[bool]:
        """Does the C++ getter of this type fill an out parameter (``GetFoo``)?
        ``None`` when no file says what the type is."""
        resolved = self.resolved(written)
        if resolved.endswith("?") or resolved.startswith("("):
            return True
        outer = resolved.partition("<")[0]
        if outer in _FILLED:
            return True
        if outer in _RETURNED:
            return False
        kind = self.kinds.get(outer)
        return None if kind is None else kind == "dictionary"

    def calls(self, member: IdlMember) -> list[list[str]]:
        """The C++ calls ``member`` makes, each as its possible names."""
        attributes = member.attributes
        if member.kind == "constructor":
            return [] if "HTMLConstructor" in attributes else [["Constructor"]]
        if not member.name:
            return [[_special_name(member, self)]]
        # ``Class::Method`` is a qualified call of ``Method``; a value that
        # names no method (``Foo::``) leaves the member's own name.
        binary = attributes.get("BinaryName", "").rpartition("::")[2]
        written = (binary or member.name).replace("-", "_")
        native = written[0].upper() + written[1:]
        if member.kind == "method":
            return [[native]]
        filled = (
            True if not _MAY_FAIL.isdisjoint(attributes)
            else self._getter_is_filled(member.type)
        )
        getter = {True: [f"Get{native}"], False: [native], None: [native, f"Get{native}"]}
        return [getter[filled], *([] if member.readonly else [[f"Set{native}"]])]

    def results(self, member: IdlMember) -> list[str]:
        """How the result of each of :meth:`calls` comes back: ``value`` (as the
        return value, or there is none), ``out`` (through a last parameter) or
        ``unknown``."""
        written = member.type or ("DOMString" if member.special == "stringifier" else "undefined")
        outer = self.resolved(written).rstrip("?").partition("<")[0]
        kind = self.kinds.get(outer)
        if outer.startswith("(") or outer in _FILLED - _HANDLES or kind == "dictionary":
            result = "out"
        elif outer in _RETURNED or kind is not None:
            result = "value"
        else:
            result = "unknown"
        return [result, "value"][:len(self.calls(member))]


def _special_name(member: IdlMember, names: _Names) -> str:
    """The C++ name of an unnamed ``stringifier`` / ``getter`` / ..."""
    if member.special == "stringifier":
        return "Stringify"
    if member.special == "legacycaller":
        return "LegacyCall"
    first = names.resolved(member.arguments[0].type) if member.arguments else ""
    which = "Indexed" if first == "unsigned long" else "Named"
    return which + member.special.capitalize()


class _FileEmitter:
    """The symbols and edges of one parsed file."""

    def __init__(self, rel_path: str, run_id: str, bindings: _Bindings) -> None:
        self.rel_path = rel_path
        self.run_id = run_id
        self.bindings = bindings
        self.names = bindings.names(rel_path)
        self.declared = FileAnalysis()
        self.edges: list[Edge] = []
        self.containers: list[tuple[Symbol, IdlDeclaration]] = []

    def _symbol(
        self, kind: str, name: str, first: Token, last: Token, stable_id: StableId,
        signature: Optional[str], meta: dict[str, object], static: bool = False,
    ) -> Symbol:
        return self.declared.add_symbol(Symbol(
            id=make_symbol_id("webidl", self.rel_path, first.line, last.line, name, kind),
            stable_id=stable_id,
            name=name,
            qualified_name=name,
            kind=kind,
            language="webidl",
            path=self.rel_path,
            span=Span(first.line, last.line, first.col, last.end_col),
            origin=PASS_ID,
            origin_run_id=self.run_id,
            signature=signature,
            modifiers=["static"] if static else [],
            meta=meta or None,
        ))

    def declaration(self, declaration: IdlDeclaration) -> None:
        """The symbol of one definition, its members and ``contains`` edges."""
        kind = {"dictionary": "struct"}.get(declaration.kind, declaration.kind)
        meta: dict[str, object] = {}
        if declaration.kind in _CONTAINERS:
            meta["idl"] = {
                "native_types": self.bindings.native_types(declaration),
                "partial": declaration.partial,
            }
            meta.update(_access(declaration.attributes))
        container = self._symbol(
            kind, declaration.name, declaration.first, declaration.last,
            scoped_stable_id(
                kind=kind, lang="webidl", path=self.rel_path, name=declaration.name,
            ),
            "{" + ", ".join(declaration.fields) + "}" if declaration.fields else None, meta,
        )
        self.containers.append((container, declaration))
        for member in declaration.members:
            self._member(container, declaration, member)

    def _member(
        self, container: Symbol, declaration: IdlDeclaration, member: IdlMember,
    ) -> None:
        name = member.name or member.special
        meta: dict[str, object] = {"idl": {
            "calls": self.names.calls(member),
            "arg_types": [
                self.names.resolved(written) for written in (
                    [member.type] if member.kind == "attribute"
                    else [a.type for a in member.arguments]
                )
            ],
            "results": self.names.results(member),
            "static": member.static,
        }}
        meta.update(self.bindings.member_access(declaration, member))
        if member.kind == "attribute":
            signature = ("readonly " if member.readonly else "") + member.type
        else:
            meta["parameters"] = [
                parameter_entry(a.name, a.type, default=a.default, variadic=a.variadic)
                for a in member.arguments
            ]
            written = ", ".join(
                f"{'optional ' if a.default else ''}{a.type}{'...' if a.variadic else ''} {a.name}"
                for a in member.arguments
            )
            signature = f"({written}) {member.type}".rstrip()
        symbol = self._symbol(
            member.kind, f"{container.name}.{name}", member.first, member.last,
            scoped_stable_id(
                kind=member.kind, lang="webidl", path=self.rel_path, name=name,
                scope=(container.name,), arity=declared_arity(meta),
            ),
            signature, meta, static=member.static,
        )
        self.edges.append(Edge.create(
            src=container.id, dst=symbol.id, edge_type="contains",
            evidence_type="enclosing_scope", line=member.first.line,
            origin=PASS_ID, origin_run_id=self.run_id,
        ))


def _extends_edges(
    containers: list[tuple[Symbol, IdlDeclaration]], run_id: str,
) -> list[Edge]:
    """``interface A : B``, each to the one declaration ``B`` is.

    ``B`` is one whole (not ``partial``) declaration of production code, or,
    for a test file, of that same file first. A base no file or more than one
    declares has no edge.
    """
    whole: dict[tuple[str, str], list[Symbol]] = defaultdict(list)
    for symbol, declaration in containers:
        if not declaration.partial:
            whole[symbol.path, symbol.name].append(symbol)
            if not is_test_file(symbol.path):
                whole["", symbol.name].append(symbol)
    edges: list[Edge] = []
    for symbol, declaration in containers:
        if not declaration.base:
            continue
        own = whole.get((symbol.path, declaration.base), [])
        found = own or whole.get(("", declaration.base), [])
        if len(found) == 1:
            edges.append(Edge.create(
                src=symbol.id, dst=found[0].id, edge_type="extends",
                evidence_type="ast_extends", line=declaration.first.line,
                origin=PASS_ID, origin_run_id=run_id,
            ))
    return edges


@register_analyzer("webidl")
def analyze_webidl(repo_root: Path) -> AnalysisResult:
    """Analyze every WebIDL file of a repository (module docstring)."""
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)
    started = time.monotonic()
    files = each_file(
        run, read_files(run, find_webidl_files(repo_root), repo_root),
        lambda _path, text: parse_webidl(text),
    )
    native: dict[str, Optional[str]] = {}
    if files:
        conf = read_files(run, find_files(repo_root, ["Bindings.conf"]), repo_root)
        for table in each_file(run, conf, lambda _path, text: read_bindings_conf(text)).values():
            native.update(table)
    bindings = _Bindings(files, native)
    symbols: list[Symbol] = []
    edges: list[Edge] = []
    containers: list[tuple[Symbol, IdlDeclaration]] = []

    def emitted(rel_path: str, parsed: IdlFile) -> _FileEmitter:
        emitter = _FileEmitter(rel_path, run.execution_id, bindings)
        for declaration in parsed.declarations:
            emitter.declaration(declaration)
        return emitter

    emitters = each_file(run, files, emitted)
    for emitter in emitters.values():
        symbols.extend(emitter.declared.symbols)
        edges.extend(emitter.edges)
        containers.extend(emitter.containers)
    edges.extend(_extends_edges(containers, run.execution_id))
    run.files_analyzed = len(emitters)
    run.duration_ms = int((time.monotonic() - started) * 1000)
    claim_declaration_silence(run, symbols, symbols, edges)
    return AnalysisResult(symbols=symbols, edges=edges, run=run)
