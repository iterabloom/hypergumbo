<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Release notes — hypergumbo 11.x

This file is the user-facing view of what's in each 11.x release. The
[CHANGELOG.md](../CHANGELOG.md) remains the implementer-facing log
(every Added / Changed / Fixed entry, every internal refactor, every
test pin). When you upgrade, read here first; consult the changelog
if you need the implementation detail behind a given change.

One file exists per major version line. Previous lines:
[10.x](RELEASE-NOTES-10.X.md) · [9.x](RELEASE-NOTES-9.X.md) ·
[8.x](RELEASE-NOTES-8.X.md) · [7.x](RELEASE-NOTES-7.X.md) ·
[6.x](RELEASE-NOTES-6.X.md) · [5.x](RELEASE-NOTES-5.X.md).

---

## TL;DR

**11.0.0 resolves calls in 28 languages by one shared set of rules, adds two
type-checker backends (TypeScript/JavaScript and Java/Kotlin), records every
construction the same way, and adds `hypergumbo jank`.** It is a major release
because stored ids, the shape of call and construction edges, several exit
codes and a configuration key differ from 10.x.

**These things will change a working setup. Act on these:**

1. **`stable_id` values from 10.x are not comparable** (`stable_id_scheme`
   v15 → v21; values start `hgstableid21:`). Reformatting a declaration,
   or respelling a type the same way (`string` / `System.String`), no longer
   moves its id, and declarations that differ no longer share one; both
   changes move many digests, most in C++, Python, Swift, Rust, Scala, Kotlin,
   D, Solidity, C and JS/TS. Re-analyze with 11.0.0. To carry old data
   across, join on `fingerprint` (its scheme did not change) or on path,
   kind, name and span. The spec's "`stable_id_scheme` version history" lists
   each step.
