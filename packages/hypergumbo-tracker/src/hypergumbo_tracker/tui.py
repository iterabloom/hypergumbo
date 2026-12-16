# SPDX-License-Identifier: MPL-2.0
"""Textual TUI for the hypergumbo tracker.

Provides a responsive terminal interface for browsing and managing tracker
items. The layout adapts to terminal size using a tier system:

- too-small (< 40x16): Shows only a "terminal too small" message
- compact (40x16 - 59x19): Full-width DataTable list, stacked detail view
  via Enter/Esc toggle
- standard (60x20 - 120x38): Two-pane layout with left list/tree panel
  and right detail panel. Cursor movement auto-updates the detail view.
  Tree toggle (t) switches between DataTable and Tree. Filter panel (f)
  toggles a side panel of status and tag checkboxes (digit keys 1-9 hide/show
  each); it narrows by status and tag. Free text is the search pane's job (/).
- wide (> 120x38): Extra DataTable columns (created, updated, and a
  conflict column that also flags ops whose signature failed), longer
  proquint IDs, split right panel with activity log below detail.
  Dynamic resize transitions between standard↔wide.

Two separate DataTable instances exist for compact (#item-table) and standard
(#std-table) to avoid reparenting complexity. Both use _populate_table() for
shared population logic. _format_detail_lines() is shared between compact
stacked detail and standard right-panel detail. The detail view also counts
an item's ops whose signature failed (ADR-0066).

The tier computation, ID truncation, and shortest-unique-prefix computation
are pure functions for easy unit testing. IDs are auto-shortened to the
minimum distinguishing prefix (snapped to proquint syllable boundaries);
the ``i`` key toggles full ID display.

``Ctrl+C`` copies text to the system clipboard via the OSC 52 terminal
escape sequence (Textual's ``copy_to_clipboard``).  When the inline chat
TextArea (wide mode) is focused with a selection, it yanks the selection;
otherwise it yanks the full detail text for the highlighted item.  This
bypasses the mouse-capture issue where Textual intercepts click-and-drag,
preventing terminal-native text selection in clients like Royal TSX.

Write keybindings (d, D, m, n, e, p, b, l) push ModalScreen subclasses that
gather input, then call TrackerSet write methods on dismiss. Additional
write/UI keybindings do not follow the gather-input modal pattern: z
(toggle_freeze) and Ctrl+E (toggle_edit_mode, WI-zonur) mutate directly, R
(repair_drift) pushes a ConfirmScreen, and S (capture_screenshot) opens the
ADR-0020 screenshot+annotation overlay. Wide mode also exposes inline Mark
Read / Mark Unread human read-state controls. Errors are shown
via ``self.notify(str(e), severity="error")``. After each write, and after
every in-place rebuild (Mark Read / Mark Unread, status and tag toggles, the
full-ID toggle, reorder), ``_rebuild_in_place()`` refreshes the tables and
keeps the scroll offset, the cursor's item, and the cursor in view.

The search pane (open with ``/``, close with Esc) is a second filter on the
item list, docked above it. While its query is not empty the list holds
exactly the hits, best first: item-ID matches (exact, prefix, substring),
then keyword matches ranked by TF-IDF (``search.py``). Its "within filters"
checkbox chooses whether the status/tag filters apply to the hits; by default
they do not, so an ID search finds any item. Enter moves focus to the hits.
In tree view the table stands in for the tree while the pane is open. The
keyword index is built in a worker thread when the pane opens and after each
reload while it is open; ID matches need no index and appear at once.
Closing the pane restores the ordinary list with the cursor's item still
selected and scrolled to mid-view; if the status/tag filters hide that item
it stays listed (appended) until the cursor leaves it. Reordering is refused
while the list shows hits, since their order is the ranking.

Status visibility is toggled via the filter panel (open with ``f``): digit
keys ``1``-``9`` (or clicking an entry) hide/show items by status or tag.  A
status filter bar below the table shows the current show/hide state for each
config-defined resolved status.

Manual display reordering (``<``/``>``) lets users visually group related
items without changing their priority.  The reorder is persisted to a
``tui_preferences.json`` file alongside toggle state, kept per user under
``$XDG_STATE_HOME/hypergumbo-tracker/<repo-id>/`` (:func:`tui_preferences_path`).

A background timer (every ``HTRAC_RELOAD_INTERVAL`` seconds, default 5)
compares the ops-file mtime signature and, when another process has written,
reloads in place, keeping the cursor and scroll offset. The check is skipped
while a modal screen is open, and the next tick after the modal closes picks
up what changed.

Item IDs in the Description and Activity panes are clickable hotspots (an ID
that no longer resolves renders as plain text). A click opens
``ItemNavModal``, a browser-style view with Back/Forward history and a jump
input for a typed ID.

In the standard and wide tiers a Deps column shows each item's blockers and
dependents, built from ``isbefore`` links. The selected item's chain is
coloured in the table (direct blockers, direct dependents, transitive
members), chain members hidden by the status/tag filters are appended as
italic ghost rows, and a chain summary bar gives the direct and transitive
counts.

An item is unread (blue-dot title) when it holds a discussion entry unread
to the account running the TUI, by the rule the CLI uses
(``read_state.Reader``): the entry comes after that account's own last
message or stored acknowledgement, someone else wrote it, and it is not
deleted. A Mark Read / Mark Unread override holds until the discussion length
changes, after which automatic detection applies again. When a person runs
the TUI, Mark Read also stores the acknowledgement ``htrac show`` stores
(``read_state.json``), so the CLI agrees; an agent acknowledges only by
posting.
Unread items hidden by the status/tag filters are still appended to the end
of the list.

The standard/wide table (``ItemTable``) keeps a multi-selection. Shift+click
on a row adds or removes it, starting from the row that was highlighted; Space
does the same for the highlighted row, for terminals that keep Shift+click for
their own text selection and never report it to the app. Selected rows carry a
check in the ``#`` column, the right panel shows a generic "(N items selected)"
message, and Mark Read / Mark Unread apply to every selected item with one
preferences save and one rebuild. Esc or a plain click clears the selection; a
rebuild drops selected items that are no longer listed; tree view and compact
tier have no multi-select and drop it.

See ADR-0013 §TUI for the responsive design specification.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from functools import partial
from pathlib import Path
from typing import Any, Callable, ClassVar, Mapping

from textual.app import App, ComposeResult
from textual.binding import BindingType
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.events import Click, MouseDown, MouseMove, MouseUp, Resize
from textual.message import Message
from textual.screen import ModalScreen
from textual.strip import Strip
from textual.widget import Widget
from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Footer,
    Header,
    Input,
    OptionList,
    Rule,
    Select,
    Static,
    TextArea,
    Tree,
)
from textual.widgets.option_list import Option
from textual.widgets.tree import TreeNode

from rich.text import Text as RichText

from hypergumbo_tracker import journal, user_state
from hypergumbo_tracker.hotspot_markup import render_hotspots
from hypergumbo_tracker.id_matching import build_item_id_pattern
from hypergumbo_tracker.item_nav_render import NavModalContent, build_nav_modal_content
from hypergumbo_tracker.read_state import (
    Reader,
    acknowledge,
    current_reader,
    read_state_path,
)
from hypergumbo_tracker.models import (
    author_label,
    status_label,
    CompiledItem,
    FieldSchema,
    Tier,
    default_status_for,
)
from hypergumbo_tracker.nav_history import NavigationHistory
from hypergumbo_tracker.search import ItemSearchIndex, search as search_items
from hypergumbo_tracker.store import (
    AmbiguousPrefixError,
    DiscussionRateLimitError,
    FrozenItemError,
    PersonAuthorityError,
    ItemNotFoundError,
    LockedFieldError,
)
from hypergumbo_tracker.trackerset import TierMovementError, TrackerSet


# ---------------------------------------------------------------------------
# Pure functions
# ---------------------------------------------------------------------------


def _compute_tier(w: int, h: int) -> str:
    """Return layout tier based on terminal dimensions.

    Thresholds from ADR-0013 responsive design matrix:
    - too-small: w < 40 or h < 16
    - compact: w < 60 or h < 20
    - wide: w > 120 and h > 38
    - standard: everything else
    """
    if w < 40 or h < 16:
        return "too-small"
    if w < 60 or h < 20:
        return "compact"
    if w > 120 and h > 38:
        return "wide"
    return "standard"


def _shortest_unique_prefix_len(ids: list[str]) -> int:
    """Return the minimum character count so every ID's prefix is unique.

    The algorithm extends from the kind prefix (e.g., "INV-", "WI-")
    incrementally until all prefixes are distinct, then snaps up to the
    next proquint syllable boundary (prefix + N complete ``-xxxxx`` pairs).
    Floor is prefix + 1 pair (e.g., ``INV-bolil`` = 9 chars) — never
    shows just the kind prefix alone.

    Returns 0 for an empty list.
    """
    if not ids:
        return 0

    # Find minimum prefix + 1 pair length for each ID
    # Proquint IDs: PREFIX-xxxxx-xxxxx-... where each pair is 6 chars (-xxxxx)
    # We need to find the character length where all prefixes are unique

    # Step 1: Find the minimum distinguishing raw char count
    max_len = max(len(id_) for id_ in ids)
    min_unique_len = 1
    for length in range(1, max_len + 1):
        prefixes = [id_[:length] for id_ in ids]
        if len(prefixes) == len(set(prefixes)):
            min_unique_len = length
            break
    else:
        # All IDs are identical up to the longest — use full length
        min_unique_len = max_len

    # Step 2: Snap up to the next proquint syllable boundary
    # Parse the first ID to understand the structure (all share the same
    # prefix structure within a kind, and we want the global max)
    result = 0
    for id_ in ids:
        parts = id_.split("-")
        if len(parts) <= 1:
            # Not a proquint — use raw length
            result = max(result, min_unique_len)
            continue

        prefix = parts[0]
        # prefix_len includes the trailing dash: "INV-" = 4
        prefix_len = len(prefix) + 1

        # Floor: prefix + 1 pair
        floor_len = prefix_len + len(parts[1]) if len(parts) > 1 else prefix_len

        # Snap min_unique_len to the next syllable boundary for this ID
        snapped = floor_len  # at least 1 pair
        cumulative = prefix_len
        for part in parts[1:]:
            cumulative += len(part)
            if cumulative >= min_unique_len:
                snapped = cumulative
                break
            cumulative += 1  # for the dash separator
            if cumulative >= min_unique_len:
                snapped = cumulative
                break
        else:
            # min_unique_len exceeds all pairs — use full ID
            snapped = len(id_)

        snapped = max(snapped, floor_len)
        result = max(result, snapped)

    return result


def _truncate_id(full_id: str, max_width: int) -> str:
    """Truncate proquint ID to fit column width.

    Proquint IDs follow the pattern PREFIX-xxxxx-xxxxx-xxxxx-xxxxx where each
    xxxxx is a 5-char syllable pair. Truncation preserves the prefix and as
    many syllable pairs as fit:

    - ≤10: prefix + 1 pair (with ellipsis)
    - 11-20: prefix + 2 pairs (with ellipsis if needed)
    - 21-32: prefix + 3-4 pairs (with ellipsis if needed)
    - >32: full ID
    """
    if len(full_id) <= max_width:
        return full_id

    # Split into prefix and syllable pairs
    parts = full_id.split("-")
    if len(parts) <= 1:
        # Not a proquint ID, just hard-truncate
        return full_id[:max_width - 1] + "…"

    prefix = parts[0]

    if max_width <= 10:
        # prefix + dash + 1 pair + ellipsis (len(parts) > 1 guaranteed above)
        candidate = f"{prefix}-{parts[1]}…"
        if len(candidate) <= max_width:
            return candidate
        return full_id[:max_width - 1] + "…"

    # Try progressively more pairs
    for n_pairs in range(len(parts) - 1, 0, -1):
        candidate = "-".join(parts[: n_pairs + 1])
        if n_pairs < len(parts) - 1:
            candidate += "…"
        if len(candidate) <= max_width:
            return candidate

    return full_id[:max_width - 1] + "…"


def _warning_mark(item: CompiledItem) -> str:
    """The wide table's warning column: a cross-tier conflict, or ops whose
    signature failed (ADR-0066 decision 8, the TUI's error indicator)."""
    return "\u26a0" if item.cross_tier_conflict or item.rejected_ops else ""


def _format_timestamp(iso_ts: str) -> str:
    """Convert ISO 8601 timestamp to compact display format.

    Converts ``"2026-02-15T10:30:45Z"`` → ``"2026-02-15 10:30"``.
    Returns ``""`` for empty input.  Short/malformed strings are returned
    as-is (graceful truncation).
    """
    if not iso_ts:
        return ""
    # Replace 'T' separator and truncate to minute precision
    readable = iso_ts.replace("T", " ")
    # "2026-02-15 10:30:45Z" → take first 16 chars "2026-02-15 10:30"
    if len(readable) >= 16:
        return readable[:16]
    return readable.rstrip("Z")


def _is_human_unread(
    item: CompiledItem,
    human_read_state: dict[str, dict[str, object]],
    reader: Reader,
) -> bool:
    """Whether *item* holds a message unread to *reader* (the account running
    the TUI), by the rule the CLI uses (``read_state``): after the reader's
    own last message or stored acknowledgement, and written by someone else.

    A Mark Read / Mark Unread override in *human_read_state* takes precedence
    until the discussion length changes (new entries arrived since it was
    set). State per item: ``{"read": bool, "discussion_len": int}``; the
    preference key keeps its stored name.
    """
    override = human_read_state.get(item.id)
    if override is not None:
        stored_len = override.get("discussion_len", 0)
        if stored_len == len(item.discussion):
            return not override.get("read", True)
        # Override is stale — fall through to the reader's rule
    return reader.has_unread(item, from_persons=False)


def _item_title_text(
    item: CompiledItem,
    human_read_state: dict[str, dict[str, object]],
    reader: Reader,
) -> str:
    """Build the display title for an item with frozen/unread indicators.

    Prepends 🔵 for human-unread items and 🧊 for frozen items.
    When both apply, the blue dot comes first: ``🔵 🧊 Title``.
    """
    prefix = ""
    if item.frozen:
        prefix = "\U0001f9ca "
    if _is_human_unread(item, human_read_state, reader):
        prefix = "\U0001f535 " + prefix
    return prefix + item.title


def _format_activity_lines(item: CompiledItem, limit: int = 10) -> list[str]:
    """Format discussion entries as compact activity log lines.

    Returns a list of lines like ``"2026-02-15 10:30 [agent]: message"``.
    When discussion has more than *limit* entries, shows only the last
    *limit* with a ``"showing last N of M"`` header.  Returns
    ``["No recent activity"]`` when discussion is empty.

    Tombstoned entries (WI-zonur) are suppressed; a single
    ``(not shown: N deleted messages)`` footer is appended when N > 0.

    Prepends a ``[20+ msgs]`` badge when 20 or more non-deleted entries
    remain.
    """
    # Filter tombstones first so the "no recent activity" / 20+ / limit
    # logic operates on the user-visible set.
    visible = [e for e in item.discussion if not e.is_tombstoned]
    hidden = len(item.discussion) - len(visible)

    if not visible:
        if hidden > 0:
            return [f"(not shown: {hidden} deleted messages)"]
        return ["No recent activity"]

    entries = visible
    lines: list[str] = []

    if len(entries) >= 20:
        lines.append("\\[20+ msgs]")

    if len(entries) > limit:
        lines.append(f"(showing last {limit} of {len(entries)} entries)")
        entries = entries[-limit:]

    from hypergumbo_tracker.preview import (
        extract_svg_paths,
        format_preview_placeholder,
    )

    for entry in entries:
        ts = _format_timestamp(entry.at)
        # The `<ts> [by]:` prefix is rendered bold + underlined so the
        # message-boundary is easy to scan when the activity pane is dense.
        lines.append(
            f"[bold underline]{ts} \\[{_escape_user(author_label(entry.by, entry.actor, entry.principal))}]:[/] "
            f"{_escape_user(entry.message)}",
        )

        # Detect SVG paths and add inline preview placeholders (ADR-0020)
        svg_paths = extract_svg_paths(entry.message)
        for svg_path_str in svg_paths:
            svg_path = Path(svg_path_str)
            if svg_path.is_file():
                lines.append(f"  {format_preview_placeholder(svg_path_str)}")
            elif not svg_path.exists():
                lines.append(f"  \\[screenshot: {svg_path.name} — file not found]")

    if hidden > 0:
        lines.append(f"(not shown: {hidden} deleted messages)")

    return lines


_TIER_INDICATOR = {
    Tier.CANONICAL: "C",
    Tier.WORKSPACE: "W",
    Tier.STEALTH: "S",
}

# Prefix of the ``#`` cell of a row in the multi-selection.
_SELECT_MARK = "\u2713"


def _label(name: str) -> str:
    """Wrap a structural field label in Rich bold-reverse markup.

    Escapes any literal ``[`` characters (e.g. ``[locked]``, ``[20+ msgs]``)
    so Rich doesn't swallow them as style tags.  The ``Static`` widget
    already renders Rich text, so the markup is applied automatically.
    """
    escaped = name.replace("[", "\\[")
    return f"[bold reverse]{escaped}[/]"


def _escape_user(text: str) -> str:
    """Escape user-controlled text so Rich's markup parser leaves it alone.

    User content (titles, descriptions, field values, discussion messages,
    tags) may contain ``[`` characters that are not intended as Rich
    markup.  Examples: shell snippets like ``[ -z "$x" ]``, format
    strings like ``[%h] %s``, bracketed metadata like ``[experimental]``.

    ``_format_detail_lines`` and ``_format_activity_lines`` interpolate
    these values into a string that is later passed to
    ``Static.update`` → ``Text.from_markup``.  Without escaping, the
    markup parser tries to interpret the user's brackets as style tags
    and raises ``rich.errors.MarkupError`` (WI-difij).

    Only ``[`` needs escaping — Rich treats unmatched ``]`` as literal.
    Backslashes do *not* need escaping for the markup parser; they pass
    through as-is.
    """
    return text.replace("[", "\\[")


def _collapse_double_spacing(text: str) -> str:
    """Remove artificial double-spacing from multi-line text.

    Descriptions stored via YAML block scalars often end up with ``\\n\\n``
    between every line (a storage artifact). When the text has *no* single
    ``\\n`` between content lines — i.e. every line break is ``\\n\\n`` — we
    collapse to single-spaced.  If the text contains a mix of ``\\n`` and
    ``\\n\\n``, the ``\\n\\n`` are intentional paragraph breaks and are kept.
    """
    stripped = text.strip()
    if not stripped:
        return stripped
    # Split on \n\n (blank-line boundaries) — if there are NO single-\n
    # joins between content lines, every break is double-spaced.
    paragraphs = re.split(r"\n{2,}", stripped)
    has_single_newline = any("\n" in p for p in paragraphs)
    if has_single_newline:
        # Mixed: preserve paragraph breaks (join with blank line)
        return "\n\n".join(paragraphs)
    # All-double-spaced: collapse to single-spaced
    return "\n".join(paragraphs)


def _collect_all_tags(
    items: list[CompiledItem], well_known_tags: list[str],
) -> list[str]:
    """Return deduplicated, sorted list of all tags across items and config.

    Merges tags found on items with *well_known_tags* so pre-configured
    tags always appear in the filter panel even when no item carries them.
    """
    tags: set[str] = set()
    for item in items:
        tags.update(item.tags)
    tags.update(well_known_tags)
    return sorted(tags)


def _compute_fav_5(
    toggle_sessions: list[dict[str, int]],
    max_sessions: int = 9,
) -> list[str]:
    """Compute the "Fav 5" filter entries from recent toggle history.

    Sums toggle counts across the most recent *max_sessions* sessions.
    Returns the top 5 keys by summed count, ties broken alphabetically.
    Keys with zero total count are excluded.
    """
    recent = toggle_sessions[-max_sessions:] if toggle_sessions else []
    totals: dict[str, int] = {}
    for session in recent:
        for key, count in session.items():
            totals[key] = totals.get(key, 0) + count
    # Exclude zeros
    totals = {k: v for k, v in totals.items() if v > 0}
    # Sort by count desc, then alphabetically
    ranked = sorted(totals.keys(), key=lambda k: (-totals[k], k))
    return sorted(ranked[:5])


def _format_filter_entry(
    idx: int, label: str, is_hidden: bool, count: int,
    is_fav: bool = False,
) -> str:
    """Format a single filter panel entry with Rich markup.

    Args:
        idx: 1-based shortcut number. 0 means no shortcut (entries beyond 9).
        label: Status or tag name.
        is_hidden: Whether items matching this filter are currently hidden.
        count: Number of items matching this label.
        is_fav: Whether this entry is in the Fav 5.

    Returns Rich markup like ``[1] [X] ★ done (12)`` with dim styling
    when hidden.
    """
    num = f"\\[{idx}]" if idx > 0 else "   "
    check = "\\[X]" if is_hidden else "\\[ ]"
    star = " ★" if is_fav else ""
    text = f"{num} {check}{star} {label} ({count})"
    if is_hidden:
        return f"[dim]{text}[/dim]"
    return text


_PREFS_DEFAULTS: dict[str, Any] = {
    "hidden_statuses": [],
    "display_order": [],
    "hidden_tags": [],
    "toggle_sessions": [],
    "last_filters": {"hidden_statuses": [], "hidden_tags": []},
    "hide_tagged": False,
    "human_read_state": {},
    # Recorded in prefs so the user can always find the forensic log,
    # even after XDG_CACHE_HOME changes or hypergumbo upgrades.
    "race_log_path": "",
}

_MAX_TOGGLE_SESSIONS = 9

# Seconds between background polls for external tracker writes. When a
# separate process (the agent CLI in another terminal, the tracker's
# auto-sync merging in remote changes, etc.) appends to the shared ops
# files, the TUI notices on the next tick and calls _reload_after_write
# to refresh its view without losing cursor position, scroll offset,
# filter text, or in-flight compose text. Override via the
# ``HTRAC_RELOAD_INTERVAL`` environment variable (value in seconds).
_TUI_RELOAD_INTERVAL: float = float(os.environ.get("HTRAC_RELOAD_INTERVAL", "5.0"))


_PREFS_FILENAME = "tui_preferences.json"


def tui_preferences_path(
    tracker_root: Path, *, environ: Mapping[str, str] | None = None,
) -> Path:
    """Where THIS user's TUI preferences for THIS clone live (INV-rugid).

    ``$XDG_STATE_HOME/hypergumbo-tracker/<repo-id>/tui_preferences.json``
    (``~/.local/state`` when unset), ``<repo-id>`` being the key the ops journal
    uses for the same clone, so one rule places all three per-clone stores and
    only the root differs by who must own the data: the journal under the agent
    home, the protected config under ``/etc``, this file under each user's home.

    The file lives outside the checkout so ``git clean -xdf`` cannot remove it,
    and per user because a single copy in the shared, group-writable checkout
    would let one account's save replace another's preferences.
    """
    root = user_state.xdg_state_home(environ)
    toplevel = user_state.clone_toplevel(tracker_root)
    return root / "hypergumbo-tracker" / journal._repo_id(toplevel) / _PREFS_FILENAME


def load_tui_preferences_migrating(path: Path, legacy: Path) -> dict[str, Any]:
    """Load from ``path``; on first use, carry an in-repo ``legacy`` file over.

    When ``path`` is absent and ``legacy`` exists, its preferences are read and
    written to ``path`` once, so an upgrade loses nothing and needs no step.
    ``legacy`` is never modified or deleted.
    """
    if path.is_file() or not legacy.is_file():
        return _load_tui_preferences(path)
    prefs = _load_tui_preferences(legacy)
    _save_tui_preferences(
        path, set(prefs["hidden_statuses"]), list(prefs["display_order"]),
        hidden_tags=set(prefs["hidden_tags"]),
        toggle_sessions=list(prefs["toggle_sessions"]),
        last_filters=prefs["last_filters"],
        hide_tagged=bool(prefs["hide_tagged"]),
        human_read_state=prefs["human_read_state"],
        race_log_path=prefs["race_log_path"] or None,
    )
    return prefs


def _load_tui_preferences(path: Path) -> dict[str, Any]:
    """Load TUI preferences from disk. Returns defaults on missing/corrupt file.

    Supports version 1 (hidden_statuses, display_order only) and version 2
    (adds hidden_tags, toggle_sessions, last_filters, hide_tagged,
    human_read_state and, when recorded, race_log_path).  Missing v2 keys in a
    v1 file are filled with defaults.  A legacy ``toggle_counts`` flat dict
    is migrated to a single-element ``toggle_sessions`` list.

    Returns a dict with all v2 keys populated.
    """
    defaults = dict(_PREFS_DEFAULTS)
    defaults["last_filters"] = dict(_PREFS_DEFAULTS["last_filters"])
    if not path.is_file():
        return defaults
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return defaults
        hs = data.get("hidden_statuses", [])
        do = data.get("display_order", [])
        if not isinstance(hs, list) or not isinstance(do, list):
            return defaults
        hrs_raw = data.get("human_read_state", {})
        hrs = hrs_raw if isinstance(hrs_raw, dict) else {}
        rlp = data.get("race_log_path", "")
        result: dict[str, Any] = {
            "hidden_statuses": hs,
            "display_order": do,
            "hidden_tags": data.get("hidden_tags", []),
            "toggle_sessions": data.get("toggle_sessions", []),
            "last_filters": data.get(
                "last_filters",
                {"hidden_statuses": [], "hidden_tags": []},
            ),
            "hide_tagged": data.get("hide_tagged", False),
            "human_read_state": hrs,
            "race_log_path": rlp if isinstance(rlp, str) else "",
        }
        # Migrate legacy flat toggle_counts → single-element sessions list
        if not result["toggle_sessions"] and "toggle_counts" in data:
            tc = data["toggle_counts"]
            if isinstance(tc, dict) and tc:
                result["toggle_sessions"] = [tc]
        return result
    except (json.JSONDecodeError, OSError):
        return defaults


def _save_tui_preferences(
    path: Path,
    hidden_statuses: set[str],
    display_order: list[str],
    *,
    hidden_tags: set[str] | None = None,
    toggle_sessions: list[dict[str, int]] | None = None,
    last_filters: dict[str, list[str]] | None = None,
    hide_tagged: bool = False,
    human_read_state: dict[str, dict[str, object]] | None = None,
    race_log_path: str | None = None,
) -> bool:
    """Persist TUI preferences to disk.

    Writes a JSON file with ``version``, ``hidden_statuses`` and
    ``display_order``. When any v2 keyword argument is passed (for
    *hide_tagged*, when it is true) it writes
    version 2 and adds ``hidden_tags``, ``toggle_sessions``,
    ``last_filters``, ``hide_tagged``, ``human_read_state`` and, when
    *race_log_path* is not ``None``, ``race_log_path``; otherwise it
    writes version 1 with only the first three keys, dropping every v2
    key from the file.  Creates parent directories as needed.

    ``toggle_sessions`` is capped to the most recent 9 entries.

    Returns ``True`` on success, ``False`` if the write failed (e.g.
    permission denied).  Callers should tolerate failure gracefully —
    preferences are best-effort and must never crash the TUI.
    """
    sessions = list(toggle_sessions) if toggle_sessions else []
    if len(sessions) > _MAX_TOGGLE_SESSIONS:
        sessions = sessions[-_MAX_TOGGLE_SESSIONS:]
    has_v2 = hidden_tags is not None or toggle_sessions is not None or last_filters is not None or hide_tagged or human_read_state is not None or race_log_path is not None
    data: dict[str, Any] = {
        "version": 2 if has_v2 else 1,
        "hidden_statuses": sorted(hidden_statuses),
        "display_order": list(display_order),
    }
    if has_v2:
        data["hidden_tags"] = sorted(hidden_tags) if hidden_tags else []
        data["toggle_sessions"] = sessions
        data["last_filters"] = last_filters or {
            "hidden_statuses": [], "hidden_tags": [],
        }
        data["hide_tagged"] = hide_tagged
        data["human_read_state"] = human_read_state or {}
        if race_log_path is not None:
            data["race_log_path"] = race_log_path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Atomic write: temp-file + os.replace. Non-atomic write_text can
        # leave the file in a partial state when interrupted (kill, OOM)
        # or racing against concurrent writes in the same dir. A partial
        # or empty file would corrupt all the v2 prefs.
        #
        # Permission preservation: tempfile.mkstemp creates files with
        # mode 0600 by default. After os.replace, the destination inode
        # is the new (tight-permission) one — silently destroying any
        # group-readable / group-writable bits the existing file had.
        # The tracker is designed to leverage OS user permissions
        # (some files are deliberately user-only, others are shared via
        # a project group), so the right behavior is to PRESERVE
        # whatever mode the existing file has. A new file has no prior
        # mode to preserve and keeps the mkstemp default.
        import stat as _stat
        try:
            preserve_mode = _stat.S_IMODE(path.stat().st_mode)
        except OSError:
            preserve_mode = None
        tmp_fd, tmp_path = tempfile.mkstemp(
            prefix=path.name + ".", suffix=".tmp", dir=str(path.parent),
        )
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
                f.write(json.dumps(data, indent=2) + "\n")
                f.flush()
                os.fsync(f.fileno())
            if preserve_mode is not None:
                os.chmod(tmp_path, preserve_mode)
            os.replace(tmp_path, path)
        except OSError:
            try:
                os.unlink(tmp_path)
            except OSError:  # pragma: no cover
                pass
            return False
    except OSError:  # pragma: no cover
        return False
    return True


def _apply_custom_order(
    items: list[CompiledItem],
    custom_order: list[str],
) -> list[CompiledItem]:
    """Reorder items per custom display order.

    Items in *custom_order* appear first, in that order.
    Remaining items appear after, in their original (default) sort order.
    Stale IDs (not matching any item) are silently skipped.
    """
    id_to_item = {item.id: item for item in items}
    ordered: list[CompiledItem] = []
    seen: set[str] = set()
    for item_id in custom_order:
        if item_id in id_to_item and item_id not in seen:
            ordered.append(id_to_item[item_id])
            seen.add(item_id)
    for item in items:
        if item.id not in seen:
            ordered.append(item)
    return ordered


def _build_dep_index(
    items: list[CompiledItem],
) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """Build blockers/dependents maps from item isbefore-links.

    Semantics: ``X.isbefore = [Y]`` means **X blocks Y** (X must finish before
    Y can start). This matches the CLI's interpretation — see
    ``_describe_changes`` in ``cli.py`` which logs ``"{id} now blocks
    {label}"`` when anything is added to ``new.isbefore``, and the
    ``--add-blocked-by`` help text which describes the inverse relationship.

    Returns ``(blockers_of, dependents_of)`` where:
    - ``blockers_of[id]`` = list of IDs that *block* this item
      (i.e. items whose ``isbefore`` field contains this ID)
    - ``dependents_of[id]`` = list of IDs that this item *blocks*
      (i.e. this item's own ``isbefore`` field, filtered to valid IDs)

    Dangling references (IDs not present in *items*) are silently dropped.
    """
    valid_ids = {item.id for item in items}
    blockers_of: dict[str, list[str]] = {}
    dependents_of: dict[str, list[str]] = {}
    for item in items:
        valid_isbefore = [b for b in item.isbefore if b in valid_ids]
        if valid_isbefore:
            dependents_of[item.id] = valid_isbefore
            for b in valid_isbefore:
                blockers_of.setdefault(b, []).append(item.id)
    return blockers_of, dependents_of


def _compute_chain(
    item_id: str,
    blockers_of: dict[str, list[str]],
    dependents_of: dict[str, list[str]],
) -> tuple[list[str], list[str], list[str], list[str]]:
    """Compute the dependency chain around *item_id* via BFS.

    Returns ``(direct_up, trans_up, direct_down, trans_down)`` where:
    - ``direct_up``: items that directly block *item_id* (depth 1 upward)
    - ``trans_up``: items that transitively block *item_id* (depth > 1)
    - ``direct_down``: items directly blocked by *item_id* (depth 1 downward)
    - ``trans_down``: items transitively blocked by *item_id* (depth > 1)

    Cycle-safe via visited sets.
    """
    def _bfs(start: str, graph: dict[str, list[str]]) -> tuple[list[str], list[str]]:
        direct: list[str] = []
        transitive: list[str] = []
        visited: set[str] = {start}
        queue: list[tuple[str, int]] = [(start, 0)]
        while queue:
            current, depth = queue.pop(0)
            for neighbor in graph.get(current, []):
                if neighbor not in visited:
                    visited.add(neighbor)
                    if depth == 0:
                        direct.append(neighbor)
                    else:
                        transitive.append(neighbor)
                    queue.append((neighbor, depth + 1))
        return direct, transitive

    direct_up, trans_up = _bfs(item_id, blockers_of)
    direct_down, trans_down = _bfs(item_id, dependents_of)
    return direct_up, trans_up, direct_down, trans_down


def _dep_pill_id(full_id: str) -> str:
    """Truncate an ID for dep pill display: prefix + first syllable pair.

    ``"INV-babab-dabab-fabab-habab"`` → ``"INV-babab"``
    ``"WI-dabab"`` → ``"WI-dabab"`` (already short)
    """
    parts = full_id.split("-")
    if len(parts) <= 2:
        return full_id
    return f"{parts[0]}-{parts[1]}"


def _format_dep_pills(
    item_id: str,
    blockers_of: dict[str, list[str]],
    dependents_of: dict[str, list[str]],
    max_pills: int = 2,
    hidden_ids: set[str] | None = None,
) -> str:
    """Format dependency pills as Rich markup for DataTable display.

    Returns a string like ``← INV-babab  → WI-dabab`` with Rich color markup.
    Blockers use dark_orange (←), dependents use green (→).
    If a dep ID is in *hidden_ids*, italic weight is used instead of bold
    to signal that the item is currently filtered out of the table.
    If total deps exceed *max_pills*, shows first few + ``+N``.
    Returns empty string when no deps exist.
    """
    blockers = blockers_of.get(item_id, [])
    deps = dependents_of.get(item_id, [])
    if not blockers and not deps:
        return ""

    pills: list[str] = []
    remaining = max_pills

    for b in blockers:
        if remaining <= 0:
            break
        weight = "italic" if hidden_ids and b in hidden_ids else "bold"
        pills.append(f"[{weight} dark_orange]← {_dep_pill_id(b)}[/]")
        remaining -= 1

    for d in deps:
        if remaining <= 0:
            break
        weight = "italic" if hidden_ids and d in hidden_ids else "bold"
        pills.append(f"[{weight} green]→ {_dep_pill_id(d)}[/]")
        remaining -= 1

    overflow = len(blockers) + len(deps) - max_pills
    if overflow > 0:
        pills.append(f"[dim]+{overflow}[/]")

    return " ".join(pills)


def _format_detail_lines(
    item: CompiledItem,
    tier: str = "standard",
    fields_schema: dict[str, FieldSchema] | None = None,
    blockers_of: dict[str, list[str]] | None = None,
) -> list[str]:
    """Format a CompiledItem into lines for detail display.

    Used by both compact (stacked) and standard/wide (side-panel) detail views.
    Returns a list of lines suitable for joining with newlines.

    When *tier* is ``"wide"``, shows timestamps and conflict status in the
    detail panel, but suppresses the inline discussion section (the activity
    panel handles it instead).

    Each locked field carries its own ``[locked]`` indicator.
    When *fields_schema* is provided, known fields render in schema
    declaration order with descriptions; unknown fields go under ``Other``.
    The inline discussion header carries a ``[20+ msgs]`` badge when 20 or
    more non-deleted entries remain.
    """
    lines: list[str] = []
    if item.frozen:
        lines.append("[bold cyan]*** FROZEN ***[/bold cyan]")
    lines.append(f"{_label('Title:')} {_escape_user(item.title)}")
    lines.append(f"{_label('ID:')} {item.id}")

    lock_s = " [locked]" if "status" in item.locked_fields else ""
    lines.append(f"{_label(f'Status{lock_s}:')} {status_label(item.status)}")

    lock_p = " [locked]" if "priority" in item.locked_fields else ""
    lines.append(f"{_label(f'Priority{lock_p}:')} P{item.priority}")

    tier_str = item.tier.value if item.tier else "unknown"
    lines.append(f"{_label('Tier:')} {tier_str}")

    if tier == "wide":
        if item.created_at:
            lines.append(f"{_label('Created:')} {_format_timestamp(item.created_at)}")
        if item.updated_at:
            lines.append(f"{_label('Updated:')} {_format_timestamp(item.updated_at)}")
        if item.cross_tier_conflict:
            lines.append(f"{_label('Cross-tier conflict:')} YES")
    if item.rejected_ops:
        lines.append(
            f"{_label('Signature failures:')} {len(item.rejected_ops)} op(s) "
            "(htrac validate lists them)"
        )

    if item.tags:
        tags_text = ", ".join(_escape_user(t) for t in item.tags)
        lines.append(f"{_label('Tags:')} {tags_text}")
    if item.parent:
        lines.append(f"{_label('Parent:')} {item.parent}")

    if item.isbefore:
        lock_b = " [locked]" if "isbefore" in item.locked_fields else ""
        lines.append(f"{_label(f'Blocks{lock_b}:')} {', '.join(item.isbefore)}")
    if blockers_of and item.id in blockers_of:
        lines.append(f"{_label('Blocked by:')} {', '.join(blockers_of[item.id])}")

    lock_desc = " [locked]" if "description" in item.locked_fields else ""
    if item.description:
        desc = _escape_user(_collapse_double_spacing(item.description))
        lines.append(f"\n{_label(f'Description{lock_desc}:')}\n{desc}")

    if item.fields:
        if fields_schema:
            lines.append(f"\n{_label('Fields:')}")
            # Known fields in schema declaration order
            for fname, fschema in fields_schema.items():
                if fname in item.fields:
                    flabel = f" ({fschema.description})" if fschema.description else ""
                    lock = " [locked]" if fname in item.locked_fields else ""
                    value = _escape_user(str(item.fields[fname]))
                    lines.append(f"  {_label(f'{fname}{flabel}{lock}:')} {value}")
            # Unknown fields (not in schema)
            unknown = {k: v for k, v in item.fields.items() if k not in fields_schema}
            if unknown:
                lines.append(f"\n  {_label('Other:')}")
                for k, v in unknown.items():
                    lock = " [locked]" if k in item.locked_fields else ""
                    lines.append(f"    {_label(f'{k}{lock}:')} {_escape_user(str(v))}")
        else:
            lines.append(f"\n{_label('Fields:')}")
            for k, v in item.fields.items():
                lock = " [locked]" if k in item.locked_fields else ""
                lines.append(f"  {_label(f'{k}{lock}:')} {_escape_user(str(v))}")

    # In wide mode, discussion is shown in the activity panel
    if tier != "wide" and item.discussion:
        # Suppress tombstoned entries; surface the count via footer (WI-zonur).
        visible = [e for e in item.discussion if not e.is_tombstoned]
        hidden = len(item.discussion) - len(visible)
        count = len(visible)
        badge = " [20+ msgs]" if count >= 20 else ""
        lock_d = " [locked]" if "discussion" in item.locked_fields else ""
        lines.append(f"\n{_label(f'Discussion{lock_d} ({count} entries){badge}:')}")
        for entry in visible[-5:]:
            lines.append(
                f"  \\[{entry.at}] {_escape_user(author_label(entry.by, entry.actor, entry.principal))}: {_escape_user(entry.message)}"
            )
        if hidden > 0:
            lines.append(f"  (not shown: {hidden} deleted messages)")

    return lines


# ---------------------------------------------------------------------------
# Shared modal CSS factory
# ---------------------------------------------------------------------------


def _modal_css(cls_name: str) -> str:
    """Generate Textual CSS for a ModalScreen subclass.

    Wraps ``align: center middle`` in a selector matching *cls_name* so the
    stylesheet parser doesn't reject bare properties.
    """
    return f"""
    {cls_name} {{
        align: center middle;
    }}

    #modal-dialog {{
        width: 60;
        height: auto;
        max-height: 80%;
        overflow-y: auto;
        border: thick $accent;
        padding: 1 2;
        background: $surface;
    }}

    #modal-title {{
        text-align: center;
        text-style: bold;
        margin-bottom: 1;
    }}

    .modal-buttons {{
        height: 3;
        align: center middle;
        margin-top: 1;
    }}

    .modal-buttons Button {{
        margin: 0 1;
    }}
"""

# ---------------------------------------------------------------------------
# Modal screens
# ---------------------------------------------------------------------------


class DiscussScreen(ModalScreen[str | None]):
    """Modal for adding a discussion entry to a tracker item.

    Presents a single-line Input for the message. Submit returns the message
    string; Cancel or Escape returns None.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "cancel", "Cancel"),
    ]

    DEFAULT_CSS = _modal_css("DiscussScreen")

    def __init__(self, item_id: str, item_title: str) -> None:
        super().__init__()
        self._item_id = item_id
        self._item_title = item_title

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            yield Static(f"Discuss: {self._item_title}", id="modal-title")
            yield Input(placeholder="Enter message...", id="discuss-input")
            with Horizontal(classes="modal-buttons"):
                yield Button("Submit", variant="primary", id="submit")
                yield Button("Cancel", id="cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "submit":
            value = self.query_one("#discuss-input", Input).value.strip()
            self.dismiss(value if value else None)
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ConfirmScreen(ModalScreen[bool]):
    """Reusable confirmation dialog with Yes/No buttons.

    Returns True if confirmed, False if cancelled. Used by ``D``
    (clear discussion) and ``R`` (repair drift).
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "cancel", "Cancel"),
    ]

    DEFAULT_CSS = _modal_css("ConfirmScreen")

    def __init__(self, message: str) -> None:
        super().__init__()
        self._message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            yield Static(self._message, id="modal-title")
            with Horizontal(classes="modal-buttons"):
                yield Button("Yes", variant="warning", id="yes")
                yield Button("No", variant="primary", id="no")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")

    def action_cancel(self) -> None:
        self.dismiss(False)


