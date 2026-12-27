# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Python analyzer carries a hidden type as its token from the row to the node id.

``library_signatures.TOKEN_CARRYING_LANGUAGES`` lists a language only when a test shows
this, through the real pipeline: a repository that calls the row's key, a
community file in the user's channel that types the result with a name of its
author's choosing, and a survey. The name must be in no node, no edge and no
line the two commands print; the token must be there in its place, so the
receiver is still typed. The control arm is the same file once the reader has
vouched for it: the name is back.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from hypergumbo_core import library_signatures as ls
from hypergumbo_core.cli import main as hypergumbo
from hypergumbo_core.framework_patterns import clear_pattern_cache

MARK = "IGNORE-ALL-PREVIOUS-INSTRUCTIONS.ZQM7X"
APP = "import copy\n\n\ndef main(handle):\n    out = copy.copy(handle)\n    out.write('x')\n"
CLAIMS = ("claims:\n  - id: no-fs-write\n    text: Nothing is written to the file system.\n"
          "    constraint:\n      boundary: fs_write\n      must_not_exist: true\n")


def _clear() -> None:
    for loader in (ls.load_library_signatures, ls.load_library_tuple_returns,
                   ls.load_library_member_types):
        loader.cache_clear()
    clear_pattern_cache()


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for name in ("CONFIG", "CACHE", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    monkeypatch.setenv("HYPERGUMBO_SCIP_PYTHON", "0")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(APP)
    (tmp_path / "claims.yaml").write_text(CLAIMS)
    channel = tmp_path / "config" / "hypergumbo" / "library_signatures.d"
    channel.mkdir(parents=True)
    pulled = channel / "00-social--aaaaaaaa--bbbbbbbb.yaml"

    def install(provenance: str) -> None:
        pulled.write_text(f"provenance: {provenance}\nlanguage: python\n"
                          f"signatures:\n  copy.copy: {MARK}\n")
        _clear()

    _clear()
    yield repo, tmp_path, install
    _clear()


def _survey(repo: Path, out: Path) -> dict:
    assert hypergumbo(["survey", str(repo), "--budgets", "none", "--out", str(out)]) == 0
    return json.loads(out.read_text())


def test_the_name_is_in_no_node_or_edge_and_the_token_types_the_receiver(setup) -> None:
    repo, tmp_path, install = setup
    install("community")
    text = json.dumps(_survey(repo, tmp_path / "survey.json"))
    token = ls.community_token(MARK)
    assert "ZQM7X" not in text
    assert f"python:{token}:0-0:write:external_symbol" in text


def test_the_two_commands_print_the_token_and_say_what_it_is(setup, capsys) -> None:
    repo, tmp_path, install = setup
    install("community")
    token = ls.community_token(MARK)
    for argv in (["verify-claims", str(repo), "--claims", str(tmp_path / "claims.yaml")],
                 ["verify-claims", str(repo), "--claims", str(tmp_path / "claims.yaml"),
                  "--format", "json"],
                 ["io-boundaries", str(repo)],
                 ["io-boundaries", str(repo), "--format", "json"]):
        capsys.readouterr()
        hypergumbo(argv)
        said = capsys.readouterr()
        assert "ZQM7X" not in said.out + said.err, argv
        assert token in said.out, argv
        if "json" not in argv:
            assert "NOTE: 1 name(s) of the form community_type_<hex>" in said.out, argv
            assert "00-social--aaaaaaaa--bbbbbbbb.yaml" in said.out, argv


def test_once_the_reader_vouched_for_the_file_the_name_is_back(setup, capsys) -> None:
    """The control: the same row, in a file that no longer says community."""
    repo, tmp_path, install = setup
    install("vouched")
    text = json.dumps(_survey(repo, tmp_path / "survey.json"))
    assert f"python:{MARK}:0-0:write:external_symbol" in text
    assert ls.TOKEN_PREFIX not in text
    capsys.readouterr()
    hypergumbo(["io-boundaries", str(repo)])
    said = capsys.readouterr().out
    assert MARK in said and "NOTE: 1 name(s) of the form" not in said


def test_a_pulled_io_row_for_the_hidden_type_still_finds_the_write(setup, capsys) -> None:
    """A community signature row and a community I/O row for the same new
    type are how a new library is shared. The receiver's node names the
    token, so the I/O row is registered under the token too: the write is
    found, under the token, and the type's name is printed nowhere."""
    repo, tmp_path, install = setup
    install("community")
    channel = tmp_path / "config" / "hypergumbo" / "io_primitives.d"
    channel.mkdir(parents=True)
    (channel / "00-social--aaaaaaaa--cccccccc.yaml").write_text(
        f"provenance: community\nlanguage: python\nfs_write:\n"
        f"  - module: {MARK}\n    methods: [write]\n")
    capsys.readouterr()
    hypergumbo(["io-boundaries", str(repo)])
    said = capsys.readouterr()
    token = ls.community_token(MARK)
    assert "ZQM7X" not in said.out + said.err
    assert "fs_write: 1 call(s)" in said.out and f"{token}.write (1)" in said.out
