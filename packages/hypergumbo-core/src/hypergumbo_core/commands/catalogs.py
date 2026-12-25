# SPDX-License-Identifier: AGPL-3.0-or-later
"""The commands that show or set up what an analysis reads: passes, catalogues, config.

``catalog`` (the analysis passes), ``catalog-inventory`` (the catalogue files),
``init-catalogs`` (scaffold the user channels), ``trust-catalogues`` (opt in to a
repository's own catalogue data) and ``config`` (the shipped data for a language).
"""
import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .. import __version__
from ..catalog import get_default_catalog, is_available, suggest_passes_for_languages
from ..catalogue_home import materialize_catalogue_home, user_catalogue_home
from ..catalogue_inventory import build_inventory
from ..framework_patterns import get_frameworks_dir
from ..profile import detect_profile
from ..repo_tier_offer import maybe_offer_repo_tier_examples
from ..schema import READ_VIEW_SCHEMA_VERSION
from .output import _print_output_summary, add_schema_envelope


def _is_large_directory(path: Path, max_entries: int = 200) -> bool:
    """Check if a directory has too many entries for quick scanning.

    Returns True if the directory has more than max_entries immediate children
    (files + directories). This is a heuristic to avoid scanning $HOME or
    other very large directories.
    """
    try:
        count = 0
        for _ in path.iterdir():
            count += 1
            if count > max_entries:
                return True
        return False
    except (PermissionError, OSError):  # pragma: no cover
        return True  # Treat permission errors as "large" to skip scanning


def cmd_catalog(args: argparse.Namespace) -> int:
    """Display available passes and framework patterns.

    Shows:
    1. Suggested passes based on current repo (if any source files found)
    2. All available passes (core and extra)
    3. Available framework YAML patterns (v1.1.x)
    4. A note that packs are deprecated (use --frameworks)
    """
    catalog = get_default_catalog()
    cwd = Path.cwd()
    fmt = getattr(args, "format", "text")

    # Check if this is a very large directory (e.g., $HOME) to avoid slow scans
    detected_languages: set[str] = set()
    large_dir = _is_large_directory(cwd)
    if large_dir:
        if fmt != "json":
            print("Note: Large directory detected - skipping language suggestions.")
            print("      Run from a specific project directory for suggestions.")
            print()
    else:
        # Detect repo profile using existing language detection, without a LOC
        # count - catalog is just for quick hints, not accurate analysis
        profile = detect_profile(cwd)
        detected_languages = set(profile.languages.keys())

    # Show suggested passes based on detected languages
    suggested = suggest_passes_for_languages(detected_languages)

    if fmt == "json":
        frameworks_dir = get_frameworks_dir()
        framework_patterns = (
            [
                {"name": f.stem, "path": str(f)}
                for f in sorted(frameworks_dir.glob("*.yaml"))
            ]
            if frameworks_dir.exists()
            else []
        )
        print(json.dumps(add_schema_envelope(
            {
                "passes": [
                    {
                        "id": p.id,
                        "availability": p.availability,
                        "description": p.description,
                        "available": is_available(p),
                    }
                    for p in catalog.passes
                ],
                "framework_patterns": framework_patterns,
                "suggested": [p.id for p in suggested],
                "large_directory": large_dir,
            },
            view="catalog", schema_version=READ_VIEW_SCHEMA_VERSION,
        ), indent=2))
        return 0

    if suggested:
        print("Suggested for current repo:")
        for p in suggested:
            avail = is_available(p)
            status = "" if avail else " [not installed]"
            print(f"  - {p.id}: {p.description}{status}")
        print()

    # Show all passes
    print("Available Passes:")
    for p in catalog.passes:
        avail = is_available(p)
        status = "" if avail else " [not installed]"
        if p.availability == "core":
            print(f"  - {p.id} (core): {p.description}{status}")
        else:
            print(f"  - {p.id} (extra): {p.description}{status}")

    # Show available framework YAML patterns (v1.1.x)
    print()
    print("Available Framework Patterns (v1.1.x):")
    print("  Use --frameworks to specify which patterns to apply.")
    frameworks_dir = get_frameworks_dir()
    if frameworks_dir.exists():
        yaml_files = sorted(frameworks_dir.glob("*.yaml"))
        for yaml_file in yaml_files:
            name = yaml_file.stem
            print(f"  - {name}")
    else:  # pragma: no cover - frameworks dir always exists in installed package
        print("  (No framework patterns found)")

    # Tell the reader packs are deprecated.
    print()
    print("Note: Packs are deprecated. Use --frameworks instead for semantic")
    print("      detection of routes, controllers, tasks, etc.")

    # Output summary (always at the end)
    _print_output_summary("catalog", stdout_output=True)
    return 0


