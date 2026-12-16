# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for ``hypergumbo view`` through ``cli.main``.

Each test drives the command the way a shell does, over a small survey file
written to disk, and checks the exit code and what reaches stdout, stderr or
``--out``. Spec validation, selection and D2 writing have their own tests;
these pin the command's wiring: where a spec comes from, which failures are
exit 2, and that the security view asks the I/O catalogues.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import main
from hypergumbo_core.schema import SCHEMA_VERSION


def _node(name: str, path: str, line: int, kind: str = "function") -> dict[str, Any]:
    return {"id": f"python:{path}:{line}:{name}:{kind}", "name": name, "kind": kind,
            "language": "python", "path": path,
            "span": {"start_line": line, "end_line": line + 2, "start_col": 0,
                     "end_col": 0},
            "supply_chain": {"tier": 1, "tier_name": "first_party"}, "meta": {}}


MAIN = _node("main", "app/cli.py", 1)
LOAD = _node("load_item", "app/store.py", 5)
PARSE = _node("parse", "app/store.py", 20)


@pytest.fixture
def survey(tmp_path: Path) -> Path:
    path = tmp_path / "survey.json"
    path.write_text(json.dumps({
        "schema_version": SCHEMA_VERSION,
        "nodes": [MAIN, LOAD, PARSE],
        "edges": [
            {"src": MAIN["id"], "dst": LOAD["id"], "type": "calls", "line": 2},
            {"src": LOAD["id"], "dst": PARSE["id"], "type": "calls", "line": 6},
        ],
        "entrypoints": [{"kind": "main_function", "symbol_id": MAIN["id"]}],
    }), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def _own_config_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "cfg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    return home


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    rc = main(list(argv))
    out, err = capsys.readouterr()
    return rc, out, err


def test_list_names_the_starter_pack(capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, _ = _run(capsys, "view", "--list")
    assert rc == 0
    for name in ("onboarding", "refactor-impact", "feature-trace", "security-audit"):
        assert name in out
    assert "(needs --entry)" in out
    assert "built-in" in out


def test_list_shows_a_user_view(capsys: pytest.CaptureFixture[str],
                                _own_config_home: Path) -> None:
    d = _own_config_home / "hypergumbo" / "role_views.d"
    d.mkdir(parents=True)
    (d / "x.yaml").write_text("name: mine\ntitle: Mine\nseed: optional\n",
                              encoding="utf-8")
    rc, out, _ = _run(capsys, "view", "--list")
    assert rc == 0
    line = next(l for l in out.splitlines() if l.startswith("mine"))
    assert "yours" in line and "(takes --entry)" in line


def test_onboarding_writes_d2_to_stdout(capsys: pytest.CaptureFixture[str],
                                        tmp_path: Path, survey: Path) -> None:
    rc, out, _ = _run(capsys, "view", "onboarding", str(tmp_path),
                      "--input", str(survey))
    assert rc == 0
    assert out.startswith("# hypergumbo view onboarding (built-in spec)")
    assert "# Render it with: d2 <this file> onboarding.svg" in out
    assert '"main' in out and "->" in out


def test_out_file_and_count_on_stderr(capsys: pytest.CaptureFixture[str],
                                      tmp_path: Path, survey: Path) -> None:
    target = tmp_path / "map.d2"
    rc, out, err = _run(capsys, "view", "onboarding", str(tmp_path),
                        "--input", str(survey), "--out", str(target))
    assert rc == 0 and out == ""
    assert f"Wrote {target} (" in err
    assert target.read_text(encoding="utf-8").startswith("# hypergumbo view")


def test_seeded_view_needs_entry_and_a_match(capsys: pytest.CaptureFixture[str],
                                            tmp_path: Path, survey: Path) -> None:
    rc, _, err = _run(capsys, "view", "refactor-impact", str(tmp_path),
                      "--input", str(survey))
    assert rc == 2 and "needs a starting symbol" in err
    rc, _, err = _run(capsys, "view", "refactor-impact", str(tmp_path),
                      "--input", str(survey), "--entry", "zzz")
    assert rc == 2 and "no symbol matches 'zzz'" in err
    rc, out, _ = _run(capsys, "view", "refactor-impact", str(tmp_path),
                      "--input", str(survey), "--entry", "parse")
    assert rc == 0
    assert "starting from parse" in out
    assert '"load_item' in out


def test_unknown_or_missing_view_name(capsys: pytest.CaptureFixture[str],
                                      tmp_path: Path) -> None:
    rc, _, err = _run(capsys, "view", "nope", str(tmp_path))
    assert rc == 2 and "no view named 'nope'" in err and "onboarding" in err
    rc, _, err = _run(capsys, "view")
    assert rc == 2 and "name a view" in err


def test_spec_file_with_repo_positional(capsys: pytest.CaptureFixture[str],
                                        tmp_path: Path, survey: Path) -> None:
    spec = tmp_path / "only-main.yaml"
    spec.write_text("name: only-main\nlandmarks:\n  entrypoint_roles: [program_start]\n"
                    "select:\n  languages: [python]\n", encoding="utf-8")
    rc, out, _ = _run(capsys, "view", "--spec", str(spec), str(tmp_path),
                      "--input", str(survey))
    assert rc == 0
    assert "(--spec only-main.yaml)" in out
    assert '"main"' in out and '"parse"' not in out


def test_spec_and_name_together_is_refused(capsys: pytest.CaptureFixture[str],
                                           tmp_path: Path) -> None:
    spec = tmp_path / "s.yaml"
    spec.write_text("name: s\n", encoding="utf-8")
    rc, _, err = _run(capsys, "view", "onboarding", str(tmp_path), "--spec", str(spec))
    assert rc == 2 and "not both" in err


def test_bad_spec_is_exit_2_naming_the_file(capsys: pytest.CaptureFixture[str],
                                            tmp_path: Path) -> None:
    spec = tmp_path / "bad.yaml"
    spec.write_text("name: bad\ncolour: red\n", encoding="utf-8")
    rc, _, err = _run(capsys, "view", "--spec", str(spec), str(tmp_path))
    assert rc == 2
    assert "bad.yaml" in err and "unknown key 'colour'" in err


def test_empty_view_warns_and_still_exits_0(capsys: pytest.CaptureFixture[str],
                                            tmp_path: Path, survey: Path) -> None:
    spec = tmp_path / "none.yaml"
    spec.write_text("name: none\nselect:\n  languages: [cobol]\n"
                    "landmarks:\n  top_by_centrality: 5\n", encoding="utf-8")
    rc, out, err = _run(capsys, "view", "--spec", str(spec), str(tmp_path),
                        "--input", str(survey))
    assert rc == 0
    assert "matched nothing" in err
    assert "nothing in this survey matched" in out


def test_security_view_consults_the_io_catalogues(
        capsys: pytest.CaptureFixture[str], tmp_path: Path, survey: Path,
        monkeypatch: pytest.MonkeyPatch) -> None:
    from hypergumbo_core import cli

    seen: dict[str, Any] = {}

    def fake(args: Any, behavior_map: dict[str, Any], repo_root: Path) -> Any:
        seen["called"] = True
        from hypergumbo_core.role_view_select import IoHit
        return ([IoHit(LOAD["id"], PARSE["id"], "fs_read", "open")],
                ["no I/O catalogue for cobol, so I/O in that code is not marked"])

    monkeypatch.setattr(cli, "_view_io_hits", fake)
    rc, out, _ = _run(capsys, "view", "security-audit", str(tmp_path),
                      "--input", str(survey))
    assert rc == 0 and seen
    assert "no I/O catalogue for cobol" in out
    assert "fs_read" in out


def test_io_hits_come_from_the_boundary_map(tmp_path: Path, survey: Path) -> None:
    """The real helper: no I/O in this survey, and python has a catalogue."""
    import argparse

    from hypergumbo_core import cli

    data = json.loads(survey.read_text(encoding="utf-8"))
    args = argparse.Namespace(io_primitives=None, no_default_overlays=False,
                              include_community=False)
    hits, notes = cli._view_io_hits(args, data, tmp_path)
    assert hits == []
    assert notes == []
    data["nodes"].append(dict(MAIN, id="cobol:x", language="cobol"))
    _, notes = cli._view_io_hits(args, data, tmp_path)
    assert any("cobol" in n for n in notes)
