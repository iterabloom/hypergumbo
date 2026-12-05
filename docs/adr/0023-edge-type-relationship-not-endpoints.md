<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ADR-0023: Edge Type Names the Relationship, Not the Endpoints

Date: 2026-04-29
Status: Accepted — §6 fold COMPLETE (2026-07-21, WI-pumav): all endpoint_shape values folded to canonical relationships + meta and pruned; the `endpoint_shape` axis of `Edge.edge_type` is now empty

> The decision is in force as of the canonical-registry landing
> (commit `3b60ba3dd` — `EDGE_TYPES` is the source of truth) and the
> drift-linter landing (commit `f722374da` — `scripts/check-edge-type-drift`
> blocks new violations in pre-commit). Phases 1–3 are complete and
> Phase 4b has shipped the dst-kind, bridge, IPC, publish/dispatch,
> and protocol-call family closures (WI-vomoj-suhaz at 0.4.0; protocol
> family producer-migrated via WI-vumum-juvil, its registry entries
> pruned in WI-hirud; `script_src` pruned in WI-pumav Batch 0). The 21
> long-tail individual values (`abi_call`, `extends_template`,
> `notifies_resource`, …) were folded across WI-pumav Batches 1a–7
> (audit-findings 0017, the 4-lens ruling pass) and their registry
> entries pruned in the consolidated Phase-4b PR (SCHEMA_VERSION
> 0.16.0 → 0.17.0), so the **`endpoint_shape` axis of `Edge.edge_type`
> is now EMPTY — the §6 fold is complete.**
> Strict-mode pre-commit drift linter is on (WI-mumok). The companion
> ADR-0027 (Symbol.kind) and ADR-0028 (Edge.evidence_type) endpoint_shape
> registries are fully closed.

## Context

Hypergumbo's `Edge` dataclass (`packages/hypergumbo-core/src/hypergumbo_core/ir.py::Edge`)
defines `edge_type` as a free-form `str`, with the docstring "Type of relationship
(calls, imports, inherits, etc.)". There is no enum, no canonical vocabulary, no
governing principle, and no ADR that constrains what an `edge_type` value should
encode. Each analyzer and linker makes its own labeling decision in isolation.

A grep over the producers in `packages/` finds **~80 distinct `edge_type` values
in active emission**. The high-frequency core (`calls`, `imports`, `references`,
`instantiates`, `dispatches_to`, `decorated_by`, `inherits`, `contains`,
`module_attr_ref`) is healthy — these name distinct syntactic constructs and
read cleanly. The long tail is where this ADR lives.

### The proliferation pattern

Many of the long-tail edge types encode information that is **already on the
endpoints** of the edge. They differ from the canonical core not by naming a
different relationship, but by relabeling the relationship based on what the
src or dst happens to be. Four representative families:

#### "Imports" zoo — same construct, different dst kind

| Edge type | Producer | Same syntactic construct? |
|---|---|---|
| `imports` | Python (`py.py:_extract_import_edges`), most languages | Yes — import statement |
| `imports_module` | `linkers/js_module.py::link_js_modules` | Yes — JS module import |
| `imports_component` | `linkers/vue_component.py::link_vue_components`, `svelte.py`, `astro.py::extract_symbols_from_file`, `vue.py` | Yes — component framework import |

All three are "this file has an import statement that brings in a name from
elsewhere." The label varies by what the dst happens to be (a JS module file vs.
a Vue/Svelte component file). That information is already present as `dst.kind`.

#### "References" zoo — same relationship, different dst kind

| Edge type | When emitted | Endpoint property that determines this |
|---|---|---|
| `references` | Generic "X uses Y" | (default) |
| `query_references` | Y is a SQL query | `dst.kind == "query"` |
| `model_reference` | Y is an ORM model | `dst.kind == "model"` |
| `type_ref` | Y is a type | `dst.kind == "type"` |

Pure dst-kind leakage. A consumer asking "what does X reference?" must learn the
full set; a consumer asking "what queries does X use?" can already answer that
from the dst's `kind` field.

#### "References" is also overloaded as both apex and peer

`packages/hypergumbo-core/src/hypergumbo_core/scip/calls.py` documents:

> `edge_type="references"` uniformly. SCIP's SymbolRole bitfield (ReadAccess /
> WriteAccess / Import / Generated / Test / Definition / ForwardDefinition) is
> preserved in `meta["symbol_roles"]` so a downstream specialization pass can
> refine to "calls", "writes_to", or "imports" when it has target-kind context.

So the SCIP integration treats `references` as the **generic top type**
(specializable to calls / imports / writes via metadata). Meanwhile, twelve
language analyzers (`java.py`, `kotlin.py`, `scala.py`, `swift.py`, `csharp.py`,
`ruby.py`, `py.py`, `sql.py`, `latex.py`, `rst.py`, `json_config.py`, `tlaplus.py`)
emit `references` as **a specific edge type for their own per-construct
semantics**. And `query_references` / `model_reference` are framed as **subtypes
of references**. The same string is simultaneously apex, peer, and parent —
querying it requires examining `evidence_type` and `meta` to disambiguate.

#### Bridge / FFI zoo — same relationship, different language pair

`ffi_bridge`, `cgo_bridge`, `napi_bridge`, `wasm_bridge`, `native_bridge`,
`bridge_invokes`, `caller_invokes` — seven edge types for "this code invokes
across a language boundary." The distinction is the language pair (which is
on `src.language` and `dst.language`) plus optionally the bridge mechanism (cgo
vs. N-API vs. ctypes), which is genuine edge metadata but doesn't justify seven
edge types.

#### Publish / send / dispatch zoos

- **Publish family:** `event_publishes`, `crdt_publishes`, `annotated_publishes`,
  `message_send`, `enqueues` — five labels for "this code sends a message."
