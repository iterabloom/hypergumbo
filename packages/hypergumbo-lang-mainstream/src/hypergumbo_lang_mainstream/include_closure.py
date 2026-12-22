# SPDX-License-Identifier: AGPL-3.0-or-later
"""The headers a C translation unit can see, transitively (INV-zikul).

WHY THIS EXISTS. An unresolved C call whose short name the catalogue lists as
ambiguous (``send``, ``read``, ``connect``) is stamped with the headers it
could have come from, and that stamp is read twice. Classification asks ANY:
does some header in it declare the name (``send`` via ``sys/socket``)? The
coverage gate asks ALL (INV-zimud): was every header in it enumerated? A
non-match counts as an examined negative only when ALL is true. So a stamp
that leaves a header out is not partial evidence but a false all-clear. The
stamp used to list only the file's own ``#include <...>`` lines. A file with
``#include <errno.h>`` and ``#include "net.h"``, where ``net.h`` includes
``<sys/socket.h>``, therefore stamped a real ``send()`` as ``errno.h``. errno
is granted, nothing in the stamp declares ``send``, and NO-NET-SEND read
CONFIRMED with no caveat. torsocks' ``src/lib/sendto.c:59`` is that shape:
``<sys/socket.h>`` arrives only through ``"torsocks.h"`` and through
``<common/utils.h>`` -> ``"compat.h"``.

WHAT THE STAMP NOW NAMES. Every header the file includes, quoted or angled,
and every header those reach. A header found in the repository is read and
its own includes are added. Every header reached is named as written in the
directive that reached it, including the in-repo ones. The in-repo names are
kept deliberately: a project header can declare a prototype the repository
never defines, so it is a possible home, and no catalogue can enumerate it.
That withholding is correct (owner ruling on INV-dobuh, 2026-10-04). Dropping
in-repo names is the false-clean direction that item was closed against.

ABSENT IS NOT EMPTY. A header that is not read keeps its name in the stamp
with nothing added after it. That covers a header not found in the
repository (a generated ``config.h``, a system header), one past the depth
bound, and one that cannot be read. The name stays, so the gate can vouch
for the header only when a catalogue grant enumerates that exact header,
which is the claim a grant makes about a system header. An in-repo name never
matches a grant, so an unread in-repo header withholds and cannot make the
stamp look complete. The one way around this is a repository file whose path
ends in a granted name (``errno.h``). It would be read, its own includes
added, and its name would still be the granted spelling. That is a name
collision with libc, and nothing can tell the two apart without the build's
``-I`` order.

HOW AN INCLUDE IS RESOLVED. The build's include path is not known, so:

1. a quoted include is looked up next to the including file first, as every
   C preprocessor does;
2. otherwise, quoted or angled, it resolves to EVERY repository file whose
   path ends with the include text at a path-component boundary
   (``<proj/net.h>`` -> ``inc/proj/net.h``).

Several candidates are all read: the compiler picks one, we cannot tell which,
and their union is the over-approximation. Every error this makes ADDS a
header to the stamp. One more disjunct can only add a classification match,
which is loud (a ``violated`` verdict a reader can check), or add an
unenumerated header, which withholds. It can never remove a home, which is
the silent direction. The same holds for a system header that resolves to a
same-named compatibility copy in the repository.

HOW A DIRECTIVE IS READ. Line by line, as the preprocessor reads it:
``#include`` and ``#include_next`` with either delimiter, any spacing. The
analysed file and the headers it reaches are read by the same function, so
the two cannot disagree about what a directive includes. Conditional
directives are all taken (``#ifdef _WIN32`` / ``#else``): a header behind any
branch is one the call could have come from. A directive inside a block
comment is taken too; that only adds. ``#include MACRO`` names no header and
is skipped. The skip is safe because the file's other headers still withhold
unless every one of them is granted. A file whose ONLY include is a macro
reads as having none.

BOUNDS. Each header is read once per run, and a translation unit's walk
visits each header once (a visited set by resolved path). That is what makes
include cycles and include guards harmless: a guarded re-include is the same
file. The depth is bounded by :data:`MAX_INCLUDE_DEPTH`. A header past the bound
is named but not read, which is the absent case above.

WHO USES IT. ``c.py``, for the stamp on an ambiguous libc name, for
WI-rimon's "a header this unit includes declares the call" test, and for
which definition of a name a file can see (:meth:`IncludeClosure.reached`,
ADR-0064). ``cpp.py``
(INV-valom), which stamps EVERY unresolved call, not only ambiguous names,
and so had the same false all-clear wider. It asks for the stamp WITHOUT the
names of in-repo headers reached only transitively (``transitive_in_repo``):
with them the behavior map grew 2.31x on modsecurity, without them 1.19x,
and every verdict on modsecurity and whisper.cpp was identical either way.
Both write a stamp of two or more headers as a ``module-set-`` handle and store
the list once (``hypergumbo_core.module_sets``, INV-jahuf): on envoy the list
ran to 12 KB, copied into every unresolved call's id, label and dst.
The method-call recovery linker the first prototype measured losing four
calls to recovers none of those sites on the current tree, so it is
unchanged; widening it to stamped member calls was tried and recovered
guesses (``op.evaluate`` on an ``Operator`` bound to another class's
``evaluate``).

``visible_macros`` answers the same walk's other question for ``c.py``
(INV-nohob): which function-like macros a call in the file can be a use of --
those it defines and those every repository header it reaches defines.

EXPORTED FUNCTIONS. A shared library names its API with a macro:
``ZSTDLIB_API size_t ZSTD_compress(..);`` in the public header, where the
macro expands to ``__declspec(dllexport)`` or
``__attribute__((visibility("default")))``; the definition, in a ``.c`` file,
is written without it. Nothing in the tree has to call such a function, so it
is public API (``Symbol.is_exported``, set by ``c.py`` and ``cpp.py``), and
which functions those are is a question about what a file's headers say, the
same walk again (:meth:`IncludeClosure.exported_functions`):

* an EXPORT MACRO (:func:`export_macros`) is an object-like macro one of whose
  ``#define`` bodies, in any conditional branch and any includable file of the
  repository, holds ``dllexport``, ``dllimport`` or ``visibility("default")``
  or names another export macro, and declares no function of its own. Every
  branch counts because ``#if`` is not evaluated: the macro is an export
  marker on SOME build.
* a function is DECLARED EXPORTED (:func:`exported_function_names`) where an
  export macro, or one of those attributes written out, stands in front of
  its prototype or definition. The text after the marker is read as a
  declaration's start: specifiers, type names, attribute and function-like
  macro uses with their arguments, then the name before the first parameter
  list. Anything else there (a variable, an array, a class head, a function
  pointer's parenthesis, a directive) declares no function.
* a DEFINITION is exported when its own file, or a header its file reaches,
  declares its name exported. Which definitions are candidates (not
  ``static``, not a member) is the analyzer's to say.

This errs toward NOT exported, which leaves a function where it was (a
dead-code candidate if nothing calls it): a macro whose every definition is
empty or lies outside the repository (``SQLITE_API``) marks nothing, as do a
function-like export macro (``PNG_EXPORT(type, name)``), an attribute written
AFTER the declarator, ``#pragma GCC visibility push(default)``, a class
exported as a whole (``class API Foo {..}``) and a prototype in a header the
definition's file does not reach. It errs toward exported in one way: the
match is by NAME, so a second non-static definition of an exported name, in a
file that reaches the same header, is exported with it.

WHAT THIS DOES NOT DO. It does not read system headers (they are outside the
repository; the catalogue describes what each one declares). It does not
evaluate ``#if``. It does not follow a header reached only through a system
header back into the repository.
"""

