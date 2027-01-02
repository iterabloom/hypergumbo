<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Architecture

> **Auto-generated** by running hypergumbo on itself.
> Sections marked with (auto) are computed at generation time; unmarked sections are curated.
> Run `./scripts/generate-architecture` to update.

hypergumbo is a local-first CLI that analyzes source code and emits
behavior maps — JSON graphs of symbols, call edges, framework patterns,
and cross-language links. It supports three output modes: a Markdown sketch
for human reading, a full JSON behavior map for tooling, and graph slices
for focused LLM context.

## Self-Analysis Summary (auto)

Counts from the source tree, and from `hypergumbo survey packages/ --first-party-only` (tests included; `scripts/` not analysed):

- **539** Python modules: 167 in the language packages, of which 125 register an analyzer; 72 linkers (Protocol 11, Bridge 12, Framework 38, Infrastructure 11); 207 other core modules (11 of them analyzer infrastructure under `analyze/`), 37 CLI, 45 tracker
- **87942** graph nodes, every kind, test code included. Outside test files, and leaving out placeholders for library targets (`external_symbol`): 22652, of which 12802 are functions, methods or classes
- **362396** edges, test code included, by type:
  - calls: 200127
  - contains: 81799
  - imports: 35139
  - references: 22396
  - instantiates: 16537
  - module_attr_ref: 3627
  - other: 2771

## Package Architecture

The codebase is a Python monorepo with eleven packages. Every language
package depends on `hypergumbo-core`; the five SCIP backends also depend
on `hypergumbo-lang-mainstream` (rust-analyzer imports its `rust_scip`
module, scip-java its JVM merge key, scip-go the Go module list). `hypergumbo-tracker` depends on no
other hypergumbo package.

```
hypergumbo (meta-package: `pip install hypergumbo`)
 ├── hypergumbo-core
 ├── hypergumbo-lang-mainstream    38 analyzers   -> core
 ├── hypergumbo-lang-common        41 analyzers   -> core
 └── hypergumbo-lang-extended1     41 analyzers   -> core

extras: `pip install 'hypergumbo[rust-analyzer]'` / `'hypergumbo[scip-python]'` / `'hypergumbo[scip-typescript]'` / `'hypergumbo[scip-java]'` / `'hypergumbo[scip-go]'`
 hypergumbo-lang-rust-analyzer     1 SCIP backend  -> core, lang-mainstream
 hypergumbo-lang-scip-python       1 SCIP backend  -> core, lang-mainstream
 hypergumbo-lang-scip-typescript   1 SCIP backend  -> core, lang-mainstream
 hypergumbo-lang-scip-java         1 SCIP backend  -> core, lang-mainstream
 hypergumbo-lang-scip-go           1 SCIP backend  -> core, lang-mainstream

separate install:
 hypergumbo-tracker                governance tool, no hypergumbo dependency
```

