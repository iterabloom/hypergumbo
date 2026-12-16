# SPDX-License-Identifier: AGPL-3.0-or-later
"""Send to tracker: one tracker item per handler clause, discussion for each later report.

The extension's "Send to tracker" hands the bridge a report it showed the user
in full: a title, the Copy-for-my-AI text, and the clause it is about. The
bridge files it in the registered repository's tracker with the
``hypergumbo-tracker`` program installed beside this hypergumbo:

- The clause is keyed by its module, event and clause head
  (:func:`clause_tag`), not by its line, so a report still finds its item
  after the code above the clause moves. The key is a tracker tag
  (``ui_clause_<hash>``), next to the tag ``browser_report`` on every item
  the bridge adds.
- ``list --tag`` finds an existing item for that clause. If there is one, the
  report becomes a discussion entry on it; if not, ``add`` makes a
  ``work_item``. The text goes in on stdin or as one argument, never through
  a shell.
- Every run passes ``--no-auto-sync``, so the tracker pushes nothing and
  starts no pull request: the report stays in the local tracker until the
  user's own next tracker command syncs it.

The tracker program is found on the ``PATH`` entries outside the repository
(``tool_path.resolve_outside``), so a repository cannot supply its own.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

TAG = "browser_report"
KIND = "work_item"
MAX_TITLE = 160
MAX_BODY = 64 * 1024

#: ``run(argv, cwd=..., input=...)``: :func:`hypergumbo_core.safety_zones.tracker_launch`.
Runner = Callable[..., Any]


class TrackerError(RuntimeError):
    """The tracker could not file the report; the message says why, in words."""


def clause_tag(module: str, event: str, head: str) -> str:
    """The tag that names one clause: stable while its module, event and head stay."""
    digest = hashlib.sha256(f"{module}\0{event}\0{head}".encode("utf-8")).hexdigest()[:12]
    return f"ui_clause_{digest}"


def clean_title(title: object) -> str:
    """A one-line title: control characters out, spaces collapsed, cut to a length."""
    text = re.sub("[\x00-\x1f\x7f\u2028\u2029\u202a-\u202e\u2066-\u2069]", " ", str(title or ""))
    text = " ".join(text.split())
    if not text:
        raise TrackerError("the report has no title")
    return text[:MAX_TITLE]


def clean_body(body: object) -> str:
    """The report's text, checked for size; newlines kept."""
    text = str(body or "")
    if not text.strip():
        raise TrackerError("the report has no text")
    if len(text) > MAX_BODY:
        raise TrackerError(f"the report is longer than {MAX_BODY} characters")
    return text


def _call(run: Runner, argv: "list[str]", root: Path, stdin: Optional[str] = None) -> str:
    proc = run(argv, cwd=root, input=stdin)
    if proc.returncode != 0:
        why = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise TrackerError(why[-1] if why else f"the tracker exited {proc.returncode}")
    return str(proc.stdout)


def report(run: Runner, tracker: str, root: Path, tag: str, title: str,
           body: str) -> "dict[str, Any]":
    """File one report; ``{"action": "added" | "discussed", "item": id}``."""
    base = [tracker, "--json", "--no-auto-sync"]
    found = _call(run, [*base, "list", "--tag", tag], root)
    try:
        items = json.loads(found)
    except json.JSONDecodeError as exc:
        raise TrackerError(f"the tracker's list was not JSON: {exc}") from exc
    if isinstance(items, list) and items and isinstance(items[0], Mapping) and items[0].get("id"):
        item = str(items[0]["id"])
        _call(run, [*base, "discuss", "--", item, f"{title}\n\n{body}"], root)
        return {"action": "discussed", "item": item}
    added = _call(run, [*base, "add", "--kind", KIND, f"--title={title}",
                        "--tag", TAG, "--tag", tag, "--description-stdin"], root, body)
    try:
        item = str(json.loads(added)["id"])
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise TrackerError(f"the tracker did not say which item it added: {exc}") from exc
    return {"action": "added", "item": item}
