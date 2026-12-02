# SPDX-License-Identifier: AGPL-3.0-or-later
"""A shell reserved word is never a launched program.

``for arg do ... done`` (the POSIX loop over ``"$@"`` with no ``in`` list,
used by every Gradle wrapper) and a ``while``/``do`` split over lines are
recovered by tree-sitter-bash with a ``command_name`` on ``done``, ``do`` or
``while``. ``io-boundaries`` then reported them as ``command_launch``
primitives: spring-petclinic's ``mvnw`` and ``gradlew`` listed ``do``,
``done`` and ``while`` beside ``curl`` and ``tar``. In command position the
shell reads a reserved word as syntax, so no program of that name can run
there unquoted; the launch check refuses the name.
"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

import pytest

from hypergumbo_core.cli import main
from hypergumbo_lang_mainstream.bash import _plausible_command_name

_RESERVED = ("if", "then", "else", "elif", "fi", "do", "done", "case", "esac",
             "while", "until", "for", "in", "select", "function", "!", "{", "}")

_SCRIPT = """\
#!/bin/sh
set -- a b
for arg do
    curl -fsSL "$arg" > /dev/null
done
while
    [ -h "$0" ]
do
    ls -ld "$0"
done
"""


def _launched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> list[str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    wrapper = repo / "gradlew"
    wrapper.write_text(text)
    wrapper.chmod(0o755)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
        main(["io-boundaries", str(repo), "--format", "json"])
    entry = json.loads(buf.getvalue())["boundaries"].get("command_launch")
    return sorted(c["primitive"] for c in entry["chains"]) if entry else []


def test_the_wrapper_loops_launch_only_programs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched = _launched(tmp_path, monkeypatch, _SCRIPT)
    # Reach and control: the real programs inside the loops are launches.
    assert "curl" in launched and "ls" in launched, launched
    assert not set(launched) & set(_RESERVED), launched


@pytest.mark.parametrize("word", _RESERVED)
def test_a_reserved_word_is_not_a_launched_name(word: str) -> None:
    assert _plausible_command_name(word) is False


@pytest.mark.parametrize("name", ["curl", "done.sh", "./do", "doit", "fi2"])
def test_a_name_that_only_resembles_one_is(name: str) -> None:
    assert _plausible_command_name(name) is True
