# SPDX-License-Identifier: AGPL-3.0-or-later
"""smart-test's remote runs: a large selection split across the machines that run for
the repository, with this machine as the fallback for any part of it.

``scripts/smart-test`` selects the test files and judges the result, as ever. At the
one place where it starts pytest it first offers the run to this module
(``scripts/smart-test-remote run``), which answers in one of three ways:

* **90, "run it yourself"**: nothing was done and nothing is left behind. No remote is
  configured, the selection is small, or the run is of a kind runners are not sent.
  Said in one line only when the run WOULD have gone to runners but could not.
* **91, "it could not be done remotely"**: only under ``--remote``, which asks for a
  remote run or a failure, never a fallback.
* anything else is the run's own verdict, as pytest would give it (0 passed, 1
  failed, 5 nothing ran), with the merged junit report, the merged coverage data and
  a log where smart-test looks for them.

HOW A RUN GOES. The work in progress is committed (a commit object only: the index
and the working tree are not touched) and pushed to ``refs/scratch/<id>/<run>``, with
a job at ``refs/jobs/<id>/<run>`` that names the selected test files in shards, split
by stored durations so the shards are about as long as each other. Shards are WHOLE
FILES: a module's build-once fixture stays on one machine. Runners claim shards
(``scripts/homelab/hglab/runner.py``) and push results.

WHAT IS RUN HERE INSTEAD, each said in one line with its reason:

* everything, when the repository does not take the push, or no shard is claimed
  within the wait;
* ONE SHARD, when it is still unclaimed after the wait while others were claimed.
  The job is withdrawn first, so no runner claims it a moment later, and the claims
  are read again after that: a claim that landed in between is honoured;
* ONE SHARD, when its runner reports a machine failure, answers for another commit,
  or stops answering;
* WHAT A RUNNER SKIPPED, in one more run after the shards. A runner has another Python,
  runs as root and lacks the optional libraries, so it skips tests that run here, and a
  skip is green: without this, sending a run away would drop them without a word. The
  test functions are named as the report names them (every parameter of one that was
  skipped for some), and a module skipped whole is run whole. Under ``--remote``, which
  runs nothing here, their number is said instead.

A test FAILURE on a runner is a failure. It is reported and never rerun.

WHAT IS SENT. The work in progress as git would add it (every change, and every new
file ``.gitignore`` does not name), the selected test files, and the tests of them the
by-statement selector left out. Nothing else: a run with pytest arguments of the
caller's own (``-k``, ``-x``, a marker, a node id) is run here, because a runner runs
one fixed command. smart-test's own arguments (workers, coverage scope, its plugins)
are recognised and dropped: the runner has its equivalents. The whole suite
(``--full``) is run here: it is given as directories, and which files pytest collects
from a directory is pytest's to say.

WHAT A REMOTE RUN DOES NOT LEAVE: a run record. Whether every test of a file ran is
what the record vouches for, and that is known per pytest process here, not across
machines. The junit report, the coverage data (with its per-test contexts) and the
stored durations are left as after any run.

THE RUNNERS' PYTHON IS NOT THIS ONE'S. A test that passes on one and fails on the
other is a real difference, reported as whatever the machine that ran it found.
``smart-test-remote compare A.xml B.xml`` lists the tests whose outcome differs between
two junit reports (one run with ``--remote``, one with ``--local``). Coverage is
measured where a test ran and judged here.

SETTINGS, in THIS CLONE's git configuration and nowhere else (``git config --local
smart-test.<name> <value>``; worktrees of the clone share it). Not the environment and
not the user's global configuration: a test's throwaway repository must never find
them.

=================  ======================================================================
``remote``         the runners' repository, a remote's name or a URL; unset means no
                   remote runs at all
``remoteId``       this machine's pusher id there
``shards``         shards at most (default 4)
``remoteSeconds``  go remote at this many estimated local seconds or more (default 45)
``claimWait``      seconds to wait for claims (default 60)
``resultWait``     seconds to wait for a claimed shard's result (default: 900, and four
                   times what the shard is estimated to take here)
=================  ======================================================================

``--local`` and ``--remote`` on smart-test's command line override the threshold; the
second fails where it would have run anything here.

The estimate (``run_forecast.py``) is what the run would still take here: the stored
durations of the selected files' tests (a test never run counts as an average one)
divided by this machine's processors, and the start-up, collection and wrap-up around
them. The type gate and the selection are over when it is made, and are spent whichever
way the run goes, so they are not in it. What packing the work, waiting for claims and
fetching and merging results took is stored after each run there.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

import run_forecast

DECLINED, REFUSED = 90, 91
TARGETS, JUNIT = "@TARGETS@", "@JUNIT@"
#: Where a runner's container has the checkout: the prefix of the paths in its
#: coverage data.
RUNNER_SRC = "/work/src"
_NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
#: What a runner accepts as a test file (``hglab.runner.TEST_FILE``; a test holds the
#: two together).
TEST_FILE = re.compile(rf"(?:tests|packages/{_NAME}/tests)(?:/{_NAME})*/{_NAME}\.py\Z")
#: smart-test's own pytest arguments, of which a runner has its equivalent: options
#: that take their value as the next argument, plugins it loads, ``--name=value`` forms.
OWN_WITH_VALUE = ("-n",)
OWN_PLUGINS = ("pytest_fail_grace", "pytest_statement_deselect", "pytest_source_reads",
               "pytest_run_outcome")
OWN_PREFIXES = ("--dist=", "--fail-grace=", "--statement-deselect=", "--source-reads-dir=",
                "--source-reads-hash-only=", "--source-reads-flush=", "--run-outcome=",
                "--rootdir=", "--cov-context=", "--cov=", "--cov-report=", "--cov-config=",
                "--junit-xml=", "--tb=")
#: Of those, what a shard run here is NOT given: it would write one run's outcome file
#: per shard, and report coverage per shard. The merged run reports once.
NOT_PER_SHARD = ("--run-outcome=", "--cov-report=")
GIT_SECONDS = 120.0


class Unavailable(Exception):
    """The run cannot be had remotely; the message says why, in one line."""


@dataclass(frozen=True)
class Settings:
    remote: str
    pusher: str
    shards: int = 4
    threshold: float = 45.0
    claim_wait: float = 60.0
    #: ``0``: from the estimate (see :meth:`Run.result_wait`).
    result_wait: float = 0.0
    poll: float = 2.0


@dataclass
class Shard:
    index: int
    files: list[str]
    #: Where it ran: a runner's name, or ``"here"``.
    where: str = ""
    why_here: str = ""
    exit: int | None = None
    python: str = ""
    junit: Path | None = None
    coverage: Path | None = None
    log: Path | None = None


def _git(repo: Path, *args: str, env: dict[str, str], stdin: str | None = None,
         limit: float = GIT_SECONDS) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(  # noqa: S603 -- git on PATH; the arguments are ours
            ["git", "-C", str(repo), *args], input=stdin, capture_output=True,  # noqa: S607
            text=True, check=False, timeout=limit, env={**env, "GIT_TERMINAL_PROMPT": "0"})
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", "no answer in time")


def read_settings(repo: Path, env: dict[str, str]) -> Settings | None:
    """This clone's settings, or ``None`` when it names no remote."""
    def value(name: str) -> str:
        return _git(repo, "config", "--local", "--get", f"smart-test.{name}",
                    env=env).stdout.strip()

    def number(name: str, default: float) -> float:
        try:
            got = float(value(name) or default)
        except ValueError:
            return default
        return got if got > 0 else default

    remote, pusher = value("remote"), value("remoteId")
    if not remote:
        return None
    if not re.fullmatch(_NAME, pusher):
        raise Unavailable("git config smart-test.remoteId (this machine's pusher id on "
                          "the runners' repository) is not set")
    return Settings(remote=remote, pusher=pusher, shards=max(1, int(number("shards", 4))),
                    threshold=number("remoteSeconds", 45.0),
                    claim_wait=number("claimWait", 60.0),
                    result_wait=number("resultWait", 0.0), poll=number("poll", 2.0))


