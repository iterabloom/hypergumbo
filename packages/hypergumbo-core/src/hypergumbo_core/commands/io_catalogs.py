# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which I/O catalogues and overlays a run uses, and what it says about them.

``io-boundaries``, ``verify-claims`` and ``slice``'s boundary filter all resolve
their catalogues through ``_resolve_io_catalogs``, so the three load the same
layers and print the same disclosures.

I/O overlays stack in ascending precedence: the user's
``io_primitives.d/``, then user config (``config.toml``), then the project's
``.hypergumbo.toml`` overlays, loaded only on opt-in (``--in-repo-catalogues``
or a ``trust-catalogues`` grant), then the claims file's ``extra_catalogs``,
then ``--io-primitives``. ``--no-default-overlays`` drops the
community-provenance files (ADR-0061).

Two helpers serve the ``verify-claims`` report and reach past the I/O family:
``_split_named_taint_files`` sorts the taint files that flags and the claims
file named into the user's own, community and omitted ones, and
``_loaded_catalogue_files`` lists the catalogue files the run read, including
taint and function-summary files and the user's analysis-stage files.
"""
import argparse
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, NamedTuple, Optional, Sequence

from ..catalogue_home import user_channel_files, user_overlay_paths
from ..cli_arguments import _load_config_or_exit


def _warn_in_progress_catalogs(languages: Iterable[str]) -> List[str]:
    """Warn (to stderr, once per language) that an io_primitives catalog
    marked ``status: in_progress`` may yield incomplete io-boundary results —
    so a zero-match outcome is not silently read as "no I/O here" (WI-najil).

    Returns the warned languages (for testability). Shared by the three
    catalog consumers so the disclosure fires uniformly: ``io-boundaries``,
    ``verify-claims``, and ``slice --io-boundary``.
    """
    from ..io_boundary import in_progress_languages

    warned = in_progress_languages(languages)
    for lang in warned:
        print(
            f"⚠  io_primitives catalog for {lang!r} is in_progress — "
            f"io-boundary results for {lang!r} may be incomplete.",
            file=sys.stderr,
        )
    return warned


def _warn_overlay_only_catalogs(catalogs: Mapping[str, Any]) -> List[str]:
    """Say when a language's ONLY I/O rows are overlay rows (WI-guhuv).

    A language with no shipped catalogue takes its overlay rows -- the
    user's project-local ones, and a shipped community default such as
    Ruby's ActiveRecord overlay (WI-fivor) -- which classify its calls. What they cannot do is stand for the
    language's stdlib: they cite no provenance and date no module the user did
    not date, so a call they do not name stays unclassified and withholds a
    clean verdict. Said on stderr beside the in-progress notice so that an
    overlay-only language never reads as a catalogued one.

    Returns the warned languages (for testability), once each even when an
    alias keys the same catalogue twice.
    """
    warned = sorted({
        cat.language for cat in catalogs.values()
        if getattr(cat, "overlay_only", False)
    })
    for lang in warned:
        print(
            f"⚠  {lang!r} ships no I/O primitive catalogue: its I/O is "
            f"classified only by the overlay rows loaded above, "
            f"and a call they do not name is unclassified.",
            file=sys.stderr,
        )
    return warned


def _warn_default_overlays(languages: Iterable[str]) -> List[str]:
    """Say LOUDLY that unvouched rows were loaded (ADR-0047 ruling 6).

    The ruling that admits these rows is CONDITIONAL — hypergumbo may ship
    third-party rows it does not vouch for, loaded by default, *provided a run
    that loads them says so in default human output*. A JSON field alone does
    not satisfy it, so this stderr notice is the thing the permission rests
    on, not a convenience.

    Shaped after :func:`_warn_in_progress_catalogs` and called beside it in
    :func:`_resolve_io_catalogs`, which the three commands share, so the
    disclosure fires uniformly across ``io-boundaries``, ``verify-claims`` and
    ``slice --io-boundary``.

    Names the FILE and its ``retrieved`` DATE because that is what makes the
    claim checkable rather than merely asserted: a reader can look at the rows
    and judge whether the upstream API has moved since anyone checked.

    Returns the warned languages (for testability), one entry per language
    rather than per file.
    """
    from ..io_boundary import default_overlays

    warned: List[str] = []
    for lang in sorted(set(languages)):
        overlays = default_overlays(lang)
        if not overlays:
            continue
        warned.append(lang)
        named = ", ".join(
            f"{o.path.name} (retrieved {o.retrieved})" for o in overlays
        )
        # Every command that prints this honours both remedies: they all
        # assemble their catalogues through ``_resolve_io_catalogs``.
        remedy = (
            " Override them in $XDG_CONFIG_HOME/hypergumbo/io_primitives.d/, "
            "or omit them with --no-default-overlays."
        )
        print(
            f"⚠  {lang!r}: loaded community I/O rows hypergumbo does "
            f"not vouch for — {named}.{remedy}",
            file=sys.stderr,
        )
    return warned


def _resolve_io_overlay_layers(
    args: argparse.Namespace,
    claims_paths: "list[Path] | None" = None,
    repo_root: "Path | None" = None,
) -> "tuple[list[tuple[Path, str]], list[tuple[Path, str]]]":
    """``(loaded, omitted)``: the I/O overlay paths beyond the shipped ones, with origins.

    ``loaded`` is in ASCENDING precedence, each path beside its origin --
    ``user_channel`` / ``config`` / ``in_repo_config`` / ``claims_file`` /
    ``cli`` -- which is what lets a verdict name whose file each completeness
    grant came from (ADR-0061 ruling 5). Callers assemble catalogues through
    :func:`_resolve_io_catalogs`, which calls this.

    Mirrors the taint arm's layering (INV-hukug) rather than inventing a
    second rule (INV-fotav): claims-file ``extra_catalogs: io_primitives:``
    entries sit BELOW CLI ``--io-primitives`` flags, and ``load_catalog``
    treats a later path as the winner on qualified-name collision, so the
    concatenation order below IS the precedence order.

    ADR-0047 ruling 3 adds the user's ``io_primitives.d/`` BENEATH EVERYTHING
    (WI-talaz). It is scanned, not named, which makes it the least specific
    statement of intent a user can make, so an explicitly-named path in
    ``config.toml`` wins over a file dropped in the directory.

    ADR-0045 ruling 4 adds the two config tiers BENEATH the claims file, in
    the order the ruling fixes -- user config, then project config, then the
    claims file, then the flag. The project tier (``.hypergumbo.toml``) loads
    only on opt-in (``--in-repo-catalogues`` or a ``trust-catalogues`` grant;
    see ``_opted_in_repo_overlays``); without one it contributes nothing. A
    setting named closer to this specific invocation wins. ``repo_root`` is
    optional so a caller that has not resolved one simply gets no config tiers
    rather than a crash; that is a real case (analysis from a cached map with
    no repository in hand) and not a defensive branch.

    ``omitted`` is every overlay ``--no-default-overlays`` removed (empty
    without the flag), with its origin. A report on the run needs both halves
    (INV-dozav): describing the loaded files from the RAW flag and claims-file
    lists would name a file the run never read as user-supplied input with a
    withheld grant, while stderr says it was omitted.
    """
    out: "list[tuple[Path, str]]" = [
        (p, "user_channel") for p in user_overlay_paths()
    ]
    if repo_root is not None:
        config = _load_config_or_exit(repo_root)
        out += [(p, "config") for p in config.io_primitives]
        out += [(p, "in_repo_config") for p in _opted_in_repo_overlays(
            args, repo_root, config.in_repo_io_primitives,
        )]
    out += [(Path(p), "claims_file") for p in claims_paths or []]
    out += [
        (Path(p), "cli") for p in (getattr(args, "io_primitives", None) or [])
    ]
    if getattr(args, "no_default_overlays", False):
        return _split_community_overlays(out)
    return out, []


class _ResolvedIoCatalogs(NamedTuple):
    """What :func:`_resolve_io_catalogs` assembled for one run.

    ``catalogs`` is keyed by each requested language AND by the catalogue's
    own language where an alias or parent resolved to another
    (``typescript`` -> ``javascript``), so a lookup by an edge's language
    prefix finds it whichever spelling the edge carries. ``unsupported`` is
    every requested language with no catalogue at all (INV-javam).
    ``loaded`` and ``omitted`` are the overlay files, each with its origin
    (:func:`_resolve_io_overlay_layers`).
    """

    catalogs: Dict[str, Any]
    unsupported: List[str]
    loaded: "list[tuple[Path, str]]"
    omitted: "list[tuple[Path, str]]"


def _resolve_io_catalogs(
    args: argparse.Namespace,
    languages: Iterable[str],
    *,
    repo_root: "Path | None",
    claims_paths: "Sequence[Path]" = (),
    disclose: bool = True,
) -> _ResolvedIoCatalogs:
    """THE ONE place a view assembles its I/O catalogues (WI-tobit).

    io-boundaries, verify-claims, ``slice --io-boundary`` and the self-claims
    coverage guard all call it. A view that ran ``load_catalog`` in a loop of
    its own would drift from the others in which overlays it reads and which
    include rule it applies. One function means one answer to "which rows
    classify this run's calls":

    * the overlays: the user's ``io_primitives.d``, ``config.toml``, an
      opted-in ``.hypergumbo.toml``, the claims file's ``extra_catalogs``
      (``claims_paths``) and ``--io-primitives``, in that ascending
      precedence, minus the community files ``--no-default-overlays`` omits
      (:func:`_resolve_io_overlay_layers`);
    * the shipped community defaults, unless ``--no-default-overlays``;
    * the include rule: a catalogue counts when it is supported and has rows.

    ``args`` is read only through ``getattr``, so a caller with no command
    line (the coverage guard) passes an empty ``argparse.Namespace`` and gets
    the defaults the cron's ``check-self-claims`` run gets.

    ``disclose`` prints the same stderr notices in every command: catalogues
    still in progress, community rows loaded, overlays loaded, and languages
    whose only rows are overlay rows (ADR-0047 ruling 6). A bad overlay
    raises :class:`~.io_boundary.IoPrimitiveOverlayError`; each caller maps
    it to its own exit code.
    """
    from ..io_boundary import load_catalog

    wanted = sorted({lang for lang in languages if lang})
    include_defaults = not getattr(args, "no_default_overlays", False)
    if disclose:
        _warn_in_progress_catalogs(wanted)
        if include_defaults:
            _warn_default_overlays(wanted)
    loaded, omitted = _resolve_io_overlay_layers(
        args, list(claims_paths), repo_root,
    )
    overlay_paths = [p for p, _ in loaded]
    if disclose:
        _disclose_io_overlays(overlay_paths)
    catalogs: Dict[str, Any] = {}
    unsupported: List[str] = []
    for lang in wanted:
        catalog = load_catalog(
            lang, overlay_paths=overlay_paths, include_defaults=include_defaults,
        )
        if not catalog.is_supported:
            unsupported.append(lang)
            continue
        if catalog.primitives:
            catalogs[lang] = catalog
            # Also key by the catalog's base language so edge-prefix lookups
            # work when the catalog's base differs from the Symbol's language
            # (catalog aliases like typescript->javascript or groovy->java in
            # io_boundary._CATALOG_ALIASES) -- unless that language was asked
            # for itself, whose own load (which a typescript-only overlay
            # does not reach) keeps the key.
            if catalog.language != lang and catalog.language not in wanted:
                catalogs[catalog.language] = catalog
    if disclose:
        _warn_overlay_only_catalogs(catalogs)
    return _ResolvedIoCatalogs(catalogs, unsupported, loaded, omitted)


def _split_community_overlays(
    origins: "list[tuple[Path, str]]",
) -> "tuple[list[tuple[Path, str]], list[tuple[Path, str]]]":
    """``(kept, omitted)``: drop overlays declaring ``provenance: community``, and say which.

    ``--no-default-overlays`` omits COMMUNITY rows (ADR-0061 ruling 5,
    INV-fikoh), and the tier is the file's own line (ruling 3), so a community
    copy in io_primitives.d -- the ones ``init-catalogs`` seeds -- goes with
    the shipped originals, and so does one named by flag or claims file. A
    path that does not exist is kept for the real load to refuse.
    """
    kept, omitted = _partition_community_overlays(origins)
    _notice_omitted_community([p for p, _ in omitted], "overlay(s)")
    return kept, omitted


def _partition_community_overlays(
    origins: "Sequence[tuple[Path, str]]",
) -> "tuple[list[tuple[Path, str]], list[tuple[Path, str]]]":
    """``(yours, community)``: overlays split by their own provenance line.

    The one question both halves of ADR-0061 ruling 3 ask of an I/O overlay:
    ``--no-default-overlays`` drops the community half before the load
    (:func:`_split_community_overlays`), and verify-claims' report lists a
    loaded community file a flag or claims file named as a community row,
    not user-supplied input. A path that does not exist is "yours", for the
    real load to refuse.
    """
    from ..io_boundary import overlay_declares_community

    yours: "list[tuple[Path, str]]" = []
    community: "list[tuple[Path, str]]" = []
    for path, origin in origins:
        if path.is_file() and overlay_declares_community(path):
            community.append((path, origin))
        else:
            yours.append((path, origin))
    return yours, community


def _notice_omitted_community(paths: "Sequence[Path]", noun: str) -> None:
    """The one stderr line ``--no-default-overlays`` prints per family it trims."""
    if paths:
        print(
            f"--no-default-overlays: omitted {len(paths)} {noun} that "
            f"declare provenance: community: "
            f"{', '.join(str(p) for p in paths)}.",
            file=sys.stderr,
        )


def _split_named_taint_files(
    named: "Mapping[str, tuple[Sequence[Path], Sequence[Path]]]",
    include_community: bool,
) -> "tuple[dict[str, tuple[list[Path], list[Path]]], list[tuple[Path, str, str]], list[tuple[Path, str, str]]]":
    """``(yours, community, omitted)`` for the taint files flags and claims file named.

    ADR-0061 ruling 3: the tier is the file's own line, whatever named it, and
    the loader (:func:`~.taint.load_full_taint_catalog`) puts a
    ``provenance: community`` file in the community layer however it arrived.
    This is the same partition for the report, so the report cannot describe a
    file differently from how it loaded:

    - ``yours`` -- ``{family: (cli, claims_file)}``, each path as the operator
      wrote it, minus community files (a directory stays while it holds any
      file of theirs). These are the user-supplied layers a verdict rests on.
    - ``community`` -- ``(path, origin, family)`` for each community file
      that loaded: it added sources and sinks, and its sanitizers were
      withheld. Empty under ``--no-default-overlays``.
    - ``omitted`` -- the same records for each community file
      ``--no-default-overlays`` dropped: named, and never read. The user's
      ``taint_*.d`` channels and ``function_summaries.d`` are included here
      (origin ``user_channel``), since the flag drops theirs too -- the
      summary loader reads the same line (ADR-0061 ruling 3); a loaded
      community channel file is already in ``tiers.community`` and needs no
      second listing.

    Paths are the ones the load already resolved successfully, so the
    resolution here cannot raise.
    """
    from ..taint import _resolve_catalog_paths, split_community_files

    yours: "dict[str, tuple[list[Path], list[Path]]]" = {}
    community: "list[tuple[Path, str, str]]" = []
    for family, origins in named.items():
        kept: "list[list[Path]]" = []
        for origin, paths in zip(("cli", "claims_file"), origins, strict=True):
            mine_raw: "list[Path]" = []
            for raw in paths:
                mine, theirs = split_community_files(
                    _resolve_catalog_paths([Path(raw)]))
                if mine or not theirs:
                    mine_raw.append(Path(raw))
                community += [(p, origin, family) for p in theirs]
            kept.append(mine_raw)
        yours[family] = (kept[0], kept[1])
    if include_community:
        return yours, community, []
    omitted = [
        (p, "user_channel", family) for family in named
        for p in split_community_files(user_channel_files(family))[1]
    ] + community
    _notice_omitted_community(
        [p for p, _, _ in omitted], "taint catalogue file(s)")
    from ..function_summaries import split_community_summary_files

    summaries = [
        (p, "user_channel", "function_summaries") for p in
        split_community_summary_files(user_channel_files("function_summaries"))[1]
    ]
    _notice_omitted_community(
        [p for p, _, _ in summaries], "function-summary file(s)")
    return yours, [], omitted + summaries


def _loaded_catalogue_files(
    languages: "Iterable[str]",
    io_overlays: "Sequence[Path]",
    *,
    include_default_overlays: bool,
    taint_paths: "Optional[Mapping[str, Sequence[Path]]]",
    cli_named: "Sequence[Path]" = (),
) -> "list[Any]":
    """Every catalogue file a verify-claims run read, for ADR-0061 ruling 5.

    ``cli_named`` are the paths the command-line flags named (a directory
    stands for its YAML files); each file among them is marked ``named``, so
    it is ``yours`` even inside the repository (ruling 1, WI-dagun).

    The I/O catalogue each language loaded (and its parent), the shipped
    community defaults unless omitted (``include_default_overlays=False`` also
    drops the shipped community taint and summary files, as the run does),
    and every overlay path. When the taint
    catalogue loaded (``taint_paths`` is not ``None``): the shipped taint and
    function-summary files, the files the flags and claims file named (a
    directory stands for its YAML files), the user's taint channels and the
    user's function_summaries.d -- a community one of these only when
    community rows loaded, since its tier is its own line whatever named it.
    Then the user's analysis-stage channels (frameworks.d, dataflow_patterns.d,
    library_signatures.d), marked ``stage="analysis"``.

    NOT LISTED: the shipped files of the analysis-stage families (frameworks,
    dataflow_patterns, library_signatures, cfg_nodes, url_folding). They shape
    the graph the verdict reads, and which of them the analysis consulted is
    not recorded in the graph.
    """
    from ..function_summaries import (
        get_summaries_dir,
        split_community_summary_files,
    )
    from ..io_boundary import default_overlays, shipped_catalog_paths
    from ..taint import (
        _TAINT_SANITIZERS_DIR,
        _TAINT_SINKS_DIR,
        _TAINT_SOURCES_DIR,
        _declares_community_file,
        _resolve_catalog_paths,
    )
    from ..verify_claims import LoadedCatalogueFile

    named = {p.resolve() for p in _resolve_catalog_paths(
        [p for p in cli_named if p.exists()])}

    def F(family: str, path: Path, shipped: bool, stage: str = "verify") -> Any:
        return LoadedCatalogueFile(
            family, path, shipped, stage,
            named=not shipped and Path(path).resolve() in named,
        )

    files: "list[Any]" = []
    for lang in sorted(set(languages)):
        files += [F("io_primitives", p, True) for p in shipped_catalog_paths(lang)]
        if include_default_overlays:
            files += [F("io_primitives_overlays", o.path, True)
                      for o in default_overlays(lang)]
    files += [F("io_primitives", Path(p), False) for p in io_overlays
              if Path(p).is_file()]
    if taint_paths is not None:
        for family, directory in (
            ("taint_sources", _TAINT_SOURCES_DIR),
            ("taint_sinks", _TAINT_SINKS_DIR),
            ("taint_sanitizers", _TAINT_SANITIZERS_DIR),
        ):
            files += [F(family, p, True) for p in sorted(directory.glob("*.yaml"))
                      if include_default_overlays
                      or not _declares_community_file(p, shipped=True)]
        shipped_summaries = sorted(get_summaries_dir().glob("*.yaml"))
        files += [F("function_summaries", p, True) for p in (
            shipped_summaries if include_default_overlays
            else split_community_summary_files(shipped_summaries)[0])]
        for family, paths in taint_paths.items():
            # The operator's taint channel for this family (WI-mimap). Like
            # the shipped files, a community file -- whatever named it -- is
            # listed only when the run loaded it (ADR-0061 ruling 3).
            files += [F(family, p, False)
                      for p in [*_resolve_catalog_paths(list(paths)),
                                *user_channel_files(family)]
                      if include_default_overlays
                      or not _declares_community_file(p)]
        user_summaries = user_channel_files("function_summaries")
        files += [F("function_summaries", p, False) for p in (
            user_summaries if include_default_overlays
            else split_community_summary_files(user_summaries)[0])]
    for family in ("frameworks", "dataflow_patterns", "library_signatures"):
        files += [F(family, p, False, "analysis")
                  for p in user_channel_files(family)]
    return files


def _opted_in_repo_overlays(
    args: argparse.Namespace, repo_root: Path, in_repo: "list[Path]",
) -> "list[Path]":
    """The project tier's overlays, if the operator opted in; else none.

    ADR-0061 ruling 4 (INV-hamin). ``<repo>/.hypergumbo.toml`` is catalogue
    data the analysed repository supplies, and a repository that ships an
    overlay granting completeness to its own egress module can turn a real
    exfiltration into a clean verdict. So its paths load only on
    ``--in-repo-catalogues`` or a recorded grant (``trust-catalogues``). With
    neither, the run says once what it did not load and how to opt in; after
    a recorded decline it stays quiet (ADR-0045 ruling 8).
    """
    from ..in_repo_catalogues import read_in_repo_decision

    if not in_repo:
        return []
    if getattr(args, "in_repo_catalogues", False):
        return list(in_repo)
    decision = read_in_repo_decision(repo_root)
    if decision:
        return list(in_repo)
    if decision is None:
        print(
            f"NOTE: {repo_root / '.hypergumbo.toml'} names in-repo catalogue "
            f"data that was NOT loaded: {', '.join(str(p) for p in in_repo)}. "
            f"Catalogue data inside the analysed repository loads only when "
            f"you opt in: --in-repo-catalogues for this run, or "
            f"`hypergumbo trust-catalogues {repo_root}` for this repository "
            f"(add --revoke to record a refusal and silence this note).",
            file=sys.stderr,
        )
    return []


def _disclose_io_overlays(paths: "list[Path]") -> None:
    """Say that a boundary result was computed with user-supplied primitives.

    A reader comparing two runs must be able to tell that the catalogue was
    extended; an overlay that silently changed the boundary set would make an
    io-boundaries diff unattributable.
    """
    if paths:
        print(
            f"Loaded {len(paths)} I/O primitive overlay(s) beyond the "
            f"shipped catalogues: "
            f"{', '.join(str(p) for p in paths)}. Overlay entries override "
            f"built-in catalog entries on qualified-name match; later paths "
            f"override earlier ones. A file that declares provenance: "
            f"community overrides nothing.",
            file=sys.stderr,
        )
    _warn_community_overlays(paths)


def _warn_community_overlays(paths: "Iterable[Path]") -> "list[Path]":
    """Name each loaded overlay that declares ``provenance: community``.

    ADR-0061 ruling 3 (INV-lamap): the tier is the file's own line, so a
    community file loaded from the user's io_primitives.d -- where
    ``init-catalogs`` seeds copies of the shipped overlays -- is still
    community: its rows add detections but never count as examined, and its
    ``module_completeness`` grants are withheld. The run says so, says how
    many grants each file loses, and says how to vouch: delete the line.

    WHAT IS PRINTED OF THE FILE. The notice is printed whether or not a row of
    the file matched anything, and the file may be a stranger's, so nothing of
    its text is printed but its path: ``retrieved`` only as a calendar day
    (``yaml_catalogs.displayed_retrieved``), withheld grants and rows not
    applied as counts.

    Returns the community paths named (for testability).
    """
    from ..io_boundary import (
        community_rows_not_applied,
        load_overlay_catalog,
        load_yaml_strict,
        overlay_declares_community,
    )
    from ..yaml_catalogs import NOT_A_DATE, displayed_retrieved

    named: "list[Path]" = []
    described: "list[str]" = []
    withheld_lines: "list[str]" = []
    paths = [Path(p) for p in paths]
    for path in paths:
        # A missing or malformed file is the REAL load's to report, loudly and
        # with its own exit code; this notice only describes a file that loads.
        if not path.is_file():
            continue
        if not overlay_declares_community(path):
            continue
        named.append(path)
        # The file may be a stranger's and this notice is printed whether or
        # not a row of it matched: its date is shown as a day or not at all,
        # and its withheld grants are counted, never named (their module
        # names are the file's own text).
        retrieved = displayed_retrieved((load_yaml_strict(
            path.read_text(encoding="utf-8"), origin=str(path),
        ) or {}).get("retrieved"))
        described.append(
            f"{path} (retrieved: {retrieved})" if retrieved == NOT_A_DATE
            else f"{path} (retrieved {retrieved})")
        withheld = len(load_overlay_catalog(path).module_completeness)
        if withheld:
            withheld_lines.append(
                f"   {path.name}: {withheld} module_completeness grant(s) are "
                f"withheld (the file lists them)."
            )
    for path, count in community_rows_not_applied(
            [p for p in paths if p.is_file()]).items():
        withheld_lines.append(
            f"   {path.name}: {count} row(s) not applied: another row already "
            f"classifies the same call, and a community row never replaces one."
        )
    if named:
        from ..plugin_commands import vouch_hint
        # ONE line for the set, not one per file: init-catalogs seeds a file
        # per community overlay, and a warning per file on every run is how a
        # notice stops being read.
        print(
            f"⚠  {len(named)} I/O overlay(s) declare provenance: community: "
            f"{', '.join(described)}. Their rows can add a detection but never "
            f"count as examined. To vouch for a file, delete its "
            f"`provenance: community` line.{vouch_hint(named)}",
            file=sys.stderr,
        )
        for line in withheld_lines:
            print(line, file=sys.stderr)
    return named
