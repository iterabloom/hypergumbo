# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for dead-code-maybe subcommand."""

import json
from pathlib import Path
from typing import Any, ClassVar

import pytest

from hypergumbo_core.cli import cmd_dead_code_maybe
from hypergumbo_core.schema import DEAD_CODE_MAYBE_SCHEMA_VERSION


def _with_call_evidence(nodes: list, edges: list) -> list:
    """``edges`` plus one ``calls`` edge onto each (language, kind) group of
    callables that has none.

    ``dead-code-maybe`` reports an unreached callable only where the run
    holds a call edge onto some callable of its language and kind (the rule
    and its own tests: ``test_dead_code_call_evidence.py``). The tests in
    this file are about what happens AFTER that question, so their fixtures
    answer it yes. The edge comes from a file the map has no node for: it is
    no seed and reaches nothing, so it changes the evidence and nothing else.
    """
    groups: dict[tuple, str] = {}
    for n in nodes:
        if n.get("kind") in ("function", "method") and not n.get("protocol_origin"):
            groups.setdefault((n.get("language") or "", n["kind"]), n["id"])
    by_id = {n["id"]: n for n in nodes}
    for e in edges:
        dst = by_id.get(e.get("dst"))
        if e.get("type") in ("calls", "instantiates") and dst is not None:
            groups.pop((dst.get("language") or "", dst.get("kind")), None)
    return [
        *edges,
        *(
            {"type": "calls", "src": f"{lang}:evidence.src:1-1:file:file", "dst": dst}
            for (lang, _kind), dst in groups.items()
        ),
    ]


def _make_behavior_map(tmp_path: Path, nodes: list, edges: list) -> Path:
    """Write a behavior map JSON and return its path."""
    bm = {
        "schema_version": "0.2.3", "nodes": nodes,
        "edges": _with_call_evidence(nodes, edges),
    }
    p = tmp_path / "hg.json"
    p.write_text(json.dumps(bm))
    return p


