# SPDX-License-Identifier: AGPL-3.0-or-later
"""WI-kalub Step 4: `check-package-coverage` must check all six packages.

`scripts/check-package-coverage` runs each package's tests alone against that
package's source and requires 100%. No CI run does (the scheduled suite runs
every package's tests together), so this script is where the bar is held. It declares `rust-analyzer` in its `PACKAGES` map, but the
option-b investigation found the default target list and the arg parser both
omitted it — so the local parity tool silently skipped one of the six
marker-required packages, and a rust-analyzer coverage gap would not surface
locally before pushing. These static guards pin that rust-analyzer is both
runnable by default and selectable by name.

The cases below them run the script in scratch checkouts with a stand-in
``pytest`` on PATH (and a ``python3`` that has no embedding libraries, so the
coverage-config probe is instant). The stand-in leaves a worker data file
beside ``COVERAGE_FILE`` the way pytest-cov's xdist workers do, waits until
every run of the case has left its own, and lists the directory pytest-cov's
master would combine from. Two runs that share that directory combine each
other's data (WI-muman): each run now has a directory of its own.
"""
# covers: scripts/check-package-coverage
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import coverage
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "check-package-coverage"


def _text() -> str:
    return SCRIPT.read_text()


def test_script_present() -> None:
    assert SCRIPT.is_file(), f"check-package-coverage not found at {SCRIPT}"


def test_rust_analyzer_in_packages_map() -> None:
    """Positive lock: the PACKAGES map declares rust-analyzer (its test/src dirs)."""
    assert re.search(r'\["rust-analyzer"\]=', _text()), (
        "the PACKAGES map no longer declares rust-analyzer"
    )


def test_rust_analyzer_in_default_targets() -> None:
    """The default 'all packages' TARGETS list must include rust-analyzer, so a
    bare `check-package-coverage` verifies all six marker-required packages."""
    m = re.search(r'TARGETS=\("core"[^)]*\)', _text())
    assert m, 'could not find the default TARGETS=("core" …) list'
    assert "rust-analyzer" in m.group(0), (
        "check-package-coverage's default TARGETS omits rust-analyzer, so the local "
        "per-package parity check silently skips one of the six packages the "
        "full-suite last-green marker requires. Add it to the default list "
        f"(WI-kalub Step 4). Default list found:\n  {m.group(0)}"
    )


def _extract(name: str) -> str:
    lines = _text().splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith(f"{name}() {{"))
    end = next(i for i in range(start + 1, len(lines)) if lines[i] == "}")
    return "\n".join(lines[start:end + 1])


def test_a_package_run_that_collected_nothing_is_not_called_a_gap(tmp_path: Path) -> None:
    """INV-tazur analogue: exit 5 ("no tests ran") is not a coverage gap.

    The real ``report_failure`` is extracted and driven against a log of the
    shape pytest writes when it collects nothing, in a run directory of its own. It used to print "Coverage
    gaps for <pkg>:" over an empty list, followed by advice to move tests
    between packages.
    """
    pkg = f"inv-tazur-{uuid.uuid4().hex[:8]}"
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    (run_dir / f"{pkg}.log").write_text("\nno tests ran in 0.42s\n")
    script = (
        f"RUN_DIR={run_dir}\n"
        + _extract("collected_nothing") + "\n"
        + _extract("report_failure") + "\n"
        + f"report_failure {pkg}\n"
    )
    out = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=True,
    ).stdout
    assert "collected 0 tests" in out, out
    assert "Coverage gaps" not in out, out


# ---------------------------------------------------------------------------------------
# Running the script: scratch checkouts, a stand-in pytest.

PYTEST_STUB = r"""#!/bin/bash
touch "$COVERAGE_FILE.$$"
echo "$$" > "$BARRIER/$$"
i=0
while [ "$(ls "$BARRIER" | wc -l)" -lt "$RUNS" ] && [ $i -lt 600 ]; do sleep 0.1; i=$((i + 1)); done
echo "mine: $(basename "$COVERAGE_FILE").$$"
ls -A "$(dirname "$COVERAGE_FILE")" | sed 's/^/listed: /'
exit "${STUB_RC:-0}"
"""


