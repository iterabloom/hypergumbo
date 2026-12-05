# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo_core.jank.space``: sizes, package keys and lineage by replay.

The fixture repositories have a known move, split and merge, written before
the lineage rule was coded (ADR-0065 §5): this is where the view can most
easily mislead.
"""
from __future__ import annotations

from hypergumbo_core.jank import history, space
from hypergumbo_core.jank.history import Commit, FileChange
from hypergumbo_core.jank.space import Rows


def _replay(repo, **kwargs):
    commits = history.read_history(repo.root)
    return commits, space.replay(commits, **kwargs)


def _git_line_counts(repo) -> dict[str, int]:
    """Each tracked file's line count as git counts lines (a last line without newline counts)."""
    counts = {}
    for path in repo.git("ls-files", "-z").split("\0"):
        if not path:
            continue
        data = (repo.root / path).read_bytes()
        counts[path] = 0 if b"\0" in data else len(data.splitlines())
    return counts


def test_the_size_at_head_is_every_tracked_files_line_count(git_repo) -> None:
    git_repo.lines("a/one.py", 12)
    git_repo.lines("b/two.txt", 3)
    git_repo.write_bytes("b/bin.dat", b"\x00\x00")
    git_repo.commit()
    git_repo.move("a/one.py", "c/one.py")
    git_repo.write("b/two.txt", "a\nb")  # no final newline
    git_repo.commit()
    git_repo.write("c/one.py", "".join(f"x{i}\n" for i in range(5)) + "tail\n")
    git_repo.remove("b/bin.dat")
    git_repo.commit()
    _, result = _replay(git_repo)
    assert result.sizes == _git_line_counts(git_repo) == {
        "b/two.txt": 2, "c/one.py": 6,
    }


def test_package_keys_python_packages_then_directory_depth(git_repo) -> None:
    git_repo.write("src/app/__init__.py", "")
    git_repo.lines("src/app/core.py", 4)
    git_repo.write("src/app/sub/__init__.py", "")
    git_repo.lines("src/app/sub/deep.py", 2)
    git_repo.lines("src/app/data/table.yaml", 3)  # no __init__: nearest package
    git_repo.lines("docs/guide/part/one.md", 5)
    git_repo.lines("README.md", 1)
    git_repo.commit()
    _, result = _replay(git_repo, snapshot_at=[0])
    assert result.file_keys == {
        "src/app/__init__.py": "src/app",
        "src/app/core.py": "src/app",
        "src/app/data/table.yaml": "src/app",
        "src/app/sub/__init__.py": "src/app/sub",
        "src/app/sub/deep.py": "src/app/sub",
        "docs/guide/part/one.md": "docs/guide",
        "README.md": ".",
    }
    assert result.snapshots[0] == {
        "src/app": 7, "src/app/sub": 2, "docs/guide": 5, ".": 1,
    }
    assert space.fallback_key("a/b/c/d.txt", 1) == "a"


def test_an_init_file_arriving_or_leaving_rekeys_the_files_under_it(git_repo) -> None:
    git_repo.lines("lib/tools/x.py", 6)
    git_repo.commit()
    git_repo.write("lib/tools/__init__.py", "")
    git_repo.commit()
    git_repo.remove("lib/tools/__init__.py")
    git_repo.commit()
    git_repo.write("__init__.py", "")  # a package at the repository root
    git_repo.commit()
    _, result = _replay(git_repo, snapshot_at=[-1, 0, 1, 2, 3])
    assert result.snapshots[-1] == {}
    assert result.snapshots[0] == {"lib/tools": 6}  # depth 2 by directory
    assert result.snapshots[1] == {"lib/tools": 6}  # now a package, same name
    assert result.snapshots[2] == {"lib/tools": 6}
    assert result.snapshots[3] == {".": 6}
    assert result.keys[1] == ("lib/tools",)
    assert result.first_seen == {"lib/tools": 0, ".": 3}


def _package(repo, name: str, files: int, lines: int = 10) -> None:
    repo.write(f"{name}/__init__.py", "")
    for i in range(files):
        repo.lines(f"{name}/m{i}.py", lines, tag=f"{name}{i}_")


def _move_files(repo, src: str, dst: str, names: list[str]) -> None:
    for name in names:
        repo.move(f"{src}/{name}", f"{dst}/{name}")


def test_a_whole_package_moving_to_a_new_name_is_one_row(git_repo) -> None:
    _package(git_repo, "old", 3)
    git_repo.commit()
    git_repo.lines("old/m0.py", 12, tag="old0_")  # churn before the move
    git_repo.commit()
    _move_files(git_repo, "old", "new", ["__init__.py", "m0.py", "m1.py", "m2.py"])
    git_repo.commit()
    git_repo.lines("new/m1.py", 11, tag="old1_")  # churn after the move
    git_repo.commit()
    commits, result = _replay(git_repo)
    (edge,) = result.edges
    assert (edge.source, edge.target, edge.share, edge.joined) == ("old", "new", 1.0, True)
    rows = Rows(result.edges)
    # Every change, before and after the move, lands in the one row.
    assert {rows.row(k, i) for i, keys in enumerate(result.keys) for k in keys} == {"new"}
    assert edge.commit == commits[2].sha and edge.index == 2


