# SPDX-License-Identifier: AGPL-3.0-or-later
"""``resolved_by`` on R's call edges (audit 0030, WI-hirol; ADR-0064).

The analyzer marks the binds it makes by the rule that scoped them: a
function of the caller's own file is ``same_file``, one of the caller's
package ``R/`` directory ``same_module``, one defined in an enclosing
function ``lexical_scope``. Every other call is an unresolved stub with no
mark; the shared pass marks what it binds through the file's table.

``pkga::helper`` is no longer bound by the resolver's suffix match (the
dotted name ``a.helper`` split at its dot, with the package matched as a
substring of a path): ``.`` is a character of an R name, and ``pkga`` declares
no ``helper``. ``plain`` was ``name`` (looked up among everything); it is
the caller's own file's.
"""
from pathlib import Path

from hypergumbo_lang_common.r_lang import analyze_r_files


def test_r_routes(tmp_path: Path) -> None:
    (tmp_path / "pkga" / "R").mkdir(parents=True)
    (tmp_path / "pkgb" / "R").mkdir(parents=True)
    (tmp_path / "pkga" / "R" / "a.R").write_text("a.helper <- function(x) x\n")
    (tmp_path / "pkgb" / "R" / "b.R").write_text(
        "b.helper <- function(x) x\nplain <- function(x) x\n"
        "caller <- function(y) {\n  pkga::helper(y)\n  stats::median(y)\n"
        "  plain(y)\n  print(y)\n"
        "  inner <- function() 1\n  inner()\n}\n"
    )
    (tmp_path / "pkgb" / "R" / "c.R").write_text("c2 <- function() plain(1)\n")
    (tmp_path / "pkgb" / "DESCRIPTION").write_text("Package: pkgb\n")
    edges = analyze_r_files(tmp_path).edges
    calls = {
        (e.meta or {}).get("callee_name") or e.dst.split(":")[-2]: e for e in edges
        if e.edge_type == "calls" and ":caller:" in e.src
    }
    assert calls["plain"].meta["resolved_by"] == "same_file"
    assert calls["inner"].meta["resolved_by"] == "lexical_scope"
    for missed in ("helper", "median", "print"):
        assert not calls[missed].is_resolved
        assert "resolved_by" not in (calls[missed].meta or {})
    sib = next(e for e in edges if e.edge_type == "calls" and ":c2:" in e.src)
    assert sib.meta["resolved_by"] == "same_module"
