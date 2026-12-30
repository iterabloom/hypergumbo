# SPDX-License-Identifier: AGPL-3.0-or-later
"""The runner: one machine that takes shares of jobs from the repository and runs them.

It PULLS. The machine it runs on is reached by nobody: it lists the repository's job
refs, claims one shard by creating ``refs/claims/<a>/<b>/<n>`` (the guard lets a claim
be created once, so of several runners exactly one gets each shard), runs it, and
pushes the result as a commit at ``refs/results/<a>/<b>/<n>``. A runner that is down
or busy never claims, and nothing has to know which runners are up. One shard at a
time; when it is done the runner looks again, so a shard a missing runner would have
taken is taken by the first to finish.

TWO KINDS OF JOB, AND THE KIND IS THE REF'S NAME, never what the job says:

* ``refs/jobs/worker/<n>``: the merge worker's. No client can push there (the guard),
  so a job under that name is the worker's own. It is run as the worker would run it
  itself: the trunk's pipeline under ``woodpecker exec`` (:func:`hglab.worker.run_here`).
  Before that the runner checks that the trunk commit the job names is in the history
  of the trunk as it fetches it. OFF unless the settings say ``worker_jobs``.
* any other ``refs/jobs/<a>/<b>``: a test job, pushed by ``<a>``. It may name test
  files and tests of those files to leave out, and nothing else: every name is checked
  against a pattern before anything runs. The commit is the tip of
  ``refs/scratch/<a>/<b>``. A job of this kind is never given ``exec``, whatever its
  blob claims.

WHAT A TEST SHARD RUNS IN. A container of the image the settings name, with no
network at all, started by this runner with its own script (``shard-run``, mounted
read-only), the clone, the package cache (read-only) and a prepared environment
(read-only). The environment (a virtual environment with the commit's packages
installed from the cache, and the grammars built) is made once per KEY and kept: the
key covers the cache, the image, every file that decides what is installed, and the
pusher's namespace, so no pusher's commit can prepare what another pusher's tests run
in. The ``pip install`` lines are the commit's own, read from the pytest step of its
pipeline file and checked character by character before they are handed over.

A MACHINE FAILURE IS NOT A TEST RESULT. If Docker, the fetch, the clone, the cache or
the preparation breaks, or pytest ends in any way but "ran, all passed" or "ran, some
failed", the result says ``machine_failure`` with the reason, and whoever pushed the
job runs that shard somewhere else. A refusal is reported the same way.

The runner runs as root, like the worker and for the same reason: steps write into a
clone as root, and what cannot be deleted fills the disk. Its SSH key and Docker's
socket stay outside every container it starts.

It also keeps this machine's copy of the package cache (:mod:`hglab.cachepub`, from
``refs/cache/wheels`` whenever that ref moves) and of the images the settings pin.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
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

from . import cachepub, gitio, policy, worker
from .config import ConfigError
from .config import from_dict as worker_config
from .execrun import RunResult

DEFAULT_PATH = "/etc/hg-homelab/runner.json"
WORKER_SPACE = "worker"
SHARD_RUN = Path(__file__).resolve().parent.parent / "shard-run"
#: Where a clone, the cache, the environment and the output are inside a container.
SRC, CACHE, ENV, OUT, SCRIPT = "/work/src", "/ci-cache", "/env", "/out", "/hg/shard-run"
PIPELINE = ".woodpecker/woodpecker.yml"
#: Files of a commit that decide what a prepared environment holds.
ENV_INPUTS = ("pyproject.toml", ".ci/constraints.txt", PIPELINE,
              "scripts/build-source-grammars", "scripts/ci-step-env", "scripts/ci-cache-check")
MAX_SHARDS = 64
MAX_FILES = 20_000
MAX_DESELECT = 200_000
LOG_BYTES = 2 * 1024 * 1024
RESULT_FILE_BYTES = 512 * 1024 * 1024
#: pytest's "ran, all passed" and "ran, some failed". Every other ending is not a
#: verdict on the tests.
TEST_VERDICTS = (0, 1)
#: Ends of a prepare that say WHY, for the result (shard-run's own exit codes).
PREPARE_REASONS = {97: "the package cache on this machine does not match the commit's pins",
                   98: "this machine has no package cache"}

_NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
TEST_FILE = re.compile(rf"(?:tests|packages/{_NAME}/tests)(?:/{_NAME})*/{_NAME}\.py\Z")
#: A test's id after its file: printable, one line, nothing a shell or an option reads.
TEST_ID = re.compile(r"[A-Za-z0-9_\[\]().,:=+@/ <>'\"!%*-]{1,400}\Z")
#: An install line as the pipeline writes them. No character a shell acts on: the line
#: is run by one. (So no ``<`` or ``>`` either; a pin is written ``==`` or ``~=``.)
INSTALL_LINE = re.compile(r"pip install [A-Za-z0-9 _.,=~\[\]\"/-]{1,2000}\Z")
_STEP = re.compile(r"^  - name: (\S+)\s*$")


#: What a runner answers when the job was gone by the time its claim had landed.
WITHDRAWN = "the job was withdrawn before this shard was started"


class Refused(Exception):
    """The job asks for something a runner does not do."""


class MachineFailure(Exception):
    """This machine could not run the job; the job was not judged."""


@dataclass(frozen=True)
class Settings:
    #: The repository, as git reaches it from this machine.
    remote: str
    #: This runner's own directory: its copy of the repository, its clones, its
    #: prepared environments, its log.
    work_dir: Path
    #: Where this machine's copy of the package cache is kept, or empty for none.
    cache_dir: str = ""
    machine: str = "runner"
    trunk: str = "dev"
    #: Whether the merge worker's jobs are taken at all.
    worker_jobs: bool = False
    image: str = "python:3.11-bookworm"
    #: ``{image name: digest}`` to hold the local images to, when the registry answers.
    images: dict[str, str] = field(default_factory=dict)
    docker: str = "docker"
    #: For a worker's job: the command that runs one pipeline (``run-exec``), the
    #: repository's name, the tool's own limit, and how to tell the network is down.
    run_command: tuple[str, ...] = ()
    repo_slug: str = "iterabloom/hypergumbo"
    exec_timeout: str = "2h"
    network_check: tuple[str, ...] = ()
    poll_seconds: float = 5.0
    prepare_seconds: float = 3600.0
    shard_seconds: float = 7200.0
    images_seconds: float = 3600.0
    git_seconds: float = 600.0
    #: Prepared environments kept, most recently used first.
    environments: int = 6
    #: pytest-xdist workers for a test shard: ``auto`` (one per processor) or a number.
    workers: str = "auto"

    @property
    def mirror(self) -> Path:
        return self.work_dir / "mirror.git"

    def as_worker(self) -> Any:
        """These settings as the worker's, for the code the two share."""
        return worker_config({
            "repo": str(self.mirror), "state_dir": str(self.work_dir / "state"),
            "work_dir": str(self.work_dir / "runs"), "pushers": {}, "trunk": self.trunk,
            "machine": self.machine, "run_command": list(self.run_command),
            "cache_dir": self.cache_dir, "repo_slug": self.repo_slug,
            "exec_timeout": self.exec_timeout, "network_check": list(self.network_check)})


