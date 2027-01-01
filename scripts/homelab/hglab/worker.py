# SPDX-License-Identifier: AGPL-3.0-or-later
"""The worker: test a pushed branch, then move the trunk, or say why not.

ONE worker runs on the machine that holds the repository (one lock, :func:`main`), and
takes the queue in the order of arrival, one entry at a time. That is what makes a
chain of greens mean something: each run tests a branch tip that already contains the
trunk, the trunk only ever fast-forwards, and nothing else moves it while a run is
under way, so the tree that was tested is the tree that is merged.

WHAT HAPPENS TO A BRANCH (:func:`process_branch`), and the state each ending records:

1. ``superseded``: the branch has moved or gone since this entry was queued. A later
   entry carries its newer tip.
2. ``stale``: the tip does not contain the trunk. Found BEFORE any test, so no run is
   spent on a tree that cannot be merged. The pusher rebases and pushes again.
3. ``no-changes``: the tip changes no file against the trunk. Refused, never run: the
   pipeline tool reads an empty changed-files list as one file with an empty name,
   leaves most steps out, and exits 0.
4. ``fallback``: the branch changes a file under ``.woodpecker/``. Not run here. The
   pipeline file is read from the TRUNK, never from the branch, because a pushed
   pipeline could ask for a privileged container or a host volume on whichever machine
   runs it; a change to it is tested by the server, as a pull request.
5. ``blocked-scheduled-red``: the scheduled-run gate refuses (asked before the run, so a
   blocked change costs no run, and again before the trunk moves).
   ``waiting``, which is no ending: a change to code, and this machine has no room for
   its tests now (:mod:`hglab.room`: a scheduled run is under way or about to start, or
   memory is short). The entry stays in the queue, the entries behind it are taken, and
   it is asked again at every look. ``refs/waiting/worker`` holds why, for its pusher:
   not the branch's result ref, where every word is read as an ending.
6. The run. A job is offered to the runners (``refs/jobs/worker/<n>``); if none claims
   it in time, or the one that did is lost, it is run on this machine. A lost runner is
   a machine's failure and never a red.
7. ``machine-failure``: this machine could not run it or could not watch it run (the
   pipeline tool or Docker would not start, or Docker's event stream ended early), or
   every test that failed did so for want of memory. Not a red: the change was not
   judged. The trunk does not move.
8. ``red``: a step failed; or a step started and its end was not seen; or the run was a
   change to code and the pytest step did not run (:func:`judge`). The trunk does not
   move.

   A PATH-TRIGGERED WORKFLOW (``path_workflows`` in the settings; none by default) is
   run after a green main run, on this machine, when the change touches one of the
   paths the workflow file names (:func:`run_path_workflows`). The file is the
   trunk's, as the main pipeline is, and its path list and step names are read from
   it (:mod:`hglab.pathflow`). The run is green only when every step the file names
   ran and passed; a file the settings name that the trunk does not hold, or whose
   shape the reader does not know, is a red, since nobody can then say the workflow
   was satisfied. While such a workflow downloads as it runs
   (``path_workflows_need_network``), a machine with no network does not run it, and
   that is ending 7, not a red.
9. ``awaiting-approval``: the run was green and the change touches a path ``CODEOWNERS``
   gives an owner. The trunk does not move until the owner has approved this change
   (:mod:`hglab.approvals`). The branch waits; an approval pushed later takes it up again.
10. ``stale-after-run``: green, but the trunk moved during the run, so the fast-forward
   is refused. The compare-and-swap of ``git update-ref`` is what refuses it.
11. ``merged``: the trunk is fast-forwarded to the tip, and a note on the new tip
    (``refs/notes/ci``) records what was tested and where.

Every ending is appended to ``worker.jsonl``, and every ending but ``superseded`` is
also left at ``refs/results/heads/<branch>`` (:func:`leave_result`): the pusher cannot
read this machine's files, and a ``git fetch`` of that ref is how it learns that the
trunk moved, or why it did not. A run's log is beside the result there.

AN APPROVAL is a ref ``refs/approvals/<commit>`` pushed by the owner. What it is of,
when it counts and how a merge spends it: :mod:`hglab.approvals`.

WHAT IS TRUSTED. The settings, the queue and the records under the state directory
(written by the hooks and by this worker), and the scripts as installed. NOT trusted:
anything a pusher names (refs, paths, file content, commit messages), anything in a
clone once the steps have run in it, and anything a runner's result says beyond which
steps ran. Nothing from the repository is executed on this machine outside a step
container.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import secrets
import shutil
import stat
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import approvals, codeowners, gitio, hooks, jobqueue, pathflow, pathglob, room
from .config import Config, load, share_state
from .execrun import RunResult, exec_arguments

PIPELINE = ".woodpecker/woodpecker.yml"
NOTES_REF = "refs/notes/ci"
#: One JSON object naming the branches that wait for room, and why.
WAITING_REF = "refs/waiting/worker"
#: The step that must have run and passed when code changed.
TEST_STEP = "pytest"
#: The steps that may end early when a run is told it has no network.
MAY_SKIP_OFFLINE = frozenset({"audit", "verdict-transport-probe"})
#: The scheduled-run gate that is run: the copy installed beside these scripts.
GATE = Path(__file__).resolve().parents[2] / "scheduled-gate"
#: How much of a run's log is kept with its result, from the end.
LOG_BYTES = 2 * 1024 * 1024
#: How much is read of what a step left under ``.ci-run/outcomes``, and of how many.
OUTCOME_BYTES = 300
OUTCOME_FILES = 50
#: The largest ``result.json`` and ``log.txt`` taken from a runner's result commit.
RESULT_BYTES = 1024 * 1024
RUNNER_LOG_BYTES = 64 * 1024 * 1024
#: Said with every ending the pusher can do nothing about by changing the branch.
AGAIN = ("To have it taken up again, push a new commit, or delete the branch here and "
         "push it again: a push that changes nothing is not seen.")
_IDENTITY = {"GIT_AUTHOR_NAME": "homelab worker", "GIT_AUTHOR_EMAIL": "worker@homelab.invalid",
             "GIT_COMMITTER_NAME": "homelab worker",
             "GIT_COMMITTER_EMAIL": "worker@homelab.invalid"}


@dataclass
class Outcome:
    """How one entry ended: a ``state`` from the module's list, and why."""

    state: str
    detail: str = ""
    data: dict[str, Any] = field(default_factory=dict)


