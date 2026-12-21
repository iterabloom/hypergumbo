<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ADR-0017: Taint-Zone Dataflow Analysis

Date: 2026-03-22
Status: Partially superseded by ADR-0037 (§3a: the `:unresolved` dst kind token), ADR-0038 (the `dest_access_mode` reliance), ADR-0052 (§3a's removal-COVERAGE ambition; the removal capability stays in force); core STRUCTURAL taint analysis in force. Per-subsection implementation state: **§3a** the DDG walk runs and adjudicates — it removes a flow whose walk returns `refuted` (WI-kabif, PR #716) — and is confirm-only in practice (ADR-0052: measurement 0007 found the `refuted` population empty on an 11-repo corpus); **§3c–3d** mixed-coverage verdicts live; **§4b** declared summaries live (declared terminating entries reach `_use_site_terminates`; the catalogue's size is deliberately not pinned here); **§4c** return flow into callers live, by lifting the caller's call site into a source (INV-komoj); **§4a** inferred summaries implemented but unwired (`infer_summary` has zero production callers, and the shipped dataclass lacks the `param_to_calls` / `param_to_param` this subsection specifies, WI-famig); **§7a** field-sensitivity lite implemented but unwired (`is_field_tainted`, zero production callers). "Not implemented" tells a reader to WRITE it; "implemented but unwired" tells them to WIRE it, so the two are named separately. See Phased Implementation for anchor commits

> **Two pieces of this ADR are governed elsewhere.** (a) The `:unresolved` kind token in the dst shape §3a's sink matching and refinement pass read (`{lang}:external:0-0:{name}:unresolved`) folds into `external_symbol` on the final graph (ADR-0037 ruling 4); the refinement pass reads the resolution verdict from `Edge.is_resolved`, not from the kind slot. Sink matching still parses the callee name and module from the `dst` string, because `dst_ref` is `None` by construction on resolved edges and on edges whose module is the `"external"` sentinel (ADR-0037; WI-lonad). (b) The §"Interaction with ADR-0015 `access_mode` metadata" subsection's reliance on `dest_access_mode` is superseded by ADR-0038: `dest_access_mode` is removed, and bridge direction is the `data_direction` meta key.

## Context

### Spec non-goal evolution

The hypergumbo spec (§2) lists as a non-goal: "No deep type-resolution / interprocedural dataflow correctness guarantees." That statement was written when hypergumbo was a broad-coverage structural analysis tool and before the implications of PlazaFlow's trust-boundary verification needs were understood.

This ADR does not invalidate that non-goal — it narrows its scope. Deep dataflow analysis is available for languages with contributed def/use extractors (Python first, then Rust, then TypeScript, etc. as demand arises). The other 100+ languages supported by hypergumbo continue to use structural analysis with no dataflow correctness claims. As more users adopt hypergumbo for their own use cases and contribute extractors, the set of languages with deep analysis will grow incrementally. The non-goal is amended from "we never do this" to "we don't attempt this for all languages; extractors add it where demand justifies it."

When this ADR is accepted, `docs/hypergumbo-spec.md` §2 should be updated to reflect this evolution.

### Where ADR-0015 and ADR-0016 stop

ADR-0015 (dataflow access modes) classifies edges as read/write/mutate/delete by matching AST node types to YAML-driven patterns. ADR-0016 (I/O boundary analysis) traces backward through the **call graph** from I/O primitives to entry points, producing I/O chains that show which entry points can structurally reach which I/O calls.

Both operate at the **symbol level** — the finest granularity is "function A calls function B." Neither tracks what happens inside a function: which variables carry which values, which branches guard which calls, whether data from parameter X actually flows to call argument Y.

This means:

1. **IO boundary chains include false positives.** If `handle_request()` calls both `encrypt(data)` and `relay.send(blob)`, the call graph says `handle_request` reaches a `net_send` boundary. It cannot say whether the data reaching `relay.send` is the encrypted blob or the original plaintext — those are two different variables flowing through two different paths inside the same function.

2. **`verify-claims` checks structural reachability, not data flow.** The claim "relays never see plaintext" is verified by checking whether any call path from a plaintext source reaches a relay send function. But a function can call both `encrypt()` and `relay.send()` without the plaintext flowing to the send — the call path exists, the data path does not.

3. **Slicing is BFS on the call graph.** `slice.py` does breadth-first traversal with hop limits. Forward slice from symbol X returns everything connected within N hops, regardless of whether X's data actually flows there. Reverse slice is the same in the other direction. There is no narrowing based on actual data dependencies.

### The motivating application: PlazaFlow

PlazaFlow (the target application for this analysis) is a decentralized spatial collaboration platform with explicit trust boundaries defined in its specification:

| Zone | Trust level | What it must never see |
|------|------------|----------------------|
| Client | Trusted | (no restrictions) |
| Nearby peers | Semi-trusted | Other peers' IPs in private mode |
| Relays | Untrusted | Plaintext document content |
| Compute host | Untrusted | Decrypted content on host disk |

PlazaFlow's security model (§15 of its spec) makes specific claims:

- "Relays cannot read encrypted CRDT content"
- "Decrypted content is never written to the host filesystem"
- "Ephemeral data like awareness and speech must never be persisted"
- "Transitive key propagation is contained to one hop"

These are **dataflow properties**, not structural reachability properties. Verifying them requires knowing which specific values flow from which sources to which sinks — through variable assignments, function arguments, return values, and branches.

PlazaFlow is polyglot: TypeScript (browser client), Rust (relay, WASM modules, FUSE daemon), with data crossing language boundaries via WASM bindgen, Tauri IPC, and virtio-vsock. Hypergumbo already links these boundaries (wasm_bindgen linker, tauri_ipc linker). What's missing is the ability to track taint through the code on each side of those bridges.

### Validation before PlazaFlow exists

PlazaFlow is a specification, not a codebase. The taint catalogs in §2 (CRDT reads, relay communication, vsock channels) and the function count estimates in §1c (35-75 Rust functions) are designed against a specification, not validated against running code. Phase 1b's precision measurement (§9) requires a real codebase to measure against.

**Validation strategy for each phase:**

- **Phase 1 (structural taint flow).** Validated against **synthetic polyglot fixtures**: small hand-written programs with known taint paths, sanitizers, and violations. These fixtures exercise the catalog matching, BFS traversal, and dominance-based sanitizer checking without requiring PlazaFlow. Additionally, validate against **open-source Rust+TS projects** with known security boundaries (e.g., projects using `tauri`, `wasm-bindgen`, or `aes-gcm` crates). Phase 1 is testable and shippable without PlazaFlow.

- **Phase 1b (precision measurement).** If PlazaFlow code is not yet available, run precision measurement against an **alternative polyglot project** with explicit trust boundaries. Candidate criteria: uses Rust+TypeScript, has IPC/WASM boundaries, has at least one documented "data X must not reach component Y" security property. If no suitable open-source project exists, construct a **PlazaFlow-like reference implementation** (~500-1,000 lines) with the same architecture (CRDT reads → encryption → relay send, with intentional violations for testing). This reference impl doubles as a regression test for later phases.

- **Phases 2-4 (DDG, summaries, cross-language).** Validated against the same fixtures plus hypergumbo's own Python codebase (once a Python extractor exists). The Python extractor has the advantage of being testable against code we control: hypergumbo itself uses filesystem IO, subprocess calls, and has clear data-flow patterns.

**PlazaFlow-specific catalogs are the operator's own, not shipped.** The CRDT, relay, and vsock taint catalogs in §2 are examples of project-specific configuration, not catalogues shipped with hypergumbo. Shipped catalogues cover general patterns (crypto decryption → plaintext, filesystem writes, network sends), in the tiers of ADR-0061. PlazaFlow catalogs are validated when PlazaFlow code exists; the infrastructure they plug into is validated independently.

### What "dataflow analysis" means here

Not full interprocedural dataflow with alias analysis and pointer tracking. Instead, a practical middle ground:

1. **Intraprocedural reaching definitions** — within a single function, which assignments can reach which uses? This is the classic Dragon Book algorithm: build a control flow graph, compute gen/kill sets per basic block, iterate to fixpoint.

2. **Function summaries** — "argument 0 of this function flows to its return value" or "argument 1 flows to argument 0 of the call to `send()` inside this function." Summaries are either inferred from intraprocedural analysis or declared in YAML for stdlib/framework functions.

3. **Taint propagation** — label certain sources (decryption return values, CRDT reads, key derivations) with taint tags, then propagate those tags through reaching definitions and function summaries to see if they reach prohibited sinks (relay send, host filesystem write, persistent storage).

