# SPDX-License-Identifier: AGPL-3.0-or-later
"""smart-test's remote runs, against a throwaway repository with stand-in runners.

``scripts/lib/smart_test_remote.py`` is driven in-process (its ``run`` takes the
environment, the sleep and the output as arguments), from a clone of the homelab
harness's bare repository, which has the real hooks: every push the client makes is one
the guard has to let through. Runners are a stand-in that writes claims and results
straight into the repository, so each test decides what each shard's runner does; one
test at the end has the real runner (with a stand-in Docker) on the other side, which
holds the two to one job format and one result format.

The local pytest is a stand-in too (:data:`STUB`): it records what it was given, and
leaves a junit report and real coverage data, as pytest does.

When ``scripts/smart-test`` asks for a remote run, and what it makes of the answer, is
``tests/test_smart_test_remote_wiring.py``.

What is pinned:

* nothing is sent from a clone that names no remote, below the threshold, or with
  pytest arguments a runner has no equivalent of; ``--remote`` then fails instead;
* the work in progress goes as a commit object, the index and the working tree
  untouched, and what git ignores stays here;
* shards are whole files, at most the configured number, about equal by stored
  duration;
* nobody claims: everything runs here. One shard unclaimed, a machine failure, an
  answer for another commit, or silence: THAT shard runs here, and the others'
  results are kept. Each says why in one line;
* a test failure on a runner is a failure, never rerun;
* the job is withdrawn before the claims are read for the last time, and the job and
  the scratch commit are gone from the repository when the run ends;
* the merged junit report, coverage data (a runner's paths read as this checkout's)
  and log are where a local run leaves them, and the log ends in a result line.
"""
# covers: scripts/smart-test-remote
# covers: scripts/lib/smart_test_remote.py

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import coverage
import pytest
from _homelab_harness import Clone, Lab, Rig, make_lab
from hglab import gitio, runner

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "lib"))
import run_forecast  # noqa: E402 -- after the path
import smart_test_remote as remote  # noqa: E402

SOURCE = "packages/core/src/core/mod.py"
TESTS = ["tests/test_a.py", "tests/test_b.py", "tests/test_c.py", "packages/core/tests/test_d.py"]
PIPELINE = ("steps:\n  - name: pytest\n    commands:\n"
            "      - pip install pytest -c .ci/constraints.txt\n")
TREE = {SOURCE: "A = 1\nB = 2\nC = 3\n", ".gitignore": "ignored.txt\n.ci/\n.coverage\n",
        ".woodpecker/woodpecker.yml": PIPELINE, "pyproject.toml": "[project]\nname='x'\n",
        "packages/core/pyproject.toml": "[project]\nname='core'\n",
        **dict.fromkeys(TESTS, "def test_it(): pass\n")}

#: Stands in for the local pytest: ``python stub.py pytest <arguments>``.
STUB = r'''
import json, os, sys
from pathlib import Path
import coverage

here = Path(__file__).resolve().parent
plan = json.loads((here / "stub-plan.json").read_text()) if (here / "stub-plan.json").exists() else {}
argv = sys.argv[2:]
files = [a for a in argv if a.split("::")[0].endswith(".py") and not a.startswith("-")]
junit = next(a.split("=", 1)[1] for a in argv if a.startswith("--junit-xml="))
with (here / "stub.jsonl").open("a") as handle:
    handle.write(json.dumps({"argv": argv, "files": files,
                             "told_where_coverage_goes": "COVERAGE_FILE" in os.environ}) + "\n")
failing = set(plan.get("failing", []))
cases = "".join(
    f'<testcase classname="{f.split("::")[0][:-3].replace("/", ".")}" '
    f'name="{(f.split("::") + ["test_it"])[1]}" time="0.25">'
    + ('<failure message="boom">boom</failure>' if f in failing else "") + "</testcase>"
    for f in files)
Path(junit).write_text(
    f'<testsuite name="pytest" tests="{len(files)}" errors="0" skipped="0" '
    f'failures="{len(failing & set(files))}">{cases}</testsuite>\n')
data = coverage.CoverageData(basename=str(Path.cwd() / ".coverage"))     # as pytest does
data.add_lines({str(Path.cwd() / "packages/core/src/core/mod.py"): plan.get("lines", [3])})
data.write()
print("local stand-in ran " + " ".join(files))
for name in sorted(failing & set(files)):
    print(f"FAILED {name}::test_it - boom")
sys.exit(1 if failing & set(files) else 0)
'''


