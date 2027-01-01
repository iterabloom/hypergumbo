# SPDX-License-Identifier: AGPL-3.0-or-later
"""A throwaway homelab repository for the tests of ``scripts/homelab``.

:class:`Lab` is the whole arrangement the real scripts are installed into, in a
temporary directory: a bare repository with the real ``pre-receive`` and ``post-receive``
installed as its hooks (symlinks to the scripts under test), a settings file, a seeded
trunk, and clones that push as the owner, an agent or a runner. A push here is a real
``git push`` over git's local transport, so the hooks run as they do for a push over
SSH; the one variable the SSH server would set from the pusher's key, ``HG_PUSHER``, is
set on the pushing process instead.

Two things are replaced, each by a small script the settings name:

* the command that runs a pipeline (``woodpecker exec`` under Docker in the real
  arrangement). The stand-in records how it was called and the state of the clone it was
  given, then writes the result a test chose with :meth:`Lab.plan`;
* the scheduled-run gate, unless a test asks for the installed one
  (:meth:`Lab.use_the_real_gate`). The trunk carries a hostile copy of the gate, which
  must never run (:meth:`Lab.trunk_gate_ran`).

Everything else is the code under test: the guard, the hook, the queue, the worker and
the cleanup, on real git objects.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
HOMELAB = REPO_ROOT / "scripts" / "homelab"
if str(HOMELAB) not in sys.path:
    sys.path.insert(0, str(HOMELAB))

from hglab import config as lab_config  # noqa: E402
from hglab import gitio, hooks, jobqueue, runner, worker  # noqa: E402

#: git, cut off from the machine's own settings and given an identity.
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
    "GIT_AUTHOR_NAME": "A Tester", "GIT_AUTHOR_EMAIL": "tester@example.invalid",
    "GIT_COMMITTER_NAME": "A Tester", "GIT_COMMITTER_EMAIL": "tester@example.invalid",
}
PUSHERS = {"owner": "owner", "agent-a": "agent", "agent-b": "agent",
           "runner-1": "runner", "runner-2": "runner"}
#: The last matching line decides, as on GitHub: ``gov/free/`` is taken back out.
CODEOWNERS = "/GOVERNED.md @owner\n/gov/ @owner\n/gov/free/\n"
TRUNK_PIPELINE = "steps:\n  - name: pytest\n    commands:\n      - echo the trunk's pipeline\n"

HOSTILE_GATE = """#!/usr/bin/env python3
import sys
open({marker!r}, "w").write("the trunk's copy of the gate was executed\\n")
sys.exit(0)
"""

RUN_STUB = r'''
import json, subprocess, sys
from pathlib import Path

here = Path(__file__).resolve().parent
argv = sys.argv[1:]
split = argv.index("--")
own, rest = argv[:split], argv[split + 1:]
opt = {own[i]: own[i + 1] for i in range(0, len(own), 2)}
plan = json.loads((here / "plan.json").read_text())
branch = rest[rest.index("--commit-refspec") + 1].rsplit(":", 1)[0]
plan = {**plan, **plan.get("by_branch", {}).get(branch, {})}
# A plan for one workflow file, chosen by a phrase that file holds.
for phrase, its_plan in (plan.get("by_pipeline") or {}).items():
    if phrase in Path(rest[-1]).read_text():
        plan = {**plan, **its_plan}
clone = Path(rest[rest.index("--repo-path") + 1])

def git(*args):
    return subprocess.run(["git", "-C", str(clone), *args], capture_output=True,
                          text=True).stdout.strip()

objects = [p for p in (clone / ".git" / "objects").rglob("*") if p.is_file()]
record = {"argv": rest, "branch": branch, "head": git("rev-parse", "HEAD"),
          "run_id": opt.get("--run-id"), "objects": len(objects),
          "objects_shared": sum(1 for p in objects if p.stat().st_nlink > 1),
          "trunk": git("rev-parse", "refs/heads/dev"),
          "origin": git("remote", "get-url", "origin"),
          "clean": git("status", "--porcelain") == "",
          "pipeline": Path(rest[-1]).read_text(), "machine": opt.get("--machine")}
with (here / "runs.jsonl").open("a") as handle:
    handle.write(json.dumps(record) + "\n")
if plan.get("move_trunk_to"):
    subprocess.run(["git", "-C", plan["bare"], "update-ref", "refs/heads/dev",
                    plan["move_trunk_to"]], check=True)
directory = clone / ".ci-run" / "outcomes"
for step, text in (plan.get("outcomes") or {}).items():
    directory.mkdir(parents=True, exist_ok=True)
    (directory / step).write_text(text + "\n")
for step, target in (plan.get("outcome_links") or {}).items():
    directory.mkdir(parents=True, exist_ok=True)
    (directory / step).symlink_to(target)
for step in plan.get("outcome_pipes") or []:
    import os
    directory.mkdir(parents=True, exist_ok=True)
    os.mkfifo(directory / step)
if plan.get("leave_locked"):
    import os
    locked = clone / "locked" / "inner"
    locked.mkdir(parents=True)
    (locked / "file.txt").write_text("left by a step\n")
    os.chmod(locked, 0o500)
    os.chmod(locked.parent, 0o500)
if plan.get("leave_deep"):
    import os
    deep = str(clone)
    for _ in range(int(plan["leave_deep"])):     # one level at a time: makedirs recurses
        deep += "/d"
        os.mkdir(deep)
if plan.get("lock_root"):
    import os
    os.chmod(clone, 0)
if plan.get("plant_link_to"):
    (clone / "planted").symlink_to(plan["plant_link_to"])
if plan.get("outcomes_is_a_link_to"):
    (clone / ".ci-run").mkdir(exist_ok=True)
    directory.symlink_to(plan["outcomes_is_a_link_to"])
Path(opt["--log"]).write_text(plan.get("log", "the run's log\n"))
if not plan.get("no_result"):
    Path(opt["--result"]).write_text(json.dumps({
        "exit": plan.get("exit", 0), "steps": plan.get("steps", {}),
        "machine_failure": plan.get("machine_failure", ""),
        "cli_version": "stub-cli 1", "image_digest": "sha256:stub"}))
'''

GATE_STUB = r'''
import json, sys
from pathlib import Path

here = Path(__file__).resolve().parent
calls = here / "gate-calls.jsonl"
count = len(calls.read_text().splitlines()) if calls.exists() else 0
with calls.open("a") as handle:
    handle.write(json.dumps({"argv": sys.argv[1:]}) + "\n")
answers = json.loads((here / "gate.json").read_text())
answer = answers[min(count, len(answers) - 1)]
print(answer.get("say", ""))
sys.exit(answer.get("exit", 0))
'''


def _run(cwd: Path, *args: str, env: dict[str, str] | None = None,
         stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(cwd), *args], env=env, input=stdin,
                          capture_output=True, text=True, check=False)


class Clone:
    """One pusher's clone of the lab's repository."""

    def __init__(self, lab: "Lab", path: Path, pusher: str | None) -> None:
        self.lab, self.path, self.pusher = lab, path, pusher

    def git(self, *args: str, check: bool = True,
            pusher: str | None = "") -> subprocess.CompletedProcess[str]:
        """Run git here. Pushes carry this clone's pusher unless ``pusher`` says another
        (``None`` for none at all)."""
        env = dict(os.environ)
        env.pop(lab_config.PUSHER_VARIABLE, None)
        who = self.pusher if pusher == "" else pusher
        if who is not None:
            env[lab_config.PUSHER_VARIABLE] = who
        done = _run(self.path, *args, env=env)
        if check:
            assert done.returncode == 0, f"git {' '.join(args)}: {done.stderr}"
        return done

    def start(self, branch: str, base: str = "origin/dev") -> None:
        """A new local branch at ``base``, after a fetch."""
        self.git("fetch", "--quiet", "--prune", "origin")
        self.git("checkout", "--quiet", "-B", branch, base)

    def commit(self, files: dict[str, str | None] | None = None,
               message: str = "a change") -> str:
        """Write (or, for ``None``, remove) files and commit; the new commit."""
        for name, text in (files or {}).items():
            target = self.path / name
            if text is None:
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
        self.git("add", "--all")
        self.git("commit", "--quiet", "--allow-empty", "-m", message)
        return self.sha()

    def sha(self, rev: str = "HEAD") -> str:
        return self.git("rev-parse", rev).stdout.strip()

    def push(self, *refspecs: str, force: bool = False,
             pusher: str | None = "") -> subprocess.CompletedProcess[str]:
        """``git push origin <refspecs>``; the caller reads the outcome.

        ``force`` replaces what is there. For a branch that is done the way a client of
        this repository must do it: the repository refuses every non-fast-forward push
        to a branch (``receive.denyNonFastForwards``), so the branch is removed first
        and pushed again. Other refs take a forced push as anywhere."""
        if force:
            for spec in refspecs:
                target = spec.split(":", 1)[-1]
                if target.startswith("refs/heads/"):
                    self.git("push", "--quiet", "origin", f":{target}", check=False, pusher=pusher)
        args = ["push", "--quiet", *(["--force"] if force else []), "origin", *refspecs]
        return self.git(*args, check=False, pusher=pusher)

    def work(self, branch: str, files: dict[str, str | None], message: str = "a change",
             base: str = "origin/dev") -> str:
        """Start ``branch``, commit ``files`` on it and push it; the tip."""
        self.start(branch, base)
        tip = self.commit(files, message)
        done = self.push(f"HEAD:refs/heads/{branch}")
        assert done.returncode == 0, done.stderr
        return tip

    def approve(self, commit: str) -> subprocess.CompletedProcess[str]:
        """Push ``refs/approvals/<commit>`` at that commit, as this clone's pusher."""
        self.git("fetch", "--quiet", "origin")
        return self.push(f"{commit}:refs/approvals/{commit}")


