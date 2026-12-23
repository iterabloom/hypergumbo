# SPDX-License-Identifier: AGPL-3.0-or-later
"""Verilog, VHDL and Ada give the same output with their passes run in
forked workers as in one process: the Verilog and VHDL run records merge in
file order. The forked runs here are in this process, so the merges are
measured; a worker's fresh record is checked directly."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_extended1.ada import AdaAnalyzer
from hypergumbo_lang_extended1.verilog import VerilogAnalyzer
from hypergumbo_lang_extended1.vhdl import VhdlAnalyzer

FIXTURES: dict[type, dict[str, str]] = {
    VerilogAnalyzer: {
        "rtl/pkg.sv": "package util_pkg;\n  function automatic int twice(int x); return 2 * x; endfunction\n"
                      "endpackage\n",
        "rtl/chk.sv": "checker my_chk(input logic a); endchecker\n",
        "rtl/top.sv": "module top(input logic clk);\n  import util_pkg::*;\n"
                      "  int y;\n  always_ff @(posedge clk) y <= util_pkg::twice(y);\n"
                      "  my_chk c(.a(clk));\nendmodule\n",
        "rtl/top2.sv": "module top2;\n  initial $display(util_pkg::twice(1));\nendmodule\n",
    },
    VhdlAnalyzer: {
        "src/util_pkg.vhd": "package util_pkg is\n  function twice(x : integer) return integer;\n"
                            "end package;\npackage body util_pkg is\n"
                            "  function twice(x : integer) return integer is\n  begin\n"
                            "    return 2 * x;\n  end function;\nend package body;\n",
        "src/top.vhd": "library work;\nuse work.util_pkg.all;\nentity top is\nend entity;\n",
        "src/top_rtl.vhd": "architecture rtl of top is\n  signal y : integer := 0;\nbegin\n"
                           "  y <= twice(y);\nend architecture;\n",
    },
    AdaAnalyzer: {
        "src/util.ads": "package Util is\n   function Twice (X : Integer) return Integer;\nend Util;\n",
        "src/util.adb": "package body Util is\n   function Twice (X : Integer) return Integer is\n"
                        "   begin\n      return 2 * X;\n   end Twice;\nend Util;\n",
        "src/main.adb": "with Util;\nprocedure Main is\n   Y : Integer := Util.Twice (2);\n"
                        "begin\n   null;\nend Main;\n",
    },
}


@pytest.mark.parametrize("cls", list(FIXTURES), ids=lambda c: c.__name__)
def test_forked_passes_give_the_serial_output(
    cls: type, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FIXTURES[cls].items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setattr(forked_workers, "stats", {"workers": 0, "failed": 0})
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    serial = output_of(cls().analyze(tmp_path))
    assert serial["edges"]
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert output_of(cls().analyze(tmp_path)) == serial
    assert forked_workers.stats["workers"] >= 4 and forked_workers.stats["failed"] == 0


def test_a_worker_starts_from_an_empty_record_on_self() -> None:
    verilog = VerilogAnalyzer()
    record = verilog.fresh_pass1_state()
    assert record is verilog._record and not record.other_units and not record.scoped_callables
    vhdl = VhdlAnalyzer()
    record_vhdl = vhdl.fresh_pass1_state()
    assert record_vhdl is vhdl._record and not record_vhdl.profiles
