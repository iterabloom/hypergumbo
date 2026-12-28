# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the safety_zones wrapper module.

Each wrapper is a thin pass-through to the underlying stdlib write
(``Path.write_text`` / ``json.dump`` / ``shutil.copy2``),
plus a single call to ``_safety_zone_barrier`` so the structural-taint
pass treats the wrapper as a sanitizer node (per the project-local
catalog at ``docs/hypergumbo-self-catalog/zone_barrier_sanitizers.yaml``).

These tests confirm:
- Each wrapper writes the expected content to the requested path.
- ``_safety_zone_barrier`` is a no-op at runtime (returns None, no side
  effects). It exists purely for the structural pass to discover.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
from pathlib import Path

import pytest

from hypergumbo_core.safety_zones import (
    tmp_artifact_extract,
    SafetyZoneViolation,
    cache_unlink,
    cache_write_zip,
    _safety_zone_barrier,
    cache_mkdir,
    cache_rename,
    cache_rmtree,
    cache_write,
    cache_write_bytes,
    install_artifact_chmod,
    install_artifact_copy,
    install_artifact_mkdir,
    install_artifact_unlink,
    tmp_artifact_copy,
    tmp_artifact_copytree,
    tmp_artifact_mkdir,
    tmp_artifact_rmtree,
    tmp_artifact_write,
    tmp_artifact_write_bytes,
    user_config_create_private,
    user_config_mkdir,
    user_config_publish,
    user_config_unlink,
    user_out_open_json_dump,
    user_out_rename,
    user_out_write,
    user_out_write_bytes,
    worker_pipe_write,
)


def test_safety_zone_barrier_is_no_op() -> None:
    """``_safety_zone_barrier`` returns None and has no side effects."""
    assert _safety_zone_barrier() is None


def test_cache_write(tmp_path: Path) -> None:
    p = tmp_path / "cache.txt"
    cache_write(p, "hello")
    assert p.read_text() == "hello"


def test_cache_write_bytes(tmp_path: Path) -> None:
    p = tmp_path / "cache.bin"
    cache_write_bytes(p, b"\x00\x01\x02")
    assert p.read_bytes() == b"\x00\x01\x02"


def test_user_out_write(tmp_path: Path) -> None:
    p = tmp_path / "out.txt"
    user_out_write(p, "user data")
    assert p.read_text() == "user data"


def test_user_out_open_json_dump(tmp_path: Path) -> None:
    """``user_out_open_json_dump`` writes deterministic JSON.

    indent=2 and sort_keys=True are pinned in the wrapper so re-running
    the safety claim against a freshly-generated artifact produces
    byte-identical output.
    """
    p = tmp_path / "out.json"
    user_out_open_json_dump(p, {"b": 2, "a": 1})
    text = p.read_text()
    # Keys are sorted; pretty-printed with indent=2.
    assert text == '{\n  "a": 1,\n  "b": 2\n}'
    # Parses back to the same dict.
    assert json.loads(text) == {"a": 1, "b": 2}


def test_tmp_artifact_write(tmp_path: Path) -> None:
    p = tmp_path / "scratch.txt"
    tmp_artifact_write(p, "ephemeral")
    assert p.read_text() == "ephemeral"


def test_tmp_artifact_write_bytes(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    p = tmp_path / "downloaded.tar.gz"
    tmp_artifact_write_bytes(p, b"archive bytes")
    assert p.read_bytes() == b"archive bytes"


def test_tmp_artifact_write_bytes_refuses_a_path_outside_tmp(
    tmp_path: Path, monkeypatch,
) -> None:
    """The one caller passes a path inside ``tmp_artifact_dir()``, so the check
    never fires there; it makes the wrapper's name true of every caller."""
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "fake_tmp"))
    (tmp_path / "fake_tmp").mkdir()
    with pytest.raises(SafetyZoneViolation):
        tmp_artifact_write_bytes(tmp_path / "NOT_TMP.bin", b"x")
    assert not (tmp_path / "NOT_TMP.bin").exists()


def test_install_artifact_copy(tmp_path: Path, monkeypatch) -> None:
    bindir = _install_home(tmp_path, monkeypatch)
    src = tmp_path / "src-bin"
    src.write_bytes(b"executable")
    dst = bindir / "dst-bin"
    install_artifact_copy(src, dst)
    assert dst.read_bytes() == b"executable"
    assert _no_scratch_left(bindir) == []


