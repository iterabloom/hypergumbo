# SPDX-License-Identifier: AGPL-3.0-or-later
"""social evidence dead-code: the before/after runs and the record they make."""

from __future__ import annotations

import json

import pytest

from hypergumbo_social import cli, experiment
from hypergumbo_social.envelope import assertion_sha256, parse
from hypergumbo_social.paths import catalogue_home, store_dir
from hypergumbo_social.pull import channel, find_assertion, installed_name

from .conftest import sample_overlay
from .helpers import clean_scan

CANDIDATES = [{"id": "a", "path": "m.py", "name": "a"}, {"id": "b", "path": "m.py", "name": "b"},
              {"id": "c", "path": "n.py", "name": "c"}]


class FakeRunner:
    """Two candidates change when a pulled file is in the frameworks channel."""

    def __init__(self):
        self.seen = []

    def __call__(self, repo, config, seeds):
        home = config / "hypergumbo"
        files = sorted(p.relative_to(home).as_posix() for p in home.rglob("*") if p.is_file())
        self.seen.append((repo, seeds, files))
        if any(f.startswith("frameworks.d/00-social--") for f in files):
            return [CANDIDATES[0], CANDIDATES[2], {"id": "d", "path": "o.py", "name": "d"}]
        return list(CANDIDATES)


def run(capsys, *argv, ask=lambda prompt: "n"):
    code = cli.main(list(argv), ask=ask)
    out = capsys.readouterr()
    return code, out.out, out.err


@pytest.fixture
def setup(xdg, tmp_path, capsys, monkeypatch):
    """An identity, one published frameworks assertion in the store, a repo."""
    monkeypatch.setattr("hypergumbo_social.secret_scan.gitleaks_scan", clean_scan)
    runner = FakeRunner()
    monkeypatch.setattr(experiment, "run_dead_code", runner)
    monkeypatch.setattr(experiment, "repo_facts",
                        lambda repo: ({"pypi": {"flask"}}, {"python"}))
    run(capsys, "init")
    src = tmp_path / "o.yaml"
    src.write_text(sample_overlay("frameworks"))
    code, out, _ = run(capsys, "publish", str(src), "--family", "frameworks", "--origin", "agent",
                       "--applies-to", "package:pypi:flask", "--applies-to", "runtime:go",
                       "--to-dir", str(tmp_path / "m"), "--yes")
    assert code == 0
    sha = next(x.split()[1] for x in out.splitlines() if x.startswith("assertion "))
    repo = tmp_path / "repo"
    repo.mkdir()
    return runner, sha, repo


def test_find_assertion_by_prefix(setup):
    _runner, sha, _repo = setup
    assert assertion_sha256(find_assertion(store_dir(), sha[:8])) == sha
    for ref, message in (("xyz", "not an assertion hash"), ("0" * 8, "no assertion"),
                         ("abc", "not an assertion hash")):
        with pytest.raises(ValueError, match=message):
            find_assertion(store_dir(), ref)


def test_a_prefix_naming_two_assertions_needs_more_of_the_hash(xdg, monkeypatch):
    fake = {("k1", "ab" * 32): {"n": 1}, ("k2", "ab" * 31 + "cd"): {"n": 2},
            ("k3", "ab" * 32): {"n": 3}}
    monkeypatch.setattr("hypergumbo_social.pull.collect", lambda store, report: fake)
    with pytest.raises(ValueError, match="2 assertions"):
        find_assertion(store_dir(), "abababab")
    assert find_assertion(store_dir(), "ab" * 32) == {"n": 1}


