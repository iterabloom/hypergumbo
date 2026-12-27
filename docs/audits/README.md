<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Audit-Findings Documents

This directory holds **audit-findings documents**: per-value verdict
tables produced by applying an existing methodology (typically the
[Fundamental Concept Audit
playbook](../../.agent/agent_playbooks_protocols_sops_skills/what-if-we-dont-know-what-the-fuck-we-are-talking-about-audit-aka-fundamental-concept-audit.md))
to a specific scope.

## Concepts

If you've arrived here trying to figure out what `Cluster 27D` or `Edge.evidence_type Cluster 28A` means in a commit message or changelog entry, start here.

### Concept-axis

A **concept-axis** (or just **axis**) is a typing dimension along which every value of a multi-value field must be classified. The hypergumbo IR has three:

- **`Edge.edge_type`** — names the *relationship* between an edge's src and dst (`calls`, `imports`, `extends`, …). Declared by [ADR-0023](../adr/0023-edge-type-relationship-not-endpoints.md).
- **`Symbol.kind`** — names the *source-language syntactic construct* the symbol represents (`function`, `class`, `module`, …). Declared by [ADR-0027](../adr/0027-symbol-kind-language-construct-only.md).
- **`Edge.evidence_type`** — names *how the analyzer concluded the edge exists* (`ast_call_direct`, `tree_sitter`, `naming_convention`, …). Declared by [ADR-0028](../adr/0028-evidence-type-inference-pathway-only.md).

Each axis has an axiom (a one-sentence rule for what belongs), a registry module under `packages/hypergumbo-core/src/hypergumbo_core/` (`edge_types.py` / `symbol_kinds.py` / `evidence_types.py`), and a drift linter that catches values which violate the axiom. The abstract framework for declaring an axis is [ADR-0024](../adr/0024-axis-declaration-template.md).

### Cluster

When an axis-declaration audit finds the field has accumulated more values than fit in one verdict pass (`Symbol.kind` reached 192 values; `Edge.evidence_type` reached 218), those values are grouped into **clusters** for per-group resolution. Each cluster ships its own audit-findings document and is migrated as its own work unit.

Cluster identifiers use the form `<ADR-number><letter>`:

- `27A`, `27B`, …, `27H` are the eight clusters of `Symbol.kind` (defined in ADR-0027 §3).
- `28A`, `28B`, `28C`, `28D` are the four clusters of `Edge.evidence_type` (defined in ADR-0028 §3).

The ADR-number prefix disambiguates across axes: `Cluster 27D` (Symbol.kind framework roles) is structurally different from `Cluster 28D` (Edge.evidence_type apex/peer call-construct). Bare-letter forms (`Cluster D`) appear in older commits and lab notes that predate this convention.

### Audit-findings document

An audit-findings document — the files indexed below — records the **per-value verdicts** for one cluster. Every distinct value the field takes within that cluster gets one of three verdicts:

- **CANONICAL** — the value belongs on the axis as-is. Keep it.
- **FOLD** — the value is real data but should be expressed as a canonical form plus a `meta[…]` qualifier. (E.g. `kind="event_publisher"` becomes `kind="function"` + `meta["framework_role"]="event_publisher"`.)
- **DEPRECATE-NO-FOLD** — dead vocabulary, no producer (or never had one). Remove.

Each row also carries a status (`UNRESOLVED` → `PRELIM_RESOLVED` → `RESOLVED`) tracking how far through the migration it is. The verdict trichotomy is defined in [ADR-0024 §"Family-audit verdict methodology"](../adr/0024-axis-declaration-template.md); the audit procedure that produces these documents is the [Fundamental Concept Audit playbook](../../.agent/agent_playbooks_protocols_sops_skills/what-if-we-dont-know-what-the-fuck-we-are-talking-about-audit-aka-fundamental-concept-audit.md).

## Filing convention

Audit-findings documents are **filed separately from ADRs** because
they record **case rulings under existing law** (the law being a
prior axis-declaration ADR), not new principles. The boundary is
described in [`docs/adr/README.md`](../adr/README.md) under "When to
write an ADR vs an audit-findings document."

