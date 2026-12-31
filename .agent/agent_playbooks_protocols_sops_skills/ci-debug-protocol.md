<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
## CI Debugging Protocol
When CI fails but tests pass locally, use `./scripts/ci-debug`:

```bash
# List recent CI runs (shows status, commit SHA)
./scripts/ci-debug runs

# Check status of current commit
./scripts/ci-debug status

# Latest CRON verdict per workflow, whatever commit carries it (INV-bozid).
# `status` renders HEAD ONLY, and a cron status attaches to whichever commit was
# dev's tip when the cron fired — so `status` can report a clean HEAD while
# carrying NO information about the last full-suite or nightly run, in either
# direction. Exit codes are distinct on purpose: 0 all green, 1 a gate FAILED,
# 2 a gate has NO READABLE VERDICT in the window (silence is not green).
# Each verdict is followed by that pipeline's PER-STEP verdicts (OK / FAIL /
# ERR / SKIP) when .env carries WOODPECKER_SERVER, WOODPECKER_TOKEN,
# CF_ACCESS_CLIENT_ID and CF_ACCESS_CLIENT_SECRET; without them the output says
# so instead of showing nothing. `status` renders the same beneath each job.
./scripts/ci-debug cron-status              # default: origin/dev, 40 commits
./scripts/ci-debug cron-status origin/dev 60
./scripts/ci-debug logs self-claims-gate <sha>   # one STEP's transcript; found on ANY gate reporting on <sha> (WI-ratam)

# A RED SCHEDULED RUN: which commits (and PRs) to look at, per failure (WI-finat).
# The range is the last passed scheduled commit to the red one, from the
# verdicts on origin/badges; each failed step's log is fetched. Arms: a failed
# test its PR's CI ran and passed ("scheduled environment": another Python, a
# step that installs fewer packages); one its PR's manifest did not run (a
# listed file whose test is deselected by statement counts as not run); no
# commit touched it ("dependency": installed versions green vs red); a gate's
# flagged callable (commits that added or removed the name); an uncovered
# line (the commit that last changed it, else commits that changed the tests
# the index records on it). It names commits to READ, not a verdict.
./scripts/ci-debug trace                   # full-suite
./scripts/ci-debug trace nightly-3.10      # one nightly leg
# A run older than the published verdicts (before 2026-11-17): give the range and logs.
./scripts/ci-debug trace --green <sha> --red <sha> --log test-agent-infra=red.log \
    --green-log test-agent-infra=green.log
./scripts/ci-debug pr-of <sha>             # the PR that merged a commit
# The ledger (WI-taguj): one row per scheduled run, its PRs, what each PR's
# manifest left out, and whether the run found a failure or an uncovered line
# a PR's manifest had not run. Its last line is the selection's error rate.
# A run with no verdict, or a red run it cannot trace, is "unknown", never clean.
git fetch origin badges && ./scripts/ci-debug pipelines /tmp/p.jsonl 3
./scripts/ci-debug trace --ledger full-suite --pipelines /tmp/p.jsonl   # --json too
# Woodpecker's pipeline records (event, created, started, finished, status), 50 a
# page, to a local file; the newest N again in full with every step's times
# (WI-rubak: run lengths, runner idle time, a PR's setup before its first test).
./scripts/ci-debug pipelines /tmp/p.jsonl 40 120

# Analyze tree-sitter dependencies (finds missing packages)
./scripts/ci-debug analyze-deps

# GitHub Actions (WI-pubur). Only the release workflow runs there; everything
# above reads Woodpecker. `--actions` may go anywhere on the line. Read-only.
./scripts/ci-debug runs --actions release.yml      # recent runs, incl. workflow_dispatch dry runs
./scripts/ci-debug status --actions <run-id>       # jobs, steps, conclusions, durations
./scripts/ci-debug logs --actions <run-id> [job]   # one job's log; default: the first failed job
./scripts/ci-debug artifact --actions <run-id> <name> <new-empty-dir>
# Logs and artifacts are served through a redirect to a storage host. The
# command follows it only when that host is listed in ALLOWED_WEBSITES.md;
# otherwise it names the host and exits 3. Adding a host is an owner decision
# (the allowlist says so) — ask, with domain and rationale, rather than route
# around it with gh or curl.
```

