# SPDX-License-Identifier: AGPL-3.0-or-later
"""What an evidence record takes from the repository it is about.

``SECURITY.md`` and the README say that ``social evidence dead-code REPO``
puts counts, and which of the assertion's own conditions REPO meets, into the
record it may send, and no file name, path, symbol name or source text of
REPO. That sentence is a claim about every disclosure level, so it is held
here through the command, on repositories built to differ in exactly what the
sentence says cannot matter:

- two repositories with different directory names, file names, symbol names,
  project names and file contents, and the same counts, give byte-identical
  records at every level;
- a marker planted in all of those appears in no record;
- a repository with a different count gives a different record wherever the
  level carries counts, so the comparison is able to see a difference.

The child run is stood in for by a function that reports one candidate per
Python file, named after the file and a symbol in it, as ``dead-code-maybe``
does: the candidates the command receives carry the marker, and the test
asserts that first. The repository facts (``experiment.repo_facts``) are read
for real.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_social import cli, experiment
from hypergumbo_social.evidence import DISCLOSURE

from social_helpers import clean_scan, sample_overlay

FLAGS = ("--true-findings-lost", "0", "--reviewed", "1", "--adjudication", "human",
         "--detail", "read each one", "--conclusion", "supports", "--yes")


def _repo(root: Path, marker: str, files: int) -> Path:
    """A Python project every one of whose names and contents holds ``marker``."""
    repo = root / f"checkout_{marker}"
    package = repo / f"pkg_{marker}"
    package.mkdir(parents=True)
    (repo / "pyproject.toml").write_text(
        f'[project]\nname = "proj-{marker}"\nversion = "0.1"\ndependencies = ["flask"]\n')
    (package / "__init__.py").write_text("import flask\n")
    for n in range(files):
        (package / f"mod{n}_{marker}.py").write_text(
            f'"""{marker} module {n}."""\n\n\ndef helper{n}_{marker}():\n'
            f'    return "{marker}"\n')
    return repo


def _candidates(repo: Path) -> list[dict[str, str]]:
    return [{"id": f"python:{p.relative_to(repo)}:1-2:{p.stem}:function",
             "path": str(p.relative_to(repo)), "name": f"helper_{p.stem}"}
            for p in sorted(repo.rglob("mod*.py"))]


@pytest.fixture
def subject(xdg, tmp_path, capsys, monkeypatch) -> str:
    """One stored assertion, and a child run that reports the repository's own
    files: all of them without the assertion, all but one with it."""
    monkeypatch.setattr("hypergumbo_social.secret_scan.gitleaks_scan", clean_scan)
    calls: dict[Path, int] = {}

    def runner(repo: Path, config: Path, seeds: str) -> list[dict[str, str]]:
        calls[repo] = calls.get(repo, 0) + 1
        found = _candidates(repo)
        return found if calls[repo] % 2 else found[1:]

    monkeypatch.setattr(experiment, "run_dead_code", runner)
    assert cli.main(["init"]) == 0
    src = tmp_path / "subject.yaml"
    src.write_text(sample_overlay("frameworks"))
    assert cli.main(["publish", str(src), "--family", "frameworks", "--applies-to",
                     "convention:python", "--to-dir", str(tmp_path / "m"), "--yes"]) == 0
    out = capsys.readouterr().out
    return next(x.split()[1] for x in out.splitlines() if x.startswith("assertion "))


def _record(tmp_path: Path, capsys, subject: str, repo: Path, level: str) -> tuple[bytes, str]:
    """(the record file the command wrote, what it printed)."""
    extra: tuple[str, ...] = ()
    if level == "full":
        extra = ("--repository-url", "https://example.org/r", "--commit", "abc123",
                 "--confirm-full")
    if level == "sanitized":
        made_up = tmp_path / "reproduction.py"
        made_up.write_text("def f():\n    pass\n")
        extra = ("--reproduction", str(made_up))
    out_dir = tmp_path / f"out_{repo.name}_{level}"
    code = cli.main(["evidence", "dead-code", str(repo), "--assertion", subject,
                     "--disclosure", level, *extra, "--to-dir", str(out_dir), *FLAGS])
    printed = capsys.readouterr()
    assert code == 0, printed.err
    (path,) = (out_dir / "evidence").rglob("*.json")
    return path.read_bytes(), printed.out


@pytest.mark.parametrize("level", list(DISCLOSURE))
def test_names_and_contents_of_the_repository_change_nothing_in_the_record(
        tmp_path, capsys, subject, level):
    one = _repo(tmp_path, "MARKERAAA", files=4)
    two = _repo(tmp_path, "MARKERBBB", files=4)
    record_one, printed_one = _record(tmp_path, capsys, subject, one, level)
    record_two, _ = _record(tmp_path, capsys, subject, two, level)
    # Reach: the candidates the command was handed did carry the marker (it
    # lists them on the terminal), so its absence below is the record's doing.
    assert "removed  pkg_MARKERAAA/mod0_MARKERAAA.py:helper_mod0_MARKERAAA" in printed_one
    assert b"MARKER" not in record_one and b"MARKER" not in record_two
    assert record_one == record_two


@pytest.mark.parametrize("level", list(DISCLOSURE))
def test_a_different_count_changes_the_record_where_the_level_carries_counts(
        tmp_path, capsys, subject, level):
    """The control: the comparison above can tell two records apart. Four files
    against forty differ at every level that carries counts, rounded or exact;
    ``minimal`` carries none and stays identical."""
    few, _ = _record(tmp_path, capsys, subject, _repo(tmp_path, "MARKERAAA", files=4), level)
    many, _ = _record(tmp_path, capsys, subject, _repo(tmp_path, "MARKERCCC", files=40), level)
    assert (few != many) is (DISCLOSURE[level][0] is not None)
    assert b"MARKER" not in many
