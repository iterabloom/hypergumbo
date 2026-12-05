<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ADR-0065: `hypergumbo jank` — Churn Over History, Joined To Complexity, Callers And Tests

Status: Accepted (2026-12-05, owner approval)
Date: 2026-12-04
Related: [ADR-0010](0010-modular-packages-and-smart-testing.md) (packages are
tested in isolation, which is why the terminal UI is a package of its own),
[ADR-0013](0013-structured-tracker.md) (the tracker is the precedent for a
package that owns its Textual dependency),
[ADR-0035](0035-stable-id-v6-identity-contract.md) (`stable_id` changes when a
file moves, so function-level history follows `shape_id` / `fingerprint`
instead), spec Appendix C (the read-view envelope `jank.json` uses)

## Context

hypergumbo describes a repository as it is at one commit. It has no view of
how the code got there. Nothing under `packages/*/src` reads git history:
churn, numstat and `git log` appear only in unrelated places, and spec §20 has
nothing on history.

The question the owner asked is where in the code (space) and when (time) the
work went into reworking existing code rather than writing new code, and how
that lines up with what hypergumbo already knows: complexity, callers and test
reach. The owner's name for the family is **"jank across space and time"**.

What already exists and is reused:

- `Symbol.cyclomatic_complexity` on every function symbol in every language
  (`analyze/cyclomatic.py`).
- `scripts/score-readability`: seven measures for Python functions (loc,
  mccabe, cognitive, nesting, dataflow, reach, gloc), a threshold per measure,
  and a band per function (`ok`, `watch`, `split`). Its docstring argues
  against blending the measures into one number.
- In-degree and mention centrality, and `test-coverage`'s list of untested
  functions.

Measured on hypergumbo's own repository (10,769 commits, 9,153 on the
first-parent line, 372,186 lines of Python under `packages/*/src`; one machine,
2026-12-04; the lab-notebook plan of that date has the tables):

- `git log --first-parent -M --numstat` over the whole history: 8.7 s.
- `score-readability` over the whole source tree: 52.7 s without dataflow,
  61.0 s with it (+16%), 148 MB peak.
- Size at HEAD rebuilt from numstat alone (running `size += added - deleted`
  per path, moved along renames, binary rows skipped) matched `wc -l` for all
  2,275 tracked `.py` files under `packages/`. Not checked: other file types,
  the whole tree, other repositories.

## Decision

### 1. One subcommand, `hypergumbo jank`, writing `jank.json`

`jank` is the family's name, not the name of a metric. Every number it
reports keeps a plain name: churn, new code, deleted files, cyclomatic
complexity, readability band, callers, untested.

When no survey is available to join, the command reports churn alone and says
so in one line:
`churn only: run hypergumbo survey to add complexity, callers and tests`.
It never presents bare churn as jank.

Outputs: `jank.json` (§6) and a text table for agents (the top N packages and
files by relative churn per period, with raw counts beside every ratio).
Everything a terminal UI shows is also in `jank.json`.

### 2. Placement

- The data layer (§3–§5) and the joins (§7) live in `hypergumbo-core`, using
  the standard library and the `git` executable only.
- The Textual UI lives in a new package, `hypergumbo-tui`, which owns the
  Textual dependency, reads `jank.json`, and installs its own console script.
  Core never imports it and does not dispatch to it.
- The `score-readability` measures move into a core module under core's
  coverage gate. `scripts/score-readability` stays as a thin wrapper whose
  `--json` and text output are byte-identical before and after the move.

### 3. History is read along the first parent, by default

One `git log --first-parent -M --numstat -z` pass. On a merge commit, numstat
diffs against the first parent, so the running size of §5 is exact only along
that line; following every parent double-counts.

Consequence, stated in the output's `history.mode` field and in the text
table's header: in a repository that merges without squashing, a branch's
commits appear as one merge commit, dated when it landed. A full-history mode
is not built until someone needs it.

**Time** is the committer timestamp (`%ct`): the moment the change reached the
line being read. The author timestamp of a rebased or cherry-picked commit can
be months older than its arrival.

**No author fields.** No view here needs names or emails, so `jank.json` holds
none. An "authors per package" view, if ever wanted, is opt-in and local.

### 4. Every commit is split file by file into four disjoint parts

For each (commit, file) numstat row with `added` and `deleted`:

| Status | new code | churn | whole-file deletion |
|---|---|---|---|
| A (file created) | added | 0 | 0 |
| M or T (file existed) | 0 | added + deleted | 0 |
| R at 100% similarity (pure move) | 0 | 0 | 0 |
| R with edits | 0 | added + deleted | 0 |
| D (file removed) | 0 | 0 | deleted |

Invariant: for every commit, new code + churn + whole-file deletion equals the
sum of `added + deleted` over its non-binary rows. Binary rows are recorded
with `binary: true` and take part in no sum.

The file is the unit of "existing code". A new function added to an old file
counts as churn there; per-function attribution (§9) refines this.

### 5. Packages, sizes and lineage

**Row key.** A file's package is its directory when that directory holds an
`__init__.py` at that commit. Any other file's package is its directory path
cut to a fixed depth (the default is chosen during Phase 1 from fixtures and
recorded in the spec). Which directories hold an `__init__.py` is known from
the running file set built from numstat, so no commit is checked out.

**Size.** The running size of §3, summed per package. A package's size in a
period is the mean of its size at the period's start and end.

**Lineage.**

- A **move** is one commit that carries at least a threshold share of package
  A's lines into one package B, after which A holds no files. A and B become
  one row. The row is labeled with its latest name and lists every earlier
  name with the commit that renamed it.