def test_cache_rmtree(tmp_path: Path, monkeypatch) -> None:
    """``cache_rmtree`` recursively deletes a directory tree INSIDE its zone.

    The zone is established explicitly (``XDG_CACHE_HOME``), so the path is
    genuinely inside it: a test path with no relationship to the cache
    directory would only pass against a wrapper that does not enforce its zone.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    d = tmp_path / "hypergumbo" / "cache_dir"
    d.mkdir(parents=True)
    (d / "a.txt").write_text("a")
    (d / "sub").mkdir()
    (d / "sub" / "b.txt").write_text("b")
    cache_rmtree(d)
    assert not d.exists()


def test_cache_rmtree_missing_ok_finishes_a_tree_another_process_is_removing(
    tmp_path: Path, monkeypatch,
) -> None:
    """INV-durin: two evicting runs can remove the same scratch tree at once.
    ``missing_ok`` makes a path that vanished mid-walk mean "someone else
    removed that part", and it still removes what is left; without it the
    error propagates."""
    import shutil

    import hypergumbo_core.safety_zones as sz

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    d = tmp_path / "hypergumbo" / "scratch"
    (d / "sub").mkdir(parents=True)
    (d / "sub" / "b.txt").write_text("b")
    (d / "a.txt").write_text("a")
    real = shutil.rmtree
    calls = []

    def _peer_takes_a_file_first(path, *a, **k):
        calls.append(path)
        if len(calls) == 1:
            (d / "a.txt").unlink()  # the other run got here first
            raise FileNotFoundError(d / "a.txt")
        return real(path, *a, **k)

    monkeypatch.setattr(sz.shutil, "rmtree", _peer_takes_a_file_first)
    with pytest.raises(FileNotFoundError):
        cache_rmtree(d)
    calls.clear()
    cache_rmtree(d, missing_ok=True)
    assert not d.exists(), "the rest of the tree is still removed"
    cache_rmtree(d, missing_ok=True)  # already gone entirely: no error


def test_cache_rmtree_refuses_a_path_outside_its_zone(
    tmp_path: Path, monkeypatch,
) -> None:
    """A wrapper whose docstring declares a SAFETY ZONE must enforce it.

    A real escape, not a hypothetical: ``cache_dir / repo`` discards the left
    operand when ``repo`` is absolute, so without a containment check
    ``hypergumbo cache-clear --repo <absolute path>`` recursively deletes a
    directory outside the cache and reports it as a normal cache eviction. A
    relative ``../..`` traverses out the same way.

    The zone is the guarantee. A wrapper that documents ``user_cache`` and
    deletes ``$HOME`` on request is a comment, not a boundary.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cachehome"))
    (tmp_path / "cachehome" / "hypergumbo").mkdir(parents=True)
    victim = tmp_path / "VICTIM"
    victim.mkdir()
    (victim / "thesis.txt").write_text("six months of work")

    with pytest.raises(SafetyZoneViolation):
        cache_rmtree(victim)
    assert (victim / "thesis.txt").read_text() == "six months of work"


def test_tmp_artifact_rmtree(tmp_path: Path) -> None:
    """``tmp_artifact_rmtree`` recursively deletes a tmp-scaffold directory."""
    d = tmp_path / "scaffold"
    d.mkdir()
    (d / "setup.py").write_text("...")
    tmp_artifact_rmtree(d)
    assert not d.exists()


def test_tmp_artifact_rmtree_refuses_a_path_outside_tmp(
    tmp_path: Path, monkeypatch,
) -> None:
    """Same guarantee for the ``tmp_artifact`` zone.

    Containment is a property of the zone mechanism, not of one wrapper, so
    each zone-enforced wrapper is tested — otherwise the next wrapper ships
    the same hole.
    """
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "fake_tmp"))
    (tmp_path / "fake_tmp").mkdir()
    victim = tmp_path / "NOT_TMP"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep")

    with pytest.raises(SafetyZoneViolation):
        tmp_artifact_rmtree(victim)
    assert (victim / "keep.txt").read_text() == "keep"


def test_every_destructive_wrapper_enforces_a_zone() -> None:
    """PARITY: enumerate the destructive wrappers and assert each refuses an
    out-of-zone path, so a newly added one cannot ship unenforced.

    Zone discipline documented per-wrapper in prose does not fail a build;
    this check does.
    """
    import inspect

    from hypergumbo_core import safety_zones as sz

    destructive = {
        name for name in dir(sz)
        # "_extract" is included: an archive NAMES ITS OWN DESTINATIONS, so
        # an extraction wrapper is destructive in the sense this test means
        # -- it writes paths the caller never passed. It belongs in this
        # naming rule, not just in the one wrapper's tests, so the next
        # extraction wrapper is held to the zone mechanism too.
        if name.endswith(("_rmtree", "_unlink", "_rename", "_extract"))
        and callable(getattr(sz, name))
    }
    assert destructive, "no destructive wrappers found — check the naming rule"
    for name in sorted(destructive):
        fn = getattr(sz, name)
        src = inspect.getsource(fn)
        assert "_require_within_zone" in src, (
            f"{name} does not enforce its declared safety zone; a wrapper "
            f"that documents a zone and does not enforce it is a comment"
        )


def test_install_artifact_chmod(tmp_path: Path, monkeypatch) -> None:
    """``install_artifact_chmod`` sets the mode bits on an installed file."""
    import stat
    p = _install_home(tmp_path, monkeypatch) / "binary"
    p.write_bytes(b"binary")
    # Start with a non-executable mode then chmod to executable
    p.chmod(0o644)
    install_artifact_chmod(p, p.stat().st_mode | stat.S_IXUSR)
    assert p.stat().st_mode & stat.S_IXUSR