- **Dispatch family:** `dispatches_to`, `routes_to`, `delegates_to`,
  `message_dispatch`, `uses_dispatch_table` — five labels for indirect
  invocation. Some of these are genuinely different relationships; some are
  protocol-conditional labels of the same relationship. A case-by-case audit
  is required, but the smell is the same.

### The two axes that are actually being conflated

Across these families, the real structure is two-dimensional:

1. **The relationship that produced the edge** — the syntactic construct or
   semantic action: import statement, function call, attribute access, JSX
   render, decorator application. This is what `edge_type` should describe.

2. **The endpoints** — `src.kind`, `src.language`, `src.framework`, `dst.kind`,
   `dst.language`, `dst.framework`. These are properties of the nodes, already
   correctly populated, accessible by consumers via Symbol fields.

The proliferation pattern is information from axis 2 leaking into axis 1.
There is no genuine third axis; "this is a `cgo_bridge`" is fully derivable
from `src.language="go"` AND `dst.language="c"` AND (optionally)
`meta["bridge_kind"]="cgo"`.

### What IS genuinely edge metadata

To be precise about what's left over after stripping endpoint properties:
some facts about the relationship are not on either node and not encoded in
the construct name. These belong in `edge.meta` or dedicated edge fields,
**not** as new edge types:

| Fact | Already represented as |
|---|---|
| Line/span of the use site | `Edge.line` |
| Confidence of the inference | `Edge.confidence` |
| How the edge was inferred | `Edge.evidence_type` |
| Access mode (read / write / mutate / delete) | `meta["access_mode"]` (ADR-0015) |
| Channel / topic / shared-state name | `meta["channel"]` (ADR-0015) |
| Bridge mechanism for FFI (cgo vs napi vs ctypes) | should be `meta["bridge_kind"]` (currently a separate edge type — leakage) |
| Protocol for publish (event vs CRDT vs queue) | should be `meta["protocol"]` (currently a separate edge type — leakage) |

ADR-0015's treatment of `access_mode` is the working precedent: dataflow
direction lives in `meta` rather than in `edge_type`, and edges keep their
relationship label (`event_publishes`, `data_flows_to`) while the per-edge
direction-of-access is queried from `meta`.

### Concrete cost: silent bugs already in production

The lack of a typing principle has shipped bugs:

1. **`packages/hypergumbo-core/src/hypergumbo_core/ranking.py::filter_edges_for_ranking`** —
   ```python
   _IMPORT_EDGE_TYPES = {"imports", "imports_module"}
   ```
   `imports_component` is missing. Vue, Svelte, Astro, and React imports are
   silently miscategorized in centrality ranking — they are weighted as generic
   edges instead of import edges. Whether this is intentional or oversight is
   undocumented.

2. **`packages/hypergumbo-core/src/hypergumbo_core/slice.py::slice_graph`** —
   ```python
   if query.exclude_imports and edge.edge_type in ("imports", "imports_module"):
   ```
   Same hardcoded set, same omission. `slice --exclude-imports` does not
   exclude framework-component imports.

3. **SCIP / native edge reconciliation.** The SCIP integration emits
   `references` as a generic supertype while native analyzers emit
   construct-specific types. The "downstream specialization pass" mentioned in
   `scip/calls.py` does not exist. The same logical edge can appear twice
   with different `edge_type` values depending on which analyzer found it.

4. **`packages/hypergumbo-core/src/hypergumbo_core/taint.py::TaintCatalog.match_source`** —
   surfaced when the canonical-registry property test (PR (a)) AST-walked
   the package tree:

   ```python
   TAINT_CALL_EDGE_TYPES = frozenset({"calls", "unresolved_external_call", ...})
   ```

   `unresolved_external_call` is an `Edge.evidence_type` value, not an
   `Edge.edge_type` value (see `analyze/base.py::constructed_from_callee`); this membership test
   would never match at runtime. Removed alongside the registry landing.

5. **`packages/hypergumbo-core/src/hypergumbo_core/compact.py`** —
   surfaced by the same property test:

   ```python
   CROSS_CUTTING_EDGE_TYPES = frozenset({
       "routes_to", "http_calls", "dispatches_to", "di_resolves", "ffi_calls",
   })
   ```

   `ffi_calls` is the name of a Python local variable in the FFI linkers
   (`linkers/lua_ffi.py`, `linkers/pyffi.py`, `linkers/ruby_ffi.py`), never
   an emitted edge type. Removed alongside the registry landing.

The pattern of the bugs is structural — and broader than the first cut
of this ADR documented. Hardcoded edge-type sets drift in *both*
directions: they can miss values that are emitted (cases 1–2) AND
include values that are never emitted (cases 4–5). Both shapes are
silent because the membership test never fires the way the author
expected. Any consumer that filters by `edge_type` must know the
entire proliferation set, and inevitably gets out of sync as new
specialized types ship.

### Generalization to other multi-value fields

The four-part shape this ADR uses (axis name / axiom / consumer
pattern / enforcement) was abstracted into
[ADR-0024](0024-axis-declaration-template.md) once the
`Edge.edge_type` worked example landed. Future axis-bearing fields
(e.g., `Symbol.kind`) follow ADR-0024's seven-step workflow and
declare their canonical registry, drift linter, property test, and
by-axis view using ADR-0023's artifact set as the reference shape.

### Why this matters now

The proximate cause of this ADR is the WI-jagus-bufip Deliverable A debate:
should `from X import BAR` emit a `references` edge instead of an `imports` edge
when BAR is a variable? The local answer (no — `imports` is a syntactic fact;
`BAR.kind == "variable"` is on the node and queryable) is straightforward.
The systemic question is harder: the pattern Deliverable A would introduce
is **already shipped a dozen times** under other names (`query_references`,
`imports_component`, `cgo_bridge`, ...). A decision about Deliverable A in
isolation does not address the surrounding inconsistency, and accreting a
no-on-A precedent without a stated principle leaves the next analyzer free
to reintroduce the same shape under a different label.

