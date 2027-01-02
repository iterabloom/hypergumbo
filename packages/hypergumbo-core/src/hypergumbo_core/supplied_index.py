# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read, check and place the SCIP indexes given with ``--scip-index``.

An index somebody already made takes the place of running the indexer.

A type-checker backend does two things: it gets the bytes of a SCIP index by
running its program, and it translates them. An index made elsewhere (on a
build machine, in CI) replaces the first half only, so the translation, the
merge with the syntax arm and the output are what they are when the backend
runs. Nothing is launched, and for rust-analyzer and scip-java nothing of the
project is built, which is why no consent and no trust grant is needed.

THREE STEPS. The CLI calls :func:`settle_supplied_indexes` before the command
runs: every mistake a user can act on is a :class:`SuppliedIndexError` there,
one line each. What it accepted travels to the analyzers in
:data:`SUPPLIED_INDEX_ENV_VAR`, as ``--backend``'s choice travels in its
variables. The flag alone writes that variable and a run without the flag
clears it; no config file has a key for it, because an analysed repository
must not choose its own evidence. It names the repository it was written for
and answers for no other (:func:`supplied_indexes`). Each backend then asks
:func:`take_supplied_index` for its bytes before it would run its program.

WHICH BACKEND. The index names the tool that made it
(``metadata.tool_info.name``, :data:`PRODUCERS`).

WHERE THE PATHS START. ``[DIR=]FILE``, split at the first ``=``. FILE is read
from the working directory; DIR is a directory of the analysed repository and
is read from its root. Without DIR: the directory that holds FILE when that is
inside the repository, otherwise the root. Nothing searches for a directory
that fits. (``.=FILE`` is how to write a FILE whose path holds a ``=``.) ``metadata.project_root`` is a path on another machine: it is not
read, and it is removed from what is handed on.

A TRIAL. An index made by a tool no backend reads is refused, unless it is
given with ``--trial-scip-index``. It is then checked, placed and joined as
any other, under the name :data:`TRIAL`, and ``scip.trial`` adds what it says
to the built-in analyzers' map. Of a scip-java index a trial reads the
documents the Java backend does not cover (Scala); an index of any other
backend's tool is that backend's. A trial's tool is unknown, so a position it
gives no encoding for is read both as UTF-16 units and as bytes, and a name
that is not one plain word, or that the C# compiler made up (``Finalize``,
``op_Addition``), is not compared. Nor is one the index also records a use at:
a C macro wrote it, and the source holds the macro's name there.

SEVERAL INDEXES. Those of one backend are joined as the backends join their
own runs: paths are made relative to the repository root and the messages are
laid end to end, which protobuf reads as one index. A file that two indexes
describe is taken from the one given first, so an index given twice adds
nothing. Copies of a file WITHIN one index are left to the backend.

WHICH DOCUMENTS ARE USED (:func:`_judged`). A document describes a file as it
was when the index was made, and SCIP stores no digest of it. What it stores
is where each name is defined, so the text there is compared with the name
(:func:`_written_name`, :func:`_describes`). One definition that is not where
the index says drops the whole document, and so does a file that is missing or
outside the repository. Dropped files keep what the built-in analyzer says of
them, and one warning counts and names them.

