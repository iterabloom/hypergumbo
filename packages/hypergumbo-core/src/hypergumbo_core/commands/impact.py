# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo impact``: which tests reach a symbol, and what it can touch.

``impact_model.build_impact`` works out the answer. This module finds the
symbol the user named, says how good the survey behind the answer is, and
prints.

THE NAME. ``slice`` and ``explain`` accept part of a name and the stand-in of
an outside function; an answer about one symbol cannot. :class:`_Names` looks
among the functions, methods, constructors and types the survey found defined,
with whatever else makes a call or is called (a variable or a field that holds
a function), by ``slice.find_named_nodes`` without its rules for a path, so full
names only. Declarations of one
symbol, such as overloads, are answered together
(``impact_model.same_declaration_groups``). Two symbols are ambiguous, in one
file too: each is then offered with text that selects it and nothing else,
checked by looking that text up. A name that finds nothing is answered with
similar names, never with a walk from one of them.

THE SURVEY. ``survey.matches_tree`` is true when this run made the survey or
found it in the cache, whose key covers the files it was made from. For a file
given with ``--input``, or one lying in the repository's root, nothing compared
the two, so it is null and the text says so. ``survey.incomplete`` holds a
sentence for each part of the code the survey says it does not cover.

ONE DOCUMENT. :func:`render_text` is given the JSON document and nothing else,
so the text says nothing the JSON does not. Names and paths are the
repository's own text and go through ``terminal_text.visible``. An ambiguous or
unknown name is bad input: exit 2, with the choices on stderr, or on stdout as
the document under ``--format json``. No test found is an answer: exit 0.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
from collections.abc import Collection
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..axis_meta_keys import call_family_edge_types
from ..change_reach import CALLABLE_KINDS, HELPER, RUNS_BODY, SETUP, UNMARKED, place
from ..ir import Symbol
from ..member_names import member_short_name
from ..paths import path_ends_with
from ..ranking import STATIC_TEST_REACH_BLIND_SPOT
from ..schema import IMPACT_SCHEMA_VERSION
from ..slice import find_named_nodes
from ..supply_chain import collect_first_party_package_names
from ..symbol_kinds import container_kind_names, type_like_kind_names
from ..terminal_text import visible
from .impact_model import build_impact, same_declaration_groups
from .io_catalogs import _resolve_io_catalogs
from .output import _print_output_summary, add_schema_envelope
from .substrate import (
    _get_or_run_analysis,
    _load_command_substrate,
    _restores_declaration,
)

Row = dict[str, Any]


