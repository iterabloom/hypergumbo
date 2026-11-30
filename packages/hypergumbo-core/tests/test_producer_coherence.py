# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the L3 producer-side axis-coherence linter.

The L3 linter walks producer call sites (Edge.create / Edge() /
Symbol.create / Symbol()) and verifies that literal-string keyword
arguments to axis-bearing parameters are in the corresponding
canonical registry. F-string arguments are advisory (Phase-3 fold
candidates), not strict failures.

The live-tree invariant tests assert zero strict violations across
all three sibling axes — Edge.evidence_type, Symbol.kind,
Edge.edge_type — which is the structural guarantee Phase 1 of ADR-0028
§"Path B" delivers.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hypergumbo_core.meta_key_coherence import unregistered_edge_meta_keys
from hypergumbo_core.producer_coherence import (
    find_edge_type_producer_violations,
    find_emitted_edge_types,
    find_emitted_evidence_types,
    find_emitted_literal_values,
    find_emitted_symbol_kinds,
    find_evidence_type_producer_violations,
    find_producer_coherence_violations,
    find_symbol_kind_producer_violations,
    ratchet_diff,
    unregistered_edge_types,
    unregistered_emitted_values,
    unregistered_evidence_types,
    unregistered_symbol_kinds,
)


REPO_ROOT = Path(__file__).resolve().parents[3]


# --- Live-tree invariants: zero strict violations across all axes ---

def test_no_strict_producer_violations_for_evidence_type():
    result = find_evidence_type_producer_violations(REPO_ROOT)
    assert not result.strict_violations, (
        "Edge.evidence_type producer literals not in canonical registry:\n"
        + "\n".join(result.strict_violations)
        + "\n\nAdd the value to "
        "packages/hypergumbo-core/src/hypergumbo_core/evidence_types.py "
        "with an axis classification per ADR-0028."
    )


def test_ast_call_method_not_emitted_after_cluster_d_fold():
    """No producer emits the folded-out ``ast_call_method`` evidence type: a
    method call is ``ast_call`` + ``meta['call_construct']='method'`` per
    audit-findings 0012 (Cluster 28D apex/peer collapse; WI-nibis)."""
    emitted = find_emitted_evidence_types(REPO_ROOT)
    assert "ast_call_method" not in emitted


def test_no_strict_producer_violations_for_symbol_kind():
    result = find_symbol_kind_producer_violations(REPO_ROOT)
    assert not result.strict_violations, (
        "Symbol.kind producer literals not in canonical registry:\n"
        + "\n".join(result.strict_violations)
    )


def test_no_strict_producer_violations_for_edge_type():
    result = find_edge_type_producer_violations(REPO_ROOT)
    assert not result.strict_violations, (
        "Edge.edge_type producer literals not in canonical registry:\n"
        + "\n".join(result.strict_violations)
    )


# --- Synthetic-fixture tests for the field-agnostic linter ---

def _write(p: Path, content: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)


def test_returns_empty_when_no_search_root_exists(tmp_path: Path):
    """Repo with no packages/scripts dirs returns no violations."""
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


def test_literal_in_registry_is_clean(tmp_path: Path):
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'Edge.create(src="a", dst="b", edge_type="calls", line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


def test_literal_not_in_registry_is_strict_violation(tmp_path: Path):
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'Edge.create(src="a", dst="b", edge_type="calls", line=1, '
        'evidence_type="brand_new_label", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert len(result.strict_violations) == 1
    assert "brand_new_label" in result.strict_violations[0]
    assert result.advisory_dynamic_emits == ()


def test_fstring_emit_is_advisory_not_strict(tmp_path: Path):
    """F-strings are surfaced as Phase-3 fold candidates, not failures."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'name = "django"\n'
        'Edge.create(src="a", dst="b", edge_type="calls", line=1, '
        'evidence_type=f"{name}_dispatch", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert result.strict_violations == ()
    assert len(result.advisory_dynamic_emits) == 1
    assert "f-string" in result.advisory_dynamic_emits[0]


def test_fstring_with_literal_prefix_surfaces_prefix(tmp_path: Path):
    """F-strings with a leading literal should surface the prefix in
    the advisory so reviewers can spot which Phase-3 cluster the
    site belongs to."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'edge_type = "extends"\n'
        'Edge.create(src="a", dst="b", edge_type=edge_type, line=1, '
        'evidence_type=f"ast_{edge_type}", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert len(result.advisory_dynamic_emits) == 1
    assert "ast_" in result.advisory_dynamic_emits[0]


def test_module_constant_resolution(tmp_path: Path):
    """A keyword arg referencing a module-level string constant should
    resolve to the constant's value and be checked against the
    registry. This catches the scip_relationship case (a real producer
    pattern in scip/edges.py)."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_MY_EVIDENCE = "brand_new_label"\n'
        'Edge.create(src="a", dst="b", edge_type="calls", line=1, '
        'evidence_type=_MY_EVIDENCE, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert len(result.strict_violations) == 1
    assert "brand_new_label" in result.strict_violations[0]


def test_unresolvable_name_is_silently_skipped(tmp_path: Path):
    """A keyword arg referencing a function param or local variable
    whose value is unknown is out of scope for the static linter
    (would be caught by a runtime-coherence check). It should NOT
    produce a strict violation OR an advisory."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make_edge(some_arg):\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=some_arg, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


# --- WI-zigih: dict-indirection / tuple-unpack resolution (extension C) ---

def test_dict_subscript_rhs_resolves_to_value_union(tmp_path: Path):
    """``et = SOME_MAP[k]`` resolves to the union of the dict's literal
    string values, so an unregistered value is FLAGGED.

    This is the direct-subscript half of the WI-rorul shape: treating a
    Subscript RHS as unresolvable would poison resolution and let the value
    ship unseen (WI-zigih).
    """
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_EDGE_TYPE_MAP = {"call": "otp_call", "cast": "otp_cast"}\n'
        'def emit(kind):\n'
        '    et = _EDGE_TYPE_MAP[kind]\n'
        '    return Edge.create(src="a", dst="b", edge_type=et, line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        registry_names=frozenset({"calls"}),
    )
    joined = "\n".join(result.strict_violations)
    assert "otp_call" in joined
    assert "otp_cast" in joined


def test_tuple_unpack_from_dict_subscript_resolves_by_position(tmp_path: Path):
    """``suffix, et = MAP[k]`` resolves ``et`` to the union of each dict
    value tuple's element 1 — the OTP-linker shape
    ``handler_suffix, edge_type = CALL_TYPE_MAP[call_type]`` (WI-rorul).

    A resolver that matched only ``ast.Name`` targets would skip the Tuple
    target entirely and let an unregistered value through.
    """
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_CALL_TYPE_MAP = {\n'
        '    "call": ("_handle_call", "otp_call"),\n'
        '    "cast": ("_handle_cast", "otp_cast"),\n'
        '}\n'
        'def emit(call_type):\n'
        '    handler_suffix, edge_type = _CALL_TYPE_MAP[call_type]\n'
        '    return Edge.create(src="a", dst="b", edge_type=edge_type, line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        registry_names=frozenset({"calls"}),
    )
    joined = "\n".join(result.strict_violations)
    assert "otp_call" in joined
    assert "otp_cast" in joined
    # The position-0 element must NOT leak in as an edge_type candidate.
    assert "_handle_call" not in joined


def test_tuple_unpack_resolves_registered_values_clean(tmp_path: Path):
    """The same shape with registered values stays clean — tuple-unpack
    resolution must not manufacture false positives."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_CALL_TYPE_MAP = {\n'
        '    "call": ("_handle_call", "dispatches_to"),\n'
        '    "cast": ("_handle_cast", "dispatches_to"),\n'
        '}\n'
        'def emit(call_type):\n'
        '    suffix, edge_type = _CALL_TYPE_MAP[call_type]\n'
        '    return Edge.create(src="a", dst="b", edge_type=edge_type, line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        registry_names=frozenset({"dispatches_to"}),
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


def test_dict_subscript_with_unresolvable_value_is_silently_skipped(
    tmp_path: Path,
):
    """Conservative posture: ONE non-literal dict value poisons the whole
    resolution, so nothing is flagged (silent skip, no false positive)."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_EDGE_TYPE_MAP = {"call": "otp_call", "cast": _compute()}\n'
        'def emit(kind):\n'
        '    et = _EDGE_TYPE_MAP[kind]\n'
        '    return Edge.create(src="a", dst="b", edge_type=et, line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        registry_names=frozenset({"calls"}),
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


