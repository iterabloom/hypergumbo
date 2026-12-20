# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pulling: read envelopes from mirrors, keep followed authors, install them.

THE INSTALL RULE (the security property this package exists to keep). Every
file :func:`install` writes is passed through
:func:`~hypergumbo_social.families.stamp_community` first, so it declares
``provenance: community`` whatever the publisher wrote. A payload claiming
``builtin`` and a payload with no provenance line are both REWRITTEN to
community rather than refused: refusing would throw away a useful overlay
because of one line the reader is about to overwrite anyway, and rewriting
leaves no path by which a network peer vouches on the reader's behalf. The
stamped text is then checked with the family's loader again, so what lands on
disk is exactly what the loader will accept.

WHERE FILES LAND (owner ruling, 2026-12-05). Straight into the existing
``$XDG_CONFIG_HOME/hypergumbo/<family>.d/`` directory, named
``00-social--<author8>--<sha8>.yaml``. The loaders list a channel with
``sorted(glob("*.yaml"))``, lowest precedence first, so ``00-`` sorts pulled
files before the user's own and the user's rows win a clash. No core change is
needed, and the results cache picks the files up through
``analysis_channel_token`` like any other channel file.

WHAT IS READ. :func:`collect` walks ``feeds/<author>/<sha>.json`` under a mirror
directory. A file whose envelope does not verify, or does not sit at the path
its own author and hash name, is rejected and counted; symlinks and oversized
files are skipped unread. Envelopes from several mirrors merge by
``(author, payload_sha256)``, so an overlay that reached several relays installs
once (:func:`merge`).

UNFOLLOW. A pull removes the installed files of authors who are no longer
followed (matched by the ``00-social--<author8>--`` prefix), so unfollowing and
pulling withdraws that author's rows. Files of followed authors are kept even
when a mirror no longer carries them: a mirror going quiet is not a retraction.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Set, Tuple

import yaml

from .envelope import Envelope, EnvelopeError, mirror_path, parse
from .families import OverlayError, accepted_families, stamp_community, validate_overlay
from .publish import MAX_ENVELOPE_BYTES

__all__ = [
    "PREFIX",
    "PullReport",
    "collect",
    "install",
    "installed_name",
    "merge",
]

PREFIX = "00-social--"

Key = Tuple[str, str]


@dataclass
class PullReport:
    installed: List[Path] = field(default_factory=list)
    unchanged: int = 0
    not_followed: int = 0
    rejected: List[str] = field(default_factory=list)
    removed: List[Path] = field(default_factory=list)


def installed_name(envelope: Envelope) -> str:
    """``00-social--<author8>--<sha8>.yaml``."""
    return f"{PREFIX}{envelope['author'][:8]}--{envelope['payload_sha256'][:8]}.yaml"


def collect(root: Path, report: PullReport) -> Dict[Key, Envelope]:
    """Every valid envelope under ``root/feeds``, keyed by (author, sha)."""
    found: Dict[Key, Envelope] = {}
    feeds = root / "feeds"
    if not feeds.is_dir():
        return found
    for path in sorted(feeds.glob("*/*.json")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink() or not path.is_file():
            report.rejected.append(f"{rel}: not a regular file")
            continue
        if path.stat().st_size > MAX_ENVELOPE_BYTES:
            report.rejected.append(f"{rel}: larger than {MAX_ENVELOPE_BYTES} bytes")
            continue
        try:
            envelope = parse(path.read_bytes())
        except EnvelopeError as exc:
            report.rejected.append(f"{rel}: {exc}")
            continue
        if mirror_path(envelope) != rel:
            report.rejected.append(f"{rel}: stored at the wrong path for its content")
            continue
        found[(envelope["author"], envelope["payload_sha256"])] = envelope
    return found


def merge(sources: Iterable[Mapping[Key, Envelope]]) -> Dict[Key, Envelope]:
    """Union of several mirrors' envelopes; identical overlays collapse to one."""
    merged: Dict[Key, Envelope] = {}
    for source in sources:
        for key, envelope in source.items():
            merged.setdefault(key, envelope)
    return merged


def _channel(family: str) -> Optional[str]:
    from hypergumbo_core.yaml_catalogs import YAML_CATALOGS

    return next((s.user_channel for s in YAML_CATALOGS if s.directory == family), None)


def install(
    envelopes: Mapping[Key, Envelope], followed: Set[str], home: Path,
    report: PullReport,
) -> PullReport:
    """Install followed authors' overlays into ``home``'s channels as community files."""
    families = set(accepted_families())
    for (author, _sha), envelope in sorted(envelopes.items()):
        if author not in followed:
            report.not_followed += 1
            continue
        family = envelope["family"]
        label = f"{author[:8]}/{envelope['payload_sha256'][:8]} ({family})"
        if family not in families:
            report.rejected.append(f"{label}: family cannot be shared")
            continue
        try:
            text = stamp_community(envelope["payload"])
            validate_overlay(family, text)
        except OverlayError as exc:
            report.rejected.append(f"{label}: {exc}")
            continue
        directory = home / str(_channel(family))
        target = directory / installed_name(envelope)
        if target.is_file():
            current = target.read_text(encoding="utf-8")
            # Unchanged, or the user deleted its provenance line to vouch for
            # it (the README's instruction): either way it stays as it is. A
            # file that still says community is ours to refresh.
            if current == text or not _still_community(current):
                report.unchanged += 1
                continue
        directory.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        report.installed.append(target)
    _remove_unfollowed(followed, home, report)
    return report


def _still_community(text: str) -> bool:
    """Whether an installed file still declares ``provenance: community``."""
    from hypergumbo_core.yaml_catalogs import declares_community

    try:
        return declares_community(yaml.safe_load(text))
    except yaml.YAMLError:
        return True


def _remove_unfollowed(followed: Set[str], home: Path, report: PullReport) -> None:
    keep = {key[:8] for key in followed}
    for family in accepted_families():
        directory = home / str(_channel(family))
        for path in sorted(directory.glob(f"{PREFIX}*.yaml")):
            author8 = path.name[len(PREFIX):].split("--", 1)[0]
            if author8 not in keep:
                path.unlink()
                report.removed.append(path)
