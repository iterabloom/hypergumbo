# SPDX-License-Identifier: AGPL-3.0-or-later
"""What Gecko's XPCOM and cycle-collection macros declare in a C++ class.

hypergumbo runs no preprocessor, so ``NS_DECL_ISUPPORTS`` in a class body,
``NS_IMPL_ISUPPORTS(Foo, nsIFoo)`` at namespace scope and the rest of
XPCOM's boilerplate are names tree-sitter-cpp cannot expand. Two things go
wrong without this module:

- The parse. A class-body macro written without ``;`` (the usual way) glues
  itself to the next member: ``NS_DECL_ISUPPORTS`` then ``explicit Foo(int);``
  reads as an ``ERROR`` or as one declaration whose type is the macro, and
  the member after it is lost or starts at the macro's line.
- The methods. ``Foo::QueryInterface``, ``Foo::AddRef``, ``Foo::Release``
  and the cycle collector's ``Foo::cycleCollection::TraverseNative`` /
  ``Unlink`` exist in the program and in no symbol.

How it works
------------
:data:`XPCOM_MACROS` is the ONE table of what each macro means: where it is
written (a class body or namespace scope), which argument names the class,
which members it only DECLARES in the class (``override``) and which it
DEFINES. It follows XPCOM's own headers, not counts of use in any tree:
every macro they define that a class body or a file calls to declare or
define members is in it (a test compares the table with those headers'
macro names). Families of entry and section macros that only fill a body the
table already accounts for (``NS_INTERFACE_MAP_ENTRY*``,
``NS_IMPL_CYCLE_COLLECTION_TRAVERSE(mField)``) are matched by prefix
(:data:`XPCOM_BLANK_PREFIXES`), and ``NS_DECL_NSIFOO`` by its pattern.

1. :func:`xpcom_macro_calls` finds every call of a table macro outside
   comments, strings and preprocessor directive lines, with its arguments.
2. :func:`xpcom_blanked` blanks those calls byte for byte (newlines kept), and
   ``CppAnalyzer.parse_source`` parses that text (:func:`xpcom_parse`, which
   also applies the analyzer's class-head macro respelling), so the members
   after a macro parse as they are written. The analyzer still reads every
   name from the file's own bytes.
3. :func:`xpcom_members` says what each call yields, for the analyzer to emit:
   a member DEFINED by the macro becomes a ``method`` symbol at the macro's
   line (``meta.expanded_from_macro`` names the macro, ``runs_with_type`` is
   ``trait_impl``: smart pointers and the cycle collector call it on values
   of the class, with no call expression in the tree, so the dead-code walk
   reaches it from the constructed class instead of listing it); a member
   only DECLARED joins the class's ``virtual_members`` / ``override_members``,
   the same facts an ``override`` written by hand gives; ``NS_DECL_NSIFOO``
   names the interface in the class's ``declares_interfaces`` when a written
   base spells it (``nsIFoo``, compared without case).

Declarations get no symbol, as everywhere in the C++ analyzer: the symbol of
``QueryInterface`` is at ``NS_IMPL_ISUPPORTS`` (or a hand-written
``NS_IMETHODIMP Foo::QueryInterface``), never at ``NS_DECL_ISUPPORTS``. A
member the file already defines by hand under the same qualified name is not
emitted a second time.

When a tree has its own macro of one of these names
---------------------------------------------------
The table applies unless the analyzed tree ``#define``s the macro in a file
that is not one of XPCOM's own headers (:data:`XPCOM_HEADERS`);
:func:`foreign_definitions` finds those names before the parse. Gecko's
slice defines them in ``xpcom/base/nsISupportsImpl.h`` and
``nsCycleCollectionParticipant.h``, which keeps them on; a project that
defines ``NS_IMPL_ISUPPORTS`` in ``mylib/compat.h`` with its own meaning
turns that one name off. ``NS_DECL_NSIFOO`` is generated from ``.idl`` into a
header the tree does not hold, and is matched by the pattern ``NS_DECL_*``; a
``NS_DECL_*`` the tree ``#define``s outside XPCOM's headers (Gecko's
``NS_DECL_NSIMUTATIONOBSERVER_CHARACTERDATACHANGED``) is off like any other.
The set is one per analysis run (:func:`run_foreign_definitions`, kept on the
run's FileIndex): the C++ analyzer and the ObjC analyzer's C++ reading of
Objective-C++ files blank the same names, so a send in a C++ function is drawn
from the id the C++ analyzer emits. Under a ``max_files`` cap the C++ analyzer
reads only its capped files for it, and the two may differ.

NOT modelled
------------
- The data members the macros add (``mRefCnt``, ``_mOwningThread``), the
  ``cycleCollection`` inner class itself (its methods are emitted under the
  name ``Foo::cycleCollection::...`` with no class symbol), and the calls inside
  the expansions (``Super::AddRef()`` in ``NS_IMPL_ADDREF_INHERITED``).
- The interfaces ``NS_IMPL_ISUPPORTS(Foo, nsIA, nsIB)`` lists: they are not
  turned into base facts, since a listed interface is often reached through a
  base the tree does not hold, and a direct ``extends`` would be wrong.
- ``NS_FORWARD_*`` (two uses in the Gecko slice): neither blanked nor read;
  no forwarding calls.
- Macros outside the table: those of other headers
  (``NS_IMPL_COMPONENT_FACTORY``, ``NS_FORWARD_*``), and the helpers the table's
  macros expand to (``NS_IMPL_ADDREF_INHERITED_GUTS``,
  ``NS_IMPL_CC_NATIVE_ADDREF_BODY``, ``NS_LOG_ADDREF``) are parsed as before.
  The wrapper-cache family (``NS_IMPL_CYCLE_COLLECTION_WRAPPERCACHE*``) is
  defined in nsWrapperCache.h, which the Gecko slice does not hold: its
  entries are not checked against a header.
- The methods ``NS_DECL_NSIFOO`` declares: their names come from
  ``nsIFoo.idl``, which the C++ analyzer does not read.
- Macros whose class argument is a template (``Foo<T>``) or an expression.
"""
from __future__ import annotations

