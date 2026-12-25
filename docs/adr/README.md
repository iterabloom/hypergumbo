<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Architecture Decision Records

This directory contains the project's ADRs, documenting significant design decisions with context, rationale, and consequences.

## Index

| ADR | Title | Status | Date |
|-----|-------|--------|------|
| [0001](0001-portable-agent-instructions.md) | Portable Agent Instructions | Accepted | 2025-12-20 |
| [0002](0002-test-dependency-handling.md) | Test Dependency Handling | Accepted | 2025-12-27 |
| [3aaa](3aaa-architectural-analysis-and-revision-plan.md) | Architectural Analysis and Revision Plan | Partially superseded by 3bbb/3ccc; core in force | 2026-01-07 |
| [3bbb](3bbb-linker-subcategory-restoration.md) | Linker Subcategory Restoration (extends 3aaa §2.4) | Implemented | 2026-04-16 |
| [3ccc](3ccc-usage-context-patterns.md) | Usage Context Patterns (extends 3aaa) | Implemented | |
| [0004](0004-file-taxonomy.md) | File Taxonomy: Tier and Role Classification | Accepted | 2025-01-14 |
| [0005](0005-sketch-budget-allocation.md) | Sketch Budget Allocation and Section Composition | Partially superseded by ADR-0039 (entrypoint selection — in effect) | 2025-01-15 |
| [0006](0006-variable-type-inference.md) | Variable Type Inference for Method Call Resolution | Accepted | 2025-01-21 |
| [0007](0007-import-tracking-for-call-resolution.md) | Import Tracking for Cross-File Call Resolution | Partially superseded by ADR-0064 (§Decision, language by language) | 2026-01-22 |
| [0008](0008-autonomous-governance-and-vendor-agnostic-hooks.md) | Autonomous Governance and Vendor-Agnostic Hooks | Accepted | 2026-01-24 |
| [0009](0009-feature-focused-bakeoff.md) | Feature-Focused Bakeoff Suite (DEEP mode) | Accepted | 2026-01-30 |
| [0010](0010-modular-packages-and-smart-testing.md) | Modular Packages and Smart Testing | Implemented | |
| [0011](0011-scoped-coverage-and-green-baseline.md) | Scoped Coverage and Green Baseline Tracking | Implemented | |
| [0012](0012-pass-unification-and-multi-fidelity.md) | Pass Unification and Multi-Fidelity Architecture | Partially superseded by ADR-0057 (§Step 3); Step 1 implemented; Step 2 design target | |
| [0013](0013-structured-tracker.md) | Structured Tracker | Accepted | 2026-02-13 |
| [0014](0014-generalized-symbol-identity.md) | Generalized Symbol Identity (stable_id / shape_id) | Superseded by ADR-0035 (2026-11-15); stub, its other rules are in the spec and `vendor-sync.md` | 2026-02-20 |
| [0015](0015-dataflow-access-modes.md) | Dataflow Access Modes on Edges | Accepted — partially superseded by ADR-0038 (emission guidance only) | 2026-03-15 |
| [0016](0016-io-boundary-analysis.md) | I/O Boundary Analysis and Security Claim Verification | Accepted | 2026-03-18 |
| [0017](0017-taint-zone-dataflow.md) | Taint-Zone Dataflow Analysis | Partially superseded by ADR-0037, ADR-0038 | 2026-03-22 |
| [0018](0018-transcript-sync-and-playbook-injection.md) | Vendor-Agnostic Transcript Sync and LLM-Driven Playbook Injection | Accepted | 2026-03-29 |
| [0019](0019-remote-access-transport.md) | Remote Access Transport | Accepted — amended 2026-10-17: Part A server side implemented (tracker v0.2.0); web frontend re-scoped to a Yjs-backed document (BlockSuite dropped), not built; native client absent; Part B not started | 2026-03-30 |
| [0020](0020-tui-screenshot-annotation-and-inline-preview.md) | TUI Screenshot Annotation and Inline Preview | Accepted — partially implemented: Part 1 (annotation) shipped in tracker v0.2.0; Part 2 (inline preview) not wired | 2026-03-30 |
| [0021](0021-tracker-federation.md) | Tracker Federation | Proposed | 2026-03-30 |
| [0022](0022-language-profile-registry.md) | Per-Language Configuration Surface and Language Profile Registry | Partially superseded by own evolution (by-language half deferred) | 2026-04-10 |
| [0023](0023-edge-type-relationship-not-endpoints.md) | Edge Type Names the Relationship, Not the Endpoints | Accepted (§6 fold complete 2026-07-21) | 2026-04-29 |
| [0024](0024-axis-declaration-template.md) | Axis Declaration Template for Multi-Value Fields | Accepted — OQ1 partially superseded by ADR-0038 | 2026-04-30 (updated 2026-05-02) |
| [0027](0027-symbol-kind-language-construct-only.md) | Symbol.kind Names the Source-Language Syntactic Construct | Accepted (Phases 1–4 complete) | 2026-05-02 |
| [0028](0028-evidence-type-inference-pathway-only.md) | Edge.evidence_type Names the Inference Pathway | Accepted — §sibling-field superseded by ADR-0037 | 2026-05-02 |
| [0029](0029-cross-language-inherited-call-linker.md) | Cross-Language Inherited-Call Linker | Accepted | 2026-05-25 |
| [0030](0030-prov-vocabulary-mapping.md) | PROV Vocabulary Mapping for Behavior Map Provenance | Accepted | 2026-05-27 |
| [0031](0031-symbol-language-reshape.md) | Symbol.language Reshape — discovery_language and protocol_origin Typed Fields | Accepted | 2026-05-30 |
| [0032](0032-canonical-name-fingerprint-reshape.md) | canonical_name and fingerprint Reshape — display_label and qualified_name Typed Fields; Format 1 Fingerprint Demolition | Accepted | 2026-05-31 |
| [0033](0033-spec-vs-data-validator-stage.md) | Spec-vs-Data Validator Stage | Accepted | 2026-05-31 |
| [0034](0034-id-construction-discipline.md) | ID-Construction Discipline | Accepted — partially superseded by ADR-0037, ADR-0036; core factory discipline in force | 2026-06-01 |
| [0035](0035-stable-id-v6-identity-contract.md) | stable_id v6 Identity Contract | Accepted | 2026-06-10 |
| [0036](0036-node-id-grammar-v2.md) | node.id Grammar v2 | Accepted — Decision/Enforcement only partially landed | 2026-06-10 |
| [0037](0037-edge-resolution-semantics.md) | Edge Resolution Semantics | Accepted — Implemented (all rulings 1–5; ruling 4 landed 2026-07-02) | 2026-06-10 |
| [0038](0038-access-mode-contract.md) | The access_mode Contract | Accepted | 2026-06-10 |
| [0039](0039-confidence-separation.md) | Confidence Separation | Accepted — Implemented (all five rulings) | 2026-06-10 |
| [0040](0040-evidence-field-descope.md) | Evidence-Field Descope | Accepted | 2026-06-10 |
| [0041](0041-supply-tier-purity.md) | Supply-Chain Tier Purity | Accepted | 2026-06-10 |
| [0042](0042-survey-rename.md) | Survey Rename | Accepted | 2026-06-10 |
| [0043](0043-stage-ordering-contract.md) | Stage-Ordering Contract for `run_behavior_map` | Accepted | 2026-06-12 |
| [0044](0044-synthesis-mechanisms-are-synthetic-pass-ids.md) | Symbol-Synthesis Values Are Synthetic Pass IDs (WI-kadop field-split withdrawn) | Accepted | 2026-07-01 |
| [0045](0045-user-config-and-backend-trust.md) | User Configuration and Backend Trust Are Separate Stores | Accepted | 2026-08-23 |
| [0046](0046-two-axis-taint-precision.md) | Two-Axis Taint Precision — Correctness and Usefulness | Accepted | 2026-08-27 |
| [0047](0047-catalogue-scope-and-user-visible-homes.md) | Catalogue Scope, and Where a User's Catalogue Data Lives | Accepted | 2026-08-27 |
| [0048](0048-taint-precision-benchmark-frame.md) | The Taint-Precision Benchmark — Equal Allocation, Declared Frame, Pinned SHA | Accepted | 2026-08-28 |
| [0049](0049-deferred-crossings-are-disclosed-not-minted.md) | A Deferred Crossing Is Disclosed, Not Minted (extends ADR-0016) | Accepted | 2026-08-29 |
| [0050](0050-io-boundary-axis.md) | The I/O-Boundary Axis | Accepted | 2026-09-01 |
| [0051](0051-module-key-axis.md) | The Module-Key Axis | Accepted | 2026-09-01 |
| [0052](0052-taint-refutation-is-confirm-only.md) | Taint Refutation Is Confirm-Only — the escape-closing goal is retired (supersedes ADR-0017 §3a removal-coverage ambition) | Accepted | 2026-09-09 |
| [0053](0053-accessor-name-typing-and-its-disclosure.md) | A Declared Relation-Accessor Name Types the Module Slot, and Says That It Did (amends WI-gulaz's implementation docstring clause) | Accepted | 2026-09-10 |
| [0054](0054-pass-silence-candidates-unresolved.md) | `candidates_unresolved` — splitting the pass-silence residue (a pass that found its construct and resolved none of it is not "did not say why") | Accepted | 2026-09-16 |
| [0055](0055-linker-activation-tightening-refused.md) | Linker activation tightening is refused, on measurement (criterion + blocking precondition + three triggers; no linker currently qualifies) | Accepted | 2026-09-16 |
| [0056](0056-pass-silence-producerless-values.md) | The four producerless pass-silence values — three are mis-hosted on `AnalysisRun`, `prerequisite_absent` is kept and gated behind them | Accepted | 2026-09-16 |
| [0057](0057-attribute-level-coexistence.md) | Multi-backend coexistence at the attribute, not the record — one node/edge per declaration, every attribute a set of (value, provenance) pairs, a Phase-C merge pass, a per-record arbitration property with one `config.toml` default, a per-backend merge-anchor declaration; partially supersedes ADR-0012 §Step 3 | Accepted — implementation in progress (§10 producer contract landed, WI-hohuh) | 2026-09-18 |
| [0058](0058-callable-signature-axis.md) | The callable-signature axis — `Symbol.signature` retires a false `free-text` justification (ADR-0051's defect one field over), declares an axiom and two notions, and closes its nine value-parsing consumers behind a gate that fails on a tenth | Accepted | 2026-09-21 |
| [0059](0059-io-primitive-kind-axis.md) | The I/O-primitive-kind axis — `functions:` / `methods:` / `attributes:` say how a primitive is reached from its row's own module (instance / the module itself / read), never what an analyzer stamps; 18 literal consumer sites behind three predicates; a shrink-only ledger of the 91 rows it rejects | Accepted | 2026-09-23 |
| [0060](0060-non-boundary-taint-sinks.md) | Built-in taint sinks that are not I/O boundaries — `taint_sinks/` ships `code_execution` (eval/exec) and `dom_injection` (document.write) sinks; a gate refuses any row `io_primitives` could derive; claims over these zones are judged per language | Accepted | 2026-09-29 |
| [0061](0061-catalogue-tiers-for-every-family.md) | Four catalogue tiers — built-in, community, yours, in-repo — for every catalogue family; community and un-opted in-repo rows may add findings but never make a verdict cleaner; a row's tier travels in its file's `provenance:` line; in-repo catalogue data loads only on opt-in | Accepted — implementation in progress | 2026-09-29 |
| [0062](0062-tracker-live-document-layer.md) | Tracker live-document layer — a Yjs doc projected from the ops log and buffering live edits, never replacing it; only title, description and a draft discussion entry are live-editable, each committing as its existing op; stealth items are not projected; pseudonymous tokens in the doc, identities outside it; Yjs 13 + pycrdt on a guarded `/yjs` route in serve | Accepted | 2026-10-29 |
| [0063](0063-entrypoint-kind-axis.md) | The entrypoint-kind axis — every `EntrypointKind` has one role (program start, command, hosted application, request ingress, scheduled, reflective, library API, test, fallback); the tie order, the slice boost, request ingress, the sketch groups, the main dedup and the export demotion derive their sets from roles; a drift check rejects a hand-written set of kinds | Accepted | 2026-11-21 |
| [0064](0064-shared-call-resolution.md) | Shared call resolution — analyzers report call facts and one shared pass decides (a declaration index, a per-file import table, call facts on the unresolved edge, a resolver linker); unresolved beats a guess; `resolved_by` says what scoped the choice of a target. Records the owner's rulings of 2026-11-24, the 51-repository census and a blinded sample of 424 edges; the open decisions ruled 2026-11-29; every holder of a name kept and ties refused (2026-12-01) | Accepted (2026-12-01; built for the languages its rollout sections name) |
| [0065](0065-jank-churn-over-history.md) | `hypergumbo jank` — churn over git history along the first parent, each commit split into new code, churn and whole-file deletions; package rows that follow moves but never silently merge a split; `jank.json` with no author fields; joins to complexity, readability band, callers and tests kept as separate columns; the Textual view in its own `hypergumbo-tui` package | Accepted | 2026-12-04 |
| [0066](0066-signed-tracker-ops.md) | Tracker ops are signed by the account that wrote them (SSH signatures); root's anchor certifies each account's key as `person:` or `agent:`, verifiers trust only the anchor, CI reads it from forge settings; an op that fails is not applied and is reported; `off`/`warn`/`enforce`, with a person-signed manifest for ops written before signing; schemes are named and retired by manifest; root sets up and audits the keys with `htrac keys` | Accepted | 2026-12-13 |
| [0067](0067-tracker-person-and-agent.md) | The tracker's roles are person (acts on its own behalf) and agent (acts on a person's behalf); readers see "person" while the stored `by: human` keeps its spelling; an agent op names whom it is `for` (not recorded on old ops); read state is kept per reader | Accepted | 2026-12-13 |
| [0068](0068-split-suggest.md) | `hypergumbo split-suggest FILE` proposed parts for one long file for its reader (Louvain over the resolved same-file edges, a facade and a base for hubs); withdrawn before any release, after a blinded trial found no help to a coding agent | Withdrawn (2026-12-24); tombstone, the command is on branch `jgstern-agent/feat/split-suggest-archive` | 2026-12-16 |
| [0069](0069-social-assertions-and-evidence.md) | hypergumbo-social shares assertions, not authors: each overlay states where it applies (`applies_to`), separate signed evidence records carry observations apart from their author's conclusion, each reader installs by a local policy (following stays one input), discovery matches assertions to the repository locally; reputation, tokens, zero-knowledge proofs and consensus out of scope | Accepted, with its proposed answers (owner, 2026-12-20); being built in its rollout order | 2026-12-20 |

> ADR numbers 0025 and 0026 were filed under the ADR series in error and have been **reclassified as audit-findings documents** (per-value verdicts under existing law from ADR-0023 and ADR-0024, not new architecture decisions). They now live at [`docs/audits/0001-dispatch-publish-family.md`](../audits/0001-dispatch-publish-family.md) and [`docs/audits/0002-ipc-family.md`](../audits/0002-ipc-family.md). Stubs at the old paths are kept for URL-level discoverability but are not principles. The bucket boundary is documented in the next section.

> **ADR `0003` was a three-way number collision** — one base document plus two extensions, all filed as `0003`. Per the one-identifier-per-ADR rule (see *ADR lifecycle* below), they were renamed to share the `3` lineage while being uniquely addressable: **`3aaa`** (Architectural Analysis — the base), **`3bbb`** (Linker Subcategory Restoration — extends `3aaa` §2.4), and **`3ccc`** (Usage Context Patterns — extends `3aaa`). Bare `ADR-0003` citations were resolved to the specific file (mostly `3aaa`, the framework-patterns base).

## When to write an ADR vs an audit-findings document vs a survey

Three buckets, each with its own home:

- **Bucket 1 — ADR (`docs/adr/<NN>-<topic>.md`).** A load-bearing decision document. May have a substantial Context section that includes analysis, surveys, or comparisons of alternatives — those serve the decision. Use even when Context is long, as long as the deliverable is fundamentally a decision. The decision is the deliverable; the analysis is in service of it. Examples in this directory: ADR-0023 (axis principle), ADR-0024 (axis-declaration template), the ADR-3aaa/3bbb/3ccc lineage (decisions with substantial Context).
- **Bucket 2 — Audit-findings (`docs/audits/<NN>-<topic>.md`).** A record of per-value verdicts produced by applying an existing methodology (typically the [Fundamental Concept Audit](../../.agent/agent_playbooks_protocols_sops_skills/what-if-we-dont-know-what-the-fuck-we-are-talking-about-audit-aka-fundamental-concept-audit.md)) to a specific scope. Records case rulings under existing law, NOT new principles. Carries lifecycle states + structured YAML format per [`docs/audits/README.md`](../audits/README.md). Worked examples: [audit-findings 0001](../audits/0001-dispatch-publish-family.md), [audit-findings 0002](../audits/0002-ipc-family.md).
- **Bucket 3 — Survey/snapshot (`docs/surveys/<topic>.md` or `docs/architecture-snapshots/<date>.md`).** A catalog or point-in-time inventory with no associated decision. Pure descriptive — may *inform* a future ADR or per-value audit but isn't itself a decision or ruling. Worked example: [Symbol Emit-Site Coherence survey](../surveys/symbol-emit-coherence.md) (the audit that informed PR #3984, PR #3986, and ADR-0031). See [`docs/surveys/README.md`](../surveys/README.md) for the format.

**Bucket boundary**: *decision present?* → bucket 1, regardless of Context length. *No decision; per-value verdicts?* → bucket 2. *No decision; inventory/catalog?* → bucket 3.

**Bucket-1 self-justification guard.** Bucket 1 requires a load-bearing decision (a principle adopted, a template defined, an architectural change committed to). Context may be substantial in service of the decision, but the decision is the deliverable. If the deliverable is fundamentally a description with a "we should..." paragraph at the end, that's bucket 3 with weak decision content, not bucket 1.

## ADR lifecycle: status, supersession, and excision

ADRs here are **edited in place** as decisions evolve. Git history is the immutable record, so the *file* is kept current rather than accumulating superseded text behind banners. The governing goal: **no reader — human or LLM, full read or fragment — should be able to mistake superseded text for the current decision.** Traditional "ADRs are immutable, never edit" practice predates ubiquitous version control; here git provides the permanent trail, and the live file carries only what is true now plus pointers to where superseded pieces went.

### Status line — one form, at the top, greppable

Every ADR opens with a single `Status:` line right after the title, in one of these forms:

- `Status: Proposed` — proposed, not adopted.
- `Status: Accepted` — adopted (implementation may be partial).
- `Status: Implemented` — adopted and shipped.
- `Status: Superseded by ADR-NNNN (YYYY-MM-DD)` — fully replaced; tombstone the body (see below).
- `Status: Partially superseded by ADR-NNNN[, ADR-MMMM]` — some sections replaced; the rest remains authoritative.
- `Status: Mosaic — §A → ADR-X; §B → ADR-Y; §C in force; §D pending ADR-Z` — different slivers superseded by different successors (common for fast-churning topics like identity). The status line *is* the per-section map.
- `Status: Reclassified → <path>` — moved to another bucket; the file is a redirect stub.
- `Status: Withdrawn (YYYY-MM-DD)` — reversed with no successor; tombstone the body as for a full supersession, saying why.

The truth lives at the top. Never leave `Status: Accepted` up top with the real supersession buried in a mid-body amendment — a `grep` of the status line must not lie.

### Supersession is symmetric and by-number

Both endpoints name each other: the predecessor's `Status:` names the successor ADR number, and the successor carries a `Supersedes: ADR-NNNN (§sections)` line. The relationship must be greppable from *either* ADR. Do not record it only as one-sided prose ("amends ADR-XXXX").

### Excise the superseded body — don't banner it

Replace a superseded section's body with a one-line pointer to its successor — e.g. `> §2 (untyped-tier formula): superseded by ADR-0035 §1.` Do **not** retain the stale text under a "the following is superseded by…" banner: a fragment read ingests the stale text and never sees the banner. Still-current sections stay; pending ones keep a one-line "pending ADR-X" note. A mosaic ADR gets one pointer per superseded sliver, each naming its own successor.

### Tombstone vs delete

- **Tombstone** (default when an ADR is *fully* superseded): replace the whole body with the `Status:` line, a 2–4 sentence "what it decided / why replaced," and a `git show <sha>:<path>` pointer to the original. **Keep the file** — ADR numbers are stable addresses cited throughout the repo; deleting one dangles every reference.
- **Delete** (rare): only when an ADR is fully superseded *and* has zero inbound references repo-wide. Git preserves the content.

### Self-containment of the *decision*, not of all context

A successor must let a reader grasp the **current decision** without reading the superseded one. It need **not** duplicate durable, still-valid context (problem framing, alternatives) — reference it instead, provided the referenced content is itself current (not superseded). Before excising or tombstoning a predecessor, relocate any still-needed snippet a current doc points at; do not bloat the successor by absorbing the whole predecessor.

### One identifier per ADR

Each ADR has a unique identifier; number collisions are resolved by renaming the colliding files (git makes this safe) and rewriting their references, so a bare `ADR-NNNN` citation is never ambiguous. Disambiguating an ADR *file* this way is distinct from the cluster notation `<ADR-number><letter>` (e.g. `27A`) used for value sub-groups *within* an axis (see Common terms).

## Common terms

- **Axis** (or **concept-axis**) — a typing dimension along which every value of a multi-value field must be classified, governed by a one-sentence axiom. The hypergumbo IR has three (`Edge.edge_type`, `Symbol.kind`, `Edge.evidence_type`); the abstract framework for declaring one is [ADR-0024](0024-axis-declaration-template.md).
- **Cluster** — a sub-group of values within one axis, used to scope per-value audit and migration work. Identified as `<ADR-number><letter>` (e.g. `27A`, `28D`); the ADR-number prefix disambiguates clusters across axes (`Cluster 27D` and `Cluster 28D` are different things).
- **Audit-findings document** — a per-cluster verdict table filed at [`docs/audits/<NN>-<topic>.md`](../audits/), produced by applying the [Fundamental Concept Audit](../../.agent/agent_playbooks_protocols_sops_skills/what-if-we-dont-know-what-the-fuck-we-are-talking-about-audit-aka-fundamental-concept-audit.md) methodology. Records case rulings under existing law, not new principles. See [`docs/audits/README.md`](../audits/README.md) §"Concepts" for the longer treatment.

## Thematic grouping

**Analysis pipeline:** 0003, 0004, 0005, 0006, 0007, 0012, 0014, 0015, 0016, 0017, 0022, 0023, 0024, 0029, 0030, 0031, 0032, 0033, 0034, 0035, 0036, 0037, 0038, 0039, 0040, 0041, 0042, 0043, 0044, 0045, 0046, 0047, 0048, 0049, 0050, 0051, 0052, 0053

**Agent infrastructure and governance:** 0001, 0008, 0009, 0013, 0018, 0019, 0020, 0021

**Testing and packaging:** 0002, 0010, 0011
