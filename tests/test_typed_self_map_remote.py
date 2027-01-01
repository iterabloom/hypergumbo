# SPDX-License-Identifier: AGPL-3.0-or-later
"""The typed self-map on a runner: what is sent, and what each answer is worth.

``scripts/lib/self_map_remote.py`` is driven in-process from a clone of the homelab
harness's repository, which has the real hooks, with a stand-in runner that claims and
answers as each case says. The job file, ``tests/typed_self_map_job.py``, is run by a real
pytest in a scratch checkout with a stand-in ``typed-self-map``. No map is built here.

What is pinned: only a verdict of the script (``PASS`` with exit 0, ``FAIL`` with exit 1) on
the commit that was sent is a verdict; everything else says "run it here" (90) with its
reason, a kill for memory and a refusal to start among them; the job is an ordinary test
job, which the runner's own check lets through; the carried tools are this machine's, at the
pinned version, and are out of the tree before the map is made; nothing is left behind.
"""
# covers: scripts/typed-self-map-remote
# covers: scripts/lib/self_map_remote.py
# covers: tests/typed_self_map_job.py

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import quoteattr

import pytest
from _homelab_harness import Lab, make_lab
from hglab import gitio, runner

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts" / "lib"))
import self_map_remote as there  # noqa: E402 -- after the path

PASS = "typed self-map: PASS: self-tree-validation rc=0; map built in 700 s"
PIN = f'SCIP_PYTHON_PINNED_VERSION = "{there.pinned_version(REPO)}"\n'


class Runner:
    """Claims the one shard and answers; ``result`` and ``told`` override what it says."""

    def __init__(self, lab: Lab, tmp: Path, *, claims: bool = True, answers: bool = True,
                 junit: str | None = None, result: dict[str, Any] | None = None,
                 **told: str) -> None:
        self.lab, self.tmp, self.claims, self.answers = lab, tmp, claims, answers
        self.junit, self.result = junit, result or {}
        self.told = {"exit": "0", "verdict": PASS, "log:reach.log": "all reached\n", **told}
        self.job: dict[str, Any] = {}
        self.files: list[str] = []

    def look(self, _seconds: float) -> None:
        for ref in [r for r in self.lab.refs() if r.startswith("refs/jobs/")]:
            space = ref.removeprefix("refs/jobs/")
            commit = self.lab.ref(f"refs/scratch/{space}")
            if self.job or not self.claims:
                return
            self.job = json.loads(self.lab.show(ref))
            self.files = gitio.git(self.lab.bare, "ls-tree", "-r", "--name-only", commit).split()
            blob = gitio.store_blob(self.lab.bare, "{}\n")
            gitio.git(self.lab.bare, "update-ref", f"refs/claims/{space}/0", blob)
            if not self.answers:
                return
            properties = "".join(f"<property name={quoteattr(k)} value={quoteattr(v)}/>"
                                 for k, v in self.told.items())
            junit = self.junit if self.junit is not None else (
                f'<testsuites><testsuite><testcase name="t"><properties>{properties}'
                "</properties></testcase></testsuite></testsuites>")
            entries = []
            for name, text in (("result.json", json.dumps({
                    "machine": "box-1", "commit": commit, "exit": 0, **self.result})),
                    ("junit.xml", junit)):
                entries.append(f"100644 blob {gitio.store_blob(self.lab.bare, text)}\t{name}")
            tree = gitio.git(self.lab.bare, "mktree", stdin="\n".join(entries) + "\n")
            made = gitio.git(self.lab.bare, "-c", "user.name=r", "-c", "user.email=r@example.invalid",
                             "commit-tree", tree, "-m", "result")
            gitio.git(self.lab.bare, "update-ref", f"refs/results/{space}/0", made)


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lab:
    return make_lab(tmp_path, monkeypatch)


class Sender:
    def __init__(self, lab: Lab, tmp: Path, **config: Any) -> None:
        self.lab, self.tmp, self.logs = lab, tmp, tmp / "logs"
        self.clone = lab.clone("agent-a")
        self.clone.commit({"README.md": "x\n", ".gitignore": "ignored\n"}, "a repository")
        for key, value in {"remote": str(lab.bare), "remoteId": "agent-a", "claimWait": 0.4,
                           "poll": 0.02, "resultWait": 2, **config}.items():
            if value is not None:
                self.clone.git("config", "--local", f"smart-test.{key}", str(value))
        self.tools = tmp / "tools.tar.xz"
        self.tools.write_bytes(b"tools\x00\r\n")
        self.said = ""

    def run(self, box: Runner | None = None, **kwargs: Any) -> int:
        out = io.StringIO()
        try:
            return there.run(["--repo-root", str(self.clone.path), "--log-dir", str(self.logs)],
                             env={**os.environ, "HG_PUSHER": "agent-a"}, out=out,
                             sleep=box.look if box else (lambda _s: None),
                             **{"pack": lambda _r, _e: self.tools, **kwargs})
        finally:
            self.said = out.getvalue()
            assert not [r for r in self.lab.refs()
                        if r.startswith(("refs/jobs/", "refs/scratch/"))], "left behind"


