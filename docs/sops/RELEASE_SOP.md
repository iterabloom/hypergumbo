<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Release Standard Operating Procedure (SOP)

This document describes the hypergumbo release process, including what happens when the release pipeline runs, how to trigger releases, and troubleshooting guidance.

## Quick Reference

```
AGENT                                         HUMAN
─────                                         ─────
./scripts/prepare-release 0.8.0
  ├── Bump version
  ├── Update CHANGELOG
  ├── Run validations
  └── Create PR ────────────────────────────► Merge PR on Codeberg

                                              ./scripts/tag-release 0.8.0
                                                ├── Create signed tag
                                                └── Push tag ──► CI Release
```

## Release Workflow Overview

The release pipeline is defined in `.github/workflows/release.yml` and runs on GitHub-hosted runners.

### Trigger Conditions

The release workflow starts under two conditions:

1. **Tag Push**: When a version tag matching `v*` is pushed (e.g., `v0.6.0`, `v1.0.0-rc1`)
2. **Manual Dispatch**: Via the GitHub Actions UI or API (`workflow_dispatch`) with:
   - `version`: Required. The version to release (e.g., `7.0.0`)
   - `dry_run`: Optional. Set to `true` to skip PyPI publish (default: `false`)

### Pipeline Stages

The release workflow (`.github/workflows/release.yml`) runs on GitHub-hosted
`ubuntu-latest` runners with three jobs: `security-audit` and `io-manifest`
(both hard gates, run in parallel) then `build-and-publish`, which publishes to
PyPI (twine) and cuts a GitHub Release (`gh release create`).

Multi-Python matrix testing and integration tests are **not** part of the release
workflow. They run on the self-hosted Woodpecker `nightly` cron
(`.woodpecker/nightly.yml`, 5:30 AM UTC — Python 3.10–3.13 matrix +
`integration-test --quick`). Confirm a recent nightly is green before tagging.

```
┌─────────────────┐   ┌──────────────────────┐
│  security-audit │   │  io-manifest         │  ← hard gates, in parallel
│  (pip-audit,    │   │  (strace the CLI on  │
│  bandit, ...)   │   │  6 pinned repos)     │
└────────┬────────┘   └──────────┬───────────┘
         └──────────┬────────────┘
                    ▼
┌─────────────────────┐
│  build-and-publish  │  → PyPI (twine) + GitHub Release (gh release create)
│  (gated on both)    │
└─────────────────────┘
```

#### Job 1: security-audit (hard gate)
- **pip-audit**: Scans for known vulnerabilities in dependencies (with a documented
  `--ignore-vuln` carve-out list — see the workflow comments)
- **Bandit**: Security linting for Python code (`--quiet`)
- **pip-licenses**: Audits dependency licenses, warns on copyleft
- **trufflehog**: Scans for accidentally committed secrets (advisory)

#### Job 1b: io-manifest (hard gate)
Runs in parallel with `security-audit`. Installs the default package set
non-editable, as `pip install hypergumbo` would, then runs
`scripts/io-manifest run` over the six repositories pinned in
`docs/io-manifest/corpus.txt` under `strace` and compares the reduced set of
writes, deletes, renames, launches and connects with
`docs/io-manifest/expected.txt`. Fails on a new line, on any write into an
analysed repository, and on any network connection. The observed manifest and
raw traces are uploaded as the `io-manifest` artifact (14 days) whether the
job passes or fails. How to read a failure and when to update the expected
file: `docs/io-manifest/README.md`. Budget: about 5 minutes.

#### Job 2: build-and-publish
Only runs if both gates pass.

1. **Build**: Creates wheels + source distributions for all eight packages in dependency order
2. **SBOM**: Installs the built wheels into a scratch environment and inventories it
   (CycloneDX JSON), so the bill of materials describes what ships, with resolved
   dependencies. Best-effort: a missing or wrong SBOM is dropped with a warning, never
   a failed release. (Until v9.1.0 this step inventoried the build environment, so the
   published files listed `twine` and `cyclonedx-bom` rather than hypergumbo.)
