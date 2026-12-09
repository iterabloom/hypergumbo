<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ADR-0039: Confidence Separation — confidence Is Pure Detection Reliability; Ranking Moves to rank_score; quality.* Deleted

- Status: **Accepted — Implemented (all seven rulings).** Rulings 6 and 7 (amendment 2026-10-15): `Edge.create(resolution_score=...)` interpolates a resolver's grade in the pathway band via `confidence.derive_resolved_confidence` (WI-himod-jojof-jujok-gitus-habiz-pasug-javun-tunam), and `spec_validator._check_confidence_range` judges an edge whose origins are all registered linkers (`catalog.all_linker_pass_ids`) by `confidence.LINKER_CONFIDENCE_RANGE` (WI-nibar-pusas-hikan-notur-kulof-rurub-mibag-fojug). `naming_convention` seeded at 0.85 (ruling 1); `Edge.confidence_source` with `VALID_CONFIDENCE_SOURCES` (ruling 2); ranking relocated to `rank_score`, which `entrypoints.py::detect_entrypoints` sorts on while its multiplicative penalties mutate it and leave `confidence` at its construction base (ruling 3); `Edge.quality` deleted at `SCHEMA_VERSION` 0.20.0 (ruling 4); the fictional `EVIDENCE_CONFIDENCE_MATRIX` block and the unimplemented 0.30-default MUST removed from the spec (ruling 5 Stage A); and the per-evidence-type table regenerated from the registry (ruling 5 Stage B) — it lives in [`docs/concept-axes.md`](../concept-axes.md#derived-confidence--base_confidence-projection-adr-0039), emitted from `evidence_types.EVIDENCE_TYPES` by `scripts/generate-concept-axes`, held fresh by that script's `--check` gate in `.githooks/pre-commit`, and pinned by `tests/test_generate_concept_axes.py::test_every_seeded_pathway_appears_with_its_value`. Spec §12 owns the *model* and links out to that table for the *values*, which is the separation Stage B specified
- Date: 2026-06-10
- Supersedes: ADR-0005 (partial — its entrypoint-selection rows, which key on `rank_score`)
- Superseded by: —
- Related: ADR-0005 (Sketch Budget Allocation — its entrypoint-selection rows key on `rank_score`), ADR-0024 (Axis Declaration Template — `confidence_source` and `rank_score` are new fields whose axis declarations follow its discipline), ADR-0028 (Edge.evidence_type Names the Inference Pathway — the evidence-type registry this ADR extends with per-type confidence data), ADR-0033 (Spec-vs-Data Validator Stage — the enforcement home for the range checks this ADR makes checkable), ADR-0037 (Edge Resolution Semantics — the `is_resolved` field that the deleted `quality.*` derivation reads). Sibling ADRs in the 2026-06-10 series: 0035 (stable-id v6), 0036 (node.id grammar v2), 0038 (access_mode contract), 0040 (evidence-field descope), 0041 (supply-chain tier purity), 0042 (survey rename).