def settings_from(data: dict[str, Any]) -> Settings:
    known = set(Settings.__dataclass_fields__)
    for key in data:
        if key not in known:
            raise ConfigError(f"unknown setting: {key}")
    for key in ("remote", "work_dir"):
        if not data.get(key):
            raise ConfigError(f"missing setting: {key}")
    values = dict(data)
    values["workers"] = str(values.get("workers", "auto"))
    if not re.fullmatch(r"auto|[1-9][0-9]{0,2}", values["workers"]):
        raise ConfigError(f"workers is 'auto' or a number, not {values['workers']!r}")
    values["work_dir"] = Path(values["work_dir"])
    for key in ("run_command", "network_check"):
        if key in values:
            values[key] = tuple(values[key])
    return Settings(**values)


def load(path: str | os.PathLike[str] | None = None) -> Settings:
    source = Path(path or os.environ.get("HG_RUNNER_CONFIG") or DEFAULT_PATH)
    try:
        return settings_from(json.loads(source.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError) as error:
        raise ConfigError(f"{source}: {error}") from error


def log(settings: Settings, **record: Any) -> None:
    try:
        settings.work_dir.mkdir(parents=True, exist_ok=True)
        with (settings.work_dir / "runner.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": time.time(), **record}, sort_keys=True) + "\n")
    except OSError:
        pass


