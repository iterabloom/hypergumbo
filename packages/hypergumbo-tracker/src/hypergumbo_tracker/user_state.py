# SPDX-License-Identifier: MPL-2.0
"""Where the tracker keeps one user's files outside the repository.

Several kinds of file belong to the user running the tracker rather than to
the repository, so they live outside the checkout, where no git command can
touch them: the ops journal (``journal.py``), the guidance files ``htrac
guidance`` writes, the reflection state ``htrac setup`` reads
(``stop_hook_state.json`` in the guidance directory), the ``work_items.md``
that ``htrac migrate`` reads (also in the guidance directory), and three files
that always sit under ``$XDG_STATE_HOME`` whatever ``paths`` says: the TUI
preferences, the read state (``read_state.py``) and the verified-ops cache
(``signing.py``).

Two layouts, chosen by the tracker config's ``paths`` section:

* **Per-user state directory** (``paths.state_dir: xdg``, the built-in
  default, so a newly set-up repository gets it). The base is
  ``$XDG_STATE_HOME/hypergumbo-tracker`` (``~/.local/state/hypergumbo-tracker``
  when the variable is unset, empty or relative, as the XDG Base Directory
  specification says). ``paths.state_dir`` may instead name a directory
  (``~`` expanded). Under the base: the journal at ``journal/<repo-id>/`` and
  the guidance directory at ``<repo-id>/guidance/``, where ``<repo-id>`` is the
  journal's key for the clone (``sha256`` of the git toplevel's absolute path,
  12 hex digits). The TUI preferences, the read state and the verified-ops
  cache are kept at ``$XDG_STATE_HOME/hypergumbo-tracker/<repo-id>/`` whatever
  ``paths.state_dir`` says (built with ``xdg_state_home`` and
  ``clone_toplevel``), so under ``xdg`` one clone's per-user files sit
  together. The guidance directory is per clone so that the
  reflection-state check reads this repository's state, never another's.
  XDG *state* rather than *data*: the specification puts there what should
  persist between restarts but is not important or portable enough for the data
  directory, which describes a journal of not-yet-pushed ops and generated
  guidance; the TUI preferences already chose it.

* **The original layout** (no ``paths.state_dir`` in the config). The journal
  at ``~/hypergumbo_lab_notebook/tracker-ops-journal/`` and the guidance
  directory at ``~/hypergumbo_lab_notebook/guidance_log/``, shared by every
  repository of the user. A config written before the key existed (hypergumbo's
  own, which this host keeps under ``/etc`` where only its owner can change it)
  keeps these paths: moving them would orphan its journal, which is keyed under
  the old root.

``paths.guidance_dir`` names the guidance directory outright in either layout.
``HYPERGUMBO_TRACKER_JOURNAL_ROOT`` still overrides the journal root, ahead of
the config (``journal.journal_root``).
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

#: ``paths.state_dir`` value selecting ``$XDG_STATE_HOME/hypergumbo-tracker``.
STATE_DIR_XDG = "xdg"

#: The directory under ``$HOME`` that the original layout keeps everything in.
_LEGACY_PARENT = "hypergumbo_lab_notebook"
_LEGACY_JOURNAL = "tracker-ops-journal"
_LEGACY_GUIDANCE = "guidance_log"

_APP_DIR = "hypergumbo-tracker"
_JOURNAL_DIR = "journal"
_GUIDANCE_DIR = "guidance"

#: File names inside the guidance directory.
REFLECTION_STATE_FILENAME = "stop_hook_state.json"
WORK_ITEMS_FILENAME = "work_items.md"


def xdg_state_home(environ: Mapping[str, str] | None = None) -> Path:
    """``$XDG_STATE_HOME``, or ``~/.local/state`` when unset, empty or relative."""
    env = os.environ if environ is None else environ
    value = env.get("XDG_STATE_HOME", "")
    if value and Path(value).is_absolute():
        return Path(value)
    return Path.home() / ".local" / "state"


def state_base(state_dir: str | None) -> Path | None:
    """The per-user base directory ``paths.state_dir`` selects.

    None when the key is absent: the original layout, which has no single base.
    """
    if state_dir is None:
        return None
    if state_dir == STATE_DIR_XDG:
        return xdg_state_home() / _APP_DIR
    return Path(state_dir).expanduser()


def default_journal_root(state_dir: str | None) -> Path:
    """The journal root for ``paths.state_dir``, ignoring the env override."""
    base = state_base(state_dir)
    if base is None:
        return Path.home() / _LEGACY_PARENT / _LEGACY_JOURNAL
    return base / _JOURNAL_DIR


def guidance_dir(
    state_dir: str | None, configured: str | None, repo_root: Path
) -> Path:
    """The guidance directory for the clone whose git toplevel is ``repo_root``.

    ``configured`` is ``paths.guidance_dir``; when set it wins.
    """
    if configured is not None:
        return Path(configured).expanduser()
    base = state_base(state_dir)
    if base is None:
        return Path.home() / _LEGACY_PARENT / _LEGACY_GUIDANCE
    from .journal import _repo_id  # lazy: journal imports this module

    return base / _repo_id(repo_root.resolve()) / _GUIDANCE_DIR


def clone_toplevel(tracker_root: Path) -> Path:
    """The git toplevel holding ``tracker_root`` (itself, outside a repository)."""
    from .store import _find_git_dir  # lazy: store imports journal, journal this

    resolved = tracker_root.resolve()
    git_dir = _find_git_dir(resolved)
    return git_dir.parent if git_dir is not None else resolved