> Edited in place per [`README.md` §"ADR lifecycle"](README.md#adr-lifecycle-status-supersession-and-excision); git history holds earlier text. **Amended 2026-10-15** with rulings 6 and 7, two owner decisions recorded on WI-famiv-gumof-banod-vitid-majut-nadik-hunad-zafod: a name resolver's match quality interpolates *within* the pathway band instead of multiplying the base (ruling 6), and a linker edge is judged by the spec §12 linker range rather than by the analyzer band of the evidence type it declares (ruling 7). **Amended 2026-11-19** (owner ruling recorded on WI-fupap-titip-dipar-dajij-hifih-rinus-sujip-punim): in ruling 3, entrypoints of equal `rank_score` order by the entry's kind before detection `confidence` (see the dated note under ruling 3). **Amended 2026-11-21** (audit 0027, owner ruling recorded on WI-holud-gurik-tupol-dozor-hodoh-kulag-duluj-nuzak): the program-start kinds named under ruling 3 no longer include `cli_main`, which nothing had produced since #331 and which `EntrypointKind` dropped at `SCHEMA_VERSION` 0.22.0 (see the dated note under ruling 3). **Amended again 2026-11-21** (ADR-0063, WI-giron): the program-start kinds are the entrypoint-kind registry's program-start role, and include `electron_main` (see the second dated note under ruling 3). **Amended a third time 2026-11-21** (WI-fasij): application objects and the Verilog top module leave rank 1 for their own kind, `hosted_application` (see the third dated note under ruling 3).

This ADR records a **decided ruling, not a proposal**. The decision was made by the project owner via a design interview held 2026-06-10, after reviewing the evidence assembled by the 446-item tracker root-cause analysis (`~/hypergumbo_lab_notebook/correctness_strategy_06102026.md` and its raw workflow result). Each numbered ruling below was explicitly chosen over the named alternatives.

## Context

### One field, two quantities

`Edge.confidence` (and entrypoint `confidence`) is documented as an evidence-derived detection-reliability score — "higher means more certain" on a 0.0–1.0 scale, with documented ranges per producer category (analyzer edges 0.30–0.95, linker edges 0.40–0.95, entrypoints 0.70–0.99; spec §12). In production code the field actually carries a blend of two distinct quantities:

1. **Detection reliability** — how sure the producer is that the relationship exists. This is what the spec describes and what consumers are told they are reading.
2. **Ranking adjustment** — post-detection boosts and penalties that encode "how prominently should this rank," applied multiplicatively or additively in place:
   - `linkers/type_hierarchy.py::link_type_hierarchy` — the `0.85 / sqrt(N)` fan-out dampener (WI-kabom: interfaces with many implementors otherwise dominate reverse slices), and the flat `0.30` test-file override penalty (WI-supok).
   - `entrypoints.py::detect_entrypoints` — multiplicative penalties: ×0.1 test files (the DMD case: 98% of `main()`s in test files), ×0.5 utility/example files, ×0.3 vendor tiers, ×0.5 deeply nested Go `cmd/`.
   - `entrypoints.py::_detect_script_modules` — library-export demotion ×0.1 when semantic entrypoints exist (the "forgejo problem": 7,474 Go uppercase exports outranking real routes).
   - `entrypoints.py::detect_entrypoints` — additive in-degree (cap +0.35) and out-degree (cap +0.25) connectivity boosts with language-dominance scaling (the gemini-cli telemetry-export case).

The blend is not hypothetical drift; it is measurable. Only **2 of 104** entrypoint confidences on the self-analysis corpus land on any documented tier value — the producers' base constants match the spec's tiers, but post-detection adjustments move nearly every published value off-tier. Range violations exist in **both directions**: `linkers/containment.py::_find_parent` emits 18,388 `naming_convention` edges at exactly **1.0**, above the documented 0.95 linker ceiling (WI-lutad), while the `1/sqrt(N)` dampener drives `dispatches_to` edges down to **~0.094**, below every documented floor — 313 edges under 0.40, 236 under even the 0.30 analyzer floor (WI-botif). The ranges are unenforceable because the field's two meanings make any single range wrong for one of them.

### No derivation layer

Independently of the blend, the "evidence-derived" half of the contract is also fictional. There is no evidence→confidence derivation anywhere: confidence is assigned at ~566 hardcoded `confidence=` call sites across `packages/*/src`, plus the flat dataclass default `0.85` (`ir.py::Edge.create`, mirrored in `Edge.create` at `ir.py::Edge.create`). The modal published value — 0.85 on ~41.7k edges — is the modal value **purely because the largest emit path passes nothing** and inherits the default, not because anything assessed those edges at 0.85 (INV-suvil). Confidence is not even a function of `evidence_type`: `ast_call` carries 4 distinct constants and `ast_call_direct` carries 5, with the variance persisting when (evidence_type, edge_type, language) is held fixed (WI-fuhof).

The spec is internally inconsistent about this rather than merely violated: §12 self-discloses "Not yet implemented … Edge default confidence is 0.85 in code" (spec §12) while keeping normative MUSTs anchored to the unimplemented model — "Consumers MUST default unknown `evidence_type` values to 0.30" (spec §12, repeated at spec §12) — and a ~40-line `EVIDENCE_CONFIDENCE_MATRIX` code block (spec §12) that has zero implementation.

### quality.* carries zero independent signal

`Edge.quality` (`{score, reason}`, derived at `ir.py::Edge` via `_derive_edge_quality`) was verified to be a pure function of `(confidence, is_resolved, derived_from)`: `quality.score == round(clamp(confidence, 0, 1), 3)` on **110,533 / 110,533** edges of the verification corpus — no edge anywhere carries independent quality signal. The 5-value `quality.reason` vocabulary is undocumented (zero hits in spec or schema.json) and its tier-named values (`high_confidence_direct`, `medium_confidence`, `low_confidence_fallback`) do not partition the confidence axis — the field encodes the emitter mechanism, not a tier (WI-humok). The rounding even makes `quality.score` diverge cosmetically from top-level confidence on the 257 `dispatches_to` edges whose computed confidence carries more than 3 decimals (WI-riguh).

## Decision

Seven rulings, all decided. Rulings 1–5 were decided 2026-06-10; rulings 6 and 7 were added 2026-10-15.

### 1. Published `confidence` is evidence-derived detection reliability — nothing else

`Edge.confidence`'s contract narrows to: *the producer's evidence-derived estimate that the relationship exists.* An evidence→confidence derivation layer is built to make that true:

- `EvidenceTypeSpec` (`evidence_types.py::EvidenceTypeSpec`) gains `base_confidence: float` and a `[lo, hi]` legal range per evidence type. The per-type values live in the ADR-0028 registry, making the range contract registry-backed instead of prose-only.
- A `derive_confidence(...)` function reads the registry; `Edge.create` routes through it **when no explicit confidence is passed**, replacing the flat `0.85` dataclass default (`ir.py::Edge.create` / `ir.py::Edge.create`). The ~41.7k edges that today inherit 0.85 by omission instead get the registered base confidence for their `evidence_type`.
- Range validation (each edge's confidence within its evidence type's `[lo, hi]`) becomes mechanically checkable and joins the ADR-0033 validator stage.

### 2. `confidence_source` discriminator enables incremental migration

`Edge` gains a `confidence_source` field — `# axis: bounded-enum`, values `evidence_derived | emitter_constant | composite`:

- `evidence_derived` — confidence came through `derive_confidence(...)`.
- `emitter_constant` — a hardcoded producer constant (the legacy state of the ~566 sites).
- `composite` — confidence still carries blended ranking adjustment (transitional; eliminated by ruling 3). **Retired 2026-10-28 (WI-daruz):** no producer ever stamped it, and it is no longer a legal value. ADR-0057 §13 has since added `corroborated`, so the live set is `evidence_derived | emitter_constant | corroborated`, compared everywhere through the `ir.CONFIDENCE_SOURCE_*` constants.

The discriminator lets the ~566 hardcoded emitter constants migrate incrementally — each producer flips to `evidence_derived` as it adopts the derivation layer, with no flag-day — and makes the guarding property test expressible: **no emitter may produce a single constant confidence value across >100 edges without declaring `confidence_source=emitter_constant`.** The test fails any producer that silently re-grows a flat constant while claiming derivation.

### 3. Ranking separation: adjustments relocate INTACT to `rank_score`

The ranking adjustments move, unchanged in formula and magnitude, to a separate `rank_score` field; published `confidence` stops absorbing them:

- `linkers/type_hierarchy.py`: the `1/sqrt(N)` fan-out dampener and the 0.30 test-override penalty.
- `entrypoints.py`: the multiplicative penalties, the library-export demotion, and the in/out-degree connectivity boosts.

Entrypoint sorting (`entrypoints.py::MIN_ENTRYPOINT_CONFIDENCE`) and `MIN_ENTRYPOINT_CONFIDENCE` filtering re-key from `confidence` to `rank_score`. **The ruling explicitly requires the ranking signal survive relocation unchanged**: these adjustments encode hard-won bakeoff fixes — the forgejo Go-export demotion, the DMD test-`main()` penalty, the gemini-cli telemetry-export carve-out are named in the code comments — and regressing them is out of scope. `rank_score` initializes from detection confidence and accumulates the same adjustments the confidence field accumulates today; only the field name changes for the ranking consumer. Edges/entrypoints whose producers have not yet separated continue publishing `confidence_source=composite` until their migration PR lands.

The order among entrypoints of equal `rank_score` and the entrypoint cap's choice among them are not part of the formula this ruling freezes. Equal scores order by the entry's kind first: a package's declared executable (`package_executable`: a package.json `bin`, a Cargo `[[bin]]`, a pyproject `[project.scripts]` entry), then the rest of the program start role (`entrypoints.PROGRAM_START_KINDS`, the program-start role of the entrypoint-kind registry: `main_function`, `main_guard`, `electron_main`), then routes and every other kind. Then by detection `confidence`, then language weight, then effective out-degree, then path, start line, name and symbol id. A cap that cuts through a group of equal scores deals its slots round-robin across source files. The route-label dedup and the connectivity fallback choose by the same order, and the sketch's per-group share of the Entry Points budget deals its tied lines across files as the cap does.

*Amended 2026-11-19 (owner ruling 2026-11-19, recorded on WI-fupap-titip-dipar-dajij-hifih-rinus-sujip-punim).* The paragraph above replaced this one, in force from 2026-11-16 (WI-mapaj-mirig-guhon-mavav-bujis-madaj-tuguh-fivuz): "equal scores order by detection `confidence`, then language weight, then effective out-degree". Why: ruling 1 makes `confidence` detection reliability only, and the literals it orders by were never set as a ranking key. With confidence first, a convention `main` (0.80, a value chosen as "lower than framework patterns", that is, for ranking) sorted after every framework route (0.90 / 0.95) among the entries saturated at 1.0. Measured on 23 repositories, a program's `main` left the top 3 of the list on six of them (prometheus `cmd/prometheus/main.go` from position 0 to 48, podman `cmd/podman/main.go` from 1 to 83). Confidence stays a tie key, after the kind. In the same change the per-language confidence of a convention `main` was re-derived from detection evidence (spec §8, confidence tiers).

*Amended 2026-11-21 (audit 0027, owner ruling recorded on WI-holud-gurik-tupol-dozor-hodoh-kulag-duluj-nuzak).* The program-start list above named a third kind, `cli_main`. No detector had produced it since #331 removed its detector, so no entry ever carried it; it was removed from `EntrypointKind`, the program-start set and the schema at `SCHEMA_VERSION` 0.22.0. The order is otherwise unchanged.

*Amended 2026-11-21 (ADR-0063, WI-giron; owner ruling recorded on WI-holud-gurik-tupol-dozor-hodoh-kulag-duluj-nuzak).* The program-start set is no longer written out: it is the program-start role of the entrypoint-kind registry, which the owner ruled to be a manifest's executable, the convention main, `main_guard` and `electron_main`. `electron_main` joins rank 1; before, it was a program start to the sketch alone. Rank 0 reads the kind `package_executable`, which took a manifest's executables off `cli_command` at `SCHEMA_VERSION` 0.22.0; until then it read `meta.evidence_type == "manifest_declared"`, because the kind could not say "the package's executable" (ADR-0028: `evidence_type` names the pathway, not the category).

*Amended 2026-11-21 (audit 0027, WI-fasij; owner ruling recorded on WI-holud-gurik-tupol-dozor-hodoh-kulag-duluj-nuzak).* `main_function` in rank 1 is the convention main and a framework type the runtime starts as the program (IOApp, ZIOApp, SwiftUI `App`, an app delegate). A server's application object (a Flask or FastAPI `app`, a Tornado `Application`) and the Verilog top module, which detection had filed under `main_function` and so ranked with the mains, are now `hosted_application`, ranked with routes (rank 2). Their `confidence` (0.90) and `rank_score` formula are unchanged; only their place among ties moves.

`rank_score` is a numeric field (not axis-governed vocabulary); `confidence_source` carries the bounded-enum axis declaration per ADR-0024.

### 4. `quality.score` / `quality.reason` are deleted via a one-version deprecation window

Verified vacuous (pure function of `(confidence, is_resolved, derived_from)`; `score == round(clamped confidence, 3)` on 110,533/110,533 edges; `ir.py::Edge`), `quality.*` is removed rather than repaired or repurposed:

- **Deprecation release (N):** `quality` continues to be emitted, marked deprecated in the spec and schema with a pointer to `confidence` + `confidence_source` + `is_resolved` as the replacement surface.
- **Removal release (N+1):** `_derive_edge_quality`, the `__post_init__` population (`ir.py::__post_init__`), the serialization (`ir.py::__post_init__`), and the `quality` field itself are deleted. Schema bump accordingly.

The `reason` vocabulary is not migrated anywhere: its mechanism-encoding job is already done better by `evidence_type` (ADR-0028) and `derived_from`, and its tier-encoding pretense was false (WI-humok).

### 5. Spec reconciliation is two-stage

- **Stage A (immediate truth-telling; no code prerequisites):** delete the fictional `EVIDENCE_CONFIDENCE_MATRIX` block (spec §12); withdraw the unimplemented 0.30-default MUST (spec §12 and spec §12). The spec stops asserting normative requirements against a model it simultaneously discloses as unimplemented. Stage A precedes everything else in this ADR.
- **Stage B (after rulings 1–3 land):** regenerate the per-evidence-type confidence table **from the registry** (the `EvidenceTypeSpec` `base_confidence`/range data), in the same generated-docs pattern as the concept-axes docs. The spec's table becomes a projection of the code's single source of truth, not parallel prose.

### 6. A resolver's match quality interpolates within the pathway band (2026-10-15)

*Problem.* Ruling 1 derives one base per inference pathway, but many analyzers also know *how well* the callee name resolved: `NameResolver` / `ListNameResolver` (`symbol_resolution.py`) return a `LookupResult.confidence` of 1.0 for an exact match, 0.90 for a path-hint match, 0.85 for a suffix match and `0.70 / sqrt(n)` for an ambiguous match among `n` candidates (a pick they make only in a `variants` registry or under `allow_ambiguous`: a tie with nothing in the caller's file to back it is unresolved, see `symbol_resolution.py`). About 35 producers folded that score in as `confidence=<BASE> * lookup_result.confidence`, each with its own `<BASE>` (0.6–0.95). That shape is outside the derivation layer, and its exact-match value is the producer's private constant, not the pathway base: `c.py` emitted `0.95 × 1.0` on `ast_call_direct` (band ceiling 0.85), which is 31 of the 42 self-tree violations INV-zatug-gofaj-hodub-basig-gurob-faliv-nudok-jomum recorded. Its ambiguous values fall *below* the band floor too: `0.85 × 0.70/sqrt(4) = 0.30` against an `ast_call` floor of 0.40.

*Ruling.* A producer that has a resolution-quality score passes **only the score** (`Edge.create(..., resolution_score=s)`, `0 ≤ s ≤ 1`), and the derivation layer computes

    confidence = low + (base − low) × s

where `base` is the pathway's registered `base_confidence` and `low` is the pathway's band floor: `base_confidence_unresolved` for the `is_resolved`-conditioned pathways (`ast_call`, `ast_call_direct`, `macro_expansion`), and the analyzer floor 0.30 for every other seeded pathway. The resulting edge carries `confidence_source="evidence_derived"`.

- An exact match (`s = 1.0`) gets the pathway base, which is what a producer that passes nothing gets today.
- Ambiguity moves the value toward the floor and never below it, so the result is always in band (`confidence_within_band`).
- Ordering is preserved: a better match never scores lower than a worse one on the same pathway.
- The band is read from the registry, so a re-seeded base moves every interpolated value with it.

*Which pathways take a score.* Every seeded pathway. Fourteen pathways whose only producers passed `<base> × grade` had no seeded base. The implementation seeded twelve of them at their producers' exact-match base (`evidence_types._CONFIDENCE_SEEDS`, marked "ADR-0039 ruling 6"). The other two were pending-classification placeholders (`ast_call_namespace`, `qualified_call`), unseeded and caller-valued until their cluster-D audit; `ast_call_namespace` never had a producer and left the registry on 2026-11-29 (ADR-0064, open question 3). The `is_resolved`-conditioned call pathways interpolate between their two registered bases. The other seeded pathways that resolve a name (`ast_new`, `ast_method_inferred`, `method_reference`, `message_send`, `function_pointer`, …) interpolate between 0.30 and their base. A pathway with no seeded base has no band, so passing a score on it is an error. Passing both `confidence=` and `resolution_score=` is an error. Passing a score on an edge created with `is_resolved=False` is also an error, because the score describes a resolution that did not happen.

*Composite scores.* A producer whose resolution quality has more than one factor combines them into the one score before passing it. One example is C++'s arity-mismatch factor multiplied with the lookup score. The score is any match quality in [0, 1]; it is not limited to `LookupResult.confidence`.

*Rejected: plain `base × score`.* It is what the 35 producers did. It leaves the band whenever `base × score < low`, as in `0.85 × 0.70/sqrt(4) = 0.30` on `ast_call`, whose floor is 0.40. It also keeps a private `<BASE>` per producer, which is the per-emitter constant ruling 1 removed.

*Caller-valued sites.* After this ruling, an analyzer edge on a seeded pathway gets its confidence from the derivation layer in one of two ways: the producer passes nothing, or it passes a `resolution_score`. This replaces the §12 sentence "dynamically-computed sites fall back to the caller's value". Branch-tier constants (`0.9 if fallback else 0.8`) are migrated to one of three forms:

1. A resolution score, when the tiers express resolution quality.
2. Separate registered evidence types, when the tiers are different inference routes.
3. An explicit `confidence=` kept on the line, with a `# ADR-0039 caller-valued: <reason>` comment, when the value encodes context the registry cannot express.

The static confidence-site check (`scripts/check-confidence-sites`, WI-vosif-fajoj-hukam-tatav-zukok-runaf-tupid-durut) lists every remaining caller-valued site. That list is the record, so this ADR does not copy it. Linker edges are caller-valued by design (ruling 7), and pathways with no seeded base keep the caller's value because they have no band.

### 7. A linker edge is judged by the §12 linker range, not by the analyzer band (2026-10-15)

Spec §12 already defines **linker edge confidence** as its own category: match quality (literal vs. dynamic, naming convention vs. annotation), with a range of 0.40–0.95. Analyzer edges are a separate category with per-pathway bands. A linker edge declares an `evidence_type` because the field names its inference pathway (ADR-0028), but **the analyzer band of that evidence type does not apply to it**. A linker edge is in range when `0.40 ≤ confidence ≤ 0.95`. For example, a GraphQL resolver edge at 0.9 on `ast_call_direct` is in range, while an analyzer edge at 0.9 on `ast_call_direct` is over the 0.85 ceiling. An edge counts as a linker edge when its producing pass, read from `Edge.origin`, is a registered linker pass. The file path is not used.

This **supersedes INV-zatug-gofaj-hodub-basig-gurob-faliv-nudok-jomum's July 2026 agent ruling**, which moved the websocket linker onto the analyzer band. That ruling applied the analyzer band to a linker. The two categories measure different quantities: an analyzer band bounds what an inference pathway can establish, while a linker's score grades how well two ends matched.

### 8. On a bare call pathway the resolved base follows the resolution mark (2026-11-29)

*Problem.* `ast_call` and `ast_call_direct` say only that a call expression was read. How sure the choice of its target is depends on what scoped that choice, which is `Edge.resolved_by` ([ADR-0064](0064-shared-call-resolution.md), audit 0030), not the pathway. With one resolved base per pathway, a call bound to the enclosing type's own method and a call bound to the only function of that name in the repository both published 0.85. The second answer to "how was it bound" lived in eight more `evidence_type` values (`ast_method_this` 0.95, `ast_call_this` 0.90, ...), each with its own base, which is why they could not fold into `ast_call` (ADR-0028's direction) without moving a confidence.

*Ruling (owner, 2026-11-29, recorded on WI-bakiv-fuzid-bizuh-fokot-bunuk-laniz-mafik-boruz).* On the two bare call pathways (`evidence_types.BARE_CALL_PATHWAYS`), a RESOLVED edge whose confidence is derived takes its base from its mark (`confidence.MARK_BASE`): `own_type` 0.95, `receiver_type` 0.90, `name` 0.70; every other mark, and an edge whose collapsed call sites disagree, keeps the pathway's 0.85. The band of ruling 6 tops at the same base, so a graded bind interpolates between the pathway's unresolved base and its mark's base. A confidence a producer STATES is not replaced (the inherited-calls linker's 0.90 / 0.85 / 0.80 / 0.70, the name linker's 0.70, Solidity's 0.90). No other pathway reads the mark: `ast_new` says a constructor was named, and its 0.95 stands whatever scoped the type. An unresolved edge has no mark and keeps the unresolved base.

