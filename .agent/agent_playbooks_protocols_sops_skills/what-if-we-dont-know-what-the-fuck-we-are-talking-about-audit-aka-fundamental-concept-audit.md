<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# What If We Don't Know What The Fuck We Are Talking About? Audit (aka Fundamental Concept Audit)

A procedure for systematically checking whether a fundamental concept in
the codebase is internally confused — i.e., whether a single field, type,
category, or vocabulary is silently smuggling unrelated information
through the same name. Run this when you suspect, but cannot yet prove,
that the codebase has a structural conceptual leak.

The discipline this audit teaches: distinguish "we are saying different
things with the same word" from "we are saying the same thing with
different words." Both are confusions; they need different fixes.

## Why this exists in this codebase

Three concrete leaks motivated this playbook and shape its running examples:

- **`Edge.edge_type`** had ~80 values smuggling endpoint properties (`imports_component`, `native_bridge`) into a field that should have named the relationship. [ADR-0023](../../docs/adr/0023-edge-type-relationship-not-endpoints.md) declared the relationship-axis and folded the leakers.
- **`Symbol.kind`** had 192 values silently encoding language constructs (`function`), framework roles (`event_publisher`), edge labels (`call`), and file shapes (`module_file`) in one field. [ADR-0027](../../docs/adr/0027-symbol-kind-language-construct-only.md) declared the language-construct axis; the eight resulting clusters (`27A`–`27H`) carry per-group verdicts in [`docs/audits/`](../../docs/audits/).
- **`Edge.evidence_type`** had 218 values mixing inference pathway (`ast_call_direct`), resolution status (`*_unresolved`), and framework dispatch (`django_orm_dispatch`) — three different questions in one field. [ADR-0028](../../docs/adr/0028-evidence-type-inference-pathway-only.md) declared the inference-pathway axis (clusters `28A`–`28D`).

Vocabulary used throughout:

- **Axis** — a typing dimension for a multi-value field, defined by an axiom that every value on the axis must satisfy (e.g. for `Edge.edge_type`: "names the *relationship* between src and dst — not endpoint properties"). A field can be off-axis (multiple things at once), in which case the audit usually concludes with a *new axis declaration*.
- **Cluster** — a thematically grouped family of values within one axis, audited together so verdicts come out comparable (e.g. cluster `27A` covered Symbol.kind's "apex/peer" family of generic-vs-specific value pairs).
- **Audit-findings document** — the per-cluster verdict table that comes out of applying this playbook to a scope, filed at `docs/audits/<NN>-<topic>.md`. One row per audited value; CANONICAL / FOLD / DEPRECATE-NO-FOLD verdict (defined inline in Step 6 below) plus evidence.

The playbook below is what produced the existing audits and what the next one will follow.

## When to run

Six signals, any of which is sufficient:

1. **You just identified ONE conceptual leak.** Most leaks are not
   alone. The cognitive habits and pattern-matching that produced one
   conflation produced others. Audit the surrounding territory before
   the same agent (you, me, anyone) ships another.
2. **A new component reveals "yet another flavor" of an existing thing.**
   When the third or fourth `<existing_thing>_<framework_qualifier>`
   variant ships, the typing axis is probably wrong.
3. **Consumers maintain hardcoded sets that keep going out of date.**
   A "staff picks" page hardcoded with
   `FEATURED_GENRES = {"fantasy", "mystery", "thriller"}` that misses
   `young_adult_fantasy` and so silently excludes that whole subsection
   is the canonical shape. If a set has had a patch in the last
   quarter to add a new variant, the set probably should have been a
   query against properties instead.
4. **Reviewing for a refactor reveals N similar-but-different
   somethings where you expected 1.** That gap between expected and
   observed cardinality is data; investigate before refactoring on
   top of it.
5. **You're about to ship a new "thing" that feels like it's relabeling
   existing stuff.** Stop and audit. Shipping the relabel cements the
   confusion at one greater scale.
6. **The cadence hook fired.** A session-start check at
   `.agent/hooks/_shared/check_audit_cadence.py` emits a "time for the
   audit" reminder when more than the configured threshold of
   development commits have accumulated since the last recorded audit.
   The hook is a calibration nudge, not a directive — when it fires,
   ask the user whether to run an audit now and which suspect domain
   to pick (or which to defer to the next cycle). See "Cadence
   mechanism" below.

## The audit, step by step

### Step 1 — Name the suspect domain

Write down, in plain English, what you think the confusion is. Examples:

- "I think the `genre` column is encoding properties that already
  live on the `audience` column."
- "I think `book_type` mixes literary form (novel, novella, short
  story) with literary mode (tragedy, comedy, satire)."
- "I think `series_name` and `imprint` overlap somewhere."
- "I think `subtitle` and `series_volume` have an undocumented
  boundary."

If you can't write the suspicion in one sentence, the audit isn't ready;
go look at examples until you can.

### Step 2 — Inventory the values

Get every value the suspect field/category takes across the entire
codebase:

```sql
-- When the suspect field is stored in a database — say, `genre` on
-- a books catalog:
SELECT genre, COUNT(*) AS n
FROM   books
GROUP  BY genre
ORDER  BY n DESC;
```

```
# When the suspect field is a literal value in source code — say, a
# `category=` argument passed at constructor sites — extract every
# distinct value across the codebase, count by frequency, and sort.
# The exact shell or query incantation depends on your stack. The
# output is the goal: a frequency-sorted list of every value the
# field has ever taken.
```

The output is the **suspect taxonomy**. Read the full list end-to-end
— the pattern is in the long tail.

### Step 3 — Apply the four leakage tests

For each pair of suspect-confused values (A, B), ask the four
questions below. The tests are not orthogonal — in particular,
Tests 1 and 4 can both fire on the same pair with different
verdicts. Test 1 asks whether A and B should be collapsed; Test 4
asks whether either belongs in this field at all. A pair can pass
one and fail the other.

The four tests address axis-correctness — whether each value
*belongs* in the field. They do not address enumeration-completeness:
a clean axis can still have schema-vs-runtime drift in either
direction (missing values that runtime emits, phantom values that
runtime never emits — see Step 4). Pair the tests with a value-set
property test where the suspect domain is itself a value-set in code.

1. **Property derivability.** Is the distinction between A and B
   derivable from properties of the things they connect or describe?
   - `young_adult_fantasy` vs `fantasy` — derivable from the book's
     `audience` column. Leakage.
   - `paperback` vs `audiobook` — not derivable from the book's
     audience or topic; these describe genuinely different artifacts
     of the same work. Not leakage. (Though see Test 4 for a different
     confusion these two might share.)

2. **Apex/peer overloading.** Is one of A/B used in some places as
   "the generic top type" and in other places as "a specific subtype"?
   This test is the most diagnostically powerful of the four — a hit
   here alone is sufficient grounds to deprecate, since the same value
   playing two roles is a structural break, not an interpretive
   judgment.
   - `fiction` used by the catalog import script as the top of the
     genre tree (everything is either fiction or non-fiction) AND as
     a peer of `literary_fiction` and `genre_fiction` in the
     recommendation engine. The same string is both apex and peer.
     Definitional confusion.

3. **Construct vs. relationship.** Is one a syntactic-construct label
   and the other a semantic-relationship label?
   - `novel` (form: long-form prose) vs `tragedy` (mode: thematic
     shape). When the same `genre` field accepts both as values, you
     have axis confusion — they answer different questions about the
     work and shouldn't compete for the same slot.

4. **Mechanism vs. category.** Is the distinction "how it's done" vs.
   "what it is"? Mechanism almost always belongs in metadata, not in
   the type.
   - `audiobook` vs `ebook` vs `hardcover` mixed into the same
     `book_type` field — these are delivery formats, not what the
     work *is*. Should be a separate `format` field on each edition,
     with one `book_type` shared across editions of the same work.
     Leakage.
   - `library.lookup_by_title()` and `library.lookup_from_cache()` as
     peer methods — the first names the query parameter (a category);
     the second names the storage mechanism (a how). Different shape
     of suspect — method names rather than column values — but the
     same axis confusion. Leakage.

A pair that passes all four tests is genuinely distinct and should
stay. A pair that fails any test is a confusion candidate.

### Step 4 — Find the silent bugs

Once you've identified leakage, find the consumers that have been
papering over it. Symptoms:

- **Hardcoded sets enumerating variants.** Grep for the suspect
  variants together: any place that lists three of them but not the
  fourth is a silent miscategorization.
- **Long if/elif chains over the suspect field.** These are queries-
  in-disguise; each branch is asking a question that should have been
  answered from the endpoint properties.
- **Reconciliation code with TODOs.** "We need a downstream
  specialization pass to handle these uniformly" — that pass usually
  doesn't exist; the comment is the bug.
- **Phantom values.** A set that contains values nothing actually
  emits. Two shapes: (a) the value belongs to a *different field* on
  the same type and was smuggled into a membership test against the
  wrong field (e.g., an ``evidence_type`` placed in a set checked
  against ``edge_type``); (b) the value once existed but was renamed,
  and the set didn't follow. Both fail silently because the membership
  test never fires the way the author expected. This is the mirror
  image of the "missing values" shape above.
- **Readers by exclusion.** A reader that takes every value of the field
  but an excluded set (a walk over every edge type except `contains`, a
  count of every out-edge) reads each value without naming it, so a grep for
  the value, and every shape of Step 4.5, misses it. List them by grepping
  for the exclusion (`not in`, `!=`, `- {`) on the field, and count what
  each one does with the suspect values.

Each silent bug becomes a concrete file:line reference for the audit
write-up. Without these, the audit is just opinion.

**Pair manual audit with automated detection where possible.** When
the suspect domain is itself a value-set in code, an AST-walk
property test asserting "every named ``*_TYPES``-shaped set is a
subset of the canonical registry" catches shapes the manual sweep
misses — almost always more than the manual count. The first run
surfaces existing offenders; subsequent runs prevent regression at
CI time. The 2026-04-29 ``Edge.edge_type`` audit illustrates this:
the manual sweep found 2 silent bugs, the property test added
afterwards surfaced 3 more, one of which exposed the phantom-value
shape.

### Step 4.5 — Indirection-aware producer trace

