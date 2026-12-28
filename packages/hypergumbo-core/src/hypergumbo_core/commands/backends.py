# SPDX-License-Identifier: AGPL-3.0-or-later
"""The commands about type-checker backends: install, trust, compare.

``BACKEND_CHOICES`` holds the names ``--backend`` accepts; acting on that flag is
``main``'s job (``hypergumbo_core.cli``).
"""
import argparse
import json
import sys
from pathlib import Path
from typing import Callable, Optional

from .output import _write_out_file


BACKEND_CHOICES: tuple[str, ...] = (
    "tree-sitter", "rust-analyzer", "scip-python", "scip-typescript", "scip-go", "scip-java",
)
"""The values ``--backend`` accepts: the root parser's ``choices=`` and the
pre-scan's validation read this one tuple, so they cannot drift apart."""


#: What the built-in analyzer reads in a backend's place.
_BACKEND_LANGUAGES = {
    "scip-python": "Python", "scip-typescript": "TypeScript and JavaScript", "scip-go": "Go",
    "scip-java": "Java and Kotlin", "rust-analyzer": "Rust",
}


def cmd_backend_agreement(args: argparse.Namespace) -> int:
    """Measure how two backends agree, from one artifact's provenance slot.

    ADR-0057 §5 rules that the built-in arbitration default is incumbent-first
    "until a per-attribute measurement shows otherwise", and §10 that a
    backend may declare itself authoritative for an attribute only by citing
    a committed table. This is the instrument that produces the table
    (``docs/audits/``, ``kind: backend_agreement``): it reads the merge
    pass's own ``attribution`` / ``alternatives`` and the folded edges, so
    the pairing measured is the pairing the pipeline performed. Markdown by
    default (the committed form), ``--format json`` for a machine reader,
    ``--out`` to write a file instead of stdout. Exit 2 when the artifact
    cannot be read; an artifact with one producer per language is a valid
    measurement that says so, exit 0.
    """
    import datetime as _dt

    from ..backend_agreement import measure_backend_agreement, render_markdown, to_json

    artifact_path = Path(args.artifact)
    try:
        artifact = json.loads(artifact_path.read_text())
    except (OSError, ValueError) as exc:
        print(f"hypergumbo backend-agreement: cannot read {artifact_path}: {exc}", file=sys.stderr)
        return 2
    reports = measure_backend_agreement(artifact)
    label = artifact_path.name
    if args.format == "json":
        text = json.dumps(to_json(reports, artifact_label=label), indent=2) + "\n"
    else:
        text = render_markdown(
            reports, artifact_label=label, date=_dt.date.today().isoformat(),
        )
    if args.out:
        _write_out_file(Path(args.out), text)
    else:
        print(text, end="")
    return 0