*What it changes.* `Edge.create`, finalize's re-derivation, the band check (`confidence_within_band`, `spec_validator`) and the constant-confidence guard take the mark. The magnet check's default threshold moves from 0.80 to 0.70 (`receiver_blind_magnets.DEFAULT_MIN_CONFIDENCE`), the base of an exact bind by name, so that a bind by name stays under the check. The static site check (`scripts/check-confidence-sites`) does not know a site's mark and keeps the pathway band. `confidence_model` is `hypergumbo-evidence-v2.3`. The measurement is in ADR-0064.

## Alternatives considered

1. **Composite stays published, with `base_confidence` alongside.** Keep the blended value as the headline `confidence` and add a secondary evidence-derived field. Rejected: the headline field keeps two meanings forever, every existing consumer keeps reading the blend, and range validation is only possible on the secondary field — the documented contract stays unenforceable exactly where consumers look.
2. **Pure confidence, drop the adjustments.** Make `confidence` pure and simply delete the ranking boosts/penalties. Rejected: knowingly regresses bakeoff-won entrypoint ranking (forgejo, DMD, gemini-cli cases). The adjustments are correct *as ranking signal*; the defect is the field they live in, not their existence.
3. **Repurpose `quality.*` as the ranking home.** `quality.score` becomes `rank_score` in place. Rejected: a semantic rename-in-place — old consumers that learned `quality.score ≈ confidence` would silently misread the repurposed field as reliability. A dead field is deleted; a new quantity gets a new name.

