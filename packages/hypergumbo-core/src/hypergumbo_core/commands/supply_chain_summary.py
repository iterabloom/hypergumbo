# SPDX-License-Identifier: AGPL-3.0-or-later
"""The supply-chain part of a survey: each symbol's tier and the summary block.

``_classify_symbols`` stamps the tier on every symbol, except one that keeps
the tier a linker gave it (an npm package at tier 3),
``_make_ecosystem_classifier`` names the ecosystem of an external module, and
``_compute_supply_chain_summary`` builds ``supply_chain_summary``, including the
derived-artifact files discovery skipped (``_find_derived_skipped``).
"""
import os
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from ..analyze.base import is_exported_from_modifiers
from ..ir import Symbol
from ..limits import Limits
from ..supply_chain import (
    DERIVED_PATH_PATTERNS,
    FileClassification,
    classify_file,
    collect_in_tree_packages,
    declaration_ecosystem,
    vendored_analysed_summary,
)


# Symbol kinds that are dependency declarations. Their kind axis is
# AXIS_PENDING (Cluster G — build/config-shape; audit-findings 0006); the set
# is forward-compatible because none of its values is scheduled for
# fold/rename.
_DEPENDENCY_KINDS = frozenset({"dependency"})


def _classify_symbols(
    symbols: list[Symbol],
    repo_root: Path,
    package_roots: set[Path],
    limits: "Limits | None" = None,
) -> None:
    """Apply supply chain classification to symbols in-place.

    Classifies each symbol's file path and updates supply_chain_tier
    and supply_chain_reason fields.  The classification is computed once
    per PATH and shared by every symbol in that file (WI-fojot): it reads
    the whole file, so per-symbol calls would re-read a file once per
    symbol.  Symbols that already have a tier
    set by a linker (e.g. npm_package with tier=3) are not reclassified
    — the linker's tier takes precedence.

    A dependency declaration (from Cargo.toml, package.json, ...) stands for
    the package it names (ADR-0041 §1). When an in-tree manifest of the same
    ecosystem publishes that name (``supply_chain.collect_in_tree_packages``:
    pyproject, npm, Composer, Cargo, Maven), the declaration carries the tier
    that manifest classifies to, so a declaration and the package node it
    names carry one tier (INV-kutub); otherwise it is tier 3 (EXTERNAL_DEP).
    ``sketch._run_analysis``'s fallback (no map) calls this too, so the two
    producers cannot disagree.

    When ``limits`` is supplied, ``classify_file`` failures (the
    default-fallback "outside repo" classification, or any uncaught
    ValueError from ``Path.relative_to``) are recorded into
    ``limits.supply_chain.classification_failures`` via
    ``Limits.add_classification_failure`` (INV-virik).
    """
    seen_failures: set[str] = set()
    classification_by_path: dict[str, FileClassification] = {}

    def _path_classification(rel_path: str) -> FileClassification:
        classification = classification_by_path.get(rel_path)
        if classification is None:
            classification = classify_file(
                repo_root / rel_path, repo_root, package_roots,
            )
            classification_by_path[rel_path] = classification
        return classification

    # The in-tree packages a dependency declaration may name (INV-kutub,
    # ADR-0041 §1). Empty on a repo with no such manifest -> every declaration is
    # tier 3.
    in_tree = collect_in_tree_packages(repo_root)
    for symbol in symbols:
        # supply_chain_tier names supply-chain DISTANCE only (INV-bonup,
        # ADR-0041 §1). Skip symbols already deliberately classified, and give
        # a synthetic protocol stand-in (a truthy `protocol_origin` field — the
        # canonical ADR-0031 "not a real host-file callable" signal) only its
        # file's distance (below). Keying on that marker rather than on a
        # borrowed tier keeps mechanism out of the distance axis.
        #
        # A protocol stand-in at tier 1 takes its FILE'S DISTANCE (WI-zuzud).
        # Skipping stand-ins would assign them no distance at all, so a
        # stand-in would keep tier 1 even in a minified bundle the tier filter
        # removes around it. And some linkers pass a DESCRIPTIVE reason
        # ("message dispatch handler", "synthetic IPC bridge node";
        # crypto_flow passes tier=1 outright), which marks the node classified
        # (WI-lidig) without anyone having measured a distance. Distance is a
        # property of the path, so the path decides, and the linker's reason is kept with the path's beside
        # it. A linker that stamps a real tier other than 1 (js_module's npm
        # packages at 3) knows something the path does not, and keeps it. Only
        # the tier and reason change: the per-file flags (is_test_file and the
        # rest) describe a file's own symbols, and nothing has reviewed what
        # they would change on a stand-in. A stand-in with no path has no
        # distance to take.
        if symbol.protocol_origin:
            if symbol.path and symbol.supply_chain_tier == 1:
                classification = _path_classification(symbol.path)
                symbol.supply_chain_tier = classification.tier.value
                reason = symbol.supply_chain_reason
                if not reason:
                    symbol.supply_chain_reason = classification.reason
                elif classification.reason not in reason:
                    symbol.supply_chain_reason = f"{reason}; {classification.reason}"
                symbol.supply_chain_classified = True
            continue
        # "Already classified" is an explicit flag (WI-lidig), not inferred
        # from the default tier 1 with an empty (free-text) reason.
        if symbol.supply_chain_classified:
            continue
        symbol.supply_chain_classified = True
        # A dependency declaration takes the tier of the package it names:
        # an in-tree package's manifest classification, else tier 3.
        if symbol.kind in _DEPENDENCY_KINDS:
            manifests = in_tree.manifests_named_by(
                symbol.path, symbol.name or "", symbol.qualified_name,
            )
            if manifests:
                # Two in-tree manifests can publish one name (a package and a
                # vendored copy of it): the nearest, then the first by path.
                tier, manifest = min(
                    (_path_classification(m).tier.value, m) for m in manifests
                )
                symbol.supply_chain_tier = tier
                symbol.supply_chain_reason = (
                    f"declares in-tree package {symbol.name} ({manifest})"
                )
            else:
                symbol.supply_chain_tier = 3
                symbol.supply_chain_reason = "dependency declaration (external)"
                # A manifest declaration is the most direct evidence of the
                # declaration relationship, and it names what it is fetched
                # from (INV-fuhin). Without the stamps supply_chain_summary
                # would count every declaration under ``unknown`` for both
                # keys. An in-tree sibling (above) is not
                # an external dependency and gets neither.
                symbol.meta = {
                    **(symbol.meta or {}),
                    "directness": "direct",
                    "ecosystem": declaration_ecosystem(symbol.path, symbol.name or ""),
                }
            continue
        # classify_file is a function of the PATH (it stats and reads the
        # whole file), so it runs once per path, not once per symbol — a file
        # with N symbols is read once, not N times (WI-fojot).
        classification = _path_classification(symbol.path)
        symbol.supply_chain_tier = classification.tier.value
        symbol.supply_chain_reason = classification.reason
        symbol.is_test_file = classification.is_test
        symbol.is_example_file = classification.is_example
        symbol.is_config_file = classification.is_config
        symbol.is_generated_file = classification.is_generated
        # Fold in modifier-derived export signal (WI-zimum). The analyzer
        # may have already set Symbol.is_exported at extraction time
        # (Python ``__all__``; the TS/JS ``export`` keyword); this step additionally picks up modifier-
        # based signals for Go ("exported"), Rust ("pub"/"pub(...)"),
        # and languages that emit "public" via visibility_from_modifiers.
        # An export modifier is a positive signal and fills the field; its
        # ABSENCE is not (INV-kubup). Resolving every unobserved record to
        # False would read downstream as "measured, not public API" for the
        # many analyzers that have no rule.
        if is_exported_from_modifiers(symbol.modifiers):
            symbol.is_exported = True
        # A fall-through to the "outside repo" default-bucket classification
        # means the path didn't match ANY tier policy. Record it as a
        # classification failure so consumers can see the gap in the
        # limits.supply_chain.classification_failures list (INV-virik).
        if limits is not None and "outside repo" in classification.reason:
            if symbol.path not in seen_failures:
                seen_failures.add(symbol.path)
                limits.add_classification_failure(
                    path=symbol.path,
                    reason=classification.reason,
                )


