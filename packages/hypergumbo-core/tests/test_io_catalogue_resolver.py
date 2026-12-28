# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/cli.py, packages/hypergumbo-core/src/hypergumbo_core/cli_parser.py, packages/hypergumbo-core/src/hypergumbo_core/commands/io_catalogs.py, packages/hypergumbo-core/src/hypergumbo_core/commands/io_boundaries.py, packages/hypergumbo-core/src/hypergumbo_core/commands/slice.py, packages/hypergumbo-core/src/hypergumbo_core/commands/verify_claims.py, packages/hypergumbo-core/src/hypergumbo_core/commands/taint_coverage.py, packages/hypergumbo-core/src/hypergumbo_core/commands/survey.py
"""One I/O catalogue resolver, and each output names its question (WI-tobit).

THE GAP. Each view that classifies I/O assembled its catalogues in a loop of
its own -- io-boundaries, verify-claims, ``slice --io-boundary`` and the
self-claims coverage guard -- and the copies drifted: slice read no overlay
at all, the guard read only the claims file's, and the two commands that
did read them applied different include rules. So one configuration gave one
user two answers about the same call.

THE INVARIANT. Every consumer calls ``cli._resolve_io_catalogs`` (overlays,
shipped defaults, the include rule, language keying, the disclosures), and
for one configuration every consumer loads the same rows. Where two outputs
answer different questions about a module, each output says which.

Every test asserts reach first (the overlay row is present, the command did
call the resolver) and then the property, so a test that stops exercising
its case fails rather than passing on an empty set.
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any, ClassVar

import pytest
import yaml

import hypergumbo_core.cli as cli
from hypergumbo_core.cli import build_parser
from hypergumbo_core.schema import SCHEMA_VERSION

# ---------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------

_PY_CALLER = "python:src/app.py:1-5:run:function"
_PY_DEP = "python:zorblib:0-0:frob:external_symbol"

#: A python overlay the operator vouches for (no provenance line).
_YOURS = """\
language: python
status: overlay
net_send:
  - module: zorblib
    functions: [frob]
    notes: Constructed row (WI-tobit).
"""


def _node(sym_id: str, *, external: bool = False, ecosystem: str | None = None,
          path: str = "src/app.py") -> dict[str, Any]:
    lang = sym_id.split(":", 1)[0]
    name = sym_id.split(":")[-2]
    node: dict[str, Any] = {
        "id": sym_id, "name": name, "language": lang,
        "kind": "external_symbol" if external else "function",
        "path": "<external>" if external else path,
        "span": {"start_line": 1, "end_line": 5},
    }
    if external:
        meta: dict[str, Any] = {"external_boundary": True}
        if ecosystem is not None:
            meta["ecosystem"] = ecosystem
        node["meta"] = meta
        node["supply_chain"] = {"tier": 3, "tier_name": "external_dep"}
    else:
        node["supply_chain"] = {"tier": 1, "tier_name": "first_party"}
    return node


def _write_map(tmp_path: Path, nodes: list[dict[str, Any]],
               edges: list[dict[str, Any]]) -> Path:
    path = tmp_path / "hg.json"
    path.write_text(json.dumps({
        "schema_version": SCHEMA_VERSION, "nodes": nodes, "edges": edges,
    }))
    return path


def _calls(src: str, dst: str, **extra: Any) -> dict[str, Any]:
    edge: dict[str, Any] = {
        "id": f"edge:{src}->{dst}", "src": src, "dst": dst, "type": "calls",
        "confidence": 0.9,
    }
    edge.update(extra)
    return edge


def _py_map(tmp_path: Path) -> Path:
    return _write_map(
        tmp_path,
        [_node(_PY_CALLER), _node(_PY_DEP, external=True, ecosystem="third_party")],
        [_calls(_PY_CALLER, _PY_DEP)],
    )


def _claims(tmp_path: Path, constraint: dict[str, Any], *,
            io_overlays: list[str] | None = None) -> Path:
    doc: dict[str, Any] = {"claims": [{
        "id": "C-1", "text": "a claim", "constraint": constraint,
    }]}
    if io_overlays:
        doc["extra_catalogs"] = {"io_primitives": io_overlays}
    path = tmp_path / "claims.yaml"
    path.write_text(yaml.dump(doc))
    return path


def _io_args(repo: Path, hg: Path, *extra: str) -> argparse.Namespace:
    return build_parser().parse_args(
        ["io-boundaries", str(repo), "--input", str(hg), "--json", *extra],
    )


def _vc_args(repo: Path, hg: Path, claims: Path, *extra: str) -> argparse.Namespace:
    return build_parser().parse_args(
        ["verify-claims", str(repo), "--input", str(hg), "--claims",
         str(claims), "--json", *extra],
    )


def _isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """An XDG config home of the test's own, empty; returned for seeding."""
    xdg = tmp_path / "xdg"
    (xdg / "hypergumbo").mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return xdg


