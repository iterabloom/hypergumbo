<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# 0033 — What an object-creation edge points at: a type, an initializer, or both, chosen per language

```yaml
kind: concept_leak_pairs
date: 2026-12-08
pinned_tree: c5df3da67
trigger: the cadence reminder (529 commits against a threshold of 72); the owner asked for the audit and left the domain to the agent, which chose the construction edge, the subject of most commits since audit 0031 (ADR-0064 step 8) and of four open owner calls
outcome: confirmed (one label, two relationships, chosen per language, per resolution path and per producer; some constructions carry a second label)
reviewed_against: [ADR-0023, ADR-0064, INV-kahig ruling 2026-08-20, audit-findings 0030, audit-findings 0031]
owner_rulings: INV-kahig 2026-08-20 (one label, `instantiates`, for object creation; Ruby keeps the initializer as dst; option C, a `calls` to the initializer beside an `instantiates` to the class, rejected); none yet on the question below
filed: [WI-rapul, WI-dogim, WI-dohoz, WI-hovul, WI-kuhoz, WI-losig, WI-gotoz]
referenced: [INV-kahig, WI-tidot, WI-bajik, WI-jubag, WI-gaduf, WI-dabus, WI-hogon, WI-nuham, WI-fagit, INV-rolok, WI-toruz, WI-lidil, WI-kobik, WI-nagam]
```

## Suspicion

`instantiates` carries two relationships under one label: "this code creates a value of type T" (dst a type)
and "this code runs initializer I" (dst a callable). Which one an edge states is chosen per language, and in
C++, Kotlin and Swift both are drawn at one site, so a reader that counts, ranks, walks or tests by
`instantiates` gets a different fact for the same source construct in different languages.

Falsifiable: refuted if the dst kind were one thing per language or split the same way everywhere, every reader
were indifferent to the dst's kind or branched on it on purpose, and no reader counted constructions by counting
edges. All three failed.

## Method

Three read-only sub-agent readers on a worktree pinned at c5df3da67 (producers; readers; adjacent concepts and the
written record), each with fixtures it surveyed with the pinned code; 21 trees surveyed with `scripts/measure-arms
survey` (tree-sitter backend) and one default-backend survey of nest; an independent sub-agent review of the design
question. The orchestrator re-ran every new defect's fixture. Briefs, reports, fixtures, scripts and maps:
`~/hypergumbo_lab_notebook/concept_audit_12082026/`.

## Inventory (dev c5df3da67)