def test_tuple_unpack_with_short_value_tuple_contributes_nothing(
    tmp_path: Path,
):
    """A dict value tuple shorter than the unpack position cannot yield a
    value there (unpacking it raises), so it contributes nothing -- and the
    well-formed entry's value is still reported. Letting the short entry
    poison the whole map would silently skip the site and hide the
    well-formed entry's value."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_MAP = {"call": ("only_one",), "cast": ("a", "otp_cast")}\n'
        'def emit(kind):\n'
        '    suffix, edge_type = _MAP[kind]\n'
        '    return Edge.create(src="a", dst="b", edge_type=edge_type, line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        registry_names=frozenset({"calls"}),
    )
    assert len(result.strict_violations) == 1
    assert "'otp_cast'" in result.strict_violations[0]
    assert "only_one" not in result.strict_violations[0]
    assert result.advisory_dynamic_emits == ()


def test_unknown_dict_name_subscript_is_silently_skipped(tmp_path: Path):
    """A subscript over a name that is not a resolvable dict literal
    (e.g. a function parameter) is silently skipped."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def emit(mapping, kind):\n'
        '    et = mapping[kind]\n'
        '    return Edge.create(src="a", dst="b", edge_type=et, line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        registry_names=frozenset({"calls"}),
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


def test_function_local_non_dict_shadows_module_dict(tmp_path: Path):
    """A function that rebinds the name to something that is not a dict
    literal does not fall through to the module dict of the same name:
    the local never holds the module dict's values, so reporting them
    would be a false positive. The control beside it reads the module
    dict from a function that does not rebind the name, and is flagged."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_MAP = {"cast": "otp_cast"}\n'
        'def emit(kind, other):\n'
        '    _MAP = other\n'
        '    et = _MAP[kind]\n'
        '    return Edge.create(src="a", dst="b", edge_type=et, line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    _write(
        tmp_path / "packages" / "demo" / "src" / "control.py",
        '_MAP = {"cast": "otp_cast"}\n'
        'def emit(kind):\n'
        '    et = _MAP[kind]\n'
        '    return Edge.create(src="a", dst="b", edge_type=et, line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        registry_names=frozenset({"calls"}),
    )
    assert len(result.strict_violations) == 1
    assert "control.py" in result.strict_violations[0]
    assert "'otp_cast'" in result.strict_violations[0]


def test_function_local_dict_shadows_module_dict(tmp_path: Path):
    """Resolution order matches Python LEGB: a function-local dict
    literal shadows a module-level one of the same name."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_MAP = {"k": "module_level_value"}\n'
        'def emit(kind):\n'
        '    _MAP = {"k": "local_level_value"}\n'
        '    et = _MAP[kind]\n'
        '    return Edge.create(src="a", dst="b", edge_type=et, line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        registry_names=frozenset({"calls"}),
    )
    joined = "\n".join(result.strict_violations)
    assert "local_level_value" in joined
    assert "module_level_value" not in joined


def test_starred_unpack_target_is_silently_skipped(tmp_path: Path):
    """``a, *rest = MAP[k]`` makes every position after the star
    ambiguous, so no index can be trusted — skip rather than guess."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_MAP = {"call": ("x", "otp_call")}\n'
        'def emit(kind):\n'
        '    first, *edge_type = _MAP[kind]\n'
        '    return Edge.create(src="a", dst="b", edge_type=edge_type, line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        registry_names=frozenset({"calls"}),
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


def test_bare_dict_annotation_does_not_block_resolution(tmp_path: Path):
    """A bare ``_MAP: dict`` declaration creates no binding, so the real
    assignment below it still resolves."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_MAP: dict\n'
        '_MAP = {"a": "annotated_map_value"}\n'
        'def emit(kind):\n'
        '    et = _MAP[kind]\n'
        '    return Edge.create(src="a", dst="b", edge_type=et, line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        registry_names=frozenset({"calls"}),
    )
    assert "annotated_map_value" in "\n".join(result.strict_violations)


def test_tuple_index_over_non_tuple_value_is_silently_skipped(tmp_path: Path):
    """An unpack target whose map values are plain strings cannot be
    indexed per-position — skip."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_MAP = {"a": "plain_string"}\n'
        'def emit(kind):\n'
        '    first, edge_type = _MAP[kind]\n'
        '    return Edge.create(src="a", dst="b", edge_type=edge_type, line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        registry_names=frozenset({"calls"}),
    )
    assert result.strict_violations == ()


def test_non_literal_tuple_element_is_silently_skipped(tmp_path: Path):
    """A map value tuple whose element at the unpack index is not a
    string constant poisons resolution."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_MAP = {"a": ("suffix", _COMPUTED)}\n'
        'def emit(kind):\n'
        '    first, edge_type = _MAP[kind]\n'
        '    return Edge.create(src="a", dst="b", edge_type=edge_type, line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        registry_names=frozenset({"calls"}),
    )
    assert result.strict_violations == ()


def test_non_name_subscript_base_is_silently_skipped(tmp_path: Path):
    """``MODULE.MAP[k]`` / ``get_map()[k]`` have no statically-resolvable
    dict display — skip."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def emit(kind):\n'
        '    et = constants.EDGE_MAP[kind]\n'
        '    return Edge.create(src="a", dst="b", edge_type=et, line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        registry_names=frozenset({"calls"}),
    )
    assert result.strict_violations == ()


def test_subscript_at_kwarg_site_resolves_single_value(tmp_path: Path):
    """``edge_type=MAP[k]`` directly at the call site resolves too — the
    gate must not depend on whether the producer bound a local first."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_MAP = {"a": "kwarg_site_value"}\n'
        'def emit(kind):\n'
        '    return Edge.create(src="a", dst="b", edge_type=_MAP[kind], line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        registry_names=frozenset({"calls"}),
    )
    assert "kwarg_site_value" in "\n".join(result.strict_violations)


def test_subscript_at_kwarg_site_resolves_multiple_values(tmp_path: Path):
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_MAP = {"a": "kwarg_one", "b": "kwarg_two"}\n'
        'def emit(kind):\n'
        '    return Edge.create(src="a", dst="b", edge_type=_MAP[kind], line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        registry_names=frozenset({"calls"}),
    )
    joined = "\n".join(result.strict_violations)
    assert "kwarg_one" in joined
    assert "kwarg_two" in joined


def test_unresolvable_subscript_at_kwarg_site_is_silently_skipped(
    tmp_path: Path,
):
    """An empty map (and, equivalently, an unresolvable one) yields no
    candidates at the kwarg site — silent skip, not an advisory storm."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_MAP = {}\n'
        'def emit(kind):\n'
        '    return Edge.create(src="a", dst="b", edge_type=_MAP[kind], line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        registry_names=frozenset({"calls"}),
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


def test_fstring_segment_over_dict_subscript_expands_through_value_flow(
    tmp_path: Path,
):
    """An f-string segment bound by ``part = _MAP[kind]`` expands: an
    f-string the named shapes cannot expand falls back to ``value_flow`` in
    ``expand`` mode, which resolves the dict."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_MAP = {"a": "suffix_one"}\n'
        'def emit(kind):\n'
        '    part = _MAP[kind]\n'
        '    return Edge.create(src="a", dst="b", edge_type=f"ast_{part}", line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    emitted = find_emitted_literal_values(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
    )
    assert "ast_suffix_one" in emitted


