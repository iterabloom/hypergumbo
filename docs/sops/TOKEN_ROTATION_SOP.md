<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Token Rotation SOP (a forge token reached a transcript or log)

**Who:** the repository owner. **An agent must not do any step of this.** Agents are
barred from reading `.env` or handling secret values (AGENTS.md, Security Boundaries).

**When:** a forge token (`HG_GITHUB_TOKEN` for GitHub, or the dormant
`FORGEJO_TOKEN` for Codeberg) has been written somewhere it should not be. The
case this SOP was written for: on 2026-11-24 an agent ran `pgrep -af` while the
tracker's auto-sync was pushing. In those days the token was passed on git's
command line, so the process listing printed it into the agent's session
transcript (WI-jizos-tajib). PR #2384 fixed that root cause: tokens now travel in
the child process's environment or on its standard input, never on its command
line. The token that leaked was never rotated.

**Why redaction alone is not enough.** A transcript is copied to several places
on this machine. Its text was also sent to the model provider as part of the
requests made during that session. Scrubbing local copies is good hygiene, but
only revoking the token removes the risk.

> **Do the whole procedure in your own terminal, not through the agent.** Do not
> paste a token into the chat, and do not run these steps with Claude Code's `!`
> prefix: both put their text into a new transcript, and that would cause the
> same leak again. Use an editor to put values into files. Do not use
> `echo VALUE >> file`, because that leaves the value in your shell history.

---

## Quick reference

```
1  Identify    which key leaked, when, and every place the same value is stored
2  Quiesce     no auto-pr watcher, no agent session that could run a tracker sync
3  Bank        add the OLD value to the scrub list (before .env changes)
4  Mint        a new token with the same access as the old one
5  Install     the new value into .env (and any other store from step 1)
6  Verify      that an authenticated, read-only script works
7  Revoke      the OLD token at the forge
8  Audit       the forge's security log for use of the old token
9  Scrub       local copies (repo transcript stores, ~/.claude, notebook)
10 Record      on the tracker item, without the value
```

---

## 1. Identify

- **Which key.** The forge scripts use whichever backend `origin` points to.
  Run `git remote get-url origin`. If it says `github.com`, the key is
  `HG_GITHUB_TOKEN`; if it says `codeberg.org`, it is `FORGEJO_TOKEN`. If you are
  not sure which key was active at the time of the leak, rotate both.
- **Leak window.** From the time of the leak until the moment you revoke (step 7).
  This is the period step 8 audits.
- **Every place the same value is stored.** For each one, plan to replace the
  value (step 5):
  - `.env` in this clone, and in any other clone or machine that uses the same
    token.
  - The repository's CI secrets. No workflow in the tree reads the forge token
    from a CI secret: `.github/workflows/release.yml` reads only `PYPI_TOKEN`,
    and the Woodpecker pipelines only `badges_deploy_key`. A secret named
    `FORGEJO_TOKEN` may still be stored from workflows that have been removed:
    check under Settings → Secrets and variables → Actions whether a secret there
    holds the leaked value, and delete it.
  - Any password manager entry.

## 2. Quiesce

A detached `auto-pr` watcher reads the token once, when it starts. If you revoke
the token while a watcher is running, its merge fails partway through.

```bash
test -f .git/PR_PENDING && echo "auto-pr in flight: wait"
./scripts/auto-pr wait      # 1 = no watcher (go ahead); 2 = still working; 0 = just finished
```

Also make sure no agent session is running anything that can trigger a tracker
auto-sync (an auto-sync pushes with the token). Either end the session, or set
the mode to OFF and wait for its current command to finish.

## 3. Bank the old value for scrubbing (before touching `.env`)

The transcript scrubber (`.agent/hooks/_shared/scrub_secrets.py`) redacts two
kinds of values: credential-shaped values found in `.env`, and every entry in
`.secrets_for_scrubbing_upon_archive.txt` (gitignored). Once you replace the
token in `.env`, the scrubber no longer knows the old value. So add it to the
list first:

```bash
test -f .secrets_for_scrubbing_upon_archive.txt || \
  cp .secrets_for_scrubbing_upon_archive.txt.example .secrets_for_scrubbing_upon_archive.txt
chmod 600 .secrets_for_scrubbing_upon_archive.txt
$EDITOR .secrets_for_scrubbing_upon_archive.txt   # add the OLD token on its own line
```

Leave the old value in that file after the rotation. Once revoked it is harmless,
and keeping it there means any copy archived later is also redacted.

## 4. Mint a new token

Give it **the same access as the old token**, no more. To see what the old token
could do, open its page at the forge before you revoke it.

- **GitHub:** Settings → Developer settings → Personal access tokens. Prefer a
  *fine-grained* token restricted to this one repository and with an expiry date.
  What the scripts do with the token: push branches, open, merge and close pull
  requests, delete branches, and read CI runs and statuses. I have not checked
  how those actions map onto GitHub's permission names. If the new token is
  missing a permission, step 6 or the next `auto-pr` will tell you.
