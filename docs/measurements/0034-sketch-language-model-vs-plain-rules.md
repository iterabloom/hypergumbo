<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Measurement 0034: Whether a language model picks better text for the sketch than plain rules

**Status:** Complete
**Date:** 2027-01-01
**Instrument:** `~/hypergumbo_lab_notebook/language_model_keep_or_remove_01012027/` — `design.md` (the decision rule, written before any result), `collect.py` and `plain_arm.py` (the two arms' texts), `judge_pack.py` (shuffled, unlabelled pairs), `facts.py` (the count of facts), `score.py` and `scores.txt`, `judge1/` and `judge2/` (what each reader saw and answered).
**Tracker:** `WI-katun`

## Frame

Machine-readable per ADR-0048 §A3.

- unit: **one text for one repository**: the project description, or the
  Configuration section, as `sketch` prints it.
- allocation: SAMPLE of 30 repositories, drawn from the local clones after
  setting aside the 27 that had been read while the plain rules were improved.
- seed: 33 for the draw (`repositories.txt`). The order of the two texts in
  each pair is shuffled; the key is `judge_key.json`.
- language_scope: none of the texts depends on source code. All 30 READMEs are
  in English.
- cohort: bubblewrap, caddy, diamond-types, diesel, firejail,
  go-grpc-middleware, gocryptfs, gradle, grype, gvisor, jedis, just, knex,
  lazygit, loro, mini-redis, mobx, nats-server, netty, pydantic-core, rage,
  reqwest, restic, rxjs, sops, sqlalchemy, tokenizers, viper, watermill, zstd.
- claim_set: none. No claim is adjudicated.
- analyzer_sha: the model arm is dev as of 2027-01-01, before `fd2d593f5`; the
  plain arm is the rules of `f290605cf` as frozen before the 30 were read.
- rubric: two readers (Opus sub-agents) each see the README or the manifests
  and two unlabelled texts, and answer "A is better", "B is better" or "no
  real difference". For a description they also say whether it tells a
  stranger what the project is.

## Question

`sketch` loaded a language model (unixcoder) for two texts: the project
description, and lines added to the Configuration section. Are they better than
what plain rules give, by enough to pay for the model?

The rule, fixed first: the model stays for a text only if **both** readers
prefer it in at least 10 more of the 30 repositories than they prefer the
plain rules. For the Configuration text it must also show at least 20% more of
the facts.

## Result

| Which text is better? | Plain rules | Model | No difference |
|---|---|---|---|
| Description (reader 1 / reader 2) | 14 / 15 | 5 / 4 | 11 / 11 |
| Configuration (reader 1 / reader 2) | 22 / 22 | 6 / 6 | 2 / 2 |

The readers agreed on 29 of 30 descriptions and 28 of 30 Configuration texts.
Both said the plain description tells a stranger what the project is in 26 of
30, and the model's in 18 of 30.

| | Plain rules | Model |
|---|---|---|
| Facts shown, of 288 (name, versions, licence, dependencies, test and build commands) | 287 | 78 |
| Configuration text, mean tokens | 141 | 256 |
| Time for the 30 repositories | 6 s | 464 s |

Most of the gap in facts is dependencies: 195 of 195 against 9. A small survey
peaked at 1,410 to 1,750 MB with the model, and at about 950 MB with its
libraries loaded and no weights.

**Decision.** By the rule neither text keeps the model. The owner approved the
removal: `710a4b58a` takes out the model, its libraries, `install-embeddings`,
`uninstall-embeddings` and the `[embeddings]` extra.

## What this does not show

- **The plain rules were improved first and the model's version was not.** This
  compares new rules alone with the old rules and the model. Whether the model
  adds anything on top of the new rules was not tested.
- The two readers are language models of one family, so they are not
  independent of each other.
- The design also asked what the added lines push out of a whole sketch. That
  part was answered by the size of the Configuration text, not by comparing
  whole sketches.
- The plain texts were collected twice, before anybody read them: the first
  run still held model lines in the Configuration text, because the model was
  installed.

Three gaps found in the pairs the plain rules lost were closed afterwards
(`fd2d593f5`) and are not in the numbers: a title that is itself the
description, an announcement box with its own heading, and commands in a
`justfile`. Still weaker than the model's text: a Makefile's less usual
targets, and commands that exist only in a sub-folder.

## When to ask again

If a text the sketch prints is found to be poor in a way that plain rules
cannot fix. The comparison to run then is new rules against new rules plus a
model, on repositories not listed here.
