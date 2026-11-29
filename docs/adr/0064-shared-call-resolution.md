<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ADR-0064: Shared call resolution: analyzers report, one pass decides; unresolved beats a guess

- Status: Proposed
- Date: 2026-11-25
- Supersedes (once accepted and built): ADR-0007 §"Decision" (per-analyzer path hints). Narrows ADR-0037 ruling 3. Extends ADR-0029. Completes what ADR-0006 withdrew on 2026-11-24.
- Rulings 1 to 8 below are the owner's, given in session on 2026-11-24 and quoted where words exist. The document as a whole, and the three decisions of §"Open for the owner", await acceptance. §"The four pieces" is built for C#, JavaScript / TypeScript and Rust (the pilot) and for Java, Kotlin and PHP (batch 5a); the two sections "What ... built and measured" say how each came out, and "Overloads by the number of arguments written" what was added after them.

## Context

### One question, answered about seventy times

Which declaration does this call reach? Each analyzer answers it for itself: about 72 analyzer files emit call edges, about 80 keep their own name tables, 16 construct one of the shared resolvers, 21 track variable types (text search, 2026-11-24). ADR-0006 gave each analyzer its own variable-type table; ADR-0007 gave each its own import map, passed to a shared lookup as a path hint. ADR-0029 took the other road for one sub-problem: analyzers stopped walking class hierarchies and one linker does it.

Three measurements, each made before this ADR was written, say what the per-analyzer road produced.

### Measurement 1: the fixture (PR #2394)

One program in 17 languages, a decoy for every callee, in two layouts (`test_call_resolution_matrix.py`; the tables are pinned there with the `resolved_by` mark behind every cell).

- Every class in one file: 28 of 170 cells bind a declaration the analyzer had no reason to prefer (the answer changes when two declarations swap places, or a call nothing in the repository answers is bound anyway).
- One class per file: 12. All twelve are in the imported-function and qualified-call columns. C#, Groovy and Objective-C make every one-file guess through a same-file name table; across files those calls are unresolved, and Objective-C resolves no method call across files at all.
- The call through a qualifier (`util.helper()`, `util::helper()`, `util.Util.helper()`) is right in 4 languages, a guess by file order in 4, unresolved in 4, has no edge in 1.
- With a third same-named candidate 19 cells move, all to unresolved or to no edge.

### Measurement 2: the census (51 repositories; 50 maps at dev b26c7dcf7, zstd at 66038a57a; `resolved_by` on every resolved call-family edge)

Resolved `calls` edges: 250,319. By what scoped the choice of the target (audit-findings 0030 defines the values):

| mark | edges | share |
|---|---|---|
| `name` (looked up among every declaration of the repository) | 73,243 | 29% |
| `receiver_type` | 71,244 | 28% |
| `own_type` | 24,873 | 10% |
| `same_file` | 20,733 | 8% |
| `qualified` | 14,995 | 6% |
| `import` | 13,604 | 5% |
| `same_module` | 12,241 | 5% |
| `lexical_scope` | 10,488 | 4% |
| `key_match` | 6,737 | 3% |
| `class_hint` | 2,036 | 1% |

The ten rows sum to 250,194; the other 125 are collapsed edges whose call sites disagreed. Resolved `instantiates` edges: 21,004, of which 17,636 are `name`. Share of a language's resolved calls marked `name`: C 100%, cuda 100%, php 69%, javascript 48%, rust 48%, typescript 42%, swift 33%, cpp 30%, go 13%, kotlin 9%, python 1%, java 0%.

### Measurement 3: the sample (ruling 4's "count, sample, then decide")

424 resolved `calls` edges drawn at random from the census maps, per language (C++, C, JavaScript, TypeScript, Swift, Rust, Go, Kotlin) and per mark, split by whether more than one declaring scope holds a same-named symbol. Eight judges, one per language, read the source and were told nothing about how the pairs were made: not the mark, not the candidate count, not that an analyzer produced them. Verdicts: the call invokes the target (`right`), invokes something else (`wrong`), cannot be told because the receiver is untyped (`plausible`), or there is no such call on the line (`no_call`). Files: `~/hypergumbo_lab_notebook/sample_11252026/` (`results.md`, the packets, the key, every judgment with its evidence).

| what scoped the choice | judged | right | wrong | no call / plausible | wrong of judged |
|---|---|---|---|---|---|
| `name`, more than one candidate in the repository | 120 | 56 | 57 | 7 | 48% |
| `name`, one candidate | 96 | 81 | 10 | 5 | 10% |
| `receiver_type`, the owner's name shared by several types | 36 | 19 | 17 | 0 | 47% |
| `receiver_type`, one such owner | 35 | 33 | 2 | 0 | 6% |
| `same_file` | 41 | 27 | 14 | 0 | 34% |
| `class_hint` | 15 | 9 | 6 | 0 | 40% |
| `qualified` | 17 | 12 | 4 | 1 | 24% |
| `own_type` | 24 | 24 | 0 | 0 | 0% |
| `import` | 20 | 20 | 0 | 0 | 0% |
| `lexical_scope` | 9 | 9 | 0 | 0 | 0% |
| `same_module` | 6 | 5 | 0 | 1 | 0% |

What the 110 wrong edges of these rows are wrong about, by the judges' own classification: 68 reach another declaration of the same repository (another type's method, another file's or package's function), 14 another overload of the right type (13 of them Swift), 27 something outside the repository (the standard library, a dependency, a built-in), 1 a target no call can invoke. Of the 10 wrong `name` edges with a single candidate, 9 are calls to something outside the repository whose name an in-repository declaration happens to share.

Read with these limits. Each (language, mark) cell holds 1 to 15 edges: the table separates "almost never wrong" from "wrong about half the time" and does not support a percentage to the digit. Eight languages, 51 repositories, one judge per language; two `wrong` verdicts were re-read against the source by the author and held. `key_match` is left out of the table: a protocol link (a `fetch` to a route) is not a language binding and the question does not fit it; the three JavaScript-to-Solidity links in the sample, bound by method name, were all wrong (WI-kabin).

### What the three say together

1. Where the analyzer used evidence the language itself uses (the enclosing type, an import, a lexical scope, the package), no sampled edge was wrong.
2. A name looked up among everything is wrong about half the time when the name has a second holder, and that is 19,823 edges in the eight sampled languages.
3. A receiver whose type is known is still bound wrongly about half the time when another type has the same NAME: the type was established and then looked up as a bare string.
4. A same-file table is not a scope: a third of its edges are wrong whether or not the file holds a second candidate.
5. A name with a single holder is wrong one time in ten, and nine of those ten wrongs are calls that leave the repository.

## Decision

### Rulings (owner, 2026-11-24, in session)