class TierMoveScreen(ModalScreen[str | None]):
    """Modal for tier movement operations.

    Shows available moves based on the item's current tier:
    - canonical → demote to workspace
    - workspace → promote to canonical, or stealth
    - stealth → unstealth to workspace

    Returns the chosen move string or None if cancelled.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "cancel", "Cancel"),
    ]

    DEFAULT_CSS = _modal_css("TierMoveScreen")

    def __init__(self, item_id: str, current_tier: Tier | None) -> None:
        super().__init__()
        self._item_id = item_id
        self._current_tier = current_tier

    def compose(self) -> ComposeResult:
        options = self._available_moves()
        tier_str = self._current_tier.value if self._current_tier else "unknown"
        with Vertical(id="modal-dialog"):
            yield Static(f"Move from: {tier_str}", id="modal-title")
            if options:
                yield Select[str](
                    options, id="move-select", allow_blank=False,
                )
            else:
                yield Static("No moves available for this tier")
            with Horizontal(classes="modal-buttons"):
                yield Button("Move", variant="primary", id="submit")
                yield Button("Cancel", id="cancel")

    def _available_moves(self) -> list[tuple[str, str]]:
        if self._current_tier == Tier.CANONICAL:
            return [("Demote to workspace", "demote")]
        if self._current_tier == Tier.WORKSPACE:
            return [
                ("Promote to canonical", "promote"),
                ("Stealth", "stealth"),
            ]
        if self._current_tier == Tier.STEALTH:
            return [("Unstealth to workspace", "unstealth")]
        return []

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "submit":
            try:
                select = self.query_one("#move-select", Select)
            except Exception:
                self.dismiss(None)
                return
            if select.value is not Select.BLANK:
                self.dismiss(str(select.value))
            else:  # pragma: no cover
                self.dismiss(None)
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class NewItemScreen(ModalScreen[dict[str, Any] | None]):
    """Modal for creating a new tracker item.

    Presents fields for kind, title, status, priority, tier, and description.
    When a kind with ``allowed_statuses`` is selected, the status dropdown
    is filtered to only show those statuses.
    Returns a dict suitable for ``TrackerSet.add(**result)`` or None if
    cancelled.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "cancel", "Cancel"),
    ]

    DEFAULT_CSS = _modal_css("NewItemScreen")

    def __init__(
        self,
        kinds: list[str],
        statuses: list[str],
        kinds_config: dict[str, Any] | None = None,
        default_status: Callable[[str], str] | None = None,
    ) -> None:
        super().__init__()
        self._kinds = kinds
        self._statuses = statuses
        self._kinds_config = kinds_config or {}
        # kind -> the status ``add`` gives it (models.default_status_for);
        # None preselects the first status listed.
        self._default_status = default_status

    def _preselected_status(self, kind: str, statuses: list[str]) -> str | None:
        """The status the dialog shows first for ``kind``: what ``add`` would
        choose when given none, if it is offered."""
        if self._default_status is None or not kind:
            return None
        chosen = self._default_status(kind)
        return chosen if chosen in statuses else None

    def _statuses_for_kind(self, kind: str) -> list[str]:
        """Return statuses allowed for the given kind, or all statuses."""
        kc = self._kinds_config.get(kind)
        if kc is not None and kc.allowed_statuses is not None:
            return list(kc.allowed_statuses)
        return self._statuses

    def compose(self) -> ComposeResult:
        kind_options: list[tuple[str, str]] = [(k, k) for k in self._kinds]
        # Initial status options based on first kind
        initial_kind = self._kinds[0] if self._kinds else ""
        initial_statuses = self._statuses_for_kind(initial_kind)
        status_options: list[tuple[str, str]] = [
            (status_label(s), s) for s in initial_statuses
        ]
        tier_options: list[tuple[str, str]] = [
            ("workspace", "workspace"),
            ("canonical", "canonical"),
            ("stealth", "stealth"),
        ]
        with Vertical(id="modal-dialog"):
            yield Static("New Item", id="modal-title")
            yield Static("Kind:")
            yield Select[str](kind_options, id="kind-select", allow_blank=False)
            yield Static("Title:")
            yield Input(placeholder="Title", id="title-input")
            yield Static("Status:")
            preselected = self._preselected_status(initial_kind, initial_statuses)
            yield Select[str](
                status_options, id="status-select", allow_blank=False,
                value=Select.BLANK if preselected is None else preselected,
            )
            yield Static("Priority:")
            yield Input(
                placeholder="Priority (0-9)", id="priority-input", value="2",
            )
            yield Static("Tier:")
            yield Select[str](
                tier_options, id="tier-select", allow_blank=False,
            )
            yield Static("Description:")
            yield Input(placeholder="Description (optional)", id="desc-input")
            with Horizontal(classes="modal-buttons"):
                yield Button("Create", variant="primary", id="submit")
                yield Button("Cancel", id="cancel")

    def on_select_changed(self, event: Select.Changed) -> None:
        """When kind changes, update status dropdown to allowed statuses."""
        if event.select.id != "kind-select":
            return
        kind = str(event.value)
        new_statuses = self._statuses_for_kind(kind)
        status_select = self.query_one("#status-select", Select)
        new_options = [(status_label(s), s) for s in new_statuses]
        status_select.set_options(new_options)
        preselected = self._preselected_status(kind, new_statuses)
        if preselected is not None:
            status_select.value = preselected

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "submit":
            title = self.query_one("#title-input", Input).value.strip()
            if not title:
                self.dismiss(None)
                return
            kind = str(self.query_one("#kind-select", Select).value)
            status = str(self.query_one("#status-select", Select).value)
            tier_str = str(self.query_one("#tier-select", Select).value)
            tier_map = {
                "workspace": Tier.WORKSPACE,
                "canonical": Tier.CANONICAL,
                "stealth": Tier.STEALTH,
            }
            tier = tier_map.get(tier_str, Tier.WORKSPACE)
            priority_str = self.query_one("#priority-input", Input).value.strip()
            try:
                priority = int(priority_str)
            except ValueError:
                priority = 2
            desc = self.query_one("#desc-input", Input).value.strip()
            result: dict[str, Any] = {
                "kind": kind,
                "title": title,
                "status": status,
                "priority": priority,
                "tier": tier,
            }
            if desc:
                result["description"] = desc
            self.dismiss(result)
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class EditItemScreen(ModalScreen[dict[str, Any] | None]):
    """Modal for editing an existing tracker item.

    Pre-populated with the item's current values. When the item's kind has
    ``allowed_statuses``, the status dropdown is filtered to only those.
    Returns a dict with ``set_fields``, ``add_fields``, and ``remove_fields``
    keys suitable for ``TrackerSet.update()``, or None if cancelled or
    nothing changed.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "cancel", "Cancel"),
    ]

    DEFAULT_CSS = _modal_css("EditItemScreen")

    def __init__(
        self,
        item: CompiledItem,
        statuses: list[str],
        kinds_config: dict[str, Any] | None = None,
    ) -> None:
        super().__init__()
        self._item = item
        # Filter statuses by kind's allowed_statuses if applicable
        kc = (kinds_config or {}).get(item.kind)
        if kc is not None and kc.allowed_statuses is not None:
            self._statuses = list(kc.allowed_statuses)
        else:
            self._statuses = list(statuses)
        # Ensure the item's current status is always an option, even if
        # it was removed from allowed_statuses — otherwise the Select
        # widget raises InvalidSelectValueError.  Track it as deprecated
        # so compose() can render it dimmed.
        self._deprecated_status: str | None = None
        if item.status not in self._statuses:
            self._statuses.insert(0, item.status)
            self._deprecated_status = item.status

    def compose(self) -> ComposeResult:
        status_options: list[tuple[RichText | str, str]] = []
        for s in self._statuses:
            if s == self._deprecated_status:
                label = RichText.from_markup(f"[dim]{status_label(s)} (deprecated)[/dim]")
                status_options.append((label, s))
            else:
                status_options.append((status_label(s), s))

        with Vertical(id="modal-dialog"):
            yield Static(f"Edit: {self._item.title}", id="modal-title")
            yield Static("Status:")
            yield Select[str](
                status_options, id="status-select",
                value=self._item.status, allow_blank=False,
            )
            yield Static("Priority:")
            yield Input(
                id="priority-input", value=str(self._item.priority),
            )
            yield Static("Title:")
            yield Input(id="title-input", value=self._item.title)
            yield Static("Tags (comma-separated):")
            yield Input(
                id="tags-input", value=", ".join(self._item.tags),
            )
            yield Static("Description:")
            yield Input(
                id="desc-input", value=self._item.description or "",
            )
            with Horizontal(classes="modal-buttons"):
                yield Button("Save", variant="primary", id="submit")
                yield Button("Cancel", id="cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "submit":
            result: dict[str, Any] = {
                "set_fields": {},
                "add_fields": {},
                "remove_fields": {},
            }
            new_status = str(self.query_one("#status-select", Select).value)
            if new_status != self._item.status:
                result["set_fields"]["status"] = new_status

            priority_str = self.query_one(
                "#priority-input", Input,
            ).value.strip()
            try:
                new_priority = int(priority_str)
                if new_priority != self._item.priority:
                    result["set_fields"]["priority"] = new_priority
            except ValueError:
                pass

            new_title = self.query_one("#title-input", Input).value.strip()
            if new_title and new_title != self._item.title:
                result["set_fields"]["title"] = new_title

            new_desc = self.query_one("#desc-input", Input).value.strip()
            if new_desc != (self._item.description or ""):
                result["set_fields"]["description"] = new_desc

            new_tags_str = self.query_one("#tags-input", Input).value.strip()
            new_tags = (
                [t.strip() for t in new_tags_str.split(",") if t.strip()]
                if new_tags_str
                else []
            )
            old_tags = list(self._item.tags)
            tags_to_add = [t for t in new_tags if t not in old_tags]
            tags_to_remove = [t for t in old_tags if t not in new_tags]
            if tags_to_add:
                result["add_fields"]["tags"] = tags_to_add
            if tags_to_remove:
                result["remove_fields"]["tags"] = tags_to_remove

            if (
                result["set_fields"]
                or result["add_fields"]
                or result["remove_fields"]
            ):
                self.dismiss(result)
            else:
                self.dismiss(None)
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ParentScreen(ModalScreen[str | None]):
    """Modal for setting or clearing an item's parent.

    Shows the current parent and provides an Input for the new parent ID.
    Submitting with an empty string clears the parent. Cancel returns None
    (distinct from empty-string submission).
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "cancel", "Cancel"),
    ]

    DEFAULT_CSS = _modal_css("ParentScreen")

    def __init__(self, item_id: str, current_parent: str | None) -> None:
        super().__init__()
        self._item_id = item_id
        self._current_parent = current_parent

    def compose(self) -> ComposeResult:
        with Vertical(id="modal-dialog"):
            yield Static("Set Parent", id="modal-title")
            yield Static(
                f"Current: {self._current_parent or '(none)'}",
            )
            yield Input(
                placeholder="Parent ID (empty to clear)",
                id="parent-input",
                value=self._current_parent or "",
            )
            with Horizontal(classes="modal-buttons"):
                yield Button("Set", variant="primary", id="submit")
                yield Button("Cancel", id="cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "submit":
            value = self.query_one("#parent-input", Input).value.strip()
            # Return the value (empty string means clear parent)
            self.dismiss(value)
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class BeforeScreen(ModalScreen[dict[str, list[str]] | None]):
    """Modal for editing isbefore (dependency) links.

    Shows current isbefore links and provides inputs for IDs to add and
    IDs to remove. Returns ``{"add": [...], "remove": [...]}`` or None.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "cancel", "Cancel"),
    ]

    DEFAULT_CSS = _modal_css("BeforeScreen")

    def __init__(self, item_id: str, current_isbefore: list[str]) -> None:
        super().__init__()
        self._item_id = item_id
        self._current_isbefore = current_isbefore

    def compose(self) -> ComposeResult:
        isbefore_str = (
            ", ".join(self._current_isbefore)
            if self._current_isbefore
            else "(none)"
        )
        with Vertical(id="modal-dialog"):
            yield Static("Edit Isbefore Links", id="modal-title")
            yield Static(f"Current: {isbefore_str}")
            yield Static("Add IDs (comma-separated):")
            yield Input(placeholder="IDs to add", id="add-input")
            yield Static("Remove IDs (comma-separated):")
            yield Input(placeholder="IDs to remove", id="remove-input")
            with Horizontal(classes="modal-buttons"):
                yield Button("Apply", variant="primary", id="submit")
                yield Button("Cancel", id="cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "submit":
            add_str = self.query_one("#add-input", Input).value.strip()
            remove_str = self.query_one("#remove-input", Input).value.strip()
            add_ids = (
                [x.strip() for x in add_str.split(",") if x.strip()]
                if add_str
                else []
            )
            remove_ids = (
                [x.strip() for x in remove_str.split(",") if x.strip()]
                if remove_str
                else []
            )
            if add_ids or remove_ids:
                self.dismiss({"add": add_ids, "remove": remove_ids})
            else:
                self.dismiss(None)
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class DisambiguateScreen(ModalScreen[str | None]):
    """Modal for disambiguating a prefix that matches multiple items.

    Displays an ``OptionList`` of candidate items (full ID + title).
    Selecting an item dismisses with its full ID; Cancel/Escape dismisses
    with ``None``.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "cancel", "Cancel"),
    ]

    DEFAULT_CSS = _modal_css("DisambiguateScreen")

    def __init__(
        self, prefix: str, candidates: list[tuple[str, str]],
    ) -> None:
        super().__init__()
        self._prefix = prefix
        self._candidates = candidates

    def compose(self) -> ComposeResult:
        options = [
            Option(f"{full_id}  {title}", id=full_id)
            for full_id, title in self._candidates
        ]
        with Vertical(id="modal-dialog"):
            yield Static(
                f'Ambiguous prefix: "{self._prefix}"', id="modal-title",
            )
            yield Static("Select the intended item:")
            yield OptionList(*options, id="disambig-list")
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancel", id="cancel")

    def on_option_list_option_selected(
        self, event: OptionList.OptionSelected,
    ) -> None:
        self.dismiss(event.option_id)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class LockScreen(ModalScreen[dict[str, list[str]] | None]):
    """Modal for locking and unlocking item fields.

    Shows currently locked fields and provides inputs for fields to lock
    and fields to unlock. Returns ``{"lock": [...], "unlock": [...]}``
    or None.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "cancel", "Cancel"),
    ]

    DEFAULT_CSS = _modal_css("LockScreen")

    def __init__(self, item_id: str, locked_fields: set[str]) -> None:
        super().__init__()
        self._item_id = item_id
        self._locked_fields = locked_fields

    def compose(self) -> ComposeResult:
        locked_str = (
            ", ".join(sorted(self._locked_fields))
            if self._locked_fields
            else "(none)"
        )
        with Vertical(id="modal-dialog"):
            yield Static("Lock/Unlock Fields", id="modal-title")
            yield Static(f"Currently locked: {locked_str}")
            yield Static("Lock fields (comma-separated):")
            yield Input(placeholder="Fields to lock", id="lock-input")
            yield Static("Unlock fields (comma-separated):")
            yield Input(placeholder="Fields to unlock", id="unlock-input")
            with Horizontal(classes="modal-buttons"):
                yield Button("Apply", variant="primary", id="submit")
                yield Button("Cancel", id="cancel")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "submit":
            lock_str = self.query_one("#lock-input", Input).value.strip()
            unlock_str = self.query_one("#unlock-input", Input).value.strip()
            to_lock = (
                [x.strip() for x in lock_str.split(",") if x.strip()]
                if lock_str
                else []
            )
            to_unlock = (
                [x.strip() for x in unlock_str.split(",") if x.strip()]
                if unlock_str
                else []
            )
            if to_lock or to_unlock:
                self.dismiss({"lock": to_lock, "unlock": to_unlock})
            else:
                self.dismiss(None)
        else:
            self.dismiss(None)

    def action_cancel(self) -> None:
        self.dismiss(None)


class ItemNavModal(ModalScreen[None]):
    """Browser-style navigation modal for cross-referencing tracker items.

    Clicking an item-ID hotspot in a Description or Activity pane
    opens this modal on the target item (WI-sulij). Back / Forward step
    through the visited IDs (semantics in
    :class:`NavigationHistory`), a jump Input at the top accepts a
    typed ID for arbitrary navigation, and the rendered Description
    and Activity panes carry their own clickable hotspots via
    :func:`build_nav_modal_content`. Close (button or Escape) discards
    the history.

    The modal is decoupled from ``TrackerSet`` — callers inject:

    - ``exists(item_id) -> bool`` — cheap existence check used both to
      decide whether a typed jump is valid and whether each ID match in
      the content text becomes a clickable hotspot.
    - ``content_for(item_id) -> (detail_text, activity_text)`` — called
      only for IDs that already passed ``exists``; produces the raw
      Rich markup for the two panes (typically
      ``"\\n".join(_format_detail_lines(...))`` and the activity
      equivalent).

    Injecting these callables means the modal can be unit-tested with
    a dict-backed fake without constructing real ``CompiledItem``
    instances or mounting a full app.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "close", "Close"),
    ]

    DEFAULT_CSS = _modal_css("ItemNavModal")

    def __init__(
        self,
        initial_item_id: str,
        *,
        exists: Callable[[str], bool],
        content_for: Callable[[str], tuple[str, str]],
        id_pattern: re.Pattern[str],
        history: NavigationHistory | None = None,
    ) -> None:
        super().__init__()
        self._initial = initial_item_id
        self._exists = exists
        self._content_for = content_for
        self._pattern = id_pattern
        self._history = history if history is not None else NavigationHistory()

    def compose(self) -> ComposeResult:
        # Push the initial ID up front so compose-time widget content
        # reflects the first-render state without a deferred on_mount
        # pass. Later navigation mutates the history in place and the
        # _render() helper updates the same widgets.
        self._history.push(self._initial)
        content = self._build_content()
        with Vertical(id="modal-dialog"):
            yield Static(content.header, id="nav-header")
            with Horizontal(id="nav-controls"):
                yield Button(
                    "\u25c0",
                    id="nav-back",
                    disabled=not self._history.can_go_back,
                )
                yield Button(
                    "\u25b6",
                    id="nav-forward",
                    disabled=not self._history.can_go_forward,
                )
                yield Input(placeholder="Jump to ID...", id="nav-jump")
                yield Button("Close", variant="primary", id="nav-close")
            yield Static("", id="nav-error")
            yield Static(content.detail, id="nav-detail")
            yield Static(content.activity, id="nav-activity")

    def _build_content(self) -> NavModalContent:
        current = self._history.current()
        assert current is not None, "history always has the initial ID pushed"
        detail_text, activity_text = self._content_for(current)
        return build_nav_modal_content(
            history=self._history,
            detail_text=detail_text,
            activity_text=activity_text,
            pattern=self._pattern,
            resolver=self._exists,
        )

    def _refresh_content(self) -> None:
        content = self._build_content()
        self.query_one("#nav-header", Static).update(content.header)
        self.query_one("#nav-detail", Static).update(content.detail)
        self.query_one("#nav-activity", Static).update(content.activity)
        self.query_one("#nav-back", Button).disabled = (
            not self._history.can_go_back
        )
        self.query_one("#nav-forward", Button).disabled = (
            not self._history.can_go_forward
        )

    def _show_error(self, msg: str) -> None:
        self.query_one("#nav-error", Static).update(msg)

    def _clear_error(self) -> None:
        self.query_one("#nav-error", Static).update("")

    def _navigate_to(self, item_id: str) -> None:
        """Shared push-and-render used by jump input and click actions."""
        if not self._exists(item_id):
            self._show_error(f"Item not found: {item_id}")
            return
        self._clear_error()
        self._history.push(item_id)
        self._refresh_content()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "nav-back":
            self._history.back()
            self._clear_error()
            self._refresh_content()
        elif bid == "nav-forward":
            self._history.forward()
            self._clear_error()
            self._refresh_content()
        elif bid == "nav-close":
            self.dismiss(None)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "nav-jump":
            return  # pragma: no cover — only one Input in this modal
        value = event.value.strip()
        if not value:
            return
        self._navigate_to(value)
        if self._exists(value):
            event.input.value = ""

    def action_jump_to_item(self, item_id: str) -> None:
        """Action handler for ``[@click=jump_to_item('ID')]`` hotspots."""
        self._navigate_to(item_id)

    def action_close(self) -> None:
        self.dismiss(None)


