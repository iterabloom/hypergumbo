<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# 0034 — What the tracker's `by: human | agent` names: authority, whose turn it is, and who wrote it, under one word

```yaml
kind: concept_leak_pairs
date: 2026-12-13
pinned_tree: 89d7b0734
trigger: owner request (2026-12-13) while drafting ADR-0066 (signed tracker ops), whose certificates would encode whatever this field means; and the cadence reminder (149 commits against a threshold of 72)
outcome: confirmed (the field carries four distinct concepts; none of the about 80 sites reads it as "is a person"; two defects confirmed by running)
reviewed_against: [ADR-0013, ADR-0019, ADR-0021, ADR-0062, ADR-0066 (draft, Proposed)]
owner_rulings: 2026-12-13 (in session), recorded on WI-jadaz. What matters is not what kind of being an author is but whether it is where responsibility for an act comes to rest, including for acts it caused indirectly; giving an account of one's actions is not the distinction (agents can). Humans are agents. Names must be widely understood and not collide with nearby terms. None yet on the split or the names proposed below
filed: [WI-lodap, WI-furub]
referenced: [WI-jadaz, WI-zolif, WI-mulat, WI-zufuj, INV-hivog]
```

## Suspicion

`by` names one thing, "human or agent", and is used for several: who may do what, who owes whom a reply,
which op wins a tie, which claims get extra checking, and who wrote an op. The literal reading, what kind of
being the author is, is something the tracker cannot observe: it sees an OS account, and on a one-account
machine the agent is recorded as `human`.

Falsifiable: the inventory could have shown every reader asking one question (for example, authority), with
the name merely awkward. It did not.

## Inventory (dev 89d7b0734)

A read-only sweep of `packages/hypergumbo-tracker/src`, `scripts/`, `.agent/hooks/`, `.githooks/` and the
other packages, by literal values, field access (`.by`, `["by"]`, `get("by", …)`), helpers
(`resolve_actor`, `HumanAuthorityError`, `has_unread_human_messages`, `_path_is_agent_owned`, `fnmatch` over
`agent_usernames`), shell JSON consumers and readers by exclusion (`!= "human"`). Each hit was read in
context; the per-site list and the grep outputs are in the lab notebook
(`byfield_audit_12132026/inventory_summary.md`, `hg_wt_scratch_archive_12292026/byaudit.zip`). Line numbers below are dev's.

| What the site decides | Sites | Examples |
|---|---|---|
| **Authority**: refuse an act to one side | 19 | human-only statuses on add/update; `discuss --clear`; lock, unlock; freeze, unfreeze; repair-drift; stealth, unstealth; reconcile-reset; edit mode on/off; init; configure; fork-setup |
| **Authority**: checks only one side faces | 3 | field locks, the discussion lock and its daily rate limit, a frozen item (`store.py` `update`, `discuss`, `_append_op`) |
| **Authority**: a write that becomes the approved baseline | 1 | a human append refreshes the frozen sentinel (`_append_op`) |
| **Authority**: whether a recorded op counts | 4 | edit-mode on/off ops count only when `by == human` (`_apply_edit_mode_message_ops`, `store.py:793`; `edit_mode_status`); the global edit-mode log is ignored when an agent-pattern account owns the file (`_read_edit_mode_ops`, `store.py:1207`) |
| **Turn-taking**: who owes whom a reply ("unread") | 3 define, 16 act | defined as "the last entries are `by: human`" (`has_unread_human_messages`, `store.py:922`; `unread_human_messages`, `:933`) and, in the TUI, as "the last entry is not `by: human`" (`_is_human_unread`, `tui.py:305`); acted on by `ready`, `check-messages`, `update --note`, `discuss` (refuses, `cli.py:1045`), the stop hook's reply-first guidance and precedence gate, the TUI's blue dot, the vendor stop hooks |
| **Precedence** | 1 | a tie on (clock, time) goes to `by == human` (`_op_sort_key`, `store.py:599`); a missing `by` ranks as agent |
| **Scrutiny**: extra checks on one side's claims | 2 | `scripts/audit-closure-evidence` reads only `by == agent` entries (`:127`); `validate` warns only on agent updates to locked fields (`_check_lock_violations`, `validation.py:540`) |
| **Attribution**: record and show who wrote it | 23 | every op written, the cache, `show` and JSON output, the TUI panes, `serve`'s JSON |
| **Setup**: diagnostics and fixes that differ by account | 5 | actor resolution, config ownership and permissions, install provenance, the human-shim prompt |
| **Computing the role** | 9 | `resolve_actor` (`models.py:1108`, uid → username → `agent_usernames`); file-owner uid (`_path_is_agent_owned`, `store.py:1187`); `migration.py` writes the constant `agent` with actor `migration` |

What no site does: branch on the stored `actor` (the username). The username is only the input to the role
decision. And no site asks whether an author is a person.

## The four tests

T1 property derivability, T2 apex/peer, T3 construct vs relationship, T4 mechanism vs category. The pairs
are concepts that share the field's two values.

