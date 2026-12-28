# SPDX-License-Identifier: AGPL-3.0-or-later
"""Argument types and shared flags of the ``hypergumbo`` command line.

The argparse ``type=`` callables (each refuses a bad value with the message the
user reads, except ``_backend_trust_name``, which only normalises the spelling),
the flags several subcommands declare the same way (``--minimal``,
``--input``, ``--trace-deps``, the path argument, the I/O catalogue flags), and
the checks a command makes on a value argparse let through
(``_reject_unknown_choice``) or on the config files (``_load_config_or_exit``).
"""
import argparse
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from .user_config import LayeredConfig

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .discovery import TraceDeps


def _reject_unknown_choice(
    value: str,
    valid: "frozenset[str]",
    *,
    subcommand: str,
    noun: str,
    list_valid: bool = False,
) -> int | None:
    """Reject a CLI filter value not in an enumerable set (INV-fabov family).

    Returns ``None`` when ``value`` is a member of ``valid``; otherwise prints
    a clear error plus a difflib did-you-mean suggestion to stderr and returns
    exit code 2. It is the shared guard against silently accepting an
    invalid filter value, and mirrors the inline ``config <language>``
    validation (INV-gufod) so every "unknown <noun>" rejection reads
    identically. ``list_valid`` adds the whole set, for one short enough to
    read (the I/O boundary types); a set of hundreds gets the suggestion only.
    """
    if value in valid:
        return None
    import difflib
    close = difflib.get_close_matches(value, sorted(valid), n=3, cutoff=0.5)
    print(
        f"hypergumbo {subcommand}: error: '{value}' is not a known {noun}.",
        file=sys.stderr,
    )
    if close:
        print(f"  Did you mean: {', '.join(close)}?", file=sys.stderr)
    if list_valid:
        print(f"  Valid: {', '.join(sorted(valid))}", file=sys.stderr)
    return 2