import bisect
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable, Iterator, Literal, NamedTuple, Optional

from hypergumbo_core.analyze.c_family import c_family_parse_damage
from hypergumbo_core.discovery import analyzer_file_budget, run_memo

if TYPE_CHECKING:  # pragma: no cover
    import tree_sitter


@dataclass(frozen=True)
class XpcomMacro:
    """One macro of :data:`XPCOM_MACROS`.

    ``scope``: ``class`` (written in a class body: the class is the one
    around it) or ``file`` (namespace scope: argument ``class_arg`` names it).
    ``declares``: members declared ``override`` in the class, defined
    elsewhere. ``defines``: members the expansion defines, spelled under the
    class (``cycleCollection::Unlink``).
    """

    scope: Literal["class", "file"]
    declares: tuple[str, ...] = ()
    defines: tuple[str, ...] = ()
    class_arg: int = 0


_ISUPPORTS = ("QueryInterface", "AddRef", "Release")
_REFCOUNT = ("AddRef", "Release")
_CC = ("cycleCollection::TraverseNative", "cycleCollection::Unlink")
_CC_TRACE = (*_CC, "cycleCollection::Trace")

_CC_SKIP = (
    "cycleCollection::CanSkipReal", "cycleCollection::CanSkipInCCReal",
    "cycleCollection::CanSkipThisReal",
)


def _family(
    scope: Literal["class", "file"], names: Iterable[str],
    declares: tuple[str, ...] = (), defines: tuple[str, ...] = (),
) -> dict[str, XpcomMacro]:
    """One :class:`XpcomMacro` for each of ``names``."""
    return {name: XpcomMacro(scope, declares, defines) for name in names}


