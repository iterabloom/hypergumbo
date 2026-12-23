# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Objective-C analyzer shares both passes among forked workers and gives
the serial output: a file's analysis and its merged class parts come back
together, Pass 1.5 marks the parent's symbols before Pass 2 forks, an
Objective-C++ file's C++ reading (made in the parent) reaches its workers,
and a file that raises in either pass is recorded where a serial run records
it."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
import hypergumbo_lang_mainstream.objc as objc
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_mainstream.objc import ObjCAnalyzer

FILES = {
    "Shape.h": "#import <Foundation/Foundation.h>\n@interface Shape : NSObject\n"
               "@property (nonatomic) NSString *name;\n- (int)area;\n+ (Shape *)make;\n@end\n",
    "Shape.m": "#import \"Shape.h\"\n@interface Shape ()\n- (void)grow;\n@end\n"
               "@interface Shape (Extra)\n- (void)more;\n@end\n"
               "@implementation Shape\n- (int)area { [self grow]; return 1; }\n"
               "- (void)grow {}\n+ (Shape *)make { return [[Shape alloc] init]; }\n@end\n"
               "@implementation Shape (Extra)\n- (void)more { [self.name length]; }\n@end\n",
    "Square.m": "#import \"Shape.h\"\n@interface Square : Shape\n@end\n"
                "@implementation Square\n- (void)viewDidLoad { Shape *s = [Shape make]; [s area]; }\n@end\n",
    "View.mm": "#import \"Shape.h\"\nclass Helper { public: static int Compute(int a); };\n"
               "int Helper::Compute(int a) { return a; }\n"
               "static void Free() { [NSApp terminate:nil]; }\n"
               "@interface View : NSObject\n@end\n"
               "@implementation View\n- (void)draw { Helper::Compute(2); [self draw]; }\n@end\n",
    "BrokenSymbols.m": "@interface BrokenSymbols : NSObject\n@end\n",
    "BrokenEdges.m": "@implementation BrokenEdges\n- (void)f { [self f]; }\n@end\n",
}


def test_forked_passes_give_the_serial_output_and_record_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FILES.items():
        (tmp_path / rel).write_text(text)
    real_symbols, real_edges = objc._extract_symbols_from_file, objc._extract_edges_from_file

    def symbols(file_path, *rest, **kw):  # type: ignore[no-untyped-def]
        if file_path.name == "BrokenSymbols.m":
            raise RuntimeError("broken symbols")
        return real_symbols(file_path, *rest, **kw)

    def edges(file_path, *rest, **kw):  # type: ignore[no-untyped-def]
        if file_path.name == "BrokenEdges.m":
            raise RuntimeError("broken edges")
        return real_edges(file_path, *rest, **kw)

    monkeypatch.setattr(objc, "_extract_symbols_from_file", symbols)
    monkeypatch.setattr(objc, "_extract_edges_from_file", edges)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setattr(forked_workers, "stats", {"workers": 0, "failed": 0})
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = ObjCAnalyzer().analyze(tmp_path)
    serial = output_of(result)
    assert sorted(
        f["path"] for f in result.run.failed_files if "broken" in f["reason"]
    ) == ["BrokenEdges.m", "BrokenSymbols.m"]
    # Pass 1.5's mark, the merged class parts' containment and the
    # Objective-C++ file's C++ call all reach the output.
    assert any("parent_base_classes" in s for s in serial["symbols"])
    assert any('"enclosing_scope"' in e for e in serial["edges"])
    assert any("Compute" in e and '"calls"' in e for e in serial["edges"])
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        forked = ObjCAnalyzer().analyze(tmp_path)
        assert output_of(forked) == serial
        assert (forked.run.files_analyzed, forked.run.files_skipped) == (
            result.run.files_analyzed, result.run.files_skipped,
        )
    assert forked_workers.stats["workers"] >= 8 and forked_workers.stats["failed"] == 0
