# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Solidity name two files declare: the file's imports choose, else nothing does.

``_ScopeIndex.in_run`` reads a bare name across the run through the shared
lookup (ADR-0064). One declaration binds it; several are chosen among by the
file's imports of that name when they reach exactly one, else the call is
unresolved (no edge to either declaration), never the one registered last.
The same rule picks a contract named in two files (a base, an override's
parent, a typed receiver). Each case writes the decoy file both before and
after the right one (``a_`` / ``z_``), so an answer that follows read order
fails one of the two.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_extended1.solidity import analyze_solidity

_HEAD = "// SPDX-License-Identifier: MIT\npragma solidity ^0.8.0;\n"


def _run(repo: Path, files: dict[str, str]):
    for name, text in files.items():
        (repo / name).write_text(_HEAD + text, encoding="utf-8")
    return analyze_solidity(repo)


def _helpers(decoy: str) -> dict[str, str]:
    return {
        "util.sol": "function helper() pure returns (uint) { return 1; }\n",
        f"{decoy}decoy.sol": "function helper() pure returns (uint) { return 2; }\n",
    }


def _call_of(result, caller: str):
    by_id = {s.id: s for s in result.symbols}
    (edge,) = [
        e for e in result.edges
        if e.edge_type == "calls" and e.src in by_id and by_id[e.src].name == caller
    ]
    return edge, by_id.get(edge.dst)


@pytest.mark.parametrize("decoy", ["a_", "z_"])
@pytest.mark.parametrize("directive", [
    'import "./util.sol";',
    'import {helper} from "./util.sol";',
])
def test_an_import_of_the_name_chooses(tmp_path: Path, decoy: str, directive: str) -> None:
    result = _run(tmp_path, {
        **_helpers(decoy),
        "main.sol": f"{directive}\nfunction run() pure returns (uint) {{ return helper(); }}\n",
    })
    edge, target = _call_of(result, "run")
    assert target is not None and target.path == "util.sol"
    assert edge.resolved_by == "import"


@pytest.mark.parametrize("decoy", ["a_", "z_"])
@pytest.mark.parametrize("directive", [
    "",
    'import "./util.sol" as U;',
    'import * as U from "./util.sol";',
    'import {helper as h} from "./util.sol";',
])
def test_with_no_import_of_the_name_the_tie_is_unresolved(
    tmp_path: Path, decoy: str, directive: str,
) -> None:
    """A namespace import and a renamed one bring no bare ``helper`` in."""
    result = _run(tmp_path, {
        **_helpers(decoy),
        "main.sol": f"{directive}\nfunction run() pure returns (uint) {{ return helper(); }}\n",
    })
    edge, target = _call_of(result, "run")
    assert target is None
    assert ":unresolved" in edge.dst
    assert edge.resolved_by is None


def test_a_relative_import_resolves_against_the_importing_file(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "lib").mkdir()
    result = _run(tmp_path, {
        "src/util.sol": "function helper() pure returns (uint) { return 1; }\n",
        "lib/util.sol": "function helper() pure returns (uint) { return 2; }\n",
        "src/main.sol": 'import "../lib/util.sol";\n'
                        "function run() pure returns (uint) { return helper(); }\n",
    })
    edge, target = _call_of(result, "run")
    assert target is not None and target.path == "lib/util.sol"
    assert edge.resolved_by == "import"


@pytest.mark.parametrize("decoy", ["a_", "z_"])
def test_a_contract_named_in_two_files_is_chosen_by_import(tmp_path: Path, decoy: str) -> None:
    """The base of ``is``, the parent of an override and a typed receiver's
    contract: the imported one, else none."""
    base = "contract Base {{ function f() public virtual returns (uint) {{ return {n}; }} }}\n"
    child = (
        "contract Child is Base {\n"
        "    function f() public override returns (uint) { return 0; }\n"
        "    function g(Base b) public returns (uint) { return b.f(); }\n"
        "}\n"
    )
    result = _run(tmp_path, {
        "base.sol": base.format(n=1),
        f"{decoy}decoy.sol": base.format(n=2),
        "child.sol": 'import "./base.sol";\n' + child,
        "orphan.sol": child.replace("Child", "Orphan"),
    })
    by_id = {s.id: s for s in result.symbols}

    def targets(src_path: str, edge_type: str) -> set[str]:
        return {
            by_id[e.dst].path for e in result.edges
            if e.edge_type == edge_type and e.src in by_id and e.dst in by_id
            and by_id[e.src].path == src_path
        }

    assert targets("child.sol", "inherits") == {"base.sol"}
    assert targets("child.sol", "overrides") == {"base.sol"}
    assert targets("child.sol", "calls") == {"base.sol"}
    # No import says which Base: no inherits, override or typed call edge.
    assert targets("orphan.sol", "inherits") == set()
    assert targets("orphan.sol", "overrides") == set()
    assert targets("orphan.sol", "calls") == set()


def test_one_declaration_binds_without_an_import(tmp_path: Path) -> None:
    """The imports are evidence for a tie only: a name one file declares
    binds although this file imports only another file (which may import it)."""
    result = _run(tmp_path, {
        "util.sol": "function helper() pure returns (uint) { return 1; }\n",
        "other.sol": 'import "./util.sol";\n',
        "main.sol": 'import "./other.sol";\n'
                    "function run() pure returns (uint) { return helper(); }\n",
    })
    edge, target = _call_of(result, "run")
    assert target is not None and target.path == "util.sol"
    assert edge.resolved_by == "name"
