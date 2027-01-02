# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo test-coverage``: which functions a survey's tests reach.

A static estimate; ``_test_coverage_caveats`` says what it misses per language.
With ``--coverage-report`` the estimate is set beside what a coverage report
says ran (:mod:`hypergumbo_core.coverage_report`).
"""
import argparse
import json
import sys
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ..coverage_report import (
    Comparison,
    CoverageReport,
    CoverageReportError,
    Observed,
    TestNames,
    compare,
    observe,
    read_coverage_report,
    same_test,
)
from ..ranking import STATIC_TEST_REACH_BLIND_SPOT
from ..schema import OBSERVED_EXECUTION_SCHEMA_VERSION, READ_VIEW_SCHEMA_VERSION
from .output import (
    _format_symbol_display_name,
    _print_output_summary,
    add_schema_envelope,
)
from .substrate import (
    _get_or_run_analysis,
    _load_command_substrate,
    _restores_declaration,
)


# Per-language test-coverage blind spots (WI-hular).
#
# `hypergumbo test-coverage` is a static analysis with high precision but
# limited recall: some tested functions are reported as untested (see
# _TEST_COVERAGE_RECALL_DISCLAIMER for the measured rate). The dispatch
# patterns below are the documented per-language sources of that
# recall gap. Surfacing them in the text output footer and the JSON
# ``caveats`` field (--help points to both) gives users a concrete reason to discount
# raw "untested" counts before acting on them.
_TEST_COVERAGE_PER_LANGUAGE_CAVEATS: dict[str, str] = {
    "java": (
        "Java: Spring MockMvc / Spring test runners and JUnit @ParameterizedTest "
        "providers dispatch through reflection and look like indirection from a "
        "static slice. Controllers exercised only via MockMvc may be reported "
        "untested."
    ),
    "kotlin": (
        "Kotlin: PSI visitor patterns (Detekt / Compiler plugin tests) drive "
        "production code via visitor-pattern reflection that is not visible to "
        "the static call graph. Visitor leaves may be reported untested."
    ),
    "go": (
        "Go: tests that drive code via YAML/JSON reflection (config-driven "
        "table tests, encoding/json round-trip) call deserialization handlers "
        "without a direct call edge. Reflective handlers may be reported "
        "untested."
    ),
    "scala": (
        "Scala: ScalaTest / Specs2 macro-expanded suites and Cats Effect "
        "test runners produce dispatch the static analyzer cannot see. "
        "Effects under IO/Resource may be reported untested."
    ),
    "ruby": (
        "Ruby: RSpec ``described_class`` and Rails fixtures dispatch via "
        "metaprogramming the static analyzer cannot see. Methods called only "
        "through stubbed-class indirection may be reported untested."
    ),
    "python": (
        "Python: pytest fixtures injected by name, ``parametrize`` / "
        "``mark.parametrize`` argument expansion, and patch.object decorators "
        "produce indirect dispatch the static analyzer may not trace. "
        "Fixture-only entry points may be reported untested."
    ),
    "javascript": (
        "JavaScript/Jest: ``describe.each`` / ``it.each``, dynamic "
        "``require``, and ESM tree-shaken re-exports break the static call "
        "graph. Indirect imports may be reported untested."
    ),
    "typescript": (
        "TypeScript/Jest: ``describe.each`` / ``it.each``, dynamic "
        "``require``, and ESM tree-shaken re-exports break the static call "
        "graph. Indirect imports may be reported untested."
    ),
    "csharp": (
        "C#: xUnit ``[Theory]`` / ``[MemberData]`` providers and Moq/NSubstitute "
        "proxy dispatch are reflection-based and invisible to the static call "
        "graph. Methods exercised only through mocks may be reported untested."
    ),
}

_TEST_COVERAGE_RECALL_DISCLAIMER = (
    "test-coverage uses static analysis only and does not execute code. "
    "Empirical false-negative rate ~20% across measured languages "
    "(UAT 2026-04-13, 4 languages, n=hundreds): the tool has high "
    "precision (when it says a function is tested, it is) but limited "
    "recall (some genuinely-tested functions appear in 'Cold Spots': "
    f"{STATIC_TEST_REACH_BLIND_SPOT}). Treat 'untested' as 'unreached by "
    "static call graph', not 'definitely untested'."
)


def _test_coverage_caveats(detected_languages: set[str]) -> dict[str, object]:
    """Return the recall disclaimer and per-language caveats applicable
    to the given detected languages.

    Languages without a documented blind spot are silently skipped so
    output stays focused (no empty caveat lines).
    """
    per_language: dict[str, str] = {}
    for lang in sorted(detected_languages):
        caveat = _TEST_COVERAGE_PER_LANGUAGE_CAVEATS.get(lang)
        if caveat:
            per_language[lang] = caveat
    return {
        "recall_disclaimer": _TEST_COVERAGE_RECALL_DISCLAIMER,
        "per_language": per_language,
    }


#: The comparison's groups in the order they are shown: the JSON key, the
#: :class:`Comparison` field, the line of the summary, and the heading of the
#: list for the two groups that hold a disagreement.
_COMPARED: tuple[tuple[str, str, Optional[str]], ...] = (
    ("both", "ran, and a test reaches them in the graph", None),
    ("ran_only", "ran, and no test reaches them in the graph",
     "Ran, but the graph has no way from a test to them (links it lacks)"),
    ("reached_only", "a test reaches them in the graph, and they did not run",
     "A test reaches them in the graph, but they did not run in this report"),
    ("neither", "neither", None),
    ("undecided", "the report cannot say", None),
    ("not_in_report", "not in the report", None),
)


def _report_usage_error(args: argparse.Namespace) -> Optional[str]:
    """What is wrong with the flags of the comparison, or None."""
    if getattr(args, "coverage_report", None) is None:
        return "--test needs --coverage-report FILE" if getattr(args, "test", None) is not None else None
    if args.min_tests is not None or args.max_tests is not None:
        return "--min-tests and --max-tests do not go with --coverage-report"
    return None


def _print_comparison(
    args: argparse.Namespace, report: CoverageReport, tests: Sequence[Mapping[str, Any]],
    targets: Mapping[str, Mapping[str, Any]], reached: Mapping[str, set[str]],
) -> Optional[str]:
    """Print the static answer beside the report's; or say why it cannot be done."""
    observed = observe(report, list(targets.values()))
    # In the order of the source: ``reached`` comes in no order.
    in_order = sorted(reached, key=lambda one: (
        targets[one]["path"], targets[one]["span"]["start_line"], one))
    names = TestNames(tests)
    graph_tests: Optional[list[str]] = None
    report_tests: Optional[list[str]] = None
    if args.test is not None:
        if not report.test_names:
            return ("this report does not say which test ran what, so --test has no answer. "
                    "With pytest: `pytest --cov --cov-context=test`, then "
                    "`coverage json --show-contexts`")
        graph_tests = names.all_of(args.test)
        report_tests = [name for name in report.test_names if same_test(args.test, name)]
        for where, found in (("survey", graph_tests), ("report", report_tests)):
            if not found:
                return f"no test of the {where} is named {args.test}"
    result = compare({one: reached[one] for one in in_order}, observed, names,
                     graph_tests=graph_tests, report_tests=report_tests)
    if args.format == "json":
        _print_comparison_json(args, report, result, observed, targets, reached)
    else:
        _print_comparison_text(args, report, result, observed, targets)
    return None


