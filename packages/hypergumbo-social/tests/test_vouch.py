# SPDX-License-Identifier: AGPL-3.0-or-later
"""``social vouch``, ``unvouch`` and ``vouched`` (owner's ruling, 2026-12-26).

Vouching turns a pulled file's rows into the reader's own. The command shows
the rows, asks once and only at a terminal, vouches for the whole file unless
``--rows`` is given, and locks only when asked. Each test that shows nothing
being changed also shows the same call changing something when the one
condition differs.
"""

from __future__ import annotations

import pytest
import yaml

from hypergumbo_social import cli, experiment, lists, pull, vouch
from hypergumbo_social.envelope import assertion_sha256, build_envelope
from hypergumbo_social.families import OverlayError
from hypergumbo_social.paths import catalogue_home, locked_path
from hypergumbo_social.publish import write_to_dir

from social_helpers import APPLIES, SAMPLE_OVERLAYS, new_identity, retraction

TWO_ROWS = ("summaries:\n"
            "  - function: zz.first\n    param_to_return: {0: true}\n"
            "  - function: zz.second\n    param_to_return: {0: true}\n")
WHOLE = "Vouch for the 2 row(s) above? They will count as your own. [y/N] "
WHICH_ROWS = "Which rows do you vouch for? [such as 1,3-5 or all; Enter for none] "
WHICH_FILE = "Which one? [number, Enter for none] "


class _Person:
    """Answers each question by its text; records what was asked."""

    def __init__(self, **answers):
        self.answers, self.prompts = answers, []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        key = ("rows" if prompt == WHICH_ROWS else "file" if prompt == WHICH_FILE else
               "whole" if prompt.startswith("Vouch for the") else "other")
        answer = self.answers.get(key, "")
        if isinstance(answer, BaseException):
            raise answer
        return answer


@pytest.fixture
def social(xdg, capsys, monkeypatch):
    def go(*argv, terminal=True, **answers):
        monkeypatch.setattr(cli, "_is_terminal", lambda: terminal)
        person = _Person(**answers)
        capsys.readouterr()
        code = cli.main(list(argv), ask=person)
        said = capsys.readouterr()
        return code, said.out, said.err, person
    return go


@pytest.fixture
def installed(social, tmp_path):
    """Publish one record as a followed author and pull it; ``(path, id, author)``."""
    made = iter(range(100))

    def go(payload=TWO_ROWS, family="function_summaries", applies=APPLIES, author=None):
        author = author or new_identity()
        record = build_envelope(author, family, payload, applies_to=list(applies),
                                parents=["ab" * 32])
        root = tmp_path / f"mirror{next(made)}"
        root.mkdir()
        write_to_dir(record, root)
        social("follow", author.public_key_hex)
        assert social("pull", "--from-dir", str(root), terminal=False)[0] == 0
        name = pull.installed_name(record)
        path = catalogue_home() / str(pull.channel(family)) / name
        assert path.is_file()
        return path, assertion_sha256(record)[:8], author, record
    return go


def _provenance(path):
    return yaml.safe_load(path.read_text()).get("provenance")


def _rows_file(path):
    return path.with_name(f"{path.stem}{pull.ROWS_SUFFIX}.yaml")


# ── the whole file ──────────────────────────────────────────────────────────

def test_a_yes_shows_the_rows_and_makes_the_file_the_reader_s_own(social, installed):
    path, ident, author, _record = installed()
    code, out, _err, person = social("vouch", ident, whole="y")
    assert code == 0 and person.prompts == [WHOLE]
    assert "  1. summaries: {function: zz.first, param_to_return: {0: true}}" in out
    assert "  2. summaries: {function: zz.second, param_to_return: {0: true}}" in out
    assert f"{ident}  function_summaries  signed by {author.public_key_hex[:8]}  community" in out
    assert f"vouched for. `hypergumbo social unvouch {ident}` undoes it" in out
    assert "if its author withdraws it, pull removes it (`--lock` would keep it)" in out
    assert _provenance(path) == "vouched"
    assert experiment.declares_community(path) is False
    assert yaml.safe_load(path.read_text())["summaries"] == yaml.safe_load(TWO_ROWS)["summaries"]
    assert lists.read_locked(locked_path()) == []


