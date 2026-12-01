# SPDX-License-Identifier: AGPL-3.0-or-later
"""Static check of the resolution mark's two promises (audit-findings 0030, WI-hirol).

``Edge.resolved_by`` (:mod:`hypergumbo_core.resolved_by`) says what
scoped the choice of a call-family edge's in-repository target. Two things
about it cannot be checked on a corpus, because a corpus exercises only the
producer sites its repositories happen to reach, so this module reads the
producers instead.

**1. Every site passes it.** Each ``Edge.create(...)`` / ``Edge(...)`` call
under ``packages/*/src`` whose ``edge_type`` is a call-family literal
(``calls``, ``instantiates``), or a conditional between literals one of which
is, must pass ``resolved_by=``. Exempt: a site that passes the literal
``is_resolved=False`` (it builds an edge that leaves the repository, and
``Edge.create`` refuses the mark there), UNLESS its destination is written
``<symbol>.id``. The producer's ``is_resolved`` is advisory: finalize resolves
any edge whose destination is a node of the repository (ADR-0037), so a site
that says False for a symbol's id publishes a resolved edge with no mark
(the Lua FFI linker's second phase and two gRPC sites did: 565 edges on one
repository). A destination held in a variable is not judged; the census over
real repositories is what catches one. A site that builds an edge to a
placeholder without that literal (the Erlang logger expansion, a minted
stdlib symbol) passes ``resolved_by=None`` with a comment saying so: the
keyword is what this check reads, so the absence is a statement rather than
an omission. A site whose ``edge_type`` is any
other expression is not judged: fifteen such sites exist, most of them
passing a parameter that is never a call-family type, and the run-time side
of the promise (a resolved call edge with no mark) is what the census over
real repositories counts. A site missing the mark is an
:class:`UnmarkedSite`; there is no baseline for these, the count is zero.
Passing the mark is keeping it since the mark became a field of ``Edge``
(ADR-0064): while it was a ``meta`` key, a meta dict assigned to the edge
after its creation dropped it (two linkers did exactly that when they were
stamped), and ``check-meta-write-discipline`` rule 3 guarded that half.

**2. The older spellings only shrink.** The same fact used to be written as a
receiver-flavoured ``evidence_type``, as ``resolution_quality`` and as the
outcome half of ``receiver``. The evidence types are folded: all fifteen of
audit 0030 left the registry, and a value that is not registered cannot be
written, so they need no pin. The other two are still written and fold into
the mark language by language (WI-gilip). ``disambiguation_fallback`` is not on the
list: it is written on every edge type, the mark only on the call family. So
that the mark does not become one more spelling that outlives nothing, the
number of places each old value is written, per source file, is pinned in
``.ci/resolved-by-old-spellings.json`` and may only go down: a count above its
pin fails (a new producer of an old spelling), and so does a count below it
(lower the pin, so the file stays tight). Counting reads the syntax tree, so
prose that mentions a value is not a producer: a literal passed as a keyword
argument, a literal value under the key in a dict display, and a literal
assigned to a subscript of the key are counted, each branch of a conditional
between literals included. A value built at run time is not seen.

**3. Binds by run-wide name only shrink.** ADR-0064 rules that an
unresolved call beats a guess, and a bind made on the name alone, with no
file, import or type evidence, is where a guess is made. Each source file's
places that make one are pinned in ``.ci/by-name-bind-sites.json``, under the
same shrink-only rule as the old spellings, so the analyzers that still bind
by name lose them one by one and no new analyzer or refactor adds one unseen.
Two shapes are counted. ``name_mark``: ``resolved_by.NAME`` written where it
is a value (passed, assigned, returned); a key of a dict display or an operand
of a comparison only reads the mark and is not counted. ``plain_lookup``: a
``.lookup(name)`` with one positional argument and none of the evidence
keywords (``caller_path``, ``path_hint``, ``path_hints``), in a file that
imports ``NameResolver`` or ``ListNameResolver``; such a lookup returns the
one holder of the name, or a holder the registry chose, and its result is
marked by match type, so the file may write no ``NAME`` at all. A bind that
reaches the shared lookup through a helper of another name, or an analyzer's
own dict read by name (``table.get(name)``), is not seen; the name-resolution
fixtures (``packages/*/tests/_name_matrix_fixture_*.py``) are what catch
those, by running each analyzer.

``scripts/check-resolved-by-sites`` is the thin CLI;
``tests/test_resolved_by_sites.py::test_live_tree_is_clean`` and
``::test_live_tree_binds_by_name_only_where_pinned`` are the gates.
"""