def cmd_trust_backend(args: argparse.Namespace) -> int:
    """Record, revoke, or show a per-repository backend trust decision.

    ADR-0045 rulings 6-8. This is the durable per-repository opt-in that
    ``HYPERGUMBO_RUST_ANALYZER=1`` in a shell profile could only fake at the
    wrong scope: the variable is global, so it opts in every Rust repository
    the user ever analyses, including ones cloned to audit (WI-sobig).

    HONEST LIMIT ON RULING 6. The ADR asks for a store the human owns and an
    automated agent cannot write, generalising ADR-0013's ``config.yaml``
    ownership pattern. That separation is enforceable only by the OPERATING
    SYSTEM, and only when the agent runs as a different user: hypergumbo
    cannot tell an agent from a person when both share a uid. What this
    command does is write ``0600`` and keep the store out of any synced
    directory; an operator who wants the stronger property must ``chown`` the
    store to the human account, exactly as ``tracker init`` does for its
    config. Documented rather than pretended.
    """
    from ..backend_trust import manifests_of, read_decision, record_decision, trust_store_root

    repo_root = Path(args.path).resolve()
    backend = args.backend_name
    revoking, advisory = manifests_of(backend)
    revoking_names = ", ".join(revoking)

    if args.show:
        decision = read_decision(repo_root, backend)
        if decision is None:
            print(f"{backend}: no decision recorded for {repo_root}")
            return 0
        if decision.recorded_grant and decision.build_changed:
            # The one case worth spelling out: they DID say yes, and the file
            # that executes has changed since. Reporting a bare "DECLINED"
            # here would be true of the effective answer and misleading about
            # what happened.
            print(f"{backend}: REVOKED for {decision.repo_path}")
            if backend == "scip_java":
                changed = f"A build file ({revoking_names}, anywhere in the tree)"
            else:
                changed = revoking_names if len(revoking) == 1 else f"One of {revoking_names}"
            print(
                f"  {changed} has changed since you granted this. The grant no "
                "longer applies — review the change, then "
                "re-run this command to grant it again.",
            )
            return 0
        state = "GRANTED" if decision.granted else "DECLINED"
        print(f"{backend}: {state} for {decision.repo_path}")
        if decision.advisory_changed:
            print(
                f"  NOTE: {', '.join(advisory)} has changed since this decision was "
                f"recorded. That does not revoke the grant — only {revoking_names} "
                "does. Mentioned so the change is not invisible.",
            )
        return 0

    granted = not args.revoke
    try:
        record_decision(repo_root, backend, granted, environ=None)
    except ValueError as exc:
        print(f"hypergumbo: error: {exc}", file=sys.stderr)
        return 2
    verb = "Granted" if granted else "Declined"
    print(f"{verb} {backend} for {repo_root}")
    print(f"  recorded in {trust_store_root()}")
    if granted:
        what = (
            "its Maven or Gradle build, and every build script and plugin it declares,"
            if backend == "scip_java" else "its build scripts (build.rs) and proc macros"
        )
        print(f"  Indexing this repository will run {what} as you.")
    return 0


def cmd_install_rust_analyzer(args: argparse.Namespace) -> int:
    """Install rust-analyzer (WI-dotud) or report availability via ``--check``.

    ``--check`` reports the status of *both* the rustup binary and the
    ``hypergumbo-lang-rust-analyzer`` Python integration package, and the
    bare ``install-rust-analyzer`` invocation refuses to install the binary
    when the integration package is missing \u2014 installing the binary
    alone leaves the SCIP backend a silent no-op. (WI-jinoh / BUG-06)
    """
    from ..rust_analyzer_install import (
        install_rust_analyzer,
        is_rust_analyzer_available,
        is_rust_analyzer_integration_installed,
    )

    integration_installed = is_rust_analyzer_integration_installed()

    if args.check:
        available = is_rust_analyzer_available()
        symbol = "\u2713" if available else "\u2717"
        print(
            f"rust-analyzer: {symbol} "
            f"{'installed' if available else 'not installed'}",
        )
        ipkg_symbol = "\u2713" if integration_installed else "\u2717"
        print(
            f"hypergumbo-lang-rust-analyzer: {ipkg_symbol} "
            f"{'installed' if integration_installed else 'not installed'}",
        )
        if not available:
            from ..install_steps import rust_analyzer_install_steps

            print(f"\n{rust_analyzer_install_steps()}")
        if not integration_installed:
            print(
                "\nThe SCIP backend also requires the "
                "hypergumbo-lang-rust-analyzer Python integration package, "
                "which this installs too:\n"
                "  hypergumbo install-backend rust-analyzer",
            )
        return 0 if (available and integration_installed) else 1

    if not integration_installed:
        print(
            "hypergumbo: error: cannot enable the SCIP backend \u2014 the "
            "hypergumbo-lang-rust-analyzer Python integration package is "
            "not installed. Installing the rustup binary alone would "
            "leave --backend rust-analyzer as a silent no-op. To install "
            "both:\n"
            "  hypergumbo install-backend rust-analyzer",
            file=sys.stderr,
        )
        return 2

    success = install_rust_analyzer(quiet=args.quiet)
    return 0 if success else 1


