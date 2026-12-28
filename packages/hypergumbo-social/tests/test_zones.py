# SPDX-License-Identifier: AGPL-3.0-or-later
"""The three places the package sends or launches, and what each refuses.

``zones.py`` holds the only functions of the package (the relay program aside)
that open a network connection or start a program. hypergumbo's own security
claims name them as declared zones, so each one's bounds are what a claim
that permits the zone permits. The barrier call those claims key on does
nothing at run time: the refusals tested here are the bounds.
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

from hypergumbo_core.safety_zones import SafetyZoneViolation

import hypergumbo_social
from hypergumbo_social import zones
from hypergumbo_social.envelope import build_envelope, serialize

from social_helpers import APPLIES, new_identity, onion, summary_overlay

IDENT = new_identity()
SRC = Path(hypergumbo_social.__file__).parent


def _env():
    return build_envelope(IDENT, "function_summaries", summary_overlay("x.f"),
                          applies_to=APPLIES, parents=["ab" * 32])


class _Poster:
    def __init__(self):
        self.calls = []

    def __call__(self, proxy, host, path, body, creds, timeout):
        self.calls.append((proxy, host, path, body, creds, timeout))
        return 202, "ok\n"


class TestSendRecord:
    def test_a_signed_record_goes_to_the_fixed_path_of_an_onion_address(self):
        env, addr, poster = _env(), onion(), _Poster()
        got = zones.send_record(env, addr, ("127.0.0.1", 9050), ("u", "p"),
                                timeout=7.0, poster=poster)
        assert got == (202, "ok\n")
        assert poster.calls == [
            (("127.0.0.1", 9050), addr, "/envelope", serialize(env), ("u", "p"), 7.0)]

    def test_a_record_whose_signature_does_not_verify_is_not_sent(self):
        env, poster = dict(_env()), _Poster()
        env["license"] = "CC0-1.0" if env["license"] != "CC0-1.0" else "MIT"
        with pytest.raises(SafetyZoneViolation, match="does not verify"):
            zones.send_record(env, onion(), ("h", 1), ("u", "p"), poster=poster)
        assert poster.calls == []

    @pytest.mark.parametrize("address", [
        "example.com", "127.0.0.1", "up", "", "a" * 56 + ".onion"])
    def test_an_address_that_is_not_a_v3_onion_address_is_not_sent_to(self, address):
        poster = _Poster()
        with pytest.raises(SafetyZoneViolation, match="v3 onion"):
            zones.send_record(_env(), address, ("h", 1), ("u", "p"), poster=poster)
        assert poster.calls == []


@pytest.fixture
def launches(monkeypatch):
    seen = []

    def record(cmd, **kwargs):
        seen.append((list(cmd), kwargs))
        return subprocess.CompletedProcess(cmd, 0, "out\n", "")

    monkeypatch.setattr(zones.subprocess, "run", record)
    return seen


class TestRunOwnDeadCode:
    def test_the_argument_list_is_fixed_but_for_the_directory_and_the_view(
            self, tmp_path, launches):
        done = zones.run_own_dead_code(tmp_path, tmp_path / "config", "tests")
        assert done.stdout == "out\n"
        ((cmd, kwargs),) = launches
        assert cmd == [sys.executable, "-m", "hypergumbo_core", "dead-code-maybe",
                       str(tmp_path.resolve()), "--format", "json", "--seeds", "tests"]
        assert kwargs["env"]["XDG_CONFIG_HOME"] == str((tmp_path / "config").resolve())

    @pytest.mark.parametrize("seeds", ["everything", "", "--out=/etc/passwd", "tests --x"])
    def test_a_view_outside_the_choices_starts_nothing(self, tmp_path, launches, seeds):
        with pytest.raises(SafetyZoneViolation, match="seed view"):
            zones.run_own_dead_code(tmp_path, tmp_path / "config", seeds)
        assert launches == []

    def test_a_path_that_is_not_a_directory_starts_nothing(self, tmp_path, launches):
        file = tmp_path / "f.txt"
        file.write_text("x")
        for path in (file, tmp_path / "absent"):
            with pytest.raises(SafetyZoneViolation, match="not a directory"):
                zones.run_own_dead_code(path, tmp_path / "config", "tests")
        assert launches == []

    def test_the_choices_are_the_ones_the_commands_offer(self):
        """Both ``--seeds`` options of the command line take their choices from
        the zone's own tuple, so the two cannot drift apart."""
        offered = [
            ast.unparse(next(k.value for k in call.keywords if k.arg == "choices"))
            for call in ast.walk(ast.parse((SRC / "cli.py").read_text()))
            if isinstance(call, ast.Call) and call.args
            and isinstance(call.args[0], ast.Constant) and call.args[0].value == "--seeds"]
        assert offered == ["list(zones.SEED_VIEWS)"] * 2