#: The macros, by name: every macro XPCOM's own headers (:data:`XPCOM_HEADERS`;
#: nsISupportsImpl.h, nsCycleCollectionParticipant.h, nsIClassInfoImpl.h,
#: nsWeakReference.h, nsID.h, and nsWrapperCache.h's wrapper-cache
#: collection) define that a class body or a file calls to declare or define
#: members, whether a given tree uses it or not. The table follows those
#: headers, not counts of use. Left out: the helpers those macros expand to
#: (``*_GUTS``, ``*_BODY``, logging and refcount-value macros), which fill a
#: body and declare nothing.
XPCOM_MACROS: dict[str, XpcomMacro] = {
    # Class body: nsISupports declared, defined by an NS_IMPL_* in the .cpp.
    **_family("class", (
        "NS_DECL_ISUPPORTS", "NS_DECL_THREADSAFE_ISUPPORTS", "NS_DECL_ISUPPORTS_INHERITED",
        "NS_DECL_ISUPPORTS_ONEVENTTARGET", "NS_DECL_CYCLE_COLLECTING_ISUPPORTS",
        "NS_DECL_CYCLE_COLLECTING_ISUPPORTS_FINAL", "NS_DECL_CYCLE_COLLECTING_ISUPPORTS_META",
    ), declares=_ISUPPORTS),
    "NS_INLINE_DECL_PURE_VIRTUAL_REFCOUNTING": XpcomMacro("class", declares=_REFCOUNT),
    # Class body: refcounting defined inline.
    **_family("class", (
        "NS_INLINE_DECL_REFCOUNTING", "NS_INLINE_DECL_REFCOUNTING_META",
        "NS_INLINE_DECL_REFCOUNTING_ONEVENTTARGET", "NS_INLINE_DECL_REFCOUNTING_WITH_DESTROY",
        "NS_INLINE_DECL_REFCOUNTING_INHERITED", "NS_INLINE_DECL_THREADSAFE_REFCOUNTING",
        "NS_INLINE_DECL_THREADSAFE_REFCOUNTING_META",
        "NS_INLINE_DECL_THREADSAFE_REFCOUNTING_WITH_DESTROY",
        "NS_INLINE_DECL_THREADSAFE_REFCOUNTING_WITH_DELETE_ON_EVENT_TARGET",
        "NS_INLINE_DECL_THREADSAFE_REFCOUNTING_WITH_DELETE_ON_MAIN_THREAD",
        "NS_INLINE_DECL_THREADSAFE_VIRTUAL_REFCOUNTING",
        "NS_INLINE_DECL_THREADSAFE_VIRTUAL_REFCOUNTING_WITH_DESTROY",
        "NS_INLINE_DECL_VIRTUAL_REFCOUNTING_WITH_DESTROY",
        "NS_INLINE_DECL_CYCLE_COLLECTING_NATIVE_REFCOUNTING",
        "NS_INLINE_DECL_CYCLE_COLLECTING_NATIVE_REFCOUNTING_INHERITED",
        "NS_INLINE_DECL_CYCLE_COLLECTING_NATIVE_REFCOUNTING_META",
        "NS_INLINE_DECL_CYCLE_COLLECTING_NATIVE_REFCOUNTING_VIRTUAL",
    ), defines=_REFCOUNT),
    # Class body: the cycle-collection participant, a nested class declared
    # (no members of the class itself; NS_IMPL_CYCLE_COLLECTION* defines its
    # methods), and data members: blanked, nothing emitted.
    **_family("class", (
        "NS_DECL_CYCLE_COLLECTION_CLASS", "NS_DECL_CYCLE_COLLECTION_CLASS_AMBIGUOUS",
        "NS_DECL_CYCLE_COLLECTION_CLASS_INHERITED",
        "NS_DECL_CYCLE_COLLECTION_NATIVE_CLASS",
        "NS_DECL_CYCLE_COLLECTION_SCRIPT_HOLDER_CLASS",
        "NS_DECL_CYCLE_COLLECTION_SCRIPT_HOLDER_CLASS_AMBIGUOUS",
        "NS_DECL_CYCLE_COLLECTION_SCRIPT_HOLDER_CLASS_INHERITED",
        "NS_DECL_CYCLE_COLLECTION_SCRIPT_HOLDER_NATIVE_CLASS",
        "NS_DECL_CYCLE_COLLECTION_SKIPPABLE_CLASS",
        "NS_DECL_CYCLE_COLLECTION_SKIPPABLE_CLASS_AMBIGUOUS",
        "NS_DECL_CYCLE_COLLECTION_SKIPPABLE_NATIVE_CLASS",
        "NS_DECL_CYCLE_COLLECTION_SKIPPABLE_NATIVE_CLASS_WITH_CUSTOM_DELETE",
        "NS_DECL_CYCLE_COLLECTION_SKIPPABLE_SCRIPT_HOLDER_CLASS",
        "NS_DECL_CYCLE_COLLECTION_SKIPPABLE_SCRIPT_HOLDER_CLASS_AMBIGUOUS",
        "NS_DECL_CYCLE_COLLECTION_SKIPPABLE_SCRIPT_HOLDER_CLASS_INHERITED",
        "NS_DECL_CYCLE_COLLECTION_WRAPPERCACHE_CLASS",
        "NS_DECL_CYCLE_COLLECTION_WRAPPERCACHE_CLASS_INHERITED",
        "NS_DECL_CYCLE_COLLECTION_NATIVE_WRAPPERCACHE_CLASS",
        "NS_DECL_OWNINGTHREAD", "NS_DECL_OWNINGEVENTTARGET", "NS_INLINE_DECL_STATIC_IID",
    )),
    # Namespace scope: nsISupports defined.
    **_family("file", (
        "NS_IMPL_ISUPPORTS", "NS_IMPL_ISUPPORTS0", "NS_IMPL_ISUPPORTS_INHERITED",
        "NS_IMPL_ISUPPORTS_INHERITED0", "NS_IMPL_ISUPPORTS_CI",
        "NS_IMPL_ISUPPORTS_CYCLE_COLLECTION_INHERITED",
        "NS_IMPL_ISUPPORTS_CYCLE_COLLECTION_INHERITED_0",
    ), defines=_ISUPPORTS),
    **_family("file", (
        "NS_IMPL_ADDREF", "NS_IMPL_ADDREF_INHERITED", "NS_IMPL_ADDREF_USING_AGGREGATOR",
        "NS_IMPL_NAMED_ADDREF", "NS_IMPL_NONLOGGING_ADDREF_INHERITED",
        "NS_IMPL_CYCLE_COLLECTING_ADDREF", "NS_IMPL_CYCLE_COLLECTING_NATIVE_ADDREF",
    ), defines=("AddRef",)),
    **_family("file", (
        "NS_IMPL_RELEASE", "NS_IMPL_RELEASE_INHERITED", "NS_IMPL_RELEASE_USING_AGGREGATOR",
        "NS_IMPL_RELEASE_WITH_DESTROY", "NS_IMPL_NAMED_RELEASE",
        "NS_IMPL_NAMED_RELEASE_WITH_DESTROY", "NS_IMPL_NONLOGGING_RELEASE_INHERITED",
        "NS_IMPL_CYCLE_COLLECTING_RELEASE", "NS_IMPL_CYCLE_COLLECTING_RELEASE_WITH_DESTROY",
        "NS_IMPL_CYCLE_COLLECTING_RELEASE_WITH_LAST_RELEASE",
        "NS_IMPL_CYCLE_COLLECTING_RELEASE_WITH_LAST_RELEASE_AND_DESTROY",
        "NS_IMPL_CYCLE_COLLECTING_RELEASE_WITH_INTERRUPTABLE_LAST_RELEASE",
        "NS_IMPL_CYCLE_COLLECTING_NATIVE_RELEASE",
        "NS_IMPL_CYCLE_COLLECTING_NATIVE_RELEASE_WITH_LAST_RELEASE",
    ), defines=("Release",)),
    **_family("file", (
        "NS_IMPL_QUERY_INTERFACE", "NS_IMPL_QUERY_INTERFACE0", "NS_IMPL_QUERY_INTERFACE_INHERITED",
        "NS_IMPL_QUERY_INTERFACE_CI", "NS_IMPL_QUERY_INTERFACE_CI_INHERITED",
        "NS_IMPL_QUERY_INTERFACE_CI_INHERITED0",
        "NS_IMPL_QUERY_INTERFACE_CYCLE_COLLECTION_INHERITED", "NS_IMPL_QUERY_HEAD",
        "NS_INTERFACE_MAP_BEGIN", "NS_INTERFACE_MAP_BEGIN_CYCLE_COLLECTION",
        "NS_INTERFACE_TABLE_HEAD", "NS_INTERFACE_TABLE_HEAD_CYCLE_COLLECTION_INHERITED",
    ), defines=("QueryInterface",)),
    # Namespace scope: the cycle-collection participant's methods.
    **_family("file", (
        "NS_IMPL_CYCLE_COLLECTION", "NS_IMPL_CYCLE_COLLECTION_0",
        "NS_IMPL_CYCLE_COLLECTION_INHERITED", "NS_IMPL_CYCLE_COLLECTION_WEAK",
        "NS_IMPL_CYCLE_COLLECTION_WEAK_INHERITED",
    ), defines=_CC),
    **_family("file", (
        "NS_IMPL_CYCLE_COLLECTION_WITH_JS_MEMBERS",
        "NS_IMPL_CYCLE_COLLECTION_INHERITED_WITH_JS_MEMBERS",
        "NS_IMPL_CYCLE_COLLECTION_WRAPPERCACHE", "NS_IMPL_CYCLE_COLLECTION_WRAPPERCACHE_0",
        "NS_IMPL_CYCLE_COLLECTION_WRAPPERCACHE_INHERITED",
        "NS_IMPL_CYCLE_COLLECTION_WRAPPERCACHE_WITH_JS_MEMBERS",
    ), defines=_CC_TRACE),
    **_family("file", (
        "NS_IMPL_CYCLE_COLLECTION_TRAVERSE_BEGIN", "NS_IMPL_CYCLE_COLLECTION_TRAVERSE_BEGIN_INHERITED",
    ), defines=(_CC[0],)),
    **_family("file", (
        "NS_IMPL_CYCLE_COLLECTION_UNLINK_BEGIN", "NS_IMPL_CYCLE_COLLECTION_UNLINK_BEGIN_INHERITED",
        "NS_IMPL_CYCLE_COLLECTION_UNLINK_0",
    ), defines=(_CC[1],)),
    **_family("file", (
        "NS_IMPL_CYCLE_COLLECTION_TRACE_BEGIN", "NS_IMPL_CYCLE_COLLECTION_TRACE_BEGIN_INHERITED",
    ), defines=(_CC_TRACE[2],)),
    "NS_IMPL_CYCLE_COLLECTION_CAN_SKIP_BEGIN": XpcomMacro("file", defines=(_CC_SKIP[0],)),
    "NS_IMPL_CYCLE_COLLECTION_CAN_SKIP_IN_CC_BEGIN": XpcomMacro("file", defines=(_CC_SKIP[1],)),
    "NS_IMPL_CYCLE_COLLECTION_CAN_SKIP_THIS_BEGIN": XpcomMacro("file", defines=(_CC_SKIP[2],)),
    # Namespace scope: a participant object, the classinfo object and its
    # interface getter, which are no members: blanked, nothing emitted.
    **_family("file", (
        "NS_IMPL_CYCLE_COLLECTION_CLASS", "NS_IMPL_CYCLE_COLLECTION_SINGLE_ZONE_SCRIPT_HOLDER_CLASS",
        "NS_IMPL_CLASSINFO", "NS_DECL_CI_INTERFACE_GETTER", "NS_IMPL_CI_INTERFACE_GETTER",
        "NS_IMPL_CI_INTERFACE_GETTER0",
    )),
}

