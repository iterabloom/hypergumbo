<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Release notes — hypergumbo 12.x

This file is the user-facing view of what's in each 12.x release. The
[CHANGELOG.md](../CHANGELOG.md) remains the implementer-facing log
(every Added / Changed / Fixed entry, every internal refactor, every
test pin). When you upgrade, read here first; consult the changelog
if you need the implementation detail behind a given change.

One file exists per major version line. Previous lines:
[11.x](RELEASE-NOTES-11.X.md) · [10.x](RELEASE-NOTES-10.X.md) ·
[9.x](RELEASE-NOTES-9.X.md) · [8.x](RELEASE-NOTES-8.X.md) ·
[7.x](RELEASE-NOTES-7.X.md) · [6.x](RELEASE-NOTES-6.X.md) ·
[5.x](RELEASE-NOTES-5.X.md).

---

## TL;DR

**12.0.0 makes the type-checker backends name library code, adds one for
Go, and keeps a call that was answered apart from one that is still open.**
It is a major release because the behavior map moves answered placeholder
edges out of `edges`, and because one report key and four exit codes
differ from 11.x.

**These things will change a working setup. Act on these:**

1. **An answered call's placeholder leaves `edges`** (`SCHEMA_VERSION`
   0.29.2 → 0.30.1). When a type backend or a linker resolves a call the
   syntax analyzer left open, 11.x kept both edges in `edges`. The
   unresolved one, and the placeholder node only it used, now live in the
   new top-level `superseded_stubs`. Every unresolved edge still in `edges`
   is a call nobody answered. A consumer that counted unresolved edges gets
   a smaller, truer number; one that needs the old view reads both lists.
2. **`verify-claims` report schema 3.4**: `withheld_completeness_grants`
   gives a `count` where it listed `modules`.
3. **A catalogue file with an unknown `provenance:` value is refused**
   (exit 2, naming the file). In 11.x a misspelled `community` was read as
   your own file and trusted in full. Check your overlays' provenance
   lines before upgrading.
4. **Exit codes.** A full disk, a refused write or a read-only file system
   exits 74, and a framework pattern that does not compile exits 2; each
   was an internal error (70). A worker setting that is not a number stops
   the command with exit 2, naming it; it used to drop languages silently
   and exit 0.
   Ctrl-C prints one line and exits 130.
5. **Call counts move where a type backend is installed.** scip-go is used
   whenever it is installed, as scip-python and scip-typescript are. With a
   backend on, a call on a value of a library type names that type as its
   module, so fewer calls read as unknown and `verify-claims` adjudicates
   more modules. A module the I/O catalogue has not read in full withholds
   the all-clear, as any unread module does.
6. **tree-sitter-swift is pinned to exactly 0.7.6.** If you pin it
   yourself to another version, the install will not resolve.

---

## 12.0.0 — 2026-12-28

> A major release. Behavior map `SCHEMA_VERSION` 0.29.2 → 0.30.1;
> `verify-claims` JSON `VERIFY_CLAIMS_SCHEMA_VERSION` 3.3 → 3.4;
> `dead-code-maybe` JSON 0.7.0 → 0.8.0 (additive). `stable_id_scheme` and
> `confidence_model` are unchanged: ids from 11.x stay comparable.

### At a glance

- **A type-checker backend for Go** (`hypergumbo install-backend scip-go`).
  It names the callee of method calls the syntax analyzer could not type.
- **Library calls name their type.** With a backend on, `items.push(x)` is
  `Array.push`, `map.insert(k, v)` is `std::collections::HashMap.insert`,
  `out.println(s)` is `java.io.PrintStream.println`. On zustand with its
  dependencies installed, TypeScript calls with no module fall from 936 to
  308; on ripgrep, Rust's fall from 2,496 to 547 of 9,855.
- **An answered call is counted once.** `verify-claims` no longer reports
  "receiver could not be determined" for a call a backend resolved,
  `dead-code-maybe` no longer keeps alive every method of that name, and
  `explain`, `slice`, `symbols` and the metrics no longer count it twice.
- **The survey says how many calls it could place**, per language:
  `metrics.call_resolution`.
- **Vendored Go code is reached.** A call into a package committed under
  `vendor/` ends at the vendored source. On dnscrypt-proxy, `io-boundaries`
  names 20 untraced dependencies where it named 131.
- **`hypergumbo-social` is in the repository, not in this release.** It
  shares catalogue overlays signed by key. No package is published, and
  installing it means installing from source. Core never imports it and
  makes no network call.

### For `verify-claims` and `io-boundaries` users

- **`new Date()` is a read of the host clock and `new Function(code)` an
  evaluation of source.** `Date.parse` and `Date`'s local-time methods
  (`getHours`, `toLocaleString`) are reads of the host's time zone.
  Expect new `host_info_read` findings in JavaScript and TypeScript, and
  `new Function` under the `code_execution` zone.
- **63 JavaScript built-in types are read in full** (`Array`, `Map`,
  `Promise`, `Date`, the error types, typed arrays, iterators): a call on
  one no longer withholds the all-clear.
- **A community catalogue file can no longer turn a violated claim into a
  confirmed one**, and no text its author chose is printed. A receiver it
  typed keeps a clean verdict qualified (exit 3).
- **A catalogue row can depend on the number of arguments**
  (`requires_argument_count`), in the shipped catalogues and your own
  overlays.
- **Pydantic validators and serializers are no longer dead-code
  candidates.**

### If you script hypergumbo

- The four items under "Act on these" above.
- `meta.callee_token` (where a callee's name is written) is stated by the
  Go, Python, Java, Kotlin and Rust analyzers as well as JavaScript's, and
  on an unresolved JavaScript `new` expression. `meta.answered_lines` says
  which call lines of an edge another edge answered.
- `dead-code-maybe` JSON adds `community_frameworks` and
  `community_frameworks_together`.
- The `frameworks.d`, `dataflow_patterns.d` and `library_signatures.d`
  folders read every file in them; a file names its target by `id:` or
  `language:` as well as by its file name.
- Installed packages can add a `hypergumbo` subcommand through the
  `hypergumbo.commands` entry-point group. Built-in commands always win.

### Security

- **scip-go runs none of the repository's code and downloads nothing**:
  it is started with the module proxy, the checksum database and
  version-control fetches off, the local toolchain only, and cgo off.
- **scip-typescript is started in the repository's root**, where the
  compiler looks for type packages. Its index is still written to a
  scratch directory; nothing is written in the repository.
- **The shipped catalogue data is under the Open Database License
  (ODbL-1.0)**, its entries under the Database Contents License
  (DbCL-1.0). The code stays AGPL-3.0-or-later. LICENSING.md says which
  files are under which.
- The security claims hypergumbo checks on itself cover the unreleased
  `hypergumbo-social`: its three sends or launches are declared zones.

### Known limitations

- With a type backend on, a call on a DOM type (`Element`, `URL`,
  `Worker`), on `Intl` or on a value typed `Function` names a module the
  catalogue has not read in full, and withholds `verify-claims`'
  all-clear. On rxjs 6.7% and on vite 8.4% of the calls a backend
  completed name such a DOM type.
- No Rust standard-library type is granted as read in full yet.
- `new Date(text)` on a string without an offset reads the time zone and
  is not reported; nor is `Date()` called without `new`.
- Some Go calls into `vendor/` still end at a placeholder: a function
  declared only in a generated file, or once per platform file.
- scip-typescript finds type packages at the repository's root only, not
  in a nested project's own `node_modules`.
