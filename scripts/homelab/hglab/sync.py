# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sync job: GitHub's trunk catches up with this repository's, by the same commits.

The worker merges here whether or not GitHub can be reached. This job, on the same
machine, is the one thing that talks to GitHub: every few minutes it brings home what
changed there and publishes what was merged here. What it publishes keeps its commit
ids: the tested tip is pushed as it is, with no pull-request run on GitHub before it,
because GitHub takes a push to a protected branch when the pushed TIP already carries
the required status as a success, and the job posts that status itself when the
worker's notes vouch for every position between GitHub's trunk and the tip. (The push
then starts the server's usual push run, as every merge does; that run decides nothing
about the push.)

ONE RUN (:func:`run_once`), and the state each ending records:

1. BRING GITHUB HOME (:func:`bring_home`). GitHub's trunk is fetched to
   ``refs/github/<trunk>``; the other protected branches (``main``, ``badges``), the
   tags and ``refs/notes/commits`` are set to GitHub's, which is their one source.
   ``unreachable``: no answer; nothing else is tried and the lag grows.
2. COMPARE THE TWO TRUNKS.
   ``in-sync``: the same commit.
   ``brought-home``: GitHub's is ahead, and this trunk is fast-forwarded to it.
   Both moved (:func:`diverged`): this trunk is SET to GitHub's, since GitHub's cannot
   be rewritten, and the commits that were only here are rebased onto it and queued as
   a branch for the worker to test again (``requeued``); when they do not rebase
   cleanly or hold a merge commit they are kept at ``refs/sync/stranded/<old tip>`` for
   a person (``stranded``); when applying each of them to GitHub's trunk changes
   nothing, nothing is queued (``reset``). An approval such a commit was merged on was
   spent by that merge, so a governed change among them waits for the owner again.
   EVERY run, whether or not GitHub answers, sees such a branch and such a kept tip
   through (:func:`follow_requeues`, :func:`follow_stranded`) and names what is in
   neither trunk. A kept tip stops being named only when its branch merged, when every
   change of it was already in the trunk, or when the owner dismisses it
   (``refs/approvals/sync-dismiss/<tip>``); never for its age, and never because the
   trunk "has the same patches", a comparison that takes two indentations for one.
   Otherwise this trunk is ahead, and the rest is about publishing its tip:
3. THE NOTES (:func:`check_chain`). From the tip back to GitHub's trunk every position
   the worker moved the trunk to must carry a note that says passed, names that commit
   and its tree, and names the position before it.
4. THE AUDIT. A merge whose note says it was tested with no network has not had the
   dependency audit. The settings may name a workflow file that runs it
   (``sync_audit_workflow``); it must then pass on the tip.
5. THE PATH-TRIGGERED WORKFLOWS (``sync_workflows``), each run on the tip when a file
   under the paths it names changed since GitHub's trunk, by the worker's own
   :func:`hglab.worker.run_here` and judged by its
   :func:`hglab.worker.judge_path_workflow`. A verdict is kept for its tip: a green
   is not run again, a red is run again when the tip changes and once an hour.
   ``blocked``: one is red. NOTHING merged since GitHub's trunk is published, not only
   the change at fault. The ways out: a fix or a revert merged here (the next tip is
   checked afresh, and a green publishes the whole batch), or the owner's waiver.
   ``machine-failure``: this machine could not run one. Not a verdict; tried again.
6. PUBLISH (:func:`publish`). When 3 and 4 hold, the tip is pushed to a side branch
   (a status can only be posted on a commit GitHub has; a side branch starts no
   pipeline) and the required status is posted on it. Then ``git push <tip>:<trunk>``.
   ``published``, or ``push-refused`` with what GitHub said.
   ``fallback``: 3 or 4 does not hold, so the job does NOT post the status. It opens a
   pull request from the side branch for the server to test, as any change was tested
   before this job existed, and publishes that same tip, by the same push, once the
   server has posted the status on it. A success the job itself posted on that commit
   earlier is told from the server's by its description and counts for nothing here.
   ``disputed``: the notes vouch and the server's own run of that commit is red. The
   job does not post a green over the server's red.

THE WORKER MOVES THE SAME TRUNK WHILE THIS RUNS. Each move of the trunk here is a
compare-and-swap against what was read; the trunk is read, and a note is written, under
the lock the worker holds while it moves the trunk and writes that position's note
(:func:`hglab.worker.trunk_lock`).

A WAIVER is a ref ``refs/approvals/sync-waive/<check>/<tip>`` at that tip, pushed with
the owner's key (the guard takes ``refs/approvals/*`` from nobody else, and the hook
records who pushed it and when; a ref with no such record counts for nothing). It lets
ONE tip through ONE red check. The other checks still have to pass; the tip's note and
a status on GitHub (``homelab/sync/<check>``, as a FAILURE) both say it was waived, by
whom and when; and the check is OWED from then on: every later run runs it on its tip
whatever files changed, until it has passed once. Without that a waived check would
not be run again until a file under its paths changed, and the waiver would last.

THE RECORD (:func:`publish_status`) is the blob at ``refs/sync/status``, written at the
end of every run: how the run ended, both trunks, how many commits this one is ahead,
when the two were last the same, what blocks publishing, what is owed, and what was
merged here once and is in neither trunk now. A ``git fetch`` of that ref is how
anyone learns that GitHub has fallen behind. It is also what a lost memory file is
rebuilt from (:func:`read_memory`).

WHAT IS TRUSTED: the settings, the state directory, the notes and the approval records
(the guard refuses all of them to every pusher), and what GitHub's API answers. Nothing
from the repository is executed on this machine outside a step container, as for the
worker. THE TOKEN: :mod:`hglab.forge`.

NOT DONE HERE: a full-suite run. It is started by its schedule alone, so what a sync
publishes is covered by the next scheduled run, as a merge on GitHub is; its verdict
comes home with ``badges`` in step 1 and the worker's gate reads it there.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import secrets
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import approvals, gitio, hooks, jobqueue, pathflow, pathglob, policy, worker
from .config import Config, load, share_state
from .forge import Forge, ForgeError

