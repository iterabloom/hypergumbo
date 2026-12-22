# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check that an analyzer gives the same output with its passes in forked
workers as in one process, on a small input, in seconds.

Why
---
A pass can run in forked workers (``forked_workers``) only when everything it
leaves behind comes back from the workers and is merged in file order. A
reading of the code cannot prove that: a helper may keep module state, Pass 2
may change a Pass-1 ``Symbol``, a lazily filled cache may answer by the order
files ask in. A run compared with a serial run can, for the input it is given.
This module makes that comparison cheap enough to run per analyzer, on the
small trees an analyzer's own tests write, so a failure points at a handful
of files rather than at a whole large codebase.

How it works
------------
:func:`check` runs the analyzer once per worker count, each run in a forked
child of the calling process, so that no run sees what an earlier one left in
module memos, and the analyzer's modules are imported once. Count ``1`` is the
serial run. The other counts set ``HYPERGUMBO_ANALYZER_WORKERS`` and lower
``forked_workers.MIN_ITEMS_PER_WORKER`` to 1, so that even three files are cut
into three shares: the split and the merge run on every input, however small.

Each child turns the result into lines of canonical JSON (:func:`output_of`):
symbols, edges, usage contexts, import scopes, failed files, warnings and the
entries the run added to the process-wide tables of ``share_back``, with the
run's id replaced. The parent compares every forked run with the serial one,
list by list and in order, since a parallel run must keep a serial run's
order, and says what differs (:class:`Mismatch`).

A forked run whose output matches proves little if no worker ran, or one
failed and its share was redone in the main process; ``forked_workers.stats``
says which, and :class:`Report` carries it.

``trial=True`` marks the analyzer :attr:`~TreeSitterAnalyzer.keeps_no_pass_state`
inside the children only: how to find out whether an analyzer that keeps no
state of its own may say so.

Inputs
------
Without ``--root``, an analyzer's input is what its own unit tests write:
:func:`harvest` reads each test module about the analyzer's module and
writes, per test function, the files it writes with constant text, so each
test's little project (often several files that refer to one another) is one
directory of the input. Those projects aim at what the analyzer handles, and
are small: the whole input of most analyzers runs in about a second.

Usage::

    python -m hypergumbo_core.parallel_parity                 # every analyzer
    python -m hypergumbo_core.parallel_parity --opted-in      # those that fork
    python -m hypergumbo_core.parallel_parity --trial ZigAnalyzer
    python -m hypergumbo_core.parallel_parity CppAnalyzer --root path/to/tree

Exit status 0 when every analyzer gives the serial output in every forked run.
"""
from __future__ import annotations

import argparse
import ast
import importlib
import importlib.metadata
import inspect
import json
import os
import pickle  # nosec B403 - unpickles only our own forked children's output
import sys
import tempfile
import textwrap
import time
import traceback
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Optional, Sequence, TypeGuard

from . import forked_workers
from .safety_zones import worker_pipe_write

#: The lists of an analyzer's output that a forked run must reproduce.
PARTS = ("symbols", "edges", "usage_contexts", "import_scopes", "failed_files",
         "warnings", "shared_back")

#: How many differing items a mismatch quotes, per side, and how much of each.
QUOTED_ITEMS = 2
QUOTED_CHARS = 400


def _canon(item: Any, run_id: str) -> str:
    data = item.to_dict() if hasattr(item, "to_dict") else item
    text = json.dumps(data, sort_keys=True, default=repr)
    return text.replace(run_id, "RUN") if run_id else text


def output_of(result: Any, shared_back_marks: Optional[dict[str, int]] = None) -> dict[str, list[str]]:
    """``result`` (an ``AnalysisResult``) as lists of canonical JSON lines,
    one list per name in :data:`PARTS`. ``shared_back_marks`` are the lengths
    the ``share_back`` tables had before the run, by name; what lies past
    them is the run's."""
    run = getattr(result, "run", None)
    run_id = getattr(run, "execution_id", "") or ""
    shared_back_marks = shared_back_marks or {}
    # The share_back tables are maps read by key, so their entries are
    # compared as a set (sorted), not in the order they were added.
    added = sorted(
        _canon([name, repr(key), repr(value)], run_id)
        for name, table in forked_workers._SHARED_BACK.items()
        for key, value in list(table.items())[shared_back_marks.get(name, 0):]
    )
    return {
        "symbols": [_canon(s, run_id) for s in result.symbols],
        "edges": [_canon(e, run_id) for e in result.edges],
        "usage_contexts": [_canon(u, run_id) for u in result.usage_contexts],
        "import_scopes": [
            _canon([key, repr(value)], run_id)
            for key, value in (getattr(result, "import_scopes", None) or {}).items()
        ],
        "failed_files": [_canon(f, run_id) for f in (run.failed_files if run else [])],
        "warnings": [_canon(w, run_id) for w in (run.warnings if run else [])],
        "shared_back": added,
    }


