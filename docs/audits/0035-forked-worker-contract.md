<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# 0035 — The forked-worker contract: three names for a file's additions, and one method that also decides whether Pass 2 forks

```yaml
kind: concept_leak_pairs
date: 2026-12-20
pinned_tree: 82d88b3ef
trigger: the cadence reminder (695 commits against a threshold of 72); the owner asked for the audit and left the domain to the agent, which chose the forked-worker contract, the subject of most commits since audit 0033 (24 branches that run analyzer passes in forked workers)
outcome: partially confirmed (the opt-in to a forked pass is spelled four ways and one reader enumerates three; "Pass 1 keeps nothing" is spelled with the flag that says it declares state; the "additions merged in file order" concept has three names that differ for real reasons; no defect live today)
reviewed_against: [audit-findings 0033, docs/surveys/analyzer-pass-state.md]
owner_rulings: none
filed: [WI-bulat]
referenced: []
```

## Suspicion

The forked-worker contract has five names (Pass-1 state, Pass-2 facts, Pass-2 file tables, a file's
effects, shared-back tables) for what may be only two things: what a file adds to run-wide data,
merged in file order, and what one pass hands the next.

Falsifiable: refuted if each name answered a question no other name answers, and every reader that
asks "does this analyzer fork" read one predicate. The first half held for the additions; the
second half failed.

## Method

Read by the orchestrator on dev 82d88b3ef: the contract's definitions (`analyze/base.py` 6300-6440,
the Pass 1 and Pass 2 fork decisions at 7050-7060 and 7150-7165, `forked_workers.py`,
`parallel_parity.opted_in`), every analyzer's declarations (a script over
`packages/hypergumbo-lang-*/src`), and the bodies of the 20 hand-written `merge_pass1_state`.
The producer trace (Step 4.5) also ran at run time: `parallel_parity.tree_sitter_analyzers()` gives 105
analyzer classes, inherited flags included; all 105 are `opted_in` (51 + 22 + 32), 23 opt into a forked
Pass 2, and none of the 23 is outside `opted_in`. The only dynamic setter of a flag is `parallel_parity`'s
trial mode (`parallel_parity.py:257`). No survey was run: the question is what the declarations say and who reads them, not what an
analysis produces.

## Inventory (dev 82d88b3ef)

| Name | What it is | Declared by |
|---|---|---|
| `keeps_no_pass_state` | flag: nothing kept between files, both passes may fork | 51 analyzers |
| `declares_pass1_state` | flag: Pass 1 only adds to state it declares; Pass 1 may fork | 22 analyzers |
| `fresh_pass1_state` / `merge_pass1_state` | the Pass-1 state a worker fills, added to the run share by share in file order | 20 analyzers (3 to 21 lines each) |
| `pass2_facts()` | what Pass 2 reads, as one bundle; `None` keeps Pass 2 serial | 17 analyzers override it |
| `extract_file_edges` / `merge_file_effects` | a file's Pass-2 additions ("effects"), folded in file order | the base defaults, and analyzers with own effects |
| `pass2_file_tables` | names the `self` containers Pass 2 only adds to; the base makes their additions the file's effects | 6 analyzers, every one an import table keyed by the file's path |
| `own_loop_in_workers` | flag: an own loop shares its files with `files_in_workers`; nothing declared to the base loop | 32 analyzers |
| `forked_workers.share_back` | a module-level add-only table whose child additions are sent to the parent | core only (module sets, the kept-work registry) |
| `forked_workers.before_fork` | a memo filled in the parent before forking | core only |

## The four tests

