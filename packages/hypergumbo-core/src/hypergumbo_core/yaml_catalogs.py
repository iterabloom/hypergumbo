# SPDX-License-Identifier: AGPL-3.0-or-later
"""Canonical registry of YAML catalog directories shipped under hypergumbo-core.

Hypergumbo's analysis pipeline reads several categories of YAML data alongside
the Python source: framework patterns for symbol enrichment, per-language I/O
primitive catalogs and their community overlays, dataflow classification
rules, CFG node mappings, taint sources / sanitizers / sinks, per-language
function summaries, URL-folding rules, and library signatures. Each lives in
its own subdirectory of this package and is indexed here; most have their own
loader (``io_boundary`` serves two families and ``taint`` three) and most name a
governing ADR (``adr`` is optional). This module is the single index over all
of them.

Why this exists. The catalog set grew organically — ``frameworks/`` landed in
the initial pattern-system work, ``io_primitives/`` landed with ADR-0016, the
``dataflow_patterns/`` + ``cfg_nodes/`` + ``taint_*`` + ``function_summaries/``
family landed across ADR-0015 / ADR-0017, ADR-0047 added the user-channel
and community-overlay families, and ``agent_instructions/`` came with the
sketch's holdback of agent instruction files. With twelve registered directories holding
well over a hundred YAML files (``enumerate_catalogs`` gives the live count)
there is no longer a single place to enumerate them. Without a
registry, new categories drift in and out of documentation, generate-architecture
counted only ``frameworks/``, and there was no drift-detection equivalent to the
canonical-registry / drift-linter pattern used for ``Edge.edge_type`` /
``Symbol.kind`` / ``Edge.evidence_type`` (ADR-0023 / 0027 / 0028).

How it works. ``YAML_CATALOGS`` is the source of truth — one ``CatalogSpec``
per directory, naming the directory, the loader module that consumes it, the
governing ADR (optional), and a one-line purpose — plus the ADR-0047 ruling-7
extensibility fields ``user_channel`` / ``no_channel_reason`` and their
``channel_scope`` / ``channel_gated`` / ``channel_stage`` qualifiers, which
declare whether a category can be extended from a user's own config directory
and, if not, why. ``channel_stage`` says whether the survey's analysis reads the
channel, which is what decides whether the results-cache key must carry it. ``enumerate_catalogs()`` walks the
package root and pairs each registered spec with its actual ``*.yaml`` file
count. ``validate_registry()`` returns drift findings — registered directories that
are absent, on-disk YAML directories not yet registered, ruling-7 declaration
incoherence, and derived-channel-name mismatches (:func:`_validate_user_channels`)
— and accepts a ``catalogs=`` override for testing; the companion
``scripts/yaml-catalog-index --check`` mode exits non-zero on any finding.

One error type for every family. A catalogue file a user path supplied can be
unparseable or the wrong shape, and that is the same event whichever loader
meets it: :class:`CatalogueError` is the base every loader's refusal derives
from (``TaintCatalogError``, ``IoPrimitiveOverlayError``,
``DuplicateYamlKeyError``, and the summary, framework, library-signature and
dataflow loaders raise it directly), and ``cli.main`` maps that one type to
exit 2 naming the file. Per-family handlers stay where they print a better
sentence; the chokepoint is what stops a family that forgot from surfacing as
an "internal error" with exit 1, which ``verify-claims`` reserves for
``violated``. :func:`read_catalogue_yaml` is the parse-and-shape check the
loaders share, so the message a reader gets names the file the same way in
every family.

A community file's own words are not in the refusal. A file that declares
``provenance: community`` was written by somebody the reader may never have
heard of, and a refusal is output that people and agents read. The loaders
quote what they refuse (an unknown key, a bad value, the line a YAML error
points at), which for such a file prints a stranger's text on stderr of every
command that loads the family. So each loader reads a file's rows inside
:func:`unquoted_if_community`, which replaces any refusal raised for a
community file by one built from the file's path and the kind of failure, and
:func:`read_catalogue_yaml` does the same for a file that does not parse,
going by the text (:func:`text_declares_community`), since there is no parsed
value to ask. The user's own files, and files with no provenance line, are
quoted as before: removing that line is how a reader says a file is theirs.
"""