def _make_ecosystem_classifier() -> Callable[[str, str], Optional[str]]:
    """Build the ADR-0041 §3 ecosystem classifier for boundary nodes.

    Returns a callable ``(language, module) -> 'stdlib' | 'third_party' | None``
    backed by the single-source language stdlib catalog
    (``io_boundary.load_catalog`` / ``IoBoundaryCatalog.is_stdlib_module`` — the
    same catalog the io-boundary closed-world gates consume, per ADR-0041 §3's
    single-source constraint). Returns ``None`` when the language has no
    enumerated stdlib, so an unmatched module is never mislabelled
    ``third_party`` on a language whose stdlib set we don't know. Catalogs are
    loaded lazily and cached per language.

    The predicate itself is :func:`io_boundary.module_ecosystem` (WI-pogar):
    ``verify_claims`` asks the same question of raw edges, and one home keeps
    the node stamp and the verdict's "untraced dependency" wording from
    disagreeing about a module.
    """
    from ..io_boundary import load_catalog, module_ecosystem
    cache: Dict[str, Any] = {}

    def classify(language: str, module: str) -> Optional[str]:
        if language not in cache:
            cache[language] = load_catalog(language)
        return module_ecosystem(cache[language], module)

    return classify


# Directory names matching DERIVED_PATH_PATTERNS (supply_chain.py). These are
# build/cache artifact dirs that discovery gitignore-excludes BEFORE the tier-4
# derived classifier runs, so they never surface in derived_skipped without the
# dedicated scan below (WI-jafoz). Kept in sync with the directory-name half of
# each DERIVED_PATH_PATTERNS entry. Generated output recognised by its tool
# (``dist``/``build``/``out``/``target`` ...) is found by content instead.
_DERIVED_DIR_NAMES = frozenset(
    {
        ".next",
        ".nuxt",
        ".output",
        ".svelte-kit",
        ".build",
        "__pycache__",
    }
)


