# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for the DevTools extension's bridge (:mod:`hypergumbo_core.browser_bridge`).

The host is exercised in process: requests are framed into a ``BytesIO``,
:func:`server.serve` answers into another, and the effects (editor, tracker,
map build) are fakes that record what they were asked, so every refusal can
be checked without a browser. The real effects are checked once each on
harmless programs (``true``, ``echo``) and on a temporary git repository and
tracker. ``install`` writes into a temporary home and data folder through the
real ``browser_host`` wrapper, whose zone check is tested on its own.
"""
from __future__ import annotations

import argparse
import io
import itertools
import json
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.browser_bridge import config as cfg
from hypergumbo_core.browser_bridge import hosts, install, server, tracker, wire
from hypergumbo_core.safety_zones import (
    SafetyZoneViolation,
    browser_host_unlink,
    browser_host_write,
    editor_launch,
    tracker_launch,
)

CHROME_ID = "abcdefghijklmnopabcdefghijklmnop"


def frames(*messages: Any) -> io.BytesIO:
    body = b""
    for m in messages:
        raw = m if isinstance(m, bytes) else json.dumps(m).encode()
        body += struct.pack("=I", len(raw)) + raw
    return io.BytesIO(body)


def replies(out: io.BytesIO) -> "list[dict[str, Any]]":
    data = out.getvalue()
    found = []
    i = 0
    while i < len(data):
        (n,) = struct.unpack("=I", data[i:i + 4])
        found.append(json.loads(data[i + 4:i + 4 + n]))
        i += 4 + n
    return found


class Proc:
    def __init__(self, stdout: str = "", returncode: int = 0, stderr: str = "") -> None:
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


class FakeTracker:
    """Answers list / add / discuss like hypergumbo-tracker's JSON mode."""

    def __init__(self) -> None:
        self.items: "dict[str, list[str]]" = {}
        self.calls: "list[list[str]]" = []

    def __call__(self, argv: "list[str]", *, cwd: Path, input: Any = None) -> Proc:
        self.calls.append(argv)
        sub = argv[3]
        if sub == "list":
            tag = argv[-1]
            return Proc(json.dumps([{"id": i} for i, tags in self.items.items() if tag in tags]))
        if sub == "add":
            ident = f"WI-{len(self.items)}"
            self.items[ident] = [a for p, a in itertools.pairwise(argv) if p == "--tag"]
            return Proc(json.dumps({"id": ident}))
        return Proc('{"ok": true}')


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "app"
    (root / "lib").mkdir(parents=True)
    (root / "lib" / "a.ex").write_text("defmodule A do\nend\n")
    return root


def settings_for(repo: Path, **extra: Any) -> "dict[str, Any]":
    s = cfg.empty()
    s["browsers"] = {"firefox": hosts.FIREFOX_EXTENSION_ID, "chrome": CHROME_ID}
    cfg.add_repo(s, repo.resolve())
    s.update(extra)
    return s


def effects(**over: Any) -> server.Effects:
    base: "dict[str, Any]" = {
        "build_map": lambda root: {"schema": "hypergumbo.ui_map/1", "repo": root.name},
        "git_head": lambda root: "abc123",
        "launch_editor": lambda argv: None,
        "run_tracker": FakeTracker(),
        "find_tracker": lambda root: "/opt/bin/hypergumbo-tracker",
    }
    base.update(over)
    return server.Effects(**base)


FIREFOX_ARGS = ["/home/u/.mozilla/native-messaging-hosts/io.hypergumbo.bridge.json",
                hosts.FIREFOX_EXTENSION_ID]


# ------------------------------------------------------------------ hosts ---

