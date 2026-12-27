# SPDX-License-Identifier: AGPL-3.0-or-later
"""The numbers and lists in ``docs/ARCHITECTURE.md`` measure what they say.

Each count must be computed from the thing its label names, which is easy to
get subtly wrong:

- the analyzer count is modules that register an analyzer, not every module
  in the language packages plus core's ``analyze/`` infrastructure;
- the always-loaded pattern count is
  ``framework_patterns._CONVENTION_PATTERN_IDS``, not the YAML files carrying
  ``language: multi``;
- Key Abstractions lists declared dataclass fields, not wrapped docstring
  lines split on ``word:``;
- Most-Connected Symbols ranks the project's own non-test symbols, not
  builtins (``len``, ``str``), and does not count test call sites;
- the linker how-to's example is runnable Python with its indentation kept;
- ``--check`` recomputes the source-tree counts, so a wrong count cannot pass
  on commit distance alone.

Each test pins the measured property, not a snapshot of today's number.
"""

from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
CORE_SRC = REPO_ROOT / "packages" / "hypergumbo-core" / "src" / "hypergumbo_core"


@pytest.fixture(scope="module")
def mod():
    script_path = REPO_ROOT / "scripts" / "generate-architecture"
    loader = importlib.machinery.SourceFileLoader(
        "generate_architecture_accuracy_under_test", str(script_path),
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def _decorated_modules(package_dir: Path, decorator: str) -> int:
    return sum(
        1 for f in package_dir.rglob("*.py")
        if re.search(rf"^@{decorator}\b", f.read_text(encoding="utf-8"), re.M)
    )


def test_analyzer_counts_are_registered_analyzers(mod):
    counts = mod.count_registered_analyzers()

    for short, pkg in [
        ("mainstream", "hypergumbo-lang-mainstream"),
        ("common", "hypergumbo-lang-common"),
        ("extended1", "hypergumbo-lang-extended1"),
        ("rust_analyzer", "hypergumbo-lang-rust-analyzer"),
        ("scip_python", "hypergumbo-lang-scip-python"),
        ("scip_typescript", "hypergumbo-lang-scip-typescript"),
        ("scip_java", "hypergumbo-lang-scip-java"),
        ("scip_go", "hypergumbo-lang-scip-go"),
    ]:
        expected = _decorated_modules(REPO_ROOT / "packages" / pkg / "src", "register_analyzer")
        assert expected > 0, pkg  # reach: the package has analyzers to count
        assert counts[short] == expected, short


def test_convention_patterns_are_the_always_loaded_set(mod):
    tree = ast.parse((CORE_SRC / "framework_patterns.py").read_text(encoding="utf-8"))
    ids = next(
        ast.literal_eval(node.value) for node in ast.walk(tree)
        if isinstance(node, ast.AnnAssign)
        and getattr(node.target, "id", "") == "_CONVENTION_PATTERN_IDS"
    )
    yaml_files = list((CORE_SRC / "frameworks").glob("*.yaml"))

    total, convention, framework = mod.count_framework_patterns()

    assert total == len(yaml_files)
    assert convention == len(ids)
    assert framework == total - len(ids)


def test_ir_abstractions_list_each_dataclass_field_once(mod):
    text = mod.extract_ir_abstractions()
    tree = ast.parse((CORE_SRC / "ir.py").read_text(encoding="utf-8"))
    classes = {
        n.name: n for n in tree.body
        if isinstance(n, ast.ClassDef) and n.name in {"Span", "Symbol", "Edge", "AnalysisRun"}
    }
    sections = re.split(r"^### ", text, flags=re.M)

    for name, node in classes.items():
        fields = [
            s.target.id for s in node.body
            if isinstance(s, ast.AnnAssign) and isinstance(s.target, ast.Name)
            and not s.target.id.startswith("_")
        ]
        section = next(s for s in sections if s.startswith(f"{name} "))
        listed = re.findall(r"^- `([^`]+)`", section, flags=re.M)
        assert fields, name  # reach: the class declares fields
        assert listed == fields, name


def test_top_symbols_skip_builtins_and_test_code(mod):
    def node(i, kind="function", test=False, path="pkg/src/a.py"):
        return {"id": i, "name": i, "kind": kind, "path": path,
                "supply_chain": {"is_test_file": test}}

    analysis = {
        "nodes": [
            node("core"), node("helper"),
            node("len", kind="external_symbol", path="<external>"),
            node("test_x", test=True, path="pkg/tests/test_a.py"),
        ],
        "edges": (
            [{"src": "helper", "dst": "core"}]
            + [{"src": "helper", "dst": "len"}] * 50
            + [{"src": "test_x", "dst": "helper"}] * 50
        ),
    }

    names = [s["name"] for s in mod.get_top_symbols(analysis)]

    assert "core" in names  # reach: a production symbol with an in-edge ranks
    assert "len" not in names
    assert "test_x" not in names
    assert "helper" not in names  # its only in-edges come from test code


def test_linker_howto_is_runnable_python(mod):
    howto = mod.extract_linker_howto()
    code = re.search(r"```python\n(.*?)```", howto, re.S)

    assert code, "the how-to carries a code example"
    tree = ast.parse(code.group(1))
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    used = {n.func.id for n in ast.walk(tree)
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}
    assert {"LinkerActivation", "LinkerRequirement"} <= used
    assert used <= imported | {"link_ipc"}
    assert "all_linkers.py" in howto  # the side-effect import that registers it


def test_module_inventory_skips_private_directories(mod):
    names = [n for mods in mod.categorize_modules().values() for n, _ in mods]

    assert any(".scip." in n for n in names)  # reach: the scip package is scanned
    # Only the directory parts: a private *file* that registers a linker
    # (``linkers._third_party_bases``) and ``__main__`` are listed on purpose.
    assert not any(
        part.startswith("_") for n in names for part in n.split(".")[1:-1]
    )


def test_cli_bucket_names_only_modules_that_exist(mod):
    names = [n for n, _ in mod.categorize_modules()["CLI & I/O"]]
    by_name = {n.rsplit(".", 1)[1] for n in names if ".commands." not in n}

    assert set(mod.CLI_MODULE_NAMES) <= by_name
    assert by_name - set(mod.CLI_MODULE_NAMES) == {"cli_arguments", "cli_help", "cli_parser"}


def test_cli_bucket_holds_every_command_module(mod):
    """The command line is one bucket: ``cli``, its ``cli_*`` siblings and ``commands/``."""
    categories = mod.categorize_modules()
    commands = {n for n, _ in categories["CLI & I/O"] if ".commands." in n}

    on_disk = {
        f"hypergumbo_core.commands.{p.stem}"
        for p in (mod.REPO_ROOT / "packages/hypergumbo-core/src/hypergumbo_core/commands").glob("*.py")
        if p.stem != "__init__"
    }
    assert commands == on_disk and len(commands) > 20
    assert not [n for n, _ in categories["Core"] if ".commands." in n or ".cli_" in n]


def test_python_script_without_shebang_uses_its_docstring(mod, tmp_path):
    script = tmp_path / "helper_lib.py"
    script.write_text('"""Shared helpers for the schema generator."""\n', encoding="utf-8")

    assert mod._extract_script_description(script) == "Shared helpers for the schema generator."


def test_check_reports_a_stale_count(mod):
    expected = mod.cheap_count_lines()
    assert expected  # reach: there are counts to check
    doc = "\n".join(["# Architecture", *expected, "trailing prose"])
    assert mod.stale_count_lines(doc) == []

    first = expected[0]
    mutated = doc.replace(first, first.replace("**", "**9", 1), 1)
    assert mutated != doc

    assert mod.stale_count_lines(mutated) == [first]


def test_missing_package_root_fails_loudly(mod, monkeypatch, tmp_path):
    monkeypatch.setattr(mod, "REPO_ROOT", tmp_path)

    with pytest.raises(FileNotFoundError):
        mod.categorize_modules()


def test_the_self_analysis_skips_what_the_doc_never_reads(mod, monkeypatch, tmp_path):
    """The self-analysis ``hypergumbo run`` is nearly the whole cost of a
    regeneration, so it leaves out what reaches nothing the doc prints: the
    vendored tree-sitter grammars, which the C analyzer reads at length and
    ``--first-party-only`` then drops whole, and the side files (sketch
    previews, handler slices). Leaving them out keeps the same nodes and
    edges; the tests stay in, as the doc says. (history: WI-lutok)"""
    seen: list[list[str]] = []

    def fake_run(args: list[str], description: str) -> None:
        seen.append(args)
        Path(args[args.index("--out") + 1]).write_text('{"nodes": [], "edges": []}')

    (tmp_path / "packages").mkdir()
    monkeypatch.setattr(mod, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(mod, "run_command", fake_run)
    assert mod.run_hypergumbo_analysis() == {"nodes": [], "edges": []}
    (args,) = seen
    assert args[args.index("run") + 1] == str(tmp_path / "packages")
    assert "--first-party-only" in args  # the doc's stated scope
    assert "--no-sketch-fan-out" in args and "--no-handler-slices" in args
    assert args[args.index("-e") + 1] == "vendor"
    assert "tests" not in args  # the doc says "test code included"


def test_the_self_analysis_runs_the_tree_sitter_analyzers_alone(mod, monkeypatch, tmp_path):
    """A backend that is on by default when its binary is installed
    (scip-typescript) would make the doc's totals depend on the machine that
    regenerates it. ``--backend tree-sitter`` turns every such backend off."""
    seen: list[list[str]] = []

    def fake_run(args: list[str], description: str) -> None:
        seen.append(args)
        Path(args[args.index("--out") + 1]).write_text('{"nodes": [], "edges": []}')

    (tmp_path / "packages").mkdir()
    monkeypatch.setattr(mod, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(mod, "run_command", fake_run)
    mod.run_hypergumbo_analysis()
    (args,) = seen
    assert args[args.index("--backend") + 1] == "tree-sitter"

