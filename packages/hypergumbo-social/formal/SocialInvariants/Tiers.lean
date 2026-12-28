/-
SPDX-License-Identifier: AGPL-3.0-or-later

A community row never makes a verdict cleaner (ADR-0061 ruling 2), for any
number of rows from any tiers in any order.

What is modelled:

* `Verdict` and its order: `violated < inconclusive < confirmed_with_caveats
  < confirmed`. A verdict is cleaner when it is greater.
* `Found`: what a run holds about one claim: findings that violate it,
  unknowns that leave it open, caveats a clean answer carries. `verdict`
  reads them in that order of weight.
* `Row`: what one catalogue row does, split as the ruling splits it: an
  adding half and a removing half.
* `Tier`: where a row came from. Built-in rows, the operator's rows and
  in-repo rows the operator opted into take full effect. A community row, and
  an in-repo row the operator did not opt into, take effect in their adding
  half only.

WHAT THIS PROVES AND WHAT IT DOES NOT. The theorems are about the RULE: if
every withheld row contributes its adding half only, then no set of such
rows, however mixed with rows that take full effect, moves any verdict
toward `confirmed`. They do not show that hypergumbo-core applies the rule
to every key a row can carry. That is tested, not proved, in core's
`test_community_rows_never_clean_a_verdict.py`, which draws rows from every
family below. The key lists at the end of this file say which keys a shared
file can carry at all; a test compares them with
`hypergumbo_social.fields.FIELDS`, so a key added there without a look at
this file fails the build.
-/

namespace SocialInvariants

/-! ### Verdicts -/

/-- The four verdicts of `verify-claims`, least clean first. -/
inductive Verdict where
  | violated
  | inconclusive
  | confirmedWithCaveats
  | confirmed
  deriving DecidableEq, Repr

/-- A verdict's place in the order. -/
def Verdict.rank : Verdict → Nat
  | .violated => 0
  | .inconclusive => 1
  | .confirmedWithCaveats => 2
  | .confirmed => 3

/-- `a ≤ b`: `b` is at least as clean as `a`. -/
instance : LE Verdict := ⟨fun a b => a.rank ≤ b.rank⟩

/-- `a < b`: `b` is cleaner than `a`. -/
instance : LT Verdict := ⟨fun a b => a.rank < b.rank⟩

instance (a b : Verdict) : Decidable (a ≤ b) :=
  inferInstanceAs (Decidable (a.rank ≤ b.rank))

instance (a b : Verdict) : Decidable (a < b) :=
  inferInstanceAs (Decidable (a.rank < b.rank))

/-- The names `verify-claims` prints, in the order above. A test compares
this list with the order core's own test states. -/
def verdictNames : List String := [
  "violated",
  "inconclusive",
  "confirmed_with_caveats",
  "confirmed"
]

/-! ### What a run holds about one claim -/

/-- What a run holds about one claim, as counts. -/
structure Found where
  /-- What violates the claim. -/
  findings : Nat
  /-- What could not be examined and leaves the claim open. -/
  unknowns : Nat
  /-- What a clean answer has to disclose. -/
  caveats : Nat
  deriving DecidableEq, Repr

/-- A finding outweighs an unknown, an unknown outweighs a caveat. -/
def verdict (f : Found) : Verdict :=
  if 0 < f.findings then .violated
  else if 0 < f.unknowns then .inconclusive
  else if 0 < f.caveats then .confirmedWithCaveats
  else .confirmed

/-- `f` holds everything `g` holds, and maybe more. -/
def Found.holds (f g : Found) : Prop :=
  g.findings ≤ f.findings ∧ g.unknowns ≤ f.unknowns ∧ g.caveats ≤ f.caveats

/-- Holding more never reads cleaner. -/
theorem verdict_le_of_holds {f g : Found} (h : f.holds g) : verdict f ≤ verdict g := by
  obtain ⟨h1, h2, h3⟩ := h
  show (verdict f).rank ≤ (verdict g).rank
  unfold verdict
  repeat' split
  all_goals first | (simp [Verdict.rank]; done) | omega

/-! ### Rows and tiers -/

/-- One catalogue row, as ADR-0061 ruling 2 splits it. -/
structure Row where
  /-- The adding half: findings, unknowns and caveats the row brings. -/
  adds : Found
  /-- The removing half: what the row would take away. -/
  removes : Found

/-- Where a row came from. -/
inductive Tier where
  | builtin
  | community
  | yours
  | inRepo (optedIn : Bool)
  deriving DecidableEq, Repr

/-- Whether a tier's rows take full effect. Community rows and in-repo rows
the operator did not opt into are withheld: their removing half is not
applied. -/
def Tier.full : Tier → Bool
  | .builtin => true
  | .community => false
  | .yours => true
  | .inRepo optedIn => optedIn

/-- One row applied to what a run holds. -/
def apply (t : Tier) (r : Row) (f : Found) : Found :=
  let added : Found :=
    ⟨f.findings + r.adds.findings, f.unknowns + r.adds.unknowns, f.caveats + r.adds.caveats⟩
  if t.full then
    ⟨added.findings - r.removes.findings, added.unknowns - r.removes.unknowns,
      added.caveats - r.removes.caveats⟩
  else added