def _find_derived_skipped(repo_root: Path) -> list[str]:
    """Enumerate files under derived-artifact directories present on disk but
    excluded from analysis.

    ``discovery`` prunes caches such as ``__pycache__`` by name
    (``DEFAULT_EXCLUDES``) and installed dependencies and tool-written build
    output (node_modules, dist, build) by content (``match_content_rule``)
    *before* the tier-4 derived classifier (``supply_chain.classify_file``), so derived dirs are
    skipped silently and, without this scan, ``derived_skipped`` would read
    ``{files: 0, paths: []}`` even when the repo plainly contains them
    (WI-jafoz). This scan gives an honest "what did we ignore" accounting: it walks the tree directly, matching the
    same ``DERIVED_PATH_PATTERNS`` the classifier uses, while pruning the
    dependency/VCS excludes so we neither descend into huge dep trees nor
    misattribute a dependency's *own* build output as the project's.

    Generated output recognised by its tool (discovery's build-output
    content rules -- ``target/`` beside ``Cargo.toml``, ...) is a derived root
    too, found by the same ``match_content_rule`` that pruned it.

    Returns sorted repo-relative POSIX paths of every file beneath a derived
    directory.
    """
    import re

    from ..discovery import manifest_walk_skip, match_content_rule

    derived_res = [re.compile(p) for p in DERIVED_PATH_PATTERNS]
    # Prune dep/VCS/cache dirs (so we don't walk or misattribute them) but keep
    # the derived dirs themselves so the walk can reach and record them.
    # Dependency directories (``node_modules``/``vendor`` by name, installed
    # dependency source and content-conditioned build output by content) are
    # pruned too: their build output is a dependency's, not the project's.
    prune = {d for d in manifest_walk_skip() if d not in _DERIVED_DIR_NAMES}
    skipped: list[str] = []
    for dirpath, dirnames, _filenames in os.walk(repo_root):
        rel = os.path.relpath(dirpath, repo_root)
        rel_norm = "" if rel == "." else rel.replace(os.sep, "/") + "/"
        rule = match_content_rule(Path(dirpath)) if rel_norm else None
        is_output = rule is not None and not rule.is_installed_dep
        if is_output or (rel_norm and any(r.search(rel_norm) for r in derived_res)):
            # Derived root: record every file beneath it, then stop the outer
            # walk from descending (the nested walk already covered it).
            for sub_dp, _sub_dn, sub_files in os.walk(dirpath):
                sub_rel = os.path.relpath(sub_dp, repo_root).replace(os.sep, "/")
                skipped.extend(sub_rel + "/" + f for f in sub_files)
            dirnames[:] = []
            continue
        dirnames[:] = [
            d for d in dirnames
            if d not in prune and not _is_installed_dir(Path(dirpath) / d)
        ]
    return sorted(skipped)


def _is_installed_dir(path: Path) -> bool:
    """Installed dependency source (a content rule with packages). Its own
    build output is a dependency's, so the derived scan never enters it."""
    from ..discovery import match_content_rule

    rule = match_content_rule(path)
    return rule is not None and rule.is_installed_dep


