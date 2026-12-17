# SPDX-License-Identifier: MPL-2.0
"""Tests for the TUI search pane (``/``).

The pane is a second filter on the item list, controlled from its own bar:
while its query is not empty the list holds exactly the search hits, in
ranked order; a checkbox chooses whether the status and tag filters apply to
them. Closing the pane (Esc) restores the ordinary list with the item the
user found still selected and scrolled into view, appended to the list when
the ordinary filters would hide it.

The tracker here has sixty items, so that an item found near the end is off
screen in the ordinary list and closing the pane has to scroll to it.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from textual.css.query import NoMatches
from textual.widgets import Checkbox, DataTable, Input, Tree

from hypergumbo_tracker.trackerset import TrackerSet
from hypergumbo_tracker.tui import TrackerApp

from helpers import make_test_config, make_test_config_dict

# The sixty titles are alike on purpose; the tracker's near-duplicate warning
# on add is not what these tests are about.
pytestmark = pytest.mark.filterwarnings("ignore:.*is similar to existing")

N_ITEMS = 60
STANDARD = (100, 24)
COMPACT = (50, 18)


def _make_tracker_set(tmp_path: Path) -> tuple[TrackerSet, list[str]]:
    """Sixty items; the last is the only one about "zeppelin", item 30 is done."""
    root = tmp_path / ".agent"
    for d in [
        root / "tracker" / ".ops",
        root / "tracker-workspace" / ".ops",
        root / "tracker-workspace" / "stealth",
    ]:
        d.mkdir(parents=True, exist_ok=True)
    (root / "tracker" / "config.yaml").write_text(yaml.dump(make_test_config_dict()))
    ts = TrackerSet(root, config=make_test_config())
    ids: list[str] = []
    for n in range(N_ITEMS):
        title = f"Routine chore number {n}"
        status = "todo_hard"
        if n == N_ITEMS - 1:
            title = "Inflate the zeppelin hangar"
        if n == 30:
            title = "Zeppelin mooring mast"
            status = "done"
        ids.append(ts.add(kind="work_item", title=title, status=status, priority=2))
    return ts, ids


@pytest.fixture()
def tracker(tmp_path: Path) -> tuple[TrackerSet, list[str]]:
    return _make_tracker_set(tmp_path)


async def _settle(pilot: Any, app: TrackerApp, table_id: str = "#std-table") -> None:
    """Wait for the table to fill and any index build to finish."""
    for _ in range(50):
        await pilot.pause()
        try:
            if app.query_one(table_id, DataTable).row_count > 0:
                break
        except NoMatches:
            continue
    await app.workers.wait_for_complete()
    await pilot.pause()


def _row_ids(app: TrackerApp, table_id: str = "#std-table") -> list[str]:
    table = app.query_one(table_id, DataTable)
    return [str(k.value) for k in table.rows]


def _cursor_id(app: TrackerApp, table_id: str = "#std-table") -> str:
    table = app.query_one(table_id, DataTable)
    return _row_ids(app, table_id)[table.cursor_row]


async def _type(pilot: Any, app: TrackerApp, text: str) -> None:
    app.query_one("#search-input", Input).value = text
    await pilot.pause()
    await app.workers.wait_for_complete()
    await pilot.pause()


class TestOpening:
    async def test_slash_opens_the_pane_and_focuses_its_input(self, tracker: Any) -> None:
        ts, _ = tracker
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            assert app.query_one("#search-pane").display is False
            await pilot.press("slash")
            await pilot.pause()
            assert app.query_one("#search-pane").display is True
            assert app.focused is app.query_one("#search-input", Input)
            # A second / while open only returns focus to the input.
            await pilot.press("enter")
            await pilot.press("slash")
            await pilot.pause()
            assert app._search_open is True
            assert app.focused is app.query_one("#search-input", Input)

    async def test_empty_query_keeps_the_ordinary_list(self, tracker: Any) -> None:
        ts, _ = tracker
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            before = _row_ids(app)
            await pilot.press("slash")
            await _settle(pilot, app)
            assert _row_ids(app) == before

    async def test_slash_is_ignored_when_the_terminal_is_too_small(self, tracker: Any) -> None:
        ts, _ = tracker
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=(30, 10)) as pilot:
            await pilot.pause()
            await pilot.press("slash")
            await pilot.pause()
            assert app._search_open is False


class TestResults:
    async def test_id_prefix_lists_exactly_that_item(self, tracker: Any) -> None:
        ts, ids = tracker
        target = ids[42]
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            await pilot.press("slash")
            await _type(pilot, app, target)
            assert _row_ids(app) == [target]
            assert _cursor_id(app) == target
            assert app._selected_item_id == target

    async def test_keywords_list_ranked_hits_only(self, tracker: Any) -> None:
        ts, ids = tracker
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            await pilot.press("slash")
            await _type(pilot, app, "zeppel")
            # Both zeppelin items; the done one is listed because the
            # status filters are not applied by default.
            assert sorted(_row_ids(app)) == sorted([ids[30], ids[-1]])
            assert "2" in str(app.query_one("#search-status").render())

    async def test_within_filters_applies_status_and_tag_filters(self, tracker: Any) -> None:
        ts, ids = tracker
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            app._hidden_statuses.add("done")
            app._rebuild_in_place()
            await pilot.press("slash")
            await _type(pilot, app, "zeppelin")
            assert ids[30] in _row_ids(app)
            app.query_one("#search-scope", Checkbox).value = True
            await pilot.pause()
            assert _row_ids(app) == [ids[-1]]
            app.query_one("#search-scope", Checkbox).value = False
            await pilot.pause()
            assert ids[30] in _row_ids(app)

    async def test_no_hits_empties_the_list(self, tracker: Any) -> None:
        ts, _ = tracker
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            await pilot.press("slash")
            await _type(pilot, app, "nonexistentword")
            assert _row_ids(app) == []
            assert "0" in str(app.query_one("#search-status").render())

    async def test_enter_moves_focus_to_the_results(self, tracker: Any) -> None:
        ts, ids = tracker
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            await pilot.press("slash")
            await _type(pilot, app, "zeppelin")
            await pilot.press("enter")
            await pilot.pause()
            assert app.focused is app.query_one("#std-table", DataTable)
            assert app._search_open is True

    async def test_reload_while_searching_keeps_the_hits(self, tracker: Any) -> None:
        ts, ids = tracker
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            await pilot.press("slash")
            await _type(pilot, app, "zeppelin")
            hits = _row_ids(app)
            ts.add(kind="work_item", title="Zeppelin ballast", status="todo_hard", priority=2)
            app._rebuild_in_place(reload_items=True)
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            rows = _row_ids(app)
            assert set(hits) < set(rows) and len(rows) == 3

    async def test_reload_during_a_build_rebuilds_again(self, tracker: Any) -> None:
        ts, _ = tracker
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            await pilot.press("slash")
            await pilot.pause()
            # A reload lands while the first build is still running: that
            # build's index is stale when it finishes, so another starts.
            app._load_items()
            await app.workers.wait_for_complete()
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert app._search_index is not None
            assert app._search_index_generation == app._items_generation

    async def test_reorder_is_refused_while_searching(self, tracker: Any) -> None:
        ts, _ = tracker
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            await pilot.press("slash")
            await _type(pilot, app, "chore")
            await pilot.press("enter")
            before = _row_ids(app)
            await pilot.press("greater_than_sign")
            await pilot.pause()
            assert _row_ids(app) == before
            assert app._custom_order == []

    async def test_digits_type_into_the_query_with_the_filter_panel_open(self, tracker: Any) -> None:
        ts, _ = tracker
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            await pilot.press("f")
            await pilot.press("slash")
            await pilot.press("4", "2")
            await pilot.pause()
            assert app.query_one("#search-input", Input).value == "42"
            assert app._hidden_statuses == set()


class TestClosing:
    async def test_escape_restores_the_list_with_the_found_item_selected_and_visible(
        self, tracker: Any,
    ) -> None:
        ts, ids = tracker
        target = ids[-1]
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            assert not app._cursor_in_view() or _cursor_id(app) != target
            await pilot.press("slash")
            await _type(pilot, app, "hangar")
            await pilot.press("escape")
            await pilot.pause()
            await pilot.pause()
            assert app._search_open is False
            assert app.query_one("#search-pane").display is False
            assert len(_row_ids(app)) == N_ITEMS
            assert _cursor_id(app) == target
            assert app._cursor_in_view()
            assert app.focused is app.query_one("#std-table", DataTable)

    async def test_a_found_item_hidden_by_the_filters_stays_listed_until_left(
        self, tracker: Any,
    ) -> None:
        ts, ids = tracker
        hidden = ids[30]  # status done
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            app._hidden_statuses.add("done")
            app._rebuild_in_place()
            assert hidden not in _row_ids(app)
            await pilot.press("slash")
            await _type(pilot, app, "mooring")
            await pilot.press("escape")
            await pilot.pause()
            await pilot.pause()
            assert _cursor_id(app) == hidden
            assert app._cursor_in_view()
            # Moving off it and rebuilding drops it again.
            await pilot.press("up")
            await pilot.pause()
            app._rebuild_in_place()
            await pilot.pause()
            assert hidden not in _row_ids(app)

    async def test_escape_with_no_hits_keeps_the_previous_selection(self, tracker: Any) -> None:
        ts, ids = tracker
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            selected = _cursor_id(app)
            await pilot.press("slash")
            await _type(pilot, app, "nonexistentword")
            await pilot.press("escape")
            await pilot.pause()
            assert _cursor_id(app) == selected

    async def test_escape_clears_a_multi_selection_before_closing(self, tracker: Any) -> None:
        ts, _ = tracker
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            await pilot.press("slash")
            await _type(pilot, app, "chore")
            await pilot.press("enter", "space")
            await pilot.pause()
            assert app._multi_selected
            await pilot.press("escape")
            await pilot.pause()
            assert not app._multi_selected and app._search_open
            await pilot.press("escape")
            await pilot.pause()
            assert not app._search_open

    async def test_tree_mode_shows_results_as_a_table_and_returns_to_the_tree(
        self, tracker: Any,
    ) -> None:
        ts, ids = tracker
        target = ids[-1]
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            await pilot.press("t")
            await pilot.pause()
            tree = app.query_one("#item-tree", Tree)
            assert tree.display is True
            await pilot.press("slash")
            await _type(pilot, app, "hangar")
            assert tree.display is False
            assert app.query_one("#std-table", DataTable).display is True
            await pilot.press("escape")
            await pilot.pause()
            await pilot.pause()
            assert tree.display is True
            assert tree.cursor_node is not None
            assert tree.cursor_node.data == target

    async def test_closing_on_a_child_item_finds_it_below_its_parent(
        self, tmp_path: Path,
    ) -> None:
        """The tree search descends: the item found is a CHILD, so the first
        node the walk takes cannot be it. The test above cannot pin that: its
        target is a root item, and when it is the only one created in the
        fixture's last second it sorts last and is the first node taken
        (2 builds in 300 here; it left a scheduled run at 99% coverage)."""
        ts, ids = _make_tracker_set(tmp_path)
        child = ts.add(kind="work_item", title="Patch the dirigible envelope",
                       status="todo_hard", priority=2, parent=ids[0])
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            await pilot.press("t")
            await pilot.pause()
            tree = app.query_one("#item-tree", Tree)
            first_taken = tree.root.children[-1]
            assert first_taken.data != child and child not in [
                n.data for n in tree.root.children], "the child is not a root node"
            await pilot.press("slash")
            await _type(pilot, app, "dirigible")
            await pilot.press("escape")
            await pilot.pause()
            await pilot.pause()
            assert tree.cursor_node is not None
            assert tree.cursor_node.data == child
            assert tree.cursor_node.parent is not None
            assert tree.cursor_node.parent.data == ids[0]


class TestCompact:
    async def test_search_and_close_in_the_compact_tier(self, tracker: Any) -> None:
        ts, ids = tracker
        target = ids[-1]
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=COMPACT) as pilot:
            await _settle(pilot, app, "#item-table")
            await pilot.press("slash")
            await _type(pilot, app, "hangar")
            assert _row_ids(app, "#item-table") == [target]
            await pilot.press("enter")  # focus the results
            await pilot.press("enter")  # open the compact detail view
            await pilot.pause()
            assert app._in_detail
            await pilot.press("escape")  # back to the list, search still open
            await pilot.pause()
            assert not app._in_detail and app._search_open
            await pilot.press("escape")
            await pilot.pause()
            await pilot.pause()
            assert not app._search_open
            assert _cursor_id(app, "#item-table") == target


class TestGuards:
    async def test_events_from_other_widgets_are_ignored(self, tracker: Any) -> None:
        ts, _ = tracker
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            other_input = Input(id="other-input")
            app.on_input_submitted(Input.Submitted(other_input, "x"))
            other_box = Checkbox(id="other-box")
            app.on_checkbox_changed(Checkbox.Changed(other_box, True))
            assert app._search_within_filters is False
            assert app.focused is app.query_one("#std-table", DataTable)

    async def test_no_second_build_while_one_runs(self, tracker: Any) -> None:
        ts, _ = tracker
        app = TrackerApp(tracker_set=ts)
        async with app.run_test(size=STANDARD) as pilot:
            await _settle(pilot, app)
            app._search_index_building = True
            app._ensure_search_index()
            assert len(app.workers) == 0
