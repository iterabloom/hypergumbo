# SPDX-License-Identifier: AGPL-3.0-or-later
"""The library-signature catalogue: what a library producer RETURNS.

WHY THIS EXISTS. Every per-language return-type registry in the tree is built from
ANALYSED DECLARATIONS: an analyzer fills ``FileAnalysis.method_return_types`` during Pass 1
and :meth:`TreeSitterAnalyzer.analyze` aggregates it, first writer wins, into
``_method_return_type_registry`` for Pass 2. A receiver bound to a LIBRARY call therefore
cannot be typed at all -- there is no declaration in the repository to register -- and the
method-kind ``io_primitives`` rows across nine languages that need a typed receiver (820 of
them when this catalogue was proposed) stay unreachable no matter how correct they are.
Measured on Go: ``ln, _ := net.Listen(...)`` then ``ln.Accept()`` emits
``go:external:0-0:Accept`` and the catalogue's ``net.Listener.Accept`` row matches nothing.

WHY A SEPARATE FAMILY AND NOT A ``returns:`` KEY ON THE io_primitives ROWS (WI-lalot weighed
these in order): it is a SIGNATURE fact, not an I/O fact, and one file whose declared job is
"what boundary does this cross" should not also answer "what type does this return" -- the
shape INV-tutar cost 134 misclassified rows on; the CONSUMER is ``var_types`` in nine
analyzers, which also feeds slice quality, centrality, dead code and taint, so scoping the
data to I/O rows would under-serve its own users; and one table shape serves nine languages
where an io_primitives extension would be nine parallel additions to nine files, each able
to drift.

WHY IT NEEDS NO NEW RESOLUTION PATH. Rows are keyed exactly the way the existing registries
are keyed, so they merge into the SAME dict the analyzers already read, wherever that dict
is built: :meth:`TreeSitterAnalyzer.analyze`, plus the go, java and objc analyzers, which
keep their own aggregation and merge the rows there too. kotlin reads the rows directly to
type call chains, and python looks up a qualified member's row directly and derives its
type-preserving members from them. rust is the exception to "keyed exactly the way the
existing registries are": its rows are keyed by the receiver's FULL path
(``std::process::Command::spawn``), which no analysed row carries, and rust.py reads them
directly (``_rust_library_type``) only where the file's ``use`` proves the owner is std's,
so a repository's own ``Command`` never meets them. The merges use ``setdefault`` AFTER the analysed
rows, so an in-repo declaration always beats a catalogue guess -- a repository that vendors
its own ``File`` is described by its own source, not by this file.

THE KEY SHAPE IS PER-LANGUAGE AND IS THE ONE THING A ROW FILE CAN GET SILENTLY WRONG,
because a mis-keyed row simply never matches and no error is raised. Go is the sharp case:
keys carry an UNQUALIFIED receiver (``Listener.Accept``, the fold ``go.py::_bare_go_type``
performs) while VALUES are package-QUALIFIED (``net.Conn``), because the io-boundary module
slot needs the package. Each shipped built-in row file states its key shape in a header
comment (a community companion uses its built-in file's shape), and
:func:`load_library_signatures` refuses a row whose value is empty or whose key is not a
string, which is as much as a loader can check without re-implementing nine analyzers.

ONE LIBRARY, SEVERAL LANGUAGES (WI-jubim). kotlin and scala call the JDK directly, so they
read java.yaml's rows through :data:`ROW_PARENTS` instead of carrying copies of them; their
analyzers ask with java's key shape (the fully-qualified owner the file's import or java.lang
names). Before this they read no row at all, and ``Runtime.getRuntime().exec(c)`` left the
``subprocess`` sink unreachable in both.

LAYERING. A language's rows are built in four layers: its :data:`ROW_PARENTS` parent's
rows (whole, including the parent's user rows), then the built-in ``<lang>.yaml``, then
ADR-0061 community companion files (found by their ``language:`` line and
``provenance: community``), which only ADD keys the built-in file left free, then the
user's ``library_signatures.d`` files named ``<lang>``, which replace any shipped row. A
row file has two sections read this way: ``signatures`` (producer key -> returned type,
:func:`load_library_signatures`) and ``package_variables`` (``<package>.<Variable>`` ->
its type, :func:`load_library_package_variables`), for a typed value a library exposes
without a call, such as Go's ``http.DefaultClient``. Only the go analyzer reads the second
section. Two more sections are read only by python (WI-himim): ``tuple_returns``
(a producer that returns a tuple: ``asyncio.open_connection`` ->
``"asyncio.StreamReader, asyncio.StreamWriter"``, :func:`load_library_tuple_returns`)
and ``member_types`` (an attribute of a typed object:
``asyncio.subprocess.Process.stdout`` -> ``asyncio.StreamReader``,
:func:`load_library_member_types`).
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

_DIR = Path(__file__).parent / "library_signatures"

#: A language whose programs call ANOTHER language's library directly, and so
#: read that language's rows before their own (WI-jubim). ``Runtime.getRuntime()``
#: returns a ``java.lang.Runtime`` whichever JVM language calls it, so kotlin and
#: scala read java.yaml rather than carrying copies of its rows that would have
#: to agree with it and could drift.
#:
#: A CHILD READS ITS PARENT'S KEY SHAPE, which is what an entry here asserts and
#: why the table is not simply ``io_boundary._CATALOG_PARENTS``: a parent row is
#: only usable when the child's analyzer asks for it under the parent's key.
#: kotlin and scala qualify a JDK owner to the same fully-qualified path java
#: does (``java.lang.Runtime.getRuntime``), through the file's import or the
#: java.lang closed list. ``cpp <- c`` and ``elixir <- erlang`` are io parents
#: too, but no c.yaml or erlang.yaml row file exists and neither analyzer's key
#: shape has been checked against one, so they are not listed. Every entry must
#: also be an io parent (pinned by test): this table may be narrower than that
#: one, never a second, different family.
ROW_PARENTS: dict[str, str] = {"kotlin": "java", "scala": "java"}


_WHAT = "library signature file"

#: WI-hapon: the top-level keys a row file may carry.
_FILE_KEYS: frozenset[str] = frozenset({
    "provenance", "language", "retrieved", "signatures", "package_variables",
    "tuple_returns", "member_types",
})


def _rows_from(path: "Path", section: str = "signatures") -> dict[str, str]:
    """One section of a row file, validated. A mis-keyed row never matches and raises
    nothing, so the shape of a row is checked where it is read rather than where it
    is used."""
    from hypergumbo_core.yaml_catalogs import (
        CatalogueError,
        read_catalogue_yaml,
        reject_unknown_keys,
        unquoted_if_community,
    )

    raw: dict[str, Any] = read_catalogue_yaml(path, what=_WHAT)
    with unquoted_if_community(path, raw, what=_WHAT):
        # WI-hapon: a ``signature:`` typo read as no rows at all, and
        # ``module_completeness: partial`` sat in five shipped files with no reader
        # (deleted). ``provenance`` / ``retrieved`` feed the ADR-0061 tier.
        reject_unknown_keys(
            raw, _FILE_KEYS, origin=f"{_WHAT} {path}", where="top-level",
        )
        rows: Any = raw.get(section) or {}
        if not isinstance(rows, dict):
            raise CatalogueError(f"{path}: '{section}' must be a mapping")
        out: dict[str, str] = {}
        for key, value in rows.items():
            if not isinstance(key, str) or not isinstance(value, str) or not value:
                raise CatalogueError(
                    f"{path}: row {key!r} must map a string key to a non-empty type"
                )
            out[key] = value
        return out


def _community_companions(lang: str) -> "list[Path]":
    """Shipped files declaring ``provenance: community`` for ``lang`` (ADR-0061).

    ``<lang>.yaml`` holds the language's built-in rows. Third-party rows live in
    a companion file (``python-django.yaml``) that names its language on its
    ``language:`` line and declares itself community, because a file has one
    tier and a built-in file may name only the standard library.
    """
    from hypergumbo_core.yaml_catalogs import declares_community, read_catalogue_yaml

    found: "list[Path]" = []
    for path in sorted(_DIR.glob("*.yaml")):
        data = read_catalogue_yaml(path, what=_WHAT)
        if data.get("language") == lang and declares_community(data):
            found.append(path)
    return found


#: The sections of a row file that give a type (WI-himim, WI-jikik): every one
#: of them can type a receiver.
SECTIONS: tuple[str, ...] = (
    "signatures", "package_variables", "tuple_returns", "member_types",
)


def _load_section(lang: str, section: str) -> dict[str, str]:
    """The rows of one section that are in effect; see :func:`_layered`."""
    return {key: value for key, (value, _file) in _layered(lang, section).items()}


def _layered(lang: str, section: str) -> "dict[str, tuple[str, Optional[Path]]]":
    """``key -> (type, the community file that supplied it or None)``.

    The parent's rows (:data:`ROW_PARENTS`), then built-in rows, then
    community rows that only ADD, then the user's rows.

    ADR-0061 ruling 2: a community row never displaces a built-in one, so it
    takes a key only when the built-in file left it free. The user's channel
    still wins over both. A parent's rows arrive whole -- its own user channel
    included, so a user's java.yaml row reaches kotlin and scala too. The
    child's built-in and user rows replace them key by key; a child's community
    row still only ADDS, so it never displaces a row the parent ships.

    A user-channel file applies to ``lang`` when its file name or its
    ``language:`` key names it, so a file whose name says nothing about the
    language (one a tool installed under a name of its own) is read too. One
    that declares ``provenance: community`` only ADDS, like a shipped
    community companion; the user's own files still replace.
    """
    from hypergumbo_core.catalogue_home import user_channel_files
    from hypergumbo_core.yaml_catalogs import declares_community, read_catalogue_yaml

    def vouched(path: "Path") -> "dict[str, tuple[str, Optional[Path]]]":
        return {key: (value, None) for key, value in _rows_from(path, section).items()}

    parent = ROW_PARENTS.get(lang)
    out: "dict[str, tuple[str, Optional[Path]]]" = (
        _layered(parent, section) if parent else {})
    path = _DIR / f"{lang}.yaml"
    if path.is_file():
        out.update(vouched(path))
    for companion in _community_companions(lang):
        for key, value in _rows_from(companion, section).items():
            out.setdefault(key, (value, companion))
    own: "list[Path]" = []
    for user_file in user_channel_files("library_signatures"):
        data = read_catalogue_yaml(user_file, what=_WHAT)
        if lang not in (user_file.stem, data.get("language")):
            continue
        if declares_community(data):
            for key, value in _rows_from(user_file, section).items():
                out.setdefault(key, (value, user_file))
        else:
            own.append(user_file)
    for user_file in own:
        out.update(vouched(user_file))
    return out


def _result_types(section: str, value: str) -> "list[str]":
    """The types one row's value names: one, or a tuple's positions."""
    if section == "tuple_returns":
        return [part.strip() for part in value.split(",") if part.strip()]
    return [value]


def community_result_types(lang: str) -> "dict[str, tuple[Path, ...]]":
    """``type -> the community files it rests on``, for every type a receiver
    can come to hold through a community row in effect (ADR-0061 ruling 2).

    A row that types a receiver does two things. It lets the catalogue be
    asked what the calls on that receiver do, which can only add a finding.
    And it takes those calls out of the untyped-receiver disclosures that
    qualify a clean verdict, which makes the verdict cleaner: with
    ``copy.copy: io.StringIO`` from a community file, "writes nothing to the
    file system" read ``confirmed`` where it had read ``confirmed`` with
    caveats. ``verify_claims.community_typed_receiver_scope`` reads this map
    to keep the disclosure.

    WHICH TYPES. Those a community row in effect names as its result, in any
    section (:data:`SECTIONS`), and then every type reached FROM one of them
    through a row of any tier: with a community ``lib.open: lib.Handle`` and a
    built-in ``lib.Handle.stream: lib.Stream``, a receiver typed
    ``lib.Stream`` rests on the community row too. A row is keyed by its
    owner type followed by ``.`` or ``::`` and a member.

    Not cached: a caller asks once per language per run, and the files under
    the user's channel change between runs of one process (tests, a pull).
    """
    rows: "list[tuple[str, list[str], Optional[Path]]]" = []
    for section in SECTIONS:
        for key, (value, community_file) in _layered(lang, section).items():
            rows.append((key, _result_types(section, value), community_file))
    found: "dict[str, set[Path]]" = {}
    for _key, types, community_file in rows:
        if community_file is not None:
            for name in types:
                found.setdefault(name, set()).add(community_file)
    changed = True
    while changed:
        changed = False
        for key, types, _file in rows:
            owners = [t for t in found if key.startswith((t + ".", t + "::"))]
            if not owners:
                continue
            files = set().union(*(found[t] for t in owners))
            for name in types:
                if not files <= found.get(name, set()):
                    found.setdefault(name, set()).update(files)
                    changed = True
    return {name: tuple(sorted(files)) for name, files in sorted(found.items())}


@lru_cache(maxsize=None)
def load_library_signatures(lang: str) -> dict[str, str]:
    """``<producer key>`` -> ``<returned type>`` for one language, or ``{}``.

    Returns an empty mapping for a language with no row file and no
    :data:`ROW_PARENTS` entry, which is the common case and is not an error:
    most analyzers have no catalogue to feed yet. kotlin and scala have no file
    of their own and return java's rows.

    THE USER'S CHANNEL WINS OVER THE SHIPPED ROWS, and is read here rather than
    merely declared: ADR-0047 ruling 3 exists because ``io_primitives.d`` was
    advertised to users while nothing scanned it, and declaring a channel that no
    loader consults repeats exactly that. A user row for the same key replaces the
    shipped one — a collision means the user knows something about their own
    build that this file cannot. The shipped rows are the standard library,
    plus community rows (since INV-mumov's Phase 6 PR 1, the Django QuerySet API)
    that only add.
    """
    return _load_section(lang, "signatures")


def _split_tuple(key: str, value: str, origin: str) -> tuple[str, ...]:
    """A ``tuple_returns`` value split by position, every position non-empty (WI-himim)."""
    from hypergumbo_core.yaml_catalogs import CatalogueError

    types = tuple(part.strip() for part in value.split(","))
    if len(types) < 2 or not all(types):
        raise CatalogueError(
            f"{origin}: tuple_returns row {key!r} must list two or more non-empty types"
        )
    return types


@lru_cache(maxsize=None)
def load_library_tuple_returns(lang: str) -> dict[str, tuple[str, ...]]:
    """``<producer key>`` -> the types of the tuple it returns, by position (WI-himim).

    ``reader, writer = await asyncio.open_connection(h, p)``: the producer returns
    a ``(StreamReader, StreamWriter)`` pair, which a single-typed ``signatures``
    row cannot say, and nine analyzers read that section's values as one type
    each. So it is a section of its own, read only where a TUPLE target is typed
    (python), and the value stays a string -- ``"A, B"`` -- so every section of
    a row file has one shape; :func:`_split_tuple` refuses a value that does
    not split into two or more non-empty positions. Layered like the others:
    built-in, then community rows that only add, then the user's rows, which
    replace.
    """
    return {
        key: _split_tuple(key, value, f"{_WHAT} ({lang})")
        for key, value in _load_section(lang, "tuple_returns").items()
    }


@lru_cache(maxsize=None)
def load_library_member_types(lang: str) -> dict[str, str]:
    """``<type>.<attribute>`` -> the attribute's type (WI-himim).

    A MEMBER ATTRIBUTE is how a library object hands over another typed object
    without a call: ``proc.stdout`` is the ``StreamReader`` of an
    ``asyncio.subprocess.Process``. ``signatures`` keys producers that are
    CALLED and ``package_variables`` module-level values; this keys an
    attribute read off an object already typed, so ``proc.stdout.read()`` can
    reach the reader's rows. Only python reads it today.
    """
    return _load_section(lang, "member_types")


@lru_cache(maxsize=None)
def load_library_package_variables(lang: str) -> dict[str, str]:
    """``<package>.<Variable>`` -> ``<its type>`` for one language, or ``{}`` (WI-jikik).

    A PACKAGE VARIABLE is the other way a library hands a program a typed value,
    besides a producer call: ``http.DefaultClient`` is an ``*http.Client`` that no
    call returned. The return-type rows above cannot key it, because nothing is
    called, so it has its own section (``package_variables``) of the same row file.
    It is read the same way, and the user's channel wins in the same way.
    """
    return _load_section(lang, "package_variables")