from __future__ import annotations

import copy
import datetime
import os
import re
import threading
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import yaml

from . import kept_work


@dataclass(frozen=True)
class CatalogSpec:
    """One YAML catalog directory under ``hypergumbo_core/``.

    The last two fields are REQUIRED and carry no default, which is the whole
    mechanism behind ADR-0047 ruling 7: a new catalogue family cannot be
    constructed — and therefore cannot land — without someone deciding whether
    users may extend it. The registry answers extensibility instead of the
    answer being scattered across loaders, docs and habit.

    The test ruling 10 applies is "does the family describe the USER'S world or
    the LANGUAGE'S". ``cfg_nodes`` rows are tree-sitter node types, so a user
    cannot know better than the grammar; ``url_folding`` rows name Python
    functions inside the shipped package, so a user file could only reference
    engines already present and the channel would be inert.

    Attributes:
        directory: The catalog directory name under the package root.
        purpose: One-line description of what the catalog holds.
        loader: Dotted module path of the code that consumes it.
        adr: Governing ADR, when the family has one.
        user_channel: Per-family overlay directory under
            ``$XDG_CONFIG_HOME/hypergumbo/`` (repo tier: ``<repo>/.hypergumbo/``),
            or ``None`` when the family is internal. Always ``f"{directory}.d"``
            when set — derived, never independently chosen, so the two names
            cannot drift apart.
        no_channel_reason: Why an internal family has no channel. Required
            exactly when ``user_channel`` is ``None``; supplying both is a
            contradiction and the registry gate refuses it.
        channel_scope: The YAML section the channel is limited to, when a
            family is MIXED. ``dataflow_patterns`` is the live case: its
            grammar rows are internal by the ``cfg_nodes`` reasoning while its
            ``library_patterns`` rows are regexes over call syntax that a user
            with an in-house collection type has a legitimate row to add.
            Granting the file would hand over the grammar rules too.
        channel_gated: The caveat a user-supplied entry must ride, when
            accepting one changes what the tool will CLAIM rather than only
            what it sees. ``function_summaries`` is the live case: a
            terminating user summary IS a sanitizer declaration.
        channel_stage: WHEN the channel is read, required exactly when
            ``user_channel`` is set (``validate_registry`` refuses a channel
            without one). :data:`CHANNEL_STAGE_ANALYSIS` means the survey's
            analysis reads it, so its contents shape the cached behavior map
            and are folded into the results-cache key
            (``catalogue_home.analysis_channel_token``); without that a cached
            survey keeps answering after the file changes, or breaks.
            :data:`CHANNEL_STAGE_COMMAND` means a command reads it on every
            run over the cached graph (``io-boundaries``, ``verify-claims``),
            so keying the cache on it would only force a needless re-survey.
            ``test_results_cache_input_key`` pins the declaration against what
            a survey actually reads.
    """

    directory: str
    purpose: str
    loader: str
    adr: Optional[str]
    user_channel: Optional[str]
    no_channel_reason: Optional[str]
    channel_scope: Optional[str] = None
    channel_gated: Optional[str] = None
    channel_stage: Optional[str] = None


#: ``CatalogSpec.channel_stage`` values: read by the survey's analysis (and so
#: part of the results-cache key), or by a command over the cached graph.
CHANNEL_STAGE_ANALYSIS = "analysis"
CHANNEL_STAGE_COMMAND = "command"
_CHANNEL_STAGES = (CHANNEL_STAGE_ANALYSIS, CHANNEL_STAGE_COMMAND)