# ── what may be sent, and how it is split ───────────────────────────────────

@dataclass
class Command:
    """smart-test's pytest command, read for what a runner can stand in for."""
    #: Up to and including ``pytest``.
    prefix: list[str]
    #: What a shard run here is given, with :data:`TARGETS` and :data:`JUNIT` in place.
    kept: list[str]
    #: Test files named as arguments (an explicit run), in order.
    files: list[str]
    #: Arguments a runner has no equivalent of.
    foreign: list[str]
    #: The file of tests the by-statement selector left out, or ``""``.
    deselect: str = ""
    #: The run would have printed a coverage table.
    report: bool = True
    cov_config: str = ""


def _measured_there(repo: Path) -> list[str]:
    """What a runner measures (``scripts/homelab/shard-run``): every package's source. A
    shard run here measures the same. With less, its tests leave no lines for a package
    the other shards did measure, and the coverage gate reads the gap as lines no test
    reached."""
    return [f"--cov={found.relative_to(repo)}" for found in sorted(repo.glob("packages/*/src"))
            if found.is_dir()]


def read_command(local: list[str], repo: Path) -> Command | None:
    """``local`` sorted into what is smart-test's own, what is a test file and what is
    neither; ``None`` when it is not a pytest command."""
    if "pytest" not in local:
        return None
    at = local.index("pytest")
    command = Command(prefix=local[:at + 1], kept=[], files=[], foreign=[])
    arguments = local[at + 1:]
    index = 0
    while index < len(arguments):
        arg = arguments[index]
        pair = arguments[index:index + 2]
        index += 1
        if arg in OWN_WITH_VALUE and len(pair) == 2:
            command.kept += pair
            index += 1
        elif arg == "-p" and len(pair) == 2 and pair[1] in OWN_PLUGINS:
            if pair[1] != "pytest_run_outcome":
                command.kept += pair
            index += 1
        elif arg == TARGETS or arg.startswith(OWN_PREFIXES):
            if arg == "--cov-report=":
                command.report = False
            if arg.startswith("--statement-deselect="):
                command.deselect = arg.split("=", 1)[1]
            if arg.startswith("--cov-config="):
                command.cov_config = arg.split("=", 1)[1]
            if arg.startswith("--cov="):
                command.kept += [a for a in _measured_there(repo) or [arg] if a not in command.kept]
            elif not arg.startswith(NOT_PER_SHARD):
                command.kept.append(arg)
        elif TEST_FILE.match(arg) and (repo / arg).is_file():
            command.files.append(arg)
        else:
            command.foreign.append(arg)
            command.kept.append(arg)
    if TARGETS not in command.kept:
        command.kept.insert(0, TARGETS)
    command.kept.append("--cov-report=")
    return command