class Runners:
    """Stand-in runners: what each shard's runner does is ``doing[shard]``, one of
    ``pass``, ``fail``, ``skip`` (one test of each file passes, two parameters of another
    and a method are skipped, one fails as expected), ``machine``, ``other-commit``, ``silent`` (claims, never
    answers), ``garbage`` or ``none`` (does not claim). The default is ``pass``."""

    def __init__(self, lab: Lab, tmp: Path, **doing: str) -> None:
        self.lab, self.tmp, self.doing = lab, tmp, {int(k[1:]): v for k, v in doing.items()}
        self.jobs: list[dict[str, Any]] = []
        self.trees: list[list[str]] = []
        self.commits: list[str] = []
        self.looks = 0

    def look(self, _seconds: float = 0.0) -> None:
        self.looks += 1
        bare = self.lab.bare
        for ref in [r for r in self.lab.refs() if r.startswith("refs/jobs/agent-a/")]:
            name = ref.rsplit("/", 1)[1]
            job = json.loads(gitio.git(bare, "cat-file", "blob", ref))
            commit = self.lab.ref(f"refs/scratch/agent-a/{name}")
            for shard, files in enumerate(job["shards"]):
                claim = f"refs/claims/agent-a/{name}/{shard}"
                doing = self.doing.get(shard, "pass")
                if doing == "none" or self.lab.ref(claim):
                    continue
                self.jobs.append(job)
                self.commits.append(commit)
                self.trees.append(gitio.git(bare, "ls-tree", "-r", "--name-only",
                                            commit).split("\n"))
                gitio.git(bare, "update-ref", claim, gitio.store_blob(bare, "claimed\n"))
                if doing != "silent":
                    self.answer(name, shard, files, commit, doing)

    def answer(self, name: str, shard: int, files: list[str], commit: str, doing: str) -> None:
        bare, out = self.lab.bare, self.tmp / f"answer-{name}-{shard}"
        out.mkdir()
        result = {"exit": 1 if doing == "fail" else 0, "machine": f"runner-{shard + 1}",
                  "machine_failure": "", "shard": shard, "commit": commit,
                  "python": "Python 3.11.9", "seconds": 1.5}
        if doing == "machine":
            result["machine_failure"] = "this machine has no package cache"
        if doing == "other-commit":
            result["commit"] = "0" * 40
        cases = "".join(
            f'<testcase classname="{f[:-3].replace("/", ".")}" name="test_it" time="0.5">'
            + ('<failure message="boom">boom</failure>' if doing == "fail" else "")
            + "</testcase>" for f in files)
        tests, skipped = len(files), 0
        if doing == "skip":
            for f in files:
                module, skip = f[:-3].replace("/", "."), '<skipped type="pytest.skip" message="3.12+"/>'
                cases += (f'<testcase classname="{module}" name="test_p[a.b]@group">{skip}</testcase>'
                          f'<testcase classname="{module}" name="test_p[c]">{skip}</testcase>'
                          f'<testcase classname="{module}.TestK" name="test_m">{skip}</testcase>'
                          f'<testcase classname="{module}" name="test_x">'
                          '<skipped type="pytest.xfail" message="known"/></testcase>')
            tests, skipped = 5 * len(files), 4 * len(files)
        (out / "junit.xml").write_text(
            f'<testsuites><testsuite name="pytest" tests="{tests}" errors="0" skipped="{skipped}" '
            f'failures="{len(files) if doing == "fail" else 0}">{cases}</testsuite></testsuites>')
        if doing == "bad-junit":
            (out / "junit.xml").write_text("<testsuites><testsuite>")
        if doing == "bad-coverage":
            (out / "coverage.db").write_bytes(b"not coverage data")
        else:
            data = coverage.CoverageData(basename=str(out / "coverage.db"))
            data.add_lines({f"/work/src/{SOURCE}": [1, 2] if shard == 0 else [2]})
            data.write()
        entries = []
        texts = {"result.json": "{not json" if doing == "garbage" else json.dumps(result),
                 "log.txt": f"runner log of shard {shard}\n" + (
                     "".join(f"FAILED {f}::test_it - boom\n" for f in files)
                     if doing == "fail" else "")}
        for filename, text in texts.items():
            entries.append(f"100644 blob {gitio.store_blob(bare, text)}\t{filename}")
        if not result["machine_failure"]:
            for filename in ("junit.xml", "coverage.db"):
                sha = gitio.git(bare, "hash-object", "-w", str(out / filename))
                entries.append(f"100644 blob {sha}\t{filename}")
        tree = gitio.git(bare, "mktree", stdin="\n".join(sorted(entries, key=lambda e: e.split("\t")[1])) + "\n")
        made = gitio.git(bare, "commit-tree", tree, "-m", "a result")
        gitio.git(bare, "update-ref", f"refs/results/agent-a/{name}/{shard}", made)


