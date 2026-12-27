# SPDX-License-Identifier: AGPL-3.0-or-later
"""One line on the first analysis after shared catalogue files arrived.

WHY. A catalogue file a pull installed changes what the next analysis
reports: the same command on the same code can find more than it did the day
before. A pull is often a scheduled one that prints nothing, so the reader
is told where they will see the difference, at the analysis, once (owner's
rulings 2026-12-26, decision 8, and 2026-12-27 on how "once" is kept).

HOW "ONCE" IS KEPT, without an analysis writing in the reader's config
folder. Two small files:

- THE NOTE, ``<config home>/hypergumbo/new-shared-files``: ``<batch> <count>``.
  Written by the command that installed the files (it calls
  :func:`note_arrived`; that command already writes in that folder). A batch
  is the files that arrived since the line was last said.
- WHAT WAS SAID, ``<cache home>/hypergumbo/shared-files-said``: the batch the
  line was last printed for. Written by the analysis (:func:`announce`), in
  the cache folder, where an analysis already writes.

A note whose batch is not the one said is pending: the next analysis prints
the line and records the batch. Files that arrive while a batch is pending
are added to it; files that arrive after it was said start a new one.

WHAT IT COSTS. The line is said again, for the last batch only, after the
cache folder is cleared; and on every analysis while the cache folder cannot
be written.

Core owns both files and their format, and imports no optional package: the
package that pulls calls this module. The line names the command that lists
the files only when an installed package registered it
(:func:`hypergumbo_core.plugin_commands.shared_files_hint`).

A file that does not read is no note: this must never stand between a
person and their command.
"""
from __future__ import annotations

import secrets
import sys
from pathlib import Path
from typing import Optional, TextIO

from .catalogue_home import user_catalogue_home
from .safety_zones import cache_mkdir, cache_write, user_cache_root, user_config_write

#: The note's file name, in the user's catalogue home.
NOTE_NAME = "new-shared-files"

#: The file that holds the batch last said, in hypergumbo's cache folder.
SAID_NAME = "shared-files-said"


def note_path() -> Path:
    """Where the note is kept."""
    return Path(user_catalogue_home()) / NOTE_NAME


def said_path() -> Path:
    """Where the batch last said is kept."""
    return user_cache_root() / SAID_NAME


def _pending_note() -> "Optional[tuple[str, int]]":
    """``(batch, count)`` of the note, or ``None`` when there is none or it
    does not read as one."""
    try:
        batch, _, count = note_path().read_text(encoding="utf-8").strip().partition(" ")
    except (OSError, UnicodeDecodeError):
        return None
    if not batch.isalnum() or not count.isdigit() or int(count) <= 0:
        return None
    return batch, int(count)


def _said() -> str:
    """The batch the line was last printed for; ``""`` when none is on record."""
    try:
        return said_path().read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def note_arrived(count: int) -> None:
    """Record that ``count`` shared files were just installed.

    Called by the command that installed them. Added to the pending batch,
    or the first of a new batch when the last one was said (or none is)."""
    if count <= 0:
        return
    noted = _pending_note()
    if noted is None or noted[0] == _said():
        batch, total = secrets.token_hex(6), count
    else:
        batch, total = noted[0], noted[1] + count
    # The folder is there: the files were just installed below it.
    user_config_write(note_path(), f"{batch} {total}\n")


def announce(stream: "Optional[TextIO]" = None) -> None:
    """Print the line, once per batch, when shared files arrived since it was
    last said; called where an analysis starts."""
    noted = _pending_note()
    if noted is None or noted[0] == _said():
        return
    from .plugin_commands import shared_files_hint

    batch, count = noted
    print(
        f"hypergumbo: {count} shared catalogue file(s) arrived since your last "
        "analysis; this run can report more than the last one did on the same code."
        + shared_files_hint(),
        file=stream if stream is not None else sys.stderr,
    )
    try:
        cache_mkdir(said_path().parent, parents=True, exist_ok=True)
        cache_write(said_path(), batch + "\n")
    except OSError:
        return  # a cache folder that cannot be written: said again next time