def runtime_caller(member: str) -> str:
    """Who calls a member an XPCOM macro defines, with no call the tree
    spells (the symbol fact ``called_by_runtime``): smart pointers and XPCOM
    call ``AddRef`` / ``Release`` ('refcounting') and ``QueryInterface``
    ('query_interface'); the cycle collector calls a participant's methods
    ('cycle_collector'). Every member the table defines is one of these."""
    if member.startswith("cycleCollection::"):
        return "cycle_collector"
    if member == "QueryInterface":
        return "query_interface"
    assert member in ("AddRef", "Release"), member
    return "refcounting"


#: Section and entry macros that only fill a body a table macro opens:
#: blanked, nothing emitted.
XPCOM_BLANK_PREFIXES: tuple[str, ...] = (
    "NS_INTERFACE_MAP_",
    "NS_INTERFACE_TABLE",
    "NS_IMPL_CYCLE_COLLECTION_TRAVERSE",
    "NS_IMPL_CYCLE_COLLECTION_UNLINK",
    "NS_IMPL_CYCLE_COLLECTION_TRACE",
    "NS_IMPL_CYCLE_COLLECTION_CAN_SKIP",
    "NS_IMPL_QUERY_BODY",
    "NS_IMPL_QUERY_TAIL",
    "NS_IMPL_QUERY_CLASSINFO",
    "NS_WRAPPERCACHE_INTERFACE_",
)