def _record(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Wrap the resolver so a test sees what each command assembled."""
    seen: list[Any] = []
    real = cli._resolve_io_catalogs

    def spy(*a: Any, **kw: Any) -> Any:
        out = real(*a, **kw)
        seen.append(out)
        return out

    monkeypatch.setattr(cli, "_resolve_io_catalogs", spy)
    return seen


def _rows(resolved: Any) -> dict[str, list[tuple[str, str, str, bool]]]:
    return {
        lang: sorted(
            (p.boundary, p.module, p.name, bool(getattr(p, "unvouched", False)))
            for p in cat.primitives
        )
        for lang, cat in resolved.catalogs.items()
    }


def _has_row(resolved: Any, module: str, name: str) -> bool:
    return any(
        p.module == module and p.name == name
        for cat in resolved.catalogs.values() for p in cat.primitives
    )


def _has_community_row(resolved: Any) -> bool:
    return any(
        getattr(p, "unvouched", False)
        for cat in resolved.catalogs.values() for p in cat.primitives
    )


# ---------------------------------------------------------------------------
# 1. the one resolver
# ---------------------------------------------------------------------------

class TestOneResolver:
    """io-boundaries and verify-claims assemble their catalogues in one place."""

    def _both(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
              capsys: pytest.CaptureFixture[str], *extra: str,
              claims_overlays: list[str] | None = None) -> tuple[Any, Any]:
        hg = _py_map(tmp_path)
        claims = _claims(tmp_path, {"boundary": "net_send", "must_not_exist": True},
                         io_overlays=claims_overlays)
        seen = _record(monkeypatch)
        assert cli.cmd_io_boundaries(_io_args(tmp_path, hg, *extra)) == 0
        cli.cmd_verify_claims(_vc_args(tmp_path, hg, claims, *extra))
        capsys.readouterr()
        assert len(seen) == 2, "each command calls the resolver once"
        return seen[0], seen[1]

    def test_the_user_channel(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                              capsys: pytest.CaptureFixture[str]) -> None:
        xdg = _isolate(monkeypatch, tmp_path)
        channel = xdg / "hypergumbo" / "io_primitives.d"
        channel.mkdir()
        (channel / "mine.yaml").write_text(_YOURS)
        io, vc = self._both(tmp_path, monkeypatch, capsys)
        assert _has_row(io, "zorblib", "frob")
        assert [o for _, o in io.loaded] == ["user_channel"] == [o for _, o in vc.loaded]
        assert _rows(io) == _rows(vc)

    def test_config_toml(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                         capsys: pytest.CaptureFixture[str]) -> None:
        xdg = _isolate(monkeypatch, tmp_path)
        overlay = tmp_path / "mine.yaml"
        overlay.write_text(_YOURS)
        (xdg / "hypergumbo" / "config.toml").write_text(
            f'io_primitives = ["{overlay}"]\n')
        io, vc = self._both(tmp_path, monkeypatch, capsys)
        assert _has_row(io, "zorblib", "frob")
        assert [o for _, o in io.loaded] == ["config"] == [o for _, o in vc.loaded]
        assert _rows(io) == _rows(vc)

    def test_the_flag(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                      capsys: pytest.CaptureFixture[str]) -> None:
        _isolate(monkeypatch, tmp_path)
        overlay = tmp_path / "mine.yaml"
        overlay.write_text(_YOURS)
        io, vc = self._both(tmp_path, monkeypatch, capsys,
                            "--io-primitives", str(overlay))
        assert _has_row(io, "zorblib", "frob")
        assert [o for _, o in io.loaded] == ["cli"] == [o for _, o in vc.loaded]
        assert _rows(io) == _rows(vc)

    def test_the_claims_file_loads_what_the_flag_loads(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """io-boundaries has no claims file; the same overlay named by the
        flag there and by the claims file here gives the same rows."""
        _isolate(monkeypatch, tmp_path)
        overlay = tmp_path / "mine.yaml"
        overlay.write_text(_YOURS)
        hg = _py_map(tmp_path)
        claims = _claims(tmp_path, {"boundary": "net_send", "must_not_exist": True},
                         io_overlays=[str(overlay)])
        seen = _record(monkeypatch)
        assert cli.cmd_io_boundaries(
            _io_args(tmp_path, hg, "--io-primitives", str(overlay))) == 0
        cli.cmd_verify_claims(_vc_args(tmp_path, hg, claims))
        capsys.readouterr()
        io, vc = seen
        assert _has_row(vc, "zorblib", "frob")
        assert [o for _, o in vc.loaded] == ["claims_file"]
        assert _rows(io) == _rows(vc)

    def test_no_default_overlays(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                 capsys: pytest.CaptureFixture[str]) -> None:
        _isolate(monkeypatch, tmp_path)
        io_on, vc_on = self._both(tmp_path, monkeypatch, capsys)
        assert _has_community_row(io_on) and _has_community_row(vc_on)
        io, vc = self._both(tmp_path, monkeypatch, capsys, "--no-default-overlays")
        assert not _has_community_row(io)
        assert _rows(io) == _rows(vc)

    def test_a_bad_overlay_keeps_each_commands_exit_code(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _isolate(monkeypatch, tmp_path)
        hg = _py_map(tmp_path)
        claims = _claims(tmp_path, {"boundary": "net_send", "must_not_exist": True})
        missing = str(tmp_path / "missing.yaml")
        assert cli.cmd_io_boundaries(
            _io_args(tmp_path, hg, "--io-primitives", missing)) == 2
        assert cli.cmd_verify_claims(
            _vc_args(tmp_path, hg, claims, "--io-primitives", missing)) == 2
        assert "missing.yaml" in capsys.readouterr().err

    def test_keyed_by_the_requested_and_the_catalogue_language(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _isolate(monkeypatch, tmp_path)
        out = cli._resolve_io_catalogs(
            argparse.Namespace(), ["typescript", "nosuchlang", ""],
            repo_root=None, disclose=False,
        )
        assert out.catalogs["typescript"] is out.catalogs["javascript"]
        assert out.unsupported == ["nosuchlang"]
        assert capsys.readouterr().err == ""

    def test_disclose_prints_the_same_banners(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _isolate(monkeypatch, tmp_path)
        overlay = tmp_path / "mine.yaml"
        overlay.write_text(_YOURS)
        args = argparse.Namespace(io_primitives=[str(overlay)])
        cli._resolve_io_catalogs(args, ["python", "go"], repo_root=None)
        err = capsys.readouterr().err
        assert "loaded community I/O rows" in err
        assert "Loaded 1 I/O primitive overlay(s)" in err
        assert "'go' is in_progress" in err


# ---------------------------------------------------------------------------
# 2. slice --io-boundary reads the same catalogues (claim 1)
# ---------------------------------------------------------------------------

_GO_REGISTER = "go:web/server.go:12-14:Register:function"
_GO_HEALTH = "go:web/server.go:8-10:health:function"
_GIN_GET = "go:github.com/gin-gonic/gin.Engine:0-0:GET:external_symbol"
_GIN_JSON = "go:github.com/gin-gonic/gin.Context:0-0:JSON:external_symbol"

#: A deliberately wrong row: gin's GET is no file write. It only shows which
#: views load an overlay.
_GO_GIN_GET_FS_WRITE = """\
language: go
retrieved: 2026-10-30
fs_write:
  - module: github.com/gin-gonic/gin
    functions: [GET]
    notes: Constructed row (WI-tobit).
"""


def _gin_call(src: str, dst: str) -> dict[str, Any]:
    module, name = dst.split(":")[1], dst.split(":")[3]
    return _calls(src, dst, dst_ref={"lang": "go", "module_path": module,
                                     "name": name},
                  meta={"call_construct": "method"}, is_resolved=False)


def _go_map(tmp_path: Path) -> Path:
    """A gin route: Register calls Engine.GET, health calls Context.JSON."""
    return _write_map(
        tmp_path,
        [_node(_GO_REGISTER, path="web/server.go"),
         _node(_GO_HEALTH, path="web/server.go"),
         _node(_GIN_GET, external=True), _node(_GIN_JSON, external=True)],
        [_gin_call(_GO_REGISTER, _GIN_GET), _gin_call(_GO_HEALTH, _GIN_JSON)],
    )


class TestSliceReadsTheCatalogues:
    def _slice(self, tmp_path: Path, entry: str, boundary: str,
               *extra: str) -> tuple[int, list[str]]:
        hg = _go_map(tmp_path)
        out = tmp_path / "slice.json"
        args = build_parser().parse_args(
            ["slice", str(hg), "--entry", entry, "--io-boundary", boundary,
             "--out", str(out), *extra])
        rc = cli.cmd_slice(args)
        if rc != 0:
            return rc, []
        return rc, json.loads(out.read_text())["feature"]["edge_ids"]

    def test_a_user_channel_row_reaches_the_slice(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        xdg = _isolate(monkeypatch, tmp_path)
        assert self._slice(tmp_path, "Register", "fs_write") == (0, [])
        channel = xdg / "hypergumbo" / "io_primitives.d"
        channel.mkdir()
        (channel / "gin.yaml").write_text(_GO_GIN_GET_FS_WRITE)
        rc, kept = self._slice(tmp_path, "Register", "fs_write")
        assert rc == 0 and kept == [f"edge:{_GO_REGISTER}->{_GIN_GET}"]
        assert "Loaded 1 I/O primitive overlay(s)" in capsys.readouterr().err

    def test_the_overlay_flag(self, tmp_path: Path,
                              monkeypatch: pytest.MonkeyPatch) -> None:
        _isolate(monkeypatch, tmp_path)
        overlay = tmp_path / "gin.yaml"
        overlay.write_text(_GO_GIN_GET_FS_WRITE)
        rc, kept = self._slice(tmp_path, "Register", "fs_write",
                               "--io-primitives", str(overlay))
        assert rc == 0 and kept == [f"edge:{_GO_REGISTER}->{_GIN_GET}"]

    def test_no_default_overlays_drops_a_community_row(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _isolate(monkeypatch, tmp_path)
        # reach: the shipped community gin overlay classifies Context.JSON
        rc, kept = self._slice(tmp_path, "health", "net_send")
        assert rc == 0 and kept == [f"edge:{_GO_HEALTH}->{_GIN_JSON}"]
        assert "--no-default-overlays" in capsys.readouterr().err
        rc, kept = self._slice(tmp_path, "health", "net_send",
                               "--no-default-overlays")
        assert (rc, kept) == (0, [])

    def test_a_bad_overlay_exits_2(self, tmp_path: Path,
                                   monkeypatch: pytest.MonkeyPatch,
                                   capsys: pytest.CaptureFixture[str]) -> None:
        _isolate(monkeypatch, tmp_path)
        rc, _ = self._slice(tmp_path, "health", "net_send",
                            "--io-primitives", str(tmp_path / "missing.yaml"))
        assert rc == 2
        assert "missing.yaml" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# 3. the self-claims coverage guard asks the resolver (claim 6)
# ---------------------------------------------------------------------------

#: A user-channel overlay granting completeness to a dependency: the operator
#: vouches that zorblib performs no I/O.
_ZORB_GRANT = """\
language: python
retrieved: "2026-12-08"
module_completeness:
  - module: zorblib
    completeness: complete
    retrieved: "2026-12-08"
    notes: Constructed grant (WI-tobit).
"""


def _verdicts(capsys: pytest.CaptureFixture[str], rc: int) -> list[dict[str, Any]]:
    out = capsys.readouterr().out
    assert rc in (0, 1, 3, 4), rc
    return json.loads(out)["verdicts"]


class TestTheGuardAsksTheResolver:
    def test_a_user_channel_grant_reaches_the_guard_and_verify_claims(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        from hypergumbo_core.claims_coverage_guard import claim_catalogs, coverage_of

        xdg = _isolate(monkeypatch, tmp_path)
        claims = _claims(tmp_path, {"boundary": "net_send", "must_not_exist": True})
        edges = [_calls(_PY_CALLER, _PY_DEP)]
        before = coverage_of(edges, claim_catalogs(claims, tmp_path))
        assert not before.complete and "zorblib" in before.reason  # reach
        channel = xdg / "hypergumbo" / "io_primitives.d"
        channel.mkdir()
        (channel / "zorb.yaml").write_text(_ZORB_GRANT)
        assert coverage_of(edges, claim_catalogs(claims, tmp_path)).complete
        # ... and verify-claims, on the same edge, agrees.
        hg = _py_map(tmp_path)
        rc = cli.cmd_verify_claims(_vc_args(tmp_path, hg, claims))
        (verdict,) = _verdicts(capsys, rc)
        assert verdict["verdict"] == "confirmed"

    def test_the_guard_reads_no_command_line(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """What the cron passes: defaults on, the claims file's overlays."""
        from hypergumbo_core.claims_coverage_guard import claim_catalogs

        _isolate(monkeypatch, tmp_path)
        seen = _record(monkeypatch)
        overlay = tmp_path / "mine.yaml"
        overlay.write_text(_YOURS)
        claims = _claims(tmp_path, {"boundary": "net_send", "must_not_exist": True},
                         io_overlays=[str(overlay)])
        claim_catalogs(claims, tmp_path)
        (resolved,) = seen
        assert [o for _, o in resolved.loaded] == ["claims_file"]
        assert _has_row(resolved, "zorblib", "frob")
        assert _has_community_row(resolved)


# ---------------------------------------------------------------------------
# 4. verify-claims builds the external_potential chains (claim 2)
# ---------------------------------------------------------------------------

class TestVerifyClaimsSeesExternalPotential:
    _NO_EP: ClassVar[dict[str, Any]] = {
        "boundary": "external_potential", "must_not_exist": True,
    }

    def test_a_must_not_exist_claim_sees_the_chain_io_boundaries_lists(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _isolate(monkeypatch, tmp_path)
        hg = _go_map(tmp_path)
        assert cli.cmd_io_boundaries(_io_args(tmp_path, hg)) == 0
        io = json.loads(capsys.readouterr().out)
        assert io["external_potential_edges"] == 1  # reach: gin's GET
        claims = _claims(tmp_path, self._NO_EP)
        rc = cli.cmd_verify_claims(_vc_args(tmp_path, hg, claims))
        (verdict,) = _verdicts(capsys, rc)
        assert verdict["verdict"] == "violated"
        assert verdict["evidence_count"] == 1

    def test_artifact_scope_still_holds(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The chains come from the scoped edges: a caller outside the shipped
        tree contributes none, one inside it does."""
        _isolate(monkeypatch, tmp_path)
        (tmp_path / "pyproject.toml").write_text('[project]\nname = "app"\n')
        (tmp_path / "src").mkdir()
        outside = "python:tools/gen.py:1-5:gen:function"
        other_dep = "python:blorblib:0-0:frob:external_symbol"
        hg = _write_map(
            tmp_path,
            [_node(_PY_CALLER), _node(outside, path="tools/gen.py"),
             _node(_PY_DEP, external=True, ecosystem="third_party"),
             _node(other_dep, external=True, ecosystem="third_party")],
            [_calls(_PY_CALLER, _PY_DEP), _calls(outside, other_dep)],
        )
        claims = _claims(tmp_path, {"boundary": "external_potential",
                                    "max_chains": 0})
        # Control: the whole repository counts both callers' chains.
        rc = cli.cmd_verify_claims(_vc_args(tmp_path, hg, claims))
        (verdict,) = _verdicts(capsys, rc)
        assert verdict["verdict"] == "violated"
        assert verdict["evidence_count"] == 2
        doc = yaml.safe_load(claims.read_text())
        doc["analysis_scope"] = "shipped_artifact"
        claims.write_text(yaml.dump(doc))
        rc = cli.cmd_verify_claims(_vc_args(tmp_path, hg, claims))
        (verdict,) = _verdicts(capsys, rc)
        assert verdict["verdict"] == "violated"
        assert verdict["evidence_count"] == 1


# ---------------------------------------------------------------------------
# 5. one question: which catalogue speaks for this call (claim 4a)
# ---------------------------------------------------------------------------

def _boundary_map(raw_edges: list[dict[str, Any]], nodes: list[dict[str, Any]],
                  catalogs: dict[str, Any]) -> Any:
    from hypergumbo_core.io_boundary import compute_boundary_map

    return compute_boundary_map(
        cli._rehydrate_io_boundary_edges(raw_edges), catalogs,
        nodes_by_id={n["id"]: n for n in nodes},
    )


class TestTheCalleesCatalogueSpeaks:
    def test_a_python_call_into_a_c_module_is_judged_by_the_c_catalogue(self) -> None:
        """``os`` is enumerated by the python catalogue and not by C's: the
        call is C's, and both views now say it is unclassified."""
        from hypergumbo_core.io_boundary import load_catalog
        from hypergumbo_core.verify_claims import _adjudicate_external_modules

        py, c = load_catalog("python"), load_catalog("c")
        assert py.module_io_is_enumerated("os")  # reach: the two disagree
        assert not c.module_io_is_enumerated("os")
        dst = "c:os:0-0:frobx:external_symbol"
        raw = [_calls(_PY_CALLER, dst,
                      dst_ref={"lang": "c", "module_path": "os", "name": "frobx"})]
        catalogs = {"python": py, "c": c}
        bmap = _boundary_map(raw, [_node(_PY_CALLER), _node(dst, external=True)],
                             catalogs)
        assert bmap.external_potential_edges == 1
        assert bmap.untraced_modules["unknown"] == ["os"]
        assert sorted(_adjudicate_external_modules(raw, catalogs).unknown) == ["os"]

    def test_a_cgo_call_stays_in_external_potential(self) -> None:
        """The C catalogue speaks for ``go:C:`` with no module hint; the chain
        keeps the module the edge states, so the bucket still names it."""
        from hypergumbo_core.io_boundary import catalog_for_call, load_catalog

        go_caller = "go:main.go:1-5:run:function"
        dst = "go:C:0-0:frobx:external_symbol"
        catalogs = {"go": load_catalog("go"), "c": load_catalog("c")}
        catalog, hint = catalog_for_call(catalogs, dst)
        assert catalog is catalogs["c"] and hint is None
        bmap = _boundary_map(
            [_calls(go_caller, dst)],
            [_node(go_caller, path="main.go"), _node(dst, external=True)],
            catalogs,
        )
        (chain,) = bmap.entries["external_potential"].chains
        assert (chain.primitive, chain.io_module) == ("C.frobx", "C")

    def test_starvation_asks_the_callees_catalogue(self) -> None:
        """``java.io.File`` declares only methods; a constructor call into it
        from another language's caller is starved under the java catalogue
        and was invisible under the caller's."""
        from hypergumbo_core.io_boundary import load_catalog
        from hypergumbo_core.verify_claims import method_starved_modules

        dst = "java:java.io.File:0-0:File:external_symbol"
        raw = [_calls(_PY_CALLER, dst, meta={"call_construct": "constructor"})]
        assert method_starved_modules(raw, {"python": load_catalog("python")}) == []
        catalogs = {"python": load_catalog("python"), "java": load_catalog("java")}
        assert method_starved_modules(raw, catalogs) == ["java.io.File"]


_FROBNET = """\
language: {lang}
retrieved: 2026-10-30
net_send:
  - module: frobnet
    functions: [post]
    notes: Constructed row (WI-tobit).
"""


def _frobnet(tmp_path: Path, lang: str) -> Path:
    path = tmp_path / f"frobnet-{lang}.yaml"
    path.write_text(_FROBNET.format(lang=lang))
    return path


def _names_frobnet(catalog: Any) -> bool:
    return any(p.module == "frobnet" and p.name == "post" for p in catalog.primitives)


class TestAnOverlayReachesTheLanguageItNames:
    def test_a_javascript_overlay_reaches_the_taint_arms_typescript(
        self, tmp_path: Path,
    ) -> None:
        from hypergumbo_core.io_boundary import load_catalog
        from hypergumbo_core.taint import load_full_taint_catalog

        overlay = _frobnet(tmp_path, "javascript")
        assert _names_frobnet(load_catalog("typescript", overlay_paths=[overlay]))
        sinks = load_full_taint_catalog(io_overlay_paths=[overlay])
        for lang in ("javascript", "typescript"):
            assert any("frobnet" in str(s) for s in sinks.sinks_for_language(lang)), lang

    def test_a_typescript_overlay_is_accepted_for_typescript_only(
        self, tmp_path: Path,
    ) -> None:
        from hypergumbo_core.io_boundary import load_catalog
        from hypergumbo_core.taint import load_full_taint_catalog

        overlay = _frobnet(tmp_path, "typescript")
        assert _names_frobnet(load_catalog("typescript", overlay_paths=[overlay]))
        assert not _names_frobnet(load_catalog("javascript", overlay_paths=[overlay]))
        sinks = load_full_taint_catalog(io_overlay_paths=[overlay])
        assert any("frobnet" in str(s) for s in sinks.sinks_for_language("typescript"))
        assert not any("frobnet" in str(s) for s in sinks.sinks_for_language("javascript"))

    def test_the_resolver_keeps_javascripts_own_catalogue(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _isolate(monkeypatch, tmp_path)
        overlay = _frobnet(tmp_path, "typescript")
        out = cli._resolve_io_catalogs(
            argparse.Namespace(io_primitives=[str(overlay)]),
            ["javascript", "typescript"], repo_root=None, disclose=False,
        )
        assert _names_frobnet(out.catalogs["typescript"])
        assert not _names_frobnet(out.catalogs["javascript"])


# ---------------------------------------------------------------------------
# 6. one question: which module is behind this unclassified call (claim 4b)
# ---------------------------------------------------------------------------

class TestAnIncludeSetIsNamedPerHeader:
    _CALLER = "cpp:main.cpp:5-9:run:function"
    _DST = "cpp:external:0-0:frobnicate:external_symbol"

    def _run(self, headers: list[str]) -> tuple[Any, set[str]]:
        from hypergumbo_core.io_boundary import load_catalog
        from hypergumbo_core.module_sets import module_slot
        from hypergumbo_core.verify_claims import _adjudicate_external_modules

        slot = module_slot(headers)
        raw = [_calls(self._CALLER, self._DST, dst_ref={
            "lang": "cpp", "module_path": slot, "name": "frobnicate"})]
        catalogs = {"cpp": load_catalog("cpp")}
        bmap = _boundary_map(
            raw, [_node(self._CALLER, path="main.cpp"),
                  _node(self._DST, external=True)], catalogs)
        return bmap, _adjudicate_external_modules(raw, catalogs).unknown

    def test_each_unenumerated_header_is_one_untraced_module(self) -> None:
        bmap, unknown = self._run(["stdio.h", "sys/socket.h", "string.h"])
        (chain,) = bmap.entries["external_potential"].chains
        assert chain.primitive == "stdio.h,sys/socket.h,string.h.frobnicate"
        assert bmap.untraced_modules["unknown"] == ["stdio", "string", "sys/socket"]
        assert sorted(unknown) == bmap.untraced_modules["unknown"]

    def test_an_enumerated_header_is_not_named(self) -> None:
        bmap, unknown = self._run(["math.h", "sys/socket.h"])
        assert bmap.untraced_modules["unknown"] == ["sys/socket"] == sorted(unknown)

    def test_a_slot_of_enumerated_headers_only_is_an_examined_negative(self) -> None:
        bmap, unknown = self._run(["math.h", "ctype.h"])
        assert "external_potential" not in bmap.entries
        assert unknown == set()


# ---------------------------------------------------------------------------
# 7. one question: is M a dependency (claim 5a)
# ---------------------------------------------------------------------------

class TestADependencyIsNamedByItsStamp:
    _CALLER = "typescript:src/app.ts:1-5:run:function"
    _DEP = "typescript:leftpad-io:0-0:frob:external_symbol"

    def test_a_manifest_declared_dependency_is_untraced_in_both_views(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """No stdlib list for typescript, so only the node stamp (which
        carries the package.json fallback) can say leftpad-io is a
        dependency."""
        from hypergumbo_core.io_boundary import load_catalog, module_ecosystem

        _isolate(monkeypatch, tmp_path)
        assert module_ecosystem(load_catalog("typescript"), "leftpad-io") is None
        hg = _write_map(
            tmp_path,
            [_node(self._CALLER, path="src/app.ts"),
             _node(self._DEP, external=True, ecosystem="third_party")],
            [_calls(self._CALLER, self._DEP)],
        )
        assert cli.cmd_io_boundaries(_io_args(tmp_path, hg)) == 0
        io = json.loads(capsys.readouterr().out)
        assert io["untraced_modules"]["third_party"] == ["leftpad-io"]
        claims = _claims(tmp_path, {"boundary": "net_send", "must_not_exist": True})
        rc = cli.cmd_verify_claims(_vc_args(tmp_path, hg, claims))
        (verdict,) = _verdicts(capsys, rc)
        assert verdict["verdict"] == "inconclusive"
        assert "untraced dependency source (leftpad-io)" in verdict["details"]

    def test_with_no_nodes_the_catalogue_answers(self) -> None:
        from hypergumbo_core.io_boundary import load_catalog
        from hypergumbo_core.verify_claims import (
            _adjudicate_external_modules,
            ecosystem_stamp_lookup,
        )

        raw = [_calls(_PY_CALLER, _PY_DEP)]
        catalogs = {"python": load_catalog("python")}
        assert _adjudicate_external_modules(raw, catalogs).untraced == {"zorblib"}
        stdlib = ecosystem_stamp_lookup([{"id": _PY_DEP, "meta": {"ecosystem": "stdlib"}}])
        assert _adjudicate_external_modules(
            raw, catalogs, ecosystem_of=stdlib).untraced == set()


# ---------------------------------------------------------------------------
# 8a. a detection and a coverage gap name which rows answered (claim 3)
# ---------------------------------------------------------------------------

_GIN_JSON_VOUCHED = """\
language: go
retrieved: 2026-10-30
net_send:
  - module: github.com/gin-gonic/gin.Context
    methods: [JSON]
    notes: Constructed row (WI-tobit).
"""


def _health_map(tmp_path: Path) -> Path:
    return _write_map(
        tmp_path,
        [_node(_GO_HEALTH, path="web/server.go"), _node(_GIN_JSON, external=True)],
        [_gin_call(_GO_HEALTH, _GIN_JSON)],
    )


class TestADetectionSaysWhoVouches:
    def _gin_chains(self, capsys: pytest.CaptureFixture[str],
                    args: argparse.Namespace) -> list[dict[str, Any]]:
        assert cli.cmd_io_boundaries(args) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["schema_version"] == "2.6"
        return [c for e in out["boundaries"].values() for c in e["chains"]
                if c["primitive"] == "github.com/gin-gonic/gin.Context.JSON"]

    def test_a_community_row_detection_is_marked_unvouched(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _isolate(monkeypatch, tmp_path)
        hg = _go_map(tmp_path)
        (chain,) = self._gin_chains(capsys, _io_args(tmp_path, hg))
        assert chain["boundary"] == "net_send"
        assert chain["unvouched"] is True
        # Control: the user's own row for the same call is vouched for.
        overlay = tmp_path / "mine.yaml"
        overlay.write_text(_GIN_JSON_VOUCHED)
        (chain,) = self._gin_chains(
            capsys, _io_args(tmp_path, hg, "--io-primitives", str(overlay)))
        assert chain["unvouched"] is False

    def test_a_re_tag_by_a_vouched_row_drops_the_stamp(self, tmp_path: Path) -> None:
        from hypergumbo_core.io_boundary import compute_boundary_map, load_catalog
        from hypergumbo_core.ir import Edge

        edges = [Edge.from_dict(_gin_call(_GO_HEALTH, _GIN_JSON))]
        compute_boundary_map(edges, {"go": load_catalog("go")})
        assert edges[0].meta["io_unvouched"] is True
        overlay = tmp_path / "mine.yaml"
        overlay.write_text(_GIN_JSON_VOUCHED)
        bmap = compute_boundary_map(edges, {"go": load_catalog("go", [overlay])})
        assert "io_unvouched" not in edges[0].meta
        (chain,) = bmap.entries["net_send"].chains
        assert chain.unvouched is False

    def test_coverage_names_no_row_and_unvouched_row_apart(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _isolate(monkeypatch, tmp_path)
        claims = _claims(tmp_path, {"boundary": "fs_write", "must_not_exist": True})
        rc = cli.cmd_verify_claims(_vc_args(tmp_path, _go_map(tmp_path), claims))
        (verdict,) = _verdicts(capsys, rc)
        assert verdict["verdict"] == "inconclusive"
        assert ("1 module(s) that no catalogue row classifies "
                "(github.com/gin-gonic/gin.Engine) and 1 module(s) classified "
                "only by community rows hypergumbo does not vouch for "
                "(github.com/gin-gonic/gin.Context)") in verdict["details"]
        assert "could not classify" not in verdict["details"]

    def test_only_unvouched_rows_name_only_that_errand(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _isolate(monkeypatch, tmp_path)
        claims = _claims(tmp_path, {"boundary": "fs_write", "must_not_exist": True})
        rc = cli.cmd_verify_claims(_vc_args(tmp_path, _health_map(tmp_path), claims))
        (verdict,) = _verdicts(capsys, rc)
        assert verdict["verdict"] == "inconclusive"
        assert "calls into 1 module(s) classified only by community rows" in verdict["details"]
        assert "no catalogue row classifies" not in verdict["details"]


# ---------------------------------------------------------------------------
# 8b. the repository's own module is named as such (claim 4c)
# ---------------------------------------------------------------------------

class TestTheRepositorysOwnModuleIsNamedAsSuch:
    _MAIN = "go:main.go:5-9:main:function"
    _UTIL = "go:github.com/acme/app/pkg/util:0-0:Do:external_symbol"
    _DEP = "go:github.com/zorb/zlib:0-0:Zap:external_symbol"

    def _map(self, tmp_path: Path) -> Path:
        (tmp_path / "go.mod").write_text(
            "module github.com/acme/app\n\ngo 1.21\n\n"
            "require github.com/zorb/zlib v1.0.0\n")
        return _write_map(
            tmp_path,
            [_node(self._MAIN, path="main.go"),
             _node(self._UTIL, external=True), _node(self._DEP, external=True)],
            [_gin_call(self._MAIN, self._UTIL), _gin_call(self._MAIN, self._DEP)],
        )

    def test_a_module_the_manifest_names_is_first_party_in_both_views(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _isolate(monkeypatch, tmp_path)
        hg = self._map(tmp_path)
        assert cli.cmd_io_boundaries(_io_args(tmp_path, hg)) == 0
        untraced = json.loads(capsys.readouterr().out)["untraced_modules"]
        assert untraced["first_party"] == ["github.com/acme/app/pkg/util"]
        assert "github.com/acme/app/pkg/util" not in untraced["unknown"]
        assert untraced["unknown"] == ["github.com/zorb/zlib"]
        # verify-claims suppresses the same module, and names the other.
        claims = _claims(tmp_path, {"boundary": "fs_write", "must_not_exist": True})
        rc = cli.cmd_verify_claims(_vc_args(tmp_path, hg, claims))
        (verdict,) = _verdicts(capsys, rc)
        assert "(github.com/zorb/zlib)" in verdict["details"]
        assert "acme/app/pkg/util" not in verdict["details"]

    def test_the_text_report_lists_it_apart(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _isolate(monkeypatch, tmp_path)
        hg = self._map(tmp_path)
        args = build_parser().parse_args(
            ["io-boundaries", str(tmp_path), "--input", str(hg)])
        assert cli.cmd_io_boundaries(args) == 0
        out = capsys.readouterr().out
        assert "I/O unknown: 1 call(s) into 1 module(s)" in out
        assert ("the repository's own module, reached by a call the analysis "
                "did not resolve") in out
        assert "github.com/acme/app/pkg/util" in out
        # Control: an untraced dependency call is there to list.
        assert "Pass --show-external-potential to list the call sites" in out

    def test_only_first_party_calls_print_no_unknown_headline(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        _isolate(monkeypatch, tmp_path)
        (tmp_path / "go.mod").write_text("module github.com/acme/app\n")
        hg = _write_map(
            tmp_path,
            [_node(self._MAIN, path="main.go"), _node(self._UTIL, external=True)],
            [_gin_call(self._MAIN, self._UTIL)],
        )
        args = build_parser().parse_args(
            ["io-boundaries", str(tmp_path), "--input", str(hg)])
        assert cli.cmd_io_boundaries(args) == 0
        out = capsys.readouterr().out
        assert "I/O unknown" not in out
        assert "the repository's own module" in out
        # No untraced call to list, so no pointer to the listing (C).
        assert "--show-external-potential" not in out


# ---------------------------------------------------------------------------
# A. the blindness caveat counts the catalogue the run resolved (row 8)
# ---------------------------------------------------------------------------

_KT_A = "kotlin:app/Main.kt:1-3:a:function"
_KT_B = "kotlin:app/Main.kt:5-7:b:function"

_KT_USER_ROW = """\
language: kotlin
retrieved: 2026-10-30
net_send:
  - module: com.example.wire.Pipe
    methods: [push]
    notes: Constructed row (WI-tobit).
"""


class TestTheBlindnessCaveatCountsTheRunsCatalogue:
    @pytest.fixture
    def blind_kotlin(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from hypergumbo_core.analyzer_disclosure import (
            DECLARATIONS,
            MethodCallEdgeDeclaration,
        )

        monkeypatch.setitem(DECLARATIONS, "kotlin", MethodCallEdgeDeclaration(
            "kotlin", False, "2026-08-23", "Re-declared blind for this test."))

    def _scale(self, tmp_path: Path, capsys: pytest.CaptureFixture[str],
               *extra: str) -> tuple[int, int]:
        hg = _write_map(
            tmp_path,
            [_node(_KT_A, path="app/Main.kt"), _node(_KT_B, path="app/Main.kt")],
            [_calls(_KT_A, _KT_B)],
        )
        claims = _claims(tmp_path, {"boundary": "net_send", "must_not_exist": True})
        rc = cli.cmd_verify_claims(_vc_args(tmp_path, hg, claims, *extra))
        (verdict,) = _verdicts(capsys, rc)
        assert verdict["verdict"] == "confirmed_with_caveats", verdict
        (cav,) = [c for c in verdict["caveats"]
                  if c["kind"] == "analyzer_method_call_blind"]
        m = re.search(r"kotlin \((\d+) of (\d+) catalogued", cav["detail"])
        assert m, cav["detail"]
        return int(m.group(1)), int(m.group(2))

    def test_no_default_overlays_drops_the_community_rows_from_the_count(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str], blind_kotlin: None,
    ) -> None:
        from hypergumbo_core.io_boundary import load_catalog
        from hypergumbo_core.verify_claims import method_kind_count

        _isolate(monkeypatch, tmp_path)
        with_rows = self._scale(tmp_path, capsys)
        without = self._scale(tmp_path, capsys, "--no-default-overlays")
        assert with_rows == method_kind_count(load_catalog("kotlin"))
        assert without == method_kind_count(
            load_catalog("kotlin", include_defaults=False))
        community = with_rows[1] - without[1]
        assert community > 0  # reach: kotlin ships community rows
        assert with_rows[0] - without[0] == community  # all method-kind

    def test_a_user_overlay_row_is_counted(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str], blind_kotlin: None,
    ) -> None:
        _isolate(monkeypatch, tmp_path)
        before = self._scale(tmp_path, capsys)
        overlay = tmp_path / "mine.yaml"
        overlay.write_text(_KT_USER_ROW)
        after = self._scale(tmp_path, capsys, "--io-primitives", str(overlay))
        assert after == (before[0] + 1, before[1] + 1)


# ---------------------------------------------------------------------------
# B. the taint walk's I/O primitives are the run's catalogue's (row 7)
# ---------------------------------------------------------------------------

_HANDLE_APP = """\
import os
import subprocess

import zorbfs


def main():
    name = os.environ["TARGET"]
    handle = zorbfs.grab(name)
    subprocess.run(handle)
"""

_GRAB_ROW = """\
language: python
retrieved: 2026-10-30
fs_read:
  - module: zorbfs
    functions: [grab]
    notes: Constructed row (WI-tobit).
"""


class TestTheTaintWalkKnowsTheUsersPrimitives:
    def test_a_user_overlay_primitive_returns_no_inherited_taint(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """INV-fumod: an I/O primitive's return is not a computation on its
        argument. ``zorbfs.grab`` is a primitive only by the user's overlay;
        with it, ``handle`` no longer inherits ``name``'s label, so the
        subprocess flow is reported but not confirmed precise."""
        from hypergumbo_core.cli import run_behavior_map

        _isolate(monkeypatch, tmp_path)
        (tmp_path / "app.py").write_text(_HANDLE_APP)
        hg = tmp_path / "hg.json"
        run_behavior_map(repo_root=tmp_path, out_path=hg,
                         include_sketch_precomputed=False)
        capsys.readouterr()
        claims = tmp_path / "claims.yaml"
        claims.write_text(yaml.dump({"claims": [{
            "id": "T-1", "text": "secrets never reach a subprocess",
            "constraint": {"taint_flow": {
                "source_taint": "host_secret",
                "prohibited_sink_zone": "subprocess"}},
        }]}))
        overlay = tmp_path / "grab.yaml"
        overlay.write_text(_GRAB_ROW)

        def flows(*extra: str) -> list[tuple[str, str]]:
            rc = cli.cmd_verify_claims(_vc_args(tmp_path, hg, claims, *extra))
            (verdict,) = _verdicts(capsys, rc)
            assert verdict["verdict"] == "violated", verdict
            return [(e["sink_primitive"], e["analysis_method"])
                    for e in verdict["evidence"]]

        # Control: no row names grab, so handle is computed from name.
        assert flows() == [("run", "ddg")]
        assert flows("--io-primitives", str(overlay)) == [("run", "ddg_mixed")]