def test_dict_subscript_values_reach_the_enumerator(tmp_path: Path):
    """``find_emitted_literal_values`` shares ``_classify_value``, so the
    dict-indirection shape must also enumerate."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        '_MAP = {"a": "alpha_edge", "b": "beta_edge"}\n'
        'def emit(kind):\n'
        '    et = _MAP[kind]\n'
        '    return Edge.create(src="a", dst="b", edge_type=et, line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    emitted = find_emitted_literal_values(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
    )
    assert "alpha_edge" in emitted
    assert "beta_edge" in emitted


def test_test_files_are_excluded_by_default(tmp_path: Path):
    """Test files legitimately construct synthetic axis values; they
    should be skipped by default."""
    _write(
        tmp_path / "packages" / "demo" / "tests" / "test_demo.py",
        'Edge.create(src="a", dst="b", edge_type="calls", line=1, '
        'evidence_type="brand_new_label", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert result.strict_violations == ()


def test_bare_constructor_call_matches(tmp_path: Path):
    """Bare ``Edge(...)`` (no `.create`) should also be inspected."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'Edge(id="x", src="a", dst="b", edge_type="calls", line=1, '
        'evidence_type="brand_new_label", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert len(result.strict_violations) == 1


def test_non_matching_constructor_is_skipped(tmp_path: Path):
    """A call to a different class's constructor must not match."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'OtherClass.create(src="a", dst="b", '
        'evidence_type="brand_new_label")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert result.strict_violations == ()


def test_bare_attribute_name_matches_when_caller_opts_in(tmp_path: Path):
    """When the caller's ``constructor_names`` includes the bare
    attribute (e.g. ``{"create"}``), ANY ``.create(...)`` call site
    matches regardless of the receiver. This is the broad-match path
    on the field-agnostic API; the wrappers in this module use the
    tighter ``{"Edge", "Edge.create"}`` shape so receiver typos don't
    pull in unrelated `.create()` calls. Provided for callers who want
    a wider net (e.g. a hypothetical future linter that gates ALL
    constructor-style calls regardless of receiver class)."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'AnyReceiver.create(name="x", evidence_type="brand_new_label")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert len(result.strict_violations) == 1


def test_call_without_keyword_is_skipped(tmp_path: Path):
    """A constructor call that omits the inspected keyword has nothing
    to validate."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'Edge.create(src="a", dst="b", edge_type="calls", line=1, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert result.strict_violations == ()


# --- WI-nubuv extension A: assignment-form trace ---
#
# These cases cover the leak shape (WI-nitil):
#   kind = "<literal>"
#   ...
#   Symbol(kind=kind, ...)
# A literal-kwarg-only matcher sees none of them; the assignment-form trace
# walks back simple assignment patterns within the enclosing function to
# surface the literal candidates.


def test_assignment_form_literal_in_registry_is_clean(tmp_path: Path):
    """Function-local ``kind = "literal"`` followed by ``Symbol(kind=kind)``
    where the literal IS in the registry should not produce a violation."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make():\n'
        '    label = "ast_call_direct"\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


def test_assignment_form_literal_not_in_registry_is_strict(tmp_path: Path):
    """Function-local single-literal assignment whose value is NOT in
    the registry should fail strictly (the WI-nitil shape)."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make():\n'
        '    label = "brand_new_label"\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert len(result.strict_violations) == 1
    assert "brand_new_label" in result.strict_violations[0]


def test_assignment_form_ternary_both_in_registry_is_clean(tmp_path: Path):
    """Ternary ``kind = "a" if cond else "b"`` where both are in
    registry should be clean."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(x):\n'
        '    label = "ast_call_direct" if x else "naming_convention"\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct", "naming_convention"}),
    )
    assert result.strict_violations == ()


def test_assignment_form_ternary_one_unregistered_is_strict(tmp_path: Path):
    """Ternary with one branch outside registry should flag that branch."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(x):\n'
        '    label = "ast_call_direct" if x else "brand_new_label"\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert len(result.strict_violations) == 1
    assert "brand_new_label" in result.strict_violations[0]


def test_assignment_form_if_else_chain_one_unregistered_is_strict(tmp_path: Path):
    """If/else chain assigning the same name to literals — both branches
    are inspected."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(x):\n'
        '    if x:\n'
        '        label = "ast_call_direct"\n'
        '    else:\n'
        '        label = "brand_new_label"\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert len(result.strict_violations) == 1
    assert "brand_new_label" in result.strict_violations[0]


def test_assignment_form_unresolvable_rhs_is_silent(tmp_path: Path):
    """Conservative: if any RHS in scope is unresolvable (function call,
    arithmetic), the whole resolution falls back to silent-skip rather
    than partially flagging — the variable could be anything at runtime."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(x):\n'
        '    label = compute_label(x)\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


def test_assignment_form_nested_function_scope_isolated(tmp_path: Path):
    """An assignment inside a nested function must not pollute the
    outer function's scope — Python lexical scoping; ``inner()`` has its
    own ``label`` binding."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def outer():\n'
        '    def inner():\n'
        '        label = "brand_new_label"\n'
        '        return label\n'
        '    label = "ast_call_direct"\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert result.strict_violations == ()


def test_assignment_form_nested_if_block_resolves(tmp_path: Path):
    """A literal assignment nested inside an ``if`` block (no else,
    or one-arm) is still in the enclosing function's scope and must be
    resolvable."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(x):\n'
        '    if x:\n'
        '        label = "brand_new_label"\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert len(result.strict_violations) == 1
    assert "brand_new_label" in result.strict_violations[0]


def test_assignment_form_annassign_resolves(tmp_path: Path):
    """``label: str = "literal"`` (annotated assignment) should resolve
    the same way as plain assignment."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make():\n'
        '    label: str = "brand_new_label"\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert len(result.strict_violations) == 1
    assert "brand_new_label" in result.strict_violations[0]


def test_assignment_form_function_param_is_silent(tmp_path: Path):
    """A function parameter (no in-scope assignment of the name) stays
    silently skipped. Regression guard."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(label):\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


def test_assignment_form_ternary_one_branch_unresolvable_is_silent(tmp_path: Path):
    """Conservative posture also applies inside ternaries: if one branch
    is a function call (unresolvable), the whole resolution falls back
    to silent-skip rather than partial-flagging the resolvable branch."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(x):\n'
        '    label = "ast_call_direct" if x else compute_label(x)\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


# --- WI-zipis: transitive helper-sink + positional-arg descent ---
#
# Everything above only sees the DIRECT constructor call with the axis
# KEYWORD present. A producer that routes the value through a module-local
# helper and passes it POSITIONALLY is invisible — the proto rpc/service
# shape:
#
#     def _make_proto_symbol(..., name, kind, ...):
#         return Symbol(id=..., name=name, kind=kind, ...)
#     _make_proto_symbol(..., service_name, "service")   # kind arg #6, positional
#
# The literal-kwarg matcher never descends into ``_make_proto_symbol``
# and never binds the positional ``"service"``/``"rpc"`` to the ``kind``
# param, so unregistered kinds passed this way report ``strict=0``
# (INV-numat). ``descend_helpers=True``
# discovers helper functions whose parameter flows into a known sink
# (fixpoint) and binds positional AND keyword arguments at their call
# sites.

_SYM = {
    "constructor_names": frozenset({"Symbol", "Symbol.create"}),
    "keyword_arg": "kind",
    "registry_names": frozenset({"class", "function"}),
}


def test_public_helper_positional_literal_is_invisible_by_default(tmp_path: Path):
    """The proto shape through a PUBLIC helper: the DEFAULT (non-transitive)
    linter is blind to it, because a public module function's callers may
    live in other modules, so ``value_flow`` will not enumerate its
    parameter. Helper descent (WI-zipis) is what closes this one."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(name, kind):\n'
        '    return Symbol(id="i", name=name, kind=kind)\n'
        'make("Svc", "service")\n',
    )
    result = find_producer_coherence_violations(tmp_path, **_SYM)
    assert result.strict_violations == ()
    deep = find_producer_coherence_violations(tmp_path, descend_helpers=True, **_SYM)
    assert len(deep.strict_violations) == 1


def test_private_helper_positional_literal_is_visible_by_default(tmp_path: Path):
    """The same shape through a module-PRIVATE helper is visible without
    descent: ``value_flow`` resolves ``kind`` from every call of ``_make``
    (WI-nakur). It is reported at the helper's own site."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def _make(name, kind):\n'
        '    return Symbol(id="i", name=name, kind=kind)\n'
        '_make("Svc", "service")\n',
    )
    result = find_producer_coherence_violations(tmp_path, **_SYM)
    assert len(result.strict_violations) == 1
    assert "demo.py:2" in result.strict_violations[0]
    assert "'service'" in result.strict_violations[0]