#: ``NS_DECL_NSIFOO``: the methods of the XPIDL interface ``nsIFoo`` (also
#: ``NS_DECL_MOZISTORAGECONNECTION`` for ``mozIStorageConnection``). Any other
#: ``NS_DECL_*`` matches too: in a class body each expands to declarations.
XPCOM_INTERFACE_DECL = re.compile(r"NS_DECL_([A-Z][A-Z0-9_]*)")

#: XPCOM's own headers: a ``#define`` of a table macro here is XPCOM's.
XPCOM_HEADERS: frozenset[str] = frozenset({
    "nsISupportsImpl.h", "nsISupportsUtils.h", "nsISupportsBase.h",
    "nsCycleCollectionParticipant.h", "nsWrapperCache.h", "nsIClassInfoImpl.h",
    "nsID.h", "nsWeakReference.h",
})

_MACRO_TOKEN = re.compile(rb"\bNS_[A-Z0-9_]+\b")
_DEFINE = re.compile(rb"^[ \t]*#[ \t]*define[ \t]+(NS_[A-Z0-9_]+)", re.MULTILINE)
_CLASS_ARG = re.compile(r"(?:::)?[A-Za-z_]\w*(?:::[A-Za-z_]\w*)*")
#: Where a call is text, not code.
_NOT_CODE = frozenset({
    "comment", "preproc_def", "preproc_function_def", "string_literal",
    "raw_string_literal", "char_literal",
})
_CLASS_NODES = frozenset({"class_specifier", "struct_specifier"})
_NAMESPACE_SCOPES = frozenset({"translation_unit", "declaration_list"})
_PREPROC_BRANCHES = frozenset({
    "preproc_if", "preproc_ifdef", "preproc_else", "preproc_elif", "preproc_elifdef",
})