def test_a_split_records_both_edges_and_joins_neither(git_repo) -> None:
    _package(git_repo, "whole", 4)
    git_repo.commit()
    _move_files(git_repo, "whole", "left", ["m0.py", "m1.py"])
    _move_files(git_repo, "whole", "right", ["m2.py", "m3.py"])
    git_repo.write("left/__init__.py", "")
    git_repo.write("right/__init__.py", "")
    git_repo.remove("whole/__init__.py")
    git_repo.commit()
    _, result = _replay(git_repo)
    assert sorted((e.source, e.target, e.share, e.joined) for e in result.edges) == [
        ("whole", "left", 0.5, False), ("whole", "right", 0.5, False),
    ]
    rows = Rows(result.edges)
    assert rows.row("whole", 0) == "whole"


def test_a_merge_into_an_existing_package_joins_nothing(git_repo) -> None:
    _package(git_repo, "keep", 2)
    _package(git_repo, "other", 2)
    git_repo.commit()
    git_repo.move("other/m0.py", "keep/o0.py")
    git_repo.move("other/m1.py", "keep/o1.py")
    git_repo.remove("other/__init__.py")
    git_repo.commit()
    _, result = _replay(git_repo)
    (edge,) = result.edges
    # The whole of ``other`` went into ``keep``, which already had history.
    assert (edge.source, edge.target, edge.share, edge.joined) == ("other", "keep", 1.0, False)


def test_two_packages_merging_into_a_new_one_join_neither(git_repo) -> None:
    _package(git_repo, "p", 2)
    _package(git_repo, "q", 2)
    git_repo.commit()
    git_repo.move("p/m0.py", "pq/p0.py")
    git_repo.move("p/m1.py", "pq/p1.py")
    git_repo.move("q/m0.py", "pq/q0.py")
    git_repo.move("q/m1.py", "pq/q1.py")
    git_repo.remove("p/__init__.py")
    git_repo.remove("q/__init__.py")
    git_repo.write("pq/__init__.py", "")
    git_repo.commit()
    _, result = _replay(git_repo)
    assert sorted((e.source, e.target, e.joined) for e in result.edges) == [
        ("p", "pq", False), ("q", "pq", False),
    ]


def test_a_small_move_is_no_edge_and_a_reused_name_starts_its_own_row() -> None:
    def change(path, status, added=0, deleted=0, old=None):
        return FileChange(path, old, status, 100 if status == "R" else None,
                          added, deleted, False)

    commits = [
        Commit("c0", 0, (change("a/x.py", "A", 10), change("a/y.py", "A", 40))),
        # One file out of a: a fifth of its lines, under EDGE_SHARE.
        Commit("c1", 1, (change("b/x.py", "R", old="a/x.py"),)),
        # The rest of a moves to c: a join.
        Commit("c2", 2, (change("c/y.py", "R", old="a/y.py"),)),
        # A new package reuses the name a.
        Commit("c3", 3, (change("a/z.py", "A", 5),)),
        # Moving a path that was never seen, and deleting one: still keyed.
        Commit("c4", 4, (change("d/q.py", "R", old="ghost.py"), change("nope.py", "D", 0, 2))),
    ]
    result = space.replay(commits, depth=1)
    (edge,) = result.edges
    assert (edge.source, edge.target, edge.joined, edge.index) == ("a", "c", True, 2)
    rows = Rows(result.edges)
    assert rows.row("a", 0) == "c"  # a's history before the move is c's
    assert rows.row("a", 3) == "a"  # the reused name is its own row
    assert result.keys[4] == ("d", ".")
    assert result.sizes == {"b/x.py": 10, "c/y.py": 40, "a/z.py": 5, "d/q.py": 0}


def test_removals_are_keyed_as_they_were_before_the_commit(git_repo) -> None:
    """A subpackage's ``__init__.py`` leaving first must not re-key its siblings to the parent."""
    _package(git_repo, "outer", 1)
    _package(git_repo, "outer/inner", 3)
    git_repo.commit()
    _move_files(git_repo, "outer/inner", "moved", ["__init__.py", "m0.py", "m1.py", "m2.py"])
    git_repo.commit()
    _, result = _replay(git_repo)
    (edge,) = result.edges
    assert (edge.source, edge.target, edge.share, edge.joined) == (
        "outer/inner", "moved", 1.0, True)