def _print_comparison_json(
    args: argparse.Namespace, report: CoverageReport, result: Comparison, observed: Observed,
    targets: Mapping[str, Mapping[str, Any]], reached: Mapping[str, set[str]],
) -> None:
    def entry(function: str) -> dict[str, Any]:
        node = targets[function]
        return {"id": function, "name": node["name"], "path": node["path"], "span": node["span"],
                "reached_by": sorted(reached[function]),
                "ran_by": sorted(observed.tests.get(function, ()))}

    print(json.dumps(add_schema_envelope(
        {"report": {"path": str(args.coverage_report), "tool": report.tool,
                    "names_tests": bool(report.test_names),
                    "functions_not_in_survey": observed.unmatched,
                    "tests_not_in_survey": result.unknown_tests},
         "test": args.test,
         "summary": {key: len(getattr(result, key)) for key, _, _ in _COMPARED},
         "pairs": {"ran": result.pairs_ran, "held_by_graph": result.pairs_held},
         **{key: [entry(one) for one in getattr(result, key)[:args.top]]
            for key, _, heading in _COMPARED if heading}},
        view="observed-execution", schema_version=OBSERVED_EXECUTION_SCHEMA_VERSION),
        indent=2, sort_keys=True))


def _print_comparison_text(
    args: argparse.Namespace, report: CoverageReport, result: Comparison, observed: Observed,
    targets: Mapping[str, Mapping[str, Any]],
) -> None:
    title = "What ran, beside what tests reach in the graph"
    print(f"{title}\n{'=' * len(title)}")
    print(f"Report: {args.coverage_report} ({report.tool})")
    if args.test is not None:
        print(f"Test: {args.test}")
    for key, line, _ in _COMPARED:
        print(f"  {len(getattr(result, key)):6}  {line}")
    if result.pairs_ran:
        print(f"Of {result.pairs_ran} pairs of a test and a function it ran, the graph holds "
              f"{result.pairs_held} ({100 * result.pairs_held / result.pairs_ran:.0f}%).")
    for count, what in ((observed.unmatched, "functions"), (result.unknown_tests, "tests")):
        if count:
            print(f"{count} {what} of the report are not in the survey: "
                  "left out, or the report is of another revision.")
    limit = args.top or 20
    for key, _, heading in _COMPARED:
        found = getattr(result, key)
        if not heading or not found:
            continue
        print(f"\n{heading}\n{'-' * len(heading)}")
        for function in found[:limit]:
            node = targets[function]
            by = sorted(observed.tests.get(function, ())) if key == "ran_only" else []
            print(f"  {node['path']}:{node['span']['start_line']}  {node['name']}()")
            if by:  # the test's file without its folders: the JSON has the whole name
                file, mark, rest = by[0].partition("::")
                print(f"      ran in {file.rsplit('/', 1)[-1] if mark else file}{mark}{rest}"
                      + (f" and {len(by) - 1} more" if by[1:] else ""))
        if found[limit:]:
            print(f"  ... and {len(found) - limit} more (--top N shows N)")