def split(files: list[str], seconds: dict[str, float], shards: int) -> list[list[str]]:
    """``files`` in at most ``shards`` groups of about equal stored duration: longest
    first, each to the group that is lightest so far. A file with no stored duration
    counts as the mean of those that have one, so unknown files spread out."""
    known = [seconds[f] for f in files if seconds.get(f)]
    mean = sum(known) / len(known) if known else 1.0
    groups: list[tuple[float, list[str]]] = [(0.0, []) for _ in range(max(1, min(shards, len(files))))]
    for name in sorted(files, key=lambda f: (-(seconds.get(f) or mean), f)):
        lightest = min(range(len(groups)), key=lambda i: (groups[i][0], i))
        weight, members = groups[lightest]
        groups[lightest] = (weight + (seconds.get(name) or mean), [*members, name])
    return [members for _weight, members in groups if members]


def identity(repo: Path, env: dict[str, str]) -> str:
    """``Name <email>`` as this clone commits, or :class:`Unavailable` when no identity
    is configured. Never a guessed one: what git would make up from the machine's
    account and host name is nobody's sign-off."""
    def given(key: str, variable: str) -> bool:
        return bool(env.get(variable)
                    or _git(repo, "config", "--get", key, env=env).stdout.strip())

    if not (given("user.name", "GIT_COMMITTER_NAME")
            and given("user.email", "GIT_COMMITTER_EMAIL")):
        raise Unavailable("git user.name and user.email are not set, so the work in "
                          "progress cannot be committed")
    ident = _git(repo, "var", "GIT_COMMITTER_IDENT", env=env).stdout.strip()
    found = re.match(r"(.+ <[^<>]*>) \d+ [-+]\d{4}\Z", ident)
    if not found:
        raise Unavailable("git gives no committer identity for the work in progress")
    return found.group(1)


def scratch_commit(repo: Path, env: dict[str, str],
                   carried: dict[str, Path] | None = None) -> str:
    """The work in progress as a commit: HEAD's tree with every change and every new
    file that is not ignored. The index and the working tree are not touched.
    ``carried`` adds files of elsewhere, each at the path it is keyed by.

    It is committed as any commit of this clone is: by the configured identity, with
    its ``Signed-off-by`` line (``git commit -s``). The repository's own pre-push hook
    refuses a commit without one, on every ref."""
    signed = identity(repo, env)
    with tempfile.TemporaryDirectory() as scratch:
        own = {**env, "GIT_INDEX_FILE": str(Path(scratch) / "index")}
        add = []
        for path, source in (carried or {}).items():
            blob = _git(repo, "hash-object", "-w", "--no-filters", str(source), env=own)
            add.append(["update-index", "--add", "--cacheinfo",
                        f"100644,{blob.stdout.strip()},{path}"])
        for command in (["read-tree", "HEAD"], ["add", "--all"], *add, ["write-tree"]):
            done = _git(repo, *command, env=own)
            if done.returncode != 0:
                raise Unavailable(f"the work in progress could not be committed "
                                  f"(git {command[0]}: {done.stderr.strip()[:200]})")
        made = _git(repo, "commit-tree", done.stdout.strip(), "-p", "HEAD", "-m",
                    f"smart-test: work in progress\n\nSigned-off-by: {signed}", env=own)
        if made.returncode != 0:
            raise Unavailable(f"the work in progress could not be committed "
                              f"({made.stderr.strip()[:200]})")
        return made.stdout.strip()