When the suspect domain is a value-set in code (a Symbol kind, an
edge_type, an evidence_type, etc.), Step 4's grep for hardcoded
*consumer* sets only covers half the surface. The other half — what
**producers** emit — has its own characteristic blind spots that
literal-substring grep misses, and missing them produces wrong audit
verdicts. Wave 6 PR 4 of the Symbol.kind axis migration is the
canonical example: three values (`theorem`, `inductive`, `message`)
were initially classified DEPRECATE-NO-FOLD ("dead vocabulary, no
producer") on the strength of a literal grep for `kind="theorem"`
returning zero hits. A re-trace using indirection-aware patterns
found real producers via `add_symbol(...)` and
`_make_proto_symbol(...)` helper calls in `lean.py`, `tlaplus.py`,
and `proto.py`. Three out of seven verdicts in that cluster were
wrong — a 43% miss rate for that single re-trace, ~5% across the
broader cluster.

**The six producer-emit shapes** that any verdict claiming "no
producer" or "this fold target is correct" must check:

1. **Literal kwarg.** `Symbol(kind="<value>", ...)` or
   `Edge(edge_type="<value>", ...)`. The shape literal-grep catches.
2. **Helper-call positional or kwarg.** `add_symbol(..., "<value>")`,
   `_make_*_symbol(..., "<value>", ...)`, `make_symbol_id(...,
   "<value>")`. Grep the helper signatures and follow each emit site
   into its caller.
3. **Assignment-form to Name.** `kind = "<value>"` followed (in the
   same function or a few statements later) by `Symbol(kind=kind,
   ...)`. WI-nubuv ext A's L3 producer-coherence linter trace covers
   this *for the literal-Name-target shape*; check the trace's output
   when re-auditing.
4. **f-string interpolation.** `kind=f"...{value}..."` or
   `kind=f"<prefix>_{suffix}"` where one of the interpolated
   fragments is the audited value. Literal-substring grep misses
   these entirely. WI-nubuv ext B (todo_soft) is the planned
   structural fix; until it lands, manual re-grep with f-string
   patterns is the fallback.
5. **Dict-subscript-target assignment.** `kinds["<key>"] = "<value>"`
   followed by `Symbol(kind=kinds[k], ...)` somewhere downstream. The
   blind spot at `pyffi.py:142,157` discovered in WI-fukol is the
   canonical case — `ctypes_stdlib_call` and `cffi_stdlib_call`
   slipped past every prior trace because they're stored in a dict
   by the analyzer module before being read out at emit time. WI-nubuv
   ext C (todo_soft) is the structural backstop.

6. **String method on an AST node type.** `kind=node.type.replace(
   "_definition", "")` derives the emitted value from the grammar's node
   name, so the value never appears as a literal anywhere in the analyzer.
   `pony.py:327` emits `actor` and `primitive` this way; neither was a
   registered kind until WI-higik (concept audit 2026-10-22). Grep for `.type.replace(`,
   `.type.removesuffix(` and `.type.split(` near `kind=`.

The producer-emit shapes above are the *known* miss categories for
this codebase as of 2026-10-22 (shape 6 added that day). New languages or analyzer styles can
introduce new shapes; treat the list as a checklist seed, not as
exhaustive. When you find a seventh shape during an audit, append it
here with a file:line example.

**Procedure.** For every value the audit's per-pair Step 6 verdict
will touch — especially every value receiving a DEPRECATE-NO-FOLD
verdict — run *each* of the six greps above. The audit's evidence
section must record either the producer site found (file:line) or an
explicit "ran shape N grep, zero hits" entry. A verdict that lists
literal-grep hits only is incomplete and must not ship.

**Pair with the ext-A/B/C linter trace.** WI-nubuv ext A's literal-
kwarg + Name-assignment trace is already wired into the L3 linter
output. The shapes the linter doesn't yet cover (ext B f-string, ext
C variable-form structural backstop, dict-subscript-target) require
manual grep. The audit must explicitly note which shapes were checked
manually because the linter doesn't catch them yet — a future audit
re-run after ext B/C land can drop those manual steps.

**Forward-looking enforcement.** The
`packages/hypergumbo-core/tests/test_audit_findings.py` property test
currently validates the *structural shape* of each row's
`diagnostic_test` field but does not yet execute the cmd. A planned
extension (filed as a tracker work item alongside this playbook
amendment) will execute every DEPRECATE-NO-FOLD verdict's
`diagnostic_test.cmd` and assert `expect: empty` — providing a
regression guard so that if a producer is added later for a value
currently flagged as DEPRECATE-NO-FOLD, CI fails and the verdict is
forced back into the audit funnel. Until that extension lands, the
Step 4.5 grep is the only trace; treat any DEPRECATE-NO-FOLD verdict
shipped before the regression guard exists as needing a manual re-trace
**at the time the value is actually removed from the canonical
registry** — not earlier, not later. This is the last window in which a
silent producer can flip the verdict before the value disappears.

### Step 5 — Adjacent concept sweep

Once you've found one confusion, expand outward. The same cognitive
habit that produced it produced others. For each suspect domain, name
the adjacent fields and audit them too:

- Suspect `genre` → also audit `subject`, `audience`, `format`,
  `series_name`. The fields that share a logical column with the
  suspect almost always share its design history.
- Suspect `audience` → also audit `reading_level`, `age_range`,
  `content_rating`, `language`. Each could be a hidden third
  dimension being smuggled through `audience`.
- Suspect `format` → also audit `medium`, `binding`,
  `physical_dimensions`, `delivery_channel`. Format-adjacent fields
  are a common site for "is this physical, virtual, or both?"
  confusion.

Adjacent fields don't have to all be confused — but they almost always
share design history with the confused one, so they're the cheapest
places to find the next instance. When a sweep surfaces a field that
warrants a full axis declaration (rather than a single-pair verdict),
land the four artifacts described in "Axis declaration: the four-part
template" below as part of Step 6's Deprecate path.

### Step 6 — Decide: deprecate, document, or keep

Apply this decision per-pair — each suspect pair from Step 3 gets its
own verdict, and a single audit can produce a mix of all three
outcomes below:

- **Deprecate** — the distinction is leakage; the resolution depends
  on whether you're declaring a new axis or applying an existing one:
  - **New principle (declares an axis)**: the field is doing more
    than one thing; reorganize it around an axiom. Open an ADR that
    lands the four named artifacts described in "Axis declaration: the
    four-part template" below, then run the per-value verdict step on
    the existing values.
  - **Case ruling under existing law (audits values on a declared
    axis)**: the field's axiom is already declared; you're sorting
    each value of a *family* against it. Apply the CANONICAL / FOLD /
    DEPRECATE-NO-FOLD trichotomy described in "Verdict trichotomy for
    value-level audits" below and file the output as an audit-findings
    document at `docs/audits/<NN>-<topic>.md` (one row per audited
    value, verdict + evidence). Worked examples:
    [audit-findings 0001](../../docs/audits/0001-dispatch-publish-family.md)
    (dispatch and publish families on `Edge.edge_type`) and
    [audit-findings 0002](../../docs/audits/0002-ipc-family.md)
    (IPC family on `Edge.edge_type`).
- **Document** — the distinction is genuine but undocumented. The
  right artifact scales with the suspect domain:
  - **Conceptual scope.** A short addendum to the relevant ADR, an
    expanded module docstring, or a paragraph in `docs/CONCEPTS.md`
    naming the boundary. The artifact must state WHY the variants
    are distinct and what query each is meant to answer.
  - **Value-set in code.** A structured registry module
    (frozen-dataclass spec list à la `edge_types.py`) with per-value
    metadata, plus a drift property test that asserts the canonical
    registry and any consumer hardcoded sets stay consistent. If the
    boundary is between two values within the same field, the
    registry's per-value metadata records which section they belong
    to and the property test is the regression guard. The
    `hypergumbo_core.edge_types` + `scripts/check-edge-type-drift`
    pair is the closest worked example in this repo.
- **Keep without action** — explicitly accept the apparent overlap
  as "not actually a problem at the scale we care about". This
  outcome is fine but must be **written down with rationale and a
  re-evaluation trigger**: why the overlap is tolerable now, and
  what specific threshold of harm (volume of misclassifications, a
  new consumer arriving, a metric crossing a line) would force the
  audit to be re-run. A bare note saying "we decided this was fine"
  decays into folklore in two quarters; a written trigger gives the
  next auditor concrete grounds to re-open.

#### Axis declaration: the four-part template

When Step 6's Deprecate verdict is "declares a new axis", the resulting
ADR must name four pieces. Each piece corresponds to a concrete artifact
that ships with the ADR — without all four, the axiom decays into
folklore and the next leak refills the field within months.

1. **Axis name.** A short identifier (e.g. `AXIS_RELATIONSHIP` for
   `Edge.edge_type`). Appears in code as the registry section key, in
   ADRs as the name of the principle being introduced, and in audit-
   findings tables as the column the verdict is applied to.

2. **Axiom.** One sentence that defines what the axis classifies, in
   a form that can be applied to a candidate value as accept-or-reject.
   Properties of a good axiom:
   - **Falsifiable** — given a value, the axiom either accepts it or
     rejects it. "`edge_type` names the relationship that produced the
     edge" rejects `native_bridge` (the `bridge` part is endpoint shape,
     not the relationship).
   - **One sentence long** — if it needs a paragraph, the axis is
     doing too much; split it.
   - **Distinguishes the canonical section from the rest** — the axiom
     is what makes some values "on-axis" and others "deprecation
     candidate" or "pending audit".

3. **Consumer pattern.** A documented helper that consumers call instead
   of hardcoding membership sets locally. Example shape for an
   edge-shaped axis: `edge_types_on_axis(axis: str) -> tuple[Spec, ...]`,
   so callers needing "all relationship-shaped edge types" call
   `edge_types_on_axis(AXIS_RELATIONSHIP)` and stay in sync with the
   canonical registry as it evolves. The point of the pattern is to make
   the audit-detected hardcoded-set anti-pattern (Step 4 first bullet)
   structurally hard to reintroduce.

4. **Enforcement.** A drift-detection mechanism, mandatory. Two layers:
   - **Static**: a drift linter that walks the consumer code and flags
     any hardcoded set that diverges from `axis_values_for(...)`. The
     pre-existing `scripts/check-edge-type-drift` is the template — copy
     its shape for new axes by parameterizing on the field name.
   - **Runtime**: a property test that asserts every emitted value lands
     in the canonical section of the axis (no producer drift).

Each axis declaration ships those four pieces in one PR: registry
module (axis name + axiom in the docstring), consumer pattern (the
helper API), drift linter (static enforcement), property test (runtime
enforcement). Without all four the axis is incomplete.

#### Verdict trichotomy for value-level audits

