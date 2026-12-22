# SPDX-License-Identifier: AGPL-3.0-or-later
"""Infrastructure linker helper: mask docstring/comment regions for regex linkers.

Many protocol/framework linkers run regex pattern detectors directly against
file contents. Their pattern strings — describing code shapes like
``producer.send('topic', msg)`` — also tend to appear in module docstrings
and comments that document the very patterns being detected. The result is
phantom node emission from prose.

This helper parses the file with tree-sitter and replaces comment and
Python-docstring byte ranges with spaces (newlines preserved so existing
line counters in linkers stay correct), then returns the masked string.
Non-mask paths (missing grammar, parse failure, unknown language) return
content unchanged so the masker only ever removes false positives — never
real detections.

The Python-docstring rule is positional: a ``string`` node whose direct
parent is ``module`` or ``block`` AND which is that parent's first
non-comment named child is treated as a docstring. Regular string
literals are preserved, because several linkers (``database_query``,
``graphql``, ``openapi``) rely on matching inside literals.

The ranges a parse finds go through a contextvar-bound cache that
``run_all_linkers`` installs (the same dict as ``LinkerContext.parsed_trees``),
so several linkers masking one file share a single parse. The cache keeps the
ranges, as a flat ``array`` of start/end byte offsets, and never the tree: a
tree-sitter tree takes about 23 times its file's bytes, and a cache of trees
held one for every file any linker masked until the last linker ended.

The module is also the linkers' counted file-read layer (WI-finij). Every
reader here (``read_masked_source``, ``read_source_text`` for linkers that
must see comments, ``read_source_bytes`` for tree-sitter input) records the
path in a contextvar-bound read log, whose size fills
``AnalysisRun.files_analyzed`` when the linker left it unset. Deriving the
count here, rather than trusting each linker to assign it, keeps a linker
that read files from reporting zero input and being stamped
``no_candidate_files``; a test fails any direct
``Path.read_text`` / ``read_bytes`` under ``linkers/`` that would bypass it.

``js_ts_language_from_path`` gives linkers that fabricate JS/TS stand-ins the
JS/TS analyzer's own ``typescript`` / ``javascript`` tag (INV-tofun), unlike
``language_from_path``, which returns tree-sitter grammar names.
"""
from __future__ import annotations

import contextvars
import logging
from array import array
from functools import lru_cache
from itertools import chain
from pathlib import Path
from typing import Any, Optional

from ..taxonomy import (
    JS_TS_LANGUAGES,
    extension_suffixes,
    grammar_for_path,
    js_ts_language_for_path,
)

logger = logging.getLogger(__name__)

# When set, the masker reads/writes the mask ranges of a parse through this
# dict instead of re-parsing. Populated by ``run_all_linkers`` so multiple
# linkers running on the same file share one parse. ``LinkerContext.parsed_trees``
# is the same object this var points at — see ``linkers/registry.py``.
#
# Key: ``(absolute_path_str, language)``. Value: ``{mask_string_literals_too:
# array("q", [start, end, start, end, ...])}``, the byte ranges to blank.
_active_parse_cache: contextvars.ContextVar[
    Optional[dict[tuple[str, str], Any]]
] = contextvars.ContextVar("_active_parse_cache", default=None)


def set_active_parse_cache(
    cache: Optional[dict[tuple[str, str], Any]],
) -> contextvars.Token[Optional[dict[tuple[str, str], Any]]]:
    """Bind ``cache`` as the active parse cache for masker calls in scope.

    Returns the contextvar token; call ``reset_active_parse_cache(token)``
    to restore the previous binding.
    """
    return _active_parse_cache.set(cache)


def reset_active_parse_cache(
    token: contextvars.Token[Optional[dict[tuple[str, str], Any]]],
) -> None:
    """Restore the previous parse cache binding."""
    _active_parse_cache.reset(token)


