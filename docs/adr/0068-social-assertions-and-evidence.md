<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ADR-0068: Shared Catalogue Knowledge Is Organized Around Assertions and Their Evidence

Status: Proposed — a draft for the owner's review (2026-12-20); nothing in it is built
Related: [ADR-0047](0047-catalogue-scope-and-user-visible-homes.md), [ADR-0061](0061-catalogue-tiers-for-every-family.md), `packages/hypergumbo-social/` (the envelope format in `envelope.py`)

## Context

`hypergumbo-social` moves catalogue overlays between people. Its MVP is built
around authors: a reader follows public keys, and `pull` installs every overlay
those keys signed, at the `community` tier (ADR-0061). That answers "who wrote
this?" and nothing else. It cannot answer the questions a reader actually has:

- **Is it true?** Nothing in the system checks the behaviour an overlay
  describes. The publisher, the relay and the reader each check format and
  signature; none checks that `some_library.process` really passes its first
  argument through.
- **Is it true here?** A framework pattern written against one Django release
  may be wrong for another. A `library_patterns` row matching `.append(` is not
  version-sensitive at all; it is receiver-sensitive (a list mutates, a custom
  type may not). The domain in which an assertion holds differs by kind of
  assertion, and the envelope records none of it.
- **Should I use it?** Only by following its author, which means an author must
  first gather followers before a correct contribution spreads, and a reader
  must trust a person rather than a result.

An outside review of the branch (2026-12-19, kept in the project folder)
proposed reorganizing the network around assertions: each contribution is a
technical assertion, it collects supporting evidence, contradicting evidence
and the conditions under which it applies, and each reader decides locally
what to trust. The first bakeoff (`WI-hisab`, 2026-12-20) showed the value is
real: one pydantic framework overlay, written from one repository, removed 19
and 102 false positives from two others in the strict `dead-code-maybe` view,
with no candidate added. It also showed the gaps. The numbers lived in a
notebook file, the judgement of which candidates were false positives was
written in prose, and nothing tied either to the overlay's hash so that another
reader could find, check or dispute them.

## Decision

### 1. The unit is the assertion, addressed by content

An **assertion** is one catalogue overlay plus the domain it claims to hold
in. Its identity is its `payload_sha256`, as the envelope's storage path
already is. Authors stay in the record (the signature needs them), but nothing
about an assertion's standing depends on who its author is.

The existing `catalogue-overlay` envelope *is* the assertion record. It gains
one field, below. Nothing else about it changes.

### 2. An assertion states where it applies (`applies_to`)

A new signed field, `applies_to`: a non-empty list of conditions, each one of
these kinds. The kinds come from what the assertion is about, not from one
version field on everything.

