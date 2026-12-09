# SPDX-License-Identifier: AGPL-3.0-or-later
"""The structure of ``dead-code-maybe``'s candidate list: roots, name mentions
and the order the list is shown in.

``dead-code-maybe`` lists every production callable the walk from the seeds
does not reach. That list is an instrument of the map, and it stays whole: no
rule here removes a candidate. What this module adds is how to read it.

ROOTS. A candidate that other candidates alone call is dead exactly when they
are: its verdict is theirs. Each candidate names the candidates it hangs off
(:func:`candidate_roots`): an empty list for a ROOT, the root ids otherwise.
A candidate is a root when nothing calls it, or when something that is not a
candidate calls it (a test, a withheld callable, a file anchor), since then
its verdict is not only another candidate's. The rule runs per strongly
connected component of the candidates' own call graph, so a cycle that
nothing else calls is a root, every member of it, and a cycle under a root
hangs off that root. The graph is the walk's own (call-family edges and the
walk-only hops), so the label describes the same reachability the list does.

NAME MENTIONS. :func:`name_mentions` counts how often a candidate's short
name is written as a whole token in the production files of its language
family, outside its own lines. A function the map holds no call to, whose
name is written nowhere else, is the strongest case the list has; a written
name may be a call the analyzer missed, or a comment, a declaration or a
namesake: the count says which candidates to read with care and never
removes one (the owner's ruling, like ``config_name_hits``). ``None``, not
0, where the count was not taken: a name that is not an identifier
(``operator+``, a destructor) or a language none of whose files could be
read. A token is what the language writes as a name (``_TOKEN_BY_LANGUAGE``,
the C-like identifier elsewhere); an Erlang or Elixir ``name/arity`` is
counted as ``name``.

ORDER. :func:`confidence_order` puts the roots first, fewest mentions first
(an uncounted one after the counted), and then what hangs off them, in the
order of their first root: the short list of safe things first. Ties keep
the order the caller gave.

``call_family`` is the language grouping the unresolved-call walk uses as
well: languages whose source files call each other's declarations with no
foreign-function layer between them.
"""

from __future__ import annotations

import bisect
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any, Final

from .member_names import member_short_name
from .paths import is_test_file

#: Languages whose source files call each other's declarations with no
#: foreign-function layer between them, so an unresolved call written in one
#: may run a declaration of another (a C file calling a function that a C++
#: header defines). Every language not listed is a family of its own.
CALL_COMPATIBLE_LANGUAGES: Final[dict[str, str]] = {
    "c": "c-family", "cpp": "c-family", "objc": "c-family", "cuda": "c-family",
    "javascript": "js-family", "typescript": "js-family",
    "java": "jvm", "kotlin": "jvm", "scala": "jvm", "groovy": "jvm",
}

_IDENTIFIER: Final = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")

#: A name token where a language writes names differently from the C-like
#: default: a Lisp symbol may hold ``-``, ``!``, ``?``, ``*`` and the like;
#: a Ruby or Elixir name may end in ``?`` or ``!``. Scoped per language.
_LISP_TOKEN: Final = re.compile(r"[A-Za-z0-9_\-*+!?<>=$%&]+")
_SUFFIXED_TOKEN: Final = re.compile(r"[A-Za-z_][A-Za-z0-9_]*[?!]?")
_TOKEN_BY_LANGUAGE: Final[dict[str, re.Pattern[str]]] = {
    **dict.fromkeys(
        ("clojure", "commonlisp", "scheme", "racket", "fennel", "janet"), _LISP_TOKEN,
    ),
    **dict.fromkeys(("ruby", "elixir"), _SUFFIXED_TOKEN),
}

#: Erlang and Elixir analyzers name a function ``name/arity``; the source
#: writes ``name``.
_ARITY_SUFFIX: Final = re.compile(r"/[0-9]+$")


def _token_pattern(language: str | None) -> re.Pattern[str]:
    return _TOKEN_BY_LANGUAGE.get(language or "", _IDENTIFIER)


def call_family(language: str | None) -> str:
    """The family of ``language`` (:data:`CALL_COMPATIBLE_LANGUAGES`)."""
    return CALL_COMPATIBLE_LANGUAGES.get(language or "", language or "")


