# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for ``scripts/measure-arms``: the before/after instrument for analyzer changes.

Each comparison test builds a small pair of behavior maps by hand, in the
schema of real survey output (``lang:path:span:name:kind`` node ids, ``calls``
edges with ``is_resolved``, ``meta.call_lines`` on a merged edge,
``external_symbol`` stand-ins behind unresolved stubs), so the expected count
is known without trusting the instrument. Each test first asserts that the
case reached the code it is about (the planted site is in the arm), then the
count; the mutation controls are tests that break one rule on purpose
(monkeypatched) and watch the self-checks refuse to write a row.

``covered`` is tested on a scratch git repository; the import verification on
stand-in packages and a ``PYTHONPATH`` that leaves one outside the checkout.
The one real survey of a fixture is ``tests/test_measure_arms_survey.py``: it
needs the installed packages.
"""
# covers: scripts/measure-arms
from __future__ import annotations

import gzip
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "measure-arms"


def _load() -> ModuleType:
    loader = importlib.machinery.SourceFileLoader("measure_arms", str(SCRIPT))
    spec = importlib.util.spec_from_loader("measure_arms", loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["measure_arms"] = mod  # @dataclass resolves annotations through it
    loader.exec_module(mod)
    return mod


ma = _load()

SHA_C = "c" * 40
SHA_B = "b" * 40


# ------------------------------------------------------------ map builders ---

def nid(name: str, kind: str = "method", lang: str = "swift", path: str = "A.swift",
        span: str = "1-2") -> str:
    return f"{lang}:{path}:{span}:{name}:{kind}"


def node(i: str) -> dict[str, Any]:
    lang, path, span, name, kind = i.split(":")
    start, end = (int(x) for x in span.split("-"))
    return {"id": i, "language": lang, "path": path, "name": name, "kind": kind,
            "span": {"start_line": start, "end_line": end}}


def edge(src: str, dst: str, line: int, etype: str = "calls", resolved: bool = True,
         **meta: Any) -> dict[str, Any]:
    return {"src": src, "dst": dst, "line": line, "type": etype, "is_resolved": resolved,
            "meta": meta}


def write_map(path: Path, nodes: list[str], edges: list[dict[str, Any]], gz: bool = True) -> Path:
    data = json.dumps({"nodes": [node(i) if isinstance(i, str) else i for i in nodes],
                       "edges": edges}).encode()
    path.write_bytes(gzip.compress(data) if gz else data)
    return path


def make_arm(d: Path, maps: dict[str, tuple[list[str], list[dict[str, Any]]]], *,
             commit: str = SHA_C, flags: list[str] | None = None, tree_commit: str | None = "a" * 40,
             tree_path: str = "/repo", dirty: bool = False, lang: str = "swift",
             trees_sha: str = "t" * 64, gz: bool = True, foreign: list[str] | None = None,
             backend: str | None = None, python: str | None = "3.12.3",
             grammars: dict[str, str] | None = None,
             grammar_digests: dict[str, str] | None = None) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    trees = {}
    for tree, (nodes, edges) in maps.items():
        write_map(d / (f"{tree}.json.gz" if gz else f"{tree}.json"), nodes, edges, gz=gz)
        trees[tree] = {"language": lang, "path": tree_path, "tree_commit": tree_commit,
                       "commit": commit, "dirty": dirty, "flags": flags or list(ma.SURVEY_FLAGS),
                       "backend": backend or ma.BACKEND, "analyzer_identity": "i" * 16,
                       "foreign_modules": foreign or [], "python_version": python,
                       "grammars": {"tree-sitter-swift": "0.7.1"} if grammars is None else grammars,
                       "grammar_digests": ({"tree-sitter-swift": "d" * 16} if grammar_digests is None
                                           else grammar_digests),
                       "trees_sha256": trees_sha, "map": f"{tree}.json.gz"}
    (d / ma.MANIFEST).write_text(json.dumps({
        "flags": flags or list(ma.SURVEY_FLAGS), "backend": ma.BACKEND, "trees": trees,
        "trees_sha256": trees_sha}))
    return d


def rows(arm: Path) -> list[dict[str, str]]:
    return ma.read_rows(arm / ma.MEASURED)


S = nid("Caller.run")
D1, D2, D3, D4, D5 = (nid(f"T{i}.m{i}", path="T.swift", span=f"{10 * i}-{10 * i + 5}")
                      for i in range(1, 6))
EXT = nid("m1", kind="external_symbol", path="external", span="0-0")
NODES = [S, D1, D2, D3, D4, D5, EXT]


def _compare(tmp_path: Path, base: list[dict[str, Any]], new: list[dict[str, Any]],
             base_nodes: list[str] = NODES, new_nodes: list[str] = NODES,
             **kw: Any) -> dict[str, str]:
    b = make_arm(tmp_path / "base", {"t": (base_nodes, base)})
    n = make_arm(tmp_path / "new", {"t": (new_nodes, new)})
    assert ma.run_compare(b, n, **kw) == 0
    (row,) = rows(n)
    return row


# ---------------------------------------------------------------- compare ---

def test_identity_moves_nothing(tmp_path: Path) -> None:
    es = [edge(S, D1, 10), edge(S, D2, 20, call_lines=[20, 21])]
    row = _compare(tmp_path, es, es)
    assert row["calls_before"] == row["calls_after"] == "3"  # reach: three sites counted
    assert (row["gained"], row["lost"], row["repointed"]) == ("0", "0", "0")
    assert row["state"] == "clean" and row["commit"] == SHA_C


def test_one_gained_one_lost_one_repointed(tmp_path: Path) -> None:
    base = [edge(S, D1, 10), edge(S, D2, 20), edge(S, D3, 30)]
    new = [edge(S, D1, 10), edge(S, D4, 30), edge(S, D5, 40)]
    row = _compare(tmp_path, base, new)
    assert (row["calls_before"], row["calls_after"]) == ("3", "3")
    assert row["gained"] == "1"      # D5 at 40
    assert row["lost"] == "1"        # D2 at 20
    assert row["repointed"] == "1"   # 30: D3 -> D4, once, not a loss plus a gain
    lists = tmp_path / "new" / "compare_base" / "t"
    assert json.loads((lists / "repointed.jsonl").read_text()) == [S, 30, D3, D4]


def test_a_repoint_to_another_name_is_one_repoint(tmp_path: Path) -> None:
    """The short-name rule of the hand-made comparers missed this: a type and its constructor."""
    ty = nid("Box", kind="struct", span="5-9")
    ctor = nid("Box.init", kind="constructor", span="6-7")
    row = _compare(tmp_path, [edge(S, ty, 12)], [edge(S, ctor, 12)], NODES + [ty, ctor],
                   NODES + [ty, ctor])
    assert (row["gained"], row["lost"], row["repointed"]) == ("0", "0", "1")


def test_a_merged_edge_losing_one_call_line_loses_one_site(tmp_path: Path) -> None:
    base = [edge(S, D1, 10, call_lines=[10, 20, 30])]
    new = [edge(S, D1, 10, call_lines=[10, 30])]
    row = _compare(tmp_path, base, new)
    assert (row["calls_pairs_before"], row["calls_pairs_after"]) == ("1", "1")  # the pair is kept
    assert (row["calls_before"], row["calls_after"], row["lost"]) == ("3", "2", "1")
    assert (row["lost_pair_kept"], row["gained_pair_existed"]) == ("1", "0")


def test_an_edge_stands_for_every_site_of_the_stub_it_supersedes(tmp_path: Path) -> None:
    """A linker binds a merged stub with ONE edge carrying the stub's first line."""
    def arm(edge_id: str, first: int) -> list[dict[str, Any]]:
        stub = edge(S, EXT, first, resolved=False, call_lines=[10, 20, 30], superseded_by=edge_id)
        other = edge(S, EXT, 40, etype="instantiates", resolved=False, superseded_by=edge_id)
        return [stub, other, dict(edge(S, D1, first), id=edge_id)]
    row = _compare(tmp_path, arm("edge:a", 10), arm("edge:b", 20))
    # reach: the stub's three sites, and the other stub's one site whatever its type
    assert (row["before"], row["after"]) == ("4", "4")
    assert (row["gained"], row["lost"]) == ("0", "0")   # its first line moved, no site did
    # a site takes the type of the edge that answers it
    assert (row["calls_before"], row["calls_pairs_before"], row["instantiates_before"]) == ("4", "1", "0")
    lone = [dict(edge(S, D1, 10), id="edge:c"),
            edge(S, EXT, 10, resolved=False, call_lines=[10, 20], superseded_by="edge:elsewhere")]
    units, _, _, _ = ma.resolved_units(ma.Arm.of({"nodes": [node(i) for i in NODES], "edges": lone}),
                                    "swift")
    assert set(units) == {(S, 10, D1)}  # control: a stub superseded by another edge adds nothing
    varied = [dict(edge(S, D1, 10), id="edge:v"),
              edge(S, EXT, 10, resolved=False, call_lines=[10, 20], superseded_by="edge:v",
                   qualifier_values=["WithCache", "WithoutCache"])]
    units, _, _, _ = ma.resolved_units(ma.Arm.of({"nodes": [node(i) for i in NODES], "edges": varied}),
                                    "swift")
    assert set(units) == {(S, 10, D1)}  # sites that differ are not all answered by one edge


def test_a_per_site_fact_not_about_the_receiver_keeps_the_stub_expanded(tmp_path: Path) -> None:
    """Review M6 (`values_flip`): the after stub only gained `arguments_values`."""
    def arm(**extra: Any) -> list[dict[str, Any]]:
        return [edge(S, EXT, 10, resolved=False, call_lines=[10, 20, 30], superseded_by="edge:e",
                     **extra), dict(edge(S, D1, 10), id="edge:e")]
    row = _compare(tmp_path, arm(), arm(arguments_values=[[{"type": "int"}], [{"type": "string"}]],
                                        argument_count_values=[1, 2]))
    assert (row["before"], row["after"], row["lost"]) == ("3", "3", "0")
    varied = _compare(tmp_path / "v", arm(), arm(receiver_type_hint_values=["A", "B"]))
    assert (varied["after"], varied["lost"]) == ("1", "2")  # control: a receiver fact does stop it
    assert not ma.receiver_varies_by_site({"qualifier_values": "not a list"})
    assert not ma.receiver_varies_by_site(None)


def test_another_callers_stub_is_not_expanded_into_the_edge(tmp_path: Path) -> None:
    """Review L6 (`stub_other_src`): Other.go's lines counted as sites of Caller.run."""
    other = nid("Other.go", span="200-300")
    base = [dict(edge(S, D1, 10), id="edge:e")]
    new = base + [edge(other, EXT, 250, resolved=False, call_lines=[250, 260], superseded_by="edge:e")]
    row = _compare(tmp_path, base, new, NODES + [other], NODES + [other])
    assert (row["after"], row["gained"]) == ("1", "0")


def test_is_resolved_absent_and_empty_call_lines_read_as_the_product_reads_them(tmp_path: Path) -> None:
    """Review L5: `is_resolved` absent is resolved (ir.py Edge.from_dict); `call_lines: []` is no site."""
    absent = edge(S, D1, 10)
    del absent["is_resolved"]
    row = _compare(tmp_path, [edge(S, D1, 10)], [absent])
    assert (row["after"], row["lost"]) == ("1", "0")
    row = _compare(tmp_path / "e", [], [edge(S, D1, 10, call_lines=[])])
    assert (row["after"], row["gained"]) == ("0", "0")
    assert ma.edge_lines(edge(S, D1, 10, call_lines=[3, "x", 4])) == [3, 4]
    assert ma.is_resolved({}) and not ma.is_resolved({"is_resolved": False})


def test_the_receiver_fact_keys_are_the_products() -> None:
    """The script imports nothing from the product; its copy must not drift."""
    import ast
    ir = REPO_ROOT / "packages" / "hypergumbo-core" / "src" / "hypergumbo_core" / "ir.py"
    tree = ast.parse(ir.read_text())
    (value,) = [n.value for n in ast.walk(tree) if isinstance(n, ast.AnnAssign)
                and getattr(n.target, "id", None) == "RECEIVER_FACT_KEYS"]
    assert ma.RECEIVER_FACT_KEYS == ast.literal_eval(value)


def test_resolved_by_values_is_read_beside_resolved_by(tmp_path: Path) -> None:
    base = [edge(S, D1, 10)]
    new = [edge(S, D1, 10), edge(S, D2, 20, call_lines=[20, 25],
                                 resolved_by_values=["own_type", "receiver_origin"])]
    row = _compare(tmp_path, base, new)
    assert row["gained"] == "2"
    summary = json.loads((tmp_path / "new" / "compare_base" / "t" / "summary.json").read_text())
    assert summary["within_kept_pairs"] == {"lost_pair_kept": 0, "gained_pair_existed": 0}
    samples = (tmp_path / "new" / "compare_base" / "t" / "samples.txt").read_text()
    assert "[own_type|receiver_origin]" in samples
    one = edge(S, D1, 10, resolved_by="own_type")
    assert ma.resolved_by(one) == "own_type" and ma.resolved_by(edge(S, D1, 1)) == "-"


def test_a_renamed_id_is_a_rename_and_its_edges_match_through_it(tmp_path: Path) -> None:
    moved_d1 = nid("T1.m1", path="T.swift", span="11-16")  # same file, name and kind; another span
    moved_s = nid("Caller.run", span="2-3")
    new_nodes = [moved_s, moved_d1, D2, D3, D4, D5, EXT]
    base = [edge(S, D1, 10), edge(S, D2, 20)]
    new = [edge(moved_s, moved_d1, 10), edge(moved_s, D2, 20)]
    row = _compare(tmp_path, base, new, NODES, new_nodes)
    assert row["ids_renamed"] == "2"
    assert (row["ids_gone"], row["ids_new"]) == ("0", "0")
    # the caller is matched through its rename; the destination is not: one re-point, flagged
    assert (row["gained"], row["lost"], row["repointed"], row["repointed_renamed"]) == ("0", "0", "1", "1")
    assert row["repointed_other_name"] == "0"
    summary = json.loads((tmp_path / "new" / "compare_base" / "t" / "summary.json").read_text())
    assert summary["renamed"] == {S: moved_s, D1: moved_d1}


F_OUTER = nid("T.f", path="T.swift", span="30-50")
F_INNER = nid("T.f", path="T.swift", span="40-44")


@pytest.mark.parametrize("etype", ["calls", "instantiates"])
def test_a_destination_matched_by_a_rename_is_still_a_repoint(tmp_path: Path, etype: str) -> None:
    """Review 2 L8 (`r1_overlap_rename_hides_repoint`, `r2_..._plus_retype`): the base
    resolves to the enclosing T.f, the after arm to a nested T.f; the overlap rename
    read 0/0/0, and with a re-type, `retyped 1`."""
    row = _compare(tmp_path, [edge(S, F_OUTER, 60)], [edge(S, F_INNER, 60, etype=etype)],
                   NODES + [F_OUTER], NODES + [F_INNER])
    assert row["ids_renamed"] == "1"  # reach: the rename rule matched the two ids
    assert (row["repointed"], row["repointed_renamed"], row["retyped"]) == ("1", "1", "0")
    assert row["repointed_retyped"] == ("0" if etype == "calls" else "1")


T_F = nid("T.f", path="T.swift", span="30-32")
T_F_NEW_NAME = nid("T.new X.f", path="T.swift", span="30-32")  # the same place and kind, another name
T_F_WIDER = nid("T.f", path="T.swift", span="30-33")  # an overlap match only
U_G = nid("U.g", path="U.swift", span="5-9")


def test_a_destination_renamed_in_place_is_kept_counted_and_listed_apart(tmp_path: Path) -> None:
    """Review 3 M1 (scala_cats' 98): the same path, span and kind under another name is
    one declaration. It compares as kept, is counted and listed apart, and is in no
    sample and no packet."""
    pk, keys = tmp_path / "pk", tmp_path / "keys"
    row = _compare(tmp_path, [edge(S, T_F, 10)], [edge(S, T_F_NEW_NAME, 10)],
                   NODES + [T_F], NODES + [T_F_NEW_NAME], packet=pk, key_dir=keys)
    assert (row["gained"], row["lost"], row["repointed"], row["repointed_renamed"]) == ("0", "0", "0", "0")
    assert row["dst_renamed_in_place"] == "1"
    out = tmp_path / "new" / "compare_base" / "t"
    assert [json.loads(x) for x in (out / "dst_renamed_in_place.jsonl").read_text().splitlines()] == [
        [S, 10, T_F, T_F_NEW_NAME]]
    assert (out / "samples.txt").read_text() == ""
    assert (pk / "packet_arms.jsonl").read_text() == ""
    assert (row["pairs_before"], row["pairs_after"]) == ("1", "1")


@pytest.mark.parametrize("twin_in", ["base", "after"])
def test_a_place_held_twice_is_not_a_rename_in_place(tmp_path: Path, twin_in: str) -> None:
    """Exactly one node at that place and kind in each arm, or it stays a re-point."""
    twin = nid("T.g", path="T.swift", span="30-32")
    row = _compare(tmp_path, [edge(S, T_F, 10)], [edge(S, T_F_NEW_NAME, 10)],
                   NODES + [T_F] + ([twin] if twin_in == "base" else []),
                   NODES + [T_F_NEW_NAME] + ([twin] if twin_in == "after" else []))
    assert (row["repointed"], row["dst_renamed_in_place"]) == ("1", "0")


