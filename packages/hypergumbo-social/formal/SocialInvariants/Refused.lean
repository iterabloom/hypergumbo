/-
SPDX-License-Identifier: AGPL-3.0-or-later

A refused key changes nothing a reader sees: `pull` admits exactly what it
would admit if the refused keys had signed nothing at all.

What is modelled, and where it is in the code:

* `refusedBy`: `pull.is_refused`. The keys of a record are its author, the
  person who answers for it, and every principal of its delegation chain; it
  is refused when one of them is.
* `decide`: `policy.decide`. Evidence counts when it comes from one of the
  reader's evidence keys and no refused key signed it. Assertions are walked
  in order; one is chosen by the first rule, in order, that is not vetoed and
  that some record about it passes, unless its hash is already chosen, no
  record is about it, or a refused key signed it.
* `admitted`: the walk of `pull.install`, as far as `report.admitted`. An
  assertion a refused key signed is passed over first; then one is admitted
  when its signer is followed, or its hash is adopted or decided and not yet
  placed; a withdrawn one is admitted by nothing.

What the reader's lists and policy say about a record is left open (`Reader`):
the theorems hold for every policy, every follow list, every set of adopted
hashes and every way a record can pass a rule.

Not modelled: the files `pull` writes and removes, the report's text, and the
step before `decide` that leaves out evidence its signer withdrew.
-/

namespace SocialInvariants

/-- What `pull` and the policy read of an assertion (`A`) and of an evidence
record (`R`). Every field is a question the code asks; none is constrained. -/
structure Reader (Key Hash A R Rule : Type) where
  /-- The keys `pull.is_refused` looks at, for an assertion. -/
  keysOfAssertion : A → List Key
  /-- The same, for an evidence record. -/
  keysOfRecord : R → List Key
  /-- An assertion's hash. -/
  sha : A → Hash
  /-- The hash of the assertion a record is about. -/
  subject : R → Hash
  /-- `Policy.counts_evidence_from`: the record's signer, or the person it
  answers to, is one of the reader's evidence keys. -/
  counted : R → Bool
  /-- `policy._lost_a_true_finding`. -/
  lost : R → Bool
  /-- The policy's rules, in the file's order. -/
  rules : List Rule
  /-- A rule's `veto_true_findings_lost`. -/
  veto : Rule → Bool
  /-- `policy.passes`. -/
  passes : Rule → R → A → Bool
  /-- `pull.is_followed`. -/
  followed : A → Bool
  /-- The hash is in the reader's adopted list. -/
  adopted : Hash → Bool
  /-- The assertion's author withdrew it. -/
  withdrawn : A → Bool

variable {Key Hash A R Rule : Type} [BEq Hash]

/-- `pull.is_refused`, given the record's keys. -/
def refusedBy (refused : Key → Bool) (keys : List Key) : Bool := keys.any refused

/-- A reader who refuses nobody. -/
def nobody : Key → Bool := fun _ => false

/-- The rule that admits an assertion, with the record that passed it: the
first rule, in order, that is not vetoed and that some record passes. -/
def firstAdmitting (w : Reader Key Hash A R Rule) (records : List R) (a : A) :
    Nat → List Rule → Option (Nat × R)
  | _, [] => none
  | number, rule :: rest =>
    if w.veto rule && records.any w.lost then
      firstAdmitting w records a (number + 1) rest
    else
      match records.find? (fun r => w.passes rule r a) with
      | some hit => some (number, hit)
      | none => firstAdmitting w records a (number + 1) rest

/-- One assertion of `policy.decide`'s walk. -/
def decideStep (w : Reader Key Hash A R Rule) (refused : Key → Bool) (counted : List R)
    (chosen : List (Hash × Nat × R)) (a : A) : List (Hash × Nat × R) :=
  let records := counted.filter (fun r => w.subject r == w.sha a)
  if chosen.any (fun c => c.1 == w.sha a) || records.isEmpty
      || refusedBy refused (w.keysOfAssertion a) then
    chosen
  else
    match firstAdmitting w records a 1 w.rules with
    | none => chosen
    | some hit => chosen ++ [(w.sha a, hit)]

/-- The evidence that counts: from an evidence key, and signed by no refused key. -/
def countedEvidence (w : Reader Key Hash A R Rule) (refused : Key → Bool)
    (evidence : List R) : List R :=
  evidence.filter (fun r => w.counted r && !refusedBy refused (w.keysOfRecord r))

