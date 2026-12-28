# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a new user reads about the security commands is enough to act on.

Read from a fresh install, ``hypergumbo --help --all`` explained exit 3 kind
by kind but said of exit 4 only "the claim was not checked", while the first
repository most users try calls a library no catalogue row covers and gets
exit 4 on every claim. The claims-file example showed ``max_chains`` and
``allowed_sanitizers`` without saying what either means (the second is not
read at all), and the label and zone lists named boundaries
(``calls classified env_read``) a newcomer has to look up elsewhere.

These tests hold the help to each of those, and the filed repro to what the
help promises: a repository calling ``boto3`` exits 4, its verdict names the
file to write, and writing it makes the claims checkable.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from hypergumbo_core.cli import build_parser, main
from hypergumbo_core.security_help import BOUNDARY_GLOSS, taint_vocabulary_help
from hypergumbo_core.taint import AUTO_SINK_ZONE_MAP, AUTO_SOURCE_LABEL_MAP

_SRC = Path(__file__).resolve().parents[1] / "src" / "hypergumbo_core"

_CLAIMS = (
    "claims:\n  - id: c1\n    text: t\n    constraint:\n      taint_flow:\n"
    "        source_taint: untrusted_input\n"
    "        prohibited_sink_zone: subprocess\n"
)

_BOTO = (
    "import os\nimport boto3\n\n\ndef upload(path):\n"
    "    client = boto3.client('s3')\n"
    "    client.upload_file(path, os.environ['BUCKET'], 'k')\n"
)


def _verify_claims_help() -> str:
    parser = build_parser()
    for action in parser._subparsers._group_actions:
        return action.choices["verify-claims"].format_help()
    raise AssertionError("no subcommands")  # pragma: no cover


def test_exit_4_names_its_causes_and_the_remedy() -> None:
    text = _verify_claims_help()
    section = text.split("Exit 4 is not a pass")[1].split("Exit 3 means")[0]
    for needle in (
        "NOT CONFIRMED:",
        "no catalogue row classifies",
        "io_primitives.d/",
        "catalog-inventory --guide",
        "init-catalogs",
        "provenance: community",
        "no I/O or taint catalogue",
        "no calls at all",
        "no constraint it can check",
    ):
        assert needle in " ".join(section.split()), needle


def test_the_claim_keys_are_explained() -> None:
    text = " ".join(_verify_claims_help().split())
    assert "a chain is one function's call to one I/O primitive" in text
    assert "`max_chains: N` holds when there are N or fewer" in text
    assert "`must_not_exist: false` alone) checks nothing" in text
    assert "`allowed_sanitizers:` is accepted for older claims files and not read" in text
    assert "allowed_sanitizers: []" not in text


def test_no_sentence_speaks_to_a_past_reader_or_in_house_terms() -> None:
    text = " ".join(_verify_claims_help().split())
    for phrase in ("used to pass", "canonical read-view", "is a disjunction"):
        assert phrase not in text, phrase


def test_every_boundary_a_label_or_zone_names_is_glossed() -> None:
    named = set(AUTO_SOURCE_LABEL_MAP) | set(AUTO_SINK_ZONE_MAP)
    assert named <= set(BOUNDARY_GLOSS), sorted(named - set(BOUNDARY_GLOSS))
    vocabulary = " ".join(taint_vocabulary_help().split())
    assert "calls classified" not in vocabulary
    assert "calls that read environment variables" in vocabulary
    assert "(env_read)" in vocabulary


def test_the_uncatalogued_library_repro_exits_4_and_names_the_remedy(
    tmp_path, monkeypatch, capsys,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(_BOTO, encoding="utf-8")
    claims = tmp_path / "claims.yaml"
    claims.write_text(_CLAIMS, encoding="utf-8")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    code = main(["verify-claims", str(repo), "--claims", str(claims), "--json"])
    (verdict,) = json.loads(capsys.readouterr().out)["verdicts"]
    assert code == 4
    assert verdict["verdict"] == "inconclusive"
    assert "(boto3)" in verdict["details"]
    assert "io_primitives.d/ file of your own" in verdict["details"]
    assert "catalog-inventory --guide" in verdict["details"]

    # What the help and the verdict promise: a row of the user's own makes
    # the library's calls examined, and the claim is no longer withheld.
    overlays = tmp_path / "config" / "hypergumbo" / "io_primitives.d"
    overlays.mkdir(parents=True)
    (overlays / "boto3.yaml").write_text(
        "language: python\nretrieved: 2026-12-21\nnet_send:\n"
        "  - module: boto3\n    functions: [client]\n",
        encoding="utf-8")
    code = main(["verify-claims", str(repo), "--claims", str(claims), "--json"])
    (verdict,) = json.loads(capsys.readouterr().out)["verdicts"]
    assert code != 4
    assert verdict["verdict"] != "inconclusive"


_ID = re.compile(r"ADR-\d|\bWI-[a-z]{5}\b|\bINV-[a-z]{5}\b|audit-findings")


def _ids_in_runtime_strings(path: Path) -> list[tuple[int, str]]:
    """String literals a run can print that cite a design record or item.

    Docstrings and other bare string statements are left out: no run prints
    them. Every other literal is a candidate, which over-reaches to dict keys
    and the like; none of those carries such an id either.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    bare: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr):
            bare.update(id(sub) for sub in ast.walk(node.value))
    return sorted(
        (node.lineno, node.value[:80])
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        and id(node) not in bare and _ID.search(node.value)
    )


def test_run_time_messages_cite_no_design_record_or_tracker_item() -> None:
    found = {
        name: hits for name in (
            "verify_claims.py", "cli.py", "io_boundary.py", "taint.py",
            "security_help.py", "security_show.py",
            "cli_arguments.py", "cli_help.py", "cli_parser.py",
            *sorted(f"commands/{p.name}" for p in (_SRC / "commands").glob("*.py")),
        )
        if (hits := _ids_in_runtime_strings(_SRC / name))
    }
    assert not found, found


def test_the_scan_sees_a_printed_id_and_skips_a_docstring(tmp_path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        'def f():\n    """Per ADR-0001."""\n'
        '    return f"bad {1} (INV-abcde)"\n',
        encoding="utf-8")
    assert [line for line, _ in _ids_in_runtime_strings(sample)] == [3]