| # | Pair | T1 | T2 | T3 | T4 | Verdict |
|---|---|---|---|---|---|---|
| 1 | kind of being (the literal reading) × authority | no | no | no | **fires**: the role is computed from an OS account name (`*_agent`), a mechanism, and stated as a kind of being, a category; on one account the agent is `human` | DEPRECATE the kind-of-being reading. No site consumes it (inventory), and the owner ruled it is not the consideration. Authority is what the 27 authority sites need |
| 2 | authority × turn-taking ("unread") | no | **fires**: `human` is the top of the authority order AND one side of a two-party conversation | **fires**: authority is a property of an author; "unread" is a relationship between a message and a reader | no | DEPRECATE the sharing. Turn-taking is conversation state: who is waiting for whose reply. Keyed on authority it assumes exactly two parties who alternate, which is defect 1 below, and has no answer for two people or two agents |
| 3 | the CLI's "unread" (last entries by `human`) × the TUI's (last entry not by `human`) | no | no | no | no | DOCUMENT now, then FOLD with pair 2: the same relationship seen from each party. The two disagree on a missing or empty `by` (the CLI reads it as read, the TUI as unread) |
| 4 | authority × precedence | **fires**: the tie-break order is a policy over authority | no | no | no | FOLD into authority: when two ops tie, the one from the author with more authority wins. One site, one rule; it moves with the authority vocabulary |
| 5 | authority × scrutiny | **fires**: which claims get extra checks is a policy over authority | no | no | no | FOLD into authority, and DOCUMENT in each of the two scrutiny sites that it is a policy, not a fact about the author |
| 6 | authority × attribution (`by` recorded on every op) | no | no | **fires**: who wrote an op is a relationship between the op and an author; what the author may do is a property of the author | no | DEPRECATE recording authority as the attribution. Record who wrote the op and on whose behalf; derive authority from that when it is needed (ADR-0066's certificates are where it would be vouched for) |
| 7 | role (`by`) × identity (`actor`) | no | no | no | no | KEEP WITH A TRIGGER: identity is recorded and never read. Trigger: the first decision that needs to tell two authors of the same role apart (several people, several agents, ADR-0021's assignees, ADR-0066's per-account keys). Watcher: WI-zolif and this audit's ADR, either of which would be the first |
| 8 | the role decided at write (`resolve_actor`) × the role as recorded (compile trusts the file's `by`) | no | no | no | **fires**: the uid check is a mechanism at one moment; the recorded value is read as a category forever after | KEEP WITH A TRIGGER: this is ADR-0066's subject (signed ops, WI-zolif), not a naming question. Trigger: that ADR's acceptance |
| 9 | the role from `agent_usernames` × the role from a file's owner uid | no | no | no | **fires**: two mechanisms answering one question | DOCUMENT: the owner-uid gate covers only the global edit-mode log, which never leaves the machine. An edit-mode op inside an item's own `.ops` file is trusted by its `by` (read, not run); that is pair 8's gap and goes with WI-zolif |
| 10 | where `resolve_actor`'s patterns come from, per caller | no | no | no | **fires**: one question, four sources | DEPRECATE the extra sources: defect 2 below |

## Silent defects found

1. **`discuss` refuses an author's second message in a row** (WI-lodap). The gate at `cli.py:1045` uses
   `has_unread_human_messages` and never asks who is posting. Run 2026-12-13: an author resolved as human
   posts "first message", then a second; the second is refused as coming "after an unread message from the
   human", quoting the author's own first message. Pair 2's leak made visible.
2. **On a host with the protected config, the agent account passes `init`'s human-authority check by writing
   an in-repo config** (WI-furub, P1, security). `init` reads the patterns from the in-repo
   `.agent/tracker/config.yaml` only; `setup` and `_config_chmod_fallback` (`setup.py:115`) use the built-in
   `["*_agent"]` only; the Store and `configure` use the protected-aware config. Run 2026-12-13 as
   `jgstern_agent`: `init` refused, then succeeded after writing a config whose `agent_usernames` matched no
   account. Pair 10.

Read but not run, recorded for the ADR rather than filed:

- `_append_op`'s frozen check blocks only the literal `agent`; any other value (empty, a third word) passes,
  and only `human` refreshes the sentinel. With pair 6 resolved the check keys on authority, so a third value
  cannot occur; until then it needs a forged op (pair 8).
- ADR-0062 says message edits inside an edit window are human-authority ops; the code lets either role issue
  them while a human-opened window is on (`_write_msg_op`). The ADR or the code is wrong; which was not
  decided here.
- ADR-0013's command table says `fork-setup` run by the agent prints the required config change; the code
  only refuses.
- `DiscussionRateLimitError` exits 2 (the generic handler), `HumanAuthorityError` exits 1.
- `serve` writes take the role from the server process's account; the web login does not feed `by`.
  ADR-0062's token-to-author table is not built.

## Adjacent, swept

- **`human_only_statuses`** (config): authority over statuses, pair 1's DEPRECATE applies to its name only.
  The rule it carries (some statuses need the authority at the end of the chain) stays.
- **`agent_usernames`** (config): the mechanism that computes the role. Pair 10 and defect 2. Under the
  proposal below it becomes the record of which accounts act on whose behalf.
- **The `needs_human_review` status** and governance's "human approval": named for a person, but no code
  consults `by` for them; they route attention to the owner. Same naming question, no code defect.
- **The TUI's `human_read_state` overrides** (per-user preferences): turn-taking state already kept per
  reader, which is the shape pair 2 proposes for everyone.
- **ADR-0062's awareness kind `human | agent`** (live document presence): same vocabulary, documentation only.

## What this proposes (for the ADR; not yet ruled)

Three concepts replace one field:

1. **Attribution**: each op records its author (the account that wrote it) and whom the author acts on
   behalf of. An author acting on its own behalf is where responsibility for its acts comes to rest.
2. **Authority**: derived, not recorded: an act that needs it must come from an author at the end of an
   "on behalf of" chain. Which accounts may act on their own behalf is a deployment decision made where keys
   are certified (ADR-0066), not a claim the vocabulary makes about what kind of being holds a key. The
   tie-break (pair 4) and the scrutiny policies (pair 5) read authority.
3. **Conversation state**: whether a reader owes a reply, kept per reader (who has read up to which entry),
   so that it holds for any number of participants and no author owes a reply to themselves.

Names are the owner's to choose, against the criterion recorded on WI-jadaz. Collisions found so far:
`agent` (`ssh-agent`, HTTP user agent), `principal` (SSH and Kerberos), `authority` (certificate authority),
`owner` (file owner, repository owner), `delegate` (OAuth, DNS), `proxy`, `role` (role-based access control),
`responsible`/`accountable` (confused with each other; RACI). "On behalf of" is the candidate for the
relationship; the end of the chain may need no noun.

Migration constraint, stated: ops are append-only and never rewritten (ADR-0013), so every op written before
the change keeps `by: human | agent` and must still compile. The ADR has to say how an old `by` maps onto
the new fields (presumably `human` as acting on its own behalf, `agent` as acting for the repository's
owner) and where that mapping is recorded.

## How the accounts are used in practice (owner, 2026-12-13)

The owner works logged in as the agent account most of the time, because that is how the agentic harness is
run; they log in as themselves for `sudo` and for the tracker's TUI. So the OS account says whose SESSION it
is, not who decided: in one session the owner decides and the agent types, and every op is
`by: agent, actor: jgstern_agent`. The owner's decisions reach the tracker as notes the agent writes
("Owner approval (in session)"), which nothing distinguishes from an approval the agent invented. This is the
strongest practical case for the split above: the agent's ops are authored by the agent on the owner's
behalf as the normal case, and the acts that need the owner's own signature (governance approvals,
human-only statuses, closures that rest on a ruling) need a path that does not require switching accounts
for each one. Candidates for the ADR: the agent records the decision as awaiting the owner's signature and
the owner signs a batch from their own account (the TUI, which they already open there); a channel that
does not pass through the agent account (ADR-0019's authenticated access); a touch-to-sign hardware key
reachable from the agent account (proves presence, not what was approved). And conversation state has more
than one channel: what the owner says in a session never reaches the tracker, so "unread" covers the
tracker's channel only.

Owner ruling on what that leaves (2026-12-13): the options above are all less convenient than working as
today, and few acts should need the owner by hand, "such as" deleting an item, unfreezing one, and moving one
out of `needs_human_review`. The first two are enforced (an agent's `update --status deleted` exits 1;
`unfreeze` raises `HumanAuthorityError`). The third is a convention, and the owner ruled it should stay one:
"leaving needs_human_review unenforced (mechanically) is fine. ie it should be that way" (WI-tuzop, closed
won't-do). So the human-only set is small and done in the owner's own account, and everything else is the
agent acting on the owner's behalf. Signing (ADR-0066) would make that small set unforgeable without adding
steps to the owner's ordinary work. The code's human-only set is larger than the owner's list (lock, unlock,
freeze, `discuss --clear`, stealth, edit mode, reconcile-reset, repair-drift, fork-setup, init, configure);
the owner ruled they stay restricted, but the set is no longer to be called "human" only
(`human_only_statuses`, `HumanAuthorityError`, "requires human authority", "(human only)"). The owner then
chose **person** (2026-12-13): a person is an account acting on its own behalf, the one an act's
responsibility comes to rest with (the legal sense: a bearer of rights and duties). No conflicting use of the
word was found in the repository; "personal access token" and "persona" are near. Whether **agent** stays
the name for an account acting on a person's behalf is undecided; the proposed records need no noun for it
(an op names its author and the person it is for).

## Not checked

- Test files, playbooks other than through AGENTS.md, and changelogs were not inventoried.
- Only the two defects above were run; every other claim about behaviour is from reading.
- Whether any existing op in hypergumbo's own tracker carries a `by` other than `human` or `agent` (op files
  were not read).
- How the live-document layer (ADR-0062) and federation (ADR-0021, Proposed) would carry the three concepts.