def _checkout(where: Path) -> Path:
    """A scratch checkout holding only the script: no test gate, so nothing waits."""
    (where / "scripts").mkdir(parents=True)
    shutil.copy2(SCRIPT, where / "scripts" / "check-package-coverage")
    return where


def _env(tmp_path: Path, runs: int, **extra: str) -> dict[str, str]:
    """``runs``: how many runs of the case the stand-in waits for before it lists."""
    stubs = tmp_path / "stub-bin"
    if not stubs.exists():
        stubs.mkdir()
        (stubs / "pytest").write_text(PYTEST_STUB)
        (stubs / "python3").write_text("#!/bin/bash\nexit 1\n")
        for name in ("pytest", "python3"):
            (stubs / name).chmod(0o755)
    barrier = tmp_path / f"barrier-{uuid.uuid4().hex[:8]}"
    barrier.mkdir()
    env = {k: v for k, v in os.environ.items()
           if k not in ("PKGCOV_DIR", "COVERAGE_FILE", "STUB_RC")}
    env.update(PATH=f"{stubs}{os.pathsep}{env.get('PATH', '')}", BARRIER=str(barrier),
               RUNS=str(runs), PKGCOV_DIR=str(tmp_path / "pkgcov"))
    env.update(extra)
    return env


def _start(checkout: Path, env: dict[str, str], *args: str) -> subprocess.Popen[str]:
    return subprocess.Popen(["bash", str(checkout / "scripts" / "check-package-coverage"), *args],
                            cwd=checkout, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)


def _run_dir(out: str) -> Path:
    found = re.findall(r"^Run directory: (.+)$", out, re.MULTILINE)
    assert len(found) == 1, out  # printed once
    return Path(found[0])


def _worker_files(log: str) -> tuple[str, set[str]]:
    mine = re.findall(r"^mine: (.+)$", log, re.MULTILINE)
    assert len(mine) == 1, log  # reach: the stand-in ran
    listed = set(re.findall(r"^listed: (.*\.coverage\..+)$", log, re.MULTILINE))
    return mine[0], listed


@pytest.mark.parametrize("checkouts", [2, 1], ids=["two checkouts", "one checkout"])
def test_two_runs_at_once_never_see_each_others_coverage_data(
        tmp_path: Path, checkouts: int) -> None:
    """WI-muman: with one fixed data file under /tmp, pytest-cov's master combined every
    worker file of that name in /tmp, the other run's included (a log listed another
    checkout's paths at 98.90%). Each run has its own directory now."""
    places = [_checkout(tmp_path / f"checkout{n}") for n in range(checkouts)]
    env = _env(tmp_path, runs=2, STUB_RC="1")  # a failed run keeps its directory
    runs = [_start(places[n % checkouts], env, "core") for n in range(2)]
    outs = [run.communicate(timeout=120)[0] for run in runs]
    dirs = [_run_dir(out) for out in outs]
    assert dirs[0] != dirs[1], outs
    for out, run_dir in zip(outs, dirs, strict=True):
        assert run_dir.parent == tmp_path / "pkgcov", out
        mine, listed = _worker_files((run_dir / "core.log").read_text())
        assert listed == {mine}, (out, listed)


def test_the_script_names_no_path_under_tmp() -> None:
    """/tmp can be held in memory, and a fixed file there is shared by every run on the
    machine (WI-muman). Only the header's history names the old fixed file."""
    code = [line for line in _text().splitlines() if not line.lstrip().startswith("#")]
    assert not [line for line in code if "/tmp" in line], code


def test_a_worker_file_left_beside_the_run_directories_is_not_combined(tmp_path: Path) -> None:
    """A worker file left where a data file of the same name could sit, here in the parent of
    the run directories, as an old run's in /tmp was: never combined (no test writes under the
    real /tmp, where an old script's run elsewhere would combine it)."""
    (tmp_path / "pkgcov").mkdir()
    (tmp_path / "pkgcov" / f"core.coverage.{uuid.uuid4().hex[:8]}").write_text("")
    place = _checkout(tmp_path / "checkout")
    out = _start(place, _env(tmp_path, runs=1, STUB_RC="1"), "core").communicate(timeout=120)[0]
    mine, listed = _worker_files((_run_dir(out) / "core.log").read_text())
    assert listed == {mine}, listed