def test_a_retyped_site_of_a_destination_renamed_in_place_is_in_no_sample(tmp_path: Path) -> None:
    row = _compare(tmp_path, [edge(S, T_F, 10)], [edge(S, T_F_NEW_NAME, 10, etype="instantiates")],
                   NODES + [T_F], NODES + [T_F_NEW_NAME])
    assert (row["retyped"], row["dst_renamed_in_place"]) == ("1", "1")
    assert (tmp_path / "new" / "compare_base" / "t" / "samples.txt").read_text() == ""


def test_an_overlap_rename_at_a_site_with_another_change_is_annotated_on_both_units(
        tmp_path: Path) -> None:
    """Review 3 M1 (`b1_renamed_dst_plus_extra`): T.f 30-32 -> T.f 30-33 plus a new U.g at
    the same line read gained 2, lost 1 with nothing beside them. The counts stand; both
    ends of the rename carry the annotation, in the row and in the lists."""
    row = _compare(tmp_path, [edge(S, T_F, 10)], [edge(S, T_F_WIDER, 10), edge(S, U_G, 10)],
                   NODES + [T_F], NODES + [T_F_WIDER, U_G])
    assert (row["gained"], row["lost"], row["repointed"]) == ("2", "1", "0")
    assert (row["lost_dst_renamed_here"], row["gained_dst_renamed_here"]) == ("1", "1")
    out = tmp_path / "new" / "compare_base" / "t"
    lost = [json.loads(x) for x in (out / "lost.jsonl").read_text().splitlines()]
    gained = [json.loads(x) for x in (out / "gained.jsonl").read_text().splitlines()]
    assert lost == [[S, 10, T_F, "lost_one_dst", "dst_renamed_here"]]
    assert sorted(gained) == sorted([[S, 10, T_F_WIDER, "gained_extra_dst", "dst_renamed_here"],
                                     [S, 10, U_G, "gained_extra_dst"]])


def test_an_overlap_rename_alone_is_still_a_flagged_repoint(tmp_path: Path) -> None:
    row = _compare(tmp_path, [edge(S, T_F, 10)], [edge(S, T_F_WIDER, 10)],
                   NODES + [T_F], NODES + [T_F_WIDER])
    assert (row["repointed"], row["repointed_renamed"], row["dst_renamed_in_place"]) == ("1", "1", "0")


def test_a_declaration_whose_name_changed_in_place_is_a_rename() -> None:
    """Scala names an anonymous instance's member under the instance: same span, new name."""
    old = nid("Show.contramap", path="S.scala", span="83-83", lang="scala")
    new = nid("Show.new Contravariant.contramap", path="S.scala", span="83-83", lang="scala")
    fn = nid("helper", kind="function", path="S.scala", span="90-91", lang="scala")
    meth = nid("Show.new X.helper", kind="method", path="S.scala", span="90-91", lang="scala")
    base = ma.Arm.of({"nodes": [node(old), node(fn)], "edges": []})
    after = ma.Arm.of({"nodes": [node(new), node(meth)], "edges": []})
    assert ma.find_renames(base, after) == {old: new}  # the kind change is not a rename


def test_an_ambiguous_rename_is_not_guessed() -> None:
    a1, a2 = nid("T.f", span="1-2"), nid("T.f", span="3-4")
    b1, b2 = nid("T.f", span="5-6"), nid("T.f", span="7-8")
    base = ma.Arm.of({"nodes": [node(a1), node(a2)], "edges": []})
    new = ma.Arm.of({"nodes": [node(b1), node(b2)], "edges": []})
    assert ma.find_renames(base, new) == {}
    d = ma.compare_arms(base, new, "swift")
    assert d.ids_gone == {("swift", "method"): 2} and d.ids_new == {("swift", "method"): 2}


def test_a_dropped_overload_and_a_new_one_are_a_repoint_not_a_rename(tmp_path: Path) -> None:
    """Review M9 (`false_rename`): one name in one file, two declarations far apart."""
    old, found = nid("T.f", path="T.swift", span="30-32"), nid("T.f", path="T.swift", span="40-44")
    row = _compare(tmp_path, [edge(S, old, 50)], [edge(S, found, 50)], NODES + [old], NODES + [found])
    assert (row["ids_renamed"], row["ids_gone"], row["ids_new"]) == ("0", "1", "1")
    assert (row["repointed"], row["gained"], row["lost"]) == ("1", "0", "0")
    near = nid("T.f", path="T.swift", span="31-33")  # control: an overlapping span is a rename
    b = ma.Arm.of({"nodes": [node(old)], "edges": []})
    assert ma.find_renames(b, ma.Arm.of({"nodes": [node(near)], "edges": []})) == {old: near}


def test_a_rename_key_must_be_held_by_one_node_in_each_arm() -> None:
    """Not one UNMATCHED node: one node. An overload that stays keeps the key shared."""
    old, stays = nid("T.f", span="30-32"), nid("T.f", span="50-52")
    near = nid("T.f", span="31-33")
    base = ma.Arm.of({"nodes": [node(old), node(stays)], "edges": []})
    new = ma.Arm.of({"nodes": [node(near), node(stays)], "edges": []})
    assert ma.find_renames(base, new) == {}
    # the second rule likewise: one node at that place in each arm
    a = nid("X.f", path="S.scala", span="7-7", lang="scala")
    a2 = nid("X.f", kind="function", path="S.scala", span="7-7", lang="scala")
    b1 = nid("Y.f", path="S.scala", span="7-7", lang="scala")
    b2 = nid("new Y.f", path="S.scala", span="7-7", lang="scala")
    two = ma.Arm.of({"nodes": [node(b1), node(b2)], "edges": []})
    assert ma.find_renames(ma.Arm.of({"nodes": [node(a)], "edges": []}), two) == {}
    one = ma.Arm.of({"nodes": [node(b1), node(a2)], "edges": []})
    assert ma.find_renames(ma.Arm.of({"nodes": [node(a)], "edges": []}), one) == {a: b1}
    assert not ma._spans_overlap({"span": {}}, {"span": {"start_line": 1, "end_line": 2}})


def test_external_unresolved_and_superseded_edges_are_left_out(tmp_path: Path) -> None:
    left_out = [edge(S, EXT, 40, resolved=False),           # an unresolved stub
                edge(S, EXT, 41),                             # resolved yet at a stand-in
                edge(S, D3, 42, resolved=False),              # a stub, whatever its dst
                edge(S, D4, 43, superseded_by="edge:x"),      # superseded
                edge(S, "swift:gone:1-2:x:method", 44)]       # dst not in the map
    base = [edge(S, D1, 10)]
    row = _compare(tmp_path, base, base + left_out)
    assert row["calls_before"] == "1"
    assert (row["calls_after"], row["gained"]) == ("1", "0")


def test_another_languages_edges_are_left_out(tmp_path: Path) -> None:
    k = nid("Main.run", lang="kotlin", path="M.kt")
    no_node = "javascript:x.js:1-2:f:function"
    base = [edge(S, D1, 10)]
    new = base + [edge(k, D2, 5), edge(no_node, D2, 6)]
    row = _compare(tmp_path, base, new, NODES + [k], NODES + [k])
    assert (row["calls_after"], row["gained"]) == ("1", "0")
    kotlin = ma.compare_arms(ma.Arm.of({"nodes": [node(i) for i in NODES + [k]], "edges": base}),
                             ma.Arm.of({"nodes": [node(i) for i in NODES + [k]], "edges": new}),
                             "kotlin")
    assert kotlin.after == 1  # control: the kotlin caller is counted for kotlin


def test_instantiates_is_counted_apart(tmp_path: Path) -> None:
    base = [edge(S, D1, 10)]
    new = [edge(S, D1, 10), edge(S, D2, 11, etype="instantiates")]
    row = _compare(tmp_path, base, new)
    assert row["gained"] == "1"
    assert (row["calls_before"], row["calls_after"]) == ("1", "1")
    assert (row["instantiates_before"], row["instantiates_after"]) == ("0", "1")


BOX = nid("Box", kind="class", path="B.swift", span="5-9")
BOX_INIT = nid("Box.init", kind="constructor", path="B.swift", span="6-7")


def test_a_retyped_edge_is_retyped_not_lost_and_gained(tmp_path: Path) -> None:
    """Review case `retype`: calls -> instantiates at one site, one destination."""
    row = _compare(tmp_path, [edge(S, BOX, 10)], [edge(S, BOX, 10, etype="instantiates")],
                   NODES + [BOX], NODES + [BOX])
    assert (row["before"], row["after"]) == ("1", "1")  # reach: the site is in both arms
    assert (row["gained"], row["lost"], row["repointed"], row["retyped"]) == ("0", "0", "0", "1")
    assert (row["calls_before"], row["calls_after"]) == ("1", "0")  # the per-type shift stays shown
    assert (row["instantiates_before"], row["instantiates_after"]) == ("0", "1")
    out = tmp_path / "new" / "compare_base" / "t"
    assert json.loads((out / "retyped.jsonl").read_text()) == [S, 10, BOX, "calls", "instantiates"]
    (line,) = (out / "samples.txt").read_text().splitlines()
    assert line.startswith("retyped calls->instantiates  A.swift:10 ")


@pytest.mark.parametrize("stub_type", ["calls", "instantiates"])
def test_a_stub_answered_by_an_edge_of_another_type_keeps_its_sites(tmp_path: Path,
                                                                    stub_type: str) -> None:
    """Review cases `retype_stub` (the stub stays `calls`) and `retype_both`."""
    def arm(etype: str, st: str) -> list[dict[str, Any]]:
        stub = edge(S, EXT, 10, etype=st, resolved=False, call_lines=[10, 20, 30],
                    superseded_by="edge:e")
        return [stub, dict(edge(S, BOX, 10, etype=etype), id="edge:e")]
    row = _compare(tmp_path, arm("calls", "calls"), arm("instantiates", stub_type),
                   NODES + [BOX], NODES + [BOX])
    assert (row["before"], row["after"]) == ("3", "3")
    assert (row["gained"], row["lost"], row["repointed"], row["retyped"]) == ("0", "0", "0", "3")


def test_a_retype_to_another_destination_is_one_repoint(tmp_path: Path) -> None:
    """A type re-pointed to the initializer the construction selects, re-typed on the way."""
    row = _compare(tmp_path, [edge(S, BOX, 12)],
                   [edge(S, BOX_INIT, 12, etype="instantiates")],
                   NODES + [BOX, BOX_INIT], NODES + [BOX, BOX_INIT])
    assert (row["gained"], row["lost"], row["retyped"]) == ("0", "0", "0")
    assert (row["repointed"], row["repointed_retyped"]) == ("1", "1")


WIDGET = nid("Widget", kind="struct", path="W.swift", span="1-30")
KINDS4 = ("gained_new_site", "gained_extra_dst", "lost_site", "lost_one_dst")


def test_a_second_destination_at_a_resolved_site_is_gained_extra_dst(tmp_path: Path) -> None:
    """Review 2 M1 (`b_type_to_inst_type_plus_init`, `f_b_plus_wrong_second_target`)."""
    nodes = NODES + [BOX, BOX_INIT, WIDGET]
    b = _compare(tmp_path, [edge(S, BOX, 10)],
                 [edge(S, BOX, 10, etype="instantiates"), edge(S, BOX_INIT, 10, etype="instantiates")],
                 nodes, nodes)
    assert (b["retyped"], b["gained"], b["gained_extra_dst"], b["gained_new_site"]) == ("1", "1", "1", "0")
    f = _compare(tmp_path / "f", [edge(S, BOX, 10)],
                 [edge(S, BOX, 10, etype="instantiates"), edge(S, BOX_INIT, 10, etype="instantiates"),
                  edge(S, WIDGET, 10, etype="instantiates")], nodes, nodes)
    assert (f["gained"], f["gained_extra_dst"], f["gained_new_site"]) == ("2", "2", "0")
    out = tmp_path / "f" / "new" / "compare_base" / "t"
    assert {tuple(json.loads(x))[2:] for x in (out / "gained.jsonl").read_text().splitlines()} == {
        (BOX_INIT, "gained_extra_dst"), (WIDGET, "gained_extra_dst")}
    samples = (out / "samples.txt").read_text()
    assert samples.count("gained_extra_dst instantiates  A.swift:10 ") == 2


def test_lost_says_whether_the_site_still_resolves(tmp_path: Path) -> None:
    base = [edge(S, D1, 10), edge(S, D2, 10), edge(S, D3, 20), edge(S, D4, 30)]
    new = [edge(S, D1, 10), edge(S, D5, 40)]
    row = _compare(tmp_path, base, new)
    assert tuple(row[k] for k in KINDS4) == ("1", "0", "2", "1")  # 40 new; 20, 30 gone; D2 at 10
    assert (row["gained"], row["lost"]) == ("1", "3")


def test_samples_are_stratified_over_the_four_kinds() -> None:
    assert ma.stratify({"a": 600, "b": 9, "c": 0, "d": 0}, 10) == {"a": 9, "b": 1, "c": 0, "d": 0}
    assert ma.stratify({"a": 3, "b": 2, "c": 0, "d": 1}, 10) == {"a": 3, "b": 2, "c": 0, "d": 1}
    assert ma.stratify({"a": 50, "b": 30, "c": 20, "d": 0}, 10) == {"a": 5, "b": 3, "c": 2, "d": 0}
    assert ma.stratify({"a": 5, "b": 5, "c": 5, "d": 5}, 2) == {"a": 1, "b": 1, "c": 0, "d": 0}
    # review 3 L4: under a budget smaller than the non-empty kinds, the RAREST get one each
    assert ma.stratify({"a": 5, "b": 9, "c": 1, "d": 3}, 2) == {"a": 0, "b": 0, "c": 1, "d": 1}
    assert sum(ma.stratify({"a": 7, "b": 13, "c": 1, "d": 2}, 10).values()) == 10


def test_a_few_new_sites_are_read_beside_many_extra_destinations(tmp_path: Path) -> None:
    """600 extra destinations must not crowd 9 new sites out of the sample or the packet."""
    base = [edge(S, D1, ln) for ln in range(100, 140)]
    new = base + [edge(S, D2, ln) for ln in range(100, 140)] + [edge(S, D3, 500), edge(S, D3, 501)]
    row = _compare(tmp_path, base, new, sample=3, packet=tmp_path / "pk", key_dir=tmp_path / "keys",
                   packet_name="x", plants=0)
    assert (row["gained_extra_dst"], row["gained_new_site"]) == ("40", "2")
    samples = (tmp_path / "new" / "compare_base" / "t" / "samples.txt").read_text().splitlines()
    assert len(samples) == 6 and sum(x.startswith("gained_new_site ") for x in samples) == 1
    key = json.loads((tmp_path / "keys" / "key_x.json").read_text())
    assert sorted(k["how"] for k in key.values()).count("gained_new_site") == 1


def test_a_site_reached_by_both_types_counts_once(tmp_path: Path) -> None:
    both = [edge(S, BOX, 10), edge(S, BOX, 10, etype="instantiates")]
    row = _compare(tmp_path, [edge(S, BOX, 10)], both, NODES + [BOX], NODES + [BOX])
    assert (row["before"], row["after"], row["retyped"]) == ("1", "1", "1")
    assert (row["calls_after"], row["instantiates_after"]) == ("1", "1")


STORE = nid("Store.send", path="Sources/Core/Store.swift", span="10-20")


def test_a_loss_and_a_gain_of_one_destination_stay_a_loss_and_a_gain(tmp_path: Path) -> None:
    """Review 2 H1 (`m1_loss_and_gain_same_dst`): the call at 10 lost its target, the
    other call at 20 gained the same one. Both are counted; the annotation says so."""
    base = [edge(S, STORE, 10), edge(S, EXT, 20, resolved=False), edge(S, D1, 50)]
    new = [edge(S, EXT, 10, resolved=False), edge(S, STORE, 20), edge(S, D1, 50)]
    row = _compare(tmp_path, base, new, NODES + [STORE], NODES + [STORE])
    assert (row["before"], row["after"]) == ("2", "2")
    assert (row["gained"], row["lost"], row["repointed"]) == ("1", "1", "0")
    assert (row["lost_dst_gained_elsewhere"], row["gained_dst_lost_elsewhere"]) == ("1", "1")
    assert "moved_lines" not in row
    out = tmp_path / "new" / "compare_base" / "t"
    assert not (out / "moved_lines.jsonl").exists()
    samples = (out / "samples.txt").read_text()
    assert "A.swift:10 " in samples and "A.swift:20 " in samples  # both sampled, to be read


def test_a_caller_whose_lines_all_shifted_is_lost_plus_gained_and_annotated(tmp_path: Path) -> None:
    """Review 1 M5 (`line_shift`): counted raw; the annotation is beside the count."""
    base = [edge(S, D1, 10), edge(S, D2, 20, call_lines=[20, 30])]
    new = [edge(S, D1, 11), edge(S, D2, 21, call_lines=[21, 31])]
    row = _compare(tmp_path, base, new)
    assert (row["gained"], row["lost"], row["repointed"]) == ("3", "3", "0")
    assert (row["lost_dst_gained_elsewhere"], row["gained_dst_lost_elsewhere"]) == ("3", "3")
    # control: a destination lost here and gained nowhere else is not annotated
    row = _compare(tmp_path / "c", [edge(S, D1, 10)], [edge(S, D2, 11)])
    assert (row["gained"], row["lost"], row["lost_dst_gained_elsewhere"]) == ("1", "1", "0")


