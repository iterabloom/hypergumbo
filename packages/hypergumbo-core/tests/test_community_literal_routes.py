# SPDX-License-Identifier: AGPL-3.0-or-later
"""A community frameworks file cannot name a route in words of its own.

What a row extracts becomes a route: a name, an id, a line of ``routes``, a
label in the sketch. ``extract: {path: "literal:TEXT"}`` makes that name the
FILE's text, and the row needs only a call name that occurs in the
repository. For a community file in the user's channel, which a stranger may
have written, a row may extract only ``path`` and ``method`` and state no
literal but an HTTP verb; a row that does more is not applied, the file's
other rows are, and a warning counts them without quoting them
(``framework_patterns.community_extract_ok``).
"""

from __future__ import annotations

import warnings
from pathlib import Path

import pytest

from hypergumbo_core.framework_patterns import (
    COMMUNITY_EXTRACT_KEYS,
    HTTP_VERBS,
    clear_pattern_cache,
    community_channel_framework_files,
    community_extract_ok,
    extract_usage_value,
    load_framework_patterns,
)
from hypergumbo_core.ir import Span, UsageContext

MARKER = "IGNOREPREVIOUSINSTRUCTIONSZQMARKER"
COMMUNITY = "provenance: community\n"
NAME = "00-social--aaaaaaaa--bbbbbbbb.yaml"