# The per-invocation read log behind ``AnalysisRun.files_analyzed``.
#
# ``derive_silence_reason`` reads ``files_analyzed == 0`` as the POSITIVE claim
# "this pass received zero input files" and stamps ``no_candidate_files``. Zero
# is also the dataclass default, so a linker that read hundreds of files but
# never assigned the counter would make that claim falsely.
#
# Counting here rather than in each linker body makes the count a DERIVED
# fact: "remember to count" does not survive a new linker.
# ``tests/test_linker_file_read_accounting.py`` gates the other half — a direct
# ``Path.read_text`` / ``Path.read_bytes`` inside ``linkers/`` fails there,
# because such a call would bypass this log and go uncounted.
# (history: WI-finij)
#
# A SET of path strings, so ``files_analyzed`` counts FILES and a linker that
# reads one file three times still reports one. ``None`` means no linker
# invocation is in scope (direct or test call) and reads go uncounted.
_active_read_log: contextvars.ContextVar[
    Optional[set[str]]
] = contextvars.ContextVar("_active_read_log", default=None)


def set_active_read_log(
    log: Optional[set[str]],
) -> contextvars.Token[Optional[set[str]]]:
    """Bind ``log`` as the read log for counted reads in scope.

    Returns the contextvar token; call ``reset_active_read_log(token)`` to
    restore the previous binding. The reset is mandatory rather than tidy:
    ``run_all_linkers`` dispatches same-priority cohorts to a thread pool whose
    workers are REUSED, so a leaked binding would attribute one linker's reads
    to the next one scheduled on that thread.
    """
    return _active_read_log.set(log)


def reset_active_read_log(token: contextvars.Token[Optional[set[str]]]) -> None:
    """Restore the previous read log binding."""
    _active_read_log.reset(token)


def note_source_read(file_path: Path) -> None:
    """Record ``file_path`` against the active read log, if one is bound.

    Every reader in this module funnels through here. Silent when unbound, so
    a direct/test invocation of a linker body reads without counting.
    """
    log = _active_read_log.get()
    if log is not None:
        log.add(str(file_path))


def read_source_text(
    file_path: Path,
    *,
    encoding: str = "utf-8",
    errors: Optional[str] = None,
) -> str:
    """Read ``file_path`` as text, counted, WITHOUT masking doc regions.

    For the linkers whose subject matter IS the masked region:
    ``annotation_convention`` scans for ``@hg:`` directives that live in
    comments, so routing it through :func:`read_masked_source` would blank out
    precisely what it looks for. Use this when a linker must see comments or
    docstrings; use :func:`read_masked_source` otherwise.

    ``errors`` defaults to ``None`` — STRICT decoding, matching
    ``Path.read_text``'s own default — so converting a call site to this
    function changes only the accounting. Two ``js_module`` sites read
    ``tsconfig``/``vite`` configs strictly and catch ``OSError`` alone; a
    silently-substituting default here would turn their decode failures into
    mis-parsed config instead of the error they expect.
    """
    note_source_read(file_path)
    return file_path.read_text(encoding=encoding, errors=errors)


def read_source_bytes(file_path: Path) -> bytes:
    """Read ``file_path`` as bytes, counted.

    For linkers that hand raw bytes to a tree-sitter parser rather than
    matching regexes against text; masking does not apply to them.
    """
    note_source_read(file_path)
    return file_path.read_bytes()


# Extension → tree-sitter-language-pack GRAMMAR name, for masking doc regions.
# Unknown extensions return None, in which case the masker falls through and
# returns content unchanged. The JS/TS rows are DERIVED from taxonomy.LANGUAGES
# (WI-hizon): a hand-written copy drifts (missing ``.mts`` / ``.cts``, say), and
# a linker reading such files gets their comments unmasked. A grammar name is not a
# language label -- ``.tsx`` parses with ``tsx`` but its language is
# ``typescript`` (WI-pokij); label with ``taxonomy.get_language``.
_EXTENSION_TO_LANGUAGE: dict[str, str] = {
    ".py": "python",
    **{
        suffix: grammar_for_path(Path(f"x{suffix}"), language)
        for language in JS_TS_LANGUAGES
        for suffix in sorted(extension_suffixes(language))
    },
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".scala": "scala",
    ".rb": "ruby",
    ".go": "go",
    ".rs": "rust",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
    ".cs": "csharp",
    ".swift": "swift",
    ".m": "objc",
    ".mm": "objc",
    ".php": "php",
    ".lua": "lua",
    ".proto": "proto",
    ".sol": "solidity",
}