class TestDeadCodeMaybe:
    """Tests for the dead-code-maybe subcommand."""

    def test_finds_unreachable_function(self, tmp_path: Path) -> None:
        """Functions not reachable from any entrypoint are flagged as dead."""
        import argparse

        nodes = [
            {"id": "py:app.py:1-5:GET /api:route", "name": "api", "kind": "function",
             "language": "python", "path": "app.py", "span": {"start_line": 1, "end_line": 5},
             "meta": {"route_path": "/api", "http_method": "GET", "framework_role": "route"}},
            {"id": "py:app.py:7-10:helper:function", "name": "helper", "kind": "function",
             "language": "python", "path": "app.py", "span": {"start_line": 7, "end_line": 10}},
            {"id": "py:app.py:12-20:orphan:function", "name": "orphan", "kind": "function",
             "language": "python", "path": "app.py", "span": {"start_line": 12, "end_line": 20}},
        ]
        edges = [
            {"type": "calls", "src": "py:app.py:1-5:GET /api:route",
             "dst": "py:app.py:7-10:helper:function"},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, edges)

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
        )
        # Redirect stdout to capture output
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            result = cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        assert result == 0
        output = json.loads(captured.getvalue())
        dead_names = {d["name"] for d in output.get("dead_candidates", [])}
        # orphan is not reachable from main → dead
        assert "orphan" in dead_names
        # helper IS reachable from main → NOT dead
        assert "helper" not in dead_names
        # dead-code-maybe JSON carries the schema envelope (INV-fipol).
        # This view has its own schema-version constant rather than the
        # shared read-view placeholder because its wire shape differs — the
        # escape hatch schema.py documents (WI-jozah). Asserted against the
        # constant, never a literal — a literal is a second home for a
        # single-sourced value.
        assert output["schema_version"] == DEAD_CODE_MAYBE_SCHEMA_VERSION
        assert output["view"] == "dead_code_maybe"

    def test_all_reachable_returns_empty(self, tmp_path: Path) -> None:
        """When all functions are reachable, dead list is empty."""
        import argparse

        nodes = [
            {"id": "py:app.py:1-5:GET /api:route", "name": "api", "kind": "function",
             "language": "python", "path": "app.py", "span": {"start_line": 1, "end_line": 5},
             "meta": {"route_path": "/api", "http_method": "GET", "framework_role": "route"}},
            {"id": "py:app.py:7-10:helper:function", "name": "helper", "kind": "function",
             "language": "python", "path": "app.py", "span": {"start_line": 7, "end_line": 10}},
        ]
        edges = [
            {"type": "calls", "src": "py:app.py:1-5:GET /api:route",
             "dst": "py:app.py:7-10:helper:function"},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, edges)

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            result = cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        assert result == 0
        output = json.loads(captured.getvalue())
        assert len(output.get("dead_candidates", [])) == 0

    def test_text_format_output(self, tmp_path: Path) -> None:
        """Text format includes summary and dead function list."""
        import argparse

        nodes = [
            {"id": "py:app.py:1-5:GET /api:route", "name": "api", "kind": "function",
             "language": "python", "path": "app.py", "span": {"start_line": 1, "end_line": 5},
             "meta": {"route_path": "/api", "http_method": "GET", "framework_role": "route"}},
            {"id": "py:app.py:12-20:orphan:function", "name": "orphan", "kind": "function",
             "language": "python", "path": "app.py", "span": {"start_line": 12, "end_line": 20},
             "line_span": 9},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, [])

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="text",
            seeds="entrypoints", min_confidence=0.0,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            result = cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        text = captured.getvalue()
        assert "orphan" in text
        assert result == 0

    def test_excludes_test_files(self, tmp_path: Path) -> None:
        """Functions in test files are excluded from dead-code analysis."""
        import argparse

        nodes = [
            {"id": "py:app.py:1-5:GET /api:route", "name": "api", "kind": "function",
             "language": "python", "path": "app.py", "span": {"start_line": 1, "end_line": 5},
             "meta": {"route_path": "/api", "http_method": "GET", "framework_role": "route"}},
            {"id": "py:app.py:7-10:handler:function", "name": "handler", "kind": "function",
             "language": "python", "path": "app.py", "span": {"start_line": 7, "end_line": 10}},
            {"id": "py:tests/test_app.py:1-5:test_main:function", "name": "test_main",
             "kind": "function", "language": "python", "path": "tests/test_app.py",
             "span": {"start_line": 1, "end_line": 5}},
        ]
        edges = [
            {"type": "calls", "src": "py:app.py:1-5:GET /api:route",
             "dst": "py:app.py:7-10:handler:function"},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, edges)

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        dead_names = {d["name"] for d in output.get("dead_candidates", [])}
        # Test functions should not appear in dead list
        assert "test_main" not in dead_names

    def test_no_production_functions(self, tmp_path: Path) -> None:
        """Returns 0 with message when only test/non-callable nodes exist."""
        import argparse

        nodes = [
            {"id": "py:tests/test.py:1-5:test_fn:function", "name": "test_fn",
             "kind": "function", "language": "python", "path": "tests/test.py",
             "span": {"start_line": 1, "end_line": 5}},
            {"id": "py:app.py:1-5:MyClass:class", "name": "MyClass",
             "kind": "class", "language": "python", "path": "app.py",
             "span": {"start_line": 1, "end_line": 5}},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, [])

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
        )
        import io
        import sys
        captured_err = io.StringIO()
        old_stderr = sys.stderr
        sys.stderr = captured_err
        try:
            result = cmd_dead_code_maybe(args)
        finally:
            sys.stderr = old_stderr

        assert result == 0

    def test_input_file_not_found(self, tmp_path: Path) -> None:
        """A missing explicit input raises ``SubstrateError``, which ``main``
        maps to exit 2 (WI-nidun)."""
        import argparse

        from hypergumbo_core.survey_io import SubstrateError

        args = argparse.Namespace(
            path=str(tmp_path), input="/nonexistent/path.json", format="json",
            seeds="entrypoints", min_confidence=0.0,
        )
        with pytest.raises(SubstrateError, match="Input file not found"):
            cmd_dead_code_maybe(args)

    def test_text_no_dead_code(self, tmp_path: Path) -> None:
        """Text format shows 'no dead functions' when everything is reachable."""
        import argparse

        nodes = [
            {"id": "py:app.py:1-5:GET /health:route", "name": "health", "kind": "function",
             "language": "python", "path": "app.py", "span": {"start_line": 1, "end_line": 5},
             "meta": {"route_path": "/health", "http_method": "GET", "framework_role": "route"}},
            {"id": "py:app.py:7-10:handler:function", "name": "handler", "kind": "function",
             "language": "python", "path": "app.py", "span": {"start_line": 7, "end_line": 10}},
        ]
        edges = [
            {"type": "calls", "src": "py:app.py:1-5:GET /health:route",
             "dst": "py:app.py:7-10:handler:function"},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, edges)

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="text",
            seeds="entrypoints", min_confidence=0.0,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        assert "No potentially dead functions" in captured.getvalue()

    def test_dispatches_to_makes_impl_reachable(self, tmp_path: Path) -> None:
        """Interface dispatch edges make concrete implementations reachable.

        In Go/Java, calling an interface method dispatches to concrete
        implementations via dispatches_to edges.  The BFS must follow these
        edges so that implementations like Notifier.Notify are NOT flagged
        as dead code.
        """
        import argparse

        nodes = [
            # Entrypoint: main
            {"id": "go:main.go:1-10:main:function", "name": "main",
             "kind": "function", "language": "go", "path": "main.go",
             "span": {"start_line": 1, "end_line": 10},
             "meta": {"is_main": True, "framework_role": "route"}},
            # Interface method
            {"id": "go:notify.go:5-5:Notifier.Notify:method", "name": "Notifier.Notify",
             "kind": "method", "language": "go", "path": "notify.go",
             "span": {"start_line": 5, "end_line": 5}},
            # Concrete implementation
            {"id": "go:slack.go:10-50:Notifier.Notify:method", "name": "Notifier.Notify",
             "kind": "method", "language": "go", "path": "slack.go",
             "span": {"start_line": 10, "end_line": 50}},
            # Unreachable function (truly dead)
            {"id": "go:orphan.go:1-20:orphan:function", "name": "orphan",
             "kind": "function", "language": "go", "path": "orphan.go",
             "span": {"start_line": 1, "end_line": 20}},
        ]
        edges = [
            # main calls interface method
            {"type": "calls", "src": "go:main.go:1-10:main:function",
             "dst": "go:notify.go:5-5:Notifier.Notify:method"},
            # Interface dispatches to concrete impl
            {"type": "dispatches_to",
             "src": "go:notify.go:5-5:Notifier.Notify:method",
             "dst": "go:slack.go:10-50:Notifier.Notify:method"},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, edges)

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        dead_names = {d["name"] for d in output.get("dead_candidates", [])}
        # Slack Notifier.Notify IS reachable via dispatches_to → NOT dead
        dead_ids = {d["id"] for d in output.get("dead_candidates", [])}
        assert "go:slack.go:10-50:Notifier.Notify:method" not in dead_ids
        # orphan is truly unreachable → dead
        assert "orphan" in dead_names

    def test_routes_to_makes_handler_reachable(self, tmp_path: Path) -> None:
        """Route registration edges make handlers reachable.

        HTTP route registrations emit dispatches_to edges with
        meta['dispatch_kind']='route'.  The BFS must follow them so that
        route handlers are not flagged as dead.
        """
        import argparse

        nodes = [
            {"id": "go:main.go:1-10:main:function", "name": "main",
             "kind": "function", "language": "go", "path": "main.go",
             "span": {"start_line": 1, "end_line": 10},
             "meta": {"is_main": True, "framework_role": "route"}},
            # Route registration node
            {"id": "go:routes.go:5-5:GET /api:route", "name": "GET /api",
             "kind": "function", "language": "go", "path": "routes.go",
             "span": {"start_line": 5, "end_line": 5},
             "meta": {"route_path": "/api", "http_method": "GET", "framework_role": "route"}},
            # Handler function
            {"id": "go:handler.go:10-40:handleAPI:function", "name": "handleAPI",
             "kind": "function", "language": "go", "path": "handler.go",
             "span": {"start_line": 10, "end_line": 40}},
        ]
        edges = [
            {"type": "calls", "src": "go:main.go:1-10:main:function",
             "dst": "go:routes.go:5-5:GET /api:route"},
            # Route registration: dispatches_to +
            # meta['dispatch_kind']='route' (WI-vasik-jofiv)
            {"type": "dispatches_to", "src": "go:routes.go:5-5:GET /api:route",
             "dst": "go:handler.go:10-40:handleAPI:function",
             "meta": {"dispatch_kind": "route", "framework_role": "route"}},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, edges)

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        dead_ids = {d["id"] for d in output.get("dead_candidates", [])}
        assert "go:handler.go:10-40:handleAPI:function" not in dead_ids

    def test_wraps_makes_inner_reachable(self, tmp_path: Path) -> None:
        """Middleware wrapper edges make inner handlers reachable.

        Go route registrations with middleware wrappers emit wraps edges.
        The BFS must follow them.
        """
        import argparse

        nodes = [
            {"id": "go:main.go:1-10:main:function", "name": "main",
             "kind": "function", "language": "go", "path": "main.go",
             "span": {"start_line": 1, "end_line": 10},
             "meta": {"is_main": True, "framework_role": "route"}},
            # Wrapper function
            {"id": "go:middleware.go:5-15:authWrap:function", "name": "authWrap",
             "kind": "function", "language": "go", "path": "middleware.go",
             "span": {"start_line": 5, "end_line": 15}},
            # Inner handler
            {"id": "go:api.go:20-50:query:function", "name": "query",
             "kind": "function", "language": "go", "path": "api.go",
             "span": {"start_line": 20, "end_line": 50}},
        ]
        edges = [
            {"type": "calls", "src": "go:main.go:1-10:main:function",
             "dst": "go:middleware.go:5-15:authWrap:function"},
            {"type": "wraps", "src": "go:middleware.go:5-15:authWrap:function",
             "dst": "go:api.go:20-50:query:function"},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, edges)

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        dead_ids = {d["id"] for d in output.get("dead_candidates", [])}
        assert "go:api.go:20-50:query:function" not in dead_ids

    def test_cross_language_string_collision(self, tmp_path: Path) -> None:
        """Dead candidates with names matching string literals in other-language
        files get a cross_language_hits annotation."""
        import argparse

        # Create a Go function and a Python file that references its name
        go_dir = tmp_path / "pkg"
        go_dir.mkdir()
        (go_dir / "handler.go").write_text(
            'package pkg\nfunc HandleUser() {}\n'
        )
        py_file = tmp_path / "app.py"
        py_file.write_text(
            'import requests\nrequests.get("/api/HandleUser")\n'
        )

        nodes = [
            {"id": "go:pkg/handler.go:2-2:HandleUser:function",
             "name": "HandleUser", "kind": "function",
             "language": "go", "path": "pkg/handler.go",
             "span": {"start_line": 2, "end_line": 2}},
            {"id": "py:app.py:1-2:main:function",
             "name": "main", "kind": "function",
             "language": "python", "path": "app.py",
             "span": {"start_line": 1, "end_line": 2},
             "meta": {"is_main": True, "framework_role": "route"}},
        ]
        edges: list = []
        bm_path = _make_behavior_map(tmp_path, nodes, edges)

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        dead = output.get("dead_candidates", [])
        handler = next((d for d in dead if d["name"] == "HandleUser"), None)
        assert handler is not None, "HandleUser should be dead (no edges)"
        hits = handler.get("cross_language_hits", 0)
        assert hits >= 1, (
            f"HandleUser appears as string in app.py (Python) but "
            f"cross_language_hits={hits}"
        )

    def test_cross_language_skips_short_names(self, tmp_path: Path) -> None:
        """Names shorter than 4 chars are skipped (too many false positives)."""
        import argparse

        (tmp_path / "app.py").write_text('print("foo")\n')
        nodes = [
            {"id": "go:x.go:1-1:Run:function", "name": "Run", "kind": "function",
             "language": "go", "path": "x.go",
             "span": {"start_line": 1, "end_line": 1}},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, [])
        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout
        output = json.loads(captured.getvalue())
        dead = output["dead_candidates"]
        assert len(dead) == 1
        # "Run" is 3 chars → skipped, hits should be 0
        assert dead[0]["cross_language_hits"] == 0

    def test_cross_language_no_candidates_returns_empty(self, tmp_path: Path) -> None:
        """When all functions are reachable, no collision scan needed."""
        import argparse

        nodes = [
            {"id": "py:app.py:1-5:GET /api:route", "name": "api", "kind": "function",
             "language": "python", "path": "app.py",
             "span": {"start_line": 1, "end_line": 5},
             "meta": {"route_path": "/api", "http_method": "GET", "framework_role": "route"}},
            {"id": "py:app.py:7-10:handler:function", "name": "handler",
             "kind": "function", "language": "python", "path": "app.py",
             "span": {"start_line": 7, "end_line": 10}},
        ]
        edges = [
            {"type": "calls", "src": "py:app.py:1-5:GET /api:route",
             "dst": "py:app.py:7-10:handler:function"},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, edges)
        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout
        output = json.loads(captured.getvalue())
        assert output["summary"]["dead_candidates"] == 0

    def test_cross_language_skips_hidden_and_unknown_ext(self, tmp_path: Path) -> None:
        """Hidden directories and unknown file extensions are skipped."""
        import argparse

        # Create a subdir for the repo to separate from the behavior map
        repo = tmp_path / "repo"
        repo.mkdir()
        # Create a hidden dir and a .dat file
        hidden = repo / ".hidden"
        hidden.mkdir()
        (hidden / "secret.py").write_text('HandleUser = True\n')
        (repo / "data.dat").write_text('HandleUser\n')

        nodes = [
            {"id": "go:pkg/handler.go:2-2:HandleUser:function",
             "name": "HandleUser", "kind": "function",
             "language": "go", "path": "pkg/handler.go",
             "span": {"start_line": 2, "end_line": 2}},
        ]
        bm_path = _make_behavior_map(repo, nodes, [])
        args = argparse.Namespace(
            path=str(repo), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout
        output = json.loads(captured.getvalue())
        dead = output["dead_candidates"]
        assert len(dead) == 1
        # .hidden dir skipped, .dat has unknown extension
        # (the hg.json file is .json which maps to "config" not "go",
        #  but we check cand_lang != file_lang and go != config → would hit)
        # So we expect 1 hit from hg.json itself containing "HandleUser"
        # This is a known limitation — the behavior map JSON is scanned.
        # The real-world impact is negligible since JSON config files
        # don't represent cross-language references.
        assert dead[0]["cross_language_hits"] <= 1

    def test_exclude_annotated_drops_framework_candidates(self, tmp_path: Path) -> None:
        """--exclude-annotated drops candidates with decorators/annotations/concepts."""
        import argparse

        nodes = [
            {"id": "py:app.py:1-5:GET /api:route", "name": "api", "kind": "function",
             "language": "python", "path": "app.py",
             "span": {"start_line": 1, "end_line": 5},
             "meta": {"route_path": "/api", "http_method": "GET", "framework_role": "route"}},
            # Has concepts → should be EXCLUDED by --exclude-annotated
            {"id": "go:main.go:10-20:libFunc:function", "name": "libFunc",
             "kind": "function", "language": "go", "path": "main.go",
             "span": {"start_line": 10, "end_line": 20},
             "meta": {"decorators": ["@deprecated"]}},
            # No concepts/decorators/annotations → should be KEPT
            {"id": "go:main.go:30-40:plainFunc:function", "name": "plainFunc",
             "kind": "function", "language": "go", "path": "main.go",
             "span": {"start_line": 30, "end_line": 40}},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, [])

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
            exclude_annotated=True,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        dead_names = {d["name"] for d in output["dead_candidates"]}
        # plainFunc has no annotations → kept
        assert "plainFunc" in dead_names
        # libFunc has concepts → excluded
        assert "libFunc" not in dead_names

    def test_exclude_annotated_propagates_from_class(self, tmp_path: Path) -> None:
        """Class-level annotations propagate to contained methods for exclusion (WI-rumij)."""
        import argparse

        nodes = [
            # Class annotated with @RestController (Spring registration pattern)
            {"id": "java:UserController.java:1-30:UserController:class",
             "name": "UserController", "kind": "class", "language": "java",
             "path": "UserController.java",
             "span": {"start_line": 1, "end_line": 30},
             "meta": {"annotations": ["@RestController", "@RequestMapping"], "framework_role": "route"}},
            # Handler method with no own annotations (framework-dispatched)
            {"id": "java:UserController.java:5-10:listUsers:method",
             "name": "listUsers", "kind": "method", "language": "java",
             "path": "UserController.java",
             "span": {"start_line": 5, "end_line": 10},
             "meta": {"framework_role": "route"}},
            # Plain function with no parent class → kept
            {"id": "java:Util.java:1-5:orphan:method",
             "name": "orphan", "kind": "method", "language": "java",
             "path": "Util.java",
             "span": {"start_line": 1, "end_line": 5}},
        ]
        edges = [
            # Class contains the handler method
            {"id": "e1", "src": "java:UserController.java:1-30:UserController:class",
             "dst": "java:UserController.java:5-10:listUsers:method",
             "type": "contains", "line": 5, "confidence": 1.0},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, edges)

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
            exclude_annotated=True,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        dead_names = {d["name"] for d in output["dead_candidates"]}
        # listUsers is inside annotated class → excluded
        assert "listUsers" not in dead_names
        # orphan has no parent class with annotations → kept
        assert "orphan" in dead_names

    def test_exclude_annotated_class_decorators_propagate(self, tmp_path: Path) -> None:
        """Class-level decorators (Python-style) also propagate to methods."""
        import argparse

        nodes = [
            {"id": "py:views.py:1-30:UserView:class",
             "name": "UserView", "kind": "class", "language": "python",
             "path": "views.py",
             "span": {"start_line": 1, "end_line": 30},
             "meta": {"decorators": ["@register_view"], "framework_role": "route"}},
            {"id": "py:views.py:5-10:get:method",
             "name": "get", "kind": "method", "language": "python",
             "path": "views.py",
             "span": {"start_line": 5, "end_line": 10},
             "meta": {"framework_role": "route"}},
        ]
        edges = [
            {"id": "e1", "src": "py:views.py:1-30:UserView:class",
             "dst": "py:views.py:5-10:get:method",
             "type": "contains", "line": 5, "confidence": 1.0},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, edges)

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
            exclude_annotated=True,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        dead_names = {d["name"] for d in output["dead_candidates"]}
        assert "get" not in dead_names

    def test_exclude_annotated_unannotated_class_allows_method(self, tmp_path: Path) -> None:
        """Method in a plain class with no annotations is kept when unreachable."""
        import argparse

        nodes = [
            {"id": "java:Plain.java:1-30:Plain:class",
             "name": "Plain", "kind": "class", "language": "java",
             "path": "Plain.java",
             "span": {"start_line": 1, "end_line": 30}},
            {"id": "java:Plain.java:5-10:doWork:method",
             "name": "doWork", "kind": "method", "language": "java",
             "path": "Plain.java",
             "span": {"start_line": 5, "end_line": 10}},
        ]
        edges = [
            {"id": "e1", "src": "java:Plain.java:1-30:Plain:class",
             "dst": "java:Plain.java:5-10:doWork:method",
             "type": "contains", "line": 5, "confidence": 1.0},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, edges)

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
            exclude_annotated=True,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        dead_names = {d["name"] for d in output["dead_candidates"]}
        assert "doWork" in dead_names

    def test_exclude_annotated_a_languages_own_attribute_is_no_signal(
        self, tmp_path: Path,
    ) -> None:
        """A Swift attribute the language defines (``@available``,
        ``@usableFromInline``, ``@inlinable``, ``@_spi``) registers nothing,
        on the candidate or on its type; a macro (``@Reducer``) may, and still
        excludes, and so does a language attribute a runtime calls through
        (``@IBAction``). A Python decorator of the same name is still a
        signal: only Swift has a table."""
        import argparse
        import io
        import sys

        def swift(name: str, kind: str, line: int, decorators: list[str]) -> dict:
            return {"id": f"swift:A.swift:{line}-{line + 1}:{name}:{kind}", "name": name,
                    "kind": kind, "language": "swift", "path": "A.swift",
                    "span": {"start_line": line, "end_line": line + 1},
                    "meta": {"decorators": [{"name": d} for d in decorators]}}

        nodes = [
            swift("Storage", "class", 1, ["usableFromInline", "available"]),
            swift("Storage.dump", "method", 2, []),
            swift("Spi", "struct", 10, ["_spi"]),
            swift("Spi.run", "method", 11, ["inlinable"]),
            swift("Feature", "struct", 20, ["Reducer"]),
            swift("Feature.reduce", "method", 21, []),
            swift("Mixed", "class", 30, ["available", "Observable"]),
            swift("Mixed.go", "method", 31, []),
            swift("Panel", "class", 40, ["MainActor"]),
            swift("Panel.tapped", "method", 41, ["IBAction"]),
            swift("Env", "struct", 50, ["dynamicMemberLookup"]),
            swift("Env.live", "method", 51, []),
            swift("Bridge", "class", 60, ["objcMembers"]),
            swift("Bridge.ping", "method", 61, []),
            {"id": "py:a.py:1-5:legacy:function", "name": "legacy", "kind": "function",
             "language": "python", "path": "a.py", "span": {"start_line": 1, "end_line": 5},
             "meta": {"decorators": [{"name": "available"}]}},
        ]
        edges = [
            {"id": f"e{i}", "src": nodes[i]["id"], "dst": nodes[i + 1]["id"],
             "type": "contains", "line": 1, "confidence": 1.0}
            for i in (0, 2, 4, 6, 8, 10, 12)
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, edges)
        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0, exclude_annotated=True,
        )
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout
        dead_names = {d["name"] for d in json.loads(captured.getvalue())["dead_candidates"]}
        # ``@dynamicMemberLookup`` reaches one subscript, not every member.
        assert {"Storage.dump", "Spi.run", "Env.live"} <= dead_names
        # A runtime calls an ``@IBAction``, and every member of an
        # ``@objcMembers`` type: the language's, and still signals.
        assert not {"Feature.reduce", "Mixed.go", "Panel.tapped", "Bridge.ping",
                    "legacy"} & dead_names

    def test_path_shape_boost_api_dir(self, tmp_path: Path) -> None:
        """Candidates in api/ dir get a path_shape_boost of 1."""
        import argparse

        nodes = [
            # Plain function — no boost
            {"id": "go:pkg/plain.go:1-5:plainFunc:function",
             "name": "plainFunc", "kind": "function", "language": "go",
             "path": "pkg/plain.go",
             "span": {"start_line": 1, "end_line": 5}},
            # In api/ dir — boost 1, "handler" in name → boost 2 total
            {"id": "go:api/handler.go:1-5:userHandler:function",
             "name": "userHandler", "kind": "function", "language": "go",
             "path": "api/handler.go",
             "span": {"start_line": 1, "end_line": 5}},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, [])
        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
            exclude_annotated=False,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        by_name = {d["name"]: d for d in output["dead_candidates"]}
        # api/ dir contributes 1, "handler" in name contributes 1 → boost=2
        assert by_name["userHandler"]["path_shape_boost"] == 2
        assert by_name["plainFunc"]["path_shape_boost"] == 0
        # The list is shown most confident first (WI-jatob, owner
        # 2026-12-04): a shape boost is a sign of a missed cross-language
        # edge, so the boosted candidate comes after the plain one.
        assert [d["name"] for d in output["dead_candidates"]] == [
            "plainFunc", "userHandler",
        ]

    def test_seeds_all_includes_tests(self, tmp_path: Path) -> None:
        """--seeds all uses both entrypoints AND test functions as seeds."""
        import argparse

        nodes = [
            {"id": "py:app.py:1-5:GET /api:route", "name": "api", "kind": "function",
             "language": "python", "path": "app.py", "span": {"start_line": 1, "end_line": 5},
             "meta": {"route_path": "/api", "http_method": "GET", "framework_role": "route"}},
            {"id": "py:app.py:12-20:tested_fn:function", "name": "tested_fn",
             "kind": "function", "language": "python", "path": "app.py",
             "span": {"start_line": 12, "end_line": 20}},
            {"id": "py:tests/test_app.py:1-5:test_fn:function", "name": "test_fn",
             "kind": "function", "language": "python", "path": "tests/test_app.py",
             "span": {"start_line": 1, "end_line": 5}},
        ]
        edges = [
            {"type": "calls", "src": "py:tests/test_app.py:1-5:test_fn:function",
             "dst": "py:app.py:12-20:tested_fn:function"},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, edges)

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="all", min_confidence=0.0,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        dead_names = {d["name"] for d in output.get("dead_candidates", [])}
        # tested_fn IS reachable from test_fn with seeds=all → NOT dead
        assert "tested_fn" not in dead_names

    def test_seeds_exports_uses_exported_symbols(self, tmp_path: Path) -> None:
        """--seeds exports treats is_exported=True functions as seeds (WI-zimum).

        A lone function with is_exported=True and no incoming call edges
        should NOT be flagged as dead when --seeds exports is used, because
        exported symbols are part of the public API and presumed reachable
        by external callers.
        """
        import argparse

        nodes = [
            {"id": "go:api.go:1-5:PublicFn:function", "name": "PublicFn",
             "kind": "function", "language": "go", "path": "api.go",
             "span": {"start_line": 1, "end_line": 5},
             "supply_chain": {"tier": 1, "is_exported": True}},
            {"id": "go:api.go:10-15:helper:function", "name": "helper",
             "kind": "function", "language": "go", "path": "api.go",
             "span": {"start_line": 10, "end_line": 15},
             "supply_chain": {"tier": 1, "is_exported": False}},
            {"id": "go:api.go:20-25:orphan:function", "name": "orphan",
             "kind": "function", "language": "go", "path": "api.go",
             "span": {"start_line": 20, "end_line": 25},
             "supply_chain": {"tier": 1, "is_exported": False}},
        ]
        edges = [
            {"type": "calls", "src": "go:api.go:1-5:PublicFn:function",
             "dst": "go:api.go:10-15:helper:function"},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, edges)

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="exports", min_confidence=0.0, exclude_annotated=False,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        dead_names = {d["name"] for d in output.get("dead_candidates", [])}
        # PublicFn is a seed → NOT dead
        assert "PublicFn" not in dead_names
        # helper reachable from PublicFn → NOT dead
        assert "helper" not in dead_names
        # orphan has no edges and is_exported=False → IS dead
        assert "orphan" in dead_names

    def test_ffi_signature_flag_boosts_rank(self, tmp_path: Path) -> None:
        """Candidates with FFI decorators get ffi_signature=True
        and sort above plain dead candidates (WI-hadap H2)."""
        import argparse

        nodes = [
            # Plain orphan with no FFI markers.
            {"id": "go:pkg/plain.go:1-5:plainFn:function",
             "name": "plainFn", "kind": "function", "language": "go",
             "path": "pkg/plain.go",
             "span": {"start_line": 1, "end_line": 5}},
            # Rust FFI orphan with #[pyo3::pyfunction] decorator.
            {"id": "rust:src/lib.rs:10-15:py_wrapper:function",
             "name": "py_wrapper", "kind": "function", "language": "rust",
             "path": "src/lib.rs",
             "span": {"start_line": 10, "end_line": 15},
             "meta": {"decorators": [{"name": "pyo3::pyfunction"}]}},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, [])
        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
            exclude_annotated=False,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        candidates = output["dead_candidates"]
        by_name = {c["name"]: c for c in candidates}
        assert by_name["py_wrapper"]["ffi_signature"] is True
        assert by_name["plainFn"]["ffi_signature"] is False
        # Most confident first (WI-jatob, owner 2026-12-04): an FFI shape
        # is a sign of a caller in another language, so it comes last.
        assert [c["name"] for c in candidates] == ["plainFn", "py_wrapper"]

    def test_ffi_signature_flag_matches_native_modifier(
        self, tmp_path: Path,
    ) -> None:
        """Java native modifier sets ffi_signature=True (WI-hadap H2)."""
        import argparse

        nodes = [
            {"id": "java:src/Main.java:1-5:nativeMethod:method",
             "name": "nativeMethod", "kind": "method", "language": "java",
             "path": "src/Main.java",
             "span": {"start_line": 1, "end_line": 5},
             "modifiers": ["public", "native"]},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, [])
        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
            exclude_annotated=False,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        assert output["dead_candidates"][0]["ffi_signature"] is True

    def test_generated_file_symbols_never_appear_as_dead(
        self, tmp_path: Path,
    ) -> None:
        """Symbols in generated files never appear as dead candidates (WI-jifup).

        Generated code is not actionable — you regenerate it, you don't
        delete it manually. The file-level ``is_generated_file`` flag on a
        symbol's supply_chain is an unconditional drop for dead-code-maybe
        (no flag opt-in needed). Covers four generated TS utility-file
        types: ``CancelablePromise.ts``, ``request.ts``, ``OpenAPI.ts``,
        ``ApiError.ts``.
        """
        import argparse

        nodes = [
            # Generated utility methods — must be dropped.
            {"id": "ts:openapi-gen/CancelablePromise.ts:1-5:then:method",
             "name": "then", "kind": "method", "language": "typescript",
             "path": "src/openapi-gen/CancelablePromise.ts",
             "span": {"start_line": 1, "end_line": 5},
             "supply_chain": {"tier": 1, "is_generated_file": True}},
            {"id": "ts:openapi-gen/request.ts:7-15:encodePair:function",
             "name": "encodePair", "kind": "function",
             "language": "typescript",
             "path": "src/openapi-gen/request.ts",
             "span": {"start_line": 7, "end_line": 15},
             "supply_chain": {"tier": 1, "is_generated_file": True}},
            {"id": "ts:openapi-gen/OpenAPI.ts:17-25:Interceptors.use:method",
             "name": "use", "kind": "method", "language": "typescript",
             "path": "src/openapi-gen/OpenAPI.ts",
             "span": {"start_line": 17, "end_line": 25},
             "supply_chain": {"tier": 1, "is_generated_file": True}},
            {"id": "ts:openapi-gen/ApiError.ts:27-30:ApiError.constructor:method",
             "name": "constructor", "kind": "method",
             "language": "typescript",
             "path": "src/openapi-gen/ApiError.ts",
             "span": {"start_line": 27, "end_line": 30},
             "supply_chain": {"tier": 1, "is_generated_file": True}},
            # Handwritten helper — should remain in the candidate list.
            {"id": "ts:src/util.ts:1-5:handwrittenHelper:function",
             "name": "handwrittenHelper", "kind": "function",
             "language": "typescript",
             "path": "src/util.ts",
             "span": {"start_line": 1, "end_line": 5},
             "supply_chain": {"tier": 1, "is_generated_file": False}},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, [])
        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
            exclude_annotated=False, exclude_exports=False,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        dead_names = {c["name"] for c in output["dead_candidates"]}
        assert "then" not in dead_names, dead_names
        assert "encodePair" not in dead_names, dead_names
        assert "use" not in dead_names, dead_names
        assert "constructor" not in dead_names, dead_names
        # Handwritten helper is unreachable and should be in the list.
        assert "handwrittenHelper" in dead_names, dead_names

    def test_exclude_exports_drops_public_api(
        self, tmp_path: Path,
    ) -> None:
        """--exclude-exports drops candidates where
        supply_chain.is_exported=True (public API; WI-zafab filter 3)."""
        import argparse

        nodes = [
            # Public API — should be excluded when --exclude-exports.
            {"id": "go:pkg/api.go:1-5:PublicFn:function",
             "name": "PublicFn", "kind": "function", "language": "go",
             "path": "pkg/api.go",
             "span": {"start_line": 1, "end_line": 5},
             "supply_chain": {"tier": 1, "is_exported": True}},
            # Private helper — should remain in the candidate list.
            {"id": "go:pkg/internal.go:1-5:helperFn:function",
             "name": "helperFn", "kind": "function", "language": "go",
             "path": "pkg/internal.go",
             "span": {"start_line": 1, "end_line": 5},
             "supply_chain": {"tier": 1, "is_exported": False}},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, [])
        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
            exclude_annotated=False,
            exclude_exports=True,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        dead_names = {c["name"] for c in output["dead_candidates"]}
        assert "PublicFn" not in dead_names
        assert "helperFn" in dead_names

    def test_exclude_exports_default_false(
        self, tmp_path: Path,
    ) -> None:
        """Without --exclude-exports, exported symbols stay in the list."""
        import argparse

        nodes = [
            {"id": "go:pkg/api.go:1-5:PublicFn:function",
             "name": "PublicFn", "kind": "function", "language": "go",
             "path": "pkg/api.go",
             "span": {"start_line": 1, "end_line": 5},
             "supply_chain": {"tier": 1, "is_exported": True}},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, [])
        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
            exclude_annotated=False,
            exclude_exports=False,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        dead_names = {c["name"] for c in output["dead_candidates"]}
        assert "PublicFn" in dead_names

    def test_ffi_signature_flag_accepts_string_decorator(self) -> None:
        """A bare-string decorator entry (older-schema encoding) matches
        the fragment check (WI-hadap H2)."""
        from hypergumbo_core.cli import _compute_ffi_signature_flag
        node = {"meta": {"decorators": ["no_mangle"], "framework_role": "route"}}
        assert _compute_ffi_signature_flag(node) is True

    def test_ffi_signature_flag_ignores_non_dict_non_str_decorator(
        self,
    ) -> None:
        """A non-dict/non-str decorator entry is ignored (WI-hadap H2)."""
        from hypergumbo_core.cli import _compute_ffi_signature_flag
        node = {"meta": {"decorators": [42, None], "framework_role": "route"}}
        assert _compute_ffi_signature_flag(node) is False

    def test_ffi_signature_flag_false_for_plain_function(
        self, tmp_path: Path,
    ) -> None:
        """Candidates without FFI markers are not flagged (WI-hadap H2)."""
        import argparse

        nodes = [
            {"id": "py:app.py:1-5:helper:function",
             "name": "helper", "kind": "function", "language": "python",
             "path": "app.py",
             "span": {"start_line": 1, "end_line": 5},
             "meta": {"decorators": [{"name": "staticmethod"}]}},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, [])
        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="entrypoints", min_confidence=0.0,
            exclude_annotated=False,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        assert output["dead_candidates"][0]["ffi_signature"] is False

    def test_seeds_all_includes_exports(self, tmp_path: Path) -> None:
        """--seeds all combines entrypoints, tests, AND exports (WI-zimum)."""
        import argparse

        nodes = [
            {"id": "py:app.py:1-5:GET /api:route", "name": "api", "kind": "function",
             "language": "python", "path": "app.py",
             "span": {"start_line": 1, "end_line": 5},
             "meta": {"route_path": "/api", "http_method": "GET", "framework_role": "route"}},
            {"id": "py:app.py:7-10:reached:function", "name": "reached",
             "kind": "function", "language": "python", "path": "app.py",
             "span": {"start_line": 7, "end_line": 10},
             "supply_chain": {"tier": 1, "is_exported": False}},
            # Exported but unreached via entrypoints — should be admitted via exports.
            {"id": "py:app.py:12-20:exported_fn:function", "name": "exported_fn",
             "kind": "function", "language": "python", "path": "app.py",
             "span": {"start_line": 12, "end_line": 20},
             "supply_chain": {"tier": 1, "is_exported": True}},
        ]
        edges = [
            {"type": "calls", "src": "py:app.py:1-5:GET /api:route",
             "dst": "py:app.py:7-10:reached:function"},
        ]
        bm_path = _make_behavior_map(tmp_path, nodes, edges)

        args = argparse.Namespace(
            path=str(tmp_path), input=str(bm_path), format="json",
            seeds="all", min_confidence=0.0, exclude_annotated=False,
        )
        import io
        import sys
        captured = io.StringIO()
        old_stdout = sys.stdout
        sys.stdout = captured
        try:
            cmd_dead_code_maybe(args)
        finally:
            sys.stdout = old_stdout

        output = json.loads(captured.getvalue())
        dead_names = {d["name"] for d in output.get("dead_candidates", [])}
        # Both reached and exported_fn should be alive under --seeds all.
        assert "reached" not in dead_names
        assert "exported_fn" not in dead_names


