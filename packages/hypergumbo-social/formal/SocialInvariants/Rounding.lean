/-
SPDX-License-Identifier: AGPL-3.0-or-later

A rounded count never hides a lost true finding, and a rule that passes a
rounded record passes every exact record the rounding could stand for.

What is modelled, and where it is in the code:

* `edges`, `bucket`: `hypergumbo_social.evidence._EDGES` and `bucket`. A
  count is carried as a range `[low, high]`; the last range has no high end.
* `exact`: the form a record at the sanitized or full level carries, `[n, n]`.
* `lostATrueFinding`: `policy._lost_a_true_finding`, which reads the LOW end
  of `true_findings_lost`. It is what the veto and `contradicts` ask.
* `Limits`, `withinLimits`: the count tests of `policy.passes`. A lower limit
  reads the low end of a range, an upper limit the high end, and a range with
  no high end fails every upper limit.

Not modelled: the tests of `policy.passes` that do not read a count (method,
executed, disclosure level, conclusion, other author). Rounding does not
change what they read.
-/

namespace SocialInvariants

/-- The high ends of the ranges, in order (`evidence._EDGES`). -/
def edges : List Nat :=
  [0, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000, 10000]

/-- A count as a record carries it. `high = none` is "no high end". -/
structure Range where
  low : Nat
  high : Option Nat
  deriving DecidableEq, Repr

/-- `evidence.bucket`, from a given low end: the first edge that is not below
`n` closes the range; past the last edge the range has no high end. -/
def bucketFrom (n low : Nat) : List Nat → Range
  | [] => ⟨low, none⟩
  | edge :: rest => if n ≤ edge then ⟨low, some edge⟩ else bucketFrom n (edge + 1) rest

/-- `evidence.bucket`. -/
def bucket (n : Nat) : Range := bucketFrom n 0 edges

/-- An exact count, `[n, n]`. -/
def exact (n : Nat) : Range := ⟨n, some n⟩

/-- `v` is a value the range allows. -/
def Range.allows (r : Range) (v : Nat) : Prop :=
  r.low ≤ v ∧ ∀ h, r.high = some h → v ≤ h

/-- `policy._lost_a_true_finding`, on the range of `true_findings_lost`. -/
def lostATrueFinding (lost : Range) : Bool := decide (1 ≤ lost.low)

/-! ### The code's ranges, checked by evaluation -/

example : bucket 0 = ⟨0, some 0⟩ := by decide
example : bucket 1 = ⟨1, some 2⟩ := by decide
example : bucket 2 = ⟨1, some 2⟩ := by decide
example : bucket 3 = ⟨3, some 5⟩ := by decide
example : bucket 19 = ⟨11, some 20⟩ := by decide
example : bucket 10000 = ⟨5001, some 10000⟩ := by decide
example : bucket 10001 = ⟨10001, none⟩ := by decide

/-! ### A count is inside its own range -/

theorem bucketFrom_allows (n : Nat) :
    ∀ (es : List Nat) (low : Nat), low ≤ n → (bucketFrom n low es).allows n := by
  intro es
  induction es with
  | nil =>
    intro low h
    exact ⟨h, by intro _ hh; simp [bucketFrom] at hh⟩
  | cons e rest ih =>
    intro low h
    unfold bucketFrom
    split
    · next hle =>
      refine ⟨h, ?_⟩
      intro hi hh
      have : e = hi := by simpa using hh
      omega
    · next hgt => exact ih (e + 1) (by omega)

/-- A count is a value its range allows. -/
theorem bucket_allows (n : Nat) : (bucket n).allows n :=
  bucketFrom_allows n edges 0 (Nat.zero_le n)

/-! ### Zero is a range of its own -/

/-- The low end of a range is the low end the walk started from, or one past
an edge. -/
theorem bucketFrom_low (n : Nat) :
    ∀ (es : List Nat) (low : Nat),
      (bucketFrom n low es).low = low ∨ 1 ≤ (bucketFrom n low es).low := by
  intro es
  induction es with
  | nil => intro low; exact Or.inl rfl
  | cons e rest ih =>
    intro low
    unfold bucketFrom
    split
    · exact Or.inl rfl
    · rcases ih (e + 1) with h | h
      · exact Or.inr (by omega)
      · exact Or.inr h

/-- Only zero is carried with a low end of zero. -/
theorem bucket_low_eq_zero_iff (n : Nat) : (bucket n).low = 0 ↔ n = 0 := by
  constructor
  · intro h
    by_cases hn : n = 0
    · exact hn
    · exfalso
      have step : bucket n = bucketFrom n 1 edges.tail := by
        show bucketFrom n 0 edges = _
        simp [edges, bucketFrom, hn]
      rcases bucketFrom_low n edges.tail 1 with h1 | h1 <;> rw [← step] at h1 <;> omega
  · intro h
    subst h
    decide