@dataclass
class Mismatch:
    """How one part of a forked run's output differs from the serial run's."""

    part: str
    only_serial: list[str] = field(default_factory=list)
    only_forked: list[str] = field(default_factory=list)
    order_from: Optional[int] = None  # same items, order differs from here

    def describe(self) -> str:
        if self.order_from is not None:
            return f"{self.part}: same items, in another order from item {self.order_from}"
        lines = [f"{self.part}: {len(self.only_serial)} only in the serial run, "
                 f"{len(self.only_forked)} only in the forked run"]
        for label, items in (("serial", self.only_serial), ("forked", self.only_forked)):
            for item in items[:QUOTED_ITEMS]:
                lines.append(f"  {label}: {item[:QUOTED_CHARS]}")
        return "\n".join(lines)


def compare(serial: dict[str, list[str]], forked: dict[str, list[str]]) -> list[Mismatch]:
    """What differs between two outputs of :func:`output_of`, part by part."""
    found = []
    for part in PARTS:
        a, b = serial.get(part, []), forked.get(part, [])
        if a == b:
            continue
        ca, cb = Counter(a), Counter(b)
        if ca == cb:
            first = next(i for i, (x, y) in enumerate(zip(a, b, strict=True)) if x != y)
            found.append(Mismatch(part, order_from=first))
        else:
            found.append(Mismatch(
                part, sorted((ca - cb).elements()), sorted((cb - ca).elements()),
            ))
    return found


@dataclass
class Run:
    """One run of the analyzer in a child: its output, or why it has none."""

    workers: int
    seconds: float = 0.0
    output: Optional[dict[str, list[str]]] = None
    error: str = ""
    forked: int = 0  # workers the run forked
    fell_back: int = 0  # of those, how many failed (their share ran serially)
    skipped: str = ""  # why the analyzer skipped the run (no grammar), if it did


@dataclass
class Report:
    """The serial run and each forked run of one analyzer on one root."""

    analyzer: str
    root: str
    runs: list[Run]
    mismatches: dict[int, list[Mismatch]] = field(default_factory=dict)

    @property
    def verdict(self) -> str:
        """``error`` (a run raised), ``skipped`` (the analyzer skipped the
        input, as it does without its grammar), ``differs``, ``fell-back`` (a
        worker failed), ``serial-only`` (no worker forked), or ``same``."""
        if any(r.error for r in self.runs):
            return "error"
        if any(r.skipped for r in self.runs):
            return "skipped"
        if any(self.mismatches.values()):
            return "differs"
        forked = self.runs[1:]
        if any(r.fell_back for r in forked):
            return "fell-back"
        if not forked or any(r.forked == 0 for r in forked):
            return "serial-only"
        return "same"

    def describe(self) -> str:
        serial = self.runs[0]
        counts = ""
        if serial.output is not None:
            counts = ", ".join(f"{len(serial.output[p])} {p}" for p in ("symbols", "edges"))
        times = ", ".join(f"{r.workers}w {r.seconds:.2f}s" for r in self.runs)
        lines = [f"{self.verdict}: {self.analyzer} on {self.root} ({counts}; {times})"]
        for r in self.runs:
            if r.error:
                lines.append(f" {r.workers} workers raised:\n{r.error}")
            elif r.skipped:
                lines.append(f" {r.workers} workers: skipped ({r.skipped})")
            elif r.workers > 1 and (r.fell_back or not r.forked):
                lines.append(f" {r.workers} workers: forked {r.forked}, failed {r.fell_back}")
        for workers, found in self.mismatches.items():
            for m in found:
                lines.append(f" {workers} workers: " + m.describe().replace("\n", "\n ") )
        return "\n".join(lines)


