<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ADR-0066: Tracker Ops Are Signed by the Account That Wrote Them

Status: Proposed
Date: 2026-12-13
Related: [ADR-0013](0013-structured-tracker.md) (the ops log; §"Security Model", whose rejected-proposals table lists per-op signatures; this ADR reopens that row), [ADR-0019](0019-remote-access-transport.md) (`htrac serve`), [ADR-0021](0021-tracker-federation.md) (identities across machines), [ADR-0045](0045-user-config-and-backend-trust.md) (a user's settings and a backend's trust are separate stores)
Implementation item: WI-zolif

## Context

The tracker tells a human from an agent by the OS account that runs it
(`resolve_actor()`, `os.getuid()`, ADR-0013 §"Actor Resolution"). Every op
records the result as `by` (`human` or `agent`) and `actor` (the username).
The CLI refuses human-only changes to an agent account, and that refusal is
the whole of the check: `compile()` applies whatever `by` and `actor` the file
says.

So the account check holds at the moment of a CLI write and nowhere else.

- **The files are writable text.** On the two-account deployment both
  accounts write `.ops` files (setgid group directories, ADR-0013
  §"Filesystem Access"). An account that appends `by: human` with a text
  editor or `printf` is never asked who it is. The edit-mode and freeze logs
  check the file's owner uid (`Store._path_is_agent_owned`), but those stay
  local; the ops files travel through git, where the owner says nothing.
- **Ops arrive from elsewhere.** `htrac sync` merges ops branches, `git pull`
  brings other clones' ops, and a pull request from a fork can carry ops
  written anywhere. None of them passed this host's uid check.
- **Several accounts of one role look alike.** `actor` is a name the writer
  types. One human can write ops as another, and one agent as another.

ADR-0013 rejected per-op signatures on the ground that "the OS user boundary
already provides a non-spoofable actor identity", for a threat model in which
the agent is not an adversary and mistakes are recovered by VM snapshots.
Three things have changed since:

1. The tracker is a standalone package (`htrac`, tracker 0.13.0) used in
   repositories other than hypergumbo, with forks and several clones.
2. An agent that never means to forge can still be steered to: instructions
   injected through a web page, an issue body or a tool result reach the same
   shell that can write the files.
3. The owner wants the two-account setup to carry guardrails equal to
   several-account setups, with identity checked by keys rather than by trust
   in the account that wrote the file.

