<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# hypergumbo-lang-rust-analyzer

SCIP-backed Rust analyzer for hypergumbo.

This optional package integrates `rust-analyzer scip` output into hypergumbo,
providing precise type-resolved symbols and call edges for Rust workspaces
beyond what the tree-sitter `rust.py` analyzer can recover. It runs the
workspace's `build.rs` and proc macros, so it never starts without a yes.

## Status

Shipped end-to-end. Install with `hypergumbo install-backend rust-analyzer`.
On a repository with Rust in it hypergumbo then asks whether to use it; with no
terminal it stops until `--backend rust-analyzer` (or `HYPERGUMBO_RUST_ANALYZER=1`)
says yes or `--backend tree-sitter` says no.

When `--backend rust-analyzer` is requested but the integration package or
the `rust-analyzer` binary is missing/broken (the binary is smoke-tested
with `rust-analyzer --version`), the CLI exits non-zero and names the
install command, rather than silently falling through to the tree-sitter `rust.py` analyzer.

Already have an index, from CI for example? `--scip-index index.scip` reads it and runs no
`build.rs` and no macro, so it asks nothing and needs no grant.

## Why SCIP, not LSP

Rust-analyzer emits SCIP with a single shot of `rust-analyzer scip` instead
of requiring a long-lived LSP session. SCIP is slower than tree-sitter
(~10× at every realistic size per WI-zakub), and `rust.py` reads the
workspace when this backend is unavailable or not wanted.

## Stable-ID parity: a helper exists; parity does not hold in production

`reassign_rust_stable_ids` asks
`hypergumbo_lang_mainstream.rust_scip.compute_rust_stable_id_from_source` for
the `rust.py` id of each SCIP function, and the helper reproduces `rust.py`'s
id byte for byte **when given the item's span**. Production never gives it
that: rust-analyzer's Definition occurrence is the identifier token (line 14
for a method whose body runs 14–17), the helper requires both endpoints to
match, so it abstains for every multi-line item and the SCIP symbol keeps its
path-and-moniker id (`scip_stable_id`, stable_id v11). Measured on aardvark-dns (INV-dolud, 2026-09-18): **0 of
52** functions emitted by both arms share a `stable_id`. The two arms carry
independent identities today, and a consumer joining on `stable_id` sees two
records for one function. Whether they should share one — and what a dedup
would then do — is WI-gojum's parked question (ADR-0012 Steps 2–3); until it
is ruled, the helper is readiness, not a contract. An earlier version of this
section said "so cross-pass dedup works"; it did not, and no cross-pass dedup
has ever been written.

## Upstream shim

Symbol / edge emission builds on `hypergumbo_core.scip.*`:

- `scip_index_to_symbols` — `Document` walk → `Symbol` objects.
- `scip_index_to_edges` — `SymbolInformation.relationships` → `Edge`s.
- `scip_index_to_call_edges` — non-Definition `Occurrence` → `references`
  edges, attributed to the innermost Definition whose `enclosing_range` (the
  item; rust-analyzer populates it on every Definition) contains the reference.
  Until INV-mofiv the shim used the Definition's `range`, which for
  rust-analyzer is the identifier token, so every edge was sourced from the
  file's module namespace and none from a function.

Rust-analyzer's `Relationship` set is empty (per WI-zakub), so the primary
edge source here is `scip_index_to_call_edges`.

## What is not emitted

- **Function-local bindings.** rust-analyzer emits a SCIP `local <n>` symbol
  for every `let`, parameter and pattern binding, numbered per document. None
  becomes a hypergumbo `Symbol` and no edge may point at one (WI-jikok /
  INV-kukiz, ruled 2026-09-18). The id is a document-scoped index, so `local 0`
  is a different binding in every file: minted, they were 75% of this backend's
  nodes at a 39.7% `stable_id` collision rate, and 329 of the 455 edges pointing
  at them resolved across files. Every other hypergumbo backend leaves locals
  out of the map for the same reason — a binding no other file can name is not
  part of a behavior map.
- **Call edges into dependencies and the standard library.** A SCIP symbol with no
  in-workspace definition resolves to `None` and the edge is dropped rather
  than dangling into an `external_symbol` boundary node (WI-gojum
  sub-component 1, parked). The backend does say what such a call names, in its
  site table: where the tree-sitter analyzer wrote a call with no module
  (`m.insert(k, v)` on a value whose type it could not read), the call takes the
  module the index names at that token (`std::collections::HashMap`). A module
  is named only when it is a primitive, a name of the standard prelude, or a
  path some `use` declaration of the workspace writes; a type the workspace
  never imports stays unnamed, and so does a call the analyzer emits no edge
  for.
