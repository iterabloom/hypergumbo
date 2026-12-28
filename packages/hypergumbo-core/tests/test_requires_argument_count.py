# SPDX-License-Identifier: AGPL-3.0-or-later
"""A catalogue row can depend on how many arguments the call writes.

``requires_argument_count`` on a row says: this row is true of a call only
when the call writes one of these numbers of arguments. JavaScript's ``new
Date()`` samples the host clock, ``new Date(ms)`` builds a value from the
number it is handed, and ``new Date(y, m, d)`` reads its fields in the host's
time zone; no receiver, mode or stream argument tells the three apart, and
the count does.

Pinned here: the loader (one count, several, and each value it refuses), the
reader of an edge's counts (one site, collapsed sites, a site that states
none), the lookup on every arm, the classification of an edge, that taint
derives no source from such a row, and the shipped JavaScript rows for
``Date`` with the members they leave out.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core import taint
from hypergumbo_core.io_boundary import (
    IoBoundaryCatalog,
    IoPrimitive,
    _narrow_by_argument_count,
    call_site_argument_counts,
    classify_call_in_catalog,
    load_catalog,
)

_HEAD = """provenance: builtin
language: javascript
status: in_progress
"""


def _catalog(tmp_path: Path, requirement: str, extra: str = "") -> IoBoundaryCatalog:
    path = tmp_path / "javascript.yaml"
    path.write_text(
        _HEAD + "host_info_read:\n  - module: Clock\n    functions: [Clock]\n"
        + (f"    requires_argument_count: {requirement}\n" if requirement else "") + extra)
    return IoBoundaryCatalog.from_yaml(path)


class TestTheLoader:
    def test_one_count(self, tmp_path: Path) -> None:
        (row,) = _catalog(tmp_path, "0").primitives
        assert row.requires_argument_count == (0,)

    def test_several_counts_sorted_and_without_repeats(self, tmp_path: Path) -> None:
        (row,) = _catalog(tmp_path, "[3, 0, 2, 2]").primitives
        assert row.requires_argument_count == (0, 2, 3)

    def test_a_row_without_the_key_requires_nothing(self, tmp_path: Path) -> None:
        (row,) = _catalog(tmp_path, "").primitives
        assert row.requires_argument_count is None

    @pytest.mark.parametrize("bad", ["-1", "true", '"0"', "1.5", "[]", "[0, -2]", "[0, yes]"])
    def test_anything_but_non_negative_integers_is_refused(self, tmp_path: Path, bad: str) -> None:
        """Such a value could equal no stated count: the row would read as a
        primitive that exists and match nothing."""
        with pytest.raises(ValueError, match="requires_argument_count"):
            _catalog(tmp_path, bad)

    def test_the_refusal_names_the_row(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError) as refused:
            _catalog(tmp_path, "-1")
        assert "'javascript'" in str(refused.value) and "'Clock'" in str(refused.value)
        assert "host_info_read" in str(refused.value)


class TestTheCountsOfAnEdge:
    def test_one_site(self) -> None:
        assert call_site_argument_counts({"argument_count": 0}) == (0,)

    def test_collapsed_sites_that_disagree(self) -> None:
        assert call_site_argument_counts({"argument_count_values": [0, 2, None]}) == (0, 2, None)

    def test_an_edge_that_states_none(self) -> None:
        assert call_site_argument_counts({}) == ()
        assert call_site_argument_counts(None) == ()

    def test_a_boolean_is_not_a_count(self) -> None:
        """``True == 1`` in Python: read as a count, it would match a row
        that requires one argument."""
        assert call_site_argument_counts({"argument_count": True}) == ()
        assert call_site_argument_counts({"argument_count_values": [True, 1]}) == (None, 1)

    def test_a_value_that_is_no_number_is_not_a_count(self) -> None:
        assert call_site_argument_counts({"argument_count": "0"}) == ()


def _row(counts: tuple[int, ...] | None) -> IoPrimitive:
    return IoPrimitive("host_info_read", "Clock", "Clock", "function",
                       requires_argument_count=counts)


class TestNarrowing:
    def test_a_row_is_kept_when_some_site_states_one_of_its_counts(self) -> None:
        row = _row((0, 2))
        assert _narrow_by_argument_count([row], (1, 2)) == [row]

    @pytest.mark.parametrize("stated", [(1,), (None,), (), None])
    def test_and_dropped_when_none_does(self, stated: Any) -> None:
        assert _narrow_by_argument_count([_row((0, 2))], stated) == []

    @pytest.mark.parametrize("stated", [(1,), (None,), (), None])
    def test_a_row_that_requires_nothing_is_kept_whatever_is_stated(self, stated: Any) -> None:
        row = _row(None)
        assert _narrow_by_argument_count([row], stated) == [row]


class TestTheLookup:
    """Each arm of ``lookup_with_module``: the module named, and no module."""

    def test_the_named_module(self, tmp_path: Path) -> None:
        catalog = _catalog(tmp_path, "0")
        found = catalog.lookup_with_module(
            "Clock", "Clock", call_construct="constructor", argument_counts=(0,))
        assert found is not None and found.boundary == "host_info_read"
        assert catalog.lookup_with_module(
            "Clock", "Clock", call_construct="constructor", argument_counts=(1,)) is None

    def test_no_module(self, tmp_path: Path) -> None:
        catalog = _catalog(tmp_path, "0")
        assert catalog.lookup_with_module(
            "Clock", "external", call_construct="constructor", argument_counts=(0,)) is not None
        assert catalog.lookup_with_module(
            "Clock", "external", call_construct="constructor", argument_counts=(1,)) is None

    def test_a_caller_that_passes_no_counts_matches_no_conditional_row(self, tmp_path: Path) -> None:
        """No fallback: an unstated count is not the required one."""
        catalog = _catalog(tmp_path, "0")
        assert catalog.lookup_with_module("Clock", "Clock", call_construct="constructor") is None

    def test_a_second_row_of_the_name_without_the_condition_still_matches(self, tmp_path: Path) -> None:
        """Control: the condition drops its own row only."""
        catalog = _catalog(
            tmp_path, "0",
            extra="logging:\n  - module: Clock\n    functions: [Clock]\n")
        found = catalog.lookup_with_module(
            "Clock", "Clock", call_construct="constructor", argument_counts=(5,))
        assert found is not None and found.boundary == "logging"


def _classify(meta: dict[str, Any], name: str = "Date") -> str | None:
    catalogs = {"typescript": load_catalog("typescript")}
    found, _ = classify_call_in_catalog(
        catalogs, f"typescript:Date:0-0:{name}:unresolved", meta)
    return found.boundary if found is not None else None


class TestTheShippedDateRows:
    """``io_primitives/javascript.yaml``, read through the classifier an
    edge goes through."""

    @pytest.mark.parametrize("count", [0, 2, 3, 4, 5, 6, 7])
    def test_a_construction_that_reads_the_clock_or_the_time_zone(self, count: int) -> None:
        assert _classify({"call_construct": "constructor", "argument_count": count}) == "host_info_read"

    @pytest.mark.parametrize("meta", [
        {"call_construct": "constructor", "argument_count": 1},   # a timestamp, a Date or a string
        {"call_construct": "constructor", "argument_count": 8},   # more than the constructor reads
        {"call_construct": "constructor"},                        # a spread: the count is not stated
    ])
    def test_a_construction_the_row_does_not_cover(self, meta: dict[str, Any]) -> None:
        assert _classify(meta) is None

    def test_one_clock_read_among_a_function_s_constructions_is_one(self) -> None:
        """Two constructions of one caller fold into one edge: ``new
        Date(ms)`` beside ``new Date()`` is still a clock read."""
        assert _classify({"call_construct": "constructor",
                          "argument_count_values": [1, 0]}) == "host_info_read"

    #: The 22 members ECMA-262 defines through LocalTime(t).
    LOCAL = (
        "getDate getDay getFullYear getHours getMilliseconds getMinutes getMonth "
        "getSeconds getTimezoneOffset setDate setFullYear setHours setMilliseconds "
        "setMinutes setMonth setSeconds toDateString toLocaleDateString "
        "toLocaleString toLocaleTimeString toString toTimeString").split()
    #: The 21 that compute on the value alone.
    VALUE_ONLY = (
        "getTime valueOf setTime getUTCDate getUTCDay getUTCFullYear getUTCHours "
        "getUTCMilliseconds getUTCMinutes getUTCMonth getUTCSeconds setUTCDate "
        "setUTCFullYear setUTCHours setUTCMilliseconds setUTCMinutes setUTCMonth "
        "setUTCSeconds toISOString toJSON toUTCString").split()

    def test_the_two_lists_are_the_43_named_members(self) -> None:
        """TypeScript 5.9.3's ``Date`` declares 44 members; the 44th is
        ``[Symbol.toPrimitive]``, which no call edge names."""
        assert len(self.LOCAL) == 22 and len(self.VALUE_ONLY) == 21
        assert not set(self.LOCAL) & set(self.VALUE_ONLY)

    @pytest.mark.parametrize("name", LOCAL)
    def test_a_local_time_member_reads_the_host(self, name: str) -> None:
        assert _classify({"call_construct": "method"}, name) == "host_info_read"

    @pytest.mark.parametrize("name", VALUE_ONLY)
    def test_a_member_that_computes_on_the_value_is_no_read(self, name: str) -> None:
        assert _classify({"call_construct": "method"}, name) is None

    @pytest.mark.parametrize("name, read", [("now", True), ("parse", True), ("UTC", False)])
    def test_the_constructor_s_own_functions(self, name: str, read: bool) -> None:
        assert (_classify({"call_construct": "method"}, name) == "host_info_read") is read

    def test_a_construction_that_names_no_module_is_no_read(self) -> None:
        """``const Date = make(); new Date()`` constructs the file's own
        value and names no module; ``Date`` is an ambiguous name, so only a
        construction named as the global's matches."""
        catalog = load_catalog("javascript")
        assert catalog.lookup_with_module(
            "Date", "external", call_construct="constructor", argument_counts=(0,)) is None
        assert catalog.lookup_with_module(
            "Date", "Date", call_construct="constructor", argument_counts=(0,)) is not None

    def test_a_parse_the_analysis_cannot_name_is_no_read(self) -> None:
        """``parse`` is every parser's name: without a module it matches
        nothing (the catalogue's ``ambiguous_names``)."""
        catalog = load_catalog("javascript")
        assert catalog.lookup_with_module("parse", "external", call_construct="function") is None
        assert catalog.lookup_with_module("parse", "JSON", call_construct="method") is None

    @pytest.mark.parametrize("module", ["Date", "CallableFunction", "NewableFunction"])
    def test_the_type_is_granted_complete(self, module: str) -> None:
        """A call on it that matches no row is one the catalogue has read,
        not one it does not know."""
        assert load_catalog("javascript").module_io_is_enumerated(module)

    def test_function_is_not_granted(self) -> None:
        """``new Function(code)`` evaluates source. A grant is asked before
        the sink rows are, so one on ``Function`` would make that
        construction an examined negative
        (``test_non_boundary_sink_is_examined.py`` pins the site)."""
        assert not load_catalog("javascript").module_io_is_enumerated("Function")


