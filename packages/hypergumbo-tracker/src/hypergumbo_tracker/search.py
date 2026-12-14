# SPDX-License-Identifier: MPL-2.0
"""Keyword and item-ID search over tracker items, for the TUI's search pane.

The search pane (``/`` in ``htrac tui``) is used mostly to find one item by
its ID, and otherwise to find items by a few remembered words. ``search``
therefore returns two groups, in this order:

1. **ID matches.** The query, lowercased and stripped, is compared with every
   item ID: an exact ID first, then IDs that start with the query (with or
   without the kind prefix, so ``lafop`` finds ``INV-lafop-…`` as well as
   ``INV-laf`` does), then IDs that contain it. The substring rank needs at
   least four characters, because a shorter fragment is inside too many
   proquint IDs to mean any one of them. A query with a space in it is not an
   ID and skips this group. Within a rank, IDs sort alphabetically.
2. **Keyword matches**, ranked by TF-IDF. Every query word has to match the
   item (AND), and every word also matches as a prefix of an indexed term, so
   the list narrows while the user is still typing the word. A prefix
   expansion counts half as much as the exact term, so ``route`` puts an item
   that says "route" above one that says only "routes". An item's score is
   the sum, over query words, of the best ``idf * weight`` among the terms the
   word matches, where ``weight`` is the item's l2-normalised sublinear-tf
   TF-IDF weight. Ties sort by ID. An item already in the ID group is not
   repeated.

The indexed text is the title (repeated ``TITLE_REPEAT`` times, which under
sublinear tf makes a title word count about twice a body word), the
description, the tags, the string-valued fields and the discussion messages
that are not tombstoned. Unlike ``clusters.item_text`` the text is not masked:
item IDs that an item mentions are words worth finding it by (the ID group
still ranks the item itself above the items that mention it).

Tokenizing and weighting reuse ``clusters.tokenize`` and
``clusters.tfidf_vectors``, the vectorizer validated for the tracker's short
items (BM25-style scorers did worse on them; see that module's docstring),
with no document-frequency cut: a word that appears in a single item is the
most useful thing a search can be given, while clustering drops it.

Cost, measured on this repository's tracker (4142 items, 2.8 million tokens,
54 thousand distinct terms, discussions included): building the index takes
about two seconds, a query a few milliseconds (a binary search of the sorted
vocabulary per word and a walk of the matching postings lists). That is why
the two groups are separate pieces: ``id_hits`` needs no index and is always
computed against the current items, while the TUI builds ``ItemSearchIndex``
in a worker thread and, until a rebuild finishes, answers keyword queries
from the previous index (``search`` drops its hits that are no longer items).
"""
from __future__ import annotations

import bisect
import math
from collections.abc import Collection, Sequence

from .clusters import tfidf_vectors, tokenize
from .models import CompiledItem

#: How many times the title's tokens are counted. With ``1 + ln(tf)`` term
#: frequency, three copies weigh about twice one copy.
TITLE_REPEAT = 3

#: Weight of a query word's match on a longer term it is a prefix of,
#: relative to an exact match.
PREFIX_FACTOR = 0.5

#: Shortest query that may match the middle of an ID.
MIN_ID_SUBSTRING = 4


def query_terms(query: str) -> list[str]:
    """The query's words, tokenized the way the items are."""
    return tokenize(query)


def _search_tokens(item: CompiledItem) -> list[str]:
    """The tokens indexed for *item*: title (repeated), description, tags,
    string fields and live discussion."""
    parts = [item.title] * TITLE_REPEAT
    parts.append(item.description)
    parts.extend(item.tags)
    parts.extend(v for v in item.fields.values() if isinstance(v, str))
    parts.extend(d.message for d in item.discussion if not d.is_tombstoned)
    return tokenize(" ".join(p for p in parts if p))


