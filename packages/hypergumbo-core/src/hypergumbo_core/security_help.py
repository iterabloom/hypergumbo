# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the security commands say about themselves, derived from the code.

``io-boundaries`` and ``verify-claims`` can only be used by someone who knows
the vocabulary a claim is written in (taint labels, sink zones, boundary
types), the shape of a catalogue row, and how far a flow is followed in their
language. Those facts lived in error messages, docstrings and pages under
``docs/`` that a ``pip install`` does not carry. This module is their one
home for the command line: every list here is built from the structure the
analysis itself reads, so the help cannot name a label the validator refuses
or leave out a row key the loader accepts.

What is derived, and from where:

* labels and zones: :data:`taint.AUTO_SOURCE_LABEL_MAP` and
  :data:`taint.AUTO_SINK_ZONE_MAP` (the boundaries each comes from), plus the
  shipped source and sink files for the ones no boundary derives;
* the method per language: the shipped taint catalogue's languages, split by
  :func:`dataflow_scope.compute_dataflow_scope` into those whose value walk is
  wired and those matched by call path only;
* row keys: the loader's own allow-lists (``taint._SOURCE_ENTRY_KEYS`` and its
  siblings). Their one-line meanings are written here, and
  ``test_security_help.py`` fails when a key has none;
* overlays: :func:`taint.shipped_taint_overlays` and the files it names;
* boundary meanings: the io-boundary registry's descriptions.

Two documents are shipped as files, because they are prose:
``security_docs/generic-taint-claims.yaml`` (starter claims) and
``security_docs/VERIFY-CLAIMS-SCOPE.md``. Each is the same bytes as its copy
under ``docs/``; ``tests/test_security_docs_shipped.py`` holds them equal.