1. **One shared call-resolution pass.** "Build a shared pass: yes."
2. **Imports: each analyzer hands the shared pass a table of what its imports bind; the shared pass owns the lookup** ("let's go with C"). The per-analyzer path hint of ADR-0007 is replaced by this when a language adopts the pass.
3. **Unresolved beats a guess.** It replaces ADR-0006's "false positives (extra edges) are preferable to false negatives (missing edges)", which ADR-0006 withdrew on 2026-11-24 with the measurement that refuted it. When the pass cannot tell candidates apart, the call is unresolved and the candidates are kept.
4. **A name-only match keeps its number for now: first mark how every edge was resolved, count, sample, then decide.** The mark (PR #2389), the count and the sample are §Context. The decision is §"Open for the owner", O1.
5. **Variable types are scoped to the function that binds them.** Built (PR #2385, ten languages; ADR-0006 §"Scope Handling").
6. **Order.** Steps 1 to 4 agreed: variable types; measurement with no behaviour change; this ADR; the shared pieces with a pilot. Step 5 replanned as batches by mechanism (below).
7. **Declared names for Groovy, Scala, C++ and Swift need no stable-id bump** (owner, 2026-11-26: "proceed with 5d without a bump"). They had been planned inside the next bump, as a batch 5c, on the belief that `qualified_name` is an input of the stable id. It is not, in any of the five analyzers: the hash takes `name` and a scope chain computed apart (measured per analyzer before batch 5d was designed). So batch 5d fills `qualified_name`, leaves `name` as it is, and proves that no id and no stable id moves. The bump items already waiting each still need their own ruling. In-place fixes for the guessing languages before their batch: "cheap ones only". No 11.0.0 before step 4.
8. **Test budget.** The full repository set (51 trees, about 20 minutes an arm) is run once before the first behaviour change (done: the census above is that run) and once after the last rollout PR. Every PR in between gets a pared set of about five minutes, one arm: the after-maps of one PR are the before-maps of the next.

### The mark (built, PR #2389 and #2393)

`Edge.resolved_by` names what scoped the choice of a call-family edge's in-repository target (a `meta` key until open question 2 was ruled; the JSON form still writes it inside `meta`). Its vocabulary, its rule ("name what scoped the search, not a check made on its result") and what it must not carry (a grade, a candidate count, locality, the call construct) are in `hypergumbo_core/resolved_by.py` and audit-findings 0030, and are adopted here. A call-family edge carries it if and only if it is resolved. The "only if" is by construction (finalize removes it from an edge that leaves the repository); the "if" is checked statically at creation sites and measured by census, and has no run-time gate yet (WI-pitok).

### The four pieces (to build; the contract the pilot refines)

Analyzers stop deciding and start reporting. For a call it cannot bind from its own syntax, an analyzer emits the call with facts; shared code turns facts into an edge or a refusal. This is ADR-0029's pattern widened from "walk the class hierarchy" to "type the receiver, resolve the name, find the method".

- **(a) Declaration index, shared.** Every symbol findable by its full declared name, by (file, name) and by owner (a type's methods, through the hierarchy `inherited_calls` already walks). One rule, in the one place it lives: a lookup returns one declaration, or none with the candidates kept. A per-language hook says when several declarations are one (a trait method and its implementations, `#[cfg]` alternatives, Go build-constraint variants).
- **(b) Import table, per file.** The analyzer fills local name to (module, name), with the kind (named, namespace, wildcard, aliased); `import_scope.py` is adopted for it (WI-tihup). Module to declarations is supplied by declared name for namespace and package languages and by path for path languages.
- **(c) Call facts, per call site, on the unresolved edge** (as ADR-0029's hints are today): the callee's name; the qualifier as written; the receiver's origin (constructed as T, annotated T, parameter of type T, result of calling F, field of the enclosing type, a chain rooted at one of those, unknown); the enclosing function and type.
- **(d) The resolver pass, a shared linker.** Types the receiver from its origin; resolves a type or function name through the file's import table to a DECLARATION, not to a string; finds the method on that type through the hierarchy; refuses ties; stamps `resolved_by`.

What the measurements require of these pieces, beyond the sketch: a type is identified by its declaration (finding 3: a bare type name is not an identity); evidence is read in the language's own order, qualifier and import before any repository-wide name (the shared lookup today answers on an exact key before it reads the import hint, WI-kanak, so the mark itself can differ by file order); a file's table of names is a lookup aid and never the reason for a bind (finding 4).

### Rollout (owner: "plan carefully how to reduce the number of PRs and economize on CI and local test time")

- **Step 4, the pilot: one language per family on one branch.** Rust (paths, traits), C# (declared names), JavaScript and TypeScript (paths, a module linker). The shared layer is what those three need in common: nothing enters it that fewer than two of them use, and nothing is written in two adapters that could be written once.
- **Step 5, batches**, one PR each, one commit per language: 5a java, kotlin, php; 5b python, ruby, go, lua, perl; 5d groovy, scala, cpp, swift, objc (a batch 5c, the stable-id bump, was planned before it and is not needed: ruling 7); 5e lang-common; 5f lang-extended1 (5e and 5f move only the analyzers the probe lists show guessing: WI-bujih, WI-giroz); 5g C, CUDA and GLSL, which no batch of the plan held (its section says why). The full set was run at the end against the start; what it found that no pared pass had, and what was fixed for it, is §"The full set at the end".
- **Gates for every rollout PR.** Its languages' rows of the fixture in both layouts, cells and marks; the pared before/after on real repositories; a scoreboard in the PR description (the matrix, edges by mark, net lines per analyzer). A language's commit deletes what the pass replaced: a language that only adds is a duplication. A language that is not green is pulled from the batch. A rollout PR that needs a change in the shared core stops: that is a decision of its own (batch 5a needed seven; its section says what the rule became).
- **Folding the older spellings** of "how was the target chosen" (audit 0030: receiver-flavoured `evidence_type` values, `resolution_quality`, the outcome half of `receiver`) happens per language in its batch (WI-gilip), under O3 below. Until then they are pinned shrink-only. Seven of the fifteen evidence types are folded (O3's bullets).

## What the pilot built and measured (step 4; rust, csharp, javascript/typescript)

Maps of 14 repositories before (dev 0d3c12ff4) and after (the pilot branch at e948d2ae3); every sample is of edges read in the source, drawn with one seed. The full scoreboard, with who read which sample, is in the pilot's pull request.

**The four pieces, as built.**
- **(b) the import table** is `ImportScope`, handed over per file (`AnalysisResult.import_scopes` to `LinkerContext.import_scopes`). It says which kind of module it holds: a NAMESPACE (C#: declarations are found by their qualified names; the table is the usings in scope in the file, global and MSBuild ones included) or a FILE (JavaScript, TypeScript, Rust: declarations are the ones in that file). It also records what a file passes on without declaring (`export ... from`; a Rust `pub use` is the file's own binding).
- **(a) the lookup** is `type_visibility`: which declarations a written name can mean from the caller's place, by the declared-name rule or the file rule; `declaring_files` follows a name through files that only re-export it. It holds no index of its own: the caller supplies candidates. A type is identified by its declaration and, where the language overloads types on it, by arity (`meta.type_arity`).
- **(c) the call facts** ride on the unresolved edge: `receiver_type_hint` (type arguments kept), `qualifier`, `enclosing_class`, `super_receiver`, `inherited_field_receiver`, `stdlib_member_name`. The receiver's ORIGIN, as sketched above, was not needed: analyzers reduce it to a type as written.
- **(d) the resolver is not one new linker.** `inherited_calls` already was the one place for "a method on a type" (ADR-0029); it now asks the lookup which type a name means, binds a function called by its imported name, and reads the new facts. `receiver_type_dispatch` (extension methods) and `method_call_recovery` are unchanged in what they do. One linker is new, and last: `single_holder_name`.

**The name step, and why the adapters could not simply delete name lookups.** The first JavaScript / TypeScript and Rust adapters deleted every bind by name, as the rollout rule "a language's commit deletes what the pass replaced" was first read. Resolved calls fell from 22,688 to 11,092 and from 11,561 to 4,768, and of 15 lost edges sampled in each language 13 and 10 were right. In 10,652 of the 11,805 lost JavaScript / TypeScript calls the name had exactly one holder. C# had hidden this: a typed language gives most receivers a type. So option (a) of O1 was built to be measured: a call nothing else resolved is bound to the ONE method (a call on a receiver) or function (a bare call) of its name, marked `name`, at 0.7; several holders, unresolved. It refuses on any fact that points elsewhere (a receiver type, an enclosing type, a qualifier that is not a binding to the repository, a bare name the imports do not bind, a stated module, a name the language's library defines). Three findings shaped it:
- It needs the analyzer's screen of library names. Without JavaScript's list (`push`, `then`, `forEach`), about 15 of 20 newly bound calls were wrong; C#, which has no such list, had 5 wrong of 15. The step therefore runs only for a file whose table says its analyzer screens (`ImportScope.library_names_screened`): JavaScript / TypeScript and Rust do, C# does not.
- Measured with the screen: JavaScript / TypeScript, 7,757 binds restored to their earlier target, 14 right of 15 read; 78 with no earlier bind of that name, 14 of 15. Rust, 1,549 restored, 13 of 15; 14 with no earlier bind, 5 right of 14 (standard-library names its list does not hold).
- A stub the import step already answered must not reach it (one edge per caller and target leaves a second call's stub open).

**Result on the 14 repositories, resolved `calls` before and after:** C# 5,572 and 7,621; JavaScript / TypeScript 23,102 and 23,401; Rust 11,561 and 9,533. By mark: in C# `name` 1,810 to 0 and `same_file` 100 to 0, `qualified` 957 to 3,429, `receiver_type` 973 to 1,748; in JavaScript / TypeScript `name` 14,581 to 7,835, `import` 52 to 3,964, `receiver_type` 788 to 2,024; in Rust `name` 5,616 to 2,512, `import` 229 to 1,850, `same_file` 961 to 314. Calls resolved before and unresolved now: 214, 659 and 2,409; in the samples of 15 of them, 6 (plus 2 of the right type and the wrong overload), 5 and 4 were right before. Of the edges newly resolved or retargeted that were sampled, none was wrong in C# (the right type with the wrong overload: 9 of 30, then 2 of 15) or in the second JavaScript / TypeScript and Rust rounds (15 of 15 each).

**What the rollout rules become.**
- "A language's commit deletes what the pass replaced" stands for binds on several holders, same-file tables and nearness. A bind on a name with one holder is not deleted: it moves to the name step, and the analyzer hands over its screen of library names with it. An analyzer without a screen keeps no name bind (C#).
- The hand sample of what MOVED, lost and gained, is a gate. The fixture went fully right for every adapter while the first two were losing mostly right edges; and the first measurement of the name step looked at what was lost and missed that it was newly binding builtins.
- One adapter needed several rounds (C# four, the others two), each sent back by its own sample. Budget a batch accordingly.
- "Nothing enters the shared layer that fewer than two of the three use" kept out, each filed with its count: overload selection; a base class written with type arguments; partial-type ancestors (two wrong edges remain on Dapper); a qualifier that is a member named like its type.

## What batch 5a built and measured (step 5a; java, kotlin, php)

Maps of 7 repositories (jedis, spring-petclinic, commons-compress; okhttp, detekt-core; koel, grpc's PHP) before (dev 619ebe7ac) and after (the batch branch at e566c8ded). Samples are drawn with one seed from what MOVED and were read in the source by a judge who was given call and target only, shuffled, and not told which side of the comparison a pair came from; each adapter's own reading of its own samples is in the batch's pull request.

**The adapters.** Each analyzer now binds a call itself only on the enclosing type's own member found by position, and reports every other call with facts; each hands over one table per file. Java and PHP report `new T()` as an unresolved `instantiates` stub; Kotlin, where a construction is a bare call, reports a bare stub. Run-wide name tables, same-file tables and the name lookups that read them are deleted in all three.

**The name step** is on for Kotlin (a screen of 353 standard-library member names, from the library's reference) and off for Java (a typed language; the name bound no call there before) and for PHP. PHP was measured with it on: of 15 calls it bound that nothing bound before, 2 were right, and of 15 it bound to the target the old lookup had chosen, 9. The wrong ones are calls on a value a framework call returned (`$table->foreign(..)->references(..)->on('users')` on the repository's one `on`). No list of a language's own names holds a framework's, and no stub fact says that a receiver is a call result.

**What the shared layer lacked, found by the adapters and built in the batch** (each with a test that fails without it):
- Packages that do not nest. The scope walk read every prefix of the caller's qualified name as an enclosing scope, which is C#'s rule. In Java, Kotlin and PHP a parent package is no scope: a bare `Builder` written in `jedis.search` was bound to `jedis.Builder`, which the file does not import. The table now names the file's package (`ImportScope.own_namespace`) and the walk ends there; a call at the top of a file, whose caller has no qualified name, is in that package; a name written with an owner may be a full name; PHP keeps its one exception, a bare function call falling back to the global namespace (`global_functions_visible`). A PHP name with a leading backslash is rooted.
- The caller itself is the innermost scope, and a caller that is a type starts the hierarchy walk at itself: a call in a class body (a Kotlin property initialiser) sees the class's nested types and inherited members.
- Nested types. Java and Kotlin name a nested type `Outer.Inner`; the lookups asked the index for the last name and found none. Types are now offered by the last segment of their name.
- A bare call may name a member the file imports (Java `import static`, a Kotlin object's or companion's member), not only a function or a type. The Kotlin analyzer's own bind of such a call was removed for it.
- Several files declaring one qualified function name: the caller's own file's declaration is the one bound.
- `method_call_recovery` leaves a stub an earlier linker answered (it added a second edge, to a class the caller constructs, beside the right one).
- The name step never binds a bare call in a language of declared names, and counts a function declared on a receiver (a Kotlin extension) as a holder for a call on a receiver.

**Result on the 7 repositories, resolved `calls` before and after:** Java 45,072 and 46,191; Kotlin 11,660 and 19,031; PHP 2,017 and 3,158. Resolved constructions: Java 5,019 and 6,487, PHP 420 and 448 (and 3,453 and 350 construction sites now stay as unresolved stubs, where before a name bound them or nothing was emitted). By mark: in Java, constructions `name` 4,958 to 0, calls `import` 0 to 450; in Kotlin `name` 1,194 to 1,301 (now the name step's), `same_file` 496 to 0, `same_module` 0 to 1,677, `receiver_type` 5,721 to 7,365, `class_hint` 530 to 2,318; in PHP `name` 1,405 to 0, `same_file` 39 to 0, `receiver_type` 0 to 1,018, `qualified` 20 to 797, `import` 0 to 437.

**What moved, as judged** (15 call sites per row unless a count is given):

| | Java | Kotlin | PHP |
|---|---|---|---|
| resolved before, unresolved now (all) | 142 | 81 | 379 |
| ... of 15: right before | 4 | 9 | 8 |
| different target (all) | 394 | 887 | 104 |
| ... of 15: wrong before, right now | 15 | 9 | 15 |
| ... of 15: right before, wrong now | 0 | 3 | 0 |
| unresolved before, resolved now (all) | 1,261 | 7,452 | 1,519 |
| ... of 15: right | 15 | 13 | 15 |

Further samples: Java binds through a static import, 8 right of 10 (2 the wrong overload); Java constructions retargeted, 10 of 10 wrong before and right now, and 10 of 10 new ones right; Kotlin name-step binds on calls nothing resolved before, 14 right of 15; Kotlin `class_hint` binds on such calls, 14 of 15; PHP new constructions, 9 right of 10, and 5 of 5 lost ones wrong before. In Kotlin's "different target" row 2 more were wrong both times and 1 cannot be decided from the source (an `expect` object with two `actual`s).

**The languages already moved did not move:** six C# repositories, two Rust and one TypeScript are edge-for-edge identical to dev; on knex two recovery edges keep their caller and target and change line.

**What is lost and why** (each filed with its count; also filed: an unresolved `instantiates` stub carries the 0.95 of a resolved `new`, where an unresolved call carries 0.50):
- Overloads. The three Kotlin edges that went from right to wrong, 2 of the wrong new ones and both wrong static-import binds are one cause: the method index keeps the last overload of a name. 255 Kotlin edges changed overload in the batch. The argument count decides five of the six cases read. The Java analyzer now selects among a class's own overloads by argument count (352 edges retargeted; 15 of 15 sampled wrong before and right now), which the shared layer does not do: that selection belongs in the shared layer, as a stub fact, before the next batch.
- Stubs of one name from one caller collapse to one before any linker runs, and the second call's facts are dropped (432 Kotlin stubs; 5 of the 9 right Kotlin losses).
- A receiver typed by a callee's return type (2 of the 4 right Java losses, 3 of the 8 right PHP ones), a member type inherited from a base class (the other 2 Java ones), a Kotlin function beside a class of its name (2 Kotlin ones), PHP traits (18 typed calls; 93 of the 379 lost PHP targets are trait methods), and in PHP the untyped receivers the name step is off for (294).
- One qualified name declared in two files in a language without partial types is bound to the first by path: 168 binds on grpc's generated PHP copies, 1 of 6 judged on the wrong copy.

**What the rollout rules become.**
- "A rollout PR that needs a change in the shared core stops" was written to keep one language's needs out of the shared layer. This batch needed the seven changes above, and every one is a rule of the languages moved (three of them share the package rule). What stands: an adapter does not edit the shared core, it reports; each shared change is a commit of its own with a test that fails without it; and the languages already moved are measured again, edge for edge, in the same batch.
- The sample of what moved is read by a judge who does not know which side a pair came from. Each adapter also samples itself, before the shared changes its report asks for: Java's own reading of its lost edges was 13 right of 15, and after the shared changes the judge's was 4 of 15.
- Budget one round per adapter plus one round of shared changes. No adapter of this batch was sent back; the second round was the shared layer's.

## Overloads by the number of arguments written (after batch 5a; java, kotlin, csharp)

Batch 5a's judge found the linkers binding a typed call to the LAST overload of a name on the receiver's type, whatever the call wrote (`server.takeRequest()` on `takeRequest(timeout, unit)`). The choice by arity already existed for C++, Elixir and Nim (`overload_arity`: the declared home of a callable's parameters is `Symbol.meta["parameters"]`, ADR-0058); no Java, Kotlin or C# callable wrote the key and no linker asked.

**Built.** The three analyzers write `meta["parameters"]` for every method, constructor and function, read from the declaration node (a default, a variadic parameter, a C# extension's `this` parameter as the receiver; a Kotlin override's defaults are the overridden declaration's and are written as not known), and every call stub says how many arguments it writes (`argument_count`, schema 0.22.3). Wherever an overload is chosen (the inherited-calls linker per type, the bare-call lookup, the extension linker, the recovery linker, each analyzer's bind of the enclosing type's own member) the candidates are the overloads that can take that count, and of those the ones that need the least help: every parameter given an argument, before a default is substituted, before a variadic parameter takes the rest (`overload_arity.best_by_arity`; the order Java, C# and Kotlin share). A type none of whose overloads take the count holds no candidate and the walk goes on to its ancestors. Among candidates that fit equally well, the one the call is written in is left out when another remains (an overload delegating to its sibling). The types of the arguments are not read.

**Measured** on the 11 Java, Kotlin and C# repositories of the pilot and batch 5a, against dev after batch 5a. Resolved calls: Java 46,191 to 46,665, Kotlin 19,031 to 19,078, C# 7,621 to 7,831. Call sites whose target changed: Java 5,419, Kotlin 705, C# 1,706. A judge who did not know which side a pair came from read 15 of them per language: wrong before and right now 11, 13 and 7; wrong both times 4, 1 and 8; right before and wrong now 0, 1 and 0. Of 15 calls per language that were resolved before and are not now, 14, 15 and 14 were wrong before. Symbols are identical but for the new key, and PHP, Rust and JavaScript / TypeScript did not move. The samples were drawn before two late fixes (the delegating overload, the recovery linker); what those changed was counted and partly read: 77 more own-member binds (11 right of 12 read), and 16 of the 18 wrong recovery binds gone.

**What is still wrong and why.** The wrong-both-times edges, and most wrong new ones (of 15 newly resolved per language 9, 8 and 6 were right, read before the recovery linker's fix below, which removed six of Kotlin's seven wrong ones), need what was not built: the arguments' types (`String` against `byte[]`, a lambda's shape), a call's explicit type arguments (`Policy.Timeout<T>(..)` is the generic overload), and the overloads of a library supertype (`InputStream.read(byte[])` is the callee where the repository declares only `read(byte[], int, int)`). Kotlin's one right-to-wrong edge is a two-parameter overload taking a trailing lambda "exactly" by count where the right one substitutes a default. The recovery linker, once it chose by count, added second edges for other receivers' calls of the same name (18 wrong of 19 read); it now leaves a stub alone when the caller already reaches an overload of that name on the hinted class.

## What batch 5b built and measured (step 5b; perl, ruby, lua, go; python follows on its own)

Maps of 11 repositories (git's Perl, postgresql's test tree, openssl's util; postal, two of mastodon's trees; kong, pandoc's Lua engine; caddy, logrus, pgx) before (dev ed0583978) and after (the batch branch at 5b5d0304b). Samples are drawn with one seed from what MOVED and were read in the source by a judge given call and target only, shuffled, not told which side a pair came from.

**The five languages of the batch are not one family.** The plan grouped them as "path-based imports". An inventory of each analyzer, made before any design, says otherwise: a Go import names a DIRECTORY, a Lua `require` a file, and Ruby and Perl bind nothing by `require` / `use` at all: Ruby finds a constant through the enclosing modules (C#'s rule), Perl a sub in its package, where packages do not nest (Java's rule). So two adapters hand over a table of namespaces and two a table of files, and Python (a table of files) is its own pull request: its first round lost 176 resolved calls on this repository's own map, 15 of 15 read right before, because scripts reach `scripts/lib` through a `sys.path.insert` the exact module lookup did not read; the gates of this repository read those edges.

**The adapters.** Each analyzer binds a call itself only on what the language's own rule gives it in hand, and reports the rest with facts:
- Perl: a call that writes its package in full (`Pkg::f()`, `Pkg->m()`, a value typed by `Pkg->new` or `$self`), by the exact key; `use M qw(f)` and M's `@EXPORT` fill the table, and the shared lookup binds a bare call through it or to the caller's own package. Perl symbols now record `qualified_name` (the value their stable id already hashed: no id moved).
- Ruby: a send to `self` whose method the enclosing class declares in the same file, and `Const.m` / `Const.new` after Ruby's constant lookup; everything else goes to the hierarchy walk with `enclosing_class`, `qualifier` or `receiver_type_hint`. The table is empty: `require` binds no name.
- Lua: a local function in scope (a scope binder, the manual's section 3.5), a field of what a required file RETURNS, `self:f()` on the enclosing table, a local built with `R.new()` / `setmetatable`. The caller of a call is found by position, where it was found by name (83 call sites had the wrong caller).
- Go: `pkg.F()` and a typed receiver go out with `qualifier` and `receiver_type_hint`, and the table binds each import to its directory, found exactly from the root `go.mod`; a path outside the module is a library and is not recorded (before, the import path's last component was matched against directory names, with no test of in or out of the module).
Deleted in all four: the run-wide name lookup, last-wins and first-candidate tables, directory-suffix matching. `go.py` lost 525 lines net; `perl.py`, `ruby.py` and `lua.py` grew by 159, 30 and 274 (export and import readers, a screen, a scope binder).

**The name step** is on for Lua and off for the other three. Lua bound 3,282 of its 3,627 calls by name alone; its adapter brings a screen of the standard library, LuaJIT and OpenResty names, and with the step on 411 binds remain, all calls on a receiver: of 15 read, 12 right, 2 wrong (methods of a heap library's and the Postgres client's objects), 1 not decidable from the source. Ruby was measured with it on (513 binds; 7 right of 15, the wrong ones a Rails model's columns and associations bound to the one class with a method of that name) and Go (457; 12 right of 15, the wrong ones standard-library methods its screen of interface names does not hold); for Perl it does nothing (subs are functions; the step binds methods). The Ruby and Lua screens were written without the documentation at hand and are not checked against it.

**What the shared layer lacked, built in the batch** (each with a test that fails without it):
- A module that is a directory. In a table of files a module written with a trailing slash means the files directly in it, and the caller's own directory is a scope after its file (`ImportScope.own_namespace`; `type_visibility.module_keys`). Go's package.
- A method declared outside its type's file belongs to the type its declared name says, in its directory when two packages share that name. The method index gave it to the first type of that short name in the run: on caddy, `reverseproxy.Handler`'s methods in sibling files went to another package's `Handler` (16 typed calls open, 2 bound to an interface method of a third type; 4 wrong `dispatches_to` edges gone, 3 right ones new).
- An analyzer that hands over a table is a declared input of the inherited-calls linker (Perl and Lua were not), derived by a test from who builds an `ImportScope`.
And one thing NOT handed over: Lua's table binds no name. With its require bindings in it, the import step bound 2 calls to local functions a module does not export, and the name step, finding that a module does not declare a name, bound the one function of that name anywhere: 9 wrong of 10 read. The Lua analyzer resolves a require on what the file returns, which the linkers do not model.

**Result on the 11 repositories, resolved `calls` before and after:** Go 9,352 and 10,531; Lua 3,627 and 3,655; Perl 2,898 and 2,859; Ruby 1,964 and 2,008. By mark: Go `name` 1,425 to 0, `import` 1,081 to 1,687, `receiver_type` 4,256 to 6,264; Lua `name` 3,282 to 411, `lexical_scope` 0 to 1,800, `import` 0 to 1,229; Perl `name` 731 to 0, `same_module` 0 to 507, `import` 0 to 201; Ruby `name` 362 to 0, `own_type` 1,394 to 1,810.

**What moved, as judged** (15 call sites per row unless fewer exist):

| | Perl | Ruby | Lua | Go |
|---|---|---|---|---|
| resolved before, not now (all) | 67 | 100 | 1,073 | 524 |
| ... of 15: right before | 8 | 0 | 1 | 5 of 13 |
| different target (all) | 26 | 0 | 329 | 371 |
| ... of 15: wrong before, right now | 15 | | 13 | 15 |
| ... of 15: wrong both times, or not decidable now | 0 | 0 | 2 | 0 |
| not resolved before, resolved now (all) | 28 | 144 | 1,101 | 1,703 |
| ... of 15: right | 15 | 15 | 15 | 15 |

No sampled edge went from right to wrong. Lua's counts include the 83 call sites whose caller moved. The Go and Ruby totals are as corrected in batch 5e: the lister first used counted a call that only changed target, on a line holding two calls, as one edge lost and one gained (80 Go sites; 2 of Go's 15 sampled losses were such retargets, both wrong before, and Ruby's one "different target" was two different calls on one line). Every judged verdict stands.

**Nothing else moved.** Ten repositories of languages outside the batch (knex, hocuspocus, mini-redis, jedis, detekt-core, Dapper, koel, and three Python trees) are identical in every edge and every symbol. In the four languages no declared symbol changed but for Perl's new `qualified_name`; edges other than calls are identical except the seven `dispatches_to` edges on caddy named above.

**What is lost and why** (each filed with its count):
- Perl: the indirect-object call `throw Error::Simple(..)`, which the grammar reads as a bare call (7 of the 8 right losses; 19 edges); Perl methods are invisible to the linkers (subs are functions, `use parent` / `@ISA` are not read, there is no walker: 96 `SUPER` and own-class stubs stay open).
- Go: receivers the analyzer does not type: range variables, the result of an interface method, a two-value return (the 5 right losses); a type of a package the caller does not import cannot be named in a hint (27); a directory mixes a package, its `_test` package and its test files (8 calls tied on pgx).
- Lua: a table is no type symbol and has no walker (232 stubs with a type or an own table stay open); a field assigned a function (`M.f = function`) and `function a.b.c()` make no symbol; globals have no form in the table.
- Ruby: a send to `self` that is an `attr_reader` finds no field step in the walk (53 stubs); 84 of postal's 283 files declare no symbol and emit nothing.
- The name step's fall-through for a module qualifier whose module lacks the name (built for Rust's inline modules) is the rule that misbound Lua; Go reports the same shape unmeasured. It makes no bind on the five repositories of the earlier batches checked.

**What the rollout rules become.**
- Inventory first. One reader per analyzer, facts with `file:line` and no proposals, before the design: it is what showed that the batch's premise was wrong for two of its five languages, and each adapter's brief was written from it.
- "Delete what the pass replaced" needs the measurement of what it replaced. I briefed Python to delete its unique-suffix module match as a guess; on this repository that removed right edges only. A rule the language itself states in the file (a `sys.path.insert`) is evidence to read, not a guess to delete.
- A list of library names that nothing reads is not kept (Ruby's Rails names), and a list written from memory is said to be so.
- A language that is not green is pulled and does not hold the batch: Python.

## What the Python adapter built and measured (step 5b, second part)

Python left batch 5b after its first round (above) and came back with the cause fixed. Maps of three repositories (flask-restful, httpx, poetry) and of this repository, before (dev a73a748a4, which is batch 5b merged) and after (the branch at 19d0aa81e).

**The adapter.** Python bound no call by a name looked up among everything; what it had instead was a module found by a dotted-suffix match when the exact key failed, and a base class found by its short name when one existed in the run, else the first by id. Both are gone. An import names one file of the tree or none (`_ModuleFiles`): Python takes a module from the first entry of `sys.path` that holds it, and the analyzer models the entries it can know: the directory the importer's own run puts first (a script's directory; pytest's base directory for a test file), pytest's configured `pythonpath`, the source roots, and the directories the file's OWN module-level code adds with `sys.path.insert` / `append`, where the argument is a static path expression (`Path(__file__).resolve().parent / "lib"`, a module-level constant, `os.path.join(os.path.dirname(__file__), ..)`), applied in the order Python applies them. Two files for one module under the source roots are a tie. Each file hands over a table of files, and the 17 hand-built stubs go through `make_unresolved_edge` with `qualifier`, `enclosing_class`, `super_receiver`, `receiver_type_hint` and `inherited_field_receiver`. The name step is off: Python's screen is the interpreter's builtin functions, not method names.

**Why it was pulled, measured.** The first round deleted the suffix match and read no `sys.path` edit: on this repository's map 176 resolved calls were lost, 15 of 15 read right before, 170 of them scripts calling `scripts/lib` modules reached through `sys.path.insert(0, ..)`. With the edits read, 172 are back. On the map typed by the scip pass, which the scheduled gates read, the change moves 2 edges outside the files it edits (94,251 resolved Python call-family edges to 94,250): a module reached through a `PYTHONPATH` a runner sets, and a class of the recorded sample project, whose root nothing in the tree names. Both gates pass on that map (self-tree validation; nothing newly reachable only from tests).

**Result on the three repositories, resolved `calls`:** 4,641 to 4,795. One call lost, 6 with a different target, 155 newly resolved, by the linkers through the new facts (`own_type`, `receiver_type`, `import`, `qualified`). A judge who did not know which side a pair came from read every changed site and 15 of the new edges: six `super().__init__` calls were wrong before (bound to a class the caller constructs on a nearby line) and are right now; one right edge is lost (a property read on a value typed by an import of pytest's `conftest` under `TYPE_CHECKING`, which names no file now); 15 of 15 new edges are right. Poetry gains 5 `extends` edges and the 11 `dispatches_to` that follow, from a base class now found through the import that names it; no `extends` edge was lost on the four trees. Eighteen repositories of the other ten languages are identical in every edge and symbol.

**What the shared layer lacks, reported by the adapter** (filed): the file rule gives a name the file both declares and later imports to the declaration, where Python gives it to the later binding (the adapter hands such a receiver over untyped); a construction is bound through a table of namespaces only, so a class reached through a star re-export stays unresolved while a function of the same shape binds; a from-import stub keeps the ORIGINAL name where the linker reads the stub's name as the local one; there is no fact for "the callee is a local value", so a parameter called as a function gets no stub. Not read: `sys.path` edits inside a function (8 here) or through a call the evaluator cannot follow, `PYTHONPATH`, `.pth` files, `setup.cfg` / `pytest.ini`.

## What batch 5d built and measured (step 5d; groovy, scala, cpp, swift, objc)

Maps of 10 repositories (cats core, sbt main; gradle's testing-jvm, clover's groovy; libzmq, grpc's src/cpp; swift-composable-architecture, Alamofire's Source; AFNetworking, CocoaLumberjack) before (dev 755d8fcfe) and after (the batch branch at 93a13df68), and of 11 repositories of the languages moved earlier, and of tmux for C. Samples are drawn with one seed from what MOVED and were read in the source by a judge given call and target only, shuffled, not told which side a pair came from.

**No stable id moved, and the batch needed no bump** (ruling 7 as corrected). Each of the five analyzers now writes a declaration's full declared name in `qualified_name`; none of them hashes that field (measured per analyzer before any design: the stable id takes the short name and a scope chain computed apart). On the 21 repositories 98,419 declared symbols exist before; after, none has another id, stable id, name or kind, none is gone and none is new. What differs in the node set: the placeholder nodes of unresolved calls, and 7 Groovy `file` nodes (a file whose top-level calls now have a caller).

**The adapters.** Each analyzer binds a call itself only on what the language's own rule gives it in hand, and reports the rest with facts. All five hand over a table of namespaces.
- Groovy: the package is the namespace that does not nest (Java's rule). A call on `this` or bare inside a class binds to the class's own method in the file; the rest goes out with `enclosing_class`, `qualifier`, `receiver_type_hint`. Constructions are reported (0 before).
- Scala: a table per file from the form of its package clauses (one clause, chained clauses, none) and its imports; `Foo(x)` is reported as a bare call that may name a type. A value that is a parameter or a local is no longer reported as a call of a function of that name (1,177 such stubs gone). `package a { class C }` is `a.C` (it was `a.a.C`).
- C++: namespaces nest (C#'s rule); `using namespace`, `using N::f` and namespace aliases fill the table. The analyzer binds a bare or `this->` call to its own class's member the same file defines, and a function with internal linkage in its file; a file's unnamed namespace and its namespace-scope `static`s are named after the file. A receiver whose declaration names its class goes out with `receiver_type_hint` (the receiver value `declared_type` has no producer left and is gone from the vocabulary). C shares the code and did not move: tmux is identical in every node and edge.
- Swift: the namespace is the MODULE, the target a file belongs to, found from `Package.swift`, the conventional layout, or the folder beside an Xcode project; a file inside a documentation catalog is in no target. A construction of a type the file declares in view binds in the analyzer, its initialiser chosen by labels; a construction of another file's type is a bare call that may name a type. A declaration local to a function carries the function in its qualified name, so that another function's local type is not in view.
- Objective-C: no namespace; a send was bound by its selector alone, first in the file and then anywhere. Both are deleted. `[self sel]` binds to the enclosing class's method in the file and `[Foo sel]` to a class the file declares; every other send goes out with `enclosing_class`, `super_receiver`, `qualifier` or `receiver_type_hint` (new typings: function and block parameters, instance variables, a property's backing variable, `alloc` / `new` / `init`).
Deleted in all five: the run-wide lookup by name, same-file binding by name alone, and the per-analyzer tables of candidates. Net lines: `cpp.py` −133, `groovy.py` +352, `objc.py` +100, `scala.py` +324, `swift.py` +285 (module, import and package readers, typings, a screen).

**The name step** is on for Swift and off for the other four. Swift bound 2,496 of its 5,540 calls by name alone; with a screen of 154 standard-library member names and the step on, 425 binds remain: of 15 read, 12 right and 3 wrong (two build an enum case through an implicit member, `.publisher(..)`, and were bound to the one function of that name; one is a library protocol's method). That is Lua's number, and the owner is asked about both under O1. C++ was measured on (311 binds; 11 right of 15, the wrong ones a receiver typed by an interface the tree does not declare) and is off. Scala's 471 name binds were all bare calls, which the step never binds in a language of declared names. Groovy had 25 and Objective-C 1. The Swift and C++ screens were written from memory, not from the references (the documentation sites are not on the allowlist).

**What the shared layer lacked, built in the batch** (each with a test that fails without it):
- A stub's callee is read from where its name is kept whole. An Objective-C keyword selector (`setValue:forHTTPHeaderField:`) lost its colons in the placeholder id, and the linkers derived an empty name from it: 628 sends bound once it is read from `meta["callee_name"]`.
- A bare call may name a type in Swift and Scala, as in Kotlin.
- A type declared in a header and defined in a source file: the source file's declaration is asked first. On the two Objective-C trees 768 of the linker's 1,036 binds landed on a body-less `@interface` declaration; 226 still do (below).
- A method whose owner is spelled with its namespace (`zmq::socket_t::send`, `extension A.B`) finds its class: 1,370 of libzmq's 1,702 methods belonged to no class.
- The recovery linker leaves a call written on the parent (`super.m()`) alone: it had bound five to a sibling class the caller constructs.
- The caller's own file is asked before the argument count chooses: a function the file defines with a default lost to another program's function of the name that takes the count exactly (a judge's finding).
- A class and its companion object are told apart by how the call names them (a judge's finding; below).

**Result on the 10 repositories, resolved `calls` before and after:** C++ 6,471 and 6,968; Groovy 207 and 247; Objective-C 1,227 and 1,837; Scala 5,089 and 5,958; Swift 5,540 and 6,138. By mark: C++ `name` 4,338 to 0 and `same_file` 1,607 to 0, `same_module` 0 to 4,356, `receiver_type` 294 to 1,055, `own_type` 52 to 738; Objective-C `same_file` 1,125 to 0, `own_type` 101 to 925, `receiver_type` 0 to 728, `qualified` 0 to 184; Scala `name` 471 to 0 and `same_file` 560 to 0, `same_module` 0 to 686, `qualified` 553 to 976, `receiver_type` 1,040 to 1,353, `lexical_scope` 0 to 410; Swift `name` 2,496 to 425, `import` 0 to 1,416, `same_module` 0 to 924, `own_type` 438 to 827. Constructions (`instantiates`): Scala 0 to 968 resolved and 402 reported unresolved; Groovy 0 to 18 and 151; C++ 809 to 626 and 141: the C++ analyzer had drawn one for every local declared with a class type, pointers and references included, which construct nothing.

**What moved, as judged** (15 call sites per row unless fewer exist):

| | Groovy | Scala | C++ | Swift | Objective-C |
|---|---|---|---|---|---|
| resolved before, not now (all) | 23 | 253 | 650 | 326 | 182 |
| ... sampled, and right before | 15: 1 | 5: 0 | 20: 8 (11 were no call at all) | 8: 2 | 14: 4 |
| different target (all) | 0 | 813 | 272 | 1,752 | 90 |
| ... of 15 sites: wrong before, right now | | 5 | 10 | 4 | 6 |
| ... right both times (a declaration and its definition; an object and the class it constructs) | | 5 | 0 | 0 | 8 |
| ... right before, wrong now | | 1 | 4 | 0 | 0 |
| ... wrong both times, or not decidable on a side | | 0 | 0 | 11 | 1 |
| not resolved before, resolved now (all) | 81 | 2,090 | 967 | 924 | 792 |
| ... sampled, and right | 15: 15 | 23: 22 | 25: 24 | 15: 12 | 15: 15 |

The totals are counted at the final commit over calls and constructions together, a target paired with another of the same callee name on its line being a different target. The samples were drawn earlier in the batch by a lister that read a line holding two calls as a loss and a gain; each judged item was then re-read against the final maps, and the rows count only the items that are what the row says (so the sample sizes differ). Scala's fifteen "different target" sites are eleven judged pairs that still stand and four the companion rule moved after the judging; C++'s are fourteen that stand and one the own-file rule put back (both in the next paragraph). C++ constructions with a different target, 5 sampled: 3 wrong before and right now, 2 right both times. The counts of causes in this section are the adapters' authors', from their own scripts and lists; the totals, the id proof and the judged rows are from the orchestrator's arm.

**Right to wrong, said plainly.** The judge found 5 of 15 retargeted Scala calls and 5 of 15 retargeted C++ calls right before and wrong after, and both findings changed the batch.
- Scala, four of the five: a class and its companion object share one qualified name, and the lookup took whichever the index held first. `ZipLazyList(x)` and `AndThen(f)` were bound to the class where the object declares the `apply` the call reaches; `keyIndex.projects(uri)`, typed by the trait `KeyIndex`, was bound to a member written inside `object KeyIndex`. Built in the batch: a call on a value of the type asks the object last, a call on the type's name asks it first, a bare `Name(x)` reaches the object's own `apply` when it declares one and the class when it does not, and `new Name(x)` is always the class. At the final commit two of the four sites are back on the target judged right and two are on the `apply` the judge named as the callee; that last reading is mine against the judge's written evidence, not a second blind judgment. My first version of the rule counted an `apply` of a class nested in the object as the object's, and moved 180 constructions of cats' case classes onto such a member: found by re-measuring before it was called built, and fixed.
- Scala, the fifth, and four of C++'s five: two overloads of one name and one argument count (`getImports`; libzmq's `send` templates on an array's element type; a template against a non-template). The lookup binds the first in the file, the base analyzers had bound another, and nothing here reads an argument's type. These stand.
- C++, the fifth: `test_pair_tcp ()` in a test program that defines it with a default argument was bound to another test program's function of that name, which takes the count exactly. Built in the batch: the caller's own file's declarations are chosen from first. That site is right at the final commit.
- C++ constructions: of 10 lost ones sampled, 7 had been right. The adapter no longer reported `T x(a, b);` when every argument is a plain name, because the grammar reads that as a function declarator. Reported again (35 sites on the two trees, each read by the adapter's author); what is no longer drawn is a pointer, a reference and a copy-initialisation.
Swift's eleven: five were wrong both times (three are overloads of `TestStore.send`), and six are constructions in documentation snapshots, where one type name is declared in up to 44 files that are never compiled together and the judge could call a side plausible at best.

**The recovery linker is where this batch made new wrong edges.** It reads a class the caller constructs as the receiver of the caller's untyped method calls. Constructions written as calls now land on the type (Swift: the type where the analyzer had chosen an initialiser; Scala: the class where it had chosen the companion object), so more callers carry such a hint. Against the base, Swift has 182 new such binds (689 in all, 657 before) and Scala 57 where it had 4. A judge read 10 new Swift ones, all wrong, and 13 Scala ones that stand at the final commit, 2 right and 11 wrong (`Option.fold`, `Function1.compose`, a type class's `map` bound to the constructed data type's own). Two things qualify the Swift number: a Swift edge stands for every call of one name in its caller and carries the first line, which is the line the judge read (`return .send(.finished)`, an implicit member, where later lines call `store.send(..)` on the constructed store); and 15 of the stubs are bare calls, which have no receiver at all. C++ went the other way (153 to 72: 61 became typed binds). Not fixed here: what it takes is a call fact (the receiver is a local bound to the result of the call named X) that the shared pass can type, after which the linker has nothing left to guess; that is a decision of its own and is filed with these counts.

**Nothing else moved.** Eleven repositories of the languages moved earlier (httpx, mastodon's lib, logrus, pandoc's Lua engine, git's Perl, knex, mini-redis, jedis, detekt-core, Dapper, koel) are identical in every call-family edge and every symbol. Other edge types in the five languages: Scala loses 270 `contains` edges, each a second and wrong container (the child lies outside that parent's lines) and gains 2; Swift keeps 255 `contains` pairs that are now derived from the lines (0.90) where the qualified name gave them (0.95), and loses 1 (a type local to a function of the class it was said to be in); C++ gains 39 `dispatches_to` edges (overrides that the method index now places in their class). No edge of any other type differs on the ten repositories.

**What is lost and why** (each filed with its count):
- Scala: a class and its companion object share a qualified name and the lookup takes the first declared: 95 binds land on the wrong one of the pair, and of the 563 `Foo(x)` sites that changed sides, the object declares the `apply` the call reaches in 189. An import in force over part of a file is not expressible in a table per file. `Right(..)`, `Left(..)`, `Map(..)` of the standard library are open (183 sites, bound before to a project type of that name: 15 of 15 read wrong).
- Swift: an overload is chosen by the number of arguments; labels decide none of the 160 retargeted `TestStore.send` / `ifLet` sites read (the argument's type and a generic constraint do), and do decide `send(_:transaction:)`. An initialiser is not chosen for a construction of another file's type. A property holding a closure is not bound by the hierarchy walk (81). Documentation snapshots declare one type name in up to 44 files that are never compiled together: a construction there is bound to the caller's file's copy, else the first by path, and 42 snippets that import nothing are open.
- C++: no overload takes the count when the defaults sit on a prototype the analyzer does not read (22); a class declared outside the tree whose members are defined inside it (grpc's `Server`) has no symbol to type a receiver with; a header's `using` does not reach the files that include it (no include graph); two overloads of one count in one file are told apart by nothing (the first is bound); a constructor is not chosen for a construction.
- Objective-C: the ancestor walk visits only the declaration the `extends` edge names (149 binds on a declaration, 79 open stubs, 66 of them `super`); an `@interface` and its `@implementation` in one file are told apart by nothing (77); receivers typed by `__typeof(self)`, a method's return type or a class property are not typed (the 5 right losses of the sample); C function calls, property dot syntax and `@selector` make no stub.
- Groovy: a Groovy file calling a Java class of the same tree stays open (45 on gradle): Groovy, Java and Kotlin are not one call language to the linkers.

**What the rollout rules become.**
- The judge finds what the adapter's author does not: both defects fixed late in this batch (the caller's own file and the argument count; C++ constructions written as declarations) came from the blind sample, after every worker's own reading of its moved edges.
- A sample of "resolved before, not now" must be read with the map beside it: an edge can leave one edge type and no stub replace it, which a count of resolved edges by mark does not show. And the lister must pair a lost target with a gained one of the same callee on its line, or a retargeted call is counted as a loss and a gain; batch 5b's table was built with the lister that does not, and was not re-read.
- A shared rule is measured on the repositories before it is called built, as an adapter is: the companion rule passed its unit tests with a fault that the first arm showed.
- A worker costs 400 to 700 thousand tokens and a judge about 100 thousand. The remaining batches measure the shared gaps first and give small analyzers no worker of their own.

## What batch 5e built and measured (step 5e; ocaml, r, robot, clojure, erlang, elixir)

Maps of 11 repositories (vpnkit's src, datakit; mlflow's and spark's R; harbor's tests; metabase's query processor and its lib + util; cowboy's src, rebar's; phoenix's and livebook's lib) before (dev 95e13f62b) and after (the batch branch at f823f6e08), and of the 22 repositories of the languages moved earlier. Samples as in batch 5d: one seed, drawn from what moved, read in the source by a judge given call and target only.

**Which analyzers, and why not the rest.** The plan gave this batch "only the analyzers a probe shows guessing or leaking". A probe of the package's 40 analyzers on 11 repositories found six that bind in volume by a name looked up among everything: OCaml (3,872 of 4,098 resolved calls on vpnkit), Robot (2,091 of 2,091), R (843 of 843), Clojure (158 by name and 490 by a table of the file's bare names), Erlang (112), and Elixir, which bound nothing by name and 3,081 calls by a table keyed by short name over every module of a file. Not moved: Dart, whose larger defect is recall (most call forms make neither an edge nor a stub; no repository at hand exercises what it does bind), and MATLAB, Racket, Scheme, PureScript, Julia and F#, for which no repository is at hand: they bind by name among everything, keep the mark that says so, and their inventories are filed.

**No stable id moved.** 23,883 declared symbols on the 11 repositories: none has another id, stable id, name or kind, none is gone and none is new. Each adapter first read what its analyzer's stable id hashes and proved it by a run of two trees differing only in the module name. `qualified_name` is filled for OCaml (`Foo.A.run`), Clojure (`ns/name`) and Elixir (the name it had); R and Erlang write none (nothing reads it for a table of files).

**The adapters.** Five hand over a table; Robot does not.
- OCaml (files; a compilation unit is a module named after its file): the analyzer binds a bare name to the binding in scope at the call (OCaml's rule: defined above, or `let rec`), and `M.f` to a structure of the caller's own file, through aliases, functor applications and includes; a name bound to a parameter, a pattern or a local value is no call of a function. Everything else goes out with the qualifier as written. `open A` is a wildcard on `a.ml`; of two files that share a module name, the one in the caller's own directory is the one bound (a dune library's own modules come first), and neither when none or both are there. A call in no binding has the file for caller. No argument count: OCaml curries.
- R (files, with the package's `R/` directory as one namespace): a function of an enclosing function, of the caller's file, or of the one other file of the package that defines the name. `pkg::f` binds only for the package the file belongs to; any other package is a library (`dplyr::filter` had bound the repository's `filter`). `source()`d files and a tree package's NAMESPACE exports fill the table.
- Robot (no table): the analyzer binds on Robot's own rule, which it has in hand: the calling file's keywords, then the namespace of the suite that runs it, names compared ignoring case, spaces and underscores; two keywords at one level are unresolved. A keyword used in a resource file is bound when the suites that import it agree.
- Clojure (files; a namespace is a file): a var of the current namespace (a function, a macro, a variable, a multimethod: a multimethod call reaches its `defmulti`), `ns/f` through the `:require` aliases, `:refer` and `:use`; a local called as a function makes no edge. It emitted no stub at all: every head it cannot bind is now a stub with what is written.
- Erlang (files; a module is its file; a function's identity includes its arity): a local call binds the module's own `f/N`; `-import` and the module a remote call names fill the table, the callee spelled with its arity so that the exact key decides. Auto-imported functions bind nothing (`error/1` had been bound to a type of that name).
- Elixir (namespaces): a bare call binds the ENCLOSING MODULE's own function that takes the argument count, never another module of the file; imports are alias-expanded, `only:` and `except:` honoured; `Mod.f` is bound after alias expansion, by arity, private functions excluded.
Deleted in all six: the run-wide lookup by name and the tables only it read. Net lines: `clojure.py` +533, `ocaml.py` +523, `r_lang.py` +366, `robot.py` +152, `erlang.py` +121, `elixir.py` −61. The name step is off for all six: none screens its language's library.

**What the shared layer lacked, built in the batch** (each with a test that fails without it):
- A qualifier that goes on into the bound file. `Vfs.Inode.file`: `Vfs` is `vfs.ml`, `Inode` a module declared in it, the function named `Inode.file` there. The longest part of the qualifier that is a binding names the file and the rest goes in front of the callee; a qualifier no part of which is bound is asked of the files imported wholesale (`open Vmnet`; `Init.marshal`). 717 OCaml binds on the two repositories, and 74 more from the own-directory rule above.
- An import names a macro or a multimethod as it names a function: where the file an import names declares no function of the name, a macro or a multimethod of that name is the callee. 180 Clojure binds. A variable is NOT taken, though it may hold a function (Clojure `(def pred (complement nil?))`, JavaScript `const writeFile = promisify(fs.writeFile)`): it was tried, and the pre-PR run showed the taint pass matching the bound variable `.../fs.js:writeFile` to the catalogued `fs.writeFile` by its file name while the I/O classification saw nothing, the disagreement the pilot had ended by leaving that call unresolved. A call bound to a variable hides what the variable holds from the passes that read call targets.
- A function that is a slot others implement is no callee. An Erlang `-callback` and an Elixir `@callback` are emitted as functions marked abstract; the function lookups counted the slot as a declaration of its name (a judge's finding, below).

**Result on the 11 repositories, resolved `calls` before and after:** Clojure 6,108 and 3,787; Elixir 5,272 and 5,281; Erlang 5,459 and 5,407; OCaml 9,172 and 4,255; R 843 and 1,288; Robot 2,091 and 2,128. By mark: OCaml `name` 8,299 to 0, `lexical_scope` 0 to 2,362, `import` 1 to 1,275; Clojure `name` 4,218 and `same_file` 1,888 to 0, `same_module` 0 to 1,890, `import` 0 to 1,897; R `name` 843 to 0, `same_module` 0 to 592, `import` 0 to 395, `same_file` 0 to 297; Robot `name` 2,091 to 0, `import` 0 to 1,969; Erlang `name` 112 to 0, `qualified` 1,846 to 75 and `import` 0 to 1,830 (the same calls, now bound through the table to the arity written); Elixir `same_file` 3,081 to 0 and `same_module` 0 to 3,081. Unresolved calls rise everywhere but Robot (Clojure from 0 to 12,638): calls that made nothing are now reported.

**What moved, as judged** (15 call sites per row unless fewer exist; the lister pairs a lost target with a gained one of the same callee on its line, calls and constructions together):

| | OCaml | Clojure | Erlang | Elixir | R | Robot |
|---|---|---|---|---|---|---|
| resolved before, not now (all) | 5,364 | 2,351 | 104 | 0 | 51 | 1 |
| ... of 15: right before | 0 | 3 | 0 | | 1 | (still bound) |
| different target (all) | 1,417 | 190 | 672 | 31 | 0 | 0 |
| ... of 15: wrong before, right now | 15 | 14 | 15 | 15 | | |
| ... not decidable on either side | 0 | 1 | 0 | 0 | | |
| ... right before, wrong now | 0 | 0 | 0 | 0 | | |
| not resolved before, resolved now (all) | 447 | 32 | 52 | 9 | 496 | 38 |
| ... sampled: right | 15 of 15 | 14 of 15 | 15 of 15 | 8 of 8 | 15 of 15 | 15 of 15 |

No sampled edge went from right to wrong in any of the six languages. What the judges did find:
- Elixir: 7 of 15 newly bound calls were wrong, each a call written in the `quote` that `Phoenix.Presence` or `Phoenix.Endpoint` injects into the modules that use it, bound to that module's own `@callback` declaration. Built in the batch (the slot rule above): at the final commit those 7 are unresolved, which is why Elixir's last row counts 8.
- OCaml: the random sample of lost edges was 15 wrong of 15, and says nothing about the right ones lost. A scan of every lost edge for "the call's own qualifier and callee spell the end of the old target's declared name" found 185; a judge read 10 of them: 9 right before. Four were a module name two files share with one of them beside the caller: built in the batch (the own-directory rule), and those four are bound again to the target judged right. 147 remain; of the six sampled among them five were right before: a module written inside a module of its own name (the outer one is meant), an `include` of another file's submodule, a functor parameter, a dune-wrapped library path.
- Clojure: 3 of 15 lost edges were right before: a macro that the ClojureScript side takes through `:require-macros`, and two functions re-exported by a macro (`import-fns`, potemkin's `import-vars`). The two "not decidable" are a definition written once per platform inside one `.cljc` file.
- R: the one right loss is `writeType(con, ..)` under a logical parameter named `writeType`: R skips a non-function binding in call position, and the adapter reports a call whose name a parameter or local has. Twelve of the thirteen wrong ones are plain `lapply(..)` that a dotted-suffix index had bound to `spark.lapply`.
- Robot: its one "lost" edge is still bound; the lister reads an edge's first line, and that call is now the third line of an edge that starts earlier.
- Erlang: every lost edge sampled was an auto-imported function (`put/2`, `get/1`, `error/1`) bound to a repository function or type, or a sibling arity; every retarget goes to the arity the call writes.
The recovery linker (`class_hint`) binds nothing in these six languages, before or after.

**Nothing else moved.** The 22 repositories of the languages moved earlier are identical in every call-family edge. On the 11 repositories of this batch no edge of another type differs. This repository's own map, typed by the scip pass: self-tree validation and test-only reachability pass, and outside the files this batch changes none of 94,208 resolved Python call edges moved (measured before the last three commits of the batch, which touch one linker constant and three analyzers of other languages).

**What is lost and why** (each filed with its count; the counts of causes are the adapters' authors'):
- OCaml: 147 lost edges whose old target the call's own module path names (above); dune is not read; an `open` in force over part of a file (`let open M in`, `M.(e)`, a mid-file open: 788 on the two repositories) is in no table; of two opens the later wins in OCaml and they are a tie here; `obj#m`, `|>`, `@@` and constructor application make no stub.
- Clojure: a name of `clojure.core` is unresolved where it had been bound to a repository namesake (1,142; `fn` alone 360 to a library's macro of that name); a `.cljc` file calls one namespace that is two files, one per platform, and the table binds one file or none (207): ruled on 2026-11-29 and built ("A file compiled once per platform", below); re-exports through a macro (`import-fns`: 242) are not read; a call through an imported variable that holds a function stays open (66; and 12 on knex); calls inside `defmethod`, `defmacro`, `defrecord`, `reify` and `deftest` bodies still make nothing (3,826 forms).
- Erlang and Elixir: a `-callback` / `@callback` line is a declaration with no body and counts as a candidate beside the function: the Erlang analyzer keeps its own bind for 53 such sites, where 48 right edges were lost when they were handed over (the slot rule now makes that route redundant; it is left in place and filed). Imports injected by `use`, and an import or alias in force over part of a module (58), are not read. A stub that stands for several calls of one name in one caller carries the first site's argument count (74 Elixir stubs whose sites differ).
- R: a function passed by name (`lapply(xs, f)`, `do.call`), S3 / S4 / R6 dispatch, `importFrom`; two files of a package defining one name are a tie (the `Collate:` order is not read).
- Robot: `${v}=  Keyword` (935 sites on harbor), keywords passed to `Run Keyword If` and its like (259) and `[Setup]` / `[Teardown]` make no edge; libraries other than BuiltIn, Collections and String are not screened (575 open stubs).

**What the rollout rules become.**
- One round per adapter is reachable when the brief asks up front what earlier rounds were sent back for: all four workers of this batch reported once, against five workers and up to three rounds in batch 5d. The brief's section "Asked before you report" is the list.
- The adapters' own scans of their lost edges are worth more than a random 15: OCaml's sample of lost edges was 15 wrong of 15, and a scan of all 6,066 for "the source's own module path names the old target" found 534 and the shared-layer gap behind 473 of them.
- A new kind of call target is checked against the passes that read call targets before it is called built. Binding a call to an imported variable passed its unit tests, my arm and my own reading of the 12 edges it moved in an earlier language; the full pre-PR run stopped on the agreement test that pins that shape.
- Batch 5b's table is corrected in place (its section): the lister it was built with counted a retarget on a line with two calls as a loss and a gain. No verdict changed.

## What batch 5f built and measured (step 5f; tcl, pascal, asm of lang-extended1)

Maps of 8 repositories (redis' tests and git's git-gui; loki's production and ceph's mixin; sherpa-onnx's Pascal examples; ffmpeg's x86 tree; dmd's druntime core; fluent-bit's Zig) before (dev ad36b603b) and after (the batch branch at af0398d1d).

**The probe.** Of the package's 42 analyzers, 20 write a mark and 17 of them have a site that binds by name. A repository to measure on exists here for four of those seventeen (Tcl, Jsonnet, Pascal, assembly), and for D and Zig, which take their mark from a lookup helper. On those trees, resolved calls marked `name`: Tcl 898 of 939, Jsonnet 88 of 88, D 84 of 107, assembly 31 of 31, Pascal 10 of 10, Zig 10 of 10. What matters is how many of those names several declarations hold, since a bind on a name with one holder is the question left to the owner (O1) and a bind on a name with several is the guess: Tcl 137, D 34, Jsonnet 33, assembly 13, Pascal 10, Zig 0.

**What was moved, and how.** Tcl, Pascal and assembly each looked a bare call up in a registry of the whole run keyed by name, the last file read winning. In all three languages two files that each declare one name are two programs: two test files that each define `setup`, two example programs with their own helper, two assembly files with a local label of one name. One rule, written once (`hypergumbo_core/own_file_first.py`): the caller's own file's declaration is the one meant; a name several files declare and the caller's does not is unresolved; a name one file declares is found as before.
- Tcl already read a command name as Tcl does (the caller's namespace, `namespace import`, then the global namespace). The rule settles a proc several files declare; the fallback that bound a bare `other` to `util::other` is deleted; and a proc found in the caller's namespace or the global one is marked `same_module`, since Tcl makes both visible without an import. No `name` mark is left.
- Pascal: the caller's own file's routine is `same_module`; a routine one other file declares keeps its bind and the mark `name` (no `uses` clause is read, so nothing scopes it).
- Assembly: the caller's own file's label is `same_file`; a global label one other file defines keeps `name` (no `global` / `extern` directive is read). A LOCAL label (`.loop`, `1:`) is bound only in its own file, and only when the file defines it once: NASM gives a local label to the function above it, and which of two `.main` of one file a call means depends on the enclosing function, which is not modelled (`cglobal` is a macro, not a label). The analyzer also lists a file's labels from every label of the file: a label of the same name in a later file used to replace it in the registry, and the calls written under it had the wrong caller.
No table is handed over and no stub fact is new: these three bind on their own language's rule or report.

**Not moved.** Jsonnet (its targets are fields, methods and variables of objects, through another lookup) and D (the shared resolver with path hints) are filed with the counts above. The thirteen analyzers with no repository at hand (Apex, Circom, Fennel, Gleam, Hack, Haxe, Janet, Luau, Odin, Pony, Solidity, Verilog, V) keep the mark that says "bound by name"; a refusal for several holders in the shared resolver would move all of them at once, and that is the owner's O1.

**No stable id moved.** On the 8 repositories no declared symbol has another id, stable id, name or kind; 16 placeholder nodes of newly unresolved calls are new.

**Result, resolved `calls` before and after:** Tcl 939 and 832 (`name` 898 to 0, `same_module` 26 to 817); Pascal 10 and 10 (`name` 10 to 0, `same_module` 0 to 10); assembly 31 and 17 (`name` 31 to 0, `same_file` 0 to 17). Jsonnet, D, Zig and every other language of those trees: identical. No edge of another type differs.

**What moved, as judged** (a judge given call and target only, shuffled, not told which side a pair came from):

| | Tcl | Pascal |
|---|---|---|
| resolved before, not now (all) | 107 | 0 |
| ... of 15: right before | 8 | |
| different target (all) | 18 | 8 |
| ... sampled: wrong before, right now | 15 of 15 | 8 of 8 |
| not resolved before, resolved now (all) | 0 | 0 |

- Tcl: the eight right losses are procs (`R`, `CI`, `s`, `test`) that redis' test helper and its cluster and sentinel suites each define for a DIFFERENT interpreter, called from a test file that defines none. The judge settled each from the `source` lines of three runners. The base had bound the last file read, right 8 times of 15; unresolved is what the analyzer can know without the graph of `source`, part of which is computed at run time (`source $path`). So of the 107 lost, about half were right before. Filed.
- Pascal: each example program had been bound to another program's routine of the same name.
- Assembly was judged at an intermediate commit and changed for it. Of 15 newly bound calls 6 were wrong: 4 a local label that the file defines under two functions (the last was bound), 2 a local label of another file. Both are refused now (above), which also unbinds 2 of the 9 judged right; the 7 others stand. Its 5 "right losses" were the same call and target under a corrected caller. Two things found on the way and filed: the grammar reads a dotted label made of letters only (`.main:`) as a directive word, and the analyzer makes no symbol of it; and the caller of a call inside a NASM function is the nearest local label, since `cglobal` makes no symbol.

**What the rollout rules become.** A rule written for one analyzer and needed by a second and a third moves to one place before the second copy is written (`own_file_first`: Tcl first, then Pascal and assembly through it). And the judge's sample is read against the maps before it is counted: all five of assembly's "right losses" were a caller re-attributed, not an edge lost.

## What batch 5g built and measured (C, CUDA, GLSL; the Lua FFI linker)

Maps of 20 repositories (redis' src, tmux, zstd, hiredis, redis' test modules, libzmq, swift-nio and whisper's Ruby bindings for C; whisper's ggml-cuda and pytorch's native cuda; whisper's Vulkan shaders; nine others as canaries) before (dev 1f351b017) and after (the batch branch at 41236e91a).

**Why a batch the plan did not list.** The plan's batches end at lang-extended1, and C is in none of them. A probe of the 20 repositories found C binding ALL of its 33,730 resolved calls by a name looked up among every function of the run, the first `.c` file read winning. It also found what batch 5e's probe had missed: its 11 repositories held no CUDA, GLSL, Haskell or Elm, though the 51-repository set does. Resolved calls marked `name`, and how many of them are on a name several functions hold: CUDA 2,317 and 503, Haskell 621 and 121, GLSL 403 and 248, Elm 393 and 43, Bash 354 and 27.

**What C's own rule would do, measured before it was built** (each of the 33,730 classed against the file's own definitions and its include closure): 13,208 already go to the caller's own file; 17,577 to the one definition of the repository; 942 to the one definition in a file the caller's includes reach; 733 to ANOTHER file's function although the caller's own file defines the name (redis' test modules, each its own shared object; zstd's example programs: wrong by C's rule); 730 are on a name several files define and the caller's does not; the rest are 473 bound by a linker to another language's function (below), 59 to a prototype nothing defines and 7 with two definitions in reach. A heuristic for the last group ("the one definer that shares a declaring header with the caller") was measured and not built: right on redis (77 retargets of `mstime` and `ustime` from quicklist.c's `static` test copies to server.c), wrong on zstd (104, to a legacy file's private copy of a function whose true definition is in a header). What settles `mstime` without a heuristic is linkage: a `static` function of another file is no candidate.

**The rule** (`c.py`, `_CNames`; one lookup for the seven sites that turn a name into a function: a call, a pointer variable's held function, a callback argument, `&f`, a dispatch-table entry):
1. the file's own definition (`same_file`);
2. the one definition in a file its includes reach (`import`): a header's `static inline`, a `.c` file included as text; two such are alternatives the build picks from, and no bind;
3. the one definition another file can link to (`name`: nothing scoped it; this is the single-holder bind O1 asks about); a `static` function of another file is not one;
4. otherwise unresolved.
A prototype is asked the same way, and only for a name nothing defines. The registry holds functions only: a call of a type's name had bound a struct or typedef.

CUDA and GLSL take batch 5f's rule as it is (`own_file_first`): the caller's own file's definition, the one other file that defines the name, or nothing. Both had lowercased every name before the lookup; both languages are case-sensitive. A CUDA call through a receiver (`pool.alloc(n)`) is a member of the receiver's type, which is not read: the file gives no preference, and the name is bound only when one function of the run holds it.

**What the shared layer gained, and nothing else:** `own_file_first.record_declaration(seen_from_other_files=False)` for internal linkage, `declaration_in(registry, key, path)` for "which of the files I can see declares it", and `declaration_meant(.., None)` for a caller whose file is no evidence. `include_closure.reached` lists the files a translation unit includes; `visible_macros` had a second copy of that walk and uses it now. `c_family_is_static` is the C++ adapter's reader of `static`, moved to where C can use it.

**A linker that undid the refusal** (found by the first arm, fixed in the batch). The Lua FFI linker's second phase read every unresolved edge of every language and bound it to a C or C++ function of that name, the lowest id when several hold it, labelled an FFI bridge. On zstd, which holds no Lua, it had been binding 448 C calls, 187 C++, 30 Python and one shell command (`split`); when `c.py` began to refuse, it bound 481 of the refusals right back. It reads Lua callers only now.

**Result, resolved `calls` before and after:** C 33,730 and 32,732 (`name` 33,282 and the linker's 448, to `same_file` 13,948, `name` 17,798, `import` 986); CUDA 2,317 and 2,190 (`same_file` 1,145, `name` 1,045); GLSL 403 and 217 (`same_file` 101, `name` 116). No node has another id, stable id, name or kind. One declared node is gone: a dispatch-table variable of zstd, which is a node only while it holds a known function, and whose one entry is a name five files define. 101 placeholder nodes of newly unresolved calls are new. Other edge types of C: 5 `dispatches_to` gone and 4 new (zstd's legacy tables reach their own file's functions), 18 `references` gone and 6 new (redis: a variable named `error` had referenced a function of that name in another file). Every other language of the 20 repositories: identical, but for the linker's edges above.

**What moved, as judged** (two judges given call and target only, shuffled, not told which side a pair came from; 15 per row unless fewer exist):

| | C | CUDA | GLSL |
|---|---|---|---|
| resolved before, not now (all) | 551 | 129 | 186 |
| ... of 15: right before | 0 | 1 | 0 |
| ... no such call on the line | 0 | 5 | 0 |
| different target (all) | 817 | 49 | 37 |
| ... of 15: wrong before, right now | 15 | 11 | 13 |
| ... not decidable now | 0 | 2 | 2 |
| ... right before, wrong now | 0 | 1 (now unresolved) | 0 |
| not resolved before, resolved now (all) | 1 | 2 | 0 |
| ... right | 0 of 1 | 2 of 2 | |

- C: 738 of the 817 retargets go to the function the caller's own file defines; 79 go from one other file's function to another's (78 on redis, `mstime` among them: the `static` copy is no candidate now). The one new bind is wrong: a struct TAG passed as a macro argument at file scope (tmux's `RB_GENERATE_STATIC(.., options_array_item, ..)`) is read as the file's function of that name. Before, the struct sat on that registry key and nothing was drawn.
- CUDA: the judge found the receiver rule above. Two sampled retargets were `x.alloc(..)` given to the caller's own file's `alloc`, a member of another class; one of them had been right. Built in the batch: both are unresolved at the final commit, so that one right edge is lost. Five of the 15 lost "calls" were no call of the target at all (three are `WARP_SHFL_DOWN` in capitals, which had been bound to `warp_shfl_down`). The one right loss is a function of an included `.cuh` that another `.cu` also defines as `static`: includes and linkage are not read for CUDA.
- GLSL: 51 of the 186 lost binds were a builtin (`max`, `exp`) bound to a user function `Max` or `Exp`. The two undecidable retargets are eight `#if` alternatives of one name in the caller's own file.
- The linker's edges, read apart: of 10 of its 448 C binds, 9 were RIGHT (a C file calling a function defined in a header; in a tree that also holds C++ the C++ analyzer owns the headers, so `c.py` cannot see their functions); of 15 of its 187 C++ binds, 4 were right. So about 400 right C edges on zstd are unresolved now. The route that would bind them with evidence exists (a file scope whose wildcards are the include closure, read by `inherited_calls`), and needs C and C++ to be one call language there, which changes how every C++ call is asked: not built in a rollout batch, filed with these counts.

**Not moved.** Haskell (93 calls on a name several files define) and Elm (39): a qualified call needs the import table, and an own-file rule alone would give `Q.f` to the caller's own `f`. Bash (27): a miss is classified as an external program launch, an I/O boundary, so refusing needs the `source` graph first. D: 8. Each is filed with its count.

**What the rollout rules become.** An analyzer's refusal is checked against every pass that reads unresolved edges, not only against the analyzer's own output: the first arm's totals looked right while a linker was rebinding 481 refusals. And a probe is run on every repository of the full set that holds the package's languages, not on a chosen eleven.

## The full set at the end (51 repositories; the start against the last rollout commit)

The plan's last step: the full set, once before the first behaviour change and once after the last rollout PR, split by language, and "a check of what the pared passes predicted against what the full pass shows. If they disagree, the pared sets were too small and the report says so." Before: dev c71f73df8 (the mark on every edge, nothing moved). After: the branch of this section at 741e54205. Every source commit between the two is this programme's (127 on dev, read by subject, and the four of this branch). Most pared repositories are not in the set of 51 (batch 5b: 6 of 21), so for most languages the set is out of sample.

**They disagreed, in four places, and the pared sets were too small.** Each pared set held its languages and not the LAYOUTS a language is written in:
- Go read the root `go.mod` only. harbor's one module is `src/`: 9,507 of its 15,079 resolved Go calls were lost (batch 5b's pared pass said 5.6%; caddy and alertmanager, with the `go.mod` at the root, lost 6% and 8.7%). Fixed here: every `go.mod` of the tree names a module, an import path is its longest module prefix, a directory under a nested `go.mod` is that module's. harbor: 6,105 to 14,121.
- C++ had no class to ask for a call in a googletest fixture body (`TEST_F(Fixture, Name) { Reopen(); }`), which the grammar reads as a function named `TEST_F`. rocksdb's `db/`: 8,450 of 20,670 lost (5d said 10%; neither of its C++ trees holds a fixture file). Fixed here: the fixture is the call's enclosing class. rocksdb: 13,292 to 24,585, more than at the start, because the same-file lookup that was deleted had never reached a method the fixture inherits from another file.
- A JavaScript workspace package whose declared entry is build output in a nested directory (`./dist/node/index.js`, vite) had no source entry. Fixed here: the same path under `src/` is asked first. vite: 159 calls and 141 `imports` edges.
- Python: harbor lost 350 of 1,057 resolved calls, right before by the 14 read: imports of a sibling module that work only because the runner sets `PYTHONPATH` (245), or because a script is started from inside a directory that is also a package (99). Nothing in the files says so. NOT built: O4 below.

**A fifth defect came from the judges.** Of 15 new Go binds read blind on harbor and alertmanager, 4 were wrong, one cause: `a.SendError(..)` on a struct that embeds its own package's `BaseAPI` was bound to another package's `BaseAPI.SendError`. The inheritance linker had chosen between the two namesakes by sorted id (its fallback: confidence 0.5, `disambiguation_fallback`), and the call pass walked that edge like any ancestor. Fixed here: an ancestor chosen by fallback between DIFFERENT types is not walked; a fallback between declarations of one type (an Objective-C `@interface` and its `@implementation`, a C++ forward declaration) is. On the 51: 309 Go binds on harbor (210 of them `SendError`) and 144 Swift binds on swift-nio (two modules each declare `FileSystemProtocol`) are unresolved, nothing else differs. In the judged samples that removed 5 wrong new binds and 1 right one.

**And the fallback fix exposed a bind that had been right by sort order.** A PHP fixture's `class Child extends Base` in namespace `App`, beside a `Legacy\\Base`, had reached its parent's methods through the same fallback: `App/` sorts before `Legacy/`. PHP's rule is not a guess (an unqualified class name is the current namespace's), so the PHP analyzer now states that namespace for a bare base and the inheritance linker chooses on it. Measured on koel alone, after the table below was made: 35 `extends` edges move from a class of another directory to the namespace's own, 14 `implements` edges become `extends`, 10 `dispatches_to` edges are new, 18 calls are on another target and 1 is new; none is lost. The same fallback remains for Go's embedded types (408 of the set's 1,835 Go inheritance edges), C++ (184), Scala (41) and Swift (27): filed, and their calls are no longer bound through it.

**Result, call-family edges (calls and constructions) on the 51, start to end:** resolved 271,323 to 288,571; marked `name` 90,879 to 21,027; unresolved 400,522 to 435,816. Moved: 21,522 resolved before and not now, 26,805 on another target, 38,797 new, 1,470 C++ edges under the other edge type.

| language | resolved before | after | `name` before | after | lost | other target | new |
|---|---|---|---|---|---|---|---|
| C++ | 56,785 | 57,586 | 23,977 | 0 | 9,918 | 5,938 | 10,746 |
| Java | 37,015 | 39,476 | 3,022 | 0 | 144 | 4,863 | 2,605 |
| Swift | 30,230 | 34,121 | 9,962 | 1,779 | 2,354 | 9,942 | 6,245 |
| TypeScript | 28,159 | 33,340 | 13,934 | 4,126 | 1,141 | 464 | 6,322 |
| JavaScript | 22,111 | 22,443 | 10,753 | 5,807 | 359 | 38 | 691 |
| Go | 21,479 | 20,396 | 2,804 | 0 | 2,453 | 1,253 | 1,370 |
| Erlang | 16,584 | 16,466 | 1,383 | 0 | 164 | 1,438 | 46 |
| Rust | 11,621 | 9,580 | 5,623 | 2,516 | 2,432 | 441 | 391 |
| Kotlin | 11,036 | 18,440 | 955 | 1,271 | 50 | 875 | 7,454 |
| C | 7,800 | 6,858 | 7,800 | 2,042 | 942 | 644 | 0 |
| Elixir | 5,341 | 5,324 | 0 | 0 | 25 | 32 | 8 |
| Python | 4,057 | 3,737 | 30 | 0 | 380 | 2 | 60 |
| Scala | 2,727 | 4,012 | 345 | 0 | 212 | 655 | 1,497 |
| CUDA | 2,317 | 2,190 | 2,317 | 1,045 | 129 | 49 | 2 |
| Robot | 2,091 | 2,128 | 2,091 | 0 | 1 | 0 | 38 |
| PHP | 2,002 | 2,834 | 1,496 | 0 | 359 | 76 | 1,191 |
| Tcl | 939 | 832 | 898 | 0 | 107 | 18 | 0 |
| GLSL | 403 | 217 | 403 | 116 | 186 | 37 | 0 |
| Clojure | 372 | 247 | 186 | 0 | 127 | 3 | 2 |

Smaller: Vue 904 and 904 (33 on another target), C# 113 to 141, Ruby 94 to 97, Groovy 39 to 91, Perl 30 to 38, Svelte 182 to 183, Bash 930 to 929, Lua 1 to 0. Identical in every call-family edge: Solidity (3,469), D (1,394), Haskell (625), Elm (400), Starlark, Jupyter, TOML, PowerShell, Nix, Dart, Jsonnet. OCaml, R, Objective-C, Pascal and assembly have no call edge in the 51: what the programme did to them is what their batches measured.

**No declared node has another stable id, name or kind** on the 51 repositories. Gone: one zstd table variable (batch 5g). New: 8 Groovy `file` nodes (batch 5d). One placeholder of an unresolved Robot call is named `:FOR` where it was `.FOR`, and its stable id follows; on vite one npm package node is TypeScript's where it was JavaScript's, and one is new (`@vitejs/test-nested-exclude`: two playground packages declare that name, and the import had been bound to the other one's file).

**Edges of other types** that differ, each read by example: Scala and Swift `contains`, C `dispatches_to` and `references` as their batches say; Kotlin `extends` 13 gone and 4 new, `implements` 16 and 26, `dispatches_to` 11 and 122 (a supertype written `Outer.Nested` reaches the nested type); C++ `dispatches_to` 90 and 70, Go 4 and 3, Swift 14 new, Python 1 new (the method index places a method in its own type); Java `uses` 242 gone and 59 new on jedis (a parameter typed `Builder` inside a class with a nested `Builder` had used the top-level `Builder`); JavaScript and TypeScript `imports` 142 retargeted on vite (above); Python `references` 6 gone on harbor (O4's imports).

**Judged on repositories the language's own batch had not measured** (a judge given call and target only, shuffled, not told which side a pair came from; 15 of each kind per language, drawn at the commit before the fallback fix and re-read at the last):

| | C++ | Go | Swift | TypeScript | Erlang |
|---|---|---|---|---|---|
| resolved before, not now (all, those repositories) | 9,388 | 2,222 | 2,117 | 746 | 164 |
| ... of 15: right before | 1 (and 3 whose call is on another target now) | 5 | 2 | 8 | 0 |
| other target (all) | 5,735 | 1,247 | 8,305 | 327 | 1,438 |
| ... of 15: wrong before, right now | 6 | 14 | 4 | 14 | 15 |
| ... right both times | 3 | 0 | 8 | 0 | 0 |
| ... right before, wrong now | 5 | 0 | 0 | 1 | 0 |
| ... wrong both times | 1 | 0 | 3 | 0 | 0 |
| new (all) | 9,840 | 902 | 5,498 | 5,866 | 46 |
| ... of 15: right | 14 | 10 of 10 that stand | 11 of 14 that stand | 15 | 15 |

- These agree with the pared rows except where said above. C++'s five right-to-wrong are overloads of one argument count that the argument's type tells apart (`makeConst`, `note`, `Compare`): the class batch 5d named (4 of its 15), unchanged. Its right losses are constructions written as declarations (`Builder builder(*getModule())`).
- TypeScript's eight right losses: seven are a call through an imported `const` that holds a function (nest's decorators, `export const Get = createMappingDecorator(..)`: 164 `import`-marked losses on nest alone), the shape batch 5e built, measured and withdrew because the taint pass and the I/O classification disagree on it; one is a tsconfig `baseUrl` import.
- Go's five right losses are batch 5b's classes (an interface method through a package variable, an embedded suite, the result of a call).
- Erlang's 1,438 retargets are arity: `ejabberd_auth:count_users(Host)` was bound to `count_users/2`.

**What the rollout rule becomes.** A pared set is chosen per language AND per layout: a manifest below the root, several manifests, a subtree analysed without its root, the test framework's macros, a workspace whose packages name build output, a script directory. The full pass found each of the four in one repository, and each was invisible in every pared pass because no pared repository had the layout. And a linker that reads what another linker guessed inherits the guess: the fallback flag existed so that consumers could filter on it, and the call pass, a consumer written after it, did not.

**Not checked.** The moved edges outside the samples. Java, Kotlin, PHP, Scala, Rust and C#, whose repositories in the 51 are the ones their batches measured, were not judged again. The 21,027 remaining `name` binds are O1's. The count of unresolved calls is inflated by a stub whose answer its caller already has an edge to: it is left standing, not marked superseded (found here, filed). Whether other languages' manifests below the root are read (Rust reads every Cargo target; Swift finds `Package.swift`) was not tested with a fixture per language. Analysis time was not compared.

## Open for the owner

**Ruled on 2026-11-29.** The owner ruled all four questions as recommended here. O1 (the name step is off for Swift and Lua) and O4 (option b) are built and measured: each question's last bullet says what was done. O2 (a field) is built. O3 (the fold) is ruled and built for the seven values whose edges keep their confidence; the other eight wait for confidence to follow the mark (O3's bullets). C's binds on a name one function holds were ruled apart, after a sample (O1's last bullet). Not ruled: any change of a stable id.

**A file compiled once per platform (owner, 2026-11-29).** A Clojure `.cljc` file is compiled for the JVM and for ClojureScript. A namespace it requires may be one file per platform (`log.clj` and `log.cljs`), and one alias may name another namespace in each branch of a reader conditional; the file's table bound such a name to nothing. The choice put: (a) bind both files' declarations (two edges: both are callees, one per build); (b) bind neither; (c) bind by a platform the run declares. Ruled: (a).

- *Built as one table per build.* `ImportScope.build_variants` holds one table per build of the file, where the builds do not read the same table. The file's own table holds what every build agrees on and answers first. A call it does not bind is asked of each build's table, and each gives one declaration or none, as any table does. A build reads its own branch of a reader conditional (the first whose feature is the platform's or `:default`, in written order: clojure.org's reader reference, read 2026-11-29) and loads its own platform's file.
- *Measured on four trees of metabase* (its `src`, its query processor, its `bin`, and the copy of `lib` + `util` + `legacy_mbql` that batch 5e measured): 465 `calls` edges gained (229 on the copy, where batch 5e counted 207 lost; 236 on `src`), none lost, none retargeted, no node changed. Every caller is a `.cljc` file. 443 targets are in `.clj` files and 22 in `.cljs` files; 419 are macros. 19 call sites carry an edge per build. On the 60 repositories of open question 3's measurement, mapped before and after: 596,076 nodes and 1,909,714 edges, no record differs (its one Clojure tree holds no `.cljc` file).
- *Judged.* A blind judge read 30 of the 236 edges gained on `src` and 6 controls whose target was a namesake in another namespace: 30 of 30 right, 6 of 6 controls wrong. Of the 30, 18 are right in both builds (a macro of a `.clj` file, which the ClojureScript side takes through `:require-macros`), 11 in the ClojureScript build alone and 1 in the JVM build alone.
- *Not built.* Two definitions of one name inside one `.cljc` file, one per branch of a reader conditional, still tie. A re-export that differs per build is not followed. A `.cljs` file's `:require-macros` is looked up in ClojureScript's load order, so a macro namespace that is a `.clj` file is not found for it. That ClojureScript loads `x.cljs` before `x.cljc` is not stated on the pages read. Kotlin multiplatform `expect` / `actual` and C definitions under `#ifdef` are the same question in other languages.

**O1. What a name-only bind becomes** (ruling 4's "then decide"). The sample: with several holders of the name, 57 wrong of 120; with one holder, 10 wrong of 96, nine of the ten being calls that leave the repository.
- (a) Several holders: unresolved, candidates kept. One holder: stays bound, marked `name`. *Recommended.* It removes the half-wrong population (19,823 edges in the eight sampled languages, about 11,000 of them wrong by the sample's rates) at the price of the right half of it, which the shared pass is then asked to win back with real evidence, language by language. It is ruling 3 applied where the measurement says a guess is being made.
- (b) As (a), and a single-holder bind is also refused when the call's own text points outside the repository (a receiver or qualifier bound by an import of an external module). This is where the nine-in-ten wrongs of the single-holder row live; it needs piece (b) and so arrives with each language's batch, not before.
- (c) Keep binding and lower the confidence of a `name` bind. Not recommended: the wrong edge stays in the graph, and a reader has to know to filter on a number to avoid following it. Which consumers (slice, dead-code, taint) filter on confidence today was not checked for this ADR.
- *Measured by the pilot (see the section above):* (a), with the part of (b) the call facts support, is what the pilot branch does for JavaScript / TypeScript and Rust; C# has no name bind at all. It is one linker (`single_holder_name`) to remove or to widen once this is decided.
- *Measured by batch 5a:* the name step is on for Kotlin (binds on calls nothing resolved before: 14 right of 15) and off for PHP, where it was measured on and bound calls on values a framework call returned (2 right of 15 new binds).
- *Measured by batch 5b:* on for Lua (12 right, 2 wrong, 1 not decidable of 15 binds read; the wrong ones are methods of third-party library objects) and off for Ruby (measured on: 7 right of 15), Go (12 of 15; no screen of the standard library's concrete methods) and Perl (it binds nothing there). So far: on for JavaScript / TypeScript, Rust, Kotlin and Lua; off for C#, Java, PHP, Ruby, Go, Perl and Python (no screen of method names; it bound nothing by name before).
- *Measured by batch 5d:* on for Swift (12 right, 3 wrong of 15 binds read by a blind judge: two enum cases built through an implicit member and bound to the one function of that name, one library method; 425 binds on two repositories) and off for C++ (measured on: 11 right of 15), Scala, Groovy and Objective-C (nothing for it to bind). Swift and Lua stood at 12 of 15 with the step on, Go at 12 of 15 with it off: the owner was asked where the line is (ruled below).
- *Measured by batch 5e:* off for OCaml, R, Robot, Clojure, Erlang and Elixir: none of the six screens its language's library, and it was not measured on. What they bound by name alone before (OCaml 8,299 of 9,172 resolved calls, Robot 2,091 of 2,091, R 843 of 843, Clojure 4,218, Erlang 112) is now bound on the language's rule or left open.
- *Measured by batch 5f:* thirteen analyzers of lang-extended1 bind by name and have no repository at hand to measure on (Apex, Circom, Fennel, Gleam, Hack, Haxe, Janet, Luau, Odin, Pony, Solidity, Verilog, V); Jsonnet and D were measured (33 of 88 and 34 of 84 name binds on a name several declarations hold) and not moved. For all fifteen, (a) applied in the shared resolver is the only step that does not need a repository per language.
- *Measured by batch 5g:* C keeps 17,798 binds on a name one function of the repository holds, in a file the caller's includes do not reach (of 32,732 resolved calls on eight repositories); CUDA 1,045 and GLSL 116. None was sampled apart: the judges read what MOVED. No screen of the C library is consulted for them beyond the existing rule that an included header's declaration outranks another file's definition.
- *Ruled (2026-11-29): twelve right of fifteen is a guess, and unresolved beats a guess.* The step is off for Swift and Lua (`swift._LIBRARY_NAMES_SCREENED`, `lua.LIBRARY_NAMES_SCREENED`, as C++'s and Go's switches are); it stays on for JavaScript / TypeScript, Rust and Kotlin. Measured on 18 repositories (the 9 of the end pass that hold Swift or Python, and 9 more): 1,779 Swift binds are gone (swift-nio 958, TCA 363, vapor 244, Alamofire 214) and 411 Lua binds (kong); nothing else of those languages differs. By the samples' rates about four in five of them were right. The analyzers that bind by name on their own, outside the pass, still bind a name several declarations hold: at most 1,021 of the 21,027 name-marked edges of the end pass (a count that takes functions and methods together), filed, not built.
- *Ruled (2026-11-29): the step stays on for C.* The 17,798 binds that batch 5g left unsampled sit in six repositories (redis 10,127, tmux 5,278, zstd 1,923, hiredis 356, swift-nio's C 88, whisper.cpp's Ruby binding 26). Thirty were read by a blind judge (redis 8, tmux 8, zstd 5, hiredis 4, the Ruby binding 3, swift-nio 2), with ten binds marked `same_file` or `import` mixed in as controls: 28 right, 1 that depends on the build platform (tmux's own `strlcpy`, linked only where the C library has none), 1 wrong (swift-nio: POSIX `close` bound to an interposer of a test template); the ten controls right. Both that are not right are C-library names the repository also defines. No screen of C-library names is built: it needs a verified list of them.
- Whether (a) is applied in one PR across all analyzers (a refusal in the shared lookup; it moves about 20,000 edges at once, before any language has the pass to win them back) or per language in its batch is part of this decision. Recommended: per batch, so that each language's edges move once.

**O2. `resolved_by`: a field of `Edge`, or the `meta` key it is today.** ADR-0024's fold-residue rule 3 promotes a key written by two or more producer modules to a field; this one is written by about 90. `call_construct`, written by 25, was left in `meta`. Every creation site passes it as a keyword to `Edge.create`, so no producer changes either way; the schema does (a field is an addition: patch under the 0.x rule). Recommended: a field, in the step 4 PR, when the first reader (the magnet detector, WI-topit) starts to depend on it.
- *Ruled (2026-11-29): a field, and built.* `Edge.resolved_by`, on a new closed axis (`resolved-by`, the values of `hypergumbo_core.resolved_by`). The JSON form writes it inside `meta`, as it writes `evidence_type`, so a map is what it was edge for edge and `SCHEMA_VERSION` does not move; a top-level key would have removed a documented one. `Edge.from_dict` lifts the key onto the field; a `meta` dict that carries it is refused. It stays a per-call-site fact: when the call sites that collapse into one edge disagree the field is null and `meta["resolved_by_values"]` lists them, by the rule every per-call-site key follows. A `meta` dict assigned after creation can no longer drop the mark, which two linkers had done.

**O3. Folding the receiver-flavoured `evidence_type` values into `ast_call` plus the mark** (ADR-0028's own direction: `evidence_type` names the pathway by which the analyzer concluded the edge exists, and call variants collapse to `ast_call` with the residue in `meta`). Confidence is derived from the evidence type's band (ADR-0039), so a fold moves published confidences on every edge that carries one of the fifteen values. Recommended: fold per language in its batch, with the band chosen so that a `receiver_type` or `own_type` bind does not lose confidence and a `name` bind does not gain any; the per-value table is in audit-findings 0030.
- *Ruled (2026-11-29): fold only the values whose edges keep their confidence; built for seven of the fifteen.* Read against the confidence code, the recommendation above could not be met by a relabel alone: an analyzer edge's confidence is derived from its evidence type's band (ADR-0039), `ast_call`'s band tops at 0.85, and four of the values derive above it (`ast_method_this` and `ast_static_call` 0.95, `ast_call_this` and `ast_method_this_property` 0.90), two at 0.80 (`ast_call_extension`, `ast_call_ufcs`), and an unresolved `ast_method_inferred` edge sits at 0.70 against `ast_call`'s 0.40. The owner chose the fold that moves nothing over a base per mark on `ast_call` (which also raises the edges already spelled `ast_call` with those marks: 12,644 `own_type` and 580 `receiver_type` on the 51 end maps).
  - Folded into `ast_call`, the mark saying the rest: `ast_call_type_inferred` (the inherited-calls linker, Rust, Solidity), `ast_method_type_inferred` (JavaScript / TypeScript), `ast_call_inherited_method` and `ast_call_inherited_field` (the linker), and `ast_call_inherited` where the linker wrote it. A linker's stated confidence is judged against the linker range, so the linker's 0.90, 0.85, 0.80 and 0.70 stand under the new label; the analyzer sites derived 0.85 before and derive 0.85 now. The linker's `uses` edge from a caller to a type whose method it could not find is `ast_call` too, with no mark: nothing was chosen.
  - Out of the registry with them: `ast_call_static`, `ast_call_this_property` and `ast_call_namespace`, which no source file produced. Audit 0004's six rows are FOLD; schema 0.23.0 (documented values removed).
  - Not folded, waiting for confidence to follow the mark (WI-bakiv): the seven values named above and Solidity's `ast_call_inherited` (an analyzer's stated 0.90). So `ast_call_inherited` now means "Solidity's inherited call" and nothing else. WI-gilip stays open for the eight.
  - The receiver-blind magnet check now asks the mark first (`receiver_blind_magnets.MARK_IDENTIFIES_TARGET`: `receiver_type`, `own_type`, `qualified` and `semantic_backend` say the target's type was established). Without that the folded edges would read as bare `ast_call` binds and a typed bind to a method named `Close` or `Parse` would be demoted.
  - Measured on 60 repositories (the 51, and kong, pandoc's Lua engine, python-dependency-injector, django, h5py, httpx, meson, mitmproxy, poetry), each mapped with the code before and after: 596,076 nodes and 1,909,714 edges; 125,680 edges changed label (76,815 `ast_call_type_inferred`, 30,936 `ast_call_inherited`, 10,662 `ast_call_inherited_field`, 7,212 `ast_call_inherited_method`, 55 `ast_method_type_inferred`); with the label rewritten on the before side, 0 node records and 0 edge records differ, 0 edge ids differ and 0 confidences differ; Solidity's 559 `ast_call_inherited` edges are unchanged. The magnet check's new rule therefore changed no edge there either: on these repositories no edge already spelled `ast_call` with one of the four marks was being demoted. Not checked: a repository where one is.
  - Two rows of audit 0030's per-value table were wrong against the code and are corrected there: PHP's `ast_static_call` is written for `self::` / `static::` (`own_type`, not `qualified`), and JavaScript's `ast_method_this_property` is a call on the property's type (`receiver_type`, not `own_type`).

**O4. A Python import that works only because of how the program is started.** `import base` of a sibling module in a directory that is a package (the runner sets `PYTHONPATH`), or `from utils.misc import x` under the directory of a script that is also a package. The analyzer binds an import to the file its modelled `sys.path` gives (the script's or pytest's directory, pytest's configured `pythonpath`, the source roots, the file's own `sys.path` edits) and nothing in these files says what is on the path. Before this programme a unique dotted-suffix match bound them: 350 right calls on harbor are unresolved now, 0 on fastapi and flask-restful.
- (a) Leave them unresolved.
- (b) A module that no modelled entry holds, that is not a standard-library module and not a declared dependency, is asked of the importer's ancestor directories, nearest first. *Recommended, measured and judged before it is kept.* The hazard is an undeclared library whose name a nearby file shares.
- (c) (b) for the importer's own directory only.
- *Ruled (2026-11-29): (b), kept after it was measured and judged.* `py._ModuleFiles` asks the importer's own directory and each directory above it, nearest first, when no modelled entry holds the module and its top-level name is neither the standard library's nor a declared dependency's (the `pyproject.toml` tables; `requirements.txt` and `setup.py` are not read, so a repository without a `pyproject.toml` has only the standard-library screen). On the 18 repositories: 558 new binds, none lost, none on another target: harbor 342 (each one a call the end pass had lost; 9 of those stay unresolved, 6 of them under `tests/robot-cases/Group3-Upgrade`), python-dependency-injector 167 (its tests import `samples.*` from a directory a `conftest.py` puts on the path), mitmproxy 44, meson 4, httpx 1; none on django, fastapi, flask-restful, poetry, h5py and zstd. A judge given call and target only read 30 of the new binds, one per importing directory and target file first, mixed with 10 binds that had not changed: 30 of 30 right, 10 of 10 right. For each the judge found how the repository starts the code (a Dockerfile's working directory, a `sys.path` edit in another file, a `conftest.py`, a README's run command, a `PYTHONPATH` in a build file): the rule reads none of these and agreed with all of them. Not checked: a repository where an undeclared library shares a name with a nearby file; the 528 new binds outside the sample.

## What the end state did to two consumers (measured 2026-11-29)

The owner asked whether answers built on the call graph got better, worse or stayed as they were, and ruled that only "worse" would stop the programme. One variable: the consumer code of one commit (dev `c2585a3f0`) read the map of each of the 51 repositories from the start of the programme (after #2393) and from its end. Only answers that differ were judged, from source, by blind judges; sample sizes and bars were written down before any sample was drawn (a two-sided sign test at 5%), at most six items per repository.

- `dead-code-maybe`: 3,697 of 124,454 answers differ (2,833 functions are candidates at the start only, 864 at the end only). Sixty judged: the end map right 40, the start map right 20. Better (bar 39). Of 44 candidates the end dropped, 40 are live. Of 16 the end added, all 16 are live: the command reads an unresolved call as no call, so a refused guess turns its target into a candidate (WI-foliz; four of the 16 are WI-motop's C calls into a header's functions).
- `verify-claims` flows (the seven generic taint claims of `docs/example-claims/`): 225 flows differ on 14 repositories (149 at the start only, 76 at the end only); all 53 that the cap leaves were judged: the end map right 37, the start map right 8, 8 undecided. Better (bar 35). Of 30 flows the end dropped, 26 are chains with a hop that is not a call and 4 could not be settled; none is real. Of 23 the end added, 11 are real, 8 broken, 4 not settled; for two of the 8 the broken hop was looked up and is the same edge in both maps.
- Not measured: slices as such, sketch ranking, the coverage estimate, any repository outside the 51. The start maps load under a newer schema patch version (0.22.1 read by 0.22.3).

## Consequences

- Call edges will be removed. Under O1(a) the largest single movement is the multi-holder `name` population. Every rollout PR reports resolved edges lost and gained, by mark.
- "Resolution certainty lives in `confidence` and `evidence_type`" (ADR-0037 ruling 3) becomes: the grade lives in `confidence`, what scoped the choice lives in `resolved_by`, and `evidence_type` keeps to the pathway (ADR-0028). ADR-0037's other rulings are untouched: `is_resolved` still means an in-repository target, decided once at finalize.
- ADR-0007's phases 1 and 2 (extract an alias map, pass a path hint) stay the implemented behaviour of every language until its batch lands; no new analyzer is written to that pattern.
- ADR-0029's linker is the precedent and a component: piece (a)'s owner lookup is its hierarchy walk.
- Analyzer files were expected to shrink (name tables, hint plumbing and later variable tables moving out), with net lines on the scoreboard so that this is checked and not assumed. Checked on the pilot: they did not (§"Not decided here, and not known", Effort).
- Languages outside the fixture's 17 get the mark (done) and move to the pass only where a probe shows guessing.

## Not decided here, and not known

- The "unresolved" columns of this document's tables count a call the name step bound twice. The single-holder linker is not granted the right to mark the stub it answers as superseded (`supersedes_consumed_stub`), so the stub stands beside the bind: when the step went off for Swift and Lua, 2,190 resolved edges went and the unresolved counts did not move. On the end pass that is about 14,600 calls (JavaScript 5,796, TypeScript 4,060, Swift 1,779, Rust 1,585, Kotlin 1,271). Whether a name bind should supersede its stub was not decided.
- The cause of each guess outside Rust was read in the code during the stamping (the route lists are WI-kanak, WI-hubaf, WI-zibis, WI-mapas, WI-fatad, WI-suhol, WI-bujih, WI-giroz), not traced by experiment.
- Overloads. Thirteen of Swift's 22 wrong sampled edges are the right type and the wrong overload (WI-hinos). The pilot did not decide it: its three languages include one that overloads (C#: 9 of 30 sampled moved edges land on the wrong overload of the right type), and the two linkers that bind a typed call disagree (one keeps whichever overload its index held last, the other withholds on two). A call fact for it (the argument count at least) and one rule belong to the batch that brings Java, Kotlin and C++.
- Dynamic receivers. Where no origin types the receiver, the pass has no more to go on than the analyzer has today; O1 decides what is published for them.
- Linkers that bind by name across languages (the Lua FFI second phase, WI-patin; the Solidity ABI linker, WI-kabin) are outside the pass and are counted by the same mark.
- Effort. The pilot: 44 commits on one branch; eight worker rounds for three languages (C# four, the others two each) beside the shared layer; `csharp.py` 2,901 to 2,961 lines, `rust.py` 5,399 to 5,552, `js_ts.py` 9,287 to 9,601. The analyzers did not shrink: what they stopped doing (name tables, by-name routes) is smaller than what they now state (import tables, declared types, facts).
- A second judge per language, and languages outside the eight sampled.

## References

- Owner rulings and the plan: `~/hypergumbo_lab_notebook/shared_resolution_design_11242026.md`.
- Audit-findings 0030 (how a call's target was chosen); `hypergumbo_core/resolved_by.py`.
- The fixture: `packages/hypergumbo-lang-mainstream/tests/_call_matrix_fixture.py`, `test_call_resolution_matrix.py` (PR #2394).
- The census: `~/hypergumbo_lab_notebook/resolution_mark_11252026/census_full_final.md`. The sample: `~/hypergumbo_lab_notebook/sample_11252026/results.md`.
- ADR-0006 (variable types), ADR-0007 (import tracking), ADR-0024 (axis template, fold-residue rule 3), ADR-0028 (evidence type), ADR-0029 (inherited-call linker), ADR-0037 (edge resolution), ADR-0039 (confidence).
- INV-jutog (a resolved call's destination depends on declaration order), WI-pitok, WI-topit, WI-gilip, WI-tihup, WI-mobih.
