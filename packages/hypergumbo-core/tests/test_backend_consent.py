# SPDX-License-Identifier: AGPL-3.0-or-later
"""Asking before a backend runs the analysed repository's code.

Every case states who could answer (a terminal or not), what was already said
(flag, environment, a recorded grant) and what the repository holds, and reads
back the decision the run's gates will see: the backend's environment variable.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core import backend_consent
from hypergumbo_core.backend_consent import BackendConsentNeeded, settle_code_running_backends
from hypergumbo_core.backend_trust import read_decision, record_decision

#: Taken before the shared test setup replaces it for each test.
REAL_INSTALLED = backend_consent._installed
RUST, JAVA = "HYPERGUMBO_RUST_ANALYZER", "HYPERGUMBO_SCIP_JAVA"


class Terminal:
    """A person at a terminal: what they are shown, and the lines they will type."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.shown = ""

    def read(self) -> str:
        return self.answers.pop(0)

    def write(self, text: str) -> None:
        self.shown += text


@pytest.fixture()
def environ(tmp_path: Path) -> dict:
    return {"XDG_STATE_HOME": str(tmp_path / "state")}


@pytest.fixture()
def rust_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "rust"
    (repo / "src").mkdir(parents=True)
    (repo / "Cargo.toml").write_text('[package]\nname = "x"\n')
    (repo / "build.rs").write_text("fn main() {}\n")
    (repo / "src" / "main.rs").write_text("fn main() {}\n")
    return repo


@pytest.fixture()
def java_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "java"
    repo.mkdir()
    (repo / "build.gradle").write_text("plugins { id 'java' }\n")
    (repo / "A.java").write_text("class A {}\n")
    return repo


def settle(repo: Path, environ: dict, terminal: "Terminal | None" = None, installed=("rust_analyzer", "scip_java")):
    settle_code_running_backends(
        repo, environ=environ, interactive=terminal is not None,
        read=terminal.read if terminal else None, write=terminal.write if terminal else None,
        installed=lambda backend, _root: backend in installed,
    )


def test_yes_runs_it_this_time_and_records_nothing(java_repo: Path, environ: dict) -> None:
    person = Terminal("y\n")
    settle(java_repo, environ, person)
    assert environ[JAVA] == "1"
    assert read_decision(java_repo, "scip_java", environ=environ) is None
    assert "This repository has a Gradle build, and scip-java is installed." in person.shown
    assert "its scripts, its plugins, and whatever they download" in person.shown


def test_always_is_the_trust_backend_grant_and_is_not_asked_twice(rust_repo: Path, environ: dict) -> None:
    person = Terminal("a\n")
    settle(rust_repo, environ, person)
    assert environ[RUST] == "1"
    assert "This repository has Rust code, and rust-analyzer is installed." in person.shown
    assert "build.rs" in person.shown
    recorded = read_decision(rust_repo, "rust_analyzer", environ=environ)
    assert recorded is not None and recorded.granted
    del environ[RUST]
    settle(rust_repo, environ)  # no terminal: the recorded grant answers


@pytest.mark.parametrize("typed", ["n\n", "\n", "No\n"])
def test_no_is_for_this_run_only(java_repo: Path, environ: dict, typed: str) -> None:
    settle(java_repo, environ, Terminal(typed))
    assert environ[JAVA] == "0"
    assert read_decision(java_repo, "scip_java", environ=environ) is None


def test_never_is_recorded_as_a_refusal(java_repo: Path, environ: dict) -> None:
    settle(java_repo, environ, Terminal("never\n"))
    recorded = read_decision(java_repo, "scip_java", environ=environ)
    assert environ[JAVA] == "0" and recorded is not None and not recorded.recorded_grant
    del environ[JAVA]
    settle(java_repo, environ)  # a recorded refusal is an answer too


def test_an_answer_it_does_not_know_is_asked_again(java_repo: Path, environ: dict) -> None:
    person = Terminal("sure?\n", "y\n")
    settle(java_repo, environ, person)
    assert environ[JAVA] == "1" and person.answers == []
    assert "Type y, a, n or never." in person.shown


def test_with_no_terminal_the_run_stops_and_says_how_to_answer(java_repo: Path, environ: dict) -> None:
    with pytest.raises(BackendConsentNeeded) as stopped:
        settle(java_repo, environ)
    text = str(stopped.value)
    assert "scip-java is installed" in text and "no terminal to ask" in text
    assert text.index("--backend tree-sitter") < text.index("--backend scip-java"), "the safe answer comes first"
    assert JAVA not in environ, "nothing was decided"


def test_a_closed_terminal_is_not_an_answer(java_repo: Path, environ: dict) -> None:
    with pytest.raises(BackendConsentNeeded):
        settle(java_repo, environ, Terminal(""))
    assert JAVA not in environ