The cost grows with every new linker added in the current idiom. Catching
the pattern at ~80 edge types is significantly cheaper than catching it at
~150.

## Decision

Adopt the following typing rule for the `Edge.edge_type` field:

> **`edge_type` names the relationship that produced the edge. Properties of
> either endpoint are queried from the endpoint. Other properties of the
> relationship go in `edge.meta` (or a dedicated `Edge` field, when
> first-class enough to deserve one).**

Three operational corollaries:

1. **No new `edge_type` value may encode information derivable from
   `src.*` or `dst.*`.** If a proposed new edge type would only differ from
   an existing one based on what kind / language / framework one of its
   endpoints has, the right answer is to reuse the existing type and let
   consumers query the endpoint.

2. **Mechanism / protocol / bridge-kind metadata goes in `edge.meta`, not
   in a new `edge_type`.** ADR-0015 established this pattern for
   `access_mode` and `channel`; this ADR generalizes the discipline.

3. **Deprecate the existing leaky edge types** in a controlled migration
   (see "Migration" below). The deprecation set is enumerated below as a
   *first cut* and will be refined during the property-test audit.

### Deprecation candidates (reconciled with the canonical registry)

> **FIRST-CUT / provisional — authoritative classification is the
> `EDGE_TYPES` registry (commit `3b60ba3dd`); the registry overrides
> this table.** The table below is retained for its rationale narrative,
> not as a source of truth.

The table below was the first cut at status-Draft time. As of commit
`50e3a7303` it is reconciled with the canonical registry — the
authoritative axis classification for every emitted edge type lives
in `EDGE_TYPES`, and the by-axis view is at
[`docs/concept-axes.md`](../concept-axes.md). Any divergence between
this table and the registry is resolved in favor of the registry.

| Edge type | Replacement | Rationale |
|---|---|---|
| `query_references` | `references` (query via `dst.kind == "query"`) | Pure dst.kind leakage |
| `model_reference` | `references` (query via `dst.kind == "model"`) | Pure dst.kind leakage |
| `type_ref` | `references` (query via `dst.kind == "type"`) | Pure dst.kind leakage |
| `imports_component` | `imports` (query via `dst.kind == "component"`) | dst.kind leakage |
| `imports_module` | `imports` (query via `dst.kind == "module"` or `dst.kind == "file"`) | dst.kind leakage; also collides with Python's plain `imports` for the same relationship |
| `renders_component` | TBD — possibly `references` with `meta["construct"] = "jsx"` | Both src.framework and dst.kind leakage; needs case-by-case review |
| `cgo_bridge`, `napi_bridge`, `wasm_bridge`, `native_bridge`, `ffi_bridge`, `bridge_invokes`, `caller_invokes` | Single canonical `bridges_to` (or fold into `calls`), plus `meta["bridge_kind"]` for the mechanism | Language-pair derivable from endpoints; mechanism is meta |
| `http_calls`, `grpc_calls`, `graphql_calls` | `calls` + `meta["protocol"]` in `{"http", "grpc", "graphql"}` | Protocol mediating the call is meta, not a category of relationship |

The publish / dispatch zoos (`event_publishes`, `crdt_publishes`,
`message_dispatch`, `uses_dispatch_table`, etc.) are deferred to a per-family
audit during migration: some may be genuinely distinct relationships, others
are protocol-conditional labels.

### Edge types that stay (and why)

> **FIRST-CUT / provisional — authoritative classification is the
> `EDGE_TYPES` registry (commit `3b60ba3dd`); the registry overrides
> this list.** The list below is illustrative of the reasoning; the
> registry's `relationship`-axis membership is the binding answer.

The following are NOT subject to deprecation under this rule, because each
names a distinct syntactic construct or semantic action that is not
derivable from endpoints alone:

`calls`, `imports`, `references`, `contains`, `instantiates`, `inherits`,
`implements`, `overrides`, `decorated_by`, `extends`, `module_attr_ref`,
`includes`, `defines_target`, `data_flows_to` (ADR-0015), and the
access-mode-annotated edges introduced by ADR-0015.

(`overrides` added 2026-06-25 per INV-vavat: a method-override is a
distinct relationship from `extends`/`implements` (type-level) — it was
mis-flagged as a "vestigial singleton" only because the dogfood corpus
under-represents Solidity, its primary producer.)

Notably `module_attr_ref` survives because `imported_module.X` is a
syntactically different construct from a bare-name `X` reference, and the
distinction is a property of the use site (axis 1), not the dst (axis 2).

### Amendment: what a `calls` edge's `src` may be (WI-fazup, 2026-10-24)

`calls` names the relationship "executing `src` invokes `dst`". This ADR
says nothing about which endpoints that admits. Since the anchoring work
(INV-foluz, INV-nopoh, INV-bamij, INV-jahom, WI-jadaf) a call outside any
function still emits an edge, so `src` is not always a function. The
written contract:

**`src` is the code unit whose execution makes the call.** It is one of:

| `src` kind | the call sits in | it runs |
|---|---|---|
| `function` / `method` / `constructor` (the callables) | that callable's body; a function literal's calls belong to the named callable that contains it (INV-foluz) | when the callable is invoked |
| a type: `class`, `struct`, `enum`, `interface`, `object`, `module`, `actor`, ... | the type's body, outside every member: a Python class body, a Java/C# static or instance field initializer or `static {}` block, a Scala `object` body | depends on the construct and the language: once at definition or class initialization (Python class body, Java static initializers), or on every construction (instance field initializers) |
| `variable` (Go package-level) | the variable's initializer, `var x = f()`, including a literal it is bound to (INV-nopoh) | once, at package initialization |
| `file` (the file pseudo-symbol) | top-level code no narrower unit owns: module-level statements, a blank `var _ = f()` in Go, a C/C++ global initializer, a JS/TS class-field initializer | once, when the file is loaded or initialized |

