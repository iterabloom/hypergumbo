# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo impact``: which tests reach a symbol, or a change, and what it
can touch.

WITH NO SYMBOL the question is about the change in the working tree:
:func:`_change`, answered by ``impact_change``. The rest of this text is about
one symbol.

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

ONE DOCUMENT. ``impact_text`` prints from the JSON document. An ambiguous or
unknown name is bad input: exit 2, with the choices on stderr, or on stdout as
the document under ``--format json``. No test found is an answer: exit 0.
"""
from __future__ import annotations

import argparse
import json
import shlex
import sys
from collections.abc import Collection
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..axis_meta_keys import call_family_edge_types
from ..change_reach import CALLABLE_KINDS, place
from ..changed_files import ChangesError, changes_since
from ..ir import Symbol
from ..member_names import member_short_name
from ..paths import path_ends_with
from ..schema import IMPACT_SCHEMA_VERSION
from ..slice import find_named_nodes
from ..supply_chain import collect_first_party_package_names
from ..symbol_kinds import container_kind_names, type_like_kind_names
from .impact_change import build_change, removed_definitions
from .impact_model import build_impact, same_declaration_groups
from .impact_text import _count, render_change, render_text
from .io_catalogs import _resolve_io_catalogs
from .output import _print_output_summary, add_schema_envelope
from .substrate import (
    _get_or_run_analysis,
    _load_command_substrate,
    _restores_declaration,
)

Row = dict[str, Any]

#: Entries shown of each list unless ``--limit`` says: a change has many symbols.
_SYMBOL_LIMIT, _CHANGE_LIMIT = 5, 10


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
def _change(args: argparse.Namespace) -> int:
    """Print what the changes since ``--since`` can reach."""
    repo_root = Path(args.path).resolve()
    if args.file or args.input:
        flag = "--file" if args.file else "--input"
        print(f"error: {flag} needs a SYMBOL: a change is read from the files as they are.",
              file=sys.stderr)
        return 2
    since = args.since or "HEAD"
    try:
        changes = changes_since(repo_root, since)
    except ChangesError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    # Before the survey, whose file index is the one that must stay in effect.
    removed = removed_definitions(changes)
    answer: Row = {"change": None, "tests": None, "effects": None}
    survey: Row | None = None
    generated_files: list[str] = []
    limit = _CHANGE_LIMIT if args.limit is None else args.limit
    if changes.files:
        input_path, was_cached, generated_files = _get_or_run_analysis(
            repo_root, show_progress=True, minimal=args.minimal)
        behavior_map = _load_command_substrate(input_path)
        survey = _survey(
            behavior_map, input_path, not was_cached or input_path.parent != repo_root)
        graph = {key: behavior_map.get(key) or [] for key in ("nodes", "edges")}
        names = _Names(graph["nodes"], graph["edges"])

        def catalogs_for(languages: set[str]) -> tuple[dict[str, Any], Collection[str]]:
            resolved = _resolve_io_catalogs(args, languages, repo_root=repo_root)
            return resolved.catalogs, resolved.unsupported

        answer = build_change(
            graph, changes, removed, catalogs_for, symbols=names.symbols, choice=names.choice,
            max_hops=args.max_hops, limit=limit,
            first_party_packages=frozenset(collect_first_party_package_names(repo_root)),
        )
    response = add_schema_envelope({
        "status": "answered" if changes.files else "no_changes",
        "query": {"symbol": None, "since": since, "max_hops": args.max_hops, "limit": limit},
        "commit": changes.commit, "survey": survey, **answer,
    }, view="impact", schema_version=IMPACT_SCHEMA_VERSION)
    as_json = args.format == "json"
    print(json.dumps(response, indent=2) if as_json else render_change(response))
    _print_output_summary(
        "impact", generated_files, stdout_output=True, file=sys.stderr if as_json else None)
    return 0


@_restores_declaration
def cmd_impact(args: argparse.Namespace) -> int:
    """Print what a change can reach, to one symbol or as the files show it."""
    if args.symbol is not None and args.since is not None:
        # ``impact --since main some/folder``: the one word is the folder.
        if args.path != ".":
            print("error: --since asks about a change; leave out the SYMBOL.", file=sys.stderr)
            return 2
        args.path, args.symbol = args.symbol, None
    if args.symbol is None:
        return _change(args)
    if args.limit is None:
        args.limit = _SYMBOL_LIMIT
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