def _key(checkout: Path) -> str:
    return hashlib.sha256(str(checkout.resolve()).encode()).hexdigest()[:12]


def _dead_pid() -> int:
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


def test_a_run_removes_only_this_checkouts_directories_whose_run_is_gone(
        tmp_path: Path) -> None:
    place = _checkout(tmp_path / "checkout")
    parent = tmp_path / "pkgcov"
    stale, live, other = (parent / f"{_key(place)}.stale1", parent / f"{_key(place)}.live01",
                          parent / f"{'0' * 12}.stale2")
    for where, pid in ((stale, _dead_pid()), (live, os.getpid()), (other, _dead_pid())):
        where.mkdir(parents=True)
        (where / "pid").write_text(f"{pid}\n")
        (where / "core.coverage.1").write_text("")
    run = _start(place, _env(tmp_path, runs=1), "core")
    out = run.communicate(timeout=120)[0]
    assert run.returncode == 0, out  # reach
    assert not stale.exists(), "a dead run's directory of this checkout was kept"
    assert live.exists(), "a live run's directory was removed"
    assert other.exists(), "another checkout's directory was removed"


def test_a_directory_without_a_readable_pid_file_is_kept_and_does_not_end_the_run(
        tmp_path: Path) -> None:
    """A directory with no pid file (a run killed between mktemp and the pid's write) is never
    removed: nothing says its run is gone. One whose pid file cannot be read when the loop gets
    to it (another start of this checkout removed the directory first; an unreadable file
    stands in for that here) is passed over: under `set -e` a failed read ended the run."""
    place = _checkout(tmp_path / "checkout")
    parent = tmp_path / "pkgcov"
    no_pid, unreadable = parent / f"{_key(place)}.nopid1", parent / f"{_key(place)}.noread"
    no_pid.mkdir(parents=True)
    (no_pid / "core.coverage.1").write_text("")
    unreadable.mkdir()
    (unreadable / "pid").write_text(f"{_dead_pid()}\n")
    (unreadable / "pid").chmod(0)
    try:
        run = _start(place, _env(tmp_path, runs=1), "core")
        out = run.communicate(timeout=120)[0]
    finally:
        if (unreadable / "pid").exists():
            (unreadable / "pid").chmod(0o644)
    assert run.returncode == 0, out
    assert no_pid.exists(), "a directory without a pid file was removed"
    if os.geteuid() != 0:  # root reads it anyway: its run is gone, and it goes
        assert unreadable.exists(), out


def test_a_passed_run_removes_its_directory_and_a_failed_one_keeps_it(tmp_path: Path) -> None:
    place = _checkout(tmp_path / "checkout")
    passed = _start(place, _env(tmp_path, runs=1), "core")
    out = passed.communicate(timeout=120)[0]
    assert passed.returncode == 0, out
    assert not _run_dir(out).exists(), out
    failed = _start(place, _env(tmp_path, runs=1, STUB_RC="1"), "core")
    out = failed.communicate(timeout=120)[0]
    assert failed.returncode == 1, out
    assert (_run_dir(out) / "core.log").is_file(), out
    assert f"log: {_run_dir(out) / 'core.log'}" in out, out


def test_without_pkgcov_dir_the_runs_go_under_the_cache_directory(tmp_path: Path) -> None:
    """Real disk, never /tmp, which can be held in memory."""
    place = _checkout(tmp_path / "checkout")
    env = _env(tmp_path, runs=1, STUB_RC="1", XDG_CACHE_HOME=str(tmp_path / "cache"))
    del env["PKGCOV_DIR"]
    out = _start(place, env, "core").communicate(timeout=120)[0]
    run_dir = _run_dir(out)
    assert run_dir.parent == tmp_path / "cache" / "hypergumbo-pkgcov", out
    assert run_dir.name.startswith(f"{_key(place)}."), run_dir


# ---------------------------------------------------------------------------------------
# Package arguments: the short names and the full ones.

def _packages_alone() -> dict[str, str]:
    """Each package directory whose tests run alone: every one under packages/ but the
    distribution package's, whose tests no package owns (prepr's final checks run them)."""
    return {d.name: f"packages/{d.name}/tests" for d in sorted((REPO_ROOT / "packages").iterdir())
            if (d / "tests").is_dir() and d.name != "hypergumbo"}