def _load_config_or_exit(repo_root: Path) -> "LayeredConfig":
    """Load both config tiers, or exit with the reason.

    A rejected setting must not surface as a traceback: the two cases that
    reach here are a user's typo and a repository trying to grant itself the
    right to execute its own build scripts, and both deserve a sentence the
    reader can act on. Matches the ``_ensure_*_or_exit`` shape already used
    for the parse-time backend gates.
    """
    from .user_config import ConfigError, load_layered_config

    try:
        return load_layered_config(repo_root=repo_root)
    except ConfigError as exc:
        print(f"hypergumbo: error: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc


def _positive_token_budget(raw: str) -> int:
    """argparse type for --tokens: require a positive integer.

    Without it, ``-t 0`` would silently be treated as "no budget" and
    produce the default 8000-token sketch, and negative values would produce
    a header-only output with exit code 0. Both are configuration errors
    and fail fast with a clear message (WI-pokor).
    """
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(
            f"token budget must be a positive integer, got {raw!r}"
        ) from exc
    if value <= 0:
        raise argparse.ArgumentTypeError(
            f"token budget must be a positive integer, got {value}"
        )
    return value


def _positive_result_limit(raw: str) -> int:
    """argparse type for a result-count ``--limit``: require a positive integer.

    Without it, ``search --limit -5`` would be silently interpreted as Python
    tail-drop slicing (``matches[:-5]``), and ``--limit 0`` would fall through
    the falsy guard and be treated as "no limit". Both are configuration
    errors — a result limit must be >= 1 — and fail fast with a clear message
    (INV-toniv).
    """
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(
            f"--limit must be a positive integer, got {raw!r}"
        ) from exc
    if value <= 0:
        raise argparse.ArgumentTypeError(
            f"--limit must be a positive integer, got {value}"
        )
    return value


def _positive_int_arg(label: str):
    """argparse ``type=`` factory: require a positive integer (>= 1) for ``label``.

    Rejects e.g. ``compact --max-symbols 0`` / negative, which would otherwise
    produce a degenerate view; fails fast with rc=2 (WI-vusaf).
    """
    def _parse(raw: str) -> int:
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise argparse.ArgumentTypeError(
                f"{label} must be a positive integer, got {raw!r}"
            ) from exc
        if value < 1:
            raise argparse.ArgumentTypeError(
                f"{label} must be a positive integer (>= 1), got {value}"
            )
        return value
    return _parse


def _nonneg_int_arg(label: str):
    """argparse ``type=`` factory: require a non-negative integer (>= 0) for ``label``."""
    def _parse(raw: str) -> int:
        try:
            value = int(raw)
        except (TypeError, ValueError) as exc:
            raise argparse.ArgumentTypeError(
                f"{label} must be a non-negative integer, got {raw!r}"
            ) from exc
        if value < 0:
            raise argparse.ArgumentTypeError(
                f"{label} must be a non-negative integer (>= 0), got {value}"
            )
        return value
    return _parse


def _trace_deps_arg(raw: str) -> "TraceDeps":
    """argparse ``type=`` for ``--trace-deps``: ``all``, ``none`` or ``a,b``."""
    from .discovery import TraceDeps

    try:
        return TraceDeps.parse(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"--trace-deps {exc}") from exc


def _add_trace_deps_argument(parser: argparse.ArgumentParser) -> None:
    """``--trace-deps`` on every command that can run an analysis.

    ADR-0004 §"Installed dependency source": installed dependency source
    (Mix ``deps/``, ``node_modules/``, a virtualenv, a package-manager
    ``vendor/``, ``Pods/``) is not parsed by default. The flag outranks the
    ``trace_deps`` configuration key for this one command; read commands find
    a traced survey through that key, not through a one-off flag, exactly as
    with an opt-in backend.
    """
    parser.add_argument(
        "--trace-deps",
        type=_trace_deps_arg,
        default=None,
        dest="trace_deps",
        metavar="PKG,...|all",
        help="Also analyse installed dependency source (Mix deps/, "
             "node_modules/, virtualenv site-packages, package-manager "
             "vendor/, Pods/), which is skipped by default: a comma-"
             "separated list of package names, 'all', or 'none' to "
             "override the trace_deps config key. Traced files are "
             "classified tier 3.",
    )


def _unit_interval_arg(label: str):
    """argparse ``type=`` factory: require a float in the inclusive range [0.0, 1.0].

    Rejects e.g. ``compact --coverage 1.5`` / negative (WI-vusaf).
    0.0 and 1.0 are valid (module tests use both).
    """
    def _parse(raw: str) -> float:
        try:
            value = float(raw)
        except (TypeError, ValueError) as exc:
            raise argparse.ArgumentTypeError(
                f"{label} must be a number in [0.0, 1.0], got {raw!r}"
            ) from exc
        if not (0.0 <= value <= 1.0):
            raise argparse.ArgumentTypeError(
                f"{label} must be in the range [0.0, 1.0], got {value}"
            )
        return value
    return _parse


def _add_minimal_argument(parser: argparse.ArgumentParser) -> None:
    """Opt-in ``--minimal`` for subcommands that can auto-run an analysis (WI-bikod).

    Ten subcommands run a full analysis on a cache miss, via
    ``_get_or_run_analysis``. By default that path inherits every one of
    ``survey``'s side-emission defaults, so a caller who typed ``slice --files``
    also pays for three budget-tier preview files, up to 25 per-route handler
    slices, and the sketch pre-computation block — while ``slice --files``
    reads only ``nodes`` and ``edges``.

    ``--minimal`` is the one word that declines the set. It is deliberately
    OPT-IN: the standing ruling (WI-pijal) is that those artifacts earn their
    place, so the default path is unchanged and the skip happens only when asked
    for. It is not offered on ``survey`` itself, which already has
    ``--budgets`` / ``--no-sketch-fan-out`` / ``--no-handler-slices`` and whose
    user typed the verb that produces them.

    Two honest limits, both stated in the help text: on a warm tree the flag
    changes nothing (there is no analysis to shape), and a survey cached from a
    ``--minimal`` run carries no ``sketch_precomputed`` block, so a later
    ``sketch`` recomputes it live instead of reading it (every consumer site
    guards on its presence, so this degrades in time, never in correctness).
    """
    parser.add_argument(
        "--minimal",
        action="store_true",
        default=False,
        help="When this command has to run an analysis itself (no cached "
             "survey), skip the side outputs it does not read: budget-tier "
             "previews, per-handler slices, and sketch pre-computation. No "
             "effect when a cached survey is reused. A survey cached from a "
             "--minimal run makes a later `sketch` recompute its inputs.",
    )


def _add_path_argument(parser: argparse.ArgumentParser) -> None:
    """Standard repo-path argument shared by all subcommands (WI-munuv).

    Each subcommand accepts both forms interchangeably:

        hypergumbo <cmd> /path/to/repo       # positional
        hypergumbo <cmd> --path /path/...    # flag

    Both default to ``None`` here; the post-process in ``main()``
    resolves to ``"."`` when neither is set, and reports an error
    when both are set explicitly. Keeping the destination split
    (``path`` for positional, ``_path_flag`` for the option) is the
    only way to register both — argparse rejects two adds with the
    same dest. The post-process reunifies them so cmd functions can
    keep reading ``args.path`` unchanged.
    """
    parser.add_argument(
        "path",
        nargs="?",
        default=None,
        help="Path to repo root (default: current directory)",
    )
    parser.add_argument(
        "--path",
        dest="_path_flag",
        metavar="PATH",
        default=None,
        help="Path to repo root (alternative to positional argument)",
    )


#: The one statement of what ``--input`` does on every command that reads a
#: survey: all but ``jank`` (which only discovers) resolve it through the same
#: discover-or-analyse step, so each says the same thing.
INPUT_HELP = (
    "Read this survey file. Default: the repository's cached survey, or a "
    "fresh analysis when there is none."
)

#: ``--input`` on a command that only discovers a survey and never runs an
#: analysis (``jank``): it must not promise a fresh one.
INPUT_HELP_DISCOVER_ONLY = (
    "Read this survey file. Default: the survey 'hypergumbo survey' cached "
    "for the repository. This command never runs an analysis itself."
)

#: The sketch budget when ``-t`` is not given; the help quotes it.
DEFAULT_SKETCH_TOKENS = 8000


def _backend_trust_name(value: str) -> str:
    """A backend named as ``--backend`` spells it (``rust-analyzer``) or as
    the trust store keys it (``rust_analyzer``): one backend either way."""
    return value.replace("-", "_")


def _add_input_argument(parser: argparse.ArgumentParser, help_text: str = INPUT_HELP) -> None:
    """Add ``--input`` with a shared help line: :data:`INPUT_HELP`, or
    :data:`INPUT_HELP_DISCOVER_ONLY` for a command that never analyses."""
    parser.add_argument(
        "--input", type=str, default=None, metavar="FILE", help=help_text)


def _add_io_catalogue_flags(
    parser: argparse.ArgumentParser, *, no_default_overlays_help: str = "",
) -> None:
    """The three flags :func:`_resolve_io_catalogs` reads, for one subcommand.

    Every command that classifies I/O takes the same three, so a catalogue
    configuration that works on one works on the others.
    ``no_default_overlays_help`` replaces the flag's help where the command
    omits more than the I/O overlays (verify-claims also drops the community
    taint and summary files).
    """
    parser.add_argument(
        "--no-default-overlays",
        action="store_true",
        help=no_default_overlays_help or (
            "Do not load the community I/O overlays that ship with "
            "hypergumbo. They are third-party rows hypergumbo distributes "
            "and discloses but does not vouch for; this omits "
            "them, and any overlay declaring provenance: community, leaving "
            "only the stdlib-scoped built-in catalog plus the overlays you "
            "vouch for."
        ),
    )
    parser.add_argument(
        "--in-repo-catalogues", "--in-repo-catalogs",
        action="store_true",
        help=(
            "Load the catalogue data this repository's own .hypergumbo.toml "
            "names (its io_primitives overlays) for this run. Catalogue data "
            "inside the analysed repository is off unless you opt in, so a "
            "repository cannot change what is checked about it; "
            "`hypergumbo trust-catalogues PATH` opts in for one "
            "repository instead of one run."
        ),
    )
    parser.add_argument(
        "--io-primitives",
        action="append",
        default=None,
        metavar="PATH",
        help=(
            "An I/O primitive overlay YAML for this run. Repeatable; a later "
            "path outranks an earlier one, and all outrank the built-in "
            "catalog on qualified-name match. The built-in catalog stays "
            "to the standard library by design, so third-party libraries "
            "(requests, httpx, ...) are declared in an overlay. For a "
            "persistent one use $XDG_CONFIG_HOME/hypergumbo/io_primitives.d/ "
            "(`hypergumbo init-catalogs` seeds the community overlays there); "
            "`hypergumbo catalog-inventory --guide` prints the catalogue guide."
        ),
    )