def test_before_after_differs_by_the_one_file(setup, tmp_path):
    runner, sha, repo = setup
    home = catalogue_home()
    user_file = home / "frameworks.d" / "mine.yaml"
    user_file.parent.mkdir(parents=True, exist_ok=True)
    user_file.write_text("id: mine\n")
    subject = find_assertion(store_dir(), sha)
    stale = home / "frameworks.d" / installed_name(subject)
    stale.write_text("an older copy\n")
    (home / "top.toml").write_text("x = 1\n")
    (home / "link").symlink_to(home / "frameworks.d")
    outcome = experiment.before_after(subject, repo, home, channel("frameworks"),
                                      installed_name(subject), "entrypoints", runner=runner)
    (_, _, before), (_, _, after) = runner.seen
    assert "frameworks.d/mine.yaml" in before and "top.toml" in before
    assert not any(f.startswith(("social/", "link/")) for f in before)
    assert not any(f.endswith(installed_name(subject)) for f in before)
    assert set(after) - set(before) == {f"frameworks.d/{installed_name(subject)}"}
    assert outcome.removed == [("b", "m.py:b")] and outcome.added == [("d", "o.py:d")]
    assert stale.read_text() == "an older copy\n"  # the user's home is never written


def test_before_after_with_no_catalogue_home(tmp_path, setup):
    runner, sha, repo = setup
    subject = find_assertion(store_dir(), sha)
    outcome = experiment.before_after(subject, repo, tmp_path / "none", "frameworks.d",
                                      installed_name(subject), "all", runner=runner)
    assert len(outcome.before) == 3 and len(outcome.after) == 3


def _evidence(capsys, sha, repo, tmp_path, *extra, ask=lambda p: "n"):
    return run(capsys, "evidence", "dead-code", str(repo), "--assertion", sha[:12],
               "--to-dir", str(tmp_path / "m"), *extra, ask=ask)


def test_evidence_dead_code_asks_then_publishes_a_bucketed_record(setup, tmp_path, capsys):
    _runner, sha, repo = setup
    answers = iter(["0", "2", "human", "read both", "supports", "y"])
    code, out, err = _evidence(capsys, sha, repo, tmp_path, "--disclosure", "contextual",
                               "--limitations", "see https://example.org",
                               ask=lambda p: next(answers))
    assert code == 0, err
    assert "3 removed" not in out and "1 removed, 1 added" in out
    assert "removed  m.py:b" in out and "added    o.py:d" in out
    assert "warning: limitations holds a URL" in out
    (path,) = (tmp_path / "m" / "evidence").rglob("*.json")
    record = parse(path.read_bytes())
    assert record["subject"] == sha and record["conclusion"] == "supports"
    assert record["observations"]["counts"]["removed"] == [1, 2]
    assert record["observations"]["counts"]["true_findings_lost"] == [0, 0]
    assert record["observed"] == [{"kind": "package", "ecosystem": "pypi", "name": "flask",
                                   "versions": ""}]
    assert record["environment"]["command"] == "dead-code-maybe --format json --seeds entrypoints"
    assert record["repository"] is None and record["reproduction"] is None


def test_evidence_flags_answer_every_question(setup, tmp_path, capsys):
    _runner, sha, repo = setup
    flags = ("--true-findings-lost", "1", "--reviewed", "2", "--adjudication", "agent",
             "--detail", "a model read each", "--conclusion", "contradicts", "--yes")

    def never(prompt):
        raise AssertionError(prompt)

    code, _, err = _evidence(capsys, sha, repo, tmp_path, "--disclosure", "minimal", *flags,
                             ask=never)
    assert code == 0, err
    repro = tmp_path / "repro.py"
    repro.write_text("class M: ...\n")
    code, _, _ = _evidence(capsys, sha, repo, tmp_path, "--disclosure", "sanitized",
                           "--reproduction", str(repro), *flags, ask=never)
    assert code == 0
    full = ("--disclosure", "full", "--repository-url", "https://example.org/r",
            "--commit", "abc")
    code, _, err = _evidence(capsys, sha, repo, tmp_path, *full, *flags)
    assert code == 1 and "not published" in err
    code, _, _ = _evidence(capsys, sha, repo, tmp_path, *full, *flags, ask=lambda p: "y")
    assert code == 0
    records = [parse(p.read_bytes()) for p in (tmp_path / "m" / "evidence").rglob("*.json")]
    assert sorted(r["disclosure"] for r in records) == ["full", "minimal", "sanitized"]
    full_record = next(r for r in records if r["disclosure"] == "full")
    assert full_record["repository"] == {"url": "https://example.org/r", "commit": "abc"}
    assert full_record["observations"]["counts"]["removed"] == [1, 1]