This is the same layered approach used by [Joern](https://joern.io/) (joernio/joern, Apache-2.0), an open-source code analysis platform that generates Code Property Graphs (CPGs) combining AST, control flow, and data dependence in a single queryable graph. Joern's `dataflowengineoss` module (~4,600 lines of Scala) implements the reaching-definitions-based dataflow engine, and its CFG construction code (~850 lines of Scala across `CfgCreator.scala` and the `Cfg.scala` data structures) implements the fringe-based CFG construction algorithm.

The key insight from studying Joern's architecture: the dataflow solver itself is small and language-agnostic (~75 lines for the core worklist algorithm). The CFG builder is also language-agnostic — all 12 of Joern's language frontends (C/C++, Java, JS/TS, Python, Go, Ruby, PHP, Kotlin, C#, Swift, Jimple/JVM bytecode, Ghidra for binaries) share one CFG builder with zero language-specific overrides. Language differences are handled entirely at the AST construction layer, before CFG building begins.

### Build natively with pluggable extractors

Studying Joern reveals a key architectural insight: the *infrastructure* for intraprocedural analysis is small and language-agnostic. The CFG builder is ~850 lines shared across all 12 frontends with zero language-specific overrides. The reaching-def solver is ~75 lines. What makes each frontend large (2,000–18,000 lines) is the *def/use extraction* — identifying which variables are defined and used at each AST node. This is the genuinely per-language work, and it varies by language complexity: Joern's JS frontend is ~6,200 lines (handling destructuring, optional chaining, spread, computed properties, class fields, decorators, and JSX), while simpler languages like Go need ~3,200 lines.

The native approach builds this infrastructure in Python on top of hypergumbo's existing tree-sitter AST layer:

| Layer | Approach | Effort |
|-------|----------|--------|
| CFG builder (language-parameterized) | Fringe-based recursive algorithm + semantic hooks, ~700-1,000 lines Python | Build once |
| Reaching-def solver (language-parameterized) | Worklist fixpoint + gen/kill + definition numbering, ~100-150 lines Python | Build once |
| Def/use extractors (per-language) | Pluggable Python modules, ~200-1,000 lines each | Contributed over time |
| YAML CFG node mappings (per-language) | Maps tree-sitter node types to control-flow categories | Contributed alongside extractors |
| Function summaries | Inferred from DDG or declared in YAML | Builds incrementally |
| Cross-language taint propagation | Via hypergumbo's 44 existing linker types | Already built |
| Taint catalogs + claim verification | YAML-driven, project-specific | Contributed per project |
| Structural fallback | Call-graph BFS; always available for languages without extractors | Already built (ADR-0016) |

**Why not use Joern as a runtime dependency?** Three reasons. First, Joern lacks a Rust frontend, and 3 of 4 PlazaFlow taint-flow claims have Rust-side sinks — the Rust gap would undermine the tool's core value proposition for its first target project. Second, an external JVM dependency (JDK 21+, ~150 MB tooling, subprocess coordination, GraphSON format versioning) conflicts with hypergumbo's local-first, no-external-tools-required design. Third, Joern covers 12 languages; hypergumbo analyzes 119. The native approach with pluggable extractors can expand to any language someone cares about, one extractor at a time.

**The accretion model.** Def/use extractors and taint catalogs are contributed over time, the same way hypergumbo already grows: IO primitive catalogs (YAML), dataflow patterns (YAML), framework patterns (YAML), and language analyzers (Python modules) are all contributed artifacts that make the system smarter for specific languages and frameworks. Taint analysis follows the same pattern. LLMs can assist at development time — generating draft extractors by studying a language's tree-sitter grammar, or generating taint catalogs by studying a framework's API — but hypergumbo itself never invokes an LLM. Every contributed artifact is reviewed, tested to 100% coverage, and committed. The system remains fully deterministic and local-first at runtime.

**Python is the first extractor.** Python has pragmatic advantages as the initial target: (1) existing infrastructure — `annotate_dataflow_ast()` in `dataflow.py` already performs Python-specific AST analysis that can be extended to def/use extraction; (2) testable corpus — hypergumbo's own codebase is Python, providing immediate validation without depending on an external project; (3) broader utility — Python is the most common language for security-sensitive web applications (Django, Flask), giving the taint system wider applicability from day one; (4) simpler semantics — no borrow checker, no `?` operator, no ownership, yielding a genuinely ~200-400 line extractor. The Python extractor validates the shared infrastructure (CFG builder, reaching-def solver) against a real codebase we control before investing in more complex extractors.

**Rust is the second extractor,** motivated by PlazaFlow's trust-boundary verification needs. Rust's syntax is more regular than TypeScript's (no destructuring spread, no optional chaining, no computed properties, no hoisting), but has its own complexities: ownership/borrowing semantics (`&mut` aliases), nested `match` patterns with guards and `ref`/`ref mut` bindings, the `?` operator's dual control flow (Ok path defines a variable, Err path invokes `From::from` and early-returns), and macro invocations that tree-sitter sees pre-expansion. The Rust def/use extractor is estimated at 800-1,300 lines (see §1c for phased scope). Additional extractors (TypeScript, Go, Java) follow as demand arises.

## Decision

### 1. Native intraprocedural dataflow (pluggable extractors)

Build intraprocedural dataflow analysis natively in Python, using hypergumbo's existing tree-sitter AST infrastructure. The architecture separates language-parameterized shared infrastructure (CFG builder with semantic hooks, reaching-def solver) from per-language pluggable modules (def/use extractors). No external tool dependencies.

#### 1a. CFG data structures and builder

The CFG builder is language-parameterized. It takes a tree-sitter AST and YAML-driven node mappings (§1d) and produces a control flow graph per function. "Language-parameterized" (not "language-agnostic") reflects the reality that while the builder contains no hardcoded language names, it does implement a bounded set of semantic hooks (see below) that handle control-flow constructs beyond the standard conditional/loop/break/continue/return categories.

```python
@dataclass
class BasicBlock:
    """A straight-line sequence of statements with no internal branches."""
    id: str                          # e.g., "bb_0", "bb_1"
    symbol_id: str                   # Enclosing function's Symbol.id
    statements: list[CfgStatement]   # Ordered statements in this block
    successors: list[CfgEdge]        # Outgoing control flow edges

@dataclass
class CfgStatement:
    """A single statement or expression within a basic block."""
    line: int
    col: int
    node_type: str          # tree-sitter node type (normalized)
    code_snippet: str       # Source text (truncated)
    defines: list[str]      # Variables assigned/written (populated by the def/use post-pass; see §1c)
    uses: list[str]         # Variables read (populated by the def/use post-pass; see §1c)
    call_target: str | None # If this is a call, the resolved Symbol.id (format: {lang}:{file}:{start}-{end}:{name}:{kind})

@dataclass
class CfgEdge:
    """A control flow edge between basic blocks."""
    target_block: str       # Target BasicBlock.id
    edge_type: Literal["always", "true", "false", "case", "exception"]

@dataclass
class FunctionCfg:
    """Complete CFG for one function."""
    symbol_id: str
    entry_block: str
    exit_block: str
    blocks: dict[str, BasicBlock]
```

The builder uses the fringe-based recursive algorithm (same algorithm as Joern's `CfgCreator.scala`):

1. Walk the AST for a function body.
2. For each AST subtree, produce a partial CFG with an entry node, finalized edges, and a **fringe** (pending outgoing edges whose destination is not yet known).
3. Sequential composition: connect A's fringe to B's entry.
4. Conditional (`if/else`): split the fringe into true/false edges; merge branches' fringes.
5. Loops (`while/for`): back-edge from body's fringe to condition entry.
6. `break`/`continue`: collect with nesting level; resolve when enclosing loop is processed.
7. `return`/`throw`: wire to function exit block; produce empty fringe.
8. `try`/`catch`/`finally`: try body's fringe connects to all catch entries (overapproximation).
9. `switch`/`match`: edges from scrutinee to each case entry.

Estimated size: ~700-1,000 lines of Python. Language differences are handled primarily by YAML node mappings (§1d), with a bounded set of semantic hooks in the builder for constructs that go beyond standard control-flow categories.

**Architectural deviation from Joern: normalization layer.** Joern's `CfgCreator` operates on a *normalized* Code Property Graph where all 12 language frontends have already flattened language-specific AST differences into a uniform node vocabulary (`ControlStructure`, `Call`, `Identifier`, `FieldAccess`, etc.). The per-language normalization work happens in the frontend (2,000-18,000 lines per language), *before* CFG building begins. Hypergumbo does not have this normalization layer — it operates directly on tree-sitter ASTs, where node type names differ per language (`if_expression` in Rust, `if_statement` in Python, `IfStatement` in TypeScript). The YAML CFG node mappings (§1d) serve as hypergumbo's normalization mechanism: they map language-specific tree-sitter node types to generic control-flow categories that the builder understands. This means:

- **YAML mappings bear structural weight.** They perform the role that Joern's per-language frontends perform — mapping language-specific syntax to a common vocabulary. Incomplete or incorrect mappings cause silent CFG errors (missing edges, collapsed blocks).
- **Unmapped node types.** When the builder encounters a tree-sitter node type not present in the language's YAML mapping, it treats the node as a **sequential statement** (no control-flow branching). This is the safe overapproximation: the statement's def/use effects are captured by the extractor (§1c), but any control flow hidden inside the unmapped construct is flattened to straight-line execution. A warning is emitted at `DEBUG` level listing unmapped node types encountered, enabling contributors to identify mapping gaps. Tests should include a "coverage check" that verifies all control-flow node types in a language's tree-sitter grammar are present in the YAML mapping.
- **Tree-sitter grammar versioning.** Tree-sitter grammars evolve; node type names can change between versions (e.g., a grammar update might rename `if_expression` to `if_expr`). Each YAML mapping should document the grammar version it targets (the `grammar` field in §1d already names the grammar package). When a grammar update breaks a mapping, tests fail deterministically (unmapped nodes → missing CFG edges → wrong reaching-def results). This is preferable to silent degradation.

**Semantic hooks for non-standard control flow.** Some language constructs cannot be reduced to the standard conditional/loop/break/continue/return categories via YAML mapping alone. The CFG builder implements a bounded set of semantic hooks that YAML mappings can invoke:

| Hook | Semantics | Used by |
|------|-----------|---------|
| `early_return_on_error` | Dual control flow: Ok path continues and defines a variable; Err path exits function | Rust `?` operator |
| `context_manager` | Entry call before body; exit call after body (including exceptional paths) | Python `with` |
| `deferred_execution` | Statement body executes at function exit, after all subsequent statements | Go `defer` |

These hooks are **not** language-specific code — they are generic control-flow patterns that multiple languages may use (e.g., Swift's `try`/`throws` could reuse `early_return_on_error`). The YAML mapping selects which hook applies to a given node type; the builder implements the hook's control-flow semantics once. This keeps the builder language-parameterized rather than language-agnostic: it knows about a finite set of control-flow patterns, but not about any specific language.

#### 1b. Reaching-def solver

Port of Joern's `DataFlowSolver` (~75 lines of Scala). The core worklist algorithm is ~50 lines of Python, but the complete module including definition numbering, gen/kill set computation, reverse postorder traversal, and DDG edge generation is estimated at ~100-150 lines:

1. **Number the definitions.** Each assignment gets a unique index. Represent sets as Python `int` bitsets (arbitrary precision).
2. **Compute gen/kill per block.** A definition is *generated* when a variable is assigned; it *kills* prior definitions of the same variable.
3. **Iterate to fixpoint** using a worklist in reverse postorder. `out[n] = gen[n] ∪ (in[n] \ kill[n])`. `in[n] = ∪ out[predecessors]`.
4. **Generate DDG edges** from each reaching definition to its use sites.

Per-function bail-out at 4,000 definitions (same threshold as Joern's `ReachingDefPass` default). Functions exceeding this fall back to structural analysis.

#### 1c. Pluggable def/use extractors

The CFG builder needs to know which variables each AST node defines and uses. This is the language-specific part — each language has different syntax for assignments, pattern matching, destructuring, etc. Def/use extractors are pluggable Python modules, one per language:

```python
class DefUseExtractor(Protocol):
    """Extracts variable definitions and uses from tree-sitter AST nodes."""
    language: str

    def extract(
        self,
        node: tree_sitter.Node,
        source: bytes,
    ) -> DefUseResult:
        """Return variables defined and used by this AST node."""
        ...

@dataclass
class DefUseResult:
    """Variables defined and used by a single AST statement."""
    defines: list[str]     # Variables assigned/bound by this node
    uses: list[str]        # Variables read by this node
```

Extractors are registered via decorator, following the same pattern as `@register_analyzer`:

```python
@register_def_use_extractor("rust")
class RustDefUseExtractor:
    language = "rust"

    def extract(self, node: tree_sitter.Node, source: bytes) -> DefUseResult:
        # Handle: let bindings, assignments, pattern matching,
        # for loops, closures, ? operator, etc.
        ...
```

**Invocation: a post-pass, not inline during CFG construction.** Extractors are deliberately not invoked by `CfgBuilder` itself during graph construction. The CFG is built first with `CfgStatement.defines` / `.uses` left empty, then a separate post-pass — `populate_def_use_for_cfg(cfg, body_node, source, language)` — walks the AST in parallel with the CFG, looks each AST node up by `(line, col, node_type)` against the CFG's statement index, and when matched runs the registered extractor on the AST node and copies the result into the matched `CfgStatement`. This phasing keeps `CfgBuilder` purely structural (its only job is control-flow shape; the YAML node mappings in §1d tell it what's a branch / loop / break / etc., not what variables anything reads) and makes the extractor invocation a discrete, testable bridge that the reaching-def solver (§1b) can be wired against without coupling the solver to the builder. A no-extractor language is a no-op at this post-pass; `solve_reaching_defs` then produces an empty DDG for that language and the structural fallback (§3b) takes over without errors.

**The post-pass also depends on a `CfgNodeMapping.atomic_statements` declaration** — see §1d. Without it, the builder recurses past statement-level AST nodes (e.g., `expression_statement`, `assignment`) into their leaves (bare identifiers, integers) and `populate_def_use_for_cfg`'s lookup-by-`(line, col, node_type)` fails to match because the CFG records the leaves but the extractor operates at the statement level.

**Name resolution and scope tracking.** The `defines` and `uses` lists contain variable names as strings. Correct def/use extraction requires distinguishing variables at different scopes: in Rust, `let x = 1; let x = x + 1;` involves two distinct definitions of `x`, and `self.field = val` requires knowing that `self` is a parameter. The existing language analyzers (e.g., `rust.py` at 1,867 lines) already have scope analysis, type registry, and call resolution infrastructure. Def/use extractors should import and build on this per-language infrastructure rather than duplicating it. The `DefUseExtractor` protocol is intentionally minimal — extractors are free to use whatever per-language analysis they need internally, including the existing analyzer's scope tracker. This coupling is expected and acceptable: a Rust def/use extractor naturally depends on Rust-specific scope analysis, just as a Python def/use extractor would build on Python's `ast` module (which `annotate_dataflow_ast()` in `dataflow.py` already uses).

**Rust is the first extractor.** PlazaFlow's Rust code is the motivating use case. Three of four taint-flow claims (TF-001, TF-002, TF-004) have Rust-side sinks. The concrete scope is bounded:

| Rust Component | Functions needing DDG | Taint role |
|---------------|----------------------|-----------|
| Tauri IPC handlers | ~20-40 | Receive plaintext from TS frontend via IPC; must not write to host fs or forward to relay |
| vsock bridge (host side) | ~10-20 | Feeds plaintext CRDT data into guest VM (approved path); must not leak to host fs |
| WASM crypto module | ~5-15 | `decrypt()` output is taint source; must return to TS via wasm-bindgen, not stored locally |
| Relay binary | ~0 | Handles only ciphertext; never imports decryption keys. Structural analysis sufficient |

Total: **35-75 functions** needing Rust DDG analysis. The relay binary is a red herring — it doesn't have decryption keys, so no plaintext taint source can exist there.

**Rust def/use patterns to handle:**

| Pattern | Defines | Uses | Complexity |
|---------|---------|------|-----------|
| `let x = expr` | x | expr | Simple |
| `let (a, b) = expr` | a, b | expr | Moderate (recursive patterns) |
| `let Struct { f1, f2 } = expr` | f1, f2 | expr | Moderate |
| `if let Some(x) = expr` / `match` | x per arm | expr | Moderate (nested, guards) |
| `x = expr` | x | expr | Simple (must be `mut`) |
| `x.field = expr` | mutates x | expr | Simple |
| `x?` | Ok value | x | Hard (dual control flow: Ok defines x, Err invokes `From::from` and early-returns) |
| `let y = &mut x; *y = val` | mutates x via y | val | Hard (borrow alias tracking) |
| `for x in iter` | x | iter | Simple |
| `\|x, y\| expr` | x, y | captured vars + expr | Moderate (capture analysis) |
| `macro!(args)` | unknown | args | Hard (pre-expansion AST; conservative: all args may flow to return) |
| `return expr` | — | expr | Simple |

**Phased extractor scope.** The Rust patterns above span a wide complexity range. Rather than attempting all patterns in Phase 2, the extractor is built in two increments:

- **Phase 2 (core extractor, ~500-800 lines):** Handles patterns marked Simple and Moderate: `let` bindings, tuple/struct destructuring, `if let`/`match`, reassignment, field writes, `for` loops, closures (conservative capture), and `return`. These cover the majority of data-flow patterns in typical Rust functions. The `?` operator is handled structurally: the CFG builder creates the dual control-flow edges (Ok path continues, Err path exits) via the YAML mapping (§1d), but the def/use extractor treats the Ok-side binding as a simple `let` define.
- **Phase 2b (hard patterns, ~300-500 lines additional):** Borrow alias tracking (`let y = &mut x; *y = val` → mutates x), `ref`/`ref mut` bindings in `match` arms, and macro invocation analysis (beyond conservative overapproximation). These are deferred because they require mini alias analysis infrastructure that the core extractor does not need. Phase 2b is prioritized based on Phase 2 precision measurement: if borrow aliases are a significant source of false negatives in PlazaFlow's Rust code, they move up; if not, they remain low priority.

**Estimated total size: 800-1,300 lines** (core + hard patterns combined). Rust's syntax is more regular than TypeScript's — no destructuring spread, optional chaining, computed properties, or hoisting — but has its own complexities that justify the higher estimate compared to the initial 500-800 range. For comparison, Joern lacks a Rust frontend entirely, and its closest analog (Go at 3,204 lines) has simpler semantics (no borrow checker, no `?` operator, no ownership). The existing `rust.py` analyzer (1,867 lines) already has tree-sitter traversal, function parameter extraction, type registry, and call resolution infrastructure that the extractor builds on.

**Languages without an extractor** fall back to structural taint flow (call-graph BFS with dominance-based sanitizer checking). The system is always usable; extractors add intraprocedural precision.

**Targeted analysis.** DDG analysis is not invoked on the entire codebase. Hypergumbo uses its behavior map to select targeted functions:

- **IO-critical functions**: functions on paths between entry points and IO primitives (identified by `io_boundary.py`)
- **Taint-relevant functions**: functions that handle data sources or sinks named in taint catalogs (§2)
- **Claim-relevant functions**: when `verify-claims` is invoked, functions on paths relevant to the claims being checked

Estimated coverage: 2-10% of functions in a typical codebase. Budget cap: 500 functions (configurable via `--max-ddg-targets`), prioritized by centrality rank.

#### 1d. Per-language CFG node mappings (YAML-driven)

YAML files map tree-sitter node types to generic control-flow categories. The CFG builder consumes these mappings — it does not contain any language-specific code.

```yaml
# cfg_nodes/rust.yaml
language: rust
grammar: tree-sitter-rust

conditional:
  - node_type: if_expression
    condition_child: condition
    true_child: consequence
    false_child: alternative
  - node_type: match_expression
    scrutinee_child: value
    arms_child: body

loop:
  - node_type: loop_expression
    body_child: body
    infinite: true
  - node_type: while_expression
    condition_child: condition
    body_child: body
  - node_type: for_expression
    body_child: body

break_statement: [break_expression]
continue_statement: [continue_expression]
return_statement: [return_expression]

early_return:
  - node_type: try_expression       # the ? operator
    semantics: return_on_err
    ok_defines: true
    err_edge: exit

try_catch: []                        # Rust uses Result/?, not try/catch

# Atomic statement node types: tree-sitter node types the CFG builder
# should treat as a single CfgStatement instead of recursing into their
# named children. Required for any node the def/use extractor operates
# on at statement granularity — typically the assignment / augmented-
# assignment / expression-statement / return-statement forms.
atomic_statement:
  - let_declaration
  - expression_statement
  - assignment_expression
  - compound_assignment_expr
  - return_expression
```

Each language with a def/use extractor also needs a CFG node mapping YAML. These are small (~30-60 lines per language) and follow the same YAML-driven pattern as `io_primitives/` and `dataflow_patterns/`.

**The `atomic_statement` list is load-bearing for any language that ships a def/use extractor.** When an AST node is *unmapped* (no entry in `conditional` / `loop` / `break_statement` / etc. and not listed in `atomic_statement`), the CFG builder treats it as a *compound statement* and recurses into its named children — capturing any hidden control flow at the cost of decomposing the statement into its leaves. For statement-level nodes that contain no internal control flow (assignments, returns, expression statements), that decomposition is exactly wrong: the leaves are bare identifiers / literals that the def/use extractor doesn't know how to handle. Listing such nodes under `atomic_statement` tells the builder to stop the recursion at that node, preserving the statement-level granularity the extractor expects. A language can ship its CFG node mapping without `atomic_statement` and still get a structurally correct CFG, but the DDG will be empty (extractor never matches a statement) until the mapping is filled in.

**An atomic statement stays one statement, whatever it holds.** When it holds control flow inside a value (`let x = if c { a } else { b };`, `int r = switch (n) { ... };`, `let k = f()?;`), the builder processes that control flow first and records the statement once, after it, so the statement still defines its target. When the statement is nothing but the control flow (Rust's `expression_statement > if_expression`), the control flow is processed alone. A nested function (a lambda, closure, arrow function, function literal or nested declaration, listed per language under `nested_function`) is not control flow of the function being built: the statement holding it stays one statement, and the nested body is built as its own CFG region — own exit, own loop stack, own deferred list — that may run, entered from that statement, able to repeat, and rejoining after it while the statement's own fall-through also continues. That is the closure over-approximation below stated as a CFG: the body reads every value that reaches the statement creating it, at the body's own lines; a binding inside the body may reach later code but cannot kill an outer definition.

**A header is statements.** The parts of a loop, conditional or switch header that bind a variable before the body reads it are recorded as statements of their own: `initializer_child` (runs once ahead of the test: `for (i = 0; ...)`, Go `if err := do(); err != nil`, Go `switch x := f(); x`), `update_child` (runs after the body and after a `continue`), `header_child` (a per-iteration binding with a node of its own: Go's `range_clause`), and `header_is_node` (a per-iteration binding with no node of its own: Python `for v in xs`, Rust `for v in xs`, TypeScript `for (const v of xs)`, Java `for (T v : xs)`), which is recorded at the loop node with its coverage extent cut at the body, so the extractor reads the header and the coverage gates do not count the body as covered by it. A child reference may descend (`type:for_clause/field:initializer`), offer alternatives (`a|b`), or name the first child with no field (`unfielded:except=...`, Go's bare `for x < n`).

#### 1e. Accretion model

The taint analysis system grows by accretion of contributed code and configuration — the same way hypergumbo already grows. Every extension is a committed, tested, deterministic artifact:

| Artifact type | Format | How to contribute | Example |
|--------------|--------|-------------------|---------|
| Def/use extractor | Python module (~200-1,000 lines) | Implement `DefUseExtractor` protocol, register via decorator | `py_def_use.py` |
| CFG node mapping | YAML (~30-60 lines) | Map tree-sitter node types to control-flow categories | `cfg_nodes/python.yaml` |
| Taint catalog | YAML (~20-50 lines) | Define sources/sinks/sanitizers for a domain | `taint_sources/crypto.yaml` |
| Function summary | YAML (~10-30 lines per function) | Declare param-to-return flow for stdlib/framework functions | `function_summaries/rust_stdlib.yaml` |
| Security claims | YAML (~5-15 lines per claim) | Project-specific taint-flow assertions | `security-claims.yaml` |

**LLM-assisted development.** Contributors can use LLMs to generate draft artifacts — a def/use extractor by studying a language's tree-sitter grammar, taint catalogs by studying a framework's API, function summaries by studying library documentation. The generated artifact is then reviewed by a human, tested to 100% coverage, and committed. Hypergumbo itself never invokes an LLM. Joern's language frontends serve as reference implementations that inform extractor design (e.g., studying Joern's `gosrc2cpg` frontend to understand which Go AST patterns need def/use handling), but Joern is not a runtime dependency.

**Expansion path:** Python first (testable against hypergumbo itself, existing `annotate_dataflow_ast()` infrastructure, ~200-400 lines), then Rust (PlazaFlow need, ~800-1,300 lines), then TypeScript (~600-1,000 lines due to destructuring/spread/optional chaining), then Go, Java, etc. as demand arises.

#### 1f. Performance constraints

- **Per-function bail-out.** 4,000-definition threshold (same as Joern's default). Functions exceeding this fall back to structural analysis.
- **Memory.** Python `int` as arbitrary-precision bitsets for reaching-def sets (with the 4K-definition cap, bitsets are small). The solver uses a **streaming strategy**: compute DDG per function, extract the function summary, then free the per-function bitset data before moving to the next function. Peak bitset memory is bounded to a single function's analysis at a time, not all 500 targeted functions simultaneously. Hypergumbo's existing memory pressure guard (`limits.py`) accounts for DDG computation overhead alongside analyzer memory.
- **Parse caching.** A dict mapping `(file_path, language)` → tree-sitter `Tree` avoids re-parsing files already parsed in Pass 1. Trees are immutable; no invalidation needed within a single run.
- **Overall overhead.** Estimated 10-30 seconds for native DDG computation on a typical targeted set (50-200 functions). No JVM startup, no subprocess coordination, no disk I/O for intermediate formats. Computation is pure Python operating on in-memory tree-sitter ASTs.

**Module placement.** CFG builder and reaching-def solver live in a new `cfg.py` module in `hypergumbo-core`. Def/use extractors live alongside their language analyzers (e.g., `py_def_use.py` in `hypergumbo-lang-mainstream`). Taint catalogs, propagation, and the solver live in a new `taint.py` module in `hypergumbo-core`. All modules reference `Symbol` and `Edge` objects by ID (string) to maintain loose coupling.

### 2. Taint catalogs (YAML-driven)

Extend the IO primitive catalog pattern (ADR-0016) to a general taint source/sink/sanitizer system.

**General-purpose architecture, PlazaFlow as first client.** The taint catalog system is project-agnostic: anyone can define taint sources, sinks, and sanitizers by writing YAML files. Which rows hypergumbo vouches for, which it ships without vouching for, and which the operator supplies are the catalogue tiers of [ADR-0061](0061-catalogue-tiers-for-every-family.md) — **built-in** (standard library), **community** (third-party libraries, such as the `cryptography` / `aes_gcm` / `ring` rows in the examples below), **yours**, and **in-repo** — and they apply to the taint families as to every other. The PlazaFlow-specific catalogs below (CRDT content, relay communication, vsock channels) are examples of the operator's own catalogues, supplied alongside `security-claims.yaml`. On a qualified-name match the more specific tier wins; the full precedence chain is in the spec's catalogue section.

#### 2a. Taint source catalogs

```yaml
# taint_sources/crypto.yaml
description: "Cryptographic decryption outputs — data is now plaintext"
taint_label: plaintext

sources:
  typescript:
    - module: crypto
      functions: [decrypt, subtle.decrypt]
      return_tainted: true
    - module: "@noble/ciphers"
      functions: ["*.decrypt"]
      return_tainted: true

  rust:
    - module: aes_gcm
      methods: [Aes256Gcm::decrypt, Aes256Gcm::decrypt_in_place]
      return_tainted: true
    - module: ring::aead
      methods: [OpeningKey::open_in_place]
      return_tainted: true
      note: "Decrypts in-place; the buffer argument becomes tainted"
      argument_tainted: [0]
```

```yaml
# taint_sources/crdt.yaml
description: "CRDT reads — data is collaboration content"
taint_label: crdt_content

sources:
  typescript:
    - module: yjs
      methods: [Y.Map.get, Y.Map.toJSON, Y.Array.get, Y.Array.toArray, Y.Text.toString, Y.Doc.getMap, Y.Doc.getArray, Y.Doc.getText]
      return_tainted: true
    - module: "@blocksuite/store"
      methods: [Doc.getBlockById, Page.root]
      return_tainted: true
```

```yaml
# taint_sources/key_material.yaml
description: "Cryptographic key material"
taint_label: key_material

sources:
  typescript:
    - module: crypto
      functions: [subtle.generateKey, subtle.importKey, subtle.deriveKey, subtle.deriveBits]
      return_tainted: true
    - property_access: "*.hash"       # URL fragment as key material (property read, not a function call)
      read_tainted: true             # The value read from this property is tainted
      note: "PlazaFlow uses URL fragments to pass key material; the def/use extractor treats this property access as a taint source when the receiver matches a URL-typed variable"

  rust:
    - module: hkdf
      methods: [Hkdf::expand, Hkdf::new]
      return_tainted: true
```

**`start_at` semantics: `caller` (default) vs. `callee`.** Most taint sources name a *callee* in some library — `aes_gcm::Aes256Gcm::decrypt`, `crypto.subtle.decrypt`, `Y.Map.get` — and what becomes tainted is the return value at the *caller's* site. That's the default and matches everything in §2a above. But the same catalog mechanism is also the natural place to declare *synthetic* entry-point sources: an operator's own catalogue can declare "every runtime CLI handler in this codebase is a source taint" so that reachability claims like "no path from runtime CLI to dev-zone sinks" can be expressed as taint flows. For those synthetic sources, the source *is* the callee — the handler function — and propagation should seed at the source-callee symbol itself, not at every place that invokes it. The `start_at: callee` opt-in expresses this:

```yaml
# Synthetic entry-point source — an operator's own catalogue
description: "Each runtime CLI subcommand handler is a taint source"
taint_label: runtime_cli_entry
start_at: callee   # seed BFS at the handler itself, not at its callers

sources:
  python:
    - module: hypergumbo_core.cli
      functions: [cmd_run, cmd_slice, cmd_search, cmd_sketch, cmd_routes, ...]
      return_tainted: true
```

**A callee-seeded row needs no caller (owner ruling, 2026-12-21).** The row is the user's statement that the function is an entry point, so the source is minted at the function's declaration when no call or dispatch edge reaches it: a handler only a framework calls, with no linker for that framework, is followed. A bare `references` edge at a registration site is still not a taint edge and mints nothing; what counts is who is speaking, the user's row and not an edge the analyzer found.

Default behavior (`start_at: caller`, applied when the key is omitted) preserves library-callee semantics for every existing catalog above. Setting `start_at: callee` makes reachability precisely scoped to that specific source-callee's descendants — required for per-entry-point claims like "this CLI subcommand has no path to host_fs writes outside the user_cache zone."

#### 2b. Taint sink catalogs

Built-in taint sinks come from two places, and no sink is listed in both:

- **I/O sinks are derived from `io_primitives/`.** Every I/O primitive whose `boundary` is a write-side category becomes a structural taint sink at `trust_level=untrusted`, in the zone `AUTO_SINK_ZONE_MAP` (`taint.py`) assigns. `io_primitives` is the one list of I/O functions, so an I/O sink is never written down twice.
- **Sinks that are not I/O boundaries ship in `taint_sinks/`** ([ADR-0060](0060-non-boundary-taint-sinks.md)): evaluating data as code (`code_execution`) and writing data into a page as markup (`dom_injection`). A gate refuses a row there that `io_primitives` could derive.

The YAML schemas below are the contract for the operator's own sink catalogues (`--taint-sinks`, a claims file's `extra_catalogs:`, and the `taint_sinks.d/` home of ADR-0061), which is where project-specific zones (`relay`, `compute_host`, `dev_zone`, `user_cache`, `install_artifact`, …) are declared.

**Built-in zones.** A freshly-installed `hypergumbo verify-claims` with no configuration knows the zones derived from I/O boundaries:

| boundary (io_primitives) | zone | trust_level |
|--------------------------|------|-------------|
| `fs_write` | `host_fs` | `untrusted` |
| `subprocess` | `subprocess` | `untrusted` |
| `net_send` | `network` | `untrusted` |
| `env_write` | `host_env` | `untrusted` |
| `ipc_send`, `process_send` | `ipc` | `untrusted` |
| `browser_storage_write` | `browser_storage` | `untrusted` |
| `db_write` | `database` | `untrusted` |
| `logging` | `logging` | `untrusted` |

plus ADR-0060's `code_execution` and `dom_injection`.

**`subprocess` is its own zone, not part of `host_fs`.** Shelling out to an external program (`pip`, `git`, `rustup`) is a different trust surface from writing to an arbitrary path — the program owns where its bytes land — so a `host_fs` claim does not fire on `subprocess.run`, and a claim that forbids shelling out names `prohibited_sink_zone: subprocess`.

**Your zones (open set).** The operator extends the vocabulary by declaring sinks in their own YAML. The PlazaFlow zones (`relay`, `compute_host`, `persistent_storage`) used as worked examples throughout this ADR are of this kind — they are not built-in. Hypergumbo's own self-claims add `dev_zone`, `install_artifact`, `tmp_artifact`, `user_cache`, `user_out` via `docs/hypergumbo-self-catalog/`. User-defined zones are first-class in `verify-claims` constraints and behave identically to built-in zones for taint-flow checking.

```yaml
# relay_communication.yaml — an operator's own sink catalogue
description: "Data sent to untrusted relays"
zone: relay
trust_level: untrusted

sinks:
  typescript:
    - module: ws
      methods: [WebSocket.send]
    - pattern: "relay*.send"
    - pattern: "relay*.write"

  rust:
    - module: tungstenite
      methods: [WebSocket::send, WebSocket::write]
```

```yaml
# host_filesystem.yaml — an operator's own sink catalogue, narrowing host_fs
description: "Writes to the compute host filesystem (not guest VM)"
zone: host_fs
trust_level: untrusted

sinks:
  typescript:
    - module: fs
      functions: [writeFile, writeFileSync, appendFile, createWriteStream]
    - module: fs/promises
      functions: [writeFile, appendFile]

  rust:
    - module: std::fs
      functions: [write, File::create, File::write_all, OpenOptions::open]
```

#### 2c. Sanitizer catalogs

```yaml
# taint_sanitizers/encryption.yaml
description: "Encryption converts plaintext to ciphertext"
transforms:
  - input_taint: plaintext
    output_taint: ciphertext          # Ciphertext is safe for relay zone
    functions:
      typescript:
        - crypto.subtle.encrypt
        - "Aes256Gcm.encrypt"
      rust:
        - aes_gcm::Aes256Gcm::encrypt
        - ring::aead::SealingKey::seal_in_place

  - input_taint: key_material
    output_taint: derived_key         # HKDF output is a derived key, not raw material
    functions:
      typescript:
        - crypto.subtle.deriveKey
        - crypto.subtle.deriveBits
      rust:
        - hkdf::Hkdf::expand
```

```yaml
# taint_sanitizers/vsock.yaml
description: "virtio-vsock is the approved channel for plaintext to VM guest"
transforms:
  - input_taint: plaintext
    output_taint: guest_local         # Data is now inside the VM — no longer host-visible
    functions:
      rust:
        - vsock::VsockStream::write
        - vsock::VsockStream::write_all
```

**Multi-label sanitizers: list-per-callee indexing.** A single sanitizer function may sanitize *multiple* input taint labels. The canonical case is a zone-barrier marker like `_safety_zone_barrier()` that hypergumbo's own self-audit declares as a sanitizer for every entry-point taint label (`runtime_cli_entry`, `install_gitleaks_entry`, `install_embeddings_entry`, …) — each declared on its own `transforms` row but pointing at the same callee. The sanitizer index used by `propagate_taint_structural` / `propagate_taint_ddg` keys on `(qualified_name, input_taint)` and stores a *list* per callee, not a flat dict — so each `(qualified_name → input_taint)` declaration is preserved rather than the last one overwriting the others. The structural BFS consults every entry whose `input_taint` matches the currently-flowing taint label; absence in the list means no sanitization on this path for this label.

### 3. Taint propagation

#### 3a. On native DDG (primary path)

> §3a's removal-COVERAGE ambition — closing the walk's escape sites so refutation
> fires at scale — is RETIRED by [ADR-0052](0052-taint-refutation-is-confirm-only.md).
> The removal CAPABILITY described below stays in force and is unchanged; what is
> retired is the goal of growing the coverage it needs. In practice the walk is
> confirm-only: measurement 0007 found ZERO of 153 `ddg_mixed` rows across 11
> repositories resting on a walk that ran and established no dependence.
>
> **PARTIALLY IMPLEMENTED — the walk runs and adjudicates.**
> Stated up front rather than as a trailing note, because a fragment read of the
> numbered steps below would otherwise be indistinguishable from a description
> of what the code does.
>
> **REMOVAL AUTHORITY (WI-kabif + WI-joluk).** The §3a arm keeps `False` and
> `None` apart. A walk that seeded on a recorded
> definition, followed every route out of it, and ended everywhere ACCOUNTED FOR
> — a §4 terminating summary or a barrier — without reaching a sink argument
> REMOVES the flow. `escaped` is ignorance and removes nothing; `not_attempted`
> never ran. WI-joluk's forfeit gate runs first and downgrades any `False` from
> a function whose CFG missed a call node in its body, so an exhausted walk over
> a demonstrably incomplete graph never reaches the removal.
>
> **Aliasing withholds, it does not remove (§7b).** A walk that would return
> `False` but relied on a definition another name may reach — an in-place
> store, a definition that reads its own target, a variable whose address is
> taken, a variable a nested function captures — returns `None` instead: the
> flow is WITHHELD (walk verdict `withheld`), neither removed nor reported, and
> a confirming verdict on its claim reads `inconclusive`. Removal therefore
> rests only on walks over values no unfollowed name can reach.
>
> **MEASURED EFFECT AT THE GRANT: ZERO.** hypergumbo-core reports 15 confirmed /
> 12 escaped / **0 refuted** across 27 walks, and the 11-repo cohort reports
> the same zero (153 `ddg_mixed` rows: 0 refuted / 14 escaped / 139
> not_attempted). These are live semantics over a currently empty class. They
> activate as escape sites close — the remaining ones on the self-tree belong to
> INV-mumov (1) and INV-linub (3). Forcing every escape closed yields 7 `False`
> on that corpus, which is the ceiling, not a prediction. `verify-claims`
> publishes `dataflow_coverage.flows_removed_by_walk` every run so the number is
> never inferred.
>
> **What `propagate_taint_ddg` does:** steps 1–4 run. `_ddg_taint_reaches` *is*
> this subsection's forward walk and has **four** production call sites. Two
> consume its `False`. On the §3a arm its `True` / `False` / `None` result
> becomes the `reached` / `refuted` / `escaped` walk verdict
> (`walk_verdict_for`), `withheld` when §7b's exposure was the only reason for
> `None`, and only `refuted` removes the flow. On the WI-fasub same-function
> sanitizer barrier arm a `False` earns `sanitized`, which DROPS the flow from
> a claim's violation set. On both arms an unearned `False` would be a live
> falsehood, which is why WI-joluk's forfeit gate and §7b's exposure record run
> on both. The other two — the return lift (`_walk_reaches_return`, INV-komoj)
> and the unfollowed-construct pass (`find_unfollowed_escapes`, INV-nohob) —
> read `True`, and, when the walk did not return it, whether the walk relied
> on an exposed definition (§7b's record, through the walk's `relied_on`
> out-parameter): the lift then lifts tentatively and the pass records an
> escape (WI-zaboh, §4c and §7b).
>
> **Step 3 runs for DECLARED summaries only.** §4b is wired; §4a inferred
> summaries are not, and the `FunctionSummary` dataclass has no
> `param_to_calls`. So the walk cannot follow a value ACROSS a call boundary
> and bails whenever the sink sits in a different function from the source —
> **76.3% of all never-ran walks** (measurement 0007, 11 repositories). Lifting
> that is WI-famig, not more catalogue work.
>
> **What it does NOT do: ADD a flow.** Inclusion is call-graph BFS — the walk
> mints nothing, so `inclusion_decided_by` reads
> `call_graph_reachability_minus_ddg_refutation`. The walk raises confidence to
> `precise` where it finds a dependence, and SUBTRACTS where it refutes one.
> Reading `analysis_method == "ddg"` as "this flow's inclusion was decided by
> data flow" is therefore the INV-sadah misreading.
>
> **The walk's keying and sink test.** It keys a definition on
> `(symbol_id, variable, def_line)` (#188, #203), and "tainted data reaches a
> sink" means *a tainted variable is an argument at the sink call site*
> (`taint.py::_ddg_taint_reaches`).

The target design: when a function has been analyzed by the native CFG builder + reaching-def solver (i.e., a def/use extractor exists for its language), taint propagation is a forward graph walk on the computed DDG edges:

1. **Identify taint sources.** For each DDG-analyzed function, match call sites against the taint source catalogs (§2a). If a call site's callee is a taint source, mark the variables receiving its return value with the corresponding taint label.
2. **Propagate through DDG edges.** Walk forward: if variable `v` is tainted at statement S, and a DDG edge connects S's definition of `v` to a use of `v` at statement T, then T inherits the taint.
3. **At call sites, apply function summaries (§4).** If the callee has a summary (inferred or declared), propagate taint through the call according to the summary's param-to-return and param-to-call mappings.
4. **At sanitizer calls (§2c), transform the taint label** (e.g., `plaintext` → `ciphertext`).
5. **If tainted data reaches a sink (§2b), record a taint-flow finding.**

**Short-name sink-matching disambiguation.** Sinks are declared with a module-qualified name (e.g., `multiprocessing.Queue.get`, `os.environ.get`). Edges, however, are not always resolved to a specific module: when the analyzer can't pin down a callee's origin, it emits a synthetic external dst of shape `{lang}:external:0-0:{name}:unresolved` (its kind token becomes `external_symbol` on the final graph, ADR-0037 ruling 4; the matcher reads the name and module slots, not the kind). A naive "match sinks by callee short-name" rule then fires the sink on every `.get()` call site in the codebase. The propagator picks the catalogue row in `taint._lookup_named_entry`, which applies the row-choice rule it shares with io-boundaries (`io_boundary.named_lookup_arm`, module comparison by `io_boundary._module_matches`):

- An entry whose qualified name is the callee wins outright.
- When the edge's dst carries a module hint, only entries that hint can name are candidates, preferring one whose module is the hint (e.g., callee module `os.environ` is compatible with sink module `os.environ` or with `os`). A present, mismatched module is a refusal, not a fallback.
- When the hint is absent, `external` or `<external>`, the analyzer didn't recover module information, and the shared kind-aware gate decides (`io_boundary.gate_named_entry`): an untyped method call never matches, and a free-function call may match only a function-kind entry. This is the overapproximation surface the post-DDG IR refinement pass below narrows.

This disambiguation runs at sink-match time and applies to both the DDG path here and the structural fallback in §3b.

**Post-DDG IR refinement pass for unresolved-external dsts** (`taint_refine.py::refine_external_edges`). When a function's analyzer cannot type-infer a method-call receiver (e.g., `x = os.environ; x.get(...)`), py.py emits the call as `python:external:0-0:get:unresolved` rather than guessing at the receiver's origin. The refinement pass — a §1c consumer that runs between `solve_reaching_defs` and the propagation step — recovers the module-of-origin when the DDG can prove it: for each `recv.method()` call site whose receiver is a local variable, it walks the DDG backward to the receiver's reaching definition, inspects the assignment's RHS for an import-rooted attribute chain (or a `from`-import alias), and rewrites `edge.dst`'s module segment from `external` to the recovered path (e.g., `python:os.environ:0-0:get:unresolved`). The rewritten dst then carries a module hint into `_lookup_named_entry`'s module filter, so the `external` exemption no longer applies to receivers that could be resolved. The pass selects candidate edges by `Edge.is_resolved` (ADR-0037 ruling 4), not by the dst's kind slot.

Scope follows the §1c accretion model: the refinement pass is a §1c-extractor consumer and therefore applies only to languages where a def/use extractor exists (Python today, Rust and TypeScript when their extractors land). Languages without a §1c extractor have no DDG to walk backwards through; their unresolved-external edges remain at the short-name-matching fallback by design, consistent with the ADR's per-language precision framing. Receivers that no DDG-resolution can recover — call-RHS bindings (`x = requests.Session()`), parameter receivers without a supported type annotation (WI-dozon pins annotated ones), closure captures — also remain unresolved; the refinement does not invent hints where the DDG cannot supply them, so the `external` exemption still covers those edges to avoid suppressing legitimate findings.

#### 3b. Structural fallback (no extractor for the language)

When a language lacks a def/use extractor, or a specific function exceeds the 4,000-definition bail-out threshold, taint propagation falls back to call-graph BFS — the Phase 1 structural approach:

1. Build a directed graph of call edges from taint sources to taint sinks.
2. For each source→sink path, check whether any sanitizer appears on the path.
3. If no sanitizer exists on *any* path from source to sink, report a violation.

This is strictly less precise than DDG-based analysis (it cannot distinguish between two variables in the same function), but it catches the most common class of violation: missing sanitizers on entire call paths.

**Dominance-based sanitizer checking.** The structural fallback uses a two-phase BFS to check sanitizer coverage: (1) compute the set of nodes reachable from the taint source *without* passing through any sanitizer function, (2) check whether any taint sink is in that set. This correctly handles cases where some paths are sanitized and others are not — a single unsanitized path from source to sink is a violation even if other paths are sanitized.

**A sanitizer in the SAME function as the source is invisible to this pass, permanently (WI-fasub).** The BFS seed is exempt from the barrier — it must be, since the seed is the taint origin and has to stay reachable — so a barrier called *from* the seed function is never consulted, and `plain = decrypt(t); safe = encrypt(plain); write(safe)` reports an unsanitized flow about code that visibly sanitizes. This is not a defect in the implementation of the fallback but a limit of what a call graph can express: "handler calls encrypt" and "handler calls write" are two edges with no order between them, and the graph is identical whichever order the source actually has, so no refinement of call-graph reachability can distinguish encrypt-then-write from write-then-encrypt. Deciding it requires statement ordering inside the seed function, which is available only where §3a's reaching-definition data exists — so `propagate_taint_ddg` honours the shape (running its forward walk twice, once with the sanitizer call sites as barriers, and earning the `sanitized` label only when the unrestricted walk confirms a dependence *and* the barrier walk exhausts every route with each step accounted for), and `propagate_taint_structural` cannot and never will. Every language without a def/use extractor is served by the structural pass, so this limit covers most of the catalogue; it is published per run in `dataflow_coverage.sanitizer_scope.same_function_honoured_by` rather than left to be rediscovered.

#### 3c. Mixed-coverage analysis

When some functions on a taint path have DDG data and others do not (due to missing extractors for some languages or per-function bail-out), the solver uses a **best-effort** strategy:

- DDG-analyzed segments provide variable-level precision.
- Non-DDG segments are bridged with structural reachability.
- The verdict reflects the weakest link: if a **critical path segment** (defined in §3d) lacks DDG coverage, the verdict is "Inconclusive (no DDG)" rather than "Confirmed" or "Violated."
- If the structural analysis alone is sufficient to confirm or violate (e.g., no call path exists at all, or the path clearly lacks a sanitizer), the verdict is reported at structural confidence without requiring DDG coverage.

#### 3d. Critical path segments

A function on a taint path is a **critical segment** if imprecision at that function could change the verdict. Specifically:

| Category | Why it's critical |
|----------|------------------|
| **(a) Source function** — contains the taint source | Imprecision here means we may mis-identify what is tainted |
| **(b) Sink function** — contains the taint sink | Imprecision here means we cannot distinguish tainted from untainted data reaching the sink |
| **(c) Sanitizer function** — calls a sanitizer | Imprecision means we cannot confirm whether the tainted variable is the one being sanitized |
| **(d) Fan-out function** — receives both tainted and untainted data and passes them to different callees | Structural analysis cannot distinguish which callee receives the tainted argument (e.g., function F receives one tainted and one untainted argument and passes them to different call targets) |

Functions that merely **pass data through** (call a callee with tainted arguments, return a tainted value) are **not** critical — structural reachability suffices for pass-through, because the function summary (§4) captures whether arguments flow to returns regardless of DDG coverage.

**Practical implication:** If the source function and the sink function both have DDG coverage, the verdict can be "Confirmed" or "Violated" even if intermediate pass-through functions lack DDG data.

#### 3e. Published coverage scope

`verify-claims` emits a `dataflow_coverage` block (envelope schema 1.8; rendered on the text surface too), because a per-flow `analysis_method` is uninterpretable without it. INV-karud clause (a3) requires that a reader can tell data-flow-adjudicated flows from call-reachability-only ones *from the emitted record*, and that "the scope of data-flow coverage may not be left to assumption". A finding labelled `structural` may mean the walk looked and found no dependence, or that nothing in this repository was capable of looking — opposite consequences for a security reader, identical evidence, which is §3c's mixed-coverage problem restated at the scale of a whole run.

The block carries, per analyzed language with a taint catalog: the catalog it would serve (`catalog_sources` / `catalog_sinks` / `catalog_sanitizers`) and four independent capability bits — `cfg_mapping`, `atomic_statement`, `def_use_extractor`, `ddg_spec` — with `dataflow_capable` their conjunction and `blockers` naming the missing ones. Four bits rather than one boolean because each is *individually* sufficient to keep the machinery silently inert: Rust shipped an extractor in March and emitted zero DDG edges for months while failing three at once, and Java shipped a `cfg_nodes/java.yaml` mapping for months while declaring no `atomic_statement` and registering no extractor (closed by WI-gotun), so a single "supported?" flag would have read `yes` for a language that could adjudicate nothing.

Two constants in the block state facts that no per-run measurement can:

- **`inclusion_decided_by: "call_graph_reachability_minus_ddg_refutation"`.** The walk raises a finding's confidence and may remove one it refutes, but it never adds one — so *every* reported flow, including every `ddg`-labelled flow, was included by call-graph BFS. Reading `analysis_method == "ddg"` as "this flow's inclusion was decided by data flow" is the misreading INV-sadah exists for. Emitting it as data rather than prose gives the claim the executable re-evaluation trigger R16 requires: when §3a's authority changes this value must change or its test fails.
- **`coverage_granularity: "language"`.** Capability is reported per language, and that is *not* a per-function completeness claim. Constructs the CFG does not model as statements (a Python `for ... else:` clause, a Go `select` case's `v := <-ch`) are invisible to def/use, so a language marked capable still contains functions the analysis cannot see into. Per-function coverage is the finer signal WI-joluk would produce (forfeit refutation for any function whose CFG statement extents miss a call node in its body); until then the honest granularity is the language, stated rather than implied.

**`sanitizer_scope` — the same disclosure for §2c (INV-karud clause b).** The sanitizer catalogue is far narrower than the source/sink one: 12 entries across 5 languages, every one cryptographic (`plaintext → ciphertext`, `key_material → derived_key`). So a repository-wide "0 sanitized flows" carries the same ambiguity §3e exists to remove — nothing was protected, or nothing *could* be, because the claims' taint labels and the sanitizers' input labels are disjoint sets. Measured on a nine-repo cohort, it is the second: zero sanitizer call sites across 95,950 taint call edges, with exactly one pre-gate name hit, correctly refused by §2c's resolution-aware gate (a bare unresolved `x.encrypt()` must not bind `Fernet.encrypt`). The block therefore carries the catalogue's size, the languages holding entries, the `input → output` categories it can express, `sanitizable_labels` (what a flow must carry to be reportable as sanitized at all), and `same_function_honoured_by` — a third declared constant, currently `["ddg"]`, whose test fails if the structural pass ever gains the ordering §3b says it cannot have. Categories and labels are derived from the loaded catalogue rather than listed, so extending it moves the disclosure without an edit.

### 4. Function summaries

#### 4a. Inferred summaries

After DDG analysis (via the native CFG builder and reaching-def solver), each analyzed function yields a summary:

```python
@dataclass
class FunctionSummary:
    """How a function propagates taint between its interface points."""
    symbol_id: str
    param_to_return: dict[int, bool]     # Does param N flow to return value?
    param_to_param: dict[tuple[int,int], bool]  # Does param N flow to out-param M?
    param_to_calls: dict[int, list[CallArgFlow]]  # Does param N flow to a call arg?
    return_sources: list[int]            # Which params contribute to return?
```

**`param_to_param` is not deferred.** TypeScript object mutation (`function init(config) { config.ready = true; }`) and Rust `&mut` parameter mutation are common in PlazaFlow's stack. The native DDG captures these flows — the summary inference logic must extract them. For languages without DDG data, `param_to_param` is conservatively assumed `True` for all mutable/reference parameters.

**Inference algorithm.** Given a function's DDG (set of definition→use edges computed by the reaching-def solver):

1. **`param_to_return`:** For each parameter P, walk forward through DDG edges from P's definition site. If any path reaches a use site inside a `return` statement, record `param_to_return[P] = True`.
2. **`param_to_calls`:** For each parameter P, walk forward through DDG edges. If any path reaches a use site that is an argument at position K of a call to function F, record a `CallArgFlow(callee=F, arg_index=K)` in `param_to_calls[P]`.
3. **`param_to_param`:** For each parameter P, walk forward through DDG edges. If any path reaches a use site that is a write/mutate of another parameter M (direct assignment, field write, or method call on M), record `param_to_param[(P, M)] = True`. In Rust, `&mut` parameters and `self` receivers are the primary targets; in TypeScript, any object parameter is a candidate.
4. **`return_sources`:** The inverse of `param_to_return` — which parameter indices contribute to the return value. Computed as a byproduct of step 1.

All walks are bounded by the function's DDG — no interprocedural chasing. If a function has no DDG (extractor unavailable or bail-out), the summary is conservative: `param_to_return[N] = True` for all N, `param_to_param[(N, M)] = True` for all mutable/reference parameter pairs.

These summaries are the bridge between intraprocedural and interprocedural analysis. When the taint solver encounters a call, it looks up the callee's summary to determine how taint propagates through the call.

#### 4b. Declared summaries (YAML)

For stdlib and framework functions whose source is not analyzed, summaries are declared in YAML:

```yaml
# function_summaries/typescript_stdlib.yaml
summaries:
  - function: "Buffer.from"
    param_to_return: {0: true}          # Input data flows to output buffer

  - function: "JSON.stringify"
    param_to_return: {0: true}          # Object flows to string representation

  - function: "crypto.subtle.encrypt"
    param_to_return: {1: true}          # Plaintext (arg 1) flows to ciphertext return
    sanitizes: {1: {from: plaintext, to: ciphertext}}

  - function: "Array.prototype.map"
    param_to_return: {0: true}          # Array elements flow to output
    callback: # Structured callback flow (replaces boolean callback_propagates)
      param_index: 1                    # Which outer arg is the callback (map's arg 1)
      caller_to_callback_args:          # How outer args map to callback params
        0: [0]                          # Outer arg 0 (array elements) → callback param 0
      callback_return_to_outer_return: true  # Callback return value flows to outer return

  - function: "Array.prototype.forEach"
    param_to_return: {}                 # forEach returns undefined
    callback:
      param_index: 1
      caller_to_callback_args:
        0: [0]                          # Array elements → callback param 0
      callback_return_to_outer_return: false  # forEach discards callback return

  - function: "Promise.prototype.then"
    param_to_return: {}                 # .then() returns a new Promise, not the callback return directly
    callback:
      param_index: 0                    # onFulfilled callback
      caller_to_callback_args:
        self: [0]                       # Resolved value of the promise → callback param 0
      callback_return_to_outer_return: true  # Callback return becomes new promise's resolved value

  - function: "console.log"
    param_to_return: {}                 # Sink — nothing flows out
    side_effect: true
```

```yaml
# function_summaries/rust_stdlib.yaml
summaries:
  - function: "Vec::push"
    param_to_self: {0: true}            # Argument flows into the Vec
    mutates_self: true

  - function: "String::from"
    param_to_return: {0: true}

  - function: "std::fs::write"
    param_to_return: {}
    side_effect: true                   # Sink — writes to filesystem
```

#### 4c. Return flow into callers (the `source_to_return` direction)

**Implemented** (INV-komoj), and not as an inferred summary: §4a stays unwired. A value a function RETURNS is followed into its callers by lifting the call, not by a second walk.

Inclusion (§3b) runs a call-graph BFS FORWARD from the function that reads a source, so a sink in a CALLER of that function is outside the reachable set. Without the lift, `def get(): return os.getenv("K")` with `send(get())` in the caller reads as a qualified clean (`confirmed_with_caveats`), where the same flow written inline reads `violated`.

The lift (`taint._lift_returned_sources`, shared by both propagators): when function F's return statement carries the value a source call in F defines, each call G makes to F is the point where that value enters G, which is what a source call site is. `(G, F, source)` joins the propagators' source call sites, and the forward BFS, the §3a walk in G (seeded on what G's call to F defines), the sanitizer barrier and the INV-karud collapse then decide the flow exactly as they decide a direct read. G may itself return the value, so the lift repeats from G.

"F's return carries the value" is decided positively, two ways:

1. **The source call sits inside one of F's return statements** (`return os.getenv("K")`). This needs no reaching-def data, so the structural arm asks it too. It is the filed instance: the helper defines nothing and has no DDG edge at all.
2. **The §3a walk over F, with F's return lines as its targets, returns `True`.** This is the same walk, with the same INV-fumod inheritance rule, that decides whether a value reaches a sink argument.

An `escaped` walk lifts nothing. That is a deliberate false-negative residual: lifting on ignorance would seed every caller of every function a source value merely passed through.

Not a return of the value:

- A return statement that also calls an I/O primitive other than the source (`return os.path.exists(os.getenv("P"))`). This is INV-fumod's rule: a result from the far side of a boundary is not a computation on the argument.
- A return statement that calls a sanitizer for the label. The walk's routes treat the label's sanitizer lines as barriers too.
- A source whose entry says `return_tainted: false`, and a callee-seeded (`start_at: callee`) source.
- A `return` inside a nested callable. Each function's own return statements, with their full line extents, are read from the AST (`ddg_build.return_statement_spans`), stopping at every node that opens a callable scope. The CFG cannot be used for this: it descends into nested callables and records only start lines.

**Which result carries the value.** A multi-value return hands the caller one variable per position (`name, err := get()`). Seeding the caller on all of them would taint `err`, and every Go caller that propagates the helper's error would then "return the value", so the lift would climb every error chain above a source. `ddg_build.return_statement_spans` therefore records the identifiers in each result position of each return statement. The lift records the positions the walk's tainted variable occupies there, a tail call (`return get()`) passes them through, and the caller is seeded only on the variables its call defines at those positions. This applies both to the caller's own return test and to its §3a sink walk. Two cases fall back to seeding every variable: an arity mismatch (Go's extractor drops `_`, so `_, err := get()` mismatches), and a value that sits in no result position. The positions also include every one that names a variable the value was STORED INTO on its route (an exposed definition the walk visits, §7b): `a.key = k; return a, k` returns the value at `a`'s position as well as `k`'s, and `mApp, _ := NewApp()` receives it (WI-zaboh). An heir that is not a store target adds nothing (`v, err := f(secret)`), which keeps the error chain out.

**A return reached only through an alias is a TENTATIVE lift** (WI-zaboh). The walk follows names, so in `s = [""]; t = s; t[0] = secret; return s` it exhausts along `t` and reaches no return. When the walk to the return relied on an exposed definition (§7b) and reached no return, F is lifted into its callers tentatively, but only through a return statement that names a variable of the exposed variable's alias group (`taint._alias_group`: the names a call-free statement of F connects it to, flow-insensitively: `t = s`, `t := obj.items`, `p := &buf`), at the positions that name one. Every flow that descends from a tentative entry (including a further lift from it) is diverted to `withheld_flows` with the helper's exposed site, never reported: a confirming verdict on its (label, sink zone) reads `inconclusive`, and a violated verdict is unchanged. Of the three options (lift and report; withhold every confirming verdict on the source label; lift and withhold the descendant flows' (label, zone)), this is the one that neither reports a flow the analysis did not find nor withholds verdicts on sink zones the value never reaches; the corpus measurement is in the WI-zaboh commit.

The lifted seed's BFS omits the call the value came out of, when G calls F on exactly one line. A value a call returns cannot be that call's argument (`_source_and_sink_are_one_call`'s rule, INV-lozat), and that edge leads only to F's own sinks, which F's own read already reports.

Only a caller that receives the return is lifted into: an invocation edge (the call family, `calls` / `instantiates`). The forward BFS also walks a framework dispatch, a callback registration and a protocol call, because each hands the callee data the caller controls. None of them hands the callee's return back to the edge's source; a protocol client's read of the response is a `net_recv` source of its own.

The machinery's existing limits apply unchanged:

- There is no depth bound, because the BFS has none.
- Recursion ends on a visited set: each `(caller, callee, source)` is lifted once, by the shortest chain.

A finding reached this way names the functions in `source_returned_by`. These are the functions whose return carried the value to `source_symbol`, sorted, and unioned on a collapsed row. The field is on `TaintFlowFinding` and on the verify-claims evidence row.

**Coverage by language.** Tested with a helper that returns a source and a caller that passes the value to a sink:

- **Lifts:** Python, Go, Java, C, JavaScript and TypeScript function declarations, and Rust's explicit `return`.
- **Does not lift:** expression-bodied callables, because nothing in them is a return statement. This covers Rust tail expressions (`fn get() -> String { env::var("K").unwrap() }`), JavaScript and TypeScript arrow expression bodies (`() => process.env.K`), and Python lambdas.
- **Never lifts:** languages without a registered DDG spec. Neither arm has return spans for them.

### 5. Cross-language taint propagation

Hypergumbo's existing linkers create edges across language boundaries: `wasm_bindgen`, `tauri_ipc`, `napi`, `grpc`, `pyffi`. Taint propagation extends through these edges using the function-summary mechanism:

1. A WASM-exported function has an inferred summary on the Rust side (from its DDG analysis).
2. The `wasm_bindgen` linker edge connects a TypeScript call to the Rust function.
3. When the taint solver encounters the call on the TS side, it looks up the Rust function's summary to determine if the tainted TS argument flows to the Rust return value or to a Rust-side sink.

No new linkers are needed — existing linker edges provide the call connectivity, and function summaries (§4) provide the argument-to-parameter data-flow mapping. However, this means every cross-language bridge function needs either an inferred summary (from DDG analysis of the callee's source) or a declared summary (YAML). Bridge functions without summaries receive the default conservative summary (all parameters flow to return), which is sound but may produce false positives.

**Rust has full DDG coverage.** Since Rust has a native def/use extractor (§1c), both sides of TypeScript↔Rust bridges (WASM bindgen, Tauri IPC) have DDG precision. Taint flowing from TypeScript CRDT reads through WASM exports into Rust relay code — or from Rust crypto outputs back through wasm-bindgen to TypeScript — is tracked with variable-level accuracy on both sides of the bridge.

**Serialization boundary semantics.** Existing linker edges model call connectivity, not data serialization. When data crosses an IPC bridge (Tauri IPC, gRPC, WASM), it is typically serialized (JSON, protobuf, wasm-bindgen encoding) on one side and deserialized on the other. The taint solver treats all IPC bridge boundaries as **taint-transparent by default**: the deserialized value on the receiving side inherits the taint labels of the serialized value on the sending side. This is the sound overapproximation — serialization does not sanitize data, it only changes its encoding. If a specific serialization step *does* sanitize (e.g., a custom serializer that strips sensitive fields), it can be modeled as a sanitizer in the taint catalog (§2c). The default transparency avoids requiring declared summaries for every serialization/deserialization function pair.

**Caveat: serialization functions still need function summaries for intraprocedural taint flow.** Bridge-level transparency handles taint propagation *across* the linker edge, but the taint solver also needs to track taint *to* the serialization call within the sending function. For example, in `const payload = JSON.stringify(plaintextData); ipcRenderer.send("channel", payload);`, the solver must know that `JSON.stringify` propagates taint from arg 0 to its return value — otherwise taint is lost at the `stringify` call before it reaches the bridge. This means every serialization library used at an IPC boundary requires a declared summary in §4b. The §4b examples include `JSON.stringify` and `Buffer.from`, but this is an ongoing catalog maintenance burden: each new serialization library (msgpack, protobuf-ts, serde_json, etc.) requires a summary entry. Phase 3 should include a survey of serialization libraries used at IPC boundaries in the target codebase and ensure summaries exist for all of them.

**Mitigation: default-conservative summaries for unknown functions.** To reduce the catalog maintenance burden, the taint solver applies a default summary for functions without an explicit YAML declaration: all parameters are assumed to flow to the return value (`param_to_return[N] = True` for all N). This is the sound overapproximation — taint is never silently lost at an undeclared function call. The cost is potential false positives (an undeclared function that discards its input would still propagate taint through it), but this is preferable to false negatives (silently dropping taint). Additionally, a heuristic name-matching rule treats functions whose names match common serialization patterns (`serialize`, `stringify`, `encode`, `marshal`, `to_json`, `to_bytes`, `into_bytes`, `to_string`) as `param_to_return: {0: true}` with high confidence. Explicit YAML summaries override both defaults. This means the system works out-of-the-box for common serialization libraries without requiring per-library catalog entries, while still allowing precise summaries for edge cases.

For the virtio-vsock bridge (PlazaFlow-specific): the vsock channel is modeled as a sanitizer (§2c) that transforms `plaintext` → `guest_local`, reflecting that data crossing into the VM guest is no longer on the host filesystem but is visible inside the VM.

**Per-language propagation pass for `verify-claims`.** Linker edges enable cross-language taint flow at the bridge boundary, but the per-language *sink* declarations are not language-tagged in the catalogs — a sink declared on the Elixir method `HTTPoison.get` is indistinguishable from the Python method `dict.get` once both are stored under the short callee name `get`. Without an additional filter this produces O(N×M) spurious cross-language matches: every Python `.get()` call in the codebase fires against the Elixir HTTPoison sink declaration. The `verify-claims` consumer therefore invokes propagation **once per language**, with each language's sources, sinks, and sanitizers restricted to that language's catalog entries — preserving genuine cross-language flow through linker edges (which connect symbols carrying their own language tag) while preventing the short-name collision. The §3a module filter (`_lookup_named_entry` → `_module_matches`) handles the same problem at sink-match granularity within a single propagation run; the per-language outer loop handles it across runs.

### 6. Enhanced `verify-claims`

Extend `verify-claims` to support taint-flow claims alongside the existing structural claims:

```yaml
# security-claims.yaml
claims:
  # Existing structural claims (ADR-0016) still work:
  - id: SC-001
    text: "No subprocess calls exist in the relay module"
    constraint:
      boundary: subprocess
      must_not_exist:
        in_files: ["relay/**"]

  # New taint-flow claims:
  - id: TF-001
    text: "Relays never see plaintext document content"
    taint_flow:
      source_taint: plaintext
      prohibited_sink_zone: relay
      allowed_sanitizers: [encrypt_content, encrypt_navigation, encrypt_attribution]

  - id: TF-002
    text: "Decrypted content is never written to the host filesystem"
    taint_flow:
      source_taint: plaintext
      prohibited_sink_zone: host_fs
      allowed_sanitizers: [vsock_channel]  # Plaintext may reach VM guest via vsock (modeled as sanitizer: plaintext → guest_local)
      note: "vsock is the approved channel for plaintext to VM guest; see taint_sanitizers/vsock.yaml"

  # NOTE: `allowed_paths` and `exceptions` (e.g., function_pattern matching,
  # requires_flag, severity overrides) are deferred to a future phase.
  # Phase 1 supports: source_taint, prohibited_sink_zone, allowed_sanitizers, note.
  # The three core claim fields already cover TF-001 through TF-004.
  # allowed_paths/exceptions add PlazaFlow-specific complexity that should be
  # validated against real usage before committing to the schema.

  - id: TF-003
    text: "Ephemeral awareness data is never persisted"
    taint_flow:
      source_taint: ephemeral
      prohibited_sink_zone: persistent_storage
      note: "Awareness state should flow only through WebRTC, never to relay snapshots"

  - id: TF-004
    text: "Fragment key material does not leak beyond HKDF derivation"
    taint_flow:
      source_taint: key_material
      prohibited_sink_zone: [relay, host_fs, net_send]
      allowed_sanitizers: [hkdf_derive]
      note: "Derived keys (content/nav/attribution DEKs) are allowed to flow; raw fragment key is not"
```

Verdicts become more precise:

| Verdict | Meaning |
|---------|---------|
| **Confirmed** | No taint-flow path exists from source to prohibited sink |
| **Confirmed (sanitized)** | Paths exist, but all pass through an allowed sanitizer |
| **Violated** | Taint flows from source to sink without sanitization — with exact path |
| **Inconclusive (no DDG)** | A critical path segment (source, sink, or sanitizer function — see §3c) lacks DDG coverage (language not supported, bail-out, or budget cap) |
| **Inconclusive (opaque)** | Path crosses an opaque boundary (native code without source) |

**Degradation policy for mixed-coverage paths.** When a taint path passes through both DDG-analyzed functions and non-DDG functions (due to language support gaps, bail-out, or budget cap), the solver uses a **best-effort** strategy: structural reachability (ADR-0016) fills gaps in the DDG. The verdict is "Inconclusive (no DDG)" only if the gap is on a *critical segment* of the path — a function containing the taint source, the taint sink, or a sanitizer call (see §3c for the full definition). Pass-through functions that merely forward data do not trigger "Inconclusive" because their function summaries (§4) capture argument-to-return flow regardless of DDG coverage. If the structural analysis alone is sufficient to confirm or violate (e.g., no call path exists at all, or the path clearly lacks a sanitizer), the verdict is reported at structural confidence without requiring DDG coverage. This prevents a single unsupported function from downgrading every claim to "Inconclusive."

### 7. Scope boundaries

#### 7a. Included capabilities (with precision limits)

> STILL UNWIRED, and NOT superseded. `is_field_tainted` has zero production
> callers. [ADR-0052](0052-taint-refutation-is-confirm-only.md) declined
> INV-busis's option (b), which proposed repurposing this section as an
> escape-CLOSING device so §3a could refute more often; it decided nothing about
> the propagation design below, whose recall value remains an open question.
>
> - **Field-sensitivity lite (Phase 2).** While full alias analysis is excluded (see §7b), *direct* field access on tainted objects is common enough — especially in CRDT-heavy code — that ignoring it produces unacceptable false positive rates. Phase 2 includes a limited form of field sensitivity: taint propagates through `.` member access and method returns on tainted receivers. Specifically:
  - If `x` is tainted, then `x.field`, `x.method()`, and `x[key]` inherit `x`'s taint.
  - If `obj.field = tainted_value`, then `obj.field` is tainted but `obj.other_field` is not (field-level granularity for direct writes).
  - Aliased references (`y = x; y.field`) propagate taint through the assignment chain (covered by reaching definitions), but indirect aliasing (`container.get("key")` returning the same object as a different `container.get("key")` call) is not tracked.

  This covers the CRDT method-chain pattern that motivates the ADR:
  ```typescript
  const map = doc.getMap("blocks");     // tainted: crdt_content (source catalog)
  const block = map.get(blockId);       // tainted: method return on tainted receiver
  relay.send(JSON.stringify(block));     // violation: tainted data reaches relay sink
  ```
  Without field-sensitivity lite, the solver would either (a) conservatively taint everything touched by any tainted object (too many false positives) or (b) lose taint at field accesses (false negatives — unacceptable for a security tool). This middle ground handles direct access patterns without requiring pointer analysis.

#### 7b. Excluded capabilities

- **Alias analysis.** The solver follows a value through the names that reaching definitions connect (`x = secret; y = x; z = y`). It does not track which other names refer to the same object: if `obj.field = secret` and `other_ref.field` later reads the same object, nothing connects the two. A walk therefore never removes a flow on the strength of a route it could not see. When the walk exhausts every route it can follow, but one of the definitions it relied on wrote the value into memory another name may reach — an element, field or dereference store into the variable, a definition that also reads the variable, a variable whose address is taken, or a variable a nested function captures — the flow is neither removed nor reported: it is WITHHELD (walk verdict `withheld`, escape reason `unmodeled_alias`), counted in `dataflow_coverage.flows_withheld_by_walk`, and a confirming verdict on its claim's source label and sink zone reads `inconclusive`. The same walk earns no `sanitized` credit on the same-function sanitizer arm. Only a walk that followed no exposed definition may remove a flow.

  The record behind it is `ddg_build.RepoDdg.exposure` (`cfg.exposed_definitions`), computed per walked function from the syntax tree: the store forms are the `store_target` key of `cfg_nodes/<lang>.yaml` (assignment node types and the element / field / dereference target node types; the store detector reads the assignment's target NODE), the address-of forms are its `address_of` key and, for an address taken with no `&` written, its `receiver_address_of` key (Go: `t.Get` or `t.Get()` where `Get` is declared with a pointer receiver is `(&t).Get`; the method names are collected from every declaration in the repository's files before any function is walked and matched by name, since the walk has no types; a value receiver copies `t` and is not listed; a Python, JavaScript or Java bound method holds the object, not the variable, and needs no entry; WI-bamuj), the capture scope is its `nested_function` key together with its `capture_scope` key (forms that read enclosing names later but are not nested functions to the CFG builder: Python's generator expression, a JavaScript / TypeScript class field initialiser; a Python `lambda` is a nested function since WI-pubat), and the self-referencing definitions are the def/use records, which the rule reads and never changes. The withhold is scoped by (source label, sink zone), because the walk knows the sink. Known limits: a store made by a call the walk treats as terminating is not seen (reproduced: Python `print(x, file=buf)` under the shipped `builtins.print` summary; a user-supplied terminating summary for a callee that stores is credited and disclosed as such); a pointer-receiver method of a type declared outside the repository (`u.String` on a `net/url.URL`) is not seen, because its declaration is not read; a JavaScript / TypeScript `static` field initialiser runs where it is written but counts as a capture scope, so a name it mentions is withheld although no later read exists; the return lift and the unfollowed-construct pass read the record through the walk's `relied_on` (every exposed definition visited, whatever the walk returns, and a store on the source line the DDG holds no edge for), and act only through the exposed variable's alias group (§4c; a construct whose statement uses a name of the group is an escape), so a name that receives the object from a call is not seen; a real copy that the syntax cannot tell from an alias (Python `t = s[:]`, a Go struct value `b := a`) is withheld although no alias exists.

- **Path sensitivity.** The solver does not track which branch conditions hold at each point. It knows that `encrypt()` is on one path and `send()` is on another, but it does not prove they are mutually exclusive. Overapproximation (false positives) is preferred over underapproximation (missed violations).

- **Whole-program analysis.** The solver is intraprocedural + function summaries. It does not build a whole-program DDG. This bounds both cost and complexity. A value RETURNED to a caller is followed by lifting the caller's call site into a source (§4c), not by a whole-program walk.

- **Dynamic dispatch precision.** If a method call resolves to multiple candidates (virtual dispatch), all candidates' summaries are unioned. This is sound (no missed flows) but imprecise (may report flows that cannot actually happen).

- **Def/use extractors for all 119 languages.** Extractors exist only for languages where someone has contributed one (Python first, then Rust, then TypeScript, etc.). Languages without an extractor fall back to structural analysis (ADR-0016 call-graph tracing). The accretion model (§1e) provides a clear path for expanding coverage as demand arises.

- **Closure capture taint.** If a tainted value is captured by a closure and the closure is passed to a higher-order function like `Array.map()`, the map output should inherit taint. Declared function summaries (§4b) express structured callback flow via the `callback` schema — which outer arguments map to which callback parameters, and whether the callback return flows to the outer return. This handles *argument-mediated* taint flow through higher-order functions (e.g., tainted array elements flowing through `map`'s callback). However, *capture-mediated* taint flow — where the closure captures a tainted variable from the enclosing scope and uses it in the callback body — requires analyzing the closure's capture set: which variables from the enclosing scope does the closure reference? Initial approach: conservative overapproximation. If any captured variable is tainted, treat the closure's return value as tainted. This may produce false positives (e.g., a closure captures both a tainted value and an untainted value, but only returns the untainted one). Precise closure capture analysis is a future refinement.

## Consequences

### Positive

- **`verify-claims` becomes evidence-backed.** Security claims about PlazaFlow's encryption, key isolation, and data separation can be checked against actual variable-level data flow, not just call-graph reachability.
- **Slicing improves.** The DDG edges enable data-flow-aware slicing: "show me everything that the return value of `decrypt()` actually flows to" instead of "show me everything 3 hops away."
- **IO boundary analysis becomes precise.** False positives where a function calls both `encrypt()` and `send()` are eliminated — only paths where plaintext data actually reaches the send are flagged.
- **YAML-driven extensibility.** New taint types, sources, sinks, and sanitizers are added by writing YAML, not code. Same pattern as IO primitives and dataflow patterns.
- **No external dependencies.** Pure Python implementation — no JVM, no subprocess coordination, no external tool versioning. `pip install hypergumbo` gets the full taint analysis capability for languages with extractors.
- **Full Rust coverage from day one.** Rust has a native def/use extractor, closing the gap for PlazaFlow's three Rust-side taint claims (TF-001, TF-002, TF-004). Both sides of TypeScript↔Rust bridges have DDG precision.
- **Accretion model.** The system grows as contributors add def/use extractors, taint catalogs, and function summaries — the same way hypergumbo already grows with IO primitive catalogs, dataflow patterns, and language analyzers. LLMs can assist at development time (generating draft extractors and catalogs), keeping the barrier to contribution low while the runtime stays fully deterministic.
- **Project-agnostic infrastructure.** While PlazaFlow is the first client and motivating use case, the entire infrastructure (CFG builder, reaching-def solver, taint propagation engine, function summaries, `verify-claims` extensions) is project-agnostic. PlazaFlow-specific artifacts are limited to its own taint catalogues and claim YAML files. If PlazaFlow's architecture changes, only those YAML files need updating — the core infrastructure, built-in catalogs, and def/use extractors are unaffected.

### Negative

- **Native infrastructure maintenance.** The CFG builder (~700-1,000 lines including semantic hooks), reaching-def solver (~100-150 lines), and tree-sitter normalization mappings (YAML per language) become code hypergumbo maintains. Risk is low for the algorithms — these are well-understood with stable implementations (the same algorithms Joern uses, ported to Python). The YAML mappings and semantic hooks carry ongoing maintenance cost: tree-sitter grammar updates may require mapping updates (see §1a normalization discussion), and new languages may occasionally require new semantic hooks (though the existing set covers the most common non-standard control-flow patterns).
- **Per-language extractor effort.** Each new language needs a def/use extractor (~200-1,000 lines depending on language complexity). Languages without extractors fall back to structural analysis. This is incremental investment, not upfront cost — extractors are contributed as demand arises.
- **Serialization summary maintenance burden.** Every IPC boundary in a polyglot app involves serialization, and each serialization library requires a declared function summary (§4b) to avoid losing taint at the serialization call before it reaches the bridge. Each new serialization library adopted by a target project requires a new summary entry, making this an ongoing catalog maintenance cost that scales with the number of IPC boundaries and serialization formats in use.
- **Overapproximation.** Without full alias analysis or path sensitivity, the solver will report some false positives. Field-sensitivity lite (§7) reduces the most common false positive sources (method chains on tainted objects), but indirect aliasing and branch-condition interactions will still produce noise. This is acceptable for a security-oriented tool (false positives are preferable to false negatives), but users should expect some noise. See §9 for the precision measurement plan.
- **Increased test surface.** CFG builder, reaching-def solver, def/use extractors, taint propagation, function summaries, and cross-language flow each need thorough testing. 100% coverage requirement applies. See §8 (Testing Strategy) for approach.

### Relationship to existing ADRs

| ADR | Relationship |
|-----|-------------|
| ADR-0012 (multi-pass) | Native DDG computation is a new pass in the multi-pass pipeline (between Pass 1 analysis and taint propagation) |
| ADR-0015 (dataflow access modes) | Taint labels extend `Edge.meta` alongside existing `access_mode`. See interaction details below. |
| ADR-0016 (IO boundaries) | Taint-zone analysis replaces call-graph BFS with DDG-backed tracing for languages with extractors; structural tracing remains the fallback |

#### Interaction with ADR-0015 `access_mode` metadata

ADR-0015's `access_mode` field (read/write/mutate/delete) classifies what an edge *does*. Taint labels classify what data an edge *carries*. These are complementary, not competing:

- **`access_mode` can inform taint propagation direction.** A `write` edge from function A to shared state S means A's taint can flow *into* S. A `read` edge from S to function B means S's taint flows *into* B. Taint propagation does not consult it yet: `taint.py` reads neither `access_mode` nor `data_direction`, so every edge it follows gets the conservative treatment below. When it does, it uses the same directional logic as the dataflow-aware slicer in `slice.py` (forward: follow write/mutate; reverse: follow read), and takes an FFI bridge's direction from `data_direction` ([ADR-0038](0038-access-mode-contract.md) ruling 3), not from `access_mode`.
- **Taint labels are stored in `Edge.meta` alongside `access_mode`.** New keys: `taint_labels` (list of active taint tags on this edge), `taint_sanitized_by` (sanitizer that transformed taint on this edge, if any). These do not conflict with existing `access_mode`, `data_direction`, or `channel` keys (`dest_access_mode` was removed by ADR-0038 ruling 3).
- **The dataflow-aware slicer (`--dataflow` flag) and taint analysis are complementary.** A future `--taint` slice flag could filter to edges carrying specific taint labels, analogous to how `--dataflow` filters by `access_mode`. This is not in scope for this ADR but is a natural extension.
- **Edges without `access_mode` are taint-propagated conservatively.** If an edge lacks ADR-0015 metadata (e.g., a plain `calls` edge from a language without dataflow YAML), the taint solver treats it as a potential propagation path in both directions. This matches the existing graceful-degradation behavior in `slice.py`.
- **Precedence rule: DDG edges supersede `access_mode` annotations for taint propagation.** When a function has DDG coverage (a def/use extractor produced reaching-def edges), the taint solver uses DDG edges for intraprocedural propagation and ignores `access_mode` annotations on call edges *within* that function — the DDG provides strictly more precise information. `access_mode` annotations remain authoritative for (a) functions without DDG coverage (structural fallback), (b) edges between functions (interprocedural call edges where `access_mode` informs propagation direction), and (c) the dataflow-aware slicer (`--dataflow` flag), which is independent of taint analysis. This mirrors the existing precedence pattern in `dataflow.py` where linker-provided annotations override automatic annotations — the more precise source wins.

## Phased Implementation

**Not all planned phases run.** Phase 1 (structural taint) is live and is what every production verdict rests on. Several Phase 2–4 deliverables were implemented, tested to 100% coverage, closed `done` — and have no production consumer. Measured 2026-08-02; each is tracked. The phasing below records what each phase *delivered* and where its anchor commits are, with a Runs column stating whether it affects output today.

| Phase | Scope | Status | Runs? |
|-------|-------|--------|-------|
| 1 | Taint catalogs + structural taint flow | Shipped (Phase 1 commit `d7f43332d7`) | **Yes** — every production verdict |
| 1b | Precision measurement against synthetic + open-source fixtures (§9) | Carried out; informed Phase 2 prioritization | n/a |
| 2 | Language-parameterized CFG builder + reaching-def solver + Python / Rust / TypeScript def/use extractors (core patterns) + field-sensitivity lite (§7) | Shipped (CFG builder `6afcd40b03`, solver `7a0728b3c2`, Python `509de245f1`, Rust `b8fc35d173`, TypeScript `7e2ee83a90`) | **Split, and no longer a matter of prose — see §3e.** CFG builder + solver + Python and Go extractors: yes. Rust and TypeScript: **now yes** — WI-tohuk added `atomic_statement` to `rust.yaml` / `typescript.yaml` and force-imported both modules, closing the two independent reasons they emitted zero DDG edges for months while sitting at 100% coverage. **JavaScript: now yes (WI-nonad)** — the TypeScript extractor registered a second time under the `javascript` key, a spec walking every extension `taxonomy.LANGUAGES` files under `javascript` (`.js`/`.mjs`/`.cjs`/`.jsx`; the TypeScript spec likewise walks `.ts`/`.tsx`/`.mts`/`.cts`, parsing `.tsx` with the JSX-capable `tsx` grammar -- WI-fovus), and a `cfg._CFG_MAPPING_ALIASES` entry pointing at `typescript.yaml`, whose header already asserted it covers both grammars. It is the more consequential of that pair: TypeScript has 6 catalogued sources and **zero** sinks, JavaScript has 50 and **83**. All five are covered by a wiring gate over every *registered* extractor rather than a per-language checklist. **Java: now yes (WI-gotun)** — `java_def_use` registered, `atomic_statement` and `call_node_types` added to `cfg_nodes/java.yaml`, and a spec that names callables through `java.py`'s own rule. **C: now yes (WI-himob)** — `c_def_use` registered, a new `cfg_nodes/c.yaml` (conditionals, loops, switch, `call_node_types`, `atomic_statement`), and a spec named through `c.py`'s `_get_function_name`; C++ is not covered. **§7a field-sensitivity: still NO production caller** (`is_field_tainted`). **§3a propagation: the walk raises a finding's confidence, removes a flow it refutes, and withholds a flow whose walk relied on an exposed definition (§7b); inclusion is decided by call-graph reachability minus refutation**; see §3a and the `inclusion_decided_by` constant in §3e. The per-language state above is computed and emitted at runtime by `dataflow_scope`, so this row cannot silently decay the way its predecessor did. |
| 2b | Rust hard patterns: borrow aliases, `ref`/`ref mut` bindings | Shipped (`03dee372c3`) | No — downstream of the Rust extractor, which has no production caller |
| 3 | Function summaries (inferred from DDG + YAML-declared) | Shipped (inferred `942100377c`, declared `2df1ec8bf0`) | **Split.** **§4b DECLARED: yes.** `propagate_taint_ddg` calls `load_function_summaries()` (`taint.py:3363`) and its declared terminating entries feed `_use_site_terminates` (#197). **§4a INFERRED: no.** `infer_summary` has zero production callers, and the shipped `FunctionSummary` omits `param_to_calls`, `param_to_param` and `symbol_id` — the first of which is what a cross-function walk needs (WI-famig). `infer_summary` also computes `return_sources` and drops it on the floor: the local is built and the return statement omits it. |
| 4 | Cross-language taint propagation via existing linkers | Shipped (`749a73b47f`) | **Partly.** The bridge edge-types are admitted to the BFS, which is live. The §5 mechanism that looks up a callee's *summary* is dead with Phase 3. |

The original ordering had Rust first (motivated by PlazaFlow's trust-boundary verification needs) with Python as a fallback if PlazaFlow code was delayed; the actual landing order put Python first via the accepted-ADR revision (see `fad503239213` and the "Python is the first extractor" rationale in Context). Phase 1 and Phase 2 together produce structural and DDG-precise taint analysis; Phase 2b extends Rust precision for borrow-mediated mutation; Phase 3 enables interprocedural taint flow via summaries; Phase 4 extends propagation across language boundaries via the existing linker edge types.

**Production deployments.** PlazaFlow (the motivating use case in Context) consumes Phase 1 through Phase 4 once its codebase exists. The first in-tree deployment is hypergumbo's own self-audit: `docs/hypergumbo.claims.yaml` declares per-CLI-entry-point taint-flow claims (every runtime subcommand prohibited from reaching `host_fs` / `network` / `subprocess` / `install_artifact` / `dev_zone`), `docs/hypergumbo-self-catalog/` declares the sources / sinks / sanitizers those claims reference (loaded through the claims file's `extra_catalogs:`), and `hypergumbo verify-claims docs/hypergumbo.claims.yaml` runs the full pipeline (per-language outer loop → CFG → def/use post-pass → reaching-def → **structural** propagation with module filtering). Two corrections to what that sentence used to claim: the module filter named `_sink_module_compatible` never ran (see §3a), and the propagation is structural — `propagate_taint_ddg` decides inclusion by call-graph BFS and uses DDG data only to select a confidence label. The wrapper-discipline pattern documented in `SECURITY.md` (`safety_zones.py`'s `cache_write`, `user_out_write`, `install_artifact_copy`, …) is the operator-supplied artifact that makes path-bounded zone claims expressible against this ADR's sink-by-callee-name matching model.

### 8. Testing strategy

Hypergumbo requires 100% test coverage. The native architecture introduces several new subsystems that need structured testing:

- **Structural taint flow (Phase 1).** End-to-end tests with synthetic call graphs verifying dominance-based sanitizer checking. Test cases: (a) all paths sanitized → confirmed, (b) one unsanitized path among sanitized paths → violated, (c) no paths exist → confirmed, (d) source and sink in same function → violation detected structurally. Taint catalog loading and matching tested against the existing IO primitive catalog test patterns.

- **CFG builder (Phase 2).** Unit tests verifying CFG structure for small programs (5-20 lines each). Test cases per control-flow construct: sequential, if/else, while/for loops, break/continue, return, try/catch, switch/match. For each test, verify entry/exit blocks, edge types, and statement ordering against hand-computed expected CFGs. YAML CFG node mappings tested for each supported language.

- **Reaching-def solver (Phase 2).** Unit tests verifying fixpoint computation on hand-crafted CFGs. Test cases: (a) single straight-line block, (b) diamond branch (definition on one branch only), (c) loop with redefinition, (d) multiple definitions of the same variable. Verify gen/kill sets and final reaching-def edges.

- **Def/use extractors (Phase 2+).** Each extractor tested independently with small source files. At least 10 test programs per language, covering: simple bindings, pattern destructuring, reassignment, field access, method calls, loop variables, closures, and early return (`?` for Rust). Tests verify that `extract()` returns the correct `defines` and `uses` lists for each AST node.
  - **Graceful degradation:** Tests verify that languages without extractors fall back to structural taint flow without errors.

- **Taint propagation (Phase 2).** End-to-end tests from taint source to sink, including sanitizer transforms. Test both "taint reaches sink" (violation) and "taint is sanitized before sink" (confirmed) paths. Use pre-computed DDG data (from the native solver on small test programs) to test DDG-backed propagation.

- **Function summaries (Phase 3).** Test both inferred summaries (verify that the inferred summary from DDG data matches hand-computed expectations) and declared YAML summaries (verify that the solver consults them at call sites).

- **Cross-language flow (Phase 4).** Integration tests with small polyglot fixtures (TS + Rust via WASM, TS + Rust via Tauri IPC) verifying taint propagation across linker edges. **Fixture strategy:** Tests should use *synthetic linker edges* (manually constructed `Edge` objects with the correct `edge_type` and `meta` fields) rather than requiring actual WASM compilation or Tauri IPC setup in CI. This validates that the taint solver correctly propagates through linker edges without introducing heavy build dependencies.

- **Property-based tests (all phases).** Per AGENTS.md, tests verify invariants rather than exact output. Property tests complement the example-based tests above:
  - **CFG builder:** Every CFG has exactly one entry and one exit block. Every block is reachable from entry. The exit block is reachable from every non-dead-code block. No block has zero successors unless it is the exit block. Break/continue edges resolve to enclosing loop boundaries.
  - **Reaching-def solver:** Gen and kill sets per block are disjoint. Fixpoint terminates in at most N iterations (where N = number of blocks). The number of reaching definitions at any point ≤ total definitions in the function.
  - **Taint propagation:** If every source→sink path passes through an allowed sanitizer, the verdict is never "Violated." Removing a sanitizer from any source→sink path produces a "Violated" verdict. Adding a taint source never reduces the set of reported violations (monotonicity).

### 9. Precision measurement plan

The false positive rate (Open Question #1) is an empirical question that must be answered by measurement, not speculation. The phased implementation provides natural measurement points:

**Phase 1b measurement (structural taint flow):**

*If PlazaFlow code is available:*
1. Run structural taint-flow `verify-claims` on PlazaFlow with the four claims from §6 (TF-001 through TF-004).
2. Record all reported violations.
3. Manually classify each violation as true positive (genuine data-flow concern) or false positive (structural path exists but data does not actually flow).
4. Compute precision = true positives / (true positives + false positives).
5. Document findings in the lab notebook.

*If PlazaFlow code is not yet available:*
1. Construct a PlazaFlow-like reference implementation (~500-1,000 lines of Rust+TypeScript) with the same trust-boundary architecture: CRDT reads → encryption → relay send, with intentional violations (e.g., an unencrypted relay send path) and intentional non-violations (e.g., encrypted data reaching relay). See "Validation before PlazaFlow exists" in Context.
2. Define claims against the reference implementation and run measurement as above.
3. Additionally, run the built-in crypto/filesystem taint catalogs against 2-3 open-source Rust+TypeScript projects with known security properties to measure precision on real-world code.
4. Document findings and note that these are proxy measurements; re-measure against PlazaFlow when available.

**Decision gate:** If Phase 1 precision is >80% (fewer than 1 in 5 findings are false positives), Phases 2-4 are lower priority — structural analysis is already useful. If precision is <50%, Phase 2 is high priority — intraprocedural analysis is needed to make the tool trustworthy. Between 50-80%, proceed with Phase 2 but consider whether the investment is justified for non-PlazaFlow use cases. Note: these thresholds are heuristics, not empirically grounded — adjust based on the actual distribution of findings.

**Phase 2 measurement (native DDG-backed taint flow):**
1. Re-run the same claims on PlazaFlow with DDG-backed taint analysis (Rust extractor for sink-side functions).
2. Compare violation counts to Phase 1b baseline.
3. Compute: (a) how many Phase 1 false positives were eliminated by DDG precision, (b) whether any new findings appeared (functions where intraprocedural analysis reveals flows that structural analysis missed due to edge-level granularity), (c) extractor accuracy (what percentage of targeted functions produced correct DDG results, verified by manual inspection of a sample).
4. Report the precision improvement as a concrete metric.

This measurement plan turns Open Question #1 from a speculation exercise into a data-driven decision.

## Resolved Questions

1. **Taint label lattice.** Resolved: flat tags with explicit sanitizer transforms. A partial-order lattice (`plaintext` > `ciphertext` > `untainted`) was considered but rejected. The sanitizer transform model (§2c) is more expressive: it can model asymmetric transformations like `plaintext → ciphertext` (safe for relay) vs. `plaintext → guest_local` (safe for host but visible in VM) that a linear lattice cannot represent. Flat tags also avoid migration risk — introducing a lattice later would require rewriting every taint catalog and claim file. The claim YAML schema (§6) references taint labels by name; the sanitizer catalogs (§2c) define explicit transforms between them. No partial ordering is needed.

2. **Memory for native DDG computation.** Resolved: streaming strategy adopted in §1f. The solver processes one function at a time (compute DDG → extract summary → free bitsets), bounding peak memory to a single function's analysis rather than all 500 targeted functions simultaneously. Hypergumbo's existing memory pressure guard accounts for DDG computation overhead.

## Open Questions

1. **False positive budget.** How many false positives are acceptable before users stop trusting the tool? This is an empirical question answered by the precision measurement plan (§9). Phase 1b provides the baseline; Phase 2 measurement shows improvement.

2. **Extractor coverage prioritization.** Which languages get def/use extractors after Python, Rust, and TypeScript? Candidates: Go (popular in target repos, relatively regular syntax), Java (large ecosystem). Prioritization should be informed by demand from taint catalog users.

## Acknowledgments

This ADR's architecture is directly informed by studying [Joern](https://joern.io/) (joernio/joern, Apache-2.0), an open-source code analysis platform that generates Code Property Graphs combining AST, control flow, and data dependence. Joern is not a runtime dependency — hypergumbo builds its own native intraprocedural analysis — but Joern's architecture directly inspired the design, and its language frontends serve as reference implementations for writing def/use extractors.

Key architectural insights from Joern that shaped this ADR:

- **Language-agnostic CFG construction** (`CfgCreator.scala` + `Cfg.scala`, ~850 lines combined): One fringe-based builder shared by all 12 language frontends, with zero language-specific overrides. This demonstrated that CFG construction is a solved, language-agnostic problem — the per-language effort concentrates in def/use extraction (2,000-18,000 lines per frontend). The native CFG builder (§1a) ports this same algorithm to Python as a language-parameterized builder: Joern achieves language-agnosticity through AST normalization in its frontends; hypergumbo achieves language-parameterization through YAML mappings and a bounded set of semantic hooks.
- **Compact dataflow solver** (`DataFlowSolver`, 75 lines): The forward/backward worklist algorithm for reaching definitions. The native solver (§1b) is a direct port of this algorithm.
- **Declarative function summaries** (`Semantics` / `FullNameSemantics`): The concept of YAML-declared taint propagation rules for stdlib/framework functions (§4b).
- **Per-function bail-out** (`ReachingDefPass`): The 4,000-definition threshold as a practical complexity bound (adopted in §1f).
- **Def/use extraction complexity**: Joern's per-language frontends (e.g., `jssrc2cpg` at 6,181 lines for JS/TS, `gosrc2cpg` at 3,204 lines for Go) document exactly which AST patterns require def/use handling. These serve as reference implementations when contributors write pluggable extractors for hypergumbo (§1c).

The reaching-definitions algorithm itself is from:

- Aho, A.V., Lam, M.S., Sethi, R., Ullman, J.D. (2006). *Compilers: Principles, Techniques, and Tools* (2nd ed.), Chapter 9: "Machine-Independent Optimizations" — reaching definitions, gen/kill sets, worklist fixpoint algorithm.

## References

- Joern — The Bug Hunter's Workbench. https://joern.io/ — Source: https://github.com/joernio/joern (Apache-2.0)
- Yamaguchi, F., Golde, N., Arp, D., Rieck, K. (2014). "Modeling and Discovering Vulnerabilities with Code Property Graphs." *IEEE Symposium on Security and Privacy.* — The paper introducing Code Property Graphs.
- Aho, A.V., Lam, M.S., Sethi, R., Ullman, J.D. (2006). *Compilers: Principles, Techniques, and Tools* (2nd ed.), Chapter 9: "Machine-Independent Optimizations" — reaching definitions, gen/kill, worklist algorithm.

