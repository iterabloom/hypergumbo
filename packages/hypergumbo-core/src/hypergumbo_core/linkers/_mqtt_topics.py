# SPDX-License-Identifier: AGPL-3.0-or-later
"""Infrastructure linker helper: which MQTT subscriptions receive a message.

Every other broker the message-queue linker reads joins two sites on an EQUAL
name (``_name_args.pair_by_name``). An MQTT subscription names a FILTER, so the
join here is the broker's own rule, level by level (MQTT 5.0, section 4.7):

- ``+`` stands for one whole level, an empty one too;
- ``#`` stands only at the end, for any number of levels and for none:
  ``a/#`` receives ``a``;
- a topic whose first character is ``$`` (``$SYS/...``, ``$aws/...``) is not
  received through a filter that begins with a wildcard;
- ``$share/<group>/`` and ``$queue/`` before a filter name a group of
  subscribers and are no part of it.

A filter with a wildcard anywhere else is not valid and receives nothing, and
neither does a publisher that names a wildcard, which the broker refuses.

A topic built from parts is a PATTERN: the text that is known, with
``UNKNOWN_PART`` for each part that is not (``devices/{}/cmd``). An unknown part
stands for text inside its level. So ``f"devices/{id}/cmd"`` is joined to
``devices/+/cmd`` and to ``devices/7/cmd``, and not to ``devices/7/8/cmd``. A
part that holds a slash at run time is a join that is missed.

No join rests on wildcards and unknown parts alone: one level must be written
on both sides, and be equal. That is why a bare ``#`` (a logger, a bridge), a
``+/+`` and a topic that is one variable join nothing: an edge from every
publisher would say nothing about the code. Their sites are still in the map.

A join of two known names is ``literal`` or ``constant`` as elsewhere, wildcards
in the filter included, because the broker's answer is then certain. A join of
which either side is a pattern is ``pattern``: it asserts no topic, and
:class:`NameJoin` keeps the publisher's pattern as the identifier it compared.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Callable, Iterable, Iterator, TypeVar

from ._client_source import UNKNOWN_PART
from ._name_args import KIND_CONSTANT, KIND_LITERAL, KIND_UNRESOLVED, NameArg, NameJoin

#: The kind of a topic of which some levels are known.
KIND_PATTERN = "pattern"

_GROUP = re.compile(r"\A(?:\$share/[^/]*/|\$queue/)")
_WILDCARD = re.compile(r"[+#]")

S = TypeVar("S")
R = TypeVar("R")


def _is_known(level: str) -> bool:
    """Whether a level is text, all of it known."""
    return bool(level) and UNKNOWN_PART not in level and not _WILDCARD.search(level)


def topic_arg(template: str, written: str, is_literal: bool) -> NameArg:
    """How a site names its topic, given the template it was read as and the
    expression written there."""
    if template and UNKNOWN_PART not in template:
        if is_literal:
            return NameArg(template, KIND_LITERAL)
        return NameArg(template, KIND_CONSTANT, written)
    if any(_is_known(level) for level in _GROUP.sub("", template).split("/")):
        return NameArg(template, KIND_PATTERN, template)
    return NameArg(written, KIND_UNRESOLVED, written)


def _same_level(one: str, other: str) -> bool:
    """Whether two levels, of which either may hold unknown parts, can be one
    text."""
    if UNKNOWN_PART not in one and UNKNOWN_PART not in other:
        return one == other
    if UNKNOWN_PART in one and UNKNOWN_PART in other:
        begins = sorted((one.partition(UNKNOWN_PART)[0], other.partition(UNKNOWN_PART)[0]), key=len)
        ends = sorted((one.rpartition(UNKNOWN_PART)[2], other.rpartition(UNKNOWN_PART)[2]), key=len)
        return begins[1].startswith(begins[0]) and ends[1].endswith(ends[0])
    if UNKNOWN_PART in other:
        one, other = other, one
    parts = (re.escape(part) for part in one.split(UNKNOWN_PART))
    return re.fullmatch(".*".join(parts), other, re.DOTALL) is not None


@lru_cache(maxsize=65536)
def receives(topic_filter: str, topic: str) -> bool:
    """Whether a subscription to ``topic_filter`` receives a message published
    on ``topic`` (module docstring)."""
    if _WILDCARD.search(topic):
        return False
    wanted = _GROUP.sub("", topic_filter).split("/")
    sent = topic.split("/")
    if topic.startswith("$") and wanted[0] in ("+", "#"):
        return False
    open_ended = wanted[-1] == "#"
    if open_ended:
        wanted.pop()
    if any(_WILDCARD.search(level) and level != "+" for level in wanted):
        return False
    if len(sent) < len(wanted) or (len(sent) > len(wanted) and not open_ended):
        return False
    pairs = list(zip(wanted, sent))  # noqa: B905 - ``#`` takes the levels left over
    return any(_is_known(one) and one == other for one, other in pairs) and all(
        one == "+" or _same_level(one, other) for one, other in pairs)


def pair_by_filter(
    publishers: Iterable[S],
    subscribers: Iterable[R],
    topic_of: Callable[[S | R], NameArg],
    handled_apart: Callable[[R], tuple[str, ...]],
) -> Iterator[tuple[S, R, NameJoin]]:
    """``(publisher, subscriber, join)`` for every subscription a publisher's
    message arrives at.

    ``handled_apart`` gives the filters whose messages the subscriber's client
    hands to another function (paho's ``message_callback_add``): a message on a
    topic that is known and that one of them receives does not arrive at this
    one.
    """
    by_filter: dict[NameArg, list[R]] = {}
    for subscriber in subscribers:
        if topic_of(subscriber).kind != KIND_UNRESOLVED:
            by_filter.setdefault(topic_of(subscriber), []).append(subscriber)
    for publisher in publishers:
        sent = topic_of(publisher)
        if sent.kind == KIND_UNRESOLVED:
            continue
        for wanted, there in by_filter.items():
            if not receives(wanted.label, sent.label):
                continue
            kinds = {sent.kind, wanted.kind}
            join = (
                NameJoin(KIND_PATTERN, None, sent.label) if KIND_PATTERN in kinds
                else NameJoin(KIND_LITERAL if kinds == {KIND_LITERAL} else KIND_CONSTANT,
                              sent.label, None))
            for subscriber in there:
                if sent.value is None or not any(
                        receives(apart, sent.label) for apart in handled_apart(subscriber)):
                    yield publisher, subscriber, join