# ---------------------------------------------------------------------------
# Annotation overlay (ADR-0020 Part 1)
# ---------------------------------------------------------------------------


class _AnnotationCanvas(Widget):
    """Full-screen widget that replays captured screen strips with annotations merged in.

    Uses the "merged render" approach: the original screen's fully-styled
    ``Strip`` objects (captured via ``screen._compositor.render_strips()``)
    are stored and replayed in ``render_line()``.  Annotation characters
    are merged into those strips at specific cell positions, so the user
    sees the original screen content with red annotation shapes on top.

    Textual's compositor is an occlusion engine with no per-cell
    transparency — mounting any full-screen widget on a ModalScreen
    paints over everything underneath.  This merged approach bypasses
    that limitation by programmatically combining both layers in a
    single ``render_line()`` call.
    """

    DEFAULT_CSS = """
    _AnnotationCanvas {
        width: 100%;
        height: 100%;
    }
    """

    can_focus = False

    def __init__(self, frozen_strips: list[Strip] | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._frozen_strips: list[Strip] = frozen_strips or []
        self._rects: list[tuple[int, int, int, int, str]] = []
        self._labels: list[tuple[int, int, str, str]] = []
        self._arrows: list[tuple[int, int, int, int, str]] = []
        self._draft_rect: tuple[int, int, int, int] | None = None

    def set_draft_rect(
        self, x1: int, y1: int, x2: int, y2: int,
    ) -> None:
        """Update the in-progress rectangle (shown while dragging)."""
        self._draft_rect = (
            min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2),
        )
        self._render_canvas()

    def commit_rect(self, color: str = "#ff3333") -> None:
        """Promote the draft rectangle to a committed annotation."""
        if self._draft_rect is not None:
            self._rects.append((*self._draft_rect, color))
            self._draft_rect = None
            self._render_canvas()

    def discard_draft(self) -> None:
        """Discard the in-progress rectangle."""
        self._draft_rect = None
        self._render_canvas()

    def add_arrow(
        self, from_x: int, from_y: int, to_x: int, to_y: int,
        color: str = "#ff3333",
    ) -> None:
        """Add an arrow annotation."""
        self._arrows.append((from_x, from_y, to_x, to_y, color))
        self._render_canvas()

    def add_label(
        self, x: int, y: int, text: str, color: str = "#ff3333",
    ) -> None:
        """Add a text label annotation."""
        self._labels.append((x, y, text, color))
        self._render_canvas()

    def get_annotations(self) -> list[object]:
        """Return all committed annotations as dataclass instances."""
        from hypergumbo_tracker.annotations import (
            ArrowAnnotation,
            LabelAnnotation,
            RectAnnotation,
        )

        result: list[object] = []
        for x1, y1, x2, y2, color in self._rects:
            result.append(RectAnnotation(
                cell_x1=x1, cell_y1=y1, cell_x2=x2, cell_y2=y2, color=color,
            ))
        for fx, fy, tx, ty, color in self._arrows:
            result.append(ArrowAnnotation(
                from_x=fx, from_y=fy, to_x=tx, to_y=ty, color=color,
            ))
        for x, y, text, color in self._labels:
            result.append(LabelAnnotation(cell_x=x, cell_y=y, text=text, color=color))
        return result

    def _build_annotations_for_line(self, y: int, width: int) -> dict[int, str]:
        """Build annotation chars for a single line: {x_col: char}."""
        anns: dict[int, str] = {}

        def _rect_line(x1: int, y1: int, x2: int, y2: int, ch: str) -> None:
            if y == y1 or y == y2:
                for x in range(max(0, x1), min(width, x2 + 1)):
                    anns[x] = ch
            if y1 <= y <= y2:
                if 0 <= x1 < width:
                    anns[x1] = ch
                if 0 <= x2 < width:
                    anns[x2] = ch

        for x1, y1, x2, y2, _color in self._rects:
            _rect_line(x1, y1, x2, y2, "█")

        if self._draft_rect is not None:
            x1, y1, x2, y2 = self._draft_rect
            _rect_line(x1, y1, x2, y2, "░")

        for fx, fy, tx, ty, _color in self._arrows:
            dx = tx - fx
            dy = ty - fy
            steps = max(abs(dx), abs(dy), 1)
            for i in range(steps + 1):
                cx = fx + round(dx * i / steps)
                cy = fy + round(dy * i / steps)
                if cy == y and 0 <= cx < width:
                    if i == steps:
                        anns[cx] = "▶" if abs(dx) >= abs(dy) and dx >= 0 else \
                                   "◀" if abs(dx) >= abs(dy) else \
                                   "▼" if dy >= 0 else "▲"
                    else:
                        anns[cx] = "─" if abs(dx) >= abs(dy) else "│"

        for lx, ly, text, _color in self._labels:
            if ly == y:
                for i, ch in enumerate(text):
                    cx = lx + i
                    if 0 <= cx < width:
                        anns[cx] = ch

        return anns

    def _render_canvas(self) -> None:
        """Trigger a re-render by refreshing the widget."""
        self.refresh()

    def render_line(self, y: int) -> Strip:
        """Render a single line by merging annotations onto the frozen screen strip.

        Replays the captured Strip from the original screen and overlays
        annotation characters at specific cell positions.  This produces
        a faithful reproduction of the original screen with red annotation
        shapes drawn on top — no transparency needed.
        """
        from rich.segment import Segment
        from rich.style import Style

        width = self.size.width or 80

        # Get the frozen background strip for this line
        if y < len(self._frozen_strips):
            base_strip = self._frozen_strips[y]
        else:
            return Strip([Segment(" " * width)])

        # Get annotation characters for this line
        anns = self._build_annotations_for_line(y, width)
        if not anns:
            return base_strip

        # Merge: walk through base strip segments, replacing annotated cells
        ann_style = Style(color="red", bold=True)
        result: list[Segment] = []
        col = 0
        for seg in base_strip:
            seg_text = seg.text
            seg_style = seg.style
            seg_len = len(seg_text)
            # Check if any annotation chars overlap this segment
            has_overlap = any(col + i in anns for i in range(seg_len))
            if not has_overlap:
                result.append(seg)
            else:
                # Split segment char-by-char at annotation positions
                for i, ch in enumerate(seg_text):
                    if (col + i) in anns:
                        result.append(Segment(anns[col + i], ann_style))
                    else:
                        result.append(Segment(ch, seg_style))
            col += seg_len

        return Strip(result)


