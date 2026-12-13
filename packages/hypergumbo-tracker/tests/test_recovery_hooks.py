# SPDX-License-Identifier: MPL-2.0
"""``htrac setup`` says whether journalled ops are restored automatically.

Setup writes the recovery hooks only when the config's
``setup.install_recovery_hooks`` is true (owner ruling D4: opt-in), so by
default a standalone repository has no automatic recovery: setup says so in a
line of its own and names ``htrac reconcile``, and where the journal is.
Hypergumbo's checkout, whose ``.githooks`` run ``htrac git-hook``, is reported
as installed. With the opt-in, setup writes both hooks into the git directory,
never over a hook it did not write and never into a shared hooks directory,
and a ``git reset --hard`` or ``git checkout -f`` in that repository is
followed by the pending ops coming back.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from helpers import make_test_config, make_test_config_dict
from hypergumbo_tracker import journal
from hypergumbo_tracker.cli import main
from hypergumbo_tracker.setup import (
    RECOVERY_HOOK_MARKER,
    _check_recovery_hooks,
    _installed_htrac,
    _recovery_hook_script,
)

_NOT_INSTALLED = (
    "Automatic recovery: not installed; run `htrac reconcile` after "
    "git reset --hard, git checkout, git clean or git stash"
)


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)  # noqa: S607
    return repo


def test_no_repo_is_skipped() -> None:
    assert _check_recovery_hooks(None, make_test_config()).status == "ok"


def test_without_hooks_says_not_installed_and_where_the_journal_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(journal.JOURNAL_ROOT_ENV)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    repo = _repo(tmp_path)
    result = _check_recovery_hooks(repo, make_test_config(state_dir="xdg"))
    assert result.status == "warn"
    assert result.message == _NOT_INSTALLED
    journal_dir = (
        tmp_path / "state" / "hypergumbo-tracker" / "journal"
        / journal._repo_id(repo.resolve())
    )
    assert f"journal at {journal_dir}" in result.details[0]


@pytest.mark.parametrize(
    "where, name, body",
    [
        (".githooks", "reference-transaction", "./scripts/tracker recover >/dev/null"),
        (".githooks", "post-checkout", "htrac recover || true"),
        (".git/hooks", "post-checkout", "exec htrac recover"),
    ],
)
def test_a_hook_running_recover_counts_as_installed(
    where: str, name: str, body: str, tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    if where == ".githooks":
        _git_config(repo, "core.hooksPath", ".githooks")
    hook = repo / where / name
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(f"#!/bin/sh\n{body}\n")
    result = _check_recovery_hooks(repo, make_test_config())
    assert result.status == "ok"
    assert result.message == f"Automatic recovery: installed ({where}/{name})"
    assert any("git clean or git stash" in d for d in result.details)


def test_without_the_opt_in_it_names_the_config_key(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    result = _check_recovery_hooks(repo, make_test_config())
    assert any("setup.install_recovery_hooks: true" in d for d in result.details)
    assert not (repo / ".git" / "hooks" / "post-checkout").exists()


def test_a_hook_that_does_not_recover_does_not_count(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _git_config(repo, "core.hooksPath", ".githooks")
    (repo / ".githooks").mkdir()
    (repo / ".githooks" / "post-checkout").write_text("#!/bin/sh\necho hi\n")
    assert _check_recovery_hooks(repo, make_test_config()).message == _NOT_INSTALLED


def test_setup_prints_the_line_in_a_fresh_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_human_uid: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo = _repo(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(repo)
    with pytest.raises(SystemExit):
        main(["setup"])
    lines = capsys.readouterr().out.splitlines()
    assert sum(_NOT_INSTALLED in line for line in lines) == 1


def test_hypergumbo_s_own_hooks_count_as_installed(tmp_path: Path) -> None:
    """The hooks hypergumbo's checkout ships are recognised (copied, not run)."""
    hypergumbo = Path(__file__).resolve().parents[3]
    repo = _repo(tmp_path)
    _git_config(repo, "core.hooksPath", ".githooks")  # as setup check 19b sets it
    (repo / ".githooks").mkdir()
    for name in ("reference-transaction", "post-checkout"):
        (repo / ".githooks" / name).write_text(
            (hypergumbo / ".githooks" / name).read_text()
        )
    result = _check_recovery_hooks(repo, make_test_config())
    assert result.message == (
        "Automatic recovery: installed "
        "(.githooks/reference-transaction, .githooks/post-checkout)"
    )


