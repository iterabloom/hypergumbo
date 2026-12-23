# SPDX-License-Identifier: AGPL-3.0-or-later
"""``iter_indented_json`` writes exactly what ``json.dump(indent=2, sort_keys=True)`` writes."""
from __future__ import annotations

import io
import json
import random
from typing import Any

import pytest

from hypergumbo_core.json_chunks import iter_indented_json

_SCALARS = [
    None, True, False, 0, -3, 2**70, 1.5, -0.0, float("inf"), float("nan"),
    "x", "", "é\n\"\\", "\U0001d11e", "\x00",
]


def _value(rng: random.Random, depth: int = 0) -> Any:
    roll = rng.random()
    if depth > 4 or roll < 0.4:
        return rng.choice(_SCALARS)
    if roll < 0.7:
        items = [_value(rng, depth + 1) for _ in range(rng.randint(0, 6))]
        return items if rng.random() < 0.7 else tuple(items)
    keys: list[Any] = [
        rng.choice(["a", "b", "é", "", "z\n", "1", 1, 2.5, True, None])
        for _ in range(rng.randint(0, 6))
    ]
    if rng.random() < 0.6:
        keys = [str(k) for k in keys]
    return {k: _value(rng, depth + 1) for k in keys}


def _dumped(obj: Any) -> str | type[BaseException]:
    out = io.StringIO()
    try:
        json.dump(obj, out, indent=2, sort_keys=True)
    except (TypeError, ValueError) as exc:
        return type(exc)
    return out.getvalue()


def _chunked(obj: Any, min_entries: int) -> str | type[BaseException]:
    try:
        return "".join(iter_indented_json(obj, min_entries=min_entries))
    except (TypeError, ValueError) as exc:
        return type(exc)


@pytest.mark.parametrize("min_entries", [0, 1, 2, 64])
def test_generated_values_match_json_dump(min_entries: int) -> None:
    rng = random.Random(min_entries)  # noqa: S311 - reproducible test data
    for _ in range(1500):
        obj = _value(rng)
        assert _chunked(obj, min_entries) == _dumped(obj)


class _DictsOnRead(list):
    """A list answering reads with fresh dicts, as ``RecordDicts`` does."""

    def __iter__(self):
        return (dict(item) for item in super().__iter__())


def test_a_list_that_makes_its_dicts_on_read_is_written_as_dump_writes_it() -> None:
    survey = {
        "nodes": _DictsOnRead([{"b": i, "a": [i, "é"]} for i in range(100)]),
        "edges": _DictsOnRead([]),
        "meta": {str(i): i for i in range(70)},
    }
    assert "".join(iter_indented_json(survey)) == _dumped(survey)


def test_a_big_list_is_written_in_batches() -> None:
    big = {"nodes": [{"id": i, "tags": ["a"]} for i in range(1000)], "small": [1, 2]}
    chunks = list(iter_indented_json(big))
    assert "".join(chunks) == _dumped(big)
    # The node list was walked in batches, not encoded whole.
    assert len(chunks) > 3
    assert max(len(chunk) for chunk in chunks) < len("".join(chunks)) // 3


def test_a_big_entry_inside_a_walked_list_is_walked_between_batches() -> None:
    nested = [{"id": i} for i in range(300)]
    value = {"rows": [*range(300), nested, *range(10), nested, "end"]}
    assert "".join(iter_indented_json(value)) == _dumped(value)


def test_circular_reference_raises_like_dump() -> None:
    loop: list[Any] = [1]
    loop.append(loop)
    with pytest.raises(ValueError, match="Circular reference detected"):
        "".join(iter_indented_json(loop, min_entries=0))
    with pytest.raises(ValueError, match="Circular reference detected"):
        json.dumps(loop, indent=2)


def test_unserializable_value_raises_type_error() -> None:
    with pytest.raises(TypeError):
        "".join(iter_indented_json({"a": [object()] * 70}))
