/-
SPDX-License-Identifier: AGPL-3.0-or-later

The theorems the model is kept for, and the axioms each rests on.
`scripts/check-formal-model` runs this file after the build and refuses any
axiom outside Lean's three standard ones (`propext`, `Classical.choice`,
`Quot.sound`): a `sorry` would show here as `sorryAx`.
-/
import SocialInvariants
open SocialInvariants

#print axioms bucket_allows
#print axioms bucket_low_eq_zero_iff
#print axioms rounding_never_hides_a_lost_true_finding
#print axioms withinLimits_of_allowed
#print axioms rounded_passes_only_where_exact_passes
#print axioms no_upper_limit_past_the_last_edge
#print axioms refused_keys_take_no_part_in_the_decision
#print axioms a_refused_key_changes_nothing
#print axioms nothing_refused_is_admitted
#print axioms a_community_row_never_makes_a_verdict_cleaner
#print axioms an_unopted_in_repo_row_never_makes_a_verdict_cleaner
#print axioms community_rows_never_make_a_verdict_cleaner
