# SPDX-License-Identifier: AGPL-3.0-or-later
"""The typed self-map on a runner: this checkout's heaviest check, made on another machine.

``scripts/typed-self-map`` takes half an hour and 13 GB here, one at a time. A runner
(``scripts/homelab/hglab/runner.py``) has the memory, and the check can go on there beside
the tests here. This module sends it and reads the answer.

HOW IT GOES THERE. As a test job of one file, ``tests/typed_self_map_job.py``, which
starts the commit's own ``scripts/typed-self-map``. A runner knows nothing of self-maps
and needs no change for them: it runs a named test file of the commit sent, in a container
without a network, as it does any other. The settings, the scratch commit, the claims and
the withdrawal are those of smart-test's remote runs (:mod:`smart_test_remote`).

THE TYPE CHECKER GOES WITH IT. The map is typed by scip-python, which runs on Node.js, and
the container has neither. The job's commit carries this machine's own copies, so the map
there is typed by the program that would type it here; scip-python must be the version
the repository pins (``scip_python_install.SCIP_PYTHON_PINNED_VERSION``). They are packed
once per version and kept under the cache directory: the same bytes each time, so git
stores and sends them once. They go to the runners' repository and nowhere else.

THE ANSWER, as the exit status, with the reason on the last line:

* **0** the check passed there, **1** a gate went red there: the verdict of the script,
  with the runner's name;
* **90**, no verdict: run it here. Nothing is configured, nobody took the job, the runner
  could not run it, it refused to start there (``NOT RUN``), or the build or its indexer
  was killed there. None of these says anything about the change, so none is ever shown as
  a pass or as a failure.

``<log-dir>/commit.txt`` names the commit that was checked, for the caller to compare with
the one it is about to trust; the script's logs are beside it.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import signal
import sys
import tarfile
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

import smart_test_remote as remote
from smart_test_remote import Unavailable

DECLINED = remote.DECLINED
JOB = "tests/typed_self_map_job.py"
BOX = ".hg-self-map-tools/tools.tar.xz"
PIN_FILE = "packages/hypergumbo-core/src/hypergumbo_core/scip_python_install.py"
#: Seconds a runner that took the job is waited for, unless the clone's settings say.
RESULT_WAIT = 3600.0
#: How a verdict of the script reads when the run, and not the change, failed.
NO_VERDICT = re.compile(r"typed self-map: (KILLED|NOT RUN|GAVE UP)|THE MAP HAS NO TYPED PASS")
WRAPPER = ('#!/bin/sh\nhere=$(dirname "$0")\n'
           'exec "$here/node" "$here/../scip-python/index.js" "$@"\n')


# ── the type checker and its Node.js ────────────────────────────────────────

def pinned_version(repo: Path) -> str:
    found = re.search(r'^SCIP_PYTHON_PINNED_VERSION = "([^"]+)"', (repo / PIN_FILE).read_text(),
                      re.MULTILINE)
    if not found:
        raise Unavailable(f"{PIN_FILE} names no pinned version of scip-python")
    return found.group(1)


def pack_tools(repo: Path, env: dict[str, str]) -> Path:
    """This machine's scip-python and Node.js in one archive; :class:`Unavailable` when
    they are not what a runner can use."""
    if (platform.system(), platform.machine()) != ("Linux", "x86_64"):
        raise Unavailable("the runners are Linux on x86_64, and this machine's Node.js is not")
    program = shutil.which("scip-python", path=env.get("PATH"))
    node = shutil.which("node", path=env.get("PATH"))
    if not program or not node:
        raise Unavailable("scip-python and node are not both on PATH here, so there are none to send")
    package = Path(program).resolve().parent
    try:
        version = json.loads((package / "package.json").read_text())["version"]
    except (OSError, ValueError, KeyError):
        raise Unavailable(f"{program} is not scip-python as npm installs it") from None
    if version != pinned_version(repo):
        raise Unavailable(f"scip-python here is {version}, the repository pins {pinned_version(repo)}")
    if not (package / "node_modules").is_dir():
        raise Unavailable(f"scip-python's own packages are not beside it in {package}")
    binary = Path(node).resolve()
    stat = binary.stat()
    kept = Path(env.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "hypergumbo-self-map-tools"
    target = kept / f"scip-python-{version}-node-{stat.st_size}-{stat.st_mtime_ns}.tar.xz"
    if target.is_file():
        return target

    def plain(member: tarfile.TarInfo) -> tarfile.TarInfo:
        """Nothing of this machine in the archive, and the same bytes each time."""
        member.uid = member.gid = member.mtime = 0
        member.uname = member.gname = ""
        return member

    kept.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=kept) as scratch:
        wrapper = Path(scratch) / "scip-python"
        wrapper.write_text(WRAPPER)
        wrapper.chmod(0o755)
        fresh = Path(scratch) / "tools.tar.xz"
        with tarfile.open(fresh, "w:xz", preset=1) as archive:
            archive.add(wrapper, "bin/scip-python", filter=plain)
            archive.add(binary, "bin/node", filter=plain)
            archive.add(package, "scip-python", filter=plain)
        fresh.replace(target)
    return target


# ── the run ─────────────────────────────────────────────────────────────────

def _wait(run: remote.Run) -> tuple[str, str]:
    """``(the result's ref, its object)`` once a runner answered."""
    shard = remote.Shard(0, [JOB])
    if not run._wait_for_claims([shard]):
        raise Unavailable(f"no runner took it within {run.settings.claim_wait:.0f} s")
    run.say("a runner has taken it")
    wait = run.settings.result_wait or RESULT_WAIT
    deadline = time.monotonic() + wait
    ref = f"refs/results/{run.space}/0"
    while True:
        answer = (run.refs() or {}).get(ref)
        if answer:
            return ref, answer
        if time.monotonic() >= deadline:
            raise Unavailable(f"the runner that took it did not answer within {wait:.0f} s")
        run.sleep(run.settings.poll)


def read_answer(run: remote.Run, ref: str, answer: str, commit: str,
                logs: Path) -> tuple[int, str]:
    """The script's exit status and verdict, its logs put under ``logs``."""
    fetched = remote._git(run.repo, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                          run.settings.remote, ref, env=run.env)
    try:
        if fetched.returncode != 0:
            raise ValueError("not fetched")

        def blob(name: str) -> str:
            done = remote._git(run.repo, "cat-file", "blob", f"{answer}:{name}", env=run.env)
            if done.returncode != 0:
                raise ValueError(name)
            return done.stdout

        result = json.loads(blob("result.json"))
        machine = str(result.get("machine") or "a runner")
        if result.get("machine_failure"):
            raise Unavailable(f"{machine} could not run it: {str(result['machine_failure'])[:300]}")
        if result.get("commit") != commit:
            raise Unavailable(f"{machine} answered for another commit")
        root = ET.fromstring(blob("junit.xml"))  # noqa: S314 -- our runners' report
        told = {p.get("name", ""): p.get("value", "") for p in root.iter("property")}
        status, verdict = int(told["exit"]), told["verdict"]
    except (ValueError, KeyError, TypeError, AttributeError, ET.ParseError):
        raise Unavailable("the runner's answer is not one this version reads") from None
    for name, text in told.items():
        if re.fullmatch(r"log:[a-z]+\.log", name):
            (logs / name[len("log:"):]).write_text(text, encoding="utf-8")
    if status not in (0, 1) or NO_VERDICT.search(verdict) \
            or not verdict.startswith("typed self-map: PASS" if status == 0 else "typed self-map: FAIL"):
        raise Unavailable(f"{machine} came to no verdict (exit {status}): {verdict[:300]}")
    return status, f"{verdict} [on {machine}]"


def run(argv: list[str], *, env: dict[str, str] | None = None,
        sleep: Callable[[float], None] = time.sleep, out: Any = None,
        pack: Callable[[Path, dict[str, str]], Path] = pack_tools) -> int:
    parser = argparse.ArgumentParser(prog="typed-self-map-remote")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--log-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    env = dict(os.environ if env is None else env)
    out = sys.stdout if out is None else out
    logs: Path = args.log_dir
    attempt: remote.Run | None = None
    try:
        settings = remote.read_settings(args.repo_root, env)
        if settings is None:
            raise Unavailable("no runners are configured (git config --local smart-test.remote)")
        logs.mkdir(parents=True, exist_ok=True)
        head = remote._git(args.repo_root, "rev-parse", "HEAD", env=env).stdout.strip()
        commit = remote.scratch_commit(args.repo_root, env, {BOX: pack(args.repo_root, env)})
        (logs / "commit.txt").write_text(head + "\n")
        attempt = remote.Run(args.repo_root, settings, None, env, True, sleep, out,
                             name="typed self-map")
        job = remote._git(args.repo_root, "hash-object", "-w", "--stdin", env=env,
                          stdin=json.dumps({"shards": [[JOB]], "deselect": []}) + "\n")
        try:
            pushed = attempt.push(f"{commit}:refs/scratch/{attempt.space}",
                                  f"{job.stdout.strip()}:refs/jobs/{attempt.space}")
            if pushed.returncode != 0:
                raise Unavailable("the job could not be pushed to the runners' repository "
                                  f"({remote.refusal(pushed.stderr)})")
            ref, answer = _wait(attempt)
            status, verdict = read_answer(attempt, ref, answer, commit, logs)
        finally:
            attempt.remove()
    except Unavailable as problem:
        print(f"typed self-map: not had from a runner: {problem}", file=out, flush=True)
        return DECLINED
    finally:
        if attempt is not None:
            shutil.rmtree(attempt.work, ignore_errors=True)
    (logs / "verdict.txt").write_text(verdict + "\n", encoding="utf-8")
    print(verdict, file=out, flush=True)
    return status


def main(argv: list[str] | None = None) -> int:
    # Told to stop (prepr stopped, or was): withdraw the job and remove the commit first.
    signal.signal(signal.SIGTERM, remote._stopped)
    return run(list(sys.argv[1:] if argv is None else argv))
