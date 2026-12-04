<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
- **Structural Fix Protocol:** When fixing a bakeoff signal or bug:
  1. **Assume structural:** The bug likely affects multiple languages/frameworks/stages
  2. **Name the invariant:** "In this system, X must always be true because Y depends on it"
  3. **Scope expansion:** Check same-language-different-construct, different-language-same-pattern, different-pipeline-stage
  4. **Distinguish fix from workaround:** Does your change bypass a problematic code path, or fix/remove it?
  5. **If workaround:** Create a tracker item (`scripts/tracker add --kind invariant ...`) with status `violated`, then fix the root cause
(Background: ADR-0008)

- **Pre-refactor blind-spots check (5 minutes, before locking in the new frame):**
  Before declaring the new structural shape final — i.e., before the
  refactor PR's design solidifies into specific edits — spend 5 minutes
  asking *what frame-level question this refactor might foreclose*. A
  refactor is one of the cheapest moments to catch a frame-level bug
  (changing the frame later is an order of magnitude more expensive).
  Skim [`docs/blind-spots.md`](../../docs/blind-spots.md) for
  recurring question-shapes that empirically go unasked in this
  codebase; if a shape resonates with the current refactor, run that
  shape's question against the proposed design before committing to it.
  If `docs/blind-spots.md` does not yet exist, take 5 minutes to
  consider what the new frame *almost* assumes — what edge cases or
  alternative shapes the new structure makes harder to express. The
  goal is recognition, not exhaustive review; if no shape fires after
  5 minutes, proceed.
- **Scope Expansion Commitment Protocol:** When a structural fix identifies analogous issues in other languages, constructs, or pipeline stages:
  1. **Create tracker items immediately** using `scripts/tracker add`:
     - `violated` — invariant violations, anything structural; use for items of kind `invariant` or `meta_invariant`. Investigate deeply, assume structural.
     - `todo_hard` — defects, *potential* invariant violations, anything potentially structural. **When in doubt, use this.** The circuit breaker prevents death spirals, so err on the side of taking things too seriously. Use for items of kind `work_item`. Investigate deeply, assume structural.
     - `todo_soft` — clearly non-defect backlog (CI config, test coverage, nice-to-haves, scope expansion work from the Commitment Protocol). For `work_item`-kind items. Address freely.
     - `needs_human_review` — governance proposals, architectural questions, or anything requiring human judgment. Does NOT block stopping. For any kind of item. Do not work on these (other than to update their data using `scripts/tracker`) — they await human triage.
  2. **Hook enforcement:** `todo_hard`, `todo_soft`, `violated`, and `pending_validation` items block the stop hook (queried via `scripts/tracker count-todos`) and surface via `scripts/tracker ready`. Circuit breaker: 5 firings with no file changes in sentinel dirs → approve.
  3. **Act or deprioritize:** Either fix the item or set it to lowest priority (P4) with a justification note.
  4. **Track to completion:** When done, update the item's status with a PR reference. For invariants: `satisfied` (confirmed with evidence), `pending_validation` (fix merged, awaiting bakeoff). For work items: `done`. Do NOT use `holding` — it is deprecated.

  *See also "When NOT to file a new tracker item" below — the default to-file bias has three exceptions worth recognizing.*

### When NOT to file a new tracker item

The Scope Expansion Commitment Protocol pushes hard toward filing items for analogous issues across languages / constructs / pipeline stages. That bias is correct *as a default*, but it has three failure modes you should recognize and route around. (We discovered these failure modes after an agent filed a fresh INV item for what turned out to be a regression of an already-tracked invariant, fragmenting the discussion thread the human was actively reading.)

1. **Existing-coverage check.** Before filing, run `scripts/tracker tags` to see the current tag vocabulary, then `scripts/tracker list --tag <tag>` or `scripts/tracker list --kind <invariant|work_item>` and spot-check titles. If an existing item already covers the surface, prefer `tracker discuss <ID>` with a regression note rather than a new item. New items fragment the discussion thread the human is reading.

2. **Conversation-in-progress check.** If the human is actively engaged in the conversation that surfaced the concern, ask before filing. The default response shape "I'll file a tracker item for that" can be exactly wrong when the human's intent was "let's discuss this and decide together what to do." Cheap fix: surface the proposed item title plus a one-line rationale and ask "file this as `<ID-class>`?" before invoking `tracker add`.

3. **Property-of-existing-invariant check.** A new failure mode that is structurally a *property* of an already-tracked invariant should be filed as a `tracker discuss` regression note on the parent invariant, not as a new INV. The aggregate-of-properties view of an invariant is what makes it useful for cross-session pattern recognition; splitting the regression into a sibling item destroys that aggregation.

The default remains "when in doubt, use `todo_hard`." This addition only narrows the default for three specific shapes that empirically produce cargo-cult filings.

### Filing a defect item: the whole problem, its extent, and what counts as fixed

An item is filed so that whoever closes it decides alone whether it is fixed.
Before `tracker add`, sweep by mechanism (step 3 of the Structural Fix
Protocol) and write the item in four parts:

1. **Title: one checkable condition.** `<mechanism>: <observable>, seen on
   <instance>`. The title's condition is the close test, so it holds one
   condition a re-run can decide. Two conditions are two items, or one
   condition plus an extent list.
2. **Repro.** The command, the repository and commit, and the observed output.
   Closure re-runs exactly this.
3. **MECHANISM and EXTENT.** Why it happens (file:line, or "mechanism not
   established", stated as such). Then every member the sweep found that
   shares the mechanism, with counts, and every population the sweep did not
   check (languages, constructs, repositories), named. On an invariant,
   the `statement` field holds the general property and the description
   holds the extent under `EXTENT:`. On a work item, both go in the
   description under `MECHANISM:` and `EXTENT:`.
4. **`CLOSE WHEN:`** The filed repro passes; every listed member on the same
   mechanism passes (for a counted population, the count re-measured); one
   case the item does not name passes; a control goes red when the fix is
   removed. Add any further bar the item needs.

**One item per mechanism, not per instance.** Members that share a mechanism,
and so one fix, are extent entries of one item. A member on a different
mechanism gets its own item, and each item names the other in a `discuss`
note. This narrows step 1 of the Scope Expansion Commitment Protocol:
analogues are still recorded at once, as extent entries when they share the
mechanism. An extent found wider while working is added to the item (a
`discuss` note plus the description), not filed apart.
