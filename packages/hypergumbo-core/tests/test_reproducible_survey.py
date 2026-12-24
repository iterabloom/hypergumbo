# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/reproducible.py
"""``survey --reproducible``: two runs on one unchanged tree write the same bytes.

A default survey stamps a fresh ``uuid:`` execution id on every analysis run,
copies it into every node's and edge's ``origin_run_id``, and records wall-clock
``generated_at`` / ``started_at`` / ``duration_ms`` / ``cpu_ms``; two runs of an
unchanged tree differ on every node and edge. Under ``--reproducible`` each run
id is a ``sha256:`` digest of what the run is (pass, run_signature,
repo_fingerprint), the wall-clock fields are fixed, and the map says so in
``reproducibility_context.byte_reproducible``. The default output keeps its
shape: uuid ids, real timestamps, no ``byte_reproducible`` key.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from hypergumbo_core.cli import build_parser, cmd_run, run_survey
from hypergumbo_core.finalize import _finalize_reproducible_runs
from hypergumbo_core.identity_schemes import REPO_FINGERPRINT_PREFIX
from hypergumbo_core.ir import (
    Edge,
    Span,
    Symbol,
    deterministic_execution_id,
)
from hypergumbo_core.limits import Limits
from hypergumbo_core.pass_metadata import PassMetadataLookup
from hypergumbo_core.finalize import FinalizeContext
from hypergumbo_core.reproducible import (
    EPOCH_ZERO,
    REPRODUCIBLE_DURATION_MS,
    reproducible_timestamp,
)
from hypergumbo_core.schema import build_reproducibility_context, new_behavior_map

_UUID_ID = re.compile(r"uuid:[0-9a-f-]{36}")
_SHA_ID = re.compile(r"sha256:[0-9a-f]{16}(-\d+)?")


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A small two-language tree with calls in each language."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    root = tmp_path / "reprofx"
    (root / "py").mkdir(parents=True)
    (root / "js").mkdir()
    (root / "py" / "app.py").write_text(
        "def helper(x):\n    return x + 1\n\n\n"
        "def main():\n    return helper(2)\n"
    )
    (root / "js" / "index.js").write_text(
        "function greet(n) { return 'hi ' + n; }\n"
        "function run() { return greet('x'); }\n"
        "module.exports = { run };\n"
    )
    return root


def _survey(root: Path, out: Path, reproducible: bool) -> bytes:
    run_survey(
        root, out_path=out, progress=False, budgets="none",
        enable_handler_slices=False, reproducible=reproducible,
    )
    return out.read_bytes()


class TestTwoRunsAreByteIdentical:
    def test_reproducible_runs_write_identical_bytes(self, tree: Path, tmp_path: Path) -> None:
        first = _survey(tree, tmp_path / "a.json", reproducible=True)
        second = _survey(tree, tmp_path / "b.json", reproducible=True)
        doc = json.loads(first)
        # Reach: the map has runs, nodes and edges, every one carrying a run id.
        assert doc["analysis_runs"] and doc["nodes"] and doc["edges"]
        assert first == second
        assert doc["reproducibility_context"]["byte_reproducible"] is True
        assert doc["generated_at"] == EPOCH_ZERO
        run_ids = {r["execution_id"] for r in doc["analysis_runs"]}
        assert len(run_ids) == len(doc["analysis_runs"])  # unique per run
        assert all(_SHA_ID.fullmatch(i) for i in run_ids)
        for run in doc["analysis_runs"]:
            assert run["started_at"] == EPOCH_ZERO
            assert run["duration_ms"] == REPRODUCIBLE_DURATION_MS
            assert run["cpu_ms"] is None
        # The origin_run_id FK still resolves: every node and edge names a run.
        for rec in doc["nodes"] + doc["edges"]:
            assert rec["origin_run_id"] in run_ids
        fk = [v for v in doc["validation_report"].get("violations", [])
              if "origin_run_id" in (v.get("field") or v.get("field_name") or "")]
        assert fk == []

    def test_control_default_runs_differ_and_keep_their_shape(
        self, tree: Path, tmp_path: Path,
    ) -> None:
        first = _survey(tree, tmp_path / "a.json", reproducible=False)
        second = _survey(tree, tmp_path / "b.json", reproducible=False)
        assert first != second
        doc = json.loads(first)
        assert "byte_reproducible" not in doc["reproducibility_context"]
        assert doc["generated_at"] != EPOCH_ZERO
        assert all(_UUID_ID.fullmatch(r["execution_id"]) for r in doc["analysis_runs"])
        assert all(r["started_at"] != EPOCH_ZERO for r in doc["analysis_runs"])
        assert all(_UUID_ID.fullmatch(n["origin_run_id"]) for n in doc["nodes"])

    def test_source_date_epoch_sets_the_fixed_timestamps(
        self, tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")
        doc = json.loads(_survey(tree, tmp_path / "a.json", reproducible=True))
        assert doc["generated_at"] == "2023-11-14T22:13:20Z"
        assert {r["started_at"] for r in doc["analysis_runs"]} == {"2023-11-14T22:13:20Z"}


class TestReproducibleTimestamp:
    def test_unset_is_the_epoch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
        assert reproducible_timestamp() == EPOCH_ZERO == "1970-01-01T00:00:00Z"

    def test_empty_is_the_epoch(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("SOURCE_DATE_EPOCH", "")
        assert reproducible_timestamp() == EPOCH_ZERO

    @pytest.mark.parametrize("bad", ["yesterday", "-5", "1.5"])
    def test_a_malformed_value_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, bad: str,
    ) -> None:
        monkeypatch.setenv("SOURCE_DATE_EPOCH", bad)
        with pytest.raises(ValueError, match="SOURCE_DATE_EPOCH"):
            reproducible_timestamp()


class TestDeterministicExecutionId:
    def test_same_inputs_same_id_and_each_input_moves_it(self) -> None:
        base = deterministic_execution_id("python", "sha256:aa", f"{REPO_FINGERPRINT_PREFIX}00")
        assert _SHA_ID.fullmatch(base)
        assert base == deterministic_execution_id("python", "sha256:aa", f"{REPO_FINGERPRINT_PREFIX}00")
        assert base != deterministic_execution_id("go", "sha256:aa", f"{REPO_FINGERPRINT_PREFIX}00")
        assert base != deterministic_execution_id("python", "sha256:bb", f"{REPO_FINGERPRINT_PREFIX}00")
        assert base != deterministic_execution_id("python", "sha256:aa", f"{REPO_FINGERPRINT_PREFIX}11")
        assert base != deterministic_execution_id("python", "sha256:aa", None)


def _sym(name: str, run_id: str) -> Symbol:
    return Symbol(
        id=f"python:a.py:1-2:{name}:function", name=name, kind="function",
        language="python", path="a.py", span=Span(1, 0, 2, 0),
        origin="python", origin_run_id=run_id,
    )


def _run(pass_id: str, run_id: str, started: str) -> dict:
    return {
        "execution_id": run_id, "pass": pass_id, "version": "1",
        "run_signature": f"sha256:{pass_id}", "repo_fingerprint": f"{REPO_FINGERPRINT_PREFIX}ab",
        "started_at": started, "duration_ms": 12, "cpu_ms": 7,
        "toolchain": {}, "config_fingerprint": "sha256:cfg",
    }


class TestFinalizeSubstep:
    def _ctx(self, tmp_path: Path, reproducible: bool) -> FinalizeContext:
        a, b = _sym("a", "uuid:run-b"), _sym("b", "uuid:run-a")
        edge = Edge.create(
            src=a.id, dst=b.id, edge_type="calls", line=1,
            origin="python", origin_run_id="uuid:run-b",
        )
        return FinalizeContext(
            symbols=[a, b], edges=[edge], usage_contexts=[],
            analysis_runs=[
                _run("zeta", "uuid:run-b", "2026-01-01T00:00:01Z"),
                _run("alpha", "uuid:run-a", "2026-01-01T00:00:02Z"),
            ],
            behavior_map={}, limits=Limits(), repo_root=tmp_path,
            pass_metadata=PassMetadataLookup({}), reproducible=reproducible,
        )

    def test_rewrites_ids_timing_and_order(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
        ctx = self._ctx(tmp_path, reproducible=True)
        _finalize_reproducible_runs(ctx)
        runs = ctx.analysis_runs
        assert [r["pass"] for r in runs] == ["alpha", "zeta"]
        want = {
            r["pass"]: deterministic_execution_id(r["pass"], r["run_signature"], r["repo_fingerprint"])
            for r in runs
        }
        assert [r["execution_id"] for r in runs] == [want["alpha"], want["zeta"]]
        assert ctx.symbols[0].origin_run_id == want["zeta"]
        assert ctx.symbols[1].origin_run_id == want["alpha"]
        assert ctx.edges[0].origin_run_id == want["zeta"]
        for r in runs:
            assert (r["started_at"], r["duration_ms"], r["cpu_ms"]) == (
                EPOCH_ZERO, REPRODUCIBLE_DURATION_MS, None,
            )

    def test_control_off_leaves_the_runs_alone(self, tmp_path: Path) -> None:
        ctx = self._ctx(tmp_path, reproducible=False)
        before = [dict(r) for r in ctx.analysis_runs]
        _finalize_reproducible_runs(ctx)
        assert ctx.analysis_runs == before
        assert ctx.symbols[0].origin_run_id == "uuid:run-b"

    def test_colliding_runs_get_distinct_ids(self, tmp_path: Path) -> None:
        """Two runs of one pass with one signature cannot share an id: the FK
        would no longer say which of them made a node."""
        ctx = self._ctx(tmp_path, reproducible=True)
        twin = _run("zeta", "uuid:run-c", "2026-01-01T00:00:03Z")
        twin["files_analyzed"] = 3
        ctx.analysis_runs.append(twin)
        ctx.symbols[1].origin_run_id = "uuid:run-c"
        _finalize_reproducible_runs(ctx)
        ids = [r["execution_id"] for r in ctx.analysis_runs]
        assert len(set(ids)) == 3
        assert all(_SHA_ID.fullmatch(i) for i in ids)
        assert ctx.symbols[1].origin_run_id in ids
        assert ctx.symbols[1].origin_run_id != ctx.symbols[0].origin_run_id


class TestSchemaBuilders:
    def test_marker_only_under_the_flag(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
        assert "byte_reproducible" not in build_reproducibility_context()
        assert build_reproducibility_context(byte_reproducible=True)["byte_reproducible"] is True
        assert new_behavior_map(reproducible=True)["generated_at"] == EPOCH_ZERO
        assert new_behavior_map()["generated_at"] != EPOCH_ZERO


class TestCli:
    def test_flag_parses_and_defaults_off(self) -> None:
        parser = build_parser()
        assert parser.parse_args(["survey", "."]).reproducible is False
        assert parser.parse_args(["survey", ".", "--reproducible"]).reproducible is True

    def test_cmd_run_threads_the_flag(
        self, tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("hypergumbo_core.cli._housekeep_cache", lambda base, **keep: None)
        out = tmp_path / "cli.json"
        args = build_parser().parse_args([
            "survey", str(tree), "--out", str(out), "--reproducible",
            "--no-sketch-fan-out", "--no-handler-slices", "--no-progress",
        ])
        assert cmd_run(args) == 0
        assert json.loads(out.read_text())["reproducibility_context"]["byte_reproducible"] is True

    def test_cmd_run_refuses_a_bad_source_date_epoch(
        self, tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.setenv("SOURCE_DATE_EPOCH", "soon")
        out = tmp_path / "cli.json"
        args = build_parser().parse_args([
            "survey", str(tree), "--out", str(out), "--reproducible",
        ])
        assert cmd_run(args) == 2
        assert "SOURCE_DATE_EPOCH" in capsys.readouterr().err
        assert not out.exists()


class TestGzipHeader:
    """A gzip header carries a time and a file name; under the flag neither."""

    def test_reproducible_header_has_no_time_and_no_name(self, tmp_path: Path) -> None:
        import gzip

        from hypergumbo_core.safety_zones import user_out_open_json_dump_gzip

        a, b = tmp_path / "a.json.gz", tmp_path / "b.json.gz"
        user_out_open_json_dump_gzip(a, {"k": [1, 2]}, reproducible=True)
        user_out_open_json_dump_gzip(b, {"k": [1, 2]}, reproducible=True)
        head = a.read_bytes()[:10]
        assert head[:2] == b"\x1f\x8b"  # reach: a gzip member was written
        assert head[3] & 0x08 == 0  # FLG.FNAME clear: no file name
        assert head[4:8] == b"\x00\x00\x00\x00"  # MTIME zero
        assert a.read_bytes() == b.read_bytes()
        assert json.loads(gzip.decompress(a.read_bytes())) == {"k": [1, 2]}

    def test_control_default_header_names_a_file_and_a_time(self, tmp_path: Path) -> None:
        from hypergumbo_core.safety_zones import user_out_open_json_dump_gzip

        p = tmp_path / "a.json.gz"
        user_out_open_json_dump_gzip(p, {"k": 1})
        head = p.read_bytes()[:10]
        assert head[3] & 0x08 == 0x08
        assert head[4:8] != b"\x00\x00\x00\x00"
