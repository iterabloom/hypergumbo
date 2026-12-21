# SPDX-License-Identifier: AGPL-3.0-or-later
"""The help's explanation of exit 3 names every caveat kind (WI-nokud).

``verify-claims --help`` explains exit 3 by listing what raises it. It once
said "FIVE things raise it" while twelve kinds could, and the one a Python
repository with a single untyped receiver gets on every clean verdict
(``unknown_receiver_scope``) was not among the five. The list is now a table,
``security_help.EXIT3_CAVEATS``, and these tests hold it to the ``CAVEAT_*``
constants of ``verify_claims``: a kind added there fails here until the help
explains it, or it is declared one that rides only a violated verdict.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_core import verify_claims
from hypergumbo_core.security_help import (
    EXIT3_CAVEATS,
    VIOLATED_ONLY_CAVEATS,
    exit3_help,
)


def _caveat_kinds() -> set[str]:
    return {
        value for name, value in vars(verify_claims).items()
        if name.startswith("CAVEAT_") and isinstance(value, str)
    }


def _explained() -> list[str]:
    return [kind for _heading, kinds in EXIT3_CAVEATS for kind, _ in kinds]


def test_every_caveat_kind_is_explained_in_the_help() -> None:
    explained = _explained()
    assert len(explained) == len(set(explained))
    assert not set(explained) & set(VIOLATED_ONLY_CAVEATS)
    assert set(explained) | set(VIOLATED_ONLY_CAVEATS) == _caveat_kinds()


def test_the_help_prints_each_kind_and_no_count() -> None:
    from hypergumbo_core.cli import build_parser

    sub = next(
        action for action in build_parser()._actions
        if action.__class__.__name__ == "_SubParsersAction")
    epilog = sub.choices["verify-claims"].format_help()
    for kind in _explained():
        assert f"  - {kind}: " in epilog
    assert "FIVE things" not in epilog and "@@EXIT-3@@" not in epilog
    assert exit3_help() in epilog


def test_the_scope_page_lists_every_kind() -> None:
    page = (Path(__file__).resolve().parents[3] / "docs"
            / "VERIFY-CLAIMS-SCOPE.md").read_text(encoding="utf-8")
    for kind in _caveat_kinds():
        assert f"| `{kind}` |" in page, kind


def test_the_receiver_scope_caveat_alone_is_explained(
    tmp_path, monkeypatch, capsys,
) -> None:
    """The filed repro: one untyped receiver, every clean claim at exit 3.

    The caveat it carries is the one the help now names first among the
    analysis's own limits.
    """
    import json

    from hypergumbo_core.cli import main

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(
        "import os\n\n\ndef token():\n    return os.environ['API_TOKEN']\n\n\n"
        "def tidy(items):\n    items.sort()\n    return items\n",
        encoding="utf-8")
    claims = tmp_path / "claims.yaml"
    claims.write_text(
        "claims:\n  - id: c1\n    text: t\n    constraint:\n      taint_flow:\n"
        "        source_taint: host_secret\n        prohibited_sink_zone: network\n",
        encoding="utf-8")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    code = main(["verify-claims", str(repo), "--claims", str(claims), "--json"])
    (verdict,) = json.loads(capsys.readouterr().out)["verdicts"]
    assert code == 3
    kinds = [caveat["kind"] for caveat in verdict["caveats"]]
    assert kinds == ["unknown_receiver_scope"]
    assert "  - unknown_receiver_scope: " in exit3_help()
