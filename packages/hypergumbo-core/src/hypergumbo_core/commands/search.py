# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo search``: find symbols of a survey by name.
"""
import argparse
import sys
from pathlib import Path

from ..cli_arguments import _reject_unknown_choice
from ..ir import is_external_boundary
from .output import _format_symbol_display_name, _print_output_summary
from .substrate import (
    _get_or_run_analysis,
    _load_command_substrate,
    _restores_declaration,
)


@_restores_declaration
def cmd_search(args: argparse.Namespace) -> int:
    """Search for symbols by name pattern."""
    repo_root = Path(args.path).resolve()

    # Reject an empty / whitespace-only pattern (e.g. a shell-eaten arg like
    # an unquoted `|`) up front. An empty pattern is a substring of every
    # name, so it would silently match all symbols — a degenerate input that
    # fails fast (exit 2) like other invalid CLI input (WI-kopon).
    if not args.pattern.strip():
        print("Error: search pattern cannot be empty.", file=sys.stderr)
        return 2

    # --language / --kind are case-insensitive, uniform with the documented
    # case-insensitive positional pattern (WI-runos). Fold to the registry's
    # canonical lowercase before validation + comparison so `--language PYTHON`
    # matches `python` instead of rejecting as "not a known language".
    if args.language:
        args.language = args.language.lower()
    if args.kind:
        args.kind = args.kind.lower()

    # Reject invalid --language / --kind filter values up front -- before
    # the (potentially auto-running) analysis -- so a typo
    # or non-language/non-kind errors loudly (exit 2) instead of silently
    # returning "No symbols found" (exit 0), which is indistinguishable from a
    # real empty result (WI-furop, INV-fabov).
    if args.language:
        from ..catalog import all_known_languages
        rc = _reject_unknown_choice(
            args.language, all_known_languages(),
            subcommand="search", noun="language",
        )
        if rc is not None:
            return rc
    if args.kind:
        from ..symbol_kinds import all_symbol_kind_names
        rc = _reject_unknown_choice(
            args.kind, all_symbol_kind_names(),
            subcommand="search", noun="symbol kind",
        )
        if rc is not None:
            return rc

    # Get or run analysis (auto-runs if no cached results)
    input_path, was_cached, generated_files = _get_or_run_analysis(
        repo_root,
        explicit_input=args.input,
        show_progress=True,
        minimal=getattr(args, "minimal", False),
    )

    # Load behavior map
    behavior_map = _load_command_substrate(input_path)
    nodes = behavior_map.get("nodes", [])

    # Search pattern (case-insensitive substring match)
    pattern = args.pattern.lower()
    matches = []

    for node in nodes:
        # Skip synthetic boundary nodes — they have no source location
        # and would surface as confusing "<external>" rows. Users searching
        # for `urlopen` want their fetch() call site, not the placeholder.
        if is_external_boundary(node):
            continue
        name = node.get("name", "")
        # Check if pattern matches name (fuzzy substring match)
        if pattern in name.lower():
            # Apply filters
            if args.kind and node.get("kind") != args.kind:
                continue
            if args.language and node.get("language") != args.language:
                continue
            matches.append(node)

    # Apply limit. The header reports the TOTAL match count, taken before
    # truncation, so it does not show min(total, limit) (INV-toniv).
    # The argparse type factory rejects limit < 1; the bool() guard keeps a
    # caller-supplied None/0 (e.g. tests) meaning "no limit".
    total = len(matches)
    truncated = bool(args.limit) and total > args.limit
    if truncated:
        matches = matches[: args.limit]

    # Output results
    if not matches:
        print(f"No symbols found matching '{args.pattern}'")
        return 0

    if truncated:
        print(
            f"Found {total} symbol(s) matching '{args.pattern}' "
            f"(showing {args.limit}):\n"
        )
    else:
        print(f"Found {total} symbol(s) matching '{args.pattern}':\n")
    for node in matches:
        name = _format_symbol_display_name(node, node.get("id", ""))
        kind = node.get("kind", "")
        lang = node.get("language", "")
        path = node.get("path", "")
        span = node.get("span") or {}
        line = span.get("start_line", 0)

        print(f"  {name} ({kind})")
        print(f"    {path}:{line}")
        print(f"    language: {lang}")
        print()

    # Output summary (always at the end)
    cached_set = {input_path} if was_cached else set()
    artifacts = (generated_files + [input_path]) if not was_cached else [input_path]
    _print_output_summary(
        "search",
        artifacts=artifacts,
        stdout_output=True,
        cached_artifacts=cached_set,
    )
    return 0