def test_install_artifact_unlink(tmp_path: Path, monkeypatch) -> None:
    """``install_artifact_unlink`` removes a single installed file in-zone."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    bindir = tmp_path / ".local" / "bin"
    bindir.mkdir(parents=True)
    p = bindir / "binary"
    p.write_bytes(b"binary")
    assert p.exists()
    install_artifact_unlink(p)
    assert not p.exists()


def test_install_artifact_unlink_refuses_outside_its_zone(
    tmp_path: Path, monkeypatch,
) -> None:
    """Third destructive wrapper, same guarantee."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    (tmp_path / ".local" / "bin").mkdir(parents=True)
    victim = tmp_path / "elsewhere" / "important"
    victim.parent.mkdir()
    victim.write_text("keep me")

    with pytest.raises(SafetyZoneViolation):
        install_artifact_unlink(victim)
    assert victim.read_text() == "keep me"


def test_install_zone_root_matches_the_module_that_owns_it() -> None:
    """The zone root is duplicated on purpose (import-weight); pin the two
    together so they cannot drift into disagreeing about the boundary."""
    from hypergumbo_core.gitleaks import GITLEAKS_INSTALL_DIR
    from hypergumbo_core.safety_zones import _install_zone_root

    assert _install_zone_root() == GITLEAKS_INSTALL_DIR


def test_cache_mkdir_inv_zudak(tmp_path: Path) -> None:
    """INV-zudak: ``cache_mkdir`` routes ``Path.mkdir`` through the
    user_cache wrapper so verify-claims sees it as a user_cache sink
    rather than a raw host_fs flow.
    """
    p = tmp_path / "cache_subdir" / "nested"
    cache_mkdir(p, parents=True)
    assert p.is_dir()
    # exist_ok=True is supported (idempotent re-creation).
    cache_mkdir(p, parents=True, exist_ok=True)


def test_tmp_artifact_mkdir_inv_zudak(tmp_path: Path) -> None:
    """INV-zudak: ``tmp_artifact_mkdir`` routes scaffold creation
    (build_grammars.py) through the tmp_artifact wrapper.
    """
    p = tmp_path / "grammar_build" / "pkg"
    tmp_artifact_mkdir(p, parents=True)
    assert p.is_dir()
    tmp_artifact_mkdir(p, parents=True, exist_ok=True)
    # Without parents=, refuses to auto-create intermediates (mirrors Path.mkdir).
    import pytest
    with pytest.raises(FileNotFoundError):
        tmp_artifact_mkdir(tmp_path / "no_intermediate" / "child")


def test_install_artifact_mkdir_inv_zudak(tmp_path: Path) -> None:
    """INV-zudak: ``install_artifact_mkdir`` routes install-target
    directory creation (gitleaks GITLEAKS_INSTALL_DIR) through the
    install_artifact wrapper.
    """
    p = tmp_path / "install" / "bin"
    install_artifact_mkdir(p, parents=True, exist_ok=True)
    assert p.is_dir()


def test_cache_unlink(tmp_path: Path, monkeypatch) -> None:
    """Deletes a single FILE inside the zone.

    The soft-delete folders hold one zip per evicted entry, so bounding them
    means unlinking files rather than trees — ``cache_rmtree``'s shape does
    not fit, and a bare ``Path.unlink`` in runtime-path code would be an
    unwrapped fs delete of exactly the kind ``runtime-cli-no-host-fs`` reports.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    d = tmp_path / "hypergumbo" / "soft-deleted-surveys"
    d.mkdir(parents=True)
    f = d / "repo__state.zip"
    f.write_bytes(b"archive")
    cache_unlink(f)
    assert not f.exists()


def test_cache_unlink_refuses_a_path_outside_its_zone(
    tmp_path: Path, monkeypatch
) -> None:
    """The guard is enforced, not merely documented."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "hgcache"))
    outside = tmp_path / "precious.txt"
    outside.write_text("do not delete me")
    with pytest.raises(SafetyZoneViolation):
        cache_unlink(outside)
    assert outside.exists(), "the refusal must be a refusal, not a warning"


def test_cache_write_zip(tmp_path: Path, monkeypatch) -> None:
    """Archives members with arcnames relative to the given root.

    Reading the archive back and comparing BYTES rather than asserting the
    file exists: the whole point of soft delete is that the data survives, and
    a zip with the right name and the wrong contents would satisfy any weaker
    check while making recovery impossible.
    """
    import zipfile

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    root = tmp_path / "entry"
    (root / "inner").mkdir(parents=True)
    a = root / "survey.json"
    a.write_bytes(b'{"nodes": [1, 2, 3]}')
    b = root / "inner" / "sketch.md"
    b.write_text("# sketch")

    dest_dir = tmp_path / "hypergumbo" / "soft-deleted-surveys"
    dest_dir.mkdir(parents=True)
    out = dest_dir / "repo__state.zip"
    cache_write_zip(out, root, [a, b])

    with zipfile.ZipFile(out) as zf:
        assert sorted(zf.namelist()) == ["inner/sketch.md", "survey.json"]
        assert zf.read("survey.json") == b'{"nodes": [1, 2, 3]}'