def _run_dead_code_maybe(tmp_path: Path, behavior_map: dict) -> dict:
    """Helper: write behavior_map, invoke cmd_dead_code_maybe, return JSON."""
    import argparse
    import io
    import sys

    bm_path = tmp_path / "hg.json"
    behavior_map = {
        **behavior_map,
        "edges": _with_call_evidence(
            behavior_map.get("nodes", []), behavior_map.get("edges", []),
        ),
    }
    bm_path.write_text(json.dumps(behavior_map))
    args = argparse.Namespace(
        path=str(tmp_path), input=str(bm_path), format="json",
        seeds="entrypoints", min_confidence=0.0,
    )
    captured = io.StringIO()
    old_stdout = sys.stdout
    sys.stdout = captured
    try:
        rc = cmd_dead_code_maybe(args)
    finally:
        sys.stdout = old_stdout
    assert rc == 0
    return json.loads(captured.getvalue())


class TestWiVutonViewFuncDemotion:
    """usage_contexts cross-reference (WI-vuton heuristic 2).

    A symbol that appears as the ``view_func`` (or any callable position)
    of a ``usage_context`` is reachable via the framework dispatcher, even
    when no static ``calls`` / ``dispatches_to`` edge points at it. The
    dead-code-maybe BFS should treat ``usage_contexts[].symbol_ref`` for
    callable-position entries as additional seeds.
    """

    def test_view_func_symbol_not_flagged_dead(self, tmp_path: Path) -> None:
        """A function listed as a Route view_func is reachable via the framework."""
        nodes = [
            {
                "id": "py:routes.py:1-3:start:function", "name": "start",
                "kind": "function", "language": "python",
                "path": "routes.py", "span": {"start_line": 1, "end_line": 3},
                "meta": {"concepts": [{"concept": "main_function",
                                         "framework": "python"}]},
            },
            {
                "id": "py:routes.py:5-10:_health:function", "name": "_health",
                "kind": "function", "language": "python",
                "path": "routes.py", "span": {"start_line": 5, "end_line": 10},
            },
        ]
        bm = {
            "schema_version": "0.2.3",
            "nodes": nodes,
            "edges": [],
            "usage_contexts": [
                {
                    "id": "usage:1",
                    "context_name": "Route",
                    "kind": "call",
                    "path": "routes.py",
                    "position": "view_func",
                    "symbol_ref": "py:routes.py:5-10:_health:function",
                    "metadata": {"route_path": "/health"},
                },
            ],
        }
        output = _run_dead_code_maybe(tmp_path, bm)
        dead_names = {d["name"] for d in output["dead_candidates"]}
        assert "_health" not in dead_names

    def test_view_func_count_in_summary(self, tmp_path: Path) -> None:
        """Summary reports how many symbols were demoted via view_func."""
        nodes = [
            {
                "id": "py:routes.py:1-3:start:function", "name": "start",
                "kind": "function", "language": "python",
                "path": "routes.py", "span": {"start_line": 1, "end_line": 3},
                "meta": {"concepts": [{"concept": "main_function",
                                         "framework": "python"}]},
            },
            {
                "id": "py:routes.py:5-10:_health:function", "name": "_health",
                "kind": "function", "language": "python",
                "path": "routes.py", "span": {"start_line": 5, "end_line": 10},
            },
            {
                "id": "py:routes.py:12-15:_api:function", "name": "_api",
                "kind": "function", "language": "python",
                "path": "routes.py", "span": {"start_line": 12, "end_line": 15},
            },
        ]
        bm = {
            "schema_version": "0.2.3",
            "nodes": nodes,
            "edges": [],
            "usage_contexts": [
                {"id": "u1", "context_name": "Route", "kind": "call",
                 "path": "routes.py", "position": "view_func",
                 "symbol_ref": "py:routes.py:5-10:_health:function"},
                {"id": "u2", "context_name": "Route", "kind": "call",
                 "path": "routes.py", "position": "view_func",
                 "symbol_ref": "py:routes.py:12-15:_api:function"},
            ],
        }
        output = _run_dead_code_maybe(tmp_path, bm)
        assert output["summary"]["demoted_view_func"] == 2

    def test_usage_context_at_non_callable_position_ignored(
        self, tmp_path: Path,
    ) -> None:
        """A symbol referenced at a non-callable position (e.g. argument value)
        is NOT promoted to a seed."""
        nodes = [
            {
                "id": "py:routes.py:1-3:start:function", "name": "start",
                "kind": "function", "language": "python",
                "path": "routes.py", "span": {"start_line": 1, "end_line": 3},
                "meta": {"concepts": [{"concept": "main_function",
                                         "framework": "python"}]},
            },
            {
                "id": "py:routes.py:5-10:helper:function", "name": "helper",
                "kind": "function", "language": "python",
                "path": "routes.py", "span": {"start_line": 5, "end_line": 10},
            },
        ]
        bm = {
            "schema_version": "0.2.3",
            "nodes": nodes,
            "edges": [],
            "usage_contexts": [
                # position is not a callable site — pure name reference,
                # not a dispatcher target. Don't treat as a seed.
                {"id": "u1", "context_name": "Logger", "kind": "reference",
                 "path": "routes.py", "position": "arg_value",
                 "symbol_ref": "py:routes.py:5-10:helper:function"},
            ],
        }
        output = _run_dead_code_maybe(tmp_path, bm)
        dead_names = {d["name"] for d in output["dead_candidates"]}
        assert "helper" in dead_names

    def test_no_usage_contexts_field_works(self, tmp_path: Path) -> None:
        """Missing ``usage_contexts`` field on the behavior map is handled gracefully."""
        nodes = [
            {
                "id": "py:app.py:1-3:start:function", "name": "start",
                "kind": "function", "language": "python",
                "path": "app.py", "span": {"start_line": 1, "end_line": 3},
                "meta": {"concepts": [{"concept": "main_function",
                                         "framework": "python"}]},
            },
            {
                "id": "py:app.py:5-10:orphan:function", "name": "orphan",
                "kind": "function", "language": "python",
                "path": "app.py", "span": {"start_line": 5, "end_line": 10},
            },
        ]
        # No usage_contexts key in the map at all.
        bm = {"schema_version": "0.2.3", "nodes": nodes, "edges": []}
        output = _run_dead_code_maybe(tmp_path, bm)
        assert output["summary"]["demoted_view_func"] == 0
        dead_names = {d["name"] for d in output["dead_candidates"]}
        assert "orphan" in dead_names