# ── records ─────────────────────────────────────────────────────────────────

def log_file(config: Config) -> Path:
    return config.state_dir / "worker.jsonl"


def awaiting_file(config: Config) -> Path:
    return config.state_dir / "awaiting.json"


def read_awaiting(config: Config) -> list[dict[str, Any]]:
    path = awaiting_file(config)
    if not path.is_file():
        return []
    waiting: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
    return waiting


def write_awaiting(config: Config, waiting: list[dict[str, Any]]) -> None:
    path = awaiting_file(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(waiting, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def next_job(config: Config) -> int:
    """The next job's number. Written whole: a file a crash left empty must not stop
    every later branch."""
    path = config.state_dir / "jobs.seq"
    try:
        last = int(path.read_text())
    except (OSError, ValueError):
        last = 0
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(f"{last + 1}\n")
    os.replace(tmp, path)
    return last + 1


# ── the gates ───────────────────────────────────────────────────────────────

def governed_paths(config: Config, trunk_at: str, changed: list[str]) -> list[str]:
    """The changed files the owner approves, by the TRUNK's ``CODEOWNERS``, never the
    branch's. A trunk with no such file governs everything."""
    done = gitio.run(config.repo, "show", f"{trunk_at}:CODEOWNERS")
    return codeowners.governed(changed, done.stdout if done.returncode == 0 else None)


def gate_blocks(config: Config, tip: str) -> str:
    """Why the scheduled-run gate refuses ``tip``, or ``""`` when it does not.

    The gate is ``scripts/scheduled-gate`` AS INSTALLED beside these scripts
    (:data:`GATE`), run in a fresh clone, where ``origin/badges`` is this repository's
    ``badges``. It is never the trunk's copy: that is a file any merged change may have
    rewritten, and it would run here, outside any container, as the worker. Nothing from
    the repository being served is executed on this machine except inside a step
    container.

    It exits 0 to let a merge go on (which is also its answer when it does not know) and
    3 to refuse. Any other exit is the gate failing to run, and that refuses too: a
    merge the gate could not judge is not one it allowed.
    """
    work = config.work_dir / "gate"
    shutil.rmtree(work, ignore_errors=True)
    work.parent.mkdir(parents=True, exist_ok=True)
    gitio.git(config.repo, "clone", "--quiet", "--no-checkout", str(config.repo), str(work))
    try:
        if config.gate_command:
            command = [part.format(tip=tip, trunk=config.trunk) for part in config.gate_command]
        else:
            command = [sys.executable, str(GATE), "check",
                       "--base", f"origin/{config.trunk}", "--head", tip]
        done = subprocess.run(  # noqa: S603 -- the settings' command, or the installed gate
            command, cwd=work, capture_output=True, text=True, check=False)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if done.returncode == 0:
        return ""
    said = (done.stdout + done.stderr).strip() or f"exit {done.returncode}"
    if done.returncode == 3:
        return said
    return f"the scheduled-run gate did not run (exit {done.returncode}): {said}"


def judge(config: Config, result: RunResult, changed: list[str], *, offline: bool,
          told: dict[str, str]) -> list[str]:
    """Why this run is not green; empty when it is.

    ``told`` is what the run's own steps left under ``.ci-run/outcomes``: the steps that
    ended early because they were told there is no network.
    """
    problems = []
    if result.exit != 0:
        problems.append(f"the pipeline tool exited {result.exit}")
    if not result.steps:
        problems.append("no step ran")
    for step, code in sorted(result.steps.items()):
        if code is None:
            problems.append(f"{step}: started, and its end was not seen")
        elif code != 0:
            problems.append(f"{step}: exit {code}")
    unexpected = sorted(set(told) - MAY_SKIP_OFFLINE)
    if unexpected:
        problems.append(f"{', '.join(unexpected)}: ended early for want of a network, "
                        "which only the audit and the transport probe may do")
    if told and not offline:
        problems.append(f"{', '.join(sorted(told))}: ended early for want of a network "
                        "in a run that was not told it had none")
    if code_changed(config, changed) and TEST_STEP not in result.steps:
        problems.append(f"code changed and the {TEST_STEP} step did not run: a run that "
                        "left it out is not a green")
    return problems


def judge_path_workflow(name: str, flow: pathflow.PathWorkflow, result: RunResult,
                        told: dict[str, str]) -> list[str]:
    """Why this run of a path-triggered workflow is not green; empty when it is.

    Every step the file names must have run and passed: the pipeline tool leaves a
    step out without a word when a filter of the step does not match, and exits 0.
    """
    problems = []
    if result.exit != 0:
        problems.append(f"{name}: the pipeline tool exited {result.exit}")
    for step in flow.steps:
        if step not in result.steps:
            problems.append(f"{name}: its step {step} did not run: a run that left it "
                            "out is not a green")
    for step, code in sorted(result.steps.items()):
        if code is None:
            problems.append(f"{name}: {step}: started, and its end was not seen")
        elif code != 0:
            problems.append(f"{name}: {step}: exit {code}")
    if told:
        problems.append(f"{name}: {', '.join(sorted(told))}: ended early for want of a "
                        "network, which no step of this workflow may do")
    return problems


def code_changed(config: Config, changed: list[str]) -> bool:
    """Whether any changed file is one the pytest step is there to test."""
    return any(pathglob.any_match(config.code_patterns, name)
               and not pathglob.any_match(config.code_exclude, name) for name in changed)


# ── the run ─────────────────────────────────────────────────────────────────

@dataclass
class PathRuns:
    """What the path-triggered workflows a change started came to."""

    #: Why the change is not green by them; empty when it is, or when none was due.
    problems: list[str] = field(default_factory=list)
    #: ``{workflow file: {"steps": ..., "log": ...}}`` for each one that ran.
    ran: dict[str, dict[str, Any]] = field(default_factory=dict)
    #: Set when this machine could not run one: the change was not judged.
    machine_failure: str = ""


def due_path_workflows(config: Config, trunk_at: str, changed: list[str],
                       ) -> tuple[list[tuple[str, pathflow.PathWorkflow]], list[str]]:
    """The settings' workflow files this change starts, each as the TRUNK holds it, and
    why any of them could not be asked."""
    due: list[tuple[str, pathflow.PathWorkflow]] = []
    problems: list[str] = []
    for name in config.path_workflows:
        shown = gitio.run(config.repo, "show", f"{trunk_at}:{name}")
        if shown.returncode != 0:
            problems.append(f"{name}: the settings name it and {config.trunk} does not "
                            "hold it")
            continue
        try:
            flow = pathflow.read(shown.stdout)
        except pathflow.Unreadable as error:
            problems.append(f"{name}: its paths or its steps cannot be read ({error}), so "
                            "whether this change starts it is not known")
            continue
        if any(pathglob.any_match(flow.paths, path) for path in changed):
            due.append((name, flow))
    return due, problems


def run_path_workflows(config: Config, job: int, branch: str, tip: str, trunk_at: str,
                       changed: list[str]) -> PathRuns:
    """Run each path-triggered workflow this change starts, on this machine, and judge it.

    Not offered to the runners: they hold the main pipeline's image and cache alone.
    Stops at the first workflow that is not green, as the main run's own red stops
    these from starting.
    """
    due, problems = due_path_workflows(config, trunk_at, changed)
    runs = PathRuns(problems=problems)
    if problems or not due:
        return runs
    if config.path_workflows_need_network and network_is_down(config):
        runs.machine_failure = (f"{due[0][0]} downloads what it runs and this machine has "
                                "no network now")
        return runs
    for name, flow in due:
        result, told, _offline, log = run_here(config, job, branch, tip, trunk_at, changed,
                                               pipeline_file=name)
        if result.machine_failure:
            runs.machine_failure = f"{name}: {result.machine_failure}"
            return runs
        runs.ran[name] = {"steps": result.steps, "log": log}
        runs.problems = judge_path_workflow(name, flow, result, told)
        if runs.problems:
            return runs
    return runs


def network_is_down(config: Config) -> bool:
    """Whether to tell a run it has no network. Not asked means it is not told."""
    if not config.network_check:
        return False
    done = subprocess.run(  # noqa: S603 -- the settings' command
        list(config.network_check), capture_output=True, check=False)
    return done.returncode != 0


def _make_writable(path: Path) -> None:
    """Give every real directory under ``path`` its owner's permissions back. A link is
    never followed and never changed: one planted by a step points wherever the step
    chose."""
    try:
        if not path.is_symlink():
            os.chmod(path, 0o700)       # first: a root nobody may list hides all the rest
        for root, dirs, _files in os.walk(path):
            for directory in (os.path.join(root, name) for name in dirs):
                if not os.path.islink(directory):
                    try:
                        os.chmod(directory, 0o700)
                    except OSError:
                        pass
    except (OSError, RecursionError):
        pass


def remove_tree(path: Path, within: Path) -> bool:
    """Remove a directory the steps wrote in; whether it is gone. It never raises.

    The steps decide what is in it: a directory nobody can write in, a directory nobody
    can even list, a tree thousands of levels deep. Each defeats a plain removal, and
    what is left is a whole copy of the repository's objects, on every run. So the
    removal is ``rm``'s, which does not recurse in step with the depth; where it is
    refused, every real directory is made writable and it is asked again.

    ``within`` is the directory ``path`` must be directly or indirectly under, by its
    real location: nothing else is ever removed, whatever is passed.
    """
    try:
        home = within.resolve()
        if home not in path.parent.resolve().parents and path.parent.resolve() != home:
            return False
    except (OSError, RuntimeError):
        return False

    def gone() -> bool:
        return not os.path.lexists(path)

    for attempt in (1, 2):
        if gone():
            return True
        try:
            subprocess.run(  # noqa: S603 -- rm on PATH; the one path, checked above
                ["rm", "-rf", "--", str(path)], capture_output=True, check=False)  # noqa: S607
        except OSError:
            pass
        if attempt == 1 and not gone():
            _make_writable(path)
    return gone()


def read_outcomes(clone: Path) -> dict[str, str]:
    """What the run's steps left under ``.ci-run/outcomes``, read as the untrusted input
    it is.

    The branch's own code could write anything in the clone. So only plain files directly
    in a real directory are read: no link is followed (a link named for a step would
    publish whatever it points at), nothing is waited on (a pipe would hold the worker
    for ever), and a few hundred bytes of each are taken. Anything else under a step's
    name is recorded as that, so the step is still seen to have left something.
    """
    directory = clone / ".ci-run" / "outcomes"
    try:
        for part in (clone / ".ci-run", directory):
            if part.is_symlink() or not part.is_dir():
                return {}
        names = sorted(os.listdir(directory))[:OUTCOME_FILES]
    except OSError:
        return {}       # a clone the steps left unreadable has told the worker nothing
    found: dict[str, str] = {}
    for name in names:
        try:
            handle = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            found[name] = "(not a plain file)"
            continue
        try:
            if stat.S_ISREG(os.fstat(handle).st_mode):
                text = os.read(handle, OUTCOME_BYTES).decode("utf-8", "replace")
                found[name] = "".join(c if c.isprintable() else " " for c in text).strip()
            else:
                found[name] = "(not a plain file)"
        finally:
            os.close(handle)
    return found


def run_here(config: Config, job: int, branch: str, tip: str, trunk_at: str,
             changed: list[str], pipeline_file: str = PIPELINE,
             ) -> tuple[RunResult, dict[str, str], bool, str]:
    """Run the trunk's pipeline on ``tip`` on this machine; the result, what the steps
    left, whether the run was told it had no network, and where its log is.
    ``pipeline_file`` names another workflow file of the trunk to run instead.

    A plain clone, not a worktree: a worktree's ``.git`` is a file naming a path the
    step containers cannot see. In it ``origin`` is the clone itself, with a local trunk
    at the trunk's commit, so the pipeline's own ``git fetch origin <trunk>`` and its
    merge-base work with no change to the pipeline and no network.

    The clone COPIES the objects (``--no-hardlinks``). A clone by path on the same
    filesystem otherwise shares each object file with the repository, and the steps,
    which run as root with the clone mounted, could rewrite an object of the repository
    itself through the clone: the trunk's ``CODEOWNERS``, for one.

    The clone is removed when the run is over; the log and the result stay beside where
    it was, until the daily cleanup.
    """
    work = config.work_dir / f"run-{job}-{secrets.token_hex(4)}"
    work.mkdir(parents=True)
    clone = work / "src"
    gitio.git(config.repo, "clone", "--quiet", "--no-hardlinks", str(config.repo), str(clone))
    gitio.git(clone, "checkout", "--quiet", "--detach", tip)
    gitio.git(clone, "branch", "--force", config.trunk, trunk_at)
    gitio.git(clone, "remote", "set-url", "origin", ".")
    pipeline = work / "pipeline.yml"
    pipeline.write_text(
        gitio.git(config.repo, "show", f"{trunk_at}:{pipeline_file}") + "\n", encoding="utf-8")
    offline = network_is_down(config)
    run_id = secrets.token_hex(8)
    arguments = exec_arguments(config, clone=clone, pipeline=pipeline, tip=tip, branch=branch,
                               changed=changed, offline=offline, run_id=run_id)
    result_file, log = work / "result.json", work / "log.txt"
    command = list(config.run_command) or [
        sys.executable, str(Path(__file__).resolve().parent.parent / "run-exec")]
    try:
        subprocess.run(  # noqa: S603 -- the settings' command, or run-exec beside this
            [*command, "--result", str(result_file), "--log", str(log),
             "--machine", config.machine, "--run-id", run_id, "--", *arguments],
            cwd=work, check=False)
        if not result_file.is_file():
            raise RuntimeError(f"the run left no result at {result_file}")
        result = RunResult.from_json(result_file.read_text(encoding="utf-8"))
        result.machine = result.machine or config.machine
        told = read_outcomes(clone)
    finally:
        if not remove_tree(clone, config.work_dir):
            jobqueue.append_record(log_file(config), {
                "state": "leftover", "at": time.time(), "branch": branch,
                "detail": f"{clone} could not be removed: remove it by hand. The worker "
                          "must be able to delete what the steps write, which they do as "
                          "root."})
    return result, told, offline, str(log) if log.is_file() else ""


def offer_to_runners(config: Config, job: int, branch: str, tip: str,
                     trunk_at: str) -> tuple[RunResult, str] | None:
    """Offer the job to the runners; a runner's result and its log, or ``None`` to run
    it here.

    The job is a ref only the worker can write, so a runner trusts its kind from its
    name. A runner claims it by creating ``refs/claims/worker/<n>/0`` and answers with a
    commit at ``refs/results/worker/<n>/0`` holding ``result.json``, a
    :class:`~hglab.execrun.RunResult`, and its ``log.txt``.

    A RESULT COUNTS ONLY FOR THE JOB IT ANSWERS. Whatever stood at this job's claim and
    result refs before the offer is removed first, and the result must name this tip and
    this trunk commit; one pushed ahead of time, or left by an earlier job of the same
    number, is not a run of this change. The log is the one in the result's own commit:
    a path a result names is never opened here.

    No claim in ``claim_wait_seconds``: every runner is down or busy, or there is none.
    A claim and then no result in ``result_wait_seconds``: that runner is lost. A result
    that reports a machine failure, or answers another job: that runner did not run
    this. In each case the job is withdrawn and run on this machine; none is a red.
    """
    if config.claim_wait_seconds <= 0:
        return None
    repo = config.repo
    job_ref = f"refs/jobs/worker/{job}"
    claim, result_ref = f"refs/claims/worker/{job}/0", f"refs/results/worker/{job}/0"
    for stale in (claim, result_ref):
        if gitio.resolve(repo, stale):
            gitio.git(repo, "update-ref", "-d", stale)
    blob = gitio.store_blob(repo, json.dumps({
        "kind": "merge", "branch": branch, "tip": tip, "trunk": config.trunk,
        "trunk_at": trunk_at, "shards": 1}, sort_keys=True) + "\n")
    gitio.git(repo, "update-ref", job_ref, blob)
    try:
        deadline = time.monotonic() + config.claim_wait_seconds
        while not gitio.resolve(repo, claim):
            if time.monotonic() >= deadline:
                return None
            time.sleep(min(1.0, config.claim_wait_seconds / 10))
        deadline = time.monotonic() + config.result_wait_seconds
        while not gitio.resolve(repo, result_ref):
            if time.monotonic() >= deadline:
                return None
            time.sleep(min(1.0, config.result_wait_seconds / 10))
        # The ref is read ONCE. A runner may move it, and one read for the size and
        # another for the content would let a small object be swapped for a huge one.
        answer = gitio.resolve(repo, result_ref)
        try:
            if not 0 < _size(repo, f"{answer}:result.json") <= RESULT_BYTES:
                return None
            result = RunResult.from_json(gitio.git(repo, "show", f"{answer}:result.json"))
        except Exception:   # whatever a runner pushed that is not a result is not a run
            return None
        if result.machine_failure or result.tip != tip or result.trunk_at != trunk_at:
            return None
        log = ""
        shown = None
        if 0 <= _size(repo, f"{answer}:log.txt") <= RUNNER_LOG_BYTES:
            shown = gitio.run(repo, "show", f"{answer}:log.txt")
        if shown is not None and shown.returncode == 0:
            target = config.work_dir / f"run-{job}-{secrets.token_hex(4)}" / "log.txt"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(shown.stdout[-LOG_BYTES:], encoding="utf-8",
                              errors="surrogateescape")
            log = str(target)
        return result, log
    finally:
        gitio.git(repo, "update-ref", "-d", job_ref)


def _size(repo: Path, spec: str) -> int:
    """The size of the object ``spec`` names, or ``-1`` when there is none."""
    done = gitio.run(repo, "cat-file", "-s", spec)
    return int(done.stdout) if done.returncode == 0 and done.stdout.strip().isdigit() else -1


def _log_tail(log: str) -> str | None:
    """The end of a run's log, at most :data:`LOG_BYTES` of it."""
    path = Path(log) if log else None
    if path is None or not path.is_file():
        return None
    with path.open("rb") as handle:
        handle.seek(max(0, path.stat().st_size - LOG_BYTES))
        return handle.read().decode("utf-8", "replace")


def write_result(config: Config, branch: str, record: dict[str, Any], log: str) -> str:
    """Leave the run's result where ``git fetch`` reads it: ``refs/results/heads/<branch>``."""
    repo = config.repo
    entries = [("result.json", json.dumps(record, sort_keys=True, indent=1) + "\n")]
    tail = _log_tail(log)
    if tail is not None:
        entries.append(("log.txt", tail))
    lines = "".join(f"100644 blob {gitio.store_blob(repo, text)}\t{name}\n"
                    for name, text in entries)
    tree = gitio.git(repo, "mktree", stdin=lines)
    done = gitio.run(repo, "commit-tree", tree, "-m", f"{branch}: {record['state']}",
                     env={**os.environ, **_IDENTITY})
    if done.returncode != 0:
        raise gitio.GitError(f"git commit-tree: {done.stderr.strip()}")
    ref = f"refs/results/heads/{branch}"
    # A result outlives its branch. One left by a branch named like a directory of this
    # one (``a`` beside ``a/b``) would make git refuse the new ref, so it goes first.
    for other in gitio.refs_under(repo, "refs/results/heads/"):
        if other.startswith(f"{ref}/") or ref.startswith(f"{other}/"):
            gitio.git(repo, "update-ref", "-d", other)
    gitio.git(repo, "update-ref", ref, done.stdout.strip())
    hooks.note_ref_times(config.state_dir, [ref], time.time())
    return ref


# ── moving the trunk ────────────────────────────────────────────────────────

def trunk_lock(config: Config) -> Path:
    """The lock the trunk and its note are written under, and read under by the sync
    job. Without it a reader between the two writes sees a position with no note; and
    two writers of one notes ref (the worker here, the sync job recording a waiver)
    lose one another's notes without an error."""
    return config.state_dir / "trunk.lock"


def move_trunk(config: Config, branch: str, tip: str, trunk_at: str, run: dict[str, Any],
               approval: tuple[str, dict[str, Any]] = ("", {})) -> Outcome:
    """Fast-forward the trunk to ``tip`` if it is still at ``trunk_at``; write the note.

    ``approval`` is the owner's approval this merge needed, if it needed one, as
    :func:`hglab.approvals.covering` gave it. It is spent the moment the trunk has moved,
    and the note says who gave it.
    """
    repo = config.repo
    blocked = gate_blocks(config, tip)
    if blocked:
        return Outcome("blocked-scheduled-red", f"{blocked}\n{AGAIN}")
    with hooks.locked(trunk_lock(config)):
        done = gitio.run(repo, "update-ref", f"refs/heads/{config.trunk}", tip, trunk_at)
        if done.returncode != 0:
            return Outcome("stale-after-run",
                           f"{config.trunk} moved during the run (it was at {trunk_at[:12]}): "
                           "rebase and push again")
        note = {
            "tip": tip, "tree": gitio.git(repo, "rev-parse", f"{tip}^{{tree}}"),
            "previous": trunk_at,
            "previous_tree": gitio.git(repo, "rev-parse", f"{trunk_at}^{{tree}}"),
            "verdict": "passed", "branch": branch, "at": time.time(), **run,
        }
        if approval[0]:
            note["approval"] = approvals.spend(config, approval[0], approval[1], tip)
        noted = gitio.run(repo, "notes", "--ref", NOTES_REF, "add", "--force", "--file", "-",
                          tip, stdin=json.dumps(note, sort_keys=True, indent=1) + "\n",
                          env={**os.environ, **_IDENTITY})
    if noted.returncode != 0:
        # The trunk has moved and stays moved: the tested tree is merged. The note is
        # the record of it, so its absence is said, loudly, and not hidden.
        return Outcome("merged", f"{config.trunk} is now {tip[:12]}; THE NOTE WAS NOT "
                                 f"WRITTEN: {noted.stderr.strip()}", {"note": None})
    return Outcome("merged", f"{config.trunk} is now {tip[:12]}", {"note": note})


def leave_result(config: Config, branch: str, tip: str, outcome: Outcome) -> None:
    """Leave how a branch's entry ended at ``refs/results/heads/<branch>``.

    A result that cannot be written does not undo the ending: it is said in the ending's
    own words, which the log keeps.
    """
    record = {"state": outcome.state, "detail": outcome.detail, "branch": branch,
              "tip": tip, "at": time.time(), **outcome.data.get("record", {})}
    try:
        outcome.data["result"] = write_result(config, branch, record,
                                              str(outcome.data.get("log", "")))
    except gitio.GitError as error:
        outcome.detail += f" (the result could not be written: {error})"


def read_waiting(config: Config) -> dict[str, dict[str, Any]]:
    """``{branch: {"tip", "why", "since"}}`` for the branches that wait for room."""
    shown = gitio.run(config.repo, "cat-file", "blob", WAITING_REF)
    try:
        found = json.loads(shown.stdout) if shown.returncode == 0 else {}
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def note_waiting(config: Config, branch: str, tip: str, why: str) -> bool:
    """Say why ``branch`` waits, or with no ``why`` that it does not; whether that is
    news. Written only when it is: the worker asks every few seconds."""
    waiting = read_waiting(config)
    before = waiting.get(branch, {})
    if (before.get("tip"), before.get("why")) == (tip, why) or not (why or before):
        return False
    waiting.pop(branch, None)
    if why:
        since = before.get("since") if before.get("tip") == tip else None
        waiting[branch] = {"tip": tip, "why": why, "since": since or time.time()}
    blob = gitio.store_blob(config.repo, json.dumps(waiting, sort_keys=True, indent=1) + "\n")
    gitio.git(config.repo, "update-ref", WAITING_REF, blob)
    return True


def no_room(config: Config, branch: str, tip: str, changed: list[str]) -> Outcome | None:
    """The ``waiting`` outcome, or ``None`` when the run may start on this machine."""
    why = room.why_wait(config) if code_changed(config, changed) else ""
    news = note_waiting(config, branch, tip, why)
    return Outcome("waiting", f"{branch}: {why}", {"news": news}) if why else None


def failed_for_memory(result: RunResult, log: str) -> tuple[bool, str]:
    """Whether a run that is not green failed for want of memory ALONE, and what to say
    about memory (``""``: nothing). Another step that failed is a reason of its own."""
    failed, for_memory = room.out_of_memory(_log_tail(log) or "")
    if not for_memory:
        return False, ""
    alone = failed == for_memory and all(
        code == 0 for step, code in result.steps.items() if step != TEST_STEP)
    if alone:
        return True, (f"all {failed} tests that failed stopped because the machine was short "
                      "of memory. If it happens again with nothing else running there, the "
                      "change itself may need the memory")
    return False, (f"{for_memory} of the {failed} tests that failed stopped because the machine "
                   "was short of memory, which may be behind the others too: run it again "
                   "before looking for a fault in the change")


def process_branch(config: Config, entry: dict[str, Any]) -> Outcome:
    """How a pushed branch ends, left where its pusher reads it."""
    outcome = branch_ending(config, entry)
    if outcome.state == "waiting":
        return outcome
    if read_waiting(config).get(str(entry["branch"]), {}).get("tip") == entry["tip"]:
        note_waiting(config, str(entry["branch"]), str(entry["tip"]), "")
    if outcome.state != "superseded":
        leave_result(config, str(entry["branch"]), str(entry["tip"]), outcome)
    return outcome


def branch_ending(config: Config, entry: dict[str, Any]) -> Outcome:
    repo, branch, tip = config.repo, str(entry["branch"]), str(entry["tip"])
    trunk_ref = f"refs/heads/{config.trunk}"
    if gitio.resolve(repo, f"refs/heads/{branch}") != tip:
        return Outcome("superseded", f"{branch} is no longer at {tip[:12]}")
    trunk_at = gitio.resolve(repo, trunk_ref)
    if not trunk_at:
        return Outcome("error", f"this repository has no {config.trunk}")
    if gitio.is_ancestor(repo, tip, trunk_at):
        return Outcome("already-merged", f"{config.trunk} already contains {tip[:12]}")
    if not gitio.is_ancestor(repo, trunk_at, tip):
        return Outcome("stale", f"{tip[:12]} does not contain {config.trunk} "
                                f"({trunk_at[:12]}): rebase and push again")
    changed = gitio.changed_files(repo, trunk_at, tip)
    if not changed:
        return Outcome("no-changes", f"{tip[:12]} changes no file against {config.trunk}: "
                                     "there is nothing to test, and nothing is run")
    if any(name.startswith(".woodpecker/") for name in changed):
        return Outcome("fallback", "the branch changes a file under .woodpecker/: it is not "
                                   "run here. Open a pull request on GitHub for it.")
    # Before the gate, which takes a clone: a branch that waits is asked about often.
    held = no_room(config, branch, tip, changed) if config.claim_wait_seconds <= 0 else None
    if held:
        return held
    blocked = gate_blocks(config, tip)
    if blocked:
        return Outcome("blocked-scheduled-red", f"{blocked}\n{AGAIN}")

    try:
        # Asked here, before any run, for the one thing a run could not be given.
        exec_arguments(config, clone=Path("."), pipeline=Path("."), tip=tip, branch=branch,
                       changed=changed, offline=False)
    except ValueError as error:
        return Outcome("refused", str(error))

    job = next_job(config)
    answered = offer_to_runners(config, job, branch, tip, trunk_at)
    if answered is not None:
        result, log = answered
        told, offline = result.skipped, result.offline
    else:
        # No runner took it. Where runners are asked, this is the first that is known.
        held = no_room(config, branch, tip, changed) if config.claim_wait_seconds > 0 else None
        if held:
            return held
        result, told, offline, log = run_here(config, job, branch, tip, trunk_at, changed)
        if result.machine_failure:
            return Outcome("machine-failure",
                           f"this machine could not run it, which says nothing about the "
                           f"change: {result.machine_failure}. {AGAIN}",
                           {"log": log})
    problems = judge(config, result, changed, offline=offline, told=told)
    run = {"steps": result.steps, "skipped": told, "machine": result.machine,
           "cli_version": result.cli_version, "image_digest": result.image_digest,
           "offline": offline, "job": job}
    if not problems and config.path_workflows:
        by_path = run_path_workflows(config, job, branch, tip, trunk_at, changed)
        if by_path.machine_failure:
            return Outcome("machine-failure",
                           f"this machine could not run it, which says nothing about the "
                           f"change: {by_path.machine_failure}. {AGAIN}",
                           {"log": log})
        problems = by_path.problems
        if by_path.ran:
            run["path_workflows"] = by_path.ran
    ran = {"record": {"trunk_at": trunk_at, "problems": problems, **run}, "log": log}
    if problems:
        memory_alone, memory = failed_for_memory(result, log)
        if memory_alone:
            return Outcome("machine-failure", f"this says nothing about the change: {memory}. "
                                              f"{AGAIN}", ran)
        return Outcome("red", "; ".join([*problems, memory] if memory else problems),
                       {**ran, **run})

    needs = governed_paths(config, trunk_at, changed)
    approval = approvals.covering(config, tip) if needs else ("", {})
    if needs and not approval[0]:
        approvals.report(config, tip, trunk_at, needs)
        waiting = [w for w in read_awaiting(config) if w["branch"] != branch]
        waiting.append({"branch": branch, "tip": tip, "trunk_at": trunk_at, "run": run,
                        "needs": needs})
        write_awaiting(config, waiting)
        return Outcome("awaiting-approval",
                       f"green, and it changes {len(needs)} file(s) the owner approves "
                       f"({needs[0]}{', ...' if len(needs) > 1 else ''}): the owner runs "
                       f"scripts/homelab/hg-approve {branch} (it pushes "
                       f"refs/approvals/{tip} with the owner's key)",
                       {**ran, "record": {**ran["record"], "needs": needs}, "needs": needs})
    outcome = move_trunk(config, branch, tip, trunk_at, run, approval)
    outcome.data.update(ran)
    return outcome


def process_approval(config: Config, entry: dict[str, Any]) -> Outcome:
    """Take up every branch that was waiting for an approval and now has one.

    A branch whose tip and whose trunk are both where they were when it ran green is
    merged on that run: the tested tree is still the tree that would be merged. One whose
    trunk has moved is stale, and its pusher rebases; the rebased tip is covered by the
    same approval when the rebase was clean.
    """
    repo, merged, kept = config.repo, [], []
    trunk_at = gitio.resolve(repo, f"refs/heads/{config.trunk}")
    for waiting in read_awaiting(config):
        branch, tip = waiting["branch"], waiting["tip"]
        if gitio.resolve(repo, f"refs/heads/{branch}") != tip:
            continue                      # moved or gone: its own entry decides
        approval = approvals.covering(config, tip)
        if not approval[0]:
            kept.append(waiting)
            continue
        ran = {"record": {"trunk_at": waiting["trunk_at"], **waiting["run"]}}
        if waiting["trunk_at"] != trunk_at:
            outcome = Outcome(
                "stale", f"approved, but {config.trunk} has moved since its green run: "
                         "rebase and push again (a clean rebase keeps the approval)", ran)
        else:
            outcome = move_trunk(config, branch, tip, trunk_at, waiting["run"], approval)
            outcome.data.update(ran)
        leave_result(config, branch, tip, outcome)
        jobqueue.append_record(log_file(config), {
            "state": outcome.state, "branch": branch, "tip": tip, "at": time.time(),
            "detail": outcome.detail})
        if outcome.state == "stale":
            continue
        if outcome.state == "merged":
            merged.append(branch)
            trunk_at = tip
        else:
            kept.append(waiting)
    write_awaiting(config, kept)
    return Outcome("approval-seen", f"{entry.get('ref', '')}: merged {len(merged)}, "
                                    f"still waiting {len(kept)}", {"merged": merged})


def process(config: Config, entry: dict[str, Any]) -> Outcome:
    if entry.get("kind") == "approval":
        return process_approval(config, entry)
    if entry.get("kind") == "branch":
        return process_branch(config, entry)
    return Outcome("error", f"an entry of an unknown kind: {entry.get('kind')!r}")


def drain(config: Config) -> list[Outcome]:
    """Process every entry now in the queue, oldest first; what each came to.

    An entry that waits for room stays in the queue and is returned only when that, or
    why, is new. An entry that raises is moved to ``failed/`` with the reason, so one bad entry does
    not hold the queue: the trunk has not moved for it, and the next entry is taken.
    """
    done = []
    for path in jobqueue.pending(config.state_dir):
        entry: dict[str, Any] = {}
        try:
            entry = jobqueue.read(path)
            outcome = process(config, entry)
        except Exception as error:  # one bad entry must not stop the queue
            outcome = Outcome("error", f"{type(error).__name__}: {error}. {AGAIN}")
            failed = config.state_dir / "failed"
            failed.mkdir(parents=True, exist_ok=True)
            shutil.copy(path, failed / path.name)
            if entry.get("kind") == "branch" and "branch" in entry and "tip" in entry:
                try:    # the pusher reads this ending too, where it can be written
                    leave_result(config, str(entry["branch"]), str(entry["tip"]), outcome)
                except Exception as second:
                    outcome.detail += f" (and no result could be left: {second})"
        if outcome.state == "waiting" and not outcome.data["news"]:
            continue
        jobqueue.append_record(log_file(config), {
            "state": outcome.state, "detail": outcome.detail, "at": time.time(),
            **{k: entry[k] for k in ("kind", "branch", "tip", "ref", "pusher") if k in entry}})
        if outcome.state != "waiting":
            path.unlink()
        done.append(outcome)
    return done


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The homelab repository's merge worker.")
    parser.add_argument("--once", action="store_true",
                        help="process what is queued now, then exit")
    parser.add_argument("--interval", type=float, default=5.0,
                        help="seconds between looks at the queue (default: 5)")
    args = parser.parse_args(argv)
    share_state()
    config = load()
    if gitio.run(config.repo, "config", "--bool", "receive.fsckObjects").stdout.strip() != "true":
        # Without it git takes a malformed commit, the worker can merge it, and a forge
        # that does check refuses the trunk when it is published.
        print(f"worker: {config.repo} does not check the objects it is pushed. Run: "
              f"git -C {config.repo} config receive.fsckObjects true", file=sys.stderr)
        return 1
    # A file name is any bytes, and one that is not text reaches these lines: the
    # worker says it as an escape and goes on.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    config.state_dir.mkdir(parents=True, exist_ok=True)
    with (config.state_dir / "worker.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("worker: another worker holds the lock; there is one worker", file=sys.stderr)
            return 1
        while True:
            for outcome in drain(config):
                print(f"worker: {outcome.state}: {outcome.detail}")
            if args.once:
                return 0
            time.sleep(args.interval)