> **Scope.** This format is shaped for **axis-conformance audits**:
> per-value verdicts from the CANONICAL / FOLD / DEPRECATE-NO-FOLD
> trichotomy applied to values on a declared axis. Audits with
> different verdict shapes (e.g., a single "no leak found" finding,
> or a vocabulary audit whose conclusions don't slot into the
> trichotomy) should propose a sibling format rather than shoehorn
> into this one.

## Index

| ID | Title | Axis | Status |
|----|-------|------|--------|
| [0001](0001-dispatch-publish-family.md) | Dispatch and Publish Family Classifications | `Edge.edge_type` | All RESOLVED |
| [0002](0002-ipc-family.md) | IPC Family Classifications | `Edge.edge_type` | All RESOLVED |
| [0003](0003-symbol-kind-cluster-a-language-constructs.md) | Symbol.kind Cluster 27A — Canonical Language Constructs | `Symbol.kind` | All RESOLVED |
| [0004](0004-evidence-type-cluster-a-canonical-inference.md) | Edge.evidence_type Cluster 28A — Canonical Inference Pathways | `Edge.evidence_type` | All RESOLVED |
| [0005](0005-symbol-kind-cluster-b-file-shape.md) | Symbol.kind Cluster 27B — File-Shape and Package-Shape Entities | `Symbol.kind` | All RESOLVED |
| [0006](0006-symbol-kind-cluster-g-build-config-shape.md) | Symbol.kind Cluster 27G — Build / Config-Shape Entities | `Symbol.kind` | All RESOLVED |
| [0007](0007-symbol-kind-cluster-h-long-tail.md) | Symbol.kind Cluster 27H — Domain-Specific Long Tail | `Symbol.kind` | All RESOLVED |
| [0008](0008-evidence-type-cluster-b-resolution-status.md) | Edge.evidence_type Cluster 28B — Resolution-Status Leakage | `Edge.evidence_type` | All RESOLVED |
| [0009](0009-symbol-kind-cluster-c-apex-peer.md) | Symbol.kind Cluster 27C — Apex/Peer Overloads | `Symbol.kind` | All RESOLVED |
| [0010](0010-symbol-kind-cluster-e-edge-label-kinds.md) | Symbol.kind Cluster 27E — Edge Labels Masquerading as Kinds | `Symbol.kind` | All RESOLVED |
| [0011](0011-symbol-kind-cluster-f-component-refs.md) | Symbol.kind Cluster 27F — Component References | `Symbol.kind` | All RESOLVED |
| [0012](0012-evidence-type-cluster-d-call-construct.md) | Edge.evidence_type Cluster 28D — Apex/Peer Call-Construct Overloads | `Edge.evidence_type` | All RESOLVED |
| [0013](0013-symbol-kind-cluster-d-framework-roles.md) | Symbol.kind Cluster 27D — Framework Roles | `Symbol.kind` | All RESOLVED |
| [0014](0014-evidence-type-cluster-c-framework-dispatch.md) | Edge.evidence_type Cluster 28C — Framework-Specific Dispatch | `Edge.evidence_type` | All RESOLVED |
| [0015](0015-symbol-kind-wi-zipis-drain.md) | Symbol.kind — WI-zipis producer-sweep drain (extension/filter/workflow/operator/assumption/list/map + structure→struct) | `Symbol.kind` | All RESOLVED |
| [0016](0016-resolver-openapi-rpc-family.md) | Resolver / OpenAPI / RPC Family Classifications | `Edge.edge_type` | All RESOLVED |
| [0017](0017-endpoint-shape-long-tail.md) | Endpoint-Shape Long-Tail Classifications | `Edge.edge_type` | All RESOLVED |
| [0018](0018-symbol-kind-type-family-abstract-predicate.md) | Symbol.kind Type Family — the abstract-type predicate | `Symbol.kind` | All RESOLVED (no fold; remedy is a consumer predicate layer) |
| [0019](0019-backend-agreement-rust-aardvark-dns.md) | Backend agreement — `rust` (tree-sitter) vs `rust_analyzer` on the recorded aardvark-dns fixture | backend agreement (sibling format, `kind: backend_agreement`) | Measurement (no verdict rows) |
| [0020](0020-recovery-linker-supersession-precision.md) | Which recovery passes may demote the stub they consumed (ADR-0057 §14.1) | linker supersession grant (sibling format, `kind: linker_supersession_precision`) | GRANTED / REFUSED, per pass |
| [0021](0021-logging-family.md) | The `logging` family — is a standard-stream write `logging` or `ipc_send`? | io-boundary membership (sibling format, `kind: io_boundary_membership`) | `logging` / `ipc_send` CANONICAL, redefined by medium; 7 rows moved |
| [0022](0022-inv-nular-remainder-sweep-tranche-3.md) | INV-nular remainder sweep, tranche 3 — catalogue rows checked against source | io-boundary row candidates (sibling format, `kind: io_boundary_row_candidates`) | Candidate list: tranche 3 6 ACCEPT / 3 HOLD; prior backlog 13 ACCEPT / 7 HOLD; no rows moved |
| [0023](0023-reader-census.md) | Reader census — write-only fields, keys, knobs and functions; producerless readers; vocabulary subsets; keep-with-trigger verdicts (WI-kosup) | reader census (sibling format, `kind: reader_census`) | Confirmed: 14 action items filed, 4 named decisions recorded |
| [0024](0024-build-target-supersession-precision.md) | May the build-target linker demote the console-script / bin placeholder it consumed (ADR-0057 §14.1)? | linker supersession grant (sibling format, `kind: linker_supersession_precision`) | GRANTED: 16 of 16 correct across 12 repositories |
| [0025](0025-js-module-supersession-precision.md) | May the JS module linker demote the import stub it consumed (ADR-0057 §14.1)? | linker supersession grant (sibling format, `kind: linker_supersession_precision`) | GRANTED, after three wrong routes were fixed: 6,792 resolutions over 7 repositories |
| [0026](0026-consumer-agreement.md) | Consumer agreement — facts two consumers derive separately, and where they disagree (WI-borib) | consumer agreement (sibling format, `kind: consumer_agreement`) | Confirmed: 17 facts, 12 derived separately and 5 through one helper (3 with side paths that disagree); 14 items filed, WI-vosop decided |
| [0027](0027-entry-point-kinds.md) | Entry-point kinds — `main_function` carries three concepts, and the five kind sets that read it (WI-holud) | concept leak pairs (sibling format, `kind: concept_leak_pairs`) | Confirmed: 9 pairs (4 DEPRECATE, 2 DOCUMENT, 2 KEEP WITH A TRIGGER, 1 already filed as WI-duzif); per kind (ADR-0024) 25 CANONICAL, 22 FOLD, 1 DEPRECATE-NO-FOLD, 1 not ruled, plus new `hosted_application`; owner ruled 2026-11-21; filed WI-jilik → WI-giron → WI-fasij (one PR, schema 0.22.0) and WI-rafop |
| [0028](0028-deleted-route-rows-triage.md) | The 28 deleted `route` rows — which constructs are detected elsewhere (WI-movur, first tranche) | deleted-row triage (sibling format, `kind: deleted_row_triage`) | Measured: 61 forms, 20 DETECTED, 10 PARTLY, 21 NOT DETECTED, 10 NOT A ROUTE; no rows moved |
| [0029](0029-deleted-rows-triage-remaining.md) | The other 136 deleted rows — what registers user code, and what detects it (WI-movur, second tranche) | deleted-row triage (sibling format, `kind: deleted_row_triage`) | Measured: 348 forms, 13 DETECTED, 66 PARTLY, 185 NOT DETECTED, 83 NO USER CODE, 1 not measured; 158 of the 251 open forms served by the same change |
| [0030](0030-call-target-resolution.md) | How a call's target was chosen — seven spellings of one question, none total (owner ruling 2026-11-24) | concept leak pairs (sibling format, `kind: concept_leak_pairs`) | Confirmed: 11 pairs (5 DEPRECATE, 3 DOCUMENT, 3 KEEP, one of them with a trigger); 39,223 of 95,105 resolved call edges on 28 repositories say nothing about how their target was chosen; one mark proposed and built (`resolved_by`, WI-hirol), folds per language (WI-gilip), filed WI-topit, WI-dolib, WI-marig |
| [0031](0031-receiver-facts.md) | What a stub says about its receiver — origin, type and position in nine keys; the origin has five partial homes (owner ruling 2026-12-02) | concept leak pairs (sibling format, `kind: concept_leak_pairs`) | Confirmed: 9 pairs (3 FOLD, 4 KEEP, 2 DOCUMENT) and 3 silent defects; a stub standing for several call sites states one site's receiver facts |
| [0032](0032-scip-typescript-site-resolution.md) | May the site-resolution linker demote the call stub it answered at its callee token (ADR-0057 §14.1)? | linker supersession grant (sibling format, `kind: linker_supersession_precision`) | GRANTED: 200 of 200 read correct over hocuspocus and nest; 5,648 of 5,649 tokens name their target, the other an aliased import |
| [0033](0033-instantiates.md) | What an object-creation edge points at — a type, an initializer, or both, chosen per language | concept leak pairs (sibling format, `kind: concept_leak_pairs`) | Confirmed: 4 pairs (2 DEPRECATE pending the owner's ruling on the edge shape, 1 KEEP WITH A TRIGGER, 1 DOCUMENT); 14,639 of 55,175 live `instantiates` edges on 21 trees point at an initializer; 6 silent defects filed (WI-rapul, WI-dogim, WI-dohoz, WI-hovul, WI-kuhoz, WI-losig) and the written record (WI-gotoz) |
| [0034](0034-tracker-by-field.md) | What the tracker's `by: human \| agent` names — authority, whose turn it is, and who wrote it, under one word (owner request 2026-12-13) | concept leak pairs (sibling format, `kind: concept_leak_pairs`) | Confirmed: 10 pairs (4 DEPRECATE, 3 DOCUMENT, 2 FOLD, 2 KEEP WITH A TRIGGER, some pairs carrying two); no site of about 80 reads the field as "is a person"; 2 defects confirmed by running (WI-lodap, WI-furub); a split into attribution, derived authority and per-reader conversation state proposed, names left to the owner |
| [0035](0035-forked-worker-contract.md) | The forked-worker contract — three names for a file's additions, and one method that also decides whether Pass 2 forks | concept leak pairs (sibling format, `kind: concept_leak_pairs`) | Partially confirmed: 6 pairs (2 DEPRECATE, 1 DOCUMENT, 3 KEEP WITH A TRIGGER); the opt-in to a forked pass is spelled four ways and the parity check reads three; no defect live today; filed WI-bulat |
| [0036](0036-catalogue-file-provenance.md) | A catalogue file's `provenance:` line — who wrote it, whether the reader trusts it, and whether its rows add or replace, under one word | concept leak pairs (sibling format, `kind: concept_leak_pairs`) | Confirmed: 6 pairs (3 DEPRECATE, 2 DOCUMENT, 1 KEEP WITH A TRIGGER); the line is asked five questions; deleting it as the messages advise replaces a shipped framework definition, and a misspelled value is trusted; filed INV-morid, INV-pogub, WI-homar, WI-ravol |

## Sibling formats

A document under `docs/audits/` declares what it is in the first
fenced YAML block: `kind: audit_verdicts` is the verdict-table format
below, checked by `scripts/check-audit-findings`; any other `kind` is a
sibling format the lint skips (`hypergumbo_core.audit_findings.declared_kind`).
Siblings:

- **`kind: backend_agreement`** — the per-attribute agreement table
  `hypergumbo backend-agreement` renders from a survey artifact's
  provenance slot (ADR-0057 §5). It is a *measurement*, not a verdict
  table: agreement means a value is uncontested, not that it is right.
  It is the only evidence that may change an arbitration default or
  license an `authoritative_for` declaration (ADR-0057 §10). Number it
  in this series; regenerate `0019` with
  `scripts/regenerate-backend-agreement-table`, which keeps the
  hand-written `## Reading` section.

- **`kind: io_boundary_membership`** — which catalogue ROWS belong to an
  io-boundary value ([ADR-0050](../adr/0050-io-boundary-axis.md)), rather than
  whether a value stays. The io-boundary axis is not one of the registries the
  `audit_verdicts` lifecycle predicates are bound to, and a membership answer
  is a list of row moves, not a per-value lifecycle. The block records each
  value's verdict and its medium definition, the moves, any kept asymmetry,
  and the adjacent defects filed rather than moved. First instance: `0021`.

- **`kind: io_boundary_row_candidates`** — a CANDIDATE LIST from a source
  check of catalogue rows (WI-vafad's sweep): each candidate carries its rows,
  the proposed boundary, worker agreement and a verifier verdict (ACCEPT /
  HOLD), with the rejected flags tabulated. Nothing moves in the document;
  each ACCEPT becomes its own fix item and pays ADR-0049 ruling 3 there.
  First instance: `0022`.
- **`kind: reader_census`** — a census of what NOTHING READS and what
  nothing PRODUCES (fields, meta keys, knobs, functions, consumer-side
  vocabulary subsets, keep-with-trigger verdicts), with one verdict per
  non-OK item (DELETE / WIRE / DECLARE EXTERNAL / KEEP WITH A TRIGGER THAT
  CAN FIRE). The document is the verdict summary; the per-item rows and
  scripts live in the lab notebook, and every action names a tracker item.
  First instance: `0023`.
- **`kind: consumer_agreement`** — for each DERIVED fact (is this test code,
  is it reached, how many files, which boundary a call crosses), every
  consumer that derives it, whether through one helper or separately, and
  for each separate pair the disagreements measured on real output, with one
  verdict per fact (SINGLE-SOURCE / PIN / RENAME / KEEP WITH A TRIGGER THAT
  CAN FIRE / OK). It is the layer above spec_validator's cross-field checks:
  two consumers of one IR, not two fields of one record. First instance:
  `0026`.
- **`kind: concept_leak_pairs`** — the Fundamental Concept Audit's own
  Step 6 output for a vocabulary that is not one of the three registries
  `audit_verdicts` is bound to: one row per suspect PAIR of values (or of
  concepts sharing one value), the result of each of the four leakage tests,
  and one verdict (DEPRECATE / DOCUMENT / KEEP WITH A TRIGGER THAT CAN FIRE,
  the scheme the playbook's Step 6 defines), with the trigger and its
  watcher written out for every KEEP; then the ADR-0024 verdict (CANONICAL /
  FOLD / DEPRECATE-NO-FOLD) per value of the vocabulary, and the item filed
  per action. Inventory and measurements precede the tables; scripts live in
  the lab notebook. First instance: `0027`, whose per-value rows convert to
  `audit_verdicts` when WI-giron lands an entrypoint-kind registry.
- **`kind: deleted_row_triage`** — for framework rows that were deleted
  because they could never fire, whether the construct each row meant is
  detected by something else: one row per FORM of the construct, a fixture
  per framework, and one verdict per form (DETECTED / PARTLY / NOT DETECTED /
  NOT A ROUTE, or the tranche's equivalent for its concept), naming the
  detector or what a detector would need, with a real-repository check of
  each DETECTED verdict where one exists locally. Nothing moves in the
  document. First instance: `0028`; `0029` is the second tranche (its fourth
  verdict is NO USER CODE) and also lists what the change that added it built.

## File format

Each audit-findings document is one markdown file named
`<NN>-<topic>.md` with `NN` starting at `0001`. Numbering is
independent of ADR numbering (the audit-findings series is its own
sequence).

The document's structure:

1. `# Audit-findings <NN>: <Title>` — top-level heading.
2. Front-matter: Status, Date, Closes (tracker items), Methodology
   (pointer to the parent ADR).
3. `## Context` — what the audit looked at and why.
4. `## Methodology` — one short paragraph pointing to the parent
   ADR's methodology section. Don't duplicate the methodology here.
5. `## Verdicts` — required heading immediately followed by a fenced
   YAML block (next section).
6. `## Diagnostic findings` (optional) — patterns worth naming.
7. `## Migration impact` (optional) — what code changed and why.
8. `## Related` — cross-references.

### The verdicts block

The `## Verdicts` section is followed by a fenced YAML block. **Both
the heading and the in-block `kind: audit_verdicts` key are
required** so the parser can locate the block from either direction;
missing either is a lint error. The block's schema:

```yaml
kind: audit_verdicts
axis: Edge.edge_type        # which declared axis this audit covers
verdicts:
  - value: <string>         # the value being judged
    verdict: CANONICAL | FOLD | DEPRECATE-NO-FOLD
    fold_target: <string|null>   # required when verdict is FOLD; null otherwise
    status: UNRESOLVED | PRELIM_RESOLVED | RESOLVED
    diagnostic_test:
      cmd: <shell command>       # what to run to verify the row
      expect: empty | nonempty | exit_code:N
    rationale: <string>           # one or two sentences
  - value: ...
    ...
```

The verdict scheme (CANONICAL / FOLD / DEPRECATE-NO-FOLD) is defined
in
[ADR-0024 §"Family-audit verdict methodology"](../adr/0024-axis-declaration-template.md).

### The three-state lifecycle

Each verdict row carries a `status` from the lifecycle below. The
property test (`packages/hypergumbo-core/tests/test_audit_findings.py`)
enforces the mechanical-check predicate matching each status against
the live registry.

| Status            | Meaning                                                           | Mechanical-check predicate (per axis registry)                                              |
|-------------------|-------------------------------------------------------------------|----------------------------------------------------------------------------------------------|
| `UNRESOLVED`      | Verdict recorded; producers still emit the value.                 | Value is present in the registry (any axis).                                                |
| `PRELIM_RESOLVED` | Producer migration shipped; value remains in registry through the deprecation window. | Value is present in the registry on `endpoint_shape`.                              |
| `RESOLVED`        | Registry pruned; consumer-side enumerations cleaned up.           | For verdict CANONICAL: value present on `relationship`. For FOLD/DEPRECATE-NO-FOLD: absent.  |

For DEPRECATE-NO-FOLD verdicts the lifecycle compresses (the producer
drop is the migration; PRELIM_RESOLVED → RESOLVED happens when the
registry entry is pruned), but the same three states apply.

### The `diagnostic_test` field

Each row's `diagnostic_test` is a structured `{cmd, expect}` pair.
`cmd` is the shell command that verifies the row's claim; `expect` is
one of:

- `empty` — the command's stdout is expected to be empty.
- `nonempty` — the command's stdout is expected to be non-empty.
- `exit_code:N` — the command is expected to exit with status `N`.

The property test currently validates the **structural shape** of
`diagnostic_test` (cmd present, expect well-formed). Execution is
deferred to a future iteration. Authoring the field as machine-
readable now keeps that future cheap.

### Maintenance

- **Hand-edit-with-validation.** Edit the YAML block directly; the
  property test catches schema and lifecycle drift on pre-commit.
- **When the registry changes**, the property test will fail loudly
  if any row's status no longer agrees with the registry — at which
  point the row's status (or the registry) needs updating.
- **When a new audit is filed**, give it the next sequential number
  and add it to the index above. The bucket-rubric in
  [`docs/adr/README.md`](../adr/README.md) governs whether something
  belongs here (per-value verdicts under existing law) versus in
  `docs/adr/` (a load-bearing decision document).

## Bakeoff validation is orthogonal

This format does **not** track bakeoff validation of claimed metric
movements. Quantitative claims like "this fix reduces dead-code
false positives by N%" are tracked separately on the migration's
**tracker item** via the `awaits_bakeoff_validation` tag. Single
source of truth: `scripts/tracker list --tag
awaits_bakeoff_validation`. Don't duplicate that signal here.

## Related

- [ADR-0023: Edge Type Names the Relationship, Not the Endpoints](../adr/0023-edge-type-relationship-not-endpoints.md) — the originating axis declaration whose dispatch/publish/IPC families this directory's first two docs catalogue.
- [ADR-0024: Axis Declaration Template](../adr/0024-axis-declaration-template.md) — the template that names this directory as the canonical home for per-family audit-findings outputs (§"Family-audit verdict methodology" + §"Enforcement").
- [`docs/adr/README.md`](../adr/README.md) — the bucket rubric (ADR vs audit-findings vs survey).
- [Fundamental Concept Audit playbook](../../.agent/agent_playbooks_protocols_sops_skills/what-if-we-dont-know-what-the-fuck-we-are-talking-about-audit-aka-fundamental-concept-audit.md) — Step 6 names this directory as the filing path for axis-conformance audit outputs.