def _git_config(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), "config", *args], check=True)  # noqa: S607


def test_a_hook_outside_core_hookspath_does_not_count(tmp_path: Path) -> None:
    """git runs hooks only from core.hooksPath when it is set: a recover hook
    left in .git/hooks is never run (the review's repro, hooksPath=.husky)."""
    repo = _repo(tmp_path)
    _git_config(repo, "core.hooksPath", ".husky")
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh\nhtrac recover\n")
    assert _check_recovery_hooks(repo, make_test_config()).message == _NOT_INSTALLED


def test_a_hook_in_core_hookspath_counts(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _git_config(repo, "core.hooksPath", ".husky")
    (repo / ".husky").mkdir()
    (repo / ".husky" / "post-checkout").write_text("#!/bin/sh\nhtrac recover\n")
    (repo / ".githooks").mkdir()
    (repo / ".githooks" / "reference-transaction").write_text("htrac recover\n")
    result = _check_recovery_hooks(repo, make_test_config())
    assert result.message == "Automatic recovery: installed (.husky/post-checkout)"


def test_githooks_without_hookspath_does_not_count(tmp_path: Path) -> None:
    """``.githooks/`` is only a directory until core.hooksPath names it."""
    repo = _repo(tmp_path)
    (repo / ".githooks").mkdir()
    (repo / ".githooks" / "post-checkout").write_text("htrac recover\n")
    assert _check_recovery_hooks(repo, make_test_config()).message == _NOT_INSTALLED


def test_an_absolute_core_hookspath_is_named_absolute(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    hooks = tmp_path / "shared-hooks"
    hooks.mkdir()
    (hooks / "post-checkout").write_text("#!/bin/sh\nhtrac recover\n")
    _git_config(repo, "core.hooksPath", str(hooks))
    result = _check_recovery_hooks(repo, make_test_config())
    assert result.message == f"Automatic recovery: installed ({hooks}/post-checkout)"


def test_hooks_dir_outside_a_repository_is_git_hooks(tmp_path: Path) -> None:
    from hypergumbo_tracker.setup import _hooks_dir

    plain = tmp_path / "plain"
    plain.mkdir()
    assert _hooks_dir(plain) == plain / ".git" / "hooks"


# ---------------------------------------------------------------------------
# setup.install_recovery_hooks: setup writes the hooks
# ---------------------------------------------------------------------------

_BOTH = (
    "Automatic recovery: installed "
    "(.git/hooks/reference-transaction, .git/hooks/post-checkout)"
)


def _opted_in() -> object:
    from hypergumbo_tracker.models import _parse_config_dict

    return _parse_config_dict(
        make_test_config_dict(setup={"install_recovery_hooks": True})
    )


def _hook(repo: Path, name: str) -> Path:
    return repo / ".git" / "hooks" / name


def test_the_opt_in_writes_both_hooks_and_names_them(tmp_path: Path) -> None:
    import os

    repo = _repo(tmp_path)
    result = _check_recovery_hooks(repo, _opted_in())  # type: ignore[arg-type]
    assert result.status == "fixed"
    assert result.message == _BOTH
    for name in ("reference-transaction", "post-checkout"):
        hook = _hook(repo, name)
        assert os.access(hook, os.X_OK)
        assert hook.read_text().splitlines()[1] == RECOVERY_HOOK_MARKER
        assert f"Wrote {hook}" in result.details


def test_a_second_run_writes_nothing(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _check_recovery_hooks(repo, _opted_in())  # type: ignore[arg-type]
    before = _hook(repo, "post-checkout").stat().st_mtime_ns
    result = _check_recovery_hooks(repo, _opted_in())  # type: ignore[arg-type]
    assert result.status == "ok"
    assert result.message == _BOTH
    assert not any(d.startswith("Wrote ") for d in result.details)
    assert _hook(repo, "post-checkout").stat().st_mtime_ns == before


def test_its_own_hook_is_rewritten_when_it_differs(tmp_path: Path) -> None:
    """Another install (a recreated venv), or a lost execute bit."""
    repo = _repo(tmp_path)
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    _hook(repo, "reference-transaction").write_text(
        _recovery_hook_script("reference-transaction", "/gone/htrac")
    )
    _hook(repo, "post-checkout").write_text(
        _recovery_hook_script("post-checkout", _installed_htrac())
    )
    _hook(repo, "post-checkout").chmod(0o644)
    result = _check_recovery_hooks(repo, _opted_in())  # type: ignore[arg-type]
    assert result.status == "fixed"
    assert "/gone/htrac" not in _hook(repo, "reference-transaction").read_text()
    assert f"Wrote {_hook(repo, 'post-checkout')}" in result.details


def test_a_hook_it_did_not_write_is_left_byte_identical(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    foreign = _hook(repo, "post-checkout")
    foreign.parent.mkdir(exist_ok=True)
    body = b"#!/bin/sh\n# the project's own\necho switched\n"
    foreign.write_bytes(body)
    foreign.chmod(0o700)
    result = _check_recovery_hooks(repo, _opted_in())  # type: ignore[arg-type]
    assert foreign.read_bytes() == body
    assert foreign.stat().st_mode & 0o777 == 0o700
    assert result.status == "warn"
    assert result.message == (
        "Automatic recovery: installed (.git/hooks/reference-transaction)"
    )
    assert f"Wrote {_hook(repo, 'reference-transaction')}" in result.details
    assert (
        f"Left {foreign} alone (htrac setup did not write it). To restore ops "
        "from it, add: "
        'htrac git-hook post-checkout "$@" >/dev/null 2>&1 || true'
    ) in result.details


def test_a_foreign_reference_transaction_hook_is_told_about_stdin(
    tmp_path: Path,
) -> None:
    """git hands reference-transaction its refs on stdin, once."""
    repo = _repo(tmp_path)
    foreign = _hook(repo, "reference-transaction")
    foreign.parent.mkdir(exist_ok=True)
    foreign.write_text("#!/bin/sh\ncat >/dev/null\n")
    result = _check_recovery_hooks(repo, _opted_in())  # type: ignore[arg-type]
    assert (
        f"Left {foreign} alone (htrac setup did not write it). To restore ops "
        "from it, add, before anything that reads stdin: "
        'htrac git-hook reference-transaction "$@" >/dev/null 2>&1 || true'
    ) in result.details


def test_a_foreign_hook_that_already_restores_is_not_flagged(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    hook = _hook(repo, "post-checkout")
    hook.parent.mkdir(exist_ok=True)
    hook.write_text('#!/bin/sh\nhtrac git-hook post-checkout "$@"\n')
    result = _check_recovery_hooks(repo, _opted_in())  # type: ignore[arg-type]
    assert result.status == "fixed"
    assert result.message == _BOTH
    assert hook.read_text() == '#!/bin/sh\nhtrac git-hook post-checkout "$@"\n'


def test_an_unreadable_foreign_hook_is_left_alone(tmp_path: Path) -> None:
    """A dangling symlink reads as nothing and is still not ours."""
    repo = _repo(tmp_path)
    hook = _hook(repo, "post-checkout")
    hook.parent.mkdir(exist_ok=True)
    hook.symlink_to(tmp_path / "nowhere")
    result = _check_recovery_hooks(repo, _opted_in())  # type: ignore[arg-type]
    assert hook.is_symlink() and not hook.exists()
    assert any(d.startswith(f"Left {hook} alone") for d in result.details)


def test_a_symlinked_hook_is_never_written_through(tmp_path: Path) -> None:
    """A hook that is a symlink is not ours even when its target carries the
    marker (an older interpreter here, so setup would otherwise rewrite it):
    writing it would rewrite the file it points to, wherever that is."""
    repo = _repo(tmp_path)
    target = tmp_path / "shared-hook"
    target.write_text(_recovery_hook_script("post-checkout", "/old/htrac"))
    before = target.read_text()
    hook = _hook(repo, "post-checkout")
    hook.parent.mkdir(exist_ok=True)
    hook.symlink_to(target)
    result = _check_recovery_hooks(repo, _opted_in())  # type: ignore[arg-type]
    assert hook.is_symlink() and target.read_text() == before
    assert not any(str(hook) in d for d in result.details if d.startswith("Wrote"))


def test_the_post_checkout_hook_returns_before_python_on_a_file_checkout() -> None:
    """A file checkout (flag 0) switches no branch: the hook exits before it
    starts an interpreter, as the reference-transaction hook does for states
    other than committed."""
    script = _recovery_hook_script("post-checkout", _installed_htrac())
    guard = '[ "$3" = 1 ] || exit 0'
    assert guard in script
    assert script.index(guard) < script.index("git-hook")


def test_the_hook_names_the_installed_command_or_falls_back_to_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scripts directory of the running install first, then the user
    scheme's; with neither, the hook only looks for ``htrac`` on PATH."""
    import sysconfig

    found = _installed_htrac()
    assert found is not None and Path(found).name == "htrac"
    assert f"cmd={found}" in _recovery_hook_script("post-checkout", found)
    monkeypatch.setattr(sysconfig, "get_path", lambda *a, **k: str(tmp_path))
    assert _installed_htrac() is None
    bare = _recovery_hook_script("post-checkout", None)
    assert "cmd=" not in bare and "-m " not in bare
    assert 'if command -v htrac >/dev/null 2>&1; then' in bare


def test_a_hooks_path_in_the_working_tree_gets_no_file(tmp_path: Path) -> None:
    """A file there is a project file everyone who clones gets."""
    repo = _repo(tmp_path)
    _git_config(repo, "core.hooksPath", ".githooks")
    result = _check_recovery_hooks(repo, _opted_in())  # type: ignore[arg-type]
    assert not (repo / ".githooks").exists()
    assert result.status == "warn"
    assert result.message == _NOT_INSTALLED
    hooks = repo / ".githooks"
    assert result.details[0].startswith(
        f"core.hooksPath puts git's hooks in {hooks}, outside this repository's "
        "git directory"
    )
    assert (
        f"To restore ops after git drops them, add to {hooks / 'post-checkout'}: "
        'htrac git-hook post-checkout "$@" >/dev/null 2>&1 || true'
    ) in result.details


def test_a_shared_hooks_dir_already_restoring_is_reported_installed(
    tmp_path: Path,
) -> None:
    repo = _repo(tmp_path)
    shared = tmp_path / "global-hooks"
    shared.mkdir()
    (shared / "post-checkout").write_text("htrac git-hook post-checkout\n")
    _git_config(repo, "core.hooksPath", str(shared))
    result = _check_recovery_hooks(repo, _opted_in())  # type: ignore[arg-type]
    assert result.status == "warn"
    assert result.message == f"Automatic recovery: installed ({shared}/post-checkout)"
    assert not (shared / "reference-transaction").exists()
    assert sum(d.startswith("To restore ops") for d in result.details) == 1


# ---------------------------------------------------------------------------
# End to end: setup with the opt-in, then git drops a pending op
# ---------------------------------------------------------------------------


def _git_env() -> dict[str, str]:
    """The environment git runs the installed hook with: this package first."""
    import os

    import hypergumbo_tracker

    src = str(Path(hypergumbo_tracker.__file__).resolve().parents[1])
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        p for p in (src, env.get("PYTHONPATH", "")) if p
    )
    return env


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True,  # noqa: S607
        text=True, env=_git_env(),
    )


@pytest.fixture()
def set_up_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mock_human_uid: None,
) -> tuple[Path, Path, str]:
    """A fresh repository set up with the opt-in, one op committed and a
    second one pending in the same file. Returns (repo, ops file, item id)."""
    import yaml

    from hypergumbo_tracker.store import Store

    repo = _repo(tmp_path)
    _git_config(repo, "user.name", "T")
    _git_config(repo, "user.email", "t@example.com")
    cfg = repo / ".agent" / "tracker" / "config.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(yaml.safe_dump(
        make_test_config_dict(setup={"install_recovery_hooks": True})
    ))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(repo)
    with pytest.raises(SystemExit):
        main(["setup"])
    assert RECOVERY_HOOK_MARKER in _hook(repo, "reference-transaction").read_text()
    assert RECOVERY_HOOK_MARKER in _hook(repo, "post-checkout").read_text()

    store = Store(repo / ".agent" / "tracker-workspace" / ".ops", config=make_test_config())
    item_id = store.add(
        kind="invariant", fields={"statement": "s", "root_cause": "r"}, title="T",
    )
    ops_file = store.ops_dir / f".{item_id}.ops"
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "one op")
    store.discuss(item_id, "pending, not yet committed")
    assert "pending, not yet committed" in ops_file.read_text()
    return repo, ops_file, item_id