from __future__ import annotations

import os
import re
from collections import deque
from pathlib import Path
from typing import Collection, Optional

from hypergumbo_core.discovery import find_files

#: How many include levels below the analysed file are read. Real include
#: chains stay well under this. The bound exists so a pathological graph
#: cannot make one file's walk unbounded; a header past it is still named.
MAX_INCLUDE_DEPTH = 32

#: What can be on the far end of an ``#include`` in a repository. An include
#: of any other extension is not found and stays in the stamp by name, which
#: is the safe direction.
INCLUDABLE_PATTERNS: tuple[str, ...] = (
    "*.h", "*.hh", "*.hpp", "*.hxx", "*.h++", "*.inc", "*.inl", "*.ipp",
    "*.tcc", "*.tpp", "*.def", "*.c", "*.cc", "*.cpp", "*.cxx",
)

#: A FUNCTION-like macro: the name is followed by ``(`` with no space between
#: (C11 6.10.3p3); ``#define LEVEL (3)`` is object-like and is not one.
_FUNCTION_LIKE_MACRO = re.compile(
    rb"^[ \t]*#[ \t]*define[ \t]+([A-Za-z_]\w*)\(", re.MULTILINE,
)

#: ``#import`` is Objective-C's ``#include`` (once only), and an
#: Objective-C++ file's C++ sees what it imports.
_DIRECTIVE = re.compile(
    rb'^[ \t]*#[ \t]*(?:include(?:_next)?|import)[ \t]*(<[^>\r\n]+>|"[^"\r\n]+")',
    re.MULTILINE,
)