/-- `policy.decide`: each hash the policy admits, with the rule's number and
the record that passed it. -/
def decide (w : Reader Key Hash A R Rule) (refused : Key → Bool)
    (assertions : List A) (evidence : List R) : List (Hash × Nat × R) :=
  assertions.foldl (decideStep w refused (countedEvidence w refused evidence)) []

/-- One assertion of `pull.install`'s walk. The state is the hashes placed so
far and the assertions admitted so far. -/
def admitStep (w : Reader Key Hash A R Rule) (refused : Key → Bool) (extra : Hash → Bool)
    (state : List Hash × List A) (a : A) : List Hash × List A :=
  if refusedBy refused (w.keysOfAssertion a) then state
  else if !w.followed a && (!extra (w.sha a) || state.1.contains (w.sha a)) then state
  else if w.withdrawn a then state
  else (w.sha a :: state.1, state.2 ++ [a])

/-- What `pull` admits: the assertions of followed keys, and those whose hash
the reader adopted or the policy decided, once each. -/
def admitted (w : Reader Key Hash A R Rule) (refused : Key → Bool)
    (assertions : List A) (evidence : List R) : List A :=
  let decided := decide w refused assertions evidence
  let extra := fun h => w.adopted h || decided.any (fun c => c.1 == h)
  (assertions.foldl (admitStep w refused extra) ([], [])).2

/-- The assertions no refused key signed. -/
def unrefusedAssertions (w : Reader Key Hash A R Rule) (refused : Key → Bool)
    (assertions : List A) : List A :=
  assertions.filter (fun a => !refusedBy refused (w.keysOfAssertion a))

/-- The evidence no refused key signed. -/
def unrefusedEvidence (w : Reader Key Hash A R Rule) (refused : Key → Bool)
    (evidence : List R) : List R :=
  evidence.filter (fun r => !refusedBy refused (w.keysOfRecord r))

/-! ### Proofs -/

theorem refusedBy_nobody (keys : List Key) : refusedBy nobody keys = false := by
  simp [refusedBy, nobody]

omit [BEq Hash] in
/-- The evidence that counts is the same in both worlds. -/
theorem countedEvidence_unrefused (w : Reader Key Hash A R Rule) (refused : Key → Bool)
    (evidence : List R) :
    countedEvidence w nobody (unrefusedEvidence w refused evidence)
      = countedEvidence w refused evidence := by
  unfold countedEvidence unrefusedEvidence
  rw [List.filter_filter]
  apply List.filter_congr
  intro r _
  cases refusedBy refused (w.keysOfRecord r) <;> simp [refusedBy_nobody]

theorem decideStep_refused (w : Reader Key Hash A R Rule) (refused : Key → Bool)
    (counted : List R) (chosen : List (Hash × Nat × R)) (a : A)
    (h : refusedBy refused (w.keysOfAssertion a) = true) :
    decideStep w refused counted chosen a = chosen := by
  simp [decideStep, h]

theorem decideStep_unrefused (w : Reader Key Hash A R Rule) (refused : Key → Bool)
    (counted : List R) (chosen : List (Hash × Nat × R)) (a : A)
    (h : refusedBy refused (w.keysOfAssertion a) = false) :
    decideStep w refused counted chosen a = decideStep w nobody counted chosen a := by
  unfold decideStep
  simp only [h, refusedBy_nobody]

theorem foldl_decideStep (w : Reader Key Hash A R Rule) (refused : Key → Bool)
    (counted : List R) :
    ∀ (assertions : List A) (chosen : List (Hash × Nat × R)),
      assertions.foldl (decideStep w refused counted) chosen
        = (unrefusedAssertions w refused assertions).foldl
            (decideStep w nobody counted) chosen := by
  intro assertions
  induction assertions with
  | nil => intro chosen; rfl
  | cons a rest ih =>
    intro chosen
    unfold unrefusedAssertions at ih ⊢
    cases h : refusedBy refused (w.keysOfAssertion a) with
    | true =>
      simp [h, decideStep_refused w refused counted chosen a h, ih]
    | false =>
      simp [h, decideStep_unrefused w refused counted chosen a h, ih]

/-- **A refused key takes no part in what the policy decides.** With any
policy, any assertions and any evidence, the decision is the one made in a
world where the refused keys signed nothing and nobody is refused. -/
theorem refused_keys_take_no_part_in_the_decision (w : Reader Key Hash A R Rule)
    (refused : Key → Bool) (assertions : List A) (evidence : List R) :
    decide w refused assertions evidence
      = decide w nobody (unrefusedAssertions w refused assertions)
          (unrefusedEvidence w refused evidence) := by
  unfold decide
  rw [countedEvidence_unrefused]
  exact foldl_decideStep w refused _ assertions []

