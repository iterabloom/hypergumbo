<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Changelog — hypergumbo-social

What the `hypergumbo-social` package does, kept apart from the main tool's changelog until the package is released. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

No release of this package exists: nothing is published, and installing it means installing from source. It has its own version (0.1.0) and is in no release list of the main tool.

## [Unreleased]

### Added

- **Three invariants are proved in Lean** (`formal/`): a rounded count never hides a lost true finding, a refused key changes nothing a reader sees, and a community row never makes a verdict cleaner. A test holds the model's key lists equal to the allowlist, and its files equal to the ones Lean checked.
- **Share catalogue overlays without an account.** `social init` makes an ed25519 key, for a person or an agent. `publish` signs an overlay's data, never its comments, and sends it to relays over your own onion router (`--via-onion`) or writes it to a folder. `pull` installs overlays from keys you follow, read from relays' git mirrors, plain Git repositories (`social sources`) or a folder, at the `community` tier. The package ships the relay, `hypergumbo-social-relay`. Core never imports it, ships no relay address and makes no network call.
- **Assertions and evidence (ADR-0069).** A published overlay states where it holds (`--applies-to`). An evidence record reports one experiment about one assertion, with counts rounded unless it names a repository, and names by hash the catalogue files its run read. `social evidence dead-code REPO --assertion HASH` makes one. Every record is scanned with gitleaks before it is signed (`--without-secret-scan` skips it).
- **Choosing what installs.** An optional `policy.toml` admits assertions on evidence from keys you choose, `social suggest` lists stored assertions that apply to a repository, `social adopt` installs one, and `social refuse KEY` shuts a key out whatever else says to.
- **`social vouch`** shows a pulled file's rows and, on a yes at a terminal, makes them count as your own. `--rows` picks rows, `--lock` keeps the file if its author withdraws it, `unvouch` and `vouched` undo and list.
- **Retractions.** An author can withdraw a record. `pull` then removes it, from a reader who vouched for it too, unless the reader locked it, and says so at every pull. `pull` and `suggest` list a key's withdrawn or contradicted assertions beside its new work.
- `social unfollow`, `refuse` and `unadopt` remove the files they stop admitting at once.
- `social dead-code REPO` shows what your community files change: the candidates they hide and add.
- `social pull --scheduled` for a timer: off until allowed, quiet unless a contradicted key brings new work. `social schedule` prints the timer lines, and a failed fetch is reported once, by the next command run at a terminal.
- `pull` offers once, at a terminal, to follow the project's key, and can offer its records repository (off until records are published there). `follow --project` asks again and `unfollow --project` undoes a yes.
- `pull` says in one line when a source's local copy passes 200 MB.
- Shared files holding free text are refused: each family has a field allowlist.
- The key file is `identity.private.key`, with `identity.public.key` beside it.
- Envelopes sign the UTC day (`created_day`), not the second, and the relay commits whatever git shows uncommitted, so a failed commit or a restart loses nothing.
- `pull` and the relay start `git` by its resolved path and read no Git attributes file of the home folder. The dead-code commands run no module of the directory they are typed in.
- The README covers key files, retractions, the project-key offer, a key's record, and what goes over the network and when.
- It needs hypergumbo-core 12.0.0 or later.