class TestHosts:
    def test_platforms_and_folders(self, tmp_path: Path) -> None:
        assert hosts.platform_key("linux") == "linux"
        assert hosts.platform_key("darwin") == "darwin"
        assert hosts.platform_key("win32") is None
        assert hosts.platform_key() in ("linux", "darwin", None)
        assert hosts.manifest_path("firefox", tmp_path, "linux") == (
            tmp_path / ".mozilla/native-messaging-hosts/io.hypergumbo.bridge.json")
        assert "Chromium" in str(hosts.host_folder("chromium", tmp_path, "darwin"))
        with pytest.raises(hosts.HostError, match="Linux and macOS"):
            hosts.host_folder("chrome", tmp_path, "win32")
        with pytest.raises(hosts.HostError, match="unknown browser"):
            hosts.host_folder("opera", tmp_path, "linux")

    def test_bridge_folder_and_zone(self, tmp_path: Path) -> None:
        assert hosts.bridge_folder({}, tmp_path) == tmp_path / ".local/share/hypergumbo/browser-bridge"
        assert hosts.bridge_folder({"XDG_DATA_HOME": "/d"}, tmp_path) == Path("/d/hypergumbo/browser-bridge")
        assert hosts.bridge_folder({"XDG_DATA_HOME": "rel"}, tmp_path).is_relative_to(tmp_path)
        assert len(hosts.zone_roots({}, tmp_path, "linux")) == 5
        assert hosts.zone_roots({}, tmp_path, "win32") == [hosts.bridge_folder({}, tmp_path)]

    def test_extension_ids(self) -> None:
        assert hosts.check_extension_id("firefox", None) == hosts.FIREFOX_EXTENSION_ID
        assert hosts.check_extension_id("chrome", CHROME_ID) == CHROME_ID
        for browser, ident, why in [("firefox", "bad id!", "add-on id"),
                                    ("chrome", None, "needs --extension-id"),
                                    ("chromium", "x" * 32, "not a Chrome extension id")]:
            with pytest.raises(hosts.HostError, match=why):
                hosts.check_extension_id(browser, ident)

    def test_manifests(self, tmp_path: Path) -> None:
        ff = hosts.manifest_for("firefox", tmp_path / "l", "x@y")
        assert ff["allowed_extensions"] == ["x@y"] and "allowed_origins" not in ff
        ch = hosts.manifest_for("chrome", tmp_path / "l", CHROME_ID)
        assert ch["allowed_origins"] == [f"chrome-extension://{CHROME_ID}/"]
        assert ch["type"] == "stdio" and ch["path"] == str(tmp_path / "l")

    def test_launcher_quotes_the_interpreter(self) -> None:
        text = hosts.launcher_text("/opt/my python/bin/python3")
        assert text.startswith("#!/bin/sh\n")
        assert "exec '/opt/my python/bin/python3' -m hypergumbo_core browser-bridge serve -- \"$@\"" in text

    def test_caller_forms(self) -> None:
        assert hosts.caller([f"chrome-extension://{CHROME_ID}/"]) == ("chrome", CHROME_ID)
        assert hosts.caller([f"chrome-extension://{CHROME_ID}/", "--parent-window=7"]) == ("chrome", CHROME_ID)
        assert hosts.caller(FIREFOX_ARGS) == ("firefox", hosts.FIREFOX_EXTENSION_ID)
        assert hosts.caller([]) == (None, None)
        assert hosts.caller(["something"]) == (None, None)


# ------------------------------------------------------------------- wire ---

class TestWire:
    def test_round_trip(self) -> None:
        out = io.BytesIO()
        wire.write_message(out, {"a": "é"})
        assert wire.read_message(io.BytesIO(out.getvalue())) == {"a": "é"}

    def test_end_of_stream(self) -> None:
        assert wire.read_message(io.BytesIO(b"")) is None
        assert wire.read_message(io.BytesIO(b"\x05\x00")) is None
        assert wire.read_message(io.BytesIO(struct.pack("=I", 10) + b"{}")) is None

    def test_refusals(self) -> None:
        with pytest.raises(wire.WireError, match="larger than"):
            wire.read_message(io.BytesIO(struct.pack("=I", wire.MAX_IN + 1)))
        for raw, why in [(b"\xff\xfe", "not JSON"), (b"[1]", "not a JSON object"), (b"{", "not JSON")]:
            with pytest.raises(wire.WireError, match=why):
                wire.read_message(frames(raw))
        with pytest.raises(wire.WireError, match="a browser accepts"):
            wire.encode({"x": "y" * wire.MAX_OUT})

    def test_short_reads_are_joined(self) -> None:
        class Trickle(io.BytesIO):
            def read(self, n: int = -1) -> bytes:
                return super().read(min(n, 3))

        assert wire.read_message(Trickle(frames({"k": "value"}).getvalue())) == {"k": "value"}


# ----------------------------------------------------------------- config ---