def test_helper_positional_literal_not_in_registry_is_strict(tmp_path: Path):
    """With descent, the positional literal bound to the helper's sink
    param surfaces as a strict violation (proto rpc/service shape)."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def _make(name, kind):\n'
        '    return Symbol(id="i", name=name, kind=kind)\n'
        '_make("Svc", "service")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path, descend_helpers=True, **_SYM,
    )
    assert len(result.strict_violations) == 1
    assert "service" in result.strict_violations[0]


def test_helper_keyword_literal_not_in_registry_is_strict(tmp_path: Path):
    """Descent also binds the KEYWORD form at the helper call site."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def _make(name, kind):\n'
        '    return Symbol(id="i", name=name, kind=kind)\n'
        '_make("Svc", kind="service")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path, descend_helpers=True, **_SYM,
    )
    assert len(result.strict_violations) == 1
    assert "service" in result.strict_violations[0]


def test_helper_positional_literal_in_registry_is_clean(tmp_path: Path):
    """A registered kind routed through the helper produces no violation."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def _make(name, kind):\n'
        '    return Symbol(id="i", name=name, kind=kind)\n'
        '_make("Widget", "class")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path, descend_helpers=True, **_SYM,
    )
    assert result.strict_violations == ()


def test_helper_param_not_flowing_to_sink_is_not_a_sink(tmp_path: Path):
    """A helper param that never reaches the constructor's sink slot must
    NOT be treated as a sink — no false positive on its call sites."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def _make(bogus):\n'
        '    return Symbol(id="i", name=bogus, kind="class")\n'
        '_make("service")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path, descend_helpers=True, **_SYM,
    )
    assert result.strict_violations == ()


def test_helper_multi_hop_fixpoint(tmp_path: Path):
    """Two-hop indirection: _outer -> _inner -> Symbol(kind=). The fixpoint
    must promote BOTH helpers to sinks and flag the outer call site."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def _inner(k):\n'
        '    return Symbol(id="i", name="n", kind=k)\n'
        'def _outer(kk):\n'
        '    return _inner(kk)\n'
        '_outer("service")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path, descend_helpers=True, **_SYM,
    )
    assert len(result.strict_violations) == 1
    assert "service" in result.strict_violations[0]


def test_helper_call_with_function_local_name_resolves(tmp_path: Path):
    """A helper called with a Name bound to a function-local literal
    resolves via the caller's scope, same as the direct path."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def _make(name, kind):\n'
        '    return Symbol(id="i", name=name, kind=kind)\n'
        'def caller():\n'
        '    k = "service"\n'
        '    return _make("Svc", k)\n',
    )
    result = find_producer_coherence_violations(
        tmp_path, descend_helpers=True, **_SYM,
    )
    assert len(result.strict_violations) == 1
    assert "service" in result.strict_violations[0]


def test_helper_starred_positional_arg_does_not_crash(tmp_path: Path):
    """A starred call arg (``*args``) makes positional index binding
    ambiguous; the linter skips it rather than mis-binding."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def _make(name, kind):\n'
        '    return Symbol(id="i", name=name, kind=kind)\n'
        'args = ("Svc", "service")\n'
        '_make(*args)\n',
    )
    result = find_producer_coherence_violations(
        tmp_path, descend_helpers=True, **_SYM,
    )
    assert result.strict_violations == ()


def test_helper_call_missing_sink_arg_is_skipped(tmp_path: Path):
    """A helper call that omits the sink arg entirely (relies on a
    default) has nothing to bind."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def _make(name, kind="class"):\n'
        '    return Symbol(id="i", name=name, kind=kind)\n'
        '_make("Widget")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path, descend_helpers=True, **_SYM,
    )
    assert result.strict_violations == ()


def test_descend_helpers_preserves_direct_constructor_path(tmp_path: Path):
    """With descent ON, the direct-constructor keyword path still works
    (a direct unregistered literal is still flagged, exactly once)."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'Symbol(id="i", name="n", kind="brand_new_kind")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path, descend_helpers=True, **_SYM,
    )
    assert len(result.strict_violations) == 1
    assert "brand_new_kind" in result.strict_violations[0]


def test_helper_with_dotted_constructor(tmp_path: Path):
    """A helper whose sink is the dotted ``Symbol.create`` form is
    discovered (exercises the Attribute constructor-match path) and the
    ``Symbol.create`` call site itself is not double-reported."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def _make(name, kind):\n'
        '    return Symbol.create(id="i", name=name, kind=kind)\n'
        '_make("Svc", "service")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path, descend_helpers=True, **_SYM,
    )
    assert len(result.strict_violations) == 1
    assert "service" in result.strict_violations[0]


def test_helper_body_unrelated_call_ignored(tmp_path: Path):
    """A non-sink call in a helper body (neither a constructor nor a
    known helper) is skipped during discovery without derailing the
    promotion of the real sink."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def _make(name, kind):\n'
        '    log("making")\n'
        '    return Symbol(id="i", name=name, kind=kind)\n'
        '_make("Svc", "service")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path, descend_helpers=True, **_SYM,
    )
    assert len(result.strict_violations) == 1
    assert "service" in result.strict_violations[0]


def test_helper_constructor_without_sink_kwarg_is_not_a_sink(tmp_path: Path):
    """A helper whose only constructor call omits the sink keyword (and
    supplies no positional index for it) is never promoted — the arg
    binding returns None."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def _make(bogus):\n'
        '    return Symbol(id="i", name=bogus)\n'
        '_make("service")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path, descend_helpers=True, **_SYM,
    )
    assert result.strict_violations == ()


def test_helper_nested_closure_is_discovered(tmp_path: Path):
    """The dominant emit-helper shape across analyzers is a NESTED closure
    (``def make_symbol(...)`` inside ``analyze(...)``) — thrift, ocaml, dart,
    haskell, solidity, and ~half a dozen more. The fixpoint must descend into
    nested function defs, not just module-level ones, or the census silently
    undercounts (the INV-numat trap)."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def analyze():\n'
        '    def make_symbol(name, kind):\n'
        '        return Symbol(id="i", name=name, kind=kind)\n'
        '    return make_symbol("Svc", "service")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path, descend_helpers=True, **_SYM,
    )
    # Exactly one: the nested make_symbol call site. The enclosing analyze()
    # must NOT be falsely promoted (it passes literals, not its own param).
    assert len(result.strict_violations) == 1
    assert "service" in result.strict_violations[0]


def test_helper_nested_closure_registered_kind_is_clean(tmp_path: Path):
    """A nested helper emitting a registered kind produces no violation."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def analyze():\n'
        '    def make_symbol(name, kind):\n'
        '        return Symbol(id="i", name=name, kind=kind)\n'
        '    return make_symbol("Widget", "class")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path, descend_helpers=True, **_SYM,
    )
    assert result.strict_violations == ()


# --- WI-zipis: ratchet gate (descend-aware enumerator + baseline diff) ---


def test_find_emitted_literal_values_descend_covers_helper(tmp_path: Path):
    """The value enumerator gains ``descend_helpers`` so a helper-routed
    literal is enumerated (feeds the ratchet's live set)."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(name, kind):\n'
        '    return Symbol(id="i", name=name, kind=kind)\n'
        'make("Svc", "wonkytype")\n',
    )
    ctors = frozenset({"Symbol", "Symbol.create"})
    shallow = find_emitted_literal_values(
        tmp_path, constructor_names=ctors, keyword_arg="kind",
    )
    assert "wonkytype" not in shallow
    deep = find_emitted_literal_values(
        tmp_path, constructor_names=ctors, keyword_arg="kind",
        descend_helpers=True,
    )
    assert "wonkytype" in deep


def test_unregistered_emitted_values_filters_registry(tmp_path: Path):
    """Only values absent from the registry are returned (descend-aware)."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def _make(name, kind):\n'
        '    return Symbol(id="i", name=name, kind=kind)\n'
        '_make("A", "class")\n'
        '_make("B", "wonkytype")\n',
    )
    result = unregistered_emitted_values(
        tmp_path, constructor_names=frozenset({"Symbol", "Symbol.create"}),
        keyword_arg="kind", registry_names=frozenset({"class"}),
    )
    assert set(result) == {"wonkytype"}
    assert "demo.py" in result["wonkytype"][0]


