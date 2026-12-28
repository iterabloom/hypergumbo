<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ADR-0069: Shared Catalogue Knowledge Is Organized Around Assertions and Their Evidence

Status: Accepted — with the proposed answers to its open questions (owner, 2026-12-20); built in the rollout order of section 10, see "As built"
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
in. Its identity is the sha256 of the canonical JSON of its payload and its
`applies_to` together (the storage path uses it in place of today's
`payload_sha256`), so two envelopes that state the same rows for different
domains are two assertions and never collide at one path. Authors stay in the
record (the signature needs them). Whether an assertion is true does not depend
on its author; trusting an author is one input to a reader's own policy
(section 5), not a property of the assertion.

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
`evidence/<subject assertion hash>/<own sha256>.json` in the same mirrors. It
never changes the assertion it is about. Its fields, versioned by an
`evidence_v` number of their own:

- **subject**: the assertion's hash (section 1).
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
  - `limitations`: free text, at most 500 characters. The one free-text field
    in a record, so it gets the care a published comment needs: the client
    shows it in the preview the user agrees to, and warns, naming the match,
    when it holds anything shaped like an email address, a URL, an absolute
    file path or a home directory. The user can edit it or go on; nothing is
    removed silently, because the text is theirs.
- **disclosure**: one of `minimal`, `quantitative`, `contextual`, `sanitized`,
  `full`. Only `full` names a repository and commit, and the client asks for
  it separately before signing a `full` record. `sanitized` carries a
  small, made-up reproduction instead. Lower levels carry less, and readers
  weigh them less (section 5); nothing obliges a contributor to say more than
  they choose.
- **conclusion**: the evidence author's own reading of this one experiment:
  `supports`, `contradicts`, `boundary` (holds in some of the observed domain
  and not the rest) or `inconclusive`. It is a statement about one run, never a
  vote: nothing counts, sums or ranks conclusions (section 4).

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

**No ratings, published or local** (owner ruling, 2026-12-20). Nothing in the
client or the relays counts, sums, averages or ranks evidence conclusions,
for an assertion or for a key, and nothing keeps a tally per author. A reader
sees each evidence record by its observations; a policy rule tests the
observations of a record, never a number of records.

### 5. The local trust decision is a policy file the reader owns

`$XDG_CONFIG_HOME/hypergumbo/social/policy.toml` says which assertions `pull`
installs. Its inputs:

- **trusted keys**: assertions by these keys install with no evidence. This is
  today's follow list, carried over unchanged.
- **evidence rules**: each tests one record's observations, never a count of
  records. For example, "install an assertion whose `applies_to` matches this
  repository when an evidence record from a key in my evidence set, at
  disclosure `contextual` or higher, observed candidates removed and none of
  them true findings, and no record from that set observed a true finding
  lost".
- **evidence keys**: whose evidence counts. Evidence from unknown keys is shown
  but counts for nothing by default, because keys are free to make (section 8).

Everything installed is still stamped `provenance: community` (ADR-0061),
however much evidence it has. The policy decides what enters the community
tier, not whether something is vouched for; only the user vouches ("Vouching
is a command", below). A community framework file can remove `dead-code-maybe` candidates
(it marks functions as entrypoints), which ADR-0061's withholding was not
measured against; see "Found while answering" below.

### 6. Following becomes one policy input, not the model

`follow` keeps working and keeps its meaning ("install what this key signs").
It is written into the policy's trusted keys. What changes is that it is no
longer the only way an assertion reaches a reader.

### 7. Discovery is by relevance, on the reader's machine

Readers already download whole mirrors, so every assertion and every evidence
record is local after a pull. A new command, `hypergumbo social suggest`,
matches assertions' `applies_to` against what the profile detects in the
current repository (languages, dependencies and their versions) and lists the
matches with their evidence records, each shown by its observations (method,
domain, counts, true findings lost, disclosure) and its author's conclusion.
It does not sum, score or order them by conclusion. It installs nothing.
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
- Evidence can be faked by anyone willing to make keys. Section 5's
  default (unknown keys count for nothing) contains that, at the cost of slow
  spread at first.
- Exact counts from private repositories can leak something about them.
  Disclosure levels let a contributor share less, and section 5 lets readers
  weigh less-disclosed evidence lower.

## Open questions, with their answers

The owner accepted every answer below on 2026-12-20, when asking for this ADR
to be built. They were researched against ADR-0047, ADR-0061, the spec and the
code on this branch the same day.

1. **Default policy. Proposed: keep "trusted keys only" as the default.**
   Evidence rules are lines a user adds to `policy.toml`; `suggest` and `adopt`
   are the way to use an assertion without following its author. Reason: with
   evidence from unknown keys counting for nothing (section 5), an evidence
   rule on by default either installs nothing or counts keys anyone can mint;
   and ADR-0061 refused a default that would be "a standing grant to every
   repository the operator ever clones", which an evidence default would be
   for unknown authors. Cost: slow spread at first, and `adopt` needs its own
   list of adopted hashes, because today's `pull` removes every pulled file
   whose author is not followed. Against: nobody who never runs `suggest`
   gains anything.

2. **Version ranges. Proposed: each ecosystem's own syntax, kept as an opaque,
   optional string beside `ecosystem`** (absent means any version), not
   evaluated in rollout step 1. Reason: authors copy ranges straight from
   manifests, which are already in that syntax; a common syntax would still
   need each ecosystem's own version ordering (pre-releases, Maven qualifiers,
   Go pseudo-versions); and the profile reads no versions to compare against
   yet. Cost: nothing in step 1; later, one standard-library comparator per
   ecosystem (pypi and npm first), and `social share` checks the syntax for the
   ecosystems it knows. Catch: manifests hold ranges, not installed versions,
   and nothing reads lockfiles' versions today, so a later check compares two
   ranges for overlap rather than a version against a range. Against: once
   version 1 is frozen, a malformed range stays in the record for good.