class TestConfig:
    def test_load_missing_and_round_trip(self, tmp_path: Path, repo: Path) -> None:
        path = tmp_path / "s.json"
        assert cfg.load(path) == cfg.empty()
        s = settings_for(repo)
        path.write_text(cfg.dumps(s))
        assert cfg.load(path) == s

    def test_load_refusals(self, tmp_path: Path) -> None:
        path = tmp_path / "s.json"
        path.write_text("{")
        with pytest.raises(cfg.ConfigError, match="not JSON"):
            cfg.load(path)
        path.write_text('{"schema": "other"}')
        with pytest.raises(cfg.ConfigError, match="not bridge settings"):
            cfg.load(path)

    def test_repos(self, repo: Path) -> None:
        s = cfg.empty()
        row = cfg.add_repo(s, repo)
        assert cfg.add_repo(s, repo) == row and len(s["repos"]) == 1
        assert row["name"] == "app" and len(row["key"]) == 12
        assert cfg.find_repo(s, row["key"]) == row
        assert cfg.find_repo(s, "nope") is None
        assert cfg.find_repo(s, ["list"]) is None

    def test_editors(self) -> None:
        assert cfg.editor_template(None, None, None) is None
        code = cfg.editor_template("code", None, "/usr/bin/code")
        assert code == {"name": "code", "argv": ["/usr/bin/code", "--goto", "{file}:{line}"]}
        assert cfg.editor_argv(code, Path("/r/a {line}.ex"), 9) == [
            "/usr/bin/code", "--goto", "/r/a {line}.ex:9"]
        custom = cfg.editor_template(None, "nvim-qt '+{line}' {file}", "/usr/bin/nvim-qt")
        assert custom == {"name": "nvim-qt", "argv": ["/usr/bin/nvim-qt", "+{line}", "{file}"]}
        for args, why in [(("vi", None, "/x"), "unknown editor"),
                          ((None, "nvim", "/x"), "needs a program"),
                          ((None, "", "/x"), "needs a program"),
                          (("code", None, None), "not found on PATH")]:
            with pytest.raises(cfg.ConfigError, match=why):
                cfg.editor_template(*args)


# ---------------------------------------------------------------- tracker ---

class TestTracker:
    def test_clause_tag_is_stable_and_valid(self) -> None:
        tag = tracker.clause_tag("M", "e", "def handle_event(\"e\", _, s)")
        assert tag == tracker.clause_tag("M", "e", "def handle_event(\"e\", _, s)")
        assert tag != tracker.clause_tag("M", "e", "def handle_event(\"e\", %{}, s)")
        assert tag.startswith("ui_clause_") and tag.replace("_", "").isalnum()

    def test_cleaning(self) -> None:
        assert tracker.clean_title("  a\n‮b\tc  ") == "a b c"
        assert len(tracker.clean_title("x" * 500)) == tracker.MAX_TITLE
        assert tracker.clean_body("text\nmore") == "text\nmore"
        for fn, value, why in [(tracker.clean_title, "\n", "no title"),
                               (tracker.clean_body, "  ", "no text"),
                               (tracker.clean_body, "x" * (tracker.MAX_BODY + 1), "longer than")]:
            with pytest.raises(tracker.TrackerError, match=why):
                fn(value)

    def test_first_report_adds_and_the_next_discusses(self, tmp_path: Path) -> None:
        fake = FakeTracker()
        first = tracker.report(fake, "/t", tmp_path, "ui_clause_1", "-title", "body")
        assert first == {"action": "added", "item": "WI-0"}
        add = fake.calls[-1]
        assert "--no-auto-sync" in add and "--title=-title" in add and "--description-stdin" in add
        assert fake.items["WI-0"] == [tracker.TAG, "ui_clause_1"]
        again = tracker.report(fake, "/t", tmp_path, "ui_clause_1", "t2", "b2")
        assert again == {"action": "discussed", "item": "WI-0"}
        assert fake.calls[-1][3:6] == ["discuss", "--", "WI-0"]

    def test_tracker_failures(self, tmp_path: Path) -> None:
        def run(answer: Proc) -> Any:
            return lambda argv, *, cwd, input=None: answer

        cases = [(Proc(returncode=1, stderr="line\nno tracker here"), "no tracker here"),
                 (Proc(returncode=3), "exited 3"),
                 (Proc("not json"), "list was not JSON")]
        for answer, why in cases:
            with pytest.raises(tracker.TrackerError, match=why):
                tracker.report(run(answer), "/t", tmp_path, "ui_clause_1", "t", "b")

        def add_says_nothing(argv: "list[str]", *, cwd: Path, input: Any = None) -> Proc:
            return Proc("[]" if argv[3] == "list" else "{}")

        with pytest.raises(tracker.TrackerError, match="which item"):
            tracker.report(add_says_nothing, "/t", tmp_path, "ui_clause_1", "t", "b")


