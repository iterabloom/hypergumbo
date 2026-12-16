<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ADR-0066: Tracker Ops Are Signed by the Account That Wrote Them

Status: Accepted (owner, 2026-12-13: asked for implementation)
Date: 2026-12-13
Related: [ADR-0013](0013-structured-tracker.md) (the ops log; §"Security Model", whose rejected-proposals table lists per-op signatures; this ADR reopens that row), [ADR-0019](0019-remote-access-transport.md) (`htrac serve`), [ADR-0021](0021-tracker-federation.md) (identities across machines), [ADR-0045](0045-user-config-and-backend-trust.md) (a user's settings and a backend's trust are separate stores), [audit-findings 0034](../audits/0034-tracker-by-field.md) (what `by: human | agent` names, and the owner's choice of "person"), [ADR-0067](0067-tracker-person-and-agent.md) (the person and agent roles; an agent op's `for`)
Implementation item: WI-zolif

## Context

The tracker tells a person from an agent by the OS account that runs it
(`resolve_actor()`, `os.getuid()`, ADR-0013 §"Actor Resolution"). Every op
records the result as `by` (`human` or `agent`) and `actor` (the username).
The CLI refuses changes reserved to a person to an agent account, and that refusal is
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
  types. One person can write ops as another, and one agent as another.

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

**Vocabulary** (audit-findings 0034, ADR-0067). A **person** is an account
acting on its own behalf, the one an act's responsibility rests with; an
**agent** is an account acting on a person's behalf. Both name a
relationship, not a kind of being. The op field keeps its stored spelling,
`by: human | agent`, for good (ADR-0067 decision 2): `by: human` is the
person role, and everything a reader sees says "person".

**Practice (owner, 2026-12-13).** The owner works logged in as the agent
account most of the time, because the agent harness runs there, and logs in
as their own account for `sudo` and the tracker's TUI. The acts reserved to a
person are few and are done from the person's own account. Everything else is
the agent acting for the person. Signing makes the reserved acts unforgeable;
it adds no step to the rest.

## Decision

Every op is signed by the account that writes it, with that account's own SSH
key, certified by a key root holds. An op is applied only if its signature
verifies, the certificate names its `actor` and a role, and its `by` matches
that role. Thirteen decisions follow.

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
318 bytes, and 854 bytes when it carries its certificate (decision 3). The
time with a certificate was not measured.