class TestWiVutonDispatchInheritedDemotion:
    """Polymorphic dispatch demotion (WI-vuton heuristic 1).

    When a method ``Sub.foo`` has zero in-edges in the static call graph
    but the base-class method ``Base.foo`` IS reachable, ``Sub.foo`` is
    almost certainly reached via virtual dispatch: callers go through
    ``Base.foo`` (statically), and the runtime picks the override. Demote
    ``Sub.foo`` from the dead list and count it under
    ``summary.demoted_dispatch_inherited``.

    The inheritance check uses ``extends`` / ``inherits`` / ``implements``
    edges to walk up the class hierarchy. The method-name match uses the
    final segment of the method's ``name`` (``Sub.foo`` → ``foo``) so the
    matcher is agnostic of the analyzer's qualified-name convention.
    """

    def _make_method_node(
        self,
        class_name: str,
        method_name: str,
        path: str = "app.py",
        line: int = 10,
    ) -> dict:
        return {
            "id": f"py:{path}:{line}-{line + 3}:{class_name}.{method_name}:method",
            "name": f"{class_name}.{method_name}",
            "kind": "method",
            "language": "python",
            "path": path,
            "span": {"start_line": line, "end_line": line + 3},
        }

    def _make_class_node(self, name: str, path: str = "app.py", line: int = 1) -> dict:
        return {
            "id": f"py:{path}:{line}-{line + 8}:{name}:class",
            "name": name,
            "kind": "class",
            "language": "python",
            "path": path,
            "span": {"start_line": line, "end_line": line + 8},
        }

    def test_subclass_override_of_reachable_base_method_demoted(
        self, tmp_path: Path,
    ) -> None:
        """Sub.extract is demoted when Base.extract is reachable."""
        base_class = self._make_class_node("Base", line=1)
        sub_class = self._make_class_node("Sub", line=20)
        base_extract = self._make_method_node("Base", "extract", line=3)
        sub_extract = self._make_method_node("Sub", "extract", line=22)
        # main calls Base.extract → Base.extract is reachable.
        main_fn = {
            "id": "py:app.py:50-55:main:function", "name": "main",
            "kind": "function", "language": "python",
            "path": "app.py", "span": {"start_line": 50, "end_line": 55},
            "meta": {"concepts": [{"concept": "main_function",
                                     "framework": "python"}]},
        }
        edges = [
            {"type": "contains", "src": base_class["id"], "dst": base_extract["id"]},
            {"type": "contains", "src": sub_class["id"], "dst": sub_extract["id"]},
            {"type": "extends", "src": sub_class["id"], "dst": base_class["id"]},
            {"type": "calls", "src": main_fn["id"], "dst": base_extract["id"]},
        ]
        bm = {
            "schema_version": "0.2.3",
            "nodes": [base_class, sub_class, base_extract, sub_extract, main_fn],
            "edges": edges,
        }
        output = _run_dead_code_maybe(tmp_path, bm)
        dead_names = {d["name"] for d in output["dead_candidates"]}
        # Sub.extract has no inbound calls but its base Base.extract is
        # reachable → demoted.
        assert "Sub.extract" not in dead_names
        assert output["summary"]["demoted_dispatch_inherited"] >= 1

    def test_subclass_method_with_no_base_match_still_dead(
        self, tmp_path: Path,
    ) -> None:
        """Sub.foo is NOT demoted when Base has no foo method."""
        base_class = self._make_class_node("Base", line=1)
        sub_class = self._make_class_node("Sub", line=20)
        sub_foo = self._make_method_node("Sub", "foo", line=22)
        main_fn = {
            "id": "py:app.py:50-55:main:function", "name": "main",
            "kind": "function", "language": "python",
            "path": "app.py", "span": {"start_line": 50, "end_line": 55},
            "meta": {"concepts": [{"concept": "main_function",
                                     "framework": "python"}]},
        }
        edges = [
            {"type": "contains", "src": sub_class["id"], "dst": sub_foo["id"]},
            {"type": "extends", "src": sub_class["id"], "dst": base_class["id"]},
        ]
        bm = {
            "schema_version": "0.2.3",
            "nodes": [base_class, sub_class, sub_foo, main_fn],
            "edges": edges,
        }
        output = _run_dead_code_maybe(tmp_path, bm)
        dead_names = {d["name"] for d in output["dead_candidates"]}
        assert "Sub.foo" in dead_names

    def test_demotion_does_not_fire_when_base_method_also_dead(
        self, tmp_path: Path,
    ) -> None:
        """If Base.extract is also dead, Sub.extract stays dead."""
        base_class = self._make_class_node("Base", line=1)
        sub_class = self._make_class_node("Sub", line=20)
        base_extract = self._make_method_node("Base", "extract", line=3)
        sub_extract = self._make_method_node("Sub", "extract", line=22)
        main_fn = {
            "id": "py:app.py:50-55:main:function", "name": "main",
            "kind": "function", "language": "python",
            "path": "app.py", "span": {"start_line": 50, "end_line": 55},
            "meta": {"concepts": [{"concept": "main_function",
                                     "framework": "python"}]},
        }
        edges = [
            {"type": "contains", "src": base_class["id"], "dst": base_extract["id"]},
            {"type": "contains", "src": sub_class["id"], "dst": sub_extract["id"]},
            {"type": "extends", "src": sub_class["id"], "dst": base_class["id"]},
        ]
        bm = {
            "schema_version": "0.2.3",
            "nodes": [base_class, sub_class, base_extract, sub_extract, main_fn],
            "edges": edges,
        }
        output = _run_dead_code_maybe(tmp_path, bm)
        dead_names = {d["name"] for d in output["dead_candidates"]}
        # Both should remain dead — there's no reachable base method.
        assert "Sub.extract" in dead_names
        assert "Base.extract" in dead_names

    def test_transitive_ancestor_match(self, tmp_path: Path) -> None:
        """Demotion walks through the full inheritance chain (grandparent OK)."""
        grandparent = self._make_class_node("GP", line=1)
        parent = self._make_class_node("P", line=10)
        sub = self._make_class_node("S", line=20)
        gp_extract = self._make_method_node("GP", "extract", line=3)
        s_extract = self._make_method_node("S", "extract", line=22)
        main_fn = {
            "id": "py:app.py:50-55:main:function", "name": "main",
            "kind": "function", "language": "python",
            "path": "app.py", "span": {"start_line": 50, "end_line": 55},
            "meta": {"concepts": [{"concept": "main_function",
                                     "framework": "python"}]},
        }
        edges = [
            {"type": "contains", "src": grandparent["id"], "dst": gp_extract["id"]},
            {"type": "contains", "src": sub["id"], "dst": s_extract["id"]},
            {"type": "extends", "src": parent["id"], "dst": grandparent["id"]},
            {"type": "extends", "src": sub["id"], "dst": parent["id"]},
            {"type": "calls", "src": main_fn["id"], "dst": gp_extract["id"]},
        ]
        bm = {
            "schema_version": "0.2.3",
            "nodes": [grandparent, parent, sub, gp_extract, s_extract, main_fn],
            "edges": edges,
        }
        output = _run_dead_code_maybe(tmp_path, bm)
        dead_names = {d["name"] for d in output["dead_candidates"]}
        # S.extract is demoted via the GP.extract chain — match works
        # through the grandparent.
        assert "S.extract" not in dead_names

    def test_contains_edges_with_non_class_src_or_non_method_dst_skipped(
        self, tmp_path: Path,
    ) -> None:
        """``contains`` edges that don't connect a class to a method are skipped.

        Real behavior maps contain three kinds of ``contains`` edges:
        - module → function (src is a module, not a class)
        - class → method (the one we want for dispatch reasoning)
        - class → inner class (dst is a class, not a method)

        The dispatch-inherited heuristic should silently skip the first
        and third while still finding overrides in the second.
        """
        module = {
            "id": "py:app.py:1-99:file:file", "name": "app.py",
            "kind": "module", "language": "python",
            "path": "app.py", "span": {"start_line": 1, "end_line": 99},
        }
        base_class = self._make_class_node("Base", line=1)
        sub_class = self._make_class_node("Sub", line=20)
        # Inner class inside Sub — exercises the non-method-dst branch.
        inner_class = self._make_class_node("Inner", line=23)
        base_extract = self._make_method_node("Base", "extract", line=3)
        sub_extract = self._make_method_node("Sub", "extract", line=22)
        # Free top-level function — exercises the non-class-src branch
        # via a ``contains`` edge from the module to this function.
        free_helper = {
            "id": "py:app.py:30-32:helper:function", "name": "helper",
            "kind": "function", "language": "python",
            "path": "app.py", "span": {"start_line": 30, "end_line": 32},
        }
        main_fn = {
            "id": "py:app.py:50-55:main:function", "name": "main",
            "kind": "function", "language": "python",
            "path": "app.py", "span": {"start_line": 50, "end_line": 55},
            "meta": {"concepts": [{"concept": "main_function",
                                     "framework": "python"}]},
        }
        edges = [
            {"type": "contains", "src": module["id"], "dst": main_fn["id"]},
            {"type": "contains", "src": module["id"], "dst": free_helper["id"]},
            {"type": "contains", "src": base_class["id"], "dst": base_extract["id"]},
            {"type": "contains", "src": sub_class["id"], "dst": sub_extract["id"]},
            {"type": "contains", "src": sub_class["id"], "dst": inner_class["id"]},
            {"type": "extends", "src": sub_class["id"], "dst": base_class["id"]},
            {"type": "calls", "src": main_fn["id"], "dst": base_extract["id"]},
        ]
        bm = {
            "schema_version": "0.2.3",
            "nodes": [module, base_class, sub_class, inner_class,
                      base_extract, sub_extract, free_helper, main_fn],
            "edges": edges,
        }
        output = _run_dead_code_maybe(tmp_path, bm)
        dead_names = {d["name"] for d in output["dead_candidates"]}
        # Sub.extract still demoted (real override).
        assert "Sub.extract" not in dead_names
        # free_helper not connected to a reachable function with the
        # same name; stays dead (the module→function and class→class
        # contains edges shouldn't crash the heuristic).
        assert "helper" in dead_names

    def test_wi_kilal_ruby_hash_separator_basename_match(
        self, tmp_path: Path,
    ) -> None:
        """Ruby qualifies instance methods as ``Class#method``
        (not ``Class.method``). The dispatch_inherited heuristic must
        basename both child and ancestor names the same way for the
        same-named-method comparison to succeed, so ``_method_basename``
        splits on ``#`` as well as ``.``; splitting on ``.`` alone leaves
        ``Sub#extract`` whole and misses every Ruby override (WI-kilal).
        """
        base_class = self._make_class_node("ApplicationController", line=1)
        sub_class = self._make_class_node("SessionsController", line=20)
        # Ruby-style qualified names with ``#`` separator.
        base_create = {
            "id": "rb:app.rb:3-5:ApplicationController#create:method",
            "name": "ApplicationController#create",
            "kind": "method", "language": "ruby",
            "path": "app.rb",
            "span": {"start_line": 3, "end_line": 5},
        }
        sub_create = {
            "id": "rb:app.rb:22-24:SessionsController#create:method",
            "name": "SessionsController#create",
            "kind": "method", "language": "ruby",
            "path": "app.rb",
            "span": {"start_line": 22, "end_line": 24},
        }
        # Caller invokes the base method; the base method is reachable.
        main_fn = {
            "id": "py:app.py:50-55:main:function", "name": "main",
            "kind": "function", "language": "python",
            "path": "app.py", "span": {"start_line": 50, "end_line": 55},
            "meta": {"concepts": [{"concept": "main_function",
                                     "framework": "python"}]},
        }
        edges = [
            {"type": "contains", "src": base_class["id"], "dst": base_create["id"]},
            {"type": "contains", "src": sub_class["id"], "dst": sub_create["id"]},
            {"type": "extends", "src": sub_class["id"], "dst": base_class["id"]},
            {"type": "calls", "src": main_fn["id"], "dst": base_create["id"]},
        ]
        bm = {
            "schema_version": "0.2.3",
            "nodes": [base_class, sub_class, base_create, sub_create, main_fn],
            "edges": edges,
        }
        output = _run_dead_code_maybe(tmp_path, bm)
        dead_names = {d["name"] for d in output["dead_candidates"]}
        assert "SessionsController#create" not in dead_names
        assert output["summary"]["demoted_dispatch_inherited"] >= 1

    def test_function_kind_not_demoted_via_dispatch(self, tmp_path: Path) -> None:
        """Top-level functions (kind=function) are NOT subject to dispatch demotion."""
        # A top-level function can't be a polymorphic override. Even if
        # ``Sub.helper`` and a free function ``helper`` both exist,
        # ``helper`` shouldn't be demoted just because ``Sub.helper`` is
        # reachable.
        base_class = self._make_class_node("Base", line=1)
        base_helper = self._make_method_node("Base", "helper", line=3)
        main_fn = {
            "id": "py:app.py:50-55:main:function", "name": "main",
            "kind": "function", "language": "python",
            "path": "app.py", "span": {"start_line": 50, "end_line": 55},
            "meta": {"concepts": [{"concept": "main_function",
                                     "framework": "python"}]},
        }
        free_helper = {
            "id": "py:other.py:1-3:helper:function", "name": "helper",
            "kind": "function", "language": "python",
            "path": "other.py", "span": {"start_line": 1, "end_line": 3},
        }
        edges = [
            {"type": "contains", "src": base_class["id"], "dst": base_helper["id"]},
            {"type": "calls", "src": main_fn["id"], "dst": base_helper["id"]},
        ]
        bm = {
            "schema_version": "0.2.3",
            "nodes": [base_class, base_helper, main_fn, free_helper],
            "edges": edges,
        }
        output = _run_dead_code_maybe(tmp_path, bm)
        dead_names = {d["name"] for d in output["dead_candidates"]}
        # free top-level helper() must NOT be demoted just because
        # Base.helper (a method) is reachable.
        assert "helper" in dead_names