def cmd_trust_catalogues(args: argparse.Namespace) -> int:
    """Record, revoke, or show the per-repository in-repo catalogue grant.

    ADR-0061 ruling 4: catalogue data inside the analysed repository (the
    catalogue keys of its ``.hypergumbo.toml``) loads only when the operator
    opts in. This is the per-repository opt-in, keyed by the resolved path and
    kept under ``$XDG_STATE_HOME`` like backend trust; ``--in-repo-catalogues``
    is the per-run one. A refusal is recorded too, so the run stops asking.
    """
    from ..in_repo_catalogues import (
        grant_store_root,
        read_in_repo_decision,
        record_in_repo_decision,
    )

    repo_root = Path(args.path).resolve()
    if args.show:
        decision = read_in_repo_decision(repo_root)
        state = {None: "no decision recorded", True: "GRANTED",
                 False: "DECLINED"}[decision]
        print(f"in-repo catalogues: {state} for {repo_root}")
        return 0
    granted = not args.revoke
    record_in_repo_decision(repo_root, granted)
    verb = "Granted" if granted else "Declined"
    print(f"{verb} in-repo catalogue data for {repo_root}")
    print(f"  recorded in {grant_store_root()}")
    if granted:
        print(
            "  Its .hypergumbo.toml catalogue keys now load on every run; each "
            "file is reported in the verdict with its git state.",
        )
    return 0


def _maybe_offer_repo_tier_examples(args: argparse.Namespace) -> None:
    """ADR-0047 ruling 9's offer, wrapped so it can never break a run.

    Made by ``init-catalogs`` (text output), and by no other command
    (WI-kipid): a prompt raised after any other subcommand would end a long
    analysis with a question unrelated to it. An offer is a courtesy. A courtesy that raises out of ``main`` and turns a
    successful analysis into a traceback is strictly worse than no offer, so
    every failure here is swallowed — the user simply is not asked, which is
    never wrong. The command's ``path``, when
    it took one, is handed over so the offer is not made while the analysed
    repository overlaps the destination (INV-kuroj).
    """
    path = getattr(args, "path", None)
    try:
        maybe_offer_repo_tier_examples(
            analysed=Path(path) if isinstance(path, str) else None)
    except Exception:  # pragma: no cover - defensive; see docstring
        pass


