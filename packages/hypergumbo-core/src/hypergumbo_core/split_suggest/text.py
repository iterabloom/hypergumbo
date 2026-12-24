# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``split_suggest`` payload as a report a person reads in a terminal.

The JSON is the record; this is the reading of it. It opens with what the
proposal is (the objective, that nothing moves, how many parts, how many
links become imports and whose they are: a facade imports every part by
design, so its own imports are told apart from the links between the other
parts), how much of the file lies in no definition and how the definitions
were placed, the types that were opened and the one definition that is most
of the file if there is one, then one line per part, then what could make
the split unsafe: cycles (with the links to cut so that none is left, never
a single direction called a break when it is not one), types listed apart
from their members, unresolved calls that may cross, definitions the text
names with no link into them, and the units most expensive to move. Every
name that came from the survey or the file passes through
:func:`~hypergumbo_core.terminal_text.visible`, since a name is the file's own
text and may hold control characters.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

from ..terminal_text import visible

#: How many items a section lists before it says how many more there are.
SHOWN = 8

#: What one part is, in words, by the payload's ``split_unit`` identifier
#: (:func:`..cycles.split_unit`). The payload keeps the identifier.
PART_IS: dict[str, str] = {
    "module": "a module",
    "es_module": "an ES module",
    "file_same_package": "a file of the same package",
    "module_same_crate": "a module of the same crate",
    "type_same_package": "a type of the same package",
    "header_source_pair": "a header and source pair",
    "file_autoloaded": "a file the autoloader loads",
}

#: What a member in another part than its type costs, in words, by the
#: payload's ``types_apart.cost`` identifier (:func:`..members.cost`).
MEMBER_COST: dict[str, str] = {
    "wider_field_visibility": "In Rust a method in another module reaches its type's private "
                              "fields only if they are made pub(super) or wider.",
    "none": "Files of one package share its names, so this costs nothing.",
    "unknown": "What that costs in this language is not known to this command.",
}


_ISO_UTC = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d.*Z")


def _word(count: int, word: str) -> str:
    """``file`` for one, ``files`` otherwise."""
    return word if count == 1 else f"{word}s"


def _n(count: int, word: str) -> str:
    """``1 file``, ``2 files``."""
    return f"{count} {_word(count, word)}"


def _names(units: list[Mapping[str, Any]], shown: int = 3) -> str:
    biggest = sorted(units, key=lambda u: (-u["lines"], u["start_line"]))[:shown]
    text = ", ".join(visible(u["name"]) for u in biggest)
    return text + (f" and {len(units) - shown} more" if len(units) > shown else "")


def _whose(s: Mapping[str, Any]) -> str:
    """How the cut links divide, when a facade or a base takes some of them."""
    said = []
    if own := s["cut_links_from_facade"]:
        said.append(f"{own} {'is' if own == 1 else 'are'} the facade's own")
    if base := s["cut_links_into_base"]:
        said.append(f"{base} {'leads' if base == 1 else 'lead'} into the base")
    if not said:
        return "."
    rest = s["cut_links_between_parts"]
    said.append(f"{rest} {'runs' if rest == 1 else 'run'} between the other parts")
    return ": " + ", ".join(said) + "."


def _cycle(c: Mapping[str, Any]) -> str:
    """One cycle: its parts, what it costs, and what would leave none."""
    if c["break_set"] is None:
        low = c["break_candidates"][0]
        cut = (f"no set of links to cut was looked for among {len(c['parts'])} parts; the "
               f"direction with the fewest links is {low['from_part']} -> {low['to_part']} "
               f"({_n(low['links'], 'link')})")
    else:
        cut = "no cycle is left without " + ", ".join(
            f"{b['from_part']} -> {b['to_part']} ({_n(b['links'], 'link')}, "
            f"{b['load_links']} at load time)" for b in c["break_set"])
    return (f"  {' <-> '.join(c['parts'])}: {c['consequence']}; {cut}; "
            f"merged would be {c['merged_lines']:,} lines")


