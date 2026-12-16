# SPDX-License-Identifier: AGPL-3.0-or-later
"""The run-wide masked-source cache behind ``read_masked_source`` (WI-badik).

THE COST. In a cold survey of this repository the linkers called
``read_masked_source`` 12,492 times over 3,195 files: every linker that read a
file read it from disk again and masked its comments and docstrings again,
though the parse tree was already shared through ``parsed_trees``.

THE CONTRACT these tests pin. ``run_all_linkers`` gives every linker context
one ``masked_sources`` dict, and ``_run_linker_with_cache`` binds it for the
masker, beside the parse cache. A second read of the same file with the same
arguments returns the text the first read produced, without touching the disk
or masking again, and that text is exactly what an uncached read returns. A
cache hit still counts as a read of the file for ``files_analyzed``: the count
is of files a linker read, not of disk reads.
"""
from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from hypergumbo_core.linkers import _text_filters
from hypergumbo_core.linkers._text_filters import (
    read_masked_source,
    reset_active_masked_cache,
    reset_active_read_log,
    set_active_masked_cache,
    set_active_read_log,
)
from hypergumbo_core.linkers.registry import (
    _LINKER_REGISTRY,
    LinkerContext,
    LinkerResult,
    _run_linker_with_cache,
    register_linker,
    run_all_linkers,
)

_PY_SRC = (
    '"""Module doc: producer.send(\'topic\', msg)."""\n'
    "# comment: requests.get('/x')\n"
    "x = 'kept literal'\n"
)


@pytest.fixture(autouse=True)
def _clear_parser_cache():
    _text_filters._get_parser.cache_clear()
    yield
    _text_filters._get_parser.cache_clear()


def _count_disk_reads():
    """Patch ``Path.read_text`` to count the reads ``read_masked_source`` makes.

    Only calls made directly from ``read_masked_source`` count, so a real
    linker that reads the same file another way in ``run_all_linkers`` does
    not move the figure. Returns ``(patcher, counter)``.
    """
    counter = {"n": 0}
    real = Path.read_text

    def counting(self, *a, **k):
        if sys._getframe(1).f_code.co_name == "read_masked_source":
            counter["n"] += 1
        return real(self, *a, **k)

    return patch.object(Path, "read_text", counting), counter


def test_linker_context_has_masked_sources_field(tmp_path: Path) -> None:
    ctx = LinkerContext(repo_root=tmp_path)
    assert ctx.masked_sources == {}
    # Not shared between independently-built contexts.
    assert LinkerContext(repo_root=tmp_path).masked_sources is not ctx.masked_sources


def test_set_active_masked_cache_round_trip() -> None:
    cache: dict = {}
    token = set_active_masked_cache(cache)
    try:
        assert _text_filters._active_masked_cache.get() is cache
    finally:
        reset_active_masked_cache(token)
    assert _text_filters._active_masked_cache.get() is None


def test_second_read_hits_cache_without_disk_or_mask(tmp_path: Path) -> None:
    f = tmp_path / "x.py"
    f.write_text(_PY_SRC)
    cache: dict = {}
    token = set_active_masked_cache(cache)
    try:
        first = read_masked_source(f)
        reader, counter = _count_disk_reads()
        with reader, patch.object(
            _text_filters, "mask_doc_regions",
            side_effect=AssertionError("must not mask again"),
        ):
            second = read_masked_source(f)
    finally:
        reset_active_masked_cache(token)
    assert second == first
    assert counter["n"] == 0
    assert "producer.send" not in first
    assert "kept literal" in first


@pytest.mark.parametrize(
    ("name", "src"),
    [
        ("x.py", _PY_SRC),
        ("x.js", "// fetch('/a')\nconst y = fetch('/b');\n/* axios.get('/c') */\n"),
        ("x.unknownext", "# not masked: fetch('/a')\n"),
        ("empty.py", ""),
    ],
)
@pytest.mark.parametrize("literals", [False, True])
def test_cached_text_equals_uncached_text(
    tmp_path: Path, name: str, src: str, literals: bool,
) -> None:
    f = tmp_path / name
    f.write_text(src)
    uncached = read_masked_source(f, mask_string_literals_too=literals)
    token = set_active_masked_cache({})
    try:
        miss = read_masked_source(f, mask_string_literals_too=literals)
        hit = read_masked_source(f, mask_string_literals_too=literals)
    finally:
        reset_active_masked_cache(token)
    assert miss == uncached
    assert hit == uncached


def test_arguments_that_change_the_text_are_separate_entries(tmp_path: Path) -> None:
    f = tmp_path / "x.py"
    f.write_text(_PY_SRC)
    token = set_active_masked_cache({})
    try:
        plain = read_masked_source(f)
        no_literals = read_masked_source(f, mask_string_literals_too=True)
        as_text = read_masked_source(f, language="text-not-a-grammar")
        latin1 = read_masked_source(f, encoding="latin-1")
    finally:
        reset_active_masked_cache(token)
    assert "kept literal" in plain
    assert "kept literal" not in no_literals
    # No parser for this language: content comes back unmasked.
    assert "producer.send" in as_text
    assert latin1 == plain  # ASCII source: same text, but read on its own key