class TestTheOtherBuiltInTypesRead:
    """The errors, buffers, typed arrays, iterator interfaces and reflection
    objects: granted, with the one member that reads the host rowed."""

    TYPED = ("Int8Array Uint8Array Uint8ClampedArray Int16Array Uint16Array Int32Array "
             "Uint32Array Float16Array Float32Array Float64Array BigInt64Array BigUint64Array").split()
    OTHERS = (
        "Error EvalError RangeError ReferenceError SyntaxError TypeError URIError "
        "AggregateError ArrayBuffer SharedArrayBuffer DataView Atomics Iterator "
        "IteratorObject IterableIterator ArrayIterator MapIterator SetIterator "
        "StringIterator RegExpStringIterator Generator AsyncGenerator AsyncIterator "
        "AsyncIterableIterator AsyncIteratorObject Proxy Reflect WeakRef "
        "FinalizationRegistry").split()

    @pytest.mark.parametrize("module", TYPED + OTHERS)
    def test_granted(self, module: str) -> None:
        assert load_catalog("javascript").module_io_is_enumerated(module)

    @pytest.mark.parametrize("module", TYPED)
    def test_a_typed_array_formatted_by_the_host_locale_is_a_read(self, module: str) -> None:
        catalog = load_catalog("javascript")
        found = catalog.lookup_with_module("toLocaleString", module, call_construct="method")
        assert found is not None and found.boundary == "host_info_read"
        assert catalog.lookup_with_module("slice", module, call_construct="method") is None

    @pytest.mark.parametrize("module", ["Intl", "Intl.DateTimeFormat", "DisposableStack", "SuppressedError"])
    def test_what_was_not_read_is_not_granted(self, module: str) -> None:
        """Control: a grant is per type read. ``Intl`` takes the host's
        locale and time zone by default and stays withheld."""
        assert not load_catalog("javascript").module_io_is_enumerated(module)


def test_taint_derives_no_source_from_a_row_that_depends_on_the_count() -> None:
    """The source matcher reads no argument count: a source derived from the
    construction row would fire on ``new Date(ms)`` too. ``Date.now``, a row
    with no condition, is derived as before (the control)."""
    sources, _sinks, _ambiguous = taint._derive_auto_imports_from_io_primitives(
        Path(taint.__file__).parent / "io_primitives")
    names = {(s.module, s.name) for s in sources.get("javascript", ())}
    assert ("Date", "now") in names
    assert ("Date", "Date") not in names
