# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the security commands say about themselves in ``--help``.

``io-boundaries`` and ``verify-claims`` can only be used by someone who knows
the vocabulary a claim is written in (taint labels, sink zones), the shape of
a catalogue row, and how far a flow is followed in their language. Those
facts lived in error messages, docstrings and pages under ``docs/`` that a
``pip install`` does not carry. This module builds the taint block of
``verify-claims --help`` from the structures the analysis reads, so the help
cannot name a label the validator refuses or omit a row key the loader
accepts:

* labels and zones: :data:`taint.AUTO_SOURCE_LABEL_MAP` and
  :data:`taint.AUTO_SINK_ZONE_MAP` (the boundaries each comes from), plus the
  shipped source and sink files for the ones no boundary derives;
* row keys: the loader's own allow-lists (``taint._SOURCE_ENTRY_KEYS`` and its
  siblings). Their one-line meanings are written here, and
  ``test_security_help.py`` fails when a key has none.

THIS MODULE MUST NOT LOAD THE TAINT CATALOGUE, and nothing in it may name a
function that does. ``cli_parser.build_parser`` reaches it for every command, and a
catalogue load can import every analyzer plug-in module (it does when an I/O
overlay names a language with no shipped catalogue); the static I/O gate
(``scripts/check-allowlist-commands``) counts a module-level table of
functions as reached by each function beside it. So everything that needs the
catalogue lives in :mod:`security_show` (``--show`` topics, the derived method
per language, ``config LANGUAGE``), and the one list here that the catalogue
decides, :data:`HELP_TAINT_METHODS`, is typed and held equal by a test.

The block is also not built when the parser is: importing ``taint`` costs
every command about 60 ms, so the epilog carries a marker that
:func:`install_lazy_epilog` fills in when help is printed.