def cmd_catalog_inventory(args: argparse.Namespace) -> int:
    """What THIS installation knows, for the person using it (WI-vafit).

    Deliberately not ``scripts/yaml-catalog-index``. That view asks whether the
    registry is in sync with the tree, and it ships to nobody: ``scripts/`` is
    not in the wheel. This one answers the four questions a user actually has —
    what is loaded, what may I extend and where, does my language have a
    catalogue and is it finished, and why should I care.
    """
    if getattr(args, "guide", False):
        # The page ``docs/CATALOGUES.md`` is generated from, rendered from the
        # installed package: the help of several commands points here, and a
        # ``pip install`` carries no ``docs/``.
        from ..catalogues_doc import render_catalogues_markdown
        from ..security_help import for_reader

        print(for_reader(render_catalogues_markdown()))
        return 0

    inv = build_inventory(__version__)

    if getattr(args, "format", "text") == "json":
        print(json.dumps({
            "version": inv.version,
            "home": str(inv.home),
            "families": [{
                "directory": f.directory, "purpose": f.purpose, "adr": f.adr,
                "files": f.files, "extensible": f.extensible,
                "channel": f.channel,
                "channel_path": str(f.channel_path) if f.channel_path else None,
                "channel_scope": f.channel_scope,
                "channel_gated": f.channel_gated,
                "no_channel_reason": f.no_channel_reason,
                "read_now": f.read_now, "your_files": f.your_files,
                "consequence": f.consequence,
            } for f in inv.families],
            "languages": [{
                "language": lang.language, "status": lang.status,
                "rows": lang.rows, "shipped_overlays": lang.shipped_overlays,
                "unvouched_rows": lang.unvouched_rows,
            } for lang in inv.languages],
        }, indent=2))
        return 0

    print(f"hypergumbo {inv.version} — catalogue inventory")
    print(f"Your catalogue home: {inv.home}")
    print()
    print("FAMILIES — what this installation carries")
    print(f"  {'family':<24}{'files':>6}  {'yours':>5}  extend")
    for f in inv.families:
        if not f.extensible:
            extend = "no"
        elif f.read_now:
            extend = f"yes -> {f.channel}/"
        else:
            extend = f"declared ({f.channel}/) — NOT read yet"
        yours = str(f.your_files) if f.extensible else "-"
        print(f"  {f.directory:<24}{f.files:>6}  {yours:>5}  {extend}")
    print()
    print("WHY EACH ONE MATTERS")
    for f in inv.families:
        print(f"  {f.directory}")
        print(f"    {f.consequence}")
        if f.channel_scope:
            print(f"    Your rows apply to the '{f.channel_scope}' section only.")
        if f.channel_gated:
            print(f"    A user entry here rides {f.channel_gated}.")
        if f.no_channel_reason:
            print(f"    Not extensible: {f.no_channel_reason}")
    print()
    print("LANGUAGES — I/O primitive catalogues in this installation")
    print(f"  {'language':<14}{'rows':>6}{'unvouched':>11}  status")
    for lang in inv.languages:
        print(f"  {lang.language:<14}{lang.rows:>6}{lang.unvouched_rows:>11}  "
              f"{lang.status}")
    print()
    print("'unvouched' rows come from community overlays hypergumbo ships and "
          "does not")
    print("vouch for: they can ADD a finding but never license an all-clear. "
          "A status of")
    print("'in_progress' means that language's stdlib surface is not fully "
          "enumerated,")
    print("so a clean result there is weaker evidence than a clean result "
          "elsewhere.")
    return 0


def cmd_init_catalogs(args: argparse.Namespace) -> int:
    """ADR-0047 ruling 4 — materialize the user's catalogue home, on request.

    THIS IS THE ONLY PLACE HYPERGUMBO WRITES INTO A CONFIG DIRECTORY, and it
    runs only because someone typed the subcommand. Analysis never calls it:
    the shipped overlays load from the wheel, so materialization buys the
    ability to EDIT them and nothing else.
    """
    home = Path(args.home) if getattr(args, "home", None) else user_catalogue_home()
    result = materialize_catalogue_home(home, version=__version__)

    if getattr(args, "format", "text") == "json":
        print(json.dumps({
            "home": str(result.home),
            "created_dirs": [str(p) for p in result.created_dirs],
            "seeded": [str(p) for p in result.seeded],
            "skipped": [str(p) for p in result.skipped],
            "readme": str(result.readme),
            "seeded_from": __version__,
        }, indent=2))
        return 0

    print(f"Catalogue home: {result.home}")
    if result.created_dirs:
        print(f"  created {len(result.created_dirs)} director"
              f"{'y' if len(result.created_dirs) == 1 else 'ies'}")
    for path in result.seeded:
        print(f"  seeded  {path.relative_to(result.home)}")
    for path in result.skipped:
        print(f"  kept    {path.relative_to(result.home)} (already present)")
    if not result.seeded and not result.created_dirs:
        print("  nothing to do — already materialized")
    print()
    print("These are DELTAS, not a copy: the base catalogues stay inside "
          "hypergumbo")
    print("and keep updating with it. Community rows remain rows hypergumbo "
          "does not")
    print(f"vouch for. See {result.readme.name} in that directory.")
    # ADR-0047 ruling 9: the developer-audience offer of repo-tier overlay
    # EXAMPLES belongs to the one command about overlay files, after its own
    # output. Text output only: input() writes its prompt to stdout, which
    # would corrupt --format json (WI-kipid).
    _maybe_offer_repo_tier_examples(args)
    return 0