**What the edge does not say.** Nothing on the edge says which row applies,
or when the code runs. A consumer reads the src node's `kind`. It
treats `src` as a CALLER, an invokable that other edges can reach and that
dead-code, slices and reachability can seed, only when the kind is a
callable kind. It must not assume a function: `owner_of(src.name)` is
`None` for a class anchor, and a type anchor is reached through
`instantiates` or import, not through a call.

**Known divergence, recorded rather than ratified.** JS/TS anchor a
class-field initializer on the `file` (`class P { x = compute(); static y =
build(); }`), where Python anchors a class body and Java a static field
initializer on the class. All three were checked on dev 48d10fb825. The
2026-10-22 concept audit reports class anchoring for Kotlin, Swift and C#
as well; that was not re-checked here. Both are allowed by the
contract above; they are not the same answer. Changing either is a producer
change with its own measurement, not part of this amendment.

The consumers that assumed a function are filed separately: magnet
demotion's same-class exemption (WI-nafif), dead-code's seeding of
module-init calls and the three test-only consumers' disagreement
(WI-fakuh), and test-only reachability reading `src` as callers (WI-mifag,
which this amendment precedes).

### Enforcement (three complementary defenses)

**1. Static — landed (commits `3b60ba3dd`, `f722374da`).** The
canonical registry at
`packages/hypergumbo-core/src/hypergumbo_core/edge_types.py` is the
single source of truth for valid `edge_type` values. Each entry
carries an `axis` annotation (`relationship`, `endpoint_shape`, or
`pending_classification`). `scripts/generate-schema` imports
`EDGE_TYPES` and emits both the JSON Schema enum and an
`x-axis-of-values` extension keyword. A pytest fixture
(`test_edge_types::test_every_edge_type_named_set_is_a_subset_of_registry`)
AST-walks the package source tree and fails CI if any module-level
`*EDGE_TYPE*` set contains a value absent from the registry — the
class of bug from §1 (cases 1–2 and 4–5) cannot recur silently.
`scripts/check-edge-type-drift` runs the same check in pre-commit.
Consumer-side sets that need a subset of edge types should call
`edge_types_on_axis(...)` instead of maintaining their own list.

Three follow-ons sharpen the static check incrementally:
- `WI-zisit-hagud` — broaden `find_axis_drift` scope from `packages/`
  to also cover `scripts/` and `.agent/`.
- `WI-pilam-jukus` — generalize `find_axis_drift` from the
  `*EDGE_TYPE*` name-substring filter to the multi-field axis pattern
  (so `Symbol.kind`, `evidence_type`, etc. inherit the same
  enforcement once their registries land).
- `WI-variv-lujug` — tighten the linter from "value is in registry"
  to "value matches the canonical axis principle." This step is
  gated on Phase 2/3/4 completion: it cannot ship until the
  endpoint-shape and pending-classification values have been migrated
  out of producers.

**2. Runtime corpus-based — landed (WI-funis-funam).**
Parameterized invariant that auto-discovers new offenders by
inspecting actual emitted edges:

```
test_edge_type_does_not_encode_endpoint_metadata:
  for each emitted edge in a corpus run:
    assert edge.edge_type is not derivable from
      (src.kind, src.language, dst.kind, dst.language)
    by any pure function.
```

The test is implemented as a coverage check: running the analyzers on a
representative corpus, partition emitted edges by
`(src.kind, src.language, dst.kind, dst.language)`
and assert that within each partition, `edge_type` is constant up to a
short allow-list. Allow-list growth requires a corresponding ADR amendment.
The key carries no framework field: hypergumbo stores `framework` only in
`meta.concepts[*].framework`, a list awkward to use as a partition key, and
the coarser key still catches every leak a finer one would. If a top-level
`Symbol.framework` registry lands, `src.framework` and `dst.framework` join
the key.

The implementation lives in
[`hypergumbo_core.runtime_coherence`](../../packages/hypergumbo-core/src/hypergumbo_core/runtime_coherence.py)
with a thin CLI at
[`scripts/check-edge-type-runtime-coherence`](../../scripts/check-edge-type-runtime-coherence)
and the allow-list at
[`docs/edge-type-runtime-allowlist.yaml`](../edge-type-runtime-allowlist.yaml)
(its amendments are recorded below). The CLI exits 1 on un-allow-listed
offenders. CI gates the offender count as a shrink-only per-substrate
ratchet beside the spec-validator counts
(`packages/hypergumbo-core/tests/test_validation_report_empty.py`, ADR-0033).

