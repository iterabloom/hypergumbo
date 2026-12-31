<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Changelog

All notable changes to hypergumbo are documented in this file. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

- Released **tool** is at: v12.0.0
- Released **schema** is at: v0.30.1

This changelog tracks the **tool version** (package releases). The **schema version** is tracked separately in `schema.py` as `SCHEMA_VERSION`. The schema version changes when `docs/schema.json` has significant updates: breaking changes to the behavior map output format (minor bump) or additions like new type definitions for YAML validation (patch bump).

> **Looking for the reader-friendly summary?** See **[docs/RELEASE-NOTES-12.X.md](docs/RELEASE-NOTES-12.X.md)** for the audience-organized release notes of the current line — each opens with a TL;DR naming the breaking changes. Earlier lines: [11.x](docs/RELEASE-NOTES-11.X.md), [10.x](docs/RELEASE-NOTES-10.X.md), [9.x](docs/RELEASE-NOTES-9.X.md), [8.x](docs/RELEASE-NOTES-8.X.md), [7.x](docs/RELEASE-NOTES-7.X.md), [6.x](docs/RELEASE-NOTES-6.X.md), [5.x](docs/RELEASE-NOTES-5.X.md). This file is the **implementer log**: structured, mechanism-level entries per release.

## [Unreleased]

### Added

#### Findings and catalogues

- **`Intl` is read, and constructing one of its formatters is a finding.** `new Intl.DateTimeFormat()`, `new Intl.Collator()` and the other seven locale services take the host's locale (and `DateTimeFormat` its time zone): each construction is a `host_info_read`, as is `Intl.DateTimeFormat()` called without `new`. A construction written through a global (`new Intl.X()`, `new window.WebSocket(url)`) is now an edge at all; it used to be none.
- **51 more JavaScript names are read in full**: `Intl`'s types, `DisposableStack` and the library's helper interfaces, and 19 DOM types (`URL`, `URLSearchParams`, `AbortController`, `Event`, `Storage`, `TextDecoder`, ...). A call on one no longer withholds `verify-claims`' all-clear, and a call on a value typed `Storage` is the storage read or write it is on `localStorage`. The DOM tree, `fetch`'s response types, workers, streams and `WebAssembly` stay withheld, each with its reason in `docs/surveys/javascript-builtin-and-dom-type-io-verdicts.md`.
- **Rust's own types are read in full**: `Option`, `Result`, `Vec`, `String`, the primitives (`str`, slices, integers, floats, ...) and 26 prelude traits (`Iterator`, `Clone`, `From`, `AsRef`, `Default`, ...). With rust-analyzer on, a call on one no longer withholds `verify-claims`' all-clear: on ripgrep 1,544 of 1,872 such calls name an examined module, up from 7. `Box` is withheld. Verdicts: `docs/surveys/rust-stdlib-module-io-enumeration.md`.

### Fixed

- **A Rust method call is no longer filed under a module.** `let s = fs::read_to_string(p)?; s.trim()` stated `std::fs` as the owner of `trim`, and `w.write(b)` beside `use std::fs::write` was reported as a file write. A local bound to a module's function now has no type and says which call it came from: the function's declared return type then types it, and a value a library's call returned is no longer bound to the repository's one method of that name. An import binds a bare call only. On ripgrep 20 method calls were filed under a module and none is; 5 calls gain their target and 9 wrong ones lose theirs.
- **A Go method call on a type of a package the file does not import reaches the method.** `c := wrap.Make(); c.Do()`, where `Make` returns a type of a third package, was left unresolved though the type was known. On lazygit 167 such calls gain their target and none loses one.
- **With rust-analyzer on, a generic method name on a value the syntax analyzer cannot type is named too.** `let mut out = io::stdout(); out.flush()` was no edge at all, with the backend on or off, so the one configuration that knows `out` is a `Stdout` could not say what `flush` runs. On ripgrep the backend names 2,902 Rust calls, up from 1,866, among them `Command::output`, `Command::spawn` and `Read::read`. With no backend nothing changes.

### Development tools and CI

- **A test's result no longer depends on whether its run was told it has no network.** The test session removes `HG_CI_NETWORK` before anything is collected, and a test about the setting sets it for itself; 46 tests failed in a run with the setting and passed without it. Every workflow step that starts pytest now sets it first, so the server's runs check this too.
- **`auto-pr` no longer waits on a remote that does not answer.** Each fetch it makes to look at the remote ends after `HG_GIT_NET_TIMEOUT` seconds (30 unless set) and is not tried when `HG_CI_NETWORK=none`; the queue commands fetch each base branch once, not once per entry. When a base was not fetched, `prune` keeps every entry it could not check, and `list` and `status` say their view may be out of date. `scheduled-gate` skips its fetch on the same setting.
- **No test's `git` reaches the network.** The test session allows git local paths only, so a script under test that fetches from a real-looking `origin` fails at once instead of connecting. With the internet cut, nine such tests waited on the connection and two ran past their time limit.
- `prepare-release --resume` no longer ends with an error after its work is done: the closing summary read a name only a skipped step set.
- **The merge and release scripts talk to GitHub alone.** `auto-pr`, `merge-pr`, `ci-debug`, `list-my-prs`, `contribute` and `prepare-release` refuse an `origin` that is not a github.com repository before any request or push; a remote they did not recognise used to be addressed as a Codeberg repository, with the token. `HG_GITHUB_TOKEN` is the only credential read (`FORGEJO_TOKEN` and `FORGEJO_USER` no longer are), and the Forgejo and AGit code paths are removed.
- **Scripts for a self-hosted git remote that tests before it merges** (`scripts/homelab/`; installed nowhere by this change). A push guard says who may write which ref, a second hook queues each pushed branch, and one worker runs the per-PR pipeline on it with `woodpecker exec` and fast-forwards `dev` only on a green, leaving a note of what was tested. A change to an owner-approved path waits for the owner's approval ref, which also covers the same change after a rebase over commits to other files, and is used once. `scripts/homelab/hg-approve <branch>` shows the owner the diff of the files that need approval, asks, and pushes that ref.
- **A runner for that remote** (`scripts/homelab/runner`; installed nowhere by this change). A machine with one polls the repository, claims a share of a job by creating a ref only one runner can create, runs it, and pushes the result back; nothing connects in to it. It runs the merge worker's pipeline jobs (off until set) and test jobs a client pushes, which may name test files and nothing else and run in a container with no network. `scripts/homelab/publish-cache` publishes the package cache as a ref each runner takes.
- **A sync job for that remote** (`scripts/homelab/sync`; installed nowhere by this change, and idle until its settings name GitHub). It brings GitHub's `dev`, `main`, `badges` and tags home, and publishes what was merged at home by pushing the tested tip to GitHub's `dev` with the same commit ids, after posting the required status itself when the worker's notes vouch for every merge in between; otherwise it opens a pull request for the server to test. A red path-triggered workflow holds publishing until a fix merges or the owner waives it, and `refs/sync/status` records how far GitHub is behind.
- **`auto-pr` merges through an `origin` that tests before it merges.** In a checkout whose `origin` is not GitHub's and which names GitHub with a remote called `github`, `auto-pr` opens no pull request and polls no CI: it pushes the branch to `origin`, waits for the word of the worker there, rebases and pushes again when the trunk moved, and ends `merged` with the commit ids unchanged. Nothing is queued locally; an `origin` that cannot be reached fails the run. The run is about the branch by name: it rebases in a work tree of its own (the test manifest never stops a rebase, uncommitted files stay as they are), and it never replaces or removes a branch, at `origin` or on GitHub, that this checkout did not put there. Its own earlier push at `origin` is replaced by removing the branch and pushing again, never by a forced push: a repository made with `git init --shared` refuses every non-fast-forward push to a branch. When the new commit cannot be put there, the earlier one is put back; a replace that was not finished is never taken by `gov-cleanup` for a change withdrawn; a push that landed without the run living to record it is still known for this checkout's; and a push that was refused says whether `origin` or a hook of this checkout refused it. Run again on an unchanged branch it keeps the commit, so an approval and the worker's word stay about the commit they were given for. A change to a path `CODEOWNERS` gives an owner is held there for the owner's approval, with or without `--gov`: the run puts it on GitHub as a draft pull request to be read and never merged, and `PR_PENDING` then stays, through any exit, until the change is seen merged. `--gov` on a change that touches no such path is refused, and a change to the pipeline's own files is opened as a pull request on GitHub once GitHub has what `origin` has. A checkout cloned from GitHub is unaffected. `auto-pr gov-cleanup` no longer removes the `PR_PENDING` file when it finds the change not merged yet, or when it is given nothing to look at. `scripts/lib/autopr-gate.sh` and `scripts/lib/forge-remote.sh` join the governance files.
- **A release can be prepared from such a checkout.** `prepare-release` starts only when GitHub's `dev` is `origin`'s `dev`, commit for commit; merges the release commit through `origin` like any change; and opens the pull request from `dev` to `main` only once the sync has published that commit to GitHub. A wait that runs out stops the run with no pull request opened, and `--resume` on `dev` continues from the wait. `tag-release` ends by sending the merge of `main` into `dev` to `origin` as a branch instead of pushing `dev`.
- **`auto-pr` no longer has an offline queue.** A run that cannot push, or cannot open its pull request, fails with exit 1 and leaves the commits on the local branch; it used to exit 0 and keep the pull request in `.git/PR_QUEUE` for `auto-pr flush`. `auto-pr list`, `status`, `flush` and `prune` are refused by name, and a queue file an older `auto-pr` left stops a run, which lists the branches the file names and says how to deliver them. The single-step `scripts/release` is deleted. The scripts of the self-hosted gate (`scripts/homelab/`) join the governance list and `CODEOWNERS`.
- **Session start says how far GitHub is behind such an `origin`.** Silent while the two are level or a few commits apart for a few minutes. A warning when they have not been level for 60 minutes or are 20 commits apart with GitHub reachable, when GitHub has been unreachable for 12 hours, when the sync job has never once brought the two level, and when the job's record is more than 15 minutes old, counted from the end of the run that wrote it (the record now carries that time). A red check that blocks publishing, a publish GitHub refused, a change waiting on a pull request and a commit taken out of the trunk are always said. The line is fetched while the scheduled-run line is worked out, so it adds no time to the session start.
- **A checkout whose `origin` is not GitHub can name GitHub with a remote called `github`.** The scripts that ask GitHub's API (`merge-pr`, `ci-debug`, `list-my-prs`, `verify-tracker-pr`), `tag-release` (the pull of `main`, the tag push, the credential check) and `release-check` on `main` use that remote when `origin` is another repository; a checkout cloned from GitHub is unaffected, and a remote of that name whose URL is not GitHub's is refused with no request made. `merge-pr` no longer pulls the base branch from a remote the merge was not made on, and says so. `tag-release`'s failed-credential path read a variable the script never set.
- **That remote's worker can run a path-triggered workflow before a merge** (off unless its settings name one). After a green main run it runs each named workflow file whose own `when: path:` list the change touches, read from the trunk's copy, and merges only when every step that file names ran and passed. While such a workflow downloads as it runs, a machine with no network does not run it and records no red.
- **`smart-test` can split a large selection across those runners.** A clone whose git configuration names the remote (`git config --local smart-test.remote`) sends a selection estimated at 180 s or more (`smart-test.remoteSeconds`) as up to 4 shards (`smart-test.shards`) of whole test files, then merges the junit reports and coverage data and judges them as after a local run. A shard no runner claims, or whose runner reports a machine failure or stops answering, is run locally, with one line saying why; a test failure is reported, never rerun. `--local` and `--remote` override the threshold, the second failing where it would have run anything locally. `scripts/smart-test-remote compare A.xml B.xml` lists tests whose outcome differs between two reports.
- **The per-PR pipeline can run from a package cache, with no internet.** A CI machine may mount a cache at `/ci-cache`; a new first step, `cache-check`, uses it only when it was built for the checkout's pins and install lines and every file in it has the hash `.ci/wheel-hashes.txt` records. `scripts/build-ci-cache` builds one from PyPI's own files and swaps it into place once it is complete and every install line of the pipeline resolves from it alone. Told there is no network (`HG_CI_NETWORK=none`), `audit` reports itself skipped and `verdict-transport-probe` blocked. Without a mounted cache the steps install from PyPI as before.
- **Build backends are pinned.** `.ci/constraints.txt` now holds hatchling and the `editables` package it asks for in an editable build, and the steps set `PIP_CONSTRAINT`, so the isolated builds of the editable installs take pinned versions. `refresh-ci-constraints --keep` adds what a changed install line needs without taking newer releases.

## [12.0.0] - 2026-12-28

### Summary

- **Type backends name library code.** A fifth backend, for Go. With a backend on, a TypeScript, JavaScript, Rust, Java or Kotlin call on a value of a library type names that type (`Array.push`, `std::collections::HashMap.insert`); it named no module.
- **The map keeps answered calls apart from open ones** (schema 0.30). No command counts an answered call twice or withholds a verdict over it.
- **The survey says how many of each language's calls it could place** (`metrics.call_resolution`).
- **A community catalogue file can do less harm**: none turns a violated claim into a confirmed one, prints text its author chose, or passes with a misspelled provenance line.
- **`hypergumbo-social` is in the repository, not in this release.** It shares catalogue overlays signed by key; no package is published yet.
- **A full disk, a bad setting or a broken pattern is named as that**, with its own exit code.

### Breaking and contract changes

- **Behavior map `SCHEMA_VERSION` 0.29.2 → 0.30.1.** An unresolved edge another edge answered moves from `edges` to the new top-level `superseded_stubs`, with the placeholder node only it used; every unresolved edge left in `edges` is a call nobody answered. 0.30.1 adds `metrics.call_resolution`.
- **`verify-claims` report schema 3.4**: `withheld_completeness_grants` gives a `count` where it listed `modules`. `dead-code-maybe` JSON 0.8.0 adds `community_frameworks`.
- **A catalogue file whose `provenance:` line holds a value hypergumbo does not know is refused**, naming the file (exit 2). A misspelled `community` used to be read as your own file and trusted in full.
- **Exit codes.** A full disk, a refused write or a read-only file system exits 74, and a framework pattern that does not compile exits 2; each was an internal error. A non-numeric worker setting exits 2, naming it; it used to drop languages silently. Ctrl-C prints one line and exits 130.

### Added

#### Type-checker backends

- **A backend for Go** (`hypergumbo-lang-scip-go`; `hypergumbo install-backend scip-go`). On when installed, it names the callee of method calls the syntax analyzer could not type. It downloads nothing and runs none of the repository's code. Off with `--backend tree-sitter`, `HYPERGUMBO_SCIP_GO=0` or `[backends] scip_go = false`.
- **A call on a value of a library type names that type**, where it named no module:
  - TypeScript and JavaScript (`Array.push`, `JSON.stringify`, `vitest.JestAssertion.toBe`), constructions too (`new Map()`). On zustand, calls with no module fall from 936 to 308.
  - Rust (`std::collections::HashMap.insert`, `std::io::Write.write_all`). On ripgrep, 2,496 to 547 of 9,855. The index also binds calls the syntax analyzer could not resolve.
  - Java and Kotlin (`java.io.PrintStream.println`, `kotlin.collections.listOf`).
- scip-typescript finds type packages (`@types/node`) at the repository's root; it found none.

#### Findings and catalogues

- **A JavaScript construction can be a finding.** `new Date()` is reported as a read of the host clock and `new Function(code)` as an evaluation of source. `Date.parse` and `Date`'s local-time methods (`getHours`, `toLocaleString`) are reads of the host's time zone.
- **63 JavaScript built-in types are read in full** (`Array`, `Map`, `Promise`, `Date`, the error types, typed arrays, iterators, `Proxy`, `Reflect`): a call on one no longer withholds `verify-claims`' all-clear. `Function`, `Intl` and the DOM types are not.
- **A catalogue row can depend on how many arguments the call writes** (`requires_argument_count: 0`, or a list).
- **The `frameworks.d`, `dataflow_patterns.d` and `library_signatures.d` channels read every file in the folder.** A file names its target by `id:` or `language:` as well as by file name. A file that declares `provenance: community` only adds: its rows never replace a shipped row or your own.
- **`dead-code-maybe` names what each community framework file keeps alive** (`community_frameworks`, `community_frameworks_together`; one line per file in the text view), so a wrong row that hides real dead code is easy to find.
- A type name that only a catalogue file pulled by the unreleased `hypergumbo-social` gives is an opaque token in every output and node id until you vouch for the file; a note gives the command that shows its rows. The row still types its receiver.
- A shared frameworks file for an unshipped framework switches on by package use, labelling only that package's names.
- After the unreleased `hypergumbo-social` installed shared catalogue files, the next analysis says how many, once.

#### Output and extension

- **The survey says how many of each language's calls it could place**: `metrics.call_resolution` counts call edges per caller language as in the repository, in a named module, or unknown, and how many are made in vendored dependency files.
- **Installed packages can add a `hypergumbo` subcommand** through the `hypergumbo.commands` entry-point group. Built-in commands always win, and only the named plugin is loaded.
- **`hypergumbo_core.profile.declared_dependency_names(repo)`** returns the dependency names a repository's manifests declare, per package ecosystem.

### Fixed

#### Calls and type backends

- **A call a type backend or a linker answered is no longer also read as unanswered.** `verify-claims` reported "receiver could not be determined" for it (exit 3 for 0), `dead-code-maybe` kept alive every method of its name, and `explain`, `slice`, `symbols` and the metrics counted it twice. An answer is recorded per call line (`meta.answered_lines`).
- **A chained call written over several lines is recognised as answered.** The Go, Python, Java, Kotlin and Rust analyzers state where each callee's name is written (`callee_token`), and two accounts of one call are compared there. lazygit counted 3,829 answered calls as unknown.
- **A Go call into a package committed under `vendor/` ends at the vendored source**, not at a library stub. On dnscrypt-proxy 403 of the project's own calls now land in `vendor/` (none did), and `io-boundaries` names 20 untraced dependencies where it named 131.
- **Swift is read with tree-sitter-swift 0.7.6, pinned exactly.** A fresh install took a newer grammar than the analyzer read, and lost the type declared in a file that ends mid-declaration. A static call on a generic type in an expression (`p + Box<Int>.make()`) is read as a call on the type.
- **Rust: a call path that starts at an inline module** (`convert::f()` beside `mod convert { }`) resolves.
- The `pyffi`, `napi` and `method-call-recovery` linkers no longer add a same-named guess beside a call a type backend resolved.
- With a type backend, calls to methods that `optparse.OptionParser`, `random.Random` and `selectors.DefaultSelector` inherit no longer withhold a verdict as unclassified.
- **Type backends.** An index that writes positions in the typed range fields is read by all of them. A program that cannot be launched is reported as not installed, with the install steps. scip-python and scip-typescript warnings carry the program's last output, and a scip-java build that leaves no index is `unreported`.

#### Community catalogue files

- **A community file can no longer turn a violated claim into a confirmed one.** Its I/O row for a call another row already classifies is not applied, and the run says how many were not.
- **No text a community file's author chose is printed.** `retrieved:` shows only as a date, withheld grants are counted, not named, a refusal names the file and quotes nothing, and a frameworks row cannot name a route by `literal:` text.
- A receiver typed by a community library signature keeps a clean verdict qualified (`community_typed_receiver`, exit 3).
- A community frameworks file adds to a shipped framework's definition: it no longer drops the shipped `evidence:` and `imports:`, and deleting its provenance line no longer replaces the definition.
- Many files in a catalogue folder no longer slow every command.

#### Commands

- **Pydantic validators and serializers are no longer reported as dead code** (`field_validator`, `model_validator`, `field_serializer`, `model_serializer`, `validator`, `root_validator`).
- **A survey no longer moves its own result out of the cache**, and a command that only looks for a survey leaves no empty folder behind. `sketch` reuses a cached survey kept only as `survey.json.gz`.
- `--out` creates its folder on `jank` and `backend-agreement`.

### Changed

- **The shipped catalogue data is under the Open Database License (ODbL-1.0), its entries under the Database Contents License (DbCL-1.0)**; the code stays AGPL-3.0-or-later. Each catalogue file's SPDX line says so, and LICENSING.md says which files are under which license.
- **`cli.py` is split into a `commands` package**, one module per subcommand, with the parser in `cli_parser.py`. No command, flag or output changes. Every name is still importable from `hypergumbo_core.cli`. A new linker adds its import to `all_linkers.py`.
- **`docs/GOVERNANCE.md` says a maintainer may be an agent, releases are the admin's, and merged into `dev` is not released.**
- **The security claims hypergumbo checks on itself cover the unreleased `hypergumbo-social`**: twelve claims of its own, and its three sends or launches are declared zones. Every file it writes goes through core's safety-zone wrappers.

### hypergumbo-social (in the repository, not released)

In the repository only: no package is published, and installing it means installing from source. It shares catalogue overlays signed by key, with no account. Core never imports it, ships no relay address and makes no network call. What it does so far is listed in [its own changelog](packages/hypergumbo-social/CHANGELOG.md) until the package is released.

### Development tools and CI

- **`auto-pr` handles a pull request into a branch other than `dev` or `main`**: it opens it and stops, never merging, rebasing or re-pushing. `merge-pr`, the offline queue and the post-merge cleanup leave it to a human.
- **The full suite's typed self-map runs beside the tests on a machine with 46 GB free**, and after them on a smaller one; the step's log says which.
- **`prepare-release VERSION --resume`** continues at the release checks once a fix is amended into the release commit.
- `tag-release` compares the version of the packages the release ships, and names the others with their own version. It compared every package in the repository, which stopped the tag on one that no release ships.
- A test manifest's baseline is the remote target branch, never a stale local copy. A merge branch is never rebased, and tracker data is no longer reverted to a stale base.
- A scheduled run whose self-analysis was stopped for low memory is published as "not known", not red, and no longer stops merges.
- **The contributor guide is GitHub only.** `contribute` reads the fork owner from `HG_GITHUB_USER` (`FORGEJO_USER` still works), names the setting its upstream reads when a credential is missing, scrubs pull-request text on both paths, and leaves the tracker workspace out of a signed commit without touching the checkout.
- The four GitHub Actions workflows that did not run (`ci`, `full-suite`, `nightly`, `tracker-ci`) are removed. `auto-pr`'s help, `AGENTS.md` and the CI comments describe the merge and CI as they run: a rebase merge on GitHub, CI on Woodpecker.
- `ALLOWED_WEBSITES.md` lists the crates.io and Go download hosts the Rust and Go type backends need, and the Lean toolchain's hosts for a machine-checked model of the sharing package's invariants.
- **Scheduled CI installs `hypergumbo-social` and measures its coverage.** The release lists leave it out until it is released, and a test keeps them in step.
- The installed-backends job installs scip-go and asks it about a sample; the scip-java recording check holds library calls to the recording too.
- Tests hold that no marker placed in a shared file reaches 24 commands' output, that three social invariants hold as properties (community rows never clean a verdict, rounded counts, refused keys), and that hypergumbo's own I/O overlay names each library class as the typed map labels it.
- CI's core-file report names the pipeline's module.
- The trackerize playbook makes one tracker item per unit of work that is closed together.
- Docstring and comment audits: 111 wrong claims corrected and 18 omissions filled in module docstrings, and history distilled into present-tense rules in 10 files. Every source file but one has now been read by an audit.

## [11.5.2] - 2026-12-22

### Fixed

- **A forked analyzer worker no longer hangs** on an import another thread had in flight.
- A worker whose CPU time stands still is stopped; its share runs in the main process.

## [11.5.1] - 2026-12-21

### Summary

The security help now explains each exit code a new user meets, in plain words, and what to do about it.

### Fixed

- **`verify-claims --help` explains every caveat behind exit 3 and cause of exit 4.**
- Inconclusive verdicts name the file that makes an uncatalogued library checkable.
- The claims format explains its keys; labels and zones read plainly.
- Help, shipped documents and verdicts no longer cite internal design records.
- A handler's request parameter is named as the request; JSON adds `source_parameters`.
- Help piped into a closed reader exits 141.

## [11.5.0] - 2026-12-21

### Summary

The security commands teach their own use after a `pip install`, and a mistyped filter or catalogue row no longer passes silently.

### Added

- **`verify-claims --help` lists every taint label, sink zone and row key**, and how far each language's flows are followed.
- **`verify-claims --show TOPIC` prints shipped documents** (starter claims, overlays, boundary meanings); `catalog-inventory --guide` prints the catalogue guide.
- Taint verdicts show each flow's route; `--brief` drops repeated notes.
- `config LANGUAGE` says what security analysis runs for it; the top-level help shows a security workflow.

### Changed

- **`verify-claims` lists your catalogue rows that match no call.** A clean verdict resting on one whose name can't be verified becomes `confirmed_with_caveats` (exit 3; `VERIFY_CLAIMS_SCHEMA_VERSION` 3.3).
- **A function marked as an entry point (`start_at: callee`) is followed even when nothing calls it.**
- **`io-boundaries --boundary` and `--primitive` exit 2 on an unknown value**, not an empty result.

### Fixed

- Hypergumbo's own security self-check catalogue named functions that no longer exist; corrected, with a test.

## [11.4.0] - 2026-12-20

### Summary

Analysis runs in parallel worker processes with unchanged output, and the steps after it (sketch, survey writing, linkers, budget tiers) are faster.

### Added

- **Analyzers read files in forked worker processes**, one per CPU up to 8 on Linux (`HYPERGUMBO_ANALYZER_WORKERS`; `0` or `1` runs serially). All 105 tree-sitter analyzers do, with the same symbols, edges, usage contexts and import scopes as one process. A few steps stay serial: Objective-C++ scanning, Svelte and Vue components, Rails routes. Times on 4 cores:

  | Analyzer | Repository | Before | After |
  |---|---|---|---|
  | C++ | Firefox `dom/media` | 88 s | 27 s |
  | Go | Prometheus | 63 s | 22 s |
  | PHP | Laravel framework | 44 s | 18.6 s |
  | C | curl | 29 s | 9.6 s |
  | Java | Apache Commons Lang | 25 s | 13 s |
  | Rust | tokio | 22 s | 9.8 s |
  | JS/TS | zod | 20.5 s | 9.2 s |
  | Ruby | Discourse `app/` | 19.4 s | 9.3 s |
  | Scala | cats | 18.3 s | 7.0 s |
  | Kotlin | OkHttp | 18 s | 7.4 s |
  | Lua | Kong | 13.6 s | 6.6 s |
  | C# | Serilog | 10.6 s | 5.6 s |
  | Verilog | Ibex | 9.4 s | 4.6 s |
  | Swift | Vapor | 7.6 s | 3.1 s |
  | Elixir | Phoenix | 7.3 s | 3.4 s |

  A whole Firefox `dom/media` `survey` takes 101 s instead of 191 s. Small trees gain little. Workers start with the language catalog loaded, so none spends 1 to 3 s reading it.
- **`python -m hypergumbo_core.parallel_parity`** checks that an analyzer's output is the same with 1, 2 and 3 workers; all 105 take about 90 s. `--trial` tries one that has not opted in.
- **An analyzer opts in by declaring what its passes keep** (`keeps_no_pass_state`, `declares_pass1_state`, `declares_pass2_facts`, `pass2_file_tables`). `forks_pass1()` and `forks_pass2()` turn that into the one answer the loops and the parity check read; an analyzer with its own loop uses `files_in_workers`. `docs/surveys/analyzer-pass-state.md` lists what each analyzer keeps.
- **`safety_zones.worker_pipe_write`** sends a worker's result to its parent and writes to nothing but a pipe, so the security claims about the host filesystem still hold.

### Changed

- **Analyzers walk syntax trees with a tree-sitter cursor**, about 30% faster on C++; the walkers moved to `hypergumbo_core.tree_walk`.
- **`sketch` reads its survey once** for the sketch and its comparison sketches: 55 s to 36 s on a 316 MB survey.
- **Survey files are written with the C JSON encoder** on Python 3.13+, byte for byte the same: 5.8 s to 2.1 s.
- **Linkers mask comments faster** and skip files lacking text their patterns need: 26 s to 17 s.
- **Budget tiers are chosen faster**, with the same files: 26.2 s to 9.4 s for three tiers.
- **The C analyzer runs on the base two-pass loop**, so its run record carries `pass_version`, grammar versions and the configuration fingerprint.
- **Python's `selectors` module is catalogued as in-process**: waiting on descriptors you already hold is not reported as I/O.

### Fixed

- **A run that runs out of memory starts no further analyzer**, however its threads are timed.
- **Ruby: a bare call outside every method** (`helper` in a script, `setup` in a class body) now gets a call edge from the file or class, as `helper()` did.

### Development tools and CI

- **Audits**: 12 module docstrings corrected, comments in 7 files restated as present rules, and `docs/audits/0035` on the vocabulary of forked workers.
- **`ci-debug trace`** reads test records made in another checkout, including a deleted worktree.
- **smart-test's pass cache** no longer reports lines as uncovered when it skips the test file that filled a shared cache.

## [11.3.0] - 2026-12-18

### Summary

Large C++ code bases, Gecko (Firefox) first: calls now cross IPDL, WebIDL, XPIDL, Rust and Objective-C++, C++ templates and receivers resolve far more often, and an opt-in taint overlay follows IPC values in C++. A whole-tree run needs about half the memory it did, one bad file no longer ends a pass, a run that runs out of memory says so and stops, and the same tree gives the same map wherever it sits.

### Added

- **IPDL, WebIDL and XPIDL are read**, and each message, member and interface is linked to the C++ that implements it.
  - A WebIDL member keeps who may call it (`[ChromeOnly]`, `[Exposed]`, `[Pref]`, ...); `explain` shows it.
  - `NS_DECL_NSIFOO` gives an interface's methods as overrides in the class that uses it.
- **C and C++ calls to Rust functions exported with C linkage** are linked to the Rust function. C library and POSIX names are never matched, and a Rust export behind a compound `cfg(test)` counts as test-only.
- **Objective-C++**: `.mm` files and mixed headers get C++ analysis too, with calls linked in both directions, including C++ written inside an ObjC class.
- **C++ calls through smart pointers** (`std::unique_ptr`, `std::shared_ptr`, `RefPtr`, `nsCOMPtr`, a tree's own) reach the method of the object they hold, and a member call reaches the member its receiver's type has.
- **C++ destruction:** `delete` is linked to the destructor it runs, and a destructor to those of its base classes, once each.
- **XPCOM macros** (`NS_IMPL_ISUPPORTS`, cycle collection, ...) give the members they define; the table follows XPCOM's own headers.
- **`verify-claims --taint-overlay gecko_ipc`** (off by default) follows a value read from an IPC message to an allocation size, a raw copy or an index, inside C++ functions. It removes a call-graph flow only when C++ value flow proves the value does not get there, and names the overlay behind an unknown label or a skipped overlay.
- **`explain` and `slice --entry` take a qualified name** (`a::b::C::f`).
- **The progress heartbeat counts files, bytes and speed for each pass, and shows free memory**, a container's limit included. `kill -USR1 <pid>` prints the files being read and never ends the run.
- **`docs/surveys/firefox-commit-memorization-baseline.md`**, a preliminary survey for the planned Firefox evaluation.

### Changed

- **A run that runs out of memory stops with exit 75** and writes no map. Every analyzer, linker and phase checks the `HYPERGUMBO_MIN_MEMORY_MB` threshold, and the headroom counts a container's limit. The message names the pass, the file, the memory left and the threshold, and how to change it; a plain `MemoryError` also exits 75 instead of 70. A run used to record a crashed pass and exit 0 with a partial map, which tests and `verify-claims` then read as "no call edges".
- **A framework label needs that framework's language and an import reaching the file.** C++ classes are no longer labelled Celery, Pyramid or Flask, and a Go or JVM package takes a framework only from its own imports. On 22 open-source repositories, 1,174 labels went: 849 wrong and 325 withheld by design (Guice on a bare JSR-330 `@Inject`, FastAPI on a pydantic model alone).
- **A route needs a web framework of its language.** Ruby, PHP and Play routes in a tree without one are dropped; Django `path()`, flask-restful's `add_resource`, Laravel's `Route::` and Django or Spring event sites each need their own framework.
- **An Electron renderer reaches Electron through the preload's `window` object**, so its IPC handlers keep their label.
- **Edge, usage-context and linker ids no longer hold the analysed folder's absolute path**, so every such id changes once and is then the same on every machine. Four trees now give byte-identical maps across hash seeds and folders.
- **`dead-code-maybe` withholds what a runtime calls** (reference counting, `QueryInterface`, the cycle collector), with the reason.
- **Name lookups in `explain` and `slice` prefer a definition** over a placeholder of the same name.
- **A C++ call to an overloaded name its argument count does not settle** is unresolved instead of bound to one of them, and an overloaded virtual dispatches to the override with its own parameter types.
- **`MALLOC_ARENA_MAX=2` is recommended for large trees** (spec, environment variables); hypergumbo does not set it itself.

### Fixed

- **C++ templates:** a specialization keeps its arguments in its name, and a call reaches the one its types select, a member specialized alone included. A typedef outside the tree leaves the call unresolved. Same-named types in different namespaces stay apart, and lookups search base classes.
- **C++ calls and members:** a call stops at the class that declares the member. `p->Base::f()`, `p->template f<T>()`, `using Base::f` and both branches of an `#if` keep their calls. A pure virtual returning a pointer or reference is a symbol. A receiver is no longer typed by a static function or class of another file.
- **C++ parsing:** class heads with macros or leading attributes are read. A name broken over lines, a declaration in a `for` condition and statement macros read as nested functions no longer lose or misname symbols. No function is named after a keyword.
- **C++ inputs that hung or ended the pass:** a line of ampersands, a self-referencing alias, deep member templates, long template method chains and declarators of thousands of stars.
- **Objective-C++:** a C++ name in a message argument is no selector, a block alone does not make a file Objective-C++, and a loop variable named `in` is no fast enumeration. C++ in a comment or string does not count, and a lone `.mm` no longer claims C headers. One file whose C++ reading fails is dropped and reported alone.
- **IDL:** one unreadable file no longer costs the whole language. A member stops at the class that declares its method, and a deleted C++ method is never a binding's target. Test files' typedefs, `BinaryName`s and IPDL doubles no longer rename or replace production members.
- **C++ value flow for the taint overlay:** callee checks, narrow types and enums are seen, stores into reachable locals and untyped receivers count as escapes, and one sized buffer no longer hides a fixed array.
- **One file that raises skips that file, not the pass**, in every analyzer. Deep JavaScript nesting, Swift and C# parser-invented labels, Swift call chains, long function types and over-long paths no longer end a pass. A skipped file is named among the run's failed files; ten analyzers used to drop one without a word.
- **Deeply nested JavaScript no longer takes minutes:** a 1,000-deep promise chain went from 526 s to 8 s, and 1,000 nested callbacks from over 25 minutes to 17 s. Ordinary files run at the same speed.
- **Same tree, same map:** OpenAPI operations and TOML files are read in a fixed order, and parallel linkers merge their results only after the whole group ends.
- **A SCIP relationship edge is on its definition's line**, never line 0, so Java relationship edges pair with their definitions and the map passes its schema.
- **The validator knows every linker's pass ids on its first call** in a fresh process.
- **`#import` counts as an include.**
- **The sketch's structure tree no longer lists `<external>`**, and `add-extras` names the languages a new backend analyses.

### Performance

- **Memory:** symbols and edges use slots and shared strings, the map is kept as records, and syntax trees are dropped after the first pass, JavaScript's included. On a Firefox slice the analysis data peak went from 681 to 357 MB, and on its devtools JavaScript the analyzer peak from 1,592 to 759 MB; the slice's run also uses about 12% less CPU. The last whole-Firefox run peaked at 97 GB; the estimate is now 40–70 GB, not yet measured.
- **JavaScript and TypeScript:** one walk per file serves several passes, and fingerprinting hashes each line range once. A tree of 5,000 files went from 44 to 7 minutes.
- **C++:** each file's parse, declarations, receivers and `#if` blocks are read once; the template reader and retried parses stay within a budget; walks to the enclosing node and the inheritance closure no longer repeat.
- **Objective-C++, IDL and value flow:** each file goes through the C++ front end once, headers are read once per run, the IDL linkers share one class index, and the value-flow arbitration is linear.

### Documentation

- **README and `docs/example-output.md`** show the 11.2.0 sketch of hypergumbo, with the optional `add-extras` step.
- **Exit 75 and `HYPERGUMBO_MIN_MEMORY_MB`** are documented in the spec and the `verify-claims` scope table, with where the check runs.
- **What the C++ template reader costs and does not see**, and how Objective-C++ files share the C++ front end, are in their module docstrings and `ARCHITECTURE.md`.

### Development tools and CI

- **`smart-test` runs selections of more than 2,100 files**; it used to end before pytest.
- **Tests no longer depend on which test ran first:** the pass-id and language catalogues load the linkers on their first call, and stub parsers no longer send a walk into an endless climb.
- **The I/O catalogue** records that `array`, `itertools.chain` and `sys.platform` do no I/O.

## [11.2.0] - 2026-12-17

### Summary

Installed type-checker backends are now used, and `hypergumbo install-backend` installs them. rust-analyzer and scip-java run the repository's code, so hypergumbo asks first, and without a terminal stops with exit 2.

### Changed

- **A run with no terminal (CI, cron, most agents) now stops with exit 2 when rust-analyzer or scip-java would run the repository's code**; it used to carry on with the built-in analyzer. Pass `--backend tree-sitter` to do that, or `--backend rust-analyzer` or `--backend scip-java` to run them.
  - At a terminal it asks: this time, always for this repository, no, or never.
- **scip-python is used when installed**, as scip-typescript is. `--backend` can be given more than once.
- **The SCIP indexers' Node memory limit follows the machine's memory**, unless you set one.

### Added

- **`hypergumbo install-backend NAME`** installs a backend, with a private Node.js, JDK or Rust if needed; the programs it downloads itself are checked by hash. `add-extras` installs all four.

### Fixed

- **A half-installed `--backend` suggests `hypergumbo install-backend NAME`**, not pipx.

### Security

- **scip-python no longer starts a `python` or `pip` chosen by the repository's asdf, mise or pyenv file.**
- **The embedding model is one fixed revision, checked by hash.**
- **scip-java says when it runs the repository's build.**

### Documentation

- **The README's security section is shorter**; SECURITY.md has the details.
- **The I/O allowlist says AI agents wrote its entries**, and `docs/reviewing-the-io-allowlist.md` shows how to check them, from `pip install` on.

### Development tools and CI

- **A weekly job installs all four backends from nothing** and checks each one's answer.
- **`prepare-release` and `bump-version` find the previous release by version**, needing no `PREV_TAG`.
- **`ci-debug logs` fetches each matrix leg's own log.**
- **Also:** the self-check covers `install-backend`; map-measuring scripts turn the backends off; review scripts `build-reading-sheet` and `write-site-reports`; `site-slices` refuses an untyped map; the test-graph rebuild recovers from a locked checkout; three environment-dependent tests fixed.

## [11.1.0] - 2026-12-15

### Summary

`repeat-finder` reaches 75 languages; the scip-python backend classifies I/O on library objects; the install commands are safe to type in an untrusted directory; Python analysis is fast again.

### Changed

- **`repeat-finder` finds clones in 75 languages instead of 42, and says which callables it could not compare.**
  - **Newly compared:** Agda, CMake, Clojure, Common Lisp, CUDA, Circom, Dart, Elixir, Elm, Erlang, F#, Fortran, GDScript, GLSL, Haskell, Julia, Jupyter notebooks, Lean, LLVM IR, MATLAB, Nix, OCaml, Pony, PureScript, QML, R, Racket, Scheme, SCSS, Starlark, VHDL, Wolfram and Zig callables, and Puppet classes, each over its whole body.
  - **More kinds:** classes, constructors, getters, setters, subscripts, macros, subroutines, mixins and SQL procedures join functions and methods.
  - **What is not compared is counted**, per language and kind (JSON: `no_shape_groups`, `summary.not_compared_no_shape`): a declaration with no body in the new languages, Cap'n Proto, protobuf and Thrift methods, gnuplot and Make. A language it is blind to reads as blind, not as clone-free; Java, C# and Kotlin, which already compared body-less members, are unchanged.
  - **Lisps, Elixir and Wolfram:** `(if ...)` and `(max ...)` are no longer clones.
  - **Unmeasured complexity** no longer passes `--min-complexity`; `--include-unknown-complexity` shows those clusters.
  - The view has its own schema version (`REPEAT_FINDER_SCHEMA_VERSION`, 0.2.0).
- **A catalogue entry that declares a module fully read can cover the module's classes too (ADR-0016 §7)**, once it carries a `types_read:` date: `io.TextIOWrapper.reconfigure` passes under `io`, Go's `os.File.Sync` under `os`. It never covers a child module. Whether a name is a class is taken from what the analyzer knows, not guessed from its spelling, and a verdict's `load_bearing_grants` names the grant that passed.

### Fixed

- **With the scip-python backend, I/O on standard-library and third-party objects is classified.** scip-python names a call after the module or class whose type stub declares it, and the catalogue had entries only at the public names, so such calls withheld every verdict that depended on them.
  - **Private and base modules:** `sqlite3.connect` arrives as `sqlite3.dbapi2.connect`; 74 such calls now have entries at the names scip-python uses.
  - **Classes:** 21 shipped Python grants were re-read for their classes, with entries where a class does I/O (`os.DirEntry`, `gzip.GzipFile`, `logging` handlers, the `io` streams).
  - **Interfaces:** a call on `os.environ`, `sys.stdout` or an open file arrives labelled with a shared interface (`typing.Mapping.get`); it is now classified by the receiver the program wrote.
  - On hypergumbo's own tree, all 23 claims about itself now reach a verdict on the scip-python map; before, none did.
- **Python calls that do I/O inside modules the catalogue had declared fully read are now reported.** Re-reading 19 standard-library modules found `inspect.stack()` and its kin reading source files, `os.removedirs`, `renames`, `sync` and seven more writing the filesystem, `tarfile.TarFile.list` printing, `argparse` opening `@file` arguments, and the `os` identity setters. Each passed a "never does this" claim; each is now a finding.
- **Converting to or from local time counts as reading host information**: `time.localtime`, `mktime`, `strftime`, `datetime.fromtimestamp`, `astimezone()` and a naive `timestamp()`. `gmtime` and UTC conversions do not.
- **`os.popen(...).close()` is no longer reported as reading from the child.**
- **The argparse, cobra and memberlist linkers no longer read registrations out of comments, docstrings and unclosed calls.** A docstring mentioning `.set_defaults(` could bind an unrelated function as a subcommand handler.
- **Python analysis no longer re-reads the I/O catalogue for every module that is not a file of the repository** (a slowdown that shipped in 11.0.0): on hypergumbo's own tree the Python pass takes 208 s where it took 547 s, and a cold run of the whole tool 563 s where it took 935 s.
- **An LLVM IR `define`, `declare` or global no longer carries a `display_label`**, which ADR-0032 reserves for stand-in symbols.

### Security

- **The install commands no longer run a `pip.py` from the directory they are typed in.** In a directory holding a `pip.py` (or a folder named `hypergumbo_core` or `tree_sitter_lean`), `hypergumbo uninstall-embeddings` ran that file with pip's arguments and reported success. `install-embeddings`, `uninstall-embeddings`, `build-grammars`, `add-extras` and `remove-extras` now start pip in the filesystem root. No analysis command was affected.
- **`install-rust-analyzer` and `uninstall-rust-analyzer` act on your default toolchain wherever you type them.** Inside a repository that pins a toolchain, the install went to that toolchain and reported success, and the backend still read as not installed. Their help now says which toolchain they change.
- **`scripts/tracker` falls back to `python3 -I`** when no `hypergumbo-tracker` is installed, so a `hypergumbo_tracker` package in the current directory is not imported.
- **The tracker sends nothing to openrouter.ai unless its config turns the precedence gate on**, which hypergumbo's does not; the owner allowed that one call (`ALLOWED_WEBSITES.md`).
- **A tracker config whose `sync.remote` or `sync.branch` is not a valid git name is refused**: a `--upload-pack=` value in a committed template had run a program. See the tracker's changelog (0.13.0).

### Development tools and CI

- **The scheduled run checks hypergumbo's claims about itself on the scip-python map as well** (`scripts/check-self-claims --map FILE`: 23 of 23 `confirmed_with_caveats`, the receiver untyped at 10.4% of method call sites against 74% on the tree-sitter map). A pull request still runs the tree-sitter check.
- **`scripts/show-site-reach` prints the code an I/O allowlist site's function reaches**, two calls deep, from a forward slice. What it leaves out it lists with the reason, and it checks the slice against a plain reading of the source.
- **The I/O allowlist's backend entries say what the code does**: scip-typescript is on by default when installed, and the scip-python entry lists every program that launch starts.
- **`scripts/prepr` runs one test run, right after the quick checks**, and smart-test fronts last run's failures, so a red run ends within minutes of its start.
- **CI and the local dev install take every package version from `.ci/constraints.txt`** (`scripts/refresh-ci-constraints` regenerates it), so a tool has one version everywhere; the nightly matrix stays unpinned on purpose, as the early warning that a fresh install broke. `pytest-textual-snapshot` is installed with `--no-deps`.
- **CODEOWNERS names an account that can review, and covers the CI definitions**, so a pull request cannot change the checks that judge it without the owner.
- **Hypergumbo's git hooks run `tracker git-hook`** to restore pending ops, and CI and `scripts/dev-install` install `hypergumbo-tracker[serve]`.
- **Also:** an 11000 MB heap for the scip-python indexer; a test that holds each language's uncompared callables to a stated reason; four timing-dependent tests fixed; two hosts added to the agents' network allowlist; the release workflow reads its PyPI credential through a GitHub environment.

### Documentation

- **The README's security section is brought up to December 2026**: sizes, the count of allowlisted call sites, the self-check's figures and caveats, who reviewed the allowlist and from what, and what the three checks leave out.
- **The README lists four more commands**, and the `catalog` and `--backend` help texts say what those do.
- **A staleness audit corrects 23 module docstrings and extends 13**, the tracker's among them, and comments in 7 files state present rules, not history.
- **ADR-0066** (signed tracker ops) and **ADR-0067** (the tracker's roles are person and agent) are accepted; audit 0034 records what `by: human|agent` names.

## [11.0.0] - 2026-12-09

### Summary

- **28 languages resolve calls by one shared set of rules** (ADR-0064): fewer calls are bound by a name alone, more through types, imports and the arguments written. A call the evidence leaves open stays unresolved, and where a lookup refused a choice it lists the candidates.
- **Two type-checker backends**: TypeScript and JavaScript (`scip-typescript`, on when installed) and Java and Kotlin (`scip-java`, opt-in, because it runs the project's build).
- **A construction is one `instantiates` edge to the type it makes, in every language, and reaches the constructor it selects** through a `calls` edge (C++, Kotlin, Swift, C#, Ruby, F#); more languages record constructions.
- **More entry points are found**: code a program hands to a framework (middleware, CLI actions, IPC and WebSocket handlers, jobs) in JavaScript, Go, Python, Ruby, Elixir, Swift, Scala and Kotlin. Entry kinds mean one thing each (ADR-0063).
- **Stable ids survive reformatting and respelling, and different declarations no longer share one.** Scheme v15 → v21 changes many digests.
- **Every node id names its own node, and no two nodes share one**; edges end on a real node or a stand-in.
- **`dead-code-maybe` lists fewer false candidates, and the most confident first.**
- **`hypergumbo jank`** shows where and when code was reworked rather than written.
- **An analysed repository can no longer choose which program hypergumbo starts** for git, rust-analyzer, the SCIP indexers and gitleaks; scip-python and scip-java, once you turn them on, still run the project's own tools (see Security).
- **`slice`, `io-boundaries` and `verify-claims` read the same I/O catalogues, your overlays included, and agree on what they find**; `verify-claims` answers `inconclusive` when a secret may leave through an alias.
- **A crash and a broken pipe have their own exit codes (70, 141)**, and node and edge order no longer depends on thread timing.

### Breaking and contract changes

#### Versions and exit codes

- **Behavior map `SCHEMA_VERSION` 0.21.0 → 0.29.2.** What a reader of the map may have to change:
  - 0.22.0: entry `kind` loses 23 values nothing produced (`cli_main`, `electron_renderer`, 21 framework-named kinds).
  - 0.23.0: seven call evidence types fold into `ast_call`.
  - 0.24.0: a call's confidence follows its resolution mark.
  - 0.24.4 and 0.26.1: when the call sites one edge stands for disagree on a per-site fact, the edge leaves that key out and lists each site's value in `<key>_values`; it used to carry the first site's value. The keys: `receiver_type_hint`, `receiver_type_id`, `qualifier`, `enclosing_class`, `enclosing_class_id`, `inherited_field_receiver`, `super_receiver`, `argument_count` (these eight only on unresolved call edges), `call_construct`, `receiver`.
  - 0.25.0: a Java method's `return_type` is the type as the source writes it (`Response<User>`, `java.util.List<String>`), where it was a short name or absent.
  - 0.26.0: `overload_candidates` (added in 0.24.1) is gone, and no C++ call edge is `resolution_quality: ambiguous`: a C++ call several definitions of its own file can take is an unresolved edge listing them in `candidates`, as in Java, Kotlin and C#.
  - 0.26.2: `supply_chain.is_exported` can be true at `visibility: internal`, for a symbol exported without being public (`export_scope`).
  - 0.27.0: a Kotlin construction of a repository class (`Request(url)`) is an `instantiates` edge, where it was a `calls` edge, so counts of Kotlin `calls` edges fall. A Kotlin primary constructor written in the source is a `constructor` node.
  - 0.27.1: a qualified Swift supertype is kept whole (`Swift.Error`, where it was `Swift`), and a Swift attribute is written by its name alone (`Generic`, not `Generic<Int>`).
  - 0.28.0: a Swift construction of a repository type (`Session(configuration: c)`; also `T<X>(..)`, `T.init(..)`, `Self(..)`, `let x: T = .init(..)`) is an `instantiates` edge, where it was a `calls` edge, so counts of Swift `calls` edges fall; of a library type it is an unresolved `instantiates` record.
  - 0.29.0: an `instantiates` edge always lands on the constructed type, one per construction, never on a callable. The constructor a construction selects is a separate `calls` edge from the same caller and line, marked `call_construct: constructor`. Before, C++, Kotlin and Swift drew a second `instantiates` edge to the constructor, and C#, Ruby and F# drew only the edge to the constructor (a Ruby `X.new` landed on `X#initialize`, or was a `calls` edge when `initialize` is inherited or absent). Counts of `instantiates` fall and counts of `calls` rise.
- **Additions, which need no change by a reader:**
  - On unresolved calls: `qualifier`, `super_receiver`, `stdlib_member_name`, `argument_count` (0.22.1–0.22.3); Python `receiver_builtin_value` and `receiver_produced_by` (0.24.2); `candidates`, `candidates_cut` and `consumed_by` (0.24.3); `receiver_origin` (0.25.0; C# and Rust 0.26.5); `arguments` and `type_argument_count` (0.25.1).
  - On call edges: JS/TS `callee_token`, the line and byte column of the callee's name per call site (0.26.3); Swift `arguments`, with a closure's `arity`, whether it is `trailing`, and the `key_path` shape (0.26.6).
  - On resolved calls: `resolved_by`, naming what scoped the target (0.22.1–0.22.3).
  - New edges: the `calls` edge marked `call_construct: constructor` to the constructor a construction selects, and an `instantiates` edge to the type where C# and Ruby drew none (0.29.0).
  - On symbols: `type_arity` on types (0.22.1–0.22.3) and C# methods (0.25.1); `return_type` as written on Kotlin (0.25.0), C# and Rust (0.26.5) and Swift (0.28.1) callables; `static` on Rust (0.26.5) and Swift (0.26.6) members; `export_scope`, and `library` on a Solidity library's `internal` function (0.26.2); `runs_with_type` (0.26.4); `anonymous` on a Scala anonymous class (0.26.6); Java enum `base_classes` (0.25.1); Swift attributes in `decorators` (0.26.6, 0.27.1), extension conformances in `base_classes` (0.27.1) and `async` in `modifiers` (0.28.1).
  - On dependency declarations: `shadows_stdlib_module` (0.29.2).
  - On views: a compact or tiered view's `metrics` carries `scope: "view"`, saying it counts the view's own nodes and edges, and a compact node keeps `discovery_language` (0.29.1).
  - Also: `reproducibility_context.byte_reproducible` (0.24.2); a C# `a?.M()` call edge (0.26.5); a `dispatches_to` edge from a Swift protocol requirement to each default implementation (0.28.1).
- **`stable_id_scheme` v15 → v21** (`hgstableid21:`): many digests change, most in C++, Python, Swift, Rust, Scala, Kotlin, D, Solidity, C and JS/TS (spec: "`stable_id_scheme` version history").
- **`verify-claims --json` 3.1 → 3.2** adds `withheld_flows`. **`validation_report` 0.5 → 0.6** adds `name_slot_stats.column_suffixed`.
- **Exit codes**: a crash exits 70 and a broken pipe 141 (both were 1); a missing `--input` or an empty claims file exits 2, so `verify-claims` exit 1 always means a violated claim.
- **`[backends] scip_python` in the analysed repository's `.hypergumbo.toml` is refused** (exit 2), whatever its value: the scip-python index run starts pip and python inside the project. Turn it on with `--backend scip-python`, `HYPERGUMBO_SCIP_PYTHON=1`, or `[backends]` in your own `config.toml`.

#### Call edges (ADR-0064)

- **Resolved call edges change in 28 languages**: analyzers report facts and shared passes decide. Assembly, C, C#, C++, Clojure, CUDA, Elixir, Erlang, GLSL, Go, Groovy, Java, JavaScript/TypeScript, Kotlin, Lua, Objective-C, OCaml, Pascal, Perl, PHP, Python, R, Robot Framework, Ruby, Rust, Scala, Swift, Tcl.
- **Fewer guesses**: no call binds through a guessed base type; Swift and Lua calls are not bound by name; the Lua FFI linker reads Lua callers only; two workspace packages declaring one name resolve to neither.
- **More imports and calls reach their target**: Go modules below the repository root resolve their imports; workspace packages with built entries reach their source; a Python import names one file or none, a neighbouring file's import resolves, and a script's own `sys.path` entries are read; googletest fixture tests reach the fixture's methods; a `.cljc` call reaches each platform's callee; a bare PHP base class means its own namespace's.
- **Java, Kotlin and C# calls land on an overload that takes the arguments written, and their callables carry `parameters`**; Swift overloads are chosen by argument labels (see Added).
- **C and C++**: a C call binds its own file's function first, then an included one, and reaches header functions in trees with C++; C++ edges to one external may share an `edge_key`; C++ no longer writes the receiver value `declared_type`.
- **More calls are reported**: Clojure, OCaml and R report the calls they cannot bind; Scala and Groovy constructions are `instantiates` edges; Java and PHP report every `new`.
- **A Go method outside its type's file joins its type**, which moves `dispatches_to` edges.
- **`Edge.resolved_by` is a field** (Python API; the JSON is unchanged); library-name lists were checked against the language references; more symbols carry `qualified_name` with no id change (Perl, C++, Clojure, Elixir, Groovy, Objective-C, OCaml, Scala, Swift), and a Lua call names the function that contains it.

#### Entry kinds (ADR-0063)

- **Manifest executables are kind `package_executable`**: npm `bin`, Cargo `[[bin]]`, `[project.scripts]`.
- **Server app objects (Flask, FastAPI, Tornado) and Verilog top modules are kind `hosted_application`**, ranked with routes; Swift `ParsableCommand` types are `cli_command`.

#### Node ids, names and kinds

- **Many node ids are respelled; their stable ids are not**: Rust and Perl members (`A..run`), Tcl, Julia, Robot, Maven, reStructuredText, tsconfig entries, linker stand-ins.
- **Linker stand-ins are named `<role>:<name>`** (`message_sender:ping`); the bare name is in `meta`, and `fingerprint` values carry the `hgstandinfp1:` label. An npm package stand-in's `path` is `<external>`.
- **A Scala anonymous class that declares a method is a `class` node** (`Dec.emap.new Decoder`), so its methods are tied to the methods they override; those methods' ids change.
- **Every file node's `name` is its repo-relative path**; a Vue or Svelte component's file node is `vue:` / `svelte:`, also when only its script was read.
- **Member names include their element** in Vue, Svelte and Astro (`button:v-on:click`); a go-swagger route marker is named by its route (`GET /alerts`), its handler in `meta.handler_name`; a build target's node id starts with its language; V methods are named `Type.method`.
- **Some node kinds are corrected**: Gleam custom types are `type` and aliases `type_alias`; Elm type aliases are `type_alias`; Odin and V structs and unions are `struct` and `union`; a V function with a receiver is `method`.
- **C-family parameter entries carry `declarator`**: the pointer, reference and array marks.

### Added

#### Type-checker backends

- **TypeScript and JavaScript (`scip-typescript`, on by default when installed).** The TypeScript compiler, through scip-typescript 0.4.0, runs beside the tree-sitter analyzer and adds the calls, references, `implements`, `extends` and `overrides` edges it resolves between the repository's declarations (on nest: 1,720 calls, 9,633 references). A call the analyzer left unresolved is answered at its callee's name. It executes nothing from the analysed repository and writes nothing into it, so it needs no asking: install `hypergumbo[scip-typescript]` and the indexer. Without the indexer it is skipped silently (the map's `skipped_passes` says why); `--backend scip-typescript` requires it and prints the install steps. Turn it off with `HYPERGUMBO_SCIP_TYPESCRIPT=0`, `[backends] scip_typescript = false` or `--backend tree-sitter`. A call into a library or a dependency is not an edge.
- **Java and Kotlin (`scip-java`, opt-in).** The compilers, through scip-java 0.14.2, add type-resolved calls (a construction reaches the constructor it selects), references and inheritance edges (on okhttp: 14,142 calls, 27,720 references). It **runs the analysed project's Maven or Gradle build**, which downloads what it declares, so it is enabled only by `--backend scip-java`, `HYPERGUMBO_SCIP_JAVA=1` or `hypergumbo trust-backend scip-java <repo>`, never by a config file; a grant is revoked when any build file in the tree changes. A build that fails in part still yields what compiled. Install `hypergumbo[scip-java]` and the Coursier launcher; a run without them prints the steps. Scala is not covered.

#### Calls

- **Overloads are chosen by the arguments a call writes, and a choice they leave open is unresolved** (Java, Kotlin, C#, Swift, Scala). The pick among overloads that took the argument count equally was the one declared last. Analyzers now state each argument (a literal's type, a declared type, a cast, a lambda, Swift labels and closures), the shared pass drops an overload only on a definite mismatch, and a remaining tie lists its `candidates`. On jedis 7,096 calls moved to another overload and 604 became unresolved; a jedis survey takes about 14% longer.
- **A call on another call's result is typed from that call's declared return type** (Java, Kotlin, C#, Rust): `val call = client.newCall(request); call.execute()`, `builder().nodes(..).clientConfig(..)`. Resolved call pairs: jedis 38,799 → 40,898, okhttp 18,691 → 19,516, diesel 7,300 → 7,907. Rust unwraps nothing (`Result`, `Option`, `?`, `.await`), and a Rust method call never binds a function that takes no `self`. Not typed: a library callee, a callee with no declared return type (Kotlin `= apply { }`), a generic return in Java and Kotlin. In C# and Rust a type-parameter return (`fn get<T>() -> T`) is looked up as a repository type of that name.
- **Scala**: a case class beside its companion, a summoner (`Traverse[List].traverse(..)`) and a curried call type their result. Not built: the shared pass still prefers an overload that needs no default argument, and does not offer an inherited overload beside a type's own.
- **Swift**: a call on a value of protocol type binds the requirement, which dispatches to the default implementation an extension supplies, so such a default leaves the `dead-code-maybe` list. `super.init(..)` and `self.init(..)` reach an initializer of another file when exactly one Swift could run there takes the call. More calls are read: around a trailing closure, on a generic or nested type, `Self.f()`, on a metatype. Swift Testing `@Test` functions are tests. Known wrong: a String literal against an `Int` parameter beside a disfavoured overload binds the `Int` one.
- **A C# null-conditional call (`a?.M()`) is a call**; it made no edge.
- **An unresolved call says what it was left among**: where a lookup refused to choose among several declarations of a name, the edge lists them in `meta.candidates` (at most eight, with `candidates_cut`); an edge with no list means no lookup refused one. This includes a C++ call several overloads of its own file can take, which was bound to the first and marked ambiguous. The lists change no call target.

#### Constructions

- **A construction says both which type it makes and which constructor it runs** (C++, Kotlin, Swift, C#, Ruby, F#): an `instantiates` edge to the type, and a `calls` edge marked `call_construct: constructor` to the constructor, when exactly one declared constructor takes the call. C++ chooses by argument count; Kotlin by count, then the types and names written; Swift by labels and count; C# by the arguments; a Ruby `X.new` runs its own `initialize` or the one an ancestor declares; in F# the edge goes to an additional `new(...)` constructor. C++, Kotlin and Swift constructions gain their constructor (okhttp: 3,328 constructions; swift-nio: 5,954 sites); C#, Ruby and F# constructions, which landed on the constructor alone, gain the type (Polly: 1,372 type edges).
- **Where no single constructor is chosen**, a C++ construction reaches every constructor of the class, as before (a one-argument call may be a copy), and a Kotlin or Swift construction keeps the edge to the type alone: several constructors could take it, a Kotlin `operator fun invoke` could, or a Swift initializer the source does not show could run (the memberwise one, one inherited from a library class, one a macro or library protocol supplies). A C++ constructor no construction can call is a dead-code candidate again. Known limit: 81 Swift constructions that an earlier in-file reading bound now reach only the type, 57 of them because a typealias of two protocols is not yet followed.
- **More constructions are recorded**: a Rust struct expression (one of an imported type is left unresolved); a Dart call of a class; a library type's construction in JavaScript, TypeScript and C# (`new Map()`, `new List<int>()`), as an unresolved `instantiates` edge. A C# generic or namespace-qualified construction (`new Box<int>(3)`) now reaches `Box`'s constructor.

#### Entry points

- **JavaScript and TypeScript**: Express, Koa, Fastify and hapi middleware; CLI actions; Electron IPC handlers and preload scripts (`electron_preload`); Socket.IO handlers, also without Express.
- **Go**: CLI commands, middleware and cron jobs.
- **Python**: handlers passed to library calls; Click, Typer and Ariadne decorators, matched by their maker; Flask-RESTful error-handler subclasses.
- **Ruby**: handlers named by symbol or class; Thor commands and dry-cli `#call` methods; dry-cli and Commander are detected; Sidekiq workers are tasks.
- **Elixir**: modules using OTP, Oban or Phoenix; plugs, sockets and fallback controllers.
- **Scala and Kotlin**: Scala `@main`, `App` and `IOApp.Simple`, and Kotlin `@JvmStatic main`, start programs; Ktor modules are hosted applications; Play CSRF error handlers are error-handler entries.
- **Swift**: SwiftUI, UIKit and AppKit apps; Argument Parser commands; Vapor WebSocket handlers, and Vapor `use:` handlers get callers.
- **PHP**: Slim error-handler subclasses, Laravel queued jobs, PHPUnit tests.
- **Also**: Yesod, Lapis, Shiny, Plumber and Saturn applications; C# and Rust tests; WGSL shaders.

#### `verify-claims` and I/O boundaries

- **Request data is followed in Flask views, Django function views and `http.server` handlers**: a request value that reaches a subprocess or a file write reads `violated` instead of `inconclusive`. Not seeded: Django class-based views, Flask URL variables, FastAPI, aiohttp, Tornado, Starlette.
- **Database calls are I/O**: Spring Data repository methods (`save`, `findAll`, …) in Java and Kotlin, and Rails ActiveRecord model calls (`User.find`, `User.where`; lazy relation builders are `db_compose`), through community overlays loaded by default (`--no-default-overlays` turns them off). A query method the application declares on its own interface (`findByLastName`) is not covered.
- **Go `io.ReadAll`, `io.ReadFull` and `io.Copy` take their boundary from the reader they drain**: an HTTP response body is network input, a child's stdout pipe is process input, and a file or in-memory reader is not untrusted input; Rust `Command::new(..).spawn()?` types its result as `std::process::Child`, so its output is a taint source.
- **Every command reads the same I/O catalogues**: `slice --io-boundary`, `io-boundaries`, `verify-claims` and the self-claims coverage guard all load your overlays (`io_primitives.d`, `config.toml`, an opted-in `.hypergumbo.toml`, a claims file's overlays, `--io-primitives`), and `slice` gains `--io-primitives`, `--no-default-overlays` and `--in-repo-catalogues`. A call is judged by the catalogue of the language it calls into (a Python call into a C library by the C catalogue), taint flow treats an overlay's primitives as I/O too, and an overlay may declare `language: typescript`.
- **`io-boundaries` and `verify-claims` agree, and say so where they ask different questions** (envelope schema 2.6): `verify-claims` checks `external_potential` claims against the chains `io-boundaries` lists; an unclassified C/C++ call is listed under each header it may come from, not under an opaque `module-set-…` handle; a dependency a Go or JavaScript manifest declares is reported as untraced dependency source. A chain only a community catalogue row classified carries `unvouched`, `verify-claims` says whether no row or only a community row classified a module, and the repository's own unresolved modules are listed under `untraced_modules.first_party`, apart from unknown I/O.
- **A pyproject dependency that installs a standard-library name** (the `dataclasses` backport) makes its import `direct`, and its declaration node carries `shadows_stdlib_module`.

#### History (`hypergumbo jank`, ADR-0065)

- **`hypergumbo jank` shows where and when code was reworked rather than written**: churn per package and quarter, month or release, normalised by each package's size at the time, with new code and deleted files apart. Mechanical commits and generated or vendored paths are left out and listed; no author names are read.
- **With a survey, each file's complexity, readability, callers and untested functions sit beside its churn.**
- **A bare repository you name is read**; a partial clone whose history git cannot read gets an explanation and a `git fetch --refetch --no-filter` command, for a clone whose remotes you trust (exit 2). Nothing from the repository's configuration is quoted, and control characters in what `jank` prints are shown as text.

#### Output and configuration

- **`survey --reproducible` writes byte-identical output for one tree at one path**: timestamps are `SOURCE_DATE_EPOCH` (else the epoch) and `--gzip` output carries no timestamp; marked by `reproducibility_context.byte_reproducible`. The default output is unchanged.
- **`test_input_dirs` in `.hypergumbo.toml`** declares directories only tests read; every command treats them as test code.
- **Sketch lists agent instruction files (`AGENTS.md`, `CLAUDE.md`, …) and never prints their text**; `explain` holds their source back.
- **`analysis_runs[].non_id_edge_endpoints`** counts edge endpoints that are not node ids.
- **Haskell symbols carry module-qualified names**, and an instance records its class; Scala records dotted parent types; R and F# calls are recorded as usage contexts.
- **Templates**: Blade `@include` and `<x-component>` tags link templates and components; Glimmer `<Foo>` tags emit import edges.
- **Framework pattern files**: usage rows decide which calls analyzers record, and rows gain `adopts:` for modules a type takes in with `use` or `include`.

### Changed

#### `dead-code-maybe`

- **0.4.0 withholds callables of languages lacking call edges**; functions held as values are no longer dead code.
- **0.5.0 no longer reads an unresolved call as no call**: a function reached only through one is listed in `unresolved_call_withheld`.
- **0.6.0 shows its list most confident first**: each candidate names what it hangs off (`hangs_off`) and how often its name is written elsewhere (`name_mentions`); roots come first. Code only withheld code reaches is withheld with it (`withheld_reached_from_withheld`), and a call tied among one function's overloads no longer counts as a possible call of every namesake.
- **0.7.0 no longer lists a member the language runs by itself on a constructed type**: a C++ destructor, operator or conversion function, a Rust method that takes `self` in an `impl` of a standard-library or other-crate trait (`Drop`, `Debug`). Such a member of a type nothing constructs is still listed, and so is a Rust trait function without a receiver (`From::from`, `Default::default`).
- **Four more kinds of function are marked exported, and it no longer lists them or what they reach**: a Scala `def` unless it or a type around it is `private` or `protected`, or it is local; a Solidity `external` or `public` function and a library's `internal` function; a C++ or CUDA function defined `extern "C"`; a C or C++ function declared with an export macro.
- **It walks from every entry point above the rank floor**, not the capped list the overview shows, and reaches every overload a call was left tied among.
- **`--exclude-annotated` no longer hides Swift code behind the language's own attributes** (`@inlinable`, `@available`); a macro, a property wrapper, `@objc`, `@IBAction` and `@main` still exclude.

#### Calls and types

- **A Swift conformance written on an extension is the type's**, so inheritance, protocol-witness dispatch and protocol-extension calls follow it.
- **The SCIP backends make one edge per implementation relationship**: a method implementing or overriding another is `overrides` (it was `implements` plus a `references`), and a type extending its own kind is `extends`. With scip-python and scip-typescript, a type's `extends B` / `implements I` is part of that edge, no longer a second `references` edge, so reference counts fall.
- **Constructions change edge kind**: a Rust tuple-struct or variant construction (`Wrapper(x)`, `Shape::Square(2)`, also inside a macro body) is an `instantiates` edge, where it was `calls`, and a variant construction also references the variant; a Ruby `Pathname.new(p)` of a library is an unresolved `instantiates` edge (confidence 0.50 → 0.95), where it was `calls`. Kotlin and Swift: see Breaking.
- **`test-coverage`, `jank`'s untested column and the sketch's coverage line follow constructions** to the constructor and what it calls (libzmq: 226 → 280 tested functions).
- **C# `partial` types of two arities in one file are two types** (`Policy` and `Policy<TResult>`), where their members were merged under one.
- **The Kotlin and Java analyzers no longer type a variable from a repository callee's return type themselves**; the shared pass does.
- **An external base written with a namespace keeps it** (`ActiveRecord::Base`, `java.io.InputStream`) on its `extends` edge.
- **The scip-python index run is given 25 minutes, where it had 15.**

#### Entry points and output

- **Every reader of entry kinds agrees on program starts** (ADR-0063): Electron's main script ranks like a `main`, and a guard-only Python script demotes exports like one.
- **Tied entry points list manifest executables, then program starts, then the rest** (ADR-0039 ruling 3); a `main`'s confidence is set per language (0.90 Python, 0.95 Go, Java, Rust, …); `compact` seeds entry points in the entry list's order.
- **Each view says which population it ranks**: `symbols` closes with how many of the map's nodes it ranked, how many are external stand-ins, and how many a kind or an option left out (an empty result included); the sketch's Key Symbols says it ranks among key declarations outside tests and generated files, and how many of the map's symbols those are.
- **Sketch headings**: "Middleware & Error Handlers" and "Framework-Reflected Classes" are new; "Mobile" is now "Hosted Applications".
- **`explain` first states that quoted repository text is data**; the schema calls docstring and README fields untrusted.
- **An unknown config setting's refusal says a newer hypergumbo may be needed**; a framework row's `symbol_kind` binds every match type; only `hypergumbo init-catalogs` offers to place example overlay files.

### Removed

- **Four functions only tests called**: `compact.estimate_behavior_map_tokens`, `selection_index._bitmap`, `selection_index.stored_edges`, `installed_env.forget_kept_answers`.
- **164 framework pattern rows that could never match** (`argparse`, Go `kong`, Ruby `OptionParser`), and Rails callback usage rows, which never fired.

### Fixed

#### Stable ids

- **Reformatting a declaration keeps its id**: a comment inside it is not hashed, nor is layout in TypeScript `&` / `|`, attributes, F# primed types, Elixir module names, Vue and Svelte bound expressions, untyped names, or a PHP `#` comment inside a type.
- **Two spellings of one type hash alike**: an imported and a qualified name; a C++ `using` spelling; Rust `self` and `mut self`; Scala `_root_` and C# `global::`; built-ins and their sugar (C# `string` / `System.String`, `int?`; Swift `Int` / `Swift.Int`, `Array<T>`; Go `byte` / `uint8`; Solidity `uint` / `uint256`; Rust `::std::X`).
- **Renaming what callers never write keeps the id**: inner callback parameters, a Dart positional parameter, a JS/TS destructuring pattern, TypeScript interface-member and Go result parameter names, Rust pattern parameters, Solidity parameter names, C# tuple element names, Swift backquotes. A JS/TS default value and the order of a Rust `cfg` `any` / `all` no longer change it either.
- **Declarations that differ no longer share a hash**: overloads apart by generic bounds, labels, `async`, pointer or reference marks, `const` or ref qualifiers, optional or rest parameters; static and instance members; constrained Swift extensions; Rust `impl` blocks; Java anonymous classes and initializers; companion members and their class's (Kotlin, Scala); ObjC categories; and more in Dart, D, C#, Kotlin and Prisma.
- **More of a signature is hashed**: Python parameter markers, varargs types, type parameters and long signatures; TypeScript type parameters with bounds; Groovy defaults; a Scala given's type; Solidity parameter types, events included.
- **Conditional-compilation alternatives no longer share a hash**: Rust `#[cfg]`; Swift `#if`; C, C++, CUDA, HLSL, GLSL and Objective-C preprocessor branches (not include guards); `#if` / `version` / `when` in C#, D, Nim and Pascal. Branch arms and blocks label what they declare (Java, Swift, Python, JS/TS, Blade, Twig).
- **Same-named locals of different functions no longer share a hash** (Kotlin, Python, Scala, Dart, PHP, JS/TS, C++, HLSL), and members carry their real owner (Vue and Svelte script members, Groovy records, Python defs under `if` or `try` in a class, Dart enum and extension members, Go generic receivers, C++ specialisations).
- **Names are read as declared**: Swift names with `$`, C typedefs, CUDA functions, Julia `struct A{T} <: B`, Haskell instances, Agda multi-name signatures, Handlebars blocks, dotted pyproject dependencies. Nine analyzers hash the kind they report (Fennel, Gleam, Hack, Haxe, Janet, Odin, Prisma, Tcl, V).
- **C-family stable ids no longer depend on thread timing.**

#### Node ids

- **No two nodes share an id**: same-line twins (`T.init@15`) in Swift, Nix, Vue and 74 more analyzers; Vue nested templates; repeated Svelte events and Make targets; event and message stand-ins. A node id's name slot is its sanitized name, optionally plus `@<column>`; the validator reports a mismatch.
- **No id slot is empty, holds a newline, or is broken by a colon in a name** (`mouse:up`, BibTeX keys, Blade views); every analysis run id has the `uuid:` prefix; a C or C++ library function is one node.

#### Calls and edges

- **Namesakes no longer bind by file read order**: a name several declarations hold stays unresolved, a call prefers its own file's declaration in every language, and eleven more analyzers refuse to guess; a name one declaration holds binds only as a last resort in JS/TS and Rust (`resolved_by: name`); Haskell, Gleam, Solidity and Starlark imports choose among namesakes; Circom no longer picks among duplicate templates; a Tcl proc, Pascal routine or assembly label several files declare binds in the caller's own file, or not at all.
- **Types and imports keep to their scope**: a type name means the declaration the file's imports reach (C#, JS/TS, Rust); an imported function binds through its import, barrel files and `pub use` followed; variable types and function-local imports no longer leak to other functions (eleven languages; Rust `use`; Python, Scala and Elixir imports).
- **Receivers are typed from what the code states**: a Python receiver annotated `Any`, or a bare `Final` or `ClassVar`, is not typed as that form; Python method-call recovery no longer guesses a constructed class where the code says what the receiver holds; a Rust smart pointer or lock guard (`Arc<T>`, `MutexGuard<'_, T>`) reaches the inner type's method; a C# call returning `Task<T>` with no `await` types its result as the task, not `T`; a name bound once to a function (JS/TS `const h = target`, Python) reaches the function.
- **Per language**: Dart calls follow Dart's scoping rules and inherit through mixins; QML calls, signal emits and handlers; CMake calls and `include` / `add_subdirectory`; SQL triggers, views and function bodies; Make `$(call)` and later-defined prerequisites; VHDL instances, functions and procedures; Twig macro calls; C# delegate fields and extension methods; C++ out-of-class methods and constructors through base and member construction; Scala class-body calls; Rust per-Cargo-target crates; JS/TS CommonJS classes; Tcl namespaces; Robot `Resource` imports; Objective-C keyword sends; Ruby namespaced class methods; Swift backquoted declarations; Elixir Kernel helpers; V selector calls; a Go attribute read inside a function that shares its name with a method of the same file is credited to the function, not the file. The validator reports a resolved call with no resolution mark.
- **Linkers**: IPC and WebSocket channels reach their handlers; a handler name binds same-language code, and a framework's call rows match only calls written in its language; an OpenAPI document alone yields operations; N-API registrations link every target; Java method references and annotations bind only what the file's imports make visible (Spring's `@Service` no longer attaches to a project class `Service`); the Solidity ABI linker binds a JS/TS call only through a contract receiver (openzeppelin: 6,690 → 689 edges).
- **An edge standing for several call sites no longer speaks for one of them**: per-site facts are kept per site, two backends on one line are one site, and an unresolved call record whose target another backend or the analyzer already reaches is marked answered (`consumed_by`), so a two-backend run marks what a one-backend run marks.
- **Edges end where they should**: on a real node or stand-in (LaTeX and eleven more analyzers; an unresolved name gets its own stand-in in thirteen languages); endpoints are valid ids (Bash, Bazel, Terraform, Ansible, Rust attributes); imports reach the imported file (proto, Thrift, Make, requirements, Terraform, `require_relative`), and phantom file nodes are gone; component imports resolve on Svelte-only and Astro-only projects; type aliases and template members join their file's containment tree; every slice edge has both endpoints in the slice.
- **Output is the same from run to run**: node and edge order and a node's `concepts` no longer depend on thread timing or hash seed; DI edges carry the highest-confidence binding, and FFI edges keep one order.
- **A shell reserved word (`do`, `done`, `while`) is never a launched program** in `io-boundaries`.
- **A C# `new X()` lands on a type named `X` of the arity it writes**: not on a property, field or method named `X` (Polly: 152 constructions landed on a property), and not on a generic `X<T>` beside a non-generic `X`, whose constructor it ran (Polly: 161 constructions, which typed 108 `.Build()` calls on the wrong builder).

#### Entry points and claims

- **A `main` no longer hides application objects in its file**, follows its language's rule in Go, Erlang and Haskell, and `slice --entry auto` picks the Go `main` that builds the module's binary.
- **Test, example and vendored entry points no longer demote library exports**; a tests-only library keeps its connectivity entry points; a checkout under `test/` or `fixtures/` keeps linker output.
- **Duplicate routes keep the production one**; a bare `createServer` is an HTTP server only when imported from `http`; class test methods and Falcon responders are detected; Fastify websocket routes record their transport; sketch spreads tied Entry Points lines across files and keeps one line per kind.
- **`verify-claims`**: a secret that may leave through an alias (a copy, pointer, captured variable or returned name) is `inconclusive`, not confirmed; closures that run later (`lambda`, Go `defer` and goroutines, `atexit`) are followed; request-parameter seeding survives a colon in a file path.

#### Symbols and files read

- **More files are read as their own language**: EEx, HEEx, LEEx, FreeMarker, Velocity, JSP and Jinja templates; Babashka `.bb` scripts as Clojure. BitBake no longer parses C, PHP or assembler `.inc` files.
- **More symbols, read as written**: C++ unions and members under `#if` (a forward declaration is no class, and a C or CUDA macro call no prototype); Python class bases and decorators, Scala operators and spaced Ruby class paths as written; Java annotation types; Kotlin constructor properties; Groovy constructors, traits and closures; Scala anonymous givens; C# delegates and local functions; PHP promoted properties and enum cases; Dart operators and factories; Haskell newtypes; Julia parametric structs; JS/TS object-literal functions and anonymous default exports.
- **Files that declare nothing keep their calls and imports** (Ruby, Go, Kotlin, C#: an RSpec spec, a Go registration file, a top-level `Program.cs`), and count as analysed.
- **Also**: Vue 3.4 shorthand directives are read one by one; assembly labels named by `global`, `.globl` or `cglobal` are exported; same-named local functions of one class get separate SCIP nodes; an analyzer called directly reads files in sorted order, as a run does.

### Security

- **An analysed repository cannot make `git` start a program.** A tree shipping its own `.git` could: configured as a partial clone, its `upload-pack` ran on `hypergumbo sketch`, and `core.fsmonitor`, hooks, a signature program and a clean filter were reachable. Every git launch now goes through one wrapper: git is found outside the repository, started in the filesystem root, given no input, refused every transport, and the settings and `GIT_*` variables that start a program are overridden or dropped.
- **An in-repo catalogue's committed or modified state is read without `git status`**, whose clean filter the repository chooses, from the index, the `HEAD` tree and a hash of the file. A catalogue reached through a symbolic link takes the weaker state of the link and its target, and one that differs from its committed blob only by an LFS or end-of-line conversion reads as modified.
- **Backend tools are found only outside the analysed repository.** A `rust-toolchain.toml` in the repository chose which program `rust-analyzer --version` ran on every survey. The probes and index runs of rust-analyzer, scip-python, scip-java and scip-typescript, and the gitleaks scan, now use only `PATH` entries outside the repository, and a tool found only inside it is reported as refused, not missing. rust-analyzer's availability is therefore the answer for your default toolchain, whatever the repository pins. An activated virtual environment is still used by scip-python.
- **Analysing a subdirectory keeps the whole repository's programs out**: the repository is the nearest directory holding `.git` at or above the one named (never your home directory or above), declared before anything starts.
- **When git cannot answer, the run says so**: a version-manager shim (asdf, mise) that refuses outside the project no longer makes a survey analyse ignored files without a word, and `jank` exits 2 with git's reason. Set a global version or put a real git on `PATH`.
- **Not closed, and said so in `SECURITY.md`**: scip-python, once you turn it on, starts pip and python inside the project; a submodule, or a subdirectory with its own `.git`, treats what is around it as outside; `install-* --check` and `add-extras` know no repository root.

### Development tools and CI

#### Test runs

- **`smart-test` selects less and finds failures sooner**: it reads a stored copy of the analysis graph (14 s where an analysis took 345 s), skips tests no changed statement reaches, and runs the cheapest test files first (the median share of a red run's time before its first failure falls from 67% to 8%). Tests coverage cannot speak for are always kept.
- **A local rerun skips test files a recorded run vouches for** (the pass cache; `--no-pass-cache` turns it off): an unchanged rerun takes 13 s against 411 s. The coverage gate is lent the skipped files' lines, so it cannot pass on a skip. CI runs every selected file.
- **`smart-test --help` prints its own switches**; killing a run ends its pytest; a refused second run names who holds the lock; a run's record says whether it went to its end and what tree it started on.
- **`scripts/prepr` runs the pre-PR checks in order and ends on one verdict** (`DONE`, `PARTIAL`, `STOP`, `FAILED`, `REFUSED`; exit 0 means `DONE` only). The two-minute checks that can stop a run come first, and the verdict names every long step that did not run. `PREPR_FINAL=1` adds per-package coverage and `scripts/typed-self-map`, the scheduled suite's self-map gates as one command. While it runs, test runs in other worktrees wait for it. After a late stop fixed in test files alone, `PREPR_RERUN=<the earlier log directory>` reruns only what those files can affect, checks that claim, and ends `PARTIAL` (exit 3).
- **`scripts/check-package-coverage` gives each run a directory of its own**, accepts full package names, and names the accepted ones for an unknown name (exit 2).
- **`scripts/measure-arms` measures an analyzer change on real trees**: resolved call sites gained, lost and re-pointed between two arms, with stratified samples and a blind judge packet with planted controls.
- **`coverage-select statement-bar` and `budget-report`** report the selector's record and a test cut's cost; `scripts/cycle-log` logs merge cycle times and test volume.

#### Tests

- **One call-resolution program is pinned cell by cell in 17 languages**, in two file layouts.
- **Tests no longer leak environment variables or temporary `PATH` directories** to later tests, two test directories can no longer hold modules of one name, and the `auto-pr` helper tests run in a directory of their own.
- **Flaky tests fixed**: a process reaped between two reads of `/proc`, and a per-thread cache entry left by the test before.

#### Scheduled runs, checks and release

- **Scheduled runs publish a step-by-step verdict**, which README badges and session start read; `auto-pr` stops merging while the full suite is red unless a commit carries `Fixes-scheduled-run: <step>`, and `release-check` fails while it is red.
- **`ci-debug trace` names the commits and PRs behind a red scheduled run**; `ci-debug pipelines` saves Woodpecker's pipeline records.
- **A CI job runs the real scip-java against the backend's recording** when the backend changes, and weekly once the `scip-java-weekly` cron is added in the Woodpecker settings.
- **A merge is pinned to the commit its CI poll passed on** (GitHub backend), so a commit pushed during the poll is never merged on another commit's green.
- **Forge tokens no longer appear on git or curl command lines.**
- **mypy rejects a hand-built node id**, and `check-id-construction` follows edge endpoints through parameters, helpers and registries.
- **Smaller fixes**: pre-commit checks line citations and entry-kind drift; `release-check` runs the release workflow's gates; session hooks no longer time out on large transcripts, and a reminder for the comment-history round runs on the concept audit's cadence; `auto-pr` refuses a linked worktree; `check-io-allowlist --update` rewrites only changed entries; `agent-notes` refuses empty text.

### Documentation

- **ADR-0064** (shared call resolution, and the construction edge shape) and [audit 0030](docs/audits/0030-call-target-resolution.md), how a call's target was chosen; ADR-0006 amended: variable types are scoped to their function.
- **Audits [0031](docs/audits/0031-receiver-facts.md)** (what a call record says about its receiver), **[0032](docs/audits/0032-scip-typescript-site-resolution.md)** (how precisely scip-typescript's answers replace unresolved calls) **and [0033](docs/audits/0033-instantiates.md)** (what `instantiates` means, and who reads it).
- **ADR-0063** (entry kinds and roles) and [audit 0027](docs/audits/0027-entry-point-kinds.md); ADR-0039 ruling 3 and ADR-0017 §7b amended.
- **ADR-0065** (`jank`). **ADR-0036 Ruling 1 amended**: a name slot may end `@<column>` and is never empty; ADR-0034 accepts the `wasm` language slot.
- **The spec lists the facts left out of stable ids**, states the schema versions the code has, and states the 0.x version rule (Appendix A).
- **`docs/VERIFY-CLAIMS-SCOPE.md`** lists the alias and closure forms followed and not.
- **Comments and docstrings in 137 files state present rules, not history**, and three staleness audits correct the claims found false about the code; module docstrings: 101 corrected, 46 extended.
- **Audits 0028 and 0029 record the verdicts on the deleted framework rows.**
- **Also**: the full suite's schedule (01:00, 09:00, 21:00 UTC); a token rotation procedure (`docs/sops/TOKEN_ROTATION_SOP.md`); a playbook for rewriting history in comments.

## [10.0.0] - 2026-11-16

### Summary

- **Imports of your own code reach their source**, not a third-party stand-in, in npm workspaces, Rust, Python, console scripts and Puppet.
- **Fewer wrong call edges**: same-named code stays apart; functions passed as values count as used.
- **Every command agrees on what is test code**: ripgrep's dead-code candidates fall 817 → 383.
- **`verify-claims` confirms only what it checked**, and each outcome has its own exit code.
- **Identity values name their scheme** (`hgstableid15:`); some `stable_id` digests changed.
- **Sketch uses its token budget better**: each section keeps its share, and a route or duplicate file is shown once.
- **Every pass that ran is reported**, and one that found nothing says why.
- **Safer on your machine**: git-ignored untracked files are skipped, no model is downloaded during analysis, and a secret scan that did not run says so.

### Breaking and contract changes

- **Behavior map `SCHEMA_VERSION` 0.20.15 → 0.21.0**: a C/C++ module slot naming several headers points into the new top-level `module_sets` table.
- **`stable_id_scheme` v9 → v15**: BitBake, SCIP-only, `@hg:route`, some C/C++ external symbols, every async function, and part of sixteen analyzers' symbols get new digests (spec: "`stable_id_scheme` version history").
- **Identity values carry their scheme's label**: `hgstableid15:`, `hgshapeid4:`, `hgrepofp3:`; `shape_id_scheme` v3 → v4 and `repo_fingerprint_scheme` v2 → v3 change the label only.
- **`verify-claims` exit codes: bad input is 2, inconclusive is 4 (was 2).** Some malformed claims, maps and taint catalogues that loaded before are refused.
- **`verify-claims --json` 2.6 → 3.1**: walk verdicts `confirmed` / `unconfirmed` become `reached` / `refuted`; command-line arguments are `untrusted_input`, counted only when a claim sets `include_command_line: true`.
- **`io-boundaries --json` 2.4 → 2.5**: Unix-domain sockets are IPC, not network (ADR-0050 §1): a server is `ipc_listen`, its reads and writes `ipc_recv` / `ipc_send`.
- **`validation_report` 0.4 → 0.5** adds `name_slot_stats`.
- **Files git ignores and does not track are not analysed** (ADR-0004 point 9), ignored generated source included; committed files and `--trace-deps` dependencies are unaffected. The run names what it left out, also in `supply_chain_summary.vcs_ignored_skipped`. There is no opt-out.
- **Sketch never downloads an embedding model**: run `hypergumbo install-embeddings` to use one.
- **A catalogue file with a key nothing reads is refused**, naming the key.
- **Community catalogue overlays cannot mark a call as not I/O**, and their `trusted` sinks are withheld (ADR-0061 rulings 1–2). A catalogue named on the command line counts as your own.
- **Route markers have `language: null`**; read `Symbol.host_language` (ADR-0031). Route ids are unchanged, and `dead-code-maybe` no longer lists markers.
- **Node ids name their symbol's own kind** in BitBake, Robot, Twig, CUDA, Android manifests, `package.json` exports, nine smaller analyzers and ten linkers.
- **Symbol kinds and names**: a Rust module-level `const` is kind `const`; a Python nested class's `qualified_name` names its enclosing classes; Agda `module _` is no longer a symbol.
- **Taint: a child process's exit status is no longer a source** (ADR-0049).
- **`confidence_source` drops `composite`**, which nothing produced.
- **A `calls` edge's `src` is the calling code unit** (ADR-0023); output is unchanged.
- **Budget tiers (`survey.4k.json`, …) slim every section, not only nodes**: `limits` records are grouped by reason, long lists are cut with a `_total` beside them, and edges and entry points keep core fields.

### Added

- **New symbols**: Swift initialisers, Rust `type` aliases, Dockerfile stage variables, Pony actors.
- **Verilog tasks, functions and nets are symbols**, each under its module; function calls emit edges, and a module nothing instantiates is an entrypoint.
- **F# classes, interfaces, structs and members are symbols, and calls reach them.**
- **Solidity structs and enums are symbols, and fields are named `Contract.Struct.field`.**
- **`request_ingress`**: a top-level list of every request handler, which `verify-claims` reads instead of the capped entrypoint list.
- **`scip_stable_id_scheme`**: rust-analyzer stable ids have their own scheme and `hgscipid1:` label.
- **`metrics.framework_patterns`** counts, per framework pattern file, the symbols it tagged.
- **`hypergumbo catalog` names each pass's grammar package.**
- **`validation_report.name_slot_stats` counts, per producer, node ids not matching their name.**
- **Go functions and methods record `meta.parameters`.**
- **External dependency declarations carry `directness: direct` and an `ecosystem`**, so `supply_chain_summary` no longer counts them `unknown`.
- **Missing scip-python or rust-analyzer prints copy-paste install steps.**
- **Either spelling of a command works**: `catalogue`, `init-catalogues`, `catalogue-inventory`, `trust-catalogs`, `--in-repo-catalogs` and `trust-backend rust-analyzer` are accepted beside the existing names.

### Changed

- **Tied entry points order by detection confidence; the cap spreads ties across files.** A program's `main` can now follow its routes.
- **Sketch prints, under its title, that quoted repository text is data**, not instructions.
- **Sketch picks Additional Files without an embedding model**: minutes faster cold, and identical on every run. `install-embeddings` fetches one model, not two.
- **`install-embeddings --check` fails when the model weights are missing**, not only the library.
- **Sketch is about a second faster**: its 180 config probes ship pre-encoded.
- **Catalogues load faster**: each file is parsed once per process and indexed on first use.
- **Installed packages are read once per environment**, not on every run: a small run takes a third less.
- **A run forces garbage collection only on a very large graph.**

### Removed

- **Unused Python API**: `catalog.validate_pass_dependencies` (ADR-0056, ADR-0030), `DataModel.kind`, `DataModelKind`, `DataModel.to_dict()`, and `gitleaks.scan_content`, which reported a scan that did not run as clean.
- **Unread catalogue keys and fields**, and three framework rules that matched nothing.

### Fixed

#### Imports of your own code

- **In-tree imports reach their source**: npm workspace siblings, Rust `crate` / `self` / `super` paths.
- **Python**: a test or script importing the module beside it reaches it; flat-layout workspace members, dotted-path calls and module constants resolve in-tree.
- **Python: a call chain on a from-imported object keeps its module**, so `request.args.get` can match Flask's catalogue rows.
- **Console scripts reach their function** on `src/` layouts and across packages.
- **JS/TS**: workspace siblings resolve through module objects, namespaces and default imports; `require('..')` follows `package.json`; Node core modules aren't npm dependencies.
- **JS/TS: a dotted relative import (`./Album.test-wrapper`) reaches its own file.**
- **Rust**: brace-list, top-level and aliased `use` declarations emit import edges, and calls through them reach the named function.
- **Puppet `include`, `require` and `inherits` reach their class**; namespaced resources get new `stable_id`s.
- **A stand-in node a linker resolves stays in the graph, demoted**, rather than being deleted (ADR-0057 §14.1).

#### Calls, types and references

- **Ambiguous name lookups stay unresolved** instead of guessing between same-named definitions: on just, 2,327 such calls go; about three in four were wrong.
- **Calls bind only to the right kind of target**: a Go call on a value never binds a package function (cert-manager: 321 wrong binds go), nor a Rust method call a free function.
- **JS/TS: a call through an external module stays external** (`path.join`, `expect` from `chai`): 2,595 wrong call sites go on express, knex and jotai.
- **Java: a method an external base class supplies** (`err.getMessage()`, `repo.save()`) is a use of the type, not a call: jedis loses 958 wrong call sites.
- **Java: a call to a method the receiver's type does not declare stays unresolved at full weight.**
- **A function used as a value is not dead code**, in Go, JS/TS, Rust, C and C++, dispatch tables included.
- **Java and Ruby method references outside a method** (`M::run` in a field, `method(:a)` in a class body) emit edges.
- **Same-named classes in different packages stay apart** in Java, Kotlin and Ruby.
- **Luau, Apex, Hack, Smithy and Prisma: same-named declarations in two files no longer swap edges.**
- **Ruby constants resolve by full path, not by last segment.**
- **JS/TS: `new` of an imported class reaches the imported file's class**, not a same-named one elsewhere.
- **A method, the calls in its body and its bare calls resolve in its own type**: C# records, Groovy enums, PHP traits and enums, Kotlin classes, Scala classes declared after their companion object.
- **A Solidity call or emit resolves in its own contract, then its bases**, never in another contract of the file.
- **Java and Dart constructions reach the constructor**, which now belongs to its class.
- **A Swift construction reaches the type its scope sees**, not another function's local type.
- **Java interface methods without `public` count as exported**, as the language makes them.
- **PHP `private` and `protected` class constants are no longer reported public.**
- **Python**: flask-restful `Resource` methods and Graphene `resolve_*` methods are handlers again; class-body calls emit edges; comprehension variables no longer retype other names.
- **A Python annotation is displayed whole**: `Callable[[int], None]` no longer reads `Callable[, None]` in signatures and `meta.parameters`.
- **A Python nested class reaches by name only where Python would**: a bare name never binds a nested or function-local class, and `Outer.Inner().go()` binds it, also from another module.
- **A route binds a handler of its own language, the same one every run**; a uniquely named handler keeps confidence 0.9.
- **A Python route names its view through the file's imports**: `views.LoginView` is that module's class, not another `LoginView`.
- **A JSX `<Route>` marker is named for its route**, so a reference to the component reaches the component.
- **Electron IPC connects renderer → preload → main**, through `contextBridge` or a project's own wrapper: on podman-desktop, 66 of 66 bridge calls reach main, up from 1.
- **The Go memberlist linker emits its delegate edges in a real survey**, not only in unit tests.
- **Ansible: tasks in role task files are found, and play tasks are no longer reported as handlers.**
- **Verilog instantiations with one port, positional ports, `.*` or none emit edges.**
- **C++ in-class constructors and member templates are methods of their class**, as are members of `class Outer::Impl` and of unions.
- **C++ constructions and `new` reach the constructor their arguments select**; an ambiguous overload prefers the non-template candidate.
- **Smaller fixes** in Rust, Kotlin, Scala, C++, Circom, Yjs, Go and JS/TS call resolution; the final pass keeps each resolver's confidence (ADR-0039 ruling 6).

#### Stable ids

- **The `stable_id` hash reads every type and parameter form** in Python, Java, Kotlin, Swift, Go, C#, PHP, Scala, Dart and Groovy: `Literal[-1]` / `Literal[-2]` and `f(Map.Entry e)` / `f()` no longer collide.
- **Swift initialisers of two same-named function-local types get distinct `stable_id`s.**
- **BitBake node ids carry the symbol's own kind and lines**, so two assignments to one variable no longer share an id.
- **Robot test ids name their kind `test`**, and Twig call-site ids `call_site`; their `stable_id`s change.

#### Request handlers and taint (`verify-claims`)

- **Request handlers are entrypoints however they are declared**: Go `http.Handler` types (caddy: 28 more), `do_GET`, a servlet's `doGet`, every flask-restful and falcon route.
- **"Never reaches" claims are withheld while a handler's input is unmodelled** (ADR-0049 ruling 3), naming each handler. Express `req`, Go `*http.Request` and servlet request accessors are now sources.
- **A zone the language has no sink for, or only community sinks, is inconclusive**, not confirmed: "never reaches a database" on a Go repo using `db.Exec`, for example.
- **A merged taint finding is judged by every flow it represents**: one that also reaches `document.write` is inconclusive.
- **Taint follows more code**: module level, walrus, closures, multi-value returns, every Python `elif` / `else:` arm, and calls with no catalogue entry.
- **Fewer false leaks** from URL openers, ignored Go values and class construction.
- **Taint and io-boundaries pick the same catalogue row**; user overlays change only what they restate.

#### I/O boundaries

- **asyncio stream reads are I/O**: `net_recv` for connections, `ipc_recv` for Unix sockets and subprocess pipes.
- **`slice --io-boundary` keeps a call for every boundary it crosses**: `subprocess.check_output` is both `subprocess` and `ipc_recv`.
- **`document.cookie` is also `browser_storage_read`.**
- **ObjC and Swift static-method rows match real calls**; dead rows are deleted.
- **The Python catalogue covers `tokenize`, `types`, `pathlib`'s pure path classes and stdlib `-m` entry points**, so using them no longer withholds a verdict.

#### Dead code and supply-chain tiers

- **Every command recognises the same test code**, by annotation (`#[test]`, `@Test`) or file name: on ripgrep, dead-code candidates fall 817 → 383 and test coverage rises 9.3% → 36.2%.
- **Code called only from module level or a class body is live.**
- **A dependency naming an in-tree package gets its tier** (ADR-0041 §1): on nest, 172 of 1,379 move from tier 3 to 1.
- **Every `pyproject.toml` dependency table yields nodes**: extras, groups, build requirements, Poetry, PDM, uv, Hatch.
- **A file the tier filter removes takes its edges with it**, instead of leaving them on a shared pathless placeholder.
- **Linker nodes inside a minified bundle leave with the bundle** under the default tier filter.

#### Sketch

- **Each section holds its share of the budget**, so an oversized section no longer pushes later ones out; small-budget `--with-source` sketches print source again.
- **A larger budget shows more entry points, data models and source files, never fewer.**
- **Key Symbols draws from more files as the budget grows**, with a cap on files shown only because they hold an entry point.
- **A cut list says what it left out, and where**: Data Models and Key Symbols count hidden entries under each file; Source Files lists the files it omitted.
- **Entry Points lists a route once**, with its handler's name, never a symbol id; entries sharing a name show their path.
- **Additional Files shows byte-identical files once**, naming the copies; guides, licences and symbol lists rank lower, and the README gets a real share.
- **The Tests line says what it counts**: functions reached from tests in the static call graph, and that more may be tested.
- **A data model's framework is named once**, and a private data model ranks under every public one.
- **The description line never ends in a README callout**; a blockquote tagline is kept, and markup is not printed.
- **Configuration prints a manifest value whole or not at all**: TOML and `pom.xml` are parsed, so licence tables, workspace-inherited fields and Maven artifactIds read correctly.
- **Each Configuration quote sits under the file it comes from**, with no stray blank lines.
- **A file's hidden Key Symbols are rated on the star's scale**: "highest: 52% of max" replaces an unlabelled "top score".
- **A symbol's one-line summary is a line that describes it**: ruled lines, bare comment openers, shebangs and licence lines are passed over.

#### Budget-tier files and compact views

- **A budget-tier survey file fits its budget as written**, records the size it reached in `tier_tokens_used`, and no longer leaves budget unused while dropping nodes.
- **Tiered and compact views compute `metrics` from their own selection**: real supply-chain tiers, repository figures under `metrics.repository`.
- **A tier or compact view with room takes symbols no entry point reaches**, best first, instead of stopping when the entry points' component ran out.

#### Run reporting and graph integrity

- **`analysis_runs` lists every pass that ran**, now including framework patterns, post-passes and 13 more linkers, with `silence_reason` saying why one found nothing.
- **A missing grammar's warning names the package to install.**
- **Edges start and end on real nodes** for a dozen kinds of import (Starlark, Cargo, requirements.txt, CSS, JSX, WebAssembly and more), and every linker stand-in is attached to its enclosing function.
- **A node id disagreeing with its node is a validator error** (ADR-0036 Ruling 3).
- **Every path has one file node across analyzers and linkers**; Svelte, Vue, Blade and `package.json` duplicates are merged.
- **Svelte and Vue files parse each `<script>` in its `lang` language.**
- **A Svelte, Vue or Astro component import ends on the imported file's node**, not a stand-in, and names the run that found it.
- **Wolfram `.m`-only packages are analysed.**
- **Handlebars partials with whitespace control, and every block-opener form, are scoped correctly.**
- **Blade `@yield`, `@component` and `@extends` with a second argument are found.**
- **Agda uses the language pack's grammar**: declarations after one-entry blocks reappear, and nested declarations keep their scope.
- **SCIP edges land in their own crate target**, and SCIP-only symbols span their whole item.
- **`--max-files` bounds every language analyzer.**
- **File-level edges in nine smaller-language analyzers join real file nodes.**
- **Unresolved CMake, Starlark, reStructuredText and shader targets keep their own names.**
- **Multi-table SQL call sites have the same name and id every run**, as do Ruby C-extension and DI edges.

#### hypergumbo's own files, installs and secret scans

- **The example-repositories prompt no longer writes into the analysed repository**; hypergumbo writes only to declared places.
- **An interrupted survey never leaves a truncated `survey.json`.**
- **Commands skip paths outside their declared write area** instead of crashing.
- **Trust grants are private (0600) before they are written.**
- **`build-grammars` uses a private temp directory**, not shared `/tmp`.
- **Installing the extended-languages package alone now brings its grammar pack.**
- **`install-gitleaks` installs gitleaks 8.30.0 only**, checked against its published SHA-256, and never follows a symlink out of `~/.local/bin`.
- **`add-extras` installs embeddings exactly as `install-embeddings` does.**
- **`HF_HUB_OFFLINE=0` or `false` no longer lets analysis reach Hugging Face.**
- **scip-python's own `pip list` never checks the package index for upgrades.**
- **A secret scan that did not run says so** and is never cached as clean, including when gitleaks exits with an error; it ignores the analysed repository's gitleaks config.
- **INI and `.properties` secrets print as `***`**, with no length or characters.

### Development tools and CI

#### Test selection and speed (`smart-test`)

- **A change to comments or docstrings only runs the tests recorded reading that file**, locally and in CI (ADR-0010, ADR-0011). It falls back to the import graph while more than a tenth of test files have no record.
- **Coverage narrowing is on by default and narrows the CI test list**; `--no-narrow` turns it off, and the twice-daily full suite is never narrowed. It refuses when import-time code changed and never drops a test file the change edits.
- **The selection index keeps test edges a run did not measure**, and records which statements each test ran: `coverage-select line-tests FILE:LINE` lists them.
- **Narrowing drops a test only after a run that measured every package**; local runs now do.
- **A changed constant or class attribute selects every test that imports the file**, through other modules too, skipping imports inside functions; `--no-import-union` turns it off.
- **A code change also selects the tests recorded reading the changed file from disk**; `--no-read-union` turns it off.
- **A failing run stops 15 seconds after its first failure**, and the likeliest failures run first. A failed or killed run keeps its file-read evidence.
- **One OpenMP thread per parallel worker**: a measured full-suite run fell from 46 to 35 minutes. Expensive shared setups are built once per session.
- **The test-selection index is 18× smaller** (3.8 GB → 210 MB on this repository); an old index converts itself on first use.
- **Every local test run records its commit, its change and its failures**, and whether an older stored graph would have named the same tests.
- **A test module that fails or is skipped at import no longer loses the run's selection record.**
- **`scripts/smart-test-bed`** scores test selection on a small repository; `smart-test --full` on an unchanged tree updates the selection index.

#### Test fixes

- **Three tests now reach the cases they name**: file order, the depth cap and the tier drop.
- **Hypothesis property tests no longer fail on a slow, loaded machine.**
- **Slow tests are faster**: linker-requirement tests no longer parse the whole checkout, producer-set tests scan the analyzers once, and a sketch budget test runs in 1 s, not 10 s.
- **A sketch test no longer leaks its redirected temp directory**, and two measurement scripts restore the globals they rebind.

#### CI gates and self-checks

- **`check-id-construction` compares a node id's kind slot with its symbol's kind**, and the per-language fixture gate checks real output.
- **New checks**: declared axioms against real output; io-boundaries and taint classifying each call alike; a run where every test skipped fails; `depends_on` must name earlier passes; fixtures may not commit lockfiles or `==` pins.
- **The self-claims give verdicts again**, with five new claims treating the analysed repository as a taint source.
- **The per-PR catalogue check reads the same graph as the twice-daily run.**
- **The I/O allowlist matches traced runs of every subcommand**, and gates keep it so; it also sees descriptor writes, signals and environment writes.
- **Every third-party library the shipped code imports is classified.**
- **Line citations**: `scripts/repin-line-citations` moves drifted `line=` citations back onto their anchors; the citation gate checks more files.
- **Fixes for the twice-daily run's failing steps**: test-only reachability, self-tree id checks, the I/O allowlist trace and the readability tests.
- **The pre-commit hook says when a check could not run**, rather than calling the doc stale; `generate-architecture --check` recomputes source-tree counts.
- **The release workflow's secret scan runs the pinned gitleaks and can fail**; it had never run.
- **The release's expected I/O manifest lists the git queries and file renames this release added.**
- **The mypy strict surface shrinks 492 → 477**; stable ids, shape ids and repo fingerprints are NewTypes, which the `# axis:` check and `generate-schema` read as `str`.

#### Scripts

- **`scripts/archaeology_heuristic.py`** scores how likely a comment or docstring narrates history rather than stating a rule.
- **`scripts/score-readability`** flags Python functions that make a reader hold too much in mind.
- **`scripts/show-site`** shows the code around one I/O allowlist site, with its callers.
- **`prose-only-files --code`** lists the files whose change is more than comments.
- **`bakeoff-broad cohort --dry-run` lists the cohort** instead of crashing.
- **`release-check` upgrades seven audited packages to their fixed versions** before auditing.

### Documentation

- **SECURITY.md "Using hypergumbo safely"**: what a default run does, which commands download or run programs, analysing an untrusted repository, running confined, and what the sketch's quoted text is; supported versions name the latest release.
- **README**: security section rewritten; sketch, architecture and pipeline match the code; example sketch and `docs/example-output.md` recaptured.
- **`docs/ARCHITECTURE.md`** counts, pipeline order, tiers and how-tos corrected.
- **ADRs**: ADR-0050 §1 (what a primary boundary names), ADR-0041 §1 (what a tier measures), ADR-0016 (completeness grants), ADR-0062 (the tracker's live document).
- **ADR-0014 is retired**: its rules moved to the spec and ADR-0035.
- **ADR-0051 matches its registry**: bash's `redirect` is a namespace; figures re-measured.
- **Audits**: [reader census](docs/audits/0023-reader-census.md), supersession precision ([0024](docs/audits/0024-build-target-supersession-precision.md), [0025](docs/audits/0025-js-module-supersession-precision.md)), [consumer agreement](docs/audits/0026-consumer-agreement.md).
- **Measurements**: [self-claims on scip-python](docs/measurements/0031-self-claims-scip-python-receiver-denominator.md), [the analysed repository as a taint source](docs/measurements/0032-analysed-repository-as-taint-source.md).
- **Comments and docstrings state the current code's rules instead of narrating history**; 83 module docstrings corrected, 34 extended, and three output strings drop stale history.
- **The spec documents 63 `symbol_meta` keys**, and the `export` symbol kind's description names its real producers.
- **The pip and python that scip-python launches itself are documented.**
- **`--help` shows only names a user can use**: every command is under a named group, `--path` takes `PATH`, and tracker IDs are gone; `--input` and the default sketch budget are each described once.

## [9.2.0] - 2026-10-20

### Added

- **`ci-debug --actions` reads GitHub Actions**: runs, job status, logs and artifacts, read-only.
- **A release gate on observed I/O**: `scripts/io-manifest` traces the CLI under `strace` on six pinned repositories. A new write, program launch or network connection fails the release ([`docs/io-manifest/expected.txt`](docs/io-manifest/expected.txt)).
- **A per-PR I/O catalogue check** (`scripts/check-claims-coverage`, ~30 s): shipped code that calls a module the catalogue does not cover fails its PR, rather than the twice-daily run.

### Changed

- **`hypergumbo compact` leaves out test code by default**, as the centrality view already did.
- **CI's twice-daily self-analysis uses the scip-python backend** for receiver typing, and fails if that backend contributed nothing.

### Removed

- **Three functions nothing but tests called**: `resolve_arbitration_policy`, `write_boundary_for_target_kind`, `build_interface_impl_map`.

### Fixed

#### Taint analysis

- **Secrets returned without `return` reach the caller's sink**: Rust tail expressions and JS/TS arrow expression bodies.
- **A secret read on the same line as a sink, or passed to another call there, is no longer reported clean**, e.g. `requests.post(url, headers={"A": os.environ["T"]})`.
- **Taint passes through a `switch` or `match` when no arm matches**, so a definition before it still reaches later code.
- **C gives no verdict when a secret leaves through something taint does not follow**: a pointer parameter, a global, a function-like macro or a variadic argument.
- **C and C++ calls declared behind a project header are classified**: a file's headers now include quoted and transitively included ones, not only `<...>` includes.
- **Python HTTP responses and connected sockets are network-input sources.**

#### Calls, types and inheritance

- **Python bare-name calls no longer bind same-named methods**: `open(...)` no longer resolves to `ContentFile.open`.
- **C++ and Perl member calls resolve on the receiver's type**, not by short name.
- **C calls through a function-pointer variable reach the function it holds.**
- **Scala and Kotlin**: calls on project objects and companions resolve; parameterless JDK calls and Kotlin synthetic getters emit edges; `println` and `Console` writes are logging.
- **Ruby emits the calls it used to drop** (untyped receivers, implicit `self`, `super`, recursion) and resolves constants through the enclosing module.
- **C dispatch tables are variable symbols**, so `dispatches_to` edges no longer start at a missing node; arrays of function pointers count as dispatch tables.
- **A base class links to an in-repo class only when an import or qualifier names that class**, in Java, Kotlin, JS/TS, PHP, Groovy, Scala, C# and C++; otherwise it is external.
- **C# and C++ dispatch is decided per method**: `override` and `virtual` create dispatch links; hidden names and statics do not.
- **C# interface inheritance and Go interface embedding produce `extends` edges.**
- **WebSocket events and HTTP URLs named by a constant resolve to its value.**
- **Smaller per-language fixes**:
  - D no longer parses GCC dependency files; `.php` files starting with `<?hh` are analysed as Hack, not PHP.
  - Swift subscripts are not calls.
  - The left side of a Wolfram definition is not a call, and Wolfram `.m` files are analysed.
  - Odin's `obj.method()` is one edge.
  - Zig, LLVM IR, COBOL, TLA+ and Agda attribute each call to the right definition.
  - COBOL sections and paragraphs stay in the default view.

#### scip-python backend (opt-in)

- **It indexes the analysed repository**, not an empty scratch directory. It also runs on trees outside git, and says how to fix Node running out of heap.
- **Edges that scip-python and the built-in analyzer both find no longer fail confidence validation.**

#### Cache, release and CI

- **Concurrent runs no longer fail each other over cache eviction**; cache cleanup can only warn.
- **`--exclude` is part of the results-cache key.**
- **A GitHub Release attaches every asset or fails**; the SBOM describes the shipped wheels.
- **`.hypergumbo-examples/` is gitignored automatically.**
- **CI gates**: the self-claims gate is green again; test-only reachability counts callers under `scripts/`; `generate-architecture --check` ignores tracker syncs.

### Documentation

- Module docstrings: 53 corrected, 16 extended (two staleness audits).
- README names the files `survey --out` writes beside its output.
- ADR-0004 point 7 names both rows that consult git; ARCHITECTURE.md regenerated.

## [9.1.0] - 2026-10-16

### Breaking and contract changes

- **Git submodules are skipped by default**, like installed dependencies; `--trace-deps <path>` analyses one.
- **Edge confidence values change**: they come from evidence bands (ADR-0039); linker edges may range 0.40–0.95; `confidence_model` v2.1 → v2.2.
- **New schema fields** `profile.languages[*].own_files`/`own_loc` and `supply_chain_summary.vendored_analysed`; `SCHEMA_VERSION` 0.20.14 → 0.20.15 (additive).

### Added

- **The sketch's Structure tree shows lines of code** and says which files it omits.
- **Progress shows elapsed time and one heartbeat line per worker**, replacing estimated percentages.
- **Analysed vendored code is disclosed** on stderr, in the sketch and in the summary.
- **`check-confidence-sites`** checks confidence literals in CI and pre-commit.

### Changed

- **Language breakdown and totals count your own code only**; vendored code is still analysed (ADR-0004).
- **Generated parsers without a marker are supply-chain tier 4**: tree-sitter, Bison, flex, re2c, ragel.
- **A sketch without a cached survey no longer walks the repository twice**; `.hypothesis/` is excluded.

### Fixed

- **Surveys find files under subdirectory patterns**, such as `requirements/*.txt`, `conf/*.routes` and `META-INF/services/*`.
- **Quieter stderr**: routine pass-silence reasons collapse to a count; warnings lose Python's prefix.
- **Partial-install warnings suggest the right package** and ignore vendored code; no suggestion ever appeared before.

### Documentation

- ADR-0039 rulings 6–7; ADR-0004 amendments on vendored code, submodules and linker activation; ARCHITECTURE.md regenerated.
- Module docstrings: 41 corrected, 24 extended (staleness audit).

## [9.0.0] - 2026-10-14

### Summary

- **`stable_id` scheme v9 (ADR-0035)**: every symbol gets its id from its own producer, and deleting one symbol moves no other's id.
- **Catalogue tiers (ADR-0061)**: only `provenance: builtin` rows can make a verdict cleaner, and in-repo catalogue data loads only on opt-in.
- **Installed dependency source is skipped by default and disclosed (ADR-0004)**; `--trace-deps` opts in.
- **Calls bind to the declaration in scope** in Go, JS/TS, Python, Swift and Perl; C++, Elixir and Nim choose overloads by arity.
- **Taint follows more flows**: sources a helper returns, loop-header bindings, and new `code_execution`, `dom_injection` and `navigation_read` boundaries.
- **Catalogue rows say what the call does**: rows claiming crossings their calls do not make are removed or moved.
- **Security review aids**: a plain-language README trust section and `scripts/check-io-allowlist`, a CI gate over every risky call site.
- **Three survey stalls fixed**, and **`build-grammars` works from a PyPI install**.

### Breaking and contract changes

Details are in the sections below.

- **`stable_id_scheme` v8 → v9**: stored v8 ids are not comparable; re-analyze and join on path, kind, name and span, or `fingerprint`. Top-level declarations keep their id unless a hashed input changed.
- **Node set and names**: Elixir clauses and PureScript signature/equations fold into one node; nested OCaml, F#, Agda and Lean declarations, deep TOML tables, Perl block-package subs, SPARQL queries and Elixir protocol impls are renamed; several dropped declarations are now emitted.
- **`qualified_name`** carries every enclosing scope in Proto, Cap'n Proto, C#, TypeScript, PHP and Tcl.
- **Discovery defaults** (ADR-0004): installed dependency trees are skipped unless `--trace-deps`; committed `node_modules`/`vendor` are analysed; build-output names are pruned only on tool evidence.
- **Catalogue trust** (ADR-0061): community sanitizers, summaries and grants are withheld, so some verdicts become `violated`; in-repo catalogue data is opt-in.
- **Exit codes**: broken catalogue or config files, a bad `--backend` value and `python -m hypergumbo_core.cli` exit 2.
- **Versions**: `SCHEMA_VERSION` 0.20.13 → 0.20.14 (additive); `verify-claims --json` envelope 2.4 → 2.6 (2.5 `trusted_sink_flows`, 2.6 `sink_carriers`); `io-boundaries --json` envelope 2.3 → 2.4 (additive); validation report 0.3 → 0.4.
- **`smart-test`** fails a run that executes zero tests.

### Added

#### Catalogue tiers (ADR-0061)

- **Every shipped catalogue file declares `provenance: builtin` (standard library) or `community` (third-party)**, enforced by a gate; the merged catalogues are unchanged.
- **A community row can add a finding but never make a verdict cleaner.** Community sanitizers and function summaries are withheld and named (`withheld_sanitizers`, `withheld_community_summary`), wherever the file sits.
- **A repository's own `.hypergumbo.toml` catalogue data loads only on opt-in** (`--in-repo-catalogues`, or `hypergumbo trust-catalogues [PATH]`); preferences still load.
- **User taint channels are read** (`taint_sources.d/`, `taint_sinks.d/`, `taint_sanitizers.d/`), and **the verdict names every catalogue file it rested on**, by tier, under `catalog_provenance.tiers`.

#### Taint and verify-claims

- **New sink zones `code_execution` and `dom_injection`** (`eval`/`exec`, `document.write`), and a **`navigation_read` boundary** that makes the page URL `untrusted_input` (10 JS/TS repositories: 12 verdicts inconclusive → violated).
- **The data-flow walk covers more code**: Java and C def/use, JS/TS arrow functions and callbacks, Go function literals under a package-level `var`, and Python `with` bindings. C++ is not covered.
- **One write is one finding**: a stream use carried by a sink call is folded into it, with carriers listed in `sink_carriers` (envelope 2.6).
- **`trust_level: trusted` sinks are excluded and disclosed** in `trusted_sink_flows` (envelope 2.5), and a row can require a target kind (`requires_target_kind`).

#### Installed dependency source (ADR-0004)

- **Installed dependency source is skipped by default, and the skip is disclosed.** Package-manager directories are recognised by content (`discovery.INSTALLED_DEP_RULES`: Mix, npm, Composer, Go, Bundler, CocoaPods, virtualenvs), reported on stderr, in the sketch and in `supply_chain_summary.installed_deps_skipped`; calls into them become external stubs reported as I/O unknown.
- **`--trace-deps <pkg,...|all|none>`** on `sketch`, `survey` and `slice`, or the `trace_deps` config key (ADR-0045), analyses the named packages as tier 3; it is part of the results-cache key.
- **A committed directory is never treated as installed**: `node_modules` and `vendor` left `DEFAULT_EXCLUDES`, so committed vendor trees are analysed as tier 3 (`--exclude vendor` restores the old behaviour).
- **Build and generated output is recognised by the tool that writes it, not by name**: `.elixir_ls/`, `.dart_tool/`, `elm-stuff/` and similar by content; `dist`, `build`, `target`, `site` and similar only on their tool's evidence (a `Cargo.toml` beside `target/`), disclosed in `supply_chain_summary.generated_output_skipped`. Same-named source directories such as qemu's `target/` are now analysed (329 of the 354 the old name rule pruned on the corpus).

#### Analysis output

- **New fields**: `metrics.edge_confidence` (histogram, median), `profile.languages[*].test_files`, `analysis_runs[].cpu_ms` beside wall time, and per-limit slice truncation counts (`limits_detail`).
- **Mix and npm manifests mark external calls `direct` or `transitive`** (from `mix.exs`/`package.json` and their lockfiles; `mix.exs` is read, never executed), and a matched stub is marked `ecosystem=third_party` when the standard-library catalogue is silent. `Cargo.toml`, `Gemfile` and `composer.json` are not read yet.

#### Analyzers

- **Elixir and Erlang behaviours are modelled**: `@callback` / `-callback` symbols, `implements` edges and callback dispatch by name and arity. An Elixir `@behaviour :erlang_module` reaches the in-repo Erlang behaviour (ejabberd: 0 → 242 `implements` edges).
- **Elixir protocols are modelled**: `defprotocol`/`defimpl` mint the protocol and `P.T` impl modules with `implements` edges and dispatch by name and arity; impls of library protocols such as `Jason.Encoder` are rooted.
- **Java records are analysed** (trino: +4,480 `instantiates` edges); implicit accessors are not emitted yet.
- **Scala types receivers bound by inference** (sbt: typed external method calls 19.7% → 24.6%).
- **Fifteen C headers with no I/O surface** (`stdint`, `ctype`, `math`, ...) are declared complete.

#### Developer tooling

- **`stable_id` gate** (`test_stable_id_floor_gate.py`, shrink-only baseline `.ci/stable-id-floor-baseline.json`, both sections empty) runs the pipeline over 204 per-language fixtures (96 nest a same-name construct under two parents) and fails on:
  - a null or floor-keyed id, of any kind, including symbols minted by linkers and passes;
  - an id that moves, nulls or drops when an earlier same-name sibling or parent is deleted;
  - an id that depends on the checkout directory;
  - a language with no fixture, or one that can nest but has no two-parent fixture (flat languages carry a written reason).
- **Shared `stable_id` helpers** in `overload_arity`: `declared_arity_stable_id`, `scoped_stable_id`, `scoped_table_stable_id` and `pass_minted_stable_id`.
- **Independent I/O allowlist gate** (`scripts/check-io-allowlist`, per-PR and scheduled CI): every risky call site in `packages/*/src` (file writes, process launches, network, `eval`/`exec`, unsafe deserialization, native loading, dynamic import) must be listed with its purpose in `docs/hypergumbo.io-allowlist.yaml`. The checker imports nothing from hypergumbo; three behaviours its first review found are now in SECURITY.md.
- **`Edge.meta` keys must be registered** (a fourth producer-ratchet axis; `Symbol(...)` keys not gated yet). **`check-docstring-drift`** gains `--registry-refs` and `--rolling N`.

### Changed

#### `stable_id` scheme v9 (ADR-0035)

- **`stable_id_scheme` is `hypergumbo-stableid-v9`, completing the ADR-0035 migration**: every symbol takes its `stable_id` from its own producer (the analyzer or pass that emits it), and deleting a symbol moves no other symbol's id. One bump covers every change to an id a producer already computed. The contract:
  - **Every kind has a producer id**, hashing its scope, name and declared parameters (written to `meta.parameters`). This newly covers 31 languages (the BEAM, ML, Lisp, IDL and shader analyzers, Jupyter, COBOL, Circom and others), member and doc kinds that lacked one, and symbols minted by linkers and `manifest_targets`. The backstop floor key (`populate_kind_stable_ids`), added this cycle, remains as a safety net the gate holds at zero.
  - **Every scope that can repeat within a file is hashed** (types, functions, block namespaces, modules, template blocks and branches, headings, rules, dependency groups); a scope a file has once is left to the file anchor.
  - **No line number or ordinal is hashed**; a genuine same-scope tie is still split by occurrence (ADR-0035 §1).
  - **Paths are repo-relative**, and **overloads hash their declared parameters** (Ada functions also their result type).
- **Ids that differ from 8.1.0**: every symbol minted by `make_doc_stable_id` (it hashed line numbers); nested declarations and members in 38 languages, plus C function-local tags, assembler local labels and JSON, Cargo and Maven dependency groups; callables whose declared parameters entered the hash (C++ definitions, HLSL, Nim, Ada, Pascal, SQL, Scheme, Racket, V); Circom, Jupyter, WGSL, Vue and Solidity symbols; and every renamed node. The per-language list and churn are in the spec's `stable_id_scheme` history (measured against the pre-bump tree, not 8.1.0). The results-cache key hashes the analyzer source, so no older cached survey is reused.

### Fixed

#### Taint and verify-claims

- **A call into dependency source that was not analysed is I/O unknown, not "no I/O"** (ADR-0016 §7). `io-boundaries` lists such modules under *I/O unknown* (`untraced_modules`) instead of printing "No I/O boundary calls detected."; `verify-claims` says why it withholds the verdict. An overlay vouching for the module can still confirm a claim, and the verdict says the source was not traced.
- **`provenance: community` files stay community through every channel** (ADR-0061: `--taint-*`, `--io-primitives`, `extra_catalogs:`, `function_summaries.d/`). Such a file used to clear flows or replace shipped rows; now it only adds, its sanitizers, summaries and grants are withheld and named, and it is listed under `named_community_files`.
- **A broken catalogue or config file is a clean error naming the file, exit 2.** It crashed with exit 1 (`violated`'s code) or was skipped in silence.
- **The results-cache key covers the user files the analysis reads**: `frameworks.d/`, `library_signatures.d/`, `dataflow_patterns.d/`, `config.toml` and `.hypergumbo.toml`. Editing one left commands answering from the old survey.
- **A source a helper returns is followed into its callers** (ADR-0017 §4c; `source_returned_by`). Rust tail expressions and JS/TS arrow bodies are not covered yet.
- **Loop headers, if/switch initializers and `let x = match ..` define their variables** in all six languages the data-flow walk covers, and a nested function or closure body is its own region instead of being inlined.
- **C and C++ taint finds sources and sinks through the `#include` set**, by the same row rule as `io-boundaries`, and a writer's sink follows its target (11 C/C++ repositories: 11 withheld verdicts → `violated`).
- **Taint, `io-boundaries` and slices follow a construction into the constructor** (Python, JS/TS, Dart), and a harmless call no longer hides a real one to the same callee in the same function.
- **A collapsed group takes its resource-naming and trusted flags per member**, not from its first; the first-member rule had hidden `fmt.Fprintln(conn, secret)` behind `net.Dial(...)`.
- **Fewer verdicts are withheld for no reason**: a call to a shipped non-I/O sink (`eval`, `document.write`) is an examined opaque site (ADR-0060 §6); a relative or `node:` import is first-party only when it lands on analysed source; a language with no taint catalogue gates only claims over labels it declares; an I/O overlay works for a language with no shipped catalogue.
- **Caveats are accurate**: a clean `untrusted_input` verdict carries `deferred_crossing` (ADR-0049); modules reached through a JS handler assignment or a Python dunder are no longer "structurally invisible"; the unknown-scope share counts only real method calls.
- **`verify-claims` no longer hangs on a self-referencing directory symlink**, its `--help` boundary list comes from the registry, and hypergumbo's 18 self-claims are `confirmed_with_caveats` again.

#### Receiver typing and call resolution

- **Declarations that produced no symbol now do, so the calls inside them are kept**: C/C++ declarator shapes, pointer-returning CUDA functions, C# accessors, indexers, operators and events, Pony behaviours, Pascal methods and Rust `extern` functions (`meta.ffi_import`). A gate fails when an edge's source is neither a symbol nor the file.
- **Calls are credited by position**: C++ and Pony find a call's enclosing function by position, and calls outside any function appear in ten more languages, anchored on the enclosing type or the file.
- **Overloads are chosen by arity** in C++, Elixir and Nim; several matches stamp `resolution_quality="ambiguous"`.
- **Names bind to the declaration in scope**:
  - JS/TS: enclosing scopes before the repository-wide lookup (four repositories: 7,153 wrong edges removed); computed-property calls and property-assigned callbacks emit edges.
  - Go: the scope at the use site and the caller's own package; a method on a call's result is typed by that result; explicit generic instantiations emit calls.
  - Python: `self.method()` through the class `self` denotes; an imported base class through its import (Django's `TestCase` inheritance cycle is gone); a local shadows an imported module or builtin.
  - Swift: the binding in scope at the position, with initialisers typed by value and properties recorded per type.
  - Perl: `Pkg->m()` by its package.
  - ORM, subprocess, argparse and cobra linkers: only in the languages their mechanism reaches.
- **More receivers are typed**: four more Java shapes, with library-signature rows (now keyed by fully-qualified owner) read by Kotlin and Scala too; Django managers through a model `@property` or a relation field.
- **Unresolved calls are recorded, not dropped**: Ruby receiverless calls (`puts`, the Rails DSL) and Go bare calls emit the external placeholder, and Objective-C and Ruby module slots name what the source names.
- **Each `.h` header is parsed by one grammar**, and a partly parsed file is listed in `limits.failed_files`.

#### Inheritance and linkers

- **TypeScript, Dart and Kotlin interface inheritance emit edges**, and C++/C# dispatch through abstract bases (grpc: +1,905 `dispatches_to`).
- **JS/TS `module_exports` edges reach only exported names** (koel: 2,084 → 94). Module links resolve tsconfig `paths` whatever the working directory, JS-family linkers label TypeScript `typescript`, and HTML `<script src>` edges land on the in-repo file.
- **Pub/sub linkers store an unresolved identifier under `topic_identifier`/`channel_identifier`/`event_identifier`**, not as the topic.
- **`use AppWeb, :live_view` / `:live_component` modules implement `Phoenix.LiveView` / `Phoenix.LiveComponent`** with their callbacks rooted: the web module's `apply(__MODULE__, which, [])` dispatcher is followed into its quote. A `use` inside a quote no longer roots the defining module's own functions.

#### Reaching the I/O catalogue

- **A call on an application type that inherits a library type reaches the library's row** when the type does not define the member (a `use Ecto.Repo` module's `Repo.all`, a `requests.Session` subclass's `self.get`); the ancestors walked are recorded in `meta["external_owner_ancestors"]`.
- **A call bound inside the repository no longer falls through to a library row by short name** (gatling: 15 false `StdIn` reads gone).
- **A launch that returns a handle has its crossing at the read** (`Popen.communicate()`, `popen` streams, `Process.getInputStream()`). Go's `exec.Command` rows stay until re-measured now that returned sources are followed.
- **Every JS/TS extension** (`.mjs`, `.cjs`, `.jsx`, `.tsx`, `.mts`, `.cts`) reaches the data-flow (DDG) specs and linkers, from one shared list.
- **Factory results are typed through `library_signatures`**, so `urllib` opener sends and `csv.writer` writes are found where the data goes in. Every send through an opener also shows an environment-to-network flow, not yet ruled on.
- **Module matching is exact**: a row no longer claims a longer module ending in its name (koel: 41 false network sends), Go rows are keyed by import path, and C++ `<cstdio>`-style headers reach the C rows.
- **Channels are named for what they are**: a process's own standard output is `logging` in every catalogue, Kotlin/Scala `System.out` included, and a Go Unix-domain socket is IPC.
- **More calls reach their row** (from-imported modules, typed receivers, fully-qualified Scala and Rust, PHP grouped `use`), and `io-boundaries` lists calls into unclassified libraries again.
- **Row corrections**: added C `open`/`creat`, Go file-handle writes, Swift and Objective-C launches, `defusedcsv` and Django storage; removed calls that cross nothing (process exits, logging configuration, in-process notifications, Erlang table info, data-less Node events); moved directory reads to `host_info_read`, `exec.LookPath` to `fs_read`, Elixir message sends to `process_send`, and `Oban.insert*` and `sqlite3` backup to `db_write`.

#### Identity, naming and containment

- **Elixir functions are one node per name and arity**: the clauses of `def greet(:a)` / `def greet(:b)` fold into one `function` or `macro` node spanning them, as Erlang's do, with the arity in `meta.parameters` (phoenix/lib: 2,231 → 1,837 nodes).
- **A PureScript function is one node**: its signature and equations fold into one node; a class member's signature stays its own node and is no longer dropped.
- **Declarations that were dropped are emitted**: second same-name declarations in OCaml, Agda, Lean and Wolfram; Julia `where` methods, `function Base.show(...)` and `function f end`; one-letter V types; Kotlin declarations whose body closes on the last member's line (a tree-sitter-kotlin 1.1.0 parse error).
- **Fewer spurious nodes**: a Jupyter method is emitted once, as `Class.method` (40-notebook sample: 89 → 69 function nodes); OCaml local `let x = ... in` values are no longer functions; a Twig `{% else %}` is no longer a `conditional` named `if `.
- **Names carry their enclosing module, namespace or type**: OCaml, F#, Agda and Lean declarations (`A.run`, `A.C.deep`, `A.t`, `A.S`), Agda fields (`Pair.fst`), F# records, unions and fields (`A.Point.X`) and class-level `let`s (`Shape.helper`). An OCaml call that a same-name type used to capture now reaches the function (16 of 17 such calls on a sample).
- **`qualified_name` carries every enclosing scope**: PHP (each declaration's own namespace), C# (`A.B.C.Go`, not `B.C.Go`), TypeScript namespaces, Proto and Cap'n Proto (`demo.A.B.Inner`); a Tcl proc's node id and `meta.namespace` carry the full `namespace eval` path.
- **Other name and metadata fixes**:
  - TOML tables with three or more key parts keep their dotted name (`[tool.poetry.dependencies]` was `dependencies`);
  - a Perl sub in `package B { }` is named under `B`; SPARQL queries are named by form (`SELECT`), not ordinal;
  - reStructuredText sections report their real `meta.level` (all were 1);
  - Twig symbols report their own line (not the line above), and `{% block title "Hi" %}` is named `title`;
  - HLSL, Ada, Pascal, SQL, V, Racket and Scheme callables write `meta.parameters`; Racket/Scheme `param_count` and V method `signature` are corrected.
- **The containment linker contains a dotted name whose prefix is no symbol in its file** (a Lean `A.S`, a C++ out-of-line `Token::get`; 383 `contains` edges added on the corpus samples, none removed). A file is never contained, and an owner found by qualified name must sit in the child's file.
- **A Circom file with an intermediate signal (`signal x;`) no longer crashes the run** with *"internal error: TypeError"* (`modifiers=None`).
- **Swift and Rust symbols no longer vary with the installed grammar** (floors raised to tree-sitter-swift 0.7.4 and tree-sitter-rust 0.24.2), and an imported file's node carries its own language (`discovery_language` records the importer's).

#### Routes, frameworks and the sketch

- **Route markers are HTTP routes, not library exports.** When several detectors classify one symbol, the most confident wins (it was the first to run), and a route marker no longer picks up `library_export` by name (thc: `http_route` entrypoints 2 → 240).
- **Phoenix routes match `mix phx.routes`.**
  - Only a module using `Phoenix.Router` or `Plug.Router` defines routes, and never on the right side of `|>` (cache `get`s and test `conn |> get(...)` calls were routes).
  - `resources` mounts eight routes (`update` on PATCH and PUT) and honours `only:`, `except:`, `singleton:` and `param:`.
  - A route's controller and path carry the enclosing `scope` aliases and prefixes (`AppWeb.UserController`, `/users/:user_id/posts`), so the handler is matched exactly, not by name suffix.
- **Sketch output no longer depends on the per-process hash salt**: the Tests line, the Configuration section in hybrid mode, `--frameworks all`, `Limits.merge` and the embedding file sampler. Test-framework detection samples up to 200 files plus root runner config and recognises 21 more frameworks.
- **The sketch's Entry Points section keeps to its budget** (one entry count shared across groups; thc: 22.7k → 7.4k characters), and a route line names its handler (`GET /feed` → `FeedController.index`).
- **`profile.frameworks` lists each framework once**, even when two ecosystems or a repeated `--frameworks` name detect it.
- **The dependency linker counts only third-party Rust and Python imports** when it warns about missing TOML declarations, not every import.
- **Python stdlib recognition covers 3.10–3.13**, so `distutils` and the other modules removed in 3.12 are no longer `third_party`.
- **Smaller**: bash multi-variable `export`; `compact` leads with key symbols; Ansible needs Ansible evidence (repositories with claims 180 → 9); Astro paths and Laravel route literals; no launched programs read from a script's appended binary.

#### Survey speed on large repositories

- **Three stalls fixed**: supply-chain classification reads each file once, not once per symbol (319 s CPU on flink); the crypto-flow linker checks for a keyword before parsing (over an hour on nextjs); the sketch's file ranking tokenizes each doc once. End-to-end times have not been re-measured.

#### Tooling and release

- **The `embeddings` extra requires sentence-transformers `~=5.7`** (was `~=5.2.2`, which could not reach the PYSEC-2026-4164 fix in 5.6.0), and `install-embeddings` upgrades an older install instead of reporting it installed. One constant (`cli.EMBEDDINGS_REQUIREMENT`) and a test hold the five copies of the requirement together.
- **`hypergumbo build-grammars` works from a PyPI install.** The Lean, Wolfram and Circom C sources now ship in `hypergumbo-core` (+0.7 MB); no wheel contained them, so it failed for all three from pip or pipx.
- **`--backend` is checked wherever it appears**: `--backend=X` as the last argument works (it exited 2 with "unrecognized arguments"), and a missing or unknown value exits 2 instead of being ignored.
- **`smart-test` never passes a run that executed nothing.** Zero tests executed (pytest exit 5 or 4, all deselected or skipped) fails with "ZERO TESTS EXECUTED"; a change with nothing to test still passes. Deleted test files are left out of the selection, and a selection or Woodpecker manifest naming a missing path is refused.
- **Instruments no longer report success on bad input**: `python -m hypergumbo_core.cli` exits 2 instead of a silent 0, measurement scripts name and check the code tree under test, and cohort instruments print `COHORT: covered K of N given` and exit 4 when short.
- **Registry gates follow values carried through data** (`hypergumbo_core.value_flow`), which found undeclared Kotlin, SCIP and evidence-type producers, now fixed.
- **CI**: the test-only-reachability ratchet runs on the Woodpecker cron, the catalogue scope gate agrees across Python 3.10–3.13, the scheduled suites cover scip-python, and the release scripts read `SCHEMA_VERSION` correctly (8.1.0 shipped a garbled line).
- **Smaller**: `auto-pr --tracker-id` no longer stalls after a merge; the mypy strict surface shrinks 666 → 503; bakeoff runs treat a crashed run as unfinished; the dependency audit drops 24 stale ignores; `measure-taint-precision.py packet` lists each sink site once; the dormant GitHub workflow's manifest banners count correctly.

### Documentation

- **README has a plain-language "Security and trust" section**: that agents wrote most of the code and no human has read it line by line, what a default run reads, writes and downloads (including the one-time embedding-model download from huggingface.co), which commands download or run code, the open findings, what an untrusted repository can influence, and how to run hypergumbo confined. The README no longer says the meta-package installs the tracker.
- **[docs/CATALOGUES.md](docs/CATALOGUES.md)** covers catalogue tiers, families and the in-repo opt-in.
- **ADR-0061 decides catalogue tiers**, and ADR-0016, 0017, 0045, 0047 and 0060 agree with it. ADR-0017 adds §4c, and 21 ADRs now state the shipped design.
- **ADR-0004 records the installed-dependency-source rule and ADR-0016 §7 the I/O-unknown rule** described above. The spec's default-exclude list (which wrongly listed `venv/`) and its claim that only tiers 1–2 are parsed are corrected.
- **ADR-0049's Lazy rows outside Django were checked against library source**: `getResultStream` leaves the list, and the rest are held with reasons.
- **[Audit 0022](docs/audits/0022-inv-nular-remainder-sweep-tranche-3.md) source-checks 335 more catalogue rows** and files 19 candidate fixes.
- **ADR-0035 is Accepted, with the producer migration complete**, and the spec's `stable_id_scheme` version history records the v8 → v9 contract and per-language churn.
- **Four module-docstring audits**: 83 files corrected or extended; 59 more, including a random sample of modules no audit had reached; then 33 corrected and 14 extended; then 47 corrected and 22 extended, which also filed six code defects the docstrings had described correctly. Also measurement 0030 and corrections to earlier measurement records; `VERIFY-CLAIMS-SCOPE.md` explains why no verdict consults partial parses.

## [8.1.0] - 2026-09-25

### Summary

Five threads run through this cycle.

- **Receiver typing.** A method call on a receiver the repository describes now reaches the I/O catalogue instead of stopping at ADR-0051's `external` sentinel, in ten languages.
- **Calls credited to the right function.** Analyzers find a call's enclosing function by position, not by name, so a call no longer lands on a same-named function elsewhere.
- **Taint precision, measured and acted on.** ADR-0046 splits precision into correctness and usefulness, and ADR-0049 stops treating a call that only opens or registers a network crossing as the crossing. Useful precision moves **24.1% → 30.9%**.
- **Two producers for one language (ADR-0057).** When two backends analyse the same code, their records merge into one node or edge that says which producer said what.
- **Records that say what they don't know.** A silent pass says why, a linker declares what it reads, and `is_exported` can say "not measured", which takes `dead-code-maybe` on this codebase from 41.4% dead to 7.5%.

`SCHEMA_VERSION` advances 0.20.1 → 0.20.13, the `verify-claims --json` envelope 2.0 → 2.4, and `DEAD_CODE_MAYBE_SCHEMA_VERSION` 0.2.0 → 0.3.0.

### Added

#### Receiver typing across the fleet

- **Ten analyzers type the receivers they have evidence for**: instance fields, parameters, declared types, chained receivers, `?` / `.unwrap()`, loop and optional bindings and `self.<property>`. Declared return types are followed, and `library_signatures/` supplies a library call's return type. Kotlin now emits method calls on JDK receivers at all.
- **The Django ORM is typed end to end**: QuerySet chains, reverse relations, custom managers, instance writes and `setUp` fixtures (**+2,943 edges on pretix, 0 lost**). The lazy QuerySet combinators move to a new `db_compose` value, since they read nothing.
- **A receiver typed only from a name says so**, with `resolution_quality="accessor_name"` and a caveat, so a recall gain does not buy a quieter all-clear.
- **Parser upgrades**: tree-sitter-swift 0.0.1 → 0.7.3 parses `#if` inside a type body, and Objective-C files that fail to parse go **74 → 38**.

#### Two producers per language (ADR-0057)

- **scip-python (pyright) is an opt-in second producer for Python.** Install `hypergumbo[scip-python]` and `@sourcegraph/scip-python@0.6.6`, then pass `--backend scip-python` (or set `HYPERGUMBO_SCIP_PYTHON=1` or `[backends] scip_python = true`). It never runs the analysed code, and on hypergumbo-core it types 96.1% of the receivers the syntax analyzer left untyped. `--backend tree-sitter` turns every opt-in backend off.
- **`hypergumbo backend-agreement ARTIFACT` reports where two producers agree**, per attribute and per edge, as a `docs/audits/` document.
- **A `[merge]` config table chooses which producer's value wins**, overall or per attribute. Unknown keys are refused before analysis runs.

#### I/O boundaries: the deferred crossing (ADR-0049)

- **A call that only opens, registers or defers a network crossing is disclosed, not treated as the crossing.** The test is whether the call returns content the far side chose. The new **`net_listen`** boundary creates no taint source, is counted outside `total_io_edges`, and qualifies a clean verdict.
- **A primitive with several boundaries says why** (`boundary_ruling`) and names its fallback (`abstains_to`). **`io_target_kind` gains `in_memory`, `pipe` and `net_stream`.**
- **A DNS lookup is a network receive in five languages.**

#### Catalogue extensibility and user configuration (ADR-0047, ADR-0045)

- **Community overlays ship in the wheel and load by default**, announced on stderr; they had sat under `docs/`, which is not packaged. Their rows cannot vouch for a verdict.
- **User catalogue directories work.** `hypergumbo init-catalogs` creates one `<family>.d/` per extensible family, and `io_primitives.d/` is now actually read.
- **User and project configuration (ADR-0045).** `config.toml` and `<repo>/.hypergumbo.toml` carry `io_primitives` (precedence user < project < claims file < `--io-primitives`). A repository may not grant itself the Rust backend, which runs the crate's `build.rs`; **`hypergumbo trust-backend`** grants it per repository.

#### verify-claims: what a verdict says about itself

- **The data-flow walk reports whether it ran (ADR-0052)**, so `flows_removed_by_walk: 0` can be read. A verdict also reports the fidelity it was reached at (envelope 2.2), telling a backend that is installed but disabled from one that is missing.
- **A clean verdict names what it could not see**: untyped receivers, receivers of unknown scope (ADR-0016 §4), and languages that emit no external instance-method calls.
- **A verdict says how much of the catalogue behind it is unverified.**
- **Declared blindnesses.** `untrusted_input` does not tell far-side-*authored* values from far-side-*chosen* ones (the distinguishing field fired on 2 of 568 findings). Go's `call_construct` ambiguity is declared rather than fixed; across 14 repositories it never changed a verdict.
- **A catalogue row can declare that an argument only names the resource** (`VERIFY_CLAIMS_SCHEMA_VERSION` 2.3 → 2.4). Tainted data choosing *which* file `os.Chmod` acts on still counts as correct but not useful.
- **`analysis_runs[].silence_reason` says why a pass produced nothing** (`SCHEMA_VERSION` 0.20.6 → 0.20.7). An absent reason means *not applicable*; `unreported` means *cannot determine*.

#### Measurement

- **ADR-0046: taint precision is two numbers**, correctness (unchanged, so earlier measurements stay comparable) and usefulness, which deducts true positives that tell the user nothing. **ADR-0048** makes a benchmark declare its frame (unit, sampling, cohort, rubric, analyzer SHA) in a machine-readable block, checked in CI.
- **Measurements 0003–0012 and 0029** price precision, find ADR-0017 §7a's addressable domain to be zero on this corpus, and measure receiver typing. The adjudication packet builder ships with tests.

#### Developer tooling and CI

- **`auto-pr --detach` hands the CI poll to a background watcher, and `auto-pr wait` reports on it** (0 finished, 2 running, 1 no watcher or died). A run with no terminal must choose `--detach` or `--foreground`.
- **A red scheduled-CI step is reported at session start**, naming the step and the commit where it first went red. **`ci-debug cron-status`** shows the latest scheduled verdict per step, **`ci-debug pr-body <n>`** prints a PR description safely, and **`scripts/audit-autopr-convergence`** reads the `auto-pr` run ledger.
- **New gates**: a production function reachable only from its own tests fails CI; a node or edge id must be minted, never hand-spelled (ADR-0034); a stdlib import newer than `requires-python` fails; and `tag-release` checks push credentials before signing.

### Changed

#### Two producers' records become one (ADR-0057)

- **One declaration seen by two backends is one node and one edge.** Under ADR-0012 a two-backend Rust run had doubled every function and the in-crate call graph. A merge pass pairs records by span, keeps one value per attribute by a declared policy, and records the rest in two new fields, `attribution` and `alternatives`. A one-producer artifact is byte-identical to before.
- **Every backend declares how it pairs** with others (`merge=`, `executes_analysed_code=`), and cross-backend tests must run on recorded producer output.
- **Agreement raises confidence.** Two producers reaching one edge independently make it `confidence_source="corroborated"` at 0.95 (`CONFIDENCE_MODEL` v2.1).
- **A resolved call demotes, but never deletes, an external stub at the same call site.** The stub's `rank_score` is halved and `meta.superseded_by` names its successor.
- **The results cache is keyed on the backends that actually run.**

#### Vocabulary and axes (ADR-0050, ADR-0051, ADR-0058, ADR-0059)

- **A catalogue row's section (`functions:` / `methods:` / `attributes:`) has one meaning (ADR-0059)**: how the primitive is reached from its own module. `method` if called on an instance, `function` if called on the module, a type or a named global, `attribute` if read. Non-conforming rows sit in a shrink-only ledger.
- **The I/O-boundary vocabulary (ADR-0050) and the module key (ADR-0051) are declared axes.**
- **`Symbol.signature` is display-only (ADR-0058).** A gate limits which consumers may parse it, and Python's return type moves to `Symbol.meta["return_type"]`.
- **`env_read` splits off `host_info_read`**, so host and identity reads no longer count as secrets. **The shipped catalogues are stdlib-only** (ADR-0047), and four off-axis `call_construct` values are removed (ADR-0038).

#### What a linker declares

- **Activation is declared.** 25 of 61 linkers ran everywhere only because none was declared; they now say `always_on_unreviewed()`, and ADR-0055 refuses to tighten them without measurement.
- **`depends_on` names the passes a linker actually reads**, not the languages where its concept exists. Fourteen linkers are repaired.
- **`derived_from` names what an edge was derived from, or says why it cannot**; `[]` means "consumed no graph record" (`SCHEMA_VERSION` 0.20.13). Linker edges with a real derivation chain go 399 → 840.

#### Pass-silence reporting (ADR-0054, ADR-0056)

- **Every silent pass says why, in one field on one closed axis.** `limits.skipped_passes[].skip_reason_code` is renamed `silence_reason` (breaking, for a key one unreleased version old), and an unclassified skip reads `unreported` rather than "no files".
- **A zero is measured, not assumed.** A pass is no longer skipped as "no files" when its own enumeration would find work; eight linkers had read 14–834 files each and reported none.
- **Every survey prints silence summaries on stderr**, including any registered pass that produced no record.

#### Taint adjudication and reporting

- **Taint refutation is confirm-only in practice (ADR-0052).** The walk can still remove a flow, and `False` now does, but growing the set of removable flows is not worth pursuing.
- **An unadjudicated flow is reported once per situation** (envelope 2.0 → 2.1); six repositories had reported 359 flows for 78 situations.
- **Findings say which analysis produced them** (`analysis_method`) and what the data-flow walk concluded (`walk_verdict`, `walk_blocked_by`). **What `untrusted_input` asserts is written down**: a far-side party had a say in the value, not that it authored the bytes.

#### `dead-code-maybe`

- **The default view drops from 41.4% dead to 7.5% on this repository**, because public Python methods now get an exportedness verdict from their class. Re-baseline anything that relied on the old numbers.
- **A name mentioned in JSON, YAML, TOML, XML or HTML no longer counts as cross-language dispatch.** Candidates still withheld are listed in a new `cross_language_demoted` field (`DEAD_CODE_MAYBE_SCHEMA_VERSION` 0.2.0 → 0.3.0, additive).

#### Schema

- **`SCHEMA_VERSION` 0.20.1 → 0.20.13, and every step but one is additive.**
  - 0.20.2–0.20.5: `Edge.meta` gains `call_arg_shape`, `callee_name` (ADR-0036 Ruling 1), the bash per-call-site keys, and `io_target_kind`.
  - 0.20.6: `TaintFlowFinding` gains `walk_verdict` and `walk_blocked_by`.
  - 0.20.7–0.20.8: `AnalysisRun` gains `silence_reason`, and its axis gains `candidates_unresolved`.
  - 0.20.9–0.20.10: skipped passes gain `skip_reason_code`, then rename it to `silence_reason`. This rename is the one breaking step.
  - 0.20.11: `Symbol` and `Edge` gain `attribution` / `alternatives`, and `confidence_source` gains `corroborated`.
  - 0.20.12: `is_exported` becomes `true` / `false` / `null`.
  - 0.20.13: `derived_from` may be empty.
- **`is_exported` is `Optional[bool]`.** About ninety analyzers have no exportedness rule and had asserted "not exported"; the field now holds a value only when measured. **`VERIFY_CLAIMS_SCHEMA_VERSION` advances 2.0 → 2.4.**
- **`MetaKeySpec` gains `per_call_site`**, so a collapsed edge no longer reports one call site's fact for the whole relationship (a read-then-write had reported only the read, confirming a no-write claim: the ADR-0033 false-confirm class).
- **Solidity contract-member ids change** (members are `method`); regenerate rather than diff across the boundary.

### Fixed

#### verify-claims verdicts

- **One catalogue mistake had withheld every self-claim verdict.** Four `datetime` clock reads were catalogued as instance methods, so all 18 self-claims fell to `inconclusive`. A test now checks every Python method row against the real class.
- **A classified call no longer marks its module invisible** (Node's `process.on` / `send` / `cwd`, Python's `ctypes.cdll.LoadLibrary`).
- **`ssl.SSLObject` is no longer network I/O**, since the caller feeds it memory buffers. **`ddg_mixed` is documented for what it is**: usually no walk had been attempted, so read `walk_verdict`.
- **The coverage gate no longer counts a repository's own code as an unexamined dependency** (Rust `crate::`, JavaScript relative imports), and counts references once rather than once per nesting depth.
- **A synthetic call site carries its host file's language**, where one linker stamped `typescript` on `.js` calls and withheld every claim on them (ADR-0031). **A withheld verdict names the blocker that actually withheld it.**

#### Taint propagation

- **An unresolved bare-name call no longer installs a sanitizer that is not there.** A bare Java `doFinal(p)` had bound `javax.crypto.Cipher.doFinal` and deleted findings. Every language now requires positive evidence of the receiver: an exact qualified name, a module slot, or a callee name carrying its owner.
- **Four wrong walk answers.** `subprocess.Popen(tainted)` verified clean while `subprocess.run(tainted)` verified violated; a dispatch edge out of a type node is no longer data flow; an I/O primitive's return no longer inherits its argument's taint; and a module-less sink is no longer matched by bare name.
- **Taint reaches a JavaScript callback** registered with `addEventListener`, `http.createServer` or `process.on`. On eight repositories findings go 78 → 80 and one verdict moves `inconclusive` → `violated`; a callback handed to a sanitizer now installs a barrier.
- **The Python data-flow walk's answer is no longer thrown away.** It was stored under a key nothing read, so no method had walk-backed evidence; now 85% can. **JavaScript and TypeScript class methods reach the data-flow graph** (dash.js 0 → 766 of 766); arrow functions and function expressions still do not.
- **The coverage gate sees more of what the walk missed.** A statement whose def/use misses a name is reported (`unaccounted_names`), a call-free omission no longer licenses a refutation, and a recorded function no longer vouches for an unrecorded one. No verdict changes today.
- **The walk's accounted-for exits are pinned** as a census of five, and `fmt.Fprintf` / `fmt.Fprintln` are no longer treated as dead ends.
- **`verify-claims` no longer crashes with `RecursionError`** on deeply nested code, where it had exited 1, the violated-claim code. **A bash redirect to `/dev/null` is no longer a filesystem write.**

#### Call graph accuracy

- **A call is credited to the function that contains it, in 25 analyzers.** They had found the enclosing function by name, so overloads, redefinitions and same-named methods in different classes took each other's calls. They now use the declaration's position. Calls outside their caller's span go to 0 (for example D 15,126, Elixir 7,166, Kotlin 2,014), and a test fails on any analyzer that still anchors calls by name.
- **Related anchoring fixes**: a Haskell function's span covers all its equations (its id and `line_span` change); a `.vue` or `.svelte` callback is credited with its own calls; a Nix file's top-level function owns its calls; an Erlang `-ifdef` branch keeps its calls.
- **Seven constructs that emitted no call edge at all now do**: Python bare builtins, Go calls under a package-level `var` (every cobra `Run:` handler), Python calls on an external-typed instance field, Haskell zero-argument IO actions, Erlang `?LOG_*` macros, Rust grouped `use` lists, and calls inside a Nim exported proc (nitter 648 → 2,460 call edges).
- **An explicit import outranks a same-named project symbol** in Scala and Kotlin: `Process(cmd)` after `import scala.sys.process.Process` had bound to spark's own `Process`. Kotlin re-targets to the imported path; Scala leaves the call unresolved with the import path as its module, so it reaches its catalogue row.
- **A Nim call resolves only to a declaration its module can see**: its own file, the files `include` joins to it, and the exported declarations of modules it imports. 1,555 edges into private procs of modules the caller never imported are gone. Where several visible modules declare the name, confidence falls to 1/√N instead of a silent pick.
- **Elixir gives the same answer every run**: surveys had differed by 101 edges across hash seeds. Atom-module calls (`:ets.insert`) now emit, and qualified calls are no longer bound by bare name (202 false edges gone).
- **Swift and C# properties are back in the default map**, having been dropped as CSS noise (Kingfisher +680 call edges). C# accessors still carry no calls.
- **The GraphQL linkers emit edges** (apollo-server 0 → 128). A new `graphql-sdl-linker` reads schema types out of `gql` literals, and `graphql-linker` joins an operation to the field it selects.
- **Method-call recovery stops binding by name coincidence**: it no longer overrides a producer that named the module (precision 51% → 73%).
- **Receiver-typing fixes**: Python resolves a declared return type in the module that declares it; a Scala receiver's type survives a qualified or generic type (sbt hinted share 9.0% → 23.4%); Node's `fs.promises.*`, `process` and `performance` resolve (+1,195 edges off `external`); a JavaScript handler assignment (`ws.onmessage = h`) emits a registration edge.
- **C stamps the file's `#include` set on ambiguous bare calls**, so `send` / `recv` / `read` / `write` reach the catalogue; 15 of 21 verdicts move to `inconclusive`, none toward `confirmed`. **A Java wildcard import is a candidate package**, no longer a prefix that turned `System` into `java.io.System`.
- **An import edge's dst is a canonical id** in Objective-C, CSS and Solidity, and **a generated file's edges keep the file's path**.

#### The rust-analyzer and SCIP backends

- **The rust-analyzer backend's output is accounted for**: its records had named an analysis run never written out (1,308 validation violations, now 2).
- **Function-local `let` bindings are no longer nodes** (SCIP nodes 669 → 169), and **a reference is attributed to the function that makes it**.
- **Symbol kinds come from the producer's declaration.** Every free function had been a `method` and every enum variant a `class`; the two Rust backends now agree on kind for 133 of 148 paired records.
- **A missing binary, a crash and an unreadable index are told apart** (`dependency_unavailable`, `pass_crashed`, `unreported`) instead of all returning `None`.
- **Three shipped claims are retracted**, among them that the two Rust backends shared a `stable_id` (they shared 0 of 52).

#### Catalogue rows: direction, kind and reach

- **A constructor that builds a request is not the crossing.** Erlang's `ets.new`, Python's `urllib.request.Request`, Go's `http.NewRequest` and the `Req` / `Finch` builders had been credited one call early; the finding now sits at the call that sends. `urllib.request` is audited and declared complete.
- **Rows that invented taint from operations that read nothing are removed**: Haskell `IORef` / `MVar` / `STM` under `db_read`, `socket` / `bind` / `listen` in ten languages, JPA/JDBC builders and `io_lib:format`.
- **Server launch and connection setup stop creating taint sources (ADR-0049)**: 28 launch rows in Go, Python, Haskell and Erlang, and Go's eleven setup rows.
- **Standard input is `ipc_recv` in every catalogue**, with the call that transfers the bytes rowed (Java's `readLine` had been `fs_read`). **A launch that returns the child's output is a source** in eight languages.
- **A wrapper's boundary follows what it wraps**: Go's `bufio.NewScanner`, `io.WriteString` and `fmt.Fprint*` no longer carry one fixed boundary each.
- **Direction and family corrections across all fifteen catalogues.** A C socket call is classified by its address family, so an `AF_UNIX` channel is not network egress; Erlang's `io:read` is not `logging`; **a clock read is `host_info_read` everywhere.**
- **Go calls on stdlib package variables reach their boundary**: a new `package_variables` section types `http.DefaultClient`, `http.DefaultTransport` and `net.DefaultResolver` (79 false edges on keda, loki and grafana now reach `net/http`).
- **JDK statics are function-kind (ADR-0059), and Kotlin and Scala static calls reach their rows** (sbt 123 → 237 classified calls). **Scala's `Process(cmd).!` is classified** as `subprocess` and `fs_write`.
- **Swift's sixteen constructor rows are decided one by one**: eight that cross nothing are removed, three listeners become `net_listen`, and `NSFetchRequest` becomes `db_compose`.
- **Python and JavaScript complete their catalogues**: Python gains 41 module rows and an enumerated `builtins`, and JavaScript is audited and promoted to `provenance_declared`. Thirteen class-qualified receivers that had sent all 18 self-claims to `inconclusive` are adjudicated.

#### Symbol kinds, ids and pass accounting

- **The dead-code walk reaches a constructor's helpers through the class it constructs**, so a helper called only from `__init__` no longer reads as dead (21 revived on self-analysis, 103 on pretix, 74 on kserve; 0 newly dead). Dart is a declared gap.
- **Twenty-six sites emitted malformed ids**, and **`Edge.id` gets a validator** for its grammar (`edge:sha256:<16hex>`).
- **Ruby object creation emits `instantiates`**, and **Solidity contract members are `method`**.
- **Every edge producer names how it inferred the edge**; 51 sites had defaulted to `ast_call_direct`, and a lint now fails on omission.
- **`makefile` is no longer reported unanalysed** after the `make` pass ran.

#### Security and runtime safety

- **`--backend tree-sitter` actually disables the rust-analyzer backend** (ADR-0045). With the environment variable exported, opting out for one untrusted repository had still run its `build.rs`.
- **The brand scrub covers everything the scripts publish to the forge**, PR bodies included, and `scripts/check-forge-text-egress` makes every publishing site declare how its text is scrubbed.
- **A transcript watcher cannot outlive its session**, **`backend-agreement --out` writes through its safety-zone wrapper**, and **a survey that raises no longer leaves its file index behind**.

#### Performance

- **pretix's Python analysis goes 1700 s → 95 s (17.9×, byte-identical output)**: the symbol suffix index is built once per registry instead of once per resolver.

#### CI, release and developer workflow

- **`auto-pr` reports what actually happened.** A merge that landed decides the outcome (41 of 481 runs had merged and exited 1), every exit path records a terminal state, and its stderr is no longer silenced after the lock line.
- **`smart-test` selects the right tests.** A catalogue YAML, `conftest.py` or docs-only change now selects tests (each had selected none), `--full` includes the repo-root `tests/`, and it no longer writes another repository's manifest or empties the committed one.
- **The release scripts ship `hypergumbo-lang-scip-python`.** Added this cycle, it was in none of the release scripts' hard-coded package lists: 8.1.0 would have left it at 8.0.0, never built or uploaded it, and shipped a `hypergumbo[scip-python]` extra pinned to a version that was never published. `bump-version`, `release-check`, its coverage set, `release.yml` and `prepare-release` now list it, and a test compares each list against `packages/*/pyproject.toml`, running `bump-version` on a copy of the real manifests.
- **The self-claims drift gate runs on every scheduled CI run**, after a regression rode green `dev` for 63 commits.
- **Git notes are pushed** again; none had been since 2026-01-22.
- **hypergumbo works on Python 3.10 again** (an unguarded `import tomllib`). A killed `auto-pr` can no longer switch tracker self-healing off (see the tracker changelog), and test results no longer depend on test order.

### Documentation

- **[`docs/VERIFY-CLAIMS-SCOPE.md`](docs/VERIFY-CLAIMS-SCOPE.md) publishes what `verify-claims` cannot see**: all eight caveat kinds, the exit-code contract (`1` violated, `2` inconclusive, `3` caveated, `0` clean; `2` is not a pass), and the limits of a clean verdict.
- **The release notes are current**: `docs/RELEASE-NOTES-7.X.md` and `docs/RELEASE-NOTES-8.X.md` are written, and `prepare-release` now requires their `## Unreleased`.
- **New ADRs**: ADR-0046 to ADR-0051 and ADR-0053, with the surveys and audits behind them. **ADR-0055** declines to tighten linker activation, since the whole prize is 0.166% of pass time. **ADR-0056** rules on the pass-silence values that had no producer.
- **Module docstrings are audited again**: 39 of 44 flagged files had drifted (wrong edge and evidence type names, claimed constructs never extracted), and 24 gain functionality they had stopped describing.
- **Corrections**: the tracker `--json` flag placement in AGENTS.md and ADR-0013 (the documented form exited 2); the spec's module-matching rule; five ADR-0017 status markers, now telling "not implemented" from "implemented but unwired"; ADR-0006's type-inference table, which gains measured Objective-C and Swift rows; and the backend-agreement audit's phantom `stable_id` gap.

## [8.0.0] - 2026-08-20

### Summary

This cycle is dominated by one theme: **making `verify-claims` say only what it actually checked.** A series of channels through which the tool could answer `confirmed` without having looked are closed — a language with no I/O catalogue, a module the catalogue cannot adjudicate, a call site never classified, a method-shaped catalogue against an analyzer that emits no method calls, and a repo-supplied row that deletes the very sink that would have caught the claim. The verdict vocabulary gains the fourth value ADR-0016 §4 specified and never implemented, `confirmed_with_caveats` at **exit code 3**; `VERIFY_CLAIMS_SCHEMA_VERSION` advances 1.1 → **2.0**, the one non-additive bump, since a gate written `verify-claims … || exit 1` now fails where it used to pass.

Alongside, the substrate those verdicts rest on is widened: receiver typing reaches Python, Go, Java and C++, the I/O catalogue gains project-local overlays and descriptor-level stdlib rows, and data-flow wires four more languages' def/use extractors. Two runtime-safety holes close, the mypy strict ratchet becomes blocking and drains 1,080 → 672, and a quadratic in the fingerprint post-pass takes a cold `survey` from 517.7s to 220.0s. `SCHEMA_VERSION` advances 0.19.0 → 0.20.1.

### Added

#### verify-claims — verdicts, scope and disclosure

- **`confirmed_with_caveats` (exit code 3), for two caveat kinds (ADR-0016 §4).** A verdict held up by the analysed repository's own sanitizer, or clean except at named opaque launch sites, now carries a structured `caveats` list instead of an rc-0 pass indistinguishable from an earned one. The qualification is raised only where it discriminates: a shipped-catalogue sanitizer still earns plain `confirmed`.
- **A claims file declares its own denominator — `analysis_scope: shipped_artifact`.** The coverage gate demanded an opinion on every external call *in the repo*, so any new import anywhere re-broke the proof. Scope now derives from packaging metadata, checkable independently of the analysis under question: 154,505 → 36,230 edges and **81 opaque launch sites → 2**.
- **Verdicts disclose what they rested on.** `catalog_provenance` reports whether a catalogue came from the CLI or travelled with the repository; `dataflow_coverage` and `sanitizer_scope` state which languages have data-flow machinery wired, so a zero reads as "not expressible" rather than "not protected"; and findings report per-flow `analysis_method` and disclose sanitized and excluded flows instead of pruning them into silence.

#### I/O boundaries and data-flow

- **Project-local overlays let a repository declare its own dependencies' I/O.** `--io-primitives` and a claims-file `extra_catalogs.io_primitives` key merge user rows into the shipped catalogue, taking Python taint sinks 113 → 172. An overlay may also vouch that a module's surface is enumerated via `module_completeness`, which keeps `retrieved:` mandatory so an entry is a dated audit record rather than a switch.
- **Descriptor-level Python I/O is rowed and 47 modules carry dated audits** — the `os` fd families, `pathlib.Path`'s open/resolve/stat surface, the archive openers, `asyncio`'s subprocess pair and module-level `logging` emitters — with the catalogue gaining its first `env_write` section. Two refusals are deliberate: inert process-state reads are not rowed because `env_read` rows auto-derive taint sources, and `os.urandom` is not rowed because an auto-derived twin displaces the hand-written source.
- **Go, JavaScript, Rust and TypeScript reach the data-flow machinery**, via a Go def/use extractor and statement-level CFG (caddy builds 28,716 DDG edges over 1,635 symbols) plus extractors behind a four-property per-language gate. ADR-0017 §4 function summaries are wired into the walk, escape sites carry a closed-vocabulary `reason`, and per-function call coverage lets a partially-recorded walk return unknown rather than a removal-licensing `False`.

#### Analyzers, linkers and views

- **Framework dispatch is visible to taint, and Python argparse subcommands dispatch.** A new `argparse_dispatch` linker emits `dispatches_to` from `parser.set_defaults(func=handler)` to the resolved handler, and `dispatches_to` joins `TAINT_CALL_EDGE_TYPES` — the whole dispatch-linker family had been taint-invisible, so sources behind a dispatch boundary never minted.
- **Receiver typing across four languages.** Python types receivers from constructors, annotated parameters and allowlisted derivations, each gated on a positive import binding — trusting bare constructor names would have destroyed 61.5% of printed boundaries. Go types composite-literal receivers and derives the real package identifier from `/vN` import paths, removing 1,293 spurious external module slots.
- **Container-member emission parity across the fleet**, with enum members, variants, cases and constants now emitting for nine more languages behind a parity matrix; **the shell's own writes and reads are visible**, where bash redirection had produced zero edges; and **`dead-code-maybe` candidates carry a per-item `reachability` field** (1,747 of 2,107 are test-only), advancing `DEAD_CODE_MAYBE_SCHEMA_VERSION` 0.1.0 → 0.2.0.

#### Developer tooling and measurement

- **`--minimal` lets the ten commands that auto-run an analysis decline the side outputs they never read.** They fell back through one chokepoint that passed no side-emission flags, so a caller who typed `slice --files` also paid for three budget-tier previews, up to 25 handler slices, and sketch pre-computation. `smart-test` adopts it only behind a `--help` probe, since the pipx stable lags the working tree and an unrecognized argument would have silently routed every local run into a full suite.
- **Coverage-directed test selection ships in three phases**, folding per-test coverage into a persistent `block -> tests` index keyed on AST-block digests: a shadow phase reports what a coverage-driven selector would have chosen, Phase 2 unions that answer into the local run set, and Phase 3 (`pytest --narrow`) removes only what the index can *prove* irrelevant — 91 files / 1,680 tests / 19.3s becomes 68 / 1,085 / 14.0s. The committed manifest and the local run set are now separate variables, since CI runs whatever `.ci/affected-tests.txt` names.
- **A meta key declares how many writers may reach it, and the declaration is enforced.** Seven times in five months a `meta` slot several writers could reach held one value and the last writer silently erased the earlier ones; `MetaKeySpec` gains `write_discipline` written through one chokepoint, with `unaudited` the deliberate default so `check-meta-write-discipline` reports 82 of 87 keys as visible debt. Measurement instruments also land in-repo, including taint precision on real repositories for the first time (~41%).

### Changed

- **The mypy strict ratchet blocks merges, and its surface drains 1,080 → 672.** It was documented as blocking and was neither: the pipeline that actually gates merges ran `--mode=warning` behind `failure: ignore`.
- **`Symbol.span` is `Optional[Span]`.** The non-optional declaration laundered every span-site verdict past the checker; a span-less symbol now serializes as a schema-legal null rather than a fabricated zero span.
- **Go's 20 web-framework I/O rows move to a project-local overlay,** where they resolve against real import paths for the first time (0 → 6 framework chains), and **`status: complete` on an I/O catalogue is renamed `status: provenance_declared`** — the validator accepted `complete` while counting no rows, so the word asserted coverage nothing checked.
- **`compact` defaults to a connected core and its symbol budget is containment-monotone** (55/120 → 120/120 pairs), with `sketch` and `compact` ranking one population from a shared filter module; and **`auto-pr` reads mergeability as a tri-state** instead of closing green PRs before the forge has computed it.

### Removed

- **`Edge.quality` is removed** after its one-version deprecation window, having carried zero independent signal — `quality.score` equalled rounded `confidence` on all 110,533 corpus edges.
- **The self-hosted-Forgejo CI failover layer is deleted** — 981 lines plus the git shim and override plumbing — with a recurrence gate replacing the manual sweep; an offline drill passed 10,331 tests. Six documented ADR-0017 precision capabilities that do not run are no longer documented as if they did.

### Fixed

#### Honest verdicts — closing the "confirmed without looking" channels

- **A claim may only be confirmed over calls that were actually examined.** Examination moves from module-level name recognition to the individual call site: recognizing a module as stdlib, or holding *some* rows for it, no longer stands in for having adjudicated the call in front of you.
- **A clean verdict now requires that the analysis could have looked.** A language emitting call edges but shipping no I/O catalogue cannot support one, a taint claim needs **both** ends of a flow rather than either, a method-shaped catalogue with no method calls is inconclusive, an opaque launch is disclosed rather than double-counted into an unsatisfiable verdict, a repo-supplied row can no longer replace the shipped row that held a claim's only evidence, and the census and coverage check count one population where test fixtures had blocked every claim.

#### I/O boundary classification

- **A mode-decided primitive gets its mode from the analyzer.** `io_mode` was stamped at exactly one site in the tree, so C's `fopen(path, "w")` classified as a **read** — an examined negative for the boundary that was actually crossed.
- **A primitive catalogued under two boundaries now produces a chain for both**, where row order had silently picked one. A producer's opacity stamp is no longer erasable by a catalogue row, a C/C++ module slot is a disjunction of includes rather than one module name, constructors are call sites so the tagger can tag them (106 were untagged across six repos), and a directory is a virtualenv by content rather than by name — excluding on bare names had dropped 427 real source files across 39 repos.

#### Taint propagation and DDG precision

- **Attribute taint sources can start a flow at all**, where all five tree-sitter analyzers passed the *file* pseudo-symbol to `emit_module_attribute_refs`, anchoring the source to the file while its sink anchored to the function. **TypeScript and Groovy derive taint sinks at all** (TypeScript 0 → 83; Groovy 0/0 → 45 sources / 69 sinks).
- **The DDG forward walk actually runs**, so the `precise` label is earned rather than asserted (flows 149 → 193, one verdict flipping `confirmed` → `violated`). The index no longer launders taint between unrelated variables, and **the sanitizer gate read the wrong slot** — comparing a sanitizer's qualified name against the dst's *name* slot while production puts the receiver type in the *module* slot.

#### Security and runtime safety

- **Analysing a repository executed code from that repository.** `hypergumbo io-boundaries <hostile-repo>` ran an attacker-supplied program **6 times**, as the invoking user, at exit 0, silently — runtime subcommands shelled out to `git` with cwd inside the target, and three independent vectors were demonstrated on `git status` alone. Since the attacker names the filter driver no deny-list closes it; the fix is to not run `git status`, whose result fed only a cache-key digest now taken from the working tree.
- **Runtime filesystem and subprocess use is declared through safety-zone wrappers.** A new `repo_inspection` zone declares the runtime's git, gitleaks and rust-analyzer probe use, taking unsanitized `runtime-cli-no-host-fs` flows 370 → 0 and subprocess flows 33 → 0. The rust-analyzer nudge also stops firing when the backend is already running, having read `PATH` alone and never the `HYPERGUMBO_RUST_ANALYZER` gate.
- **`safety_zones` had no rename wrapper, so cache eviction wrote to `host_fs` unsanitized.** The module shipped `cache_write` / `cache_write_bytes` / `cache_rmtree` / `cache_write_zip` / `cache_unlink` / `cache_mkdir` and no rename of any zone, so `_archive_entry`'s two renames — publishing a `.partial` archive under its final name, and moving an evicted entry to the `.evicting-` scratch name — were bare for want of anything to call. Once `pathlib.Path`'s surface was rowed in this same cycle, `Path.rename` became a catalogued `host_fs` sink and `runtime-cli-no-host-fs` went `confirmed_with_caveats` → **`violated`** on exactly those two flows, reachable from `cmd_run` and `cmd_cache_status` via `_maybe_evict_cache`. The writes were always inside the cache; what was missing was the barrier that says so. New `cache_rename` guards **both** endpoints — the one way a rename's guard differs in shape from every single-path wrapper, since an in-zone source can still deposit bytes anywhere on the host. Unsanitized flows 2 → **0**, sanitized 85 → **87**: the flows are neutralised, not dropped. The gate that caught it is path-triggered on the claim surface and had not run for **63 commits**, so the regression sat on `dev` behind a green pipeline; the parity test that promises "a newly added wrapper cannot ship unenforced" keyed on `_rmtree`/`_unlink` and would have let a `_rename` past, and now does not.
- **`hypergumbo .` crashed with a HuggingFace connection error and wrote a zero-byte sketch whenever the embedding weights were absent** — on a tool whose claim is local-first, the documented quick-start was the one command that required the network. The cause is structural: `_has_sentence_transformers()` catches only `ImportError`, answering "is the library importable" when the requirement is "are the weights on disk". **SECURITY.md is now generated from the tool's own verdicts**, and the drift gate it claimed to have actually exists.

#### Cache lifecycle

- **The results cache is bounded, and eviction is a soft delete rather than an `rm`.** Measured: **5.3 GB in 27 entries for a single repo, all created the same day** — the state hash is whole-tree, so an actively-edited repo misses on nearly every run and nothing ever removed an entry. `HYPERGUMBO_CACHE_MAX_GB` (default 5.0 GiB, `0` disables) now evicts least-recently-used entries, and because the cache lives under `$HOME` they are **zipped rather than destroyed** — 6% of the original at 16× — with independent caps per artifact class (`HYPERGUMBO_SOFT_DELETE_SURVEYS_GB`, `HYPERGUMBO_SOFT_DELETE_SKETCHES_GB`).
- **What it refuses to touch is the substance of the feature.** Only whole entries matching the layout the tool itself writes; never a repo's newest entry; never one used within the last hour; never through a symlink leaving the cache zone. `HYPERGUMBO_CACHE_HONK_GB` stays independent of eviction, and `cache-status` only ever previews the eviction set.

#### Language analyzers and identity

- **Python** emits an external-module call edge for an attribute chain rooted at a local instead of nothing (2,155 new call edges on kserve), resolves read-write `@property` getters and captures annotated `self` fields; **Go** stops stamping `is_resolved=True` at four emit sites whose destination kind slot reads `unresolved`; and **route markers converge on one chokepoint**, every producer minting through `make_route_symbol` behind a name-slot gate.
- **Symbol identity conforms to the ADR-0036 grammar** — id parsing is anchored on the span token rather than slot count, so Rust's colon-bearing module paths resolve and four path-slot parsers collapse into one. **PHP's interface, trait and enum containers emit** with owner-qualified members (1 of 4 → 4 of 4), TypeScript records the `abstract` modifier, C++ emits pure virtual methods, and **34 duplicate node-text helpers collapse into one `None`-safe chokepoint** — 14 copies were filed, 35 found.

#### Performance

- **The python fingerprint locator was quadratic in file size; a cold `survey` drops 517.7s → 220.0s.** The per-symbol step re-walked the whole module to find the smallest node covering a span, costing `symbols(file) × nodes(file)` — **324.3s of a 517.7s cold run, 62.6% of wall** — in a post-pass carrying no `AnalysisRun` card, which is why the time had only ever been reached by subtracting pass durations from the wall clock. Bisecting a per-tree index takes it to **22.8s, 14.2×**, with semantics preserved exactly and 1 of 42,543 fingerprints changed.
- **The subprocess-CLI linker parsed every python file four times per survey; a cold analysis drops 162.4s → 139.1s.** Two scans each walked and `ast.parse`d the whole tree and each was called twice — once by the linker, once by a diagnostic that only wants a count. Sharing one memoized walk takes 4,488 parses and 16.0s to 1,123 and 3.7s.

#### Release gate, CI and developer workflow

- **`release-check` could not report a dependency finding: it died at the assignment.** Under `set -euo pipefail`, `AUDIT_OUTPUT=$(pip-audit …)` followed by a bare `AUDIT_EXIT=$?` terminates the script *at the assignment*, so the capture never ran and every check after it was skipped with it. The tests now **execute** the shipped block against a stub at exit 1, 2 and 127, with a differential proving the pre-fix form behaves differently.
- **Two fixable CVE sets are pinned away rather than ignored, and a dead ignore is removed.** `cryptography>=50.0.0` (PYSEC-2026-3552 and siblings) and `nltk>=3.10.0` (PYSEC-2026-3582 and siblings) join the local audit-env sync with `pyopenssl>=26.4.0`. `PYSEC-2026-597` was carried as "no fix available", which had stopped being true, while the diskcache carve-out **stays** since dropping it surfaces `PYSEC-2026-2447`. All ten `.gitleaksignore` fingerprints are retired: keyed `FILE:RULE:LINE`, one went dead when a commit netted out a line above it, unreported, for seven weeks.
- **CI gates fail closed rather than silently skipping.** The pytest gate no longer skips on a failed `git diff` or a rebased-away base commit (a push with 9 changed files ran zero tests and reported success), and four merge gates route through one default-deny verdict — a hung-runner check written against a 300 s threshold on a ~360 s suite had merged a PR while it was still pending. The CI clone is pinned to `partial: false`, the promisor default having cost **1,185,559 ms on first invocation against 19 ms on the second**.
- **`auto-pr` said it cleaned up the merged branch and deleted nothing — a 100% failure, not a flake.** `cleanup_local` ran `git branch -d`, but `auto-pr` merges via **rebase**, so the branch tip is never an ancestor of the updated base — precisely the ancestry test `-d` applies. Both it and the dead `git push --delete` beside it were written `2>/dev/null || true`, so the script reported success while doing nothing.
- **Gates stop reporting green on work they did not do.** The mypy ratchet failed open under `FORCE_COLOR`, reporting the whole error surface as zero against a baseline of 672; `smart-test` now preserves pytest's exit code and its per-PR selection sees edited root-level tests, hook directories and untracked fixtures; `ci-debug` had reported "1556 passed" from a cron gate on a commit it never ran on; the G1 validator ratchet is drained where it had been red on dev and unreported per-PR; and the framework-pattern cache is keyed on the resolved directory rather than the framework id alone, which had cached `None` and erased concept-derived entrypoints for every symbol analyzed afterwards in the same process.

### Documentation

- **A five-pass spec-and-ADR consistency audit: ~30 defects, every corrected number re-derived from the module's own registry rather than a grep.** The decisions were sound — no two ADRs rule opposite ways, and no spec passage contradicts an ADR's ruling. What had drifted was the status-and-count layer: linkers `57` → **`61`**, `taxonomy.py` languages `86` → **`89`**, I/O catalogue languages `16` → **`17`**, the `evidence_type` axis split `114/11` → **`115/10`**, `Symbol.meta` keys `47` → **`50`**, `schema_version` `0.14.4` → **`0.20.1`**, and `VERIFY_CLAIMS_SCHEMA_VERSION` `1.8` → **`2.0`**; `dead-code-maybe` moves to its own `DEAD_CODE_MAYBE_SCHEMA_VERSION` rather than the shared `READ_VIEW_SCHEMA_VERSION`.
- **The class of drift becomes a test rather than a proofread.** `test_spec_ir_contract.py` asserts that every published schema property is named in the spec, that §6's nullability matches `ir.Symbol`, that every glyph is a legend row, that every subcommand is documented, and that §8's and §9's entrypoint tables equal the `confidence=` literals the detector emits — read from the **AST**, since a regex also matches the values quoted in the module's own docstring. `test_spec_linker_count.py` pins the spec and `LINKERS.md` to `list_registered()`; `test_adr_readme_index_sync.py` fails when the index reads softer than its ADR.
- **The ADR corpus is brought back under `docs/adr/README.md`'s lifecycle law** — a `grep` of the status line must not lie, and supersession is symmetric and by-number. ADR-0019 and ADR-0020 read `Proposed` for work shipped in tracker v0.2.0, ADR-0005 was conditional on a condition that had already fired, ADR-0039 read a bare "Accepted" for a decision shipped in full, ADR-0036 and ADR-0024 read softer in the index than in their own files, and six ADRs carried no top-of-file status line. Four supersession records were one-sided: ADR-0034 named ADR-0036 while ADR-0036's `Supersedes:` read `—`, and ADR-0024's settlement by ADR-0038 and both ADR-3aaa extensions (ADR-3bbb, ADR-3ccc) were recorded from one side. ADR-0012 restated `45 linkers` and `104 analyzers` against a live registry of **61** and **118**, so the totals give way to registry pointers; and the spec gained citations to ADR-0029, ADR-0034, ADR-0044 and ADR-0022.
- **The spec's IR contract is re-anchored to the dataclass and the published schema.** Four fields declared non-nullable are optional in code and `docs/schema.json` alike — `language` since ADR-0031, `span` since `SCHEMA_VERSION` 0.20.1, plus `fingerprint` (an `hgfp2:` hash since ADR-0032 demolished Format 1) and `quality`. `dst_ref` — ADR-0037 ruling 1's source of truth for external-target identity — and `Symbol.cyclomatic_complexity` are documented for the first time, taking undocumented schema properties 2 → **0**; §6 lists all 30 `Symbol` fields where it had listed 17, and §3 all 26 subcommands where it had named 11. `docs/schema.json` is generated from the registered meta-key vocabulary (`Edge.meta` 2 → 34, `Symbol.meta` 0 → 47) with `profile` reconciled to the producer (ADR-0028), and `LINKERS.md` gains four missing linkers, each declaring its ADR-3bbb subcategory.
- **Module docstrings: successive staleness audits correct drift across analyzers, linkers and core modules.** False claims go: `py.py` stated the opposite of the shipped `stable_id` contract, which folds `name`, `qualified_name` and the file-anchored `containing_stable_id` (ADR-0035 §2); `sketch.py` described its Header and Overview contents inverted; `verify_claims.py` enumerated three verdicts where the code returns a fourth. Thirty-seven modules gain functionality they had stopped describing, and the vocabulary retired by the ADR-0023 §6 and ADR-0027 folds is swept out of the docstrings still presenting it as live.
- **Every ADR line-number citation becomes a symbol citation — 274 references across 29 ADRs**, since a `path.py:NNN` pointer rots silently as code slides beneath it; ADR-0040 had cited three **Edge** fields at lines inside **Symbol**. References whose named code no longer exists are marked historical rather than re-pointed (ADR-0042's `find_behavior_map`, ADR-0041's retired tier-min relabeling, ADR-0029's deleted helper), and symbol citations rot too, just louder — the sweep caught an already-broken `::` pointer in ADR-0008. Separately, the `status:` field on I/O catalogues is recorded as a confirmed conceptual leak while the `Symbol.kind` type-family audit **rejects** the suspected leak, adding a `type_family` taxonomy that gives Swift protocols interface dispatch (ADR-0024); the `rust-analyzer` backend's execution of `build.rs` is disclosed at all three opt-in sites; and ADR-0016's prohibition is clarified to cover a *launched program's* I/O, not the shell's own.

## [7.0.0] - 2026-07-27

### Summary

This cycle hardens the analysis substrate and the CLI contract and completes the edge-vocabulary canonicalization. Two threads dominate. **Symbol-kind emission parity**: field- and variable-kind `Symbol`s now emit across ~20 languages behind a shrink-only parity gate. **Python call-graph resolution** is overhauled — C3-linearization MRO for inherited methods, cross-file `self.method()` / dependency-injection resolution, module-constant / re-export / workspace-sibling resolution to real first-party nodes, function aliases, and closure reachability — collapsing a large class of dead-code false positives; the cross-language receiver-misbind funnels are closed fleet-wide.

Alongside: the CLI standardizes on `--format {text,json}` across all read views behind one schema-envelope gateway with strict input validation (`rc=2` / `rc=1` errors); confidence becomes evidence-derived (ADR-0039) with ranking prominence separated onto a new `rank_score`; supply-chain tiers are redefined as pure distance with `directness` / `ecosystem` stamps (ADR-0041); and the edge/vocabulary axes are canonicalized and de-overloaded (ADR-0023/0027/0028/0031/0038). The ADR-0023 `endpoint_shape`→`relationship` fold **completes** — the long-tail values and the sibling `pending_classification` family both fold to canonical relationships + `meta`, draining `Edge.edge_type` to a single `relationship` axis. `hypergumbo survey` becomes the primary analysis verb (ADR-0042). SCHEMA_VERSION advances 0.14.2 → 0.19.0.

### Added

- **Supply-chain summary gains a `directness` sub-bucket + `limits.tier_filtered_files`. SCHEMA_VERSION 0.18.0 → 0.19.0.** `supply_chain_summary.external_dep` now carries a `directness` breakdown (`{direct, transitive, undeclared, unknown}`) mirroring the existing `ecosystem` sub-bucket — giving the ADR-0041 §2 `directness` meta stamp a report-only reader instead of leaving it write-only (tier-3 nodes outside the manifest-backed languages fall into `unknown`, exactly as `ecosystem` handles missing provenance). And a supply-chain **tier drop** — e.g. a DERIVED tier-4 file excluded by the default `effective_tier=3` filter — now records the dropped file paths in `limits.tier_filtered_files` (present-when-populated); previously the file's symbols and edges vanished with no diagnostic (`analysis_incomplete` stayed False, `failed_files` empty), so `max_tier_applied` said *why* but nothing said *what*.
- **Field- and variable-kind `Symbol`s emit across ~20 languages.** Struct/class/record members emit `kind="field"` anchored to their type and module/top-level bindings emit `kind="variable"`, with declared types in `signature` and access modifiers driving `is_exported`; function-body locals are excluded and fields stay out of call-graph resolution. C#/Java/TS field declarations attach DI/ORM/reactive decorators (`@Autowired`, `[Column]`, Lit `@property`) as `decorated_by` edges.
- **Emission-parity gate with an identity-field column.** A per-`(language, construct)` matrix locks `emits_variable`/`emits_field` coverage as a shrink-only ratchet (skipping constructs a language lacks), and gains a `shape_id` column — its first identity-field cell — closing the blind spot that let a `csharp shape_id=None` regression slip past every standing test.
- **All eight read views standardize on `--format {text,json}`.** `io-boundaries` and `verify-claims` adopt the canonical flag (`--json` kept as an alias); `cache-status`, `catalog`, and `routes` gain `--format json` emitting `{schema_version, view, …}` envelopes. A new `load_substrate()` chokepoint validates every `--input` consumer (malformed JSON / missing `nodes` / wrong `view` → `SubstrateError` `rc=2`; version mismatch warns), `explain` gains `--language` / `--file` / `--first` / `--limit` disambiguation, and `sketch --no-comparison-sketches` opts out of comparison sketches for batch runs.
- **`hypergumbo repeat-finder` — structural-clone / refactoring-lead detection.** A new read-view groups symbols by `(language, shape_id)` to surface copy-paste / extract-helper candidates, activating `shape_id`'s one non-redundant capability over `fingerprint` (spec §367). Trivial clusters (complexity below `--min-complexity`) are dropped and production clones headline, with test-only clones a labeled disclosure bucket; text and a `{schema_version, view: "repeat_finder", …}` JSON envelope.
- **`hypergumbo survey` is the primary analysis verb; `survey.json` the default artifact (ADR-0042).** The canonical filename plus four historical aliases resolve through one `find_survey_in_dir()` discovery primitive and the `load_substrate` read chokepoint (which warns on a legacy basename). `hypergumbo run`, the legacy filenames, and the `behavior_map_io`→`survey_io` module / `run_behavior_map`→`run_survey` function renames all survive as deprecation shims for one minor version; docs rename the artifact concept "behavior map" → "survey" while the on-disk `view` discriminator stays `"behavior_map"` for schema compatibility.
- **Receiver-type-dispatch linker — shared substrate for extension / UFCS calls.** A new Infrastructure linker resolves an unresolved `x.foo()` carrying a `receiver_type_hint` to an extension method or a UFCS free function whose receiver / first-parameter type matches — one receiver-type-keyed search unifying the two non-hierarchy call forms, with a new `ast_call_ufcs` evidence_type. Kotlin extension-call and D UFCS resolution move onto it (the analyzers emit the hint rather than resolving in-place), Scala trait-linearization + Swift superclass / protocol-extension MRO walkers join the `inherited_calls` linker, subprocess→CLI joins expand to Python Fire and argparse subcommands, and Python nested-function resolution walks the full LEGB scope chain. A new Framework linker recovers Caddy's reflective plugin dispatch, emitting `dispatches_to` edges from each module's `CaddyModule()` marker to its handler methods.
- **Route detection & entrypoints.** Route frameworks (Flask, Express, FastAPI, …) import-promote on bare imports without a manifest via a curated allowlist; a new `routes` module centralizes detection behind `route_of()` / `is_route()`; `EntrypointKind` becomes a catalog-derived axis and entrypoint records gain a `meta` provenance dict. SCHEMA_VERSION 0.14.2 → 0.14.3.
- **Confidence-separation field substrate (ADR-0039).** `Edge.confidence_source` (`evidence_derived` / `emitter_constant` / `composite`) makes the migration off hardcoded constants machine-readable, and `Edge.rank_score` / `Entrypoint.rank_score` become the ranking-prominence home (initialized from `confidence`, so published values are unchanged until the producer relocation lands); a guard flags any emitter shipping one constant across many edges. SCHEMA_VERSION 0.14.4 → 0.14.5.
- **`profile.framework_evidence` traces each declared framework to its importing nodes.** `profile.frameworks` named frameworks with no graph anchor; the framework-to-importer join is now kept as `{framework: [node_id, …]}` (prod, non-test, language-gated), absent rather than empty when a manifest framework never appears in an import edge.
- **Symbol identity & axes.** Route / event / boundary / config symbol ids carry real kind-slots (ADR-0036) with framework role moved to `meta`; a computed `Symbol.visibility` replaces the asymmetric `modifiers` encoding (SCHEMA_VERSION → 0.14.4); the producer-side axis-coherence linter descends nested emit helpers as a shrink-only ratchet; Python variable / field symbols and previously-null callable / config-analyzer declarations gain a structural `shape_id` / typed `stable_id` (additive — no scheme bump, since null→value gap-fills do not alter an existing value); bash external programs surface as a `command_launch` io-boundary cohort; general `.yaml`/`.yml` files get file-anchor nodes; and `slice --entry X --io-boundary <cat>` filters a slice to a boundary.

#### Codeberg → GitHub + Woodpecker CI migration

The GitHub + self-hosted-Woodpecker backend landed as dormant dual-mode code alongside the live Codeberg/AGit path, then **cut over** this cycle — `origin` is now GitHub, PRs and CI run on GitHub + self-hosted Woodpecker, and Codeberg is retained as a passive mirror. The backend, as built:

- **The forge tooling gains a backend-aware GitHub path.** `scripts/lib/forgejo-api.sh` sets `FORGE_BACKEND` from the origin host and dispatches the GitHub-specific divergences (auth headers, `api.github.com` base, `merged_at`, rebase-merge, a Woodpecker-URL log degrade behind Cloudflare Access) to a new `scripts/lib/github-api.sh`, with a shared `resolve_forge_token` for the failover-aware credential and a `poll_ci` that tolerates GitHub's single combined commit-status. The maintainer scripts (`auto-pr`, `contribute`, `ci-debug`) gain matching GitHub write arms — plain-branch push + PR create, `gh pr create` for contributors, Woodpecker-status rendering — all inert on the Forgejo backend, which stays byte-for-byte behavior-preserving.
- **The GitHub maintainer PAT (`HG_GITHUB_TOKEN`) is documented and governance-sanctioned.** `.env.template` documents the dedicated local PAT `resolve_forge_token` reads on the github backend (falling back to `FORGEJO_TOKEN` while Codeberg is origin, so it stays blank-safe today), and AGENTS.md's §Secrets exception list is amended to permit it.
- **CODEOWNERS migrated to GitHub glob syntax + full governance coverage.** The review gate is rewritten from Forgejo/Gitea regex to GitHub globs and expanded from 5 entries to the complete AGENTS.md §Governance-Files surface, kept in sync with that list by a rot-guard test.
- **Woodpecker CI lands as a `.woodpecker/` folder** — a container-based (`python:3.11-bookworm`) port of the GitHub Actions CI, active on GitHub + self-hosted Woodpecker and inert on Codeberg/Forgejo (which reads `.github/workflows/**`). Three workflows: the per-PR gate `woodpecker.yml` (preserving the committed `.ci/affected-tests.txt` smart-test contract and the required `ci/woodpecker/pr/woodpecker` status context), `full-suite.yml` (whole-codebase `--cov-fail-under=100` + the self-tree validation ratchet, on a cron), and `nightly.yml` (the py3.10–3.13 matrix + `integration-test --quick`).
- **The release pipeline runs on GitHub Actions.** `release.yml` builds on `ubuntu-latest` and publishes to PyPI (twine) plus a GitHub Release (`gh release create`, using the Actions-injected `GITHUB_TOKEN`); multi-Python + integration verification moved to the Woodpecker `nightly` cron, and the obsolete Codeberg release-mirror workflow is removed.

### Changed

#### Edge-type vocabulary — `endpoint_shape` + `pending_classification` folds complete (SCHEMA_VERSION 0.14.6 → 0.18.0)

- **The long-tail `endpoint_shape` values and the sibling `pending_classification` family fold to canonical relationships + `meta`, draining `Edge.edge_type` to a single `relationship` axis (ADR-0023 §6).** Each value folds to the relationship it is, its construct / protocol flavor preserved in `meta` (protocol-call families → `calls`, `links_to` / `renders` → `references`, template & mixin → `includes` / `extends`, and so on), then the dead registry entries are pruned — 50 → 25 edge types. Consumers already read the canonical types, so behavior is unchanged apart from the label + `meta`; because `implements_rpc` was call-like (traced for taint / I/O / ranking / slice) a shared `is_grpc_rpc_implementation` predicate transfers that coupling to its folded form. A behavior map produced before the migration no longer validates against the enum.
- **`access_mode` applicability census complete.** With both non-relationship axes drained, every one of the 25 edge types is classified applicable-XOR-N/A, so a consumer reading `access_mode=None` can always distinguish "the question does not apply" from "missing data", locked by a total-census property test.

#### Confidence derivation (ADR-0039)

- **Analyzer edge `confidence` is derived from the inference pathway, not hardcoded.** `Edge.create` derives confidence from `evidence_type` when omitted and analyzer sites drop their hardcoded values (`confidence_model` v1 → v2); linker edges keep explicit confidences (a separate match-quality model).
- **Containment and type-hierarchy confidence is separated from ranking, ending the reliability inversion.** The containment `naming_convention` heuristic hardcoded `confidence=1.0` above the structurally-certain `span_overlap`; it now seeds in-band at 0.85 and derives, and the type-hierarchy fan-out dampener + test penalty relocate to `rank_score` (which the ranking filter re-keys onto), so high-fan-out dispatch edges stay demoted from centrality without undershooting the documented floor.
- **Entrypoint `confidence` becomes pure detection reliability; ranking adjustments move to `Entrypoint.rank_score`.** The test / utility / vendor penalties, library-export demotion, and in/out-degree boosts that used to mutate `confidence` in place now accumulate on `rank_score`, with the entrypoint sort, `MIN_ENTRYPOINT_CONFIDENCE` filter, sketch sorts, and slice seed-selection all re-keyed. Spec §12 is reconciled to the implemented model.

#### CLI, metrics & meta-layer honesty

- **Read-view JSON single-sources one envelope and one version**, and `verify-claims --json` now emits a versioned object instead of a bare array (breaking for array-parsing consumers). `explain` errors on an ambiguous symbol name instead of iterating every match, and `io_primitives` catalog completeness is disclosed via a stderr warning when a query targets an `in_progress` language.
- **Reporting lists are present only when non-empty.** The `analysis_runs[]` / `limits` failure lists, `nodes[].quality`, and `resolution_quality` on the unresolved give-up branch are omitted rather than serialized empty or misleading, and `analysis_runs[]` is written in a deterministic `started_at` order.
- **Metrics accounting corrected.** `metrics.languages.<lang>.files` is populated node-derived, `total_files` excludes the `<external>` sentinel, `io-boundaries` `total_io_edges` counts only the verified surface (view schema → 2.0), and the AnalysisRun `repo_fingerprint` field carries the `sha256:` scheme prefix (`repo_fingerprint_scheme` v1 → v2). `compact` defaults to centrality-ranked selection (design ruling D12) and `is_exported` reads from `visibility`.
- **`reproducibility_context.captured.grammars` reflects grammars actually used, not all installed.** It was seeded at map-init with every installed `tree-sitter-*` dist (51 on a typical dev box), ~38 of them for languages that produced zero nodes; a finalize sub-step now prunes it to the grammars whose analyzer pass emitted ≥1 node, and expands the single masked `tree-sitter-language-pack` entry into distinct `tree-sitter-language-pack:<lang>` entries for the pack languages actually used. An ast-only repo (e.g. python) carries no `grammars` key. The `analyzer_identity` cache key stays install-scoped (unchanged — it must invalidate on any grammar upgrade, even unexercised ones).
- **Inline `kind=file` nodes span the whole file, not just line 1.** The `create_file_symbols` path (used by ~13 tree-sitter analyzers — haskell, elm, dart, ocaml, …) minted the file node with a degenerate `Span(1,0,1,0)`, so its structural fingerprint hashed only the first physical line — often a shebang/comment that filters to empty, yielding a needless `null`. It now spans the parsed extent (`end_point`), matching the bash / js-ts inline minters and the synthesis paths; file-node identity is unaffected (`id`/`stable_id` are span-independent). The bash/ts/go/rust/swift file-node nulls the item originally named are spec-permitted honest-nulls from whole-file parse errors (unchanged), and spec §372's stale "bash has no grammar in the pack" note is corrected — bash now resolves via the language pack.
- **rust-analyzer SCIP symbols keep `stable_id` parity with `rust.py` regardless of the working directory.** The SCIP source reader read `doc.relative_path` (a repo-relative path like `src/lib.rs`) against the process CWD, so any survey run from outside the repo root (absolute-path invocations, monorepo sub-roots, CI runners) failed the read, silently skipped the stable_id parity reassignment, and left the SCIP symbol with a raw-moniker id diverging from the tree-sitter anchor — double-counting Rust functions across the two backends. The reader is now anchored at `repo_root` (upholds the byte-parity contract, ADR-0035 v7). **Correction (INV-dolud, 2026-09-18):** the anchoring fix was real, but the parity it preserved has never held on production input — the helper requires the item span and rust-analyzer supplies the identifier-token range, so 0 of 52 functions emitted by both arms share a `stable_id` on aardvark-dns. The two arms carry independent identities pending WI-gojum.
- **`kind="template"` view-template nodes get a `stable_id`.** The view-template linker minted template stand-ins with a `language` but no `stable_id`, and — being neither a producer-stamped kind nor one of the fourteen backstop kinds — they fell through `populate_kind_stable_ids` to `None` (the last real residual of the synthetic-identity umbrella, which has no single stamping chokepoint by design). `template` now backstops through the shared kind-scoped formula, with `kind` folded into the hash so a template stays distinct from a `file` node at the same path.
- **Eight Python-implemented analyzers stamp `toolchain.name = "python"`, not the analyzed language.** `matlab`, `robot`, `racket`, `purescript`, `puppet`, `rst`, `meson`, and `circom` hand-set `AnalysisRun.toolchain = {"name": "<language>", "version": "unknown"}`, mislabeling the *analyzed* language as the *analyzing* toolchain (these are regex/AST Python analyzers with no tree-sitter grammar). They now use `_get_python_toolchain()` (real interpreter version). Cosmetic — `toolchain.name` feeds only the external `run_signature` (no internal consumer; recomputed at finalize), so no schema bump and no functional change.

#### Edge semantics & supply-chain tiers

- **Edge / vocabulary axes canonicalized and de-overloaded.** `access_mode` gains a declared per-edge-type applicability matrix with FFI direction-smuggling moved to a `data_direction` meta key (ADR-0038); `high_risk` narrows to a display-only subprocess marker (ADR-0016); route transport moves to a `route_protocol` axis (ADR-0031); overloaded `edge.meta` keys split to single referents and ten linker vocabularies register in `MetaKeySpec` (ADR-0023/0024); evidence types fold to the canonical registry, `evidence_lang` is central-stamped, and the dead `evidence_spans` field is removed (ADR-0028/0040); linker `pass_id`s conform to the `-linker` suffix; `framework_dispatch` is documented as one coherent dispatch-convention axis; the `receiver` key is documented as a per-language fold-residue; `inherits` is treated structurally by slice and ranking (via an `INHERITANCE_EDGE_TYPES` registry) so Solidity hierarchies no longer leak into forward slices; and `Symbol.origin` synthesis values become legitimate synthetic pass-ids (ADR-0044).
- **Supply-chain tier names distance only (ADR-0041).** Declared third-party deps drop from tier 2 to tier 3 with the declaration re-emitted as a `directness` stamp (direct / transitive / undeclared) and boundary nodes carrying an `ecosystem` (stdlib / third_party) stamp; in-repo role files (examples / docs / fuzz / bench) and generated routes become tier 1, leaving `internal_package_roots` the sole tier-2 producer. Test-code classification is unified across the framework-dispatch and content-scanning linkers (no more phantom production edges from test-fixture strings), monorepo workspace siblings no longer mislabel as third-party in either the imported-node or the dependency-declaration facet, and `supply_chain_summary` drops a phantom `by_tier` schema wrapper and counts only file nodes in `.files`.
- **ADR-0041 tier-axis follow-through: vestigial config removed, stale `(tier 2)` annotations corrected.** The `SupplyChainConfig.analysis_tiers` field — round-tripped through `to_dict`/`from_dict` but never read (its only consumer was unbuilt ADR-0004 pseudocode; symbol extraction gates on Tiers 1-2 + the ANALYZABLE role via file classification) — was deleted. Four stale `(tier 2)` annotations that survived the ADR-0041 redefinition are corrected to match the code: the `DependencyManifest` boundary-node docstring, the `DOCUMENTATION_PATTERNS`/`FUZZ_BENCH_PATTERNS` headers, the `by_supply_chain_tier` `edges`-view comment, and the taxonomy + spec symbol-extraction rows.

#### Dev workflow

- **`auto-pr` / `merge-pr` recover from Codeberg DB desync** via a branch-push fallback and a merge resync-retry, verifying success by PR record or git ground truth.
- **`ci-failover disengage-cleanup` no longer aborts with SIGPIPE (141)** before removing the failover flag/shim: two `echo … | head -1` summary pipelines under `set -o pipefail` could 141-kill `echo` when `head` closed the pipe early, leaving failover half-torn-down; both now use a here-string.

### Deprecated

- **`Edge.quality` (`{score, reason}`) is deprecated (ADR-0039 ruling 4).** It carries zero independent signal — `score` mirrors `confidence` on every verification-corpus edge and `reason` encodes the emitter mechanism, not a confidence tier. The `deprecated` annotation lands now (SCHEMA_VERSION 0.14.5 → 0.14.6); the field is still emitted this release and removed the next, per the one-version window. Read `confidence` + `confidence_source` + `is_resolved` instead. (`Symbol.quality` is a separate field, not in scope.)

### Fixed

- **`supply_chain_tier` stops carrying the "don't reclassify" mechanism (ADR-0041 §1).** Six protocol linkers (Tauri IPC, wasm-bindgen, message-dispatch, `@hg:` annotations, Yjs CRDT, Solidity ABI) stamped `supply_chain_tier=2` on their synthetic stand-in nodes purely to trip the `_classify_symbols` skip-guard (which bypassed any symbol with `tier != 1`) — encoding a *mechanism* ("this is a synthetic placeholder, don't reclassify it by host-file path") in a field ADR-0041 §1 reserves for supply-chain **distance** only, and mislabeling those nodes `internal_dep`. The skip now keys on each node's `protocol_origin` field (the canonical ADR-0031 synthetic-stand-in marker, already so-treated at the read boundary), so all 14 tier-2 stamps are dropped and the nodes carry their honest first-party (tier-1) distance while still being skipped from host-path reclassification. `supply_chain_summary` per-tier `symbols` counts shift accordingly (the synthetic nodes are non-`file`, so per-tier `files` counts are unaffected).

#### Migration — first-real-Woodpecker-run red tests (Codeberg → GitHub)

- **RCT public-API pin + `connectivity` docs reconciled with the D12 default flip.** Three docstrings and the RCT pin still asserted the pre-D12 `connectivity=True` default; the first real GitHub/Woodpecker full-suite run surfaced the drift.
- **The per-PR Woodpecker gate's `pytest` step installs `jq`.** Agent-infra bash-hook tests (`session_start_logic.sh`) shell out to it; without `jq` the clean container silently skipped five assertions.
- **`generate-architecture --check` is rebase-stable.** GitHub's rebase-merge rewrites merged SHAs, orphaning ARCHITECTURE.md's recorded SHA and red-lighting the next PR's freshness gate; it now keys on `commit_count` distance, which survives rebase.
- **Tracker auto-sync's Woodpecker CI slimmed to `tracker-validate` only.** A `non_tracker_paths` filter drops `hook-tests`/`prepare-git`/`dco` for tracker-ops-only PRs — four container steps that had outrun `do_sync`'s CI-poll timeout and stranded auto-sync.

#### Cross-language call-graph precision — unresolvable-receiver misbinds

- **Unresolvable-receiver calls no longer misbind to an arbitrary same-named internal def, fleet-wide.** A call whose target class couldn't be resolved fell through to a bare short-name lookup and bound to the first same-named method (the Scala `copy` / `setTo`, Swift `create` / `delete` / `run`, and analogous funnels), fabricating thousands of dead-code false-positive magnet edges. A shared `defer_bare_method_call` gate — wired into fourteen analyzers (scala, swift, go, rust, php, js/ts, csharp, groovy, dart, lua, zig, cpp, objc) — withholds a weak short-name bind to a cross-class `method` as an honest unresolved external, while the `inherited_calls` Site-1 MRO walker (registered for the eight inheriting languages) recovers a genuinely-inherited call. Free functions, same-class implicit-`self`, and strong / import-scoped matches still resolve; the discipline is to withhold, never pick-first.
- **Untyped-receiver method-call magnets are demoted at finalize.** An untyped-receiver call (`d.Val()`) whose receiver type can't be inferred still collapsed unrelated call sites onto one `Owner.method`; a language-agnostic detector now demotes the two cleanly-harmful sub-classes — a production→test-helper misbind and a stdlib-interface-method shadow (`Close` / `Parse` / `Len` / …) — to unresolved externals at a finalize sub-step, gated by a durable `spec_validator` check (`no_harmful_receiver_blind_magnets`) that shares the exact predicate so gate and demotion can never drift. Correct-but-unprovable binds (the Rust trait-dispatch funnel) are deliberately kept as ADR-0012 scope, and Rust `Type::method()` scoped calls are marked `receiver=qualified` so a resolved associated-function call is not counted as receiver-blind.

#### Python call-graph resolution

- **Inherited-method calls resolve across the class hierarchy.** Dispatch walks a true C3-linearization MRO (fixing uneven-depth diamonds), resolves cross-file `self.method()` / `self.field.method()` dependency-injection calls via enclosing-class and field-type hints, biases to unresolved when a builtin base shadows an in-tree method (ADR-0029), and disambiguates same-short-name classes and fields.
- **Imports, re-exports, and submodule reads resolve to real first-party nodes.** Module-constant attribute reads, non-package facade re-exports, imported module-level constants, workspace-sibling imports, and symbols defined in `__init__.py` now resolve to the real in-tree node instead of a phantom `external_symbol` twin; in-tree submodule reads emit a `references` edge to the file node and co-referent module aliases retarget instead of self-shadowing. Cross-*package* submodule reads remain a tracked residual.
- **Scope-shadow, alias, and closure gaps closed.** The `module_attr_ref` / `references` retargets no longer mint a confidently-wrong edge when a name is rebound via closure capture or a module-scope reassignment (a missed retarget is a safe phantom, never a wrong edge); module-level function aliases resolve to the real body, closure-factory decorators become reachable via `dispatches_to`, `@property` reads resolve to the in-repo getter, and cross-language dispatch no longer binds to a same-name class in another language.
- **External / stdlib base classes emit unresolved-external `extends` edges instead of being dropped, for every OO language.** A base that resolves to no in-tree symbol is now represented at the framework-agnostic inheritance-linker chokepoint as an `is_resolved=False` extends edge to a boundary node (generalizing the Python + JS/TS fallbacks to Kotlin, Ruby, Java, C#, Scala, PHP, Swift, and recovering dotted bases like `argparse.ArgumentParser`), and external PascalCase constructors (`Path()`, `MagicMock()`) now type as `instantiates` rather than a plain `calls`, so `instantiates` records external constructions instead of zero.

#### Symbol-kind emission & identity

- **Per-language emission fixes.** Go module-variables gate on package scope, Swift fields require a type-body parent, Julia `const` / Elixir `quote`-block `def`s / Nim exported procs extract correctly, JS/TS generators / const-bound expressions / callbacks / IIFEs and CommonJS `require()` reach parity, and Java emits an `imports` edge per declaration (the last holdout). C# / Swift member attribution is corrected — a user-typed property named after its return type, a cross-file `new X()` landing on the class rather than the constructor, and `extension T` members losing their `T.` prefix — and Swift struct-body subscripts become containable.
- **Rust dispatch resolves to the concrete impl.** Enum match-arm bindings adopt the variant's field type so `q.run()` reaches `Query::run`, and a chained return-position call resolves against the receiver's inferred return type so `Cmd::parse().run()` reaches `Cmd::run` — together putting zoxide's whole subcommand tree back on the forward slice.
- **Identity canonicalization.** Doc / markup / template analyzers mint `node.id` / `stable_id` from one shared factory (canonical `sha256:<16hex>`), container / declaration kinds gain a `stable_id` via the orchestrator backstop, Python `shape_id` folds the symbol kind so different kinds no longer collide (`shape_id_scheme` v2 → v3), and C# / Solidity / WGSL body-bearing symbols finally carry a `shape_id`.

#### verify-claims, writer-contract & entrypoint filtering

- **`verify-claims` violated-flow evidence is now drillable.** A violated taint-flow claim previously collapsed thousands of flows to five indistinguishable `<source> -> <sink>` rows; the verdict now deduplicates on full per-flow identity, renders each row with symbol IDs plus a `via N hop(s)` indicator, discloses the true total-vs-distinct count, and attaches a bounded structured `evidence` array to the `--format json` envelope (view version 1.0 → 1.1).
- **Kind-conditioned writer-contract population contract.** A field populated on one Symbol kind (`qualified_name` on `function`) previously masked a 100%-NULL partition on another (`method`); the validator now partitions symbols by `(language, kind)` and flags a registered cell that is 100% NULL across its non-empty partition. The inaugural entries (Python `qualified_name` on function / method / class) emit zero and stand as a regression guard that trips the self-tree validation gate if a producer drops the field.
- **Manifest CLI entrypoints survive the default-view noise filter.** The Phase-D noise filter treated every `entry_role=script` symbol as noise, silently erasing pyproject `[project.scripts]` console-scripts before detection (the ADR-0043 §5 "C3" defect); the predicate is now subset-refined by `meta["entry_point"]` so a script that declares a code target is exempt while a bare npm run-script is still filtered.

#### Projections, classification & CLI

- **Compact / tiered views no longer collapse to ~1 symbol at small budgets.** A slim `compact_node` projection replaces the full ~24-field survey node and the token-budget tiers re-project `features[]` onto the retained set instead of copying it wholesale, restoring compact / tiered containment monotonicity; the projections also recompute their own metrics, carry `centrality`, and disclose omitted-array counts reproducibly across `PYTHONHASHSEED`.
- **Dense non-web source files are no longer silently dropped as minified.** The average-line-length minification heuristic fires only for web-asset extensions, so a dense Python data module or a header-less generated protobuf keeps every symbol and edge; the `@generated` / sourcemap / webpack heuristics stay universal.
- **CLI commands validate input and fail loudly.** Non-directory paths, invalid numeric flags, whitespace-only patterns, and unknown `--kind` / `--language` / `--require-section` values exit `rc=2` with did-you-mean hints; `symbols --kind file` / `variable` return matches; an unexpected error exits `rc=1` cleanly (traceback under `--debug`); `dead-code-maybe` defaults to `--seeds production`; and cold-cache auto-analysis returns the map it just wrote instead of failing `Input file not found: None`.
- **`depends_on_manifest` edges attribute to the importer's own manifest in monorepos.** When a dependency name is declared in several package manifests the lookup was a global last-writer-wins map; it now attributes each import to the nearest enclosing manifest, with a deterministic `disambiguation_fallback` at confidence 0.5 when no candidate encloses the importer.

#### Frameworks, I/O boundaries & the rest

- **Route & framework detection.** More frameworks import-promote from real namespaces (PHP / Scala / Haskell plus six route YAMLs) and five whose detection key diverged from the YAML basename now load; Spring `org.springframework.web`-only apps no longer demote to dev-frameworks, Django signals gate on Django detection, Lit common-word decorators gate to JS/TS, and Starlette `WebSocketRoute` classifies as a websocket handler; Vapor grouped-builder routes (236 endpoints) and Nim/D external-import ids are recovered; build-wrapper scripts (`mvnw` / `gradlew`) no longer seed forward slices; Python route `usage_contexts` carry the `http_method` string; WebSocket framework attribution is dependency-gated; and content-free route-marker twins are excluded from `features[]`.
- **I/O boundary classification is receiver-verified.** Classification verifies the receiver before matching a method-kind primitive (no more untyped `.replace()` phantom-matching `Path.replace`) and constructor-typed locals classify correctly; Python stdlib database primitives (sqlite3 / dbm / shelve) populate `db_read` / `db_write`, and Django ORM I/O is made visible via type-verified `<Model>.objects` / `models.Model`-subclass receivers, with third-party ORMs deliberately excluded as a receiver-inference problem the untyped-method gate correctly refuses.
- **Analyzer catalog completeness.** Every registered analyzer now resolves to an `analysis_runs[]` entry or a `limits.skipped_passes[]` record — an analyzer whose language is absent from the taxonomy no longer silently vanishes on an empty `run=None` result — and the opt-in `rust_analyzer` SCIP backend self-declares its skip reason and maps edge endpoints to real symbol ids (survey output 0 → 739 edges for backend users).
- **Complexity, taint, sketch & limits.** C / C++ / bash / Solidity / WGSL / CMake / Jupyter callables gain `cyclomatic_complexity` / `lines_of_code` (67 languages; ADR-0033 Phase 4) and Ruby CC no longer double-counts; taint reads the resolution verdict from `Edge.is_resolved` so an unresolved call registers no phantom sanitizer; warm `sketch` reads comparison sketches from sidecars (~27s vs 155s), omits binary content, strips `>` blockquotes from `readme_description`, and drops the consumer-less `vocabulary` field; `config_info` aggregates monorepo `packages/` manifests and every distinct license; and the `limits` honesty signals follow their conditional-presence contracts (`partial_results_reason` / `test_files_excluded` / `skipped_languages` / `not_captured`, with `analysis_depth` removed).
- **Introspection surfaces.** `explain` and `sketch` now display captured `Symbol.docstring` (module and function intent), `Symbol.lines_of_code` is renamed `line_span` (physical span, not SLOC) with `profile.languages[*]` corrected to a `{files, loc}` shape, and Python `Symbol.signature` renders real default values and a wider display window, decoupled from `stable_id` so identities do not churn.
- **Containment & file anchors.** Every content-bearing path gets a `kind="file"` anchor and class-body fields, top-level functions, and module variables root at their enclosing container via `contains` edges (~8.8k new edges, restoring subgraph closure); same-file same-name parents are span-disambiguated.
- **CI & smart-test.** `smart-test` scopes per-PR selection and coverage to `merge-base(HEAD, dev)` instead of a stale last-green marker (ending the false-red coverage gate and the eroded speedup), full-suite gains whole-codebase coverage teeth, `check-package-coverage` checks all six packages, and stop-the-line / full-suite / nightly status calls are failover-aware; `FORCE_COLOR` no longer false-reds a green run; and smart-test honors coverage-only test dependencies and filters its reverse-slice input to source files.

### Documentation

- **Documented intentional schema divergences.** The `skipped_passes` two-channel semantics, `derived_skipped {files, paths}`, `profile.loc` vs `node.line_span`, the `access_mode` / `data_direction` applicability matrix, and the shared `sha256:` `stable_id` / `shape_id` surface + `edge_key`↔`stable_id` correspondence + `by_supply_chain_tier` tier scope are all correct-by-design and now say so in the spec / schema.
- **Corrected identity-field documentation drift (identity-vocabulary concept audit).** A Fundamental Concept Audit found the `# axis: identity` fields conceptually clean but with stale docstrings: `Symbol.fingerprint` (wrongly "content hash of source bytes"; it is the whitespace-invariant `hgfp2:` structural hash), the circular `shape_id` definition, `Symbol.id` addressedness, `Edge.derived_from` provenance framing, `AnalysisRun` external-only readership, and ADR-0032's `hgfp1:`→`hgfp2:` scheme drift.
- **Fundamental-concept KEEP verdicts documented + a consumer-verdict property-test template authored.** `is_test_file` and `evidence_type` ⊥ `is_resolved` were each audited to distinct-purpose KEEP verdicts, and a new "no-consumer-re-derives" umbrella property test spans the resolution / language / test-code verdicts with the KEEP-distinct exception made explicit.
- **Spec contract-accuracy pass.** Documented the `metrics.languages` attribution rule, the relocated `supply_chain` booleans, the `feature` / `query` record shape, the `Node.meta` catalog, `limits.max_tier_applied`, the `io_boundary` axis as consumer-time derived rather than producer-stamped, and why `profile.languages` and `metrics.languages` legitimately differ in their language key-sets.
- **Spec reproducibility claims corrected to the honest L2 posture.** Three sites overclaimed byte-level reproducibility, contradicting the spec's own `reproducibility_context` L2 disclaimer: the `analysis_runs[]` array was called "byte-stable across runs", and the UX key-principle + verification checklist claimed "deterministic and reproducible" / "same input → same output". A two-run survey confirms the array is not byte-stable — every entry stamps a fresh `execution_id` (`uuid:`) + wall-clock `started_at`/`duration_ms`, and because the sort key is wall-clock, even the pass *ordering* varies run-to-run (an earlier fix removed the old random dict-order but did not make the order reproducible). All three sites now scope the guarantee to the L2 semantic graph (nodes / edges / `stable_id`s / `run_signature`), which does reproduce. Byte-level reproducibility remains a separate opt-in (`--reproducible`).

## [6.1.0] - 2026-06-18

### Added

- **Spec-validator shrink-only ratchet gates across multiple substrates plus a self-tree validation gate.** A per-substrate CI ratchet runs the validator over a four-substrate matrix, and a full-suite-only job runs hypergumbo on its own tree, ratcheting the violation matrix against a committed baseline — violation totals and `runtime_coherence` offender counts may shrink but never grow, replacing ADR-0033's impossible assert-empty aspiration with an honest shrink-only form. The ratchet gained a per-`(validator_class, severity)` dimension so warning-class regressions can no longer hide via signed cancellation.
- **Analyzer emission-parity matrix gate locking per-language field emission.** A standing per-`(language, field/edge-type)` matrix gate locks which `Symbol`/`Edge` fields each language analyzer emits, using uniform fixtures and live-dataclass reads; surfaced a new Java imports parity gap.
- **Docs-vs-argparse gate detecting CLI help/README drift.** Diffs CLI docs against the live argparse parser via three checks (removed-feature denylist, README invocation surface, committed flag-availability matrix).
- **Per-pass productivity counters and an always-on pass timer.** `AnalysisRun` gained `nodes_emitted`/`edges_emitted` fields (schema 0.14.1->0.14.2) and the `duration_ms` timer now starts for every pass, not just the file-walking branch — previously IR-consuming passes reported 0ms while emitting edges and there were no productivity counters; a floor makes 0ms unambiguously mean did-nothing.
- **stable_id v6 closure gate: validator surface + `stable_id_stats` block.** Per-file duplicate stable_id is now a hard error, the corpus-collision umbrella fires at ~0 over an all-Symbols denominator with the None-cohort disclosed, and a new always-present `stable_id_stats` block lands (validation_report schema 0.1->0.2); also fixed two byte-determinism leaks in the collision/fingerprint umbrellas.
- **Validator FK predicates: dangling-endpoint and origin_run_id, plus a wired-checks disclosure manifest.** `build_validation_report` now emits a `wired_checks` manifest (schema 0.2->0.3, pinned by a drift guard) so an unvalidated defect class is visible by absence; added `_check_dangling_endpoint` (flags any non-empty `Edge.src`/`dst` naming no node in the symbol set) and `_check_origin_run_id_fk` (re-derives the `Symbol`/`Edge.origin_run_id` -> `analysis_runs.execution_id` foreign key at validation time).
- **Symbol.id round-trip canary plus GraphQL operation kinds registered.** Advisory `_check_id_roundtrip` parses the canonical id's span/name/kind tokens and flags kind-slot-not-in-registry, kind mismatch, empty name, and bad span ordering; also registered GraphQL mutation/subscription as `language_construct` and the anonymous-operation fallback as `pending_classification`.
- **Class-B synthetic-node identity backstop plus display_label.** A post-linker pass backstop-stamps `stable_id`, `display_label`, and `fingerprint` on Class-B synthetic protocol-synth Symbols their linkers left null (~7 linkers) via an injective chokepoint; validator gains the Class-B `display_label` biconditional. Identity-neutral.
- **mypy strict whole-tree ratchet (INV-zogud ramp).** The `[tool.mypy]` config is now strict + pyright-resonant (Decision D13), and the non-blocking CI mypy job runs a single WHOLE-TREE invocation (`scripts/check-mypy-ratchet`) over every package source root — replacing the per-package loop, which could not follow cross-package imports (the editable install is mypy-invisible) and so mis-measured INV-zogud's `mypy <repo>` target, inventing phantom errors (every analyzer's decorator read as `Any`) and hiding real ones. A shrink-only per-error-code baseline (`.ci/mypy-strict-baseline.json`) makes the surface a ratchet; the job stays non-blocking (`--mode=warning`) until the surface drains, when WI-rabum flips it to `--mode=strict`. En route, the `Symbol`/`Edge.origin` provenance field was widened to `str | List[str]` to match its documented scalar-or-list normalization contract (INV-jidat), resolving ~465 `arg-type` errors at the `ir.py` chokepoint with no runtime or schema change (the JSON schema still emits `array[str]`).
- **Closure-evidence discipline governance guard plus audit script.** Requires behavioral evidence (live repro or production-path test) to resolve behavioral-invariant tracker items — never a proxy metric or adjacency claim; ships a playbook, AGENTS.md essentialization, and an advisory `audit-closure-evidence` script.
- **Self-healing tracker-op recovery via a reference-transaction git hook.** Fires `tracker recover` on every committed ref transaction so worktree-destroying commands (`reset --hard`, `checkout`) auto-restore dropped pending `.ops` from the journal. Idempotent and non-blocking.
- **Decision ADRs recording the design-interview rulings.** ADR-0035–0042 record the rulings that unblock the correctness campaign (stable_id v6, node.id grammar v2, edge-resolution semantics, access_mode, confidence separation, evidence-field descope, supply-chain tier purity, a survey rename), plus ADR-0043 recording the target stage DAG and conflict resolutions for the `run_behavior_map` pipeline.

### Changed

- **Edge resolution semantics: a single edge-finalization verdict for `is_resolved`.** `Edge.is_resolved` now contractually means dst is a real in-repo first-party node; a new `_finalize_edge_resolution` sub-step classifies each dst by node kind and derives both `is_resolved` and `dst_ref` from one verdict, making producer-stamped values advisory, with a validator FK predicate (`is_resolved=True` => `dst.kind != external_symbol`).
- **stable_id scheme bumped v5 -> v8 to close residual corpus collisions.** v6 atomically folds the full enclosing scope chain into a shared `assemble_stable_id` formula (unifying the Python AST and tree-sitter producers), drops the churning Python `body_sig`, adds an occurrence_index slot, path-anchors `make_module`/`interface`/`type`/`entry`/`dependency`, and makes name/qualified_name mandatory on `make_typed_stable_id`. v7 threads `make_file_stable_id` into the `containing_stable_id` slot of the two shared tree-sitter producer entrypoints so same-`(kind,name,qualified_name)` symbols in different files no longer collide cross-file. v8 widens route stable_ids with declaring language+path, moves http/sql call-sites to a path-anchored `site:` factory, and reroutes CBV HTTP-verb methods onto the normal file-anchored path.
- **Single `finalize(ctx)` stage shed two dead Phase-2 stub sub-steps.** The no-op `_finalize_declared_fields` and `_finalize_confidence_aggregates` sub-steps are removed (their work lives elsewhere — writer-contract in `validate_ir`, confidence producer-side, the aggregate as `metrics.avg_confidence`/`sketch.confidence_mass`), leaving zero Phase-2 stub slots; a white-box guard asserts `_SUBSTEPS` matches the actual `_finalize_*` set.
- **Denominator-scope disclosure for non-null exclusion in collision/degeneracy rates.** The stable_id-collision and fingerprint-degeneracy reports now count and disclose records excluded from their non-null denominators, so the reported rate is a biconditional encoding rather than a silently-deflated one.
- **Delete dead producer bare-hex fingerprint sites; add an output-boundary format guard.** Removed 29 dead producer-side bare-hex sha256 fingerprint computations across ~10 tree-sitter analyzers (the central post-pass already overwrote them) and added a `_check_fingerprint_format` validator predicate asserting every non-null fingerprint on a real source node carries the canonical `hgfp2:` prefix.
- **Dev-workflow hardening: auto-pr closure guard, CI re-poll, smart-test reverse-slice/failover.** `auto-pr` aborts merges whose message bare-closes a still-open tracker item and re-polls to confirm CI before merging (avoiding false-failures under concurrent CI); `smart-test` no longer swallows reverse-slice failures and is failover-aware when establishing its baseline.

### Fixed

- **Decorated declarations no longer collapse to a name/signature-stripped fingerprint.** Python decorated def/class fingerprinting degraded to a body-only container hash that dropped name and signature (so identical-bodied decorated symbols collided) because effective-line extension included the decorator while producer spans excluded it; fixed by comparing the fit-check lower bound against the raw declaration-keyword line so decorated declarations are hashed whole.
- **Central post-pass now normalizes producer-side bare-hex fingerprint leaks.** `stamp_symbol_fingerprints` recomputes a non-canonical fingerprint on a real source node in the canonical `hgfp2:` scheme rather than blindly preserving it, so bare-hex from ~10 analyzers never reaches output and copy-pasted bare-hex self-heals.
- **Results cache invalidates on tree-sitter grammar upgrade.** The analyzer-identity cache key hashed only hypergumbo package versions, so a grammar upgrade on an unchanged repo returned a stale cache hit from the old grammar; the key now folds in the tree-sitter library and grammar package versions.
- **play-routes no longer shadows the canonical `PASS_VERSION` with literal "1".** A module-local `PASS_VERSION="1"` decoupled its `run_signature` from the release, making it the lone version outlier in self-analysis; now imports the canonical constant.
- **Circom grammar-unavailable skip-path emits a dict toolchain instead of a str.** The skip-path built `AnalysisRun` with `toolchain` as a bare string where the field is `Dict[str,str]`, crashing `finalize`'s `run_signature` recompute with AttributeError when circom files were present but the grammar was unavailable; now a `{name, version}` dict like every other analyzer.
- **Producer-side `config_fingerprint` for override-analyze / linker / synthesis passes.** `config_fingerprint` was the empty-dict sentinel on most self-analysis runs because only inherited-analyze tree-sitter analyzers self-stamped, collapsing distinct passes onto one cache-keying fingerprint; producer-identity stamping now lands at orchestrator/linker/synthesis chokepoints through one shared primitive, guarded so already-stamped analyzers are untouched.
- **Central `origin_run_id` backstop for direct-constructor analyzers.** Direct-constructor analyzers (toml/json/wgsl/sql) built Symbols leaving `origin_run_id` empty, breaking the node->AnalysisRun join for the manifest/config straggler tail; `collect_analyzer_result` now stamps the run's `execution_id` onto any unstamped Symbol, preserving values a producer already set.
- **Synthetic-node provenance: a real AnalysisRun for both orchestrator-level synthesizers.** File-symbol synthesis and boundary external_symbol synthesis now each emit a real `AnalysisRun` and stamp resolvable `origin_run_id` on minted nodes (previously the empty-string sentinel broke the node->AnalysisRun join for ~2,236 nodes); boundary nodes also gain a registered origin mechanism. Additive and identity-neutral.
- **stable_id v6 identity reconciliation via two post-linker passes.** `split_within_file_stable_id_collisions` re-mints repeated same-target sites with a deterministic `:occ:<n>` suffix, and `dedup_logical_synthetic_identities` collapses message-queue/event topics to one hub node, rewiring edge endpoints onto the survivor (graphql excluded).
- **Boundary synthesis now runs after tier+noise filtering.** Moving boundary-node synthesis to after tier+noise filtering (instead of before) lets a dangling src left by a filtered-out tier-4 DERIVED file be seen and a boundary minted/remapped, closing the residual dangling-source class. Identity-neutral.
- **Python call-ownership resolves by node identity.** Methods are now registered in the collision-immune `func_symbol_by_node_id` (keyed by `id(ast_node)`) instead of the last-write-wins bare-name `symbol_by_name` dict, so caller resolution for calls/instantiates/references edges attributes src to the correct method; a paired guard keeps methods out of `inner_scope` to avoid shadowing nested helpers.
- **Python `qualified_name` now emitted on functions/methods/classes** (previously None for 100% of Python symbols), threading the existing container-qualified name through the `qualified_name=` kwarg; `name=` unchanged, so identity-neutral.
- **markdown/gitignore stable_id canonicalization.** The markdown (section/code_block/link) and gitignore (pattern) analyzers no longer reuse the non-canonical composite `Symbol.id` as their stable_id, routing through a new `make_doc_stable_id` factory that folds kind and span to produce the canonical `sha256:<16hex>` shape. Identity-neutral.
- **Single `finalize` stage re-hashes stale run_signatures and backfills pass_version.** Consolidated scattered pre-serialization finalizers into one ordered `finalize(ctx)` in a new `finalize.py` that re-hashes each `AnalysisRun`'s stale `run_signature` from its final `config_fingerprint`/`toolchain`, backfills empty `pass_version`, and absorbs `_relativize_ir_paths`; the unsound `emission_counts` sub-step was dropped.
- **Tiered `nodes_summary` recomputed from post-shrink arrays to match on-disk output.** `format_tiered_behavior_map` wrote `nodes_summary` from the pre-shrink connectivity selection, so summary counts overstated the arrays actually serialized after the budget-shrink loop pruned them; a new pure `recompute_view_summary` helper re-derives the summary from the final post-shrink arrays.
- **Orchestrator passes now fail open — a crashing analyzer, linker, or unreadable file no longer aborts the run.** Every pass-level crash site in the two orchestrators was unguarded, so any single-pass exception was fatal; all sites are now contained (the crash is recorded pass-level via `Limits.record_crashed_pass()` into `skipped_passes` with a `crashed:` reason and `partial_results_reason`) so remaining passes still run. The Python analyzer read broadens its catch to `OSError` (routing unreadable files into `failed_files`) and the repo-fingerprint content hash returns a sentinel digest on `OSError`.
- **Writer-contract validator now reads dict-shaped AnalysisRuns.** The validator read records with bare `getattr`, but the orchestrator feeds serialized dicts, so the sentinel check silently no-op'd in production while passing object-shaped unit tests; all four record reads now route through the `_read` dict-or-attribute helper.
- **auto-pr advances local dev after a transient-405 merge via a git ground-truth fallback.** Codeberg's merge API intermittently reports a merge as not-accepted when it actually landed, so local dev was never fast-forwarded (the trigger for the tracker-op data-loss chain); a new `_pr_landed_in_base` fallback checks whether the rebased tip is an ancestor of `origin/base`.
- **git checkout now self-heals dropped tracker ops via a post-checkout hook.** `git checkout` retargets HEAD as a symbolic ref and does not fire `reference-transaction`, so checkouts that dropped pending ops were never recovered; a new marker-guarded `post-checkout` hook runs `tracker recover`, and the `reference-transaction` hook now skips recover for constructive merge/pull/rebase/fetch operations. The self-healing hook also no longer fights tracker fast-forward reconciliation: `do_sync` and `auto-pr` set a `tracker-recover-disabled` marker around their git ops (previously the hook restored journalled-uncommitted ops as untracked files, aborting their local fast-forward so local dev perpetually lagged the remote).
- **`resolve_workdir` prefix-isolates bakeoff session auto-discovery.** bakeoff-broad and bakeoff-deep share one artifacts directory and the auto-discover branch took the lexicographically-last name across both prefixes, so `deep-*` always out-sorted `broad-*` regardless of timestamp; each command now filters auto-discovered sessions to its own mode prefix.
- **stable_id scheme-history backfill and ADR/spec corrections.** Backfilled the git-verified v1->v5 scheme transition chain in `docs/hypergumbo-spec.md`, corrected three stale `v2` assertions to v5, and fixed ADR-0014's amendment chain (omitted v4); added per-section supersession tables to partially-superseded ADRs (0014, 0015) and bidirectional supersession declarations on the new ADR headers (0036-0039); removed the fictional `EVIDENCE_CONFIDENCE_MATRIX`/`calculate_evidence_confidence()` and never-honored 0.30 unknown-evidence default from spec §12/Appendix C, documenting the actual per-producer hardcoded confidence (0.85 default, -90% test-entrypoint penalty); and corrected stale docs-prose across surfaces (evidence_type open-enum claim, spec §14 role-flags-not-tier note, `--debug` ripgrep-fallback reference, README `--no-progress` scope, `config --help` disclosure), closing the CLI-help/README-drift umbrella. Documentation only.

## [6.0.0] - 2026-06-10

### Summary

The concept-axis campaign reaches its capstone: the two remaining overloaded `Symbol` string fields split into typed siblings (`language` → `discovery_language` + `protocol_origin`, ADR-0031; `canonical_name` → `display_label` + `qualified_name`, ADR-0032, with `canonical_name` removed one schema version later), and a new end-of-pipeline spec-vs-data validator stage (ADR-0033) plus canonical ID-factory discipline (ADR-0034) enforce the catalogs, vocabularies, and ID formats the campaign established. SCHEMA_VERSION advances 0.5.8 → 0.14.1.

Analysis breadth grows: view-template linking extends from Rails to Django, Phoenix, Spring MVC, and Laravel Blade; structured `Edge.dst_ref` external references land across 18 analyzers; six per-symbol introspection fields (signature, docstring, qualified_name, cyclomatic_complexity, lines_of_code, is_exported) populate across all 10 mainstream-package languages; and per-entry-point safety claims make hypergumbo's own I/O surface machine-verifiable via `verify-claims`.

On the fixes side: mass `stable_id` collisions are resolved (60.2% of self-analysis Symbols shared an ID pre-fix; STABLE_ID_SCHEME v3 → v5), the hand-coded `docs/schema.json` $defs are replaced by dataclass introspection so whole-document validation passes on real linker output, `verify-claims` gains an `inconclusive` verdict and stops silently confirming on blind analyses, bad inputs, or unconstrained claims, the gitleaks secret scan recovers from a silent no-op under gitleaks 8.30+, and cached embedding loads no longer touch the network.

### Added

#### View-template linker family — Rails + Django + Phoenix + Spring + Laravel

Convention-based view-template linking, previously Rails-only, now covers five frameworks via a shared core (`MethodNameStrategy` and `ExplicitStringStrategy` in `_view_template_core.py`).

- **Django** — `render()` calls, `template_name` attributes, and CBV defaults for DetailView/ListView/CreateView/UpdateView/DeleteView/FormView.
- **Phoenix** — 1.x templates, co-located 1.7+ templates, and function-component shapes.
- **Spring MVC** — `@Controller` string returns and `ModelAndView(...)` under Thymeleaf/FreeMarker/Velocity/JSP.
- **Laravel Blade** — `view(...)` and `View::make(...)` with `.blade.php` probing.

#### Structured external-target IR (`Edge.dst_ref`)

New `ExternalRef(lang, module_path, name)` frozen dataclass replaces the legacy colon-delimited `Edge.dst` string for cross-module call references, adopted by 18 analyzers via a shared `ImportScope` abstraction (Python, Java, Go, Elixir, JS/TS, C++, Rust, and Ruby in the inaugural sweep; ten more languages via mechanical-equivalent paths and per-language qualifier hooks). Consumers (io-boundary chain composition, boundary-node creation) prefer `dst_ref` over legacy colon-split heuristics; polyglot call-site coverage tests pin the remaining qualified-call gaps via strict xfail. SCHEMA_VERSION 0.7.2 → 0.8.0.

#### Symbol-field axis decomposition (ADR-0031 + ADR-0032)

Two overloaded `Symbol` string fields each split into a pair of typed siblings, capping a campaign to make every multi-valued field on the core dataclasses carry a single, named axis.

- **`Symbol.language` → `Symbol.discovery_language` + `Symbol.protocol_origin`** (ADR-0031). The legacy field carried both *host language of this file* (the canonical use) and *protocol-family identifier* (smuggled through by ~21 linkers as literal sentinels like `kafka`, `websocket`, `grpc`). Now `discovery_language` carries the host-language semantic and `protocol_origin` the protocol family; `Symbol.language` relaxes to `Optional[str]`, with synthetic stand-ins ("Class B") emitting `language=None, discovery_language=<host>, protocol_origin=<family>` and real-source declarations ("Class A") unchanged. A new `protocol_origins` registry seeds 19 protocol families; the five cross-language-detection consumer sites and `metrics.py` read `discovery_language` directly.

- **`Symbol.canonical_name` → `Symbol.display_label` + `Symbol.qualified_name`** (ADR-0032). The legacy field carried three different things: a redundant duplicate of `name` (10 config analyzers), a UI display string for ~16 linker synthetic stand-ins (e.g. `"invoke('save_data')"`), and an aspirational fully-qualified path (proto / thrift / capnp / xml-config / vhdl). Now `display_label` is the display-only string consumers never branch on, and `qualified_name` is the language-aware FQN governed by a new `qualified_name_axis` catalog of per-language separators (bounded to `{".", "::", "\\"}` with an allowlist gate). Producer migration touches ~44 sites; consumers read `qualified_name or canonical_name` during the deprecation window (the legacy field is removed under §Removed below), and the colliding `meta["qualified_name"]` key is retired atomically with the typed-field promotion.

- **`protocol-origin` and `qualified-name` axes wired** into the static-AST `multi_value_field_axis` linter's known-axis-names dict, so `# axis: protocol-origin` and `# axis: qualified-name` annotations on dataclass fields pass lint without ad-hoc allowlisting.

- **Migration guide.** `docs/MIGRATION-6.0-CONCEPT-AXES.md` Part 7 documents both reshapes — consumer-migration patterns (`sym.discovery_language or sym.language`; `sym.qualified_name or sym.canonical_name`; read `sym.display_label` for synthetic-stand-in display strings), the four new fields per node (typically null for real-source declarations), and `stable_id` impact (~20–30 Class B Symbols' `stable_id`s change because `language=None` hashes differently from a string value).

#### Spec-vs-data validator stage (ADR-0033)

A new end-of-pipeline stage reads the emitted Symbols, Edges, and AnalysisRuns and verifies them against their declared contracts — previously each analyzer and linker wrote its own data with no central enforcement of the catalogs, vocabularies, and cross-field invariants declared elsewhere in the codebase. Five validator classes ship in this release. Violations go to stderr and a new `validation_report` artifact section, but `hypergumbo run` exits 0 regardless — the report is a triage surface, not a build break. Self-analysis reports zero violations across all five classes, but that reflects the inaugural checks' deliberately conservative scope, not a clean bill of health: known gaps that fall below or outside the checks ship as documented limitations (e.g. ~262 substrate Symbols with `language=None` rejected by the non-nullable `docs/schema.json`, and a residual ~0.8% `stable_id` collision rate under the 5% umbrella threshold). The check set widens over subsequent releases.

- **Axis conformance.** Every axis-tagged `str` / `Optional[str]` field on `Symbol` / `Edge` / `AnalysisRun` is checked against its catalog (∪ `{None}` for `Optional`). Covers `Symbol.kind` (symbol-kind catalog), `Symbol.language` / `discovery_language` (language catalog), `Symbol.protocol_origin` (protocol-origin catalog), `Symbol.origin` and `Edge.origin` (per-element pass-id catalog), `Symbol.qualified_name` (per-language separator policy from `qualified_name_axis`), `Edge.edge_type` (edge-type catalog), `Edge.evidence_type` (evidence-type catalog), `Edge.evidence_lang` (language catalog), and `AnalysisRun.pass_id` (pass-id catalog).
- **Writer contract.** Detects fields whose every record carries the producer-side default sentinel (≥ 2 records for signal), surfaced as one umbrella violation per (record-class, field) rather than N per-record copies. Inaugural check covers `AnalysisRun.config_fingerprint` — the canonical case where 84 of 84 runs were collapsing to `sha256(b'{}')` because every analyzer / linker called `AnalysisRun.create(pass_id, version)` with no config arg. The framework is a lazy-resolved table; subsequent writer-contract sweeps register new (class, field) entries against it.
- **Cross-field coherence.** Field-pair invariants the producer pipeline is expected to honor. `Edge.dst_ref ↔ Edge.dst`: populating `dst_ref` requires `dst` to be populated too (the ~34 unmigrated consumer sites still read the legacy colon-delimited form). ADR-0031 Class B coherence: a Symbol must not carry both `language` and `protocol_origin` (file Symbols exempt). ADR-0032 display-label scope: a Class A real-source declaration must not carry `display_label` (which is reserved for synthetic stand-ins).
- **Verdict-enum completeness.** Verdict-emitting dataclasses must document an `inconclusive` (or equivalent "don't know") branch alongside their positive / negative verdicts. Catches the silent-fall-through-to-positive class of bug at the static level. Inaugural registry covers `ClaimVerdict`; future verdict types register here as they are introduced.
- **ID format.** `Symbol.id` is checked against the canonical schema `<language>:<path>:<start>-<end>:<name>:<kind>` and `Symbol.stable_id` against `sha256:<16hex>`; non-conforming values surface tagged with one of ten specific problem categories (e.g. `double_colon_separator`, `raw_hex_no_prefix`). The path-slot regex is intentionally colon-tolerant, so legitimate `::`-bearing module paths like `rust:std::collections::HashMap:0-0:module:module` pass.
- **Stable-ID collision rate** (a sibling cross-field umbrella). The validator groups Symbols by `stable_id`, computes `collided/total`, and emits a single `cross_field` violation when the rate exceeds 5%. One umbrella per run, top-3 collision groups named with sample symbol names. The 5% threshold leaves headroom above the typed-tier-collision floor (same-signature pairs in the same module are by-design) while still catching mass-collision regressions.

#### ID-construction discipline (ADR-0034)

`docs/adr/0034-id-construction-discipline.md` codifies the canonical-factory rule for `Symbol.id` and `Symbol.stable_id`: producers route every ID through the appropriate factory in `analyze/base.py` (`make_symbol_id`, `make_route_stable_id`, `make_entry_stable_id`, new `make_protocol_stable_id(category, *parts)`) rather than constructing f-strings inline. Class B synthetic stand-ins (whose `Symbol.language` is `None`) use the host's `discovery_language` as the canonical-ID language prefix so the canonical schema's first segment stays a real language string the cross-language edge detector can branch on. The ID-format validator class is the runtime enforcement; ADR-0034 is the rationale and reviewer checklist.

Producer migrations landed alongside the validator turn-on:

- **Ad-hoc `{rel_path}::{role}::{line}` path-prefix double-colon form** (six linkers): `http.py` (HTTP call_site Symbols), `database_query.py` (db_query call_sites), `subprocess_cli.py` (subprocess_call call_sites), `message_queue.py` (mq_publisher / mq_subscriber functions), `graphql_resolver.py` (resolver functions), `graphql.py` (graphql_client functions).
- **`websocket.py::_make_symbol_id`** rebuilt on top of `make_symbol_id(...)`. Previously emitted `websocket:{path}:{line}:{event}:{kind}` — non-canonical language prefix (`websocket` is a `protocol_origin`, not a language catalog value) and single-line span (`818` instead of `818-818`). The host file's language now occupies the language slot; the route and role pack into the colon-free name segment with any `:` in the event sanitized to `_`.
- **`make_route_stable_id` and `make_entry_stable_id`** rewired to call `_short_sha256(...)` so they emit the canonical `sha256:<16hex>` shape (23 chars) instead of the raw 64-char hexdigest. Eliminates the `raw_hex_no_prefix` escape category for routes materialised by `framework_patterns.py` and HTTP-client call_site Symbols.
- **`make_protocol_stable_id(category, *parts)`** new factory hashes `(category, parts...)` into the canonical shape. Four protocol linkers migrate off ad-hoc f-strings — `database_query.py` (was `f"{query_type}:{tables}"`), `message_queue.py` (was `f"{queue_type}:{topic}"` — 2-colon when topic contained `:` like SQS ARNs / redis subject patterns), `event_sourcing.py` (was bare `pattern.event_name`), `graphql_resolver.py` (was `f"{type_name}.{field_name}"`). The category prefix protects against cross-linker collisions where two unrelated identity tuples happen to hash the same bare value.
- **Validator-driven cleanup tail** (six producer corrections): Starlette route IDs use `GET /health` instead of `GET:/health` (the `:` broke the 5-segment shape); NPM package IDs gain the missing span slot and switch their `stable_id` to `make_dependency_stable_id`; JSON dependency kinds use the post-fold `dependency` instead of camelCase `devDependency`; Rust impl-method names swap `::` for `.` in the ID name slot only (`Symbol.name` / `qualified_name` keep the native form); and the `decorator-dispatch` / `inherited-calls` linkers fix a registration-vs-runtime PASS_ID mismatch.

#### Per-symbol introspection fields populated across mainstream analyzers

Six `Optional[T]` fields on `Symbol` that the spec validator's writer-contract class had been flagging as universally null are now populated at every declaration emit site across the 10 languages of the `hypergumbo-lang-mainstream` package — Go, Rust, JS, TS, Java, C#, Ruby, PHP, Kotlin, Swift. After this sweep, writer-contract violations across the field × analyzer matrix drop to zero on self-analysis.

- **`lines_of_code: int`** — derived from `span.end_line - span.start_line + 1` per emit site. Synthetic stand-ins with `span=Span(0, 0, ...)` legitimately get `1` (the synthetic occupies one "line" in its conceptual space).
- **`is_exported: bool`** — derived per host language's visibility rule: Go's lexical case (`name[0].isupper()`), Rust / Java / C# explicit access (`"pub"` / `"public"` in modifiers), Kotlin / PHP default-public with opt-out (`private` / `protected` / `internal`), Swift's explicit opt-in (`public` / `open` — default `internal` does not count), Ruby's default-public + lexical-nesting check (top-level / class-body `def`s are exported; methods nested in another `def` are not).
- **`signature: Optional[str]`** and **`docstring: Optional[str]`** — extracted via a new shared dispatcher module `symbol_introspection.py` that routes to per-language helpers already in each analyzer. The dispatcher gates on a `SUPPORTED_LANGUAGES` frozenset; unknown languages return `None`. C# and PHP override `analyze()` and bypass the base-class docstring post-pass, so they call `populate_docstrings_from_tree` explicitly at the end of their `_extract_symbols` to backfill non-callable holders (classes, properties).
- **`qualified_name: Optional[str]`** — derived by walking the file's package / namespace + enclosing class / mod chain and joining via `separator_for_language()` from the `qualified_name_axis` catalog. Never hardcodes the separator. Skipped for variable aliases, TS type aliases, file pseudo-symbols, and route Symbols (URL-shaped, not identifier-shaped). PHP's `App\Service\HelloService::method` form combines the `\` namespace separator with the `::` class-method separator at the canonical join point.
- **`cyclomatic_complexity: Optional[int]`** — McCabe complexity computed by a new shared walker `compute_cyclomatic_complexity(node, language)` against per-language `BRANCH_NODE_TYPES` and `SHORT_CIRCUIT_OPS` sets. Wired into every callable emit site (functions, methods, constructors, arrow functions, lambdas, singleton methods); classes / vars / synthetic route Symbols are not callable bodies and remain `None`. Go's synthesized closure-wrapper Symbol stays `None` (no AST node available).

#### Per-entry-point safety claims and wrapper-function discipline

A per-entry-point taint-flow model distinguishes what each CLI subcommand is allowed to do, verified by `hypergumbo verify-claims`. Key pieces:

- **Claims YAML** (`docs/hypergumbo.claims.yaml`): 18 taint-flow claims. Runtime subcommands cannot reach `host_fs` / `network` / `subprocess` / `install_artifact` / `dev_zone`.
- **Wrapper-function discipline** — zone-tagged wrappers in `safety_zones` for fs-write, mkdir, rmtree, chmod, and unlink primitives.
- **CFG ↔ DDG bridge** — `build_function_cfg → populate_def_use_for_cfg → solve_reaching_defs` now wired end-to-end for Python functions during verification.
- **Post-DDG refinement pass** (`taint_refine.py`) resolves import-rooted method-call receivers, reducing short-name sink overapproximation.
- **`SECURITY.md` generator** — auto-generated from the claims YAML via `scripts/generate-security-md`.

#### Provenance and reproducibility

- **`Edge.derived_from: list[str]`** — every linker-produced Edge records which Symbol IDs were consumed to construct it. Populated across all 55 linker modules.
- **`Pass.depends_on` in Conjunctive Normal Form.** Declares analyzer prerequisites for every linker as outer-AND of inner-OR clauses (e.g., JNI requires "java AND (c OR cpp OR rust)"). Populated across all 57 linkers with static and runtime validators.
- **`AnalysisRun.pass_version` via code-hash.** `compute_pass_version` returns sha256 of the pass module source, replacing the fake `-v1` suffix that bumped on every release regardless of logic changes.
- **`behavior_map["reproducibility_context"]`** captures L2 reproducibility metadata (hypergumbo/Python/tree-sitter/grammar versions) plus an explicit `not_captured` array disclosing what is not recorded (OS, hardware, transitive deps).
- **`hypergumbo explain --provenance`** shows per-edge derivation chains. `explain` now always shows `Origin:` with contributing passes and annotates callers/callees with edge type.

#### New linkers and framework support

- **Inherited-calls linker** (`linkers/inherited_calls.py`) — walks ancestor chains to resolve unresolved `calls` edges. Ships with per-language MRO walkers for Ruby/Groovy and Java. Java's inline parent-chain walk replaced by the centralized linker (5 PRs).
- **Django third-party dispatch linker** — emits `dispatches_to` edges from subclasses of HierarkeyForm, django-filter FilterSet, DRF Serializer family, and Wagtail Page.
- **HTTP route detection — bare-Node + Apollo standalone.** New YAML patterns for `http.createServer` / `https.createServer` and Apollo's `startStandaloneServer` / `runHttpQuery` / `executeHTTPGraphQLRequest`.
- **gRPC — TS client → proto fallback.** Unmatched TS/JS stubs now bind to the proto service Symbol with `is_resolved=False`.
- **Ansible `include_tasks` / `import_tasks` Jinja-templated fan-out.** Two shapes recognized; on fedora-infra/ansible, 191/192 unresolved imports now resolve.

#### IO-boundary improvements

- **Three `external_potential` chain-volume filters**: skip unresolved edges (ADR-0028), closed-world stdlib gating (Python stdlib inaugural), and composition fix for self-prefixed dst names. ~4,500 chains cut on self-analysis.
- **`io-boundaries --json` envelope gains `schema_version`** (IO_BOUNDARIES_SCHEMA_VERSION 1.0).

#### CLI features

- **`hypergumbo run --gzip`** compresses output (~90-95% reduction). `--out` auto-appends `.gz` when the path doesn't already end with it.
- **`hypergumbo run --no-sketch-fan-out`** — explicit named alias for `--budgets none`.
- **`behavior_map["features"]` populated** with spec-shape index entries for detected route handlers. Stable feature IDs enable diff-across-commits.
- **Corpus-driven schema-coverage ratchet gate.** Self-analysis exercises only ~20% of canonical registries. New CI gate runs against a 10-fixture multi-language corpus (~5s) with a shrink-only baseline.

#### Other additions

- **Canonical `Symbol.meta` / `Edge.meta` key registry** (`axis_meta_keys`) — structural sibling of existing kind/type registries with drift detection.
- **Solidity `contract` kind registered canonically** as a top-level construct sibling to `class` / `interface` / `struct`.
- **Solidity / Vyper `modifier` symbol kind registered canonically** in `symbol_kinds.py` under `AXIS_LANGUAGE_CONSTRUCT`. The Solidity analyzer was already emitting `add_symbol(mod_name, "modifier", ...)`; the catalog now recognizes it.
- **CI lint enforcing axis declaration** on every `str`-typed field of core dataclasses (`ir.py`, `datamodels.py`).
- **Intra-file variable reference edges** for Python module-level constants. Functions reading constants now emit `references` edges, reducing orphan variable Symbols.
- **Orphan-node triage.** Orphan rate dropped from 5.5% to 2.0%; ratchet test prevents regression.
- **Canonical dampener stack pinned end-to-end** — four tests catch internal-reorder regressions.
- **RCT-consumer public-API surface pinned** via introspection tests.
- **Bridge linker activation ↔ depends_on drift guard** — property test asserts every Bridge-subcategory linker that declares both `activation.language_pairs` and `depends_on` encodes the same constraint (after language→pass-id resolution for the JS/TS/Vue/Svelte sharing case). Adding an impl language to one declaration but not the other now fails CI rather than silently diverging the gate.
- **HIGH_RISK_PRIMITIVES drift guard, Part 2 (missing-entry direction)** — property test asserts every catalog entry with `boundary=subprocess` is classified in either `HIGH_RISK_PRIMITIVES` or the new `HIGH_RISK_EXEMPTIONS_SUBPROCESS` frozenset, closing the gap Part 1 did not cover. Backfilled 48 missing subprocess-launching primitives across Go, JVM, Node, C/C++, Elixir, Haskell, Swift, Objective-C, and Rust. Exempted 18 wait/signal/PATH-lookup/self-exit entries that are subprocess-boundary for taint tracking but don't represent arbitrary code execution.


### Changed

#### Schema — concept-axis closures

- **SCHEMA_VERSION 0.6.0 → 0.7.0 — `Edge.evidence_type` endpoint_shape closure.** All 111 endpoint_shape values removed: 18 resolution-status leaks → canonical + `Edge.is_resolved=False`; 65 framework-dispatch values → canonical + `meta["framework_dispatch"]`; 28 call-construct peers → apex `ast_call` + `meta["call_construct"]`.
- **SCHEMA_VERSION 0.5.8 → 0.6.0 — `Symbol.kind` endpoint_shape closure.** All 71 endpoint_shape values removed: framework roles → canonical kind + `meta["framework_role"]`; edge labels → `call_site` + `meta["call_kind"]`; file-shape, build-config, and long-tail values fold or drop.
- **CUDA / Android XML canonical-kind folds.** CUDA now emits `kind="function"` + `meta["cuda_execution_space"]`; Android XML emits `kind="component"` + `meta["component_type"]`.
- **Producer-coherence linter extended** — inline ternary resolution, non-string Constant handling, f-string expansion mode, and variable-form backstop. Six new `AXIS_PENDING` values registered; SCHEMA_VERSION 0.7.0 → 0.7.1.
- **`Symbol.origin` and `Edge.origin` changed from `str` to `list[str]`.** Multi-source attribution: when multiple passes contribute, all are credited. SCHEMA_VERSION 0.9.1 → 0.10.0.
- **`origin_run_signature` removed from output schema.** SCHEMA_VERSION 0.10.0 → 0.11.0.
- **SCHEMA_VERSION 0.11.0 → 0.12.0 — Symbol-field axis decomposition.** Caps the combined ADR-0031 (`Symbol.language` → `discovery_language` + `protocol_origin`) and ADR-0032 (`Symbol.canonical_name` → `display_label` + `qualified_name`) closures. Four new dataclass fields land at the typed boundary; `Symbol.language` relaxes `str → Optional[str]` for Class B synthetic stand-ins; `Symbol.canonical_name` is marked deprecated.
- **SCHEMA_VERSION 0.12.0 → 0.13.0 — `Symbol.canonical_name` removed** (breaking; one schema version after the 0.12.0 deprecation). The `qualified_name or canonical_name` fallback at `linkers/containment.py` and `framework_patterns.py` collapses to `qualified_name` alone; consumer migration path is `symbol.qualified_name` / `dict["qualified_name"]`. `from_dict()` silently ignores legacy `canonical_name` keys in pre-removal cached JSON. See §Removed below.

#### Catalog and pass identity

- **`pass_id` suffix dropped; catalog auto-derived from registries.** Breaking JSON-output change. The legacy `-v1` / `-ts-v1` / `-ast-v1` suffixes are removed; `make_pass_id(name) == name`. Backend identity moves to `Pass.backend`; display labels to `Pass.pass_label`. Catalog is now dynamically derived from `_ANALYZER_REGISTRY` + `_LINKER_REGISTRY`.
- **Results cache key includes analyzer identity.** Two different hypergumbo installs analyzing the same tree no longer share a cache entry.
- **`all_known_pass_ids()` extended with built-in pipeline + synthesis-mechanism sets.** Two new frozen sets register pass-id values that the catalog had been missing — `_BUILTIN_PIPELINE_PASS_IDS = {"enclosure-linker"}` covers the synthetic post-pass at `linkers/registry.py` that connects synthetic stand-ins to enclosing functions; `_SYNTHESIS_MECHANISMS = {"inheritance", "orchestrator_file_symbol_synthesis", "scip"}` covers the synthesis-mechanism values currently overloaded onto `Symbol.origin` (their split into a sibling `synthesis_mechanism` field is a future ADR). Until that split lands, the catalog accepts these values as legitimate.
- **Three analyzer-side language-tag drifts harmonized to catalog-registered values.** `objc.py` now emits `"objc"` (was `"objective-c"`), removing three downstream translation-table accommodations; `yaml_ansible.py` registers `"ansible"` as a known language; `grpc.py` proto synthetics emit `"proto"` (was the non-catalog `"protobuf"`). `stable_id` values for objc / proto Symbols change in this release (language is a hash input).

#### Vendored grammars

- **Source-built tree-sitter grammars (lean, wolfram, circom) vendored** under `vendor/tree-sitter-*/`. Eliminates the upstream-force-push failure mode. Both build paths now read directly from the vendor tree (no `git clone`). Each grammar ships its LICENSE and an UPSTREAM file for the re-sync procedure.

#### Linker quality

- **Linker `pass_version` wired through `run_all_linkers`** — `_stamp_pass_version()` centrally stamps each linker's `compute_pass_version` code-hash onto its `AnalysisRun.pass_version`. Previously all linker-created runs had empty `pass_version`. `LinkerContext` gains `create_run()` factory and per-linker identity fields.
- **`AnalysisRun.version` semantic split fixed** — analyzers now pass `version=PASS_VERSION` (package version) and `pass_version=self.pass_version` (code-hash). Previously analyzers put the code-hash in `version`, making `run_signature` semantically incomparable across analyzer vs linker runs.
- **Disambiguation-fallback discipline** — thirteen linkers adopt `confidence ≤ 0.5` + `meta["disambiguation_fallback"]=True` for ambiguous simple-name resolutions. New fallback-coherence linter pins the contract statically.
- **URL-folding logic extracted** from the HTTP linker into a per-idiom YAML + engine substrate (`url_folding/`), preparing for multi-language extension.

#### IO-boundary catalogs

- **stdio → logging reclassification** applied to C, Rust, JavaScript, and Elixir catalogs. Cuts ipc_send false positives on non-Python codebases.
- **Rust and Erlang catalogs promoted to `status: complete`** with `stdlib_provenance` audit trail.
- **Taint auto-mapping coverage gap closed** — `db_write`, `db_read`, `process_send`, and `logging` boundary types now have `AUTO_SINK_ZONE_MAP` / `AUTO_SOURCE_LABEL_MAP` entries. Regression guard test prevents silent gaps when new boundary types are added.
- **HIGH_RISK_PRIMITIVES drift guard** — property test asserts every entry exists in at least one `io_primitives/*.yaml` catalog, preventing phantom entries. Fixed `stdio.popen` → `stdlib.popen` to match the C catalog.

#### Other changes

- **`io-boundaries` hides `external_potential` bucket** from default text output (was drowning per-primitive view). New `--show-external-potential` flag opts back in.
- **Circom analyzer gates on actual `.circom` files** instead of warning whenever the grammar is unavailable. Partial-install TOML warnings suppressed on irrelevant repos.
- **`hypergumbo run --out` help text lists side-output files** (compact-tier previews, handler slices).
- **Ten `git rev-parse` call-sites hardened** against unverified-ref stdout contamination.
- **Framework `Pattern.meta_match` field** re-binds YAML rules to post-fold emission shapes (canonical kind + meta keys).
- **`Symbol.fingerprint` populated** for source-code Symbols via centralized AST/tree-sitter structural hashing. The seven config / data-language analyzers (`cmake.py`, `css.py`, `json_config.py`, `toml_config.py`, `sql.py`, `xml_config.py`, `wasm_bindgen.py`) that had been emitting a producer-side 16-char prefix-less hash now also funnel through this central post-pass, so every Symbol's `fingerprint` is now in canonical `hgfp1:<64-char-sha256>` (Format 2) form. TOML dependency nodes had been the visible drift case (99 nodes per run carried the Format-1 hash).


### Removed

- **`apply_sibling_impl_weights` removed from dampener stack** (8 → 7 stages). A 6-repo audit found zero top-100 movement; the upstream `apply_common_method_name_weights` already handled the same groups.
- **`origin_run_signature` removed from Symbol and Edge** — never stamped by any producer (zero writes across all analyzers and linkers). `from_dict()` silently ignores the key for backward compatibility with pre-removal JSON.
- **`requires_symbols` removed from `RegisteredAnalyzer` and `@register_analyzer`** — a never-passed, never-consumed multi-pass-symbol-consumption stub superseded by `depends_on`, which carries CNF pass-id dependencies that are actually validated.
- **`Symbol.canonical_name` field removed** (breaking). One schema version after the 0.12.0 deprecation window; the field is dropped from the `Symbol` dataclass declaration and the `to_dict` / `from_dict` round-trip at SCHEMA_VERSION 0.13.0, and from the JSON Schema's `#/$defs/Symbol/properties/canonical_name` entry at 0.14.0 (the hand-coded schema had kept it; see §Fixed "Schema-vs-dataclass drift"). Consumers should read `symbol.qualified_name` / `dict["qualified_name"]` instead. `from_dict()` silently ignores legacy `canonical_name` keys in pre-removal cached JSON for backward compatibility. Migration rows in `docs/MIGRATION-6.0-CONCEPT-AXES.md`.


### Fixed

#### CLI

- **`hypergumbo slice` output summary** now reads "Generated N artifact(s)" (was truncated) and duplicate artifact listings across 8 subcommands fixed (operator-precedence bug).
- **`hypergumbo symbols` Kind column** no longer truncates (e.g., "functi…"). Width computed from data.
- **All `--input`-taking subcommands handle `.gz` files.** New shared `load_behavior_map()` routes all 11 consumer sites.
- **`limits.failed_files[]` now actually populated.** Previously always `[]` even when files were dropped. Now records `{path, reason, analyzer}` across 29 producer sites.
- **`remove-extras` now actually uninstalls source-built grammars** (previously no-op'd).
- **`hypergumbo explain Symbol | head`** no longer prints a BrokenPipeError traceback.
- **Display polish** (5 fixes): `--help` metavar dynamically lists all subcommands; `routes` output sorted deterministically within files; `io-boundaries` tier tag moved to primitive header; `explain` summaries print before source dumps; test-density section header no longer mislabels high test usage as "redundant."
- **Sketch progress no longer contaminates captured stderr.** Progress producers now gate on `sys.stderr.isatty()`.
- **Comparison-budget sketches** now write to the results cache instead of accumulating in `/tmp/`. Legacy `/tmp/hypergumbo_sketch_compare/` cleaned up on first run.

#### Identity and dedup

- **Python class `stable_id` collisions fixed.** Class body signature (method names, field names, base names) now folded into the hash. Previously, five `@dataclass` classes in `ir.py` shared one `stable_id`. STABLE_ID_SCHEME bumped to v3.
- **Cross-module `stable_id` collisions fixed.** File identity threaded into top-level class and function `stable_id` computation. Structurally-identical classes in different modules now produce distinct hashes. STABLE_ID_SCHEME bumped to v4.
- **Same-module mass collisions fixed.** `compute_stable_id` hash signatures gain `name` and `qualified_name` segments, threaded through every analyzer call site (~30 analyzer files). Pre-fix self-analysis showed 60.2% of Symbols sharing a `stable_id` with at least one other (20,517 of 34,108) — e.g. 155 zero-parameter bash functions in one file all hashing to a single ID. Trade-off: the contract is rebranded — `stable_id` now means "structural identity within a (qualified_name, module_path) scope; survives BODY edits, NOT rename or move." STABLE_ID_SCHEME bumped to v5. The typed-tier factories are unchanged.
- **Eight Symbol kinds now carry `stable_id`** (variable, module, dependency, export, project, interface, type, file). Previously 6.1% of Symbols had `stable_id=None`. A backstop pass stamps kind-specific values.
- **Three file-id dedup fixes** (websocket, js_module, vue_component linkers). All emitted file Symbols with legacy id shapes that never collided with canonical ids, preventing cross-producer dedup. Each now uses `make_file_id()`.
- **File/module double-representation collapsed.** Python (then JS/TS, Bash, Perl, PHP, PowerShell) no longer emit both `kind="module"` and `kind="file"` for the same path.
- **JS/TS import edges use canonical file Symbol ID as `src`.** Previously every import edge pointed at an orphan node.
- **Websocket linker path normalization.** Absolute paths in file ids prevented dedup against analyzer-emitted repo-relative ids.

#### Analysis correctness

- **Linker synthetic stand-ins in TypeScript files now tagged `typescript`, not `javascript`.** The event-sourcing, database-query, and graphql-resolver linkers hardcoded `language="javascript"` on the intermediate pattern records they scan from `.js`/`.ts` source, ignoring the file extension. After the ADR-0031 Class B migration that hardcode flowed into `Symbol.discovery_language` and the canonical `id`'s first segment, so a stand-in discovered in a `.ts` file was tagged `javascript` — masking real JS↔TS cross-language edges and disagreeing with the language the JS/TS analyzer assigns to real declarations in the same file. All three now infer the tag from the extension via a shared `js_ts_language_from_path` helper (analyzer parity: `.ts`/`.tsx` → `typescript`, else `javascript`), into which the pre-existing correct `ipc.py` copy is folded.
- **SQL `CREATE TABLE` entities no longer dropped by `_NOISE_KINDS` filter.** The `"table"` entry intended to suppress TOML/INI sections also suppressed SQL tables, leaving the database_query linker unable to produce edges. Now language-gated.
- **Solidity import-alias scan no longer misreads `require()` error-message strings as import paths.** `solidity.py::_extract_import_aliases` was being called on every AST node, not only `import_directive` nodes. The helper finds the first `string` child and uses its text as the import path; on a `require(condition, "Not owner")` call (and similar patterns with string-literal arguments), it was falling back to that string. The Solidity analyzer was emitting an `imports` edge with `dst="Not owner"`, which `ir.py:synthesize_file_symbols_for_dangling_edges` then materialized as an `external_symbol` Symbol with `language="Not owner"` and an `id` of the same shape. The loop body now gates on `node.type == "import_directive"`; legitimate imports continue to resolve.
- **JS/TS HTTP/GraphQL server-handler UC extraction.** Framework pattern rules for Node HTTP and Apollo were silently no-ops because the analyzer only emitted UCs for a small bootstrap-names allowlist. New extractor covers the full target set.
- **JS/TS `access_mode` annotation coverage on call edges.** Calls inside `return` / `throw` / `yield` / `await` were unclassified, leaving `--dataflow` slices empty on TypeScript repos. Adds positional rules for those contexts plus expanded `library_patterns` for mutators, ORM verbs, RxJS, EventEmitter, and Promise/Observable readers.
- **Apollo HTTP-entrypoint patterns relocated** from framework-gated `graphql.yaml` to always-loaded `node-http.yaml`, fixing detection on workspace-imported Apollo repos.
- **React Router fixes**: dynamic-path expressions no longer emit false-positive routes; v5 `render` prop recognized.
- **Framework detection: structured manifest parsing.** Previously used substring matching on raw manifest text, causing false positives (`"torch"` from a pytest marker, `"transformers"` as substring of `"sentence-transformers"`). Now uses structural parsers for ~30 manifest formats across all supported ecosystems.
- **Framework detection: layered `requirements/` files and `-r`/`-c` include chains.** Repos with `requirements/base.txt` instead of top-level `requirements.txt` now detect frameworks correctly.
- **Framework `refine_frameworks` promote phase.** Frameworks imported in production code but absent from manifests (workspace monorepos, lockfile-only installs) are now detected. Bare single-token names still require manifest detection to avoid false positives. Cross-ecosystem guard prevents Python stdlib imports from promoting foreign-language frameworks.
- **`materialize_route_symbols` produces per-file route Symbols** for kind=file source concepts. Different files calling the same framework entry point (e.g., multiple Apollo standalone servers) no longer collapse to one route.
- **Java wildcard imports** (`import java.util.*`) now resolve to the source package for class-shaped receivers.
- **Ruby constructor-call `.new` redirect** walks the inheritance chain when the named class doesn't define `#initialize` directly.
- **Rails routes are now distinct entrypoints**, and `dispatch_inherited` handles Ruby's `Class#method` separator.
- **Python nested function defs** emitted as Symbols with qualified names; bare-name calls resolved via scope walk (LEGB rule). Previously ~121 missing Symbols and ~360 missing call edges on self-analysis.
- **Python BOM-prefixed files** no longer silently dropped. Switched to `utf-8-sig` codec.
- **Receiver-type inference extended** to Kotlin (nullable `?` stripping) and C# (`Task<T>` / `ValueTask<T>` unwrapping).
- **N-API template forms and PyO3 `#[pymethods] impl` propagation** expanded for modern node-addon-api and canonical PyO3 crates.
- **WebSocket linker emits cross-language client↔server bridge edges.** Template-string URLs, Starlette `WebSocketRoute`, and cross-language pairing logic added. Self-analysis: 0 → 12 WS bridge edges.
- **Bash function Symbols now populate `lines_of_code`** (previously always `None`).

#### Entrypoint detection

- **Bash/sh scripts** now recognized as entrypoints via `shell_script` concept.
- **`index.html` SPA roots** recognized as entrypoints via `html_entry` concept.
- **TS/JS standalone-script modules** (no inbound imports + has outbound calls) recognized via `script_module` kind. Cumulative impact: 64 → 97 entrypoints on self-analysis (+52%).
- **Main-function dedup** — `detect_entrypoints` no longer emits both a module-level main-guard and a `main()` function entry for the same script.

#### Supply chain and coverage

- **Test directories no longer route to `supply_chain.tier=2` (internal_dep).** Tests are first-party. Previously 99.8% of tier-2 paths on self-analysis were test files.
- **`profile.languages` no longer double-counts** shell scripts under both `bash` and `shell` keys.
- **`profile.languages[L].files` agrees with `analysis_runs[L].files_analyzed`** for languages with custom file finders (e.g., bash extensionless shebang scripts).
- **`metrics.total_files` is now canonical** — equals `len({n.path for n in nodes if n.path})` (node-distinct path count). The legacy profile-language sum (over-counted by ~296 vs node-distinct on self-analysis) now rides in `metrics.debug.profile_files_sum` for introspection.
- **`metrics.by_supply_chain_tier["unknown"]` no longer minted.** Edges whose `src` isn't in `node_id_to_tier` were producing a phantom `unknown: {edges: 23, nodes: 0}` bucket on self-analysis; they're now silently excluded from the per-tier edge count.
- **`total_io_edges` canonical definition codified** in `io_boundary.py` as `sum(len(e.chains) for e in entries.values())` (post-`external_potential` chain count). The pre-external_potential `tagged_count` reference at the unfiltered-serializer site is gone; the filtered path in `cli.py:cmd_io_boundaries` already used the post-chain-sum convention, so both paths now agree.
- **Sketch and `test-coverage` report the same percentage** on identical input. Previously a 34-point discrepancy due to edge-set and test-identification methodology differences.
- **Sketch structure tree no longer renders `<external>` placeholder** as a root-level file.

#### Taint-flow

- **`subprocess` boundary auto-derives its own taint zone** instead of collapsing into `host_fs`. Shelling out to trusted external programs no longer triggers `*-no-host-fs` claims.
- **`Path.mkdir` callsites routed through safety_zones wrappers** — three new wrappers (`cache_mkdir`, `tmp_artifact_mkdir`, `install_artifact_mkdir`).
- **`taint_refine` pins parameter-receiver types** from function-signature annotations. `name: str` → `name.replace(...)` no longer matches `pathlib.Path.replace` as an fs_write sink.

#### Provenance and schema integrity

- **`Edge.origin` / `Edge.origin_run_id` enforced non-empty at construction.** Previously 425 edges had empty provenance. 67 construction sites fixed; `from_dict()` injects a sentinel for legacy JSON.
- **Every Symbol-producing linker now stamps `origin` and `origin_run_id`.** Previously 95 Symbols from 12 linkers had empty provenance.
- **`AnalysisRun.config_fingerprint` consistently populated with per-class fingerprints.** 11 analyzers that had been bypassing the factory method now auto-default via `__post_init__`. Pre-Phase-6 every one of the 84 self-analysis runs carried the literal `sha256:44136fa355b3678a` (sha256 of `{}`) because `AnalysisRun.create(pass_id, version)` was being called with no config arg; the new `TreeSitterAnalyzer._get_config_dict()` + `_stamp_config_fingerprint()` derive a per-analyzer `sha256:<16hex>` fingerprint from class identity + grammar + file-pattern set. Subclasses can override `_get_config_dict()` to thread real per-run config.
- **`AnalysisRun.pass_version` auto-stamped for tree-sitter analyzers.** Mirrors the existing linker-side stamping. `TreeSitterAnalyzer._analyze_body` now auto-stamps `pass_version = compute_pass_version(type(self))` when the subclass hasn't set one explicitly. 44 previously-unstamped tree-sitter analyzer runs now carry a real code-hash.
- **`AnalysisRun.toolchain` reflects the dependency chain that produced the analysis.** New `_extend_toolchain()` extends the default `{name: python, version: <host>}` with `tree_sitter_version`, `grammar_module`, and `grammar_version` (when the grammar package exposes `__version__`). Replaces the prior host-Python-only stamp.
- **`AnalysisRun.warnings` populated on the grammar-unavailable producer path.** `TreeSitterAnalyzer._analyze_body` now explicitly appends the grammar-unavailable skip message to `run.warnings` before calling `warnings.warn` — thread-safe across the analyzer-runner `ThreadPoolExecutor`.
- **`Edge.quality` derived from evidence.** New `_derive_edge_quality()` helper in `ir.py` populates `quality = {score, reason}` from `confidence` / `is_resolved` / `derived_from` when the producer doesn't set it. Reason tags: `high_confidence_direct` (≥ 0.95), `resolved_call_site` ([0.8, 0.95)), `derived_from_linker_evidence`, `medium_confidence`, `low_confidence_fallback` (< 0.5).
- **`Limits.add_classification_failure` now wired up.** Pre-fix the method existed but had no callers, so `Limits.classification_failures` was always empty on disk. `_classify_symbols` now accepts an optional `limits` kwarg, records each "outside repo" classification fall-through with per-path dedup (no N-copies for N symbols on the same un-classifiable path), and is wired from `cli.run_behavior_map`.
- **`AnalysisRun.repo_fingerprint` computed** per the spec algorithm. Previously `None` on 100% of runs.
- **Self-analysis validates against `docs/schema.json`.** Fixed `line=0` on module_exports edges and added missing top-level keys. SCHEMA_VERSION 0.8.0 → 0.9.0.
- **Schema conformance + coverage gates folded** into one ~5s CI step (was 3.5 min).
- **HTTP linker emits `kind="call_site"`** for client call sites (was `kind="function"`, causing dead-code false positives).
- **Orchestrator file-symbol synthesis** no longer stamps absolute paths into `Symbol.name` or hardcodes `span=1-1`.
- **WebSocket linker no longer creates phantom `kind="file"` Symbols** with wrong language and missing `stable_id`.

#### Schema-vs-dataclass drift (SCHEMA_VERSION 0.13.0 → 0.14.1)

The schema generator claimed "auto-generated from Python dataclasses" but hand-coded the core $defs as literal dicts, so dataclass changes never propagated — by 0.13.0 the published schema rejected every real linker-bearing document (262 `language: None is not of type 'string'` errors on the ADR-0031 Class B stand-ins) while CI stayed green on a fixture too small to ever produce one. Fixed at the root:

- **$defs introspected from the dataclasses.** New `scripts/generate_schema_lib.py` derives each $def's property set, JSON types, nullability, and required-ness from `dataclasses.fields()`, merged with curated per-field descriptions and annotations. Generation hard-fails on drift in either direction (stale decoration / undecorated new field), and a round-trip check pins each $def's property set to `to_dict()` output.
- **`Symbol.language` nullable; stale properties corrected.** Class B synthetic stand-ins (`language=None` + `discovery_language` / `protocol_origin`) now validate; the `canonical_name` property removed from the dataclass at 0.13.0 is finally gone from the schema; the four ADR-0031/0032 sibling fields and `AnalysisRun.failed_files` / `pass_version` are declared.
- **Conformance-fixture blindness closed.** A new end-to-end test analyzes a SQL + Python fixture that fires the database-query linker and validates a whole document that actually contains `language=None` nodes — the case the old single-file pure-Python fixture could never produce.
- **Class B stamping canary relocated into the spec validator**, so tolerating `language=None` doesn't silence the under-stamping signal those 262 errors had been carrying: one umbrella cross-field violation per missing identity field (`stable_id`, `fingerprint`, `discovery_language`, non-empty `origin`).
- **Opaque top-level blocks typed; missing keys declared** (0.14.0 → 0.14.1, additive). `limits`, `features[]`, and `metrics` get real definitions (introspected `Limits` / `Feature` / `SliceQuery` $defs plus declared metrics keys), and three always-emitted top-level keys the schema never mentioned — `reproducibility_context`, `symbol_fingerprint_scheme`, `validation_report` — are now present. Each non-dataclass block's property set is pinned to its actual producer by contract tests.
- **`reproducibility_context.implications` fixed** to reference `analysis_runs[].pass_version` (where the per-pass code hashes actually live) instead of `pass_versions`, a key `captured` never carries.

#### Symbol fingerprints — context-aware rewrite (`symbol_fingerprint_scheme` v1 → v2)

The v1 fingerprinter sliced each Symbol's span out of its file and parsed the slice as a standalone document; spans that don't parse out of context degraded silently. v2 parses each file once and hashes the parse subtree covering the span, so span content is always seen in its real syntactic context. Subtree-rooted walks change every emitted value, hence `hgfp1:` → `hgfp2:`.

- **TOML dependency fingerprint collapse fixed (WI-falum, regression vs 5.0.1).** All 76 TOML dependency nodes shared ONE fingerprint: a single-line array element (`"rich~=14.3.2",`) parses standalone to an ERROR tree whose leaf walk drops the content. In file context each dependency hashes its own content; spans pointing at part of a container hash the fully-contained children, and unparseable spans yield `None` — never a shared constant. Also fixed en route: grammars that don't materialize content as leaf nodes (tree-sitter-toml's `string` has only its two quote tokens as children) now contribute the uncovered gap text, whitespace-stripped.
- **Python test-method fingerprints no longer null (WI-lisog facet a).** ~3,911 test methods had `fingerprint=None` because a method embedding a column-0 triple-quoted fixture defeats the `textwrap.dedent` retry. Parsed in file context the method fingerprints fine; the dedent path survives only as the fallback for files that genuinely don't parse.
- **WGSL producer-side bare-hex fingerprints demolished (WI-lisog facet c, 4 emit sites).** `wgsl.py` stamped raw `sha256(bytes)[:16]` with no scheme prefix — a second algorithm and format under the one declared scheme. The central post-pass now solely owns `Symbol.fingerprint`.
- **Fingerprint degeneracy umbrella check** added to the spec validator (`cross_field`): one warning names fingerprint values shared by ≥ 10 distinctly-named symbols, so the WI-falum signature (76 symbols / 67 names / 1 value) can no longer ship invisibly.
- **Spec fingerprint definition corrected (WI-pupij).** The spec claimed `fingerprint` = `sha256(source_bytes)`; the field is and always was a structural hash modulo whitespace/comments. Spec and schema descriptions now state the structural semantics, the scheme prefix, and the null conditions.

#### verify-claims hardening

A campaign closing the silent-false-confirmation class of bug: every path that previously returned `confirmed` (or a raw traceback) without actually checking anything now resolves to a distinct verdict or a clean error.

- **New `inconclusive` verdict for unconstrained claims.** Both `verify_claim` and `verify_taint_claim` fell through to `verdict="confirmed"` when no machine-checkable constraint matched the claim, making "no constraint to check" indistinguishable from "checked and passed." The unconstrained case now resolves to `inconclusive`, with a `?` console icon, a per-verdict summary line, and new CLI exit code `2` for "at least one inconclusive, zero violated." Exit 0 still means all confirmed; 1 still means at least one violated.
- **Blind analyses no longer confirm `must_not_exist` boundary claims.** A zero-chain boundary map could mean "genuinely no I/O" or "the analysis couldn't see the I/O" (no call edges at all, or a supported language producing zero call edges); both confirmed at exit 0 — e.g. a Node+Python service that provably does `http.get` / `fs.readFileSync` / `child_process.exec` got `confirmed` on all its `must_not_exist` claims. A new `BoundaryCoverage` signal, derived from call-edge production per supported language, downgrades the would-be confirmation to `inconclusive` when coverage is incomplete. Coverage never masks a real `violated` verdict: found evidence is positive regardless of blind spots.
- **Taint propagation honors module qualifiers and `ambiguous_names`, ending a false-VIOLATION cascade.** Both propagation passes matched sources/sinks on bare callee name, so every `str.replace` / `dict.replace` call matched the filesystem-write `Path.replace` sink and `sys.stdout.write` mis-routed into the `StreamWriter.write` net-send sink — thousands of false `violated` rows on the project's own self-claims doc. Matching now mirrors `io_boundary`'s module-aware catalog lookup: a callee with a module hint is filtered by module match, and an ambiguous short name (`replace` / `write` / `run` / …) with no usable module hint matches nothing instead of the first entry. On the self-claims doc, violated evidence dropped from 5,975 to 1,266 rows; genuine module-matched flows (`subprocess.run`, `shutil.copy`) are retained — a real chain is never downgraded. (A small residual — `copy` is not yet in `ambiguous_names` — is tracked separately.)
- **CLI `--taint-sources/-sinks/-sanitizers` flags now actually override claims-file `extra_catalogs` entries.** The CLI and claims-file paths were concatenated into one layer with no intra-layer dedup, so a CLI entry matching a claims-declared `(module, name, kind)` triple was *added* as a duplicate rather than *replacing* it — a downstream project narrowing its threat model got a false result. The two are now distinct layers: CLI wins over claims-file for sources/sinks; sanitizers concatenate.
- **Claims files are validated at load time instead of tracebacking or silently confirming.** Malformed YAML, wrong-shape roots, unknown field names (typos like `constrant` were silently dropped into defaults-populated claims), and unknown `constraint.boundary` values (which made `must_not_exist` silently **confirm** against a boundary the analyzer never produces) now all raise a single `ClaimsFileError` → clean stderr message at exit `2`, with a did-you-mean hint for unknown fields. The boundary vocabulary is single-sourced from the io-boundaries catalog; empty claims files still load as zero claims. `verify-claims --help` now documents the claims YAML shape and exit codes.
- **Bad `--taint-*` catalog paths error instead of silently confirming or tracebacking.** The taint block only ran when a claim carried a `taint_flow` constraint, so a bad `--taint-sources` path alongside boundary-only claims was never even resolved — silent "all CONFIRMED" at exit 0. Taint paths are now resolved and validated whenever present (valid-but-unused flags print a warning), and catalog load failures (parse error, wrong-shape sections, invalid `start_at`) surface as a clean `TaintCatalogError` at exit `2` — a broken taint config can never produce a `confirmed` or `violated` verdict.

#### Dead-code analysis

- **`dead-code-maybe` now demotes** view_func-reachable symbols (route handlers, decorator callbacks) and polymorphic-dispatch overrides. Two heuristics: usage_contexts cross-reference and ancestor-chain method matching.

#### Other fixes

- **Secret scan was a silent no-op under gitleaks 8.30+.** gitleaks 8.30 removed the `detect` subcommand and repurposed `--pipe` to scan the working directory instead of stdin, so `scan_content` always returned `[]` — `hypergumbo sketch` printed "Secret scan complete" while live secrets passed through unfiltered. Switched to the `gitleaks stdin` subcommand, with a real-binary regression guard that feeds a known secret through the actual binary; the contract break was invisible to the mocked-subprocess suite that carried line coverage, which is exactly why it shipped.
- **`hypergumbo run` no longer touches the network on cached embedding loads.** Despite `local_files_only=True`, HF Hub's metadata API, the xet freshness ping, and a `transformers` background thread issued outbound requests on every runtime invocation — violating the `runtime-cli-no-network` claim that the generated `SECURITY.md` advertises. `HF_HUB_OFFLINE=1` is now forced *before the first `huggingface_hub` import* (the offline switch freezes at import time), gated on every embedding model already being cached so the one-time first-install download is unaffected. Verified end-to-end with a process-global socket guard. A new spec section documents `HF_HUB_OFFLINE`, `HYPERGUMBO_VERBOSE`, and `HYPERGUMBO_MIN_MEMORY_MB`.
- **`SymbolByName` helper** replaces silent single-value dict overwrite in Verilog (and applicable to Rust, VHDL). Same-named symbols of different kinds no longer collapse to whichever was inserted last.
- **`--backend rust-analyzer` crash diagnostics.** No longer silently falls through to tree-sitter on crash; OOM-kill named explicitly; exit code and stderr tail surfaced; zero-engagement warning added.
- **`scripts/auto-pr` accepts `--title` and `--description` flags** (previously fell through as positional args, mangling 9+ PR titles).
- **`scripts/prepare-release` no longer swallows push failures.**
- **Merge polling re-checks PR state after exhausting retries.** Codeberg occasionally returns HTTP 405 despite successfully processing a merge; the mid-loop `_check_pr_merged` caught this between attempts, but the final attempt fell through to the error path without a last-chance check. `scripts/lib/forgejo-api.sh` now runs one more state probe after the last retry.
- **`is_utility_file` false-positive fixed** — no longer fires on `<pkg>/utils/` at arbitrary depth.
- **Phoenix/Elixir test files classify as tier=1** with `is_test=True` (was tier=2).
- **`yjs_crdt` linker gates on a real Yjs dependency** (was firing on generic Vue/Rails/Express patterns).
- **Blade analyzer enrols on Laravel repos** (`.blade.php` compound suffix was not indexed).
- **`type_hierarchy` dispatches through interface-extends-interface** in Go and C#.
- **Nightly grammar build re-pinned** after upstream force-push; SHAPE_ID_SCHEME bumped to v2.
- **Analyzer dispatch pre-filtered by file presence.** 113 of 133 analyzers were dispatched to repos with zero matching files, consuming ~13% of wall-clock. Now skipped with reason recorded in `limits.skipped_passes`.
- **CI pins `urllib3>=2.7.0`** for CVE-2026-44431 / CVE-2026-44432.
- **`--backend rust-analyzer` install advice** mentions `--force` and `pipx inject`.
- **`yaml_catalogs` registry** loader attribution corrected.
- **Test-infra: HuggingFace model re-downloads** no longer triggered per-test by the cache isolation fixture. Pins `HF_HOME` and `HF_HUB_OFFLINE=1`.
- **Docs fixes**: `verify-claims` README example corrected; LOC metric documented as SLOC convention; audit-findings front-matter aligned with resolved state; framework autoload-by-convention cross-referenced.


### Documentation

- **ADR-0022** status update: by-category drift detection landed; by-language `LanguageProfile` deferred.
- **ADR-0017** implementation note: sinks now derived from `io_primitives/*.yaml`; built-in `taint_sinks/` removed.
- **SCIP generalization vision sketch** added (`docs/future/scip-generalization-vision.md`).
- **`docs/surveys/` directory established** as the third documentation bucket alongside ADRs and audit-findings, with the symbol-emit-coherence audit (catalog conformance, ID-format conformance, per-language field-population parity) as the inaugural survey.
- **Version-line docs renamed for the 6.0.0 release.** `docs/RELEASE-NOTES-5.X.md` → `RELEASE-NOTES-6.X.md` (a stub keeps the PyPI-published 5.x links alive) and `MIGRATION-5.X-CONCEPT-AXES.md` → `MIGRATION-6.0-CONCEPT-AXES.md`, with cross-references updated across the READMEs, spec, and ADRs.

#### Agent process

The autonomous-agent workflow is itself a maintained surface of this repo:

- **Twenty-pass dogfood procedure** — vendor-neutral playbook orchestrating multi-pass dogfooding tranches as sequential sub-agent chunks, structured so discovery stays blind to convergence (a campaign-position-free issue ledger plus a separate orchestrator-only pass→row→severity map). Backed by a delete-only ledger de-leaker (`scripts/deleak-ledger`) and root-review / combined-trend analysis tools (`scripts/highsev_root_review.py`, `scripts/build_combined_trend.py`).
- **Tracker hygiene / dedup / meta-analysis sweep** — human-triggered playbook that clusters open tracker items into root-cause families, flags duplicate/related pairs, and re-verifies resolved statuses (positive evidence required to downgrade).



## [5.0.1] - 2026-05-09

### Fixed

- **`--backend rust-analyzer` no longer silently falls through to tree-sitter when the rustup proxy is broken.** Closes a v5.0.0 partial-fix gap. The defensive backstop shipped in v5.0.0 only checked the integration package; `is_rust_analyzer_available()` was existence-only via `shutil.which`. On a machine where `~/.cargo/bin/rust-analyzer` is a rustup proxy whose `rust-analyzer` component has not been installed (`rustup component add rust-analyzer` was never run, or a system-package-manager rustup install put the proxy on PATH ahead of any real install), the existence check passed, the integration check passed, and `--backend rust-analyzer run` produced byte-identical output to `--backend tree-sitter run` (same `run_signature`, same node count, same toolchain, no warning). `is_rust_analyzer_available()` now smoke-tests the binary with `<binary> --version` (5s timeout, exit-code check); a new parse-time guard `_ensure_rust_analyzer_binary_or_exit()` runs alongside the existing integration-package guard, so the `--backend rust-analyzer` path errors clearly with a pointer to `rustup component add rust-analyzer` instead of degrading silently. `add-extras --check` and `install-rust-analyzer --check` inherit the smoke test, so both report `✗ not installed` for the broken-proxy state instead of a misleading green check.

## [5.0.0] - 2026-05-09

### Summary

The Rust SCIP backend is now usable end-to-end: `pipx install 'hypergumbo[rust-analyzer]'` engages it (the integration package now ships to PyPI), and the CLI errors clearly when the integration is missing instead of silently falling through to tree-sitter. The two extras-management umbrellas collapse into one (`add-extras` / `remove-extras`) with `--check` and `--skip` flags. Correctness fixes land for Rust trait resolution (two paths), Go gRPC server-to-RPC mapping when struct names collide across files, VHDL architecture-of-entity lookups, Rails `.csv.erb` templates, Circom grammar building, and partial-install warnings that fired for inactive linkers. `hypergumbo run` no longer drops handler-slice fan-out next to the main result; it co-locates them under `<out-stem>.slices/`. `hypergumbo symbols` gains column-width controls for narrow-stdout hosts like Colab.

### Changed

- **Extras umbrella collapsed to one pair of subcommands.** `add-extras` / `remove-extras` are now the single umbrella over grammars, gitleaks, embeddings, and rust-analyzer; `install-extras` / `uninstall-extras` are removed. `add-extras` gains `--check` (status table; non-zero exit if anything is missing) and `--skip COMPONENT[,...]`; `remove-extras` gains `--skip`. The `--check` rust-analyzer row now reports `✗ not installed` when the rustup binary is present but the integration package is missing (e.g. a system-package-manager rustup install, or a residual binary after uninstalling the `[rust-analyzer]` extra), instead of a misleadingly green status. **Breaking** for anyone scripting against the old names.

### Added

- **`hypergumbo[rust-analyzer]` install extra + `hypergumbo-lang-rust-analyzer` published to PyPI.** v4.1.0 shipped without the SCIP integration package or an opt-in extra, so `--backend rust-analyzer` had no way to engage. After this release, `pipx install 'hypergumbo[rust-analyzer]'` engages the SCIP backend end-to-end (the extra is pinned in lockstep with the meta-package version, and the integration package is added to the release-workflow build loop). As a defensive backstop for minimal installs, `--backend rust-analyzer` and `install-rust-analyzer` now exit non-zero with a clear message when the integration package is missing instead of silently falling through to tree-sitter; `install-rust-analyzer --check` reports binary and integration-package status as separate lines and exits 1 if either is missing.

- **`hypergumbo symbols` column-width controls.** The Symbol and File columns now default to 60 / 80 chars — about twice what Rich auto-fit picked on narrow non-TTY hosts (e.g. Google Colab, where Rich falls back to ~80 cols and squeezes those columns to ~25–30 chars each). Two new flags: `--col-width N` sets both columns to N (clamped to `[1, 1000]`); `--wrap` switches overflow from ellipsis truncation to character-level fold-wrap. Console width auto-extends when requested widths exceed the detected terminal, so narrow hosts get a horizontally-scrolling table rather than collapsed columns.

- **Smart-test slice-fallback diagnostic file.** When `scripts/smart-test`'s reverse-slice path falls back to full-suite (`slice command failed` or `no test files in slice result`), it writes a diagnostic bundle to `.ci/smart-test-fallback.log` (gitignored, overwritten each fallback) recording the fallback reason, hypergumbo path and version, the slice command + exit code + duration, slice stdout summary (first 50 lines + line count) and stderr, and the changed-files list. A one-line pointer prints to stderr when fallback fires. Motivated by a slice → full-suite fallback that cost ~12.5 minutes and could not be reproduced afterwards.

- **UAT directed-validation playbook gains a Mechanism check.** A new optional pre-commitment field captures one or two falsification probes when a claim names a specific mechanism, plus a Mechanism column on the verdict matrix (`matches` / `mismatch` / `n/a`) and a fourth `moved + Mechanism: mismatch` verdict that strips the validation tag (the public-facing claim is satisfied) and files a `needs_human_review` follow-up to reconcile claim text against linker behavior. Surfaced by a UAT round whose quantitative verdict resolved `moved` but whose claim text described a transitive base-class walk that subsequent investigation falsified (the actual mechanism was a filename convention).

### Fixed

- **`hypergumbo build-grammars` now actually builds Circom.** The Python builder iterated `SOURCE_GRAMMARS`, which only listed Lean and Wolfram, so users hitting `"Circom analysis skipped: tree-sitter-circom grammar not available. Run \`hypergumbo build-grammars\` to build it."` would run the suggested command and see the warning persist. (The shell-script CI/dev path had been building Circom all along.) Added `tree_sitter_circom` to `SOURCE_GRAMMARS`.

- **Partial-install warnings now respect linker activation.** The warning pass iterated diagnostics from every registered linker unconditionally, so e.g. a Rust + Python repo with C/C++ symbols got `"CGO linker found 151 C/C++ implementations but 0 Go cgo calls"` even though the CGO linker (Go ↔ C/C++) would not have run on that tree. Each warning now consults its linker's `should_run(detected_frameworks, detected_languages)` predicate and skips when the linker would not have activated. The gate is bypassed when both detection sets are empty (preserves crafted-diagnostic test fixtures); the dependency linker (always-on) is unaffected.

- **`view-template-linker-v1` now recognizes `.csv.erb` templates.** The Rails template probe handled `.html.erb`, `.html.haml`, `.html.slim`, `.text.erb`, `.text.haml`, and `.json.jbuilder`, but missed `.csv.erb`. CSV-export controller actions had view files at the conventional path receive no `renders` edge. Added `.csv.erb` to the recognized template extensions and language map.

- **Rust `impl Trait for Type` requires the LHS to be a trait.** The impl_item handler accepted any symbol with the trait's name. When a project also defined a non-trait symbol with that name (e.g. a marker `struct Clone;` used as a phantom-type tag) alongside a manual `impl Clone for X` referring to `std::clone::Clone`, the lookup bound to the local struct and emitted a spurious high-confidence `X implements struct-Clone` edge. The handler now requires `kind == "trait"`; non-trait matches fall through to the unresolved-trait branch (which correctly suppresses standard-library trait names).

- **Rust `impl Trait for Type` resolves trait/struct short-name collisions across files.** The guard above only catches collisions when the global-symbol-table overwrite leaves the struct as the survivor (kind check then rejects it). When the struct wins the overwrite the canonical trait is gone from the global table entirely, so the handler falls back to an unresolved-trait edge. On a typical ML framework this misresolved ~63% of `impl Module for X` edges depending on registration order. The Rust analyzer now also populates a kind-segregated multi-value index alongside the existing single-value dict; the impl_item lookup prefers `kind == "trait"` candidates, breaks ties by same-file path then stable id, and refuses to fall back to a struct/enum when no trait exists.

- **`hypergumbo run` co-locates handler-slice fan-out under `<out-stem>.slices/`.** `--out /some/path/foo.json` previously deposited 20–30 `slice.handler.*.json` files directly in `/some/path/`, clobbering prior runs when result files shared a parent directory. They now go to a stem-derived sibling directory: `--out /some/path/foo.json` writes the main result at `/some/path/foo.json` and the slices (plus `slice.handler.index.json`) at `/some/path/foo.slices/`. `--no-handler-slices` is unchanged. When `--out` is omitted, slices land in `<cache_dir>/hypergumbo.results.slices/`.

- **`grpc-linker-v1` Go server method-to-RPC mapping is now file-scoped.** The struct-to-service map was keyed by bare struct short-name, so when multiple Go files declared a struct with the same name — e.g. eight plugin packages each declaring `type service struct { ... api.UnimplementedXxxServer ... }` for a different service — the map overwrote on registration order and whichever file iterated last won the mapping for every other plugin's `service.Create` method. On a real-world repo this misresolved seven service families' `implements_rpc` edges onto a single unrelated RPC family. The map is now keyed by `(file_path, struct_name)` (both the `Unimplemented*Server`-embedding scan and the ttrpc / CSI base-class fallback), so each plugin's methods resolve only against its own file's embedding.

- **VHDL `architecture X of Y` now kind-prefers entity over a same-named package / architecture / component.** The global registry indexed entities, architectures, packages, and components together by lowercased name, single-value, last-write-wins, so an IP-block library with both `package Foo` and `entity Foo` could mis-resolve `architecture Bar of Foo` to the package depending on insertion order. The registry is now multi-value; the lookup picks the entity candidate and falls back to a synthetic external-entity ID at confidence 0.70 when no entity matches.

## [4.1.0] - 2026-05-08

### Summary

Two more concept axes — `Symbol.kind` (192 values, ADR-0027) and `Edge.evidence_type` (218 values, ADR-0028) — instantiate the ADR-0024 axis-declaration template and migrate from Draft to Phase 4a. Producer-side folds collapse ~75 framework-dispatch evidence types to canonical inference + `meta["framework_dispatch"]`, ~28 framework-role symbol kinds to `function`/`method` + `meta["framework_role"]`, ~28 call-construct peers to apex `ast_call`, and 18 `*_unresolved` evidence types to canonical + the new sibling field `Edge.is_resolved`. Phase 4a `x-deprecated` annotations ship for both axes; closed-enum return is gated on per-cluster bakeoff validation. ADR-0027 Phase 3 producer migration is empirically complete: every `Symbol.kind` registry value carries a verdict.

Framework-dispatch and inheritance correctness fixes land across nine linker modules: six dispatch linkers and the Go ttrpc / CSI path in `grpc.py` walk transitive base-class chains; `type_hierarchy` emits skip-level overrides; Django generic CBVs resolve `View` lifecycle methods; `jackson_dispatch` recognizes JPA `@Entity` types as REST response bodies; the `inheritance` linker tightens cross-language gating. `bakeoff-deep` no longer inflates reverse-slice seeds with synthetic dispatch edges.

Internal: per-cluster verdict tables in `docs/audits/` grow to 12 entries; the Fundamental Concept Audit playbook gains an indirection-aware producer-trace step; a regression-guard property test now blocks DEPRECATE-NO-FOLD verdict drift at commit time.

### Added

#### Concept-axis declarations

- **Canonical `Symbol.kind` registry** (ADR-0027 Phase 1, `symbol_kinds.py`): 192 entries classified across `language_construct` (Cluster 27A canonicals, ~50 values), `endpoint_shape` (Clusters 27D/27E + `component_ref`, ~40 values folding to canonical + `meta["framework_role"]` or producer-side drop), and `pending_classification` (Clusters 27B/27C/27G/27H, ~100 values awaiting per-cluster audit-findings). ADR-0027 status flips Draft → Accepted.
- **Canonical `Edge.evidence_type` registry** (ADR-0028 Phase 1, `evidence_types.py`): 218 entries classified across `inference_pathway` (Cluster 28A canonicals, 107 values), `endpoint_shape` (Clusters 28B/28C/28D, 111 values folding to canonical + `Edge.is_resolved` / `meta["framework_dispatch"]` / `meta["call_construct"]`), and `pending_classification`. ADR-0028 status flips Draft → Accepted.
- **`Edge.is_resolved: bool = True` sibling field** (ADR-0028 §"Sibling-field design call-out"): captures the resolution-status property previously smuggled into `*_unresolved` evidence types. Producers set `False` when folding; `from_dict` defaults missing key to `True` for backward compatibility.
- **Pre-commit + CI drift linters for `Symbol.kind` and `Edge.evidence_type`** (`scripts/check-symbol-kind-drift`, `scripts/check-evidence-type-drift`): mirror the existing `check-edge-type-drift` shape. AST-walk `packages/`, `scripts/`, `.agent/` for module-level `*KIND*` / `*EVIDENCE_TYPE*` set assignments and verify every value is in the canonical registry.
- **L3 producer-coherence linter** (`producer_coherence.py`, `scripts/check-producer-axis-coherence`): walks `Edge.create(...)` / `Edge(...)` / `Symbol.create(...)` / `Symbol(...)` call sites and verifies literal-string keyword arguments to `evidence_type` / `kind` / `edge_type` are in the corresponding canonical registry. An assignment-form extension also traces simple assignment-form references (`name = "literal"` plus ternary / if-else) within a function — surfaced 18 latent leaks on landing. F-string emits surface as advisory Phase-3 fold candidates. Closes the producer-introduction gap left by the consumer-side drift linters.
- **`docs/concept-axes.md` extends to all three axes**: `scripts/generate-concept-axes` now reads `EDGE_TYPES`, `SYMBOL_KINDS`, and `EVIDENCE_TYPES`. CI freshness gate via `--check`.
- **`docs/schema.json` carries `x-axis-of-values` annotations on all three fields**. `Symbol.kind` and `Edge.evidence_type` ship as **open** enums (current production includes dynamic f-string emits); closed-enum return is gated on Phase 4b. `Edge.edge_type` remains closed — pre-implementation audit confirmed zero f-string emit sites.
- **`axis_drift.find_drift` accepts `excluded_target_names`**: lets callers skip target names that share the filter substring but live on a different axis (e.g. `PROTOCOL_KINDS` and `BRIDGE_KINDS` are vocabularies for `Edge.meta`, not `Symbol.kind`).

#### Audit-findings docs (per-cluster verdict tables)

The `docs/audits/` series gains 12 new entries: 8 covering `Symbol.kind` Clusters 27A–27H (~201 values, including 50 RESOLVED canonicals in 27A) and 4 covering `Edge.evidence_type` Clusters 28A–28D (~221 values, including 110 RESOLVED canonicals in 28A). Each records per-row CANONICAL / FOLD / DEPRECATE-NO-FOLD verdicts and UNRESOLVED / PRELIM_RESOLVED / RESOLVED statuses.

- **Audit-findings format extended to all three axes** (`audit_findings.py`): `_REGISTRIES` carries an `_AxisRegistry` per axis, parameterising mechanical-check predicates over per-axis `canonical_axis` and `endpoint_axis`. The format previously hard-coded `relationship` as the canonical axis.

#### Audit / regression-guard infrastructure

- **DEPRECATE-NO-FOLD-zero-producer regression guard** (strict, CI-blocking): `audit_findings.find_zero_producer_violations()` enumerates DEPRECATE-NO-FOLD verdicts across the three registered axes and asserts no producer emits the value, with companion enumerators `producer_coherence.find_emitted_{symbol_kinds,evidence_types,edge_types}()`. Catches literal-kwarg and assignment-form-to-Name leaks at every commit; helper-call / f-string / dict-subscript shapes remain manual.
- **README index sync regression guard**: `audit_findings.find_readme_index_drift()` parses `docs/audits/README.md` and asserts the Status column agrees with each doc's verdict YAML row counts. Supports both explicit-count cells (`Mixed (6 RESOLVED, 11 PRELIM_RESOLVED)`) and bare-marker cells (`All RESOLVED`).

#### Methodology hardening

- **Fundamental Concept Audit playbook gains §"Step 4.5 — Indirection-aware producer trace"**: before claiming "no producer", auditors must check five producer-emit shapes (literal kwarg, helper-call positional/kwarg, assignment-form-to-Name, f-string interpolation, dict-subscript-target). A self-test bullet makes the trace mandatory at audit-write time. Motivated by three DEPRECATE-NO-FOLD → CANONICAL reclassifications (`theorem` / `inductive` / `message`) that a literal-grep had missed via `add_symbol(...)` / `_make_proto_symbol(...)` indirection.

#### Hooks & developer experience

- **Session-start hook prompts about prior-session `agent_notes.json`**: a non-empty notes file produces a one-line prompt naming both the notes-file age and the last-session age, asking the agent to ask the user whether to load the handoff via `./scripts/agent-notes --show`. Notes content is not dumped unprompted. When the audit-cadence prompt also fires, the two are marked as separate items.
- **Hook transcript dedup window bumped 100k → 200k tokens**: covers longer reflection sessions before the dedup-suppression heuristic engages.

### Changed

#### Concept-axis migrations (ADR-0027 / ADR-0028 Phase 3)

- **Phase 3 — eight families fold to canonical + meta across the two new axes**:
    - **`Edge.evidence_type` `*_unresolved`** (18 emit sites, 11 producer files): fold to `evidence_type=<canonical>` + new sibling field `Edge.is_resolved=False`. Two new Cluster 28A canonicals (`grpc_stub_resolution`, `luajit_ffi_lookup`) absorb sites without a prior canonical inference label. Audit-findings 0008.
    - **`Edge.evidence_type` framework-dispatch** (~75 values): fold to canonical inference (`ast_call_direct` / `ast_decorator` / `ast_import` / `naming_convention`) + `meta["framework_dispatch"]` or `meta["detection_pattern"]`. Coverage spans websocket / tauri / grpc / openapi / graphql / http / crypto / ipc / objc / event-dispatch / Go route_mount / Ruby / Django / NestJS / Vue and ~25 single-row dispatch modules. Audit-findings 0014.
    - **`Edge.evidence_type` call-construct peers** (28 values, 89 emit sites, 26 producer files): fold to apex `ast_call` + `meta["call_construct"]`. The lone non-`ast_call` apex (`cross_file_message_send`) folds to `message_send` + `meta["call_construct"]="cross_file"`. Audit-findings 0012.
    - **`Symbol.kind` framework-role** (~28 values): fold to `function` / `method` / `interface` / `class` / `reference` + `meta["framework_role"]`. Highest-blast-radius slice is `Symbol.kind="route"` (17 source files, 14 production consumers, ~330 sites). New `Pattern.framework_role` field with its own compiled-regex matcher; four YAML rules (`laravel`, `phoenix`, `rails`, `sinatra`) migrate from `symbol_kind: "^route$"`. The remaining `symbol_kind:` regex rules across `phoenix.yaml`, `falcon.yaml`, `yesod.yaml`, `library-exports.yaml`, etc. continue to match post-fold symbols via a `Pattern.matches()` fallback to `meta["framework_role"]` when the `symbol_kind` regex doesn't match the (now-canonical) `symbol.kind`. The fallback is backward-compat technical debt; the structural fix (migrate the remaining YAMLs to `framework_role:` and remove the shim) is tracked separately. Audit-findings 0013.
    - **`Symbol.kind` Cluster 27E edge-label kinds** (12 values): new canonical `call_site` absorbs subprocess / db_query / abi / twig `function_call` (→ `kind="call_site"` + `meta["call_kind"]`); other values drop the per-reference Symbol because the relationship is already on a companion Edge — 3 clean drops, 6 edge-endpoint redesigns, 4 companion-Edge introductions. Audit-findings 0010.
    - **`Symbol.kind` Cluster 27F component_ref**: vue / svelte / astro drop per-reference Symbols; `imports` edges re-route src to `make_file_id()` and fall back to a 5-part dangling component id when unresolved. DEPRECATE-NO-FOLD verdict (the original fold target `reference` was already deprecated in 0010). Audit-findings 0011.
    - **`Symbol.kind` Clusters 27B / 27G / 27H sweep**: 74 canonical promotions (registry-only); 15 FOLDs with producer migration (e.g. `module_file` → `file` + `module_system`, `npm_package` / `composer_package` → `package` + `package_ecosystem`, `test_case` → `test` + `test_dialect`, `editable` / `url_requirement` → `requirement` + `install_mode` / `install_source`, `devDependency` → `dependency` + `dependency_scope`, `python_task` → `task` + `task_implementation`); 8 DEPRECATE-NO-FOLDs (`tsconfig` subsumed by v4.0.0's `is_config_file`; `config` producer-rewritten by `prisma.py` to `kind="block"` + `meta["block_type"]`; the rest dead vocabulary or registry seed errors); 4 CANONICAL reclassifications (`theorem` / `inductive` / `message` / `external_symbol`). Consumer dual-shape predicates added at `route_handler.is_component` and `cli._is_noise`. Audit-findings 0005 / 0006 / 0007.
    - **`Symbol.kind` Cluster 27C apex/peer**: registry classification updates only (`fn` / `var` / `proc` / `structure`); no producer change. Audit-findings 0009.
- **Phase 2 consumer migration**: dual-shape predicates at `linkers/registry._is_synthetic_node`, `selection.filters.is_excluded_kind`, `route_handler.is_component`, and `cli._is_noise` recognise pre- and post-fold producer shapes so consumer filters survive the producer fold without inflating selection or compact output.
- **Phase 4a `x-deprecated` annotations**: `scripts/generate-schema` emits `x-deprecated` on `#/$defs/Symbol/properties/kind` (50 entries) and `#/$defs/Edge/properties/meta/properties/evidence_type` (111 entries), mirroring the existing `Edge.type` Phase 4a shape. Values stay valid in the open schema for the deprecation window. Phase 4b ships piecewise as each cluster's `awaits_bakeoff_validation` tag clears.
- **Verdict-correctness re-audit**: the Step 4.5 indirection-aware producer trace ran against all 19 DEPRECATE-NO-FOLD values; 2 reclassified to CANONICAL (`reference` from `swift_objc.py`, `import` from `wasm_bindgen.py`), 17 verified clean.

#### Schema versions

- **SCHEMA `0.4.0` → `0.5.8`**: additive only. The `Edge.evidence_type` enum re-opens at ADR-0028 Phase 1 land; subsequent patch bumps absorb per-Wave producer migrations. No validation that previously passed will now fail.

#### Inheritance linker

- **Inheritance linker annotates simple-name fallback edges**: when `_resolve_target_symbol` falls back to deterministic-by-sorted-ID disambiguation (multiple cross-file candidates, no same-file precision match), the resulting `extends` / `implements` edge now carries `confidence=0.5` and `meta["disambiguation_fallback"]=True`. Single-candidate and same-file resolutions remain at `confidence=0.95` with no flag. Lets downstream consumers (slice ranking, dead-code analysis, supply-chain tier classification) filter the fallback population.

#### Bakeoff infrastructure

- **`bakeoff-deep` excludes `dispatches_to` from `pick_reverse_slice_seeds` out-degree counting**: synthetic dispatch edges from interface stubs were inflating reverse-slice seed scores above real domain functions. 16 of 18 `dispatches_to` producers emit synthetic 'menu' relationships; the 2 real-dispatch producers (route_handler, grpc) score via the route and API-handler boosts already.

### Fixed

#### Framework-dispatch correctness

- **Six dispatch linkers and the Go ttrpc / CSI path in `grpc.py` walk transitive base-class chains**: `airflow_framework_dispatch`, `django_orm_dispatch`, `jackson_dispatch`, `kafka_streams_dispatch`, `view_template`, and `react_component` now BFS over `extends` / `implements` edges to discover ancestors whose `meta.base_classes` names a framework base. Fixes the dominant real-world pattern where projects extend an in-tree intermediate rather than the framework class directly (e.g. `AlloyDBWriteBaseOperator(BaseOperator)`, JPA `@Entity` extending `@MappedSuperclass`, Kafka Streams SAM wrappers, `LeafController(ApplicationController)`, project-internal React base components, ttrpc `UserHealth` → `BaseHealthImpl` → `HealthService`). New shared helper `linkers/_transitive_bases.py` (cycle-guarded BFS) is the single source of truth; `collect_transitive_base_names` accepts a `meta_keys` tuple so `kafka_streams` can fold `extends` and `implements` together. Real-world testing on airflow and pretix had previously seen 0/9 and 0/6 transitive cases. The `react_component` change also implements the base-class branch its docstring claimed (the code matched only on PascalCase).
- **Django generic CBVs inherit View lifecycle methods**: `django_orm_dispatch.DJANGO_BASE_METHODS` entries for `ListView` / `DetailView` / `CreateView` / `UpdateView` / `DeleteView` / `TemplateView` now fold in `dispatch`, `setup`, `http_method_not_allowed`, `options`, the seven HTTP verbs, `head`, and `trace`. Django's class hierarchy is external, so the transitive base-class walk above had no in-tree edge — a project class `Foo(ListView)` previously matched only `ListView`'s frozenset and never reached `View`. Pretix had zero `dispatches_to` edges to any `*.dispatch` method graph-wide. New module-level `_VIEW_LIFECYCLE` constant is the single source of truth.
- **`type_hierarchy` linker emits skip-level overrides**: the parent→children map is now closed transitively before edge emission. When `Grandparent.foo` is overridden only in `Grandchild` (intermediate `Parent` doesn't override), the edge `Grandparent.foo → Grandchild.foo` is now emitted; previously `Grandchild` was missing from `parent_to_children[Grandparent]` because the map was one-hop. New `close_parent_to_children_transitively` BFS helper preserves diamond-no-double-emit and direct-override semantics.
- **Jackson dispatch linker recognizes JPA `@Entity` / `@MappedSuperclass` / `@Embeddable`**: the prior matcher triggered only on Jackson, JAX-B, and Spring-binding annotations, missing the Spring Data JPA + Spring MVC pattern that Jackson-serializes JPA-mapped types as REST response bodies. On spring-petclinic, 6 `@Entity` classes (Owner, Pet, Visit, Vet, Specialty, PetType) had produced zero edges; bean-convention accessors now receive `dispatches_to` edges as expected.

#### Cross-language hygiene

- **Inheritance linker enforces cross-language gating + Rust kind discipline**: drops candidates whose `language` differs from the child symbol's before resolution — eliminates 31 bogus Python→Rust-trait edges in candle (e.g. `class FooModule(nn.Module)` no longer matches a Rust `Module` trait); refuses struct/enum candidates when the child is a Rust struct/enum (Rust permits no struct→struct inheritance). Bridge linkers (PyO3, cffi, wasm_bindgen, jni) remain the sanctioned path for genuine cross-language conformance edges.

## [4.0.0] - 2026-05-03

### Summary

**Breaking: 33 deprecated `edge_type` values are removed from the canonical registry** (`SCHEMA_VERSION` 0.3.1 → **0.4.0**). The cohort spans the bridge/FFI, IPC, dispatch/publish, and dst-kind families (e.g. `cgo_bridge`, `ipc_calls`, `routes_to`, `imports_module`); each was folded into a canonical relationship + `meta` key in earlier phases. Downstream consumers: see [`docs/migrating-edge-types.md`](docs/migrating-edge-types.md). The pre-commit drift gate is now `--strict`, so future endpoint_shape regressions fail at commit time.

Two new `Symbol` booleans — `is_example_file` and `is_config_file` — round out the file-role flags. Starlette routes are now detected.

Internal: the audit methodology behind ADR-0023 generalises into ADR-0024 (axis declaration template) and a new `docs/audits/` per-value verdict series; Draft ADRs 0027 / 0028 instantiate the template for `Symbol.kind` and `Edge.evidence_type`.

### Added

#### Concept-axis declarations

- **ADR-0024 — Axis Declaration Template for Multi-Value Fields**: formalises the four-part template (axis name, axiom, consumer pattern, enforcement), the seven-step declaration workflow that ADR-0023 demonstrated concretely, the CANONICAL/FOLD/DEPRECATE-NO-FOLD verdict trichotomy (§"Family-audit verdict methodology"), and the fold-residue discipline (rules for promoting recurring meta keys to dedicated fields). ADR-0023 is reframed as the worked example; future axis-shaped fields instantiate this template. AGENTS.md adds an "Axis declaration for multi-value fields" essentialization in Required Checks.
- **ADR-0027 & ADR-0028 (Drafts) — two more axes instantiate the template**: ADR-0027 names `Symbol.kind` as the source-language syntactic construct (192 values / 8 clusters; framework-participation folds to canonical + `meta["framework_role"]`). ADR-0028 names `Edge.evidence_type` as the inference pathway (210 values / 4 clusters; resolution status promotes to a sibling `Edge.is_resolved: bool`). ADR-0028 is the largest concept-axis migration on the roadmap (~140 production files have `evidence_type` literals).
- **`docs/audits/` document series**: sibling to `docs/adr/` for per-value verdict tables. Format spec at `docs/audits/README.md`; verdict rows carry `value` / `verdict` (CANONICAL | FOLD | DEPRECATE-NO-FOLD) / `fold_target`. Pre-commit gate at `scripts/check-audit-findings`.
- **Fundamental Concept Audit playbook + diagnostic catalog** (`docs/blind-spots.md`): domain-neutral procedure for detecting conceptual leaks via four leakage tests, plus a complementary catalog of four recurring question-shapes (typing axis vs values, assumed input boundaries, silently-load-bearing failure modes, null results read as confirmation). Cadence hook (`.agent/hooks/_shared/check_audit_cadence.py`) prints a soft reminder once 72+ dev commits pass without an audit. Wired into all four supported vendor session-start hooks and the agentic-session-retrospective.

#### Edge-type registry & tooling

- **Canonical edge-type registry** (`hypergumbo_core/edge_types.py`): single source of truth for `Edge.edge_type` values, each annotated with an axis classification (`relationship`, `endpoint_shape`, or `pending_classification`). `scripts/generate-schema` consumes the registry and emits an `x-axis-of-values` JSON Schema extension on `Edge.type`. A property test AST-walks the package source and fails CI if any module-level `*EDGE_TYPE*` set contains an unregistered value. Inaugural population (built up across the cycle through completeness sweeps and ADR-0023-reconciliation fixes) includes 7 newly-named relationship canonicals (`inherits`, `decorated_by`, `includes`, `defines_target`, `data_flows_to`, `module_exports`, `overrides`), 13 already-emitted values that the schema enum had been missing, 18 endpoint_shape candidates seeded for future per-pattern audits, and the four edge types (`imports_component`, `model_reference`, `type_ref`, `renders_component`) named in ADR-0023's deprecation list but previously absent.
- **Human-readable by-axis view** at `docs/concept-axes.md`, regenerated by `scripts/generate-concept-axes` with a pre-commit freshness check.
- **Pre-commit edge-type drift linter** (`scripts/check-edge-type-drift`): catches consumer-side hardcoded `*EDGE_TYPE*` sets that drift from the canonical registry. Runs in `--strict` mode by default — future endpoint_shape regressions fail at commit time. Implementation is field-agnostic (`hypergumbo_core.axis_drift.find_drift(...)`, search scope `packages/` + `scripts/` + `.agent/`) so future axis-bearing fields inherit the pattern per ADR-0024. Surfaced and fixed one phantom-value bug along the way (`bakeoff-deep::_FFI_EDGE_TYPES` referenced `jni_bridge` / `pyffi_bridge`, neither ever emitted).
- **Runtime coherence checker** (`scripts/check-edge-type-runtime-coherence`): the runtime half of ADR-0023's two-layer enforcement — partitions emitted edges by `(src.kind, src.language, dst.kind, dst.language)` and reports partitions where `edge_type` varies. Allow-list at `docs/edge-type-runtime-allowlist.yaml`.
- **`docs/migrating-edge-types.md` — downstream consumer migration guide**: rename table, meta-key vocabulary (`bridge_kind`, `channel_kind`, `mechanism`, `construct`, `dispatch_kind`, `protocol`), worked patterns, and the post-Phase-4b deprecation timeline. "What's NOT migrated yet" is grouped by next-ship: pending-classification (4), protocol-call family (3), long-tail sweep (22).

#### IR additions

- **`is_example_file` and `is_config_file` Symbol booleans**: surface two role flags mirroring `is_test_file` and `is_generated_file`. `is_example_file` fires on `examples/` / `demos/` / `samples/` / `tutorials/`; `is_config_file` fires on dependency/build manifests (`pyproject.toml`, `package.json`, `Cargo.toml`, `go.mod`, etc.). Within tier 2 the four role flags are mutually exclusive — `is_config` is suppressed when `is_test` or `is_example` already fires. Round-trips through `Symbol.to_dict` / `from_dict`.

#### Frameworks

- **Starlette route extraction**: `Route("/path", handler, methods=[...])` and `WebSocketRoute("/ws", handler)` constructor calls from `starlette.routing` are detected and emitted as `kind="route"` symbols. Matching is import-scoped to avoid false positives from local `Route` classes; handles aliased imports. New `frameworks/starlette.yaml` attaches `concept=route` to handler functions.
- **`hypergumbo routes` empty-result hint**: when no HTTP routes are found, the command now reports related endpoint-shaped node counts (`websocket_endpoint`, `graphql_resolver`, `db_query`, `event_publisher`, `mq_publisher`, `http_client`, `subprocess_call`, …) and points at `hypergumbo run` JSON output and `hypergumbo explain <name>` for inspection.

### Changed

#### Edge-type axis migration (ADR-0023)

- **Phase 4b — 33 deprecated edge_types removed from the registry** (`SCHEMA_VERSION` 0.3.1 → **0.4.0**): the bakeoff-validated cohort across the dst-kind (6), bridge (7), IPC (7), and dispatch/publish (13) families is removed from `EDGE_TYPES`. The 25 sweep additions (protocol-call + long-tail) stay until their producers migrate. Consumer enumerations (`IMPORT_EDGE_TYPES`, `compact.CROSS_CUTTING_EDGE_TYPES`, `ranking.DEFAULT_EDGE_TYPE_WEIGHTS`, `io_boundary._TRACEABLE_EDGE_TYPES`, `taint.TAINT_CALL_EDGE_TYPES`, `cli._REACHABILITY_EDGE_TYPES`, `bakeoff-deep::_CALL_FLOW_EDGE_TYPES`) cleaned up; test fixtures rewritten to canonical shape.
- **Phase 3 — five `endpoint_shape` families folded to canonical + meta** (producers landed earlier this cycle):
    - **bridge/FFI**: `cgo_bridge` / `ffi_bridge` / `napi_bridge` / `wasm_bridge` / `native_bridge` / `bridge_invokes` → `calls + meta["bridge_kind"]`; `wasm_load` → `imports`.
    - **IPC** (Tauri, Electron, Phoenix Channels, WebSocket, message queues): `ipc_calls` → `calls + meta["protocol"]="ipc"`; event variants → `event_publishes + meta["channel_kind"]`; `websocket_connection` → `references + meta["construct"]="websocket_endpoint"`.
    - **publish/dispatch**: `routes_to` → `dispatches_to + meta["dispatch_kind"]="route"` (17 emit sites in 12 linkers, per audit-findings 0001).
    - **protocol-call** (HTTP / gRPC / GraphQL): → `calls + meta["protocol"]`; new `PROTOCOL_KINDS` constant.
    - **dst-kind leakage**: `imports_module` / `imports_component` → `imports`; `model_reference` / `type_ref` / `query_references` → `references`; `renders_component` → `references + meta["construct"]="jsx"`.
    - **DEPRECATE-NO-FOLD drops**: `message_receive` (forward `event_publishes` already captures the relationship) and `event_subscribes` from `event_sourcing.py`.
- **Earlier phases also landed this cycle**:
    - **Phase 4a** — `Edge.type` gained an `x-deprecated` JSON Schema extension listing every endpoint_shape value as a removal candidate.
    - **Phase 2** — new `IMPORT_EDGE_TYPES` predicate replaces hardcoded `{"imports", "imports_module"}` sets at `ranking.py` and `slice.py`; adding the missing `imports_component` entry closes the silent miscategorization of Vue/Svelte/Astro/React component imports (ADR-0023 §1 case 1).
- **ADR-0023 promoted Draft → Accepted**: ADR text now cites landed Phase 1 commits, cross-references ADR-0024, resolves prior Open Questions inline, and reframes the Property test section as three complementary defenses (static / runtime / cadence-hook). §6 plan reshaped from single-event to sequential micro-ships, one family at a time.

#### Audit-findings reclassification & follow-ups

- **ADR-0025 / ADR-0026 reclassified as `docs/audits/0001-dispatch-publish-family.md` / `0002-ipc-family.md`**: both were per-value verdict tables, not architecture decisions. Permanent redirect stubs preserve URL discoverability.
- **`docs/adr/README.md` — bucket rubric** for ADRs vs audit-findings vs surveys, organised around "decision present?". `docs/surveys/` is forward-declared. AGENTS.md "Required Checks" gains a one-paragraph essentialization.
- **Three IR field docstrings clarified** per the 2026-04-30 Adjacent Concept Sweep: `Symbol.origin`, `DataModelKind`, `UsageContext.kind`. Each surfaces the conflated axes and per-field re-evaluation triggers. No behavior change.

#### Governance & playbooks

- **AGENTS.md streamlined**: weasel-word bullets merged; CI Interaction Policy compressed (auto-pr exit-code recovery table moved to `ci-debug-protocol.md`); Bakeoff Validation Discipline split by cadence into per-PR (`bakeoff-validation-tagging-discipline.md`) and per-session-drain (`process-validation-queue-with-bakeoffs-and-uat.md`) playbooks.
- **Cruft-audit playbook introduced**: codifies the two-pass methodology (syntactic grep + semantic read, mediated by interactive interview) and the cruft / trim / not-cruft / doc-consistency taxonomy. First application removed the TRACKER_SYNC_PENDING workaround and stale temporal qualifiers across four playbooks.

#### CI

- **Nightly schedule shifted from 23:00 UTC → 05:30 UTC** (`.github/workflows/nightly.yml`): reduces overlap with daytime work. Doc references in CI-debug protocol and release SOP updated.

### Performance

- **Cross-linker tree-sitter parse cache**: linkers running on the same file now share a single parse via `LinkerContext.parsed_trees` keyed by `(path, language)`. Eliminates ~18,000 redundant parses per `hypergumbo run` on a 750-Python-file repo. Bound through a `contextvars.ContextVar`, so the existing 23 linker call sites need no changes.

### Fixed

- **Linker docstring/comment false positives**: 23 protocol/framework linkers ran their regex pattern detectors directly against raw file bytes, matching their own module docstrings that documented the very patterns they detect. New shared masker `linkers/_text_filters.mask_doc_regions` parses with tree-sitter and replaces comment ranges and Python module-level docstrings with spaces (newlines preserved) before regex matching. On hypergumbo self-analysis, removed 45 false-positive nodes across nine kinds (`event_publisher` -15, `mq_subscriber` -6, `mq_publisher` -5, `event_subscriber` -4, `subprocess_call` -4, `db_query` -4, `http_client` -3, `websocket_endpoint` -2, `graphql_resolver` -2). `annotation_convention` is intentionally exempt because it scans `@hg:` directives inside comments.
- **Stale references in cross-cutting / taint edge-type sets** (surfaced by the new drift property test): `taint.TAINT_CALL_EDGE_TYPES` no longer includes `unresolved_external_call` (an `evidence_type`, not an `edge_type`); `compact.CROSS_CUTTING_EDGE_TYPES` no longer includes `ffi_calls` (the name of a Python local variable inside the FFI linkers, never an emitted edge type). Pure dead-code cleanup.

## [3.0.0] - 2026-04-29

### Summary

**Breaking: `hypergumbo io-boundaries` output has changed.** The I/O catalog now holds only true stdlib primitives; wrapper chains that previously counted under `net_send` / `fs_read` / `fs_write` / `db_*` / `logging` surface through a new `external_potential` boundary, paired with a per-language `status: complete | in_progress` declaration. `--json` gains `boundaries.external_potential` and `dst_classification_unreliable` per chain; schema 0.2.2 → 0.2.4 (additive). See [`docs/MIGRATION-IO-BOUNDARIES.md`](docs/MIGRATION-IO-BOUNDARIES.md) for the migration guide.

### Added

#### IO boundaries

- **`external_potential` bucket**: every edge whose destination is a synthetic tier-3 boundary node now produces a chain carrying `dst_tier`, `dst_tier_name`, and `dst_external_boundary`. Chains from an `in_progress` source language carry `dst_classification_unreliable=True` (text output annotates `[unreliable]`). Replaces the wrapper-catalog-growth treadmill with a first-class "untrusted-territory reach" signal.
- **Per-language catalog `status` and `stdlib_provenance`**: catalogs declare `status: complete | in_progress` (default `complete`) plus a `stdlib_provenance.source_url`. Python is `complete` (3.13 stdlib, cross-checked against `sys.stdlib_module_names`); the other 12 are `in_progress`. Catalogs may also declare `stdlib_other:` for stdlib non-IO symbols that `external_potential` skips. Off-allowlist provenance hostnames are rejected at load time.
- **Attribute-style IO primitives across seven languages**: a new `module_attr_ref` edge type lights up previously-inert YAML catalog entries. Wired in Python (`os.environ`, env_read chain count 3 → 39), Go (`os.Stdout`), JS/TS (`process.env`, `window.*`, `document.*`, `navigator.*`), Java (`System.out`, imported class fields), Rust (`std::env::consts::OS`), C (non-shadowed `stdout` / `stderr` / `stdin`), and C++ (`std::cout` / `std::cerr` / `std::cin`, including aliased namespace use like `namespace fs = std::filesystem;`). Bare `cout` after `using namespace std;` remains out of scope.
- **Python stdio reclassified from `ipc_send` to `logging`**: `sys.stdout` / `sys.stderr` move to a new `logging` block, matching the fix Go's `log` / `log/slog` / `fmt` already received. Eliminated 70 of 77 `ipc_send` false-positives on self-analysis. `sys.stdin` stays in `ipc_recv` — untrusted piped input is a real IPC concern.
- **Python `pyproject.toml` dependency manifest, monorepo-aware**: a new parser walks `repo_root/pyproject.toml` and every `packages/<pkg>/pyproject.toml`, parsing `[project].dependencies`, `[project.optional-dependencies]`, and `[tool.poetry.dependencies]`. Dist-name → import-name resolution (`PyYAML` → `yaml`, `scikit-learn` → `sklearn`) via `importlib.metadata.packages_distributions()`. Wired into the Python analyzer; the manifest-aware allow-list now extends to Python so declared deps classify tier-2 instead of tier-3. On hypergumbo self-analysis, `tree_sitter` / `rich` / `pygments` / `yaml` / `sentence_transformers` / `pytest` / `jsonschema` / `requests` all flip from tier-3 to tier-2.

#### verify-claims

- **Project-local taint catalogs**: repeatable `--taint-sources PATH` / `--taint-sinks PATH` / `--taint-sanitizers PATH` flags accept YAML files or directories (globbed as `*.yaml`). Same paths can live under `extra_catalogs:` in the claims YAML. User entries matching `(module, name, kind)` replace auto-derived/built-in entries; user sanitizers concatenate.

#### Framework detection

- **Name-form normalization at matcher boundaries**: a new `NameMatcher` utility with canonical (alphanumeric + dotted-segment suffix match) and regex (terminal-segment fallback) modes lets a YAML pattern like `^BaseModel$` match `pydantic.BaseModel` from `import pydantic` + `class Foo(pydantic.BaseModel)`; same for annotations (`^RestController$` matches `org.springframework.web.bind.annotation.RestController`) and parameter types (`^Depends$` matches `fastapi.Depends`). Decorator matching stays on raw `re.compile` to avoid double-firing dispatch-set triplets like `^task$` paired with `^(celery|app)\.task$`; a regression test guards the exception. A matcher-boundary discipline lint AST-walks `Pattern.__post_init__` so future analyzers don't regress.

#### Transcript playbook injection

- **Injection output reads as a reference document, not a list of bare ids**: header is now `[Transcript Analysis — N relevant document(s)]`; each block opens with `--- <natural title> — <repo-relative path> ---` (title parsed from the first H1/H2/H3 heading); SPDX comments stripped; a one-line framing hint follows. Empirical motivation: an overlap sweep found 5 of 11 Read calls on playbook files happened *after* the pipeline had already injected the same playbook.

#### Language support

- **Jsonnet registered in `taxonomy.LANGUAGES`** under `FileRole.CONFIG` with `.jsonnet` / `.libsonnet` extensions. The existing jsonnet analyzer was already emitting jsonnet-prefixed dst ids without a registry entry, causing the strict boundary-node validator to misflag synthesized nodes (50 on alertmanager, 63 on prometheus — Grafonnet/Tanka).

#### auto-pr

- **Orphan tracker-sync PR detection**: `auto-pr`'s post-success path warns about open tracker-sync PRs whose `created_at` predates the current run (motivating incident: a sync PR sat orphaned ~3 hours). Mid-cycle sync PRs are intentionally ignored. Warning is best-effort and never affects exit code.
- **Sync-gate inspection helper**: a shared bash helper uses `flock --shared --nonblock` to inspect the tracker sync gate without disturbing the holder, auto-cleans stale lock files, and renders a friendly diagnostic. Wired into queue flush, PR preflight, and the post-merge re-check.

#### Bakeoff infrastructure

- **`--pool` recurses into collection directories**: `bakeoff-broad`, `bakeoff-deep`, and `dead-code-prospector-run.py` share a new `pool_utils` (bounded depth-2 walk + realpath-based dedup), so a catalog whose entries are themselves repo-collections — some flat symlinks, some `cohort_*/repo` real subdirs — works as `--pool` directly. Previously required a flat list of repos. Default `--pool` for `dead-code-prospector-run.py` updated to `~/ALL_REPOS`.

### Changed

- **External boundary nodes survive serialization, carry stable IDs, and stay out of top-N rankings**: synthetic boundary `Symbol`s now serialize into `behavior_map["nodes"]` with `kind="external_symbol"`, `path="<external>"`, `meta.external_boundary=True`, and `supply_chain.tier` populated (3 for most externals; 2 for Go/Java/Kotlin/Python direct deps via `DependencyManifest`). Their `stable_id` and `canonical_name` derive from a sha256 of `(language, path, name, kind)` instead of being null. `kind="file"` pseudo-IDs from `make_file_id`-style import-edge srcs collapse per-language into one canonical `<external>` Symbol; per-file attribution survives via `meta.referring_paths` (capped at 50). The orchestrator synthesises real `kind="file"` Symbols for any remaining dangling endpoints, and a new ranking dampener zeros their centrality so they stay out of top-N. Display surfaces filter via `ir.is_external_boundary()`; `cmd_explain` intentionally surfaces boundary symbols. Schema 0.2.2 → 0.2.4 (additive): `external_symbol` and `file` added to `Symbol.kind`; `Span.start_line` / `end_line` minimum loosened from 1 to 0 for zero-span nodes. On hypergumbo self-analysis: ~37% drop in external-symbol count (2,405 → 1,514), zero null `stable_id`/`canonical_name`, imports edge count rises 2,136 → 9,252.
- **Centrality and dampener pipeline aligned across all selection surfaces**: a new `compute_dampened_centrality` helper is the single source of truth for the "compute_centrality + 8-stage dampener stack" pipeline. Sketch, `select_by_coverage`, `select_by_connectivity`, and `format_tiered_behavior_map` previously called `compute_centrality` with bare defaults and ran 0–3 of the 8 dampeners; they now match `rank_symbols`'s tuned values (`hub_threshold=100`, `within_file_weight=0.3`, `max_per_file_in=5`, `edge_type_weights=DEFAULT_EDGE_TYPE_WEIGHTS`) and the full `tier → noise → utility → common_method → sibling_impl → trivial_sink → generated → file_kind` stack. A 6-repo audit (alertmanager, prometheus, kserve, chatwoot, detekt, django) showed 7–71 of top-100 churn per surface, driven mostly by external symbols and OpenAPI-generated model classes leaking into seed picks. Tagged `awaits_bakeoff_validation`.
- **Taint catalog auto-derivation**: sources/sinks auto-derive from `io_primitives/*.yaml`. Defaults: writes `fs_write`→`host_fs`, `net_send`→`network`, `subprocess`→`host_fs`, `env_write`→`host_env`, `ipc_send`→`ipc`, `browser_storage_write`→`browser_storage`; reads `env_read`→`host_secret`, `net_recv` / `ipc_recv`→`untrusted_input`. Hand-written YAML overrides on `(module, name, kind)`. 419 previously-uncovered primitives now flow through `verify-claims`. Shipped `taint_sinks/host_filesystem.yaml` and `taint_sinks/network_send.yaml` removed (they duplicated io_primitives). New zones `host_env` / `ipc` / `browser_storage` and labels `host_secret` / `untrusted_input`. `module_attr_ref` joins `TAINT_CALL_EDGE_TYPES`.
- **Browser-local storage split out of filesystem categories**: new `browser_storage_write` primitive (`localStorage.setItem` / `sessionStorage.setItem` / `.clear` / `.removeItem`, moved from `javascript.yaml#fs_write`) and new `browser_storage_read` category (`localStorage.getItem` / `sessionStorage.getItem` / `indexedDB.open` / `caches.{open,match,has,keys}`, moved from `fs_read`). Auto-import routes writes to the `browser_storage` zone; reads stay project-local since sensitivity depends on stored content. `document.cookie` stays under `env_read` pending a getter/setter split.
- **Full-suite CI cadence switched to twice-daily** (01:00 / 13:00 UTC) from every-4-hours. Singleton concurrency unchanged.

### Fixed

- **Boundary node ID well-formedness across producers**: a single invariant — boundary-node IDs must be the 5-part `{lang}:{path}:{span}:{name}:{kind}` shape — was being violated by six producers, each leaking raw paths or unresolved markers into the language slot of synthesized boundary nodes. Fixed: Markdown link extraction (URLs landing in language slot, 9 nodes); Vue `imports_component` (raw paths, 871 nodes on chatwoot); `manifest_targets` gradle/csproj `defines_target` (Java path strings, 34 nodes on kafka); bash `sources` edges (8 nodes); TOML `[project.scripts]` `defines_target` (`hypergumbo_core/cli.py` as language); five extended1 analyzers — luau / smithy / hack / jsonnet / apex — emitting 2-part `unresolved:{name}` dsts (39 jsonnet nodes on alertmanager). Each producer now emits a properly-formed 5-part id and stashes the raw path on `edge.meta.target_path`; the `build_target.py` linker reads from meta with a dst fallback. Six remaining extended1 analyzers (robot / racket / purescript / scheme / matlab / prisma) still emit a 3-part shape with malformed name/kind slots — deferred follow-up.
- **Tier 1 dataflow: trailing comments shadowing real-code nodes**: when a real-code node and a trailing comment both started on the same line — `v := compute(x)  // godoc` — the comment overwrote the real-code entry in the line→deepest-node index, leaving the call edge unannotated. Fix is a one-line predicate that skips nodes whose `type` contains `"comment"` (covers `comment` / `line_comment` / `block_comment` / `doc_comment` across every tree-sitter grammar). Empirical Go fixture: calls-edge `access_mode` coverage 43% → 71%. Benefits every tree-sitter language analyzer (Go, Kotlin, Rust, TypeScript, Erlang, Java). Tagged `awaits_bakeoff_validation`.
- **`pyproject.toml` malformed-TOML handling on Python 3.10**: `_load_pyproject` (and the parallel block in the `subprocess_cli` linker) wrapped a tomli fallback parse in `try/except ImportError`, so on 3.10 a `tomli.TOMLDecodeError` (a `ValueError` subclass) escaped the inner handler and was never reached by the outer `(ValueError, OSError)` handler — Python doesn't fall through to sibling except clauses after one fires. Refactored to resolve the loader once, then parse under a single decode-error handler. Surfaced as a 3.10 nightly test failure; 3.11+ was unaffected because tomllib's decode error reached the outer handler directly.
- **Pre-push hook no longer blocks `ci-failover disengage`'s repatriation push**: the failover guard was over-broad — it blocked every push to origin while failover was active, including the AGit feature-branch push (`refs/for/dev/<branch>`) the disengage script uses to open the Codeberg repatriation PR. Disengage was effectively bricked from the moment the guard landed. The hook now honors a `CI_FAILOVER_DISENGAGING=1` env var that the disengage script sets for that one push; direct pushes to protected branches on origin remain blocked.
- **Pre-commit bakeoff-running guard no longer false-positives on argv mentioning `bakeoff`**: the prior `pgrep -f '[s]cripts/bakeoff'` matched any process whose cmdline contained the substring — including `git add scripts/bakeoff-broad …` and heredoc commit messages naming the script. Now `pgrep` is the candidate gate; each PID's `/proc/<pid>/cmdline` is iterated NUL-delimited and only counts when some argv element matches the path-shape regex `^/?([^[:space:]/]+/)*bakeoff-(broad|deep)$`. Bash `-c` script strings (single argv element with embedded spaces) are rejected; real `python3 /path/to/scripts/bakeoff-broad …` invocations match at argv[1].
- **`auto-pr` Scenario B: PR-merged verification gate before close, post-rebase poll-and-merge loop**: timeout-recovery and hung-run paths in `scripts/auto-pr` now consult a pre-Scenario-B gate that checks whether the PR was merged during the timeout (poll endpoint 502'd while the merge actually completed) and falls back to a `mergeable=true` + short-timeout poll retry. When either fires the close-and-repush is skipped — merged → exit success, about-to-merge → fall through to the merge cascade. Post-rebase merge is now a labeled `while` loop with explicit `continue` after re-rebase (cap 3 iterations) instead of a single attempt + `Recovery:` hint.
- **`io-boundaries` CLI dropped leaf-caller roll-ups in the filter pass**: when `primitive_filter` or `exclude_tests` (default true) was set, `cmd_io_boundaries` reconstructed `BoundaryMapEntry` without `leaf_callers` or `entry_points_per_leaf`, so every bakeoff `io-boundaries.txt` artifact showed `chain_count > 0` with `leaf_callers=[]`. The leaf-rollup loop is now a public helper `compute_leaf_rollups`; the CLI lazily builds the reverse graph and recomputes rollups for the surviving chain subset. Tagged `awaits_bakeoff_validation`.
- **Python analyzer — module-level `NAME = ...` not indexed as Symbols**: the symbol-extraction pass walked classes / functions / methods only, so module-level constants (`PASS_VERSION`, `LANGUAGE_ALIASES`, `EXIT_SUCCESS`, …) were absent from `global_symbols`. Any `from <mod> import NAME` for such bindings missed the cross-file lookup and got synthesised as a tier-3 `external_symbol` instead — 151 ALL-CAPS externals on hypergumbo self-analysis. New emitter walks `tree.body` (top-level only) for `ast.Assign` and `ast.AnnAssign` with `Name` targets, including tuple-unpacking; skips `AugAssign` and Subscript / Attribute targets. The CSS-only `variable`-kind exclusion in the noise-filter is now language-conditional.
- **Python analyzer — monorepo `packages/<pkg>/src/<mod>/` layouts misqualified**: the previous helper only inspected `repo_root/src/`, so files under hatch / PDM / Poetry monorepo layouts (and hypergumbo's own `packages/<pkg>/src/`) fell back to a path-shaped qualifier like `packages.hypergumbo-core.src.hypergumbo_core.taxonomy` — invalid Python and not the real importable name. Replaced with a tree-walking source-root detector that picks the deepest matching root for each file. Single-root layouts collapse to the previous behaviour.
- **Python analyzer — dotted-submodule call resolution**: `_process_call` now emits `calls` edges for `from pkg.subpkg import X` + bare `X(...)` (e.g. `urlopen` from `urllib.request`) and `import pkg.subpkg` + `pkg.subpkg.X(...)` (multi-segment chain with an `ast.Attribute` receiver). Both were silently dropped, blocking io-boundaries and taint-flow from matching dotted stdlib primitives (`urllib`, `http.client`, `os.path`, `shutil`, `xml.etree`, `concurrent.futures`, `asyncio.subprocess`).
- **Rails exempt from import-edge framework demotion**: real Rails apps never have explicit `require 'rails'` (Bundler autoloads at boot), so `refine_frameworks` was demoting Rails to `dev_frameworks` and suppressing every `controller` / `route` / `form` / `serializer` concept tag from `rails.yaml`. New `_AUTOLOAD_BY_CONVENTION_FRAMEWORKS` exemption set, currently containing Rails. Sinatra (which IS explicitly required) stays demote-eligible — counter-test added.
- **Transcript-sync watcher doubling on SessionStart re-fires**: vendor sessions emit `session_id` on every lifecycle event (startup, resume, `/clear`, `/compact`); the unconditional launch call lacked a same-SID idempotence guard, so each re-fire stacked a fresh watcher on top of the live one — uniform 2x duplication of every event in 4 of 132 archived sessions. Two-layer fix: a same-SID PID-file kill before the orphan sweep, plus a `pgrep` fallback for watchers whose PID file was lost.
- **Transcript-change hook: TOCTOU race on injection-state file**: the load → decide → save critical section is now wrapped in an advisory `fcntl.flock` on a per-session `.lock` sibling. Before the fix, parallel PostToolUse hooks fired by the agent's parallel tool calls all read the same pre-write state, independently selected the same playbooks, and emitted duplicate injections — measured at a 33% session-wide violation rate across 6 different playbooks, with some duplicates landing 0.4 s apart.
- **IO catalog — `replace` / `rename` added to `ambiguous_names`**: the matcher's short-name fallback was matching every `something.replace(...)` as `pathlib.Path.replace` (a filesystem rename), producing 40+ false-positive `fs_write` chains on self-analysis from string-normalization sites like `name.replace("-", "_")`. Resolved calls with a `pathlib.Path` module hint still tag correctly. `fs_write` chain count: 138 → 98.
- **`sketch_embeddings` loads HuggingFace models offline-first**: a new helper tries `SentenceTransformer(name, local_files_only=True)` first and falls back to a normal load only on `(OSError, ValueError)`. Eliminates the "unauthenticated requests to the HF Hub" warning that fired on every `hypergumbo .` run with the embeddings extra installed.
- **`release.yml` pip-audit CVE-ignore aligned with `ci.yml`**: adds `--ignore-vuln CVE-2025-71176` (pytest 9.0.2 TOCTOU, dev-only transitive via `pytest-textual-snapshot 1.1.0`; single-tenant self-hosted runner). Both gates drop the ignore when `Textualize/pytest-textual-snapshot#24` ships.
- **`ci.yml` / `release.yml` pip-audit ignore for CVE-2026-3219**: pip concatenated-ZIP+tar archive confusion (CVSS 4.6 MEDIUM; AV:L, UI:A, VI:L). Fix is pip 26.1, but that release was not yet on PyPI when the CVE published 2026-04-20; the existing `pip install --upgrade pip` step picks it up automatically once it ships. Zero attack surface on the self-hosted runner.

### Removed

- **Third-party wrappers purged from every I/O catalog**: catalog membership is now strictly "the language ships it" — the previous grandfathered HTTP-client carve-out was a slippery slope. Per-language removals: **Python** — `requests` / `requests.Session`, `aiohttp.ClientSession`, `httpx.Client` / `AsyncClient`. **Java** — Apache Commons IO, Netty, OkHttp, Spring Web (`RestTemplate` / `WebClient`), Apache HttpClient 4/5, Unirest, Retrofit, Spring Data + Hibernate, SLF4J, Log4j 1.x / 2.x, Logback (JDK + Jakarta EE stay). **JavaScript** — npm HTTP clients (`axios`, `node-fetch`, `ky`, `superagent`, `got`, `undici`), Express, Fastify, Koa (Node built-ins and browser globals stay). **Rust** — `tokio::fs`, `tokio::net::*`, `hyper`, `axum`, `actix_web`, `reqwest` (`std::*` stays). **Scala** — fs2, cats-effect, sttp, http4s, akka, pekko, Play, Slick, Doobie, Quill, ScalikeJDBC, Anorm, ReactiveMongo, ZIO, scala-logging (`scala.*` + inherited `java.*` stay). Structural tests iterate every catalog primitive and assert a stdlib module prefix. Dropped chains resurface in `external_potential`.

## [2.7.0] - 2026-04-21

### Added

#### Rust analyzer backend (ADR-0014)

- **SCIP ingestion**: new `hypergumbo_core.scip` module parses Sourcegraph SCIP symbol strings and protobuf indexes (vendored binding, `scripts/build-scip-proto` regenerates at pinned SHA), then translates them to hypergumbo `Symbol`/`Edge`/call-reference objects. Adds `protobuf~=6.33` to hypergumbo-core.
- **`hypergumbo-lang-rust-analyzer` optional package**: shells out to `rust-analyzer scip`, translates the index to IR, and post-processes Rust function stable_ids through a `rust.py` parity helper so tree-sitter + SCIP symbols dedup under a single identity. Three discriminated exceptions cover missing binary / invocation failure / no output; 600 s default timeout.
- **Graceful-degrade orchestration**: `try_analyze_with_rust_analyzer` returns `None` on any failure with deduped fall-through messages. Registered analyzer at priority 45 alongside `rust.py` at 50.
- **CLI + install surface**: new `--backend rust-analyzer` root flag (sets `HYPERGUMBO_RUST_ANALYZER=1`), `install-rust-analyzer` / `uninstall-rust-analyzer` subcommands, and `install-extras` / `uninstall-extras` umbrellas with `--check` status table and `--skip` exclusion.

#### Linkers (Framework subcategory)

- **Controller-routes linker**: `contains_routes` edges from `concept: controller` classes to nested route handlers. Covers NestJS, Spring Boot, ASP.NET, Laravel, Symfony, Phoenix, Micronaut, Ktor, Grails, CakePHP.
- **Router-routes linker**: `registers_routes` edges from `concept: router` symbols to nested route registrations. Covers Phoenix, http4s, http4k, Yesod, giraffe, pedestal, ring-compojure, cowboy, sveltekit/remix/nuxt, vertx, plumber, laminas.
- **Rust trait-impl dispatch linker**: fans `dispatches_to` edges from each trait symbol to every concrete method on implementing structs. Generic-bound / `dyn Trait` call-site resolution deferred.
- **Django ORM dispatch linker**: `dispatches_to` edges from Django subclasses (`Model`, `Manager`, `QuerySet`, `ModelAdmin`, `ModelForm`, `View`, …) to user-defined overrides of framework-called methods.
- **Jackson / JavaBean serialization dispatch linker**: `dispatches_to` edges from annotated Java/Kotlin/Scala classes to bean-convention accessors (`getX`/`setX`/`isX`) and method-level handlers.
- **Airflow dispatch linker**: `dispatches_to` edges from `BaseOperator`/`BaseHook`/`BaseSensor`/`BaseTrigger` subclasses to framework-called lifecycle methods (`execute`, `pre_execute`, `poke`, `on_kill`, …).
- **Kafka Streams dispatch linker**: `dispatches_to` edges from classes implementing any of 17 Kafka Streams callback interfaces (`ValueMapper`, `Transformer`, `Processor`, `Aggregator`, +`*Supplier` forms) to their callback methods.

#### HTTP linker (cross-language)

- **Elm client detection**: HTTP linker scans `*.elm` files for `Utils.Api.<method>` wrappers, `Http.get`/`Http.post` record forms, and `Http.request`, plus indirect `let url = String.join "/" [...]` URL folding.
- **JS/TS backtick template-literal `fetch`/`axios` with module-const folding**: folds backtick URLs against module-scope constants; unresolved `${NAME}` slots map to path parameters with prefix-match fallback.

#### Entrypoints (concept → entrypoint mapping)

- **`error_handler` → `ERROR_HANDLER`** (confidence 0.95): 37 framework YAMLs — fastapi, express, django, aspnet, flask, actix, axum, gin, nestjs, rails, laravel, symfony, phoenix, …
- **`form` → `FORM`** (confidence 0.90): 12 framework YAMLs — Django, Flask-WTF, Laminas, cakephp, laravel, symfony, yii, pyramid, rails, remix, sveltekit, yesod.
- **`serializer` → `SERIALIZER`** (confidence 0.90): 9 frameworks via class-level `base_class` match — DRF, Flask Marshmallow, grape, laravel, litestar, plumber, pyramid, quart, rails.

#### Behavior map

- **Per-handler forward slices from `run`**: emits `slice.handler.<METHOD>.<path>.json` per detected route handler using bakeoff-proven parameters. Capped at 25; `--no-handler-slices` / `--max-handler-slices N` control behavior.
- **Method-call recovery linker**: rewrites `calls→Class` + `unresolved-call(name=foo)` pairs into direct `calls→Class.foo` edges when the class contains a matching child. Language-agnostic.
- **Route materializer dedupes against analyzer-emitted routes**: fixes Django CBV double-counting on pretix (985 → ~500 unique routes).
- **Class-level annotations propagate to methods for `--exclude-annotated`**: helps Spring controllers, Django CBVs, and other class-level-registered frameworks.
- **IO-boundary leaf-caller roll-ups**: `BoundaryMapEntry` gains `leaf_callers` and `entry_points_per_leaf` so shared helpers don't collapse disjoint caller chains.
- **Gradle / Maven dependency manifest for JVM tiers**: new `jvm_deps.py` parses `build.gradle`, `build.gradle.kts`, and `pom.xml`; direct deps → tier 2, unknown → tier 3. Manifest scan skips test-fixture directories (fixes detekt misdetecting `react` from fixture `package.json`).

#### Language support

- **Haskell module exports as dead-code seeds**: parses `module Foo (publicFn, Type(..)) where` headers and marks listed symbols `is_exported=True`.
- **Yesod framework detection + pattern set** (`frameworks/yesod.yaml`): covers `mkYesod`/`parseRoutes` quasi-quoter, Warp runner, `Yesod`/`YesodSubsite` typeclasses, and `<method><Resource>R` handler convention.
- **Kotlin extension-function call-site dispatch**: `receiver.extFn()` emits `calls` edges to the extension definition when receiver type matches. Evidence `ast_call_extension` at confidence 0.80.
- **Unresolved-call edges for bare global JS/TS calls**: `console.log()`, `localStorage.setItem()`, `navigator.sendBeacon()`, `window.fetch()`, `Deno.readFile()`, etc. emit unresolved edges when no import binding shadows them.

#### I/O primitive catalogs

- **TS/JS bare-name and namespace/default imports traced**: emits unresolved-call edges for `import { existsSync }`, `import * as fs`, `import axios`. Verified on create-next-app (0 → 35 boundaries) and apollo-server (7 → 14).
- **JavaScript browser APIs**: WebSocket, EventSource, BroadcastChannel, XMLHttpRequest, localStorage / sessionStorage / indexedDB / caches, ….
- **Java catalog expansion** (~136 → 312 primitives): full JDBC + JPA + Hibernate + Spring Data; SLF4J / Log4j / Logback / JUL; Apache HttpClient, Spring WebClient, Unirest, Retrofit, Commons IO. Kotlin inherits.
- **Elixir catalog** (`io_primitives/elixir.yaml`): stdlib, HTTPoison / Tesla / Req / Finch / Mint / `:httpc`, Phoenix/Plug, Ecto/Postgrex/MyXQL/Redix, GenServer/Oban/Task IPC.
- **Kotlin catalog** (`io_primitives/kotlin.yaml`): previously aliased to `java.yaml` (detekt produced only 1 boundary). Covers `kotlin.io` File/Path, ktor client/server, `android.util.Log`, `kotlin-logging`, Exposed ORM.

#### Stop hook & bakeoff validation

- **Stop-hook nudge for `awaits_bakeoff_validation` backlog**: appends an `## AWAITS_BAKEOFF_VALIDATION BACKLOG` section when tag-bearing items exceed `threshold` and the latest DEEP cycle is older than `stale_cycle_hours` (defaults 5 / 72 h). Configurable under `stop_hook.awaits_bakeoff_validation_nudge`.
- **`awaits_bakeoff_validation` cross-reference in reflect pipeline**: `bakeoff-deep-reflect` injects per-claim prompts and records `moved` / `no_move` / `inconclusive` verdicts. `aggregate --apply-verdicts` executes the tracker mutations (`moved` strips the tag; `no_move` spawns a regression sub-item). Dry-run by default.

#### CI & smart-test

- **`test-agent-infra` full-suite CI job**: new hard-gate job in `full-suite.yml` running the top-level `tests/` directory, closing the 4-hour cadence gap for `scripts/agent-supervisor`, `.agent/hooks/_shared/*.py`, and tracker-sync glue.
- **Per-PR smart-test coverage for top-level infrastructure**: new `top_level_test_map.py` maps changed top-level paths to `tests/test_<basename>.py`, folded into `AFFECTED_TESTS` by `smart-test`.

#### Agent-supervisor

- **`scripts/agent-supervisor` daemon**: Python daemon that monitors reserved-prefix tmux sessions (`hypergumbo-session-*`) and replaces stuck ones (≥ 15 min of no pane-byte delta) with fresh vendor CLIs seeded with `HYPERGUMBO_RESPAWN=1`. Subcommands `run` / `status` / `stop`; single-instance via `fcntl.flock`; state under `~/hypergumbo_lab_notebook/agent-supervisor/`. Rate-limited at 24 spawns / 24 h with auto-shutdown after 20 saturation ticks.
- **Respawn hook surface**: `.agent/hooks/_shared/touch_heartbeat.sh` sourced from every per-turn hook for telemetry; vendor session-start hooks branch on `HYPERGUMBO_RESPAWN` to auto-enable autonomous mode per `autonomous_intent.txt` and emit a seed prompt.
- **Meta-circuit-breaker**: classifies replacements as no-progress (≤ 512 pane bytes) vs progress and auto-pauses after 5 consecutive no-progress failures. `agent-supervisor resume` clears the sentinel.
- **Non-interactive seed-prompt bootstrap**: polls `tmux capture-pane` for content stability (15 s deadline), then injects `"begin"` to trigger the first model turn. Vendor-agnostic.
- **YOLO / bypass-sandbox invocation**: per-vendor flags skip approval prompts (Claude Code `--dangerously-skip-permissions`, Codex `--dangerously-bypass-approvals-and-sandbox`, Cursor `--force`, Gemini `--approval-mode=yolo`). Supervisor should run in a snapshotted VM.
- **Vendor Parity for Respawn table in AGENTS.md**: authoritative per-vendor table (Claude Code, Codex CLI, Cursor, Gemini CLI) covering hook paths, graceful-exit keystroke, and CLI invocation. Claude Code's `/quit` verified; others marked unverified with a documented verification procedure.
- **Operator-affordance fixes**: `stop` no longer ambushes the next `run` (checks `supervisor.lock` pid first); new `debugging-reset-rate-limit` subcommand zeros the 24 h spawn counter.
- **Intent/mode split in `loop-toggle`**: new gitignored `autonomous_intent.txt` records project intent separately from session runtime mode. Stop-hook circuit-breaker trips now deactivate the session without suppressing project intent.

### Changed

- **Linker subcategory vocabulary restored** (ADR-3bbb): Protocol / Bridge / Framework / Infrastructure subcategory taxonomy is now first-class. Every linker module docstring declares its subcategory; `docs/LINKERS.md` enumerates all 45 linkers with a Subcategory column.
- **Stop hook: process-aware pause replaces 150 s blanket sleep**: polls every 3 s (1800 s cap) while `pytest` / `smart-test` / `auto-pr` / `merge-pr` are alive; returns immediately when none. Configurable via `stop_hook.watched_*` keys; `watched_process.py` filters `bash -c` / `sh -c` wrappers and normalises Python version suffixes.
- **Dead-code prospector: 8 → 46 gap categories**: adds language-gated rules (Rust trait impls; Python dunders / Django / Airflow; Go receiver methods / k8s / Cilium; Java JavaBean / Kafka / Spring; TS/JS React / Redux / Superset / Apollo). Reduces `uncategorized` on the 2026-04-11 corpus (92,218 candidates, 11 polyglot repos) from **94.0 % → 43.5 %**.
- **Behavior map node IDs use repo-relative paths**: strips the `repo_root` prefix from every Symbol/Edge/UsageContext path. Paths outside `repo_root` preserved.
- **`generate-concepts` scans Python source for programmatic concept emitters**: catches cases like `py.py` emitting `main_guard` from its AST walker. Ghost count 1 → 0.
- **`generate-concepts` detects variable-name and tuple-membership consumer patterns**: recognises `concept_type in (...)` / `{...}` / `[...]` and `not in`. 30 concepts flip inert → live; coverage moves 7/309/0 → 37/279/1 (live/inert/ghost).
- **`test-coverage` surfaces per-language false-negative caveats**: text output prints the ~20% recall gap and per-language blind spots (Java/Spring MockMvc, Kotlin PSI, Go YAML reflection, Scala macros, Ruby `described_class`, Python `parametrize`, JS/TS `describe.each`, C# `[Theory]`/Moq). JSON gains a structured `caveats` field.
- **Unified path argument across subcommands**: every subcommand accepts both `hypergumbo <cmd> /path` and `hypergumbo <cmd> --path /path`.
- **`routes` excludes test-file routes by default**: 14% of plausible's routes were from tests. `--include-tests` opts back in.

### Fixed

#### CI / build system

- **Argparse sentinel test dropped + nightly retry Node.js ordering**: (1) `test_discuss_rejects_ack_thread_before_message` deleted after Python 3.12/3.13 argparse backtracking changes. (2) `test-matrix-retry` in `nightly.yml` / `release.yml` had `actions/download-artifact@v3` before `Install Node.js`, firing full-suite on every matrix value when any primary failed.
- **`tree-sitter-c-sharp` pin tightened to `~=0.23.5`**: 0.23.5 flattened named-argument nodes and broke detection under the loose `~=0.23.1` pin; `csharp.py` named-arg handling updated.
- **`concurrency.cancel-in-progress` on tracker-ci.yml**: prevents stacked runs on retry (matches `ci.yml` block).
- **Top-level `tests/` drift**: three pre-existing failures surfaced on instrumentation. `test_committed_file_is_up_to_date` now passes `ANALYZER_SRC_DIRS` to `scan_producers`; two `TestLogTrainingExampleCohortMetadata` tests assert `pipeline_version == "v2"`.
- **`release-check` gitleaks noise quieted via `.gitleaks.toml`**: `gitleaks detect --no-git` walks the working tree regardless of `.gitignore`, so local-only agent state (transcripts, injection history, training data, rotation locks) was producing ~395 false positives per scan — mostly the 40-hex SCIP commit SHA matching the `sourcegraph-access-token` rule inside quoted transcript content. New config path-allowlists everything under `.agent/` except the committed subtrees (`agent_playbooks_protocols_sops_skills/`, `hooks/`, `tracker/`, `tracker-workspace/`, `cooldown_prompt.md`, `stop_reflect.md`) plus `__pycache__/`. Also drops scan time from ~1 min / 1.06 GB to ~8 s / 73 MB.
- **`hypergumbo-lang-rust-analyzer` added to `bump-version` and `release-check`**: the package's `pyproject.toml` and `__init__.py` are now bumped alongside the other main packages, and `release-check` includes it in the version-sync audit, build loop, and wheel-install check. Previously `prepare-release 2.7.0` left it pinned at 2.6.0.
- **`release-check` ruff gate cleared for top-level `tests/`**: 7 pre-existing violations (2 × RUF012 class-level fixture constants, 2 × F821 unresolved `"Any"` string annotations on `capsys`, 1 × RUF013 implicit `Optional`, 2 × RUF100 unused `noqa` targeting non-enabled annotation rules) were fixed in place or added to the test per-file-ignore list. `S607` and `RUF012` joined the existing test-scope ignore set; the per-file-ignore stanza now covers both `packages/*/tests/**/*.py` and the repo-root `tests/**/*.py`.
- **`release-check` pytest stage realigned with sibling full-suite runners**: previously ran `pytest --full --cov-fail-under=100 --quiet 2>/dev/null`, routing through the smart-test pytest wrapper — a dev-loop tool whose affected-only selection and targeted-manifest side effect are inappropriate for a release gate (ADR-0010). The three other authoritative full-suite runners (`full-suite.yml`, `nightly.yml`, `release.yml`) all call pytest directly. `release-check` now matches that pattern: `python -m pytest packages/*/tests/ "${COV_PATHS_ALL[@]}" -n auto --cov-fail-under=100`, stderr no longer redirected to `/dev/null`, output captured to a dedicated `.ci/release-check-pytest.log` named in the failure message. Coverage scope extended to `hypergumbo-tracker/src` so every package `bump-version` touches is gated.
- **New `scripts/lib/cov-paths.sh`**: single source of truth for the per-package `--cov=` args needed by authoritative full-suite runners. Sourced by `release-check`; intentionally not sourced by `smart-test` (dev-loop keeps its own coverage policy, e.g., excluding tracker). Adding a new released package now means appending one line to this file instead of editing every gate in parallel.
- **`release-check` no longer false-positive-fails on fresh release branches**: the "Check if up to date with remote" step captured `$(git rev-parse "origin/$CURRENT_BRANCH" 2>/dev/null || echo "none")`. Without `--verify`, `git rev-parse` echoes the input ref to stdout *and* returns non-zero on an unresolvable ref, so `REMOTE` ended up as the multi-line string `"origin/release/vX.Y.Z\nnone"` — failing both the `== "none"` warn branch and the `git merge-base --is-ancestor` warn branch — and blocking the release gate every time `prepare-release` created a brand-new branch. Switched to `git rev-parse --verify "origin/$CURRENT_BRANCH^{commit}"`, which emits nothing and exits non-zero on an unknown ref, so the fallback branch is the only thing the substitution captures.
- **`smart-test` and `prepare-release` no longer die with SIGPIPE (141) on release commits**: both scripts run `set -o pipefail` and both had a `find … | head -1` pipeline that `head` closes after one line, propagating SIGPIPE back to `find`/`sort` and killing the enclosing script with 141 before its real work completes. In `smart-test`'s VERSION_ONLY branch (scripts/smart-test:601, the "one test per affected package" selector for release-commit manifests) the failure meant the targeted manifest was never written, so `auto-pr`'s `elif smart-test --manifest` at scripts/auto-pr:1000 fell through and printed the misleading `⚠️  Manifest generation skipped (no stable hypergumbo?)`. CI's per-PR `pytest` job then rejected the resulting stale manifest with `❌ No valid manifest - cannot run tests`. Fixed: the smart-test site now uses `readarray` into a process-substitution so there is no outer pipeline for pipefail to kill; the prepare-release site (scripts/prepare-release:146, checking whether any tracker ops are pending) uses `find -print -quit` so there is no pipe at all.

#### auto-pr

- **`.ops` backup/restore no longer overwrites concurrent tracker writes**: new `_ops_union_restore_file` helper performs an order-preserving line-level union instead of `cp`-clobbering; restore loop enables `shopt -s dotglob` so dotfile `.ops` paths match.
- **Exit 2 (timeout) soft-retry**: the hung-run retry loop previously fired only on Exit 3. On Exit 2, `auto-pr` now re-polls once with a 300 s timeout and does one close-PR + repush before escalating to Scenario B.

#### Stop hook

- **`stop_hook_state.json` write discipline**: jq merge now starts from an explicit maintained-field extraction instead of `.`, so dropped keys from old migrations no longer linger. Recover-state playbook documents the field table.

#### Analyzers & edges

- **Solidity file-level `using X for Y;` applies inside contracts**: edge extractor now unions contract-scoped with file-level `using_libraries` set.
- **`test-coverage` recognises framework-tagged tests outside test paths**: any function with a `meta.concepts` entry starting `test` is treated as a test. Fixes shellcheck's Template-Haskell `$forAllProperties` case (2214 `prop_*` functions → 0% reported coverage before).
- **`dead-code-maybe` drops generated-file candidates**: any candidate with `supply_chain.is_generated_file=True` is filtered before ranking. Language-agnostic.
- **Django CBV routes expand per declared HTTP method**: `path("/foo/", FooView.as_view())` previously emitted a single `[GET]` route; new `expand_class_based_view_routes` post-pass emits one route per declared method. Out-of-repo view classes stay `[ANY]`.
- **Java `size`/`length`/`copy`/`find` no longer misclassified as `fs_read`**: added to io-boundary `ambiguous_names`.
- **Scala framework detection reads `project/*.scala` and `project/*.sbt`**: SBT meta-build convention keeps real coordinates in `project/Dependencies.scala`. Docspell's http4s imports are now visible to `profile.frameworks`.
- **Laravel `apiResource()` phantom routes eliminated; `.except()` / `.only()` honored**: 5 routes instead of 7 (index/store/show/update/destroy). Koel: ~40 phantom routes eliminated (~19% of 207).

#### CLI

- **`--config-extraction=embedding/hybrid` warns when sentence-transformers is missing**: both modes silently degraded to heuristic. Dispatcher now emits a one-shot stderr notice before falling back.
- **`verify-claims` surfaces languages with no taint-flow catalog**: trivially-passing claims against unanalyzed languages previously gave false security confidence. JSON schema unchanged.
- **`io-boundaries` distinguishes "no I/O" from "language unsupported"**: `IoBoundaryCatalog` gains `is_supported: bool`; JSON output adds `unsupported_languages: []`.
- **Subcommand parser cleanup**: (1) `hypergumbo foobar` prints a `Did you mean: …` via `difflib` instead of silently inserting `sketch`. (2) `--debug` stripped from argv in any position.
- **Embedding-model load quieted**: `_hf_noise.suppress_hf_noise()` runs at `sketch_embeddings` import (before `sentence_transformers` caches env) via `setdefault` so user overrides are preserved.
- **`-e/--exclude` glob normalization**: `ui/`, `ui/**`, `**/ui/**`, `**/ui` behave consistently with bare `ui`. Path-anchored patterns like `cmd/server.go` honored against the relative path.
- **README / markdown heading bleed**: ATX headings in rendered `.md`/`.mdx`/`.markdown`/`.rst` files demoted 2 levels so they don't compete with hypergumbo's H2 structural sections.
- **Token budget validation**: `-t 0` and negative values rejected by argparse on `sketch` and `explain`.
- **Single-file input exits cleanly**: `hypergumbo run` / `sketch` on a file prints a hint and `sys.exit(1)` instead of `NotADirectoryError`.
- **Quieter partial-linker warnings on polyglot repos**: suppress when the only met requirement is a language-file presence check. Alertmanager: 8 warnings → 1.
- **`--require-section` actually works**: fixes `max_tokens <= base_tokens` early-return bypassing section gates. Verified on alertmanager `-t 500`.

### Performance

- **Cached secret-scan results across warm sketch runs**: `scan_content_cached` keys gitleaks output by sha256 (8 entries). Warm `hypergumbo sketch` ≈ `--no-secret-scan` time (~7 s on alertmanager, was ~15 s). Cache invalidates on repo state change.

### Documentation

- **`docs/agent-supervisor.md` operator guide**: net-new user-facing doc covering first-time setup, daily operations, `status` JSON semantics, edge cases, and troubleshooting matrix. Linked from `README.md`.

## [2.6.0] - 2026-04-12

### Changed

- **Stop hook relaxed on CONVERGED bakeoffs**: guidance now leads with `tracker ready` instead of requiring reflect/aggregate when bakeoff is converged.
- **Bakeoff-deep hub-collision warning**: `pick_reverse_slice_seeds` warns on seeds with `prod_in_degree > 1000`.
- **`io-boundaries` defaults to production-only**: test chains excluded by default (was 78% noise). `--include-tests` opts back in.
- **Adaptive hop limit removed from slice**: 3-10 hop limit replaced by `max_files` (100) and hub pruning (50). `--max-hops` still available for explicit control.

### Added

#### Developer experience

- **`auto-pr --tracker-id`**: on merge, appends a discussion entry to the referenced tracker item citing the PR number and dev SHA.
- **`bakeoff-map` script**: walks bakeoff artifacts and emits a chronological map of sessions with convergence verdicts, pipeline-stage completion, and anomalies.
- **`tracker-path-linter` V1**: verifies file-path tokens in tracker items resolve to real files. Stale references carry fuzzy-match suggestions.
- **`audit-stale-timestamps` V1**: checks agent state files for embedded-timestamp drift (e.g. `last_completed_utc` vs file mtime).

#### Slice telemetry

- **Forward-dataflow admission-rule telemetry and option 2 evaluation**: `SliceResult.admission_stats` records per-rule counters for edges admitted/rejected during forward dataflow BFS. Telemetry across 4 repos (~188k edges) shows zero additional edges from option 2 — option 1 (writer-source admission) remains canonical. Re-evaluation trigger in ADR-0015 §6.1.

#### Linkers (Framework subcategory)

- **`go_memberlist` linker**: `dispatches_to` edges from `memberlist.Create` to the 12 canonical delegate methods (`NotifyMsg`, `GetBroadcasts`, `LocalState`, etc.). Used by alertmanager, consul, nomad, serf, vault.
- **`go_cobra` linker**: `dispatches_to` edges from `cobra.Command{…}` struct literals to handler functions in `Run`/`RunE`/`PreRun`/`PostRun` and `Persistent*` variants. Used by kubectl, helm, hugo, prometheus, terraform, docker. Package-level `var cmd = &cobra.Command{…}` declarations now emit edges from the var symbol when no enclosing function exists.

#### Behavior map

- **`hypergumbo dead-code-maybe` subcommand**: finds production callables unreachable from entrypoints via BFS over `calls`, `dispatches_to`, `routes_to`, and `wraps` edges. Configurable seed sets (`--seeds {entrypoints,tests,exports,all}`), text/JSON output, `--min-confidence` filtering, ranked by LOC. Cross-language string collision signal detects missing linker edges; FFI-signature auto-flag boosts FFI-marked candidates; `--exclude-exports` filter completes the three-filter set.
- **`Symbol.is_exported` across 5 languages**: new boolean marking public-API callables. Go capitalized identifiers, Rust `pub`/`pub(crate)`, `public` modifier (Phase 1); Python `__all__` / leading-underscore (Phase 2); TS/JS `export` statements; Kotlin extension functions; Scala secondary constructors. `--seeds exports` treats exports as reachability seeds. Drops dead-code false-positive rates 70-83% on Python framework libraries.
- **Generated-code detection and centrality demotion**: `is_generated` flag on files/symbols detects OpenAPI models, protobuf stubs, K8s code-gen, go-swagger output (`api/v2/restapi/`, `api/v2/models/`, fingerprint files), and `openapi-gen/` directories. Content-based header scanning (`// @generated`, `// Code generated … DO NOT EDIT.`) in the first 4 KiB of 36 text-like extensions. Generated code receives 95% centrality penalty, and `dead-code-maybe` unconditionally drops any candidate whose file is flagged generated.
- **Test file classification**: `is_test` decoupled from supply-chain tier as independent axis. Co-located test files (`_test.go`, `.test.js`, `.spec.ts`) classified as tier 1 instead of tier 2.
- **Return-type registry for chained receiver resolution**: `method_return_types` populated during Pass 1 for Go and Java. Enables `x := e.Query(); x.Rows()` resolution via the registry. Inline chained calls like `e.NewQuery().Exec()` resolve at confidence 0.75.
- **Go build-tag-gated alternate definitions**: `//go:build` directives emit `build_tag_alternative_of` edges between same-named symbols in mutually exclusive files.
- **Event-sourcing linker expansion**: extends event detection to Guava EventBus, generic Java event bus, Go channel-based events, and Go event bus method calls.
- **Go closure wrapper edges**: route registrations through closure wrappers (e.g. `wrapAgent(api.query)`) emit `wraps` edges. Covers Gin/Echo/Fiber and Gorilla mux/stdlib.
- **Import-based framework validation**: manifest-detected frameworks cross-referenced against import edges. Test-only or unimported frameworks reclassified as `dev_frameworks`.
- **Go tier 2/3 classification via go.mod**: unresolved Go external references classified using `go.mod` — direct deps tier 2, indirect/stdlib tier 3. Language-agnostic `DependencyManifest` enables future extension.
- **Gradle multi-project workspace detection**: `detect_package_roots()` now parses `settings.gradle` / `settings.gradle.kts` `include` directives. Gradle subprojects are classified as workspace members, fixing degenerate tier distribution on Gradle monorepos like Kafka.
- **Orchestration hub floor for symbol ranking**: functions with out-degree ≥ 20 get a minimum effective in-degree of `sqrt(out_degree) * 0.8`, preventing orchestration hubs (main, run, app) from being buried by within-file dampening.
- **Event edge type weights**: `event_subscribes`/`event_publishes` raised to 0.8 (was 0.5). `dispatches_to` added at 0.6.

#### Language analyzers

- **TLA+**: tree-sitter analyzer for `.tla` formal specification files. Extracts module, operator, constant, variable, theorem, and assumption symbols. EXTENDS/INSTANCE as `imports`, cross-references as `references`.

#### Dataflow library_patterns expansions

- **Python AST wiring**: `python.yaml` ships `library_patterns` for common mutating/reading methods. `annotate_dataflow_ast` now consumes these as a per-language fallback for Python's AST analyzer.
- **Python serialization + file-position primitives**: 14 patterns — `json.dump`/`pickle.dump`/`yaml.dump` as write, `json.load`/`pickle.load`/`yaml.load` as read, `.seek` as mutate, `.truncate` as write.
- **Cross-language library_patterns**: name-based access_mode heuristics for Java (25 patterns), JS/TS (23 each), C# (24), and Kotlin (17). Enables `access_mode` annotation for dataflow slicing in these languages.
- **Go state-mutating verbs**: `.Expire`, `.GC`, `.Truncate`, `.Drop`, `.Init`, `.Reload` tagged `access_mode=write`.

#### Training data pipeline

- **Per-session transcript sync** (ADR-0018 amendment): concurrent sessions now write to isolated files keyed by `session_id` instead of racing on shared state. Session-end rotation atomically promotes files into `.last_*`/`.second_to_last_*` slots. Cursor exempted via sibling check; injection-history sidecar tracks playbook events.
- **v0 corpus cohort backfill**: `backfill-training-data-cohort-tags.py` writes a sidecar with per-entry `infra_sha`, `playbook_registry_sha`, `main_llm_presumed`, and playbook counts. Re-runnable, non-destructive.
- **Per-entry cohort metadata**: `log_training_example` now writes `pipeline_version`, `infra_sha`, `playbook_registry_sha`, `main_llm`, `vendor`, `vendor_version`, and `scoring_model` on every entry. Distribution shifts discoverable from the corpus alone.
- **Multi-vendor interjection normalization**: `filter-transcript.py` emits `normalized_user_interjection` rows for user interjections across Claude Code, Codex CLI, and OpenHands. `pipeline_version` bumped to v2.

#### CLI & infrastructure

- **`hypergumbo config <lang>`**: shows all per-language configuration (dataflow patterns, IO primitives, function summaries) in one view. Supports `--format json|yaml|text`.
- **smart-test flock guard**: concurrent invocations prevented via `flock`. Second invocation exits immediately naming the holding PID.
- **`auto-pr` resilience**: `list`/`status` detect and `prune` removes stale vPR entries. Already-merged push rejections handled gracefully. New `.git/AUTOPR_LAST_RESULT.json` sentinel records outcome on every exit.
- **`merge-pr close <PR>`**: close a PR without merging, with optional `--reason` audit-trail comment.
- **Bakeoff-deep integration tests**: 13 tests covering `init → cohort → cycle → iter-NNN/` end-to-end.

#### Dead-code prospector: polyglot-only filter

- `dead-code-prospector-run.py` skips monoglot repos (fewer than 2 languages with ≥10 files each). `--include-monoglot` bypasses.

#### Go encoding/serialization callback entrypoints

- Go marshal/unmarshal methods (`MarshalJSON`, `UnmarshalYAML`, etc.) detected as `serialization_callback` entrypoints via `go-encoding-callbacks.yaml`. Previously invisible to the call graph.

#### Broker / server lifecycle entrypoint heuristics

- Three new naming-tier patterns detect JVM broker lifecycle methods (`*Server.startup/start/run/shutdown`, `*Apis.handle*/process*/dispatch*`, `*Acceptor.run`) as `CONTROLLER` entrypoints. Surfaces the broker request-dispatch surface on Kafka and similar services.

### Fixed

#### Java analyzer

- **Short-name collision**: local classes with names colliding with library classes (e.g. `Logger` POJO vs slf4j `Logger`) no longer absorb cross-file calls. Eliminated 2057+ bogus edges on Kafka.

#### Hook test infrastructure

- Fixed silent failures in `.githooks/test_hooks.sh` (stale PID from command-substitution subshell). Wired into CI as a `hook-tests` job.

#### Dataflow annotation preservation

- **`access_mode`/`dest_access_mode` preserved through 4 linkers**: `event_sourcing`, `ipc`, `websocket`, and `message_queue` linkers were overwriting the meta dict, stripping dataflow fields. Fix: pass metadata via `Edge.create` kwarg.

#### Agent state recovery

- **Delete vestigial `.agent/last_stop_check.json`**: removed stale file left after migration to guidance_log.
- **Split stop-hook state file**: split into `stop_hook_state.json` (hook-written) and `agent_notes.json` (agent-written via `scripts/agent-notes`).

#### IO boundaries

- **Go logging reclassified**: `fmt.Print*`, `log.*`, `log/slog.*` moved from `ipc_send` to `logging`. Eliminates 134 false-positive IPC chains on alertmanager. `os.Stdout`/`os.Stderr` remain `ipc_send`.

#### Go analyzer

- **Receiver-type guard for interface_dispatch**: calls on external/stdlib receivers no longer dispatch to local interface methods of the same name. Eliminated 13 spurious edges on alertmanager.
- **Cross-file struct method aggregation**: structural interface matcher now aggregates `struct_method_sets` per package directory. Methods in sibling files within the same package are no longer dropped.
- **Cross-package struct collision**: struct method sets keyed by short name caused merging across packages. Fix: iterate per-file. `dispatches_to` edges 3 → 19 on alertmanager.
- **Structural interface arity matching**: satisfaction check now verifies parameter and return counts, not just method names. Removes 463 false `dispatches_to` edges on alertmanager.
- **Cross-package interface dispatch resolution**: cross-package interface fields (e.g. `stage notify.Stage`) now strip package prefix before method lookup.
- **Route resolver receiver-method shadow**: handler `api.query` (lowercase receiver) couldn't match symbol `API.query` (uppercase type). Fix: prefer same-file candidates via `symbols_by_short_name` index.

#### Symbol resolution

- **Go promoted-method interface satisfaction**: structural interface matcher traverses embedding chains. Promoted methods included in satisfaction check.
- **Type hierarchy per-language gate**: `extends` edges in Go, C++, Rust, C# no longer emit `dispatches_to` (composition, not inheritance). Eliminated false edges in reverse slices.
- **Type hierarchy concrete→concrete fan-out**: same-named concrete types across packages no longer produce false `dispatches_to` edges. 70% of alertmanager's 459 edges were false positives.
- **`ListNameResolver` path-hint false positives**: path hints require segment-level suffix matching instead of substring.
- **`library_patterns` YAML never applied**: `scan_library_patterns` had no callers — wired into `annotate_dataflow`. Alertmanager `access_mode='write'` edges: 0 → 274.

#### Slice

- **Forward dataflow admits downstream reads**: read edges downstream of writers now admitted as one-hop terminals in forward slices, per ADR-0015 §6.
- **Reverse-slice filename collision**: reverse slices now write to `slice.<name>.reverse.json` to avoid overwriting forward slices.

#### Profile & sketch

- **Profile LOC always zero in behavior map**: `hypergumbo run` now populates per-language LOC in the profile. Previously LOC was only backfilled in the sketch path.
- **False positive `cargo test` in sketch**: ambiguous test framework patterns (e.g. `#[test]`) now scoped to their language's file extensions.

#### Bakeoff signals

- **`bakeoff-deep init` recency check**: warns before creating a new session when a recent one (< 7 days) matches the same pool and code hash.
- **`bakeoff-deep compare` metric ranking**: dynamically ranks metrics by mean absolute delta instead of using a hardcoded set.
- **`LOW_DATAFLOW_SLICE_RATIO` false alarm**: suppressed when `slice_access_mode_coverage ≥ 50%` (denominator growth was inflating the metric).
- **Tier slice byte-identical artifacts**: tier slices use explicit non-test entry instead of `--entry auto --exclude-tests`, which eliminated all entries in test-dominated repos.
- **`cross_language_io_pct` false WARN**: gated on FFI bridge edges; no longer fires on HTTP-connected polyglot repos.

#### CI debug

- **Null statuses on freshly-pushed PR head**: `ci-debug` crashed when `commits/{sha}/status` returned `"statuses": null`. Fix: treat null and missing the same way.
- **Job log fetch 404s on Codeberg**: `fetch_job_log()` now selects log path by Forgejo version (`/logs` vs `/attempt/1/logs`).

#### Hooks

- **Stop hook hash recording throttle**: 150-second pause between hash recordings prevents the circuit breaker from tripping during background sub-agent waits.

#### Other

- **`loop-toggle` accepts uppercase mode arguments**: case-insensitive dispatch via `${var,,}`.
- **Flaky auto-run tests**: stale cache state from prior sessions could short-circuit the auto-run check. Fix: autouse `isolate_hypergumbo_cache` fixture redirects `XDG_CACHE_HOME` per test.

### Documentation

- **ADR-0006 augmented with Return-Type Registry Pre-Pass**: adds source 5 ("return-type chaining via global registry") to §"Type Inference Sources" with rollout plan.
- **Stash safety rule for `.ci/affected-tests.txt`**: added to AGENTS.md and smart-test playbook. Reset the file before `git stash pop` to avoid merge conflicts.
- **Bakeoff iteration vs. new session clarification**: artifacts guide explains session/cohort/iteration nesting and the `cycle` vs `init` rule.
- **Dogfooding playbook IR class names corrected**: `IRNode`/`IREdge` → `Symbol`, `Edge`, `Span`, `AnalysisRun`.

## [2.5.1] - 2026-04-05

## [2.5.0] - 2026-04-04

### Added

#### Go qualified-type parameter tracking

- **Qualified type propagation**: Function parameters and struct fields with package-qualified types (e.g. `client *http.Client`) now carry full module hints through to unresolved edges and field chain access. IO boundary detection can now classify `http.Client.Do()` as `net_send` and chained patterns like `n.client.Do(req)` — previously blocked by `ambiguous_names` guard due to missing module context.
- **Interface dispatch narrowing**: `var n Notifier = &DiscordNotifier{}` now tracks the concrete type, eliminating spurious `dispatches_to` edges.

#### Taint-flow analysis (ADR-0017)

- **Structural propagation** (Phase 1): YAML-driven taint catalogs (crypto, key material, fs writes, network sends) for Python, Rust, TS, Go, Java. Call-graph BFS with sanitizer checking. `verify-claims` supports `taint_flow` constraints.
- **Intraprocedural dataflow** (Phase 2): Language-parameterized CFG builder (Rust `?`, Python `with`, Go `defer`). Reaching-def solver with worklist fixpoint. Def/use extractors for Python, Rust, TypeScript. DDG-backed propagation upgrades taint findings from `approximate` to `precise`. Budget-capped target selection (500 functions).
- **Interprocedural propagation** (Phases 3-5): Function summary inference and YAML-declared summaries (TS 12, Rust 11 built-in). Cross-language propagation through 12 linker edge types. Field-sensitivity: `x` tainted → `x.field`/`x[key]` tainted.

#### I/O boundary catalogs

- **Objective-C** (`objc.yaml`): 90+ Foundation/Cocoa primitives (filesystem, networking, Core Data, subprocess, IPC).
- **Scala** (`scala.yaml`): scala.io, cats-effect, ZIO, sttp/http4s/akka-http, fs2, Slick/Doobie/Quill. Inherits Java catalog.
- **Haskell** (`haskell.yaml`): Prelude, System.IO, Network.Socket, System.Process, Data.IORef, Control.Concurrent.
- **Swift** (`swift.yaml`): Foundation IO catalog (FileManager, URLSession, Process, NotificationCenter). 14 server-side primitives (AsyncHTTPClient, NIOSSL, distributed tracing). SwiftNIO channel/file I/O (`NonBlockingFileIO`, `Channel`, `ChannelHandlerContext`). 7 swift-log Logger level methods. Ambiguous names for generic identifiers (write, read, Data, URL).

#### FFI unresolved edges for IO tracing

- **Ruby FFI**: `attach_function` to external libraries emits `ruby:C_ffi:0-0:<name>:unresolved` edges, redirected to C catalog for IO tagging.
- **Python FFI**: `ctypes.CDLL(None)` and `ffi.dlopen(None)` emit `python:C_stdlib:0-0:<name>:unresolved` edges. Repo-local C symbols still produce resolved edges when available.

#### Dataflow access mode patterns

- **Rust** (`rust.yaml`): 44 method-name heuristics (write/read/delete). Previously all Rust call edges had no access_mode.
- **Go** (`go.yaml`): 30 regex patterns (15 write, 15 read) for mutating method calls.
- **Erlang**: Name-based heuristics (get_*/set_*, ETS/Mnesia ops, gen_server call/cast).

#### `io-boundaries` CLI

- Enriched text output: per-primitive counts, call-site locations, entry-point traces, high-risk highlighting.
- New flags: `--by-file`, `--boundary TYPE`, `--primitive NAME`, `--exclude-tests`.
- Enriched JSON: `chains`, `primitive_counts`, `has_high_risk` (backward-compatible).

#### Language analyzers

- **Swift**: Computed property/subscript extraction. Vapor/Hummingbird route extraction (kind="route").
- **Objective-C**: Cocoa/UIKit lifecycle patterns (`cocoa.yaml`). Method `parent_base_classes` propagation.
- **Scala**: Play Framework routes parser. IOApp/ZIOAppDefault/Scalatra entrypoint detection.
- **Haskell**: Typeclass instance `implements` edges. Dataflow access_mode patterns.
- **Erlang**: `gen_server:call/cast` dispatch linking.
- **Go**: Cobra `AddCommand()` command tree detection.

#### Framework & entrypoint detection

- Hummingbird added to Swift framework list.
- SwiftUI App, UIApplicationDelegate/NSApplicationDelegate, UIViewController/NSViewController, ParsableCommand (Swift Argument Parser), and XCTestCase entrypoint patterns (`swiftui.yaml`).
- Hummingbird route/middleware/application patterns (`hummingbird.yaml`).
- Middleware concept (59+ YAML patterns) now mapped to `middleware_handler` entrypoints.
- Haskell `main :: IO ()` and Erlang `main/0`/`start/0` entrypoints.

#### Tier classification

- Swift `.build/` → tier 4. DocC `.docc/` → tier 2 (was tier 1; fixes 33% inflation in TCA).

#### Rust def/use extractor enhancements

- Borrow alias tracking: `let y = &mut x` records `x` as a use of `y`.
- `ref`/`ref mut` patterns in match arms now bind variables correctly.
- Dereference assignments (`*ptr = val`) generate defines for `ptr`.

#### Transcript sync and local model pipeline (ADR-0018)

- **Vendor-agnostic transcript sync**: Background watcher mirrors session transcripts to `.agent/.current_session_transcript.jsonl` (~83% noise filtered). Supports Claude Code, Codex CLI, Gemini CLI, Cursor.
- **LLM-driven playbook injection**: Two-model sparse-selection pipeline rates playbook relevance and injects high-scoring ones into conversation context. Compaction-aware dedup with token-distance window. 14 playbooks extracted from AGENTS.md.
- **G-Vendi finetuning pipeline** (`scripts/finetune-transcript-model`): Diversity-guided data selection (arXiv:2505.20161) for local Qwen2.5-0.5B-Instruct model. Parse-outcome sidecar log for tracking failures.

#### Autonomous mode management

- **Session-start hook**: Prompts for BROAD/DEEP/OFF mode selection when autonomous mode is OFF or has a stale PID. Vendor-agnostic with thin adapters per AI tool.
- **Session-end hook**: Disables autonomous mode (`loop-toggle off`) when the user ends their session. Shared logic in `_shared/session_end_logic.sh`.
- **Circuit breaker reset**: `loop-toggle` now deduplicates the last hash in the stop-hook hash file when activating a mode, preventing stale state from auto-approving stops.

#### CI resilience

- **Stale-pending detection in auto-pr**: `poll_ci()` detects when all CI jobs remain pending after 5 minutes (exit code 3). Auto-pr closes the PR, waits with exponential backoff (2/4/8/16 min), and repushes. Up to 4 retries.
- **Stale-pending detection in tracker sync**: Same mitigation applied to `_poll_ci`/`do_sync` — 90-second timeout, close/wait/repush with up to 2 retries.
- **Tracker sync PR verification**: Stop hook's stale-PR audit calls `verify-tracker-pr` to check safety before recommending close.

#### Reverse slice seed selection

- **Library export boost** (1.4×): `library_export`-tagged symbols in the entrypoints section are boosted in rslice seed scoring. Ensures reverse slices answer "who calls this library's public API?".
- **Architectural concept boost** (1.3×): Middleware, controller, application, and model symbols boosted over pure hub nodes (OutputBuffer.append, Iterator.next).

#### I/O boundary catalog additions

- **C**: `fclose`, `fflush`, `fseek`, `rewind`, `ungetc`, `ftell` (stdio lifecycle). `tmpfile`, `tmpnam`, `mkstemp`, `mkdtemp`, `mkostemp`, `mkstemps` (temp files).
- **Go**: `http.Transport.RoundTrip` (net_send). `golang.org/x/sys/execabs.Command` (subprocess). `testing.T.TempDir`/`testing.B.TempDir` (fs_write). `log`/`log/slog` families (ipc_send). `crypto/tls` Dial/Client and `net/smtp` NewClient/Dial/SendMail (net_send). Removes 6 false positives (`bytes.Buffer.WriteString`, `strings.Builder.WriteString`, `kingpin.Command()`).

#### Other

- `sketch --require-section`: force specific sections into output regardless of token budget.

### Fixed

#### FFI IO boundary tracing

- All 6 FFI linkers (cgo, JNI, PyFFI, N-API, Lua FFI, Ruby FFI) now annotate bridge edges with `access_mode=write, dest_access_mode=read`. Validated: chai2010/cgo 0→38 annotated edges.
- `cgo_bridge` and `ffi_bridge` added to IO boundary tag and trace sets. IO chains now cross Go→C and Python→Rust boundaries (go-sqlite3: 116 edges, polars: 5,617 edges previously had zero IO metadata).
- FFI catalog redirect: `go:C:` pseudo-namespace from cgo redirected to C catalog. Validated: chai2010/cgo 0→7 IO edges.

#### Dataflow slice quality

- **Position-aware access_mode**: Tree-sitter child field names distinguish LHS (write) from RHS (read) in assignments. Python AST reclassifies call edges on assignment lines as "read". `returns` YAML section now loaded (was silently dropped). Net effect: dataflow slices are tighter than structural slices — forward follows write/mutate, reverse follows read.

#### Java annotation and route fixes

- JAX-RS `@Path(value="/foo")` kwargs extraction (was only checking positional args). Same fix for Micronaut. Generic return type extraction (`Response<User>` → `Response`) for subresource locator detection.
- Empty route paths normalized to `"/"` in stable IDs and materialized symbols.
- `in`, `out`, `err` added to Java `ambiguous_names` (20 false positives in keycloak from JPA `CriteriaBuilder.in()`).

#### I/O boundary detection

- **Ambiguous name filtering for 10 catalogs**: Go, Rust, Python, Java, C, JavaScript, Erlang, Haskell, Objective-C. Measured: polars net_send 285→89 (69% reduction). JavaScript `remove`/`rename` added (8 false `fs_write` chains eliminated in keycloak).
- Case-insensitive module matching. ObjC catalog key bridging. Scala fs2/akka ops reclassified from `net_recv` to `fs_read`/`fs_write`. Haskell `external` sentinel for short-name fallback.

#### Symbol resolution

- ObjC selectors include colons (`removeItemAtPath:error:`). Callee extraction handles colon-containing names.
- ObjC `protocol` symbols indexed for `implements` edges in inheritance linker.
- Short-name confidence penalties (single-letter 0.15×, two-letter 0.50×) for Scala and Haskell.
- Scala: 30+ collection/FP names added to `ambiguous_names` blocklist.

#### Swift

- Methods registered by qualified name only (`Type.method`), preventing false call edges from same-name methods.
- ERROR node recovery for declarations broken by preprocessor directives or `_$` identifiers.
- Receiver type tracking from property declarations. Navigation call target walks to method, not receiver.

#### Haskell & Erlang

- Where-clause/let bindings no longer extracted as top-level symbols (fixes 24-31% orphan rate).
- Erlang function clauses with same name/arity coalesced (fixes 47-64% orphan rate).

#### Python

- Unresolved method calls emit `unresolved_variable_method_call` edges (0.40 confidence) instead of being dropped.

#### C dataflow

- `returns` section added to C dataflow YAML (was missing — Go, Java, C++, Rust, Python, TypeScript all had it). Return statement edges now get `access_mode="read"`.

#### auto-pr & tracker sync

- **Gate timing race**: `PR_PENDING` gate now created before push (was after), closing a window where tracker sync could advance dev mid-flight. Added re-check before push and proactive fetch+rebase after CI poll.
- **Variable name bug**: `$PUSH_REMOTE` (undefined uppercase) → `$push_remote`; hardcoded `"dev"` → `$BASE_BRANCH` in hung-run retry.
- **Tracker `pending_sync_lines` failover**: Now checks `.git/CI_FAILOVER_ACTIVE` and prefers `selfh/dev` as diff base. Previously all ops synced via selfh showed as "pending" relative to stale `origin/dev` (e.g., 435 lines when true delta was near zero).

#### CI & release scripts

- **CI rootdir pinning**: Added `--rootdir=.` to CI pytest invocations. When all manifest tests belong to one package, pytest selected the package subdirectory as rootdir, breaking repo-root-relative paths (0 items collected).
- **ci-debug SIGPIPE**: `_find_job_from_log_probe` used `curl | head -1` under `set -o pipefail`, sending SIGPIPE to curl (exit 141). Now uses `curl -r 0-1023` (HTTP range request) instead of piping.
- **ci-debug Forgejo API fallback**: `/actions/runs` endpoint doesn't exist on Forgejo 11.x. Falls back to `/actions/tasks` to discover run numbers, then probes job logs. Transparent to Codeberg (tries `/runs` first).
- **ci-debug ops-exclusion failover**: Fetches `selfh/dev` during failover so ops-exclusion diff matches CI's base SHA.
- **Empty manifest for docs+CI-only PRs**: Generates empty targeted manifest when no Python source files changed.
- **Release: smart-test version handling**: Version-only `__init__.py` diffs now generate targeted manifests (one test per package) instead of falling back to full-suite.
- **Release: branch creation order**: `prepare-release` creates feature branch before committing (was after).
- **Release: tracker flush**: Flushes pending tracker ops before clean-tree check.
- **`requests` upgraded to 2.33.0** for CVE-2026-25645.

#### Hooks

- **Stale-PR audit failover**: Now respects `CI_FAILOVER_ACTIVE`, querying selfh instead of origin.
- **Circuit breaker**: Fixed TOCTOU race (two `tail` reads) and off-by-one (current stop counted toward threshold). Mechanically runs `loop-toggle off` on trip.
- **Pre-push failover verification**: Blocks pushes to origin during failover.

#### Bakeoff threshold tuning

- `io_tag_rate`: Log-linear scaling from 500 nodes (was 10K), `warn_min` 0.1%. `dataflow_slice_ratio`: Skipped when `access_mode_coverage < 30%`. `limit_hit_frequency`: Log-linear boost for 35K+ node repos.
- `tier1_pct`: 100% for single-language library repos. `cross_language_io_pct`: Per-chain source vs catalog language (FFI repos now detected correctly). Polyglot threshold: <5% secondary language ignored.

#### Transcript pipeline (ADR-0018)

- Session state now cleared on session start with session-token self-healing. Poll race condition fixed (state marker written after hook succeeds). Goal injection removed (wasted tokens, risked bias).
- Rating parser: greedy fallback regex removed. Hook wiring gaps fixed for Cursor and Codex CLI. Transcript window reduced from 16K to 8K tokens.

### Changed

- **Bakeoff script rename**: `bakeoff` → `bakeoff-broad`, `bakeoff-features` → `bakeoff-deep`, `bakeoff-reflect` → `bakeoff-broad-reflect`, `bakeoff-features-reflect` → `bakeoff-deep-reflect`. All references updated across AGENTS.md, ADRs, hooks, and scripts.
- **Cooldown prompt restructure**: Process Retrospective promoted to Section 1. Gates discouraging analysis/tooling work during CI waits removed.
- **State file fallbacks removed**: `last_stop_check.json` uses primary location only (`~/hypergumbo_lab_notebook/guidance_log/`). Legacy paths no longer checked.

### Documentation

- **ADR-0017** (Taint-Zone Dataflow Analysis): Proposed and accepted. Python-first extractor ordering.
- **Governance docs**: Autonomous mode management, circuit breaker, and ADR index (`docs/adr/README.md`).
- **Deprecated invariant ledger removed**: Superseded by structured tracker (ADR-0013). References updated.
- **Agent playbooks**: Changelog audit playbook, playbook creation guide, bakeoff artifact guide added.
- **Spec updates**: ADR-0017 taint_flow constraint in §3 verify-claims. Dataflow non-goal narrowed in §2. ADR-0014/0015 synced with implementation state.

## [2.4.0] - 2026-03-21

### Added

#### I/O boundary analysis (ADR-0016)

- **`hypergumbo io-boundaries`**: Identifies call edges reaching I/O primitives (filesystem, network, subprocess, environment) and groups by boundary type. YAML-based catalogs for 10 languages (Python, Rust, JS/TS, Go, C/C++, Java + Kotlin/Scala/Groovy via alias). 60+ framework entries across Netty, Tokio, Express, Flask, and others. Module-qualified matching prevents false positives (e.g., `crypto/rand.Read` no longer matches `net.Conn.Read`).
- **Entry-point reverse tracing**: IO boundary map traces backward from each IO edge through the call graph to find which entrypoints reach each IO call. Follows FFI bridge edges (JNI, NAPI, PyFFI, WASM, gRPC) across language boundaries.
- **`hypergumbo verify-claims`**: Verifies security claims (`must_not_exist`, `max_chains`) against the IO boundary map. YAML input, `--json` output; exit code 1 on violations.

#### Cross-language linkers

- **React Router v6.4+ loader/action linking**, **Electron contextBridge exposure**, **React.lazy() route detection**
- **Yjs sub-document accessors**, **BlockSuite document model linker** (CRDT edges)
- **Crypto-flow linker**: Traces encryption/decryption boundaries across WebCrypto and Rust crypto
- **Message dispatch linker**: Typed wire protocol matching (JS/TS discriminated unions, Rust serde variants)
- **gRPC CSI-style linking**, **Dynamic WASM loading**, **Annotation convention** (`@hg:route`, `@hg:dispatches`)

#### Dataflow (ADR-0015)

- **Expanded dataflow patterns**: Go, Python, Rust, Java, C++ now have 8-12 patterns each (range loops, returns, yields, context managers, match arms). Python ast-module analyzer also expanded.

#### Language analyzers

- **Unresolved-external call edges**: All 30+ analyzers with call resolution now emit `unresolved_external_call` edges for stdlib/third-party calls via shared `make_unresolved_edge()` utility. Previously most analyzers silently discarded these, breaking IO boundary detection for C/Java repos.
- **Go interface dispatch**: Ambiguous method calls resolve to interface method candidates instead of remaining unresolved.
- **C designated initializer function pointers**: `.callback = my_handler` patterns create call edges.
- **Web Audio API framework patterns**

#### Symbol identity (ADR-0014)

- **stable_id**: Hash-based content-addressable identity for C, C++, Ruby, Bash, Perl, PowerShell, Lua, Objective-C, SQL. **shape_id**: Structural fingerprint for Java, Go, JS/TS, Kotlin, PHP and 8 additional analyzers.

#### Analysis core

- **Edge-type-weighted centrality**: Per-type weights for 19 edge types (calls=1.0, imports=0.3, structural=0.1)
- **Runtime memory pressure guard**: Monitors RSS, skips analyzers before OOM
- **Dataflow annotation line index**: ~47% faster Java analysis

### Changed

- **Weighted import inclusion in ranking**: Import edges now included at reduced weight (0.3) instead of excluded entirely. Widely-imported core types rise in rankings while call edges still dominate.
- **Tier classification**: Vendored directories (`third-party/`, `thirdparty/`, `external/`, `deps/`) → tier 3. Workspace package non-test files → tier 1 (was tier 2; fixes deno 3.5% → 89% tier 1).
- **Entrypoint ranking**: Library exports with high in-degree receive confidence boost (+0.35 cap). `microbench/` directories demoted as utility code. C/C++ symbols in `include/` detected as library exports.

### Fixed

- **IO boundary false positives**: Module-qualified matching checks edge module context against catalog entries
- **PyO3 linker**: Matches `#[pyo3(...)]` crate-name annotations; strips `Py` prefix for Python-style name matching (`PyTokenizer::encode` → `Tokenizer.encode`)
- **Dataflow call-edge annotations**: Removed incorrect `calls` section from all 19 dataflow pattern files (was causing forward slices to skip call chains)
- **Test-edge filter**: Phantom source symbol import edges no longer leak through to inflate centrality
- **`rank_files()` consistency**: Now uses same centrality parameters as `rank_symbols()`
- **Erlang local call resolution**: Intra-module calls without explicit module qualification now resolved

### Performance

- **Java symbol import resolution**: O(n*m) → indexed O(1) lookup, ~10x faster on large repos
- **Python global symbol resolution**: O(n) → (path, name) index for O(1) lookup

## [2.3.0] - 2026-03-16

### Added

- **Dataflow access modes (ADR-0015)**: Edges carry optional `access_mode` (`read`/`write`/`mutate`/`delete`), `dest_access_mode`, and `channel` metadata. YAML-driven annotation for 9 languages plus 65 tree-sitter analyzers. `slice --dataflow` follows write→read dependencies.
- **Yjs/CRDT linker**: `crdt_publishes` edges between Yjs writers and observers, plus awareness API.
- **Annotation convention linker**: `@hg:publishes`/`@hg:subscribes` comment annotations create cross-language pub/sub edges.
- **Tauri IPC event linker**: `ipc_event` edges from Rust `window.emit()` to TS `listen()`/`once()`.
- **React Router v6.4+**: `createBrowserRouter` object-based route configs with nested children, `loader_ref`, `action_ref`, and `lazy_import` metadata.
- **Shared file index**: Single `os.walk()` replaces ~80 redundant `rglob()` calls per run (~75% of uncached runtime eliminated).
- **Embedding model cache**: Singleton avoids 2 redundant model loads per run (~9% faster).
- **smart-test ETA**: Estimates wall-clock duration from test timing history before the run starts.
- **Test timing leaderboard**: `scripts/test-leaderboard` tracks per-test durations with rolling windows.

### Fixed

- **`slice --dataflow` reverse mode**: Correctly follows read edges instead of write edges.
- **Solidity ABI linker**: Qualified function names now also indexed by unqualified name.
- **Entrypoint diversity cap**: No single `EntrypointKind` can take more than 40% of slots.

## [2.2.1] - 2026-03-15

### Added

#### Language analyzers

- **Jupyter** (`.ipynb`): Extracts Python symbols and call edges from notebook code cells. Strips IPython magics/shell commands, tracks cross-cell line offsets.
- **Blade** (`.blade.php`), **Gnuplot** (`.gnuplot`, `.gp`, `.plt`), **Handlebars** (`.hbs`), **Just** (`justfile`), **Mermaid** (`.mmd`), **QML** (`.qml`): New regex-based analyzers for templates, build files, diagrams, and Qt components.

### Fixed

- **`slice --files` crash** when `--max-hops` not passed (`int < None` TypeError). Broken since 2.2.0 — caused `smart-test` to silently fall back to full test suite on every run.
- **`dev-install`** now calls `install-hooks` automatically (was a separate manual step).

## [2.2.0] - 2026-03-12

### Added

#### Cross-language linkers

- **Solidity ABI bridge**: `abi_call` edges between TS/JS contract calls (ethers.js, viem) and Solidity function definitions.
- **Tauri IPC**: `ipc_calls` edges between TS/JS `invoke()` calls and Rust `#[tauri::command]` functions. Handles rename overrides, tauri-specta bindings, and plugin patterns.
- **wasm_bindgen**: `wasm_bridge` edges between JS/TS wasm-pack imports and Rust `#[wasm_bindgen]` exports. Handles `js_name` renames and aliased imports.
- **Electron IPC expansion**: Detects `sendSync`, `handleOnce`, `webContents.send` (main-to-renderer), and `ipcRenderer.on`/`once` (renderer-side).
- **React component**: `renders_component` edges from JSX usage (`<Button />`) to component definitions.
- **Decorator dispatch**: `dispatches_to` edges from registry-based dispatch sites to registered handlers, enabling forward slices through plugin patterns.
- **Middleware chain**: `middleware_chain` edges between consecutive middleware symbols. Works with all 58 framework patterns that tag `concept: middleware`.

#### gRPC

- **Proto RPC route detection**: Proto RPC methods produce `kind="route"` symbols using HTTP/2 wire paths, visible in `routes.txt`.
- **Proto-to-Go implementation linkage**: Go methods embedding `UnimplementedXxxServer` are linked to proto RPC routes via `implements_rpc` edges. Also supports ttrpc `RegisterXxxService` patterns.
- **Server-to-service bridge**: `dispatches_to` edges connect server/servicer symbols to proto service definitions. Forward slices now traverse: stub → server → service → route → handler.

#### Route detection

- **React Router JSX**: `<Route path="..." element={<X />} />` produces route symbols with metadata.
- **Go**: Anonymous closure handlers. String concatenation paths (`baseUrl + "/users"`). Variable-based router group prefixes (Gin/Echo/Fiber). Go 1.22+ `http.ServeMux` combined method-path patterns.
- **Python**: Constant propagation for Django `path()`/Flask `add_url_rule()` with string concatenation and cross-file constant references. FastAPI `APIRouter` prefix composition. Flask-RESTful `add_resource()`.
- **Rails**: Inline `on: :member`/`on: :collection` routes. `only:`/`except:` action filters for `resources`.
- **Stapler**: Convention-based `doXxx` → POST, `getXxx` → GET for Jenkins handlers.

#### Language analyzers

- **Rust**: `implements` edges, turbofish/fully-qualified call resolution, generic trait method blocklist, `#[cfg(test)]` module inheritance, unresolved trait impl edges, `Self::method()` resolution, async spawn detection, macro body call detection, module-qualified call resolution.
- **Solidity**: Call graph with inheritance, override, and emit edges. Visibility modifiers. `using Library for Type` resolution.
- **Elixir**: `@behaviour` directive detection, WebSock callbacks, guard clause function extraction, pipe operator call edges, stdlib function exclusion.
- **Go**: Structural interface matching (no explicit assertions needed), interface method symbols, chained field access resolution via `class_field_types` registry, constructor return type inference (`NewXxx()` → `*Xxx`).
- **TypeScript**: Type reference edges (`type_ref`) from type aliases and interfaces. Abstract class support.
- **Java**: Inherited method/field resolution via extends chain. Inferred concrete return type for `Object`-returning methods. Annotation positional argument extraction (constants, concatenation).
- **C++/C#**: Chained field type resolution (`this->field->method()`) via `class_field_types` registry.
- **Circom**: New tree-sitter analyzer for `.circom` zero-knowledge circuits.
- **Formal methods**: Reference edges in Agda and Lean. Library export detection for Lean, Agda, and Wolfram.
- **Ansible**: Include/import edges resolve to file-level node IDs via basename and role name lookup.

#### Entrypoints and build targets

- **Build target linker**: Connects manifest-declared build targets to entry functions across 15 ecosystems (Cargo, npm, pyproject.toml, Maven, Gradle, C#, Dart, Swift, Haskell, Elixir, Ruby, Scala, OCaml, Zig, Nim).
- **package.json `exports`**: Subpath exports produce `export_entry` symbols and `defines_target` edges.
- **React SPA bootstrap**: `createRoot()`, `ReactDOM.render()`, etc. produce `SPA_BOOTSTRAP` entrypoints.
- **Electron main process**: `app.whenReady()` and `app.on('ready')` produce `ELECTRON_MAIN` entrypoints.
- **Top-level call attribution**: JS/TS, Bash, PHP, Perl, PowerShell now attribute module-level calls to a `<module:filename>` symbol.
- **CDI scope-annotated DI binding**: Java classes with `@ApplicationScoped` etc. that implement an interface produce explicit DI binding edges (0.85 confidence).

#### Framework patterns

- **MCP**: 8 TypeScript + 10 Python patterns for tool/resource/prompt registration.
- **Solid.js**: 12 patterns (reactive primitives, stores, context, lifecycle, bootstrap).
- **Lit**: `@customElement`, `@property`/`@state`, `@query`/`@queryAll`/`@queryAsync`, lifecycle hooks.
- **NestJS/TypeGraphQL**: `@Resolver` + `@Query`/`@Mutation`/`@Subscription`/`@ResolveField`. `@Module` providers/controllers.
- **Jakarta CDI `@Produces`**: Producer methods for interface-to-implementation resolution.

#### CLI and output

- **`--max-file-bytes`**: Skips oversized files. Recorded in `limits.truncated_files[]`.
- **`--locale`**: Detects translated doc directories (GitLab/FastAPI conventions). Excludes translations by default.
- **`--group-by-module` (slice)**: Groups inline slice nodes by file path with cross-file edge summary.
- **Sketch harmonic budget**: `--with-source` uses harmonic weighting for proportionally deeper top-ranked files.
- **Parallel execution**: Analyzers run concurrently; same-priority linkers run in parallel.
- **Adaptive slice hop limit**: `--max-hops` default scales with graph size (10 for small graphs, 3 for large).

### Fixed

#### Slicing and graph traversal

- **Forward slice traverses `dispatches_to`**: Slices follow interface methods to concrete implementations instead of dead-ending.
- **Reverse slice ignores `contains`**: No longer follows `contains` edges up to parent classes, eliminating false positives.
- **Event-driven traversal**: `event_subscribes` edges enable forward slices through publisher → subscriber → handler chains.
- **Hub pruning exempts dispatch edges**: `dispatches_to` edges always followed even when `calls` edges are hub-pruned.
- **Pass-through node filtering**: Synthetic IPC event nodes traversed during BFS but excluded from slice output.
- **Linker pipeline accumulation**: Earlier linkers' output now visible to later linkers, unblocking `dispatches_to` creation from linker-produced inheritance edges.
- **Slice `node_tiers`**: Supply chain tier propagated into slice output for tier-based filtering.

#### Cross-language IPC/WASM

- **Synthetic source nodes**: Tauri IPC and wasm_bindgen linkers create Symbol nodes for edge sources, fixing reverse slice traversal through bridges.
- **Tauri specta wrappers**: Both standalone function exports and object-method wrappers (`export const commands = { ... }`) create `caller_invokes` edges from import sites.
- **Electron contextBridge**: `contextBridge.exposeInMainWorld()` preload patterns resolved, creating `bridge_invokes` edges from renderer calls through to main process handlers.

#### Route handler linking

- **Symbol ID resolution**: Routes with full symbol ID `handler_ref` resolve directly instead of failing name-based lookup.
- **JSX component linking**: `<Route element={<Users />} />` links to `class`/`module_file` symbols. Tries React naming suffixes on mismatch.
- **Route deduplication**: Concepts deduplicated across matching phases. Dedup key scoped to (method, path, file) — different files preserved.
- **Go-swagger handler wiring**: Resolves to implementation methods instead of constructors.
- **JAX-RS `@Path` combination**: Class + method `@Path` composed (e.g., `/users/{id}`).
- **Phoenix LiveView**: LIVE routes resolve to LiveView module by name suffix.
- **False positive suppression**: NestJS `app.get(Service)` DI lookups, Go single-arg `.Get()` on caches/headers, and ambiguous SPA bootstrap names (Solid/Svelte/Vue prioritized over React).

#### Ranking and centrality

- **Confidence-based edge filtering**: Rankings exclude edges below 0.5 confidence. Ambiguous resolution scales as `0.70/sqrt(N)`. `dispatches_to` scales as `0.85/sqrt(N)`.
- **Cross-file degree weighting**: Within-file edges contribute 0.3× to in-degree. Per-file cap of 5 edges per target.
- **Dampening**: Utility/helper files (×0.1), FP primitives (`map`/`filter`/`reduce`/etc.), assertion/panic/exit builtins, leaf UI components (`Button`/`Icon`/`Modal`/etc.), pure sinks (out_degree=0, relaxed to 20 LOC), and sibling implementations (6+ same-name methods: top 3 keep full weight, rest ×0.15).
- **Entrypoint selection**: `--entry auto` boosts `MAIN_FUNCTION`/`CLI_MAIN` 2× over route handlers. Connectivity boost skipped for test entrypoints. Telemetry/logging exports excluded from boost. Adaptive seed budget (max_symbols/3) reduces disconnected singletons.

#### Symbol resolution

- **Test-path preference**: Non-test callers prefer production candidates in suffix matching.
- **Method blocklists**: JS/TS (60+ built-ins), Rust (logging + `output`/`status`/`spawn`), C++ (35 STL methods).
- **C++ class qualification**: Inline methods get qualified names (`Parser::Initialize`), with key-based `path_hint` matching.
- **Go local variable exclusion**: Scoped variables tracked and excluded from function reference matching.
- **Java nested class guard**: `new Properties()` no longer resolves to `Log4jConfiguration.Properties` from other files.
- **Elixir import-gated resolution**: Cross-module bare calls require explicit `import` directive.
- **Binary `.ts` skip**: MPEG Transport Stream files (null bytes in first 8KB) skipped.

#### Classification and output

- **Tiered view boundary exclusion**: Compact views exclude external_symbol/tier=3 nodes.
- **Test/utility classification**: `fv/`, `harnesses/` as test dirs; `build.rs` as utility; `bench/`/`benches/` excluded from production slices. `dev/`/`utils/` only match at project root, not inside source roots.
- **Codegen classification**: `.serde.rs`, `.pb.go`, `_pb2.py` as derived (tier 4).
- **Path normalization**: All symbol paths normalized to relative, fixing tier misclassification across 8 languages.
- **TOML symbol IDs**: Location-based format instead of sha256 hashes.
- **JSON reproducibility**: Sorted keys in all JSON output.
- **ASM register filtering**: CPU register names no longer create false external call edges.
- **Annotation-aware test exclusion**: `is_test_node()` checks `#[cfg(test)]`, `@Test`, `[Fact]` annotations, not just file paths.
- **Lean import resolution**: Intra-repo imports resolve to file node IDs instead of dangling module IDs.

### Changed

- Migrated all `Edge()` constructor calls to `Edge.create()` for consistent edge_key generation.

## [2.1.0] - 2026-03-01

### Added

#### Linkers

- **DI resolution linker**: Creates `di_resolves` edges from interface methods to DI-bound implementations. Supports Guice, Spring `@Bean`, ASP.NET Core DI, NestJS/Angular, InversifyJS, Python injector, Kotlin Koin, and Java SPI with heuristic fallbacks. Edges are followed by forward BFS — correct for DI-heavy codebases.
- **HTTP linker: Ruby, Java, AngularJS, jQuery clients**: Detects HTTP client calls in Ruby (RestClient, HTTParty, Faraday, Net::HTTP), Java (RestTemplate, Retrofit), AngularJS `$http`, and jQuery `$.ajax`/`$.get`/`$.post`. Creates cross-language `http_calls` edges to server route handlers.
- **JS/TS module resolution**: Resolves imports via relative paths (extension/index probing), `tsconfig`/`jsconfig`/`vite.config` path aliases, and monorepo tsconfig discovery.
- **Vue linkers**: Template-method linker connects event handlers to `<script>` symbols; component linker resolves import paths to `.vue` files.
- **FFI (5 languages)**: Cross-language call linking to C/C++ from Python (ctypes/cffi/PyO3), Ruby (FFI gem, C extensions), Go (Cgo), Node.js (N-API), and Lua (LuaJIT ffi).
- **ORM query, containment, Rails view template linkers**: Django/SQLAlchemy call-to-model linking; `contains` edges across 15 languages; convention-based controller-to-view linking (ERB, Haml, Slim, Jbuilder).

#### Frameworks

- **JAX-RS subresource locator path chaining**: Propagates `@Path` prefixes through locator chains with cycle detection.
- **Stapler (Jenkins)**: `@WebMethod`, `@RequirePOST`, `doXxx()`/`getXxx()` conventions. Auto-detected from `org.kohsuke.stapler`.
- **Google Guice + Jakarta CDI**: Guice DI annotations, `AbstractModule`, EventBus `@Subscribe`. Jakarta CDI scoping, `@Produces`, `@Interceptor`, `@Alternative`.
- **Rails**: Lifecycle/controller callbacks, Wisper pub/sub, scheduled tasks/Rack middleware entrypoints, namespace-aware route extraction.
- **Django & Flask**: Template tags/filters, signal receivers, Jinja2/Blinker/Flask-RESTful patterns.
- **Kafka Connect, XORM, FastAPI named routers, Express Controller.route()**: Streaming connector entrypoints, Go ORM detection, named `APIRouter` matching, config-object route registration.
- **Framework detection for 16 languages** (Haskell, Clojure, R, Lua, C++, Erlang, F#, Kotlin, C#, Dart, Julia, OCaml, Nim, Zig, D, Groovy). **Test framework patterns for 16 languages** (Elixir, Scala, Dart, Clojure, Haskell, Erlang, F#, Ruby, Julia, OCaml, Lua, R, Nim, Zig, D, Groovy). Main function detection for 7 more (D, Nim, Zig, V, Odin, Gleam, Haxe).
- **Test/utility file classification**: Test dirs as tier 2 with 90% penalty; `t/`, `test-*.c`, root-only `spec/` patterns. `dev/`, `contrib/`, `hack/`, `devel*` as utility. Removed `public/` from DEFAULT_EXCLUDES.

#### Analyzers

- **Clojure UsageContext**: Enables YAML-driven Ring/Compojure route detection.
- **JS/TS callback + middleware edges**: Function-as-argument `references` edges, Express `middleware_chain` edges, object literal and Ruby hash literal function references.
- **Assembly language**: Tree-sitter analyzer for `.s`/`.asm`/`.S` with cross-file call resolution.

#### Analysis core — Centrality & ranking

- **Bidirectional centrality**: `in_degree * (1 + ln(1 + out_degree))` rewards connectors over sinks. Hub in-degree saturation above 100.
- **Four dampening mechanisms**: Trivial sinks (≤1 out, ≤5 LOC), common method names (10+ symbols), utility symbols (Logger, `*Exception`, etc.), and pure sinks — all get 70–90% reduction in both `rank_symbols()` and `symbols` output.
- **Edge confidence filtering**: Edges <0.5 confidence excluded from centrality and degree computation. Import edges excluded by default. Documentation kinds and migration paths excluded/de-weighted.

#### Analysis core — Slices

- **Hub pruning depth-1 exemption**: Fixes "main → run()" patterns where orchestrators were hub-pruned.
- **`--exclude-imports` flag**: Call-graph-only slices (up to 64% noise reduction). **`--hub-threshold N`** (default 50). **Node depth tracking** in `SliceResult.node_depths`. Forward slices skip structural edges; reverse slices downweight test callers; class/interface entries auto-expand.

#### Analysis core — Entrypoints

- **Scaled cap** (base 50, max 500) with confidence threshold (0.10) and count cap (50).
- **library_export demotion**: 90% penalty when semantic entrypoints exist. Language dominance ranking for polyglot repos.
- **New detectors**: C `cmd_*` functions, Java/Kotlin/Rust library exports, C forward declaration dedup.
- **Tier classification**: Fuzz/benchmark dirs as tier 2; generated route symbols promoted to tier 2.

#### Analysis core — Call resolution

- **Go**: Module path resolution via `go.mod`, chained-call ambiguity guard, stdlib method guard (50+ methods), route handler unwrapping, route path validation, var alias extraction, struct embedding + interface assertion detection, Chi `Del()` and Go-swagger route detection.
- **Rust**: Suffix index splits on `::`, scoped calls prefer full qualified names, span-based enclosing function disambiguation.
- **C/C++**: Function pointer callback edges, dispatch table `dispatches_to`/`uses_dispatch_table` edges, declaration/definition deduplication with edge remapping.
- **Cross-language**: Unified suffix index for all separators (`.`, `::`, `#`, `\`, `:`) across 10+ languages. Ambiguous method scaling (`1/sqrt(N)`); ListNameResolver returns unresolved at threshold.

#### Analysis core — Other

- **Docstring extraction** (103/105 analyzers): First-line doc summaries in `Symbol.docstring`.
- **Typed stable_id (ADR-0014 Phase 3)**: Per-language signature normalization and typed hashing for 12 analyzers.
- **Decorator/annotation edges** (Python, TS, Java, C#, Rust), **return type tracking** (6 languages), **Go route mount detection**, **inheritance linker struct support**. Edge deduplication fixed for `None`-keyed edges.

#### Sketch, Supply chain, CLI

- **Sketch**: Exclude 9 lock files from config section. **Supply chain**: Maven multi-module workspace detection.
- **CLI**: Secret scanning via gitleaks, extras/cache management subcommands, redesigned bakeoff tooling (numeric scores, trajectory, orphan recovery, idea ingestion, artifact compression, domain-scored seed selection).

#### Documentation & Testing

- Scoped smart-test coverage, per-package checks, CI auto-retry, `ci-debug logs`.

### Changed

#### Language analyzers

- **Elixir/OTP**: GenServer dispatch, 11 behaviour callbacks, `live` routes, multi-clause edges, cross-file resolution.
- **C/C++**: Enclosing-function fix for duplicate names, definition-only struct/enum extraction. C++ adds template calls, pointer/reference returns, stack construction.
- **Go**: Function-scoped type tracking, unified ambiguity guard (all selector types), unexported method guard, builtin filter, receiver disambiguation, self-call resolution, route linking (Gin/Echo/Fiber/Chi/Gorilla), Group prefix composition, HTTP client detection, `lines_of_code`.
- **Ruby**: Class methods, `.new`→`#initialize`, namespaced receivers, job enqueue/callback/delegate/association edges, ambiguity guard, ListNameResolver.
- **Rust**: ListNameResolver with ambiguity threshold; 3+ candidates → no edge. `lines_of_code` populated.
- **JS/TS, PHP, Java, Lua, D**: Method ambiguity guards, inherited method fallback, require-alias resolution, import disambiguation improvements.

#### Algorithms & output

- **Slices**: Skip structural edges forward, downweight test callers reverse, `--exclude-tests` preserves inheritance. **Entrypoints**: Transitive scoring, connectivity fallback, test demotion, `--entry auto` filter support. **Default exclusions**: Doc/config nodes, CSS variables, npm/TS types, SCSS.
- **Output**: Tiered view overhaul (budget enforcement, connectivity-aware selection). Route improvements (`-x`, `kind=route`, Django/Rails format fixes). Symbols sorted by per-symbol degree. Derived/minified excluded by default; `--max-files` raised to 50.
- **Deps**: Embeddings optional. All deps pinned `~=X.Y.Z`.

#### CI, agent governance, internal

- smart-test improvements, infra-only PR skip, shared Forgejo API lib, parallel coverage, retry-aware `merge-pr`.
- Three-way stop hook, post-compaction recovery, pre-push hook, fail-closed tracker, fork workflow hardening.
- Standardized pass IDs via `make_pass_id()`. Generalized symbol identity (ADR-0014): location `id`, signature `stable_id`, CST `shape_id`.

### Fixed

#### JS/TS

- **Cross-package false positives**: Comprehensive guard on all edge paths (direct/namespace/method/callback/object-field/shorthand) using import disambiguation, same-package preference, and npm boundary checks. Built-in name guard (`Number`, `String`, `parseInt`, etc.). Parameter shadowing respects lexical scoping in Promises/closures. `npm_package` symbols correctly tier 3.

#### Go

- Vendored SDKs classified as tier 3. Method ambiguity threshold lowered to 2. Route handler from last non-string arg. Test functions require `_test.go` suffix. Same-package method resolution fixed.

#### Java/Kotlin/Scala

- `main()` patterns match qualified names. Import-aware class name disambiguation. Field access receiver extraction. Integration test path detection.

#### Other languages

- **Rust**: Built-in attribute guard (45 names); impl method name extraction. **Clojure**: `test-*` requires `test/` dir. **D**: `.d` file disambiguation vs GCC deps. **Rails**: Route-to-controller reverse suffix matching. **Kotlin/C#/Scala/Python**: Chained member access resolution.

#### Framework detection

- False positive guards for GraphQL (requires server packages), Dropwizard (requires `-core`/`-jersey`), handler naming (requires HTTP-context dir). Route path prefix inheritance (Spring Boot, JAX-RS, Micronaut, ASP.NET). Pattern `base_class` no longer falls through to kind-only matching. Word-boundary regex. Micronaut field fix.

#### Graph & output quality

- Tiered view budget compliance (was 177× over) with connectivity-preserving shrink. Dangling edges after tier filtering. WebSocket N×M explosion. Event symbol ID format. Supply chain tier deserialization. Route-handler linking (Rails suffix, Django view_name, Phoenix concept, Ruby hash rockets). Vue/C/C++ analyzer deduplication. Name-collision fan-out → single best match. Cross-language containment filtering. Language-proportional sketch seeding. Route symbol entrypoint promotion. Spurious TS warning. Minified file skip. smart-test scoped mode. ListNameResolver full-path disambiguation.

### Removed

- **Bootstrap mode in CI**: Stable hypergumbo includes `slice --files`, so smart-test always generates proper manifests.


## [2.0.2] - 2026-02-01

### Changed

- **Default token budget increased to 8000**: Ensures Source Files Content section has sufficient budget to include production files. Use `-t` flag to override.

### Fixed

- **Density score path normalization**: Fixed path mismatch where cached absolute paths weren't normalized to relative paths, causing files to sort arbitrarily instead of by density.

## [2.0.1] - 2026-01-31

### Added

- **`--files` flag for slice command**: Enables smart test selection by finding all files that depend on changed code. Usage: `hypergumbo slice --files changed.txt --output affected.txt`. This reads a list of changed file paths and performs reverse dependency analysis to identify affected test files. Used by `scripts/smart-test` to generate manifests for CI.

### Fixed

- **CI manifest validation**: CI now properly filters comment lines from manifests and detects bootstrap mode (when manifest indicates full suite is required due to missing stable hypergumbo).

## [2.0.0] - 2026-01-31

### Changed

- **Modular package structure (ADR-0010)**: Restructured from a single package into 5 modular packages: `hypergumbo-core` (CLI, IR, slice, sketch, linkers), `hypergumbo-lang-mainstream` (Python, JS/TS, Java, Go, Rust, etc.), `hypergumbo-lang-common` (Haskell, Elixir, GraphQL, etc.), `hypergumbo-lang-extended1` (Zig, Agda, Solidity, etc.), and `hypergumbo` (meta-package). **Breaking change:** import paths changed from `hypergumbo.*` to `hypergumbo_core.*` / `hypergumbo_lang_*.*`. CLI usage is unchanged. See `docs/MIGRATION-2.0.md`.

### Added

- **Smart test selection (ADR-0010)**: `smart-test` uses hypergumbo's reverse-slice to run only affected tests from changed files, generating `.ci/affected-tests.txt` for CI. Includes stop-the-line protocol (bypass with `fix(job-XXXXX):` title prefix).
- **Two-tier CI system**: Fast CI uses manifest-based test selection; `full-suite.yml` runs as lazy singleton after dev merges.
- **Framework pattern detection for 30+ frameworks** across 10 ecosystems. Each framework gets route, handler, middleware, and component detection via YAML patterns. See `docs/FRAMEWORKS.md` for per-framework details.
  - **Python (8):** Falcon, Quart, Sanic, Pyramid, Bottle, Litestar, Masonite, Flask-Appbuilder
  - **PHP (7):** Symfony, CodeIgniter, Lumen, CakePHP, Yii, Laminas, FuelPHP
  - **Java/JVM (3):** Quarkus, Javalin, Vert.x; plus JAX-RS aliases for Dropwizard, Jersey, RESTEasy
  - **Kotlin (1):** Http4k
  - **Scala (2):** Scalatra, http4s
  - **Node.js (5):** Nuxt, Remix, SvelteKit, Feathers.js, AdonisJS, Restify
  - **Ruby (3):** Hanami, Roda, Padrino
  - **Clojure (2):** Ring/Compojure, Pedestal
  - **Haskell (2):** Servant, Scotty
  - **Elixir (1):** Nex
- **Utility file entrypoint penalty**: Entrypoints in utility directories (docs, examples, scripts, tools, benchmarks) receive a 50% confidence penalty.
- **Test file weighting for slice ranking**: `rank_slice_nodes()` now downweights test file nodes so production code ranks higher in reverse slices.

### Fixed

- **TypeScript constructor injection resolution (INV-013)**: `this.property.method()` calls now resolve when the property is a constructor-injected dependency (e.g., NestJS `constructor(private catsService: CatsService)`). Forward slices from controllers now include service layer calls.
- **Linker duplicate edge elimination**: Edge deduplication after linkers run prevents duplicates from the event-sourcing linker (e.g., killbill: 25494 → 25022 edges).

## [1.3.1] - 2026-01-29

### Added

- **C++ test framework patterns**: Google Test (`TEST`, `TEST_F`, `TEST_P`) and Catch2 (`TEST_CASE`, `SCENARIO`) macros now detected as `test_function` concepts. Reduces orphan function count in C++ test codebases.
- **go-restful framework support**: Added patterns for the go-restful framework (used by Kubernetes). Detects `.To()` method calls as route handlers and `restful.WebService` base class. Improves framework detection for Kubernetes-style Go APIs using the fluent RouteBuilder pattern.
- **HTTP client patterns for JavaScript/TypeScript**: Added patterns to detect frontend API calls for cross-language linking. Detects fetch(), axios, ky, got, and superagent HTTP clients as `http_client` concept. Enables future route-client linker to connect frontend API calls to backend route handlers in polyglot repos.
- **JAX-RS framework detection**: Added detection for JAX-RS (`javax.ws.rs`, `jakarta.ws.rs`), Jersey, RESTEasy, and Swagger dependencies in Java projects. Enables pattern enrichment for Java REST APIs using JAX-RS annotations (`@GET`, `@POST`, `@Path`, etc.).

### Fixed

- **F# analyzer Forth file disambiguation**: The F# analyzer now detects and skips Forth files that share the `.fs` extension (Open Firmware Forth, GForth). Prevents analyzer hangs on repositories like qemu-slof that contain Forth code with `.fs` extension. Detection uses content heuristics (backslash comments, Forth keywords like `VALUE`, `CONSTANT`, `:` word definitions).

- **Ruby analyzer duplicate edge elimination**: Fixed duplicate edges being created for the same call site when an identifier was both processed as part of a `call` node and separately as a bare `identifier`. Now skips identifiers that are children of call-related nodes, reducing edge count noise by 10-30% in Ruby codebases.

- **Bakeoff GraphQL false positive**: Fixed `EXPECTED_ROUTES_BUT_FOUND_0` false positive for GraphQL frameworks (apollo-server, etc.) that don't use traditional HTTP routes. Repos with "graphql" or "apollo" in name are now excluded from route expectations.
- **Bakeoff diagnostic false positive reduction**: `NO_CALL_EDGES` now requires ≥3 function/method symbols (repos with 0-2 functions can't have meaningful call edges). `EXPECTED_ROUTES_BUT_FOUND_0` removed overly broad "web" keyword match (caught webtunnel, webpack, webrtc); now requires name keywords like "api", "server", "http", "rest" OR evidence of route edges/framework detection.

- **GraphQL entrypoint detection**: Updated GraphQL framework patterns (graphql.yaml, graphql-python.yaml, graphql-ruby.yaml) to use `graphql_resolver` and `graphql_schema` concept names, enabling proper entrypoint detection for GraphQL resolvers in JavaScript/TypeScript, Python, and Ruby codebases.

- **Duplicate edge elimination in analysis pipeline**: Added edge deduplication by ID after analyzer runs complete. Some analyzers (e.g., Ruby) could produce duplicate edges with identical IDs; these are now filtered out before writing the behavior map. Example: postal repo went from 3220 edges (114 duplicates) to 3097 unique edges.

- **Ruby analyzer method field extraction**: Fixed root cause of duplicate edges in Ruby analyzer. The code was finding the first identifier child of call nodes, which for `receiver.method` calls like `data.chop` would incorrectly identify "data" (receiver) instead of "chop" (method). Now uses tree-sitter's `child_by_field_name("method")` to correctly extract the method name.

## [1.3.0] - 2026-01-29

### Added

- **Centralized inheritance linker**: New `linkers/inheritance.py` creates `extends`/`implements` edges from `base_classes` metadata across ALL languages, eliminating duplicate edge-creation logic in individual analyzers.

### Fixed

- **Python/JS/TS inheritance edges (INV-008)**: Classes with `base_classes` metadata now create `extends` and `implements` edges to base classes/interfaces defined in the repo. This enables the type hierarchy linker to create `dispatches_to` edges for polymorphic dispatch.
- **Ruby/Kotlin inheritance edges (INV-009)**: Ruby and Kotlin analyzers now extract inheritance information.
- **Swift/C++/Objective-C/Apex base_classes extraction**: Completes META-001 (Metadata Must Become Graph Structure) at 100%. All 13 languages with class inheritance now extract `base_classes` metadata:
  - Swift: class/struct/protocol inheritance and protocol conformance
  - C++: class/struct inheritance with qualified names (std::exception)
  - Objective-C: superclass + protocol conformance
  - Apex: extends + implements clauses

## [1.2.1] - 2026-01-29

### Summary

Major expansion: **37 new analyzers** across languages, templates, config formats, and build systems. New **route-handler** and **type hierarchy** linkers improve web framework and OO codebase navigation. CLI gains `compact` subcommand. Multiple bug fixes for edge uniqueness, entrypoint detection, and crash resilience.

### Added

#### CLI
- **`compact`**: Post-process behavior maps into compact form. Options: `--input`, `--out`, `--max-symbols`, `--coverage`, `--no-connectivity`.

#### Analyzers: Frontend & templates
- **Twig**: blocks/extends/includes/macros; `extends_template` / `includes_template` edges.
- **SCSS/Sass**: variables/mixins/functions/rules; `uses_mixin` edges.
- **Svelte**: imports, slots, events, control flow; `imports_component` edges.
- **Vue SFC**: directives/slots/methods/props; two-pass import resolution.
- **Astro**: frontmatter, imports, slots, client directives; two-pass import resolution.

#### Analyzers: Programming languages (16)
- **Odin**: procedures/structs/enums/unions; imports + cross-file calls.
- **Gleam**: functions/types/aliases; visibility + signatures; imports + calls.
- **V**: functions/structs/enums/interfaces; visibility + signatures; imports + calls.
- **MATLAB**: functions/classes/methods/properties; signatures + cross-file calls.
- **Tcl/Tk**: procedures/namespaces; call edges (filters built-ins).
- **Scheme**: defs + recursive calls; filters special forms (`.scm/.ss/.sld/.sls`).
- **Racket**: defs/structs + recursive calls; `struct`/`module+` (`.rkt/.rktl/.rktd`).
- **Janet**: defs + recursive calls; filters special forms.
- **Fennel**: defs + recursive calls; compiles to Lua.
- **Pascal**: programs/units/functions/procs; case-insensitive calls (`.pas/.pp/.dpr/.lpr`).
- **Haxe**: classes/interfaces/functions; visibility/static; qualified calls.
- **PureScript**: modules/functions/types/classes/instances; qualified calls.
- **Hack**: classes/traits/functions/methods; visibility/static (`.hack/.hh`).
- **Apex**: classes/triggers/methods/fields; visibility/override; qualified calls.
- **Luau**: typed functions + types; qualified calls (`.luau/.lua`).
- **Pony**: actors/classes; reference capabilities; cross-file calls.

#### Analyzers: Data, schema & DSLs (5)
- **KDL**: nodes/sections; arguments/properties; nested hierarchies.
- **Prisma**: models/enums/datasources/generators; `@relation` edges.
- **Smithy**: services/operations/shapes; namespace-qualified names; type refs.
- **SPARQL**: PREFIX/BASE + queries; `uses_vocabulary` edges.
- **Jsonnet**: locals/methods/fields; imports + calls.

#### Analyzers: Build systems & DevOps (4)
- **Meson**: projects/targets/custom targets; deps + subdir includes.
- **BitBake**: recipe vars, inherit, tasks; DEPENDS/RDEPENDS edges.
- **Robot Framework**: keywords/tests/vars; cross-file keyword invocation.
- **Puppet**: classes/defined types/resources; parameter extraction.

#### Analyzers: Docs & config files (7)
- **BibTeX**: bibliography entries, citation keys, authors/years/titles.
- **Markdown**: headings/code blocks/links; `links_to` edges.
- **RST**: sections/directives/refs; toctree/include + cross-doc refs.
- **requirements.txt**: constraints, VCS/URL/editable; `-r/-c` includes.
- **.properties**: key/value + domain categorization; masks secrets.
- **.gitignore**: pattern classification + domain categories.
- **INI/CFG**: sections/settings + domain categorization; masks secrets.

#### Linkers (2)
- **Route-handler linker**: Creates `routes_to` edges from route symbols to handler functions. Supports Rails, Phoenix, Laravel, and Express metadata formats.
- **Type hierarchy linker**: Creates `dispatches_to` edges for polymorphic dispatch. Connects interface/parent methods to concrete implementations (valuable for DI-heavy codebases).

#### Entrypoint detection
- **Manifest-based**: `package.json "bin"`, `pyproject.toml [project.scripts]`, `Cargo.toml [[bin]]` detected with 0.99 confidence.
- **Naming-based**: Classes named `*Controller`, `*Handler`, `*Service` detected with 0.70 confidence (heuristic fallback).
- **Structural**: Python `if __name__ == "__main__"` detected with 0.85 confidence.

#### Framework route extraction
- **Rails**: `resources`/`resource` macros emit individual route symbols for all RESTful actions.
- **Phoenix**: Elixir analyzer creates route symbols with controller/action metadata.
- **Laravel**: PHP analyzer creates route symbols including `Route::resource()` expansion.

#### Quality & governance
- **Meta-invariants**: Introduced three high-level quality principles that unify specific bug fixes:
  - META-001: Metadata Must Become Graph Structure (90%) — semantic relationships in metadata must become traversable edges
  - META-002: Extraction Completeness (95%) — symbols in source code must be extracted for analysis
  - META-003: Data Integrity (100%) — graph elements must have valid, unique identifiers
- **Invariant ledger**: Tracks discovered invariants, root causes, fixes, and regression tests (`.agent/invariant-ledger.md`).

### Fixed

#### Crashes & robustness
- **JSON manifests**: No longer crash when `package.json`/`composer.json` top-level is non-object.
- **Ruby analyzer**: Prevent self-referential call edges.

#### Graph quality (INV-002 through INV-006)
- **INV-006**: Rails `resources`/`resource` macros now infer `controller_action` metadata for route-handler linking.
- **INV-005**: Edge IDs include line number, ensuring uniqueness for multiple calls to same target.
- **INV-004**: Routes get `routes_to` edges to handler functions (metadata now converted to traversable edges).
- **INV-002**: Deferred resolution for cross-file handler references (Django URL patterns, Express routes, etc.).

#### Python analyzer
- **Nested functions**: Extract decorated nested functions (FastAPI router factory pattern).
- **Main guard**: `if __name__ == "__main__"` uses correct concept format for entrypoint detection.
- **Django**: Empty path URL patterns (`path('')`) now correctly detected as routes.

#### Entrypoint detection
- **cargo_binary**: YAML pattern now matches `kind="binary"` (actual analyzer output).
- **HTTP linker**: Falls back to direct `meta.route_path`/`meta.http_method` when concept metadata unavailable.

#### Symbol resolution
- **INV-007**: Go import path resolution now correctly disambiguates when multiple files define the same symbol (e.g., generated protobuf files). `ListNameResolver` tries progressively shorter path suffixes and falls back to deterministic ordering.

## [1.1.0] - 2026-01-24

> Note: This version was tagged in the codebase but never published to PyPI. It marks a milestone with breaking changes relative to v1.0.0. Hopefully our next release will be hiccup-free and actually publish to PyPI.

### Removed

- **Vestigial capsule system** (ADR cleanup)
  - Removed `init` and `export-capsule` commands (marked vestigial in spec)
  - Removed `plan.py`, `llm_assist.py`, `export.py` modules
  - Removed deprecated `Pack` class from catalog (packs replaced by linker activation conditions)
  - Removed `llm-assist` and `llm-local` optional dependencies from pyproject.toml

### Added

**YAML-Driven Analysis (ADR-3aaa)**
- Main function detection via `main-functions.yaml` for 10 languages (Go, Java, Python, C, C++, Rust, C#, Kotlin, Swift, Dart)
- Test function detection via `test-frameworks.yaml` for 10+ frameworks (pytest, JUnit, RSpec, etc.)
- Language conventions: CUDA kernels, WGSL shaders, COBOL, LaTeX, Starlark (`language-conventions.yaml`)
- Config conventions: NPM, Maven, Android, Cargo, Poetry, TypeScript (`config-conventions.yaml`)
- Pattern system extended with `symbol_name`, `language`, and `prefix_from_parent` fields
- Framework pattern types added to `docs/schema.json` for YAML validation
- YAML linting via `yamllint` in pre-commit hooks
- Play Framework patterns for Scala (`play.yaml`): controllers, Action blocks, WebSocket handlers
- Akka HTTP patterns for Scala (`akka-http.yaml`): route directives, method handlers, WebSocket, auth
- Library export detection (`library-exports.yaml`): Detects exports from index files (index.ts/js/jsx/tsx) as library entry points for JS/TS libraries
- Naming conventions (`naming-conventions.yaml`): Heuristic patterns for `*Controller`, `*Handler`, `*Service` classes (0.70 confidence fallback tier)

**New Commands & Flags**
- `hypergumbo test-coverage`: Static coverage estimation via call graph analysis
- `-x/--exclude-tests`: Exclude test files from sketch sections
- `--progress`: Show ETA during sketch generation
- `--readme-debug`: Debug README extraction algorithm
- `--help --all`: Show all subcommand help at once
- `slice --flat`: Output simple `{nodes, edges}` format for external tools (implies `--inline`)

**Sketch Improvements**
- Source code included by default (`--no-source` to disable)
- "How Representative Is This Sketch?" table showing coverage per section
- README-first hybrid ranking for Additional Files (round-robin: linked/similar/central)
- Multi-format README link extraction (Markdown, Org-mode, RST, AsciiDoc)
- Embedding-based README description extraction with pre-computed probes
- Estimated coverage in Tests section (e.g., "~35% estimated coverage")
- Separate test/non-test LOC breakdown in Overview

**Analyzer Improvements**
- Shared SymbolResolver framework for cross-file resolution (45+ analyzers)
- Parameter type inference for Python, Java, Kotlin, TypeScript
- Common Lisp analyzer (`.lisp`, `.lsp`, `.cl`, `.asd`)
- LLVM IR analyzer (`.ll` files)
- ADR-0004: File taxonomy with `FileRole` enum and 75+ language specs
- ADR-0007: Import tracking for cross-file call resolution
  - Phase 1 complete: JS/TS, Kotlin bug fixes
  - Phase 2 complete: Rust, C#, Ruby, Elixir, Swift, PHP, Scala, Dart
  - Phase 3A complete: Ada, Agda, Clojure, C++, D, Elm, Erlang, F#, Fortran, Groovy, Haskell, Julia, Nim, OCaml, R, Solidity, Starlark, Zig (18 done; Lean blocked by grammar, VHDL has no aliasing)

**CLI Ergonomics**
- Auto-run analysis for query commands when no cached results exist
- Auto-discovery of cached results from `~/.cache/hypergumbo/`
- Slice path suffix matching (`--entry src/main.go` matches full paths)
- Symbol-specific slice output naming (`slice.main.json`)
- Artifact location reporting and summary after `hypergumbo run`
- Forge URL resolution for README links (GitHub/GitLab/Codeberg)

### Changed
- **auto-pr uses fast-forward merge by default**: Preserves commit bodies and DCO. Prompts to rebase if diverged. `--squash` available as emergency fallback (uses git notes).
- **Schema version 0.2.1**: Added framework pattern types to `docs/schema.json`
- Section headers renamed: "Source Content" → "Source Files Content", etc.
- Overview always shows test/non-test breakdown; Tests section always present
- Additional Files excludes boilerplate (LICENSE, .gitignore, CODEOWNERS)
- CI skips expensive jobs for docs-only PRs
- pytest-xdist for parallel tests (`pytest -n auto`)

### Fixed

**Git Notes Recovery**
- Restored 193 orphaned commit bodies via git notes (squash-merged Jan 9-22 2026). View: `git log --show-notes`

**Compact Mode**
- Edge filter changed from OR to AND (was wasting 99%+ on dangling edges)
- Entrypoints filtered to resolvable IDs (fixes "No entrypoints detected")
- Force-include entrypoints in selection (preserves semantic anchors)
- Connectivity-aware selection using greedy frontier algorithm (4x more edges)
- Entrypoints capped to `max_symbols // 2` to leave room for bridge nodes

**Sketch Output**
- File content truncation accounts for markers (~130 chars overhead); files end with newline
- `-x` flag correctly counts non-code repos
- Unified test detection between Overview and Tests sections
- Added `tests.py` and `*_spec.rb` to test detection
- Structure section: tree format with `-x`, shows all root directories, handles flat repos
- Representativeness table shows with `-x` and correct budget for small sketches
- Additional Files representativeness uses mention centrality
- Elevator pitch truncation respects sentence boundaries
- Embedding-based README extraction handles soft line breaks

**Call Graph**
- C/C++ analyzers prefer definitions over declarations (fixes coverage estimation)
- NestJS route paths combine controller + method via `prefix_from_parent`
- NestJS routes normalize to start with `/` (fixes `[GET] test` → `[GET] /test`)
- Framework aliases: Go web frameworks (gin, chi, echo, fiber) now load `go-web.yaml`; Rust web frameworks (axum, actix-web, rocket, warp) now load `rust-web.yaml`
- Python: submodule imports resolve (`from app import crud; crud.func()`)
- Python: imported class method calls resolve (`from X import Class; Class.method()`)

**Entrypoints**
- `slice --list-entries` now respects `--exclude-tests` and `--max-tier` filters

**Other**
- `explain --with-source` output ordering (callers/callees grouped with sources)
- Minimum chunk size for license files in semantic search
- Removed misleading "Coverage requires execution" message

## [1.0.0] - 2026-01-12 (not released to PyPI)

> **Note:** This version was tagged in the codebase but never published to PyPI. It marks a milestone with breaking changes relative to v0.9.1.

Major focus on memory optimization, framework detection improvements,
and completing the migration to YAML-driven semantic analysis.

### Fixed
- **Memory optimization for large repos:** Reduced peak memory from ~11GB to ~2.1GB (80%
  reduction) for repositories like tensorflow. Uses streaming JSON output and aggressive
  cleanup of intermediate data structures.
- **Android framework detection:** Now detects Android via `android {}` blocks in build.gradle,
  AndroidManifest.xml presence, and gradle plugin dependencies.
- **JSON serialization of Python literals:** Complex numbers and bytes literals no longer cause errors.
- **`--frameworks all` and explicit lists:** Now bypass dependency scanning, enabling pattern
  matching even when manifests are in subdirectories.
- **Express route detection:** Fixed case-sensitive HTTP method comparison.
- **Slice command:** Now runs all language analyzers, not just Python/HTML.

### Added
- **Recursive manifest scanning:** Scans up to 3 levels deep for dependency manifests (monorepo support).
- **Ruby/Elixir framework detection:** Gemfile and mix.exs scanning for Rails, Phoenix, etc.
- **Usage-based pattern matching:** Route detection for call-based frameworks (Django `path()`,
  Express `app.get()`, Rails route DSL, Go Gin, etc.) via YAML patterns.
- **12 new framework YAML patterns:** ktor, vapor, plug, fastify, grape, tornado, aiohttp,
  slim, micronaut, graphql, electron, cli.

### Changed
- **Entrypoint detection now 100% YAML-driven:** Removed 26 legacy detection functions (~1,700 lines).

## [0.9.1] - 2026-01-09

### Fixed
- **Incomplete v0.9.0 release:** v0.9.0 was accidentally built from the wrong branch. This
  release includes all ADR-3aaa features. Users should upgrade from v0.9.0 to v0.9.1.

## [0.9.0] - 2026-01-09 (INCOMPLETE RELEASE)

> **Warning:** This release was built from the wrong branch. Please use v0.9.1 instead.

### Changed (Breaking)
- **Schema version 0.2.0:** New `entrypoints` field added to behavior map output.

### Added
- **`--frameworks` flag:** Control framework detection (`none`, `all`, `fastapi,celery`, or auto-detect).
- **Entrypoints in JSON output:** Detected entrypoints now persisted in output with stable IDs.
- **Smart JSON detection in slice command:** `.json` files auto-detected as `--input`.
- **Connectivity-based entrypoint ranking:** Entrypoints ranked by graph connectivity for better `--entry auto`.
- **Linker activation conditions:** Linkers now have structured activation criteria (always, frameworks, language_pairs).
- **Rich metadata extraction:** Decorators/annotations with args/kwargs for Python, JS/TS, Java, C#.
- **YAML-driven framework patterns:** Data-driven symbol enrichment via `src/hypergumbo/frameworks/*.yaml`.
  - Initial patterns for: FastAPI, Flask, Django, Express, NestJS, Spring Boot, Rails, Phoenix,
    Laravel, Go web frameworks (Gin/Echo/Fiber/Chi), Rust web frameworks (Actix/Rocket),
    ASP.NET Core, Hapi, Koa, Celery, and more.
  - See `docs/ARCHITECTURE.md` for the full pattern inventory.
- **Semantic entry detection:** Entrypoint detection via concept metadata (highest priority, 0.95 confidence).
- **HTTP linker concept support:** Extracts route info from concept metadata.

### Changed
- **Python analyzer purified:** Route detection moved from analyzer to YAML patterns.

### Deprecated
- **Packs:** Framework-specific analysis now uses `--frameworks` flag instead of packs.
- **Path-based entrypoint heuristics:** Prefer semantic detection via YAML patterns.
- **Analyzer-level route detection:** Route detection moving to YAML patterns (1.0.x migration).

## [0.6.9] - 2026-01-07

### Added
- **Connectivity-aware auto-slicing:** `--entry auto` prefers well-connected entrypoints.
- **Improved slice traversal:** Synthetic linker nodes connected via `uses` edges.
- **Stronger cross-file call resolution:** Module-qualified calls and lightweight type inference.
- **Linker diagnostics:** `LinkerRequirement` checks and registry pattern for linker execution.
- **Variable-based linker matching:** URLs/event names in variables detected (lower confidence).

### Fixed
- **Route detection false positives:** Excluded `fetchMock.get()`, `axios.post()`, etc. from Express routes.
- **Entrypoint false positives:** Excluded React file-routing, non-web handlers, DNS resolvers, etc.

### Changed
- **Linker consolidation:** All linkers migrated to `@register_linker` registry pattern.

## [0.6.0] - 2025-12-29

### Added
- **New analyzers:** Lean 4 (theorem prover), Wolfram Language (Mathematica), Agda (proof assistant).
- **Build-from-source grammars:** `scripts/build-source-grammars` for experimental tree-sitter grammars.
- **Contributor workflow:** `scripts/contribute` for fork-based contributions.
- **Release automation:** `scripts/release-check`, `scripts/release`, `scripts/integration-test`.
- **Sketch improvements:** Two-phase symbol selection, per-file compression, deterministic output.

See `docs/ARCHITECTURE.md` for the full language/framework support matrix.

## [0.5.0] - 2025-12-26

Initial public release with comprehensive static analysis capabilities.

### Core Commands
- `hypergumbo [path]` - Token-budgeted Markdown sketch
- `hypergumbo run [path]` - Full JSON behavior map
- `hypergumbo slice --entry X` - BFS/DFS subgraph extraction
- `hypergumbo routes [path]` - HTTP route listing
- `hypergumbo search <query>` - Symbol search

### Analysis Capabilities
- **32 language analyzers:** Python (AST), Java, Rust, Go, JavaScript, TypeScript, C, C++, C#,
  Ruby, PHP, Swift, Kotlin, Scala, Haskell, OCaml, Elixir, Lua, Zig, Solidity, Julia, Groovy,
  SQL, CUDA, Verilog, VHDL, GLSL, WGSL, Fortran, Bash, and more. See `docs/ARCHITECTURE.md`.
- **12 cross-language linkers:** HTTP, WebSocket, Message Queue (Kafka/RabbitMQ/SQS/Redis),
  GraphQL, gRPC, Database Query, Event Sourcing, IPC (Electron/WebWorker), JNI, Swift-ObjC,
  Phoenix Channels.
- **Framework detection:** 100+ frameworks across Python, JavaScript, Rust, Go, PHP, Java, etc.
- **Supply chain classification:** Tier 1-4 (first-party, internal deps, external deps, derived).

### Output Schema
- `schema_version`, `profile`, `nodes[]`, `edges[]`, `analysis_runs[]`, `metrics`, `limits`
- Symbols include spans, stable IDs, supply chain tier, and optional metrics.

---

## Version History

| Version | Date       | Highlights                                                   |
| ------- | ---------- | ------------------------------------------------------------ |
| 12.0.0 | 2026-12-28 | Type backends name library code (TypeScript, JavaScript, Rust, Java, Kotlin) and one is added for Go; an answered call's placeholder leaves `edges` for `superseded_stubs` (schema 0.30.1); `metrics.call_resolution`; `new Date()` and `new Function(code)` are findings; community catalogue files can no longer clean a verdict or print their author's text; new exit codes 74 and 130 |
| 11.5.2 | 2026-12-22 | A forked analyzer worker no longer hangs on another thread's import; a stalled worker is stopped and its share runs in the main process |
| 11.5.1 | 2026-12-21 | `verify-claims --help` explains every exit code a new user meets; no internal references in help or verdicts; help into a closed pipe exits 141 |
| 11.5.0 | 2026-12-21 | The security commands teach their own use after a `pip install` (`verify-claims --help` vocabulary, `--show TOPIC`, `--brief`, flow routes, `catalog-inventory --guide`, `config` security section); a catalogue row matching no call is listed, and a clean verdict resting on an unverifiable one is `confirmed_with_caveats` (verify-claims schema 3.3); an entry point nothing calls is followed; `io-boundaries` exits 2 on an unknown filter value |
| 11.4.0 | 2026-12-20 | Analysis in parallel worker processes with the same output (`HYPERGUMBO_ANALYZER_WORKERS`): C++ on Firefox `dom/media` 88 s to 27 s; faster `sketch`, survey writing, linkers and budget tiers; Ruby bare calls outside methods get call edges |
| 11.3.0 | 2026-12-18 | Gecko (Firefox) C++: IPDL, WebIDL, XPIDL, Rust and Objective-C++ calls linked, templates and smart pointers resolved, an opt-in IPC taint overlay; exit 75 when memory runs out; one bad file skips that file; same tree, same map; framework labels need an import |
| 11.2.0 | 2026-12-17 | With no terminal (CI, cron), a run stops with exit 2 when rust-analyzer or scip-java would run the repository's code; `--backend tree-sitter` or `--backend <name>` answers in advance. Installed backends are used, scip-python included; `hypergumbo install-backend` installs one with the Node.js, JDK or Rust it needs |
| 11.1.0 | 2026-12-15 | `repeat-finder` in 75 languages, with its own `schema_version` 0.2.0; I/O on library objects classified under the scip-python backend; catalogue grants cover a module's classes (`types_read:`); install commands safe in an untrusted directory; the Python pass faster again |
| 11.0.0 | 2026-12-09 | **Breaking:** `stable_id_scheme` v21, schema 0.29.2 (one construction edge shape; per-site `<key>_values`; ambiguous calls left unresolved with `candidates`), crash exits 70 and broken pipe 141, `[backends] scip_python` refused in an analysed repository. Calls resolve by one set of rules in 28 languages; scip-typescript and scip-java backends; `hypergumbo jank` |
| 10.0.0 | 2026-11-16 | **Breaking:** `stable_id_scheme` v15 with labelled identity values, `verify-claims` inconclusive exits 4 (bad input 2), schema 0.21.0 (`module_sets`), git-ignored untracked files not analysed. Imports and calls reach your own code; every command agrees on test code |
| 9.2.0 | 2026-10-20 | `compact` leaves out test code by default; fewer false taint all-clears (same-line sinks, C escapes, transitive headers); calls resolve more precisely in eight languages; base classes bind only to the in-repo class an import names; each `.php` file analysed as PHP or Hack, not both |
| 9.1.0 | 2026-10-16 | Summaries count your own code; analysed vendored code disclosed; git submodules skipped by default; edge confidence from evidence bands (`confidence_model` v2.2); Structure tree LOC column; surveys find `requirements/*.txt` and `conf/*.routes` |
| 9.0.0 | 2026-10-14 | `stable_id_scheme` v9: deleting a symbol moves no other id; catalogue tiers (only `builtin` rows clear a flow, in-repo catalogue data opt-in); installed dependency source skipped by default (`--trace-deps`); calls bind to the declaration in scope in five languages |
| 8.1.0   | 2026-09-25 | Calls credited to their enclosing function by position (25 analyzers); receiver typing in 10 languages; opt-in scip-python backend merged per record (ADR-0057); `is_exported` can be `null`; taint useful precision 24.1% → 30.9% |
| 8.0.0   | 2026-08-20 | **Breaking:** `verify-claims` exit code 3 (`confirmed_with_caveats`), envelope 2.0, `Edge.quality` removed. Analysing a repo no longer runs its code; bounded results cache; cold survey 517.7s → 220.0s |
| 7.0.0   | 2026-07-27 | **Breaking:** edge types 50 → 25 (stored maps no longer validate), `verify-claims --json` is a versioned object, declared deps move tier 2 → 3. `survey` is the primary verb; Python MRO and DI resolution |
| 6.1.0   | 2026-06-18 | Correctness campaign: `stable_id` v5 → v8, crashing passes contained instead of aborting the run, cache invalidates on grammar upgrade, Python `qualified_name` populated |
| 6.0.0   | 2026-06-10 | **Breaking:** `Symbol.language` and `canonical_name` split into typed fields (ADR-0031/0032), `origin` becomes a list. View templates for Django, Phoenix, Spring, Blade; spec-vs-data validator (ADR-0033) |
| 5.0.1   | 2026-05-09 | `--backend rust-analyzer` refuses a broken rustup proxy instead of silently falling back to tree-sitter |
| 5.0.0   | 2026-05-09 | Rust SCIP backend usable end to end (`hypergumbo[rust-analyzer]` published); `add-extras` / `remove-extras` replace the install-extras commands |
| 4.1.0   | 2026-05-08 | `Symbol.kind` and `Edge.evidence_type` registries (ADR-0027/0028) with drift linters; dispatch and inheritance fixes across nine linkers |
| 4.0.0   | 2026-05-03 | **Breaking:** 33 deprecated `edge_type` values removed (schema 0.4.0). Canonical edge-type registry; `is_example_file` / `is_config_file`; Starlette routes |
| 3.0.0   | 2026-04-29 | **Breaking:** `io-boundaries` catalogs hold only stdlib primitives; wrappers surface as `external_potential`. Attribute-style I/O primitives; project-local taint catalogs |
| 2.7.0   | 2026-04-21 | Rust SCIP backend via rust-analyzer (ADR-0014, opt-in); controller and router route linkers; Django ORM, Jackson, Airflow, Kafka Streams and Rust trait dispatch linkers |
| 2.6.0   | 2026-04-12 | `io-boundaries` excludes test chains by default; slice uses a file cap and hub pruning instead of adaptive hop limits |
| 2.5.1   | 2026-04-05 | Security pins: pygments ≥ 2.20.0, requests ≥ 2.33.0 |
| 2.5.0   | 2026-04-04 | Taint-flow analysis (ADR-0017): structural, intraprocedural and interprocedural; I/O catalogs for Objective-C, Scala, Haskell, Swift |
| 2.4.0   | 2026-03-21 | `io-boundaries` and `verify-claims` (ADR-0016); Electron, crypto-flow and message-dispatch linkers |
| 2.3.0   | 2026-03-16 | Dataflow access modes (ADR-0015); Yjs and Tauri event linkers; shared file index removes ~75% of uncached runtime |
| 2.2.1   | 2026-03-15 | Jupyter plus six regex analyzers (Blade, Gnuplot, Handlebars, Just, Mermaid, QML); `slice --files` crash fixed |
| 2.2.0   | 2026-03-12 | Solidity ABI, Tauri IPC, wasm_bindgen, React component and middleware-chain linkers; gRPC proto routes linked to Go implementations |
| 2.1.0   | 2026-03-01 | 9 new linkers (DI, HTTP, FFI, Vue, ORM, etc.), 150+ framework patterns, smart test selection |
| 2.0.2   | 2026-02-01 | Default token budget increased to 8000                       |
| 2.0.1   | 2026-01-31 | `--files` flag for slice (smart test selection support)       |
| 2.0.0   | 2026-01-31 | **Breaking:** modular package structure (5 packages), import paths changed |
| 1.3.1   | 2026-01-29 | C++ test framework patterns, go-restful support              |
| 1.3.0   | 2026-01-29 | Centralized inheritance linker, type hierarchy linker        |
| 1.2.1   | 2026-01-29 | 37 new analyzers, route-handler linker, compact subcommand   |
| 1.1.0   | 2026-01-24 | Breaking changes (not published to PyPI)                     |
| 1.0.0   | 2026-01-12 | Memory optimization (80% reduction), YAML-driven entrypoints (not published to PyPI) |
| 0.9.1   | 2026-01-09 | ADR-3aaa implementation (was missing in 0.9.0)               |
| 0.9.0   | 2026-01-09 | Schema 0.2.0, --frameworks flag, YAML patterns (incomplete)  |
| 0.6.9   | 2026-01-07 | Fewer false positives, richer slice traversal                |
| 0.6.0   | 2025-12-29 | Lean, Wolfram, Agda analyzers; release automation            |
| 0.5.0   | 2025-12-26 | Initial release: 32 analyzers, 12 linkers                    |

[Unreleased]: https://github.com/iterabloom/hypergumbo/compare/v12.0.0...HEAD
[12.0.0]: https://github.com/iterabloom/hypergumbo/compare/v11.5.2...v12.0.0
[11.5.2]: https://github.com/iterabloom/hypergumbo/compare/v11.5.1...v11.5.2
[11.5.1]: https://github.com/iterabloom/hypergumbo/compare/v11.5.0...v11.5.1
[11.5.0]: https://github.com/iterabloom/hypergumbo/compare/v11.4.0...v11.5.0
[11.4.0]: https://github.com/iterabloom/hypergumbo/compare/v11.3.0...v11.4.0
[11.3.0]: https://github.com/iterabloom/hypergumbo/compare/v11.2.0...v11.3.0
[11.2.0]: https://github.com/iterabloom/hypergumbo/compare/v11.1.0...v11.2.0
[11.1.0]: https://github.com/iterabloom/hypergumbo/compare/v11.0.0...v11.1.0
[11.0.0]: https://github.com/iterabloom/hypergumbo/compare/v10.0.0...v11.0.0
[10.0.0]: https://github.com/iterabloom/hypergumbo/compare/v9.2.0...v10.0.0
[9.2.0]: https://github.com/iterabloom/hypergumbo/compare/v9.1.0...v9.2.0
[9.1.0]: https://github.com/iterabloom/hypergumbo/compare/v9.0.0...v9.1.0
[9.0.0]: https://github.com/iterabloom/hypergumbo/compare/v8.1.0...v9.0.0
[8.1.0]: https://github.com/iterabloom/hypergumbo/compare/v8.0.0...v8.1.0
[8.0.0]: https://github.com/iterabloom/hypergumbo/compare/v7.0.0...v8.0.0
[7.0.0]: https://github.com/iterabloom/hypergumbo/compare/v6.1.0...v7.0.0
[6.1.0]: https://github.com/iterabloom/hypergumbo/compare/v6.0.0...v6.1.0
[6.0.0]: https://github.com/iterabloom/hypergumbo/compare/v5.0.1...v6.0.0
[5.0.1]: https://github.com/iterabloom/hypergumbo/compare/v5.0.0...v5.0.1
[5.0.0]: https://github.com/iterabloom/hypergumbo/compare/v4.1.0...v5.0.0
[4.1.0]: https://github.com/iterabloom/hypergumbo/compare/v4.0.0...v4.1.0
[4.0.0]: https://github.com/iterabloom/hypergumbo/compare/v3.0.0...v4.0.0
[3.0.0]: https://github.com/iterabloom/hypergumbo/compare/v2.7.0...v3.0.0
[2.7.0]: https://github.com/iterabloom/hypergumbo/compare/v2.6.0...v2.7.0
[2.6.0]: https://github.com/iterabloom/hypergumbo/compare/v2.5.1...v2.6.0
[2.5.1]: https://github.com/iterabloom/hypergumbo/compare/v2.5.0...v2.5.1
[2.5.0]: https://github.com/iterabloom/hypergumbo/compare/v2.4.0...v2.5.0
[2.4.0]: https://github.com/iterabloom/hypergumbo/compare/v2.3.0...v2.4.0
[2.3.0]: https://github.com/iterabloom/hypergumbo/compare/v2.2.1...v2.3.0
[2.2.1]: https://github.com/iterabloom/hypergumbo/compare/v2.2.0...v2.2.1
[2.2.0]: https://github.com/iterabloom/hypergumbo/compare/v2.1.0...v2.2.0
[2.1.0]: https://github.com/iterabloom/hypergumbo/compare/v2.0.2...v2.1.0
[2.0.2]: https://github.com/iterabloom/hypergumbo/compare/v2.0.0...v2.0.2
[2.0.0]: https://github.com/iterabloom/hypergumbo/compare/v1.2.1...v2.0.0
[1.2.1]: https://github.com/iterabloom/hypergumbo/compare/v1.2.0...v1.2.1
[1.1.0]: https://github.com/iterabloom/hypergumbo/compare/v0.9.1...v1.1.0
[0.9.1]: https://github.com/iterabloom/hypergumbo/compare/v0.9.0...v0.9.1
[0.9.0]: https://github.com/iterabloom/hypergumbo/compare/v0.6.9...v0.9.0
[0.6.9]: https://github.com/iterabloom/hypergumbo/compare/v0.6.0...v0.6.9
[0.6.0]: https://github.com/iterabloom/hypergumbo/releases/tag/v0.6.0
