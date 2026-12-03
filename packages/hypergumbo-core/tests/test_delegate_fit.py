# SPDX-License-Identifier: AGPL-3.0-or-later
"""Rule (f) of ``argument_fit``: two library delegate types of another family
or parameter count never convert, and a lambda takes only a delegate of its
own parameter count (WI-tosut).

C# overloads that differ only in the delegate they take
(``Timeout(.., Action<Context, TimeSpan, Task>)`` beside
``Timeout(.., Action<Context, TimeSpan, Task, Exception>)``;
``Execute(Action<Context, CancellationToken>)`` beside
``Execute<TResult>(Func<Context, CancellationToken, TResult>)``) are told
apart by a stated delegate type, and by a lambda's parameter count
(``arguments`` entry ``arity``). The families are the table's data
(``LanguageTypes.delegates``); a name a repository declaration means is no
library delegate; a language with no such data, or the same family and
count, says nothing.
"""
from __future__ import annotations

from typing import Any, Optional

import pytest

from hypergumbo_core.argument_fit import (
    MISMATCH, NOT_DECLARED, UNKNOWN, Meant, TypeWorld, fits,
)
from hypergumbo_core.arguments import argument_entry, well_formed


def _resolve(written: str) -> Optional[Meant]:
    """A name written with ``Mine`` in it is a repository declaration (the
    repository declares its own ``Func`` there)."""
    return Meant(frozenset({"Func#1"})) if "Mine" in written else NOT_DECLARED


WORLD = TypeWorld(
    argument_type=_resolve,
    parameter_type=lambda written, _callee: _resolve(written),
    ancestors=lambda ids: frozenset(),
    is_class=lambda ids: False,
)


def _fit(argument: dict[str, Any], parameter: str, language: str = "csharp") -> str:
    return fits(argument, parameter, language=language, world=WORLD)


@pytest.mark.parametrize(("given", "taking"), [
    ("Action<Context,TimeSpan,Task>", "Action<Context, TimeSpan, Task, Exception>"),
    ("Action<Context,CancellationToken>", "Func<Context, CancellationToken, TResult>"),
    ("Func<Context,string>", "Action<Context, string>"),
    ("Action", "Action<Context>"),
    ("System.Func<int>", "Func<Context, int>?"),
    ("Func<Dictionary<string,int>,int>", "Func<int, int, int>"),
])
def test_two_delegate_families_or_counts_are_a_mismatch(given: str, taking: str) -> None:
    assert _fit({"type": given}, taking) == MISMATCH


@pytest.mark.parametrize(("given", "taking"), [
    # The same family and count: variance may convert them.
    ("Func<Context,string>", "Func<Context, object>"),
    ("Action", "System.Action"),
    # Not a delegate family of the table.
    ("Action<int>", "Predicate<int>"),
    ("Expression<Func<int>>", "Func<int>"),
    # A repository declaration of the name is no library delegate.
    ("Mine.Func<int>", "Func<int, int>"),
    ("Func<Mine>", "Action<int>"),
])
def test_control_what_rule_f_does_not_decide(given: str, taking: str) -> None:
    assert _fit({"type": given}, taking) == UNKNOWN


def test_control_a_language_without_delegate_families() -> None:
    assert _fit({"type": "Action<A>"}, "Action<A, B>", language="java") == UNKNOWN


@pytest.mark.parametrize(("arity", "taking", "verdict"), [
    (1, "Func<Context, TimeSpan>", UNKNOWN),
    (0, "Func<Context, TimeSpan>", MISMATCH),
    (2, "Func<Context, CancellationToken, Task>", UNKNOWN),
    (1, "Func<Context, CancellationToken, Task>", MISMATCH),
    (0, "Action", UNKNOWN),
    (1, "Action", MISMATCH),
    (3, "System.Action<A, B, C>?", UNKNOWN),
    # No count stated (``delegate { }`` takes any), or no delegate family.
    (None, "Func<int>", UNKNOWN),
    (1, "Predicate<int>", UNKNOWN),
    (1, "Mine.Func<int>", UNKNOWN),
    (0, "Func<Mine, int>", UNKNOWN),
])
def test_a_lambda_takes_a_delegate_of_its_own_parameter_count(
    arity: Optional[int], taking: str, verdict: str,
) -> None:
    assert _fit(argument_entry(shape="lambda", arity=arity), taking) == verdict


@pytest.mark.parametrize("entry", [
    {"shape": "lambda", "arity": 2},
    {"label": "f", "shape": "lambda", "arity": 0},
])
def test_an_arity_on_a_lambda_is_read(entry: dict[str, Any]) -> None:
    assert well_formed([entry])


@pytest.mark.parametrize("entry", [
    {"shape": "null", "arity": 1},
    {"type": "int", "arity": 1},
    {"arity": 1},
    {"shape": "lambda", "arity": -1},
    {"shape": "lambda", "arity": True},
    {"shape": "lambda", "arity": "1"},
])
def test_an_arity_anywhere_else_is_not_read(entry: dict[str, Any]) -> None:
    assert not well_formed([entry])
    with pytest.raises(ValueError):
        argument_entry(**{("type_" if k == "type" else k): v for k, v in entry.items()})