class _Names:
    """The symbols of a survey by the names a user may give them."""

    def __init__(self, nodes: Sequence[Row], edges: Sequence[Row]) -> None:
        self.nodes, self.edges = nodes, edges
        self.by_id = {node["id"]: node for node in nodes}
        family = call_family_edge_types()
        in_calls = {
            edge[end] for edge in edges if edge["type"] in family for end in ("src", "dst")
            if end == "src" or edge.get("is_resolved") is not False
        }
        wanted, containers = CALLABLE_KINDS | type_like_kind_names(), container_kind_names()
        self.pool = [
            Symbol.from_dict(node) for node in nodes
            if not node.get("protocol_origin") and (
                node["kind"] in wanted
                or (node["id"] in in_calls and node["kind"] not in containers)
            )
        ]

    def named(self, name: str, file: str | None = None) -> set[str]:
        """The ids ``name`` gives in full, in the files ending with ``file``."""
        pool = self.pool if file is None else [
            symbol for symbol in self.pool
            if path_ends_with(symbol.path, file.removeprefix("./"))
        ]
        return {symbol.id for symbol in find_named_nodes(pool, name, paths=False)}

    def symbols(self, ids: Iterable[str]) -> list[list[str]]:
        return same_declaration_groups(ids, self.nodes, self.edges)

    def choice(self, group: Sequence[str]) -> Row:
        """The row that offers this symbol, with the shortest text that selects
        it; an id, where nothing shorter does, selects one declaration of it."""
        node = self.by_id[group[0]]
        argument = shlex.quote(node["id"])
        for name, file in (
            (node["name"], None), (node.get("qualified_name"), None),
            (node["name"], node.get("path")),
        ):
            if name and self.named(name, file) == set(group):
                argument = shlex.quote(name) + (f" --file {shlex.quote(file)}" if file else "")
                break
        return {
            "id": node["id"], "name": node["name"], "kind": node["kind"],
            "language": node.get("language"), "path": node.get("path") or "",
            "line": (node.get("span") or {}).get("start_line"), "argument": argument,
        }

    def declarations(self, i: str) -> list[str]:
        """Every declaration of the symbol ``i`` is one of."""
        node = self.by_id[i]
        alike = [
            symbol.id for symbol in self.pool
            if symbol.name == node["name"] and symbol.path == node.get("path")
        ]
        return next(group for group in self.symbols(alike) if i in group)

    def like(self, name: str) -> list[str]:
        """The names that contain ``name``, whatever its case, else those that
        end in the same member (``Cart.add`` for ``Basket.add``). One id per
        name and file, the shortest names first."""
        part, member = name.lower(), member_short_name(name).lower()
        return self._matching(lambda other: part in other.lower()) or self._matching(
            lambda other: member_short_name(other).lower() == member)

    def _matching(self, wanted: Callable[[str], bool]) -> list[str]:
        found: dict[tuple[str, str], str] = {}
        for symbol in sorted(
            self.pool, key=lambda s: (len(s.name), *place(self.by_id[s.id])),
        ):
            name = symbol.qualified_name or symbol.name
            if wanted(name) or wanted(symbol.name):
                found.setdefault((symbol.path, name), symbol.id)
        return list(found.values())


def _resolved(names: _Names, symbol: str, file: str | None, limit: int) -> Row:
    """``status``, ``message``, ``choices``, and the ids to answer for."""
    groups = names.symbols(names.named(symbol, file))
    if len(groups) == 1:
        return {
            "status": "answered", "message": None, "ids": groups[0],
            "choices": {"total": 0, "shown": []},
        }
    where = f"in a file ending '{file}'" if file else ""
    if groups:
        status, choices = "ambiguous", groups
        message = " ".join(filter(None, (f"'{symbol}'", where, f"names {len(groups)} symbols.")))
        shown = groups[:limit or None]
    else:
        status, near = "not_found", names.like(symbol)
        message = (
            f"No function, method, constructor or type named '{symbol}' "
            f"is defined {where or 'here'}."
        )
        choices = [[i] for i in near]
        shown = [names.declarations(i) for i in near[:limit or None]]
    return {
        "status": status, "message": message, "ids": [],
        "choices": {"total": len(choices), "shown": [names.choice(group) for group in shown]},
    }


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _incomplete(limits: Mapping[str, Any]) -> list[str]:
    """What the survey says it left out, a sentence each."""
    said = [str(reason)] if (reason := limits.get("partial_results_reason")) else []
    if failed := sorted({row["path"] for row in limits.get("failed_files") or []}):
        more = f" and {len(failed) - 1} more" if len(failed) > 1 else ""
        verb = "was" if len(failed) == 1 else "were"
        said.append(
            f"{_count(len(failed), 'file')} {verb} read only in part or not at all: "
            f"{failed[0]}{more}"
        )
    if cap := limits.get("max_files_per_analyzer"):
        said.append(f"at most {_count(cap, 'file')} of each language were read (--max-files {cap})")
    if skipped := limits.get("skipped_languages"):
        said.append(f"no {', '.join(sorted(skipped))} code was analysed")
    tier = limits.get("max_tier_applied")
    if tier is not None and tier < 3:
        said.append(f"code from outside this project was left out (--max-tier {tier})")
    return said