When the audit's scope is a family of values on an already-declared
axis (Step 6's "case ruling under existing law"), each value gets one
of three verdicts:

1. **CANONICAL.** The value names a genuinely distinct case on the
   axis — what the axiom is asking the field to express, with no
   endpoint / mechanism / protocol / framework leakage. The value
   stays. Producers continue to emit it. Lands in the canonical section
   of the registry (e.g. `AXIS_RELATIONSHIP` for `Edge.edge_type`).

2. **FOLD.** The value is a protocol-conditional, framework-specific,
   or mechanism-flavored alias of an existing canonical value. The
   differentiating fact (which protocol, which framework, which
   channel kind) is endpoint or meta information, not a separate axis
   value. **Migration**: rename to the canonical at producer sites;
   move the differentiating fact to the host dataclass's per-instance
   metadata bag (e.g. `Edge.meta["protocol"]`, `Symbol.meta["framework_role"]`).
   Example: `imports_component` folds into `imports` with the
   component-shape kept in `meta["import_kind"]`.

3. **DEPRECATE-NO-FOLD.** The value's emit shape doesn't fit the
   axis's classification at all — the producer site is doing something
   other than what the value name implies, OR the value is dead
   vocabulary with no live producer. **Migration**: producer site
   rewrites with a different label or stops emitting altogether. Before
   shipping a DEPRECATE-NO-FOLD verdict, run the indirection-aware
   producer trace (Step 4.5) — historically, ~40 % of initial
   DEPRECATE-NO-FOLD verdicts have flipped to CANONICAL or FOLD once
   producers via `add_symbol(...)` / `_make_*_symbol(...)` /
   `kinds["k"]="v"` are found.

Each verdict is justified by which of the four leakage tests (Step 3)
fired most diagnostically. The audit-findings document records the
fired test alongside the verdict.

> **Refactor trigger — fired, resolved (WI-daruz, 2026-10-28).** It
> fired on pass-silence (ADR-0054) and on the io-boundary axis (host
> `IoPrimitive`: audit-findings 0021's `io_boundary_membership` and
> 0022's `io_boundary_row_candidates`). Both non-trichotomy schemes
> live as declared `kind:` block formats in `docs/audits/README.md`
> §sibling formats, and that section is the lift — no standalone
> `docs/family-audit-methodology.md`. New trigger (ADR-0024 carries the
> same text): when two `kind:`s need the SAME non-trichotomy scheme,
> write the standalone methodology file.

### Step 7 — Record findings

Write up the audit. Whether or not the suspicion was confirmed. Format
suggestion (use whatever survives in your repo):

```
## Audit: <one-line description of suspect>

Date: <YYYY-MM-DD>
Trigger: <why this audit was run>
Outcome: confirmed | partially confirmed | rejected

Findings:
- <each candidate confusion>: <verdict>, file:line evidence

Adjacent audited:
- <adjacent field>: <verdict>

Action:
- ADR-XXXX (if deprecate) | docstring update (if document) | none (if keep)
```

A null result is still a result. Writing "looked at <X>, no leak"
prevents the next agent from redoing the same investigation.

## Anti-patterns

- **Doing the audit in your head and not writing anything down.** The
  whole point is making the structure visible to future readers. A
  silent audit is no audit.
- **Treating the audit as code review.** Code review asks "is this
  line correct?" Conceptual audit asks "is this CATEGORY correct?".
  Different question, different mode.
- **Coupling the audit to a deadline.** Mid-feature, mid-release-prep,
  mid-incident — any moment when you're racing toward a deliverable —
  you will rationalize away the smell to keep moving. Audit triggers
  should couple to *slack*, not to deadlines. The cadence hook below
  is calendar-orthogonal precisely so it's more likely to fire on a
  normal day when there's bandwidth to act on whatever it surfaces.
  Mid-feature is one slack-anti-correlation; release prep is another;
  triage during an active incident is a third. None of them are good
  audit moments.
- **N=1 audits.** "I found one example; the field is fine." One
  example is a fluke. Run the inventory step. The pattern is in the
  long tail, not the head.
- **Auditing without naming a hypothesis first.** Without a written
  one-sentence suspicion (Step 1), the audit becomes a fishing trip
  and produces noise rather than signal.
- **Refusing to consider that the audit might find nothing.** A
  rejection is just as valuable as a confirmation; either way you've
  shrunk the future search space. Do not bias toward finding a problem
  just because you started looking.

## Self-test before stopping

Before you stop the audit, confirm:

- [ ] Did I write down the one-sentence suspicion?
- [ ] Was my hypothesis falsifiable — could the inventory and tests
      have come back showing no leakage? If "no" or "I'm not sure",
      the audit was confirmation theater.
- [ ] Did I inventory all values of the suspect field?
- [ ] Did I apply each of the four leakage tests to candidate pairs?
- [ ] Did I run the indirection-aware producer trace (Step 4.5) for
      every value with a verdict that asserts producer existence or
      non-existence — checking literal kwarg, helper-call, assignment-
      form, f-string, AND dict-subscript-target shapes?
- [ ] Did I find at least one silent bug or near-bug — or write a
      sentence stating "no silent bugs found, here's why I'm
      confident"?
- [ ] Did I sweep at least two adjacent concepts?
- [ ] Did I record findings somewhere durable (ADR, lab notebook,
      tracker discussion thread)?
- [ ] If the outcome was "keep", did I write down explicitly why?

If any unchecked, the audit is not done.

## Examples (running list)

When this playbook is used, append the audit's outcome here so future
runs can find prior work:

- **2026-04-29 — `Edge.edge_type`.** Confirmed structural leak: ~80
  edge types, four leakage families (imports, references, FFI bridges,
  publish/dispatch). Manual audit identified 2 silent bugs
  (`ranking.py:1053`, `slice.py:640`); the property test added in
  PR #3459 surfaced 3 more (`taint.py:736`, `compact.py:108`,
  `io_boundary.py:704`), one of which exposed the phantom-value bug
  shape — a value from a different field smuggled into the membership
  check. Outcome: ADR-0023 (Accepted (§6 migration in progress) as of
  PR #3472); canonical registry + drift property test landed in
  PR #3459. Follow-on: axis-validation linter (PR (b)), by-axis view
  (PR (c)).

- **2026-04-30 — Adjacent Concept Sweep (Step 5) at triage level.**
  Triage pass over the multi-value fields adjacent to `Edge.edge_type`,
  per the user's prompt after ADR-0023 advanced. Five named fields
  audited (`Symbol.kind`, `Edge.evidence_type`, `Edge.access_mode`,
  `Edge.dest_access_mode`, `Symbol.supply_chain_tier`), three more
  encountered along the way (`Symbol.origin`, `DataModel.kind`,
  `UsageContext.kind`). Outcome: 2 confirmed-leaks
  (`Symbol.kind` 187 values, all four tests fire — already flagged by
  ADR-0023 OQ#6; `Edge.evidence_type` ~200 values, three axes
  conflated — already flagged by ADR-0023 OQ#2), 4 suspects
  (`supply_chain_tier` tier-2 plurality; `Symbol.origin`
  analyzer-vs-synthesis mixing; `DataModelKind` 3-axis enum;
  `UsageContext.kind` mixed 4-value Literal), 2 clean
  (`access_mode` + `dest_access_mode`, ADR-0015-canonized).
  Findings doc:
  `~/hypergumbo_lab_notebook/concept-audit-sweep_2026-04-30.md`.
  Six tracker items filed for follow-up deep audits
  (`WI-dumiz...`, `WI-turin...`, `WI-gumoz...`, `WI-nusum...`,
  `WI-juvag...`, `WI-gatuh...`); no migration or ADR work in this
  triage pass. The sweep validates the playbook's "audit the
  surrounding territory after one leak" heuristic — the same
  cognitive habit produced multiple instances.

- **2026-05-07 — Methodology hardening (not an audit, a playbook
  amendment).** Wave 6 PR 4 of the Symbol.kind axis migration
  reclassified `theorem`, `inductive`, `message` from DEPRECATE-NO-
  FOLD to CANONICAL after a re-trace surfaced producers via
  `add_symbol(...)` and `_make_proto_symbol(...)` indirection at
  `lean.py`, `tlaplus.py`, `proto.py`. The original audit's
  literal-grep produced zero hits and the verdict shipped wrong.
  The follow-on lab notebook entry
  (`~/hypergumbo_lab_notebook/notebookjournal_05072026_0316.md`)
  enumerated the validation gap; this playbook update added Step
  4.5 (indirection-aware producer trace) and the corresponding self-
  test bullet to make the trace mandatory before any verdict
  asserting producer existence ships. No re-audit performed in this
  amendment — see the related re-audit work item for the
  retrospective re-trace of the ~225 PRELIM_RESOLVED rows on
  Symbol.kind axis carried over from prior audits.

- **2026-05-27 — Pass identity/dependency model.**
  Hypothesis: the Pass abstraction accumulated multiple overlapping
  "should this run?" mechanisms that answer the same question in
  different syntax. Outcome: partially confirmed. Three findings:
  (F1) ``activation.language_pairs`` and ``depends_on`` CNF encode
  semantically identical constraints for Bridge linkers (JNI, CGo,
  PyFFI, NAPI, wasm_bindgen) with no sync guard — adding a new impl
  language to one but not the other silently diverges. (F2)
  ``requires_symbols`` on ``RegisteredAnalyzer`` is dead — 17
  references, zero producers, zero consumers, superseded by
  ``depends_on``. (F3) ``validate_pass_dependencies`` exists and works
  but is not wired to any runtime path — intentional deferral, not a
  bug. Clean pairs confirmed: ``activation`` vs ``requirements``
  (pre-filter vs diagnostic), ``availability``/``requires`` vs
  ``activation`` (installable vs repo-appropriate), ``Pass`` vs
  ``RegisteredAnalyzer``/``RegisteredLinker`` (view-model pattern).
  Two tracker items filed: WI-burin (remove dead requires_symbols),
  INV-suhob (activation/depends_on drift guard).

- **2026-05-27 — DataModelKind re-eval triggers.**
  Re-eval check for the three triggers documented in WI-juvag-numud /
  WI-sudov (2026-04-30 adjacent sweep). Outcome: rejected — no trigger
  has fired. (a) Zero consumers read ``DataModel.kind`` — the field is
  write-only; sketch reads ``.confidence``, ``.symbol_id``,
  ``.framework``, ``.label`` but never ``.kind``. (b) Enum still has 7
  values (threshold 12). (c) Two marginal cross-axis misclassifications
  found (cli-rust ValueEnum → SCHEMA, Qt model/view → ORM_MODEL) but
  invisible because no consumer reads ``kind``. Additional finding:
  ``DataModel.to_dict()`` is never called outside ``datamodels.py`` —
  the ``kind`` value never reaches any output. No tracker items filed;
  existing re-eval triggers remain correctly calibrated.

- **2026-05-27 — Provenance fields on IR dataclasses.**
  Hypothesis: the ~10 provenance fields across Symbol, Edge, and
  AnalysisRun are smuggling different questions (who created? /
  reproducible? / what consumed?) through a shared naming pattern.
  Outcome: partially confirmed. Four findings: (F1) `AnalysisRun.version`
  holds a code-hash (sha256) when created by analyzers but a package
  version string ("5.0.1") when created by linkers — `_compute_run_signature`
  hashes both indiscriminately, making run_signatures incomparable across
  producer types. (F2) `origin_run_signature` on Symbol and Edge is dead
  weight — declared, serialized, deserialized, but never stamped by any
  producer (zero of ~35 analyzers and ~35 linkers set it) and never read
  by any consumer. (F3) `run_signature` on AnalysisRun is correctly
  computed and serialized but has zero internal consumers — kept for
  potential external PROV-DM tooling. (F4) `RegisteredLinker.pass_version`
  is computed at decoration time but never threaded to
  `AnalysisRun.create(pass_version=...)` — every linker-created
  AnalysisRun has `pass_version=""`. Adjacent concepts audited:
  `edge_key` vs `id` (clean), `stable_id` vs `shape_id` vs `fingerprint`
  (clean), `repo_fingerprint` (clean). Three tracker items filed:
  INV-kohat (version semantic split), WI-gapin (remove dead
  origin_run_signature), WI-hupoz (wire linker pass_version).

- **2026-05-27 — Taint / Dataflow / IO-Boundary / Safety-Zones
  layering.** Hypothesis: the four subsystems are overlapping concepts
  whose boundaries are confused. Outcome: partially confirmed. The
  conceptual layering is well-designed — ADR-0015/0016/0017 genuinely
  answer different questions at different pipeline stages, and
  safety_zones is correctly scoped to self-analysis only. One concrete
  gap found: 4 of 15 `io_boundary.boundary_types` values (`db_write`,
  `db_read`, `process_send`, `logging`) have populated YAML catalogs
  across 5 languages but no entry in `AUTO_SINK_ZONE_MAP` or
  `AUTO_SOURCE_LABEL_MAP` and no documented exclusion rationale —
  meaning taint-flow analysis silently produces false confidence on
  database-writing and logging code paths. Two architectural smells:
  (1) no drift guard between `boundary_types` and the auto-mapping
  tables (new boundaries silently get zero taint coverage); (2)
  `HIGH_RISK_PRIMITIVES` is a manually maintained frozenset with no
  sync against io_primitives YAML. Adjacent concepts audited:
  `access_mode` vs `boundary` (clean), `safety_zones` vs `taint.zone`
  (clean, different scope), `trust_level` on `TaintSink` (unused but
  documented extension point — keep, re-eval on first `semi-trusted`
  consumer). Three tracker items filed: WI-gofaz (add missing
  mappings), INV-zivah (drift guard invariant), WI-gitad
  (HIGH_RISK_PRIMITIVES sync test).

- **2026-07-15 — `supply_chain_tier` (the tier axis).** Trigger: cadence
  overdue (100+ commits) + having just shipped PR #655 (workspace-sibling
  dependency declarations → tier-2), which surfaced a live tension with
  ADR-0041 §1's "tier = distance, nothing else" axiom. Outcome: **confirmed
  structural leak** (multiple, pre-existing; PR #655 vindicated as clean).
  Findings: (F1) the §1 axiom never fixes the reference frame — a workspace
  member's *source* is tier-1 but a *declaration naming* it is tier-2 —
  resolvable by sharpening the axiom to "distance of the package a node
  *represents*" (DOCUMENT); (F2, dominant) `internal_dep` (tier-2) is read as
  project-priority code by `ranking.py:162`/`cfg.py:1655` DDG/`entrypoints.py:1622`/
  `sketch.py:5747` but as an "external-dependency graph sink" by
  `metrics.py:122-141` — the same value playing two contradictory roles across
  consumers (apex/peer overloading); (F3) six linkers (`tauri_ipc`,
  `wasm_bindgen`, `message_dispatch`, `annotation_convention`, `yjs_crdt`,
  `solidity_abi`) overload `tier=2` as a *don't-reclassify-me* sentinel chosen
  for `_classify_symbols`'s `tier!=1` skip (mechanism-vs-category leak, confirmed
  by the `tauri_ipc.py:660` comment); (F4) `directness` is write-only (stamped
  `ir.py:1504`, registered axis, zero readers — the ADR-0041 §2 extraction
  purified `tier` but its extracted half is dead); (F5) `analysis_tiers` is dead
  config; (F6/F7) tier-2 is near-phantom in the default file classifier and its
  docstrings/comments describe a tier-2 "source code" concept that rarely exists.
  Explore-agent-assisted producer/consumer trace. Five tracker items filed:
  INV-higop (F2 semantic split), INV-bonup (F3 synthetic sentinel), WI-bojok
  (F4 dead axis), WI-josad (F5/F6/F7 cleanup); F1 axiom-sharpening → ADR-0041
  addendum follow-up. Full write-up:
  `~/hypergumbo_lab_notebook/concept-audit-supply_chain_tier_07152026.md`.
  Note: the leaks are orthogonal to the INV-nuzas closure that motivated the
  audit (that property is about `external_symbol` naming, not tier semantics),
  so the audit cleared the closure rather than blocking it.

- **2026-07-15 — identity vocabulary (`# axis: identity`).** Trigger: chosen as
  the sharpest next Wave-5 audit (the identity tail is 22+ items on the
  shape_id / stable_id / fingerprint / canonical_name vocabulary). Method: three
  parallel read-only sub-agent evidence traces (structural-identity trio /
  name-addressable identity / run-provenance) + orchestrator synthesis, each
  applying the four leakage tests + the Step 4.5 five-shape producer trace.
  Outcome: **partially confirmed — the axis is conceptually CLEAN (no
  concept-smuggling); the findings are a documentation-drift cluster + one dead
  read-side field.** A cleaner result than the tier-axis audit (which found real
  cross-consumer semantic splits). Findings: (F1, a real bug) `Symbol.fingerprint`
  docstring read "Content hash of source bytes (sha256)" — wrong; the producer
  (fingerprint.py, `hgfp2:` scheme) computes a whitespace/comment-invariant
  *structural parse-subtree* hash; "source bytes" was the ADR-0032-demolished
  Format-1 scheme. (F2) ADR-0032 labels the retained Format-2 `hgfp1:`/70-char
  throughout; shipped is `hgfp2:`/16-hex — added a scheme-drift note (historical
  refs left; git is the record). (F3) `shape_id` was defined circularly as
  "Structural implementation fingerprint" (its sibling's name); empirically a
  strict coarsening of `fingerprint` (fingerprint→shape_id is a pure function
  over 33,053 nodes; shape_id→fingerprint is not) — docstring fixed to state the
  strip-vs-keep rule. (F4) schema `Symbol.id` description gained its
  location-addressedness caveat, symmetric with stable_id's. (F5) `Edge.derived_from`
  is provenance (PROV wasDerivedFrom), not identity-of-record — within axis
  precedent (identity covers FK-refs), docstring note only. (F6)
  run_signature / repo_fingerprint / config_fingerprint / pass_version have zero
  internal readers (external cache/PROV tooling only) — AnalysisRun docstring says
  so. (F7, DEPRECATE-watch) `shape_id` is read-dead (5-shape trace + full
  packages/+scripts/ sweep: only serialization + producer-guards), dominated by
  fingerprint, intended cross-run refactor-tracking consumer unbuilt — filed as a
  human deprecate-vs-keep decision item (kept for now with a written re-eval
  trigger per the Step-6 KEEP rule). Clean/KEEP: `qualified_name` (correctly axed
  as a name — 34,615 non-unique values, all consumers collision-tolerant),
  `id`×`stable_id`, `edge_key`×`Edge.id`, the run/provenance quartet,
  `version`×`pass_version`. Adjacent: `canonical_name` already demolished by
  ADR-0032 (no residual field). Prior 2026-05-27 provenance-audit items
  re-verified all closed (INV-kohat satisfied, WI-gapin done, WI-hupoz done).
  F1–F6 fixed in one docs PR; no axis declaration / new ADR needed. Full
  write-up: `~/hypergumbo_lab_notebook/concept-audit-identity-vocabulary_07152026.md`.

- **2026-07-31 — `Symbol.kind` type family (the abstract-type predicate).**
  Trigger: INV-tihim — seven language-agnostic consumers hand-rolling
  inconsistent "type-like kind" sets, and `type_hierarchy.py:113` gating
  virtual dispatch on `child_kind == "interface"` alone. Hypothesis: `class`
  is apex/peer overloaded, naming both a concrete class and an abstract type.
  **Outcome: REJECTED on axis-correctness, CONFIRMED on
  enumeration-completeness.** Measured over 11 languages, every analyzer emits
  `class` for a class *declaration*; abstract-ness rides on a different field
  (`modifiers == ['abstract']` in java/csharp/php/scala/kotlin, derivable from
  `meta.base_classes` in python). All six values CANONICAL — no fold, no
  ADR-0027 amendment, and therefore no `stable_id` churn behind the v9/v10
  scheme gate. The defect is the missing *predicate layer*: `Symbol.kind`
  carries 138 values on one axis, so `symbol_kinds_on_axis()` cannot express
  "the abstract types" (contrast `Edge.edge_type`, whose ADR tells consumers
  to call `edge_types_on_axis()` instead of keeping their own list), and every
  consumer writes a literal. **Three methodological notes worth carrying:**
  (1) the automated pass beat the manual one again and by more than usual —
  manual sweep 7 sets, AST walk **47 sites / 24 vocabularies** (26 strict);
  (2) the first AST heuristic *over*-matched, pulling in Racket special forms
  and Python builtins because they contain `class`/`struct`/`type` — a
  membership filter against the live registry was required to make the
  population honest; (3) **per-language analyzer sets are legitimately
  incomplete** (java has no traits, swift no interfaces), so only
  language-agnostic sites can be defects — conflating the two would have
  turned the whole finding into noise. Proven consequence: a java `interface`
  yields `implements` AND `dispatches_to`; a swift `protocol` yields
  `implements` and no dispatch. The propagation mechanism is recorded in a
  comment (`type_hierarchy.py:493`: the set was copied "to match the
  inheritance linker's broader definition" — and inherited its omission), and
  the most recent instance was **the auditing agent's own WI-duguk work the
  previous day**, which added `protocol` to two of seven sites and swept none
  of the rest. Second, orthogonal gap: `modifiers` is the right home but is
  under-populated (typescript and cpp emit `[]` for abstract types; cpp drops
  abstract method declarations entirely). Incidental find, unrelated to the
  axis: the Kotlin analyzer emits **zero** type symbols when a file holds 2+
  bodied type declarations (pre-existing, filed separately). Remedy is a
  registry-backed type-family predicate + consumer sweep + linter, **not** a
  new axis under ADR-0024. Full write-up:
  `docs/audits/0018-symbol-kind-type-family-abstract-predicate.md`.

- **2026-08-12 — `status:` on io_primitives catalogues.** Trigger: cadence
  overdue (134 commits vs. threshold 72); suspect nominated by the agent from
  the day's INV-gahuz work and chosen by the human; run on a clean tree
  immediately after that merge. Hypothesis: `status` carries three unrelated
  claims through two values — "the author supplied a provenance URL", "this
  catalogue covers the language", "a catalogue exists at all". **Outcome:
  confirmed, with one leg refuted and a sharper finding the hypothesis did not
  predict.** The field is **enforced** as a provenance assertion
  (`_validate_catalog_dict` checks only that `complete` carries an allowlisted
  `stdlib_provenance.source_url`) and **consumed** as a coverage assertion
  (`io_boundary.py:1747` `dst_classification_unreliable`, surfaced at
  `cli.py:4937`; plus the `:1267` unreliability list). Test 1 fires completely:
  measured 14/14, `status == "complete"` ⟺ provenance present, zero divergence —
  the enforced content restates `stdlib_provenance is not None`. Test 2 fires:
  `complete` is both the maximal explicit claim and the value you get by saying
  nothing (`:878` / `:480`), though for catalogue *files* the default is safe by
  accident since it then requires provenance. **The finding the hypothesis
  missed:** the inventory turned up a THIRD input value, `status: overlay`,
  which is checked at `:1137` and erased at `:1174` before the object exists —
  a door password, not a state (Tests 3+4, verdict FOLD; five-shape producer
  trace confirms zero stored producers, shape 5 finding only the erasure site).
  **And the sharpest one, the reverse of what was predicted:** `status` does not
  gate the one thing that grants confirmability — `module_io_is_enumerated`
  reads `stdlib_module_completeness` and never consults `status`, so python is
  `complete` with 1 audited module, rust `complete` with 0, erlang `complete`
  with 0. Live silent bug: erlang declares `complete` on the strength of an
  `erlang.org` URL while carrying **zero** `subprocess` rows and filing its
  shell-out `os:cmd` under `env_read` — so `dst_classification_unreliable` is
  False for every Erlang chain (WI-jupaf, filed earlier the same day from the
  INV-gahuz measurement; this audit supplies why it was reachable). **Leg 3
  refuted:** the missing-file `complete` is not smuggling — `load_catalog`
  returns `is_supported=False` and `status` merely hits its dataclass default;
  the "exists" question has its own field and consumers check it. Kept with a
  written re-evaluation trigger (fires the moment any consumer reads `status`
  without checking `is_supported`, or constructs `IoBoundaryCatalog` outside
  `_from_dict`). **[Fired, and closed 2026-10-28, WI-daruz:** both legs held —
  `merge` and the missing-file path construct directly, and four readers
  read `.status` unchecked — but the hazard they guarded was already fixed by
  WI-gofah: a missing file now stamps `status: unsupported`, so no reader can
  see a default `complete`. KEEP closed. The field now holds three values
  (`provenance_declared` / `in_progress`, which a file declares, and
  `unsupported`, which only the missing-file path sets), with `overlay_only`
  a separate flag; new trigger: a reader that treats any status other than
  `provenance_declared` as a completeness claim.**]** No new axis declared — remedy is naming/documentation plus one
  small fold. Two items filed: WI-maduh (document what it enforces vs. what
  gates verdicts), WI-sihiz (fold `overlay` out of the completeness field).
  Full write-up:
  `~/hypergumbo_lab_notebook/concept-audit-io-primitives-status_08122026.md`.

- **2026-08-27 — `Edge.meta["call_construct"]` × `Symbol.kind` ×
  `IoPrimitive.kind`.** Trigger: cadence (80 commits vs. threshold 72); suspect
  nominated by the agent from the day's INV-vivok reading and chosen by the
  human. Hypothesis: `call_construct` and `Symbol.kind` both answer "what
  syntactic form is this?", so one of them is really answering "what did the
  resolver figure out?". **Outcome: partially confirmed — the predicted leak
  was REFUTED and a sharper one found underneath.** Test 1 kills the
  redundancy leg outright: across 261,277 resolved call edges `call_construct`
  and the callee's `Symbol.kind` disagree **85.8%** of the time, so they are
  not one fact in two homes (and `external_symbol` was already ruled CANONICAL
  by audit-findings 0007). **But the disagreement structure names the real
  leak:** `call_construct` describes the CALL SITE's syntax while `Symbol.kind`
  and `IoPrimitive.kind` describe the DEFINITION's construct — two questions
  whose vocabularies overlap lexically in exactly `{function, method}` — and
  `verify_claims.py:3059` joins them with bare `in` (`construct in
  module_kinds[...]`). 8 registered `edge_meta` values against
  `IoPrimitive.kind`'s undeclared `{function, method, attribute}`; 6 of 8 can
  never be members, and `attribute` can never be matched at all. Measured
  where the join actually runs (external callees matching a catalogue row) it
  disagrees **71.8%** (3,355/4,672). **Harm today is ZERO and the zero is
  defended**: only 3,176 of 261,365 stamped edges reach a method-keyed module,
  0 with a non-overlapping construct, because erlang and haskell — which
  contribute all 56,251 unmatchable stamps — have zero method-keyed modules and
  `continue` before the test. Positive control proves it is nonetheless live:
  the identical synthetic edge reports `[]` with `method` and
  `['std::fs::DirBuilder']` with `macro_body`/`remote`/`application`. Five
  values are off-axis (`application`/`pipe` are synonyms for `function`,
  `remote`/`local` are `call_locality` at 89.7% endpoint-derivability,
  `macro_body` is a CONTEXT that destroys a recoverable construct on 533 edges
  that target a `method` symbol); `constructor` is CANONICAL and explicitly
  defended by INV-kahig. Adjacent sweep found the **root cause, and it is
  general**: `MetaKeySpec` has no value-vocabulary field at all — it governs
  where a key may appear, who writes it and how often, but never what values it
  may take, so `Symbol.kind`/`Edge.edge_type`/`Edge.evidence_type` each have a
  value registry plus drift linter while `Edge.meta[*]` has key governance
  only. Also 34 emitted meta keys are unregistered, two of them written by
  `make_unresolved_edge` itself on 158,375 edges (a first pass reported 36 —
  `evidence_type`/`evidence_lang` are typed fields `ir.py:993` folds into the
  serialised meta, and had to be excluded). Four items filed: INV-pimir (the
  join), WI-kohig (the five folds), WI-lijaz (unregistered keys), WI-fazad
  (`IoPrimitive.kind` undeclared, comment omits `attribute`); corpus-wide
  evidence added to INV-tanom and a shipped/unshipped split reported on
  WI-vusot rather than re-filing either. **Process finding: this domain was
  audited on 2026-08-20 and left no findings document and no Examples entry**,
  so the cadence advanced while the trail did not; that pass folded exactly one
  off-axis value (`method_group`, WI-diruk) and stopped, and this run found
  five more — the playbook's own "enumerate past the fixture" lesson recurring
  inside the audit procedure. `scripts/concept-audit-record` now REFUSES to
  advance the state unless a findings document for the suspect domain exists
  AND postdates the previous record (`--force` overrides, loudly): the first
  cut of that gate matched only on name and would have passed 2026-08-20,
  since the April-era `docs/audits/0012-evidence-type-cluster-d-call-construct.md`
  already existed. Full write-up:
  `~/hypergumbo_lab_notebook/concept-audit-call_construct_08272026.md`.

- **2026-09-01 — the MODULE KEY (`IoPrimitive.module` × `ExternalRef.module_path`
  × the id path slot).** Trigger: cadence (73 commits vs. threshold 72); suspect
  nominated by the agent from the INV-zuvib / INV-hahak / INV-fofoj family and
  chosen by the human; run on dev `26d2995302`. Hypothesis: the slot a call is
  matched on smuggles three questions — the qualifier written at the call site,
  what the import table resolves it to, and what the catalogue row is keyed on —
  and when they disagree the lookup returns nothing rather than erroring.
  **Outcome: confirmed — and the leak was already in the tracker as ~15
  separately-filed analyzer bugs, because no document said what the field was
  FOR.** Inventory: 3,079 catalogue rows over 15 languages (482 distinct
  `(lang, module)` slots; `IoPrimitive.module`'s own docstring admits "module
  **or class path**") and 65,187 external refs over 21 repos / 10 languages, of
  which 7.8% are not a single module identity at all (a comma-joined cpp
  `#include` set 6.2%, the `external` sentinel 1.5%, bash `redirect` 0.1%), and
  the 88.1% that are module-shaped still carry a namespace, a TYPE, a global
  object VALUE (`process`, `window`), or a receiver VARIABLE name (objc writes
  `module_path=receiver_name` literally: 1,102 of 4,207 objc+swift refs, 26%).
  Pair 1 namespace-vs-type: **all four tests fire** — 22 slots carry more than
  one `IoPrimitive.kind`; `testing` and `testing.T` share the slot and the
  predicate; the matcher infers type-vs-package from the CASE of the value, Go's
  convention applied to all 15 catalogues. Pair 2 identity-vs-sentinel: Test 2
  fires, **KEEP** — guarded by `_UNRESOLVED_MODULE_PLACEHOLDERS`; trigger
  written (any catalogue row whose module is literally `external`/`redirect`).
  **[Fired before it was written, closed 2026-10-28, WI-daruz:** `io_primitives/
  bash.yaml` had shipped four `module: redirect` rows since 2026-08-14, so
  `redirect` was never a sentinel — it is the shell's own namespace and the
  module-key axis now files it under `namespace`. The KEEP rested on a
  mis-measurement ("no catalogue row matches it"). `external` stays a
  sentinel.**]**
  Pair 3 qualifier-in-MODULE-slot vs NAME-slot: Test 2 fires, **DEPRECATE, fix
  the producers**. Silent bugs, each verified through the production classifier:
  **F1** the suffix arm has no capitalisation test, so sops'
  `context.String("input-type")` — a CLI flag read on a `*cli.Context`
  parameter — is classified `net_send` via `github.com/gin-gonic/gin.Context`
  (INV-safig's remedy biting back: appending the type made `Context` a
  matchable suffix); 1,090 rows exposed, 32 of 1,676 cohort boundaries decided
  by the heuristic arms, 8 of 9 shapes right and 1 wrong → INV-dijor, fixed the
  same day. **F2** `receiver_type_hint` is stamped by six analyzers and read by
  two linkers but by neither `io_boundary.py` nor `taint.py`, the two that
  guess the type from capitalisation (Step 4.5 five-shape trace: zero hits at
  that seam) → WI-monul. **F3** INV-fofoj's java half is a NAME-slot defect
  (`name="System.in"` misses, `name="in"` hits `java.lang.System.in`) — the
  same defect as INV-januj, which was filed python-only. **F4** that defect is
  cross-language: 3,515 refs re-state the qualifier, 299 miss a row they would
  otherwise hit, 58 genuinely new boundaries (a lower bound; `System.out` ×51).
  **F5** INV-kotob confirmed and sized (26%), its emission site located, and the
  matcher's Swift carve-out already encodes the defect as a supported case.
  Audit-level finding: `edge_type`, `Symbol.kind` and `evidence_type` each have
  an axiom, a registry, a consumer helper and a drift linter; **the module key
  had none of the four.** Action: ADR-0050 (io-boundary axis) and ADR-0051
  (module-key axis: the slot names the STATIC OWNER PATH — namespace or type —
  never a receiver variable, a set, or a sentinel), landed the same day as
  WI-kurod / WI-kijup / WI-mubup (`module_key_axis.py`,
  `scripts/check-io-boundary-drift`, the axis lint widened to `io_boundary.py`,
  the FALSE `free-text` declaration on `ExternalRef.module_path` retired);
  WI-livar ruled (a) and closed; WI-zozun (arm 2 decides by parent agreement,
  not case value) landed 09-02; WI-virav holds the annotation of the ~18-item
  pile against the axiom. Three instrument errors are recorded in the write-up
  (a vacuous coldness assertion, a sentinel classifier that swept 929
  `<string.h>` headers into "sentinel", an over-claim about WI-lipis's java arm
  refuted by probe). **Process finding, the mirror of 2026-08-20's:** this
  audit left the full trail — write-up, ADRs, items — and never ran
  `scripts/concept-audit-record`, so the state stayed on `call_construct`/08-27
  and the cadence hook fired at "104 commits" on 09-03 when the true count was
  31. The record was written retroactively on 2026-09-03 with the audit's own
  SHA and the write-up's mtime, not the recording commit's. A trail without
  bookkeeping over-fires the hook; bookkeeping without a trail silences it —
  the recorder guards the second, nothing yet guards the first. Full write-up:
  `~/hypergumbo_lab_notebook/concept-audit-module-key_09012026.md`.

- **2026-09-06 — the TAINT LABEL (`TaintSource.taint_label` ×
  `AUTO_SOURCE_LABEL_MAP` × `TaintFlowConstraint.source_taint`).** Trigger:
  cadence (75 commits vs. threshold 72) plus signal 1 — the WI-dozul DNS ruling
  made that morning exposed one leak on the label; suspect nominated by the
  agent, chosen by the owner; run on dev `278d1c5fed`. Hypothesis:
  `untrusted_input` names two facts — an outside party controls the value's
  BYTES, and an outside party merely CHOSE it from a constrained set — and every
  claim, sink and precision number treats them as one. **Outcome: confirmed,
  narrowly.** Inventory: seven labels, DERIVED not listed (`all_source_labels`,
  INV-todas); 324 catalogue names mint `untrusted_input` (net_recv 89, ipc_recv
  148, db_read 87); read one by one, **24 (7.4%) are choice-shaped** — `accept`
  ×10 (a peer address, seven languages), erlang `inet` DNS ×7, exit status ×7
  (`os.wait*`, `Child.wait/try_wait`). Producers: six literal/assignment sites,
  zero helper/f-string/dict (five-shape trace run). Consumers: ONE equality
  (verify_claims.py:4621), no hardcoded sets. Pair 1 content-vs-choice: **T1, T2,
  T4 fire** — the property is derivable from nothing the row carries (`net_recv`
  holds `recv` and `accept`; `ipc_recv` holds `check_output` and `os.wait`), the
  minting map reads the label as the APEX ("the far side had a say", ADR-0049
  ruling 1's letter) while every claim reads the PEER ("the command-injection
  question", generic-taint-claims.yaml:56-59). Verdict **DOCUMENT now, PROPERTY
  later, no label split (WI-vazal), no boundary split (WI-dozul)**: the spec's
  label paragraph now states what the label asserts and does not; the per-row
  `value_shape` attribute is recorded on WI-gohok as the SOURCE-side half of its
  open "computed-into vs selects" mechanism, judged first on T2's pre-registered
  DNS delta. Pair 2 exit status: `os.wait*` / `Child.wait` mint on eight bits
  while `call` / `check_call` / `system` / `Run` / `Command::status` do not —
  INV-lozat's thread had already called it "a disagreement with two shipped rows
  rather than an oversight" and nothing was filed → **KEEP, FILE**: WI-lanos,
  sequenced behind WI-dozul under the same rule and the same measurement.
  Adjacent: **`TaintSink.trust_level` is a documented knob nothing reads** —
  cli.py:5985 promises "raising `trust_level` on a sink that is safe in context",
  65 of 66 literal sites say `untrusted`, the one `trusted` (test_taint.py:3043)
  tests merge precedence only, zero attribute reads in src → WI-lukoz (P2,
  implement-with-disclosure or deprecate the promise). `sink_zone` vs the write
  boundary: T1 fires for the built-in nine (surjective map, `ipc_send` +
  `process_send` → `ipc`) but the zone axis is the CLAIM-facing vocabulary and
  holds project-local values with no boundary — **KEEP**, trigger written.
  Vocabulary validation (labels, zones), sanitizer-label disjointness,
  `confidence`/`analysis_method`: clean or audited this week elsewhere. Harm is
  UNMEASURED (no adjudicated finding in 0006/0010/0012 roots at a choice-shaped
  source); the measurement is T2's. Recorded with `scripts/concept-audit-record
  taint-label` the same hour. Full write-up:
  `~/hypergumbo_lab_notebook/concept-audit-taint-label_09062026.md`.

- **2026-09-10 — `Edge.meta["call_construct"]`, the fold-residue key's own
  value family. AUDIT A FOLD TARGET: it is where the last audit put everything
  that did not fit, and nothing audits it.** Suspect nominated because WI-dosuh
  added a value and *no consumer read it*. **The nomination's own inventory was
  wrong and that is the first lesson**: a grep for the `call_construct=` kwarg
  found 4 values and concluded "nobody is looking at this field", while the
  `meta={"call_construct": …}` dict-literal form holds **126 of 140 emit
  sites** — Step 4.5's point arrived at the hard way, on the *inventory* rather
  than on a verdict. True inventory: 12 values, all with live producers (five-
  shape trace: literal kwarg, dict-literal, assignment-to-Name at
  `haskell.py:504`, zero f-string, zero dict-subscript), so **no verdict rests
  on "no producer"**. Consumers: **15 comparison sites, every one `== "method"`**
  — 10 of 12 values never branched on, and `py.py:7051` says so outright.
  Verdicts **10 CANONICAL / 2 DEPRECATE-NO-FOLD**: `macro` (erlang.py:562)
  restates `evidence_type="macro_expansion"` on a second axis — the exact
  rationale recorded for ejecting `interface_dispatch` — and tree-sitter
  expanded nothing there, so no source construct exists to name; `macro_body`
  (rust.py:3123) names *where* the call was found, with no uniform fold target
  because the extracted callee is variously `Self::`-qualified, `::`-qualified
  or bare (T4). **SILENT BUG:** `verify_claims.py:3908` membership-tests a
  `call_construct` value against `module_kinds`, built from `catalog.primitives`
  and therefore holding `IoPrimitive.kind` values — vocabulary exactly
  `{function, method}`. Two tokens coincide; the other ten can never satisfy the
  gate, so the method-starvation route silently dies for elixir, erlang,
  haskell, ocaml, rust, dart, csharp and javascript. **The self-implicating
  verdict is the load-bearing one:** `assignment`, added by the auditor hours
  earlier, is CANONICAL *only under an amended axiom* — the registry's own
  defence of `constructor` (INV-kahig) already establishes the key describes the
  construct that produced a call-family edge, not "the syntax of a call", so the
  axiom is one word too narrow and the amendment ships with the verdict rather
  than after it. **Enforcement finding: INV-tadup is a DENYLIST** (four ejected
  values, with a positive control) — right for regression, blind to a value it
  has never seen, which is how `assignment` shipped through every gate in the
  repo unreviewed. Adjacent: **`meta["receiver"]` CONFIRMED LEAK** *(its
  keep-trigger — "if a consumer needs to query class and shape
  independently" — fired: `method_call_recovery` branches on `field_chain`
  alone. Re-verdicted OK by the WI-kosup sweep (WI-mujug note, 2026-10-28):
  both readers' value sets match the producers' and a partition test guards
  it. New trigger in `axis_meta_keys`: a consumer needs the CLASS of a
  `field_chain` receiver — WI-daruz)* — 9 values
  splitting into syntactic shape (`qualified`, `field_chain`, `bare`) and
  resolution outcome (`typed_var`, `stdlib`, `external`, `constant_external`),
  where `external` is the very thing `remote_external` was ejected from
  `call_construct` for naming: *the leak was folded out of one sibling key and
  left live in the other*. `resolution_quality` mixes quality and mechanism with
  near-synonyms `typed`/`typed_receiver` → DOCUMENT. `visibility` **null result,
  recorded** so nobody re-derives it. → WI-dapap (axiom, gate, allowlist, two
  drops), WI-mujug (the sibling keys). **Filed as a SURVEY, not an audit-findings
  doc, and the reason is a finding**: `validate_against_registry` requires a
  per-value registry the axis does not have, so the format correctly refuses to
  check it — conversion trigger written into the document. The cadence recorder
  could not see `docs/surveys/` either; that was fixed rather than `--force`d,
  since a recorded audit with no discoverable write-up is the one outcome the
  gate exists to prevent. Full write-up:
  `docs/surveys/call-construct-value-family-audit.md`.

- **2026-09-17 — `AnalysisRun.silence_reason` vs
  `limits.skipped_passes[].skip_reason_code`** (cadence hook, 76 commits).
  *(The skip-host field was renamed to `silence_reason` in schema 0.20.10 as
  this audit's own verdict A — both hosts now spell it the same way. The old
  name is kept throughout this entry because it is what was measured.)*
  **Partially confirmed.** The two fields share one closed vocabulary and are
  documented as "one channel, two fields" split by *did the pass run?*. Measured
  on one ordinary repo: **130 of 162 passes carry `no_candidate_files` — 48 via
  `silence_reason`, 82 via `skip_reason_code`.** T1 FAILS: the host is chosen by
  `LANGUAGE_EXTENSIONS` membership (0 in-taxonomy analyzers use the silence
  field, 75 use the skip field; 26 out-of-taxonomy use the silence field) and by
  whether the analyzer returns a bare `AnalysisResult()` or a run with
  `files_analyzed=0` — **producer registration and implementation detail, not a
  property of the silence**. Verdict DOCUMENT, not Deprecate: the skip host has
  no `files_analyzed` to derive the value from, while on `AnalysisRun` the value
  *is* `files_analyzed == 0` by construction (48 of 79 runs carry a derived
  restatement), which is *why* the hosts look overlapping. **The stated ground
  for the split is refuted on evidence:** the module says a
  `dependency_unavailable` pass "HAS NO AnalysisRun … no carrier in existence to
  stamp", but `base.py:4017` returns `run=run` — the carrier exists, carries the
  INV-pitab grammar warning and a duration, and `collect_analyzer_result`
  discards it because the append sits only in the `else` of `if is_skipped:`.
  **SILENT BUG (live repro):** that warning, added specifically "so consumers
  reading the AnalysisRun later see the gap", never reaches output for the
  population it was written for. **SILENT BUG:** spec §1317 says an
  out-of-taxonomy analyzer finding no files is recorded in `skipped_passes`
  "either way" — measured, **26 of 35 land in `analysis_runs` instead**. T4
  CONFIRMED: the State A/B/C classification that is the axis's entire stated
  reason for existing lives **only in prose comments**, and its one branching
  consumer re-derives it as `!= NO_CANDIDATE_FILES` — a hardcoded set caught at
  n=1, on a vocabulary that grew 6→7→8 in two months. **The grep-first producer
  trace was mis-aimed** and returned zero producers for two values that have
  live ones (ternary/conditional forms); the AST re-trace is what produced the
  table — a sixth miss category for Step 4.5: *values emitted only from a
  conditional expression*. Four falsifiable checks came back CLEAN and are
  recorded so nobody redoes them (no `depends_on`↔`skipped_passes` key-vocabulary
  mismatch across 38 literals; no crash double-counting; no phantom values; `""`
  unreachable in production). Adjacent sweep: the word *skipped* names five
  things in the IR, three dead or vestigial (`AnalysisRun.skipped_passes` legacy
  mirror 0/79 populated, `limits.skipped_languages` dead per WI-nihir,
  `AnalysisResult.skipped` not equivalent to its own host). → **WI-mamiv** (host
  rule + union helper), **WI-gidid** (filed `needs_human_review` on the
  claim that it re-frames the owner decision ADR-0056 item 5 reserved — not
  "should we *emit* an AnalysisRun for a pass that never ran" but "should we
  *keep* the one we already made" — **an argument this audit then WITHDREW on
  evidence; see Outcome**),
  **WI-gisor** (spec), **WI-punod** (state mapping + two latent traps);
  cross-linked to **WI-luvud**, the mirror image filed hours earlier. **Filed in
  the lab notebook, not `docs/audits/`**, because the verdicts are
  Deprecate/Document/Keep rather than the CANONICAL/FOLD/DEPRECATE-NO-FOLD
  trichotomy the audit-findings format and its property test require —
  `docs/audits/README.md` §Scope tells such audits to propose a sibling format
  rather than shoehorn. Full write-up:
  `~/hypergumbo_lab_notebook/concept-audit-pass-silence-host-boundary_09172026.md`.
  **Outcome (2026-09-18).** Owner ruled verdict **A** — one name, two hosts;
  the skip field was renamed and the ROUTING deliberately left alone, since
  re-routing needs an `AnalysisRun` for 75 passes that never ran, which is the
  ADR-0056 item 5 decision reserved to the owner. `WI-mamiv` / `WI-gisor` done,
  `WI-gidid` **downgraded P2→P3**: its re-framing above was withdrawn after the
  discarded record was actually dumped and found near-vacuous — every
  non-default field already in the skip entry, and `toolchain` bare *precisely
  because* the grammar it would report is the missing thing. **Two lessons the
  audit itself supplies, both about what an audit cannot see:** (1) it ran one
  repo at DEFAULT settings, so it could not see a pass landing in NEITHER host —
  a third outcome only an opt-in flag opens, and no CI run or bakeoff sets one;
  *name CONFIGURATION coverage beside corpus coverage when saying what a
  measurement did not reach*. (2) It audited where the silence is REPORTED and
  never asked whether the dispatcher's input to that decision was sound; it was
  not — `INV-homur`, six analyzers read extensions the profile does not count,
  so passes were skipped as `no_candidate_files` having never looked (359→367
  symbols on one 19-file repo). *An audit of a field should also audit the
  predicate that decides what that field gets to say.*

- **2026-09-23 — `IoPrimitive.kind` (the catalogue's `functions:` /
  `methods:` / `attributes:`).** Trigger: cadence (79 commits) plus signal 1 —
  INV-fugus was the third per-row fix of one contradiction. **Confirmed.** The
  catalogues state three rules in their own notes: java.yaml and kotlin.yaml
  key on what their ANALYZER stamps ("java's analyzer stamps
  call_construct=method"); cpp / scala / python / WI-komun key on whether a
  VALUE supplies the callee's owner; rust.yaml and INV-pimir's statement key on
  what the callee IS. Scala holds two of them in one merged catalogue. Every
  consumer that branches on the value needs the second reading. The starvation
  gate's premise is false on the main path: with a definite module slot the
  matcher never reads `kind`. Instrument: a same-edges A/B over 21 fresh
  surveys that re-kinds only the rows with no value receiver. It cut **both
  ways**, and that is the lesson worth carrying: JS `process` was
  classified-yet-starved on 6 of 9 JS-bearing repos (WI-komun exempted it,
  then WI-kikar made it reachable, and neither checked the coverage gate), yet
  the same re-kind LOSES 41 Java classifications through a second
  construct×kind join (the INV-nizom arm, io_boundary.py:1161), and silences
  76 real static calls in sbt whose qualifier the Scala analyzer drops. So a
  kind that looks wrong can be compensating for a consumer, and fixing the row
  first moves the harm. Also found: 16 Swift constructor rows that can never
  match, whose BOUNDARIES are mostly wrong too (a mis-keyed kind hid
  mis-keyed boundaries), and Scala `Process(cmd)` never classified (INV-zumin
  had closed on a synthetic edge). One instrument error, caught before use:
  the first probe omitted `dst_ref` and showed ObjC matching nothing. →
  INV-zikab (axis; the axiom is the owner's call, since two shipped rulings
  collide), INV-dihun (the contradiction, fourth occurrence), WI-narij
  (Scala); evidence added to INV-pimir, WI-kilap, INV-gujoh, WI-fazad. Full
  write-up: `~/hypergumbo_lab_notebook/concept-audit-io-primitive-kind_09232026.md`.

(Future audits append here.)

- **2026-10-30 — consumer agreement (`consumer-agreement`, WI-borib).**
  Trigger: the input filed after audit #20 for the one critique shape it had
  no scope for -- two consumers deriving one fact separately. Method: four
  read-only sub-agents on the pinned tree (a17367f254), one per family
  (reachability, ranking and scope, counts and pass disclosure,
  classification and tier), AST walks for every derivation; the orchestrator
  measured each separate pair on one default survey per language family and
  read every disagreement it counted. **Confirmed**: of 17 facts, 12 are
  derived separately. On real output: five test predicates, so ripgrep's
  `#[test]` functions are 434 of dead-code's 817 candidates while slice calls
  them tests; dead-code and test-coverage contradict on overrides reached by
  `dispatches_to`; taint ignores `io_target_kind` where io-boundaries honours
  it. Write-up `docs/audits/0026-consumer-agreement.md`; 14 items, WI-vosop
  decided. The lesson worth carrying: re-taking WI-vosop's harness-vs-survey
  diff edge by edge found a Rust binding that depends on FILE ORDER -- the
  harness walks files, a survey sorts them, and the two produce different
  call graphs from one analyzer. An instrument that imitates a pipeline
  inherits none of the pipeline's ambient state unless it is told to.

- **2026-10-28 — reader census (`reader-census`, WI-kosup).** Trigger: the
  input filed after audit #19, scope widened by the owner on 10-25. Method:
  six read-only sub-agents on one pinned worktree (02a25bba56), one per scope
  (fields, meta keys, knobs and catalogue keys, functions, vocabulary subsets,
  keep-with-trigger verdicts), AST walks over the six emit/read shapes, each
  reader classified display / presence / branch; the orchestrator re-checked
  the highest-impact claims. **Confirmed in all six scopes**: 9 fields to
  delete and 4 to wire, 115 registered meta keys with no production reader,
  6 readers keyed to keys or values nothing writes (the worst a hand-written
  framework_role subset that misses the IPC linkers' f-string values), 5
  catalogue loaders that ignore unknown keys, 269 unchecked vocabulary subsets,
  and 44 keep-with-trigger verdicts of which 9 had fired with nobody acting
  and none is evaluated by anything. Write-up `docs/audits/0023-reader-census.md`;
  14 action items and 4 named decisions. The lesson worth carrying: the
  sweep's first live finding was the orchestrator's own merge of the same
  day -- a guard function added as test-only, which the test-only ratchet
  would have flagged on the next full suite.
- **2026-10-22 — vocabulary since the last audit (`vocabulary-since-0923`).**
  Trigger: cadence (683 commits against a threshold of 72). Owner-requested,
  pinned to merged dev `e9215548f6` so in-flight work could proceed, with
  findings reconciled against later commits afterwards. Method: six read-only
  sub-agents on one pinned worktree, with no tracker, git, smart-test or corpus
  runs. Five each took one TERM across every consumer, not one subsystem. The
  sixth was neutral and got no hypothesis. The orchestrator re-checked the
  highest-impact claims itself. **Confirmed in five of six families.** The
  neutral agent's top nominee (catalogue trust/tier/provenance) was the
  family one primed agent had, and both agents reached the same three defects
  independently, which is the cross-check that design was for.

  The lesson worth carrying is that the audit's first silent bug was the
  orchestrator's own merge from the day before. WI-sitaf put Go's blank `_`
  into `stmt_defuse`'s "defines" slot as a positional placeholder. Two
  consumers read it as a variable: `inherits` made it an heir with no
  recorded use, and the received-position seed read `{"_"}` as an untracked
  source. `_, err := get(); fmt.Println(err)` and `s, _ := tok.(string)`
  turned from exit 3 into a false `violated`. The fix's own corpus A/B had
  not caught it, because the cohort's verdicts were already `violated` with
  evidence capped at 100, so new false rows were invisible. Reverted first,
  then refixed with positions in their own channel.

  Other confirmed findings:
  - finalize re-derives every `evidence_derived` confidence, erasing ADR-0039
    ruling 6's resolver interpolation on every published resolved edge;
  - `calls.src` has no written contract, although anchors (file, type, Go
    variable) are mandated, so the magnet pass, dead code and test-only
    reachability each read an anchor differently;
  - catalogue tier code calls a command-line-named in-repo file `in_repo`
    against ADR-0061 ruling 1;
  - `slice --io-boundary` reads only the scalar boundary;
  - a caveat counts names as "rows".

  Owner verdicts are recorded per family in the write-up, plus one owner
  decision: argv mints `untrusted_input` as well, and `document.cookie`
  moves to browser storage keeping `host_secret`, measured first. Also new:
  a SIXTH producer-emit shape for Step 4.5, a string method applied to an
  AST node type (`pony.py:327`, `node.type.replace("_definition", "")`).

  Filed: 19 items tagged `concept_audit_20261021`, and WI-sitaf reopened.
  Full write-up:
  `~/hypergumbo_lab_notebook/concept_audit_10212026/concept-audit-vocabulary-since-0923_10222026.md`.

- **2026-11-21 — entry-point kinds (`entry-point-kinds`).**
  Trigger: cadence (766 commits against a threshold of 72), with the domain
  chosen by the owner from a filed question (WI-holud): PR 4's tie order put
  kind `main_function` in the program-start rank, and the kind carries three
  concepts. **Confirmed.** `main_function` holds the language-convention
  main, 33 `application` rows (Flask, FastAPI, Tornado, IOApp and others) and
  8 `entrypoint` rows, of which six are decorator-keyed on a call and can
  never fire. 24 of the 49 kinds have had no producer since #331. Five
  hand-written kind sets (tie order, `slice --entry auto`'s boost, sketch
  groups, request ingress, the main/guard dedup) disagree with each other.
  Silent bug: the main/guard dedup drops a Tornado `Application` and a Flask
  `app` from any file that also has a `def main()`.

  The lesson worth carrying is from the review, not the audit. The first
  proposals were checked against ADR-0024, ADR-0027, ADR-0028, ADR-0039 and
  ADR-0056 before the owner ruled, and all four changed: "a registry of
  roles" was ADR-0024's full-axis pattern, already owed because readers
  branch on groups of values; the 24 producerless kinds were not one
  omission (ADR-0056) but 1 delete, 22 folds and 1 keep that needs a
  producer; and a claim made in that review (an Electron row "already
  detects" the preload bridge) was false, found only because the revision
  agent was told to verify it on a probe. A keep-with-trigger written as a
  grep recipe has no watcher: the drift test of the full axis is the watcher.

  Owner rulings (2026-11-21): program start is manifest bin, convention
  main, main guard and `electron_main` only; server-hosted application
  objects get their own kind, `hosted_application`, ranked with routes,
  shipped only if a service with no main still auto-slices from its app or a
  covering route; the producerless kinds are removed and `electron_preload`
  gets a producer, at schema 0.22.0.

  Built in one PR: the axis is declared in `docs/adr/0063-entrypoint-kind-axis.md`,
  with its registry in `entrypoint_kinds.py` (one role per kind; every
  reader asks for a role) and its drift check inside
  `scripts/check-symbol-kind-drift`. Two later rulings the same day: the
  sketch keeps its headings, declared per kind in the registry, and
  `spa_bootstrap`, `electron_preload` and `android_activity` are hosted
  applications.

  Filed: WI-jilik, WI-giron, WI-fasij (the build, one PR), WI-rafop,
  WI-hamiz, with WI-duzif standing. Full write-up:
  `docs/audits/0027-entry-point-kinds.md`; evidence
  `~/hypergumbo_lab_notebook/fast_smart_test_build_11172026/audit/`.

- **2026-11-25 — how a call's target was chosen (`call-target-resolution`).**
  Trigger: an owner ruling (2026-11-24: mark how every edge was resolved,
  count, then decide what a name-only match is worth) and the cadence hook
  (255 commits against a threshold of 72). **Confirmed, with one leg
  refuted.** "By what evidence was this call's target chosen" was written in
  seven places: receiver-flavoured `evidence_type` values, `resolution_quality`,
  the outcome half of `receiver`, `binding`, a grade inside `confidence`, the
  shared resolvers' `match_type` (which never left the resolver), and one
  analyzer's route constants. None was total. A method bound through a typed
  receiver had six spellings across ten analyzers. On 28 repositories 39,223
  of 95,105 resolved call edges said nothing, and 14,273 of those had another
  in-repository symbol of the same name and kind.

  Two lessons. **Read the producer before folding a flag.** The first draft
  folded `disambiguation_fallback` into the new mark as "resolved by name
  alone"; its producers set it from `len(candidates) > 1`, so it says a pick
  was made, which is the one thing the mark was designed not to hold. The
  fold would have pinned 36 sites of a flag another invariant wants more
  of. **Keep the derivable out of the vocabulary.** The mark names what
  scoped the search (`import`, `same_file`, `name`, ...); how many candidates
  there were is counted from the nodes, so "picked by declaration order" is
  `same_file` crossed with a count, not a value.

  Silent bug: the magnet detector excludes every evidence type but two as
  "receiver characterised", and `ast_method_inferred`, stamped on a method
  found by name on an untyped receiver, is 7,668 edges it cannot see.

  Built with the audit, no behaviour change: `Edge.meta["resolved_by"]`,
  declared in `hypergumbo_core/resolved_by.py`, passed at every call-family
  creation site (`scripts/check-resolved-by-sites`), with the older spellings
  pinned per file to shrink only. Filed: WI-hirol (the mark), WI-gilip (the
  folds, per language), WI-topit (the detector), WI-dolib, WI-marig. Full
  write-up: `docs/audits/0030-call-target-resolution.md`; evidence
  `~/hypergumbo_lab_notebook/resolution_mark_11252026/`.

- **2026-12-03 — what a stub says about its receiver (`receiver-facts`).**
  Trigger: an owner ruling (2026-12-02: audit the receiver keys before the
  first design commit of the shared pass's step 1) and the cadence hook (584
  commits against a threshold of 72). **Confirmed.** The keys a call stub
  carries about its receiver answer three questions under one word: where
  the receiver expression came from, what type the analyzer concluded for
  it, and where the call site sits. The origin question had five partial
  homes, the type question one, and four keys are the third thing, the call
  site's lexical position. A new `receiver_origin` key would have been one
  more home of the first question unless it took over the others. **Say
  which question a new key answers before naming it**, and write it only
  where no older key already answers: `receiver_origin` goes on a stub that
  carries none of `receiver_type_hint`, `qualifier` and `super_receiver`.

  Silent bugs: a stub that stands for several call sites states ONE site's
  receiver facts. Six keys vary by call site and were not declared
  `per_call_site`, so the fold kept the first site's value and marked
  nothing (a C++ function that writes `A y;` and `A z("n");` had one stub
  with `argument_count: 0`). The registry text of two keys was not what
  their producers do. And `receiver` is also a boolean inside a
  `parameters` entry, which a grep for the key finds beside the edge label.

  Owner ruling 2026-12-02: one nested `receiver_origin` fact and one
  per-argument list on a stub. Filed: none (the folds ride with each
  language's step 1 commit). Full write-up:
  `docs/audits/0031-receiver-facts.md`.

- **2026-12-08 — what an object-creation edge points at (`instantiates`).**
  Trigger: the cadence hook (529 commits against a threshold of 72); the
  owner asked for the audit and left the domain to the agent, which took the
  subject of most commits since the last one (ADR-0064 step 8's
  constructions). **Confirmed.** One label holds two relationships: "creates
  a value of type T" (dst a type) and "runs initializer I" (dst a callable).
  Which one an edge states is chosen per language (Ruby the initializer;
  Python, Java, JS/TS, Dart, PHP, Scala `new`, Rust the type), per resolution
  path (C#: the constructor when the analyzer finds one, else the class) and
  per producer (scip-typescript, on by default, adds `calls` to the
  constructor beside the syntax `instantiates` to the class); C++, Kotlin and
  Swift draw both as two `instantiates`. On 21 trees 14,639 of 55,175 live
  `instantiates` edges point at an initializer. Some constructions are plain
  `calls` (Ruby `.new` of an inherited `initialize`, Scala case classes).

  The lesson worth carrying: **a reader can read a value without naming
  it.** Slice, `symbols`, centrality and metrics take every edge type but an
  excluded set, so `instantiates` never appears in them and the six-shape
  grep finds none of them (Step 4, "Readers by exclusion"). They are the
  readers that counted two edges for one construction.

  Silent bugs: the chosen initializer is lost in the walks (a run-wide
  (class, initializer) pool keeps alive an initializer only a dead site
  chose); method starvation reads the `calls` label (Kotlin `File(p)` starved,
  Java `new File(p)` not); C# binds a construction by name to any symbol of
  the name (152 Polly constructions on a property). The question put to the
  owner, with an independent review recommending the type as `instantiates`
  and the chosen initializer as `calls`: what the edge points at and how many
  edges a site gets. Filed: WI-rapul, WI-dogim, WI-dohoz, WI-hovul, WI-kuhoz,
  WI-losig, WI-gotoz. Full write-up: `docs/audits/0033-instantiates.md`.

- **2026-12-20 — the forked-worker contract.** Trigger: the cadence hook
  (695 commits against a threshold of 72); the owner left the domain to the
  agent, which took the subject of most commits since the last audit (the
  analyzer passes run in forked workers). Suspicion: five names (Pass-1
  state, Pass-2 facts, Pass-2 file tables, a file's effects, shared-back
  tables) for two things. **Partially confirmed.** The three "a file's
  additions, folded in file order" names differ for real reasons (merged per
  worker share, per file, or at module scope); what they share is that the
  merge must apply the serial write's own rule per table (Scala keeps the
  first writer, Erlang and Nim the last), written nowhere: DOCUMENT. The
  leak is elsewhere: "this pass forks" is spelled four ways (three flags and
  a non-`None` `pass2_facts()`), and `pass2_facts()` also says what Pass 2
  reads and, in Bash, where to warm a memo. OCaml and Groovy say "Pass 1
  keeps nothing" with `declares_pass1_state`.

  The lesson worth carrying: **an enumeration of the spellings is a reader
  too.** `parallel_parity.opted_in` lists three of the four, so an analyzer
  that forked only its Pass 2 would run in workers with no parity check.
  None does today (checked on the 105 classes at run time, inherited flags
  included). Filed: WI-bulat. Full write-up:
  `docs/audits/0035-forked-worker-contract.md`.

- **2026-12-27 — a catalogue file's `provenance:` line.** Trigger: the
  cadence hook (274 commits against a threshold of 72); the owner left the
  suspicion to the agent, which took the line the week's work on shared
  catalogue files leaned on hardest. Suspicion: one line says who wrote a
  file, whether the reader trusts it, and what the loader does with its
  rows. **Confirmed.** The line is read at 50 sites and asked five
  questions (trust, add or replace, print, switch on by package use, what
  a pull may do), and the answers do not move together: deleting the line
  of a pulled frameworks file, as eleven messages advised, replaced the
  shipped definition (Flask: 31 patterns became 1), and vouching for a
  file of an unshipped framework switched it off.

  The lesson worth carrying: **a field whose job is to withhold something
  must be checked for the values that do not withhold.** Every predicate
  compared with one exact word, so `comunity` was "not community", which
  every loader read as the reader's own. The inventory step found it only
  because it listed what each reader does with a value it does not name.
  Filed: INV-morid, INV-pogub, WI-homar, WI-ravol. Full write-up:
  `docs/audits/0036-catalogue-file-provenance.md`.

## Relationship to other playbooks

- **Structural Fix and Scope Expansion Protocol** — used when fixing a
  *single* identified violation across multiple language/construct/
  stage instances. This audit is run *upstream* of that protocol: it
  produces the violations the structural fix then handles.
- **Self-Analysis Dogfooding Playbook** — running hypergumbo on itself
  is a frequent trigger for this audit (the long tail of edge types or
  symbol kinds becomes visible in the self-analysis output).
- **Agentic Session Retrospective** — retrospectives sometimes surface
  "we kept reaching for a variant of X". When that observation appears
  in two retros, the trigger condition for this audit has been met.

## When NOT to run this audit

- **Active incident.** If something is broken in production-equivalent
  state (CI down, bakeoff stuck, agent looping), fix the incident
  first. The audit is upstream-of-future-bugs, not response-to-current-
  bugs.
- **Anytime you're under a deadline** — mid-feature, release prep,
  active incident. Audit produces real follow-on work (ADRs,
  migrations). Don't start something with a multi-week tail while
  you're racing toward a deliverable. Audit triggers couple to slack,
  not to deadlines.
- **You don't have a one-sentence suspicion.** "Just looking around"
  produces noise. Wait until you can name the suspected confusion;
  then the audit has a signal to chase.

## Cadence mechanism

Even when no specific signal triggers, conceptual leaks accumulate
silently over development. The audit being purely reactive — "wait
until you notice" — is itself a failure mode (the original failure
mode that produced ADR-0023). The repo ships a session-start cadence
check at `.agent/hooks/_shared/check_audit_cadence.py` that:

1. Reads `.agent/.last_concept_audit.json` for the SHA + timestamp of
   the most recent recorded audit.
2. Counts development commits between that SHA and `HEAD`, excluding
   tracker auto-syncs.
3. If the count exceeds the threshold (default 72, configurable under
   `concept_audit.commit_threshold` in `.agent/tracker/config.yaml`),
   prints a soft reminder. The session-start hook injects the reminder
   into the agent's context.
4. Softens the message to "defer until clean tree" when the working
   tree has uncommitted changes — running an audit while mid-feature
   is one face of the deadline-coupling anti-pattern above.

Threshold derivation (calibrate to your repo if it differs):

- Median ADR-to-ADR cadence on this repo: ≈ 4.5 calendar days.
- Audit-cadence target: ≈ 2× ADR cadence (≈ 3 calendar days).
- Empirical commits/calendar-day on this repo: ≈ 22.
- 3 days × 22 commits/day ≈ 66, rounded up to **72** for a small
  margin.

Tune the knob upward if the prompt fatigues; tune downward if
conceptual leaks slip through unaudited.

When you complete an audit, run::

    scripts/concept-audit-record <suspect-domain>

This updates the state file with the current `HEAD` SHA, the local-
zone timestamp, and the suspect name. Append the outcome prose to
the Examples section above by hand — each entry is a unique
narrative of what was found, classified, deprecated, kept, etc.,
and that prose belongs to the human who ran the audit, not to the
bookkeeping script.

**The recorder refuses to advance the state unless the audit left a
findings document** — a `*.md` under `docs/audits/` or in the lab
notebook whose name contains the suspect domain (separators and case
ignored) *and* whose mtime postdates the previous record. Both halves
are load-bearing: the 2026-08-20 record advanced the cadence for
`call_construct` with no write-up at all, and a name-only check would
still have passed it because an April-era audit-findings file for that
domain already existed. Pass `--force` when the write-up genuinely
lives somewhere the script cannot see; it records and says so on
stderr. This is the "a silent audit is no audit" anti-pattern made
mechanical.

The same hook carries a second, separate reminder: the archaeology
detect-and-distill round, with its own record
(`.agent/.last_archaeology_round.json`, written by
`scripts/concept-audit-record --archaeology <round>`) and its own
threshold (`archaeology.commit_threshold`, default 72). Recording one
does not silence the other.

The cadence mechanism is complementary to the static drift detection
described in Step 4: the property test catches drift in *known*
value-sets ("did the canonical list and consumer sets diverge?"); the
cadence hook catches *new* conceptual leaks we haven't named yet
("when did we last look across the codebase for this class of bug?").
Both belong; neither replaces the other.

When the cadence hook fires (or any of the six "When to run" signals
above triggers), the next question is *which* domain to audit. That
generative question — "what question have we not asked yet?" — is
what `docs/blind-spots.md` exists for. The blind-spots doc catalogs
recurring question-shapes that empirically go unasked in this
codebase; pick a shape that resonates with recent work and run the
audit's diagnostic procedure against the suspect domain that shape
nominates. Skim the doc when the cadence hook fires; if a shape
matches, you've got your suspect. If none match, broaden the survey
or defer until a signal arrives.