def test_cache_write_zip_refuses_a_destination_outside_its_zone(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "hgcache"))
    root = tmp_path / "entry"
    root.mkdir()
    member = root / "survey.json"
    member.write_text("{}")
    outside = tmp_path / "escaped.zip"
    with pytest.raises(SafetyZoneViolation):
        cache_write_zip(outside, root, [member])
    assert not outside.exists()


def test_cache_rename(tmp_path: Path, monkeypatch) -> None:
    """Renames a path inside the zone.

    ``_archive_entry`` renames a ``.partial`` archive into place and moves an
    evicted entry to a scratch name. Both are cache-internal writes, but a
    bare ``Path.rename`` is an unwrapped fs mutation reachable from the
    runtime CLI — the same population ``cache_unlink`` exists to keep out of
    ``runtime-cli-no-host-fs``.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    d = tmp_path / "hypergumbo" / "soft-deleted-surveys"
    d.mkdir(parents=True)
    src = d / "repo__state.zip.partial"
    src.write_bytes(b"archive")
    dst = d / "repo__state.zip"
    cache_rename(src, dst)
    assert dst.read_bytes() == b"archive"
    assert not src.exists()


def test_cache_rename_refuses_a_source_outside_its_zone(
    tmp_path: Path, monkeypatch
) -> None:
    """The guard is enforced, not merely documented."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "hgcache"))
    outside = tmp_path / "precious.txt"
    outside.write_text("do not move me")
    with pytest.raises(SafetyZoneViolation):
        cache_rename(outside, tmp_path / "hgcache" / "hypergumbo" / "moved.txt")
    assert outside.exists(), "the refusal must be a refusal, not a warning"


def test_cache_rename_refuses_a_destination_outside_its_zone(
    tmp_path: Path, monkeypatch
) -> None:
    """A rename has TWO endpoints; checking only the source is an escape.

    This is the one way ``cache_rename`` differs in shape from every other
    wrapper in this module: ``cache_unlink`` / ``cache_rmtree`` take a single
    path, so a single ``_require_within_zone`` call is the whole guard. A
    rename whose source is in-zone can still deposit the bytes anywhere on
    the host, so the destination needs its own check.
    """
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    d = tmp_path / "hypergumbo"
    d.mkdir(parents=True)
    src = d / "entry.zip"
    src.write_bytes(b"archive")
    escape = tmp_path / "escaped.zip"
    with pytest.raises(SafetyZoneViolation):
        cache_rename(src, escape)
    assert not escape.exists(), "the destination guard must block the write"
    assert src.exists(), "a refused rename must leave the source intact"


def test_cache_rename_honours_an_explicit_zone_root(tmp_path: Path) -> None:
    """``zone_root`` checks against the caller's own resolved root.

    Mirrors ``cache_rmtree`` / ``cache_unlink``: a caller that already
    resolved the cache base passes it in so the guard is checked against the
    SAME root it is operating in, rather than a second XDG-derived one.
    """
    root = tmp_path / "explicit-cache"
    root.mkdir()
    src = root / "a.zip.partial"
    src.write_bytes(b"x")
    dst = root / "a.zip"
    cache_rename(src, dst, zone_root=root)
    assert dst.exists()


def test_cli_has_no_bare_rename_calls() -> None:
    """Positive control for the defect CLASS, not just ``_archive_entry``'s renames.

    ``rename`` is a catalogued ``host_fs`` sink, so a bare ``.rename()`` in
    ``cli.py`` violates ``runtime-cli-no-host-fs``; cache-internal renames go
    through ``safety_zones.cache_rename``.

    NOT A DUPLICATE of ``test_runtime_fs_write_wrapper_discipline.py``, which
    walks the same ASTs over the same modules — do not delete this as
    redundant. That guard derives its primitive set from the live catalogue
    and then subtracts ``catalog.ambiguous_names``; ``rename`` IS catalogued
    ``fs_write`` (``pathlib.Path.rename`` and ``os.rename``) but IS ambiguous,
    so it is filtered out there. That is deliberate and documented — the
    guard calls itself "a syntactic backstop for the unambiguous majority"
    and delegates the rest to "the boundary analysis, which has receiver
    evidence". The boundary analysis is the ``self-claims-gate`` CI step,
    which is path-triggered on the claim surface, so a ``cli.py`` change can
    land without it running. This test closes the ``rename`` name
    specifically, by name, unconditionally.

    Parsed as an AST rather than grepped: a regex over source also matches
    its own docstrings, and this very docstring names ``.rename`` repeatedly.
    """
    import ast

    core = Path(__file__).resolve().parents[1] / "src" / "hypergumbo_core"
    bare = [
        f"{src.name}:{node.lineno}"
        for src in (core / "cli.py", *sorted((core / "commands").glob("*.py")))
        for node in ast.walk(ast.parse(src.read_text()))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "rename"
    ]
    assert bare == [], (
        f"bare .rename() call(s) in the CLI at {bare} — route "
        f"cache-internal renames through safety_zones.cache_rename so the "
        f"zone-barrier sanitizer applies"
    )


