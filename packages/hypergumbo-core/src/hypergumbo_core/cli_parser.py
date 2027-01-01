# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``hypergumbo`` argument parser: every subcommand, its flags and its help.

``build_parser`` declares the whole command line in one function, one block per
subcommand, and binds each to its ``cmd_*`` handler with ``set_defaults(func=)``.
The handlers live in :mod:`hypergumbo_core.commands`, the shared flags in
:mod:`.cli_arguments`. ``_registered_subcommands`` reads the set of subcommands
back from the parser. The help groups are lists kept by hand, at the end of
``build_parser``.
"""
import argparse

from . import __version__
from .cli_arguments import (
    DEFAULT_SKETCH_TOKENS,
    INPUT_HELP_DISCOVER_ONLY,
    _add_input_argument,
    _add_io_catalogue_flags,
    _add_minimal_argument,
    _add_path_argument,
    _add_trace_deps_argument,
    _backend_trust_name,
    _nonneg_int_arg,
    _positive_int_arg,
    _positive_result_limit,
    _positive_token_budget,
    _unit_interval_arg,
)
from .cli_help import (
    GroupedSubcommandHelpFormatter,
    _HypergumboParser,
    _get_subparsers_by_group,
    _set_subparser_group,
    _verify_claims_boundary_vocabulary_help,
)
from .commands.backends import (
    BACKEND_CHOICES,
    _BACKEND_LANGUAGES,
    cmd_backend_agreement,
    cmd_install_backend,
    cmd_install_rust_analyzer,
    cmd_trust_backend,
    cmd_uninstall_rust_analyzer,
)
from .commands.cache import cmd_cache_clear, cmd_cache_status
from .commands.catalogs import (
    cmd_catalog,
    cmd_catalog_inventory,
    cmd_config,
    cmd_init_catalogs,
    cmd_trust_catalogues,
)
from .commands.compact import cmd_compact
from .commands.coverage import cmd_test_coverage
from .commands.dead_code import cmd_dead_code_maybe
from .commands.explain import cmd_explain
from .commands.extras import (
    cmd_add_extras,
    cmd_build_grammars,
    cmd_install_embeddings,
    cmd_install_gitleaks,
    cmd_remove_extras,
    cmd_uninstall_embeddings,
    cmd_uninstall_gitleaks,
)
from .commands.handler_slices import _DEFAULT_MAX_HANDLER_SLICES
from .commands.impact import cmd_impact
from .commands.io_boundaries import cmd_io_boundaries
from .commands.jank import cmd_jank
from .commands.repeat_finder import cmd_repeat_finder
from .commands.routes import cmd_routes
from .commands.search import cmd_search
from .commands.sketch import cmd_sketch
from .commands.slice import cmd_slice
from .commands.survey import cmd_run
from .commands.symbols import cmd_symbols
from .commands.verify_claims import cmd_verify_claims


def _registered_subcommands(parser: argparse.ArgumentParser) -> "set[str]":
    """The subcommand names the parser actually registers.

    ONE FACT, ONE HOME. Derived from the parser, so a command cannot exist
    and be unlisted. A hand-written set beside the did-you-mean guard would
    make adding a subcommand a two-edit operation with no gate on the second
    edit, and forgetting it does not fail loudly: the new command parses
    fine, then the guard rejects it as "not a valid subcommand" and
    helpfully suggests a DIFFERENT one (WI-talaz).
    """
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return set(action.choices)
    return set()  # pragma: no cover - build_parser always adds subparsers


def build_parser() -> argparse.ArgumentParser:
    # Main parser with comprehensive help
    main_description = """\
Generate codebase summaries for AI assistants and coding agents.

Quick start:
  hypergumbo .              Generate Markdown sketch (~8000 tokens default)
  hypergumbo . -t 16000     Larger sketch with more detail
  hypergumbo survey .       Full JSON analysis for tooling

Workflow:
  Most users only need 'sketch' (the default). For deeper analysis:
  1. hypergumbo survey .    → creates survey.json
  2. hypergumbo search X    → find symbols matching "X"
  3. hypergumbo explain X   → show callers/callees of symbol "X"
  4. hypergumbo slice       → extract subgraph from entry point

Security review (what the code does with the outside world):
  hypergumbo io-boundaries .
      Every call that reaches the filesystem, the network, a subprocess,
      the environment or IPC, grouped by type
  hypergumbo verify-claims --show example-claims > claims.yaml
  hypergumbo verify-claims --claims claims.yaml .
      Where untrusted input or a secret reaches a sink you forbid, with the
      route of each flow (exit 1 = a claim is violated)
  hypergumbo explain NAME
      Who calls NAME and what it calls, with lines
  hypergumbo verify-claims --help
      The claim format, every label and zone, how to add your own sources
      and sinks, and how far a flow is followed in each language"""

    main_epilog = """\
Examples:
  hypergumbo ~/myproject                    # Sketch at the default budget (~8000 tokens)
  hypergumbo ~/myproject -t 8000            # Sketch sized for 8k context
  hypergumbo . -t 4000 -x                   # Exclude test files
  hypergumbo survey . --compact                # LLM-friendly JSON output
  hypergumbo slice --entry main --reverse   # Find what calls main()
  hypergumbo routes                         # List API endpoints

Token budget guidelines (for sketch):
  1000    Brief overview (structure only)
  4000    Good balance for most LLMs
  8000    Detailed with many symbols
  16000   Comprehensive (large codebases)

For more help on a command: hypergumbo <command> --help
For help on ALL commands:   hypergumbo --help --all"""

    # Typed as the base class: _SubParsersAction is invariant in its parser
    # type, and the subcommand helpers take ArgumentParser's.
    p: argparse.ArgumentParser = _HypergumboParser(
        prog="hypergumbo",
        description=main_description,
        epilog=main_epilog,
        formatter_class=GroupedSubcommandHelpFormatter,
    )
    p.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
        help="Print version and exit",
    )
    p.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging (verbose internal diagnostics)",
    )
    p.add_argument(
        "--backend",
        choices=list(BACKEND_CHOICES),
        default=None,
        help=(
            "Say which analysis backends this run uses; may be given more "
            "than once. Every backend is used when it is installed "
            "('hypergumbo install-backend NAME' installs one). 'scip-python' "
            "(Python, through pyright), 'scip-typescript' (TypeScript and "
            "JavaScript, through the TypeScript compiler) and 'scip-go' (Go, "
            "through the Go type checker) run none of the repository's code; "
            "in the repository's directory, scip-python starts pip and python "
            "from your PATH, to list the installed packages, and scip-go "
            "starts go, to list the module's. 'rust-analyzer' (Rust) RUNS THE CRATE'S build.rs AND "
            "PROC MACROS, and 'scip-java' (Java and Kotlin) RUNS THE "
            "REPOSITORY'S MAVEN OR GRADLE BUILD: hypergumbo asks before "
            "either, and naming one here is a yes in advance, for a run with "
            "no terminal to ask. 'tree-sitter' turns all five off for this "
            "run. Without the flag: the environment (HYPERGUMBO_RUST_ANALYZER "
            "/ HYPERGUMBO_SCIP_PYTHON / HYPERGUMBO_SCIP_TYPESCRIPT / "
            "HYPERGUMBO_SCIP_GO / HYPERGUMBO_SCIP_JAVA; =0 turns one off), then the per-repository "
            "trust decision or the config tiers."
        ),
    )
    p.add_argument(
        "--scip-index",
        metavar="[DIR=]FILE",
        action="append",
        help=(
            "Use a SCIP index somebody already made, for example in CI, "
            "instead of running the indexer: nothing is launched, no build of "
            "the repository runs, and no question is asked. May be given more "
            "than once. The tool that made the index (rust-analyzer, scip-go, "
            "scip-java, scip-python, scip-typescript) says which backend reads "
            "it. DIR is the directory of the analysed repository that the "
            "index's paths start from; without it, the directory that holds "
            "FILE when FILE is inside the repository, otherwise the "
            "repository's root. A file that changed since the index was made "
            "is left to the built-in analyzer, and a warning counts those."
        ),
    )

    sub = p.add_subparsers(dest="command")

    # hypergumbo [path] [-t tokens] (default sketch mode)
    sketch_epilog = """\
Examples:
  hypergumbo sketch .                   # Auto-runs analysis if needed (~8000 tokens)
  hypergumbo sketch ~/project -t 16000  # Larger sketch with more detail
  hypergumbo sketch . -t 4000 -x        # Brief overview, no tests
  hypergumbo . -t 8000                  # Shorthand (sketch is default)

Caching:
  Results are cached in ~/.cache/hypergumbo/<repo>/<state>/
  First run analyzes the repo; subsequent runs are instant.
  Cache auto-invalidates when source files change.

Token budget guidelines:
  1000    Structure only (files, folders)
  4000    Good balance for most LLMs
  8000    Includes more symbols and docs
  16000   Comprehensive (large context windows)

