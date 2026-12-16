# SPDX-License-Identifier: MPL-2.0
"""Stop hook helpers for the hypergumbo tracker.

Provides count_todos, hash_todos, and generate_guidance functions for
the stop hook governance system (count_todos and generate_guidance are
called by stop_logic.sh via ``scripts/tracker count-todos`` / ``guidance``).
These functions read TrackerSet and raise on failure. The CLI subcommands
that call them (``cli.py``) catch every exception and exit 1. The ``*_safe``
wrappers here catch every exception and return -1 / None instead; only tests
call them.

Design rationale:
- Fail-closed on the count: when ``count-todos`` fails, stop_logic.sh exits 1
  instead of reporting zero TODOs. This is intentional — a broken tracker
  should not silently allow stopping. ``guidance`` is fail-open: when it
  fails, the hook warns and continues without a guidance file.
- Hard/soft distinction: --hard returns only statuses containing "hard"
  from the blocking_statuses list. --soft returns the remainder.
  This matches the hard/soft TODO convention.
- hash_todos is a SHA256 fingerprint of blocking items (id, status, title),
  exposed only through the ``hash-todos`` CLI subcommand. The stop hook's
  circuit breaker does NOT use it: stop_logic.sh hashes file mtimes in the
  progress sentinel directories instead, so progress means changed work
  product rather than changed tracker state.
- generate_guidance writes a markdown guidance file. "Unread" is asked of
  the account running the hook (``read_state.current_reader``) and counts
  only messages from persons. When no such message is unread, the file
  lists blocking items sorted by priority, then, in a separate section
  that blocks nothing (_signature_failure_section), the items holding ops
  that failed their signature (ADR-0066 decision 8): a person's to look
  at, not the agent's to fix, at most ten named, pointing to
  ``htrac validate``. When any message from a person
  is unread to that account, it instead writes the REPLY-FIRST CYCLE
  document (_build_reply_first_guidance, WI-ripuz) that suppresses the
  TODO list.
  In that branch, items whose first unread message starts with a
  ``[[preface]]`` tag go through an LLM precedence gate (WI-mofaz) that
  makes an outbound OpenRouter call only when the tracker config turns it
  on (``stop_hook.precedence_gate.enabled``; off by default and when the
  key is absent) AND OPENROUTER_API_KEY is set; the model is the config's
  ``stop_hook.precedence_gate.model``. Gate off, a missing key or a failed
  call all mean "do not elevate". This replaces the grep-based guidance
  generation formerly in stop_logic.sh.

See ADR-0013 for the full design specification.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

from hypergumbo_tracker import user_state
from hypergumbo_tracker.models import (
    DEFAULT_PRECEDENCE_GATE_MODEL,
    CompiledItem,
    TrackerConfig,
    Tier,
    load_config,
)
from hypergumbo_tracker.read_state import Reader, current_reader
from hypergumbo_tracker.trackerset import TrackerSet

# [[preface]] detector (WI-mofaz Phase 2). Must be anchored at char 0 of an
# unread human message, contain at least one non-bracket / non-whitespace char,
# and close with ]]. Single codepath regardless of whether the tag text is
# recognizable English — the LLM gate decides meaning, not this regex.
_PREFACE_RE = re.compile(r"^\[\[([^\[\]\s]+)\]\]")

_OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"


def count_todos(
    tracker_root: Path,
    *,
    hard: bool = False,
    soft: bool = False,
    config: TrackerConfig | None = None,
) -> int:
    """Count blocking items respecting scope and hard/soft filtering.

    Args:
        tracker_root: Path to the .agent/ directory.
        hard: If True, count only hard-blocking statuses (containing "hard").
        soft: If True, count only soft-blocking statuses (remaining blocking).
        config: Optional TrackerConfig. Loaded from tracker_root if None.

    Returns:
        Count of blocking items.
    """
    if config is None:
        config = load_config(tracker_root / "tracker")

    ts = TrackerSet(tracker_root, config=config)
    blocking_statuses = _filter_blocking_statuses(
        config.blocking_statuses, hard=hard, soft=soft
    )

    tiers_to_count: list[Tier]
    if config.scope == "workspace":
        tiers_to_count = [Tier.WORKSPACE, Tier.STEALTH]
    else:
        tiers_to_count = list(Tier)

    count = 0
    for t in tiers_to_count:
        store = ts._tier_stores[t]
        for item in store._compile_all():
            if item.status in blocking_statuses:
                count += 1

    return count


def hash_todos(
    tracker_root: Path,
    *,
    config: TrackerConfig | None = None,
) -> str:
    """Compute SHA256 fingerprint of blocking items for circuit-breaker detection.

    Returns a hex string of SHA256(sorted lines of "id\\tstatus\\ttitle\\n").
    Only includes identity + status fields — ignores discussion, fields, etc.

    Args:
        tracker_root: Path to the .agent/ directory.
        config: Optional TrackerConfig. Loaded from tracker_root if None.

    Returns:
        SHA256 hex string.
    """
    if config is None:
        config = load_config(tracker_root / "tracker")

    ts = TrackerSet(tracker_root, config=config)
    blocking_set = set(config.blocking_statuses)

    tiers_to_count: list[Tier]
    if config.scope == "workspace":
        tiers_to_count = [Tier.WORKSPACE, Tier.STEALTH]
    else:
        tiers_to_count = list(Tier)

    lines: list[str] = []
    for t in tiers_to_count:
        store = ts._tier_stores[t]
        for item in store._compile_all():
            if item.status in blocking_set:
                lines.append(f"{item.id}\t{item.status}\t{item.title}\n")

    lines.sort()
    h = hashlib.sha256("".join(lines).encode())
    return h.hexdigest()


def _filter_blocking_statuses(
    blocking_statuses: list[str],
    *,
    hard: bool = False,
    soft: bool = False,
) -> set[str]:
    """Filter blocking statuses by hard/soft.

    --hard: statuses containing "hard" in the name.
    --soft: remaining blocking statuses (not containing "hard").
    Neither: all blocking statuses.
    """
    if not hard and not soft:
        return set(blocking_statuses)

    hard_set = {s for s in blocking_statuses if "hard" in s}
    soft_set = {s for s in blocking_statuses if "hard" not in s}

    if hard:
        return hard_set
    return soft_set


def count_todos_safe(
    tracker_root: Path,
    *,
    hard: bool = False,
    soft: bool = False,
) -> int:
    """Fail-closed wrapper around count_todos.

    Catches ALL exceptions and returns -1 on failure (caller should
    treat -1 as "blocked" and exit 1).

    Returns:
        Count of blocking items, or -1 on error.
    """
    try:
        return count_todos(tracker_root, hard=hard, soft=soft)
    except Exception:
        print(
            "hypergumbo-tracker: count-todos failed (fail-closed)",
            file=sys.stderr,
        )
        return -1


def hash_todos_safe(tracker_root: Path) -> str | None:
    """Fail-closed wrapper around hash_todos.

    Returns None on error (caller should exit 1).
    """
    try:
        return hash_todos(tracker_root)
    except Exception:
        print(
            "hypergumbo-tracker: hash-todos failed (fail-closed)",
            file=sys.stderr,
        )
        return None


def generate_guidance(
    tracker_root: Path,
    *,
    guidance_dir: Path | None = None,
    config: TrackerConfig | None = None,
) -> str:
    """Generate guidance markdown listing blocking items.

    Loads the tracker, collects all blocking items respecting scope,
    splits into hard/soft groups, sorts by priority then ID, and
    writes a markdown file to guidance_dir.

    Args:
        tracker_root: Path to the .agent/ directory.
        guidance_dir: Directory to write guidance file. Defaults to the
            config's guidance directory (``user_state.guidance_dir``).
        config: Optional TrackerConfig. Loaded from tracker_root if None.

    Returns:
        Absolute path to the generated guidance file.
    """
    if config is None:
        config = load_config(tracker_root / "tracker")
    for notice in config.notices:
        print(f"hypergumbo-tracker: {notice}", file=sys.stderr)

    if guidance_dir is None:
        guidance_dir = user_state.guidance_dir(
            config.state_dir, config.guidance_dir,
            user_state.clone_toplevel(tracker_root),
        )

    guidance_dir.mkdir(parents=True, exist_ok=True)

    ts = TrackerSet(tracker_root, config=config)
    hard_statuses = _filter_blocking_statuses(
        config.blocking_statuses, hard=True,
    )
    soft_statuses = _filter_blocking_statuses(
        config.blocking_statuses, soft=True,
    )

    tiers_to_check: list[Tier]
    if config.scope == "workspace":
        tiers_to_check = [Tier.WORKSPACE, Tier.STEALTH]
    else:
        tiers_to_check = list(Tier)

    hard_items: list[CompiledItem] = []
    violated_items: list[CompiledItem] = []
    soft_items: list[CompiledItem] = []
    all_items: list[CompiledItem] = []

    for t in tiers_to_check:
        store = ts._tier_stores[t]
        for item in store._compile_all():
            item.tier = t
            all_items.append(item)
            if item.status in hard_statuses:
                hard_items.append(item)
            elif item.status == "violated":
                violated_items.append(item)
            elif item.status in soft_statuses:
                soft_items.append(item)

    # Sort by priority (ascending — P0 first) then ID for stability
    hard_items.sort(key=lambda i: (i.priority, i.id))
    violated_items.sort(key=lambda i: (i.priority, i.id))
    soft_items.sort(key=lambda i: (i.priority, i.id))

    # Messages from a person unread to the account running the hook
    # (read_state): the agent, when a vendor hook runs it.
    reader = current_reader(ts)
    blocking_ids = (
        {i.id for i in hard_items}
        | {i.id for i in violated_items}
        | {i.id for i in soft_items}
    )
    items_with_unread_blocking: set[str] = set()
    unread_non_blocking: list[CompiledItem] = []

    for item in all_items:
        if reader.has_unread(item):
            if item.id in blocking_ids:
                items_with_unread_blocking.add(item.id)
            else:
                unread_non_blocking.append(item)

    unread_non_blocking.sort(key=lambda i: (i.priority, i.id))

    # Build guidance markdown
    timestamp = datetime.datetime.now(tz=datetime.timezone.utc)
    filename = f"stop_guidance_{timestamp.strftime('%m%d%Y_%H%M')}.md"
    filepath = guidance_dir / filename

    # REPLY-FIRST CYCLE branch (WI-ripuz): when any unread human messages
    # exist — blocking or non-blocking — the guidance document changes
    # shape entirely. The TODO list is suppressed to force the agent off
    # the "forward-march vibe" and onto reply debt. See ADR-0008 and
    # WI-ripuz for the rationale.
    unread_total = len(items_with_unread_blocking) + len(unread_non_blocking)
    if unread_total > 0:
        filepath.write_text(
            _build_reply_first_guidance(
                timestamp=timestamp,
                all_items=all_items,
                items_with_unread_blocking=items_with_unread_blocking,
                unread_non_blocking=unread_non_blocking,
                reader=reader,
                gate_model=(
                    config.precedence_gate_model
                    if config.precedence_gate_enabled
                    else None
                ),
            )
        )
        return str(filepath.resolve())

    # Default (no-reply-debt) branch: the REPLY-FIRST branch above handles
    # any scenario where unread_non_blocking or items_with_unread_blocking
    # is non-empty, so here both are empty and we only emit the straight
    # TODO / violated / soft listing.
    lines: list[str] = []
    lines.append(f"# Stop Hook Guidance — {timestamp.strftime('%Y-%m-%dT%H:%M:%SZ')}")
    lines.append("")
    lines.append("## Status")
    lines.append(f"- Hard TODO Items: {len(hard_items)}")
    if violated_items:
        lines.append(f"- Invariant Violations: {len(violated_items)}")
    lines.append(f"- Soft TODO Items: {len(soft_items)}")
    signature_failures = [i for i in all_items if i.rejected_ops]
    if signature_failures:
        lines.append(f"- Items with ops that failed their signature: {len(signature_failures)}")
    lines.append("")

    if hard_items:
        lines.append("## Hard TODO Items")
        for item in hard_items:
            lines.append(f"- [{item.id}] P{item.priority} {item.title}")
        lines.append("")

    if violated_items:
        lines.append("## Invariant Violations")
        for item in violated_items:
            lines.append(f"- [{item.id}] P{item.priority} {item.title}")
        lines.append("")

    if soft_items:
        lines.append("## Soft TODO Items")
        for item in soft_items:
            lines.append(f"- [{item.id}] P{item.priority} {item.title}")
        lines.append("")

    if signature_failures:
        lines.extend(_signature_failure_section(signature_failures))

    lines.append("## Guidance")
    lines.append(
        "Hard TODO items: investigate deeply; assume the item is "
        "a symptom of a structural defect."
    )
    if violated_items:
        lines.append(
            "Invariant violations: these are blocking. Investigate the "
            "root cause and fix or escalate."
        )
    lines.append(
        "Soft TODO items: resolve the issue normally. As always, "
        "revise your beliefs when new information comes to light."
    )
    lines.append("")

    filepath.write_text("\n".join(lines))
    return str(filepath.resolve())


#: How many items with failed signatures the guidance names.
_SIGNATURE_FAILURES_SHOWN = 10


def _signature_failure_section(items: list[CompiledItem]) -> list[str]:
    """Items holding ops whose signature failed (ADR-0066 decision 8): a
    person's to look at, not the agent's to fix, so they are listed apart
    from the TODO items and block nothing. A repository adopting signing
    under ``warn`` has such ops on most items, so the list is cut short and
    names ``htrac validate``, which gives every op."""
    items = sorted(items, key=lambda i: (i.priority, i.id))
    lines = ["## Ops That Failed Their Signature (a person must look)"]
    for item in items[:_SIGNATURE_FAILURES_SHOWN]:
        reasons = sorted({r["reason"] for r in item.rejected_ops})
        lines.append(
            f"- [{item.id}] {len(item.rejected_ops)} op(s): {'; '.join(reasons)}"
        )
    if len(items) > _SIGNATURE_FAILURES_SHOWN:
        lines.append(f"- ... and {len(items) - _SIGNATURE_FAILURES_SHOWN} more")
    lines.append("`htrac validate` lists every op. Do not rewrite or delete ops to clear this.")
    lines.append("")
    return lines


def _extract_preface(message: str) -> str | None:
    """Return the tag text inside [[...]] at char 0, or None.

    Valid prefaces (single codepath, regardless of tag semantics):
      - Start at character 0 of the message (no leading text / whitespace)
      - Contain at least one character between the brackets
      - Contain no whitespace or additional brackets inside
      - Close with ``]]``

    Accepted: ``[[IMPORTANT]]``, ``[[do-right-fucking-now]]``, ``[[Mclovin]]``.
    Rejected: ``[[has space]]``, ``leading text [[X]]``, ``[[ space-before-close]]``,
    ``[[space-after-close ]]``, ``[[unclosed``, ``[single]``, ``[[]]``.

    WI-mofaz Phase 2: the gate downstream decides whether the tag implies
    precedence — this function only recognizes the *shape*.
    """
    m = _PREFACE_RE.match(message)
    if not m:
        return None
    return m.group(1)


def _call_openrouter(prompt: str, model: str = DEFAULT_PRECEDENCE_GATE_MODEL) -> str:
    """Minimal OpenRouter call for the precedence gate (WI-mofaz Phase 2).

    Returns the model's text response, or empty string on any failure
    (missing API key, network error, malformed JSON). Intentionally
    fail-soft: the caller treats an empty response as "do not elevate".
    Reached only when the config turns the gate on: see
    :func:`_build_reply_first_guidance`.
    """
    api_key = os.environ.get("OPENROUTER_API_KEY", "")
    if not api_key:
        return ""

    payload = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 16,
    }).encode()

    req = urllib.request.Request(  # noqa: S310 — https scheme only, constant URL
        _OPENROUTER_URL,
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310  # nosec B310
            data = json.loads(resp.read())
            return data.get("choices", [{}])[0].get("message", {}).get("content", "")
    except (urllib.error.URLError, json.JSONDecodeError, KeyError, IndexError, TimeoutError, OSError):
        return ""


def _precedence_gate(
    preface: str,
    item_id: str,
    item_title: str,
    other_ids: list[str],
    other_titles: list[str],
    *,
    api_caller: Callable[[str], str] | None = None,
) -> bool:
    """Ask the LLM whether ``[[preface]]`` implies precedence.

    The question is only meaningful when there are other unreads to take
    precedence *over* — with zero others, the function returns False
    without calling the LLM. Any non-YES response (including empty,
    exception, unrecognized) returns False. The default is to NOT
    elevate; elevation requires an explicit affirmative signal.

    ``api_caller`` lets tests inject a fake without monkeypatching urllib.
    """
    if not other_ids:
        return False

    prompt_lines = [
        f"A person has prefaced their message with the tag [[{preface}]].",
        f"The message is on tracker item {item_id}: \"{item_title}\".",
        "",
        f"There are {len(other_ids)} other unread message(s) from a person on these items:",
    ]
    for oid, otitle in zip(other_ids, other_titles, strict=True):
        prompt_lines.append(f"- {oid}: \"{otitle}\"")
    prompt_lines.extend([
        "",
        f"Does the tag [[{preface}]] imply that this particular message takes "
        "precedence over the other unreads (e.g. signaling urgency, priority, "
        "or a directive to answer first)?",
        "",
        "Answer with a single word: YES or NO.",
    ])
    prompt = "\n".join(prompt_lines)

    caller = api_caller if api_caller is not None else _call_openrouter
    try:
        response = caller(prompt)
    except Exception:
        return False

    if not response:
        return False
    return response.strip().upper().startswith("YES")


def _build_reply_first_guidance(
    *,
    timestamp: datetime.datetime,
    all_items: list[CompiledItem],
    items_with_unread_blocking: set[str],
    unread_non_blocking: list[CompiledItem],
    reader: Reader,
    gate_model: str | None = None,
) -> str:
    """Render the REPLY-FIRST CYCLE guidance document (WI-ripuz, WI-mofaz).

    ``reader`` is the account the hook runs as; the messages listed are the
    ones from persons unread to it (``read_state``).

    ``gate_model`` is the OpenRouter model of the precedence gate, or None
    when the config leaves the gate off: then no prefaced message is sent
    anywhere and nothing is escalated.

    Called from generate_guidance when any unread human messages exist.
    Deliberately omits the hard/violated/soft TODO listings and the
    normal "Guidance" paragraph — the whole point of this branch is to
    make reply debt the only visible assignment.

    Phase 2 (WI-mofaz): items whose first unread human message begins with
    a ``[[tag]]`` preface are run past an LLM precedence gate. When the
    gate returns YES and other unreads exist, the item is lifted into a
    top-of-document "## Escalated" section and removed from the regular
    blocking / non-blocking listings. When the gate declines to elevate
    (or the API key is unavailable, or the call fails), guidance falls
    back to the Phase 1 equal-priority listing.
    """
    ts = timestamp.strftime('%Y-%m-%dT%H:%M:%SZ')
    blocked = [i for i in all_items if i.id in items_with_unread_blocking]
    blocked.sort(key=lambda i: (i.priority, i.id))
    all_unread: list[CompiledItem] = blocked + list(unread_non_blocking)
    unread_total = len(all_unread)

    # Phase 2: preface detection + precedence gate. Every item in all_unread
    # was selected because the reader has unread messages there, so
    # reader.unread(item) is non-empty here.
    preface_tags: dict[str, str] = {}
    for item in all_unread:
        msgs = reader.unread(item)
        tag = _extract_preface(msgs[0].message)
        if tag is not None:
            preface_tags[item.id] = tag

    elevated: dict[str, str] = {}  # id -> tag (preserves preface_tags order)
    if gate_model is not None:
        model: str = gate_model

        def ask(prompt: str) -> str:
            return _call_openrouter(prompt, model)

        for item_id, tag in preface_tags.items():
            others = [i for i in all_unread if i.id != item_id]
            this = next(i for i in all_unread if i.id == item_id)
            if _precedence_gate(
                tag,
                item_id,
                this.title,
                [i.id for i in others],
                [i.title for i in others],
                api_caller=ask,
            ):
                elevated[item_id] = tag

    elevated_items = [i for i in all_unread if i.id in elevated]
    elevated_items.sort(key=lambda i: (i.priority, i.id))
    remaining_blocked = [i for i in blocked if i.id not in elevated]
    remaining_non_blocking = [i for i in unread_non_blocking if i.id not in elevated]

    lines: list[str] = []
    lines.append(f"# REPLY-FIRST CYCLE — {ts}")
    lines.append("")
    lines.append(
        f"**{unread_total} unread message(s) from a person across "
        f"{unread_total} item(s).**"
    )
    lines.append("")
    lines.append(
        "Take a breather from the \"forward-march vibe\" of autonomous "
        "mode. Do not start new code tasks, do not run bakeoffs, do "
        "not pick from tracker ready. Your only assignment is to clear "
        "reply debt. For each item:"
    )
    lines.append("")
    lines.append(
        "1. `htrac show <ID>` — load the full thread + description"
    )
    lines.append("2. Classify: approval, directive, or question")
    lines.append(
        "3. Questions: plan the investigation (Read/Grep, Explore subagent, "
        "WebSearch on allowlisted domains) BEFORE drafting"
    )
    lines.append(
        "4. `htrac discuss <ID>` — post the reply"
    )
    lines.append("")

    if elevated_items:
        lines.append("## Escalated (preface precedence gate → YES)")
        for item in elevated_items:
            msgs = reader.unread(item)
            tag = elevated[item.id]
            lines.append(
                f"- [{item.id}] P{item.priority} [[{tag}]] {item.title} "
                f"({len(msgs)} unread)"
            )
        lines.append("")
        lines.append(
            "Reply to the escalated item(s) above first — the person's "
            "preface tag was judged to carry precedence over the other "
            "unreads. Then continue with the listing below."
        )
        lines.append("")

    if remaining_blocked:
        lines.append("## Blocking items with unread messages")
        for item in remaining_blocked:
            msgs = reader.unread(item)
            lines.append(
                f"- [{item.id}] P{item.priority} {item.title} "
                f"({len(msgs)} unread)"
            )
        lines.append("")

    if remaining_non_blocking:
        lines.append("## Non-blocking items with unread messages")
        for item in remaining_non_blocking:
            msgs = reader.unread(item)
            lines.append(
                f"- [{item.id}] P{item.priority} {item.title} "
                f"({len(msgs)} unread)"
            )
        lines.append("")

    lines.append(
        "Reply to every item above before resuming TODO or bakeoff work. "
        "The TODO listing is intentionally suppressed in this cycle."
    )
    lines.append("")
    return "\n".join(lines)


def generate_guidance_safe(
    tracker_root: Path,
    *,
    guidance_dir: Path | None = None,
) -> str | None:
    """Fail-closed wrapper around generate_guidance.

    Returns None on error (caller should treat as "blocked").
    """
    try:
        return generate_guidance(tracker_root, guidance_dir=guidance_dir)
    except Exception:
        print(
            "hypergumbo-tracker: generate-guidance failed (fail-closed)",
            file=sys.stderr,
        )
        return None
