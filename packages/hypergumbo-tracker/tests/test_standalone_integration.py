# SPDX-License-Identifier: MPL-2.0
"""A fresh repository adopts the tracker with nothing from hypergumbo in it.

End to end through the CLI entry point (``htrac`` is ``cli:main``): ``init``,
``setup``, ``add``, ``list``, ``show``, ``ready``, ``count-todos`` in a new
git repository, as a human user ``alice``, with no network and no per-user
state outside ``tmp_path`` (``HOME``, every ``XDG_*`` directory, and the
journal, whose override variable is removed so the default location is the
one exercised).

Two modes, because they load the config by different paths:

* ``in_repo`` — no host-protected root (the module's root points at a
  directory that does not exist): the config is the one setup generates from
  the built-in defaults.
* ``protected`` — a host-protected root holding this repository's config, so
  the in-repo files are ignored by the loader. That config offers fewer
  statuses than the built-in one (no ``in_progress``, no
  ``needs_human_review``), so the AGENTS.md check below has something to
  catch.

What is checked, after asserting each expected file exists (so the audit
cannot pass on an empty directory): every file the commands wrote into the
repository, and everything they printed, names none of hypergumbo's own
paths and hosts (``hypergumbo_lab_notebook``, ``codeberg``, ``iterabloom``,
``scripts/tracker``; no wrapper scripts are installed, as the built-in
config asks); per-user state lands under the XDG state directory; and the
AGENTS.md block names, as a status, only statuses the config defines.
"""

from __future__ import annotations

import copy
import os
import pwd
import re
import subprocess
from pathlib import Path

import pytest
import yaml

import hypergumbo_tracker
from hypergumbo_tracker import protected_config
from hypergumbo_tracker.cli import main
from hypergumbo_tracker.models import _DEFAULT_CONFIG_RAW

_BANNED = ("hypergumbo_lab_notebook", "codeberg", "iterabloom", "scripts/tracker")

_INSTALL_DIR = Path(hypergumbo_tracker.__file__).resolve().parent


def _without_install_paths(text: str) -> str:
    """The text with every absolute path that is the installed package's
    directory or one of its ancestors cut out. Setup names where the tracker
    is installed (its group/other-writable warning), and that path is the
    checkout's, which may hold any word (CI checks out under
    ``github.com/iterabloom/``): a banned word counts only outside it."""
    ancestors = {str(_INSTALL_DIR), *(str(p) for p in _INSTALL_DIR.parents)}
    return re.sub(
        r"/[^\s'\"]+",
        lambda m: "<install>" if m.group(0).rstrip("/") in ancestors else m.group(0),
        text,
    )

#: The statuses of the host-protected config used in ``protected`` mode.
_PROTECTED_STATUSES = ["todo_hard", "todo_soft", "done", "wont_do", "deleted"]


class _Alice:
    """The account running the test, named ``alice``: the files it creates are
    its own, as a human adopter's are."""

    pw_name = "alice"
    pw_uid = os.getuid()
    pw_gid = os.getgid()
    pw_gecos = ""
    pw_dir = "/nonexistent"
    pw_shell = "/bin/sh"


def _protected_config() -> dict[str, object]:
    raw = copy.deepcopy(_DEFAULT_CONFIG_RAW)
    raw["statuses"] = list(_PROTECTED_STATUSES)
    return raw


