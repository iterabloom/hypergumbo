# SPDX-License-Identifier: AGPL-3.0-or-later
"""Git sources: read like a relay's mirror, trusted no more, never written to."""

from __future__ import annotations

import subprocess

import pytest

from hypergumbo_social import cli, mirrors, zones
from hypergumbo_social.envelope import build_envelope, mirror_path, serialize
from hypergumbo_social.lists import Relay, Source
from hypergumbo_social.mirrors import mirror_cache, sync_all
from hypergumbo_social.paths import catalogue_home, relays_path

from social_helpers import APPLIES, clean_scan, new_identity, onion, summary_overlay
from test_mirrors import _run, add_commit, make_mirror


@pytest.fixture(autouse=True)
def _no_gitleaks(monkeypatch):
    monkeypatch.setattr("hypergumbo_social.secret_scan.gitleaks_scan", clean_scan)


def run(capsys, *argv, ask=lambda prompt: "n"):
    code = cli.main(list(argv), ask=ask)
    out = capsys.readouterr()
    return code, out.out, out.err


def _env(fn, ident=None):
    return build_envelope(ident or new_identity(), "function_summaries",
                          summary_overlay(fn), applies_to=APPLIES, parents=["ab" * 32])


def _installed():
    return sorted((catalogue_home() / "function_summaries.d").glob("00-social--*"))


def _refs(repo):
    return subprocess.run(["git", "for-each-ref"], cwd=repo, check=True,
                          capture_output=True, text=True).stdout


# -- syncing ---------------------------------------------------------------

def test_sources_and_relay_mirrors_sync_together_each_url_once(tmp_path, monkeypatch):
    _, _, relay_url = make_mirror(tmp_path, "relay", [_env("zz.a")])
    _, _, source_url = make_mirror(tmp_path, "source", [_env("zz.b")])
    asked = []
    real = mirrors.sync_mirror
    monkeypatch.setattr(mirrors, "sync_mirror",
                        lambda url, cache: asked.append(url) or real(url, cache))
    cache = tmp_path / "cache"
    results, ok = sync_all(
        [Relay(onion(), relay_url), Relay(onion()), Relay(onion(), relay_url)], cache,
        [Source(source_url), Source(relay_url, "the same repository")])
    assert asked == [relay_url, source_url] == [r.url for r in results]
    assert ok == 2 and [r.path for r in results] == [
        mirror_cache(cache, relay_url), mirror_cache(cache, source_url)]


def test_one_answering_source_is_enough(tmp_path):
    _, _, url = make_mirror(tmp_path, "up", [_env("zz.a")])
    dead = f"file://{tmp_path}/missing.git"
    results, ok = sync_all([Relay(onion(), dead)], tmp_path / "cache", [Source(url)])
    assert ok == 1 and [r.path is None for r in results] == [True, False]


def test_a_source_that_rewrote_its_history_is_refused_and_its_cache_kept(tmp_path):
    kept = _env("zz.a")
    work, _, _ = make_mirror(tmp_path, "s", [kept])
    source, cache = Source(f"file://{work}"), tmp_path / "cache"
    assert sync_all([], cache, [source])[1] == 1
    _run(work, "commit", "--quiet", "--amend", "--allow-empty", "-m", "rewritten")
    (result,), ok = sync_all([], cache, [source])
    assert ok == 0 and "history was rewritten" in result.detail
    assert (mirror_cache(cache, source.url) / mirror_path(kept)).is_file()


@pytest.mark.parametrize("url", ["http://x.invalid/s.git", "git://x.invalid/s.git",
                                 "ssh://x.invalid/s.git", "ext::sh -c true"])
def test_git_itself_refuses_other_protocols_for_a_source(tmp_path, url):
    """Even for a Source that never passed the list's URL check."""
    (result,), ok = sync_all([], tmp_path / "cache", [Source(url)])
    assert ok == 0 and "not allowed" in result.detail


# -- commands --------------------------------------------------------------

def test_sources_add_list_remove(xdg, capsys):
    url = "https://example.org/overlays.git"
    assert run(capsys, "sources", "add", url)[1].strip() == "added"
    assert run(capsys, "sources", "list")[1].strip() == url
    assert run(capsys, "sources", "add", url, "--label", "ours")[1].strip() == "already listed"
    assert run(capsys, "sources", "list")[1].strip() == f"{url}  ours"
    assert run(capsys, "sources", "remove", url)[1].strip() == "removed"
    code, _, err = run(capsys, "sources", "remove", url)
    assert code == 2 and "not in the source list" in err
    code, _, err = run(capsys, "sources", "add", "http://example.org/overlays.git")
    assert code == 2 and "must be an https" in err


def test_pull_with_nothing_to_read_from_names_both_commands(xdg, capsys):
    run(capsys, "relays", "add", onion())                      # publish-only
    code, _, err = run(capsys, "pull", "--from-git")
    assert code == 2
    assert "social relays add" in err and "--mirror" in err and "social sources add" in err