def test_ratchet_diff_new_and_stale():
    """New leaks = live not in baseline; stale = baseline not in live."""
    new_leaks, stale = ratchet_diff({"a", "b", "c"}, {"b", "c", "d"})
    assert new_leaks == ["a"]
    assert stale == ["d"]


def test_ratchet_diff_clean():
    new_leaks, stale = ratchet_diff({"a", "b"}, {"a", "b"})
    assert new_leaks == []
    assert stale == []


#: One test per axis, not one loop: each finder reads every source file of the
#: repository. Under coverage, on the machine this was split on, the four take
#: 13 to 19 s apiece; as one test they were 67 s, the slowest test of most
#: selections, and the slowest test bounds a run's wall time whatever the
#: worker count.
@pytest.mark.parametrize(
    ("axis", "finder"),
    [
        ("Symbol.kind", unregistered_symbol_kinds),
        ("Edge.evidence_type", unregistered_evidence_types),
        ("Edge.edge_type", unregistered_edge_types),
        # The meta KEY axis (hypergumbo_core.meta_key_coherence; WI-lijaz).
        ("Edge.meta key", unregistered_edge_meta_keys),
    ],
    ids=["symbol_kind", "evidence_type", "edge_type", "edge_meta_key"],
)
def test_live_tree_producer_axis_ratchet(axis, finder):
    """THE producer-side closure gate for INV-numat: the live tree's
    unregistered helper-descend emitted values, per axis, must exactly
    equal the committed baseline. A NEW unregistered value fails
    (regression); a baselined value since drained must be removed
    (shrink-only)."""
    baseline = json.loads(
        (REPO_ROOT / ".ci" / "producer-axis-coherence-baseline.json").read_text()
    )
    live = set(finder(REPO_ROOT))
    new_leaks, stale = ratchet_diff(live, set(baseline.get(axis, [])))
    assert not new_leaks, (
        f"{axis}: NEW unregistered producer value(s) {new_leaks} — "
        f"register the value (ADR-0027) or fold the producer (WI-zipis)."
    )
    assert not stale, (
        f"{axis}: baselined value(s) {stale} no longer emitted — remove "
        f"from .ci/producer-axis-coherence-baseline.json (shrink-only)."
    )


def test_assignment_form_annassign_without_value_is_skipped(tmp_path: Path):
    """``label: str`` is a type-annotation declaration with no RHS;
    it does not bind a value and must be skipped during the walk-back.
    A subsequent real assignment (``label = "literal"``) is still
    resolved normally."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make():\n'
        '    label: str\n'
        '    label = "brand_new_label"\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert len(result.strict_violations) == 1
    assert "brand_new_label" in result.strict_violations[0]


# --- find_emitted_literal_values + per-axis wrappers ---


def _write_producer(tmp_path: Path, body: str) -> None:
    _write(tmp_path / "packages" / "demo" / "src" / "demo.py", body)


def test_emitted_symbol_kinds_returns_literal_kwarg_emit_sites(tmp_path: Path):
    """find_emitted_symbol_kinds maps {kind_value: (file:line, ...)} and
    catches literal-kwarg emits at Symbol(...) call sites."""
    _write_producer(
        tmp_path,
        'from foo import Symbol\n'
        'def make():\n'
        '    return Symbol(kind="custom_kind", id="x")\n',
    )
    sites = find_emitted_symbol_kinds(tmp_path)
    assert "custom_kind" in sites
    assert any("demo.py:3" in s for s in sites["custom_kind"])


def test_emitted_evidence_types_returns_literal_kwarg_emit_sites(tmp_path: Path):
    """find_emitted_evidence_types maps {evidence_type: (file:line, ...)}
    and catches literal-kwarg emits at Edge(...) call sites."""
    _write_producer(
        tmp_path,
        'from foo import Edge\n'
        'def link():\n'
        '    return Edge(src="a", dst="b", evidence_type="brand_inference", '
        'edge_type="calls", origin="test", origin_run_id="test")\n',
    )
    sites = find_emitted_evidence_types(tmp_path)
    assert "brand_inference" in sites
    assert any("demo.py:3" in s for s in sites["brand_inference"])


def test_emitted_edge_types_returns_literal_kwarg_emit_sites(tmp_path: Path):
    """find_emitted_edge_types maps {edge_type: (file:line, ...)} and
    catches literal-kwarg emits at Edge(...) call sites."""
    _write_producer(
        tmp_path,
        'from foo import Edge\n'
        'def link():\n'
        '    return Edge(src="a", dst="b", edge_type="brand_relation", origin="test", origin_run_id="test")\n',
    )
    sites = find_emitted_edge_types(tmp_path)
    assert "brand_relation" in sites
    assert any("demo.py:3" in s for s in sites["brand_relation"])


def test_emitted_literal_values_resolves_assignment_form_to_name(tmp_path: Path):
    """The literal enumerator picks up assignment-form-to-Name shapes
    (WI-nubuv ext A scope), not just the literal-kwarg shape."""
    _write_producer(
        tmp_path,
        'from foo import Symbol\n'
        'def make():\n'
        '    k = "via_assignment"\n'
        '    return Symbol(kind=k, id="x")\n',
    )
    sites = find_emitted_literal_values(
        tmp_path,
        constructor_names=frozenset({"Symbol"}),
        keyword_arg="kind",
    )
    assert "via_assignment" in sites


def test_emitted_literal_values_resolves_ternary_assignment(tmp_path: Path):
    """A ternary assignment with both branches resolvable contributes
    both literal candidates to the emit map (ext A frozenset path)."""
    _write_producer(
        tmp_path,
        'from foo import Symbol\n'
        'def make(cond):\n'
        '    k = "branch_a" if cond else "branch_b"\n'
        '    return Symbol(kind=k, id="x")\n',
    )
    sites = find_emitted_literal_values(
        tmp_path,
        constructor_names=frozenset({"Symbol"}),
        keyword_arg="kind",
    )
    assert "branch_a" in sites
    assert "branch_b" in sites


def test_emitted_literal_values_skips_fstring_and_unresolvable(tmp_path: Path):
    """f-string and unresolvable-Name shapes contribute no literal
    values to the emit map. They're flagged as advisories by the gate
    function, not enumerated as emit candidates."""
    _write_producer(
        tmp_path,
        'from foo import Symbol\n'
        'def dynamic(prefix, foo):\n'
        '    return Symbol(kind=f"prefix_{foo}", id="x")\n'
        'def name_unresolvable(other_var):\n'
        '    return Symbol(kind=other_var, id="y")\n',
    )
    sites = find_emitted_literal_values(
        tmp_path,
        constructor_names=frozenset({"Symbol"}),
        keyword_arg="kind",
    )
    assert sites == {}


def test_emitted_literal_values_skips_missing_search_root(tmp_path: Path):
    """Missing search-root directories are silently skipped — the empty
    map is the correct result for a tmp_path with no packages/."""
    sites = find_emitted_literal_values(
        tmp_path,
        constructor_names=frozenset({"Symbol"}),
        keyword_arg="kind",
    )
    assert sites == {}


def test_assignment_form_module_constant_still_takes_precedence(tmp_path: Path):
    """When a module-level constant exists with the same name as a
    function-local variable, the function-local resolution still uses
    its own assignment (Python LEGB scoping). Sanity check that the
    function-local path doesn't accidentally pull in the module-level
    constant's value."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'label = "ast_call_direct"\n'
        'def make():\n'
        '    label = "brand_new_label"\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert len(result.strict_violations) == 1
    assert "brand_new_label" in result.strict_violations[0]


# --- WI-nubuv: inline IfExp + non-string-constant skip ---
#
# An inline ternary is resolved at the kwarg site itself, not only on the
# function-local-assignment path. And a ``= None`` sentinel followed by real
# string assignments (the ``edge_type = None`` shape in
# linkers/inheritance.py) contributes nothing rather than poisoning the
# function-local walk.


