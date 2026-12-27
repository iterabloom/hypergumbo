# SPDX-License-Identifier: AGPL-3.0-or-later
"""One analyzer carries a hidden type as its token from the row to the node id.

Not a test module (the leading underscore keeps pytest from collecting it):
the shared half of ``test_pulled_type_token_<language>.py``, one file per
language in ``library_signatures.TOKEN_CARRYING_LANGUAGES``.

Each file gives a :class:`Case`: a small repository that calls a signature
row's key and then a method on the result, and the row, whose result type is
a name of its author's choosing. The row sits in a community file in the
user's channel, as ``social pull`` leaves it. Through the real pipeline (a
survey), two things are checked:

- community: the name is nowhere in the survey, and the method call's node
  id names the TOKEN as its module, so the row still types the receiver;
- vouched (the control): the same row in a file that no longer says
  community puts the name back, with no token anywhere.

The row's key is owned by something that is NOT hidden (a module function, or
a type hypergumbo ships rows for), so the receiver's type comes from the row
alone and the test shows the token, not a name the repository wrote.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import pytest

from hypergumbo_core import library_signatures as ls
from hypergumbo_core.cli import main as hypergumbo
from hypergumbo_core.framework_patterns import clear_pattern_cache

#: In every case's type name, and in nothing else a case writes.
WORD = "ZQM7X"

#: The type backends are off: the test is of the syntax analyzer's own typing.
_BACKEND_SWITCHES = (
    "HYPERGUMBO_SCIP_PYTHON", "HYPERGUMBO_SCIP_JAVA", "HYPERGUMBO_SCIP_TYPESCRIPT",
    "HYPERGUMBO_RUST_ANALYZER",
)


@dataclass(frozen=True)
class Case:
    """``language``: the analysed language. ``key`` -> ``type_name``: the
    row. ``method``: the call made on the result. ``vouched_module``: the
    module the call's node names once the reader vouched (the analyzer's own
    spelling of ``type_name``). ``files``: the repository. ``rows_language``:
    the ``language:`` the row file names, when it is another's (kotlin and
    scala read java's rows)."""

    language: str
    key: str
    type_name: str
    method: str
    vouched_module: str
    files: "dict[str, str]"
    rows_language: str = ""


def _clear() -> None:
    for loader in (ls.load_library_signatures, ls.load_library_tuple_returns,
                   ls.load_library_member_types):
        loader.cache_clear()
    clear_pattern_cache()


def _survey(case: Case, provenance: str, tmp_path: Path,
            monkeypatch: pytest.MonkeyPatch) -> str:
    """The survey of the case's repository with its row installed under
    ``provenance``, as text."""
    assert WORD in case.type_name
    for name in ("CONFIG", "CACHE", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    for switch in _BACKEND_SWITCHES:
        monkeypatch.setenv(switch, "0")
    repo = tmp_path / "repo"
    for rel, body in case.files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(body)
    channel = tmp_path / "config" / "hypergumbo" / "library_signatures.d"
    channel.mkdir(parents=True, exist_ok=True)
    (channel / "00-social--aaaaaaaa--bbbbbbbb.yaml").write_text(
        f"provenance: {provenance}\nlanguage: {case.rows_language or case.language}\n"
        f'signatures:\n  "{case.key}": "{case.type_name}"\n')
    out = tmp_path / f"survey-{provenance}.json"
    _clear()
    try:
        assert hypergumbo(["survey", str(repo), "--budgets", "none", "--out", str(out)]) == 0
    finally:
        _clear()
    return json.dumps(json.loads(out.read_text()))


def check_the_token_types_the_receiver_and_the_name_is_nowhere(
    case: Case, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert case.language in ls.TOKEN_CARRYING_LANGUAGES
    text = _survey(case, "community", tmp_path, monkeypatch)
    token = ls.community_token(case.type_name)
    assert WORD not in text
    assert f"{case.language}:{token}:0-0:{case.method}:external_symbol" in text


def check_the_name_is_back_once_the_reader_vouched(
    case: Case, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = _survey(case, "vouched", tmp_path, monkeypatch)
    assert f"{case.language}:{case.vouched_module}:0-0:{case.method}:external_symbol" in text
    assert ls.TOKEN_PREFIX not in text