def test_tmp_artifact_dir_inv_lalad() -> None:
    """INV-lalad: ``tmp_artifact_dir`` routes ephemeral SCRATCH DIRECTORY
    creation through the tmp_artifact wrapper.

    Every fs-write primitive must route through a wrapper, and
    ``tempfile.TemporaryDirectory`` creates a directory without being one of
    the enumerated primitives (write_text / mkdir / unlink / chmod / copy2 /
    rmtree / replace): it is CONSTRUCTOR-shaped, visible to the taint walk
    only through construction edges. An unwrapped one surfaces as a raw
    ``host_fs`` flow. (history: INV-zudak)
    """
    from hypergumbo_core.safety_zones import tmp_artifact_dir

    with tmp_artifact_dir() as tmpdir:
        created = Path(tmpdir)
        assert created.is_dir()
        # It really is a scratch dir inside the tmp_artifact zone.
        assert created.is_relative_to(Path(tempfile.gettempdir()))
        (created / "scratch.txt").write_text("x")
    # The context manager cleans up after itself, like TemporaryDirectory.
    assert not created.exists()


def test_tmp_artifact_dir_honours_prefix() -> None:
    """``graceful_degrade`` passes ``prefix=`` so the scratch dir is
    identifiable in a temp listing; the wrapper must not swallow it."""
    from hypergumbo_core.safety_zones import tmp_artifact_dir

    with tmp_artifact_dir(prefix="hg_probe_") as tmpdir:
        assert Path(tmpdir).name.startswith("hg_probe_")


class TestTmpArtifactExtract:
    """WI-jabus: an archive NAMES ITS OWN DESTINATIONS.

    ``install-gitleaks-no-host-fs`` asserts that install-gitleaks writes only
    through wrappers, so extraction goes through one too. A lint suppression
    justified by PROVENANCE ("from trusted GitHub release") is not the wrapper
    discipline the claim names. A claim violated for want of a wrapper is
    answered by adding the wrapper (as ``cache_rename`` was), not by rewording
    the claim, which would weaken it with nothing enforcing the carve-out.

    THE TAR BRANCH IS THE DANGEROUS ONE AND THE ONE ALMOST EVERY USER TAKES
    (``.zip`` is selected only on Windows): CPython's
    ``zipfile._extract_member`` already strips drives, leading separators and
    every ``..`` component, while ``tarfile``'s default filter is
    ``fully_trusted``.
    """

    @staticmethod
    def _tar(path: Path, entries: list[tuple[str, bytes]]) -> Path:
        import io
        import tarfile

        with tarfile.open(path, "w:gz") as tf:
            for name, data in entries:
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        return path

    def test_a_tar_extracts_into_the_zone(self, tmp_path: Path) -> None:
        archive = self._tar(tmp_path / "a.tar.gz", [("gitleaks", b"binary")])
        dest = tmp_path / "out"
        dest.mkdir()
        tmp_artifact_extract(archive, dest)
        assert (dest / "gitleaks").read_bytes() == b"binary"

    def test_a_zip_extracts_into_the_zone(self, tmp_path: Path) -> None:
        import zipfile

        archive = tmp_path / "a.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("gitleaks.exe", b"binary")
        dest = tmp_path / "out"
        dest.mkdir()
        tmp_artifact_extract(archive, dest)
        assert (dest / "gitleaks.exe").read_bytes() == b"binary"

    def test_a_tar_member_escaping_upward_is_refused(self, tmp_path: Path) -> None:
        """The escape ``filter='data'`` would catch on 3.12 and NOT on 3.10.0."""
        archive = self._tar(
            tmp_path / "evil.tar.gz", [("../escaped", b"pwned")],
        )
        dest = tmp_path / "out"
        dest.mkdir()
        with pytest.raises(SafetyZoneViolation, match="tmp_artifact"):
            tmp_artifact_extract(archive, dest)
        assert not (tmp_path / "escaped").exists()

    def test_an_absolute_tar_member_is_refused(self, tmp_path: Path) -> None:
        """``pathlib`` discards the left operand when the right is absolute --
        the same shape that lets ``cache_dir / repo`` escape the cache (see
        ``_require_within_zone``)."""
        archive = self._tar(
            tmp_path / "abs.tar.gz", [("/etc/hypergumbo-owned", b"pwned")],
        )
        dest = tmp_path / "out"
        dest.mkdir()
        with pytest.raises(SafetyZoneViolation, match="tmp_artifact"):
            tmp_artifact_extract(archive, dest)

    def test_a_symlink_member_is_refused_outright(self, tmp_path: Path) -> None:
        """A symlink names a TARGET no path check sees, so it is refused by
        TYPE rather than validated by path."""
        import tarfile

        archive = tmp_path / "link.tar.gz"
        with tarfile.open(archive, "w:gz") as tf:
            info = tarfile.TarInfo("gitleaks")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tf.addfile(info)
        dest = tmp_path / "out"
        dest.mkdir()
        with pytest.raises(SafetyZoneViolation, match="neither"):
            tmp_artifact_extract(archive, dest)

    def test_a_destination_outside_the_zone_is_refused(
        self, tmp_path: Path, monkeypatch,
    ) -> None:
        """The dest is checked too: validating only the MEMBERS would let the
        whole extraction land anywhere."""
        from hypergumbo_core import safety_zones as sz

        archive = self._tar(tmp_path / "a.tar.gz", [("gitleaks", b"binary")])
        zone = tmp_path / "zone"
        zone.mkdir()
        monkeypatch.setattr(sz, "_tmp_zone_root", lambda: zone)
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        with pytest.raises(SafetyZoneViolation, match="tmp_artifact"):
            tmp_artifact_extract(archive, outside)

    def test_a_zip_member_escaping_upward_is_refused(self, tmp_path: Path) -> None:
        """CPython sanitizes this one anyway; the wrapper refuses it FIRST, so
        the barrier does not depend on a stdlib implementation detail."""
        import zipfile

        archive = tmp_path / "evil.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("../escaped", b"pwned")
        dest = tmp_path / "out"
        dest.mkdir()
        with pytest.raises(SafetyZoneViolation, match="tmp_artifact"):
            tmp_artifact_extract(archive, dest)


