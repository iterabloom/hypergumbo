<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# hypergumbo-social

Share hypergumbo catalogue overlays (framework patterns, I/O primitives, taint
rows, function summaries, library signatures) with other hypergumbo users
without revealing who you are or what code you run.

This is an **optional** package. `hypergumbo-core` does not depend on it,
import it or name it; installing it adds the `hypergumbo social` command
through an entry point. Many authoritarian regimes ban software that talks to
the onion router, and keeping this package separate keeps hypergumbo itself
usable there.

**Status: pre-alpha.** Nothing here has been run against the real onion router network.

## How it works

- **Identity.** `hypergumbo social init` makes one ed25519 signing key. Its
  public key (64 hex characters) is your whole identity; there is no account.
  It writes two files, side by side: `identity.private.key`, which is the key
  itself and is never shared, pasted or sent, and `identity.public.key`, a
  copy of the public key for you to give out (no command reads it back). Both
  are one line of 64 hex characters, so the names are how you tell them
  apart. A folder that still holds a key under the old name `identity.key` is
  refused with the `mv` command to run: hypergumbo never moves a key file.
- **The project's key is offered, never followed for you.** The first
  `hypergumbo social pull` that finds your follow list empty names the
  hypergumbo project's key and asks once whether to follow it. Enter means no.
  Your answer is remembered either way, and a yes is one ordinary line of the
  follow list (`social following` shows it, `social unfollow` removes it). It
  is asked only at a terminal, never of a script or an agent's shell.