- **Codeberg (dormant backend):** Settings → Applications → Access tokens. If
  Codeberg is no longer used, revoke the old token and do not create a new one.
  Then empty `FORGEJO_TOKEN` in `.env`.

## 5. Install

```bash
$EDITOR .env                 # replace the value of HG_GITHUB_TOKEN (or FORGEJO_TOKEN)
stat -c '%a %n' .env         # expect 600; if not: chmod 600 .env
```

Make the same change in every other store you listed in step 1: other clones'
`.env` files, CI secrets, and your password manager.

## 6. Verify the new token

Use a read-only script that authenticates. `scripts/list-my-prs` exits 1 on an
authentication error:

```bash
./scripts/list-my-prs; echo "rc=$?"     # rc=0 and a PR list (possibly empty) = the new token works
```

The first write to use the new token will be the next `auto-pr`, or the next
tracker auto-sync. Watch that one finish.

## 7. Revoke the old token

At the forge, open the old token's page and delete or revoke it. Write down the
UTC time (`date -u`): that is the end of the leak window.

If step 8 has already shown signs of misuse, revoke first and do steps 4–6
afterwards. A short break in the tooling is acceptable in that case.

## 8. Audit for misuse during the leak window

- **GitHub:**
  - Your account's Settings → Security log.
  - The organisation's audit log, if the repository belongs to an organisation.
  - A fine-grained token's page shows when it was last used.
  - Look for pushes, branches, tags, releases, pull requests, webhooks, deploy
    keys, collaborators or Actions secrets that you did not make or expect.
- **Codeberg:** its logs are thinner. Review the repository's recent activity, its
  branches and its webhooks.

If anything is unexplained, treat it as a security incident. A rotation alone
does not resolve it.

## 9. Scrub local copies

Do this with **no agent session running**. The scrubber rewrites each file
atomically, so a session that is still appending to its transcript can lose the
lines it writes during the rewrite.

**a. The repo's transcript stores** (archives, `.last_*` files, training data,
orphaned session files under `.agent/`). The script below makes a dry run by
default:

```bash
./scripts/scrub-transcript-corpus            # counts only; values are never printed
./scripts/scrub-transcript-corpus --apply
./scripts/scrub-transcript-corpus            # expect 0 remaining
```

**b. Claude Code's own session files.** They live outside the repo, so the
script above does not sweep them. The same scrubber redacts them in place and
prints counts only:

```bash
# the directory name is the clone's absolute path with every non-alphanumeric character replaced by "-"
find ~/.claude/projects/"$(pwd | sed 's/[^A-Za-z0-9]/-/g')" -type f -name '*.jsonl' \
  -exec python3 .agent/hooks/_shared/scrub_secrets.py --in-place --repo-root "$PWD" {} \;
```

Other vendors' CLIs keep their own transcript directories. If one of them ran
during the leak window, sweep its directory the same way.

**c. The lab notebook and scratch space.** These include
`~/hypergumbo_lab_notebook/guidance_log/` (stop-hook guidance once embedded
`pgrep -af` output), notebook entries, and session scratch directories under
`/tmp/claude-*`. Use the same `find … -exec scrub_secrets.py --in-place` on their
text files. This method cannot see inside compressed files (`*.gz`).

**d. What you cannot scrub:**
- The text already sent to the model provider.
- Anything else that copied the transcript, such as a backup or a sync tool.

That is why step 7 is the step that removes the risk. If the value ever reached
git history, rotation is again the remedy. Do not rewrite history: force-pushing
is forbidden in this repo.

## 10. Record

Add a discussion entry to the incident's tracker item (here, WI-jizos-tajib).
Never include the value. Include:
- which key was rotated;
- the UTC time the old token was revoked;
- the result of the step 8 audit;
- the scrub counts from step 9.

```bash
scripts/tracker discuss WI-jizos-tajib 'Rotated HG_GITHUB_TOKEN; old revoked <UTC time>; security log: <result>; scrub: <counts>.'
```

Then tell the agent the rotation is done, so that it can remove the "token
rotation" reminder from its notes.

---

## Preventing a repeat

- Root cause: fixed by PR #2384, and `tests/test_token_not_on_command_line.py`
  stops a script from putting a token on a command line again.
- Commands that still expose secrets to whoever can see their output:
  - `ps`/`pgrep -af` while another tool passes secrets as arguments;
  - `env` or `printenv`;
  - `set -x` traces;
  - `git remote -v` when a remote URL embeds a token;
  - `cat .env`.
  Agents are told not to run these.
- If a value ever has to live somewhere the scrubber cannot detect it by shape,
  add it to `.secrets_for_scrubbing_upon_archive.txt`.