STATUS_REF = "refs/sync/status"
#: Where the commits a reset took out of the trunk are kept, under the old tip's own
#: id: a name no other tip can take, whatever the job has forgotten since. A ref here
#: says "this work is in neither trunk, as far as the job can show": it is named at
#: every run and never removed for its age.
STRANDED = "refs/sync/stranded/"
#: Where a kept tip goes once its work is accounted for (its re-queued branch merged,
#: every change of it was in GitHub's trunk already, or the owner dismissed it). The
#: state is the ref's place, so it survives whatever the job forgets. Removed at the
#: cleanup's age.
RESOLVED = "refs/sync/resolved/"
#: The owner's word that a kept tip needs nothing more: this, then the tip's id.
DISMISS = "refs/approvals/sync-dismiss/"
#: The branch such commits are queued on, rebased, for the worker.
REQUEUE = f"{policy.SYNC_BRANCHES}/"
#: The side branch on GitHub that carries a tip until it is in the trunk there.
SIDE = "homelab-sync/"
WAIVE = "refs/approvals/sync-waive/"
#: The status a sync-time check leaves on GitHub.
CHECK_STATUS = "homelab/sync/"
#: How long a red verdict stands for the same tip before the check is run again.
RECHECK_SECONDS = 3600.0
#: The audit's name as a check. No workflow file may have it as its own.
AUDIT = "audit"
#: How the description of a status the JOB posted begins. A status that begins so is
#: never taken for the server's own verdict on a commit.
VOUCHED = "Tested by the homelab worker"
#: Endings of the worker that say nothing against a change, and that tell its pusher
#: to push it again. For a branch this job queued, this job is that pusher.
AGAIN = ("machine-failure", "blocked-scheduled-red", "error")
#: What git says when GitHub answered and would not have this machine.
_REFUSED = ("Permission denied", "Authentication failed", "could not read Username",
            "could not read Password", "Repository not found", "Host key verification failed",
            "returned error: 401", "returned error: 403")
DAY = 86400.0
_CHECK_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_COMMIT = re.compile(r"[0-9a-f]{40}\Z")
_IDENTITY = {"GIT_AUTHOR_NAME": "homelab sync", "GIT_AUTHOR_EMAIL": "sync@homelab.invalid",
             "GIT_COMMITTER_NAME": "homelab sync",
             "GIT_COMMITTER_EMAIL": "sync@homelab.invalid"}
_COMMITTER = {k: v for k, v in _IDENTITY.items() if "COMMITTER" in k}


@dataclass
class Report:
    """How one run ended: a ``state`` from the module's list, and why."""

    state: str
    detail: str = ""
    data: dict[str, Any] = field(default_factory=dict)


# ── what the job remembers between runs ─────────────────────────────────────

def memory_file(config: Config) -> Path:
    return config.state_dir / "sync.json"


def _from_record(config: Config) -> dict[str, Any]:
    """What the record at ``refs/sync/status`` still holds of a memory that was lost."""
    shown = gitio.run(config.repo, "cat-file", "blob", STATUS_REF)
    try:
        record = json.loads(shown.stdout) if shown.returncode == 0 else {}
    except ValueError:
        record = {}
    if not isinstance(record, dict):
        return {}
    return {key: record.get(key)
            for key in ("run", "last_success_at", "owed", "side", "drop", "blocked")}


