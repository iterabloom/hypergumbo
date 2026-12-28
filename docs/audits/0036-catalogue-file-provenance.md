<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# 0036 — A catalogue file's `provenance:` line: who wrote it, whether the reader trusts it, and whether its rows add or replace, under one word

```yaml
kind: concept_leak_pairs
date: 2026-12-27
pinned_tree: 382d681eb
trigger: the cadence reminder (274 commits against a threshold of 72); the owner asked for the audit and left the suspicion to the agent, which chose the line that the week's work on shared catalogue files leaned on hardest (a `vouched` value, a vouch command, type tokens, withdrawals)
outcome: confirmed (the line is asked five questions; two reproduced defects follow from it, one of them reached by doing what hypergumbo's own messages advise; the word `community` names two different authors; a third value and every misspelling fail open)
reviewed_against: [ADR-0061, ADR-0069]
owner_rulings: none
filed: [INV-morid, INV-pogub, WI-homar, WI-ravol]
referenced: []
```

## Suspicion

A catalogue file's `provenance:` line says three unrelated things at once: who wrote the file, whether
the reader stands behind it, and what the loader does with its rows.

Falsifiable: refuted if every reader of the line asked one question, or if the answers to the several
questions always moved together. Neither held.

## Method

An Opus sub-agent inventoried every site under `packages/*/src` that decides something from the line,
from where a file sits, or from a pull's file name, with the deciding line quoted (kept in the lab
notebook, `concept_audit_catalogue_file_provenance_12272026/inventory.md`). The orchestrator then
re-ran the findings that carry a verdict below, on dev 382d681eb with scratch XDG homes, a fresh
process per case: the frameworks loader on a one-pattern Flask file under each value of the line,
and `social vouched` and `social unvouch` on a file whose line was deleted. What is marked "read" was
not run. No `verify-claims` run was made: effects on a verdict are read from source.

## Inventory (dev 382d681eb)

Values of the line: `builtin`, `community`, `vouched` (`yaml_catalogs.py:326`, `:327`, `:354`), and no
line. Each predicate compares with its one word exactly.