def _run_dead_code_f2(
    tmp_path: Path, behavior_map: dict, seeds, fmt: str = "json",
):
    """Run cmd_dead_code_maybe capturing stdout AND stderr.

    ``seeds=None`` exercises the omitted-flag (defaulted) path. Returns
    ``(rc, stdout, stderr)``.
    """
    import argparse
    import io
    import sys

    bm_path = tmp_path / "hg.json"
    behavior_map = {
        **behavior_map,
        "edges": _with_call_evidence(
            behavior_map.get("nodes", []), behavior_map.get("edges", []),
        ),
    }
    bm_path.write_text(json.dumps(behavior_map))
    args = argparse.Namespace(
        path=str(tmp_path), input=str(bm_path), format=fmt,
        seeds=seeds, min_confidence=0.0,
    )
    out, err = io.StringIO(), io.StringIO()
    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = out, err
    try:
        rc = cmd_dead_code_maybe(args)
    finally:
        sys.stdout, sys.stderr = old_out, old_err
    return rc, out.getvalue(), err.getvalue()


def _f2_behavior_map() -> dict:
    """Fixture exercising the dead-code seed cohorts (dispatch:F2).

    - ``api`` is a route entrypoint; ``helper`` is reachable from it.
    - ``public_api`` is an export (reachable under the production default via
      the exports seed, but dead under the entrypoint-only cohort);
      ``export_callee`` is reachable from it.
    - ``tested_fn`` is reachable only from a test function (test-only-reachable).
    - ``truly_dead`` is dead in every cohort.
    """
    return {
        "schema_version": "0.2.3",
        "nodes": [
            {"id": "py:app.py:1-5:GET /api:route", "name": "api", "kind": "function",
             "language": "python", "path": "app.py", "span": {"start_line": 1, "end_line": 5},
             "meta": {"route_path": "/api", "http_method": "GET", "framework_role": "route"}},
            {"id": "py:app.py:7-10:helper:function", "name": "helper", "kind": "function",
             "language": "python", "path": "app.py", "span": {"start_line": 7, "end_line": 10}},
            {"id": "py:lib.py:1-5:public_api:function", "name": "public_api", "kind": "function",
             "language": "python", "path": "lib.py", "span": {"start_line": 1, "end_line": 5},
             "supply_chain": {"is_exported": True}},
            {"id": "py:lib.py:7-10:export_callee:function", "name": "export_callee", "kind": "function",
             "language": "python", "path": "lib.py", "span": {"start_line": 7, "end_line": 10}},
            {"id": "py:svc.py:1-5:tested_fn:function", "name": "tested_fn", "kind": "function",
             "language": "python", "path": "svc.py", "span": {"start_line": 1, "end_line": 5}},
            {"id": "py:tests/test_svc.py:1-5:test_it:function", "name": "test_it", "kind": "function",
             "language": "python", "path": "tests/test_svc.py", "span": {"start_line": 1, "end_line": 5}},
            {"id": "py:svc.py:7-10:truly_dead:function", "name": "truly_dead", "kind": "function",
             "language": "python", "path": "svc.py", "span": {"start_line": 7, "end_line": 10}},
        ],
        "edges": [
            {"type": "calls", "src": "py:app.py:1-5:GET /api:route",
             "dst": "py:app.py:7-10:helper:function"},
            {"type": "calls", "src": "py:lib.py:1-5:public_api:function",
             "dst": "py:lib.py:7-10:export_callee:function"},
            {"type": "calls", "src": "py:tests/test_svc.py:1-5:test_it:function",
             "dst": "py:svc.py:1-5:tested_fn:function"},
        ],
    }