class Client:
    """A clone that asks for remote runs, with the stand-in local pytest."""

    def __init__(self, lab: Lab, tmp: Path, **config: Any) -> None:
        self.lab, self.tmp = lab, tmp
        self.clone: Clone = lab.clone("agent-a")
        self.repo = self.clone.path
        self.clone.commit(dict(TREE), "a repository with tests")
        self.stub = tmp / "stub" / "stub.py"
        self.stub.parent.mkdir()
        self.stub.write_text(STUB)
        self.timings = tmp / "timings.json"
        self.durations(dict.fromkeys(TESTS, 1000.0 * (os.cpu_count() or 1)))
        for key, value in {"remote": str(lab.bare), "remoteId": "agent-a", "claimWait": 0.4,
                           "poll": 0.02, "remoteSeconds": 180, **config}.items():
            if value is not None:
                self.clone.git("config", "--local", f"smart-test.{key}", str(value))
        self.junit, self.log = tmp / "junit.xml", tmp / "log.txt"
        self.coverage = self.repo / ".coverage"       # where a pytest run here leaves it
        self.said = ""

    def durations(self, seconds: dict[str, float]) -> None:
        self.timings.write_text(json.dumps(
            {f"{name}::test_it": {"runs": [{"seconds": value}]} for name, value in seconds.items()}))

    def run(self, *arguments: str, mode: str = "auto", runners: Runners | None = None,
            files: list[str] | None = None, sleep: Any = None, pusher: str = "agent-a",
            without: tuple[str, ...] = ()) -> int:
        targets = self.tmp / "targets.txt"
        targets.write_text("\n".join(TESTS if files is None else files) + "\n")
        out = io.StringIO()
        try:
            return remote.run(
                ["--repo-root", str(self.repo), "--mode", mode, "--junit", str(self.junit),
                 "--log", str(self.log), "--coverage", str(self.coverage),
                 "--targets-file", str(targets), "--", sys.executable, str(self.stub), "pytest",
                 remote.TARGETS, "--cov=packages/core/src", "--cov-report=",
                 f"--junit-xml={remote.JUNIT}", "--rootdir=.", "--cov-context=test", *arguments],
                env={k: v for k, v in {**os.environ, "HG_PUSHER": pusher}.items()
                     if k not in without}, out=out, timings=self.timings,
                sleep=sleep or (runners.look if runners else (lambda _s: None)))
        finally:
            self.said = out.getvalue()

    def local_runs(self) -> list[dict[str, Any]]:
        path = self.stub.parent / "stub.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def passed(self) -> list[str]:
        return sorted(case.get("classname", "") for case in
                      ET.parse(self.junit).getroot().iter("testcase")  # noqa: S314 -- ours
                      if case.find("failure") is None)

    def covered(self) -> list[int]:
        data = coverage.CoverageData(basename=str(self.coverage))
        data.read()
        return sorted(data.lines(str(self.repo / SOURCE)) or [])

    def left_behind(self) -> list[str]:
        return sorted(ref for ref in self.lab.refs()
                      if ref.startswith(("refs/jobs/", "refs/scratch/")))


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lab:
    return make_lab(tmp_path, monkeypatch)


@pytest.fixture
def client(lab: Lab, tmp_path: Path) -> Client:
    return Client(lab, tmp_path)


ALL = sorted(name[:-3].replace("/", ".") for name in TESTS)


# ── when nothing is sent ────────────────────────────────────────────────────

def test_a_clone_that_names_no_remote_is_never_asked_twice(lab: Lab, tmp_path: Path) -> None:
    client = Client(lab, tmp_path, remote=None)
    assert client.run() == remote.DECLINED and client.said == "", "silently: the usual case"
    assert client.run(mode="remote") == remote.REFUSED
    assert "--remote: no remote is configured" in client.said
    assert client.left_behind() == [] and client.local_runs() == []