@pytest.mark.parametrize("answer", ["", "n", "no", "sure", EOFError()])
def test_anything_but_yes_changes_nothing(social, installed, answer):
    path, ident, _author, _record = installed()
    before = path.read_text()
    code, out, _err, person = social("vouch", ident, whole=answer)
    assert code == 0 and person.prompts == [WHOLE] and "nothing vouched for" in out
    assert path.read_text() == before and _provenance(path) == "community"


def test_it_is_refused_where_no_person_is_at_a_terminal(social, installed):
    path, ident, _author, _record = installed()
    before = path.read_text()
    code, out, err, person = social("vouch", ident, terminal=False, whole="y")
    assert code == cli.EXIT_USAGE and out == "" and person.prompts == []
    assert "run it at a terminal. Nothing was changed" in err
    assert path.read_text() == before
    assert social("vouch", ident, whole="y")[0] == 0 and _provenance(path) == "vouched"


def test_there_is_no_flag_that_answers_for_the_person(social, installed):
    _path, ident, _author, _record = installed()
    for flag in ("--yes", "-y", "--force"):
        assert social("vouch", ident, flag)[0] == cli.EXIT_USAGE


def test_the_next_pull_leaves_a_vouched_file_as_it_is(social, installed, tmp_path):
    path, ident, _author, record = installed()
    social("vouch", ident, whole="y")
    kept = path.read_text()
    root = tmp_path / "again"
    root.mkdir()
    write_to_dir(record, root)
    code, out, _err, _ = social("pull", "--from-dir", str(root), terminal=False)
    assert code == 0 and "0 installed, 1 unchanged" in out and path.read_text() == kept


def test_a_second_vouch_says_so_and_asks_nothing(social, installed):
    _path, ident, _author, _record = installed()
    social("vouch", ident, whole="y")
    code, out, _err, person = social("vouch", ident, whole="y")
    assert code == 0 and person.prompts == [] and "already vouched for" in out


def test_control_characters_in_a_row_do_not_reach_the_terminal():
    text = "summaries:\n  - function: \"zz.\\e]0;owned\\a.f\"\n    param_to_return: {0: true}\n"
    assert "\x1b" in yaml.safe_load(text)["summaries"][0]["function"]  # the row does hold them
    (line,) = vouch.shown_rows("function_summaries", text)
    assert "\x1b" not in line and "\x07" not in line and "owned" in line


def test_printable_cuts_a_long_line_and_drops_control_characters():
    assert vouch.printable("a\x1b[31mb\n  c") == "a [31mb c"
    assert vouch.printable("x" * 500) == "x" * 197 + "..."
    assert vouch.printable("x" * 200) == "x" * 200


# ── an id ───────────────────────────────────────────────────────────────────

def test_any_start_of_the_id_that_names_one_file_works(social, installed):
    path, ident, _author, _record = installed()
    assert social("vouch", ident[:3], whole="y")[0] == 0 and _provenance(path) == "vouched"
    assert social("unvouch", ident.upper() + "0" * 8)[0] == 0  # more of the hash, any case
    assert _provenance(path) == "community"


def test_an_id_that_names_nothing_or_several_or_is_not_hex_is_refused(social, installed, xdg):
    _path, ident, _author, _record = installed()
    other = "f" * 8 if not ident.startswith("f") else "0" * 8
    code, _out, err, _ = social("vouch", other)
    assert code == cli.EXIT_USAGE and f"no installed file has an id starting with {other}" in err
    code, _out, err, _ = social("vouch", "not-hex")
    assert code == cli.EXIT_USAGE and "is not an id" in err
    files = [vouch.Installed(catalogue_home() / n, "function_summaries", "a" * 8, i, False,
                             None, False)
             for n, i in (("x", "ab12cd34"), ("y", "ab12ffff"))]
    with pytest.raises(ValueError, match=r"ab12 names 2 installed files \(ab12cd34, ab12ffff\)"):
        vouch.find(files, "ab12")
    assert vouch.find(files, "ab12c").ident == "ab12cd34"
    assert vouch.find(files, "ab12cd34" + "9" * 20).ident == "ab12cd34"
    with pytest.raises(ValueError, match="no installed file"):
        vouch.find(files, "ab12cd35" + "9" * 20)


# ── the numbered list ───────────────────────────────────────────────────────