## Consequences

### Positive

- `confidence` means one thing, the spec's range table becomes registry-backed and validator-enforceable (ADR-0033), and the 1.0-above-ceiling / 0.094-below-floor violations become detectable defects instead of definitional ambiguity.
- The 0.85-by-omission pathology ends: an unexamined dataclass default stops being the modal "evidence-derived" value on ~41.7k edges.
- Bakeoff-won ranking behavior is preserved verbatim under its honest name; future ranking tuning no longer corrupts the reliability signal.
- One IR concept (`quality.*`) is deleted outright — net schema shrinkage in a release series that mostly adds fields.
- `confidence_source` makes migration state machine-readable, so "how much of the graph is actually evidence-derived yet" is a query, not an audit.

### Negative

- Two new Edge-adjacent fields (`confidence_source`, `rank_score`) and one schema-visible deletion (`quality`) across a one-version window: consumers of `quality.score` must move during release N.
- ~566 emitter sites eventually touched. Mitigated by incrementality: `emitter_constant` is a legal declared state, so the migration is monotone, not flag-day.
- Published confidence values shift for any edge whose registered base confidence differs from its old hardcoded constant, and entrypoint `confidence` stops matching the old sort order (which `rank_score` now reproduces). Downstream thresholds tuned against blended values need one recalibration pass.