- **Persons and agents** (the tracker's roles, ADR-0067). A person key is
  where responsibility for what it signs comes to rest. An agent key acts for
  a person (or for another agent acting for one): make it with
  `social init --agent`, have the person run `social delegate AGENT_KEY`
  (default one year), and give the agent the file to
  `social accept-delegation`. Every record an agent signs carries that chain
  of delegations, so anyone can see whom it is for, and following a person
  trusts what their agents sign. An agent with no valid delegation cannot
  publish, and readers and relays refuse a record whose chain is broken or
  expired.
- **Publishing.** `hypergumbo social publish overlay.yaml --family frameworks --applies-to package:pypi:django:>=4`
  checks the overlay with that family's own loader, runs gitleaks over the
  text that would be signed, shows you that exact text and the statement you
  sign with it, asks before going on, signs it, and sends it **over the onion router** to
  every relay in your relay list. A gitleaks finding refuses, naming the rule
  and the line; so does a missing gitleaks (`hypergumbo install-gitleaks`),
  unless you pass `--without-secret-scan`.
- **Assertions and evidence** (ADR-0069). A published overlay is an
  *assertion*: its rows plus where they hold (`--applies-to`, repeatable:
  `package:ECOSYSTEM:NAME[:VERSIONS]`, `runtime:LANGUAGE[:VERSIONS]`,
  `receiver:LANGUAGE:TYPE`, `convention:LANGUAGE` or `fingerprint:SHA256`).
  Its hash covers both, so the same rows stated for two domains are two
  assertions. An *evidence* record reports one experiment about one
  assertion: what was run, the counts seen, how they were judged, and the
  signer's reading of that one run. Counts are rounded into buckets before
  signing unless the record names a repository or uses made-up code. Evidence
  is shown next to the assertion it is about; nothing counts, sums or ranks it.
- **What the signature covers.** Besides the overlay, the envelope records
  the signer's role and, for an agent, its delegations, the signature
  algorithm (`ed25519`), the catalogue states it builds on (`parents`: by
  default the hash of the family's catalogue as your hypergumbo-core ships
  it, or `--parent` with another assertion's hash), and the hash of the
  publisher statement in `attestation.py`, which offers the record as part of a
  database under the Open Database License 1.0 (ODbL-1.0) and its contents
  under the Database Contents License 1.0 (DbCL-1.0), the terms of
  hypergumbo's shipped catalogue data ([LICENSING.md](../../LICENSING.md)).
  Relays accept no other license.
- **Relays.** A relay is a small program anyone can run
  (`hypergumbo-social-relay`) behind an onion service. It checks each
  envelope, keeps it in a git repository, commits in batches (hourly by
  default) and pushes the repository to an ordinary git host: its mirror.
- **Reading.** `hypergumbo social pull` clones or fetches **every** listed
  relay's mirror whole, over ordinary HTTPS, merges them by content hash, keeps
  only assertions from authors you follow, and installs them into your
  catalogue home as `community`-tier files. Under each installed assertion it
  lists the evidence records about it, one line each. Every valid record it
  read is also kept in `$XDG_CACHE_HOME/hypergumbo/social/store/`.
- **Retractions.** A retraction withdraws records that its own key signed,
  and nobody else's. `pull` reads retractions from every mirror and Git source
  and keeps them in the store. A withdrawn assertion is not installed,
  whatever you follow, adopt or admit by policy, and its installed file is
  removed, even if you vouched for it, unless you locked it. Withdrawn
  evidence is neither counted nor shown. A retraction is final: signing the
  same rows again does not undo it. There is no command to publish one yet.
- **What a key did is shown, never scored.** When `pull` installs new work,
  and under each suggestion of `suggest`, it lists the other assertions the
  same person's keys withdrew and those that evidence from one of your
  evidence keys contradicted. One line each. Nothing counts or ranks them.
- **Git sources.** `pull` also reads ordinary Git repositories that hold signed
  records, with no relay and no onion address involved. See
  [Git sources](#git-sources) below.

## Network behaviour: everything this package sends, and to where

Nothing happens at install or import time: no network, no onion router, no key
generation, no files written. Every action below happens only when you run the
command named.

| Command | Sends | To | Over |
|---|---|---|---|
| `social publish --via-onion` | One signed envelope: the overlay file **you named**, your public key, the family name, the UTC day it was signed (no time of day), the license id, your role (and, for an agent key, the delegations to its person), the parent hashes, where it applies (`--applies-to`), the attestation hash and a signature | Each relay in your relay list (`social relays list`) | The onion router, through your local onion router daemon's SOCKS port (SOCKS5 with the host name resolved by the onion router) |
| `social evidence dead-code REPO ... --via-onion` | One signed evidence record, shown to you in full before you confirm. About REPO it carries: at `minimal` nothing; at `quantitative` and `contextual` the candidate counts rounded into buckets; at `sanitized` and `full` the exact counts; from `contextual` up, which of the assertion's own conditions REPO meets; at `full` the repository URL and commit you gave | Each relay in your list | The onion router |
| `social pull` | A git clone or fetch request (nothing about you or whom you follow: the whole mirror is fetched) | Each mirror URL in your relay list and each Git source you listed (`social sources list`) | HTTPS (or `file://` for local tests) |
| `social publish --to-dir`, `social pull --from-dir` | Nothing | A local directory | No network |
| `social evidence dead-code ... --to-dir`, `social dead-code` | Nothing | A local directory, or nowhere | No network |
| `social init`, `whoami`, `follow`, `unfollow`, `following`, `refuse`, `unrefuse`, `refused`, `relays ...`, `sources ...` | Nothing | — | No network |

What is **never** sent: any file name, path, symbol name or source text from a
repository you analyse, any survey, sketch or behavior map, your follow list,
your relay list, your list of Git sources, your private key, any file other
than the one overlay you named, and your IP address to a relay (publishing only
goes over the onion router). The one thing derived from a repository you analyse that can be
sent is what an evidence record carries, listed in the table above, and only
when you run `social evidence dead-code` and confirm the record it shows you.
Reading does not go over the onion router: the host of a mirror or Git source sees your IP
address, as with any `git clone`.

No relay address, mirror URL or Git source ships in this package: there is no
default list of either. Relays come only from your own `social relays add`, and
Git sources only from your own `social sources add`. A shipped relay list
would be hard-coded onion addresses, and would make its author an authority in
a network meant to have none. The PyPI release is never used to host overlays.

## Trust: what an installed overlay can and cannot do

Every file `pull` writes carries `provenance: community`, whatever the
publisher wrote. hypergumbo reads a catalogue file's trust tier from that line:
community rows can **add** a detection but never count as examined, and they
never displace a built-in row. A file with no provenance line counts as
vouched for by you, so `pull` never writes one.

**Vouching for a pulled file.** `hypergumbo social vouch` lists the files `pull`
installed, the ones that apply to the current repository first. Pick one, or
name it by its id: `hypergumbo social vouch <id>`. It shows the file's rows and
asks once; a yes makes them count as your own.

- `--rows` lets you pick rows; the rest of the file stays community.
- `hypergumbo social unvouch <id>` undoes it. `hypergumbo social vouched` lists
  what you vouched for.
- If the author withdraws a file, `pull` removes it even if you vouched for it,
  and tells you. `--lock` keeps it; every later `pull` then reminds you that its
  author withdrew it.
- A vouched file for a framework hypergumbo already knows adds to that
  framework's definition. It does not replace it.
- Until you vouch for a file, a type name that only that file gives is shown as
  a token such as `community_type_3f9a1c2e7b`, in every command and in node ids.
  Vouching brings the name back.

Installed files are named `00-social--<author8>--<assertion8>.yaml` inside the
family's existing `<family>.d/` directory. Every loader reads every file in
its channel: a file says what it is for by its `id:` (frameworks) or its
`language:` (dataflow patterns, library signatures), which `publish` therefore
requires. Because each pulled file declares `provenance: community`, it only
adds: a pulled framework file adds patterns to the definition and never
replaces it, and a pulled row never displaces a shipped row or your own.
A shared frameworks row's `extract` may give `path` and `method` only; a
method may be stated as `literal:GET` (any HTTP verb), and no other literal
text is accepted.
`unfollow` removes the files of an author you no longer follow, at once.

**Refusing a key is stronger than not following it.** `social refuse <pubkey>`
puts a key on your refused list (`refused.toml`, yours alone, never
published). From then on nothing that key signed installs, whether you
follow it, your policy admits it or you adopted it earlier; its evidence
records neither admit nor veto anything and are not shown; and what it had
installed is removed at once. Refusing a person's key refuses what
their agents sign. The same rows signed by a key you do not refuse are
unaffected. `refuse` on a followed key unfollows it; `follow` on a refused
key is an error until you `unrefuse` it.

**A pulled frameworks file only acts on frameworks hypergumbo detects in the
repository you analyse**, which means declared in a manifest *and* imported by
the code (a framework that is declared but never imported is treated as dev- or
test-only and dropped before any framework rows run). A file for a framework id
hypergumbo does not ship, such as an in-house framework, takes effect when you
run with `--frameworks <id>`, or by itself when it names its package and the
repository declares and imports that package; it then labels only names the
code takes from that package. For the same reason, `social evidence dead-code` on a
repository that declares the framework but never imports it shows 0 removed:
that is an honest result, not a failed run.

## Commands

```
hypergumbo social init                      # make your identity
hypergumbo social whoami                    # print your public key
hypergumbo social follow (<pubkey> [--label NAME] | --project)
hypergumbo social unfollow (<pubkey> | --project)   # also removes what the key installed
hypergumbo social following
hypergumbo social refuse <pubkey> [--label WHY]
hypergumbo social unrefuse <pubkey>
hypergumbo social refused
hypergumbo social relays add <56-char>.onion [--mirror https://...]
hypergumbo social relays remove <address>
hypergumbo social relays list
hypergumbo social sources add https://... [--label TEXT]
hypergumbo social sources remove <url>
hypergumbo social sources list
hypergumbo social init --agent              # an agent key, for a person to delegate to
hypergumbo social delegate AGENT_KEY [--days N] [--out FILE]
hypergumbo social accept-delegation FILE
hypergumbo social publish FILE --family F --applies-to CONDITION [...] [--parent SHA256 ...] (--to-dir DIR | --via-onion) [--yes] [--socks HOST:PORT] [--without-secret-scan]
hypergumbo social pull (--from-dir DIR | --from-git) [--scheduled]
hypergumbo social schedule [on|off]         # allow or stop scheduled pulls; prints the timer lines
hypergumbo social evidence dead-code REPO --assertion HASH --disclosure LEVEL [--seeds VIEW] (--to-dir DIR | --via-onion) [...]
hypergumbo social dead-code REPO [--seeds VIEW] [--format json]  # what your community files change
hypergumbo social suggest [REPO]           # stored assertions that apply here, with evidence
hypergumbo social adopt HASH [--repo REPO] # install one, whoever signed it
hypergumbo social unadopt HASH
hypergumbo social policy                    # the install policy in effect
hypergumbo social vouch [ID] [--rows] [--lock] [--repo REPO]  # make a pulled file's rows your own
hypergumbo social unvouch ID                # make it community again
hypergumbo social vouched                   # the files pull installed, and which you vouched for
```

### What gets installed: follows, adoptions and your policy

`pull` installs three kinds of assertion, all as `community` files:

1. those signed by a key you follow (the default, and the only kind unless you
   do more);
2. those you adopted with `social adopt` (listed in
   `$XDG_CONFIG_HOME/hypergumbo/social/adopted.toml`, with what the match
   rested on);
3. those your policy admits on evidence
   (`$XDG_CONFIG_HOME/hypergumbo/social/policy.toml`, which no command writes):

```toml
evidence_keys = ["follows"]   # whose evidence counts: "follows" or 64-hex keys

[[rule]]                      # every setting below is optional; these are the defaults
min_disclosure = "contextual"
conclusions = ["supports"]
removed_at_least = 1
max_true_findings_lost = 0
other_author = true           # the record's signer is not the assertion's
veto_true_findings_lost = true
# max_added = 0               # no limit unless set
```

A rule tests one evidence record. An assertion is admitted when one record
about it, signed by an evidence key, passes a rule, unless the veto applies:
any record from those keys that lost a true finding. Nothing counts, sums or
ranks records. Rounded counts are read cautiously: `removed 3-5` does not pass
`removed_at_least = 4`.

`suggest` reads the local store (everything you published or pulled), matches
each assertion's `applies_to` against the repository's declared dependency
names and detected languages, and lists the matches with how each was matched
and every evidence record about it. Versions are not compared yet. It installs
nothing and sends nothing.

### Evidence from one command

`social evidence dead-code REPO --assertion HASH --disclosure LEVEL` runs
`hypergumbo dead-code-maybe` on REPO twice, without and then with the
assertion installed (each run in a temporary copy of your catalogue home; your
own is not written), and lists the candidates the assertion removed and
added. It then asks how many removed candidates were really dead, how many you
looked at one by one, how you judged them and your reading of the run (or take
`--true-findings-lost`, `--reviewed`, `--adjudication`, `--detail` and
`--conclusion`), and shows the exact record before signing. The assertion must
be in your local store: anything you published or pulled is.

Disclosure levels, from least to most said:

| Level | Counts | Also carries |
|---|---|---|
| `minimal` | none | nothing else |
| `quantitative` | rounded into buckets (0, 1-2, 3-5, 6-10, 11-20, ...) | nothing else |
| `contextual` | rounded | hypergumbo version, catalogue state, the command, which of the assertion's own conditions held, and how many catalogue files of each family and tier the run read |
| `sanitized` | exact | as contextual, but each catalogue file named, plus a made-up reproduction (`--reproduction FILE`) |
| `full` | exact | as sanitized without the reproduction, plus the repository's URL and commit (`--repository-url`, `--commit`), asked for separately before signing (`--confirm-full` answers in advance) |

The catalogue files are the ones in your analysis channels (`frameworks.d`,
`dataflow_patterns.d`, `library_signatures.d`) the run read besides the
assertion itself. A named file is the hash of the assertion it is, when it is
exactly what `pull` installed, and otherwise the sha256 of its bytes; no level
carries a file's name or path. Only counts go out at `contextual`, because the
named list says whom you follow and a hash of one of your own files is the
same under every key you sign with.

`--limitations` is the one free-text field; the preview warns about anything in
it shaped like an email address, a URL, an absolute path or a home directory.

### Rerunning dead-code without community files

`social dead-code REPO` runs `hypergumbo dead-code-maybe` twice, on two
temporary copies of your catalogue home: once without every file that declares
`provenance: community` (everything `pull` installed that you have not vouched
for), and once as it is. It names the files it left out and lists the
candidates they hide and the ones they add. It publishes nothing and writes
nothing in your home. A pulled file whose provenance line you deleted is yours
and stays in both runs. Core's `dead-code-maybe` already lists
`community_frameworks_together` in one run, for framework rows that match a
definition; this second run also covers `usage:` rows and community files in
the other analysis channels. Shipped community rows load in both runs.

### Scheduled pulls

Off unless you say yes. hypergumbo installs no timer: `social schedule` prints
the cron line, or the two systemd files, for you to add yourself. A scheduled
pull prints nothing unless new work arrives from a key that has withdrawn or
contradicted work on record. If one fails, the next `hypergumbo social` command
you run at a terminal says so once, with the date and the reason. After a pull
added shared files, your next analysis prints one line saying how many: the same
command on the same code can then report more than it did the day before. When
your copy of a source passes 200 MB, `pull` says so.

## Git sources

A Git source is an ordinary Git repository that holds signed records, for
example one that a project keeps on a forge and that people add to by pull
request. The records sit at the same paths as in a relay's mirror, from the top
of the repository: `feeds/<author>/<assertion hash>.json` and
`evidence/<assertion hash>/<record hash>.json`. Other files are ignored.

**List one and pull from it.** You need no relay for this:

```
hypergumbo social sources add https://example.org/project/overlays.git --label "project X"
hypergumbo social follow <pubkey>
hypergumbo social pull --from-git
```

The URL must be `https://` (or `file://` for a repository on your own
machine). `pull --from-git` reads every relay mirror and every Git source you
listed, and goes ahead with those that answered. It reads the branch the
repository's `HEAD` names.

**Listing a source trusts nobody.** Its records are checked exactly as those
from a relay's mirror are (signature, path, size), and only what your follows,
your adoptions and your policy admit is installed. That the project merged a
record does not count as a reason. If a source's history is rewritten, `pull`
refuses it and says which cached copy to delete if you accept the new history.

**Contribute to one.** hypergumbo never pushes to a Git source. Write the signed
record into your own checkout of the repository, then follow the project's own
review process:

```
hypergumbo social publish overlay.yaml --family frameworks \
    --applies-to "package:pypi:django:>=4" --to-dir path/to/checkout
cd path/to/checkout
git add feeds                              # evidence, for an evidence record
git commit
```

`--to-dir` needs no relay and sends nothing. Everything else is as for
`--via-onion`: the overlay is checked, scanned with gitleaks, shown to you with
the statement you sign, and written only if you agree.
`social evidence dead-code ... --to-dir path/to/checkout` does the same for an
evidence record.

Contributing this way is **not anonymous**: your commit carries your Git name
and email address, and a pull request your account on the forge, next to your
public key. That links the key to you everywhere else it is used. Use a separate
key, or `--via-onion`, if that matters to you.

## Running a relay

```
hypergumbo-social-relay --repo /srv/hg-relay --port 8080 --mirror-remote origin
```

1. Install the onion router from your system's packages and add an onion
   service that forwards port 80 to the relay's local port (`HiddenServiceDir` /
   `HiddenServicePort 80 127.0.0.1:8080` in its configuration file). Bind the
   relay to `127.0.0.1` only (the default).
2. **Back up the onion service's key directory** (`HiddenServiceDir`). It is
   your relay's address; losing it means every client has to re-add you.
3. Create the git repository and set its mirror remote
   (`git -C /srv/hg-relay remote add origin https://...`) to a git host you
   choose. Publish the onion address and the mirror URL wherever you like;
   nothing in this package names any operator.
4. The relay accepts `POST /envelope`, checks the signature and a 64 KiB size
   cap. For an assertion it checks a per-author cap (20 a day by default),
   that the family is shareable and that the payload parses, and stores it at
   `feeds/<author>/<assertion hash>.json`. For an evidence record it checks an
   8 KiB size cap and its own caps (50 a day per author, 5 a day per author
   about any one assertion), and stores it at
   `evidence/<assertion hash>/<record hash>.json`. A retraction (8 KiB
   cap) is stored at `retractions/<author>/<record hash>.json` and counts
   against its author's daily cap for assertions. It commits and pushes once per batch
   interval, never once per upload, so commit times do not reveal upload
   times. It never records a client address.

Consider running an onion router relay too: a hypergumbo relay uses the onion router's network, and
volunteer relays are what keep it running.

## Testing against a private onion router network

`scripts/chutney-roundtrip.sh` in this package runs two relays as onion
services in a chutney network on localhost and publishes through it. It needs
the onion router (install it from your system's packages) and a clone of
`https://github.com/torproject/chutney` pinned to the commit named in the
script. Never `pip install chutney`: that name on PyPI is an unrelated project.
