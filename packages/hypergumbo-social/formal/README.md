<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# A Lean model of three invariants

Three things `hypergumbo-social` promises are stated here in Lean 4 and
proved, so that they hold for every input and not only for the inputs a test
drew. The property tests beside the code stay: they run the real code, which
this model does not.

## What is proved

| Invariant | Theorem | File |
|---|---|---|
| A rounded count never hides a lost true finding. | `rounding_never_hides_a_lost_true_finding` | `SocialInvariants/Rounding.lean` |
| A rule that passes a rounded record passes every exact record the rounding could stand for. | `rounded_passes_only_where_exact_passes`, `withinLimits_of_allowed` | `SocialInvariants/Rounding.lean` |
| A refused key changes nothing a reader sees: `pull` admits what it would if the refused keys had signed nothing. | `a_refused_key_changes_nothing`, `nothing_refused_is_admitted` | `SocialInvariants/Refused.lean` |
| A community row never makes a verdict cleaner, for any rows from any tiers in any order. | `community_rows_never_make_a_verdict_cleaner` | `SocialInvariants/Tiers.lean` |

Each file opens with what it models and where that is in the code.

## What is not proved

A model is a second description of the code, written by hand. Lean checks
that the theorems follow from the model. It does not check that the model
describes the code.

- **Rounding** is close to the code: `bucket` and the count tests of
  `policy.passes` are a few lines each, and the model has the same edges and
  the same comparisons.
- **Refused keys** models `policy.decide` and the walk of `pull.install` as
  far as what is admitted. What a policy, a follow list or a rule says about
  a record is left open, so the theorem covers every one of them. The files
  `pull` writes and removes are not modelled.
- **Community rows** proves the rule of ADR-0061 ruling 2, not core's
  application of it: *if* a community row contributes its adding half only,
  *then* no verdict gets cleaner. That core treats every key of every family
  that way is sampled by
  `packages/hypergumbo-core/tests/test_community_rows_never_clean_a_verdict.py`
  and proved nowhere.

## How the model is kept about this code

Two tests in `packages/hypergumbo-social/tests/test_formal_model.py`, which
need no Lean:

1. **The model's lists are the code's.** The 1-2-5 edges, every key path a
   shared file may carry (`fields.FIELDS`, flattened), the boundaries and the
   verdict order are read from the Lean text and compared with the code. A
   key added to the allowlist fails the test until the list in `Tiers.lean`
   has it. That is the moment to ask whether the key gives a row a new way to
   remove a finding.
2. **The text here is the text Lean accepted.** `CHECKED.json` holds the Lean
   version, the SHA-256 of every file of the model and the axioms each
   theorem rests on. The files must match it.

## Checking it

CI has no Lean. The check is run where Lean is installed:

```
scripts/check-formal-model            # build, audit, compare with CHECKED.json
scripts/check-formal-model --write    # ... and write CHECKED.json
```

It needs `lake` from the Lean release `lean-toolchain` names (4.37.1), on
`PATH` or named by `--lake` or `HYPERGUMBO_LAKE`. The model depends on nothing
outside Lean's own library, and the build downloads nothing. The script
refuses another Lean version, any warning, the words `sorry`,
`native_decide` and `axiom`, and any theorem that rests on more than Lean's
three standard axioms.

## When the code changes

- A key is added to or taken from `fields.FIELDS`: change the list in
  `Tiers.lean`, run the script with `--write`, commit both.
- `bucket`, `policy.passes`, `policy.decide` or the walk of `pull.install`
  changes: no test says so. Read the file that models it, change it to
  match, and prove the theorems again. If one no longer holds, the change
  broke the invariant or the invariant has to be restated; either is worth
  knowing before the change merges.