def test_a_shift_over_adjacent_lines_reads_as_the_site_rule_gives(tmp_path: Path) -> None:
    """Review 2 M3 (`m2_shift_adjacent_lines`): each call one line lower onto its
    neighbour's line. Counted raw by the site rule, with the annotation beside it."""
    row = _compare(tmp_path, [edge(S, D1, 10), edge(S, D2, 11), edge(S, D3, 12)],
                   [edge(S, D1, 11), edge(S, D2, 12), edge(S, D3, 13)])
    assert (row["gained_new_site"], row["lost_site"], row["repointed"], row["repointed_other_name"]) == (
        "1", "1", "2", "2")  # 13 new, 10 gone, 11 and 12 each one removed and one added
    assert (row["lost_dst_gained_elsewhere"], row["gained_dst_lost_elsewhere"]) == ("1", "1")


def test_a_caller_that_moved_and_changed_is_warned_about(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = [edge(S, D1, 10), edge(S, D2, 20)]
    new = [edge(S, D1, 11), edge(S, D3, 21)]   # one line moved, one destination changed
    row = _compare(tmp_path, base, new)
    assert (row["gained"], row["lost"], row["lost_dst_gained_elsewhere"]) == ("2", "2", "1")
    where = tmp_path / "new" / "compare_base" / "t" / "suspect_callers.tsv"
    assert ("t: warning: 1 callers lose and gain as many sites (a line shift reads as lost plus "
            f"gained, as it should); each with its counts and lines: {where}") in capsys.readouterr().out
    assert where.read_text().splitlines() == [
        "caller\tlost\tgained\tlost_lines\tgained_lines\tlost_dst_gained_elsewhere",
        f"{S}\t2\t2\t10,20\t11,21\t1"]


def test_an_unmatched_caller_rename_is_warned_about(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Review M5 (`ambiguous_caller`): two overloads that both changed span stay lost plus gained."""
    c1, c2 = nid("K.g", span="1-5"), nid("K.g", span="6-9")
    c1n, c2n = nid("K.g", span="1-6"), nid("K.g", span="7-9")
    row = _compare(tmp_path, [edge(c1, D1, 3), edge(c2, D2, 7)], [edge(c1n, D1, 3), edge(c2n, D2, 7)],
                   NODES + [c1, c2], NODES + [c1n, c2n])
    assert (row["gained"], row["lost"]) == ("2", "2")
    assert ("t: warning: 2 lost sites belong to callers gone from the after arm and 2 gained "
            "sites to callers new in it") in capsys.readouterr().out


def test_gz_and_plain_maps_read_alike(tmp_path: Path) -> None:
    es = [edge(S, D1, 10), edge(S, D2, 20)]
    b = make_arm(tmp_path / "base", {"t": (NODES, es)}, gz=True)
    n = make_arm(tmp_path / "new", {"t": (NODES, es)}, gz=False)
    assert (n / "t.json").is_file() and not (n / "t.json.gz").exists()
    assert ma.run_compare(b, n) == 0
    (row,) = rows(n)
    assert row["calls_before"] == row["calls_after"] == "2" and row["gained"] == "0"
    # decided by the bytes: a gzipped map with a plain name, a plain one named .gz
    (tmp_path / "x.json").write_bytes((b / "t.json.gz").read_bytes())
    (tmp_path / "y.json.gz").write_bytes((n / "t.json").read_bytes())
    assert ma.load_map(tmp_path / "x.json") == ma.load_map(tmp_path / "y.json.gz")


def test_ties_count_the_sites_of_unresolved_stubs_with_candidates(tmp_path: Path) -> None:
    tie = edge(S, EXT, 50, resolved=False, candidates=[D1, D2], call_lines=[50, 51])
    varied = edge(S, EXT, 60, resolved=False, candidates_values=[None, [D1, D2]], call_lines=[60, 61])
    gone = edge(S, EXT, 70, resolved=False, candidates=[D1, D2], superseded_by="edge:y")
    row = _compare(tmp_path, [edge(S, D1, 10)], [edge(S, D1, 10), tie, varied, gone])
    assert (row["calls_ties_before"], row["calls_ties_after"]) == ("0", "3")


def test_capped_edges_are_counted(tmp_path: Path) -> None:
    lines = list(range(100, 150))
    stub = edge(S, EXT, 100, resolved=False, call_lines=lines, superseded_by="edge:r")
    row = _compare(tmp_path, [edge(S, D1, 100, call_lines=lines)],
                   [stub, dict(edge(S, D1, 100), id="edge:r")])
    assert (row["capped_before"], row["capped_after"], row["calls_before"]) == ("1", "1", "50")
    assert row["calls_after"] == "50"  # the cap of a superseded stub is the edge's


def test_sample_lines_take_the_line_from_the_right_arm(tmp_path: Path) -> None:
    other = nid("Other.run", path="B.swift", span="1-9")
    base = [edge(S, D1, 10, call_lines=[10, 20]), edge(other, D3, 7)]
    new = [edge(S, D1, 10), edge(S, D2, 20), edge(S, D4, 33)]
    row = _compare(tmp_path, base, new, NODES + [other], NODES + [other])
    assert (row["gained"], row["lost"], row["repointed"]) == ("1", "1", "1")
    samples = (tmp_path / "new" / "compare_base" / "t" / "samples.txt").read_text().splitlines()
    rep = next(s for s in samples if s.startswith("repointed "))
    # the old edge's own line is 10; the re-pointed site is at 20
    assert "A.swift:20 " in rep and "old: T1.m1 (T.swift:10)" in rep and "new: T2.m2 (T.swift:20)" in rep
    gained = next(s for s in samples if s.startswith("gained_new_site "))
    assert "A.swift:33 " in gained and "old: -" in gained
    lost = next(s for s in samples if s.startswith("lost_site "))
    assert "B.swift:7 " in lost and "new: -" in lost
    assert len(samples) == 3  # one line per site


def test_a_lost_sample_takes_the_site_line_not_the_old_edge_line(tmp_path: Path) -> None:
    """The site at 20 of a merged edge whose own line is 10: the sample says 20."""
    row = _compare(tmp_path, [edge(S, D1, 10, call_lines=[10, 20])], [edge(S, D1, 10)])
    assert row["lost"] == "1"
    (line,) = (tmp_path / "new" / "compare_base" / "t" / "samples.txt").read_text().splitlines()
    assert line.startswith("lost_site calls  A.swift:20 ")


def _table(out: str) -> dict[str, str]:
    """The printed row of a one-tree compare, by column."""
    lines = out.splitlines()
    i = next(n for n, x in enumerate(lines) if x.startswith("tree "))
    head = lines[i].replace("ids -/+/r", "ids").replace("no line", "no_line").split()
    return dict(zip(head, lines[i + 1].split(), strict=True))


def test_the_table_shows_retyped_repoints_renamed_repoints_and_no_line_edges(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Review 2 L2 (`d_init_to_inst_type_only`): an initializer call that became a type-only
    edge printed as a plain re-point; `no_line_after 1` was in the TSV only."""
    nodes = NODES + [ROW, ROW_INIT]
    no_line = {"src": S, "dst": D2, "type": "calls", "is_resolved": True, "meta": {}}
    _compare(tmp_path, [edge(S, ROW_INIT, 10)], [edge(S, ROW, 10, etype="instantiates"), no_line],
             nodes, nodes)
    t = _table(capsys.readouterr().out)
    assert (t["repnt"], t["rp.rt"], t["rp.ren"], t["no_line"], t["state"]) == ("1", "1", "0", "0->1", "clean")


def test_the_list_files_are_the_ones_the_docstring_names(tmp_path: Path) -> None:
    _compare(tmp_path, [edge(S, D1, 10)], [edge(S, D2, 10)])
    made = {p.name for p in (tmp_path / "new" / "compare_base" / "t").iterdir()}
    assert made == {"gained.jsonl", "lost.jsonl", "repointed.jsonl", "retyped.jsonl", "samples.txt",
                    "dst_renamed_in_place.jsonl",
                    "repointed_other_name.txt", "suspect_callers.tsv", "summary.json"}
    doc = ma.__doc__ or ""
    assert all(f"``{name}``" in doc for name in made)


def test_help_and_code_agree_on_the_plant_rate_and_the_unit_has_four_parts(
        capsys: pytest.CaptureFixture[str]) -> None:
    """Review 2 L1 (help said one per four items, code took ceil(n / 5)) and L4."""
    import inspect
    with pytest.raises(SystemExit):
        ma.main(["compare", "--help"])
    assert "one item in five, rounded down; none under five" in " ".join(capsys.readouterr().out.split())
    assert str(inspect.signature(ma.resolved_units).return_annotation).endswith("int, int]")


def test_a_sample_line_is_one_line_whatever_the_names(tmp_path: Path) -> None:
    impl = nid("(\n    Yes,\n    Stmt<T>,\n)..execute", path="I.rs", span="5-9", lang="rust")
    caller = nid("run", kind="function", path="I.rs", span="1-3", lang="rust")
    nodes = [impl, caller]
    b = make_arm(tmp_path / "base", {"t": (nodes, [])}, lang="rust")
    n = make_arm(tmp_path / "new", {"t": (nodes, [edge(caller, impl, 2)])}, lang="rust")
    assert ma.run_compare(b, n) == 0
    samples = (n / "compare_base" / "t" / "samples.txt").read_text().splitlines()
    assert samples == ["gained_new_site calls  I.rs:2  in run  old: -  new: ( Yes, Stmt<T>, )..execute (I.rs:5) [-]"]


def test_samples_are_seeded_and_bounded(tmp_path: Path) -> None:
    new = [edge(S, D1, ln) for ln in range(100, 140)]
    _compare(tmp_path, [], new, sample=5, seed=3)
    first = (tmp_path / "new" / "compare_base" / "t" / "samples.txt").read_text()
    assert len(first.splitlines()) == 10  # gained and lost together: twice --sample
    (tmp_path / "new" / ma.MEASURED).unlink()
    assert ma.run_compare(tmp_path / "base", tmp_path / "new", sample=5, seed=3) == 0
    assert (tmp_path / "new" / "compare_base" / "t" / "samples.txt").read_text() == first


# ------------------------------------------------------- refusals, checks ---

@pytest.mark.parametrize("field,value", [("flags", ["--backend", "scip"]),
                                         ("tree_commit", "e" * 40), ("tree_path", "/elsewhere"),
                                         ("foreign", ["hypergumbo_native: /x"]),
                                         ("lang", "kotlin"), ("backend", "scip")])
def test_mismatched_manifests_are_refused(tmp_path: Path, field: str, value: Any) -> None:
    es = [edge(S, D1, 10)]
    b = make_arm(tmp_path / "base", {"t": (NODES, es)})
    n = make_arm(tmp_path / "new", {"t": (NODES, es)}, **{field: value})
    with pytest.raises(ma.Refusal, match="differ in"):
        ma.run_compare(b, n)
    assert not (n / ma.MEASURED).exists()
    make_arm(tmp_path / "same", {"t": (NODES, es)})  # control: equal manifests compare
    assert ma.run_compare(b, tmp_path / "same") == 0


@pytest.mark.parametrize("field,value,says", [
    ("python", "3.11.9", "ran under Python 3.12 (base) and 3.11 (after)"),
    ("grammars", {"tree-sitter-swift": "0.7.2"}, "tree-sitter-swift: base 0.7.1, after 0.7.2"),
    ("grammars", {"tree-sitter-swift": "0.7.1", "tree_sitter_kotlin": "1.0"},
     "tree_sitter_kotlin: base None, after 1.0"),
    ("python", None, "do not record the Python version and the grammar versions"),
    ("grammar_digests", {"tree-sitter-swift": "e" * 16},
     f"tree-sitter-swift: base {'d' * 16}, after {'e' * 16}"),
    ("grammar_digests", {}, f"tree-sitter-swift: base {'d' * 16}, after None"),
])
def test_arms_of_another_python_or_grammar_are_refused(tmp_path: Path, field: str, value: Any,
                                                        says: str) -> None:
    """Review 2 item 8: grammar versions could differ between the arms unseen."""
    es = [edge(S, D1, 10)]
    b = make_arm(tmp_path / "base", {"t": (NODES, es)})
    n = make_arm(tmp_path / "new", {"t": (NODES, es)}, **{field: value})
    with pytest.raises(ma.Refusal) as refused:
        ma.run_compare(b, n)
    assert says in str(refused.value)
    make_arm(tmp_path / "patch", {"t": (NODES, es)}, python="3.12.7")  # control: a patch level
    assert ma.run_compare(b, tmp_path / "patch") == 0


def test_foreign_modules_are_printed_and_a_digestless_manifest_refused(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    es = [edge(S, D1, 10)]
    native = ["hypergumbo_native: /venv/site-packages/hypergumbo_native/__init__.py"]
    b = make_arm(tmp_path / "base", {"t": (NODES, es)}, foreign=native)
    n = make_arm(tmp_path / "new", {"t": (NODES, es)}, foreign=native)
    assert ma.run_compare(b, n) == 0
    assert "t: both arms ran with modules no checkout ships: hypergumbo_native: /venv" in \
        capsys.readouterr().out
    old_b = make_arm(tmp_path / "ob", {"t": (NODES, es)}, tree_commit=None)
    old_n = make_arm(tmp_path / "on", {"t": (NODES, es)}, tree_commit=None)
    with pytest.raises(ma.Refusal, match="no tree commit or content digest"):
        ma.run_compare(old_b, old_n)


def test_an_arm_without_manifest_is_refused_unless_legacy(tmp_path: Path) -> None:
    es = [edge(S, D1, 10)]
    (tmp_path / "b").mkdir()
    (tmp_path / "n").mkdir()
    write_map(tmp_path / "b" / "t.json.gz", NODES, es)
    write_map(tmp_path / "n" / "t.json.gz", NODES, es + [edge(S, D2, 20)])
    with pytest.raises(ma.Refusal, match="no MANIFEST"):
        ma.run_compare(tmp_path / "b", tmp_path / "n")
    with pytest.raises(ma.Refusal, match="needs --language"):
        ma.run_compare(tmp_path / "b", tmp_path / "n", no_manifest=True)
    assert ma.run_compare(tmp_path / "b", tmp_path / "n", no_manifest=True, language="swift") == 0
    (row,) = rows(tmp_path / "n")
    assert (row["state"], row["commit"], row["gained"]) == ("legacy", "-", "1")


def test_legacy_trees_file_gives_languages_and_filters(tmp_path: Path) -> None:
    es = [edge(S, D1, 10)]
    for arm in ("b", "n"):
        (tmp_path / arm).mkdir()
        write_map(tmp_path / arm / "t.json.gz", NODES, es)
        write_map(tmp_path / arm / "u.json.gz", NODES, es)
        write_map(tmp_path / arm / "v.json.gz", NODES, es)
    tf = tmp_path / "trees.txt"
    tf.write_text("t swift /r/t\n# a comment\n\nu kotlin /r/u\n")
    assert ma.run_compare(tmp_path / "b", tmp_path / "n", no_manifest=True, trees_file=tf,
                          language="swift") == 0
    assert [r["tree"] for r in rows(tmp_path / "n")] == ["t", "v"]
    with pytest.raises(ma.Refusal, match="v: no language"):
        ma.run_compare(tmp_path / "b", tmp_path / "n", no_manifest=True, trees_file=tf)


def test_the_accounting_check_refuses_a_broken_count(tmp_path: Path,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    real = ma.diff_sites

    def drops_a_gain(b: Any, n: Any) -> Any:
        gained, lost, rep = real(b, n)
        return gained[1:], lost, rep

    monkeypatch.setattr(ma, "diff_sites", drops_a_gain)
    b = make_arm(tmp_path / "base", {"t": (NODES, [edge(S, D1, 10)])})
    n = make_arm(tmp_path / "new", {"t": (NODES, [edge(S, D1, 10), edge(S, D2, 20)])})
    assert ma.run_compare(b, n) == 1
    assert not (n / ma.MEASURED).exists()


def test_the_accounting_check_names_each_broken_identity() -> None:
    d = ma.TreeDiff({}, ma.Counter(), ma.Counter(), 0, gained=[], lost=[("s", 1, "d")],
                    repointed=[("s", 2, "a", "b"), ("s", 2, "a", "c")], retyped=[("s", 5, "x")],
                    base_edges={("s", 1, "d"): {}}, new_edges={("s", 9, "e"): {}})
    bad = ma.check_accounting(d)
    assert any("after 1 != before 1 - lost 1 + gained 0" in b for b in bad)
    assert any("counted twice" in b for b in bad)
    assert any("only the base has" in b for b in bad)
    assert any("only the after arm has" in b for b in bad)
    assert any("re-typed 1 is not a set of sites both arms have" in b for b in bad)


def test_the_self_comparison_refuses_an_instrument_that_moves_a_map(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = ma.diff_sites

    def invents(b: Any, n: Any) -> Any:
        gained, lost, rep = real(b, n)
        b, n = set(b), set(n)
        if b == n and b:  # only on a self-comparison: a re-point out of nothing
            s, ln, d = sorted(b)[0]
            return gained, lost, rep + [(s, ln, d, d)]
        return gained, lost, rep

    monkeypatch.setattr(ma, "diff_sites", invents)
    assert ma.check_self(ma.Arm.of({"nodes": [node(i) for i in NODES], "edges": [edge(S, D1, 10)]}),
                         "swift")
    b = make_arm(tmp_path / "base", {"t": (NODES, [edge(S, D1, 10)])})
    n = make_arm(tmp_path / "new", {"t": (NODES, [edge(S, D2, 20)])})
    assert ma.run_compare(b, n) == 1
    assert not (n / ma.MEASURED).exists()


def test_the_raw_pair_check_refuses_a_site_count_that_drops_an_edge(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """Review M1: a miscount of the site definition passes both bookkeeping checks."""
    real = ma.resolved_units

    def drops_d2(arm: Any, language: str, rename: Any = None, dst_rename: Any = None) -> Any:
        units, types, capped, no_line = real(arm, language, rename, dst_rename)
        keep = {u: e for u, e in units.items() if u[2] != D2}
        return keep, {u: types[u] for u in keep}, capped, no_line

    b = make_arm(tmp_path / "base", {"t": (NODES, [edge(S, D1, 10)])})
    n = make_arm(tmp_path / "new", {"t": (NODES, [edge(S, D1, 10), edge(S, D2, 20)])})
    assert ma.run_compare(b, n) == 0  # control, and the lists an earlier run leaves
    monkeypatch.setattr(ma, "resolved_units", drops_d2)
    d = ma.compare_arms(ma.Arm.of(ma.load_map(n / "t.json.gz")), ma.Arm.of(ma.load_map(n / "t.json.gz")),
                        "swift")
    assert not ma.check_accounting(d)  # the bookkeeping holds whatever the definition
    capsys.readouterr()
    assert ma.run_compare(b, n) == 1
    out = capsys.readouterr().out
    assert "after all types: the sites imply 1 pairs, the raw edges hold 2 (1 without a site" in out
    assert "after calls:" in out and "base" not in out.split("removed:")[1].split("left from")[0]
    assert f"left from an earlier run: {n / 'compare_base' / 't'}: " in out
    assert len(rows(n)) == 1  # no row added
    assert not list((n / "compare_base").glob(".staging-*"))  # what the run staged is gone


def test_a_failed_run_removes_the_trees_it_had_already_staged(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tree a passes and is staged, tree b then fails: nothing of the run stays."""
    real = ma.resolved_units

    def drops_d2(arm: Any, language: str, rename: Any = None, dst_rename: Any = None) -> Any:
        units, types, capped, no_line = real(arm, language, rename, dst_rename)
        keep = {u: e for u, e in units.items() if u[2] != D2}
        return keep, {u: types[u] for u in keep}, capped, no_line

    b = make_arm(tmp_path / "base", {"a": (NODES, [edge(S, D1, 10)]), "b": (NODES, [edge(S, D1, 10)])})
    n = make_arm(tmp_path / "new", {"a": (NODES, [edge(S, D1, 10), edge(S, D3, 30)]),
                                    "b": (NODES, [edge(S, D1, 10), edge(S, D2, 20)])})
    monkeypatch.setattr(ma, "resolved_units", drops_d2)
    assert ma.run_compare(b, n) == 1
    root = n / "compare_base"
    assert not list(root.glob(".staging-*")) and not (root / "a").exists()
    assert not (n / ma.MEASURED).exists()


def test_a_same_site_supersession_is_counted_and_warned_about(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Review 2 item 4 (`p1_same_site_supersession`): another producer's edge at line 20
    supersedes a stub of lines 10, 20, 30; the expansion invents two sites and every
    check passes. The instrument cannot tell which lines the edge answers: it counts."""
    stub = dict(edge(S, EXT, 10, resolved=False, call_lines=[10, 20, 30], superseded_by="e1"),
                id="s1")
    row = _compare(tmp_path, [edge(S, D1, 20)], [stub, dict(edge(S, D1, 20), id="e1")])
    assert (row["gained"], row["same_site_sup_before"], row["same_site_sup_after"]) == ("2", "0", "1")
    assert ("t: warning: 0 (base) / 1 (after) stubs of several lines are superseded by an edge "
            "that shares one of their lines and does not name them (no derived_from, no "
            "consumed_by): the expansion credits that edge the stub's other lines, so sites may "
            "be over-counted") in capsys.readouterr().out
    arm = ma.Arm.of({"nodes": [node(i) for i in NODES], "edges": []})
    for linked in (dict(edge(S, D1, 10), id="e1", derived_from=["s1"]),  # a linker names its stub
                   dict(edge(S, D1, 10, derived_from=["s1"]), id="e1")):
        arm.edges = [stub, linked]
        assert ma.same_site_supersessions(arm, "swift") == 0
    arm.edges = [dict(stub, meta=dict(stub["meta"], consumed_by={"by": "x"})), dict(edge(S, D1, 20), id="e1")]
    assert ma.same_site_supersessions(arm, "swift") == 0
    arm.edges = [dict(edge(S, EXT, 20, resolved=False, superseded_by="e1"), id="s1"),
                 dict(edge(S, D1, 20), id="e1")]  # a stub of one line
    assert ma.same_site_supersessions(arm, "swift") == 0
    arm.edges = [stub, dict(edge(S, D1, 20), id="e1")]
    assert ma.same_site_supersessions(arm, "kotlin") == 0  # another language's callers
    assert "it cannot catch a wrong filter, a wrong rename or a wrong line" in " ".join(
        (ma.raw_pairs.__doc__ or "").split())


def test_raw_pairs_read_the_edge_list_alone() -> None:
    data = {"nodes": [node(i) for i in NODES + [nid("K.k", lang="kotlin", path="K.kt")]],
            "edges": [edge(S, D1, 10), edge(S, D1, 11), edge(S, D2, 12, etype="instantiates"),
                      edge(S, EXT, 13), edge(S, D3, 14, resolved=False),
                      edge(S, D4, 15, superseded_by="x"), edge(S, "gone", 16),
                      edge(nid("K.k", lang="kotlin", path="K.kt"), D5, 17),
                      edge(S, D5, 18, etype="references")]}
    assert ma.raw_pairs(data, "swift") == {(S, D1), (S, D2)}
    assert ma.raw_pairs(data, "swift", "calls") == {(S, D1)}
    assert ma.raw_pairs(data, "swift", rename={S: "s2"}) == {("s2", D1), ("s2", D2)}
    assert len(ma.raw_pairs(data, "kotlin")) == 1


def test_two_surveys_of_one_commit_compare_as_the_noise_floor(tmp_path: Path) -> None:
    b = make_arm(tmp_path / "survey1", {"t": (NODES, [edge(S, D1, 10)])})
    n = make_arm(tmp_path / "survey2", {"t": (NODES, [edge(S, D1, 10), edge(S, D2, 20)])})
    assert ma.run_compare(b, n) == 0
    (row,) = rows(n)
    assert (row["comparison"], row["gained"]) == ("self", "1")  # legal, marked, never counted


def test_self_check_names_moved_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ma, "find_renames", lambda b, n: {S: S + "x"})
    arm = ma.Arm.of({"nodes": [node(i) for i in NODES], "edges": []})
    assert "the base against itself moves node ids" in ma.check_self(arm, "swift")


def test_a_dirty_arm_makes_a_dirty_row(tmp_path: Path) -> None:
    es = [edge(S, D1, 10)]
    b = make_arm(tmp_path / "base", {"t": (NODES, es)})
    n = make_arm(tmp_path / "new", {"t": (NODES, es)}, dirty=True)
    assert ma.run_compare(b, n) == 0
    assert rows(n)[0]["state"] == "dirty:after"
    b2 = make_arm(tmp_path / "base2", {"t": (NODES, es)}, dirty=True)
    assert ma.run_compare(b2, n, out=tmp_path / "o") == 0
    assert rows(tmp_path / "o")[0]["state"] == "dirty:both"
    assert ma.run_compare(b2, b, out=tmp_path / "o2") == 0
    assert rows(tmp_path / "o2")[0]["state"] == "dirty:base"


def test_trees_in_one_arm_only_are_not_compared(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    es = [edge(S, D1, 10)]
    b = make_arm(tmp_path / "base", {"t": (NODES, es), "only_b": (NODES, es)})
    n = make_arm(tmp_path / "new", {"t": (NODES, es)})
    assert ma.run_compare(b, n) == 0
    assert "only_b: in one arm only" in capsys.readouterr().out
    assert [r["tree"] for r in rows(n)] == ["t"]
    with pytest.raises(ma.Refusal, match="no tree to compare"):
        ma.run_compare(b, n, language="rust")


def test_rows_append_under_one_header_and_a_foreign_header_is_refused(tmp_path: Path) -> None:
    es = [edge(S, D1, 10)]
    b = make_arm(tmp_path / "base", {"t": (NODES, es)})
    n = make_arm(tmp_path / "new", {"t": (NODES, es)})
    assert ma.run_compare(b, n) == 0 and ma.run_compare(b, n) == 0
    text = (n / ma.MEASURED).read_text().splitlines()
    # a re-run replaces that base's row (review L7: a sum over the file double-counted)
    assert text[0] == "\t".join(ma.COLUMNS) and len(text) == 2
    other = make_arm(tmp_path / "base2", {"t": (NODES, [])})
    assert ma.run_compare(other, n) == 0
    assert len((n / ma.MEASURED).read_text().splitlines()) == 3  # another base's row stays apart
    (n / ma.MEASURED).write_text("commit\tother\n")
    with pytest.raises(ma.Refusal, match="header"):
        ma.run_compare(b, n)


def test_compare_out_leaves_both_arms_untouched(tmp_path: Path) -> None:
    """Review L7: comparing stored arms wrote into the after arm."""
    b = make_arm(tmp_path / "base", {"t": (NODES, [edge(S, D1, 10)])})
    n = make_arm(tmp_path / "new", {"t": (NODES, [edge(S, D1, 10), edge(S, D2, 20)])})
    before = sorted(p.name for p in n.iterdir())
    assert ma.main(["compare", str(b), str(n), "--out", str(tmp_path / "o")]) == 0
    assert sorted(p.name for p in n.iterdir()) == before
    (row,) = rows(tmp_path / "o")
    assert row["gained"] == "1" and row["new_arm"] == str(n.resolve())
    assert (tmp_path / "o" / "compare_base_to_new" / "t" / "samples.txt").is_file()


def test_an_edge_with_no_line_is_counted_apart(tmp_path: Path) -> None:
    """Review L9 (`no_line`): the site (caller, None, dst) was sampled as `A.swift:None`."""
    e = edge(S, D1, 10)
    del e["line"]
    row = _compare(tmp_path, [], [e, edge(S, D2, 20)])
    assert (row["after"], row["gained"], row["no_line_after"], row["no_line_before"]) == ("1", "1", "1", "0")
    assert ":None" not in (tmp_path / "new" / "compare_base" / "t" / "samples.txt").read_text()


def test_ties_count_the_language_s_callers_only(tmp_path: Path) -> None:
    k = nid("Main.run", lang="kotlin", path="M.kt")
    tie = edge(k, EXT, 5, resolved=False, candidates=[D1, D2])
    row = _compare(tmp_path, [], [tie, edge(S, EXT, 6, resolved=False, candidates=[D1, D2])],
                   NODES + [k], NODES + [k])
    assert row["calls_ties_after"] == "1"  # the swift stub, not the kotlin one


STORE_SEND = nid("Store.send", path="Sources/Core/Store.swift", span="10-12")
STORE_SEND2 = nid("Store.send", path="Sources/Core/Store.swift", span="20-24")
SEND_STUB = nid("send", kind="external_symbol", path="<ext>", span="0-0")


@pytest.mark.parametrize("stub_in", ["both", "base", "after", "none"])
def test_a_repoint_beside_an_open_stub_of_its_name_is_marked(tmp_path: Path, stub_in: str) -> None:
    """Review 3 L1 (`a1_two_overload_calls_one_line`): call A resolved in the base, call B
    in the after arm, each unresolved in the other: one re-point and no flag, while the
    loss of A shows nowhere."""
    stub = edge(S, SEND_STUB, 10, resolved=False)
    base = [edge(S, STORE_SEND, 10)] + ([stub] if stub_in in ("both", "base") else [])
    new = [edge(S, STORE_SEND2, 10)] + ([stub] if stub_in in ("both", "after") else [])
    nodes = NODES + [STORE_SEND, STORE_SEND2, SEND_STUB]
    row = _compare(tmp_path, base, new, nodes, nodes)
    marked = stub_in != "none"
    assert (row["repointed"], row["repointed_open_stub"]) == ("1", "1" if marked else "0")
    out = tmp_path / "new" / "compare_base" / "t"
    (entry,) = [json.loads(x) for x in (out / "repointed.jsonl").read_text().splitlines()]
    assert (entry[-1] == "open_stub") is marked
    assert ("[open stub of this name here]" in (out / "samples.txt").read_text()) is marked


def test_no_manifest_is_refused_when_both_arms_have_manifests(tmp_path: Path) -> None:
    """Review 3 L6 (`legacy_mix`): manifests that exist and disagree were ignored unsaid."""
    b = make_arm(tmp_path / "base", {"t": (NODES, [edge(S, D1, 10)])})
    n = make_arm(tmp_path / "new", {"t": (NODES, [edge(S, D1, 10)])}, python="3.13.1")
    with pytest.raises(ma.Refusal, match="--no-manifest with two arms that have manifests"):
        ma.run_compare(b, n, no_manifest=True, language="swift")
    (b / ma.MANIFEST).unlink()
    assert ma.run_compare(b, n, no_manifest=True, language="swift") == 0
    assert rows(n)[-1]["state"] == "legacy"


def test_every_column_of_the_table_is_defined_in_help_docstring_and_output(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Review 3 L7: g.new, g.xtra, l.site, l.one, repnt, other, retyp, kept/had, calls,
    inst, ties and ids -/+/r were defined nowhere."""
    _compare(tmp_path, [edge(S, D1, 10)], [edge(S, D2, 10)])
    out = capsys.readouterr().out
    head = next(x for x in out.splitlines() if x.startswith("tree "))
    defined = {a for k, _ in ma.TABLE_KEY for a in k.split(", ")}
    columns = head.replace("ids -/+/r", "ids_-/+/r").replace("no line", "no_line").split()[3:]
    assert {c.replace("_", " ") for c in columns} <= defined
    key = ma.table_key()
    assert key in out
    assert " ".join(key.split()) in " ".join((ma.__doc__ or "").split())
    with pytest.raises(SystemExit):
        ma.main(["compare", "--help"])
    assert key in capsys.readouterr().out


def test_a_manifest_is_not_a_tree_in_legacy_mode(tmp_path: Path) -> None:
    """Review L4 (`legacy_manifest`): MANIFEST.json became a tree named MANIFEST."""
    b = make_arm(tmp_path / "base", {"t": (NODES, [edge(S, D1, 10)])})
    n = make_arm(tmp_path / "new", {"t": (NODES, [edge(S, D1, 10)])})
    (n / "progress.txt").write_text("x")
    (b / ma.MANIFEST).unlink()  # a legacy base arm beside an after arm that has a manifest
    assert ma.run_compare(b, n, no_manifest=True, language="swift") == 0
    assert [r["tree"] for r in rows(n)] == ["t"]


def test_a_missing_map_is_refused(tmp_path: Path) -> None:
    b = make_arm(tmp_path / "base", {"t": (NODES, [])})
    n = make_arm(tmp_path / "new", {"t": (NODES, [])})
    (n / "t.json.gz").unlink()
    with pytest.raises(ma.Refusal, match="no map for t"):
        ma.run_compare(b, n)


# ----------------------------------------------------------------- packet ---

def _packet(tmp_path: Path, base: list[dict[str, Any]], new: list[dict[str, Any]],
            nodes: list[str], **kw: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    b = make_arm(tmp_path / "base", {"t": (nodes, base)})
    n = make_arm(tmp_path / "new", {"t": (nodes, new)})
    assert ma.run_compare(b, n, packet=tmp_path / "pk", key_dir=tmp_path / "keys",
                          packet_name="x", **kw) == 0
    items = [json.loads(x) for x in (tmp_path / "pk" / "packet_x.jsonl").read_text().splitlines()]
    return items, json.loads((tmp_path / "keys" / "key_x.json").read_text())


def test_the_packet_is_blind_and_a_plant_replaces_the_item_at_its_site(tmp_path: Path) -> None:
    """Review M2: a plant used to sit beside the real item at the same site."""
    twin = nid("Z.m4", path="Z.swift", span="70-75")   # a namesake of D4 the call never reaches
    base = [edge(S, D2, 20), edge(S, D3, 30)]
    new = [edge(S, D4, 30), edge(S, D5, 40)]
    items, key = _packet(tmp_path, base, new, NODES + [twin], plants=1)
    assert len(items) == 3 and set(key) == {i["id"] for i in items}  # gained, lost, re-pointed
    sites = [(i["caller"], tuple(i["call_lines"])) for i in items]
    assert len(set(sites)) == len(sites)  # no site twice
    for item in items:
        assert not {"kind", "how", "arm", "src", "dst", "_key", "_plants"} & set(item)
        assert item["repo"] == "/repo" and item["caller_file"] == "A.swift"
    (plant,) = (i for i in items if key[i["id"]]["kind"] == "plant")
    pk = key[plant["id"]]
    real_at = {20: {D2}, 30: {D3, D4}, 40: {D5}}  # the real item of each site, either side of 30
    assert plant["call_lines"] == [pk["line"]] and pk["replaces"] in real_at[pk["line"]]
    assert pk["dst"] not in real_at[pk["line"]]
    lost = [i for i in items if key[i["id"]]["how"] == "lost_site" and key[i["id"]]["kind"] == "real"]
    assert all(i["target_name"] == "T2.m2" and key[i["id"]]["arm"] == "base" for i in lost)
    assert (tmp_path / "pk" / "BRIEF.md").read_text() == ma.JUDGE_BRIEF
    assert not list((tmp_path / "pk").glob("key*"))


def test_a_site_with_two_lost_and_one_gained_is_one_item(tmp_path: Path) -> None:
    """Two destinations removed and one added at one line: nothing paired, three
    items at one site; the judge sees the site once."""
    base = [edge(S, D1, 10), edge(S, D2, 10)]
    d = ma.compare_arms(ma.Arm.of({"nodes": [node(i) for i in NODES], "edges": base}),
                        ma.Arm.of({"nodes": [node(i) for i in NODES], "edges": [edge(S, D3, 10)]}),
                        "swift")
    assert (len(d.lost), len(d.gained), len(d.repointed)) == (2, 1, 0)  # control: three at one site
    items, key = _packet(tmp_path, base, [edge(S, D3, 10)], NODES, plants=0)
    assert len(items) == 1 and [k["line"] for k in key.values()] == [10]


@pytest.mark.parametrize("namesake,admissible", [
    (nid("T4.m4", path="T.swift", span="80-85"), False),     # an overload: same qualified name
    (nid("T4.m4", path="U.swift", span="1-5"), False),       # the same name in another file
    (nid("m4", kind="struct", path="Z.swift", span="1-5"), False),  # a type for a method call
    (nid("Z.m4", path="Z.swift", span="70-75"), True),       # control: another type's m4
])
def test_a_plant_is_a_symbol_the_call_cannot_be_reaching(tmp_path: Path, namesake: str,
                                                        admissible: bool) -> None:
    """Review M3: overloads and a partial type's other parts were planted as wrong."""
    items, key = _packet(tmp_path, [], [edge(S, D4, 30)], NODES + [namesake], plants=1)
    same_name = [k["dst"] for k in key.values() if k.get("plant_strength") == "same_name"]
    assert same_name == ([namesake] if admissible else [])
    assert namesake not in {k["dst"] for k in key.values()} or admissible
    # a namesake this caller and line reach in the base arm only is not a plant either
    reached = nid("Y.m4", path="Y.swift", span="1-5")
    items, key = _packet(tmp_path / "r", [edge(S, reached, 30)], [edge(S, D4, 30)],
                         NODES + [reached], plants=1)
    assert [k["how"] for k in key.values()] == ["repointed"]
    assert reached not in {k["dst"] for k in key.values()}
    assert not [k for k in key.values() if k.get("plant_strength") == "same_name"]


def test_a_constructor_plant_is_another_type_of_the_name() -> None:
    ctor = {"name": "Box.init", "kind": "constructor"}
    assert ma.call_name(ctor) == "Box" and ma.call_name({"name": "Ttl.Ttl", "kind": "constructor"}) == "Ttl"
    assert ma.call_name({"name": "a::b::new", "kind": "function"}) == "new"
    arm = ma.Arm.of({"nodes": [node(nid("Box.init", kind="constructor", path="X.swift")),
                               node(nid("Box.make", path="X.swift", span="3-4")),
                               node(nid("Other.Box", kind="method", path="Y.swift"))], "edges": []})
    cands = ma.plant_candidates(arm, {"name": "Box.init", "kind": "constructor"}, set())
    assert [c[0] for c in cands] == [nid("Other.Box", kind="method", path="Y.swift")]


def test_a_repoint_to_another_name_is_counted_listed_and_judged_once(tmp_path: Path) -> None:
    """Review M4 (`two_calls_one_line`): foo loses its target, bar on the same line gains one."""
    foo, bar = nid("Foo.foo", path="F.swift", span="1-3"), nid("Bar.bar", path="F.swift", span="5-7")
    ty, ctor = nid("Box", kind="struct", span="5-9"), nid("Box.init", kind="constructor", span="6-7")
    nodes = NODES + [foo, bar, ty, ctor]
    base = [edge(S, foo, 10), edge(S, EXT, 10, resolved=False), edge(S, ty, 12)]
    new = [edge(S, EXT, 10, resolved=False), edge(S, bar, 10), edge(S, ctor, 12)]
    items, key = _packet(tmp_path, base, new, nodes, plants=0)
    (row,) = rows(tmp_path / "new")
    assert (row["repointed"], row["repointed_other_name"]) == ("2", "1")  # Box -> Box.init is a namesake
    other = (tmp_path / "new" / "compare_base" / "t" / "repointed_other_name.txt").read_text()
    assert other.splitlines() == [
        "repointed calls  A.swift:10  in Caller.run  old: Foo.foo (F.swift:1) [-]  new: Bar.bar (F.swift:5) [-]"]
    at10 = [k for k in key.values() if k["line"] == 10]
    assert len(at10) == 1 and at10[0]["which"] in ("old", "new")  # one of the two, the key says which
    assert at10[0]["dst"] == (foo if at10[0]["which"] == "old" else bar)
    assert at10[0]["arm"] == ("base" if at10[0]["which"] == "old" else "after")
    whiches = set()
    for sd in range(12):  # the draw is seeded and both sides come up
        _, k = _packet(tmp_path / f"s{sd}", base, new, nodes, plants=0, seed=sd)
        whiches |= {v["which"] for v in k.values() if v["line"] == 10}
    assert whiches == {"old", "new"}


ROW = nid("Row", kind="struct", path="Sources/App/Feature.swift", span="120-160")
ROW_INIT = nid("Row.init", kind="constructor", path="Sources/App/Feature.swift", span="125-130")


def _f2(wrong: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Review 2 case f2: an initializer call becomes the type plus a wrong second type."""
    return ([edge(S, ROW_INIT, 10)],
            [edge(S, ROW, 10, etype="instantiates"), edge(S, wrong, 10, etype="instantiates")],
            NODES + [ROW, ROW_INIT, wrong])


def _two_extra(wrong: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """The initializer call kept, the type and a wrong second type added at its line."""
    return ([edge(S, ROW_INIT, 10)],
            [edge(S, ROW_INIT, 10), edge(S, ROW, 10, etype="instantiates"),
             edge(S, wrong, 10, etype="instantiates")],
            NODES + [ROW, ROW_INIT, wrong])


def test_a_wrong_extra_target_counts_alike_whatever_its_id(tmp_path: Path) -> None:
    """Review 2 M2: the pairing of a removed id with an added one went by sorted id, so a
    wrong type named Aaa hid in a re-point and Widget did not. One removed and two added
    is no re-point: one lost, two gained, whatever the names or files."""
    aaa = nid("Aaa", kind="struct", path="Sources/App/Aaa.swift", span="1-30")  # sorts before Row
    rows_ = []
    for name, wrong in (("w", WIDGET), ("a", aaa)):
        base, new, nodes = _f2(wrong)
        rows_.append(_compare(tmp_path / name, base, new, nodes, nodes))
    cols = [c for c in ma.COLUMNS if c not in ("base_arm", "new_arm", "measured_at")]
    assert [rows_[0][c] for c in cols] == [rows_[1][c] for c in cols]
    w = rows_[0]
    assert (w["repointed"], w["repointed_other_name"], w["lost_one_dst"], w["gained_extra_dst"]) == (
        "0", "0", "1", "2")


def test_a_renamed_wrong_target_gives_the_same_packet_apart_from_its_name(tmp_path: Path) -> None:
    aaa = WIDGET.replace(":Widget:", ":Aaa:")  # the same declaration under another name
    out = []
    for name, wrong in (("w", WIDGET), ("a", aaa)):
        base, new, nodes = _f2(wrong)
        items, key = _packet(tmp_path / name, base, new, nodes, plants=0)
        text = json.dumps([items, key], sort_keys=True)
        out.append(text.replace(wrong, "WRONG").replace(wrong.split(":")[3], "WRONGNAME"))
    assert out[0] == out[1]


def test_a_site_with_several_items_gives_one_drawn_by_the_seed(tmp_path: Path) -> None:
    """Every item of the site comes up at some seed: none is pinned by an order. Two
    extra destinations at a site whose initializer call is kept: one kind, two items."""
    base, new, nodes = _two_extra(WIDGET)
    drawn = set()
    for sd in range(16):
        items, key = _packet(tmp_path / f"s{sd}", base, new, nodes, plants=0, seed=sd)
        (k,) = key.values()
        assert len(items) == 1 and len(k["site_draw"]["of"]) == 2
        assert k["site_draw"]["of"][k["site_draw"]["drawn"]] == {"how": k["how"], "dst": k["dst"]}
        drawn.add(k["dst"])
    assert drawn == {ROW, WIDGET}


def test_a_site_draw_is_seeded_by_place_not_by_caller_id(tmp_path: Path) -> None:
    """Review 3 L3: the site draw was seeded with the caller id string."""
    def drawn(d: Path, cid: str) -> list[str]:
        nodes = [_opaque(0, cid, "App/C.swift", "C.run"), _opaque(0, "x", "Core/X.swift", "X.f", (1, 3)),
                 _opaque(0, "w", "Core/W.swift", "W.g", (1, 3)), _opaque(0, "v", "Core/V.swift", "V.h", (1, 3))]
        out = []
        for sd in range(8):
            _, key = _packet(d / f"s{sd}", [edge(cid, "x", 10)],
                             [edge(cid, "x", 10), edge(cid, "w", 10), edge(cid, "v", 10)], nodes,
                             plants=0, seed=sd)
            (k,) = key.values()
            out.append(k["dst"])
        return out
    assert drawn(tmp_path / "c", "c1") == drawn(tmp_path / "a", "a0")


def test_a_sites_items_are_drawn_from_in_place_order_not_id_order(tmp_path: Path) -> None:
    """Two types in the caller's file: by id, span "120-160" sorts before "13-20"; by
    place, line 13 comes first. The draw goes over the items in place order."""
    first = nid("Widget", kind="struct", path="Sources/App/Feature.swift", span="13-20")
    base, new, nodes = _two_extra(first)
    _, key = _packet(tmp_path, base, new, nodes, plants=0)
    (k,) = key.values()
    assert [o["dst"] for o in k["site_draw"]["of"]] == [first, ROW]


def test_samples_are_drawn_in_place_order_whatever_the_names(tmp_path: Path) -> None:
    """Decision 3: no result depends on id order. Ten callers at lines 1..10 gain a site
    each; in the second run their names sort the other way. The same places are drawn."""
    def drawn(d: Path, names: list[str]) -> list[str]:
        callers = [nid(n, span=f"{i}-{i}") for i, n in enumerate(names, start=1)]
        new = [edge(c, D1, i) for i, c in enumerate(callers, start=1)]
        b = make_arm(d / "base", {"t": (NODES + callers, [])})
        n = make_arm(d / "new", {"t": (NODES + callers, new)})
        assert ma.run_compare(b, n, sample=1) == 0
        lines = (n / "compare_base" / "t" / "samples.txt").read_text().splitlines()
        return [ln.split()[2] for ln in lines]
    names = [f"C{c}.run" for c in "abcdefghij"]
    first, second = drawn(tmp_path / "1", names), drawn(tmp_path / "2", names[::-1])
    assert len(first) == 2 and first == second


def _opaque(i: int, cid: str, path: str, name: str, span: tuple[int, int] = (1, 99)) -> dict[str, Any]:
    return {"id": cid, "language": "swift", "path": path, "kind": "method", "name": name,
            "span": {"start_line": span[0], "end_line": span[1]}}


def _opaque_arms(d: Path, rename_last: bool, extra: bool) -> tuple[Path, Path]:
    """Six callers C1..C6 with opaque ids (c1..c6, or c6 renamed a0 at the same place),
    each calling X_i at line 10; the after arm adds W_i there (an extra destination) or,
    with ``extra`` false, the base has no call at all (a new site)."""
    nodes, be, ne = [], [], []
    for i in range(1, 7):
        c = "a0" if (rename_last and i == 6) else f"c{i}"
        nodes += [_opaque(i, c, f"App/C{i}.swift", f"C{i}.run"),
                  _opaque(i, f"x{i}", f"Core/X{i}.swift", f"X{i}.f", (1, 3)),
                  _opaque(i, f"w{i}", f"Core/W{i}.swift", f"W{i}.g", (1, 3))]
        if extra:
            be.append(edge(c, f"x{i}", 10))
            ne += [edge(c, f"x{i}", 10), edge(c, f"w{i}", 10)]
        else:
            ne.append(edge(c, f"x{i}", 10))
    return (make_arm(d / "base", {"t": (nodes, be)}), make_arm(d / "new", {"t": (nodes, ne)}))


def test_a_sample_goes_by_place_with_opaque_ids(tmp_path: Path) -> None:
    """Review 3 L3 and the surviving control: with ids of the form lang:path:span:name a
    rename never changes id order, so the earlier test could not tell. Opaque ids can."""
    def drawn(d: Path, rename_last: bool) -> list[str]:
        b, n = _opaque_arms(d, rename_last, extra=True)
        assert ma.run_compare(b, n, sample=1) == 0
        return [ln.split()[2] for ln in (n / "compare_base" / "t" / "samples.txt").read_text().splitlines()]
    plain, renamed = drawn(tmp_path / "p", False), drawn(tmp_path / "r", True)
    assert len(plain) == 2 and plain == renamed


def test_the_packet_and_its_plant_positions_go_by_place_with_opaque_ids(tmp_path: Path) -> None:
    """Review 3 L3 (`pkorder_plain` / `pkorder_renamed`): the plant sat at C5 with ids
    c1..c6 and at C4 with c6 renamed a0, and the packet order changed."""
    def packet(d: Path, rename_last: bool) -> list[tuple[str, str]]:
        b, n = _opaque_arms(d, rename_last, extra=False)
        assert ma.run_compare(b, n, packet=d / "pk", key_dir=d / "k", plants=1) == 0
        key = json.loads((d / "k" / "key_arms.json").read_text())
        items = [json.loads(x) for x in (d / "pk" / "packet_arms.jsonl").read_text().splitlines()]
        return [(i["caller_file"], key[i["id"]]["kind"]) for i in items]
    plain, renamed = packet(tmp_path / "p", False), packet(tmp_path / "r", True)
    assert [k for _, k in plain].count("plant") == 1 and plain == renamed


def test_a_site_serves_one_kind_so_the_rarest_kind_is_read(tmp_path: Path) -> None:
    """Review 3 L4 (`r2_f2`): g.xtra 2 and l.one 1 at one site; the packet's one item per
    site dropped the only lost item. Rarest first, a site serving one kind only: the lost
    item takes that site, and the extra destination is read at another site."""
    other = nid("Other.run", path="B.swift", span="1-50")
    base = [edge(S, ROW_INIT, 10), edge(other, D1, 20)]
    new = [edge(S, ROW, 10, etype="instantiates"), edge(S, WIDGET, 10, etype="instantiates"),
           edge(other, D1, 20), edge(other, D2, 20)]
    nodes = NODES + [ROW, ROW_INIT, WIDGET, other]
    for sd in range(5):
        _, key = _packet(tmp_path / f"s{sd}", base, new, nodes, sample=1, plants=0, seed=sd)
        assert sorted(k["how"] for k in key.values()) == ["gained_extra_dst", "lost_one_dst"]


def test_plants_default_to_one_item_in_five_and_say_when_short(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    b = make_arm(tmp_path / "base", {"t": (NODES, [])})
    n = make_arm(tmp_path / "new", {"t": (NODES, [edge(S, D1, ln) for ln in range(10, 16)])})
    assert ma.run_compare(b, n, packet=tmp_path / "pk", key_dir=tmp_path / "k") == 0
    assert "0 same-name plants, 1 other-name plants" in capsys.readouterr().out  # D1 has no namesake
    twins = [nid(f"Z{i}.m1", path=f"Z{i}.swift", span="1-2") for i in range(3)]
    n2 = make_arm(tmp_path / "new2", {"t": (NODES + twins, [edge(S, D1, ln) for ln in range(10, 21)])})
    b2 = make_arm(tmp_path / "base2", {"t": (NODES + twins, [])})
    assert ma.run_compare(b2, n2, packet=tmp_path / "pk2", key_dir=tmp_path / "k2") == 0
    key = json.loads((tmp_path / "k2" / "key_arms.json").read_text())
    assert len(key) == 11 and sum(k["kind"] == "plant" for k in key.values()) == 2  # 11 // 5
    # Review 2 L9: a packet under five items has no plant; the lone gained item is judged
    n3 = make_arm(tmp_path / "new3", {"t": (NODES + twins, [edge(S, D1, ln) for ln in range(10, 14)])})
    capsys.readouterr()
    assert ma.run_compare(b2, n3, packet=tmp_path / "pk3", key_dir=tmp_path / "k3") == 0
    key = json.loads((tmp_path / "k3" / "key_arms.json").read_text())
    assert [k["kind"] for k in key.values()] == ["real"] * 4
    assert "plants of the" not in capsys.readouterr().out


TWIN = nid("Z.m4", path="Z.swift", span="70-75")  # a namesake of D4 the call never reaches


@pytest.mark.parametrize("arm,how", [("base", "candidates"), ("base", "candidates_values"),
                                     ("after", "candidates"), ("control", "")])
def test_a_tie_candidate_at_the_site_is_never_a_plant(tmp_path: Path, arm: str, how: str) -> None:
    """Review 2 M4: 31 of 211 plants were candidates the analyzer listed for that very call."""
    stub = (edge(S, EXT, 30, resolved=False, call_lines=[25, 30], candidates_values=[None, [TWIN]])
            if how == "candidates_values" else edge(S, EXT, 30, resolved=False, candidates=[TWIN]))
    other_line = edge(S, EXT, 31, resolved=False, candidates=[TWIN])  # another line's tie
    base = [stub, other_line] if arm == "base" else [other_line]
    new = [edge(S, D4, 30)] + ([edge(S, EXT, 30, resolved=False, candidates=[TWIN])]
                               if arm == "after" else [])
    if arm == "control":
        base = [other_line]
    _, key = _packet(tmp_path, base, new, NODES + [TWIN], plants=1)
    planted = [k["dst"] for k in key.values() if k["kind"] == "plant"]
    assert (TWIN in planted) == (arm == "control")


def test_locality_classes() -> None:
    assert ma.locality("Sources/App/F.swift", "Sources/App/F.swift") == 0
    assert ma.locality("Sources/App/F.swift", "Sources/App/G.swift") == 1
    assert ma.locality("Sources/App/F.swift", "Sources/App/Sub/G.swift") == 1
    assert ma.locality("Sources/App/F.swift", "Sources/Model/G.swift") == 2
    assert ma.locality("src/a.rs", "src/b.rs") == 1 and ma.locality("src/a.rs", "src/x/b.rs") == 2
    assert ma.locality("A.swift", "T.swift") == 1 and ma.locality("A.swift", "x/T.swift") == 2


def test_a_plant_sits_in_the_locality_class_of_the_target_it_replaces(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Review 2 M4: plants leaned to far-away files (0.75 against 0.61 for real items)."""
    own = nid("T4.m4", span="80-85")                      # in the caller's file, A.swift
    own_twin = nid("Z.m4", span="90-95")
    far_twin = nid("Y.m4", path="Far/Away/Y.swift", span="1-5")
    for sd in range(6):
        _, key = _packet(tmp_path / f"s{sd}", [], [edge(S, own, 30)], NODES + [own, own_twin, far_twin],
                         plants=1, seed=sd)
        (k,) = key.values()
        assert (k["kind"], k["dst"], k["locality"], k["replaced_locality"]) == (
            "plant", own_twin, "own_file", "own_file")
    assert ("packet locality (own_file / near / elsewhere): real -, same-name plants 1.00/0.00/0.00 "
            "of 1, other-name plants -") in capsys.readouterr().out
    # with no namesake in its class, no fall-through to another class: an other-name plant
    # of its own class
    _, key = _packet(tmp_path / "far", [], [edge(S, own, 30)], NODES + [own, far_twin], plants=1)
    assert [(k["locality"], k["plant_strength"]) for k in key.values()] == [("own_file", "other_name")]
    assert far_twin not in {k["dst"] for k in key.values()}


OWN_T = nid("Own", kind="struct", span="40-60")                        # in the caller's file
FAR_NAMESAKE = nid("X.Own", kind="struct", path="Far/Away/X.swift", span="1-5")


def test_a_plant_class_with_no_admissible_plant_gets_none_and_says_so(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Review 3 M3: a site whose target is in the caller's file took a plant from
    elsewhere (fall-through), so P(plant | elsewhere) was 0.29 against 0.04 for own-file
    items. Now a class gets its plants from its own targets or none."""
    _, key = _packet(tmp_path, [], [edge(S, OWN_T, 30, etype="instantiates")],
                     NODES + [OWN_T, FAR_NAMESAKE], plants=1)
    assert [k["kind"] for k in key.values()] == ["real"]
    out = capsys.readouterr().out
    assert "own_file 1: 0 + 0; near 0: 0 + 0; elsewhere 0: 0 + 0" in out
    assert "0 plants of the 1 asked (0 same-name, 0 other-name" in out


def test_where_no_namesake_exists_the_plant_is_an_other_name_plant_labelled_so(
        tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Review 3 M3: on the simulated next build no item had a namesake: 0 plants of 18."""
    own = nid("T4.m4", span="80-85")
    helper = nid("Helper.h", span="100-110")
    _, key = _packet(tmp_path, [], [edge(S, own, 30)], NODES + [own, helper], plants=1)
    (k,) = key.values()
    assert (k["kind"], k["plant_strength"], k["locality"]) == ("plant", "other_name", "own_file")
    assert k["dst"] in {S, helper}
    out = capsys.readouterr().out
    assert "0 same-name plants, 1 other-name plants" in out
    assert "same-name plants -, other-name plants 1.00/0.00/0.00 of 1" in out


def test_an_other_name_plant_has_another_call_name_and_is_not_reached(tmp_path: Path) -> None:
    """The overload (the target's own qualified name) is no plant of either kind, and a
    destination the base reaches at that line is no other-name plant."""
    own = nid("T4.m4", span="80-85")
    overload = nid("T4.m4", span="120-125")
    reached = nid("R.r", span="130-135")
    for sd in range(8):
        _, key = _packet(tmp_path / f"s{sd}", [edge(S, reached, 30)], [edge(S, own, 30)],
                         NODES + [own, overload, reached], plants=1, seed=sd)
        (k,) = key.values()
        assert k["kind"] == "plant" and k["dst"] not in {own, overload, reached}


def test_a_symbol_an_open_call_on_the_line_names_is_no_other_name_plant(tmp_path: Path) -> None:
    """A second call on the line that no arm resolves (`Box(..)` beside an open `Crate(..)`) may
    run the symbol of its name: planted, a judge who says "right" would be right."""
    own = nid("Box.init", kind="constructor", span="80-85")
    named = nid("Crate.init", kind="constructor", span="90-95")
    other = nid("Pile.init", kind="constructor", span="100-105")
    stub = "swift:<external>:0-0:Crate:function"
    picked = set()
    for sd in range(8):
        _, key = _packet(tmp_path / f"s{sd}", [edge(S, stub, 30, resolved=False)],
                         [edge(S, own, 30), edge(S, stub, 30, resolved=False)],
                         NODES + [own, named, other], plants=1, seed=sd)
        (k,) = key.values()
        assert (k["kind"], k["plant_strength"]) == ("plant", "other_name")
        picked.add(k["dst"])
    assert named not in picked and picked


def test_a_node_with_no_place_is_never_renamed_in_place(tmp_path: Path) -> None:
    """Two nodes that state no path and no span share the key (None, None, None, kind): no place,
    so no identity. The re-point between them is a re-point."""
    gone = {"id": "x:A.f", "language": "swift", "name": "A.f", "kind": "method"}
    fresh = {"id": "x:B.g", "language": "swift", "name": "B.g", "kind": "method"}
    b = make_arm(tmp_path / "base", {"t": ([S, gone], [edge(S, "x:A.f", 30)])})
    n = make_arm(tmp_path / "new", {"t": ([S, fresh], [edge(S, "x:B.g", 30)])})
    assert ma.run_compare(b, n) == 0
    (row,) = ma.read_rows(n / "MEASURED.tsv")
    assert (row["dst_renamed_in_place"], row["repointed"]) == ("0", "1")


def test_the_table_key_defines_the_row_labels_too() -> None:
    defined = {k.strip() for keys, _ in ma.TABLE_KEY for k in keys.split(",")}
    assert {"tree", "lang", "state"} <= defined


def test_a_same_name_plant_comes_first_in_its_class(tmp_path: Path) -> None:
    own, twin = nid("T4.m4", span="80-85"), nid("Z.m4", span="90-95")
    _, key = _packet(tmp_path, [], [edge(S, own, 30)], NODES + [own, twin], plants=1)
    (k,) = key.values()
    assert (k["plant_strength"], k["dst"]) == ("same_name", twin)


def test_plant_sites_split_over_the_classes_in_proportion_to_the_real_items(tmp_path: Path) -> None:
    owns = [nid(f"O{i}.m", span=f"{100 + 10 * i}-{105 + 10 * i}") for i in range(5)]
    fars = [nid(f"F{i}.m", path="Far/Away/F.swift", span=f"{10 * i + 1}-{10 * i + 5}") for i in range(5)]
    new = [edge(S, d, 10 + n) for n, d in enumerate(owns + fars)]
    for sd in range(4):
        _, key = _packet(tmp_path / f"s{sd}", [], new, NODES + owns + fars, plants=2, seed=sd)
        plants = [k for k in key.values() if k["kind"] == "plant"]
        assert sorted(k["locality"] for k in plants) == ["elsewhere", "own_file"]
        assert all(k["locality"] == k["replaced_locality"] for k in plants)


def test_apportion() -> None:
    assert ma.apportion({0: 5, 1: 0, 2: 5}, 2) == {0: 1, 1: 0, 2: 1}
    assert ma.apportion({0: 1, 1: 1, 2: 8}, 3) == {0: 0, 1: 0, 2: 3}
    assert ma.apportion({0: 1, 1: 0, 2: 0}, 3) == {0: 1, 1: 0, 2: 0}
    assert ma.apportion({0: 0, 1: 0, 2: 0}, 2) == {0: 0, 1: 0, 2: 0}


@pytest.mark.parametrize("key_rel", ["pk", "pk/keys", "."])
def test_the_key_is_never_beside_the_packet(tmp_path: Path, key_rel: str) -> None:
    b = make_arm(tmp_path / "base", {"t": (NODES, [])})
    n = make_arm(tmp_path / "new", {"t": (NODES, [edge(S, D1, 10)])})
    with pytest.raises(ma.Refusal, match="key-dir"):
        ma.run_compare(b, n, packet=tmp_path / "pk", key_dir=tmp_path / key_rel)
    assert not (n / ma.MEASURED).exists()  # refused before anything is written
    with pytest.raises(ma.Refusal, match="needs --key-dir"):
        ma.run_compare(b, n, packet=tmp_path / "pk")


def test_a_legacy_packet_needs_repository_paths(tmp_path: Path) -> None:
    for arm in ("b", "n"):
        (tmp_path / arm).mkdir()
    write_map(tmp_path / "b" / "t.json.gz", NODES, [])
    write_map(tmp_path / "n" / "t.json.gz", NODES, [edge(S, D1, 10)])
    with pytest.raises(ma.Refusal, match="no repository path"):
        ma.run_compare(tmp_path / "b", tmp_path / "n", no_manifest=True, language="swift",
                       packet=tmp_path / "pk", key_dir=tmp_path / "k")


# ---------------------------------------------------------------- covered ---

def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def _commit(repo: Path, rel: str, text: str) -> str:
    f = repo / rel
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(text)
    _git(repo, "add", rel)
    _git(repo, "commit", "-q", "-m", f"change {rel}")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "t")
    _commit(r, "README", "base\n")
    return r


def _row(commit: str, tree: str, sha: str, state: str = "clean", base: str = "",
         comparison: str = "pair") -> dict[str, Any]:
    row: dict[str, Any] = dict.fromkeys(ma.COLUMNS, 0)
    row.update(commit=commit, tree=tree, trees_sha256=sha, state=state, base_commit=base,
               comparison=comparison)
    return row


def test_covered_prints_the_measured_prefix_and_stops_at_the_first_unmeasured(
        repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    trees = tmp_path / "trees.txt"
    trees.write_text("a swift /r/a\nb swift /r/b\n")
    short = tmp_path / "short.txt"
    short.write_text("a swift /r/a\n")
    sha, short_sha = ma.sha256_file(trees), ma.sha256_file(short)
    b0 = _git(repo, "rev-parse", "HEAD")
    c1 = _commit(repo, "packages/p/src/m.py", "1\n")
    c2 = _commit(repo, "docs/x.md", "doc\n")                 # rides along
    c3 = _commit(repo, "packages/p/src/m.py", "3\n")
    c4 = _commit(repo, "packages/p/src/m.py", "4\n")
    c5 = _commit(repo, "packages/p/src/tests/test_m.py", "t\n")  # a test file rides along
    arm = tmp_path / "arm"
    arm.mkdir()
    ma.append_rows(arm / ma.MEASURED, [
        _row(c1, "a", sha, base=b0), _row(c1, "b", sha, base=b0),
        _row(c3, "a", short_sha, base=b0), _row(c3, "b", short_sha, base=b0),  # a shorter list
        _row(c3, "a", sha, base=b0), _row(c3, "b", sha, state="dirty", base=b0),
        _row(c3, "b", sha, base=c2),                          # against another base
        _row(c3, "b", sha, base=c3, comparison="self"),       # the commit against itself
        _row(c4, "a", sha, base=b0), _row(c4, "b", sha, base=b0)])
    span = f"{_git(repo, 'rev-parse', 'HEAD~5')}..HEAD"
    assert ma.run_covered(span, [arm], trees, repo=repo) == 1
    out = capsys.readouterr().out
    assert f"git cherry-pick {c1} {c2}\n" in out
    assert f"first unmeasured: {c3} change packages/p/src/m.py\n" in out
    assert (f"  b: rows exist, none counts: a self-comparison (one commit against itself); "
            f"against another base, {c2[:12]}; dirty (an arm surveyed with uncommitted source); "
            "made with another trees file\n") in out
    assert f"not covered after it: {c4}" in out and f"not covered after it: {c5}" in out
    ma.append_rows(arm / ma.MEASURED, [_row(c3, "b", sha, base=b0)])
    assert ma.run_covered(span, [arm], trees, repo=repo) == 0
    assert f"git cherry-pick {c1} {c2} {c3} {c4} {c5}" in capsys.readouterr().out
    # a shorter trees file is satisfied by its own rows only
    assert ma.run_covered(span, [arm], short, repo=repo) == 1
    assert "nothing to cherry-pick" in capsys.readouterr().out
    # the rows answer only for their own base: from c1, nothing is measured
    assert ma.run_covered(f"{c1}..HEAD", [arm], trees, repo=repo) == 1
    out = capsys.readouterr().out
    assert "measured prefix: 1 of 4" in out and f"first unmeasured: {c3}" in out


def test_a_self_comparison_never_counts_in_covered(repo: Path, tmp_path: Path) -> None:
    """Review H2: `compare arm arm` at each commit used to make the range 'covered'."""
    trees = tmp_path / "trees.txt"
    trees.write_text("t swift /r/t\n")
    b0 = _git(repo, "rev-parse", "HEAD")
    c1 = _commit(repo, "packages/p/src/m.py", "1\n")
    arm = make_arm(tmp_path / "arm", {"t": (NODES, [edge(S, D1, 10)])}, commit=c1,
                   trees_sha=ma.sha256_file(trees))
    assert ma.run_compare(arm, arm) == 0
    (row,) = rows(arm)
    assert (row["comparison"], row["base_commit"], row["commit"]) == ("self", c1, c1)
    assert ma.run_covered(f"{b0}..HEAD", [arm], trees, repo=repo) == 1
    # control: the same arm against a base arm at b0 counts
    base = make_arm(tmp_path / "base", {"t": (NODES, [edge(S, D1, 10)])}, commit=b0,
                    trees_sha=ma.sha256_file(trees))
    assert ma.run_compare(base, arm) == 0
    assert rows(arm)[-1]["comparison"] == "pair"
    assert rows(arm)[-1]["base_analyzer_identity"] == "i" * 16
    assert ma.run_covered(f"{b0}..HEAD", [arm], trees, repo=repo) == 0


def test_covered_refuses_merges_reversed_empty_and_three_dot_ranges(repo: Path, tmp_path: Path) -> None:
    trees = tmp_path / "trees.txt"
    trees.write_text("t swift /r/t\n")
    b0 = _git(repo, "rev-parse", "HEAD")
    c1 = _commit(repo, "packages/p/src/m.py", "1\n")
    arm = tmp_path / "arm"
    arm.mkdir()
    ma.append_rows(arm / ma.MEASURED, [_row(c1, "t", ma.sha256_file(trees), base=b0)])
    assert ma.run_covered(f"{b0}..{c1}", [arm], trees, repo=repo) == 0  # control
    with pytest.raises(ma.Refusal, match="not an ancestor"):
        ma.run_covered(f"{c1}..{b0}", [arm], trees, repo=repo)
    with pytest.raises(ma.Refusal, match="holds no commit"):
        ma.run_covered(f"{c1}..{c1}", [arm], trees, repo=repo)
    with pytest.raises(ma.Refusal) as refused:
        ma.run_covered(f"{b0}...{c1}", [arm], trees, repo=repo)
    assert "a ... range is refused" in str(refused.value)
    _git(repo, "checkout", "-q", "-b", "side", b0)
    side = _commit(repo, "packages/p/src/n.py", "s\n")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "merge", "-q", "--no-ff", "-m", "evil merge", "side")
    merge = _git(repo, "rev-parse", "HEAD")
    with pytest.raises(ma.Refusal, match=f"merge commits.*\\n  {merge} evil merge"):
        ma.run_covered(f"{b0}..HEAD", [arm], trees, repo=repo)
    assert side  # the side commit is in the range too; the merge is what is refused


def test_covered_refuses_a_diverged_range_that_holds_commits(repo: Path, tmp_path: Path) -> None:
    """Review 2 item 7: a reversed range is empty anyway, so only a diverged, non-empty
    range tests the ancestor check."""
    trees = tmp_path / "trees.txt"
    trees.write_text("t swift /r/t\n")
    b0 = _git(repo, "rev-parse", "HEAD")
    c1 = _commit(repo, "packages/p/src/m.py", "1\n")
    arm = tmp_path / "arm"
    arm.mkdir()
    ma.append_rows(arm / ma.MEASURED, [_row(c1, "t", ma.sha256_file(trees), base=b0)])
    _git(repo, "checkout", "-q", "-b", "elsewhere", b0)
    off = _commit(repo, "docs/off.md", "o\n")
    _git(repo, "checkout", "-q", "main")
    assert _git(repo, "rev-list", f"{off}..{c1}")  # control: the range is not empty
    with pytest.raises(ma.Refusal) as refused:
        ma.run_covered(f"{off}..{c1}", [arm], trees, repo=repo)
    assert "is not an ancestor of" in str(refused.value)


def test_covered_sees_a_non_ascii_source_path(repo: Path, tmp_path: Path) -> None:
    """Review L3: git quoted `donn\\303\\251es.yaml` and the commit passed unmeasured."""
    trees = tmp_path / "trees.txt"
    trees.write_text("t swift /r/t\n")
    b0 = _git(repo, "rev-parse", "HEAD")
    c1 = _commit(repo, "packages/p/src/p/donn\u00e9es.yaml", "x: 1\n")
    arm = tmp_path / "arm"
    arm.mkdir()
    assert ma.run_covered(f"{b0}..{c1}", [arm], trees, repo=repo) == 1
    ma.append_rows(arm / ma.MEASURED, [_row(c1, "t", ma.sha256_file(trees), base=b0)])
    assert ma.run_covered(f"{b0}..{c1}", [arm], trees, repo=repo) == 0  # control


def test_covered_reads_the_trees_file_from_the_manifest(repo: Path, tmp_path: Path) -> None:
    trees = tmp_path / "trees.txt"
    trees.write_text("a swift /r/a\n")
    arm = tmp_path / "arm"
    arm.mkdir()
    (arm / ma.MANIFEST).write_text(json.dumps({"trees_file": str(trees)}))
    head = _git(repo, "rev-parse", "HEAD")
    _commit(repo, "docs/y.md", "y\n")
    assert ma.run_covered(f"{head}..HEAD", [arm], repo=repo) == 0
    assert ma.read_rows(arm / "absent.tsv") == []
    with pytest.raises(ma.Refusal, match=r"expected <base>\.\.<branch>"):
        ma.run_covered("HEAD", [arm], repo=repo)


def _cov_setup(repo: Path, tmp_path: Path) -> tuple[Path, str, str]:
    trees = tmp_path / "trees.txt"
    trees.write_text("t swift /r/t\n")
    return trees, ma.sha256_file(trees), _git(repo, "rev-parse", "HEAD")


def test_covered_merges_the_rows_of_every_source(repo: Path, tmp_path: Path,
                                                capsys: pytest.CaptureFixture[str]) -> None:
    """Review 2 M5: compare writes into each after arm, so c1's rows sit in arm c1 and
    c2's in arm c2; covered read one directory and called c1 unmeasured."""
    trees, sha, b0 = _cov_setup(repo, tmp_path)
    c1 = _commit(repo, "packages/p/src/m.py", "1\n")
    c2 = _commit(repo, "packages/p/src/m.py", "2\n")
    a1, a2 = tmp_path / "a1", tmp_path / "a2"
    a1.mkdir()
    a2.mkdir()
    ma.append_rows(a1 / ma.MEASURED, [_row(c1, "t", sha, base=b0)])
    ma.append_rows(a2 / ma.MEASURED, [_row(c2, "t", sha, base=b0)])
    assert ma.run_covered(f"{b0}..{c2}", [a2], trees, repo=repo) == 1
    assert ma.run_covered(f"{b0}..{c2}", [a1, a2 / ma.MEASURED], trees, repo=repo) == 0
    empty = tmp_path / "empty"
    empty.mkdir()
    capsys.readouterr()
    assert ma.run_covered(f"{b0}..{c2}", [a1, a2, empty], trees, repo=repo) == 0
    assert f"{empty}: no MEASURED.tsv" in capsys.readouterr().out
    with pytest.raises(ma.Refusal, match="no such directory or file"):
        ma.run_covered(f"{b0}..{c2}", [tmp_path / "nope"], trees, repo=repo)
    with pytest.raises(ma.Refusal, match="give --trees-file"):
        ma.run_covered(f"{b0}..{c2}", [a1], repo=repo)


@pytest.mark.parametrize("rows_for,says", [
    ("none", "  t: no row\n"),
    ("self", "  t: rows exist, none counts: a self-comparison (one commit against itself)\n"),
    ("other_base", "  t: rows exist, none counts: against another base, "),
    ("dirty_base", "  t: rows exist, none counts: dirty:base (an arm surveyed with uncommitted source)\n"),
    ("rebased", "  2 rows are for commits not in this range: a rebase gives the same patches new ids"),
])
def test_covered_says_why_a_commit_is_not_covered(repo: Path, tmp_path: Path, rows_for: str, says: str,
                                                 capsys: pytest.CaptureFixture[str]) -> None:
    """Review 2 M5: six situations used to print one message."""
    trees, sha, b0 = _cov_setup(repo, tmp_path)
    c1 = _commit(repo, "packages/p/src/m.py", "1\n")
    arm = tmp_path / "arm"
    arm.mkdir()
    made = {"none": [], "self": [_row(c1, "t", sha, base=c1, comparison="self")],
            "other_base": [_row(c1, "t", sha, base="f" * 40)],
            "dirty_base": [_row(c1, "t", sha, base=b0, state="dirty:base")],
            "rebased": [_row("e" * 40, "t", sha, base=b0), _row("d" * 40, "t", sha, base=b0)]}
    ma.append_rows(arm / ma.MEASURED, made[rows_for])
    assert ma.run_covered(f"{b0}..{c1}", [arm], trees, repo=repo) == 1
    out = capsys.readouterr().out
    assert says in out
    assert ("rows are for commits not in this range" in out) == (rows_for == "rebased")


@pytest.mark.parametrize("rel", ["packages/p/pyproject.toml", "packages/p/requirements-grammars.txt"])
def test_covered_puts_a_dependency_pin_in_its_own_class_rows_or_not(
        repo: Path, tmp_path: Path, rel: str, capsys: pytest.CaptureFixture[str]) -> None:
    """Review 3 M2: both arms run in one environment, so a row cannot have seen a pin;
    with rows, covered counted the pin commit as measured."""
    trees, sha, b0 = _cov_setup(repo, tmp_path)
    c1 = _commit(repo, rel, "tree-sitter-swift==0.7.5\n")
    arm = tmp_path / "arm"
    arm.mkdir()
    ma.append_rows(arm / ma.MEASURED, [_row(c1, "t", sha, base=b0)])
    capsys.readouterr()
    assert ma.run_covered(f"{b0}..{c1}", [arm], trees, repo=repo) == 1
    out = capsys.readouterr().out
    assert f"first not covered: {c1}" in out
    assert f"  dependency change: needs other evidence ({rel})" in out
    assert "  t: " not in out  # never "needs rows"
    assert "covered: all" not in out


def test_covered_names_a_commit_of_source_and_pin_in_both_classes(
        repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    trees, sha, b0 = _cov_setup(repo, tmp_path)
    (repo / "packages" / "p" / "src").mkdir(parents=True, exist_ok=True)
    (repo / "packages" / "p" / "src" / "m.py").write_text("1\n")
    (repo / "packages" / "p" / "pyproject.toml").write_text("[project]\n")
    _git(repo, "add", "packages")
    _git(repo, "commit", "-q", "-m", "source and pin")
    c1 = _git(repo, "rev-parse", "HEAD")
    arm = tmp_path / "arm"
    arm.mkdir()
    capsys.readouterr()
    assert ma.run_covered(f"{b0}..{c1}", [arm], trees, repo=repo) == 1
    out = capsys.readouterr().out
    assert "dependency change: needs other evidence (packages/p/pyproject.toml)" in out
    assert f"first unmeasured: {c1}" in out and "  t: no row\n" in out
    ma.append_rows(arm / ma.MEASURED, [_row(c1, "t", sha, base=b0)])
    capsys.readouterr()
    assert ma.run_covered(f"{b0}..{c1}", [arm], trees, repo=repo) == 1  # rows are not enough
    out = capsys.readouterr().out
    assert f"first not covered: {c1}" in out and "needs other evidence" in out and "  t: " not in out


@pytest.mark.parametrize("rel", ['packages/p/src/p/we"ird.py'])
def test_covered_needs_rows_for_a_quoted_path(repo: Path, tmp_path: Path, rel: str) -> None:
    """Review 2 L7: a path holding a double quote was still quoted by diff-tree, and
    failed the match."""
    trees, sha, b0 = _cov_setup(repo, tmp_path)
    c1 = _commit(repo, rel, "x\n")
    arm = tmp_path / "arm"
    arm.mkdir()
    assert ma.run_covered(f"{b0}..{c1}", [arm], trees, repo=repo) == 1
    ma.append_rows(arm / ma.MEASURED, [_row(c1, "t", sha, base=b0)])
    assert ma.run_covered(f"{b0}..{c1}", [arm], trees, repo=repo) == 0  # control
    assert ma.changed_paths(repo, c1) == [rel]


def test_covered_reads_a_path_that_is_not_utf8(repo: Path, tmp_path: Path,
                                              capsys: pytest.CaptureFixture[str]) -> None:
    """Review 3 L5 (`cov/nonutf8.out`): a commit adding `l\\xe9gacy.py` gave a
    UnicodeDecodeError traceback and exit 1, the "not covered" code."""
    trees, sha, b0 = _cov_setup(repo, tmp_path)
    name = os.fsdecode(b"packages/p/src/p/l\xe9gacy.py")
    (repo / name).parent.mkdir(parents=True, exist_ok=True)
    (repo / name).write_text("x\n")
    _git(repo, "add", "packages")
    _git(repo, "commit", "-q", "-m", "a latin-1 name")
    c1 = _git(repo, "rev-parse", "HEAD")
    arm = tmp_path / "arm"
    arm.mkdir()
    capsys.readouterr()
    assert ma.run_covered(f"{b0}..{c1}", [arm], trees, repo=repo) == 1  # not skipped: needs rows
    assert "  t: no row" in capsys.readouterr().out
    assert ma.changed_paths(repo, c1) == [name]
    ma.append_rows(arm / ma.MEASURED, [_row(c1, "t", sha, base=b0)])
    assert ma.run_covered(f"{b0}..{c1}", [arm], trees, repo=repo) == 0
    (repo / name).write_text("y\n")
    assert ma.dirty_paths(repo) == [name]


def test_an_internal_error_exits_2(monkeypatch: pytest.MonkeyPatch,
                                   capsys: pytest.CaptureFixture[str]) -> None:
    def broken(*a: Any, **k: Any) -> int:
        raise KeyError("x")
    monkeypatch.setattr(ma, "run_covered", broken)
    assert ma.main(["covered", "a..b", "."]) == 2
    assert "internal error (exit 2)" in capsys.readouterr().err


def test_covered_names_its_repository(repo: Path, tmp_path: Path,
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 L6: run outside a repository, covered refused with git's raw message."""
    trees, sha, b0 = _cov_setup(repo, tmp_path)
    arm = tmp_path / "arm"
    arm.mkdir()
    elsewhere = tmp_path / "not_a_repo"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    with pytest.raises(ma.Refusal, match="not a git repository \\(give --repo\\)"):
        ma.run_covered(f"{b0}..{b0}", [arm], trees)
    c1 = _commit(repo, "docs/a.md", "a\n")
    assert ma.main(["covered", f"{b0}..{c1}", str(arm), "--trees-file", str(trees),
                    "--repo", str(repo)]) == 0


@pytest.mark.parametrize("path,measured", [
    ("packages/hypergumbo-core/src/hypergumbo_core/ir.py", True),
    ("packages/hypergumbo-lang-mainstream/pyproject.toml", False),  # a pin: its own class
    ("pyproject.toml", False),
    ("packages/hypergumbo-core/tests/test_ir.py", False),
    ("packages/x/src/x/tests/helper.py", False),
    ("packages/x/src/x/test_mod.py", True),   # a production module named test_* (review L2)
    ("packages/hypergumbo-core/src/hypergumbo_core/test_masking.py", True),
    ("packages/x/src/conftest.py", False),
    ("scripts/measure-arms", False),
])
def test_which_files_need_rows(path: str, measured: bool) -> None:
    assert ma.is_measured_source(path) is measured


@pytest.mark.parametrize("path,pin", [
    ("packages/hypergumbo-lang-mainstream/pyproject.toml", True),
    ("packages/x/requirements.txt", True), ("packages/x/requirements-dev.txt", True),
    ("pyproject.toml", False), ("requirements.txt", False),
    ("packages/x/src/x/requirements.txt", True), ("packages/x/src/x/mod.py", False),
])
def test_which_files_are_dependency_pins(path: str, pin: bool) -> None:
    assert ma.is_dependency_pin(path) is pin


# ----------------------------------------------------------------- survey ---

def _standin_checkout(root: Path) -> Path:
    for pkg in ("hypergumbo_fakea", "hypergumbo_fakeb"):
        d = root / "packages" / pkg / "src" / pkg
        d.mkdir(parents=True)
        (d / "__init__.py").write_text("")
    (root / "packages" / "x" / "src" / "not_ours").mkdir(parents=True)
    (root / ".gitignore").write_text("__pycache__/\n")  # as in a real checkout
    return root


NO_GROUP = "hgtest.nothing_registers_here"
FAKE_GROUP = "hgtest.analyzers"


def _register(root: Path, pkg: str, ep: str, modules: list[str], installed: bool = True,
              declared: bool = True) -> None:
    """A stand-in package registering analyzers: a pyproject declaring the entry
    point and, when installed, a dist-info beside the sources (on the pinned path)."""
    pkg_dir = root / "packages" / pkg
    src = pkg_dir / "src"
    (src / pkg / "__init__.py").write_text(f"ANALYZER_MODULES = {modules!r}\n")
    if declared:
        (pkg_dir / "pyproject.toml").write_text(
            f'[project]\nname = "{pkg}"\n\n[project.entry-points."{FAKE_GROUP}"]\n'
            f'{ep} = "{pkg}:ANALYZER_MODULES"\n')
    if installed:
        info = src / f"{pkg}-0.0.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {pkg}\nVersion: 0.0\n")
        (info / "entry_points.txt").write_text(f"[{FAKE_GROUP}]\n{ep} = {pkg}:ANALYZER_MODULES\n")


def test_the_import_probe_walks_the_analyzer_entry_points(tmp_path: Path) -> None:
    """Review M11: an analyzer registered from outside the checkout, or declared and not installed."""
    root = _standin_checkout(tmp_path / "co")
    (root / "packages" / "hypergumbo_fakea" / "src" / "hypergumbo_fakea" / "lang.py").write_text("")
    _register(root, "hypergumbo_fakea", "fa", ["hypergumbo_fakea.lang"])
    env = ma.pinned_env(root, tmp_path / "out")
    good = ma.verify_interpreter(root, sys.executable, env, group=FAKE_GROUP)  # control
    assert good["analyzer_entry_points"] == ["fa"]
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "hgtest_foreign_lang.py").write_text("")
    (root / "packages" / "hypergumbo_fakea" / "src" / "hypergumbo_fakea" / "__init__.py").write_text(
        "ANALYZER_MODULES = ['hypergumbo_fakea.lang', 'hgtest_foreign_lang']\n")
    foreign = dict(env, PYTHONPATH=env["PYTHONPATH"] + os.pathsep + str(elsewhere))
    with pytest.raises(ma.Refusal, match=r"hgtest_foreign_lang: .*elsewhere.* \(analyzer entry point fa\)"):
        ma.verify_interpreter(root, sys.executable, foreign, group=FAKE_GROUP)
    with pytest.raises(ma.Refusal, match=r"hgtest_foreign_lang: not importable"):
        ma.verify_interpreter(root, sys.executable, env, group=FAKE_GROUP)
    (root / "packages" / "hypergumbo_fakea" / "src" / "hypergumbo_fakea" / "__init__.py").write_text(
        "ANALYZER_MODULES = ['hypergumbo_fakea.lang']\n")
    _register(root, "hypergumbo_fakeb", "fb", [], installed=False)  # declared, never discovered
    with pytest.raises(ma.Refusal, match=r"fb: declared 'hypergumbo_fakeb:ANALYZER_MODULES', installed None"):
        ma.verify_interpreter(root, sys.executable, env, group=FAKE_GROUP)


def test_the_import_probe_refuses_a_package_outside_the_checkout(tmp_path: Path,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ma, "ANALYZER_GROUP", NO_GROUP)
    root = _standin_checkout(tmp_path / "co")
    assert set(ma.shipped_modules(root)) == {"hypergumbo_fakea", "hypergumbo_fakeb"}
    outside = tmp_path / "elsewhere" / "hypergumbo_fakeb"
    outside.mkdir(parents=True)
    (outside / "__init__.py").write_text("")
    env = ma.pinned_env(root, tmp_path / "out")
    good = ma.verify_interpreter(root, sys.executable, env)  # control: the pinned path passes
    assert all(not f.startswith("hypergumbo_fake") for f in good["foreign_modules"])
    partial = dict(env, PYTHONPATH=os.pathsep.join(
        [str(root / "packages" / "hypergumbo_fakea" / "src"), str(outside.parent)]))
    with pytest.raises(ma.Refusal, match=r"hypergumbo_fakeb: .*elsewhere"):
        ma.verify_interpreter(root, sys.executable, partial)
    missing = dict(env, PYTHONPATH=str(root / "packages" / "hypergumbo_fakea" / "src"))
    with pytest.raises(ma.Refusal, match="hypergumbo_fakeb: not importable"):
        ma.verify_interpreter(root, sys.executable, missing)


def test_the_import_probe_reports_a_failing_interpreter(tmp_path: Path) -> None:
    root = _standin_checkout(tmp_path / "co")
    fake = tmp_path / "python"
    fake.write_text("#!/bin/sh\necho broken >&2\nexit 3\n")
    fake.chmod(0o755)
    with pytest.raises(ma.Refusal, match="import probe failed"):
        ma.verify_interpreter(root, str(fake), ma.pinned_env(root, tmp_path / "o"))


def test_pinned_env_replaces_pythonpath_and_keeps_hf_home(tmp_path: Path) -> None:
    root = _standin_checkout(tmp_path / "co")
    env = ma.pinned_env(root, tmp_path / "out", {"PYTHONPATH": "/stale", "XDG_CACHE_HOME": "/real"})
    assert "/stale" not in env["PYTHONPATH"]
    assert env["PYTHONPATH"].split(os.pathsep)[0].endswith("packages/hypergumbo_fakea/src")
    assert env["XDG_CACHE_HOME"] == str(tmp_path / "out" / "xdg")
    assert env["HF_HOME"] == "/real/huggingface"
    assert ma.pinned_env(root, tmp_path, {"HF_HOME": "/hf"})["HF_HOME"] == "/hf"


def test_wait_for_memory_times_out_naming_the_tree() -> None:
    clock = iter(range(0, 10_000, 30))
    slept: list[float] = []
    with pytest.raises(ma.Refusal, match="nio: MemAvailable stayed under 6 GB"):
        ma.wait_for_memory("nio", 6, 90, read=lambda: 1, sleep=slept.append,
                           clock=lambda: next(clock))
    assert slept == [30, 30]
    levels = iter([1, 7 * ma._KB_PER_GB])
    ma.wait_for_memory("nio", 6, 60, read=lambda: next(levels), sleep=lambda s: None)
    ma.wait_for_memory("nio", 0, 0, read=lambda: 0)
    assert ma.mem_available_kb() > 0


def _scratch_repo(root: Path) -> Path:
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.invalid")
    _git(root, "config", "user.name", "t")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root


def test_dirty_paths_see_tracked_and_untracked_source_only(tmp_path: Path) -> None:
    root = _scratch_repo(_standin_checkout(tmp_path / "co"))
    assert ma.dirty_paths(root) == []
    (root / "notes.txt").write_text("x")
    (root / "packages" / "hypergumbo_fakea" / "README").write_text("x")
    assert ma.dirty_paths(root) == []
    (root / "packages" / "hypergumbo_fakea" / "src" / "hypergumbo_fakea" / "__init__.py").write_text("x=1\n")
    (root / "packages" / "hypergumbo_fakeb" / "src" / "hypergumbo_fakeb" / "new.py").write_text("")
    assert ma.dirty_paths(root) == ["packages/hypergumbo_fakea/src/hypergumbo_fakea/__init__.py",
                                    "packages/hypergumbo_fakeb/src/hypergumbo_fakeb/new.py"]


def test_dirty_paths_read_a_quoted_or_non_ascii_name_as_itself(tmp_path: Path) -> None:
    """Decision 5 (paths with -z everywhere): `git status --porcelain` without -z wrote
    `"packages/.../we\\"ird.py"`, which failed the src match, so the tree read as clean."""
    root = _scratch_repo(_standin_checkout(tmp_path / "co"))
    src = root / "packages" / "hypergumbo_fakea" / "src" / "hypergumbo_fakea"
    (src / 'we"ird.py').write_text("")
    (src / "donn\u00e9es.py").write_text("")
    assert ma.dirty_paths(root) == ['packages/hypergumbo_fakea/src/hypergumbo_fakea/donn\u00e9es.py',
                                    'packages/hypergumbo_fakea/src/hypergumbo_fakea/we"ird.py']


def test_tree_commit_is_the_head_of_a_top_else_a_content_digest(tmp_path: Path) -> None:
    """Review L1: a tree that is not a repository's top compared None with None."""
    root = _scratch_repo(_standin_checkout(tmp_path / "co"))
    head = _git(root, "rev-parse", "HEAD")
    assert ma.tree_commit(root) == head
    sub = ma.tree_commit(root / "packages")
    assert sub.startswith("content:")
    (root / "packages" / "x" / "src" / "not_ours" / "m.py").write_text("1\n")  # untracked, listed
    assert ma.tree_commit(root / "packages") not in (sub, None)
    assert ma.tree_commit(root).startswith(head + "+dirty:")  # uncommitted change at a top
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "a.swift").write_text("x")
    first = ma.tree_commit(plain)
    (plain / "a.swift").write_text("y")
    assert first.startswith("content:") and ma.tree_commit(plain) != first


FAKE_SURVEY = (
    "import json, sys; out = sys.argv[sys.argv.index('--out') + 1]; "
    "open(out, 'w').write(json.dumps({'nodes': [], 'edges': [], 'argv': sys.argv[1:]}))"
)


@pytest.fixture
def survey_setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A stand-in checkout, a trees file and a survey command that writes an empty map."""
    root = _standin_checkout(tmp_path / "co")
    # A grammar of the checkout's own, on the pinned path: what the manifest records must not
    # depend on which grammars the machine running the test has installed (the scheduled
    # suite's top-level step installs none).
    site = root / "packages" / "x" / "src"
    (site / "tree_sitter_standin").mkdir()
    (site / "tree_sitter_standin" / "__init__.py").write_text("LANGUAGE = 1\n")
    info = site / "tree_sitter_standin-0.3.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: tree-sitter-standin\nVersion: 0.3.0\n")
    (info / "RECORD").write_text(
        "tree_sitter_standin/__init__.py,,\ntree_sitter_standin-0.3.0.dist-info/METADATA,,\n")
    _scratch_repo(root)
    tree = tmp_path / "tree"
    tree.mkdir()
    trees = tmp_path / "trees.txt"
    trees.write_text(f"one swift {tree}\n")
    calls: list[list[str]] = []

    def cmd(python: str, path: str, out_json: Path) -> list[str]:
        argv = [sys.executable, "-c", FAKE_SURVEY, *ma.SURVEY_FLAGS, "--out", str(out_json)]
        calls.append(argv)
        return argv

    monkeypatch.setattr(ma, "survey_command", cmd)
    monkeypatch.setattr(ma, "ANALYZER_GROUP", NO_GROUP)
    waits: list[str] = []
    return {"root": root, "trees": trees, "out": tmp_path / "arm", "calls": calls, "waits": waits,
            "wait": lambda tree, gb, s: waits.append(tree)}


def test_survey_writes_the_manifest_and_skips_a_done_tree(
        survey_setup: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    s = survey_setup
    assert ma.run_survey(s["trees"], s["out"], root=s["root"], wait=s["wait"]) == 0
    assert len(s["calls"]) == 1 and s["waits"] == ["one"]
    assert json.loads(gzip.decompress((s["out"] / "one.json.gz").read_bytes()))["nodes"] == []
    assert not (s["out"] / "one.json").exists()
    m = json.loads((s["out"] / ma.MANIFEST).read_text())
    entry = m["trees"]["one"]
    assert entry["commit"] == _git(s["root"], "rev-parse", "HEAD") and entry["dirty"] is False
    assert entry["flags"] == list(ma.SURVEY_FLAGS) and entry["backend"] == "tree-sitter"
    assert entry["trees_sha256"] == hashlib.sha256(s["trees"].read_bytes()).hexdigest()
    assert entry["tree_commit"].startswith("content:") and entry["language"] == "swift"
    assert entry["analyzer_entry_points"] == []
    assert "analyzer_identity" in entry and entry["wall_seconds"] >= 0
    assert entry["python_version"] == ".".join(map(str, sys.version_info[:3]))
    assert isinstance(entry["grammars"], dict)
    assert all(g.lower().replace("_", "-").startswith("tree-sitter") for g in entry["grammars"])
    assert entry["grammars"]["tree-sitter-standin"] == "0.3.0"  # the fixture's own, not the machine's
    assert entry["grammar_digests"].keys() == entry["grammars"].keys()
    assert all(re.fullmatch(r"[0-9a-f]{16}", d) for d in entry["grammar_digests"].values())
    assert "survey: not checked: git-ignored compiled files under packages/*/src" in \
        capsys.readouterr().out
    assert ma.run_survey(s["trees"], s["out"], root=s["root"], wait=s["wait"]) == 0
    assert len(s["calls"]) == 1 and "already surveyed" in capsys.readouterr().out


def test_survey_refuses_dirty_source_and_records_allow_dirty(survey_setup: dict[str, Any]) -> None:
    s = survey_setup
    src = s["root"] / "packages" / "hypergumbo_fakea" / "src" / "hypergumbo_fakea" / "__init__.py"
    src.write_text("x = 1\n")
    with pytest.raises(ma.Refusal, match=r"hypergumbo_fakea/__init__\.py"):
        ma.run_survey(s["trees"], s["out"], root=s["root"], wait=s["wait"])
    assert s["calls"] == []
    assert ma.run_survey(s["trees"], s["out"], root=s["root"], wait=s["wait"], allow_dirty=True) == 0
    assert json.loads((s["out"] / ma.MANIFEST).read_text())["trees"]["one"]["dirty"] is True
    # a dirty tree is never skipped: its content is not named by the commit
    assert ma.run_survey(s["trees"], s["out"], root=s["root"], wait=s["wait"], allow_dirty=True) == 0
    assert len(s["calls"]) == 2


@pytest.mark.parametrize("field,value", [("analyzer_identity", "f" * 16), ("tree_commit", "e" * 40),
                                         ("path", "/elsewhere"), ("flags", ["--other"]),
                                         ("commit", "d" * 40), ("python_version", "3.9.0"),
                                         ("grammars", {"tree-sitter-x": "9"}),
                                         ("grammar_digests", {"tree-sitter-x": "0" * 16})])
def test_a_done_tree_is_surveyed_again_when_anything_it_was_made_with_differs(
        survey_setup: dict[str, Any], field: str, value: Any) -> None:
    """Review: deleting any one of the skip's comparisons failed no test."""
    s = survey_setup
    assert ma.run_survey(s["trees"], s["out"], root=s["root"], wait=s["wait"]) == 0
    m = json.loads((s["out"] / ma.MANIFEST).read_text())
    m["trees"]["one"][field] = value
    (s["out"] / ma.MANIFEST).write_text(json.dumps(m))
    assert ma.run_survey(s["trees"], s["out"], root=s["root"], wait=s["wait"]) == 0
    assert len(s["calls"]) == 2


def test_a_change_during_the_survey_fails_the_tree(survey_setup: dict[str, Any],
                                                    monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    """Review L8: an edit during a long survey still made a clean row."""
    s = survey_setup
    src = s["root"] / "packages" / "hypergumbo_fakea" / "src" / "hypergumbo_fakea" / "late.py"
    edits = f"open({str(src)!r}, 'w').write('x = 1')"
    monkeypatch.setattr(ma, "survey_command", lambda py, path, out: [
        sys.executable, "-c", FAKE_SURVEY + "; " + edits, "--out", str(out)])
    assert ma.run_survey(s["trees"], s["out"], root=s["root"], wait=s["wait"]) == 1
    assert "changed during the survey; not recorded" in capsys.readouterr().out
    assert not (s["out"] / "one.json.gz").exists() and not (s["out"] / "one.json").exists()
    assert "one" not in json.loads((s["out"] / ma.MANIFEST).read_text() if (s["out"] / ma.MANIFEST).is_file()
                                   else '{"trees": {}}')["trees"]


def test_survey_refuses_to_mix_arms_in_one_directory(survey_setup: dict[str, Any]) -> None:
    s = survey_setup
    assert ma.run_survey(s["trees"], s["out"], root=s["root"], wait=s["wait"]) == 0
    other = s["trees"].with_name("other.txt")
    other.write_text(s["trees"].read_text() + "two swift /x\n")
    with pytest.raises(ma.Refusal, match="trees_sha256"):
        ma.run_survey(other, s["out"], root=s["root"], wait=s["wait"])


@pytest.mark.parametrize("code,said", [("sys.exit(3)", "exited 3"),
                                       ("import os, signal; os.kill(os.getpid(), signal.SIGKILL)",
                                        "not restarted")])
def test_a_failed_survey_stops_and_is_not_restarted(
        survey_setup: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str], code: str, said: str) -> None:
    s = survey_setup
    monkeypatch.setattr(ma, "survey_command",
                        lambda py, path, out: [sys.executable, "-c", "import sys; " + code])
    assert ma.run_survey(s["trees"], s["out"], root=s["root"], wait=s["wait"]) == 1
    assert said in capsys.readouterr().out
    assert "one" not in json.loads((s["out"] / ma.MANIFEST).read_text()
                                   if (s["out"] / ma.MANIFEST).exists() else '{"trees": {}}')["trees"]


def test_survey_command_shape() -> None:
    cmd = ma.survey_command("/py", "/r/t", Path("/o/t.json"))
    assert cmd == ["/py", "-m", "hypergumbo_core", "survey", "/r/t", "--backend", "tree-sitter",
                   "--no-sketch-fan-out", "--no-handler-slices", "--no-progress", "--out", "/o/t.json"]
    assert ma.checkout_root() == REPO_ROOT


def test_read_trees_refuses_malformed_and_duplicate_lines(tmp_path: Path) -> None:
    f = tmp_path / "t.txt"
    f.write_text("a swift\n")
    with pytest.raises(ma.Refusal, match="expected '<tree> <language> <path>'"):
        ma.read_trees(f)
    f.write_text("a swift /x\na rust /y\n")
    with pytest.raises(ma.Refusal, match="named twice"):
        ma.read_trees(f)


def test_git_failure_is_a_refusal(tmp_path: Path) -> None:
    with pytest.raises(ma.Refusal, match="git rev-parse"):
        ma._git(tmp_path, "rev-parse", "--verify", "no-such-ref")


# ------------------------------------------------------------------- main ---

def test_main_dispatches_and_turns_a_refusal_into_exit_2(
        tmp_path: Path, repo: Path, capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch) -> None:
    b = make_arm(tmp_path / "base", {"t": (NODES, [edge(S, D1, 10)])})
    n = make_arm(tmp_path / "new", {"t": (NODES, [edge(S, D1, 10), edge(S, D2, 20)])})
    assert ma.main(["compare", str(b), str(n), "--sample", "3"]) == 0
    assert "calls" in capsys.readouterr().out
    assert ma.main(["compare", str(b), str(tmp_path / "nothing")]) == 2
    assert "refused: " in capsys.readouterr().err
    trees = tmp_path / "trees.txt"
    trees.write_text("t swift /repo\n")
    monkeypatch.chdir(repo)
    _commit(repo, "docs/z.md", "z\n")
    assert ma.main(["covered", "HEAD~1..HEAD", str(n), "--trees-file", str(trees)]) == 0
    seen: dict[str, Any] = {}
    monkeypatch.setattr(ma, "run_survey", lambda tf, out, **kw: seen.update(kw) or 0)
    assert ma.main(["survey", str(trees), str(tmp_path / "o"), "--allow-dirty",
                    "--min-available-gb", "2", "--mem-wait-minutes", "1"]) == 0
    assert seen == {"allow_dirty": True, "min_gb": 2.0, "mem_wait_s": 60.0}


def test_the_probe_digests_a_grammar_rebuilt_under_the_same_version(tmp_path: Path) -> None:
    """Review 3 M2: the three grammars built from source are always 0.1.0, so a rebuild
    changed nothing the manifest recorded."""
    site = tmp_path / "site"
    pkg, info = site / "tree_sitter_fake", site / "tree_sitter_fake-0.1.0.dist-info"
    pkg.mkdir(parents=True)
    info.mkdir()
    (pkg / "__init__.py").write_text("LANGUAGE = 1\n")
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: tree-sitter-fake\nVersion: 0.1.0\n")
    (info / "RECORD").write_text("tree_sitter_fake/__init__.py,,\ntree_sitter_fake-0.1.0.dist-info/METADATA,,\n")

    def probe() -> tuple[str, str]:
        env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(site)}
        out = subprocess.run([sys.executable, "-c", ma.PROBE, "no.such.group"], env=env,
                             capture_output=True, text=True, check=True).stdout
        got = json.loads(out.strip().splitlines()[-1])
        return got["grammars"]["tree-sitter-fake"], got["grammar_digests"]["tree-sitter-fake"]
    version, first = probe()
    assert probe() == (version, first)  # control: the same files, the same digest
    (pkg / "__init__.py").write_text("LANGUAGE = 2\n")
    assert probe()[0] == "0.1.0" and probe()[1] != first


def test_arms_without_grammar_digests_are_refused(tmp_path: Path) -> None:
    es = [edge(S, D1, 10)]
    b = make_arm(tmp_path / "base", {"t": (NODES, es)})
    n = make_arm(tmp_path / "new", {"t": (NODES, es)})
    m = json.loads((n / ma.MANIFEST).read_text())
    del m["trees"]["t"]["grammar_digests"]
    (n / ma.MANIFEST).write_text(json.dumps(m))
    with pytest.raises(ma.Refusal, match="versions and digests"):
        ma.run_compare(b, n)


def test_survey_help_names_what_it_does_not_check(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        ma.main(["survey", "--help"])
    assert "Not checked: git-ignored compiled files under packages/*/src" in \
        " ".join(capsys.readouterr().out.split())
