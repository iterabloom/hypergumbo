# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Go attribute read is anchored on the declaration that CONTAINS it (WI-pimun).

``module_attr_ref`` edges (``os.Args``, ``http.StatusNotFound``) take as their
src the narrowest callable whose span holds the read (INV-fafol), else the
file. The candidates were the file's NAME-keyed symbol table, where a method
registers under its short name too -- so a function ``F`` and a method
``(t T) F`` in one file left only the method, and every read inside the
FUNCTION had no containing span and fell back to the FILE. The I/O-boundary
chain built on that edge named the file, not the function (cosign
``pkg/oci/remote/index.go``: ``SignedImageIndex`` the function beside
``index.SignedImageIndex`` the method). The calls in the same body were
already right: they are found by position (INV-midag).

Controls: the method's own read stays on the method, and a package-level
``const`` -- which no callable contains -- stays on the file, which is the
genuine top-level case and correct.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.go import analyze_go

_SRC = """package main

import (
\t"net/http"
\t"os"
\t"time"
)

const DefaultTimeout = 3 * time.Minute

type index struct{}

func SignedImageIndex(code int) bool {
\treturn code == http.StatusNotFound
}

func (i *index) SignedImageIndex() []string {
\treturn os.Args
}

func main() { _ = SignedImageIndex(0) }
"""


def _attr_srcs(tmp_path: Path) -> dict[str, str]:
    """``{attribute qualified name: src symbol id}`` over the file's reads."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "go.mod").write_text("module example.com/fx\n\ngo 1.21\n")
    (repo / "main.go").write_text(_SRC)
    result = analyze_go(repo)
    out = {
        e.dst.split(":")[-2]: e.src
        for e in result.edges if e.edge_type == "module_attr_ref"
    }
    # Reach first: all three reads are emitted.
    assert set(out) >= {
        "net/http.StatusNotFound", "os.Args", "time.Minute",
    }, out
    return out


def test_a_read_in_a_function_shadowed_by_a_same_named_method_is_the_functions(
    tmp_path: Path,
) -> None:
    src = _attr_srcs(tmp_path)["net/http.StatusNotFound"]
    assert src.endswith(":SignedImageIndex:function"), src


def test_the_methods_own_read_stays_on_the_method(tmp_path: Path) -> None:
    src = _attr_srcs(tmp_path)["os.Args"]
    assert src.endswith(":index.SignedImageIndex:method"), src


def test_a_package_level_const_read_stays_on_the_file(tmp_path: Path) -> None:
    src = _attr_srcs(tmp_path)["time.Minute"]
    assert src.endswith(":file:file"), src