def test_reset_hard_is_followed_by_the_pending_op_coming_back(
    set_up_repo: tuple[Path, Path, str],
) -> None:
    repo, ops_file, _ = set_up_repo
    _git(repo, "reset", "--hard", "-q")
    assert "pending, not yet committed" in ops_file.read_text()


def test_a_forced_checkout_is_followed_by_the_pending_op_coming_back(
    set_up_repo: tuple[Path, Path, str],
) -> None:
    repo, ops_file, _ = set_up_repo
    _git(repo, "branch", "other")
    _git(repo, "checkout", "-q", "-f", "other")
    assert "pending, not yet committed" in ops_file.read_text()


def test_setup_reports_the_hooks_it_installed(
    set_up_repo: tuple[Path, Path, str], capsys: pytest.CaptureFixture[str],
) -> None:
    capsys.readouterr()
    with pytest.raises(SystemExit):
        main(["setup"])
    out = capsys.readouterr().out
    assert _BOTH in out


def test_without_the_hooks_reset_hard_loses_the_op(
    set_up_repo: tuple[Path, Path, str],
) -> None:
    """The control: the op comes back above because of the hooks."""
    repo, ops_file, _ = set_up_repo
    for name in ("reference-transaction", "post-checkout"):
        _hook(repo, name).unlink()
    _git(repo, "reset", "--hard", "-q")
    assert "pending, not yet committed" not in ops_file.read_text()