@pytest.fixture
def sender(lab: Lab, tmp_path: Path) -> Sender:
    return Sender(lab, tmp_path)


def test_a_pass_there_is_a_pass_and_names_the_machine(sender: Sender, lab: Lab,
                                                      tmp_path: Path) -> None:
    (sender.clone.path / "new.txt").write_text("work in progress\n")
    box = Runner(lab, tmp_path)
    assert sender.run(box) == 0, sender.said
    assert sender.said.splitlines()[-1] == f"{PASS} [on box-1]"
    assert (sender.logs / "verdict.txt").read_text() == f"{PASS} [on box-1]\n"
    assert (sender.logs / "reach.log").read_text() == "all reached\n"
    assert (sender.logs / "commit.txt").read_text().strip() == gitio.git(
        sender.clone.path, "rev-parse", "HEAD")
    assert {"README.md", "new.txt", there.BOX} <= set(box.files)
    assert not (sender.clone.path / there.BOX).exists()
    assert "new.txt" in gitio.git(sender.clone.path, "status", "--porcelain", "-uall")


def test_the_job_is_an_ordinary_test_job_the_runner_lets_through(sender: Sender, lab: Lab,
                                                                 tmp_path: Path) -> None:
    box = Runner(lab, tmp_path)
    sender.run(box)
    assert box.job == {"shards": [[there.JOB]], "deselect": []}
    assert runner.checked_shard(box.job, 0) == ([there.JOB], [])
    assert (REPO / there.JOB).is_file()


def test_a_red_gate_there_is_a_failure(sender: Sender, lab: Lab, tmp_path: Path) -> None:
    red = "typed self-map: FAIL: self-tree-validation rc=1"
    assert sender.run(Runner(lab, tmp_path, exit="1", verdict=red)) == 1
    assert sender.said.splitlines()[-1] == f"{red} [on box-1]"


@pytest.mark.parametrize(("status", "verdict"), [
    ("1", "typed self-map: KILLED: the map build ended on signal 9 after 60 s"),
    ("1", "typed self-map: FAIL: reachability rc=1; THE MAP HAS NO TYPED PASS: if"),
    ("2", "typed self-map: NOT RUN: 900 MB of memory available"),
    ("75", "typed self-map: GAVE UP: a pre-PR run of another checkout was still going"),
    ("0", ""), ("0", "typed self-map: FAIL: x"), ("1", PASS), ("1", "bash: not found"),
])
def test_what_is_no_verdict_on_the_change_is_run_here(
        sender: Sender, lab: Lab, tmp_path: Path, status: str, verdict: str) -> None:
    assert sender.run(Runner(lab, tmp_path, exit=status, verdict=verdict)) == there.DECLINED
    assert f"box-1 came to no verdict (exit {status})" in sender.said, sender.said
    assert not (sender.logs / "verdict.txt").exists()


@pytest.mark.parametrize(("box", "why"), [
    ({"claims": False}, "no runner took it within 0 s"),
    ({"answers": False}, "did not answer within 2 s"),
    ({"result": {"machine_failure": "no package cache"}}, "box-1 could not run it: no package cache"),
    ({"result": {"commit": "0" * 40}}, "box-1 answered for another commit"),
    ({"junit": "<not xml"}, "not one this version reads"),
    ({"junit": "<testsuites/>"}, "not one this version reads"),
])
def test_no_answer_to_be_had_is_run_here(sender: Sender, lab: Lab, tmp_path: Path,
                                         box: dict[str, Any], why: str) -> None:
    assert sender.run(Runner(lab, tmp_path, **box)) == there.DECLINED
    assert why in sender.said.splitlines()[-1], sender.said


def test_a_clone_with_no_runners_and_a_repository_that_refuses(lab: Lab, tmp_path: Path) -> None:
    alone = Sender(lab, tmp_path, remote=None)
    assert alone.run() == there.DECLINED
    assert "no runners are configured" in alone.said
    alone.clone.git("config", "--local", "smart-test.remote", str(tmp_path / "nowhere"))
    assert alone.run() == there.DECLINED
    assert "could not be pushed" in alone.said


# ── the tools ───────────────────────────────────────────────────────────────

def _installed(tmp_path: Path, version: str) -> tuple[Path, dict[str, str]]:
    """A checkout that pins a version, and an npm prefix with scip-python and a node."""
    repo = tmp_path / "pins"
    (repo / there.PIN_FILE).parent.mkdir(parents=True)
    (repo / there.PIN_FILE).write_text(PIN)
    package = tmp_path / "npm" / "lib" / "scip-python"
    (package / "node_modules" / "dep").mkdir(parents=True)
    (package / "node_modules" / "dep" / "a.js").write_text("1\n")
    (package / "package.json").write_text(json.dumps({"version": version}))
    (package / "index.js").write_text("#!/usr/bin/env node\n")
    (package / "index.js").chmod(0o755)
    bindir = tmp_path / "npm" / "bin"
    bindir.mkdir()
    (bindir / "scip-python").symlink_to(package / "index.js")
    (bindir / "node").write_text('#!/bin/sh\necho "node ran $*"\n')
    (bindir / "node").chmod(0o755)
    return repo, {"PATH": str(bindir), "XDG_CACHE_HOME": str(tmp_path / "xdg")}


