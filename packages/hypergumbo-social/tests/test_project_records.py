# SPDX-License-Identifier: AGPL-3.0-or-later
"""The project's records repository: offered, never used unasked; and what a
reader is told about a pull nobody watched.

Owner's rulings of 2026-12-26. The first ``social pull`` at a terminal asks
ONE question that covers the project's key and its records repository; a yes
is one line in the follow list and one in the source list. The offer is off
(``lists.PROJECT_SOURCE_OFFERED``) until the project has published records
there, so most tests here switch it on and point it at a repository made for
the test. A scheduled pull that could not fetch leaves a note that the next
``social`` command at a terminal prints once. A local copy that has grown
large is said in one line.

Each test that shows a question NOT being put also shows it being put when
the one condition changes, so a pass cannot come from the question never
existing.
"""

from __future__ import annotations

import os

import pytest

from hypergumbo_social import cli, lists, mirrors
from hypergumbo_social.envelope import build_envelope
from hypergumbo_social.paths import (
    catalogue_home,
    follows_path,
    offers_path,
    scheduled_failure_path,
    sources_path,
)
from hypergumbo_social.pull import PREFIX

from social_helpers import APPLIES, new_identity, summary_overlay
from test_mirrors import _run, make_mirror

BOTH = "Follow the hypergumbo project and read its published overlays from {url}? [y/N] "
RECORDS = "Read the project's published overlays from {url}? [y/N] "
KEY_ONLY = "Follow the project's key? [y/N] "


class _Person:
    """Stands for the person: records every question, answers the ones named."""

    def __init__(self, **answers):
        self.answers, self.prompts = answers, []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        answer = self.answers.get(
            "both" if prompt.startswith("Follow the hypergumbo project and read") else
            "records" if prompt.startswith("Read the project's published") else
            "key" if prompt == KEY_ONLY else "other", "")
        if isinstance(answer, BaseException):
            raise answer
        return answer


@pytest.fixture
def project(xdg, tmp_path, monkeypatch):
    """The project, for a test: a key that can sign, and a records repository
    holding one record it signed. ``(url, identity)``. The offer is ON."""
    ident = new_identity()
    record = build_envelope(ident, "function_summaries", summary_overlay("zz.project"),
                            applies_to=list(APPLIES), parents=["ab" * 32])
    _work, _bare, url = make_mirror(tmp_path, "records", [record])
    monkeypatch.setattr(lists, "PROJECT_KEY", ident.public_key_hex)
    monkeypatch.setattr(lists, "PROJECT_RECORDS_URL", url)
    monkeypatch.setattr(lists, "PROJECT_SOURCE_OFFERED", True)
    return url, ident


@pytest.fixture
def social(xdg, capsys, monkeypatch):
    """Run a social command; ``(exit code, stdout, stderr, the person)``."""
    def go(*argv, terminal=True, person=None):
        monkeypatch.setattr(cli, "_is_terminal", lambda: terminal)
        person = person or _Person()
        capsys.readouterr()
        code = cli.main(list(argv), ask=person)
        said = capsys.readouterr()
        return code, said.out, said.err, person
    return go


def _follows():
    return [(f.key, f.label) for f in lists.read_follows(follows_path())]


def _sources():
    return [(s.url, s.label) for s in lists.read_sources(sources_path())]


def _offers():
    answers = lists.read_offers(offers_path()) if offers_path().exists() else {}
    return {n: a for n, a in answers.items() if n != lists.OFFER_SCHEDULED_PULL}


def _installed():
    return sorted(p.name for p in catalogue_home().rglob(f"{PREFIX}*"))


# ── the offer is off until the project has published records ────────────────

def test_the_repository_is_not_offered_yet_and_is_an_https_url():
    assert lists.PROJECT_SOURCE_OFFERED is False
    assert lists.PROJECT_RECORDS_URL == "https://github.com/iterabloom/hypergumbo-records"
    lists._check_url(lists.PROJECT_RECORDS_URL, "source")