# ----------------------------------------------------------------- server ---

class TestServer:
    def run(self, settings: "dict[str, Any]", eff: server.Effects, *msgs: Any,
            argv: "list[str] | None" = None) -> "tuple[int, list[dict[str, Any]]]":
        out = io.BytesIO()
        code = server.serve(argv if argv is not None else FIREFOX_ARGS, settings, eff, frames(*msgs), out)
        return code, replies(out)

    def test_caller_check(self, repo: Path) -> None:
        s = settings_for(repo)
        assert server.check_caller(FIREFOX_ARGS, s) is None
        assert server.check_caller([f"chrome-extension://{CHROME_ID}/"], s) is None
        assert "not the extension" in str(server.check_caller(["/m.json", "other@x"], s))
        assert "not the extension" in str(server.check_caller(
            [f"chrome-extension://{'b' * 32}/"], s))
        assert "caller arguments" in str(server.check_caller([], s))
        # A Firefox id is not accepted from a Chrome-form caller, nor the reverse.
        s2 = settings_for(repo, browsers={"firefox": CHROME_ID})
        assert server.check_caller([f"chrome-extension://{CHROME_ID}/"], s2) is not None
        assert self.run(s, effects(), {"id": 1, "type": "hello"}, argv=["x"]) == (1, [])

    def test_hello_and_state(self, repo: Path) -> None:
        s = settings_for(repo, editor={"name": "code", "argv": ["/c", "{file}"]})
        key = s["repos"][0]["key"]
        code, got = self.run(s, effects(), {"id": 1, "type": "hello"},
                             {"id": 2, "type": "state", "repo": key, "map_commit": "abc123"},
                             {"id": 3, "type": "state", "repo": key},
                             {"id": 4, "type": "state", "repo": "elsewhere"})
        assert code == 0
        assert got[0]["repos"] == [{"key": key, "name": "app"}] and got[0]["editor"] == "code"
        assert got[0]["tracker"] is True and got[0]["protocol"] == server.PROTOCOL
        assert got[1] == {"id": 2, "ok": True, "repo": key, "commit": "abc123", "matches": True}
        assert got[2]["matches"] is None
        assert got[3]["ok"] is False and "not registered" in got[3]["error"]

    def test_refresh_is_chunked(self, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(server, "CHUNK", 10)
        s = settings_for(repo)
        code, got = self.run(s, effects(), {"id": 5, "type": "refresh", "repo": s["repos"][0]["key"]})
        chunks = [g for g in got if g.get("type") == "map-chunk"]
        assert len(chunks) == chunks[0]["count"] > 1
        assert json.loads("".join(c["data"] for c in chunks))["repo"] == "app"
        assert got[-1]["done"] is True and got[-1]["bytes"] == len("".join(c["data"] for c in chunks))

    def test_open(self, repo: Path, tmp_path: Path) -> None:
        launched: "list[list[str]]" = []
        s = settings_for(repo, editor={"name": "code", "argv": ["/c", "--goto", "{file}:{line}"]})
        key = s["repos"][0]["key"]
        (tmp_path / "outside.ex").write_text("x")
        (repo / "link.ex").symlink_to(tmp_path / "outside.ex")
        reqs = [{"id": 1, "type": "open", "repo": key, "file": "lib/a.ex", "line": 2},
                {"id": 2, "type": "open", "repo": key, "file": "../outside.ex", "line": 1},
                {"id": 3, "type": "open", "repo": key, "file": "link.ex", "line": 1},
                {"id": 4, "type": "open", "repo": key, "file": str(repo / "lib/a.ex"), "line": 1},
                {"id": 5, "type": "open", "repo": key, "file": "lib", "line": 1},
                {"id": 6, "type": "open", "repo": key, "file": "lib/a.ex", "line": True},
                {"id": 7, "type": "open", "repo": key, "file": "lib/a.ex", "line": 0},
                {"id": 8, "type": "open", "repo": key, "file": "a\0b", "line": 1}]
        _code, got = self.run(s, effects(launch_editor=launched.append), *reqs)
        assert got[0] == {"id": 1, "ok": True, "opened": "lib/a.ex:2"}
        assert launched == [["/c", "--goto", f"{(repo / 'lib/a.ex').resolve()}:2"]]
        assert [g["error"] for g in got[1:]] == [
            "the file is outside the repository", "the file is outside the repository",
            "the file must be a path relative to the repository",
            "there is no such file in the repository",
            "the line must be a positive whole number", "the line must be a positive whole number",
            "the file must be a path relative to the repository"]
        _code, none = self.run(settings_for(repo), effects(),
                               {"id": 9, "type": "open", "repo": key, "file": "lib/a.ex", "line": 1})
        assert "no editor" in none[0]["error"]

    def test_track(self, repo: Path) -> None:
        fake = FakeTracker()
        s = settings_for(repo)
        key = s["repos"][0]["key"]
        report = {"type": "track", "repo": key, "module": "M", "event": "e", "head": "h",
                  "title": "Play", "body": "what happened"}
        _code, got = self.run(s, effects(run_tracker=fake), {"id": 1, **report}, {"id": 2, **report},
                              {"id": 3, **report, "head": ""}, {"id": 4, **report, "body": ""})
        assert got[0]["action"] == "added" and got[1]["action"] == "discussed"
        assert got[0]["tag"] == got[1]["tag"] == tracker.clause_tag("M", "e", "h")
        assert "which clause" in got[2]["error"]
        assert got[3]["error"] == "the tracker refused: the report has no text"
        _code, none = self.run(s, effects(find_tracker=lambda root: None), {"id": 5, **report})
        assert "not installed" in none[0]["error"]

    def test_unknown_crash_and_garbage(self, repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
        def boom(root: Path) -> Any:
            raise RuntimeError("disk on fire")

        s = settings_for(repo)
        code, got = self.run(s, effects(build_map=boom), {"id": 1, "type": "launch-missiles"},
                             {"id": 2, "type": 7},
                             {"id": 3, "type": "refresh", "repo": s["repos"][0]["key"]})
        assert code == 0
        assert "unknown request type 'launch-missiles'" in got[0]["error"]
        assert "unknown request type 7" in got[1]["error"]
        assert got[2]["error"] == "the bridge failed: RuntimeError: disk on fire"
        assert "disk on fire" in capsys.readouterr().err
        code, got = self.run(s, effects(), b"[1]")
        assert (code, got) == (1, [])


# --------------------------------------------------- real effects, wrappers ---

class TestRealEffects:
    def test_tracker_program(self, tmp_path: Path, repo: Path) -> None:
        beside = tmp_path / "bin"
        beside.mkdir()
        assert server.tracker_program(repo, {"PATH": ""}, beside) is None
        prog = beside / "hypergumbo-tracker"
        prog.write_text("#!/bin/sh\n")
        prog.chmod(0o755)
        assert server.tracker_program(repo, {"PATH": ""}, beside) == str(prog)
        other = tmp_path / "other"
        other.mkdir()
        assert server.tracker_program(repo, {"PATH": str(beside)}, other) == str(prog)

    def test_default_effects(self, repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        import hypergumbo_core.cli as cli

        eff = server.default_effects(dict(os.environ))
        assert eff.git_head(repo) is None
        survey = repo / "survey.json"
        survey.write_text(json.dumps({"nodes": [], "edges": []}))
        monkeypatch.setattr(cli, "_get_or_run_analysis",
                            lambda root, **kw: (survey, True, []))
        assert eff.build_map(repo)["schema"] == "hypergumbo.ui_map/1"
        assert eff.find_tracker(repo) in (None, shutil.which("hypergumbo-tracker"),
                                         str(Path(sys.executable).parent / "hypergumbo-tracker"))
        done = eff.run_tracker([sys.executable, "-c", "import sys; print(sys.stdin.read())"],
                               cwd=repo, input="hello")
        assert done.stdout.strip() == "hello"

    def test_editor_launch_detaches(self, tmp_path: Path) -> None:
        mark = tmp_path / "ran"
        editor_launch([sys.executable, "-c", f"open({str(mark)!r}, 'w').write('x')"])
        for _ in range(200):
            if mark.exists():
                break
            import time
            time.sleep(0.05)
        assert mark.read_text() == "x"

    def test_tracker_launch(self, tmp_path: Path) -> None:
        done = tracker_launch([sys.executable, "-c", "import os; print(os.getcwd())"], cwd=tmp_path)
        assert done.returncode == 0 and Path(done.stdout.strip()).resolve() == tmp_path.resolve()

    def test_browser_host_zone(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        inside = tmp_path / "data/hypergumbo/browser-bridge/launcher"
        browser_host_write(inside, "#!/bin/sh\n", executable=True)
        assert inside.read_text() == "#!/bin/sh\n" and os.access(inside, os.X_OK)
        manifest = hosts.manifest_path("firefox", tmp_path / "home")
        browser_host_write(manifest, "{}")
        assert oct(manifest.stat().st_mode & 0o777) == "0o644"
        assert browser_host_unlink(manifest) is True and browser_host_unlink(manifest) is False
        with pytest.raises(SafetyZoneViolation, match="outside every 'browser_host' root"):
            browser_host_write(tmp_path / "elsewhere.json", "{}")
        with pytest.raises(SafetyZoneViolation):
            browser_host_unlink(tmp_path / "elsewhere.json")
        # A symlink inside the zone pointing out of it is refused too.
        (tmp_path / "data/hypergumbo/browser-bridge/out").symlink_to(tmp_path / "victim")
        with pytest.raises(SafetyZoneViolation):
            browser_host_write(tmp_path / "data/hypergumbo/browser-bridge/out", "x")
        assert not (tmp_path / "victim").exists()

    def test_a_failed_write_leaves_no_scratch(self, tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        folder = tmp_path / "data/hypergumbo/browser-bridge"
        target = folder / "settings.json"
        browser_host_write(target, "old")

        def fail(*args: Any) -> None:
            raise OSError("no")

        monkeypatch.setattr(os, "replace", fail)
        with pytest.raises(OSError):
            browser_host_write(target, "new")
        assert target.read_text() == "old" and sorted(p.name for p in folder.iterdir()) == ["settings.json"]


# ---------------------------------------------------------------- install ---

class TestInstall:
    def env(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> "dict[str, str]":
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        return {"XDG_DATA_HOME": str(tmp_path / "data")}

    def test_install_twice_then_uninstall(self, tmp_path: Path, repo: Path,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
        environ = self.env(tmp_path, monkeypatch)
        home = tmp_path / "home"
        common: "dict[str, Any]" = {"environ": environ, "home": home, "platform": "linux",
                                    "python": "/py", "write": browser_host_write}
        dry = install.install("firefox", extension_id=None, repos=[], editor=None,
                              dry_run=True, **common)
        assert dry[0].startswith("would write") and "no repository registered" in dry[-1]
        assert not (tmp_path / "data").exists()
        editor = {"name": "code", "argv": ["/c", "{file}"]}
        lines = install.install("firefox", extension_id=None, repos=[repo], editor=editor, **common)
        assert any(line.startswith("editor: /c") for line in lines)
        install.install("chrome", extension_id=CHROME_ID, repos=[repo], editor=None, **common)
        launcher, settings_path = install.paths(environ, home)
        s = cfg.load(settings_path)
        assert s["browsers"] == {"firefox": hosts.FIREFOX_EXTENSION_ID, "chrome": CHROME_ID}
        assert len(s["repos"]) == 1 and s["editor"] == editor
        ff = json.loads(hosts.manifest_path("firefox", home, "linux").read_text())
        assert ff["path"] == str(launcher) and os.access(launcher, os.X_OK)
        status = install.status(environ, home, "linux")
        assert any(line.startswith("firefox: extension") for line in status)
        assert any(line.startswith("chrome: extension") and "(present)" in line for line in status)
        assert install.status(environ, home, "win32")[-1].startswith("the bridge installs on Linux")
        unl: "dict[str, Any]" = {"environ": environ, "home": home, "platform": "linux",
                                 "write": browser_host_write, "unlink": browser_host_unlink}
        out = install.uninstall("chrome", **unl)
        assert out[0].startswith("removed") and "kept the launcher for firefox" in out[1]
        out = install.uninstall("firefox", **unl)
        assert not launcher.exists() and not settings_path.exists()
        assert install.uninstall("firefox", **unl)[0].startswith("no manifest")
        assert install.status(environ, home, "linux")[-1] == "editor: none"

    def test_refusals(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        environ = self.env(tmp_path, monkeypatch)
        with pytest.raises(cfg.ConfigError, match="not a directory"):
            install.install("firefox", extension_id=None, repos=[tmp_path / "nope"], editor=None,
                            environ=environ, home=tmp_path / "home", platform="linux",
                            python="/py", write=browser_host_write)
        assert install.default_python() == sys.executable


# -------------------------------------------------------------------- CLI ---

class TestCli:
    def args(self, **kw: Any) -> argparse.Namespace:
        base: "dict[str, Any]" = {
            "bridge_command": "install", "browser": "firefox", "extension_id": None,
            "repo": None, "editor": None, "editor_command": None, "dry_run": False, "caller": []}
        base.update(kw)
        return argparse.Namespace(**base)

    def test_parser_and_commands(self, tmp_path: Path, repo: Path,
                                 monkeypatch: pytest.MonkeyPatch,
                                 capsys: pytest.CaptureFixture[str]) -> None:
        from hypergumbo_core.cli import build_parser, cmd_browser_bridge

        parsed = build_parser().parse_args(
            ["browser-bridge", "install", "--browser", "chromium", "--extension-id", CHROME_ID])
        assert parsed.func is cmd_browser_bridge and parsed.browser == "chromium"
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
        python_name = Path(sys.executable).name
        assert cmd_browser_bridge(self.args(repo=[str(repo)], editor_command=f"{python_name} {{file}}")) == 0
        assert "wrote" in capsys.readouterr().out
        assert cmd_browser_bridge(self.args(editor="code", dry_run=True)) in (0, 2)
        assert cmd_browser_bridge(self.args(bridge_command="status")) == 0
        assert "firefox: extension" in capsys.readouterr().out
        assert cmd_browser_bridge(self.args(browser="chrome")) == 2
        assert "needs --extension-id" in capsys.readouterr().err
        assert cmd_browser_bridge(self.args(bridge_command="uninstall")) == 0

    def test_serve_keeps_stdout_for_frames(self, tmp_path: Path, repo: Path,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
        from hypergumbo_core.cli import cmd_browser_bridge

        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        install.install("firefox", extension_id=None, repos=[repo], editor=None,
                        environ=dict(os.environ), home=tmp_path / "home", platform=None,
                        python="/py", write=browser_host_write)
        moves: "list[tuple[int, int]]" = []
        sink = io.BytesIO()

        class Keep(io.BytesIO):
            def close(self) -> None:
                if not self.closed:
                    sink.write(self.getvalue())
                super().close()

        monkeypatch.setattr(os, "dup", lambda fd: 99)
        monkeypatch.setattr(os, "dup2", lambda a, b: moves.append((a, b)))
        monkeypatch.setattr(os, "fdopen", lambda fd, mode: Keep())
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(frames({"id": 1, "type": "hello"})))
        monkeypatch.setattr(sys, "stdout", sys.stdout)
        code = cmd_browser_bridge(self.args(bridge_command="serve", caller=["--", *FIREFOX_ARGS]))
        assert code == 0 and moves == [(2, 1)]
        (hello,) = replies(sink)
        assert hello["ok"] is True and hello["repos"][0]["name"] == "app"


def test_end_to_end_with_the_real_tracker(tmp_path: Path, repo: Path) -> None:
    """The bridge's tracker calls against an initialised tracker, when one is installed."""
    program = server.tracker_program(repo, dict(os.environ), Path(sys.executable).parent)
    if program is None:  # pragma: no cover - hypergumbo-tracker is a sibling package
        pytest.skip("hypergumbo-tracker is not installed")
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    git = shutil.which("git")
    assert git is not None
    subprocess.run([git, "init", "-q", str(repo)], check=True)
    subprocess.run([git, "-C", str(repo), "config", "user.name", "t"], check=True)
    subprocess.run([git, "-C", str(repo), "config", "user.email", "t@example.invalid"], check=True)
    subprocess.run([program, "init"], cwd=repo, check=True, capture_output=True, env=env)

    def run(argv: "list[str]", *, cwd: Path, input: Any = None) -> Any:
        return tracker_launch(argv, cwd=cwd, input=input, env=env)

    tag = tracker.clause_tag("M", "e", "h")
    first = tracker.report(run, program, repo, tag, "Play", "one")
    second = tracker.report(run, program, repo, tag, "Play", "two")
    assert first["action"] == "added" and second == {"action": "discussed", "item": first["item"]}