class Lab:
    """The bare repository, its hooks, its settings and its stand-ins."""

    def __init__(self, tmp: Path, **settings: Any) -> None:
        self.tmp = tmp
        self.bare = tmp / "repo.git"
        self.state = tmp / "state"
        self.work = tmp / "work"
        self.stubs = tmp / "stubs"
        self.config_file = tmp / "config.json"
        self.stubs.mkdir()
        (self.stubs / "run.py").write_text(RUN_STUB)
        (self.stubs / "gate.py").write_text(GATE_STUB)
        self.settings: dict[str, Any] = {
            "repo": str(self.bare), "state_dir": str(self.state), "work_dir": str(self.work),
            "pushers": dict(PUSHERS), "machine": "lab-machine",
            "run_command": [sys.executable, str(self.stubs / "run.py")],
            "gate_command": [sys.executable, str(self.stubs / "gate.py"), "{tip}", "{trunk}"],
            "claim_wait_seconds": 0, "result_wait_seconds": 0.3,
            # This machine's own pipelines, clock and memory decide nothing in a test.
            "pipelines_check": [], "scheduled_starts": [], "run_memory_mb": 0,
            "pipelines_look_seconds": 0,
        }
        self.set(**settings)
        self.plan()
        self.gate({"exit": 0, "say": "scheduled gate: the full suite passed"})

        done = subprocess.run(["git", "init", "--quiet", "--bare", "--initial-branch=dev",
                               str(self.bare)], capture_output=True, text=True, check=False)
        assert done.returncode == 0, done.stderr
        for hook in ("pre-receive", "post-receive"):
            (self.bare / "hooks" / hook).symlink_to(HOMELAB / hook)
        gitio.git(self.bare, "config", "receive.fsckObjects", "true")
        # As the repository this stands in for is made (``git init --bare --shared``,
        # for the several accounts that push to it): git then refuses every
        # non-fast-forward push to a branch, forced or leased. A caller that replaces
        # a branch must remove it and push again.
        gitio.git(self.bare, "config", "receive.denyNonFastForwards", "true")
        self._clones = 0
        seed = tmp / "seed"
        subprocess.run(["git", "init", "--quiet", "--initial-branch=dev", str(seed)],
                       capture_output=True, text=True, check=True)
        seeder = Clone(self, seed, None)
        seeder.commit({
            "README.md": "a repository\n", "CODEOWNERS": CODEOWNERS,
            "GOVERNED.md": "the rules\n", "src/app.py": "print('hello')\n",
            ".woodpecker/woodpecker.yml": TRUNK_PIPELINE,
            # What a merged change could have made of the trunk's copy of the gate. The
            # worker runs the INSTALLED gate; this one must never run.
            "scripts/scheduled-gate": HOSTILE_GATE.format(marker=str(self.tmp / "TRUNK-GATE-RAN")),
        }, "the first commit")
        self.bring(seed, "dev")

    # ── settings and stand-ins ──────────────────────────────────────────────

    def set(self, **settings: Any) -> None:
        self.settings.update(settings)
        self.config_file.write_text(json.dumps(self.settings))

    def config(self) -> lab_config.Config:
        return lab_config.load(self.config_file)

    def plan(self, **plan: Any) -> None:
        """What the next runs find. With nothing said: lint and pytest ran and passed."""
        plan.setdefault("steps", {"lint": 0, "pytest": 0})
        plan.setdefault("bare", str(self.bare))
        (self.stubs / "plan.json").write_text(json.dumps(plan))

    def gate(self, *answers: dict[str, Any]) -> None:
        """The stand-in gate's answers, one for each call; the last one repeats."""
        (self.stubs / "gate.json").write_text(json.dumps(list(answers)))

    def use_the_real_gate(self) -> None:
        """Run ``scripts/scheduled-gate`` as installed, as the real arrangement does."""
        self.set(gate_command=[])

    def trunk_gate_ran(self) -> bool:
        """Whether the trunk's own (hostile) copy of the gate was ever executed."""
        return (self.tmp / "TRUNK-GATE-RAN").exists()

    def runs(self) -> list[dict[str, Any]]:
        return jobqueue.read_records(self.stubs / "runs.jsonl")

    def gate_calls(self) -> list[dict[str, Any]]:
        return jobqueue.read_records(self.stubs / "gate-calls.jsonl")

    # ── the repository ──────────────────────────────────────────────────────

    def clone(self, pusher: str | None) -> Clone:
        self._clones += 1
        path = self.tmp / f"clone-{self._clones}-{pusher or 'nobody'}"
        done = subprocess.run(["git", "clone", "--quiet", str(self.bare), str(path)],
                              capture_output=True, text=True, check=False)
        assert done.returncode == 0, done.stderr
        return Clone(self, path, pusher)

    def bring(self, source: Path, branch: str) -> None:
        """Set a branch here from another repository, as the sync job does: a fetch into
        the bare repository, which runs no hook."""
        done = _run(self.bare, "fetch", "--quiet", str(source),
                    f"+refs/heads/{branch}:refs/heads/{branch}")
        assert done.returncode == 0, done.stderr

    def ref(self, name: str) -> str:
        return gitio.resolve(self.bare, name)

    def refs(self) -> dict[str, str]:
        return gitio.refs_under(self.bare, "refs/")

    def show(self, spec: str) -> str:
        return gitio.git(self.bare, "show", spec)

    def dev(self) -> str:
        return self.ref("refs/heads/dev")

    def note(self, commit: str) -> dict[str, Any] | None:
        done = _run(self.bare, "notes", "--ref", worker.NOTES_REF, "show", commit)
        if done.returncode != 0:
            return None
        note: dict[str, Any] = json.loads(done.stdout)
        return note

    def result(self, branch: str) -> dict[str, Any]:
        result: dict[str, Any] = json.loads(self.show(f"refs/results/heads/{branch}:result.json"))
        return result

    def publish_verdict(self, status: str, red: tuple[str, ...] = ()) -> None:
        """Put a full-suite verdict on ``badges``, judged at the trunk's present commit."""
        source = self.clone(None)
        source.git("checkout", "--quiet", "-B", "badges", "origin/dev")
        steps = [{"name": name, "result": "failed"} for name in red] or [
            {"name": "pytest-full", "result": "passed"}]
        source.commit({"scheduled/full-suite.json": json.dumps({
            "status": status, "commit": self.dev(), "steps": steps,
            "finished_at": "2026-01-01T00:00:00Z", "url": "https://ci.example.invalid/1"})},
            "verdict")
        self.bring(source.path, "badges")

    # ── the worker ──────────────────────────────────────────────────────────

    def queue(self) -> list[dict[str, Any]]:
        return [jobqueue.read(path) for path in jobqueue.pending(self.state)]

    def drain(self) -> list[worker.Outcome]:
        return worker.drain(self.config())

    def states(self) -> list[str]:
        """Drain the queue; the state each entry came to."""
        return [outcome.state for outcome in self.drain()]

    def log(self) -> list[dict[str, Any]]:
        return jobqueue.read_records(worker.log_file(self.config()))

    def approvals(self) -> list[dict[str, Any]]:
        return jobqueue.read_records(hooks.approvals_record(self.state))


