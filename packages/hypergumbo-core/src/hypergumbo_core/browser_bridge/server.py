# SPDX-License-Identifier: AGPL-3.0-or-later
"""The running bridge: answer the extension's requests, one frame at a time.

A browser starts the host when the extension connects and stops it when the
connection closes. :func:`serve` checks who started it, then reads requests
until the stream ends. Each request is a JSON object with an ``id`` the
replies echo and a ``type``:

- ``hello``: the bridge's version, the registered repositories (key and
  name, never the path), and whether "Open in editor" and "Send to tracker"
  are available.
- ``state`` (``repo``, optional ``map_commit``): the repository's HEAD, and
  whether the map was built from it. The extension shows the drift.
- ``refresh`` (``repo``): rebuilds the map the way ``hypergumbo ui-map``
  does and sends it back in chunks of JSON text, each well under the 1 MB a
  browser accepts from a host, then a final ``done``.
- ``open`` (``repo``, ``file``, ``line``): opens the file at the line in the
  editor named at install. ``file`` must be a relative path to a regular
  file inside that repository (symlinks resolved), ``line`` a positive
  integer.
- ``track`` (``repo``, ``module``, ``event``, ``head``, ``title``, ``body``):
  files the report in the repository's tracker, one item per clause
  (:mod:`.tracker`).

Every reply has ``ok``; a refusal says why in ``error``, in words the
extension can show. The bridge never turns a string from a message into a
path outside a registered repository, a shell word or a program name, and it
treats a message it cannot parse as the end of the conversation: an
extension that sends garbage is not one to keep talking to.

The effects are injected (:class:`Effects`), so the tests exercise every
branch without a browser, an editor or a tracker. :func:`default_effects`
wires the real ones through the ``safety_zones`` wrappers.
"""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Callable, Iterator, Mapping, Optional

from . import config as cfg
from . import hosts, tracker, wire

#: Characters of map JSON per chunk. The text is ASCII-only, so re-escaping
#: it inside the reply at most doubles it: far under :data:`wire.MAX_OUT`.
CHUNK = 400_000
MAX_LINE = 10_000_000
PROTOCOL = 1


@dataclass
class Effects:
    """What the bridge does outside itself, one callable each."""

    build_map: Callable[[Path], "dict[str, Any]"]
    git_head: Callable[[Path], Optional[str]]
    launch_editor: Callable[["list[str]"], None]
    run_tracker: tracker.Runner
    find_tracker: Callable[[Path], Optional[str]]


class Refusal(Exception):
    """A request the bridge will not carry out; the text goes back to the extension."""


def _version() -> str:
    from .. import __version__

    return str(__version__)


