# SPDX-License-Identifier: AGPL-3.0-or-later
"""ADR-0023 section 3 with the scip-typescript backend ON, in CI, with no binary.

CI does not install scip-typescript, so the backend-on coherence of a survey
is checked on a RECORDING (ADR-0057 section 12): ``corpus_project`` is the
schema-coverage corpus's ``typescript/main.ts`` (a class implementing an
interface and its method) indexed by the real scip-typescript 0.4.0. The
survey is the real one, in process, with the backend switched on by its
environment variable; the two things that would need the binary are stood
in for at their module seams: the availability probe answers yes, and
``index_projects`` returns the recorded bytes. Everything after the index
(translation, merge pass, linkers, finalize) is the production path.
"""
# covers: packages/hypergumbo-lang-scip-typescript/src/hypergumbo_lang_scip_typescript/analyzer.py
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Callable, List

import pytest

import hypergumbo_core.scip_typescript_install as install
import hypergumbo_lang_scip_typescript.analyzer as analyzer
from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.runtime_coherence import (
    filter_by_allowlist,
    find_offenders,
    load_allowlist,
)
from hypergumbo_core.scip._generated import scip_pb2

from recorded_scip_typescript_0_4_0 import (
    corpus_project_index_bytes,
    corpus_project_root,
    heritage_project_index_bytes,
    heritage_project_root,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
ALLOWLIST = REPO_ROOT / "docs" / "edge-type-runtime-allowlist.yaml"


def _survey(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str,
    project: Callable[[], Path] = corpus_project_root,
    index_bytes: Callable[[], bytes] = corpus_project_index_bytes,
) -> dict[str, Any]:
    root = tmp_path / "project"
    shutil.copytree(project(), root, ignore=shutil.ignore_patterns("index.scip"))
    asked: List[Path] = []

    def recorded_index(repo_root: Path, projects: Any, **_kwargs: Any) -> bytes:
        asked.append(repo_root)
        return index_bytes()

    monkeypatch.setenv("HYPERGUMBO_SCIP_TYPESCRIPT", backend)
    monkeypatch.setattr(install, "is_scip_typescript_available", lambda **_: True)
    monkeypatch.setattr(analyzer, "index_projects", recorded_index)
    out = tmp_path / f"{backend}.json"
    run_behavior_map(
        repo_root=root, out_path=out, include_sketch_precomputed=False, progress=False,
    )
    behavior_map: dict[str, Any] = json.loads(out.read_text())
    behavior_map["_asked"] = asked
    return behavior_map


def _unadmitted(behavior_map: dict[str, Any]) -> list[Any]:
    remaining, _admitted = filter_by_allowlist(
        find_offenders(behavior_map), load_allowlist(ALLOWLIST),
    )
    return remaining


def test_the_backend_on_survey_has_no_unadmitted_offender(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    behavior_map = _survey(tmp_path, monkeypatch, "1")
    # Reach: the backend ran on the recording, and its edges are in the map.
    assert behavior_map["_asked"]
    by_id = {n["id"]: n for n in behavior_map["nodes"]}
    shapes = {
        (by_id[e["src"]]["name"], e["type"], by_id[e["dst"]]["name"], e.get("line"))
        for e in behavior_map["edges"] if e["src"] in by_id and e["dst"] in by_id
    }
    assert ("MyService.run", "overrides", "IService.run", 26) in shapes
    assert ("MyService", "implements", "IService", 23) in shapes
    assert not [s for s in shapes if s[0] == "MyService" and s[2] == "IService"
                and s[1] != "implements"]
    assert _unadmitted(behavior_map) == []


def test_the_control_the_backend_off_survey_runs_no_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Control: the same seams with the backend off index nothing and emit no
    ``overrides``; the partition check is clean there too."""
    behavior_map = _survey(tmp_path, monkeypatch, "0")
    assert behavior_map["_asked"] == []
    assert not [e for e in behavior_map["edges"] if e["type"] == "overrides"]
    assert _unadmitted(behavior_map) == []


def test_the_heritage_recording_is_coherent_with_an_overriding_method_that_calls_super(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``heritage_project``: ``MyService.run`` overrides ``Base.run`` and calls
    it (``super.run()``, line 32), and ``type_hierarchy`` dispatches from
    ``Base.run`` to it: the TypeScript method partition holds ``calls``,
    ``dispatches_to`` and ``overrides``, each a relationship of its own, and
    admitted (ADR-0023 section 3 amendment of 2026-12-05). A class extending a
    class and an interface extending one are ``extends`` only. A field's type
    (``inner: IService``, ``other: IBase``) is no reference of its class: no
    partition is left un-admitted."""
    behavior_map = _survey(tmp_path, monkeypatch, "1",
                           heritage_project_root, heritage_project_index_bytes)
    assert behavior_map["_asked"]
    by_id = {n["id"]: n for n in behavior_map["nodes"]}
    partition = {
        e["type"] for e in behavior_map["edges"]
        if e["src"] in by_id and e["dst"] in by_id
        and by_id[e["src"]]["kind"] == by_id[e["dst"]]["kind"] == "method"
        and by_id[e["src"]]["language"] == "typescript"
    }
    assert partition == {"calls", "dispatches_to", "overrides"}
    between = {
        (by_id[e["src"]]["name"], by_id[e["dst"]]["name"]): e["type"]
        for e in behavior_map["edges"] if e["src"] in by_id and e["dst"] in by_id
        and by_id[e["src"]]["name"] in {"MyService", "IDerived"}
        and by_id[e["dst"]]["name"] in {"Base", "IBase"}
    }
    # ``MyService`` -> ``IBase`` is the relationship the index states through
    # ``IDerived`` (no token names it), on the class's name line.
    assert between == {("MyService", "Base"): "extends", ("IDerived", "IBase"): "extends",
                       ("MyService", "IBase"): "implements"}
    # Reach: the recording holds the two fields, each typed by an interface,
    # and the index has the type token after each field's name.
    source = (heritage_project_root() / "src" / "main.ts").read_text().splitlines()
    assert "inner: IService | null" in source[27] and "other: IBase | null" in source[39]
    nodes = {(n["name"].rsplit(".", 1)[-1], n["span"]["start_line"])
             for n in behavior_map["nodes"] if n["language"] == "typescript"}
    assert {("inner", 28), ("other", 40)} <= nodes
    index = scip_pb2.Index()
    index.ParseFromString(heritage_project_index_bytes())
    occurrences = {(o.symbol.rsplit("/", 1)[-1], tuple(o.range), o.symbol_roles & 1,
                    len(o.enclosing_range)) for o in index.documents[0].occurrences}
    assert {("MyService#inner.", (27, 2, 7), 1, 0), ("IService#", (27, 9, 17), 0, 0),
            ("Tiny#other.", (39, 37, 42), 1, 0), ("IBase#", (39, 44, 49), 0, 0)} <= occurrences
    references = {
        (by_id[e["src"]]["name"], by_id[e["dst"]]["name"], e.get("line"))
        for e in behavior_map["edges"] if e["src"] in by_id and e["dst"] in by_id
        and e["type"] == "references" and by_id[e["dst"]]["kind"] == "interface"
    }
    # A field's type is no reference of its class: the index gives a field
    # no extent, so the token is in a member the index does not bound, and
    # it is credited to none. The control: a method naming the interface in
    # its body keeps that reference.
    assert ("MyService.run", "IService", 31) in references
    assert not [r for r in references if r[0] in {"MyService", "Tiny"}], references
    assert _unadmitted(behavior_map) == []
