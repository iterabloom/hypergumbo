# SPDX-License-Identifier: AGPL-3.0-or-later
"""``install-backend`` and the backends' rows of ``add-extras`` / ``remove-extras``."""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core import backend_consent, backend_install, backend_presence, c_compiler, cli

OTHERS = "grammars,gitleaks,embeddings"


class Installer:
    """Stands in for ``install_backend``: what is here, and what happens when asked for more."""

    def __init__(self, monkeypatch) -> None:
        self.here: "set[str]" = set()
        self.asked: "list[str]" = []
        self.refuse: "dict[str, Exception]" = {}
        monkeypatch.setattr(backend_presence, "is_backend_installed", lambda name, repo_root=None: name in self.here)
        monkeypatch.setattr(backend_install, "install_backend", self.install)

    def install(self, name: str, say) -> None:
        self.asked.append(name)
        say(f"fetching {name}")
        if name in self.refuse:
            raise self.refuse[name]
        self.here.add(name)


@pytest.fixture()
def installer(monkeypatch) -> Installer:
    monkeypatch.setattr(c_compiler, "has_c_compiler", lambda which=None: True)
    monkeypatch.setattr(c_compiler, "install_command", lambda: "sudo apt-get install build-essential")
    return Installer(monkeypatch)


def terminal(monkeypatch, *typed: str) -> None:
    lines = list(typed)
    monkeypatch.setattr(backend_consent, "_at_a_terminal", lambda: True)
    monkeypatch.setattr("sys.stdin.readline", lambda: lines.pop(0), raising=False)


def test_it_installs_what_is_named_once_and_says_what_changes(installer: Installer, capsys) -> None:
    installer.here.add("scip-typescript")
    assert cli.main(["install-backend", "scip-python", "scip-typescript", "scip-java", "scip-python"]) == 0
    assert installer.asked == ["scip-python", "scip-java"]
    out = capsys.readouterr().out
    assert "scip-python can download up to about 90 MB and use 330 MB of disk" in out and "fetching scip-python" in out
    assert "scip-python: installed. Python will be analysed with it from now on." in out
    assert "scip-typescript: already installed" in out
    assert "once you say yes: it runs their code" in out
    assert cli.main(["install-backend", "--quiet", "rust-analyzer"]) == 0
    assert capsys.readouterr().out.startswith("rust-analyzer: installed.")


def test_scip_go_is_installed_and_used_without_asking(installer: Installer, capsys) -> None:
    assert cli.main(["install-backend", "scip-go"]) == 0
    assert installer.asked == ["scip-go"]
    out = capsys.readouterr().out
    assert "scip-go can download up to about 125 MB and use 360 MB of disk" in out
    assert "scip-go: installed. Go will be analysed with it from now on." in out


def test_check_installs_nothing(installer: Installer, capsys) -> None:
    installer.here.add("scip-java")
    assert cli.main(["install-backend", "--check", "scip-java"]) == 0
    assert cli.main(["install-backend", "--check", "scip-java", "scip-python"]) == 1
    assert installer.asked == [] and "scip-python: ✗ not installed" in capsys.readouterr().out


def test_one_that_fails_does_not_stop_the_next(installer: Installer, capsys) -> None:
    installer.refuse = {"scip-java": backend_install.CannotInstall("needs a JDK"),
                        "scip-python": backend_install.InstallFailed("not the file")}
    assert cli.main(["install-backend", "scip-java", "scip-python", "scip-typescript"]) == 1
    captured = capsys.readouterr()
    assert "error: scip-java: needs a JDK" in captured.err and "coursier bootstrap" in captured.err
    assert "error: scip-python: not the file" in captured.err
    assert "scip-typescript: installed" in captured.out


def test_an_unknown_name_is_a_usage_error(capsys) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli.main(["install-backend", "gopls"])
    assert stopped.value.code == 2


