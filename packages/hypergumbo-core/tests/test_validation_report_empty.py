# SPDX-License-Identifier: AGPL-3.0-or-later
"""The spec-validator ratchet gate over a matrix of writer-path substrates.

ADR-0033 names this file as the CI gate that fails when
``validation_report.violations`` is non-empty. It is realized as a
**shrink-only, per-substrate RATCHET** over a four-substrate matrix (default,
``--frameworks all``, ``--include-docs``, ``--max-tier``) run against the
multi-language ``schema-coverage-corpus`` fixture tree; a gate on the default
substrate alone would let the flag-gated writer paths escape. For each
substrate, the spec-validator violation total, each (class, severity) cell,
and, as a separate co-ratcheted dimension, the ADR-0023 §3
``runtime_coherence`` offender count may **shrink** below its committed
baseline — ratchet the baseline down when it does — but may never **grow**: a
regression that adds a violation trips CI rather than accumulating silently.
Every baseline is 0, so the ratchet is assert-empty in each dimension (see
``RUNTIME_COHERENCE_BASELINES`` for what the coherence one guards). The opt-in
backends are pinned off (``_backends_off``), so no count depends on a binary
being on ``PATH`` or on a user's config.
(history: WI-kafar, WI-himoj)

Every check in ``spec_validator._WIRED_CHECKS`` runs here on every substrate,
and each must declare in ``_REACH`` which records it inspects.

Vehicle notes:
* In-process ``run_behavior_map`` (not subprocess) so the analysis pipeline
  contributes to hypergumbo-core coverage.
* The fixture corpus (a few seconds per substrate) keeps the per-PR run well
  under the 5-minute budget; the self-tree is validated in full-suite by
  ``scripts/check-self-tree-validation``.
* One analysis run per substrate, every dimension checked off it: re-running
  analysis per assertion under pytest-xdist multiplies the cost.
* A shrink-only ceiling alone passes vacuously if the corpus ever goes
  missing/empty (0 violations <= baseline). So the test also asserts a
  LIVENESS FLOOR: the corpus exists, is non-empty, and the run produced a
  non-trivial node count. The floor is deliberately low (it proves the
  substrate was analyzed, not its exact size) so it survives a
  reduced-analyzer CI environment while still catching a vacuous pass.
* ``frameworks_all`` is distinguished by ``java/web/HealthController.java``:
  Spring annotations with no build file declaring Spring, so only ``--frameworks
  all`` applies the spring patterns (one more route, three more concepts).
  ``max_tier_4`` filters nothing BY CONSTRUCTION -- tier 4 is the highest tier
  -- so its output equals ``default``; it is kept to run the filter's code path.
* A ceiling of 0 passes vacuously for a check whose population the corpus does
  not contain. ``_REACH`` therefore names, per wired check, the records it
  inspects, and each must be non-empty on every substrate. Some corpus files
  exist to supply a population: ``go/web/server.go``, a gin route, gives the
  route-marker check a symbol on every substrate. (history: WI-jigup)
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.backend_selection import (
    RUST_ANALYZER_ENV_VAR,
    SCIP_JAVA_ENV_VAR,
    SCIP_PYTHON_ENV_VAR,
    SCIP_GO_ENV_VAR,
    SCIP_TYPESCRIPT_ENV_VAR,
)
from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.spec_validator import _WIRED_CHECKS
from hypergumbo_core.runtime_coherence import (
    filter_by_allowlist,
    find_offenders,
    load_allowlist,
)
from hypergumbo_core.validation_ratchet import matrix_breaches

REPO_ROOT = Path(__file__).resolve().parents[3]
CORPUS = REPO_ROOT / "tests" / "fixtures" / "schema-coverage-corpus"
ALLOWLIST = REPO_ROOT / "docs" / "edge-type-runtime-allowlist.yaml"

# substrate name -> run_behavior_map kwargs that produce that writer-path
# substrate. The four substrates of the matrix.
SUBSTRATES: dict[str, dict[str, Any]] = {
    "default": {},
    "frameworks_all": {"frameworks": "all"},
    "include_docs": {"include_docs": True},
    "max_tier_4": {"max_tier": 4},
}

# Shrink-only spec-validator baselines. A substrate's total may shrink below
# its baseline (ratchet it down here when it does) but never exceed it. Every
# substrate is at 0.
#
# These counts are corpus-coupled in BOTH directions: an id_format count, for
# one, tracks the corpus's external references, so a *fixture* edit can move it
# with no code change. On a red gate, re-measure before assuming a code
# regression; ratchet DOWN on a genuine shrink, never UP.
# (history: WI-popak, ADR-0035 §5)
VALIDATION_BASELINES: dict[str, int] = {
    "default": 0,
    "frameworks_all": 0,
    "include_docs": 0,
    "max_tier_4": 0,
}

# Shrink-only runtime_coherence (ADR-0023 §3 edge-type partition coherence)
# baselines, co-ratcheted as a separate dimension. Every substrate is at 0:
# each partition of the corpus that carries more than one edge type is
# admitted by docs/edge-type-runtime-allowlist.yaml with an ADR-0023 §3
# amendment, the last of them (2026-12-05) admitting Java's (class ->
# interface) decorated_by + implements, which an annotation type puts there.
# So this now guards against ANY new un-admitted partition variance a
# producer introduces on the corpus, with the opt-in backends off (the
# ``_backends_off`` fixture): with them on, the corpus's TypeScript is
# checked in the scip-typescript package's own survey test, on a recording.
#
# A producer change can add an offender (a new edge type in an existing
# partition) without the per-PR smart test selecting this file, so a breach
# here may first show in the full suite. (history: INV-fimon, WI-duguk)
RUNTIME_COHERENCE_BASELINES: dict[str, int] = {
    "default": 0,
    "frameworks_all": 0,
    "include_docs": 0,
    "max_tier_4": 0,
}

# Shrink-only per-(validator_class, severity) baselines — a finer dimension than
# the lumped ``total`` below, so a regression in one warning class cannot hide
# behind a shrink in another (signed cancellation). An unbaselined
# (class|severity) cell has a ceiling of 0, and every cell is unbaselined.
# With every ceiling at 0 no check, at any severity, is total-count-only: a
# violation of any class trips its own cell. (history: WI-popak, WI-jigup)
CLASS_SEVERITY_BASELINES: dict[str, dict[str, int]] = {
    "default": {},
    "frameworks_all": {},
    "include_docs": {},
    "max_tier_4": {},
}


def _meta(record: dict[str, Any]) -> dict[str, Any]:
    return record.get("meta") or {}


def _method_call_pool(bm: dict[str, Any]) -> int:
    kinds = {n["id"]: n.get("kind") for n in bm["nodes"]}
    return sum(
        1 for e in bm["edges"]
        if e.get("type") in ("calls", "dispatches_to") and e.get("is_resolved")
        and kinds.get(e.get("dst")) == "method"
    )


def _files_with_two_stable_ids(bm: dict[str, Any]) -> int:
    per_file: dict[str, int] = {}
    for n in bm["nodes"]:
        if n.get("stable_id") and n.get("path"):
            per_file[n["path"]] = per_file.get(n["path"], 0) + 1
    return sum(1 for count in per_file.values() if count >= 2)


#: Per wired spec_validator check, how many records of the substrate's map it
#: inspects -- the population a violation could come from. A check whose
#: population is empty passes at ceiling 0 having looked at nothing.
#: ``no_harmful_receiver_blind_magnets`` reads resolved calls into methods;
#: the HARMFUL subset is empty on any honest corpus, because producers withhold
#: such binds (``defer_bare_method_call``) and finalize demotes survivors, so
#: the pool is what a fixture can show the check reads.
_REACH: dict[str, Any] = {
    "axis_conformance": lambda bm: len(bm["nodes"]) + len(bm["edges"]),
    "writer_contract": lambda bm: len(bm.get("analysis_runs") or []),
    "cross_field_coherence": lambda bm: len(bm["nodes"]) + len(bm["edges"]),
    "stable_id_per_file_uniqueness": _files_with_two_stable_ids,
    "id_format": lambda bm: sum(1 for n in bm["nodes"] if n.get("id")),
    "edge_id_format": lambda bm: sum(1 for e in bm["edges"] if e.get("id")),
    "stable_id_format": lambda bm: sum(1 for n in bm["nodes"] if n.get("stable_id")),
    "id_roundtrip": lambda bm: sum(1 for n in bm["nodes"] if n.get("id")),
    # every node id but the file pseudo-symbols, which the round-trip exempts
    "name_slot_roundtrip": lambda bm: sum(
        1 for n in bm["nodes"]
        if n.get("id") and not str(n.get("id")).endswith(":1-1:file:file")
    ) if bm.get("analysis_runs") else 0,
    "origin_run_id_fk": lambda bm: sum(
        1 for r in bm["nodes"] + bm["edges"] if r.get("origin_run_id")
    ) if bm.get("analysis_runs") else 0,
    "dangling_endpoint": lambda bm: len(bm["edges"]) if bm.get("analysis_runs") else 0,
    "fingerprint_format": lambda bm: sum(1 for n in bm["nodes"] if n.get("fingerprint")),
    "confidence_range": lambda bm: sum(
        1 for e in bm["edges"]
        if _meta(e).get("evidence_type") and e.get("confidence") is not None
    ),
    "route_marker_single_home": lambda bm: sum(
        1 for n in bm["nodes"] if _meta(n).get("framework_role") == "route"
    ),
    "one_file_node_per_path": lambda bm: sum(
        1 for n in bm["nodes"]
        if n.get("kind") == "file" and str(n.get("id")).endswith(":1-1:file:file")
    ),
    "node_id_uniqueness": lambda bm: sum(1 for n in bm["nodes"] if n.get("id")),
    # resolved call-family edges: what the mark check reads
    "resolved_call_carries_mark": lambda bm: sum(
        1 for e in bm["edges"]
        if e.get("type") in ("calls", "instantiates") and e.get("is_resolved") is not False
    ),
    "no_harmful_receiver_blind_magnets": _method_call_pool,
}

#: Wired checks that read no corpus record: ``verdict_enum_completeness``
#: inspects the verdict dataclasses' docstrings.
_CORPUS_INDEPENDENT: frozenset[str] = frozenset({"verdict_enum_completeness"})

# Liveness floor (NOT a ratchet): the smallest node count that still proves the
# corpus was found and analyzed. Deliberately far below the observed ~66, so a
# reduced-analyzer CI environment passes while a vacuous (missing/empty corpus,
# mis-resolved parents[3]) run — which yields a well-formed but empty report —
# fails loudly instead of going green on 0 <= baseline.
_LIVENESS_MIN_NODES = 10


@pytest.fixture(autouse=True)
def _backends_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin the opt-in backends OFF for every survey here.

    The counts are the corpus's under the tree-sitter analyzers, and must not
    depend on whether ``scip-typescript``, ``scip-python`` or ``scip-go`` is on ``PATH``,
    a user's ``config.toml`` turns one on, or a trust grant enables
    rust-analyzer or scip-java. An environment variable set to anything not truthy is a
    decision, and the environment tier outranks the config tiers and the
    trust store (``backend_selection._resolve_env_tier``).
    """
    for variable in (SCIP_TYPESCRIPT_ENV_VAR, SCIP_PYTHON_ENV_VAR, RUST_ANALYZER_ENV_VAR,
                     SCIP_JAVA_ENV_VAR, SCIP_GO_ENV_VAR):
        monkeypatch.setenv(variable, "0")