| Pair | 1 derivable | 2 apex/peer | 3 construct vs relationship | 4 mechanism vs category | Verdict |
|---|---|---|---|---|---|
| P1 `merge_pass1_state` x `merge_file_effects` x `share_back` | partly: the pass and the scope are where it is called | no | no | no: all three name the category "a file's additions, folded in file order" | DOCUMENT |
| P2 `declares_pass1_state` x `pass2_facts() is not None` | no | yes: `None` and an empty bundle both mean "no facts"; only one forks | no | yes: whether a pass forks (a mechanism) rides on what Pass 2 reads (a category) | DEPRECATE (the opt-in by return value) |
| P3 `keeps_no_pass_state` x (`declares_pass1_state` + empty facts) | yes: a shorthand for both | no | no | no | KEEP WITH A TRIGGER |
| P4 `own_loop_in_workers` x the base-loop flags | no: it declares nothing to the base loop | no | no | no | KEEP WITH A TRIGGER (joins P2's one predicate) |
| P5 `pass2_file_tables` x effects | yes: a declarative case of effects | no | no | no | KEEP WITH A TRIGGER |
| P6 `declares_pass1_state` x "Pass 1 keeps nothing" | no | yes: the flag that says a pass declares its state also says it has none | no | no | DEPRECATE (folds into P2's per-pass predicate) |

**P1.** The three differ for real reasons: Pass-1 state is merged per worker share (a run of
consecutive files), Pass-2 effects per file (so a file that fails is recorded as a serial run
records it), and `share_back` tables live at module scope, outside any analyzer. What they share is
the rule that matters for parity: the merge must apply the serial write's own rule per table. Erlang
and Nim merge with `update` (the last writer wins, as their serial assignment does); Scala keeps the
first writer for element types and type contexts with `setdefault`, as its serial Pass 1 does. Nothing
says so in one place. Document it beside `merge_pass1_state` and `merge_file_effects`.

**P2.** Pass 1 forks when a flag says so (`base.py` ~7055). Pass 2 forks when `pass2_facts()`
returns anything but `None` (`base.py` ~7150-7165), and the base default returns an empty bundle
when `keeps_no_pass_state` or `pass2_file_tables` is set. So one method answers three questions:
what Pass 2 reads, whether Pass 2 forks, and (in Bash, which keeps no state) where to build a memo in
the parent before Pass 2 forks, the job `forked_workers.before_fork` does elsewhere.

**P3.** `keeps_no_pass_state` also carries a claim no derivation can make: `parallel_parity` found
the forked output equal to the serial one. Trigger: an analyzer that sets it AND declares state
(`fresh_pass1_state`, `merge_pass1_state`, `merge_file_effects` or `pass2_file_tables`). Checked: none
does. Bash overrides `pass2_facts`, but only to warm a memo (above). Watcher: WI-bulat's predicate
test.

**P4.** Trigger: a fifth way to fork. Watcher: the single predicate WI-bulat asks for.

**P5.** `merge_file_effects`' default folds the named containers with `update` / `extend`, the last
writer winning. That is the serial result only for a table written once per key per file. All six
named tables are import tables keyed by the file's path and written by assignment (clojure, ocaml,
erlang, groovy and perl `_import_scopes`; elixir also `_pending_registration_contexts`). Trigger: a
container written with `setdefault`, or keyed by something two files share, named in
`pass2_file_tables`. Watcher: none automatic. `parallel_parity` catches it only when its fixtures
write one key from two files.

**P6.** OCaml and Groovy keep nothing in Pass 1 and only add their import table in Pass 2. They
cannot say `keeps_no_pass_state`, which also promises that Pass 2 adds nothing, so they set
`declares_pass1_state` and declare no state: `fresh_pass1_state` and `merge_pass1_state` keep the
base defaults (`None`, nothing to add). The output is right, since nothing is kept, but the flag
says the opposite of what they mean, and the base docstring of `fresh_pass1_state` calls the
default right only for `keeps_no_pass_state`. 22 analyzers set the flag; these 2 implement no merge.
Fixed by the per-pass predicate of WI-bulat ("Pass 1 forks" with nothing to merge).

## Silent defects

One near-defect, none live. `parallel_parity.opted_in` (`parallel_parity.py:431`) decides which
analyzers the parity check and the per-package parity tests cover, and reads three flags
(`keeps_no_pass_state`, `declares_pass1_state`, `own_loop_in_workers`). It does not read the fourth
spelling, a non-`None` `pass2_facts()`. An analyzer that opted into a forked Pass 2 alone, by
overriding `pass2_facts` or naming `pass2_file_tables` without a Pass-1 flag, would fork in every
run while the parity check skipped it. Today every one of the 23 analyzers that opt into a forked
Pass 2 also sets a Pass-1 flag (22 `declares_pass1_state`, Bash `keeps_no_pass_state`), so none is
skipped. Filed: WI-bulat (one predicate for "this pass forks", read by both the loop and
`opted_in`).

## Adjacent, swept

- **"effects"** elsewhere in source means unrelated things (OCaml effect handlers, sanitization
  effects in function summaries, an edge's access effect). None is an identifier the contract
  shares. Keep.
- **"memo"**: in `forked_workers` (a memo filled in a child is lost with it), in `pass2_facts`' third
  promise (whatever else Pass 2 changes is a memo, computed again with the same answer) and in
  `discovery.run_memo`, it means one thing, a cache whose loss costs time and never output. Keep.

## Not checked

- Whether the 20 hand-written `merge_pass1_state` bodies each apply their serial write's rule for
  every table. Two were read in full for the rule (Scala, Nim) and two for shape (Erlang, F#); the
  rest were counted. `parallel_parity` is the check that covers them, as far as its fixtures go.
- The own-loop analyzers' merges (32), which run outside the base loop's methods.
