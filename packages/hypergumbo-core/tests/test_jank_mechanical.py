# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo_core.jank.mechanical``: flagged, never silently dropped."""
from __future__ import annotations

from hypergumbo_core.jank import mechanical
from hypergumbo_core.jank.history import Commit, FileChange


def _edit(path: str, added: int, deleted: int) -> FileChange:
    return FileChange(path, None, "M", None, added, deleted, False)


def _commit(files: list[FileChange], sha: str = "c" * 40) -> Commit:
    return Commit(sha, 0, tuple(files))


def test_a_wide_symmetric_commit_is_a_formatter_shape() -> None:
    wide = mechanical.WIDE_FILES
    formatter = _commit([_edit(f"f{i}.py", 10, 9) for i in range(wide)])
    assert mechanical.mechanical_reason(formatter) == "wide-symmetric"
    # One file short of wide is ordinary work.
    assert mechanical.mechanical_reason(_commit(formatter.files[:-1])) is None
    # Wide but one-sided (new code piled into old files) is not a formatter.
    lopsided = _commit([_edit(f"f{i}.py", 30, 2) for i in range(wide)])
    assert mechanical.mechanical_reason(lopsided) is None
    # Binary files and pure moves do not count toward the width.
    padded = _commit(
        [_edit(f"f{i}.py", 5, 5) for i in range(wide - 1)]
        + [FileChange("b.bin", None, "M", None, None, None, True),
           FileChange("m.py", "o.py", "R", 100, 0, 0, False)]
    )
    assert mechanical.mechanical_reason(padded) is None


def test_a_listed_commit_is_flagged_first(git_repo) -> None:
    git_repo.lines("a.py", 3)
    sha = git_repo.commit()
    assert mechanical.ignore_revs(git_repo.root) == set()  # no file at HEAD
    git_repo.write(".git-blame-ignore-revs",
                   f"# formatter\n{sha.upper()}  # black\nnot-a-sha\n\n")
    git_repo.commit()
    ignored = mechanical.ignore_revs(git_repo.root)
    assert ignored == {sha}
    assert mechanical.mechanical_reason(_commit([], sha=sha), ignored) == "blame-ignore-revs"
    assert mechanical.mechanical_reason(_commit([]), ignored) is None


def test_generated_and_vendored_paths_follow_the_supply_chain_tiers() -> None:
    assert mechanical.excluded_reason("vendor/lib/x.c") == "vendored"
    assert mechanical.excluded_reason("node_modules/pkg/index.js") == "vendored"
    assert mechanical.excluded_reason("dist/app.min.js") == "generated"
    assert mechanical.excluded_reason("src/app/main.py") is None