**`auto-pr` exit-code recovery.** When `./scripts/auto-pr` exits non-zero:

- **Exit 0:** Success: the change merged, or (`governance_pending`) it is left for the owner. Nothing is ever queued locally.
- **Exit 1 with `Nothing is queued`** (recorded state `failed_remote_unavailable`, or `failed_gate_unreachable` where origin is not GitHub's): the push or the pull request did not get through. The commits are on the local branch; run `./scripts/auto-pr` again when the remote answers.
- **Exit 1 with `.git/PR_QUEUE holds ...`** (recorded state `failed_queue_left_over`): a queue file from an older `auto-pr`. Check out the last branch it lists, delete the file, and run `auto-pr` there.
- **In a checkout whose origin is not GitHub's**, a run pushes to origin and waits for its worker; what each ending means is in `merging-through-origin-playbook.md`.
- **Exit 1:** Failure. Run `./scripts/ci-debug status` to diagnose, fix the issue in a new commit, then re-run `./scripts/auto-pr` (it pushes and polls the commit it pushed). `./scripts/merge-pr <PR_NUM> --wait-for-ci` after a push made by hand is the second choice: started within seconds of the push it can read the pull request's previous head and return that commit's failed status at once, so first check that `ci-debug status` shows the new commit.
- **Exit 1 with `scheduled gate: the full suite is RED ...` and `MERGING IS STOPPED`** (recorded state `blocked_scheduled_red`): not a failure of this pull request's CI. The last scheduled full run is red and the branch names no red step. Fix or revert what the scheduled run found, in a branch whose commit carries `Fixes-scheduled-run: <step>`; once commits naming every red step are on dev, other changes merge again. Do not merge past it with `merge-pr`.
- **Exit 1 with `The remote '<url>' is not a github.com repository`** (recorded state `refused_remote_not_github`): `origin` in this checkout is not GitHub's, and no remote named `github` names GitHub either (with one, `auto-pr` merges through `origin` and the other scripts ask GitHub by that name). Nothing was pushed or asked; `merge-pr`, `ci-debug`, `list-my-prs`, `contribute` and `prepare-release` stop the same way. These scripts talk to GitHub and to no other forge, and no setting changes that. Do not change a remote to get past it: report which checkout this is.
- **Exit 2:** Timeout (CI stuck or slow). Try `./scripts/merge-pr <PR_NUM> --wait-for-ci --timeout 3600`, or if CI already passed, `./scripts/merge-pr <PR_NUM>` to merge immediately. If CI remains stuck, follow Scenario B.
- **Exit 3:** Hung (no CI jobs started after 5 min). `auto-pr` already retried with exponential backoff (close PR, wait, repush — up to 4 times). All retries failed, meaning CI runners may be down. Follow Scenario B. Do NOT manually kill processes, clear PR_PENDING, or start new branches.

**Scenario B (CI stuck after timeout).** Do NOT accumulate more changes to git-tracked hypergumbo code. Run `./scripts/ci-debug status` once per hour (manually, not in a loop). When CI recovers, use `./scripts/merge-pr <PR_NUM>` to merge. It is fine to wait.

**CI workflow topology** (the first three run on Woodpecker, the fourth on GitHub Actions):
- **`.woodpecker/woodpecker.yml`**: Fast per-PR check (smart-test on changed packages). Gates merge. **The self-claim drift gate is NOT here** — it was removed from the per-PR pipeline on 2026-08-30 (owner decision) once it became the critical path at ~14 min, against the 3m49s its move into that pipeline was justified on. A self-claim regression is therefore no longer merge-blocking; it surfaces on the next full-suite cron, up to ~12h later. **One shape is merge-blocking again (INV-jojog, 2026-10-17):** the `claims-coverage` step runs `scripts/check-claims-coverage` (~30 s: the python analyzer over the shipped roots, then `verify_claims`' own coverage decision) and fails a PR whose shipped code calls a module the I/O catalogue can neither row nor enumerate — the shape behind four of the five self-claims reds since 09-03. Its exit 1 prints the module and the remedy (a dated `module_completeness` entry at the exact slot); exit 2 is infrastructure.
- **`.woodpecker/full-suite.yml`**: Periodic validation (three times daily at 01:00, 09:00 and 21:00 UTC + manual dispatch). **Now the ONLY arm of the self-claim drift gate.** Its last step, `publish-verdict`, pushes each step's result, the commit and the coverage figure to `scheduled/full-suite.json` on the `badges` branch (each nightly leg pushes `scheduled/nightly-<version>.json`); session start reads those files from `origin/badges` and says when a run is red, too old, or could not be checked. Its steps collapse into one aggregate commit status on GitHub, so a drift verdict reads as "full-suite is red" there — `ci-debug cron-status` finds the verdict wherever it landed AND names each step's own verdict beneath it (`OK` / `FAIL` / `ERR` / `SKIP`), so attribution needs no log fetch and a sibling sitting red no longer masks this gate (INV-bozid, both halves). Use `ci-debug logs <step>` for the transcript of the step it names. The per-gate workflow-file split (remedy (a)) is only needed if a gate ever wants its own GitHub check context. Runs all packages in parallel. Does NOT trigger on push to dev — with 20+ merges/day and singleton concurrency, the queue never clears. Stop-the-line fires from scheduled runs, so there may be a delay between a breaking merge and the andon cord — this is expected, not a bug.
- **`.woodpecker/nightly.yml`**: Runs at 5:30 AM UTC. Multi-Python matrix (3.10–3.13) and integration tests, so release.yml can skip them when the release SHA was already covered. **It publishes ONE COMMIT STATUS PER MATRIX LEG** — `ci/woodpecker/cron/nightly/1` … `/4`, and no bare `.../nightly` context. This line previously named the contexts `nightly/test-matrix` / `nightly/integration-tests` and claimed "`ci-debug status` works for nightly runs too"; both were false and are corrected here (INV-bozid). `status` renders HEAD only, and a nightly verdict lands on whatever commit was tip at 5:30 — use **`ci-debug cron-status`**, which finds it wherever it is and names the failing leg. Measured the day that landed: leg 1 was FAILING sixteen commits back and `status` said nothing about it.
- **`.github/workflows/release.yml`**: Triggered by version tag push or manual dispatch. Security audit is a hard gate before publish. Test-matrix and integration-tests are deferred: if nightly already covered the SHA they're skipped, otherwise they run post-publish as verification.

**Common root causes**:
- **Missing dependencies**: Analyzer uses a package not listed in `pyproject.toml`
- **Version mismatch**: CI has different package versions than local
- **Platform differences**: Some packages don't have wheels for CI's platform

**Dependency verification**:
- Use `./scripts/ci-debug analyze-deps` to compare imports vs pyproject.toml
- Use `pip index versions tree-sitter-<lang>` to verify package exists on PyPI

**The escape-hatch policy** (no `skipif` / `pytest.skip()` patterns):
- Tests assume dependencies work; they do **NOT** skip when dependencies fail. If a grammar package, tree-sitter wheel, or other runtime dep breaks upstream, CI must fail loudly rather than silently green.
- Recovery procedure when an upstream dep breaks: pin to the last known-good version in `pyproject.toml` (e.g. `tree-sitter-language-pack==0.13.0`), add a comment naming the upstream issue or PR that motivated the pin, and ship the pin in its own PR so CI returns to green.
- Graceful-degradation behavior (analyzers returning `skipped=True` when an optional grammar is unavailable) is tested via **mocking**, never by running the test suite with the grammar genuinely missing.
- Three escape-hatch shapes that must not appear in test files:
  - module-level `pytestmark = pytest.mark.skipif(not is_available(), ...)`
  - per-test `@pytest.mark.skipif(not AVAILABLE, ...)`
  - runtime `if result.skipped: pytest.skip(...)`
- The same logic applies to optional dependency extras (`hypergumbo[rust-analyzer]`, etc.) — write real tests against the installed code path plus a separate mock test that exercises the "extra not installed" branch. Detail in the optional-dependency-testing playbook.