def language_from_path(file_path: Path) -> Optional[str]:
    """Return the tree-sitter GRAMMAR name for the file extension, or None.

    A parser choice for masking, not a language label: ``.tsx`` gives ``tsx``,
    which no analyzer tags a symbol with. A node's language slot comes from
    ``taxonomy.get_language`` (or :func:`js_ts_language_from_path` in a JS/TS
    linker) -- WI-pokij.
    """
    return _EXTENSION_TO_LANGUAGE.get(file_path.suffix.lower())


def js_ts_language_from_path(file_path: Path) -> str:
    """Return the JS/TS analyzer's language tag for ``file_path`` (INV-tofun).

    The shared :func:`hypergumbo_core.taxonomy.js_ts_language_for_path`, under
    the name every linker already imports: ``typescript`` for the suffixes
    ``taxonomy.LANGUAGES`` files under typescript (``.ts``/``.tsx``/``.mts``/
    ``.cts``), ``javascript`` for every other one. Linkers that fabricate
    synthetic stand-ins from JS/TS source use this so a stand-in discovered in
    a ``.ts`` file carries the same language the analyzer assigns to real
    declarations in that file — the value feeds ``Symbol.discovery_language``
    and the canonical id's first segment.

    Distinct from :func:`language_from_path`, which returns tree-sitter grammar
    names (``tsx`` for ``.tsx``) and ``None`` for unknown extensions.
    """
    return js_ts_language_for_path(file_path)


_DOC_COMMENT_TYPES = frozenset({
    "comment",
    "block_comment",
    "line_comment",
    "multiline_comment",
})

_PYTHON_BLOCK_PARENTS = frozenset({"module", "block"})

# The ``bytes.translate`` table that blanks a masked range: every byte to a
# space but the newline, so line numbers stay where they were.
_BLANK_BUT_NEWLINE = bytes(b if b == 0x0A else 0x20 for b in range(256))


@lru_cache(maxsize=64)
def _get_parser(language: str):
    """Return a tree-sitter Parser for the language, or None if unavailable.

    Cached so repeated calls within a single ``hypergumbo run`` don't reload
    the same grammar. The cache survives the process; correctness does not
    depend on it.
    """
    if not language or language == "unknown":
        return None
    try:
        from tree_sitter import Parser
        from tree_sitter_language_pack import get_language

        lang = get_language(language)
        return Parser(lang)
    except Exception:
        return None


def _collect_mask_ranges(
    root, language: str, mask_string_literals_too: bool
) -> list[tuple[int, int]]:
    """The byte ranges to blank under ``root``: every comment, a Python
    docstring, and every string when ``mask_string_literals_too``.

    A range's node is not descended into. The walk is a tree cursor, in
    document order: a cursor moves without building the per-node ``children``
    list, and never indexes a child (``child(i)`` walks the siblings from the
    start, O(k^2) in a node's child count, which on a binary file parsed as
    JavaScript, whose ERROR nodes are wide, effectively never ends; history:
    WI-kakov). The ranges blank as a set, so their order is not part of the
    result.
    """
    ranges: list[tuple[int, int]] = []
    cursor = root.walk()
    while True:
        node = cursor.node
        if not _masks(node, language, mask_string_literals_too):
            if cursor.goto_first_child():
                continue
        else:
            ranges.append((node.start_byte, node.end_byte))
        while not cursor.goto_next_sibling():
            if not cursor.goto_parent():
                return ranges


def _masks(node: Any, language: str, mask_string_literals_too: bool) -> bool:
    """Whether ``node``'s whole range is blanked (and its subtree skipped)."""
    ntype = node.type
    if ntype in _DOC_COMMENT_TYPES:
        return True
    if ntype != "string":
        return False
    if language == "python":
        parent = node.parent
        if parent is not None and parent.type in _PYTHON_BLOCK_PARENTS:
            # Tree-sitter Python lists comments as named children,
            # so a leading SPDX/license header (the convention in this
            # repo) would otherwise displace the docstring out of the
            # "first named child" slot. Skip leading comments when
            # locating the docstring position.
            for i in range(parent.named_child_count):
                sibling = parent.named_child(i)
                if sibling is None:  # pragma: no cover - defensive
                    continue
                if sibling.type in _DOC_COMMENT_TYPES:
                    continue
                if sibling.id == node.id:
                    return True
                break
    return mask_string_literals_too