class MacroCall(NamedTuple):
    """One call of a table macro: its name, byte span and arguments."""

    name: str
    start: int
    end: int
    args: tuple[str, ...]


class XpcomMember(NamedTuple):
    """What a call yields for the analyzer to emit (:func:`xpcom_members`).

    ``scope``: the node around the call in the blanked parse (a class body or
    a namespace scope). ``owner``: the class node for a class-body call, else
    None and ``written`` names the class as the call spells it.
    ``member``: spelled under the class; ``defined`` False for a declaration.
    ``interface``: for ``NS_DECL_NSIFOO``, the interface, and ``member`` empty.
    """

    call: MacroCall
    scope: "tree_sitter.Node"
    owner: Optional["tree_sitter.Node"]
    written: Optional[str]
    member: str
    defined: bool
    interface: Optional[str] = None


def _known(name: str) -> bool:
    return (
        name in XPCOM_MACROS
        or name.startswith(XPCOM_BLANK_PREFIXES)
        or XPCOM_INTERFACE_DECL.fullmatch(name) is not None
    )


def foreign_definitions(files: Iterable[tuple[str, bytes]]) -> frozenset[str]:
    """The table macros some file ``#define``s outside :data:`XPCOM_HEADERS`
    (``(path, bytes)`` pairs): names the tree gives its own meaning."""
    found: set[str] = set()
    for path, data in files:
        if b"#" not in data or path.rsplit("/", 1)[-1] in XPCOM_HEADERS:
            continue
        for match in _DEFINE.finditer(data):
            name = match.group(1).decode()
            if _known(name):
                found.add(name)
    return frozenset(found)


def run_foreign_definitions(
    repo_root: Path, files: Callable[[], Iterable[Path]],
) -> frozenset[str]:
    """:func:`foreign_definitions` of the C++ files ``files()`` lists (every
    one under ``repo_root``, found with no file budget), computed once per
    analysis run (``discovery.run_memo``): the C++ analyzer and the ObjC
    analyzer's C++ reading of Objective-C++ files then blank the same
    macros, so both read one tree of each file."""
    def compute() -> frozenset[str]:
        with analyzer_file_budget(None):
            return foreign_definitions(_read_each(files()))
    return run_memo(repo_root, ("xpcom_foreign", repo_root), compute)


def _read_each(paths: Iterable[Path]) -> Iterator[tuple[str, bytes]]:
    """``(path, bytes)`` of each readable one of ``paths``."""
    for path in paths:
        try:
            yield str(path), path.read_bytes()
        except OSError:
            continue


def mentions_table_macro(source: bytes) -> bool:
    """Whether ``source`` names a table macro anywhere: only such a file's
    parse depends on which names the tree defines itself."""
    return b"NS_" in source and any(
        _known(match.group().decode()) for match in _MACRO_TOKEN.finditer(source)
    )


#: How far a call's arguments may run past its ``(``: an unclosed ``NAME(``
#: costs one bounded scan, not one to the end of the file.
_ARGS_LIMIT = 8192
#: A blank line ends the search for a ``)``: a macro call's arguments do not
#: hold one.
_BLANK_LINE = re.compile(rb"\n[ \t\r]*\n")
#: The bytes the search for a ``)`` stops at: parentheses, quotes, slashes.
_PAREN_EVENT = re.compile(rb"[()\"'/]")


def _closing_paren(source: bytes, start: int) -> int:
    """The byte after the ``)`` matching ``source[start] == "("``, skipping
    comments and string or character literals; -1 if there is none before a
    blank line or :data:`_ARGS_LIMIT` bytes (``NS_IMPL_CYCLE_COLLECTION(M,
    mA /* see ) */, mB)`` closes at its last ``)``)."""
    blank = _BLANK_LINE.search(source, start, start + _ARGS_LIMIT)
    stop = blank.start() if blank is not None else min(len(source), start + _ARGS_LIMIT)
    depth = 0
    i = start
    while (event := _PAREN_EVENT.search(source, i, stop)) is not None:
        i = event.start()
        char = source[i]
        if char == 0x2F:  # a comment, or a lone slash
            follow = source[i + 1:i + 2]
            if follow == b"*":
                close = source.find(b"*/", i + 2, stop)
                if close < 0:
                    return -1
                i = close + 2
            elif follow == b"/":
                newline = source.find(b"\n", i, stop)
                if newline < 0:
                    return -1
                i = newline + 1
            else:
                i += 1
            continue
        if char in (0x22, 0x27):  # " or '
            i = _literal_end(source, i, stop)
            if i < 0:
                return -1
            continue
        depth += 1 if char == 0x28 else -1
        if depth == 0:
            return i + 1
        i += 1
    return -1


