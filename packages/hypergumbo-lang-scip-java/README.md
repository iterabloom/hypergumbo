<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# hypergumbo-lang-scip-java

SCIP-backed Java and Kotlin analyzer for hypergumbo, driven by
[scip-java](https://github.com/scip-code/scip-java) (javac and kotlinc with
a compiler plugin attached).

This optional package is the fourth fidelity backend and the second, after
rust-analyzer, that **executes the analysed repository's code**:
scip-java indexes a project by running its own Maven or Gradle build. The
build's scripts, the plugins it declares and the build tool its wrapper
names all run as you, and the build downloads what it declares. It runs
*beside* the tree-sitter `java` and `kotlin` analyzers, never instead of
them; the two producers' records for one declaration are folded into one
node by the ADR-0057 merge pass.

## What it adds, measured

Two repositories, each surveyed twice with the same flags
(`survey --no-sketch-fan-out --no-handler-slices`), once with
`--backend scip-java` and once without; JDK 21, scip-java 0.14.2, warm
Maven and Gradle caches.

| | jedis (Java, Maven) | okhttp (Kotlin and Java, Gradle) |
|---|---|---|
| scip-java records | 20,641 | 11,940 |
| folded into a syntax record | 20,639 | 10,712 |
| index-only | 2 | 1,228 |
| `calls` edges added | 11,911 | 14,142 |
| `references` edges added | 61,076 | 27,720 |
| `implements` / `extends` added | 7,954 / 291 | 1,515 / 121 |
| edges whose (source, target, type) is gone | 22 | 142 |
| wall time without / with | 2:46 / 2:15 | 1:23 / 3:47 |

The `implements` and `references` rows were taken with a shared SCIP
importer that typed a method implementing another as `implements` and
emitted a `references` edge beside it from the same relationship. Each such
relationship is now one `overrides` edge; these two rows have not been
measured again.

Most other removed edges are the same edge on another line: the syntax
arm's call edge sits on the statement's first line, scip-java's on the
callee's name. Wall times are single runs on a shared machine, not
benchmarks (jedis ran faster with the backend than without).

