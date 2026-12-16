# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``split_suggest`` payload as a report a person reads in a terminal.

The JSON is the record; this is the reading of it. It opens with what the
proposal is (the objective, that nothing moves, how many parts and how many
links become imports), then one line per part, then what could make the
split unsafe: cycles, unresolved calls that may cross, definitions the text
names with no link into them, and the units most expensive to move. Every
name that came from the survey or the file passes through
:func:`~hypergumbo_core.terminal_text.visible`, since a name is the file's own
text and may hold control characters.
"""
from __future__ import annotations

from typing import Any, Mapping

from ..terminal_text import visible

#: How many items a section lists before it says how many more there are.
SHOWN = 8


def _n(count: int, word: str) -> str:
    """``1 file``, ``2 files``."""
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def _names(units: list[Mapping[str, Any]], shown: int = 3) -> str:
    biggest = sorted(units, key=lambda u: (-u["lines"], u["start_line"]))[:shown]
    text = ", ".join(visible(u["name"]) for u in biggest)
    return text + (f" and {len(units) - shown} more" if len(units) > shown else "")


def _more(total: int, shown: int) -> list[str]:
    return [f"  ... and {total - shown} more (see --format json)"] if total > shown else []


def render(payload: Mapping[str, Any]) -> str:
    """The report for one payload, ending in a newline."""
    s = payload["summary"]
    names = {u["id"]: u["name"] for p in payload["parts"] for u in p["units"]}
    part_of = {u["id"]: p["id"] for p in payload["parts"] for u in p["units"]}
    out = [
        f"split-suggest: {visible(payload['file'])} "
        f"({payload['language'] or 'unknown language'}; one part is a {payload['split_unit']})",
        "Objective: cohesion, keeping code that uses other code of the file together. "
        "Nothing is moved.",
        f"{s['units']} definitions in {s['unit_lines']:,} lines -> {s['parts']} parts "
        f"(modularity {s['modularity']}). {s['cut_links']} of {s['same_file_links']} "
        "same-file links would become imports.",
    ]
    if payload["opened_types"]:
        out.append("Opened into their members: "
                   + ", ".join(visible(t) for t in payload["opened_types"]) + ".")
    out += ["", "Parts"]
    for p in payload["parts"]:
        extra = []
        if p["outside_user_files"]:
            extra.append("used by " + _n(p["outside_user_files"], "outside file"))
        if p["imports_from"]:
            extra.append("imports " + ", ".join(p["imports_from"]))
        out.append(f"  {p['id']:<12} {p['lines']:>6,} lines {p['unit_count']:>4} units  "
                   f"{_names(p['units'])}" + (f"  [{'; '.join(extra)}]" if extra else ""))

    out += ["", "Cycles between parts"]
    if not payload["cycles"]:
        out.append("  None among the links seen (resolved same-file links only).")
    for c in payload["cycles"]:
        best = c["break_candidates"][0]
        out.append(f"  {' <-> '.join(c['parts'])}: {c['consequence']}; cheapest break "
                   f"{best['from_part']} -> {best['to_part']} ({_n(best['links'], 'link')}, "
                   f"{best['load_links']} at load time); merged would be {c['merged_lines']:,} lines")

    calls = payload["unresolved_calls"]
    out += ["", "Unresolved calls",
            f"  {_n(calls['unresolved_calls'], 'call')} from this file not bound to a definition; "
            f"{calls['naming_a_definition_here']} name a definition here, "
            f"{calls['may_cross']} of them in another part."]
    crossing = [c for c in calls["calls"] if c["may_cross"]]
    for c in crossing[:SHOWN]:
        cands = ", ".join(f"{visible(names[u])} ({part_of[u]})" for u in c["candidates"])
        out.append(f"  - {visible(names[c['caller_unit']])} ({part_of[c['caller_unit']]}) "
                   f"line {c['line']}: {visible(c['callee'])} -> {cands}")
    out += _more(len(crossing), SHOWN)

    seen = payload["not_seen"]
    out += ["", "Not seen as links"]
    if not seen["checked"]:
        out.append(f"  Text not checked: {seen['reason']}.")
    else:
        out.append(f"  {_n(len(seen['units']), 'definition')} without a link in, named elsewhere "
                   "in the file (a mention, not proof of a use).")
        for u in seen["units"][:SHOWN]:
            out.append(f"  - {visible(u['name'])} ({part_of[u['unit']]}): "
                       f"{_n(u['mentions'], 'mention')}, first at line {u['lines'][0]}")
        out += _more(len(seen["units"]), SHOWN)
    for limit in seen["limits"]:
        out.append(f"  Analyzer limit: {limit}.")

    costly = sorted(
        (u for p in payload["parts"] if p["role"] != "facade" for u in p["units"]
         if u["costs"]["outside_user_files"] or u["costs"]["patch_string_files"]
         or u["costs"]["decorators"]),
        key=lambda u: (-u["costs"]["outside_user_files"] - len(u["costs"]["patch_string_files"]),
                       u["start_line"]))
    out += ["", "Costliest to move (outside the facade)"]
    if not costly:
        out.append("  No definition outside the facade is used from other files, "
                   "patched by name in tests, or decorated.")
    for u in costly[:SHOWN]:
        c = u["costs"]
        bits = [_n(c["outside_user_files"], "outside file")]
        if c["outside_test_files"]:
            bits.append(_n(c["outside_test_files"], "test file"))
        if c["patch_string_files"]:
            bits.append("patched by name in " + _n(len(c["patch_string_files"]), "test file"))
        if c["decorators"]:
            bits.append(_n(c["decorators"], "decorator"))
        out.append(f"  - {visible(u['name'])} ({part_of[u['id']]}): {', '.join(bits)}")
    out += _more(len(costly), SHOWN)
    return "\n".join(out) + "\n"
