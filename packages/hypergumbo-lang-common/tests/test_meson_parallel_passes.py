# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Meson analyzer shares both passes' files among forked workers and
gives the serial output: a dependency on a target variable another file
assigned resolves to the last assignment of the files before Pass 2, a file
whose reading raises midway keeps what it had read, and every file's Pass-1
failure is recorded before any file's Pass-2 failure."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
import hypergumbo_lang_common.meson as meson
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_common.meson import MesonAnalyzer

FILES = {
    "meson.build": "project('demo', 'c')\nsubdir('lib')\nsubdir('app')\n",
    "app/meson.build": "app = executable('app', 'main.c', dependencies : [libfoo])\n",
    "lib/meson.build": "libfoo = library('foo', 'foo.c')\nsubdir('missing')\n",
    "other/meson.build": "libfoo = static_library('foo2', 'foo2.c')\n"
                         "tool = executable('tool', 't.c', dependencies : libfoo)\n",
    "zz/meson.build": "z = executable('z', 'z.c', dependencies : [libfoo])\n",
}


def test_forked_passes_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    real_deps = meson._get_dependencies_from_command
    real_subdir = meson._subdir_dst

    def broken_deps(node):
        # Pass 2 of zz/: raises at its only target, after nothing was added.
        if b"'z'" in node.text:
            raise RuntimeError("broken dependencies")
        return real_deps(node)

    def broken_subdir(path, repo_root, subdir):
        # Pass 2 of lib/: raises at its subdir() call.
        if subdir == "missing":
            raise RuntimeError("broken subdir")
        return real_subdir(path, repo_root, subdir)

    real_qualified = meson._qualified_name

    def broken_qualified(node, name):
        # Pass 1 of other/: raises at its second target, after the first.
        if name == "tool":
            raise RuntimeError("broken symbol")
        return real_qualified(node, name)

    monkeypatch.setattr(meson, "_get_dependencies_from_command", broken_deps)
    monkeypatch.setattr(meson, "_subdir_dst", broken_subdir)
    monkeypatch.setattr(meson, "_qualified_name", broken_qualified)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = MesonAnalyzer().analyze(tmp_path)
    serial = output_of(result)
    assert [(f["path"], f["reason"].split(":")[1].strip()) for f in result.run.failed_files] == [
        ("other/meson.build", "symbols"),
        ("lib/meson.build", "edges"), ("zz/meson.build", "edges"),
    ]
    names = {s.name for s in result.symbols}
    assert {"foo2", "app", "z"} <= names and "tool" not in names
    # libfoo was last assigned in other/, read after lib/ but before Pass 2.
    deps = [e for e in result.edges if e.edge_type == "depends_on"]
    assert [(e.src.split(":")[1], e.dst.split(":")[1]) for e in deps] == [
        ("app/meson.build", "other/meson.build"), ("other/meson.build", "other/meson.build"),
    ]
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert output_of(MesonAnalyzer().analyze(tmp_path)) == serial