class _Unserialisable:
    """A value ``json.dump`` reaches only after writing everything before it."""


def _no_scratch_left(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.name.startswith("."))


@pytest.mark.parametrize("gzip_output", [False, True])
def test_user_out_json_dump_never_leaves_a_truncated_file(
    tmp_path: Path, gzip_output: bool,
) -> None:
    """A dump that dies part-way leaves the previous file whole.

    The results-cache ``survey.json`` is found by existence alone, so a
    truncated one is served as a cache hit and every read command on that repo
    state fails "not valid JSON" until the user re-surveys. ``json.dump``
    writes keys in sorted order, so ``"z"`` is reached after ``"a"`` is already
    on disk: an in-place write would have truncated the file by then.
    """
    from hypergumbo_core.safety_zones import user_out_open_json_dump_gzip

    dump = user_out_open_json_dump_gzip if gzip_output else user_out_open_json_dump
    p = tmp_path / ("survey.json.gz" if gzip_output else "survey.json")
    dump(p, {"good": True})
    before = p.read_bytes()

    with pytest.raises(TypeError):
        dump(p, {"a": "x" * 100_000, "z": _Unserialisable()})

    assert p.read_bytes() == before
    assert _no_scratch_left(tmp_path) == []


def test_user_out_json_dump_keeps_an_existing_files_mode(tmp_path: Path) -> None:
    """Publishing by rename must not widen a file the user narrowed."""
    p = tmp_path / "survey.json"
    p.write_text("{}")
    p.chmod(0o600)
    user_out_open_json_dump(p, {"a": 1})
    assert p.stat().st_mode & 0o777 == 0o600
    assert json.loads(p.read_text()) == {"a": 1}


def test_user_out_json_dump_writes_through_a_symlink(tmp_path: Path) -> None:
    """An ``--out`` that is a symlink still names the file the link points at."""
    target = tmp_path / "real.json"
    target.write_text("{}")
    link = tmp_path / "link.json"
    link.symlink_to(target)
    user_out_open_json_dump(link, {"a": 1})
    assert link.is_symlink()
    assert json.loads(target.read_text()) == {"a": 1}