def test_without_a_c_compiler_rust_is_asked_about_first(installer: Installer, monkeypatch, capsys) -> None:
    found = iter([False, False, True])
    monkeypatch.setattr(c_compiler, "has_c_compiler", lambda which=None: next(found))
    terminal(monkeypatch, "what\n", "y\n", "y\n")
    assert cli.main(["install-backend", "rust-analyzer"]) == 0
    err = capsys.readouterr().err
    assert "  sudo apt-get install build-essential" in err and "needs your password" in err
    assert "Still no C compiler" in err
    assert installer.asked == ["rust-analyzer"]


@pytest.mark.parametrize("typed", ["n\n", "\n"])
def test_no_skips_rust_and_installs_the_rest(installer: Installer, monkeypatch, capsys, typed: str) -> None:
    monkeypatch.setattr(c_compiler, "has_c_compiler", lambda which=None: False)
    terminal(monkeypatch, typed)
    assert cli.main(["install-backend", "rust-analyzer", "scip-python"]) == 0
    assert installer.asked == ["scip-python"] and "rust-analyzer: skipped" in capsys.readouterr().out
    terminal(monkeypatch, typed)
    assert cli.main(["add-extras", "--skip", OTHERS + ",scip-java,scip-typescript,scip-go"]) == 0
    assert "skipped       rust-analyzer    no C compiler" in capsys.readouterr().out


@pytest.mark.parametrize("at_a_terminal", [False, True])
def test_with_nobody_to_ask_it_stops_before_anything_is_installed(
    installer: Installer, monkeypatch, capsys, at_a_terminal: bool,
) -> None:
    monkeypatch.setattr(c_compiler, "has_c_compiler", lambda which=None: False)
    terminal(monkeypatch, "", "")  # a closed terminal is not an answer
    monkeypatch.setattr(backend_consent, "_at_a_terminal", lambda: at_a_terminal)
    assert cli.main(["add-extras", "--skip", OTHERS]) == 2
    assert "--skip rust-analyzer" in capsys.readouterr().err
    assert cli.main(["install-backend", "scip-python", "rust-analyzer"]) == 2
    assert installer.asked == []


def test_add_extras_tells_skipped_from_failed(installer: Installer, capsys) -> None:
    installer.here.add("scip-typescript")
    installer.refuse = {"scip-java": backend_install.CannotInstall("needs a JDK, 17 or newer")}
    assert cli.main(["add-extras", "--skip", OTHERS]) == 0, "not having Java is no failure"
    out = capsys.readouterr().out
    assert "installed     scip-python" in out and "already here  scip-typescript" in out
    assert "skipped       scip-java        needs a JDK, 17 or newer" in out
    assert "hypergumbo install-backend NAME" in out
    installer.refuse = {"scip-java": backend_install.InstallFailed("not the file this version expects")}
    assert cli.main(["add-extras", "--quiet", "--skip", OTHERS]) == 1
    assert "not the file this version expects" in capsys.readouterr().err


def test_remove_extras_leaves_what_the_user_installed(installer: Installer, monkeypatch, capsys) -> None:
    installer.here |= {"scip-python", "scip-java", "rust-analyzer"}
    removed: list = []
    monkeypatch.setattr(backend_install, "remove_backend", lambda name: removed.append(name) or name == "scip-python")
    monkeypatch.setattr(cli, "uninstall_rust_analyzer", lambda quiet: removed.append("rustup") or True)
    assert cli.main(["remove-extras", "--skip", OTHERS]) == 0
    assert removed == ["scip-python", "scip-java", "rust-analyzer", "rustup"]
    assert "scip-java was not installed by hypergumbo, so it stays." in capsys.readouterr().out


def test_a_copy_inside_the_repository_is_named_and_not_used(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(backend_presence, "is_backend_installed", lambda name, repo_root=None: False)
    monkeypatch.setattr("hypergumbo_core.tool_path.found_only_inside", lambda *a, **k: "'scip-python' is inside it")
    with pytest.raises(SystemExit) as stopped:
        cli._ensure_backend_or_exit("scip-python", tmp_path)
    assert stopped.value.code == 2
    assert "'scip-python' is inside it. Put a directory outside the repository" in capsys.readouterr().err
