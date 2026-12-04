<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Closure-Evidence Discipline Playbook (WI-dafun)

**Rule, in one line:** when you resolve (`satisfied` / `done`) a tracker item
whose *statement* describes runtime/user-facing **behavior**, the resolution
rationale MUST cite **behavioral evidence** — never a proxy metric alone.

This guard exists because a green internal-validator count was once accepted as
proof that user-facing behavior was fixed, and it wasn't.

## The failure this prevents

`INV-nufob` was false-satisfied on 2026-06-01: it was closed on a *proxy
metric* ("self-analysis at 0 `verdict_enum` violations") plus an *adjacency
claim* (credited the sibling `INV-mofih` `ClaimVerdict.inconclusive` fix), while
its actual behavioral invariant — the `verify-claims --taint-sources /
--taint-sinks / --taint-sanitizers` loader must **error**, not silently
confirm, on bad input — stayed **violated** until the v6.0.0 step-1
re-verification caught it (fixed in PR #4152). A sibling-closure audit over all
resolved items found the proxy-closure *pattern* recurs (a small number of pure
proxy closures; `INV-nufob` was the only one that hid a live regression). The
root cause: nothing required that a behavioral-invariant closure cite
behavioral evidence. This is the same false-all-clear pathology as `META-fimas`
/ `validator-false-all-clear`.

## What counts

**Behavioral statement** (the item is in scope for this rule): the statement
describes a runtime/user-facing observable — a CLI exit code, stdout/stderr,
a "silently accepts/rejects/confirms" claim, an error/traceback, or a named
subcommand's behavior.

**Behavioral evidence** (REQUIRED in the closure rationale): at least one of —
- a **live repro**: the command you ran plus the observed result (exit code /
  `rc=2`, the stderr line, the stdout shape), ideally in a fenced code block;
- a **production-path test**: a test that exercises the real user-facing code
  path (not just an internal helper) and the assertion it now makes;
- a **before→after ratio** on the real artifact (`4170/5886 → 0/5886`);
- a documented **static code audit** of the production path when a runtime
  repro is genuinely impossible — stated as such, with the file:line trace.

**Proxy metric** (may SUPPLEMENT, never SUBSTITUTE): an internal validator
count or class — "N violations", "validator clean", "self-analysis at 0",
"`spec_validator` reports 0", "`verdict_enum` validator enforces the branch" —
or an **adjacency claim** ("closed by `<sibling>`'s fix"). These describe the
machinery, not the behavior. A green validator can be green because the
validator doesn't check the thing that's broken (the `INV-nufob` case exactly).

## The procedure at closure time

1. **Re-run the item's OWN filed repro.** Most behavioral items were filed with
   a concrete repro (a command + the bad observed behavior). Run it again. If
   the bad behavior is gone, paste the new observed result into the `--note`.
   If it isn't, the item is not done.
2. **Write the rationale with behavioral evidence first**, proxy metrics second
   (if at all). `scripts/tracker update WI-foo --status satisfied --note "Repro:
   <cmd> now exits rc=2 with '<stderr>' (was: silently confirmed). PR #NNNN.
   [optional] validator also clean."`
3. **Never** close a behavioral item on `validator clean` / `closed by sibling`
   alone.

## What a closure covers

A closure claims what the record shows and nothing wider, and the fix matches
the extent the item describes. The filing rule that makes this decidable is
"Filing a defect item" in `structural-fix-scope-expansion-protocol.md`. The
rule exists because closures claimed a family while fixing one member, and
fixes were offered that passed the filed repro by naming it.

**Close condition**, in order of precedence:

1. a condition the owner ruled for this item;
2. the item's `CLOSE WHEN:` line or written closure criterion;
3. the title's condition no longer holds, and the filed repro, re-run, no
   longer shows the defect.

An owner-ruled condition stands until the owner changes it. An agent note that
raises or lowers it is a proposal.

**The fix.**
- Keyed on the mechanism, never on the instance. A rule that names the filed
  repository, directory, file, symbol or fixture does not close the item, even
  when the filed repro passes.
- Commensurate with the described extent: it covers every member the item
  lists on the same mechanism. For a condition specific to one language, a
  rule for that language meets "any language". For a mechanism shared across
  languages, the fix goes in the shared code path.
- Accepted on three things: the filed repro, one case the item does not name
  (another repository or a new fixture), and a control that goes red when the
  fix is removed. An owner ruling may raise this bar for one item.

**Procedure** (after step 1 of the evidence procedure above). Every step is the
agent's to decide.

1. Read the whole record (description, every discussion entry, links) and
   write down the close condition and who set it.
2. **Fix shape.** If any rule in the change names the instance, the item is
   not closable. Rework the fix.
3. **Extent.** Re-run every listed member on the same mechanism. If any still
   fails, go to 4b.
4. **Title.**
   a. The condition is false and the close condition is met: close. Use `done`
      for a work item; for an invariant, use `satisfied`, or
      `pending_validation` when the claim awaits a bakeoff.
   b. Part of the filed row or listed extent still holds on the same
      mechanism: **re-scope, do not close.** Retitle to the remainder, keep the
      status, and add a note that opens `Re-scoped <date>. Title was: <old
      title>.` and states what was fixed, its evidence, and what remains.
   c. The filed row and extent are fixed, but the title also states a general
      claim the closure does not establish: move that claim to the residual
      (step 5), retitle to what was shown, record `Title was: <old title>`, then
      close per (a). While the title's condition still holds, `done` is a false
      claim.
5. **Residual.** This is whatever is still false outside the described extent
   or on a different mechanism. Name the item that already carries it, or file
   one under the filing rule: one residual item per mechanism, carrying the
   general statement and the remaining members, not one item per member. A
   residual that is a property of an existing invariant goes to that invariant
   as a `discuss` note.
6. **Invariants.** Before `satisfied`, narrow the `statement` field to what
   the closure shows. The general statement then lives in the residual item
   named in step 5, or in the existing item that carries it. Status and
   statement agree.
7. **Note.** Give the evidence, then `NOT ASSERTED:` with each population not
   checked, then `RESIDUAL:` with the item IDs.

**Reopening.** A failing re-run of the item's own filed repro or close-condition
check on current dev reopens the item directly (`violated` / `todo_hard`), with
the command and output. A reopen on any other ground is the owner's call.
Meanwhile, record the counterexample on the residual item that carries the
general statement, or file it there, so no work waits on the answer. Never move
an item toward resolved on non-reproduction.

**The owner's calls: surface them, do not perform them.**
- Changing an owner-ruled close condition, an owner-written title or
  statement, or a field the owner locked.
- Not fixing part of a described extent. A refusal is a decision and files as
  one: a work item closes `wont_do` quoting the ruling, and an invariant goes
  to `needs_human_review`.
- A fix whose design carries architectural weight: a new ADR or a change to an
  accepted one.
- Folds, priority changes, `deleted`, and reopening on any ground other than
  the failing re-run above.

## Enforcement: ADVISORY, forward-only

Per the human design decision (2026-06-09), this is **advisory**, not a hard
gate:

- **No hard pre-commit/CI gate** on `tracker update --status satisfied`. The
  detector is heuristic — its first pass over-flagged (11 candidates) because it
  required a `hypergumbo` prefix before subcommand names; the corrected pass
  (bare subcommand names) lands near the true set. A hard gate would block
  legitimate closures on false positives.
- **Forward-only.** The rule and the script apply to *future* closures. Do NOT
  trigger a retroactive behavioral re-probe of the whole resolved corpus — the
  proxy-closure-shaped subset was already audited (a few pure-proxy closures,
  all benign except `INV-nufob`, which is fixed).

## The soft-check: `scripts/audit-closure-evidence`

An on-demand script that re-runs the detector over the **committed** tracker
corpus (read via `scripts/tracker --json list`, never the raw `.ops` logs) and
reports candidates for human-reviewed re-probe. It **never mutates** anything.
Fold it into the periodic tracker-hygiene/dedup sweep.

A candidate is a **resolved** item with a **behavioral statement** that has an
agent discussion entry citing a **proxy signal** but **no behavioral evidence
in that same entry**. Expect false positives (e.g. an item whose deliverable
*was* a validator legitimately cites that validator) — human review is required
before any status change. The detector regexes (proxy / behavioral /
behavioral-statement signal lists) live at the top of the script and are the
single source of truth; the corrected, no-`hypergumbo`-prefix subcommand
matching is the calibrated version — keep it.

The detector LOGIC is pinned by `tests/test_audit_closure_evidence.py` (the
`INV-nufob` proxy pattern flags; a repro-citing closure does not; a
non-behavioral statement does not; only agent entries on resolved items count).
