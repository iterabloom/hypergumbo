<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# hypergumbo-lang-scip-go

SCIP-backed Go analyzer for hypergumbo, driven by
[scip-go](https://github.com/scip-code/scip-go), which type-checks a module
with the Go toolchain's own package loader.

This optional package is a type-checker backend for Go. It runs *beside* the
tree-sitter `go` analyzer, never instead of it: the two producers' records for
one declaration are folded into one node by the ADR-0057 merge pass, and every
disagreement stays visible in the provenance slot. It **executes nothing**
from the analysed repository.

## What it adds, measured

On 21 Go repositories (2026-12-27, scip-go 0.2.10, Go 1.27.5, each
repository's dependencies in the module cache), of 243,840 calls the syntax
analyzer left 46,438 (19.0%) with a callee it could not place. With this
backend, 13,735 of 249,313 (5.5%).

| repository | calls | unknown, syntax analyzer alone | unknown, with scip-go |
|---|---:|---:|---:|
| nats-server | 77,789 | 20,628 (26.5%) | 1,115 (1.4%) |
| lazygit | 45,525 | 10,691 (23.5%) | 6,518 (13.1%) |
| dnscrypt-proxy | 27,075 | 4,379 (16.2%) | 4,038 (14.9%) |
| restic | 15,089 | 1,505 (10.0%) | 217 (1.4%) |
| pgx | 13,050 | 1,222 (9.4%) | 90 (0.7%) |
| grype | 11,837 | 1,401 (11.8%) | 218 (1.8%) |
| caddy | 10,619 | 1,335 (12.6%) | 108 (1.0%) |
| cosign | 8,942 | 1,055 (11.8%) | 222 (2.5%) |
| watermill | 5,133 | 456 (8.9%) | 110 (2.1%) |
| act | 4,697 | 803 (17.1%) | 71 (1.5%) |
| gocryptfs | 4,447 | 379 (8.5%) | 35 (0.8%) |
| sops | 3,304 | 316 (9.6%) | 47 (1.4%) |
| fx | 2,714 | 302 (11.1%) | 63 (2.3%) |
| go-grpc-middleware | 2,494 | 637 (25.5%) | 184 (7.3%) |
| go-sqlite3 | 2,237 | 601 (26.9%) | 571 (25.5%) |
| glfw | 1,920 | 74 (3.9%) | 74 (3.9%) |
| age | 1,738 | 86 (4.9%) | 16 (0.9%) |
| viper | 1,437 | 48 (3.3%) | 6 (0.4%) |
| logrus | 1,355 | 98 (7.2%) | 13 (1.0%) |
| c-for-go | 1,286 | 275 (21.4%) | 7 (0.5%) |
| wire | 1,152 | 147 (12.8%) | 12 (1.0%) |

The four that move least show the limits below: dnscrypt-proxy and lazygit
keep their dependencies in a `vendor` directory, which the syntax analyzer
reads as part of the tree and scip-go does not index; glfw and go-sqlite3
are bindings to C libraries, written in files that import `"C"`.

A call counts as unknown when the map can name neither a declaration in the
repository nor the package or type the callee belongs to: a method called on
a receiver whose type the syntax analyzer could not work out. The type
checker knows the receiver's type.

## Enabling it

```
hypergumbo install-backend scip-go   # this package, scip-go, and a Go toolchain if you have none
```

It is used on every repository with a `go.mod` from then on. A `scip-go` and a
`go` of your own on `PATH` come before the ones installed here; scip-go needs
Go 1.26 or newer. To turn it off for one run, `--backend tree-sitter`; for
every run, `HYPERGUMBO_SCIP_GO=0` or

```toml
# $XDG_CONFIG_HOME/hypergumbo/config.toml
[backends]
scip_go = false
```

A repository's own `.hypergumbo.toml` may not carry the key (ADR-0045 ruling
3). Precedence: flag > environment > user config.

`--backend scip-go` with a half missing exits 2 and names the install command
instead of silently falling through.

Already have an index, from CI for example? `--scip-index index.scip` reads it and starts neither
`scip-go` nor `go`.

## What runs, and what does not

scip-go is run once for each `go.mod` of the repository, from a scratch
directory, and starts `go list` in the module. hypergumbo sets the Go
toolchain's environment for that run so that it only reads:

| setting | what it rules out |
|---|---|
| `GOPROXY=off`, `GOSUMDB=off`, `GONOPROXY=none`, `GOVCS=*:off` | downloading a module, through the proxy or straight from a version-control host |
| `GOTOOLCHAIN=local` | downloading another Go version because `go.mod` asks for one |
| `CGO_ENABLED=0` | starting a C compiler or `pkg-config` on the repository's files |
| `GOFLAGS=-buildvcs=false` (yours is not passed on) | starting `git` in the repository; a `-mod=mod` of yours rewriting `go.mod` |
| `GOWORK=off` | rewriting `go.work.sum` |
| `GOCACHE` under hypergumbo's cache directory | writing to your Go build cache |

Nothing is written into the repository. The first run compiles the standard
library for its type information (about ten seconds and 110 MB in
`$XDG_CACHE_HOME/hypergumbo/go-build`); later runs reuse it. The folder grows
with every dependency compiled (2.4 GB after the 21 repositories above). Go
removes what it has not used for five days, and `hypergumbo cache-clear`
removes all of it.

**Dependencies are typed only when they are already on your machine**: in
your Go module cache, or in the module's `vendor` directory. They are there
once you have built or tested the project. With a dependency missing, the
calls into it stay as the syntax analyzer left them, and everything the
module itself and the standard library declare is still typed.

The runs of one repository share thirty minutes; modules not started by then
are left out and named in a warning, as is a module that cannot be loaded.

## What the translation does with scip-go's output

- Global definitions become `Symbol`s through the shared importer
  (`hypergumbo_core.scip`). The one symbol scip-go gives each package is
  dropped: the syntax analyzer models no package.
- The methods an interface lists are methods, and a call through the
  interface is a `calls` edge to them.
- A callee the repository does not define keeps what declares it, on the id
  the Go analyzer itself uses when it knows the receiver:
  `go:os:0-0:Open` for a function, `go:os/exec.Cmd:0-0:Run` for a method.
  That name is what `hypergumbo verify-claims`'s I/O-boundary and taint
  verdicts key on.
- A method of an outside interface (`io.Writer.Write`) is written in the
  index like a field. It is a call where the source calls it, which is read
  from the source text.
- A repository with several modules gets one index: paths are made relative
  to the repository root, and a reference from one module of the tree to
  another ends at that module's own source.

## What it does not see

- Methods of the built-in `error` (`err.Error()`): scip-go writes no symbol
  for them.
- A promoted method names the type that declares it, not the type it was
  called on: `t.Fatalf` on a `*testing.T` is `testing.common.Fatalf`.
- Files the Go toolchain leaves out of the build on your machine: another
  operating system's, and files that import `"C"`.
- The packages under a module's `vendor` directory. They are used to type
  the module's own code, and are not indexed themselves.
- Modules that reach each other only through a `go.work`: each is indexed by
  itself.
- A tree with Go files and no `go.mod`.