YAML_CATALOGS: tuple[CatalogSpec, ...] = (
    CatalogSpec(
        directory="frameworks",
        purpose="Framework + convention patterns for symbol enrichment "
        "(decorators, annotations, naming conventions).",
        loader="hypergumbo_core.framework_patterns",
        adr="ADR-3aaa",
        # Conventions, including in-house ones — the user's world.
        user_channel="frameworks.d",
        no_channel_reason=None,
        channel_stage=CHANNEL_STAGE_ANALYSIS,
    ),
    CatalogSpec(
        directory="dataflow_patterns",
        purpose="Per-language dataflow access-mode classification rules.",
        loader="hypergumbo_core.dataflow",
        adr="ADR-0015",
        # MIXED: grammar rows are internal, library_patterns rows are
        # regexes over call syntax that an in-house collection type needs.
        user_channel="dataflow_patterns.d",
        no_channel_reason=None,
        channel_scope="library_patterns",
        channel_stage=CHANNEL_STAGE_ANALYSIS,
    ),
    CatalogSpec(
        directory="io_primitives",
        purpose="Per-language I/O primitive catalog (filesystem, network, "
        "subprocess, env, IPC, browser storage).",
        loader="hypergumbo_core.io_boundary",
        adr="ADR-0016",
        # Libraries and their I/O. The channel already exists.
        user_channel="io_primitives.d",
        no_channel_reason=None,
        channel_stage=CHANNEL_STAGE_COMMAND,
    ),
    CatalogSpec(
        directory="io_primitives_overlays",
        purpose="Community I/O primitive overlays that ship in the wheel and "
        "load by default, disclosed as unvouched (ADR-0047).",
        loader="hypergumbo_core.io_boundary",
        adr="ADR-0047",
        user_channel=None,
        no_channel_reason="These rows describe the user's world, but the "
        "user's extension point for them is the io_primitives channel, not a "
        "second one: a user entry in io_primitives.d displaces a community "
        "row on a qualified-name collision. Giving this family its own "
        "channel would create two homes for one kind of edit.",
    ),
    CatalogSpec(
        directory="cfg_nodes",
        purpose="Per-language tree-sitter node mappings for the CFG builder.",
        loader="hypergumbo_core.cfg",
        adr="ADR-0017",
        user_channel=None,
        no_channel_reason="Rows are tree-sitter node types and field names "
        "against a named grammar version. A user cannot know better than the "
        "grammar, and a wrong row silently breaks the CFG, which silently "
        "breaks the taint walk.",
    ),
    CatalogSpec(
        directory="taint_sources",
        purpose="Trust-zone source declarations for taint-flow analysis.",
        loader="hypergumbo_core.taint",
        adr="ADR-0017",
        # The user's trust model. The channel already exists.
        user_channel="taint_sources.d",
        no_channel_reason=None,
        channel_stage=CHANNEL_STAGE_COMMAND,
    ),
    CatalogSpec(
        directory="taint_sanitizers",
        purpose="Sanitizer declarations for taint-flow analysis.",
        loader="hypergumbo_core.taint",
        adr="ADR-0017",
        user_channel="taint_sanitizers.d",
        no_channel_reason=None,
        channel_stage=CHANNEL_STAGE_COMMAND,
    ),
    CatalogSpec(
        directory="taint_sinks",
        purpose="Built-in taint sinks with NO I/O-boundary counterpart "
        "(code_execution, dom_injection); every I/O sink is derived from "
        "io_primitives instead.",
        loader="hypergumbo_core.taint",
        adr="ADR-0060",
        # ADR-0061 ruling 7: the operator's taint model gets ONE persistent
        # home, for sinks as for sources and sanitizers. The claims file
        # travels with the repository and a flag lasts one run, so neither
        # can be that home. (An I/O sink still belongs in io_primitives.d.)
        user_channel="taint_sinks.d",
        no_channel_reason=None,
        channel_stage=CHANNEL_STAGE_COMMAND,
    ),
    CatalogSpec(
        directory="taint_value_flow",
        purpose="C++ value-flow rows of the opt-in taint overlays: the "
        "argument a read fills, the argument positions and non-call uses that "
        "are sinks, and the names that check a value.",
        loader="hypergumbo_core.cxx_value_flow",
        adr=None,
        user_channel=None,
        no_channel_reason="A file here is one half of a shipped overlay a run "
        "names with --taint-overlay, and says which calls CHECK a value: a "
        "user file could clear a flow by naming a call, which only "
        "taint_sanitizers.d may do.",
    ),
    CatalogSpec(
        directory="function_summaries",
        purpose="Per-language function summaries (return-type and "
        "side-effect annotations consumed by language-config).",
        loader="hypergumbo_core.function_summaries",
        adr="ADR-0017",
        # Dependency behaviour — where a user knows what the tool cannot see.
        # GATED: a terminating user summary IS a sanitizer declaration, so it
        # changes what the tool CLAIMS, not only what it sees.
        user_channel="function_summaries.d",
        no_channel_reason=None,
        channel_gated="CAVEAT_USER_SUPPLIED_SANITIZER",
        channel_stage=CHANNEL_STAGE_COMMAND,
    ),
    CatalogSpec(
        directory="url_folding",
        purpose="Per-idiom URL-folding declarations (string interpolation, "
        "array join, ...) wiring active route-detector languages to engine "
        "functions in hypergumbo_core.url_folding.",
        loader="hypergumbo_core.url_folding",
        adr=None,
        user_channel=None,
        no_channel_reason="Rows name an engine function inside "
        "url_folding/__init__.py, so a user file could only reference engines "
        "the package already contains — the channel would be inert without "
        "also accepting user code.",
    ),
    CatalogSpec(
        directory="library_signatures",
        purpose="Per-language library signatures: the type a producing function "
        "returns, so a receiver bound to a LIBRARY call can be typed at all.",
        loader="hypergumbo_core.library_signatures",
        adr="ADR-0006",
        # ADR-0047 ruling 10's test is "does the family describe the USER'S world
        # or the LANGUAGE'S". These rows describe LIBRARIES, and an in-house
        # factory returning an in-house type is exactly the row a user has and
        # the shipped catalogue cannot.
        user_channel="library_signatures.d",
        no_channel_reason=None,
        channel_stage=CHANNEL_STAGE_ANALYSIS,
    ),
    CatalogSpec(
        directory="agent_instructions",
        purpose="Files coding-agent tools load as instructions, keyed by the "
        "tool that reads each; the sketch lists them and quotes none.",
        loader="hypergumbo_core.agent_instructions",
        adr=None,
        user_channel=None,
        no_channel_reason="Rows name the files published coding-agent tools "
        "load, a fact about those tools rather than about the user's code or "
        "libraries, and a row only ever holds text back: a missing row is a "
        "fix to ship to every user, not a local preference.",
    ),
)