def refusal(stderr: str) -> str:
    """The line of a refused push that says why: the first the other side or a hook
    wrote, not git's closing "failed to push some refs"."""
    lines = [re.sub(r"\x1b\[[0-9;]*m", "", line).strip() for line in stderr.splitlines()]
    lines = [line for line in lines if line and not line.startswith(
        ("To ", "error: failed to push some refs", "hint:", "!", "="))]
    told = [line[len("remote:"):].strip() for line in lines if line.startswith("remote:")]
    return ([line for line in told if line] or lines or ["no answer"])[0][:200]


# ── merging what the shards left ────────────────────────────────────────────

def coverage_command(env: dict[str, str]) -> list[str]:
    """``coverage`` as smart-test runs it (the one on PATH), or this interpreter's."""
    found = shutil.which("coverage", path=env.get("PATH"))
    return [found] if found else [sys.executable, "-m", "coverage"]


def is_coverage_data(path: Path) -> bool:
    try:
        with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as data:
            data.execute("select version from coverage_schema").fetchone()
        return True
    except sqlite3.Error:
        return False


def skipped_tests(report: Path, repo: Path) -> list[str]:
    """What ``report`` says was skipped, as names pytest takes: ``file::Class::function``,
    or the file when the whole module was. A test expected to fail is no skip."""
    names = []
    for case in ET.parse(report).getroot().iter("testcase"):  # noqa: S314 -- our runners'
        skip = case.find("skipped")
        if skip is None or skip.get("type") == "pytest.xfail":
            continue
        # xdist's loadgroup writes ``name@group``; a parameter is ``name[...]``.
        where, name = case.get("classname", ""), case.get("name", "")
        parts = (where or name).split(".")
        for end in range(len(parts), 0, -1):
            path = "/".join(parts[:end]) + ".py"
            if (repo / path).is_file():
                function = re.split(r"[\[@]", name, maxsplit=1)[0]
                names.append("::".join([path, *parts[end:], function]) if where else path)
                break
    return list(dict.fromkeys(names))


def without_skips(report: Path) -> None:
    """Take the skipped tests out of ``report``: they are in the report of the run here."""
    tree = ET.parse(report)  # noqa: S314 -- our runners' report
    for suite in tree.getroot().iter("testsuite"):
        for case in suite.findall("testcase"):
            skip = case.find("skipped")
            if skip is not None and skip.get("type") != "pytest.xfail":
                suite.remove(case)
                for key in ("tests", "skipped"):
                    suite.set(key, str(max(0, int(suite.get(key, 0) or 0) - 1)))
    tree.write(report, encoding="utf-8", xml_declaration=True)


def merge_junit(reports: list[Path], target: Path) -> dict[str, int]:
    """One report holding every suite of ``reports``; the totals."""
    root = ET.Element("testsuites")
    totals = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    for report in reports:
        top = ET.parse(report).getroot()  # noqa: S314 -- our runners' reports, and ours
        for suite in ([top] if top.tag == "testsuite" else top.iter("testsuite")):
            root.append(suite)
            for key in totals:
                totals[key] += int(suite.get(key, 0) or 0)
    ET.ElementTree(root).write(target, encoding="utf-8", xml_declaration=True)
    return totals


def merge_coverage(files: list[Path], target: Path, repo: Path, env: dict[str, str]) -> str:
    """Combine the shards' coverage data into ``target``, with a runner's paths read as
    this checkout's; ``""``, or why it could not be done."""
    if not files:
        return ""
    with tempfile.TemporaryDirectory() as scratch:
        rc = Path(scratch) / "combine.rc"
        rc.write_text(f"[paths]\nsource =\n    {repo}\n    {RUNNER_SRC}\n")
        copies = []
        for number, data in enumerate(files):
            copy = Path(scratch) / f".coverage.shard{number}"
            shutil.copyfile(data, copy)
            copies.append(str(copy))
        target.unlink(missing_ok=True)
        done = subprocess.run(  # noqa: S603 -- coverage, on files this run made or checked
            [*coverage_command(env), "combine", f"--rcfile={rc}", f"--data-file={target}",
             *copies], cwd=repo, env=env, capture_output=True, text=True, check=False)
        return "" if done.returncode == 0 else (
            (done.stderr or done.stdout).strip()[-300:] or f"coverage combine ended {done.returncode}")


