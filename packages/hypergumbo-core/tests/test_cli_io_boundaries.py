# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the hypergumbo io-boundaries command (ADR-0016).

Covers cmd_io_boundaries CLI command: detecting I/O boundary calls from
a behavior map and displaying the boundary map.  Includes tests for
enriched text output (call sites, entry points, high-risk markers,
per-primitive counts), --by-file grouping, and --boundary/--primitive
filtering.
"""
import json
from pathlib import Path

import pytest

from hypergumbo_core.cli import cmd_io_boundaries
from hypergumbo_core.schema import SCHEMA_VERSION


class FakeArgs:
    """Minimal namespace for testing command functions."""

    pass


def _make_behavior_map(nodes, edges, entrypoints=None):
    """Create a minimal behavior map dict."""
    bmap = {
        "schema_version": SCHEMA_VERSION,
        "nodes": nodes,
        "edges": edges,
    }
    if entrypoints is not None:
        bmap["entrypoints"] = entrypoints
    return bmap


def _make_args(tmp_path, bmap, **overrides):
    """Write behavior map to file and return FakeArgs with defaults."""
    input_file = tmp_path / "hg.json"
    input_file.write_text(json.dumps(bmap))
    args = FakeArgs()
    args.path = str(tmp_path)
    args.input = str(input_file)
    args.json_output = False
    args.by_file = False
    args.boundary = None
    args.primitive = None
    args.show_external_potential = False
    for k, v in overrides.items():
        setattr(args, k, v)
    return args


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

_SINGLE_FS_READ = {
    "nodes": [
        {
            "id": "python:src/main.py:1-5:main:function",
            "name": "main",
            "kind": "function",
            "language": "python",
            "path": "src/main.py",
            "span": {"start_line": 1, "end_line": 5},
        },
    ],
    "edges": [
        {
            "src": "python:src/main.py:1-5:main:function",
            "dst": "python:stdlib/os.py:100-102:os.listdir:function",
            "type": "calls",
            "confidence": 0.9,
        },
    ],
}

_MULTI_BOUNDARY = {
    "nodes": [
        {
            "id": "python:src/app.py:1-20:app:function",
            "name": "app",
            "kind": "function",
            "language": "python",
            "path": "src/app.py",
            "span": {"start_line": 1, "end_line": 20},
        },
        {
            "id": "python:src/deploy.py:1-10:deploy:function",
            "name": "deploy",
            "kind": "function",
            "language": "python",
            "path": "src/deploy.py",
            "span": {"start_line": 1, "end_line": 10},
        },
    ],
    "edges": [
        {
            "src": "python:src/app.py:1-20:app:function",
            "dst": "python:stdlib/os.py:1:os.listdir:function",
            "type": "calls",
        },
        {
            "src": "python:src/app.py:5-20:app:function",
            "dst": "python:stdlib/sub.py:1:subprocess.run:function",
            "type": "calls",
        },
        {
            "src": "python:src/deploy.py:1-10:deploy:function",
            "dst": "python:stdlib/sub.py:1:subprocess.Popen:function",
            "type": "calls",
        },
        {
            "src": "python:src/deploy.py:8-10:deploy:function",
            "dst": "python:stdlib/shutil.py:1:shutil.rmtree:function",
            "type": "calls",
        },
        {
            "src": "python:src/app.py:10-20:app:function",
            "dst": "python:stdlib/socket.py:1:socket.socket.send:method",
            "type": "calls",
        },
    ],
}


# The consumer-time io-boundary facade (cmd_io_boundaries / cmd_verify_claims)
# must carry is_resolved + dst_ref from the serialized map so
# compute_boundary_map's ADR-0028 unresolved-receiver gate and the structured
# dst_ref lookup (WI-tihup) fire on the CLI path (WI-kumol). Node/edge
# shapes lifted from a real `hypergumbo run` of a fixture (os.remove +
# obj.read() + bus.write()): os.remove is is_resolved=False but resolves via its
# dst_ref module hint -> fs_write; the two duck-typed method calls are
# is_resolved=False with NO dst_ref -> speculative, must be suppressed.
_UNRESOLVED_RECEIVER = {
    "nodes": [
        {"id": "python:svc.py:5-6:cleanup:function", "name": "cleanup",
         "kind": "function", "language": "python", "path": "svc.py",
         "span": {"start_line": 5, "end_line": 6}},
        {"id": "python:svc.py:9-10:process:function", "name": "process",
         "kind": "function", "language": "python", "path": "svc.py",
         "span": {"start_line": 9, "end_line": 10}},
        {"id": "python:svc.py:13-14:emit:function", "name": "emit",
         "kind": "function", "language": "python", "path": "svc.py",
         "span": {"start_line": 13, "end_line": 14}},
        {"id": "python:os:0-0:remove:unresolved", "name": "remove",
         "kind": "external_symbol", "language": "python", "path": "<external>",
         "span": {"start_line": 0, "end_line": 0},
         "meta": {"external_boundary": True, "ecosystem": "stdlib"},
         "supply_chain": {"tier": 3, "tier_name": "external_dep"}},
        {"id": "python:external:0-0:read:unresolved", "name": "read",
         "kind": "external_symbol", "language": "python", "path": "<external>",
         "span": {"start_line": 0, "end_line": 0},
         "meta": {"external_boundary": True, "ecosystem": "third_party"},
         "supply_chain": {"tier": 3, "tier_name": "external_dep"}},
        {"id": "python:external:0-0:write:unresolved", "name": "write",
         "kind": "external_symbol", "language": "python", "path": "<external>",
         "span": {"start_line": 0, "end_line": 0},
         "meta": {"external_boundary": True, "ecosystem": "third_party"},
         "supply_chain": {"tier": 3, "tier_name": "external_dep"}},
    ],
    "edges": [
        {"src": "python:svc.py:5-6:cleanup:function",
         "dst": "python:os:0-0:remove:unresolved", "type": "calls",
         "is_resolved": False,
         "dst_ref": {"lang": "python", "module_path": "os", "name": "remove"}},
        {"src": "python:svc.py:9-10:process:function",
         "dst": "python:external:0-0:read:unresolved", "type": "calls",
         "is_resolved": False},
        {"src": "python:svc.py:13-14:emit:function",
         "dst": "python:external:0-0:write:unresolved", "type": "calls",
         "is_resolved": False},
    ],
}


def test_cmd_io_boundaries_suppresses_unresolved_receiver_external_potential(
    tmp_path: Path, capsys
) -> None:
    """WI-kumol: the CLI facade honors is_resolved + dst_ref from the map.

    Duck-typed ``obj.read()`` / ``bus.write()`` on an unknown receiver
    (``is_resolved=False``, no ``dst_ref``) must NOT be surfaced as
    external_potential — a facade that dropped ``is_resolved`` would keep the
    ADR-0028 unresolved-receiver gate from firing on the CLI path and let these
    bare-name matches inflate the external_potential bucket. A
    resolved-via-``dst_ref`` stdlib call (``os.remove``) must STILL classify as
    a real ``fs_write`` boundary.
    """
    bmap = _make_behavior_map(**_UNRESOLVED_RECEIVER)
    args = _make_args(tmp_path, bmap, json_output=True)

    rc = cmd_io_boundaries(args)

    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    # os.remove: real fs_write boundary preserved (classified via dst_ref).
    assert out["total_io_edges"] >= 1
    assert "fs_write" in out["boundaries"]
    # duck-typed read()/write(): suppressed, NOT external_potential.
    assert out["external_potential_edges"] == 0
    ext = out["boundaries"].get("external_potential", {})
    assert ext.get("chain_count", 0) == 0


# ---------------------------------------------------------------------------
# Core detection and output-format tests
# ---------------------------------------------------------------------------


def test_cmd_io_boundaries_detects_fs_read(tmp_path: Path, capsys) -> None:
    """Detects fs_read boundary calls in a behavior map."""
    bmap = _make_behavior_map(**_SINGLE_FS_READ)
    args = _make_args(tmp_path, bmap)

    rc = cmd_io_boundaries(args)
    assert rc == 0
    out = capsys.readouterr().out
    assert "fs_read" in out
    assert "os.listdir" in out


def test_cmd_io_boundaries_json_output(tmp_path: Path, capsys) -> None:
    """JSON output mode produces valid JSON with boundary data."""
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/app.py:1-5:app:function",
                "name": "app",
                "kind": "function",
                "language": "python",
                "path": "src/app.py",
                "span": {"start_line": 1, "end_line": 5},
            },
        ],
        edges=[
            {
                "src": "python:src/app.py:1-5:app:function",
                "dst": "python:stdlib/sub.py:1-2:subprocess.run:function",
                "type": "calls",
                "confidence": 0.9,
            },
        ],
    )
    args = _make_args(tmp_path, bmap, json_output=True)

    rc = cmd_io_boundaries(args)
    assert rc == 0
    out = capsys.readouterr().out
    data = json.loads(out)
    assert data["total_io_edges"] == 1
    assert "subprocess" in data["boundaries"]


def test_cmd_io_boundaries_format_json_matches_json_flag(
    tmp_path: Path, capsys,
) -> None:
    """WI-kitud: ``--format json`` (the canonical read-view spelling) emits the
    same JSON envelope as the ``--json`` back-compat alias.

    io-boundaries follows the shared ``--format text|json`` convention so a
    consumer driving multiple read subcommands need learn only one flag
    spelling; ``--json`` stays as an alias.
    """
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/app.py:1-5:app:function",
                "name": "app",
                "kind": "function",
                "language": "python",
                "path": "src/app.py",
                "span": {"start_line": 1, "end_line": 5},
            },
        ],
        edges=[
            {
                "src": "python:src/app.py:1-5:app:function",
                "dst": "python:stdlib/sub.py:1-2:subprocess.run:function",
                "type": "calls",
                "confidence": 0.9,
            },
        ],
    )
    args = _make_args(tmp_path, bmap, format="json")

    rc = cmd_io_boundaries(args)
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["total_io_edges"] == 1
    assert "subprocess" in data["boundaries"]


def test_cmd_io_boundaries_json_alias_overrides_format_text(
    tmp_path: Path, capsys,
) -> None:
    """WI-kitud: the ``--json`` alias forces JSON even when ``--format`` is the
    default ``text`` — ``--json`` has always meant JSON, so it wins."""
    bmap = _make_behavior_map(**_SINGLE_FS_READ)
    args = _make_args(tmp_path, bmap, format="text", json_output=True)

    rc = cmd_io_boundaries(args)
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert "boundaries" in data


def test_cmd_io_boundaries_format_text_emits_text(
    tmp_path: Path, capsys,
) -> None:
    """WI-kitud: ``--format text`` (the default) emits human text, not JSON."""
    bmap = _make_behavior_map(**_SINGLE_FS_READ)
    args = _make_args(tmp_path, bmap, format="text")

    rc = cmd_io_boundaries(args)
    assert rc == 0
    out = capsys.readouterr().out
    assert "fs_read" in out
    with pytest.raises(json.JSONDecodeError):
        json.loads(out)


def test_cmd_io_boundaries_json_envelope_top_level_keys(
    tmp_path: Path, capsys,
) -> None:
    """Property test: the --json envelope's top-level shape is locked.

    The io-boundaries envelope is a wire contract for downstream consumers
    (verify-claims, security audit scripts, RCT variants). Loud-fail on any
    silent change to the top-level keys, value types, or schema_version
    string; a key change must come with an ``IO_BOUNDARIES_SCHEMA_VERSION``
    bump (its definition in io_boundary.py lists the fields added per
    version).
    """
    from hypergumbo_core.io_boundary import IO_BOUNDARIES_SCHEMA_VERSION

    bmap_fixture = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/app.py:1-5:app:function",
                "name": "app", "kind": "function", "language": "python",
                "path": "src/app.py",
                "span": {"start_line": 1, "end_line": 5},
            },
        ],
        edges=[
            {
                "src": "python:src/app.py:1-5:app:function",
                "dst": "python:stdlib/sub.py:1-2:subprocess.run:function",
                "type": "calls", "confidence": 0.9,
            },
        ],
    )

    # Unfiltered path: exclude_tests=False so the default filter does
    # not engage and we exercise the BoundaryMap.to_dict route.
    args = _make_args(
        tmp_path, bmap_fixture, json_output=True, exclude_tests=False,
    )
    rc = cmd_io_boundaries(args)
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    expected_keys = {
        "schema_version",
        "total_io_edges",
        "external_potential_edges",
        "command_launch_edges",
        "net_listen_edges",
        "db_compose_edges",
        "ipc_listen_edges",
        "untraced_modules",
        "boundaries",
        "unsupported_languages",
    }
    assert set(data.keys()) == expected_keys, (
        f"Unfiltered io-boundaries --json envelope drift: "
        f"got {sorted(data.keys())}, expected {sorted(expected_keys)}. "
        f"Bump IO_BOUNDARIES_SCHEMA_VERSION before merging."
    )
    assert data["schema_version"] == IO_BOUNDARIES_SCHEMA_VERSION
    assert isinstance(data["total_io_edges"], int)
    assert isinstance(data["boundaries"], dict)
    assert isinstance(data["unsupported_languages"], list)
    assert data["untraced_modules"] == {
        "third_party": [], "stdlib": [], "unknown": [], "first_party": [],
    }

    # Filtered path: exercises the manually-rebuilt envelope in
    # cmd_io_boundaries (the branch that does not call BoundaryMap.to_dict).
    args = _make_args(
        tmp_path, bmap_fixture, json_output=True, boundary="subprocess",
    )
    rc = cmd_io_boundaries(args)
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data.keys()) == expected_keys, (
        f"Filtered io-boundaries --json envelope drift: "
        f"got {sorted(data.keys())}, expected {sorted(expected_keys)}."
    )
    assert data["schema_version"] == IO_BOUNDARIES_SCHEMA_VERSION


def test_cmd_io_boundaries_chain_shows_dst_tier_for_external_boundary(
    tmp_path: Path, capsys,
) -> None:
    """Each chain's JSON output carries
    dst_tier / dst_tier_name / dst_external_boundary, and the human
    text output annotates external-boundary destinations with
    [tier-N tier_name] so users can see at a glance whether a chain
    reaches into first-party I/O or a third-party wrapper.
    """
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/fetch.py:1-5:fetch:function",
                "name": "fetch", "kind": "function", "language": "python",
                "path": "src/fetch.py",
                "span": {"start_line": 1, "end_line": 5},
                "supply_chain": {"tier": 1, "tier_name": "first_party"},
            },
            # The boundary node as run_behavior_map serializes it.
            {
                "id": "python:urllib.request:0-0:urlopen:unresolved",
                "name": "urlopen", "kind": "external_symbol",
                "language": "python", "path": "<external>",
                "span": {"start_line": 0, "end_line": 0,
                         "start_col": 0, "end_col": 0},
                "meta": {"external_boundary": True},
                "supply_chain": {"tier": 3, "tier_name": "external_dep",
                                 "reason": "unresolved external reference"},
            },
        ],
        edges=[
            {
                "src": "python:src/fetch.py:1-5:fetch:function",
                "dst": "python:urllib.request:0-0:urlopen:unresolved",
                "type": "calls", "confidence": 0.9,
            },
        ],
    )
    # JSON mode: assert structured tier fields.
    args = _make_args(tmp_path, bmap, json_output=True)
    rc = cmd_io_boundaries(args)
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    chains = data["boundaries"]["net_send"]["chains"]
    assert len(chains) == 1
    chain = chains[0]
    assert chain["dst_tier"] == 3
    assert chain["dst_tier_name"] == "external_dep"
    assert chain["dst_external_boundary"] is True

    # Text mode: assert the [tier-3 external_dep] annotation appears.
    args2 = _make_args(tmp_path, bmap)
    rc = cmd_io_boundaries(args2)
    assert rc == 0
    text = capsys.readouterr().out
    assert "[tier-3 external_dep]" in text


@pytest.mark.parametrize("no_default_overlays", [False, True])
def test_a_user_overlay_does_not_mark_unrelated_chains_unreliable(
    tmp_path: Path, capsys, no_default_overlays: bool,
) -> None:
    """WI-donod, through the command: a user overlay describing ONE library
    must not drop python's catalogue to in_progress, so an unrelated
    external_potential chain keeps dst_classification_unreliable=False (no
    ``[unreliable]`` marker). The overlay says nothing about the stdlib."""
    overlay = tmp_path / "my-io.yaml"
    overlay.write_text(
        "language: python\n"
        "net_send:\n  - module: mylib\n    functions: [ship]\n"
    )
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/load.py:1-5:load:function",
                "name": "load", "kind": "function", "language": "python",
                "path": "src/load.py",
                "span": {"start_line": 1, "end_line": 5},
                "supply_chain": {"tier": 1, "tier_name": "first_party"},
            },
            {
                "id": "python:otherlib:0-0:frobnicate:unresolved",
                "name": "frobnicate", "kind": "external_symbol",
                "language": "python", "path": "<external>",
                "span": {"start_line": 0, "end_line": 0,
                         "start_col": 0, "end_col": 0},
                "meta": {"external_boundary": True},
                "supply_chain": {"tier": 3, "tier_name": "external_dep",
                                 "reason": "unresolved external reference"},
            },
        ],
        edges=[
            {
                "src": "python:src/load.py:1-5:load:function",
                "dst": "python:otherlib:0-0:frobnicate:unresolved",
                "type": "calls", "confidence": 0.9,
            },
        ],
    )
    args = _make_args(
        tmp_path, bmap, json_output=True, io_primitives=[str(overlay)],
        no_default_overlays=no_default_overlays,
    )
    assert cmd_io_boundaries(args) == 0
    data = json.loads(capsys.readouterr().out)
    chains = data["boundaries"]["external_potential"]["chains"]
    assert len(chains) == 1 and "frobnicate" in chains[0]["primitive"], (
        "reach: the unrelated chain must be present"
    )
    assert chains[0]["dst_classification_unreliable"] is False


def test_cmd_io_boundaries_renders_external_potential_section(
    tmp_path: Path, capsys,
) -> None:
    """Edges into a tier-3 boundary node not in the catalog
    surface as ``external_potential`` chains, both in JSON output and in
    the text-mode boundary section.  The Python catalog (status=provenance_declared)
    means the annotation is the standard ``[tier-3 external_dep]``;
    chains for in_progress catalogs additionally render the
    ``[unreliable]`` marker so the user sees that absence-of-catalog-hit
    isn't authoritative for that language.
    """
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/load.py:1-5:load:function",
                "name": "load", "kind": "function", "language": "python",
                "path": "src/load.py",
                "span": {"start_line": 1, "end_line": 5},
                "supply_chain": {"tier": 1, "tier_name": "first_party"},
            },
            # Tier-3 boundary node for a wrapper not in the catalog
            # (huggingface_hub.snapshot_download is third-party; the Python
            # catalog is stdlib-scoped; WI-jihuj).
            {
                "id": "python:huggingface_hub:0-0:snapshot_download:unresolved",
                "name": "snapshot_download", "kind": "external_symbol",
                "language": "python", "path": "<external>",
                "span": {"start_line": 0, "end_line": 0,
                         "start_col": 0, "end_col": 0},
                "meta": {"external_boundary": True},
                "supply_chain": {"tier": 3, "tier_name": "external_dep",
                                 "reason": "unresolved external reference"},
            },
        ],
        edges=[
            {
                "src": "python:src/load.py:1-5:load:function",
                "dst": "python:huggingface_hub:0-0:snapshot_download:unresolved",
                "type": "calls", "confidence": 0.9,
            },
        ],
    )
    # JSON mode: external_potential bucket present, chain carries the
    # tier fields and dst_classification_unreliable=False (Python is
    # status=provenance_declared).
    args = _make_args(tmp_path, bmap, json_output=True)
    rc = cmd_io_boundaries(args)
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert "external_potential" in data["boundaries"], (
        "external_potential bucket missing from JSON output"
    )
    chains = data["boundaries"]["external_potential"]["chains"]
    assert len(chains) == 1
    chain = chains[0]
    assert "snapshot_download" in chain["primitive"]
    assert chain["dst_tier"] == 3
    assert chain["dst_external_boundary"] is True
    assert chain["dst_classification_unreliable"] is False

    # Text mode: external_potential boundary type appears in the
    # by-type rendering when `--show-external-potential` is passed,
    # with the standard tier annotation. (WI-mibag: hidden from the
    # default text view to keep the per-primitive signal readable;
    # this test exercises the explicit-opt-in path.)
    args2 = _make_args(tmp_path, bmap, show_external_potential=True)
    rc = cmd_io_boundaries(args2)
    assert rc == 0
    text = capsys.readouterr().out
    assert "external_potential" in text
    assert "[tier-3 external_dep]" in text
    assert "huggingface_hub.snapshot_download" in text


def test_cmd_io_boundaries_external_potential_unreliable_annotation(
    tmp_path: Path, capsys,
) -> None:
    """Chains in external_potential whose source language has
    ``status: in_progress`` carry ``dst_classification_unreliable=True``
    in JSON and an ``[unreliable]`` marker in text output, signaling
    that absence-of-catalog-hit is not authoritative for that language.
    """
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "go:src/main.go:1-5:run:function",
                "name": "run", "kind": "function", "language": "go",
                "path": "src/main.go",
                "span": {"start_line": 1, "end_line": 5},
                "supply_chain": {"tier": 1, "tier_name": "first_party"},
            },
            {
                "id": "go:github.com/some/wrapper:0-0:Fetch:unresolved",
                "name": "Fetch", "kind": "external_symbol",
                "language": "go", "path": "<external>",
                "span": {"start_line": 0, "end_line": 0,
                         "start_col": 0, "end_col": 0},
                "meta": {"external_boundary": True},
                "supply_chain": {"tier": 3, "tier_name": "external_dep"},
            },
        ],
        edges=[
            {
                "src": "go:src/main.go:1-5:run:function",
                "dst": "go:github.com/some/wrapper:0-0:Fetch:unresolved",
                "type": "calls", "confidence": 0.9,
            },
        ],
    )
    # JSON: dst_classification_unreliable=True for in_progress lang.
    args = _make_args(tmp_path, bmap, json_output=True)
    rc = cmd_io_boundaries(args)
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    chain = data["boundaries"]["external_potential"]["chains"][0]
    assert chain["dst_classification_unreliable"] is True

    # Text: the [unreliable] marker is present in the
    # external_potential section when --show-external-potential is
    # passed (WI-mibag: hidden by default).
    args2 = _make_args(tmp_path, bmap, show_external_potential=True)
    rc = cmd_io_boundaries(args2)
    assert rc == 0
    text = capsys.readouterr().out
    assert "[unreliable]" in text


def _make_external_potential_bmap():
    """Behavior map with one external_potential chain (Python).

    Used by the WI-mibag default-hide tests below.
    """
    return _make_behavior_map(
        nodes=[
            {
                "id": "python:src/load.py:1-5:load:function",
                "name": "load", "kind": "function", "language": "python",
                "path": "src/load.py",
                "span": {"start_line": 1, "end_line": 5},
                "supply_chain": {"tier": 1, "tier_name": "first_party"},
            },
            {
                "id": "python:huggingface_hub:0-0:snapshot_download:unresolved",
                "name": "snapshot_download", "kind": "external_symbol",
                "language": "python", "path": "<external>",
                "span": {"start_line": 0, "end_line": 0,
                         "start_col": 0, "end_col": 0},
                "meta": {"external_boundary": True},
                "supply_chain": {"tier": 3, "tier_name": "external_dep"},
            },
        ],
        edges=[
            {
                "src": "python:src/load.py:1-5:load:function",
                "dst": "python:huggingface_hub:0-0:snapshot_download:unresolved",
                "type": "calls", "confidence": 0.9,
            },
        ],
    )


def test_external_potential_hidden_by_default_in_by_type_text_output(
    tmp_path: Path, capsys,
) -> None:
    """WI-mibag: external_potential bucket is hidden from the default
    by-type text output and replaced by a one-line summary.

    On large repos the bucket can account for nearly every chain and
    drown out the rest of the display. It remains useful as a signal — exposed via
    JSON output, the `--show-external-potential` flag, or `--boundary
    external_potential`.
    """
    args = _make_args(tmp_path, _make_external_potential_bmap())
    rc = cmd_io_boundaries(args)
    assert rc == 0
    text = capsys.readouterr().out
    # The bucket header doesn't appear in the default text output.
    # We use a strict check: no "external_potential: N call(s)" header line.
    # (The summary line has different wording so this check is precise.)
    assert "external_potential: 1 call" not in text
    # The summary line IS present, naming the count and the flag.
    assert "external_potential" in text
    assert "--show-external-potential" in text


def test_external_potential_shown_with_explicit_flag(
    tmp_path: Path, capsys,
) -> None:
    """WI-mibag: `--show-external-potential` opts back in."""
    args = _make_args(
        tmp_path, _make_external_potential_bmap(),
        show_external_potential=True,
    )
    rc = cmd_io_boundaries(args)
    assert rc == 0
    text = capsys.readouterr().out
    assert "external_potential: 1 call" in text
    assert "snapshot_download" in text


def test_external_potential_shown_when_boundary_filter_targets_it(
    tmp_path: Path, capsys,
) -> None:
    """WI-mibag: `--boundary external_potential` shows it without the
    explicit `--show-external-potential` flag.

    Targeted filtering is its own opt-in — making users pass two
    flags to inspect this bucket would be a UX papercut.
    """
    args = _make_args(
        tmp_path, _make_external_potential_bmap(),
        boundary="external_potential",
    )
    rc = cmd_io_boundaries(args)
    assert rc == 0
    text = capsys.readouterr().out
    assert "external_potential: 1 call" in text
    assert "snapshot_download" in text


def test_external_potential_always_present_in_json_output(
    tmp_path: Path, capsys,
) -> None:
    """WI-mibag: JSON output continues to include external_potential
    unconditionally so downstream tools and agents can consume it.

    The default-hide is purely a text-output presentation choice.
    """
    args = _make_args(
        tmp_path, _make_external_potential_bmap(),
        json_output=True,
    )
    rc = cmd_io_boundaries(args)
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert "external_potential" in data["boundaries"]
    assert len(data["boundaries"]["external_potential"]["chains"]) == 1


def test_external_potential_hidden_by_default_in_by_file_text_output(
    tmp_path: Path, capsys,
) -> None:
    """WI-mibag: the `--by-file` text view also hides external_potential
    by default. (Otherwise the bucket dominates the per-file rollup the
    same way it dominates the per-bucket view.)
    """
    args = _make_args(
        tmp_path, _make_external_potential_bmap(), by_file=True,
    )
    rc = cmd_io_boundaries(args)
    assert rc == 0
    text = capsys.readouterr().out
    # The per-file printer does not surface chain primitives when the
    # only chain is external_potential and we've suppressed it; the
    # summary still surfaces the count.
    assert "snapshot_download" not in text
    assert "--show-external-potential" in text


def test_cmd_io_boundaries_no_io_calls(tmp_path: Path, capsys) -> None:
    """When no I/O calls found, reports accordingly."""
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/math.py:1-5:calc:function",
                "name": "calc",
                "kind": "function",
                "language": "python",
                "path": "src/math.py",
                "span": {"start_line": 1, "end_line": 5},
            },
        ],
        edges=[
            {
                "src": "python:src/math.py:1-5:calc:function",
                "dst": "python:stdlib/math.py:1-2:math.sqrt:function",
                "type": "calls",
            },
        ],
    )
    args = _make_args(tmp_path, bmap)

    rc = cmd_io_boundaries(args)
    assert rc == 0
    out = capsys.readouterr().out
    assert "No I/O boundary calls detected" in out


def test_cmd_io_boundaries_missing_input(tmp_path: Path) -> None:
    """Returns error when input file doesn't exist."""
    args = FakeArgs()
    args.path = str(tmp_path)
    args.input = str(tmp_path / "nonexistent.json")
    args.json_output = False
    args.by_file = False
    args.boundary = None
    args.primitive = None

    from hypergumbo_core.survey_io import SubstrateError

    # main() maps SubstrateError to exit 2, bad input (WI-nidun).
    with pytest.raises(SubstrateError, match="Input file not found"):
        cmd_io_boundaries(args)


