<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Backend agreement — aardvark-dns-4444d90fee-two-arm-recorded.json

| | |
|---|---|
| **Axis** | backend agreement (ADR-0057 §5, §10 — the only evidence that may change an arbitration default or license an `authoritative_for` declaration) |
| **Date** | 2026-12-28 |
| **Artifact** | `aardvark-dns-4444d90fee-two-arm-recorded.json` |
| **Instrument** | `hypergumbo backend-agreement` (`hypergumbo_core.backend_agreement`) |
| **Outcome** | Measurement, not a verdict: agreement says a value is uncontested, not that it is right. |

```yaml
kind: backend_agreement
artifact: aardvark-dns-4444d90fee-two-arm-recorded.json
date: 2026-12-28
languages:
  - language: rust
    producers: [rust, rust_analyzer]
    nodes: 169
    merged_nodes: 150
    corroborated_edges: 60
    superseded_edges: 34
```

## rust: `rust` (incumbent) vs `rust_analyzer`

169 records from these producers, 150 folded by the merge pass.

### Pairing by kind

| kind | paired | `rust` only | `rust_analyzer` only |
|---|---|---|---|
| `const` | 15 | 0 | 0 |
| `enum` | 3 | 0 | 0 |
| `field` | 38 | 0 | 0 |
| `function` | 52 | 0 | 0 |
| `method` | 27 | 0 | 0 |
| `namespace` | 0 | 0 | 18 |
| `struct` | 10 | 0 | 0 |
| `trait` | 1 | 0 | 0 |
| `type_alias` | 2 | 0 | 0 |
| `variable` | 2 | 0 | 1 |

### Per-attribute agreement on paired records

| attribute | agree | disagree | `rust` only | `rust_analyzer` only | disagreement shapes (carried ← alternative x count) |
|---|---|---|---|---|---|
| `docstring` | 0 | 0 | 63 | 0 | — |
| `is_exported` | 0 | 0 | 150 | 0 | — |
| `kind` | 150 | 0 | 0 | 0 | — |
| `modifiers` | 0 | 0 | 36 | 0 | — |
| `name` | 85 | 65 | 0 | 0 | `AardvarkError::from` ← `from` x3; `DNSBackend::ip_mappings` ← `ip_mappings` x1; `DNSBackend::name_mappings` ← `name_mappings` x1; `DNSBackend::reverse_mappings` ← `reverse_mappings` x1; `DNSBackend::ctr_dns_server` ← `ctr_dns_server` x1; `DNSBackend::network_dns_server` ← `network_dns_server` x1; `DNSBackend::network_is_internal` ← `network_is_internal` x1; `DNSBackend::search_domain` ← `search_domain` x1 |
| `qualified_name` | 0 | 0 | 150 | 0 | — |
| `signature` | 0 | 0 | 127 | 0 | — |
| `span` | 2 | 148 | 0 | 0 | `5:0-30:1` ← `5:3-5:7` x1; `11:0-30:1` ← `11:11-11:21` x1; `15:4-15:49` ← `15:8-15:19` x1; `17:4-17:68` ← `17:8-17:21` x1; `19:4-19:71` ← `19:8-19:24` x1; `22:4-22:60` ← `22:8-22:22` x1; `24:4-24:56` ← `24:8-24:26` x1; `26:4-26:50` ← `26:8-26:27` x1 |
| `stable_id` | 0 | 150 | 0 | 0 | (hash derived from the attributes above) |

### Edge overlap

| edge type | target | both | `rust` only | `rust_analyzer` only |
|---|---|---|---|---|
| `calls` | in-repo | 55 | 2 | 45 |
| `calls` | external | 0 | 275 | 0 |
| `decorated_by` | external | 0 | 1 | 0 |
| `implements` | external | 0 | 2 | 0 |
| `instantiates` | in-repo | 0 | 12 | 0 |
| `module_attr_ref` | external | 0 | 26 | 0 |
| `references` | in-repo | 5 | 0 | 265 |

Corroborated edges (two distinct pathways, ADR-0057 §13): 60. Superseded external stubs (§14): 34.

## Reading

Written by the agent on 2026-09-19 from the tables above; the numbers are the instrument's, this section is a reading of them and is preserved verbatim by `scripts/regenerate-backend-agreement-table`. Nothing here changes a default: ADR-0057 §5 is changed by citing this table in a later decision, not by this document.

