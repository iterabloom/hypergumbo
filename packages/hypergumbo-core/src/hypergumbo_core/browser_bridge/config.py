# SPDX-License-Identifier: AGPL-3.0-or-later
"""The bridge's settings: which extensions, which repositories, which editor.

``install`` writes them to ``settings.json`` in the bridge's folder and the
running host reads them at start. They are the whole of what the host may act
on, so each is decided by the user at a terminal, never by a message:

- ``browsers``: the extension id each browser's manifest lists, used again
  for the host's own caller check.
- ``repos``: the repositories the host may read, rebuild a map for, open a
  file of, or file a report in. Each gets a ``key`` (a hash of its resolved
  path), and the extension names a repository only by that key. A path in a
  message is never used.
- ``editor``: the argument list "Open in editor" runs, with ``{file}`` and
  ``{line}`` filled in word by word (no shell), its program resolved to an
  absolute path outside any repository at install.

``EDITORS`` lists how the editors people use take a file and a line. An
editor not in it can still be given as a full template with
``--editor-command``.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Optional

SCHEMA = "hypergumbo.browser_bridge/1"
SETTINGS_NAME = "settings.json"
LAUNCHER_NAME = "hypergumbo-browser-bridge"

#: How each editor opens a file at a line: the words after the program.
EDITORS: "dict[str, list[str]]" = {
    "code": ["--goto", "{file}:{line}"],
    "codium": ["--goto", "{file}:{line}"],
    "cursor": ["--goto", "{file}:{line}"],
    "windsurf": ["--goto", "{file}:{line}"],
    "zed": ["{file}:{line}"],
    "subl": ["{file}:{line}"],
    "idea": ["--line", "{line}", "{file}"],
    "pycharm": ["--line", "{line}", "{file}"],
    "webstorm": ["--line", "{line}", "{file}"],
    "rubymine": ["--line", "{line}", "{file}"],
    "gvim": ["+{line}", "{file}"],
    "mvim": ["+{line}", "{file}"],
    "emacsclient": ["-n", "+{line}", "{file}"],
    "kate": ["--line", "{line}", "{file}"],
}


class ConfigError(ValueError):
    """Settings that cannot be read, or a choice ``install`` refuses."""


def empty() -> "dict[str, Any]":
    """Settings with nothing installed."""
    return {"schema": SCHEMA, "browsers": {}, "repos": [], "editor": None}


def repo_key(root: Path) -> str:
    """The key the extension uses for ``root``: 12 hex digits of its path's hash."""
    return hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:12]


def repo_entry(root: Path) -> "dict[str, str]":
    """The settings row for a repository at ``root`` (already resolved)."""
    return {"key": repo_key(root), "name": root.name, "root": str(root)}


def load(path: Path) -> "dict[str, Any]":
    """The settings at ``path``; empty ones when there is no file yet."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return empty()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path} is not JSON: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ConfigError(f"{path} is not bridge settings ({SCHEMA})")
    merged = empty()
    merged.update({k: data[k] for k in ("browsers", "repos", "editor") if k in data})
    return merged


def dumps(settings: "dict[str, Any]") -> str:
    """The settings as the file holds them."""
    return json.dumps(settings, indent=2, sort_keys=True) + "\n"


def add_repo(settings: "dict[str, Any]", root: Path) -> "dict[str, str]":
    """Register ``root`` (resolved); returns its row, the existing one if already there."""
    entry = repo_entry(root)
    for row in settings["repos"]:
        if row["key"] == entry["key"]:
            return dict(row)
    settings["repos"].append(entry)
    return entry


def find_repo(settings: "dict[str, Any]", key: object) -> "Optional[dict[str, str]]":
    """The registered repository whose key is ``key``; None for anything else."""
    if not isinstance(key, str):
        return None
    for row in settings["repos"]:
        if row["key"] == key:
            return dict(row)
    return None


def editor_template(name: Optional[str], command: Optional[str],
                    program: Optional[str]) -> "Optional[dict[str, Any]]":
    """The ``editor`` setting from ``--editor`` or ``--editor-command``.

    ``program`` is the absolute path the caller resolved the first word to.
    ``--editor-command`` is split like a shell would split it, but is never
    run through one, and must name ``{file}``.
    """
    if name is None and command is None:
        return None
    if command is not None:
        import shlex

        words = shlex.split(command)
        if not words or not any("{file}" in w for w in words[1:]):
            raise ConfigError("--editor-command needs a program and a word with {file}")
        label = Path(words[0]).name
        rest = words[1:]
    else:
        assert name is not None
        if name not in EDITORS:
            raise ConfigError(
                f"unknown editor {name!r}: use one of {', '.join(sorted(EDITORS))}, "
                "or --editor-command \"PROGRAM ARGS {file} {line}\"")
        label = name
        rest = EDITORS[name]
    if program is None:
        raise ConfigError(f"{label} was not found on PATH outside a repository")
    return {"name": label, "argv": [program, *rest]}


def editor_argv(editor: "dict[str, Any]", file: Path, line: int) -> "list[str]":
    """The editor's argument list for ``file`` at ``line``: placeholders filled word by word."""
    import re

    values = {"file": str(file), "line": str(line)}
    out = [editor["argv"][0]]
    for word in editor["argv"][1:]:
        # One pass, so a path that itself contains "{line}" stays as it is.
        out.append(re.sub(r"\{(file|line)\}", lambda m: values[m.group(1)], word))
    return out