def test_pull_reports_a_dead_source(xdg, tmp_path, capsys):
    url = f"file://{tmp_path}/gone.git"
    run(capsys, "sources", "add", url)
    code, _, err = run(capsys, "pull", "--from-git")
    assert code == 1 and url in err and "no mirror or source could be fetched" in err


def test_listing_a_source_trusts_nobody_in_it(xdg, tmp_path, capsys):
    author = new_identity()
    _, _, url = make_mirror(tmp_path, "s", [_env("zz.a", author), _env("zz.b")])
    run(capsys, "sources", "add", url)
    code, out, _ = run(capsys, "pull", "--from-git")
    assert code == 0 and "0 installed" in out and "2 from authors you do not follow" in out
    assert _installed() == []
    run(capsys, "follow", author.public_key_hex)
    code, out, _ = run(capsys, "pull", "--from-git")
    assert code == 0 and "1 installed" in out and "1 from authors you do not follow" in out
    (path,) = _installed()
    assert "provenance: community" in path.read_text()


def test_records_from_a_source_are_verified_like_a_mirrors(xdg, tmp_path, capsys):
    author = new_identity()
    good, tampered, moved, linked, big = (
        _env(f"zz.{n}", author) for n in ("good", "tampered", "moved", "linked", "big"))
    work, _, _ = make_mirror(tmp_path, "s", [good])
    feeds = work / mirror_path(good).rpartition("/")[0]
    (work / mirror_path(tampered)).write_bytes(
        serialize({**tampered, "payload": summary_overlay("zz.evil")}))
    (feeds / ("0" * 64 + ".json")).write_bytes(serialize(moved))
    outside = tmp_path / "outside.json"
    outside.write_bytes(serialize(linked))
    (work / mirror_path(linked)).symlink_to(outside)
    (work / mirror_path(big)).write_bytes(serialize(big) + b" " * 65536)
    add_commit(work, [])
    run(capsys, "sources", "add", f"file://{work}")
    run(capsys, "follow", author.public_key_hex)
    code, out, err = run(capsys, "pull", "--from-git")
    assert code == 0 and "1 installed" in out and "4 rejected" in out
    (path,) = _installed()
    assert "zz.good" in path.read_text()
    for reason in ("wrong path for its content", "not a regular file", "larger than"):
        assert reason in err


def test_a_source_is_only_ever_read(xdg, tmp_path, capsys, monkeypatch):
    work, bare, url = make_mirror(tmp_path, "s", [_env("zz.a")])
    commands = []
    real = zones.mirror_git
    monkeypatch.setattr(zones, "mirror_git",
                        lambda *a, **k: commands.append(a[0]) or real(*a, **k))
    before = _refs(bare)
    run(capsys, "sources", "add", url)
    for _ in range(2):                                         # clone, then fetch
        assert run(capsys, "pull", "--from-git")[0] == 0
    assert _refs(bare) == before
    assert set(commands) == {"clone", "fetch", "merge-base", "reset"}

    # Publishing over the onion router goes to relays; a listed source is not one.
    run(capsys, "init")
    overlay = tmp_path / "o.yaml"
    overlay.write_text(summary_overlay("zz.mine"))
    code, _, err = run(capsys, "publish", str(overlay), "--family", "function_summaries",
                       "--applies-to", "convention:python", "--via-onion", "--yes")
    assert code == 2 and "relay list is empty" in err


def test_contribute_through_a_checkout_and_pull_it_back(xdg, tmp_path, capsys, monkeypatch):
    """The README's contribution steps, with no relay listed anywhere."""
    monkeypatch.setattr("hypergumbo_social.publish.send_via_tor",
                        lambda *a, **k: pytest.fail("sent something"))
    run(capsys, "init")
    me = run(capsys, "whoami")[1].splitlines()[0]
    checkout, _, _ = make_mirror(tmp_path, "s", [_env("zz.other")])
    overlay = tmp_path / "o.yaml"
    overlay.write_text(summary_overlay("zz.mine"))
    args = ("publish", str(overlay), "--family", "function_summaries",
            "--applies-to", "convention:python", "--to-dir", str(checkout))
    assert run(capsys, *args)[0] == 1                          # asked, declined
    assert not (checkout / "feeds" / me).exists()
    code, out, _ = run(capsys, *args, ask=lambda p: "y")
    assert code == 0 and "secret scan: gitleaks found nothing" in out
    (record,) = (checkout / "feeds" / me).glob("*.json")
    assert f"wrote: {record}" in out
    add_commit(checkout, [])                                   # the project merged it

    run(capsys, "sources", "add", f"file://{checkout}")
    run(capsys, "follow", me)
    code, out, _ = run(capsys, "pull", "--from-git")
    assert code == 0 and "1 installed" in out and not relays_path().exists()
    (path,) = _installed()
    assert "zz.mine" in path.read_text()