def _survey(sv: Mapping[str, Any]) -> str:
    """One line on the survey the proposal was read from."""
    made, version, backends = sv["generated_at"], sv["analyzer_version"], sv["backends"]
    if made is None and version is None and backends is None:
        return "Survey: its date and backends are not recorded in it."
    said = []
    if made is not None:
        said.append("made " + (f"{made[:10]} {made[11:16]} UTC" if _ISO_UTC.fullmatch(made)
                               else visible(made)))
    if version is not None:
        said.append("by " + visible(version))
    said.append("its backends are not recorded" if backends is None else
                "with the backends " + ", ".join(visible(b) for b in backends) if backends else
                "with no backend beside the tree-sitter analyzers")
    return "Survey: " + ", ".join(said) + "."


def _more(total: int, shown: int) -> list[str]:
    return [f"  ... and {total - shown} more (see --format json)"] if total > shown else []


def render(payload: Mapping[str, Any]) -> str:
    """The report for one payload, ending in a newline."""
    s = payload["summary"]
    names = {u["id"]: u["name"] for p in payload["parts"] for u in p["units"]}
    part_of = {u["id"]: p["id"] for p in payload["parts"] for u in p["units"]}
    out = [
        f"split-suggest: {visible(payload['file'])} "
        f"({payload['language'] or 'unknown language'}; one part is "
        f"{PART_IS.get(payload['split_unit'], 'not known for this language')})",
        "Objective: cohesion, keeping code that uses other code of the file together. "
        "Nothing is moved.",
        f"{_n(s['units'], 'definition')} in {s['unit_lines']:,} "
        f"{_word(s['unit_lines'], 'line')} -> {_n(s['parts'], 'part')} "
        f"(modularity {s['modularity']}). {s['cut_links']} of {s['same_file_links']} "
        f"same-file links would become imports{_whose(s)}",
    ]
    floor = payload["settings"]["min_part_lines"]
    if s["verdict"] == "no_split":
        out.append(f"No split is proposed: fewer than two parts reach {floor} lines, so the "
                   "file's own links give no reason to cut it.")
    elif s["verdict"] == "weak_structure":
        out.append(f"Weak grouping: modularity {s['modularity']} is below 0.3, under the range "
                   "where a network is usually said to have groups (0.3 to 0.7); read the "
                   "parts as a guess.")
    if s["verdict_at_other_floors"]:
        first = True
        said = []
        for other in s["verdict_at_other_floors"]:
            lead = (f"At a floor of {other['min_part_lines']} lines" if first
                    else f"At {other['min_part_lines']} lines")
            first = False
            said.append(
                f"{lead}: no split." if other["verdict"] == "no_split" else
                f"{lead}: a split, {_n(other['parts_reaching_floor'], 'part')} "
                f"{'reaches' if other['parts_reaching_floor'] == 1 else 'reach'} it.")
        out.append(" ".join(said))
    outside = s["lines_outside_definitions"]
    if outside:
        out.append(
            f"The file has {s['file_lines']:,} {_word(s['file_lines'], 'line')}; {outside:,} "
            f"({round(100 * outside / s['file_lines'])}%) are outside every definition the "
            "survey records and belong to no part.")
    if payload["parse"] is not None and not payload["parse"]["complete"]:
        out.append("The survey read this file only in part ("
                   + visible(payload["parse"]["reason"] or "no reason given")
                   + "): definitions may be missing from the parts, from the links and from "
                   "the cycles below.")
    out.append(
        "Placed by their links inside the file: "
        f"{_n(s['placed_by_same_file_links'], 'definition')}; by the outside files that use "
        f"them: {s['placed_by_fingerprint']}; not placed (unconnected): {s['placed_by_none']}.")
    if s["placed_by_members"]:
        out.append(f"{_n(s['placed_by_members'], 'type')} with no link of "
                   f"{'its' if s['placed_by_members'] == 1 else 'their'} own "
                   f"{'is' if s['placed_by_members'] == 1 else 'are'} placed where most of "
                   f"{'its' if s['placed_by_members'] == 1 else 'their'} members are.")
    if s["placed_by_below_floor"]:
        out.append(f"{s['placed_by_below_floor']} more are in groups below {floor} lines that "
                   "link to no other part; they stay in the file (the facade).")
    if payload["opened_types"]:
        one = len(payload["opened_types"]) == 1
        out.append(
            "Opened into their members: "
            + ", ".join(visible(t) for t in payload["opened_types"]) + ". "
            + ("Its own declaration" if one else "Their own declarations")
            + " and constructors stay in the file (the facade), with what uses them."
            + ("" if payload["split_unit"] == "type_same_package" else
               " A part that holds members of an opened type would be a new type (a helper, "
               "a mixin)."))
    if (big := payload["dominant_unit"]) is not None:
        out.append(
            f"One definition, {visible(big['name'])} ({big['kind']}), holds {big['lines']:,} of "
            f"the {s['unit_lines']:,} lines in definitions: no part can be smaller than it, "
            "and this command does not cut inside a definition.")
    out.append(_survey(payload["survey"]))
    out += ["", "Parts"]
    for p in payload["parts"]:
        extra = []
        if p["outside_user_files"]:
            extra.append("used by " + _n(p["outside_user_files"], "outside file"))
        if p["imports_from"]:
            extra.append("imports " + ", ".join(p["imports_from"]))
        out.append(f"  {p['id']:<12} {p['lines']:>6,} {_word(p['lines'], 'line'):<5} "
                   f"{p['unit_count']:>4} {_word(p['unit_count'], 'unit'):<5} "
                   f"{_names(p['units'])}" + (f"  [{'; '.join(extra)}]" if extra else ""))

    out += ["", "Cycles between parts"]
    if not payload["cycles"]:
        out.append("  None among the links seen (resolved same-file links only).")
    out += [_cycle(c) for c in payload["cycles"]]
    noted = payload["annotations"]
    crossing = [u for u in noted["read_at_load_without_link"] if u["crosses"]] if noted else []
    if crossing:
        out.append(
            f"  {_n(len(crossing), 'annotation')} "
            f"{'names' if len(crossing) == 1 else 'name'} a definition in another part with no "
            "link recorded, and this file has no `from __future__ import annotations`, so "
            "Python reads them while the module loads; what a cycle costs above does not "
            "count them: "
            + "; ".join(f"line {u['line']}, {visible(u['name'])} ({part_of[u['unit']]} -> "
                        f"{part_of[u['names_unit']]})" for u in crossing[:SHOWN])
            + ("; ..." if len(crossing) > SHOWN else "") + ".")

    apart = payload["types_apart"]
    if apart["types"]:
        out += ["", "Types apart from their members",
                f"  {_n(len(apart['types']), 'type')} "
                f"{'has' if len(apart['types']) == 1 else 'have'} members in another part "
                f"than the type. {MEMBER_COST[apart['cost']]}"]
        for t in apart["types"][:SHOWN]:
            where = ", ".join(f"{part} {count}" for part, count in t["elsewhere"].items())
            out.append(f"  - {visible(t['name'])} ({t['part']}): {t['members_elsewhere']} of "
                       f"{_n(t['members'], 'member')} elsewhere: {where}")
        out += _more(len(apart["types"]), SHOWN)

    calls = payload["unresolved_calls"]
    out += ["", "Unresolved calls",
            f"  {_n(calls['unresolved_calls'], 'call')} from this file not bound to a definition; "
            f"{calls['naming_a_definition_here']} name a definition here, "
            f"{calls['may_cross']} of them in another part."
            + (f" {calls['tied_elsewhere_by_the_survey']} more "
               f"{'shares' if calls['tied_elsewhere_by_the_survey'] == 1 else 'share'} a name "
               "with a definition here, and the survey ties "
               f"{'it' if calls['tied_elsewhere_by_the_survey'] == 1 else 'them'} to another "
               "module or receiver type."
               if calls["tied_elsewhere_by_the_survey"] else "")]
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
