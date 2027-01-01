# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/manifest_facts.py
"""``manifest_facts``: what a project's manifest says to somebody about to work on it."""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core import manifest_facts
from hypergumbo_core.sketch import _extract_config_info


def test_package_json() -> None:
    assert manifest_facts.package_json({
        "engines": {"node": ">= 18"}, "workspaces": ["packages/*"],
        "dependencies": {f"d{n}": "^1" for n in range(12)},
        "scripts": {"test": "mocha", "build": "x" * 101, "postinstall": "no", "lint": 3},
    }) == [
        "  node: >= 18",
        "  dependencies: d0, d1, d2, d3, d4, d5, d6, d7, d8, d9 and 2 more",
        "  workspaces: packages/*", "  build: npm run build", "  test: mocha",
    ]


@pytest.mark.parametrize("data", [
    {}, {"engines": "18", "dependencies": ["a"], "scripts": [], "workspaces": {"packages": []}},
])
def test_a_malformed_field_is_left_out(data: dict) -> None:
    assert manifest_facts.package_json(data) == []


def test_nothing_ends_the_block_it_is_printed_in() -> None:
    assert manifest_facts.package_json({
        "dependencies": {"a```b": "1", "ok": "1"},
        "scripts": {"test": "echo ```", "build": "a\nb"}}) == ["  dependencies: ok"]


def test_pyproject() -> None:
    assert manifest_facts.pyproject({
        "project": {
            "requires-python": ">=3.10",
            "dependencies": ["uvicorn[standard]>=0.2; python_version<'4'", "h11", "h11>1", 3, "?"],
            "optional-dependencies": {"cli": [], "dev": []}},
        "build-system": {"build-backend": "hatchling.build"},
    }) == ["  python: >=3.10", "  dependencies: uvicorn[standard], h11", "  extras: cli, dev",
           "  build backend: hatchling.build"]


def test_poetry() -> None:
    assert manifest_facts.pyproject({"tool": {"poetry": {
        "dependencies": {"python": "^3.9", "click": "*"}, "extras": {"all": ["x"]}}}}) == [
        "  python: ^3.9", "  dependencies: click", "  extras: all"]
    assert manifest_facts.pyproject({"project": {"optional-dependencies": ["x"]}}) == []


def test_cargo() -> None:
    assert manifest_facts.cargo({
        "dependencies": {"serde": "1"}, "features": {"default": [], "std": []},
        "workspace": {"members": ["crates/*"], "dependencies": {"other": "1"}},
    }) == ["  dependencies: serde", "  features: std", "  workspace members: crates/*"]
    assert manifest_facts.cargo({"workspace": {"dependencies": {"other": "1"}}}) == [
        "  dependencies: other"]


def test_go_mod() -> None:
    assert manifest_facts.go_mod(
        "module example.com/me\n\ngo 1.24\n\nrequire example.com/one v1.0.0\n\nrequire (\n"
        "\tgithub.com/a/b/v2 v2.1.0\n\tgithub.com/c/d v0.1.0 // indirect\n)\n\n"
        "replace github.com/a/b/v2 => ../b\n") == [
        "  dependencies: example.com/one, github.com/a/b/v2"]


def test_makefile() -> None:
    assert manifest_facts.makefile("lint:\n\ttrue\ntest : a\nbuild := 1\nall: test\n") == [
        "Makefile: make test, make lint"]
    assert manifest_facts.makefile("all:\n") == []


def test_a_justfile_names_its_recipes() -> None:
    """A recipe may take parameters and may be quiet; an assignment, a setting
    and a private recipe are none of them."""
    text = ('export X := "a"\nset shell := ["sh"]\nalias t := test\n[group: "dev"]\n'
            "@build:\n  cargo build\ntest *args='': build\n  cargo test\n_lint:\n  x\nformat := 'y'\n")
    assert manifest_facts.makefile(text, "justfile") == ["justfile: just build, just test"]


@pytest.mark.parametrize(("name", "content", "said"), [
    ("CMakeLists.txt", 'cmake_minimum_required(VERSION 3.1)\nproject(demo VERSION 1.2 LANGUAGES C)',
     "name: demo; version: 1.2"),
    ("CMakeLists.txt", "PROJECT(\n  demo C)", "name: demo"),
    ("CMakeLists.txt", "project(demo VERSION ${V})", "name: demo"),
    ("CMakeLists.txt", "project(${NAME})", None),
    ("configure.ac", "AC_PREREQ([2.6])\nAC_INIT([tmux], next-3.7)", "name: tmux; version: next-3.7"),
    ("configure.ac", "AC_INIT([demo],[m4_esyscmd(./v.sh)],[a@b])", "name: demo"),
    ("meson.build", "project(\n  'demo',\n  'c',\n  version : '0.11.0',\n)",
     "name: demo; version: 0.11.0"),
    ("meson.build", "project('demo', 'c')", "name: demo"),
])
def test_native_build_files(name: str, content: str, said: str | None) -> None:
    assert manifest_facts.native(name, content) == ([f"{name}: {said}"] if said else [])


def test_the_section_of_a_repository(tmp_path: Path) -> None:
    """The facts stand under the root manifest's line; a sub-package has its line alone."""
    (tmp_path / "Cargo.toml").write_text('[workspace]\nmembers = ["a"]\n')
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "Cargo.toml").write_text('[package]\nname = "a"\n[dependencies]\nx = "1"\n')
    (tmp_path / "go.mod").write_text("module m.io/x\n\nrequire e.io/y v1.0.0\n")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "p"\nrequires-python = ">=3.9"\n')
    (tmp_path / "package.json").write_text('{"name": "j", "scripts": {"test": "t"}}')
    (tmp_path / "Makefile").write_text("test:\n")
    (tmp_path / "justfile").write_text("lint:\n")
    (tmp_path / "meson.build").write_text("project('n', 'c')\n")
    lines = _extract_config_info(tmp_path).split("\n")
    for head, *facts in (
        ["Cargo.toml:", "  workspace members: a"], ["go.mod: module: m.io/x", "  dependencies: e.io/y"],
        ["pyproject.toml: name: p", "  python: >=3.9"], ["package.json: name: j", "  test: t"],
    ):
        at = lines.index(head)
        assert lines[at + 1:at + 1 + len(facts)] == facts
    assert {"a/Cargo.toml: name: a", "Makefile: make test", "justfile: just lint", "meson.build: name: n"} <= set(lines)
    assert "  dependencies: x" not in lines