def _install_home(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    bindir = tmp_path / ".local" / "bin"
    bindir.mkdir(parents=True)
    return bindir


def test_install_artifact_copy_never_leaves_a_partial_binary(
    tmp_path: Path, monkeypatch,
) -> None:
    """A copy that dies part-way leaves the installed binary whole.

    A partial ``~/.local/bin/gitleaks`` is preferred over a good gitleaks on
    PATH, cannot run, and so turns every later secret scan off.
    """
    import shutil

    from hypergumbo_core import safety_zones as sz

    bindir = _install_home(tmp_path, monkeypatch)
    dst = bindir / "gitleaks"
    dst.write_bytes(b"old working binary")
    src = tmp_path / "new"
    src.write_bytes(b"new binary")

    def dies_half_way(s, d, *args, **kwargs):
        Path(d).write_bytes(b"new bin")
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(sz.shutil, "copy2", dies_half_way)
    with pytest.raises(OSError):
        install_artifact_copy(src, dst)
    monkeypatch.setattr(sz.shutil, "copy2", shutil.copy2)

    assert dst.read_bytes() == b"old working binary"
    assert _no_scratch_left(bindir) == []


@pytest.mark.parametrize("wrapper", ["copy", "chmod"])
def test_install_artifact_write_refuses_a_symlink_out_of_the_zone(
    tmp_path: Path, monkeypatch, wrapper: str,
) -> None:
    """``~/.local/bin/gitleaks -> ~/go/bin/gitleaks`` is someone else's binary.

    Following the link would overwrite (or re-mode) a file outside the
    install zone -- the file ``install_artifact_unlink`` refuses to touch.
    """
    bindir = _install_home(tmp_path, monkeypatch)
    outside = tmp_path / "go" / "bin" / "gitleaks"
    outside.parent.mkdir(parents=True)
    outside.write_bytes(b"theirs")
    outside.chmod(0o755)
    (bindir / "gitleaks").symlink_to(outside)
    src = tmp_path / "new"
    src.write_bytes(b"ours")

    with pytest.raises(SafetyZoneViolation, match="install_artifact"):
        if wrapper == "copy":
            install_artifact_copy(src, bindir / "gitleaks")
        else:
            install_artifact_chmod(bindir / "gitleaks", 0o777)

    assert outside.read_bytes() == b"theirs"
    assert outside.stat().st_mode & 0o777 == 0o755


def test_worker_pipe_write_writes_to_a_pipe() -> None:
    read_end, write_end = os.pipe()
    try:
        assert worker_pipe_write(write_end, b"result") == 6
        assert os.read(read_end, 16) == b"result"
    finally:
        os.close(read_end)
        os.close(write_end)


def test_worker_pipe_write_refuses_a_descriptor_that_is_not_a_pipe(tmp_path: Path) -> None:
    """A file descriptor of a regular file is a host-filesystem write: the
    worker_pipe zone is only the pipe a forked worker reports back on."""
    target = tmp_path / "f"
    fd = os.open(target, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        with pytest.raises(SafetyZoneViolation):
            worker_pipe_write(fd, b"result")
    finally:
        os.close(fd)
    assert target.read_bytes() == b""


# ------------- the wrappers the sharing package writes through -------------

@pytest.mark.parametrize("wrapper", [
    tmp_artifact_copy, tmp_artifact_copytree, user_config_create_private,
    user_config_publish, user_config_unlink, user_out_rename, user_out_write_bytes,
])
def test_the_wrapper_is_a_barrier_and_a_declared_sink(wrapper) -> None:
    """Without the marker the taint walk enters the wrapper's own stdlib call;
    without the catalogue row the write is in no zone a claim can name."""
    import ast
    import inspect

    import yaml

    calls = [n for n in ast.walk(ast.parse(inspect.getsource(wrapper)))
             if isinstance(n, ast.Call)
             and getattr(n.func, "id", None) == "_safety_zone_barrier"]
    assert len(calls) == 1
    zone = "_".join(wrapper.__name__.split("_")[:2])
    catalog = Path(__file__).resolve().parents[3] / "docs" / "hypergumbo-self-catalog"
    doc = yaml.safe_load((catalog / f"{zone}_sinks.yaml").read_text())
    assert doc["zone"] == zone
    assert wrapper.__name__ in doc["sinks"]["python"][0]["functions"]


def test_tmp_artifact_copies_keep_what_shutil_keeps(tmp_path: Path) -> None:
    src = tmp_path / "src"
    (src / "sub").mkdir(parents=True)
    (src / "sub" / "a.yaml").write_text("a")
    (src / "sub" / "b.yaml").write_text("b")
    (src / "one").write_text("1")
    os.utime(src / "one", (1_000_000, 1_000_000))
    dest = tmp_path / "dest"
    tmp_artifact_copytree(src, dest, ignore=shutil.ignore_patterns("b.yaml"))
    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()) == [
        "one", "sub/a.yaml"]
    tmp_artifact_copy(src / "one", dest / "two")
    assert (dest / "two").read_text() == "1"
    assert (dest / "two").stat().st_mtime == 1_000_000


@pytest.mark.parametrize("wrapper", [tmp_artifact_copy, tmp_artifact_copytree])
def test_a_tmp_artifact_copy_refuses_a_destination_outside_tmp(
    tmp_path: Path, monkeypatch, wrapper,
) -> None:
    fake = tmp_path / "fake_tmp"
    fake.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(fake))
    src = tmp_path / "src"
    if wrapper is tmp_artifact_copy:
        src.write_text("x")
    else:
        src.mkdir()
    with pytest.raises(SafetyZoneViolation, match="tmp_artifact"):
        wrapper(src, tmp_path / "elsewhere")
    assert not (tmp_path / "elsewhere").exists()


def test_user_out_write_bytes(tmp_path: Path) -> None:
    user_out_write_bytes(tmp_path / "r.json", b"\x00\xff\n")
    assert (tmp_path / "r.json").read_bytes() == b"\x00\xff\n"