- **Pairing.** All 150 pairs are two-sided; nothing is `rust`-only. The 19 `rust_analyzer`-only records are the 18 module namespaces and one `static` declared inside a function body, which the tree-sitter arm emits no Symbol for by its module-level rule. (The two `type` aliases were rust_analyzer-only too until WI-bamar gave them `type_alias` Symbols on 2026-10-22: 148 pairs became 150.) An `authoritative_for` claim is only meaningful on paired records, so the SCIP arm's coverage advantage here is a *pairing* fact, not an agreement one.
- **`kind`: 150 agree, 0 disagree (2026-11-16).** Until stable-id v15 this row read 135 / 15, every disagreement `variable` ← `constant`: `rust.py` emitted a module-level `const` as `variable` (a producer gap, fixed at the producer per §7, not by a default). `rust.py` now emits the registry's `const` kind for it, and the Rust SCIP translation refines SCIP's language-agnostic `constant` to the same `const`, so the 15 const items pair as `const` on both arms (the new `const` pairing row). Statics are `variable` on both arms, as before. The kind is hashed into `stable_id`, so the change rode the v15 scheme bump.
- **`name`: 83 agree, 65 disagree, every one `Type::member` ← `member`** (38 fields, 27 methods). Both forms are true; the anchors' `name_key` folds them for pairing and incumbent-first keeps the qualified form as the scalar. Whether `name` should carry the leaf and `qualified_name` the qualified form is a vocabulary question for the owner, not a precedence exception.
- **`is_exported`: 150 one-sided to `rust`, nothing contested.** Only the syntax arm observes exportedness (`"pub" in modifiers`); the SCIP translation assigns the field nowhere and now DECLARES that (`observes=()`), so the `Symbol.is_exported` default it would otherwise contribute on all 169 records is not a candidate (INV-huboz). **This row has been wrong twice, both times in the direction of claiming more than the evidence.** It first read `null ← false` ×41, which was this instrument reading a nested attribute from the top level (WI-pofih) — the carried value was always `true`. Corrected, it read 107 agree / 41 disagree, which counted a dataclass default as a measurement: 41 phantom contests and 107 phantom agreements. What is true is that one producer measured this attribute and the other never looked.
- **`span`: 2 agree, 148 disagree, by construction** — the §10 role split (item vs identifier token); the two that agree are single-token items. Not a disagreement about the declaration.
- **`stable_id`: 150 disagree, none one-sided.** The arms hash different things, so they disagree on every paired record:
  - tree-sitter uses the typed id for callables, and the orchestrator's declaration backstop for struct/enum/trait (WI-rihob).
  - The SCIP arm hashes its path with the moniker (`scip_stable_id`; `sha256(moniker)` before stable_id v11, INV-kutid), and its parity reassignment abstains (INV-dolud; whether the arms should share an identity is WI-gojum's).

  **Correction (2026-09-23):** this row first read 134 / 14 one-sided, and was blamed on the SCIP translation. Both halves were wrong.
  - The 14 were one-sided to `rust_analyzer`, not to `rust`.
  - They were the tree-sitter arm's structs, enums and traits.
  - Their cause was the harness, not a producer. It skipped `populate_kind_stable_ids`, which a survey runs before the merge pass.
  - A live survey of this crate at the recorded rust-analyzer version reads 0 / 150 / 0 / 0 (WI-paluk).
- **One-sided attributes.** `qualified_name` (150), `signature` (127), `docstring` (63) and `modifiers` (36) come from the syntax arm only: the SCIP translation fills none of them although `SymbolInformation` carries signature documentation. No agreement can be measured on them until it does.
- **Edges.** The 94 in-repo `calls` both arms emit are exactly the corroborated edges (§13); 16 in-repo calls only tree-sitter sees, 6 only SCIP. (93 / 16 / 7 until WI-lirik, 2026-10-30: `src/test/test.rs:37`'s `config::parse_configs(..)` bound its own enclosing helper and was dropped as a self-loop; it now binds `src/config/mod.rs`, the edge SCIP emits.) The 270 `references` edges are SCIP-only (the syntax arm emits none), and every edge to an external stub — 245 `calls`, 26 `module_attr_ref`, 2 `implements`, 1 `decorated_by` — is tree-sitter-only, since the recorded index resolves nothing outside the crate. Three of the 245 stubs are superseded (§14). (244 before INV-duzom, 2026-09-26: `std::io::Error::new(..)` at `src/server/serve.rs:384`, written with its full path, is no longer suppressed by the generic-method guard.)
- **Edges since ADR-0064's Rust adapter (2026-11-26): 55 / 7 / 45 in-repo `calls`, 310 external, 26 superseded.** The paragraph above describes 94 / 16 / 6 and 3. The tree-sitter arm no longer binds a call by looking its name up among everything: alone it binds on Rust's own evidence in hand (its own module, a declaration of the file, a rooted path it followed) and reports every other call as a stub with facts, which the shared linkers bind AFTER the merge. The harness stops before those linkers, as the instrument does, so the calls into another file that the arm used to bind (67 of the 68 SCIP calls that lost their twin: a qualifier 29, a receiver type 18, no fact 20) are SCIP's alone here, and SCIP's resolved edge supersedes 26 of the stubs left at those sites. This is not a loss of agreement between the two arms' final answers: measured through the whole pipeline on this crate, the analyzer plus the linkers reach SCIP's target on 118 of the 129 paired SCIP calls (it was 122 twins of the same edges before). It IS a loss of what the instrument and the merge pass can see: corroboration (§13) is granted at the merge, so an edge the linkers reach later is not corroborated. Whether the call linkers should run on the incumbent arm before the merge is an open question for ADR-0057 and ADR-0064 together, not decided here.
- **Superseded since 2026-12-28: 34, external `calls` 276.** The Rust analyzer states where each callee's name is written, and the two arms' edges for one call meet there as well as on the line the call expression starts on. Nine stubs whose name is on a later line (`backend` on one line, `.lookup(..)` three lines down, eight times in `src/test/test.rs`; `.wrap(..)` in `start_dns_server`) are answered that were open, and `wrap` in `parse_resolv_conf`, answered at one of its two lines and split, is answered at both.
- **External `calls` since a local bound to a module's function has no type (2026-12-30): 275.** `let x = log::f(..)` no longer types `x` as the module `log`. Four stubs of the crate stated a module as their receiver's type (`tokio`, `log`, `env`, `if_`); three state none now, and the fourth, a `.map(..)` at `src/main.rs:58`, is no stub: `map` on a receiver of no known type is a name the syntax arm writes none for.
- **Edges since Rust constructions are `instantiates` (2026-12-05): 55 / 2 / 45 in-repo `calls`, 5 / 0 / 265 `references`, 0 / 12 / 0 `instantiates`; 60 corroborated.** The tree-sitter arm draws a struct expression or a tuple-struct call as `instantiates` onto the struct, and a variant construction as `instantiates` onto the enum plus `references` onto the variant. The five variant references are the same edges the SCIP arm emits, so they fold and are corroborated (55 calls and 5 references). Five of the seven tree-sitter-only `calls` were those variant constructions; the two left are reads of a struct field inside a macro body (`CtrEntry::id`, `DNSBackend::ip_mappings`), which the arm's macro-body scan labels `calls`. The 12 `instantiates` are tree-sitter-only because the SCIP arm records a construction as `references` onto the struct (9 of the 12 have such a twin on the same endpoints) and has no edge onto the enum of a variant. So "the syntax arm emits none" above no longer holds for `references`.
- **Edges since an answered stub leaves the edge list (2026-12-27): 285 external `calls` in the row, 26 superseded.** The rows are the edge list, and the 26 stubs SCIP's resolved edge answers are no longer in it: they are kept in `superseded_stubs` and counted by `superseded_edges` alone (ADR-0057 §14.2). The 310 of the paragraph above counted them in the row as well. One stub (`wrap` in `parse_resolv_conf`) is answered at one of its call lines and open at the others, so it is two records, one of each kind: 311 records, 26 retired, 285 open.
- **What the edge rows describe (2026-10-30, WI-vosop).** They describe the harness's stages, not a survey's, and a live survey of this crate at the recorded rust-analyzer version reads differently for three named reasons:
  - **Self-loops.** A survey dedups with self-loop removal; the harness now does too, which moved tree-sitter-only in-repo `calls` from 19 to 16. The three it removed were false self-bindings (`src/error.rs:105` and `:109`, `src/test/test.rs:37`), which WI-lirik then stopped at the source.
  - **File nodes.** A survey's orchestrator creates file nodes and the harness does not, so the harness has no `imports` edge and no module-level call: live adds `imports` 0 / 16 / 0 in-repo and 0 / 111 / 0 external, and 11 external `calls`.
  - **File order.** A survey analyses files in sorted order, the harness in walk order. Until WI-lirik the Rust analyzer's binding of `src/server/serve.rs:287` depended on it: live it bound the `#[cfg(test)]` helper (live calls/in-repo 92 / 17 / 8). It now binds the function its `use` path names in either order, and a live survey reads calls/in-repo 94 / 16 / 6, as the harness does.

  The `references` row, the node rows and the pairing agree with a live survey. The committed table had kept a 269 `references` row and a pre-WI-bamar `type_alias` pairing row, because its guard checked only the header and the attribute rows; it now checks every pairing and edge row.