def _in_child(fn: Callable[[], Any]) -> tuple[bool, Any]:
    """``fn()`` in a forked child: ``(True, value)``, or ``(False, why)``."""
    read_end, write_end = os.pipe()
    pid = os.fork()
    if pid == 0:  # pragma: no cover - the child; its lines run in a fork
        os.close(read_end)
        code = 0
        try:
            payload = pickle.dumps((True, fn()))
        except BaseException:  # reported to the parent
            payload, code = pickle.dumps((False, traceback.format_exc())), 1
        try:
            view = memoryview(payload)
            while view:
                view = view[worker_pipe_write(write_end, view):]
            os.close(write_end)
        finally:
            os._exit(code)
    os.close(write_end)
    (data,) = forked_workers._read_all([read_end])
    _, status = os.waitpid(pid, 0)
    if not data:
        return False, f"the child died (exit status {os.waitstatus_to_exitcode(status)})"
    outcome: tuple[bool, Any] = pickle.loads(data)  # noqa: S301 - written by our own child  # nosec B301
    return outcome


def _run(make: Callable[[], Any], root: Path, workers: int, trial: bool) -> Run:
    def work() -> tuple[float, dict[str, list[str]], int, int, str]:  # pragma: no cover - forks
        os.environ["HYPERGUMBO_ANALYZER_WORKERS"] = str(workers)
        forked_workers.MIN_ITEMS_PER_WORKER = 1
        forked_workers.stats.update(workers=0, failed=0)
        analyzer = make()
        if trial:
            type(analyzer).keeps_no_pass_state = True
        marks = {name: len(t) for name, t in forked_workers._SHARED_BACK.items()}
        started = time.perf_counter()
        result = analyzer.analyze(root)
        seconds = time.perf_counter() - started
        skipped = (result.skip_reason or "skipped") if result.skipped else ""
        return (seconds, output_of(result, marks),
                forked_workers.stats["workers"], forked_workers.stats["failed"], skipped)

    ok, value = _in_child(work)
    if not ok:
        return Run(workers, error=value)
    seconds, output, forked, failed, skipped = value
    return Run(workers, seconds, output, forked=forked, fell_back=failed, skipped=skipped)


def check(
    make: Callable[[], Any],
    root: Path,
    workers: Sequence[int] = (2, 3),
    trial: bool = False,
    name: str = "",
) -> Report:
    """Run ``make().analyze(root)`` serially and with each count in
    ``workers`` (every one in its own forked child) and compare the outputs.
    ``trial`` marks the analyzer ``keeps_no_pass_state`` in the children."""
    runs = [_run(make, root, n, trial) for n in (1, *workers)]
    report = Report(name or getattr(make, "__name__", repr(make)), str(root), runs)
    serial = runs[0].output
    if serial is not None:
        for r in runs[1:]:
            if r.output is not None:
                report.mismatches[r.workers] = compare(serial, r.output)
    return report


# -- Inputs: the little trees an analyzer's own tests write -----------------


