# SPDX-License-Identifier: AGPL-3.0-or-later
"""One run of the per-PR pipeline under ``woodpecker exec``, and what it found.

THE INVOCATION (:func:`exec_arguments`) is the same wherever a run happens. It tells
``exec`` what the server knows from the forge and ``exec`` does not:

* ``--pipeline-event pull_request``, ``--commit-branch <trunk>``, ``--commit-sha <tip>``;
* ``--commit-refspec <branch>:<trunk>``, the only source of ``CI_COMMIT_TARGET_BRANCH``
  for a pull-request event, which the pipeline reads when it fetches its base;
* ``--pipeline-changed-files``, the list the pipeline's path filters are judged by. AN
  EMPTY LIST IS REFUSED HERE: to ``exec`` an empty string is not "no files" but one file
  with an empty name, most steps' filters then do not match, and ``exec`` exits 0 having
  tested nothing. A name with a comma is refused too: the flag is a comma list;
* the repository's name, as constants naming GitHub and never read from ``origin``
  (``--repo-clone-ssh-url``, ``--env CI_REPO=``): ``exec``'s own ``--repo`` sets nothing;
* ``--disable-update-check`` on the tool, which otherwise asks GitHub for a newer
  version of itself, and a ``--timeout`` (the default is one hour);
* the package cache, when the machine has one (``--backend-docker-volumes``), and
  ``--env HG_CI_NETWORK=none`` when the run is to be told there is no network.

WHAT A RUN FOUND (:class:`RunResult`). ``exec`` prints only the first failing step, and
exits 0 when every step that ran passed, so its exit code cannot say WHICH steps ran.
Docker can: each step is a container labelled ``wp_step=<name>``, and ``docker events``
gives its start and its exit code with no change to the pipeline (:func:`parse_events`).
``scripts/homelab/run-exec`` wraps the two and writes the result as JSON; the worker
starts that one command and reads that one file, which is also what a test replaces.

WHOSE STEPS THEY ARE. The label carries a step's name and nothing about the run it
belongs to, and Docker reports every container on the machine. Another pipeline running
there at the same time (a server-driven run on the same Docker host) would be read as
this run's steps: its failing lint as this run's red, its passing pytest as the pytest
this run left out. So each run is given a name of its own, ``--env HG_HOMELAB_RUN=<id>``,
which reaches every one of its step containers; ``run-exec`` looks at each container as
it starts (``docker inspect``) and counts only those that carry this run's name. A
container it could not look at, and a step this run ran in two containers, are the
machine failing: which steps ran is then not known.
"""

from __future__ import annotations

import argparse
import json
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from .config import Config

#: Where the package cache is mounted in a step container.
CACHE_MOUNT = "/ci-cache"
#: The variable that names a run in each of its step containers.
RUN_VARIABLE = "HG_HOMELAB_RUN"
EVENTS_FORMAT = ('{{.Action}}|{{index .Actor.Attributes "wp_step"}}|'
                 '{{index .Actor.Attributes "exitCode"}}|{{.Actor.ID}}')
#: The longest changed-files list passed on a command line. One argument may be about
#: 128 KiB on Linux; beyond that the tool cannot be started at all.
MAX_CHANGED_BYTES = 100_000


def exec_arguments(config: Config, *, clone: Path, pipeline: Path, tip: str, branch: str,
                   changed: list[str], offline: bool, run_id: str = "") -> list[str]:
    """The arguments after the tool's name. Refuses a list it cannot pass faithfully."""
    if not changed:
        raise ValueError("no changed files: exec would read an empty list as one file "
                         "with an empty name and leave most steps out")
    with_comma = [name for name in changed if "," in name]
    if with_comma:
        raise ValueError(f"a changed file's name holds a comma, and the list is a comma "
                         f"list: {with_comma[0]!r}")
    joined = ",".join(changed)
    if len(joined.encode("utf-8", "surrogateescape")) > MAX_CHANGED_BYTES:
        raise ValueError(f"the changed-files list is {len(changed)} names, longer than one "
                         "command-line argument may be")
    args = [
        "--disable-update-check", "exec", "--local", "--backend-engine", "docker",
        "--repo-path", str(clone),
        "--pipeline-event", "pull_request",
        "--commit-branch", config.trunk,
        "--commit-sha", tip,
        "--commit-refspec", f"{branch}:{config.trunk}",
        "--repo-clone-ssh-url", f"git@github.com:{config.repo_slug}.git",
        "--env", f"CI_REPO={config.repo_slug}",
        "--timeout", config.exec_timeout,
        "--pipeline-changed-files", joined,
    ]
    if run_id:
        args += ["--env", f"{RUN_VARIABLE}={run_id}"]
    if config.cache_dir:
        args += ["--backend-docker-volumes", f"{config.cache_dir}:{CACHE_MOUNT}:ro"]
    if offline:
        args += ["--env", "HG_CI_NETWORK=none"]
    return [*args, str(pipeline)]


