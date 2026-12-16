# SPDX-License-Identifier: AGPL-3.0-or-later
"""WI-vogij: the ``repeat-finder`` read-view (structural-clone / refactoring leads).

Groups nodes by ``(language, shape_id)`` — a cluster of >=2 nodes is a set of
structural clones (same control-flow/nesting skeleton, differing only in names
and literals; spec §337/§342). This activates shape_id's one non-redundant
capability over ``fingerprint`` (ADR-0035 §1): clustering structural clones as
candidate copy-paste / extract-helper refactoring leads. Within-language only
(spec §6 shape_id; the language key enforces it).

Default filtering keeps signal dense: trivial clusters (representative
cyclomatic_complexity below ``--min-complexity``, default 2) are dropped, and
only production clones (>=2 production members) are the headline — test-only
clone clusters (parametrized tests are structurally identical by design) are a
labeled disclosure bucket shown with ``--include-tests``. Clusters rank by
duplication burden (member count * representative LOC).
"""

import argparse
import json
from pathlib import Path

import pytest

from hypergumbo_core.cli import cmd_repeat_finder
from hypergumbo_core.identity_schemes import SHAPE_ID_PREFIX


def _node(
    *,
    name: str,
    path: str,
    shape_id: str,
    kind: str = "function",
    language: str = "python",
    cc: int | None = 3,
    line_span: int = 10,
    start: int = 1,
    protocol_origin: str | None = None,
):
    n = {
        "id": f"{language}:{path}:{start}-{start + line_span - 1}:{name}:{kind}",
        "name": name,
        "kind": kind,
        "language": language,
        "path": path,
        "span": {"start_line": start, "end_line": start + line_span - 1},
        "shape_id": shape_id,
        "line_span": line_span,
    }
    if cc is not None:
        n["cyclomatic_complexity"] = cc
    if protocol_origin is not None:
        n["protocol_origin"] = protocol_origin
    return n


def _write_map(tmp_path: Path, nodes: list) -> Path:
    bm = {"schema_version": "0.2.3", "view": "behavior_map", "nodes": nodes, "edges": []}
    p = tmp_path / "survey.json"
    p.write_text(json.dumps(bm))
    return p


def _args(tmp_path: Path, bm: Path, **over):
    base = {
        "path": str(tmp_path), "input": str(bm), "format": "json",
        "min_complexity": 2, "include_tests": False, "limit": 20,
    }
    base.update(over)
    return argparse.Namespace(**base)


def _run_json(tmp_path: Path, nodes: list, capsys, **over) -> dict:
    bm = _write_map(tmp_path, nodes)
    rc = cmd_repeat_finder(_args(tmp_path, bm, **over))
    assert rc == 0
    out = capsys.readouterr().out
    return json.loads(out)