class Bridge:
    """Answers requests against the settings ``install`` wrote."""

    def __init__(self, settings: "dict[str, Any]", effects: Effects) -> None:
        self.settings = settings
        self.effects = effects

    def _repo(self, request: Mapping[str, Any]) -> "dict[str, str]":
        row = cfg.find_repo(self.settings, request.get("repo"))
        if row is None:
            raise Refusal("that repository is not registered with the bridge "
                          "(hypergumbo browser-bridge install --repo PATH)")
        return row

    def handle(self, request: Mapping[str, Any]) -> "Iterator[dict[str, Any]]":
        """The replies to one request, in order."""
        rid = request.get("id")
        kind = request.get("type")
        handler = {
            "hello": self._hello, "state": self._state, "refresh": self._refresh,
            "open": self._open, "track": self._track,
        }.get(kind if isinstance(kind, str) else "")
        try:
            if handler is None:
                raise Refusal(f"unknown request type {kind!r}")
            for reply in handler(request):
                yield {"id": rid, **reply}
        except Refusal as exc:
            yield {"id": rid, "ok": False, "error": str(exc)}
        except tracker.TrackerError as exc:
            yield {"id": rid, "ok": False, "error": f"the tracker refused: {exc}"}
        except Exception as exc:  # the extension gets a sentence, the log gets the rest
            print(f"[browser-bridge] {kind}: {exc!r}", file=sys.stderr)
            yield {"id": rid, "ok": False, "error": f"the bridge failed: {type(exc).__name__}: {exc}"}

    def _hello(self, _request: Mapping[str, Any]) -> "Iterator[dict[str, Any]]":
        repos = [{"key": r["key"], "name": r["name"]} for r in self.settings["repos"]]
        yield {"ok": True, "protocol": PROTOCOL, "version": _version(), "repos": repos,
               "editor": (self.settings.get("editor") or {}).get("name"),
               "tracker": any(self.effects.find_tracker(Path(r["root"])) is not None
                              for r in self.settings["repos"])}

    def _state(self, request: Mapping[str, Any]) -> "Iterator[dict[str, Any]]":
        row = self._repo(request)
        head = self.effects.git_head(Path(row["root"]))
        built_from = request.get("map_commit")
        yield {"ok": True, "repo": row["key"], "commit": head,
               "matches": (head == built_from) if isinstance(built_from, str) and head else None}

    def _refresh(self, request: Mapping[str, Any]) -> "Iterator[dict[str, Any]]":
        row = self._repo(request)
        text = json.dumps(self.effects.build_map(Path(row["root"])), ensure_ascii=True,
                          separators=(",", ":"))
        count = max(1, -(-len(text) // CHUNK))
        for index in range(count):
            yield {"ok": True, "type": "map-chunk", "index": index, "count": count,
                   "data": text[index * CHUNK:(index + 1) * CHUNK]}
        yield {"ok": True, "done": True, "repo": row["key"], "bytes": len(text)}

    def _open(self, request: Mapping[str, Any]) -> "Iterator[dict[str, Any]]":
        row = self._repo(request)
        editor = self.settings.get("editor")
        if not editor:
            raise Refusal("no editor was named at install (--editor or --editor-command)")
        target = repo_file(Path(row["root"]), request.get("file"))
        line = request.get("line")
        if isinstance(line, bool) or not isinstance(line, int) or not 1 <= line <= MAX_LINE:
            raise Refusal("the line must be a positive whole number")
        self.effects.launch_editor(cfg.editor_argv(editor, target, line))
        yield {"ok": True, "opened": f"{target.relative_to(Path(row['root']).resolve())}:{line}"}

    def _track(self, request: Mapping[str, Any]) -> "Iterator[dict[str, Any]]":
        row = self._repo(request)
        root = Path(row["root"])
        program = self.effects.find_tracker(root)
        if program is None:
            raise Refusal("hypergumbo-tracker is not installed beside this hypergumbo")
        parts = [request.get(k) for k in ("module", "event", "head")]
        if not all(isinstance(p, str) and p for p in parts):
            raise Refusal("the report does not say which clause it is about")
        tag = tracker.clause_tag(*[str(p) for p in parts])
        title = tracker.clean_title(request.get("title"))
        body = tracker.clean_body(request.get("body"))
        result = tracker.report(self.effects.run_tracker, program, root, tag, title, body)
        yield {"ok": True, "tag": tag, **result}


def repo_file(root: Path, name: object) -> Path:
    """``name`` as a regular file inside ``root``, or :class:`Refusal`."""
    if not isinstance(name, str) or not name or "\0" in name or os.path.isabs(name):
        raise Refusal("the file must be a path relative to the repository")
    base = root.resolve()
    target = (base / name).resolve()
    if not target.is_relative_to(base):
        raise Refusal("the file is outside the repository")
    if not target.is_file():
        raise Refusal("there is no such file in the repository")
    return target


def check_caller(argv: "list[str]", settings: Mapping[str, Any]) -> Optional[str]:
    """Why the host must not answer this caller, or None when it is the installed extension."""
    family, ident = hosts.caller(argv)
    if family is None:
        return "started without a browser's caller arguments"
    installed = settings.get("browsers") or {}
    allowed = {v for k, v in installed.items()
               if hosts.is_firefox(k) == (family == "firefox")}
    if ident not in allowed:
        return f"caller {ident!r} is not the extension the bridge was installed for"
    return None


def serve(argv: "list[str]", settings: "dict[str, Any]", effects: Effects,
          inp: IO[bytes], out: IO[bytes]) -> int:
    """Answer requests until the browser closes the stream. 0 when it did; 1 on refusal."""
    why = check_caller(argv, settings)
    if why is not None:
        print(f"[browser-bridge] refused: {why}", file=sys.stderr)
        return 1
    bridge = Bridge(settings, effects)
    while True:
        try:
            request = wire.read_message(inp)
        except wire.WireError as exc:
            print(f"[browser-bridge] closing: {exc}", file=sys.stderr)
            return 1
        if request is None:
            return 0
        for reply in bridge.handle(request):
            try:
                wire.write_message(out, reply)
            except wire.WireError as exc:  # pragma: no cover - every reply is sized below MAX_OUT
                wire.write_message(out, {"id": reply.get("id"), "ok": False, "error": str(exc)})


def tracker_program(root: Path, environ: Mapping[str, str], beside: Path) -> Optional[str]:
    """The ``hypergumbo-tracker`` to run for ``root``, or None.

    First the one installed beside the interpreter running this bridge (a
    browser starts the host with a minimal ``PATH``, and that copy is as
    trusted as the bridge itself), else the first on the ``PATH`` entries
    outside the repository.
    """
    from ..tool_path import resolve_outside

    candidate = beside / "hypergumbo-tracker"
    if candidate.is_file() and os.access(candidate, os.X_OK):
        return str(candidate)
    found, _why = resolve_outside("hypergumbo-tracker", root, environ)
    return found


def default_effects(environ: Mapping[str, str]) -> Effects:
    """The real effects, each through its ``safety_zones`` wrapper."""
    from ..safety_zones import editor_launch, tracker_launch
    from ..tool_path import outside_environment

    def build_map(root: Path) -> "dict[str, Any]":
        from ..cli import _get_or_run_analysis, _load_command_substrate
        from ..ui_map import build_ui_map

        input_path, _cached, _generated = _get_or_run_analysis(
            root, explicit_input=None, show_progress=False, minimal=True)
        return build_ui_map(root, _load_command_substrate(input_path))

    def git_head(root: Path) -> Optional[str]:
        from ..ui_map.build import source_state

        return source_state(root, {})[0]

    def find_tracker(root: Path) -> Optional[str]:
        return tracker_program(root, environ, Path(sys.executable).parent)

    def run_tracker(argv: "list[str]", *, cwd: Path, input: Optional[str] = None) -> Any:
        return tracker_launch(argv, cwd=cwd, input=input,
                              env=outside_environment(cwd, environ))

    return Effects(build_map=build_map, git_head=git_head, launch_editor=editor_launch,
                   run_tracker=run_tracker, find_tracker=find_tracker)