def test_while_it_is_off_the_first_pull_asks_about_the_key_alone(
        project, social, monkeypatch, tmp_path):
    monkeypatch.setattr(lists, "PROJECT_SOURCE_OFFERED", False)
    empty = tmp_path / "empty"
    empty.mkdir()
    code, out, _err, person = social("pull", "--from-dir", str(empty),
                                     person=_Person(key="y"))
    assert code == 0 and KEY_ONLY in person.prompts
    assert not any("published overlays" in p for p in person.prompts)
    assert _sources() == [] and lists.OFFER_PROJECT_SOURCE not in _offers()
    assert "Git repository" not in out


# ── one question for the key and the repository ─────────────────────────────

def test_a_yes_follows_lists_the_repository_and_installs_in_the_same_pull(project, social):
    url, ident = project
    code, out, err, person = social("pull", "--from-git", person=_Person(both="y"))
    assert code == 0, err
    assert person.prompts[0] == BOTH.format(url=url)
    assert _follows() == [(ident.public_key_hex, lists.PROJECT_LABEL)]
    assert _sources() == [(url, lists.PROJECT_LABEL)]
    assert _offers() == {lists.OFFER_PROJECT_KEY: "yes", lists.OFFER_PROJECT_SOURCE: "yes"}
    assert f"following the project's key and reading {url}" in out
    assert len(_installed()) == 1  # the yes gave this very pull something to fetch


def test_the_question_names_the_key_the_repository_and_what_its_host_sees(project, social):
    url, ident = project
    _code, out, _err, _person = social("pull", "--from-git")
    assert ident.public_key_hex in out and url in out
    assert "sees your IP address and when you pull" in out
    assert "does not see your" in out and "which records you install" in out
    assert "`hypergumbo social unfollow KEY`" in out
    assert "`hypergumbo social sources remove URL`" in out
    assert "asked once" in out


@pytest.mark.parametrize("answer", ["", "n", "no", "maybe", EOFError()])
def test_anything_but_yes_writes_nothing_and_is_not_asked_again(project, social, answer):
    code, out, err, person = social("pull", "--from-git", person=_Person(both=answer))
    assert len(person.prompts) >= 1 and person.prompts[0].startswith("Follow the hypergumbo")
    assert _follows() == [] and _sources() == []
    assert _offers() == {lists.OFFER_PROJECT_KEY: "no", lists.OFFER_PROJECT_SOURCE: "no"}
    assert "not followed, and no source added" in out
    assert code == cli.EXIT_USAGE and "nothing to pull from" in err
    _code, _out, _err, again = social("pull", "--from-git", person=_Person(both="y"))
    assert not any(p.startswith("Follow the hypergumbo") for p in again.prompts)
    assert _follows() == [] and _sources() == []


def test_a_pull_from_a_directory_asks_the_same_question_first(project, social, tmp_path):
    url, _ident = project
    empty = tmp_path / "empty"
    empty.mkdir()
    code, _out, _err, person = social("pull", "--from-dir", str(empty),
                                      person=_Person(both="y"))
    assert code == 0 and person.prompts[0] == BOTH.format(url=url)
    assert _sources() == [(url, lists.PROJECT_LABEL)]


def test_no_terminal_is_not_asked_and_nothing_is_remembered(project, social):
    code, _out, err, person = social("pull", "--from-git", terminal=False)
    assert person.prompts == [] and _offers() == {} and _follows() == []
    assert code == cli.EXIT_USAGE and "nothing to pull from" in err
    _code, _out, _err, later = social("pull", "--from-git", person=_Person(both="y"))
    assert later.prompts and _sources()  # the person is still asked later


def test_a_scheduled_pull_asks_nothing(project, social):
    social("schedule", "on")
    _code, _out, _err, person = social("pull", "--from-git", "--scheduled")
    assert person.prompts == [] and _offers() == {} and _sources() == []


def test_a_reader_who_refuses_the_project_s_key_is_not_asked(project, social):
    _url, ident = project
    social("refuse", ident.public_key_hex)
    _code, _out, _err, person = social("pull", "--from-git")
    assert not any("published overlays" in p for p in person.prompts)
    assert _offers() == {} and _sources() == []


# ── the repository alone, for a reader who already follows the key ──────────

def _follow_by_hand(ident):
    lists.add_follow(follows_path(), ident.public_key_hex, "by hand")


