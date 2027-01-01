<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
## Merging through an origin that tests before it merges

**When this applies.** In a checkout whose `origin` is not GitHub's and which names GitHub
with a remote called `github`. There, `origin` is a repository that tests a pushed branch
itself and, on green, moves `dev` to the branch's tip; a job on its machine then publishes
`dev` to GitHub, commit ids unchanged. `scripts/lib/forge-remote.sh` holds the rule, and
`git remote` shows which kind of checkout this is. In a checkout cloned from GitHub none of
this applies: `auto-pr` opens a pull request and polls CI as it always did.

**What you run is the same.**

```bash
./scripts/auto-pr --detach --title "..."   # pushes the branch to origin and hands off
./scripts/auto-pr wait                     # 0 finished, 2 still working, 1 no watcher
```

`auto-pr` opens no pull request and polls no CI server. It pushes the branch to `origin`,
waits for the worker's result about that exact commit, and cleans up. Nothing appears on
GitHub for an ordinary change until the publish, which is `dev` itself.

### How a run ends

| The worker says | The run ends | What to do |
|---|---|---|
| merged | `merged`, exit 0. `dev` holds the commit that was pushed; nothing is rewritten | Nothing |
| the trunk moved | The run rebases the branch, pushes and waits again, by itself, within its one deadline | Nothing. A branch that holds a merge commit is never rebased |
| a step failed | `ci_failed`, exit 1 | Fix it in a new commit and run `auto-pr` again |
| green, and the change touches a path `CODEOWNERS` gives an owner | The run goes on waiting for the owner's approval, then ends `governance_pending`, exit 0, with `PR_PENDING` kept | Tell the owner it is waiting. See "A held change" below |
| the change touches the pipeline's own files | A pull request on GitHub is opened for the server to test and the owner to merge: `governance_pending` | Tell the owner |
| the scheduled-run gate refuses | exit 1 | The same rule as on GitHub: the fix or the revert names the red step |
| it could not judge the change | `gate_not_judged`, exit 3 | Run `auto-pr` again: it asks again |
| nothing yet, and it holds the branch back: a scheduled run is under way on its machine or due within 25 minutes, or memory is short | The run says why and goes on waiting; that time is not taken from its own, up to 3 hours | Nothing: the test run starts by itself |
| nothing in time | `gate_timeout`, exit 2. The branch is still queued at origin | Run `auto-pr` again: it goes on waiting |

`origin` out of reach is `failed_gate_unreachable`, exit 1. **Nothing is queued locally**: the
commits are on the local branch, and the run is made again when `origin` answers.

### A held change

`origin`'s worker holds every change to an owned path until the owner approves that commit
there (`scripts/homelab/hg-approve`), with or without `--gov`. What `--gov` adds is a draft
pull request on GitHub for the owner to read; it is never merged there. `--gov` on a change
that touches no owned path is refused, because the worker would merge it on green.

- `.git/PR_PENDING` reads `gate-held:<branch>` from the moment the change is held, and
  outlives every exit. A run for another branch is refused while it is there.
- Once the owner has approved, `./scripts/auto-pr` on the branch again takes it up where it
  stands and finishes the merge. An approval covers the change, so it survives a rebase.
- To end a held change that will not be merged: delete its branch at `origin`, then
  `./scripts/auto-pr gov-cleanup <branch>`.
- The approval workflow of AGENTS.md is unchanged: no governance change is built or pushed
  before the owner has agreed to it.

### What reaches GitHub, and when

The session-start line `Sync with GitHub: ...` reports the publish job: it is silent while
GitHub is level or a few minutes behind, and says so when the job is blocked, disputed, or
has not brought the two level for an hour. The scheduled runs, their badges and the
scheduled-run gate read `origin/badges`, which the same job brings home.

Two things follow for anything that needs GitHub itself:

- A release (`prepare-release`) starts only when GitHub's `dev` is `origin`'s `dev`, and
  waits for the publish before it opens the pull request to `main` (the release-workflow
  playbook).
- `merge-pr`, `ci-debug` and `list-my-prs` talk to GitHub through the remote `github`.
  `ci-debug pipelines` shows the server's runs of what was published.

### What auto-pr no longer has

The offline queue (`.git/PR_QUEUE`; `auto-pr list`, `status`, `flush`, `prune`) is gone:
what has merged at `origin` and is not on GitHub yet is the queue, and the publish job
drains it. Those command words are refused by name. A queue file an older `auto-pr` left
stops a run, which lists the branches the file names: check out the last one, delete the
file, and run `auto-pr` there.

The rules behind all of this, and what each function does, are the header of
`scripts/lib/autopr-gate.sh`.