#: ADR-0061 ruling 3: the tiers a SHIPPED catalogue file declares on its
#: ``provenance:`` line -- ``builtin`` (standard-library rows hypergumbo
#: vouches for) or ``community`` (third-party rows it ships without
#: maintaining). The tier is read from that line, never from the directory a
#: file sits in; ``test_catalogue_scope_gates.py`` refuses a shipped file that
#: declares neither, and a built-in file that names a third-party library.
PROVENANCE_BUILTIN = "builtin"
PROVENANCE_COMMUNITY = "community"


def declares_builtin(data: object) -> bool:
    """True when a parsed catalogue file declares ``provenance: builtin``.

    THE ONE RULE FOR A SHIPPED FILE (WI-fuzat): it is ``builtin`` only when it
    says so, and any other shipped file is treated as community -- it may add,
    never make a verdict cleaner. Three rules used to decide "builtin" (an
    explicit line, "not community", and path-or-line) and agreed only because
    ``test_catalogue_scope_gates.py`` forces every shipped file to declare one
    of the two; a file that slipped past that gate now lands on the
    withholding side under every reader. A file the operator supplied is
    asked :func:`declares_community` instead: it is theirs unless it says
    otherwise.
    """
    return isinstance(data, dict) and data.get("provenance") == PROVENANCE_BUILTIN


#: What a community file says once its reader has vouched for it with a
#: command (``hypergumbo social vouch`` writes it). TRUSTED LIKE THE READER'S
#: OWN: every loader asks :func:`declares_community`, which this value does
#: not satisfy, so its rows replace and grant as the reader's own rows do. It
#: differs from a file with no provenance line in one place, the frameworks
#: loader, which ADDS a vouched file's rows to the definition where the
#: reader's own file replaces it whole (``framework_patterns``): the file
#: came from someone else and holds a few rows, not a definition.
PROVENANCE_VOUCHED = "vouched"


