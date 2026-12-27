# SPDX-License-Identifier: AGPL-3.0-or-later
"""A community I/O row does not replace a row that is already there.

ADR-0061 ruling 2: a row from a file that declares ``provenance: community``
may add a finding but never make a verdict cleaner. An I/O row that names a
call no other row names adds one. A row that names a call ANOTHER row already
classifies replaces that classification, and whatever the new category is,
the finding in the old category is gone: with ``os.remove`` listed under
``logging`` by a community file, the claim "this program writes nothing to
the file system" went from ``violated`` to ``confirmed`` on a program that
calls ``os.remove``.

So a community row whose qualified name is already in the catalogue is not
applied, whichever row holds the name: a built-in row, a row of the user's
own, or an earlier community row. The user's own row (no provenance line)
still replaces, as before: deleting that line is the act of vouching.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hypergumbo_core.cli import main
from hypergumbo_core.io_boundary import load_catalog

_COMMUNITY = "provenance: community\nlanguage: python\n"
_REMOVE_AS_LOGGING = "logging:\n  - {module: os, functions: [remove]}\n"


def _row(catalog, qualified_name: str):
    (row,) = [p for p in catalog.primitives if p.qualified_name == qualified_name]
    return row


def _overlay(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text)
    return path


class TestTheCatalogue:
    def test_the_built_in_row_is_what_the_reader_expects(self) -> None:
        """REACH: without this the tests below could pass on a renamed row."""
        row = _row(load_catalog("python", include_defaults=False), "os.remove")
        assert row.boundary == "fs_write" and row.unvouched is False

    def test_a_community_row_does_not_replace_a_built_in_row(self, tmp_path: Path) -> None:
        overlay = _overlay(tmp_path, "c.yaml", _COMMUNITY + _REMOVE_AS_LOGGING)
        row = _row(load_catalog("python", [overlay], include_defaults=False), "os.remove")
        assert row.boundary == "fs_write" and row.unvouched is False

    def test_the_users_own_row_still_replaces_it(self, tmp_path: Path) -> None:
        """THE CONTROL: the same row with no provenance line is the user's."""
        overlay = _overlay(tmp_path, "mine.yaml", "language: python\n" + _REMOVE_AS_LOGGING)
        row = _row(load_catalog("python", [overlay], include_defaults=False), "os.remove")
        assert row.boundary == "logging" and row.unvouched is False

    def test_a_community_row_for_a_new_name_still_applies(self, tmp_path: Path) -> None:
        overlay = _overlay(
            tmp_path, "c.yaml",
            _COMMUNITY + _REMOVE_AS_LOGGING + "net_send:\n  - {module: frobnet, functions: [post]}\n")
        catalog = load_catalog("python", [overlay], include_defaults=False)
        row = _row(catalog, "frobnet.post")
        assert row.boundary == "net_send" and row.unvouched is True
        assert _row(catalog, "os.remove").boundary == "fs_write"

    @pytest.mark.parametrize("order", ["community_first", "user_first"])
    def test_a_community_row_does_not_replace_the_users_row_in_either_order(
            self, tmp_path: Path, order: str) -> None:
        mine = _overlay(tmp_path, "mine.yaml",
                        "language: python\nfs_write:\n  - {module: frobnet, functions: [post]}\n")
        theirs = _overlay(tmp_path, "theirs.yaml",
                          _COMMUNITY + "logging:\n  - {module: frobnet, functions: [post]}\n")
        paths = [theirs, mine] if order == "community_first" else [mine, theirs]
        row = _row(load_catalog("python", paths, include_defaults=False), "frobnet.post")
        assert row.boundary == "fs_write" and row.unvouched is False

    def test_the_rows_not_applied_are_counted_per_community_file(self, tmp_path: Path) -> None:
        from hypergumbo_core.io_boundary import community_rows_not_applied

        mine = _overlay(tmp_path, "mine.yaml", "language: python\n" + _REMOVE_AS_LOGGING)
        theirs = _overlay(
            tmp_path, "theirs.yaml",
            _COMMUNITY + _REMOVE_AS_LOGGING + "net_send:\n  - {module: frobnet, functions: [post]}\n")
        again = _overlay(tmp_path, "again.yaml",
                         _COMMUNITY + "logging:\n  - {module: frobnet, functions: [post]}\n")
        clean = _overlay(tmp_path, "clean.yaml",
                         _COMMUNITY + "net_send:\n  - {module: zzz, functions: [f]}\n")
        # mine: the user's own, not counted. theirs: os.remove is held (by mine,
        # and by the built-in row under it). again: frobnet.post is held by theirs.
        assert community_rows_not_applied([mine, theirs, again, clean]) == {
            theirs: 1, again: 1}

    def test_a_later_community_row_does_not_replace_an_earlier_one(self, tmp_path: Path) -> None:
        first = _overlay(tmp_path, "a.yaml",
                         _COMMUNITY + "fs_write:\n  - {module: frobnet, functions: [post]}\n")
        second = _overlay(tmp_path, "b.yaml",
                          _COMMUNITY + "logging:\n  - {module: frobnet, functions: [post]}\n")
        row = _row(load_catalog("python", [first, second], include_defaults=False),
                   "frobnet.post")
        assert row.boundary == "fs_write" and row.unvouched is True


