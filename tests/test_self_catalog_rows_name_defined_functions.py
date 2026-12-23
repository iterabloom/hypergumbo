# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: docs/hypergumbo-self-catalog/*.yaml
"""Every function the self-audit catalogue names is defined where it says.

A sink row is a tripwire: "no runtime command may reach this function". When
the function is renamed or removed and the row is not, the tripwire can no
longer fire and the claim over its zone goes on reading clean. Six of the
seven ``hypergumbo_tracker.sync`` rows in ``dev_zone_sinks.yaml`` were in that
state (``sync_pending_ops``, ``push_ops_branch``, ``resolve_remote``,
``create_or_update_pr``, ``SyncRunner.sync``, ``SyncRunner.push``), found by
``verify-claims``' report of rows that match no call. That report says a row
matched nothing; this test says why, before a run: the name is not defined.

A ``methods:`` entry must be ``Class.method``. A bare method name matches no
call at all, typed receiver or not, so it is held to the same check: the five
``FileIndex`` rows of ``repo_content_sources.yaml`` were written bare and had
never matched.

Checked by reading the module's source, so a function nothing calls
(``safety_zones.cache_write_bytes``) passes: it exists, and a row for it is
right.
"""

from __future__ import annotations

import ast
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parent.parent
_CATALOG = _ROOT / "docs" / "hypergumbo-self-catalog"


def _module_file(module: str) -> Path | None:
    relative = Path(*module.split("."))
    for src in sorted((_ROOT / "packages").glob("*/src")):
        for candidate in (src / relative.with_suffix(".py"), src / relative / "__init__.py"):
            if candidate.is_file():
                return candidate
    return None


def _defined(module_file: Path) -> tuple[set[str], set[str]]:
    """(top-level functions, ``Class.method`` names)."""
    tree = ast.parse(module_file.read_text(encoding="utf-8"))
    functions: set[str] = set()
    methods: set[str] = set()
    defs = (ast.FunctionDef, ast.AsyncFunctionDef)
    for node in tree.body:
        if isinstance(node, defs):
            functions.add(node.name)
        elif isinstance(node, ast.ClassDef):
            methods |= {
                f"{node.name}.{member.name}"
                for member in node.body if isinstance(member, defs)
            }
    return functions, methods


def undefined_rows(catalog_dir: Path) -> list[str]:
    """``file: module.name`` for each named function no source defines."""
    missing: list[str] = []
    for path in sorted(catalog_dir.glob("*.yaml")):
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        named: list[tuple[str, str, str]] = []
        for key in ("sources", "sinks"):
            for row in (document.get(key) or {}).get("python", []):
                named += [(row["module"], "function", n) for n in row.get("functions", [])]
                named += [(row["module"], "method", n) for n in row.get("methods", [])]
        for transform in document.get("transforms") or []:
            for name in (transform.get("functions") or {}).get("python", []):
                module, _, function = name.rpartition(".")
                named.append((module, "function", function))
        for module, kind, name in named:
            module_file = _module_file(module)
            if module_file is None:
                missing.append(f"{path.name}: {module} (no such module)")
                continue
            functions, methods = _defined(module_file)
            if name not in (functions if kind == "function" else methods):
                missing.append(f"{path.name}: {module}.{name}")
    return missing


def test_every_row_names_a_function_its_module_defines() -> None:
    assert undefined_rows(_CATALOG) == []


def test_the_check_reads_every_catalogue_file() -> None:
    """Reach: the check must see rows, or its empty answer means nothing."""
    files = sorted(_CATALOG.glob("*.yaml"))
    assert len(files) >= 20
    assert _module_file("hypergumbo_tracker.sync") is not None
    functions, methods = _defined(_module_file("hypergumbo_core.discovery"))
    assert "find_files" in functions and "FileIndex.all_files" in methods


def test_a_row_naming_a_removed_function_is_found(tmp_path: Path) -> None:
    """The control: the rows this test was written for, as they stood."""
    (tmp_path / "dev_zone_sinks.yaml").write_text(
        "zone: dev_zone\ntrust_level: untrusted\nsinks:\n  python:\n"
        "    - module: hypergumbo_tracker.sync\n"
        "      functions: [sync_pending_ops, preflight_check]\n"
        "      methods: [SyncRunner.sync]\n"
        "    - module: hypergumbo_core.discovery\n"
        "      methods: [all_files, FileIndex.by_name]\n"
        "    - module: hypergumbo_tracker.no_such_module\n"
        "      functions: [anything]\n",
        encoding="utf-8")
    assert undefined_rows(tmp_path) == [
        "dev_zone_sinks.yaml: hypergumbo_tracker.sync.sync_pending_ops",
        "dev_zone_sinks.yaml: hypergumbo_tracker.sync.SyncRunner.sync",
        "dev_zone_sinks.yaml: hypergumbo_core.discovery.all_files",
        "dev_zone_sinks.yaml: hypergumbo_tracker.no_such_module (no such module)",
    ]
