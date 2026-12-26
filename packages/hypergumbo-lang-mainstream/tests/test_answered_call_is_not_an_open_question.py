# SPDX-License-Identifier: AGPL-3.0-or-later
"""A call a linker answered is not also reported as one nobody could resolve.

The Java analyzer cannot name the target of ``send(s)`` written in a subclass
whose superclass defines ``send``: it emits an unresolved edge to a
placeholder (a stub). The inherited-calls linker then resolves the call to
``Base.send`` and states which stub it consumed. ADR-0057 §14.2: the answered
stub is kept in the survey's ``superseded_stubs``, never in ``edges``, so no
reader takes it for an open question.

These tests run the pipeline ``hypergumbo survey`` runs, and then
``verify-claims``, on that program. No type backend is involved: the linker
alone answers the calls. With the stub left in the edge list, verify-claims
reported "a receiver whose type could not be determined" for ``send`` (the
net_send catalogue declares a method of that name) and exited 3 on a program
that sends nothing.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/finalize.py
from __future__ import annotations

import io
import json
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import build_parser, cmd_verify_claims, run_behavior_map

BASE = """\
public class Base {
    int count;
    protected void send(String s) { count += 1; }
    protected void close() { count = 0; }
}
"""

CHILD = """\
public class Child extends Base {
    void run(String s) {
        send(s);
        this.close();
    }
    static void drive(Child c, String s) {
        c.send(s);
        c.close();
    }
    public static void main(String[] args) {
        Child c = new Child();
        drive(c, "x");
        c.run("y");
    }
}
"""

CLAIMS = """\
claims:
  - id: no-net-send
    text: Nothing is sent over the network.
    constraint:
      boundary: net_send
      must_not_exist: true
"""


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("inherited_send")
    (root / "src").mkdir()
    (root / "src" / "Base.java").write_text(BASE)
    (root / "src" / "Child.java").write_text(CHILD)
    (root / "claims.yaml").write_text(CLAIMS)
    return root


@pytest.fixture(scope="module")
def survey(repo: Path, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    out = tmp_path_factory.mktemp("out") / "survey.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _marked(edge: dict[str, Any]) -> bool:
    return bool((edge.get("meta") or {}).get("superseded_by"))


def _callee(edge: dict[str, Any]) -> str:
    return (edge.get("meta") or {}).get("callee_name") or edge["dst"].split(":")[-2]


class TestTheSurvey:
    def test_the_linker_answered_the_inherited_calls(self, survey: dict[str, Any]) -> None:
        """Reach: without this the tests below would pass on a map with no stub."""
        answered = survey["superseded_stubs"]["edges"]
        assert {"send", "close"} <= {_callee(e) for e in answered}
        assert all(_marked(e) and e["is_resolved"] is False for e in answered)

    def test_no_answered_stub_is_left_in_the_edge_list(self, survey: dict[str, Any]) -> None:
        assert [e["id"] for e in survey["edges"] if _marked(e)] == []

    def test_every_answering_edge_is_in_the_edge_list(self, survey: dict[str, Any]) -> None:
        by_id = {e["id"]: e for e in survey["edges"]}
        for stub in survey["superseded_stubs"]["edges"]:
            answer = by_id[stub["meta"]["superseded_by"]]
            assert answer["is_resolved"] is True and answer["src"] == stub["src"]

    def test_a_placeholder_only_answered_stubs_used_is_not_a_node(
        self, survey: dict[str, Any],
    ) -> None:
        listed = {n["id"] for n in survey["nodes"]}
        used = {end for e in survey["edges"] for end in (e["src"], e["dst"])}
        kept_aside = survey["superseded_stubs"]["nodes"]
        assert kept_aside, "reach: the stubs' placeholders were retired with them"
        for node in kept_aside:
            assert node["kind"] == "external_symbol"
            assert node["id"] not in listed and node["id"] not in used

    def test_every_edge_end_is_still_a_node(self, survey: dict[str, Any]) -> None:
        listed = {n["id"] for n in survey["nodes"]}
        assert [e["id"] for e in survey["edges"]
                if e["src"] not in listed or e["dst"] not in listed] == []


class TestTheVerdict:
    def test_a_program_that_sends_nothing_is_confirmed_without_caveats(
        self, repo: Path,
    ) -> None:
        buf = io.StringIO()
        args = build_parser().parse_args(
            ["verify-claims", str(repo), "--claims", str(repo / "claims.yaml"), "--format", "json"]
        )
        with redirect_stdout(buf):
            cmd_verify_claims(args)
        (verdict,) = json.loads(buf.getvalue())["verdicts"]
        assert verdict["verdict"] == "confirmed"
        assert [c["kind"] for c in verdict.get("caveats", [])] == []