class AnnotationScreen(ModalScreen[list[object] | None]):
    """Full-screen annotation overlay for screenshot markup (ADR-0020).

    Enters annotation mode: the screen content is frozen, a transparent
    overlay appears on top. The user draws rectangles via mouse drag,
    places labels via ``L`` key + click, and confirms with Enter or
    discards with Escape.

    Returns a list of Annotation dataclass instances on confirm, or
    None on discard.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        ("escape", "discard", "Discard"),
        ("enter", "confirm", "Confirm"),
        ("r", "rect_mode", "Rect"),
        ("a", "arrow_mode", "Arrow"),
        ("l", "label_mode", "Label"),
        ("u", "undo", "Undo"),
        ("up", "nudge_up", "Nudge up"),
        ("down", "nudge_down", "Nudge down"),
        ("left", "nudge_left", "Nudge left"),
        ("right", "nudge_right", "Nudge right"),
    ]

    DEFAULT_CSS = """
    AnnotationScreen {
        background: transparent;
    }

    #annotation-canvas {
        width: 100%;
        height: 1fr;
        background: transparent;
    }

    #annotation-status {
        height: 1;
        dock: bottom;
        background: $accent;
        color: $text;
        text-align: center;
    }

    #label-input {
        height: 1;
        dock: bottom;
        display: none;
    }
    """

    def __init__(
        self, svg_content: str,
        frozen_strips: list[Strip] | None = None,
    ) -> None:
        super().__init__()
        self._svg_content = svg_content
        self._frozen_strips = frozen_strips or []
        self._mode: str = "rect"  # "rect", "arrow", or "label"
        self._dragging = False
        self._drag_start: tuple[int, int] | None = None
        self._label_pending = False
        self._label_counter = 0  # Numbered markers: 1, 2, 3, ...

    _STATUS_TEXT = "  \\[R]ect  |  \\[A]rrow  |  \\[L]abel  |  \\[U]ndo  |  ←↑↓→=Nudge  |  Enter=Confirm  |  Esc=Discard  "

    def compose(self) -> ComposeResult:
        yield _AnnotationCanvas(
            frozen_strips=self._frozen_strips,
            id="annotation-canvas",
        )
        yield Input(
            placeholder="Type label text, then press Enter",
            id="label-input",
        )
        yield Static(self._STATUS_TEXT, id="annotation-status")

    @property
    def canvas(self) -> _AnnotationCanvas:
        """The annotation canvas widget."""
        return self.query_one("#annotation-canvas", _AnnotationCanvas)

    def on_mouse_down(self, event: MouseDown) -> None:
        """Start a rect/arrow drag or place a label.

        Uses screen_x/screen_y (screen-absolute coordinates) so
        positions align with the captured frozen strips.
        """
        if self._mode == "label":
            self._label_pending = True
            self._label_counter += 1
            self._label_pos = (event.screen_x, event.screen_y)
            self._label_marker = self._label_counter
            # Show numbered marker on canvas immediately
            marker_text = f"[{self._label_marker}]"
            self.canvas.add_label(
                event.screen_x, event.screen_y, marker_text,
            )
            # Show Input widget, hide status bar
            label_input = self.query_one("#label-input", Input)
            status = self.query_one("#annotation-status", Static)
            status.display = False
            label_input.display = True
            label_input.value = ""
            label_input.focus()
        else:
            self._dragging = True
            self._drag_start = (event.screen_x, event.screen_y)

    def on_mouse_move(self, event: MouseMove) -> None:
        """Update draft rect while dragging."""
        if self._dragging and self._drag_start is not None and self._mode == "rect":
            sx, sy = self._drag_start
            self.canvas.set_draft_rect(sx, sy, event.screen_x, event.screen_y)

    def on_mouse_up(self, event: MouseUp) -> None:
        """Commit the rect or arrow on mouse release."""
        if self._dragging and self._drag_start is not None:
            sx, sy = self._drag_start
            has_area = abs(event.screen_x - sx) > 1 or abs(event.screen_y - sy) > 1
            if self._mode == "arrow":
                if has_area:
                    self.canvas.add_arrow(sx, sy, event.screen_x, event.screen_y)
                # No draft to discard for arrows
            else:
                if has_area:
                    self.canvas.set_draft_rect(sx, sy, event.screen_x, event.screen_y)
                    self.canvas.commit_rect()
                else:
                    self.canvas.discard_draft()
            self._dragging = False
            self._drag_start = None

    def action_discard(self) -> None:
        """Discard all annotations and exit."""
        self.dismiss(None)

    def action_confirm(self) -> None:
        """Confirm annotations and return them."""
        if self._label_pending:
            # Read text from Input widget and update the marker label
            label_input = self.query_one("#label-input", Input)
            text = label_input.value.strip()
            if text and self.canvas._labels:
                # Replace the numbered placeholder with marker+legend
                x, y = self._label_pos
                marker = self._label_marker
                self.canvas._labels[-1] = (
                    x, y, f"[{marker}] {text}", "#ff3333",
                )
                self.canvas._render_canvas()
            self._label_pending = False
            self._mode = "rect"
            # Hide Input, restore status bar
            label_input.display = False
            label_input.value = ""
            self.query_one("#annotation-status", Static).display = True
            self.query_one("#annotation-status", Static).update(
                self._STATUS_TEXT,
            )
            return
        annotations = self.canvas.get_annotations()
        self.dismiss(annotations if annotations else None)

    def action_rect_mode(self) -> None:
        """Switch to rectangle drawing mode."""
        self._mode = "rect"
        self.query_one("#annotation-status", Static).update(self._STATUS_TEXT)

    def action_arrow_mode(self) -> None:
        """Switch to arrow drawing mode."""
        self._mode = "arrow"
        self.query_one("#annotation-status", Static).update(
            "  ARROW MODE: Drag from start to end  |  Esc=Discard  "
        )

    def action_label_mode(self) -> None:
        """Switch to label placement mode."""
        self._mode = "label"
        self.query_one("#annotation-status", Static).update(
            "  LABEL MODE: Click to place numbered marker  "
        )

    def _nudge(self, dx: int, dy: int) -> None:
        """Nudge the last annotation by (dx, dy) cells.

        Arrow key adjustment mitigates SSH mouse coordinate drift (ADR-0020).
        Applies to the most recently added annotation (rect, arrow, or label).
        """
        canvas = self.canvas
        if canvas._labels:
            x, y, text, color = canvas._labels[-1]
            canvas._labels[-1] = (x + dx, y + dy, text, color)
            canvas._render_canvas()
        elif canvas._arrows:
            fx, fy, tx, ty, color = canvas._arrows[-1]
            canvas._arrows[-1] = (fx + dx, fy + dy, tx + dx, ty + dy, color)
            canvas._render_canvas()
        elif canvas._rects:
            x1, y1, x2, y2, color = canvas._rects[-1]
            canvas._rects[-1] = (x1 + dx, y1 + dy, x2 + dx, y2 + dy, color)
            canvas._render_canvas()

    def action_nudge_up(self) -> None:
        """Move last annotation up by 1 cell."""
        self._nudge(0, -1)

    def action_nudge_down(self) -> None:
        """Move last annotation down by 1 cell."""
        self._nudge(0, 1)

    def action_nudge_left(self) -> None:
        """Move last annotation left by 1 cell."""
        self._nudge(-1, 0)

    def action_nudge_right(self) -> None:
        """Move last annotation right by 1 cell."""
        self._nudge(1, 0)

    def action_undo(self) -> None:
        """Remove the last annotation."""
        canvas = self.canvas
        if canvas._labels:
            canvas._labels.pop()
            canvas._render_canvas()
        elif canvas._arrows:
            canvas._arrows.pop()
            canvas._render_canvas()
        elif canvas._rects:
            canvas._rects.pop()
            canvas._render_canvas()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Handle Enter in label Input widget — commit the label."""
        if self._label_pending and event.input.id == "label-input":
            self.action_confirm()


# ---------------------------------------------------------------------------
# TrackerApp
# ---------------------------------------------------------------------------


class StableFooter(Footer):
    """A footer that is rebuilt when what it shows changes, and only then.

    Textual's ``Footer`` removes and re-creates all of its key widgets each
    time the screen announces that the active bindings may have changed, and
    the screen announces that on every focus change: several times during
    start-up, where the rebuilds are a large share of start-up time, and
    again on each later focus change, nearly always into the same keys.

    The footer's content is a function of the shown bindings: for each, the
    binding itself (key, action, description, group), the key as displayed,
    whether it is enabled, and its tooltip. :meth:`_shown` computes that
    value and :meth:`compose` records it each time the footer is actually
    built. :meth:`bindings_changed` then asks for a rebuild unless

    * one is already on its way (it reads the bindings when it runs, so it
      will show whatever this announcement is about), or
    * the footer was last built from an equal value.

    The record is made at BUILD time on purpose. Textual ignores an
    announcement while the terminal window is unfocused, so recording at
    announcement time would mark as shown something that never was, and the
    next announcement would be skipped with a stale footer on screen.

    ``bindings_changed`` restates the five lines of Textual 7.5's method (the
    package pins ``textual~=7.5``) with the two skips added, and
    ``_bindings_ready`` is Textual's own flag; ``test_tui_stable_footer.py``
    fails if an upgrade changes how either behaves.
    """

    #: What the footer was last built from; ``None`` before the first build.
    _built_from: tuple[Any, ...] | None = None
    #: A rebuild has been asked for and has not read the bindings yet.
    _rebuild_pending: bool = False

    def _shown(self, screen: Any) -> tuple[Any, ...]:
        """Everything :meth:`Footer.compose` reads from the active bindings."""
        active = screen.active_bindings
        shown: list[Any] = [
            (binding, self.app.get_key_display(binding), enabled, tooltip)
            for (_node, binding, enabled, tooltip) in active.values()
            if binding.show
        ]
        if self.show_command_palette and self.app.ENABLE_COMMAND_PALETTE:
            palette = active.get(self.app.COMMAND_PALETTE_BINDING)
            if palette is not None:
                _node, binding, enabled, _tooltip = palette
                shown.append(
                    ("palette", binding, self.app.get_key_display(binding), enabled)
                )
        return tuple(shown)

    def compose(self) -> ComposeResult:
        # From here on an announcement is compared with ``_built_from``.
        # Until here a rebuild that has started (it first removes the old
        # keys, and other messages run meanwhile) still counts as on its way.
        self._rebuild_pending = False
        if self._bindings_ready:
            self._built_from = self._shown(self.screen)
        yield from super().compose()

    async def recompose(self) -> None:
        try:
            await super().recompose()
        finally:
            self._rebuild_pending = False

    def bindings_changed(self, screen: Any) -> None:
        self._bindings_ready = True
        if not screen.app.app_focus:
            return
        if not (self.is_attached and screen is self.screen):
            return
        if self._rebuild_pending or self._shown(screen) == self._built_from:
            return
        self._rebuild_pending = self.call_after_refresh(self.recompose)


class ItemTable(DataTable[Any]):
    """The standard/wide item list: a DataTable that reports row clicks so
    the app can keep a multi-selection.

    A Shift+click on a row posts :class:`RowShiftClicked` and is consumed:
    ``prevent_default`` stops DataTable's own click handler, which Textual
    would otherwise run next in the MRO walk and which would move the cursor
    as a plain click. Any other click on a row posts :class:`RowPlainClicked`
    and then proceeds as usual (cursor move, selection message). Header and
    out-of-range clicks post nothing.
    """

    class RowShiftClicked(Message):
        """A row was clicked with Shift held."""

        def __init__(self, row_index: int, item_id: str) -> None:
            self.row_index = row_index
            self.item_id = item_id
            super().__init__()

    class RowPlainClicked(Message):
        """A row was clicked without Shift."""

        def __init__(self, row_index: int, item_id: str) -> None:
            self.row_index = row_index
            self.item_id = item_id
            super().__init__()

    async def _on_click(self, event: Click) -> None:
        row_index = event.style.meta.get("row")
        if row_index is None or not 0 <= row_index < self.row_count:
            return
        item_id = str(self.ordered_rows[row_index].key.value)
        if event.shift:
            event.prevent_default()
            event.stop()
            self.post_message(self.RowShiftClicked(row_index, item_id))
            return
        self.post_message(self.RowPlainClicked(row_index, item_id))