class TestDispatchF2SeedsDefault:
    """Default seed mode is ``production`` (entrypoints + exports) with
    disclosure buckets (dispatch:F2). The strict entrypoint-only view, which flags most
    production callables dead, is not the headline; it and test-only
    reachability are kept as labeled cohorts (WI-lirob / WI-jufih)."""

    def test_default_is_production_with_buckets_and_warn(self, tmp_path: Path) -> None:
        rc, out, err = _run_dead_code_f2(tmp_path, _f2_behavior_map(), seeds=None)
        assert rc == 0
        assert "defaulting to --seeds production" in err
        s = json.loads(out)["summary"]
        assert s["seeds_mode"] == "production"
        assert s["seeds_defaulted"] is True
        dead = {d["name"] for d in json.loads(out)["dead_candidates"]}
        # exports rescue public_api and its callee; only the genuinely
        # unreachable + the test-only-reachable remain dead under production.
        assert dead == {"tested_fn", "truly_dead"}
        # disclosure buckets: the strict entrypoint-only view flags more, and
        # tested_fn is reachable only once tests are seeded.
        assert s["entrypoint_only_dead"] == 4
        assert s["test_only_reachable"] == 1

    def test_explicit_production_buckets_no_warn(self, tmp_path: Path) -> None:
        rc, out, err = _run_dead_code_f2(
            tmp_path, _f2_behavior_map(), seeds="production",
        )
        assert rc == 0
        assert "defaulting to" not in err  # explicit mode → no default note
        s = json.loads(out)["summary"]
        assert s["seeds_defaulted"] is False
        assert s["entrypoint_only_dead"] == 4
        assert s["test_only_reachable"] == 1

    def test_explicit_entrypoints_has_null_buckets(self, tmp_path: Path) -> None:
        rc, out, err = _run_dead_code_f2(
            tmp_path, _f2_behavior_map(), seeds="entrypoints",
        )
        assert rc == 0
        s = json.loads(out)["summary"]
        assert s["seeds_mode"] == "entrypoints"
        # buckets are a production-view property; null under explicit modes.
        assert s["entrypoint_only_dead"] is None
        assert s["test_only_reachable"] is None

    def test_production_text_output_shows_buckets(self, tmp_path: Path) -> None:
        rc, out, err = _run_dead_code_f2(
            tmp_path, _f2_behavior_map(), seeds="production", fmt="text",
        )
        assert rc == 0
        assert "entrypoint-only view would flag: 4" in out
        assert "reachable only from tests:       1" in out