3. **Checksums**: Generates SHA256SUMS for every artifact, the SBOM included
4. **Verify**: Dry-run install and twine check
5. **Publish to PyPI**: Uses the `PYPI_TOKEN` secret (skipped on dry run / when unset)
6. **Create GitHub Release**: Uses the Actions-auto-injected `GITHUB_TOKEN`
   (`permissions: contents: write`). Creates the release with the changelog notes and
   no assets (skipped when it already exists), uploads each wheel, tarball, the
   checksums and the SBOM one at a time with `gh release upload --clobber` and up to
   four attempts, then verifies by name that every built file is attached and fails
   the job if not. Re-running the job repairs an incomplete release instead of failing
   on "already exists". (`v7.0.0` and `v9.1.0` were left incomplete by one transient
   upload error each before this.)

## Prerequisites

### Secrets Configuration

One secret must be configured in the repository settings; the other is provided automatically:

| Secret | Purpose | How to Obtain |
|--------|---------|---------------|
| `PYPI_TOKEN` | Publishing to PyPI | Create at https://pypi.org/manage/account/token/ |
| `GITHUB_TOKEN` | Creating the GitHub Release (`gh release create`) | Auto-injected by GitHub Actions — no provisioning needed (the job requests `permissions: contents: write`) |

### GPG Signing Setup

Tags must be GPG-signed. Set up GPG signing before your first release.

#### Key Hierarchy (Recommended)

For security, use a master key on a trusted machine with subkeys on development machines:

```
Master Key [C] (trusted machine, kept offline)
├── Signing Subkey [S] (exported to dev machines)
└── Encryption Subkey [E] (exported to dev machines)
```

If a development machine is compromised, revoke subkeys and generate new ones without losing your identity.

#### Setup Steps

**On trusted machine (once):**

```bash
# 1. Create master key (Certify only)
gpg --expert --full-generate-key
# Select: (11) ECC → toggle off Sign → Curve 25519 → 2y expiry

# 2. Add signing subkey
gpg --expert --edit-key YOUR_EMAIL
# gpg> addkey → (11) ECC → keep Sign → Curve 25519 → 2y → save

# 3. Add encryption subkey
gpg --expert --edit-key YOUR_EMAIL
# gpg> addkey → (12) ECC (encrypt only) → Curve 25519 → 2y → save

# 4. Backup master key (store securely offline!)
gpg --export-secret-keys --armor YOUR_EMAIL > master-secret.asc
gpg --gen-revoke YOUR_EMAIL > revoke.asc

# 5. Export subkeys only (for dev machines)
gpg --export-secret-subkeys --armor YOUR_EMAIL > subkeys-only.asc
gpg --export --armor YOUR_EMAIL > public.asc
```

**On development machine:**

```bash
# 1. Import keys
gpg --import public.asc
gpg --import subkeys-only.asc

# 2. Trust the key
gpg --edit-key YOUR_EMAIL
# gpg> trust → 5 (ultimate) → quit

# 3. Configure git
git config --global user.signingkey YOUR_SIGNING_SUBKEY_ID
git config --global commit.gpgsign true
git config --global gpg.program gpg

# 4. Fix terminal issue (add to ~/.bashrc)
echo 'export GPG_TTY=$(tty)' >> ~/.bashrc
source ~/.bashrc
```

**On Codeberg:**

1. Go to https://codeberg.org/user/settings/keys
2. Add your public key under "GPG Keys"

#### Verify Setup

```bash
echo "test" | gpg --clear-sign  # Should prompt for passphrase
git commit --allow-empty -m "test: verify signing"
git log --show-signature -1  # Should show "Good signature"
```

### Version Consistency

Before releasing, ensure version is consistent across:
- `packages/hypergumbo/pyproject.toml` (`version = "X.Y.Z"`)
- `packages/hypergumbo-core/src/hypergumbo_core/__init__.py` (`__version__ = "X.Y.Z"`)
- Git tag (`vX.Y.Z`)

The `prepare-release` script handles this automatically.

#### Tracker version

`hypergumbo-tracker` is independently versioned (currently MPL-2.0, separate changelog at `packages/hypergumbo-tracker/CHANGELOG.md`). When the tracker has unreleased changes, pass `--tracker VERSION` to bump it alongside the main release. If omitted, `bump-version` warns when tracker source has changed since the last tag but leaves the version unchanged.

### Changelog

Update `CHANGELOG.md` with release notes. The workflow extracts the section matching the version for the release body. When releasing with `--tracker`, the script also stamps `packages/hypergumbo-tracker/CHANGELOG.md`.

## How to Release

### Primary Method: Agent + Human Workflow (Recommended)

This workflow separates automated preparation (agent) from authorization (human), respecting branch protection on main.

#### Step 1: Agent Prepares Release

