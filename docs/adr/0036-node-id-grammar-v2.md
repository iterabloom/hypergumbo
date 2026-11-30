<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ADR-0036: node.id Grammar v2 — Anchored Parsing, Colon Policy, Kind-Slot Purity

- Status: Accepted. Enforced as §Enforcement lists: Ruling 2 and Ruling 3 (as Ruling 3's amendment reads it) are validator checks; the Ruling-1 name-slot round-trip is measured on every run (`validation_report.name_slot_stats`, a count by producer, file pseudo-symbols exempt) and a mismatch is an error unless its (producer, kind) is a declared hole (`KNOWN_NAME_SLOT_HOLES`, empty since 2026-11-23). Ruling 1 was amended that day: the name slot may carry `@<column>`, the node's start column
- Date: 2026-06-10

- Supersedes: ADR-0034 (partial — reviewer-checklist item 5's claim that a kind-slot round-trip check already existed; the shipped `id_format` gate is shape-only, and Ruling 2's round-trip validator here is the actual instrument). This ADR tightens the grammar whose factory discipline ADR-0034 established; ADR-0034's core factory discipline remains in force.
- Superseded by: —
- Related: ADR-0034 (ID-Construction Discipline — the factories this grammar binds), ADR-0033 (Spec-vs-Data Validator Stage — the enforcement substrate), ADR-0035 (stable-id v6 identity contract — the hash-identity sibling; node.id is the *location* identity, stable_id the *semantic* identity), ADR-0037 (edge resolution semantics — owns the `:unresolved` dst-suffix convention on `Edge.dst` that coordinates with Ruling 2's migration), ADR-0027 (Symbol.kind registry — the vocabulary Ruling 2 binds the kind slot to), ADR-0031 (Symbol.language reshape — `discovery_language` for synthetic stand-ins, relevant to the lang slot of synthetic IDs), ADR-0024 (axis-declaration template — governs the `meta.reference_syntax` key registration). Tracker items: see §"Tracker items".

> **Decision provenance.** The rulings below were made by the project owner in a design
> interview held 2026-06-10, after reviewing evidence from the verified 446-item tracker
> root-cause analysis (`~/hypergumbo_lab_notebook/correctness_strategy_06102026.md`,
> family **id-format-factory-bypass**, strategy item id-format:F1). This ADR records
> **decided rulings**, not proposals.

## Context

### The grammar was documented but never specified

`Symbol.id` (node.id in the behavior-map output) is documented as the 5-slot form

```
{lang}:{path}:{start}-{end}:{name}:{kind}
```

at `packages/hypergumbo-core/src/hypergumbo_core/analyze/base.py::make_symbol_id`. But
`make_symbol_id` is a bare f-string with no validation — any slot value containing `:`
silently changes the colon count, and nothing defines what a parser should do about it.
The format is a *convention*, not a *grammar*: no colon policy per slot, no declared
sentinel vocabulary, no contract tying the kind slot to `node.kind`. ADR-0034 fixed
*who* constructs IDs (canonical factories only); it did not fix *what the factories are
allowed to produce*. The root-cause analysis found the dominant failure cohorts
(~2,831 round-trip failures) flow **through** the factories with wrong values in slots —
the defect is one layer deeper than factory bypass.

### Evidence

1. **Colon-bearing slot values break naive parsing.** Rust module stand-ins like
   `rust:std::collections::HashMap:0-0:module:module` carry the native `::`-namespaced
   module path in the path slot — eight colons (nine naive `split(":")` tokens) against
   the documented four. INV-dulah's pass-20 finding catalogued four distinct colon-count
   cases a parser must survive (Rust `::` paths, 3-colon npm-package IDs, colon-bearing
   route names, a Solidity carry-over).
2. **The runtime format gate is shape-only.** `_check_id_format` and
   `_CANONICAL_ID_PATTERN` (`spec_validator.py::_CANONICAL_ID_PATTERN`) verify the five-slot *shape*
   but never round-trip slot values against `Symbol.name` / `Symbol.kind`. An ID whose
   name slot disagrees with `Symbol.name`, or whose kind slot carries a value that is
   not a symbol-kind registry member, passes the gate.
3. **Kind-slot impurity at scale.** ~1,645 synthetic external-reference nodes carry
   use-site *reference syntax* in the kind slot instead of `node.kind`:
   `unresolved` (1,312), `attribute` (214), `doc_link` (106), `module` (11),
   `script` (1), `package` (1) — all on nodes whose `node.kind` is `external_symbol` —
   plus a small non-external remainder (`npm_package`→`package` 2, `tsconfig`→`file` 1).
   (WI-pubiv; the related route/event *role*-in-kind-slot cohort of 22 nodes is a
   distinct producer bug split out to WI-kugaj.)
4. **6.0.0 already groped toward the rule, per-site.** The Phase 6 sweeps sanitized
   colons ad hoc at individual emit sites: Rust impl-method `::` → `.` in the ID name
   slot (`rust.py::_unwrap_deref_type`), websocket event `:` → `_` (`linkers/websocket.py::_make_symbol_id`), plus
   parallel one-off escapes in `markdown.py::_make_link_dst_id` and `js_module.py::_make_npm_package_id`. Four sites,
   three different replacement characters, no governing principle. This ADR codifies
   the rule those fixes were groping toward.

## Decision

### Ruling 1 — Anchored grammar with slot-level colon policy

The 5-slot form `{lang}:{path}:{start}-{end}:{name}:{kind}` is **retained**, now as a
grammar with per-slot colon rules:

| Slot | Colon policy | Charset contract |
|---|---|---|
| `lang` | MUST be colon-free | lowercase identifier, member of the language catalog |
| `path` | **colon-tolerant** | any non-empty string; Rust `::` module paths, Windows drive prefixes etc. keep their native form |
| `span` | MUST be colon-free | `\d+-\d+` |
| `name` | MUST be colon-free | sanitized per the rule below, optionally followed by `@<column>` (amendment below); MUST be non-empty |
| `kind` | MUST be colon-free | lowercase identifier, member of the symbol-kind registry (Ruling 2) |

**Name sanitization.** Names containing `:` are sanitized `:` → `.` in the ID name slot
**only**. This is documented as **lossy**: the ID is a location-addressed key, not a
fidelity surface — full-fidelity names live in `Symbol.name` (and `qualified_name` per
ADR-0032). The single `.` replacement supersedes the three divergent per-site choices
from 6.0.0 (`.`, `_`, ` `); existing sites migrate to the canonical rule as the
factories absorb it. Consumers that need the exact name MUST read `Symbol.name`, never
re-derive it from the ID.

**Amendment — the `@<column>` suffix (owner, 2026-11-23).** The five slots cannot tell
apart two nodes of one file that have one name and one kind on one line: two Swift
initialisers (`init() {}; init() where K == BasicCodingKey {}`), a Nix binding and the
attribute inside its value (`tutorial = mkDevShell { tutorial = true; };`), two
`<span v-if>` on one template line, two anonymous JavaScript callbacks of one callee
(`p.then(a => a, e => e)`). The owner's ruling: the name slot may carry `@<column>`
after the sanitized name, where `<column>` is the node's start column
(`Symbol.span.start_col`, in decimal). No sixth slot is added, and names are not
qualified to make them differ. So the name slot is one of two strings:

- `sanitize_id_name_segment(Symbol.name)`, or
- that string followed by `@` and the node's start column.

Who writes the suffix:

- a producer whose names are synthetic writes it on every such node: JavaScript and
  TypeScript anonymous callbacks (`_cb_forEach@33`, name `_cb_forEach`), as they did
  before the ruling;
- for declared names, only a twin gets it. The first node to claim an id keeps the
  plain id; a later node of the same file with that id at ANOTHER start column gets
  its own column (`analyze.base.distinguish_same_line_id`, which
  `FileAnalysis.add_symbol` applies). "First" is the producer's walk order, which is
  source order for a tree walk. A node id is a location key and already moves with
  any edit of its line; a twin inserted ahead of another renames it the same way;
- a later node with that id at the SAME start column is one node emitted twice, not
  a twin. It is not suffixed, and the node-id uniqueness check reports it.

The suffix is legal only when it IS the node's start column: a slot ending in another
number, or `@<column>` on a node without a span, is a name-slot mismatch. A name that
itself ends in `@7` round-trips as itself. A consumer holding only an id cannot tell
`user@7` the name from `user` at column 7, the way it cannot tell a literal `.` from a
sanitized `:`; it reads `Symbol.name`. The suffix is in the node id only: no stable id
hashes it.

Producers routed through the twin rule on the day of the ruling: Swift, Nix and Vue
(the three measured over 42 trees). Added 2026-11-29 (WI-jizus), each the analyzer
shown by a one-line fixture to produce same-line twins: JavaScript / TypeScript,
Python, Java, Kotlin, Scala, Groovy, C#, C, C++, D, Solidity, Pascal, Julia, Ruby, Lua,
Perl, Bash, PowerShell, PHP, Go, Rust, SQL, Clojure, GraphQL, MATLAB, OCaml, R and Tcl;
then CUDA, GLSL, HLSL, Apex, Ada, Wolfram, Common Lisp, Scheme, Racket, Janet, Fennel,
Luau, Jsonnet, Prisma, Haxe, Objective-C, GDScript, Odin, BibTeX, Cap'n Proto, Circom,
CMake, COBOL, Dart, Fish, Gleam, Hack, Handlebars, HCL, Lean, LLVM IR, Pony, Proto,
Puppet, SCSS, Smithy, SPARQL, Thrift, TLA+, Twig, V, Verilog, VHDL, WGSL, Zig, Fortran
and KDL. Any other producer's same-line twins still share an id and are reported by the
uniqueness check (`node_id_uniqueness`, an error).

**Anchored parsing.** Because exactly one slot is colon-tolerant, parsing is anchored
from both ends and is deterministic without escaping:

- `lang` = everything up to the **first** `:`;
- `kind` = everything after the **last** `:`;
- `name` = the second-to-last slot (colon-free by construction);
- `span` = the third-from-last slot, which MUST match `\d+-\d+`;
- `path` = the remainder between `lang` and `span`.

Operationally: `rsplit(":", 3)` for the right anchors, `split(":", 1)` for the left
anchor, then per-slot charset validation; any slot failing its contract is a validator
violation. This is the normative statement of the parse the IR's `_parse_dangling_id`
(`ir.py::deduplicate_edges`) and `_CANONICAL_ID_PATTERN` already approximate — v2 makes the
last-3-tokens / first-token rule the grammar, not an implementation accident.

### Ruling 2 — Kind-slot purity

**The ID's kind slot MUST equal `node.kind` (a symbol-kind registry value per ADR-0027)
on every node.** The kind slot is a denormalized copy of `node.kind`, nothing else — not
reference syntax, not a framework role, not a resolution status.

The ~1,645 synthetic external-reference nodes where the slot carries use-site reference
syntax (`unresolved` / `attribute` / `doc_link` / ...) migrate:

- the reference syntax moves to a **registered meta key** — `meta.reference_syntax`,
  registered with a `MetaKeySpec` entry in the axis-meta-keys registry per ADR-0024;
- the IDs change (kind slot becomes `external_symbol`), riding the
  `make_synthetic_symbol()` chokepoint planned in the same campaign (strategy Wave 2,
  item synthetic:F2). No per-site sweep — the chokepoint applies the grammar once, per
  the campaign's "factory/post-pass, never per-site sweeps" doctrine.

The validator round-trip check becomes: **kind slot == `node.kind` AND `node.kind` ∈
symbol-kind registry.** Both halves are necessary: equality alone would bless a node
whose `kind` field itself carries a non-registry value.

Coordination notes:
- `Edge.dst` strings that reference the migrating IDs (e.g. the cgo linker's
  `go:C:0-0:{name}:unresolved` prefix match, `linkers/cgo.py::link_cgo`) are resolution-status
  conventions owned by ADR-0037 (edge resolution semantics, strategy synthetic:F3). The
  ID change and the edge-finalization change land in coordinated releases so the
  `:unresolved` suffix convention is retired from node IDs and re-derived on edges from
  the single resolution verdict, not left half-migrated.
- The 22-node route/event cohort (kind slot carrying a *role* — `route`,
  `event_subscriber`, `event_publisher` — that `node.kind` normalizes to `function`) is
  the same purity violation from a different producer; it is tracked separately as
  WI-kugaj and resolves via ADR-0027's `meta["framework_role"]` pattern, not
  `meta.reference_syntax`.
- Which language the **lang slot** of a synthetic ID carries when `Symbol.language` is
  `None` (ADR-0031 Class B) is settled at the `make_synthetic_symbol()` chokepoint; the
  existing corpus uses the discovery language (e.g. `go:C:0-0:puts:...` from Go call
  sites), and the chokepoint is expected to bind the slot to
  `discovery_language or language`. This is an implementation point under ADR-0031's
  field semantics, not a new ruling here.

### Ruling 3 — Sentinel enumeration

Legal sentinel values per slot are **enumerated here**. Anything outside the
enumeration is a validator violation — ending the bug-vs-intent ambiguity where a
reviewer could not tell whether `0-0` or `<external>` in an ID was a deliberate
convention or an emitter defect.

| Slot | Sentinel | Meaning | Anchor |
|---|---|---|---|
| `path` | `<external>` | external/boundary pseudo-symbol with no file anchor | `ir.py::deduplicate_edges` (parser), `ir.py::_canonical_external_id` (boundary synthesizer) |
| `span` | `0-0` | synthetic node with no source location (module stand-ins, external references, protocol synthetics) | dependency-linker module IDs (`linkers/dependency.py::_extract_root_package`), cgo externals |
| `span` | `1-1` *(with name `file`, kind `file`)* | file pseudo-symbol | `make_file_id`, `base.py::make_file_id` |
| `name` | `file` *(only in the file-pseudo-symbol triple above)* | file pseudo-symbol | `make_file_id` |

The `lang` and `kind` slots have **no sentinel values**: `lang` must always be a
catalog language and `kind` must always be a registry symbol-kind. Extending this table
requires amending this ADR (or a successor registry module, if the enumeration later
outgrows a table — at four rows it does not).

**Amendment — what the table means (WI-dipim, owner 2026-10-24).** Read
literally, the table above says that span `1-1` and name `file` are legal *only*
in the file triple, and that anything else outside it is a violation. A census
of grpc (merged dev 9814ac193b, 129,954 nodes,
`~/hypergumbo_lab_notebook/dipim_10242026/RULING3_CENSUS.md`) shows that this
reading flags correct ids:

- **18 real one-line spans** on line 1 (`python:…/__init__.py:1-1:__path__:variable`).
  `1-1` is an ordinary span as well as the file triple's.
- **1,904 C++ include targets** named `file` (`cpp:<header path>:0-0:file:external_symbol`),
  an unresolved `#include`'s convention.
- **7 angle-bracket system headers** in the path slot (`cpp:<string>:0-0:header:external_symbol`),
  where the path slot holds the include text.

The table is read as follows. Those three are legal. What IS enforced
(`spec_validator._check_id_roundtrip`):

| Rule | Severity | Measured at landing |
|---|---|---|
| An id named `file` of kind `file` (the file pseudo-symbol) has span `1-1`. The converse is not required: kind `file` also carries manifest entries with a role (an npm script or `main`, a pyproject script; `meta["entry_role"]`, audit-findings 0005) | error | 0 (grpc, whisper.cpp, sherpa-onnx) |
| No path slot is `<unknown>`. It is finalize's fallback for an edge dst that is not an id (INV-dulah, WI-bufar-pokam) | warning: producers still emitting non-id dsts | whisper.cpp 0, SwiftLint 0 (2026-11-15, after the starlark, cmake, rst, cuda, glsl and wgsl producers were fixed); grpc not re-measured since |
| Span `start <= end` | error | 0 |

The `<unknown>` warning goes to `error` once it reads 0 on the measured
corpus with every producer of a non-id edge destination fixed.


### Enforcement

Three layers, extending ADR-0034's:

1. **Factories.** `make_symbol_id` passes the name it is given through
   `sanitize_id_name_segment` (`:` → `.`), so every id it builds has a
   colon-free name slot. The boundary synthesizer (`ir._canonical_external_id`)
   does the same for every `external_symbol` and passes the node's own `name`.
   `analyze.base.make_unresolved_edge` mints its stand-in dst through
   `make_symbol_id` as well (an empty module hint becomes `external`), so an
   unresolved call's dst is well-formed before finalize remaps it; the
   callee's name as written lives on the edge's `meta.callee_name`.
   `make_file_id` builds the file triple `1-1:file:file`. A factory guarantees
   that the slot is colon-free, not that it equals `Symbol.name`: a producer
   that hands the factory another string than the name it stores still mints
   a well-formed id.
   The factories do NOT reject an empty name or an empty path (owner,
   2026-11-23; this table said the name slot "may be empty" until that day,
   against the validator row below). `make_symbol_id` and `make_file_id` are
   called for every emitted symbol, and a raise there would abort a user's
   whole analysis for one malformed node. The validator reports both instead,
   each as an `id_format` error: an empty name slot by `_check_id_roundtrip`,
   an empty path slot by `_check_id_format` (the id no longer has the
   five-slot shape). The boundary synthesizer is the one guarded factory: an
   empty path becomes `<external>` (Ruling 3's no-anchor sentinel) and an
   empty name raises, which its one production caller never passes
   (`ir._canonical_external_id`).
2. **Runtime validator** (`spec_validator.py`, class `id_format`), on every run:

   | Rule | Implementation | Severity |
   |---|---|---|
   | The id has five slots of the right charset (`_CANONICAL_ID_PATTERN`) | `_check_id_format` | error |
   | The kind slot is a registered symbol kind | `_check_id_roundtrip` | error |
   | The kind slot equals `Symbol.kind` | `_check_id_roundtrip` | error |
   | The name slot is non-empty | `_check_id_roundtrip` | error |
   | Ruling 3, as its amendment reads it: the file triple's span is `1-1`; span `start <= end` | `_check_id_roundtrip` | error |
   | Ruling 3: no path slot is `<unknown>` | `_check_id_roundtrip` | warning |
   | Ruling 1: the name slot equals `sanitize_id_name_segment(Symbol.name)`, or that name followed by `@` and the node's start column | `_check_name_slot_roundtrip`, outside the declared holes; every mismatch also counted in `validation_report.name_slot_stats` (`compute_name_slot_stats`), with the count of suffixed ids | error |

   The membership half of Ruling 2 is checked on the id's kind slot rather
   than on `node.kind`, because `axis_conformance` already checks `node.kind`
   against the registry. When the slot equals the kind, the two checks agree.

   **The Ruling-1 name-slot measurement.** Each node id is parsed from the
   right; the name slot is the second-to-last `:`-separated token. An id with
   fewer than five slots is counted as `not_parsed` and left to
   `_check_id_format`. A raw `:` in a name shifts the right-anchored slots, so
   the slot read is the name's last fragment and the node counts as a
   mismatch. One rule exempts a node: the file pseudo-symbol (kind `file`, id
   ending `1-1:file:file`; `analyze.file_records.is_file_pseudo_symbol`),
   because Ruling 3 fixes its name slot to the literal `file` while
   `Symbol.name` holds the path. No other sentinel in Ruling 3 defines a name
   slot: every `external_symbol`, the `0-0` module and include-target stand-ins
   among them, builds its name slot from its own name, and is checked like
   every other node. The block reports `ids_checked`,
   `exempt_file_nodes`, `not_parsed`, `mismatched`, `column_suffixed` (checked
   ids in the `@<column>` form: legal, not mismatches) and `by_producer`: for each
   producer (the node's originating pass id, or its language when `origin` is
   empty), its mismatches, its checked ids, and its smallest mismatching id
   with that node's name. Producers are ordered by mismatches, then name, and
   capped at 20. `producers_cut` counts the producers left out. The count
   includes the declared holes.

   **The check and its declared holes.** `_check_name_slot_roundtrip` (in
   `_WIRED_CHECKS`; run only when the artifact has analysis runs, like the
   FK checks) reports each mismatching node as an `id_format` error, the
   severity of Ruling 2's checks, unless the node's (producer, kind) is
   declared in `spec_validator.KNOWN_NAME_SLOT_HOLES`. Each declaration names
   why it stands and its tracker item. The table is EMPTY since 2026-11-23:
   its last entry was the JavaScript anonymous callback (`_cb_forEach@33` in
   the slot and `_cb_forEach` in `Symbol.name`: 6,356 of knex's 6,361
   mismatches), which the amendment to Ruling 1 made the grammar. The table
   is shrink-only, the way
   `KNOWN_KIND_SLOT_HOLES` is: `tests/test_name_slot_holes.py` runs each
   declared producer on a fixture that mints its mismatch and fails on an
   entry without a fixture, on an entry whose fixture no longer mismatches,
   and on a table longer than its ceiling (0). A producer nobody declared that
   breaks the grammar is reported on its first run; the run does not fail
   (ADR-0033's warn-not-fail default). The `<unknown>`
   path-slot warning becomes an error when its producers stop emitting an edge
   `dst` that is not an id.
3. **Static linter** (`check_id_construction.py`, run as
   `scripts/check-id-construction`) checks, in the source, against the id
   grammar: what reaches `Symbol(id=...)` and `Edge(id=...)` within three
   hops (the argument, one local, one same-module helper), and what reaches
   an edge endpoint (`src=` / `dst=` of `Edge(...)` / `Edge.create(...)`)
   through a walk of the tree that follows a parameter one call level, a
   helper of another module one level, and the registries, attributes and
   loop variables a producer reads ids from. An endpoint the walk cannot
   follow is declared, with what it holds, in `KNOWN_UNJUDGED_ENDPOINTS`;
   an undeclared one fails the check (ADR-0034 §"Enforcement"). A slot
   filled by an interpolation is not judged.

**Kind registrations this grammar depends on.** GraphQL `mutation` and
`subscription` are registered `language_construct` kinds beside `query` and
`fragment`. The anonymous-operation fallback `operation` is registered as
`pending_classification`. `tsconfig` is not a kind: a tsconfig node's kind
slot is `file` (audit-findings 0005).

## Alternatives considered

1. **Reversible percent-escaping in all slots** (escape `:` as `%3A` everywhere,
   making every slot colon-free and the grammar trivially splittable). Rejected:
   it changes every existing colon-bearing ID — all Rust module nodes — for zero
   information gain; it hurts grep-ability and human readability of the single most
   user-visible identifier in the output; and every consumer (including external
   ones) must learn to unescape. The anchored grammar achieves deterministic parsing
   with one lossy sanitization in one slot, leaving the high-volume Rust path-slot
   IDs byte-identical.
2. **Opaque IDs** (random or hash-based node IDs with all semantics in typed fields).
   Rejected for now: `Edge.src` / `Edge.dst` are bare ID strings, and the
   cross-language edge detector branches on the first slot today (the failure mode
   ADR-0034 documented for INV-sadiv's path-prefixed IDs demonstrates how load-bearing
   that slot is). A typed-endpoint migration is far larger than this ADR and is not
   blocked by it — the anchored grammar is forward-compatible with later opacity,
   since consumers are now told to read `Symbol.name`/`Symbol.kind` rather than parse
   slots for fidelity.

## Consequences

### Positive

- **The grammar is decidable.** Every ID either parses under the anchored rule or is a
  validator violation with a specific slot-level diagnosis. The "4 different colon-count
  cases" parser burden INV-dulah documented collapses to one rule.
- **Resolves WI-pubiv** (the ~1,645-node kind-slot disagreement) with a structural
  answer — purity plus a registered meta key — instead of a documentation shrug, and
  unblocks the INV-dulah cohort under the INV-kurup META umbrella.
- **Codifies the 6.0.0 fixes.** The per-site sanitizations stop being four local
  conventions and become instances of one rule with one replacement character.
- **The round-trip validator becomes specifiable.** "Shape-only" was the gate's ceiling
  because no spec said what the slots must round-trip against. Now one does.

### Negative

- **~1,645 node IDs change** when the kind-slot migration rides the
  `make_synthetic_symbol()` chokepoint. Edge endpoints referencing those IDs are
  remapped in the same event (coordinated with ADR-0037's edge finalization).
  Cross-version ID pinning for those nodes breaks; same precedent as the ADR-0023 /
  ADR-0027 / ADR-0031 identity-churn events.
- **Name sanitization is lossy by design.** A consumer holding only an ID cannot
  distinguish a literal `.` from a sanitized `:` in the name slot. Accepted: fidelity
  lives in `Symbol.name`; the ID is an address.
- **The `@<column>` suffix is ambiguous to a consumer holding only an ID** (Ruling 1's
  amendment): `user@7` is the name `user@7` or the name `user` at column 7. Accepted
  for the same reason: read `Symbol.name`.
- **Naive `split(":")` consumers must move to anchored parsing.** Internal consumers
  already mostly use the last-3-tokens shape; external consumers get the grammar
  spelled out here.

### Neutral / acknowledged

- The `make_synthetic_symbol()` chokepoint, the validator sub-checks, and the static
  linter are **campaign work items, not deliverables of this ADR** (strategy Wave 2:
  synthetic:F2, id-format:F3, id-format:F4 / WI-vodin). This ADR is the spec they
  implement.
- `Edge.id` format and the `:unresolved` dst-suffix retirement are ADR-0037 territory.
- stable_id hashing is untouched; identity-contract changes are ADR-0035.

## Tracker items

- `WI-pubiv-rasut-rijuk-gutof-mupoz-sugif-lovuh-razov` — node.id kind-slot disagrees
  with node.kind on ~1,645 external_symbol nodes. **Resolved by Ruling 2** (purity +
  `meta.reference_syntax`), implementation riding the Wave-2 chokepoint.
- `INV-dulah-kisiz-gobak-jafov-soduj-tomim-dufut-kinil` — node.id format escapes the
  documented 5-slot shape (Rust `::`, npm packages, route IDs); pass-26 expanded its
  scope to the kind-slot cohort. **Unblocked by Rulings 1-2**; closes on the validated
  zero-violation cohort run after the chokepoint migration.
- `INV-kurup-tidam-ribus-rorif-jigad-tijah-losus-funah` — META umbrella: identifier-
  bearing fields emit non-canonical formats from several emission paths. This ADR
  supplies the missing grammar for the node.id member of the family.
- `WI-vodin-jugin-kugib-fizab-sobun-sivub-tohim-guzat` — static-AST linter for
  `Symbol(id=f"...")` patterns + `Edge.id` validator extension. **Enforcement layer 3**
  of this ADR; lands after the factory API is final.
- `WI-kugaj-vaguj-bisog-nupod-dahur-guzir-konom-bukun` — the route/event *role*-in-
  kind-slot split-out (22 nodes). Same purity violation, different producer and
  different meta key (`framework_role` per ADR-0027); resolved under its own item in
  conformance with Ruling 2.

- `WI-bafaz-motaf-jadim-zasam-vanot-tidip-bofav-luhaj` and
  `WI-hugir-kubuk-ripig-fotuv-viviv-komir-kusis-hovil` — the JavaScript callback's
  `@<column>` and the same-line twins of Swift, Nix and Vue. **Ruled by Ruling 1's
  amendment** (owner, 2026-11-23).

## References

- ADR-0034 (ID-Construction Discipline): the factory monopoly this grammar binds; its
  §"Enforcement" gap (no source-level check) is WI-vodin.
- ADR-0033 (Spec-vs-Data Validator Stage): the runtime substrate for the round-trip
  sub-checks.
- ADR-0035 (stable-id v6 identity contract): the sibling identity surface; this ADR
  deliberately changes nothing about hash identity.
- ADR-0037 (edge resolution semantics): owns `Edge.dst` `:unresolved` suffix retirement
  and `is_resolved`/`dst_ref` finalization; coordinated release with Ruling 2's
  migration.
- ADR-0027 (Symbol.kind registry) and ADR-0024 (axis template): the kind vocabulary and
  the meta-key registration mechanics.
- ADR-0031 (Symbol.language reshape): `discovery_language` semantics informing the
  synthetic-ID lang slot.
- Strategy: `~/hypergumbo_lab_notebook/correctness_strategy_06102026.md` §1
  (id-format-factory-bypass corrected thesis), §2 Wave 1 item 7 (this ADR) and Wave 2
  (synthetic:F2 chokepoint, id-format:F2-F5).
- Code anchors: `analyze/base.py::make_symbol_id` (`make_symbol_id`), `base.py::make_symbol_id`
  (`make_file_id`), `spec_validator.py::_check_cross_field_coherence` (shape-only gate), `ir.py::deduplicate_edges`
  (`_parse_dangling_id`), `rust.py::_unwrap_deref_type` and `linkers/websocket.py::_make_symbol_id` (the 6.0.0
  ad-hoc sanitizations this ADR codifies).