| Package | Role |
|---------|------|
| **hypergumbo-core** | IR types (`Symbol`, `Edge`, `Span`), CLI, analysis base classes, 72 linkers (Protocol / Bridge / Framework / Infrastructure — ADR-3bbb), 118 YAML pattern files, sketch/slice output, supply chain classification, symbol resolution, ranking |
| **hypergumbo-lang-mainstream** | 38 analyzers for widely-used languages (Python, JS/TS, Java, Go, Rust, C/C++, Ruby, PHP, C#, Kotlin, Swift, Scala, etc.) |
| **hypergumbo-lang-common** | 41 analyzers for domain-specific and functional languages (Haskell, Elixir, OCaml, Dart, Julia, CUDA, GraphQL, HCL, etc.) |
| **hypergumbo-lang-extended1** | 41 analyzers for specialized languages (Zig, Odin, Solidity, Verilog, VHDL, Agda, Lean, Wolfram, etc.) |
| **hypergumbo-lang-rust-analyzer** | SCIP-backed Rust analyzer (alternative to the tree-sitter Rust analyzer in `lang-mainstream`; activates with `--backend rust-analyzer`) |
| **hypergumbo-lang-scip-python** | SCIP-backed Python analyzer (pyright via scip-python, beside the ast Python analyzer in `lang-mainstream`; executes nothing; activates with `--backend scip-python` or `[backends] scip_python = true`) |
| **hypergumbo-lang-scip-typescript** | SCIP-backed TypeScript and JavaScript analyzer (the TypeScript compiler via scip-typescript, beside the tree-sitter JS/TS analyzer in `lang-mainstream`; executes nothing; on by default when its binary is installed, off with `HYPERGUMBO_SCIP_TYPESCRIPT=0`, `[backends] scip_typescript = false` or `--backend tree-sitter`) |
| **hypergumbo-lang-scip-java** | SCIP-backed Java and Kotlin analyzer (javac and kotlinc via scip-java, beside the tree-sitter Java and Kotlin analyzers in `lang-mainstream`; EXECUTES the repository's Maven or Gradle build; activates with `--backend scip-java`, `HYPERGUMBO_SCIP_JAVA=1` or `hypergumbo trust-backend scip-java`) |
| **hypergumbo-lang-scip-go** | SCIP-backed Go analyzer (the Go type checker via scip-go, beside the tree-sitter Go analyzer in `lang-mainstream`; executes nothing and downloads nothing; on by default when `scip-go` and `go` are installed, off with `HYPERGUMBO_SCIP_GO=0`, `[backends] scip_go = false` or `--backend tree-sitter`) |
| **hypergumbo** | Meta-package: installs core and the mainstream, common and extended1 language packages; the five SCIP backends are extras |
| **hypergumbo-tracker** | Standalone governance tool with TUI, YAML-backed op-log store, Lamport-clock ordering, and optional embedding-based dedup |

## Analysis Pipeline

`run_survey()` (`commands/survey.py`) runs the pipeline; `sketch` and `slice` build on its result.
The stages below are its `run_status` phases, in order:

```
Source files
  │
  1. INDEX     find files; apply .gitignore, default excludes and --exclude;
  │            prune generated output and installed dependency source
  2. PROFILE   languages and LOC; frameworks from manifest markers
  │
  3. ANALYZE   every registered analyzer (tree-sitter, Python ast, regex,
  │            or a SCIP backend) emits symbols, edges and usage contexts;
  │            deferred symbol references resolved; records two producers
  │            emitted for one declaration merged (ADR-0057)
  4. ENRICH    YAML patterns add meta.concepts (ADR-3aaa):
  │            12 files always loaded, 106 more when their framework
  │            is detected; route symbols materialized
  5. LINK      72 linkers (P11 / B12 / F38 / I11) recover cross-file and
  │            cross-language edges; synthetic identities reconciled;
  │            edges deduplicated
  6. CLASSIFY  fingerprints stamped; supply chain tier assigned per file;
  │            tier filter (--max-tier / --first-party-only); finalize
  7. RANK      centrality ranking, metrics, entrypoints
  │
  ├── sketch   Markdown, token-budgeted
  ├── survey   JSON behavior map (`run` is a deprecated alias)
  └── slice    JSON subgraph from an entry point
```

Taint-flow analysis is not a pipeline stage: it runs only under `hypergumbo verify-claims`.

## Output Modes

| Mode | Format | Purpose |
|------|--------|---------|
| **`sketch`** | Markdown | Token-budgeted overview of repo structure and key symbols. Designed for human reading and LLM context windows. Default output mode. |
| **`survey`** | JSON | Full behavior map with all symbols, edges, and metadata, for downstream tools and CI checks. `run` is a deprecated alias. |
| **`slice`** | JSON | Subgraph extraction from an entry point (forward or reverse). Produces focused dependency/dependents view for a specific symbol. |

## Supply Chain Tiers

Every symbol gets a tier after analysis: `_classify_symbols` classifies
each file path and stamps the tier on the symbols in that file.

| Tier | Name | What lands there |
|------|------|----------|
| **1** | First-party | The project's code, including its tests, examples, docs and workspace packages (their role is a flag: `is_test_file`, `is_example_file`) |
| **2** | Internal dep | Org-internal code from `SupplyChainConfig.internal_package_roots`, plus dependency manifests (`is_config_file`); no CLI flag sets internal roots |
| **3** | External dep | `node_modules/`, `vendor/`, vendored SDKs |
| **4** | Derived | Build output that discovery's build-output rules recognise; minified files (`*.min.js`) |

The first matching rule wins, in the order given in `supply_chain.py`'s
module docstring (derived and external first). `--max-tier N` drops nodes
above tier N after analysis; `--first-party-only` is `--max-tier 1`. Neither
drops tests: they are tier 1.

## Analyzer Implementations

Most analyzers subclass `TreeSitterAnalyzer` (`analyze/base.py`), which
provides a two-pass architecture:

1. **Pass 1 (symbol extraction):** Parse each file with tree-sitter, walk the AST,
   extract symbols (functions, classes, methods, etc.) with metadata
2. **Pass 2 (edge resolution):** Re-walk ASTs, resolve calls and imports against
   the global symbol registry built in pass 1

Some do not: the Python analyzer uses the standard-library `ast`; a few
(handlebars, just, qml, blade, gnuplot, mermaid, …) use regular expressions;
and the five SCIP backends translate an index that an external indexer wrote.

Tree-sitter grammars come from three sources:
- **Per-language PyPI packages**: `tree-sitter-<lang>` dependencies
- **`tree-sitter-language-pack`**: one PyPI package bundling many grammars
- **Build-from-source** (Lean, Wolfram, etc.): compiled by `scripts/build-source-grammars`
  when no usable PyPI grammar exists

## Symbol Resolution

Analyzers (and `framework_patterns.py`) resolve a referenced name to a
symbol with `NameResolver` (`symbol_resolution.py`), which provides tiered
matching with confidence levels:

| Strategy | Confidence | When used |
|----------|-----------|-----------|
| Exact | 1.0 | Direct key match in symbol registry |
| Path hint | 0.90 | Disambiguate using import path (Go-style) |
| Suffix | 0.85 | Match `MyClass.doWork` for lookup `doWork` |
| Ambiguous | 0.70 | Multiple candidates, picked heuristically |

The suffix index is built lazily on first fuzzy lookup, not upfront.
Confidence scores propagate to edges, enabling downstream consumers to
filter by reliability.

## Key Abstractions

### Span (`ir.py`)
Source code location with line and column info.
- `start_line`
- `end_line`
- `start_col`
- `end_col`

### AnalysisRun (`ir.py`)
Provenance tracking for an analysis pass execution.
- `execution_id`
- `pass_id`
- `version`
- `run_signature`
- `repo_fingerprint`
- `toolchain`
- `config_fingerprint`
- `files_analyzed`
- `files_skipped`
- `skipped_passes`
- `failed_files`
- `warnings`
- `started_at`
- `duration_ms`
- `cpu_ms`
- `pass_version`
- `nodes_emitted`
- `edges_emitted`
- `silence_reason`
- `non_id_edge_endpoints`

### Symbol (`ir.py`)
A code symbol (function, class, etc.) detected by analysis.
- `id`: Location-based identifier in format {lang}:{file}:{start}-{end}:{name}:{kind}
- `name`: The symbol's name (e.g., function name, class name)
- `kind`: Type of symbol (function, class, etc.)
- `language`: Programming language (python, javascript, etc.). Optional per ADR-0031 — Symbols representing source-code declarations carry the host language; synthetic-stand-in Symbols emitted by linkers for protocol/framework patterns (Kafka topics, WASM modules, IPC channels, etc.) leave this ``None`` and populate ``protocol_origin`` instead. Some stand-in producers still pass a language string rather than following this split (ADR-0031).
- `path`: File path where the symbol is defined
- `span`: Source location with lines and columns
- `origin`: Provenance list (INV-jidat). Each element is a pass ID that contributed to this Symbol's existence, ordered chronologically (originating pass first). Single-element lists are the common case. Auto-normalized from scalar str for backward compat. The declared type is ``str | List[str]`` so this accepted-input contract holds at the type level; do NOT narrow it to ``List[str]`` — most producers pass a single scalar pass ID, and narrowing would produce arg-type errors at those call sites under mypy strict (INV-zogud). The stored value is always a list after ``__post_init__``.
- `origin_run_id`: Unique execution ID of the analysis run
- `stable_id`: Structural-identity hash within a (qualified_name, module_path) scope (ADR-0035 §1; INV-bazij). Survives BODY edits; does NOT survive rename or move — those are identity-changing operations, because name + qualified_name are hash inputs. Without them, same-shaped symbols in one scope collide (e.g. the zero-param bash functions of one file would share one ID). Serialized as ``<label><16hex>``. The label names the value and the scheme that produced it: ``hgstableid<N>:`` for the tree-sitter / ``ast`` factories (``stable_id_scheme``, ``hypergumbo-stableid-v<N>``), ``hgscipid<N>:`` for an id the rust-analyzer (SCIP) arm minted (``scip_stable_id_scheme``). Like ``fingerprint``'s ``hgfp3:``, the label is readable without the field, so a stable id, a shape id (``hgshapeid<N>:``) and a repo fingerprint (``hgrepofp<N>:``) cannot be mistaken for one another, and two ids from different algorithms never compare equal (ADR-0035 §"Value labels"). Each label is derived from its scheme constant (``identity_schemes.value_label``). The label and the digest are versioned together: a scheme bump relabels every value and moves the digests its change touches (which digests each scheme bump moved is in the spec's ``stable_id_scheme`` version history).
- `shape_id`: Structural *skeleton* hash — the parse subtree with identifiers, literals, comments, and punctuation STRIPPED (spec §6 ``shape_id``; compute_shape_id), so two symbols with the same code shape but different names/values collide. Compared within-language only (Python uses an ast-based variant). Contrast ``fingerprint``, which KEEPS identifiers/literals — ``shape_id`` is a strict coarsening of it. Serialized as ``hgshapeid<N>:<16hex>`` (``shape_id_scheme``; see ``stable_id`` on the labels).
- `fingerprint`: Structural *content* hash of the symbol's parse subtree — shape PLUS identifiers and literals, whitespace/ comment-invariant, tagged with the scheme in ``symbol_fingerprint_scheme`` (``hgfp3:``). NOT a raw source-byte hash (ADR-0032). ``None`` for grammarless languages / parse errors / synthetic spans. Producer: fingerprint.py. A ``language=None`` stand-in has no source to hash: its value is a digest of its id, labelled by ``stand_in_fingerprint_scheme`` (``hgstandinfp1:``; ``analyze.base.mint_stand_in_fingerprint``).
- `quality`: Score and reason dict for quality assessment
- `meta`: Optional metadata dict for language-specific information
- `supply_chain_tier`: Supply-chain distance, from the project, of the code this node stands for (1=first_party, 2=internal_dep, 3=external_dep, 4=derived); a dependency declaration stands for the package it names, a boundary stub for the code it replaces. ADR-0041 §1, spec §14.
- `supply_chain_reason`: Why this tier was assigned (e.g., "matches ^src/")
- `is_test_file`: True if the file holds test *code* — the NARROW supply-chain role flag (spec §14), where examples/benches/fuzz carry their own role rather than this flag. Independent of tier — co-located test files can be tier 1. Deliberately distinct from the broader ``paths.is_test_file`` ranking/scan heuristic (which also covers mocks/fixtures/testdata/benches for entrypoint deprioritization); do not swap a consumer of one for the other without checking that it wants the other definition (history: WI-popok).
- `is_example_file`: True if the file is example/demo/sample/tutorial code. Set when the path matches an EXAMPLE_PATTERN.
- `is_config_file`: True if the file is a dependency/build manifest such as ``pyproject.toml`` / ``package.json`` / ``Cargo.toml``. Within tier 2, ``is_test_file`` / ``is_example_file`` / ``is_config_file`` are mutually exclusive — at most one is True per Symbol.
- `is_generated_file`: True if the file is generated code. Independent of the role flags above.
- `is_exported`: True if the symbol is part of the package's public API, False if a producer measured that it is not, and ``None`` when nobody looked (INV-kubup). Most analyzer modules have no exportedness rule, so a ``False`` default would make a missing rule read as a measured "not public API". Only a positive input fills it: an analyzer's own rule, an export modifier (``pub`` / ``public`` / ``exported``), or a language signal that the symbol is not public at all.
- `cyclomatic_complexity`: McCabe cyclomatic complexity (decision points + 1). Counts if/elif/else, for, while, except, with, and/or, match/case.
- `line_span`: Physical line span of the symbol body — ``end_line - start_line + 1``, INCLUDING blank and comment lines. This is NOT source-lines-of-code (SLOC); the spec's "lines of code" / file-level SLOC convention lives in ``profile.languages[*].loc``. It is not called ``lines_of_code`` so that one term does not name two different counting conventions; ``from_dict`` still accepts that older key (WI-bozid).
- `signature`: Function/method signature string, e.g., "(x: int, y: str) -> bool". Only populated for callable symbols (functions, methods). None for classes, etc.
- `docstring`: First-line summary of doc comment (truncated to 80 chars). Untrusted repository text, quoted as written: data, not instructions (the schema description says the same).
- `modifiers`: List of semantic modifiers (e.g., ["native", "public", "static"]). Used by linkers for cross-language matching (e.g., JNI needs 'native').
- `discovery_language`: ADR-0031 typed sibling field. Names the host source language where the linker discovered the pattern that produced this Symbol. Populated by Class-B linker emits (synthetic stand-ins discovered in real source files). ``None`` for real-source declarations emitted by analyzers (``language`` already names that information). Shares the ``language`` axis catalog with ``Symbol.language``; the linkers that ask whether an edge crosses languages (``http.py``, ``message_queue.py``) read this before ``language``.
- `protocol_origin`: ADR-0031 typed sibling field. Names the protocol or framework family (kafka, websocket, ipc, wasm, openapi, grpc, graphql, etc.) for synthetic stand-ins emitted by linkers fabricating protocol identity from source patterns. Catalog at :mod:`hypergumbo_core.protocol_origins`. ``None`` for real-source declarations and for synthetic stand-ins that don't belong to a recognized protocol family.
- `display_label`: ADR-0032 typed sibling field. Human-readable expression- form string for UI display in commands like ``cmd_explain``. Populated by linkers fabricating synthetic stand-ins (e.g., ``"invoke('save_data')"``, ``"@hg:publishes channel"``, ``"yjs.write(doc)"``); real-source-declaration Symbols leave this ``None``. ``# axis: free-text`` — consumers display the value; no consumer mechanically branches on it.
- `qualified_name`: ADR-0032 typed sibling field. Fully-qualified name including ancestor containers (e.g. ``module.OuterClass.InnerClass.method``). Per-language separator policy lives in :mod:`hypergumbo_core.qualified_name_axis`; the ``# axis: qualified-name`` classification keys into that catalog. ``None`` for analyzers whose ``name`` already encodes the fully-qualified form, or for languages that haven't declared a separator policy yet.
- `attribution`: ADR-0057 §6 provenance slot, set only by the merge pass on a record folded from two producers: ``{field: [pass_id, ...]}`` — the producers whose value the scalar slot carries (agreement lists both; a contested field lists the arbitration winner; a field only one producer observed lists that producer). ``None`` on every single-producer record, and then omitted from the dict form, so a one-backend artifact is byte-identical.
- `alternatives`: ADR-0057 §6, the candidate set: ``{field: [{"value", "origin": [pass_id, ...]}]}`` for the values the scalar slot does NOT carry — present only for contested fields on a merged record. Nothing a producer emitted is discarded (§1); the scalar is the one stamped default (§4) and this is what an opt-in policy reads instead.
- `supply_chain_classified`: Whether a producer or the annotator has assigned the tier (WI-lidig). The annotator classifies every node for which this is False. An explicit flag is needed because inferring "unclassified" from the default tier 1 with an empty reason would make a free-text field's emptiness a branch and leave a deliberate "tier 1, no reason" stamp indistinguishable from none. Set by ``__post_init__`` when a constructor passes a tier or a reason, by ``from_dict`` (a serialized map is classified), and by every producer that assigns a tier afterwards. Internal: not serialized.
- `visibility`

### Edge (`ir.py`)
A relationship between two symbols (e.g., function calls).
- `id`: Unique identifier for this edge instance (per-instance identity, line-inclusive; the Edge counterpart of ``Symbol.id``). Surfaced as ``edge:sha256:<16hex>``.
- `src`: ID of the source symbol (e.g., the caller)
- `dst`: ID of the target symbol (e.g., the callee)
- `edge_type`: Type of relationship (calls, imports, inherits, etc.)
- `line`: Line number where the relationship occurs
- `edge_key`: Canonical identity for deduplication across passes — structural identity computed line-insensitively from (src, dst, edge_type), so it is stable across regenerations. This is the Edge counterpart of ``Symbol.stable_id`` (structural identity that survives regeneration); ``edge.id`` is the per-instance counterpart of ``Symbol.id``. It is not named ``stable_id`` because renaming it would be a breaking schema change (WI-niboh). Surfaced as ``edgekey:sha256:<16hex>``; the ``edgekey:`` namespace distinguishes it from ``edge:``-prefixed edge ids in a shared lookup space.
- `confidence`: Detection-reliability score (0.0-1.0) — the producer's evidence-derived estimate that the relationship EXISTS (ADR-0039 ruling 1). NOT a ranking value; post-detection ranking boosts/penalties live in ``rank_score``.
- `origin`: Pass IDs that contributed to this edge (INV-jidat). Auto-normalized from scalar str. Declared ``str | List[str]`` (both the field and ``Edge.create``'s param) so the scalar-or-list input contract holds at the type level; do NOT narrow to ``List[str]`` (most producers pass a scalar pass ID — narrowing would produce arg-type errors under mypy strict, INV-zogud). Stored value is always a list after ``__post_init__``.
- `origin_run_id`: Unique execution ID of the analysis run
- `evidence_type`: Type of evidence (e.g., ast_call_direct)
- `evidence_lang`: Language the evidence was read in; ``Edge.create`` defaults it to the language slot of ``src`` (ADR-0040). No confidence derivation reads it.
- `is_resolved`: Whether `dst` is a real, in-repo (first-party) symbol node present in the graph (ADR-0037 ruling 1 — resolution names in-repo-ness, NOT target-identification). External/stdlib targets are materialized as `external_symbol` placeholder nodes and are always `is_resolved=False` even though the dst node exists (present-but-synthetic, not absent). The producer-time value (Edge.create default True) is ADVISORY; the finalize edge-resolution sub-step's verdict is what serializes.
- `dst_ref`: Structured identity for the dst endpoint. Populated on every `is_resolved=False` edge after the finalize edge-resolution sub-step (`None` only for an unidentified dangling reference whose id cannot be parsed); `None` for in-repo (`is_resolved=True`) dsts. Canonical source of truth for external-target identity — the legacy `dst` string is built from the same `ExternalRef`. The fourth cell (`is_resolved=True` + populated `dst_ref`) is never produced (ADR-0037 ruling 1 table).
- `derived_from`: Symbol (or Edge) IDs of the INPUT records the producer consumed to construct this Edge (INV-rukor) — the records whose presence decided it, e.g. the unresolved edge a linker resolved or the inheritance edges a dispatch walked. Ids the producer MINTED in the same run are not consumed and are left out, so a pass that builds both ends from a file scan records ``[]`` — a positive "consumed nothing", distinct from ``None``. A value naming only the endpoints is legal where the endpoints ARE the whole derivation, and every such linker site declares why in its source (``test_edge_derived_from.py``). Populated by linkers; None for an analyzer's edge, whose derivation is the syntax tree, unless another symbol decided it (a C++ call that reaches a template specialization through a function template names that function). A linker that resolves a stub to a target already reached by a resolved edge mints no edge to carry this, and states the consumption on the stub instead (``meta["consumed_by"]``, ADR-0057 §14.1). Axis note: this is PROVENANCE (PROV wasDerivedFrom, ADR-0030), not identity-*of-this-edge*; it carries ``# axis: identity`` because it holds identity *references* to other records (the same rationale as ``src``/``dst``), and it does NOT participate in ``edge_key``/dedup.
- `confidence_source`: Provenance of the ``confidence`` value (ADR-0039 ruling 2), one of ``VALID_CONFIDENCE_SOURCES`` — ``evidence_derived`` / ``emitter_constant`` / ``corroborated``. See ``VALID_CONFIDENCE_SOURCES`` for the enumeration and re-evaluation trigger.
- `attribution`: ADR-0057 §6 provenance slot, set only by the merge pass when two producers' edges for one ``(src, dst, edge_type)`` are folded: ``{field: [pass_id, ...]}`` for ``confidence`` / ``evidence_type`` — who holds the value the scalar carries. ``None`` (and omitted from the dict form) on every other edge.
- `alternatives`: ADR-0057 §6 candidate set on a folded edge: ``{field: [{"value", "origin": [pass_id, ...]}]}`` for the values the scalar does not carry; under ``confidence_source="corroborated"`` both producers' original confidences are here.
- `rank_score`: Ranking prominence (0.0-1.0). Initializes from ``confidence`` and accumulates the ranking adjustments ADR-0039 ruling 3 relocates off ``confidence`` (e.g. the type-hierarchy fan-out dampener). Equal to ``confidence`` until a producer relocates its adjustment. Ranking consumers key on this; reliability consumers key on ``confidence``.
- `meta`: Optional metadata dict. Dataflow edges store access_mode (ADR-0015) and channel here; cross-boundary edges store data_direction (ADR-0038 ruling 3). An edge that survived a collapse of two or more call sites stores the union of their lines in ``call_lines`` (see :func:`deduplicate_edges`); its absence means the one call site is ``line``.
- `resolved_by`: What scoped the choice of a call-family edge's in-repository target (``receiver_type``, ``import``, ``same_file``, ``name``, ...), a value declared in :mod:`hypergumbo_core.resolved_by`; ``Edge.create`` refuses any other. Set on a ``calls`` / ``instantiates`` edge if and only if ``is_resolved`` is true and every call site that collapsed into the edge agreed; when sites disagreed it is ``None`` and ``meta["resolved_by_values"]`` lists the values. Finalize's edge-resolution verdict clears it on an edge that leaves the repository. Serialized inside the JSON form's ``meta`` (as ``evidence_type`` is); an in-memory ``meta`` dict that carries the key is refused.
- `resolution_score`: The resolver's match grade ``Edge.create`` interpolated ``confidence`` from (ADR-0039 ruling 6), kept so finalize re-derives WITH it (WI-sakum); ``None`` on an ungraded edge, and cleared when finalize's verdict makes the edge unresolved (a grade on an unresolved edge is meaningless, ruling 6). Internal: not serialized, the published contract carries the graded ``confidence``.


## Canonical Vocabularies

Three IR fields are typed by the heavyweight canonical registries below.
Every other string field on the core dataclasses declares its axis in a
`# axis:` comment (io-boundary, module-key, language, pass-id, …), checked
by `check-multi-value-field-axis-declaration`.

| Field | Registry | Axis | ADR |
|---|---|---|---|
| `Edge.edge_type` | `edge_types.py` | relationship | [ADR-0023](adr/0023-edge-type-relationship-not-endpoints.md) |
| `Symbol.kind` | `symbol_kinds.py` | language construct | [ADR-0027](adr/0027-symbol-kind-language-construct-only.md) |
| `Edge.evidence_type` | `evidence_types.py` | inference pathway | [ADR-0028](adr/0028-evidence-type-inference-pathway-only.md) |

Each axis is declared per [ADR-0024](adr/0024-axis-declaration-template.md)'s four-part template (axis name, axiom, consumer pattern, enforcement). Properties not intrinsic to the axis live elsewhere: endpoint kind on `dst.kind`, framework participation in `Symbol.meta` / `Edge.meta` (key vocabulary in `axis_meta_keys.py`), resolution status in the sibling `Edge.is_resolved` bool.

Drift linters enforce the discipline statically:

- **L1 axis-drift** (`check-edge-type-drift`, `check-symbol-kind-drift`, `check-evidence-type-drift`, `check-io-boundary-drift`) — every literal value set for the axis in `packages/` must be a subset of the canonical registry. Runs in pre-commit.
- **L3 producer-coherence** (`check-producer-axis-coherence`) — literal-string keyword arguments at `Edge.create` / `Symbol(...)` construction sites must match the registry; handles inline ternaries, f-strings, and locally-bound names.
- **L4 fallback-coherence** (`check-fallback-coherence`) — any `Edge.create` site declaring `meta["disambiguation_fallback"]=True` must also bind `confidence ≤ 0.5` on the same call.
- **Runtime coherence** (`check-edge-type-runtime-coherence`) — partitions emitted edges by `(src.kind, src.language, dst.kind, dst.language)` to surface producer-side endpoint-shape leakage.

Live by-axis view: [`docs/concept-axes.md`](concept-axes.md). Downstream consumers of the behavior-map JSON: [`docs/migrating-edge-types.md`](migrating-edge-types.md).

## Most-Connected Symbols (auto)

The project's own symbols with the highest `score = in_degree * (1 + ln(1 + out_degree))`, counting only edges from non-test code. Test symbols and library placeholders are not ranked. This is not the ranking `hypergumbo symbols` uses.

| Symbol | Kind | Score | Location |
|--------|------|-------|----------|
| `Symbol` | class | 2502.1 | hypergumbo_core/ir.py |
| `node_text` | function | 1881.1 | hypergumbo_core/analyze/base.py |
| `Span` | class | 1373.4 | hypergumbo_core/ir.py |
| `Edge.create` | method | 1226.7 | hypergumbo_core/ir.py |
| `TreeSitterAnalyzer` | class | 1113.8 | hypergumbo_core/analyze/base.py |
| `iter_tree` | function | 1083.2 | hypergumbo_core/tree_walk.py |
| `Edge` | class | 1013.2 | hypergumbo_core/ir.py |
| `AnalysisRun` | class | 923.6 | hypergumbo_core/ir.py |
| `FileAnalysis` | class | 743.2 | hypergumbo_core/analyze/base.py |
| `make_symbol_id` | function | 738.7 | hypergumbo_core/analyze/base.py |
| `find_files` | function | 660.1 | hypergumbo_core/discovery.py |
| `AnalysisResult` | class | 637.7 | hypergumbo_core/analyze/base.py |
| `register_analyzer` | function | 599.0 | hypergumbo_core/analyze/registry.py |
| `find_child_by_type` | function | 549.0 | hypergumbo_core/analyze/base.py |
| `compute_cyclomatic_complexity` | function | 485.5 | hypergumbo_core/analyze/cyclomatic.py |

## Pattern System

### Key Components

- **`framework_patterns.py`**: Loads and applies YAML pattern files
- **`frameworks/*.yaml`**: 118 pattern files (12 always loaded, 106 loaded when their framework is detected)
- **`meta.concepts`**: List of matched concepts (single source of truth)
- **`meta.decorators`/`meta.annotations`**: Raw metadata for pattern matching

### meta.concepts Structure

Enriched symbols have a `meta.concepts` list:

```json
{
  "meta": {
    "concepts": [
      {"concept": "route", "path": "/users", "method": "GET", "framework": "fastapi"},
      {"concept": "test_function", "framework": "test-frameworks"}
    ]
  }
}
```

Pattern-driven linkers and entrypoint detection read `meta.concepts`; some
linkers also read raw `decorators` / `annotations` / `base_classes` metadata.

### Adding a New Pattern

**Framework pattern** (loaded when framework detected):
1. Create `packages/hypergumbo-core/src/hypergumbo_core/frameworks/<framework>.yaml`
2. Patterns only: a linker's activation is its `LinkerActivation` in code, and a key the loader does not read is refused (WI-hapon)
3. Add tests in `packages/hypergumbo-core/tests/test_framework_patterns.py`

**Convention pattern** (always loaded):
1. Edit an existing convention file or create a new one
2. Use `language: multi` for cross-language patterns
3. Add its `id` to `_CONVENTION_PATTERN_IDS` in `framework_patterns.py`

Example patterns:

**Definition-based (decorators/annotations):**
```yaml
id: myframework
language: python

patterns:
  - concept: route
    decorator: "^myapp\\.(get|post|put|delete)$"
    extract_path: "args[0]"
    extract_method: "decorator_suffix"
```

**Convention-based (symbol_name + symbol_kind + language):**
```yaml
id: test-frameworks
language: multi

patterns:
  - concept: test_function
    symbol_name: "^test_"
    symbol_kind: "^function$"
    language: "^python$"
```

## YAML Catalogs (auto)

The `hypergumbo-core` package ships 199 YAML catalog files across 13 directories. Each directory holds a category of analysis data consumed by a specific loader; the registry at `hypergumbo_core.yaml_catalogs` is the canonical index. Run `scripts/yaml-catalog-index` for the same view at the CLI, or `scripts/yaml-catalog-index --check` to verify the registry matches the filesystem.

| Directory | Files | User channel | ADR | Loader | Purpose |
|---|---:|---|---|---|---|
| `frameworks/` | 118 | `frameworks.d` | ADR-3aaa | `hypergumbo_core.framework_patterns` | Framework + convention patterns for symbol enrichment (decorators, annotations, naming conventions). |
| `dataflow_patterns/` | 21 | `dataflow_patterns.d` (`library_patterns` only) | ADR-0015 | `hypergumbo_core.dataflow` | Per-language dataflow access-mode classification rules. |
| `io_primitives/` | 15 | `io_primitives.d` | ADR-0016 | `hypergumbo_core.io_boundary` | Per-language I/O primitive catalog (filesystem, network, subprocess, env, IPC, browser storage). |
| `io_primitives_overlays/` | 11 | internal | ADR-0047 | `hypergumbo_core.io_boundary` | Community I/O primitive overlays that ship in the wheel and load by default, disclosed as unvouched (ADR-0047). |
| `cfg_nodes/` | 6 | internal | ADR-0017 | `hypergumbo_core.cfg` | Per-language tree-sitter node mappings for the CFG builder. |
| `taint_sources/` | 4 | `taint_sources.d` | ADR-0017 | `hypergumbo_core.taint` | Trust-zone source declarations for taint-flow analysis. |
| `taint_sanitizers/` | 2 | `taint_sanitizers.d` | ADR-0017 | `hypergumbo_core.taint` | Sanitizer declarations for taint-flow analysis. |
| `taint_sinks/` | 2 | `taint_sinks.d` | ADR-0060 | `hypergumbo_core.taint` | Built-in taint sinks with NO I/O-boundary counterpart (code_execution, dom_injection); every I/O sink is derived from io_primitives instead. |
| `taint_value_flow/` | 1 | internal | — | `hypergumbo_core.cxx_value_flow` | C++ value-flow rows of the opt-in taint overlays: the argument a read fills, the argument positions and non-call uses that are sinks, and the names that check a value. |
| `function_summaries/` | 7 | `function_summaries.d` (gated) | ADR-0017 | `hypergumbo_core.function_summaries` | Per-language function summaries (return-type and side-effect annotations consumed by language-config). |
| `url_folding/` | 2 | internal | — | `hypergumbo_core.url_folding` | Per-idiom URL-folding declarations (string interpolation, array join, ...) wiring active route-detector languages to engine functions in hypergumbo_core.url_folding. |
| `library_signatures/` | 9 | `library_signatures.d` | ADR-0006 | `hypergumbo_core.library_signatures` | Per-language library signatures: the type a producing function returns, so a receiver bound to a LIBRARY call can be typed at all. |
| `agent_instructions/` | 1 | internal | — | `hypergumbo_core.agent_instructions` | Files coding-agent tools load as instructions, keyed by the tool that reads each; the sketch lists them and quotes none. |

**User channel** (ADR-0047 ruling 7) names where a user's own rows for that family live, under `$XDG_CONFIG_HOME/hypergumbo/` — or `internal` when the family describes the *language's* world rather than the *user's* and takes no user input. The fields are required on `CatalogSpec`, so a new family cannot land without answering.

Adding a new catalog category: create the directory, write the loader (or extend an existing one), and register a `CatalogSpec` in `hypergumbo_core.yaml_catalogs.YAML_CATALOGS`. The drift check fails until the registry entry lands.

## Tracker Subsystem

The `hypergumbo-tracker` package is an independent governance tool for
managing work items, invariants, and project state. Key design choices:

- **Op-log store:** Items are append-only YAML op logs, not mutable records.
  `compile()` folds the log into current state (LWW for scalars, accumulation for sets).
- **Lamport clock:** Cross-branch causal ordering: a new op's clock is one
  more than the highest stored clock read from other branches' op logs.
- **Multi-tier views:** `TrackerSet` provides a unified view over canonical,
  workspace, and stealth stores.
- **SQLite cache:** Read-hot path uses a SQLite cache (`Cache`) that rebuilds
  from the op-log on invalidation.
- **Proquint IDs:** Content-hash IDs (SHA-256 + proquint encoding) for
  natural deduplication — same logical item always gets the same ID.
- **TUI:** Textual-based terminal UI (`TrackerApp`) for interactive browsing,
  filtering, and discussion.

## Scripts & Tooling (auto)

The `scripts/` directory contains operational tooling. Descriptions are extracted from each script's header comment or docstring.

### CI & Release

| Script | Description |
|--------|-------------|
| `auto-pr` | `-E` (errtrace) is load-bearing, not tidiness: without it an ERR trap set at |
| `ci-debug` | CI Debug Helper - read CI results and logs for a commit or a pull request |
| `merge-pr` | Focused recovery script for merging (or closing) existing PRs |
| `prepare-release` | Prepare a release for human approval. |
| `release-check` | Pre-release validation script for multi-package hypergumbo. |
| `tag-release` | Create and push a signed release tag. |

### Testing & Quality

| Script | Description |
|--------|-------------|
| `check-package-coverage` | Verify each package achieves 100% coverage in isolation |
| `integration-test` | Integration tests against real-world repositories. |
| `license-headers` | Check and repair SPDX license headers on source files in the repository. |
| `smart-test` | Run only tests affected by changed files |
| `validate-agents.sh` | (no description) |

### Development

| Script | Description |
|--------|-------------|
| `build-source-grammars` | Build tree-sitter grammars that are not available on PyPI. |
| `bump-version` | Version bump script for multi-package hypergumbo. |
| `dev-install` | Dev install for hypergumbo monorepo. |
| `install-hooks` | (no description) |
| `loop-toggle` | Toggle autonomous mode on/off with support for multiple modes. |
| `stop-hook-preview` | stop-hook-preview — Dry-run stop hook simulator. |
| `tracker` | Thin wrapper for hypergumbo-tracker CLI. |
| `tracker-textconv` | Git textconv driver for hypergumbo-tracker .ops files. |

### Analysis & Bakeoff

| Script | Description |
|--------|-------------|
| `analyze-artifacts` | Analyze hypergumbo bakeoff artifacts to extract insights. |
| `bakeoff-broad` | bakeoff-broad - Automated hypergumbo bakeoff runner and analyzer |
| `bakeoff-broad-reflect` | bakeoff-broad-reflect - LLM-driven parse correctness assessment for BROAD bakeoff |
| `bakeoff-deep` | bakeoff-deep - Feature-focused hypergumbo bakeoff runner |
| `bakeoff-deep-reflect` | bakeoff-deep-reflect - LLM-driven qualitative assessment of hypergumbo outputs |
| `changelog-date-bucket` | Rewrite CHANGELOG.md's "## [Unreleased]" into date-grouped subheadings. |
| `generate-architecture` | Generate ARCHITECTURE.md using hypergumbo to analyze itself. |
| `generate-schema` | Generate JSON Schema from hypergumbo's Python dataclasses. |
| `hypergumbo_diag.py` | hypergumbo_diag.py - Unified diagnostic script for hypergumbo bakeoff analysis |
| `test-leaderboard` | Test timing leaderboard — tracks per-test durations across runs. |

### Contribution

| Script | Description |
|--------|-------------|
| `contribute` | Contributor workflow script for fork-based development. |
| `list-my-prs` | List open PRs for this repository |

### Other

| Script | Description |
|--------|-------------|
| `agent-notes` | Agent-owned notes CLI for the split state-file design (INV-jofaf facet 2). |
| `agent-supervisor` | scripts/agent-supervisor — hypergumbo tmux session supervisor (WI-razub). |
| `archaeology_heuristic.py` | Estimate how likely a piece of text is substantially historical exegesis. |
| `audit-autopr-convergence` | audit-autopr-convergence — read the auto-pr convergence ledger (WI-lapap). |
| `audit-closure-evidence` | audit-closure-evidence — advisory detector for proxy-only closures (WI-dafun). |
| `audit-stale-timestamps` | Audit embedded timestamps in agent state files vs filesystem mtimes. |
| `backfill-training-data-cohort-tags.py` | Backfill cohort metadata for v0 training corpus entries. |
| `bakeoff-map` | bakeoff-map - Chronicle and map hypergumbo bakeoff artifacts. |
| `build-ci-cache` | Build the per-PR pipeline's package cache: scripts/build-ci-cache <dir> |
| `build-reading-sheet` | Write the reading sheet for a review of hypergumbo's I/O allowlist: one table row per entry. |
| `build-scip-proto` | Regenerate packages/hypergumbo-core/src/hypergumbo_core/scip/_generated/scip_pb2.py |
| `build_combined_trend.py` | Build the cross-tranche combined trend report covering ALL completed dogfooding tranches. |
| `catalogue_gate_terms.py` | Grep terms for ``scripts/smart-test``'s catalogue gate, derived per family. |
| `check-allowlist-commands` | Gate: every I/O allowlist entry's ``commands`` names the subcommands that reach it. |
| `check-audit-findings` | Pre-commit lint: every audit-findings doc under ``docs/audits/`` parses |
| `check-claims-coverage` | INV-jojog per-PR guard: can the shipped tree's self-claims still be qualified? |
| `check-confidence-sites` | Static audit of explicit Edge.create(confidence=...) sites (WI-vosif). |
| `check-docstring-drift` | Module-docstring drift checker — co-change scan over .py source trees. |
| `check-edge-type-drift` | Pre-commit lint: ``*EDGE_TYPE*`` sets in packages/ must be subsets |
| `check-edge-type-runtime-coherence` | Runtime coherence check for the ADR-0023 edge-type axis. |
| `check-evidence-type-drift` | Pre-commit lint: ``*EVIDENCE_TYPE*`` sets in packages/ must be |
| `check-fallback-coherence` | Pre-commit lint: INV-zuhub fallback-coherence at Edge.create call sites. |
| `check-forge-text-egress` | Pre-commit / CI lint: every forge-egress site must DECLARE how its |
| `check-formal-model` | Build the Lean model of the sharing package's invariants and keep its stamp. |
| `check-id-construction` | Pre-commit / CI lint: a node or edge id is minted, never hand-spelled |
| `check-installed-backends` | Do the five type-checker backends still install, and still answer? |
| `check-io-allowlist` | CI gate: every risky I/O call site in ``packages/*/src`` is on a reviewed allowlist. |
| `check-io-boundary-drift` | Pre-commit lint: ``*BOUNDAR*`` sets in the tree must be subsets of the |
| `check-kept-work` | Fail on a function that writes module state or a lazy attribute and is |
| `check-measurement-frame` | Every measurement record must declare the frame it was produced under. |
| `check-meta-write-discipline` | Pre-commit / CI lint: a multi-writer meta slot must declare its write |
| `check-multi-value-field-axis-declaration` | Pre-commit / CI lint: every str-typed field on a core dataclass |
| `check-mypy-ratchet` | Whole-tree mypy strict ratchet (WI-rokup, Decision D13, INV-zogud). |
| `check-pass-id-agreement` | Pre-commit / CI lint: catalog pass IDs agree with runtime pass IDs. |
| `check-producer-axis-coherence` | Pre-commit lint: literal-string keyword arguments to ``Edge.create``, |
| `check-recorded-producer-input` | CI / on-demand lint: a cross-backend test runs on RECORDED producer input, |
| `check-resolved-by-sites` | Static check of the resolution mark (audit-findings 0030, WI-hirol). |
| `check-schema-coverage` | Corpus-driven schema-coverage gate (WI-luzuh). |
| `check-scip-java-recording` | Re-index the scip-java samples with the REAL tool and hold the result to the recording. |
| `check-self-claims` | Run hypergumbo against its OWN security claims and fail if the result drifts |
| `check-self-claims-drift` | Compare a verify-claims JSON run against the checked-in self-claim snapshot. |
| `check-self-tree-validation` | Full-suite self-tree validation ratchet gate (WI-jigup). |
| `check-symbol-kind-drift` | Pre-commit lint: ``*KIND*`` sets in packages/ must be subsets of the |
| `check-test-only-reachability` | WI-ratuv gate: a production function or method reachable only from test modules. |
| `ci-cache-check` | The pipeline's cache-check step: is a package cache mounted, and may this run use it? |
| `ci-step-env` | shellcheck shell=sh |
| `ci-step-gate` | Let a memory-hungry CI step run beside the others where the machine has |
| `citation_gate_tests.py` | Tests reachable from a changed file by a STRING literal, for smart-test. |
| `compare-survey-fingerprints.py` | Diff ``Symbol.fingerprint`` across two surveys of the same tree. |
| `compare-surveys` | Whether two surveys of one tree agree: byte for byte, edge for edge, and in the files they name. |
| `concept-audit-record` | Record the completion of a Fundamental Concept Audit. |
| `coverage-select` | CLI for coverage-directed test selection. |
| `coverage_only_deps.py` | Coverage-only test-dependency augmentation for ``scripts/smart-test`` (WI-zaziz). |
| `cycle-log` | cycle-log: collect and report the cycle log. |
| `dead-code-prospector-run.py` | Lightweight one-shot dead-code-maybe prospecting run. |
| `deleak-ledger` | Delete-only de-leaker for the dogfood issue ledger (agent_notes). |
| `finetune-transcript-model` | G-Vendi-guided data selection and finetuning for the local transcript model. |
| `generate-catalogues-doc` | Generate ``docs/CATALOGUES.md`` from the catalogue registry (ADR-0061 ruling 6). |
| `generate-concept-axes` | Generate ``docs/concept-axes.md`` — a human-readable by-axis view |
| `generate-concepts` | Generate docs/CONCEPTS.md — the concept-vocabulary registry. |
| `generate-security-md` | Regenerate the audited-IO-surface section of SECURITY.md. |
| `generate_schema_lib.py` | Introspection-driven $def builder for docs/schema.json (WI-kutas). |
| `generator_check.py` | Exit codes for a doc generator's ``--check``: fresh, stale, or could not run. |
| `highsev_root_review.py` | High-severity net-new root-review collator (Layer 1 of the root-review helper). |
| `io-manifest` | Release gate: the I/O the installed CLI was OBSERVED to perform. |
| `measure-analyzer-scaling.py` | Split the analyzer phase into FIXED cost and PER-FILE cost. |
| `measure-arms` | Before/after measurement of an analyzer change: survey arms, compare their call sites, list measured commits. |
| `measure-blind-language-signal.py` | Measure candidate signals for "this language's I/O is structurally invisible". |
| `measure-call-construct-census.py` | Per-language census of ``meta.call_construct`` on the call edges of a behavior map. |
| `measure-call-escape-cause.py` | Why does a §3a escape site whose CFG node is a CALL still escape? |
| `measure-catalogue-exposure.py` | How many catalogue rows can only be matched with evidence the analyzer may not have? |
| `measure-catalogue-reach.py` | Can each catalogued I/O primitive be REACHED from an idiomatic call site? |
| `measure-cross-function-reach.py` | How much of the ``cross_function`` blocker could §4a composition actually lift?  (WI-famig) |
| `measure-ctor-root-typing-ab.py` | A/B the constructor-ROOT receiver typing at the call-emission site. |
| `measure-ctor-table-derivation-ab.py` | A/B the catalogue-derived constructor table on real repositories. |
| `measure-dotted-ctor-floor.py` | Real-code floor for WI-lifol: dotted-module constructors that actually feed |
| `measure-dotted-ctor-resolution-ab.py` | A/B the dotted-module constructor resolution (WI-lifol) on real repositories. |
| `measure-escape-closing-ceiling.py` | What is the MAXIMUM finding-level payoff of closing §3a escape sites? |
| `measure-escape-shapes.py` | Where does the ADR-0017 §3a walk lose a tainted value, and to what? |
| `measure-factory-receiver-shape.py` | How often does real Python obtain a catalogued I/O receiver from a FACTORY? |
| `measure-fingerprint-stamp-cost.py` | Price the ``stamp_symbol_fingerprints`` post-pass and prove its cost model. |
| `measure-go-composite-literal-ab.py` | Measure one ARM of the Go composite-literal receiver-typing change. |
| `measure-go-import-versioning.py` | Paired A/B for INV-javid: what does binding a ``/vN`` package's real name move? |
| `measure-go-receiver-typing-gap.py` | Size the Go receiver-typing gap: how many catalogued I/O method calls are unreachable |
| `measure-io-boundary-construct-ab.py` | A/B the io-boundary module-hint branch's method-construct filter. |
| `measure-module-matches-arm2-ab.py` | A/B arm 2 of ``_module_matches``: case VALUE against PARENT AGREEMENT. |
| `measure-narrowing-headroom.py` | How much of the run set could Phase 3 drop, and what forbids dropping it. |
| `measure-parse-redundancy.py` | Count how many times a single run parses the SAME file. |
| `measure-playbook-overlap.py` | Measure read-then-injected playbook overlap (waste signal). |
| `measure-row-inflation.py` | What does a composed walk COST in emitted rows?  (WI-famig step 2) |
| `measure-sanitizer-module-slot-ab.py` | A/B the sanitizer registration gate's module-slot permit branch. |
| `measure-survey-phase-split.py` | Attribute a cold ``run_survey`` wall-clock to individual pipeline phases. |
| `measure-symbol-id-colon-conformance.py` | Count symbol ids whose colon layout makes two parsers disagree (INV-fokik / WI-ribuz). |
| `measure-taint-arm-census.py` | Census of PRODUCTION ``_ddg_taint_reaches`` calls, by arm, gate and verdict. |
| `measure-taint-precision.py` | Of the taint flows hypergumbo reports as violations, how many are real? |
| `measure_code_tree.py` | Which tree's hypergumbo does a measurement script measure? Chosen, never inherited. |
| `per_package_fallback.py` | Per-package fallback for ``scripts/smart-test``'s test selection. |
| `prepr` | the pre-PR run. Every PR is expected to pass it before auto-pr. |
| `prose-only-files` | Print the ``.py`` files that differ from a commit in comments or docstrings only. |
| `publish-scheduled-verdict` | Publish a scheduled CI run's verdict to the ``badges`` branch. |
| `refresh-ci-constraints` | Regenerate .ci/constraints.txt from the install lines of CI and scripts/dev-install. |
| `refresh-stdlib-modules` | Refresh the ``stdlib_modules`` section of an IO-primitive YAML catalog. |
| `regenerate-backend-agreement-table` | Regenerate ``docs/audits/0019-backend-agreement-rust-aardvark-dns.md``. |
| `repin-line-citations` | Re-pin ``path=`` / ``line=`` / ``anchor=`` citations whose line moved. |
| `scheduled-gate` | May a change be merged while the last scheduled full run stands as it does? |
| `scheduled-trace` | Name the commits to look at for a red scheduled run (``ci-debug trace``). |
| `score-readability` | Score the reader load of Python source files, one function at a time. |
| `scrub-transcript-corpus` | Backfill: redact known secrets across the whole retained transcript corpus. |
| `show-site` | Print the code around one I/O allowlist site, for a human reviewing the sheet. |
| `show-site-reach` | Print the code an I/O allowlist site's function REACHES, for a human reviewing the sheet. |
| `site-slices` | Write one forward slice per function that holds an I/O allowlist site. |
| `smart-test-bed` | Score smart-test's selectors on a small repo, in seconds (WI-damom). |
| `smart-test-remote` | smart-test's remote runs: smart-test-remote run ... | compare A.xml B.xml |
| `tracker-path-linter` | Scan tracker items for stale file-path references. |
| `typed-self-map` | the scheduled suite's self-map gates, run locally before a pull request. |
| `typed-self-map-remote` | The typed self-map on a runner: typed-self-map-remote --log-dir DIR |
| `typeshed-declarers` | Write the table of the class each python.yaml type row's method is declared on. |
| `verify-tracker-pr` | Check if a tracker sync PR's ops data is already |
| `write-site-reports` | Write one report per row of the reading sheet: the code around the site, then the code its function reaches. |
| `yaml-catalog-index` | Index hypergumbo's YAML catalogs (canonical-registry view). |

## Adding a New Analyzer

1. Create analyzer in the appropriate lang package:
   - Mainstream: `packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/<language>.py`
   - Common: `packages/hypergumbo-lang-common/src/hypergumbo_lang_common/<language>.py`
   - Extended1: `packages/hypergumbo-lang-extended1/src/hypergumbo_lang_extended1/<language>.py`
2. Write `analyze_<language>(repo_root: Path) -> AnalysisResult` and decorate it
   with `@register_analyzer("<language>")` (`analyze/registry.py`); the decorator
   raises `LanguageDeclarationError` if the language is not in the taxonomy
3. Add the module to `ANALYZER_MODULES` in the package's `__init__.py`
   (the package exposes it through the `hypergumbo.analyzers` entry point)
4. Add tests in the package's `tests/` directory

## Adding a New Linker

Per [ADR-3bbb](adr/3bbb-linker-subcategory-restoration.md), the first line of every linker module's docstring must declare its subcategory in the form `"""<Protocol|Bridge|Framework|Infrastructure> linker: <one-line purpose>.`

1. Create `packages/hypergumbo-core/src/hypergumbo_core/linkers/<name>.py`
2. Register it with the decorator:

```python
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerRequirement,
    LinkerResult,
    register_linker,
)

@register_linker(
    "ipc",
    priority=50,
    activation=LinkerActivation(frameworks=["tauri"]),
    requirements=[LinkerRequirement(...)],
    depends_on=[["javascript"], ["rust"]],
)
def link_ipc(ctx: LinkerContext) -> LinkerResult:
    repo_root = ctx.repo_root
    # ... do linking ...
    return LinkerResult(symbols=symbols, edges=edges, run=run)
```

3. Import the module in `hypergumbo_core/all_linkers.py` (`import hypergumbo_core.linkers.<name> as _<name>_linker  # noqa: F401`); the decorator runs only when something imports the module
4. Add tests in `packages/hypergumbo-core/tests/test_<name>_linker.py`

## Module Reference (auto)

### Core

- **`hypergumbo_core.agent_instructions`**: Files a coding-agent tool loads as instructions: found, listed, nev...
- **`hypergumbo_core.all_linkers`**: Every linker module, imported once so that each registers itself.
- **`hypergumbo_core.analyzer_disclosure`**: Dated per-language declarations of whether an analyzer emits the ex...
- **`hypergumbo_core.analyzer_identity`**: Compute a hash representing the analyzer's identity (WI-panih).
- **`hypergumbo_core.anchor_execution`**: When anchored code runs: the one contract reachability consumers sh...
- **`hypergumbo_core.arbitration`**: The arbitration policy: precedence among a language's producers (AD...
- **`hypergumbo_core.argument_fit`**: Does an argument fit a parameter? The judgment the overload choice ...
- **`hypergumbo_core.arguments`**: What a call's own code states about each argument: ``meta["argument...
- **`hypergumbo_core.ast_walk`**: One ``ast.walk`` of a module, kept while the module lives.
- **`hypergumbo_core.audit_findings`**: Parser and validator for the audit-findings document format.
- **`hypergumbo_core.axis_drift`**: Field-agnostic AST drift detector for axis-bearing canonical regist...
- **`hypergumbo_core.axis_meta_keys`**: Canonical registry of ``Symbol.meta`` and ``Edge.meta`` key names.
- **`hypergumbo_core.backend_agreement`**: The backend-agreement instrument (ADR-0057 §5, §10; WI-dajif).
- **`hypergumbo_core.backend_consent`**: Ask before a backend runs the analysed repository's code (ADR-0045 ...
- **`hypergumbo_core.backend_install`**: ``hypergumbo install-backend``: everything one type-checker backend...
- **`hypergumbo_core.backend_presence`**: Whether a type-checker backend is installed: the question, kept apa...
- **`hypergumbo_core.backend_selection`**: Precedence resolution for per-backend opt-in decisions (ADR-0045 ru...
- **`hypergumbo_core.backend_trust`**: Per-repository backend trust grants (ADR-0045 rulings 5-8).
- **`hypergumbo_core.behavior_map_io`**: Deprecation shim: ``behavior_map_io`` was renamed to ``survey_io`` ...
- **`hypergumbo_core.behaviours`**: A BEAM behaviour's shared shape: callback identity and the two edge...
- **`hypergumbo_core.block_hash`**: AST-block hashing: the change unit for coverage-directed test selec...
- **`hypergumbo_core.budget_report`**: The test budget, as a REPORT: what a cut could save and what it wou...
- **`hypergumbo_core.build_grammars`**: Build tree-sitter grammars from source for languages not available ...
- **`hypergumbo_core.c_compiler`**: Whether this machine has a C compiler, and how its user would insta...
- **`hypergumbo_core.call_constructs`**: The declared vocabulary of ``Edge.meta["call_construct"]``, and wha...
- **`hypergumbo_core.candidates`**: What an unresolved call was not decided among: ``meta["candidates"]``.
- **`hypergumbo_core.catalog`**: Catalog of available analysis passes (registry-derived).
- **`hypergumbo_core.catalogue_home`**: ADR-0047 rulings 3 and 4: a findable home for the user's catalogue ...
- **`hypergumbo_core.catalogue_inventory`**: WI-vafit — the inventory a USER needs of what this installation knows.
- **`hypergumbo_core.catalogues_doc`**: Render ``docs/CATALOGUES.md``: the one user-facing page about catal...
- **`hypergumbo_core.cfg`**: Language-parameterized CFG builder using fringe-based recursive alg...
- **`hypergumbo_core.change_reach`**: How a change to one function reaches other code, and which test cod...
- **`hypergumbo_core.changed_files`**: What the files on disk say that a commit does not: which files, whi...
- **`hypergumbo_core.check_id_construction`**: Static enforcement of ADR-0034's id-construction discipline (WI-vod...
- **`hypergumbo_core.check_recorded_producer_input`**: Static enforcement of ADR-0057 §12: cross-backend tests use recorde...
- **`hypergumbo_core.claims_coverage_guard`**: Per-PR guard for the self-claims COVERAGE question (INV-jojog).
- **`hypergumbo_core.community_framework_effects`**: What each community framework file in the user's channel keeps reac...
- **`hypergumbo_core.compact`**: Compact output mode: budget-aware symbol selection + residual summa...
- **`hypergumbo_core.confidence`**: Evidence -> confidence derivation (the ADR-0039 detection-reliabili...
- **`hypergumbo_core.confidence_sites`**: Static audit of explicit ``Edge.create(confidence=...)`` sites (WI-...
- **`hypergumbo_core.construction`**: What a construction runs: its initializer, and the members the lang...
- **`hypergumbo_core.coverage_census`**: Per-test coverage census and test-trajectory search.
- **`hypergumbo_core.cxx_value_flow`**: Value flow inside C++ functions: a read's OUT-ARGUMENT to a dangero...
- **`hypergumbo_core.cycle_log`**: The cycle log: how long a change takes to reach dev, kept append-only.
- **`hypergumbo_core.cycle_mentions`**: Item rows of the cycle log: when a tracker item was mentioned after...
- **`hypergumbo_core.dataflow`**: YAML-driven dataflow classification for edges (ADR-0015).
- **`hypergumbo_core.dataflow_scope`**: Published data-flow coverage scope for taint output — INV-karud cla...
- **`hypergumbo_core.datamodels`**: Data model detection for code analysis.
- **`hypergumbo_core.ddg_build`**: Repo-level DDG construction: walk a repo, build a CFG per function,...
- **`hypergumbo_core.dead_code_structure`**: The structure of ``dead-code-maybe``'s candidate list: roots, name ...
- **`hypergumbo_core.declared_test_inputs`**: Test-input directories a repository declares in ``.hypergumbo.toml`...
- **`hypergumbo_core.discovery`**: File discovery: excludes, installed-dependency detection, locales, ...
- **`hypergumbo_core.edge_types`**: Canonical registry of edge types in hypergumbo's behavior map.
- **`hypergumbo_core.entrypoint_kinds`**: Canonical registry of entrypoint kinds: the entrypoint-kind axis (A...
- **`hypergumbo_core.entrypoints`**: Entrypoint detection for code analysis using YAML-driven pattern ma...
- **`hypergumbo_core.evidence_types`**: Canonical registry of Edge.evidence_type values in hypergumbo's beh...
- **`hypergumbo_core.fallback_coherence`**: INV-zuhub fallback-coherence linter.
- **`hypergumbo_core.finalize`**: The finalize stage: the single pre-serialization reconcile point (A...
- **`hypergumbo_core.fingerprint`**: Symbol-level structural content fingerprinting (WI-fanun).
- **`hypergumbo_core.forked_workers`**: Run one piece of work in several forked processes and collect their...
- **`hypergumbo_core.framework_evidence`**: Evidence that a framework pattern file may label a symbol.
- **`hypergumbo_core.framework_patterns`**: Framework pattern matching for symbol enrichment (ADR-3aaa).
- **`hypergumbo_core.framework_roles`**: The framework roles linkers write, and which of them stand for a ca...
- **`hypergumbo_core.gitleaks`**: Gitleaks integration for secret scanning.
- **`hypergumbo_core.graph_rows`**: The reverse file walk, and the analysis graph kept as rows to answe...
- **`hypergumbo_core.graph_select`**: Selecting the files a change affects from a graph of an OLDER tree.
- **`hypergumbo_core.identity_schemes`**: The identity schemes and the label each one puts on its values.
- **`hypergumbo_core.import_closure`**: File-level import closure: which files load a given file.
- **`hypergumbo_core.import_scope`**: Per-file import-binding bookkeeping for language analyzers (WI-tihu...
- **`hypergumbo_core.in_repo_catalogues`**: In-repo catalogue data: the operator's opt-in, and what git says ab...
- **`hypergumbo_core.install_steps`**: Copy-paste install steps for the backends' external binaries.
- **`hypergumbo_core.installed_env`**: What is installed changes rarely: read it once per environment.
- **`hypergumbo_core.interface_declarers`**: Which Python classes are INTERFACES: a call labelled by one names n...
- **`hypergumbo_core.io_boundary`**: I/O boundary analysis — catalogue, matching, tagging and map (ADR-0...
- **`hypergumbo_core.io_boundary_types`**: Canonical registry of I/O-boundary values — the io-boundary axis (A...
- **`hypergumbo_core.io_primitive_kinds`**: Canonical registry of I/O-primitive kinds — the io-primitive-kind a...
- **`hypergumbo_core.ir`**: Internal Representation (IR) for code analysis.
- **`hypergumbo_core.jank.history`**: Read a repository's history along the first parent, one record per ...
- **`hypergumbo_core.jank.joins`**: Join a survey's columns to the ``jank`` file rows, beside churn and...
- **`hypergumbo_core.jank.mechanical`**: Flag mechanical commits and exclude generated or vendored paths (AD...
- **`hypergumbo_core.jank.periods`**: Cut a history's time into periods: quarters, months or releases (AD...
- **`hypergumbo_core.jank.report`**: Build the ``jank`` report: cells per package row and period, file t...
- **`hypergumbo_core.jank.space`**: Replay the history to know every file's size and package at every c...
- **`hypergumbo_core.js_package_entry`**: The file a bare npm specifier names inside an in-tree package: Node...
- **`hypergumbo_core.json_chunks`**: The text of ``json.dump(obj, f, indent=2, sort_keys=True)``, in chu...
- **`hypergumbo_core.jvm_proxy`**: The user's proxy, said the way a JVM takes it.
- **`hypergumbo_core.kept_work`**: Work a function keeps for later calls, shown to the test recorder.
- **`hypergumbo_core.kept_work_guard`**: The guard over work kept by hand: every function of the repository ...
- **`hypergumbo_core.language_attributes`**: The attributes a language defines for itself, apart from those a pr...
- **`hypergumbo_core.library_signatures`**: The library-signature catalogue: what a library producer RETURNS.
- **`hypergumbo_core.limits`**: Limits tracking for behavior map output.
- **`hypergumbo_core.linkers.registry`**: Linker registry for dynamic dispatch.
- **`hypergumbo_core.manifest_facts`**: What a project's own manifest says to somebody about to work on it.
- **`hypergumbo_core.member_names`**: Single home for the owner/member separator vocabulary in ``Symbol.n...
- **`hypergumbo_core.memory_forecast`**: Will this run fit in the memory that is free? Asked once, before an...
- **`hypergumbo_core.memory_headroom`**: How much more memory this process may take, and the guard that stop...
- **`hypergumbo_core.memory_reservations`**: What the other runs of this user will still take, and a place to sa...
- **`hypergumbo_core.meta_key_coherence`**: Producer-side registry gate for ``Edge.meta`` keys (WI-lijaz).
- **`hypergumbo_core.meta_write_discipline`**: Static enforcement of ``MetaKeySpec.write_discipline`` (INV-hazov).
- **`hypergumbo_core.metrics`**: Metrics computation for behavior map output.
- **`hypergumbo_core.module_key_axis`**: The module-key axis: what may occupy a module slot (ADR-0051).
- **`hypergumbo_core.module_sets`**: A disjunctive module slot is stored once and named by a short handl...
- **`hypergumbo_core.multi_value_field_axis`**: Multi-value field axis declaration linter (WI-busij).
- **`hypergumbo_core.name_matcher`**: Name-form normalization at matcher boundaries (Level 2 of WI-zigah).
- **`hypergumbo_core.new_def_reach`**: How unchanged code reaches a NEW def: the method it overrides, the ...
- **`hypergumbo_core.node_memory`**: How much memory the Node.js indexers may use (scip-python, scip-typ...
- **`hypergumbo_core.noise_filter`**: Default-view noise predicate for the survey pipeline (Phase D).
- **`hypergumbo_core.overload_arity`**: Choose among same-named callables by the call's argument count.
- **`hypergumbo_core.overview_rank`**: Order non-source files by how likely they are to explain the project.
- **`hypergumbo_core.own_file_first`**: A name that several files declare: the caller's own file's, or nobo...
- **`hypergumbo_core.own_member`**: The members a type declares, as a call in the type's body sees them...
- **`hypergumbo_core.owner_ancestry`**: A call on an in-repo type it does not define reaches the type's LIB...
- **`hypergumbo_core.parallel_parity`**: Check that an analyzer gives the same output with its passes in forked
- **`hypergumbo_core.partial_install_warnings`**: Runtime warnings for partial installations (ADR-0010 Item 8).
- **`hypergumbo_core.pass_cache`**: When a recorded pass may stand in for running a test file again.
- **`hypergumbo_core.pass_clock`**: Per-pass cost clock: a pass's wall time AND its own-thread CPU time.
- **`hypergumbo_core.pass_metadata`**: Per-pass metadata lookup for the finalize stage (run-lifecycle:F1 /...
- **`hypergumbo_core.pass_silence`**: Canonical pass-silence-reason axis (INV-bikaj / INV-hujog).
- **`hypergumbo_core.paths`**: Centralized path handling utilities for hypergumbo.
- **`hypergumbo_core.pipe_console`**: A rich ``Console`` whose broken pipe is a ``BrokenPipeError``, not ...
- **`hypergumbo_core.plugin_commands`**: Commands that optional packages add to ``hypergumbo``, found by ent...
- **`hypergumbo_core.pool_threads`**: How many threads the analyzer pool and a linker priority group get.
- **`hypergumbo_core.producer_coherence`**: Producer-side axis-coherence linter for Edge / Symbol constructors.
- **`hypergumbo_core.profile`**: Repo profile detection - language and framework heuristics.
- **`hypergumbo_core.prose_only`**: Prose-only changes: which tests a comment or docstring edit can aff...
- **`hypergumbo_core.protocol_defaults`**: A protocol requirement and the default implementations its extensio...
- **`hypergumbo_core.protocol_origins`**: Canonical registry of ``Symbol.protocol_origin`` values (ADR-0031).
- **`hypergumbo_core.python_stdlib_versions`**: Top-level modules that are stdlib on some supported Python but not ...
- **`hypergumbo_core.qualified_name_axis`**: Per-language separator policy for ``Symbol.qualified_name`` (ADR-00...
- **`hypergumbo_core.ranking`**: Symbol and file ranking utilities for hypergumbo output.
- **`hypergumbo_core.reach_by_tests`**: Which tests reach which functions, by the static call graph.
- **`hypergumbo_core.readability`**: The reader-load panel: score Python functions one at a time.
- **`hypergumbo_core.readme_prose`**: Which README text can be a project's description, stated once.
- **`hypergumbo_core.receiver_blind_magnets`**: INV-fahub receiver-blind method-magnet detector (language-agnostic).
- **`hypergumbo_core.receiver_origin`**: Where a receiver nobody could type came from: ``meta["receiver_orig...
- **`hypergumbo_core.record_dicts`**: Records shown as their dicts: the survey's nodes and edges without ...
- **`hypergumbo_core.reference_candidates`**: Which declarations a name written in a file can refer to.
- **`hypergumbo_core.repo_cache`**: Where a repository's cached results live.
- **`hypergumbo_core.repo_fingerprint`**: Repository fingerprint: spec-defined hash of analyzed code state.
- **`hypergumbo_core.repo_tier_offer`**: ADR-0047 ruling 9 — the developer-audience offer, and the decision ...
- **`hypergumbo_core.reproducible`**: ``survey --reproducible``: the fixed values a byte-reproducible sur...
- **`hypergumbo_core.resolved_by`**: The declared vocabulary of ``Edge.resolved_by``: what scoped the ch...
- **`hypergumbo_core.resolved_by_sites`**: Static check of the resolution mark's two promises (audit-findings ...
- **`hypergumbo_core.route_evidence`**: Evidence that an analyzer's route marker is an HTTP route.
- **`hypergumbo_core.routes`**: Canonical route accessor: decides route-ness and extracts path, met...
- **`hypergumbo_core.run_order`**: The order a self-selected test run hands its files to pytest in.
- **`hypergumbo_core.run_state`**: What a test run ran against: the tree by content, and the environment.
- **`hypergumbo_core.run_status`**: Run status for humans watching a long run: a phase line, a heartbea...
- **`hypergumbo_core.runtime_coherence`**: Runtime corpus-based coherence check for the ADR-0023 edge-type axis.
- **`hypergumbo_core.rust_analyzer_install`**: Installer + availability helpers for the ``rust-analyzer`` binary (...
- **`hypergumbo_core.safety_zones`**: Hypergumbo's internal write wrappers — declare each write's safety ...
- **`hypergumbo_core.same_site`**: Which of a stub's call lines a second producer's edge answers (ADR-...
- **`hypergumbo_core.scip.calls`**: SCIP ``Occurrence`` → hypergumbo call-edge translation shim.
- **`hypergumbo_core.scip.descriptor`**: Parser for Sourcegraph SCIP symbol strings.
- **`hypergumbo_core.scip.edges`**: SCIP ``Index`` → hypergumbo ``Edge`` translation shim (WI-mafut Pha...
- **`hypergumbo_core.scip.index`**: SCIP ``Index`` → hypergumbo ``Symbol`` translation shim.
- **`hypergumbo_core.scip.read`**: Reading a SCIP index from its bytes, whichever form its positions a...
- **`hypergumbo_core.scip.resolve`**: Resolve a SCIP symbol to the record it names, in the Document that ...
- **`hypergumbo_core.scip.sites`**: Every occurrence of a SCIP index, by the token it sits on: the site...
- **`hypergumbo_core.scip.trial`**: Add what an index no backend reads says to the built-in analyzers' ...
- **`hypergumbo_core.scip_go_install`**: Availability probes for the scip-go backend.
- **`hypergumbo_core.scip_java_install`**: Availability probes for the scip-java backend.
- **`hypergumbo_core.scip_python_install`**: Availability probes for the scip-python backend (WI-nanom).
- **`hypergumbo_core.scip_typescript_install`**: Availability probes for the scip-typescript backend.
- **`hypergumbo_core.security_help`**: What the security commands say about themselves in ``--help``.
- **`hypergumbo_core.security_show`**: What the security commands print on request: ``--show`` and ``confi...
- **`hypergumbo_core.selection.filters`**: Path classification and symbol kind filtering for selection.
- **`hypergumbo_core.selection.language_proportional`**: Language-proportional symbol selection utilities.
- **`hypergumbo_core.selection.token_budget`**: Token estimation and budget management for LLM-aware output.
- **`hypergumbo_core.selection_index`**: Incremental ``block -> tests`` index for coverage-directed test sel...
- **`hypergumbo_core.selection_log`**: Durable evidence log for the coverage-selection shadow phase.
- **`hypergumbo_core.selection_shadow`**: Shadow-mode comparison: what coverage WOULD have selected, versus w...
- **`hypergumbo_core.shared_files_notice`**: One line on the first analysis after shared catalogue files arrived.
- **`hypergumbo_core.signature_axis`**: The callable-signature axis: what ``Symbol.signature`` is for (ADR-...
- **`hypergumbo_core.slice`**: Graph slicing for LLM context extraction.
- **`hypergumbo_core.spec_validator`**: Spec-vs-data validator stage (ADR-0033, INV-sugat).
- **`hypergumbo_core.started_programs`**: What a program a test started could have done that the test's own p...
- **`hypergumbo_core.statement_diff`**: Which tests a change to a function needs, from records made BEFORE ...
- **`hypergumbo_core.statement_narrow`**: Which tests of a local run the by-statement selector leaves out.
- **`hypergumbo_core.statement_select`**: The by-statement test selector: the tests that ran a changed statem...
- **`hypergumbo_core.supplied_index`**: Read, check and place the SCIP indexes given with ``--scip-index``.
- **`hypergumbo_core.supply_chain`**: Supply chain classification for code analysis.
- **`hypergumbo_core.survey_comparison`**: Telling two surveys of one tree apart: whether they agree, and at w...
- **`hypergumbo_core.survey_io`**: Consumer-side helper for reading hypergumbo survey maps (WI-mokim).
- **`hypergumbo_core.symbol_indexes`**: Multi-value Symbol-name indexes for analyzers and linkers (WI-sofaf).
- **`hypergumbo_core.symbol_kinds`**: Canonical registry of Symbol.kind values in hypergumbo's behavior map.
- **`hypergumbo_core.symbol_resolution`**: Unified symbol resolution with pluggable matching strategies.
- **`hypergumbo_core.taint`**: Taint catalog loading and taint-flow propagation (ADR-0017).
- **`hypergumbo_core.taint_refine`**: Post-DDG IR refinement pass: resolve unresolved-external method-cal...
- **`hypergumbo_core.taxonomy`**: File taxonomy classification (ADR-0004).
- **`hypergumbo_core.terminal_text`**: Text the analysed repository wrote, made visible before it reaches ...
- **`hypergumbo_core.test_masking`**: Slow test masking for smart-test.
- **`hypergumbo_core.test_only_reachability`**: Find production functions whose only callers live in test modules.
- **`hypergumbo_core.tier_filter`**: The supply-chain tier filter: ONE function for ``run_survey`` and t...
- **`hypergumbo_core.tier_projection`**: What a budget tier carries of each part of a survey (WI-lavum).
- **`hypergumbo_core.tool_output`**: The end of what a backend's tool printed, in the form a warning car...
- **`hypergumbo_core.tool_path`**: Find an external tool on ``PATH`` without finding one the analysed ...
- **`hypergumbo_core.tool_probe`**: Availability probes: ask a backend's tool ``--version`` where the a...
- **`hypergumbo_core.tree_walk`**: Walks over a tree-sitter tree: every node, in source order, without...
- **`hypergumbo_core.type_visibility`**: Which type a name means, as seen from one place in one file (ADR-00...
- **`hypergumbo_core.user_config`**: User and project configuration files (ADR-0045 rulings 1, 2, 3, 5; ...
- **`hypergumbo_core.validation_ratchet`**: Shrink-only ratchet comparison for validation-report violation matr...
- **`hypergumbo_core.value_flow`**: Static string-value flow inside one module, for the registry gates.
- **`hypergumbo_core.verify_claims`**: Security claim verification against I/O boundary and taint-flow ana...
- **`hypergumbo_core.visibility`**: Canonical visibility axis (INV-jusot).
- **`hypergumbo_core.wall_time`**: A local test run's wall time, said against its target.
- **`hypergumbo_core.yaml_catalogs`**: Canonical registry of YAML catalog directories shipped under hyperg...

### Analyzers

- **`hypergumbo_core.analyze.all_analyzers`**: Analyzer orchestration + the stable analyzer-dispatch import points.
- **`hypergumbo_core.analyze.base`**: Base classes and utilities for language analyzers.
- **`hypergumbo_core.analyze.c_family`**: The C-family declarator walk: where a C, C++ or CUDA definition nam...
- **`hypergumbo_core.analyze.config_secrets`**: Which config keys hold secrets, and what their values become in the...
- **`hypergumbo_core.analyze.cyclomatic`**: Grammar-agnostic McCabe cyclomatic-complexity walker + decision-poi...
- **`hypergumbo_core.analyze.edge_source`**: Where an edge comes FROM: the src of every edge is an emitted symbo...
- **`hypergumbo_core.analyze.edge_target`**: Where an edge goes TO: every endpoint is the id of a node, never a ...
- **`hypergumbo_core.analyze.file_records`**: One file pseudo-symbol per path, whoever names the file.
- **`hypergumbo_core.analyze.merge_producers`**: The merge pass: two producers' records for one declaration become o...
- **`hypergumbo_core.analyze.registry`**: Analyzer registry for decorator-based dynamic dispatch.
- **`hypergumbo_core.analyze.var_scope`**: Variable types that close with the function that binds them (INV-za...
- **`hypergumbo_lang_mainstream.bash`**: Bash/shell script analyzer using tree-sitter.
- **`hypergumbo_lang_mainstream.c`**: C analysis pass using tree-sitter-c.
- **`hypergumbo_lang_mainstream.c_def_use`**: C def/use extractor for intraprocedural dataflow (ADR-0017 §1c, WI-...
- **`hypergumbo_lang_mainstream.cmake`**: CMake analysis pass using tree-sitter.
- **`hypergumbo_lang_mainstream.cpp`**: C++ analysis pass using tree-sitter-cpp.
- **`hypergumbo_lang_mainstream.cpp_for_condition`**: A declaration as a ``for`` statement's condition, respelled for the...
- **`hypergumbo_lang_mainstream.cpp_receivers`**: Which class's member a C++ call on a receiver reaches: ``p->f()``, ...
- **`hypergumbo_lang_mainstream.cpp_templates`**: Which class-template specialization a C++ call reaches, read from t...
- **`hypergumbo_lang_mainstream.cpp_xpcom`**: What Gecko's XPCOM and cycle-collection macros declare in a C++ class.
- **`hypergumbo_lang_mainstream.csharp`**: C# analysis pass using tree-sitter-c-sharp.
- **`hypergumbo_lang_mainstream.css`**: CSS stylesheet analysis using tree-sitter-css.
- **`hypergumbo_lang_mainstream.dockerfile`**: Dockerfile analysis pass using tree-sitter.
- **`hypergumbo_lang_mainstream.gitignore`**: Gitignore file analyzer using tree-sitter.
- **`hypergumbo_lang_mainstream.go`**: Go analysis pass using tree-sitter-go.
- **`hypergumbo_lang_mainstream.go_def_use`**: Go def/use extractor for intraprocedural dataflow analysis (ADR-001...
- **`hypergumbo_lang_mainstream.groovy`**: Groovy analysis pass using tree-sitter-groovy.
- **`hypergumbo_lang_mainstream.header_owner`**: Which of the C, C++ and ObjC analyzers owns a ``.h`` file (WI-somod).
- **`hypergumbo_lang_mainstream.html`**: HTML script tag analysis pass.
- **`hypergumbo_lang_mainstream.import_bound_bases`**: Import-bound base classes that name an external package (WI-pivap).
- **`hypergumbo_lang_mainstream.include_closure`**: The headers a C translation unit can see, transitively (INV-zikul).
- **`hypergumbo_lang_mainstream.ini`**: INI configuration file analyzer using tree-sitter.
- **`hypergumbo_lang_mainstream.java`**: Java analysis pass using tree-sitter-java.
- **`hypergumbo_lang_mainstream.java_def_use`**: Java def/use extractor for intraprocedural dataflow (ADR-0017 §1c, ...
- **`hypergumbo_lang_mainstream.js_ts`**: JavaScript/TypeScript/Svelte/Vue analysis pass using tree-sitter.
- **`hypergumbo_lang_mainstream.json_config`**: JSON configuration analysis pass using tree-sitter-json.
- **`hypergumbo_lang_mainstream.jupyter`**: Jupyter notebook (.ipynb) analyzer.
- **`hypergumbo_lang_mainstream.jvm_deps`**: JVM dependency manifest parsing for Gradle and Maven projects.
- **`hypergumbo_lang_mainstream.jvm_implicit_imports`**: The owner a JVM static call names, when the source wrote only a sim...
- **`hypergumbo_lang_mainstream.jvm_merge_key`**: The merge key the JVM languages' producers share (ADR-0057 §10).
- **`hypergumbo_lang_mainstream.kotlin`**: Kotlin analysis pass using tree-sitter-kotlin.
- **`hypergumbo_lang_mainstream.lua`**: Lua analysis pass using tree-sitter-lua.
- **`hypergumbo_lang_mainstream.make`**: Makefile analysis pass using tree-sitter-make.
- **`hypergumbo_lang_mainstream.manifest_targets`**: Build-target extraction from language-specific manifest files.
- **`hypergumbo_lang_mainstream.markdown`**: Markdown documentation analyzer using tree-sitter.
- **`hypergumbo_lang_mainstream.npm_deps`**: npm dependency manifest parsing (``package.json`` + lockfiles).
- **`hypergumbo_lang_mainstream.objc`**: Objective-C analyzer using tree-sitter.
- **`hypergumbo_lang_mainstream.objcxx`**: The C++ view of an Objective-C++ file: its ObjC syntax respelled away.
- **`hypergumbo_lang_mainstream.perl`**: Perl analysis pass using tree-sitter.
- **`hypergumbo_lang_mainstream.php`**: PHP analysis pass using tree-sitter-php.
- **`hypergumbo_lang_mainstream.play_routes`**: Play Framework routes file parser.
- **`hypergumbo_lang_mainstream.powershell`**: PowerShell analysis pass using tree-sitter.
- **`hypergumbo_lang_mainstream.properties`**: Java properties file analyzer using tree-sitter.
- **`hypergumbo_lang_mainstream.py`**: Python AST analysis pass.
- **`hypergumbo_lang_mainstream.py_def_use`**: Python def/use extractor for intraprocedural dataflow analysis (ADR...
- **`hypergumbo_lang_mainstream.py_deps`**: Python dependency manifest parsing for ``pyproject.toml`` projects.
- **`hypergumbo_lang_mainstream.requirements`**: Python requirements.txt analyzer using tree-sitter.
- **`hypergumbo_lang_mainstream.ruby`**: Ruby analysis pass using tree-sitter-ruby.
- **`hypergumbo_lang_mainstream.rust`**: Rust analysis pass using tree-sitter-rust.
- **`hypergumbo_lang_mainstream.rust_def_use`**: Rust def/use extractor for intraprocedural dataflow analysis (ADR-0...
- **`hypergumbo_lang_mainstream.rust_scip`**: SCIP → rust.py stable_id mapping helper (WI-bajuz; typed tier, spec...
- **`hypergumbo_lang_mainstream.scala`**: Scala analysis pass using tree-sitter-scala.
- **`hypergumbo_lang_mainstream.sql`**: SQL schema analysis pass using tree-sitter-sql.
- **`hypergumbo_lang_mainstream.swift`**: Swift analysis pass using tree-sitter-swift.
- **`hypergumbo_lang_mainstream.symbol_introspection`**: Shared per-language dispatchers for Symbol introspection fields.
- **`hypergumbo_lang_mainstream.toml_config`**: TOML configuration file analyzer using tree-sitter-toml.
- **`hypergumbo_lang_mainstream.ts_def_use`**: TypeScript/JavaScript def/use extractor for intraprocedural dataflo...
- **`hypergumbo_lang_mainstream.xml_config`**: XML configuration analysis pass using tree-sitter-xml.
- **`hypergumbo_lang_mainstream.yaml`**: General YAML file-anchor analyzer (INV-babuj).
- **`hypergumbo_lang_mainstream.yaml_ansible`**: YAML/Ansible analyzer using tree-sitter.
- **`hypergumbo_lang_common.astro`**: Astro component analyzer using tree-sitter.
- **`hypergumbo_lang_common.clojure`**: Clojure analysis pass using tree-sitter.
- **`hypergumbo_lang_common.commonlisp`**: Common Lisp analysis pass using tree-sitter.
- **`hypergumbo_lang_common.cuda`**: CUDA analysis pass using tree-sitter-cuda.
- **`hypergumbo_lang_common.dart`**: Dart/Flutter analysis pass using tree-sitter.
- **`hypergumbo_lang_common.elixir`**: Elixir analysis pass using the tree-sitter-language-pack Elixir gra...
- **`hypergumbo_lang_common.elm`**: Elm analysis pass using tree-sitter.
- **`hypergumbo_lang_common.erlang`**: Erlang analysis pass using tree-sitter.
- **`hypergumbo_lang_common.fortran`**: Fortran analysis pass using tree-sitter-fortran.
- **`hypergumbo_lang_common.fsharp`**: F# analysis pass using tree-sitter.
- **`hypergumbo_lang_common.glsl`**: GLSL shader analysis pass using tree-sitter-glsl.
- **`hypergumbo_lang_common.graphql`**: GraphQL schema analysis pass using tree-sitter.
- **`hypergumbo_lang_common.handlebars`**: Handlebars template analyzer using regex patterns.
- **`hypergumbo_lang_common.haskell`**: Haskell analysis pass using tree-sitter-haskell.
- **`hypergumbo_lang_common.hcl`**: HCL/Terraform analyzer using tree-sitter.
- **`hypergumbo_lang_common.hlsl`**: HLSL (DirectX shader) analysis pass using tree-sitter.
- **`hypergumbo_lang_common.ipdl`**: IPDL (Gecko inter-process protocol) analyzer: a hand-written parser.
- **`hypergumbo_lang_common.julia`**: Julia analysis pass using tree-sitter-julia.
- **`hypergumbo_lang_common.just`**: Just (justfile) analyzer using regex patterns.
- **`hypergumbo_lang_common.latex`**: LaTeX analyzer using tree-sitter.
- **`hypergumbo_lang_common.matlab`**: MATLAB language analyzer using tree-sitter.
- **`hypergumbo_lang_common.meson`**: Meson build system analyzer using tree-sitter.
- **`hypergumbo_lang_common.mix_deps`**: Mix dependency manifest parsing (``mix.exs`` + ``mix.lock``).
- **`hypergumbo_lang_common.nix`**: Nix expression analysis pass using tree-sitter-nix.
- **`hypergumbo_lang_common.ocaml`**: OCaml analysis pass using tree-sitter-ocaml.
- **`hypergumbo_lang_common.proto`**: Protocol Buffers (Proto) analysis pass using tree-sitter.
- **`hypergumbo_lang_common.puppet`**: Puppet manifest analyzer using tree-sitter.
- **`hypergumbo_lang_common.purescript`**: PureScript language analyzer using tree-sitter.
- **`hypergumbo_lang_common.qml`**: QML (Qt Modeling Language) analyzer: symbols by regex patterns, cal...
- **`hypergumbo_lang_common.r_lang`**: R language analysis pass using tree-sitter.
- **`hypergumbo_lang_common.racket`**: Racket language analyzer using tree-sitter.
- **`hypergumbo_lang_common.robot`**: Robot Framework analyzer using tree-sitter.
- **`hypergumbo_lang_common.rst`**: reStructuredText analyzer using tree-sitter.
- **`hypergumbo_lang_common.scheme`**: Scheme language analyzer using tree-sitter.
- **`hypergumbo_lang_common.scss`**: SCSS/Sass stylesheet analyzer using tree-sitter.
- **`hypergumbo_lang_common.starlark`**: Starlark (Bazel/Buck) analysis pass using tree-sitter.
- **`hypergumbo_lang_common.svelte`**: Svelte component analyzer using tree-sitter.
- **`hypergumbo_lang_common.thrift`**: Apache Thrift analysis pass using tree-sitter.
- **`hypergumbo_lang_common.vue`**: Vue.js component analyzer using tree-sitter.
- **`hypergumbo_lang_common.webidl`**: WebIDL analyzer: a hand-written parser, and the C++ names Gecko bin...
- **`hypergumbo_lang_common.wgsl`**: WGSL (WebGPU Shading Language) analysis pass using tree-sitter.
- **`hypergumbo_lang_common.xpidl`**: XPIDL (XPCOM interface) analyzer: a hand-written parser.
- **`hypergumbo_lang_extended1.ada`**: Ada analysis pass using tree-sitter.
- **`hypergumbo_lang_extended1.agda`**: Agda analysis pass on the language pack's tree-sitter-agda grammar.
- **`hypergumbo_lang_extended1.apex`**: Apex language analyzer.
- **`hypergumbo_lang_extended1.asm`**: Assembly language analysis pass using tree-sitter.
- **`hypergumbo_lang_extended1.bibtex`**: BibTeX bibliography analyzer using tree-sitter.
- **`hypergumbo_lang_extended1.bitbake`**: BitBake analyzer using tree-sitter.
- **`hypergumbo_lang_extended1.blade`**: Blade template analyzer using regex patterns.
- **`hypergumbo_lang_extended1.capnp`**: Cap'n Proto analysis pass using tree-sitter.
- **`hypergumbo_lang_extended1.circom`**: Circom analysis pass using tree-sitter-circom.
- **`hypergumbo_lang_extended1.cobol`**: COBOL analyzer using tree-sitter.
- **`hypergumbo_lang_extended1.d_lang`**: D language analysis pass using tree-sitter.
- **`hypergumbo_lang_extended1.fennel`**: Fennel language analyzer using tree-sitter.
- **`hypergumbo_lang_extended1.fish`**: Fish shell analysis pass using tree-sitter.
- **`hypergumbo_lang_extended1.gdscript`**: GDScript (Godot) analysis pass using tree-sitter.
- **`hypergumbo_lang_extended1.gleam`**: Gleam language analyzer using tree-sitter.
- **`hypergumbo_lang_extended1.gnuplot`**: Gnuplot script analyzer using regex patterns.
- **`hypergumbo_lang_extended1.hack`**: Hack language analyzer.
- **`hypergumbo_lang_extended1.haxe`**: Haxe language analyzer using tree-sitter.
- **`hypergumbo_lang_extended1.janet`**: Janet language analyzer using tree-sitter.
- **`hypergumbo_lang_extended1.jsonnet`**: Jsonnet configuration language analyzer.
- **`hypergumbo_lang_extended1.kdl`**: KDL (KDL Document Language) configuration analyzer using tree-sitter.
- **`hypergumbo_lang_extended1.lean`**: Lean 4 analysis pass using tree-sitter-lean.
- **`hypergumbo_lang_extended1.llvm_ir`**: LLVM IR analysis pass using tree-sitter.
- **`hypergumbo_lang_extended1.luau`**: Luau language analyzer.
- **`hypergumbo_lang_extended1.mermaid`**: Mermaid diagram analyzer using regex patterns.
- **`hypergumbo_lang_extended1.nim`**: Nim language analysis pass using tree-sitter.
- **`hypergumbo_lang_extended1.odin`**: Odin language analyzer using tree-sitter.
- **`hypergumbo_lang_extended1.pascal`**: Pascal language analyzer using tree-sitter.
- **`hypergumbo_lang_extended1.pony`**: Pony language analyzer using tree-sitter.
- **`hypergumbo_lang_extended1.prisma`**: Prisma schema analyzer using tree-sitter.
- **`hypergumbo_lang_extended1.smithy`**: Smithy API definition language analyzer.
- **`hypergumbo_lang_extended1.solidity`**: Solidity analysis pass using tree-sitter-solidity.
- **`hypergumbo_lang_extended1.sparql`**: SPARQL query analyzer using tree-sitter.
- **`hypergumbo_lang_extended1.tcl`**: Tcl language analyzer using tree-sitter.
- **`hypergumbo_lang_extended1.template_scopes`**: The open-block stack the Blade and Twig analyzers keep for scope ch...
- **`hypergumbo_lang_extended1.tlaplus`**: TLA+ analysis pass using tree-sitter-tlaplus.
- **`hypergumbo_lang_extended1.twig`**: Twig template analyzer using tree-sitter.
- **`hypergumbo_lang_extended1.v_lang`**: V language analyzer using tree-sitter.
- **`hypergumbo_lang_extended1.verilog`**: Verilog/SystemVerilog analysis pass using tree-sitter-verilog.
- **`hypergumbo_lang_extended1.vhdl`**: VHDL analysis pass using tree-sitter-vhdl.
- **`hypergumbo_lang_extended1.wolfram`**: Wolfram Language analysis pass using tree-sitter-wolfram.
- **`hypergumbo_lang_extended1.zig`**: Zig language analyzer using tree-sitter.
- **`hypergumbo_lang_rust_analyzer.analyzer`**: Registered analyzer entry point for the SCIP-backed Rust backend.
- **`hypergumbo_lang_rust_analyzer.crate_units`**: Which crate target each Document of a rust-analyzer index belongs t...
- **`hypergumbo_lang_rust_analyzer.gate`**: Gate for the SCIP-backed Rust analyzer.
- **`hypergumbo_lang_rust_analyzer.graceful_degrade`**: Graceful-degrade orchestrator for the SCIP-backed Rust analyzer (WI...
- **`hypergumbo_lang_rust_analyzer.invoke`**: Shell-out wrapper for ``rust-analyzer scip`` (WI-duzul Slice B-first).
- **`hypergumbo_lang_rust_analyzer.library_names`**: What a rust-analyzer symbol outside the workspace is called in code.
- **`hypergumbo_lang_rust_analyzer.translate`**: SCIP bytes → hypergumbo ``(Symbol, Edge)`` translation with rust.py...
- **`hypergumbo_lang_scip_python.analyzer`**: Registered analyzer entry point for the scip-python backend (WI-nan...
- **`hypergumbo_lang_scip_python.gate`**: Gate for the scip-python backend: on when its binary is installed.
- **`hypergumbo_lang_scip_python.invoke`**: Shell-out wrapper for ``scip-python index`` (WI-nanom).
- **`hypergumbo_lang_scip_python.translate`**: SCIP → hypergumbo IR for scip-python output (WI-nanom).
- **`hypergumbo_lang_scip_typescript.analyzer`**: Registered analyzer entry point for the scip-typescript backend.
- **`hypergumbo_lang_scip_typescript.gate`**: Gate for the scip-typescript backend: on by default, when installed.
- **`hypergumbo_lang_scip_typescript.invoke`**: Shell-out wrapper for ``scip-typescript index``, and what it is ask...
- **`hypergumbo_lang_scip_typescript.translate`**: SCIP → hypergumbo IR for scip-typescript output.
- **`hypergumbo_lang_scip_java.analyzer`**: Registered analyzer entry point for the scip-java backend.
- **`hypergumbo_lang_scip_java.gate`**: Opt-in gate for the scip-java backend.
- **`hypergumbo_lang_scip_java.invoke`**: Shell-out wrapper for ``scip-java index``: which build, which goals...
- **`hypergumbo_lang_scip_java.translate`**: SCIP → hypergumbo IR for scip-java output.
- **`hypergumbo_lang_scip_go.analyzer`**: Registered analyzer entry point for the scip-go backend.
- **`hypergumbo_lang_scip_go.gate`**: Gate for the scip-go backend: on when its program is installed.
- **`hypergumbo_lang_scip_go.invoke`**: Shell-out wrapper for ``scip-go index``, one run per module.
- **`hypergumbo_lang_scip_go.modules`**: Which modules scip-go is run on, and how their indexes become one.
- **`hypergumbo_lang_scip_go.translate`**: SCIP → hypergumbo IR for scip-go output.

### Linkers

- **`hypergumbo_core.linkers._third_party_bases`**: Framework linker: third-party Django-ecosystem base allow-list (WI-...
- **`hypergumbo_core.linkers.airflow_framework_dispatch`**: Framework linker: Airflow class-based plugin framework dispatch (WI...
- **`hypergumbo_core.linkers.angular_template`**: Framework linker: Angular template bindings to the members of their...
- **`hypergumbo_core.linkers.annotation_convention`**: Protocol linker: annotation convention for developer-provided pub/s...
- **`hypergumbo_core.linkers.argparse_dispatch`**: Framework linker: Python argparse subcommand dispatch.
- **`hypergumbo_core.linkers.beam_behaviour`**: Bridge linker: an Elixir ``@behaviour :mod`` reaches the in-repo Er...
- **`hypergumbo_core.linkers.build_target`**: Infrastructure linker: build target for connecting manifest entries...
- **`hypergumbo_core.linkers.caddy_module_dispatch`**: Framework linker: Caddy module-registry dispatch (RegisterModule → ...
- **`hypergumbo_core.linkers.cgo`**: Bridge linker: Cgo for connecting Go C function calls to C/C++ impl...
- **`hypergumbo_core.linkers.cloud_functions`**: Framework linker: a function a deployment file declares to the code...
- **`hypergumbo_core.linkers.containment`**: Infrastructure linker: containment for creating `contains` edges be...
- **`hypergumbo_core.linkers.controller_routes`**: Framework linker: controller → route methods containment.
- **`hypergumbo_core.linkers.crypto_flow`**: Protocol linker: crypto-flow for detecting encryption/decryption bo...
- **`hypergumbo_core.linkers.database_query`**: Protocol linker: database query for detecting SQL queries in applic...
- **`hypergumbo_core.linkers.decorator_dispatch`**: Framework linker: decorator dispatch for registry-based dynamic cal...
- **`hypergumbo_core.linkers.dependency`**: Infrastructure linker: dependency for connecting manifest dependenc...
- **`hypergumbo_core.linkers.di_resolution`**: Framework linker: multi-language dependency injection resolution.
- **`hypergumbo_core.linkers.django_orm_dispatch`**: Framework linker: Django ORM method dispatch (WI-nosug).
- **`hypergumbo_core.linkers.event_sourcing`**: Protocol linker: event sourcing for detecting event publishers and ...
- **`hypergumbo_core.linkers.go_cobra`**: Framework linker: Go spf13/cobra CLI command dispatch.
- **`hypergumbo_core.linkers.go_memberlist`**: Framework linker: Go hashicorp/memberlist cluster delegate callback.
- **`hypergumbo_core.linkers.graphql`**: Framework linker: GraphQL client-schema for detecting cross-file Gr...
- **`hypergumbo_core.linkers.graphql_resolver`**: Framework linker: GraphQL resolver for detecting resolver implement...
- **`hypergumbo_core.linkers.graphql_sdl`**: Infrastructure linker: GraphQL SDL embedded in host-language source.
- **`hypergumbo_core.linkers.grpc`**: Framework linker: gRPC/Protobuf for detecting RPC communication pat...
- **`hypergumbo_core.linkers.http`**: Protocol linker: HTTP client-server for detecting cross-language AP...
- **`hypergumbo_core.linkers.in_process_client`**: Framework linker: a test client's request to the handler that answe...
- **`hypergumbo_core.linkers.inheritance`**: Infrastructure linker: inheritance for creating extends/implements/...
- **`hypergumbo_core.linkers.inherited_calls`**: Infrastructure linker: inherited-call resolution via ancestor walking.
- **`hypergumbo_core.linkers.ipc`**: Protocol linker: IPC for detecting inter-process communication patt...
- **`hypergumbo_core.linkers.ipdl_actor`**: Framework linker: IPDL messages to the C++ actors that send and rec...
- **`hypergumbo_core.linkers.jackson_dispatch`**: Framework linker: Jackson / JavaBean serialization dispatch (WI-gup...
- **`hypergumbo_core.linkers.jni`**: Bridge linker: JNI for connecting Java native methods to C/C++/Rust...
- **`hypergumbo_core.linkers.js_module`**: Infrastructure linker: JS/TS module resolution for cross-file impor...
- **`hypergumbo_core.linkers.kafka_streams_dispatch`**: Framework linker: Kafka Streams topology-builder dispatch (WI-lisov).
- **`hypergumbo_core.linkers.lua_ffi`**: Bridge linker: Lua FFI for connecting LuaJIT FFI calls to C functio...
- **`hypergumbo_core.linkers.message_dispatch`**: Protocol linker: message dispatch for typed wire protocol message p...
- **`hypergumbo_core.linkers.message_queue`**: Protocol linker: message queue for detecting pub/sub communication ...
- **`hypergumbo_core.linkers.method_call_recovery`**: Protocol linker: method-call recovery (history: WI-gigoz).
- **`hypergumbo_core.linkers.middleware_chain`**: Framework linker: middleware chain for connecting consecutive middl...
- **`hypergumbo_core.linkers.napi`**: Bridge linker: Node.js N-API for connecting JavaScript/TypeScript c...
- **`hypergumbo_core.linkers.openapi`**: Framework linker: OpenAPI/Swagger for detecting API schema to handl...
- **`hypergumbo_core.linkers.orm`**: Framework linker: ORM query for detecting ORM model references in a...
- **`hypergumbo_core.linkers.otp`**: Framework linker: OTP GenServer dispatch for Elixir and Erlang.
- **`hypergumbo_core.linkers.phoenix_ipc`**: Framework linker: Phoenix Channels IPC for detecting Elixir IPC pat...
- **`hypergumbo_core.linkers.pyffi`**: Bridge linker: Python FFI, joining ctypes/cffi calls to C/C++ and P...
- **`hypergumbo_core.linkers.react_component`**: Framework linker: React component for detecting JSX composition edges.
- **`hypergumbo_core.linkers.receiver_type_dispatch`**: Infrastructure linker: resolve extension-method and UFCS calls via ...
- **`hypergumbo_core.linkers.route_handler`**: Framework linker: route-handler for connecting routes to their hand...
- **`hypergumbo_core.linkers.router_routes`**: Framework linker: router → route registrations containment.
- **`hypergumbo_core.linkers.ruby_ffi`**: Bridge linker: Ruby FFI gem calls and C-extension registrations to ...
- **`hypergumbo_core.linkers.rust_c_ffi`**: Bridge linker: C/C++ calls to Rust functions exported with C linkag...
- **`hypergumbo_core.linkers.rust_trait_dispatch`**: Framework linker: Rust trait-impl method dispatch (WI-kivut).
- **`hypergumbo_core.linkers.single_holder_name`**: Infrastructure linker: the last resort, a call bound by its name al...
- **`hypergumbo_core.linkers.site_resolution`**: Infrastructure linker: a call stub answered by a semantic index at ...
- **`hypergumbo_core.linkers.solidity_abi`**: Bridge linker: Solidity ABI bridge for connecting TS/JS contract ca...
- **`hypergumbo_core.linkers.subprocess_cli`**: Protocol linker: subprocess-to-CLI for detecting cross-process CLI ...
- **`hypergumbo_core.linkers.swift_objc`**: Bridge linker: Swift/Objective-C bridging.
- **`hypergumbo_core.linkers.tauri_ipc`**: Bridge linker: Tauri IPC for connecting TypeScript/JavaScript invok...
- **`hypergumbo_core.linkers.type_hierarchy`**: Framework linker: type hierarchy for polymorphic dispatch resolution.
- **`hypergumbo_core.linkers.view_template`**: Framework linker: Rails controller action to view template binding.
- **`hypergumbo_core.linkers.view_template_django`**: Framework linker: Django controller action to view template binding...
- **`hypergumbo_core.linkers.view_template_laravel`**: Framework linker: Laravel Blade view-helper → template binding (WI-...
- **`hypergumbo_core.linkers.view_template_phoenix`**: Framework linker: Phoenix controller action to view template (WI-da...
- **`hypergumbo_core.linkers.view_template_spring`**: Framework linker: Spring MVC view-name → template binding (WI-hogik).
- **`hypergumbo_core.linkers.vue_component`**: Infrastructure linker: Vue component for resolving cross-file compo...
- **`hypergumbo_core.linkers.vue_template_method`**: Framework linker: Vue template-method for connecting event handlers...
- **`hypergumbo_core.linkers.wasm_bindgen`**: Bridge linker: wasm_bindgen for connecting JS/TS imports to Rust #[...
- **`hypergumbo_core.linkers.webidl_binding`**: Framework linker: WebIDL members to the C++ methods Gecko's binding...
- **`hypergumbo_core.linkers.websocket`**: Protocol linker: WebSocket for detecting WebSocket communication pa...
- **`hypergumbo_core.linkers.xpidl_interface`**: Framework linker: XPCOM interface members to the C++ methods implem...
- **`hypergumbo_core.linkers.yjs_crdt`**: Framework linker: Yjs/CRDT reactive for detecting pub/sub patterns ...

### CLI & I/O

- **`hypergumbo_core.__main__`**: (no docstring)
- **`hypergumbo_core.cli`**: Command-line interface for hypergumbo.
- **`hypergumbo_core.cli_arguments`**: Argument types and shared flags of the ``hypergumbo`` command line.
- **`hypergumbo_core.cli_help`**: How ``hypergumbo --help`` is laid out.
- **`hypergumbo_core.cli_parser`**: The ``hypergumbo`` argument parser: every subcommand, its flags and...
- **`hypergumbo_core.commands.backends`**: The commands about type-checker backends: install, trust, compare.
- **`hypergumbo_core.commands.cache`**: ``hypergumbo cache-status`` and ``hypergumbo cache-clear``.
- **`hypergumbo_core.commands.cache_housekeeping`**: The size of the on-disk cache, and what keeps it bounded.
- **`hypergumbo_core.commands.catalogs`**: The commands that show or set up what an analysis reads: passes, ca...
- **`hypergumbo_core.commands.compact`**: ``hypergumbo compact``: the compact projection of a survey.
- **`hypergumbo_core.commands.coverage`**: ``hypergumbo test-coverage``: which functions a survey's tests reach.
- **`hypergumbo_core.commands.dead_code`**: ``hypergumbo dead-code-maybe``: production callables no entry point...
- **`hypergumbo_core.commands.dead_code_evidence`**: What ``dead-code-maybe`` weighs before it reports a callable.
- **`hypergumbo_core.commands.explain`**: ``hypergumbo explain``: one symbol, its source, its callers and its...
- **`hypergumbo_core.commands.extras`**: Installing and removing the optional parts: grammars, gitleaks, bac...
- **`hypergumbo_core.commands.handler_slices`**: Handler slices: the per-route-handler forward slices a survey writes.
- **`hypergumbo_core.commands.impact`**: ``hypergumbo impact``: which tests reach a symbol, or a change, and...
- **`hypergumbo_core.commands.impact_change`**: The answer of ``hypergumbo impact`` with no symbol: what the change...
- **`hypergumbo_core.commands.impact_model`**: The answer of ``hypergumbo impact``: which tests reach a symbol, an...
- **`hypergumbo_core.commands.impact_text`**: The text of ``hypergumbo impact``, made from its JSON document alone.
- **`hypergumbo_core.commands.io_boundaries`**: ``hypergumbo io-boundaries``: where a repository's code reaches the...
- **`hypergumbo_core.commands.io_catalogs`**: Which I/O catalogues and overlays a run uses, and what it says abou...
- **`hypergumbo_core.commands.jank`**: ``hypergumbo jank``: churn over the commit history, joined to a sur...
- **`hypergumbo_core.commands.output`**: What the commands share when they report their result.
- **`hypergumbo_core.commands.repeat_finder`**: ``hypergumbo repeat-finder``: groups of structurally identical code.
- **`hypergumbo_core.commands.routes`**: ``hypergumbo routes``: list the API routes of a survey.
- **`hypergumbo_core.commands.search`**: ``hypergumbo search``: find symbols of a survey by name.
- **`hypergumbo_core.commands.sketch`**: ``hypergumbo sketch``: the token-budgeted Markdown overview (the de...
- **`hypergumbo_core.commands.slice`**: ``hypergumbo slice``: the subgraph reachable from an entry point.
- **`hypergumbo_core.commands.substrate`**: How a read command gets the survey it works from.
- **`hypergumbo_core.commands.supply_chain_summary`**: The supply-chain part of a survey: each symbol's tier and the summa...
- **`hypergumbo_core.commands.survey`**: ``hypergumbo survey``: run the full analysis and write the behavior...
- **`hypergumbo_core.commands.symbols`**: ``hypergumbo symbols``: the ranked table of a survey's symbols.
- **`hypergumbo_core.commands.taint_coverage`**: What a taint verdict of ``verify-claims`` can and cannot see.
- **`hypergumbo_core.commands.verify_claims`**: ``hypergumbo verify-claims``: check a claims file against a survey.
- **`hypergumbo_core.schema`**: Schema versioning and behavior map factory.
- **`hypergumbo_core.sketch`**: Token-budgeted Markdown sketch generation.

### Tracker

- **`hypergumbo_tracker.annotations`**: Annotation data model for TUI screenshot annotations (ADR-0020).
- **`hypergumbo_tracker.authority`**: Who is acting, and which config says so: the three answers the trac...
- **`hypergumbo_tracker.cache`**: SQLite per-tier read cache for the hypergumbo tracker.
- **`hypergumbo_tracker.cli`**: CLI entry points for hypergumbo-tracker.
- **`hypergumbo_tracker.clusters`**: Predicted clusters of tracker items: TF-IDF cosine, top-k neighbour...
- **`hypergumbo_tracker.configure`**: Interactive CLI config editor for hypergumbo tracker.
- **`hypergumbo_tracker.default_root`**: The tracker a person's ``htrac`` uses outside any checkout.
- **`hypergumbo_tracker.embeddings`**: Tier 2 embedding-based near-duplicate detection for the hypergumbo ...
- **`hypergumbo_tracker.field_keys`**: What may and may not be stored under a custom field key (INV-varil,...
- **`hypergumbo_tracker.git_hooks`**: Git hook entry point: put back pending ops a git command dropped.
- **`hypergumbo_tracker.hotspot_markup`**: Wrap detected item IDs in Textual ``[@click=...]`` action markup.
- **`hypergumbo_tracker.id_matching`**: Detect tracker item IDs embedded in free-text panes (descriptions, ...
- **`hypergumbo_tracker.item_nav_render`**: Assemble the display content for the tracker TUI item-nav modal.
- **`hypergumbo_tracker.journal`**: Out-of-repo write-ahead journal for tracker ops — the durability su...
- **`hypergumbo_tracker.keys`**: Root sets up and maintains the tracker's signing keys (ADR-0066 dec...
- **`hypergumbo_tracker.migration`**: Migration from markdown governance files to YAML tracker ops.
- **`hypergumbo_tracker.models`**: Data model for the hypergumbo tracker.
- **`hypergumbo_tracker.nav_history`**: Browser-style navigation history for the tracker TUI's item-nav modal.
- **`hypergumbo_tracker.preview`**: Inline SVG preview for TUI discussion threads (ADR-0020 Part 2).
- **`hypergumbo_tracker.preview_pipeline`**: SVG→PNG→ANSI rendering pipeline with graceful degradation (ADR-0020).
- **`hypergumbo_tracker.priority_trend`**: Mean priority of the open items, day by day, replayed from the op l...
- **`hypergumbo_tracker.protected_config`**: Host-level protected tracker config: the only location an agent can...
- **`hypergumbo_tracker.race_log`**: Forensic log for transient I/O races on tracker ``.ops`` files.
- **`hypergumbo_tracker.read_state`**: Which discussion messages are unread, and to whom (ADR-0067 decisio...
- **`hypergumbo_tracker.screenshot_save`**: Screenshot save and auto-create tracker item (ADR-0020, WI-rujoz).
- **`hypergumbo_tracker.search`**: Keyword and item-ID search over tracker items, for the TUI's search...
- **`hypergumbo_tracker.serve`**: Starlette/uvicorn server for htrac serve (ADR-0019).
- **`hypergumbo_tracker.serve_auth_config`**: Auth config schema for htrac serve (ADR-0019).
- **`hypergumbo_tracker.serve_duress`**: DuressHandler Protocol for htrac serve (ADR-0019).
- **`hypergumbo_tracker.serve_password`**: Bcrypt password verification for htrac serve (ADR-0019).
- **`hypergumbo_tracker.serve_sessions`**: In-memory session management for htrac serve (ADR-0019).
- **`hypergumbo_tracker.serve_webauthn`**: WebAuthn/FIDO2 registration and authentication for htrac serve (ADR...
- **`hypergumbo_tracker.setup`**: Idempotent setup wizard for the hypergumbo tracker.
- **`hypergumbo_tracker.signing`**: Signing and verifying tracker ops (ADR-0066).
- **`hypergumbo_tracker.stop_hook`**: Stop hook helpers for the hypergumbo tracker.
- **`hypergumbo_tracker.store`**: Store for the hypergumbo tracker — YAML I/O, compile, CRUD, Lamport...
- **`hypergumbo_tracker.svg_detection`**: SVG path detection in discussion messages (ADR-0020).
- **`hypergumbo_tracker.svg_injection`**: Cell-to-SVG coordinate mapping and annotation injection (ADR-0020).
- **`hypergumbo_tracker.sync`**: Streamlined PR workflow for tracker-only changes.
- **`hypergumbo_tracker.sync_log`**: Always-on file logging for tracker sync operations.
- **`hypergumbo_tracker.tag_catalog`**: Tag catalog: persistent metadata for tracker tags (WI-lifal).
- **`hypergumbo_tracker.trackerset`**: TrackerSet: multi-tier unified view over canonical, workspace, and ...
- **`hypergumbo_tracker.tui`**: Textual TUI for the hypergumbo tracker.
- **`hypergumbo_tracker.user_state`**: Where the tracker keeps one user's files outside the repository.
- **`hypergumbo_tracker.validation`**: Op log and cross-file validation for the hypergumbo tracker.

---

<!--
GENERATION METADATA (for drift detection):
  commit: e5c9b7849176
  commit_count: 12612
  hypergumbo: 12.0.0
  python: 3.12.3
-->