```bash
# Main packages only
./scripts/prepare-release 2.5.0

# Main packages + tracker (when tracker has unreleased changes)
./scripts/prepare-release 2.5.0 --tracker 0.2.0
```

This script:
1. ✓ Verifies on dev branch with clean working directory
2. ✓ Bumps version in `pyproject.toml` and `__init__.py` (and tracker, if `--tracker`)
3. ✓ Updates CHANGELOG.md (`[Unreleased]` → `[2.5.0] - YYYY-MM-DD`; same for tracker changelog if `--tracker`)
4. ✓ Commits: `chore: release 2.5.0` (or `chore: release 2.5.0 (tracker 0.2.0)`)
5. ✓ Runs `./scripts/release-check` (tests, security, build)
6. ✓ Pushes to dev
7. ✓ Creates PR from dev → main
8. ✓ Outputs handoff instructions

**If any step fails**, the script stops and provides fix instructions.

#### Step 2: Human Reviews and Merges PR

1. Go to Codeberg and review the PR
2. Verify CI passes
3. Merge the PR (this requires human action due to branch protection)

#### Step 3: Human Creates Signed Tag

**Before running:** Have both your Codeberg SSH key passphrase and GPG signing key passphrase ready. The script makes multiple SSH connections and a GPG signing operation in quick succession, and passphrase timeouts between steps can cause the push to fail.

```bash
# Human runs this after merging the PR
./scripts/tag-release 0.9.1
```

This script:
1. Switches to main and pulls latest
2. Verifies version in pyproject.toml matches
3. Refuses to clobber an existing tag without consent
4. Verifies it can authenticate to `origin`, running `gh auth login` +
   `gh auth setup-git` when an https origin has no credential helper
5. Creates GPG-signed tag: `git tag -s v0.8.0`
6. Pushes tag to trigger release workflow
7. Optionally syncs dev with main

**Why step 4 precedes step 5.** GitHub removed password authentication for Git
in 2021, so an `https` origin with no credential helper prompts for a password
that cannot work. Tagging v8.0.0 hit exactly that: the tag signed, the push
failed, and the release was left half-done — a signed local tag, nothing on the
remote, and a script that could not simply be re-run because step 3 offers to
delete the tag it had just created. Authenticating first makes the failure free.

