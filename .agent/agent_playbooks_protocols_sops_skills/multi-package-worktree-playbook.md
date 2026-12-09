<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Multi-package pull request: one worktree per worker, integrated by cherry-pick

One pull request that changes many analyzers or packages at once is too much for one agent's context, and
several agents editing one checkout corrupt each other's work. This is the method that built the stable-id v21
pull request (#2473, about fifty items) and call-graph plan 1 part B (#2500, seven analyzers). An orchestrator
splits the work into file-disjoint packages, gives each worker sub-agent its own git worktree, and integrates
their commits by cherry-pick in a separate place.

## When to use it

- The change spans several packages or languages whose files do not overlap, and each part is a day's work or
  less for one agent.
- Do NOT use it for a change whose parts edit the same files: split the work differently, or build it in order.

## Plan (orchestrator)

1. **Packages.** A table: package name, the source files it owns (no file in two packages), its sub-points in
   build order, the tracker items each addresses. Shared core files (`analyze/base.py`, a linker, the taxonomy)
   belong to no package: a worker that must touch one makes the smallest hunk, in its own function where it can,
   and lists it in its report.
2. **Base.** One commit of dev. A read-only worktree of it is the BASE arm of every measurement.
3. **Brief.** One shared brief (rules, environment, how to build, how to measure, what to return) plus a short
   per-package message (worktree, package, sub-points). Every brief claim about a manual, a file or a count is
   checked before it is sent: a worker treats the brief as true.
4. **Workers.** One sub-agent per package, each with its model named on the call, never stronger than the
   project allows (here: Opus or weaker). Launch them in parallel only up to what memory and cores allow (six
   workers plus the orchestrator fit in 22 GB and 6 cores with `-n 2` test runs).
5. **Bars.** If the change moves call edges or ids that a judge will read, write the judging bars BEFORE any
   sample is drawn (pass thresholds, controls, what makes a bar fire).

## Worker environment

- Worktree `~/hg_wt/<package>` on its own local branch from the base commit. The worker never edits, commits,
  checks out or runs tests in the main checkout, and never runs the tracker.
- **The editable install points at the main checkout.** Every command that imports hypergumbo in a worktree
  needs `PYTHONPATH` set to the worktree's `packages/*/src`, or its tests run the main checkout's code and every
  result is wrong while looking fine. Check once: `python -c "import hypergumbo_core; print(hypergumbo_core.__file__)"`
  must print a path inside the worktree.
- Its own `XDG_CACHE_HOME` per package and per arm (results caches otherwise mix). Overriding `XDG_CACHE_HOME`
  hides the embedding model's cache: set `HF_HOME` to the real one.
- A fixture analysed as a tree must not sit under a directory named `test(s)`, `fixtures`, `spec` or `examples`
  (those are excluded): copy it to a scratch directory first, the same path for both arms.

## Worker rules

- Tests only through `scripts/smart-test <files> -n 2` (never `--full`, `--manifest`, a directory, or no
  paths); `git checkout -- .ci/affected-tests.txt` after each run. The mypy ratchet's breach is fixed, never
  bypassed. Coverage: such a run ends with a `NOT GATED (explicit run)` notice that lists each changed source
  file with its percent and missing lines in that run; the worker reads it on the round's last run and
  covers every line it added (a line of older code that other tests cover may stay listed). The gate itself
  (`--gate-changed` over a part of the tests goes red on lines the rest cover) and `check-package-coverage`
  are the orchestrator's: its pre-PR run holds both, once, on the integrated tip.
- A test run started while the orchestrator's pre-PR run is going waits for it: run tests in the background
  and keep writing code. A waiting `smart-test` (as `typed-self-map`, `check-package-coverage` and each tree
  of `measure-arms survey`) says so at once on stderr, starts by itself when the pre-PR run ends, and gives
  up after 3 hours with exit 75 having run nothing. Do not kill it, and do not route around it with pytest
  started directly; a second run in the same worktree is told the first is queued. Nothing waits for a
  worker's run but the pre-PR run's own start, for at most 20 minutes, and no run starts meanwhile
  (`scripts/prepr --help`, WHAT WAITS FOR A PRE-PR RUN).
- A new test starts a child process only when the child is the thing under test (CI is Python 3.11, runs as
  root, and lacks numpy and torch: see the coverage playbook).
- One commit per sub-point, `git commit -s -F <file>`, files staged by name. Never `git stash`, `git clean`,
  `git add -A`, `git push`, `git rebase`, `--amend` of a reported commit, `--no-verify`; never `auto-pr`.
  Never read or stage `.ops` files. Body ends `Addresses <full item id>` (never `Closes`).
- Commit text passes the vendor-name scrub: check the message before committing, read `git log -1` after.
- `CHANGELOG.md` is the orchestrator's: the worker proposes its lines in its report.
- Governance files are off limits.
- Every new function under `packages/*/src` is called from production code (else the scheduled
  test-only-reachability gate goes red after the merge). A module that starts emitting `calls` edges gets its
  row in its package's `test_call_anchor_gate*.py`.
- Stop a process only by PID after checking its working directory is the worker's own; never print a process
  list with arguments; never kill by pattern.
- At most one analysis of a real repository at a time; behavior maps go to disk (not `/tmp` when it is RAM) and
  are gzipped once their numbers are taken.

## How a worker builds each sub-point

1. Verify the premise on the base arm with a small fixture. The item's repro, sizing and prescribed fix are
   claims; "already fixed by <commit>" with the fixture's output is a valid result.
2. Sweep by mechanism: enumerate the sibling sites by a grep shown in the report; fix those in scope, list the
   rest.
3. Red, green, refactor, in the package's own tests; each test asserts reach first and has a control.
4. Mutation control: break the fix, watch the new tests go red, restore.
5. Measure both arms on the same tree at the same path with `scripts/measure-arms` (never a comparer written
   for the occasion: hand-made ones disagreed on what a moved call is): `survey <trees-file> <out-dir>` from
   the worktree, at a commit with no uncommitted source, then `compare <base-dir> <out-dir> --language L`.
   It counts resolved call SITES re-typed, gained (a newly resolved site apart from an extra destination at a
   resolved one), lost, and re-pointed, with a destination renamed in place counted as kept; it counts and
   flags and reclassifies nothing, so every loss and gain is there to be read. It draws seeded samples
   stratified over those kinds, and writes a row per tree to `<out-dir>/MEASURED.tsv`. `compare --help`
   defines every column.
   Beside it: the validation report, and dead-code candidates when callables change.
6. Keep a closure fixture with a one-line expectation, so the item can be closed on the merged code.
7. Write `RESULTS.md` as it goes; the final message says what was checked and what was not.

Step 5 is per sub-point, not per round. A sub-point that removes or re-points resolved edges is measured
before the next one is built on it, whatever it was derived from (a review fixture is one instance, not a
population): withdrawing an unmeasured rule later costs every commit built above it.

## Review (orchestrator)

An independent code review of each package (a sub-agent that is given the diff and the brief, not the
worker's conclusions) is commissioned right after the worker's FIRST build, before its measurement round, and
again on the integrated tip. A finding made after the measurement invalidates the measurement, and a review
is the cheapest of the three.

## Integration (orchestrator)

1. Integrate in a worktree of its own (or the main checkout once nothing else needs it), on a branch from
   dev's current head.
2. Cherry-pick ONLY each worker's own commits, in a stated order, and take the order from `scripts/measure-arms
   covered <base>..<branch> <arm-dir>...`: it prints the cherry-pick of the branch's MEASURED prefix (a source
   commit counts when it has a clean row for every tree of the trees file, compared against the range's
   base) and says why a commit has none. A commit that changes a dependency pin is never "measured" (both
   arms run in one environment): it is named apart and needs other evidence. Cherry-pick runs no hooks:
   run `scripts/repin-line-citations` after.
3. A pending tracker `.ops` file blocks checking out a branch cut from an older dev: rebuild the branch from
   dev's head by cherry-pick instead.
4. Run `PREPR_FINAL=1 scripts/prepr` on the integrated tip, in the background. No message to the workers:
   its start waits (up to 20 minutes) for the runs already going in their worktrees, and from then until it
   ends their new runs wait for it. In order, it runs the typed self-map gates (`scripts/typed-self-map`:
   test-only reachability and self-tree validation, which no pull-request CI runs; before the self-selected
   run, because a red there invalidates every step after it), the self-selected run, and the final checks:
   `scripts/check-package-coverage --serial` (a line covered only through another package's analyzer loses
   its coverage with no diff) and the tests no package owns. Between them these run every test file, each
   package's in a process of its own: that finds what a worker's own runs cannot (a stale pin in another
   package's test, a gate that enumerates every analyzer). What they do not test is interference between
   test files of different packages in one process, so a change to state shared across packages (a
   registry, a shared fixture, a conftest) gets `scripts/smart-test --full` as well, as `scripts/prepr
   --help` says.
5. A new meta key is a schema patch bump.
6. Measure the integrated tip against the base on the corpus (`scripts/measure-arms survey`, then `compare`).
   No source edit while an arm reads the checkout. The instrument keys on every call site
   (`meta.call_lines`, and the lines of a stub an edge supersedes), not on the first line of a merged stub.
7. Moved edges go to a blind judge: `measure-arms compare --packet <dir> --key-dir <elsewhere>` writes the
   packet (the judge sees source, not which arm an edge came from; one item per site; one plant in five, a
   namesake the call does not reach, or, where a repository has none, a labelled other-name plant that only
   checks the judge reads the site; the key apart). Score the two kinds of plant apart.
   A bar that fires goes to the owner with its cases.

## Pull request and cleanup

- `auto-pr` runs from the main checkout only (it refuses a linked worktree). One PR; its description carries the
  rulings, the bars and their results, every fired bar, and what was found and not fixed.
- After the merge, close each item on its closure fixture re-run on the merged code.
- Delete the worker worktrees and branches only after confirming every worker commit is on dev (`git cherry dev
  <branch> <base>`; a `+` line whose added and removed lines match a dev commit is the same change with moved
  context).