def test_cmd_io_boundaries_multiple_boundaries(tmp_path: Path, capsys) -> None:
    """Detects multiple boundary types in one behavior map."""
    bmap = _make_behavior_map(**_MULTI_BOUNDARY)
    args = _make_args(tmp_path, bmap, json_output=True)

    rc = cmd_io_boundaries(args)
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["total_io_edges"] == 5
    assert "fs_read" in data["boundaries"]
    assert "subprocess" in data["boundaries"]
    assert "net_send" in data["boundaries"]


# ---------------------------------------------------------------------------
# Caller info / call sites
# ---------------------------------------------------------------------------


def test_shows_caller_info(tmp_path: Path, capsys) -> None:
    """Text output includes the caller function name and file path."""
    bmap = _make_behavior_map(**_SINGLE_FS_READ)
    args = _make_args(tmp_path, bmap)

    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    # Should show caller name + location
    assert "main" in out
    assert "<-" in out  # call-site indicator


def test_shows_caller_info_fallback(tmp_path: Path, capsys) -> None:
    """When node not in index, falls back to parsing symbol ID."""
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/mystery.py:1-5:mystery:function",
                "name": "mystery",
                "kind": "function",
                "language": "python",
                "path": "src/mystery.py",
                "span": {"start_line": 1, "end_line": 5},
            },
        ],
        edges=[
            {
                # src does NOT match any node id
                "src": "python:src/unknown.py:10-12:helper:function",
                "dst": "python:stdlib/os.py:100-102:os.listdir:function",
                "type": "calls",
            },
        ],
    )
    args = _make_args(tmp_path, bmap)

    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    assert "helper" in out
    assert "<-" in out