class TestTheVerdict:
    """The filed repro, through the command."""

    @pytest.fixture
    def run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
            capsys: pytest.CaptureFixture[str]):
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "a.py").write_text("import os\n\n\ndef clean(path):\n    os.remove(path)\n")
        claims = tmp_path / "claims.yaml"
        claims.write_text(
            'claims:\n  - {id: c, text: "writes nothing to the file system", '
            "constraint: {boundary: fs_write, must_not_exist: true}}\n")
        config = tmp_path / "config"
        for name in ("CONFIG", "CACHE", "DATA", "STATE"):
            monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
        for backend in ("RUST_ANALYZER", "SCIP_PYTHON", "SCIP_TYPESCRIPT", "SCIP_GO", "SCIP_JAVA"):
            monkeypatch.setenv(f"HYPERGUMBO_{backend}", "0")

        def _run(overlay: str | None) -> str:
            channel = config / "hypergumbo" / "io_primitives.d"
            channel.mkdir(parents=True, exist_ok=True)
            for old in channel.glob("*.yaml"):
                old.unlink()
            if overlay is not None:
                (channel / "00-social--aaaaaaaa--bbbbbbbb.yaml").write_text(overlay)
            capsys.readouterr()
            main(["verify-claims", str(repo), "--claims", str(claims), "--format", "json"])
            captured = capsys.readouterr()
            self.stderr = captured.err
            report = json.loads(captured.out)
            (verdict,) = {c["verdict"] for c in _claims(report)
                          if "c" in (c.get("id"), c.get("claim_id"))}
            return verdict

        return _run

    def test_without_the_file_the_claim_is_violated(self, run) -> None:
        assert run(None) == "violated"

    def test_a_community_file_does_not_make_it_confirmed(self, run) -> None:
        assert run(_COMMUNITY + _REMOVE_AS_LOGGING) == "violated"
        # The run says a row was not applied, by count: never the row's own text.
        assert "00-social--aaaaaaaa--bbbbbbbb.yaml: 1 row(s) not applied" in self.stderr
        assert "os.remove" not in self.stderr

    def test_a_community_file_that_collides_with_nothing_says_nothing_more(self, run) -> None:
        run(_COMMUNITY + "net_send:\n  - {module: frobnet, functions: [post]}\n")
        assert "declare provenance: community" in self.stderr
        assert "not applied" not in self.stderr

    def test_the_users_own_file_still_does(self, run) -> None:
        """THE CONTROL: a row the user vouches for takes full effect."""
        assert run("language: python\n" + _REMOVE_AS_LOGGING) == "confirmed"


def _claims(node):
    """Every mapping in the report that carries a verdict."""
    if isinstance(node, dict):
        if "verdict" in node:
            yield node
        for value in node.values():
            yield from _claims(value)
    elif isinstance(node, list):
        for value in node:
            yield from _claims(value)