/-- **A rounded count never hides a lost true finding.** The test the veto
and `contradicts` make gives the same answer on the rounded count as on the
exact one, whatever the count. -/
theorem rounding_never_hides_a_lost_true_finding (n : Nat) :
    lostATrueFinding (bucket n) = lostATrueFinding (exact n) := by
  have hzero := bucket_low_eq_zero_iff n
  have hin := (bucket_allows n).1
  by_cases hn : n = 0
  · subst hn; decide
  · have h1 : 1 ≤ (bucket n).low := by
      rcases Nat.eq_zero_or_pos (bucket n).low with h | h
      · exact absurd (hzero.mp h) hn
      · exact h
    have h2 : 1 ≤ n := by omega
    simp [lostATrueFinding, exact, h1, h2]

/-- And the other way: a rounded record never reports a loss that was not
there. -/
theorem rounding_never_invents_a_lost_true_finding :
    lostATrueFinding (bucket 0) = false := by decide

/-! ### A rule passes a rounded record only where it passes every exact one -/

/-- The three counts a rule reads. -/
structure Counts where
  removed : Range
  added : Range
  lost : Range

/-- The count limits of one rule (`policy.Rule`): `removed_at_least`,
`max_true_findings_lost`, and `max_added`, which may be absent. -/
structure Limits where
  removedAtLeast : Nat
  maxLost : Nat
  maxAdded : Option Nat

/-- An upper limit is tested against the high end; no high end fails it. -/
def atMost (r : Range) (limit : Nat) : Bool :=
  match r.high with
  | none => false
  | some h => decide (h ≤ limit)

/-- The count tests of `policy.passes`. -/
def withinLimits (l : Limits) (c : Counts) : Bool :=
  decide (l.removedAtLeast ≤ c.removed.low)
    && atMost c.lost l.maxLost
    && (match l.maxAdded with
        | none => true
        | some m => atMost c.added m)

theorem atMost_exact_of_allows {r : Range} {limit v : Nat}
    (h : atMost r limit = true) (hv : r.allows v) : atMost (exact v) limit = true := by
  unfold atMost at h
  split at h
  · simp at h
  · next hi hhigh =>
    have : v ≤ hi := hv.2 hi hhigh
    have : hi ≤ limit := by simpa using h
    simp [atMost, exact]
    omega

/-- **A rule that passes ranges passes every value the ranges allow.** -/
theorem withinLimits_of_allowed (l : Limits) (c : Counts)
    (h : withinLimits l c = true) (removed added lost : Nat)
    (hr : c.removed.allows removed) (ha : c.added.allows added) (hl : c.lost.allows lost) :
    withinLimits l ⟨exact removed, exact added, exact lost⟩ = true := by
  unfold withinLimits at h ⊢
  simp only [Bool.and_eq_true, decide_eq_true_eq] at h ⊢
  obtain ⟨⟨h1, h2⟩, h3⟩ := h
  refine ⟨⟨?_, atMost_exact_of_allows h2 hl⟩, ?_⟩
  · have := hr.1
    simp [exact]
    omega
  · cases hm : l.maxAdded with
    | none => rfl
    | some m =>
      rw [hm] at h3
      exact atMost_exact_of_allows h3 ha

/-- **A rounded record passes only where the exact record would have.** The
rounded form of any three counts passes a rule's limits only if the exact
form of the same counts does. -/
theorem rounded_passes_only_where_exact_passes (l : Limits) (removed added lost : Nat)
    (h : withinLimits l ⟨bucket removed, bucket added, bucket lost⟩ = true) :
    withinLimits l ⟨exact removed, exact added, exact lost⟩ = true :=
  withinLimits_of_allowed l _ h removed added lost
    (bucket_allows removed) (bucket_allows added) (bucket_allows lost)

/-- The reading is conservative, not exact: three lost findings pass a limit
of three when stated exactly, and fail it when rounded to `[3, 5]`. So the
theorem above has no converse, and the model is not empty of failing cases. -/
example :
    withinLimits ⟨0, 3, none⟩ ⟨exact 0, exact 0, exact 3⟩ = true
      ∧ withinLimits ⟨0, 3, none⟩ ⟨bucket 0, bucket 0, bucket 3⟩ = false := by decide

/-- Past the last edge no upper limit is met, however large. -/
theorem no_upper_limit_past_the_last_edge (limit : Nat) :
    atMost (bucket 10001) limit = false := by
  have : bucket 10001 = ⟨10001, none⟩ := by decide
  simp [this, atMost]

end SocialInvariants