def declares_vouched(data: object) -> bool:
    """True when a parsed catalogue file declares ``provenance: vouched``."""
    return isinstance(data, dict) and data.get("provenance") == PROVENANCE_VOUCHED


def declares_community(data: object) -> bool:
    """True when a parsed catalogue file declares ``provenance: community``.

    A community row ADDS and never displaces a built-in one (ADR-0061 ruling
    2), so the loaders that merge by key ask this of each shipped file.
    """
    return isinstance(data, dict) and data.get("provenance") == PROVENANCE_COMMUNITY


#: Every value a catalogue file's ``provenance:`` line may hold.
KNOWN_PROVENANCE: tuple[str, ...] = (
    PROVENANCE_BUILTIN, PROVENANCE_COMMUNITY, PROVENANCE_VOUCHED)


def refuse_unknown_provenance(
    data: object, path: object, *, what: str = "catalogue file",
    error: "type[CatalogueError] | None" = None,
) -> None:
    """Refuse a parsed catalogue file whose ``provenance:`` value is not known.

    THE LINE FAILS CLOSED. The predicates above compare with one exact word
    each, and a file in the reader's folder is asked only
    :func:`declares_community`: any other value means "the reader's own", whose
    rows replace shipped rows, grant completeness and can make a verdict
    cleaner. So a misspelled ``community`` would hand a stranger's file the
    trust the line exists to withhold, with nothing said. A file with the key
    and a value outside :data:`KNOWN_PROVENANCE` (a string not on the list, or
    no string at all) is refused instead, in every family, wherever it sits.

    The message names the file and the words allowed and holds none of the
    line: what stands there is the file author's text, and the author of such
    a file is not known to be the reader. A file with no line is untouched.
    """
    if not isinstance(data, dict) or "provenance" not in data:
        return
    value = data["provenance"]
    if isinstance(value, str) and value in KNOWN_PROVENANCE:
        return
    raise (error or CatalogueError)(
        f"{what} {path}: its `provenance:` line holds a value hypergumbo does "
        f"not know (the values are {', '.join(KNOWN_PROVENANCE)}), so the file "
        "is not read. Write `community` for rows you do not vouch for, or "
        "delete the line if the file is your own. The value is not quoted "
        "here: open the file to see it."
    )


#: What stands in for a ``retrieved:`` value that is not a calendar day.
NOT_A_DATE = "not a date"

_ISO_DAY = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")


def displayed_retrieved(value: object, missing: str = "undated") -> str:
    """How a catalogue file's ``retrieved:`` value is shown: as a day, or not at all.

    The value is the file author's, no loader checks its shape, and a run
    prints it whether or not a row of the file matched anything: for a file
    that declares ``provenance: community`` that is text from a stranger in
    output people and agents read. So only a calendar day is shown: a YAML
    date, or a string of the form ``YYYY-MM-DD`` in ASCII digits and nothing
    else. A value that is absent or empty is ``missing``. Anything else (other
    text, a number, a list or mapping, which ``str()`` would expand alias by
    alias) is :data:`NOT_A_DATE`, a fixed phrase that holds none of it.
    """
    if value is None or value == "":
        return missing
    if isinstance(value, datetime.datetime):
        return value.date().isoformat()
    if isinstance(value, datetime.date):
        return value.isoformat()
    if isinstance(value, str) and _ISO_DAY.match(value):
        return value
    return NOT_A_DATE


class CatalogueError(Exception):
    """A catalogue file could not be parsed or has the wrong shape.

    The message names the file. ``cli.main`` turns any instance into
    ``Error: <message>`` and exit 2 (bad input): a broken catalogue means the
    command could not do what it was asked, which is never a clean result (0),
    never ``violated`` (1) and, for ``verify-claims``, never ``inconclusive``
    (4).
    """


#: What a refusal says in place of a community file's own words.
COMMUNITY_TEXT_WITHHELD = (
    "The file declares provenance: community, so its own words are not quoted "
    "here: open it to see what is wrong, or remove it."
)