| Kind | Fields | Example |
| --- | --- | --- |
| `package` | `ecosystem`, `name`, `versions` (the ecosystem's own range syntax) | pypi `pydantic` `>=2,<3` |
| `runtime` | `language`, `versions` | python `>=3.10` |
| `receiver` | `language`, `type` (qualified name) | python `builtins.list` |
| `convention` | `language` | a naming or syntax convention tied to no library |
| `fingerprint` | `sha256` of the exact source the assertion was written against | one vendored file |

A `convention` condition says out loud that the assertion is about no
particular library, which is an honest answer for many dataflow rows. The
author states the domain; evidence (below) can later show it was too wide or
too narrow.

Project-specific assertions (a company's own policy) are not given a kind:
they belong in that organisation's own channel, not on a public relay.

### 3. Evidence is a separate signed record, about one assertion

A second envelope kind, `evidence`, signed like the first and stored at
`evidence/<subject payload_sha256>/<own sha256>.json` in the same mirrors. It
never changes the assertion it is about. Its fields, versioned by an
`evidence_v` number of their own:

- **subject**: the assertion's `payload_sha256`.
- **method**: what was run, from a short list that grows with use. The first is
  `dead-code-before-after`: one command, with and without the assertion
  installed.
- **environment**: hypergumbo version, the shipped catalogue state hash for the
  family (the same hash `parents` uses), the command and its flags.
- **observed applicability**: the conditions of section 2 that held where the
  evidence was gathered (the package release actually installed, the runtime).
- **observations**, kept as separate fields, never folded into one number:
  - `executed`: the experiment ran.
  - `before`, `after`, `removed`, `added`: counts from the command.
  - `adjudication`: how removed and added candidates were judged (`mechanical`
    with the rule, `human`, or `agent` with the model named), and how many of
    them were looked at individually out of how many.
  - `true_findings_lost`: removed candidates judged really dead (the regression
    the review warned of: the same "38 → 5" can hide "20 → 3").
  - `limitations`: free text.
- **disclosure**: one of `minimal`, `quantitative`, `contextual`, `sanitized`,
  `full`. Only `full` names a repository and commit. `sanitized` carries a
  small, made-up reproduction instead. Lower levels carry less, and readers
  weigh them less (section 5); nothing obliges a contributor to say more than
  they choose.
- **conclusion**: the evidence author's own reading: `supports`, `contradicts`,
  `boundary` (holds in some of the observed domain and not the rest) or
  `inconclusive`.

**The observations and the conclusion are separate fields on purpose.** A
reader may use the counts and reject the conclusion. A negative result is a
normal, useful outcome, not a failure; `boundary` exists so that "works on one
repository, breaks another" is recorded as a finding about the assertion's
domain rather than as a dispute.

### 4. Nothing in the network publishes a verdict

There is no published score, vote or "accepted" state for an assertion. Each
reader computes a decision locally from the assertion, its evidence and their
own policy, and the decision is never sent anywhere. Disputed assertions stay
available, with the contradicting evidence shown next to the supporting.

### 5. The local trust decision is a policy file the reader owns

`$XDG_CONFIG_HOME/hypergumbo/social/policy.toml` says which assertions `pull`
installs. Its inputs:

- **trusted keys**: assertions by these keys install with no evidence. This is
  today's follow list, carried over unchanged.
- **evidence rules**: for example, "install an assertion whose `applies_to`
  matches this repository and that has at least N `supports` records at
  disclosure `contextual` or higher, from keys in my evidence set, and no
  record with `true_findings_lost` above zero".
- **evidence keys**: whose evidence counts. Evidence from unknown keys is shown
  but counts for nothing by default, because keys are free to make (section 8).

Everything installed is still stamped `provenance: community` (ADR-0061): an
assertion can add findings and never make a verdict cleaner, however much
evidence it has. The policy decides what enters the community tier, not
whether something is vouched for; only the user vouches, by editing the file.

### 6. Following becomes one policy input, not the model

`follow` keeps working and keeps its meaning ("install what this key signs").
It is written into the policy's trusted keys. What changes is that it is no
longer the only way an assertion reaches a reader.

### 7. Discovery is by relevance, on the reader's machine

Readers already download whole mirrors, so every assertion and every evidence
record is local after a pull. A new command, `hypergumbo social suggest`,
matches assertions' `applies_to` against what the profile detects in the
current repository (languages, dependencies and their versions) and lists the
matches with their evidence summed by field: supporting and contradicting
counts, disclosure levels, regressions reported. It installs nothing.
`social adopt <hash>` installs one assertion on the reader's explicit say-so.
No query leaves the machine, so discovery reveals nothing about the reader's
repository to anyone.

### 8. What this design does not solve, on purpose

Identity is free, so counts of evidence from unknown keys can be faked at no
cost. This design does not try to solve that. It keeps raw evidence portable
and leaves the weighting to each reader, so a later answer can be added
without rewriting what was collected. These stay out of scope until real use
shows they are needed:

- reputation scores for contributors;
- tokens or any balance, transferable or not;
- zero-knowledge proofs of experiments;
- consensus or any network-wide accepted state.

### 9. Contributions should cost almost nothing

The expensive work is the investigation an agent or person has already done.
Two commands make the rest cheap:

- `social evidence dead-code <repo> --assertion <hash>` runs the before/after
  pair, writes the counts and the environment, and asks only for the
  adjudication and the disclosure level. It is what the first bakeoff did by
  hand.
- `social share <file>` turns a file the user already wrote in their own
  channel into an assertion, asks for `applies_to`, and can attach the evidence
  from the run that motivated it.

Neither runs on its own: contributions are offered, never scheduled.

### 10. Rollout, each step usable alone

1. `applies_to` on assertions; the `evidence` envelope kind; relays accept and
   mirror it; `pull` shows the evidence for each installed assertion. Record
   only; installation is unchanged.
2. `social evidence dead-code`, so the bakeoff becomes one command that
   publishes a record.
3. `policy.toml`, with a default that reproduces today's behaviour (trusted
   keys only), and `suggest` / `adopt`.
4. Measure before adding anything: who contributes, how much evidence
   accumulates, how often it disagrees, whether any abuse appears.

The format is unreleased, so these fields join version 1; the first release
freezes it.

## Consequences

- Correct contributions can spread without their author gathering followers,
  and a reader can see why an assertion is installed, not only who wrote it.
- Disagreement has a place to go: contradicting and `boundary` evidence sit
  next to supporting evidence instead of being lost.
- Readers carry more data and more decisions. The default policy keeps today's
  behaviour, so nobody has to write one to keep working.
- Evidence counts can be gamed by anyone willing to make keys. Section 5's
  default (unknown keys count for nothing) contains that, at the cost of slow
  spread at first.
- Exact counts from private repositories can leak something about them.
  Disclosure levels let a contributor share less, and section 5 lets readers
  weigh less-disclosed evidence lower.

## Open questions for the owner

1. **Default policy.** Keep "trusted keys only" as the default, or install by
   evidence rules out of the box?
2. **Version ranges.** Use each ecosystem's own range syntax (PEP 440, semver,
   Maven), or one syntax for all?
3. **Retraction.** How an author withdraws or replaces their own assertion:
   a `supersedes` field naming an earlier hash of theirs, honoured only for the
   same key, or something stronger?
4. **Counts and privacy.** Should `quantitative` evidence round its counts
   (for example to buckets), so that exact numbers cannot identify a private
   repository?
5. **Matching `applies_to` to a repository.** The profile detects dependency
   names for some ecosystems and versions for fewer. Is a name-only match
   enough for `suggest`, labelled as such, until versions are read?
6. **Relay limits for evidence.** Should evidence share the per-author daily
   cap with assertions, or have its own?