@dataclass
class RunResult:
    """What one run found. ``steps`` maps a step's name to its exit code, or to ``None``
    for a step that started and whose end was not seen."""

    exit: int
    steps: dict[str, int | None] = field(default_factory=dict)
    machine: str = ""
    cli_version: str = ""
    image_digest: str = ""
    #: Set by a machine whose Docker, clone or install broke: the MACHINE failed, and the
    #: change was not judged. Never a red.
    machine_failure: str = ""
    #: What a runner says it ran, so a result is never taken for another job's.
    tip: str = ""
    trunk_at: str = ""
    #: From a runner: whether it told the run it had no network, and the steps that
    #: then ended early, each with what it said.
    offline: bool = False
    skipped: dict[str, str] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(self.__dict__, sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> "RunResult":
        data: dict[str, Any] = json.loads(text)
        steps = {str(k): (None if v is None else int(v)) for k, v in
                 (data.get("steps") or {}).items()}
        skipped = {str(k): str(v) for k, v in (data.get("skipped") or {}).items()}
        return cls(exit=int(data["exit"]), steps=steps, machine=str(data.get("machine", "")),
                   cli_version=str(data.get("cli_version", "")),
                   image_digest=str(data.get("image_digest", "")),
                   machine_failure=str(data.get("machine_failure", "")),
                   tip=str(data.get("tip", "")), trunk_at=str(data.get("trunk_at", "")),
                   offline=bool(data.get("offline", False)), skipped=skipped)


def _event(line: str) -> tuple[str, str, str, str] | None:
    """``(action, step, exit code, container)`` of one ``docker events`` line."""
    parts = line.strip().split("|")
    if len(parts) not in (3, 4) or not parts[1]:
        return None
    return parts[0], parts[1], parts[2], parts[3] if len(parts) == 4 else ""


def parse_events(lines: Iterable[str]) -> dict[str, int | None]:
    """``{step: exit code}`` from ``docker events`` lines in :data:`EVENTS_FORMAT`.

    A step that started and has no ``die`` line is ``None``: the run was cut short, and
    that is not a pass. A step that failed stays failed: a later exit 0 under the same
    name does not make it a pass.
    """
    steps: dict[str, int | None] = {}
    for line in lines:
        event = _event(line)
        if event is None:
            continue
        action, step, code, _container = event
        if action == "start":
            steps.setdefault(step, None)
        elif action == "die":
            ended = int(code) if code.lstrip("-").isdigit() else 1
            if steps.get(step) in (None, 0):
                steps[step] = ended
    return steps


def twice_run(lines: Iterable[str]) -> list[str]:
    """The steps that ran in more than one container."""
    seen: dict[str, set[str]] = {}
    for line in lines:
        event = _event(line)
        if event is not None and event[3]:
            seen.setdefault(event[1], set()).add(event[3])
    return sorted(step for step, containers in seen.items() if len(containers) > 1)


class Watch:
    """Reads ``docker events`` as they come and keeps the lines of THIS run's containers.

    ``env_of`` gives a container's environment (``docker inspect``), or ``None`` when it
    could not be read. With no ``run_id`` every container is taken.
    """

    def __init__(self, run_id: str, env_of: Callable[[str], list[str] | None]) -> None:
        self.run_id, self.env_of = run_id, env_of
        self.lines: list[str] = []
        self.unseen: list[str] = []
        self._mine: set[str] = set()

    def take(self, line: str) -> None:
        event = _event(line)
        if event is None:
            return
        action, step, _code, container = event
        if not self.run_id:
            self.lines.append(line)
        elif action == "start":
            env = self.env_of(container)
            if env is None:
                self.unseen.append(step)
            elif f"{RUN_VARIABLE}={self.run_id}" in env:
                self._mine.add(container)
                self.lines.append(line)
        elif container in self._mine:
            self.lines.append(line)

    def read(self, stream: Iterable[str]) -> None:
        for line in stream:
            self.take(line)


# ruff: noqa: S603, S607 -- docker and the pipeline tool, by name, with our own arguments


def _said(command: list[str]) -> str | None:
    """A command's standard output, or ``None`` when it failed or could not start."""
    try:
        done = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError:
        return None
    return done.stdout if done.returncode == 0 else None


def main(argv: list[str] | None = None) -> int:
    """``run-exec --result FILE --log FILE [--run-id ID] [--cli PATH] -- <exec arguments>``

    Starts ``docker events`` first, so no step's start is missed, runs the pipeline tool
    with its output in the log, gives the last events a moment to arrive, and writes a
    :class:`RunResult`. A tool that cannot be started, an event stream that ended before
    the run did, a step container that could not be looked at, and a step that ran in
    two containers are the MACHINE failing: the result says so, and the change is not
    judged by a run nobody could watch.
    """
    parser = argparse.ArgumentParser(description="Run woodpecker exec and record what ran.")
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--cli", default="woodpecker-cli")
    parser.add_argument("--machine", default="")
    parser.add_argument("--run-id", default="",
                        help=f"the value of {RUN_VARIABLE} in this run's step containers")
    parser.add_argument("--image", default="python:3.11-bookworm")
    parser.add_argument("--settle", type=float, default=1.0,
                        help="seconds to let docker events start; twice that to let the "
                             "last ones arrive (default: 1)")
    parser.add_argument("rest", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    rest = args.rest[1:] if args.rest[:1] == ["--"] else args.rest

    def env_of(container: str) -> list[str] | None:
        out = _said(["docker", "inspect", "--format",
                     "{{range .Config.Env}}{{println .}}{{end}}", container])
        return None if out is None else out.split("\n")

    watch = Watch(args.run_id, env_of)
    failure, code = "", 1
    try:
        watcher = subprocess.Popen(
            ["docker", "events", "--filter", "type=container", "--filter", "event=start",
             "--filter", "event=die", "--filter", "label=wp_step",
             "--format", EVENTS_FORMAT],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        reader = threading.Thread(target=watch.read, args=(watcher.stdout,), daemon=True)
        reader.start()
        try:
            time.sleep(args.settle)
            with args.log.open("w") as log:
                code = subprocess.run([args.cli, *rest], stdout=log,
                                      stderr=subprocess.STDOUT, check=False).returncode
            time.sleep(2 * args.settle)
            ended = watcher.poll()
            if ended is not None:
                failure = (f"docker events ended before the run did (exit {ended}): "
                           "which steps ran is not known")
        finally:
            if watcher.poll() is None:
                watcher.send_signal(signal.SIGTERM)
            watcher.wait()
            reader.join(timeout=30)
    except OSError as error:
        failure = f"a tool could not be started: {error}"
    if not failure and watch.unseen:
        failure = (f"a step container could not be looked at when it started "
                   f"({', '.join(sorted(set(watch.unseen)))}): whose steps ran is not known")
    doubled = twice_run(watch.lines)
    if not failure and doubled:
        failure = f"ran in two containers: {', '.join(doubled)}: which result is the step's is not known"

    result = RunResult(
        exit=code, steps={} if failure else parse_events(watch.lines), machine=args.machine,
        cli_version=(_said([args.cli, "--disable-update-check", "--version"]) or "").strip(),
        image_digest=(_said(["docker", "image", "inspect", "--format",
                             "{{if .RepoDigests}}{{index .RepoDigests 0}}{{else}}{{.Id}}{{end}}",
                             args.image]) or "").strip(),
        machine_failure=failure)
    args.result.write_text(result.to_json() + "\n")
    return 0
