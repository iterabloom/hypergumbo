# SPDX-License-Identifier: AGPL-3.0-or-later
"""Installing and removing the optional parts: grammars, gitleaks, backends.

Each part has its own command, and ``add-extras`` / ``remove-extras`` run over
one table of all of them (``_extras_components``), type-checker backends
included.
"""
import argparse
import subprocess  # nosec B404 - subprocess needed for pip commands
import sys
from typing import Any, Callable

from ..build_grammars import build_all_grammars, check_grammar_availability
from ..gitleaks import install_gitleaks, is_gitleaks_available, uninstall_gitleaks
from ..rust_analyzer_install import uninstall_rust_analyzer
from ..tool_path import neutral_directory
from .backends import (
    _BACKEND_LANGUAGES,
    _RUST_NEEDS_AN_ANSWER,
    _backend_from_now_on,
    _rust_may_be_set_up,
)


def cmd_build_grammars(args: argparse.Namespace) -> int:
    """Build tree-sitter grammars from source (Lean, Wolfram, Circom)."""
    if args.check:
        # Just check availability
        status = check_grammar_availability()
        all_available = all(status.values())

        print("Grammar availability:")
        for name, available in status.items():
            symbol = "✓" if available else "✗"
            print(f"  {symbol} tree-sitter-{name}")

        if not all_available:
            print("\nRun 'hypergumbo build-grammars' to build missing grammars.")
            return 1
        return 0

    # Build grammars
    results = build_all_grammars(quiet=args.quiet)

    if all(results.values()):
        return 0
    else:
        failed = [name for name, ok in results.items() if not ok]
        print(f"\nFailed to build: {', '.join(failed)}", file=sys.stderr)
        return 1


def cmd_install_gitleaks(args: argparse.Namespace) -> int:
    """Install gitleaks for secret scanning."""
    if args.check:
        # Just check availability
        available = is_gitleaks_available()
        symbol = "\u2713" if available else "\u2717"
        print(f"gitleaks: {symbol} {'installed' if available else 'not installed'}")

        if not available:
            print("\nRun 'hypergumbo install-gitleaks' to install.")
            return 1
        return 0

    # Install gitleaks
    success = install_gitleaks(quiet=args.quiet)
    return 0 if success else 1


def cmd_uninstall_gitleaks(args: argparse.Namespace) -> int:
    """Uninstall gitleaks secret scanner."""
    success = uninstall_gitleaks(quiet=args.quiet)
    return 0 if success else 1


# add-extras / remove-extras umbrella over the per-component paths (grammars,
# gitleaks, and the type-checker backends; WI-josif). Each row is
# (component_name, is_available, install_fn, uninstall_fn), and the table is
# the single source of truth.
def _extras_components() -> list[tuple[str, Callable[..., Any], Callable[..., Any], Callable[..., Any]]]:
    """Return the rows the add-extras / remove-extras umbrella iterates over.

    Names are stable identifiers consumed by ``--skip``; their pretty
    display form (used for ``=== Section ===`` headers) is derived via
    ``_pretty_extras_name``.
    """
    # _is_grammars_available, _install_grammars, etc. are module-local helpers; reference via sys.modules so test-patches at
    # ``hypergumbo_core.cli.<name>`` apply during table construction.
    import sys
    cli_mod = sys.modules[__name__]

    return [
        (
            "grammars",
            cli_mod._is_grammars_available,
            cli_mod._install_grammars,
            cli_mod._uninstall_grammars,
        ),
        (
            "gitleaks",
            is_gitleaks_available,
            install_gitleaks,
            uninstall_gitleaks,
        ),
        *(_backend_row(name) for name in _BACKEND_LANGUAGES),
    ]


def _backend_row(name: str) -> tuple[str, Callable[..., Any], Callable[..., Any], Callable[..., Any]]:
    """The extras row of one type-checker backend."""
    from .. import backend_install, backend_presence

    def install(quiet: bool = False) -> bool:
        try:
            backend_install.install_backend(name, (lambda _line: None) if quiet else print)
        except backend_install.InstallFailed as exc:
            print(f"Error: {name}: {exc}", file=sys.stderr)
            return False
        return True

    def uninstall(quiet: bool = False) -> bool:
        removed = backend_install.remove_backend(name)
        if not removed and name == "rust-analyzer":
            return uninstall_rust_analyzer(quiet=quiet)
        if not removed and not quiet:
            print(f"{name} was not installed by hypergumbo, so it stays.")
        return True

    return name, lambda: backend_presence.is_backend_installed(name), install, uninstall


def _pretty_extras_name(name: str) -> str:
    """Convert a row name to the display form used in section headers.

    e.g. ``"grammars"`` -> ``"Grammars"``,
         ``"rust-analyzer"`` -> ``"Rust analyzer"``.
    """
    return name.replace("-", " ").capitalize()


def _is_grammars_available() -> bool:
    """All hypergumbo build-from-source grammars present and loadable."""
    return all(check_grammar_availability().values())


def _install_grammars(quiet: bool = False) -> bool:
    """Build all hypergumbo grammars; return True iff every grammar built.

    Per-grammar failure warnings go to stderr even in ``--quiet`` mode so
    partial-build state is observable. Without a C compiler none can be built,
    which is this machine's lack and no failure (``CannotInstall``). It is asked
    after the attempt: on Windows the build finds a compiler PATH does not show.
    """
    from ..backend_install import CannotInstall
    from ..c_compiler import has_c_compiler

    results = build_all_grammars(quiet=quiet)
    failed = [name for name, ok in results.items() if not ok]
    if failed and not has_c_compiler():
        raise CannotInstall("no C compiler")
    if failed:
        print(
            f"Warning: Failed to build grammars: {', '.join(failed)}",
            file=sys.stderr,
        )
        return False
    return True