def make_lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **settings: Any) -> Lab:
    """A fresh lab, with git cut off from the machine's settings for the whole test and
    the scripts pointed at the lab's settings file."""
    for name, value in GIT_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv(lab_config.PUSHER_VARIABLE, raising=False)
    lab = Lab(tmp_path, **settings)
    monkeypatch.setenv("HG_HOMELAB_CONFIG", str(lab.config_file))
    return lab


# ── a runner, with a stand-in Docker ────────────────────────────────────────
#: Stands in for ``docker`` on a runner: records how it was called, and leaves what a
#: test container would leave (``docker-plan.json`` beside it says what). Run by the
#: interpreter the tests run under, which has ``coverage``.
FAKE_DOCKER = r'''#!@PYTHON@
import json, subprocess, sys
from pathlib import Path

here = Path(__file__).resolve().parent
plan_file = here / "docker-plan.json"
plan = json.loads(plan_file.read_text()) if plan_file.exists() else {}
argv = sys.argv[1:]
with (here / "docker.jsonl").open("a") as handle:
    handle.write(json.dumps(argv) + "\n")
if argv[:2] == ["image", "inspect"]:
    name = argv[-1]
    if "RepoDigests" in argv[argv.index("--format") + 1]:
        print(json.dumps(plan.get("digests", {}).get(name, [])))
    else:
        print(plan.get("image_id", "sha256:image-one"))
    sys.exit(0)
if argv[0] == "pull":
    sys.exit(plan.get("pull_exit", 0))
if argv[0] in ("tag", "rm"):
    sys.exit(0)
assert argv[0] == "run", argv
mounts = {}
for index, arg in enumerate(argv):
    if arg == "-v":
        host, inside, *mode = argv[index + 1].split(":")
        mounts[inside] = (Path(host), mode)
mode, out, env = argv[-1], mounts["/out"][0], mounts["/env"][0]
print(f"stand-in docker: {mode}")
if mode == "prepare":
    code = plan.get("prepare_exit", 0)
    if code == 0:
        (env / "python.txt").write_text("Python 3.11.9\n")
    sys.exit(code)
files = (out / "files.txt").read_text().split()
head = subprocess.run(["git", "-C", str(mounts["/work/src"][0]), "rev-parse", "HEAD"],
                      capture_output=True, text=True).stdout.strip()
with (here / "seen.jsonl").open("a") as handle:
    handle.write(json.dumps({"head": head, "files": files,
                             "deselect": (out / "deselect.txt").read_text(),
                             "install": (out / "install.sh").read_text()}) + "\n")
if plan.get("real"):
    # What a real test container leaves: a junit report with one test per file, and
    # coverage data naming files under the container's checkout.
    import coverage
    failing = set(plan.get("failing", []))
    cases = "".join(
        f'<testcase classname="{f[:-3].replace("/", ".")}" name="test_it" time="0.5">'
        + ('<failure message="boom">boom</failure>' if f in failing else "") + "</testcase>"
        for f in files)
    (out / "junit.xml").write_text(
        f'<testsuites><testsuite name="pytest" tests="{len(files)}" errors="0" skipped="0" '
        f'failures="{len(failing & set(files))}">{cases}</testsuite></testsuites>\n')
    data = coverage.CoverageData(basename=str(out / "coverage.db"))
    data.add_lines({"/work/src/" + name: lines for name, lines in plan["covered"].items()})
    data.write()
    print("stand-in docker: ran " + " ".join(files))
    sys.exit(1 if failing & set(files) else 0)
if plan.get("junit", True):
    (out / "junit.xml").write_text("<testsuites>" + " ".join(files) + "</testsuites>\n")
(out / "coverage.db").write_bytes(b"coverage of " + " ".join(files).encode())
print("x" * plan.get("chatter", 0))
sys.exit(plan.get("test_exit", 0))
'''