# ── the repository ──────────────────────────────────────────────────────────

def _git(settings: Settings, *args: str) -> subprocess.CompletedProcess[str]:
    """A git command of the mirror that talks to the repository, with a limit: a
    repository that stops answering is this machine having nothing to do."""
    try:
        return subprocess.run(  # noqa: S603 -- git on PATH; the arguments are ours
            ["git", "-C", str(settings.mirror), *args], capture_output=True,  # noqa: S607
            text=True, encoding="utf-8", errors="surrogateescape", check=False,
            timeout=settings.git_seconds, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", "no answer in time")


def ensure_mirror(settings: Settings) -> None:
    if not (settings.mirror / "HEAD").is_file():
        settings.mirror.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(  # noqa: S603 -- git on PATH
            ["git", "init", "--quiet", "--bare", str(settings.mirror)],  # noqa: S607
            capture_output=True, check=True)


def listing(settings: Settings) -> dict[str, str] | None:
    """``{ref: object}`` for the refs a runner reads, or ``None`` when the repository
    does not answer."""
    done = _git(settings, "ls-remote", settings.remote, "refs/jobs/*", "refs/claims/*",
                "refs/results/*", cachepub.REF)
    if done.returncode != 0:
        return None
    found = {}
    for line in done.stdout.split("\n"):
        sha, _, name = line.partition("\t")
        if name:
            found[name] = sha
    return found


def fetch(settings: Settings, *refspecs: str) -> bool:
    return _git(settings, "fetch", "--quiet", "--no-tags", settings.remote,
                *refspecs).returncode == 0


def job_names(refs: dict[str, str]) -> list[tuple[str, str]]:
    """``(a, b)`` of every ``refs/jobs/<a>/<b>``, the worker's first, each kind in the
    order of its names."""
    jobs = []
    for ref in refs:
        parts = ref.split("/")
        if len(parts) == 4 and parts[:2] == ["refs", "jobs"]:
            jobs.append((parts[2], parts[3]))

    def order(job: tuple[str, str]) -> tuple[int, int, str, str]:
        mine = job[0] == WORKER_SPACE
        return (0 if mine else 1, int(job[1]) if mine and job[1].isdigit() else 0, *job)

    return sorted(jobs, key=order)


def read_job(settings: Settings, sha: str) -> dict[str, Any]:
    """The job's blob as a table; ``{}`` for anything that is not one."""
    size = gitio.run(settings.mirror, "cat-file", "-s", sha)
    try:
        if size.returncode != 0 or int(size.stdout.strip()) > 64 * 1024 * 1024:
            return {}
        data = json.loads(gitio.git(settings.mirror, "cat-file", "blob", sha))
    except (ValueError, gitio.GitError):
        return {}
    return data if isinstance(data, dict) else {}


def shards_of(space: str, job: dict[str, Any]) -> int:
    """How many shards a job has to claim. A job a runner cannot read has one: it is
    claimed, and refused, so its pusher is told and does not wait."""
    if space == WORKER_SPACE:
        return 1
    shards = job.get("shards")
    return min(len(shards), MAX_SHARDS) if isinstance(shards, list) and shards else 1


def claim(settings: Settings, space: str, name: str, shard: int) -> bool:
    """Whether this runner now holds the shard. The guard refuses a claim that exists."""
    blob = gitio.store_blob(settings.mirror, json.dumps(
        {"runner": settings.machine, "at": time.time()}, sort_keys=True) + "\n")
    return _git(settings, "push", "--quiet", settings.remote,
                f"{blob}:refs/claims/{space}/{name}/{shard}").returncode == 0


def push_result(settings: Settings, space: str, name: str, shard: int,
                files: dict[str, Path | str]) -> bool:
    """Push a commit holding ``files`` (a name to a path, or to text) as the result."""
    entries = []
    for filename, content in sorted(files.items()):
        if isinstance(content, Path):
            if not content.is_file() or content.stat().st_size > RESULT_FILE_BYTES:
                continue
            sha = gitio.git(settings.mirror, "hash-object", "-w", str(content))
        else:
            sha = gitio.store_blob(settings.mirror, content)
        entries.append(f"100644 blob {sha}\t{filename}")
    tree = gitio.git(settings.mirror, "mktree", stdin="\n".join(entries) + "\n")
    done = gitio.run(settings.mirror, "commit-tree", tree, "-m",
                     f"result of {space}/{name} shard {shard} on {settings.machine}",
                     env={**os.environ, "GIT_AUTHOR_NAME": "homelab runner",
                          "GIT_AUTHOR_EMAIL": "runner@homelab.invalid",
                          "GIT_COMMITTER_NAME": "homelab runner",
                          "GIT_COMMITTER_EMAIL": "runner@homelab.invalid"})
    if done.returncode != 0:
        return False
    return _git(settings, "push", "--quiet", "--force", settings.remote,
                f"{done.stdout.strip()}:refs/results/{space}/{name}/{shard}").returncode == 0


def _tail(path: Path) -> str:
    try:
        with path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - LOG_BYTES))
            return handle.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