def _constant(node: ast.AST) -> Optional[str]:
    """The string ``node`` spells as a constant: a literal, ``a + b`` of
    literals, or ``dedent``/``strip`` of one; ``None`` otherwise."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
        value = node.value
        return value.decode("utf-8", "replace") if isinstance(value, bytes) else value
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _constant(node.left), _constant(node.right)
        return None if left is None or right is None else left + right
    if isinstance(node, ast.Call):
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if name == "dedent" and node.args:
            inner = _constant(node.args[0])
            return None if inner is None else textwrap.dedent(inner)
        if name == "strip" and isinstance(func, ast.Attribute) and not node.args:
            inner = _constant(func.value)
            return None if inner is None else inner.strip()
    return None


def _path_parts(node: ast.AST) -> Optional[tuple[str, ...]]:
    """``("a", "x.go")`` for ``tmp_path / "a" / "x.go"`` or ``"a/x.go"``."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = _path_parts(node.left)
        right = _constant(node.right)
        return left if right is None else (left or ()) + PurePosixPath(right).parts
    text = _constant(node)
    if text is not None and "\n" not in text and len(text) < 200:
        return PurePosixPath(text).parts
    return None


#: File names with no suffix that analyzers read.
_BARE_NAMES = frozenset({"Dockerfile", "Makefile", "makefile", "GNUmakefile", "BUILD", "BUCK"})


def _a_file(parts: Optional[tuple[str, ...]]) -> TypeGuard[tuple[str, ...]]:
    """Whether ``parts`` names a file (it has a suffix, or a known bare name)."""
    if not parts:
        return False
    return "." in parts[-1] or parts[-1] in _BARE_NAMES


def _string_names(nodes: Iterable[ast.AST]) -> dict[str, str]:
    """``NAME = <constant string>`` among ``nodes``, as ``{NAME: string}``."""
    return {
        node.targets[0].id: text
        for node in nodes
        if isinstance(node, ast.Assign) and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and (text := _constant(node.value)) is not None
    }


def harvest(test_file: Path, dest: Path) -> int:
    """Write under ``dest/<test module>/<function>/`` the files each function
    of ``test_file`` writes with a constant text: ``path.write_text(TEXT)``
    where ``path`` is built from string pieces (``tmp_path / "a" / "x.go"``),
    and ``helper(..., "x.go", TEXT)``, where ``TEXT`` may be a name the
    function or the module binds to a constant string. Each function's files stay together,
    so a test's little project keeps its cross-file references. Returns how
    many files were written."""
    tree = ast.parse(test_file.read_text(encoding="utf-8"))
    written = 0
    module_names = _string_names(tree.body)
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        names = {**module_names, **_string_names(ast.walk(func))}

        def text_of(arg: ast.AST, names: dict[str, str] = names) -> Optional[str]:
            text = _constant(arg)
            return names.get(arg.id) if text is None and isinstance(arg, ast.Name) else text

        files: dict[tuple[str, ...], str] = {}
        for node in ast.walk(func):
            if not isinstance(node, ast.Call):
                continue
            func_ = node.func
            if (isinstance(func_, ast.Attribute) and func_.attr in ("write_text", "write_bytes")
                    and node.args):
                parts, text = _path_parts(func_.value), text_of(node.args[0])
                if _a_file(parts) and text is not None:
                    files[parts] = text
                continue
            for i, arg in enumerate(node.args[:-1]):
                parts = _path_parts(arg)
                if _a_file(parts):
                    text = text_of(node.args[i + 1])
                    if text is not None and ("\n" in text or len(text) > 20):
                        files[parts] = text
                    break
        for parts, text in files.items():
            if any(part in ("..", "/") for part in parts):
                continue
            path = dest / test_file.stem / func.name / Path(*parts)
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
            except OSError:  # a name the file system refuses
                continue
            written += 1
    return written


def test_files_of(cls: type) -> list[Path]:
    """The test modules of ``cls``'s package that are about its module
    (``tests/*test_<module>*.py`` beside the package's ``src``), in a source
    checkout; none in an installed package."""
    source = Path(inspect.getfile(cls))
    tests = source.parents[2] / "tests"
    return sorted(tests.glob(f"*test_{source.stem}*.py"))