# ---------------------------------------------------------------------------
# Entry points displayed
# ---------------------------------------------------------------------------


def test_shows_entry_points(tmp_path: Path, capsys) -> None:
    """Text output includes entry point info when entrypoints are present."""
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/main.py:1-5:main:function",
                "name": "main",
                "kind": "function",
                "language": "python",
                "path": "src/main.py",
                "span": {"start_line": 1, "end_line": 5},
            },
            {
                "id": "python:src/helper.py:1-5:helper:function",
                "name": "helper",
                "kind": "function",
                "language": "python",
                "path": "src/helper.py",
                "span": {"start_line": 1, "end_line": 5},
            },
        ],
        edges=[
            {
                "src": "python:src/main.py:1-5:main:function",
                "dst": "python:src/helper.py:1-5:helper:function",
                "type": "calls",
            },
            {
                "src": "python:src/helper.py:1-5:helper:function",
                "dst": "python:stdlib/os.py:100-102:os.listdir:function",
                "type": "calls",
            },
        ],
        entrypoints=[
            {"symbol_id": "python:src/main.py:1-5:main:function"},
        ],
    )
    args = _make_args(tmp_path, bmap)

    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    assert "reachable from" in out
    assert "main" in out
    assert "entry point" in out


# ---------------------------------------------------------------------------
# Per-primitive counts
# ---------------------------------------------------------------------------