# ── this machine's cache and images ─────────────────────────────────────────

def sync_cache(settings: Settings, refs: dict[str, str]) -> str:
    """Bring this machine's cache to what the repository publishes; what was done."""
    tip = refs.get(cachepub.REF, "")
    if not settings.cache_dir or not tip:
        return ""
    marker = settings.work_dir / "cache-tip"
    directory = Path(settings.cache_dir)
    try:
        if marker.read_text().strip() == tip and cachepub.key_of(directory):
            return ""
    except OSError:
        pass
    if not fetch(settings, f"+{cachepub.REF}:refs/hg/cache") \
            or gitio.resolve(settings.mirror, "refs/hg/cache") != tip:
        return "the published cache could not be fetched"
    try:
        key = cachepub.take(settings.mirror, tip, directory)
    except (cachepub.CacheError, gitio.GitError, OSError) as error:
        return f"the published cache was not taken: {error}"
    marker.write_text(tip + "\n")
    return f"cache {key[:12]} taken from {tip[:12]}"


def _docker(settings: Settings, *args: str, limit: float = 120.0,
            output: Path | None = None) -> int:
    """Docker's exit status; 125 (its own "the daemon failed") when it cannot be run or
    does not end in time."""
    try:
        if output is None:
            return subprocess.run(  # noqa: S603 -- the settings' docker, our arguments
                [settings.docker, *args], capture_output=True, check=False,
                timeout=limit).returncode
        with output.open("ab") as handle:
            return subprocess.run(  # noqa: S603 -- the settings' docker, our arguments
                [settings.docker, *args], stdout=handle, stderr=subprocess.STDOUT,
                check=False, timeout=limit).returncode
    except (OSError, subprocess.TimeoutExpired):
        return 125