def test_user_out_rename_replaces_the_destination(tmp_path: Path) -> None:
    (tmp_path / "in").write_text("new")
    (tmp_path / "out").write_text("old")
    user_out_rename(tmp_path / "in", tmp_path / "out", tmp_path)
    assert (tmp_path / "out").read_text() == "new"
    assert not (tmp_path / "in").exists()


@pytest.mark.parametrize("src,dst", [("store/in", "out"), ("in", "store/out")])
def test_user_out_rename_refuses_either_end_outside_the_named_directory(
    tmp_path: Path, src: str, dst: str,
) -> None:
    (tmp_path / "store").mkdir()
    (tmp_path / src).write_text("x")
    with pytest.raises(SafetyZoneViolation, match="user_out"):
        user_out_rename(tmp_path / src, tmp_path / dst, tmp_path / "store")
    assert (tmp_path / src).read_text() == "x"
    assert not (tmp_path / dst).exists()


def test_user_config_mkdir_takes_a_mode(tmp_path: Path) -> None:
    old_umask = os.umask(0o022)
    try:
        user_config_mkdir(tmp_path / "plain")
        user_config_mkdir(tmp_path / "private", mode=0o700)
    finally:
        os.umask(old_umask)
    assert stat.S_IMODE((tmp_path / "plain").stat().st_mode) == 0o755
    assert stat.S_IMODE((tmp_path / "private").stat().st_mode) == 0o700


def test_a_private_config_file_is_created_0600_in_one_exclusive_call(
    tmp_path: Path, monkeypatch,
) -> None:
    """The mode and the refusal to replace are arguments of the one call that
    creates the file, so it is never there with wider permissions."""
    opened = []
    real_open = os.open

    def observing(path, flags, mode=0o777, **kwargs):
        opened.append((Path(path), flags, mode))
        return real_open(path, flags, mode, **kwargs)

    monkeypatch.setattr(os, "open", observing)
    key = tmp_path / "identity.key"
    old_umask = os.umask(0)
    try:
        user_config_create_private(key, "ab" * 32 + "\n")
    finally:
        os.umask(old_umask)
    assert opened == [(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)]
    assert key.read_bytes() == b"ab" * 32 + b"\n"
    assert stat.S_IMODE(key.stat().st_mode) == 0o600


@pytest.mark.parametrize("dangling", [False, True], ids=["a-file", "a-dangling-link"])
def test_a_private_config_file_never_replaces_or_follows(
    tmp_path: Path, dangling: bool,
) -> None:
    key = tmp_path / "identity.key"
    if dangling:
        key.symlink_to(tmp_path / "elsewhere")
    else:
        key.write_text("the first key")
    with pytest.raises(FileExistsError):
        user_config_create_private(key, "another")
    assert not (tmp_path / "elsewhere").exists()
    assert dangling or key.read_text() == "the first key"


def test_user_config_publish_replaces_a_whole_file(tmp_path: Path, monkeypatch) -> None:
    """The text lands in the sibling ``.tmp`` and is moved over the file: a
    write that dies leaves the old file whole."""
    target = tmp_path / "follows.toml"
    user_config_publish(target, "é\n")
    assert target.read_bytes() == "é\n".encode("utf-8")
    assert list(tmp_path.iterdir()) == [target]

    def dying(self: Path, *args, **kwargs):
        assert self == tmp_path / "follows.tmp"
        raise OSError("disk full")

    monkeypatch.setattr(Path, "write_text", dying)
    with pytest.raises(OSError, match="disk full"):
        user_config_publish(target, "new")
    assert target.read_bytes() == "é\n".encode("utf-8")


def test_user_config_unlink_follows_the_users_own_links(tmp_path: Path) -> None:
    """A channel directory linked in from a dotfiles checkout is still the
    user's channel: the entry goes, and a linked entry's target stays."""
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    (dotfiles / "a.yaml").write_text("a")
    (tmp_path / "kept.yaml").write_text("kept")
    (dotfiles / "b.yaml").symlink_to(tmp_path / "kept.yaml")
    home = tmp_path / "hypergumbo"
    home.mkdir()
    (home / "io_primitives.d").symlink_to(dotfiles)
    user_config_unlink(home / "io_primitives.d" / "a.yaml", home)
    user_config_unlink(home / "io_primitives.d" / "b.yaml", home)
    assert list(dotfiles.iterdir()) == []
    assert (tmp_path / "kept.yaml").read_text() == "kept"


@pytest.mark.parametrize("escape", ["absolute", "upward", "the-home-itself"])
def test_user_config_unlink_refuses_a_path_not_under_the_home(
    tmp_path: Path, escape: str,
) -> None:
    home = tmp_path / "hypergumbo"
    home.mkdir()
    victim = tmp_path / "thesis.txt"
    victim.write_text("six months of work")
    path = {"absolute": home / str(victim), "upward": home / ".." / "thesis.txt",
            "the-home-itself": home}[escape]
    with pytest.raises(SafetyZoneViolation, match="user_config"):
        user_config_unlink(path, home)
    assert victim.read_text() == "six months of work"
