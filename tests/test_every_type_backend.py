# SPDX-License-Identifier: AGPL-3.0-or-later
"""What every type-checker backend's package promises, over the indexes recorded from its tool.

Core describes each backend (``type_backends.TYPE_BACKENDS``) and the package
holds its code, so what both say must agree, and only a test that sees both can
check it. The recordings are found, not listed: a package without one fails.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/type_backends.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/backend_runner.py
# covers: docs/hypergumbo-self-catalog/install_backend_sources.yaml
# reads: packages/hypergumbo-lang-*/recorded/*/index.scip
from __future__ import annotations

import importlib
import importlib.machinery
import importlib.util
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, List, Tuple

import pytest
import yaml

from hypergumbo_core import safety_zones
from hypergumbo_core.analyze.base import AnalysisResult
from hypergumbo_core.analyze.registry import (
    MergeAnchor,
    SPAN_ROLE_TOKEN,
    ensure_discovered,
    get_analyzer,
    incumbent_first,
    merge_participants,
)
from hypergumbo_core.backend_runner import BackendArm, run_backend
from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.type_backends import TYPE_BACKENDS, TypeBackend

_PACKAGES = Path(__file__).resolve().parents[1] / "packages"
EACH = pytest.mark.parametrize("one", TYPE_BACKENDS, ids=lambda one: one.program)
_generated: Any = scip_pb2


def _recordings(one: TypeBackend) -> List[Path]:
    return sorted((_PACKAGES / f"hypergumbo-lang-{one.program}" / "recorded").glob("*/index.scip"))


RECORDED: List[Tuple[TypeBackend, Path]] = [(one, index) for one in TYPE_BACKENDS for index in _recordings(one)]
EACH_RECORDING = pytest.mark.parametrize(
    "one, index", RECORDED, ids=[f"{one.program}-{index.parent.name}" for one, index in RECORDED])


def _arm(one: TypeBackend) -> BackendArm:
    arm: BackendArm = importlib.import_module(f"{one.package}.analyzer").ARM
    return arm


def _sources(index: Path) -> Path:
    """The tree an index was made of: beside it, or in the folder ``crate``."""
    return index.parent / "crate" if (index.parent / "crate").is_dir() else index.parent


def _run(one: TypeBackend, index: Path) -> AnalysisResult:
    data = index.read_bytes()
    return run_backend(
        replace(_arm(one), index=lambda _root, _scratch, _log: data), _sources(index),
        gate=lambda _name, _root: True, log=lambda _message: None)


@EACH
def test_the_registration_says_what_the_description_says(one: TypeBackend) -> None:
    ensure_discovered()
    registered = get_analyzer(one.name)
    assert registered is not None and _arm(one).name == one.name
    assert tuple(registered.languages) == one.languages
    assert registered.executes_analysed_code is (one.runs_code is not None)
    assert registered.starts_programs_in_project is one.starts_programs_in_project
    assert (registered.backend, registered.emits_origin) == ("scip", "scip")
    assert isinstance(registered.merge, MergeAnchor) and registered.merge.span_role == SPAN_ROLE_TOKEN


@EACH
def test_it_adds_to_the_built_in_analyzers_it_is_described_beside(one: TypeBackend) -> None:
    ensure_discovered()
    beside = set()
    for language in one.languages:
        first, *others = [analyzer.name for analyzer in incumbent_first(merge_participants(language))]
        assert others == [one.name]
        beside.add(first)
    assert beside == set(one.beside)


@EACH
def test_its_launch_is_a_wrapper_of_its_own(one: TypeBackend) -> None:
    """What a launch may touch is a claim of its own, so no two backends share one."""
    assert callable(getattr(safety_zones, f"backend_index_{one.name}"))


@pytest.mark.parametrize("script, table", [("check-installed-backends", "SAMPLES"), ("check-allowlist-commands", "BACKENDS")])
def test_the_scripts_that_try_each_backend_try_them_all(script: str, table: str) -> None:
    path = str(_PACKAGES.parent / "scripts" / script)
    loader = importlib.machinery.SourceFileLoader(f"script_{table.lower()}", path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    loaded = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = loaded  # a dataclass looks its own module up
    try:
        loader.exec_module(loaded)
    finally:
        del sys.modules[loader.name]
    assert set(getattr(loaded, table)) == {one.program for one in TYPE_BACKENDS}


def test_the_self_claims_start_at_every_installer() -> None:
    """``install-backend`` calls the installer a description holds, and no
    analysis of the text follows that call. So the claims on what installing
    writes start at each installer too; one left out would hold by being unseen."""
    catalogue = _PACKAGES.parent / "docs" / "hypergumbo-self-catalog" / "install_backend_sources.yaml"
    rows = yaml.safe_load(catalogue.read_text(encoding="utf-8"))["sources"]["python"]
    named = {(row["module"], name) for row in rows for name in row["functions"]}
    command = ("hypergumbo_core.commands.backends", "cmd_install_backend")
    assert named == {command} | {(one.install.__module__, one.install.__name__) for one in TYPE_BACKENDS}


@EACH
def test_an_index_of_its_tool_is_recorded(one: TypeBackend) -> None:
    assert _recordings(one)


@EACH
def test_the_places_it_gives_are_the_described_ones(one: TypeBackend) -> None:
    given = [bool(_run(one, index).site_references) for index in _recordings(one)]
    assert any(given) is one.gives_sites


@EACH_RECORDING
def test_its_recorded_index_is_its_tool_s_and_counts_as_described(one: TypeBackend, index: Path) -> None:
    parsed = _generated.Index()
    parsed.ParseFromString(index.read_bytes())
    assert parsed.metadata.tool_info.name == one.program
    unstated = {document.position_encoding == 0 for document in parsed.documents}
    assert unstated == {one.counts_utf16}


@EACH_RECORDING
def test_its_recorded_index_becomes_records_that_hold_together(one: TypeBackend, index: Path) -> None:
    result = _run(one, index)
    assert not result.skipped and result.run is not None and result.run.pass_id == one.name
    assert result.symbols
    assert {symbol.language for symbol in result.symbols} <= set(one.languages)
    ids = [symbol.id for symbol in result.symbols]
    assert len(ids) == len(set(ids))
    records = [*result.symbols, *result.edges]
    assert {record.origin_run_id for record in records} == {result.run.execution_id}
    assert all(record.origin in ("scip", ["scip"]) for record in records)
    known = set(ids)
    for edge in result.edges:
        # A caller is the index's own, or the file the call is in; a callee may be outside.
        assert edge.src in known or edge.src.endswith(":file"), edge.src
        assert 0.0 <= edge.confidence <= 1.0
    for symbol in result.symbols:
        assert not Path(symbol.path).is_absolute() and ".." not in Path(symbol.path).parts
        assert 1 <= symbol.span.start_line <= symbol.span.end_line