def test_production_callables_classifies() -> None:
    """production_callables splits function/method nodes into production / test /
    exported, skipping non-callable kinds (docs-prose:F4)."""
    from hypergumbo_core.cli import production_callables

    nodes = [
        {"id": "p1", "kind": "function", "path": "app.py",
         "supply_chain": {"is_exported": True}},
        {"id": "p2", "kind": "method", "path": "app.py"},
        {"id": "t1", "kind": "function", "path": "tests/test_x.py"},
        {"id": "c1", "kind": "class", "path": "app.py"},  # non-callable → skipped
    ]
    prod, test, exported = production_callables(nodes)
    assert set(prod) == {"p1", "p2"}
    assert test == {"t1"}
    assert exported == {"p1"}


def test_bfs_reachable_traverses_and_skips_visited() -> None:
    """_bfs_reachable returns the transitive closure and skips already-visited
    neighbors (diamond graph)."""
    from hypergumbo_core.cli import _bfs_reachable

    assert _bfs_reachable(set(), {"a": ["b"]}) == set()
    # diamond: c is reachable from both a and b → second visit is skipped.
    assert _bfs_reachable({"a"}, {"a": ["b", "c"], "b": ["c"]}) == {"a", "b", "c"}


def _run_dead_code_clh(tmp_path: Path, nodes: list, edges: list, threshold):
    """Run cmd_dead_code_maybe (entrypoints seeds) with an optional
    ``cross_lang_threshold`` (None → omit, exercising the getattr default)."""
    import argparse
    import io
    import sys

    bm_path = tmp_path / "hg.json"
    bm_path.write_text(json.dumps({
        "schema_version": "0.2.3", "nodes": nodes,
        "edges": _with_call_evidence(nodes, edges),
    }))
    kwargs = {
        "path": str(tmp_path), "input": str(bm_path), "format": "json",
        "seeds": "entrypoints", "min_confidence": 0.0,
    }
    if threshold is not None:
        kwargs["cross_lang_threshold"] = threshold
    args = argparse.Namespace(**kwargs)
    out = io.StringIO()
    old = sys.stdout
    sys.stdout = out
    try:
        rc = cmd_dead_code_maybe(args)
    finally:
        sys.stdout = old
    assert rc == 0
    return json.loads(out.getvalue())


def _clh_fixture(tmp_path: Path):
    """A Go function whose name appears as a string in a Python file (CLH=1),
    plus a route entrypoint. ProcessPayment has no edges → dead candidate."""
    go_dir = tmp_path / "pkg"
    go_dir.mkdir()
    (go_dir / "handler.go").write_text("package pkg\nfunc ProcessPayment() {}\n")
    (tmp_path / "app.py").write_text(
        'import requests\nrequests.post("/api/ProcessPayment")\n',
    )
    nodes = [
        {"id": "go:pkg/handler.go:2-2:ProcessPayment:function", "name": "ProcessPayment",
         "kind": "function", "language": "go", "path": "pkg/handler.go",
         "span": {"start_line": 2, "end_line": 2}},
        {"id": "py:app.py:1-2:main:function", "name": "main", "kind": "function",
         "language": "python", "path": "app.py", "span": {"start_line": 1, "end_line": 2},
         "meta": {"is_main": True, "framework_role": "route"}},
    ]
    return nodes, []