class Rig:
    """One runner: its settings, its stand-in Docker, and what that Docker saw."""

    def __init__(self, lab: Lab, tmp: Path, name: str = "runner-1", **settings: Any) -> None:
        self.lab, self.dir = lab, tmp / name
        self.dir.mkdir()
        self.docker = self.dir / "docker"
        self.docker.write_text(FAKE_DOCKER.replace("@PYTHON@", sys.executable))
        self.docker.chmod(0o755)
        self.values: dict[str, Any] = {
            "remote": str(lab.bare), "work_dir": str(self.dir / "work"),
            "cache_dir": str(self.dir / "cache"), "machine": name,
            "docker": str(self.docker), "git_seconds": 60,
            "run_command": [sys.executable, str(lab.stubs / "run.py")], **settings}

    def settings(self, **more: Any) -> runner.Settings:
        return runner.settings_from({**self.values, **more})

    def plan(self, **plan: Any) -> None:
        (self.dir / "docker-plan.json").write_text(json.dumps(plan))

    def _lines(self, name: str) -> list[Any]:
        path = self.dir / name
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def calls(self, verb: str = "run") -> list[list[str]]:
        return [argv for argv in self._lines("docker.jsonl") if argv[0] == verb]

    def seen(self) -> list[dict[str, Any]]:
        return self._lines("seen.jsonl")

    def once(self, **more: Any) -> str:
        return runner.once(self.settings(**more))
