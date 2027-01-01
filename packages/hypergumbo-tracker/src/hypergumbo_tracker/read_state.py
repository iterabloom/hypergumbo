# SPDX-License-Identifier: MPL-2.0
"""Which discussion messages are unread, and to whom (ADR-0067 decision 5).

"Unread" relates a message to a reader, so it is answered per reader, the
account running the command, and never stored in the shared ops:

- a reader's **position** in an item is the newest entry it has seen: the
  later of its own last message there and the entry it last acknowledged;
- a message is **unread to a reader** when it comes after that position,
  someone else wrote it, and it is not deleted.

So a message is never unread to its author, every account keeps its own
state, and the CLI, the stop hook and the TUI ask one question (``Reader``).

Posting needs no stored state: a reader's own message is in the ops, and the
position follows it. Acknowledging without posting is stored per user, in
``$XDG_STATE_HOME/hypergumbo-tracker/<repo-id>/read_state.json`` beside the
TUI's preferences (``read_state_path``), as ``{item_id: nonce}``. Who may
acknowledge without posting differs by role (owner ruling, 2026-12-13): a
person, by ``htrac show`` or the TUI's Mark Read; an agent, only by posting,
so an agent cannot clear the stop hook's reply-first cycle by viewing an
item. ``acknowledge`` therefore refuses nothing itself; the commands decide
when to call it.

A reader with no stored state, on a new clone or for threads older than this
module, starts at its own last message: the rule the tracker used before,
asked of each account instead of each role. An acknowledged entry that no
longer exists (the thread was cleared or summarized) is ignored, which errs
toward showing a message as unread.

``from_persons``: the agent-facing gates (``discuss --ack-thread``, ``ready``,
``check-messages``, the stop hook) count only messages from persons, since
those are what an agent owes a reply to; the TUI shows any message unread to
its reader.
"""
from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from hypergumbo_tracker import journal, user_state
from hypergumbo_tracker.authority import is_person, resolve_actor
from hypergumbo_tracker.models import (
    CompiledItem,
    DiscussionEntry,
)

if TYPE_CHECKING:  # pragma: no cover
    from hypergumbo_tracker.trackerset import TrackerSet

_FILENAME = "read_state.json"


def read_state_path(
    tracker_root: Path, *, environ: Mapping[str, str] | None = None,
) -> Path:
    """This user's read state for this clone, beside the TUI preferences."""
    root = user_state.xdg_state_home(environ)
    toplevel = user_state.clone_toplevel(tracker_root)
    return root / "hypergumbo-tracker" / journal._repo_id(toplevel) / _FILENAME


def load_acks(path: Path) -> dict[str, str]:
    """``{item_id: nonce}`` from *path*; empty when absent or unreadable
    (unreadable state errs toward unread, never toward read)."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str)}


def acknowledge(path: Path, items: list[CompiledItem]) -> None:
    """Move this user's position in each item to its newest entry.

    Written to a temporary file and renamed into place, so a reader never
    sees half a file. Items with no discussion, or whose newest entry has no
    nonce, are left as they are.
    """
    acks = load_acks(path)
    changed = False
    for item in items:
        if item.discussion and item.discussion[-1].nonce:
            if acks.get(item.id) != item.discussion[-1].nonce:
                acks[item.id] = item.discussion[-1].nonce
                changed = True
    if not changed:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".read_state.")
    with os.fdopen(fd, "w") as f:
        json.dump(acks, f, indent=0, sort_keys=True)
    os.replace(tmp, path)


@dataclass(frozen=True)
class Reader:
    """The account a command runs as, and what it has acknowledged."""

    actor: str
    by: str
    acks: Mapping[str, str] = field(default_factory=dict)

    @property
    def is_person(self) -> bool:
        return is_person(self.by)

    def position(self, item: CompiledItem) -> int:
        """Index of the newest entry this reader has seen; -1 for none."""
        seen = -1
        acked = self.acks.get(item.id, "")
        for i, entry in enumerate(item.discussion):
            if entry.actor == self.actor or (acked and entry.nonce == acked):
                seen = i
        return seen

    def unread(
        self, item: CompiledItem, *, from_persons: bool = True,
    ) -> list[DiscussionEntry]:
        """Entries after this reader's position that someone else wrote,
        oldest first; only persons' entries when *from_persons*."""
        return [
            e for e in item.discussion[self.position(item) + 1:]
            if e.actor != self.actor
            and not e.is_tombstoned
            and (is_person(e.by) or not from_persons)
        ]

    def has_unread(self, item: CompiledItem, *, from_persons: bool = True) -> bool:
        return bool(self.unread(item, from_persons=from_persons))


def current_reader(ts: TrackerSet) -> Reader:
    """The account running this process, with its stored acknowledgements.

    Takes the tracker set, not a pattern list, so the agent patterns come from
    the config ``load_config`` chose (the protected one on a protected host).
    """
    by, actor = resolve_actor(ts.config.agent_usernames)
    return Reader(
        actor=actor, by=by, acks=load_acks(read_state_path(ts._tracker_root)),
    )