def _docker_says(settings: Settings, *args: str) -> str:
    try:
        done = subprocess.run(  # noqa: S603 -- the settings' docker, our arguments
            [settings.docker, *args], capture_output=True, text=True, check=False, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def sync_images(settings: Settings) -> list[str]:
    """Pull each pinned image this machine does not hold at its digest; the names
    pulled. A registry that does not answer leaves the images as they are."""
    pulled = []
    for name, digest in sorted(settings.images.items()):
        if digest in _docker_says(settings, "image", "inspect", "--format",
                                  "{{json .RepoDigests}}", name):
            continue
        pinned = f"{name.rsplit(':', 1)[0]}@{digest}"
        if _docker(settings, "pull", "--quiet", pinned, limit=1800.0) == 0 \
                and _docker(settings, "tag", pinned, name) == 0:
            pulled.append(name)
    return pulled


# ── a worker's job ──────────────────────────────────────────────────────────

def run_worker_job(settings: Settings, name: str, job: dict[str, Any]) -> dict[str, Path | str]:
    """Run the trunk's pipeline for the worker's job ``name``; the files of its result."""
    branch, tip, trunk_at = (str(job.get(k, "")) for k in ("branch", "tip", "trunk_at"))
    result = RunResult(exit=1, machine=settings.machine, tip=tip, trunk_at=trunk_at)
    log_text = ""
    try:
        if not name.isdigit() or not policy.REF_NAME.match(f"refs/heads/{branch}") \
                or not re.fullmatch(r"[0-9a-f]{40}", tip) \
                or not re.fullmatch(r"[0-9a-f]{40}", trunk_at):
            raise Refused("the job does not name a branch, a tip and a trunk commit")
        if not fetch(settings, f"+refs/heads/{settings.trunk}:refs/heads/{settings.trunk}",
                     f"+refs/heads/{branch}:refs/heads/{branch}"):
            raise MachineFailure("the trunk and the branch could not be fetched")
        if not gitio.is_ancestor(settings.mirror, trunk_at, f"refs/heads/{settings.trunk}"):
            raise Refused(f"the trunk commit the job names, {trunk_at[:12]}, is not in the "
                          f"history of {settings.trunk}")
        if not gitio.ok(settings.mirror, "cat-file", "-e", f"{tip}^{{commit}}"):
            raise MachineFailure(f"the tip {tip[:12]} is no longer on {branch}")
        config = settings.as_worker()
        changed = gitio.changed_files(settings.mirror, trunk_at, tip)
        ran, told, offline, log_path = worker.run_here(config, int(name), branch, tip,
                                                       trunk_at, changed)
        ran.tip, ran.trunk_at, ran.offline, ran.skipped = tip, trunk_at, offline, told
        ran.machine = ran.machine or settings.machine
        result = ran
        log_text = _tail(Path(log_path)) if log_path else ""
    except Refused as refusal:
        result.machine_failure = f"refused: {refusal}"
    except MachineFailure as failure:
        result.machine_failure = str(failure)
    except Exception as error:   # whatever broke here, the change was not judged
        result.machine_failure = f"{type(error).__name__}: {error}"
    finally:
        if policy.REF_NAME.match(f"refs/heads/{branch}") and branch != settings.trunk:
            gitio.run(settings.mirror, "update-ref", "-d", f"refs/heads/{branch}")
    return {"result.json": result.to_json() + "\n", "log.txt": log_text}


# ── a test job ──────────────────────────────────────────────────────────────

def checked_shard(job: dict[str, Any], shard: int) -> tuple[list[str], list[str]]:
    """The test files of a shard and the tests to leave out, each checked; or
    :class:`Refused`."""
    shards = job.get("shards")
    if not isinstance(shards, list) or not 0 <= shard < len(shards) \
            or not isinstance(shards[shard], list) or not shards[shard]:
        raise Refused("a test job names test files, in shards; this one does not")
    files = shards[shard]
    if len(files) > MAX_FILES:
        raise Refused(f"the shard names {len(files)} files")
    for name in files:
        if not isinstance(name, str) or not TEST_FILE.match(name) or ".." in name.split("/"):
            raise Refused(f"not a test file: {str(name)[:120]!r}. A test job may name files "
                          "under tests/ and under a package's tests/, and nothing else")
    deselect = job.get("deselect", [])
    if not isinstance(deselect, list) or len(deselect) > MAX_DESELECT:
        raise Refused("the tests to leave out are not a list")
    wanted = set(files)
    kept = []
    for test in deselect:
        path, sep, rest = str(test).partition("::")
        if not isinstance(test, str) or not sep or not TEST_FILE.match(path) \
                or not TEST_ID.match(rest):
            raise Refused(f"not a test of a test file: {str(test)[:120]!r}")
        if path in wanted:
            kept.append(test)
    return list(files), kept


def install_lines(pipeline: str) -> list[str]:
    """The ``pip install`` lines of the pytest step of a pipeline file, in order, each
    checked; or :class:`MachineFailure` when there are none this runner can use.

    Read as text, by the file's own layout (a step begins ``  - name: <step>``): the
    machines that run this have Python and nothing else. A test holds this to what a
    YAML reader finds in the repository's own file.
    """
    found: list[str] = []
    inside = False
    for raw in pipeline.split("\n"):
        step = _STEP.match(raw)
        if step:
            inside = step.group(1) == "pytest"
            continue
        if raw[:1] not in (" ", ""):
            inside = False
        line = raw.strip()
        line = line[2:].strip() if line.startswith("- ") else line
        if inside and line.startswith("pip install "):
            if not INSTALL_LINE.match(line):
                raise MachineFailure(f"an install line this runner will not run: {line[:120]!r}")
            found.append(line)
    if not found:
        raise MachineFailure("the commit's pipeline file has no pytest step with install lines")
    return found


def environment_key(settings: Settings, space: str, commit: str, lines: list[str]) -> str:
    """What a prepared environment is named by: everything that decides its content,
    and whose it is."""
    inputs = gitio.git(settings.mirror, "ls-tree", "-r", commit, "--", *ENV_INPUTS, "packages")
    decided = sorted(line for line in inputs.split("\n")
                     if line.split("\t")[-1] in ENV_INPUTS or line.endswith("/pyproject.toml"))
    parts = [space, settings.image, _docker_says(settings, "image", "inspect", "--format",
                                                 "{{.Id}}", settings.image),
             cachepub.key_of(Path(settings.cache_dir)) if settings.cache_dir else "",
             hashlib.sha256(SHARD_RUN.read_bytes()).hexdigest(), *lines, *decided]
    return hashlib.sha256("\n".join(parts).encode("utf-8", "surrogateescape")).hexdigest()[:32]


def _container(settings: Settings, mode: str, *, clone: Path, env_dir: Path, out: Path,
               env_writable: bool) -> list[str]:
    """The ``docker run`` arguments for one use of ``shard-run``. Everything here is
    this runner's: the image, the command, the mounts, and no network.

    Python is left to keep its compiled files in the clone, which is deleted with it.
    Told not to, every Python process a test starts compiles what it imports again:
    measured on one file of tests that start many, twice the time."""
    args = ["run", "--rm", "--name", f"hg-shard-{secrets.token_hex(6)}", "--network", "none",
            "-v", f"{clone}:{SRC}", "-v", f"{SHARD_RUN}:{SCRIPT}:ro", "-v", f"{out}:{OUT}",
            "-v", f"{env_dir}:{ENV}" + ("" if env_writable else ":ro"),
            "-w", SRC, "-e", "SMART_TEST_ACTIVE=1", "-e", f"HG_SHARD_WORKERS={settings.workers}"]
    if settings.cache_dir:
        args += ["-v", f"{settings.cache_dir}:{CACHE}:ro"]
    return [*args, settings.image, "/bin/bash", SCRIPT, mode]


def _run_container(settings: Settings, arguments: list[str], limit: float, output: Path) -> int:
    """Run a container to its end or to ``limit``, and remove it either way. The limit
    ends the docker client, not the container: left alone it would go on using the
    machine with the clone mounted."""
    try:
        return _docker(settings, *arguments, limit=limit, output=output)
    finally:
        _docker(settings, "rm", "--force", arguments[arguments.index("--name") + 1])


def prune_environments(settings: Settings) -> None:
    root = settings.work_dir / "envs"
    try:
        kept = sorted((p for p in root.iterdir() if p.is_dir()),
                      key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    for old in kept[settings.environments:]:
        worker.remove_tree(old, root)


def run_test_shard(settings: Settings, space: str, name: str, shard: int,
                   job: dict[str, Any]) -> tuple[dict[str, Path | str], Path]:
    """Run one shard of the test job ``<space>/<name>``; the files of its result, and
    the directory they are in, which the caller removes once they are pushed."""
    started = time.time()
    record: dict[str, Any] = {"exit": 1, "machine": settings.machine, "machine_failure": "",
                              "shard": shard, "commit": "", "python": "", "seconds": 0.0}
    runs = settings.work_dir / "runs"
    work = runs / f"shard-{secrets.token_hex(6)}"
    clone, out = work / "src", work / "out"
    branch = f"refs/heads/hg-scratch/{space}/{name}"
    files: dict[str, Path | str] = {}
    try:
        tests, deselect = checked_shard(job, shard)
        if not fetch(settings, f"+refs/scratch/{space}/{name}:{branch}"):
            raise MachineFailure(f"refs/scratch/{space}/{name} could not be fetched")
        commit = gitio.git(settings.mirror, "rev-parse", "--verify", f"{branch}^{{commit}}")
        record["commit"] = commit
        lines = install_lines(gitio.git(settings.mirror, "show", f"{commit}:{PIPELINE}"))
        out.mkdir(parents=True)
        gitio.git(settings.mirror, "clone", "--quiet", "--no-hardlinks",
                  str(settings.mirror), str(clone))
        gitio.git(clone, "checkout", "--quiet", "--detach", commit)
        (out / "install.sh").write_text("\n".join(lines) + "\n")
        (out / "files.txt").write_text("\n".join(tests) + "\n")
        (out / "deselect.txt").write_text("".join(f"{test}\n" for test in deselect))
        env_dir = settings.work_dir / "envs" / environment_key(settings, space, commit, lines)
        log_file = out / "log.txt"
        if not (env_dir / "READY").is_file():
            worker.remove_tree(env_dir, settings.work_dir / "envs")
            env_dir.mkdir(parents=True)
            ended = _run_container(settings, _container(
                settings, "prepare", clone=clone, env_dir=env_dir, out=out, env_writable=True),
                settings.prepare_seconds, log_file)
            if ended != 0:
                worker.remove_tree(env_dir, settings.work_dir / "envs")
                raise MachineFailure(PREPARE_REASONS.get(
                    ended, f"preparing the environment ended {ended}"))
            (env_dir / "READY").write_text(f"{commit}\n")
        os.utime(env_dir)
        ended = _run_container(settings, _container(
            settings, "test", clone=clone, env_dir=env_dir, out=out, env_writable=False),
            settings.shard_seconds, log_file)
        record["exit"] = ended
        try:
            record["python"] = (env_dir / "python.txt").read_text().strip()[:80]
        except OSError:
            pass
        if ended not in TEST_VERDICTS:
            raise MachineFailure(f"the test run ended {ended}, which is not a verdict on the "
                                 "tests")
        if not (out / "junit.xml").is_file():
            raise MachineFailure("the test run left no report")
        files = {"junit.xml": out / "junit.xml", "coverage.db": out / "coverage.db"}
    except Refused as refusal:
        record["machine_failure"] = f"refused: {refusal}"
    except MachineFailure as failure:
        record["machine_failure"] = str(failure)
    except Exception as error:   # whatever broke here, the tests were not judged
        record["machine_failure"] = f"{type(error).__name__}: {error}"
    record["seconds"] = round(time.time() - started, 1)
    return {**files, "result.json": json.dumps(record, sort_keys=True) + "\n",
            "log.txt": _tail(out / "log.txt")}, work


# ── one look, and the loop ──────────────────────────────────────────────────

def once(settings: Settings) -> str:
    """Look at the repository once and run at most one shard; what was done."""
    ensure_mirror(settings)
    refs = listing(settings)
    if refs is None:
        return "the repository did not answer"
    said = sync_cache(settings, refs)
    if said:
        log(settings, state="cache", detail=said)
    for space, name in job_names(refs):
        if space == WORKER_SPACE and not settings.worker_jobs:
            continue
        job_ref = f"refs/jobs/{space}/{name}"
        if not fetch(settings, f"+{job_ref}:refs/hg/job"):
            continue
        job = read_job(settings, gitio.resolve(settings.mirror, "refs/hg/job"))
        for shard in range(shards_of(space, job)):
            if f"refs/claims/{space}/{name}/{shard}" in refs:
                continue
            if not claim(settings, space, name, shard):
                continue        # another runner got it, or the job is gone
            still = _git(settings, "ls-remote", settings.remote, job_ref)
            if still.returncode == 0 and not still.stdout.strip():
                # Whoever pushed it stopped waiting between the look and the claim.
                # It may have seen this claim all the same, and be waiting on it: it
                # is told, so it runs the shard itself now and not when its wait ends.
                push_result(settings, space, name, shard, {"result.json": json.dumps({
                    "exit": 1, "machine": settings.machine, "shard": shard,
                    "machine_failure": WITHDRAWN}, sort_keys=True) + "\n"})
                log(settings, state="withdrawn", job=f"{space}/{name}", shard=shard)
                return f"{space}/{name} shard {shard} was withdrawn: not run"
            work: Path | None = None
            try:
                if space == WORKER_SPACE:
                    files = run_worker_job(settings, name, job)
                else:
                    files, work = run_test_shard(settings, space, name, shard, job)
                pushed = push_result(settings, space, name, shard, files)
            finally:
                if work is not None:
                    worker.remove_tree(work, settings.work_dir / "runs")
                gitio.run(settings.mirror, "update-ref", "-d",
                          f"refs/heads/hg-scratch/{space}/{name}")
            prune_environments(settings)
            outcome = json.loads(str(files["result.json"]))
            detail = outcome.get("machine_failure") or f"exit {outcome.get('exit')}"
            log(settings, state="ran", job=f"{space}/{name}", shard=shard, detail=detail,
                pushed=pushed)
            return f"ran {space}/{name} shard {shard}: {detail}" + (
                "" if pushed else " (the result could not be pushed)")
    return "nothing to do"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="runner", description="Take shares of jobs from the repository and run them.")
    parser.add_argument("--once", action="store_true", help="look once, and exit")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    try:
        settings = load()
    except ConfigError as error:
        print(f"runner: {error}", file=sys.stderr)
        return 1
    settings.work_dir.mkdir(parents=True, exist_ok=True)
    with (settings.work_dir / "runner.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("runner: another runner holds the lock; a machine has one", file=sys.stderr)
            return 1
        images_at = 0.0
        while True:
            if settings.images and time.monotonic() - images_at >= settings.images_seconds:
                images_at = time.monotonic()
                for name in sync_images(settings):
                    print(f"runner: pulled {name}", flush=True)
            try:
                did = once(settings)
            except Exception as error:   # one bad look must not end the service
                did = f"error: {type(error).__name__}: {error}"
                log(settings, state="error", detail=did)
            if did not in ("nothing to do", "the repository did not answer") or args.once:
                print(f"runner: {did}", flush=True)
            if args.once:
                return 0
            if did.startswith("ran "):
                continue        # look again at once: there may be a shard nobody took
            time.sleep(settings.poll_seconds)
