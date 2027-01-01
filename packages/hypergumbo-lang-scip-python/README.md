<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# hypergumbo-lang-scip-python

SCIP-backed Python analyzer for hypergumbo, driven by
[scip-python](https://github.com/sourcegraph/scip-python) (pyright).

This optional package is the second fidelity backend (after
`hypergumbo-lang-rust-analyzer`) and the first that **executes nothing** from
the analysed repository: pyright performs static inference only. It runs
*beside* the ast-based `python` analyzer, never instead of it — the two
producers' records for one declaration are folded into one node by the
ADR-0057 merge pass, and every disagreement stays visible in the provenance
slot.

## What it adds, measured

On hypergumbo-core's own 179 source files (2026-09-19, scip-python 0.6.6):
the syntax arm left 4,133 method-call receivers untyped (`obj.method()` with
`obj` of unknown module); scip-python typed **3,973 of them (96.1%)** — 3,840
to the stdlib (`builtins.str`, `dict`, `list`, `pathlib.Path`, `re.Pattern`, …),
96 in-repo, 37 third-party. That module is what `hypergumbo verify-claims`'s
I/O-boundary and taint verdicts key on. The Rust backend measured zero
receivers typed.

## Enabling it

```
hypergumbo install-backend scip-python   # this package, the indexer, and Node.js if you have none
```

It is used on every Python repository from then on. A `scip-python` of your
own on `PATH` comes before the one installed here. To turn it off for one run,
`--backend tree-sitter`; for every run, `HYPERGUMBO_SCIP_PYTHON=0` or

```toml
# $XDG_CONFIG_HOME/hypergumbo/config.toml
[backends]
scip_python = false
```

A repository's own `.hypergumbo.toml` may not carry the key (ADR-0045 ruling
5). Precedence: flag > environment > user config.

scip-python starts `pip` and `python` in the project to list its packages.
Which python that is gets settled first, outside the project, so a version
manager's shim does not let the project pick it. Activate the project's
virtual environment before you run hypergumbo: the calls into its
dependencies are typed only when they are installed there.

`--backend scip-python` with a half missing exits 2 and names the install
command rather than silently falling through.

Already have an index, from CI for example? `--scip-index index.scip` reads it and starts nothing.

## What the translation does with scip-python's output

- Global definitions become `Symbol`s through the shared importer
  (`hypergumbo_core.scip`); scip-python declares no `Document.language` and
  no `SymbolInformation.kind`, so the importer reads the file extension and
  the SCIP descriptor grammar instead.
- Parameter symbols and the per-module `__init__:` declaration are dropped:
  the syntax arm models neither, and a node nothing can pair with is noise.
- References to in-repo definitions become `calls` / `references` edges.
- References to **external** callables (stdlib, third-party) become external
  call edges carrying the receiver's module — `python:pathlib.Path:0-0:glob:unresolved`
  with a structured `dst_ref` — the same shape the syntax arm mints when it
  knows the module, so the two arms are comparable at every call site.

## Recorded fixture

`recorded/sample_project/` is a three-file package and the `index.scip`
scip-python 0.6.6 emitted for it (`metadata.project_root` normalised). Every
cross-backend test reads that recording, never anything derived from the
syntax arm's own output (ADR-0057 §12).
