# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for ``run_order``: the order a self-selected run's files are handed
to pytest in (the cheapest first, a file a rule names counted as cheaper),
and the per-file seconds it is computed from."""
from __future__ import annotations

from hypergumbo_core.run_order import BOOST, file_seconds, ordered


def _runs(*seconds: float) -> dict[str, list[dict[str, object]]]:
    return {"runs": [{"seconds": s, "timestamp": "t"} for s in seconds]}


class TestFileSeconds:
    def test_a_files_cost_is_the_sum_of_its_tests_medians(self) -> None:
        timings = {
            "t/test_a.py::test_one": _runs(1.0, 3.0, 2.0),
            "t/test_a.py::TestK::test_two[x::y]": _runs(10.0),
            "t/test_b.py::test_b": _runs(0.5, 0.5),
        }
        assert file_seconds(timings) == {"t/test_a.py": 12.0, "t/test_b.py": 0.5}

    def test_only_the_recent_runs_count(self) -> None:
        """A test that was slow long ago is not slow now."""
        runs = _runs(90.0, 90.0, 90.0, 90.0, 90.0, 90.0, 1.0, 1.0, 1.0, 1.0, 1.0)
        assert file_seconds({"t/test_a.py::test_x": runs}) == {"t/test_a.py": 1.0}, (
            "the median of all eleven would be 90")

    def test_what_is_not_of_the_stores_shape_is_left_out(self) -> None:
        """Another version's store, or a hand-edited one: never a raise."""
        timings = {
            "packages.p.tests.test_dotted": _runs(4.0),       # names no file
            "t/test_a.py::test_no_runs": {"runs": []},
            "t/test_a.py::test_not_a_dict": [1.0],
            "t/test_a.py::test_runs_not_a_list": {"runs": "many"},
            "t/test_a.py::test_bad_values": {"runs": [{"seconds": "1"}, {"seconds": None},
                                                       {"seconds": True}, "x", {}]},
            "t/test_b.py::test_ok": {"runs": [{"seconds": "x"}, {"seconds": 2}]},
        }
        assert file_seconds(timings) == {"t/test_b.py": 2.0}
        assert file_seconds({}) == {}


_SECONDS = {"t/slow.py": 100.0, "t/mid.py": 10.0, "t/quick.py": 1.0, "t/gate.py": 15.0}


class TestOrdered:
    def test_the_cheapest_runs_first(self) -> None:
        assert ordered(["t/slow.py", "t/mid.py", "t/quick.py"], _SECONDS, set()) == [
            "t/quick.py", "t/mid.py", "t/slow.py"]

    def test_a_named_file_counts_as_cheaper_and_is_not_simply_first(self) -> None:
        """The gate takes 15 s and is named: it runs as a 1.5 s file would,
        after the 1 s file and before the 10 s one. A named file that takes
        200 s runs as a 20 s file would: behind everything cheaper."""
        files = ["t/slow.py", "t/mid.py", "t/quick.py", "t/gate.py"]
        assert ordered(files, _SECONDS, {"t/gate.py"}) == [
            "t/quick.py", "t/gate.py", "t/mid.py", "t/slow.py"]
        assert ordered(files, {**_SECONDS, "t/slow.py": 200.0}, {"t/slow.py"}) == [
            "t/quick.py", "t/mid.py", "t/gate.py", "t/slow.py"]
        assert BOOST == 10.0

    def test_the_boost_is_a_parameter(self) -> None:
        files = ["t/mid.py", "t/gate.py"]
        assert ordered(files, _SECONDS, {"t/gate.py"}, boost=1.0) == ["t/mid.py", "t/gate.py"]
        assert ordered(files, _SECONDS, {"t/gate.py"}, boost=2.0) == ["t/gate.py", "t/mid.py"]

    def test_a_file_never_timed_costs_the_median_of_those_that_were(self) -> None:
        """Neither first nor last on no evidence. Named, it is boosted from there."""
        files = ["t/slow.py", "t/new.py", "t/quick.py", "t/mid.py"]
        assert ordered(files, _SECONDS, set()) == [
            "t/quick.py", "t/new.py", "t/mid.py", "t/slow.py"], "the median of 100, 1, 10 is 10"
        assert ordered(files, _SECONDS, {"t/new.py"})[0] == "t/new.py"

    def test_with_no_timing_at_all_the_named_files_run_first_in_the_order_given(self) -> None:
        assert ordered(["t/c.py", "t/a.py", "t/b.py"], {}, {"t/b.py"}) == ["t/c.py", "t/a.py", "t/b.py"]
        assert ordered(["t/c.py", "t/a.py"], {"t/zzz.py": 4.0}, set()) == ["t/c.py", "t/a.py"]

    def test_ties_keep_the_order_given(self) -> None:
        seconds = {"t/a.py": 1.0, "t/b.py": 1.0, "t/c.py": 1.0}
        assert ordered(["t/c.py", "t/a.py", "t/b.py"], seconds, set()) == ["t/c.py", "t/a.py", "t/b.py"]

    def test_the_same_files_come_out_as_went_in(self) -> None:
        """Each once: an order never adds or drops a test."""
        files = ["t/slow.py", "t/quick.py", "t/slow.py", "t/unknown.py"]
        out = ordered(files, _SECONDS, {"t/not_in_the_run.py"})
        assert sorted(out) == ["t/quick.py", "t/slow.py", "t/unknown.py"]
        assert ordered([], _SECONDS, set()) == []
