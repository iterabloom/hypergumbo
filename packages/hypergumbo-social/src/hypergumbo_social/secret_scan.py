# SPDX-License-Identifier: AGPL-3.0-or-later
"""The secret scan every record passes before it is signed.

A signed record on an append-only relay can never be taken back, so a key or
token pasted into an overlay value or an evidence note would stay public for
good. Before signing, :func:`check` runs gitleaks, through hypergumbo-core's
own integration (:func:`hypergumbo_core.gitleaks.scan_content_cached`, the scan
``sketch`` uses), over every piece of text the user supplied: the whole
rewritten overlay and its ``applies_to``, or every free-text field of an
evidence record. On any finding it refuses, naming the rule and where the text
sits (the field and its line), and the user edits it out and runs the command
again. The matched text itself is not printed.

WHEN GITLEAKS IS MISSING (owner asked for a default, 2026-12-20; recorded in
ADR-0068). A scan that did not happen (gitleaks not installed, could not run,
or timed out) refuses too, and says to run ``hypergumbo install-gitleaks``.
The user can pass ``--without-secret-scan`` to publish unchecked; the command
line then says so in the preview. The default is to refuse because publishing
cannot be undone and installing gitleaks is one command; an opt-out keeps a
machine where gitleaks cannot run from being shut out entirely.

The pieces are scanned as one document, so gitleaks runs once per record; the
line numbers it reports are mapped back to the piece they fall in.

The PII warnings in ``evidence.privacy_warnings`` are a separate, softer check
on prose, and stay as they are.
"""

from __future__ import annotations

from typing import Callable, List, Optional, Sequence, Tuple

__all__ = ["Finding", "Scanner", "SecretScanError", "check", "gitleaks_scan"]

#: (rule id, description, line in the scanned document)
Finding = Tuple[str, str, int]
#: A scanner returns findings, or None when no scan happened.
Scanner = Callable[[str], Optional[List[Finding]]]

INSTALL_HINT = ("run `hypergumbo install-gitleaks`, or pass --without-secret-scan "
                "to publish without the check")


class SecretScanError(ValueError):
    """The text holds something shaped like a secret, or could not be checked."""


def gitleaks_scan(text: str) -> Optional[List[Finding]]:  # pragma: no cover - runs gitleaks
    """Scan ``text`` with gitleaks; None when gitleaks did not run."""
    from hypergumbo_core.gitleaks import scan_content_cached

    found = scan_content_cached(text, None)
    if found is None:
        return None
    return [(f.rule_id, f.description, f.line) for f in found]


def _locate(pieces: Sequence[Tuple[str, str]], line: int) -> str:
    start = 1
    for label, text in pieces:
        count = text.count("\n") + 1
        if line < start + count:
            return f"line {line - start + 1} of {label}"
        start += count
    return f"line {line}"


def check(pieces: Sequence[Tuple[str, str]], scan: Scanner = gitleaks_scan) -> None:
    """Raise :class:`SecretScanError` unless ``scan`` ran and found nothing.

    ``pieces`` are (label, text) pairs, e.g. ``("the overlay", text)``.
    """
    pieces = [(label, text.rstrip("\n")) for label, text in pieces if text]
    if not pieces:
        return
    findings = scan("\n".join(text for _label, text in pieces))
    if findings is None:
        raise SecretScanError(
            "gitleaks did not run, so the text was not checked for secrets "
            f"before signing; {INSTALL_HINT}")
    if findings:
        where = "; ".join(f"{rule} ({desc}) at {_locate(pieces, line)}"
                          for rule, desc, line in findings)
        raise SecretScanError(
            f"gitleaks found what looks like a secret: {where}. Nothing was "
            "signed or sent; edit it out and publish again")
