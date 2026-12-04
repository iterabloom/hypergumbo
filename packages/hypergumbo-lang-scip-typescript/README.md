<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# hypergumbo-lang-scip-typescript

SCIP-backed TypeScript and JavaScript analyzer for hypergumbo, driven by
[scip-typescript](https://github.com/sourcegraph/scip-typescript) (the
TypeScript compiler).

This optional package is the third opt-in fidelity backend and the second
that **executes nothing** from the analysed repository: the compiler reads
source and `tsconfig.json` files and infers. It runs *beside* the
tree-sitter `javascript` analyzer, never instead of it. The two producers'
records for one declaration are folded into one node by the ADR-0057 merge
pass, and every disagreement stays visible in the provenance slot.

## What it adds, measured

Two trees without `node_modules`, scip-typescript 0.4.0, a survey with the
backend against the same survey without (2026-12-04):

| | hocuspocus (143 TS files) | nest (1,655 TS files) |
|---|---|---|
| declarations both analyzers hold | 947 | 6,999 |
| declarations only the index holds | 62 | 870 |
| `calls` edges added | 179 | 1,720 |
| `references` edges added | 1,449 | 9,633 |
| `implements` edges added | 90 | 833 |
| edges of the plain survey no longer present | 0 | 44 |
| time | 12.1 s (11.5 s without) | 53 s (47 s without) |

The 44 are a name-matching linker's: with a second holder of the name in
the graph (an interface method the syntax analyzer does not model) it no
longer binds, for example, `Object.assign(...)` to the repository's one
`assign` method. 43 of the 44 were such bindings.

## What it does not do

- **A call is credited to the innermost declaration the index models.**
  The index has no symbol for an anonymous callback or an object-literal
  method, and none with an extent for an accessor, so a call inside one is
  credited to the enclosing method, function or class, and a call in
  top-level code to nothing. The syntax analyzer's own edge for that call
  (from the callback, unresolved) stays as it is. Measured on the same two
  trees before this package was built: the compiler names an in-repository
  target at up to 1,181 and 7,593 calls the syntax analyzer leaves
  unresolved, and at only 185 and 1,875 of them do the two analyzers agree
  on the caller.
- **Only edges between two declarations of the repository are kept.** A
  call into the TypeScript library or a dependency is not an edge.
- **No `node_modules` is installed for you.** Without it everything that
  flows from a dependency's types is `any` to the compiler.
- **Vue and Svelte files are not read**, and neither is a file over one
  megabyte (the indexer's own limit).

## Enabling it

```
npm install -g --prefix "$HOME/.local" @sourcegraph/scip-typescript@0.4.0   # the producer (Node 18+), into ~/.local/bin
pipx install 'hypergumbo[scip-typescript]'                                  # this wrapper
hypergumbo survey . --backend scip-typescript                               # one run
```

hypergumbo finds `scip-typescript` on `PATH` only. A run that cannot find it
prints the install steps for that machine, including Node.js and the `PATH`
lines when those are missing. 0.4.0 is the version the recorded fixture was
produced with, and the newest that runs on Node.js 20.

Durably, as a preference in either ADR-0045 config tier (allowed because the
backend executes nothing):

```toml
# $XDG_CONFIG_HOME/hypergumbo/config.toml  or  <repo>/.hypergumbo.toml
[backends]
scip_typescript = true
```

`HYPERGUMBO_SCIP_TYPESCRIPT=1` is the environment spelling; `--backend
tree-sitter` turns every opt-in backend off for one run. Precedence: flag >
environment > project config > user config.

## What is indexed

Every `tsconfig.json` of the repository is a project (and a `jsconfig.json`
where its directory has no `tsconfig.json`), so path aliases and compiler
options are the repository's own. Files of the syntax analyzer that no
project includes (plain JavaScript beside a TypeScript project, a
repository with no config at all) are indexed through a project hypergumbo
writes in its own scratch directory. Nothing is written into the
repository. The indexer's `--yarn-workspaces` and `--pnpm-workspaces` flags,
which run `yarn` and `pnpm` in the project, and `--infer-tsconfig`, which
writes a `tsconfig.json` into it, are never passed.

One `tsconfig.json` the compiler cannot parse fails a run of the indexer;
the projects are then indexed one at a time and the failing one is named in
a warning and on the run's record.