def _survey(behavior_map: Mapping[str, Any], path: Path, matches_tree: bool) -> Row:
    """The survey the answer rests on, and what is known to be missing from it."""
    return {
        "path": str(path),
        "matches_tree": True if matches_tree else None,
        "incomplete": _incomplete(behavior_map.get("limits") or {}),
    }


@_restores_declaration
def cmd_impact(args: argparse.Namespace) -> int:
    """Print what a change to one symbol can reach: its tests and its outside systems."""
    repo_root = Path(args.path).resolve()
    input_path, was_cached, generated_files = _get_or_run_analysis(
        repo_root, explicit_input=args.input, show_progress=True, minimal=args.minimal,
    )
    behavior_map = _load_command_substrate(input_path)
    graph = {key: behavior_map.get(key) or [] for key in ("nodes", "edges")}
    found = _resolved(_Names(graph["nodes"], graph["edges"]), args.symbol, args.file, args.limit)
    ids = found.pop("ids")

    def catalogs_for(languages: set[str]) -> tuple[dict[str, Any], Collection[str]]:
        resolved = _resolve_io_catalogs(args, languages, repo_root=repo_root)
        return resolved.catalogs, resolved.unsupported

    answer: Row = build_impact(
        graph, ids, catalogs_for, max_hops=args.max_hops, limit=args.limit,
        first_party_packages=frozenset(collect_first_party_package_names(repo_root)),
    ) if ids else {
        "targets": [], "tests": None, "other_callers": None, "also_reached_by": None,
        "possible_callers": None, "effects": None,
    }
    fresh = args.input is None and (not was_cached or input_path.parent != repo_root)
    response = add_schema_envelope({
        "status": found["status"],
        "message": found["message"],
        "query": {
            "symbol": args.symbol, "file": args.file,
            "max_hops": args.max_hops, "limit": args.limit,
        },
        "survey": _survey(behavior_map, input_path, fresh),
        "choices": found["choices"],
        **answer,
    }, view="impact", schema_version=IMPACT_SCHEMA_VERSION)

    as_json = args.format == "json"
    if as_json:
        print(json.dumps(response, indent=2))
    else:
        print(render_text(response), file=sys.stdout if ids else sys.stderr)
    if not ids:
        return 2
    _print_output_summary(
        "impact", generated_files, stdout_output=True, file=sys.stderr if as_json else None,
    )
    return 0


# ---- the text, from the document alone

#: Where the second column starts.
_WIDTH = 52

#: How a step reads, by its ``relation``.
_VERBS = {
    "calls": "calls {}",
    "dispatches_to": "may dispatch to {}",
    "wraps": "wraps {}",
    "references": "passes or stores {}",
    "decorated_by": "is decorated by {}",
    "implements": "is implemented over gRPC by {}",
    RUNS_BODY: "runs the body of {}",
}

#: A function written as an argument has no name of its own; the survey names
#: it after the call it is handed to.
_CALLBACK = re.compile(r"_cb_(.+)")

_ROLES = {
    SETUP: "set-up", HELPER: "test helper", UNMARKED: "test code, not recognised as a test",
}


def _name(node: Row) -> str:
    """The node's name as a reader would say it."""
    callback = _CALLBACK.fullmatch(member_short_name(node["name"]))
    if callback is None:
        return str(node["name"])
    return "unnamed function" if callback[1] == "anonymous" else f"function passed to {callback[1]}()"


def _at(node: Row, line: int | None = None) -> str:
    line = line or (None if node["kind"] == "file" else node["line"])
    return node["path"] if line is None else f"{node['path']}:{line}"


def _row(indent: int, left: str, right: str) -> str:
    return f"{' ' * indent}{left:<{_WIDTH - indent}}  {right}".rstrip()


def _first_three(listed: Row) -> Row:
    return {**listed, "shown": listed["shown"][:3]}