def test_primitive_counts(tmp_path: Path, capsys) -> None:
    """Text output shows per-primitive call counts."""
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/a.py:1-5:read_dir:function",
                "name": "read_dir",
                "kind": "function",
                "language": "python",
                "path": "src/a.py",
                "span": {"start_line": 1, "end_line": 5},
            },
            {
                "id": "python:src/b.py:1-5:scan:function",
                "name": "scan",
                "kind": "function",
                "language": "python",
                "path": "src/b.py",
                "span": {"start_line": 1, "end_line": 5},
            },
        ],
        edges=[
            {
                "src": "python:src/a.py:1-5:read_dir:function",
                "dst": "python:stdlib/os.py:1:os.listdir:function",
                "type": "calls",
            },
            {
                "src": "python:src/b.py:1-5:scan:function",
                "dst": "python:stdlib/os.py:1:os.listdir:function",
                "type": "calls",
            },
        ],
    )
    args = _make_args(tmp_path, bmap)

    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    assert "os.listdir (2)" in out


# ---------------------------------------------------------------------------
# High-risk highlighting
# ---------------------------------------------------------------------------


def test_high_risk_marker_in_text(tmp_path: Path, capsys) -> None:
    """Subprocess primitives are HIGH RISK-marked; destructive-fs is not.

    high_risk is subprocess-scoped (see io_boundary.HIGH_RISK_PRIMITIVES);
    shutil.rmtree still appears as an fs_write primitive but does not carry
    the marker.
    """
    bmap = _make_behavior_map(**_MULTI_BOUNDARY)
    args = _make_args(tmp_path, bmap)

    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    assert "HIGH RISK" in out
    assert "subprocess.Popen" in out
    assert "shutil.rmtree" in out
    # rmtree is listed but not on a HIGH RISK line.
    rmtree_lines = [ln for ln in out.splitlines() if "shutil.rmtree" in ln]
    assert rmtree_lines
    assert all("HIGH RISK" not in ln for ln in rmtree_lines)


