<!-- SPDX-License-Identifier: MPL-2.0 -->
# hypergumbo-tracker (`htrac`)

A work tracker that lives in your git repository, built for projects where AI
agents and people share the backlog. Items are append-only YAML op-logs:
git-merge-safe, causally ordered, with field-level access control. Agents get
structured task selection (`htrac ready`) and stop-hook commands; people get
locks, tiers, a terminal UI and statuses reserved to a person.

Two roles: a **person** is an account acting on its own behalf, where
responsibility for its acts rests; an **agent** is an account acting on a
person's behalf. Both name a relationship, not a kind of being. Ops store the
person role as `by: human`, the spelling every release has written, and
everything a reader sees says "person".

The package is `hypergumbo-tracker`; its command is `htrac` (also installed as
`hypergumbo-tracker`). It was written for the hypergumbo project and needs
nothing from it.

See [CHANGELOG.md](CHANGELOG.md) for release history.

## Quickstart

In a git repository (a fresh GitHub clone is fine), as your own (person's)
account:

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install hypergumbo-tracker
htrac init                     # .agent/tracker/ and .agent/tracker-workspace/
htrac setup                    # config, git plumbing, AGENTS.md block; re-runnable
htrac add --kind work_item --title "Write the README"
htrac ready                    # what to work on next
htrac tui                      # terminal UI
```

`htrac init` requires a person. Under an account whose name
matches `actor_resolution.agent_usernames` (default `*_agent`) it exits 1 with
`error: init requires a person (current user 'x_agent' is an agent)`.
That is intended: init writes the governance config, which an agent must not
own.

`htrac setup` writes `.agent/tracker/config.yaml.template` (the built-in
defaults, see [Configuration](#configuration)), copies it to the git-ignored
`.agent/tracker/config.yaml`, configures git (merge=union for `.ops` files, a
textconv driver so `git diff` shows item state), adds a managed tracker block
to `AGENTS.md`, and reports what needs attention. It installs no scripts,
and no git hooks unless the config asks for them
([Recovering pending ops](#recovering-pending-ops)).

Extras:

| Extra | Installs | For |
|-------|----------|-----|
| `pip install 'hypergumbo-tracker[serve]'` | starlette, uvicorn, watchfiles, bcrypt, webauthn | `htrac serve`, the web server. Without it, `htrac serve` prints this install line and exits 1. |
| `pip install 'hypergumbo-tracker[dedup]'` | onnxruntime, tokenizers | `htrac validate --deep-similar` (embedding near-duplicate warnings; downloads a ~140 MB model from huggingface.co on first use) |

## Recommended deployment

Two OS accounts: the person's (say `alice`) and the agent's (`alice_agent`,
matching `actor_resolution.agent_usernames`); the next section creates them.
More agent accounts work the same way, and every account that matches no
pattern is a person.

1. **One install that the agent can run but not change.** Install the tracker
   once, non-editable, under the person's own account, from a release you
   have reviewed (for example `pipx install hypergumbo-tracker`), where the
   agent account can read and run it but not write it. Run the commands
   reserved to a person (`htrac init`, the reserved statuses) from that copy. The checks
   that refuse an agent run inside the tracker's own code, so an install the
   agent can edit (an editable install in a checkout it writes, or a
   virtualenv it owns) makes them advisory. Run by a person, `htrac setup`
   warns when the code it is running can be changed by any other account:
   owned by another account, or group- or other-writable. Repositories differ by their config, not by
   their install: a key a config leaves out keeps the older behaviour, so one
   install serves repositories set up at different versions. A repository
   that develops the tracker itself keeps an editable install; that is a
   development setup.

   Run `htrac setup` once from that copy in the agent's checkout. It offers to
   save the tracker's place in the person's own settings
   (`~/.config/hypergumbo-tracker/config.yaml`, key `default_root`), and from
   then on `htrac` finds it from the person's home, or any directory with no
   tracker here or above. Run by the agent and declined, `htrac setup` prints
   the whole recipe, with `pipx` and without it. In a repository that develops
   the tracker, a copy older than the checkout's says so in one line.
2. **The config under `/etc`.** Host-protected mode ([Where the config comes
   from](#where-the-config-comes-from)) keeps each repository's config in a
   directory root owns, so no repository account, the agent's included, can
   change the statuses, the rules reserved to a person or the sync settings.
3. **A token of the agent's own, in `.env`.** Auto-sync runs in the account
   that ran the mutating command, usually the agent's, so its forge token
   should be one made for that account: a fine-grained token limited to the
   one repository (contents, pull requests and commit statuses), or a bot
   account's, not the person's own login. Put it in the repository's `.env` as
   `NAME=<token>`, `NAME` being the first variable of `sync.github_token_env`
   (or `FORGEJO_TOKEN`) ([Syncing with a forge](#syncing-with-a-forge)).

What the OS account does not cover: ops are text files in the repository, so
an account that can write the repository can write an op claiming another
author. The tracker checks the account when it writes an op, not when it
reads one from another clone.

## Signed ops

Signing closes that gap (ADR-0066, being built in stages). Each account signs
its ops with its own SSH key, which root's **anchor** key has certified as
`person:<account>` or `agent:<account>`; a verifier trusts the anchor and
nothing else. An op verifies when its signature, made by `ssh-keygen -Y sign`
(OpenSSH; tested with 9.6), checks out for the principal its `by` and `actor`
name, at its `at`, and covers the item ID and every field of the op, so an op
cannot be moved to another item, re-dated or claimed by another account.

Available now:

- With `signing.mode` set to `warn` or `enforce`, every op written to an
  item is signed with the account's key: `signing.key` in the account's own
  settings, `$XDG_CONFIG_HOME/hypergumbo-tracker/config.yaml` (by default
  `~/.config/...`), never the repository's config:

  ```yaml
  signing:
    key: ~/.ssh/htrac_ed25519-cert.pub   # the certificate root signed
  ```

  The private key sits beside the certificate or is loaded in `ssh-agent`.
  Without a usable key, `enforce` refuses the write and `warn` writes the op
  unsigned, saying so on stderr once per command. The edit-mode log, which stays in one
  clone, is not signed.
- `htrac verify` checks every op against the anchors and exits 1 if any op
  is unsigned, carries no signature of an accepted scheme, or fails to verify.
  `--json` gives the counts and each failure.
- The anchors are read where the config is read: on a host with the
  host-protected config, `allowed_signers` in that root-owned directory and
  nowhere else; otherwise `.agent/tracker/allowed_signers`, which any account
  that writes the repository can change. A revocation list, `revoked.krl`
  beside it, is used only with the anchor's signature over it
  (`revoked.krl.sig`, namespace `hypergumbo-tracker-krl`); an unsigned or
  altered one makes `htrac verify` fail rather than be ignored.
- The config keys `signing.mode` and `signing.accepted` (below).

- Ops are checked whenever items are read, by every command and the TUI,
  including the checks a write makes first (locks, statuses reserved to a
  person). Under `warn` an op that fails is applied and reported; under
  `enforce` it is not applied, and an item whose create op fails cannot be
  read at all. With no anchors, every op fails. Reported in `htrac show`
  (and its `rejected_ops` in `--json`), `htrac validate` (warnings under
  `warn`, errors under `enforce`), the TUI's warning column and detail pane,
  and the stop hook's guidance. Ops that verified are remembered in
  `$XDG_STATE_HOME/hypergumbo-tracker/<repo-id>/verified_ops`, so only new ops
  run `ssh-keygen`; a changed anchor or revocation list checks every op again.
  The edit-mode log is not checked: it stays in one clone, and the file's
  owner is what decides who may write it.

- `htrac signing adopt`, run by a person with a key, signs a manifest of
  the ops the repository holds at that moment with no signature, in
  `.agent/tracker/manifests/` (commit it). An op a manifest lists is applied
  whatever its signature, so a repository's history stays readable under
  `enforce`, and an unsigned op written later does not count. A signed op is
  never swept into a manifest by `adopt`; `adopt --digests FILE` lists
  exactly the ops of a file `htrac keys revoke` wrote. A manifest signed by
  an agent's key, or edited after it was signed, is not used, and
  `htrac verify` says so.

### Setting up the keys: `htrac keys`

Each account makes its own key; root holds the anchor and certifies the
keys, in the host-protected directory beside the repository's config
(`/etc/hypergumbo-tracker/<id>/`, which `htrac setup` tells root to make).

```
htrac keys init                    # each account, not root
sudo htrac keys setup [--mode warn|enforce]
sudo htrac keys certify <account>  # a new account, or a new (rotated) key
sudo htrac keys renew <account>    # the same key, a new expiry
sudo htrac keys revoke <account>
sudo htrac keys audit              # any account may run it; root sees everything
```

- `keys init` makes `~/.ssh/hypergumbo_tracker_ed25519` (0600, no
  passphrase, so an agent signs unattended; `--key` adopts another,
  `--rotate` moves the old one aside), links
  `~/.ssh/hypergumbo_tracker_ed25519-cert.pub` to the certificate root will
  issue, and points the per-user `signing.key` at that link.
- `keys setup` makes the anchor (or takes one, `--anchor`), writes
  `allowed_signers`, certifies each account that can write the repository
  (owners and group members of the checkout) as the role the config's
  `agent_usernames` proposes, renews certificates within 30 days of expiry,
  and sets `signing.mode`. Run again with nothing to change, it changes
  nothing.
- `keys revoke` adds the account's key to the anchor-signed `revoked.krl`
  and keeps the account's ops that verified until then in a file, for a
  person to re-attest with `htrac signing adopt --digests FILE`.
- Every change is listed before it is made and asked about (`--yes` does
  not ask), the file it replaces is kept beside it with a timestamp, and
  `keys.log` gets a line for it. Root reads an account's public key as that
  account (`runuser`), so a key file linked elsewhere reads nothing root
  alone could.
- The wizard runs as root only when every module it loaded, the
  interpreter, and every directory above them are root's and writable by
  no other account. Otherwise (an editable install in a checkout, or
  `--print`) it prints the commands as a script to review and run with
  `sudo sh`.
- `keys audit` checks what the guarantee rests on, a line each, and exits 1
  on a failure: every account that can write the repository has a current,
  unrevoked certificate naming it with the role the config proposes, and
  no certificate names anyone else; no agent account is in `sudo`, `wheel`
  or `admin`, has sudoers rights (`sudo -l -U`), shares a uid, or gets an
  ssh-agent forwarded in (`sshd -T`); each account's key and `~/.ssh`, and
  the anchor's directory, are their owner's alone; no account's ssh-agent
  socket is open to others; the in-repo `allowed_signers` and revocation
  list are the host-protected ones. A certificate within 30 days of expiry
  and a `signing.mode` below `enforce` are reported, not failed. What an
  account other than root cannot see is reported as unchecked, and so are
  the forge settings.
- Root never writes into the repository: copy `allowed_signers` (and
  `revoked.krl`, `revoked.krl.sig`) into `.agent/tracker/` and commit them.

To adopt signing: `htrac keys init` in each account, `sudo htrac keys setup`
(which sets `warn`), commit the anchors, `htrac signing adopt` as a person,
check `htrac verify`, then `sudo htrac keys setup --mode enforce`.

## Running the agent as its own OS user

The tracker tells agents from persons by the OS account (`os.getuid()`): an
account whose name matches `actor_resolution.agent_usernames` (default
`*_agent`) is an agent, and commands reserved to a person refuse it. A single
account works (it is then the person); for access control the OS enforces,
run the agent as its own user:

```bash
# From the person's account (needs sudo)
sudo useradd -m myproject_agent
sudo groupadd project-dev
sudo usermod -aG project-dev yourname
sudo usermod -aG project-dev myproject_agent
```

**Important:** Group membership doesn't take effect in existing shells. Either
log out and back in, or run `newgrp project-dev` in your current session.

If the repo lives under the agent's home directory, the person's account also needs
traversal access:

```bash
# From the person's account (needs sudo)
sudo chmod o+rx /home/myproject_agent
```

Run `htrac setup` from the person's account: it can then fix config ownership. It
handles common pitfalls automatically:
- **Running as agent?** Prompts to switch to the person's account and prints
  ready-to-paste setup commands (venv activation, `htrac setup`, group fixes).
- **Cross-user repo ownership?** Auto-adds `safe.directory` to git config.
- **`.git/config` not writable?** Falls back to `--global` for textconv.
- **Two-user group misconfigured?** Reports specific problems (missing
  group-write, missing setgid, user not in group) with fix commands that
  include the detected group name.
- **Config owned by wrong user?** Auto-fixes when run by the person.

Set group ownership on the directories the wizard created so both users can
write to ops files:

```bash
# From the person's account (needs sudo)
sudo chgrp -R project-dev .agent/tracker .agent/tracker-workspace
sudo chmod -R g+rws .agent/tracker/.ops .agent/tracker-workspace .agent/tracker-workspace/.ops .agent/tracker-workspace/stealth
```

Verify the person's account can write:

```bash
# From the person's account (must have run newgrp project-dev or started a new session)
touch .agent/tracker-workspace/.ops/test && rm .agent/tracker-workspace/.ops/test
```

If you get "Permission denied", check that `newgrp project-dev` was run (or
start a new login session).

**Note:** Git does not track file ownership or group permissions. After a fresh
`git clone`, you must re-run `htrac setup` and repeat the `chgrp`/`chmod`
commands above.

## Permission testing

For two-user setups, verify the permission boundary end-to-end with the
[Permission Test Playbook](tests/permission/README.md). The playbook
exercises the operations reserved to a person (lock, stealth, delete), agent restrictions,
and filesystem permission checks. If tests fail, re-run `htrac setup` (see
[Running the agent as its own OS user](#running-the-agent-as-its-own-os-user) above) and follow its fix instructions.

## Agent usage

These commands are run **as the agent user** (e.g. `myproject_agent`). The
tracker records `by: agent` on each operation, and the commands reserved to
a person (`lock`, `stealth`, `discuss --clear`) are blocked.

```bash
htrac ready                    # What should I work on?
htrac check-messages           # Any unread messages from a person?
htrac clusters                 # Predicted clusters of the open items (TF-IDF kNN)
htrac priority-trend --since 2026-06-01   # SVG scatterplot: open items' mean priority per day
htrac priority-trend --csv > trend.csv    # the same series as CSV (day,open,mean_priority)
htrac update :1 --status in_progress   # Claim the top item
htrac add --kind work_item --title "Add Dart analyzer" --priority 1
htrac update INV-lusab --status done --note "Fixed in PR #42"
htrac show INV-lusab           # Full item details
htrac list --status todo_hard  # Filtered listing
htrac discuss INV-lusab "Root cause confirmed in parser.py"
htrac deps INV-lusab           # Dependency graph view
htrac batch < commands.txt     # Bulk operations
```

**Positional aliases:** `htrac ready` and `htrac list` assign shortcuts `:1`,
`:2`, etc. to their output rows. Use them in the next command (e.g.
`htrac update :1 --status in_progress`). Aliases reset after any non-list
command.

**`--note`** on `update` is shorthand for a follow-up `discuss` entry — e.g.
`htrac update WI-foo --status done --note "Fixed in PR #42"` updates status
and records why in one command.

**Unread messages are per account.** A message is unread to you when it comes
after your own last message in the thread (or the point you acknowledged) and
someone else wrote it. `check-messages`, `ready`, `htrac guidance` and the
`discuss` gate (`--ack-thread`) count messages from persons unread to the
account running them; the TUI's blue dot counts any message unread to its
reader. An agent acknowledges a thread only by replying, so viewing an item
does not clear its reply debt; a person also acknowledges by `htrac show` or
the TUI's Mark Read, stored in `read_state.json` beside the TUI preferences
(`$XDG_STATE_HOME/hypergumbo-tracker/<repo-id>/`). Read state stays on the
machine: on another clone you start from your own last message.

Use `htrac <command> --help` for all options. Use `--json` on any command for
machine-readable output.

## Usage as a person

These commands are run **from the person's account** (e.g. `yourname`). The
tracker records `by: human` (the person role's stored spelling) on each
operation, enabling the commands reserved to a person, which agents cannot
run.

```bash
htrac tui                      # Interactive terminal UI
htrac lock INV-lusab status    # Prevent agent from changing status
htrac stealth WI-nipam         # Hide item from git (person only)
htrac discuss INV-lusab --clear  # Clear discussion (person only)
```

The TUI supports three layouts (compact/standard/wide) based on terminal size.
Keybindings: `q` quit, `f` filter, `d` discuss, `m` move tier, `n` new item,
`e` edit, `l` lock/unlock, `S` screenshot. Screenshot mode supports annotation
with rectangles (`R` + drag), arrows (`A` + drag), and numbered text labels
(`L` + click).

Both users can read all items — the access control only applies to writes.

## Web interface

`htrac serve` starts a local web server for browser-based access. It needs
the `[serve]` extra (`pip install 'hypergumbo-tracker[serve]'`):

```bash
htrac serve                    # Foreground on 127.0.0.1:7380
htrac serve --status           # Check if running
htrac serve --stop             # Shut down
```

The server exposes a REST API (`/api/items`, `/api/ready`, create/update/discuss
endpoints) and a WebSocket (`/ws`) for real-time state sync. A filesystem
watcher detects CLI/TUI ops file changes and auto-broadcasts to all connected
clients.

**Auth:** WebAuthn/FIDO2 hardware key authentication (ES256, RS256) and bcrypt
password verification, with per-credential rate limiting. The config's `auth`
section is not read yet: the server runs with its built-in auth settings.

There is no web frontend yet; the server's `static_dir` hook is where one
will mount.

## Core concepts

**Items** have an ID, kind, status (todo_hard → done), priority (0–4, lower =
higher), and optional fields, tags, and discussion.

**IDs** are content-hash proquints: `INV-lusab-bired`, `WI-nipam-fotil` —
deterministic, collision-resistant, pronounceable.

**Kinds** define item shape. Built-in: `invariant` (INV) and `work_item` (WI).
Add your own under `kinds` in the config.

**Tiers** control visibility:

| Tier | Path | Git-tracked | Purpose |
|------|------|-------------|---------|
| canonical | `.agent/tracker/.ops/` | Yes | Shared with upstream |
| workspace | `.agent/tracker-workspace/.ops/` | Yes | Fork-local |
| stealth | `.agent/tracker-workspace/stealth/` | No | Local-only |

Move items between tiers: `promote`, `demote`, `stealth`, `unstealth`.

**Dependencies:** `X.isbefore = [Y]` means finish X before Y. The `ready`
command respects this.

**Auto-sync:** when 80 or more lines of ops are pending, the tracker commits,
pushes, waits for CI and merges them itself; see
[Syncing with a forge](#syncing-with-a-forge).

## Syncing with a forge

Tracker ops are committed and merged on their own, not in your feature
branches: when 80 or more lines of ops are pending (counted against
`<sync.remote>/<sync.branch>`), the mutating command that crosses the
threshold runs `htrac sync`, which commits the ops with git plumbing (the
working tree never changes branch), pushes a branch, opens a pull request,
waits for CI and merges it. `htrac sync` does the same on demand. After a
mutating command the tracker prints a reminder not to push ops yourself; in a
clone without the sync remote it prints instead that changes stay in the
clone, and no sync is attempted. Pass `--no-auto-sync` (before the
subcommand) or set `TRACKER_AUTO_SYNC_THRESHOLD=0` to keep one command from
syncing.

Forges: GitHub (`github.com` remotes) and Forgejo/Gitea (any other host, at
`https://<host>/api/v1`). The token is read from a `.env` file at the
repository root (`KEY=VALUE` lines) or from the environment, variable by
variable in this order, the first one set winning:

| Forge | Variables |
|-------|-----------|
| GitHub | the config's `sync.github_token_env`: `HG_GITHUB_TOKEN`, `GITHUB_TOKEN`, `GH_TOKEN` with the built-in defaults; `HG_GITHUB_TOKEN` alone in a config without the key |
| Forgejo / Gitea | `FORGEJO_TOKEN` |

Keep the token in `.env`, not in an `export`: `.env` is read on every run,
while an exported variable is gone after a reboot or in a new terminal. List
`.env` in `.gitignore`, and let only the accounts that sync read it. With the
GitHub CLI, where `GH_TOKEN` is listed, `gh auth token` prints the value to
put there. The tracker starts no program to find a token, and reads no
variable the list leaves out.

**A remote that is not a forge.** Some repositories test what is pushed to
them and merge it themselves: no pull requests, no API, no token. Sync takes a
remote for one when its URL is not a forge's (a path, an SSH alias) and the
remote shows the refs such a repository keeps (`refs/results/*` or
`refs/notes/ci`); a remote with neither is refused as before. There, sync
pushes the same commit on a `tracker-sync/<time>` branch and waits for the
remote's word about that commit, a commit at `refs/results/heads/<branch>`
holding `result.json` (`state`, `tip`, `detail`):

| Word | Sync |
|------|------|
| `merged` | done; the pushed branch is removed, and the line printed names the commit instead of a pull request |
| `stale` (the base moved) | builds the commit again on the new base and pushes again, up to five times. The earlier commit is removed first and never overwritten: a repository made with `git init --shared` refuses every forced push |
| `red` | fails, exit 1, with the remote's reason and where the run's log is |
| `machine-failure`, `error` | fails, exit 3: the ops were not judged; run sync again |
| any other | fails, exit 1, naming the word |
| none in `--timeout` seconds | fails, exit 2; the branch stays queued there and its ops merge when it is judged |

**CI it can wait for:** sync merges only after the commit's combined status
(the forge's commit-status API) reports success. A CI that posts commit
statuses works (Woodpecker, Forgejo Actions). GitHub Actions reports check
runs, which sync does not read: on a repository whose only CI is GitHub
Actions, or that has no CI, the wait ends after 300 seconds (`htrac sync
--timeout`) with `CI timed out`, the pull request stays open, and auto-sync
pauses for 30 minutes (`.git/TRACKER_SYNC_FAILED`).

While `.git/PR_PENDING` exists (the pull-request gate file, written by
hypergumbo's `auto-pr` while its own pull request is in flight; any tool may
write it), auto-sync waits up to 15 minutes, and `htrac sync` and
`htrac reconcile` refuse.

## Stop hook integration

Three commands for autonomous-agent stop hooks:

```bash
# Called by the stop hook (runs as the agent user)
htrac count-todos              # Number of blocking items (0 = ok to stop)
htrac hash-todos               # SHA-256 fingerprint (circuit-breaker detection)
htrac guidance                 # Generate guidance file for the agent
```

Example hook snippet:

```bash
count=$(htrac count-todos 2>/dev/null || echo 0)
if [ "$count" -gt 0 ]; then
  echo "BLOCKED: $count items remain"
  exit 1
fi
```

## Pre-commit integration

```bash
# In .githooks/pre-commit:
staged_ops=$(git diff --cached --name-only -- '*.ops')
if [ -n "$staged_ops" ]; then
  htrac validate $staged_ops --check-locks --strict || exit 1
fi
```

`htrac setup` also configures the git textconv driver so `git diff` shows
compiled item state instead of raw YAML.

## Recovering pending ops

Ops not yet synced live in untracked or modified `.ops` files, which
`git reset --hard`, `git checkout`, `git clean` and `git stash` can remove.
Every op is also written to the ops journal, outside the repository
([Per-user files](#per-user-files) gives where).

**By hand.** After any of the four commands above, run:

```bash
htrac reconcile
```

It syncs pending ops, fast-forwards, and restores whatever the journal holds
that the working tree lost, skipping each step that is not needed. In a clone
without the sync remote the first two steps say they did not run, and the
restore still runs.

**Automatically, after `git reset --hard` and `git checkout`.** Two git hooks
restore the ops right after git dropped them: `reference-transaction` and
`post-checkout`, each running `htrac git-hook <name> <git's arguments>` (the
installed `htrac` by its absolute path: never `python -m`, which would import a
`hypergumbo_tracker` module the repository holds ahead of the installed one). That
command prints nothing, always exits 0, and does nothing during a merge, pull,
rebase or fetch, on a file checkout (`git checkout -- path`), or while
`htrac sync` holds its recovery-suppression lock. No hook fires for
`git clean` or `git stash`: run `htrac reconcile` after them.

`htrac setup` writes the two hooks only when the config says so:

```yaml
setup:
  install_recovery_hooks: true
```

It then writes `.git/hooks/reference-transaction` and `.git/hooks/post-checkout`
(the directory git runs hooks from), names each file it wrote, and rewrites
them on later runs only when they changed. Each runs the Python that ran
setup (falling back to `htrac` on `PATH`), and starts with the line
`# installed by htrac setup: journal recovery`; delete the files to remove
them. Setup never touches a hook file it did not write: it leaves it as it is
and prints the line to add to it, for instance
`htrac git-hook post-checkout "$@" >/dev/null 2>&1 || true`. When
`core.hooksPath` points outside the repository's `.git` directory (a
directory in the working tree, which everyone who clones gets, or a hooks
directory shared by every repository), setup writes nothing there and prints
the lines to add instead.

Either way, setup says in a line of its own whether recovery is installed:
"Automatic recovery: installed (...)" naming the hook files, or "Automatic
recovery: not installed". A hook counts when it is in the directory git runs
hooks from (`core.hooksPath` when it is set, else `.git/hooks/`) and runs
`htrac git-hook` or `recover`, as hypergumbo's own `.githooks` do.

## Per-user files

Files kept outside the repository, per OS account. `<id>` is the first 12 hex
digits of the SHA-256 of the clone's absolute path (one set of files per
clone). With `paths.state_dir: xdg` (the built-in default), `<state>` is
`$XDG_STATE_HOME/hypergumbo-tracker` (`~/.local/state/hypergumbo-tracker` when
`XDG_STATE_HOME` is unset or relative: the XDG spec says a relative value is
ignored); with an absolute `paths.state_dir`, it is that
directory.

| File | `paths.state_dir` set | `paths.state_dir` absent |
|------|-----------------------|--------------------------|
| ops journal | `<state>/journal/<id>/` | `~/hypergumbo_lab_notebook/tracker-ops-journal/<id>/` |
| guidance (`htrac guidance`), reflection state, `work_items.md` (`htrac migrate`) | `<state>/<id>/guidance/` | `~/hypergumbo_lab_notebook/guidance_log/` |
| TUI preferences | `$XDG_STATE_HOME/hypergumbo-tracker/<id>/tui_preferences.json` | the same |
| SQLite cache | `$XDG_CACHE_HOME/hypergumbo-tracker/<fingerprint>/` (`~/.cache`) | the same |

`paths.guidance_dir` names the guidance directory outright.
`HYPERGUMBO_TRACKER_JOURNAL_ROOT` replaces the journal root (`<id>/` is still
appended) whatever the config says.

A repository with no config file runs on the built-in defaults. Upgrading
from a version without `paths.state_dir` therefore moves its journal and
guidance files from `~/hypergumbo_lab_notebook/` to `<state>/`, and its sync
target from `origin/dev` to `origin/main`; a config file without the `paths`
and `sync` keys keeps both where they were. `htrac recover` and
`htrac reconcile` read the original journal root after the configured one, so
ops journalled before the upgrade are still restored, and each restore names
the root it came from.

## Configuration

### Where the config comes from

**In-repo (the default):** `.agent/tracker/config.yaml` (git-ignored, yours
to edit) → `.agent/tracker/config.yaml.template` (tracked, shared) → the
built-in defaults. The first one found is used whole; files are not merged.
`htrac setup` warns that an in-repo config can be rewritten by any account
that can write the directory, the agent's included, and prints the commands
to move it.

**Host-protected:** when `/etc/hypergumbo-tracker/` exists, the config of a
repository is `/etc/hypergumbo-tracker/<id>_<path>/config.yaml` (`<id>` as in
[Per-user files](#per-user-files); `htrac setup` prints the exact directory
name) and the in-repo files are ignored. A repository with no config there
makes every command refuse ("Refusing to fall back to the in-repo config,
which the agent can rewrite"). Root owns the directory, so no repository
account can change the config. `htrac setup` never writes under `/etc`; it
prints the `sudo` commands.

`htrac setup configure` edits the config interactively.

### Keys

A key added in a later release keeps your existing behaviour while it is
absent from your config: the "Absent" column is what the tracker did before
the key existed. The built-in defaults, from which `htrac setup` writes
`config.yaml.template` in a new repository, carry the current value.

| Key | Meaning | Absent | Built-in default |
|-----|---------|--------|------------------|
| `kinds` | item kinds: `prefix`, `description`, `fields_schema`, `allowed_statuses`, `deprecated_statuses` | no kinds (nothing can be added) | `invariant` (INV, required `statement` and `root_cause`), `work_item` (WI) |
| `statuses` | the lifecycle states | refused: must be a non-empty list | `todo_hard`, `todo_soft`, `in_progress`, `needs_human_review` (shown as "needs a person's review"), `done`, `wont_do`, `deleted` |
| `default_status` | the status `htrac add` gives an item without `--status`; a configured status not reserved to a person. A kind whose `allowed_statuses` exclude it keeps the absent rule. | the first blocking status the kind allows | `todo_soft` |
| `stop_hook.blocking_statuses` | statuses that block an agent from stopping (`htrac count-todos`) | refused: must be non-empty | `todo_hard`, `todo_soft` |
| `stop_hook.resolved_statuses` | statuses that close an item | none | `done`, `wont_do`, `deleted` |
| `stop_hook.person_only_statuses` | statuses only a person may set (an account acting on its own behalf, not an agent). Its former name, `human_only_statuses`, is still read; a config setting both to different lists is refused | none | `deleted` |
| `stop_hook.scope` | `all`, or `workspace` (ignore canonical items; `htrac fork-setup` sets it) | `all` | `all` |
| `stop_hook.precedence_gate.enabled` | whether `htrac guidance` sends the titles of items with unread messages from a person, and a message's `[[tag]]`, to openrouter.ai to ask whether it takes precedence (also needs `OPENROUTER_API_KEY`). Only the clone's own `config.yaml` or the host-protected config can turn it on: a committed `config.yaml.template` that does is read with the gate off, and `htrac setup` and `htrac guidance` say so in one line | `false` (the one key that is off either way) | `false` |
| `stop_hook.precedence_gate.model` | the OpenRouter model asked | `mistralai/mistral-small-3.2-24b-instruct` | `mistralai/mistral-small-3.2-24b-instruct` |
| `well_known_tags` | tags offered for completion | none | none |
| `actor_resolution.agent_usernames` | fnmatch patterns: an OS account matching one is an agent | `*_agent` | `*_agent` |
| `actor_resolution.acts_for` | agent account → the person it acts for (`alice_agent: alice`); agent ops record it as `for`, and `show` reads `alice_agent for alice`. Many to one: a person may have several agent accounts, each acts for one person. Read only from the host-protected config (an account must not choose whom it speaks for); elsewhere it is ignored with a notice. Unset, agent ops read "for: not recorded" | none | none |
| `lamport_branches` | local branches whose copies of an item's ops the Lamport clock reads; the first is the one unmerged branches are measured against | `dev`, `main` | `dev`, `main` |
| `setup.check_engineering_rules` | whether `htrac setup` also asks AGENTS.md for hypergumbo's engineering rules (structural fixes, TDD, 100% coverage) | `true` | `false` |
| `setup.create_wrapper_scripts` | whether `htrac setup` installs the `scripts/tracker` and `scripts/tracker-textconv` wrapper scripts (`htrac` needs neither) | `true` | `false` |
| `setup.install_recovery_hooks` | whether `htrac setup` writes the `reference-transaction` and `post-checkout` git hooks that restore pending ops ([Recovering pending ops](#recovering-pending-ops)) | `false` | `false` |
| `signing.mode` | `off`, `warn` (sign new ops, verify every op, report failures and still apply them) or `enforce` (do not apply ops that fail); see [Signed ops](#signed-ops) for what is built | `off` | `off` |
| `signing.accepted` | the signature schemes that count; a signature of another scheme is ignored, so an op can carry two while a repository changes scheme | `[sshsig]` | `[sshsig]` |
| `paths.state_dir` | where this user's files outside the repository live: `xdg` or an absolute directory (`~` expanded) | `~/hypergumbo_lab_notebook/` paths | `xdg` |
| `paths.guidance_dir` | the guidance directory, outright | derived from `paths.state_dir` | (none: derived) |
| `sync.remote` | the git remote sync pushes to and reads the forge from | `origin` | `origin` |
| `sync.branch` | the remote branch sync's pull requests target; keep it in `lamport_branches` | `dev` | `main` |
| `sync.github_token_env` | the environment variables (also read from `.env`) a GitHub remote's token is read from, first set wins; names of letters, digits and `_` | `HG_GITHUB_TOKEN` | `HG_GITHUB_TOKEN`, `GITHUB_TOKEN`, `GH_TOKEN` |

Validation refuses a config that names an unknown status anywhere, overlaps
blocking with resolved or person-only statuses, or gives a key the wrong type;
the error names the key.

Not read by the loader: an `auth` section (the web server's planned
authentication settings) is ignored today.

## Fork workflow

```bash
# As the agent user (in your fork)
htrac fork-setup               # Sets scope to workspace-only
```

This makes `count-todos` and `hash-todos` ignore upstream canonical items so
they don't block your agent. Items you create default to workspace; the
upstream maintainer can `promote` them after merge.

## License

[Mozilla Public License 2.0](LICENSE). Other hypergumbo packages are
AGPL-3.0-or-later. See the repository root LICENSE and CONTRIBUTING.md.