def _more(listed: Row, indent: int, noun: str = "") -> list[str]:
    """The line under a list that was cut."""
    left = listed["total"] - len(listed["shown"])
    if not left:
        return []
    what = f"{left} more" + (f" {noun}{'' if left == 1 else 's'}" if noun else "")
    return [f"{' ' * indent}and {what} (--limit 0 lists all)"]


def _inline(listed: Row) -> str:
    left = listed["total"] - len(listed["shown"])
    return ", ".join(listed["shown"]) + (f" and {left} more" if left else "")


def _language(response: Row) -> str:
    return response["targets"][0]["language"] or "its language's"


def _step(step: Row) -> str:
    """One step of a path, in the file of the step before it."""
    line = f"line {step['from_line']} " if step["from_line"] else ""
    name, notes = _name(step), []
    if step["one_of"]:
        said = f"constructs, may run {name}"
        notes.append(f"one of {step['one_of']}")
    elif step["relation"] != "instantiates":
        said = _VERBS[step["relation"]].format(name)
    elif step["kind"] in CALLABLE_KINDS:
        said = f"constructs, running {name}"
    else:
        said = f"constructs {name}"
    if step["basis"] == "inferred":
        notes.append("inferred")
    return line + said + (f" ({', '.join(notes)})" if notes else "")


def render_text(response: Row) -> str:
    """The document as text, control characters in it made visible."""
    lines = _refused(response) if response["status"] != "answered" else [
        *_heading(response), "", *_tests(response), *_others(response), "", *_effects(response),
        *_closing(response),
    ]
    return "\n".join(visible(line) for line in lines)


def _refused(response: Row) -> list[str]:
    choices, symbol = response["choices"], response["query"]["symbol"]
    if not choices["total"]:
        return [response["message"], f"Try: hypergumbo search {shlex.quote(symbol)}"]
    heading = (
        "Write one of these in its place:" if response["status"] == "ambiguous"
        else "Similar names:"
    )
    return [
        response["message"], heading,
        *(_row(2, row["argument"], f"{row['kind']}, {_at(row)}") for row in choices["shown"]),
        *_more(choices, 2),
    ]


def _heading(response: Row) -> list[str]:
    survey, lines = response["survey"], []
    for node in response["targets"]:
        held = " and its methods" if node["kind"] in type_like_kind_names() else ""
        lines.append(_row(0, f"{_name(node)} ({node['kind']}){held}", _at(node)))
    if not survey["matches_tree"]:
        lines.append(f"From {survey['path']}; not compared with the files on disk.")
    return lines + [f"Incomplete survey: {sentence}." for sentence in survey["incomplete"]]


def _tests(response: Row) -> list[str]:
    tests, name = response["tests"], _name(response["targets"][0])
    in_survey, tied = tests["in_survey"], tests["with_tied_call"]
    language = _language(response)
    if tests["status"] == "found":
        return _tests_found(response)
    if tests["status"] == "no_test_code":
        return [
            "No test function was recognised in this survey. "
            "If tests were left out of it (-e), it cannot say.",
        ]
    if tests["status"] == "no_test_calls_tied":
        none = "The one test" if in_survey == 1 else f"None of the {in_survey} tests"
        return [
            f"Tests: not known. {none} in this survey has {'no' if in_survey == 1 else 'a'} call "
            f"that was tied to {language} code,",
            f"so it cannot say which tests reach {name}.",
        ]
    return [
        f"No path from a recognised test to {name} was found. "
        "That is not evidence that no test runs it.",
        *_blind_spots(),
        f"{tied} of the {_count(in_survey, 'test')} in this survey "
        f"{'has' if tied == 1 else 'have'} a call that was tied to {language} code.",
    ]


def _blind_spots() -> list[str]:
    return [
        f"{STATIC_TEST_REACH_BLIND_SPOT[0].upper()}{STATIC_TEST_REACH_BLIND_SPOT[1:]}.",
        "Calls this survey could not resolve are not followed either.",
    ]


