# SPDX-License-Identifier: AGPL-3.0-or-later
"""``resolved_by`` on OCaml's call edges (audit 0030, WI-hirol).

``A.run``, with ``A`` a structure of the caller's file, is ``qualified``; a
bare name of another file that the caller's file does not open is no bind
of the analyzer's (ADR-0064): a stub, like a library call, and neither
carries a mark.
"""
from pathlib import Path

from hypergumbo_lang_common.ocaml import analyze_ocaml


def test_ocaml_routes(tmp_path: Path) -> None:
    (tmp_path / "util.ml").write_text("let helper x = x\n")
    (tmp_path / "main.ml").write_text(
        "module A = struct\n  let run x = x\nend\n\n"
        "let go y = A.run y\nlet bare y = helper y\nlet ext y = List.length y\n"
    )
    calls = {
        e.src.split(":")[-2]: e for e in analyze_ocaml(tmp_path).edges
        if e.edge_type == "calls"
    }
    assert calls["go"].dst.endswith(":A.run:function")
    assert calls["go"].meta["resolved_by"] == "qualified"
    assert calls["bare"].dst == "ocaml:external:0-0:helper:unresolved"
    assert not calls["bare"].is_resolved and "resolved_by" not in calls["bare"].meta
    assert calls["ext"].dst == "ocaml:List:0-0:length:unresolved"
    assert "resolved_by" not in calls["ext"].meta