def tree_sitter_analyzers() -> list[type]:
    """Every ``TreeSitterAnalyzer`` subclass defined in the modules the
    installed language packages list (entry points ``hypergumbo.analyzers``),
    by class name."""
    from .analyze.base import TreeSitterAnalyzer

    found: dict[str, type] = {}
    for entry in importlib.metadata.entry_points(group="hypergumbo.analyzers"):
        modules = entry.load()
        for name in modules if isinstance(modules, list) else ():
            if not isinstance(name, str):
                continue
            module = importlib.import_module(name)
            for value in vars(module).values():
                if (isinstance(value, type) and issubclass(value, TreeSitterAnalyzer)
                        and value.__module__ == module.__name__):
                    found[value.__name__] = value
    return [found[name] for name in sorted(found)]


def opted_in(cls: type) -> bool:
    """Whether ``cls`` lets any of its passes run in forked workers: the
    base loop's two passes, by the predicates the loop itself reads
    (:meth:`~TreeSitterAnalyzer.forks_pass1`,
    :meth:`~TreeSitterAnalyzer.forks_pass2`), or a loop of its own
    (``own_loop_in_workers``). Reading the loop's predicates, not a list of
    flags, is what keeps an analyzer that forks only its Pass 2 checked."""
    from .analyze.base import TreeSitterAnalyzer

    if not issubclass(cls, TreeSitterAnalyzer):
        return False
    return cls.forks_pass1() or cls.forks_pass2() or cls.own_loop_in_workers


def load(spec: str) -> type:
    """The analyzer class named by ``module.path:Name``, or by a bare class
    name among :func:`tree_sitter_analyzers`."""
    module, _, attr = spec.partition(":")
    if attr:
        named: type = getattr(importlib.import_module(module), attr)
        return named
    for cls in tree_sitter_analyzers():
        if cls.__name__ == spec:
            return cls
    raise ValueError(f"{spec!r}: no such tree-sitter analyzer; give module.path:ClassName")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m hypergumbo_core.parallel_parity",
        description="Compare analyzers' serial output with their forked-worker output.",
    )
    parser.add_argument("analyzers", nargs="*",
                        help="ClassName or module.path:ClassName (default: every "
                             "tree-sitter analyzer, or with --opted-in those that let "
                             "their passes run in workers)")
    parser.add_argument("--root", action="append", type=Path, default=[],
                        help="a small tree to analyze (repeatable); default: the trees "
                             "the analyzer's own tests write, harvested to a temporary "
                             "directory")
    parser.add_argument("--opted-in", action="store_true",
                        help="with no analyzers named, only those that opt in")
    parser.add_argument("--workers", default="2,3",
                        help="forked worker counts to compare with the serial run (default 2,3)")
    parser.add_argument("--trial", action="store_true",
                        help="treat each analyzer as keeping no state between files")
    args = parser.parse_args(argv)
    if args.analyzers:
        classes = [load(spec) for spec in args.analyzers]
    else:
        classes = [c for c in tree_sitter_analyzers() if opted_in(c) or not args.opted_in]
    counts = [int(n) for n in args.workers.split(",") if n.strip()]
    worst = 0
    with tempfile.TemporaryDirectory(prefix="parallel-parity-") as scratch:
        for cls in classes:
            roots = list(args.root)
            if not roots:
                root = Path(scratch) / cls.__name__
                harvested = 0
                for test_file in test_files_of(cls):
                    harvested += harvest(test_file, root)
                if not harvested:
                    print(f"no input: {cls.__name__} (its tests write no files)")
                    worst = 1
                    continue
                roots = [root]
            for root in roots:
                report = check(cls, root, counts, args.trial, name=cls.__name__)
                print(report.describe(), flush=True)
                worst = max(worst, 0 if report.verdict == "same" else 1)
    return worst


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