def test_both_languages_are_named_in_one_stop(java_repo: Path, environ: dict) -> None:
    (java_repo / "Cargo.toml").write_text("[package]\n")
    (java_repo / "lib.rs").write_text("")
    with pytest.raises(BackendConsentNeeded) as stopped:
        settle(java_repo, environ)
    assert "--backend rust-analyzer" in str(stopped.value) and "--backend scip-java" in str(stopped.value)


@pytest.mark.parametrize("said", ["1", "0"])
def test_the_variable_is_an_answer_in_advance(java_repo: Path, environ: dict, said: str) -> None:
    environ[JAVA] = said
    settle(java_repo, environ)
    assert environ[JAVA] == said


def test_a_changed_build_file_asks_again(java_repo: Path, environ: dict) -> None:
    record_decision(java_repo, "scip_java", True, environ=environ)
    (java_repo / "build.gradle").write_text("plugins { id 'application' }\n")
    with pytest.raises(BackendConsentNeeded):
        settle(java_repo, environ)
    person = Terminal("y\n")
    settle(java_repo, environ, person)
    assert environ[JAVA] == "1"
    assert "You said always, but its build files have changed since." in person.shown


def test_nothing_is_asked_when_nothing_would_run(rust_repo: Path, java_repo: Path, environ: dict, tmp_path: Path) -> None:
    settle(rust_repo, environ, installed=())
    settle(rust_repo, environ, installed=("scip_java",))
    (java_repo / "build.gradle").unlink()
    settle(java_repo, environ)  # Java, but no build at the root for scip-java to run
    (java_repo / "pom.xml").write_text("<project/>")
    (java_repo / "A.java").unlink()
    settle(java_repo, environ)  # a build, but nothing the backend reads
    settle(tmp_path / "absent", environ)
    assert RUST not in environ and JAVA not in environ


def test_a_maven_build_is_called_one(java_repo: Path, environ: dict) -> None:
    (java_repo / "build.gradle").unlink()
    (java_repo / "pom.xml").write_text("<project/>")
    person = Terminal("n\n")
    settle(java_repo, environ, person)
    assert "This repository has a Maven build" in person.shown


def test_by_default_the_terminal_is_stdin_and_stderr(java_repo: Path, environ: dict, monkeypatch, capsys) -> None:
    import io

    class Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    monkeypatch.setattr(backend_consent, "_installed", lambda backend, _root: backend == "scip_java")
    monkeypatch.setattr("sys.stdin", Tty("y\n"))
    err = Tty()
    monkeypatch.setattr("sys.stderr", err)
    settle_code_running_backends(java_repo, environ=environ)
    assert environ[JAVA] == "1" and "Run it?" in err.getvalue()
    del environ[JAVA]
    monkeypatch.setattr("sys.stderr", io.StringIO())  # the question could not be seen
    with pytest.raises(BackendConsentNeeded):
        settle_code_running_backends(java_repo, environ=environ)


def test_installed_means_both_halves(tmp_path: Path, monkeypatch) -> None:
    from hypergumbo_core import rust_analyzer_install, scip_java_install

    for module, package, program in (
        (rust_analyzer_install, "is_rust_analyzer_integration_installed", "is_rust_analyzer_available"),
        (scip_java_install, "is_scip_java_integration_installed", "is_scip_java_available"),
    ):
        backend = "rust_analyzer" if module is rust_analyzer_install else "scip_java"
        for has_package, has_program in ((True, True), (True, False), (False, True)):
            monkeypatch.setattr(module, package, lambda has=has_package: has)
            monkeypatch.setattr(module, program, lambda repo_root=None, has=has_program: has)
            assert REAL_INSTALLED(backend, tmp_path) is (has_package and has_program)


@pytest.mark.parametrize("where, asked", [
    (".", True), ("crate", True), ("tests/crate", False), ("a/b/c/crate", False),
])
def test_rust_is_asked_about_only_where_rust_analyzer_looks(tmp_path: Path, where: str, asked: bool) -> None:
    """It indexes a crate in the directory it is given or one level down. Deeper, a
    yes would run nothing, so "it would run this repository's code" is not true."""
    crate = tmp_path / where
    crate.mkdir(parents=True, exist_ok=True)
    (crate / "Cargo.toml").write_text('[package]\nname = "x"\n')

    def settle() -> None:
        backend_consent.settle_code_running_backends(
            tmp_path, environ={"XDG_STATE_HOME": str(tmp_path / "state")}, interactive=False,
            installed=lambda backend, _root: backend == "rust_analyzer")

    if asked:
        with pytest.raises(backend_consent.BackendConsentNeeded, match="has Rust code"):
            settle()
    else:
        settle()