The explanation of exit 3 (:func:`exit3_help`) is a second block of the same
help, typed here and built with the parser: :data:`EXIT3_CAVEATS` has one line
per caveat kind, and ``test_help_exit3_caveats.py`` holds those kinds, together
with :data:`VIOLATED_ONLY_CAVEATS`, equal to the ``CAVEAT_*`` constants of
``verify_claims``. :func:`for_reader` strips the editor notes from a shipped
document before a command prints it.
"""

from __future__ import annotations

import textwrap
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

#: The placeholder in the ``verify-claims`` epilog that
#: :func:`install_lazy_epilog` replaces with :func:`taint_vocabulary_help`.
EPILOG_MARKER: Final[str] = "@@TAINT-VOCABULARY@@"

_WIDTH: Final[int] = 78


def _wrapped(items: Sequence[str], indent: str) -> str:
    return textwrap.fill(
        ", ".join(items), width=_WIDTH, initial_indent=indent,
        subsequent_indent=indent, break_on_hyphens=False)


# ---------------------------------------------------------------------------
# Labels and zones
# ---------------------------------------------------------------------------


#: What each boundary a shipped label or zone derives from means, in a few
#: words, so the label and zone lists read without a trip to ``--show
#: boundaries``. Keyed by boundary name; ``test_security_help.py`` requires
#: an entry for every boundary the source-label and sink-zone maps name, so a
#: boundary added to either map fails until it is glossed here.
BOUNDARY_GLOSS: Final[dict[str, str]] = {
    "browser_storage_write": "write browser storage (localStorage)",
    "command_line_read": "read the program's command line",
    "db_read": "read a database",
    "db_write": "write a database",
    "env_read": "read environment variables or deployment config",
    "env_write": "set environment variables",
    "fs_write": "write a file",
    "host_info_read": "read host details (hostname, user, clock)",
    "ipc_recv": "receive from another process (stdin, a pipe)",
    "ipc_send": "send to another process (a pipe, a local socket)",
    "logging": "write stdout or stderr",
    "navigation_read": "read the page URL or referrer",
    "net_recv": "receive network data",
    "net_send": "send network data",
    "process_send": "message an actor or runtime process",
    "subprocess": "launch a program",
}


def _calls_that(boundaries: Sequence[str]) -> str:
    """``calls that read a database (db_read), ...`` for a label or zone."""
    return "calls that " + ", ".join(
        f"{BOUNDARY_GLOSS.get(b, b)} ({b})" for b in boundaries)


def source_labels() -> dict[str, str]:
    """Each shipped ``source_taint`` label, and where it comes from.

    A label a boundary derives names its boundaries; one that only shipped
    source rows declare (``plaintext``, ``key_material``) says so. The keys
    are what a run with no catalogue of the user's accepts.
    """
    from .taint import _TAINT_SOURCES_DIR, AUTO_SOURCE_LABEL_MAP
    from .yaml_catalogs import read_catalogue_yaml

    by_label: dict[str, list[str]] = {}
    for boundary, label in AUTO_SOURCE_LABEL_MAP.items():
        by_label.setdefault(label, []).append(boundary)
    origin = {
        label: _calls_that(boundaries)
        for label, boundaries in by_label.items()
    }
    for path in sorted(_TAINT_SOURCES_DIR.glob("*.yaml")):
        label = str(read_catalogue_yaml(path).get("taint_label", ""))
        if label and label not in origin:
            origin[label] = "shipped source rows (cryptographic APIs)"
    return dict(sorted(origin.items()))


def sink_zones() -> dict[str, str]:
    """Each shipped ``prohibited_sink_zone`` value, and where it comes from."""
    from .taint import AUTO_SINK_ZONE_MAP, shipped_non_boundary_sink_zones

    by_zone: dict[str, list[str]] = {}
    for boundary, (zone, _trust) in AUTO_SINK_ZONE_MAP.items():
        by_zone.setdefault(zone, []).append(boundary)
    origin = {
        zone: _calls_that(boundaries)
        for zone, boundaries in by_zone.items()
    }
    for zone in shipped_non_boundary_sink_zones():
        origin[zone] = "shipped sink rows (no I/O boundary derives it)"
    return dict(sorted(origin.items()))


# ---------------------------------------------------------------------------
# The method per language
# ---------------------------------------------------------------------------


#: The languages per method AS THE HELP PRINTS THEM. Typed here, where every
#: other list in this module is derived, because the derivation
#: (``security_show.taint_methods``) loads the taint catalogue, and that load
#: imports every analyzer plug-in module: on the help path it would run for
#: ``--help --all`` of any command. ``test_security_help.py`` fails when this
#: differs from the derived split, so the two cannot drift unseen.
HELP_TAINT_METHODS: Final[dict[str, tuple[str, ...]]] = {
    "value": ("c", "go", "java", "javascript", "python", "rust", "typescript"),
    "call_path": (
        "bash", "cpp", "elixir", "erlang", "groovy", "haskell", "kotlin",
        "objc", "scala", "swift",
    ),
}


def taint_methods_text(
    value: Sequence[str], call_path: Sequence[str],
) -> str:
    """The per-language paragraph, for whichever lists the caller holds."""
    return "\n".join([
        "How far a flow is followed depends on the language.",
        "  Follows the value inside each function, then across calls:",
        _wrapped(value, "    "),
        "  Call path only -- a source and a sink joined by a chain of calls, so",
        "  `violated` means some chain reaches both, not that the value flows:",
        _wrapped(call_path, "    "),
        "  Not checked: a language in neither list has no taint catalogue. The",
        "  run names it on stderr, and a claim that touches it ends",
        "  `inconclusive`.",
        "  A language without the value walk cannot be given one from a file of",
        "  your own. cpp has one shipped opt-in overlay that follows values for",
        "  its own labels (`--show overlays`). `hypergumbo config LANGUAGE`",
        "  says which applies to one language, with the rows loaded for it.",
    ])


def typed_taint_method(language: str) -> str:
    """``value``, ``call_path`` or ``none`` for one language, from the typed lists.

    For ``config LANGUAGE``, which must not derive it either: the derivation
    imports the def/use modules, a site that command is not listed for.
    """
    for method, languages in HELP_TAINT_METHODS.items():
        if language in languages:
            return method
    return "none"


def help_taint_methods() -> str:
    """The paragraph as ``verify-claims --help`` prints it."""
    return taint_methods_text(
        HELP_TAINT_METHODS["value"], HELP_TAINT_METHODS["call_path"])


#: One sentence per method, used by the help, ``--show`` and ``config``.
METHOD_MEANING: Final[dict[str, str]] = {
    "value": (
        "the value is followed inside each function (reaching definitions), "
        "then across calls"
    ),
    "call_path": (
        "a source and a sink are joined by a chain of calls only: `violated` "
        "means some chain reaches both, not that the value flows"
    ),
    "none": (
        "no taint catalogue: a taint claim touching this language is not "
        "checked"
    ),
}


# ---------------------------------------------------------------------------
# Catalogue rows
# ---------------------------------------------------------------------------

#: What each key of a row means, per file kind. The key sets are the
#: loader's; a key with no line here fails ``test_security_help.py``.
ROW_KEY_MEANING: Final[dict[str, dict[str, str]]] = {
    "source": {
        "module": (
            "the module the analyzer records for the call (the import path "
            "in python; see the note below). Leave out to match by name"
        ),
        "functions": "function names in that module",
        "methods": "methods as Class.method",
        "return_tainted": (
            "true (default): the call's return value carries the label"
        ),
        "argument_tainted": (
            "argument positions the call fills with labelled data, e.g. [1]"
        ),
        "start_at": (
            "caller (default): taint starts where the function is called. "
            "callee: the function is an entry point and everything it calls "
            "is reached, whether or not the repository calls it"
        ),
        "notes": "free text, not read",
    },
    "sink": {
        "module": "as for a source",
        "functions": "function names in that module",
        "methods": "methods as Class.method",
        "notes": "free text, not read",
    },
    "sanitizer": {
        "input_taint": "the label the function removes",
        "output_taint": "the label its result carries instead",
        "functions": (
            "per language, fully qualified names (module.Class.method); "
            "matched on a typed receiver, never on a bare name"
        ),
        "notes": "free text, not read",
    },
}

_ROW_EXAMPLES: Final[str] = """\
A source file (--taint-sources FILE, or taint_sources.d/):
  taint_label: customer_data          # the label your claims name
  sources:
    python:                           # one block per language
      - module: crm.client
        functions: [fetch_record]
      - module: app.handlers
        functions: [on_webhook]
        start_at: callee              # an entry point, not a call