Ed25519 is the default key type. OpenSSH also signs with ECDSA and RSA keys;
which types a repository accepts is decision 13's policy, not a constant.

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
per-line `# <nonce>` comments do not affect it). The signatures go in a new
field, `sig`, written after the op's data on one line, so the
nonce-on-every-line rule that keeps `merge=union` safe (ADR-0013 §"Compile
Rules") applies to it like any other line. The field holds one or more
signatures separated by spaces, each written `<scheme>:<base64>`; the scheme
of this ADR is `sshsig`, whose body is the armored SSH signature without its
`BEGIN`/`END` lines. More than one signature on an op is how a repository
moves between schemes (decision 13).

What this stops:

- **Copying an op to another item:** the item ID is signed.
- **Moving an op in time:** `clock` and `at` are signed, so an op cannot be
  re-dated to sort after a later change.
- **Re-appending the same op:** it is byte-identical in its signed fields,
  including `nonce`. Ops with the same item, `nonce` and `sig` are one op, and
  `compile()` applies it once.

The same op appearing on several branches is not a replay; it is the normal
result of `merge=union`, and is the case above.

### 3. Who may sign as whom: certificates from a root-held anchor

Root holds one signing key per host, the **anchor**. Instead of listing every
account's key, root signs a short OpenSSH certificate for each account's key.
The certificate's principal is the account's role and name, `person:<account>`
or `agent:<account>`, and it has an expiry (one year unless root says
otherwise). Verifiers trust the anchor's public key and nothing else, through
one line of an OpenSSH `allowed_signers` file:

```
* namespaces="hypergumbo-tracker-op",cert-authority ssh-ed25519 AAAA... anchor@host
```

An op verifies when `ssh-keygen -Y verify -I <role>:<actor>` accepts its
signature against that file, the certificate was valid at the op's signed
`at`, the certificate is not revoked (decision 6), and the op's `by` names the
certificate's role. The role is root's statement, made when root certifies
the key: an account cannot make itself a person by editing a config. The
config's `actor_resolution.agent_usernames` is what the wizard proposes as each
account's role, and setup reports any account whose certificate disagrees with
it.

Checked on OpenSSH 9.6 (2026-12-13), each case rejected: a principal the
certificate does not name; another account's certificate; a key with no
certificate; a signature verified at a time after the certificate's expiry
or before its start (`-Overify-time`); a revoked certificate, with another
from the same anchor still accepted; `person:bob_agent` and `person:alice`
when the certificate names `agent:bob_agent`; and, with the line's first field
narrowed to a pattern list (`person:jake@B,agent:*@B`), names outside it.

Where the anchor's public line is read from, in the same order as the config
(ADR-0013 §"Host-protected config"):

1. **Host-protected:** `/etc/hypergumbo-tracker/<id>_<path>/allowed_signers`,
   owned by root.
2. **In-repo:** `.agent/tracker/allowed_signers`, used where no protected
   config exists (a single-account machine, a fresh clone). Any account that
   can write the repository can change it. That is the same degradation the
   in-repo config has, and `htrac setup` says so. On a host with both, setup
   reports where they differ.
3. **CI:** decision 7.

More persons or more agents are more certificates, with no change to any
`allowed_signers` file. The anchor's private key is root-owned, mode `0600`,
in the host-protected directory, or kept off the host and brought to it to
certify (the wizard supports both).

### 4. Each account holds its own key

The per-user setting `signing.key` (in the user's own settings, not the
repository's config, per ADR-0045) names the key or the `ssh-agent` identity to
sign with, and its certificate. The settings file is
`$XDG_CONFIG_HOME/hypergumbo-tracker/config.yaml`, the tracker's counterpart of
ADR-0045's `$XDG_CONFIG_HOME/hypergumbo/config.toml` (YAML because the package
supports Python 3.10, which reads no TOML); `signing.key` names the
certificate, and `ssh-keygen` finds the private key beside it or in
`ssh-agent`. Each account's key is readable only by that
account. The OS keeps one person's key from another, and one agent's from
another, provided agents do not share an account and have no `sudo` (setup
checks the second). The agent's key is its own, not the person's and not the
agent's git push credential.

### 5. Verification is at read, and cached

`compile()` checks each op before applying it. A cold check of every op
costs about 3.5 ms each by subprocess (hypergumbo's repository has 4,133 op
files), so verified results are cached in the per-user state directory, keyed
by the digest of the canonical payload plus the signature plus the digests of
the anchors and the revocation list in force. Changing either invalidates the
cache. Only ops not seen before are verified, which after a `git pull` is the
ops that arrived.

`htrac verify` checks every op of the repository without the cache and exits
non-zero on any failure. CI runs it (decision 7).

As built: the check is a gate that `compile_ops` takes, and every production
call names it (a test enforces this), so the checks a write makes before it
appends (locks, statuses reserved to a person) see only ops that verified.
The cache is `verified_ops` in the user's state directory for the clone,
successes only. The tracker's SQLite read cache records the gate's
fingerprint and is cleared when it changes. Ops from the edit-mode log are
not checked: that log stays in one clone, and its file's owner is what
decides who may write it; an edit-mode op written into an item's file is
checked like any other.

### 6. Revocation

Root revokes a certificate with an OpenSSH key revocation list (KRL), kept as
`.agent/tracker/revoked.krl` and in the host-protected directory, with a
signature by the anchor beside it (`revoked.krl.sig`, namespace
`hypergumbo-tracker-krl`). A verifier uses a KRL only if that signature
verifies, so a tampered copy is refused. An unsigned or replaced copy cannot
un-revoke a key where the host-protected copy is read; where only the in-repo
copy is, rolling it back to an older signed KRL is not stopped (stated under
§"Threats"). CI pins the current one (decision 7).

A revoked certificate's ops fail verification. Root's `htrac keys revoke`
lists them and prints the command a person runs to re-attest the ones to keep
in a signed manifest (decision 9's mechanism).

### 7. CI verifies against an anchor no repository write can change

CI cannot read `/etc`, and the in-repo copy is writable by any account with
repository write, so CI takes the anchor from the forge:

- **The anchor's public line** is a repository setting (on GitHub, an Actions
  variable, `HTRAC_TRACKER_ANCHORS`, one line per anchor). Where it is not set,
  CI reads the in-repo copy from the pull request's **base** branch, not from
  the pull request, and says it did; that copy was itself changeable by an
  earlier merged pull request.
- **The revocation list** is pinned by its digest in a second setting
  (`HTRAC_TRACKER_KRL_SHA256`); CI refuses a KRL with another digest. Root's
  `htrac keys revoke` prints the new value to set.
- **Two forge settings close the bypasses around the check:** the `htrac
  verify` job is a required status check for the protected branches; and the
  agent's forge token has no permission to change workflows or repository
  settings, so it cannot edit the job to skip the check or change the pinned
  anchor.

These are the owner's settings, made on the forge; the tracker cannot make or
check them. `htrac keys setup` prints them, and `htrac keys audit` lists them
as not checked.

### 8. An op that fails is not applied, and is reported

An op whose signature is missing (after the cutover, decision 9), does not
verify, whose certificate is expired at its `at` or revoked, or whose `by`
contradicts its certificate's role, is **not applied**. It is never deleted or
rewritten (ADR-0013's hardcoded limit: never delete or rewrite ops). It is
reported through the channels ADR-0013 Layer 3 names: `htrac validate` output,
the TUI's error indicator, and a derived `rejected_ops` field on the compiled
item, with the reason. The stop hook counts an item with rejected ops as
needing a person. Silent dropping would be the failure ADR-0013 was written to
prevent: governance tooling that gives a wrong answer quietly.

### 9. Rollout: a mode, and a signed manifest for old ops

A config key `signing.mode` takes `off`, `warn` or `enforce`.

- **Absent: `off`**, today's behaviour (the package rule: an absent key keeps
  today's behaviour). Nothing is signed or verified.
- **`warn`:** new ops are signed; every op is verified, failures are reported
  as in decision 8, and all are applied. This is the adoption mode.
- **`enforce`:** failures are not applied.

Ops written before signing carry no signature, and their `at` and `clock` are
as forgeable as any other field, so a date cutover would let a forger write an
unsigned op dated before it. Instead, adopting signing records a **manifest**:
the digests of the canonical payloads of every op in the repository at that
moment, in `.agent/tracker/manifests/`, signed by a person's key under the
namespace `hypergumbo-tracker-manifest`. Under `enforce`, an op without an
accepted signature is applied only if its digest is in a manifest signed by a
person. `htrac signing adopt`, run by a person, writes and signs the first
one. Decisions 6 and 13 use the same mechanism.

As built: a manifest is canonical JSON (`v`, `by`, `actor`, `at`, sorted
`ops` digests), whose bytes are the bytes signed, with the signature beside
it as `<name>.json.sig`. It counts when that signature verifies for
`person:<actor>` at its `at` against the anchors (the anchor line names the
op namespace only, so the verifier builds a line for the manifest
namespace). An op a manifest lists is applied whatever its signature
(which is how decision 6 keeps a revoked certificate's ops); what it lists
is the person's choice: plain `adopt` lists only ops with no signature of
an accepted scheme, so a forged signed op is never swept in, and
`adopt --digests FILE` lists exactly the ops of a file `keys revoke` wrote.
A manifest's file name carries a digest of its content, so two in the same
second do not collide.

### 10. Commands reserved to a person show what they sign

A signature proves which account signed, not that its holder read what was
signed: an agent can ask a person to run a command and the person can approve
it without reading it. Every command reserved to a person prints the change in
full (item, title, field, old value and new value) before it asks the key to
sign. A key set to require confirmation (`ssh-add -c`, or a hardware key's
touch) then gates each signature on the person. This does not protect a
misled agent, which signs what it is told to as itself; the role rules still
stop it from signing as a person.

### 11. Root sets up and maintains the keys with a wizard

The anchor, the certificates and the permissions they depend on are set up
once and then kept right as accounts and keys change. Root does this with
`htrac keys` (run through `sudo`), an interactive wizard with the subcommands
below. Each account makes its own key: root does not create private keys for
other accounts.

- **`htrac keys init`** (run by each account, not root): creates
  `~/.ssh/hypergumbo_tracker_ed25519` with mode `0600`, or adopts a key the
  account names, and prints its public key and the per-user `signing.key`
  setting it wrote.
- **`htrac keys setup`** (root): creates the anchor (or takes one brought from
  elsewhere); lists the accounts that can write the repository (owner and
  group members) with the role the config proposes for each; reads each
  account's public key from the path `keys init` uses; shows the certificates
  it will issue (principal, expiry); on confirmation issues them into the
  host-protected directory (root-owned, `0644`, directory `0755`), writes the
  anchor's `allowed_signers` line there and in the repository, and sets
  `signing.mode` in the protected config; then prints the forge settings of
  decision 7 and the next step for a person (`htrac signing adopt`,
  decision 9).
- **`htrac keys certify | renew | revoke <account>`** (root): issues a
  certificate for a new key or account, renews one before it expires (rotation
  is a new key certified and the old certificate left to expire or revoked),
  or revokes one (decision 6).
- **`htrac keys audit`** (root, or any account for a read-only report): checks
  what the guarantee rests on, each as a line of its own, and exits non-zero
  on a failure:
  - every account that can write the repository has a current certificate,
    and every certificate names such an account with the role the config
    proposes for it;
  - no certificate expires within 30 days (reported, not failed);
  - no account with the agent role has `sudo` (sudoers, and membership of
    `sudo`, `wheel` or `admin`) or shares a uid with another account;
  - each account's private key file is `0600` and its `~/.ssh` is `0700`, and
    no other account can read either; the anchor's private key, where it is on
    the host, is root's alone;
  - no other account can reach an account's `ssh-agent` socket, and agent
    forwarding is not enabled into an agent account;
  - the in-repo anchor line and KRL match the host-protected ones;
  - `signing.mode` is `enforce` (a lower mode is reported, not failed);
  - the forge settings of decision 7: listed as not checked.

Every write is shown before it is made and needs confirmation, keeps the
previous file beside the new one with a timestamp, and appends a line to a
change log in the same root-owned directory. Running it again with nothing to
change changes nothing.

**Running the tracker as root.** `htrac setup` deliberately never writes under
`/etc`; it prints `sudo` commands for the person to review. The wizard runs
the tracker's own code as root, so an install the agent can edit would hand it
root. The wizard therefore refuses to run as root unless every file of the
running package and every directory above them is owned by root and
writable by no other account (a root-owned virtualenv, or a system package).
Otherwise, and with `--print`, it prints the commands it would run instead
of running them, as setup does today.

As built (`keys.py`): the host-protected directory holds `anchor/` (0700),
`allowed_signers`, `certs/<account>.pub` and `<account>-cert.pub`,
`revoked.krl` and its signature, `revoked/<account>-<time>.digests`, and
`keys.log`. `ssh-keygen -Y sign` signs with a certificate only when `-f`
names the certificate with the private key beside it, so `keys init` links
`~/.ssh/hypergumbo_tracker_ed25519-cert.pub` to the certificate root
issues and sets `signing.key` to that link. Root reads an account's public
key as the account (`runuser -u <account> -- cat`), so a key file the
account linked to a root-only file reads nothing. A revocation revokes the
account's key, which revokes every certificate of it; rotation is
`keys init --rotate` and then `keys certify`. Root writes nothing into the
repository: the in-repo copies are printed for the person to commit. The
root-safety check covers every module the process has loaded and the
interpreter. `keys audit` reads sudo rights with `sudo -l -U` and agent
forwarding with `sshd -T -C user=...` (both root's to ask: another account
gets "unchecked"), ssh-agent sockets in `ssh-agent`'s temporary
directories and the per-user runtime directory, and does not read ACLs:
a key file another account reaches through an ACL alone is not found.

### 12. Federation: peers pin each other's anchors

ADR-0021 (Proposed) gives each peer an Ed25519 node identity for the
transport. That key and the anchor are kept **two**, explicitly: the node key
says which machine is talking and must be online; the anchor says which
accounts wrote ops and may be kept offline. When a peer is added, its anchor's
public line is exchanged, signed by its node key, and pinned with the first
field narrowed to that peer's names (`person:*@<peer>,agent:*@<peer>`), so one
peer's anchor cannot certify another peer's accounts. A write a peer queues
for another (ADR-0021's write-at-origin) carries the op signed by the account
that wrote it, so the receiving peer applies its authority rules
(ADR-0021's `from_human` / `from_agent`, which ADR-0067 renames
`from_person` / `from_agent`) to what the signature shows, not to what the
sending peer says.

### 13. Changing algorithm: schemes are named, accepted by policy, and retired by manifest

Ed25519 or SSH signatures may fail: a classical attack on the curve, a
quantum computer able to run Shor's algorithm (which breaks Ed25519, ECDSA and
RSA alike), or a flaw in the implementation. OpenSSH 9.6 offers no
post-quantum signature type (`ssh -Q sig` on the development host lists
Ed25519, ECDSA, RSA and DSA), so leaving the curve for a post-quantum scheme
means a second signing tool, not a different key. The design keeps that
switch to configuration, new keys and one manifest, with no change to the op
format and no rewriting of history:

- **Every signature names its scheme** (decision 2), and SSH signatures also
  name their key type. A new scheme is a new name and a verifier for it; the
  signing and verifying calls go through one interface in the tracker with
  `sshsig` as its first implementation.
- **Which schemes and key types count is policy**, in the protected config
  (`signing.accepted`) and, for CI, beside the anchors in the forge setting. A
  verifier ignores a signature of a scheme it does not accept, so an op can
  carry an old and a new signature during a move, and a repository can
  require both (a hybrid of a classical and a post-quantum scheme, while the
  post-quantum one is new) or either.
- **A broken scheme is retired by manifest, not by date.** Once a scheme can
  be forged, any op signed with it can be forged with any `at`, so a cutoff
  date protects nothing. Retiring it is: a person signs, with the new scheme, a
  manifest of the digests of every op accepted so far (decision 9's
  mechanism), the policy stops accepting the old scheme, and from then on an
  op with only an old-scheme signature is applied only if its digest is in
  that manifest. The manifest rests on the hash (SHA-256 for the digests;
  SSH signatures hash with SHA-512), which a quantum computer weakens far less
  than it breaks the curve.
- **The anchors and certificates move with it**: a new anchor of the new
  scheme is added beside the old in every place decisions 3 and 7 read it, the
  wizard certifies each account's new key, and the old anchor is removed once
  the manifest is signed.

What stays painful, stated: someone has to write and ship the second scheme's
signing and verifying tool, every account needs a new key, and the manifest
must be signed from a copy of the history the person trusts. If the break is
public before the manifest is signed (a sudden classical break rather than a
quantum computer that is seen coming), ops forged in the gap would be listed
in it unless the person signs from a clone made before the break: git history
older than the break is that copy.

## Threats

| Threat | Stopped by | Holds when |
|---|---|---|
| An agent writes an op claiming `by: human`, by CLI or by editing the file | No person certificate; decisions 3, 8 | mode `enforce` |
| One person writes as another | Each certificate names one account; decisions 3, 4 | persons do not share an account |
| One agent writes as another | As above, for agents | agents have separate accounts and no `sudo` |
| A genuine op copied to another item, re-dated or re-appended | The signed payload; decision 2 | always |
| Unsigned ops forged with old dates after adoption | The manifest; decision 9 | mode `enforce` |
| Ops written in another clone or a fork arrive by git | Verification at read; decision 5 | always |
| The anchor line edited to trust another key | Host-protected copy; CI's forge setting; decisions 3, 7 | the host has opted in, or CI's setting is set; else not stopped, and setup says so |
| A revoked key used again by rolling back the KRL | Host-protected copy; CI's pinned digest; decisions 6, 7 | as above |
| CI's check edited or skipped by a pull request | Required check; the agent's token cannot change workflows or settings; decision 7 | the owner has made those forge settings |
| A signature scheme broken | Policy and manifest; decision 13 | the manifest is signed from a trusted copy of history |

**Not stopped, stated:**

- **Root.** Root can read every key, holds the anchor, and edits the policy
  (owner assumption).
- **An account signing what it did not mean to.** A misled agent signs as
  itself; a person approves an op without reading it. Decision 10 narrows the
  second; nothing here addresses the first beyond the role rules.
- **The in-repo copies.** Without the host-protected config and outside CI,
  any account that writes the repository can change the anchor line or roll
  back the KRL.
- **Deletion.** Removing an op line from a file removes the op; signatures
  prove what is present, not that nothing is missing. Git history shows the
  removal (ADR-0013's reason for rejecting hash chains stands).

## Consequences

**Positive.**

- Authorship travels with the op through git, forks and sync, and is checked
  wherever the tracker reads it, CI included.
- Two accounts give the same guarantees as many: each extra person or agent is
  a certificate, with no change to what verifiers trust.
- Changing algorithm is policy, new keys and one manifest (decision 13).

**Negative.**

- Every account must have a key and keep `ssh-agent` (or an unencrypted key)
  available, and the agent's runtime must reach it.
- About 3.5 ms more per write, and a verification pass after each pull,
  bounded by the cache.
- 854 bytes more per op in the repository (the signature with its
  certificate).
- Certificates expire and must be renewed; revoking one re-judges its old ops.
- CI's guarantee depends on forge settings the tracker cannot check.

**Neutral.**

- `off` stays the default; a repository that does not opt in sees no change.
- ADR-0013's single-account case is unchanged: with one account and one key,
  the agent signs as the person, the same honest degradation ADR-0013 states.

## Open questions

1. **Revoked ops.** Whether a revoked key's ops that are not re-attested are
   rejected (the safe default) or kept with a warning, and who may re-attest
   an agent's ops.
2. **Speed.** An in-process SSHSIG verifier for Ed25519 would remove the
   subprocess cost, at the price of a crypto dependency or a hand-written
   verifier. The cost with certificates is not measured.
3. **`htrac serve`.** Web edits come from a person authenticated by the server
   (ADR-0019), but the server process runs as one account. Whether it signs
   with a server key certified to sign for the persons it authenticates, or the
   browser signs with a key of the person's (WebAuthn), is undecided.
4. **Which person an agent acts for.** Settled by ADR-0067 decision 3: the
   certificate states it and is authoritative; how OpenSSH encodes it (a
   principal form or a certificate extension) is chosen when this is built.
5. **The second scheme.** Which post-quantum signature scheme and which tool
   would be the first non-SSH implementation is not chosen; OpenSSL 3.5 and
   later implement ML-DSA (not on the development host, which has OpenSSL
   3.0.13; not tried).