def test_with_no_id_it_lists_the_community_files_and_takes_a_number(
        social, installed, tmp_path):
    here = tmp_path / "repo"
    here.mkdir()
    (here / "app.py").write_text("print('x')\n")
    go_only = [{"kind": "convention", "language": "go"}]
    elsewhere, other_id, _a, _r = installed(TWO_ROWS.replace("zz.first", "zz.go"),
                                            applies=go_only)
    path, ident, _author, _record = installed()
    code, out, _err, person = social("vouch", "--repo", str(here), file="1", whole="y")
    assert code == 0 and person.prompts == [WHICH_FILE, WHOLE]
    listed = [line for line in out.splitlines() if line.startswith(("  1. ", "  2. "))][:2]
    assert listed[0].startswith(f"  1. {ident}  ") and listed[0].endswith("  applies here")
    assert listed[1].startswith(f"  2. {other_id}  ") and "applies here" not in listed[1]
    assert _provenance(path) == "vouched" and _provenance(elsewhere) == "community"
    # The vouched file is no longer offered.
    _code, out, _err, _ = social("vouch", "--repo", str(here))
    assert ident not in out and other_id in out


@pytest.mark.parametrize("answer", ["", EOFError()])
def test_enter_at_the_list_vouches_for_nothing(social, installed, answer):
    path, _ident, _author, _record = installed()
    code, out, _err, person = social("vouch", file=answer)
    assert code == 0 and person.prompts == [WHICH_FILE] and "nothing vouched for" in out
    assert _provenance(path) == "community"


@pytest.mark.parametrize("answer", ["0", "2", "x", "1.5"])
def test_a_number_off_the_list_is_refused(social, installed, answer):
    path, _ident, _author, _record = installed()
    code, _out, err, _ = social("vouch", file=answer)
    assert code == cli.EXIT_USAGE and "is not a number from 1 to 1" in err
    assert _provenance(path) == "community"


def test_the_list_works_where_the_repository_is_no_directory(social, installed, tmp_path):
    _path, ident, _author, _record = installed()
    code, out, _err, _ = social("vouch", "--repo", str(tmp_path / "missing"))
    assert code == 0 and f"  1. {ident}  " in out and "applies here" not in out


def test_with_nothing_installed_or_nothing_left_it_says_so(social, installed):
    code, out, _err, person = social("vouch")
    assert code == 0 and person.prompts == []
    assert "no file installed by `hypergumbo social pull`" in out
    _path, ident, _author, _record = installed()
    social("vouch", ident, whole="y")
    code, out, _err, person = social("vouch")
    assert code == 0 and person.prompts == [] and "no community file left to vouch for" in out


# ── rows ────────────────────────────────────────────────────────────────────

def test_rows_vouches_for_the_picked_rows_and_leaves_the_file_community(social, installed):
    path, ident, _author, _record = installed()
    before = path.read_text()
    code, out, _err, person = social("vouch", ident, "--rows", rows="2")
    assert code == 0 and person.prompts == [WHICH_ROWS]
    assert "vouched for 1 of 2 row(s); the rest stays community" in out
    assert path.read_text() == before and _provenance(path) == "community"
    picked = yaml.safe_load(_rows_file(path).read_text())
    assert picked == {"provenance": "vouched", "summaries": [
        {"function": "zz.second", "param_to_return": {0: True}}]}
    assert experiment.declares_community(_rows_file(path)) is False


@pytest.mark.parametrize("answer", ["", EOFError()])
def test_no_row_picked_writes_nothing(social, installed, answer):
    path, ident, _author, _record = installed()
    code, out, _err, _ = social("vouch", ident, "--rows", rows=answer)
    assert code == 0 and "nothing vouched for" in out and not _rows_file(path).exists()


@pytest.mark.parametrize(("answer", "said"), [
    ("3", "is outside rows 1 to 2"), ("0", "is outside rows 1 to 2"),
    ("2-1", "is outside rows 1 to 2"), ("one", "is not a row number or a range"),
    ("1-x", "is not a row number or a range"),
])
def test_a_pick_that_is_no_row_is_refused(social, installed, answer, said):
    path, ident, _author, _record = installed()
    code, _out, err, _ = social("vouch", ident, "--rows", rows=answer)
    assert code == cli.EXIT_USAGE and said in err and not _rows_file(path).exists()


