# SPDX-License-Identifier: AGPL-3.0-or-later
"""What an unresolved call was not decided among: ``meta["candidates"]``.

The rule of the shared call resolution is "unresolved beats a guess"
(ADR-0064 ruling 3): where a lookup finds several declarations and no
evidence for one, it binds none and KEEPS the candidates. Until this key
they were kept only on the in-memory ``LookupResult``; the written stub said
"unresolved" and not among what, so a reader could not tell a call into a
library from a call the repository answers twice (INV-jutog).

THE FACT. On an unresolved call-family edge: the node ids of the in-repository
declarations a lookup refused to choose among. It is a statement about a
REFUSAL that happened, so a stub nothing looked up carries none: an absent
key means "no lookup refused a choice here", never "no declaration has this
name".

WHO WRITES IT.

* An analyzer, when its own lookup refuses a tie
  (``analyze.base.refused_tie``): through ``make_unresolved_edge``'s
  ``candidates=``.
* A linker, which never edits its input: it reports ``(stub id, ids)`` in
  ``LinkerResult.refused`` and the registry stamps the stub once the linker
  has returned (``linkers.registry.stamp_refused``), as it stamps a stated
  consumption. A linker saw the analyzer's facts, so its list replaces an
  analyzer's; of two linkers the earlier stands, having refused with the
  narrower evidence.

THE SHAPE. A flat list of ids, sorted, at most ``CANDIDATES_CAP``; when more
were found, ``meta["candidates_cut"]`` says how many were left out, so a cut
list is never read as the whole set. Fewer than two candidates is no tie and
writes nothing. Both keys are per-call-site facts (``axis_meta_keys``): a
stub that stands for several call sites keeps the singular key only where
every site agrees.

A REACH ONLY FOR ONE CALLABLE'S OVERLOADS. A list whose candidates are all
declarations of one qualified name is a call left tied among the overloads
of one callable, the owner known (ADR-0064 ruling 4): the call runs one of
them, and ``dead-code-maybe`` reaches each
(``commands.dead_code_evidence.tied_overload_hops``).
A linker with no evidence the analyzer lacked does not answer such a stub
(``inherited_calls``, in a language whose overloads it does not judge by
their parameters' types; ``method_call_recovery``), rather than pick among
the overloads, or walk to a namesake, as it would for a stub that states
none.
A list of same-named declarations of DIFFERENT qualified names is not a
reach: which owner is meant is what was not known, and reading it as reach
would bring back the binds by name that the rule above removed.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Final

CANDIDATES_KEY: Final[str] = "candidates"
CANDIDATES_CUT_KEY: Final[str] = "candidates_cut"

#: The most ids one stub lists. A name with more holders than this says
#: little by its list; the count left out is kept beside it.
CANDIDATES_CAP: Final[int] = 8


def listed(ids: Iterable[str] | None) -> tuple[list[str], int]:
    """What a stub lists of a refused choice among ``ids``: the sorted ids up
    to ``CANDIDATES_CAP``, and how many were cut. ``([], 0)`` for fewer than
    two distinct ids, which is no tie. The two writers put the pair under
    ``CANDIDATES_KEY`` and ``CANDIDATES_CUT_KEY`` themselves, by name."""
    kept = sorted(set(ids or ()))
    if len(kept) < 2:
        return [], 0
    return kept[:CANDIDATES_CAP], max(0, len(kept) - CANDIDATES_CAP)


def of_one_callable(ids: object, qualified_name_of: Callable[[str], str | None]) -> bool:
    """Is a candidate list a tie among declarations of ONE qualified name:
    the overloads of one callable, its owner known (ADR-0064 ruling 4)?

    Such a list says the call runs one of them. A reader that asks what MAY
    run reaches each (``commands.dead_code_evidence.tied_overload_hops``), and a
    linker asks which callables a stub is tied among (:func:`tied_callables`). A list of declarations of different
    qualified names (two packages that each supply a name) is the weaker
    statement of the module docstring: which owner is meant was not known.
    Fewer than two ids, or an id with no qualified name: no."""
    return _one_callable(ids, qualified_name_of) is not None


def _one_callable(ids: object, qualified_name_of: Callable[[str], str | None]) -> str | None:
    """The one qualified name the declarations ``ids`` share
    (:func:`of_one_callable`), or ``None``."""
    if not isinstance(ids, list) or len(ids) < 2:
        return None
    names = {qualified_name_of(i) if isinstance(i, str) else None for i in ids}
    return (next(iter(names)) or None) if len(names) == 1 else None


def tied_callables(
    meta: Mapping[str, object] | None, qualified_name_of: Callable[[str], str | None],
) -> set[str]:
    """The qualified names of the callables a stub's lists leave its call
    tied among (:func:`of_one_callable`), over every call site the stub
    stands for: ``candidates_values`` where its sites differ, else
    ``candidates``. Empty when no list is a tie of one callable."""
    return {
        name for ids in _site_lists(meta)
        if (name := _one_callable(ids, qualified_name_of)) is not None
    }


def every_site_tied(
    meta: Mapping[str, object] | None, qualified_name_of: Callable[[str], str | None],
) -> bool:
    """Is EVERY call site a stub stands for left tied among the overloads of
    one callable (:func:`of_one_callable`)? Then the repository answers each
    of its calls, and a reader that reports calls which may leave the
    repository has none here (``io_boundary``'s ``external_potential``).
    One site that states no such tie (``null`` among ``candidates_values``)
    may still leave: no."""
    return all(
        _one_callable(ids, qualified_name_of) is not None for ids in _site_lists(meta)
    )


def _site_lists(meta: Mapping[str, object] | None) -> list[object]:
    """A stub's candidate list per call site it stands for:
    ``candidates_values`` where its sites differ, else its one
    ``candidates`` (``None`` when it states none)."""
    meta = meta or {}
    sites = meta.get(CANDIDATES_KEY + "_values")
    return sites if isinstance(sites, list) and sites else [meta.get(CANDIDATES_KEY)]

