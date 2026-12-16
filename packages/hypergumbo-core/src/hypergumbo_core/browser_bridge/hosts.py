# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where each browser looks for a native-messaging host, and what the host manifest says.

A browser starts a native-messaging host only when a manifest named
``<host>.json`` in its per-user folder lists the extension asking. The folder
differs per browser and platform, and so does the field naming who may
connect: Chrome-family browsers take ``allowed_origins`` with
``chrome-extension://<id>/`` URLs, Firefox takes ``allowed_extensions`` with
add-on ids. Neither allows a wildcard.

Chromium and Chrome for Testing read their own folders, not Google Chrome's,
which is why ``--browser`` names each of them. Windows registers hosts in the
registry, which this module does not write, so the bridge supports Linux and
macOS.

``caller`` reads who started the host from its arguments, in either
browser's form: Chrome passes the caller's origin (``chrome-extension://<id>/``)
first; Firefox passes the manifest's path, then the add-on id. The browser
already enforces the manifest; this second check costs a few lines and keeps
a host that was started some other way from answering.
"""
from __future__ import annotations

import os
import re
import shlex
import sys
from pathlib import Path
from typing import Any, Mapping, Optional

#: The host's name: lowercase letters, digits, dots and underscores only.
HOST_NAME = "io.hypergumbo.bridge"

#: The Firefox add-on id the extension's build sets (``scripts/build.mjs``).
FIREFOX_EXTENSION_ID = "backend-devtools@hypergumbo"

#: A Chrome extension id: 32 letters from a to p.
CHROME_ID = re.compile(r"[a-p]{32}")

#: The browsers ``install`` knows, in the order help text lists them.
BROWSERS = ("chrome", "chromium", "chrome-for-testing", "firefox")

#: Per-user manifest folders, relative to the home directory.
_FOLDERS: "dict[str, dict[str, str]]" = {
    "linux": {
        "chrome": ".config/google-chrome/NativeMessagingHosts",
        "chromium": ".config/chromium/NativeMessagingHosts",
        "chrome-for-testing": ".config/google-chrome-for-testing/NativeMessagingHosts",
        "firefox": ".mozilla/native-messaging-hosts",
    },
    "darwin": {
        "chrome": "Library/Application Support/Google/Chrome/NativeMessagingHosts",
        "chromium": "Library/Application Support/Chromium/NativeMessagingHosts",
        "chrome-for-testing": "Library/Application Support/Google/Chrome for Testing/NativeMessagingHosts",
        "firefox": "Library/Application Support/Mozilla/NativeMessagingHosts",
    },
}


class HostError(ValueError):
    """A browser, platform or extension id the bridge cannot install for."""


def is_firefox(browser: str) -> bool:
    """Whether ``browser`` names Firefox (else a Chrome-family browser)."""
    return browser == "firefox"


def platform_key(platform: Optional[str] = None) -> Optional[str]:
    """``"linux"`` or ``"darwin"`` for this (or the given) platform; None elsewhere."""
    name = platform if platform is not None else sys.platform
    if name.startswith("linux"):
        return "linux"
    if name == "darwin":
        return "darwin"
    return None


def host_folder(browser: str, home: Path, platform: Optional[str] = None) -> Path:
    """The folder where ``browser`` reads host manifests for this user."""
    key = platform_key(platform)
    if key is None:
        raise HostError(
            f"the bridge installs on Linux and macOS only (this is {platform or sys.platform}); "
            "Windows registers native-messaging hosts in the registry")
    if browser not in _FOLDERS[key]:
        raise HostError(f"unknown browser {browser!r}: use one of {', '.join(BROWSERS)}")
    return home / _FOLDERS[key][browser]


def manifest_path(browser: str, home: Path, platform: Optional[str] = None) -> Path:
    """Where ``install`` writes the host manifest for ``browser``."""
    return host_folder(browser, home, platform) / f"{HOST_NAME}.json"


def bridge_folder(environ: Mapping[str, str], home: Path) -> Path:
    """The bridge's own folder: launcher and settings (``$XDG_DATA_HOME/hypergumbo/browser-bridge``)."""
    xdg = environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg and os.path.isabs(xdg) else home / ".local" / "share"
    return base / "hypergumbo" / "browser-bridge"


def zone_roots(environ: Mapping[str, str], home: Path, platform: Optional[str]) -> "list[Path]":
    """Every folder ``install`` may write in: the ``browser_host`` safety zone."""
    roots = [bridge_folder(environ, home)]
    key = platform_key(platform)
    if key is not None:
        roots.extend(home / rel for rel in _FOLDERS[key].values())
    return roots


def check_extension_id(browser: str, extension_id: Optional[str]) -> str:
    """The id the manifest will list for ``browser``, checked for its form.

    Firefox defaults to the add-on id the build sets. A Chrome-family browser
    has no default: an unpacked extension's id is shown on its extensions page
    and must be given.
    """
    if is_firefox(browser):
        ident = extension_id or FIREFOX_EXTENSION_ID
        if not re.fullmatch(r"[A-Za-z0-9._@{}-]{1,80}", ident):
            raise HostError(f"{ident!r} is not a Firefox add-on id")
        return ident
    if not extension_id:
        raise HostError(
            f"{browser} needs --extension-id: the id its extensions page shows for "
            "\"hypergumbo: Back end\" (32 letters a to p)")
    if not CHROME_ID.fullmatch(extension_id):
        raise HostError(f"{extension_id!r} is not a Chrome extension id (32 letters a to p)")
    return extension_id


def manifest_for(browser: str, launcher: Path, extension_id: str) -> "dict[str, Any]":
    """The host manifest ``browser`` reads: who may start ``launcher``."""
    manifest: "dict[str, Any]" = {
        "name": HOST_NAME,
        "description": "hypergumbo browser bridge for the hypergumbo DevTools extension",
        "path": str(launcher),
        "type": "stdio",
    }
    if is_firefox(browser):
        manifest["allowed_extensions"] = [extension_id]
    else:
        manifest["allowed_origins"] = [f"chrome-extension://{extension_id}/"]
    return manifest


def launcher_text(python: str) -> str:
    """The launcher a manifest names: this interpreter running ``browser-bridge serve``.

    A manifest's ``path`` takes no arguments, so a two-line script carries
    them. The interpreter is the absolute path this hypergumbo runs under,
    because a browser starts the host with its own, often minimal, ``PATH``.
    The browser's own arguments (the caller) follow ``--``.
    """
    return ("#!/bin/sh\n"
            "# Written by `hypergumbo browser-bridge install`; started by the browser.\n"
            f"exec {shlex.quote(python)} -m hypergumbo_core browser-bridge serve -- \"$@\"\n")


def caller(argv: "list[str]") -> "tuple[Optional[str], Optional[str]]":
    """``(browser family, extension id)`` read from the host's arguments.

    Chrome: ``chrome-extension://<id>/`` (Windows adds a window handle after
    it). Firefox: the manifest's path, then the add-on id. ``(None, None)``
    when neither form is there.
    """
    if argv:
        first = argv[0]
        if first.startswith("chrome-extension://"):
            ident = first[len("chrome-extension://"):].rstrip("/")
            return "chrome", ident
        if len(argv) >= 2 and argv[0].endswith(".json"):
            return "firefox", argv[1]
    return None, None