def candidate_roots(
    call_graph: Mapping[str, Iterable[str]], candidates: set[str],
) -> dict[str, list[str]]:
    """Each candidate's roots: ``[]`` for a root, else the sorted ids of the
    roots it hangs off (module docstring)."""
    callers: dict[str, set[str]] = {c: set() for c in candidates}
    inside: dict[str, list[str]] = {c: [] for c in candidates}
    for src, dsts in call_graph.items():
        for dst in dsts:
            if dst in candidates and src != dst:
                callers[dst].add(src)
                if src in candidates:
                    inside[src].append(dst)

    components = _components(sorted(candidates), inside)
    component_of = {m: i for i, members in enumerate(components) for m in members}
    roots: dict[int, set[str]] = {}
    hangs: dict[int, set[str]] = {}
    # Tarjan emits a component after every component it reaches: reversed,
    # each component comes after all of its callers.
    for index in reversed(range(len(components))):
        members = components[index]
        outside = set().union(*(callers[m] for m in members)) - set(members)
        if not outside or not outside <= candidates:
            roots[index] = set(members)
            hangs[index] = set()
            continue
        above = {component_of[c] for c in outside}
        hangs[index] = set().union(*(roots.get(t) or hangs[t] for t in above))
    return {c: sorted(hangs[component_of[c]]) for c in candidates}


def _components(nodes: list[str], edges: Mapping[str, list[str]]) -> list[list[str]]:
    """Strongly connected components (iterative Tarjan), each emitted after
    every component reachable from it."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    out: list[list[str]] = []
    for start in nodes:
        if start in index:
            continue
        work = [(start, iter(edges[start]))]
        index[start] = low[start] = len(index)
        stack.append(start)
        on_stack.add(start)
        while work:
            node, successors = work[-1]
            for nxt in successors:
                if nxt not in index:
                    index[nxt] = low[nxt] = len(index)
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, iter(edges[nxt])))
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            else:
                work.pop()
                if work:
                    parent = work[-1][0]
                    low[parent] = min(low[parent], low[node])
                if low[node] == index[node]:
                    members = []
                    while True:
                        member = stack.pop()
                        on_stack.discard(member)
                        members.append(member)
                        if member == node:
                            break
                    out.append(sorted(members))
    return out


def name_mentions(
    candidates: list[dict[str, Any]], nodes: list[dict[str, Any]], repo_root: Path,
) -> dict[str, int | None]:
    """How often each candidate's short name is written, as a whole token,
    in the production files of its language family outside its own lines
    (module docstring). Files are those the map holds nodes of."""
    result: dict[str, int | None] = {}
    wanted: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for candidate in candidates:
        short = _ARITY_SUFFIX.sub("", member_short_name(candidate.get("name") or ""))
        if not _token_pattern(candidate.get("language")).fullmatch(short):
            result[candidate["id"]] = None
            continue
        family = call_family(candidate.get("language"))
        wanted.setdefault(family, {}).setdefault(short, []).append(candidate)

    files: dict[str, set[str]] = {}
    pattern_of: dict[str, re.Pattern[str]] = {}
    for node in nodes:
        path = node.get("path")
        family = call_family(node.get("language"))
        if path and family in wanted and not is_test_file(path):
            files.setdefault(family, set()).add(path)
            pattern_of.setdefault(family, _token_pattern(node.get("language")))
    own_files = {
        (str(c.get("path") or ""), short)
        for names in wanted.values() for short, group in names.items() for c in group
    }

    counts: dict[tuple[str, str], int] = {}
    own_lines: dict[tuple[str, str], list[int]] = {}
    read: set[str] = set()
    for family, paths in files.items():
        names = wanted[family]
        for path in sorted(paths):
            try:
                text = (repo_root / path).read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            read.add(family)
            newlines: list[int] | None = None
            for match in pattern_of[family].finditer(text):
                token = match.group()
                if token not in names:
                    continue
                counts[(family, token)] = counts.get((family, token), 0) + 1
                if (path, token) in own_files:
                    if newlines is None:
                        newlines = [i for i, ch in enumerate(text) if ch == "\n"]
                    line = bisect.bisect_left(newlines, match.start()) + 1
                    own_lines.setdefault((path, token), []).append(line)

    for family, names in wanted.items():
        for short, group in names.items():
            for candidate in group:
                if family not in read:
                    result[candidate["id"]] = None
                    continue
                span = candidate.get("span") or {}
                first, last = span.get("start_line", 0), span.get("end_line", 0)
                lines = own_lines.get((str(candidate.get("path") or ""), short), [])
                inside = len([line for line in lines if first <= line <= last])
                result[candidate["id"]] = counts.get((family, short), 0) - inside
    return result


def _mentions_key(record: Mapping[str, Any]) -> tuple[bool, int]:
    mentions = record.get("name_mentions")
    return (mentions is None, mentions or 0)


def confidence_order(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """``records`` (each with ``id``, ``hangs_off`` and ``name_mentions``)
    most confident first (module docstring); ties keep the given order."""
    roots = sorted((r for r in records if not r["hangs_off"]), key=_mentions_key)
    position = {r["id"]: i for i, r in enumerate(roots)}
    members = sorted(
        (r for r in records if r["hangs_off"]),
        key=lambda r: (min(position[root] for root in r["hangs_off"]), _mentions_key(r)),
    )
    return roots + members
