# SPDX-License-Identifier: MPL-2.0
"""The tracker a person's ``htrac`` uses outside any checkout.

WHY. On a two-account host the tracker's records live in the agent's checkout,
and the person should run their own copy of ``htrac``, one the agent cannot
edit, from their own home. Finding the tracker by walking up from the current
directory finds nothing there, so the person went into the checkout, activated
its virtualenv, and ran the agent's copy as themselves.

WHAT. ``default_root`` in the account's own settings file
(``signing.user_settings_path``, where ``signing.key`` is too) names an
``.agent/`` directory. ``cli.main`` uses it last: after ``--tracker-root`` and
after the walk up from the current directory, so inside any repository that
repository's tracker still wins. ``htrac setup`` offers to save it when a
person runs it in the checkout. It says where the DATA is, in the person's own
process; it does not change which config applies, which is looked up from the
tracker it names.

THE COPY'S AGE. A copy of one's own is pinned, so it falls behind the checkout
it reads. :func:`behind` compares the two version numbers where the checkout is
the one that develops the tracker. What it reads can be written by the agent,
and can only lead to a wrong notice, never to other code being run.
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Mapping

import yaml

from hypergumbo_tracker.signing import user_settings_path

#: The key in the account's settings file.
KEY = "default_root"

#: Where the checkout that develops the tracker states its version.
_PYPROJECT = Path("packages") / "hypergumbo-tracker" / "pyproject.toml"


class DefaultRootError(Exception):
    """The setting is there and cannot be used; the message says why."""


def _settings(path: Path) -> dict[str, object]:
    try:
        settings = yaml.safe_load(path.read_text()) if path.is_file() else {}
    except (yaml.YAMLError, OSError) as e:
        raise DefaultRootError(f"{path} cannot be read: {e}") from e
    return settings if isinstance(settings, dict) else {}


def saved(environ: Mapping[str, str] | None = None) -> Path | None:
    """The saved tracker, or None when none is saved."""
    path = user_settings_path(environ)
    value = _settings(path).get(KEY)
    if value is None:
        return None
    root = Path(value).expanduser() if isinstance(value, str) else None
    if root is None or not root.is_absolute():
        raise DefaultRootError(f"{path}: '{KEY}' must be the full path of an .agent directory")
    if not os.path.isdir(root):  # False, not an error, where it may not be read
        raise DefaultRootError(
            f"{path}: '{KEY}' names {root}, which is not there or may not be read by this account")
    return root


def save(root: Path, environ: Mapping[str, str] | None = None) -> Path:
    """Save ``root`` as the default, other settings kept; the settings file."""
    path = user_settings_path(environ)
    settings = {**_settings(path), KEY: str(root.resolve())}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(settings, sort_keys=False))
    return path


def _number(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version)[:3])


def behind(root: Path) -> str | None:
    """One line when this copy is older than the tracker of ``root``'s
    checkout; None when it is not, or the checkout has no tracker of its own."""
    from hypergumbo_tracker import __version__

    try:
        text = (root.resolve().parent / _PYPROJECT).read_text()
    except OSError:
        return None
    stated = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if stated is None or _number(__version__) >= _number(stated[1]):
        return None
    return (
        f"note: this htrac is {__version__} ({os.path.dirname(__file__)}) and the checkout's "
        f"tracker is {stated[1]}: upgrade your copy when you have reviewed the newer one.")
