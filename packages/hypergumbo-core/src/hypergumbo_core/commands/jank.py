# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo jank``: churn over the commit history, joined to a survey (ADR-0065).
"""
import argparse
import json
import sys
from pathlib import Path

from .output import _write_out_file, add_schema_envelope
from .substrate import (
    _discover_input_file,
    _load_command_substrate,
    _restores_declaration,
)


@_restores_declaration
def cmd_jank(args: argparse.Namespace) -> int:
    """``hypergumbo jank``: churn over the history, joined to complexity, callers and tests.

    ADR-0065. The work is in :mod:`hypergumbo_core.jank`; this reads the
    options, joins a survey when one is given or cached (never running one:
    churn needs none, and says so in one line), and prints the text table or
    the ``jank.json`` document. ``--out`` also writes the document.
    """
    from ..jank import report as jank_report
    from ..jank.history import HistoryError
    from ..jank.joins import join as jank_join
    from ..terminal_text import visible

    repo_root = Path(args.path).resolve()
    options = jank_report.Options(
        period=args.period, fiscal_start_month=args.fiscal_start_month,
        tag_pattern=args.tags, include_mechanical=args.include_mechanical,
        depth=args.depth, recent=args.recent, exclude=tuple(args.exclude),
    )
    # The survey is read first, so a bad --input is refused (exit 2, naming
    # the path) before the history read, and never hidden behind its error.
    # It is read as every rereading command reads its map, so the map's
    # declared test inputs decide which files the untested column calls
    # tests, and the decorator puts the caller's declaration back after.
    survey = Path(args.input) if args.input else _discover_input_file(repo_root)
    behavior_map = _load_command_substrate(survey) if survey is not None else None
    try:
        payload = jank_report.build(repo_root, options)
    except (HistoryError, ValueError) as exc:
        # git's error quotes the repository's configuration and ref names:
        # shown, never obeyed, by the terminal (``terminal_text``).
        print(f"hypergumbo jank: {visible(str(exc), keep_newlines=True)}", file=sys.stderr)
        return 2
    if survey is not None and behavior_map is not None:
        jank_join(payload, behavior_map, survey, repo_root, band_files=args.top)
    document = add_schema_envelope(
        payload, view=jank_report.VIEW, schema_version=jank_report.JANK_SCHEMA_VERSION)
    if args.out:
        _write_out_file(Path(args.out), json.dumps(document, indent=2) + "\n")
    if args.format == "json":
        print(json.dumps(document, indent=2))
    else:
        print(jank_report.text_table(payload, top=args.top))
    return 0