def test_no_high_risk_marker_for_safe_primitives(tmp_path: Path, capsys) -> None:
    """Safe primitives do not get HIGH RISK markers."""
    bmap = _make_behavior_map(**_SINGLE_FS_READ)
    args = _make_args(tmp_path, bmap)

    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    assert "HIGH RISK" not in out


# ---------------------------------------------------------------------------
# --boundary filter
# ---------------------------------------------------------------------------


def test_filter_boundary(tmp_path: Path, capsys) -> None:
    """--boundary filters to a specific boundary type."""
    bmap = _make_behavior_map(**_MULTI_BOUNDARY)
    args = _make_args(tmp_path, bmap, boundary="fs_read")

    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    assert "fs_read" in out
    assert "subprocess" not in out
    assert "net_send" not in out


def test_filter_boundary_no_match(tmp_path: Path, capsys) -> None:
    """--boundary with non-matching type shows no results."""
    bmap = _make_behavior_map(**_SINGLE_FS_READ)
    args = _make_args(tmp_path, bmap, boundary="net_recv")

    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    assert "No I/O boundary calls detected" in out


def test_filter_boundary_json(tmp_path: Path, capsys) -> None:
    """--boundary filter works with --json output."""
    bmap = _make_behavior_map(**_MULTI_BOUNDARY)
    args = _make_args(tmp_path, bmap, json_output=True, boundary="subprocess")

    cmd_io_boundaries(args)
    data = json.loads(capsys.readouterr().out)
    assert set(data["boundaries"].keys()) == {"subprocess"}
    # Filtered total reflects only subprocess chains
    assert data["total_io_edges"] == 2


# ---------------------------------------------------------------------------
# --primitive filter
# ---------------------------------------------------------------------------


def test_filter_primitive(tmp_path: Path, capsys) -> None:
    """--primitive filters to a specific primitive."""
    bmap = _make_behavior_map(**_MULTI_BOUNDARY)
    args = _make_args(tmp_path, bmap, primitive="subprocess.run")

    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    assert "subprocess.run" in out
    assert "subprocess.Popen" not in out
    assert "os.listdir" not in out


def test_filter_primitive_no_match(tmp_path: Path, capsys) -> None:
    """--primitive naming a catalogued primitive the repo never calls shows no results."""
    bmap = _make_behavior_map(**_SINGLE_FS_READ)
    args = _make_args(tmp_path, bmap, primitive="subprocess.run")

    assert cmd_io_boundaries(args) == 0
    out = capsys.readouterr().out
    assert "No I/O boundary calls detected" in out


def test_misspelled_boundary_is_refused_with_the_valid_values(
    tmp_path: Path, capsys,
) -> None:
    """A --boundary value that names no boundary type exits 2 and lists them.

    An empty map with exit 0 would read as "this repository does no such
    I/O", which a typo cannot establish.
    """
    bmap = _make_behavior_map(**_MULTI_BOUNDARY)
    args = _make_args(tmp_path, bmap, boundary="subproces")

    assert cmd_io_boundaries(args) == 2
    captured = capsys.readouterr()
    assert "No I/O boundary calls detected" not in captured.out
    assert "'subproces' is not a known" in captured.err
    assert "Did you mean: subprocess" in captured.err
    assert "fs_write" in captured.err and "net_recv" in captured.err


def test_misspelled_primitive_is_refused(tmp_path: Path, capsys) -> None:
    """A --primitive no loaded catalogue row and no call in the map names exits 2."""
    bmap = _make_behavior_map(**_MULTI_BOUNDARY)
    args = _make_args(tmp_path, bmap, primitive="subprocess.rum")

    assert cmd_io_boundaries(args) == 2
    captured = capsys.readouterr()
    assert "No I/O boundary calls detected" not in captured.out
    assert "'subprocess.rum' is not a known" in captured.err
    assert "subprocess.run" in captured.err


def test_filter_primitive_json(tmp_path: Path, capsys) -> None:
    """--primitive filter works with --json output."""
    bmap = _make_behavior_map(**_MULTI_BOUNDARY)
    args = _make_args(tmp_path, bmap, json_output=True, primitive="shutil.rmtree")

    cmd_io_boundaries(args)
    data = json.loads(capsys.readouterr().out)
    assert data["total_io_edges"] == 1
    # shutil.rmtree is fs_write
    assert "fs_write" in data["boundaries"]
    assert data["boundaries"]["fs_write"]["primitive_counts"] == {"shutil.rmtree": 1}


# ---------------------------------------------------------------------------
# --by-file view
# ---------------------------------------------------------------------------


def test_by_file_view(tmp_path: Path, capsys) -> None:
    """--by-file groups output by source file."""
    bmap = _make_behavior_map(**_MULTI_BOUNDARY)
    args = _make_args(tmp_path, bmap, by_file=True)

    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    assert "by File" in out
    assert "src/app.py" in out
    assert "src/deploy.py" in out
    # Should show boundary type labels in brackets
    assert "[fs_read]" in out or "[subprocess]" in out


def test_by_file_with_filter(tmp_path: Path, capsys) -> None:
    """--by-file and --boundary work together."""
    bmap = _make_behavior_map(**_MULTI_BOUNDARY)
    args = _make_args(tmp_path, bmap, by_file=True, boundary="subprocess")

    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    assert "by File" in out
    assert "[subprocess]" in out
    assert "[fs_read]" not in out


def test_by_file_no_results(tmp_path: Path, capsys) -> None:
    """--by-file with filter yielding no results shows empty message."""
    bmap = _make_behavior_map(**_SINGLE_FS_READ)
    args = _make_args(tmp_path, bmap, by_file=True, boundary="net_recv")

    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    assert "No I/O boundary calls detected" in out


def test_by_file_high_risk(tmp_path: Path, capsys) -> None:
    """--by-file view shows HIGH RISK markers per file."""
    bmap = _make_behavior_map(**_MULTI_BOUNDARY)
    args = _make_args(tmp_path, bmap, by_file=True)

    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    assert "HIGH RISK" in out


# ---------------------------------------------------------------------------
# Enriched JSON output
# ---------------------------------------------------------------------------


def test_json_output_enriched(tmp_path: Path, capsys) -> None:
    """JSON output includes chains, primitive_counts, and has_high_risk."""
    bmap = _make_behavior_map(**_MULTI_BOUNDARY)
    args = _make_args(tmp_path, bmap, json_output=True)

    cmd_io_boundaries(args)
    data = json.loads(capsys.readouterr().out)

    sub_boundary = data["boundaries"]["subprocess"]
    assert "primitive_counts" in sub_boundary
    assert "chains" in sub_boundary
    assert "has_high_risk" in sub_boundary
    assert sub_boundary["has_high_risk"] is True
    assert sub_boundary["primitive_counts"]["subprocess.run"] == 1
    assert sub_boundary["primitive_counts"]["subprocess.Popen"] == 1

    fs_boundary = data["boundaries"]["fs_read"]
    assert fs_boundary["has_high_risk"] is False


