<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# 0031 — What a stub says about its receiver: where it came from, what type it has, in nine keys

```yaml
kind: concept_leak_pairs
date: 2026-12-03
pinned_tree: c5fa60352
trigger: owner ruling 2026-12-02 on the step 1 design review (concept audit of the receiver keys before the first design commit), and the cadence reminder (584 commits against a threshold of 72)
outcome: confirmed (the origin question has five partial homes; the type question has one; four keys are a third thing, the call site's lexical position)
reviewed_against: [ADR-0024, ADR-0029, ADR-0058, ADR-0064, audit-findings 0012, audit-findings 0030]
owner_rulings: 2026-12-02, one nested `receiver_origin` fact and one per-argument list on a stub (quoted in ADR-0064 §"Step 1 after the rollout"); none yet on the folds proposed below
filed: none (the folds ride with each language's step 1 commit; the two defects below are stated here and built in step 1's first PR)
referenced: [WI-hugir, WI-tosut, INV-jutog, WI-sisam, INV-vukiv, WI-supat]
```

## Suspicion

The keys a call stub carries about its receiver answer three questions under one word: where the receiver
expression CAME FROM (its origin), what TYPE the analyzer concluded for it, and where the call site SITS. A new
`receiver_origin` key would be a sixth home of the first question unless it takes over the others.

Falsifiable: the inventory could have shown one key per question and one writer vocabulary. It did not.

## Inventory (dev c5fa60352)

