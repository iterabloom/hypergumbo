<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ADR-0067: The Tracker's Roles Are Person and Agent; an Op Says Whom It Is For; Read State Is Kept per Reader

Status: Accepted (owner, 2026-12-13: asked for implementation)
Date: 2026-12-13
Related: [audit-findings 0034](../audits/0034-tracker-by-field.md) (what `by: human | agent` names; the findings this ADR acts on), [ADR-0013](0013-structured-tracker.md) (the ops log, actor resolution, human-only statuses), [ADR-0062](0062-tracker-live-document-layer.md) (edit windows; awareness `human | agent`), [ADR-0066](0066-signed-tracker-ops.md) (signed ops; its certificates carry the role this ADR names), [ADR-0021](0021-tracker-federation.md) (`from_human` / `from_agent` authority rules)
Implementation item: WI-jadaz

## Context

Every tracker op records `by: human | agent`, computed from the OS account
that wrote it. Audit-findings 0034 read the about 80 sites that write, read or
decide on that field and found that none asks what kind of being an author is.
They ask four other things under the one word:

- **authority:** may this author do a reserved act (27 sites);
- **turn-taking:** has a reader seen a message, and who owes whom a reply
  (19 sites), defined from the agent's side in the CLI and from the other side
  in the TUI;
- **attribution:** who wrote this op (23 sites);
- two **policies** over authority: the tie-break between ops with equal clocks,
  and which claims get extra scrutiny.

Two defects came from the sharing (both fixed in PR #2648): `discuss` refused a
person's second message in a row as unread, and `init` read the account
patterns from a file the agent could write.

The owner's rulings (2026-12-13, recorded on WI-jadaz and in audit 0034):

1. What matters is not what kind of being an author is but whether it is
   **where responsibility for an act comes to rest**, including for acts it
   caused indirectly. Humans are agents too.
2. Names must be widely understood and not collide with nearby terms.
3. **Person** names an account acting on its own behalf. **Agent** names an
   account acting on a person's behalf. Both name a relationship, not a kind of
   being. Which accounts are persons is a deployment decision made by root.
4. The acts the code reserves stay reserved, under "person", not "human". The
   owner's own list of what they must do by hand is short (deleting and
   unfreezing an item); leaving `needs_human_review` stays a convention and is
   not enforced.
5. In practice the owner works logged in as the agent account (the agent
   harness runs there) and logs in as themselves for `sudo` and the TUI. Their
   in-session decisions reach the tracker as notes the agent writes.
6. Old ops (option A): never rewritten. `by: human` reads as a person acting for
   themselves. `by: agent` reads as an agent whose principal is **not recorded**,
   never guessed. A person may fill it in for a range with one signed statement.

## Decision

### 1. Two roles, defined by relationship

| Role | Definition | Who decides |
|---|---|---|
| **person** | an account acting on its own behalf, where responsibility for its acts rests | root: the host-protected config, and under ADR-0066 the certificate root issues |
| **agent** | an account acting on a person's behalf | the same |

A human acting for someone else is an agent in this sense, and an account root
certifies as a person is a person whatever runs it. The tracker never claims to
know what kind of being holds an account.

### 2. The stored value keeps its spelling; everything a reader sees changes

Ops are append-only and older tracker versions read them. The field `by` and
its values `human` and `agent` stay as they are written, now and in new ops:
`by: human` is the person role. Changing the stored value would make an older
`htrac` read a new person op as an agent op, which takes authority away from
a person and turns read state upside down, for no gain in what the field
holds.

Everything a reader sees says **person**:

| Now | Becomes |
|---|---|
| config `human_only_statuses` | `person_only_statuses`; the old key is read when the new one is absent, and setup reports it as renamed |
| `HumanAuthorityError` | `PersonAuthorityError`, with the old name kept as an alias for code that catches it |
| "requires human authority", "(human only)", `by: human` in `show` and the TUI | "requires a person", "(person only)", "person" |
| `has_unread_human_messages`, `check-messages`' "unread human messages" | named for the reader (decision 5) |
| ADR-0021's `from_human` / `from_agent` | `from_person` / `from_agent` |
| ADR-0062's awareness `human \| agent` | `person \| agent` |

The status value `needs_human_review` keeps its stored name, for the reason
`by: human` does: it is data in ops and in every repository's config. Readers
see it as **"needs a person's review"** wherever the tracker shows a status as
text to read (`show`, the TUI); where a status is a value to type (list
columns, `--status`, JSON), it stays the stored name, so what a reader copies
still works (owner ruling, 2026-12-13).

### 3. An agent's op says whom it is for

A new optional op field, **`for`**, names the person an agent op was written
on behalf of (an account name). It is written only on agent ops; a person's op
is for its author, which needs no field.

Where the value comes from:

- **Now:** a host-protected config key, `actor_resolution.acts_for`, mapping
  agent accounts to persons (`jgstern_agent: jgstern`). Only root edits it, for
  the reason only root edits `agent_usernames`: an account must not choose
  whom it speaks for.