def test_parse_picks():
    assert vouch.parse_picks("1, 3-5,3", 6) == [1, 3, 4, 5]
    assert vouch.parse_picks(" ALL ", 3) == [1, 2, 3]
    assert vouch.parse_picks("", 3) == [] and vouch.parse_picks(" , ", 3) == []


def test_the_whole_file_after_rows_replaces_the_picked_rows(social, installed):
    path, ident, _author, _record = installed()
    social("vouch", ident, "--rows", rows="1")
    assert _rows_file(path).is_file()
    assert "some rows vouched" in social("vouched")[1]
    social("vouch", ident, whole="y")
    assert _provenance(path) == "vouched" and not _rows_file(path).exists()
    code, _out, err, _ = social("vouch", ident, "--rows", rows="1")
    assert code == cli.EXIT_USAGE and "is vouched for as a whole" in err


def test_rows_are_list_items_and_mapping_entries_outside_the_whole_file_keys():
    text = ("provenance: community\nlanguage: go\nsignatures:\n  a.F: a.T\n  a.G: a.U\n"
            "member_types:\n  a.T.x: a.V\n")
    assert vouch.rows_of("library_signatures", text) == [
        ("signatures", "a.F", "a.T"), ("signatures", "a.G", "a.U"),
        ("member_types", "a.T.x", "a.V")]
    assert vouch.shown_rows("library_signatures", text)[2] == "member_types: {a.T.x: a.V}"
    picked = yaml.safe_load(vouch.rows_text("library_signatures", text, [1, 3]))
    assert picked == {"provenance": "vouched", "language": "go",
                      "signatures": {"a.F": "a.T"}, "member_types": {"a.T.x": "a.V"}}
    # A file that names its package (the only kind that may carry ``imports``).
    frameworks = ("id: zzfw\nlanguage: python\npackage: {ecosystem: pypi, name: zzfw}\n"
                  "imports: [zzfw, zzfw.web]\npatterns:\n"
                  "  - concept: route\n    decorator: '^route$'\n"
                  "  - concept: route\n    decorator: '^get$'\n")
    sections = {section for section, _key, _value in vouch.rows_of("frameworks", frameworks)}
    assert sections == {"patterns"}
    kept = yaml.safe_load(vouch.rows_text("frameworks", frameworks, [1]))
    assert kept["imports"] == ["zzfw", "zzfw.web"] and kept["id"] == "zzfw"
    assert kept["package"] == {"ecosystem": "pypi", "name": "zzfw"}
    assert kept["patterns"] == [{"concept": "route", "decorator": "^route$"}]
    with pytest.raises(ValueError, match="no row was picked"):
        vouch.rows_text("library_signatures", text, [])


def test_a_file_that_is_not_a_mapping_has_no_rows_and_cannot_be_vouched_for():
    assert vouch.rows_of("function_summaries", "- a\n- b\n") == []
    assert vouch.rows_of("function_summaries", "{unclosed") == []
    with pytest.raises(OverlayError):
        vouch.vouched_text("- a\n- b\n")


# ── locks ───────────────────────────────────────────────────────────────────

def test_lock_is_never_the_default_and_keeps_a_withdrawn_file(social, installed, tmp_path):
    path, ident, author, record = installed()
    code, out, _err, _ = social("vouch", ident, "--lock", whole="y")
    assert code == 0 and lists.read_locked(locked_path()) == [path.name]
    assert "locked: it stays if its author withdraws it" in out
    assert "`--lock` would keep it" not in out
    assert "LOCKED" in social("vouched")[1]
    root = tmp_path / "withdrawal"
    root.mkdir()
    write_to_dir(retraction(author, assertion_sha256(record)), root)
    code, out, _err, _ = social("pull", "--from-dir", str(root), terminal=False)
    assert code == 0 and path.is_file() and "WITHDRAWN by its author" in out
    # Control: a file vouched for without the lock goes.
    plain, plain_id, plain_author, plain_record = installed(TWO_ROWS.replace("zz.", "yy."))
    social("vouch", plain_id, whole="y")
    assert lists.read_locked(locked_path()) == [path.name]
    root = tmp_path / "withdrawal2"
    root.mkdir()
    write_to_dir(retraction(plain_author, assertion_sha256(plain_record)), root)
    _code, out, _err, _ = social("pull", "--from-dir", str(root), terminal=False)
    assert not plain.exists() and "you had vouched for it" in out