def _tests_found(response: Row) -> list[str]:
    tests, max_hops = response["tests"], response["query"]["max_hops"]
    listed_to, groups = tests["listed_to"], tests["groups"]
    by_steps = {int(steps): count for steps, count in tests["by_steps"].items()}
    near = sum(count for steps, count in by_steps.items() if steps <= listed_to)
    if listed_to > max_hops:
        lines = [
            f"No test found within {_count(max_hops, 'step')}. "
            f"The nearest {'is' if near == 1 else 'are'} {listed_to} steps away: "
            f"{_count(near, 'test')}."
        ]
    else:
        lines = [f"{_count(near, 'test')} found within {_count(listed_to, 'step')}."]
    if min(by_steps) > 2:
        lines.append(
            "Nearest does not mean most relevant: a text search in the tests may serve better."
        )
    beyond = {steps: count for steps, count in by_steps.items() if steps > listed_to}
    if beyond:
        far, first = sum(beyond.values()), min(beyond)
        lines.append(
            f"{far} more {'is' if far == 1 else 'are'} farther, "
            f"from {first} steps away (--max-hops {first})."
        )
    in_survey, tied = tests["in_survey"], tests["with_tied_call"]
    if tied * 2 < in_survey:
        lines.append(
            f"Only {tied} of the {in_survey} tests in this survey "
            f"{'has' if tied == 1 else 'have'} a call that was tied to {_language(response)} "
            "code, so others may reach it unseen."
        )
    for group in groups["shown"]:
        lines += ["", *_group(group)]
    if left := _more(groups, 0, "group"):
        lines += ["", *left]
    if sum(group["tests"]["total"] for group in groups["shown"]) > near:
        lines += ["", "A test that goes through several callers is listed under each."]
    return lines


def _group(group: Row) -> list[str]:
    """The tests that come through one caller, the first with its path."""
    through, listed = group["through"], group["tests"]
    first, *rest = listed["shown"]
    tests = _count(listed["total"], "test")
    return [
        f"{tests} directly" if through is None
        else _row(0, f"{tests} through {_name(through)}", _at(through)),
        _row(2, _name(first), _at(first)),
        *(_row(4, _step(step), _at(step)) for step in group["path"]),
        *(_row(2, _name(test), _at(test)) for test in rest),
        *_more(listed, 2),
    ]


def _use(row: Row) -> str:
    """How a caller uses the target, where it does not simply call it."""
    if row["relation"] in _VERBS and row["relation"] != "calls":
        return "  " + _VERBS[row["relation"]].format("it")
    return "  (inferred)" if row["basis"] == "inferred" else ""


def _others(response: Row) -> list[str]:
    """What else uses the target, a section each; an empty one is not printed."""
    tests, lines = response["tests"], []

    def section(heading: Sequence[str], listed: Row, rows: Iterable[str]) -> None:
        if listed["total"]:
            lines.extend(["", *heading, *rows, *_more(listed, 2)])

    also = response["also_reached_by"]
    heading = ["Also reached from other test code, or from the body of a file or a type"]
    if any(row["role"] == SETUP for row in also["shown"]):
        heading.append("(which tests the set-up code runs for is not known here)")
    if any(row["role"] == "body" and row["test_code"] for row in also["shown"]):
        heading.append("(the test blocks of a test file may be tests this survey does not name)")
    body = "in the {}'s own body"
    section(heading, also, (
        _row(2, _name(row), f"{_at(row)}  "
             + (_ROLES.get(row["role"]) or body.format("file" if row["kind"] == "file" else "type"))
             + (f", {row['steps']} steps away" if row["steps"] > 1 else ""))
        for row in also["shown"]
    ))
    callers = response["other_callers"]
    section(
        [f"Used by, with no test found within {_count(tests['listed_to'], 'step')}"
         if tests["status"] == "found" else "Used by"],
        callers, (_row(2, _name(row), _at(row) + _use(row)) for row in callers["shown"]),
    )
    possible, targets = response["possible_callers"], {n["id"] for n in response["targets"]}
    section(
        ["Calls that may reach it: the name fits, but what they run is not known. "
         "Not counted above"],
        possible, (
            _row(2, _name(row), _at(row, row["from_line"]) + (
                "" if row["onto"]["id"] in targets else f"  may run {_name(row['onto'])}"))
            for row in possible["shown"]
        ),
    )
    return lines