**Owner assumption (2026-12-13):** whoever holds root on a host is trusted,
for this version. Root owns the host-protected config (ADR-0013 §"Host-protected
config") and can read every account's files; this design does not defend
against root.

## Decision

Every op is signed by the account that writes it, with that account's own SSH
key. An op is applied only if its signature verifies against a key list that
names its `actor`, and its `by` matches the role the config assigns that actor.
Nine decisions follow.

### 1. Mechanism: SSH signatures (`ssh-keygen -Y`)

The tracker signs with `ssh-keygen -Y sign -n hypergumbo-tracker-op` and
verifies with `ssh-keygen -Y verify`. This is the mechanism git uses for SSH
commit signing (`gpg.format=ssh`). It brings no new dependency, works with
keys people already have, uses `ssh-agent` (so the tracker never reads a
private key file), and supports hardware-backed keys (`ed25519-sk`) for later.
The namespace `hypergumbo-tracker-op` stops a tracker signature from being
reused as a git commit signature or the reverse.

Measured on the development host (OpenSSH 9.6, Ed25519, 2026-12-13): signing
and verifying each take about 3.5 ms as a subprocess; an armored signature is
318 bytes.

Rejected: GPG (key management that most users do not have set up, and an
agent process that is harder to drive non-interactively); a Python crypto
library (a new dependency on the core package, and the tracker would then
handle private keys). An in-process verifier of the SSHSIG format, for speed,
remains open (§"Open questions").

### 2. What is signed

The signed payload is a canonical serialization of:

- the namespace and a payload version (`hypergumbo-tracker-op/1`);
- the item ID (the op does not contain it; it comes from the file);
- every field of the op except `sig` itself: `op`, `at`, `by`, `actor`,
  `clock`, `nonce` and the op's data.

Canonical form: JSON with sorted keys, no insignificant whitespace, UTF-8,
values as `compile()` reads them from YAML (so formatting, key order and the
per-line `# <nonce>` comments do not affect it). The signature goes in a new
field, `sig`, written after the op's data: the base64 body of the armored
signature, without its `BEGIN`/`END` lines, on one line, so the
nonce-on-every-line rule that keeps `merge=union` safe (ADR-0013 §"Compile
Rules") applies to it like any other line.

What this stops:

- **Copying an op to another item:** the item ID is signed.
- **Moving an op in time:** `clock` and `at` are signed, so an op cannot be
  re-dated to sort after a later change.
- **Re-appending the same op:** it is byte-identical in its signed fields,
  including `nonce`. Ops with the same item, `nonce` and `sig` are one op, and
  `compile()` applies it once.

The same op appearing on several branches is not a replay; it is the normal
result of `merge=union`, and is the case above.

### 3. Who may sign as whom: `allowed_signers`

Keys are listed in an OpenSSH `allowed_signers` file, one line per key, the
principal being the `actor` username:

```
alice        namespaces="hypergumbo-tracker-op" ssh-ed25519 AAAA...
alice_agent  namespaces="hypergumbo-tracker-op" ssh-ed25519 AAAA...
```

An op verifies when `ssh-keygen -Y verify -I <actor>` accepts its signature
against this file, and its `by` equals the role the config's
`actor_resolution.agent_usernames` assigns `actor`. The role is not in the key
list: it stays where it is decided today, so a key cannot make its holder a
human.

Where the file is read from, in the same order as the config (ADR-0013
§"Host-protected config"):

1. **Host-protected:** `/etc/hypergumbo-tracker/<id>_<path>/allowed_signers`,
   owned by root. Only root adds or removes keys, which the owner assumption
   makes the trust anchor.
2. **In-repo:** `.agent/tracker/allowed_signers`, used where no protected
   config exists (a single-account machine, a CI runner). Any account that can
   write the repository can add a key there. That is the same degradation
   the in-repo config has, and `htrac setup` says so. On a host with both,
   setup reports where they differ.

More humans or more agents are more lines, with no new code.

### 4. Each account holds its own key

The per-user setting `signing.key` (in the user's own settings, not the
repository's config, per ADR-0045) names the key or the `ssh-agent` identity to
sign with. Each account's key is readable only by that account. The OS keeps
one human's key from another, and one agent's from another, provided agents do
not share an account and have no `sudo` (setup checks the second). The agent's
key is its own, not the human's and not the agent's git push credential.

### 5. Verification is at read, and cached

`compile()` checks each op before applying it. A cold check of every op
costs about 3.5 ms each by subprocess (hypergumbo's repository has 4,133 op
files), so verified results are cached in the per-user state directory, keyed
by the digest of the canonical payload plus the signature plus the digest of
the `allowed_signers` file in force. Changing the key list invalidates the
cache. Only ops not seen before are verified, which after a `git pull` is the
ops that arrived.

`htrac verify` checks every op of the repository without the cache and exits
non-zero on any failure; CI runs it on ops pull requests, using the in-repo
`allowed_signers` (decision 3).

### 6. An op that fails is not applied, and is reported

An op whose signature is missing (after the cutover, decision 7), does not
verify, names an actor no key is listed for, or whose `by` contradicts its
actor's role, is **not applied**. It is never deleted or rewritten (ADR-0013's
hardcoded limit: never delete or rewrite ops). It is reported through the
channels ADR-0013 Layer 3 names: `htrac validate` output, the TUI's error
indicator, and a derived `rejected_ops` field on the compiled item, with the
reason. The stop hook counts an item with rejected ops as needing a human.
Silent dropping would be the failure ADR-0013 was written to prevent:
governance tooling that gives a wrong answer quietly.

### 7. Rollout: a mode, and a signed manifest for old ops

A config key `signing.mode` takes `off`, `warn` or `enforce`.

- **Absent: `off`**, today's behaviour (the package rule: an absent key keeps
  today's behaviour). Nothing is signed or verified.
- **`warn`:** new ops are signed; every op is verified, failures are reported
  as in decision 6, and all are applied. This is the adoption mode.
- **`enforce`:** failures are not applied.

Ops written before signing carry no signature, and their `at` and `clock` are
as forgeable as any other field, so a date cutover would let a forger write an
unsigned op dated before it. Instead, adopting signing records a **legacy
manifest**: the digests of the canonical payloads of every op in the
repository at that moment, in `.agent/tracker/legacy-ops.manifest`, signed by
a human key under the namespace `hypergumbo-tracker-legacy`. Under `enforce`,
an unsigned op is applied only if its digest is in a manifest signed by a key
the list allows for a human. `htrac signing adopt`, run by a human, writes and
signs it.

### 8. Human-authority commands show what they sign

A signature proves which account signed, not that its holder read what was
signed: an agent can ask a human to run a command and the human can approve it
without reading it. Every human-only command prints the change in full (item,
title, field, old value and new value) before it asks the key to sign. A key
set to require confirmation (`ssh-add -c`, or a hardware key's touch) then
gates each signature on the human. This does not protect a misled agent,
which signs what it is told to as itself; the role rules still stop it from
signing as a human.

### 9. Root sets up and maintains the keys with a wizard

The key list, the per-account keys and the permissions they depend on are set
up once and then kept right as accounts and keys change. Root does this with
`htrac keys` (run through `sudo`), an interactive wizard with the
subcommands below. Each account makes its own key: root does not create
private keys for other accounts.

- **`htrac keys init`** (run by each account, not root): creates
  `~/.ssh/hypergumbo_tracker_ed25519` with mode `0600`, or adopts a key the
  account names, and prints its public key and the per-user `signing.key`
  setting it wrote.
- **`htrac keys setup`** (root): lists the accounts that can write the
  repository (owner and group members) with the role the config gives each;
  reads each account's public key from the path `keys init` uses; shows the
  `allowed_signers` it will write and the difference from the current one;
  on confirmation writes it into the host-protected directory (root-owned,
  `0644`, directory `0755`) and sets `signing.mode` in the protected config;
  then prints the next step for a human (`htrac signing adopt`, decision 7).
- **`htrac keys add | rotate | revoke <account>`** (root): adds a key; rotates
  one by adding the new key and setting `valid-before` on the old (so ops it
  signed before then still verify); revokes one by removing it, listing the
  ops it signed that will now fail, and printing the command a human runs to
  re-attest the ones to keep in a signed manifest.
- **`htrac keys audit`** (root, or any account for a read-only report): checks
  what the guarantee rests on, each as a line of its own, and exits non-zero
  on a failure:
  - every account that can write the repository has exactly one listed key,
    and every listed key belongs to such an account;
  - no account with the agent role has `sudo` (sudoers, and membership of
    `sudo`, `wheel` or `admin`) or shares a uid with another account;
  - each account's private key file is `0600` and its `~/.ssh` is `0700`, and
    no other account can read either;
  - no other account can reach an account's `ssh-agent` socket, and agent
    forwarding is not enabled into an agent account;
  - the in-repo `allowed_signers` matches the host-protected one;
  - `signing.mode` is `enforce` (a lower mode is reported, not failed).

Every write is shown before it is made and needs confirmation, keeps the
previous file beside the new one with a timestamp, and appends a line to a
change log in the same root-owned directory. Running it again with nothing to
change changes nothing.

**Running the tracker as root.** `htrac setup` deliberately never writes under
`/etc`; it prints `sudo` commands for the human to review. The wizard runs
the tracker's own code as root, so an install the agent can edit would hand it
root. The wizard therefore refuses to run as root unless every file of the
running package and every directory above them is owned by root and
writable by no other account (a root-owned virtualenv, or a system package).
Otherwise, and with `--print`, it prints the commands it would run instead
of running them, as setup does today.

## Threats

| Threat | Stopped by | Holds when |
|---|---|---|
| An agent writes an op claiming `by: human`, by CLI or by editing the file | No human key; decisions 3, 6 | the key list is host-protected; mode `enforce` |
| One human writes as another | Each key names one actor; decisions 3, 4 | humans do not share an account |
| One agent writes as another | As above, for agents | agents have separate accounts and no `sudo` |
| A genuine op copied to another item, re-dated or re-appended | The signed payload; decision 2 | always |
| Unsigned ops forged with old dates after adoption | The legacy manifest; decision 7 | mode `enforce` |
| Ops written in another clone or a fork arrive by git | Verification at read; decision 5 | always |
| Key list edited to add an agent key | Host-protected `allowed_signers`; decision 3 | the host has opted in; else not stopped, and setup says so |

**Not stopped, stated:**

- **Root.** Root can read every key and edit the key list (owner assumption).
- **An account signing what it did not mean to.** A misled agent signs as
  itself; a human approves an op without reading it. Decision 8 narrows the
  second; nothing here addresses the first beyond the role rules.
- **The in-repo key list.** Without the host-protected config, any account
  that writes the repository can add a key.
- **Deletion.** Removing an op line from a file removes the op; signatures
  prove what is present, not that nothing is missing. Git history shows the
  removal (ADR-0013's reason for rejecting hash chains stands).

## Consequences

**Positive.**

- Authorship travels with the op through git, forks and sync, and is checked
  wherever the tracker reads it.
- Two accounts give the same guarantees as many: each extra human or agent is
  a key line.
- The key list sits beside the config in `/etc`, under the protection the
  config already has.

**Negative.**

- Every account must have a key and keep `ssh-agent` (or an unencrypted key)
  available, and the agent's runtime must reach it.
- About 3.5 ms more per write, and a verification pass after each pull,
  bounded by the cache.
- 318 bytes more per op in the repository.
- Revoking a key re-judges its old ops (§"Open questions").

**Neutral.**

- `off` stays the default; a repository that does not opt in sees no change.
- ADR-0013's single-account case is unchanged: with one account and one key,
  the agent signs as the human, the same honest degradation ADR-0013 states.

## Open questions

1. **Revocation and rotation.** Decision 9 gives the mechanics. Rotation
   verifies an op against `valid-before` at the op's signed `at`, which holds
   only while the old key is not compromised. Undecided: whether a revoked
   key's ops that are not re-attested are rejected (the safe default) or kept
   with a warning, and who may re-attest an agent's ops.
2. **Speed.** An in-process SSHSIG verifier for Ed25519 would remove the
   subprocess cost, at the price of a crypto dependency or a hand-written
   verifier.
3. **`htrac serve`.** Web edits come from a human authenticated by the server
   (ADR-0019), but the server process runs as one account. Whether it signs
   with a server key allowed to sign for the humans it authenticates, or the
   browser signs with a key of the human's (WebAuthn), is undecided.
4. **CI's key list.** CI verifies against the in-repo copy, which any account
   with repository write can change. Anchoring it (a copy signed by a key only
   the host-protected list names) would let CI verify without trusting the
   repository.
5. **Federation (ADR-0021).** Its Ed25519 node identities and these per-account
   keys should be one scheme or explicitly two.