On okhttp one Gradle task fails under Gradle 9.6.1
(`:okcurl:scipPrintDependencies`); the index is aggregated from what
compiled (672 files), and the failure is a warning on the run. Of the
1,228 index-only records, 358 were Kotlin primary constructors, which the
Kotlin syntax arm did not model at the time of that run (it emits them
now, and the two fold where scip-java's definition lies within the
parameter list's lines); 129 are companion objects; most of the
rest are declarations the syntax arm did not produce at all (191 in
`URLConnectionTest.kt`, 134 in `CacheTest.kt`) and explicit property
accessors (`get() = ...`).

Constructions reach a constructor: Kotlin call edges to a constructor
went from 0 to 1,689 on okhttp, Java's from 0 to 5,251 on jedis (the
syntax arms' `calls` to the class stay). `call.execute()` on a `val call
= client.newCall(..)` resolves: edges into `Call.execute` went from 263 to
504, and from 0 to 69 call sites in `CallTest.kt`.

A sample of 30 added call edges per repository, read against the source:
jedis 28 right, 1 wrong (an annotation element, `@A(value = ..)`), 1
unclear (a method reference, `X::getMember`); okhttp 28 right, 2 unclear
(a property read and a property assignment, each an edge to its accessor).

## What it does not do

- **It reads only what the build compiles.** A source set the build does
  not compile on this machine (an Android variant without an SDK, a module
  the build skips or fails) is not in the index. A build that fails after
  some modules compiled yields the index of those: scip-java itself writes
  none then, so the shards they left are joined with `scip-java aggregate`,
  and the failure is a warning on the run.
- **A call into the JDK, the Kotlin standard library or a dependency names
  the type that declares the member, not the receiver's type.**
  `fileWriter.write(s)` is an edge to `java.io.Writer.write`. Where the
  built-in analyzer read the declaration `FileWriter fileWriter` and named
  `java.io.FileWriter`, both edges are in the survey. Not measured on a
  repository: the two recorded samples hold six such calls, one of them
  named differently by the two (`shapes.add(..)` on a `List` field
  initialised with an `ArrayList`).
- **A library call the source does not write by the callee's name is not
  an edge**: a Kotlin operator (`a * b`), a property read through its
  getter (`file.name`). A reference to a library type, field or annotation
  is not an edge either.
- **Scala is not claimed.** scip-java indexes Scala through sbt or a Scala
  compiler plugin; no Scala index has been recorded or measured here.
- **A Kotlin data class's generated `copy`** stays a record of its own that
  the syntax arm does not hold (its Definition sits on the parameter list,
  not on a declaration's name).
- **A class with no declared constructor** has no constructor record:
  `Registry()` is a reference to the class `Registry`, not a call.

## Enabling it

```
hypergumbo install-backend scip-java                # a JDK too, if you have none
```

On a repository with a Maven or Gradle build hypergumbo then asks before it
runs that build. `--backend scip-java` is a yes for one run, and without a
terminal it is needed. By hand, where `install-backend` has no download for
your system:

```
# a JDK 17+ on PATH or in JAVA_HOME, then the launcher (never --standalone:
# a standalone launcher cannot index Kotlin):
coursier bootstrap org.scip-code:scip-java:0.14.2 \
  --main org.scip_code.scip_java.ScipJava -o "$HOME/.local/bin/scip-java"
scip-java --version                                 # the first run fetches its jars
pip install hypergumbo-lang-scip-java               # this wrapper
hypergumbo survey . --backend scip-java             # one run
```

Maven or Gradle must be on `PATH` unless the repository has its wrapper.

There is no config-file switch: a `.hypergumbo.toml` in the analysed
repository must never be able to start its build. Durably, for one
repository, grant it:

```
hypergumbo trust-backend scip-java /path/to/repo
```

A change to any build file anywhere in the repository revokes the grant:
every `pom.xml`, every `*.gradle` / `*.gradle.kts` script (subprojects'
included), anything under `buildSrc/`, `build-logic/` or a directory a
settings script names with `includeBuild("...")`, `gradle/*.versions.toml`,
`gradle.properties`, `gradle/wrapper/*`, `gradlew(.bat)`, `mvnw(.cmd)` and
anything under `.mvn/`. A file appearing, disappearing or moving counts.
The walk does not enter `.git`, `build`, `target`, `.gradle`, `.kotlin` or
`node_modules` at any depth (what a build writes changes on every run) and
does not follow symlinked directories. It does not apply `.gitignore`: an
ignored file the build reads still runs. Still unwatched: an included build
outside the repository or named through a variable, `~/.gradle/init.d` and
the other build-tool caches, and the dependencies the build downloads.
`HYPERGUMBO_SCIP_JAVA=1`
is the environment spelling (for every repository); `--backend tree-sitter`
turns every backend off for one run. Precedence: flag > environment
> grant.

Already have an index, from CI for example? `--scip-index index.scip` reads it and runs no build,
so it asks nothing and needs no grant.

## What it runs

The build at the repository root chooses the tool (`pom.xml`: Maven;
`build.gradle(.kts)` or `settings.gradle(.kts)`: Gradle; both: Maven, and
the run says so). Maven runs `clean test-compile -DskipTests`, so no test
phase is reached whatever the build's own properties say. Gradle runs
scip-java's own goals (`clean scipPrintDependencies scipCompileAll`, which
compile the test sources too) with `--continue`. Both begin with `clean`,
so the build's output directories in the repository are deleted and
rebuilt. The index and scip-java's semanticdb files go to a scratch
directory hypergumbo owns.

A JVM does not read `https_proxy`: when it is set, the proxy is passed to
every JVM of the build as `JAVA_TOOL_OPTIONS` system properties and, for
Maven, as a global settings file in the scratch directory.

A proxy that re-signs HTTPS also needs its certificate in a truststore,
and that stays manual: hypergumbo does not make or name one. A JVM reads
no system CA bundle, so copy the JDK's, add the proxy's CA, and name the
copy in `JAVA_TOOL_OPTIONS` (the install steps print this when a proxy is
set):

```
cp "$JAVA_HOME/lib/security/cacerts" "$HOME/.local/share/hypergumbo-cacerts"
keytool -importcert -noprompt -alias proxy-ca -file PROXY-CA.pem \
  -keystore "$HOME/.local/share/hypergumbo-cacerts" -storepass changeit
export JAVA_TOOL_OPTIONS="-Djavax.net.ssl.trustStore=$HOME/.local/share/hypergumbo-cacerts -Djavax.net.ssl.trustStorePassword=changeit"
```

The proxy properties hypergumbo adds are appended to the `JAVA_TOOL_OPTIONS`
you set.
