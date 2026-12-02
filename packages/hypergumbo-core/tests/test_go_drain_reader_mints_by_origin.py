# SPDX-License-Identifier: AGPL-3.0-or-later
"""Go's reader drains mint by their reader's origin (WI-mamar).

``io.ReadAll`` / ``io.ReadFull`` / ``io.Copy`` (and ``ioutil.ReadAll``) were ONE
fixed ``fs_read`` row each, and ``fs_read`` mints no ``untrusted_input`` source.
So ``io.ReadAll(resp.Body)`` -- the Go idiom for reading an HTTP response --
and ``io.ReadAll`` over a child's ``cmd.StdoutPipe()`` crossed nothing a claim
could see, while ``bufio.NewReader`` over the same readers did (WI-lipis):
``_target_kind_discriminated_keys`` narrows only a primitive declared under two
or more read boundaries.

Now each drain is declared under ``fs_read``, ``ipc_recv`` and ``net_recv``;
go.py stamps the reader's origin (pinned in the mainstream package,
``test_go_drain_reader_origin.py``) and both consumers -- the classifier and
the taint derivation -- select the twin from it. An UNSTAMPED drain abstains
to ``fs_read``, which is what every drain classified as before, so the change
adds sources only where an origin is proven.

The end-to-end class runs the shipped ``verify-claims`` over the item's own
acceptance shapes: a pipe and a network body mint, a file and an in-memory
reader stay silent.
"""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

import pytest

from hypergumbo_core import taint as T
from hypergumbo_core.cli import main
from hypergumbo_core.io_boundary import load_catalog

_CAT_DIR = Path(T.__file__).parent / "io_primitives"

_DRAINS = [
    ("io", "ReadAll"), ("io", "ReadFull"), ("io", "Copy"), ("io/ioutil", "ReadAll"),
]


@pytest.fixture(scope="module")
def derived():
    return T._derive_auto_imports_from_io_primitives(_CAT_DIR)


def _source(derived, dst: str, kinds=()) -> "str | None":
    sources, _sinks, ambiguous = derived
    index = T._build_callee_index(sources["go"])
    hit = T._match_propagation_entry(
        index, dst, ambiguous.get("go", frozenset()), "function",
        is_resolved=False, language="go", io_target_kinds=tuple(kinds),
    )
    return None if hit is None else hit.source_boundary


class TestTheRows:
    @pytest.mark.parametrize("module,name", _DRAINS)
    def test_each_drain_is_declared_under_the_three_read_boundaries(
        self, module: str, name: str,
    ) -> None:
        rows = [
            p for p in load_catalog("go").primitives
            if p.module == module and p.name == name
        ]
        assert {r.boundary for r in rows} == {"fs_read", "ipc_recv", "net_recv"}
        assert rows[0].boundary == "fs_read"
        assert {r.abstains_to for r in rows} == {"fs_read"}

    def test_the_other_ioutil_reads_stay_fixed_file_reads(self) -> None:
        """Control: ``ioutil.ReadFile`` names a path, so it is not a drain."""
        rows = [
            p for p in load_catalog("go").primitives
            if p.module == "io/ioutil" and p.name == "ReadFile"
        ]
        assert [(r.boundary, r.boundary_ruling) for r in rows] == [("fs_read", None)]


class TestTheTaintDerivation:
    @pytest.mark.parametrize("module,name", _DRAINS)
    def test_a_pipe_or_stdin_mints_an_ipc_receive(
        self, derived, module: str, name: str,
    ) -> None:
        dst = f"go:{module}:0-0:{name}:unresolved"
        assert _source(derived, dst, ["pipe"]) == "ipc_recv"
        assert _source(derived, dst, ["std_stream"]) == "ipc_recv"

    @pytest.mark.parametrize("module,name", _DRAINS)
    def test_a_network_stream_mints_a_network_receive(
        self, derived, module: str, name: str,
    ) -> None:
        dst = f"go:{module}:0-0:{name}:unresolved"
        assert _source(derived, dst, ["net_stream"]) == "net_recv"

    @pytest.mark.parametrize("module,name", _DRAINS)
    def test_a_file_or_no_stamp_mints_nothing(
        self, derived, module: str, name: str,
    ) -> None:
        """Control: today's answer, kept for the unproven and the file read."""
        dst = f"go:{module}:0-0:{name}:unresolved"
        assert _source(derived, dst, ["host_path"]) is None
        assert _source(derived, dst) is None

    def test_disagreeing_sites_fall_back_to_the_file_read(self, derived) -> None:
        assert _source(
            derived, "go:io:0-0:ReadAll:unresolved", ["pipe", "host_path"],
        ) is None