Output is Markdown, printed to stdout. Pipe to a file or clipboard:
  hypergumbo . -t 4000 > summary.md
  hypergumbo . -t 4000 | pbcopy         # macOS clipboard
  hypergumbo . -t 4000 | xclip -sel c   # Linux clipboard"""

    p_sketch = sub.add_parser(
        "sketch",
        help="Generate token-budgeted Markdown sketch (default mode)",
        epilog=sketch_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_sketch)
    _add_input_argument(p_sketch)
    p_sketch.add_argument(
        "-t", "--tokens",
        type=_positive_token_budget,
        default=None,
        help=("Limit output to approximately N tokens (a positive integer; "
              f"default: {DEFAULT_SKETCH_TOKENS})"),
    )
    p_sketch.add_argument(
        "-x", "--exclude-tests",
        action="store_true",
        dest="exclude_tests",
        help="Exclude test files from analysis (faster for large codebases)",
    )
    p_sketch.add_argument(
        "--no-first-party-priority",
        action="store_false",
        dest="first_party_priority",
        help="Disable supply chain tier weighting in symbol ranking",
    )
    p_sketch.add_argument(
        "-e", "--exclude",
        action="append",
        default=[],
        dest="extra_excludes",
        metavar="PATTERN",
        help="Additional exclude pattern (can be repeated, e.g. -e '*.json' -e 'vendor')",
    )
    _add_trace_deps_argument(p_sketch)
    p_sketch.add_argument(
        "--config-extraction",
        choices=["heuristic", "embedding", "hybrid"],
        default="hybrid",
        dest="config_extraction_mode",
        help="Config file extraction mode: heuristic (fast), "
             "embedding (semantic, requires sentence-transformers), "
             "hybrid (heuristics first, then embeddings; default)",
    )
    p_sketch.add_argument(
        "-v", "--verbose",
        action="store_true",
        help="Print progress messages to stderr",
    )
    p_sketch.add_argument(
        "--progress",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Show progress on stderr: the phase, elapsed time, and a stack heartbeat "
             "every 30s (HG_HEARTBEAT=N sets the interval, 0 disables) "
             "(default: on, use --no-progress to disable)",
    )
    p_sketch.add_argument(
        "--readme-debug",
        action="store_true",
        dest="readme_debug",
        help="Show README extraction debug info (k-scores, timing) to stderr",
    )
    p_sketch.add_argument(
        "--max-config-files",
        type=int,
        default=15,
        help="Maximum config files to process in embedding mode (default: 15)",
    )
    p_sketch.add_argument(
        "--fleximax-lines",
        type=int,
        default=100,
        help="Base sample size for log-scaled line sampling (default: 100)",
    )
    p_sketch.add_argument(
        "--max-chunk-chars",
        type=int,
        default=800,
        help="Maximum characters per chunk for embedding (default: 800)",
    )
    p_sketch.add_argument(
        "--no-language-proportional",
        action="store_false",
        dest="language_proportional",
        help="Disable language-proportional symbol selection (enabled by default)",
    )
    p_sketch.add_argument(
        "--with-source",
        action="store_true",
        dest="with_source",
        default=True,
        help="Include source file contents (default: enabled)",
    )
    p_sketch.add_argument(
        "--no-source",
        action="store_false",
        dest="with_source",
        help="Omit source file contents from sketch output",
    )
    p_sketch.add_argument(
        "--no-secret-scan",
        action="store_true",
        dest="no_secret_scan",
        help="Skip secret scanning (not recommended)",
    )
    p_sketch.add_argument(
        "--no-comparison-sketches",
        action="store_true",
        dest="no_comparison_sketches",
        help="Skip the 4x/16x comparison sketches and the representativeness "
             "table (faster; useful for batch/scripted single-budget runs)",
    )
    p_sketch.add_argument(
        "--locale",
        type=str,
        default=None,
        metavar="CODE",
        help="Analyze translated docs for this locale instead of English "
             "(e.g., --locale ja-jp). By default, translated documentation "
             "directories are excluded to avoid processing duplicate content.",
    )
    p_sketch.add_argument(
        "--require-section",
        action="append",
        default=[],
        dest="require_sections",
        metavar="NAME",
        help="Require a section even under budget pressure "
             "(repeatable; e.g., --require-section 'Key Symbols'). "
             "Valid: Entry Points, Data Models, Source Files, Key Symbols, "
             "Additional Files, Source Files Content, Additional Files Content",
    )
    p_sketch.set_defaults(func=cmd_sketch, first_party_priority=True, language_proportional=True)

    # hypergumbo survey (aka the deprecated `run` alias)
    run_epilog = """\
Examples:
  hypergumbo survey .                      # Full analysis → cached in ~/.cache/hypergumbo/
  hypergumbo survey . --out analysis.json  # Custom output file (plus side-outputs, see below)
  hypergumbo survey . --out analysis.json --budgets none --no-handler-slices
                                        # Single output file (no side-outputs)
  hypergumbo survey . --compact            # LLM-friendly: top symbols + summary
  hypergumbo survey . --first-party-only   # Exclude vendored/external code

Side-outputs alongside --out:
  In addition to the path you pass, `survey` writes:
    <stem>.4k.json / .16k.json / .64k.json   compact-tier previews at the same
                                              prefix as --out (see --budgets
                                              or --no-sketch-fan-out)
    <stem>.slices/                            a subdirectory of per-route
                                              handler slices and an index
                                              (see --no-handler-slices,
                                              --max-handler-slices)
  Suppress everything with: --no-sketch-fan-out --no-handler-slices
  (Equivalent: --budgets none --no-handler-slices.)
  Compress all JSON outputs with: --gzip --out foo.json.gz (raw JSON is
  ~95% gzip-reducible on large repos).

After running, use search/explain/slice to query the results:
  hypergumbo sketch .                   # Auto-discovers cached results
  hypergumbo search "parse"             # Find symbols containing "parse"
  hypergumbo explain "main"             # Show callers/callees of main
  hypergumbo slice --entry main         # Extract subgraph from main()

Cache location:
  ~/.cache/hypergumbo/<repo-fingerprint>/results/<state-hash>/<analyzer-identity>/
  Results are cached per repo state AND per analyzer identity (so
  dev edits and stable releases don't poison each other's cache).
  Auto-invalidated when files change."""

    # ADR-0042 (WI-vatuf): ``survey`` is the primary verb; ``run`` is a
    # deprecated one-minor-version alias (fully functional, warns on use). Under
    # ``aliases=``, argparse records the actually-typed verb in ``args.command``,
    # so cmd_run gates the deprecation warning on ``command == "run"``.
    p_run = sub.add_parser(
        "survey",
        aliases=["run"],
        help="Survey the repository; save the full analysis to survey.json",
        epilog=run_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_run)
    p_run.add_argument(
        "--out",
        default=None,
        help="Output JSON path (default: ~/.cache/hypergumbo/<repo>/<state>/). "
             "Side-outputs are written alongside: compact-tier previews "
             "(<stem>.{4k,16k,64k}.json — see --budgets or "
             "--no-sketch-fan-out) at the same prefix, and a "
             "<stem>.slices/ subdirectory of per-route handler slices "
             "(see --no-handler-slices, --max-handler-slices). Pass "
             "`--no-sketch-fan-out --no-handler-slices` to get exactly "
             "one output file. Pair with `--gzip` to write gzipped "
             "JSON. See the epilog for the full layout.",
    )
    p_run.add_argument(
        "--max-tier",
        type=int,
        choices=[1, 2, 3, 4],
        default=None,
        dest="max_tier",
        help="Filter output by supply chain tier (1=first-party, 2=+internal, "
             "3=+external, 4=+derived). Default: 3 (excludes derived/minified).",
    )
    p_run.add_argument(
        "--first-party-only",
        action="store_const",
        const=1,
        dest="max_tier",
        help="Only include first-party code (shortcut for --max-tier 1)",
    )
    p_run.add_argument(
        "--include-docs",
        action="store_true",
        default=False,
        dest="include_docs",
        help="Include documentation/config/CSS/metadata nodes (markdown sections, "
             "TOML tables, CSS selectors, .gitignore patterns, npm scripts, pip "
             "requirements) in output. By default these are excluded to reduce noise.",
    )
    p_run.add_argument(
        "--max-files",
        type=int,
        default=None,
        dest="max_files",
        help="Maximum files each language analyzer reads: the first N it "
             "finds, in discovery order (for large repos). Linkers are not "
             "bounded; neither are the SCIP backends, which index the "
             "whole repository.",
    )
    p_run.add_argument(
        "--max-file-bytes",
        type=int,
        default=None,
        dest="max_file_bytes",
        help="Skip files exceeding this size in bytes (default: no limit)",
    )
    p_run.add_argument(
        "--compact",
        action="store_true",
        help="Compact output: include top symbols by centrality coverage with "
             "bag-of-words summary of omitted items (LLM-friendly)",
    )
    p_run.add_argument(
        "--coverage",
        type=_unit_interval_arg("--coverage"),
        default=0.8,
        help="Target centrality coverage for --compact mode (0.0-1.0, default: 0.8)",
    )
    p_run.add_argument(
        "--connectivity",
        action="store_true",
        dest="connectivity",
        default=True,
        help="'connected core' for --compact mode: connectivity-aware selection "
             "that bridges disconnected entrypoints. This is the DEFAULT; the "
             "flag is retained as an explicit no-op because it shipped in "
             "v7.0.0. Pass --no-connectivity for centrality-ranked selection.",
    )
    p_run.add_argument(
        "--no-connectivity",
        action="store_false",
        dest="connectivity",
        help="centrality-ranked (most-important-first) --compact selection, "
             "matching the sketch. Trades a connected crop for an importance "
             "ordering; see the compact section of the spec.",
    )
    p_run.add_argument(
        "--budgets",
        type=str,
        default=None,
        dest="budgets",
        help="Generate output files at token budgets. Comma-separated specs "
             "like '4k,16k,64k'. Use 'default' for standard budgets (4k,16k,64k), "
             "'none' to disable. Default: generate budget files alongside full output.",
    )
    p_run.add_argument(
        "--tiers",
        type=str,
        default=None,
        dest="budgets",  # Maps to same dest as --budgets
        help=argparse.SUPPRESS,  # Hidden (deprecated alias for --budgets)
    )
    p_run.add_argument(
        "-e", "--exclude",
        action="append",
        default=[],
        dest="extra_excludes",
        metavar="PATTERN",
        help="Additional exclude pattern (can be repeated, e.g. -e '*.json' -e 'vendor')",
    )
    _add_trace_deps_argument(p_run)
    p_run.add_argument(
        "--frameworks",
        type=str,
        default=None,
        metavar="SPEC",
        help="Framework detection mode: 'none' (skip), 'all' (exhaustive), "
             "or comma-separated list (e.g., 'fastapi,celery'). "
             "Default: auto-detect based on detected languages.",
    )
    p_run.add_argument(
        "--progress",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Show progress on stderr: the phase, elapsed time, and a stack heartbeat "
             "every 30s (HG_HEARTBEAT=N sets the interval, 0 disables) "
             "(default: on, use --no-progress to disable)",
    )
    p_run.add_argument(
        "--locale",
        type=str,
        default=None,
        metavar="CODE",
        help="Analyze translated docs for this locale instead of English "
             "(e.g., --locale ja-jp). By default, translated documentation "
             "directories are excluded to avoid processing duplicate content.",
    )
    p_run.add_argument(
        "--no-handler-slices",
        action="store_true",
        dest="no_handler_slices",
        help="Disable per-route-handler forward slices. By default "
             "`run` emits slice.handler.<METHOD>.<path>.json for each "
             "detected handler into a ``<out-stem>.slices/`` subdirectory next "
             "to --out (capped at --max-handler-slices). Use this flag to "
             "skip the extra files entirely.",
    )
    p_run.add_argument(
        "--max-handler-slices",
        type=int,
        default=_DEFAULT_MAX_HANDLER_SLICES,
        metavar="N",
        help=f"Maximum per-handler forward slices to emit (default: "
             f"{_DEFAULT_MAX_HANDLER_SLICES}). Overflow handlers are listed in "
             f"the ``<out-stem>.slices/slice.handler.index.json`` companion "
             f"file with pointers to re-derive on demand.",
    )
    # Large repos produce JSON outputs of hundreds of MB that gzip to a small
    # fraction of their uncompressed size (WI-kojob). `--gzip` writes the main output and any
    # budget-tier outputs as `.gz`; pair with `--out foo.json.gz`.
    p_run.add_argument(
        "--gzip",
        action="store_true",
        dest="gzip_output",
        default=False,
        help="Write the main output and any budget-tier outputs as "
             "gzipped JSON. Pair with `--out foo.json.gz`. Downstream "
             "tools like `zcat foo.json.gz | jq .` round-trip cleanly.",
    )
    # `--no-sketch-fan-out` is an explicit named alias (WI-kojob) for
    # `--budgets none` — surfaced in argparse so it shows up in --help
    # alongside `--no-handler-slices` (the symmetric side-output
    # suppressor).
    p_run.add_argument(
        "--no-sketch-fan-out",
        action="store_true",
        dest="no_sketch_fan_out",
        default=False,
        help="Skip emission of the precomputed sketch-tier preview "
             "files (`<stem>.{4k,16k,64k}.json`). Equivalent to "
             "`--budgets none`; wins over an explicit `--budgets ...` "
             "value.",
    )
    p_run.add_argument(
        "--reproducible",
        action="store_true",
        default=False,
        help="Byte-reproducible output: two runs on the same tree with the "
             "same hypergumbo write identical JSON. Run ids become "
             "content-derived (sha256:) and timestamps and durations fixed "
             "values (SOURCE_DATE_EPOCH if set, else 1970-01-01T00:00:00Z); "
             "marked by reproducibility_context.byte_reproducible.",
    )
    p_run.set_defaults(func=cmd_run)

    # hypergumbo slice
    slice_epilog = """\
Examples:
  hypergumbo slice --entry main              # Forward slice from main()
  hypergumbo slice --entry main --reverse    # What calls main()?
  hypergumbo slice --entry "UserService"     # Slice from a class
  hypergumbo slice --list-entries            # Show detected entry points
  hypergumbo slice --entry auto              # Auto-detect entry point
  hypergumbo slice --entry main --flat       # Output for external tools
  hypergumbo slice --files changed.txt       # Find files affected by changes

Output format:
  Default: {schema_version, view, feature: {nodes, edges, ...}}
  --inline: Same as default, but feature includes full node/edge objects
  --flat:   {nodes: [...], edges: [...]} - simple format for external tools
  --files:  List of dependent file paths (for smart test selection)

Use cases:
  - Understand what code main() depends on (forward slice)
  - Find all callers of a function (reverse slice)
  - Extract a focused subgraph for debugging or review
  - Smart test selection: find tests affected by changed files

Auto-discovers cached results from 'hypergumbo survey', or specify --input."""

    p_slice = sub.add_parser(
        "slice",
        help="Extract subgraph from an entry point",
        epilog=slice_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_slice)
    _add_trace_deps_argument(p_slice)
    p_slice.add_argument(
        "--entry",
        default="auto",
        help="Entrypoint to slice from: symbol name, file path, node ID, "
             "'module:name' shorthand (e.g. cli:main), or 'auto' to detect "
             "automatically (default: auto)",
    )
    p_slice.add_argument(
        "--list-entries",
        action="store_true",
        help="List detected entrypoints and exit (do not slice)",
    )
    p_slice.add_argument(
        "--out",
        default=None,
        help="Output JSON path (default: slice.<entry-name>.json)",
    )
    _add_input_argument(p_slice)
    p_slice.add_argument(
        "--max-hops",
        type=int,
        default=None,
        help="Maximum traversal depth (default: unlimited, bounded by --max-files)",
    )
    p_slice.add_argument(
        "--max-files",
        type=int,
        default=100,
        help="Maximum number of files to include (default: 100)",
    )
    p_slice.add_argument(
        "--min-confidence",
        type=float,
        default=0.0,
        help="Minimum edge confidence to follow (default: 0.0)",
    )
    p_slice.add_argument(
        "--exclude-tests",
        action="store_true",
        help="Exclude test files from the slice",
    )
    p_slice.add_argument(
        "--exclude-utility",
        action="store_true",
        help="Exclude utility files (docs, examples, scripts) from the slice",
    )
    p_slice.add_argument(
        "--reverse",
        action="store_true",
        help="Reverse slice: find callers of the entry point (what calls X?)",
    )
    p_slice.add_argument(
        "--max-tier",
        type=int,
        choices=[1, 2, 3, 4],
        default=None,
        dest="max_tier",
        help="Stop at supply chain tier boundary (1=first-party only, "
             "2=+internal, 3=+external, 4=all). Default: no tier filtering.",
    )
    p_slice.add_argument(
        "--hub-threshold",
        type=_nonneg_int_arg("--hub-threshold"),
        default=50,
        dest="hub_threshold",
        help="Prune hub nodes: nodes with more outgoing (forward) or incoming "
             "(reverse) edges than this threshold are included but not traversed. "
             "Prevents slice explosion through high-degree utility functions "
             "(default: 50). Use --hub-threshold 0 to disable.",
    )
    p_slice.add_argument(
        "--exclude-imports",
        action="store_true",
        dest="exclude_imports",
        help="Exclude import/module edges from both traversal and output. "
             "Produces a call-graph-only slice, removing file-level package "
             "dependencies that can constitute 60%%+ of edges in large codebases.",
    )
    p_slice.add_argument(
        "--language",
        default=None,
        help="Filter entry point matches to this language (e.g., python, javascript)",
    )
    p_slice.add_argument(
        "--inline",
        action="store_true",
        help="Include full node/edge objects in output (not just IDs). "
             "Makes slice.json self-contained without needing the survey.",
    )
    p_slice.add_argument(
        "--flat",
        action="store_true",
        help="Output flat structure with just nodes/edges arrays at top level. "
             "Useful for external tools expecting {nodes: [...], edges: [...]}. "
             "Implies --inline.",
    )
    p_slice.add_argument(
        "--group-by-module",
        action="store_true",
        dest="group_by_module",
        help="Group output nodes by file/module path. Implies --inline. "
             "Adds 'modules' dict (path → nodes) and 'module_edges' summary.",
    )
    p_slice.add_argument(
        "--dataflow",
        action="store_true",
        help="Only follow edges where a write/mutate at the source connects to "
             "a read at the destination. Produces tighter slices of "
             "actual data dependencies. Edges without access_mode metadata are "
             "still followed.",
    )
    p_slice.add_argument(
        "--io-boundary",
        default=None,
        metavar="CATEGORY",
        dest="io_boundary",
        help="Filter the slice to edges that reach the named I/O boundary "
             "category (e.g. fs_read, fs_write, net_send, subprocess). The "
             "classification is computed ephemerally from the io_primitives "
             "catalogs at slice time — there is no persisted io_boundary field "
             "(see `hypergumbo io-boundaries`, the canonical full-graph view). "
             "It reads the catalogues io-boundaries reads, under the three "
             "flags below.",
    )
    _add_io_catalogue_flags(p_slice)
    p_slice.add_argument(
        "--files",
        default=None,
        metavar="FILE",
        help="File containing list of changed paths (one per line). "
             "Finds all symbols in these files and performs reverse slice to "
             "identify dependent files. Used for smart test selection.",
    )
    p_slice.add_argument(
        "--output",
        default=None,
        metavar="FILE",
        help="Output file for --files mode (list of dependent file paths). "
             "If not specified, writes to stdout.",
    )
    _add_minimal_argument(p_slice)
    p_slice.set_defaults(func=cmd_slice)

    # hypergumbo search
    search_epilog = """\
Examples:
  hypergumbo search "parse"               # Find symbols containing "parse"
  hypergumbo search "User" --kind class   # Find classes with "User"
  hypergumbo search "test" --limit 50     # Show more results
  hypergumbo search "handle" --language python

Auto-discovers cached results from 'hypergumbo survey', or specify --input."""

    p_search = sub.add_parser(
        "search",
        help="Find symbols by name pattern",
        epilog=search_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_search.add_argument(
        "pattern",
        help="Pattern to search for (case-insensitive substring match)",
    )
    _add_path_argument(p_search)
    _add_input_argument(p_search)
    p_search.add_argument(
        "--kind",
        default=None,
        help="Filter by symbol kind (e.g., function, class, method)",
    )
    p_search.add_argument(
        "--language",
        default=None,
        help="Filter by language (e.g., python, javascript)",
    )
    p_search.add_argument(
        "--limit",
        type=_positive_result_limit,
        default=20,
        help="Maximum number of results to show; must be a positive integer "
             "(default: 20). The header always reports the total match count.",
    )
    _add_minimal_argument(p_search)
    p_search.set_defaults(func=cmd_search)

    # hypergumbo routes
    routes_epilog = """\
Examples:
  hypergumbo routes                       # Show all detected endpoints
  hypergumbo routes --language python     # Filter by language

Detects: Flask routes, FastAPI endpoints, Express routes, Django URLs, etc.

Auto-discovers cached results from 'hypergumbo survey', or specify --input."""

    p_routes = sub.add_parser(
        "routes",
        help="List detected API routes and endpoints",
        epilog=routes_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_routes)
    _add_input_argument(p_routes)
    p_routes.add_argument(
        "--language",
        default=None,
        help="Filter by language (e.g., python, javascript)",
    )
    # routes excludes test-file routes by default (WI-godos). Use
    # --include-tests to opt back in. The `-x` / `--exclude-tests` flag
    # is kept as a no-op alias so existing scripts don't break.
    p_routes.add_argument(
        "--include-tests",
        action="store_true",
        dest="include_tests",
        help="Include routes from test files (default: excluded)",
    )
    p_routes.add_argument(
        "-x",
        "--exclude-tests",
        action="store_true",
        dest="exclude_tests",
        help="(deprecated; excluded by default) Exclude routes from test files",
    )
    p_routes.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text). JSON goes to stdout; the run "
             "summary goes to stderr so stdout stays machine-parseable.",
    )
    _add_minimal_argument(p_routes)
    p_routes.set_defaults(func=cmd_routes)

    # hypergumbo explain
    explain_epilog = """\
Examples:
  hypergumbo explain "main"               # Show what main calls and is called by
  hypergumbo explain "UserService"        # Explain a class
  hypergumbo explain "parse_config"       # Explain a specific function
  hypergumbo explain "foo" --provenance   # Include derivation chains per edge
  hypergumbo explain "main" --first       # Pick the first match if ambiguous
  hypergumbo explain "main" --language go # Disambiguate by language
  hypergumbo explain "main" --file cmd/server.go  # Disambiguate by file suffix

Shows: Symbol location, origin passes, callers (what calls it), callees (what it calls).
Edge types are shown inline. Use --provenance to see which symbols each linker
consumed to construct each edge (PROV wasDerivedFrom).

A name matching symbols in more than one file is AMBIGUOUS: explain errors and
lists the candidates (matching `slice`). Use --language / --file to narrow, or
--first to accept the top match.

Auto-discovers cached results from 'hypergumbo survey', or specify --input."""

    p_explain = sub.add_parser(
        "explain",
        help="Show callers and callees of a symbol",
        epilog=explain_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_explain.add_argument(
        "symbol",
        help="Symbol name to explain (case-insensitive)",
    )
    _add_path_argument(p_explain)
    _add_input_argument(p_explain)
    p_explain.add_argument(
        "-x",
        "--exclude-tests",
        action="store_true",
        dest="exclude_tests",
        help="Exclude callers/callees from test files",
    )
    p_explain.add_argument(
        "--with-source",
        action="store_true",
        dest="with_source",
        default=True,
        help="Show source code for symbol, callers, and callees (default: enabled)",
    )
    p_explain.add_argument(
        "--no-source",
        action="store_false",
        dest="with_source",
        help="Omit source code from explain output",
    )
    p_explain.add_argument(
        "-t",
        "--tokens",
        type=_positive_token_budget,
        default=None,
        dest="tokens",
        help="Token budget for source code (must be a positive integer; omits low-priority sources when exceeded)",
    )
    p_explain.add_argument(
        "--provenance",
        action="store_true",
        default=False,
        dest="provenance",
        help="Show derivation chains (derived_from) for each edge",
    )
    # Disambiguation / bounding flags (parity with `symbols`; WI-nanut).
    p_explain.add_argument(
        "--language",
        default=None,
        help="Filter matches to this language (e.g., python, go)",
    )
    p_explain.add_argument(
        "--file",
        default=None,
        help="Filter matches to files whose path ends with this suffix",
    )
    p_explain.add_argument(
        "--first",
        action="store_true",
        default=False,
        help="Show only the first match instead of erroring on ambiguity",
    )
    p_explain.add_argument(
        "--limit",
        type=_positive_int_arg("--limit"),
        default=None,
        help="Maximum number of symbol sections to show (default: all)",
    )
    _add_minimal_argument(p_explain)
    p_explain.set_defaults(func=cmd_explain)

    # hypergumbo impact
    impact_epilog = """\
Examples:
  hypergumbo impact                         # What you changed and have not committed
  hypergumbo impact --since main            # Everything on this branch
  hypergumbo impact parse_config            # Tests that reach it, and what it can touch
  hypergumbo impact Session.prepare         # One method
  hypergumbo impact Session                 # A class: every method in it
  hypergumbo impact main --file cmd/run.go  # The main of one file
  hypergumbo impact merge --max-hops 3      # List tests up to 3 steps away
  hypergumbo impact merge --format json     # The whole answer for a program

With no SYMBOL the answer is about the functions and types you changed: those
with no test found come first, then the tests to read, starting with the fewest
that between them reach every changed symbol. Changed lines outside a function
and definitions you removed are listed apart.

With a SYMBOL, read the answer in two halves. Backward: the tests that reach the symbol, each
with one shortest path, line by line; then the callers no listed test goes
through. Forward: the files, network, environment and other outside systems the
symbol can lead to.

A step is one link between two functions: a call, a construction (which runs the
constructor, and in some languages the body of the type), a method of an
interface to a method that implements it, or a function passed on or used as a
decorator. A step marked (inferred) was found by a name, a type or a stored
function, and may lead elsewhere. Messages between a sender and a receiver
(queues, events) are not followed.

These are paths in the source, not test results. "No test found" does not say
that no test runs the code, and this is not a way to choose which tests to run.

The symbol is a full name, or the end of one (prepare for Session.prepare). A
name that fits several symbols is refused with the text that selects each.

Exit codes: 0 answered, also when no test was found; 2 the name is unknown or
fits several symbols, --since names no commit, or a flag or input file is wrong."""

    p_impact = sub.add_parser(
        "impact",
        help="Show which tests reach your change, or a symbol, and what outside systems it can touch",
        epilog=impact_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_impact.add_argument(
        "symbol",
        nargs="?",
        default=None,
        help="Function, method, constructor or type to answer for, by its full name "
             "(default: what the working tree changes)",
    )
    _add_path_argument(p_impact)
    p_impact.add_argument(
        "--since",
        default=None,
        metavar="COMMIT",
        help="Answer for everything changed since this commit, branch or tag, up to the "
             "files as they are; for a branch, since this one left it (default: HEAD)",
    )
    _add_input_argument(p_impact)
    p_impact.add_argument(
        "--file",
        default=None,
        metavar="SUFFIX",
        help="Only a symbol defined in a file whose path ends with SUFFIX "
             "(whole path parts: cart.py is not minicart.py)",
    )
    p_impact.add_argument(
        "--max-hops",
        type=_positive_int_arg("--max-hops"),
        default=2,
        metavar="N",
        dest="max_hops",
        help="List the tests up to N steps away (default: 2). Farther ones are "
             "counted. When no test is that near, the nearest are listed.",
    )
    p_impact.add_argument(
        "--limit",
        type=_nonneg_int_arg("--limit"),
        default=None,
        metavar="N",
        help="Show at most N entries of each list (default: 5, or 10 for a change; "
             "0 shows all). Every total counts them all.",
    )
    p_impact.add_argument(
        "--format", choices=["text", "json"], default="text",
        help="Output format (default: text)",
    )
    _add_io_catalogue_flags(p_impact)
    _add_minimal_argument(p_impact)
    p_impact.set_defaults(func=cmd_impact)

    # hypergumbo catalog
    catalog_epilog = """\
Examples:
  hypergumbo catalog                      # List all analyzers

Shows which languages and frameworks hypergumbo can analyze.
The output begins with passes suggested for your current directory."""

    p_catalog = sub.add_parser(
        "catalog",
        aliases=["catalogue"],
        help="List analysis passes (analyzers, linkers) and framework patterns",
        epilog=catalog_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_catalog.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text)",
    )
    p_catalog.set_defaults(func=cmd_catalog)

    # hypergumbo build-grammars
    p_build = sub.add_parser(
        "build-grammars",
        help="Build tree-sitter grammars from source (Lean, Wolfram, Circom)",
    )
    p_build.add_argument(
        "--check",
        action="store_true",
        help="Check grammar availability without building",
    )
    p_build.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_build.set_defaults(func=cmd_build_grammars)

    # hypergumbo install-gitleaks
    p_gitleaks = sub.add_parser(
        "install-gitleaks",
        help="Install gitleaks for secret scanning",
    )
    p_gitleaks.add_argument(
        "--check",
        action="store_true",
        help="Check if gitleaks is installed without installing",
    )
    p_gitleaks.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_gitleaks.set_defaults(func=cmd_install_gitleaks)

    # hypergumbo uninstall-gitleaks
    p_uninstall_gitleaks = sub.add_parser(
        "uninstall-gitleaks",
        help="Uninstall gitleaks secret scanner",
    )
    p_uninstall_gitleaks.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_uninstall_gitleaks.set_defaults(func=cmd_uninstall_gitleaks)

    # hypergumbo install-backend
    p_install_backend = sub.add_parser(
        "install-backend",
        help=(
            "Install type-checker backends (scip-python, scip-typescript, "
            "scip-go, scip-java, rust-analyzer) and what they need, in hypergumbo's own folder"
        ),
    )
    p_install_backend.add_argument(
        "backends", nargs="+", choices=list(_BACKEND_LANGUAGES), metavar="NAME",
        help=f"One or more of {', '.join(_BACKEND_LANGUAGES)}",
    )
    p_install_backend.add_argument(
        "--check", action="store_true",
        help="Say whether each is installed, without installing; exit 1 iff one is not",
    )
    p_install_backend.add_argument("--quiet", action="store_true", help="Print the outcome only")
    p_install_backend.set_defaults(func=cmd_install_backend)

    # hypergumbo install-rust-analyzer
    p_install_ra = sub.add_parser(
        "install-rust-analyzer",
        help=(
            "Install rust-analyzer (via rustup, into your default toolchain) "
            "for the SCIP-backed Rust analyzer"
        ),
    )
    p_install_ra.add_argument(
        "--check",
        action="store_true",
        help="Check if rust-analyzer is installed without installing",
    )
    p_install_ra.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_install_ra.set_defaults(func=cmd_install_rust_analyzer)

    # hypergumbo trust-backend (ADR-0045)
    p_trust = sub.add_parser(
        "trust-backend",
        help=(
            "Record a per-repository decision to allow (or refuse) a backend "
            "that executes the analysed repository's code"
        ),
    )
    p_trust.add_argument(
        "backend_name",
        metavar="BACKEND",
        type=_backend_trust_name,
        help=("Backend to decide about (rust-analyzer or scip-java; the "
              "rust_analyzer and scip_java spellings are accepted too)"),
    )
    p_trust.add_argument(
        "path", nargs="?", default=".", help="Repository root (default: .)",
    )
    p_trust.add_argument(
        "--revoke", action="store_true", help="Record a refusal instead of a grant",
    )
    p_trust.add_argument(
        "--show", action="store_true", help="Print the recorded decision and exit",
    )
    p_trust.set_defaults(func=cmd_trust_backend)

    # hypergumbo trust-catalogues (ADR-0061 ruling 4)
    p_trust_cat = sub.add_parser(
        "trust-catalogues",
        aliases=["trust-catalogs"],
        help=(
            "Record a per-repository decision to load (or refuse) the "
            "catalogue data a repository's own .hypergumbo.toml names"
        ),
    )
    p_trust_cat.add_argument(
        "path", nargs="?", default=".", help="Repository root (default: .)",
    )
    p_trust_cat.add_argument(
        "--revoke", action="store_true", help="Record a refusal instead of a grant",
    )
    p_trust_cat.add_argument(
        "--show", action="store_true", help="Print the recorded decision and exit",
    )
    p_trust_cat.set_defaults(func=cmd_trust_catalogues)

    # hypergumbo backend-agreement (ADR-0057 §5)
    p_agree = sub.add_parser(
        "backend-agreement",
        help=(
            "Measure how two backends agree on one language, from a survey "
            "artifact's provenance slot (the only evidence that may change "
            "which backend wins by default)"
        ),
    )
    p_agree.add_argument("artifact", metavar="ARTIFACT", help="A survey artifact (JSON)")
    p_agree.add_argument(
        "--format", choices=["md", "json"], default="md",
        help="Output format: md (the committed docs/audits/ form, default) or json",
    )
    p_agree.add_argument("--out", metavar="FILE", help="Write to FILE instead of stdout")
    p_agree.set_defaults(func=cmd_backend_agreement)

    # hypergumbo uninstall-rust-analyzer
    p_uninstall_ra = sub.add_parser(
        "uninstall-rust-analyzer",
        help=(
            "Uninstall rust-analyzer (removes the rustup component from your "
            "default toolchain if present)"
        ),
    )
    p_uninstall_ra.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_uninstall_ra.set_defaults(func=cmd_uninstall_rust_analyzer)

    # hypergumbo cache-status
    cache_status_epilog = """\
Examples:
  hypergumbo cache-status              # Aggregate report + honk if over threshold
  hypergumbo cache-status --per-repo   # Per-repo breakdown (find the bloat source)

The honk-threshold warning fires when total cache size exceeds 1.0 GB.
Configure via HYPERGUMBO_CACHE_HONK_GB=<N> (set to 0 to silence)."""
    p_cache_status = sub.add_parser(
        "cache-status",
        help="Show cache status and statistics",
        epilog=cache_status_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_cache_status.add_argument(
        "--per-repo",
        action="store_true",
        help="List size, entry count, and last-used time per repo subdirectory",
    )
    p_cache_status.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_cache_status.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text)",
    )
    p_cache_status.set_defaults(func=cmd_cache_status)

    # hypergumbo cache-clear
    cache_clear_epilog = """\
Examples:
  hypergumbo cache-clear                              # Clear entire cache
  hypergumbo cache-clear --older-than 7               # Clear entries older than 7 days
  hypergumbo cache-clear --dry-run                    # Preview what would be deleted
  hypergumbo cache-clear --repo <id>                  # Clear one repo's entire subtree
  hypergumbo cache-clear --repo <id> --keep-latest 5  # Keep 5 newest state entries

The cache stores analysis results and embeddings for each repository.
Clearing it forces re-analysis on next run (slower but ensures fresh results)."""

    p_cache_clear = sub.add_parser(
        "cache-clear",
        help="Clear the hypergumbo cache",
        epilog=cache_clear_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_cache_clear.add_argument(
        "--older-than",
        type=int,
        metavar="DAYS",
        help="Only remove entries older than N days",
    )
    p_cache_clear.add_argument(
        "--repo",
        type=str,
        metavar="FINGERPRINT",
        help="Restrict deletion to one repo's subtree (top-level fingerprint dir name)",
    )
    p_cache_clear.add_argument(
        "--keep-latest",
        type=int,
        metavar="N",
        help=(
            "With --repo: keep the N most recent state-hash entries under "
            "<repo>/results/ and delete the rest"
        ),
    )
    p_cache_clear.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be deleted without deleting",
    )
    p_cache_clear.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_cache_clear.set_defaults(func=cmd_cache_clear)

    # hypergumbo install-embeddings
    p_install_embeddings = sub.add_parser(
        "install-embeddings",
        help="Install embedding dependencies (sentence-transformers)",
    )
    p_install_embeddings.add_argument(
        "--check",
        action="store_true",
        help="Check if embeddings are installed without installing",
    )
    p_install_embeddings.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_install_embeddings.set_defaults(func=cmd_install_embeddings)

    # hypergumbo uninstall-embeddings
    p_uninstall_embeddings = sub.add_parser(
        "uninstall-embeddings",
        help="Uninstall embedding dependencies",
    )
    p_uninstall_embeddings.add_argument(
        "--all",
        action="store_true",
        help="Also remove PyTorch (~2GB)",
    )
    p_uninstall_embeddings.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_uninstall_embeddings.set_defaults(func=cmd_uninstall_embeddings)

    # hypergumbo add-extras (single umbrella over every extras component;
    # WI-josif).
    p_add_extras = sub.add_parser(
        "add-extras",
        help="Install all optional extras (grammars, gitleaks, embeddings, and every type-checker backend)",
    )
    p_add_extras.add_argument(
        "--check",
        action="store_true",
        help="Print availability table and exit; exit 1 iff any component is missing",
    )
    p_add_extras.add_argument(
        "--skip",
        default=None,
        metavar="COMPONENTS",
        help=(
            "Comma-separated list of components to skip "
            "(grammars,gitleaks,embeddings," + ",".join(_BACKEND_LANGUAGES) + ")"
        ),
    )
    p_add_extras.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_add_extras.set_defaults(func=cmd_add_extras)

    # hypergumbo remove-extras
    p_remove_extras = sub.add_parser(
        "remove-extras",
        help="Uninstall optional extras (grammars, gitleaks, embeddings, and the backends hypergumbo installed)",
    )
    p_remove_extras.add_argument(
        "--skip",
        default=None,
        metavar="COMPONENTS",
        help=(
            "Comma-separated list of components to skip "
            "(grammars,gitleaks,embeddings," + ",".join(_BACKEND_LANGUAGES) + ")"
        ),
    )
    p_remove_extras.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress output",
    )
    p_remove_extras.set_defaults(func=cmd_remove_extras)

    # hypergumbo test-coverage
    # The "production functions" denominator (WI-rakol) is shared by
    # test-coverage and dead-code-maybe (both derive it from
    # ``production_callables``); document it once, in both epilogs.
    production_fn_doc = (
        '"Production functions" (the shared denominator for both '
        "test-coverage and\n"
        "dead-code-maybe) are the non-test function/method symbols, "
        "excluding\n"
        "the stand-in nodes linkers add for calls they cannot bind.  dead = production - reachable."
    )
    dead_code_epilog = production_fn_doc + (
        "\n\nAn unreached function is reported only where the run can see "
        "callers: at\n"
        "least one call edge must land on some function (or method) of its "
        "language.\n"
        "Where none does, the analyzer may emit no call edges for that "
        "language at\n"
        "all, and its unreached callables are counted and listed as withheld "
        "(text:\n"
        "'withheld, no call evidence'; JSON: no_call_evidence_groups and\n"
        "no_call_evidence_withheld), not as dead."
        "\n\nA call the run could not bind is not read as no call. A function "
        "that is\n"
        "reached only when each unresolved call is taken to run the functions "
        "its name,\n"
        "argument count and receiver type admit is listed as withheld (text: "
        "'withheld,\n"
        "reached only through an unresolved call'; JSON: "
        "unresolved_call_withheld), not as\n"
        "dead."
    )

    test_coverage_epilog = """\
Examples:
  hypergumbo test-coverage .                  # Show coverage summary
  hypergumbo test-coverage . --format json    # JSON output for tooling
  hypergumbo test-coverage . --top 10         # Top 10 hot/cold spots
  hypergumbo test-coverage . --max-tests 0    # Only show untested functions

Analyzes the call graph to estimate which functions are tested.
Does NOT execute code - uses static analysis only.
Language agnostic - works with any language hypergumbo supports.

Recall caveat: empirical false-negative rate ~20% across
4 languages measured in UAT 2026-04-13. The tool has high precision
but limited recall: tests that reach production code via reflection,
dispatch macros, or visitor patterns produce 'untested' false alarms.
Known per-language blind spots are listed in every text-format run as
a footer, and in JSON output under the 'caveats' field. Treat
'untested' as 'unreached by static call graph', not 'definitely
untested', before taking action on the cold-spot list.

Auto-discovers cached results from 'hypergumbo survey', or specify --input.

""" + production_fn_doc

    p_test_cov = sub.add_parser(
        "test-coverage",
        help="Estimate test coverage from call graph (static analysis)",
        epilog=test_coverage_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_test_cov)
    _add_input_argument(p_test_cov)
    p_test_cov.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text)",
    )
    p_test_cov.add_argument(
        "--min-tests",
        type=int,
        default=None,
        help="Only show functions called by at least N tests",
    )
    p_test_cov.add_argument(
        "--max-tests",
        type=int,
        default=None,
        help="Only show functions called by at most N tests (0 = untested only)",
    )
    p_test_cov.add_argument(
        "--top",
        type=int,
        default=None,
        help="Limit output to top N hot/cold spots",
    )
    _add_minimal_argument(p_test_cov)
    p_test_cov.set_defaults(func=cmd_test_coverage)

    # hypergumbo jank (ADR-0065)
    p_jank = sub.add_parser(
        "jank",
        help="Churn over the commit history, joined to complexity, callers and tests",
        description=(
            "Where in the code, and when, did the work go into reworking existing\n"
            "code rather than writing new code? Reads the first-parent history once\n"
            "and splits every commit, file by file, into new code, churn (lines\n"
            "added and deleted in a file that already existed) and whole-file\n"
            "deletions; normalises churn per package by the package's size at the\n"
            "time. With a survey (--input, or one cached by 'hypergumbo survey'),\n"
            "each file also gets its complexity, readability band, callers and\n"
            "untested functions, as separate columns. Never runs a survey itself.\n"
            "No author names or emails are read."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_jank)
    _add_input_argument(p_jank, INPUT_HELP_DISCOVER_ONLY)
    p_jank.add_argument("--period", choices=["quarter", "month", "release"],
                        default="quarter", help="Columns of time (default: quarter)")
    p_jank.add_argument("--fiscal-start-month", type=int, default=1, metavar="N",
                        help="First month of the year for quarters, 1-12 (default: 1)")
    p_jank.add_argument("--tags", default="*", metavar="PATTERN",
                        help="Tags that end a release, for --period release (default: all)")
    p_jank.add_argument("--include-mechanical", action="store_true",
                        help="Count flagged mechanical commits (formatter-shaped, or in "
                             ".git-blame-ignore-revs) in the cells; they are listed either way")
    p_jank.add_argument("--exclude", action="append", default=[], metavar="PATTERN",
                        help="Leave paths matching PATTERN (fnmatch; * crosses /) out of "
                             "the cells, as for generated and vendored paths; repeatable. "
                             "Excluded lines are reported")
    p_jank.add_argument("--depth", type=int, default=2, metavar="N",
                        help="Directory depth that names a package for files under no "
                             "Python package (default: 2)")
    p_jank.add_argument("--recent", type=int, default=4, metavar="N",
                        help="How many of the latest periods count as recent (default: 4)")
    p_jank.add_argument("--top", type=int, default=15, metavar="N",
                        help="Rows per section of the text table (default: 15)")
    p_jank.add_argument("--format", choices=["text", "json"], default="text",
                        help="Output format (default: text)")
    p_jank.add_argument("--out", metavar="FILE", default=None,
                        help="Also write the jank.json document to FILE")
    p_jank.set_defaults(func=cmd_jank)

    # hypergumbo dead-code-maybe
    p_dead_code = sub.add_parser(
        "dead-code-maybe",
        help="Find potentially dead code unreachable from entrypoints",
        epilog=dead_code_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_dead_code)
    _add_input_argument(p_dead_code)
    p_dead_code.add_argument(
        "--format", choices=["text", "json"], default="text",
        help="Output format (default: text)",
    )
    p_dead_code.add_argument(
        "--seeds", choices=["production", "entrypoints", "tests", "exports", "all"],
        default=None,
        help="Seed set for reachability analysis (default: production = "
             "entrypoints + exported public API). 'entrypoints' is "
             "the strict entry-only view (also disclosed as a bucket under the "
             "default). 'exports' uses symbols with is_exported=True. 'all' "
             "combines entrypoints, tests, and exports. Omitting the flag prints "
             "a note and the entrypoint-only / test-only-reachable buckets.",
    )
    p_dead_code.add_argument(
        "--min-confidence", type=float, default=0.0,
        help="Minimum entrypoint confidence threshold (default: 0.0)",
    )
    p_dead_code.add_argument(
        "--exclude-annotated", action="store_true", default=False,
        help="Exclude candidates with decorators, annotations, or framework concepts "
             "(these are likely framework-registered, not linker gaps)",
    )
    p_dead_code.add_argument(
        "--exclude-exports", action="store_true", default=False,
        help="Exclude candidates whose is_exported=True "
             "(public API — reachable by external callers outside the analysis scope)",
    )
    p_dead_code.add_argument(
        "--cross-lang-threshold", type=int, default=3,
        help="Demote (exclude) candidates whose name "
             "appears in >= N other-language files — near-certain cross-language "
             "dispatch / missing-edge false positives (default: 3). Set <= 0 to "
             "disable the demoter.",
    )
    _add_minimal_argument(p_dead_code)
    p_dead_code.set_defaults(func=cmd_dead_code_maybe)

    # hypergumbo repeat-finder
    p_repeat = sub.add_parser(
        "repeat-finder",
        help="Find structurally-identical implementations (refactoring leads)",
    )
    _add_path_argument(p_repeat)
    _add_input_argument(p_repeat)
    p_repeat.add_argument(
        "--format", choices=["text", "json"], default="text",
        help="Output format (default: text)",
    )
    p_repeat.add_argument(
        "--min-complexity", type=int, default=2,
        help="Drop clone clusters whose (shared) cyclomatic complexity is below "
             "N as trivial noise (default: 2). Pass 1 to include straight-line "
             "clones (no branches).",
    )
    p_repeat.add_argument(
        "--include-tests", action="store_true", default=False,
        help="Also show test-only clone clusters (parametrized tests are "
             "structurally identical by design; hidden by default, counted in "
             "the summary).",
    )
    p_repeat.add_argument(
        "--include-unknown-complexity", action="store_true", default=False,
        help="Also show function and method clusters whose complexity was not "
             "measured (neither dropped as trivial nor headlined; hidden by "
             "default, counted in the summary).",
    )
    p_repeat.add_argument(
        "--limit", type=int, default=20,
        help="Max clusters to show in text output per section (default: 20; "
             "--format json always emits the full list).",
    )
    _add_minimal_argument(p_repeat)
    p_repeat.set_defaults(func=cmd_repeat_finder)

    # hypergumbo symbols
    symbols_epilog = """\
Examples:
  hypergumbo symbols                        # Show top 200 symbols by connectivity
  hypergumbo symbols --all                  # Show all symbols
  hypergumbo symbols -x                     # Exclude test files
  hypergumbo symbols --max-per-file 5       # Max 5 symbols per file
  hypergumbo symbols --max-per-file 3 --all # All files, 3 symbols each
  hypergumbo symbols --kind function        # Only functions
  hypergumbo symbols --kind file            # Surface file nodes (else hidden)
  hypergumbo symbols --language python      # Only Python symbols
  hypergumbo symbols --col-width 200        # Wider Symbol/File columns
  hypergumbo symbols --wrap                 # Wrap long names instead of truncating

By default (and with --all) low-value kinds are hidden from the connectivity
table — file/dependency/project/package nodes and CSS class/id/variable/
keyframes/media/font-face/markdown kinds. Request one of these explicitly with
`--kind <k>` (e.g. `--kind file`, `--kind variable`) to surface it.

Output: Rich table with columns Symbol, Kind, In (in-degree), Out (out-degree),
Deg (total degree), File. Symbol and File columns default to 60 / 80 chars
(use --col-width to override, --wrap to fold long content across lines).
Sorted by file connectivity (hottest files first), then filename, then degree.

Auto-discovers cached results from 'hypergumbo survey', or specify --input."""

    p_symbols = sub.add_parser(
        "symbols",
        help="List symbols with connectivity (in-degree, out-degree)",
        epilog=symbols_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_symbols)
    _add_input_argument(p_symbols)
    p_symbols.add_argument(
        "-x", "--exclude-tests",
        action="store_true",
        dest="exclude_tests",
        help="Exclude symbols from test files",
    )
    p_symbols.add_argument(
        "--max-per-file",
        type=int,
        default=None,
        dest="max_per_file",
        metavar="N",
        help="Maximum symbols to show per file (prevents file domination)",
    )
    p_symbols.add_argument(
        "--kind",
        default=None,
        help=(
            "Filter by symbol kind (e.g., function, class, method). Low-value "
            "kinds hidden by default (file, variable, package, CSS/markdown "
            "kinds) are surfaced when requested explicitly, e.g. --kind file"
        ),
    )
    p_symbols.add_argument(
        "--language",
        default=None,
        help="Filter by language (e.g., python, javascript)",
    )
    p_symbols.add_argument(
        "--limit",
        type=int,
        default=200,
        help="Maximum number of symbols to show (default: 200)",
    )
    p_symbols.add_argument(
        "--all",
        action="store_true",
        dest="all",
        help=(
            "Show all symbols (ignore --limit). Low-value kinds are still "
            "hidden unless requested via --kind"
        ),
    )
    p_symbols.add_argument(
        "--col-width",
        type=int,
        default=None,
        dest="col_width",
        metavar="N",
        help=(
            "Width (chars) for Symbol and File columns. Default: 60 / 80. "
            "Capped at 1000."
        ),
    )
    p_symbols.add_argument(
        "--wrap",
        action="store_true",
        dest="wrap",
        help=(
            "Wrap long names/paths across lines instead of truncating "
            "with an ellipsis."
        ),
    )
    _add_minimal_argument(p_symbols)
    p_symbols.set_defaults(func=cmd_symbols)

    # hypergumbo compact
    compact_epilog = """\
Examples:
  hypergumbo compact --input hg.json --out hg.compact.json
  hypergumbo compact --input hg.json --max-symbols 50 --coverage 0.9
  hypergumbo compact --input hg.json --no-connectivity

Converts an existing survey to compact form with:
- Top symbols selected as a 'connected core' by default (connectivity-aware,
  so the crop is a usable graph); pass --no-connectivity for centrality-ranked
- Summary of omitted symbols (bag-of-words, path patterns, kinds)
- Induced subgraph edges (only edges between included symbols)

Useful for post-processing large surveys into LLM-friendly formats
without re-running the full analysis."""

    p_compact = sub.add_parser(
        "compact",
        help="Convert a survey to compact form with coverage-based truncation",
        epilog=compact_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_compact.add_argument(
        "--input",
        required=True,
        metavar="FILE",
        help="Input survey JSON file (required)",
    )
    p_compact.add_argument(
        "--out",
        default=None,
        metavar="FILE",
        help="Output file (default: print to stdout)",
    )
    p_compact.add_argument(
        "--max-symbols",
        type=_positive_int_arg("--max-symbols"),
        default=100,
        dest="max_symbols",
        help="Maximum symbols to include (default: 100)",
    )
    p_compact.add_argument(
        "--min-symbols",
        type=_nonneg_int_arg("--min-symbols"),
        default=10,
        dest="min_symbols",
        help="Minimum symbols to include (default: 10)",
    )
    p_compact.add_argument(
        "--coverage",
        type=_unit_interval_arg("--coverage"),
        default=0.8,
        help="Target centrality coverage 0.0-1.0 (default: 0.8)",
    )
    p_compact.add_argument(
        "--connectivity",
        action="store_true",
        dest="connectivity",
        default=True,
        help="'connected core': connectivity-aware selection that bridges "
             "disconnected entrypoints (the DEFAULT; retained as an explicit "
             "no-op because it shipped in v7.0.0)",
    )
    p_compact.add_argument(
        "--no-connectivity",
        action="store_false",
        dest="connectivity",
        help="centrality-ranked (most-important-first) selection, matching "
             "the sketch",
    )
    p_compact.set_defaults(func=cmd_compact)

    # hypergumbo io-boundaries
    io_boundaries_epilog = """\
Examples:
  hypergumbo io-boundaries .                          # Production-only IO map
  hypergumbo io-boundaries . --include-tests          # Also include test files
  hypergumbo io-boundaries . --format json            # JSON output (--json alias)
  hypergumbo io-boundaries . --input hg.json          # From existing analysis
  hypergumbo io-boundaries . --by-file                # Group by file
  hypergumbo io-boundaries . --boundary subprocess    # Filter to subprocess calls
  hypergumbo io-boundaries . --primitive os.execv     # Filter to specific primitive

Identifies call edges that reach I/O primitives (filesystem, network,
subprocess, environment) and groups them by boundary type. Test files
are excluded by default — pass --include-tests to see them.

Reading the output:
  [tier-N NAME]  The supply-chain tier of the code the call lands in:
                 1 first_party, 2 internal_dep, 3 external_dep, 4 derived.
                 `[tier-3 external_dep]` is a call into code outside the
                 repository: a dependency or the standard library.
  [HIGH RISK]    The call launches another program (subprocess boundary
                 only). A mark for triage, not a finding.
  I/O unknown    The external_potential bucket: calls into code that was not
                 analysed and that no catalogue row classifies. Their I/O is
                 unknown, not absent, so they are listed apart from the
                 total; --show-external-potential lists each call.
  The call shown is the one the catalogue classifies. A call on an object
  whose type the analysis could not determine is not classified, so a server
  may appear where its socket is set up (accept, createServer) and not at
  each later read.

A --boundary or --primitive value that names nothing exits 2 and says what
it could have been; an empty result therefore means no such call was found.

  hypergumbo verify-claims --show boundaries   What each boundary type means
  hypergumbo catalog-inventory                 Which languages have an I/O
                                               catalogue, and which are partial
  hypergumbo explain NAME                      Who calls NAME (`slice` writes a
                                               JSON subgraph for tools)"""

    p_io = sub.add_parser(
        "io-boundaries",
        help="Show every call that reaches the filesystem, network, subprocesses, the environment or IPC",
        epilog=io_boundaries_epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_path_argument(p_io)
    _add_input_argument(p_io)
    p_io.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text).",
    )
    p_io.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Alias for --format json (back-compat)",
    )
    p_io.add_argument(
        "--by-file",
        action="store_true",
        dest="by_file",
        help="Group output by source file instead of boundary type",
    )
    p_io.add_argument(
        "--boundary",
        default=None,
        metavar="TYPE",
        help="Filter to a specific boundary type (e.g., fs_write, subprocess)",
    )
    p_io.add_argument(
        "--primitive",
        default=None,
        metavar="NAME",
        help="Filter to a specific primitive (e.g., subprocess.run, os.execv)",
    )
    # Production-only is the default for io-boundaries (WI-sifif): test files
    # are noise for understanding production IO behavior and can hold most of
    # a boundary's chains. `--exclude-tests` is kept as a no-op for backward
    # compatibility with users/scripts already passing it; `--include-tests`
    # shows everything.
    p_io.add_argument(
        "-x",
        "--exclude-tests",
        action="store_true",
        dest="exclude_tests",
        default=True,
        help="(default behavior — kept for backward compatibility)",
    )
    p_io.add_argument(
        "--include-tests",
        action="store_false",
        dest="exclude_tests",
        help=(
            "Include I/O boundary chains originating from test files "
            "(default: production-only)"
        ),
    )
    # The `external_potential` bucket dominates display on large repos
    # (WI-mibag). Suppress it from the default text-output view; JSON output continues to
    # include it unconditionally for downstream tools / agents.
    # `--boundary external_potential` overrides the suppression too
    # since targeted filtering is its own opt-in.
    p_io.add_argument(
        "--show-external-potential",
        action="store_true",
        dest="show_external_potential",
        default=False,
        help=(
            "Include the `external_potential` bucket in text output "
            "(hidden by default since it tends to dominate the per-"
            "primitive view; JSON output and `--boundary "
            "external_potential` always include it)."
        ),
    )
    _add_io_catalogue_flags(p_io)
    _add_minimal_argument(p_io)
    p_io.set_defaults(func=cmd_io_boundaries)

    # hypergumbo verify-claims
    p_config = sub.add_parser(
        "config",
        help="Show per-language configuration (dataflow, IO, taint, function summaries)",
        epilog=(
            "`config` prints the built-in per-language analysis configuration "
            "(dataflow patterns, I/O primitives, function summaries) that ships "
            "with hypergumbo for the named LANGUAGE. Its security section says "
            "how far verify-claims follows a value in that language (the value "
            "walk, the call path only, or not at all) and lists the taint "
            "sources, sinks and sanitizers loaded for it. It does not analyze a "
            "repository or read a behavior-map substrate, so it accepts neither "
            "a path nor `--input` (unlike the analysis subcommands)."
        ),
    )
    p_config.add_argument(
        "language",
        help="Language name (e.g., go, python, java, rust)",
    )
    p_config.add_argument(
        "--format",
        choices=["json", "yaml", "text"],
        default="text",
        help="Output format (default: text)",
    )
    p_config.set_defaults(func=cmd_config)

    p_init_catalogs = sub.add_parser(
        "init-catalogs",
        aliases=["init-catalogues"],
        help="Create your catalogue home and seed the community overlays "
             "into it",
        epilog=(
            "Creates $XDG_CONFIG_HOME/hypergumbo/ with one <family>.d/ "
            "directory per user-extensible catalogue family, and seeds the "
            "shipped community overlays into io_primitives.d/ so you can edit "
            "them.\n"
            "\n"
            "SEED, NEVER COPY. The base catalogues are NOT written here — they "
            "stay inside hypergumbo and keep updating with it, and what lands "
            "in your directory are deltas layered on top. A full copy would "
            "mean the next release's rows never reach you, silently.\n"
            "\n"
            "Nothing is created unless you run this. Re-running never "
            "overwrites a file you have edited; it reports it as kept.\n"
            "\n"
            "You do NOT need this to get the community overlays: they already "
            "load from the wheel by default, and every run that uses them says "
            "so on stderr. This exists so you can override or extend them.\n"
            "\n"
            "On a machine with a ~/hypergumbo checkout, an interactive run "
            "(text output, stdin a terminal) also offers once to place EXAMPLE "
            "repo-tier overlay files in ~/hypergumbo/.hypergumbo-examples; the "
            "answer is recorded and the offer is not made again."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_init_catalogs.add_argument(
        "--home",
        default=None,
        help="Write to this directory instead of $XDG_CONFIG_HOME/hypergumbo",
    )
    p_init_catalogs.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text)",
    )
    p_init_catalogs.set_defaults(func=cmd_init_catalogs)

    p_cat_inv = sub.add_parser(
        "catalog-inventory",
        aliases=["catalogue-inventory"],
        help="Show what this installation knows: catalogue families, what you "
             "may extend, and per-language status",
        epilog=(
            "The 156 YAML files under hypergumbo are the substance of what it "
            "knows — which I/O primitives it recognises, which framework "
            "conventions it enriches, which taint sources it trusts. This "
            "reports what THIS installation carries.\n"
            "\n"
            "It answers four questions: what is loaded right now (including "
            "community overlays and your own rows); which families you may "
            "extend and where your file goes; whether your language has a "
            "catalogue at all and whether it is finished; and what each family "
            "changes, so a row count is not the only answer to 'why should I "
            "care'.\n"
            "\n"
            "Distinct from `catalog`, which lists the languages and frameworks "
            "hypergumbo can ANALYSE. This one is about the DATA behind that."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_cat_inv.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text)",
    )
    p_cat_inv.add_argument(
        "--guide",
        action="store_true",
        help=(
            "Print the catalogue guide and exit: every catalogue family, "
            "which you may extend and where your files go, the tiers "
            "(shipped, community, yours) and how to add a row. The same page "
            "as docs/CATALOGUES.md in the repository, rendered from this "
            "installation."
        ),
    )
    p_cat_inv.set_defaults(func=cmd_catalog_inventory)

    verify_claims_epilog = """\
Claims file format (YAML):

  claims:
    - id: SC-001                  # required: unique identifier
      text: No network sends      # required: human-readable description
      constraint:                 # one of two constraint shapes:
        # (a) boundary constraint:
        boundary: net_send        #   a value from the list below
        must_not_exist: true      #   or max_chains: N
        # (b) taint-flow constraint:
        # taint_flow:
        #   source_taint: untrusted_input
        #   prohibited_sink_zone: host_fs

A boundary constraint counts chains: a chain is one function's call to one
I/O primitive of that type (`hypergumbo io-boundaries --boundary TYPE`
counts them per primitive). `must_not_exist: true` holds when there are none; `max_chains:
N` holds when there are N or fewer. Give one of the two: a claim with
neither (or with `must_not_exist: false` alone) checks nothing and ends
`inconclusive`. A taint-flow constraint holds when no value carrying
`source_taint` reaches a call in `prohibited_sink_zone` without passing a
sanitizer. Sanitizers come from catalogue files (below); the key
`allowed_sanitizers:` is accepted for older claims files and not read.

""" + _verify_claims_boundary_vocabulary_help() + """
A top-level `extra_catalogs:` key may name extra catalogue files --
`io_primitives`, `sources`, `sinks`, `sanitizers` (see --io-primitives and
--taint-sources/--taint-sinks/--taint-sanitizers). Your persistent
taint model belongs in $XDG_CONFIG_HOME/hypergumbo/taint_sources.d/,
taint_sinks.d/ and taint_sanitizers.d/; `hypergumbo catalog-inventory
--guide` prints the catalogue guide.

@@TAINT-VOCABULARY@@

The claims file is validated up front: a malformed YAML, an unexpected
shape, an unknown field name, a field of the wrong type, or a boundary value
outside the vocabulary above produces a clear error and exit code 2 (not a
silent pass).

Exit codes: 0 = all confirmed; 1 = at least one violated; 2 = bad input
(a claims file or --input map that is missing, unreadable, invalid or holds
no claims, a catalogue that does not load, a bad argument), reported before
any verdict; 3 = at least one `confirmed_with_caveats` (and none violated or
inconclusive); 4 = at least one inconclusive (and none violated). When
verdicts differ, violated wins, then inconclusive, then caveats. Every
command shares five more: 70 = internal error (a bug in hypergumbo); 74 = a
condition of the machine stopped the run (the disk is full, a quota is
exceeded, the file system is read-only, a permission is refused); 75 = out
of memory (the run stopped below HYPERGUMBO_MIN_MEMORY_MB of headroom, or an
allocation failed; nothing was checked); 130 = interrupted (Ctrl-C); 141 =
broken pipe (the reader of stdout went away).

Exit 4 is not a pass: the claim was not checked, so a clean result on it
says nothing. The verdict says why after `NOT CONFIRMED:`, and the cause is
one of these:
  - the code calls into a library no catalogue row classifies (the commonest:
    hypergumbo's own rows cover the standard library, so `boto3.client(...)`
    is unexamined until a row says what it does). Declare its I/O in a file
    under $XDG_CONFIG_HOME/hypergumbo/io_primitives.d/ (`hypergumbo
    catalog-inventory --guide`, "Adding your own rows"); `hypergumbo
    init-catalogs` copies the shipped community rows there, which count once
    you delete a file's `provenance: community` line and so vouch for it;
  - a language in the repository has no I/O or taint catalogue, or its
    analyzer produced no calls (the run names it on stderr; `hypergumbo
    catalog-inventory` lists the languages covered);
  - the analysis found no calls at all (an empty path, or files no analyzer
    read);
  - the claim has no constraint it can check (see the claims file format).

@@EXIT-3@@

In every case the verdict names the entries or the sites, and the JSON envelope
carries them under each verdict's `caveats`.

A gate written `verify-claims ... || exit 1` therefore fails on exit 3 as well
as on 1 and 4. That is deliberate and fail-closed. Read 3 as "held, but here is
what I could not check" -- and decide per repository whether that is acceptable.
"""
    from .security_help import exit3_help

    verify_claims_epilog = verify_claims_epilog.replace(
        "@@EXIT-3@@", exit3_help())
    p_vc = sub.add_parser(
        "verify-claims",
        help="Verify security claims against I/O boundary map and taint flow",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=verify_claims_epilog,
    )
    from .security_help import (
        EPILOG_MARKER,
        SHOW_TOPIC_SUMMARY,
        install_lazy_epilog,
    )

    assert EPILOG_MARKER in verify_claims_epilog

    def _taint_vocabulary_help() -> str:
        from .security_help import taint_vocabulary_help

        return taint_vocabulary_help()

    # The taint block needs the taint catalogue, which nothing else loads at
    # start-up: built when this help is printed, never when the parser is.
    install_lazy_epilog(p_vc, _taint_vocabulary_help)
    p_vc.add_argument(
        "--claims",
        metavar="FILE",
        help=(
            "YAML file with security claims to verify. Required, except "
            "with --show."
        ),
    )
    p_vc.add_argument(
        "--show",
        nargs="?",
        const="",
        default=None,
        metavar="TOPIC",
        help=(
            "Print one of the documents that ship with hypergumbo and exit; "
            "needs no claims file, repository or network. TOPIC is one of: "
            + "; ".join(
                f"{topic} ({summary})"
                for topic, summary in SHOW_TOPIC_SUMMARY.items())
            + ". With no TOPIC, lists them."
        ),
    )
    _add_path_argument(p_vc)
    _add_input_argument(p_vc)
    p_vc.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="Output format (default: text).",
    )
    p_vc.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Alias for --format json (back-compat)",
    )
    _add_io_catalogue_flags(
        p_vc,
        no_default_overlays_help=(
            "Do not load community catalogue rows: the community I/O "
            "overlays that ship with hypergumbo, any overlay declaring "
            "provenance: community, and the community taint and "
            "function-summary files. They are third-party rows "
            "hypergumbo distributes and discloses but does not vouch for; a "
            "verdict reached with them is disclosed as such."
        ),
    )
    p_vc.add_argument(
        "--taint-overlay",
        action="append",
        default=None,
        metavar="NAME",
        help=(
            "Load a shipped opt-in taint overlay for this run. Repeatable. "
            "An overlay describes one code base's conventions and is never "
            "loaded unless named: gecko_ipc treats a value read from a Gecko "
            "IPC message (ReadParam, ReadIPDLParam, ParamTraits<T>::Read) as "
            "an ipc_message source and a raw copy (memcpy, memmove, PodCopy) "
            "as a raw_memory_copy sink. `--show overlays` lists every "
            "shipped overlay with all its labels and zones; you cannot add "
            "one. Its rows are community rows (`hypergumbo catalog-inventory "
            "--guide`)."
        ),
    )
    p_vc.add_argument(
        "--taint-sources",
        action="append",
        default=None,
        metavar="PATH",
        help=(
            "A taint source YAML file or directory for this run. "
            "Repeatable. Entries whose (module, name, kind) matches an "
            "auto-derived or built-in source are overridden."
        ),
    )
    p_vc.add_argument(
        "--taint-sinks",
        action="append",
        default=None,
        metavar="PATH",
        help=(
            "A taint sink YAML file or directory for this run. "
            "Repeatable. Entries whose (module, name, kind) matches an "
            "auto-derived or built-in sink are overridden."
        ),
    )
    p_vc.add_argument(
        "--taint-sanitizers",
        action="append",
        default=None,
        metavar="PATH",
        help=(
            "A taint sanitizer YAML file or directory for this run. "
            "Repeatable. User sanitizers concatenate onto the built-in "
            "list."
        ),
    )
    p_vc.add_argument(
        "--brief",
        action="store_true",
        help=(
            "Shorter text output: verdicts, the route of each flow and any "
            "catalogue row of yours that matched nothing. Leaves out the "
            "data-flow coverage and catalogue notes (one line says so) and "
            "prints a reason or caveat shared by several claims once. No "
            "effect on --format json or on the exit code."
        ),
    )
    p_vc.add_argument(
        "--include-non-production-sources",
        action="store_true",
        help=(
            "Count taint flows whose SOURCE is test, fixture or migration "
            "code against taint claims. Off by default: a test "
            "that opens a listener is not a network-exposure finding about "
            "the product, and one such flow is enough to make a whole claim "
            "'violated'. Excluded "
            "flows are always disclosed per-verdict in 'excluded_flows', "
            "never silently dropped."
        ),
    )
    _add_minimal_argument(p_vc)
    p_vc.set_defaults(func=cmd_verify_claims)

    # Assign subcommands to groups for help formatting
    # Core analysis commands (group_order=0) - ordered by suborder
    core_cmds = ["sketch", "survey", "slice", "search", "routes", "explain",
                 "impact", "catalog", "config", "test-coverage", "jank",
                 "dead-code-maybe", "repeat-finder", "symbols", "compact",
                 "io-boundaries", "verify-claims"]
    for i, cmd in enumerate(core_cmds):
        _set_subparser_group(sub, cmd, "core", 0, suborder=i)

    # Extras/installation commands (group_order=1) - ordered by suborder
    extras_cmds = ["add-extras", "remove-extras", "build-grammars",
                   "install-gitleaks", "uninstall-gitleaks",
                   "install-embeddings", "uninstall-embeddings",
                   "install-backend", "install-rust-analyzer", "uninstall-rust-analyzer"]
    for i, cmd in enumerate(extras_cmds):
        _set_subparser_group(sub, cmd, "extras", 1, suborder=i)

    # Trust grants, the analysis cache and the catalogues (group_order=2).
    # Every subcommand is in a named group: one with none would be listed
    # under a heading made from an internal fallback name.
    trust_cmds = ["trust-backend", "trust-catalogues", "backend-agreement",
                  "cache-status", "cache-clear", "init-catalogs",
                  "catalog-inventory"]
    for i, cmd in enumerate(trust_cmds):
        _set_subparser_group(sub, cmd, "trust", 2, suborder=i)

    # Build metavar dynamically from the registered subparsers in their
    # declared group/suborder, so `hypergumbo --help` cannot silently omit a
    # subcommand the way a hardcoded string would (WI-zunos).
    sub.metavar = "{" + ",".join(
        name for name, _subparser, _group, _is_new_group
        in _get_subparsers_by_group(sub)
    ) + "}"

    return p