2. **Constructions have one shape** (`SCHEMA_VERSION` 0.29.0). An
   `instantiates` edge always goes to the type a construction makes, one per
   construction. The constructor it runs, when exactly one can, is a
   separate `calls` edge from the same caller and line, marked
   `call_construct: constructor`. In 10.x the edge kind and its target
   varied by language: a `calls` edge (Kotlin, Swift, Rust tuple structs,
   some Ruby), an `instantiates` edge to the constructor (C#, Ruby, F#), or
   two `instantiates` edges, to the type and to the constructor (C++).
   Counts of `instantiates` and `calls` edges move accordingly.
3. **Call edges change in 28 languages.** A call that several declarations
   of one name could answer stays unresolved, and lists them in
   `meta.candidates`, where 10.x often bound the first one found; more calls
   reach their target through types, imports and the arguments written.
   Expect different call counts, different `dead-code-maybe` lists and
   different centrality. Where the call sites one edge stands for disagree
   on a per-site fact (`receiver`, `call_construct`, `receiver_type_hint`
   and seven more), the edge leaves the key out and lists each site's value
   in `<key>_values`.
4. **Exit codes**: a crash exits 70 and a broken pipe 141 (both were 1). A
   missing `--input` map or an empty claims file exits 2, so a
   `verify-claims` exit 1 now always means a violated claim.
5. **`[backends] scip_python` in an analysed repository's `.hypergumbo.toml`
   is refused** (exit 2), whatever its value: the scip-python index run starts
   pip and python inside the project, and a repository must not be able to
   turn that on. Turn it on yourself with `--backend scip-python`,
   `HYPERGUMBO_SCIP_PYTHON=1`, or `[backends]` in your own `config.toml`.
6. **Behavior map `SCHEMA_VERSION` 0.29.2** (was 0.21.0). Besides items 2
   and 3, a reader may need to know that 23 entry `kind` values nothing
   produced are gone, seven call evidence types fold into `ast_call`, a
   call's confidence follows its resolution mark, `overload_candidates` is
   gone, and a Java method's `return_type` is the type as written
   (`Response<User>`). The changelog lists every step from 0.22.0 to 0.29.2.
7. **Node ids, names and kinds**: many node ids are respelled (their stable
   ids are not, beyond item 1); linker stand-ins are named `<role>:<name>`
   (`message_sender:ping`); every file node's `name` is its repo-relative
   path; manifest executables (npm `bin`, Cargo `[[bin]]`,
   `[project.scripts]`) are entry kind `package_executable`, and Flask,
   FastAPI and Tornado app objects and Verilog top modules are
   `hosted_application`.
8. **hypergumbo no longer runs programs the analysed repository picks.** git,
   rust-analyzer, the SCIP indexers and gitleaks are found only outside the
   repository, so a repository's `rust-toolchain.toml` no longer chooses the
   rust-analyzer that runs. If your git is a version-manager shim (asdf,
   mise) that refuses outside a project, a survey now says so instead of
   quietly analysing ignored files: set a global version, or put a real git
   on `PATH`.

---

## 11.5.2 — 2026-12-22

> A patch release: one fix. No behavior map `SCHEMA_VERSION`,
> `confidence_model` or `stable_id_scheme` change; `verify-claims` JSON
> stays `VERIFY_CLAIMS_SCHEMA_VERSION` 3.3. A run that finished under
> 11.5.1 gives the same output.

### At a glance

- **A run on Linux can no longer hang forever in a forked analyzer
  worker.** Since 11.4.0 an analyzer pass forks worker processes while
  other analyzers run on threads. A thread part-way through importing a
  module at the moment of a fork left that module's import lock held in
  the child, and the child's first import of the module never returned:
  the run sat at 0% CPU with no way out but killing it. hypergumbo now
  forks only while no other thread is importing. 11.4.0, 11.5.0 and 11.5.1
  are affected; set `HYPERGUMBO_ANALYZER_WORKERS=1` there to avoid it.
- **A worker that stops making progress is stopped.** One whose CPU time
  stands still for two minutes while it has sent nothing is ended, and its
  share of the files is analysed in the main process, as already happened
  for a worker that crashed. A slow worker that is still computing is
  never stopped.

### If you script hypergumbo

- **New setting `HYPERGUMBO_WORKER_STALL_SECONDS`** (default `120`; `0`
  turns the watch off). The CPU time is read from `/proc`; where there is
  none, no worker is stopped. *Corrected after release:* these notes first
  said a value that is not a number is refused before any worker starts.
  In 11.5.2 it is not: every pass big enough to fork crashes, the run
  finishes without those languages, and it exits 0, with only
  `pass_crashed=N` on stderr. `HYPERGUMBO_ANALYZER_WORKERS` has done the
  same since 11.4.0. Give both settings a number; the next release stops
  the command with exit 2 instead.
- **The stdlib I/O catalogue covers `_imp`**: `_imp.create_dynamic`, which
  loads an extension module from disk, is a file read. Code that calls it
  directly shows one more `fs_read` boundary.

### Security

No change to what hypergumbo reads from the analysed repository, writes,
runs or downloads. The new stop sends `SIGKILL` only to a worker process
hypergumbo itself forked.

---

## 11.5.1 — 2026-12-21

> A patch release: fixes only. No behavior map `SCHEMA_VERSION`,
> `confidence_model` or `stable_id_scheme` change, and `verify-claims` JSON
> stays `VERIFY_CLAIMS_SCHEMA_VERSION` 3.3. Output that differs from 11.5.0:
> help text, the wording of some `verify-claims` verdicts and warnings, one
> new JSON key (below), and the exit code of help piped into a closed reader.

### At a glance

- **`verify-claims --help` explains every exit code a new user meets.** Exit
  3 lists each caveat kind that can raise it, in three groups. The old text
  said five things could; thirteen can, and the commonest, one untyped
  receiver anywhere, was not among them. Exit 4 lists its causes, and what
  to do about the commonest: a call into a library no catalogue row covers
  stays unexamined until a file under `io_primitives.d/` says what it does.
  An inconclusive verdict now ends with the same advice.
- **The claims format explains its keys.** The help says what a chain is,
  what `must_not_exist` and `max_chains` assert, and that
  `allowed_sanitizers` is accepted and never read. Taint labels and zones
  read in plain words ("calls that read environment variables").
- **Help, `--show` documents, the catalogue guide, and the verdicts and
  warnings `verify-claims` and `io-boundaries` print no longer cite
  hypergumbo's internal design records or tracker items.** Some messages
  from elsewhere still do, among them catalogue load errors and the note
  printed when the optional embeddings package is missing.
- **A request handler's own request parameter is named as the request**:
  "the request (handler parameter `self`, http.server)" where 11.5.0
  printed `http.server.self`.

### If you script hypergumbo

- **New JSON key `source_parameters`** on each `verify-claims` evidence row,
  always present: the sources that are a request handler's own parameter,
  spelled as in `source_primitives` (which is unchanged). Empty when none.
- **A verdict's `details` text changes** where a source is a handler's
  request parameter, and where a withheld verdict names uncatalogued
  modules (it gains a sentence). `details` is free text; match on the JSON
  fields instead.
- **Help piped into a closed reader exits 141**, as other output does. A
  help text longer than 8 KiB (`verify-claims --help`, for one) exited 0.

### Security

No change to what hypergumbo reads from the analysed repository, writes,
runs or downloads.

---

## 11.5.0 — 2026-12-21

> No behavior map `SCHEMA_VERSION`, `confidence_model` or
> `stable_id_scheme` change. `verify-claims` JSON is
> `VERIFY_CLAIMS_SCHEMA_VERSION` 3.3 (was 3.2 in 11.4.0). Output that differs
> from 11.4.0: `verify-claims` text and JSON (below), and `io-boundaries`
> given a filter value that names nothing.

### At a glance

- **The security commands teach their own use after a `pip install`.**
  `verify-claims --help` lists every taint label, sink zone and catalogue
  row key, and how far each language's flows are followed. `verify-claims
  --show TOPIC` prints a document that ships with hypergumbo
  (`example-claims`, `overlays`, `boundaries`, `vocabulary`, `scope`), so a
  starter claims file is one command away. `catalog-inventory --guide`
  prints the catalogue guide: which catalogues you may extend, and where
  your files go. `config LANGUAGE` says what security analysis runs for
  that language, and the top-level help shows the security workflow.
- **Taint verdicts show each flow's route** in the text view, and `--brief`
  keeps the verdicts and routes and drops the repeated coverage and
  catalogue notes.
- **A mistyped catalogue row no longer passes silently.** `verify-claims`
  lists every row of yours that matched no call in the repository, with
  the module its function's calls were recorded under when they exist
  elsewhere. A clean verdict resting on a row whose name nothing confirms
  is `confirmed_with_caveats`.
- **A function you mark as an entry point is followed even when nothing in
  the repository calls it**, such as a handler only a framework calls.

### If you script hypergumbo

- **`verify-claims` exit codes can change on the same inputs.**
  - A source or sink row passed for the run (a flag or the claims file's
    `extra_catalogs:`) that matches no call, and whose name can't be
    verified (no call and no declaration of it, or calls of that name under
    another module), turns a clean verdict over its label or zone into
    `confirmed_with_caveats` with the caveat `unmatched_user_row`: exit 3
    where it was 0. A row whose function is declared and never called, a
    method row called only on receivers of unknown type (already named by
    `unknown_receiver_scope`), a row in your own `taint_*.d/` and a
    sanitizer are listed and change nothing.
  - A `start_at: callee` source row now mints at the function's declaration
    when no call reaches it, so a claim that read `confirmed` (exit 0) can
    read `violated` (exit 1). A bare `references` edge at a registration
    site still carries no taint.
- **New JSON key `unmatched_user_rows`**, always present: `rows` (each with
  `role`, `language`, `qualified_name`, `declares`, `named_for_this_run`,
  `same_name_calls_recorded_under`, `declared_in_repository`, `standing`)
  and `languages_not_analysed`. An empty `rows` means every row of yours
  matched.
- **`io-boundaries --boundary` and `--primitive` exit 2 on a value that
  names nothing**, with the valid values, where they printed an empty
  result.
- **`--show` needs no `--claims`**; every other `verify-claims` run still
  exits 2 without one.

### Security

No change to what hypergumbo reads from the analysed repository, writes,
runs or downloads. `--show` and `--guide` print documents shipped inside
the installed package. hypergumbo's own self-check catalogue
(`docs/hypergumbo-self-catalog/`) named functions that no longer exist and
wrote five method rows in a form that matches nothing; both are fixed, a
test holds every row to a definition, and its 25 verdicts on itself are
unchanged.

---

## 11.4.0 — 2026-12-20

> No `SCHEMA_VERSION`, `confidence_model`, `stable_id_scheme` or other
> `--json` envelope version changes. A run with workers gives the same map
> as one without. Output that differs from 11.3.0: Ruby call edges (below),
> the C analyzer's run record (it now carries `pass_version`, grammar
> versions and the configuration fingerprint, as the others do), and Python
> `selectors` calls, no longer counted as I/O.

### At a glance

- **Analysis runs in parallel worker processes, with the same output.** On
  Linux each analyzer shares its files among forked workers, one per
  available CPU up to 8. Times on 4 cores: C++ on Firefox `dom/media` 88 s
  to 27 s, Go on Prometheus 63 s to 22 s, Java on Apache Commons Lang 25 s
  to 13 s, Rust on tokio 22 s to 9.8 s, JS/TS on zod 20.5 s to 9.2 s. A whole
  `survey` of Firefox `dom/media` takes 101 s instead of 191 s. Small trees
  gain little.
- **The steps after analysis are faster**: `sketch` reads its survey once
  (55 s to 36 s on a 316 MB survey), survey files are written faster on
  Python 3.13+ (5.8 s to 2.1 s), linkers 26 s to 17 s, budget tiers 26.2 s
  to 9.4 s.
- **Ruby: a bare call outside every method** (`helper` at the top of a
  script, `setup` in a class body, a call in a Rails callback block) gets a
  call edge, as `helper()` already did.

### If you script hypergumbo

- **`HYPERGUMBO_ANALYZER_WORKERS`** sets the number of workers; `0` or `1`
  runs in one process, as 11.3.0 did. Use it if memory is tight: every
  worker is a process of its own. On macOS and other platforms analysis
  stays in one process unless this variable asks for workers.
- **Ruby trees have more call edges.** Most of the new ones are a bare
  `private` in a class body, marked as a core Ruby name as `private :x`
  already was. In an RSpec file wrapped in a `module`, a helper such as a
  `subject` or `let` name can bind to a method of that module with the same
  name; this was already true of the same call written with parentheses.
- **An analyzer you wrote yourself** stays in one process until it declares
  what its passes keep (`docs/surveys/analyzer-pass-state.md`);
  `python -m hypergumbo_core.parallel_parity` checks that its output is the
  same with workers.

### Security

No change to what hypergumbo reads, writes, runs or downloads. Workers are
forked copies of the run and send their results back over a pipe. The I/O
catalogue records Python's `selectors` module as doing no I/O.

---

## 11.3.0 — 2026-12-18

> No `SCHEMA_VERSION`, `confidence_model`, `stable_id_scheme` or other
> `--json` envelope version changes. New optional node metadata keys
> (`c_linkage`, `called_by_runtime`, `idl`, `access_attributes`, ...) carry
> the C++ and IDL facts below.

### At a glance

- **Large C++ trees, Gecko (Firefox) first:** IPDL, WebIDL and XPIDL are
  read and linked to the C++ behind them; C and C++ calls reach Rust
  functions with C linkage; Objective-C++ gets C++ analysis; templates,
  smart pointers, destructors and XPCOM macros resolve.
- **`verify-claims --taint-overlay gecko_ipc`** (off by default) follows a
  value read from an IPC message to an allocation size, a copy or an index.
- **A run that runs out of memory stops with exit 75** and writes no map.
  The heartbeat shows the memory left.
- **One bad file skips that file, not the pass**, in every analyzer.
- **The same tree gives the same map** across runs, machines and folders.
- **Framework labels and routes need evidence**: the framework's language
  and an import reaching the file.

### If you script hypergumbo

- **Exit 75** is new: the run ran short of memory (`HYPERGUMBO_MIN_MEMORY_MB`,
  default 512, of headroom; a container's limit counts). Nothing was
  written. Lower the threshold, or set it to 0 to turn the check off.
  Until now such a run exited 0 with passes missing.
- **Edge, usage-context and linker ids change once**: they no longer
  contain the absolute path of the analysed folder. After this release
  they are the same wherever the tree sits.
- **Some framework labels and routes are gone** where the framework's own
  import was missing: C++ classes labelled Celery, Pyramid or Flask, routes
  in a Ruby or PHP tree with no web framework. Guice on a bare JSR-330
  `@Inject` and FastAPI on a pydantic model alone are withheld by design.

### Large trees

Set `MALLOC_ARENA_MAX=2` in the environment of a run on a large tree: it
cuts peak memory further. hypergumbo does not set it itself.

### Security

No change to what hypergumbo reads, writes, runs or downloads. The I/O
catalogue records three more standard-library calls as doing no I/O.

---

## 11.2.0 — 2026-12-17

> No `SCHEMA_VERSION`, `confidence_model`, `stable_id_scheme` or other
> `--json` envelope version changes.

### At a glance

- **A run with no terminal can now stop with exit 2** when rust-analyzer or
  scip-java is installed and would run the repository's code. 11.1.0 went on
  with the built-in analyzer.
- **Every installed backend is used**: scip-python now, as scip-typescript
  already was; rust-analyzer and scip-java after a yes.
- **`hypergumbo install-backend NAME`** installs a backend and what it needs.

### If you run hypergumbo in CI, cron or an agent

Say in advance which you want. `--backend` can sit anywhere on the command
line and can be given more than once:

    hypergumbo survey . --backend tree-sitter     # don't run the repository's code

`--backend rust-analyzer` or `--backend scip-java` runs it instead; do that
only for a repository you trust. At a terminal hypergumbo asks: this time,
always for this repository, no, or never.

### Turning backends off

`--backend tree-sitter` turns every backend off for one run.
`HYPERGUMBO_SCIP_PYTHON=0` or `[backends] scip_python = false` in your own
`config.toml` keeps scip-python off.

### Installing a backend

    hypergumbo install-backend scip-python

It takes scip-python, scip-typescript, scip-java or rust-analyzer, one or
more. Programs go into `~/.local/share/hypergumbo/backends/`, with a private
Node.js, JDK or Rust toolchain if you have none; your `PATH` and shell files
are not changed. `--check` says what is installed. `add-extras` now installs
all four.

### Security

- **The programs `install-backend` downloads are checked against SHA-256
  values in the release.** Not pinned: what pip installs, and a
  rust-analyzer your own rustup adds.
- **scip-python no longer starts a `python` or `pip` that the repository's
  version file picks** through asdf, mise or pyenv.
- **The embedding model is one fixed revision, checked by hash** before it
  loads.
- **scip-java says when it is running the repository's build.**

---

## 11.1.0 — 2026-12-15

> `repeat-finder --json` carries its own `schema_version`, 0.2.0 (it carried
> the shared read-view version, 0.1.0). No `SCHEMA_VERSION`,
> `confidence_model`, `stable_id_scheme` or other `--json` envelope version
> changes.

### At a glance

- **`repeat-finder` finds clones in 75 languages instead of 42.** Newly
  compared: Agda, CMake, Clojure, Common Lisp, CUDA, Circom, Dart, Elixir,
  Elm, Erlang, F#, Fortran, GDScript, GLSL, Haskell, Julia, Jupyter
  notebooks, Lean, LLVM IR, MATLAB, Nix, OCaml, Pony, PureScript, QML, R,
  Racket, Scheme, SCSS, Starlark, VHDL, Wolfram and Zig, and Puppet classes.
  Classes, constructors, getters, setters, subscripts, macros, subroutines,
  mixins and SQL procedures are compared as well as functions and methods.
- **What `repeat-finder` cannot compare is counted**, per language and kind
  (`no_shape_groups`, `summary.not_compared_no_shape`), so a language it is
  blind to reads as blind, not as clone-free.
- **With the scip-python backend, I/O on standard-library and third-party
  objects is classified.** On hypergumbo's own tree all 23 of its claims
  about itself reach a verdict on the scip-python map; before, none did.

### For `verify-claims` and `io-boundaries` users

- **Some claims that passed on 11.0.0 now fail, correctly.** Re-reading 19
  standard-library modules the catalogue had declared fully read found I/O
  it had missed: `inspect.stack()` and its kin read source files;
  `os.removedirs`, `renames`, `sync` and seven more write the filesystem;
  `tarfile.TarFile.list` prints; `argparse` opens `@file` arguments; the `os`
  identity setters. Each passed a "never does this" claim and is now a
  finding.
- **Converting to or from local time counts as reading host information**:
  `time.localtime`, `mktime`, `strftime`, `datetime.fromtimestamp`,
  `astimezone()` and a naive `timestamp()`. `gmtime` and UTC conversions do
  not.
- **`os.popen(...).close()` is no longer reported as reading from the
  child.**
- **A catalogue entry that declares a module fully read can cover its
  classes too** (ADR-0016 §7), once it carries a `types_read:` date:
  `io.TextIOWrapper.reconfigure` passes under `io`, Go's `os.File.Sync` under
  `os`. It never covers a child module, and a verdict's `load_bearing_grants`
  names the grant that passed.
- **The argparse, cobra and memberlist linkers no longer read registrations
  out of comments, docstrings and unclosed calls.**

### For `repeat-finder` JSON consumers

- `schema_version` is 0.2.0 (see the note above). `(if ...)` and `(max ...)`
  in Lisps, Elixir and Wolfram are no longer clones.
- **Unmeasured complexity no longer passes `--min-complexity`.** Pass
  `--include-unknown-complexity` to see those clusters again.

### Security

- **The install commands no longer run a `pip.py` from the directory they
  are typed in.** `install-embeddings`, `uninstall-embeddings`,
  `build-grammars`, `add-extras` and `remove-extras` start pip in the
  filesystem root. In a directory holding a `pip.py` (or a folder named
  `hypergumbo_core` or `tree_sitter_lean`), 11.0.0 ran that file. No analysis
  command was affected.
- **`install-rust-analyzer` and `uninstall-rust-analyzer` act on your default
  toolchain wherever you type them**, not on a toolchain the current
  repository pins.

### Performance

- **The Python pass is fast again.** 11.0.0 re-read the I/O catalogue for
  every module outside the repository; on hypergumbo's own tree the Python
  pass takes 208 s where it took 547 s, and a cold run 563 s where it took
  935 s.

### Also released: hypergumbo-tracker 0.13.0

Signed tracker ops (ADR-0066), the person and agent roles (ADR-0067), and
defaults that let any repository adopt the tracker. It has breaking changes;
read its [changelog](../packages/hypergumbo-tracker/CHANGELOG.md). Upgrade
every clone that writes ops: 0.12.1 and earlier drop the new op field `for`
when they rewrite an item's ops.

---

## 11.0.0 — 2026-12-09

> `SCHEMA_VERSION` 0.21.0 → 0.29.2, `stable_id_scheme` v15 → v21, the
> `verify-claims --json` envelope 3.1 → 3.2, the `io-boundaries --json`
> envelope 2.5 → 2.6, `dead-code-maybe` 0.3.0 → 0.7.0 and the embedded
> `validation_report` 0.5 → 0.6. New: the `jank` output, version 0.1.0, and
> the `hgstandinfp1:` label on linker stand-in fingerprints.

### At a glance

- **Fewer guessed calls, and more calls that reach their target.** A name
  several declarations hold stays unresolved instead of binding to whichever
  was read first; overloads in Java, Kotlin, C#, Swift and Scala are chosen
  by the arguments a call writes (on jedis, 7,096 calls moved to another
  overload and 604 became unresolved); a call on another call's result is
  typed from that call's declared return type (resolved call pairs on jedis
  38,799 → 40,898, okhttp 18,691 → 19,516, diesel 7,300 → 7,907).
- **Two type-checker backends.** `scip-typescript` adds the TypeScript
  compiler's calls, references and inheritance edges, and is on whenever it
  is installed (it runs nothing from the analysed repository).
  `scip-java` does the same for Java and Kotlin through the project's Maven
  or Gradle build, so it is opt-in.
- **Every construction says which type it makes and which constructor it
  runs** (TL;DR item 2): okhttp gains 3,328 constructor edges, swift-nio
  5,954, and Polly 1,372 type edges.
- **More entry points**: code a program hands to a framework (middleware,
  CLI actions, IPC and WebSocket handlers, background jobs) in JavaScript,
  Go, Python, Ruby, Elixir, Swift, Scala and Kotlin.
- **`hypergumbo jank`** shows where and when code was reworked rather than
  written: churn per package and per quarter, month or release, normalised
  by each package's size at the time, new code and deleted files apart. With
  a survey, each file's complexity, readability, callers and untested
  functions sit beside its churn. No author names are read.
- **`dead-code-maybe` lists fewer false candidates, the most confident
  first**: a function reached only through an unresolved call is withheld,
  members the language runs by itself (C++ destructors and operators, Rust
  trait methods such as `Drop`) are not listed, and exported Scala,
  Solidity, `extern "C"` and export-macro functions are not either.
- **Output is the same from run to run**: node and edge order no longer
  depends on thread timing, and `survey --reproducible` writes byte-identical
  output for one tree at one path.

### For `verify-claims` and `io-boundaries` users

- **A secret that may leave through an alias** (a copy, a pointer, a
  captured variable, a returned name) makes the claim `inconclusive`, not
  confirmed. Closures that run later (`lambda`, Go `defer` and goroutines,
  `atexit`) are followed. `docs/VERIFY-CLAIMS-SCOPE.md` lists the forms
  followed and not.
- **Request data is followed in Flask views, Django function views and
  `http.server` handlers**: a request value that reaches a subprocess or a
  file write reads `violated`, where it read `inconclusive`.
- **Database calls are I/O**: Spring Data repository methods in Java and
  Kotlin, and Rails ActiveRecord model calls, through community overlays
  loaded by default (`--no-default-overlays` turns them off).
- **Every command reads the same I/O catalogues**: `slice --io-boundary`,
  `io-boundaries`, `verify-claims` and the self-claims coverage guard all
  load your overlays, and `slice` gains `--io-primitives`,
  `--no-default-overlays` and `--in-repo-catalogues`. A call is judged by
  the catalogue of the language it calls into.
- **`io-boundaries` and `verify-claims` agree on what they find**:
  `verify-claims` checks `external_potential` claims against the chains
  `io-boundaries` lists; an unclassified C/C++ call is listed under each
  header it may come from; a chain only a community catalogue row
  classified carries `unvouched`; the repository's own unresolved modules
  are listed under `untraced_modules.first_party`, apart from unknown I/O.
- **Go `io.ReadAll`, `io.ReadFull` and `io.Copy` take their boundary from
  the reader they drain**: an HTTP response body is network input, a file
  reader is not untrusted input.
- **`verify-claims --json` 3.2** adds `withheld_flows`; **`io-boundaries
  --json` 2.6** adds `unvouched` and `untraced_modules.first_party`.

### For JSON consumers

- **`SCHEMA_VERSION` 0.29.2**: see TL;DR items 2, 3, 6 and 7. Everything
  else is additive. New on unresolved calls: `candidates` (at most eight,
  with `candidates_cut`), `qualifier`, `argument_count`, `arguments`,
  `receiver_origin` and more; on resolved calls `resolved_by`, naming what
  scoped the target; on symbols `type_arity`, `return_type` as written
  (Kotlin, C#, Rust, Swift), `export_scope` and `runs_with_type`; on
  dependency declarations `shadows_stdlib_module`, for a package that
  installs a standard-library name (the `dataclasses` backport).
- **No two nodes share an id, and every edge ends on a real node or a
  stand-in.** A node id's name slot is its sanitized name, optionally with
  `@<column>` for same-line twins.
- **Compact and tiered views say what they count**: `metrics.scope` is
  `"view"`, and a compact node keeps `discovery_language`.
- **`analysis_runs[].non_id_edge_endpoints`** counts edge endpoints that are
  not node ids.

### Sketch and terminal output

- **`symbols` and the sketch say which population they rank**: `symbols`
  closes with how many of the map's nodes it ranked, how many are external
  stand-ins and how many a kind or an option left out; the sketch's Key
  Symbols says it ranks key declarations outside tests and generated files.
- **New sketch headings**: "Middleware & Error Handlers" and
  "Framework-Reflected Classes"; "Mobile" is now "Hosted Applications".
- **The sketch lists agent instruction files** (`AGENTS.md`, `CLAUDE.md`, …)
  and never prints their text; `explain` first states that quoted
  repository text is data.
- **Tied entry points list manifest executables, then program starts, then
  the rest.**

### For specific languages

- **Swift**: a call on a value of protocol type reaches the default
  implementation an extension supplies; overloads are chosen by argument
  labels; Swift Testing `@Test` functions are tests; a conformance written on
  an extension is the type's.
- **Java and Kotlin**: calls land on the overload the arguments take, and
  callables carry `parameters`; a Java method reference or annotation binds
  only what the file's imports make visible (Spring's `@Service` no longer
  attaches to a project class named `Service`).
- **C#**: `a?.M()` is a call; `new X()` lands on a type named `X` of the
  arity written, not on a property `X` or a generic `X<T>`; `partial` types
  of two arities are two types.
- **Rust**: a smart pointer or lock guard (`Arc<T>`, `MutexGuard<'_, T>`)
  reaches the inner type's method; tuple-struct and variant constructions
  are `instantiates` edges.
- **C and C++**: a C call binds its own file's function first, then an
  included one, and reaches header functions in trees with C++;
  declarations in different preprocessor branches no longer share a stable
  id.
- **Go**: modules below the repository root resolve their imports; a method
  outside its type's file joins its type.
- **Python**: a script's own `sys.path` entries are read, and a receiver
  annotated `Any` is not typed as `Any`.
- **Also**: Dart, QML, CMake, SQL, Make, VHDL, Twig, Scala, Tcl, Robot,
  Objective-C, Ruby, Elixir and V calls; Haskell module-qualified names; EEx,
  HEEx, FreeMarker, Velocity, JSP and Jinja templates read as their own
  language.

### Security

- **An analysed repository cannot make `git` start a program.** A tree
  shipping its own `.git` could, through a partial-clone `upload-pack`,
  `core.fsmonitor`, hooks, a signature program or a clean filter. Every git
  launch now finds git outside the repository, starts it in the filesystem
  root, refuses every transport, and drops the settings and variables that
  start a program.
- **Backend tools are found only outside the analysed repository**
  (rust-analyzer, scip-python, scip-java, scip-typescript, gitleaks); a tool
  found only inside it is reported as refused, not missing. An activated
  virtual environment is still used by scip-python.
- **Analysing a subdirectory keeps the whole repository's programs out**.
- **Not closed, and said so in `SECURITY.md`**: scip-python and scip-java,
  once you turn them on, run the project's own tools; a submodule treats
  what is around it as outside.

### Performance and installation

- **Install `hypergumbo[scip-typescript]` and the indexer** for the
  TypeScript backend; without the indexer it is skipped, and the map's
  `skipped_passes` says why. `--backend scip-typescript` requires it.
- **Install `hypergumbo[scip-java]` and the Coursier launcher** for the Java
  and Kotlin backend, and enable it with `--backend scip-java`,
  `HYPERGUMBO_SCIP_JAVA=1` or `hypergumbo trust-backend scip-java <repo>`
  (never by a config file; a grant is revoked when a build file changes).
- **Choosing overloads by argument costs time**: a jedis survey takes about
  14% longer.
- **The scip-python index run is given 25 minutes**, where it had 15.

### Known limitations

- Scala: the shared pass still prefers an overload that needs no default
  argument, and does not offer an inherited overload beside a type's own.
  `scip-java` does not cover Scala.
- Swift: 81 constructions that an earlier in-file reading bound now reach
  only the type, 57 of them because a typealias of two protocols is not yet
  followed; a String literal passed where an overload takes `Int` beside a
  disfavoured overload binds the `Int` one.
- A call on another call's result is not typed when the callee is in a
  library, has no declared return type (Kotlin `= apply { }`), or returns a
  generic in Java or Kotlin.
- Request data is not seeded in Django class-based views, Flask URL
  variables, FastAPI, aiohttp, Tornado or Starlette.
- A database query method an application declares on its own interface
  (`findByLastName`) is not recognised as I/O.
