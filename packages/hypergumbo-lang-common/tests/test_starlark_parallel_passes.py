# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Starlark analyzer's own loop shares both passes among forked workers
and gives the serial output: what a file adds to the run's tables (targets,
pending deps and loads, registry writes) reaches them in file order from
wherever it was read, and a file whose walk raises part-way keeps what it
made before the error. A file Pass 1 read crosses without its tree."""
from __future__ import annotations

import pickle
from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
import hypergumbo_lang_common.starlark as starlark
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_common.starlark import StarlarkAnalyzer, _RegistryWrites, _StarlarkFile

FILES = {
    "rules/defs.bzl": "def helper(x):\n    return x\n\ndef my_rule(name):\n    helper(name)\n",
    "rules/other.bzl": "def helper(y):\n    return y\n",
    "app/BUILD": 'load("//rules:defs.bzl", "my_rule", h = "helper")\n\n'
                 'my_rule(name = "app")\n\ncc_library(name = "lib", deps = [":base", "//lib:core"])\n\n'
                 'def local():\n    h(1)\n    my_rule("x")\n',
    "lib/BUILD": 'cc_library(name = "core")\n\ncc_library(name = "base", deps = [":core"])\n',
    "broken/BUILD": 'load("//rules:other.bzl", "helper")\n\ndef first():\n    helper(1)\n'
                    '    helper(2)\n\ncc_binary(name = "tool", deps = ["//lib:core"])\n\n'
                    'def second():\n    helper(3)\n',
}


def _repo(tmp_path: Path) -> Path:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


def test_forked_passes_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _repo(tmp_path)
    real_target, real_edges = starlark._process_target, starlark._extract_starlark_edges

    def process_target(analyzer, ctx, node, rule_type):
        real_target(analyzer, ctx, node, rule_type)
        if ctx.rel_path.startswith("broken") and rule_type == "cc_binary":
            raise RuntimeError("broken symbols")

    def extract_edges(ctx, root, local_symbols, resolver, run_files):
        real_edges(ctx, root, local_symbols, resolver, run_files)
        if ctx.rel_path.startswith("app"):
            raise RuntimeError("broken edges")

    monkeypatch.setattr(starlark, "_process_target", process_target)
    monkeypatch.setattr(starlark, "_extract_starlark_edges", extract_edges)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = StarlarkAnalyzer().analyze(repo)
    serial = output_of(result)
    assert sorted(f["path"] for f in result.run.failed_files) == ["app/BUILD", "broken/BUILD"]
    assert (result.run.files_analyzed, result.run.files_skipped) == (4, 1)
    # The broken file's walk kept its function, its load and its target.
    assert {"first", "tool"} <= {s.name for s in result.symbols}
    assert "second" not in {s.name for s in result.symbols}
    assert any(e.src.startswith("starlark:app/BUILD") and e.edge_type == "calls"
               for e in result.edges)
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        forked = StarlarkAnalyzer().analyze(repo)
        assert output_of(forked) == serial
        assert (forked.run.files_analyzed, forked.run.files_skipped) == (4, 1)


def test_a_file_record_crosses_without_its_tree() -> None:
    record = _StarlarkFile("BUILD", b"x = 1", {"h": ("//a:b.bzl", "f")}, tree=object())
    copy = pickle.loads(pickle.dumps(record))  # noqa: S301 - our own bytes
    assert copy.tree is None and copy.load_aliases == {"h": ("//a:b.bzl", "f")}
    assert record.tree is not None


def test_registry_writes_are_kept_in_order() -> None:
    writes = _RegistryWrites()
    a, b = object(), object()
    writes["f"], writes["g"], writes["f"] = a, b, b  # type: ignore[assignment]
    assert writes.writes == [("f", a), ("g", b), ("f", b)] and writes["f"] is b