from __future__ import annotations

import ast
import json
from dataclasses import dataclass
from pathlib import Path

from hypergumbo_core.axis_meta_keys import call_family_edge_types

BASELINE_PATH = Path(".ci/resolved-by-old-spellings.json")
NAME_SITES_BASELINE_PATH = Path(".ci/by-name-bind-sites.json")

#: The old spellings audit 0030 folds into the mark, by where they are written.
OLD_RESOLUTION_QUALITY = frozenset({
    "typed", "typed_receiver", "type_inferred", "chained_return_type",
    "recovery", "ambiguous",
})
OLD_RECEIVER = frozenset({
    "typed_var", "typed_field", "self", "qualified",
})

#: key -> the values counted under it.
_OLD_SPELLINGS: dict[str, frozenset[str]] = {
    "resolution_quality": OLD_RESOLUTION_QUALITY,
    "receiver": OLD_RECEIVER,
}


@dataclass(frozen=True)
class UnmarkedSite:
    """A call-family edge creation that does not pass ``resolved_by``."""

    path: str
    line: int
    edge_type: str

    def render(self) -> str:
        return f"{self.path}:{self.line}: {self.edge_type} edge created without resolved_by="


def _literal_edge_types(node: ast.expr | None) -> frozenset[str]:
    """The literal values ``node`` can take; empty for any other expression."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return frozenset({node.value})
    if isinstance(node, ast.IfExp):
        body, orelse = _literal_edge_types(node.body), _literal_edge_types(node.orelse)
        return body | orelse if body and orelse else frozenset()
    return frozenset()


def _is_edge_construction(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id == "Edge"
    return (
        isinstance(func, ast.Attribute) and func.attr == "create"
        and isinstance(func.value, ast.Name) and func.value.id == "Edge"
    )


def _is_a_symbols_id(dst: ast.expr | None) -> bool:
    """Whether ``dst`` is written ``<something>.id``: an existing node's id."""
    return isinstance(dst, ast.Attribute) and dst.attr == "id"


def unmarked_sites(source: str, rel: str) -> list[UnmarkedSite]:
    """Call-family edge creations in ``source`` that pass no ``resolved_by``."""
    family = call_family_edge_types()
    found: list[UnmarkedSite] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call) or not _is_edge_construction(node):
            continue
        keywords = {kw.arg: kw.value for kw in node.keywords if kw.arg}
        edge_type = keywords.get("edge_type") or (
            node.args[2] if len(node.args) > 2 else None
        )
        in_family = sorted(_literal_edge_types(edge_type) & family)
        if not in_family or "resolved_by" in keywords:
            continue
        unresolved = keywords.get("is_resolved")
        dst = keywords.get("dst") or (node.args[1] if len(node.args) > 1 else None)
        if (
            isinstance(unresolved, ast.Constant) and unresolved.value is False
            and not _is_a_symbols_id(dst)
        ):
            continue
        found.append(UnmarkedSite(rel, node.lineno, "/".join(in_family)))
    return found


def _literals(node: ast.expr | None) -> list[object]:
    """The constants ``node`` can evaluate to, through conditionals."""
    if isinstance(node, ast.Constant):
        return [node.value]
    if isinstance(node, ast.IfExp):
        return _literals(node.body) + _literals(node.orelse)
    return []


def old_spelling_counts(source: str) -> dict[str, int]:
    """``"<key>=<value>"`` -> how many places ``source`` writes it."""
    written: list[tuple[object, ast.expr | None]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.keyword):
            written.append((node.arg, node.value))
        elif isinstance(node, ast.Dict):
            written.extend(
                (key.value, value) for key, value in zip(node.keys, node.values, strict=True)
                if isinstance(key, ast.Constant)
            )
        elif isinstance(node, ast.Assign):
            written.extend(
                (target.slice.value, node.value) for target in node.targets
                if isinstance(target, ast.Subscript)
                and isinstance(target.slice, ast.Constant)
            )
    counts: dict[str, int] = {}
    for key, value_node in written:
        if not isinstance(key, str) or key not in _OLD_SPELLINGS:
            continue
        for value in _literals(value_node):
            if value in _OLD_SPELLINGS[key]:
                name = f"{key}={value}"
                counts[name] = counts.get(name, 0) + 1
    return counts


#: The shared resolvers whose ``lookup`` takes a bare name.
_NAME_RESOLVERS = frozenset({"NameResolver", "ListNameResolver"})
#: The ``lookup`` keywords that carry evidence beyond the name: the caller's
#: file, or what the caller imports.
_LOOKUP_EVIDENCE = frozenset({"caller_path", "path_hint", "path_hints"})


