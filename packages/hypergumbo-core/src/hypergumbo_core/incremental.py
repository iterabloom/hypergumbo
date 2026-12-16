# SPDX-License-Identifier: AGPL-3.0-or-later
"""Track A of ADR-0068: update a stored graph for edited Python files.

WHAT IT IS FOR. Queries that walk the graph ("which files depend on X", the
reverse walk smart-test runs) need a graph of the tree as it is now. A full
analysis of hypergumbo takes minutes; an edit usually touches a few files.
This module patches an older graph instead: it re-analyses the edited Python
files and the files whose resolution read them, in a copy of the tree that
holds only those files and what they import, and splices the result into the
older graph. It does not try to reproduce the survey's bytes (that is Track
B); it is judged by the incremental oracle, whose L2 level asks whether the
patched graph names the same files as a full run for every seed.

WHICH FILES ARE REDONE. An edge belongs to the file of its source node, so a
file's outgoing edges are right after it is re-analysed with the right
context. Which files' edges can an edit change?

* The edited file itself (added, modified).
* Every file that imports it, whether its name resolves differently now (a
  renamed or deleted function, a moved implementation) or not: the field
  report's prototype redid only the edited files and lost edges when a module
  was deleted (its step 4).
* Through a package's ``__init__.py`` that re-exports: a file importing
  ``pkg`` reaches ``pkg/impl.py`` through ``pkg/__init__.py``, so the
  importers of an ``__init__.py`` that imports the edited file are redone too.

Imports are read with ``ast`` and resolved by name, over-approximating: a
dotted name matches every file whose path ends with it, whatever the source
root, so ``import util`` names every ``util.py``. Redoing too many files costs
time, never correctness. A file that does not parse imports nothing visible.

THE CONTEXT. A redone file is analysed beside the files it imports (two levels
deep by default), every ``__init__.py`` and the project manifests, so its
imports resolve as they do in the full tree. Edges of context files are not
taken from that run: the context is incomplete, so its own edges may be.

WHAT IS REFUSED. Changes this cannot patch return a plan with ``refused`` set,
and the caller falls back to a full analysis:

* a project manifest (``pyproject.toml``, ``setup.py``, ``setup.cfg``),
  because it can change source roots and therefore every module name (a
  ``setup.py`` beside an ``__init__.py`` is a module of that package, not a
  manifest, and is updated like any other);
* an ``__init__.py`` added or deleted, which changes what is a package;
* any other analyzer input that is not Python (repofp-v4's definition), since
  only Python is made incremental here: another language is analysed whole.
  The exception is a language in ``SELF_CONTAINED_LANGUAGES`` (Markdown),
  whose file is redone by itself, importing and imported by nothing: on the
  tracker package's history most commits touch ``CHANGELOG.md``, and
  refusing them sent most real commits to a full analysis.

A file no analyzer reads (a ``README.txt``) is ignored.

THE MERGE. Nodes of redone and deleted files are dropped from the old graph
and the redone files' nodes from the subset run are put in their place, in
the old order (an added file's nodes go last). Edges:

* an old edge owned by an unchanged file is kept; when its target is in a
  redone file it is remapped through a location-free key (language, path,
  name, kind, occurrence), because an edit above a function moves its span
  and so its id; a target that is gone (deleted file, removed symbol) drops
  the edge, as the full run would not resolve it;
* an old edge owned by a redone file is replaced by the subset's edges, except
  one whose target lies outside the subset copy (a JavaScript route, a module
  not imported): the subset run could not have produced it, so it is kept,
  remapped, while its source still exists;
* nodes shared between files (path ``<external>`` or none) are kept while an
  edge reaches them, and an old one no edge reached is kept as it was.

The oracle measures where these rules fall short of a full run; the gaps it
finds are what the rules' next version has to close.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import dataclasses
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from .repo_fingerprint import _EXCLUDED_DIR_NAMES, _is_analyzer_input
from .taxonomy import get_language

#: Files whose change refuses an update (module docstring).
MANIFESTS = frozenset({"pyproject.toml", "setup.py", "setup.cfg"})
#: Flags that make a survey's output depend only on the tree.
SURVEY_FLAGS = ("--reproducible", "--no-sketch-fan-out", "--no-handler-slices", "--no-progress")
#: Import levels copied beside a redone file.
CONTEXT_DEPTH = 2
#: The share of the tree's Python files at which an update surveys it whole.
#: On the tracker package an update redoing 88 of 139 files took 31 s and a
#: full survey 33 s, so past half the tree the subset saves nothing.
WHOLE_SHARE = 0.5
#: Node paths shared by many files rather than owned by one.
SHARED_PATHS = frozenset({"<external>"})

_ID = re.compile(r"^(?P<lang>[^:]*):(?P<path>.*):(?P<start>\d+)-(?P<end>\d+):(?P<name>.*):(?P<kind>[^:]*)$")


class UpdateRefused(RuntimeError):
    """The change is one this updater cannot patch; analyse the tree whole."""


@dataclass(frozen=True)
class Plan:
    """What an update redoes: files re-analysed whose edges replace the stored
    ones, files copied beside them for resolution, and files deleted.
    ``refused`` says why the update cannot be done, when it cannot."""

    redo: frozenset[str]
    context: frozenset[str]
    deleted: frozenset[str]
    refused: Optional[str]
    #: The update surveyed the tree whole: the subset would have been most of it.
    whole: bool = False


def module_names(rel: str) -> set[str]:
    """Every dotted name a Python file can be imported by, one per suffix of its
    path, since the source root is not known (``src/pkg/mod.py`` is
    ``src.pkg.mod``, ``pkg.mod`` and ``mod``)."""
    parts = list(Path(rel).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return {".".join(parts[i:]) for i in range(len(parts))}


def _python_files(root: Path) -> list[str]:
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _EXCLUDED_DIR_NAMES)
        for name in sorted(filenames):
            if name.endswith(".py"):
                out.append((Path(dirpath) / name).relative_to(root).as_posix())
    return out


def _imported_names(rel: str, source: str) -> set[str]:
    """Dotted module names a file's import statements can load.

    Relative imports are made absolute against the file's own path, so they
    resolve to that exact package; absolute ones are matched by suffix.
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return set()
    package = list(Path(rel).parent.parts)
    names: set[str] = set()

    def with_parents(dotted: str) -> None:
        parts = dotted.split(".")
        names.update(".".join(parts[:i]) for i in range(1, len(parts) + 1))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                with_parents(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[:len(package) - (node.level - 1)] if node.level > 1 else package
                prefix = ".".join([*base, *(node.module.split(".") if node.module else [])])
                anchored = "/" + prefix
            else:
                anchored = node.module or ""
                with_parents(anchored)
            names.add(anchored)
            for alias in node.names:
                if alias.name != "*":
                    names.add(f"{anchored}.{alias.name}" if anchored != "/" else "/" + alias.name)
    return names


class ImportIndex:
    """Which Python files import which, over one tree (module docstring)."""

    def __init__(self, sources: Mapping[str, str], extra_files: Iterable[str] = ()) -> None:
        files = sorted({*sources, *extra_files})
        self._by_name: dict[str, set[str]] = {}
        self._by_path: dict[str, str] = {}
        for rel in files:
            for name in module_names(rel):
                self._by_name.setdefault(name, set()).add(rel)
            stem = Path(rel).with_suffix("")
            key = stem.parent.as_posix() if stem.name == "__init__" else stem.as_posix()
            self._by_path["/" + key.replace("/", ".")] = rel
        self._imports = {rel: self._resolve(_imported_names(rel, text))
                         for rel, text in sources.items()}
        self._importers: dict[str, set[str]] = {}
        for rel, targets in self._imports.items():
            for target in targets:
                self._importers.setdefault(target, set()).add(rel)

    @classmethod
    def scan(cls, root: Path, extra_files: Iterable[str] = ()) -> "ImportIndex":
        """Read every Python file under ``root`` (``extra_files`` are paths
        that no longer exist but can still be named, such as deleted files)."""
        sources = {}
        for rel in _python_files(root):
            try:
                sources[rel] = (root / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:  # pragma: no cover - vanished between walk and read
                continue
        return cls(sources, extra_files)

    def _resolve(self, names: set[str]) -> set[str]:
        out: set[str] = set()
        for name in names:
            if name.startswith("/"):
                hit = self._by_path.get(name if name != "/" else "/.")
                if hit is not None:
                    out.add(hit)
            else:
                out.update(self._by_name.get(name, ()))
        return out

    def imports_of(self, rel: str) -> set[str]:
        """The files ``rel`` imports."""
        return set(self._imports.get(rel, ()))

    def importers_of(self, files: Iterable[str]) -> set[str]:
        """Files importing any of ``files``, reaching through re-exporting
        ``__init__.py`` files (module docstring)."""
        out: set[str] = set()
        frontier = list(files)
        seen = set(frontier)
        while frontier:
            target = frontier.pop()
            for importer in self._importers.get(target, ()):
                out.add(importer)
                if Path(importer).name == "__init__.py" and importer not in seen:
                    seen.add(importer)
                    frontier.append(importer)
        return out

    def closure(self, files: Iterable[str], depth: int) -> set[str]:
        """What ``files`` import, ``depth`` levels deep, ``__init__`` files
        followed without counting a level."""
        out: set[str] = set()
        frontier = set(files)
        for _ in range(depth):
            nxt: set[str] = set()
            for rel in frontier:
                for target in self.imports_of(rel):
                    if target not in out:
                        out.add(target)
                        nxt.add(target)
            inits = {t for t in nxt if Path(t).name == "__init__.py"}
            while inits:
                more = {t for i in inits for t in self.imports_of(i)} - out
                out |= more
                nxt |= more
                inits = {t for t in more if Path(t).name == "__init__.py"}
            frontier = nxt
        return out


#: Languages whose files the updater redoes alone: every node and edge such a
#: file yields comes from that file (the Markdown analyzer's links point at
#: external-shaped ids, never at another file's node) and no linker or later
#: pass reads it, so nothing outside it can change with it. A language joins
#: only after its analyzer and the linkers have been read for that, and the
#: oracle's history replay has shown it equal.
SELF_CONTAINED_LANGUAGES = frozenset({"markdown"})


def _self_contained(rel: str) -> bool:
    return get_language(Path(rel)) in SELF_CONTAINED_LANGUAGES


def _refusal(root: Path, changes: Mapping[str, str]) -> Optional[str]:
    for rel, kind in sorted(changes.items()):
        name = Path(rel).name
        in_package = (root / Path(rel).parent / "__init__.py").is_file()
        if name in MANIFESTS and not (name == "setup.py" and in_package):
            return f"{rel} changed: it can move every source root"
        if name == "__init__.py" and kind in ("added", "deleted"):
            return f"{rel} {kind}: what is a package changed"
        if rel.endswith(".py") or _self_contained(rel):
            continue
        if _is_analyzer_input(root / rel):
            return f"{rel} changed: only Python is updated incrementally"
    return None


def plan_update(root: Path, changes: Mapping[str, str], *,
                context_depth: int = CONTEXT_DEPTH) -> Plan:
    """Decide what to redo for ``changes`` (path relative to ``root`` ->
    ``"added"``, ``"modified"`` or ``"deleted"``), ``root`` being the tree
    after the change."""
    refused = _refusal(root, changes)
    if refused is not None:
        return Plan(frozenset(), frozenset(), frozenset(), refused)
    python = {rel: kind for rel, kind in changes.items() if rel.endswith(".py")}
    deleted = {rel for rel, kind in python.items() if kind == "deleted"}
    index = ImportIndex.scan(root, extra_files=deleted)
    edited = {rel for rel in python if rel not in deleted}
    alone = {rel: kind for rel, kind in changes.items() if _self_contained(rel)}
    deleted |= {rel for rel, kind in alone.items() if kind == "deleted"}
    redo = (edited | index.importers_of(python)) - deleted
    redo |= {rel for rel, kind in alone.items() if kind != "deleted"}
    context = index.closure(redo, context_depth) - redo - deleted
    context |= {rel for rel in _python_files(root) if Path(rel).name == "__init__.py"} - redo
    context |= {name for name in MANIFESTS if (root / name).is_file()} - redo
    return Plan(frozenset(redo), frozenset(context), frozenset(deleted), None)


def location_free_keys(ids: Iterable[str]) -> dict[str, tuple[Any, ...]]:
    """For each node id, its key without the span: language, path, name, kind
    and how many earlier ids (in the order given) share those four. An id not
    in the ``lang:path:start-end:name:kind`` form is its own key."""
    seen: dict[tuple[str, ...], int] = {}
    out: dict[str, tuple[Any, ...]] = {}
    for ident in ids:
        match = _ID.match(ident)
        if match is None:
            out[ident] = (ident,)
            continue
        base = (match["lang"], match["path"], match["name"], match["kind"])
        out[ident] = (*base, seen.get(base, 0))
        seen[base] = seen.get(base, 0) + 1
    return out


def _owner(node: Optional[Mapping[str, Any]]) -> Optional[str]:
    if node is None:
        return None
    path = node.get("path")
    return None if path is None or path in SHARED_PATHS else str(path)


def merge(old: Mapping[str, Any], subset: Mapping[str, Any], plan: Plan) -> dict[str, Any]:
    """Splice ``subset`` (a survey of the redone files with their context) into
    ``old`` (a survey, or rows shaped like one) under ``plan`` (module
    docstring). Returns a survey-shaped ``{"nodes", "edges"}``."""
    if plan.refused is not None:
        raise UpdateRefused(plan.refused)
    owned = plan.redo | plan.deleted
    old_nodes: list[Mapping[str, Any]] = list(old.get("nodes", ()))
    old_by_id = {n["id"]: n for n in old_nodes}
    sub_nodes = [n for n in subset.get("nodes", ()) if _owner(n) in plan.redo]
    sub_by_id = {n["id"]: n for n in subset.get("nodes", ())}
    subset_files = plan.redo | plan.context

    new_key_to_id: dict[tuple[Any, ...], str] = {}
    for ident, key in location_free_keys(n["id"] for n in sub_nodes).items():
        new_key_to_id.setdefault(key, ident)
    remap: dict[str, Optional[str]] = {}
    old_in_redo = [n["id"] for n in old_nodes if _owner(n) in plan.redo]
    for ident, key in location_free_keys(old_in_redo).items():
        remap[ident] = new_key_to_id.get(key)
    for n in old_nodes:
        if _owner(n) in plan.deleted:
            remap[n["id"]] = None

    def target(ident: str) -> Optional[str]:
        return remap[ident] if ident in remap else ident

    edges: list[Mapping[str, Any]] = []
    for edge in old.get("edges", ()):
        src_owner = _owner(old_by_id.get(edge["src"]))
        dst_node = old_by_id.get(edge["dst"])
        if src_owner in owned:
            if src_owner in plan.deleted:
                continue
            dst_owner = _owner(dst_node)
            if dst_node is None or dst_owner is None or dst_owner in subset_files:
                continue
        src, dst = target(edge["src"]), target(edge["dst"])
        if src is None or dst is None:
            continue
        edges.append({**edge, "src": src, "dst": dst} if (src, dst) != (edge["src"], edge["dst"])
                     else edge)
    for edge in subset.get("edges", ()):
        if _owner(sub_by_id.get(edge["src"])) in plan.redo:
            edges.append(edge)
    unique: dict[tuple[Any, ...], Mapping[str, Any]] = {}
    for edge in edges:
        unique.setdefault((edge["src"], edge["dst"], edge.get("type")), edge)
    merged_edges = list(unique.values())

    reached = {e["src"] for e in merged_edges} | {e["dst"] for e in merged_edges}
    old_reached = {e["src"] for e in old.get("edges", ())} | {e["dst"] for e in old.get("edges", ())}
    nodes: list[Mapping[str, Any]] = []
    placed: set[str] = set()
    by_file: dict[str, list[Mapping[str, Any]]] = {}
    for n in sub_nodes:
        by_file.setdefault(str(n["path"]), []).append(n)
    for n in old_nodes:
        owner = _owner(n)
        if owner in plan.redo:
            if owner not in placed:
                placed.add(owner)
                nodes.extend(by_file.get(owner, ()))
            continue
        if owner in plan.deleted:
            continue
        if owner is None and n["id"] not in reached and n["id"] in old_reached:
            continue
        nodes.append(n)
    for rel in sorted(set(by_file) - placed):
        nodes.extend(by_file[rel])
    have = {n["id"] for n in nodes}
    for n in subset.get("nodes", ()):
        if _owner(n) is None and n["id"] in reached and n["id"] not in have:
            nodes.append(n)
            have.add(n["id"])
    return {"nodes": nodes, "edges": merged_edges}


def _hypergumbo() -> list[str]:
    exe = shutil.which("hypergumbo", path=str(Path(sys.executable).parent)) or shutil.which(
        "hypergumbo")
    if exe is None:  # pragma: no cover - the package always installs its command
        raise FileNotFoundError("the hypergumbo command is not installed")
    return [exe]


def survey(tree: Path, work: Path, *, workers: Optional[int] = None) -> dict[str, Any]:
    """A reproducible survey of ``tree``, with its own cache under ``work`` so
    no earlier result is reused, loaded."""
    work.mkdir(parents=True, exist_ok=True)
    out = work / "survey.json"
    env = {**os.environ, "XDG_CACHE_HOME": str(work / "cache"), "HF_HUB_OFFLINE": "1"}
    if workers is not None:
        env["HYPERGUMBO_MAX_WORKERS"] = str(workers)
    with (work / "survey.log").open("w") as log:
        subprocess.run(  # noqa: S603 - fixed command, our own temp paths
            [*_hypergumbo(), "survey", str(tree), "--out", str(out), *SURVEY_FLAGS],
            env=env, stdout=log, stderr=log, check=True)
    loaded: dict[str, Any] = json.loads(out.read_text())
    return loaded


def analyze_subset(root: Path, plan: Plan, work: Path) -> dict[str, Any]:
    """Survey a copy of ``root`` holding the plan's redone and context files."""
    copy = work / "tree"
    if copy.exists():
        shutil.rmtree(copy)
    for rel in sorted(plan.redo | plan.context):
        dest = copy / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / rel, dest)
    copy.mkdir(parents=True, exist_ok=True)
    return survey(copy, work)


def update(root: Path, old: Mapping[str, Any], changes: Mapping[str, str],
           work: Optional[Path] = None, *,
           context_depth: int = CONTEXT_DEPTH,
           whole_share: float = WHOLE_SHARE) -> tuple[dict[str, Any], Plan]:
    """Patch ``old`` (the graph of ``root`` before ``changes``) into the graph
    of ``root`` now. Raises :class:`UpdateRefused` for a change this cannot
    patch. When the redone and context files are at least ``whole_share`` of
    the tree's Python files, ``root`` is surveyed whole instead (the plan's
    ``whole``): the subset would cost what the whole does."""
    plan = plan_update(root, changes, context_depth=context_depth)
    if plan.refused is not None:
        raise UpdateRefused(plan.refused)
    if not plan.redo:
        return merge(old, {"nodes": [], "edges": []}, plan), plan
    subset_python = sum(1 for rel in plan.redo | plan.context if rel.endswith(".py"))
    if subset_python >= whole_share * len(_python_files(root)):
        plan = dataclasses.replace(plan, whole=True)
        if work is None:
            with tempfile.TemporaryDirectory(prefix="hg-incremental-") as tmp:
                graph = survey(root, Path(tmp))
        else:
            graph = survey(root, work / "whole")
        return {"nodes": graph.get("nodes", []), "edges": graph.get("edges", [])}, plan
    if work is None:
        with tempfile.TemporaryDirectory(prefix="hg-incremental-") as tmp:
            return merge(old, analyze_subset(root, plan, Path(tmp)), plan), plan
    return merge(old, analyze_subset(root, plan, work), plan), plan