def _id_rank(item_id: str, query: str) -> int | None:
    """0 for an exact ID, 1 for a prefix (with or without the kind prefix),
    2 for a substring of at least ``MIN_ID_SUBSTRING`` characters, else None.
    Both arguments are lowercase."""
    if item_id == query:
        return 0
    bare = item_id.split("-", 1)[1] if "-" in item_id else item_id
    if item_id.startswith(query) or bare.startswith(query):
        return 1
    if len(query) >= MIN_ID_SUBSTRING and query in item_id:
        return 2
    return None


class ItemSearchIndex:
    """An inverted TF-IDF index over a fixed list of items."""

    def __init__(self, items: Sequence[CompiledItem]) -> None:
        self._ids = [it.id for it in items]
        vectors = tfidf_vectors([_search_tokens(it) for it in items], min_df=1, max_df=1.0)
        self._postings: dict[str, list[tuple[int, float]]] = {}
        for doc, vec in enumerate(vectors):
            for term, weight in vec.items():
                self._postings.setdefault(term, []).append((doc, weight))
        n = len(self._ids)
        self._idf = {
            t: math.log((1 + n) / (1 + len(p))) + 1.0 for t, p in self._postings.items()
        }
        self._vocab = sorted(self._postings)

    def _expansions(self, word: str) -> list[str]:
        """Indexed terms that start with *word* (the word itself included)."""
        start = bisect.bisect_left(self._vocab, word)
        end = start
        while end < len(self._vocab) and self._vocab[end].startswith(word):
            end += 1
        return self._vocab[start:end]

    def _word_scores(self, word: str) -> dict[int, float]:
        """Per document, the best ``idf * weight`` among the terms *word* matches."""
        best: dict[int, float] = {}
        for term in self._expansions(word):
            factor = 1.0 if term == word else PREFIX_FACTOR
            idf = self._idf[term]
            for doc, weight in self._postings[term]:
                score = idf * weight * factor
                if score > best.get(doc, 0.0):
                    best[doc] = score
        return best

    def keyword_hits(self, query: str) -> list[str]:
        """IDs of the items matching every word of *query*, best score first,
        ties by ID; empty when the query has no words."""
        words = query_terms(query)
        totals: dict[int, float] = {}
        for n, word in enumerate(words):
            scores = self._word_scores(word)
            totals = scores if n == 0 else {d: s + scores[d] for d, s in totals.items() if d in scores}
            if not totals:
                return []
        return [self._ids[d] for d in sorted(totals, key=lambda d: (-totals[d], self._ids[d]))]


def id_hits(query: str, item_ids: Sequence[str]) -> list[str]:
    """IDs matching *query* as an ID: exact, then prefix, then substring; a
    query with a space in it matches none."""
    needle = query.strip().lower()
    if not needle or any(c.isspace() for c in needle):
        return []
    ranked: list[tuple[int, str]] = []
    for item_id in item_ids:
        rank = _id_rank(item_id.lower(), needle)
        if rank is not None:
            ranked.append((rank, item_id))
    ranked.sort()
    return [item_id for _, item_id in ranked]


def search(
    query: str,
    item_ids: Sequence[str],
    index: ItemSearchIndex | None,
    within: Collection[str] | None = None,
) -> list[str]:
    """Item IDs matching *query*: ID matches among *item_ids*, then keyword
    matches from *index*.

    *index* may have been built from an older list of items (the TUI keeps
    answering from it while a rebuild runs) or be ``None`` (no build has
    finished yet, so only ID matches are returned); keyword hits that are not
    in *item_ids* are dropped. *within*, when given, keeps only the IDs in it
    (the TUI passes the items its status and tag filters show), without
    changing the order.
    """
    result = id_hits(query, item_ids)
    if index is not None:
        current = set(item_ids)
        seen = set(result)
        result.extend(
            i for i in index.keyword_hits(query.lower()) if i in current and i not in seen
        )
    if within is not None:
        result = [i for i in result if i in within]
    return result