_COMMUNITY_LINE = re.compile(
    r"""^provenance:[ \t]*(?P<q>['"]?)community(?P=q)[ \t]*(?:#.*)?$""", re.MULTILINE)

#: What a loader can raise on a file whose rows are the wrong shape. ``re.error``
#: is not a ``ValueError``: a pattern that does not compile reached the CLI as
#: an internal error, quoting the pattern.
LOAD_FAILURES: "tuple[type[Exception], ...]" = (
    KeyError, TypeError, ValueError, AttributeError, re.error)

#: Those, and a loader's own refusal: what :func:`unquoted_if_community` replaces.
_REPLACED: "tuple[type[Exception], ...]" = (CatalogueError, *LOAD_FAILURES)


def text_declares_community(text: str) -> bool:
    """Whether a file's TEXT has a top-level ``provenance: community`` line.

    For a file that does not parse, where there is no value to hand
    :func:`declares_community`. It errs toward not quoting: a line that only
    looks like the declaration (inside a block scalar, say) withholds the
    quoted line of an error and changes nothing else."""
    return _COMMUNITY_LINE.search(text) is not None


@contextmanager
def unquoted_if_community(
    path: Path, data: object, *, what: str = "catalogue file",
    error: "type[CatalogueError]" = CatalogueError,
) -> "Iterator[None]":
    """Read one parsed catalogue file's rows inside this.

    For a file that declares ``provenance: community``, any refusal
    (:class:`CatalogueError`) and any of :data:`LOAD_FAILURES` raised inside
    is replaced by ``error`` naming ``path`` and the failure's type, with no
    word of the file and no chained exception (whose message would carry
    them). For any other file nothing changes: the refusal passes as raised,
    quoting what it refuses.
    """
    if not declares_community(data):
        yield
        return
    try:
        yield
    except _REPLACED as exc:
        raise error(
            f"{what} {path} was refused ({type(exc).__name__}). "
            + COMMUNITY_TEXT_WITHHELD
        ) from None


def reject_unknown_keys(
    observed: Any,
    allowed: "frozenset[str] | set[str]",
    *,
    origin: str,
    where: str,
    error: "type[Exception]" = CatalogueError,
    reasons: "Optional[dict[str, str]]" = None,
) -> None:
    """Refuse a mapping key no reader reads, naming it (WI-rinaz, WI-hapon).

    A catalogue key nothing reads is a WRITE-ONLY KNOB: the file reports
    loaded and the key does nothing. ``net_sendd:`` in an io_primitives
    overlay loaded with zero rows and no message, so the overlay's author
    believed a claim they never made. Every catalogue loader refuses an
    unknown key the way the claims file does, through this one helper, so
    the message and the near-miss hint read the same in every family.

    ``origin`` names the file (``"taint catalog /x.yaml"``), ``where`` the
    level (``"top-level"``, ``"net_send row"``); ``reasons`` maps a key to a
    sentence saying where that key's meaning actually lives.
    """
    import difflib

    unknown = sorted(str(key) for key in observed if key not in allowed)
    if not unknown:
        return
    close = difflib.get_close_matches(unknown[0], sorted(allowed), n=3, cutoff=0.5)
    hint = f" Did you mean: {', '.join(close)}?" if close else ""
    raise error(
        f"{origin}: unknown {where} key(s) "
        f"{', '.join(repr(k) for k in unknown)}, which nothing reads "
        f"(allowed: {', '.join(sorted(allowed))}).{hint}"
        + "".join((reasons or {}).get(k, "") for k in unknown)
    )


#: Documents already parsed in this process, keyed by (which parser, the
#: TEXT parsed), most recently used last. See :func:`parse_yaml_once`.
_PARSED_YAML: "OrderedDict[tuple[str, str], Any]" = OrderedDict()
_PARSED_YAML_MAX = 256
_PARSED_YAML_LOCK = threading.Lock()


def _parsed_yaml_after_fork() -> None:
    """A new lock in a forked child (``forked_workers``): another thread
    may have held the old one at the fork, and it does not exist here to
    release it."""
    global _PARSED_YAML_LOCK
    _PARSED_YAML_LOCK = threading.Lock()


