# SPDX-License-Identifier: AGPL-3.0-or-later
"""The text of ``json.dump(obj, f, indent=2, sort_keys=True)``, in chunks, faster.

Every survey artifact is written with ``indent=2, sort_keys=True``
(:func:`safety_zones.user_out_open_json_dump`). ``json.dump`` streams, so it
never encodes with the C encoder: CPython uses ``_json.make_encoder`` only for
a one-shot ``json.dumps``, and ``dump`` always takes the pure-Python
``_make_iterencode``. On a 316 MB survey that writer is about 9 seconds of a
run. ``json.dumps`` of the whole map would be fast but holds the whole text,
and the survey's node and edge lists (``record_dicts.RecordDicts``) exist so
that the dict form of every record never does.

How: :func:`iter_indented_json` walks the outer containers itself, in Python,
and hands every small value to ``json.dumps(value, indent=2, sort_keys=True)``,
which is one-shot and so uses the C encoder where it can encode with an indent
(CPython 3.13 and later; before that ``dumps`` falls back to the same
pure-Python encoder ``dump`` uses, so the text is the same and the speed is
the old one). A value encoded at the top level and placed ``level`` deep
differs only in the indentation after each line break, and JSON text has no
raw line break inside a string (the encoder writes ``\\n``), so placing it is
one ``replace`` of every ``"\\n"`` with ``"\\n"`` and two more spaces a level.
The walk descends only into a list, tuple or dict with at least
``_STREAM_MIN`` entries, or holding a container that has them (the node and
edge lists, and the map around them). A walked list's entries are encoded
``_BATCH`` at a time as one list, whose text less its brackets is those
entries' text in place, so no text longer than a batch's is built.

Why the text is the same as ``json.dump``'s: the walk writes the brackets,
separators (``","`` + newline + indent between entries, ``": "`` after a key)
and closing indentation exactly as ``json.encoder._make_iterencode`` does for
``indent=2``; it sorts a dict's items as that encoder does; and it streams a
dict only when every key is a ``str`` (a dict with any other key is handed to
``dumps`` whole, which converts its keys as ``dump`` would). A container met
again inside itself raises the same ``ValueError("Circular reference
detected")``. ``tests/test_json_chunks.py`` checks the equality on generated
values and on a list subclass that answers reads with dicts, as
``RecordDicts`` does.
"""
from __future__ import annotations

import json
from typing import Any, Iterator

_INDENT = "  "
# The smallest container the walk descends into; anything smaller is one
# ``dumps`` call. The value only trades Python steps against chunk size.
_STREAM_MIN = 64
# Entries of a walked list are encoded this many at a time, one ``dumps``
# per batch: few enough to keep each text small, many enough that the Python
# step per call is not the cost.
_BATCH = 256


def _placed(value: Any, level: int) -> str:
    """``value``'s indented JSON text, as it reads ``level`` containers deep."""
    text = json.dumps(value, indent=2, sort_keys=True)
    if level and "\n" in text:
        text = text.replace("\n", "\n" + _INDENT * level)
    return text


def _streams(value: Any, min_entries: int) -> bool:
    """Whether the walk writes ``value`` itself rather than one ``dumps``:
    a list, tuple or str-keyed dict that has ``min_entries`` entries, or one
    of whose entries is a container that has them (so the small map around
    the node and edge lists is walked, and they are reached)."""
    if isinstance(value, (list, tuple)):
        entries: Any = value
    elif isinstance(value, dict) and all(type(k) is str for k in value):
        entries = value.values()
    else:
        return False
    if len(value) >= min_entries:
        return True
    return any(
        isinstance(entry, (list, tuple, dict)) and len(entry) >= min_entries
        for entry in entries
    )


def iter_indented_json(obj: Any, *, min_entries: int = _STREAM_MIN) -> Iterator[str]:
    """Yield the text of ``json.dump(obj, f, indent=2, sort_keys=True)``.

    Joined, the chunks are that text byte for byte. ``min_entries`` is the
    size at which a container is walked rather than encoded whole (tests set
    it to 0 to walk everything).
    """
    yield from _walk(obj, 0, set(), min_entries)


def _walk(
    value: Any, level: int, open_ids: set[int], min_entries: int,
) -> Iterator[str]:
    if not _streams(value, min_entries):
        yield _placed(value, level)
        return
    if not value:
        # Only reachable with min_entries == 0: empty containers are written
        # without a line break, as the encoder writes them.
        yield "{}" if isinstance(value, dict) else "[]"
        return
    marker = id(value)
    if marker in open_ids:
        raise ValueError("Circular reference detected")
    open_ids.add(marker)
    inner = level + 1
    newline_indent = "\n" + _INDENT * inner
    separator = "," + newline_indent
    if isinstance(value, dict):
        yield "{" + newline_indent
        first = True
        for key, item in sorted(value.items()):
            if not first:
                yield separator
            first = False
            yield json.dumps(key) + ": "
            yield from _walk(item, inner, open_ids, min_entries)
        yield "\n" + _INDENT * level + "}"
    else:
        yield "[" + newline_indent
        first = True
        batch: list[Any] = []
        for item in value:
            if (
                isinstance(item, (list, tuple, dict)) and len(item) >= min_entries
                and _streams(item, min_entries)
            ):
                if batch:
                    yield ("" if first else separator) + _entries(batch, level)
                    first = False
                    batch = []
                if not first:
                    yield separator
                first = False
                yield from _walk(item, inner, open_ids, min_entries)
                continue
            batch.append(item)
            if len(batch) >= _BATCH:
                yield ("" if first else separator) + _entries(batch, level)
                first = False
                batch = []
        if batch:
            yield ("" if first else separator) + _entries(batch, level)
        yield "\n" + _INDENT * level + "]"
    open_ids.discard(marker)


def _entries(batch: list[Any], level: int) -> str:
    """The entries of a list ``level`` deep, as the list's own text holds
    them: ``batch`` encoded as one list, less its brackets and the line
    breaks around them."""
    text = _placed(batch, level)
    return text[2 + len(_INDENT) * (level + 1):-(2 + len(_INDENT) * level)]