**Which account.** The org pays for two GitHub seats: `josh-iterabloom` (human)
and `jgstern-agent` (agent). Step 4 reports the authenticated login and warns if
it is neither. Note that `GH_TOKEN` / `GITHUB_TOKEN` in the environment override
`gh auth login` silently, so a human who has logged in as themselves can still
push as the agent; the step warns when either is set. (`HG_GITHUB_TOKEN`, this
repo's own variable, is not one `gh` reads and is not affected.)

### From a checkout whose origin is not GitHub's

Where a checkout merges through an `origin` that tests before it merges and names GitHub
with a remote called `github`, `dev` reaches GitHub some minutes after it merges. The same
two scripts are run, and `prepare-release` handles the gap: it starts only when GitHub's
`dev` is `origin`'s `dev`, merges the release commit through `origin`, and opens the pull
request to `main` only once that commit has been published. If its wait runs out, continue
on `dev` with `./scripts/prepare-release VERSION --resume`. `tag-release` reads `main` from
GitHub and ends by sending the merge of `main` into `dev` to `origin` as a branch. The
agent's playbook (`release-workflow.md`) has the detail.

### Manual Dispatch (for testing)

Via Codeberg UI:
1. Go to Actions → Release workflow
2. Click "Run workflow"
3. Enter version (e.g., `0.6.0`)
4. Optionally check "Dry run"
5. Click "Run workflow"

Via API:
```bash
source .env
curl -X POST \
  -H "Authorization: token $FORGEJO_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "ref": "dev",
    "inputs": {
      "version": "0.6.0-test",
      "dry_run": "true"
    }
  }' \
  "https://codeberg.org/api/v1/repos/iterabloom/hypergumbo/actions/workflows/release.yml/dispatches"
```

## Scripts Reference

| Script | Who Runs | Purpose |
|--------|----------|---------|
| `./scripts/prepare-release VERSION [--tracker TV]` | Agent | Full preparation: bump, changelog, validate, PR |
| `./scripts/tag-release VERSION` | Human | Create signed tag after PR merge |
| `./scripts/release-check` | Either | Validate release readiness (standalone) |
| `./scripts/bump-version VERSION [--tracker TV]` | Either | Just bump version (used by prepare-release) |

## Dry Run Mode

Both `prepare-release` and `tag-release` support `--dry-run`:

```bash
./scripts/prepare-release 0.8.0 --dry-run  # Shows what would happen
./scripts/tag-release 0.8.0 --dry-run      # Shows what would happen
```

For the CI workflow, dry run skips:
- PyPI publishing
- Forgejo release creation

Use dry run to:
- Verify the build process works
- Test the workflow after changes
- Validate a pre-release version

## Prerelease Detection

Versions containing these strings are marked as prereleases:
- `dev` (e.g., `0.6.0.dev1`)
- `rc` (e.g., `0.6.0-rc1`)
- `alpha` (e.g., `0.6.0-alpha`)
- `beta` (e.g., `0.6.0-beta`)

Prereleases are:
- Published to PyPI (but not default install)
- Marked as prerelease on Forgejo

## Troubleshooting

### Branch Protection Errors

**Symptom:** `remote: Forgejo: Not allowed to push to protected branch main`

**Solution:** Use the agent+human workflow:
```bash
./scripts/prepare-release VERSION  # Creates PR instead of direct push
# Merge PR on Codeberg
./scripts/tag-release VERSION      # Tags after merge
```

### Coverage Failure in CI (98-99%)

**Symptom:** Tests pass locally with 100% but fail in CI with ~99%

**Cause:** `sentence-transformers` (1GB+ with PyTorch) may not install on small CI runners, causing embedding-related code paths to be skipped.

**Solution:** This is handled automatically. The workflow uses `.coveragerc.no-embeddings` when embeddings are unavailable.

### pip-audit Fails on Non-PyPI Packages

**Symptom:** `pip-audit --strict` fails with warnings about packages not on PyPI

**Cause:** `tree-sitter-lean` and `tree-sitter-wolfram` are built from source.

**Solution:** `release-check` now uses `pip-audit` without `--strict` and distinguishes real vulnerabilities from non-PyPI warnings.

### Integration Tests OOM-Killed

**Symptom:** Integration tests fail with `ANALYSIS_FAILED` on Flask or Gin repos

**Cause:** Small CI runners don't have enough memory for large repos.

**Solution:** The `--quick` mode now only tests Express (proven to work on small runners).

### Workflow Doesn't Trigger on Tag Push

- Verify the tag matches `v*` pattern
- Check that tag was pushed: `git push origin v0.6.0`
- Ensure you didn't just push to a branch named after the tag

### Tests Fail in Release but Pass Locally

- Check Python version differences (CI tests 3.10-3.13)
- Run `./scripts/ci-debug analyze-deps` for dependency issues
- Some grammars need `./scripts/build-source-grammars` first

### PyPI Publish Fails

- Verify `PYPI_TOKEN` is set in repository secrets
- Check token hasn't expired
- Ensure version doesn't already exist on PyPI

### Forgejo Release Creation Fails

- Verify `FORGEJO_TOKEN` is set and has write permissions
- Check API rate limits

### Local Main Diverged from Origin

**Symptom:** `Your branch is ahead of 'origin/main' by N commits`

**Cause:** Failed direct pushes accumulated locally.

**Solution:**
```bash
git checkout main
git reset --hard origin/main
```

### Tag Already Exists

**Symptom:** Need to recreate a tag after failed release attempt

**Solution:**
```bash
# Delete local and remote tag
git tag -d v0.8.0
git push origin :refs/tags/v0.8.0

# Recreate
git tag -s v0.8.0 -m "Release v0.8.0"
git push origin v0.8.0
```

## Post-Release Checklist

- [ ] Verify package on PyPI: https://pypi.org/project/hypergumbo/
- [ ] Verify release on Codeberg: https://codeberg.org/iterabloom/hypergumbo/releases
- [ ] Test installation: `pip install hypergumbo==X.Y.Z`
- [ ] Sync dev with main (if not done by tag-release):
  ```bash
  git checkout dev && git merge main && git push origin dev
  ```
- [ ] Announce release (if significant)

## Platform Notes

CI runs exclusively on a self-hosted Linux runner. Multi-platform testing (macOS, Windows) should be done locally before tagging a release.

## Two-User Workflow (Optional)

For attribution clarity, you can use separate accounts:
- **Agent account** (e.g., `jgstern_agent`): Runs `prepare-release`, creates PRs
- **Human account** (e.g., `jgstern`): Merges PRs, runs `tag-release`

This makes it clear in the git history which actions were automated vs. human-authorized.