if hasattr(os, "register_at_fork"):  # pragma: no branch - every POSIX Python
    os.register_at_fork(after_in_child=_parsed_yaml_after_fork)


def parse_yaml_once(parser: str, content: str, parse: Callable[[], Any]) -> Any:
    """What ``parse()`` makes of ``content``, parsed once per process.

    WHY. The shipped catalogues are read again and again within one run:
    ``load_catalog`` parses its file on every call, and one ``verify-claims``
    makes about forty such calls for fifteen files, then reads the library
    signatures, the dataflow patterns and the catalogue tiers the same way.
    PyYAML's parser is pure Python: 0.26 s for the fifteen I/O catalogues on
    an idle machine, and 30% of the test time of the forty slowest test files
    (87,522 documents).

    THE RULES THAT MAKE KEEPING THE RESULT SAFE.

    * The key is the whole text (and ``parser``, the name of the parser, since
      two parsers may read one text differently). An edited file is a
      different key and is parsed again: nothing has to notice the edit, and
      a path is never a key.
    * Every caller gets its own deep copy (3 ms for the fifteen catalogues),
      so a caller that changes what it was handed changes nobody else's.
    * A text ``parse`` refuses is not kept. It is refused again on every
      call, by that call's ``parse``, so the message names that call's file.
    * At most ``_PARSED_YAML_MAX`` texts are kept, the least recently used
      going first, so a process that loads many distinct files stays bounded.
    """
    key = (parser, content)
    kept_work.used(parse_yaml_once, key)
    with _PARSED_YAML_LOCK:
        if key in _PARSED_YAML:
            _PARSED_YAML.move_to_end(key)
            return copy.deepcopy(_PARSED_YAML[key])
    with kept_work.filling(parse_yaml_once, key):
        document = parse()
        with _PARSED_YAML_LOCK:
            _PARSED_YAML[key] = document
            _PARSED_YAML.move_to_end(key)
            while len(_PARSED_YAML) > _PARSED_YAML_MAX:
                _PARSED_YAML.popitem(last=False)
    return copy.deepcopy(document)


def safe_load_once(content: str) -> Any:
    """``yaml.safe_load(content)``, parsed once per process per text
    (:func:`parse_yaml_once`). A ``yaml.YAMLError`` propagates every time."""
    return parse_yaml_once("safe", content, lambda: yaml.safe_load(content))


def read_catalogue_yaml(
    path: Path,
    *,
    what: str = "catalogue file",
    error: "type[CatalogueError]" = CatalogueError,
    mapping: bool = True,
) -> Any:
    """Parse one catalogue file, refusing it with ``error`` naming ``path``.

    ``what`` is the noun the message uses ("taint catalog", "function summary
    file"). With ``mapping`` (the default) the document must be a mapping, and
    an empty file reads as ``{}``; without it the parsed value is returned
    as-is, for a question (``declares_community``) that has an answer for any
    shape and leaves the shape to the real load.
    """
    text = path.read_text(encoding="utf-8")
    try:
        data = safe_load_once(text)
    except yaml.YAMLError as exc:
        if text_declares_community(text):
            mark = getattr(exc, "problem_mark", None)
            where = (f" at line {mark.line + 1}, column {mark.column + 1}"
                     if mark is not None else "")
            raise error(
                f"could not parse {what} {path}: not valid YAML{where}. "
                + COMMUNITY_TEXT_WITHHELD
            ) from None
        raise error(f"could not parse {what} {path}: {exc}") from exc
    refuse_unknown_provenance(data, path, what=what, error=error)
    if not mapping:
        return data
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise error(
            f"{what} {path} must be a mapping at top level, got "
            f"{type(data).__name__}."
        )
    return data


_PKG_ROOT = Path(__file__).parent


def _resolve_root(pkg_root: Optional[Path]) -> Path:
    return pkg_root if pkg_root is not None else _PKG_ROOT