@pytest.mark.parametrize("extra,message", [
    (("--disclosure", "full"), "--repository-url and --commit"),
    (("--disclosure", "sanitized"), "--reproduction FILE"),
    (("--disclosure", "minimal", "--reproduction", "/nonexistent/x"), "No such file"),
    (("--disclosure", "minimal", "--true-findings-lost", "5"), "larger than"),
    (("--disclosure", "minimal", "--true-findings-lost", "x1"), "invalid int"),
])
def test_evidence_usage_errors(setup, tmp_path, capsys, extra, message):
    _runner, sha, repo = setup
    code, _, err = _evidence(capsys, sha, repo, tmp_path, *extra, "--reviewed", "0",
                             "--adjudication", "human", "--detail", "",
                             "--conclusion", "inconclusive", "--yes")
    assert code == 2 and message in err


def test_evidence_bad_answers_and_no_terminal(setup, tmp_path, capsys):
    _runner, sha, repo = setup
    code, _, err = _evidence(capsys, sha, repo, tmp_path, "--disclosure", "minimal",
                             ask=lambda p: "many")
    assert code == 2 and "not a count" in err
    answers = iter(["0", "0", "oracle"])
    code, _, err = _evidence(capsys, sha, repo, tmp_path, "--disclosure", "minimal",
                             ask=lambda p: next(answers))
    assert code == 2 and "answer one of" in err

    def eof(prompt):
        raise EOFError

    code, _, err = _evidence(capsys, sha, repo, tmp_path, "--disclosure", "minimal", ask=eof)
    assert code == 2 and "give it as a flag" in err
    flags = ("--true-findings-lost", "0", "--reviewed", "0", "--adjudication", "human",
             "--detail", "x", "--conclusion", "boundary")
    code, _, err = _evidence(capsys, sha, repo, tmp_path, "--disclosure", "minimal", *flags)
    assert code == 1 and "not published" in err


def test_evidence_needs_a_repo_relays_and_a_working_analysis(setup, tmp_path, capsys,
                                                            monkeypatch):
    _runner, sha, repo = setup
    code, _, err = run(capsys, "evidence", "dead-code", str(tmp_path / "nope"), "--assertion",
                       sha, "--disclosure", "minimal", "--to-dir", str(tmp_path / "m"))
    assert code == 2 and "not a directory" in err
    code, _, err = run(capsys, "evidence", "dead-code", str(repo), "--assertion", sha,
                       "--disclosure", "minimal", "--via-tor")
    assert code == 2 and "relay list is empty" in err

    def broken(repo, config, seeds):
        raise experiment.ExperimentError("dead-code-maybe failed: boom")

    monkeypatch.setattr(experiment, "run_dead_code", broken)
    code, _, err = _evidence(capsys, sha, repo, tmp_path, "--disclosure", "minimal")
    assert code == 1 and "boom" in err


def test_the_preview_is_the_record_without_its_signature(setup, tmp_path, capsys):
    _runner, sha, repo = setup
    code, out, _ = _evidence(capsys, sha, repo, tmp_path, "--disclosure", "quantitative",
                             "--true-findings-lost", "0", "--reviewed", "0",
                             "--adjudication", "mechanical", "--detail", "decorator rule",
                             "--conclusion", "supports", "--without-secret-scan", "--yes")
    assert code == 0 and "secret scan: SKIPPED" in out
    block = out.split("-" * 72)[1]
    shown = json.loads(block)
    assert "sig" not in shown and shown["subject"] == sha


def test_repo_facts_reads_declared_names_and_languages(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\ndependencies = ["Pydantic_Core>=2"]\n')
    (tmp_path / "m.py").write_text("def f():\n    return 1\n")
    deps, languages = experiment.repo_facts(tmp_path)
    assert "pydantic-core" in deps["pypi"] and "python" in languages
