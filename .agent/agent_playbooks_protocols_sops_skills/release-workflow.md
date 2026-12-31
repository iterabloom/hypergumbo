<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
## Release Workflow (Agent + Human)

Releases use a two-step workflow that separates agent preparation from human authorization.

### Agent Preparation
```bash
# Agent runs this to prepare everything
./scripts/prepare-release 0.8.0

# This script:
# 1. Bumps version in pyproject.toml and __init__.py
# 2. Updates CHANGELOG.md ([Unreleased] → [0.8.0])
# 3. Commits: "chore: release 0.8.0"
# 4. Runs ./scripts/release-check (all validations)
# 5. Merges the release commit into dev (auto-pr)
# 6. Creates PR: dev → main
# 7. Outputs handoff instructions
```

**In a checkout whose `origin` is not GitHub's** (the merging-through-origin playbook), `dev`
merges at `origin` first and reaches GitHub some minutes later, while `main`, the tags and the
pull request to `main` are GitHub's. `prepare-release` handles the gap itself:

- It refuses to start unless GitHub's `dev` is `origin`'s `dev`, commit for commit, and prints
  both commits when it is not. Wait for the publish (the session-start line says when it is
  blocked) and run it again.
- Step 5 merges the release commit through `origin` like any change.
- It then waits, up to `RELEASE_SYNC_WAIT` seconds (900), until GitHub's `dev` holds that
  commit, and only then opens the pull request. If the wait runs out, no pull request is
  opened: the release commit is merged and not yet published. Continue **on `dev`** with
  `./scripts/prepare-release VERSION --resume` (give `--tracker` as the first run did), which
  goes straight to the wait.
- The pull request's head commit already carries the green status posted when it was
  published, so GitHub can show the required check as passed before the CI server's own run
  of the pull request has ended. Wait for that run before merging.
- `tag-release` reads `main` from GitHub and pushes the tag there. Its last step sends the
  merge of `main` into `dev` to `origin` as a branch through `auto-pr`; that branch holds a
  merge commit and is never rebased.

**When a release check fails (step 4 above).** The release commit exists by then, on the
local branch `release/vVERSION`, and nothing is pushed. Fix what the check found, amend the
fix into the release commit, and continue:

```bash
git commit --amend            # the fix goes INTO the release commit, not beside it
./scripts/prepare-release 0.8.0 --resume     # give --tracker as the first run did
```

`--resume` skips the bump, the changelog and the commit, runs `release-check` again and then
pushes and opens the pull request. It refuses unless the branch is `release/vVERSION`, its
last commit is the release commit at that version, and that commit sits on top of
`origin/dev` (rebase the release branch first if dev moved). Do not finish the last steps by
hand: the pull request to main is a call to the forge that only this script makes.

A fix that has to be on dev before the release commit (a line the secret scan reports, a
change to a release script) goes through its own pull request first; then rebase the release
branch onto dev and resume. A fix that can only pass once core carries the new version (the
sharing package's minimum for core) can only go in the release commit.

### Human Actions (Required)
```bash
# 1. Review and merge the PR on the GitHub web UI
#    (origin is github.com; "Codeberg" in older docs is stale)

# 2. After PR merged, human runs:
./scripts/tag-release 0.8.0

# This script:
# 1. Switches to main and pulls latest
# 2. Verifies version matches
# 3. Refuses to clobber an existing tag without consent
# 4. Verifies it can authenticate to origin, running `gh auth login` +
#    `gh auth setup-git` when an https origin has no credential helper
# 5. Creates GPG-signed tag: git tag -s v0.8.0
# 6. Pushes tag (triggers release workflow)
```

**Step 4 runs before step 5 deliberately.** GitHub removed password auth for Git
in 2021, so an `https` origin with no credential helper prompts for a password
that can never work. Tagging v8.0.0 hit precisely that — the tag signed, the push
failed with `Password authentication is not supported for Git operations`, and
the release was left half-done: a signed local tag, nothing on the remote, and a
script that could not just be re-run, because step 3 offers to delete and
recreate the very tag it had signed a moment earlier. Authenticating first makes
that failure cost nothing.

**Which account signs and pushes.** The org pays for two GitHub seats —
`josh-iterabloom` (human) and `jgstern-agent` (agent). Step 4 prints the
authenticated login and warns when it is neither. One trap worth knowing: `gh`
prefers `GH_TOKEN` / `GITHUB_TOKEN` from the environment over its own stored
login, so a human who has run `gh auth login` as themselves can still push as
the agent seat; step 4 warns whenever either variable is set. This repo's own
`HG_GITHUB_TOKEN` is *not* a name `gh` reads and does not trigger the warning.

### Why Two Steps?
- **Branch protection:** main branch cannot be pushed to directly
- **GPG signing:** Tag must be signed with human's GPG key
- **Authorization:** Human explicitly approves the release

### Scripts Reference
| Script | Who | Purpose |
|--------|-----|---------|
| `./scripts/prepare-release VERSION` | Agent | Prepare everything, create PR |
| `./scripts/prepare-release VERSION --resume` | Agent | Continue at the checks after a fix is amended into the release commit |
| `./scripts/tag-release VERSION` | Human | Sign and push tag after PR merge |
| `./scripts/release-check` | Either | Validate release readiness |
| `./scripts/bump-version VERSION` | Either | Just bump version (part of prepare-release) |