@_restores_declaration
def cmd_test_coverage(args: argparse.Namespace) -> int:
    """Estimate test coverage by analyzing which functions are called by tests.

    Identifies:
    - Most-called from tests: functions the most tests reach, ranked by
      tests per line of code
    - Cold spots: Functions not called by any tests (need coverage)

    With ``--coverage-report`` it prints the comparison instead. Exit 2: the
    flags do not go together, or the report cannot answer.
    """
    wrong = _report_usage_error(args)
    report: Optional[CoverageReport] = None
    if wrong is None and getattr(args, "coverage_report", None) is not None:
        try:
            report = read_coverage_report(Path(args.coverage_report))
        except CoverageReportError as error:
            wrong = str(error)
    if wrong is not None:
        print(f"test-coverage: {wrong}", file=sys.stderr)
        return 2

    repo_root = Path(args.path).resolve()

    # Get or run analysis (auto-runs if no cached results)
    input_path, was_cached, generated_files = _get_or_run_analysis(
        repo_root,
        explicit_input=args.input,
        show_progress=True,
        minimal=getattr(args, "minimal", False),
    )

    # Load behavior map
    behavior_map = _load_command_substrate(input_path)
    nodes = behavior_map.get("nodes", [])
    edges = behavior_map.get("edges", [])

    # Build lookup tables
    nodes_by_id = {n["id"]: n for n in nodes}

    # Tests, targets, and the tests that reach each target: one rule, shared
    # with ``hypergumbo jank``'s untested column (reach_by_tests).
    from ..reach_by_tests import tests_reaching

    test_symbols, target_symbols, tests_per_target = tests_reaching(nodes, edges)
    if not target_symbols:
        print("No functions found to analyze.", file=sys.stderr)
        return 0
    if report is not None:
        wrong = _print_comparison(
            args, report, [nodes_by_id[one] for one in sorted(test_symbols)], target_symbols, tests_per_target)
        if wrong is not None:
            print(f"test-coverage: {wrong}", file=sys.stderr)
            return 2
        return 0

    # Compute metrics
    # test_dense: (test_density, test_count, loc, target, test_names)
    test_dense: list[tuple[float, int, int, dict, list[str]]] = []
    cold_spots: list[tuple[dict, int, int | None]] = []

    for target_id, test_ids in tests_per_target.items():
        target = target_symbols[target_id]
        test_count = len(test_ids)
        loc = target.get("line_span") or 1  # Default to 1 to avoid division by zero

        if test_count == 0:
            # Cold spot - include LOC and complexity for prioritization
            complexity = target.get("cyclomatic_complexity")
            cold_spots.append((target, loc, complexity))
        else:
            # Tested function - calculate test density (tests per LOC)
            test_density = test_count / loc
            test_names = []
            for tid in test_ids:
                test_node = nodes_by_id.get(tid)
                test_names.append(_format_symbol_display_name(test_node, tid))
            test_dense.append((test_density, test_count, loc, target, test_names))

    # Sort hot spots by test density (descending) - tests per LOC
    test_dense.sort(key=lambda x: -x[0])

    # Sort cold spots by LOC (descending) - larger untested functions first
    cold_spots.sort(key=lambda x: -x[1])

    # Apply filters
    min_tests = args.min_tests
    max_tests = args.max_tests
    top_n = args.top

    if min_tests is not None:
        test_dense = [(d, c, loc, t, n) for d, c, loc, t, n in test_dense if c >= min_tests]
    if max_tests is not None:
        test_dense = [(d, c, loc, t, n) for d, c, loc, t, n in test_dense if c <= max_tests]

    # Compute summary stats
    total_functions = len(target_symbols)
    tested_functions = len([h for h in tests_per_target.values() if len(h) > 0])
    untested_functions = total_functions - tested_functions
    coverage_percent = (tested_functions / total_functions * 100) if total_functions > 0 else 0.0
    total_tests = len(test_symbols)

    # Collect detected languages so caveats only fire for the languages
    # actually present in the analyzed repo (WI-hular).
    detected_languages: set[str] = set()
    for node in nodes:
        lang = node.get("language")
        if lang:
            detected_languages.add(lang)
    caveats = _test_coverage_caveats(detected_languages)

    # Output
    if args.format == "json":
        # JSON output
        output = add_schema_envelope(
            {
                "caveats": caveats,
                "summary": {
                    "total_functions": total_functions,
                    "tested_functions": tested_functions,
                    "untested_functions": untested_functions,
                    "coverage_percent": round(coverage_percent, 1),
                    "total_tests": total_tests,
                },
                "test_dense": [],
                "cold_spots": [],
            },
            view="test-coverage",
            schema_version=READ_VIEW_SCHEMA_VERSION,
        )

        for density, test_count, loc, target, test_names in test_dense[:top_n] if top_n else test_dense:
            span = target.get("span") or {}
            output["test_dense"].append({
                "id": target["id"],
                "name": target.get("name", ""),
                "path": target.get("path", ""),
                "span": span,
                "test_count": test_count,
                "line_span": loc,
                "test_density": round(density, 2),
                "tests": sorted(test_names),
            })

        for target, loc, complexity in cold_spots[:top_n] if top_n else cold_spots:
            span = target.get("span") or {}
            entry: dict[str, object] = {
                "id": target["id"],
                "name": target.get("name", ""),
                "path": target.get("path", ""),
                "span": span,
                "test_count": 0,
            }
            if loc:
                entry["line_span"] = loc
            if complexity:
                entry["cyclomatic_complexity"] = complexity
            output["cold_spots"].append(entry)

        print(json.dumps(output, indent=2, sort_keys=True))
    else:
        # Human-readable output
        print("Test Coverage Estimate")
        print("=" * 22)
        print(f"Total functions: {total_functions}")
        print(f"Tested: {tested_functions} ({coverage_percent:.1f}%)")
        print(f"Untested: {untested_functions}")
        print(f"Total test functions: {total_tests}")

        # Most-called-from-tests functions. The metric counts the tests
        # that reach a function, directly or through other calls, so
        # framing it as "redundant tests" inverts the actionable signal
        # (WI-fugut): a high count means a function is widely used in test
        # code, which is the opposite of redundant.
        display_hot = test_dense[:top_n] if top_n else test_dense[:20]
        if display_hot:
            print("\nMost-Called from Tests (functions reached most often by test code)")
            print("-" * 65)
            for density, test_count, loc, target, _ in display_hot:
                name = _format_symbol_display_name(target, target.get("id", ""))
                path = target.get("path", "")
                span = target.get("span") or {}
                start = span.get("start_line", 0)
                end = span.get("end_line", 0)
                print(
                    f"  {density:5.2f} edges/LOC  ({test_count:3} test-call edges,"
                    f" {loc:3} LOC)  {path}:{start}-{end}  {name}()"
                )
            print(
                "  (Counts inbound calls from test files; heavy use "
                "means widely-used, not over-tested.)"
            )

        # Cold spots
        display_cold = cold_spots[:top_n] if top_n else cold_spots[:20]
        if display_cold:
            print("\nCold Spots (untested - need coverage)")
            print("-" * 37)
            for target, loc, complexity in display_cold:
                name = _format_symbol_display_name(target, target.get("id", ""))
                path = target.get("path", "")
                span = target.get("span") or {}
                start = span.get("start_line", 0)
                end = span.get("end_line", 0)
                metrics = []
                if loc:
                    metrics.append(f"{loc} LOC")
                if complexity:
                    metrics.append(f"complexity: {complexity}")
                metrics_str = f"  [{', '.join(metrics)}]" if metrics else ""
                print(f"  {0:3} tests  {path}:{start}-{end}  {name}(){metrics_str}")

        # Show if results were truncated
        if top_n and (len(test_dense) > top_n or len(cold_spots) > top_n):
            print(f"\n(Showing top {top_n}. Use --top to see more.)")

        # Emit the recall disclaimer + per-language blind spots as a footer
        # so users see them every time, not just on --help (WI-hular).
        print("\nCaveats (test-coverage is static analysis only)")
        print("-" * 47)
        print(_TEST_COVERAGE_RECALL_DISCLAIMER)
        per_lang = caveats["per_language"]
        # _test_coverage_caveats returns dict[str, object] (heterogeneous:
        # a disclaimer str plus this dict); per_language is the dict[str, str]
        # built there. Narrow it for the .items() iteration below.
        assert isinstance(per_lang, dict)
        if per_lang:
            print()
            print("Known per-language blind spots in the analyzed repo:")
            for _lang, msg in per_lang.items():
                print(f"  - {msg}")

    # Output summary (to stderr for JSON mode to avoid breaking JSON parsing)
    summary_file = sys.stderr if args.format == "json" else None
    cached_set = {input_path} if was_cached else set()
    artifacts = (generated_files + [input_path]) if not was_cached else [input_path]
    _print_output_summary(
        "test-coverage",
        artifacts=artifacts,
        stdout_output=True,
        file=summary_file,
        cached_artifacts=cached_set,
    )
    return 0