def result_line(totals: dict[str, int], seconds: float) -> str:
    """The last line of the merged log, in pytest's own form: smart-test reads it."""
    passed = totals["tests"] - totals["failures"] - totals["errors"] - totals["skipped"]
    parts = [f"{count} {word}" for count, word in (
        (totals["failures"], "failed"), (passed, "passed"), (totals["skipped"], "skipped"),
        (totals["errors"], "errors")) if count]
    return f"===== {', '.join(parts) or 'no tests ran'} in {seconds:.2f}s ====="


def compare(first: Path, second: Path) -> list[str]:
    """The tests whose outcome differs between two reports, one line each."""
    def outcomes(report: Path) -> dict[str, str]:
        found = {}
        for case in ET.parse(report).getroot().iter("testcase"):  # noqa: S314 -- ours
            name = f"{case.get('classname', '')}::{case.get('name', '')}"
            found[name] = next((child.tag for child in case
                                if child.tag in ("failure", "error", "skipped")), "passed")
        return found

    one, two = outcomes(first), outcomes(second)
    return [f"{name}: {one.get(name, 'not run')} / {two.get(name, 'not run')}"
            for name in sorted(set(one) | set(two)) if one.get(name) != two.get(name)]


# ── the run ─────────────────────────────────────────────────────────────────