theorem admitStep_refused (w : Reader Key Hash A R Rule) (refused : Key → Bool)
    (extra : Hash → Bool) (state : List Hash × List A) (a : A)
    (h : refusedBy refused (w.keysOfAssertion a) = true) :
    admitStep w refused extra state a = state := by
  simp [admitStep, h]

theorem admitStep_unrefused (w : Reader Key Hash A R Rule) (refused : Key → Bool)
    (extra : Hash → Bool) (state : List Hash × List A) (a : A)
    (h : refusedBy refused (w.keysOfAssertion a) = false) :
    admitStep w refused extra state a = admitStep w nobody extra state a := by
  unfold admitStep
  simp only [h, refusedBy_nobody]

theorem foldl_admitStep (w : Reader Key Hash A R Rule) (refused : Key → Bool)
    (extra : Hash → Bool) :
    ∀ (assertions : List A) (state : List Hash × List A),
      assertions.foldl (admitStep w refused extra) state
        = (unrefusedAssertions w refused assertions).foldl
            (admitStep w nobody extra) state := by
  intro assertions
  induction assertions with
  | nil => intro state; rfl
  | cons a rest ih =>
    intro state
    unfold unrefusedAssertions at ih ⊢
    cases h : refusedBy refused (w.keysOfAssertion a) with
    | true =>
      simp [h, admitStep_refused w refused extra state a h, ih]
    | false =>
      simp [h, admitStep_unrefused w refused extra state a h, ih]

/-- **A refused key changes nothing a reader sees.** With any follow list,
any adopted hashes, any policy, any assertions and any evidence, `pull`
admits exactly what it admits in a world where the refused keys signed
nothing and nobody is refused: not as authors, not as witnesses whose record
admits an assertion, not as witnesses whose record vetoes one, and not
through an agent that answers to a refused person. -/
theorem a_refused_key_changes_nothing (w : Reader Key Hash A R Rule)
    (refused : Key → Bool) (assertions : List A) (evidence : List R) :
    admitted w refused assertions evidence
      = admitted w nobody (unrefusedAssertions w refused assertions)
          (unrefusedEvidence w refused evidence) := by
  unfold admitted
  rw [← refused_keys_take_no_part_in_the_decision]
  simp only []
  rw [foldl_admitStep]

/-- A step of the walk admits the assertion in hand or nothing. -/
theorem admitStep_snd (w : Reader Key Hash A R Rule) (refused : Key → Bool)
    (extra : Hash → Bool) (state : List Hash × List A) (b : A) :
    (admitStep w refused extra state b).2 = state.2
      ∨ (admitStep w refused extra state b).2 = state.2 ++ [b] := by
  unfold admitStep
  split
  · exact Or.inl rfl
  · split
    · exact Or.inl rfl
    · split
      · exact Or.inl rfl
      · exact Or.inr rfl

/-- The walk admits only assertions it was given. -/
theorem mem_foldl_admitStep (w : Reader Key Hash A R Rule) (refused : Key → Bool)
    (extra : Hash → Bool) :
    ∀ (assertions : List A) (state : List Hash × List A) (a : A),
      a ∈ (assertions.foldl (admitStep w refused extra) state).2 →
        a ∈ state.2 ∨ a ∈ assertions := by
  intro assertions
  induction assertions with
  | nil => intro state a h; exact Or.inl h
  | cons b rest ih =>
    intro state a h
    rw [List.foldl_cons] at h
    rcases ih _ a h with h1 | h1
    · rcases admitStep_snd w refused extra state b with h2 | h2
      · rw [h2] at h1
        exact Or.inl h1
      · rw [h2] at h1
        rcases List.mem_append.mp h1 with h3 | h3
        · exact Or.inl h3
        · have : a = b := by simpa using h3
          exact Or.inr (by simp [this])
    · exact Or.inr (List.mem_cons_of_mem b h1)

/-- **Nothing a refused key signed is admitted**, whoever follows that key
and whatever the reader adopted or the policy would decide. -/
theorem nothing_refused_is_admitted (w : Reader Key Hash A R Rule)
    (refused : Key → Bool) (assertions : List A) (evidence : List R) (a : A)
    (h : a ∈ admitted w refused assertions evidence) :
    refusedBy refused (w.keysOfAssertion a) = false := by
  rw [a_refused_key_changes_nothing] at h
  unfold admitted at h
  rcases mem_foldl_admitStep w nobody _ _ ([], []) a h with h1 | h1
  · simp at h1
  · unfold unrefusedAssertions at h1
    have := (List.mem_filter.mp h1).2
    simpa using this

end SocialInvariants
