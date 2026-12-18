# SPDX-License-Identifier: AGPL-3.0-or-later
"""RecordDicts shows records as their dicts, made on each read, and refuses changes."""
from __future__ import annotations

import io
import json

import pytest

from hypergumbo_core.record_dicts import RecordDicts, select_dicts


class _Rec:
    """A record whose dict is made fresh by every ``to_dict`` call."""

    made = 0

    def __init__(self, rid: str, src: str = "", dst: str = "") -> None:
        self.id, self.src, self.dst = rid, src, dst

    def to_dict(self) -> dict[str, str]:
        _Rec.made += 1
        return {"id": self.id, "src": self.src, "dst": self.dst}


def _view() -> RecordDicts:
    return RecordDicts([_Rec("a", "a", "b"), _Rec("b", "b", "b"), _Rec("c", "a", "c")])


def test_reads_see_dicts() -> None:
    view = _view()
    dicts = [{"id": r, "src": s, "dst": d} for r, s, d in
             (("a", "a", "b"), ("b", "b", "b"), ("c", "a", "c"))]
    assert len(view) == 3 and view
    assert list(view) == dicts
    assert view == dicts and not view != dicts
    assert view[0] == dicts[0] and view[-1] == dicts[2]
    assert view[1:] == dicts[1:]
    assert list(reversed(view)) == dicts[::-1]
    assert dicts[1] in view and {"id": "z"} not in view
    assert view.copy() == dicts and type(view.copy()) is list
    assert view.index(dicts[2]) == 2 and view.count(dicts[0]) == 1
    assert [r.id for r in view.records()] == ["a", "b", "c"]
    assert RecordDicts() == [] and not RecordDicts()


def test_each_read_makes_new_dicts() -> None:
    view = _view()
    first, second = view[0], view[0]
    assert first == second and first is not second


@pytest.mark.parametrize("change", [
    lambda v: v.append({}), lambda v: v.extend([{}]), lambda v: v.insert(0, {}),
    lambda v: v.pop(), lambda v: v.remove({}), lambda v: v.clear(),
    lambda v: v.sort(), lambda v: v.reverse(),
    lambda v: v.__setitem__(0, {}), lambda v: v.__delitem__(0),
    lambda v: v.__iadd__([{}]), lambda v: v.__imul__(2),
])
def test_changes_are_refused(change) -> None:
    view = _view()
    with pytest.raises(TypeError, match="read-only"):
        change(view)
    assert len(view) == 3


def test_json_dump_with_indent_streams_the_dicts() -> None:
    view = _view()
    out = io.StringIO()
    json.dump({"nodes": view, "empty": RecordDicts()}, out, indent=2, sort_keys=True)
    plain = io.StringIO()
    json.dump({"nodes": list(view), "empty": []}, plain, indent=2, sort_keys=True)
    assert out.getvalue() == plain.getvalue()


def test_json_without_indent_writes_the_same_dicts() -> None:
    assert json.dumps({"nodes": _view()}) == json.dumps({"nodes": list(_view())})


def test_select_dicts_converts_only_the_kept_records() -> None:
    view = _view()
    _Rec.made = 0
    kept = select_dicts(view, ("src", "dst"), lambda s, d: s != d)
    assert [d["id"] for d in kept] == ["a", "c"]
    assert _Rec.made == 2


def test_select_dicts_on_plain_dicts() -> None:
    dicts = list(_view())
    assert select_dicts(dicts, ("id",), {"b"}.__contains__) == [dicts[1]]


def test_json_dump_writes_a_record_before_the_last_is_converted() -> None:
    """The writer streams: no list of every dict is made before writing starts."""
    made_at_first_id: list[int] = []

    class _Out(io.StringIO):
        def write(self, s: str) -> int:
            if '"id"' in s and not made_at_first_id:
                made_at_first_id.append(_Rec.made)
            return super().write(s)

    _Rec.made = 0
    json.dump({"nodes": _view()}, _Out(), indent=2, sort_keys=True)
    assert made_at_first_id == [1] and _Rec.made == 3