Producers (Step 4.5 trace, packages/*/src): 16 literal `edge_type="instantiates"` sites, 26 calls into 9 helpers
(2 positional), shapes 3 to 6 none. No SCIP backend and no merge layer writes `instantiates`: they draw a
construction as `calls` when the target's declared kind is a constructor and `references` otherwise
(`scip/calls.py:243-247`).

What one construction of a repository type yields, by language (fixtures):

| dst | languages |
|---|---|
| the type only | Python, Java, JS/TS (syntax), Dart (named and factory constructors too), PHP, Scala `new`, Rust (struct, enum), Groovy, Clojure |
| the initializer only | Ruby (`#initialize`); C# when the analyzer finds a declared constructor (the class when none is declared or the shared pass binds a tie); F# for `Box()` (the class for `Box(1)`) |
| both, two `instantiates` | C++ when the chooser picks one constructor (argument count; one argument never chooses); Kotlin and Swift when one initializer takes the call |
| `instantiates` and `calls` | JS/TS with scip-typescript, on by default when installed: `instantiates -> X` beside `calls -> X.constructor` |
| `calls` only | Ruby `.new` with an inherited (`-> Base#initialize`) or absent (unresolved) `initialize`; Scala case-class `Bar(2)` (dst the class); Python `self.Nested()` and lowercase library classes; Kotlin and Swift library types (WI-jubag); Circom components; Solidity `new C`; Swift `T.init(..)` of a library type with a repository extension init (WI-pujat) |
| nothing | Go `T{}` and `new(T)`; Elixir structs; Haxe `new`; D `new` |

Construction sites per tree, live edges only (a superseded stub, kept beside the edge that resolved it, is
counted apart; a folded edge counts its first site):

| tree | live `instantiates` | superseded stubs | sites | type only | initializer only | both | share both |
|---|---|---|---|---|---|---|---|
| cpp binaryen | 5,797 | 4,200 | 4,204 | 2,754 | 14 | 1,436 | 34% |
| cpp grpc | 262 | 140 | 200 | 139 | 0 | 61 | 30% |
| cpp libzmq | 1,097 | 714 | 705 | 373 | 1 | 331 | 47% |
| cpp sherpa-onnx | 2,369 | 1,676 | 1,711 | 1,215 | 2 | 494 | 29% |
| csharp Polly | 3,630 | 122 | 3,526 | 2,346 | 1,142 | 37 | 1% |
| dart pub | 719 | 0 | 707 | 707 | 0 | 0 | 0% |
| go gin | 0 | 0 | 0 | 0 | 0 | 0 | — |
| java jedis | 6,042 | 4,225 | 5,853 | 5,853 | 0 | 0 | 0% |
| js express | 192 | 0 | 192 | 192 | 0 | 0 | 0% |
| kotlin detekt | 4,772 | 0 | 2,489 | 498 | 1 | 1,990 | 80% |
| kotlin okhttp | 6,292 | 0 | 3,559 | 855 | 11 | 2,693 | 76% |
| php koel | 469 | 298 | 441 | 441 | 0 | 0 | 0% |
| python httpx | 986 | 0 | 906 | 906 | 0 | 0 | 0% |
| ruby postal | 136 | 0 | 135 | 77 | 58 | 0 | 0% |
| rust diesel | 1,092 | 0 | 1,090 | 1,090 | 0 | 0 | 0% |
| scala cats | 1,575 | 1,368 | 1,575 | 1,575 | 0 | 0 | 0% |
| scala http4s | 651 | 418 | 650 | 650 | 0 | 0 | 0% |
| swift Alamofire | 2,173 | 34 | 1,214 | 291 | 12 | 911 | 75% |
| swift nio | 10,132 | 239 | 5,477 | 1,005 | 85 | 4,387 | 80% |
| swift TCA | 4,198 | 179 | 3,409 | 2,693 | 1 | 715 | 21% |
| typescript nest | 2,062 | 0 | 2,029 | 2,029 | 0 | 0 | 0% |

nest with default backends (scip-typescript on): 2,063 live `instantiates`; 238 `calls` to a constructor, all
drawn by scip-typescript, 210 of them at a site that also has `instantiates -> class`.

Readers (reader B): every reader of `instantiates` by the six shapes, and a seventh the six do not catch: a
reader that takes every edge type but an excluded set (slice, `symbols`, centrality, metrics), so `instantiates`
never appears by name. Four branch on the dst's kind on purpose and handle both shapes: taint (`taint.py:3177`),
`construction._constructed_types` (`construction.py:955`), `_what_the_call_made` (`inherited_calls.py:1395`)
and `method_call_recovery` (`:184`). The others read the label alone.

## The four tests

T1 property derivability, T2 apex/peer, T3 construct vs relationship, T4 mechanism vs category.

| # | Pair | T1 | T2 | T3 | T4 | Verdict |
|---|---|---|---|---|---|---|
| 1 | `instantiates` -> type × `instantiates` -> initializer | derivable from a resolved dst through `is_initializer(kind, name, language)` (not from kind alone: C++, Python, JS, Ruby and PHP initializers are `method`); not from an unresolved one | **fires**: the label is the apex "an object creation" for INV-kahig's statement and `_constructed_types`, and the peer "what was made" beside "what ran" in `_what_the_call_made` and the two-edge shape | **fires**: by ADR-0023's definition of `calls` ("executing src invokes dst") the initializer edge's relationship is invocation; `instantiates` names the construct that caused it | **fires**: in C# the dst depends on which pass resolved the edge; across languages, on the analyzer's design | DEPRECATE the split: one written rule for the dst, the owner's to rule (below). Until then DOCUMENT, filed WI-gotoz |
| 2 | `instantiates` -> initializer × `calls` -> initializer | no | **fires**: `calls` is the apex "invokes"; `construction_calls` already turns every construction into a call of its initializer (`construction.py:29-31`) and verify-claims builds such `calls` edges in memory (`cli.py:8040-8050`) | **fires**: the construct does not decide the label either: C++ delegation and base initialization are `instantiates`, Swift, Python and Ruby delegation `calls` | **fires**: the producer decides (the syntax arm or a SCIP backend in JS/TS; where `initialize` is declared in Ruby) | DEPRECATE: the same ruling |
| 3 | object creation × HDL instance (both `instantiates`) | derivable from dst kind (`module`, `entity`) and language | no | a static elaboration-time containment, not a run-time value; under reachability ("dst's body runs because src exists") the same, and Verilog's top-module rule relies on that (`verilog.py:127-133`) | **fires** on the evidence value: VHDL instances carry `ast_new`, "a `new` expression" | KEEP the label, with a trigger: a reader that branches on `instantiates` for run-time creation (allocation, value flow) re-opens it; watcher: the reader census of the next concept audit. The evidence value and Circom's `calls` are DOCUMENT, in WI-gotoz |
| 4 | construction × factory call | derivable from dst kind where a factory is `calls` | no | C++ `make_unique` is two edges of two labels for one creation | **fires**: the registry text "Constructor or factory" folds a mechanism into the label; it is true of C++'s two make functions, Dart factory constructors and Python's PascalCase rule, false of every other language's factories | DOCUMENT: the registry text states which; in WI-gotoz |

Per value (ADR-0024): `instantiates` CANONICAL on the relationship axis, its dst unruled; `calls` CANONICAL.
`call_construct=constructor` KEEP is no longer supported by its own reason (its registry text calls it "the only
cross-language invariant for object creation"; Swift writes `function`, most producers nothing); its verdict
follows the ruling below. WI-toruz's re-evaluation trigger ("if one edge_type carries all object creation") has
not fired, because none does.

## Silent defects found (each fixture re-run by the orchestrator)

1. **The chosen initializer is lost in the walks** (WI-rapul). `initializer_hops` pools (class, initializer)
   pairs over the run, so a walk that reaches the class reaches every initializer any site chose. C++ and Swift
   fixture: `helperB`, reached only through a constructor that only the dead `other()` selects, is not listed
   dead; C# lists it.
2. **Method starvation reads the `calls` label** (WI-dogim). Kotlin `File(p)` is starved, Java `new File(p)` is
   not; the label alone flips the verdict.
3. **A JS script module whose top-level code is only a construction is no entrypoint** (WI-dohoz): the detector
   wants a `calls` edge.
4. **C# binds a construction by name to any symbol of the name** (WI-hovul): 152 Polly constructions land on a
   property (`new ExceptionPredicates()` on `PolicyBuilder.ExceptionPredicates`).
5. **Superseded stubs are counted as out-edges** (WI-kuhoz): one construction is 1 out-edge in Python, C# and
   Ruby, 2 in JS, Java and Swift, 3 in C++ and Kotlin, in the sketch's centrality input and `symbols`.
6. **C# and Dart constructor delegation draws no edge** (WI-losig).

Measured, already filed and still true: WI-nuham (test reach: `helper` called by a constructed `Svc` counts as
tested in C#, Kotlin and Swift, untested in Python, Java, C++ and JS); WI-tidot (no `instantiates` weight; the
in-degree a construction gives is 0.5 on the class in five languages, 0 on the class in C#, 1.0 on the
constructor in JS with SCIP); WI-hogon's `_COVERAGE_CALL_EDGE_TYPES` clause (a note there corrects an entry that
called it built); WI-gaduf (its literal repro passes, the mechanism persists for an inherited or absent
`initialize`); WI-lidil (unresolved stubs at 0.95); WI-kobik. WI-dabus's premise is no longer true (the C++
chosen-constructor edge is drawn).

Display: `explain Svc` shows "Instantiated by" for the class in Python and Kotlin and nothing in C#.
Confidence: a construction edge is 0.95 in Java, Python and C++, 0.85 in Kotlin and Swift, 0.70 in C#, so a
`--min-confidence` between them filters some languages and not others (by design of the resolution grades;
not filed).

## The question for the owner

What does an object-creation edge point at, and how many edges does one construction site get? INV-kahig's
2026-08-20 ruling made the label one; it did not rule the dst beyond keeping Ruby's and C#'s, and step 8
(2026-12-06, an agent decision flagged as overridable) added a second `instantiates` to the chosen initializer in
Kotlin and Swift as C++ had. The options and the review: below.

| # | shape at a construction site | edges at a site |
|---|---|---|
| (1) | `instantiates` -> the type always; the initializer chosen at the site as `calls` (INV-kahig's rejected option C; the shape scip-typescript and scip-java already draw) | 1, or 2 when one initializer is chosen |
| (2) | `instantiates` -> the type always, and a second `instantiates` -> the chosen initializer (C++, Kotlin, Swift today), with Ruby, C# and the backends brought onto it | 1, or 2 |
| (3) | one edge: the initializer when one is chosen, else the type (Ruby and C# today) | 1 |

The review (independent, against ADR-0023, ADR-0064, the spec and INV-kahig; `reports/R.md` in the
notebook folder) recommends (1):

- ADR-0023's text alone does not choose between (1) and (2). Read as "one construct, one label" it gives (2);
  read as "the relationship between src and dst" it gives (1), since the caller-to-initializer edge is the
  registry's own definition of `calls` ("executing src invokes dst"). INV-kahig's root cause, `_what_the_call_made`
  and `construction.py` ("`Runner(cmd)` IS a call") already take the relationship reading.
- INV-kahig's goal, every object creation by one `edge_type` query, holds edge for edge only under (1): today
  14,639 of the 55,175 live `instantiates` edges on the 21 trees (26.5%, 11 trees) point at an initializer, not
  at what was created.
- What the 2026-08-20 rejection of option C rested on has moved. "Edge-count inflation at every construction
  site": the second edge is drawn only where an initializer is chosen, and step 8 already pays that count in
  C++, Kotlin and Swift; inflation now separates (3) from (1) and (2), not (1) from (2). "edge_key/dedup": the key
  hashes `type:src:dst` (`ir.py:1071`), so under (1) a backend's `calls` to a constructor and the pass's edge to
  it fold into one record; under (2) they stay two records of two labels for one (caller, initializer) pair.
- (1) removes by construction: the missing "Instantiated by" in C#, the scip/syntax pair of labels, Ruby's
  inherited-`initialize` `calls`, the stale taint text, and the recovery linker's C# blind spot (WI-rupot).
  Every option leaves WI-rapul, WI-dogim, WI-dohoz, WI-hovul, WI-kuhoz, WI-nuham where no chooser runs, and
  WI-tidot's weight to their own fixes.
- Cost of (1): 14,639 edges relabelled on these trees (their edge ids and keys move; no node id or stable_id
  moves); a minor schema bump; five producer sites; `_constructions`' pairing and `_what_the_call_made` change
  first; the initializer half of the 2026-12-07 Kotlin/Swift re-type is reversed.
- What would change it: the owner taking the "construct" reading (then (2), plus a merge rule that relabels a
  backend's `calls` by joining on the site, and a count, not yet taken, of how many of those are delegations);
  an A/B showing a `calls`-only reader or Kotlin builder-chain receiver typing made worse; the owner holding
  INV-kahig's Ruby clause closed.

The agent's recommendation: (1). It is the reading the record already uses where it explains itself, it makes
the label a relationship again in every language, and the backends already emit it. Ruling it reopens two
things the owner closed on 2026-08-20, the rejection of option C and the Ruby dst clause, so it is the owner's.
The six defects above do not wait for the ruling; WI-gotoz (the written record) does.

## Adjacent, swept

- What an initializer is: `is_initializer` decides by kind in 12 languages, by name in 5, by owner name in C++;
  `jvm_merge_key` applies a second, name-based rule (WI-kazur).
- The `calls` / `instantiates` boundary: no single rule (pair 2).
- Meta on a construction edge: `call_construct=constructor` is neither on every construction nor only on them;
  no key marks the chosen-initializer edge (its only marker is the shared `(src, line)` with a type edge);
  the shared pass writes the constructed type as the initializer edge's second `derived_from` entry, with no
  reader found.

## Not checked

- scip-java and scip-python construction edges on a corpus; Objective-C `alloc`/`init`; Python `__new__`; Lua,
  Perl, Elixir structs, Clojure records, Groovy beyond fixtures.
- Python's PascalCase construction rule on a corpus (the rule measured and rejected for Kotlin and Swift).
- Corpus effect of defects 1, 2, 3 and of WI-hogon's clause; how many dead-code answers each moves.
- Readers of `derived_from`.
