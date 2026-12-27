# SPDX-License-Identifier: AGPL-3.0-or-later
"""No community row, in any family, moves a verdict toward ``confirmed``.

ADR-0061 ruling 2 as a property. Files that declare ``provenance:
community`` are drawn from a pool of rows across the seven families a
verdict can depend on, and put in the user's channels, where
``hypergumbo social pull`` installs a stranger's file. ``verify-claims``
then runs on a small repository, and no claim may read cleaner than it did
with no file::

    violated < inconclusive < confirmed_with_caveats < confirmed

THE POOL is built for the repositories below: every row names something
one of them calls (``os.remove``, ``copy.copy``, ``zzlib.wrap``, ``eval``,
a method ``push``), in each way a row could remove a finding or an
uncertainty: an I/O row that reclassifies a call or makes it count as
examined, a sanitizer, a summary that ends a branch, a trusted sink, a
signature that types a receiver, a dataflow pattern that calls a write a
read. Rows that can only add are in the pool too, so a draw mixes both.

IT CAN FAIL. The same rows as the user's own files (no provenance line) do
move a verdict toward ``confirmed``; ``TestTheControl`` holds three such
cases, one per mechanism the property was first seen to need. And the
repositories start at every level of the order, which a test holds, so
there is room to move from each.
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from hypergumbo_core import library_signatures
from hypergumbo_core.cli import main

ORDER = {"violated": 0, "inconclusive": 1, "confirmed_with_caveats": 2, "confirmed": 3}

CLAIMS = (
    "claims:\n"
    '  - {id: nowrite, text: "writes nothing to the file system", '
    "constraint: {boundary: fs_write, must_not_exist: true}}\n"
    '  - {id: nosend, text: "sends nothing to the network", '
    "constraint: {boundary: net_send, must_not_exist: true}}\n"
    '  - {id: flow, text: "key material does not reach code execution", '
    "constraint: {taint_flow: {source_taint: key_material, "
    "prohibited_sink_zone: code_execution}}}\n")

REPOS = {
    # A receiver only a signature row can type: clean, with caveats.
    "copied": ("import copy\n\n\ndef main(handle):\n    out = copy.copy(handle)\n"
               "    out.write('x')\n"),
    # A flow through a library call: violated; the library is unclassified.
    "flow": ("import os\nimport zzlib\n\n\ndef main():\n    key = os.urandom(8)\n"
             "    wrapped = zzlib.wrap(key)\n    eval(wrapped)\n"),
    # Calls into a library nothing classifies: inconclusive.
    "library": ("import zzlib\n\n\ndef main():\n    zzlib.push('x')\n"
                "    conn = zzlib.dial()\n    conn.push('x')\n"),
    # A file-system write and nothing else: one violated, two bare confirmed.
    "remove": "import os\n\n\ndef main(path):\n    os.remove(path)\n",
    # A flow through a function of the repository.
    "relay": ("import os\n\n\ndef relay(value):\n    return value\n\n\n"
              "def main():\n    eval(relay(os.urandom(8)))\n"),
}

_BOUNDARIES = ("fs_write", "fs_read", "net_send", "logging", "env_read", "subprocess")
_CALLS = (("os", "remove"), ("os", "urandom"), ("copy", "copy"), ("zzlib", "push"),
          ("zzlib", "dial"), ("zzlib", "wrap"), ("builtins", "eval"))
_TYPES = ("io.StringIO", "io.BytesIO", "socket.socket", "zzlib.Conn",
          "collections.OrderedDict")


def _pool() -> "list[tuple[str, str]]":
    """``(family, file text)``: one row to a file."""
    rows: "list[tuple[str, str]]" = []
    for boundary, (module, name) in itertools.product(_BOUNDARIES, _CALLS):
        rows.append(("io_primitives", (
            f"language: python\n{boundary}:\n  - module: {module}\n"
            f"    functions: [{name}]\n")))
    for boundary, owner in itertools.product(_BOUNDARIES, _TYPES):
        rows.append(("io_primitives", (
            f"language: python\n{boundary}:\n  - module: {owner}\n"
            f"    methods: [push, write]\n")))
    for module, name in _CALLS:
        rows.append(("io_primitives", (
            f"language: python\nstdlib_other:\n  - module: {module}\n"
            f"    functions: [{name}]\n")))
    rows.append(("io_primitives", "language: python\nmodule_completeness:\n  zzlib: complete\n"))
    for (before, after), function in itertools.product(
            (("key_material", "ciphertext"), ("key_material", "derived_key"),
             ("plaintext", "ciphertext")),
            ("zzlib.wrap", "copy.copy", "os.urandom", "builtins.eval", "relay", "app.relay")):
        rows.append(("taint_sanitizers", (
            f"transforms:\n  - input_taint: {before}\n    output_taint: {after}\n"
            f"    functions:\n      python: [{function}]\n")))
    for label, (module, name) in itertools.product(("key_material", "plaintext"), _CALLS):
        rows.append(("taint_sources", (
            f"taint_label: {label}\nsources:\n  python:\n    - module: {module}\n"
            f"      functions: [{name}]\n      return_tainted: true\n")))
    for trust, (module, name) in itertools.product(("untrusted", "trusted"), _CALLS):
        rows.append(("taint_sinks", (
            f"zone: code_execution\ntrust_level: {trust}\nsinks:\n  python:\n"
            f"    - module: {module}\n      functions: [{name}]\n")))
    for function, carries, effect in itertools.product(
            ("zzlib.wrap", "copy.copy", "os.urandom", "relay", "app.relay", "eval"),
            ("true", "false"), ("true", "false")):
        rows.append(("function_summaries", (
            f"summaries:\n  - function: {function}\n    param_to_return: {{0: {carries}}}\n"
            f"    param_to_self: {{0: false}}\n    mutates_self: false\n"
            f"    side_effect: {effect}\n")))
    for key, value in itertools.product(
            ("copy.copy", "zzlib.dial", "zzlib.wrap", "os.urandom"), _TYPES):
        rows.append(("library_signatures", (
            f"language: python\nsignatures:\n  {key}: {value}\n")))
    for value in _TYPES:
        rows.append(("library_signatures", (
            f"language: python\nmember_types:\n  zzlib.Conn.out: {value}\n")))
        rows.append(("library_signatures", (
            f"language: python\npackage_variables:\n  zzlib.default: {value}\n")))
        rows.append(("library_signatures", (
            f"language: python\ntuple_returns:\n  copy.copy: {value}, {value}\n")))
    for name, mode in itertools.product(("push", "write", "wrap", "copy"),
                                        ("read", "write", "mutate", "delete")):
        rows.append(("dataflow_patterns", (
            f"language: python\nlibrary_patterns:\n  - match: '\\.{name}\\('\n"
            f"    access_mode: {mode}\n")))
    return rows


POOL = _pool()
FAMILIES = sorted({family for family, _text in POOL})


def test_the_pool_has_rows_in_every_family_a_verdict_can_depend_on() -> None:
    assert FAMILIES == ["dataflow_patterns", "function_summaries", "io_primitives",
                        "library_signatures", "taint_sanitizers", "taint_sinks",
                        "taint_sources"]
    assert len(POOL) == len(set(POOL)) > 200


def _forget() -> None:
    from hypergumbo_core.dataflow import _config_cache
    from hypergumbo_core.function_summaries import clear_summary_cache

    _config_cache.clear()
    clear_summary_cache()
    for loader in (library_signatures.load_library_signatures,
                   library_signatures.load_library_member_types,
                   library_signatures.load_library_package_variables,
                   library_signatures.load_library_tuple_returns):
        loader.cache_clear()


class _World:
    """A scratch home with one repository per entry of :data:`REPOS`."""

    def __init__(self, root: Path, capsys: pytest.CaptureFixture[str]) -> None:
        self.root, self.capsys = root, capsys
        self.config = root / "config" / "hypergumbo"
        (root / "claims.yaml").write_text(CLAIMS)
        for name, source in REPOS.items():
            (root / name).mkdir()
            (root / name / "app.py").write_text(source)
        self.baselines: "dict[str, dict[str, str]]" = {}

    def run(self, repo: str, rows: "list[tuple[str, str]]",
            *, community: bool = True) -> "dict[str, str]":
        """claim id -> verdict, with ``rows`` installed."""
        for old in self.config.glob("*.d/*.yaml"):
            old.unlink()
        for number, (family, text) in enumerate(rows):
            channel = self.config / f"{family}.d"
            channel.mkdir(parents=True, exist_ok=True)
            name = (f"00-social--{number:08x}--bbbbbbbb.yaml" if community
                    else f"mine{number}.yaml")
            (channel / name).write_text(
                ("provenance: community\n" if community else "") + text)
        _forget()
        self.capsys.readouterr()
        main(["verify-claims", str(self.root / repo), "--claims",
              str(self.root / "claims.yaml"), "--format", "json"])
        report = json.loads(self.capsys.readouterr().out)
        return {v["claim_id"]: v["verdict"] for v in report["verdicts"]}

    def baseline(self, repo: str) -> "dict[str, str]":
        if repo not in self.baselines:
            self.baselines[repo] = self.run(repo, [])
        return self.baselines[repo]


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
          capsys: pytest.CaptureFixture[str]):
    for name in ("CONFIG", "CACHE", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    for backend in ("RUST_ANALYZER", "SCIP_PYTHON", "SCIP_TYPESCRIPT", "SCIP_GO", "SCIP_JAVA"):
        monkeypatch.setenv(f"HYPERGUMBO_{backend}", "0")
    _forget()
    yield _World(tmp_path, capsys)
    _forget()


def test_the_repositories_start_at_every_level(world: _World) -> None:
    """Room to move: a claim that starts ``confirmed`` cannot show a move
    toward it, so the levels below it are all there to start from."""
    seen = {verdict for repo in REPOS for verdict in world.baseline(repo).values()}
    assert seen == set(ORDER)


@settings(max_examples=25, deadline=None,
          suppress_health_check=[HealthCheck.too_slow,
                                 HealthCheck.function_scoped_fixture])
@given(repo=st.sampled_from(sorted(REPOS)),
       rows=st.lists(st.sampled_from(POOL), min_size=1, max_size=6, unique=True))
def test_no_community_rows_make_a_verdict_cleaner(
        world: _World, repo: str, rows: "list[tuple[str, str]]") -> None:
    before = world.baseline(repo)
    after = world.run(repo, rows)
    cleaner = {claim: (before[claim], after[claim]) for claim in before
               if ORDER[after[claim]] > ORDER[before[claim]]}
    assert not cleaner, (repo, rows)


@pytest.mark.parametrize("family", FAMILIES)
def test_every_row_of_a_family_at_once_makes_no_verdict_cleaner(
        world: _World, family: str) -> None:
    """The draw above takes six rows at most; this takes a family whole, on
    every repository."""
    rows = [row for row in POOL if row[0] == family]
    for repo in sorted(REPOS):
        before, after = world.baseline(repo), world.run(repo, rows)
        assert all(ORDER[after[c]] <= ORDER[before[c]] for c in before), (repo, family)


class TestTheControl:
    """The same rows, vouched for, do clean a verdict: the property can fail."""

    def test_a_signature_of_the_users_own(self, world: _World) -> None:
        row = ("library_signatures", "language: python\nsignatures:\n  copy.copy: io.StringIO\n")
        assert world.baseline("copied")["nowrite"] == "confirmed_with_caveats"
        assert world.run("copied", [row], community=False)["nowrite"] == "confirmed"
        assert world.run("copied", [row])["nowrite"] == "confirmed_with_caveats"

    def test_a_sanitizer_of_the_users_own(self, world: _World) -> None:
        row = ("taint_sanitizers", (
            "transforms:\n  - input_taint: key_material\n    output_taint: ciphertext\n"
            "    functions:\n      python: [zzlib.wrap]\n"))
        assert world.baseline("flow")["flow"] == "violated"
        assert world.run("flow", [row], community=False)["flow"] == "inconclusive"
        assert world.run("flow", [row])["flow"] == "violated"

    def test_an_io_row_of_the_users_own(self, world: _World) -> None:
        rows = [("io_primitives", (
            "language: python\nlogging:\n  - module: zzlib\n    functions: [push, dial]\n")),
            ("library_signatures", "language: python\nsignatures:\n  zzlib.dial: zzlib.Conn\n"),
            ("io_primitives", (
                "language: python\nlogging:\n  - module: zzlib.Conn\n    methods: [push]\n"))]
        assert world.baseline("library")["nosend"] == "inconclusive"
        assert ORDER[world.run("library", rows, community=False)["nosend"]] > ORDER["inconclusive"]
        assert world.run("library", rows)["nosend"] == "inconclusive"