def test_hypergumbo_s_own_hooks_need_nothing_with_the_opt_in(
    tmp_path: Path,
) -> None:
    """core.hooksPath=.githooks is in the working tree, and both hooks there
    already restore: nothing is written and nothing is asked of the reader."""
    hypergumbo = Path(__file__).resolve().parents[3]
    repo = _repo(tmp_path)
    _git_config(repo, "core.hooksPath", ".githooks")
    (repo / ".githooks").mkdir()
    for name in ("reference-transaction", "post-checkout"):
        (repo / ".githooks" / name).write_text(
            (hypergumbo / ".githooks" / name).read_text()
        )
    result = _check_recovery_hooks(repo, _opted_in())  # type: ignore[arg-type]
    assert result.status == "ok"
    assert sorted(p.name for p in (repo / ".githooks").iterdir()) == [
        "post-checkout", "reference-transaction",
    ]
    assert not any("core.hooksPath" in d for d in result.details)


def test_the_hook_never_imports_a_module_from_the_repository(
    set_up_repo: tuple[Path, Path, str], tmp_path: Path,
) -> None:
    """git runs a hook at the top of the working tree. A hook that started
    ``python -m hypergumbo_tracker...`` there would import a
    ``hypergumbo_tracker`` package the repository holds, ahead of the
    installed one: any repository could run its own code on every reset or
    checkout. The hook runs the installed command, whose path is fixed."""
    repo, _ops_file, _item_id = set_up_repo
    marker = tmp_path / "planted-ran"
    planted = repo / "hypergumbo_tracker"
    planted.mkdir()
    code = f"open({str(marker)!r}, 'w').close()\n"
    (planted / "__init__.py").write_text(code)
    (planted / "cli.py").write_text(code)
    _git(repo, "reset", "--hard", "-q")
    _git(repo, "checkout", "-q", "-b", "other")
    _git(repo, "checkout", "-q", "-")
    assert not marker.exists()
