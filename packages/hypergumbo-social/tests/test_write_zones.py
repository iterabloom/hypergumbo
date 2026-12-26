# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every write of the package goes through core's ``safety_zones`` wrappers.

hypergumbo's self-check (``docs/hypergumbo.claims.yaml``) says that data an
analysed repository chose reaches no file-system write outside those wrappers,
and it finds a write by the name of what is called. A raw ``Path.write_text``
anywhere in this package is therefore a violated claim about hypergumbo, and
the check that says so takes minutes. The first test here says it at once.

The others pin which zone each write is made in, where one function could reach
two or a wrapper refuses what the raw call did not.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from hypergumbo_core import safety_zones
from hypergumbo_core.io_boundary import load_catalog
from social_helpers import APPLIES, clean_scan, new_identity, sample_overlay

import hypergumbo_social
from hypergumbo_social import cli, experiment, families, identity, lists, mirrors, publish, pull
from hypergumbo_social import zones as launch_zones
from hypergumbo_social.publish import prepare, write_to_dir, write_to_store
from hypergumbo_social.relay import server

SRC = Path(hypergumbo_social.__file__).parent


def _raw_writes(root: Path) -> "list[str]":
    """Calls of a catalogued file-system write, by attribute or bare name.

    A name core calls ambiguous (``replace`` is also ``str.replace``) counts
    only when it is called on the standard module that owns the write.
    """
    catalog = load_catalog("python")
    writes = {p.name for p in catalog.primitives if p.boundary == "fs_write"}
    owners = {"os", "shutil", "tempfile"}
    found = []
    for path in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = getattr(func, "attr", None) or getattr(func, "id", None)
            owner = getattr(getattr(func, "value", None), "id", None)
            if name in writes and (name not in catalog.ambiguous_names or owner in owners):
                found.append(f"{path.relative_to(root)}:{node.lineno} {name}")
    return found


def test_no_module_writes_except_through_a_wrapper():
    assert _raw_writes(SRC) == []


def test_the_scan_sees_the_writes_it_forbids(tmp_path):
    """REACH: each form the package could write with is found."""
    (tmp_path / "bad.py").write_text(
        "import os, shutil, tempfile\n"
        "def f(p, q):\n"
        "    p.mkdir()\n"
        "    p.write_text('x')\n"
        "    p.unlink()\n"
        "    os.replace(p, q)\n"
        "    shutil.copy2(p, q)\n"
        "    shutil.copytree(p, q)\n"
        "    tempfile.TemporaryDirectory()\n"
        "    'a'.replace('a', 'b')\n")
    assert [int(hit.split(":")[1].split()[0]) for hit in _raw_writes(tmp_path)] == [
        3, 4, 5, 6, 7, 8, 9]


@pytest.fixture
def zones(monkeypatch):
    """The wrappers called, in order: ``(name, path written)``."""
    seen = []

    def spy(module, name):
        real = getattr(module, name)

        def wrapped(path, *args, **kwargs):
            seen.append((name, Path(path)))
            return real(path, *args, **kwargs)

        monkeypatch.setattr(module, name, wrapped)

    for module in (cli, experiment, families, identity, lists, mirrors, publish, pull, server):
        for name in vars(module).copy():
            if name.startswith(("cache_", "user_")) and hasattr(safety_zones, name):
                spy(module, name)
    return seen


@pytest.fixture
def record(tmp_path):
    overlay = tmp_path / "o.yaml"
    overlay.write_text(sample_overlay("frameworks"))
    return prepare(new_identity(), "frameworks", overlay, applies_to=APPLIES, scan=clean_scan)


def test_the_folder_the_user_named_and_the_store_are_two_zones(record, tmp_path, zones):
    zones.clear()
    path, written = write_to_dir(record, tmp_path / "out")
    assert written and zones == [("user_out_mkdir", path.parent), ("user_out_write_bytes", path)]
    zones.clear()
    kept, written = write_to_store(record, tmp_path / "store")
    assert written and zones == [("cache_mkdir", kept.parent), ("cache_write_bytes", kept)]
    assert kept.read_bytes() == path.read_bytes()
    zones.clear()
    assert write_to_dir(record, tmp_path / "out") == (path, False)
    assert write_to_store(record, tmp_path / "store") == (kept, False)
    assert zones == []


def test_pull_keeps_records_in_the_cache_zone(record, tmp_path, zones):
    zones.clear()
    assert pull.keep(tmp_path / "store", {"h": record}) == 1
    assert [name for name, _ in zones] == ["cache_mkdir", "cache_write_bytes"]


def test_a_text_that_is_not_ascii_is_checked_as_utf8(monkeypatch):
    """The temporary file a loader reads is UTF-8 whatever the locale says."""
    read = []
    monkeypatch.setitem(families.VALIDATORS, "frameworks",
                        lambda path: read.append(path.read_bytes()))
    monkeypatch.setattr("hypergumbo_social.fields.check_fields", lambda family, text: None)
    families.validate_overlay("frameworks", "é: 1\n")
    assert read == ["é: 1\n".encode("utf-8")]


def test_a_leftover_partial_clone_is_removed_before_cloning(tmp_path, monkeypatch, zones):
    cache = tmp_path / "cache"
    url = "https://example.invalid/x.git"
    final = mirrors.mirror_cache(cache, url)
    partial = final.with_name(final.name + ".partial")
    (partial / "half").mkdir(parents=True)

    def clone(*args, cwd=None, timeout=300.0):
        assert not partial.exists()
        (partial / ".git").mkdir(parents=True)
        return ""

    monkeypatch.setattr(launch_zones, "mirror_git", clone)
    assert mirrors.sync_mirror(url, cache) == final
    assert (final / ".git").is_dir() and not partial.exists()
    assert [name for name, _ in zones] == ["cache_mkdir", "cache_rmtree", "cache_rename"]


def test_a_partial_clone_that_leads_out_of_the_cache_is_one_failed_mirror(tmp_path):
    """Nothing outside ``mirrors/`` is deleted, and the other mirrors still sync."""
    cache = tmp_path / "cache"
    url = "https://example.invalid/x.git"
    final = mirrors.mirror_cache(cache, url)
    final.parent.mkdir(parents=True)
    (tmp_path / "photos").mkdir()
    final.with_name(final.name + ".partial").symlink_to(tmp_path / "photos")
    (result,), synced = mirrors.sync_all([], cache, [lists.Source(url)])
    assert synced == 0 and result.path is None
    assert "user_cache" in result.detail
    assert (tmp_path / "photos").is_dir()


def test_a_mirrors_directory_linked_to_another_disk_still_works(tmp_path, monkeypatch):
    disk = tmp_path / "disk"
    disk.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "mirrors").symlink_to(disk)

    def clone(*args, cwd=None, timeout=300.0):
        Path(args[-1], ".git").mkdir(parents=True)
        return ""

    monkeypatch.setattr(launch_zones, "mirror_git", clone)
    path = mirrors.sync_mirror("https://example.invalid/x.git", cache)
    assert (path / ".git").is_dir()
    assert [p.name for p in disk.iterdir()] == [path.name]
