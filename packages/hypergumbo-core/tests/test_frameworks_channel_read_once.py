# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/framework_patterns.py
"""The user's frameworks channel is not parsed again for every definition asked for.

A file in ``frameworks.d`` names its framework by its ``id:`` line as well as
by its file name, so asking for one framework's definition has to look at
every file of the channel. One command asks for hundreds of definitions. When
each ask parsed every file, 1,000 shared files made ``sketch`` on a 17-line
repository take 274 s where it takes 7 s with none.

Which id a file declares does not depend on the ask. It is read once per
file; an ask then parses only the files it wants. A file that changed is
read again, and a file that does not parse is refused on every ask.

The listing of the channel is kept too, while its directory has not changed:
listing 1,000 files and checking each on disk for each of 1,118 asks was 11 s
of a 17 s ``sketch``. A directory that changed under two seconds ago is listed
on every ask (the tests above the line "a settled channel" all run in that
state, since they have just written their files).
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from hypergumbo_core import framework_patterns as fp
from hypergumbo_core.framework_patterns import clear_pattern_cache
from hypergumbo_core.yaml_catalogs import CatalogueError

_FILE = ("provenance: community\nid: {id}\nlanguage: python\n"
         "patterns:\n  - concept: route\n    decorator: '^zz{n}$'\n")


@pytest.fixture
def channel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("CONFIG", "CACHE", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    directory = tmp_path / "config" / "hypergumbo" / "frameworks.d"
    directory.mkdir(parents=True)
    clear_pattern_cache()
    yield directory
    clear_pattern_cache()


@pytest.fixture
def parses(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Every channel file the module parses, in order."""
    seen: list[Path] = []
    real = fp.read_catalogue_yaml

    def counting(path: Path, **kwargs: object) -> object:
        seen.append(Path(path))
        return real(path, **kwargs)

    monkeypatch.setattr(fp, "read_catalogue_yaml", counting)
    return seen


def _fill(channel: Path, count: int, framework: str = "zzfw") -> list[Path]:
    paths = []
    for n in range(count):
        path = channel / f"00-shared-{n:03d}.yaml"
        path.write_text(_FILE.format(id=framework, n=n))
        paths.append(path)
    return paths


def test_asks_for_other_frameworks_parse_each_file_once_in_all(
    channel: Path, parses: list[Path],
) -> None:
    files = _fill(channel, 20)
    for asked in ("alpha", "beta", "gamma", "delta", "epsilon"):
        assert fp._user_framework_files({asked}) == ([], [])
    assert sorted(parses) == files  # 20 parses for 5 asks, not 100


def test_the_wanted_files_are_still_found_by_their_id(
    channel: Path, parses: list[Path],
) -> None:
    files = _fill(channel, 3)
    (channel / "50-other.yaml").write_text(_FILE.format(id="elsewhere", n=9))
    own, community = fp._user_framework_files({"zzfw"})
    assert own == [] and [path for path, _data in community] == files
    assert all(data["id"] == "zzfw" for _path, data in community)


def test_a_file_is_found_by_its_name_when_it_declares_no_id(channel: Path) -> None:
    path = channel / "inhouse.yaml"
    path.write_text("language: python\npatterns: []\n")
    own, community = fp._user_framework_files({"inhouse"})
    assert [p for p, _d in own] == [path] and community == []
    assert fp._user_framework_files({"other"}) == ([], [])


def test_an_id_that_is_not_text_names_nothing(channel: Path) -> None:
    (channel / "odd.yaml").write_text("id: [a, b]\nlanguage: python\npatterns: []\n")
    assert fp._user_framework_files({"a"}) == ([], [])
    assert [p.name for p, _d in fp._user_framework_files({"odd"})[0]] == ["odd.yaml"]


def test_a_changed_file_is_read_again(channel: Path, parses: list[Path]) -> None:
    (path,) = _fill(channel, 1)
    assert fp._user_framework_files({"renamed"}) == ([], [])
    path.write_text(_FILE.format(id="renamed", n=0))
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    _own, community = fp._user_framework_files({"renamed"})
    assert [p for p, _d in community] == [path]