| What decides | Sites | Questions it answers |
|---|---:|---|
| the line itself (`declares_builtin`, `declares_community`, `declares_vouched` and 11 wrappers) | 50 | TRUST, MERGE, PRINT, ACTIVATION |
| where the file sits (shipped, the user's channel, in the repository, named by a flag or a claims file) | 20 | TRUST, LABEL |
| a pull's file name (`00-social--<8 hex>--<8 hex>.yaml`) or the locked list | 26 | LIFECYCLE |
| a stamp derived from the line (`unvouched`, `user_supplied`, ...) | 28 | TRUST, PRINT |

The five questions: **TRUST** (may the rows count as examined, grant completeness, make a verdict
cleaner), **MERGE** (do the rows add to other rows or replace them, for frameworks a whole
definition), **PRINT** (may text or names of the file appear in output), **ACTIVATION** (may a file
for a framework hypergumbo does not ship switch itself on by package use), **LIFECYCLE** (may a pull
or an author's withdrawal overwrite or remove the file).

What each kind of file gets today:

| File | TRUST | MERGE (frameworks) | PRINT | ACTIVATION | LIFECYCLE |
|---|---|---|---|---|---|
| shipped, `builtin` | yes | the base | free | n/a | none |
| shipped, `community` | no | is the definition | free | n/a | none |
| channel, pulled, `community` | no | adds | withheld | yes | refreshed, removed |
| channel, pulled, `vouched` | yes | adds | free | **no** | kept, removed on withdrawal unless locked |
| channel, pulled, line deleted by hand | yes | **replaces** | free | no | as `vouched`; the social commands call it `community` |
| channel, the reader's own, no line | yes | replaces | free | no | untouched |
| channel, `comunity` or `builtin` | **yes** | **replaces** | free | no | by name |

## The four tests

| Pair | 1 derivable | 2 apex/peer | 3 construct vs relationship | 4 mechanism vs category | Verdict |
|---|---|---|---|---|---|
| P1 `community` on a shipped file x `community` on a channel file | yes: from where the file sits | yes: one word for "third-party rows this repository reviewed and ships" and for "a stranger's rows" | no | no | DOCUMENT, by way of P5's one resolver |
| P2 `vouched` x no line | yes: that the file came from someone else is in its name | no | no | yes: the line says HOW a file came to be trusted, in the field that says WHO answers for it, and the one loader that tells the two apart is asking a third thing (add or replace) | DEPRECATE the reading "no line means a definition the reader wrote" for a pulled file |
| P3 a known value x any other value | no | no | no | no: an enumeration that is never checked | DEPRECATE (refuse an unknown value) |
| P4 `community` as "withhold trust" x `community` as "may switch on by package use" | no | no | yes: one is about the rows, the other about how the file relates to a package | no | DEPRECATE the second reading of the word |
| P5 the line x where the file sits x the file's name | partly | no | no | yes: three mechanisms each carry part of one category, a file's tier | DOCUMENT with one resolver (an axis declaration; the owner's to rule) |
| P6 the word "provenance" for this line x its 17 other uses in the code base | no | no | no | no | KEEP WITH A TRIGGER |

**P1.** A shipped `community` file is rows from a third party that went through this repository's
review: its names print, and for frameworks it is the whole definition. A channel `community` file is
a stranger's: names become tokens, a refusal quotes nothing, rows that could state text are dropped.
Readers tell the two apart by place, each in its own way (20 sites). No defect was found in how they
do it; the cost is that the rule lives in 20 places.

**P2.** Reproduced. With a one-pattern Flask file in `frameworks.d` under a pull's name:

| the file's line | Flask patterns loaded |
|---|---:|
| no file | 31 |
| `provenance: community` | 32 |
| `provenance: vouched` | 32 |
| line deleted by hand | **1** |

Deleting the line is what hypergumbo's messages tell the reader to do to vouch for a file
(`framework_patterns.py:1607` "delete its `provenance: community` line: it is then yours", and ten
more places in `verify_claims.py`, `commands/io_catalogs.py`, `cli_parser.py`, `catalogues_doc.py`
and `security_docs/VERIFY-CLAIMS-SCOPE.md`). For a pulled frameworks file it discards the shipped
definition. The social commands then disagree with core about the same file: `social vouched` lists it
as `community`, `social unvouch` answers "is a community file already; nothing changed", core labels
it `yours`. INV-morid.

**P3.** Reproduced for frameworks, read for the other six families. `provenance: comunity` and
`provenance: builtin` on a channel file both load as the reader's own (1 pattern in the table's
terms), with no refusal and no warning. Only the exact word `community` withholds trust, and no
loader checks the value of the key it allows. The line whose whole job is to withhold trust fails
open on a typing error. A pulled file cannot carry such a value (pull rewrites the line); a file
copied in by hand can, and `init-catalogs` copies community overlays into the channel to be edited.
INV-pogub.

**P4.** Read, and run once by the inventory's sub-agent. `community_package_definitions` lists the
channel files that `declares_community`; a file for an unshipped framework that the reader vouched
for, whole or by rows, is no longer listed, so package use no longer switches it on. More trust,
less effect. WI-homar.

**P5.** One function already turns place and line into a tier (`builtin`, `community`, `yours`,
`in_repo`; `verify_claims.py:2792-2809`), for the report's label only. The loaders each decide
again, and where they would meet a case no file exercises today, they disagree: a shipped file with
no line is built-in to function summaries and the catalogue guide, community to taint and the
report, and refused by the I/O overlay loader, while the docstring of `declares_builtin` calls its
rule "THE ONE RULE FOR A SHIPPED FILE". hypergumbo-social's field list allows `builtin` and
`community` and refuses `vouched`, under a comment that core knows two words. Two readers of an
unparseable file answer opposite ways (`experiment.declares_community`: not community;
`pull._still_community`: community). A resolver every loader calls, with a test that fails on a
direct read of the key, is an axis declaration in ADR-0024's sense and is put to the owner.
WI-ravol.

**P6.** The word also names which pass produced a record, where a confidence number came from, how a
receiver's type was found, and fourteen more things; each has a field name of its own (`origin`,
`confidence_source`, ...) and no reader was found that takes one for another.
*Trigger:* a second key spelled `provenance` in a file or an output a user writes or parses.

## Silent bugs found

| # | What | Evidence | Item |
|---|---|---|---|
| 1 | deleting the line of a pulled frameworks file replaces the shipped definition | run: Flask 31 -> 1 | INV-morid |
| 2 | the social commands and core disagree on a pulled file with no line | run: `social vouched` says `community`; `unvouch` changes nothing | INV-morid |
| 3 | a misspelled or foreign value is trusted as the reader's own | run for frameworks (`comunity`, `builtin`: 1 pattern); read for the rest | INV-pogub |
| 4 | vouching stops activation by package use | read; run once by the sub-agent | WI-homar |
| 5 | a shipped file with no line would be read three ways | read; no such file exists and a test keeps it so | WI-ravol |
| 6 | `fields.py` allows two of core's three words | read | WI-ravol |

## Not checked

- Whether the shipped community value-flow file (`taint_value_flow/gecko_ipc.yaml`), whose rows say
  what checks a value, can make a verdict cleaner.
- Any effect on a `verify-claims` verdict by running it.
- Whether a pulled file's own label can reach the message `validate_taint_flow_vocabulary` prints
  for an unknown label.
- A provenance value that is not a string.
- That a community file named with a flag is dropped under `--no-default-overlays` although named
  (reported by the inventory at `commands/io_catalogs.py:300`; not re-read).
- Scripts and tests outside `packages/*/src`.

## Self-test

- Every value of the line was listed, with the unknown-value case run.
- Each verdict names the test that fired.
- Each silent bug has a file and line or a run, and an item.
- The KEEP verdict has a written trigger.
