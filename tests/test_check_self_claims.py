# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/check-self-claims``: which map is judged against which snapshot.

The wrapper is run for real with a stand-in interpreter and a stand-in drift
script, so what is asserted is what it starts: ``verify-claims`` with or
without ``--input``, the snapshot it hands the comparison, and that a map the
typed pass did not contribute to is refused before anything is judged.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check-self-claims"

# The interpreter the wrapper is given as $PYTHON. ``-c <code>`` with two more
# arguments is the typed-pass question (answered from PASS_PROBLEM); any other
# ``-c`` is the import probe; ``-m hypergumbo_core verify-claims`` is logged
# and prints the JSON the wrapper expects.
FAKE_PYTHON = r'''#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
with open(os.environ["CALLS"], "a") as calls:
    if args[:1] == ["-c"] and len(args) == 4:
        calls.write("pass-check " + " ".join(args[2:]) + "\n")
        print(os.environ.get("PASS_PROBLEM", ""))
    elif args[:1] == ["-c"]:
        sys.exit(int(os.environ.get("IMPORT_RC", "0")))
    else:
        calls.write("python " + " ".join(args) + "\n")
        print("{}")
'''

FAKE_DRIFT = r'''import os, sys
with open(os.environ["CALLS"], "a") as calls:
    calls.write("drift " + " ".join(sys.argv[2:]) + " MAP=" + os.environ.get("CHECK_SELF_CLAIMS_MAP", "") + "\n")
'''


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts" / "check-self-claims").write_text(SCRIPT.read_text())
    (repo / "scripts" / "check-self-claims-drift").write_text(FAKE_DRIFT)
    fake = tmp_path / "fakepython"
    fake.write_text(FAKE_PYTHON.replace("/usr/bin/env python3", sys.executable))
    fake.chmod(0o755)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return repo


def _run(repo: Path, tmp_path: Path, *args: str, **env: str) -> tuple[int, str, list[str]]:
    calls = tmp_path / "calls.txt"
    calls.write_text("")
    proc = subprocess.run(
        ["bash", str(repo / "scripts" / "check-self-claims"), *args], cwd=repo,
        env={**os.environ, "PYTHON": str(tmp_path / "fakepython"), "CALLS": str(calls), **env},
        capture_output=True, text=True, timeout=60)
    return proc.returncode, proc.stderr, calls.read_text().splitlines()


def test_with_no_map_it_builds_its_own_and_reads_the_plain_snapshot(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    rc, err, calls = _run(repo, tmp_path)
    assert rc == 0, err
    verify, drift = calls
    assert verify == ("python -m hypergumbo_core verify-claims . --claims "
                      "docs/hypergumbo.claims.yaml --json --minimal")
    assert drift.endswith(" docs/hypergumbo.claims.expected.json  MAP="), drift


def test_a_typed_map_is_the_input_and_has_its_own_snapshot(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    typed = tmp_path / "self-map.json"
    typed.write_text("{}")
    rc, err, calls = _run(repo, tmp_path, "--map", str(typed), "--update")
    assert rc == 0, err
    check, verify, drift = calls
    assert check == f"pass-check {typed} scip_python"
    assert verify.endswith(f"--json --minimal --input {typed}"), verify
    assert drift == f"drift docs/hypergumbo.claims.expected.scip.json --update MAP={typed}"


def test_a_map_the_typed_pass_did_not_contribute_to_is_refused(tmp_path: Path) -> None:
    """Judged against the typed snapshot, the plain map would read as drift
    everywhere, or as none: it is refused before anything is judged."""
    repo = _repo(tmp_path)
    typed = tmp_path / "self-map.json"
    typed.write_text("{}")
    rc, err, calls = _run(repo, tmp_path, "--map", str(typed),
                          PASS_PROBLEM="scip_python has no analysis_runs record: it did not run")
    assert calls == [f"pass-check {typed} scip_python"], "nothing may be judged"
    assert rc == 1
    assert "the map lacks scip_python: scip_python has no analysis_runs record" in err


def test_a_missing_map_or_interpreter_is_infrastructure_not_a_verdict(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    rc, err, calls = _run(repo, tmp_path, "--map", str(tmp_path / "absent.json"))
    assert (rc, calls) == (2, []) and "no map at" in err
    rc, err, calls = _run(repo, tmp_path, IMPORT_RC="1")
    assert (rc, calls) == (2, []) and "not importable" in err


def test_an_argument_it_does_not_know_is_refused(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    for args in (["--mpa", "x"], ["--map"]):
        rc, err, calls = _run(repo, tmp_path, *args)
        assert (rc, calls) == (2, []), err