def include_directives(source: bytes) -> list[tuple[str, bool]]:
    """``(header, quoted)`` for every ``#include`` (or ``#import``) line, in
    source order.

    ``header`` is the text between the delimiters, stripped. A directive
    naming nothing (``#include MACRO``) yields nothing; see the module
    docstring.
    """
    out: list[tuple[str, bool]] = []
    for match in _DIRECTIVE.finditer(source):
        raw = match.group(1)
        header = raw[1:-1].decode("utf-8", "replace").strip()
        if header:
            out.append((header, raw[:1] == b'"'))
    return out


def function_like_macros(source: bytes) -> set[str]:
    """The function-like macros ``source`` defines (INV-nohob)."""
    return {m.decode("ascii") for m in _FUNCTION_LIKE_MACRO.findall(source)}


_IDENTIFIER = re.compile(rb"[A-Za-z_]\w*")

#: An OBJECT-like macro and its body: the WHOLE name (the word boundary: a
#: function-like ``FN(x)`` must not be read as an object-like ``F``) is not
#: followed by ``(``. The body runs to the end of the logical line, which a
#: backslash before the line end continues.
_OBJECT_LIKE_MACRO = re.compile(
    rb"^[ \t]*#[ \t]*define[ \t]+([A-Za-z_]\w*)\b(?!\()((?:\\\r?\n|[^\r\n])*)",
    re.MULTILINE,
)
_CONTINUATION = re.compile(rb"\\\r?\n")

#: What makes a declaration visible outside its shared library: the Windows
#: attribute (an import is the same API seen from the other side) and the ELF
#: one. ``visibility("hidden")`` and ``("internal")`` are the opposite claim.
_EXPORT_ATTRIBUTE = re.compile(
    rb'\bdll(?:ex|im)port\b|\bvisibility\s*\(\s*"default"\s*\)')

_COMMENT_OR_LITERAL = re.compile(
    rb'"(?:\\.|[^"\\\r\n])*"|\'(?:\\.|[^\'\\\r\n])*\'|/\*.*?\*/|//[^\r\n]*',
    re.DOTALL,
)

#: Names whose parenthesised arguments belong to the declaration's specifiers,
#: not to a parameter list. A repository's function-like macros join them.
_SPECIFIER_CALLS = frozenset({b"__attribute__", b"__declspec", b"alignas", b"__asm__", b"asm"})

#: A word before ``(`` that names no function: ``void (*f)(int)`` is a pointer.
_NOT_A_FUNCTION_NAME = frozenset(
    b"void char short int long float double signed unsigned bool const volatile struct "
    b"union enum class typename template static extern inline virtual explicit constexpr "
    b"operator sizeof decltype typeof __typeof__ auto if while for switch return".split())

_CLOSERS = {b"(": b")", b"[": b"]", b"<": b">"}

#: How far past an export marker a declaration's name is looked for.
MAX_DECLARATION_PREFIX = 512


def object_like_macro_bodies(source: bytes) -> dict[str, list[bytes]]:
    """Every ``#define`` body of each object-like macro of ``source``, in
    source order, one per definition: a macro defined in four conditional
    branches has four. A continued line is one body; an empty body is ``b""``.
    """
    bodies: dict[str, list[bytes]] = {}
    for name, text in _OBJECT_LIKE_MACRO.findall(source):
        bodies.setdefault(name.decode("ascii"), []).append(
            _CONTINUATION.sub(b" ", text).strip())
    return bodies


def export_macros(
    bodies: dict[str, list[bytes]], call_like: Collection[str] = (),
) -> set[str]:
    """The export macros among ``bodies`` (:func:`object_like_macro_bodies`).

    A macro is one when some body of it holds an export attribute, or names a
    macro that is one, and no body of it declares a function after that marker
    (``#define DECLARE_F API int f(void);`` marks ``f``, not what follows a
    use of ``DECLARE_F``). ``call_like``: the repository's function-like
    macros, whose arguments are skipped as an attribute's are.
    """
    skip = _SPECIFIER_CALLS | {name.encode() for name in call_like}
    found: set[str] = set()
    while True:
        pattern = _marker_pattern(found)
        more = {
            name for name, texts in bodies.items()
            if name not in found and _is_export_marker(texts, pattern, skip)
        }
        if not more:
            return found
        found |= more