def _literal_end(source: bytes, start: int, stop: int) -> int:
    """The byte after the string or character literal opening at ``start``;
    -1 if it does not close on its line before ``stop``."""
    quote = source[start]
    i = start + 1
    while i < stop:
        char = source[i]
        if char == 0x5C:  # backslash escapes the next byte
            i += 2
            continue
        if char == quote:
            return i + 1
        if char == 0x0A:
            return -1
        i += 1
    return -1


def _strip_comments(text: str) -> str:
    """``text`` without its ``/* .. */`` and ``// ..`` comments."""
    return re.sub(r"/\*.*?\*/|//[^\n]*", " ", text, flags=re.S)


#: A line that opens a preprocessor directive: ``#`` after blanks.
_DIRECTIVE_START = re.compile(rb"[ \t]*#")
_NEWLINE = re.compile(rb"\n")


class _DirectiveLines:
    """Which bytes of a file are on a preprocessor directive's logical line,
    continuation lines included (``#undef NS_IMPL_ADDREF``, ``#if
    defined(NS_DECL_FOO) && \\`` then the next line).

    One pass over the file's lines marks each as on a directive or not (a
    line continues the logical line before it when that one ends with a
    backslash, before a ``\\r\\n`` too); a question is then a binary
    search. Walking back over the continuation lines for each macro name
    costs, inside a ``#define`` of n continued lines, n steps per name."""

    def __init__(self, source: bytes) -> None:
        self._starts = [0, *(m.end() for m in _NEWLINE.finditer(source))]
        self._on: list[bool] = []
        on = False
        for start in self._starts:
            last = start - 2  # the byte before the previous line's newline
            if last >= 0 and source[last] == 0x0D:
                last -= 1
            if last < 0 or source[last] != 0x5C:
                on = _DIRECTIVE_START.match(source, start) is not None
            self._on.append(on)

    def __contains__(self, byte: int) -> bool:
        return self._on[bisect.bisect_right(self._starts, byte) - 1]


def _split_args(text: str) -> tuple[str, ...]:
    """Top-level comma-separated arguments of ``text`` (without the parens)."""
    args: list[str] = []
    depth = 0
    current: list[str] = []
    for char in text:
        if char in "(<[":
            depth += 1
        elif char in ")>]":
            depth -= 1
        if char == "," and depth == 0:
            args.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    tail = "".join(current).strip()
    if tail or args:
        args.append(tail)
    return tuple(args)


def _is_code(tree: "tree_sitter.Tree", start: int, end: int) -> bool:
    node: Optional["tree_sitter.Node"] = tree.root_node.descendant_for_byte_range(start, end)
    while node is not None:
        if node.type in _NOT_CODE:
            return False
        node = node.parent
    return True


def xpcom_macro_calls(
    tree: "tree_sitter.Tree", source: bytes, foreign: frozenset[str] = frozenset(),
) -> list[MacroCall]:
    """Every call of a table macro in ``source`` that is code (not in a
    comment, a string or a preprocessor directive's line: ``#define``,
    ``#undef``, ``#ifdef``, ``#if defined(..)``), with ``foreign`` names
    left out."""
    if b"NS_" not in source:
        return []
    calls: list[MacroCall] = []
    position = 0
    directives: Optional[_DirectiveLines] = None
    for match in _MACRO_TOKEN.finditer(source):
        if match.start() < position:
            continue  # inside the previous call's arguments
        name = match.group().decode()
        if not _known(name) or name in foreign:
            continue
        end = match.end()
        after = end
        while after < len(source) and source[after] in b" \t":
            after += 1
        args: tuple[str, ...] = ()
        if after < len(source) and source[after] == 0x28:
            closing = _closing_paren(source, after)
            if closing < 0:
                continue
            args = _split_args(_strip_comments(source[after + 1:closing - 1].decode("utf-8", "replace")))
            end = closing
        if directives is None:
            directives = _DirectiveLines(source)
        if match.start() in directives or not _is_code(tree, match.start(), match.end()):
            continue
        calls.append(MacroCall(name, match.start(), end, args))
        position = end
    return calls