/-- A run: every row applied in order. -/
def run (rows : List (Tier × Row)) (start : Found) : Found :=
  rows.foldl (fun f tr => apply tr.1 tr.2 f) start

/-- The rows that take full effect: the run with every withheld row left out. -/
def fullRows (rows : List (Tier × Row)) : List (Tier × Row) :=
  rows.filter (fun tr => tr.1.full)

/-! ### The invariant -/

/-- A withheld row leaves everything that was held. -/
theorem apply_withheld_holds (t : Tier) (r : Row) (f : Found) (h : t.full = false) :
    (apply t r f).holds f := by
  simp [apply, h, Found.holds]

/-- Every row, of any tier, keeps "holds more" true. -/
theorem apply_holds (t : Tier) (r : Row) {f g : Found} (h : f.holds g) :
    (apply t r f).holds (apply t r g) := by
  obtain ⟨h1, h2, h3⟩ := h
  unfold apply
  cases t.full <;> simp [Found.holds] <;> omega

/-- **One community row never makes a verdict cleaner.** -/
theorem a_community_row_never_makes_a_verdict_cleaner (r : Row) (f : Found) :
    verdict (apply .community r f) ≤ verdict f :=
  verdict_le_of_holds (apply_withheld_holds .community r f rfl)

/-- The same for an in-repo row the operator did not opt into. -/
theorem an_unopted_in_repo_row_never_makes_a_verdict_cleaner (r : Row) (f : Found) :
    verdict (apply (.inRepo false) r f) ≤ verdict f :=
  verdict_le_of_holds (apply_withheld_holds (.inRepo false) r f rfl)

theorem run_holds (rows : List (Tier × Row)) :
    ∀ {f g : Found}, f.holds g → (run rows f).holds (run (fullRows rows) g) := by
  induction rows with
  | nil => intro f g h; exact h
  | cons tr rest ih =>
    intro f g h
    unfold run fullRows at ih ⊢
    cases hfull : tr.1.full with
    | true =>
      simp only [List.foldl_cons, List.filter_cons, hfull, ite_true]
      exact ih (apply_holds tr.1 tr.2 h)
    | false =>
      simp only [List.foldl_cons, List.filter_cons, hfull]
      refine ih ?_
      obtain ⟨a1, a2, a3⟩ := apply_withheld_holds tr.1 tr.2 f hfull
      obtain ⟨h1, h2, h3⟩ := h
      exact ⟨Nat.le_trans h1 a1, Nat.le_trans h2 a2, Nat.le_trans h3 a3⟩

/-- **No community rows, in any number and any order, make a verdict
cleaner.** Take any rows from any tiers. The verdict of the run is never
cleaner than the verdict of the same run with every community row, and every
in-repo row the operator did not opt into, left out. -/
theorem community_rows_never_make_a_verdict_cleaner (rows : List (Tier × Row))
    (start : Found) :
    verdict (run rows start) ≤ verdict (run (fullRows rows) start) :=
  verdict_le_of_holds (run_holds rows ⟨Nat.le_refl _, Nat.le_refl _, Nat.le_refl _⟩)

/-- The invariant is about tiers, not about rows: the same row from the
operator does make a verdict cleaner. So the theorems above can fail to hold
of a rule that is not this one. -/
example :
    ∃ (r : Row) (f : Found),
      verdict f < verdict (apply .yours r f) ∧ verdict (apply .community r f) ≤ verdict f :=
  ⟨⟨⟨0, 0, 0⟩, ⟨1, 0, 0⟩⟩, ⟨1, 0, 0⟩, by decide, by decide⟩

/-- A community row can make a verdict less clean: its adding half is live. -/
example :
    ∃ (r : Row) (f : Found), verdict (apply .community r f) < verdict f :=
  ⟨⟨⟨1, 0, 0⟩, ⟨0, 0, 0⟩⟩, ⟨0, 0, 0⟩, by decide⟩

/-! ### The keys a shared file can carry

One list to a family, each entry the path of a value: `[]` is "each item of
a list", `{}` is "each value of a mapping with free keys". They are
`hypergumbo_social.fields.FIELDS`, flattened, and
`packages/hypergumbo-social/tests/test_formal_model.py` holds the two equal.
Each list is written one string to a line, closed by a `]` on its own line:
the test reads them from this text.
-/

def frameworksKeys : List String := [
  "provenance",
  "id",
  "language[]",
  "patterns[].concept",
  "patterns[].decorator",
  "patterns[].base_class",
  "patterns[].parent_base_class",
  "patterns[].annotation",
  "patterns[].parameter_type",
  "patterns[].adopts",
  "patterns[].extract_path",
  "patterns[].extract_method",
  "patterns[].usage.kind",
  "patterns[].usage.name",
  "patterns[].usage.position",
  "patterns[].extract.path",
  "patterns[].extract.method",
  "package.ecosystem",
  "package.name",
  "imports[]"
]