def test_caller_format_node_no_line(tmp_path: Path, capsys) -> None:
    """Caller display works when node span has no start_line."""
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/mod.py:1-5:mod:module",
                "name": "mod",
                "kind": "module",
                "language": "python",
                "path": "src/mod.py",
                "span": {},  # no start_line
            },
        ],
        edges=[
            {
                "src": "python:src/mod.py:1-5:mod:module",
                "dst": "python:stdlib/os.py:1-2:os.listdir:function",
                "type": "calls",
            },
        ],
    )
    args = _make_args(tmp_path, bmap)
    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    assert "mod" in out
    assert "src/mod.py" in out


def test_caller_format_node_no_path(tmp_path: Path, capsys) -> None:
    """Caller display works when node has no path."""
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:virtual:1-5:ghost:function",
                "name": "ghost",
                "kind": "function",
                "language": "python",
                "path": "",
                "span": {"start_line": 1},
            },
        ],
        edges=[
            {
                "src": "python:virtual:1-5:ghost:function",
                "dst": "python:stdlib/os.py:1-2:os.listdir:function",
                "type": "calls",
            },
        ],
    )
    args = _make_args(tmp_path, bmap)
    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    assert "ghost" in out


def test_caller_fallback_no_path(tmp_path: Path, capsys) -> None:
    """Fallback caller format works when symbol ID has no file path."""
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/x.py:1-5:x:function",
                "name": "x",
                "kind": "function",
                "language": "python",
                "path": "src/x.py",
                "span": {"start_line": 1, "end_line": 5},
            },
        ],
        edges=[
            {
                # src is a short symbol ID (no file path) not matching any node
                "src": "py:short",
                "dst": "python:stdlib/os.py:1-2:os.listdir:function",
                "type": "calls",
            },
        ],
    )
    args = _make_args(tmp_path, bmap)
    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    # Should fall through to returning the raw symbol_id
    assert "py:short" in out


def test_caller_fallback_no_file_path(tmp_path: Path, capsys) -> None:
    """Fallback: 5-part symbol ID where path extraction returns empty."""
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/x.py:1-5:x:function",
                "name": "x",
                "kind": "function",
                "language": "python",
                "path": "src/x.py",
                "span": {"start_line": 1, "end_line": 5},
            },
        ],
        edges=[
            {
                # 5 colon-separated parts, but no :\d+-\d+: pattern so path
                # extraction returns "" — exercises the `return name` fallback
                "src": "python:modname:nospan:helper:function",
                "dst": "python:stdlib/os.py:1-2:os.listdir:function",
                "type": "calls",
            },
        ],
    )
    args = _make_args(tmp_path, bmap)
    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    assert "helper" in out


def test_relativize_no_repo_root(tmp_path: Path, capsys) -> None:
    """_relativize returns path unchanged when repo_root is None."""
    from hypergumbo_core.cli import _relativize
    assert _relativize("/some/path", None) == "/some/path"
    assert _relativize("", None) == ""


def test_by_file_entry_points(tmp_path: Path, capsys) -> None:
    """--by-file view shows entry point traces."""
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/main.py:1-5:main:function",
                "name": "main",
                "kind": "function",
                "language": "python",
                "path": "src/main.py",
                "span": {"start_line": 1, "end_line": 5},
            },
            {
                "id": "python:src/helper.py:1-5:helper:function",
                "name": "helper",
                "kind": "function",
                "language": "python",
                "path": "src/helper.py",
                "span": {"start_line": 1, "end_line": 5},
            },
        ],
        edges=[
            {
                "src": "python:src/main.py:1-5:main:function",
                "dst": "python:src/helper.py:1-5:helper:function",
                "type": "calls",
            },
            {
                "src": "python:src/helper.py:1-5:helper:function",
                "dst": "python:stdlib/os.py:100-102:os.listdir:function",
                "type": "calls",
            },
        ],
        entrypoints=[
            {"symbol_id": "python:src/main.py:1-5:main:function"},
        ],
    )
    args = _make_args(tmp_path, bmap, by_file=True)

    cmd_io_boundaries(args)
    out = capsys.readouterr().out
    assert "reachable from" in out
    assert "main" in out


def test_typescript_alias_io_boundaries_detected(tmp_path: Path, capsys) -> None:
    """TypeScript I/O boundaries detected via 'typescript'→'javascript' catalog alias.

    Exercises the secondary keying branch in cli.py's io-boundaries setup:
    when a Symbol has language='typescript' but the IO-primitive catalog is
    the shared JavaScript one (catalog.language='javascript' ≠ lang),
    catalogs[catalog.language] must also be keyed so edge-prefix lookups
    find the catalog. typescript→javascript is the alias in
    io_boundary._CATALOG_ALIASES that exercises this branch.
    """
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "typescript:src/io.ts:1-5:writeFile:function",
                "name": "writeFile",
                "kind": "function",
                "language": "typescript",
                "path": "src/io.ts",
                "span": {"start_line": 1, "end_line": 5},
            },
        ],
        edges=[
            {
                "src": "typescript:src/io.ts:1-5:writeFile:function",
                "dst": "javascript:external:0-0:fs.writeFileSync:unresolved", "is_resolved": False,
                "type": "calls",
                "confidence": 0.5,
            },
        ],
    )
    args = _make_args(tmp_path, bmap, json_output=True)

    rc = cmd_io_boundaries(args)
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert data["total_io_edges"] >= 1, (
        f"Expected >=1 TS IO edges, got {data['total_io_edges']}. "
        f"Boundaries: {list(data.get('boundaries', {}).keys())}"
    )
    assert "fs_write" in data["boundaries"]