def _compute_supply_chain_summary(
    symbols: list[Symbol],
    derived_paths: list[str],
    installed_deps_skipped: Optional[Dict[str, Any]] = None,
    generated_output_skipped: Optional[Dict[str, Any]] = None,
    vcs_ignored_skipped: Optional[Dict[str, Any]] = None,
    declared_test_inputs: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Compute supply chain summary from classified symbols.

    Returns a dict with counts per tier plus the four exclusion-disclosure
    buckets and ``vendored_analysed`` (ADR-0004 point 3a: tier-3 vendored
    directories analysed but not summarised, WI-pasan):
    ``derived_skipped``, ``installed_deps_skipped`` (ADR-0004
    §"Installed dependency source" -- ``discovery.installed_deps_summary``'s
    ``{dirs, packages, entries}``, empty when nothing was skipped),
    ``generated_output_skipped`` (point 7 --
    ``discovery.generated_output_summary``'s ``{dirs, entries}``) and
    ``vcs_ignored_skipped`` (point 9 -- ``discovery.vcs_ignored_summary``'s
    ``{paths, entries}``). ``declared_test_inputs`` (point 10 --
    ``declared_test_inputs.declared_summary``'s ``{config, setting, dirs,
    files}``) is present only when the repository has a ``.hypergumbo.toml``:
    absent means no config, ``dirs: []`` a config that declares none. Tier-3
    (external_dep) carries two sub-buckets counting its symbols by ``meta``
    provenance stamps: ``ecosystem`` (ADR-0041 §3: stdlib / third_party / unknown)
    and ``directness`` (ADR-0041 §2: direct / transitive / undeclared / unknown).
    """
    # Count unique files and symbols per tier
    tier_files: Dict[int, set[str]] = {1: set(), 2: set(), 3: set(), 4: set()}
    tier_symbols: Dict[int, int] = {1: 0, 2: 0, 3: 0, 4: 0}
    # ADR-0041 §3: sub-bucket tier-3 externals by ecosystem provenance class.
    ecosystem_counts: Dict[str, int] = {}
    # ADR-0041 §2 (WI-bojok): mirror that sub-bucket for the `directness` meta key
    # (direct / transitive / undeclared) so the otherwise write-only stamp gets a
    # report-only reader. Tier-3 nodes outside the manifest-backed languages carry
    # no directness key → "unknown", exactly as ecosystem does.
    directness_counts: Dict[str, int] = {}

    for symbol in symbols:
        tier = symbol.supply_chain_tier
        # The per-tier `files` count is the number of distinct kind=='file'
        # node paths for that tier (WI-mutuv). Counting paths from *all* tier
        # nodes would double-count function paths and, worse, fold in
        # external_symbol nodes whose path is the ``<external>`` sentinel —
        # phantom "files" that no file node backs. `symbols` still counts every
        # node of the tier.
        if symbol.kind == "file":
            tier_files[tier].add(symbol.path)
        tier_symbols[tier] += 1
        if tier == 3:
            eco = (symbol.meta or {}).get("ecosystem") or "unknown"
            ecosystem_counts[eco] = ecosystem_counts.get(eco, 0) + 1
            direct = (symbol.meta or {}).get("directness") or "unknown"
            directness_counts[direct] = directness_counts.get(direct, 0) + 1

    tier_names = {1: "first_party", 2: "internal_dep", 3: "external_dep"}

    summary: Dict[str, Any] = {}
    for tier, name in tier_names.items():
        summary[name] = {
            "files": len(tier_files[tier]),
            "symbols": tier_symbols[tier],
        }
    # Attach the ecosystem breakdown to the external_dep tier (sorted for
    # deterministic output).
    summary["external_dep"]["ecosystem"] = dict(sorted(ecosystem_counts.items()))
    summary["external_dep"]["directness"] = dict(sorted(directness_counts.items()))

    # Cap derived_skipped paths at 10
    summary["derived_skipped"] = {
        "files": len(tier_files[4]) + len(derived_paths),
        "paths": derived_paths[:10],
    }
    summary["installed_deps_skipped"] = installed_deps_skipped or {
        "dirs": 0, "packages": 0, "entries": [],
    }
    summary["generated_output_skipped"] = generated_output_skipped or {
        "dirs": 0, "entries": [],
    }
    summary["vcs_ignored_skipped"] = vcs_ignored_skipped or {
        "paths": 0, "entries": [],
    }
    if declared_test_inputs is not None:
        summary["declared_test_inputs"] = declared_test_inputs
    # ADR-0004 point 3a (WI-pasan): committed vendored code was analysed but
    # left out of the summaries, so say which directories.
    summary["vendored_analysed"] = vendored_analysed_summary(symbols)

    return summary
