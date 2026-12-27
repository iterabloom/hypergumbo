# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/scip/read.py
"""An index is read the same whichever form its producer writes positions in.

SCIP has two: the integer arrays ``range`` / ``enclosing_range``, and the
typed fields 8 to 11 that replace them. The bindings core carries predate
the typed fields, so they arrive as unknown fields; :func:`read_index`
copies them into the arrays every importer reads.

The tests build small indexes in each form, and check the reader on the
recorded output of each of the four type backends: a recording re-encoded
into the other form must give back the positions it started with.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any, List, Optional

import pytest

from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.calls import scip_index_to_call_edges
from hypergumbo_core.scip.index import scip_index_to_symbols
from hypergumbo_core.scip.read import adopt_typed_ranges, read_index
from hypergumbo_core.scip.resolve import MonikerResolver

_gen: Any = scip_pb2
PACKAGES = Path(__file__).resolve().parents[2]


def _helpers() -> Any:
    """``tests/helpers_scip_forms.py``, loaded BY PATH.

    The root pyproject puts ``tests/`` on pytest's pythonpath, but a run of
    core's tests alone is configured by this package's own pyproject, which
    does not, and ``import helpers_scip_forms`` then fails.
    """
    path = PACKAGES.parent / "tests" / "helpers_scip_forms.py"
    spec = importlib.util.spec_from_file_location("helpers_scip_forms", path)
    assert spec and spec.loader, path
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


in_the_other_form, _typed, _varint = _helpers().in_the_other_form, _helpers().typed, _helpers().varint
RECORDINGS = sorted(PACKAGES.glob("hypergumbo-lang-*/recorded/*/index.scip"))


def _occurrence(symbol: str, *, roles: int = 0, rng: Optional[List[int]] = None,
                enclosing: Optional[List[int]] = None, typed_rng: Optional[List[int]] = None,
                typed_enclosing: Optional[List[int]] = None, extra: bytes = b"") -> Any:
    """An Occurrence parsed from wire bytes, so typed fields arrive as unknown fields."""
    occ = _gen.Occurrence(symbol=symbol, symbol_roles=roles, range=rng or [],
                          enclosing_range=enclosing or [])
    data = occ.SerializeToString() + extra
    if typed_rng:
        data += _typed(8 if len(typed_rng) == 3 else 9, typed_rng)
    if typed_enclosing:
        data += _typed(10 if len(typed_enclosing) == 3 else 11, typed_enclosing)
    parsed = _gen.Occurrence()
    parsed.ParseFromString(data)
    return parsed


def _index(*occurrences: Any, path: str = "a.py", symbols: tuple = ()) -> Any:
    doc = _gen.Document(relative_path=path, language="python")
    for name in symbols:
        doc.symbols.add(symbol=name)
    for occ in occurrences:
        doc.occurrences.add().CopyFrom(occ)
    index = _gen.Index()
    index.documents.add().CopyFrom(doc)
    return index


def _positions(index: Any) -> List[tuple]:
    return [(doc.relative_path, occ.symbol, tuple(occ.range), tuple(occ.enclosing_range))
            for doc in index.documents for occ in doc.occurrences]


class TestAdoptTypedRanges:
    def test_the_typed_fields_become_the_arrays(self) -> None:
        index = _index(
            _occurrence("f", roles=1, typed_rng=[0, 6, 12], typed_enclosing=[0, 0, 2, 1]),
            _occurrence("g", typed_rng=[3, 1, 4, 9]),
        )
        assert all(not len(o.range) for o in index.documents[0].occurrences), "reach: typed only"
        assert adopt_typed_ranges(index) == 3  # two ranges, one enclosing range
        first, second = index.documents[0].occurrences
        assert list(first.range) == [0, 6, 12]
        assert list(first.enclosing_range) == [0, 0, 2, 1]
        assert list(second.range) == [3, 1, 4, 9]
        assert not len(second.enclosing_range)

    def test_a_zero_left_off_the_wire_is_read_as_zero(self) -> None:
        index = _index(_occurrence("f", typed_rng=[0, 0, 5]))
        adopt_typed_ranges(index)
        assert list(index.documents[0].occurrences[0].range) == [0, 0, 5]

    def test_a_typed_range_wins_over_an_array(self) -> None:
        index = _index(_occurrence("s", rng=[9, 9, 9], enclosing=[9, 0, 9, 9],
                                   typed_rng=[1, 2, 3], typed_enclosing=[1, 0, 4]))
        adopt_typed_ranges(index)
        occ = index.documents[0].occurrences[0]
        assert list(occ.range) == [1, 2, 3]
        assert list(occ.enclosing_range) == [1, 0, 4]

    def test_an_index_in_the_arrays_is_left_as_it_is(self) -> None:
        index = _index(_occurrence("s", rng=[1, 2, 3], enclosing=[1, 0, 4, 1]))
        before = index.SerializeToString()
        assert adopt_typed_ranges(index) == 0
        assert index.SerializeToString() == before

    def test_an_unknown_field_that_is_not_a_range_is_left_alone(self) -> None:
        # field 12, a varint; and field 8 as a varint, which is not the typed message
        index = _index(
            _occurrence("s", extra=_varint((12 << 3) | 0) + _varint(5)),
            _occurrence("t", extra=_varint((8 << 3) | 0) + _varint(5)),
        )
        assert adopt_typed_ranges(index) == 0
        assert all(not len(o.range) for o in index.documents[0].occurrences)

    def test_a_typed_message_that_is_not_varints_raises(self) -> None:
        # a length-delimited field 8 whose body ends inside a varint
        index = _index(_occurrence("s", extra=_varint((8 << 3) | 2) + _varint(1) + b"\x88"))
        with pytest.raises(IndexError):
            adopt_typed_ranges(index)


class TestReadIndex:
    def test_it_parses_the_bytes_and_adopts_the_typed_fields(self) -> None:
        typed = _index(_occurrence("f", roles=1, typed_rng=[0, 6, 12]))
        index = read_index(typed.SerializeToString())
        assert [d.relative_path for d in index.documents] == ["a.py"]
        assert list(index.documents[0].occurrences[0].range) == [0, 6, 12]

    def test_bytes_that_are_not_an_index_raise_the_decode_error(self) -> None:
        from google.protobuf.message import DecodeError

        with pytest.raises(DecodeError):
            read_index(b"\xff\xff\xff\xff")

    def test_a_typed_only_index_gives_symbols_where_the_plain_parse_raises(self) -> None:
        """The failure a newer producer would cause: with no array there is no span."""
        symbol = "scip-python python pkg 1.0 `a`/f()."
        data = _index(_occurrence(symbol, roles=1, typed_rng=[0, 4, 5]),
                      symbols=(symbol,)).SerializeToString()
        plain = _gen.Index()
        plain.ParseFromString(data)
        with pytest.raises(ValueError, match="3 or 4 elements; got 0"):
            scip_index_to_symbols(plain)
        (found,) = scip_index_to_symbols(read_index(data))
        assert (found.name, found.span.start_line, found.span.start_col) == ("f", 1, 4)

    def test_a_typed_enclosing_range_keeps_the_calls_inside_the_body(self) -> None:
        """A producer that keeps ``range`` and moves only the enclosing range.

        Nothing raises without the reader: the caller's extent falls back to
        its name token, so the call two lines below belongs to nobody.
        """
        caller = "scip-python python pkg 1.0 `a`/caller()."
        callee = "scip-python python pkg 1.0 `a`/callee()."
        data = _index(
            _occurrence(caller, roles=1, rng=[0, 4, 10], typed_enclosing=[0, 0, 3, 0]),
            _occurrence(callee, roles=1, rng=[5, 4, 10], typed_enclosing=[5, 0, 6, 0]),
            _occurrence(callee, rng=[2, 4, 10]),
            symbols=(caller, callee),
        ).SerializeToString()

        def calls(index: Any) -> List[tuple]:
            symbols = scip_index_to_symbols(index)
            by_id = {s.id: s.name for s in symbols}
            edges = scip_index_to_call_edges(
                index, resolve_symbol=MonikerResolver(symbols), run_id="run")
            return [(by_id[e.src], by_id[e.dst]) for e in edges if e.edge_type == "calls"]

        plain = _gen.Index()
        plain.ParseFromString(data)
        assert calls(plain) == [], "reach: without the reader the call is lost, silently"
        assert calls(read_index(data)) == [("caller", "callee")]


class TestTheBackendsRecordings:
    def test_there_is_a_recording_of_each_backend(self) -> None:
        owners = {path.parents[2].name for path in RECORDINGS}
        assert owners == {"hypergumbo-lang-rust-analyzer", "hypergumbo-lang-scip-go",
                          "hypergumbo-lang-scip-java", "hypergumbo-lang-scip-python",
                          "hypergumbo-lang-scip-typescript"}

    @pytest.mark.parametrize("path", RECORDINGS, ids=lambda p: f"{p.parents[2].name}/{p.parent.name}")
    def test_a_recording_reads_the_same_in_the_other_form(self, path: Path) -> None:
        recorded = path.read_bytes()
        other = in_the_other_form(recorded)
        assert other != recorded, "reach: the bytes really are in another form"
        was = _positions(read_index(recorded))
        assert was and any(rng for _, _, rng, _ in was), "reach: the recording has positions"
        assert _positions(read_index(other)) == was

    def test_the_two_forms_are_both_on_record(self) -> None:
        """scip-java's and scip-go's recordings are typed, the other three tools' are arrays."""
        forms = {}
        for path in RECORDINGS:
            index = _gen.Index()
            index.ParseFromString(path.read_bytes())
            forms.setdefault(path.parents[2].name, set()).add(bool(adopt_typed_ranges(index)))
        assert forms.pop("hypergumbo-lang-scip-java") == {True}
        assert forms.pop("hypergumbo-lang-scip-go") == {True}
        assert set().union(*forms.values()) == {False}