**Allow-list amendment — file-anchor containment variance (dispatch:F4,
2026-06-25).** `file-anchor:F1` mints a `kind="file"` anchor per discovered
path; `dispatch:F4` (INV-pohik de-orphan) adds `function`/`variable` to the
containment linker's `CONTAINABLE_KINDS`, so a file anchor now `contains` its
top-level members. The file *pseudo-node* also names those same members through
other, genuinely-distinct relationships — module-scope `calls` and `references`,
`imports`, and TS/JS `module_exports` — so the
`(file, <lang>, function|variable, <lang>)` partition legitimately carries
`contains` alongside them. `contains` is a relationship ("the file encloses this
member"), not a leaked endpoint property, so the variance is admitted to the
allow-list (five entries: python function/variable, bash function, typescript
function, javascript function) rather than folded. This is the first non-empty
state of the allow-list; the superset check still flags any *third*,
genuinely-anomalous edge type that later appears in one of these partitions.

**Allow-list amendment — Rust trait requirement/dispatch variance (INV-fimon,
2026-07-31).** WI-duguk taught the Rust analyzer to emit trait members
(`function_signature_item` → `kind="method"`, named `"{Trait}::{method}"`), so
the containment linker now roots a trait over its own required methods. The
`(trait, rust, method, rust)` partition consequently carries `contains`
alongside the `dispatches_to` that `linkers/rust_trait_dispatch` (WI-kivut)
emits from a trait to the concrete methods of its impls. The two edges do not
even share a destination — `contains` names the trait's *own* requirement
(`MyTrait::method`), `dispatches_to` names the *implementation*
(`MyStruct::method`) — so this is two genuinely distinct relationships over one
endpoint shape, the same reasoning that admitted the file-anchor entries above,
and not an endpoint property leaking into `edge_type`. Admitted rather than
folded.

*Scope of what this entry does and does not ratify.* It rules on the **partition
variance only**. It does **not** ratify `rust_trait_dispatch`'s choice to anchor
the dispatch at the *trait* rather than at the trait's method requirement. That
anchoring is a Phase-1 approximation whose stated rationale — "hypergumbo's Rust
analyzer does not emit the trait's required-method list" — became false with
WI-duguk, and it is separately tracked as **INV-tihim** (the framework-agnostic
`linkers/type_hierarchy` cannot fire for Rust at all: its member-name splitting
knows `#` and `.` but not `::`, so the Rust-specific linker exists to cover a gap
the shared one should have covered). Re-anchoring would dissolve this partition;
this entry is written so that outcome shrinks the allow-list rather than
contradicting it.

*Corroboration, and the caveat that goes with it.* Measured on the same corpus
run, every other language already uses the method→method anchoring — `(interface,
csharp|go|java|typescript) → (method, …)` carries `contains` alone and `(method,
csharp|go|java|typescript) → (method, …)` carries `dispatches_to` alone. Rust is
the only language that anchors dispatch at the *type*, which is what makes it the
only offender here. The caveat: those method→method partitions are single-valued
**on this fixture corpus, which contains no intra-language method calls**. On a
substrate that has them, `(method, L) → (method, L)` would carry `calls`
alongside `dispatches_to` and need a ruling of its own — for every language, not
just Rust. So re-anchoring Rust removes this entry rather than relocating it only
so long as that broader partition stays un-offending; do not treat "the fix
deletes an allow-list entry" as unconditional.

*Qualified by the amendment of 2026-12-05 below:* "carries `dispatches_to`
alone" holds with the scip-typescript backend OFF. With it on, the
TypeScript method→method partition also carries `overrides`, and an
overriding method that calls the method it overrides (`super.run()`) adds
`calls`; all three are admitted there.

**Allow-list amendment — Solidity inheritance-dispatch variance (INV-lapas,
2026-08-21).** INV-lapas made a Solidity contract member a `method` rather than
a `function`, and INV-nosoz made `linkers/type_hierarchy` see Solidity's
`inherits` edge. Together they moved the analyzer's `overrides` edges into the
`(method, solidity, method, solidity)` partition and gave it `dispatches_to`
beside them, where the `(function, solidity, function, solidity)` partition
had carried `overrides` alone. The two relationships run in opposite
directions: `overrides` child → parent (`Child.ping` overrides `Base.ping`),
`dispatches_to` parent → child (`Base.ping` dispatches to `Child.ping`). Two
distinct relationships over one endpoint shape, not a leaked endpoint
property: admitted rather than folded. (The allow-list entry has cited this
amendment since 2026-08-21; its text was missing from this ADR until the
amendment below added it.)

**Allow-list amendment — scip-typescript overrides, and Java annotation types
(2026-12-05).** A survey of the schema-coverage corpus with the
scip-typescript backend on showed three un-allow-listed partitions; one was
a producer defect, fixed, and two are admitted.

* *Fixed, not admitted:* scip-typescript reports a method implementing a
  method as ONE Relationship flagged `is_implementation` and `is_reference`,
  and reports the interface named in `class MyService implements IService`
  both as a Relationship and as an Occurrence inside the class. The SCIP
  shims turned each into two edge types on one pair (`implements` and
  `references`). In scip.proto `is_reference` means "include the target in
  Find references", a navigation hint, so beside `is_implementation` it now
  yields no edge; and a heritage token is folded into the relationship edge
  it states (`hypergumbo_core.scip.edges`). **A `references` edge in the
  `(method, typescript, method, typescript)` partition, or a `references`
  beside `implements` or `extends` from a type to a type named in its own
  header, is a regression of that fix**, not a variance to admit.
* *Fixed, not admitted (follow-up, same date):* the same flag stands for
  `class A extends B`, and for every scip-python base class, so the shim
  typed a class extending a class `implements` (a `(class, L, class, L)`
  partition of `[extends, implements]`), and scip-typescript writes no
  Relationship at all for `interface I extends J`, so that token stayed a
  `references` beside the syntax arm's `extends`. Between two types the
  relationship is now `implements` only from a non-interface to a declared
  interface, else `extends`, the heritage keyword deciding where the source
  is read; an interface's heritage token is that keyword's edge.
  **`implements` between two classes, or `references` beside `extends`
  between two types named in a header, is a regression of that fix.**
* *Fixed, not admitted (follow-up, same date):* scip-typescript gives a
  field, an accessor, a signature and an enum member no extent, so the type
  of `inner: IService | null` was credited to the class as `references`,
  beside its `implements` (a `(class, typescript, interface, typescript)`
  partition of `[implements, references]`, on the recorded
  `heritage_project`). A reference in a type's body that no member's extent
  contains is now credited to none (`scip.calls`, `types_enclose_members`);
  the class keeps the tokens of its header. **`references` from a class to
  a type named in one of its members' declarations is a regression of that
  fix.**
* *Admitted — `(method, typescript, method, typescript)`: `calls`,
  `dispatches_to`, `overrides`.* An implementation between two methods is
  `overrides` (the registry's method-level relationship; `implements` is
  type-level and in the class is-a family). `overrides` runs child → parent
  (`MyService.run` overrides `IService.run`), `type_hierarchy`'s
  `dispatches_to` parent → child (`IService.run` dispatches to
  `MyService.run`): the Solidity entry's shape exactly, two relationships in
  opposite directions over one endpoint shape. *Widened the same day* to
  `calls`: an overriding method that calls the method it overrides
  (`super.run()`, observed on the recorded `heritage_project`) puts a call
  between the same two methods, and on any repository with method calls the
  partition already carries `calls` beside `dispatches_to` (the caveat
  above). Three distinct relationships sharing one endpoint shape.
* *Admitted — `(class, java, interface, java)`: `decorated_by`,
  `implements`.* Not a backend effect: it shows with the backend off. A Java
  annotation type (`@interface MyAnnotation`) is an interface (JLS 9.6) and
  the Java analyzer emits it as kind `interface` on purpose, so a class both
  annotated with one (`decorated_by`) and implementing another (`implements`)
  puts two relationships into one partition. Each names a different
  destination and a different relationship; the kind is the language's own,
  not an endpoint property leaking into the edge type.

Neither admission extends to an analogue not observed on a corpus or
recording run: the same shapes in other languages need a ruling of their
own when a run shows it.

**3. Cadence — landed.** Static and runtime checks catch known
offender shapes; the fundamental-concept audit playbook
(`.agent/agent_playbooks_protocols_sops_skills/what-if-we-dont-know-what-the-fuck-we-are-talking-about-audit-aka-fundamental-concept-audit.md`)
plus the session-start cadence hook
(`.agent/hooks/_shared/check_audit_cadence.py`, ~72-commit threshold)
catch the leaks the linters can't — new conceptual axes, semantic
drift, and adjacent-domain confusions that don't violate any current
membership rule. Each release cycle nominates one axis from
`docs/concept-axes.md` for re-audit.

These three layers are complementary, not redundant: static blocks
known-shape recurrences, runtime catches partition-level violations
the static check can't see, and cadence catches the kind of leak
that doesn't yet have a check at all.

This makes the principle empirically enforceable rather than reliant on
reviewer vigilance.

## Migration

The migration is staged so consumers can keep working throughout. JSON
output stability is treated as an additive deprecation rather than a hard
rename in the first phase.

### Phase 1 — ADR + property test (complete)

- ADR landed (Status: Draft → Accepted (§6 migration in progress)).
- Canonical registry landed (commit `3b60ba3dd`).
- Static drift linter landed (commit `f722374da`) — pre-commit blocks new
  violations; deprecation list reconciled against registry output (commit
  `50e3a7303`).
- By-axis view generated (commit `6c4e7f7f1`).
- ADR-0024 axis-declaration template generalized this ADR's pattern
  (commit `77c3b8270`).
- Cadence hook + audit playbook landed for the third defense layer.

### Phase 2 — Migrate consumers (`WI-sahab-fatoz`, 2-3 days)

Update the ~10 consumer files to query by `(edge_type, dst.kind)` rather
than by hardcoded edge-type sets. Known consumers:

- `packages/hypergumbo-core/src/hypergumbo_core/ranking.py` (`_IMPORT_EDGE_TYPES`,
  edge-type weight table).
- `packages/hypergumbo-core/src/hypergumbo_core/slice.py` (
  `exclude_imports` set; possibly other edge-type filters elsewhere).
- `packages/hypergumbo-core/src/hypergumbo_core/sketch.py`
  (any edge-type-based section selection).
- `packages/hypergumbo-core/src/hypergumbo_core/io_boundary.py` and
  `taint.py` (whitelisted edge-type sets — already use sets, just need audit).
- The SCIP merger (`packages/hypergumbo-core/src/hypergumbo_core/scip/`)
  — switch from "type-string match" to "merge by (src, dst, line) and
  consolidate `meta`."

Each consumer migration is a reversible refactor — the old edge-type
semantics still produce the right answer with the new query shape, so this
phase can land before producers change.

### Phase 3 — Unify producers (`WI-mokam-jalig`, 3-5 days)

Sweep the ~20-30 producer sites that emit deprecation-list edge types.
For each:

1. Replace the specialized `edge_type` with the canonical type.
2. If the specialization carried a fact not on the endpoints (e.g., bridge
   mechanism), move that fact into `edge.meta`.
3. Run the property test: it should now report a strictly smaller offender
   set with each migration.

Producer migration order: start with the dst-kind leakage cases (lowest
risk, purely additive on the consumer side), then bridge / FFI, then the
publish / dispatch families after their per-family audits, then the IPC
family (after audit-findings 0002), then the protocol-call family
(`http_calls` / `grpc_calls` / `graphql_calls` → `calls` +
`meta["protocol"]`). Each subset can ship as its own PR with its own
`awaits_bakeoff_validation` tag, which is what the migration log
actually shows: WI-mokam-jalig (dst-kind), WI-mifor-vabul (bridge),
WI-vasik-jofiv (publish/dispatch), WI-hahap-farid (IPC), and the
protocol-call subset (`WI-vumum`, filed as a sibling tracker item alongside this
ADR revision).

### Phase 4 — Schema bump and deprecation removal (`WI-vomoj-suhaz`, 1-2 days)

Phase 4 splits into two sub-phases that ship at least one minor
release apart so external consumers get a deprecation grace window.

**Phase 4a — annotate as deprecated (additive, landed).** Each
endpoint_shape value gets an `x-deprecated` annotation in
`docs/schema.json` (a JSON Schema extension key listing every
deprecated value name). The values stay valid in the enum during
this window. `SCHEMA_VERSION` minor bump (0.2.7 → 0.3.0) marks the
deprecation announcement. Per-value migration guidance lives in the
registry's `EdgeTypeSpec.description` (the canonical fold target +
meta key, citing the relevant ADR — 0023 / 0025 / 0026).