Writers and readers are source files that write or read the key, counted by `meta` kwarg, dict-literal key and
subscript assignment (the playbook's Step 4.5 shapes; no f-string or computed key of these names was found).

| Key | Question | Writers | Readers | Merged per call site |
|---|---|---|---|---|
| `receiver_type_hint` | type | 23 analyzers and linkers | `inherited_calls`, `receiver_type_dispatch`, `method_call_recovery`, `owner_ancestry`, py, js_ts | no |
| `receiver_type_id` | type (its identity) | py, `inherited_calls` | `inherited_calls`, `owner_ancestry` | no |
| `receiver_produced_by` | origin: the result of calling F | py | `method_call_recovery` | yes |
| `receiver_builtin_value` | origin: a builtin value | py | `method_call_recovery` | yes |
| `inherited_field_receiver` | origin: a field of an ancestor | py, java, `make_unresolved_edge` | `inherited_calls` (Site 3) | no |
| `super_receiver` | origin: the parent | 15 analyzers | `inherited_calls`, `method_call_recovery` | no |
| `receiver` (label) | origin shape, and on resolved edges an outcome (audit 0030, pair 3) | go, ruby, rust, csharp, swift, solidity | `receiver_blind_magnets` (resolved edges), `method_call_recovery` (`field_chain` only) | no |
| `qualifier` | origin: a named owner | 30 analyzers | `inherited_calls`, `single_holder_name`, cpp, js_ts | no |
| `enclosing_class`, `enclosing_class_id` | position: the type the call is written in | 20 analyzers / 5 | `inherited_calls`, `owner_ancestry`, py, js_ts | no |

Which keys an unresolved `calls` edge carries, by the stub's language, counted on eleven maps
(`survey --no-sketch-fan-out --no-handler-slices`) made on 2026-12-02 and -03 at this tree or within three pull
requests of it, none of which changes a receiver key on a `calls` stub. The first three rows are one tree each;
the others count a language across the eight remaining maps (sherpa-onnx csrc, binaryen src, grpc src/cpp, nest
packages, knex, Polly, postal, ripgrep):

| Tree (language) | Unresolved calls | no receiver key | `receiver_type_hint` | `enclosing_class` alone | `qualifier` | other |
|---|---|---|---|---|---|---|
| okhttp (kotlin) | 34,614 | 15,175 | 9,532 | 8,632 | 1,201 | `super_receiver` 74 |
| jedis (java) | 56,416 | 6,595 | 20,353 | 15,446 | 2,830 | `inherited_field_receiver` 11,090; `super_receiver` 74; hint AND inherited field 28 |
| fastapi (python) | 6,058 | 2,415 | 70 (with `receiver_type_id`) | 16 | 538 | `receiver_produced_by` 2,779; `receiver_builtin_value` 183; `super_receiver` 43; inherited field 14 |
| cpp | 46,321 | 16,909 | 15,743 | 8,683 | 4,986 | none |
| javascript and typescript | 36,351 | 31,571 | 3,796 | 635 | 315 | `super_receiver` 34 |
| csharp | 19,099 | 7,333 | 4,369 | 787 | 6,594 | `super_receiver` 16 |
| rust | 5,445 | 2,712 | 1,709 | 0 | 1,024 | none |
| ruby | 6,130 | 3,931 | 140 | 1,492 | 96 | `receiver` = `constant_external` 466; `super_receiver` 5 |

Two things the table shows. The key sets are disjoint in practice (one stub, one answer; the 28 jedis stubs are
the exception). And "no receiver key" is the population step 1 is for: 44% of okhttp's Kotlin stubs, 12% of
jedis's.

## The four tests

T1 property derivability, T2 apex/peer, T3 construct vs relationship, T4 mechanism vs category.

| # | Pair | T1 | T2 | T3 | T4 | Verdict |
|---|---|---|---|---|---|---|
| 1 | `receiver_produced_by` (py) × the ADR-0064 origin "result of calling F" | no | no | no | no: one fact, a Python-only spelling that carries F's short name and nothing of F's own receiver | FOLD into `receiver_origin` when Python adopts it. It is the commonest Python receiver fact (46% of fastapi's stubs), so the origin key is not new to the linkers: `method_call_recovery` already reads it |
| 2 | `receiver_builtin_value` (py) × an origin | no | no | no | no: an origin whose value is "no declared type can be this" | FOLD into `receiver_origin` (kind: a builtin value), with pair 1 |
| 3 | `inherited_field_receiver` × an origin "field" | no | no | no | **fires**: the key names what the linker must do with it (walk the ancestors for the field's type), not what the expression is | KEEP WITH A TRIGGER: it folds into `receiver_origin` (kind: a field, by name) when the origin's field kind is built for a second language. Until then it has two writers and one reader that agree |
| 4 | `super_receiver` × an origin "the parent" | no | no | no | no | KEEP. A boolean beside `enclosing_class`, written by 15 analyzers through one helper argument, read by two linkers. Restating it inside `receiver_origin` would give one fact two homes |
| 5 | `qualifier` × an origin "a named owner" | no | no | no | no | KEEP, for the reason of pair 4: a declared ADR-0064 fact with one writer discipline. `receiver_origin` does not restate it |
| 6 | `receiver` label on a stub: `bare`, `self`, `generic`, `field_chain`, `external`, `constant_external`, `stdlib` × `receiver_origin` | no | no | **fires**, as audit 0030 pair 3 found: `bare`, `self`, `generic`, `field_chain` are an expression's shape; `external`, `constant_external`, `stdlib` say where the owner was NOT found | no | The shape values FOLD into `receiver_origin` per language as it adopts the key (`field_chain` has a reader and moves with it). `constant_external` stays until Ruby's batch: it is the only label on a stub in the maps above, and nothing reads it there |
| 7 | `receiver_type_hint` × `receiver_origin` | no | no | no | no: the type concluded against where the value came from | KEEP both, and DOCUMENT the boundary: a stub carries the hint when the analyzer concluded a type from its own file, and an origin when it did not. They are alternatives on one stub, not companions; a stub with both would be pair 8's defect again |
| 8 | `receiver_type_hint` × `inherited_field_receiver` on one stub (jedis: 28) | no | no | no | no | DOCUMENT: Site 3 is tried first and the hint is not read (`inherited_calls` dispatch order). Two answers to "what is the receiver" on one stub; which is right for the 28 was not read |
| 9 | `enclosing_class` / `enclosing_class_id` × the receiver keys | no | no | no | no | KEEP: not a receiver fact. It says where the call is written, and is what a bare, `self` or `super` call needs. Named here because the measured key sets treat it as the bare-call answer |

## Silent defects found

1. **A stub that stands for several call sites states one site's receiver facts.** `receiver_type_hint`,
   `qualifier`, `enclosing_class`, `inherited_field_receiver`, `super_receiver` and `argument_count` vary by call
   site and are not declared `per_call_site` (`axis_meta_keys`), so the fold keeps the first site's value and
   marks nothing (INV-vukiv's shape). Seen: a C++ function that writes `A y;` and `A z("n");` has one stub with
   `argument_count: 0`. Upper bound, stubs standing for several sites that carry the key: jedis 20,911 with an
   `argument_count`, 4,397 with a `receiver_type_hint`, 6,185 with an `inherited_field_receiver` (of 56,435);
   okhttp 7,759 / 1,840 / 7 (of 35,503). How many of those sites disagree was not counted. The linkers run
   before the fold and see every site, so no bind is affected; the written map is. (A run that merges two
   producers folds the edges both hold before the linkers, `merge_producers` §11; there a linker does read a
   folded stub.) Python's two keys are
   declared per call site and do carry `_values` (fastapi: 28 and 3).
2. **The registry text of two keys is not what the producers do.** `receiver` lists C++ as a producer (no C++
   site writes it now) and omits Solidity (`solidity.py:1418`). `receiver_type_hint` is described as an inferred
   type, "e.g. an external constructor's return type"; 23 producers write a type as the source spells it, type
   arguments kept (ADR-0064).
3. **One word, two containers.** `receiver` is also a boolean inside a `meta["parameters"]` entry
   (`overload_arity.py:205`, read at `:240`; `csharp.py:543`): the `this` parameter of an extension method. It
   never meets the edge label, and a grep for the key finds both.

## Adjacent, swept

- `resolution_quality`: audit 0030 pairs 2, 4, 5, 6; nothing new here.
- `argument_count`: a per-argument fact's parent. Defect 1 applies to it. The per-argument list ruled on
  2026-12-02 (labels, types) must be declared `per_call_site` from its first commit.
- `call_construct`: `method` on every stub with a receiver in the maps above; it says a receiver exists and
  nothing about it. No leak.

## What step 1 builds on this

- `receiver_origin` is written only on a stub that carries none of `receiver_type_hint`, `qualifier`,
  `super_receiver`: the "no receiver key" column, where the analyzer saw a value and concluded no type. One
  nested value: the kind (the result of a call, a local bound to one, a field whose initializer is a call, a
  builtin value), and for a call its callee as a stub would state it (name, and that call's own qualifier,
  hint or origin). Declared `per_call_site`.
- The first shared commit of step 1 declares `receiver_type_hint`, `qualifier`, `enclosing_class`,
  `inherited_field_receiver`, `super_receiver` and `argument_count` per call site, or says for each why the
  first site's value is the edge's (defect 1), and corrects the two registry texts (defect 2).
- Python's two keys fold when Python adopts the origin (pairs 1, 2); the label's shape values fold per language
  (pair 6).

## Not checked

- Go, Swift, Scala, PHP, Dart, Groovy, Lua and Perl stubs: no map of them was read for the census.
- How many multi-site stubs hold sites that disagree (defect 1 is an upper bound).
- Whether any reader outside this repository keys on `receiver_produced_by` or `receiver_builtin_value`.
- The 28 jedis stubs of pair 8.
- `receiver` on RESOLVED edges: audit 0030's ground, not re-read.