### Neutral / acknowledged

- This ADR fixes *where* ranking signal lives, not *whether the formulas are optimal* — re-tuning the dampener or boosts stays ordinary bakeoff work, now decoupled from the reliability contract.
- WI-lutad closes only jointly: the 18,388 `naming_convention`-at-1.0 half is a containment-producer fix under ruling 1's range enforcement; the entrypoint-tier half is ruling 3.
- Contextual adjustments that are genuinely *evidence-strength* signals (e.g., the message_queue cross-language −0.1 noted in ADR-0031) remain legal inputs to detection confidence; the line drawn here is detection evidence vs. ranking policy, not "constants vs. arithmetic."

## Tracker items

| Item | Role |
|---|---|
| `INV-suvil-jojoh-gifib-zirig-famom-sorim-tarar-hojok` | The violated invariant: confidence hardcoded per emitter, not evidence-derived. Rulings 1–2 are its structural fix. |
| `META-ruhob-lubob-matip-vinol-duzab-nafom-tikas-vajur` | Root-cause family umbrella ("edge confidence is a hardcoded per-emitter constant"); this ADR is the family's decision record. |
| `WI-fuhof-nizos-zofok-lotot-sadah-famar-novor-vunag` | Confidence not a function of evidence_type (4–5 distinct constants per type); closed by the ruling-1 derivation layer. |
| `WI-botif-kufat-nunal-havuh-mikit-lulof-hulud-fukid` | type-hierarchy `dispatches_to` edges down to ~0.094 below every floor; closed by ruling 3 (dampener moves to `rank_score`). |
| `WI-lutad-huhaj-kuvak-vonis-vifut-fadig-jivim-sibut` | 18,388 linker edges at 1.0 above ceiling + 81/104 entrypoints below floor; closes jointly via rulings 1 and 3. |
| `WI-dojor-rajaf-bajos-hifan-lilos-sikuj-todaj-horod` | Undocumented in-degree boost at `entrypoints.py::detect_entrypoints`; resolved by ruling 3 (relocation) + ruling 5 Stage B (documentation from truth). |
| `WI-humok-nisaj-pilov-daboz-tunup-jikaf-garam-nobur` | `quality.reason` taxonomy undocumented and mis-named; closed by ruling 4 deletion. |
| `WI-riguh-kogar-zasol-fobos-volin-valum-nujik-sobiv` | `quality.score` rounding divergence on 257 edges; mooted by ruling 4 deletion. |
| `WI-famiv-gumof-banod-vitid-majut-nadik-hunad-zafod` | Umbrella for the out-of-band producer audit whose findings led to rulings 6 and 7. |
| `WI-tagov-nokih-jatug-forat-fofun-zavij-gador-rikav` | This amendment (rulings 6 and 7) and the matching spec §12 text. |
| `WI-himod-jojof-jujok-gitus-habiz-pasug-javun-tunam` | Ruling 6 at `Edge.create` (`resolution_score`), plus migration of the `base × resolver` producers. Drains INV-zatug-gofaj-hodub-basig-gurob-faliv-nudok-jomum. |
| `WI-nibar-pusas-hikan-notur-kulof-rurub-mibag-fojug` | Ruling 7 in the band check: linker edges are checked against 0.40–0.95. |
| `WI-midoj-nasiz-jufot-milin-mivup-mofav-giduz-parif` | The out-of-band literal confidences at analyzer sites. |
| `WI-lapun-rudor-butun-zaguv-dozot-mamab-rozuz-dikap` | Branch-tier computed sites migrated to the ruling-6 forms, or justified as caller-valued. |
| `WI-vosif-fajoj-hukam-tatav-zukok-runaf-tupid-durut` | `check-confidence-sites`: the static ratchet that lists the caller-valued sites. |

## References

- Strategy document: `~/hypergumbo_lab_notebook/correctness_strategy_06102026.md` (confidence-evidence-derivation family, fixes F1/F2/F3/F4/F6) and its raw workflow result JSON.
- Code: `ir.py::Edge.create` (0.85 default), `ir.py::Edge` (quality derivation), `evidence_types.py::EvidenceTypeSpec`, `linkers/type_hierarchy.py::link_type_hierarchy`, `linkers/containment.py::_find_parent`, `entrypoints.py::detect_entrypoints`.
- Spec: `docs/hypergumbo-spec.md` §12 — range table (:1155-1161), self-disclosure (:1165), fictional matrix (:1169-1208), repeated MUST (:1797).
- ADR-0024 (axis declaration for `confidence_source`), ADR-0028 (evidence-type registry extended here), ADR-0033 (validator stage hosting the range checks), ADR-0037 (`is_resolved` semantics read by the deleted quality derivation).
