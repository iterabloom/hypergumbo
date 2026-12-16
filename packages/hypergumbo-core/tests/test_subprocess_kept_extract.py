# SPDX-License-Identifier: AGPL-3.0-or-later
"""The subprocess linker's per-file extraction is kept across runs (ADR-0068).

The linker splits into what it reads from each file's masked text (subprocess
calls, argparse add_parser/set_defaults pairs, fire.Fire targets), which
depends only on that text, and the match against the run's symbols, which
runs every time. With ``HYPERGUMBO_LINKER_EXTRACT_CACHE`` set, an unchanged
file's extraction is read back; the linker's output is the same.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.ir import Span, Symbol
from hypergumbo_core.kept_extract import LINKER_EXTRACT_CACHE_ENV
from hypergumbo_core.linkers import subprocess_cli
from hypergumbo_core.linkers.subprocess_cli import (
    _reset_cli_scan_cache,
    link_subprocess,
)

CLI = (
    "import argparse\n"
    "import fire\n"
    "def cmd_serve(args):\n"
    "    pass\n"
    "class Tool:\n"
    "    def build(self):\n"
    "        pass\n"
    "def main():\n"
    "    sub = argparse.ArgumentParser().add_subparsers()\n"
    "    p = sub.add_parser('serve')\n"
    "    p.set_defaults(func=cmd_serve)\n"
    "    fire.Fire(Tool)\n"
)
CALLS = (
    "import subprocess\n"
    "subprocess.run(['myapp', 'serve'])\n"
    "cmd = ['myapp', 'build']\n"
    "subprocess.run(cmd)\n"
    "subprocess.call(other)\n"
)


def _repo(root: Path) -> list[Symbol]:
    (root / "pyproject.toml").write_text('[project]\nname = "myapp"\n')
    (root / "myapp").mkdir()
    (root / "myapp" / "cli.py").write_text(CLI)
    (root / "tests").mkdir()
    (root / "tests" / "test_cli.py").write_text(CALLS)
    return [
        Symbol(id="python:myapp/cli.py:3-4:cmd_serve:function", name="cmd_serve",
               kind="function", language="python", path="myapp/cli.py",
               span=Span(3, 4, 0, 0)),
        Symbol(id="python:myapp/cli.py:5-7:Tool:class", name="Tool",
               kind="class", language="python", path="myapp/cli.py",
               span=Span(5, 7, 0, 0)),
        Symbol(id="python:myapp/cli.py:6-7:Tool.build:method", name="Tool.build",
               kind="method", language="python", path="myapp/cli.py",
               span=Span(6, 7, 0, 0)),
    ]


def _shape(root: Path, symbols: list[Symbol]) -> tuple[object, object]:
    _reset_cli_scan_cache()
    result = link_subprocess(root, [], all_symbols=symbols)
    edges = sorted(
        (e.src, e.dst, e.edge_type, e.line, e.confidence, sorted(e.meta.items()),
         e.derived_from)
        for e in result.edges
    )
    syms = sorted((s.id, s.path, s.name, sorted(s.meta.items())) for s in result.symbols)
    return edges, syms


def _forbid_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_text: str) -> object:
        raise AssertionError("extracted again instead of read back")

    monkeypatch.setattr(subprocess_cli, "_calls_of_text", refuse)
    monkeypatch.setattr(subprocess_cli, "_cli_facts_of_text", refuse)


def test_kept_extraction_gives_the_same_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    symbols = _repo(tmp_path)
    plain = _shape(tmp_path, symbols)
    edges, syms = plain
    assert len(edges) == 2 and len(syms) == 3
    monkeypatch.setenv(LINKER_EXTRACT_CACHE_ENV, str(tmp_path / ".kept"))
    assert _shape(tmp_path, symbols) == plain
    _forbid_extraction(monkeypatch)
    assert _shape(tmp_path, symbols) == plain


def test_an_edited_file_is_extracted_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    symbols = _repo(tmp_path)
    monkeypatch.setenv(LINKER_EXTRACT_CACHE_ENV, str(tmp_path / ".kept"))
    _shape(tmp_path, symbols)
    (tmp_path / "tests" / "test_cli.py").write_text(
        CALLS.replace("'serve'])", "'serve'])\nsubprocess.run(['myapp', 'build'])")
    )
    edges, syms = _shape(tmp_path, symbols)
    monkeypatch.delenv(LINKER_EXTRACT_CACHE_ENV)
    assert _shape(tmp_path, symbols) == (edges, syms)
    assert len(edges) == 3


def test_an_unparseable_file_gives_no_cli_facts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    symbols = _repo(tmp_path)
    (tmp_path / "myapp" / "broken.py").write_text("def (:\n")
    plain = _shape(tmp_path, symbols)
    monkeypatch.setenv(LINKER_EXTRACT_CACHE_ENV, str(tmp_path / ".kept"))
    assert _shape(tmp_path, symbols) == plain
    assert _shape(tmp_path, symbols) == plain