def test_a_reader_who_follows_the_key_is_asked_about_the_repository_alone(project, social):
    url, ident = project
    _follow_by_hand(ident)
    code, out, err, person = social("pull", "--from-git", person=_Person(records="y"))
    assert code == 0, err
    assert person.prompts[0] == RECORDS.format(url=url)
    assert _sources() == [(url, lists.PROJECT_LABEL)]
    assert _offers() == {lists.OFFER_PROJECT_SOURCE: "yes"}
    assert "You follow the hypergumbo project's key" in out and f"reading {url}" in out
    assert "A yes lists that repository as a source" in out
    assert "sees your IP address and when you pull" in out
    assert _follows() == [(ident.public_key_hex, "by hand")]  # the reader's own line stands


def test_a_no_about_the_repository_alone_is_remembered(project, social):
    _url, ident = project
    _follow_by_hand(ident)
    _code, out, _err, person = social("pull", "--from-git")
    assert len(person.prompts) >= 1 and "no source added" in out
    assert _sources() == [] and _offers() == {lists.OFFER_PROJECT_SOURCE: "no"}
    _code, _out, _err, again = social("pull", "--from-git", person=_Person(records="y"))
    assert not any(p.startswith("Read the project's") for p in again.prompts)


def test_a_reader_who_declined_the_key_is_not_asked_about_the_repository(
        project, social, monkeypatch, tmp_path):
    """They were offered the project and said no."""
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(lists, "PROJECT_SOURCE_OFFERED", False)
    social("pull", "--from-dir", str(empty))          # the key-only question: Enter
    assert _offers() == {lists.OFFER_PROJECT_KEY: "no"}
    monkeypatch.setattr(lists, "PROJECT_SOURCE_OFFERED", True)
    _code, _out, _err, person = social("pull", "--from-dir", str(empty))
    assert not any("published overlays" in p for p in person.prompts)
    assert lists.OFFER_PROJECT_SOURCE not in _offers()


def test_a_reader_who_follows_only_someone_else_is_not_asked(project, social, tmp_path):
    lists.add_follow(follows_path(), new_identity().public_key_hex, "a colleague")
    empty = tmp_path / "empty"
    empty.mkdir()
    _code, _out, _err, person = social("pull", "--from-dir", str(empty))
    assert not any("published overlays" in p for p in person.prompts)
    assert _offers() == {}


def test_a_reader_who_already_lists_the_repository_is_not_asked(project, social):
    url, ident = project
    _follow_by_hand(ident)
    lists.add_source(sources_path(), url, "mine")
    code, _out, _err, person = social("pull", "--from-git")
    assert code == 0 and not any("published overlays" in p for p in person.prompts)
    assert _sources() == [(url, "mine")] and _offers() == {}


# ── a scheduled pull that failed is said once, at a terminal ────────────────

def _allow_and_list(social, url):
    social("schedule", "on")
    social("sources", "add", url)


def test_a_scheduled_pull_that_cannot_fetch_leaves_a_note_said_once(social, tmp_path):
    dead = f"file://{tmp_path}/gone.git"
    _allow_and_list(social, dead)
    code, out, err, _ = social("pull", "--from-git", "--scheduled", terminal=False)
    assert code == cli.EXIT_FAILED and out == "" and f"could not fetch {dead}" in err
    day, reason = lists.read_scheduled_failure(scheduled_failure_path())
    assert len(day) == 10 and reason.startswith(f"could not fetch {dead}: ")
    code, _out, err, _ = social("following")
    assert code == 0
    assert f"the last scheduled pull failed on {day}: could not fetch {dead}" in err
    assert "this is said once" in err
    assert lists.read_scheduled_failure(scheduled_failure_path()) is None
    assert "scheduled pull failed" not in social("following")[2]


def test_the_note_waits_for_a_person_at_a_terminal(social, tmp_path):
    _allow_and_list(social, f"file://{tmp_path}/gone.git")
    social("pull", "--from-git", "--scheduled", terminal=False)
    assert "scheduled pull failed" not in social("following", terminal=False)[2]
    assert lists.read_scheduled_failure(scheduled_failure_path()) is not None
    assert "scheduled pull failed" in social("following")[2]