def _short_names() -> dict[str, str]:
    """The script's PACKAGES map: short name -> test directory."""
    return dict(re.findall(r'^\s*\["([^"]+)"\]="(\S+) \S+"$', _text(), re.MULTILINE))


def test_the_map_names_every_package_directory_once() -> None:
    assert sorted(_short_names().values()) == sorted(_packages_alone().values())


@pytest.mark.parametrize("full", sorted(_packages_alone()))
def test_a_package_is_accepted_by_its_full_name_and_its_short_one(
        tmp_path: Path, full: str) -> None:
    """A worker brief told workers to pass the full name, and the script exited 1 with
    "Unknown argument" (WI-muman)."""
    (short,) = [s for s, tests in _short_names().items() if tests == f"packages/{full}/tests"]
    place = _checkout(tmp_path / "checkout")
    for spelling in (full, short):
        run = _start(place, _env(tmp_path, runs=1), "--serial", spelling)
        out = run.communicate(timeout=120)[0]
        assert run.returncode == 0, (spelling, out)
        assert f"Mode: serial (1 packages: {short})" in out, (spelling, out)


@pytest.mark.parametrize("mode", ["--serial", "--parallel"])
@pytest.mark.parametrize("rc", ["0", "1"], ids=["passed", "failed"])
def test_each_package_s_line_names_its_tests_directory(tmp_path: Path, mode: str, rc: str) -> None:
    """prepr's final checks run every package in one call and read each package's pass from
    its line (one call pays the embedding-library probe once, not once per package)."""
    place = _checkout(tmp_path / "checkout")
    args = ["core", "mainstream"] if mode == "--parallel" else ["--serial", "core", "mainstream"]
    run = _start(place, _env(tmp_path, runs=1, STUB_RC=rc), *args)
    out = run.communicate(timeout=120)[0]
    assert run.returncode == int(rc), out
    word = "✅ PASSED" if rc == "0" else "❌ FAILED"
    for short, full in (("core", "hypergumbo-core"), ("mainstream", "hypergumbo-lang-mainstream")):
        assert f"[{short}] {word} (packages/{full}/tests)" in out.splitlines(), out


@pytest.mark.parametrize("argument", ["hypergumbo", "nonsense", "--fast"])
def test_an_unknown_argument_exits_2_and_names_the_accepted_ones(
        tmp_path: Path, argument: str) -> None:
    place = _checkout(tmp_path / "checkout")
    run = _start(place, _env(tmp_path, runs=1), "core", argument)
    out = run.communicate(timeout=120)[0]
    assert run.returncode == 2, out
    assert f"Unknown argument: {argument}" in out, out
    for name in (*_short_names(), *_packages_alone(), "--quick", "--serial", "--local"):
        assert re.search(rf"(^|[\s(]){re.escape(name)}([,\s)]|$)", out), (name, out)
    assert "Run directory" not in out, "it ran before refusing"


# ---------------------------------------------------------------------------------------
# On the runners: a stand-in helper leaves REAL coverage data, and the real coverage judges.

#: Stands in for scripts/smart-test-remote: says it was asked, leaves the data file the case
#: made where a run leaves it, and answers what the case says.
REMOTE_STUB = r"""#!/bin/bash
echo "$*" >> "$BARRIER/../asked"
while [ $# -gt 0 ]; do case "$1" in
  --log) log=$2 ;; --coverage) data=$2 ;; --targets-file) cp "$2" "$BARRIER/../targets" ;; esac; shift; done
echo "${REMOTE_LOG:-===== 2 passed in 1.00s =====}" > "$log"
[ -z "${REMOTE_DATA:-}" ] || cp "$REMOTE_DATA" "$data"
exit "${REMOTE_RC:-0}"
"""
#: As pytest run here: says with what.
LOCAL_STUB = r"""#!/bin/bash
echo "$*" >> "$BARRIER/../ran-here"
[ -z "${HERE_DATA:-}" ] || cp "$HERE_DATA" "$COVERAGE_FILE"
exit "${STUB_RC:-0}"
"""
SOURCE = """def plain():
    return 1


_has_sentence_transformers = plain
if _has_sentence_transformers():
    EMBEDDED = 2
"""


