# SPDX-License-Identifier: AGPL-3.0-or-later
"""Two demonstrations a reader can check by hand, pinned with their controls.

**Which tests should I read first?** A function three definitions away from
any test is named by no test file, so a text search under ``tests/`` finds
nothing. A reverse slice limited to two calls finds the test methods that
reach it, by which path, and says that the hop limit cut the walk. Shown on
Requests (``merge_setting``: 13 test methods, 12 through
``Session.prepare_request`` and one through
``Session.merge_environment_settings``); pinned here on a tree of the same
shape, written for the test.

**Why does this behave differently on another machine?** Four one-line
JavaScript functions: ``new Date()`` reads the clock and ``getHours()``
reads the host's time zone; ``new Date(0)`` and ``getUTCHours()`` read
neither. ``io-boundaries --boundary host_info_read`` flags the first two
and not the controls.

Both run the commands a user would, with the built-in analyzers alone.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/cli.py

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import main

SESSIONS = '''\
def merge_setting(request_setting, session_setting):
    if session_setting is None:
        return request_setting
    return request_setting or session_setting


def merge_hooks(request_hooks, session_hooks):
    return merge_setting(request_hooks, session_hooks)


class Session:
    def __init__(self):
        self.headers = {}
        self.proxies = {}
        self.hooks = {}

    def prepare_request(self, request):
        headers = merge_setting(request.headers, self.headers)
        hooks = merge_hooks(request.hooks, self.hooks)
        return headers, hooks

    def merge_environment_settings(self, url, proxies):
        return merge_setting(proxies, self.proxies)

    def request(self, method, url):
        prepared = self.prepare_request(method)
        settings = self.merge_environment_settings(url, {})
        return prepared, settings

    def get(self, url):
        return self.request("GET", url)
'''

TESTS = '''\
from pkg.sessions import Session


class TestSession:
    def test_prepared_from_session(self):
        session = Session()
        assert session.prepare_request(object())

    def test_env_cert_bundles(self):
        session = Session()
        assert session.merge_environment_settings("https://example.invalid", {}) == {}

    def test_get(self):
        session = Session()
        assert session.get("https://example.invalid")

    def test_unrelated(self):
        assert 1 + 1 == 2
'''

TIME_JS = '''\
export function now()         { return new Date() }
export function epoch()       { return new Date(0) }
export function localHour(ms) { const d = new Date(ms); return d.getHours() }
export function utcHour(ms)   { const d = new Date(ms); return d.getUTCHours() }
'''


def _tree(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _run(arguments: list[str]) -> str:
    """What the command prints; it must exit 0 or return."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        try:
            code = main(arguments)
        except SystemExit as stop:
            code = stop.code
    assert code in (0, None), (arguments, code, out.getvalue()[-400:])
    return out.getvalue()


@pytest.fixture
def cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The commands keep their survey in the user's cache: a test has its own."""
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))


# ── which tests reach a function no test names ─────────────────────────

@pytest.fixture
def reverse_slice(tmp_path: Path, cache: None) -> dict[str, Any]:
    repo = _tree(tmp_path / "repo", {
        "pyproject.toml": '[project]\nname = "pkg"\nversion = "0.1.0"\n',
        "src/pkg/__init__.py": "",
        "src/pkg/sessions.py": SESSIONS,
        "tests/test_sessions.py": TESTS,
    })
    out = tmp_path / "slice.json"
    _run(["slice", str(repo), "--entry", "merge_setting", "--reverse", "--max-hops", "2",
          "--minimal", "--out", str(out)])
    feature: dict[str, Any] = json.loads(out.read_text())["feature"]
    return feature


def _depths(feature: dict[str, Any]) -> dict[str, int]:
    """name -> how many calls from the entry, for each node of the slice."""
    return {node.split(":")[-2]: depth for node, depth in feature["node_depths"].items()}


def test_a_text_search_under_tests_finds_nothing() -> None:
    """The control that makes the slice worth running."""
    assert "merge_setting" not in TESTS


def test_the_reverse_slice_finds_the_tests_two_calls_away(
        reverse_slice: dict[str, Any]) -> None:
    depths = _depths(reverse_slice)
    assert depths["merge_setting"] == 0
    assert depths["TestSession.test_prepared_from_session"] == 2
    assert depths["TestSession.test_env_cert_bundles"] == 2


def test_each_test_is_reached_through_the_method_it_calls(
        reverse_slice: dict[str, Any]) -> None:
    """One through ``prepare_request``, one through
    ``merge_environment_settings``: both are one call from the entry."""
    depths = _depths(reverse_slice)
    assert depths["Session.prepare_request"] == 1
    assert depths["Session.merge_environment_settings"] == 1
    assert depths["merge_hooks"] == 1


def test_what_is_further_away_or_unrelated_is_not_in_it(
        reverse_slice: dict[str, Any]) -> None:
    """Controls: ``test_get`` reaches the entry in four calls; ``test_unrelated``
    never does."""
    depths = _depths(reverse_slice)
    assert "TestSession.test_get" not in depths and "Session.get" not in depths
    assert "TestSession.test_unrelated" not in depths
    assert set(depths) == {
        "merge_setting", "merge_hooks", "Session.prepare_request",
        "Session.merge_environment_settings", "Session.request",
        "TestSession.test_prepared_from_session", "TestSession.test_env_cert_bundles",
    }


def test_the_slice_says_the_hop_limit_cut_it(reverse_slice: dict[str, Any]) -> None:
    assert reverse_slice["limits_hit"] == ["hop_limit"]
    assert reverse_slice["query"]["reverse"] is True and reverse_slice["query"]["hops"] == 2


# ── what a function reads from the machine it runs on ────────────────────

@pytest.fixture
def host_reads(tmp_path: Path, cache: None) -> list[dict[str, Any]]:
    repo = _tree(tmp_path / "repo", {
        "package.json": '{"name": "demo", "version": "1.0.0", "type": "module"}\n',
        "src/time.js": TIME_JS,
    })
    printed = _run(["io-boundaries", str(repo), "--boundary", "host_info_read",
                    "--format", "json", "--backend", "tree-sitter"])
    report = json.loads(printed[printed.index("{"):])
    chains: list[dict[str, Any]] = report["boundaries"]["host_info_read"]["chains"]
    return chains


def _readers(chains: list[dict[str, Any]]) -> dict[str, str]:
    """function -> the primitive it was flagged for."""
    return {chain["io_edge_src"].split(":")[-2]: chain["primitive"] for chain in chains}


def test_the_clock_read_and_the_time_zone_read_are_flagged(
        host_reads: list[dict[str, Any]]) -> None:
    assert _readers(host_reads) == {"now": "Date.Date", "localHour": "Date.getHours"}


def test_the_fixed_instant_and_the_utc_read_are_not(host_reads: list[dict[str, Any]]) -> None:
    """Controls: ``new Date(0)`` names its instant, and ``getUTCHours()``
    needs no time zone."""
    readers = _readers(host_reads)
    assert "epoch" not in readers and "utcHour" not in readers