class TestIoBoundariesExcludeTests:
    """Tests for --exclude-tests flag on io-boundaries command."""

    def test_exclude_tests_filters_test_chains(self, tmp_path, capsys):
        """Chains from test files are excluded when --exclude-tests is set."""
        bmap = _make_behavior_map(
            nodes=[
                {
                    "id": "python:src/main.py:1-5:main:function",
                    "name": "main",
                    "kind": "function",
                    "language": "python",
                    "path": "src/main.py",
                    "span": {"start_line": 1, "end_line": 5},
                },
                {
                    "id": "python:tests/test_main.py:1-5:test_func:function",
                    "name": "test_func",
                    "kind": "function",
                    "language": "python",
                    "path": "tests/test_main.py",
                    "span": {"start_line": 1, "end_line": 5},
                },
                {
                    "id": "python:os:0-0:remove:unresolved",
                    "name": "remove",
                    "kind": "unresolved",
                    "language": "python",
                    "path": "",
                    "span": {"start_line": 0, "end_line": 0},
                },
            ],
            edges=[
                {
                    "src": "python:src/main.py:1-5:main:function",
                    "dst": "python:os:0-0:remove:unresolved",
                    "type": "calls",
                    "meta": {"callee": "os.remove"},
                },
                {
                    "src": "python:tests/test_main.py:1-5:test_func:function",
                    "dst": "python:os:0-0:remove:unresolved",
                    "type": "calls",
                    "meta": {"callee": "os.remove"},
                },
            ],
        )

        # Without --exclude-tests: both chains present
        args = _make_args(tmp_path, bmap, json_output=True, exclude_tests=False)
        rc = cmd_io_boundaries(args)
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert data["total_io_edges"] == 2

        # With --exclude-tests: only prod chain
        args = _make_args(tmp_path, bmap, json_output=True, exclude_tests=True)
        rc = cmd_io_boundaries(args)
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert data["total_io_edges"] == 1
        chains = data["boundaries"]["fs_write"]["chains"]
        assert len(chains) == 1
        assert "test" not in chains[0]["io_edge_src"]

    def test_exclude_tests_removes_empty_boundary_types(self, tmp_path, capsys):
        """Boundary types with only test chains are removed entirely."""
        bmap = _make_behavior_map(
            nodes=[
                {
                    "id": "python:tests/test_io.py:1-5:test_write:function",
                    "name": "test_write",
                    "kind": "function",
                    "language": "python",
                    "path": "tests/test_io.py",
                    "span": {"start_line": 1, "end_line": 5},
                },
                {
                    "id": "python:os:0-0:remove:unresolved",
                    "name": "remove",
                    "kind": "unresolved",
                    "language": "python",
                    "path": "",
                    "span": {"start_line": 0, "end_line": 0},
                },
            ],
            edges=[
                {
                    "src": "python:tests/test_io.py:1-5:test_write:function",
                    "dst": "python:os:0-0:remove:unresolved",
                    "type": "calls",
                    "meta": {"callee": "os.remove"},
                },
            ],
        )

        args = _make_args(tmp_path, bmap, json_output=True, exclude_tests=True)
        rc = cmd_io_boundaries(args)
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert data["total_io_edges"] == 0
        assert len(data["boundaries"]) == 0

    def test_exclude_tests_keeps_unknown_source_chains(self, tmp_path, capsys):
        """Chains with source nodes not in the behavior map are kept (not test)."""
        bmap = _make_behavior_map(
            nodes=[
                {
                    "id": "python:os:0-0:remove:unresolved",
                    "name": "remove",
                    "kind": "unresolved",
                    "language": "python",
                    "path": "",
                    "span": {"start_line": 0, "end_line": 0},
                },
            ],
            edges=[
                {
                    "src": "python:unknown/caller.py:1-5:mystery:function",
                    "dst": "python:os:0-0:remove:unresolved",
                    "type": "calls",
                    "meta": {"callee": "os.remove"},
                },
            ],
        )

        args = _make_args(tmp_path, bmap, json_output=True, exclude_tests=True)
        rc = cmd_io_boundaries(args)
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        # Chain kept because source node unknown (can't determine if test)
        assert data["total_io_edges"] == 1

    def test_test_chains_excluded_by_default(self, tmp_path, capsys):
        """WI-sifif: production-only is the default for io-boundaries.

        When ``args.exclude_tests`` is not set at all (i.e., the user did
        not pass ``--exclude-tests`` or ``--include-tests``), the command
        must default to excluding test-file chains; test-file chains would
        otherwise dominate the output on repos with large test suites.
        """
        bmap = _make_behavior_map(
            nodes=[
                {
                    "id": "python:src/main.py:1-5:main:function",
                    "name": "main",
                    "kind": "function",
                    "language": "python",
                    "path": "src/main.py",
                    "span": {"start_line": 1, "end_line": 5},
                },
                {
                    "id": "python:tests/test_main.py:1-5:test_func:function",
                    "name": "test_func",
                    "kind": "function",
                    "language": "python",
                    "path": "tests/test_main.py",
                    "span": {"start_line": 1, "end_line": 5},
                },
                {
                    "id": "python:os:0-0:remove:unresolved",
                    "name": "remove",
                    "kind": "unresolved",
                    "language": "python",
                    "path": "",
                    "span": {"start_line": 0, "end_line": 0},
                },
            ],
            edges=[
                {
                    "src": "python:src/main.py:1-5:main:function",
                    "dst": "python:os:0-0:remove:unresolved",
                    "type": "calls",
                    "meta": {"callee": "os.remove"},
                },
                {
                    "src": "python:tests/test_main.py:1-5:test_func:function",
                    "dst": "python:os:0-0:remove:unresolved",
                    "type": "calls",
                    "meta": {"callee": "os.remove"},
                },
            ],
        )

        # No exclude_tests override at all — the command must default to
        # production-only. Note _make_args does not set this attribute, so
        # cmd_io_boundaries must use a True fallback.
        args = _make_args(tmp_path, bmap, json_output=True)
        assert not hasattr(args, "exclude_tests"), (
            "Test fixture invariant: exclude_tests must be unset so the "
            "default fallback in cmd_io_boundaries is exercised."
        )
        rc = cmd_io_boundaries(args)
        assert rc == 0
        data = json.loads(capsys.readouterr().out)
        assert data["total_io_edges"] == 1, (
            f"Default behavior must be production-only — got "
            f"{data['total_io_edges']} chains, expected 1 (the test_func "
            f"chain should be filtered out)."
        )
        chains = data["boundaries"]["fs_write"]["chains"]
        assert "test" not in chains[0]["io_edge_src"]


# ============================================================================
# INV-javam: distinguish "no I/O detected" from "language unsupported"
# ============================================================================


def test_cmd_io_boundaries_emits_notice_for_unsupported_language(
    tmp_path: Path, capsys,
) -> None:
    """INV-javam: when the behavior map contains nodes in a language with
    no IO primitive catalog, io-boundaries prints an explicit unsupported-
    language notice to stderr. Without this, zero boundaries is
    indistinguishable from a truly I/O-free codebase.
    """
    # A node in a language ("brainfuck") hypergumbo has no catalog for.
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "brainfuck:main.bf:1-3:main:function",
                "name": "main",
                "kind": "function",
                "language": "brainfuck",
                "path": "main.bf",
                "span": {"start_line": 1, "end_line": 3},
            },
        ],
        edges=[],
    )
    args = _make_args(tmp_path, bmap)
    rc = cmd_io_boundaries(args)
    assert rc == 0

    _, err = capsys.readouterr()
    assert "brainfuck" in err
    assert "no I/O primitive catalog" in err
    assert "does NOT mean" in err  # the key "don't misread zero" framing
    # A warning a user reads cites no tracker item (WI-surur).
    assert "INV-" not in err


def test_cmd_io_boundaries_json_output_exposes_unsupported_languages(
    tmp_path: Path, capsys,
) -> None:
    """INV-javam: JSON consumers get an `unsupported_languages` field so
    programmatic pipelines (e.g., taint-flow) can refuse to assert
    success when the language isn't actually supported.
    """
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "brainfuck:main.bf:1-3:main:function",
                "name": "main",
                "kind": "function",
                "language": "brainfuck",
                "path": "main.bf",
                "span": {"start_line": 1, "end_line": 3},
            },
            {
                "id": "nim:src/thing.nim:1-5:main:function",
                "name": "main",
                "kind": "function",
                "language": "nim",
                "path": "src/thing.nim",
                "span": {"start_line": 1, "end_line": 5},
            },
        ],
        edges=[],
    )
    args = _make_args(tmp_path, bmap, json_output=True)
    rc = cmd_io_boundaries(args)
    assert rc == 0

    data = json.loads(capsys.readouterr().out)
    assert "unsupported_languages" in data
    # Both languages have no catalog; list is sorted alphabetically
    assert data["unsupported_languages"] == ["brainfuck", "nim"]


def test_cmd_io_boundaries_no_notice_when_all_languages_supported(
    tmp_path: Path, capsys,
) -> None:
    """INV-javam: the notice must NOT fire when every detected language
    has a catalog. Anti-regression — we don't want to spam users on
    fully-supported codebases.
    """
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/api.py:1-5:main:function",
                "name": "main",
                "kind": "function",
                "language": "python",
                "path": "src/api.py",
                "span": {"start_line": 1, "end_line": 5},
            },
        ],
        edges=[],
    )
    args = _make_args(tmp_path, bmap)
    rc = cmd_io_boundaries(args)
    assert rc == 0

    _, err = capsys.readouterr()
    assert "no I/O primitive catalog" not in err
    assert "INV-javam" not in err


def test_cmd_io_boundaries_json_output_empty_unsupported_when_all_supported(
    tmp_path: Path, capsys,
) -> None:
    """INV-javam: programmatic consumers always get the field, even when
    empty — keeps the JSON schema stable."""
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/api.py:1-5:main:function",
                "name": "main",
                "kind": "function",
                "language": "python",
                "path": "src/api.py",
                "span": {"start_line": 1, "end_line": 5},
            },
        ],
        edges=[],
    )
    args = _make_args(tmp_path, bmap, json_output=True)
    rc = cmd_io_boundaries(args)
    assert rc == 0

    data = json.loads(capsys.readouterr().out)
    assert data["unsupported_languages"] == []


# ---------------------------------------------------------------------------
# WI-rubir: leaf-caller rollups must survive the CLI filter pass
# ---------------------------------------------------------------------------