**Phase 4b — hard-fail (gated on bakeoff validation, partial first
ship).** Remove the deprecated values from `EDGE_TYPES`. Schema enum
values disappear for the removed entries. Drift property test treats
any remaining consumer-side reference as drift for the removed
entries. Second `SCHEMA_VERSION` minor bump (0.3.0 → 0.4.0). Cleanup
of dead-but-harmless consumer-side enumeration entries (the
deprecated entries kept in `compact.CROSS_CUTTING_EDGE_TYPES`,
`bakeoff-deep _CALL_FLOW_EDGE_TYPES`, `ranking.DEFAULT_EDGE_TYPE_WEIGHTS`,
`io_boundary._TRACEABLE_EDGE_TYPES`, `taint.TAINT_CALL_EDGE_TYPES`,
etc.) lands in the same PR for the removed entries.

**Phase 4b prerequisites:** the `awaits_bakeoff_validation` tags
on the corresponding Phase 2 / Phase 3 subsets must clear before
those values' 4b ships. The dual-validity window is the safety net
for any centrality / slice / sketch regression the migration
introduced; pulling the rug before bakeoff validation finishes
turns a recoverable regression into a hard schema contract break.

**Phase 4b first ship status (WI-vomoj-suhaz, landed at 0.4.0).**
The first 4b PR removed 33 endpoint_shape values whose Phase 3
producer migrations bakeoff-validated cleanly (DEEP cohort
deep-20260501-125217, 8 repos, zero `no_move` verdicts): the 6
dst-kind leakage values (`imports_module`, `imports_component`,
`model_reference`, `type_ref`, `query_references`,
`renders_component`); the 7 bridge family values (`cgo_bridge`,
`ffi_bridge`, `napi_bridge`, `wasm_bridge`, `wasm_load`,
`bridge_invokes`, `native_bridge`); the 7 IPC family values
(`ipc_calls`, `ipc_event`, `message_send`, `message_receive`,
`websocket_message`, `websocket_connection`, `message_queue`);
and the 13 publish/dispatch family values (`routes_to`,
`delegates_to`, `annotated_dispatches`, `uses_dispatch_table`,
`di_registers`, `di_resolves`, `registers_routes`,
`message_dispatch`, `crdt_publishes`, `annotated_publishes`,
`emits`, `enqueues`, `event_subscribes`).