3. **Retraction. Proposed: a third signed envelope kind, `retraction`, whose
   payload names the withdrawn hashes, with an optional `replaced_by` and a
   short reason.** A reader honours it only when it is signed by the key that
   signed the target; it withdraws evidence records too; it is final, so
   restoring the content means publishing it again. `pull` does not install a
   withdrawn hash and removes an installed one, reporting it as withdrawn by
   its author. Evidence about the withdrawn assertion does not count toward
   its replacement. Reason: storage is content-addressed and relays keep the
   first envelope at a path, so a `supersedes` field cannot withdraw without a
   replacement; `parents` records derivation, and another author's fork names
   the same parent; deletion on a relay looks the same as a mirror going
   quiet, and mirrors refuse rewritten history anyway. A thief with a stolen
   key who withdraws good assertions does less harm than one who publishes bad
   ones: withdrawal falls back toward the shipped catalogue, and anyone can
   republish the content under a new key. A lost key can never withdraw its
   assertions; key revocation is out of scope. Cost: a new kind in
   `verify_envelope`, a withdrawal pass in `pull`, and retractions count
   against the relay's cap. Proposed timing: define the kind before version 1
   is frozen, build it when someone first needs to withdraw something.

4. **Rounding counts. Proposed: yes, in the client before signing, and on by
   default.** Use 1-2-5 buckets with zero kept on its own (0, 1-2, 3-5, 6-10,
   11-20, 21-50, ... up to above 10000), signed as `[low, high]` with a marker
   naming the scheme. Bucket every count at `minimal`, `quantitative` and
   `contextual`; keep exact counts at `sanitized` (made-up code) and `full`
   (repository already named). Catches: a signed exact number on an
   append-only relay can never be taken back, so rounding has to happen before
   signing; rounding hides small deltas (the bakeoff's 19 and 102 would read
   11-20 and 101-200); records from one key still link to each other, so a
   separate key per private repository is the only way to keep them apart;
   and the larger leak is `contextual`'s dependency versions, so `contextual`
   should report only the packages its assertion's `applies_to` names. The
   policy test "no true findings lost" still works, because zero stays exact.
   The ADR also needs a table of which fields each disclosure level carries.

5. **Matching by dependency name. Proposed: yes, matching on (ecosystem,
   normalized name)**, each suggestion labelled with its basis: declared,
   declared and imported, or development only. The label is kept on each
   evidence record `suggest` shows and on the `adopt` record, so name-only
   adoptions can be checked again once versions are read. Reason: `suggest`
   installs nothing, so a wrong match costs one line the reader ignores, and
   the profile already tells imported frameworks from development-only ones.
   Catch: a name-only match across a major-version split (pydantic 1 against
   2) suggests an assertion written for the other version, and evidence from
   the other version reads as support in the wrong one. Cost: the profile
   builds dependency-name sets and discards them; `RepoProfile` would keep
   them, with per-ecosystem name folding (PEP 503, npm's case sensitivity,
   Maven `group:artifact`, Go `/vN`). Transitive dependencies and renamed
   packages are missed, which only loses suggestions; in a monorepo one
   subproject's dependency matches the whole repository.

6. **Relay limits for evidence. Proposed: evidence gets its own daily count, a
   much smaller size cap than an assertion's 64 KiB, and a cap per author and
   subject.** Reason: the cap stands in for proof-of-work and limits keys, not
   people, so what it really bounds is mirror size, which every reader
   downloads whole. Evidence records are small but frequent (the first bakeoff
   alone produced several runs per assertion), and a shared cap of 20 a day
   would let a contributor's evidence crowd out their assertions. Cost: a
   second counter and size check in the relay, and the relay's batch and
   `pull` learning the `evidence/` path; counts are still kept in memory and
   reset on restart. Against: a second budget doubles what each throwaway key
   can add; since keys are free, the numbers matter little either way.

## Found while answering

These need an owner ruling before rollout step 1; none is decided here.

- **Ruled, 2026-12-20: the spec's non-goal means no accounts holding
  personally identifying information, and no ratings.** The spec now says so
  (section 2), and this ADR follows it: sections 3, 4, 5 and 7 forbid counting
  or ranking evidence conclusions, per assertion or per key. Checked against
  the ruling on this branch: a key carries no metadata (the public key is the
  whole identity); envelopes carry no name, address, host or path; the relay
  commits under a fixed identity and logs no client address; a follow label
  stays in the reader's own file and is never sent. One place drifts: `publish`
  sends the overlay's text exactly as written, comments included, so a
  comment holding a name, an email address or an internal path is published.
  Fixed (owner ruling, 2026-12-20): `publish` now signs and sends the
  overlay re-emitted from its parsed form, as `pull` installs it, and shows
  that rewritten text as what the user agrees to; comments and formatting
  never leave the machine. Values themselves are still published as written,
  since they are the data. For evidence, section 3 caps `limitations` and has
  the client warn on contact details and paths in it, and `full` disclosure,
  which names a repository, is asked for separately.
