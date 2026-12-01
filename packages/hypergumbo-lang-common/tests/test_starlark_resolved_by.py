# SPDX-License-Identifier: AGPL-3.0-or-later
"""``resolved_by`` on Starlark's call edges (audit 0030, WI-hirol).

The one site binds a call through the shared lookup: a loaded name with the
file its label names as the path hint (``import`` when that chose among
several definitions), any other name with the caller's own file
(``same_file`` when that chose), the one definition of a name otherwise
(``name``). A builtin, an external rule, or a name two other files define
with no evidence for one, is the stand-in and carries no mark.
"""
from pathlib import Path

from hypergumbo_lang_common.starlark import analyze_starlark


def test_resolver_route_is_name(tmp_path: Path) -> None:
    (tmp_path / "helpers.bzl").write_text("def helper(x):\n    return x\n")
    (tmp_path / "rules.bzl").write_text(
        'load(":helpers.bzl", "helper")\n\n'
        "def my_rule(name):\n    helper(name)\n    native.genrule(name = name)\n"
        "    missing_fn(name)\n"
    )
    calls = [e for e in analyze_starlark(tmp_path).edges if e.edge_type == "calls"]
    resolved = [e for e in calls if ":helper:" in e.dst]
    external = [e for e in calls if ":missing_fn:" in e.dst]
    assert len(resolved) == 1 and len(external) == 1
    assert resolved[0].resolved_by == "name"
    assert not external[0].is_resolved
    assert external[0].resolved_by is None


_TWO = {
    "a.bzl": "def helper(x):\n    return 1\n",
    "b.bzl": "def helper(x):\n    return 2\n",
}


def _calls(root: Path, files: dict[str, str]) -> list:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    return [e for e in analyze_starlark(root).edges if e.edge_type == "calls"]


def test_two_files_defining_the_name_leave_the_call_unresolved(tmp_path: Path) -> None:
    """Nothing chooses between two definitions: no pick by read order (ADR-0064)."""
    (edge,) = _calls(tmp_path, {**_TWO, "main.bzl": "def run(x):\n    return helper(x)\n"})
    assert edge.is_resolved is False
    assert edge.resolved_by is None


def test_the_callers_own_definition_is_bound_same_file(tmp_path: Path) -> None:
    (edge,) = _calls(tmp_path, {
        "b.bzl": _TWO["b.bzl"],
        "main.bzl": "def helper(x):\n    return 1\n\ndef run(x):\n    return helper(x)\n",
    })
    assert edge.dst.startswith("starlark:main.bzl:")
    assert edge.resolved_by == "same_file"


def test_a_loaded_name_is_the_definition_in_the_file_the_label_names(tmp_path: Path) -> None:
    (edge,) = _calls(tmp_path, {
        **_TWO, "pkg/b.bzl": "def helper(x):\n    return 3\n",
        "main.bzl": 'load("//pkg:b.bzl", "helper")\n\ndef run(x):\n    return helper(x)\n',
    })
    assert edge.dst.startswith("starlark:pkg/b.bzl:")
    assert edge.resolved_by == "import"


def test_an_alias_is_looked_up_under_the_name_it_loads(tmp_path: Path) -> None:
    (edge,) = _calls(tmp_path, {
        **_TWO, "main.bzl": 'load(":a.bzl", h = "helper")\n\ndef run(x):\n    return h(x)\n',
    })
    assert edge.dst.startswith("starlark:a.bzl:") and ":helper:" in edge.dst
    assert edge.resolved_by == "import"


def test_a_name_loaded_from_outside_the_run_is_no_local_definition(tmp_path: Path) -> None:
    """The label names no file here: its hint matches neither definition, and
    the caller's own one is no evidence against it. (Starlark refuses a file
    that defines a name it loads; the program only isolates the hint.)"""
    (edge,) = _calls(tmp_path, {
        "b.bzl": _TWO["b.bzl"],
        "main.bzl": ('load("@ext//:defs.bzl", "helper")\n\ndef helper(x):\n    return 1\n\n'
                     "def run(x):\n    return helper(x)\n"),
    })
    assert edge.is_resolved is False