@pytest.fixture(params=["in_repo", "protected"])
def adopter(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> tuple[str, Path]:
    """(mode, repo): a fresh git repository, cwd, alice, every home in tmp."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for name in ("STATE", "CONFIG", "CACHE", "DATA"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / "xdg" / name.lower()))
    monkeypatch.delenv("HYPERGUMBO_TRACKER_JOURNAL_ROOT", raising=False)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(pwd, "getpwuid", lambda _uid: _Alice())

    repo = (tmp_path / "adopter").resolve()
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S607
    monkeypatch.chdir(repo)

    etc = tmp_path / "etc" / "hypergumbo-tracker"
    if request.param == "protected":
        target = etc / protected_config.legible_repo_id(repo)
        target.mkdir(parents=True)
        (target / "config.yaml").write_text(yaml.safe_dump(_protected_config()))
    monkeypatch.setattr(protected_config, "PROTECTED_ROOT", etc)
    return request.param, repo


def _htrac(argv: list[str], capsys: pytest.CaptureFixture[str]) -> str:
    """Run the entry point; return stdout + stderr; fail on a non-zero exit."""
    with pytest.raises(SystemExit) as exc:
        main(argv)
    out, err = capsys.readouterr()
    assert exc.value.code in (0, None), f"{argv}: exit {exc.value.code}\n{out}{err}"
    return out + err


def _subcommands() -> set[str]:
    """The names of ``htrac``'s subcommands."""
    import argparse

    from hypergumbo_tracker.cli import _build_parser

    actions = _build_parser()._subparsers._group_actions  # type: ignore[union-attr]
    return {
        name for action in actions
        if isinstance(action, argparse._SubParsersAction)
        for name in action.choices
    }


def _block_statuses(agents_md: str, *, kinds: set[str]) -> set[str]:
    """The words the AGENTS.md text uses as statuses, whatever they are.

    Every lone word in backticks (a status in a list, as in "(`done`,
    `wont_do`)", or a heading such as "**`x` status:**") and every word after
    ``--status``, less the words that are something else: a subcommand
    (`ready`, `list`, `discuss`) or one of the config's kinds. Nothing here
    names a status, so a status word no config has used is still read.
    """
    words = set(re.findall(r"`([a-z][a-z0-9_]*)`", agents_md))
    words |= set(re.findall(r"--status\s+([a-z][a-z0-9_]*)\b", agents_md))
    return words - _subcommands() - kinds


def test_the_status_check_sees_a_status_it_was_not_told_about() -> None:
    """A status word no config has used (``wontfix``) is still caught: the
    check reads the block's status words, it does not look for known ones."""
    block = (
        "**Resolution Rationale:** a resolved state (`done`, `wontfix`).\n"
        "htrac update INV-foo --status shipped\n"
        "**`parked` status:** for later.\n"
        "Use `htrac ready` (not `list`); `ready` filters. `work_item` items.\n"
    )
    assert _block_statuses(block, kinds={"work_item"}) == {
        "done", "wontfix", "shipped", "parked",
    }


def test_fresh_repository_adopts_the_tracker(
    adopter: tuple[str, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    mode, repo = adopter
    printed = [_htrac(["init"], capsys)]
    printed.append(_htrac(["setup"], capsys))
    added = _htrac(["add", "--kind", "work_item", "--title", "First item"], capsys)
    printed.append(added)
    match = re.search(r"\bWI-[a-z-]+\b", added)
    assert match, added
    item_id = match.group(0)
    for argv in (["list"], ["show", item_id], ["ready"]):
        out = _htrac(argv, capsys)
        assert item_id in out or "First item" in out, (argv, out)
        printed.append(out)
    count = _htrac(["count-todos"], capsys)
    assert count.split()[0] == "1", count
    printed.append(count)

    # Reach: the files an adopter gets, before auditing their content.
    agent = repo / ".agent"
    for directory in (
        agent / "tracker" / ".ops",
        agent / "tracker-workspace" / ".ops",
        agent / "tracker-workspace" / "stealth",
    ):
        assert directory.is_dir(), directory
    expected = [
        repo / "AGENTS.md",
        agent / "tracker" / "config.yaml.template",
        agent / "tracker" / ".gitignore",
        agent / "tracker" / ".ops" / ".gitattributes",
    ]
    for path in expected:
        assert path.is_file(), path
    ops = list((agent / "tracker-workspace" / ".ops").glob(".WI-*.ops")) + list(
        (agent / "tracker" / ".ops").glob(".WI-*.ops")
    )
    assert len(ops) == 1, ops
    assert not (repo / "scripts").exists()

    written = [
        p for p in repo.rglob("*")
        if p.is_file() and ".git" not in p.relative_to(repo).parts[:1]
    ]
    assert set(expected) | set(ops) <= set(written)
    for path in written:
        text = _without_install_paths(path.read_text(errors="replace"))
        for word in _BANNED:
            assert word not in text, f"{path.relative_to(repo)} names {word!r}"
    output = _without_install_paths("".join(printed))
    for word in _BANNED:
        assert word not in output, f"the commands printed {word!r}"

    # Per-user state: the journal under XDG state, nothing in the old place.
    journal = tmp_path / "xdg" / "state" / "hypergumbo-tracker" / "journal"
    assert [p.name for p in journal.rglob("*.ops") if p.is_file()] == [ops[0].name]
    assert not (tmp_path / "home" / "hypergumbo_lab_notebook").exists()

    # The AGENTS.md block names only statuses this config defines.
    statuses = set(
        _PROTECTED_STATUSES if mode == "protected"
        else _DEFAULT_CONFIG_RAW["statuses"]
    )
    agents_md = (repo / "AGENTS.md").read_text()
    assert "`htrac ready`" in agents_md
    kinds = set(_DEFAULT_CONFIG_RAW["kinds"])
    named = _block_statuses(agents_md, kinds=kinds)
    assert "done" in named  # reach: the block names statuses at all
    assert named <= statuses, named - statuses

    # .git/config: the one tracker entry is the textconv driver, run by the
    # package's own command.
    git_config = subprocess.run(
        ["git", "config", "--file", str(repo / ".git" / "config"), "--list"],  # noqa: S607
        check=True, capture_output=True, text=True,
    ).stdout.splitlines()
    assert git_config, "reach: .git/config lists nothing"
    tracker_entries = [
        line for line in git_config
        if "tracker" in line.lower() or "htrac" in line.lower()
    ]
    assert tracker_entries == ["diff.tracker.textconv=hypergumbo-tracker textconv"]
    for word in _BANNED:
        assert not any(word in line for line in git_config), word


def test_only_the_install_path_is_cut_from_the_leak_check() -> None:
    parent = _INSTALL_DIR.parent
    said = f"{parent} is group/other-writable; see github.com/iterabloom/x"
    cut = _without_install_paths(said)
    assert str(parent) not in cut and cut.startswith("<install> is group")
    assert "iterabloom/x" in cut  # a word outside the install path still counts
    planted = "/srv/iterabloom/elsewhere is group/other-writable"
    assert _without_install_paths(planted) == planted


_README = Path(__file__).resolve().parents[1] / "README.md"


def _quickstart_commands() -> list[list[str]]:
    """The ``htrac`` lines of the README's Quickstart code block, comments cut."""
    import shlex

    text = _README.read_text()
    section = text.split("## Quickstart", 1)[1].split("\n## ", 1)[0]
    block = section.split("```bash\n", 1)[1].split("```", 1)[0]
    return [
        shlex.split(line, comments=True)[1:]
        for line in block.splitlines()
        if line.startswith("htrac ")
    ]


def test_the_readme_quickstart_runs_verbatim(
    adopter: tuple[str, Path], capsys: pytest.CaptureFixture[str],
) -> None:
    """Every ``htrac`` command of the Quickstart, in order, but the TUI."""
    commands = _quickstart_commands()
    assert [c[0] for c in commands] == ["init", "setup", "add", "ready", "tui"]
    for argv in commands:
        if argv[0] != "tui":
            _htrac(argv, capsys)


def _config_keys(raw: dict[str, object], prefix: str = "") -> set[str]:
    keys = set()
    for key, value in raw.items():
        if isinstance(value, dict) and key in ("stop_hook", "precedence_gate",
                                                "actor_resolution", "setup",
                                                "paths", "sync", "signing"):
            keys |= _config_keys(value, f"{prefix}{key}.")
        else:
            keys.add(f"{prefix}{key}")
    return keys


def test_the_readme_documents_every_config_key() -> None:
    """Each key of the built-in config, and the two with no built-in value,
    has a row in the README's key table."""
    keys = _config_keys(_DEFAULT_CONFIG_RAW) | {"paths.guidance_dir", "stop_hook.scope"}
    assert "sync.branch" in keys and "stop_hook.precedence_gate.enabled" in keys
    text = _README.read_text()
    missing = sorted(k for k in keys if f"| `{k}` |" not in text)
    assert missing == []
