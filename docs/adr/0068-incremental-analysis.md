<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ADR-0068: Incremental Analysis, Proved Against a Full Run at Three Levels

Status: Proposed
Date: 2026-12-16
Related: WI-kukor (per-file first-pass cache), WI-madut and WI-zagij (wont_do under the 2026-08-17 ruling; this ADR would supersede them), WI-juvar, WI-zukib, WI-vopod (determinism), INV-pamum (repo fingerprint scheme), WI-bibal (stored graph rows), WI-kazig (deleted-module case)

## Context

The spec lists "no incremental analysis daemon (full re-analysis is
acceptable)" as a non-goal (§2) and its roadmap calls incremental analysis
"not on roadmap, 18+ month effort". Since then three things changed:

1. **A cold survey of this repository costs minutes** (562.7 s on
   2026-12-13, after WI-hobov), and smart-test needs a graph of the tree under
   test to select tests. The stored graph rows of WI-bibal let a graph of an
   older tree answer, but smart-test refuses that graph whenever a file was
   added that nothing else in the change mentions, and then pays a full
   analysis.
2. **An external study (December 2026)** built a file-level graph updater
   outside hypergumbo. It answered every file query the same way as a full
   rebuild on 12 real changes in Flask, chi and Express, in seconds where the
   rebuild took minutes. On a six-step stress sequence it dropped a test file
   when a module was deleted, until the files importing each edited module
   were re-analysed too. Its full edge sets matched a rebuild in only 3 of 12
   cases.
3. **`survey --reproducible` exists** (WI-sazap), so two surveys can be
   compared byte for byte, and the selection index keeps graphs as rows.

What a file's output depends on is wider than its own bytes. The plan
"Plan: incremental call graph updates for HyperGumbo" (2026-12-16) lists the
dependencies read in the code: source roots computed from the whole tree,
other files' bytes read during resolution, last-write-wins global tables,
the cross-file agreement rule on parameter hints (a dependency from caller to
callee), name-based resolution in every tree-sitter analyzer, about 65
linkers of which most match across files, and whole-graph post-processing.
Node ids carry line numbers, so inserting a line changes the id of every node
below it and of every edge pointing there.

## Decision

Incremental analysis is allowed, on three conditions, and the spec's
non-goal is narrowed to a resident daemon.

1. **An oracle comes first and judges every step.** Reuse is compared with a
   full run at three levels (`hypergumbo_core/incremental_oracle.py`):
   **L0** the bytes of two `--reproducible` surveys, **L1** the node and edge
   sets keyed by identity, **L2** the files the reverse walk names for every
   file as a seed. (These are the oracle's levels, not the
   `reproducibility_context.level` of a survey.) Each consumer is gated on the
   level it needs: anything that stands in for the survey file needs L0;
   slice, taint and centrality need L1; smart-test selection and navigation
   need L2. `scripts/incremental-oracle full` measures full against full,
   because if two full runs disagree no cache can be proved against them.