def enumerate_catalogs(
    pkg_root: Optional[Path] = None,
) -> list[tuple[CatalogSpec, int]]:
    """Return ``(spec, file_count)`` for every registered catalog.

    ``file_count`` is the number of ``*.yaml`` files directly under the
    catalog directory. A registered directory that does not exist on disk
    is reported with ``file_count=0``; the drift is surfaced separately by
    :func:`validate_registry`.
    """
    root = _resolve_root(pkg_root)
    rows: list[tuple[CatalogSpec, int]] = []
    for spec in YAML_CATALOGS:
        directory = root / spec.directory
        count = (
            sum(1 for _ in directory.glob("*.yaml"))
            if directory.is_dir()
            else 0
        )
        rows.append((spec, count))
    return rows


def _validate_user_channels(
    catalogs: "tuple[CatalogSpec, ...]",
) -> list[str]:
    """Return findings where a family's extensibility answer is incoherent.

    ADR-0047 ruling 7: the gate "refuses a family that declares a channel it
    does not have". Being REQUIRED makes the fields answer the question; these
    checks make the answer mean something. Each is a shape that would otherwise
    ship a channel users cannot reach, or a claim of internality contradicted
    by the spec beside it.
    """
    findings: list[str] = []
    for spec in catalogs:
        d = spec.directory
        if spec.user_channel is not None and spec.no_channel_reason:
            findings.append(
                f"catalog '{d}' declares both a user channel and a "
                f"no-channel reason; exactly one is an answer"
            )
        if spec.user_channel is None and not spec.no_channel_reason:
            findings.append(
                f"catalog '{d}' declares no user channel and gives no reason "
                f"for not having one (ADR-0047 ruling 7)"
            )
        if spec.user_channel is not None and spec.user_channel != f"{d}.d":
            findings.append(
                f"catalog '{d}' user_channel is '{spec.user_channel}' but "
                f"must be '{d}.d' — the channel name is derived from the "
                f"directory so the two cannot drift"
            )
        if spec.user_channel is not None and spec.channel_stage is None:
            findings.append(
                f"catalog '{d}' has a user channel but declares no "
                f"channel_stage; say whether the analysis or a command reads it"
            )
        elif (spec.channel_stage is not None
              and spec.channel_stage not in _CHANNEL_STAGES):
            findings.append(
                f"catalog '{d}' declares channel_stage '{spec.channel_stage}'; "
                f"it must be one of {', '.join(_CHANNEL_STAGES)}"
            )
        if spec.user_channel is None:
            for field, value in (
                ("channel_scope", spec.channel_scope),
                ("channel_gated", spec.channel_gated),
                ("channel_stage", spec.channel_stage),
            ):
                if value is not None:
                    findings.append(
                        f"catalog '{d}' sets {field}='{value}' but has no "
                        f"user channel for it to apply to"
                    )
    return findings


def validate_registry(
    pkg_root: Optional[Path] = None,
    catalogs: "Optional[tuple[CatalogSpec, ...]]" = None,
) -> list[str]:
    """Return drift findings between ``YAML_CATALOGS`` and the filesystem.

    Four failure modes are reported:

    1. A registered catalog whose directory does not exist on disk.
    2. A directory under the package root that contains one or more
       ``*.yaml`` files but is not in ``YAML_CATALOGS``.
    3. A family whose extensibility answer is missing or self-contradictory
       (ADR-0047 ruling 7) — see :func:`_validate_user_channels`.
    4. A user channel whose name does not derive from its directory.

    ``catalogs`` overrides the registry under test, so the ruling-7 checks can
    be exercised on synthetic specs without a fixture directory tree.

    Returning an empty list means the registry and filesystem agree.
    """
    root = _resolve_root(pkg_root)
    specs = catalogs if catalogs is not None else YAML_CATALOGS
    findings: list[str] = _validate_user_channels(specs)
    registered = {spec.directory for spec in specs}

    for spec in specs:
        if not (root / spec.directory).is_dir():
            findings.append(
                f"YAML_CATALOGS entry '{spec.directory}' points at a "
                f"non-existent directory"
            )

    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        if child.name in registered:
            continue
        yaml_files = list(child.glob("*.yaml"))
        if yaml_files:
            findings.append(
                f"YAML directory '{child.name}' contains "
                f"{len(yaml_files)} YAML file(s) but is not registered "
                f"in YAML_CATALOGS"
            )

    return findings
