# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/_mqtt_topics.py
"""An MQTT subscription receives what the broker would send it, and nothing else."""
from __future__ import annotations

import pytest

from hypergumbo_core.linkers._mqtt_topics import pair_by_filter, receives, topic_arg
from hypergumbo_core.linkers._name_args import NameArg


@pytest.mark.parametrize("topic_filter, topic, received", [
    ("a/b", "a/b", True),
    ("a/b", "a/c", False),
    ("a/b", "A/b", False),
    ("a/b", "a/b/c", False),
    ("a/b", "/a/b", False),
    # ``+``: one whole level, an empty one too.
    ("a/+/c", "a/b/c", True),
    ("a/+/c", "a//c", True),
    ("a/+/c", "a/c", False),
    ("a/+/c", "a/b/b/c", False),
    ("a/+", "a/b/c", False),
    ("a+/b", "a+/b", False),
    ("a+/b/c", "ax/b/c", False),
    # ``#``: at the end, its parent level included.
    ("a/#", "a/b/c", True),
    ("a/#", "a", True),
    ("a/#", "ab/c", False),
    ("a/#/c", "a/b/c", False),
    ("a/b#", "a/b", False),
    ("a/#/c", "a/{}/c", False),
    ("a+/b", "{}/b", False),
    # A ``$`` topic and a filter that begins with a wildcard.
    ("+/broker/load", "$SYS/broker/load", False),
    ("#", "$SYS/broker/load", False),
    ("$SYS/#", "$SYS/broker/load", True),
    ("$SYS/broker/+", "$SYS/broker/load", True),
    # The group of a shared subscription is no part of the filter.
    ("$share/workers/a/+", "a/b", True),
    ("$share/workers/a/+", "workers/a/b", False),
    ("$queue/a/b", "a/b", True),
    ("a/$queue/b", "a/b", False),
    # Wildcards alone say nothing of the code.
    ("#", "a/b", False),
    ("+/+", "a/b", False),
    ("/+", "/b", False),
    ("+/b", "a/b", True),
    # A publisher may not name a wildcard.
    ("a/+", "a/+", False),
    ("a/#", "a/#", False),
    # An unknown part stands for text in its level.
    ("devices/+/cmd", "devices/{}/cmd", True),
    ("devices/7/cmd", "devices/{}/cmd", True),
    ("devices/7/8/cmd", "devices/{}/cmd", False),
    ("devices/+/state", "devices/{}/cmd", False),
    ("devices/{}/cmd", "devices/7/cmd", True),
    ("devices/dev-7/cmd", "devices/dev-{}/cmd", True),
    ("devices/hub-7/cmd", "devices/dev-{}/cmd", False),
    ("devices/dev-{}/cmd", "devices/{}-7/cmd", True),
    ("devices/dev-{}/cmd", "devices/hub-{}/cmd", False),
    ("devices/{}-in/cmd", "devices/{}-out/cmd", False),
    ("a.c/{}", "abc/{}", False),
    ("x/a.{}", "x/ab1", False),
    # No level is written on both sides.
    ("{}/{}", "devices/{}", False),
    ("a/#", "{}/cmd", False),
    ("{}/cmd", "devices/{}", False),
])
def test_a_filter_receives_a_topic(topic_filter: str, topic: str, received: bool) -> None:
    assert receives(topic_filter, topic) is received


@pytest.mark.parametrize("template, literal, arg", [
    ("a/b", True, NameArg("a/b", "literal")),
    ("a/b", False, NameArg("a/b", "constant", "T")),
    ("a/{}", False, NameArg("a/{}", "pattern", "a/{}")),
    # Some levels are text, and none is known whole.
    ("dev-{}", False, NameArg("T", "unresolved", "T")),
    ("$share/g/{}", False, NameArg("T", "unresolved", "T")),
    ("+/{}", False, NameArg("T", "unresolved", "T")),
    ("", True, NameArg("T", "unresolved", "T")),
])
def test_how_a_topic_is_known(template: str, literal: bool, arg: NameArg) -> None:
    assert topic_arg(template, "T", literal) == arg


def _paired(
    sent: NameArg, wanted: NameArg, apart: tuple[str, ...] = (),
) -> list[tuple[str, str | None, str | None]]:
    return [(join.kind, join.value, join.identifier) for _, _, join in pair_by_filter(
        [sent], [wanted], lambda arg: arg, lambda _: apart)]


LITERAL, CONSTANT = NameArg("a/b", "literal"), NameArg("a/b", "constant", "T")
PATTERN, UNRESOLVED = NameArg("a/{}", "pattern", "a/{}"), NameArg("a/b", "unresolved", "a/b")
WILDCARD = NameArg("a/+", "literal")


@pytest.mark.parametrize("sent, wanted, join", [
    (LITERAL, WILDCARD, ("literal", "a/b", None)),
    (CONSTANT, WILDCARD, ("constant", "a/b", None)),
    (LITERAL, CONSTANT, ("constant", "a/b", None)),
    (PATTERN, WILDCARD, ("pattern", None, "a/{}")),
    (LITERAL, PATTERN, ("pattern", None, "a/b")),
])
def test_what_a_join_says(
    sent: NameArg, wanted: NameArg, join: tuple[str, str | None, str | None],
) -> None:
    assert _paired(sent, wanted) == [join]


def test_an_unread_topic_joins_nothing() -> None:
    assert _paired(UNRESOLVED, WILDCARD) == _paired(LITERAL, UNRESOLVED) == []
    assert _paired(UNRESOLVED, UNRESOLVED) == []


def test_a_message_handled_apart_does_not_arrive() -> None:
    assert _paired(LITERAL, WILDCARD, ("a/b",)) == []
    assert _paired(LITERAL, WILDCARD, ("a/c",)) != []
    # Which of the topics a pattern stands for is not known.
    assert _paired(PATTERN, WILDCARD, ("a/b",)) != []