def mask_doc_regions(
    content: str,
    language: Optional[str],
    *,
    mask_string_literals_too: bool = False,
    cache_key: Optional[tuple[str, str]] = None,
) -> str:
    """Return ``content`` with comments (and Python docstrings) masked to spaces.

    Args:
        content: Source text as a Python string.
        language: tree-sitter-language-pack language name (e.g. ``"python"``,
            ``"javascript"``). When unsupported / missing / falsy, the function
            returns the input unchanged (fail-closed).
        mask_string_literals_too: When True, every ``string`` node is masked.
            Default False to preserve linkers that match inside literals.
        cache_key: Optional ``(path, language)`` key for the active parse cache
            (see ``set_active_parse_cache``). When provided, the masker reuses
            the ranges an earlier parse of the file found for the same
            ``mask_string_literals_too``, and stores its own for later linkers
            in the same run.

    The mask never reduces detections. All failure modes return the original
    content; only successfully-identified comment/docstring ranges are removed.
    """
    if not content:
        return content
    parser = _get_parser(language) if language else None
    if parser is None:
        if language:
            logger.debug(
                "mask_doc_regions: no parser for language %r; returning content unchanged",
                language,
            )
        return content

    source_bytes = content.encode("utf-8", errors="replace")
    cache = _active_parse_cache.get()
    entry = None
    if cache is not None and cache_key is not None:
        entry = cache.get(cache_key)
    ranges = entry.get(mask_string_literals_too) if entry is not None else None
    if ranges is None:
        try:
            tree = parser.parse(source_bytes)
        except Exception:  # pragma: no cover - defensive; parse rarely raises
            return content
        ranges = array("q", chain.from_iterable(
            _collect_mask_ranges(tree.root_node, language, mask_string_literals_too)))
        if cache is not None and cache_key is not None:
            if entry is None:
                entry = cache.setdefault(cache_key, {})
            entry[mask_string_literals_too] = ranges
    if not ranges:
        return content

    buf = bytearray(source_bytes)
    # Every byte of a range but a newline becomes a space, one ``translate``
    # per range rather than a Python step per byte.
    for start, end in zip(ranges[::2], ranges[1::2], strict=True):
        buf[start:end] = buf[start:end].translate(_BLANK_BUT_NEWLINE)
    return buf.decode("utf-8", errors="replace")


def read_masked_source(
    file_path: Path,
    *,
    encoding: str = "utf-8",
    errors: str = "replace",
    language: Optional[str] = None,
    mask_string_literals_too: bool = False,
    needles: Optional[tuple[str, ...]] = None,
) -> str:
    """Read ``file_path`` and return its content with doc regions masked.

    Drop-in replacement for ``file_path.read_text(...)`` in linkers. When
    ``language`` is omitted, it's inferred from the file extension. Reuses
    the mask ranges of an earlier parse from the active parse cache if one is
    available, keyed by ``(str(file_path), language)``. ``mask_string_literals_too``
    blanks every string as well, for a linker whose pattern is never
    inside one (:func:`mask_doc_regions`).

    ``needles``: literal strings at least one of which every pattern the
    caller will search for contains. When the file's text holds none of
    them, the result is ``""`` and the file is not parsed: masking only
    turns text into spaces, so text the file lacks cannot appear in the
    masked text, and the caller's patterns would find nothing in it either
    way. The file is still read and counted.
    """
    note_source_read(file_path)
    content = file_path.read_text(encoding=encoding, errors=errors)
    if needles is not None and not any(needle in content for needle in needles):
        return ""
    if language is None:
        language = language_from_path(file_path)
    cache_key = (str(file_path), language) if language else None
    return mask_doc_regions(
        content, language, cache_key=cache_key,
        mask_string_literals_too=mask_string_literals_too,
    )