def _marker_pattern(markers: Collection[str]) -> "re.Pattern[bytes]":
    words = b"|".join(re.escape(word.encode()) for word in sorted(markers))
    prefix = rb"\b(?:" + words + rb")\b|" if words else b""
    return re.compile(prefix + _EXPORT_ATTRIBUTE.pattern)


def _is_export_marker(
    texts: list[bytes], pattern: "re.Pattern[bytes]", skip: Collection[bytes],
) -> bool:
    marked = False
    for text in texts:
        for match in pattern.finditer(text):
            if _declared_function(text, match.end(), skip) is not None:
                return False
            marked = True
    return marked


def _blank_comments(source: bytes) -> bytes:
    """``source`` with the characters of every comment, and the contents of
    every string or character literal, replaced by spaces: a marker written
    there declares nothing. Line ends and the quotes are kept, so positions
    hold and a literal is still seen as one. ``"default"`` is left as written:
    it is the ELF attribute's argument."""
    def blank(match: "re.Match[bytes]") -> bytes:
        text = match.group()
        if text == b'"default"':
            return text
        if text[:1] in b"\"'":
            return text[:1] + b" " * (len(text) - 2) + text[-1:]
        return re.sub(rb"[^\r\n]", b" ", text)
    return _COMMENT_OR_LITERAL.sub(blank, source)


def _on_directive_line(source: bytes, pos: int) -> bool:
    """Whether ``pos`` lies on a preprocessor directive's logical line."""
    start = source.rfind(b"\n", 0, pos) + 1
    while start >= 2 and source[:start - 1].rstrip(b"\r").endswith(b"\\"):
        start = source.rfind(b"\n", 0, start - 1) + 1
    return source[start:pos].lstrip(b" \t").startswith(b"#")


def _after_group(source: bytes, pos: int, limit: int) -> Optional[int]:
    """The position after the bracket group opening at ``pos``, or None when
    it does not close before ``limit``."""
    opener = source[pos:pos + 1]
    closer = _CLOSERS[opener]
    depth = 0
    while pos < limit:
        char = source[pos:pos + 1]
        if char == opener:
            depth += 1
        elif char == closer:
            depth -= 1
            if depth == 0:
                return pos + 1
        pos += 1
    return None


def _declared_function(source: bytes, pos: int, skip: Collection[bytes]) -> Optional[str]:
    """The function a declaration starting at ``pos`` (just after an export
    marker) declares, or None when what follows declares none.

    Read as a declaration's start: whitespace, ``*`` / ``&``, ``::``,
    identifiers (specifiers, type names, other macros), string literals
    (``extern "C"``), and bracket groups that are not a parameter list: any
    ``[..]`` / ``<..>``, and the ``(..)`` of a name in ``skip``. The marker's
    own closing parentheses come first (``__declspec(dllexport)``). The name
    is the identifier before the first other ``(``; a keyword there names no
    function. Any other character ends the reading with no function.
    """
    limit = min(len(source), pos + MAX_DECLARATION_PREFIX)
    previous: Optional[bytes] = None
    while pos < limit:
        char = source[pos:pos + 1]
        if char in b" \t\r\n*&" or (char == b")" and previous is None):
            pos += 1
        elif source[pos:pos + 2] == b"::":
            pos += 2
        elif (identifier := _IDENTIFIER.match(source, pos)) is not None:
            previous = identifier.group()
            pos = identifier.end()
        elif char == b'"':
            end = source.find(b'"', pos + 1, limit)
            if end < 0:
                return None
            pos = end + 1
        elif char in _CLOSERS:
            if char == b"(" and previous not in skip:
                if previous is None or previous in _NOT_A_FUNCTION_NAME:
                    return None
                return previous.decode("ascii")
            after = _after_group(source, pos, limit)
            if after is None:
                return None
            if char == b"(":
                previous = None
            pos = after
        else:
            return None
    return None


def exported_function_names(
    source: bytes, markers: Collection[str], call_like: Collection[str],
) -> set[str]:
    """The functions ``source`` declares exported: each one whose prototype or
    definition has an export macro of ``markers``, or an export attribute
    written out, in front of it. ``call_like``: the function-like macros whose
    arguments the reading skips. A marker on a directive's line, or in a
    comment, declares nothing."""
    pattern = _marker_pattern(markers)
    if pattern.search(source) is None:
        return set()
    text = _blank_comments(source)
    skip = _SPECIFIER_CALLS | {name.encode() for name in call_like}
    names: set[str] = set()
    for match in pattern.finditer(text):
        if _on_directive_line(text, match.start()):
            continue
        name = _declared_function(text, match.end(), skip)
        if name is not None:
            names.add(name)
    return names