class Remote:
    """A checkout with one source file and two test files, whose git names runners."""

    def __init__(self, tmp_path: Path, *, libraries: bool = False) -> None:
        self.tmp, self.place = tmp_path, _checkout(tmp_path / "checkout")
        self.src = self.place / "packages/hypergumbo-core/src/mod.py"
        tests = self.place / "packages/hypergumbo-core/tests"
        for path, text in ((self.src, SOURCE), (tests / "test_a.py", ""), (tests / "_help.py", ""),
                           (tests / "test_e.py", "import sentence_transformers\n"),
                           (self.place / ".gitignore", "test_ignored.py\n"),
                           (tests / "test_ignored.py", "")):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        shutil.copy2(REPO_ROOT / ".coveragerc.no-embeddings", self.place)
        helper = self.place / "scripts" / "smart-test-remote"
        helper.write_text(REMOTE_STUB)
        helper.chmod(0o755)
        for command in (["init", "-q"], ["config", "smart-test.remote", "runners"]):
            subprocess.run(["git", "-C", str(self.place), *command], check=True)
        self.env = _env(tmp_path, runs=1)
        self.env.pop("CI", None)
        (tmp_path / "stub-bin" / "pytest").write_text(LOCAL_STUB)
        (tmp_path / "stub-bin" / "python3").write_text(f"#!/bin/bash\nexit {0 if libraries else 1}\n")
        (tmp_path / "stub-bin" / "coverage").write_text(
            f'#!/bin/bash\nexec "{sys.executable}" -m coverage "$@"\n')
        (tmp_path / "stub-bin" / "coverage").chmod(0o755)

    def data(self, name: str, *lines: int) -> str:
        path = self.tmp / name
        made = coverage.CoverageData(basename=str(path))
        made.add_lines({str(self.src): lines})
        made.write()
        return str(path)

    def run(self, *args: str, **env: str) -> tuple[int, str]:
        run = _start(self.place, {**self.env, **env}, *(args or ("core",)))
        out = run.communicate(timeout=120)[0]
        return run.returncode, out

    def said(self, name: str) -> list[str]:
        path = self.tmp / name
        return path.read_text().splitlines() if path.exists() else []


PLAIN, EMBEDDED = (1, 2, 5, 6), (7,)


def test_a_package_the_runners_passed_at_100_is_not_run_here(tmp_path: Path) -> None:
    case = Remote(tmp_path)
    rc, out = case.run(REMOTE_DATA=case.data("all", *PLAIN))
    assert rc == 0, out
    assert "[core] ✅ PASSED (packages/hypergumbo-core/tests)" in out.splitlines()
    assert len(case.said("asked")) == 1 and case.said("ran-here") == []
    assert case.said("targets") == ["packages/hypergumbo-core/tests/test_a.py",
                                    "packages/hypergumbo-core/tests/test_e.py"]


@pytest.mark.parametrize("libraries", [False, True], ids=["without the libraries", "with them"])
def test_a_line_no_test_of_the_package_ran_on_the_runners_is_a_gap(
        tmp_path: Path, libraries: bool) -> None:
    case = Remote(tmp_path, libraries=libraries)
    rc, out = case.run(REMOTE_DATA=case.data("short", 1, 5, 6))
    assert rc == 1, out
    gaps = [line for line in out.splitlines() if line.strip().startswith("packages/")]
    assert gaps and all(line.split()[-1] == "2" for line in gaps), out
    assert case.said("ran-here") == [], "a gap the runners showed was run again here"


def test_a_failure_on_the_runners_is_the_packages_and_is_not_rerun(tmp_path: Path) -> None:
    case = Remote(tmp_path)
    rc, out = case.run(REMOTE_RC="1", REMOTE_LOG="FAILED packages/hypergumbo-core/tests/test_a.py::t")
    assert rc == 1, out
    assert "Test failures in core (NOT a coverage gap)" in out, out
    assert case.said("ran-here") == []


def test_embedding_code_covered_by_what_was_run_here_is_full_coverage(tmp_path: Path) -> None:
    """The helper runs here what a runner skipped: its lines are in the data it leaves."""
    case = Remote(tmp_path, libraries=True)
    rc, out = case.run(REMOTE_DATA=case.data("all", *PLAIN, *EMBEDDED))
    assert rc == 0, out
    assert case.said("ran-here") == []


