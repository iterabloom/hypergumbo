# SPDX-License-Identifier: MPL-2.0
"""Tests for `hypergumbo_tracker.search`, the TUI search pane's engine.

The engine ranks item-ID matches (exact, then prefix, then substring) above
keyword matches, and ranks keyword matches by TF-IDF. These tests check the
ordering rules and the matching rules (every query word must match, each word
also matches as a prefix) on small hand-built item lists.
"""
from __future__ import annotations

from hypergumbo_tracker.models import CompiledItem, DiscussionEntry
from hypergumbo_tracker.search import ItemSearchIndex, id_hits, query_terms, search


def _item(
    id_: str, title: str, *, description: str = "", tags: list[str] | None = None,
    fields: dict[str, object] | None = None, discussion: list[DiscussionEntry] | None = None,
) -> CompiledItem:
    return CompiledItem(
        id=id_, kind="work_item", title=title, status="todo_hard",
        description=description, tags=tags or [], fields=fields or {},
        discussion=discussion or [],
    )


ITEMS = [
    _item("WI-furub-ruviv", "Cache invalidation drops entries",
          description="The cache layer forgets keys after a reload."),
    _item("WI-furab-kilin", "Linker misses Flask routes", tags=["linker", "flask"]),
    _item("INV-lafop-hivak", "Routes must have methods",
          fields={"statement": "Every route declares its HTTP methods"}),
    _item("WI-zitih-tuhod", "Tracker sync loses ops",
          description="See WI-furub-ruviv for the cache side.",
          discussion=[
              DiscussionEntry(by="human", actor="h", at="t", message="Seen again with stale journals"),
              DiscussionEntry(by="agent", actor="a", at="t", message="tombstoned words", is_tombstoned=True),
          ]),
]


class _Search:
    """``search`` over a fixed item list, with an index built from it."""

    def __init__(self, items: list[CompiledItem]) -> None:
        self._ids = [it.id for it in items]
        self._index = ItemSearchIndex(items)

    def search(self, query: str, within: set[str] | None = None) -> list[str]:
        return search(query, self._ids, self._index, within)


def _index() -> _Search:
    return _Search(ITEMS)


class TestQueryTerms:
    def test_lowercases_and_splits_like_the_vectorizer(self) -> None:
        assert query_terms("Cache  INVAL x") == ["cache", "inval"]

    def test_blank_query_has_no_terms(self) -> None:
        assert query_terms("   ") == []


class TestIdMatching:
    def test_exact_id_comes_first_case_insensitively(self) -> None:
        assert _index().search("wi-furub-ruviv")[0] == "WI-furub-ruviv"

    def test_id_prefix_matches_every_item_sharing_it(self) -> None:
        # Both WI-furub-ruviv and WI-furab-kilin start with "wi-fur"
        hits = _index().search("WI-fur")
        assert hits[:2] == ["WI-furab-kilin", "WI-furub-ruviv"]

    def test_bare_proquint_prefix_matches_without_the_kind_prefix(self) -> None:
        assert _index().search("lafop")[0] == "INV-lafop-hivak"

    def test_prefix_outranks_substring(self) -> None:
        # "hivak" is the second syllable of INV-lafop-hivak: a substring match
        # only, so an item whose ID starts with the query would come first.
        idx = _Search([*ITEMS, _item("WI-hivak-zzzzz", "Other")])
        assert idx.search("hivak")[:2] == ["WI-hivak-zzzzz", "INV-lafop-hivak"]

    def test_short_query_does_not_substring_match_ids(self) -> None:
        # "ru" is inside WI-furub-ruviv but too short to mean an ID fragment
        assert "WI-furub-ruviv" not in _index().search("ub")

    def test_id_match_ranks_above_items_that_mention_the_id(self) -> None:
        hits = _index().search("WI-furub-ruviv")
        assert hits == ["WI-furub-ruviv", "WI-zitih-tuhod"]


class TestKeywordMatching:
    def test_title_word_matches(self) -> None:
        assert _index().search("linker") == ["WI-furab-kilin"]

    def test_every_word_must_match(self) -> None:
        assert _index().search("routes methods") == ["INV-lafop-hivak"]
        assert _index().search("routes cache") == []

    def test_last_word_matches_as_a_prefix_while_typing(self) -> None:
        assert _index().search("cache inval") == ["WI-furub-ruviv"]

    def test_tags_fields_and_live_discussion_are_searched(self) -> None:
        assert _index().search("flask") == ["WI-furab-kilin"]
        assert _index().search("http") == ["INV-lafop-hivak"]
        assert _index().search("journals") == ["WI-zitih-tuhod"]

    def test_tombstoned_discussion_is_not_searched(self) -> None:
        assert _index().search("tombstoned") == []

    def test_title_hit_outranks_description_hit(self) -> None:
        # "cache" is in WI-furub-ruviv's title and only in WI-zitih-tuhod's
        # description.
        hits = _index().search("cache")
        assert hits == ["WI-furub-ruviv", "WI-zitih-tuhod"]

    def test_exact_word_outranks_prefix_expansion(self) -> None:
        idx = _Search([
            _item("WI-aaaaa-aaaaa", "route planner"),
            _item("WI-bbbbb-bbbbb", "routes table"),
        ])
        assert idx.search("route") == ["WI-aaaaa-aaaaa", "WI-bbbbb-bbbbb"]

    def test_no_match_and_blank_query_return_nothing(self) -> None:
        assert _index().search("zzzz") == []
        assert _index().search("") == []
        assert _index().search("  ") == []

    def test_empty_index(self) -> None:
        assert _Search([]).search("anything") == []

    def test_keyword_hits_on_a_wordless_query_is_empty(self) -> None:
        assert ItemSearchIndex(ITEMS).keyword_hits("x") == []


class TestScope:
    def test_within_restricts_results_and_keeps_ranking(self) -> None:
        hits = _index().search("cache", within={"WI-zitih-tuhod"})
        assert hits == ["WI-zitih-tuhod"]

    def test_within_applies_to_id_matches(self) -> None:
        assert _index().search("WI-furub-ruviv", within={"WI-furab-kilin"}) == []


class TestIndexAge:
    def test_without_an_index_only_ids_match(self) -> None:
        ids = [it.id for it in ITEMS]
        assert search("lafop", ids, None) == ["INV-lafop-hivak"]
        assert search("cache", ids, None) == []

    def test_hits_from_an_older_index_are_kept_only_for_current_items(self) -> None:
        old = ItemSearchIndex(ITEMS)
        current = ["WI-furub-ruviv"]  # WI-zitih-tuhod has since been deleted
        assert search("cache", current, old) == ["WI-furub-ruviv"]

    def test_id_hits_alone(self) -> None:
        assert id_hits("WI-FURUB-RUVIV", ["WI-furub-ruviv"]) == ["WI-furub-ruviv"]
        assert id_hits("two words", ["WI-furub-ruviv"]) == []
        assert id_hits("", ["WI-furub-ruviv"]) == []