def _rust_may_be_set_up(read: "Callable[[], str] | None" = None) -> Optional[bool]:
    """Ask, before anything is downloaded, when Rust would lack a C compiler.

    True: go on. False: skip Rust. None: there is no terminal to ask, and the
    command should stop. Most Rust projects need a C compiler to build, and
    installing one changes the whole system, so hypergumbo shows the command
    (``c_compiler``) and never runs it.
    """
    from ..backend_consent import _at_a_terminal
    from ..backend_presence import is_backend_installed
    from ..c_compiler import advice, has_c_compiler, install_command

    if has_c_compiler() or is_backend_installed("rust-analyzer"):
        return True
    print(f"No C compiler found. Most Rust projects need one to build.\n{advice(install_command())}\n",
          file=sys.stderr)
    if not _at_a_terminal():
        return None
    while True:
        print("Set up Rust?  [y] I've installed it, check again   [N] skip Rust\n> ",
              end="", file=sys.stderr, flush=True)
        line = (read or sys.stdin.readline)()
        if not line:
            return None
        answer = line.strip().lower()
        if answer in ("", "n", "no"):
            return False
        if answer in ("y", "yes"):
            if has_c_compiler():
                return True
            print("Still no C compiler (looked for cc, gcc and clang).", file=sys.stderr)


_RUST_NEEDS_AN_ANSWER = (
    "hypergumbo: error: there is no terminal to ask whether to set up Rust without a C "
    "compiler. Install one first, or leave Rust out{how}."
)


def cmd_install_backend(args: argparse.Namespace) -> int:
    """Install one or more type-checker backends (``backend_install``)."""
    from ..backend_install import (
        SIZES_MB, CannotInstall, InstallFailed, install_backend,
    )
    from ..backend_presence import is_backend_installed
    from ..install_steps import steps_by_hand

    names = list(dict.fromkeys(args.backends))
    if args.check:
        states = {name: is_backend_installed(name) for name in names}
        for name, here in states.items():
            print(f"{name}: " + ("\u2713 installed" if here else "\u2717 not installed"))
        return 0 if all(states.values()) else 1
    if "rust-analyzer" in names:
        go_on = _rust_may_be_set_up()
        if go_on is None:
            print(_RUST_NEEDS_AN_ANSWER.format(how=""), file=sys.stderr)
            return 2
        if not go_on:
            names.remove("rust-analyzer")
            print("rust-analyzer: skipped")

    def say(line: str) -> None:
        if not args.quiet:
            print(f"  {line}")

    exit_code = 0
    for name in names:
        if is_backend_installed(name):
            print(f"{name}: already installed")
            continue
        download, disk = SIZES_MB[name]
        say(f"{name} can download up to about {download} MB and use {disk} MB of disk.")
        try:
            install_backend(name, say)
        except InstallFailed as exc:
            print(f"hypergumbo: error: {name}: {exc}", file=sys.stderr)
            exit_code = 1
        except CannotInstall as exc:
            print(f"hypergumbo: error: {name}: {exc}\n\n{steps_by_hand(name)}", file=sys.stderr)
            exit_code = 1
        else:
            print(f"{name}: installed. {_BACKEND_LANGUAGES[name]} {_backend_from_now_on(name)}")
    return exit_code


def _backend_from_now_on(name: str) -> str:
    """What installing ``name`` changes about later runs."""
    if name in ("rust-analyzer", "scip-java"):
        return "repositories will be analysed with it once you say yes: it runs their code."
    return "will be analysed with it from now on."


def cmd_uninstall_rust_analyzer(args: argparse.Namespace) -> int:
    """Uninstall rust-analyzer via rustup (WI-dotud)."""
    from ..rust_analyzer_install import uninstall_rust_analyzer

    success = uninstall_rust_analyzer(quiet=args.quiet)
    return 0 if success else 1