def test_the_tools_are_this_machines_and_the_same_bytes_each_time(tmp_path: Path) -> None:
    repo, env = _installed(tmp_path, there.pinned_version(REPO))
    packed = there.pack_tools(repo, env)
    first = packed.read_bytes()
    assert there.pack_tools(repo, env) == packed and packed.read_bytes() == first
    packed.unlink()
    assert there.pack_tools(repo, env).read_bytes() == first
    assert [p.name for p in packed.parent.iterdir()] == [packed.name]
    with tarfile.open(packed) as archive:
        archive.extractall(tmp_path / "out", filter="data")
    done = subprocess.run([str(tmp_path / "out" / "bin" / "scip-python"), "index", "."],
                          capture_output=True, text=True, check=False)
    assert done.stdout.startswith("node ran ") and done.stdout.endswith("/scip-python/index.js index .\n")
    assert (tmp_path / "out" / "scip-python" / "node_modules" / "dep" / "a.js").is_file()


@pytest.mark.parametrize(("break_it", "why"), [
    ("version", "the repository pins"), ("path", "not both on PATH"), ("pin", "names no pinned version"),
    ("package", "not scip-python as npm installs it"), ("deps", "are not beside it"),
    ("machine", "the runners are Linux on x86_64"),
])
def test_tools_a_runner_cannot_use_are_not_sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                break_it: str, why: str) -> None:
    repo, env = _installed(tmp_path, "0.0.1" if break_it == "version" else there.pinned_version(REPO))
    package = tmp_path / "npm" / "lib" / "scip-python"
    if break_it == "path":
        env["PATH"] = str(tmp_path)
    elif break_it == "pin":
        (repo / there.PIN_FILE).write_text("")
    elif break_it == "package":
        (package / "package.json").unlink()
    elif break_it == "deps":
        shutil.rmtree(package / "node_modules")
    elif break_it == "machine":
        monkeypatch.setattr(there.platform, "machine", lambda: "arm64")
    with pytest.raises(there.Unavailable, match=why):
        there.pack_tools(repo, env)


# ── the job file ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("status", [0, 1])
def test_the_job_runs_the_commits_script_without_the_tools_in_the_tree(
        tmp_path: Path, status: int) -> None:
    repo, env = _installed(tmp_path, there.pinned_version(REPO))
    (repo / there.BOX).parent.mkdir()
    shutil.copy2(there.pack_tools(repo, env), repo / there.BOX)
    (repo / "tests").mkdir()
    shutil.copy2(REPO / there.JOB, repo / "tests")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "typed-self-map").write_text(
        '#!/bin/bash\nmkdir -p "$2"; cd "$(dirname "$0")/.."\n'
        '{ ls -A; env | grep -E "^(COV_|COVERAGE_|PYTEST_|SMART_TEST_|PYTHONPATH)"; scip-python index; } '
        '> "$2/run.log"\n'
        f'echo "typed self-map: {"FAIL" if status else "PASS"}: <&>"; exit {status}\n')
    junit = tmp_path / "junit.xml"
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", str(repo),
         f"--junit-xml={junit}", there.JOB], cwd=repo, capture_output=True, text=True,
        check=False, env={**os.environ, "COVERAGE_X": "1", "SMART_TEST_ACTIVE": "1",
                          "PYTHONPATH": str(tmp_path)})
    assert done.returncode == status, done.stdout + done.stderr
    told = {p.get("name"): p.get("value") for p in
            there.ET.parse(junit).getroot().iter("property")}
    assert told["exit"] == str(status)
    assert told["verdict"] == f"typed self-map: {'FAIL' if status else 'PASS'}: <&>"
    run_log = told["log:run.log"]
    assert "node ran" in run_log and "scripts" in run_log
    for absent in (".hg-self-map-tools", "COVERAGE_X", "SMART_TEST_", "PYTEST_", "PYTHONPATH"):
        assert absent not in run_log, run_log


def test_a_test_run_never_collects_the_job() -> None:
    """It would start a half-hour build in every run of ``tests/``."""
    name = Path(there.JOB).name
    assert not name.startswith("test_") and not name.endswith("_test.py")


def test_the_command_line_answers_90_where_there_is_no_runner(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    done = subprocess.run([sys.executable, str(REPO / "scripts" / "typed-self-map-remote"),
                           "--repo-root", str(repo), "--log-dir", str(tmp_path / "logs")],
                          capture_output=True, text=True, check=False)
    assert done.returncode == there.DECLINED, done.stderr
    assert "no runners are configured" in done.stdout