class TestDispatchF7CrossLanguageDemoter:
    """cross_language_hits is consumed as a false-positive DEMOTER
    (dispatch:F7, WI-gavub). A candidate whose name appears in
    >= cross_lang_threshold other-language files is near-certainly reached
    via a cross-language path (framework dispatch, HTTP route, RPC, FFI) —
    excluded from the dead set."""

    def test_demoter_excludes_at_threshold_1(self, tmp_path: Path) -> None:
        nodes, edges = _clh_fixture(tmp_path)
        out = _run_dead_code_clh(tmp_path, nodes, edges, threshold=1)
        dead = {d["name"] for d in out["dead_candidates"]}
        assert "ProcessPayment" not in dead
        assert out["summary"]["demoted_cross_language"] == 1

    def test_demoter_disabled_at_zero_keeps_candidate(self, tmp_path: Path) -> None:
        nodes, edges = _clh_fixture(tmp_path)
        out = _run_dead_code_clh(tmp_path, nodes, edges, threshold=0)
        dead = {d["name"] for d in out["dead_candidates"]}
        assert "ProcessPayment" in dead
        assert out["summary"]["demoted_cross_language"] == 0

    def test_default_threshold_keeps_low_clh(self, tmp_path: Path) -> None:
        # CLH=1 is below the default threshold (3) → not demoted (some genuine
        # dead code has a single coincidental cross-language hit).
        nodes, edges = _clh_fixture(tmp_path)
        out = _run_dead_code_clh(tmp_path, nodes, edges, threshold=None)
        dead = {d["name"] for d in out["dead_candidates"]}
        assert "ProcessPayment" in dead
        assert out["summary"]["demoted_cross_language"] == 0


class TestProductionCallablesClassBExclusion:
    """ADR-0031 Class-B synthetic linker stand-ins (protocol_origin
    populated, language=None) are not real source callables. They must NOT enter
    the dead-code candidate universe — otherwise they are ~100% flagged dead,
    since language-scoped seeds/entrypoints can never match a language=None node
    (INV-disin)."""

    def test_class_b_synthetic_excluded_from_production_candidates(self) -> None:
        from hypergumbo_core.cli import production_callables

        synthetic = {
            "id": "go:events.go:6-6:done:function",
            "kind": "function",
            "language": None,
            "protocol_origin": "event_sourcing",
            "path": "events.go",
        }
        real = {
            "id": "go:app.go:1-3:main:function",
            "kind": "function",
            "language": "go",
            "path": "app.go",
        }
        production, _test, _exported = production_callables([synthetic, real])
        assert synthetic["id"] not in production, (
            "Class-B synthetic (protocol_origin set) must not be a dead-code candidate"
        )
        assert real["id"] in production, "a real source callable must stay a candidate"

    def test_class_a_route_marker_stays_candidate(self) -> None:
        # Guard against over-exclusion: a Class-A route marker (framework_role
        # set, real language, NO protocol_origin) is a legitimate callable and
        # must remain a candidate — the predicate is protocol_origin, not
        # framework_role and not language-is-None.
        from hypergumbo_core.cli import production_callables

        route_marker = {
            "id": "python:app.py:1-3:home:function",
            "kind": "function",
            "language": "python",
            "framework_role": "route",
            "path": "app.py",
        }
        production, _t, _e = production_callables([route_marker])
        assert route_marker["id"] in production


class TestPerCandidateReachabilityCohort:
    """The reachability cohort must be ON each candidate, not only in the
    summary (WI-jozah).

    "Reachable only from tests" means the function has tests but no production
    caller, so the tests are load-bearing for nothing and the coverage gate is
    actively concealing the deadness. That is the highest-value cohort in the
    output; an aggregate ``test_only_reachable`` count alone would let a
    consumer count it but not filter it, so each candidate carries a
    ``reachability`` label.

    The label has two values, ``test_only`` / ``unreachable``. A third
    ``entrypoint_only`` value would partition nothing: a dead candidate is by
    definition not reachable from the *production* seeds, and those are a
    superset of the entrypoint seeds — so every dead candidate is
    entrypoint-only-dead by construction. ``entrypoint_only_dead`` is a
    different, larger cohort, which is why it stays a summary count. The
    per-candidate discriminator is binary, and it is the one with an action
    attached.
    """

    def test_test_only_candidate_is_labelled(self, tmp_path: Path) -> None:
        rc, out, _ = _run_dead_code_f2(
            tmp_path, _f2_behavior_map(), seeds="production",
        )
        assert rc == 0
        by_name = {
            d["name"]: d for d in json.loads(out)["dead_candidates"]
        }
        # ``tested_fn`` is called only from ``tests/test_svc.py``.
        assert by_name["tested_fn"]["reachability"] == "test_only"

    def test_unreachable_candidate_is_labelled(self, tmp_path: Path) -> None:
        rc, out, _ = _run_dead_code_f2(
            tmp_path, _f2_behavior_map(), seeds="production",
        )
        by_name = {
            d["name"]: d for d in json.loads(out)["dead_candidates"]
        }
        # ``truly_dead`` has no caller at all, test or otherwise.
        assert by_name["truly_dead"]["reachability"] == "unreachable"

    def test_labels_partition_and_reconcile_against_their_own_denominator(
        self, tmp_path: Path,
    ) -> None:
        """The per-item labels must reconcile — with the RIGHT aggregate.

        ``test_only_reachable`` counts the cohort over *all production
        symbols*, while the emitted candidate list has the FP demoters applied
        (generated files, cross-language name hits, virtual-dispatch
        overrides). On this fixture nothing is demoted, so the two happen to
        be equal, but on a real repository they diverge — asserting equality
        with ``test_only_reachable`` would pass here and be false there.

        So the summary publishes both denominators and this asserts the
        relationship that is actually invariant: the candidate-scoped count
        (``test_only_reachable_candidates``) is exact, and it can only be ≤
        the production-scoped one.
        """
        rc, out, _ = _run_dead_code_f2(
            tmp_path, _f2_behavior_map(), seeds="production",
        )
        data = json.loads(out)
        summary = data["summary"]
        labels = [d["reachability"] for d in data["dead_candidates"]]
        assert set(labels) <= {"test_only", "unreachable"}
        assert (
            labels.count("test_only")
            == summary["test_only_reachable_candidates"]
        )
        assert (
            summary["test_only_reachable_candidates"]
            <= summary["test_only_reachable"]
        )
        # Non-vacuity: both cohorts must be present, or the partition is
        # untested and any constant would satisfy the assertions above.
        assert labels.count("test_only") >= 1
        assert labels.count("unreachable") >= 1

    def test_both_denominators_are_null_together(self, tmp_path: Path) -> None:
        """Neither count exists outside the production view — and they agree.

        A pair of fields where one is null and the other is 0 would invite
        exactly the misreading the pair exists to prevent.
        """
        rc, out, _ = _run_dead_code_f2(
            tmp_path, _f2_behavior_map(), seeds="entrypoints",
        )
        summary = json.loads(out)["summary"]
        assert summary["test_only_reachable"] is None
        assert summary["test_only_reachable_candidates"] is None

    def test_label_is_null_when_the_cohort_was_not_computed(
        self, tmp_path: Path,
    ) -> None:
        """Parity with the summary bucket, which is null under explicit modes.

        Emitting ``unreachable`` here would be a lie of exactly the kind this
        label exists to prevent: under ``--seeds entrypoints`` no test-seeded walk ran, so
        the tool does not know which cohort a candidate is in. Absence of
        knowledge gets ``null``, not a default.
        """
        rc, out, _ = _run_dead_code_f2(
            tmp_path, _f2_behavior_map(), seeds="entrypoints",
        )
        data = json.loads(out)
        assert data["summary"]["test_only_reachable"] is None
        assert all(
            d["reachability"] is None for d in data["dead_candidates"]
        )

    def test_text_output_annotates_the_cohort(self, tmp_path: Path) -> None:
        """A disclosure only under ``--json`` is half shipped.

        The text renderer must annotate the cohort too — the same rule taint
        applies to its exclusion bucket (WI-bifob).
        """
        rc, out, _ = _run_dead_code_f2(
            tmp_path, _f2_behavior_map(), seeds="production", fmt="text",
        )
        assert rc == 0
        lines = [ln for ln in out.splitlines() if "tested_fn" in ln]
        assert lines and "test-only" in lines[0]
        dead_lines = [ln for ln in out.splitlines() if "truly_dead" in ln]
        assert dead_lines and "test-only" not in dead_lines[0]


class TestConstructionEdgesAreReachability:
    """Constructing an object makes its constructor reachable (INV-kahig).

    ``_REACHABILITY_EDGE_TYPES`` is the registry's call family
    (``call_family_edge_types()``, which includes ``instantiates``) plus
    ``dispatches_to`` and ``wraps``. Without ``instantiates``, the dead-code
    BFS would skip construction edges, so a class reached only by
    ``new Foo()`` would have its constructor AND everything transitively
    downstream of it reported as dead.

    ``TAINT_CALL_EDGE_TYPES`` and ``verify_claims._CALL_SITE_EDGE_TYPES``
    derive their call-family half from the same registry rather than holding
    a private edge-type set (INV-lalad).
    """

    _EDGES: ClassVar[list[dict[str, Any]]] = [
        {"src": "main", "dst": "init", "type": "instantiates"},
        {"src": "init", "dst": "polish", "type": "calls"},
    ]

    def _reachable(self, edge_types: set[str]) -> set[str]:
        from hypergumbo_core.cli import _bfs_reachable

        graph: dict[str, list[str]] = {}
        for edge in self._EDGES:
            if edge["type"] in edge_types:
                graph.setdefault(edge["src"], []).append(edge["dst"])
        return set(_bfs_reachable({"main"}, graph))

    def test_construction_edge_carries_reachability(self) -> None:
        from hypergumbo_core.axis_meta_keys import call_family_edge_types

        live = call_family_edge_types() | {"dispatches_to", "wraps"}
        assert self._reachable(live) == {"main", "init", "polish"}

    def test_the_old_narrow_set_loses_both_downstream_symbols(self) -> None:
        """POSITIVE CONTROL — shows the assertion above depends on
        ``instantiates`` being in the set rather than passing for some
        unrelated reason. Without ``instantiates`` the BFS reaches ONLY the
        seed: ``init`` is unreachable because nothing calls it, and ``polish``
        is collateral because its only caller is.
        """
        assert self._reachable({"calls", "dispatches_to", "wraps"}) == {"main"}

    def test_reachability_derives_the_call_family_from_the_registry(self) -> None:
        """The set must not restate the call family — a restated copy drifts from the registry."""
        from hypergumbo_core.axis_meta_keys import call_family_edge_types

        assert "instantiates" in call_family_edge_types()
        assert "calls" in call_family_edge_types()