def test_inline_ternary_resolves_when_both_branches_in_registry(tmp_path: Path):
    """Inline ``evidence_type="a" if cond else "b"`` at the kwarg site
    resolves to the union of both branches via _resolve_simple_rhs.
    Classifying it ``unresolvable=IfExp`` would silently skip a real
    producer-side leak shape (ipc.py, message_queue.py)."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(cond):\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type="ast_call_direct" if cond else "naming_convention", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct", "naming_convention"}),
    )
    assert result.strict_violations == ()


def test_inline_ternary_one_branch_outside_registry_is_strict(tmp_path: Path):
    """Inline ternary with one branch missing from registry → strict per
    offending branch."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(cond):\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type="ast_call_direct" if cond else "brand_new_label", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert len(result.strict_violations) == 1
    assert "brand_new_label" in result.strict_violations[0]


def test_inline_ternary_both_branches_same_literal_resolves_as_literal(tmp_path: Path):
    """Edge case: ``f(kind="x" if cond else "x")`` collapses to a single
    literal via the union-of-frozensets path."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(cond):\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type="ast_call_direct" if cond else "ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


def test_emitted_literal_values_excludes_test_files(tmp_path: Path):
    """The emit enumerator must skip ``/tests/`` paths by default — same
    posture as the gate function — so synthetic kwargs in test fixtures
    don't pollute the emit map."""
    from hypergumbo_core.producer_coherence import find_emitted_literal_values
    _write(
        tmp_path / "packages" / "demo" / "tests" / "test_demo.py",
        'Edge.create(src="a", dst="b", edge_type="calls", line=1, '
        'evidence_type="test_only_value", origin="test", origin_run_id="test")\n',
    )
    sites = find_emitted_literal_values(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
    )
    assert sites == {}


def test_inline_ternary_one_branch_unresolvable_falls_to_unresolvable(tmp_path: Path):
    """Conservative: if either branch is unresolvable (function call),
    classifier returns ``unresolvable=IfExp`` and the kwarg is silently
    skipped (variable_form_mode default)."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(cond):\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type="ast_call_direct" if cond else helper(), origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


def test_assignment_form_none_sentinel_then_literal_resolves(tmp_path: Path):
    """The inheritance.py shape: ``edge_type = None`` sentinel before
    real string assignments. Non-string Constants contribute the empty set
    rather than poisoning the whole resolution, so the real string
    assignments populate candidates normally."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(cond):\n'
        '    label = None\n'
        '    if cond:\n'
        '        label = "ast_call_direct"\n'
        '    else:\n'
        '        label = "naming_convention"\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct", "naming_convention"}),
    )
    assert result.strict_violations == ()


def test_assignment_form_only_non_string_constants_falls_to_unresolvable(tmp_path: Path):
    """If every assignment to the name is a non-string Constant (None,
    int, bool), _resolve_function_local returns the empty frozenset and
    _classify_value falls through to module-constant lookup, then to
    unresolvable. Silent under default variable_form_mode='silent'."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make():\n'
        '    label = None\n'
        '    label = 42\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


# --- WI-nubuv extension B: f-string expansion via function-local trace ---


def test_fstring_expand_mode_silently_accepts_resolvable(tmp_path: Path):
    """WI-nubuv extension B: an f-string with a literal
    prefix concatenated with a function-locally-resolvable Name expands
    to the prefix-concatenated set of candidates; if every candidate is
    in the registry, the site is silently accepted (no advisory)."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(cond):\n'
        '    edge_type = "extends" if cond else "implements"\n'
        '    return Edge.create(src="a", dst="b", edge_type=edge_type, '
        'line=1, evidence_type=f"ast_{edge_type}", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_extends", "ast_implements"}),
        fstring_mode="expand",
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


def test_fstring_expand_mode_strict_when_expansion_outside_registry(tmp_path: Path):
    """In expand mode, an f-string whose expansion includes a value
    outside the registry should fail strictly per offending expansion."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(cond):\n'
        '    edge_type = "extends" if cond else "brand_new_relation"\n'
        '    return Edge.create(src="a", dst="b", edge_type=edge_type, '
        'line=1, evidence_type=f"ast_{edge_type}", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_extends"}),
        fstring_mode="expand",
    )
    assert len(result.strict_violations) == 1
    assert "ast_brand_new_relation" in result.strict_violations[0]


def test_fstring_expand_mode_falls_back_to_advisory_when_unexpandable(tmp_path: Path):
    """If any FormattedValue segment can't be resolved (function param,
    for-loop unpack, function call), expand mode falls back to the
    advisory path rather than failing strictly. Strict mode is the
    aggressive alternative — see next test."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(prefix):\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=f"{prefix}_call", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
        fstring_mode="expand",
    )
    assert result.strict_violations == ()
    assert len(result.advisory_dynamic_emits) == 1
    assert "f-string" in result.advisory_dynamic_emits[0]


def test_fstring_strict_mode_flags_unexpandable_as_strict(tmp_path: Path):
    """Strict mode promotes unexpandable f-strings to strict violations.
    For axes where every producer should be either a literal or a fully
    enumerable f-string."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(prefix):\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=f"{prefix}_call", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
        fstring_mode="strict",
    )
    assert len(result.strict_violations) == 1
    assert "unexpandable" in result.strict_violations[0]


def test_fstring_strict_mode_silently_accepts_resolvable_in_registry(tmp_path: Path):
    """Strict mode still silently accepts f-strings whose expansion is
    fully resolvable and all in registry."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make():\n'
        '    edge_type = "extends"\n'
        '    return Edge.create(src="a", dst="b", edge_type=edge_type, '
        'line=1, evidence_type=f"ast_{edge_type}", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_extends"}),
        fstring_mode="strict",
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


def test_fstring_expand_with_format_spec_falls_through(tmp_path: Path):
    """``f"{x:>5}"`` (format spec) is treated as unexpandable because
    formatting mutates the string. Expand mode falls back to advisory."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make():\n'
        '    x = "foo"\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=f"{x:>5}", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
        fstring_mode="expand",
    )
    assert result.strict_violations == ()
    assert len(result.advisory_dynamic_emits) == 1


def test_fstring_expand_with_conversion_falls_through(tmp_path: Path):
    """``f"{x!r}"`` (repr conversion) is treated as unexpandable."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make():\n'
        '    x = "foo"\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=f"{x!r}", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
        fstring_mode="expand",
    )
    assert result.strict_violations == ()
    assert len(result.advisory_dynamic_emits) == 1


def test_fstring_expand_cartesian_cap_bails_to_advisory(tmp_path: Path):
    """When the Cartesian product of segment candidates would exceed the
    expansion cap, expand mode bails to advisory rather than materializing
    a huge set."""
    # Two segments x 8 candidates each = 64 expansions > _FSTRING_EXPANSION_CAP=32.
    branches_a = "\n    ".join(
        f'if cond == {i}: a = "v{i}"' for i in range(8)
    )
    branches_b = "\n    ".join(
        f'if cond == {i}: b = "w{i}"' for i in range(8)
    )
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(cond):\n'
        f'    {branches_a}\n'
        f'    {branches_b}\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=f"{a}_{b}", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
        fstring_mode="expand",
    )
    # Cap exceeded → fallback to advisory, not strict.
    assert result.strict_violations == ()
    assert len(result.advisory_dynamic_emits) == 1


def test_fstring_advisory_mode_preserves_pre_ext_b_behavior(tmp_path: Path):
    """In advisory mode (the base-function default), f-strings still
    surface as advisories regardless of expandability — expansion is
    opt-in (WI-nubuv extension B)."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make():\n'
        '    edge_type = "extends"\n'
        '    return Edge.create(src="a", dst="b", edge_type=edge_type, '
        'line=1, evidence_type=f"ast_{edge_type}", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_extends"}),
        fstring_mode="advisory",
    )
    assert result.strict_violations == ()
    assert len(result.advisory_dynamic_emits) == 1


def test_fstring_expand_with_constant_inner_resolves(tmp_path: Path):
    """An f-string with a literal-Constant FormattedValue
    (``f"{1}_call"``) resolves to a single expansion via
    _resolve_simple_rhs's non-string-Constant handling (empty frozenset)
    — which makes the whole f-string unexpandable. Expand mode falls
    back to advisory."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make():\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=f"{1}_call", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
        fstring_mode="expand",
    )
    # Constant(1) is non-string → empty frozenset → unexpandable.
    assert result.strict_violations == ()
    assert len(result.advisory_dynamic_emits) == 1