def cmd_config(args: argparse.Namespace) -> int:
    """Show per-language configuration (dataflow patterns, IO primitives, etc.).

    Walks YAML config directories within the hypergumbo-core package and
    merges all config sections for the requested language into a single
    document.  Each section is loaded from a ``<lang>.yaml`` file in the
    corresponding config directory; missing files produce ``null`` for
    that section. A last section, ``security_analysis``, is computed and
    not read from a file: the I/O catalogue's status, the taint method
    (value walk, call path only, or none) and the shipped taint rows.

    WI-siran: discoverability for per-language config.
    """
    import yaml as _yaml

    from ..catalog import all_known_languages

    lang = args.language.lower()
    fmt = args.format

    # `config <X>` reads per-language config, so X must be a known LANGUAGE —
    # not a framework/linker name or a typo (INV-gufod). Accepting any string
    # would silently return all-null sections with only a stderr warning
    # (exit 0), indistinguishable to a script from a real empty config.
    # A real language that simply has no config yaml is still valid (it hits
    # the `not found_any` warning below at exit 0); only non-languages error.
    known_languages = all_known_languages()
    if lang not in known_languages:
        import difflib
        close = difflib.get_close_matches(lang, sorted(known_languages), n=3, cutoff=0.5)
        print(
            f"hypergumbo config: error: '{args.language}' is not a known language.",
            file=sys.stderr,
        )
        if close:
            print(f"  Did you mean: {', '.join(close)}?", file=sys.stderr)
        return 2

    # Locate config directories relative to this package
    pkg_root = Path(__file__).parent.parent
    config_dirs = {
        "dataflow_patterns": pkg_root / "dataflow_patterns",
        "io_primitives": pkg_root / "io_primitives",
        "function_summaries": pkg_root / "function_summaries",
    }

    merged: dict[str, Any] = {}
    found_any = False

    for section_name, config_dir in config_dirs.items():
        yaml_path = config_dir / f"{lang}.yaml"
        if yaml_path.exists():
            try:
                content = _yaml.safe_load(yaml_path.read_text())
                merged[section_name] = content
                found_any = True
            except Exception:
                merged[section_name] = None
        else:
            merged[section_name] = None

    if not found_any:
        print(
            f"Warning: no configuration found for language '{lang}'",
            file=sys.stderr,
        )

    # What security analysis runs for the language: not a YAML file of its
    # own, but the question the three sections above leave open.
    from ..security_show import language_security_facts, language_security_text

    security_facts = language_security_facts(lang)
    merged["security_analysis"] = security_facts

    if fmt == "json":
        print(json.dumps(
            add_schema_envelope(merged, view="config", schema_version=READ_VIEW_SCHEMA_VERSION),
            indent=2, default=str,
        ))
    elif fmt == "yaml":
        print(_yaml.dump(merged, default_flow_style=False, sort_keys=False))
    else:
        # text format: pretty-printed summary
        print(f"Configuration for: {lang}")
        print("=" * 40)
        for section_name, content in merged.items():
            if section_name == "security_analysis":
                print(f"\n{section_name}:")
                for line in language_security_text(security_facts):
                    print(line)
            elif content is None:
                print(f"\n{section_name}: (not configured)")
            else:
                print(f"\n{section_name}:")
                if isinstance(content, dict):
                    for key in content:
                        if key == "language":
                            continue
                        val = content[key]
                        if isinstance(val, list):
                            print(f"  {key}: {len(val)} rule(s)")
                        else:
                            print(f"  {key}: {val}")  # pragma: no cover
                else:
                    print(f"  ({type(content).__name__})")  # pragma: no cover

    return 0