class TestLeafCallersSurviveFilterPass:
    """The WI-darad rollups (leaf_callers, entry_points_per_leaf) are
    computed inside compute_boundary_map, and cmd_io_boundaries runs a
    filter pass (default exclude_tests=True) that reconstructs
    BoundaryMapEntry; the reconstruction must carry those fields over, or
    every boundary reports chain_count>0 with leaf_callers=[].
    """

    def test_leaf_callers_present_with_default_exclude_tests(
        self, tmp_path: Path, capsys,
    ) -> None:
        """Default args (exclude_tests=True) must preserve leaf_callers."""
        bmap = _make_behavior_map(
            nodes=[
                {
                    "id": "python:src/app.py:1-5:app:function",
                    "name": "app",
                    "kind": "function",
                    "language": "python",
                    "path": "src/app.py",
                    "span": {"start_line": 1, "end_line": 5},
                },
            ],
            edges=[
                {
                    "src": "python:src/app.py:1-5:app:function",
                    "dst": "python:stdlib/os.py:1:os.listdir:function",
                    "type": "calls",
                },
            ],
        )
        args = _make_args(tmp_path, bmap, json_output=True)
        rc = cmd_io_boundaries(args)
        assert rc == 0

        data = json.loads(capsys.readouterr().out)
        fs_read = data["boundaries"]["fs_read"]
        assert fs_read["chain_count"] == 1
        assert fs_read["leaf_callers"] == [
            "python:src/app.py:1-5:app:function"
        ], (
            "leaf_callers must include the io_edge_src when the src has no "
            "callers (leaf is the src itself per WI-darad)"
        )

    def test_entry_points_per_leaf_present_with_default_exclude_tests(
        self, tmp_path: Path, capsys,
    ) -> None:
        """Default args must also preserve entry_points_per_leaf."""
        bmap = _make_behavior_map(
            nodes=[
                {
                    "id": "python:src/app.py:1-5:main:function",
                    "name": "main",
                    "kind": "function",
                    "language": "python",
                    "path": "src/app.py",
                    "span": {"start_line": 1, "end_line": 5},
                },
            ],
            edges=[
                {
                    "src": "python:src/app.py:1-5:main:function",
                    "dst": "python:stdlib/os.py:1:os.listdir:function",
                    "type": "calls",
                },
            ],
            entrypoints=[
                {"symbol_id": "python:src/app.py:1-5:main:function"},
            ],
        )
        args = _make_args(tmp_path, bmap, json_output=True)
        rc = cmd_io_boundaries(args)
        assert rc == 0

        data = json.loads(capsys.readouterr().out)
        fs_read = data["boundaries"]["fs_read"]
        leaf = "python:src/app.py:1-5:main:function"
        assert fs_read["entry_points_per_leaf"] == {leaf: [leaf]}

    def test_leaf_callers_present_with_primitive_filter(
        self, tmp_path: Path, capsys,
    ) -> None:
        """The other filter trigger (primitive_filter) must also keep
        leaf_callers."""
        bmap = _make_behavior_map(
            nodes=[
                {
                    "id": "python:src/app.py:1-5:app:function",
                    "name": "app",
                    "kind": "function",
                    "language": "python",
                    "path": "src/app.py",
                    "span": {"start_line": 1, "end_line": 5},
                },
            ],
            edges=[
                {
                    "src": "python:src/app.py:1-5:app:function",
                    "dst": "python:stdlib/os.py:1:os.listdir:function",
                    "type": "calls",
                },
            ],
        )
        args = _make_args(
            tmp_path, bmap, json_output=True, primitive="os.listdir",
        )
        rc = cmd_io_boundaries(args)
        assert rc == 0

        data = json.loads(capsys.readouterr().out)
        fs_read = data["boundaries"]["fs_read"]
        assert fs_read["leaf_callers"] == [
            "python:src/app.py:1-5:app:function"
        ]


def test_io_boundaries_tier_tag_attaches_to_primitive_not_caller(
    tmp_path: Path, capsys,
) -> None:
    """WI-vumos: the [tier-N tier_name] annotation describes the boundary
    destination, not the caller — so it must render on the primitive line,
    not on each caller line.

    At the end of a `<- caller (path:line)` line the tag would visually
    attach to the caller's identifier and read as the caller's tier.
    """
    bmap = _make_behavior_map(
        nodes=[
            {
                "id": "python:src/a.py:1-5:read_env_a:function",
                "name": "read_env_a", "kind": "function", "language": "python",
                "path": "src/a.py", "span": {"start_line": 1, "end_line": 5},
                "supply_chain": {"tier": 1, "tier_name": "first_party"},
            },
            {
                "id": "python:src/b.py:1-5:read_env_b:function",
                "name": "read_env_b", "kind": "function", "language": "python",
                "path": "src/b.py", "span": {"start_line": 1, "end_line": 5},
                "supply_chain": {"tier": 1, "tier_name": "first_party"},
            },
            {
                "id": "python:os:0-0:environ:unresolved",
                "name": "os.environ", "kind": "external_symbol",
                "language": "python", "path": "<external>",
                "span": {"start_line": 0, "end_line": 0,
                         "start_col": 0, "end_col": 0},
                "meta": {"external_boundary": True},
                "supply_chain": {"tier": 3, "tier_name": "external_dep"},
            },
        ],
        edges=[
            {
                "src": "python:src/a.py:1-5:read_env_a:function",
                "dst": "python:os:0-0:environ:unresolved",
                "type": "calls", "confidence": 0.9,
            },
            {
                "src": "python:src/b.py:1-5:read_env_b:function",
                "dst": "python:os:0-0:environ:unresolved",
                "type": "calls", "confidence": 0.9,
            },
        ],
    )
    args = _make_args(tmp_path, bmap)
    rc = cmd_io_boundaries(args)
    assert rc == 0
    text = capsys.readouterr().out

    # No caller line carries the tier tag.
    for line in text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("<- "):
            assert "[tier-" not in line, (
                f"caller line still carries tier tag — WI-vumos regression:\n  {line!r}"
            )

    # The tier tag is present on the primitive/destination line.
    assert "[tier-3 external_dep]" in text, (
        "tier tag should be present somewhere — moved, not removed"
    )
    # Specifically: the line containing the primitive's tag has the tier
    # tag attached to it. The primitive name "os.environ" rendered with
    # count and tier on the same line.
    prim_lines = [
        line for line in text.splitlines()
        if "os.environ" in line and "[tier-3" in line
    ]
    assert prim_lines, (
        "primitive line should carry the tier tag in the new layout"
    )


# ---------------------------------------------------------------------------
# WI-najil: in_progress-catalog disclosure warning
# ---------------------------------------------------------------------------


class TestInProgressCatalogWarning:
    """The catalog consumers (io-boundaries / verify-claims / slice
    --io-boundary) must warn when a query targets a language whose
    io_primitives catalog is ``status: in_progress`` — otherwise a
    zero-match result is indistinguishable from 'no I/O in this code'.
    """

    def test_warn_helper_prints_and_returns_in_progress(self, capsys) -> None:
        from hypergumbo_core.cli import _warn_in_progress_catalogs
        warned = _warn_in_progress_catalogs(["python", "go"])
        assert warned == ["go"]
        err = capsys.readouterr().err
        assert "go" in err
        assert "in_progress" in err

    def test_warn_helper_silent_for_complete_only(self, capsys) -> None:
        from hypergumbo_core.cli import _warn_in_progress_catalogs
        warned = _warn_in_progress_catalogs(["python", "rust"])
        assert warned == []
        assert capsys.readouterr().err == ""

    def test_io_boundaries_warns_on_in_progress_language(
        self, tmp_path, capsys,
    ) -> None:
        bmap = _make_behavior_map(
            nodes=[{
                "id": "go:main.go:1-5:main:function",
                "name": "main", "kind": "function", "language": "go",
                "path": "main.go", "span": {"start_line": 1, "end_line": 5},
            }],
            edges=[],
        )
        cmd_io_boundaries(_make_args(tmp_path, bmap))
        err = capsys.readouterr().err
        assert "go" in err and "in_progress" in err

    def test_io_boundaries_no_warning_for_complete_language(
        self, tmp_path, capsys,
    ) -> None:
        bmap = _make_behavior_map(
            nodes=[{
                "id": "python:main.py:1-5:main:function",
                "name": "main", "kind": "function", "language": "python",
                "path": "main.py", "span": {"start_line": 1, "end_line": 5},
            }],
            edges=[],
        )
        cmd_io_boundaries(_make_args(tmp_path, bmap))
        assert "in_progress" not in capsys.readouterr().err