def _effects(response: Row) -> list[str]:
    effects, name = response["effects"], _name(response["targets"][0])
    without = ", ".join(effects["languages_without_catalogue"])
    calls, possible, unknown = effects["calls"], effects["possible_calls"], effects["unknown"]
    unmatched, everything = effects["unmatched"], response["query"]["limit"] == 0
    if effects["status"] == "not_checked":
        lines = [f"Outside systems: not known. hypergumbo has no I/O catalogue for {without}."]
    elif effects["status"] == "found":
        wide = max(len(row["boundary"]) for row in calls["shown"])
        lines = [
            f"Outside systems on paths forward from {name} "
            "(whether a run takes the path is not known)",
            *(_effect(row, wide) for row in calls["shown"]), *_more(calls, 2),
        ]
    else:
        paths = "any path forward"
        if possible["total"] or unmatched["calls"]:
            paths = "the resolved paths"
        lines = [f"Outside systems: no known I/O call on {paths} from {name}."]
    if possible["total"]:
        lines += _may_run(response, effects["unresolved_calls"], possible)
    if unmatched["calls"]:
        names = unmatched["names"] if everything else _first_three(unmatched["names"])
        lines.append(
            f"  {_count(unmatched['calls'], 'call')} on the way "
            f"{'is' if unmatched['calls'] == 1 else 'are'} not resolved, "
            f"and what {'it runs' if unmatched['calls'] == 1 else 'they run'} is not known: "
            f"{_inline(names)}."
        )
    if unknown["calls"]:
        lines.append(
            f"  I/O not known: {_count(unknown['calls'], 'call')} into "
            f"{_inline(unknown['modules'])}, whose source was not analysed."
        )
    if without and effects["status"] != "not_checked":
        lines.append(f"  Not checked for {without}: no I/O catalogue.")
    return lines


def _may_run(response: Row, calls: int, possible: Row) -> list[str]:
    """What the unresolved calls on the way may run: the first three that lead
    outside, and nothing where none does. ``--limit 0`` lists all."""
    if response["query"]["limit"]:
        leading = [row for row in possible["shown"] if row["reaches"] != []]
        possible = _first_three({**possible, "shown": leading})
    if not possible["shown"]:
        return []
    one = calls == 1
    return [
        f"  {_count(calls, 'call')} on the way {'is' if one else 'are'} not resolved; "
        f"by name {'it' if one else 'they'} may run:",
        *(_row(4, _name(row), f"{_at(row)}  {_reaches(row)}") for row in possible["shown"]),
        *_more(possible, 4),
    ]


def _effect(row: Row, wide: int) -> str:
    steps = f", {_count(row['steps'], 'step')} away" if row["steps"] else ""
    return _row(
        2, f"{row['boundary']:<{wide}}  {row['primitive']}",
        f"{_at(row['caller'], row['line'])}  in {_name(row['caller'])}{steps}",
    )


def _reaches(row: Row) -> str:
    if row["reaches"] is None:
        return "its I/O is not known"
    return f"reaches {', '.join(row['reaches'])}" if row["reaches"] else "no known I/O"


def _closing(response: Row) -> list[str]:
    groups = (response["tests"]["groups"] or {"shown": []})["shown"]
    lines = []
    if response["tests"]["status"] == "found":
        lines += ["", "These are paths in the code, not test results.", *_blind_spots()]
    steps = [step for group in groups for step in group["path"]]
    if any(step["basis"] == "inferred" for step in [*steps, *response["other_callers"]["shown"]]):
        lines.append(
            "(inferred): found by a name, a type or a stored function; "
            "the line may run something else."
        )
    return lines