def test_a_replaced_file_is_read_again(channel: Path) -> None:
    """Installed by rename, as ``social pull`` does: a new inode."""
    (path,) = _fill(channel, 1)
    assert fp._user_framework_files({"zzfw"})[1]
    stat = path.stat()
    fresh = channel / ".incoming"
    fresh.write_text(_FILE.format(id="else", n=0))
    os.utime(fresh, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    os.replace(fresh, path)
    assert fp._user_framework_files({"zzfw"}) == ([], [])
    assert [p for p, _d in fp._user_framework_files({"else"})[1]] == [path]


def test_a_file_that_does_not_parse_is_refused_on_every_ask(channel: Path) -> None:
    _fill(channel, 2)
    (channel / "99-broken.yaml").write_text("id: [unclosed\n")
    for asked in ("alpha", "zzfw"):
        with pytest.raises(CatalogueError, match=r"99-broken\.yaml"):
            fp._user_framework_files({asked})


def test_clearing_the_pattern_cache_forgets_the_ids(
    channel: Path, parses: list[Path],
) -> None:
    _fill(channel, 2)
    fp._user_framework_files({"alpha"})
    clear_pattern_cache()
    fp._user_framework_files({"alpha"})
    assert len(parses) == 4 and fp._DECLARED_IDS


def test_loading_many_definitions_parses_the_channel_once(
    channel: Path, parses: list[Path],
) -> None:
    """Through the loader the commands call, for ids hypergumbo ships."""
    files = _fill(channel, 10)
    for framework in ("flask", "django", "fastapi", "express", "spring-boot"):
        fp.load_framework_patterns(framework)
    assert sorted(p for p in parses if p.parent == channel) == files


# ── a settled channel: the listing is kept ───────────────────────────────────

def _settle(channel: Path, seconds_ago: int = 60) -> None:
    """Date the directory's last change well before now."""
    then = time.time_ns() - seconds_ago * 1_000_000_000
    os.utime(channel, ns=(then, then))


@pytest.fixture
def listings(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """One entry per listing of a channel directory."""
    from hypergumbo_core import catalogue_home

    seen: list[str] = []
    real = catalogue_home.user_channel_files

    def counting(family: str, *args: object, **kwargs: object) -> list[Path]:
        seen.append(family)
        return real(family, *args, **kwargs)

    monkeypatch.setattr(catalogue_home, "user_channel_files", counting)
    return seen


def test_a_settled_channel_is_listed_once_for_many_asks(
    channel: Path, listings: list[str], parses: list[Path],
) -> None:
    files = _fill(channel, 5)
    _settle(channel)
    for asked in ("alpha", "beta", "gamma", "zzfw"):
        fp._user_framework_files({asked})
    assert listings == ["frameworks"]
    # each file once for its id, then the five wanted files for "zzfw"
    assert sorted(parses) == sorted(files * 2)


def test_a_channel_that_just_changed_is_listed_on_every_ask(
    channel: Path, listings: list[str],
) -> None:
    _fill(channel, 2)
    for asked in ("alpha", "beta", "gamma"):
        fp._user_framework_files({asked})
    assert listings == ["frameworks"] * 3 and not fp._CHANNEL_IDS


def test_a_file_added_to_a_settled_channel_is_found(
    channel: Path, listings: list[str],
) -> None:
    _fill(channel, 2)
    _settle(channel)
    assert fp._user_framework_files({"late"}) == ([], [])
    added = channel / "70-late.yaml"
    added.write_text(_FILE.format(id="late", n=7))  # the directory's time moves to now
    assert [p for p, _d in fp._user_framework_files({"late"})[1]] == [added]
    assert listings == ["frameworks"] * 2


def test_a_file_removed_from_a_settled_channel_is_gone(channel: Path) -> None:
    first, second = _fill(channel, 2)
    _settle(channel)
    assert [p for p, _d in fp._user_framework_files({"zzfw"})[1]] == [first, second]
    second.unlink()
    assert [p for p, _d in fp._user_framework_files({"zzfw"})[1]] == [first]


def test_clearing_the_pattern_cache_forgets_the_listing(
    channel: Path, listings: list[str],
) -> None:
    _fill(channel, 2)
    _settle(channel)
    fp._user_framework_files({"alpha"})
    assert fp._CHANNEL_IDS
    clear_pattern_cache()
    assert not fp._CHANNEL_IDS
    fp._user_framework_files({"alpha"})
    assert listings == ["frameworks"] * 2


def test_a_wanted_file_s_rows_are_read_again_from_a_kept_listing(channel: Path) -> None:
    """The listing keeps names and ids, never rows: a reader who removes the
    provenance line (vouching for the file) is seen at the next ask."""
    (path,) = _fill(channel, 1)
    _settle(channel)
    assert [p for p, _d in fp._user_framework_files({"zzfw"})[1]] == [path]
    kept_time = channel.stat().st_mtime_ns
    path.write_text(_FILE.format(id="zzfw", n=0).replace("provenance: community\n", ""))
    assert channel.stat().st_mtime_ns == kept_time  # rewritten in place
    own, community = fp._user_framework_files({"zzfw"})
    assert [p for p, _d in own] == [path] and community == []


def test_an_id_rewritten_in_place_waits_for_a_change_to_the_directory(channel: Path) -> None:
    """THE STATED LIMIT of a kept listing: the directory's time does not move
    when a file is rewritten under its own name."""
    (path,) = _fill(channel, 1)
    _settle(channel)
    fp._user_framework_files({"zzfw"})
    path.write_text(_FILE.format(id="renamed", n=0))
    assert fp._user_framework_files({"renamed"}) == ([], [])
    clear_pattern_cache()
    assert [p for p, _d in fp._user_framework_files({"renamed"})[1]] == [path]


def test_no_channel_directory_is_no_files(channel: Path) -> None:
    channel.rmdir()
    assert fp._user_framework_files({"flask"}) == ([], [])
    assert fp._channel_declared_ids() == []


def test_a_family_with_no_channel_has_no_channel_directory(channel: Path) -> None:
    from hypergumbo_core.catalogue_home import user_channel_dir, user_channel_files

    assert user_channel_dir("frameworks") == channel
    assert user_channel_dir("no-such-family") is None
    assert user_channel_files("no-such-family") == []
