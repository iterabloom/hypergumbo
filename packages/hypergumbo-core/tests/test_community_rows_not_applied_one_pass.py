# SPDX-License-Identifier: AGPL-3.0-or-later
"""The count of community I/O rows not applied is made in one pass.

``community_rows_not_applied`` feeds the notice a run prints for community
overlay files whose rows found their name already held. It keeps the held
names running, one set per language, instead of asking ``load_catalog`` for
the catalogue before each file, which read every earlier file again for
each one: with a thousand pulled files `verify-claims` on a 17-line
repository did not finish in ten minutes.

Here: the one-pass count equals the replay it stands for, on drawn lists of
files (own and community, five languages, names that collide with each
other and with shipped rows); it refuses what the replay refuses, when it
would; and it asks for a language's catalogue once, however many files.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from hypergumbo_core import io_boundary
from hypergumbo_core.io_boundary import (
    IoPrimitiveOverlayError,
    community_rows_not_applied,
    load_catalog,
    load_overlay_catalog,
    overlay_declares_community,
)


def _by_replaying_the_whole_load(paths: "list[Path]") -> "dict[Path, int]":
    """The definition: for each community file, the catalogue loaded from the
    files before it, and the file's rows whose name that catalogue holds."""
    out: "dict[Path, int]" = {}
    for index, path in enumerate(paths):
        if not overlay_declares_community(path):
            continue
        overlay = load_overlay_catalog(path)
        held = {p.qualified_name
                for p in load_catalog(overlay.language, paths[:index]).primitives}
        count = sum(1 for p in overlay.primitives if p.qualified_name in held)
        if count:
            out[path] = count
    return out


# Names that collide: with each other across files, and with rows hypergumbo
# ships (os.remove in Python; fs.writeFileSync in JavaScript, which
# TypeScript reads; java.io.File.delete in Java, which Kotlin reads).
_NAMES = [("os", "remove"), ("fs", "writeFileSync"), ("java.io.File", "delete"),
          ("zz", "put"), ("zz", "get"), ("frobnet", "post"), ("frobnet", "send")]
_LANGUAGES = ["python", "javascript", "typescript", "java", "kotlin"]
_files = st.lists(
    st.tuples(st.booleans(), st.sampled_from(_LANGUAGES),
              st.lists(st.sampled_from(_NAMES), min_size=1, max_size=3, unique=True),
              st.sampled_from(["fs_write", "net_send", "logging"])),
    min_size=0, max_size=9)


def _write(directory: Path, drawn) -> "list[Path]":
    paths = []
    for number, (community, language, names, boundary) in enumerate(drawn):
        rows = "".join(f"  - {{module: {module}, functions: [{function}]}}\n"
                       for module, function in names)
        path = directory / f"{number:02d}.yaml"
        path.write_text(("provenance: community\n" if community else "")
                        + f"language: {language}\n{boundary}:\n{rows}")
        paths.append(path)
    return paths


@settings(max_examples=60, deadline=None,
          suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large])
@given(drawn=_files)
def test_the_one_pass_count_is_the_replays_count(drawn) -> None:
    with tempfile.TemporaryDirectory() as directory:
        paths = _write(Path(directory), drawn)
        assert community_rows_not_applied(paths) == _by_replaying_the_whole_load(paths)


def test_the_property_meets_files_that_are_counted(tmp_path: Path) -> None:
    """Control: the drawn space holds cases where rows are and are not
    applied, in a language read through another's catalogue and through
    an earlier file of the reader's own."""
    paths = _write(tmp_path, [
        (False, "java", [("zz", "put")], "fs_write"),
        (True, "kotlin", [("zz", "put"), ("zz", "get")], "fs_write"),          # zz.put held
        (True, "typescript", [("fs", "writeFileSync")], "logging"),            # shipped row
        (True, "python", [("frobnet", "post")], "net_send"),                   # new name
        (True, "python", [("frobnet", "post"), ("os", "remove")], "logging"),  # both held
        (True, "python", [("zz", "put")], "fs_write"),          # held in java, not python
    ])
    assert community_rows_not_applied(paths) == {paths[1]: 1, paths[2]: 1, paths[4]: 2}
    assert _by_replaying_the_whole_load(paths) == {paths[1]: 1, paths[2]: 1, paths[4]: 2}


_UNKNOWN = "language: klingon\nfs_write:\n  - {module: zz, functions: [put]}\n"
_COMMUNITY = "provenance: community\nlanguage: python\nfs_write:\n  - {module: zz, functions: [put]}\n"


def test_a_file_of_no_known_language_before_a_community_file_is_refused(
        tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text(_UNKNOWN)
    (tmp_path / "b.yaml").write_text(_COMMUNITY)
    paths = [tmp_path / "a.yaml", tmp_path / "b.yaml"]
    for count in (community_rows_not_applied, _by_replaying_the_whole_load):
        with pytest.raises(IoPrimitiveOverlayError, match="klingon"):
            count(paths)


def test_a_file_after_the_last_community_file_is_not_read(tmp_path: Path) -> None:
    """As in the replay: the files before a community file are what it reads."""
    (tmp_path / "a.yaml").write_text(_COMMUNITY)
    (tmp_path / "b.yaml").write_text(_UNKNOWN)
    paths = [tmp_path / "a.yaml", tmp_path / "b.yaml"]
    assert community_rows_not_applied(paths) == _by_replaying_the_whole_load(paths) == {}


def test_a_languages_catalogue_is_asked_for_once_however_many_files(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The guard on the cost: forty community files, one load of the
    language's catalogue, and each file read a fixed number of times."""
    paths = _write(tmp_path, [(True, "python", [("zz", f"f{n}"), ("os", "remove")], "fs_write")
                              for n in range(40)])
    loads, reads = [], []
    real_load, real_read = io_boundary.load_catalog, io_boundary.load_overlay_catalog
    monkeypatch.setattr(io_boundary, "load_catalog",
                        lambda *a, **k: (loads.append(a), real_load(*a, **k))[1])
    monkeypatch.setattr(io_boundary, "load_overlay_catalog",
                        lambda *a, **k: (reads.append(a), real_read(*a, **k))[1])
    counted = community_rows_not_applied(paths)
    assert counted == dict.fromkeys(paths, 1)              # os.remove, every time
    assert len(loads) == 1 and loads[0][1] == []
    # Each of the forty at most twice (as itself, and as a file before the
    # next one); the language's shipped overlays are read by the one load.
    ours = [read[0] for read in reads if read[0] in paths]
    assert len(ours) <= 2 * len(paths)