class TestMirrorGit:
    @pytest.mark.parametrize("args", [
        ("push", "origin", "HEAD"), ("--version",), ("config", "--global", "x.y", "z"),
        ("-c", "protocol.ext.allow=always", "clone", "ext::sh"), ()])
    def test_a_subcommand_outside_the_list_starts_nothing(self, launches, args):
        with pytest.raises(SafetyZoneViolation, match="git subcommand"):
            zones.mirror_git(*args)
        assert launches == []

    @pytest.mark.parametrize("sub", sorted(zones.MIRROR_GIT_SUBCOMMANDS))
    def test_a_listed_subcommand_runs_git_with_the_safety_settings(self, launches, sub):
        assert zones.mirror_git(sub, "x") == "out"
        ((cmd, kwargs),) = launches
        assert Path(cmd[0]).is_absolute() and Path(cmd[0]).name == "git"
        assert tuple(cmd[1:1 + len(zones.GIT_SAFETY)]) == zones.GIT_SAFETY
        assert cmd[1 + len(zones.GIT_SAFETY):] == [sub, "x"]
        assert kwargs["env"]["GIT_TERMINAL_PROMPT"] == "0"

    def test_the_list_is_what_reading_a_mirror_needs(self):
        assert zones.MIRROR_GIT_SUBCOMMANDS == {"clone", "fetch", "merge-base", "reset"}


WRAPPERS = ("send_record", "run_own_dead_code", "mirror_git")
#: Modules that may import a sending or launching library: the zones, the
#: SOCKS client the send zone calls, and the relay, which is a separate
#: program the claims do not cover.
MAY_SEND_OR_LAUNCH = {"zones.py", "socks5.py", "relay/server.py"}
SENDING_OR_LAUNCHING = {"subprocess", "socket", "http.client", "http.server",
                        "urllib.request", "socketserver", "ssl", "asyncio", "os"}
OS_LAUNCHERS = {"system", "popen", "fork", "forkpty", "posix_spawn", "posix_spawnp",
                "startfile"} | {f"exec{s}" for s in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")} \
    | {f"spawn{s}" for s in ("l", "le", "lp", "lpe", "v", "ve", "vp", "vpe")}


class TestTheZonesAreTheOnlyDoors:
    def test_each_wrapper_calls_the_barrier_once_and_first(self):
        tree = ast.parse((SRC / "zones.py").read_text())
        functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        for name in WRAPPERS:
            body = functions[name].body
            first = body[1] if isinstance(body[0].value, ast.Constant) else body[0]
            assert ast.unparse(first) == "_safety_zone_barrier()", name
            calls = [n for n in ast.walk(functions[name]) if isinstance(n, ast.Call)
                     and ast.unparse(n.func) == "_safety_zone_barrier"]
            assert len(calls) == 1, name

    def test_no_other_module_imports_a_sending_or_launching_library(self):
        found = {}
        for path in sorted(SRC.rglob("*.py")):
            rel = path.relative_to(SRC).as_posix()
            for node in ast.walk(ast.parse(path.read_text())):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                    names = [node.module]
                for name in names:
                    if name in SENDING_OR_LAUNCHING - {"os"}:
                        found.setdefault(rel, set()).add(name)
                if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                        and node.value.id == "os" and node.attr in OS_LAUNCHERS):
                    found.setdefault(rel, set()).add(f"os.{node.attr}")
        assert set(found) <= MAY_SEND_OR_LAUNCH, {k: v for k, v in found.items()
                                                  if k not in MAY_SEND_OR_LAUNCH}
        # Reach: the scan sees the imports it exists to find.
        assert "subprocess" in found["zones.py"] and "socket" in found["socks5.py"]

    def test_only_the_send_zone_names_the_socks_client(self):
        """``socks5.post`` and ``socks5.open_tunnel`` are the package's two ways
        onto the network. A second module naming either, even as a default
        argument, is a second way out that the analysis follows around the
        zone (it did: ``publish.send_via_tor`` once defaulted to
        ``socks5.post``, and the claim about repository content read violated)."""
        named = {}
        for path in sorted(SRC.rglob("*.py")):
            rel = path.relative_to(SRC).as_posix()
            for node in ast.walk(ast.parse(path.read_text())):
                if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                        and node.value.id == "socks5"
                        and node.attr in ("post", "open_tunnel", "SocksHTTPConnection")):
                    named.setdefault(rel, set()).add(node.attr)
                if (isinstance(node, ast.ImportFrom) and node.module
                        and node.module.endswith("socks5")):
                    named.setdefault(rel, set()).update(a.name for a in node.names)
        assert named == {"zones.py": {"post"}}
