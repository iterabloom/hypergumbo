# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a taint verdict of ``verify-claims`` can and cannot see.

``_build_ddg_for_verify_claims`` builds the data-dependence graph the taint walk
runs on. The rest answers which languages the run covers: a language with no
catalogue, one whose analyzer emitted no call edges, a sink zone with no sinks.
``_taint_blind_reason`` turns the first two into the reason a would-be
``confirmed`` is reported as ``inconclusive``; ``_sink_zone_gaps`` returns the
third, per source label and zone, for the verdict layer to apply.
"""
from collections.abc import Set as AbstractSet
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence, TYPE_CHECKING

from ..rust_analyzer_install import is_rust_analyzer_available
from ..supplied_index import supplied_backends

if TYPE_CHECKING:  # pragma: no cover - typing only
    from ..cfg import DdgEdge, DefinitionExposure
    from ..ddg_build import ReturnStatement


def _higher_fidelity_backends_available(
    languages: set[str],
    repo_root: "Path | None" = None,
) -> dict[str, str]:
    """Rust, when present here and rust-analyzer is INSTALLED; no other backend is asked.

    Without this, a rust repository analysed with rust-analyzer installed but
    not enabled would produce a verdict indistinguishable from one on a machine
    where no such backend exists, and a reader would act differently on those
    two (WI-lagod). This
    is the "what could have run" half; ``analysis_fidelity`` is the "what ran"
    half, and ``compute_boundary_coverage`` subtracts the second from the first
    so a run that USED the backend is not told to enable it.

    Derived HERE rather than inside ``verify_claims`` on purpose: "is the binary
    on this machine" is a fact about the machine, and that module reasons about
    an edge set. Putting a ``shutil.which`` inside it would make a pure function
    of the graph depend on the host.

    ``repo_root`` reaches the probe, so a ``PATH`` entry inside the analysed
    repository cannot answer for rust-analyzer (both verify-claims paths
    pass it). A run that reads a rust-analyzer index given with
    ``--scip-index`` already has that evidence, so the program is not probed.
    """
    if "rust" not in languages or "rust_analyzer" in supplied_backends(repo_root):
        return {}
    if not is_rust_analyzer_available(repo_root=repo_root):
        return {}
    return {"rust": "rust-analyzer"}


def _build_ddg_for_verify_claims(
    repo_root: Path,
    candidate_languages: Optional[Sequence[str]] = None,
    analyzer_nodes: Optional[Sequence[dict[str, Any]]] = None,
) -> tuple[
    list["DdgEdge"],
    set[str],
    dict[str, dict[tuple[int, str], str]],
    dict[str, list[tuple[int, tuple[str, ...], tuple[str, ...]]]],
    set[str],
    dict[str, frozenset[str]],
    dict[str, list["ReturnStatement"]],
    dict[str, list[tuple[int, tuple[Optional[str], ...]]]],
    dict[str, tuple[str, ...]],
    dict[str, "DefinitionExposure"],
]:
    """Build aggregated DDG edges + symbol set + receiver hints for taint analysis.

    Thin adapter over :func:`hypergumbo_core.ddg_build.build_repo_ddg`; the
    walk/parse/solve pipeline itself lives there, because the command
    modules are scoped to arguments, orchestration and output. Kept as a named
    function so ``cmd_verify_claims`` reads as one call; the force-import of
    the def/use extractors it calls lives in ``dataflow_scope``.

    Why the force-imports: ``register_def_use_extractor`` and
    ``register_ddg_language`` fire on first import of the language module,
    and nothing else in the verify-claims path imports them. Without this,
    every language silently produces CFGs with empty defines/uses and
    therefore zero DDG edges, and an extractor is left with no production
    caller.

    ``candidate_languages`` is the set the caller cares about (normally the
    languages the taint catalog covers for this repo); it is intersected
    with the registry *after* the force-imports, since the registry is
    empty until they run. Passing None means "every registered language".

    The fourth element is per-statement ``defines``/``uses`` (ADR-0017 §3a,
    INV-sadah): the DDG edge set alone cannot say WHICH variable defined at a
    line inherited a tainted one, and when a line defines two the walk needs
    to know. The CFG already carries it.

    The seventh is each function's own return statements (INV-komoj),
    which both propagators read to follow a returned source into its callers.
    It is filled with or without DDG edges, so a repository whose functions
    define nothing still gets it on the structural arm.

    The tenth is each walked function's ``DefinitionExposure`` (WI-buzup): the
    definitions another name may reach, over which the §3a walk withholds a
    refutation instead of removing a flow.

    Returns ``([], set(), {}, {}, set(), {}, {}, {}, {}, {})`` if the def/use
    extractors cannot be registered (tree-sitter unavailable) — the caller
    falls back to the structural pass in that case.
    """
    from ..dataflow_scope import ensure_def_use_extractors_registered
    from ..ddg_build import (
        analyzer_symbol_index,
        build_repo_ddg,
        registered_ddg_languages,
    )

    # Registration is an import side effect, so a def/use module nobody imports
    # registers nothing and its language is skipped by build_repo_ddg, even
    # when the extractor itself is fully tested. The import list is a second home for a fact the filesystem
    # already holds; test_ddg_language_wiring.py fails when the two disagree, so
    # a new extractor cannot be added and silently left unimported. It lives in
    # ``dataflow_scope`` because the coverage table needs the same registries
    # populated at the same moment, and two force-import sites would be two
    # things to drift.
    if not ensure_def_use_extractors_registered():  # pragma: no cover - hard dep
        # Empty forfeit set, not a populated one: with no extractors there are
        # no DDG edges either, so no walk runs and there is nothing to forfeit.
        # The fail-closed default lives at the point of USE (a function absent
        # from the set only qualifies because it was checked and covered), not
        # here, where the whole analysis is absent rather than incomplete.
        return [], set(), {}, {}, set(), {}, {}, {}, {}, {}

    available = registered_ddg_languages()
    if candidate_languages is None:
        languages = tuple(sorted(available))
    else:
        languages = tuple(sorted(set(candidate_languages) & available))

    # WI-mufag: the survey's own callable symbols, so a callable the analyzer
    # names after its binding is walked under exactly that id.
    result = build_repo_ddg(
        repo_root, languages, analyzer_symbol_index(analyzer_nodes or []),
    )
    return (
        result.ddg_edges,
        result.ddg_symbols,
        result.hints_by_caller,
        result.stmt_defuse,
        result.forfeit_refutation,
        result.unaccounted_names,
        result.return_spans,
        result.stmt_targets,
        result.params,
        result.exposure,
    )


def _census_languages(
    nodes: list[dict[str, Any]], include_non_production: bool = False,
) -> set[str]:
    """Which languages this repo contains, as the TAINT arm counts them.

    ``_taint_blind_reason`` runs two checks that must agree about what
    "present" means: this census (over NODES) decides which languages are
    SUPPORTED, and ``compute_boundary_coverage`` then asks whether each of them
    produced call edges — over a PRODUCTION-SCOPED edge list. So the census is
    production-scoped too: unscoped, it would count a language present only as
    test fixtures while that language's edges are deliberately excluded, and
    the pair would read as analyzer blindness ("supported language(s) ... were
    analyzed but produced no call edges"). Sharing the predicate is not enough
    when the callers run it over different populations (INV-sarum, INV-motos).

    WHY PRODUCTION-SCOPED and not the other direction: ``SECURITY.md``'s scope
    statement (WI-kozos) declares that the audit covers the INSTALLED CLI, so a
    fixture is not part of what the claims describe. This matches the
    production-only flow filter in ``verify_claims`` (WI-bifob), and
    ``--include-non-production-sources`` widens BOTH so the two cannot
    disagree in either direction.

    SCOPED BY PRESENCE IN PRODUCTION SOURCE, NEVER BY HAVING PRODUCED EDGES.
    The narrower-looking version — keep only languages that emitted scoped call
    edges — is wrong in a way that is easy to miss and expensive: it also drops
    a language that IS production code and emits nothing, which is exactly the
    case (e.g. Kotlin, with most of its catalogued sinks unreachable) that this
    check exists to flag. That would turn the blindness signal (F69.A1) into a
    silent pass. Pinned by
    ``test_a_PRODUCTION_language_that_emits_nothing_STILL_blocks``.

    The classifier is IMPORTED, not re-derived — ``symbol_source_scope`` is the
    same predicate the flow filter and the edge scoping already run (L53: a
    second home for one fact drifts immediately).

    PRESENCE MEANS A SOURCE FILE, NOT A REFERENCE TARGET. A synthetic
    ``<external>`` node exists BECAUSE some file — possibly a fixture —
    referenced it, so counting it as evidence of presence would keep
    fixture-only languages in the census and invert its meaning.
    ``names_no_source_file`` is the shared predicate for that (also used by
    ``sketch._map_source_paths``).
    """
    from ..paths import names_no_source_file
    from ..verify_claims import SOURCE_SCOPE_PRODUCTION, symbol_source_scope

    languages: set[str] = set()
    for node in nodes:
        lang = node.get("language")
        if not lang or names_no_source_file(node.get("path")):
            continue
        if include_non_production:
            languages.add(lang)
            continue
        if symbol_source_scope(node.get("id", "")) == SOURCE_SCOPE_PRODUCTION:
            languages.add(lang)
    return languages


def _taint_census_edges(
    raw_edges: list[dict[str, Any]], include_non_production: bool,
) -> list[dict[str, Any]]:
    """The edges the taint blindness checks count: production-sourced ones
    unless ``include_non_production`` (INV-dabuf; see the comment in
    :func:`_taint_blind_reason`)."""
    from ..verify_claims import SOURCE_SCOPE_PRODUCTION, symbol_source_scope

    return [
        edge for edge in raw_edges
        if include_non_production
        or symbol_source_scope(edge.get("src", "")) == SOURCE_SCOPE_PRODUCTION
    ]


def _uncatalogued_code_languages(
    unsupported_taint_languages: list[str],
    census_edges: list[dict[str, Any]],
) -> list[str]:
    """Languages with no taint catalogue that make calls in ``census_edges``,
    sorted. The build-target linker's synthetic calls do not count (WI-mital)."""
    from ..verify_claims import is_synthetic_build_target_call

    languages_with_calls = {
        edge.get("src", "").split(":", 1)[0]
        for edge in census_edges
        if edge.get("type") == "calls" and ":" in edge.get("src", "")
        and not is_synthetic_build_target_call(edge)
    }
    return sorted(set(unsupported_taint_languages) & languages_with_calls)


def _sink_zone_gaps(
    claims: list[Any],
    taint_catalog: Any,
    present_languages: AbstractSet[str],
    flow_languages_by_label: Mapping[str, AbstractSet[str]],
) -> dict[tuple[str, str], Any]:
    """What each taint claim's sink zone cannot see, per language (INV-pivam).

    EVERY BUILT-IN ZONE is judged this way (WI-sojok): ADR-0060's and every
    I/O-derived one (``taint.builtin_sink_zones``). The no-catalogue gate asks
    whether a language has a taint catalogue at all, not whether it has a sink
    in THIS claim's zone, and any zone can be empty for a language whose
    catalogue is otherwise full: Go has no ``code_execution`` sink and no
    ``database`` sink, so without this check "untrusted input never reaches a
    database" would read ``confirmed`` on a Go repo calling ``db.Exec``. A zone
    a language can never have (``browser_storage`` outside JS) withholds too,
    as ``code_execution`` does: the tool cannot tell "no such sink exists" from "no row
    names it". A zone only a project catalogue declares is not judged: its
    sinks are where the project put them. A zone whose sinks for a language
    are all COMMUNITY rows is reported apart (``community_only_languages``)
    and withholds the same way (WI-mizog, ADR-0061 ruling 2).

    ``present_languages`` are the taint-supported languages with production
    source in the repo (the census that decides support), narrowed to the
    languages a flow of the claim can be in when its label is project-declared
    (WI-rusil). Presence is by source file, not by call edge: a JS file whose
    only injection is ``new Function(s)`` emits no call edge at all, which is
    the case this gate exists for. A language with no taint catalogue is the
    blindness gate's to report.
    """
    from ..taint import builtin_sink_zones, shipped_non_boundary_sink_zones
    from ..verify_claims import SinkZoneGap

    zones = shipped_non_boundary_sink_zones()
    judged = builtin_sink_zones()
    gaps: dict[tuple[str, str], Any] = {}
    for claim in claims:
        tf = claim.constraint_taint_flow
        if tf is None or tf.prohibited_sink_zone not in judged:
            continue
        key = (tf.source_taint, tf.prohibited_sink_zone)
        if key in gaps:
            continue
        present = set(present_languages)
        if tf.source_taint in flow_languages_by_label:
            present &= set(flow_languages_by_label[tf.source_taint])
        zone = tf.prohibited_sink_zone
        in_zone = {
            lang: [s for s in taint_catalog.sinks_for_language(lang) if s.zone == zone]
            for lang in present
        }
        uncovered = sorted(lang for lang, sinks in in_zone.items() if not sinks)
        # WI-mizog: a zone covered by community rows alone is not covered --
        # ADR-0061 ruling 2 lets them add findings, never clean a verdict.
        community_only = sorted(
            lang for lang, sinks in in_zone.items()
            if sinks and all(s.community for s in sinks)
        )
        unreached = tuple(sorted(
            (lang, shapes) for lang, shapes in zones.get(zone, {}).items()
            if lang in present and lang not in uncovered
        ))
        if uncovered or unreached or community_only:
            gaps[key] = SinkZoneGap(
                zone=zone, uncovered_languages=tuple(uncovered),
                unreached_shapes=unreached,
                community_only_languages=tuple(community_only),
            )
    return gaps


def _languages_a_flow_can_be_in(
    origins: AbstractSet[str], census_edges: list[dict[str, Any]],
) -> frozenset[str]:
    """The languages a flow starting in ``origins`` can continue in, in-process.

    WI-rusil's rule is about where a flow STARTS, and a flow that leaves its
    language through a subprocess launch or a network call is judged by those
    sink zones. But some languages call each other DIRECTLY (java and kotlin on
    one JVM, a C extension under python), and a flow continues through such a
    call with no crossing to judge. So every language a present call edge
    enters from a language already in the set is added, to a fixed point.

    Edges are used only to ADD a language, never to remove one: the absence of
    a cross-language edge is not trusted as evidence (that is the fail-open
    reachability form WI-rusil rejects), and its only effect here is that a
    language is left out which a recall gap hid.
    """
    languages = set(origins)
    cross: dict[str, set[str]] = {}
    for edge in census_edges:
        if edge.get("type") != "calls":
            continue
        src_lang = edge.get("src", "").split(":", 1)[0]
        dst_lang = edge.get("dst", "").split(":", 1)[0]
        if src_lang and dst_lang and src_lang != dst_lang:
            cross.setdefault(src_lang, set()).add(dst_lang)
    frontier = list(languages)
    while frontier:
        for reached in cross.get(frontier.pop(), ()):
            if reached not in languages:
                languages.add(reached)
                frontier.append(reached)
    return frozenset(languages)


def _taint_blind_reason(
    has_taint_claims: bool,
    unsupported_taint_languages: list[str],
    raw_edges: list[dict[str, Any]],
    taint_supported_languages: set[str],
    catalogs: dict[str, Any],
    include_non_production: bool = False,
    first_party_packages: Optional[set[str]] = None,
    source_languages: Optional[AbstractSet[str]] = None,
    repo_root: "Path | None" = None,
    ecosystem_of: "Callable[[str], Optional[str]] | None" = None,
) -> tuple[str | None, list[str]]:
    """Why a taint claim cannot be confirmed, and any opaque launch sites.

    ``source_languages`` (WI-rusil) scopes BOTH checks to the languages a
    flow of the claim can be in (see :func:`_languages_a_flow_can_be_in`);
    ``None`` counts every language, which is the answer for every built-in
    label.

    Returns ``(reason, opaque_sites)``. ``reason`` is ``None`` when the
    analysis could look. ``opaque_sites`` is non-empty ONLY when named launch
    sites are the SOLE blocker (ADR-0016 §4) — the verdict layer then QUALIFIES
    the claim rather than withholding it. The pair travels together because a
    bare string cannot distinguish "could not look" from "looked everywhere
    except these named doors", which is the whole point of the fourth verdict.


    TWO WAYS the taint analysis fails to look:

    * **No catalogue.** PHP has no taint sources/sinks, so
      ``file_put_contents("/tmp/out", $_GET['payload'])`` produces no findings
      and the claim would come back ``confirmed`` at exit 0. Computed as
      ``unsupported_taint_languages``.

    * **Catalogue but blind.** Kotlin HAS a taint catalogue, so it never
      appears in the list above, yet it emits no call edge at all for an
      external instance-method call — most of its catalogued sinks. A
      Kotlin file reading a socket and writing it to disk would also return
      ``confirmed``, with nothing flagged anywhere in the output. This is the
      worse of the two: the tool claims support, finds nothing, and reports
      silence as safety.

    The second case reuses :func:`compute_boundary_coverage` rather than
    growing a second implementation of "did this language produce call
    edges" — it already answers exactly that question for boundary claims.

    Deliberately conservative: a language with a catalogue and genuinely no
    I/O also reports blind. That yields ``inconclusive`` on a clean repo,
    which is an honest "could not tell" rather than an unearned pass.

    A language that emits a few call edges while missing its external method
    calls (Kotlin) would look covered to an "any call edge" check; inside
    ``compute_boundary_coverage``, ``verify_claims.method_starved_modules``
    catches it, and ``test_language_with_a_token_call_edge_still_falsely_confirms``
    pins the verdict that is not ``confirmed``.
    """
    from ..verify_claims import compute_boundary_coverage

    if not has_taint_claims:
        return None, []

    # ONLY CODE-BEARING LANGUAGES COUNT. A language that produced no call
    # edges has no call structure for a taint flow to travel through, so its
    # missing catalogue says nothing about this claim.
    #
    # This narrowing is not a nicety — without it the gate is useless.
    # Blocking on ``unsupported_taint_languages`` directly would report a repo
    # containing ONE yaml file (or json, or markdown — i.e. every real repo,
    # including one that merely keeps its own claims file in-tree)
    # inconclusive forever. `confirmed` would be unreachable, which is the
    # blanket-downgrade failure mode that makes a verdict worthless in the
    # other direction. Pinned by
    # test_taint_recall_corpus.test_python_source_without_any_sink_confirms,
    # whose fixture is a legitimately clean repo.
    # AND ONLY PRODUCTION CODE COUNTS, for the same reason the flow filter
    # already says so (INV-dabuf). ``verify_claims`` excludes test/fixture/
    # migration-SOURCED flows by default (WI-bifob) because a fixture reaching
    # a real primitive is a fixture doing its job, not the shipped application
    # doing it. Without the same scoping here, ONE fixture file in a language
    # with no taint catalogue would block EVERY claim in the repo — while a
    # flow out of that same file is discarded as non-production. One tool,
    # two answers about whether a fixture counts.
    #
    # The classifier is IMPORTED, not re-derived: ``symbol_source_scope`` is
    # the same predicate ``_source_scope`` runs over a flow's source symbol.
    #
    # SCOPED ONCE, CONSUMED BY BOTH CHECKS. The narrowing is applied to the
    # EDGE LIST rather than to the language set, so the census below and the
    # ``compute_boundary_coverage`` call further down walk the same population.
    # Narrowing only the first check would make this function give two
    # different answers about the same fixture: the census would stop naming
    # a fixture-only language while the verdict went on blocking, because the
    # second check still saw the fixture's edges. Sharing a predicate is not
    # enough when the callers run it over different populations (INV-motos).
    scoped_edges = _taint_census_edges(raw_edges, include_non_production)
    # SCOPED ON THE EDGE LIST, for the reason given above for the production
    # filter -- both checks must walk one population. A language the claim's
    # flows cannot be in drops out of the census AND of the coverage check
    # together (WI-rusil).
    if source_languages is not None:
        scoped_edges = [
            edge for edge in scoped_edges
            if edge.get("src", "").split(":", 1)[0] in source_languages
        ]
        # The supported-language set is scoped WITH the edges (INV-rorur):
        # left whole, every supported language outside the scope has no edge
        # in the scoped list and reads as "produced no call edges".
        taint_supported_languages = (
            set(taint_supported_languages) & set(source_languages)
        )
    # The build-target linker mints a ``calls`` edge from a Cargo ``[[bin]]``
    # symbol (language slot ``toml``) to the ``main()`` it names, so a
    # manifest would appear to make calls and block every claim over a Rust
    # binary crate on a file that performs no I/O (WI-mital). The predicate is
    # IMPORTED from ``verify_claims`` rather than re-derived, for the reason
    # the comment above gives about this function's two checks: applying the
    # rule to the I/O gate alone would still leave ``toml`` blocking THROUGH
    # THIS CENSUS.
    blind = _uncatalogued_code_languages(unsupported_taint_languages, scoped_edges)
    if blind:
        langs = ", ".join(blind)
        return (
            f"this repo contains code in language(s) with no taint catalogue "
            f"({langs}), so the analysis could not look for the flows this "
            f"claim forbids"
        ), []
    coverage = compute_boundary_coverage(
        scoped_edges, taint_supported_languages, catalogs,
        higher_fidelity_available=_higher_fidelity_backends_available(
            taint_supported_languages, repo_root=repo_root,
        ),
        first_party_packages=first_party_packages,
        ecosystem_of=ecosystem_of,
    )
    if not coverage.complete:
        # ADR-0016 §4: opaque launches QUALIFY rather than blind, but only when
        # they are the sole blocker — ``qualifying_only`` carries that test,
        # derived inside the coverage computation so this caller cannot arm it
        # wrongly. The sites ride alongside the reason; the verdict layer
        # decides what to do with them.
        return coverage.reason, (
            coverage.opaque_sites if coverage.qualifying_only else []
        )
    return None, []
