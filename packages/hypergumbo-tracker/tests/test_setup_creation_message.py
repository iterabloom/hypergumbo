# SPDX-License-Identifier: MPL-2.0
"""``htrac setup`` says it is creating the tracker only once it will.

Run by an agent at a terminal, setup first asks whether to continue as the
agent; answering no creates nothing, so it must not have said it was
creating the tracker. The line comes after that answer, once setup is
committed to creating it.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_tracker.cli import main

_CREATING = "creating the tracker in"


def _setup_as_agent(
    repo: Path, answer: str, capsys: pytest.CaptureFixture[str],
) -> tuple[int, str]:
    with (
        patch("hypergumbo_tracker.cli.Path.cwd", return_value=repo),
        patch("hypergumbo_tracker.cli.resolve_actor",
              return_value=("agent", "x_agent")),
        patch("hypergumbo_tracker.setup.resolve_actor",
              return_value=("agent", "x_agent")),
        patch("sys.stdin.isatty", return_value=True),
        patch("builtins.input", return_value=answer),
        pytest.raises(SystemExit) as exc,
    ):
        main(["setup"])
    out, err = capsys.readouterr()
    return int(exc.value.code or 0), out + err


def test_declining_creates_nothing_and_does_not_say_it_would(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "fresh"
    repo.mkdir()
    _code, printed = _setup_as_agent(repo, "n", capsys)
    assert not (repo / ".agent").exists()
    assert "detected as agent" in printed  # the question was asked
    assert _CREATING not in printed


def test_continuing_says_it_creates_the_tracker_after_the_answer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    repo = tmp_path / "fresh"
    repo.mkdir()
    _code, printed = _setup_as_agent(repo, "y", capsys)
    assert (repo / ".agent" / "tracker" / ".ops").is_dir()
    assert printed.count(_CREATING) == 1
    assert printed.index("detected as agent") < printed.index(_CREATING)
