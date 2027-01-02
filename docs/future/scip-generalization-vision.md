<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Type-checker backends: how they are built, and which could come next

A type-checker backend runs another project's indexer and adds what it says to
the built-in analyzer's map. The indexer writes
[SCIP](https://github.com/sourcegraph/scip), a protobuf format for what each
name in a repository refers to. Five ship:

| Indexer | Languages | Runs the repository's code? |
|---|---|---|
| rust-analyzer | Rust | yes: build scripts and proc macros |
| scip-java | Java, Kotlin | yes: the Maven or Gradle build |
| scip-python | Python | no |
| scip-typescript | TypeScript, JavaScript | no |
| scip-go | Go | no |

Each runs beside the built-in analyzer of its language, never instead of it,
and the two are merged record by record (ADR-0057). Without the indexer the
built-in analyzer's map is what the user gets.

## What is shared, and what a new backend brings

| Part | Where | For each backend |
|---|---|---|
| Names, switch, install steps, memory figure, whether it runs the repository's code | one `TypeBackend` in `hypergumbo_core.type_backends` | one entry |
| Every list of backends in core (`--backend`, `install-backend`, the results-cache key, the question before code is run, ...) | made from those entries | nothing |
| Whether it runs, the scratch directory, what each failure is called, what a skip says | `hypergumbo_core.backend_runner.run_backend` | nothing |
| Reading the index into symbols and edges | `hypergumbo_core.scip` | what its tool's output needs beyond that |
| Starting the indexer | a `hypergumbo-lang-*` package | the command, its environment, which projects to give it |
| What the launch may touch | one wrapper in `hypergumbo_core.safety_zones` | one wrapper, because it is a claim of its own |
| Pairing its records with the built-in analyzer's | `merge=MergeAnchor(...)` on both registrations | the name key and the span role |

`hypergumbo-core/tests/test_a_backend_from_its_description.py` adds a backend
that does not exist, from an entry and a package of a few lines, and surveys a
repository with it. `tests/test_every_type_backend.py` runs the same checks over
every recorded index of every package, so a new package is checked by having a
recording.

## Trying an indexer before writing a backend

`hypergumbo survey REPO --trial-scip-index FILE` reads an index from a tool that
has no backend and adds its calls to the map, so their number and their
correctness can be judged first. What such a tool leaves out decides most of a
new backend's work:

* **the extent of each function.** Without it a call cannot be given to the
  function it is made in. Neither scip-dotnet nor scip-clang writes it.
* **the kind of each symbol.** scip-dotnet and scip-clang leave it unset.
* **the position encoding.** Unset means the columns have to be known to be
  bytes or UTF-16 units.

The trial mode takes the first two from the built-in analyzer's record at the
same place, and a backend for such a tool can do the same.

## What trials showed

Calls added to the built-in map, and the reading of a sample of 77 of them
against the source (all 77 were real calls):

| Indexer | Repository | Calls added |
|---|---|---|
| scip-dotnet | IoTSharp | 16% |
| scip-dotnet | the `cartservice` of a demo shop | 1 call |
| scip-clang | libzmq | 26% |
| scip-clang | zstd | 10% |
| scip-clang | an ESP32 firmware | 11% |

* **C# (scip-dotnet).** Needs the packages restored first, which runs the
  project's own build files. It misses calls of generic methods.
* **C and C++ (scip-clang).** Needs a compile database. Making one can run the
  project's build, and indexing starts the compilers the database names. It
  misses functions declared `extern "C"` and everything not compiled on the
  machine.

Both are worth building. Both can run the repository's code, so both ask first:
`RunsCode` in the description, with `only_where_found` where only some
repositories would have code run.

## Not tried

* **Scala.** scip-java reads it through sbt or Gradle. The Java and Kotlin
  backend does not claim it.
* **Ruby (scip-ruby).** Types come from Sorbet, so a repository without Sorbet
  signatures gains little.
* **PHP, Dart, Swift.** No indexer was examined.

## Limits that hold for every backend

* A reference to a library or a dependency is not an edge to a symbol of the
  map, only a call that names the library's function.
* Code that the indexer does not compile on this machine (another platform's
  files, a module that does not build) is not in the index. The built-in
  analyzer still reads it.
* A name made by a macro or an annotation processor is in the index only when
  the indexer expands it.
