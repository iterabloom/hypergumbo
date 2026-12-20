# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Swift analyzer gives the same output with its passes run in forked
workers as in one process: each worker's Pass-1 tables (the files' modules
among them) merge in file order, the extensions are joined to their types
once in this process, and each file's Pass-2 effects (its import table, its
route symbols) come back to the run."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_mainstream.swift import SwiftAnalyzer, _SwiftModules

FILES = {
    "Package.swift": (
        'let package = Package(name: "App", targets: [\n'
        '    .target(name: "Core"),\n'
        '    .executableTarget(name: "Server", dependencies: ["Core"]),\n'
        "])\n"
    ),
    "Sources/Core/Header.swift": (
        "public struct Header<Value> {\n"
        "    public let name: String\n"
        "    public init(name: String) { self.name = name }\n"
        "}\n"
        "public typealias Headers = [Header<String>]\n"
    ),
    "Sources/Core/Header+Codable.swift": (
        "extension Header: Equatable {\n"
        "    public static func == (a: Header, b: Header) -> Bool { a.name == b.name }\n"
        "}\n"
    ),
    "Sources/Server/routes.swift": (
        "import Vapor\nimport Core\n"
        "func routes(_ app: Application) throws {\n"
        '    app.get("hello") { req in "hi" }\n'
        '    app.post("headers", use: makeHeader)\n'
        "}\n"
        'func makeHeader(req: Request) -> String { Header<String>(name: "x").name }\n'
    ),
    "Sources/Server/main.swift": (
        "import Vapor\nlet app = Application()\ntry routes(app)\n"
        "func local() { struct Inner { init() {} }; _ = Inner() }\n"
    ),
}


def test_forked_passes_give_the_serial_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setattr(forked_workers, "stats", {"workers": 0, "failed": 0})
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    serial = output_of(SwiftAnalyzer().analyze(tmp_path))
    # The extension's conformance reaches the type in another file, and the
    # route symbols and import tables are in the result.
    assert any('"Equatable"' in s and "Header:struct" in s for s in serial["symbols"])
    assert any('"name": "GET /hello"' in s for s in serial["symbols"])
    assert len(serial["import_scopes"]) == len(FILES)
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert output_of(SwiftAnalyzer().analyze(tmp_path)) == serial
    assert forked_workers.stats["workers"] >= 4 and forked_workers.stats["failed"] == 0


def test_pass1_state_merges_in_file_order(tmp_path: Path) -> None:
    analyzer = SwiftAnalyzer()
    # Outside analyze() there is no module finder: only the tables merge.
    state = analyzer.fresh_pass1_state()
    state.file_imports["a.swift"] = {"Core"}
    state.typealiases.add("A")
    analyzer.merge_pass1_state(state._replace(file_imports={"b.swift": set()}))
    assert list(analyzer._file_imports) == ["a.swift", "b.swift"]
    assert analyzer._typealiases == {"A"}
    # With one, each file's module and rule join the run's, in order.
    analyzer._modules = _SwiftModules(tmp_path)
    analyzer._modules.module_of["a.swift"] = ""
    worker = analyzer.fresh_pass1_state()
    assert analyzer._modules.module_of == {}
    worker.module_of["b.swift"], worker.rule_of["b.swift"] = "Core", "swiftpm_layout"
    analyzer._modules.module_of, analyzer._modules.rule_of = {"a.swift": ""}, {"a.swift": "unnamed"}
    analyzer.merge_pass1_state(worker)
    assert list(analyzer._modules.module_of.items()) == [("a.swift", ""), ("b.swift", "Core")]
    assert analyzer._modules.rule_of == {"a.swift": "unnamed", "b.swift": "swiftpm_layout"}


def test_usage_contexts_outside_pass2_keep_their_route_symbols(tmp_path: Path) -> None:
    import tree_sitter
    import tree_sitter_swift

    source = b'import Vapor\nfunc routes(_ app: Application) { app.get("x") { req in "y" } }\n'
    tree = tree_sitter.Parser(tree_sitter.Language(tree_sitter_swift.language())).parse(source)
    analyzer = SwiftAnalyzer()
    contexts = analyzer.extract_usage_contexts_from_file(tree, source, tmp_path / "r.swift", {})
    assert contexts
    assert len(analyzer._pending_route_symbols) == len(contexts)
