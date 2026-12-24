<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Contributor Mode (Fork-Based Workflow)

For shared rules (TDD, coverage, testing, tracker, structural fix protocol, etc.), see the main `AGENTS.md` in the repository root.

This document covers the fork-based workflow for external contributors without write access.

## Setup
```bash
# 1. Fork the repo on GitHub to your account

# 2. Clone YOUR fork (not upstream)
git clone https://github.com/YOUR-USER/hypergumbo.git
cd hypergumbo

# 3. Add upstream remote
git remote add upstream https://github.com/iterabloom/hypergumbo.git

# 4. Install the packages, git hooks and test wrapper (dev-install needs an
#    active virtualenv)
python3 -m venv .venv && source .venv/bin/activate
./scripts/dev-install

# 5. Credentials for ./scripts/contribute (in .env, which is git-ignored, or exported)
export HG_GITHUB_TOKEN=your-github-token   # can push to your fork and open PRs upstream
export FORGEJO_USER=your-github-username   # older name the script still reads; your GitHub username
```

The code and its pull requests are on GitHub. `scripts/contribute` pushes your branch to your fork and
opens a PR against upstream `dev`. You can also do that by hand
(`git push -u origin <branch>` then `gh pr create --repo iterabloom/hypergumbo --base dev`);
if you do, leave any `.agent/tracker-workspace/` files out of the PR.

## Workflow
```bash
# 1. Sync with upstream
git fetch upstream
git checkout dev
git merge upstream/dev

# 2. Create feature branch (from dev)
git checkout -b yourname/feat/description

# 3. Do TDD work (same as maintainer workflow)
# ... write tests, write code, run pytest ...

# 4. Commit with sign-off
git commit -s -m "feat: description"

# 5. Create PR to upstream
./scripts/contribute
```

## Key Differences from Maintainer Workflow

| Aspect | Maintainer (`auto-pr`) | Contributor (`contribute`) |
|--------|------------------------|---------------------------|
| Push target | A branch on upstream | A branch on your fork |
| PR creation | Upstream branch → `dev` | Your fork's branch → upstream `dev` |
| CI polling | Waits and auto-merges | Exits after PR creation |
| Merge | Automatic on CI pass | Requires maintainer approval |

## Conflict Resolution: First Come, First Serve

If two contributors work on overlapping areas:
1. Whoever gets their PR merged first "wins"
2. The other contributor must rebase on the updated dev
3. No special coordination is expected or required
4. CI will fail on the second PR if there are conflicts

This is standard git workflow - small, focused PRs reduce conflict risk.

## After PR Merge

Once a maintainer merges your PR:
```bash
# Sync your fork with upstream
git checkout dev
git fetch upstream
git merge upstream/dev
git push origin dev

# Delete your feature branch
git branch -d yourname/feat/description
```