@pytest.mark.parametrize("answer", [0, 1])
def test_embedding_code_still_uncovered_has_the_whole_package_run_here(
        tmp_path: Path, answer: int) -> None:
    """Its own pytest judges it (--cov-fail-under): that answer stands."""
    case = Remote(tmp_path, libraries=True)
    rc, out = case.run(REMOTE_DATA=case.data("plain", *PLAIN), STUB_RC=str(answer))
    assert rc == answer, out
    (here,) = case.said("ran-here")
    assert here.startswith("packages/hypergumbo-core/tests -n auto"), here


def _with_an_omitted_file(case: Remote) -> Path:
    """``embeddings.py``, which the configuration without embeddings omits, and its test."""
    source = case.src.with_name("embeddings.py")
    source.write_text("ONE = 1\nTWO = 2\n")
    (case.place / "packages/hypergumbo-core/tests/test_o.py").write_text("from x import embeddings\n")
    return source


def _two_files(case: Remote, name: str, other: Path, mine: tuple[int, ...],
               others: tuple[int, ...]) -> str:
    made = coverage.CoverageData(basename=str(case.tmp / name))
    made.add_lines({str(case.src): mine, str(other): others})
    made.write()
    return str(case.tmp / name)


@pytest.mark.parametrize("there", [(), (1,)], ids=["no data of it", "a part of it"])
def test_a_file_the_runners_do_not_measure_is_covered_by_its_tests_run_here(
        tmp_path: Path, there: tuple[int, ...]) -> None:
    case = Remote(tmp_path, libraries=True)
    omitted = _with_an_omitted_file(case)
    rc, out = case.run(
        REMOTE_DATA=_two_files(case, "there", omitted, (*PLAIN, *EMBEDDED), there),
        HERE_DATA=_two_files(case, "here", omitted, (), (1, 2)))
    assert rc == 0, out
    (here,) = case.said("ran-here")
    assert here.startswith("packages/hypergumbo-core/tests/test_o.py -n auto"), here


def test_a_gap_left_in_such_a_file_is_judged_by_the_whole_package_run_here(tmp_path: Path) -> None:
    case = Remote(tmp_path, libraries=True)
    omitted = _with_an_omitted_file(case)
    part = _two_files(case, "there", omitted, (*PLAIN, *EMBEDDED), (1,))
    rc, out = case.run(REMOTE_DATA=part, HERE_DATA=part)
    assert rc == 0, out
    some, whole = case.said("ran-here")
    assert "test_o.py" in some and "--cov-fail-under=100" in whole, (some, whole)


def test_a_failure_of_those_tests_here_is_the_packages(tmp_path: Path) -> None:
    case = Remote(tmp_path, libraries=True)
    omitted = _with_an_omitted_file(case)
    part = _two_files(case, "there", omitted, (*PLAIN, *EMBEDDED), (1,))
    rc, out = case.run(REMOTE_DATA=part, HERE_DATA=part, STUB_RC="1")
    assert rc == 1, out
    assert len(case.said("ran-here")) == 1


@pytest.mark.parametrize("why", ["declined", "--local", "CI", "parallel", "no remote"])
def test_what_is_not_for_the_runners_is_run_here_as_ever(tmp_path: Path, why: str) -> None:
    case = Remote(tmp_path)
    (case.place / "packages/hypergumbo-lang-mainstream/tests").mkdir(parents=True)
    args = {"--local": ("core", "--local"), "parallel": ("core", "mainstream")}.get(why, ("core",))
    if why == "no remote":
        subprocess.run(["git", "-C", str(case.place), "config", "--unset", "smart-test.remote"],
                       check=True)
    rc, out = case.run(*args, **{"declined": {"REMOTE_RC": "90"}, "CI": {"CI": "1"}}.get(why, {}))
    assert rc == 0, out
    assert len(case.said("asked")) == (1 if why == "declined" else 0)
    whole = [line for line in case.said("ran-here") if "--cov-fail-under=100" in line]
    assert len(whole) == (2 if why == "parallel" else 1), case.said("ran-here")