- **Ruled, 2026-12-20: framework rows that remove dead-code candidates.**
  The bakeoff showed framework rows removing `dead-code-maybe` candidates,
  which ADR-0061's measurement (verify-claims verdicts, flows and caveats) had
  not covered. The owner's ruling splits by where the file came from:
  - **Shipped framework files** (pydantic included) take effect normally.
    They are reviewed before they ship.
  - **Community framework files in the user's `frameworks.d`** (what `pull`
    installs) also take effect, and `dead-code-maybe` lists, per file, the
    callables reached only because that file is installed (`community_frameworks`
    in the JSON, one line per file in the text view). A wrong or hostile row
    that hides real dead code is then visible and easy to undo by deleting the
    file.
  - **The files together** (owner ruling, same day): two files that mark the
    same callable each keep nothing on their own, so per-file lists alone
    would let them hide dead code between them. The run is also repeated
    without all community framework files at once, and what only that run
    loses is listed as kept reachable by them together
    (`community_frameworks_together`; the summary's total counts this list).

  How it squares with ADR-0061: that ADR's rule is "takes effect, disclosed"
  for rows that add, and "withheld" for rows that remove, with `frameworks`
  kept at "disclosed, not withheld" by measurement. This ruling keeps
  frameworks out of the withheld column for dead-code too, and makes the
  disclosure concrete for the one command where those rows remove findings:
  the removal is named, row by row, instead of withheld. The listing covers
  definition-based patterns; a file's `usage:` rows act through recorded call
  sites later in the pipeline and are not attributed yet.

## As built

### Rollout step 1 (2026-12-20)

- **Format.** `applies_to` is a required field of every assertion
  (`applies_to.py`); the assertion's hash covers its payload and `applies_to`
  together, and installed files are named by it. The `evidence` kind
  (`evidence.py`) and the `retraction` kind are both in format version 1. What
  a reader and a relay do with a retraction is under "Retractions" below.
- **What each disclosure level carries** (answer 4 asked for this table). A
  field a level does not carry is null, so the field set never varies:

  | level | counts | environment | observed | reproduction | repository |
  | --- | --- | --- | --- | --- | --- |
  | `minimal` | none | none | none | none | none |
  | `quantitative` | 1-2-5 buckets | none | none | none | none |
  | `contextual` | 1-2-5 buckets | yes | only conditions the assertion names | none | none |
  | `sanitized` | exact | yes | yes | yes | none |
  | `full` | exact | yes | yes | none | yes |

  Counts are `before`, `after`, `removed`, `added`, `true_findings_lost`,
  `reviewed` and `reviewed_of`, each signed as `[low, high]` (`[n, n]` when
  exact, `[10001, null]` above the top bucket), with `counts_form` naming the
  scheme (`bucketed-125` or `exact`).
- **Relay limits for evidence** (answer 6), chosen defaults: 8 KiB per record,
  50 new records a day per author, and 5 a day per author about any one
  assertion. Each is a relay flag. They are kept in memory like the assertion
  cap.
- **Secret scan before signing** (owner request, 2026-12-20). Before a record
  is signed, gitleaks runs, through core's integration, over everything the
  user supplied: the whole rewritten overlay and its `applies_to`, or every
  free-text field of an evidence record. A finding refuses, naming the rule
  and the line of the piece it sits in; the matched text is not printed.
  **When gitleaks is missing or cannot run, publishing refuses too** and says
  to run `hypergumbo install-gitleaks`. `--without-secret-scan` publishes
  unchecked, and the preview then says the scan was skipped. Reason: a signed
  record stays on an append-only relay, a retraction takes no copy back, and
  installing gitleaks is one command; the opt-out keeps a machine where
  gitleaks cannot run from being shut out. The warnings on contact details and paths in
  `limitations` stay as section 3 describes.
- **pull** reads `evidence/` from every mirror, lists under each installed
  assertion the records about it (one line each, by their observations and
  their author's reading, in hash order), and keeps every valid record it read
  in a local store under the cache. Installation is unchanged.

### Rollout step 2 (2026-12-20)

- `social evidence dead-code REPO --assertion HASH --disclosure LEVEL` runs
  `dead-code-maybe` twice in child processes, each with a temporary
  `XDG_CONFIG_HOME` holding a copy of the user's catalogue home (the signing
  key's `social/` directory left out). The first run leaves out the
  assertion's installed file, if present; the second adds it exactly as `pull`
  would. The user's own home is never written.
- It prints the removed and added candidates, then asks for the adjudication
  (true findings lost, how many were reviewed one by one, method, detail) and
  the conclusion, unless flags give them. Chosen defaults: the seed view is
  `entrypoints`, the strict view the first bakeoff measured; `--disclosure`
  has no default, because what a record says is the contributor's choice.
- `observed` is the subset of the assertion's own `applies_to` that holds in
  the repository, read from the manifests' declared dependency names
  (`hypergumbo_core.profile.declared_dependency_names`, new and public; the
  profile's schema is unchanged) and the detected languages. Versions are not
  read, so a `package` condition with a range is recorded as observed on its
  name alone.
- `full` disclosure asks a second, separate question naming the repository
  before signing; `--confirm-full` answers it in advance. The repository URL
  and commit come only from flags, never from git, so a remote URL with a token
  in it is never picked up.
- `publish` now also keeps what it published in the local store, so an author
  can attach evidence to their own assertion without pulling it first.
- `social share` (section 9) is not built: `publish` already takes a file from
  the user's channel, and `evidence dead-code` attaches the run.

### Rollout step 3 (2026-12-20)

- `policy.toml` holds `evidence_keys` (keys, or `"follows"` for every followed
  key) and `[[rule]]` tables, each testing one record: method, minimum
  disclosure, accepted conclusions, removed at least, true findings lost at
  most, added at most, whether the signer must differ from the assertion's
  author, and a veto when any counted record lost a true finding. With no
  file, `pull` installs what followed keys sign, as before (answer 1).
- Chosen defaults for a bare `[[rule]]`: `dead-code-before-after`,
  `contextual` or more, conclusion `supports`, removed at least 1, true
  findings lost at most 0, added unlimited, another author's record, veto on.
  A bucketed count passes a lower limit by its low end and an upper limit by
  its high end.
- Trusted keys are the follow list itself, not a policy setting, so `follow`
  keeps its meaning (section 6).
- `pull` now decides over the local store, not only what it just read: an
  assertion stays installed while its reason holds even if a mirror stops
  carrying it, and files whose reason is gone are removed. A file installed
  for a followed author is kept as before.
- `suggest [REPO]` matches by `(ecosystem, normalized name)` and language, and
  labels each match `declared`, `declared, versions not checked` or `language
  detected`. Development dependencies are not told apart from the rest yet
  (`declared_dependency_names` does not separate them), so the "development
  only" label answer 5 proposed is not shown. Matches are listed by family and
  hash, never by their evidence. Evidence from keys outside the evidence set
  is shown and marked as such.
- `adopt HASH [--repo REPO]` installs one assertion and records it, with the
  basis of the match, in `adopted.toml`; `unadopt` removes the record and the
  next `pull` removes the file. Adopting refuses an assertion that would not
  install (a family that cannot be shared) and records nothing.

### After rollout step 3: rerunning without community files, and what a run read (2026-12-23)

Asked for by the owner on 2026-12-23. Both live in this package; core is
unchanged.

- **`social dead-code REPO [--seeds VIEW] [--format json]`** runs
  `dead-code-maybe` twice in child processes, on two copies of the catalogue
  home (the `social/` directory left out of both): one without every file
  that declares `provenance: community`, one with them. It lists the files
  left out and the candidates they hide and add, and publishes nothing. The
  tier is the file's own line, the test core's loaders and
  `--no-default-overlays` apply, so a pulled file the user vouched for stays
  in both runs. Why not a core flag: core's `--no-default-overlays` stops at
  the analysis that builds the graph, and reaching into it means threading
  an exclusion through every analysis-stage loader and the results cache key.
  Two copies of the home differ by exactly the community files and need none
  of that, the same way `social evidence dead-code` already differs by one.
  It complements core's `community_frameworks_together`, which answers inside
  one run for definition-based framework rows only; a second run also covers
  `usage:` rows and community files in `dataflow_patterns.d` and
  `library_signatures.d`. Shipped community-tier rows (such as the shipped
  `flask.yaml`) load in both runs: they are not in the user's home.
- **`catalogue`, a new evidence field** (format version 1, unreleased, so no
  `evidence_v` bump): the files in the user's analysis channels
  (`CHANNEL_STAGE_ANALYSIS`, the only ones the analysis reads) that the first
  run of `evidence dead-code` read, each with its tier from core's
  `verify_claims.catalogue_tiers`, the function behind `verify-claims`'s
  `catalog_provenance.tiers`. The subject's own file is not listed: the
  second run adds it to these. The shipped catalogue stays named by
  `environment`'s version and state hash.

  | level | `catalogue` |
  | --- | --- |
  | `minimal`, `quantitative` | null |
  | `contextual` | `{"form": "counted", "files": [{"family", "tier", "count"}]}` |
  | `sanitized`, `full` | `{"form": "named", "files": [{"family", "tier", "assertion" or "sha256"}]}` |

  A named file is identified by the assertion it is when its bytes are
  exactly what `pull` installs for an assertion in the local store, and by
  the sha256 of its bytes otherwise; no level carries a file's name or path,
  because a file name in a user's own channel can say what they work on.
  `contextual` only counts, because the named list is a fingerprint: the
  community files say whom the signer follows, and a hash of one of their
  own files is the same under every key they use, which would link the
  separate keys answer 4 recommends for separate private repositories.
  `files: []` says the run read no channel file. A record names at most 30
  files, which keeps it under the relays' 8 KiB evidence cap; a run that read
  more is refused at `sanitized` and `full` with a pointer to `contextual`.
  Readers reject a malformed or unsorted list, a duplicate, a tier other than
  `community`, `yours` or `in_repo`, and any key besides the ones above.

### What a shared file may hold (2026-12-24)

Approved by the owner as "a field allowlist per shared catalogue family". The
publisher is the attacker: text in a pulled file can reach output an AI agent
reads, and so can an error that quotes the file. `fields.py` holds the
allowlist as data. A key that is not in it, or a value without the shape
written there, refuses the whole file; nothing is stripped, because the
assertion's hash covers the payload as signed.

| Family | Keys a shared file may hold (besides `provenance`) |
| --- | --- |
| `frameworks` | `id` (a shipped framework file's, not a convention file's; or a package's name, with `package`: `ecosystem`, `name` and `imports` beside it, see "A pulled frameworks file is switched on by package use"), `language`, `patterns`: `concept` (one the shipped files use), `decorator`, `base_class`, `parent_base_class`, `annotation`, `parameter_type`, `adopts`, `extract_path`, `extract_method`, `usage` (`kind`, `name`, `position`), `extract` (`path`, `method`; the one `literal:` is an HTTP verb, as in `literal:GET`) |
| `dataflow_patterns` | `language`, `library_patterns`: `match`, `access_mode` |
| `library_signatures` | `language`, `signatures`, `package_variables`, `tuple_returns`, `member_types` |
| `function_summaries` | `summaries`: `function`, `param_to_return`, `param_to_self`, `mutates_self`, `side_effect` |
| `taint_sources` | `taint_label` (a shipped one), `sources`: `module`, `functions`, `methods`, `return_tainted`, `argument_tainted`, `start_at` |
| `taint_sinks` | `zone` (a shipped one), `sinks`: `module`, `functions`, `methods` |
| `taint_sanitizers` | `transforms`: `input_taint`, `output_taint` (shipped labels), `functions` |
| `io_primitives` | `language`, the boundary names, and in a row `module`, `functions`, `methods`, `attributes`, `simultaneous`, `boundary_ruling`, `abstains_to`, `requires_target_kind`, `requires_argument_count`, `returns_handle`, `resource_naming` |

- **Every string** is printable ASCII without whitespace: a name of at most 80
  characters, a pattern of at most 200 that compiles and repeats no group that
  holds a repetition, or a word of a closed vocabulary read from core.
- **Every document** is one YAML document without anchors, aliases, duplicate
  keys, non-string keys (but the argument indices of `function_summaries`) or
  tags beyond YAML's core ones, with a bounded size and depth.
- **A refusal holds nothing of the file**: the family, a reason code, a fixed
  sentence, and a location made of allowlisted key names and counts. The
  loader's own message is shown only to the author, at `publish`.
- **Where it holds**: inside `families.validate_overlay`, so `publish`, `pull`,
  `adopt` and `evidence dead-code` all pass through it. `pull` checks the
  payload as signed, before re-emitting it hides a duplicate key or an alias.
- **Outside the payload**: in `applies_to`, `name` has the characters its
  ecosystem allows in a package name, `versions` those of a range (at most 64,
  no space, so npm's `>=1 <2` cannot be stated) and `type` those of a code
  name. An envelope or evidence error names the field, never its value, and
  `pull` prints a mirror's file name only when it is two hashes, and a family's
  name only when that family can be shared.
- **What it does not close**: a name or a pattern can still spell words, no
  name is tied to the package in `applies_to`, and a file copied into the
  catalogue home by hand, or installed before this rule, is read by core
  without it.
- **What core does for such a file**, whatever put it there. Core does not
  refuse a community file for holding free text (the overlays it seeds hold a
  date and notes). It does not PRINT that text, and does not let it become a
  name in the output: a refusal of a community file names the file and the
  kind of failure and quotes nothing of it, in every family
  (`yaml_catalogs.unquoted_if_community`); and a row of a community frameworks
  file in the user's channel that extracts anything but `path` and `method`,
  or states a literal that is not an HTTP verb, is not applied, with a warning
  that counts such rows (`framework_patterns.community_extract_ok`). A reader
  who wants a hand-copied file used in full deletes its provenance line, which
  is how a file becomes theirs. Not closed in core: `concept` and `id` of such
  a file still reach the behaviour map and `dead-code-maybe`.

### Retractions (2026-12-25)

Answer 3, built for readers and relays. No command publishes a retraction yet.

- **Who.** A retraction withdraws the records it names that its own signing key
  signed. The person behind an agent key cannot withdraw what the agent signed,
  nor the agent what its person signed. The same rows signed by two keys are two
  records, withdrawn one key at a time. A retraction naming a record that only
  other keys signed has no effect on it, and `pull` reports it as rejected.
- **What `pull` does.** It reads `retractions/` from every mirror and keeps the
  valid ones in the local store. A withdrawn assertion is not installed, whether
  followed, adopted or admitted by the policy, and its installed file is
  removed: "withdrawn by its author". Withdrawn evidence neither admits nor
  vetoes and is not shown. `suggest` leaves a withdrawn assertion out and `adopt`
  refuses it, unless another key's copy stands.
- **Withdrawal wins** (owner's ruling, 2026-12-26; the first form of this
  rule kept a file the reader had vouched for). The file goes from every
  reader, one who vouched for it included, and `pull` says that they had: an
  author who withdraws work is saying it should not be relied on, and the
  reader who trusted it most needs to hear that. Only a file the reader
  LOCKED stays, and every pull says again that its author withdrew it. A lock
  is never a default, and it answers the author's withdrawal only: unfollowing
  or refusing the key removes the file at once, locked or not, and the
  command says so.
  Rows the reader picked out of a file into a second file follow the original.
- **Final.** Dates are not compared. A retraction may arrive before its target,
  and cannot itself be retracted. The same key signing the same rows for the
  same domain again makes the same hash, which stays withdrawn, so publishing the
  content again takes another key or other rows. The local store is what
  remembers: when the cache is deleted, a retraction holds again once a mirror
  supplies it, and an installed file is removed only while its record is
  in the store too.
- **Refused keys.** Refusal is asked first. While a key is refused, `pull` prints
  and installs the same with and without that key's retractions.
- **No text.** `reason` is empty, `wrong` or `replaced`; any other value makes the
  record invalid. `pull` prints neither it nor `replaced_by`.
- **Relays** accept retractions at `retractions/<author>/<record hash>.json`, at
  most 8 KiB each, counted with the author's assertions against the one daily cap
  (20). A relay does not check whose records a retraction names.

### Rollout step 4

Measuring (who contributes, how much evidence accumulates, how often it
disagrees, any abuse) needs a running network and is not code. Nothing was
added for it.

### A pulled frameworks file is switched on by package use (owner ruling, 2026-12-24)

Framework rows run only for frameworks the analysis detects. A shared file
for a framework hypergumbo ships adds rows to that framework's definition
and runs when that framework is detected. A shared file for any other id,
an in-house framework for one, used to run only under `--frameworks <id>`.

The owner ruled that such a file may switch itself on for a project that
declares and imports its package, and only together with a mechanical check,
at publish and at install, that the file can match only names from the
package it claims: without that check a peer could widen what runs on a
reader's repositories. The check has three parts.

- **The file is anchored to a package.** It states `package:` (an ecosystem
  and a name), its `id` is that name, its `imports:` are that package's own
  modules (the name itself or a module under it, by the ecosystem's naming),
  and it has no `evidence:` key. The name and the id are written in the one
  spelling the ecosystem compares names by (for pypi, lowercase with `-`):
  the file's author chooses which package, and nothing else about the word.
  Once the definition is switched on that word is printed, in a survey's
  framework list and in labels, and by then it is a name the analysed
  project's own manifest declares. Where the file is merely installed,
  `dead-code-maybe` lists it by its file name and prints no id. The ecosystems are those whose packages
  name the modules a program imports: pypi, npm, cargo, go, rubygems. A
  package whose module has another name (PyYAML, imported as `yaml`) cannot
  be anchored. `hypergumbo_core.framework_patterns.anchored_to_package` is
  the one statement of this.
- **The record names the same package.** At publish and at install the
  record's `applies_to` must hold a package condition for that ecosystem and
  name. A file whose record says otherwise is refused (`not-anchored`).
- **Core holds the file to it.** Core asks the anchoring question again for
  any community file in the channel, since one may have been copied in by
  hand. An anchored definition is switched on, in auto mode, when the
  repository declares the package in a manifest of that ecosystem and a
  production file imports one of its modules. Its rows then label only a
  name the code takes from those modules: text written qualified by one
  (`pkg.route`), or a name the file itself imports from one (`from pkg
  import route`, `from pkg.web import View`). A file that merely imports the
  package is not enough, so a row as wide as `^.*$` labels nothing but the
  package's names.

What this leaves out, on purpose: a decorator on a value (`app = pkg.App()`
then `@app.route`), a name renamed on import (`import X as Y`), and
languages whose names come by convention rather than by import. A shared
file for such a framework still works for a reader who names its id.

A file that is not anchored is as before: off unless named. `social evidence
dead-code` on a repository that declares the framework and never imports it
still reports 0 removed.

### Who answers for a record: persons and agents (owner ruling, 2026-12-20)

The flat `origin` label (human, agent, mixed, steward-generated) is gone. The
roles are the tracker's ([ADR-0067](0067-tracker-person-and-agent.md)): a
**person** is where responsibility for an act comes to rest; an **agent** acts
on behalf of a person or of another agent. Every record now carries:

- `role`: `person` or `agent`;
- `delegation`: `[]` for a person; for an agent, the signed statements from
  the author up to a person, each naming the agent, its principal, the
  principal's role, the days it is in force (at most three years, one by
  default) and the attestation the principal accepts for what the agent signs.
  At most 4 links; the person at the end is the record's `for` in ADR-0067's
  sense. Statements travel inside the record, so a reader verifies without
  fetching anything, as ADR-0066's ops carry their certificates.
- `sig_alg`: see below.

A person who signs work an agent drafted takes responsibility by signing as a
person, so there is no "mixed". Nothing certifies that a person key is held by
a person: in a network with no root, signing as a person is the act of taking
responsibility, which is the claim that matters. ADR-0066's root-issued
certificates have no counterpart here. The attestation text now says the signer
answers for the record, or delegated to the agent that signed it.

Defaults chosen:
- `social init` makes a person key; `social init --agent` an agent key, which
  cannot publish until `social accept-delegation` stores a valid chain made by
  `social delegate` on the principal's machine. An agent with a chain can
  delegate onward.
- **A broken, missing or expired chain makes the record invalid**, like a bad
  signature: relays refuse it, `pull` rejects it naming the reason. There is no
  half-trusted state.
- **Following a person trusts their agents**: `pull` installs an agent's
  assertion when the reader follows the agent key or the person its chain ends
  at. An evidence key counts likewise for its agents' records. The policy's
  `other_author` compares the persons the record and the assertion answer to,
  so a person's own agent is not independent evidence.
- Expiry is checked against the record's own `created_day`, which the signer
  reports, so it bounds an honest agent's reuse of a delegation, not a thief's
  backdating. Nothing withdraws a delegation early: a retraction withdraws
  assertions and evidence records ("Retractions").

### If elliptic curves break

Every record and every delegation names its signature algorithm (`sig_alg`);
version 1 accepts only `ed25519`. If ed25519 is broken, anyone could sign as
any existing key and backdate records, since `created_day` is self-reported.
The plan:

1. **Switch by version.** A new format version names a new algorithm (or two),
   and readers stop accepting `ed25519` records from that version on. Keys are
   then re-established: each person signs a statement binding their old key to
   their new one, which is only trustworthy if signed before the break.
2. **Order older records by what mirrors saw.** Relays commit to git and push
   to mirrors; the mirror's history shows when a record was first seen. A
   record a mirror held before the break was published before anyone could
   forge it, so readers can keep it and refuse later-appearing ones that claim
   an old date.
3. **Rerun evidence.** An evidence record states an experiment anyone can
   repeat (`social evidence dead-code`), so a doubtful claim can be checked
   again without trusting who signed it.

**Open, to decide before the format is frozen:** whether version 1 should
carry a post-quantum signature beside ed25519 (a hybrid), which closes the gap
at a cost of a few kilobytes per record and per delegation. Nothing does yet.

### Records are offered under ODbL-1.0 (owner ruling, 2026-12-20)

The shipped catalogue data moved from AGPL-3.0-or-later to ODbL-1.0, file by
file (each catalogue `.yaml` file's SPDX line says ODbL-1.0; LICENSING.md lists
the split; `scripts/license-headers` keeps it). The code stays
AGPL-3.0-or-later. Records shared by `hypergumbo social` are catalogue data, so
the envelope's one accepted `license` is now `ODbL-1.0`, and the publisher
statement names it. The format is unreleased, so it stays version 1.

Why ODbL: it is written for databases. Its share-alike applies when a database
derived from this one is used publicly, which is how catalogue data is reused,
and it binds as a contract as well as through copyright, which matters for
data whose copyright protection is uncertain. Splitting by file keeps each
file's terms unambiguous: a reader learns a file's license from its own first
line.

Checked before the change: every commit that touched the catalogue
directories (388 in the full history) was authored by the owner's agent
account, with the owner or that account as committer; no file had another
author.

### Entries under the Database Contents License (owner ruling, 2026-12-20)

The ODbL covers the database: the collection, its structure and the taking of
a substantial part. It leaves the rights in each single entry to a separate
license, so the catalogue's entries, and what records carry, are under the
Database Contents License 1.0 (DbCL-1.0), the standard pairing (OpenStreetMap
uses it): whatever rights exist in an entry, such as a long note in a rule or
the free-text `limitations` of an evidence record, are given on the same terms
as the database, and share-alike is not weakened. Most entries are facts in a
fixed format and carry no rights at all; the DbCL removes the doubt for those
that do.

The envelope's `license` stays one fixed value, now
`ODbL-1.0 AND LicenseRef-DbCL-1.0` (the DbCL is not on the SPDX list), and the
catalogue files' SPDX lines say the same. The publisher statement says the
contributor offers the database under ODbL and its contents under DbCL. The
format stays version 1.

### Inside hypergumbo's own security claims (owner ruling, 2026-12-25)

Found when the package was first judged on the typed map of the tree: with it
in scope, "data the analysed repository chose does not reach a network send"
read violated, and rightly. `social evidence dead-code REPO --via-onion` sends a
record derived from REPO: the counts section 3 defines, and which of the
assertion's conditions REPO meets. The package's README said at the time that
nothing from an analysed repository is ever sent.

The owner's ruling: the package stays INSIDE the claims `SECURITY.md` states,
with declared zones and reworded claims, and does not merge until that is
done. Narrowing the claims' scope to released packages was the alternative
and was not taken: `hypergumbo social` is part of the command the claims say
they cover. As for `repo_inspection` (2026-08-11), the capability is declared
through wrappers; a claim is not merely reworded.

As built:

- `hypergumbo_social/zones.py` holds the only functions of the package (the
  relay aside) that send or launch, one zone each: `social_record_send` (one
  signed record to a relay's onion address through the onion router's SOCKS proxy),
  `social_nested_run` (hypergumbo's own `dead-code-maybe` as a child) and
  `social_mirror_fetch` (git cloning or fetching a mirror). Each refuses,
  before it sends or launches, whatever is outside its bound: a record whose
  signature does not verify, an address that is not a v3 onion address, a
  seed view outside the fixed choices, a git subcommand outside four. The
  wrappers live in the package because core may not import it.
- The commands are declared sources, in three groups, with twelve claims: the
  raw boundaries per group, and one claim for every zone a group is not
  permitted, because a claim that prohibits `network` does not see a crossing
  into a declared zone (measured by declaring `publish` and `pull` local).
- `repo-content-no-network` states the exception in its own text, with the
  fields an evidence record takes from the repository. A test builds two
  repositories that differ in every name and in all content and agree in
  counts, and requires byte-identical records at every disclosure level.
- The relay is a separate program and is stated as not covered.

Not asserted: what a relay does with a record; in which argument a value
arrives inside a permitted zone (the matcher is zone-granular); what the
`dead-code-maybe` child itself launches, which is the runtime commands'
claims' subject.

### The project's key is offered, never followed unasked (owner ruling, 2026-12-24)

A reader who follows nobody gets nothing from `pull`, so the first run shows an
empty network. Shipping the package with the project's key already followed
would fix that and break the design: whoever ships the package would be an
authority in a network meant to have none, for the reason no relay address
ships either, and readers would trust a key they never saw.

So it is a question. The first `social pull` that finds the follow list empty
names the project's key, says what following it does, and asks once. Enter
means no. The answer is remembered either way (`offers.toml`), and a yes is one
ordinary line of the follow list, shown by `social following` and removed by
`social unfollow`. It is asked only of a person at a terminal: a script, a
pipe or an agent's shell is not asked and nothing is remembered for them, so
the person is asked later. It is never asked at install time, and not while
the reader refuses that key or already follows another.

Nothing is offered about evidence. Which keys' evidence admits an assertion
stays the reader's own policy file (section 5).

The key is a person key, the owner's, and the project's agents sign under its
delegation (the persons-and-agents section above); following it trusts what
they sign for as long as each delegation holds.

### A scheduled pull is allowed, never installed

`pull` can run from a timer, and it is off until the reader says otherwise.

- **Off by default, and one question.** The first `social pull` a person runs
  at a terminal asks, once, whether pulls may run on a schedule (after the
  question about the project's key, when that one is put). Enter means no.
  The answer is kept in `offers.toml`; `social schedule on` and `off` change
  it. A script, a pipe or an agent's shell is not asked.
- **hypergumbo installs no timer.** `social schedule` prints a cron line and
  a systemd user timer for the reader to add. Writing to a crontab or a unit
  directory would be an act outside the catalogue home, and one the security
  claims do not cover.
- **The timer runs `pull --scheduled`.** Without the yes it fetches nothing,
  installs nothing, says so on stderr and exits 2: a timer left behind after
  `schedule off` does nothing. With it, the pull asks nothing and does what
  an ordinary pull does.
- **Silent unless there is something to see.** A scheduled pull prints
  nothing when it installs, removes or rejects. It prints only when new work
  arrives from a person who has withdrawn or contradicted work on record
  here: the new files of that person, and the same lines `pull` shows beside
  new work. A fetch that fails is still an error on stderr.
- **Publishing is never scheduled.** `publish` and `evidence` have no such
  mode: what leaves the machine is offered to a person each time.

### The project's records repository is offered; the timer stays the reader's (owner rulings, 2026-12-26)

The offer of the project's key left a reader who said yes with nothing to
fetch: no source ships, so they had to find a URL and add it. The owner asked
"are we making every user a developer?" and ruled nine points, one at a time.

- **Where.** `https://github.com/iterabloom/hypergumbo-records`, created by
  the owner. Signed records only, at the paths a relay's mirror uses. The
  project's agents do not push there; records are signed and pushed by the
  owner.
- **Empty first, and not offered while empty.** `lists.PROJECT_SOURCE_OFFERED`
  is False until the first records are published: an offer that leads to an
  empty repository teaches a reader that pulling does nothing. Turning it on
  is one line, made with those records.
- **One question, not two.** With the offer on, the first `social pull` at a
  terminal asks once whether to follow the project and read its published
  overlays from that URL. A yes writes one line in the follow list and one in
  the source list; the existing commands show and remove both. A reader who
  already follows the key and does not list the repository is asked about the
  repository alone. A reader who declined the key is not asked.
- **What this changes in section 5 and what it does not.** The project gets
  no say over content: a record installs only if a key the reader follows
  signed it, and a source can withhold or delay a record but not forge one; a
  source whose history was rewritten is refused. It does become the default
  place to fetch from for readers who said yes, and its host (GitHub) sees
  their IP address and when they pull; with a timer, roughly when their
  machine is on. The question says so. No relay address ships.
- **Why GitHub.** An expedient default any other source can replace, chosen
  so the larger questions are answered by a working implementation. Reading
  over the onion router is not designed: `pull` is pinned to `https` and local paths,
  nobody runs an onion mirror, and nothing here promises one.
- **The whole repository is fetched.** The history is how a rewritten source
  is told from a grown one. `pull` says in one line when a local copy passes
  200 MB (`mirrors.LARGE_COPY_BYTES`); a smaller download is built when that
  line is seen, not before.
- **hypergumbo installs no timer.** Installing one would be the first write
  outside hypergumbo's own folders and the first program left running after a
  command ends, and would widen the security claims (a new write zone, a new
  launch zone). `social schedule` prints the lines; the reader adds them.
- **A failed scheduled pull is said once.** Under a timer the error lands in
  the journal or in cron mail. The pull leaves a note in the reader's `social`
  folder (the UTC day and one printable line of the reason); the next `social`
  command a person runs at a terminal prints it once. A scheduled pull that
  fetched everything empties it.
- **Results that move are announced.** The first analysis after new shared
  files arrived prints one stderr line saying how many, and that the run can
  report more than the last one did on the same code. It is core's line
  (`hypergumbo_core.shared_files_notice`); core imports nothing of this
  package, and names `hypergumbo social vouched` only when the package is
  installed.
  - `pull` calls core to leave a note in the reader's config folder: a batch
    and a count. Files that arrive before the line is said join the batch.
  - The analysis records the batch it said in its CACHE folder, not in the
    config folder (owner's ruling, 2026-12-27): an analysis writes nothing in
    the reader's config. The cost is that the line is said again, for the
    last batch, after the cache folder is cleared.

### Vouching is a command (owner's ruling, 2026-12-26)

A reader used to vouch for a pulled file by opening it and deleting its
`provenance: community` line. The ruling asked for something safe, powerful
and light on decisions. As built:

- **`hypergumbo social vouch <id>`** shows the file's rows in plain, printable
  form, asks once, and on a yes rewrites the line to `provenance: vouched`.
  The whole file is the default. Its rows then count as the reader's own. A
  vouched frameworks file ADDS to the framework's definition, where a file the
  reader wrote replaces it: nobody who vouches for one pulled row means to
  discard the rest.
- **With no id** the command lists the community files installed, the ones for
  the repository at hand first, and takes a number. An id is the first eight
  hex digits of the assertion's hash, which are in the file's name; any prefix
  that names one file is accepted.
- **`--rows`** vouches for the rows picked and leaves the rest community. They
  go into a second file beside the original, which stands and falls with it,
  so a withdrawal reaches rows a reader picked out.
- **`--lock`** keeps the file when its author withdraws it. It is never the
  default, it holds only against a withdrawal (unfollowing or refusing the
  author still removes the file), and every pull says again that the author
  withdrew it.
- **`social unvouch <id>`** undoes any of it; **`social vouched`** lists every
  installed file with its state.
- **Only at a terminal.** Vouching turns text someone else wrote into rows
  that can change a verdict, so it is a person's decision: the command refuses
  where no person is at both ends, and has no flag that answers for them. An
  agent that reads a hint in a command's output cannot vouch for the reader.
- **Where output stands in for a community file's text** (a token for a type
  name, a count of withheld grants or of rows not applied), the message gives
  the whole command with the file's id, `hypergumbo social vouch bbbbbbbb`, up
  to three of them, then a count and `hypergumbo social vouched`. The id is
  hex that a pull computed, so the command holds no text of the file's author.
  Core writes the sentence and names the command only when the package is
  installed (`plugin_commands.vouch_hint`).

A file whose line was deleted by hand is still the reader's own, as before the
command existed. For a frameworks file that means it replaces the shipped
definition, and the social commands list it as community; audit-findings 0036
records both as defects to settle.