def test_clean_file_is_read_once_whatever_the_error_handler(tmp_path: Path) -> None:
    """Linkers read with errors="ignore" or "replace"; a clean file is one entry."""
    f = tmp_path / "x.py"
    f.write_text(_PY_SRC)
    reader, counter = _count_disk_reads()
    token = set_active_masked_cache({})
    try:
        with reader:
            texts = {
                read_masked_source(f, errors=handler)
                for handler in ("replace", "ignore", "strict")
            }
    finally:
        reset_active_masked_cache(token)
    assert len(texts) == 1
    assert counter["n"] == 1


def test_undecodable_file_keeps_one_entry_per_handler(tmp_path: Path) -> None:
    f = tmp_path / "bad.py"
    f.write_bytes(b"x = 1  # caf\xe9\n\"\"\"doc\"\"\"\ny = 'caf\xe9'\n")
    expected = {
        handler: read_masked_source(f, errors=handler)
        for handler in ("replace", "ignore")
    }
    assert expected["replace"] != expected["ignore"]
    token = set_active_masked_cache({})
    try:
        for _ in range(2):
            for handler, want in expected.items():
                assert read_masked_source(f, errors=handler) == want
        with pytest.raises(UnicodeDecodeError):
            read_masked_source(f, errors="strict")
    finally:
        reset_active_masked_cache(token)


def test_cache_hit_still_counts_as_a_read(tmp_path: Path) -> None:
    f = tmp_path / "x.py"
    f.write_text(_PY_SRC)
    cache_token = set_active_masked_cache({})
    try:
        read_masked_source(f)  # first linker reads it
        log: set[str] = set()
        log_token = set_active_read_log(log)
        try:
            read_masked_source(f)  # second linker: a cache hit
        finally:
            reset_active_read_log(log_token)
    finally:
        reset_active_masked_cache(cache_token)
    assert log == {str(f)}


def test_failed_read_raises_and_is_not_cached(tmp_path: Path) -> None:
    f = tmp_path / "gone.py"
    cache: dict = {}
    token = set_active_masked_cache(cache)
    try:
        with pytest.raises(FileNotFoundError):
            read_masked_source(f)
        assert cache == {}
        f.write_text(_PY_SRC)
        assert "producer.send" not in read_masked_source(f)
    finally:
        reset_active_masked_cache(token)


def test_without_a_bound_cache_every_call_reads(tmp_path: Path) -> None:
    f = tmp_path / "x.py"
    f.write_text(_PY_SRC)
    reader, counter = _count_disk_reads()
    with reader:
        read_masked_source(f)
        read_masked_source(f)
    assert counter["n"] == 2


def test_run_linker_with_cache_binds_and_releases(tmp_path: Path) -> None:
    ctx = LinkerContext(repo_root=tmp_path)
    seen: dict = {}

    def fake_linker(c: LinkerContext) -> LinkerResult:
        seen["cache"] = _text_filters._active_masked_cache.get()
        return LinkerResult()

    _run_linker_with_cache(fake_linker, ctx)
    assert seen["cache"] is ctx.masked_sources
    assert _text_filters._active_masked_cache.get() is None


def test_run_linker_with_cache_releases_on_exception(tmp_path: Path) -> None:
    ctx = LinkerContext(repo_root=tmp_path)

    def raising(c: LinkerContext) -> LinkerResult:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        _run_linker_with_cache(raising, ctx)
    assert _text_filters._active_masked_cache.get() is None


@pytest.mark.parametrize(
    "priorities",
    [(902, 903, 904), (905, 905, 905)],
    ids=["serial-groups", "one-parallel-cohort"],
)
def test_run_all_linkers_reads_each_file_once(
    tmp_path: Path, priorities: tuple[int, int, int],
) -> None:
    """Three linkers read one file and all get the same text.

    Across priority groups the second and third linker hit the cache: one
    disk read. Inside one parallel cohort two threads can miss on the same
    key at once and each read the file (they store the same text), so there
    the bound is one read per linker, never more.
    """
    f = tmp_path / "x.py"
    f.write_text(_PY_SRC)
    texts: list[str] = []
    names = [f"__test_badik_{i}" for i in range(3)]

    def body(c: LinkerContext) -> LinkerResult:
        texts.append(read_masked_source(f))
        return LinkerResult(run=c.create_run())

    for name, prio in zip(names, priorities, strict=True):
        register_linker(name, priority=prio, description="test")(body)
    ctx = LinkerContext(repo_root=tmp_path)
    reader, counter = _count_disk_reads()
    try:
        with reader:
            result = run_all_linkers(ctx)
    finally:
        for name in names:
            _LINKER_REGISTRY.pop(name, None)

    assert len(texts) == 3
    assert len(set(texts)) == 1
    if len(set(priorities)) == 3:
        assert counter["n"] == 1
    else:
        assert 1 <= counter["n"] <= 3
    # Every linker still reports the file it read.
    ours = [r for n, r in result if n in names]
    assert [r.run.files_analyzed for r in ours] == [1, 1, 1]