- A **split** (A's lines go to several packages) or a **merge** (several
  packages go into one) does not join histories. Each package keeps its own
  row, and each row records the lineage edge (`from`, `to`, `commit`, share
  of lines). The drill-down shows it. No history is attributed silently to one
  side.
- The threshold is set from fixtures in Phase 1 and recorded in the spec.
  Fixture repositories with a known move, split and merge are written before
  the rule is coded, because this is where the view can most easily mislead.

### 6. `jank.json`

Wrapped by `add_schema_envelope` (`view: "jank"`, its own `schema_version`,
starting at `0.1.0`). Top-level keys:

- `history`: `mode` (`first-parent`), `head` (SHA), `commits` (count), first
  and last commit time.
- `period`: `kind` (`quarter` / `month` / `release`), `fiscal_start_month`,
  `tag_pattern` for releases.
- `joins`: the survey file read, or `null`, and a `missing` list naming the
  columns that could not be filled.
- `commits`: per commit `sha`, `time`, `mechanical` (`null`, or the reason it
  was flagged: `blame-ignore-revs` or `wide-symmetric`), and its `files`:
  `path`, `old_path`, `status`, `added`, `deleted`, `binary`, `new_code`,
  `churn`, `deleted_file`, `excluded` (`null`, `generated` or `vendored`).
- `packages`: `key`, `names` (with rename commits), `lineage` edges,
  `first_seen`.
- `periods`: `label`, `start`, `end`.
- `cells`: per package and period, `churn`, `new_code`, `deleted_file`,
  `commits_touching_existing` (commits with any churn there), `size`,
  `churn_per_kloc` (`null` below the size floor), `below_size_floor`.
- `files`: the per-file totals and, when a survey is joined, the columns of
  §7.

Field shapes, defaults and enum values are written into the spec section
added in Phase 1, and changes after that follow Appendix C.

### 7. Joins keep their columns apart

Given a `survey.json` for HEAD, rows join on file path at HEAD (on functions
once §9 exists). A file that no longer exists at HEAD keeps its history and has
empty join columns. Columns:

- churn and new code, over all history and over the last K periods;
- `cyclomatic_complexity` (every language);
- for Python, the `score-readability` band and the flags that set it
  (`cognitive 22>15`, `nesting 6>4`);
- in-degree and centrality;
- untested, from `test-coverage`'s reachability.

**No blended score.** The default order is band (`split`, `watch`, `ok`, then
files with no band), then churn, highest first. A row reads like "churned 400
lines in 2026-Q3; band split: cognitive 22>15, nesting 6>4; 31 callers;
untested".

### 8. Periods, normalization and what is left out of the ratio

- **Periods.** The calendar quarter is the default. A fiscal start month is
  one setting. Month is available. A **release** runs from one tag to the next
  along the first-parent line, tags chosen by a pattern; each release's
  details carry its start, end and length. Week and 4-4-5 calendars are not
  built until asked for.
- **Ratio.** Churn per 1,000 lines of the package's size in the period. Below
  a size floor the ratio is `null` and the cell shows raw counts with a
  marker, so a 40-line package with 60 changed lines does not top the table.
  The floor is set from data in Phase 1. Raw lines and
  `commits_touching_existing` are always shown beside the ratio: together they
  tell one rewrite apart from months of small edits. Displays use a log color
  scale.
- **Mechanical commits** are flagged, never dropped silently. A commit listed
  in `.git-blame-ignore-revs` is flagged. So is a commit that is both wide
  (many files) and symmetric (added close to deleted in each file), which is
  how formatter adoptions look; both thresholds come from data across more
  than one repository. Flagged commits are listed with their reason and left
  out of the cells by default; `--include-mechanical` puts them back.
- **Generated and vendored paths** are excluded and reported with their line
  counts. Phase 1 first checks whether the supply-chain tiers (spec §14)
  already classify first-party versus vendored paths well enough to reuse.

### 9. Later phases are decided here only in outline

- **Churn per function.** Changed line ranges are mapped to the functions they
  fall in at that revision. Which method (parse each changed file at each
  commit, `git log -L` per function, or blame at HEAD) is chosen by a timed
  trial on one repository first. Parses are cached by blob SHA. Functions are
  followed across moves by `shape_id` / `fingerprint`, because `stable_id`
  changes when a file moves.
- **Complexity over time.** File contents come from `git cat-file --batch`
  with no checkout, and only files changed in a period are rescored.

### 10. Cache

Per-commit records are cached by commit SHA under hypergumbo's cache base, so
`cache-status` and `cache-clear` cover them. Commits do not change, so the
cache only grows; a change to the extraction code bumps a cache version that
invalidates it.

## Consequences

- Core gains a git-history reader and a new read view. It runs `git` as a
  subprocess, which the I/O allowlist must name.
- A second package with a UI dependency joins the monorepo. Every CI workflow
  that installs packages by name must list it.
- The output is honest about its limits in the file itself: `history.mode`,
  `joins.missing`, `mechanical`, `excluded`, `below_size_floor` and lineage
  edges are all fields rather than footnotes.
- Not settled here, each set from data during the phase that needs it and
  written into the spec: the lineage threshold, the directory depth for
  non-Python files, the size floor, the mechanical-commit thresholds, and the
  per-function method.

## How it will be judged

Rankings computed from the first half of a repository's history are compared
against the `fix:` commits per file in the second half: churn alone,
complexity alone, callers alone, and the joined columns. If the joined columns
do not beat churn alone, the joins are decoration. hypergumbo first, then
bakeoff repositories that use conventional commits.
