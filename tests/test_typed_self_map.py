# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for ``scripts/typed-self-map``: its refusals, its verdicts, and its parity with
the scheduled step it is the local twin of.

Each case copies the script into a scratch git repository that holds a stand-in
``hypergumbo_core`` (its ``run`` records its arguments and the environment the script gave
it, and writes a map) and stand-ins for the two gate scripts. So a case reads what was
started, with what, and what the last line (the verdict) and the exit code say. No map of
a real repository is built here.

The parity cases read ``.woodpecker/full-suite.yml`` and the script's text: the local run
is worth its seventeen minutes only while it builds the map the scheduled suite builds and
asks the same two gates.
"""
# covers: scripts/typed-self-map
from __future__ import annotations

import fcntl
import os
import re
import signal
import subprocess
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "typed-self-map"

FAKE_MAIN = r'''
import os, sys
args = sys.argv[1:]
with open(os.environ["CALLS"], "a") as calls:
    calls.write("run " + " ".join(args)
                + "|SCIP=" + os.environ.get("HYPERGUMBO_SCIP_PYTHON", "")
                + "|NODE=" + os.environ.get("NODE_OPTIONS", "")
                + "|TS=" + os.environ.get("HYPERGUMBO_SCIP_TYPESCRIPT", "")
                + "|CACHE=" + os.environ.get("XDG_CACHE_HOME", "")
                + "|HF=" + os.environ.get("HF_HOME", "") + "\n")
os.makedirs(os.environ["XDG_CACHE_HOME"], exist_ok=True)  # an analysis fills its results cache
open(os.path.join(os.environ["XDG_CACHE_HOME"], "results"), "w").write("x")
if os.environ.get("RUN_HANGS"):
    import subprocess, time
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
    open(os.environ["RUN_HANGS"], "w").write(f"{os.getpid()} {child.pid}")
    time.sleep(300)
rc = int(os.environ.get("RUN_RC", "0"))
if rc < 0:
    os.kill(os.getpid(), -rc)
out = args[args.index("--out") + 1]
open(out.replace(".json", ".4k.json"), "w").write("{}")  # `run` writes sketches beside the map
if rc == 0 and os.environ.get("RUN_WRITES", "1") == "1":
    open(out, "w").write("{}")
sys.exit(rc)
'''

GATE = r'''#!/usr/bin/env python3
import os, sys
name = os.path.basename(sys.argv[0])
with open(os.environ["CALLS"], "a") as calls:
    calls.write(name + " " + " ".join(sys.argv[1:]) + "\n")
if name == "check-test-only-reachability":
    print("scip_python: contributed; Python method calls typed: 9 of 10 (90.0%)")
    print(os.environ.get("TOR_SAYS", ""))
print(name + " last line")
sys.exit(int(os.environ.get({"check-self-tree-validation": "STV_RC",
                             "check-test-only-reachability": "TOR_RC"}[name], "0")))
'''

# The third gate is a shell wrapper, started with the build's interpreter in $PYTHON.
CLAIMS_GATE = r'''#!/bin/bash
echo "check-self-claims $* PYTHON=$(basename "$PYTHON")" >> "$CALLS"
echo "check-self-claims-drift: OK - 23 claims unchanged"
exit "${SC_RC:-0}"
'''


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts" / "typed-self-map").write_text(SCRIPT.read_text())
    for name in ("check-self-tree-validation", "check-test-only-reachability"):
        (repo / "scripts" / name).write_text(GATE)
    (repo / "scripts" / "check-self-claims").write_text(CLAIMS_GATE)
    pkg = repo / "packages" / "hypergumbo-core" / "src" / "hypergumbo_core"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "__main__.py").write_text(FAKE_MAIN)
    (repo / ".ci").mkdir()
    (repo / ".ci" / "self-tree-validation-baselines.json").write_text("{}")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return repo


def _env(tmp_path: Path, available_mb: int = 20000, **env: str) -> dict[str, str]:
    calls = tmp_path / "calls.txt"
    calls.write_text("")
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(f"MemTotal: 99 kB\nMemAvailable: {available_mb * 1024} kB\n")
    full_env = {k: v for k, v in os.environ.items()
                if not k.startswith(("HYPERGUMBO_", "TYPED_SELF_MAP_"))
                and k not in ("PYTHONPATH", "HF_HOME", "HG_GRAPH_REBUILD_DIR")}
    full_env.update(CALLS=str(calls), XDG_CACHE_HOME=str(tmp_path / "xdg"), XDG_STATE_HOME=str(tmp_path / "state"),
                    TYPED_SELF_MAP_MEMINFO=str(meminfo), TYPED_SELF_MAP_WAIT="0", **env)
    return full_env


def _run(repo: Path, tmp_path: Path, *args: str, available_mb: int = 20000,
         **env: str) -> tuple[int, str, list[str]]:
    proc = subprocess.run(["bash", str(repo / "scripts" / "typed-self-map"), *args],
                          cwd=tmp_path, env=_env(tmp_path, available_mb, **env),
                          capture_output=True, text=True, timeout=120)
    lines = proc.stdout.strip().splitlines()
    calls = (tmp_path / "calls.txt").read_text().splitlines()
    return proc.returncode, (lines[-1] if lines else ""), calls


def _kept(tmp_path: Path) -> list[Path]:
    """Everything a run left under its cache directory."""
    return sorted(p for p in (tmp_path / "xdg" / "hypergumbo-typed-self-map").rglob("*")
                  if p.is_file() or p.name == "cache")


def _maps(tmp_path: Path) -> list[Path]:
    return [p for p in _kept(tmp_path) if p.name == "self-map.json"]


def test_a_green_run_builds_with_the_scheduled_environment_and_asks_both_gates(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    rc, verdict, calls = _run(repo, tmp_path, "--log-dir", "logs",
                              HYPERGUMBO_SCIP_TYPESCRIPT="1")
    assert calls, "nothing was started"  # reach
    assert rc == 0, verdict
    assert verdict.startswith("typed self-map: PASS"), verdict
    assert "Python method calls typed: 9 of 10 (90.0%)" in verdict, verdict
    run, stv, tor, claims = calls
    args, scip, node, ts, cache, hf = run.split("|")
    assert re.fullmatch(r"run run \. --out \S+/map/self-map\.json", args), args
    assert scip == "SCIP=1" and node == "NODE=--max-old-space-size=11000"
    assert ts == "TS=", "a backend switched on in the calling shell reached the build"
    work = str(tmp_path / "xdg" / "hypergumbo-typed-self-map")
    assert cache.startswith(f"CACHE={work}/") and cache.endswith("/cache"), cache
    assert hf == f"HF={tmp_path / 'xdg' / 'huggingface'}", hf
    assert re.fullmatch(r"check-self-tree-validation \S+/self-map\.json "
                        r"\.ci/self-tree-validation-baselines\.json", stv), stv
    assert re.fullmatch(r"check-test-only-reachability --map \S+/self-map\.json "
                        r"--require-pass scip_python", tor), tor
    assert re.fullmatch(r"check-self-claims --map \S+/self-map\.json PYTHON=python\S*", claims), claims
    assert "self-claims rc=0 (check-self-claims-drift: OK - 23 claims unchanged)" in verdict
    assert not list((tmp_path / "xdg" / "hypergumbo-typed-self-map").iterdir()), \
        "a passing run leaves nothing beside its logs: no map, no sketch, no directory"
    assert (tmp_path / "logs" / "verdict.txt").read_text().strip() == verdict
    assert not (repo / ".ci" / ".smart-test.lock.pid").exists()


def test_the_build_runs_this_checkouts_package_whatever_the_caller_pinned(tmp_path: Path) -> None:
    """The stand-in package exists nowhere but in the scratch repository: a run that
    reaches it imported it from the checkout the script lives in."""
    other = tmp_path / "elsewhere"
    other.mkdir()
    rc, verdict, calls = _run(_repo(tmp_path), tmp_path, PYTHONPATH=str(other))
    assert rc == 0 and calls and calls[0].startswith("run run . --out"), (verdict, calls)
    assert not list((tmp_path / "xdg" / "hypergumbo-typed-self-map").iterdir()), \
        "a passing run given no log directory leaves nothing on disk"


def test_a_package_that_resolves_outside_the_checkout_is_refused(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    outside = tmp_path / "outside" / "hypergumbo_lang_x"
    outside.mkdir(parents=True)
    (outside / "__init__.py").write_text("")
    src = repo / "packages" / "hypergumbo-lang-x" / "src"
    src.mkdir(parents=True)
    (src / "hypergumbo_lang_x").symlink_to(outside, target_is_directory=True)
    rc, verdict, calls = _run(repo, tmp_path)
    assert rc == 2, verdict
    assert verdict.startswith("typed self-map: NOT RUN") and "hypergumbo_lang_x" in verdict
    assert not calls, "the map was built by an analyzer from outside the checkout"


def test_too_little_memory_is_a_refusal_before_anything_starts(tmp_path: Path) -> None:
    rc, verdict, calls = _run(_repo(tmp_path), tmp_path, available_mb=13899)
    assert rc == 2, verdict
    assert "13899 MB" in verdict and "13900 needed" in verdict
    assert not calls
    assert not list((tmp_path / "xdg" / "hypergumbo-typed-self-map").iterdir()), \
        "a refusal leaves nothing on disk"
    rc, verdict, calls = _run(_repo(tmp_path / "b"), tmp_path, available_mb=13900)  # control
    assert rc == 0 and calls, verdict


def test_a_checkout_whose_test_lock_is_held_is_refused(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    with open(repo / ".ci" / ".smart-test.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rc, verdict, calls = _run(repo, tmp_path)
    assert rc == 2, verdict
    assert "a test run holds this checkout" in verdict and str(os.getpid()) in verdict
    assert not calls
    rc, verdict, calls = _run(repo, tmp_path)  # control: released, it runs
    assert rc == 0 and calls, verdict


def test_the_lock_and_pid_file_are_held_while_the_map_is_built(tmp_path: Path) -> None:
    """What makes a graph rebuild and a smart-test of this checkout give way."""
    repo = _repo(tmp_path)
    probe = ("import fcntl, os\n"
             "pid = open('.ci/.smart-test.lock.pid').read().strip()\n"
             "try:\n"
             "    fcntl.flock(open('.ci/.smart-test.lock', 'w'), fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
             "    held = 'free'\n"
             "except OSError:\n"
             "    held = 'held'\n"
             "open(os.environ['CALLS'], 'a').write(f'lock {held} pidfile-alive "
             "{os.path.exists(\"/proc/\" + pid)}\\n')\n")
    main = repo / "packages" / "hypergumbo-core" / "src" / "hypergumbo_core" / "__main__.py"
    main.write_text(probe + FAKE_MAIN)
    rc, verdict, calls = _run(repo, tmp_path)
    assert rc == 0, verdict
    assert calls[0] == "lock held pidfile-alive True", calls


def test_a_red_gate_fails_and_keeps_the_map(tmp_path: Path) -> None:
    rc, verdict, calls = _run(_repo(tmp_path), tmp_path, STV_RC="1")
    assert rc == 1 and verdict.startswith("typed self-map: FAIL"), verdict
    assert "self-tree-validation rc=1" in verdict
    assert len(calls) == 4, "every gate is asked even when the first is red"
    (kept,) = _maps(tmp_path)
    assert str(kept) in verdict
    assert not [p for p in _kept(tmp_path) if p.name == "cache"], "the results cache is kept"


def test_drifted_claims_fail_and_say_how_the_typed_snapshot_is_recorded(tmp_path: Path) -> None:
    rc, verdict, calls = _run(_repo(tmp_path), tmp_path, SC_RC="1")
    assert len(calls) == 4, calls  # reach
    assert rc == 1 and verdict.startswith("typed self-map: FAIL"), verdict
    assert "self-claims rc=1" in verdict
    (kept,) = _maps(tmp_path)
    assert f"scripts/check-self-claims --map {kept} --update" in verdict


def test_a_kept_map_goes_with_the_checkouts_next_run(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    rc, _verdict, _calls = _run(repo, tmp_path, STV_RC="1")
    assert rc == 1 and len(_maps(tmp_path)) == 1  # reach: there is a map to remove
    rc, verdict, _calls = _run(repo, tmp_path)
    assert rc == 0, verdict
    assert not _kept(tmp_path)


def test_a_map_without_the_typed_pass_carries_the_do_not_restart_instruction(
        tmp_path: Path) -> None:
    """The kernel can kill the indexer and leave the build to finish an untyped map."""
    rc, verdict, _calls = _run(_repo(tmp_path), tmp_path, TOR_RC="1",
                               TOR_SAYS="FAIL: the map lacks scip_python: no edge of it")
    assert rc == 1 and "THE MAP HAS NO TYPED PASS" in verdict, verdict
    assert "do NOT start it again unasked" in verdict
    rc, verdict, _calls = _run(_repo(tmp_path / "b"), tmp_path, TOR_RC="1")  # control
    assert rc == 1 and "NO TYPED PASS" not in verdict, verdict


def test_a_log_directory_inside_the_repository_is_refused_unless_git_ignores_it(
        tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    rc, verdict, calls = _run(repo, tmp_path, "--log-dir", str(repo / "logs"))
    assert rc == 2 and "inside the repository" in verdict, verdict
    assert not calls and not (repo / "logs").exists()
    (repo / ".gitignore").write_text("logs/\n")
    rc, verdict, calls = _run(repo, tmp_path, "--log-dir", str(repo / "logs"))
    assert rc == 0 and calls, verdict


def _gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    # A killed child of this test stays as a zombie until it is reaped; one reaped between
    # the signal above and this read is gone, not an error.
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] == "Z"
    except (FileNotFoundError, ProcessLookupError):
        return True


def test_stopping_the_script_ends_the_build_and_what_it_started(tmp_path: Path) -> None:
    """The build is ten gigabytes: left behind by a stopped pre-PR run, it is what the
    next thing on the machine is killed for."""
    repo = _repo(tmp_path)
    pids = tmp_path / "pids"
    proc = subprocess.Popen(["bash", str(repo / "scripts" / "typed-self-map")], cwd=tmp_path,
                            env=_env(tmp_path, RUN_HANGS=str(pids)),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 30
        while not (pids.exists() and len(pids.read_text().split()) == 2):
            assert time.monotonic() < deadline, "the build never started"
            time.sleep(0.05)
        build, started_by_it = (int(p) for p in pids.read_text().split())
        assert not _gone(build) and not _gone(started_by_it)  # reach
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=20) == 143
        deadline = time.monotonic() + 10
        while not (_gone(build) and _gone(started_by_it)):
            assert time.monotonic() < deadline, "the build outlived the script"
            time.sleep(0.05)
        assert not (repo / ".ci" / ".smart-test.lock.pid").exists()
    finally:
        proc.kill()


def test_the_reachability_gates_exit_2_is_a_failure_here(tmp_path: Path) -> None:
    """The scheduled step only warns on it; locally it means nothing was judged."""
    rc, verdict, _calls = _run(_repo(tmp_path), tmp_path, TOR_RC="2")
    assert rc == 1 and verdict.startswith("typed self-map: FAIL"), verdict
    assert "nothing was judged" in verdict


def test_a_build_that_fails_or_writes_no_map_fails_before_the_gates(tmp_path: Path) -> None:
    rc, verdict, calls = _run(_repo(tmp_path), tmp_path, RUN_RC="3")
    assert rc == 1 and "the map build exited 3" in verdict, verdict
    assert len(calls) == 1
    assert {p.name for p in _kept(tmp_path)} == {"run.log", "verdict.txt"}, \
        "a failed build keeps its logs and nothing else: no partial map, no sketch, no cache"
    rc, verdict, calls = _run(_repo(tmp_path / "b"), tmp_path, RUN_WRITES="0")
    assert rc == 1 and "the map build exited 0" in verdict, verdict
    assert len(calls) == 1


def test_a_killed_build_says_not_to_restart_it(tmp_path: Path) -> None:
    rc, verdict, calls = _run(_repo(tmp_path), tmp_path, RUN_RC="-9")
    assert rc == 1, verdict
    assert verdict.startswith("typed self-map: KILLED") and "signal 9" in verdict
    assert "do NOT start it again unasked" in verdict
    assert len(calls) == 1, "no gate is asked of a map that was not finished"


def test_help_and_a_bad_argument_start_nothing(tmp_path: Path) -> None:
    proc = subprocess.run(["bash", str(SCRIPT), "--help"], capture_output=True, text=True)
    assert proc.returncode == 0
    for phrase in ("PASS", "FAIL", "NOT RUN", "PREPR_FINAL=1", "full-suite.yml"):
        assert phrase in proc.stdout, phrase
    assert "set -u" not in proc.stdout
    proc = subprocess.run(["bash", str(SCRIPT), "--nope"], capture_output=True, text=True)
    assert proc.returncode == 2 and "usage: scripts/typed-self-map" in proc.stderr


def _scheduled_step() -> str:
    text = (REPO / ".woodpecker" / "full-suite.yml").read_text()
    start = text.index("  - name: self-tree-validation")
    return text[start:text.index("\n  - name: ", start + 10)]


def test_the_script_builds_the_map_the_scheduled_step_builds() -> None:
    """Held: the step's whole environment block and its build command, to the end of the
    line. Not held, and not knowable from the two files: the step's interpreter, what it
    installs, and what an exit code means there. The scip-python version the step installs
    is held to the product's pin by test_check_test_only_reachability_ci_wiring."""
    step, script = _scheduled_step(), SCRIPT.read_text()
    block = re.search(r"    environment:\n((?:      \S.*\n)+)", step)
    assert block, "the scheduled step no longer has an environment block"
    stated = dict(re.findall(r'      (\w+): "(\S+)"', block.group(1)))
    assert set(stated) == {"HYPERGUMBO_FORCE_HEAVY", "HYPERGUMBO_SCIP_PYTHON", "HYPERGUMBO_SCIP_JAVA",
                           "HYPERGUMBO_RUST_ANALYZER", "NODE_OPTIONS"}, \
        f"the scheduled step's environment changed ({sorted(stated)}): give the script the same"
    for name, value in stated.items():
        assert f"{name}={value} " in script, name
    # One line of a block that keeps the exit code, to record a stop for low
    # memory (exit 75) before the step fails.
    assert re.search(r"^        python -m hypergumbo_core run \. --out /tmp/self-tree\.json \|\| rc=\$\?$",
                     step, re.M), "the scheduled step's build command changed"
    assert re.search(r'"\$PY" -m hypergumbo_core run \. --out "\$MAP" > ', script)


def test_the_script_asks_the_gates_the_scheduled_step_asks() -> None:
    step, script = _scheduled_step(), SCRIPT.read_text()
    gates = re.findall(r"python (scripts/check-\S+) (.*?)(?: \|\| \w+=\$\?)?$", step, re.M)
    assert [g[0] for g in gates] == ["scripts/check-self-tree-validation",
                                     "scripts/check-test-only-reachability",
                                     "scripts/check-self-claims"], gates
    for name, arguments in gates:
        local = arguments.replace("/tmp/self-tree.json", '"$MAP"')
        if name == "scripts/check-self-claims":
            # A shell wrapper: both start it with the build's interpreter in $PYTHON.
            assert f"PYTHON=python {name} {arguments}" in step
            assert f'PYTHON="$PY" bash {name} {local} ' in script, (name, local)
        else:
            assert f'"$PY" {name} {local} ' in script, (name, local)