def test_a_scheduled_pull_does_not_announce_the_note_itself(social, tmp_path):
    _allow_and_list(social, f"file://{tmp_path}/gone.git")
    social("pull", "--from-git", "--scheduled", terminal=False)
    _code, _out, err, _ = social("pull", "--from-git", "--scheduled", terminal=True)
    assert "the last scheduled pull failed" not in err
    assert lists.read_scheduled_failure(scheduled_failure_path()) is not None


def test_a_scheduled_pull_that_fetches_everything_empties_the_note(social, tmp_path):
    work = tmp_path / "late-work"
    bare = tmp_path / "late.git"
    url = f"file://{bare}"
    _allow_and_list(social, url)
    assert social("pull", "--from-git", "--scheduled", terminal=False)[0] == cli.EXIT_FAILED
    assert lists.read_scheduled_failure(scheduled_failure_path()) is not None
    work.mkdir()
    _run(work, "init", "--quiet")
    _run(work, "commit", "--quiet", "--allow-empty", "-m", "first")
    _run(tmp_path, "clone", "--quiet", "--bare", str(work), str(bare))
    assert social("pull", "--from-git", "--scheduled", terminal=False)[0] == 0
    assert lists.read_scheduled_failure(scheduled_failure_path()) is None
    assert "scheduled pull failed" not in social("following")[2]


def test_one_source_of_several_failing_is_noted_and_counted(social, tmp_path):
    _work, _bare, good = make_mirror(tmp_path, "good", [])
    social("schedule", "on")
    for url in (good, f"file://{tmp_path}/a.git", f"file://{tmp_path}/b.git"):
        social("sources", "add", url)
    assert social("pull", "--from-git", "--scheduled", terminal=False)[0] == 0
    _day, reason = lists.read_scheduled_failure(scheduled_failure_path())
    assert reason.startswith(f"could not fetch file://{tmp_path}/a.git: ")
    assert reason.endswith(" (and 1 more)")


def test_a_pull_a_person_ran_leaves_no_note(social, tmp_path):
    social("sources", "add", f"file://{tmp_path}/gone.git")
    assert social("pull", "--from-git", terminal=False)[0] == cli.EXIT_FAILED
    assert not scheduled_failure_path().exists()


def test_a_scheduled_pull_that_is_not_allowed_leaves_no_note(social, tmp_path):
    social("sources", "add", f"file://{tmp_path}/gone.git")
    assert social("pull", "--from-git", "--scheduled", terminal=False)[0] == cli.EXIT_USAGE
    assert not scheduled_failure_path().exists()