def dataflowPatternsKeys : List String := [
  "provenance",
  "language",
  "library_patterns[].match",
  "library_patterns[].access_mode"
]

def librarySignaturesKeys : List String := [
  "provenance",
  "language",
  "signatures{}",
  "package_variables{}",
  "member_types{}",
  "tuple_returns{}"
]

def functionSummariesKeys : List String := [
  "provenance",
  "summaries[].function",
  "summaries[].param_to_return{}",
  "summaries[].param_to_self{}",
  "summaries[].mutates_self",
  "summaries[].side_effect"
]

def taintSourcesKeys : List String := [
  "provenance",
  "taint_label",
  "sources{}[].module",
  "sources{}[].functions[]",
  "sources{}[].methods[]",
  "sources{}[].return_tainted",
  "sources{}[].argument_tainted[]",
  "sources{}[].start_at"
]

def taintSinksKeys : List String := [
  "provenance",
  "zone",
  "sinks{}[].module",
  "sinks{}[].functions[]",
  "sinks{}[].methods[]"
]

def taintSanitizersKeys : List String := [
  "provenance",
  "transforms[].input_taint",
  "transforms[].output_taint",
  "transforms[].functions{}[]"
]

/-- The top level of an `io_primitives` file, besides one list of rows to a
boundary. -/
def ioPrimitivesTopKeys : List String := [
  "provenance",
  "language"
]

/-- The boundaries a row can be listed under. -/
def ioBoundaries : List String := [
  "browser_storage_read",
  "browser_storage_write",
  "command_line_read",
  "db_compose",
  "db_read",
  "db_write",
  "env_read",
  "env_write",
  "fs_read",
  "fs_write",
  "host_info_read",
  "ipc_listen",
  "ipc_recv",
  "ipc_send",
  "logging",
  "navigation_read",
  "net_listen",
  "net_recv",
  "net_send",
  "process_send",
  "subprocess"
]

/-- The keys of one I/O row, under any boundary. -/
def ioRowKeys : List String := [
  "module",
  "functions[]",
  "methods[]",
  "attributes[]",
  "simultaneous",
  "returns_handle",
  "boundary_ruling",
  "abstains_to",
  "requires_target_kind",
  "resource_naming{}.names[]",
  "resource_naming{}.content[]",
  "resource_naming{}.danger"
]

/-- Every path of an `io_primitives` file: the top level, then each row key
under each boundary. -/
def ioPrimitivesKeys : List String :=
  ioPrimitivesTopKeys
    ++ ioBoundaries.flatMap (fun boundary => ioRowKeys.map (fun key => boundary ++ "[]." ++ key))

/-- Family → the key paths a shared file of that family may hold. A family
that is not here cannot be shared. -/
def sharedKeys : List (String × List String) := [
  ("frameworks", frameworksKeys),
  ("dataflow_patterns", dataflowPatternsKeys),
  ("library_signatures", librarySignaturesKeys),
  ("function_summaries", functionSummariesKeys),
  ("taint_sources", taintSourcesKeys),
  ("taint_sinks", taintSinksKeys),
  ("taint_sanitizers", taintSanitizersKeys),
  ("io_primitives", ioPrimitivesKeys)
]

/-- `fields.check_fields`, as far as keys go: a file is refused unless its
family can be shared and every key path it holds is listed for it. -/
def carried (family : String) (paths : List String) : Bool :=
  match sharedKeys.lookup family with
  | none => false
  | some allowed => paths.all (fun path => allowed.contains path)

/-- 307 key paths in 8 families (checked by evaluation). -/
example : sharedKeys.length = 8 := by decide
#guard (sharedKeys.map (fun entry => entry.2.length)).sum == 307
#guard ioPrimitivesKeys.length == 2 + 21 * 12

/-- Every shared file says which tier it is in. -/
example : sharedKeys.all (fun entry => entry.2.contains "provenance") = true := by decide

/-! A row's removing half is withheld in core. Some keys have nothing but a
removing half; a shared file cannot carry them at all (checked by
evaluation against the lists above):

* a grant that a module's catalogue is complete, which lets a clean answer
  stand without a caveat (`module_completeness`,
  `stdlib_module_completeness`);
* a call declared not to be I/O (`stdlib_other`);
* a summary that says a function sanitizes (`sanitizes`);
* a row that applies only at some argument counts
  (`requires_argument_count`). -/

#guard !carried "io_primitives" ["module_completeness"]
#guard !carried "io_primitives" ["stdlib_module_completeness"]
#guard !carried "io_primitives" ["stdlib_other"]
#guard !carried "function_summaries" ["summaries[].sanitizes"]
#guard ioBoundaries.all (fun boundary =>
  !carried "io_primitives" [boundary ++ "[].requires_argument_count"])
#guard carried "io_primitives" ["provenance", "language", "fs_write[].module",
  "fs_write[].functions[]"]
#guard !carried "cfg_nodes" ["provenance"]

end SocialInvariants