class IncludeClosure:
    """The include graph of one repository for one analysis run.

    Built lazily: the repository's includable files are listed on the first
    lookup that needs them, and each header's directives are read once.
    """

    def __init__(self, repo_root: Path) -> None:
        # Normalised, not resolved: a symlink inside the repository stays a
        # path inside it, and ``find_files`` keys its run index on the root
        # spelling the analyzer was given.
        self._repo_root = repo_root
        self._root = _absolute(repo_root)
        self._by_basename: dict[str, list[Path]] | None = None
        self._directives: dict[Path, list[tuple[str, bool]]] = {}
        self._macros: dict[Path, set[str]] = {}
        #: ``(export macros, function-like macros)`` of the repository, or
        #: None when no file holds an export attribute; unset until asked.
        self._export_words: Optional[tuple[frozenset[str], frozenset[str]]] = None
        self._export_words_read = False
        self._exported: dict[Path, set[str]] = {}

    def stamp(
        self, file_path: Path, source: bytes, *, transitive_in_repo: bool = True,
    ) -> list[str]:
        """Every header ``file_path`` can see, as written, deduplicated.

        The file's own includes come first, in source order, then the
        headers they reach, breadth-first. Empty only when the file has no
        ``#include`` that names a header.

        ``transitive_in_repo=False`` (cpp, INV-valom) leaves out the name of a
        header that is reached only TRANSITIVELY and is found in the
        repository. Such a header is still READ, so every system header it
        pulls in stays in the stamp. Its own name answers neither question
        the stamp is asked: it matches no catalogue row (the ANY), and it can
        only have been reached through an in-repo header the file includes
        DIRECTLY -- the walk follows found files only -- whose name stays and
        stands for project code at the coverage gate (the ALL). It was 65% of
        the stamp's characters on modsecurity, where cpp stamps EVERY
        unresolved call, not only ambiguous names; verdicts with and without
        it were identical on modsecurity and whisper.cpp.
        """
        names: list[str] = []
        seen_names: set[str] = set()
        current = _absolute(file_path)
        visited: set[Path] = {current}
        queue: deque[tuple[Path, str, bool, int]] = deque(
            (current, header, quoted, 1)
            for header, quoted in include_directives(source)
        )
        while queue:
            including, header, quoted, depth = queue.popleft()
            targets = (
                self._resolve(including, header, quoted)
                if depth <= MAX_INCLUDE_DEPTH else []
            )
            if header not in seen_names and (transitive_in_repo or depth == 1 or not targets):
                seen_names.add(header)
                names.append(header)
            for target in targets:
                if target in visited:
                    continue
                visited.add(target)
                queue.extend(
                    (target, h, q, depth + 1) for h, q in self._read(target)
                )
        return names

    def reached(self, file_path: Path, source: bytes) -> list[Path]:
        """Every repository file ``file_path`` includes, transitively, in the
        order reached; ``file_path`` itself is not among them.

        Each path is spelled under the root as the analyzer was given it, so
        it equals the path of a symbol declared in that file. The reading is
        :meth:`stamp`'s: an include several repository files could answer
        reaches all of them, and every conditional branch is taken. For a
        reader that asks "which definitions can this file see" both err the
        same way: more is visible, and two visible definitions of one name
        are a tie, never a pick.
        """
        current = _absolute(file_path)
        visited: set[Path] = {current}
        found: list[Path] = []
        queue: deque[tuple[Path, str, bool, int]] = deque(
            (current, header, quoted, 1)
            for header, quoted in include_directives(source)
        )
        while queue:
            including, header, quoted, depth = queue.popleft()
            if depth > MAX_INCLUDE_DEPTH:
                continue
            for target in self._resolve(including, header, quoted):
                if target in visited:
                    continue
                visited.add(target)
                found.append(target)
                queue.extend(
                    (target, h, q, depth + 1) for h, q in self._read(target)
                )
        return [self._repo_root / target.relative_to(self._root) for target in found]

    def visible_macros(self, file_path: Path, source: bytes) -> set[str]:
        """The function-like macros a call in ``file_path`` can be a use of:
        those it defines and those every repository header it reaches
        defines (INV-nohob). A macro from a system header is not here -- the
        repository does not hold its text."""
        names = function_like_macros(source)
        for target in self.reached(file_path, source):
            names |= self._macros_of(_absolute(target))
        return names

    def exported_functions(
        self, file_path: Path, source: bytes, reached: Optional[list[Path]] = None,
    ) -> set[str]:
        """The functions ``file_path`` can see declared exported: by its own
        text and by every repository header it reaches (``reached``, when the
        caller already has :meth:`reached`'s answer for this file). See the
        module docstring, EXPORTED FUNCTIONS. Empty, at the cost of one
        lookup, in a repository that writes no export attribute."""
        words = self._export_vocabulary()
        if words is None:
            return set()
        markers, call_like = words
        names = exported_function_names(source, markers, call_like)
        for target in self.reached(file_path, source) if reached is None else reached:
            header = _absolute(target)
            cached = self._exported.get(header)
            if cached is None:
                try:
                    cached = exported_function_names(header.read_bytes(), markers, call_like)
                except OSError:  # pragma: no cover - the walk just read it
                    cached = set()
                self._exported[header] = cached
            names |= cached
        return names

    def _export_vocabulary(self) -> Optional[tuple[frozenset[str], frozenset[str]]]:
        """The repository's export macros and function-like macros, from every
        includable file, read once per run. None when no file holds an export
        attribute: then no macro is an export macro and nothing is declared
        exported, so no file needs a second look."""
        if not self._export_words_read:
            self._export_words_read = True
            bodies: dict[str, list[bytes]] = {}
            call_like: set[str] = set()
            attribute_seen = False
            for paths in self._index().values():
                for path in paths:
                    try:
                        text = path.read_bytes()
                    except OSError:  # pragma: no cover - listed a moment ago
                        continue
                    attribute_seen = attribute_seen or _EXPORT_ATTRIBUTE.search(text) is not None
                    for name, found in object_like_macro_bodies(text).items():
                        # A body with no word in it (empty, a number) can
                        # neither hold an attribute nor name a macro.
                        worded = [body for body in found if _IDENTIFIER.search(body)]
                        if worded:
                            bodies.setdefault(name, []).extend(worded)
                    call_like |= function_like_macros(text)
            if attribute_seen:
                self._export_words = (
                    frozenset(export_macros(bodies, call_like)), frozenset(call_like))
        return self._export_words

    def _macros_of(self, header: Path) -> set[str]:
        cached = self._macros.get(header)
        if cached is None:
            try:
                cached = function_like_macros(header.read_bytes())
            except OSError:  # pragma: no cover - read just succeeded in _read's caller
                cached = set()
            self._macros[header] = cached
        return cached

    def _read(self, header: Path) -> list[tuple[str, bool]]:
        cached = self._directives.get(header)
        if cached is None:
            try:
                cached = include_directives(header.read_bytes())
            except OSError:
                # Unreadable: named, not read -- the absent case.
                cached = []
            self._directives[header] = cached
        return cached

    def _resolve(self, including: Path, header: str, quoted: bool) -> list[Path]:
        """The repository files an include can name; ``[]`` when none."""
        if quoted:
            beside = _absolute(including.parent / header)
            if beside.is_file() and self._inside(beside):
                return [beside]
        parts = [p for p in header.replace("\\", "/").split("/")
                 if p not in ("", ".", "..")]
        if not parts:
            return []
        suffix = "/" + "/".join(parts)
        return [
            path for path in self._index().get(parts[-1], ())
            if ("/" + path.relative_to(self._root).as_posix()).endswith(suffix)
        ]

    def _inside(self, path: Path) -> bool:
        return path == self._root or self._root in path.parents

    def _index(self) -> dict[str, list[Path]]:
        if self._by_basename is None:
            index: dict[str, list[Path]] = {}
            for path in find_files(
                self._repo_root, list(INCLUDABLE_PATTERNS),
                max_file_bytes=1 << 62, on_file_skipped=_ignore_skip,
            ):
                found = _absolute(path)
                index.setdefault(found.name, []).append(found)
            self._by_basename = index
        return self._by_basename


def _absolute(path: Path) -> Path:
    """``path`` made absolute with ``..`` folded, symlinks NOT followed."""
    return Path(os.path.normpath(os.path.abspath(path)))


def _ignore_skip(_path: Path, _size: int, _reason: str) -> None:
    """An includable file is listed, not analysed: a size skip is not news.

    Passed so ``find_files`` does not report the run's oversized files a
    second time through the global skip callback.
    """