class Run:
    def __init__(self, repo: Path, settings: Settings, command: Command | None,
                 env: dict[str, str], forced: bool, sleep: Callable[[float], None], out: Any,
                 name: str = "smart-test") -> None:
        #: ``None`` for a job that is not smart-test's: nothing of it is run here.
        self.command = command if command is not None else Command([], [], [], [])
        self.repo, self.settings, self.env = repo, settings, env
        self.forced, self.sleep, self.out = forced, sleep, out
        self.speaker = name
        #: Seconds per step of ``run_forecast.REMOTE``.
        self.took: dict[str, float] = {}
        #: Where a pytest run in this checkout leaves its coverage data.
        self.local_coverage = repo / ".coverage"
        self.name = f"{int(time.time())}-{secrets.token_hex(4)}"
        self.space = f"{settings.pusher}/{self.name}"
        self.work = Path(tempfile.mkdtemp(prefix="smart-test-remote-"))

    @contextlib.contextmanager
    def timing(self, step: str) -> Iterator[None]:
        """Add what the block takes to ``step``'s seconds (``run_forecast.REMOTE``)."""
        began = time.monotonic()
        try:
            yield
        finally:
            self.took[step] = self.took.get(step, 0.0) + time.monotonic() - began

    def say(self, text: str) -> None:
        print(f"{self.speaker}: {text}", file=self.out, flush=True)

    def refs(self) -> dict[str, str] | None:
        done = _git(self.repo, "ls-remote", self.settings.remote,
                    f"refs/claims/{self.space}/*", f"refs/results/{self.space}/*", env=self.env)
        if done.returncode != 0:
            return None
        return {name: sha for sha, _, name in
                (line.partition("\t") for line in done.stdout.split("\n")) if name}

    def push(self, *refspecs: str) -> subprocess.CompletedProcess[str]:
        return _git(self.repo, "push", "--quiet", self.settings.remote, *refspecs, env=self.env)

    def withdraw(self) -> None:
        self.push(f":refs/jobs/{self.space}")

    def remove(self) -> None:
        """Withdraw the job and remove the scratch commit, and look that both are gone:
        a push stopped in flight can write its refs a moment after it was stopped."""
        for _ in range(3):
            self.withdraw()
            self.push(f":refs/scratch/{self.space}")
            left = _git(self.repo, "ls-remote", self.settings.remote,
                        f"refs/jobs/{self.space}", f"refs/scratch/{self.space}", env=self.env)
            if left.returncode != 0 or not left.stdout.strip():
                return
            time.sleep(0.5)

    def here(self, shard: Shard, why: str) -> None:
        """Run a shard on this machine, with the command smart-test would have run.

        Its coverage data is left where pytest leaves it and moved afterwards. Its
        place is NOT put in the environment (``COVERAGE_FILE``): tests that run
        coverage of their own inherit the environment, and would combine and delete
        this run's files."""
        if self.forced:
            raise Unavailable(f"shard {shard.index + 1}: {why}")
        self.say(f"shard {shard.index + 1} of the remote run is run here: {why}")
        self._run_here(shard, why)

    def skipped_there(self, shards: list[Shard]) -> list[Shard]:
        """Run here what the runners skipped (the module docstring); the shards, with one
        more for it when there was any."""
        there = [s for s in shards if s.where != "here" and s.junit and s.junit.is_file()]
        names = list(dict.fromkeys(
            name for s in there if s.junit for name in skipped_tests(s.junit, self.repo)))
        if not names:
            return shards
        if self.forced:
            self.say(f"{len(names)} test function(s) or module(s) were skipped by the runners "
                     "and are NOT run here (--remote)")
            return shards
        self.say(f"running here the {len(names)} test function(s) or module(s) the runners skipped")
        extra = Shard(len(shards), names)
        self._run_here(extra, "the runners skipped these")
        for shard in there:
            if shard.junit:
                without_skips(shard.junit)
        return [*shards, extra]

    def _run_here(self, shard: Shard, why: str) -> None:
        shard.where, shard.why_here = "here", why
        shard.junit = self.work / f"junit-{shard.index}.xml"
        shard.coverage = self.work / f"coverage-{shard.index}.db"
        shard.log = self.work / f"log-{shard.index}.txt"
        command = list(self.command.prefix)
        for arg in self.command.kept:
            if arg == TARGETS:
                command += shard.files
            else:
                command.append(arg.replace(JUNIT, str(shard.junit)))
        self.local_coverage.unlink(missing_ok=True)
        with shard.log.open("wb") as handle:
            shard.exit = subprocess.run(  # noqa: S603 -- smart-test's own pytest command
                command, cwd=self.repo, stdout=handle, stderr=subprocess.STDOUT, check=False,
                env=self.env).returncode
        if self.local_coverage.is_file():
            shutil.move(str(self.local_coverage), shard.coverage)

    def take(self, shard: Shard, commit: str, answer: str) -> str:
        """Fetch a shard's result (the commit ``answer``, as the listing named it) and
        keep its files; ``""``, or why it is no result. No ref is made in this clone:
        the objects are fetched and read by name."""
        ref = f"refs/results/{self.space}/{shard.index}"
        if not re.fullmatch(r"[0-9a-f]{40,64}", answer) or _git(
                self.repo, "fetch", "--quiet", "--no-tags", "--no-write-fetch-head",
                self.settings.remote, ref, env=self.env).returncode != 0:
            return "its result could not be fetched"
        try:
            def blob(name: str, to: Path | None = None) -> bytes:
                done = subprocess.run(  # noqa: S603 -- git on PATH; the arguments are ours
                    ["git", "-C", str(self.repo), "cat-file", "blob", f"{answer}:{name}"],  # noqa: S607
                    capture_output=True, check=True, env=self.env)
                if to is not None:
                    to.write_bytes(done.stdout)
                return done.stdout

            result = json.loads(blob("result.json"))
            shard.log = self.work / f"log-{shard.index}.txt"
            try:
                blob("log.txt", shard.log)
            except subprocess.CalledProcessError:
                shard.log.write_text("")
            if result.get("machine_failure"):
                return f"its runner ({result.get('machine', '?')}) could not run it: " \
                       f"{str(result['machine_failure'])[:300]}"
            if result.get("commit") != commit:
                return "its runner answered for another commit"
            if result.get("exit") not in (0, 1):
                return f"its runner reported an ending that is no verdict ({result.get('exit')})"
            shard.junit = self.work / f"junit-{shard.index}.xml"
            shard.coverage = self.work / f"coverage-{shard.index}.db"
            blob("junit.xml", shard.junit)
            blob("coverage.db", shard.coverage)
            ET.parse(shard.junit)  # noqa: S314 -- our runners' report: read, or not a result
            if not is_coverage_data(shard.coverage):
                return "its result is not one this version reads"
            shard.exit, shard.where = int(result["exit"]), str(result.get("machine") or "a runner")
            shard.python = str(result.get("python", ""))
            return ""
        except (subprocess.CalledProcessError, ValueError, KeyError, TypeError, ET.ParseError):
            return "its result is not one this version reads"

    def go(self, files: list[str], deselect: list[str], seconds: dict[str, float]) -> list[Shard]:
        """Send the run, wait, and run here whatever no runner ran; the shards, each
        with what it left. :class:`Unavailable` when nothing can be sent at all (or,
        forced, when any part of it would have to be run here)."""
        shards = [Shard(i, group) for i, group in
                  enumerate(split(files, seconds, self.settings.shards))]
        began = time.monotonic()
        commit = scratch_commit(self.repo, self.env)
        job = _git(self.repo, "hash-object", "-w", "--stdin", env=self.env, stdin=json.dumps(
            {"shards": [s.files for s in shards], "deselect": deselect}, sort_keys=True) + "\n")
        if job.returncode != 0:
            raise Unavailable("the job could not be written "
                              f"({job.stderr.strip()[:200]})")
        # From before the push: stopped while it is in flight, the refs may be there
        # already, and they are removed like any others.
        try:
            pushed = self.push(f"{commit}:refs/scratch/{self.space}",
                               f"{job.stdout.strip()}:refs/jobs/{self.space}")
            if pushed.returncode != 0:
                raise Unavailable("the job could not be pushed to the runners' repository "
                                  f"({refusal(pushed.stderr)})")
            self.took["packing"] = time.monotonic() - began
            with self.timing("claims"):
                claimed = self._wait_for_claims(shards)
            if not claimed:
                raise Unavailable(f"no runner claimed a shard within "
                                  f"{self.settings.claim_wait:.0f} s")
            for shard in shards:
                if shard.index not in claimed:
                    self.here(shard, f"no runner claimed it within "
                                     f"{self.settings.claim_wait:.0f} s")
            self._wait_for_results([s for s in shards if s.index in claimed], commit, seconds)
        finally:
            self.remove()
        return shards

    def _wait_for_claims(self, shards: list[Shard]) -> set[int]:
        def claimed_now() -> set[int] | None:
            refs = self.refs()
            if refs is None:
                return None
            return {s.index for s in shards if f"refs/claims/{self.space}/{s.index}" in refs}

        deadline = time.monotonic() + self.settings.claim_wait
        while True:
            claimed = claimed_now()
            if claimed is not None and len(claimed) == len(shards):
                return claimed
            if time.monotonic() >= deadline:
                break
            self.sleep(self.settings.poll)
        # The job is withdrawn BEFORE the claims are read for the last time: a runner
        # that claims after this does not run (it checks the job is still there), and
        # one whose claim landed just before is seen.
        self.withdraw()
        return claimed_now() or set()

    def result_wait(self, shards: list[Shard], seconds: dict[str, float]) -> float:
        """How long a claimed shard is waited for: the setting, or 900 s (an environment
        may have to be prepared first) and four times what the longest of them is
        estimated to take here."""
        if self.settings.result_wait > 0:
            return self.settings.result_wait
        longest = max((sum(seconds.get(f, 0.0) for f in s.files) for s in shards), default=0.0)
        return 900.0 + 4.0 * longest / max(1, os.cpu_count() or 1)

    def _wait_for_results(self, waiting: list[Shard], commit: str,
                          seconds: dict[str, float]) -> None:
        wait = self.result_wait(waiting, seconds)
        deadline = time.monotonic() + wait
        while waiting:
            refs = self.refs() or {}
            for shard in list(waiting):
                if f"refs/results/{self.space}/{shard.index}" in refs:
                    waiting.remove(shard)
                    with self.timing("results"):
                        why = self.take(shard, commit,
                                        refs[f"refs/results/{self.space}/{shard.index}"])
                    if why:
                        self.here(shard, why)
            if waiting and time.monotonic() >= deadline:
                for shard in waiting:
                    self.here(shard, f"its runner did not answer within {wait:.0f} s")
                return
            if waiting:
                self.sleep(self.settings.poll)

    def table(self, coverage: Path) -> str:
        """The coverage table pytest would have printed, of the merged data."""
        rc = [f"--rcfile={self.command.cov_config}"] if self.command.cov_config else []
        done = subprocess.run(  # noqa: S603 -- coverage, on the file this run made
            [*coverage_command(self.env), "report", f"--data-file={coverage}", *rc,
             "--show-missing"], cwd=self.repo, env=self.env, capture_output=True, text=True,
            check=False)
        return done.stdout

    def finish(self, shards: list[Shard], junit: Path, log: Path, coverage: Path,
               started: float) -> int:
        """Merge what the shards left into smart-test's files; the run's verdict."""
        totals = merge_junit([s.junit for s in shards if s.junit and s.junit.is_file()], junit)
        problem = merge_coverage([s.coverage for s in shards
                                  if s.coverage and s.coverage.is_file()], coverage, self.repo,
                                 self.env)
        with log.open("w", encoding="utf-8", errors="replace") as handle:
            for shard in shards:
                handle.write(f"\n##### shard {shard.index + 1} of {len(shards)} "
                             f"({len(shard.files)} files) on {shard.where}"
                             f"{' ' + shard.python if shard.python else ''} #####\n")
                if shard.log and shard.log.is_file():
                    handle.write(shard.log.read_text(encoding="utf-8", errors="replace"))
            if problem:
                handle.write(f"\nERROR: the shards' coverage data could not be combined: "
                             f"{problem}\n")
            elif self.command.report and coverage.is_file():
                handle.write("\n" + self.table(coverage))
            handle.write("\n" + result_line(totals, time.time() - started) + "\n")
        runners = sorted({s.where for s in shards if s.where != "here"})
        pythons = sorted({s.python for s in shards if s.python})
        self.say(f"{len(shards)} shard(s): {len(shards) - sum(s.where == 'here' for s in shards)} "
                 f"on runners ({', '.join(runners) or 'none'}"
                 f"{'; ' + ', '.join(pythons) if pythons else ''}), "
                 f"{sum(s.where == 'here' for s in shards)} here")
        codes = [s.exit for s in shards]
        if problem:
            return 3
        for code in codes:
            if code not in (0, 1, 5):
                return int(code or 3)
        if 1 in codes or totals["failures"] or totals["errors"]:
            return 1
        return 5 if totals["tests"] == 0 else 0