def _run_substrate(substrate: str, out_path: Path) -> dict[str, Any]:
    """Run the corpus through ``run_behavior_map`` in-process for *substrate*
    and return the parsed behavior-map dict."""
    run_behavior_map(
        repo_root=CORPUS,
        out_path=out_path,
        include_sketch_precomputed=False,
        progress=False,
        **SUBSTRATES[substrate],
    )
    return json.loads(out_path.read_text())


def test_every_backend_environment_variable_reads_off_here() -> None:
    """``_backends_off`` covers every opt-in backend ``backend_selection``
    names, so a backend added there cannot run in this ratchet unasked."""
    import os

    from hypergumbo_core import backend_selection

    variables = {value for name, value in vars(backend_selection).items()
                 if name.endswith("_ENV_VAR")}
    assert len(variables) >= 5, "reach: the backends' variables are found"
    assert {variable: os.environ.get(variable) for variable in variables} == dict.fromkeys(
        variables, "0")


def test_every_wired_check_declares_its_reach() -> None:
    """A newly wired check must say what it reads, or the reach floor below
    cannot tell a vacuous pass from a clean one."""
    wired = {c["check"] for c in _WIRED_CHECKS}
    assert set(_REACH) | _CORPUS_INDEPENDENT == wired
    assert not set(_REACH) & _CORPUS_INDEPENDENT