A sink file (--taint-sinks FILE, or taint_sinks.d/):
  zone: audit_log                     # the zone your claims name
  trust_level: untrusted              # trusted: its flows are set aside
  sinks:
    python:
      - module: audit
        functions: [record]

A sanitizer file (--taint-sanitizers FILE, or taint_sanitizers.d/):
  transforms:
    - input_taint: customer_data
      output_taint: redacted
      functions:
        python: [privacy.Redactor.redact]"""


def row_format_help() -> str:
    """The row format block: three example files, then every key."""
    lines = [_ROW_EXAMPLES, "", "Row keys:"]
    for kind, meanings in ROW_KEY_MEANING.items():
        lines.append(f"  {kind}")
        for key, meaning in meanings.items():
            lines.append(textwrap.fill(
                f"{key}: {meaning}", width=_WIDTH, initial_indent="    ",
                subsequent_indent="      "))
    lines += [
        "",
        "`module:` is compared with what the ANALYZER recorded for the call,",
        "which no command prints (`explain` shows `<external>`). When a row of",
        "yours matches no call, the run lists it and names the module that",
        "calls of the same function name were recorded under: copy that.",
        "Where the name cannot be verified (no call and no declaration of it,",
        "or calls under another module), a clean verdict over the row's label",
        "or zone is `confirmed_with_caveats` (exit 3). A row from your own",
        "taint_*.d/ is listed only (`unmatched_user_rows` in JSON).",
        "Only encryption sanitizers ship. A validation function of your own",
        "(shlex.quote, an allow-list check) clears a flow only when you list",
        "it in a sanitizer file, and the verdict then says it rests on your",
        "row (exit 3).",
    ]
    return "\n".join(lines)


def taint_vocabulary_help(methods_paragraph: "str | None" = None) -> str:
    """The taint block of ``verify-claims --help``: values, method, rows.

    ``methods_paragraph`` replaces the per-language paragraph: ``--show
    vocabulary`` passes the one derived from the catalogue.
    """
    labels, zones = source_labels(), sink_zones()
    width = max(len(name) for name in (*labels, *zones))

    def table(rows: Mapping[str, str]) -> list[str]:
        return [
            textwrap.fill(
                origin, width=_WIDTH,
                initial_indent=f"  {name.ljust(width)}  ",
                subsequent_indent=" " * (width + 6), break_on_hyphens=False)
            for name, origin in rows.items()
        ]

    lines = ["Taint-flow values -- `source_taint:` is one of these labels:"]
    lines += table(labels)
    lines.append("`prohibited_sink_zone:` is one of these zones:")
    lines += table(zones)
    lines += [
        "A catalogue file you load can declare more of either, and so can a",
        "shipped overlay. Both lists are generated from the maps the analysis",
        "reads; a value outside them is refused with exit 2.",
        "",
        methods_paragraph or help_taint_methods(),
        "",
        row_format_help(),
        "",
        "Reviewing findings: the text view prints each flow's route (the",
        "functions between source and sink, and where the sink is called);",
        "`--format json` has every evidence row and field; `--brief` drops the",
        "notes that repeat on every run.",
        "",
        "Read offline with --show TOPIC:",
        _wrapped(list(SHOW_TOPIC_SUMMARY), "  "),
        "  hypergumbo verify-claims --show example-claims > claims.yaml",
    ]
    return "\n".join(lines)


#: One line per topic, for the flag's help and for a bare ``--show``.
#: Every caveat kind that can turn a clean verdict into
#: ``confirmed_with_caveats`` (exit 3), grouped as the help prints them:
#: ``(family heading, ((kind, what it tells the reader), ...))``. The kinds are
#: the ``CAVEAT_*`` constants of ``verify_claims``; that module is not imported
#: here because the help must not load the analysis
#: (``tests/test_check_allowlist_commands.py``), so the two are held equal by
#: ``test_every_caveat_kind_is_explained_in_the_help``. A new kind fails that
#: test until it is added here or to :data:`VIOLATED_ONLY_CAVEATS`.
EXIT3_CAVEATS: Final[tuple[tuple[str, tuple[tuple[str, str], ...]], ...]] = (
    ("The claim rested on catalogue data that did not ship with hypergumbo (a "
     "`--taint-*` flag, the claims file's `extra_catalogs:`, or your own "
     "taint_*.d/ directories):", (
        ("user_supplied_sanitizer",
         "a sanitizer from there was credited with removing a flow the tool "
         "would otherwise have reported"),
        ("displaced_shipped_entry",
         "a row from there replaced a shipped catalogue row that could have "
         "produced evidence for this claim"),
        ("unmatched_user_row",
         "a source or sink row a flag or the claims file named, for this "
         "claim's label or zone, matched no call and its name could not be "
         "verified: calls of that name exist under another module, or nothing "
         "in the repository calls or declares it (a misspelling looks the "
         "same)"),
    )),
    ("The analysis looked and could not decide what it saw:", (
        ("unknown_receiver_scope",
         "some method calls are on receivers whose type could not be "
         "determined, so a clean verdict covers only the receivers that were "
         "typed; it gives the count and the method names. The commonest "
         "cause: one untyped receiver anywhere (an unannotated parameter) "
         "raises it on every clean verdict of the run"),
        ("untyped_receiver",
         "a method the catalogue declares for the claimed boundary is called "
         "on a receiver whose type could not be determined "
         "(`sock.sendall(payload)` where `sock` is an unannotated parameter), "
         "so those calls were decided neither way"),
        ("accessor_name_receiver",
         "a receiver's type was inferred from a declared accessor name "
         "rather than from a typed object, so those calls rest on the name"),
        ("community_typed_receiver",
         "some method calls are on receivers whose type a community "
         "catalogue file gives (a library_signatures file nobody vouches "
         "for), so those calls rest on that file; it gives the count, the "
         "method names and the files. Delete a file's `provenance: "
         "community` line to vouch for it"),
        ("opaque_boundary",
         "control leaves this process at named call sites (a launched "
         "program, `eval`, `document.write`), and hypergumbo cannot see what "
         "runs there"),
        ("sink_before_source_only",
         "every flow found has its sink called on an earlier line than its "
         "source in the same function, so the value walk could not run; the "
         "flows are listed and do not by themselves make the claim violated"),
    )),
    ("The analyzer for a language in the repository is declared blind to "
     "something, or a better one is installed:", (
        ("analyzer_method_call_blind",
         "the language's analyzer cannot see calls to methods of external "
         "objects at all"),
        ("analyzer_suppressed_methods",
         "the language's analyzer deliberately does not resolve some method "
         "names, and the catalogue declares some of those names as sinks"),
        ("analyzer_construct_blind",
         "the catalogue declares sources reached by something that is not a "
         "call (`ws.onmessage = handler`), which the analyzer does not "
         "record"),
        ("unreached_sink_shapes",
         "the claim's sink zone has forms no call reaches (`new Function(s)`, "
         "an `innerHTML` assignment), so the verdict covers only the sinks "
         "that are calls"),
        ("higher_fidelity_available",
         "a more precise analyzer for a language here is installed and was "
         "not used; the caveat names it, and enabling it lets receivers be "
         "typed"),
    )),
)

#: Caveat kinds that qualify a REPORTED finding on a ``violated`` verdict,
#: never a clean one, so they never raise exit 3 (the scope page lists them).
VIOLATED_ONLY_CAVEATS: Final[tuple[str, ...]] = (
    "choice_shaped_source",
    "withheld_community_sanitizer",
    "withheld_community_summary",
    "withheld_community_trust",
)


def for_reader(document: str) -> str:
    """A shipped document as a reader of the terminal gets it.

    The files under ``docs/`` carry notes for whoever edits them -- the
    licence line, "GENERATED by ..., edit X", a pointer to the design record
    -- as HTML comments, which a rendered page hides and a terminal does not.
    Every document a command prints goes through here, so those notes stay
    in the file and out of the output.
    """
    import re

    text = re.sub(r"<!--.*?-->[ \t]*\n?", "", document, flags=re.DOTALL)
    return re.sub(r"\n{3,}", "\n\n", text).lstrip("\n")


def exit3_help() -> str:
    """The help's explanation of exit 3, one line per caveat kind.

    No count is printed: a number in the prose is what went stale when the
    kinds grew past it.
    """
    lines = [
        "Exit 3 means every claim held, but at least one held on something "
        "you have to",
        "see for yourself. The verdict names it under `caveats`, one entry "
        "per kind:",
    ]
    for heading, kinds in EXIT3_CAVEATS:
        lines += ["", *textwrap.wrap(heading, width=78)]
        for kind, meaning in kinds:
            lines += textwrap.wrap(
                f"{kind}: {meaning};", width=78,
                initial_indent="  - ", subsequent_indent="    ")
        lines[-1] = lines[-1][:-1] + "."
    return "\n".join(lines)


SHOW_TOPIC_SUMMARY: Final[dict[str, str]] = {
    "example-claims": "starter claims for any repository (redirect to a file)",
    "overlays": "the shipped opt-in taint overlays, their labels and zones",
    "boundaries": "what each I/O boundary type means",
    "vocabulary": "labels, zones, the method per language and the row format",
    "scope": "what a verdict does and does not establish",
}


# ---------------------------------------------------------------------------
# Lazy epilog
# ---------------------------------------------------------------------------


def install_lazy_epilog(parser: Any, build: Callable[[], str]) -> None:
    """Fill :data:`EPILOG_MARKER` in ``parser``'s epilog when help is printed.

    ``parser.format_help`` is wrapped on the instance: argparse reads
    ``self.epilog`` there and nowhere else, so the block is built on the one
    path that shows it and the parser costs nothing more to construct.
    """
    plain = parser.format_help

    def format_help() -> str:
        marked = parser.epilog
        parser.epilog = marked.replace(EPILOG_MARKER, build())
        try:
            return str(plain())
        finally:
            parser.epilog = marked

    parser.format_help = format_help