def xpcom_blanked(source: bytes, calls: list[MacroCall]) -> bytes:
    """``source`` with each call replaced by spaces, its newlines kept."""
    out = bytearray(source)
    for call in calls:
        for i in range(call.start, call.end):
            if out[i] not in b"\r\n":
                out[i] = 0x20
    return bytes(out)


def xpcom_parse(
    parser: "tree_sitter.Parser",
    source: bytes,
    calls: list[MacroCall],
    respell: Callable[["tree_sitter.Tree", bytes], bytes],
) -> "tuple[bytes, tree_sitter.Tree]":
    """The parse of ``source`` with ``calls`` blanked, then respelled by
    ``respell`` (the analyzer's class-macro respelling) when that adds no
    damage, and the bytes it parsed. A file that calls XPCOM macros is Gecko
    code, whose class-head macros (``struct MOZ_STACK_CLASS Closure {``)
    misparse without any ``ERROR``: the respelling must not wait for damage
    to be tried."""
    text = xpcom_blanked(source, calls)
    tree = parser.parse(text)
    respelled = respell(tree, text)
    if respelled == text:
        return text, tree
    retry = parser.parse(respelled)
    if c_family_parse_damage(retry) <= c_family_parse_damage(tree):
        return respelled, retry
    return text, tree


def _scope_of(tree: "tree_sitter.Tree", call: MacroCall) -> "tree_sitter.Node":
    """The node around ``call``: the smallest node over its bytes, through any
    ``#if`` / ``#ifdef`` / ``#else`` around it, and through any node that
    begins inside the call. In the blanked parse no node begins inside it
    (its bytes are spaces); in the plain parse, kept when the blanked one has
    more damage, the macro is read as a name, or as a declaration it heads,
    and the scope is what holds those."""
    node = tree.root_node.descendant_for_byte_range(call.start, call.end)
    assert node is not None  # pragma: no cover - the root spans every byte
    while node.parent is not None and (
        node.type in _PREPROC_BRANCHES or node.start_byte >= call.start
    ):
        node = node.parent
    return node


def _class_around(scope: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """The class whose body ``scope`` is, when it is a class body."""
    if scope.type == "field_declaration_list" and scope.parent is not None \
            and scope.parent.type in _CLASS_NODES:
        return scope.parent
    return None


def _interface_of(
    macro_suffix: str, bases: Iterable[str],
) -> Optional[str]:
    """The written base ``NS_DECL_<suffix>`` stands for, compared without case
    (``NSIOBSERVER`` is ``nsIObserver``); None when no base spells it."""
    for base in bases:
        short = base.rsplit("::", 1)[-1]
        if short.upper() == macro_suffix:
            return short
    return None


def xpcom_members(
    tree: "tree_sitter.Tree",
    calls: list[MacroCall],
    bases_of: "dict[int, list[str]]",
) -> list[XpcomMember]:
    """What each call yields (module docstring, step 3). ``tree`` is the
    blanked parse; ``bases_of`` maps a class node's id to its written bases.
    A call in the wrong place for its macro (a class-body macro outside a
    class body, a namespace-scope one inside a class or function, a class
    argument that is not a plain name) yields nothing."""
    found: list[XpcomMember] = []
    for call in calls:
        scope = _scope_of(tree, call)
        owner = _class_around(scope)
        spec = XPCOM_MACROS.get(call.name)
        interface = XPCOM_INTERFACE_DECL.fullmatch(call.name) if spec is None else None
        if interface is not None:
            if owner is not None:
                name = _interface_of(interface.group(1), bases_of.get(owner.id, ()))
                if name is not None:
                    found.append(XpcomMember(call, scope, owner, None, "", False, name))
            continue
        if spec is None:
            continue
        if spec.scope == "class":
            if owner is None:
                continue
            found.extend(
                XpcomMember(call, scope, owner, None, member, False) for member in spec.declares
            )
            found.extend(
                XpcomMember(call, scope, owner, None, member, True) for member in spec.defines
            )
            continue
        if scope.type not in _NAMESPACE_SCOPES or spec.class_arg >= len(call.args):
            continue
        written = call.args[spec.class_arg]
        if not _CLASS_ARG.fullmatch(written):
            continue
        found.extend(
            XpcomMember(call, scope, None, written, member, True) for member in spec.defines
        )
    return found