- **One person, any number of agents:** each agent account acts for exactly
  one person; a person may have several agent accounts. Two persons directing
  agents use separate agent accounts (owner ruling, 2026-12-13). The mapping is
  many-to-one and never lists two persons for one agent account.
- **Under ADR-0066:** the certificate root issues states it, and the
  certificate is authoritative; the config key is what the wizard proposes.
  (This settles ADR-0066's open question 4.)
- **Neither set:** no `for` is written, and the op reads as "for: not
  recorded", exactly as an old agent op does (decision 6).

Displays show an agent op as `<agent> for <person>` (`jgstern_agent for
jgstern`), or `<agent> (for: not recorded)`.

`for` records whom the agent acted for, not that the person approved the act.
The acts that need a person's own decision are the reserved acts, made from
the person's account (decision 4); an agent's note that "the owner approved"
remains the agent's statement, and signing (ADR-0066) makes no more of it.

### 4. Authority is derived, and its policies read it

A reserved act needs an op whose role is person. That is today's check with its
name corrected; the reserved set is unchanged by this ADR. The two policies the
audit found read the role through one function rather than the raw field:

- **tie-break:** among ops with equal clock and time, a person's op sorts after
  an agent's (it wins), as today;
- **scrutiny:** `scripts/audit-closure-evidence` and `validate`'s locked-field
  warning look at agent ops, as today.

Both are documented as policies over the role at the function, not facts about
authors.

### 5. Read state is kept per reader

"Unread" is a relationship between a message and a reader, so it is stored per
reader, in that reader's own per-user state (the directory ADR-0045 gives each
account, where the TUI already keeps its read overrides), never in the shared
ops:

- each reader has, per item, a **read position**: the newest discussion entry
  it has seen;
- a reader's position moves to its own message when it posts, and to the end of
  the thread when it acknowledges the thread. An agent acknowledges only by
  posting (`discuss`, with `--ack-thread` when the gate asks), so viewing an
  item cannot clear its reply-first cycle; a person also by `show` or the
  TUI's Mark Read (owner ruling, 2026-12-13);
- a message is **unread to a reader** when it comes after that reader's position
  and someone else wrote it.

So a message is never unread to its author, two persons or two agents each have
their own state, and the CLI and the TUI ask the same question. The agent's
gates keep their meaning, now stated from the reader's side: `discuss` asks an
agent for `--ack-thread` when the thread holds a person's message unread to
that agent; `ready`, `check-messages` and the stop hook list items with
messages from persons unread to the account running them.

Read state does not travel: a reader on another clone starts from the rule
below. That is a loss only for a reader who reads in two places, and the
fallback errs toward showing a message as unread.

**Old threads, and a reader with no state yet:** the reader's position starts
at its own last message in the thread (owner ruling 6), which is today's rule
applied per reader.

### 6. Old ops

Nothing is rewritten. An op without `for`:

- `by: human`: a person acting for themselves (author = `actor`);
- `by: agent`: an agent, principal **not recorded**, shown so.

A person can fill the principal in for a range with one signed statement:
"ops by `<agent>` before `<point>` were for `<person>`". Under ADR-0066 it is
part of the manifest a person signs when signing is adopted; before signing, it
is a file a person commits, which carries the same weight as any other
unsigned op (stated, not hidden).

On a machine where the agent ran under the person's own account, its old ops
say `by: human` and nothing can recover the difference; they read as person
ops. The adoption manifest is where a person vouches for them.

## Consequences

**Positive.**

- The word in front of a reader says what the check needs: whether an act
  comes from a person, not what kind of being typed it.
- Read state holds for any number of persons and agents, and no one owes a
  reply to themselves.
- An agent op says whom it was for, so an agent acting for one of several
  persons is no longer indistinguishable from the others.
- No op is rewritten, and older tracker versions keep reading new ops as they
  did: release 0.12.1, tested, ignores `for`.

**Negative.**

- A release up to 0.12.1 that reconciles or moves an item between tiers
  drops `for` from the ops it rewrites (tested; see Open questions).
- A rename across config, errors, CLI text, TUI and docs, with aliases kept for
  the old config key and exception name.
- Read state moves from the shared ops into per-user state, so it is lost when
  a reader changes machine (the fallback above applies).
- The stored spelling `by: human` stays, so the file and the screen use
  different words; the README states the mapping once.

**Neutral.**

- The reserved set, the tie-break and the scrutiny policies behave as today.
- `needs_human_review` keeps its stored name and is shown as "needs a
  person's review".

## Open questions

None remain. The one left at acceptance, whether an older `htrac` ignores
`for`, was tested against release 0.12.1: it compiles ops that carry `for`
and ignores the field, but its serializer drops top-level fields it does not
know when it rewrites an item's ops (moving or reconciling it between tiers),
so an older release that reconciles an item loses `for` there. The release
that adds `for` keeps unknown fields on rewrite, which also protects later
fields (ADR-0066's `sig`) from that release on.