# --- WI-nubuv extension C: variable-form structural backstop ---


def test_variable_form_silent_default_preserves_existing_behavior(tmp_path: Path):
    """Default ``variable_form_mode='silent'``: unresolvable Names (function params, for-loop unpacks,
    function calls) surface as neither strict nor advisory."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(label):\n'  # function param — unresolvable
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
    )
    assert result.strict_violations == ()
    assert result.advisory_dynamic_emits == ()


def test_variable_form_advisory_mode_surfaces_function_param(tmp_path: Path):
    """Advisory mode reports unresolvable Names as advisories — visible
    audit signal without blocking the commit."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(label):\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
        variable_form_mode="advisory",
    )
    assert result.strict_violations == ()
    assert len(result.advisory_dynamic_emits) == 1
    assert "variable-form producer" in result.advisory_dynamic_emits[0]
    assert "Name(label)" in result.advisory_dynamic_emits[0]


def test_variable_form_strict_mode_flags_function_param(tmp_path: Path):
    """Strict mode bans the variable form: every unresolvable Name
    becomes a strict violation. This is the structural backstop for the
    four blind-spot shapes (literal-kwarg, assignment-form, f-string,
    dict-subscript-target) — when the value can't be statically gated,
    refuse to ship rather than rely on runtime checks."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make(label):\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
        variable_form_mode="strict",
    )
    assert len(result.strict_violations) == 1
    assert "variable form banned" in result.strict_violations[0]
    assert "Name(label)" in result.strict_violations[0]


def test_variable_form_strict_mode_flags_function_call_result(tmp_path: Path):
    """Strict mode also flags ``evidence_type=compute()`` — a function
    call return is one of the four blind-spot shapes the ext-C backstop
    is designed to ban."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make():\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=compute(), origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
        variable_form_mode="strict",
    )
    assert len(result.strict_violations) == 1
    assert "variable form banned" in result.strict_violations[0]
    assert "Call" in result.strict_violations[0]


