<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Long-Running Output Capture Playbook

## The canonical pattern

For any command that takes more than a handful of seconds, **capture full output to a file, then read it back with `Read` or `Grep`**:

```bash
some-long-command > /tmp/cmd-output.log 2>&1
# then: Read /tmp/cmd-output.log     (or Grep for a specific pattern)
```

This is the shape every long-running invocation in this repo should take. The full transcript lives on disk; you can search it freely; you never have to re-run the command to recover output you already produced.

## Which commands this applies to

Commands that routinely run for many seconds to many minutes:

- `pytest` / `smart-test`
- `./scripts/auto-pr`
- `./scripts/merge-pr`
- `./scripts/release-check`
- `./scripts/bakeoff-broad` and `./scripts/bakeoff-deep` (all subcommands)
- `./scripts/ci-debug`
- anything that polls CI, drives the tracker, or contacts the network

When in doubt, capture. The disk is cheap; the context window is not.

## Anti-pattern: piping through `tail` / `head`

The shape to avoid is `<long-running-command> | tail -N` (or `| head -N`) as the *primary* capture method. The pipe buffers, the truncation destroys whatever the failure mode left earlier in stdout, and re-running the command to recover the lost lines is pure waste. Use the canonical pattern above instead.

(Note: `| tail -N` on a *cheap* command like `git log --oneline | tail -5` is fine — the rule is about long-running commands where re-running is expensive.)

## Anti-pattern: polling for process state

A reflex when waiting for a long-running command to finish:

```bash
while pgrep -f "python -m pytest" > /dev/null; do sleep 30; done
```

This loop **never exits** — `pgrep -f` matches against the full command line of every process, and the bash running the wait-loop has the literal string `python -m pytest` in its own argv. The loop self-matches and waits for itself forever. Same trap class as `ps aux | grep foo` (the `grep` self-matches in its own output).

**Standard workarounds:**

- **Match by PID.** Capture `$!` when starting the command, then poll `kill -0 $PID 2>/dev/null` (returns nonzero when the PID is gone). PIDs can't be self-matched.
- **The `[p]ytest` regex trick.** Write `pgrep -f "[p]ython -m pytest"`. The bracket-`p`-bracket is a regex character class matching `p`; the literal `[p]` in the wait-loop's argv has the brackets, which don't match the regex.

**Doctrine:** if you're reaching for `pgrep`, `ps | grep`, or any while-loop that polls process state, consider first that you might have other tools readily available that would do it without the trap.


## Reading the captured log

Use the `Read` tool on the file, or `Grep` for the pattern you care about. The log already has everything — re-running the command to "see what happened" produces nothing the file doesn't already contain.

## Special Hazards

### No tracker writes while auto-pr runs

**Rule:** do not run `tracker discuss` / `add` / `update` while an `auto-pr` run is in flight (`.git/PR_PENDING` exists). Wait for the run to end first.

A write during the run has two effects.

1. **The command blocks.** A mutating command that brings the pending ops to the sync threshold starts a sync inside itself, and the sync waits for `.git/PR_PENDING` to go: up to 15 minutes, with `auto-sync: a pull request is in flight: waiting for ... to be removed...` on stderr. If the file is still there at the end it prints `timed out waiting for .git/PR_PENDING to be removed, skipping sync` and returns; the write itself has succeeded, and the ops stay pending for the next mutating command to sync.
2. **The post-merge pull can abort.** After the merge `auto-pr` checks out the base and pulls. An op file written during the run can be one the pull also brings, and git refuses to overwrite it. `auto-pr` then prints `Git pull failed` and `Skipping cleanup. Run manually later`, and leaves the checkout on the base branch, behind the remote, with the merged feature branch still present.

**Recovery:**

- For the first: let the command finish. Never remove `.git/PR_PENDING` by hand to hurry it.
- For the second: `scripts/tracker reconcile`. It flushes the pending ops, fast-forwards, and restores from the journal, each step skipped when it is not needed. Then delete the merged local branch (`git cherry origin/dev <branch>` prints no `+` line for a branch that is merged).

Nothing written is lost in either case: every pending op is mirrored to the out-of-repo journal as it is written. No script copies tracker data aside or makes a `git stash`, so an entry in `git stash list` is somebody's own work, not a backup of tracker edits: leave it alone.

## Quick self-check before running a long command

- Will the output fit on one screen? If no, **redirect to a file**.
- Will the output be useful if only the last 30 lines survive? If no, **redirect to a file**.
- Is this a command listed above under "Which commands this applies to"? If yes, **redirect to a file**.
- Do I plan to keep working while it runs? If yes, **run in background + Monitor on the file**.

When in doubt, redirect.