WHY NOT IN THE PARSER. Everything here needs the taint catalogue or its
modules, which no other command imports at start-up, so
``cli.build_parser`` must not call it: the ``verify-claims`` help is filled
in when help is printed (:func:`install_lazy_epilog`), and ``--show`` runs
only when asked.
"""

from __future__ import annotations

import textwrap
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final, NamedTuple

_DOCS_DIR: Final[Path] = Path(__file__).parent / "security_docs"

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
        label: "calls classified " + ", ".join(boundaries)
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
        zone: "calls classified " + ", ".join(boundaries)
        for zone, boundaries in by_zone.items()
    }
    for zone in shipped_non_boundary_sink_zones():
        origin[zone] = "shipped sink rows (no I/O boundary derives it)"
    return dict(sorted(origin.items()))


# ---------------------------------------------------------------------------
# The method per language
# ---------------------------------------------------------------------------


class TaintMethods(NamedTuple):
    """The languages taint analysis runs for, by how far it follows a flow.

    ``value`` languages have the reaching-definition walk wired; ``call_path``
    ones have sources and sinks and no walk, so a flow there is a source and a
    sink joined by a chain of calls. A language in neither has no taint
    catalogue and its claims are not checked.
    """

    value: tuple[str, ...]
    call_path: tuple[str, ...]

    def of(self, language: str) -> str:
        """``value``, ``call_path`` or ``none`` for one language."""
        if language in self.value:
            return "value"
        return "call_path" if language in self.call_path else "none"


def taint_methods() -> TaintMethods:
    """Split the shipped taint catalogue's languages by method.

    A language counts only with BOTH sources and sinks: one half of a
    catalogue cannot produce a flow (the rule ``verify-claims`` applies before
    it propagates, INV-potuf).
    """
    from .dataflow_scope import compute_dataflow_scope
    from .taint import load_builtin_taint_catalog

    catalog = load_builtin_taint_catalog()
    languages = sorted(
        language for language in set(catalog._sources) | set(catalog._sinks)
        if catalog.sources_for_language(language)
        and catalog.sinks_for_language(language)
    )
    rows = compute_dataflow_scope(catalog, languages)
    return TaintMethods(
        value=tuple(row.language for row in rows if row.dataflow_capable),
        call_path=tuple(row.language for row in rows if not row.dataflow_capable),
    )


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


def taint_methods_help(methods: "TaintMethods | None" = None) -> str:
    """The per-language paragraph of the ``verify-claims`` help."""
    methods = methods or taint_methods()
    return "\n".join([
        "How far a flow is followed depends on the language.",
        "  Follows the value inside each function, then across calls:",
        _wrapped(methods.value, "    "),
        "  Call path only -- a source and a sink joined by a chain of calls, so",
        "  `violated` means some chain reaches both, not that the value flows:",
        _wrapped(methods.call_path, "    "),
        "  Not checked: a language in neither list has no taint catalogue. The",
        "  run names it on stderr, and a claim that touches it ends",
        "  `inconclusive`.",
        "  A language without the value walk cannot be given one from a file of",
        "  your own. cpp has one shipped opt-in overlay that follows values for",
        "  its own labels (`--show overlays`).",
    ])


def language_security_facts(language: str) -> dict[str, Any]:
    """What security analysis runs for one language, for ``config LANG``.

    The I/O catalogue's status (``unsupported`` when the language has none),
    the community overlays that load beside it by default, the taint method,
    and every shipped taint row grouped by the label or zone it derives. A
    user's own rows are not here: this is what the installation brings.
    """
    from .io_boundary import default_overlays, load_catalog
    from .taint import load_builtin_taint_catalog

    catalog = load_builtin_taint_catalog()
    method = taint_methods().of(language)
    sources: dict[str, list[str]] = {}
    for source in catalog.sources_for_language(language):
        sources.setdefault(source.taint_label, []).append(source.qualified_name)
    sinks: dict[str, list[str]] = {}
    for sink in catalog.sinks_for_language(language):
        sinks.setdefault(sink.zone, []).append(sink.qualified_name)
    return {
        "io_catalogue": load_catalog(language, include_defaults=False).status,
        "io_overlays": sorted(
            overlay.path.name for overlay in default_overlays(language)),
        "taint_method": method,
        "taint_method_meaning": METHOD_MEANING[method],
        "taint_sources": {k: sorted(v) for k, v in sorted(sources.items())},
        "taint_sinks": {k: sorted(v) for k, v in sorted(sinks.items())},
        "taint_sanitizers": sorted({
            sanitizer.qualified_name
            for sanitizer in catalog.sanitizers_for_language(language)
        }),
    }


#: How many row names ``config LANG`` prints per label or zone in text.
_TEXT_ROW_NAMES: Final[int] = 6


def language_security_text(facts: Mapping[str, Any]) -> list[str]:
    """The ``security_analysis`` section of ``config LANG`` as text."""

    def named(names: Sequence[str]) -> str:
        shown = ", ".join(names[:_TEXT_ROW_NAMES])
        rest = len(names) - _TEXT_ROW_NAMES
        return shown + (f" (+{rest} more)" if rest > 0 else "")

    overlays = facts["io_overlays"]
    lines = [
        "  I/O catalogue: " + facts["io_catalogue"] + (
            f" (+ community overlays loaded by default: {', '.join(overlays)})"
            if overlays else ""),
        *textwrap.wrap(
            f"taint method: {facts['taint_method']} -- "
            f"{facts['taint_method_meaning']}",
            width=_WIDTH, initial_indent="  ", subsequent_indent="    "),
    ]
    for title, key in (("sources", "taint_sources"), ("sinks", "taint_sinks")):
        groups = facts[key]
        lines.append(
            f"  taint {title}: {sum(len(v) for v in groups.values())} row(s)")
        lines += [
            f"    {name} ({len(rows)}): {named(rows)}"
            for name, rows in groups.items()
        ]
    sanitizers = facts["taint_sanitizers"]
    lines.append(
        f"  taint sanitizers: {len(sanitizers)} row(s)"
        + (f": {named(sanitizers)}" if sanitizers else ""))
    lines.append(
        "  --format json lists every row; `verify-claims --help` says how to "
        "add your own.")
    return lines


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
            "is reached; takes effect only where a call or a recognised "
            "framework dispatch reaches the function"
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
        "Only encryption sanitizers ship. A validation function of your own",
        "(shlex.quote, an allow-list check) clears a flow only when you list",
        "it in a sanitizer file, and the verdict then says it rests on your",
        "row (exit 3).",
    ]
    return "\n".join(lines)


def taint_vocabulary_help() -> str:
    """The taint block of ``verify-claims --help``: values, method, rows."""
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
        taint_methods_help(),
        "",
        row_format_help(),
        "",
        "Reviewing findings: the text view prints each flow's route (the",
        "functions between source and sink, and where the sink is called);",
        "`--format json` has every evidence row and field; `--brief` drops the",
        "notes that repeat on every run.",
        "",
        "Read offline with --show TOPIC:",
        _wrapped(list(SHOW_TOPICS), "  "),
        "  hypergumbo verify-claims --show example-claims > claims.yaml",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# --show topics
# ---------------------------------------------------------------------------


def _shipped_document(name: str) -> str:
    return (_DOCS_DIR / name).read_text(encoding="utf-8")


def show_example_claims() -> str:
    """The starter claims file, ready to redirect into ``claims.yaml``."""
    return _shipped_document("generic-taint-claims.yaml")


def show_scope() -> str:
    """What a verdict does and does not establish (VERIFY-CLAIMS-SCOPE.md)."""
    return _shipped_document("VERIFY-CLAIMS-SCOPE.md")


def overlay_descriptions() -> list[dict[str, Any]]:
    """Every shipped opt-in taint overlay: its labels, zones and languages."""
    from .cxx_value_flow import load_value_flow_rows
    from .taint import shipped_taint_overlays
    from .yaml_catalogs import read_catalogue_yaml

    described: list[dict[str, Any]] = []
    for name, (sources, sinks) in sorted(shipped_taint_overlays().items()):
        source_docs = [read_catalogue_yaml(path) for path in sources]
        sink_docs = [read_catalogue_yaml(path) for path in sinks]
        value_rows = load_value_flow_rows([name])
        zones = {str(doc.get("zone", "")) for doc in sink_docs}
        for rows in value_rows:
            zones |= rows.zones()
        described.append({
            "name": name,
            "labels": sorted(
                {str(doc.get("taint_label", "")) for doc in source_docs} - {""}),
            "zones": sorted(zones - {""}),
            "languages": sorted({
                str(language)
                for doc, key in (
                    *((doc, "sources") for doc in source_docs),
                    *((doc, "sinks") for doc in sink_docs),
                )
                for language in (doc.get(key) or {})
            }),
            "follows_values": bool(value_rows),
            "descriptions": [
                str(doc["description"])
                for doc in (*source_docs, *sink_docs) if doc.get("description")
            ],
        })
    return described


def show_overlays() -> str:
    """The shipped taint overlays, and that a user cannot add one."""
    lines = [
        "Shipped taint overlays. An overlay describes one code base's "
        "conventions and is",
        "loaded only when a run names it: verify-claims --taint-overlay NAME.",
        "",
    ]
    for overlay in overlay_descriptions():
        lines.append(f"{overlay['name']}  ({', '.join(overlay['languages'])})")
        for description in overlay["descriptions"]:
            lines.append(textwrap.fill(
                description, width=_WIDTH, initial_indent="  ",
                subsequent_indent="  "))
        lines.append(f"  source_taint labels:        {', '.join(overlay['labels'])}")
        lines.append(_wrapped(
            overlay["zones"], "                              ").replace(
                "                              ",
                "  prohibited_sink_zone zones: ", 1))
        lines.append(
            "  follows the value from the read to its use: "
            + ("yes" if overlay["follows_values"] else "no (call path only)"))
        lines.append("")
    lines += [
        "A claim names an overlay's label and zone like any other. Without",
        "the flag they are unknown values, and the claim is refused (exit 2)",
        "with the overlay that declares them.",
        "",
        "You cannot add an overlay: each is a shipped set of files, and one",
        "half of it says which calls CHECK a value, which a file of yours",
        "could use to clear a real flow. Your own sources and sinks go in",
        "--taint-sources / --taint-sinks (`verify-claims --help` has the row",
        "format); they are matched by call path in a language with no value",
        "walk.",
    ]
    return "\n".join(lines)


def show_boundaries() -> str:
    """Every I/O boundary type and what it means, from the registry."""
    from .io_boundary_types import IO_BOUNDARY_TYPES

    lines = [
        "I/O boundary types: the values of a claim's `boundary:`, of",
        "`io-boundaries --boundary` and of `slice --io-boundary`.",
        "",
    ]
    for spec in sorted(IO_BOUNDARY_TYPES, key=lambda spec: spec.name):
        lines.append(spec.name + ("" if spec.counts_in_headline else
                                  "  (listed apart from the total)"))
        lines.append(textwrap.fill(
            spec.description, width=_WIDTH, initial_indent="  ",
            subsequent_indent="  "))
    return "\n".join(lines)


def show_vocabulary() -> str:
    """Labels, zones, methods and row format: the help's taint block alone."""
    return taint_vocabulary_help()


#: ``verify-claims --show TOPIC``: the topic, and what prints it.
SHOW_TOPICS: Final[Mapping[str, Callable[[], str]]] = {
    "example-claims": show_example_claims,
    "overlays": show_overlays,
    "boundaries": show_boundaries,
    "vocabulary": show_vocabulary,
    "scope": show_scope,
}

#: One line per topic, for the flag's help and for a bare ``--show``.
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