def test_a_file_that_is_not_vouched_for_is_not_locked(social, installed):
    path, ident, _author, _record = installed()
    _code, out, _err, _ = social("vouch", ident, "--lock", whole="n")
    assert "not locked: only a file you vouch for can be locked" in out
    assert lists.read_locked(locked_path()) == [] and _provenance(path) == "community"


def test_lock_can_be_added_to_a_file_already_vouched_for(social, installed):
    path, ident, _author, _record = installed()
    social("vouch", ident, whole="y")
    _code, out, _err, person = social("vouch", ident, "--lock")
    assert person.prompts == [] and "already vouched for" in out and "locked:" in out
    assert lists.read_locked(locked_path()) == [path.name]
    # Vouching again without the flag says nothing about locking it: it is.
    assert "`--lock` would keep it" not in social("vouch", ident)[1]


# ── unvouch and vouched ─────────────────────────────────────────────────────

def test_unvouch_makes_it_community_again_removes_picked_rows_and_unlocks(social, installed):
    path, ident, _author, _record = installed()
    social("vouch", ident, "--lock", whole="y")
    code, out, _err, _ = social("unvouch", ident, terminal=False)  # needs no terminal
    assert code == 0 and f"community again: {path}; unlocked" in out
    assert _provenance(path) == "community" and lists.read_locked(locked_path()) == []
    assert experiment.declares_community(path) is True
    social("vouch", ident, "--rows", rows="all")
    assert _rows_file(path).is_file()
    code, out, _err, _ = social("unvouch", ident)
    assert code == 0 and not _rows_file(path).exists() and "unlocked" not in out


def test_a_line_deleted_by_hand_is_vouching_to_the_commands_too(social, installed):
    """Core reads a pulled file with no provenance line as the reader's own;
    the commands list it as vouched for and can turn it back."""
    path, ident, _author, _record = installed()
    path.write_text(path.read_text().replace("provenance: community\n", ""))
    assert _provenance(path) is None
    assert f"{ident}  function_summaries" in social("vouched")[1]
    line = next(line for line in social("vouched")[1].splitlines() if line.startswith(ident))
    assert line.endswith("vouched") and "community" not in line
    code, out, _err, person = social("vouch", ident, whole="y")
    assert code == 0 and "already vouched for" in out and person.prompts == []
    code, out, _err, _ = social("unvouch", ident)
    assert code == 0 and "nothing changed" not in out
    assert _provenance(path) == "community"
    assert experiment.declares_community(path) is True


def test_a_line_that_says_anything_else_is_not_vouching(social, installed):
    path, ident, _author, _record = installed()
    path.write_text(path.read_text().replace("provenance: community", "provenance: comunity"))
    line = next(line for line in social("vouched")[1].splitlines() if line.startswith(ident))
    assert line.endswith("community")
    path.write_text("- not\n- a mapping\n")
    line = next(line for line in social("vouched")[1].splitlines() if line.startswith(ident))
    assert line.endswith("community")
    path.write_text("key: [unclosed\n")
    line = next(line for line in social("vouched")[1].splitlines() if line.startswith(ident))
    assert line.endswith("community")


def test_unvouch_of_a_community_file_changes_nothing(social, installed):
    path, ident, _author, _record = installed()
    before = path.read_text()
    code, out, _err, _ = social("unvouch", ident)
    assert code == 0 and f"{ident} is a community file already; nothing changed" in out
    assert path.read_text() == before


def test_unvouch_drops_a_lock_left_on_a_community_file(social, installed):
    path, ident, _author, _record = installed()
    lists.add_locked(locked_path(), path.name)
    code, out, _err, _ = social("unvouch", ident)
    assert code == 0 and "unlocked" in out and lists.read_locked(locked_path()) == []


def test_vouched_lists_every_installed_file_with_its_state(social, installed):
    assert "no file installed by `hypergumbo social pull`" in social("vouched")[1]
    path, ident, author, _record = installed()
    line = f"{ident}  function_summaries  signed by {author.public_key_hex[:8]}  "
    assert line + "community" in social("vouched", terminal=False)[1]
    social("vouch", ident, whole="y")
    assert line + "vouched" in social("vouched")[1]
    # A file of another name in the channel is not one of pull's.
    (path.parent / "mine.yaml").write_text("summaries: []\n")
    assert len(social("vouched")[1].strip().splitlines()) == 1
