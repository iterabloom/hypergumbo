<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ADR-0068: `hypergumbo split-suggest` — Proposing How To Split One Long File, For The Reader

Status: Withdrawn (2026-12-24, owner decision; accepted 2026-12-23, never released)

**What it decided.** One subcommand, `hypergumbo split-suggest FILE`, that read a survey and
proposed parts for one long file: Louvain over the resolved same-file edges, a facade and a base
for hubs, cycles between parts reported and never merged, move costs per definition.

**Why it was withdrawn.** A blinded trial asked whether the proposal helps a coding agent make a
long file more reader-friendly. On five files in four languages (Python twice, Rust, Java,
TypeScript; 1,381 to 16,193 lines), workers given the proposal built layouts no nearer to it than
workers given nothing (adjusted Rand index 0.3 to 0.5 against the proposal in every arm, 0.8 to
1.0 between the workers' own layouts), were preferred in 13 of 24 judgments on the four smaller
files and in 0 of 6 against workers given nothing on the largest, and spent the same effort.
Neither the part-size floor nor a finer Louvain resolution brought the proposal to what the
workers built.

**What a successor would need.** The one thing the workers used was a repository-wide fact: which
names tests replace on the module. A tool for splitting a file would start from what a move breaks
(names patched on the module, gates keyed on the file's name, load-time links), not from a
grouping.

The command, its package and its tests are on branch `jgstern-agent/feat/split-suggest-archive`.
The decision as it stood: `git show 16cd30e35:docs/adr/0068-split-suggest.md`.