2. **Two tracks, built in this order.**
   - **Track A, the graph updater** (`hypergumbo_core/incremental.py`). It
     patches a stored graph for a change: it re-analyses the changed Python
     files, the files that import them (through re-exporting `__init__`
     modules) and the modules they import as context, replaces the rows those
     files own, and keeps every other row, re-pointing kept edges whose
     target moved within an edited file by a location-free key (path, name,
     kind, occurrence). It is proved at L2 and refuses, with a reason, any
     change it cannot bound: a manifest (`pyproject.toml`, `setup.cfg`, a
     `setup.py` outside any package), an added or deleted `__init__.py`, or
     any other file an analyzer reads that is not Python, except Markdown,
     whose file yields nodes and edges from itself alone and is redone by
     itself. A refusal means a full analysis, never an empty answer. When an
     update would redo half the tree's Python files or more it surveys the
     tree whole, since the subset would cost as much. Its gate, L2 on history
     replay, is `scripts/incremental-oracle incremental --history`.
   - **Track B, exact incremental surveys** (byte-identical to a full run).
     It needs the analyzer's second pass, the linkers and the post-processing
     made incremental through recorded reads (the plan's sections 5.3 to
     5.7). It is not built by this ADR. Its first step, WI-kukor's per-file
     first-pass cache, is built behind `HYPERGUMBO_PY_PASS1_CACHE` and is
     byte-identical to a run without it on `hypergumbo-tracker` (L0).
     Measured there: parsing is about 0.6 s of an 8 s first pass, and the
     first pass about a third of a 24 s Python pass, the second pass and the
     whole-repository indexes the rest; a warm run's Python pass took 19 to
     22 s against 24 to 28 s without the cache (three runs each). Most of
     the Python pass's time is `ast.walk` re-walking each module from many
     helpers (about half of a profiled run), which is a cold-run cost no
     cache removes; `hypergumbo_core.ast_walk.walk_module` now walks each
     module once and hands every helper the same nodes, which took the
     Python pass from 22 to 24 s to 16 to 18 s there with the same output.
     Its second step records the second pass's reads
     (`hypergumbo_core.recorded_reads`): each file's cross-file tables are
     wrapped, every lookup is kept with a fingerprint of its answer (located,
     and location-free with spans and line numbers dropped), and replaying
     the lookups against a later run's tables says whether the file's edges
     can have changed. A recorded survey of `hypergumbo-tracker` is
     byte-identical to a plain one. Two tables are read whole by most files
     (the interprocedural parameter types by 137 of 139, the import table by
     91). Those were emptiness guards (`x or {}`); emptiness and size are now
     reads of their own, and no file reads another file's table whole.
     Replayed over ten commits (step 4's measurement), the recorded reads
     never missed a file whose edges changed. Compared with locations, a
     comment-only commit touching 8 files reached 82 (75 with really changed
     edges, all through moved line numbers); compared without locations,
     with a key that named a moved node re-pointed at its new id, it reached
     only its own 8. So exact reuse (step 9) pays only once stored edges are
     re-pointed the same way, which is what it does.
     Step 9 is built behind `HYPERGUMBO_PY_PASS2_CACHE`: a file's edges are
     reused as stored when its bytes and every recorded read are unchanged,
     reused with moved nodes' ids re-pointed (and their edge ids minted
     again) when the reads match once locations are dropped, and redone
     otherwise. Its gate, L0 on history replay with the cache carried from
     commit to commit, held on all eleven commits replayed.
     A survey of an unchanged tree took 28 to 30 s against 37 to 39 s; when
     about 70 files are reused with re-pointed ids it saves nothing yet,
     because a re-pointed reuse replays every read and fingerprints each
     answer, which costs about what the pass does.
     Step 11 starts with the fingerprint post-pass, the one whole-graph step
     whose result depends only on a file's bytes and a span: behind
     `HYPERGUMBO_FINGERPRINT_CACHE` it keeps, per file's bytes under the
     analyzer identity, every span's fingerprint, and reads them back on a
     later run. On `hypergumbo-tracker` the post-pass took 0.2 to 0.3 s
     against 2.6 s, and the surveys were byte-identical to plain ones, on
     the tree and over replayed commits. The linkers' shared masked source
     text (`read_masked_source`) is kept the same way behind
     `HYPERGUMBO_MASKED_TEXT_CACHE`, by the text, its language and the
     masking options: on the same tree the linker phase took 2.3 to 2.6 s
     against 3.5 s, with byte-identical surveys. Then the linkers, one at a
     time, each split into a per-file extraction kept by the file's text
     (`hypergumbo_core.kept_extract`, behind
     `HYPERGUMBO_LINKER_EXTRACT_CACHE`) and a match over the whole graph
     that runs every time. The subprocess linker, the slowest left on a
     warm run, is the first: with both caches the linker phase took 1.2 to
     1.3 s against 3.6 s, with byte-identical surveys. Every other linker
     still runs whole.

3. **The cache key names every input.** The repository fingerprint covers
   every file that can change the output, not an allowlist of 18 source
   extensions, under a new scheme name (`hypergumbo-repofp-v4`, which also
   settles INV-pamum); the analyzer identity includes the Python version,
   because `ast.parse` and `ast.unparse` depend on it.

State is kept on disk (the selection index's graph rows, extended with node
ids so a graph can be updated from its rows alone). No resident process is
started. Python first; every other language is re-analysed whole (Track A:
refused) until its own purity and reuse work is done.

## Consequences

- smart-test can update the stored graph instead of paying a full analysis
  when a file is added, once the updater has been shown equal at L2 on the
  oracle's scripted tiers and on history replay. Until then it is opt-in:
  `scripts/coverage-select graph-update` patches the newest usable graph,
  and `graph-select --update-added` patches it only when an added file
  would otherwise stop the selection (exit 5). The patched graph is stored
  as a graph of its own that names the one it came from.
- Determinism becomes a requirement with a test: a linker priority group's
  members all read the graph as it stood before the group (WI-zukib), and
  `HYPERGUMBO_MAX_WORKERS` lets the oracle vary the thread count.
- Every future change to Python import resolution has to keep the updater's
  dependency rule sound (importers and re-export chains), or extend it. The
  oracle's adversarial fixtures are where that shows.
- Track B carries a permanent tax on analyzer work (every table read in pass
  2 recorded) and is a separate decision.

## Alternatives considered

- **Keep full re-analysis only.** Every added file costs a cold survey in
  smart-test; the study's measurements show that dominates the workflow.
- **A per-file first-pass cache alone (WI-kukor).** Saves at most about 67 s
  of a 563 s cold survey here and leaves the linkers and pass 2 whole.
- **A resident daemon holding the graph in memory.** Faster for tiny edits
  (the study spent 7.3 of 9.4 s loading the old JSON map) but a new kind of
  process to keep correct; left to a later decision.
