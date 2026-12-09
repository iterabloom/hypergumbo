# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every holder of a name is kept, and a lookup does not guess among them (WI-gizon).

The default symbol registry was a plain ``dict``: a second declaration of a
name overwrote the first, and the exact route of ``NameResolver.lookup``
returned the survivor at confidence 1.0, a guess made at registration where
the lookup could not see it (ADR-0064: unresolved beats a guess).
"""

from __future__ import annotations

from hypergumbo_core import resolved_by
from hypergumbo_core.ir import Span, Symbol
from hypergumbo_core.symbol_resolution import (
    MATCH_AMBIGUOUS,
    MATCH_CALLER_FILE,
    MATCH_EXACT,
    MATCH_PATH_HINT,
    MATCH_SUFFIX_AMBIGUOUS,
    HolderRegistry,
    NameResolver,
)


def _sym(name: str, path: str, line: int = 1) -> Symbol:
    return Symbol(
        id=f"python:{path}:{line}-{line}:{name}:function", name=name, kind="function",
        language="python", path=path, span=Span(line, line, 0, 0),
    )


UTIL = _sym("helper", "lib/util.py")
DECOY = _sym("helper", "lib/decoy.py")
MAIN = _sym("helper", "app/main.py")


def _registry(*symbols: Symbol) -> HolderRegistry:
    registry = HolderRegistry()
    for symbol in symbols:
        registry[symbol.name] = symbol
    return registry


# --- the registry ---------------------------------------------------------------


def test_the_last_writer_is_still_the_value_and_every_holder_is_kept() -> None:
    registry = _registry(UTIL, DECOY)
    assert registry["helper"] is DECOY
    assert registry.holders["helper"] == [UTIL, DECOY]


def test_writing_one_symbol_twice_keeps_one_holder() -> None:
    registry = _registry(UTIL, UTIL)
    assert registry.holders["helper"] == [UTIL]


def test_update_and_setdefault_record_holders_too() -> None:
    registry = HolderRegistry()
    registry.update({"helper": UTIL})
    registry.update([("helper", DECOY)], other=MAIN)
    assert registry.setdefault("helper", MAIN) is DECOY      # present: no write
    assert registry.setdefault("fresh", MAIN) is MAIN
    assert registry.holders == {"helper": [UTIL, DECOY], "other": [MAIN], "fresh": [MAIN]}


def test_a_built_registry_and_a_copy_keep_holders() -> None:
    assert HolderRegistry({"helper": UTIL}).holders == {"helper": [UTIL]}
    assert HolderRegistry(helper=UTIL).holders == {"helper": [UTIL]}


def test_removing_a_name_forgets_its_holders() -> None:
    registry = _registry(UTIL, DECOY)
    registry["other"] = MAIN
    del registry["helper"]
    assert registry.pop("other") is MAIN
    assert registry.pop("missing", None) is None
    assert registry.holders == {}


# --- the exact route --------------------------------------------------------------


def test_one_holder_is_found_as_before() -> None:
    result = NameResolver(_registry(UTIL)).lookup("helper")
    assert (result.symbol, result.match_type) == (UTIL, MATCH_EXACT)


def test_two_holders_are_a_tie_left_unresolved_with_its_candidates() -> None:
    result = NameResolver(_registry(UTIL, DECOY)).lookup("helper")
    assert result.symbol is None
    assert result.match_type == MATCH_AMBIGUOUS
    assert result.candidates == [UTIL, DECOY]


def test_an_import_hint_that_names_one_holder_chooses_it() -> None:
    result = NameResolver(_registry(UTIL, DECOY)).lookup("helper", path_hints=["lib/util"])
    assert (result.symbol, result.match_type) == (UTIL, MATCH_PATH_HINT)
    assert result.resolved_by == resolved_by.IMPORT
    single = NameResolver(_registry(UTIL, DECOY)).lookup("helper", path_hint="decoy")
    assert single.symbol is DECOY


def test_an_import_hint_that_names_several_is_no_choice() -> None:
    result = NameResolver(_registry(UTIL, DECOY)).lookup("helper", path_hints=["lib/"])
    assert result.symbol is None and result.match_type == MATCH_AMBIGUOUS


def test_the_caller_files_own_holder_is_chosen_when_the_resolver_knows_the_file() -> None:
    resolver = NameResolver(_registry(UTIL, MAIN, DECOY))
    resolver.current_file = ("/repo/app/main.py", "app/main.py")
    result = resolver.lookup("helper")
    assert (result.symbol, result.match_type) == (MAIN, MATCH_CALLER_FILE)
    assert result.resolved_by == resolved_by.SAME_FILE
    resolver.current_file = ("/repo/app/other.py", "app/other.py")
    assert resolver.lookup("helper").symbol is None


def test_an_absolute_symbol_path_matches_the_callers_absolute_path() -> None:
    absolute = _sym("helper", "/repo/app/main.py")
    resolver = NameResolver(_registry(UTIL, absolute))
    resolver.current_file = ("/repo/app/main.py", "app/main.py")
    assert resolver.lookup("helper").symbol is absolute


def test_a_passed_caller_path_is_used_for_the_own_file_step() -> None:
    result = NameResolver(_registry(UTIL, MAIN)).lookup("helper", caller_path="app/main.py")
    assert result.symbol is MAIN


def test_holders_lists_every_holder_of_a_name() -> None:
    assert NameResolver(_registry(UTIL, DECOY)).holders("helper") == [UTIL, DECOY]
    assert NameResolver({"helper": DECOY}).holders("helper") == [DECOY]
    assert NameResolver(_registry(UTIL)).holders("missing") == []


def test_a_plain_dict_registry_keeps_its_old_answer() -> None:
    result = NameResolver({"helper": DECOY}).lookup("helper")
    assert (result.symbol, result.match_type) == (DECOY, MATCH_EXACT)


# --- the suffix route ---------------------------------------------------------------


def test_a_qualified_key_with_two_holders_is_a_suffix_tie() -> None:
    a = Symbol(id="python:a.py:1-1:A.run:method", name="A.run", kind="method",
               language="python", path="a.py", span=Span(1, 1, 0, 0))
    b = Symbol(id="python:b.py:1-1:A.run:method", name="A.run", kind="method",
               language="python", path="b.py", span=Span(1, 1, 0, 0))
    registry = HolderRegistry()
    registry["A.run"] = a
    registry["A.run"] = b
    result = NameResolver(registry).lookup("run")
    assert result.symbol is None
    assert result.match_type == MATCH_SUFFIX_AMBIGUOUS
    assert result.candidates == [a, b]


def test_hints_that_match_several_suffix_candidates_do_not_pick_the_first() -> None:
    """WI-rovol: both candidates sit under the hint; the old route returned the first."""
    a = Symbol(id="python:lib/util/a.py:1-1:A.run:method", name="A.run", kind="method",
               language="python", path="lib/util/a.py", span=Span(1, 1, 0, 0))
    b = Symbol(id="python:lib/util/b.py:1-1:B.run:method", name="B.run", kind="method",
               language="python", path="lib/util/b.py", span=Span(1, 1, 0, 0))
    result = NameResolver({"A.run": a, "B.run": b}).lookup("run", path_hint="util")
    assert result.symbol is None
    assert result.match_type == MATCH_SUFFIX_AMBIGUOUS


# --- what an analyzer does with a refused tie ------------------------------------------


def test_refused_tie_is_a_lookup_that_kept_two_candidates_and_chose_none() -> None:
    from hypergumbo_core.analyze.base import refused_tie

    assert refused_tie(NameResolver(_registry(UTIL, DECOY)).lookup("helper")) is True
    assert refused_tie(NameResolver(_registry(UTIL)).lookup("helper")) is False   # found
    assert refused_tie(NameResolver(_registry(UTIL)).lookup("missing")) is False  # nothing held


def test_admit_filters_holders_before_any_other_rule() -> None:
    prototype = Symbol(id="llvm_ir:app/main.ll:1-1:helper:declaration", name="helper",
                       kind="declaration", language="llvm_ir", path="app/main.ll",
                       span=Span(1, 1, 0, 0))
    resolver = NameResolver(_registry(UTIL, prototype))
    resolver.current_file = ("app/main.ll",)
    defines_only = resolver.lookup("helper", admit=lambda s: s.kind != "declaration")
    assert (defines_only.symbol, defines_only.match_type) == (UTIL, MATCH_EXACT)
    # unfiltered, the own file's prototype is the own-file holder
    assert resolver.lookup("helper").symbol is prototype
    nothing = resolver.lookup("helper", admit=lambda s: False)
    assert nothing.symbol is None and not nothing.candidates


def test_admit_filters_suffix_candidates() -> None:
    a = Symbol(id="python:a.py:1-1:A.run:method", name="A.run", kind="method",
               language="python", path="a.py", span=Span(1, 1, 0, 0))
    f = Symbol(id="python:b.py:1-1:B.run:function", name="B.run", kind="function",
               language="python", path="b.py", span=Span(1, 1, 0, 0))
    resolver = NameResolver({"A.run": a, "B.run": f})
    assert resolver.lookup("run", admit=lambda s: s.kind == "function").symbol is f
    assert resolver.lookup("run", admit=lambda s: s.kind == "macro").symbol is None


def test_a_qualifier_hint_that_matches_no_holder_is_not_overruled_by_the_own_file() -> None:
    """``Other.helper`` written in main: the analyzer's single ``path_hint`` says
    where the target is. When it matches no holder (a module name the paths do
    not spell), the caller's own ``helper`` is not evidence for it: the
    own-file step would bind the call to the caller itself (Elm, alertmanager)."""
    resolver = NameResolver(_registry(UTIL, MAIN))
    resolver.current_file = ("app/main.py",)
    result = resolver.lookup("helper", path_hint="Views.Other")
    assert result.symbol is None and result.match_type == MATCH_AMBIGUOUS
    # a file's import scope (a list) is no claim about the target: the own file still wins
    assert resolver.lookup("helper", path_hints=["Views/Other"]).symbol is MAIN