_CLAIMS = """claims:
  - id: untrusted-no-host-fs
    text: Untrusted input never reaches the filesystem.
    constraint:
      taint_flow:
        source_taint: untrusted_input
        prohibited_sink_zone: host_fs
"""

_GOMOD = "module example.com/d\n\ngo 1.21\n"
_HEAD = (
    "package main\n\n"
    "import (\n\t\"io\"\n\t\"net/http\"\n\t\"os\"\n\t\"os/exec\"\n"
    "\t\"strings\"\n)\n\n"
    "var _ = http.Get\nvar _ = exec.Command\nvar _ = strings.NewReader\n\n"
)
_FROM_PIPE = (
    "func fromPipe() {\n"
    "\tcmd := exec.Command(\"cat\")\n"
    "\tout, _ := cmd.StdoutPipe()\n"
    "\tb, _ := io.ReadAll(out)\n"
    "\tos.WriteFile(\"/tmp/c\", b, 0644)\n"
    "}\n"
)
_FROM_NET = (
    "func fromNet(u string) {\n"
    "\tresp, _ := http.Get(u)\n"
    "\tb, _ := io.ReadAll(resp.Body)\n"
    "\tos.WriteFile(\"/tmp/e\", b, 0644)\n"
    "}\n"
)
_FROM_FILE = (
    "func fromFile(p string) {\n"
    "\tf, _ := os.Open(p)\n"
    "\tb, _ := io.ReadAll(f)\n"
    "\tos.WriteFile(\"/tmp/a\", b, 0644)\n"
    "}\n"
)
_FROM_MEM = (
    "func fromMem(s string) {\n"
    "\tb, _ := io.ReadAll(strings.NewReader(s))\n"
    "\tos.WriteFile(\"/tmp/d\", b, 0644)\n"
    "}\n"
)


def _verdict(tmp_path: Path, body: str, monkeypatch: pytest.MonkeyPatch) -> dict:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "go.mod").write_text(_GOMOD)
    (repo / "main.go").write_text(_HEAD + body)
    claims = tmp_path / "claims.yaml"
    claims.write_text(_CLAIMS)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
        main(["verify-claims", str(repo), "--claims", str(claims),
              "--format", "json"])
    (verdict,) = json.loads(buf.getvalue())["verdicts"]
    return verdict


def _origins(verdict: dict) -> dict[str, set[str]]:
    """``{enclosing function name: {source boundary}}`` over the evidence."""
    out: dict[str, set[str]] = {}
    for e in verdict.get("evidence", []):
        fn = e["source_symbol"].split(":")[-2]
        out.setdefault(fn, set()).add(e["source_boundary"])
    return out


class TestTheItemsAcceptanceShapes:
    def test_all_four_shapes_in_one_file(self, tmp_path, monkeypatch) -> None:
        verdict = _verdict(
            tmp_path, _FROM_PIPE + _FROM_NET + _FROM_FILE + _FROM_MEM, monkeypatch,
        )
        assert verdict["verdict"] == "violated", verdict["details"]
        origins = _origins(verdict)
        assert origins.get("fromPipe") == {"ipc_recv"}, origins
        assert origins.get("fromNet") == {"net_recv"}, origins
        assert "fromFile" not in origins, origins
        assert "fromMem" not in origins, origins

    def test_the_silent_shapes_alone_violate_nothing(
        self, tmp_path, monkeypatch,
    ) -> None:
        """Control: a file and an in-memory reader, with no minting shape beside them."""
        verdict = _verdict(tmp_path, _FROM_FILE + _FROM_MEM, monkeypatch)
        assert verdict["verdict"] != "violated", verdict["evidence"]