def run(argv: list[str], *, env: dict[str, str] | None = None,
        sleep: Callable[[float], None] = time.sleep, out: Any = None,
        timings: Path | None = None) -> int:
    parser = argparse.ArgumentParser(prog="smart-test-remote run")
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--mode", choices=("auto", "remote"), default="auto")
    parser.add_argument("--junit", type=Path, required=True)
    parser.add_argument("--log", type=Path, required=True)
    parser.add_argument("--coverage", type=Path, required=True)
    parser.add_argument("--targets-file", type=Path)
    parser.add_argument("local", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    env = dict(os.environ if env is None else env)
    out = sys.stdout if out is None else out
    forced = args.mode == "remote"
    started = time.time()

    def decline(why: str, *, said: bool = True) -> int:
        if forced:
            print(f"smart-test: --remote: {why}", file=out, flush=True)
            return REFUSED
        if said:
            print(f"smart-test: run here, not on runners: {why}", file=out, flush=True)
        return DECLINED

    try:
        settings = read_settings(args.repo_root, env)
    except Unavailable as problem:
        return decline(str(problem))
    if settings is None:
        return decline("no remote is configured (git config --local smart-test.remote)",
                       said=False)
    command = read_command(args.local[1:] if args.local[:1] == ["--"] else args.local,
                           args.repo_root)
    if command is None:
        return decline("the local command was not given")
    selected = args.targets_file.read_text().split() if args.targets_file else []
    files = list(dict.fromkeys(selected + command.files))
    timings = run_forecast.TIMINGS if timings is None else timings
    seconds = run_forecast.file_seconds(files, args.repo_root, timings)
    estimate = (sum(seconds.values()) / max(1, os.cpu_count() or 1)
                + run_forecast.around(len(files), timings))
    if not forced and estimate < settings.threshold:
        return DECLINED
    not_files = [f for f in files
                 if not TEST_FILE.match(f) or not (args.repo_root / f).is_file()]
    if not files or not_files:
        return decline("the selection is not a list of test files"
                       + (f" ({not_files[0]})" if not_files else ""))
    if command.foreign:
        return decline("runners are not sent pytest arguments "
                       f"({' '.join(command.foreign[:4])})")
    deselect: list[str] = []
    if command.deselect:
        try:
            deselect = [line for line in Path(command.deselect).read_text().splitlines() if line]
        except OSError:
            return decline("the list of tests left out could not be read")
    attempt = Run(args.repo_root, settings, command, env, forced, sleep, out)
    attempt.local_coverage = args.coverage
    try:
        attempt.say(f"{len(files)} test files, about {estimate:.0f} s here: asking the runners")
        shards = attempt.skipped_there(attempt.go(files, deselect, seconds))
        with attempt.timing("results"):
            verdict = attempt.finish(shards, args.junit, args.log, args.coverage, started)
        # The figures serve a later forecast; a store that cannot be written is no
        # reason to lose this run's verdict.
        with contextlib.suppress(OSError):
            run_forecast.record(attempt.took, len(files), timings)
        return verdict
    except Unavailable as problem:
        return decline(str(problem))
    finally:
        shutil.rmtree(attempt.work, ignore_errors=True)


def _stopped(_number: int, _frame: Any) -> None:
    raise SystemExit(143)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["run"]:
        # Told to stop (smart-test was, or its terminal went): leave as on any other
        # way out, with the job withdrawn and the scratch commit removed.
        signal.signal(signal.SIGTERM, _stopped)
        return run(argv[1:])
    if argv[:1] == ["compare"] and len(argv) == 3:
        differing = compare(Path(argv[1]), Path(argv[2]))
        for line in differing:
            print(line)
        print(f"{len(differing)} test(s) differ")
        return 1 if differing else 0
    print("usage: smart-test-remote run ... | smart-test-remote compare A.xml B.xml",
          file=sys.stderr)
    return 2
