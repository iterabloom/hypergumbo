# SPDX-License-Identifier: AGPL-3.0-or-later
"""follows.toml, relays.toml and sources.toml: add, duplicate, remove, unknown, malformed, list."""

from __future__ import annotations

import pytest

from hypergumbo_social.lists import (
    Follow,
    ListError,
    Relay,
    Source,
    add_follow,
    add_relay,
    add_source,
    is_onion_v3,
    read_follows,
    read_relays,
    read_sources,
    remove_follow,
    remove_relay,
    remove_source,
)

from social_helpers import onion

KEY_A, KEY_B = "a" * 64, "b" * 64


def test_follow_add_duplicate_relabel_remove_and_list(tmp_path):
    path = tmp_path / "follows.toml"
    assert read_follows(path) == []
    assert add_follow(path, KEY_A, "alice") is True
    assert add_follow(path, KEY_A.upper()) is False          # duplicate, case-folded
    assert add_follow(path, KEY_B, "bob \"the\" builder") is True
    assert add_follow(path, KEY_A, "alice2") is False         # relabel, not new
    assert read_follows(path) == [Follow(KEY_A, "alice2"), Follow(KEY_B, 'bob "the" builder')]
    remove_follow(path, KEY_A)
    assert read_follows(path) == [Follow(KEY_B, 'bob "the" builder')]


def test_unknown_unfollow_and_malformed_key_are_errors(tmp_path):
    path = tmp_path / "follows.toml"
    with pytest.raises(ListError, match="not following"):
        remove_follow(path, KEY_A)
    with pytest.raises(ListError, match="64 hex"):
        add_follow(path, "abc")


@pytest.mark.parametrize("text,match", [
    ("[[follow]]\nkey = \"nope\"\n", "malformed key"),
    ("follow = 3\n", "entries expected"),
    ("[[follow\n", "not valid TOML"),
])
def test_corrupt_follows_file_is_refused(tmp_path, text, match):
    path = tmp_path / "follows.toml"
    path.write_text(text)
    with pytest.raises(ListError, match=match):
        read_follows(path)


def test_relay_add_duplicate_mirror_change_remove_and_list(tmp_path):
    path = tmp_path / "relays.toml"
    a, b = onion(), onion()
    assert add_relay(path, a) is True                          # publish-only
    assert add_relay(path, a.upper()) is False
    assert add_relay(path, b, "https://example.org/b.git") is True
    assert add_relay(path, a, "file:///tmp/a.git") is False    # mirror replaced
    assert read_relays(path) == [Relay(a, "file:///tmp/a.git"),
                                 Relay(b, "https://example.org/b.git")]
    remove_relay(path, a)
    assert read_relays(path) == [Relay(b, "https://example.org/b.git")]
    with pytest.raises(ListError, match="not in the relay list"):
        remove_relay(path, a)


@pytest.mark.parametrize("mirror", ["http://example.org/x.git", "ssh://x/y", "git@x:y"])
def test_non_https_mirror_is_refused(tmp_path, mirror):
    with pytest.raises(ListError, match="https"):
        add_relay(tmp_path / "relays.toml", onion(), mirror)


def test_onion_checks(tmp_path):
    good = onion()
    assert is_onion_v3(good)
    bad_checksum = ("b" if good[0] == "a" else "a") + good[1:]
    for bad in ["example.com", good[:-7] + ".com", good[1:], good.upper(),
                "1" * 56 + ".onion", bad_checksum]:
        assert not is_onion_v3(bad), bad
    with pytest.raises(ListError, match="v3 onion"):
        add_relay(tmp_path / "relays.toml", "bad.onion")


@pytest.mark.parametrize("text,match", [
    ("[[relay]]\naddress = \"x.onion\"\n", "malformed onion"),
])
def test_corrupt_relays_file_is_refused(tmp_path, text, match):
    path = tmp_path / "relays.toml"
    path.write_text(text)
    with pytest.raises(ListError, match=match):
        read_relays(path)


def test_relay_file_with_bad_mirror_is_refused(tmp_path):
    path = tmp_path / "relays.toml"
    path.write_text(f"[[relay]]\naddress = \"{onion()}\"\nmirror = \"http://x\"\n")
    with pytest.raises(ListError, match="https"):
        read_relays(path)


def test_source_add_duplicate_relabel_remove_and_list(tmp_path):
    path = tmp_path / "sources.toml"
    a, b = "https://example.org/a.git", "file:///srv/b.git"
    assert read_sources(path) == []
    assert add_source(path, a) is True
    assert add_source(path, f" {a} ") is False                 # same URL, listed once
    assert add_source(path, b, "bee") is True
    assert add_source(path, a, "the a project") is False       # relabel, not new
    assert add_source(path, a) is False                        # no label: label kept
    assert read_sources(path) == [Source(a, "the a project"), Source(b, "bee")]
    remove_source(path, a)
    assert read_sources(path) == [Source(b, "bee")]
    with pytest.raises(ListError, match="not in the source list"):
        remove_source(path, a)


@pytest.mark.parametrize("url", ["http://example.org/x.git", "git://x/y", "ssh://x/y",
                                 "git@x:y", "ext::sh -c id", "/srv/x.git", ""])
def test_a_source_url_must_be_https_or_file(tmp_path, url):
    path = tmp_path / "sources.toml"
    with pytest.raises(ListError, match=r"source .* must be an https"):
        add_source(path, url)
    assert not path.exists()
    path.write_text(f"[[source]]\nurl = \"{url}\"\n")          # edited by hand
    with pytest.raises(ListError, match=r"source .* must be an https"):
        read_sources(path)