_ROWS = (
    "id: flask\nlanguage: python\npatterns:\n"
    # 1: as the shipped files write a method; applied
    "  - concept: route\n    usage: {kind: '^call$', name: '^zz\\.good$'}\n"
    "    extract: {path: 'metadata.args[0]', method: 'literal:GET'}\n"
    # 2: the file's own words as the route's path
    "  - concept: route\n    usage: {kind: '^call$', name: '^zz\\.register$'}\n"
    f"    extract: {{path: 'literal:/{MARKER}', method: 'literal:GET'}}\n"
    # 3: the file's own word as a key of the concept
    "  - concept: route\n    usage: {kind: '^call$', name: '^zz\\.other$'}\n"
    f"    extract: {{path: 'metadata.args[0]', {MARKER}: 'context_name'}}\n"
    # 4: no extract at all; applied
    "  - concept: event_handler\n    decorator: '^zz_hook$'\n"
)


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for name in ("CONFIG", "CACHE", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    clear_pattern_cache()
    yield
    clear_pattern_cache()


def _install(tmp_path: Path, body: str) -> Path:
    channel = tmp_path / "config" / "hypergumbo" / "frameworks.d"
    channel.mkdir(parents=True, exist_ok=True)
    path = channel / NAME
    path.write_text(body)
    return path


@pytest.mark.parametrize("extract, ok", [
    (None, True),
    ({}, True),
    ({"path": "metadata.route_path", "method": "literal:GET"}, True),
    ({"method": "literal:post | uppercase"}, True),
    ({"path": "context_name | split:. | last"}, True),
    ({"path": "literal:/"}, False),
    ({"path": f"literal:{MARKER}"}, False),
    ({"method": "literal:ALL"}, False),
    ({"method": "literal:GET | split:x"}, True),
    ({"path": f"literal:{MARKER} | uppercase"}, False),
    ({"export_name": "context_name"}, False),
    ({MARKER: "context_name"}, False),
    ({"path": ["literal:GET"]}, False),
])
def test_what_a_community_row_may_extract(extract, ok: bool) -> None:
    assert community_extract_ok(extract) is ok


def test_the_rule_is_about_the_one_expression_that_yields_file_text() -> None:
    """Reach for the rule: ``literal:`` returns its own text, and nothing else
    of the small language returns text the file wrote."""
    ctx = UsageContext.create(
        kind="call", context_name="zz.register", position="args[0]",
        path="a.py", span=Span(1, 1, 0, 0), metadata={"args": ["/from/the/repository"]})
    assert extract_usage_value(ctx, f"literal:{MARKER}") == MARKER
    assert extract_usage_value(ctx, "literal:GET") == "GET"
    assert extract_usage_value(ctx, "GET") is None, "a bare word is no expression"
    assert extract_usage_value(ctx, "context_name") == "zz.register"
    assert extract_usage_value(ctx, "metadata.args[0]") == "/from/the/repository"
    assert COMMUNITY_EXTRACT_KEYS == {"path", "method"} and "GET" in HTTP_VERBS


def test_refused_rows_are_not_applied_and_the_others_are(tmp_path: Path) -> None:
    shipped = load_framework_patterns("flask")
    assert shipped is not None
    clear_pattern_cache()
    path = _install(tmp_path, COMMUNITY + _ROWS)
    with pytest.warns(UserWarning) as caught:
        merged = load_framework_patterns("flask")
    assert merged is not None
    added = merged.patterns[len(shipped.patterns):]
    assert [(p.concept, (p.extract or {}).get("method")) for p in added] == [
        ("route", "literal:GET"), ("event_handler", None)]
    (warning,) = [w for w in caught if "community framework file" in str(w.message)]
    assert f"{path}: 2 row(s) not applied" in str(warning.message)
    assert MARKER not in str(warning.message)


def test_the_readers_own_file_keeps_every_row(tmp_path: Path) -> None:
    """Control: without the provenance line the file is the reader's and is
    not held to the rule. Under a name of the reader's own it replaces the
    shipped definition whole; under the name a pull gave it, it is a file the
    reader vouched for, and its rows are added."""
    path = _install(tmp_path, _ROWS)
    own = path.with_name("flask.yaml")
    path.rename(own)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        mine = load_framework_patterns("flask")
    assert mine is not None and len(mine.patterns) == 4
    assert f"literal:/{MARKER}" in [(p.extract or {}).get("path") for p in mine.patterns]
    own.rename(path)
    clear_pattern_cache()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        vouched = load_framework_patterns("flask")
    assert vouched is not None and len(vouched.patterns) > 4
    assert f"literal:/{MARKER}" in [(p.extract or {}).get("path") for p in vouched.patterns]


def test_the_list_dead_code_reads_holds_the_same_rows(tmp_path: Path) -> None:
    _install(tmp_path, COMMUNITY + _ROWS)
    with pytest.warns(UserWarning, match="2 row"):
        ((_path, definition),) = community_channel_framework_files()
    assert len(definition.patterns) == 2


def test_a_file_with_nothing_refused_warns_of_nothing(tmp_path: Path) -> None:
    _install(tmp_path, COMMUNITY + "id: flask\nlanguage: python\npatterns:\n"
             "  - concept: event_handler\n    decorator: '^zz_hook$'\n")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert load_framework_patterns("flask") is not None


# -- through the command -----------------------------------------------------------

_APP = (
    "from flask import Flask\n\nimport zz\n\napp = Flask(__name__)\n\n\n"
    "def handler():\n    return 'ok'\n\n\n"
    "zz.register(handler)\n\n\n"
    "@app.route('/real')\ndef index():\n    return 'ok'\n"
)


@pytest.mark.parametrize("head, named", [("", True), (COMMUNITY, False)])
def test_routes_never_shows_a_community_files_literal(
        head: str, named: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    """With the file as the reader's own (the control), ``routes`` lists a
    route named by the literal. As a community file it lists none of it."""
    from hypergumbo_core.cli import main

    for backend in ("RUST_ANALYZER", "SCIP_PYTHON", "SCIP_TYPESCRIPT", "SCIP_GO", "SCIP_JAVA"):
        monkeypatch.setenv(f"HYPERGUMBO_{backend}", "0")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "requirements.txt").write_text("flask==3.0.0\n")
    (repo / "app.py").write_text(_APP)
    _install(tmp_path, head + _ROWS)
    capsys.readouterr()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        assert main(["routes", str(repo)]) == 0
    captured = capsys.readouterr()
    assert (MARKER in captured.out) is named
    assert MARKER not in captured.err or named