def test_a_note_that_does_not_read_stands_in_nobody_s_way(social):
    path = scheduled_failure_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[[failure\n")
    code, _out, err, _ = social("following")
    assert code == 0 and "scheduled pull failed" not in err
    assert lists.read_scheduled_failure(path) is None
    lists.clear_scheduled_failure(path)  # nothing to empty: left as it is
    assert path.read_text() == "[[failure\n"


def test_a_row_without_a_day_or_a_reason_is_no_note(xdg):
    path = scheduled_failure_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('[[failure]]\nday = "2026-12-26"\n')
    assert lists.read_scheduled_failure(path) is None
    lists.record_scheduled_failure(path, "2026-12-26", "why")
    assert lists.read_scheduled_failure(path) == ("2026-12-26", "why")


def test_the_reason_is_one_printable_line_of_bounded_length():
    assert cli._one_line("could not\nfetch \x1b[31mred\x07  bell") == "could not fetch [31mred bell"
    long = cli._one_line("x" * 1000)
    assert len(long) == 300 and long.endswith("...")
    assert cli._one_line("x" * 300) == "x" * 300


def test_a_remote_s_control_characters_do_not_reach_the_terminal(social, tmp_path, monkeypatch):
    def refuse(relays, cache, sources):
        return [mirrors.MirrorResult("file:///x.git", None, "remote: \x1b]0;owned\x07 no\nline two")], 0
    monkeypatch.setattr(mirrors, "sync_all", refuse)
    _allow_and_list(social, f"file://{tmp_path}/x.git")
    social("pull", "--from-git", "--scheduled", terminal=False)
    err = social("following")[2]
    assert "\x1b" not in err and "\x07" not in err
    assert "remote: ]0;owned no line two" in err


# ── a local copy that has grown large ───────────────────────────────────────

def test_copy_bytes_counts_every_file_and_follows_no_link(tmp_path):
    root = tmp_path / "copy"
    (root / "a" / "b").mkdir(parents=True)
    (root / "one").write_bytes(b"x" * 10)
    (root / "a" / "b" / "two").write_bytes(b"x" * 25)
    big = tmp_path / "outside"
    big.write_bytes(b"x" * 5000)
    os.symlink(big, root / "a" / "link")
    assert mirrors.copy_bytes(root) == 35 + os.lstat(root / "a" / "link").st_size
    assert mirrors.copy_bytes(tmp_path / "missing") == 0


def test_the_threshold_is_200_megabytes():
    assert mirrors.LARGE_COPY_BYTES == 200 * 1024 * 1024


def test_a_large_copy_is_said_in_one_line_and_a_small_one_is_not(social, tmp_path, monkeypatch):
    _work, _bare, url = make_mirror(tmp_path, "grown", [])
    social("sources", "add", url)
    code, _out, err, _ = social("pull", "--from-git", terminal=False)
    assert code == 0 and "note: your copy" not in err
    monkeypatch.setattr(mirrors, "LARGE_COPY_BYTES", 1)
    code, _out, err, _ = social("pull", "--from-git", terminal=False)
    assert code == 0
    [line] = [l for l in err.splitlines() if "note: your copy" in l]
    assert url in line and " MB. " in line and "no smaller download yet" in line


def test_a_scheduled_pull_does_not_say_it(social, tmp_path, monkeypatch):
    _work, _bare, url = make_mirror(tmp_path, "grown", [])
    _allow_and_list(social, url)
    monkeypatch.setattr(mirrors, "LARGE_COPY_BYTES", 1)
    code, out, err, _ = social("pull", "--from-git", "--scheduled", terminal=False)
    assert code == 0 and out == "" and err == ""


# ── nothing of the reader's home reaches the git that fetches ───────────────

def test_the_reader_s_git_attributes_do_not_rewrite_a_fetched_record(
        tmp_path, monkeypatch, xdg):
    """Control first: plain git, given that home, checks the record out with
    other bytes (re-encoded, so it no longer parses). The fetch under test,
    in the same environment, does not. A line-ending attribute would be no
    control: a record is one line with no line feed, and passes unchanged."""
    import subprocess

    from hypergumbo_social.envelope import mirror_path, serialize

    record = build_envelope(new_identity(), "function_summaries",
                            summary_overlay("zz.attr"), applies_to=list(APPLIES),
                            parents=["ab" * 32])
    _work, bare, url = make_mirror(tmp_path, "attrs", [record])
    home = tmp_path / "home"
    (home / ".config" / "git").mkdir(parents=True)
    (home / ".config" / "git" / "attributes").write_text(
        "* text working-tree-encoding=UTF-16\n")
    (home / ".netrc").write_text("machine example.invalid login a password b\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    control = tmp_path / "control"
    subprocess.run(["git", "clone", "--quiet", str(bare), str(control)], check=True,
                   env={**os.environ, "GIT_CONFIG_GLOBAL": os.devnull,
                        "GIT_CONFIG_NOSYSTEM": "1"})
    assert (control / mirror_path(record)).read_bytes() != serialize(record)
    path = mirrors.sync_mirror(url, tmp_path / "cache")
    assert (path / mirror_path(record)).read_bytes() == serialize(record)


def test_the_git_that_fetches_is_given_no_home(monkeypatch, tmp_path):
    from hypergumbo_social import zones

    seen = {}

    class _Done:
        returncode, stdout, stderr = 0, "", ""

    def fake_run(argv, **kwargs):
        seen.update(kwargs["env"])
        return _Done()

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(zones.subprocess, "run", fake_run)
    zones.mirror_git("fetch", "--quiet", "origin", "HEAD", cwd=tmp_path)
    assert seen["HOME"] == os.path.abspath(os.sep)
    assert "XDG_CONFIG_HOME" not in seen
    assert seen["GIT_CONFIG_GLOBAL"] == os.devnull and seen["GIT_CONFIG_NOSYSTEM"] == "1"


# ── changing one's mind, in either direction ────────────────────────────────

def test_follow_project_puts_the_question_again_after_a_no(project, social):
    url, ident = project
    _code, out, _err, _ = social("pull", "--from-git")           # Enter: no
    assert "`hypergumbo social follow --project` asks again" in out
    assert _follows() == [] and _sources() == []
    code, out, _err, person = social("follow", "--project", person=_Person(both="y"))
    assert code == 0 and person.prompts == [BOTH.format(url=url)]
    assert "You follow no key yet" not in out and ident.public_key_hex in out
    assert _follows() == [(ident.public_key_hex, lists.PROJECT_LABEL)]
    assert _sources() == [(url, lists.PROJECT_LABEL)]
    assert _offers() == {lists.OFFER_PROJECT_KEY: "yes", lists.OFFER_PROJECT_SOURCE: "yes"}
    code, out, _err, person = social("follow", "--project")
    assert code == 0 and person.prompts == []
    assert f"you already follow the project's key and read {url}" in out


def test_follow_project_asks_about_the_repository_alone_when_the_key_is_followed(
        project, social):
    url, ident = project
    _follow_by_hand(ident)
    lists.record_offer(offers_path(), lists.OFFER_PROJECT_SOURCE, False)  # said no before
    code, _out, _err, person = social("follow", "--project", person=_Person(records="y"))
    assert code == 0 and person.prompts == [RECORDS.format(url=url)]
    assert _sources() == [(url, lists.PROJECT_LABEL)]


def test_follow_project_without_the_offer_asks_about_the_key_alone(
        project, social, monkeypatch):
    _url, ident = project
    monkeypatch.setattr(lists, "PROJECT_SOURCE_OFFERED", False)
    code, out, _err, person = social("follow", "--project")       # Enter: no
    assert code == 0 and person.prompts == [KEY_ONLY]
    assert "not followed. `hypergumbo social follow --project` asks again" in out
    code, _out, _err, person = social("follow", "--project", person=_Person(key="y"))
    assert person.prompts == [KEY_ONLY] and _sources() == []
    assert _follows() == [(ident.public_key_hex, lists.PROJECT_LABEL)]
    code, out, _err, person = social("follow", "--project")
    assert person.prompts == [] and out.strip() == "you already follow the project's key"


def test_follow_project_needs_a_terminal_and_a_key_that_is_not_refused(project, social):
    _url, ident = project
    code, out, err, person = social("follow", "--project", terminal=False,
                                    person=_Person(both="y"))
    assert code == cli.EXIT_USAGE and out == "" and person.prompts == []
    assert "run it at a terminal" in err and _follows() == []
    social("refuse", ident.public_key_hex)
    code, _out, err, person = social("follow", "--project", person=_Person(both="y"))
    assert code == cli.EXIT_USAGE and person.prompts == [] and "refused list" in err


@pytest.mark.parametrize("command", ["follow", "unfollow"])
def test_a_key_or_project_and_not_both(project, social, command):
    _url, ident = project
    for argv in ([command], [command, ident.public_key_hex, "--project"]):
        code, _out, err, _ = social(*argv)
        assert code == cli.EXIT_USAGE and "give a KEY or --project, one of the two" in err


def test_unfollow_project_undoes_a_yes_and_removes_what_it_installed(project, social):
    url, _ident = project
    social("pull", "--from-git", person=_Person(both="y"))
    (name,) = _installed()
    code, out, _err, _ = social("unfollow", "--project", terminal=False)
    assert code == 0 and _follows() == [] and _sources() == [] and _installed() == []
    assert "unfollowed the project's key" in out and f"no longer reading {url}" in out
    assert name in out and "removed   " in out
    assert "`hypergumbo social follow --project` asks about the project again" in out
    code, out, _err, _ = social("unfollow", "--project")
    assert code == 0 and "nothing changed" in out


def test_unfollow_project_handles_a_reader_with_only_one_of_the_two(project, social):
    url, ident = project
    _follow_by_hand(ident)
    code, out, _err, _ = social("unfollow", "--project")
    assert code == 0 and _follows() == [] and "no longer reading" not in out
    lists.add_source(sources_path(), url, "mine")
    code, out, _err, _ = social("unfollow", "--project")
    assert code == 0 and _sources() == [] and "unfollowed the project's key" not in out
    assert "no installed file had to go" in out


# ── a list change takes effect at once ──────────────────────────────────────

def _one_author(social, tmp_path, name="solo"):
    """Follow a new author, pull one record of theirs from a directory."""
    from hypergumbo_social.publish import write_to_dir

    ident = new_identity()
    record = build_envelope(ident, "function_summaries", summary_overlay(f"zz.{name}"),
                            applies_to=list(APPLIES), parents=["ab" * 32])
    root = tmp_path / f"dir-{name}"
    root.mkdir()
    write_to_dir(record, root)
    social("follow", ident.public_key_hex)
    assert social("pull", "--from-dir", str(root), terminal=False)[0] == 0
    return ident, record


def test_unfollow_removes_the_author_s_files_at_once_with_no_pull(social, tmp_path):
    """The reader has no source at all: no later pull could have removed it."""
    kept, _record = _one_author(social, tmp_path, "kept")
    gone, _record = _one_author(social, tmp_path, "gone")
    assert len(_installed()) == 2
    code, out, _err, _ = social("unfollow", gone.public_key_hex)
    assert code == 0 and "unfollowed" in out and out.count("removed   ") == 1
    (left,) = _installed()
    assert left.startswith(f"{PREFIX}{kept.public_key_hex[:8]}--")


def test_unfollow_says_when_the_reader_had_vouched_for_the_file(social, tmp_path):
    ident, _record = _one_author(social, tmp_path)
    (path,) = catalogue_home().rglob(f"{PREFIX}*")
    path.write_text(path.read_text().replace("provenance: community\n", ""))
    _code, out, _err, _ = social("unfollow", ident.public_key_hex)
    assert not path.exists() and f"removed   {path} (you had vouched for it)" in out


def test_unfollow_keeps_a_file_the_reader_adopted(social, tmp_path):
    from hypergumbo_social.envelope import assertion_sha256

    ident, record = _one_author(social, tmp_path)
    assert social("adopt", assertion_sha256(record)[:12], terminal=False)[0] == 0
    _code, out, _err, _ = social("unfollow", ident.public_key_hex)
    assert len(_installed()) == 1 and "no installed file had to go" in out
    # Control: un-adopted too, nothing admits it and it goes at once.
    _code, out, _err, _ = social("unadopt", assertion_sha256(record)[:12])
    assert _installed() == [] and "removed   " in out


def test_refuse_removes_the_key_s_files_at_once(social, tmp_path):
    ident, _record = _one_author(social, tmp_path)
    code, out, _err, _ = social("refuse", ident.public_key_hex)
    assert code == 0 and _installed() == [] and "removed   " in out
    assert "next pull" not in out


def test_a_file_of_the_key_whose_record_the_store_lost_goes_too(social, tmp_path):
    import shutil

    from hypergumbo_social.paths import store_dir

    ident, _record = _one_author(social, tmp_path, "mine")
    other, _record = _one_author(social, tmp_path, "other")
    shutil.rmtree(store_dir())
    _code, out, _err, _ = social("unfollow", ident.public_key_hex)
    # Theirs goes by its name; the other author's is left: nothing here can judge it.
    (left,) = _installed()
    assert left.startswith(f"{PREFIX}{other.public_key_hex[:8]}--") and out.count("removed") == 1


def test_a_withdrawn_file_is_left_for_pull_to_judge(social, tmp_path):
    from hypergumbo_social.envelope import assertion_sha256
    from hypergumbo_social.publish import write_to_dir
    from social_helpers import retraction

    ident, record = _one_author(social, tmp_path)
    other, _record = _one_author(social, tmp_path, "other")
    (path,) = [p for p in catalogue_home().rglob(f"{PREFIX}*")
               if p.name.startswith(f"{PREFIX}{ident.public_key_hex[:8]}")]
    path.write_text(path.read_text().replace("provenance: community\n", ""))  # vouched
    from hypergumbo_social.paths import locked_path

    lists.add_locked(locked_path(), path.name)
    root = tmp_path / "withdrawal"
    root.mkdir()
    write_to_dir(retraction(ident, assertion_sha256(record)), root)
    social("pull", "--from-dir", str(root), terminal=False)
    assert path.exists()                       # pull's rule: only a locked file stays
    social("unfollow", other.public_key_hex)   # some other list change
    assert path.exists()