def test_the_settings_are_this_clones_and_nobody_elses(lab: Lab, tmp_path: Path,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    client = Client(lab, tmp_path, remote=None)
    everyone = tmp_path / "global.gitconfig"
    everyone.write_text(f"[smart-test]\n\tremote = {lab.bare}\n\tremoteId = agent-a\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(everyone))
    monkeypatch.setenv("SMART_TEST_REMOTE", str(lab.bare))
    assert remote.read_settings(client.repo, dict(os.environ)) is None


def test_a_remote_with_no_id_is_said(lab: Lab, tmp_path: Path) -> None:
    client = Client(lab, tmp_path, remoteId=None)
    assert client.run() == remote.DECLINED
    assert "run here, not on runners: git config smart-test.remoteId" in client.said


def test_a_selection_below_the_threshold_is_run_here_without_a_word(client: Client) -> None:
    cores = os.cpu_count() or 1
    client.durations(dict.fromkeys(TESTS, 44.0 * cores))        # 176 s here
    assert client.run(runners=Runners(client.lab, client.tmp)) == remote.DECLINED
    assert client.said == "" and client.left_behind() == []
    client.durations(dict.fromkeys(TESTS, 45.5 * cores))        # 182 s
    assert client.run(runners=Runners(client.lab, client.tmp)) == 0


def test_what_goes_on_around_the_tests_counts_towards_the_threshold(client: Client) -> None:
    """The tests alone stay below it; with the stored start-up they are above."""
    client.durations(dict.fromkeys(TESTS, 42.0 * (os.cpu_count() or 1)))        # 168 s here
    assert client.run(runners=Runners(client.lab, client.tmp)) == remote.DECLINED
    run_forecast.record({"type gate": 900.0, "selection": 900.0}, 4, client.timings)
    assert client.run(runners=Runners(client.lab, client.tmp)) == remote.DECLINED, \
        "the steps that are over by now are spent either way"
    run_forecast.record({"worker start-up": 5.0, "collection": 7.0, "wrap-up": 3.0}, 4,
                        client.timings)
    assert client.run(runners=Runners(client.lab, client.tmp)) == 0
    assert "about 183 s here" in client.said


def test_a_run_there_stores_what_its_own_steps_took(client: Client) -> None:
    assert client.run(runners=Runners(client.lab, client.tmp)) == 0
    stored = json.loads(run_forecast.costs_path(client.timings).read_text())
    assert sorted(stored) == sorted(run_forecast.REMOTE)
    assert all(run["files"] == len(TESTS) for runs in stored.values() for run in runs)


def test_a_store_that_cannot_be_written_does_not_cost_the_verdict(client: Client) -> None:
    run_forecast.costs_path(client.timings).mkdir()
    assert client.run(runners=Runners(client.lab, client.tmp)) == 0


def test_the_threshold_is_a_setting_and_remote_overrides_it(lab: Lab, tmp_path: Path) -> None:
    client = Client(lab, tmp_path, remoteSeconds=5000)
    assert client.run(runners=Runners(lab, tmp_path)) == remote.DECLINED
    assert client.run(mode="remote", runners=Runners(lab, tmp_path)) == 0
    client.durations({})
    assert client.run(runners=Runners(lab, tmp_path)) == remote.DECLINED, (
        "a selection nothing is known about is run here")


@pytest.mark.parametrize("arguments", [["-k", "it"], ["-x"], ["tests/test_a.py::test_it"],
                                       ["--maxfail=1"], ["-m", "slow"], ["tests/"]])
def test_pytest_arguments_of_the_callers_own_keep_the_run_here(client: Client,
                                                               arguments: list[str]) -> None:
    assert client.run(*arguments, runners=Runners(client.lab, client.tmp)) == remote.DECLINED
    assert f"runners are not sent pytest arguments ({' '.join(arguments)})" in client.said
    assert client.left_behind() == []


def test_smart_tests_own_arguments_are_no_reason_to_stay(client: Client) -> None:
    own = ["-n", "2", "--dist=loadgroup", "-p", "pytest_fail_grace", "--fail-grace=15",
           "-p", "pytest_run_outcome", "--run-outcome=/tmp/x.json", "--tb=short",
           "--cov-config=.coveragerc.no-embeddings"]
    assert client.run(*own, runners=Runners(client.lab, client.tmp)) == 0


def test_test_files_named_as_arguments_are_the_selection(client: Client) -> None:
    runners = Runners(client.lab, client.tmp)
    assert client.run("tests/test_b.py", "tests/test_a.py", files=[], runners=runners) == 0
    assert sorted(f for job in runners.jobs[:1] for shard in job["shards"] for f in shard) == [
        "tests/test_a.py", "tests/test_b.py"]
    assert client.passed() == ["tests.test_a", "tests.test_b"]


def test_a_selection_that_is_not_test_files_is_not_sent(client: Client) -> None:
    client.durations({"tests/": 1e6, "scripts/x.py": 1e6})
    assert client.run(files=["tests/"], mode="remote") == remote.REFUSED
    assert "the selection is not a list of test files (tests/)" in client.said
    assert client.run(files=["tests/test_a.py", "tests/gone.py"], mode="remote") == remote.REFUSED
    assert "(tests/gone.py)" in client.said
    assert client.run(files=[], mode="remote") == remote.REFUSED


# ── a run on the runners ────────────────────────────────────────────────────

def test_a_run_on_the_runners_leaves_what_a_local_run_leaves(client: Client) -> None:
    runners = Runners(client.lab, client.tmp)
    assert client.run(runners=runners) == 0
    assert client.passed() == ALL
    assert client.covered() == [1, 2], "the runners' paths, read as this checkout's"
    log = client.log.read_text()
    assert "##### shard 1 of 4 (1 files) on runner-1 Python 3.11.9 #####" in log
    assert "runner log of shard 3" in log
    assert log.rstrip().endswith("===== 4 passed in " + log.rstrip().rsplit(" in ", 1)[1])
    assert client.local_runs() == [], "nothing was run here"
    assert "4 test files, about 4000 s here: asking the runners" in client.said
    assert "4 shard(s): 4 on runners (runner-1, runner-2, runner-3, runner-4; Python 3.11.9), 0 here" in client.said
    assert client.left_behind() == [], "the job and the scratch commit are gone"


def test_the_work_in_progress_is_sent_and_the_checkout_is_not_touched(client: Client) -> None:
    (client.repo / SOURCE).write_text("A = 1\nB = 2\nC = 3\nD = 4\n")       # changed
    (client.repo / "tests" / "test_new.py").write_text("def test_new(): pass\n")  # new
    (client.repo / "ignored.txt").write_text("a secret, say\n")              # ignored
    client.clone.git("add", "tests/test_a.py")
    (client.repo / "tests" / "test_b.py").unlink()                           # deleted
    before = client.clone.git("status", "--porcelain").stdout
    head = client.clone.sha()
    runners = Runners(client.lab, client.tmp)
    assert client.run(files=["tests/test_a.py", "tests/test_new.py"], mode="remote",
                      runners=runners) == 0
    tree = runners.trees[0]
    assert "tests/test_new.py" in tree and SOURCE in tree
    assert "ignored.txt" not in tree and "tests/test_b.py" not in tree
    assert client.clone.git("status", "--porcelain").stdout == before
    assert client.clone.sha() == head
    assert not [p for p in client.repo.iterdir() if p.name.startswith("index")]


def test_the_work_in_progress_commit_is_signed_off_and_passes_the_repositorys_own_push_hook(
        client: Client) -> None:
    """This repository's pre-push hook refuses any commit without a ``Signed-off-by``
    line, on every ref. The commit is this clone's own work, committed as its own
    commits are: by the configured identity, signed off."""
    hook = client.repo / ".git" / "hooks" / "pre-push"
    shutil.copy2(REPO_ROOT / ".githooks" / "pre-push", hook)
    hook.chmod(0o755)
    client.clone.git("commit", "--quiet", "--amend", "--signoff", "--no-edit")
    (client.repo / SOURCE).write_text("A = 1\nB = 2\nC = 3\nD = 4\n")
    runners = Runners(client.lab, client.tmp)
    assert client.run(runners=runners) == 0, client.said
    said = gitio.git(client.lab.bare, "cat-file", "commit", runners.commits[0])
    assert "\nauthor A Tester <tester@example.invalid> " in said
    assert said.rstrip().endswith("Signed-off-by: A Tester <tester@example.invalid>")


def test_a_clone_with_no_identity_makes_no_commit_and_says_so(client: Client) -> None:
    """No identity is made up for the commit: what git would guess from the machine's
    account is nobody's sign-off."""
    names = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL")
    assert client.run(without=names, runners=Runners(client.lab, client.tmp)) == remote.DECLINED
    assert "git user.name and user.email are not set" in client.said
    assert client.left_behind() == []
    client.clone.git("config", "--local", "user.name", "Set Here")
    client.clone.git("config", "--local", "user.email", "set@example.invalid")
    runners = Runners(client.lab, client.tmp)
    assert client.run(without=names, runners=runners) == 0, client.said
    assert "Signed-off-by: Set Here <set@example.invalid>" in gitio.git(
        client.lab.bare, "cat-file", "commit", runners.commits[0])


def test_a_refused_push_is_explained_by_whoever_refused_it() -> None:
    guard = ("remote: \nremote: refused: refs/jobs/agent-b/x is agent-b's, and this is agent-a\n"
             "To /srv/x.git\n ! [remote rejected] abc -> refs/jobs/agent-b/x (pre-receive hook declined)\n"
             "error: failed to push some refs to '/srv/x.git'\n")
    assert remote.refusal(guard) == "refused: refs/jobs/agent-b/x is agent-b's, and this is agent-a"
    hook = ("\n\x1b[0;31m  BLOCKED: commit(s) missing a DCO Signed-off-by trailer\x1b[0m\n"
            "    abc123  smart-test: work in progress\n"
            "error: failed to push some refs to 'x'\n")
    assert remote.refusal(hook) == "BLOCKED: commit(s) missing a DCO Signed-off-by trailer"
    assert remote.refusal("ssh: connect to host x port 22: Connection timed out\n"
                          "fatal: Could not read from remote repository.\n") == (
        "ssh: connect to host x port 22: Connection timed out")
    assert remote.refusal("") == "no answer"


def test_a_run_makes_no_ref_in_the_clone(client: Client) -> None:
    """Results are fetched as objects and read by name: this repository runs a hook on
    every ref a clone writes."""
    before = client.clone.git("for-each-ref").stdout
    head = (client.repo / ".git" / "FETCH_HEAD")
    was = head.read_text() if head.exists() else None
    assert client.run(runners=Runners(client.lab, client.tmp)) == 0
    assert client.clone.git("for-each-ref").stdout == before
    assert (head.read_text() if head.exists() else None) == was


def test_shards_are_whole_files_at_most_the_number_set_and_about_equal() -> None:
    seconds = {"a": 100.0, "b": 60.0, "c": 50.0, "d": 30.0, "e": 20.0, "f": 10.0}
    files = sorted(seconds)
    two = remote.split(files, seconds, 2)
    assert sorted(f for group in two for f in group) == files
    assert sorted(sum(seconds[f] for f in group) for group in two) == [130.0, 140.0]
    assert len(remote.split(files, seconds, 4)) == 4
    assert remote.split(files, seconds, 64) == [[f] for f in sorted(files, key=lambda f: -seconds[f])]
    assert remote.split(files, seconds, 2) == two, "the same split every time"
    unknown = remote.split(["a", "x", "y", "z"], {"a": 9.0}, 2)
    assert sorted(len(group) for group in unknown) == [2, 2], "unknown files spread out"
    assert remote.split(["x", "y"], {}, 4) == [["x"], ["y"]]
    assert remote.split([], {}, 4) == []


def test_the_number_of_shards_is_a_setting(lab: Lab, tmp_path: Path) -> None:
    client = Client(lab, tmp_path, shards=2)
    runners = Runners(lab, tmp_path)
    assert client.run(runners=runners) == 0
    assert [len(shard) for shard in runners.jobs[0]["shards"]] == [2, 2]
    assert remote.Settings("r", "p").shards == 4, "four unless set"
    assert remote.Settings("r", "p").threshold == 45.0


def test_a_clone_that_sets_no_threshold_gets_45_seconds(lab: Lab, tmp_path: Path) -> None:
    client = Client(lab, tmp_path, remoteSeconds=None)
    settings = remote.read_settings(client.repo, dict(os.environ))
    assert settings is not None and settings.threshold == 45.0
    assert "(default 45)" in str(remote.__doc__)


def test_the_tests_left_out_by_statement_are_left_out_there_too(client: Client) -> None:
    left_out = client.tmp / "left-out.txt"
    left_out.write_text("tests/test_a.py::test_other\ntests/test_b.py::test_x[1]\n")
    runners = Runners(client.lab, client.tmp)
    assert client.run("-p", "pytest_statement_deselect", f"--statement-deselect={left_out}",
                      runners=runners) == 0
    assert runners.jobs[0]["deselect"] == ["tests/test_a.py::test_other",
                                          "tests/test_b.py::test_x[1]"]
    assert client.run(f"--statement-deselect={client.tmp / 'gone.txt'}") == remote.DECLINED
    assert "the list of tests left out could not be read" in client.said


def test_a_failure_on_a_runner_is_a_failure_and_is_not_rerun(client: Client) -> None:
    assert client.run(runners=Runners(client.lab, client.tmp, s1="fail")) == 1
    assert len(client.passed()) == 3
    log = client.log.read_text()
    assert "FAILED " in log and "===== 1 failed, 3 passed in " in log
    assert client.local_runs() == [], "a red is reported, never tried again here"


# ── what is run here in a runner's place ────────────────────────────────────

def test_what_a_runner_skipped_is_run_here(client: Client, lab: Lab, tmp_path: Path) -> None:
    """A skip is green: a run sent away would otherwise drop the tests a runner cannot run."""
    assert client.run(runners=Runners(lab, tmp_path, s0="skip")) == 0
    (here,) = client.local_runs()
    (sent,) = {name.split("::")[0] for name in here["files"]}
    assert here["files"] == [f"{sent}::test_p", f"{sent}::TestK::test_m"], "each once, not the xfail"
    assert "running here the 2 test function(s) or module(s) the runners skipped" in client.said
    cases = list(ET.parse(client.junit).getroot().iter("testcase"))  # noqa: S314 -- ours
    skips = [case.get("name") for case in cases if case.find("skipped") is not None]
    assert skips == ["test_x"], "a test run here is still reported as skipped"
    assert "===== 6 passed, 1 skipped in " in client.log.read_text()
    assert client.covered() == [1, 2, 3], "what they cover here is in the merged data"


def test_a_skipped_test_that_fails_here_fails_the_run(client: Client, lab: Lab, tmp_path: Path) -> None:
    plan = client.stub.parent / "stub-plan.json"
    plan.write_text(json.dumps({"failing": [f"{TESTS[0]}::test_p"]}))
    assert client.run(runners=Runners(lab, tmp_path, s0="skip"), files=TESTS[:1]) == 1, client.said


def test_under_remote_what_was_skipped_is_said_and_not_run(client: Client, lab: Lab,
                                                           tmp_path: Path) -> None:
    assert client.run(mode="remote", runners=Runners(lab, tmp_path, s0="skip")) == 0
    assert client.local_runs() == []
    assert "2 test function(s) or module(s) were skipped by the runners and are NOT run here" in client.said


def test_a_module_skipped_whole_is_named_as_its_file(tmp_path: Path) -> None:
    (tmp_path / "packages/a-b/tests").mkdir(parents=True)
    (tmp_path / "packages/a-b/tests/test_m.py").write_text("")
    report = tmp_path / "r.xml"
    report.write_text('<testsuites><testsuite><testcase classname="" name="packages.a-b.tests.test_m">'
                      '<skipped message="collection skipped"/></testcase>'
                      '<testcase classname="gone.test_z" name="test_q"><skipped/></testcase>'
                      "</testsuite></testsuites>")
    assert remote.skipped_tests(report, tmp_path) == ["packages/a-b/tests/test_m.py"]


def test_nobody_claims_so_everything_is_run_here(client: Client) -> None:
    runners = Runners(client.lab, client.tmp, s0="none", s1="none", s2="none", s3="none")
    assert client.run(runners=runners) == remote.DECLINED
    assert client.said.splitlines()[-1] == (
        "smart-test: run here, not on runners: no runner claimed a shard within 0 s")
    assert runners.looks >= 2, "it waited"
    assert client.left_behind() == [] and client.local_runs() == []
    assert not client.junit.exists(), "nothing is left for smart-test to mistake for a run"
    assert client.run(mode="remote", runners=runners) == remote.REFUSED


def test_a_repository_that_does_not_take_the_job_means_a_run_here(client: Client,
                                                                 tmp_path: Path) -> None:
    assert client.run(pusher="agent-b", runners=Runners(client.lab, tmp_path)) == remote.DECLINED
    assert "the job could not be pushed to the runners' repository (" in client.said
    assert "failed to push some refs" not in client.said, "the reason, not git's last line"
    assert client.left_behind() == []
    client.clone.git("config", "--local", "smart-test.remote", str(tmp_path / "no-such.git"))
    assert client.run() == remote.DECLINED
    assert "the job could not be pushed to the runners' repository (" in client.said
    assert client.run(mode="remote") == remote.REFUSED


@pytest.mark.parametrize(("doing", "why"), [
    ("none", "no runner claimed it within 0 s"),
    ("machine", "its runner (runner-3) could not run it: this machine has no package cache"),
    ("other-commit", "its runner answered for another commit"),
    ("garbage", "its result is not one this version reads"),
    ("bad-coverage", "its result is not one this version reads"),
    ("bad-junit", "its result is not one this version reads"),
    ("silent", "its runner did not answer within 1 s"),
])
def test_one_shard_no_runner_ran_is_run_here_and_the_others_are_kept(
        lab: Lab, tmp_path: Path, doing: str, why: str) -> None:
    client = Client(lab, tmp_path, resultWait=0.6)
    runners = Runners(lab, tmp_path, s2=doing)
    assert client.run(runners=runners) == 0
    assert f"smart-test: shard 3 of the remote run is run here: {why}" in client.said
    (here,) = client.local_runs()
    assert here["files"] == runners.jobs[0]["shards"][2], "that shard's files and no others"
    assert client.passed() == ALL, "three from runners, one from here"
    assert client.covered() == [1, 2, 3], "and the coverage of both"
    assert "4 shard(s): 3 on runners (runner-1, runner-2, runner-4; Python 3.11.9), 1 here" in client.said
    assert "##### shard 3 of 4 (1 files) on here #####\nlocal stand-in ran " in client.log.read_text()
    assert client.left_behind() == []


def test_a_shard_run_here_gets_smart_tests_command_less_what_is_once_per_run(
        client: Client) -> None:
    client.run("-n", "3", "-p", "pytest_run_outcome", "--run-outcome=/tmp/outcome.json",
               "-p", "pytest_fail_grace", "--fail-grace=15",
               runners=Runners(client.lab, client.tmp, s0="none"))
    (here,) = client.local_runs()
    argv = here["argv"]
    assert argv[:2] == [here["files"][0], "--cov=packages/core/src"]
    assert ["-n", "3"] == argv[argv.index("-n"):argv.index("-n") + 2]
    assert "pytest_fail_grace" in argv and "--fail-grace=15" in argv
    assert "pytest_run_outcome" not in argv and not [a for a in argv if "run-outcome" in a]
    assert [a for a in argv if a.startswith("--cov-report")] == ["--cov-report="]
    assert remote.TARGETS not in argv and not [a for a in argv if remote.JUNIT in a]


def test_a_shard_run_here_measures_every_package_as_a_runner_does(tmp_path: Path) -> None:
    """smart-test's own list leaves packages out (the tracker). Measured by three shards
    and not by the fourth, such a package has lines that only look uncovered."""
    for name in ("core", "tracker"):
        (tmp_path / "packages" / name / "src").mkdir(parents=True)
    (tmp_path / "packages" / "no-source").mkdir()
    command = remote.read_command(
        ["pytest", remote.TARGETS, "--cov=packages/core/src", "--cov=packages/gone/src",
         "--cov-config=.coveragerc"], tmp_path)
    assert command is not None
    assert command.kept == [remote.TARGETS, "--cov=packages/core/src",
                            "--cov=packages/tracker/src", "--cov-config=.coveragerc", "--cov-report="]
    unmeasured = remote.read_command(["pytest", remote.TARGETS], tmp_path)
    assert unmeasured is not None and unmeasured.kept == [remote.TARGETS, "--cov-report="]


def test_a_shard_run_here_is_not_told_where_its_coverage_goes(client: Client) -> None:
    """Tests that run coverage of their own inherit the environment. With the data
    file's place in it they combine, and delete, the files of the run they are part
    of: on real runs that ended three shards of four in pytest's internal error."""
    runners = Runners(client.lab, client.tmp, s0="none", s3="none")
    assert client.run(runners=runners) == 0
    here = client.local_runs()
    assert len(here) == 2 and not any(run["told_where_coverage_goes"] for run in here)
    assert client.covered() == [2, 3], "the runners' lines and both local shards' lines"
    assert client.passed() == ALL


def test_told_to_stop_it_withdraws_the_job_first(client: Client, tmp_path: Path) -> None:
    """smart-test stopped mid-wait must not leave a job the runners go on to run."""
    import signal
    import time

    client.clone.git("config", "--local", "smart-test.claimWait", "60")
    targets = tmp_path / "targets.txt"
    targets.write_text("\n".join(TESTS) + "\n")
    started = subprocess.Popen(
        [sys.executable, str(REPO_ROOT / "scripts" / "smart-test-remote"), "run",
         "--repo-root", str(client.repo), "--mode", "remote", "--junit", str(client.junit),
         "--log", str(client.log), "--coverage", str(client.coverage),
         "--targets-file", str(targets), "--", sys.executable, str(client.stub), "pytest",
         remote.TARGETS, f"--junit-xml={remote.JUNIT}"],
        env={**os.environ, "HG_PUSHER": "agent-a"}, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, text=True)
    try:
        # Stopped as soon as the refs are there, which can be while the push that made
        # them is still in flight (its hooks run after the refs are written).
        deadline = time.monotonic() + 60
        while len(client.left_behind()) < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert len(client.left_behind()) == 2, "the job and the scratch commit are there"
        started.send_signal(signal.SIGTERM)
        assert started.wait(timeout=60) == 143
    finally:
        started.kill()
        started.communicate()
    assert client.left_behind() == []


def test_a_failure_in_a_shard_run_here_is_a_failure(client: Client) -> None:
    runners = Runners(client.lab, client.tmp, s0="none")
    client.run(mode="auto", runners=runners)        # to learn the split
    shard = runners.jobs[0]["shards"][0]
    (client.stub.parent / "stub-plan.json").write_text(json.dumps({"failing": shard}))
    assert client.run(runners=Runners(client.lab, client.tmp, s0="none")) == 1
    assert f"FAILED {shard[0]}::test_it" in client.log.read_text()


def test_remote_means_the_runners_or_a_failure(client: Client) -> None:
    for doing in ("none", "machine", "silent"):
        client.clone.git("config", "--local", "smart-test.resultWait", "0.5")
        assert client.run(mode="remote",
                          runners=Runners(client.lab, client.tmp / "..", s1=doing)) == remote.REFUSED
        assert client.said.splitlines()[-1].startswith("smart-test: --remote: shard 2: ")
        assert client.local_runs() == [], "nothing is run here in a runner's place"
        assert client.left_behind() == []


def test_a_claim_that_lands_as_the_wait_ends_is_honoured(client: Client,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """The job is withdrawn first and the claims read after: a runner that claimed a
    moment before the withdrawal is running the shard, and it must not run twice."""
    runners = Runners(client.lab, client.tmp)
    real = remote.Run.withdraw
    order: list[str] = []

    def a_runner_claims_then_withdraw(self: remote.Run) -> None:
        if not order:
            runners.look()
        order.append("withdrawn" if client.left_behind() else "already gone")
        real(self)

    monkeypatch.setattr(remote.Run, "withdraw", a_runner_claims_then_withdraw)
    assert client.run(sleep=lambda _s: None) == 0
    assert order[0] == "withdrawn" and client.local_runs() == []
    assert client.passed() == ALL


def test_the_wait_for_a_result_follows_the_estimate_unless_set(lab: Lab, tmp_path: Path) -> None:
    cores = os.cpu_count() or 1
    made = remote.Run(tmp_path, remote.Settings("r", "p"), remote.Command([], [], [], []), {},
                      False, lambda _s: None, io.StringIO())
    shards = [remote.Shard(0, ["a", "b"]), remote.Shard(1, ["c"])]
    assert made.result_wait(shards, {"a": 100.0 * cores, "b": 50.0 * cores, "c": 10.0}) == 1500.0
    assert made.result_wait(shards, {}) == 900.0
    set_ = remote.Run(tmp_path, remote.Settings("r", "p", result_wait=7.0),
                      remote.Command([], [], [], []), {}, False, lambda _s: None, io.StringIO())
    assert set_.result_wait(shards, {"a": 1e9}) == 7.0
    shutil.rmtree(made.work)
    shutil.rmtree(set_.work)


# ── merging ─────────────────────────────────────────────────────────────────

def test_coverage_data_that_cannot_be_combined_fails_the_run(
        client: Client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run whose coverage is not known is not a pass: the gate after it would be
    reading an older run's data."""
    broken = tmp_path / "bin" / "coverage"
    broken.parent.mkdir()
    broken.write_text("#!/bin/sh\necho 'coverage is broken here' >&2\nexit 1\n")
    broken.chmod(0o755)
    monkeypatch.setenv("PATH", f"{broken.parent}{os.pathsep}{os.environ['PATH']}")
    assert client.run(runners=Runners(client.lab, client.tmp)) == 3
    assert ("ERROR: the shards' coverage data could not be combined: coverage is broken here"
            in client.log.read_text())


def test_the_coverage_table_is_printed_when_the_run_would_have_printed_one(
        lab: Lab, tmp_path: Path) -> None:
    client = Client(lab, tmp_path)
    client.run(runners=Runners(lab, tmp_path))
    assert "TOTAL" not in client.log.read_text(), "--cov-report= was given: no table"
    command = remote.read_command(["pytest", remote.TARGETS, "--cov=packages/core/src"], client.repo)
    assert command is not None and command.report
    made = remote.Run(client.repo, remote.Settings("r", "p"), command, dict(os.environ), False,
                      lambda _s: None, io.StringIO())
    made.finish([], client.junit, client.log, client.coverage, 0.0)
    table = client.log.read_text()
    assert f"{SOURCE} " in table and "TOTAL" in table and "67%" in table and "   3\n" in table
    shutil.rmtree(made.work)


def test_a_run_in_which_nothing_ran_is_not_a_pass(tmp_path: Path) -> None:
    made = remote.Run(tmp_path, remote.Settings("r", "p"),
                      remote.Command(["pytest"], [], [], [], report=False), {}, False,
                      lambda _s: None, io.StringIO())
    assert made.finish([], tmp_path / "j.xml", tmp_path / "l.txt", tmp_path / "c", 0.0) == 5
    assert "no tests ran" in (tmp_path / "l.txt").read_text()
    shutil.rmtree(made.work)


def test_two_reports_are_compared_test_by_test(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def report(name: str, **outcomes: str) -> str:
        cases = "".join(
            f'<testcase classname="tests.test_a" name="{test}">'
            + (f"<{outcome}/>" if outcome != "passed" else "") + "</testcase>"
            for test, outcome in outcomes.items())
        (tmp_path / name).write_text(f"<testsuites><testsuite>{cases}</testsuite></testsuites>")
        return str(tmp_path / name)

    there = report("there.xml", test_same="passed", test_red_there="failure", test_only_there="passed")
    here = report("here.xml", test_same="passed", test_red_there="passed", test_skipped_here="skipped")
    assert remote.main(["compare", there, here]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "tests.test_a::test_only_there: passed / not run",
        "tests.test_a::test_red_there: failure / passed",
        "tests.test_a::test_skipped_here: not run / skipped",
        "3 test(s) differ"]
    assert remote.main(["compare", here, here]) == 0
    assert remote.main(["nonsense"]) == 2


def test_the_client_and_the_runner_agree_on_what_a_test_file_is() -> None:
    assert remote.TEST_FILE.pattern == runner.TEST_FILE.pattern
    assert remote.RUNNER_SRC == runner.SRC


# ── the real runner on the other side ───────────────────────────────────────

def test_the_real_runner_takes_the_job_and_its_answer_is_read(
        lab: Lab, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One job format and one result format: the client's job through the real guard to
    the real runner, whose container is a stand-in that leaves real reports."""
    client = Client(lab, tmp_path, shards=2, claimWait=20)
    rig = Rig(lab, tmp_path)
    rig.plan(real=True, covered={SOURCE: [1, 3]})
    monkeypatch.setenv("HG_PUSHER", "runner-1")     # the runner's pushes; the client's own
    said: list[str] = []                            # are made as agent-a (Client.run)
    assert client.run(sleep=lambda _s: said.append(rig.once())) == 0
    assert [line.split(":")[0][-7:] for line in said if line.startswith("ran ")] == [
        "shard 0", "shard 1"]
    assert client.passed() == ALL and client.covered() == [1, 3]
    assert "2 shard(s): 2 on runners (runner-1; Python 3.11.9), 0 here" in client.said
    assert "stand-in docker: ran " in client.log.read_text()
    assert client.left_behind() == []