Names the source does not write, and are not compared (each found by measuring
the five producers' indexes):

* a package, a module or a file, and the ``META`` declarations scip-python and
  scip-typescript invent (``__init__:``, ``run0:``);
* a constructor the producer calls ``<init>``, and anything else in angle
  brackets; ``<constructor>``, ``<get>size`` and ``<set>size`` are compared by
  what they stand for;
* Kotlin's implicit lambda parameter ``it``, whose range is the lambda;
* a local for which the index gives no name.

A position where one of those is defined is not compared at all: the class a
default constructor sits on, a ``companion``. Other members a compiler
generates (a getter) sit on the declaration they come from, so a position is
judged by ALL its definitions: one that reads right is enough. In Kotlin the
``get`` or ``set`` of an explicit accessor stands for the property's name, and
a data class's parameter list for its ``copy``. Quotes around a name are not
part of it.

WHAT THE CHECK CANNOT SEE: an edit that moves no definition (a changed
expression on its own line, lines added below the last definition), and any
edit to a file whose document holds no comparable definition. The positions
in such a document are taken as they are, and the run's ``toolchain`` says how
many files that is.
"""
from __future__ import annotations

import hashlib
import json
import ntpath
import os
import posixpath
import re
from pathlib import Path
from typing import (
    Any, Callable, Dict, FrozenSet, Iterator, List, Mapping, MutableMapping, NamedTuple, Optional,
    Sequence, Set, Tuple, TYPE_CHECKING,
)

from . import backend_presence

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .ir import AnalysisRun

SUPPLIED_INDEX_ENV_VAR = "HYPERGUMBO_SCIP_INDEX"

#: ``metadata.tool_info.name`` -> the backend that translates that tool's index.
PRODUCERS: Dict[str, str] = {
    "rust-analyzer": "rust_analyzer",
    "scip-go": "scip_go",
    "scip-java": "scip_java",
    "scip-python": "scip_python",
    "scip-typescript": "scip_typescript",
}

#: What an index given with ``--trial-scip-index`` has for a backend.
TRIAL = "scip_trial"

#: The source files of a shipped backend's tool that its backend covers, for
#: the one tool that also indexes a language its backend does not.
_COVERED_SUFFIXES = {"scip-java": (".java", ".kt", ".kts")}

#: The backends whose tools leave ``Document.position_encoding`` unset and
#: count as their compilers do, in UTF-16 units. The others count bytes.
_UTF16_BY_DEFAULT = frozenset({"scip_java", "scip_python", "scip_typescript"})

#: ``Document.position_encoding`` -> (the codec whose units it counts, their width).
_UNITS = {1: ("utf-8", 1), 2: ("utf-16-le", 2), 3: ("utf-32-le", 4)}

_ROLE_DEFINITION = 0x01
_OUTSIDE, _MISSING, _CHANGED = "outside the repository", "not in the repository", "changed since the index was made"


class SuppliedIndexError(Exception):
    """An index given with ``--scip-index`` cannot be used; the message says why."""


class SuppliedIndex(NamedTuple):
    """One accepted index: who translates it, the file, where its paths start
    from the repository root (``""`` for the root) and what the file held."""

    backend: str
    file: str
    directory: str
    digest: str


def supplied_indexes(
    repo_root: Optional[Path], environ: Optional[Mapping[str, str]] = None,
) -> Tuple[SuppliedIndex, ...]:
    """The indexes accepted for ``repo_root``, in the order they were given."""
    written = (os.environ if environ is None else environ).get(SUPPLIED_INDEX_ENV_VAR)
    if not written or repo_root is None:
        return ()
    record = json.loads(written)
    if record["repository"] != str(repo_root.resolve()):
        return ()
    return tuple(SuppliedIndex(*one) for one in record["indexes"])


def supplied_backends(
    repo_root: Optional[Path], environ: Optional[Mapping[str, str]] = None,
) -> FrozenSet[str]:
    """The backends that read a supplied index for ``repo_root`` instead of running."""
    return frozenset(one.backend for one in supplied_indexes(repo_root, environ))


def cache_token(repo_root: Path, environ: Optional[Mapping[str, str]] = None) -> str:
    """What the results-cache key says of the supplied indexes: ``""`` without any.

    Order is part of it: of two indexes describing one file, the first wins.
    """
    given = [(one.backend, one.directory, one.digest) for one in supplied_indexes(repo_root, environ)]
    return f"scip-{_digest(json.dumps(given).encode())[:12]}" if given else ""


def settle_supplied_indexes(
    options: Sequence[str], repo_root: Path, *,
    trials: Sequence[str] = (),
    environ: Optional[MutableMapping[str, str]] = None,
    has_package: Optional[Callable[[str], bool]] = None,
) -> FrozenSet[str]:
    """Check what ``--scip-index`` (``options``) and ``--trial-scip-index``
    (``trials``) were given and record it for the run.

    Returns the backends that read one. Raises :class:`SuppliedIndexError` for
    the first option that cannot be used. With no option the variable is
    cleared: it never outlives the command it was written for.
    """
    env = os.environ if environ is None else environ
    env.pop(SUPPLIED_INDEX_ENV_VAR, None)
    if not options and not trials:
        return frozenset()
    root = repo_root.resolve()
    given: Dict[Tuple[str, str, str], SuppliedIndex] = {}
    for option, trial in [*((o, False) for o in options), *((o, True) for o in trials)]:
        one = _accepted(option, root, has_package, trial)
        given.setdefault((one.backend, one.directory, one.digest), one)
    env[SUPPLIED_INDEX_ENV_VAR] = json.dumps({"repository": str(root), "indexes": [*given.values()]})
    return supplied_backends(root, env)


def take_supplied_index(
    backend: str, repo_root: Path, *, run: "AnalysisRun", log: Callable[[str], None],
) -> Optional[bytes]:
    """The joined bytes of the indexes supplied for ``backend``, or None when none was.

    Only the documents that describe this tree are in it. ``log`` receives one
    line when some do not. The run's ``toolchain`` says that the evidence was
    supplied: by which tool it was made, where its paths start, its digest, and
    how many of the files used could not be checked.
    """
    given = [one for one in supplied_indexes(repo_root) if one.backend == backend]
    if not given:
        return None
    root = repo_root.resolve()
    parts: List[bytes] = []
    described: Set[str] = set()
    verdicts: Dict[str, str] = {}
    for one in given:
        data = _read(one.file)
        if _digest(data) != one.digest:
            raise SuppliedIndexError(f"{one.file} changed while hypergumbo was running")
        index = _parsed(data, one.file)
        kept: List[Any] = []
        unchecked = 0
        for document, path, unusable, compared in _judged(index, one, root):
            if unusable:
                verdicts.setdefault(path, unusable)
                continue
            verdicts[path] = ""
            if path not in described:
                document.relative_path = path
                kept.append(document)
                unchecked += not compared
        described.update(document.relative_path for document in kept)
        tool = index.metadata.tool_info
        source = _printable(f"{tool.name} {tool.version}, paths from {one.directory or '.'}, sha256 {one.digest}")
        if unchecked:
            source += f", {unchecked} of {len(kept)} files used unchecked (the index places no name in them)"
        run.toolchain["supplied_index"] = "; ".join(
            filter(None, [run.toolchain.get("supplied_index"), source]))
        index.ClearField("metadata")
        del index.documents[:]
        index.documents.extend(kept)
        parts.append(index.SerializeToString())
    if any(verdicts.values()):
        log(_left_out(backend, verdicts))
    return b"".join(parts)


def _accepted(
    option: str, root: Path, has_package: Optional[Callable[[str], bool]], trial: bool = False,
) -> SuppliedIndex:
    """One ``[DIR=]FILE`` as a :class:`SuppliedIndex`, or the reason it is none."""
    before, separator, after = option.partition("=")
    file = Path(after if separator else option)
    data = _read(str(file))
    index = _parsed(data, str(file))
    producer = index.metadata.tool_info.name
    if trial:
        if producer in PRODUCERS and producer not in _COVERED_SUFFIXES:
            raise SuppliedIndexError(
                f"{file} was made by {producer}, which hypergumbo reads: give it with --scip-index")
    elif producer not in PRODUCERS:
        raise SuppliedIndexError(
            f"{file} was made by {_printable(producer)!r}, which hypergumbo does not read. "
            f"It reads an index made by {', '.join(PRODUCERS)}. "
            f"To try this one, as an experiment: --trial-scip-index")
    elif not (has_package or backend_presence.has_package)(producer):
        raise SuppliedIndexError(
            f"reading {file} needs the hypergumbo-lang package for {producer}. "
            f"To set it up:  hypergumbo install-backend {producer}")
    holder = file.parent.resolve()
    if separator:
        start = (root / before).resolve()
        if not start.is_relative_to(root):
            raise SuppliedIndexError(f"{before!r} (in {option!r}) is not a directory inside {root}")
    else:
        start = holder if holder.is_relative_to(root) else root
    directory = start.relative_to(root).as_posix()
    accepted = SuppliedIndex(
        TRIAL if trial else PRODUCERS[producer], str(holder / file.name), "" if directory == "." else directory, _digest(data))
    _require_a_usable_document(index, accepted, root)
    return accepted


def _require_a_usable_document(index: Any, accepted: SuppliedIndex, root: Path) -> None:
    """Raise when not one document of ``index`` describes a file of this tree."""
    found = set()
    for _document, _path, unusable, _compared in _judged(index, accepted, root):
        if not unusable:
            return
        found.add(unusable)
    where = f"{accepted.directory or '.'} (from {root})"
    if _CHANGED in found:
        raise SuppliedIndexError(
            f"every file that {accepted.file} describes and {where} holds has changed since the index "
            f"was made. Make the index again from this revision")
    raise SuppliedIndexError(
        f"no file that {accepted.file} describes is under {where}. "
        f"Say which directory its paths start from: "
        f"--{'trial-' if accepted.backend == TRIAL else ''}scip-index DIR={accepted.file}")


def _read(file: str) -> bytes:
    try:
        return Path(file).read_bytes()
    except OSError as exc:
        raise SuppliedIndexError(f"cannot read the SCIP index {file}: {exc.strerror}") from exc


def _parsed(data: bytes, file: str) -> Any:
    """The index ``data`` holds. Bytes that parse and name no tool are not one:
    protobuf accepts an empty file, and some others by accident."""
    from google.protobuf.message import DecodeError

    from .scip.read import read_index

    try:
        index = read_index(data)
    except (DecodeError, IndexError):
        index = None
    if index is None or not index.metadata.tool_info.name:
        raise SuppliedIndexError(f"{file} is not a SCIP index")
    return index


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _printable(text: str) -> str:
    """Text out of an index as one short line a terminal can show."""
    return "".join(c if c.isprintable() else "?" for c in text)[:200]


def _left_out(backend: str, verdicts: Mapping[str, str]) -> str:
    """The one warning about the files that were not used (path -> why, or ``""``)."""
    dropped = {path: why for path, why in verdicts.items() if why}
    reasons = list(dropped.values())
    counts = ", ".join(f"{reasons.count(why)} {why}" for why in dict.fromkeys(reasons))
    names = ", ".join(_printable(path) for path in list(dropped)[:3])
    return (
        f"{len(dropped)} of the {len(verdicts)} files that the index supplied for "
        f"{backend.replace('_', '-')} describes were left out ({counts}): {names}"
        f"{', ...' if len(dropped) > 3 else ''}. The built-in analyzer still reads those that are here")


def _judged(
    index: Any, one: SuppliedIndex, root: Path,
) -> Iterator[Tuple[Any, str, str, bool]]:
    """``(document, path, why it cannot be used, whether a name was compared)``
    for each document, the reason ``""`` for a usable one. The path is from the repository root; of a document outside it
    only the file's name is given, since the rest is somebody's machine."""
    covered = _COVERED_SUFFIXES.get(index.metadata.tool_info.name, ()) if one.backend == TRIAL else ()
    for document in index.documents:
        path = posixpath.normpath(posixpath.join(one.directory, document.relative_path))
        if path.endswith(covered):  # the backend's, not the trial's: endswith(()) is False
            continue
        source: Optional[bytes] = None
        outside = posixpath.isabs(path) or ntpath.isabs(path) or path.split("/")[0] == ".."
        if not outside:
            try:
                file = (root / path).resolve()
                outside = not file.is_relative_to(root)
                if not outside and file.is_file():  # never a pipe, which would block
                    source = file.read_bytes()
            except (OSError, ValueError):  # unreadable, or a name no file can have
                pass
        if outside:
            yield document, ntpath.basename(path), _OUTSIDE, False
        elif source is None:
            yield document, path, _MISSING, False
        else:
            described = _describes(document, source, one.backend)
            yield document, path, _CHANGED if described is False else "", described is not None


def _describes(document: Any, source: bytes, backend: str) -> Optional[bool]:
    """Whether every definition the source should spell is where ``document``
    has it; ``None`` when it holds none to compare."""
    if document.position_encoding:
        encodings: Tuple[int, ...] = (document.position_encoding,)
    elif backend == TRIAL:
        encodings = (2, 1)
    else:
        encodings = (2 if backend in _UTF16_BY_DEFAULT else 1,)
    information = {info.symbol: info for info in document.symbols}
    names_at: Dict[Tuple[int, int, int], Set[str]] = {}
    written_by_a_macro = {
        tuple(o.range) for o in document.occurrences if not o.symbol_roles & _ROLE_DEFINITION
    } if backend == TRIAL else frozenset()
    for occurrence in document.occurrences:
        at = tuple(occurrence.range)
        if len(at) == 4 and at[0] == at[2]:
            at = (at[0], at[1], at[3])
        # Nothing to compare with: no position, an empty one, or several lines.
        if occurrence.symbol_roles & _ROLE_DEFINITION and len(at) == 3 and at[1] != at[2]:
            name = _written_name(occurrence.symbol, information.get(occurrence.symbol))
            if backend == TRIAL and (at in written_by_a_macro or not _PLAIN_NAME.fullmatch(name)):
                name = ""
            names_at.setdefault(at, set()).add(name)
    compared = {at: names for at, names in names_at.items() if "" not in names}
    lines = source.split(b"\n")
    return any(
        all(any(_reads(text, name) for text in texts_at(lines, at, encoding) for name in names)
            for at, names in compared.items())
        for encoding in encodings
    ) if compared else None


_QUOTES = "`'\""
_LOCAL_HOVER = re.compile(r"```ts\n(?:var|\(parameter\)) ([\w$]+)")
#: A name a trial compares: one word, and not one the C# compiler makes up.
_PLAIN_NAME = re.compile(r"(?!Finalize$|op_[A-Z])\w+")
_ACCESSOR = re.compile(r"<[gs]et>")


def _written_name(symbol: str, information: Any) -> str:
    """The name the source writes where ``symbol`` is defined, ``""`` when it
    writes none (the module docstring lists those)."""
    from .scip.descriptor import DescriptorKind, is_local_symbol, parse_scip_symbol

    if is_local_symbol(symbol):
        if information is None:
            return ""
        # scip-typescript names a local in its hover text alone.
        hover = _LOCAL_HOVER.match("".join(information.documentation[:1]))
        name = information.display_name or (hover.group(1) if hover else "")
        return "" if name == "it" or name.startswith("<") else str(name)
    try:
        leaf = parse_scip_symbol(symbol).descriptors[-1]
    except ValueError:
        return ""
    if leaf.kind in (DescriptorKind.NAMESPACE, DescriptorKind.META):
        return ""
    name = "constructor" if leaf.name == "<constructor>" else _ACCESSOR.sub("", leaf.name)
    return "" if name.startswith("<") else name


def _reads(text: str, name: str) -> bool:
    """Whether ``text`` is how the source writes ``name``."""
    return (
        text.strip(_QUOTES) == name.strip(_QUOTES)
        or text in ("get", "set")
        or (name == "copy" and text.startswith("("))
    )


def texts_at(lines: Sequence[bytes], at: Tuple[int, int, int], encoding: int) -> List[str]:
    """What the source holds at ``(line, start, end)``, nothing past its last line.

    Two readings on a line that opens with a byte-order mark, which some tools
    count and some do not."""
    number, start, end = at
    if not 0 <= number < len(lines) or start < 0:
        return []
    codec, width = _UNITS.get(encoding, _UNITS[1])
    line = lines[number].decode("utf-8", "replace")
    return [
        reading.encode(codec)[start * width:end * width].decode(codec, "replace")
        for reading in dict.fromkeys((line, line.removeprefix("\ufeff")))
    ]