class TestRepeatFinderClustering:
    def test_production_clone_cluster_reported(self, tmp_path, capsys):
        nodes = [
            _node(name="serialize", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}aaaa"),
            _node(name="to_json", path="src/b.py", shape_id=f"{SHAPE_ID_PREFIX}aaaa"),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["summary"]["production_clusters"] == 1
        assert len(data["clusters"]) == 1
        c = data["clusters"][0]
        assert c["shape_id"] == f"{SHAPE_ID_PREFIX}aaaa"
        assert c["member_count"] == 2
        assert {m["name"] for m in c["members"]} == {"serialize", "to_json"}
        assert c["is_test_only"] is False

    def test_singletons_not_reported(self, tmp_path, capsys):
        nodes = [
            _node(name="only", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}unique1"),
            _node(name="lone", path="src/b.py", shape_id=f"{SHAPE_ID_PREFIX}unique2"),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["summary"]["production_clusters"] == 0
        assert data["clusters"] == []

    def test_different_shape_ids_dont_cluster(self, tmp_path, capsys):
        nodes = [
            _node(name="a", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}xx"),
            _node(name="b", path="src/b.py", shape_id=f"{SHAPE_ID_PREFIX}yy"),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["summary"]["production_clusters"] == 0

    def test_same_shape_different_language_dont_cluster(self, tmp_path, capsys):
        nodes = [
            _node(name="a", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}z", language="python"),
            _node(name="b", path="src/b.rb", shape_id=f"{SHAPE_ID_PREFIX}z", language="ruby"),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        # same shape_id but different language keys → two singletons → no cluster
        assert data["summary"]["production_clusters"] == 0

    def test_protocol_origin_synthetic_excluded(self, tmp_path, capsys):
        nodes = [
            _node(name="real", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}s"),
            _node(name="stub", path="src/b.py", shape_id=f"{SHAPE_ID_PREFIX}s",
                  protocol_origin="kafka"),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        # synthetic stand-in excluded → only 1 real member → no cluster
        assert data["summary"]["production_clusters"] == 0

    def test_non_clone_kinds_ignored(self, tmp_path, capsys):
        nodes = [
            _node(name="a", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}aaaa"),
            _node(name="b", path="src/b.py", shape_id=f"{SHAPE_ID_PREFIX}aaaa"),
            # a variable and a file node share the shape_id but are not
            # clone-relevant: neither kind is a class, a function or a method,
            # and neither carries a complexity figure (as in real output)
            _node(name="CONST", path="src/c.py", shape_id=f"{SHAPE_ID_PREFIX}aaaa",
                  kind="variable", cc=None),
            _node(name="file", path="src/d.py", shape_id=f"{SHAPE_ID_PREFIX}aaaa",
                  kind="file", cc=None),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["summary"]["production_clusters"] == 1
        assert data["clusters"][0]["member_count"] == 2

    def test_missing_shape_id_ignored(self, tmp_path, capsys):
        nodes = [
            _node(name="a", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}aaaa"),
            _node(name="b", path="src/b.py", shape_id=f"{SHAPE_ID_PREFIX}aaaa"),
            # no shape_id → not clusterable (e.g. body-less declaration)
            {"id": "python:src/e.py:1-3:noshape:function", "name": "noshape",
             "kind": "function", "language": "python", "path": "src/e.py",
             "span": {"start_line": 1, "end_line": 3}, "shape_id": None,
             "cyclomatic_complexity": 3, "line_span": 3},
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["summary"]["production_clusters"] == 1

    def test_missing_line_span_defaults(self, tmp_path, capsys):
        # nodes lacking line_span entirely → representative size falls back to 1
        nodes = [
            {"id": "python:src/a.py:1-1:a:function", "name": "a", "kind": "function",
             "language": "python", "path": "src/a.py",
             "span": {"start_line": 1, "end_line": 1}, "shape_id": f"{SHAPE_ID_PREFIX}nols",
             "cyclomatic_complexity": 3},
            {"id": "python:src/b.py:1-1:b:function", "name": "b", "kind": "function",
             "language": "python", "path": "src/b.py",
             "span": {"start_line": 1, "end_line": 1}, "shape_id": f"{SHAPE_ID_PREFIX}nols",
             "cyclomatic_complexity": 3},
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["clusters"][0]["line_span"] == 1
        assert data["clusters"][0]["duplication_burden"] == 2


class TestRepeatFinderFiltering:
    def test_trivial_cluster_filtered_by_default(self, tmp_path, capsys):
        nodes = [
            _node(name="stub_a", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}triv", cc=1),
            _node(name="stub_b", path="src/b.py", shape_id=f"{SHAPE_ID_PREFIX}triv", cc=1),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["summary"]["production_clusters"] == 0

    def test_trivial_cluster_included_with_min_complexity_1(self, tmp_path, capsys):
        nodes = [
            _node(name="stub_a", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}triv", cc=1),
            _node(name="stub_b", path="src/b.py", shape_id=f"{SHAPE_ID_PREFIX}triv", cc=1),
        ]
        data = _run_json(tmp_path, nodes, capsys, min_complexity=1)
        assert data["summary"]["production_clusters"] == 1

    def test_cc_absent_function_cluster_is_not_dropped_but_leaves_the_headline(
        self, tmp_path, capsys,
    ):
        """A function cluster whose complexity was not measured cannot be judged
        trivial, so it is not dropped; nor is it read as complex enough for the
        headline (owner ruling 3, 2026-12-13, WI-gifak): it is counted in the
        unknown-complexity bucket and shown with --include-unknown-complexity."""
        nodes = [
            _node(name="a", path="src/a.go", shape_id=f"{SHAPE_ID_PREFIX}nocc", language="go", cc=None),
            _node(name="b", path="src/b.go", shape_id=f"{SHAPE_ID_PREFIX}nocc", language="go", cc=None),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["summary"]["production_clusters"] == 0
        assert data["summary"]["unknown_complexity_clusters"] == 1
        assert data["clusters"] == []
        shown = _run_json(tmp_path, nodes, capsys, include_unknown_complexity=True)
        assert len(shown["clusters"]) == 1
        assert shown["clusters"][0]["cyclomatic_complexity"] is None
        assert shown["clusters"][0]["complexity_known"] is False


class TestRepeatFinderTestBucket:
    def test_test_only_cluster_hidden_by_default(self, tmp_path, capsys):
        nodes = [
            _node(name="TestA.test_x", path="tests/test_a.py", shape_id=f"{SHAPE_ID_PREFIX}t", kind="method"),
            _node(name="TestB.test_y", path="tests/test_b.py", shape_id=f"{SHAPE_ID_PREFIX}t", kind="method"),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["summary"]["production_clusters"] == 0
        assert data["summary"]["test_only_clusters"] == 1
        assert data["clusters"] == []

    def test_test_only_cluster_shown_with_flag(self, tmp_path, capsys):
        nodes = [
            _node(name="TestA.test_x", path="tests/test_a.py", shape_id=f"{SHAPE_ID_PREFIX}t", kind="method"),
            _node(name="TestB.test_y", path="tests/test_b.py", shape_id=f"{SHAPE_ID_PREFIX}t", kind="method"),
        ]
        data = _run_json(tmp_path, nodes, capsys, include_tests=True)
        assert data["summary"]["test_only_clusters"] == 1
        assert len(data["clusters"]) == 1
        assert data["clusters"][0]["is_test_only"] is True

    def test_mixed_cluster_with_two_production_members_is_production(self, tmp_path, capsys):
        nodes = [
            _node(name="a", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}m"),
            _node(name="b", path="src/b.py", shape_id=f"{SHAPE_ID_PREFIX}m"),
            _node(name="TestC.test_c", path="tests/test_c.py", shape_id=f"{SHAPE_ID_PREFIX}m", kind="method"),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["summary"]["production_clusters"] == 1
        c = data["clusters"][0]
        assert c["production_member_count"] == 2
        assert c["member_count"] == 3


class TestRepeatFinderRanking:
    def test_ranked_by_duplication_burden(self, tmp_path, capsys):
        nodes = [
            # cluster A: 2 members * 5 LOC = burden 10
            _node(name="a1", path="src/a1.py", shape_id=f"{SHAPE_ID_PREFIX}A", line_span=5),
            _node(name="a2", path="src/a2.py", shape_id=f"{SHAPE_ID_PREFIX}A", line_span=5),
            # cluster B: 3 members * 20 LOC = burden 60 (should rank first)
            _node(name="b1", path="src/b1.py", shape_id=f"{SHAPE_ID_PREFIX}B", line_span=20),
            _node(name="b2", path="src/b2.py", shape_id=f"{SHAPE_ID_PREFIX}B", line_span=20),
            _node(name="b3", path="src/b3.py", shape_id=f"{SHAPE_ID_PREFIX}B", line_span=20),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        shapes = [c["shape_id"] for c in data["clusters"]]
        assert shapes == [f"{SHAPE_ID_PREFIX}B", f"{SHAPE_ID_PREFIX}A"]
        assert data["clusters"][0]["duplication_burden"] == 60
        assert data["clusters"][1]["duplication_burden"] == 10


class TestRepeatFinderEnvelopeAndText:
    def test_json_envelope_shape(self, tmp_path, capsys):
        nodes = [
            _node(name="a", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}e"),
            _node(name="b", path="src/b.py", shape_id=f"{SHAPE_ID_PREFIX}e"),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["view"] == "repeat_finder"
        assert "schema_version" in data
        assert data["summary"]["languages"] == ["python"]
        assert data["summary"]["min_complexity"] == 2

    def test_text_output_no_clones(self, tmp_path, capsys):
        bm = _write_map(tmp_path, [_node(name="lone", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}x")])
        rc = cmd_repeat_finder(_args(tmp_path, bm, format="text"))
        assert rc == 0
        out = capsys.readouterr().out
        assert "No structural-clone clusters" in out

    def test_text_output_lists_cluster(self, tmp_path, capsys):
        nodes = [
            _node(name="serialize", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}aaaa"),
            _node(name="to_json", path="src/b.py", shape_id=f"{SHAPE_ID_PREFIX}aaaa"),
        ]
        bm = _write_map(tmp_path, nodes)
        rc = cmd_repeat_finder(_args(tmp_path, bm, format="text"))
        assert rc == 0
        out = capsys.readouterr().out
        assert "serialize" in out and "to_json" in out
        assert "extract-helper" in out
        assert "src/a.py" in out

    def test_text_hidden_test_bucket_note(self, tmp_path, capsys):
        nodes = [
            _node(name="TestA.t", path="tests/test_a.py", shape_id=f"{SHAPE_ID_PREFIX}t", kind="method"),
            _node(name="TestB.t", path="tests/test_b.py", shape_id=f"{SHAPE_ID_PREFIX}t", kind="method"),
        ]
        bm = _write_map(tmp_path, nodes)
        rc = cmd_repeat_finder(_args(tmp_path, bm, format="text"))
        assert rc == 0
        out = capsys.readouterr().out
        assert "test-only clone cluster" in out
        assert "--include-tests" in out

    def test_text_shows_tests_with_flag(self, tmp_path, capsys):
        nodes = [
            _node(name="TestA.t", path="tests/test_a.py", shape_id=f"{SHAPE_ID_PREFIX}t", kind="method"),
            _node(name="TestB.t", path="tests/test_b.py", shape_id=f"{SHAPE_ID_PREFIX}t", kind="method"),
        ]
        bm = _write_map(tmp_path, nodes)
        rc = cmd_repeat_finder(_args(tmp_path, bm, format="text", include_tests=True))
        assert rc == 0
        out = capsys.readouterr().out
        assert "Test-only clone clusters" in out

    def test_text_production_and_hidden_tests(self, tmp_path, capsys):
        nodes = [
            _node(name="a", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}p"),
            _node(name="b", path="src/b.py", shape_id=f"{SHAPE_ID_PREFIX}p"),
            _node(name="TestA.t", path="tests/test_a.py", shape_id=f"{SHAPE_ID_PREFIX}t", kind="method"),
            _node(name="TestB.t", path="tests/test_b.py", shape_id=f"{SHAPE_ID_PREFIX}t", kind="method"),
        ]
        bm = _write_map(tmp_path, nodes)
        rc = cmd_repeat_finder(_args(tmp_path, bm, format="text"))
        assert rc == 0
        out = capsys.readouterr().out
        assert "production clone cluster" in out
        assert "test-only clone cluster(s) hidden" in out

    def test_text_production_and_shown_tests(self, tmp_path, capsys):
        nodes = [
            _node(name="a", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}p"),
            _node(name="b", path="src/b.py", shape_id=f"{SHAPE_ID_PREFIX}p"),
            _node(name="TestA.t", path="tests/test_a.py", shape_id=f"{SHAPE_ID_PREFIX}t", kind="method"),
            _node(name="TestB.t", path="tests/test_b.py", shape_id=f"{SHAPE_ID_PREFIX}t", kind="method"),
        ]
        bm = _write_map(tmp_path, nodes)
        rc = cmd_repeat_finder(_args(tmp_path, bm, format="text", include_tests=True))
        assert rc == 0
        out = capsys.readouterr().out
        assert "production clone cluster" in out
        assert "Test-only clone clusters (1)" in out

    def test_text_limit_truncates(self, tmp_path, capsys):
        nodes = []
        for i in range(4):
            nodes.append(_node(name=f"a{i}", path=f"src/a{i}.py", shape_id=f"{SHAPE_ID_PREFIX}c{i}"))
            nodes.append(_node(name=f"b{i}", path=f"src/b{i}.py", shape_id=f"{SHAPE_ID_PREFIX}c{i}"))
        bm = _write_map(tmp_path, nodes)
        rc = cmd_repeat_finder(_args(tmp_path, bm, format="text", limit=2))
        assert rc == 0
        out = capsys.readouterr().out
        assert "and 2 more" in out

    def test_a_missing_input_is_refused_as_bad_input(self, tmp_path, capsys):
        """``SubstrateError``, which ``main`` maps to exit 2 (WI-nidun)."""
        from hypergumbo_core.survey_io import SubstrateError

        args = argparse.Namespace(
            path=str(tmp_path), input=str(tmp_path / "missing.json"),
            format="json", min_complexity=2, include_tests=False, limit=20,
        )
        with pytest.raises(SubstrateError, match="Input file not found"):
            cmd_repeat_finder(args)


# ---------------------------------------------------------------------------
# WI-gifak stage 1: what repeat-finder compares, and what it says it could not
# ---------------------------------------------------------------------------


def _bare(name: str, language: str | None, kind: str = "function", *, cc=3,
          path: str = "lib/a.ex", protocol_origin: str | None = None) -> dict:
    """A node with NO shape_id: its analyzer gave the callable none."""
    n = {"id": f"{language}:{path}:1-3:{name}:{kind}", "name": name, "kind": kind,
         "language": language, "path": path,
         "span": {"start_line": 1, "end_line": 3}, "shape_id": None,
         "cyclomatic_complexity": cc, "line_span": 3}
    if protocol_origin:
        n["protocol_origin"] = protocol_origin
    return n


class TestRepeatFinderSaysWhatItCouldNotCompare:
    """A language whose callables carry no shape is invisible to the command;
    "no clusters" must not read as "no duplicates" there (WI-gifak)."""

    def test_callables_without_a_shape_are_counted_per_language_and_kind(
        self, tmp_path, capsys,
    ):
        nodes = [
            _node(name="a", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}p"),
            _node(name="b", path="src/b.py", shape_id=f"{SHAPE_ID_PREFIX}p"),
            _bare("f1", "elixir"), _bare("f2", "elixir"), _bare("f3", "elixir"),
            _bare("Mod", "elixir", kind="class", cc=None),
            _node(name="m", path="src/c.ts", shape_id=f"{SHAPE_ID_PREFIX}t1",
                  language="typescript", kind="method"),
            _bare("iface_m", "typescript", kind="method", cc=None, path="src/i.ts"),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["summary"]["not_compared_no_shape"] == 5
        assert data["no_shape_groups"] == [
            {"language": "elixir", "kind": "function", "considered": 3, "no_shape": 3},
            {"language": "elixir", "kind": "class", "considered": 1, "no_shape": 1},
            {"language": "typescript", "kind": "method", "considered": 2, "no_shape": 1},
        ]

    def test_the_count_is_present_and_zero_when_everything_has_a_shape(
        self, tmp_path, capsys,
    ):
        nodes = [_node(name="a", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}p")]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["summary"]["not_compared_no_shape"] == 0
        assert data["no_shape_groups"] == []

    def test_stand_ins_and_non_code_kinds_are_not_counted(self, tmp_path, capsys):
        nodes = [
            _bare("route", "javascript", protocol_origin="http"),
            _bare("CONST", "elixir", kind="variable", cc=None),
            _bare("field", "java", kind="field", cc=None),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["summary"]["not_compared_no_shape"] == 0
        assert data["no_shape_groups"] == []

    def test_a_node_with_no_language_is_counted_under_null(self, tmp_path, capsys):
        data = _run_json(tmp_path, [_bare("index", None, path="conf/routes")], capsys)
        assert data["no_shape_groups"] == [
            {"language": None, "kind": "function", "considered": 1, "no_shape": 1},
        ]

    def test_the_text_always_says_how_many_were_not_compared(self, tmp_path, capsys):
        bm = _write_map(tmp_path, [_bare("f1", "elixir"), _bare("f2", "elixir")])
        assert cmd_repeat_finder(_args(tmp_path, bm, format="text")) == 0
        out = capsys.readouterr().out
        assert "Not compared, no shape: 2 of 2" in out
        assert "elixir function: 2 of 2 have no shape" in out

        bm = _write_map(tmp_path, [_node(name="a", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}p")])
        assert cmd_repeat_finder(_args(tmp_path, bm, format="text")) == 0
        assert "Not compared, no shape: 0 of 1" in capsys.readouterr().out


class TestRepeatFinderKinds:
    """Owner ruling 1 (2026-12-13): class, plus every node that carries a
    complexity figure, read from the node, not from a list of kind names."""

    def test_a_constructor_with_a_complexity_figure_clusters(self, tmp_path, capsys):
        nodes = [
            _node(name="A", path="src/A.java", shape_id=f"{SHAPE_ID_PREFIX}k",
                  language="java", kind="constructor"),
            _node(name="B", path="src/B.java", shape_id=f"{SHAPE_ID_PREFIX}k",
                  language="java", kind="constructor"),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["summary"]["production_clusters"] == 1
        assert data["clusters"][0]["kinds"] == ["constructor"]

    @pytest.mark.parametrize("kind", ["getter", "setter", "subscript"])
    def test_other_kinds_with_a_complexity_figure_cluster(self, kind, tmp_path, capsys):
        nodes = [
            _node(name="x", path="src/a.ts", shape_id=f"{SHAPE_ID_PREFIX}g",
                  language="typescript", kind=kind),
            _node(name="y", path="src/b.ts", shape_id=f"{SHAPE_ID_PREFIX}g",
                  language="typescript", kind=kind),
        ]
        assert _run_json(tmp_path, nodes, capsys)["summary"]["production_clusters"] == 1

    def test_a_shaped_property_without_a_complexity_figure_is_not_compared(
        self, tmp_path, capsys,
    ):
        nodes = [
            _node(name="x", path="src/a.swift", shape_id=f"{SHAPE_ID_PREFIX}q",
                  language="swift", kind="property", cc=None),
            _node(name="y", path="src/b.swift", shape_id=f"{SHAPE_ID_PREFIX}q",
                  language="swift", kind="property", cc=None),
        ]
        data = _run_json(tmp_path, nodes, capsys, include_unknown_complexity=True)
        assert data["summary"]["production_clusters"] == 0
        assert data["summary"]["unknown_complexity_clusters"] == 0

    def test_a_class_cluster_stays_in_the_headline_without_a_complexity_figure(
        self, tmp_path, capsys,
    ):
        """A class cluster with no complexity figure (every language's but
        Python's) stays in the headline: ruling 3 leaves classes as they were
        (a Prisma model is a class)."""
        nodes = [
            _node(name="User", path="a.prisma", shape_id=f"{SHAPE_ID_PREFIX}m",
                  language="prisma", kind="class", cc=None),
            _node(name="Post", path="b.prisma", shape_id=f"{SHAPE_ID_PREFIX}m",
                  language="prisma", kind="class", cc=None),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["summary"]["production_clusters"] == 1
        assert data["summary"]["unknown_complexity_clusters"] == 0
        assert data["clusters"][0]["complexity_known"] is False


class TestRepeatFinderUnknownComplexityText:
    def _nodes(self):
        return [
            _node(name="a", path="src/a.qml", shape_id=f"{SHAPE_ID_PREFIX}u",
                  language="qml", cc=None),
            _node(name="b", path="src/b.qml", shape_id=f"{SHAPE_ID_PREFIX}u",
                  language="qml", cc=None),
        ]

    def test_hidden_with_a_labelled_line(self, tmp_path, capsys):
        bm = _write_map(tmp_path, self._nodes())
        assert cmd_repeat_finder(_args(tmp_path, bm, format="text")) == 0
        out = capsys.readouterr().out
        assert "1 function/method cluster(s) of unknown complexity hidden" in out
        assert "--include-unknown-complexity" in out

    def test_shown_with_the_flag(self, tmp_path, capsys):
        bm = _write_map(tmp_path, self._nodes())
        assert cmd_repeat_finder(
            _args(tmp_path, bm, format="text", include_unknown_complexity=True)
        ) == 0
        out = capsys.readouterr().out
        assert "Clusters of unknown complexity (1)" in out
        assert "src/a.qml" in out


def test_the_view_carries_its_own_schema_version(tmp_path, capsys) -> None:
    """The view's wire shape changed on its own (new keys, a new bucket), so it
    left the shared read-view placeholder (schema.py's rule)."""
    from hypergumbo_core.schema import REPEAT_FINDER_SCHEMA_VERSION

    data = _run_json(tmp_path, [], capsys)
    assert data["schema_version"] == REPEAT_FINDER_SCHEMA_VERSION == "0.2.0"


def test_the_flag_is_on_the_command_line() -> None:
    from hypergumbo_core.cli import build_parser

    args = build_parser().parse_args(
        ["repeat-finder", ".", "--include-unknown-complexity"]
    )
    assert args.include_unknown_complexity is True


class TestRepeatFinderReviewFindings:
    """Bucket order, member order, and nodes with a shape but no language."""

    def test_a_test_only_cluster_of_unknown_complexity_is_a_test_cluster(
        self, tmp_path, capsys,
    ):
        nodes = [
            _node(name="a", path="tests/test_a.go", language="go",
                  shape_id=f"{SHAPE_ID_PREFIX}t", cc=None),
            _node(name="b", path="tests/test_b.go", language="go",
                  shape_id=f"{SHAPE_ID_PREFIX}t", cc=None),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["summary"]["test_only_clusters"] == 1
        assert data["summary"]["unknown_complexity_clusters"] == 0
        shown = _run_json(tmp_path, nodes, capsys, include_unknown_complexity=True)
        assert shown["clusters"] == []  # the unknown switch does not show tests
        tests = _run_json(tmp_path, nodes, capsys, include_tests=True)
        assert [c["is_test_only"] for c in tests["clusters"]] == [True]

    def test_the_bucket_does_not_depend_on_member_order(self, tmp_path, capsys):
        fn = _node(name="f", path="src/a.dart", language="dart",
                   shape_id=f"{SHAPE_ID_PREFIX}x", cc=None)
        ctor = _node(name="C", path="src/b.dart", language="dart",
                     shape_id=f"{SHAPE_ID_PREFIX}x", kind="constructor", cc=1)
        for order in ([fn, ctor], [ctor, fn]):
            data = _run_json(tmp_path, order, capsys)
            # the one figure a member carries (1) is the cluster's: trivial
            assert data["summary"]["production_clusters"] == 0
            assert data["summary"]["unknown_complexity_clusters"] == 0
        for order in ([fn, ctor], [ctor, fn]):
            data = _run_json(tmp_path, order, capsys, min_complexity=1)
            assert data["summary"]["production_clusters"] == 1
            assert data["clusters"][0]["cyclomatic_complexity"] == 1

    def test_a_shaped_node_without_a_language_is_counted(self, tmp_path, capsys):
        nodes = [
            _node(name="a", path="src/a.x", language=None,
                  shape_id=f"{SHAPE_ID_PREFIX}n", cc=5),
            _node(name="b", path="src/b.x", language=None,
                  shape_id=f"{SHAPE_ID_PREFIX}n", cc=5),
        ]
        data = _run_json(tmp_path, nodes, capsys)
        assert data["summary"]["not_compared_no_language"] == 2
        assert data["summary"]["not_compared_no_shape"] == 0
        assert data["clusters"] == []
        bm = _write_map(tmp_path, nodes)
        assert cmd_repeat_finder(_args(tmp_path, bm, format="text")) == 0
        out = capsys.readouterr().out
        assert "Not compared, no language: 2 with a shape but no language" in out

    def test_no_language_line_is_absent_when_every_node_has_one(self, tmp_path, capsys):
        nodes = [_node(name="a", path="src/a.py", shape_id=f"{SHAPE_ID_PREFIX}q")]
        bm = _write_map(tmp_path, nodes)
        assert cmd_repeat_finder(_args(tmp_path, bm, format="text")) == 0
        assert "no language" not in capsys.readouterr().out
        assert _run_json(tmp_path, nodes, capsys)["summary"]["not_compared_no_language"] == 0