def read_memory(config: Config) -> dict[str, Any]:
    """What the last run left.

    Most of it only saves work: with it gone every check is run again. ONE THING IN IT
    PERMITS BY BEING ABSENT: what is owed since a waiver. A check that is owed and
    forgotten is not run on a tip that changed nothing under its paths, and the waiver
    has then become permanent. So a file that is missing or cut short is rebuilt from
    the record at ``refs/sync/status``, which every run writes and which is in the
    repository, not beside this file.
    """
    memory: dict[str, Any] | None = None
    try:
        loaded = json.loads(memory_file(config).read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            memory = loaded
    except (OSError, ValueError):
        pass
    if memory is None:
        memory = _from_record(config)
    if not isinstance(memory.get("run"), int):
        memory["run"] = 0
    memory.setdefault("last_success_at", None)
    for key in ("checks", "owed", "side", "blocked", "resolved", "requeues"):
        if not isinstance(memory.get(key), dict):
            memory[key] = {}
    for key in ("drop", "requeued", "kept", "tell"):
        if not isinstance(memory.get(key), list):
            memory[key] = []
    return memory


def write_memory(config: Config, memory: dict[str, Any]) -> None:
    """Written whole and flushed to the disk before it takes the old file's place, and
    the directory after, so the new name is on the disk too."""
    path = memory_file(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        handle.write(json.dumps(memory, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


# ── git, to and from GitHub ─────────────────────────────────────────────────

def _remote(config: Config, *args: str) -> tuple[bool, str, str]:
    """Run a git command that talks to GitHub: whether it succeeded, and what it wrote.
    One that gives no answer in ``sync_git_seconds`` has failed."""
    try:
        done = subprocess.run(  # noqa: S603 -- git on PATH; the arguments are ours
            ["git", "-C", str(config.repo), *args],  # noqa: S607
            capture_output=True, text=True, encoding="utf-8", errors="surrogateescape",
            timeout=config.sync_git_seconds, check=False,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except subprocess.TimeoutExpired:
        return False, "", f"no answer in {config.sync_git_seconds:.0f} s"
    return done.returncode == 0, done.stdout.strip(), done.stderr.strip()


def _last_lines(text: str, count: int = 4) -> str:
    return " | ".join(line.strip() for line in text.splitlines()[-count:] if line.strip())


def github_ref(config: Config) -> str:
    return f"refs/github/{config.trunk}"


def bring_home(config: Config) -> tuple[str, str]:
    """Fetch GitHub's trunk and set what GitHub is the one source of. ``("", "")`` when
    done; otherwise the state the run ends in and why."""
    url, trunk = config.github_url, f"refs/heads/{config.trunk}"
    mirrored = [f"refs/heads/{name}" for name in config.protected if name != config.trunk]
    ok, out, err = _remote(config, "ls-remote", url, trunk, *mirrored, "refs/notes/commits")
    if not ok:
        said = _last_lines(err) or "git ls-remote failed"
        if any(mark in err for mark in _REFUSED):
            return "error", f"GitHub answered and would not have this machine: {said}"
        return "unreachable", said
    there = {name for _sha, _, name in (line.partition("\t") for line in out.split("\n"))}
    if trunk not in there:
        return "error", f"GitHub has no {config.trunk}"
    specs = [f"+{trunk}:{github_ref(config)}", "+refs/tags/*:refs/tags/*"]
    specs += [f"+{name}:{name}" for name in (*mirrored, "refs/notes/commits") if name in there]
    ok, _out, err = _remote(config, "fetch", "--quiet", "--no-tags", "--prune", url, *specs)
    if not ok:
        # GitHub answered the listing a moment ago: this is not "cannot be reached",
        # and a record that said so would keep a warning that waits for GitHub quiet.
        return "error", f"GitHub answered, and the fetch failed: {_last_lines(err)}"
    return "", ""


def _push_side(config: Config, memory: dict[str, Any], tip: str) -> str:
    """Have the side branch on GitHub at ``tip``; ``""``, or why it is not. One side
    branch is kept at a time, and it follows the tip: a pull request opened from it
    then follows too. Its name is the number of the run that first pushed it: a run
    killed before it saved anything is followed by a run of the same number, which
    takes the same name, so a killed run leaves no branch the job does not know of."""
    side = memory["side"]
    if side.get("branch") and side.get("tip") == tip:
        return ""
    branch = side.get("branch") or f"{SIDE}{memory['run']}"
    ok, _out, err = _remote(config, "push", "--quiet", config.github_url,
                            f"+{tip}:refs/heads/{branch}")
    if not ok:
        return _last_lines(err) or "git push failed"
    memory["side"] = {"branch": branch, "tip": tip, "pull": side.get("pull", 0)}
    return ""


def _retire_side(config: Config, memory: dict[str, Any]) -> None:
    """Stop using the side branch: the next tip that needs one gets a branch, and a pull
    request, of its own. The old one goes on the list of branches to remove."""
    branch = memory["side"].get("branch")
    if branch and branch not in memory["drop"]:
        memory["drop"].append(branch)
    memory["side"] = {}
    _drop_old(config, memory)


def _drop_old(config: Config, memory: dict[str, Any]) -> None:
    """Remove retired side branches from GitHub. One stays on the list until GitHub is
    seen not to have it, so a removal that failed is tried again at every run."""
    for branch in list(memory["drop"]):
        ref = f"refs/heads/{branch}"
        ok, out, _err = _remote(config, "ls-remote", config.github_url, ref)
        if ok and out:
            _remote(config, "push", "--quiet", config.github_url, f":{ref}")
            ok, out, _err = _remote(config, "ls-remote", config.github_url, ref)
        if ok and not out:
            memory["drop"].remove(branch)


# ── the notes ───────────────────────────────────────────────────────────────

def read_note(repo: Path, commit: str) -> dict[str, Any] | None:
    """The worker's note on ``commit``, or ``None`` when there is none to read."""
    shown = gitio.run(repo, "notes", "--ref", worker.NOTES_REF, "show", commit)
    if shown.returncode != 0:
        return None
    try:
        note = json.loads(shown.stdout)
    except ValueError:
        return None
    return note if isinstance(note, dict) else None


def check_chain(repo: Path, there: str, tip: str) -> tuple[list[str], list[dict[str, Any]]]:
    """Whether the worker's notes vouch for every position from ``tip`` back to
    ``there``: why they do not (empty when they do), and the notes read on the way.

    A position is a commit the worker moved the trunk to; a merged branch of several
    commits is one position. Each note must say passed, be of that commit and that
    tree, and name the position before it, which must lie behind this one and not
    behind ``there``. So the walk ends at ``there`` exactly or it fails: a chain that
    passes GitHub's trunk by, or starts from another history, vouches for nothing.
    """
    notes: list[dict[str, Any]] = []
    at = tip
    while at != there:
        note = read_note(repo, at)
        if note is None:
            return [f"{at[:12]} carries no note that can be read"], notes
        previous = str(note.get("previous", ""))
        if note.get("verdict") != "passed":
            return [f"the note on {at[:12]} does not say passed"], notes
        if note.get("tip") != at:
            return [f"the note on {at[:12]} is of another commit"], notes
        if note.get("tree") != gitio.git(repo, "rev-parse", f"{at}^{{tree}}"):
            return [f"the note on {at[:12]} is of another tree"], notes
        if not _COMMIT.match(previous) or not gitio.resolve(repo, f"{previous}^{{commit}}"):
            return [f"the note on {at[:12]} names no position before it"], notes
        if note.get("previous_tree") != gitio.git(repo, "rev-parse", f"{previous}^{{tree}}"):
            return [f"the note on {at[:12]} gives another tree for the position before it"], notes
        if previous == at or not gitio.is_ancestor(repo, previous, at):
            return [f"the note on {at[:12]} names a position that is not behind it"], notes
        if not gitio.is_ancestor(repo, there, previous):
            return [f"the notes from {tip[:12]} do not lead back to GitHub's trunk "
                    f"({there[:12]})"], notes
        notes.append(note)
        at = previous
    return [], notes


# ── the sync-time checks ────────────────────────────────────────────────────

def check_names(config: Config) -> tuple[dict[str, str], str]:
    """``{check name: workflow file}`` for the settings' workflows, and why the settings
    cannot be used (empty when they can). A check's name is its file's name without
    the directory and the ending; it is part of a waiver ref and of a status."""
    names: dict[str, str] = {}
    for file in config.sync_workflows:
        name = Path(file).stem
        if not _CHECK_NAME.match(name) or name == AUDIT:
            return {}, f"sync_workflows: {file!r} gives no usable check name"
        if name in names:
            return {}, f"sync_workflows: {names[name]!r} and {file!r} give one check name"
        names[name] = file
    return names, ""


def waiver(config: Config, check: str, tip: str) -> dict[str, Any]:
    """The owner's waiver of ``check`` at ``tip``, as the record of its push; ``{}``
    when there is none that counts."""
    ref = f"{WAIVE}{check}/{tip}"
    if gitio.resolve(config.repo, ref) != tip:
        return {}
    return approvals.owner_push(config, ref, tip)


def _stand_in(repo: Path, tip: str, patterns: tuple[str, ...]) -> list[str]:
    """One file of ``tip`` that the patterns match. A check that is owed is run though
    nothing under its paths changed, and the pipeline tool starts a path-triggered
    workflow only for a changed-files list that matches its paths."""
    listed = gitio.run(repo, "ls-tree", "-r", "--name-only", "-z", tip).stdout.split("\0")
    return [name for name in sorted(listed) if name and pathglob.any_match(patterns, name)][:1]


def _red(tip: str, now: float, problem: str) -> dict[str, Any]:
    return {"tip": tip, "verdict": "red", "at": now, "problems": [problem], "steps": {}}


def run_check(config: Config, memory: dict[str, Any], now: float, check: str, file: str,
              flow: pathflow.PathWorkflow, there: str, tip: str,
              files: list[str]) -> dict[str, Any] | str:
    """The verdict of one workflow on ``tip``, run now or kept from an earlier run of
    the same tip; or, as a string, why this machine could not run it."""
    kept = memory["checks"].get(check)
    if isinstance(kept, dict) and (kept.get("tip"), kept.get("base")) == (tip, there) and (
            kept.get("verdict") == "green"
            or now - float(kept.get("at", 0.0)) < RECHECK_SECONDS):
        return kept
    try:
        result, told, _offline, _log = worker.run_here(
            config, int(memory["run"]), "sync", tip, there, files, pipeline_file=file)
    except ValueError as error:      # a changed-files list the tool cannot be given
        return _red(tip, now, f"{file}: it cannot be run: {error}")
    if result.machine_failure:
        return f"{file}: {result.machine_failure}"
    problems = worker.judge_path_workflow(file, flow, result, told)
    verdict = {"tip": tip, "base": there, "verdict": "red" if problems else "green",
               "at": now, "problems": problems, "steps": result.steps}
    memory["checks"][check] = verdict
    return verdict


def path_checks(config: Config, memory: dict[str, Any], now: float, names: dict[str, str],
                there: str, tip: str, changed: list[str],
                ) -> tuple[dict[str, dict[str, Any]], str]:
    """The verdict of every path-triggered workflow that is due on ``tip``, and why
    this machine could not run one (empty when it could).

    Due: a file under the workflow's paths changed between ``there`` and ``tip``, or
    the check is owed since a waiver. The file is read as GitHub's trunk holds it; one
    the settings name that is not there, or that cannot be read, is a red, since
    nobody can then say the workflow was satisfied.
    """
    found: dict[str, dict[str, Any]] = {}
    for check, file in names.items():
        shown = gitio.run(config.repo, "show", f"{there}:{file}")
        if shown.returncode != 0:
            found[check] = _red(tip, now, f"{file}: the settings name it and GitHub's "
                                          f"{config.trunk} does not hold it")
            continue
        try:
            flow = pathflow.read(shown.stdout)
        except pathflow.Unreadable as error:
            found[check] = _red(tip, now, f"{file}: its paths or its steps cannot be read "
                                          f"({error})")
            continue
        by_path = any(pathglob.any_match(flow.paths, path) for path in changed)
        # Owed from the moment the waived tip is in GitHub's trunk. Before that the
        # waived change is still in this batch, and the check is due by its paths.
        owed = gitio.is_ancestor(config.repo, str(memory["owed"].get(check, {}).get(
            "waived_at", "")) or gitio.ZERO, there)
        if not by_path and not owed:
            continue
        files = changed if by_path else _stand_in(config.repo, tip, flow.paths)
        if not files:
            found[check] = _red(tip, now, f"{file}: it is owed, and {tip[:12]} holds no "
                                          "file under its paths to run it for")
            continue
        verdict = run_check(config, memory, now, check, file, flow, there, tip, files)
        if isinstance(verdict, str):
            return found, verdict
        found[check] = verdict
    return found, ""


def audit_check(config: Config, memory: dict[str, Any], now: float, there: str, tip: str,
                changed: list[str], notes: list[dict[str, Any]]) -> tuple[list[str], str]:
    """Why the batch has not had the dependency audit (empty when it has), and why this
    machine could not run it (empty when it could).

    Keyed on a note's ``offline`` alone, never on the steps it lists as skipped: later
    steps of that run ran the branch's own code, which could have removed the audit
    step's record of having skipped.
    """
    offline = [str(note.get("tip", ""))[:12] for note in notes if note.get("offline")]
    if not offline:
        return [], ""
    file = config.sync_audit_workflow
    if not file:
        return [f"{', '.join(offline)} merged on a run with no network, so the dependency "
                "audit has not been run, and the settings name no workflow that runs it"], ""
    shown = gitio.run(config.repo, "show", f"{there}:{file}")
    if shown.returncode != 0:
        return [f"{file}: the settings name it and GitHub's {config.trunk} does not hold it"], ""
    try:
        flow = pathflow.PathWorkflow(paths=(), steps=pathflow.steps_of(shown.stdout))
    except pathflow.Unreadable as error:
        return [f"{file}: its steps cannot be read ({error})"], ""
    verdict = run_check(config, memory, now, AUDIT, file, flow, there, tip, changed or [file])
    if isinstance(verdict, str):
        return [], verdict
    return list(verdict["problems"]), ""


# ── publishing ──────────────────────────────────────────────────────────────

def _when(at: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(at))


def note_waivers(config: Config, tip: str, waived: dict[str, dict[str, Any]],
                 found: dict[str, dict[str, Any]]) -> None:
    """Say in the tip's note which checks did not pass and were waived, by whom, when."""
    with hooks.locked(worker.trunk_lock(config)):      # the worker writes this ref too
        note = read_note(config.repo, tip) or {}
        note["sync_waived"] = {
            check: {"problems": found[check]["problems"],
                    "waived_by": str(record.get("pusher", "")),
                    "waived_at": float(record.get("at", 0.0))}
            for check, record in sorted(waived.items())}
        done = gitio.run(config.repo, "notes", "--ref", worker.NOTES_REF, "add", "--force",
                         "--file", "-", tip,
                         stdin=json.dumps(note, sort_keys=True, indent=1) + "\n",
                         env={**os.environ, **_IDENTITY})
    if done.returncode != 0:
        raise gitio.GitError(f"git notes add: {done.stderr.strip()}")


def fallback(config: Config, memory: dict[str, Any], forge: Forge, there: str, tip: str,
             problems: list[str], state: str) -> Report:
    """Send the batch to a pull request for the server to test: the job does not post
    the status for commits the notes do not vouch for."""
    if memory["side"].get("pull") and not forge.pull_is_open(int(memory["side"]["pull"])):
        # Merged or closed since: the server runs nothing more on it. Its branch may be
        # gone with it, so the branch is pushed again whatever the job remembers.
        memory["side"] = {"branch": memory["side"].get("branch", "")}
    why = _push_side(config, memory, tip)
    if why:
        return Report("error", f"the side branch could not be pushed to GitHub: {why}")
    side = memory["side"]
    if not side.get("pull"):
        count = gitio.git(config.repo, "rev-list", "--count", f"{there}..{tip}")
        pull, why = forge.open_pull(
            side["branch"], config.trunk,
            f"Sync: {count} commit(s) for {config.trunk}, to be tested here",
            "These commits were merged in the homelab repository. The sync job does not "
            "publish them on the record of their test runs there:\n\n"
            + "".join(f"- {problem}\n" for problem in problems)
            + f"\nSo they are tested here like any change. Do not merge this pull request: "
              f"once its run is green the sync job pushes the same commits to "
              f"`{config.trunk}`, and it closes by itself.\n")
        if not pull:
            return Report("error", f"the pull request for {side['branch']} could not be "
                                   f"opened: {why}")
        side["pull"] = pull
    return Report(
        "fallback",
        f"{tip[:12]} is not published on the worker's record ({'; '.join(problems)}). Pull "
        f"request #{side['pull']} carries it for the server to test; it is published when "
        f"that run is green" + (f" (its status is {state} now)" if state else ""),
        {"pull": side["pull"], "problems": problems})


def publish(config: Config, memory: dict[str, Any], now: float, forge: Forge, there: str,
            tip: str, *, vouched: bool, found: dict[str, dict[str, Any]],
            waived: dict[str, dict[str, Any]]) -> Report:
    """Push ``tip`` to GitHub's trunk. With ``vouched`` the job posts the required
    status itself first; without it the status is there already, posted by the server.

    Every step before the push to the trunk can fail and leave GitHub's trunk as it
    was; the next run starts again from the same tip. A waived check is recorded in
    the note and on GitHub BEFORE that push: a waiver nobody can see afterwards was
    not what the owner agreed to.
    """
    repo, url, trunk = config.repo, config.github_url, config.trunk
    if waived:
        note_waivers(config, tip, waived, found)
    if vouched:
        why = _push_side(config, memory, tip)
        if why:
            return Report("error", f"the side branch could not be pushed to GitHub: {why}")
        tree = gitio.git(repo, "rev-parse", f"{tip}^{{tree}}")
        why = forge.post_status(tip, config.required_status, "success",
                                f"{VOUCHED}; tree {tree[:12]}")
        if why:
            return Report("error", f"the status could not be posted on {tip[:12]} ({why}); "
                                   f"nothing was pushed to {trunk}")
    for check in sorted(found):
        if check in waived:
            said = ("failure", f"waived by {waived[check].get('pusher', '')}, "
                               f"{_when(float(waived[check].get('at', 0.0)))}")
        else:
            said = ("success", "passed on the tip before it was published")
        why = forge.post_status(tip, f"{CHECK_STATUS}{check}", *said)
        if why:
            return Report("error", f"the status of {check} could not be posted on "
                                   f"{tip[:12]} ({why}); nothing was pushed to {trunk}")
    owed_before = {check: memory["owed"].get(check) for check in waived}
    for check in waived:
        memory["owed"][check] = {"waived_at": tip, "by": waived[check].get("pusher", ""),
                                 "at": waived[check].get("at", 0.0)}
    # Saved BEFORE the push, always. A push can land and its answer be lost, or the job
    # be killed as it lands; the next run then finds the two trunks equal and has
    # nothing else to tell it that a check is owed or that a side branch is out there.
    write_memory(config, memory)
    ok, _out, err = _remote(config, "push", "--quiet", url, f"{tip}:refs/heads/{trunk}")
    if not ok:
        # A push that failed here may have landed there. GitHub is asked, and its
        # answer decides; with no answer, what was saved above stands.
        asked, out, _err = _remote(config, "ls-remote", url, f"refs/heads/{trunk}")
        ok = asked and out.split("\t")[0] == tip
        if asked and not ok:
            # It did not land: no tip was published on a waiver, so nothing is owed
            # for one.
            for check, before in owed_before.items():
                if before is None:
                    memory["owed"].pop(check, None)
                else:
                    memory["owed"][check] = before
    if not ok:
        return Report("push-refused", f"GitHub did not take {tip[:12]} for {trunk}: "
                                      f"{_last_lines(err, 8)}")
    gitio.git(repo, "update-ref", github_ref(config), tip)
    count = gitio.git(repo, "rev-list", "--count", f"{there}..{tip}")
    detail = f"GitHub's {trunk} is now {tip[:12]} ({count} commit(s))"
    if config.publish_notes:
        ok, _out, err = _remote(config, "push", "--quiet", url,
                                f"{worker.NOTES_REF}:{worker.NOTES_REF}")
        if not ok:
            detail += f"; THE NOTES WERE NOT PUSHED: {_last_lines(err)}"
    for check, verdict in found.items():
        if check not in waived and verdict["verdict"] == "green":
            memory["owed"].pop(check, None)
    if waived:
        detail += f"; waived: {', '.join(sorted(waived))} (owed until it has passed once)"
    if not vouched:
        detail += "; on the server's own run of the pull request, not on the worker's notes"
    memory["last_success_at"] = now
    memory["checks"] = {}
    if not memory["side"].get("pull"):
        # A pull request's branch is left for the next run to retire: GitHub marks
        # the pull request merged when it has seen the push, and one whose branch
        # went first is shown as closed instead.
        _retire_side(config, memory)
    return Report("published", detail, {"tip": tip, "waived": sorted(waived)})


def ahead(config: Config, memory: dict[str, Any], now: float, there: str,
          tip: str) -> Report:
    """This trunk is ahead of GitHub's: check, then publish, or say what stops it."""
    names, why = check_names(config)
    if why:
        return Report("error", why)
    for check in sorted(set(memory["owed"]) - set(names)):
        # The settings are the owner's, and they can turn a check off outright; a debt
        # for a check they no longer name would stop publishing with no way to pay it.
        # Dropped, and said.
        del memory["owed"][check]
        memory["tell"].append(f"{check} was owed since a waiver and the settings no longer "
                              "name it: it is owed no longer")
    for check, entry in list(memory["owed"].items()):
        # A waived tip that reached neither trunk (its push was refused, and a reset
        # took it out of this one) left nothing on GitHub to be owed for.
        at = str(entry.get("waived_at", "")) or gitio.ZERO
        if not (gitio.is_ancestor(config.repo, at, there)
                or gitio.is_ancestor(config.repo, at, tip)):
            del memory["owed"][check]
    if memory["side"].get("tip") and gitio.is_ancestor(config.repo, memory["side"]["tip"], there):
        # What the side branch carried is published; its pull request is merged, and
        # the server runs nothing more for it. This tip is another batch.
        _retire_side(config, memory)
    changed = gitio.changed_files(config.repo, there, tip)
    chain, notes = check_chain(config.repo, there, tip)
    found, broken = path_checks(config, memory, now, names, there, tip, changed)

    red = sorted(check for check, verdict in found.items() if verdict["verdict"] == "red")
    waived = {check: record for check in red if (record := waiver(config, check, tip))}
    unwaived = [check for check in red if check not in waived]
    if unwaived:
        first = unwaived[0]
        # Since publishing stopped, whichever check stopped it first.
        since = memory["blocked"].get("since", now)
        memory["blocked"] = {"check": first, "tip": tip, "since": since,
                             "problems": found[first]["problems"], "also": unwaived[1:]}
        return Report(
            "blocked",
            f"{first} is red at {tip[:12]} ({'; '.join(found[first]['problems'])}). Nothing "
            f"merged since {there[:12]} is published. A fix or a revert merged here is "
            f"checked afresh and publishes the whole batch; for a failure the repository "
            f"cannot fix, the owner pushes {WAIVE}{first}/{tip}",
            {"check": first, "also": unwaived[1:]})
    if broken:
        # No verdict: a red that stood before this run still stands, with its time.
        return Report("machine-failure", f"this machine could not run a check, which says "
                                         f"nothing about the change: {broken}")
    memory["blocked"] = {}

    audit: list[str] = []
    if not chain:
        audit, broken = audit_check(config, memory, now, there, tip, changed, notes)
        if broken:
            return Report("machine-failure", f"this machine could not run the audit, which "
                                             f"says nothing about the change: {broken}")
    try:
        forge = Forge(config.github_api, config.repo_slug, config.github_token_file)
    except ForgeError as error:
        return Report("error", f"{error}; nothing was pushed to {config.trunk}")
    vouched = not chain and not audit
    read = forge.status_of(tip, config.required_status)
    if read is None:
        return Report("error", f"the status of {tip[:12]} on GitHub could not be read, so "
                               f"nothing was posted and nothing pushed to {config.trunk}")
    state, said = read
    ours = said.startswith(VOUCHED)
    if vouched and state not in ("", "success") and not ours:
        return Report("disputed", f"the worker's notes vouch for {tip[:12]} and the server's "
                                  f"own run of that commit is {state}. The job does not post "
                                  "a green over a run of the server's that is red or not "
                                  "over; a new tip is judged afresh")
    if not vouched and (state != "success" or ours):
        # A success the job posted itself (on an earlier run, when the notes vouched)
        # is not the server's verdict, and is never taken for one.
        return fallback(config, memory, forge, there, tip, chain + audit,
                        "" if ours else state)
    return publish(config, memory, now, forge, there, tip, vouched=vouched, found=found,
                   waived=waived)


# ── both moved ──────────────────────────────────────────────────────────────

def _rebased(config: Config, base: str, there: str, home: str) -> tuple[str, str]:
    """Rebase the commits ``base..home`` onto ``there`` in a clone of their own: why
    it could not be done, or ``""`` and the new tip (``there`` itself when every
    change among them is in GitHub's trunk already). The new commits are brought into
    the repository; no ref is set here."""
    repo = config.repo
    if gitio.git(repo, "rev-list", "--merges", f"{base}..{home}"):
        return "a merge commit is among them, and a rebase would flatten it", ""
    work = config.work_dir / f"sync-rebase-{secrets.token_hex(4)}"
    work.parent.mkdir(parents=True, exist_ok=True)
    try:
        gitio.git(repo, "clone", "--quiet", "--no-checkout", str(repo), str(work))
        gitio.git(work, "checkout", "--quiet", "--detach", home)
        # EVERY commit is applied, and one is left out only when applying it changes
        # nothing at all (--empty=drop). git can also leave a commit out because the
        # other side "already has its patch", by a comparison that ignores white space.
        # Called this way (--onto <new base> <old base>) it has no other side to compare
        # with and never does; --reapply-cherry-picks says so outright, so that it stays
        # true whatever is passed here later.
        done = gitio.run(work, "rebase", "--quiet", "--reapply-cherry-picks", "--empty=drop",
                         "--onto", there, base, env={**os.environ, **_COMMITTER})
        if done.returncode != 0:
            return f"they do not rebase cleanly onto {config.trunk} as it is now", ""
        tip = gitio.git(work, "rev-parse", "HEAD")
        if tip != there:
            gitio.git(repo, "fetch", "--quiet", str(work), "HEAD")
        return "", tip
    finally:
        worker.remove_tree(work, config.work_dir)


def diverged(config: Config, memory: dict[str, Any], now: float, there: str,
             home: str) -> Report:
    """Both trunks moved. This one is set to GitHub's, and what was only here is queued
    again, rebased, for the worker to test on top of it.

    The old tip is kept at a ref FIRST, so nothing merged here is ever left to the
    garbage collector, whatever happens after. The trunk is moved by compare-and-swap:
    if the worker merged meanwhile, nothing is changed and the next run starts over.
    """
    repo, trunk = config.repo, config.trunk
    base = gitio.git(repo, "merge-base", there, home)
    count = gitio.git(repo, "rev-list", "--count", f"{base}..{home}")
    kept = f"{STRANDED}{home}"
    gitio.git(repo, "update-ref", kept, home)
    why, tip = _rebased(config, base, there, home)
    branch = f"{REQUEUE}{home[:12]}"
    queued = not why and tip != there
    if queued:
        gitio.git(repo, "update-ref", f"refs/heads/{branch}", tip)
    moved = gitio.run(repo, "update-ref", f"refs/heads/{trunk}", there, home)
    if moved.returncode != 0:
        for ref in (kept, f"refs/heads/{branch}"):
            if gitio.resolve(repo, ref):
                gitio.git(repo, "update-ref", "-d", ref)
        return Report("retry", f"{trunk} moved while the two were being reconciled; the "
                               "next run starts over")
    memory["checks"], memory["blocked"] = {}, {}
    if queued:
        # At once: every later step of this run can fail or be cut off, and a branch
        # that is rebased and not queued is work nobody is testing.
        jobqueue.enqueue(config.state_dir, {"kind": "branch", "branch": branch, "tip": tip,
                                            "pusher": "sync"})
        memory["requeues"][branch] = {"queued_at": now}
    _retire_side(config, memory)
    said = (f"both moved: {trunk} here is now GitHub's {there[:12]}, and {count} commit(s) "
            f"merged here and not yet published are out of it (kept at {kept})")
    if why:
        return Report("stranded", f"{said}. They were NOT queued again: {why}. Rebase them "
                                  f"onto {trunk} by hand and push them as a branch; when "
                                  f"that is done the owner pushes {DISMISS}{home}",
                      {"kept": kept})
    if not queued:
        _resolve(config, memory, home, now)
        return Report("reset", f"{said}. Applied to GitHub's {trunk} each of them changes "
                               "nothing: it holds their changes already, so nothing is queued",
                      {"kept": kept})
    return Report("requeued", f"{said}. They are queued again, rebased, as {branch}, for "
                              "the worker to test; a change among them that the owner "
                              "approves needs the approval again",
                  {"kept": kept, "branch": branch, "tip": tip})


# ── what the job queued or kept, seen through ───────────────────────────────

def _queue(config: Config, memory: dict[str, Any], branch: str, tip: str, now: float) -> None:
    jobqueue.enqueue(config.state_dir, {"kind": "branch", "branch": branch, "tip": tip,
                                        "pusher": "sync"})
    memory["requeues"][branch] = {"queued_at": now}


def _result(repo: Path, branch: str) -> dict[str, Any]:
    """What the worker last left for ``branch``; ``{}`` when there is nothing to read."""
    shown = gitio.run(repo, "show", f"refs/results/heads/{branch}:result.json")
    try:
        result = json.loads(shown.stdout) if shown.returncode == 0 else {}
    except ValueError:
        result = {}
    return result if isinstance(result, dict) else {}


def _waiting(config: Config) -> set[tuple[str, str]]:
    """``(branch, tip)`` of every entry in the worker's queue now. The worker removes an
    entry when it has finished with it, so one it is running is still here."""
    found = set()
    for path in jobqueue.pending(config.state_dir):
        try:
            entry = jobqueue.read(path)
        except (OSError, ValueError):   # finished between the listing and the reading
            continue
        found.add((str(entry.get("branch")), str(entry.get("tip"))))
    return found


def _resolve(config: Config, memory: dict[str, Any], old: str, now: float) -> None:
    """The kept tip ``old`` is accounted for: move it out of the tips that are named at
    every run. The new ref is written before the old one goes."""
    if gitio.resolve(config.repo, f"{STRANDED}{old}") == old:
        gitio.git(config.repo, "update-ref", f"{RESOLVED}{old}", old)
        gitio.git(config.repo, "update-ref", "-d", f"{STRANDED}{old}", old)
        memory["resolved"][f"{RESOLVED}{old}"] = now


def _finished(config: Config, memory: dict[str, Any], ref: str, tip: str, own: list[str],
              now: float) -> None:
    """A re-queued branch is done with: the tips it was made from are accounted for,
    and the branch goes, if it is still where it was read."""
    for old in own:
        _resolve(config, memory, old, now)
    gitio.run(config.repo, "update-ref", "-d", ref, tip)


def follow_requeues(config: Config, memory: dict[str, Any], now: float,
                    home: str) -> list[dict[str, Any]]:
    """See every branch this job queued through to the trunk; the ones not there yet,
    each with how it stands.

    The job is the pusher of such a branch (the guard refuses the name to everyone
    else), and nobody else answers the worker for it. In this order:

    * DONE, and removed, with the tip it was made from accounted for: the trunk contains
      it; or a later reset kept a tip that contains it (its commits are in that tip's
      own branch now); or it changes nothing against the trunk (a change and its
      revert). Each is an exact test. "The trunk has the same patches" is not asked: by
      git's comparison two patches that differ in indentation are the same.
    * JUDGED AND NOT MERGED (red, waiting for the owner's approval, refused): it STAYS as
      it is, and the record names it at every run. It is not rebased and not run again
      while nothing about it has changed: a red does not turn green by being rebased.
    * OVERTAKEN (the trunk moved on; the worker calls that stale and tells the pusher to
      rebase): rebased onto the trunk as it is now and queued again, under the same
      name. When it no longer rebases it is left for a person (``needs-a-person``) and
      not tried again on the same trunk.
    * NOT JUDGED and in no queue (a run cut off before the queueing, or a result the
      worker could not leave), or one the worker could not judge (:data:`AGAIN`):
      queued, at most once an hour.

    A branch a person has to deal with: fetch it, mend it, push it under a name of your
    own. The job's branch, and the tip it was made from, then stay named until the
    owner dismisses that tip (:func:`follow_stranded`).
    """
    repo = config.repo
    listed, waiting = [], _waiting(config)
    kept = gitio.refs_under(repo, STRANDED)
    for ref, tip in sorted(gitio.refs_under(repo, f"refs/heads/{REQUEUE}").items()):
        branch = ref[len("refs/heads/"):]
        own = [old for old in kept.values() if old.startswith(branch[len(REQUEUE):])]
        asked = memory["requeues"].setdefault(branch, {})
        if (gitio.is_ancestor(repo, tip, home)
                or any(old not in own and gitio.is_ancestor(repo, tip, old)
                       for old in kept.values())
                or (gitio.is_ancestor(repo, home, tip)
                    and not gitio.changed_files(repo, home, tip))):
            _finished(config, memory, ref, tip, own, now)
            continue
        result = _result(repo, branch)
        if result.get("tip") == tip:
            asked.update(tip=tip, state=str(result.get("state", "")))
        judged = str(asked.get("state", "")) if asked.get("tip") == tip else ""
        last = float(asked.get("queued_at", 0.0))
        if judged and judged != "stale" and judged not in AGAIN:
            state = judged
        elif not gitio.is_ancestor(repo, home, tip):
            state = "needs-a-person"
            if asked.get("failed_on") != home:
                why, new = _rebased(config, gitio.git(repo, "merge-base", home, tip), home, tip)
                if why:
                    asked["failed_on"] = home
                elif new == home:   # applied to the trunk, each commit changes nothing
                    _finished(config, memory, ref, tip, own, now)
                    continue
                else:
                    gitio.git(repo, "update-ref", ref, new, tip)
                    tip, state = new, "queued"
                    _queue(config, memory, branch, tip, now)
        elif (branch, tip) in waiting:
            state = "queued"
        else:
            state = judged or "queued"
            if now - last >= RECHECK_SECONDS:
                _queue(config, memory, branch, tip, now)
        listed.append({"branch": branch, "tip": tip, "state": state})
    live = {entry["branch"] for entry in listed}
    memory["requeues"] = {b: v for b, v in memory["requeues"].items() if b in live}
    return listed


def follow_stranded(config: Config, memory: dict[str, Any], now: float) -> list[str]:
    """The kept tips whose work is in neither trunk as far as the job can show, after
    the owner's dismissals have been taken.

    Such a tip is never removed for its age: it is the only thing that holds commits
    somebody merged. It leaves this list in three ways, each exact: its re-queued
    branch merged, or every one of its changes was in GitHub's trunk already
    (:func:`follow_requeues`, :func:`diverged`); or THE OWNER DISMISSES IT, by pushing
    ``refs/approvals/sync-dismiss/<tip>`` at that tip with the owner's key (the guard
    takes that namespace from nobody else, and a ref no owner is on record as pushing
    counts for nothing). A dismissal also removes the job's branch for that tip.

    A tip that is accounted for is kept the cleanup's age more, then removed.
    """
    repo, listed = config.repo, []
    for ref, old in sorted(gitio.refs_under(repo, STRANDED).items()):
        word = f"{DISMISS}{old}"
        if gitio.resolve(repo, word) == old and approvals.owner_push(config, word, old):
            _resolve(config, memory, old, now)
            branch = f"refs/heads/{REQUEUE}{old[:12]}"
            if gitio.resolve(repo, branch):
                gitio.run(repo, "update-ref", "-d", branch)
            continue
        listed.append(ref)
    accounted = gitio.refs_under(repo, RESOLVED)
    for ref in accounted:
        # One the job has no time for (its memory was lost) is given one now.
        if now - float(memory["resolved"].setdefault(ref, now)) > config.cleanup_days * DAY:
            gitio.git(repo, "update-ref", "-d", ref)
    memory["resolved"] = {ref: at for ref, at in memory["resolved"].items()
                          if gitio.resolve(repo, ref)}
    return listed


def follow(config: Config, memory: dict[str, Any], now: float) -> None:
    """Needs nothing of GitHub, so it is done at every run, whatever its ending."""
    home = gitio.resolve(config.repo, f"refs/heads/{config.trunk}")
    if home:
        memory["requeued"] = follow_requeues(config, memory, now, home)
    memory["kept"] = follow_stranded(config, memory, now)
    memory["requeued"] = [entry for entry in memory["requeued"]
                          if gitio.resolve(config.repo, f"refs/heads/{entry['branch']}")]


# ── one run ─────────────────────────────────────────────────────────────────

def reconcile(config: Config, memory: dict[str, Any], now: float) -> Report:
    """Compare the two trunks and do what the comparison calls for."""
    repo, trunk = config.repo, f"refs/heads/{config.trunk}"
    with hooks.locked(worker.trunk_lock(config)):
        # Under the worker's lock: a position read here has its note written.
        home = gitio.resolve(repo, trunk)
    there = gitio.resolve(repo, github_ref(config))
    if home == there:
        memory["last_success_at"] = now
        memory["checks"], memory["blocked"] = {}, {}
        _retire_side(config, memory)
        return Report("in-sync", f"{config.trunk} is {there[:12]} here and on GitHub")
    if not home or gitio.is_ancestor(repo, home, there):
        moved = gitio.run(repo, "update-ref", trunk, there, home or gitio.ZERO)
        if moved.returncode != 0:
            return Report("retry", f"{config.trunk} moved while GitHub's was being brought "
                                   "home; the next run starts over")
        memory["last_success_at"] = now
        memory["checks"], memory["blocked"] = {}, {}
        _retire_side(config, memory)
        return Report("brought-home", f"{config.trunk} is now GitHub's {there[:12]}")
    if gitio.is_ancestor(repo, there, home):
        return ahead(config, memory, now, there, home)
    return diverged(config, memory, now, there, home)


def _sync(config: Config, memory: dict[str, Any], now: float) -> Report:
    state, why = bring_home(config)
    if state == "unreachable":
        return Report(state, f"GitHub could not be reached ({why}); what was merged here "
                             "waits")
    if state:
        return Report(state, why)
    _drop_old(config, memory)
    return reconcile(config, memory, now)


def publish_status(config: Config, memory: dict[str, Any], report: Report,
                   now: float) -> dict[str, Any]:
    """Write the record at ``refs/sync/status``; the record."""
    repo = config.repo
    home = gitio.resolve(repo, f"refs/heads/{config.trunk}")
    there = gitio.resolve(repo, github_ref(config))
    count = gitio.run(repo, "rev-list", "--count", f"{there}..{home}") if home and there else None
    record = {
        # ``at`` is when the run began; ``ended_at`` when this record was written. A
        # reader that asks "is the job still running?" wants the second: a run that
        # took minutes leaves a record whose ``at`` is already that old.
        "run": memory["run"], "at": now, "ended_at": time.time(),
        "state": report.state, "detail": report.detail,
        "trunk": config.trunk, "here": home, "github": there,
        "ahead": int(count.stdout) if count is not None and count.returncode == 0 else None,
        "github_reachable": report.state != "unreachable",
        "last_success_at": memory["last_success_at"],
        "blocked": memory["blocked"] or None, "owed": memory["owed"],
        "side": memory["side"] or None, "drop": memory["drop"],
        "requeued": memory["requeued"], "stranded": memory["kept"],
        "told": memory["tell"],
    }
    blob = gitio.store_blob(repo, json.dumps(record, sort_keys=True, indent=1) + "\n")
    gitio.git(repo, "update-ref", STATUS_REF, blob)
    return record


def run_once(config: Config, now: float | None = None) -> Report:
    """One run. It never raises for what git, GitHub or the disk did: that is a run that
    ended in ``error``, recorded like any other, and the next run starts from what is
    there."""
    if not config.github_url:
        return Report("not-configured", "the settings name no repository on GitHub "
                                        "(github_url): nothing is synced")
    moment = time.time() if now is None else now
    memory = read_memory(config)
    memory["run"] = int(memory["run"]) + 1
    memory["tell"] = []
    try:
        report = _sync(config, memory, moment)
    except Exception as error:  # one failed run must not stop the next
        report = Report("error", f"{type(error).__name__}: {error}")
    try:
        # At every run, GitHub reachable or not: what was merged here and is in neither
        # trunk is looked at, queued again where that is the job's to do, and named.
        follow(config, memory, moment)
    except Exception as error:  # the run's own ending stands
        report.detail += (f" (what the job queued or kept could not be looked at: "
                          f"{type(error).__name__}: {error})")
    if memory["tell"]:
        report.detail += ". " + "; ".join(memory["tell"])
    branches = {entry["branch"][len(REQUEUE):] for entry in memory["requeued"]}
    out = [f"{entry['branch']} ({entry['state']})" for entry in memory["requeued"]]
    out += [ref for ref in memory["kept"] if ref[len(STRANDED):][:12] not in branches]
    if out:
        # Said at every run, whatever its ending: "in sync" must never be all a reader
        # sees while something that was merged here is in neither trunk.
        report.detail += (f". MERGED HERE ONCE AND NOT IN {config.trunk} NOW: "
                          f"{', '.join(out)}")
    try:
        write_memory(config, memory)
    except OSError as error:
        report.detail += f" (what the job remembers could not be saved: {error})"
    try:
        report.data["status"] = publish_status(config, memory, report, moment)
    except gitio.GitError as error:
        report.detail += f" (the record at {STATUS_REF} could not be written: {error})"
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="The homelab repository's sync with GitHub.")
    parser.add_argument("--once", action="store_true", help="one run, then exit")
    parser.add_argument("--interval", type=float, default=300.0,
                        help="seconds between runs (default: 300)")
    args = parser.parse_args(argv)
    share_state()
    config = load()
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    config.state_dir.mkdir(parents=True, exist_ok=True)
    with (config.state_dir / "sync.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("sync: another sync holds the lock; there is one sync job", file=sys.stderr)
            return 1
        while True:
            report = run_once(config)
            print(f"sync: {report.state}: {report.detail}", flush=True)
            if args.once:
                return 0 if report.state != "not-configured" else 1
            time.sleep(args.interval)
