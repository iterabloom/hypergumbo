# SPDX-License-Identifier: AGPL-3.0-or-later
"""The reader of a path-triggered workflow file (``hglab/pathflow.py``).

The worker runs such a file when a branch changes one of the paths the file
names, and takes the run for green only when every step the file names ran
and passed. Both facts come from this reader, which knows one shape and
refuses every other: a workflow it cannot read is one the worker cannot say
was satisfied.

The repository's own path-triggered files are held to the reader here, so a
change to one of them that the reader cannot follow fails a test and not a
merge on the homelab machine.
"""
# covers: scripts/homelab/hglab/pathflow.py

from __future__ import annotations

import pytest
from _homelab_harness import REPO_ROOT
from hglab import pathflow

FLOW = """\
# a comment
when:
  - event: cron
    cron: weekly
  - event: [push, pull_request]
    branch: [main, dev]
    path:
      - packages/a/**
      - scripts/check-a   # why it is here
      - .woodpecker/a.yml

clone:
  git:
    image: woodpeckerci/plugin-git

steps:
  - name: check-a
    image: python:3.11
    commands:
      - name: not-a-step
      - echo "path:"
  - name: second
    image: python:3.11
"""


def test_the_paths_and_the_steps_are_read() -> None:
    flow = pathflow.read(FLOW)
    assert flow.paths == ("packages/a/**", "scripts/check-a", ".woodpecker/a.yml")
    assert flow.steps == ("check-a", "second")


def test_every_path_list_under_when_is_read() -> None:
    text = ("when:\n  - event: push\n    path:\n      - a/**\n"
            "  - path:\n      - b.py\n    event: pull_request\n"
            "steps:\n  - name: s\n")
    assert pathflow.read(text).paths == ("a/**", "b.py")


@pytest.mark.parametrize("name", ["scip-java.yml", "installed-backends.yml"])
def test_the_repository_s_own_path_triggered_files_are_read(name: str) -> None:
    flow = pathflow.read((REPO_ROOT / ".woodpecker" / name).read_text())
    assert f".woodpecker/{name}" in flow.paths
    assert len(flow.paths) >= 4 and len(flow.steps) == 1
    assert all("*" in path or "/" in path for path in flow.paths)


@pytest.mark.parametrize("name", ["woodpecker.yml", "full-suite.yml", "nightly.yml"])
def test_a_file_that_does_not_run_by_path_is_refused(name: str) -> None:
    with pytest.raises(pathflow.Unreadable, match="does not run by path"):
        pathflow.read((REPO_ROOT / ".woodpecker" / name).read_text())


@pytest.mark.parametrize(("text", "said"), [
    ("when:\n  - path: [a, b]\nsteps:\n  - name: s\n", "path is not a block list"),
    ("when:\n  - path:\n      include:\n        - a\nsteps:\n  - name: s\n", "not a list item"),
    ("when:\n  - path:\n      - 'a b'\nsteps:\n  - name: s\n", "not a plain word"),
    ("when:\n  - path:\n      - \"a\"\nsteps:\n  - name: s\n", "not a plain word"),
    ("when:\n  - path:\n      - {a: b}\nsteps:\n  - name: s\n", "not a plain word"),
    ("when:\n  - path:\n  - event: push\nsteps:\n  - name: s\n", "holds nothing"),
    ("when:\n  - event: push\nsteps:\n  - name: s\n", "does not run by path"),
    ("steps:\n  - name: s\n", "does not run by path"),
    ("when: {path: a}\nsteps:\n  - name: s\n", "not a block list"),
    ("when:\n  - path:\n      - a\nwhen:\n  - path:\n      - b\nsteps:\n  - name: s\n", "written twice"),
    ("when:\n  - path:\n      - a\n", "steps: none"),
    ("when:\n  - path:\n      - a\nsteps: [a]\n", "not a block list"),
    ("when:\n  - pathological: x\n    path:\n      - a\nsteps:\n  - name: s\n", None),
    ("when:\n  - path:\n      - a\nsteps:\n  s:\n    image: x\n", "not a list item"),
    ("when:\n  - path:\n      - a\nsteps:\n  - image: x\n    name: s\n", "must begin with its name"),
    ("when:\n  - path:\n      - a\nsteps:\n  - name:\n", "must begin with its name"),
    ("when:\n  - path:\n      - a\nsteps:\n  - name: 'q s'\n", "not a plain word"),
    ("when:\n  - path:\n      - a\nsteps:\n  - name: s\n  - name: s\n", "used twice"),
    ("when:\n  - path:\n\t  - a\nsteps:\n  - name: s\n", "a tab"),
])
def test_any_other_shape_is_refused(text: str, said: str | None) -> None:
    if said is None:   # a key that only begins like ``path`` is no path list
        assert pathflow.read(text).paths == ("a",)
        return
    with pytest.raises(pathflow.Unreadable, match=said):
        pathflow.read(text)
