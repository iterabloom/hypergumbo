# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo browser-bridge install`` and ``uninstall``: register the host with a browser.

``install --browser B`` writes three files, all through
:func:`hypergumbo_core.safety_zones.browser_host_write`, which refuses any
path outside the bridge's folder and the browsers' manifest folders:

1. the launcher (``hypergumbo-browser-bridge``) in the bridge's folder, a
   two-line script that runs this interpreter with ``browser-bridge serve``;
2. ``settings.json`` beside it, merged with what an earlier install wrote:
   this browser's extension id, the repositories given with ``--repo`` and
   the editor;
3. the host manifest in browser B's per-user folder, naming the launcher and
   the one extension allowed to start it.

It writes nothing system-wide and asks for nothing at a terminal; it prints
each file it wrote. ``--dry-run`` prints them without writing.

``uninstall --browser B`` removes B's manifest and B from the settings; when no
browser is left it removes the launcher and the settings too. The repositories
the bridge knew are forgotten with them; the repositories themselves are not
touched.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from . import config as cfg
from . import hosts

#: ``write(path, content, executable=...)``: ``safety_zones.browser_host_write``.
Writer = Callable[..., None]
#: ``unlink(path) -> bool``: ``safety_zones.browser_host_unlink``.
Unlinker = Callable[[Path], bool]


def paths(environ: Mapping[str, str], home: Path) -> "tuple[Path, Path]":
    """``(launcher, settings)`` in the bridge's folder."""
    folder = hosts.bridge_folder(environ, home)
    return folder / cfg.LAUNCHER_NAME, folder / cfg.SETTINGS_NAME


def install(browser: str, *, extension_id: Optional[str], repos: "list[Path]",
            editor: "Optional[dict[str, Any]]", environ: Mapping[str, str], home: Path,
            platform: Optional[str], python: str, write: Writer,
            dry_run: bool = False) -> "list[str]":
    """Register the host with ``browser``; the lines to print, one per file."""
    ident = hosts.check_extension_id(browser, extension_id)
    manifest = hosts.manifest_path(browser, home, platform)
    launcher, settings_path = paths(environ, home)
    settings = cfg.load(settings_path)
    settings["browsers"][browser] = ident
    for root in repos:
        resolved = root.resolve()
        if not resolved.is_dir():
            raise cfg.ConfigError(f"--repo {root}: not a directory")
        cfg.add_repo(settings, resolved)
    if editor is not None:
        settings["editor"] = editor
    import json

    files = [
        (launcher, hosts.launcher_text(python), True),
        (settings_path, cfg.dumps(settings), False),
        (manifest, json.dumps(hosts.manifest_for(browser, launcher, ident), indent=2) + "\n", False),
    ]
    lines = []
    for path, text, executable in files:
        if not dry_run:
            write(path, text, executable=executable)
        lines.append(f"{'would write' if dry_run else 'wrote'} {path}")
    for row in settings["repos"]:
        lines.append(f"repository {row['name']} ({row['root']}): key {row['key']}")
    if settings.get("editor"):
        lines.append(f"editor: {' '.join(settings['editor']['argv'])}")
    if not settings["repos"]:
        lines.append("no repository registered yet: add one with --repo PATH")
    return lines


def uninstall(browser: str, *, environ: Mapping[str, str], home: Path,
              platform: Optional[str], write: Writer, unlink: Unlinker) -> "list[str]":
    """Remove the host from ``browser``; the lines to print."""
    manifest = hosts.manifest_path(browser, home, platform)
    launcher, settings_path = paths(environ, home)
    lines = [f"removed {manifest}" if unlink(manifest) else f"no manifest at {manifest}"]
    settings = cfg.load(settings_path)
    settings["browsers"].pop(browser, None)
    if settings["browsers"]:
        write(settings_path, cfg.dumps(settings), executable=False)
        lines.append(f"kept the launcher for {', '.join(sorted(settings['browsers']))}")
        return lines
    for path in (launcher, settings_path):
        if unlink(path):
            lines.append(f"removed {path}")
    return lines


def status(environ: Mapping[str, str], home: Path, platform: Optional[str]) -> "list[str]":
    """What is installed, for ``browser-bridge status``."""
    launcher, settings_path = paths(environ, home)
    settings = cfg.load(settings_path)
    lines = [f"launcher: {launcher} ({'present' if launcher.is_file() else 'missing'})"]
    for browser in hosts.BROWSERS:
        ident = settings["browsers"].get(browser)
        try:
            manifest = hosts.manifest_path(browser, home, platform)
        except hosts.HostError as exc:
            return [*lines, str(exc)]
        there = "present" if manifest.is_file() else "missing"
        if ident:
            lines.append(f"{browser}: extension {ident}, manifest {manifest} ({there})")
    for row in settings["repos"]:
        lines.append(f"repository {row['name']} ({row['root']}): key {row['key']}")
    editor = settings.get("editor")
    lines.append(f"editor: {' '.join(editor['argv']) if editor else 'none'}")
    return lines


def default_python() -> str:
    """The interpreter the launcher runs: the one running this command."""
    return sys.executable
