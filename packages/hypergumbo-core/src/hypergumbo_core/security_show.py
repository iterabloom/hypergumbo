# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the security commands print on request: ``--show`` and ``config``.

The catalogue-reading half of :mod:`security_help`, kept apart because that
module is reached by the parser of every command and this one loads the taint
catalogue (see its docstring). Here:

* the method per language, derived: the shipped taint catalogue's languages,
  split by :func:`dataflow_scope.compute_dataflow_scope` into those whose
  value walk is wired and those matched by call path only;
* ``verify-claims --show TOPIC`` (:data:`SHOW_TOPICS`): starter claims, the
  shipped overlays (:func:`taint.shipped_taint_overlays` and the files it
  names), boundary meanings from the io-boundary registry, the vocabulary,
  and the scope page;
* ``config LANGUAGE``'s ``security_analysis`` section.

Two documents are shipped as files, because they are prose:
``security_docs/generic-taint-claims.yaml.txt`` (starter claims; the suffix
keeps it out of the catalogue registry's scan of package YAML) and
``security_docs/VERIFY-CLAIMS-SCOPE.md``. Each is the same bytes as its copy
under ``docs/``; ``tests/test_security_docs_shipped.py`` holds them equal.
"""

from __future__ import annotations

import textwrap
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final, NamedTuple

from .security_help import (
    _WIDTH,
    METHOD_MEANING,
    _wrapped,
    taint_methods_text,
    typed_taint_method,
    taint_vocabulary_help,
)

_DOCS_DIR: Final[Path] = Path(__file__).parent / "security_docs"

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


def taint_methods_help() -> str:
    """The per-language paragraph, from the derived split."""
    methods = taint_methods()
    return taint_methods_text(methods.value, methods.call_path)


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
    method = typed_taint_method(language)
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
# --show topics
# ---------------------------------------------------------------------------


def _shipped_document(name: str) -> str:
    from .security_help import for_reader

    return for_reader((_DOCS_DIR / name).read_text(encoding="utf-8"))


def show_example_claims() -> str:
    """The starter claims file, ready to redirect into ``claims.yaml``."""
    return _shipped_document("generic-taint-claims.yaml.txt")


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
    """Labels, zones, the derived method per language and the row format.

    The taint block of ``verify-claims --help``; the per-language lists in
    it are the derived ones, which the help holds as typed copies.
    """
    return taint_vocabulary_help(taint_methods_help())


#: ``verify-claims --show TOPIC``: the topic, and what prints it.
SHOW_TOPICS: Final[Mapping[str, Callable[[], str]]] = {
    "example-claims": show_example_claims,
    "overlays": show_overlays,
    "boundaries": show_boundaries,
    "vocabulary": show_vocabulary,
    "scope": show_scope,
}