**Remaining endpoint_shape registry entries: 0 — the fold is COMPLETE.**
At first-4b-ship 25 remained; the 3-value protocol-call family was
producer-migrated (WI-vumum-juvil) and pruned (WI-hirud), `script_src`
(already producer-migrated under INV-vavat) was pruned in WI-pumav Batch 0,
and the remaining 21 long-tail values were folded across WI-pumav
Batches 1a–7 (audit-findings 0017) and pruned in the consolidated
Phase-4b PR (SCHEMA_VERSION 0.16.0 → 0.17.0), draining the `endpoint_shape`
axis of `Edge.edge_type` to empty. The original 25 split into two groups
(both now fully closed):

1. **Protocol-call family** (`http_calls`, `grpc_calls`,
   `graphql_calls`): producer migration shipped under
   `WI-vumum-juvil`. The fold pattern is uniform (`calls` +
   `meta["protocol"]`); `linkers/http.py`, `linkers/grpc.py`, and
   `linkers/graphql.py` now emit canonical `calls` with
   `meta["protocol"]` in `{"http", "grpc", "graphql"}`, and the
   consumer-side references in `compact.CROSS_CUTTING_EDGE_TYPES`,
   `taint.TAINT_CALL_EDGE_TYPES`, and
   `io_boundary._TRACEABLE_EDGE_TYPES` were dropped in the same PR
   (canonical `calls` already in those sets transparently picks up
   the folded edges). The strict-mode drift linter now reports zero
   off-axis consumer references — this Phase 3 cleared the last
   load-bearing endpoint_shape consumer reference, unblocking the
   strict-mode pre-commit flip that subsequently shipped under
   `WI-mumok`. The three deprecated registry entries were pruned in
   **WI-hirud** (Phase-4b', SCHEMA_VERSION 0.14.6 → 0.15.0), completing
   this family's fold end-to-end.

2. **Long-tail individual values** (21 values from the
   WI-tavas-voror sweep: `abi_call`, `association`, `base_image`,
   `build_tag_alternative_of`, `caller_invokes`, `contains_routes`,
   `crypto_flow`, `depends`, `extends_template`, `includes_class`,
   `includes_template`, `invokes_callback`, `kernel_launch`,
   `links_to`, `notifies_resource`, `renders`, `requires_resource`,
   `signal_receiver`, `template_calls`, `uses_mixin`,
   `uses_vocabulary`; plus `script_src` at Batch 0): **DONE.** The
   heterogeneous fold targets were adjudicated by the audit-findings 0017
   4-lens ruling pass and shipped as WI-pumav Batches 1a–7 —
   `references` (6), `calls` (4), `depends_on` (4), `includes` (3),
   `dispatches_to` (2), `contains` (1), `extends` (1), `data_flows_to` (1),
   each with the differentiating construct/mechanism/protocol in
   `meta['ref_construct' | 'mechanism' | 'protocol' | 'call_kind' | 'refresh']`.
   Each subset shipped its own Phase 3 / 4b cycle with its own
   bakeoff validation. The `endpoint_shape` axis of the registry
   stays populated (and `x-deprecated` annotations stay on the
   schema for these values) until that long-tail work completes.

The shape of "first 4b ships the cohort that bakeoff-validates,
subsequent micro-4b's ship the remaining subsets one family at a
time" is the post-shipping correction to the original Phase 4
plan, which assumed a single big-bang 4b. The single-ship
assumption was incompatible with how producers actually clustered
once the Phase 3 audits resolved their per-family fold targets.

### Total

~2 weeks of focused work, ~3 weeks if unknowns surface. Migration can
interleave with feature work; only Phase 1 needs to land before other
linker changes to prevent further accumulation.

## Consequences

### Positive

- **Eliminates two known silent bugs** (`imports_component` missing from
  ranking and slice exclusion sets).
- **Cheaper SCIP / native edge reconciliation**: no more apex-vs-peer
  conflict on the `references` string; merging is by `(src, dst, line)`
  with `meta` consolidation.
- **Cheaper review of new linkers**: "does this `edge_type` encode anything
  on the endpoints?" is a one-line review rule.
- **Shrinks the edge-type vocabulary** from ~80 to a manageable canonical
  set (~15-20 names), making the IR easier to hold in working memory.
- **Aligns with property-graph design tradition**: edges describe
  relationships; nodes describe what they are. This lets external graph-DB
  exports produce clean schemas.

### Negative

- **JSON output changes**, breaking external consumers that filter by the
  deprecated edge-type strings. Mitigated by the additive-deprecation
  phase in Phase 4.
- **Bakeoff revalidation cost**: any ranking-weight or centrality-affecting
  change needs `awaits_bakeoff_validation` discipline.
- **Schema version bump**: standard cost, but real.
- **Migration adds ~2-3 weeks of work** that is not directly user-facing.

### Risks

- **Hidden coupling**: edge-type filtering may exist in places not yet
  identified (custom user analyzers, downstream consumers like
  `verify-claims`, third-party tooling). Mitigated by the Phase 2 audit
  and the property-test reporter.
- **Borderline cases create churn**: the publish / dispatch families
  require per-family audits, and the right answer is not always "deprecate
  all but one." This may produce minor revisits of this ADR.
- **Backsliding**: without the property test running in CI, future
  analyzers will reintroduce the same pattern under different names. The
  property test is the load-bearing piece, not the deprecation list.

## Open questions — resolved at status advancement

The following were unresolved at draft time. Each is now settled, in
flight as a tracker item, or explicitly deferred to a follow-on ADR.

1. **Exact canonical set of edge types.** *Resolved → in flight.* The
   first-cut "Edge types that stay" list is provisional; the
   authoritative classification lives in `EDGE_TYPES`. A
   tracker-driven triage of the ~45 emitted-but-unregistered values
   (including the `extends` vs. `inherits` question) is queued as
   `WI-tavas-voror`. Outcomes flow back into the registry, not into
   this ADR.

2. **Boundary between `edge_type` and `evidence_type`.** *Deferred to
   a follow-on ADR.* After this ADR, `evidence_type` is doing more
   work (it distinguishes "same relationship, different inference").
   The boundary deserves its own ADR rather than being settled here;
   the cadence-hook audit is the natural surface for queuing it.

3. **Schema bump strategy.** *Settled.* Deprecated edge types are
   accepted for one minor version and removed in the next. The
   concrete schema-bump work lives in Phase 4 (`WI-vomoj-suhaz`).

4. **Per-family audits.** *Resolved → in flight.* Case-by-case review
   of the dispatch family (`WI-kofuh-fovar`) and publish family
   (`WI-kusif-gamup`) precedes their migration in Phase 3. Both
   families currently sit at `pending_classification` in the registry
   pending these audits.

5. **Property-graph "label" concept.** *Settled.* Stick with `meta`.
   ADR-0015 already establishes the pattern of putting per-edge
   relationship metadata in `meta`; introducing a parallel
   `edge_label` field would duplicate that surface without a concrete
   use case forcing the split.

6. **`Symbol.kind` audit.** *Deferred to a follow-on ADR.* The same
   conflation lens applies to node-kind vocabulary, but the audit is
   out of scope here. Tooling generalization for the audit (drift
   linter for arbitrary axis-bearing fields) is tracked as
   `WI-pilam-jukus`; the `Symbol.kind` audit itself will be queued
   under the broader Adjacent Concept Sweep (audit playbook Step 5).

## Alternatives considered

### A. Status quo

Keep `edge_type` free-form, accept the proliferation. Cost: silent bugs
keep shipping; review burden grows; new analyzers reintroduce the pattern.
Rejected.

### B. Tuple-typed edges (`(construct, framework?, role?)`)

Replace `edge_type: str` with a structured tuple. More expressive, but
heavier migration cost and over-engineering relative to the actual
problem — most of the leakage cleanly resolves to "use the canonical
type and query the endpoint." Rejected as over-design.

### C. Property-graph relabel (this ADR)

Define the principle, deprecate the leakage, enforce via property test.
Lowest migration cost, smallest cognitive surface, aligns with existing
ADR-0015 metadata pattern. **Recommended.**

## Related

- **Surfaced by**: WI-jagus-bufip-mogah-fifom-dalug-sobip-hilom-rogoz
  (Deliverable A debate — `from X import BAR` edge labeling).
- **Generalized by**: [ADR-0024](0024-axis-declaration-template.md) — the
  four-part shape (axis name / axiom / consumer pattern / enforcement)
  and seven-step workflow used here are abstracted as the template for
  any future multi-value field's axis declaration.
- **Pattern precedent**: ADR-0015 (Dataflow Access Modes) — `meta` field
  for relationship metadata rather than edge-type proliferation.
- **Schema mechanics**: `docs/hypergumbo-spec.md` §6 "Identity and provenance
  scheme versioning" (the scheme-bump rule ADR-0014 used) — bump protocol
  applicable here.
- **Likely follow-up**: `Symbol.kind` taxonomy audit (separate ADR);
  `evidence_type` boundary ADR (Open Question #2).
- **Bug references**: silent miscategorization at `ranking.py::filter_edges_for_ranking`,
  `slice.py::slice_graph`; SCIP merger non-existence at `scip/calls.py`.
