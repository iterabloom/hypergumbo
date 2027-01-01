# SPDX-License-Identifier: AGPL-3.0-or-later
"""The text of ``hypergumbo impact``, made from its JSON document alone.

:func:`render_text` and :func:`render_change` are given the document and
nothing else, so the text says nothing the JSON does not. Names and paths are
the repository's own text and go through ``terminal_text.visible``.
"""
from __future__ import annotations

import re
import shlex
from typing import Any, Iterable, Sequence

from ..change_reach import CALLABLE_KINDS, HELPER, RUNS_BODY, SETUP, UNMARKED
from ..member_names import member_short_name
from ..ranking import STATIC_TEST_REACH_BLIND_SPOT
from ..symbol_kinds import type_like_kind_names
from ..terminal_text import visible

Row = dict[str, Any]

def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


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
        *_heading(response), "", *_tests(response), *_others(response), "",
        *_effects(response, _name(response["targets"][0])), *_closing(response),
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
            f"Tests: not known. {none} in this survey has {'no' if in_survey == 1 else 'a'} path "
            f"into {language} code under test,",
            f"so it cannot say which tests reach {name}.",
        ]
    return [
        f"No path from a recognised test to {name} was found. "
        "That is not evidence that no test runs it.",
        *_blind_spots(),
        f"{tied} of the {_count(in_survey, 'test')} in this survey "
        f"{'has' if tied == 1 else 'have'} a path into {language} code under test.",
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
            f"{'has' if tied == 1 else 'have'} a path into "
            f"{_language(response)} code under test, so others may reach it unseen."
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


def _effects(response: Row, name: str) -> list[str]:
    effects = response["effects"]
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


# ---- the text for a change


def render_change(response: Row) -> str:
    """The document for a change as text, control characters in it made visible."""
    since, commit = response["query"]["since"], response["commit"][:12]
    if response["status"] == "no_changes":
        lines = [
            f"Nothing in the files differs from {since} ({commit}).",
            "For one function: hypergumbo impact NAME. For a branch: hypergumbo impact --since main.",
        ]
    else:
        change = response["change"]
        symbols = change["symbols"]
        lines = [
            f"{_count(change['files'], 'file')} changed since {since} ({commit}): "
            f"{_count(symbols['total'], 'function')} or types, tests aside.",
            *(f"Incomplete survey: {said}." for said in response["survey"]["incomplete"]),
            *_changed(response), *_to_read(response), *_not_followed(change),
        ]
        if response["effects"]:
            lines += ["", *_effects(response, "the change")]
        if symbols["total"]:
            lines += [
                "", "These are paths in the code, not test results.", *_blind_spots(),
                f"For one of them, path by path: hypergumbo impact {symbols['shown'][0]['argument']}",
            ]
    return "\n".join(visible(line) for line in lines)


def _tests_of(row: Row, max_hops: int) -> str:
    """What is known of one changed symbol's tests."""
    tests, maybe = row["tests"], row["possible_callers"]
    if tests["nearest"] is None:
        said = "no test found"
        return f"{said}; {_count(maybe, 'unresolved call')} may reach it" if maybe else said
    if tests["listed_to"] > max_hops:
        return f"{_count(tests['near'], 'test')}, the nearest {tests['listed_to']} steps away"
    return f"{_count(tests['near'], 'test')} within {_count(max_hops, 'step')}"


def _changed(response: Row) -> list[str]:
    symbols, lines = response["change"]["symbols"], []
    if symbols["total"]:
        lines = ["", "What changed, with the tests that reach it"]
    for row in symbols["shown"]:
        about = row["kind"] + (", new" if row["change"] == "added" else "") + (
            ", test code" if row["test_code"] else "")
        lines.append(_row(2, f"{_name(row)} ({about})", _at(row)))
        lines.append(f"      {_tests_of(row, response['query']['max_hops'])}")
    return lines + _more(symbols, 2)


def _to_read(response: Row) -> list[str]:
    tests, symbols = response["tests"], response["change"]["symbols"]
    listed, lines = tests["listed"], []
    if listed["total"]:
        cover = tests["cover"]
        lines = [
            "", "Tests to read",
            f"{_count(listed['total'], 'test')} found. The first {cover} between them reach each "
            f"of the {tests['reached_symbols']} changed symbols that a test reaches."
            if cover > 1 else
            f"{_count(listed['total'], 'test')} found. The first reaches every changed symbol "
            "that a test reaches.",
        ]
        for test in listed["shown"]:
            reached = [
                f"{_name({**s, 'kind': ''})} ({_count(s['steps'], 'step')})"
                for s in test["reaches"]["shown"][:3]]
            left = test["reaches"]["total"] - len(reached)
            lines.append(_row(2, _name(test), _at(test)))
            lines.append(f"      reaches {', '.join(reached)}" + (f" and {left} more" if left else ""))
        lines += _more(listed, 2)
    elif symbols["total"] and not tests["in_survey"]:
        lines = ["", "No test function was recognised in this survey."]
    elif symbols["total"] and not tests["with_tied_call"]:
        lines = ["", f"Tests: not known. None of the {tests['in_survey']} tests in this survey has "
                     "a path into code under test of these languages."]
    changed = response["change"]["changed_tests"]
    if changed["total"]:
        lines += ["", "Tests you changed",
                  *(_row(2, _name(row), _at(row)) for row in changed["shown"]), *_more(changed, 2)]
    return lines


def _not_followed(change: Row) -> list[str]:
    """The parts of the change no path was looked for from."""
    lines = []
    removed, outside, unread = change["removed"], change["outside"], change["not_in_survey"]
    if removed["total"]:
        lines += ["", "Removed or renamed"]
        for row in removed["shown"]:
            calls = row["still_calling"]
            lines.append(_row(2, f"{_name(row)} ({row['kind']})", _at(row) + " before"))
            if calls["total"]:
                lines.append(f"      {_count(calls['total'], 'unresolved call')} still "
                             f"use{'s' if calls['total'] == 1 else ''} the name:")
                lines += [_row(6, _name(at), _at(at, at["from_line"])) for at in calls["shown"]]
                lines += _more(calls, 6)
        lines += _more(removed, 2)
    if outside["total"]:
        lines += ["", "Changed lines in no function, such as an import or a constant; who uses them is not known here"]
        for row in outside["shown"]:
            spans = [str(a) if a == b else f"{a}-{b}" for a, b in row["lines"]]
            left = len(spans) - 6
            lines.append(f"  {row['path']}: " + ", ".join(spans[:6]) + (f" and {left} more" if left > 0 else ""))
        lines += _more(outside, 2)
    if unread["total"]:
        lines += ["", f"Not in the survey: {_inline({**unread, 'shown': [r['path'] for r in unread['shown']]})}"]
    return lines