class TrackerApp(App[None]):
    """Textual TUI for the hypergumbo tracker.

    Three layout tiers:

    - **compact** (40x16 - 59x19): Single DataTable (#item-table) with
      stacked detail view (Enter/Esc).
    - **standard** (60x20 - 120x38): Two-pane layout -- left panel holds
      a DataTable (#std-table) or Tree (#item-tree), right panel shows
      detail for the highlighted item. Filter panel (f) hides items by
      status or tag.
    - **wide** (>120x38): Standard layout enhanced with extra DataTable
      columns (conflict, created, updated), longer proquint IDs, and
      split right panel with activity log below detail.
    """

    DEFAULT_CSS = """
    #too-small-msg {
        display: none;
        content-align: center middle;
        width: 100%;
        height: 100%;
        text-align: center;
    }

    #detail-view {
        display: none;
        height: 100%;
        overflow-y: auto;
    }

    #item-table {
        height: 1fr;
    }

    #two-pane {
        display: none;
        height: 1fr;
    }

    #left-panel {
        width: 55%;
        min-width: 30;
    }

    #std-table {
        height: 1fr;
    }

    #item-tree {
        display: none;
        height: 1fr;
    }

    #search-pane {
        display: none;
        dock: top;
        height: 3;
    }

    #search-input {
        width: 1fr;
    }

    #search-scope {
        width: auto;
    }

    #search-status {
        width: auto;
        min-width: 12;
        padding: 1 1 0 1;
    }

    #right-panel {
        width: 1fr;
    }

    #std-detail-view {
        overflow-y: auto;
    }

    #activity-divider {
        display: none;
    }

    #activity-column {
        height: 1fr;
    }

    #activity-view {
        display: none;
        height: 1fr;
        overflow-y: auto;
    }

    #chat-hint {
        display: none;
        height: 1;
    }

    #chat-input {
        display: none;
        height: 6;
        min-height: 4;
    }

    #chat-buttons {
        display: none;
        height: auto;
    }

    #chat-send {
        width: auto;
        min-width: 8;
    }

    #mark-read {
        width: auto;
        min-width: 12;
    }

    #mark-unread {
        width: auto;
        min-width: 14;
    }

    #status-filter-bar {
        display: none;
        height: 1;
        dock: bottom;
    }

    #chain-summary-bar {
        display: none;
        height: auto;
        dock: bottom;
        background: $surface;
    }

    #activity-filter-row {
        display: none;
        height: 55%;
        layout: horizontal;
    }

    #filter-panel-view {
        display: none;
        width: 1fr;
        min-width: 20;
        overflow-y: auto;
    }

    #filter-divider {
        display: none;
    }

    #std-filter-panel-view {
        display: none;
        overflow-y: auto;
        height: auto;
        max-height: 50%;
    }
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        ("q", "quit", "Quit"),
        ("escape", "back", "Back"),
        ("t", "toggle_tree", "Tree"),
        ("f", "toggle_filter_panel", "Filters"),
        ("slash", "open_search", "Search"),
        ("less_than_sign", "move_up", "Move Up"),
        ("greater_than_sign", "move_down", "Move Down"),
        ("d", "discuss", "Discuss"),
        ("D", "discuss_clear", "Clear Disc."),
        ("m", "tier_move", "Move Tier"),
        ("n", "new_item", "New"),
        ("e", "edit_item", "Edit"),
        ("p", "set_parent", "Parent"),
        ("b", "edit_before", "Before"),
        ("l", "toggle_lock", "Lock"),
        ("z", "toggle_freeze", "Freeze"),
        ("R", "repair_drift", "Repair Drift"),
        ("i", "toggle_full_ids", "Full IDs"),
        ("ctrl+c", "yank", "Copy"),
        ("ctrl+e", "toggle_edit_mode", "Edit-Mode"),
        ("space", "toggle_select", "Select"),
        ("S", "capture_screenshot", "Screenshot"),
    ]

    def deliver_screenshot(
        self,
        filename: str | None = None,
        path: str | None = None,
        time_format: str | None = None,
    ) -> str | None:
        """Save SVG screenshot, creating the target directory if needed.

        The default save directory is the user's Downloads folder
        (``platformdirs.user_downloads_path``).  When the TUI is run from
        a different user account than the one whose home directory hosts
        the tracker, that directory may not exist, causing a silent
        ``FileNotFoundError`` and a "Failed to take screenshot" toast,
        so the directory is created before delegating.
        """
        if path is None:
            from platformdirs import user_downloads_path

            path = str(user_downloads_path())
        Path(path).mkdir(parents=True, exist_ok=True)
        return super().deliver_screenshot(filename, path, time_format)

    def __init__(self, tracker_set: TrackerSet, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._tracker_set = tracker_set
        self._layout_tier = "compact"
        self._layout_width = 0
        self._items: list[CompiledItem] = []
        self._in_detail = False
        self._selected_item_id: str | None = None
        # Multi-selection on the std table (Shift+click / Space); empty
        # means the ordinary single-item view.
        self._multi_selected: set[str] = set()
        self._tree_mode: bool = False
        # Search pane (/): open flag, query, and whether the status/tag
        # filters apply to the hits. The keyword index is built in a worker
        # thread; ``_items_generation`` counts item reloads so a build that
        # finishes after a newer reload is known to be stale.
        self._search_open: bool = False
        self._search_query: str = ""
        self._search_within_filters: bool = False
        self._search_index: ItemSearchIndex | None = None
        self._search_index_generation: int = -1
        self._search_index_building: bool = False
        self._items_generation: int = 0
        # The item found by the last search, kept listed (appended) while it
        # stays selected even if the status/tag filters hide it.
        self._pinned_id: str | None = None
        self._show_full_ids: bool = False
        self._hidden_statuses: set[str] = set()
        self._hidden_tags: set[str] = set()
        self._hide_tagged: bool = False
        self._custom_order: list[str] = []
        self._blockers_of: dict[str, list[str]] = {}
        self._dependents_of: dict[str, list[str]] = {}
        self._ghost_row_ids: set[str] = set()
        self._filter_panel_visible: bool = False
        self._current_session_counts: dict[str, int] = {}
        self._toggle_sessions: list[dict[str, int]] = []
        self._last_filters: dict[str, Any] = {
            "hidden_statuses": [], "hidden_tags": [],
        }
        self._filter_entries: list[tuple[str, str]] = []  # (type:key, label) ordered
        self._filter_line_to_entry: dict[int, int] = {}  # line_num → 1-based entry index
        self._human_read_state: dict[str, dict[str, object]] = {}
        self._unread_override_ids: set[str] = set()
        self._last_ops_signature: float = 0.0
        self._prefs_path = tui_preferences_path(tracker_set._tracker_root)
        self._read_state_path = read_state_path(tracker_set._tracker_root)
        self._reader = current_reader(tracker_set)
        self._legacy_prefs_path = (
            tracker_set._tracker_root / "tracker-workspace" / _PREFS_FILENAME
        )
        # Item-nav hotspots (WI-sulij): compile once at construction so
        # every _show_* render reuses the same pattern. Configs with no
        # kinds cannot have IDs to match, so disable hotspots entirely.
        try:
            self._nav_id_pattern: re.Pattern[str] | None = (
                build_item_id_pattern(tracker_set.config)
            )
        except ValueError:  # pragma: no cover — degenerate config
            self._nav_id_pattern = None

    def compose(self) -> ComposeResult:
        """Build the widget tree.

        Yields both compact and standard widgets. Visibility is controlled
        by _apply_layout() based on the current tier.
        """
        yield Header()
        yield Static("", id="edit-mode-banner")
        yield Static("Terminal too small", id="too-small-msg")
        with Horizontal(id="search-pane"):
            yield Input(
                placeholder="Search: item ID or keywords (Enter: go to results, Esc: close)",
                id="search-input",
            )
            yield Checkbox("within filters", id="search-scope")
            yield Static("", id="search-status")
        # Compact-only widgets
        yield DataTable(id="item-table", cursor_type="row")
        yield VerticalScroll(Static("", id="detail-content"), id="detail-view")
        # Standard/wide two-pane widgets
        with Horizontal(id="two-pane"):
            with Vertical(id="left-panel"):
                yield ItemTable(id="std-table", cursor_type="row")
                yield Tree("Items", id="item-tree")
            yield Rule(orientation="vertical", id="divider")
            with Vertical(id="right-panel"):
                yield VerticalScroll(
                    Static("", id="std-detail-content"), id="std-detail-view"
                )
                yield Rule(id="activity-divider")
                # Wide mode: activity + filter side by side
                with Horizontal(id="activity-filter-row"):
                    with Vertical(id="activity-column"):
                        yield VerticalScroll(
                            Static("", id="activity-content"),
                            id="activity-view",
                        )
                        yield Static(
                            "[dim]Ctrl+C copy \u00b7 Shift+Ins paste[/dim]",
                            id="chat-hint",
                        )
                        yield TextArea("", id="chat-input")
                        with Horizontal(id="chat-buttons"):
                            yield Button("Send", id="chat-send")
                            yield Button("Mark Read", id="mark-read")
                            yield Button("Mark Unread", id="mark-unread")
                    yield Rule(
                        orientation="vertical", id="filter-divider",
                    )
                    yield VerticalScroll(
                        Static("", id="filter-panel-content"),
                        id="filter-panel-view",
                    )
                # Standard mode: filter panel below detail
                yield VerticalScroll(
                    Static("", id="std-filter-content"),
                    id="std-filter-panel-view",
                )
        yield Static("", id="chain-summary-bar")
        yield Static("", id="status-filter-bar")
        yield StableFooter()

    def on_mount(self) -> None:
        """Initialize layout on mount, loading persisted preferences."""
        prefs = load_tui_preferences_migrating(
            self._prefs_path, self._legacy_prefs_path,
        )
        self._hidden_statuses = set(prefs["hidden_statuses"])
        self._hidden_tags = set(prefs.get("hidden_tags", []))
        self._hide_tagged = bool(prefs.get("hide_tagged", False))
        self._custom_order = list(prefs["display_order"])
        self._toggle_sessions = list(prefs.get("toggle_sessions", []))
        self._human_read_state = dict(prefs.get("human_read_state", {}))
        self._last_filters = prefs.get(
            "last_filters", {"hidden_statuses": [], "hidden_tags": []},
        )
        # Record the forensic race-log path in prefs so the user can
        # always locate it. Persisted lazily — only when the path in
        # prefs disagrees with the live value.
        expected_rlp = str(self._tracker_set.race_log_path)
        if prefs.get("race_log_path", "") != expected_rlp:
            _save_tui_preferences(
                self._prefs_path,
                self._hidden_statuses,
                self._custom_order,
                hidden_tags=self._hidden_tags,
                toggle_sessions=self._toggle_sessions,
                last_filters=self._last_filters,
                hide_tagged=self._hide_tagged,
                human_read_state=self._human_read_state,
                race_log_path=expected_rlp,
            )
        self._refresh_tier()
        self._load_items()
        self._update_status_filter_bar()
        # Capture the post-load signature so the first background tick
        # doesn't spuriously reload, then start the periodic poller.
        self._last_ops_signature = self._tracker_set.ops_mtime_signature()
        self.set_interval(_TUI_RELOAD_INTERVAL, self._check_external_writes)
        self._update_edit_mode_banner()

    def on_resize(self, event: Resize) -> None:
        """Re-evaluate layout tier when terminal is resized.

        In Textual 7.x, self.size is not yet updated when on_resize fires;
        the new dimensions are only available via event.size.
        """
        old_tier = self._layout_tier
        self._refresh_tier(event.size)
        if not self._items:
            self._load_items()
        elif old_tier != self._layout_tier:
            self._rebuild_in_place()

    # ------------------------------------------------------------------
    # Tier / layout management
    # ------------------------------------------------------------------

    def _refresh_tier(self, size: tuple[int, int] | None = None) -> None:
        """Compute and apply the layout tier based on terminal size.

        Args:
            size: Explicit (w, h) to use. When called from on_resize, pass
                  event.size because self.size is stale in Textual 7.x.
                  Defaults to self.size (used by on_mount).
        """
        w, h = size if size is not None else self.size
        self._layout_width = w
        new_tier = _compute_tier(w, h)
        if new_tier != self._layout_tier:
            # Leaving compact detail mode when switching to standard
            if self._in_detail and new_tier in ("standard", "wide"):
                self._in_detail = False
            self._layout_tier = new_tier
        self._apply_layout()

    def _typing_search(self) -> bool:
        """True when the open search pane's input has focus, which a layout
        change must not take away."""
        return self._search_open and isinstance(self.focused, Input) and (
            self.focused.id == "search-input"
        )

    def _apply_layout(self) -> None:
        """Show/hide widgets based on the current layout tier.

        Also manages focus — Textual's Input widget can steal focus even
        when hidden, so we explicitly focus the active interactive widget
        after toggling visibility.
        """
        table = self.query_one("#item-table", DataTable)
        detail = self.query_one("#detail-view")
        msg = self.query_one("#too-small-msg", Static)
        two_pane = self.query_one("#two-pane")
        search_pane = self.query_one("#search-pane")
        # Filter panel widgets
        activity_filter_row = self.query_one("#activity-filter-row")
        filter_panel_view = self.query_one("#filter-panel-view")
        filter_divider = self.query_one("#filter-divider")
        std_filter_panel = self.query_one("#std-filter-panel-view")

        if self._layout_tier == "too-small":
            w, h = self.size
            msg.update(f"Terminal too small (need 40x16, got {w}x{h})")
            msg.display = True
            table.display = False
            detail.display = False
            two_pane.display = False
            search_pane.display = False
            activity_filter_row.display = False
            std_filter_panel.display = False
            return

        msg.display = False

        if self._layout_tier in ("standard", "wide"):
            # Standard/wide two-pane layout
            table.display = False
            detail.display = False
            two_pane.display = True
            search_pane.display = self._search_open

            # Activity panel and filter panel in wide mode
            activity_view = self.query_one("#activity-view")
            activity_divider = self.query_one("#activity-divider")
            # Chat widgets (wide-only inline discuss)
            chat_input = self.query_one("#chat-input", TextArea)
            chat_buttons = self.query_one("#chat-buttons", Horizontal)
            chat_hint = self.query_one("#chat-hint", Static)
            if self._layout_tier == "wide":
                activity_filter_row.display = True
                activity_view.display = True
                activity_divider.display = True
                chat_input.display = True
                chat_buttons.display = True
                chat_hint.display = True
                # Wide filter panel: inside the activity-filter-row
                filter_panel_view.display = self._filter_panel_visible
                filter_divider.display = self._filter_panel_visible
                # Standard filter panel hidden in wide mode
                std_filter_panel.display = False
            else:
                activity_filter_row.display = False
                activity_view.display = False
                activity_divider.display = False
                chat_input.display = False
                chat_buttons.display = False
                chat_hint.display = False
                filter_panel_view.display = False
                filter_divider.display = False
                # Standard mode: filter panel below detail
                std_filter_panel.display = self._filter_panel_visible

            # Tree/table toggle within left panel. Search hits are a ranked
            # flat list, so the table stands in for the tree while the
            # search pane is open.
            std_table = self.query_one("#std-table", DataTable)
            tree = self.query_one("#item-tree", Tree)
            if self._tree_mode and not self._search_open:
                std_table.display = False
                tree.display = True
                tree.focus()
            else:
                std_table.display = True
                tree.display = False
                if not self._typing_search():
                    std_table.focus()
        else:
            # Compact layout
            two_pane.display = False
            search_pane.display = self._search_open
            activity_filter_row.display = False
            std_filter_panel.display = False
            filter_panel_view.display = False
            filter_divider.display = False
            if self._in_detail:
                table.display = False
                detail.display = True
            else:
                table.display = True
                detail.display = False
                if not self._typing_search():
                    table.focus()

    # ------------------------------------------------------------------
    # Item loading and table population
    # ------------------------------------------------------------------

    def _load_items(self) -> None:
        """Load items from TrackerSet and populate the active table."""
        self._items = self._tracker_set.list_items()
        self._blockers_of, self._dependents_of = _build_dep_index(self._items)
        self._items_generation += 1
        if self._search_open:
            self._ensure_search_index()
        if self._layout_tier in ("standard", "wide"):
            self._load_std_table()
            self._load_tree()
        else:
            self._populate_compact_table()

    def _status_tag_visible(self) -> list[CompiledItem]:
        """Items the status and tag filters show, in load order."""
        base = [i for i in self._items if i.status not in self._hidden_statuses]
        # Items with no tags are never hidden by a tag
        if self._hidden_tags:
            base = [
                i for i in base
                if not any(t in self._hidden_tags for t in i.tags)
            ]
        # meta:tagged hides every tagged item
        if self._hide_tagged:
            base = [i for i in base if not i.tags]
        return base

    def _filtered_items(self) -> list[CompiledItem]:
        """Return the ordinary list: items the status and tag toggles show.

        Pipeline:
        1. Keep items whose status and tags the filters show
           (``_status_tag_visible``)
        2. Apply custom display order (if any)
        3. Append human-unread items that were filtered out (override)
        4. Append the item the last search found (``_pinned_id``) while it
           is still the selected item, if the filters hide it

        Items that are hidden by filters but have human-unread status are
        appended at the end.  Their IDs are tracked in ``_unread_override_ids``
        so the rendering code can style them differently (italic + blue dot).

        The pin lets the user close the search pane on an item the filters
        hide and still see it where the cursor is; once the cursor leaves it,
        the next rebuild drops it.
        """
        base = self._status_tag_visible()
        if self._custom_order:
            base = _apply_custom_order(base, self._custom_order)
        visible_ids = {i.id for i in base}
        self._unread_override_ids = set()
        for item in self._items:
            if item.id not in visible_ids and _is_human_unread(
                item, self._human_read_state, self._reader,
            ):
                base.append(item)
                visible_ids.add(item.id)
                self._unread_override_ids.add(item.id)
        pinned = self._pinned_id
        if pinned is not None and pinned == self._selected_item_id and pinned not in visible_ids:
            base.extend(i for i in self._items if i.id == pinned)
        return base

    def _search_engaged(self) -> bool:
        """True when the list shows search hits: the pane is open with a query."""
        return self._search_open and bool(self._search_query.strip())

    def _search_hits(self) -> list[CompiledItem]:
        """The items matching the search query, best first.

        ID matches are computed against the current items; keyword matches
        come from the newest finished index (``None`` until the first build
        ends). With *within filters* checked, only items the status and tag
        filters show are kept.
        """
        within = (
            {i.id for i in self._status_tag_visible()}
            if self._search_within_filters else None
        )
        by_id = {i.id: i for i in self._items}
        ids = search_items(self._search_query, list(by_id), self._search_index, within)
        return [by_id[i] for i in ids]

    def _listed_items(self) -> list[CompiledItem]:
        """What the item table lists: the search hits while a search is
        engaged, else the ordinary filtered list."""
        return self._search_hits() if self._search_engaged() else self._filtered_items()

    def _hidden_ids(self) -> set[str]:
        """Return IDs present in _items but excluded by current filters.

        These are items that exist in the tracker but are hidden by status
        or tag filters.  Used to render italic dep pills and ghost rows.
        """
        visible = {i.id for i in self._filtered_items()}
        return {i.id for i in self._items} - visible

    def _populate_table(self, table: DataTable[Any], width: int, tier: str) -> None:
        """Populate a DataTable with items, adapting columns to width and tier.

        Shared by both compact (#item-table) and standard/wide (#std-table).
        Standard always shows the status column; compact only at width >= 55.
        Wide mode adds conflict, created, and updated columns after title,
        and widens the ID column.
        """
        items = self._listed_items()
        table.clear(columns=True)
        hidden = self._hidden_ids()

        is_standard = table.id == "std-table"
        is_wide = tier == "wide"
        show_status = is_standard or width >= 55

        table.add_column("#", key="row_num", width=4)
        table.add_column("T", key="tier")
        table.add_column("P", key="priority")

        id_width = min(max(10, width // 4), 35)
        if is_standard:
            id_cap = 45 if is_wide else 35
            id_width = min(max(15 if not is_wide else 20, width // 3), id_cap)
        table.add_column("ID", key="id")

        if show_status:
            table.add_column("Status", key="status")

        show_deps = is_standard
        if show_deps:
            table.add_column("Deps", key="deps")

        table.add_column("Title", key="title")

        if is_standard:
            table.add_column("Tags", key="tags")

        if is_wide:
            table.add_column("Conflict", key="conflict")
            table.add_column("Created", key="created")
            table.add_column("Updated", key="updated")

        # Content-driven ID width: use shortest unique prefix unless
        # full IDs are toggled on
        all_ids = [item.id for item in items]
        if self._show_full_ids:
            id_display_len = max((len(id_) for id_ in all_ids), default=id_width)
        else:
            id_display_len = _shortest_unique_prefix_len(all_ids)
            # Still cap at column width as upper bound
            if id_display_len > 0:
                id_display_len = min(id_display_len, id_width)
            else:
                id_display_len = id_width

        for idx, item in enumerate(items):
            tier_char = _TIER_INDICATOR.get(item.tier, "?") if item.tier else "?"
            truncated_id = (
                item.id if self._show_full_ids
                else _truncate_id(item.id, id_display_len)
            )

            row: list[str | RichText] = [
                self._row_num_label(idx, item.id),
                tier_char,
                str(item.priority),
                truncated_id,
            ]
            if show_status:
                row.append(item.status)
            if show_deps:
                pills = _format_dep_pills(
                    item.id, self._blockers_of, self._dependents_of,
                    hidden_ids=hidden,
                )
                row.append(RichText.from_markup(pills) if pills else "")
            row.append(_item_title_text(item, self._human_read_state, self._reader))

            if is_standard:
                row.append(", ".join(item.tags) if item.tags else "")

            if is_wide:
                row.append(_warning_mark(item))
                row.append(_format_timestamp(item.created_at))
                row.append(_format_timestamp(item.updated_at))

            table.add_row(*row, key=item.id)

        if items:
            table.move_cursor(row=0)

    def _populate_compact_table(self) -> None:
        """Populate the compact DataTable."""
        table = self.query_one("#item-table", DataTable)
        w, _ = self.size
        self._populate_table(table, w, self._layout_tier)

    def _load_std_table(self) -> None:
        """Populate the standard/wide DataTable."""
        self._ghost_row_ids = set()
        table = self.query_one("#std-table", DataTable)
        w, _ = self.size
        self._populate_table(table, w, self._layout_tier)

    def _load_tree(self) -> None:
        """Build tree from parent-child hierarchy using self._items."""
        tree = self.query_one("#item-tree", Tree)
        tree.clear()
        items = self._filtered_items()

        # Build parent→children map
        children_map: dict[str | None, list[CompiledItem]] = {}
        item_ids = {item.id for item in items}
        for item in items:
            parent = item.parent if item.parent in item_ids else None
            children_map.setdefault(parent, []).append(item)

        def _add_children(parent_node: TreeNode[Any], parent_id: str | None) -> None:
            for child in children_map.get(parent_id, []):
                tier_char = (
                    _TIER_INDICATOR.get(child.tier, "?") if child.tier else "?"
                )
                label = f"[{tier_char}] {_item_title_text(child, self._human_read_state, self._reader)}"
                node = parent_node.add(label, data=child.id)
                _add_children(node, child.id)

        _add_children(tree.root, None)
        tree.root.expand_all()

    def _reload_active_table(self) -> None:
        """Repopulate the table (``_listed_items()``) and the tree
        (``_filtered_items()``: the tree is hidden while a search is open)."""
        if self._layout_tier in ("standard", "wide"):
            self._load_std_table()
            self._load_tree()
        else:
            self._populate_compact_table()

    def _restore_selection(self, fallback_row: int | None = None) -> None:
        """After tier change or reload, move cursor to _selected_item_id.

        When the selected item is no longer listed (Mark Read on an unread
        row that a filter hides removes it), the cursor goes to
        *fallback_row*, clamped to the new length, so it stays where the user
        was instead of the row-0 that the rebuild left it on.
        """
        if not self._selected_item_id:
            return

        if self._layout_tier in ("standard", "wide"):
            table = self.query_one("#std-table", DataTable)
        else:
            table = self.query_one("#item-table", DataTable)

        for idx, row_key in enumerate(table.rows):
            if str(row_key.value) == self._selected_item_id:
                table.move_cursor(row=idx)
                return
        if fallback_row is not None and table.row_count:
            table.move_cursor(row=min(fallback_row, table.row_count - 1))

    # ------------------------------------------------------------------
    # Detail display
    # ------------------------------------------------------------------

    def _item_exists(self, item_id: str) -> bool:
        """Return True if *item_id* resolves to a tracker item.

        Used as the resolver for hotspot markup and the ``exists``
        callable for :class:`ItemNavModal`. Delegates to
        :meth:`TrackerSet.exists`, which performs a stat-only lookup
        and swallows the expected lookup failures (not-found,
        ambiguous prefix) plus transient filesystem races. That keeps
        the per-cursor-move hotspot-resolver path off the
        ``.ops``-content read path, which can race an atomic rename
        mid-write and crash the TUI.

        A dead hotspot renders as plain text (WI-sulij).
        """
        return self._tracker_set.exists(item_id)

    def _apply_nav_hotspots(self, text: str) -> str:
        """Wrap item-ID substrings in ``[@click=jump_to_item(...)]`` spans.

        No-op when the ID pattern could not be compiled (config has no
        kinds) so callers can use this unconditionally.
        """
        if self._nav_id_pattern is None:
            return text  # pragma: no cover — degenerate config
        return render_hotspots(
            text, self._nav_id_pattern, resolver=self._item_exists,
        )

    def _nav_modal_content_for(self, item_id: str) -> tuple[str, str]:
        """Return ``(detail_text, activity_text)`` for the item-nav modal.

        Renders the same lines the Description and Activity panes show,
        so clicking a hotspot gives the user a faithful in-modal view.
        """
        item = self._tracker_set.get(item_id)
        fields_schema = self._get_fields_schema(item)
        detail_lines = _format_detail_lines(
            item, tier=self._layout_tier, fields_schema=fields_schema,
            blockers_of=self._blockers_of,
        )
        activity_lines = _format_activity_lines(item)
        return "\n".join(detail_lines), "\n".join(activity_lines)

    def action_jump_to_item(self, item_id: str) -> None:
        """Open :class:`ItemNavModal` for *item_id* (WI-sulij hotspot click).

        Silently ignores clicks on IDs that no longer resolve — the
        hotspot renderer only emits clickable spans for existing items,
        so this guard is defensive against a concurrent delete.
        """
        if not self._item_exists(item_id):
            return  # pragma: no cover — defensive race guard
        assert self._nav_id_pattern is not None
        self.push_screen(
            ItemNavModal(
                item_id,
                exists=self._item_exists,
                content_for=self._nav_modal_content_for,
                id_pattern=self._nav_id_pattern,
            )
        )

    def _show_detail(self, item: CompiledItem) -> None:
        """Populate the compact detail view with item information."""
        fields_schema = self._get_fields_schema(item)
        lines = _format_detail_lines(
            item, fields_schema=fields_schema,
            blockers_of=self._blockers_of,
        )
        if item.frozen:
            drift = self._tracker_set.drift_check(item.id)
            if drift:
                lines[0] = "[bold yellow]*** FROZEN (DRIFTED) ***[/bold yellow]"
        content = self.query_one("#detail-content", Static)
        content.update(self._apply_nav_hotspots("\n".join(lines)))

        self._in_detail = True
        self._apply_layout()

    def _show_std_detail(self, item_id: str) -> None:
        """Update the standard/wide right-panel detail for the given item ID.

        In wide mode, passes the tier to _format_detail_lines (to suppress
        inline discussion) and updates the activity panel.
        """
        item = next((i for i in self._items if i.id == item_id), None)
        if not item:
            return
        self._selected_item_id = item_id
        fields_schema = self._get_fields_schema(item)
        lines = _format_detail_lines(
            item, tier=self._layout_tier, fields_schema=fields_schema,
            blockers_of=self._blockers_of,
        )
        if item.frozen:
            drift = self._tracker_set.drift_check(item.id)
            if drift:
                lines[0] = "[bold yellow]*** FROZEN (DRIFTED) ***[/bold yellow]"
        try:
            content = self.query_one("#std-detail-content", Static)
        except NoMatches:  # pragma: no cover — race: compose not finished
            return
        content.update(self._apply_nav_hotspots("\n".join(lines)))
        self._update_chain_summary(item_id)
        if self._layout_tier == "wide":
            self._show_activity(item)

    def _get_fields_schema(
        self, item: CompiledItem,
    ) -> dict[str, FieldSchema] | None:
        """Look up the fields_schema for an item's kind from config."""
        kind_config = self._tracker_set.config.kinds.get(item.kind)
        if kind_config:
            return kind_config.fields_schema
        return None

    def _show_activity(self, item: CompiledItem) -> None:
        """Populate the activity panel with discussion entries.

        Only effective in wide mode; in other tiers this is a no-op.
        """
        if self._layout_tier != "wide":
            return
        lines = _format_activity_lines(item)
        content = self.query_one("#activity-content", Static)
        content.update(self._apply_nav_hotspots("\n".join(lines)))

    def _remove_ghost_rows(self) -> None:
        """Remove italic ghost rows from previous chain selection."""
        if not self._ghost_row_ids:
            return
        try:
            table = self.query_one("#std-table", DataTable)
        except NoMatches:  # pragma: no cover — race: compose not finished
            return
        for rid in list(self._ghost_row_ids):
            try:
                table.remove_row(rid)
            except Exception:  # pragma: no cover
                pass  # Row may already be gone
        self._ghost_row_ids = set()

    def _append_hidden_chain_rows(self, selected_id: str) -> None:
        """Append hidden dependency chain members as italic rows at table bottom.

        When status/tag filters hide items that are part of the selected
        item's dependency chain, those items are surfaced as "ghost" rows
        at the bottom of the table.  Ghost rows are tracked in
        ``_ghost_row_ids`` so they can be removed when the cursor moves.
        While a search is engaged the table lists exactly the hits, so no
        ghost rows are added.
        """
        if self._search_engaged():
            return
        try:
            table = self.query_one("#std-table", DataTable)
        except NoMatches:  # pragma: no cover — race: compose not finished
            return
        hidden = self._hidden_ids()
        if not hidden:
            return

        direct_up, trans_up, direct_down, trans_down = _compute_chain(
            selected_id, self._blockers_of, self._dependents_of,
        )
        chain_ids = set(direct_up + trans_up + direct_down + trans_down)
        hidden_chain = chain_ids & hidden

        if not hidden_chain:
            return

        self._ghost_row_ids = hidden_chain

        # Determine column layout to match existing rows
        col_keys = [c.key.value for c in table.columns.values()]
        is_wide = "conflict" in col_keys
        show_status = "status" in col_keys
        show_deps = "deps" in col_keys

        # Compute ID display length to match existing rows
        visible_items = self._filtered_items()
        all_ids = [i.id for i in visible_items]
        if self._show_full_ids:
            id_display_len = max((len(id_) for id_ in all_ids), default=20)
        else:
            id_display_len = _shortest_unique_prefix_len(all_ids)
            if id_display_len <= 0:  # pragma: no cover
                id_display_len = 20

        ghost_num = table.row_count + 1
        for item_id in sorted(hidden_chain):
            item = next((i for i in self._items if i.id == item_id), None)
            if not item:  # pragma: no cover
                continue
            tier_char = (
                _TIER_INDICATOR.get(item.tier, "?") if item.tier else "?"
            )
            truncated_id = (
                item.id if self._show_full_ids
                else _truncate_id(item.id, id_display_len)
            )
            row: list[str | RichText] = [
                str(ghost_num),
                tier_char,
                str(item.priority),
                truncated_id,
            ]
            if show_status:
                row.append(item.status)
            if show_deps:
                pills = _format_dep_pills(
                    item.id, self._blockers_of, self._dependents_of,
                    hidden_ids=hidden,
                )
                row.append(RichText.from_markup(pills) if pills else "")
            row.append(_item_title_text(item, self._human_read_state, self._reader))
            if is_wide:
                row.append(_warning_mark(item))
                row.append(_format_timestamp(item.created_at))
                row.append(_format_timestamp(item.updated_at))
            table.add_row(*row, key=item.id)
            ghost_num += 1

    def _update_chain_highlight(self, selected_id: str) -> None:
        """Highlight chain members in the DataTable with colored rows.

        For each row in the standard table, applies color styling to ALL
        columns based on chain membership:
        - ``▶`` / blue: selected item
        - ``↑`` / dark_orange: direct blocker
        - ``↓`` / green: direct dependent
        - ``·`` / dim: transitive chain member

        Hidden chain members (filtered out by status/tag toggles) are
        appended as italic "ghost" rows at the bottom of the table.
        Ghost rows use italic weight instead of bold for their markers.

        Rows outside the chain are restored to plain text.
        The ``#`` column gets a directional marker prefix; other columns
        get the chain color applied to their text content.
        """
        if self._layout_tier not in ("standard", "wide"):
            return
        # Manage ghost rows: remove old ones, append new ones
        self._remove_ghost_rows()
        try:
            table = self.query_one("#std-table", DataTable)
        except NoMatches:  # pragma: no cover — race: compose not finished
            return
        if table.row_count == 0:
            return

        self._append_hidden_chain_rows(selected_id)

        direct_up, trans_up, direct_down, trans_down = _compute_chain(
            selected_id, self._blockers_of, self._dependents_of,
        )
        chain_direct_up = set(direct_up)
        chain_trans_up = set(trans_up)
        chain_direct_down = set(direct_down)
        chain_trans_down = set(trans_down)
        has_chain = bool(chain_direct_up or chain_direct_down)

        # Determine which columns to colorize (all except deps which has
        # its own styling)
        col_keys = [c.key.value for c in table.columns.values()]
        text_cols = [
            k for k in col_keys if k is not None and k not in ("row_num", "deps")
        ]

        for idx, row_key in enumerate(table.rows):
            rid = str(row_key.value)
            plain_num = str(idx + 1)
            is_ghost = rid in self._ghost_row_ids

            # Determine style and marker for this row
            if rid == selected_id and has_chain:
                style = "bold blue"
                marker_char = "▶"
            elif rid in chain_direct_up:
                style = "italic dark_orange" if is_ghost else "bold dark_orange"
                marker_char = "↑"
            elif rid in chain_direct_down:
                style = "italic green" if is_ghost else "bold green"
                marker_char = "↓"
            elif rid in chain_trans_up:
                style = "italic dim dark_orange" if is_ghost else "dim dark_orange"
                marker_char = "·"
            elif rid in chain_trans_down:
                style = "italic dim green" if is_ghost else "dim green"
                marker_char = "·"
            else:
                style = ""
                marker_char = ""

            # Update row_num column with marker (and the multi-select check)
            check = _SELECT_MARK if rid in self._multi_selected else ""
            num_style = style or ("bold" if check else "")
            if num_style:
                table.update_cell(
                    row_key, "row_num",
                    RichText.from_markup(
                        f"[{num_style}]{check}{marker_char}{plain_num}[/]",
                    ),
                )
            else:
                table.update_cell(row_key, "row_num", plain_num)

            # Update all other text columns with the chain color
            for col_key in text_cols:
                cell = table.get_cell(row_key, col_key)
                plain = cell.plain if hasattr(cell, "plain") else str(cell)
                if style:
                    table.update_cell(
                        row_key, col_key,
                        RichText.from_markup(f"[{style}]{plain}[/]"),
                    )
                else:
                    table.update_cell(row_key, col_key, plain)

    def _update_chain_summary(self, item_id: str) -> None:
        """Update the chain summary bar for the given item.

        Shows direct and transitive blockers/dependents with counts.
        Hides the bar when the item has no dependency relationships.
        """
        bar = self.query_one("#chain-summary-bar", Static)
        if not self._blockers_of and not self._dependents_of:
            bar.display = False
            return
        direct_up, trans_up, direct_down, trans_down = _compute_chain(
            item_id, self._blockers_of, self._dependents_of,
        )
        if not direct_up and not direct_down:
            bar.display = False
            return
        parts: list[str] = [f"[bold blue]▶ {_dep_pill_id(item_id)}[/]"]
        if direct_up:
            labels = [f"[bold dark_orange]{_dep_pill_id(x)}[/]" for x in direct_up]
            parts.append("blocked by " + ", ".join(labels))
        if trans_up:
            labels = [f"[dim dark_orange]{_dep_pill_id(x)}[/]" for x in trans_up]
            parts.append("(via " + ", ".join(labels) + ")")
        if direct_down:
            labels = [f"[bold green]{_dep_pill_id(x)}[/]" for x in direct_down]
            parts.append("blocks " + ", ".join(labels))
        if trans_down:
            labels = [f"[dim green]{_dep_pill_id(x)}[/]" for x in trans_down]
            parts.append("(then " + ", ".join(labels) + ")")
        total_up = len(direct_up) + len(trans_up)
        total_down = len(direct_down) + len(trans_down)
        parts.append(f"({total_up}↑ {total_down}↓)")
        bar.update("  ".join(parts))
        bar.display = True

    # ------------------------------------------------------------------
    # Event handlers
    # ------------------------------------------------------------------

    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        """Open compact detail view on Enter (compact only)."""
        if event.data_table.id == "std-table":
            # In standard mode, Enter is a no-op (detail already visible)
            return
        if self._in_detail or self._layout_tier == "too-small":
            return

        item_id = str(event.row_key.value)
        item = next((i for i in self._items if i.id == item_id), None)
        if item:
            self._show_detail(item)

    def on_data_table_row_highlighted(
        self, event: DataTable.RowHighlighted
    ) -> None:
        """Auto-update right panel on cursor move (standard only)."""
        if event.data_table.id != "std-table":
            return
        if self._layout_tier not in ("standard", "wide"):
            return
        if event.row_key is None:
            return
        item_id = str(event.row_key.value)
        if self._multi_selected:
            self._selected_item_id = item_id
            self._show_multi_detail()
        else:
            self._show_std_detail(item_id)
        self._update_chain_highlight(item_id)

    def on_tree_node_highlighted(self, event: Tree.NodeHighlighted[Any]) -> None:
        """Auto-update right panel when tree cursor moves."""
        if self._layout_tier not in ("standard", "wide"):
            return
        if event.node.data is None:
            return
        self._show_std_detail(str(event.node.data))

    def on_input_changed(self, event: Input.Changed) -> None:
        """Re-run the search as the query changes.

        A changed query is a new search: the list is rebuilt from the top
        with the cursor on the best hit. Setting the value the query already
        has (``_close_search`` clears the query before the input) is a no-op.
        """
        if event.input.id != "search-input" or event.value == self._search_query:
            return
        self._search_query = event.value
        self._show_search_results()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Enter in the search input moves focus to the hits."""
        if event.input.id != "search-input":
            return
        table = self._active_table()
        if table is not None:
            table.focus()

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        """Toggle whether the status/tag filters apply to the search hits."""
        if event.checkbox.id != "search-scope":
            return
        self._search_within_filters = event.value
        if self._search_engaged():
            self._show_search_results()

    def _show_search_results(self) -> None:
        """Rebuild the list for the current query and update the hit count."""
        self._reload_active_table()
        table = self._active_table()
        if table is not None and table.row_count:
            # populate leaves the cursor on row 0; make the best hit the
            # selected item even if the highlight event is coalesced away.
            self._selected_item_id = str(next(iter(table.rows)).value)
        self._update_search_status()

    def _update_search_status(self) -> None:
        """Show the hit count, and whether the keyword index is (re)building."""
        status = self.query_one("#search-status", Static)
        parts: list[str] = []
        if self._search_engaged():
            n = len(self._search_hits())
            parts.append(f"{n} hit" + ("" if n == 1 else "s"))
        if self._search_index_building or self._search_index is None:
            parts.append("indexing\u2026")
        status.update(" \u00b7 ".join(parts))

    def _ensure_search_index(self) -> None:
        """Start a keyword-index build in a worker thread unless one is
        running or the index matches the current items."""
        if self._search_index_building:
            return
        if self._search_index_generation == self._items_generation:
            return
        self._search_index_building = True
        self.run_worker(
            partial(self._build_search_index, self._items_generation, list(self._items)),
            thread=True, group="search-index",
        )

    def _build_search_index(self, generation: int, items: list[CompiledItem]) -> None:
        """Worker thread: build the index, then hand it to the UI thread."""
        index = ItemSearchIndex(items)
        self.call_from_thread(self._search_index_ready, generation, index)

    def _search_index_ready(self, generation: int, index: ItemSearchIndex) -> None:
        """UI thread: adopt a finished index and refresh the hits.

        The index replaces the previous one even when the items were reloaded
        during the build (it is still newer); in that case another build
        starts for the newer items. A refresh of the hits keeps the cursor's
        item, since the user may already be moving among them.
        """
        self._search_index_building = False
        self._search_index = index
        self._search_index_generation = generation
        if self._search_open:
            self._ensure_search_index()
            if self._search_engaged():
                self._rebuild_in_place()
            self._update_search_status()

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def action_back(self) -> None:
        """Clear a multi-selection, else return from the compact detail view
        to the list, else close the search pane."""
        if self._multi_selected:
            self._clear_multi_selection()
            return
        if self._in_detail:
            self._in_detail = False
            self._apply_layout()
            return
        if self._search_open:
            self._close_search()

    def action_toggle_tree(self) -> None:
        """Toggle between DataTable and Tree view (standard only)."""
        if self._layout_tier not in ("standard", "wide"):
            return
        self._tree_mode = not self._tree_mode
        # The tree has no multi-select; drop it rather than act on rows the
        # user can no longer see.
        self._multi_selected.clear()
        self._apply_layout()

        # If switching to tree and we have a selection, the tree
        # NodeHighlighted will fire and update the detail panel
        if not self._tree_mode and self._selected_item_id:
            # Switching back to table — restore selection
            self._restore_selection()

    def action_toggle_filter_panel(self) -> None:
        """Toggle filter panel visibility.

        In compact mode, shows a notification (filter panel not available).
        In standard/wide mode, toggles the filter panel and refreshes content.
        """
        if self._layout_tier == "compact":
            self.notify(
                "Filter panel not available in compact mode",
                severity="warning",
            )
            return
        if self._layout_tier == "too-small":
            return
        self._filter_panel_visible = not self._filter_panel_visible
        self._apply_layout()
        if self._filter_panel_visible:
            self._refresh_filter_panel()

    def action_open_search(self) -> None:
        """Open the search pane (or return focus to it) and start indexing."""
        if self._layout_tier == "too-small":
            return
        search_input = self.query_one("#search-input", Input)
        if self._search_open:
            search_input.focus()
            return
        self._search_open = True
        self._apply_layout()
        self._ensure_search_index()
        self._update_search_status()
        search_input.focus()

    def _close_search(self) -> None:
        """Close the search pane and go back to the ordinary list, keeping
        the item the cursor was on selected and on screen.

        That item is pinned (``_pinned_id``) so it is listed even if the
        status/tag filters hide it. The list's scroll offset from before the
        search is meaningless now, so the cursor row is centred instead.
        """
        found = self._selected_item_id if self._search_engaged() else None
        self._search_open = False
        self._search_query = ""
        self.query_one("#search-input", Input).value = ""
        if found is not None:
            self._pinned_id = found
        self._apply_layout()
        self._reload_active_table()
        self._restore_selection()
        # Both run after the refresh: the rebuilt tree has no line layout
        # until then, so a cursor move made now lands on the root.
        if self._tree_mode and self._layout_tier in ("standard", "wide"):
            self.call_after_refresh(self._select_tree_node, self._selected_item_id)
        else:
            self.call_after_refresh(self._center_cursor)

    def _center_cursor(self) -> None:
        """Scroll the active table so its cursor row is mid-viewport."""
        table = self._active_table()
        if table is None:  # pragma: no cover — runs after a refresh, so mounted
            return
        header = table.header_height if table.show_header else 0
        height = table.scrollable_content_region.height - header
        table.scroll_to(
            y=max(0, table.cursor_row - height // 2), animate=False, immediate=True,
        )

    def _select_tree_node(self, item_id: str | None) -> None:
        """Move the tree cursor to *item_id*'s node and scroll it into view."""
        tree = self.query_one("#item-tree", Tree)
        stack = list(tree.root.children)
        while stack:
            node = stack.pop()
            if node.data == item_id:
                tree.move_cursor(node)
                tree.scroll_to_node(node, animate=False)
                return
            stack.extend(node.children)

    def action_toggle_full_ids(self) -> None:
        """Toggle between shortest-unique-prefix and full ID display."""
        self._show_full_ids = not self._show_full_ids
        self._rebuild_in_place()

    def action_toggle_edit_mode(self) -> None:
        """Ctrl-E toggles the per-message edit-mode window (WI-zonur).

        Person-authority only (the underlying `edit_mode_on/off` Store methods
        raise `PersonAuthorityError` when invoked by an agent uid). The TUI is
        typically driven by the human, so this is the common case; on
        rejection we surface the error via a notify().
        """
        try:
            status = self._tracker_set.edit_mode_status()
            if status["on"]:
                self._tracker_set.edit_mode_off()
                self.notify("Edit-mode OFF")
            else:
                self._tracker_set.edit_mode_on()
                self.notify("Edit-mode ON (30m)")
        except Exception as exc:
            self.notify(f"Edit-mode toggle failed: {exc}", severity="error")
        self._update_edit_mode_banner()
        # Tombstones may now be filtered/restored — pick that up.
        self._rebuild_in_place()

    def _update_edit_mode_banner(self) -> None:
        """Refresh the edit-mode banner widget with current state.

        Banner is hidden when edit-mode is OFF (saves screen real-estate)
        and shows `EDIT MODE ON — N remaining — ops_used/cap_max` when ON.
        """
        try:
            status = self._tracker_set.edit_mode_status()
        except Exception:  # pragma: no cover — defensive; never block UI
            return
        try:
            banner = self.query_one("#edit-mode-banner", Static)
        except Exception:  # pragma: no cover — widget not mounted yet
            return
        if not status["on"]:
            banner.display = False
            banner.update("")
            return
        remaining_s = status["remaining_s"]
        mins, secs = divmod(max(0, remaining_s), 60)
        remaining_str = f"{mins}m {secs:02d}s"
        banner.update(
            f"[reverse yellow] EDIT MODE ON — {remaining_str} remaining — "
            f"{status['ops_used']}/{status['cap_max']} ops [/]",
        )
        banner.display = True

    def _toggle_status(self, status: str) -> None:
        """Show or hide items with the given *status*.

        Toggles the status in ``_hidden_statuses``, updates the status
        filter bar, reloads the active table, and tries to restore the
        cursor to the previously selected item.
        """
        if status in self._hidden_statuses:
            self._hidden_statuses.discard(status)
        else:
            self._hidden_statuses.add(status)
        self._update_status_filter_bar()
        self._rebuild_in_place()

    def _update_status_filter_bar(self) -> None:
        """Refresh the status filter bar text.

        Shows one ``[status: shown/hidden]`` badge per resolved status
        defined in the tracker config, plus a tag hidden count when any
        tags are hidden.  The bar is visible when at least one resolved
        status exists in the config or tags are hidden.
        """
        bar = self.query_one("#status-filter-bar", Static)
        resolved = self._tracker_set.config.resolved_statuses
        has_hidden_tags = bool(self._hidden_tags)
        if not resolved and not has_hidden_tags and not self._hide_tagged:
            bar.display = False
            return
        parts: list[str] = []
        for s in resolved:
            state = "hidden" if s in self._hidden_statuses else "shown"
            parts.append(f"[{s}: {state}]")
        if has_hidden_tags:
            parts.append(f"[tags hidden: {len(self._hidden_tags)}]")
        if self._hide_tagged:
            parts.append("[tagged: hidden]")
        bar.update("  ".join(parts))
        bar.display = True

    def action_move_up(self) -> None:
        """Move the selected item up one row in the display order."""
        self._move_selected(-1)

    def action_move_down(self) -> None:
        """Move the selected item down one row in the display order."""
        self._move_selected(1)

    def _move_selected(self, direction: int) -> None:
        """Move selected item up (-1) or down (+1) in custom display order.

        Operates on the flat table view only (not tree view).  At list
        boundaries the move is a no-op.  After moving, the custom order
        is persisted immediately and the table is refreshed.
        """
        if self._search_engaged():
            self.notify("Reordering is off while the list shows search hits")
            return
        item = self._get_selected_item()
        if not item:
            return
        displayed = self._filtered_items()
        idx = next((i for i, it in enumerate(displayed) if it.id == item.id), None)
        if idx is None:
            return  # pragma: no cover
        target = idx + direction
        if target < 0 or target >= len(displayed):
            return  # boundary — no-op
        # Ensure custom_order is populated from current display
        self._ensure_custom_order(displayed)
        # Swap in custom_order
        a_id, b_id = item.id, displayed[target].id
        a_idx = self._custom_order.index(a_id)
        b_idx = self._custom_order.index(b_id)
        self._custom_order[a_idx], self._custom_order[b_idx] = (
            self._custom_order[b_idx], self._custom_order[a_idx]
        )
        # Pass ALL v2 fields. The v1-schema fallback (when no v2 kwargs
        # are passed) drops human_read_state, hidden_tags, toggle_sessions,
        # last_filters, hide_tagged, and race_log_path from the file. The
        # next TUI session that loads the file would see those as
        # defaults / empty, silently corrupting user state.
        if not _save_tui_preferences(
            self._prefs_path, self._hidden_statuses, self._custom_order,
            hidden_tags=self._hidden_tags,
            toggle_sessions=self._toggle_sessions,
            last_filters=self._last_filters,
            hide_tagged=self._hide_tagged,
            human_read_state=self._human_read_state,
        ):
            self.notify("Could not save display order (permission denied)",
                        severity="warning")
        self._selected_item_id = item.id
        self._rebuild_in_place()

    def _ensure_custom_order(self, displayed: list[CompiledItem]) -> None:
        """Populate ``_custom_order`` from *displayed* items if incomplete.

        If any displayed item is missing from the current order list, the
        order is rebuilt from the currently displayed items, preserving
        existing positions for items already present.
        """
        displayed_ids = {it.id for it in displayed}
        if displayed_ids <= set(self._custom_order):
            return  # all displayed items are already in the order
        # Rebuild: keep existing order for known items, append new ones
        existing = [oid for oid in self._custom_order if oid in displayed_ids]
        existing_set = set(existing)
        for it in displayed:
            if it.id not in existing_set:
                existing.append(it.id)
        self._custom_order = existing

    def _toggle_tag(self, tag: str) -> None:
        """Show or hide items with the given *tag*.

        Toggles the tag in ``_hidden_tags``, updates the status filter bar,
        reloads the active table, and tries to restore the cursor.
        """
        if tag in self._hidden_tags:
            self._hidden_tags.discard(tag)
        else:
            self._hidden_tags.add(tag)
        self._update_status_filter_bar()
        self._rebuild_in_place()

    def _increment_toggle_count(self, key: str) -> None:
        """Bump toggle count for *key* in the current session."""
        self._current_session_counts[key] = (
            self._current_session_counts.get(key, 0) + 1
        )

    def _clear_all_filters(self) -> None:
        """Save current filters to _last_filters and clear all."""
        self._last_filters = {
            "hidden_statuses": sorted(self._hidden_statuses),
            "hidden_tags": sorted(self._hidden_tags),
            "hide_tagged": self._hide_tagged,
        }
        self._hidden_statuses.clear()
        self._hidden_tags.clear()
        self._hide_tagged = False
        self._update_status_filter_bar()
        self._rebuild_in_place()
        if self._filter_panel_visible:
            self._refresh_filter_panel()

    def _restore_last_filters(self) -> None:
        """Restore filters from _last_filters."""
        self._hidden_statuses = set(
            self._last_filters.get("hidden_statuses", []),
        )
        self._hidden_tags = set(
            self._last_filters.get("hidden_tags", []),
        )
        self._hide_tagged = bool(self._last_filters.get("hide_tagged", False))
        self._update_status_filter_bar()
        self._rebuild_in_place()
        if self._filter_panel_visible:
            self._refresh_filter_panel()

    def _refresh_filter_panel(self) -> None:
        """Rebuild filter panel content with statuses, tags, counts, and fav 5.

        Populates both the wide-mode (#filter-panel-content) and standard-mode
        (#std-filter-content) Static widgets with the same content.
        """
        items = self._items
        statuses = list(self._tracker_set.config.statuses)
        well_known = self._tracker_set.config.well_known_tags
        all_tags = _collect_all_tags(items, well_known)
        fav_5 = _compute_fav_5(
            self._toggle_sessions + (
                [self._current_session_counts]
                if self._current_session_counts else []
            ),
        )
        # Count items per status and tag
        status_counts: dict[str, int] = {}
        for item in items:
            status_counts[item.status] = status_counts.get(item.status, 0) + 1
        tag_counts: dict[str, int] = {}
        for item in items:
            for t in item.tags:
                tag_counts[t] = tag_counts.get(t, 0) + 1

        # Build ordered entry list: fav 5 first, then statuses, then tags
        self._filter_entries = []
        self._filter_line_to_entry = {}
        lines: list[str] = []
        active_count = (
            len(self._hidden_statuses) + len(self._hidden_tags)
            + (1 if self._hide_tagged else 0)
        )
        lines.append(f"Filters Active: {active_count}")
        lines.append("")

        idx = 1

        # Favorites section
        fav_entries: list[tuple[str, str, bool, int]] = []
        for key in fav_5:
            if key.startswith("status:"):
                name = key[7:]
                is_hidden = name in self._hidden_statuses
                count = status_counts.get(name, 0)
            elif key.startswith("tag:"):
                name = key[4:]
                is_hidden = name in self._hidden_tags
                count = tag_counts.get(name, 0)
            else:
                continue
            fav_entries.append((key, name, is_hidden, count))

        if fav_entries:
            lines.append("── Favorites ──")
            for key, name, is_hidden, count in fav_entries:
                entry_idx = idx if idx <= 9 else 0
                self._filter_line_to_entry[len(lines)] = idx
                lines.append(
                    _format_filter_entry(entry_idx, name, is_hidden, count, is_fav=True),
                )
                self._filter_entries.append((key, name))
                idx += 1

        # Statuses section
        lines.append("── Statuses ──")
        for s in statuses:
            key = f"status:{s}"
            is_hidden = s in self._hidden_statuses
            count = status_counts.get(s, 0)
            entry_idx = idx if idx <= 9 else 0
            self._filter_line_to_entry[len(lines)] = idx
            lines.append(
                _format_filter_entry(entry_idx, s, is_hidden, count),
            )
            self._filter_entries.append((key, s))
            idx += 1

        # Tags section — always show "Tagged" meta-entry first
        tagged_count = sum(1 for item in items if item.tags)
        lines.append("── Tags ──")
        entry_idx_display = idx if idx <= 9 else 0
        self._filter_line_to_entry[len(lines)] = idx
        lines.append(
            _format_filter_entry(
                entry_idx_display, "Tagged", self._hide_tagged, tagged_count,
            ),
        )
        self._filter_entries.append(("meta:tagged", "Tagged"))
        idx += 1

        # Then individual tag entries
        if all_tags:
            for t in all_tags:
                key = f"tag:{t}"
                is_hidden = t in self._hidden_tags
                count = tag_counts.get(t, 0)
                entry_idx = idx if idx <= 9 else 0
                self._filter_line_to_entry[len(lines)] = idx
                lines.append(
                    _format_filter_entry(entry_idx, t, is_hidden, count),
                )
                self._filter_entries.append((key, t))
                idx += 1

        content = "\n".join(lines)
        # Update both panel locations
        try:
            self.query_one("#filter-panel-content", Static).update(content)
        except Exception:  # pragma: no cover
            pass
        try:
            self.query_one("#std-filter-content", Static).update(content)
        except Exception:  # pragma: no cover
            pass

    def _quick_toggle(self, idx: int) -> None:
        """Toggle filter entry at 1-based index *idx*.

        Maps the number to the corresponding entry from ``_filter_entries``
        (fav 5 first, then statuses, then tags) and toggles visibility.
        """
        if idx < 1 or idx > len(self._filter_entries):
            return
        key, _label_name = self._filter_entries[idx - 1]
        if key.startswith("status:"):
            status = key[7:]
            self._toggle_status(status)
            self._increment_toggle_count(key)
        elif key.startswith("tag:"):
            tag = key[4:]
            self._toggle_tag(tag)
            self._increment_toggle_count(key)
        elif key.startswith("meta:"):
            if key == "meta:tagged":
                self._hide_tagged = not self._hide_tagged
                self._update_status_filter_bar()
                self._rebuild_in_place()
            self._increment_toggle_count(key)
        if self._filter_panel_visible:
            self._refresh_filter_panel()

    def on_key(self, event: Any) -> None:
        """Handle digit key quick-toggles when filter panel is visible."""
        if not self._filter_panel_visible:
            return
        key = event.key
        if key in ("1", "2", "3", "4", "5", "6", "7", "8", "9"):
            event.prevent_default()
            self._quick_toggle(int(key))

    def on_click(self, event: Click) -> None:
        """Toggle filter entry when clicking on a filter panel line."""
        if not self._filter_panel_visible:
            return
        widget = event.widget
        if not isinstance(widget, Static):
            return
        if widget.id not in ("filter-panel-content", "std-filter-content"):
            return
        entry_idx = self._filter_line_to_entry.get(event.y)
        if entry_idx is not None:
            self._quick_toggle(entry_idx)

    async def action_quit(self) -> None:
        """Save TUI preferences (v2) and exit."""
        # Append current session counts to toggle_sessions
        sessions = list(self._toggle_sessions)
        if self._current_session_counts:
            sessions.append(self._current_session_counts)
        if not _save_tui_preferences(
            self._prefs_path, self._hidden_statuses, self._custom_order,
            hidden_tags=self._hidden_tags,
            toggle_sessions=sessions,
            last_filters=self._last_filters,
            hide_tagged=self._hide_tagged,
            human_read_state=self._human_read_state,
        ):
            self.notify("Could not save preferences (permission denied)",
                        severity="warning")
        await super().action_quit()

    def action_yank(self) -> None:
        """Copy text to the system clipboard via OSC 52.

        When the ``#chat-input`` TextArea is focused and has a selection,
        yanks only the selected text.  Otherwise falls back to yanking the
        full detail text for the currently selected tracker item.

        Rich markup is stripped so the clipboard receives plain text
        (e.g. ``Title:`` not ``[bold reverse]Title:[/]``).
        """
        from rich.text import Text

        # If the chat TextArea is focused with a selection, yank that
        try:
            text_area = self.query_one("#chat-input", TextArea)
            if text_area.has_focus and text_area.selected_text:
                self.copy_to_clipboard(text_area.selected_text)
                self.notify("Copied selection to clipboard")
                return
        except Exception:  # pragma: no cover
            pass

        item = self._get_selected_item()
        if not item:
            self.notify("No item selected", severity="warning")
            return
        fields_schema = self._get_fields_schema(item)
        lines = _format_detail_lines(
            item, tier=self._layout_tier, fields_schema=fields_schema,
            blockers_of=self._blockers_of,
        )
        plain_text = Text.from_markup("\n".join(lines)).plain
        self.copy_to_clipboard(plain_text)
        self.notify(f"Copied {item.id} to clipboard")

    def action_capture_screenshot(self) -> None:
        """Save SVG screenshot and open annotation mode (ADR-0020).

        Captures the current TUI screen as SVG, saves it, then opens
        the annotation overlay. If the user adds annotations, the SVG
        is re-saved with annotation elements injected.
        """
        from datetime import datetime

        from hypergumbo_tracker.annotations import screenshot_path as _screenshot_path

        item = self._get_selected_item()
        # Use short proquint prefix for filename readability
        if item:
            parts = item.id.split("-")
            item_id = "-".join(parts[:3]) if len(parts) >= 3 else item.id
        else:
            item_id = "screen"

        ts = datetime.now()
        rel_path = _screenshot_path(item_id, ts)
        svg = self.export_screenshot()

        # Try .agent/screenshots/ first, fall back to a user-owned temp dir
        # if not writable (e.g., different user than .agent/ owner).
        import os
        import tempfile

        path = self._tracker_set._tracker_root / "screenshots" / rel_path.name
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(svg)
        except PermissionError:
            # Use $TMPDIR/<uid>-htrac-screenshots/ so each user gets their
            # own writable directory (avoids cross-user permission issues).
            fallback = Path(tempfile.gettempdir()) / f"{os.getuid()}-htrac-screenshots"
            fallback.mkdir(parents=True, exist_ok=True)
            path = fallback / rel_path.name
            path.write_text(svg)
        self.notify(f"Screenshot saved: {path}")

        # Capture fully-styled screen strips for the annotation overlay.
        # Uses _compositor.render_strips() which returns Strip objects with
        # all Rich styles intact — these are replayed by the canvas widget
        # to show the original screen content behind annotations.
        try:
            frozen_strips = list(self.screen._compositor.render_strips())
        except Exception:  # pragma: no cover — defensive for compositor access
            frozen_strips = []  # pragma: no cover

        # Open annotation mode
        self._pending_screenshot_path = path
        self._pending_svg = svg
        self.push_screen(
            AnnotationScreen(svg, frozen_strips=frozen_strips),
            callback=self._on_annotation_result,
        )

    def _on_annotation_result(
        self, annotations: list[object] | None,
    ) -> None:
        """Handle annotation screen result — inject annotations into SVG."""
        if annotations is None or not annotations:
            return

        from hypergumbo_tracker.annotations import (
            ArrowAnnotation,
            LabelAnnotation,
            RectAnnotation,
            sanitize_label_text,
        )

        path = self._pending_screenshot_path
        svg = self._pending_svg

        # Build SVG annotation group.
        # Extract actual cell geometry from the SVG rather than
        # hardcoding — Textual's cell dimensions depend on font size
        # and the SVG includes a title bar offset.
        import re

        cell_w, cell_h, y_offset = 12.2, 24.4, 0.0  # defaults

        # Cell height: find the small repeating background rects (one per
        # terminal line).  Skip the first large rect (terminal background)
        # by filtering for heights < 50px — line rects are ~24px.
        bg_rects = re.findall(
            r'<rect x="[\d.]+" y="([\d.]+)" width="[\d.]+" height="([\d.]+)"',
            svg[:10000],
        )
        line_rects = [(float(y), float(h)) for y, h in bg_rects if float(h) < 50]
        if len(line_rects) >= 2:
            cell_h = line_rects[0][1]  # height of a line rect
            y_offset = line_rects[0][0]  # y of first line = title bar height

        # Cell width: look for single-character text elements with textLength
        single_chars = re.findall(
            r'<text[^>]*?textLength="([\d.]+)"[^>]*?>[^<]</text>',
            svg[:15000],
        )
        if single_chars:
            cell_w = float(single_chars[0])
        elements: list[str] = []
        for ann in annotations:
            if isinstance(ann, RectAnnotation):
                x = ann.cell_x1 * cell_w
                y = ann.cell_y1 * cell_h + y_offset
                w = (ann.cell_x2 - ann.cell_x1) * cell_w
                h = (ann.cell_y2 - ann.cell_y1) * cell_h
                elements.append(
                    f'<rect x="{x:.1f}" y="{y:.1f}" '
                    f'width="{w:.1f}" height="{h:.1f}" '
                    f'fill="none" stroke="{ann.color}" '
                    f'stroke-width="2" opacity="0.8"/>'
                )
            elif isinstance(ann, ArrowAnnotation):
                x1 = ann.from_x * cell_w + cell_w / 2
                y1 = ann.from_y * cell_h + y_offset + cell_h / 2
                x2 = ann.to_x * cell_w + cell_w / 2
                y2 = ann.to_y * cell_h + y_offset + cell_h / 2
                elements.append(
                    f'<line x1="{x1:.1f}" y1="{y1:.1f}" '
                    f'x2="{x2:.1f}" y2="{y2:.1f}" '
                    f'stroke="{ann.color}" stroke-width="2" '
                    f'marker-end="url(#arrowhead)" opacity="0.8"/>'
                )
            elif isinstance(ann, LabelAnnotation):
                x = ann.cell_x * cell_w
                y = ann.cell_y * cell_h + y_offset + cell_h * 0.75
                text = sanitize_label_text(ann.text)
                # Use cell_h as font size (matches SVG grid) rather
                # than a fixed size (WI-gikut)
                font_size = cell_h * 0.8
                elements.append(
                    f'<text x="{x:.1f}" y="{y:.1f}" '
                    f'fill="{ann.color}" font-size="{font_size:.1f}" '
                    f'font-family="monospace">{text}</text>'
                )

        if elements:
            # Add arrowhead marker if any arrows present
            has_arrows = any(
                isinstance(a, ArrowAnnotation) for a in annotations
            )
            defs = ""
            if has_arrows:
                defs = (
                    '<defs><marker id="arrowhead" markerWidth="10" '
                    'markerHeight="7" refX="10" refY="3.5" orient="auto">'
                    '<polygon points="0 0, 10 3.5, 0 7" fill="#ff3333"/>'
                    '</marker></defs>\n'
                )
            group = (
                defs
                + '<g class="annotations">\n'
                + "\n".join(f"  {e}" for e in elements)
                + "\n</g>"
            )
            # Inject before closing </svg>
            svg_annotated = svg.replace("</svg>", f"{group}\n</svg>")
            path.write_text(svg_annotated)
            self.notify(
                f"Annotated screenshot saved: {path}",
                severity="information",
            )

    # ------------------------------------------------------------------
    # Write helpers
    # ------------------------------------------------------------------

    def _get_selected_item(self) -> CompiledItem | None:
        """Return the CompiledItem for the currently highlighted row.

        Works in all layout tiers: compact table, standard/wide table,
        and tree mode. Returns None when no item is selected or the
        tier is too-small.
        """
        if self._layout_tier == "too-small":
            return None

        if self._layout_tier in ("standard", "wide"):
            if self._tree_mode:
                if self._selected_item_id:
                    return next(
                        (i for i in self._items
                         if i.id == self._selected_item_id),
                        None,
                    )
                return None
            table = self.query_one("#std-table", DataTable)
        else:
            table = self.query_one("#item-table", DataTable)

        if table.row_count == 0:
            return None

        row_keys = list(table.rows.keys())
        cursor_row = table.cursor_coordinate.row
        if cursor_row >= len(row_keys):
            return None  # pragma: no cover

        item_id = str(row_keys[cursor_row].value)
        return next(
            (i for i in self._items if i.id == item_id), None,
        )

    def _reload_after_write(self, select_id: str | None = None) -> None:
        """Reload items from TrackerSet and refresh the active table.

        Captures the active DataTable's scroll offset before the rebuild
        and restores it afterward so users don't lose their place after
        a submit (or a background reload from an external write). The
        cursor position is independently restored by item ID via
        ``_restore_selection``.

        Scroll restoration is deferred via ``call_after_refresh`` because
        ``_populate_table`` issues ``table.move_cursor(row=0)`` during
        the rebuild, which scrolls the viewport to the top. Applying
        ``scroll_to`` synchronously in the same tick gets consumed by
        that internal scroll; scheduling the restore for after the next
        render pass lets the new virtual size settle first.
        """
        if select_id:
            self._selected_item_id = select_id
        self._rebuild_in_place(reload_items=True)

    def _rebuild_in_place(self, *, reload_items: bool = False) -> None:
        """Rebuild the item list without moving the user's place in it.

        Every rebuild that is not a new search — Mark Read / Mark Unread,
        a status or tag toggle, the full-ID toggle, a reorder, a write, a
        background reload — goes through here. ``_populate_table`` clears the
        table and leaves the cursor on row 0, which scrolls the viewport to
        the top, so a rebuild that skipped this would jump the list to the
        top.

        Captures the scroll offset and the cursor row, rebuilds (re-reading
        items from the TrackerSet when *reload_items*), puts the cursor back
        on the selected item (or, if that item is gone, on the same row
        index), and restores the offset after the next refresh. If the cursor
        was on screen before, it is kept on screen; if the user had scrolled
        it out of view (mouse wheel), the offset alone is restored, so a
        background reload never yanks the view back to the cursor.
        """
        saved_scroll = self._capture_active_scroll()
        saved_row = self._capture_cursor_row()
        cursor_was_visible = self._cursor_in_view()
        if reload_items:
            self._load_items()
        else:
            self._reload_active_table()
        self._restore_selection(fallback_row=saved_row)
        if self._multi_selected:
            self._prune_multi_selection()
        self.call_after_refresh(
            self._restore_active_scroll, saved_scroll,
            keep_cursor_visible=cursor_was_visible,
        )

    def _cursor_in_view(self) -> bool:
        """True when the active table's cursor row is inside its viewport.

        Every row is added at the default height of one line, so a row's
        virtual y is its index and the viewport spans the content height
        minus the fixed header.
        """
        table = self._active_table()
        if table is None or not table.row_count:
            return False
        header = table.header_height if table.show_header else 0
        top = table.scroll_y
        bottom = top + table.scrollable_content_region.height - header
        return top <= table.cursor_row < bottom

    def _capture_cursor_row(self) -> int | None:
        """Return the active table's cursor row, or ``None`` before mount."""
        table = self._active_table()
        return None if table is None else table.cursor_row

    def _active_table(self) -> DataTable[Any] | None:
        """Return the DataTable of the current tier, or ``None`` before mount
        (no screen yet, so ``query_one`` raises), as in
        ``_capture_active_scroll``."""
        widget_id = (
            "#std-table" if self._layout_tier in ("standard", "wide")
            else "#item-table"
        )
        try:
            return self.query_one(widget_id, DataTable)
        except Exception:  # defensive pre-mount path: no screen yet
            return None

    def _capture_active_scroll(self) -> tuple[str, float] | None:
        """Return ``(widget_id, scroll_y)`` for the currently-rendered item
        list, or ``None`` if no table is mounted yet.

        Two layout tiers mount different DataTable IDs (``#std-table``
        for standard/wide, ``#item-table`` for compact). Whichever one
        is currently present answers the probe; the other raises
        ``NoMatches`` and is skipped. A broad ``Exception`` catch covers
        the pre-mount path where the app has no screen at all and
        ``query_one`` raises earlier in the DOM-base resolution.
        """
        for widget_id in ("#std-table", "#item-table"):
            try:
                table = self.query_one(widget_id)
            except Exception:  # noqa: S112  # nosec B112 — defensive pre-mount path; no logger available on unmounted App
                continue
            return (widget_id, float(getattr(table, "scroll_y", 0.0)))
        return None

    def _restore_active_scroll(
        self, saved: tuple[str, float] | None,
        *, keep_cursor_visible: bool = False,
    ) -> None:
        """Restore a scroll offset previously captured via
        ``_capture_active_scroll``.

        If the captured widget is no longer mounted (because the layout
        tier changed between capture and restore), fall through to
        whichever table IS mounted and apply the saved y offset there.
        Textual's ``scroll_to`` clamps the y offset to the table's
        scrollable bounds, so overflow is harmless. A broad ``Exception``
        catch mirrors ``_capture_active_scroll`` for the pre-mount case.

        The offset is applied immediately. With *keep_cursor_visible* (the
        cursor was on screen before the rebuild) the cursor is then scrolled
        into view, which moves the viewport only when the rebuild put the
        cursor outside it (rows above it were filtered away, so the restored
        offset no longer shows it). When the list did not change under the
        cursor, the offset stays exactly as it was.
        """
        if saved is None:
            return
        saved_widget_id, saved_y = saved
        # Deduplicate candidate widget IDs while preserving order. If
        # saved_widget_id is already one of the standard table IDs, it
        # only appears once in the try loop below.
        candidates = list(dict.fromkeys(
            (saved_widget_id, "#std-table", "#item-table"),
        ))
        for widget_id in candidates:
            try:
                table = self.query_one(widget_id)
            except Exception:  # noqa: S112  # nosec B112 — defensive pre-mount path; no logger available on unmounted App
                continue
            table.scroll_to(y=saved_y, animate=False, immediate=True)
            if (
                keep_cursor_visible
                and isinstance(table, DataTable)
                and table.row_count
            ):
                table.move_cursor(row=table.cursor_row, scroll=True)
            return

    def _check_external_writes(self) -> None:
        """Timer callback: reload if any tier's ops files have changed
        externally.

        Defers the reload entirely while any modal screen is open, so a
        background tick can't race with an in-progress edit against
        external state. ``_last_ops_signature`` is not advanced on the
        skip path, so the next tick after the modal closes will still
        detect whatever accumulated while the modal was up.

        On a non-skipped tick, computes the mtime signature across all
        three tier ops directories and compares it to the last-seen
        value. On advance, reuses ``_reload_after_write`` (which
        preserves cursor position via ``_restore_selection`` and scroll
        offset via the capture/restore helpers) and follows up with
        ``_update_status_filter_bar`` so newly-introduced statuses
        surface in the filter bar. ``#chat-input`` text and focus are
        untouched by ``_load_items``.
        """
        if len(self.screen_stack) > 1:
            return
        # Refresh the edit-mode banner (WI-zonur) on every tick so the countdown
        # ticks down smoothly even when no ops have changed.
        self._update_edit_mode_banner()
        try:
            sig = self._tracker_set.ops_mtime_signature()
            if sig == self._last_ops_signature:
                return
            self._last_ops_signature = sig
            self._reload_after_write(select_id=self._selected_item_id)
            self._update_status_filter_bar()
        except OSError:
            # A transient FS error during idle refresh must never kill
            # the event loop. Persistent errors surface on the next
            # user-initiated action; the race log captures the event.
            return

    # ------------------------------------------------------------------
    # Multi-selection (Shift+click / Space on the std table)
    # ------------------------------------------------------------------

    def _row_num_label(self, idx: int, item_id: str) -> str:
        """The ``#`` cell text: the 1-based row number, with the
        multi-select check in front when the row is selected."""
        check = _SELECT_MARK if item_id in self._multi_selected else ""
        return f"{check}{idx + 1}"

    def on_item_table_row_shift_clicked(
        self, message: ItemTable.RowShiftClicked,
    ) -> None:
        """Shift+click toggles the clicked row in the multi-selection.

        Starting a selection takes the row that was highlighted before the
        click as its first member, so highlight-then-Shift+click selects
        both. The cursor follows the click.
        """
        anchor = self._selected_item_id
        if not self._multi_selected and anchor and anchor != message.item_id:
            self._multi_selected.add(anchor)
        self._multi_selected ^= {message.item_id}
        table = self.query_one("#std-table", DataTable)
        self._selected_item_id = message.item_id
        table.move_cursor(row=message.row_index)
        self._refresh_selection_view()

    def on_item_table_row_plain_clicked(
        self, message: ItemTable.RowPlainClicked,
    ) -> None:
        """A plain click ends a multi-selection and shows the clicked item."""
        if not self._multi_selected:
            return
        self._multi_selected.clear()
        self._selected_item_id = message.item_id
        self._refresh_selection_view()

    def action_toggle_select(self) -> None:
        """Space: add or remove the highlighted row in the multi-selection.

        The keyboard route to the same selection, for terminals that keep
        Shift+click for their own text selection and never report it.
        Standard/wide table only; a no-op in compact tier and tree view.
        """
        if self._layout_tier not in ("standard", "wide") or self._tree_mode:
            return
        item = self._get_selected_item()
        if item is None:
            return  # pragma: no cover — an empty table has no cursor row
        self._multi_selected ^= {item.id}
        self._refresh_selection_view()

    def _clear_multi_selection(self) -> None:
        self._multi_selected.clear()
        self._refresh_selection_view()

    def _prune_multi_selection(self) -> None:
        """Keep only selected items that are still rows of the std table, so
        a batch action never reaches an item the user can no longer see,
        and redraw the selection view."""
        try:
            table = self.query_one("#std-table", DataTable)
        except NoMatches:  # pragma: no cover — race: compose not finished
            return
        listed = {str(rk.value) for rk in table.rows}
        if self._layout_tier not in ("standard", "wide") or self._tree_mode:
            listed = set()
        self._multi_selected &= listed
        self._refresh_selection_view()

    def _refresh_selection_view(self) -> None:
        """Redraw the check marks and the right panel for the current
        selection state."""
        item_id = self._selected_item_id
        if item_id is None:
            return  # pragma: no cover — a row is always highlighted here
        self._update_chain_highlight(item_id)
        if self._multi_selected:
            self._show_multi_detail()
        else:
            self._show_std_detail(item_id)

    def _show_multi_detail(self) -> None:
        """Right panel for a multi-selection: a generic message, since the
        detail view is per item."""
        n = len(self._multi_selected)
        noun = "item" if n == 1 else "items"
        lines = [
            f"[bold]({n} {noun} selected)[/bold]",
            "",
            "Mark Read / Mark Unread apply to every selected item.",
            "Shift+click or Space adds or removes a row; "
            "Esc or a plain click clears the selection.",
        ]
        if self._selected_item_id:
            lines += [
                "",
                "[dim]Other keys act on the highlighted row: "
                f"{self._selected_item_id}[/dim]",
            ]
        self.query_one("#std-detail-content", Static).update("\n".join(lines))
        if self._layout_tier == "wide":
            self.query_one("#activity-content", Static).update("")

    # ------------------------------------------------------------------
    # Human read/unread state management
    # ------------------------------------------------------------------

    def _mark_human_read(self, item_id: str) -> None:
        """Mark an item as read by the human."""
        self._set_human_read([item_id], read=True)

    def _mark_human_unread(self, item_id: str) -> None:
        """Mark an item as unread by the human."""
        self._set_human_read([item_id], read=False)

    def _set_human_read(self, item_ids: list[str], *, read: bool) -> None:
        """Set the human read state of every item in *item_ids* at once.

        Stores each override in ``_human_read_state`` keyed by discussion
        length so auto-toggle can invalidate it when new entries arrive,
        then saves the preferences once and rebuilds the list once, however
        many items there are (the batch Mark Read of a multi-selection).
        """
        by_id = {i.id: i for i in self._items}
        items = [by_id[i] for i in item_ids if i in by_id]
        if not items:
            return  # pragma: no cover — ids come from the listed rows
        for item in items:
            self._human_read_state[item.id] = {
                "read": read,
                "discussion_len": len(item.discussion),
            }
        if read and self._reader.is_person:
            # The same acknowledgement `htrac show` stores, so the CLI agrees.
            # An agent acknowledges only by posting (read_state).
            try:
                acknowledge(self._read_state_path, items)
            except OSError:
                pass  # the thread then stays unread to the CLI: the safe side
        self._save_human_read_state()
        self._rebuild_in_place()

    def _save_human_read_state(self) -> None:
        """Persist the human read state to the preferences file."""
        _save_tui_preferences(
            self._prefs_path, self._hidden_statuses, self._custom_order,
            hidden_tags=self._hidden_tags,
            toggle_sessions=self._toggle_sessions,
            last_filters=self._last_filters,
            hide_tagged=self._hide_tagged,
            human_read_state=self._human_read_state,
        )

    # ------------------------------------------------------------------
    # Write actions
    # ------------------------------------------------------------------

    def on_button_pressed(self, event: Button.Pressed) -> None:
        """Handle button presses: chat Send, mark-read, mark-unread."""
        if event.button.id in ("mark-read", "mark-unread"):
            read = event.button.id == "mark-read"
            if self._multi_selected:
                targets = sorted(self._multi_selected)
                self._set_human_read(targets, read=read)
                state = "read" if read else "unread"
                self.notify(f"Marked {len(targets)} item(s) {state}")
                return
            item = self._get_selected_item()
            if item:
                self._set_human_read([item.id], read=read)
            return
        if event.button.id != "chat-send":
            return
        item = self._get_selected_item()
        if not item:
            self.notify("No item selected", severity="warning")
            return
        text_area = self.query_one("#chat-input", TextArea)
        message = text_area.text.strip()
        if not message:
            return
        try:
            self._tracker_set.discuss(item.id, message)
            text_area.clear()
            self.notify(f"Discussion added to {item.id}")
            self._reload_after_write(item.id)
        except (
            ItemNotFoundError,
            LockedFieldError,
            DiscussionRateLimitError,
            PermissionError,
        ) as e:
            self.notify(str(e), severity="error")

    def action_discuss(self) -> None:
        """Open the discuss modal for the selected item."""
        item = self._get_selected_item()
        if not item:
            self.notify("No item selected", severity="warning")
            return
        self.push_screen(
            DiscussScreen(item.id, item.title),
            callback=partial(self._on_discuss, item.id),
        )

    def _on_discuss(self, item_id: str, message: str | None) -> None:
        """Handle discuss modal result."""
        if message is None:
            return
        try:
            self._tracker_set.discuss(item_id, message)
            self.notify(f"Discussion added to {item_id}")
            self._reload_after_write(item_id)
        except (
            ItemNotFoundError,
            LockedFieldError,
            DiscussionRateLimitError,
            PermissionError,
        ) as e:
            self.notify(str(e), severity="error")

    def action_discuss_clear(self) -> None:
        """Open confirmation dialog to clear discussion."""
        item = self._get_selected_item()
        if not item:
            self.notify("No item selected", severity="warning")
            return
        self.push_screen(
            ConfirmScreen(f"Clear discussion for '{item.title}'?"),
            callback=partial(self._on_discuss_clear, item.id),
        )

    def _on_discuss_clear(self, item_id: str, confirmed: bool) -> None:
        """Handle discuss-clear confirmation result."""
        if not confirmed:
            return
        try:
            self._tracker_set.discuss(item_id, "", clear=True)
            self.notify(f"Discussion cleared for {item_id}")
            self._reload_after_write(item_id)
        except (PersonAuthorityError, ItemNotFoundError, PermissionError) as e:
            self.notify(str(e), severity="error")

    def action_tier_move(self) -> None:
        """Open the tier-move modal for the selected item."""
        item = self._get_selected_item()
        if not item:
            self.notify("No item selected", severity="warning")
            return
        self.push_screen(
            TierMoveScreen(item.id, item.tier),
            callback=partial(self._on_tier_move, item.id),
        )

    def _on_tier_move(self, item_id: str, move: str | None) -> None:
        """Handle tier-move modal result."""
        if move is None:
            return
        try:
            if move == "promote":
                self._tracker_set.promote(item_id)
            elif move == "demote":
                self._tracker_set.demote(item_id)
            elif move == "stealth":
                self._tracker_set.stealth_item(item_id)
            elif move == "unstealth":
                self._tracker_set.unstealth_item(item_id)
            self.notify(f"Tier moved: {move} for {item_id}")
            self._reload_after_write(item_id)
        except (
            TierMovementError, PersonAuthorityError, ItemNotFoundError,
            PermissionError,
        ) as e:
            self.notify(str(e), severity="error")

    def action_new_item(self) -> None:
        """Open the new-item modal."""
        config = self._tracker_set.config
        kinds = list(config.kinds.keys())
        statuses = list(config.statuses)
        self.push_screen(
            NewItemScreen(
                kinds, statuses, kinds_config=config.kinds,
                default_status=lambda kind: default_status_for(config, kind),
            ),
            callback=self._on_new_item,
        )

    def _on_new_item(self, result: dict[str, Any] | None) -> None:
        """Handle new-item modal result."""
        if result is None:
            return
        try:
            item_id = self._tracker_set.add(**result)
            self.notify(f"Created: {item_id}")
            self._reload_after_write(item_id)
        except Exception as e:
            self.notify(str(e), severity="error")

    def action_edit_item(self) -> None:
        """Open the edit modal for the selected item."""
        item = self._get_selected_item()
        if not item:
            self.notify("No item selected", severity="warning")
            return
        config = self._tracker_set.config
        statuses = list(config.statuses)
        self.push_screen(
            EditItemScreen(item, statuses, kinds_config=config.kinds),
            callback=partial(self._on_edit_item, item.id),
        )

    def _on_edit_item(
        self, item_id: str, result: dict[str, Any] | None,
    ) -> None:
        """Handle edit-item modal result."""
        if result is None:
            return
        try:
            self._tracker_set.update(
                item_id,
                set_fields=result.get("set_fields") or None,
                add_fields=result.get("add_fields") or None,
                remove_fields=result.get("remove_fields") or None,
            )
            self.notify(f"Updated: {item_id}")
            self._reload_after_write(item_id)
        except (
            ItemNotFoundError, LockedFieldError, PermissionError,
            ValueError,
        ) as e:
            self.notify(str(e), severity="error")

    def action_set_parent(self) -> None:
        """Open the parent modal for the selected item."""
        item = self._get_selected_item()
        if not item:
            self.notify("No item selected", severity="warning")
            return
        self.push_screen(
            ParentScreen(item.id, item.parent),
            callback=partial(self._on_set_parent, item.id),
        )

    def _resolve_ids(
        self,
        raw_ids: list[str],
        on_resolved: Any,
        resolved_so_far: list[str] | None = None,
        remaining: list[str] | None = None,
    ) -> None:
        """Resolve raw ID strings (possibly prefixes) to full IDs.

        Unique prefixes auto-resolve via ``TrackerSet._resolve_id``.
        Ambiguous prefixes push a ``DisambiguateScreen`` for interactive
        selection.  Calls ``on_resolved(full_ids)`` on success, or
        ``on_resolved(None)`` on cancel/error.

        Uses a callback chain for disambiguation (no worker required).
        """
        if resolved_so_far is None:
            resolved_so_far = []
        if remaining is None:
            remaining = list(raw_ids)

        while remaining:
            raw = remaining.pop(0)
            try:
                full_id, _store, _tier = self._tracker_set._resolve_id(raw)
                resolved_so_far.append(full_id)
            except AmbiguousPrefixError as exc:
                # Push disambiguation screen; continue chain in callback
                def _on_disambiguate(
                    chosen: str | None,
                    _resolved: list[str] = resolved_so_far,
                    _remaining: list[str] = remaining,
                    _callback: Any = on_resolved,
                ) -> None:
                    if chosen is None:
                        _callback(None)
                        return
                    _resolved.append(chosen)
                    self._resolve_ids(
                        [], _callback, _resolved, _remaining,
                    )

                self.push_screen(
                    DisambiguateScreen(raw, exc.candidates),
                    callback=_on_disambiguate,
                )
                return
            except ItemNotFoundError as exc:
                self.notify(str(exc), severity="error")
                on_resolved(None)
                return

        on_resolved(resolved_so_far)

    def _on_set_parent(self, item_id: str, parent_id: str | None) -> None:
        """Handle set-parent modal result with prefix resolution."""
        if parent_id is None:
            return
        if parent_id:  # non-empty = set parent (empty = clear)
            def _finish_set_parent(resolved: list[str] | None) -> None:
                if resolved is None:
                    return
                self._do_set_parent(item_id, resolved[0])

            self._resolve_ids([parent_id], _finish_set_parent)
            return
        self._do_set_parent(item_id, parent_id)

    def _do_set_parent(self, item_id: str, parent_id: str) -> None:
        """Apply the resolved parent ID update."""
        try:
            self._tracker_set.update(
                item_id,
                set_fields={"parent": parent_id if parent_id else ""},
            )
            self.notify(f"Parent set for {item_id}")
            self._reload_after_write(item_id)
        except (
            ItemNotFoundError, LockedFieldError, AmbiguousPrefixError,
            PermissionError,
        ) as e:
            self.notify(str(e), severity="error")

    def action_edit_before(self) -> None:
        """Open the isbefore-links modal for the selected item."""
        item = self._get_selected_item()
        if not item:
            self.notify("No item selected", severity="warning")
            return
        self.push_screen(
            BeforeScreen(item.id, list(item.isbefore)),
            callback=partial(self._on_edit_before, item.id),
        )

    def _on_edit_before(
        self, item_id: str, result: dict[str, list[str]] | None,
    ) -> None:
        """Handle isbefore-links modal result with prefix resolution."""
        if result is None:
            return
        add_ids = result.get("add", [])
        remove_ids = result.get("remove", [])

        def _finish_before(
            resolved_add: list[str] | None,
            resolved_remove: list[str] | None,
        ) -> None:
            try:
                a_fields = {"isbefore": resolved_add} if resolved_add else None
                r_fields = (
                    {"isbefore": resolved_remove} if resolved_remove else None
                )
                self._tracker_set.update(
                    item_id,
                    add_fields=a_fields,
                    remove_fields=r_fields,
                )
                self.notify(f"Isbefore links updated for {item_id}")
                self._reload_after_write(item_id)
            except (
                ItemNotFoundError, LockedFieldError, AmbiguousPrefixError,
                PermissionError,
            ) as e:
                self.notify(str(e), severity="error")

        def _resolve_removes(resolved_add: list[str] | None) -> None:
            if add_ids and resolved_add is None:
                return
            final_add = resolved_add if add_ids else None
            if remove_ids:
                self._resolve_ids(
                    remove_ids,
                    lambda resolved_rm: (
                        _finish_before(final_add, resolved_rm)
                        if resolved_rm is not None
                        else None
                    ),
                )
            else:
                _finish_before(final_add, None)

        if add_ids:
            self._resolve_ids(add_ids, _resolve_removes)
        else:
            _resolve_removes(None)

    def action_toggle_lock(self) -> None:
        """Open the lock/unlock modal for the selected item."""
        item = self._get_selected_item()
        if not item:
            self.notify("No item selected", severity="warning")
            return
        self.push_screen(
            LockScreen(item.id, item.locked_fields),
            callback=partial(self._on_toggle_lock, item.id),
        )

    def _on_toggle_lock(
        self, item_id: str, result: dict[str, list[str]] | None,
    ) -> None:
        """Handle lock/unlock modal result."""
        if result is None:
            return
        try:
            if result.get("lock"):
                self._tracker_set.lock(item_id, result["lock"])
            if result.get("unlock"):
                self._tracker_set.unlock(item_id, result["unlock"])
            self.notify(f"Lock state updated for {item_id}")
            self._reload_after_write(item_id)
        except (PersonAuthorityError, ItemNotFoundError, PermissionError) as e:
            self.notify(str(e), severity="error")

    def action_toggle_freeze(self) -> None:
        """Toggle freeze/unfreeze on the selected item."""
        item = self._get_selected_item()
        if not item:
            self.notify("No item selected", severity="warning")
            return
        try:
            if item.frozen:
                self._tracker_set.unfreeze(item.id)
                self.notify(f"Unfrozen: {item.id}")
            else:
                self._tracker_set.freeze(item.id)
                self.notify(f"Frozen: {item.id}")
            self._reload_after_write(item.id)
        except (
            PersonAuthorityError, FrozenItemError, ValueError,
            PermissionError,
        ) as e:
            self.notify(str(e), severity="error")

    def action_repair_drift(self) -> None:
        """Repair drift on the selected frozen item."""
        item = self._get_selected_item()
        if not item:
            self.notify("No item selected", severity="warning")
            return
        if not item.frozen:
            self.notify("Item is not frozen", severity="warning")
            return
        drift = self._tracker_set.drift_check(item.id)
        if not drift:
            self.notify("No drift detected", severity="information")
            return

        def _on_confirm(confirmed: bool | None) -> None:
            if not confirmed:
                return
            try:
                self._tracker_set.repair_drift(item.id)
                self.notify(f"Drift repaired: {item.id}")
                self._reload_after_write(item.id)
            except (PersonAuthorityError, ValueError, PermissionError) as e:
                self.notify(str(e), severity="error")

        self.push_screen(
            ConfirmScreen(f"Revert '{item.title}' to frozen state?"),
            _on_confirm,
        )