def _is_name_mark(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute) and node.attr == "NAME"
        and isinstance(node.value, ast.Name) and node.value.id == "resolved_by"
    )


def _is_plain_lookup(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute) and node.func.attr == "lookup"
        and len(node.args) == 1
        and not any(keyword.arg in _LOOKUP_EVIDENCE for keyword in node.keywords)
    )


def by_name_site_counts(source: str) -> dict[str, int]:
    """How many places ``source`` binds by run-wide name (``name_mark`` / ``plain_lookup``)."""
    tree = ast.parse(source)
    read_only: set[int] = set()
    uses_resolver = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            read_only.update(id(key) for key in node.keys if key is not None)
        elif isinstance(node, ast.Compare):
            read_only.update(id(sub) for sub in ast.walk(node))
        elif isinstance(node, ast.ImportFrom):
            uses_resolver = uses_resolver or any(a.name in _NAME_RESOLVERS for a in node.names)
    counts = {"name_mark": 0, "plain_lookup": 0}
    for node in ast.walk(tree):
        if _is_name_mark(node) and id(node) not in read_only:
            counts["name_mark"] += 1
        elif uses_resolver and _is_plain_lookup(node):
            counts["plain_lookup"] += 1
    return {name: count for name, count in counts.items() if count}


def _source_files(repo_root: Path) -> list[tuple[Path, str]]:
    return [
        (path, path.relative_to(repo_root).as_posix())
        for path in sorted(repo_root.glob("packages/*/src/**/*.py"))
    ]


def scan_tree(repo_root: Path) -> tuple[list[UnmarkedSite], dict[str, dict[str, int]]]:
    """Every unmarked site, and each file's old-spelling counts (files with any)."""
    unmarked: list[UnmarkedSite] = []
    old: dict[str, dict[str, int]] = {}
    for path, rel in _source_files(repo_root):
        source = path.read_text(encoding="utf-8")
        unmarked.extend(unmarked_sites(source, rel))
        counts = old_spelling_counts(source)
        if counts:
            old[rel] = dict(sorted(counts.items()))
    return unmarked, old


def scan_name_sites(repo_root: Path) -> dict[str, dict[str, int]]:
    """Each source file's by-name bind counts (files with any)."""
    found: dict[str, dict[str, int]] = {}
    for path, rel in _source_files(repo_root):
        counts = by_name_site_counts(path.read_text(encoding="utf-8"))
        if counts:
            found[rel] = dict(sorted(counts.items()))
    return found


def load_baseline(
    repo_root: Path, baseline: Path = BASELINE_PATH,
) -> dict[str, dict[str, int]]:
    path = repo_root / baseline
    if not path.exists():
        return {}
    pinned: dict[str, dict[str, int]] = json.loads(path.read_text(encoding="utf-8"))["counts"]
    return pinned


def compare_to_baseline(
    current: dict[str, dict[str, int]], pinned: dict[str, dict[str, int]],
) -> tuple[list[str], list[str]]:
    """(grown, shrunk): one line per (file, spelling) whose count left its pin."""
    grown: list[str] = []
    shrunk: list[str] = []
    for rel in sorted(set(current) | set(pinned)):
        now, was = current.get(rel, {}), pinned.get(rel, {})
        for name in sorted(set(now) | set(was)):
            a, b = now.get(name, 0), was.get(name, 0)
            if a > b:
                grown.append(f"{rel}: {name} is written {a} time(s), pinned at {b}")
            elif a < b:
                shrunk.append(f"{rel}: {name} is written {a} time(s), pinned at {b}")
    return grown, shrunk


def baseline_document(current: dict[str, dict[str, int]]) -> str:
    return json.dumps({
        "description": (
            "Shrink-only pins for scripts/check-resolved-by-sites (audit-findings "
            "0030, WI-gilip): how many places each source file writes an old "
            "spelling of 'how a call target was chosen'. A count may only go down."
        ),
        "counts": current,
    }, indent=2, sort_keys=True) + "\n"


def name_sites_document(current: dict[str, dict[str, int]]) -> str:
    return json.dumps({
        "description": (
            "Shrink-only pins for scripts/check-resolved-by-sites (ADR-0064): how "
            "many places each source file binds a call by run-wide name, with no "
            "file, import or type evidence. A count may only go down."
        ),
        "counts": current,
    }, indent=2, sort_keys=True) + "\n"