def test_no_class_severity_cell_tolerates_a_violation() -> None:
    """Every (class|severity) ceiling is 0 and so is every total: no check is
    advisory on the fixture matrix (WI-jigup's enforcement rule). Raising a
    cell is a ratchet going UP; this makes it a visible test edit."""
    assert all(not cells for cells in CLASS_SEVERITY_BASELINES.values())
    assert set(VALIDATION_BASELINES.values()) == {0}


@pytest.mark.parametrize("substrate", sorted(SUBSTRATES))
def test_substrate_within_ratchet_baseline(
    substrate: str, tmp_path: Path,
) -> None:
    """Shrink-only ratchet for one substrate, checking both dimensions off a
    single analysis run.

    Floor: the ``validation_report`` is present and well-formed (its
    by-class counter sums to the violations list length) — guards against
    the report silently disappearing from the artifact.

    Ratchet: neither the spec-validator violation total nor the
    runtime_coherence un-allow-listed offender count may exceed this
    substrate's committed baseline.
    """
    bm = _run_substrate(substrate, tmp_path / f"{substrate}.json")

    # --- Liveness floor: prove the substrate was actually analyzed. -------
    assert CORPUS.is_dir() and any(CORPUS.iterdir()), (
        f"corpus fixture missing or empty at {CORPUS}"
    )
    skipped = {entry["pass"]: entry for entry in bm["limits"]["skipped_passes"]}
    # The corpus holds TypeScript and Rust, so these two would have run
    # (it holds no Python: scip_python finds no files before its gate).
    for backend in ("scip_typescript", "rust_analyzer"):
        assert skipped[backend]["silence_reason"] == "backend_disabled", (
            f"[{substrate}] the {backend} backend was not pinned off"
        )
    n_nodes = len(bm.get("nodes", []))
    assert n_nodes >= _LIVENESS_MIN_NODES, (
        f"[{substrate}] only {n_nodes} nodes (< {_LIVENESS_MIN_NODES}); the "
        "corpus was not analyzed — a shrink-only gate would pass vacuously"
    )

    # --- Reach floor: every wired check inspected something. -------------
    unreached = sorted(name for name, reach in _REACH.items() if reach(bm) == 0)
    assert not unreached, (
        f"[{substrate}] wired checks with no population on this substrate "
        f"(their ceiling of 0 passes vacuously): {unreached}"
    )

    # --- Structural floor: report present and internally consistent. -----
    report = bm.get("validation_report")
    assert report is not None, (
        f"[{substrate}] validation_report missing from the artifact"
    )
    assert "schema_version" in report, f"[{substrate}] no schema_version"
    by_class = report.get("violations_by_class", {})
    violations = report.get("violations", [])
    assert isinstance(violations, list)
    assert sum(by_class.values()) == len(violations), (
        f"[{substrate}] by-class counter {by_class} disagrees with "
        f"{len(violations)} violations"
    )

    # --- ADR-0035 §5 HARD floor: zero per-file stable_id collisions. ------
    # The per-file uniqueness check is zero-tolerance (error severity). The
    # fixture corpus is collision-free; this pins that and catches a
    # producer regression that reintroduces a within-file collision.
    per_file_errors = [
        v for v in violations
        if v.get("validator_class") == "cross_field"
        and v.get("field_name") == "Symbol.stable_id"
        and v.get("severity") == "error"
    ]
    assert not per_file_errors, (
        f"[{substrate}] per-file stable_id uniqueness (ADR-0035 §5) breached:\n      "
        + "\n      ".join(
            (v.get("observed") or v.get("message") or "")[:160]
            for v in per_file_errors
        )
    )

    # --- HARD floor: zero origin_run_id->analysis_runs FK breaches. ------
    # Every emitted node/edge names a real producing AnalysisRun. This pins
    # that (error severity, zero-tolerance): a provenance regression that
    # drops (empty) or dangles origin_run_id trips CI here instead of
    # silently breaking the node->AnalysisRun join. (history: WI-mosil)
    fk_errors = [
        v for v in violations
        if v.get("validator_class") == "cross_field"
        and v.get("field_name") in ("Symbol.origin_run_id", "Edge.origin_run_id")
    ]
    assert not fk_errors, (
        f"[{substrate}] origin_run_id->analysis_runs FK breached:\n      "
        + "\n      ".join((v.get("message") or "")[:160] for v in fk_errors)
    )

    # --- ADR-0035 §5 disclosure floor: stable_id_stats present + honest. --
    # The None-cohort + collision rate must ALWAYS be surfaced (over an
    # all-Symbols denominator) so a clean rate can never hide a None-cohort.
    # Cross-checked against the ACTUAL emitted nodes (not self-consistency):
    # the stats must describe the real corpus the artifact serializes.
    stats = report.get("stable_id_stats")
    assert stats is not None, f"[{substrate}] stable_id_stats missing from report"
    nodes = bm.get("nodes", [])
    actual_none = sum(1 for n in nodes if n.get("stable_id") is None)
    assert stats["total_symbols"] == len(nodes), (
        f"[{substrate}] stats total_symbols {stats['total_symbols']} != "
        f"{len(nodes)} emitted nodes"
    )
    assert stats["none_cohort"] == actual_none, (
        f"[{substrate}] stats none_cohort {stats['none_cohort']} != actual "
        f"{actual_none} None-stable_id nodes"
    )
    assert stats["non_null"] == len(nodes) - actual_none
    # WI-motiz: the floor disclosure sits beside none_cohort, so a 0 there is
    # never read as "every id came from an analyzer" (ADR-0035 §1 backstop).
    assert 0 <= stats["floor_abstained"] <= stats["none_cohort"]
    assert 0 <= stats["floor_cohort"] <= stats["non_null"]

    # --- ADR-0036 Ruling 1 measurement: name_slot_stats covers every node. --
    # A statistic, not a ratcheted violation count: the block must be present
    # and must account for each emitted node exactly once.
    name_stats = report.get("name_slot_stats")
    assert name_stats is not None, f"[{substrate}] name_slot_stats missing"
    assert (
        name_stats["ids_checked"] + name_stats["exempt_file_nodes"]
        + name_stats["not_parsed"]
    ) == len(nodes), f"[{substrate}] name_slot_stats does not cover every node"
    assert name_stats["exempt_file_nodes"] == sum(
        1 for n in nodes
        if n.get("kind") == "file" and str(n.get("id")).endswith(":1-1:file:file")
    )

    # --- Shrink-only ratchet across both dimensions. ---------------------
    failures: list[str] = []

    total = sum(by_class.values())
    base = VALIDATION_BASELINES[substrate]
    if total > base:
        offending = [
            f"[{v.get('validator_class')}] {v.get('field_name')}: "
            f"{(v.get('observed') or v.get('message') or '')[:160]}"
            for v in violations
        ]
        failures.append(
            f"validation_report: {total} violations > baseline {base} "
            f"(by_class={by_class}). Violations:\n      "
            + "\n      ".join(offending)
        )

    offenders = find_offenders(bm)
    remaining, _allowlisted = filter_by_allowlist(
        offenders, load_allowlist(ALLOWLIST),
    )
    rc_base = RUNTIME_COHERENCE_BASELINES[substrate]
    if len(remaining) > rc_base:
        rc_desc = [
            f"{o.partition_key} types={sorted(o.edge_types)} "
            f"edges={o.edge_count}"
            for o in remaining
        ]
        failures.append(
            f"runtime_coherence: {len(remaining)} un-allow-listed offenders "
            f"> baseline {rc_base}:\n      " + "\n      ".join(rc_desc)
        )

    # Per-(validator_class, severity) ratchet (WI-jigup): finer than the lumped
    # total above, so a regression in one warning class cannot hide behind a
    # shrink in another. The same primitive guards the full-suite self-tree gate.
    cell_breaches = matrix_breaches(report, CLASS_SEVERITY_BASELINES[substrate])
    if cell_breaches:
        failures.append(
            "validation_report per-(class,severity) ratchet breached "
            "(signed-cancellation guard):\n      " + "\n      ".join(cell_breaches)
        )

    assert not failures, (
        f"[{substrate}] G1 ratchet breached (shrink-only baselines live in "
        f"{Path(__file__).name}; ratchet DOWN on a shrink, never UP):\n"
        + "\n".join(failures)
    )