def _uninstall_grammars(quiet: bool = False) -> bool:
    """pip uninstall the three source-built tree-sitter grammars.

    Targets the packages produced by ``_install_grammars`` /
    ``build_all_grammars`` (lean, wolfram, circom).
    """

    if not quiet:
        print("Removing source-built grammars...")
    cmd = [sys.executable, "-m", "pip", "uninstall", "-y",
           "tree-sitter-lean", "tree-sitter-wolfram", "tree-sitter-circom"]
    try:
        result = subprocess.run(  # nosec B603  # noqa: S603
            cmd, capture_output=True, timeout=300.0, cwd=neutral_directory(),
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        print(f"Error uninstalling grammars: {exc}", file=sys.stderr)
        return False
    if result.returncode != 0:  # pragma: no cover — pip rarely fails
        return False
    if not quiet:
        print("  Done!")
    return True


def _skipped_extras(args: argparse.Namespace) -> set[str]:
    """The component names ``--skip`` lists."""
    return {s.strip() for s in (getattr(args, "skip", None) or "").split(",") if s.strip()}


def cmd_add_extras(args: argparse.Namespace) -> int:
    """Install (or check) every optional extras component in one call.

    Components already installed are passed over. One this machine cannot have
    (``backend_install.CannotInstall``) is skipped, the reason in the summary,
    and is no failure; anything that went wrong is, and the exit code is 1.
    Whether to set up Rust without a C compiler is asked before the first
    download, so nobody finds a question waiting later.

    ``--check`` prints a status table and exits 0 iff every component is
    installed; exit 1 otherwise so scripts can gate on it.

    ``--skip COMPONENT[,COMPONENT...]`` omits the named components from
    both the status table and the install loop.
    """
    from ..backend_install import CannotInstall

    skip = _skipped_extras(args)
    outcomes: list[tuple[str, str, str]] = []
    if "rust-analyzer" not in skip and not getattr(args, "check", False):
        go_on = _rust_may_be_set_up()
        if go_on is None:
            print(_RUST_NEEDS_AN_ANSWER.format(how=" with --skip rust-analyzer"), file=sys.stderr)
            return 2
        if not go_on:
            skip.add("rust-analyzer")
            outcomes.append(("skipped", "rust-analyzer", "no C compiler"))

    rows = [row for row in _extras_components() if row[0] not in skip]

    if getattr(args, "check", False):
        all_present = True
        for name, row_available, _install, _uninstall in rows:
            available = row_available()
            symbol = "\u2713" if available else "\u2717"
            print(
                f"{name}: {symbol} "
                f"{'installed' if available else 'not installed'}",
            )
            if not available:
                all_present = False
        return 0 if all_present else 1

    for name, row_available, install, _uninstall in rows:
        if not args.quiet:
            print(f"=== {_pretty_extras_name(name)} ===")
        detail = (
            f"{_BACKEND_LANGUAGES[name]} {_backend_from_now_on(name)}"
            if name in _BACKEND_LANGUAGES else ""
        )
        if row_available():
            outcomes.append(("already here", name, ""))
        else:
            try:
                installed = install(quiet=args.quiet)
            except CannotInstall as exc:
                outcomes.append(("skipped", name, str(exc)))
            else:
                outcomes.append(("installed", name, detail) if installed else ("FAILED", name, "see above"))
        if not args.quiet:
            print()

    if not args.quiet:
        print("=== Summary ===")
        for state, name, detail in outcomes:
            print(f"  {state:<13} {name:<16} {detail}".rstrip())
        if any(state == "skipped" for state, _name, _detail in outcomes):
            print("\nTo add a backend later:  hypergumbo install-backend NAME")
        print("\nRun 'hypergumbo remove-extras' to uninstall.")

    return 1 if any(state == "FAILED" for state, _name, _detail in outcomes) else 0


def cmd_remove_extras(args: argparse.Namespace) -> int:
    """Uninstall every optional extras component in one call.

    The grammars row pip-uninstalls the three source-built tree-sitter
    grammars (lean, wolfram, circom). Re-adding requires git + a C
    compiler again. A backend's program is removed when hypergumbo installed
    it. rust-analyzer's rustup component is removed whenever rustup is on
    PATH, whoever added it; any other program the user installed stays.

    ``--skip COMPONENT[,COMPONENT...]`` omits the named components.
    """
    skip = _skipped_extras(args)
    rows = [row for row in _extras_components() if row[0] not in skip]

    exit_code = 0
    for name, row_available, _install, uninstall in rows:
        if not args.quiet:
            print(f"=== {_pretty_extras_name(name)} ===")
        if not row_available():
            if not args.quiet:
                print(f"{name} not installed. Skipping.")
        elif not uninstall(quiet=args.quiet):
            exit_code = 1
        if not args.quiet:
            print()

    if not args.quiet:
        print("=== Summary ===")
        print("Extras removed. hypergumbo will continue to work with core features.")
        print("Run 'hypergumbo add-extras' to reinstall.")

    return exit_code