def test_variable_form_strict_mode_does_not_flag_literal(tmp_path: Path):
    """Strict mode must not false-positive on literal kwargs — those
    have nothing to ban."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'Edge.create(src="a", dst="b", edge_type="calls", line=1, '
        'evidence_type="ast_call_direct", origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
        variable_form_mode="strict",
    )
    assert result.strict_violations == ()


def test_variable_form_strict_does_not_flag_resolvable_assignment(tmp_path: Path):
    """Strict mode must not false-positive on assignment-form Names
    that ext A resolves — those aren't 'variable form', they're
    statically gated."""
    _write(
        tmp_path / "packages" / "demo" / "src" / "demo.py",
        'def make():\n'
        '    label = "ast_call_direct"\n'
        '    return Edge.create(src="a", dst="b", edge_type="calls", '
        'line=1, evidence_type=label, origin="test", origin_run_id="test")\n',
    )
    result = find_producer_coherence_violations(
        tmp_path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="evidence_type",
        registry_names=frozenset({"ast_call_direct"}),
        variable_form_mode="strict",
    )
    assert result.strict_violations == ()


# --- Wrapper signature: per-axis opt-in flags ---


def test_evidence_type_wrapper_accepts_mode_kwargs():
    """The per-axis wrappers expose fstring_mode and variable_form_mode
    so callers can opt into stricter gates without rebuilding the
    constructor_names / keyword_arg / registry_names triple by hand."""
    # We use a tmp_path that doesn't exist to keep the result trivially
    # empty — the relevant test is that the kwargs are accepted.
    from pathlib import Path as _P
    nonexistent = _P("/nonexistent-for-wrapper-signature-test")
    r = find_evidence_type_producer_violations(
        nonexistent, fstring_mode="strict", variable_form_mode="strict",
    )
    assert r.strict_violations == ()


def test_symbol_kind_wrapper_accepts_mode_kwargs():
    from pathlib import Path as _P
    nonexistent = _P("/nonexistent-for-wrapper-signature-test")
    r = find_symbol_kind_producer_violations(
        nonexistent, fstring_mode="strict", variable_form_mode="strict",
    )
    assert r.strict_violations == ()


def test_edge_type_wrapper_accepts_mode_kwargs():
    from pathlib import Path as _P
    nonexistent = _P("/nonexistent-for-wrapper-signature-test")
    r = find_edge_type_producer_violations(
        nonexistent, fstring_mode="strict", variable_form_mode="strict",
    )
    assert r.strict_violations == ()


class TestEveryProducerNamesItsPathway:
    """INV-nudoj: ``Edge.evidence_type`` defaults to ``ast_call_direct``, so
    a producer that omits it does not abstain — it claims the most specific
    inference pathway in the vocabulary, and ``Edge.create`` then
    DERIVES the edge's confidence from that claim and stamps it
    ``evidence_derived`` — even for a linker that performs no call analysis
    at all. So the gate makes the omission impossible rather than detecting
    the phantom downstream.
    """

    def test_no_shipped_producer_leaves_its_pathway_to_the_default(self) -> None:
        from hypergumbo_core.producer_coherence import edge_sites_without_evidence_type

        assert edge_sites_without_evidence_type(REPO_ROOT) == ()

    def _tree(self, tmp_path: Path, body: str, *, relative: str) -> Path:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
        return tmp_path

    def test_a_site_that_omits_the_keyword_is_reported(self, tmp_path: Path) -> None:
        """The live tree passing proves nothing on its own (LIVE.md rule 6)."""
        from hypergumbo_core.producer_coherence import edge_sites_without_evidence_type

        root = self._tree(
            tmp_path,
            'Edge.create(src="a", dst="b", edge_type="calls", line=1)\n',
            relative="packages/p/src/m.py",
        )
        assert edge_sites_without_evidence_type(root) == ("packages/p/src/m.py:1",)

    def test_a_site_that_names_it_is_not(self, tmp_path: Path) -> None:
        from hypergumbo_core.producer_coherence import edge_sites_without_evidence_type

        root = self._tree(
            tmp_path,
            'Edge.create(src="a", dst="b", edge_type="calls", line=1,\n'
            '            evidence_type="ast_call")\n',
            relative="packages/p/src/m.py",
        )
        assert edge_sites_without_evidence_type(root) == ()

    def test_a_forwarded_kwargs_site_cannot_be_read_and_is_not_reported(
        self, tmp_path: Path,
    ) -> None:
        """What ``**kwargs`` carries is not statically visible; reporting it
        would be a claim this walker cannot support."""
        from hypergumbo_core.producer_coherence import edge_sites_without_evidence_type

        root = self._tree(
            tmp_path,
            'Edge(src="a", dst="b", edge_type="calls", line=1, **extra)\n',
            relative="packages/p/src/m.py",
        )
        assert edge_sites_without_evidence_type(root) == ()

    def test_tests_construct_synthetic_edges_and_are_excluded(self, tmp_path: Path) -> None:
        from hypergumbo_core.producer_coherence import edge_sites_without_evidence_type

        root = self._tree(
            tmp_path,
            'Edge.create(src="a", dst="b", edge_type="calls", line=1)\n',
            relative="packages/p/tests/test_m.py",
        )
        assert edge_sites_without_evidence_type(root) == ()

    def test_an_unparseable_source_is_skipped_not_reported(self, tmp_path: Path) -> None:
        from hypergumbo_core.producer_coherence import edge_sites_without_evidence_type

        root = self._tree(tmp_path, "def (:\n", relative="packages/p/src/broken.py")
        assert edge_sites_without_evidence_type(root) == ()


# --- WI-nakur / INV-dahuh / WI-pubin: values that flow through data ---
#
# In every shape below the value reaches the constructor through a loop
# over tuples, a helper's appended return, a dict of tuples, or a
# record-class field, which ``_classify_value`` alone cannot see.
# ``value_flow`` follows them back; these tests pin that the GATE (not just
# the resolver) reports them.


_FLOW_SHAPES: dict[str, str] = {
    # INV-dahuh: scip/edges.py's flag -> edge-type list of tuples.
    "loop_over_list_of_tuples": (
        '_MAP: "list[tuple[str, str]]" = [("f", "calls"), ("g", "has_type")]\n'
        "def emit(rels):\n"
        "    for rel in rels:\n"
        "        for flag, edge_type in _MAP:\n"
        '            Edge.create(src="a", dst="b", edge_type=edge_type, line=1, '
        'evidence_type="ast_call_direct", origin="t", origin_run_id="t")\n'
    ),
    # WI-pubin: lua_ffi.py's appended tuples, unpacked by the caller's loop.
    "tuples_appended_by_a_helper": (
        "def _scan(p):\n"
        "    out = []\n"
        '    out.append((p, "has_type"))\n'
        "    return out\n"
        "def emit(paths):\n"
        "    for p in paths:\n"
        "        for name, edge_type in _scan(p):\n"
        '            Edge.create(src="a", dst="b", edge_type=edge_type, line=1, '
        'evidence_type="ast_call_direct", origin="t", origin_run_id="t")\n'
    ),
    # WI-pubin: napi.py's dict of tuples, stored then unpacked.
    "dict_of_tuples": (
        "def emit(names):\n"
        "    m = {}\n"
        "    for n in names:\n"
        '        m[n] = (n, "has_type")\n'
        "    for n in names:\n"
        "        sym, edge_type = m[n]\n"
        '        Edge.create(src="a", dst="b", edge_type=edge_type, line=1, '
        'evidence_type="ast_call_direct", origin="t", origin_run_id="t")\n'
    ),
    # WI-nakur: dart.py's label carried on a dataclass field.
    "record_field": (
        "@dataclass(frozen=True)\n"
        "class _Ref:\n    edge_type: str\n"
        "def _refs(n):\n"
        '    return [_Ref("has_type")]\n'
        "def emit(n):\n"
        "    for ref in _refs(n):\n"
        '        Edge.create(src="a", dst="b", edge_type=ref.edge_type, line=1, '
        'evidence_type="ast_call_direct", origin="t", origin_run_id="t")\n'
    ),
    # scip/calls.py: the label is a module-local helper's return value.
    "helper_return": (
        "def _edge_type_for(k):\n"
        '    return "calls" if k else "has_type"\n'
        "def emit(k):\n"
        '    Edge.create(src="a", dst="b", edge_type=_edge_type_for(k), line=1, '
        'evidence_type="ast_call_direct", origin="t", origin_run_id="t")\n'
    ),
}


class TestValuesCarriedThroughDataReachTheGate:
    """Each shape: the unregistered ``has_type`` is a strict violation, it is
    in the enumerator, and the ratchet's ``unregistered_emitted_values``
    names it."""

    @staticmethod
    def _tree(tmp_path: Path, body: str) -> Path:
        _write(tmp_path / "packages" / "demo" / "src" / "demo.py", body)
        return tmp_path

    @pytest.mark.parametrize("shape", sorted(_FLOW_SHAPES))
    def test_strict_violation(self, tmp_path: Path, shape: str) -> None:
        root = self._tree(tmp_path, _FLOW_SHAPES[shape])
        result = find_producer_coherence_violations(
            root,
            constructor_names=frozenset({"Edge", "Edge.create"}),
            keyword_arg="edge_type",
            registry_names=frozenset({"calls"}),
        )
        assert any("'has_type'" in v for v in result.strict_violations), result

    @pytest.mark.parametrize("shape", sorted(_FLOW_SHAPES))
    def test_enumerated_and_unregistered(self, tmp_path: Path, shape: str) -> None:
        root = self._tree(tmp_path, _FLOW_SHAPES[shape])
        assert "has_type" in find_emitted_edge_types(root)
        unregistered = unregistered_emitted_values(
            root,
            constructor_names=frozenset({"Edge", "Edge.create"}),
            keyword_arg="edge_type",
            registry_names=frozenset({"calls"}),
        )
        assert sorted(unregistered) == ["has_type"]

    def test_a_registered_value_through_the_same_shape_stays_clean(
        self, tmp_path: Path,
    ) -> None:
        """The control: the widening reports values, it does not invent them."""
        root = self._tree(
            tmp_path, _FLOW_SHAPES["loop_over_list_of_tuples"].replace("has_type", "calls"),
        )
        result = find_producer_coherence_violations(
            root,
            constructor_names=frozenset({"Edge", "Edge.create"}),
            keyword_arg="edge_type",
            registry_names=frozenset({"calls"}),
        )
        assert result.strict_violations == ()

    def test_an_escaping_collection_stays_silent(self, tmp_path: Path) -> None:
        """A list handed to an unknown function may gain values this walk
        cannot see: the site is NOT enumerated (silent by default), rather
        than reported with a set that might be incomplete."""
        root = self._tree(
            tmp_path,
            "def emit(names):\n"
            '    out = [("n", "has_type")]\n'
            "    fill(out)\n"
            "    for n, edge_type in out:\n"
            '        Edge.create(src="a", dst="b", edge_type=edge_type, line=1, '
            'evidence_type="ast_call_direct", origin="t", origin_run_id="t")\n',
        )
        assert find_emitted_edge_types(root) == {}

    def test_an_fstring_over_a_parameter_expands_through_its_callers(
        self, tmp_path: Path,
    ) -> None:
        """js_ts.py's ``evidence_type=f"ast_{edge_type}"`` inside a helper
        whose ``edge_type`` arrives through a splatted tuple."""
        root = self._tree(
            tmp_path,
            "def _pick(c):\n"
            "    if c:\n"
            '        return c, "extends"\n'
            '    return c, "mixes"\n'
            "def _edge(s, t, edge_type):\n"
            '    return Edge.create(src="a", dst="b", edge_type="calls", line=1, '
            'evidence_type=f"ast_{edge_type}", origin="t", origin_run_id="t")\n'
            "def emit(s, c):\n"
            "    picked = _pick(c)\n"
            "    return _edge(s, *picked)\n",
        )
        assert sorted(find_emitted_evidence_types(root)) == ["ast_extends", "ast_mixes"]
        advisory_mode = find_producer_coherence_violations(
            root,
            constructor_names=frozenset({"Edge", "Edge.create"}),
            keyword_arg="evidence_type",
            registry_names=frozenset({"ast_extends"}),
            fstring_mode="advisory",
        )
        assert advisory_mode.strict_violations == ()


class TestScanFileEmits:
    """The per-file core the depends_on producer-set gate shares (WI-nakur)."""

    def test_values_and_unresolved_sites_are_both_reported(self, tmp_path: Path) -> None:
        from hypergumbo_core.producer_coherence import scan_file_emits

        path = tmp_path / "m.py"
        _write(
            path,
            "def emit(edge):\n"
            '    Edge.create(src="a", dst="b", edge_type="calls", line=1)\n'
            '    Edge.create(src="a", dst="b", edge_type=edge.edge_type, line=2)\n'
            "    def _h(t):\n"
            '        Edge.create(src="a", dst="b", edge_type=t, line=3)\n'
            '    _h("imports")\n'
            '    _h(other())\n',
        )
        emits = scan_file_emits(
            path,
            constructor_names=frozenset({"Edge", "Edge.create"}),
            keyword_arg="edge_type",
            descend_helpers=True,
        )
        assert emits.values == {"calls": (2,), "imports": (6,)}
        assert sorted(source for _line, source in emits.unresolved) == [
            "edge.edge_type", "other()", "t",
        ]

    def test_without_helper_descent_only_direct_sites_count(self, tmp_path: Path) -> None:
        from hypergumbo_core.producer_coherence import scan_file_emits

        path = tmp_path / "m.py"
        _write(
            path,
            "def _h(t):\n"
            '    Edge.create(src="a", dst="b", edge_type=t, line=1)\n'
            '_h(x)\n',
        )
        emits = scan_file_emits(
            path,
            constructor_names=frozenset({"Edge", "Edge.create"}),
            keyword_arg="edge_type",
        )
        assert emits.values == {}
        assert [source for _line, source in emits.unresolved] == ["t"]
