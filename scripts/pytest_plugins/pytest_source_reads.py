# SPDX-License-Identifier: AGPL-3.0-or-later
"""pytest plugin: record how each test can see the TEXT of a repository ``.py`` file.

WHY. A change that touches only comments and docstrings cannot alter what a
test executes. It can alter a test's outcome only where the test (or code it
calls) sees the changed file's text, a docstring, or a line number. smart-test's
prose-only rule (``hypergumbo_core.prose_only``) runs the tests recorded doing
so and drops the rest. This plugin produces that record.

WHAT IT RECORDS, per pytest process, into ``--source-reads-dir``:

* READS: every ``open`` of a ``.py`` file under the rootdir that is not the
  import system loading a module, and every ``linecache.getlines`` call for
  one (``inspect.getsource``, a formatted traceback), attributed to what was
  running. linecache is recorded at its API because it serves later callers
  from a cache without opening anything.
* SPAWNS: every process start (``subprocess``, ``os.system``, ``fork``,
  ``exec``). A child's reads are invisible here, so a test that spawns one is
  OPAQUE and the rule keeps it. One distinction is made here: ``git`` run
  somewhere else (its directory, arguments and ``GIT_*`` variables all point
  outside the rootdir) cannot read a repository file, and is recorded as
  ``git-elsewhere``. It is still recorded because a second reader asks
  another question of a spawn, "could the child have run Python?", and a git
  in any repository runs that repository's hooks.
* DOCSTRINGS AND LINE NUMBERS READ AT RUNTIME (Python 3.12+, via
  ``sys.monitoring``): when a line holding ``x.__doc__``, ``frame.f_lineno``
  and the like runs, ``x`` is evaluated in that frame and the file (and for a
  docstring, the qualified name) it belongs to is recorded. A site whose
  subject cannot be evaluated, or that reads docstrings or line numbers
  wholesale (``inspect.getdoc``, ``traceback.extract_stack``), is recorded as
  ``*``: it may have seen any of them.
* the test ids each test file collects, so that a file with a test that never
  ran (a run cut short) is not mistaken for a file with complete evidence.
* the tests that FAILED, which the consumer leaves out: a failed test may
  have stopped before a read it would have made;
* a hash of each test file as collected, so that a record stored later (after
  a run that was killed) is not credited to a file edited in between.

THE RECORD IS WRITTEN AS THE RUN GOES, every FLUSH_SECONDS (``--source-reads-flush``) and at the end, each
time replacing the process's one file. A run that is killed leaves the tests
it had finished; this machine stops long background runs when memory is short.

ATTRIBUTION. An event belongs to the test running at the time. It also belongs
to each fixture being set up at the time (other than function scope): a module
or session fixture runs once and its value is reused, so every test that uses
the fixture inherits its events, across xdist workers too (the consumer unions
by fixture key). An event during a test module's import belongs to that module.
An event under the BODY of any other repository module (a conftest, or a source
module that scans files at import) is UNATTRIBUTED whichever test triggered the
import, because the module runs once per process and keeps the result; so is
one made by repository code outside every test. The consumer treats such a read
as made by every test, and an unattributed spawn as a reason not to act at all.

WHAT IS NOT RECORDED.

* An ``open`` whose two innermost Python frames are frozen importlib/runpy code
  (``get_data`` called by ``get_code``): that is an import.
* An ``open`` or spawn that pytest or one of its plugins makes for itself:
  walking outward from the event, pytest's code is reached before any
  repository code (pytest reads a test module to find line numbers; coverage
  reads the sources it reports on).
* A read made by a function named with ``--source-reads-hash-only
  MODULE:FUNCTION``. smart-test names ``hypergumbo_core.ir:compute_pass_version``,
  which reads a pass module's source and returns only its SHA-256: the text
  reaches nothing else, and the hash of a module cannot differ between the two
  sides of any comparison made inside one test run.

SHARED WORK ALSO GETS A COVERAGE CONTEXT OF ITS OWN. pytest-cov
(``--cov-context=test``) labels each line with the test that was running, so
the code a module, class or session fixture runs is labelled with whichever
test needed the fixture first (and its post-yield half with whichever test is
last), though every test that uses the fixture depends on it. While such a
fixture is set up or torn down this plugin switches coverage to the context
``|shared|fixture|<fixture key>`` and back to the test's own afterwards. The
record lists the fixtures each test used (``tests.<id>.fixtures``) and, per
piece of shared work, the shared work done INSIDE it (``nested``, each named
``<kind>|<key>``, the context name without its prefix: a module fixture that
fetches a session fixture by name), and the selection index
gives the rows of a shared context to every test that used it
(``hypergumbo_core.selection_index``, semantic 6). Done only when pytest-cov's
test contexts are on, since "back to the test's own" has no meaning otherwise,
and through pytest-cov's own coverage object (its plugin ``_cov_contexts``).
The teardown is reached through ``FixtureDef._finalizers``, which pytest does
not promise to keep; ``tests/test_shared_fixture_contexts.py`` fails if a
pytest release moves it.

NOT SEEN: a value cached in a module global by one test and used by another
(neither a fixture, nor a module body, nor ``linecache``); a docstring or line
number read by third-party code (a CLI library building help text from
``__doc__``) or through an attribute named plain ``lineno`` (a ``LogRecord``,
a ``FrameSummary``). The consumer's docstring states these limits.

Use: ``PYTHONPATH=scripts/pytest_plugins pytest -p pytest_source_reads
--source-reads-dir=DIR``. Off unless the option is given. An audit hook cannot
be removed, so one is installed when this module is imported -- before any
conftest -- and it buffers until the option is known.
"""
from __future__ import annotations

import ast
import contextlib
import functools
import hashlib
import json
import linecache
import os
import re
import sys
import threading
import time
import types
from typing import Any, Callable, Iterator, Optional

import pytest

#: Bumped whenever what a record means changes. The consumer discards evidence
#: recorded under any other version. 3: ``git`` run elsewhere is recorded.
VERSION = 3

#: The program name recorded for a ``git`` that cannot reach the rootdir's
#: repository (``hypergumbo_core.started_programs.GIT_ELSEWHERE``).
GIT_ELSEWHERE = "git-elsewhere"

#: Seconds between writes of the record while tests run (--source-reads-flush).
FLUSH_SECONDS = 30.0

#: Audit events that start a process whose file reads this plugin cannot see.
SPAWN_EVENTS = frozenset({
    "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn",
    "os.fork", "os.forkpty", "pty.spawn",
})

#: pytest's own modules. Walking outward from an event, reaching one of these
#: before any repository code means pytest (or a plugin it called) did it.
_PYTEST = ("_pytest.", "pluggy.")

READ, CACHED_READ, DOC, LINE = "open", "linecache", "doc", "line"

#: "It may have seen any of them."
ANY = "*"

#: The name pytest-cov registers its per-test context plugin under.
_COV_CONTEXTS = "_cov_contexts"

#: What the coverage context of shared work starts with; a test's context
#: starts with its node id, which starts with a path.
#: ``hypergumbo_core.selection_index.shared_context`` spells the same name.
SHARED_CONTEXT = "|shared|"

#: What follows the name of shared work done inside a test: the test's
#: file. ``hypergumbo_core.selection_index.FILLED_BY`` spells the same. Which
#: lines a fill runs can depend on what the filling test set up, and the pass
#: cache lends them only for a skipped file that filled them.
FILLED_BY = "|filled-by|"


def pytest_addoption(parser: Any) -> None:
    parser.addoption(
        "--source-reads-dir", default=None, metavar="DIR",
        help="record per-test reads of repository .py files into DIR",
    )
    parser.addoption(
        "--source-reads-flush", type=float, default=FLUSH_SECONDS, metavar="SECONDS",
        help="write the record at most this often while tests run, and at the end",
    )
    parser.addoption(
        "--source-reads-hash-only", action="append", default=[],
        metavar="MODULE:FUNCTION",
        help="a function whose reads of source text are not recorded, because "
             "it returns only a digest of the text",
    )


class _Bucket:
    __slots__ = ("docs", "lines", "opaque", "reads")

    def __init__(self) -> None:
        self.reads: set[str] = set()
        self.opaque: set[str] = set()
        self.docs: set[str] = set()
        self.lines: set[str] = set()

    def __bool__(self) -> bool:
        return bool(self.reads or self.opaque or self.docs or self.lines)

    def merge(self, other: "_Bucket") -> None:
        self.reads |= other.reads
        self.opaque |= other.opaque
        self.docs |= other.docs
        self.lines |= other.lines

    def dump(self) -> dict[str, list[str]]:
        return {"reads": sorted(self.reads), "opaque": sorted(self.opaque),
                "docs": sorted(self.docs), "lines": sorted(self.lines)}


def _is_import(frame: Any) -> bool:
    """True when ``frame`` (the caller of ``open``) is the import system:
    ``get_data`` called by ``get_code``, both frozen."""
    outer = frame.f_back
    return (frame.f_code.co_filename.startswith("<frozen ")
            and outer is not None
            and outer.f_code.co_filename.startswith("<frozen "))


def _stack(frame: Any) -> list[tuple[str, str, str]]:
    """``(filename, module name, function name)`` per frame, innermost first."""
    out = []
    while frame is not None:
        out.append((frame.f_code.co_filename,
                    frame.f_globals.get("__name__", ""), frame.f_code.co_name))
        frame = frame.f_back
    return out


# ── Sites that read a docstring or a line number at runtime ─────────────────

_DOC_READERS = frozenset({"getdoc", "pydoc"})
_LINE_ATTRS = frozenset({
    "f_lineno", "tb_lineno", "co_firstlineno", "co_lines", "co_positions",
})
_LINE_READERS = frozenset({
    "getframeinfo", "extract_stack", "extract_tb", "walk_stack", "walk_tb",
    "getouterframes", "getinnerframes", "format_stack", "StackSummary",
})
#: Cheap test before parsing: a file with none of these words has no site.
_ANY_SITE = re.compile("|".join(sorted(
    {"__doc__", "help", "%\\(lineno\\)", *_DOC_READERS, *_LINE_ATTRS,
     *_LINE_READERS})))
#: The file's own docstrings: a bare ``__doc__`` name.
_OWN = "<own>"


def _simple(node: ast.AST) -> bool:
    """An expression safe to evaluate a second time: a name, or attributes
    of one."""
    while isinstance(node, ast.Attribute):
        node = node.value
    return isinstance(node, ast.Name)


def sites(source: str) -> dict[int, list[tuple[str, Optional[str]]]]:
    """Lines of ``source`` that read a docstring or a line number.

    Maps a line number to ``(kind, subject)`` pairs: kind is DOC or LINE, and
    subject is the source of the expression whose docstring or line number is
    read, ``_OWN`` for the file's own, or None when it cannot be evaluated
    (the site then counts as reading ANY). Import statements are not sites:
    importing ``getdoc`` reads nothing.
    """
    if not _ANY_SITE.search(source):
        return {}
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return {}
    found: dict[int, list[tuple[str, Optional[str]]]] = {}

    def add(node: ast.AST, kind: str, subject: Optional[str]) -> None:
        # The attribute name of a multi-line expression can sit on its last
        # line, and the instruction is numbered from there.
        for lineno in {node.lineno, getattr(node, "end_lineno", None) or node.lineno}:
            found.setdefault(lineno, []).append((kind, subject))

    def subject_of(node: ast.Attribute) -> Optional[str]:
        return ast.unparse(node.value) if _simple(node.value) else None

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            if node.attr == "__doc__":
                add(node, DOC, subject_of(node))
            elif node.attr in _LINE_ATTRS:
                add(node, LINE, subject_of(node))
            elif node.attr in _DOC_READERS:
                add(node, DOC, None)
            elif node.attr in _LINE_READERS:
                add(node, LINE, None)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id == "__doc__":
                add(node, DOC, _OWN)
            elif node.id in _DOC_READERS:
                add(node, DOC, None)
            elif node.id in _LINE_READERS:
                add(node, LINE, None)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value == "__doc__":
                add(node, DOC, None)
            elif "%(lineno)" in node.value:
                add(node, LINE, None)
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
              and node.func.id == "help"):
            add(node, DOC, None)
    return found


def _doc_owner(obj: Any) -> Optional[tuple[str, str]]:
    """``(file, qualified name)`` of the definition whose docstring
    ``obj.__doc__`` is; None when it has no file (a builtin)."""
    if isinstance(obj, types.ModuleType):
        return (getattr(obj, "__file__", None) or "", "<module>")
    if isinstance(obj, property):
        obj = obj.fget
    obj = getattr(obj, "__func__", obj)
    if not hasattr(obj, "__qualname__"):
        obj = type(obj)
    module = sys.modules.get(getattr(obj, "__module__", None) or "")
    return (getattr(module, "__file__", None) or "", obj.__qualname__)


def _line_owner(obj: Any) -> str:
    """The file whose line numbers ``obj`` (a frame, traceback, code object
    or function) carries."""
    obj = getattr(obj, "tb_frame", obj)
    obj = getattr(obj, "f_code", obj)
    obj = getattr(obj, "__code__", obj)
    return str(obj.co_filename)


class SourceReads:
    def __init__(self, out_dir: str, root: str, hash_only: list[str],
                 flush_seconds: float = FLUSH_SECONDS, *,
                 plugins: Any = None) -> None:
        self.out_dir = out_dir
        #: pytest's plugin manager: where pytest-cov's context plugin is found.
        self.plugins = plugins
        #: The context pytest-cov has set: ``<node id>|<phase>``.
        self.phase = ""
        #: The shared work being done, outermost first, each named
        #: ``<kind>|<key>`` (``fixture|tests/test_x.py::built``): its coverage
        #: context is SHARED_CONTEXT followed by that name.
        self.building: list[str] = []
        #: Per piece of shared work, the shared work done INSIDE it.
        self.nested: dict[str, set[str]] = {}
        #: The running test's node id, and the thread the tests run on.
        self.nodeid: Optional[str] = None
        self.thread = threading.get_ident()
        #: Cached functions: which tests called each; per function and per
        #: ENTRY (the arguments), what the body that filled it read or
        #: started, kept only when it did; and the key of each function's
        #: code (None: not repository code).
        self.test_caches: dict[str, set[str]] = {}
        self.cache_events: dict[str, dict[Any, _Bucket]] = {}
        self.cache_keys: dict[Any, Optional[str]] = {}
        self.flush_seconds = flush_seconds
        self.root = os.path.realpath(root) + os.sep
        self.prefix = os.path.realpath(sys.prefix) + os.sep
        self.hash_only = {tuple(item.split(":", 1)) for item in hash_only}
        self.collecting = ""
        self.active = True
        self.test: Optional[_Bucket] = None
        self.scopes: list[_Bucket] = []
        self.tests: dict[str, _Bucket] = {}
        self.test_fixtures: dict[str, set[str]] = {}
        self.fixtures: dict[str, _Bucket] = {}
        self.modules: dict[str, _Bucket] = {}
        self.unattributed = _Bucket()
        self.expected: dict[str, list[str]] = {}
        self.sources: dict[str, str] = {}
        self.failed: set[str] = set()
        self.written = time.monotonic()
        # Events from before this recorder existed (an initial conftest).
        for event, what, stack in _EARLY:
            self.audit(event, what, stack)
        _EARLY.clear()
        _STATE["recorder"] = self
        if _STATE["root"] != self.root and _STATE["watching"]:
            # Files were judged against the working directory; judge again.
            _STATE["root"] = self.root
            _SITES.clear()
            sys.monitoring.restart_events()

    # -- the audit hook ----------------------------------------------------
    def _is_repo_code(self, filename: str) -> bool:
        return (filename.startswith(self.root)
                and not filename.startswith(self.prefix)
                and "site-packages" not in filename)

    def _targets(self, event: str, stack: list[tuple[str, str, str]]) -> list[_Bucket]:
        """The buckets an event with this stack belongs to; none if it is
        the test machinery's own.

        Walking outward, the first frame that is repository code or pytest
        decides. pytest first: pytest or a plugin did this for itself (it
        reads a test module's source to find line numbers; coverage reads
        what it reports on), and no test's outcome depends on it. This does
        not look at install paths, which differ between a virtualenv and a
        system Python.

        Repository code first, and it is a module BODY other than the test
        module being collected: the body runs once per process and keeps
        what it computes in its globals, whichever test happened to import
        it first, so the event is everyone's.
        """
        for filename, module, function in stack:
            # linecache opens a file once and then serves its copy; the
            # getlines wrapper below records every caller instead.
            if event == READ and module == "linecache":
                return []
            if self._is_repo_code(filename):
                if (module, function) in self.hash_only:
                    return []
                if function == "<module>" and os.path.realpath(filename) != self.collecting:
                    return [self.unattributed]
                targets = list(self.scopes)
                if self.test is not None:
                    targets.append(self.test)
                # Repository code outside every test (a conftest hook).
                return targets or [self.unattributed]
            if module.startswith(_PYTEST):
                return []
        return []

    def _rel(self, path: str) -> Optional[str]:
        """``path`` relative to the rootdir; None when it is outside it."""
        real = os.path.realpath(path)
        if not real.startswith(self.root) or real.startswith(self.prefix):
            return None
        return real[len(self.root):]

    def audit(self, event: str, what: str, stack: list[tuple[str, str, str]]) -> None:
        if not self.active:
            return
        if event in (READ, CACHED_READ):
            rel = self._rel(what)
            if rel is not None:
                for bucket in self._targets(event, stack):
                    bucket.reads.add(rel)
        elif event in (DOC, LINE):
            # ``what`` is ANY, a file, or ``file::qualified name``.
            target = what
            if what != ANY:
                path, sep, name = what.partition("::")
                rel = self._rel(path) if path.endswith(".py") else None
                if rel is None:
                    return
                target = rel + sep + name
            for bucket in self._targets(event, stack):
                (bucket.docs if event == DOC else bucket.lines).add(target)
        else:
            for bucket in self._targets(event, stack):
                bucket.opaque.add(what)

    def git_runs_elsewhere(self, argv: Any, cwd: Any, env: Any) -> bool:
        """True when a ``git`` command cannot reach this repository: its
        working directory, every argument and every ``GIT_*`` variable name
        places outside the rootdir.

        git works on the repository it finds from its directory, ``-C``,
        ``--git-dir`` / ``--work-tree`` or the ``GIT_*`` variables, and on
        paths given as arguments, so a command with none of them inside the
        rootdir reads no file of it.
        """
        try:
            where = os.fsdecode(cwd) if cwd is not None else os.getcwd()
            words = [os.fsdecode(a) for a in argv][1:] if not isinstance(
                argv, (str, bytes)) else [ANY]
            environ = os.environ if env is None else env
            for key, value in environ.items():
                if os.fsdecode(key).startswith("GIT_"):
                    words.extend(os.fsdecode(value).split(os.pathsep))
        except (TypeError, ValueError, OSError):
            return False
        if self._inside(where, ""):
            return False
        for word in words:
            for piece in {word, word.partition("=")[2], word.removeprefix("file://")}:
                if piece and self._inside(where, piece):
                    return False
        return True

    def _inside(self, where: str, path: str) -> bool:
        real = os.path.realpath(os.path.join(where, path)) + os.sep
        return real.startswith(self.root)

    # -- collection --------------------------------------------------------
    @pytest.hookimpl(tryfirst=True)
    def pytest_collection_modifyitems(self, items: list[Any]) -> None:
        for item in items:
            test_file = item.nodeid.split("::", 1)[0]
            self.expected.setdefault(test_file, []).append(item.nodeid)
            if test_file not in self.sources:
                self.sources[test_file] = self._hash(str(item.path))

    @staticmethod
    def _hash(path: str) -> str:
        """SHA-256 of a file as it is now; empty when it cannot be read."""
        _OWN_WORK.busy = True
        try:
            with open(path, "rb") as handle:
                return hashlib.sha256(handle.read()).hexdigest()
        except OSError:
            return ""
        finally:
            _OWN_WORK.busy = False

    @pytest.hookimpl(hookwrapper=True)
    def pytest_make_collect_report(self, collector: Any) -> Any:
        if not isinstance(collector, pytest.Module):
            yield
            return
        bucket = self.modules.setdefault(collector.nodeid.split("::", 1)[0], _Bucket())
        self.scopes.append(bucket)
        self.collecting = os.path.realpath(str(collector.path))
        try:
            yield
        finally:
            self.collecting = ""
            self.scopes.pop()

    # -- fixtures and tests ------------------------------------------------
    @staticmethod
    def _fixture_key(fixturedef: Any) -> str:
        return f"{fixturedef.baseid}::{fixturedef.argname}"

    @pytest.hookimpl(hookwrapper=True)
    def pytest_fixture_setup(self, fixturedef: Any) -> Any:
        if fixturedef.scope == "function":
            yield
            return
        key = self._fixture_key(fixturedef)
        bucket = self.fixtures.setdefault(key, _Bucket())
        finalizers = getattr(fixturedef, "_finalizers", None)
        before = len(finalizers) if isinstance(finalizers, list) else 0
        try:
            with self._shared_work(f"fixture|{key}", bucket):
                yield
        finally:
            # What the fixture registered while it was set up is its own
            # teardown (the half after ``yield``, ``request.addfinalizer``).
            # A fixture that DEPENDS on this one registers here later, and
            # is not this fixture's work.
            if isinstance(finalizers, list):
                finalizers[before:] = [self._as_shared_work(key, bucket, finalizer)
                                       for finalizer in finalizers[before:]]

    def _label(self, context: str) -> None:
        """Label the lines that run from here on, where pytest-cov is
        labelling lines with the running test.

        Through pytest-cov's own plugin and coverage object, the way it
        switches context itself: a test that measures something with a
        coverage object of its own is not touched, and a run without
        ``--cov-context=test`` has no such plugin.
        """
        labelling = self.plugins.getplugin(_COV_CONTEXTS) if self.plugins else None
        controller = getattr(labelling, "cov_controller", None)
        if controller is not None and controller.started:
            controller.cov.switch_context(context)

    @contextlib.contextmanager
    def _shared_work(self, name: str, bucket: _Bucket) -> Iterator[None]:
        """Run one piece of shared work (``fixture|<key>``, ``cache|<key>``)
        under its own coverage context, and attribute what the audit hook
        sees to it."""
        if self.building:
            self.nested.setdefault(self.building[-1], set()).add(name)
        self.building.append(name)
        self.scopes.append(bucket)
        self._label(self._shared_label(name))
        try:
            yield
        finally:
            self.scopes.pop()
            self.building.pop()
            self._label(self._shared_label(self.building[-1]) if self.building else self.phase)

    def _shared_label(self, name: str) -> str:
        """The coverage context of shared work ``name``: with the running
        test's file after FILLED_BY when the work is done inside a test."""
        if self.nodeid is None:
            return SHARED_CONTEXT + name
        return SHARED_CONTEXT + name + FILLED_BY + self.nodeid.split("::", 1)[0]

    def _as_shared_work(self, key: str, bucket: _Bucket,
                        finalizer: Callable[[], object]) -> Callable[[], object]:
        def torn_down() -> object:
            with self._shared_work(f"fixture|{key}", bucket):
                return finalizer()
        return torn_down

    # -- cached functions --------------------------------------------------
    def cache_key(self, code: Any, qualname: str) -> Optional[str]:
        """``<file>::<qualified name>`` of a cached function of the
        repository, None for any other code. Judged once per function."""
        try:
            return self.cache_keys[code]
        except KeyError:
            filename = os.path.realpath(code.co_filename)
            key = (f"{filename[len(self.root):]}::{qualname}"
                   if self._is_repo_code(filename) else None)
            self.cache_keys[code] = key
            return key

    def unwrapped_caches(self) -> list[str]:
        """Keys of the repository's cached functions this plugin did NOT
        wrap: made by ``functools.lru_cache`` before the plugin was imported,
        or by a reference to it taken before then. Found by looking, in every
        loaded module of the repository and in its classes, for functools'
        own wrapper object: a function this plugin wrapped is an ordinary
        function there. Their bodies run under whichever test called first,
        and the reader of this list is told so."""
        found: set[str] = set()
        for module in list(sys.modules.values()):
            filename = getattr(module, "__file__", None)
            if not isinstance(filename, str) or not self._is_repo_code(
                    os.path.realpath(filename)):
                continue
            holders = [module, *(value for value in list(vars(module).values())
                                 if isinstance(value, type)
                                 and value.__module__ == module.__name__)]
            for holder in holders:
                for value in list(vars(holder).values()):
                    value = getattr(value, "__func__", value)
                    inner = getattr(value, "__wrapped__", None)
                    code = getattr(inner, "__code__", None)
                    if isinstance(value, _LRU_WRAPPER) and code is not None:
                        key = self.cache_key(code, inner.__qualname__)
                        if key is not None:
                            found.add(key)
        return sorted(found)

    def used_cache(self, key: str, entry: Callable[[], Any]) -> None:
        """A call of cached function ``key``, hit or miss: the running test
        used it, and so did the shared work the call was made inside.

        What the body that filled THIS ENTRY read or started is the caller's
        too: a test handed a stored value depends on the file the fill read
        and on the process it started. Per entry and not per function: one
        test's ``git`` in its own directory is not every caller's.
        ``entry()`` gives the cache key of the call's arguments and is asked
        for only when some fill of this function recorded anything."""
        if not self.active:
            return
        if self.building and threading.get_ident() == self.thread:
            self.nested.setdefault(self.building[-1], set()).add(f"cache|{key}")
        if self.nodeid is not None:
            self.test_caches.setdefault(self.nodeid, set()).add(key)
        fills = self.cache_events.get(key)
        if fills:
            try:
                events = fills.get(entry())
            except TypeError:  # unhashable arguments: the cache refuses them itself
                return
            if events is not None:
                for target in (*self.scopes, *([self.test] if self.test is not None else [])):
                    target.merge(events)

    def labels_cache_bodies(self) -> bool:
        """Whether a cached body gets a context of its own here. Not outside
        every test (the code is then recorded under no test, which the index
        treats as run at import), and not on a thread other than the one the
        tests run on (coverage has ONE current context for the whole
        process, and this plugin one stack)."""
        return bool(self.active and self.phase) and threading.get_ident() == self.thread

    @contextlib.contextmanager
    def cache_body(self, key: str, entry: Any) -> Iterator[None]:
        """Run the body that fills ``entry`` of cached function ``key`` under
        the function's coverage context, and keep what it read or started
        for the later callers of that entry."""
        events = _Bucket()
        try:
            with self._shared_work(f"cache|{key}", events):
                yield
        finally:
            if events:
                self.cache_events.setdefault(key, {}).setdefault(entry, _Bucket()).merge(events)

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_setup(self, item: Any) -> None:
        self.phase = f"{item.nodeid}|setup"

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_call(self, item: Any) -> None:
        self.phase = f"{item.nodeid}|run"

    def pytest_runtest_logstart(self, nodeid: str) -> None:
        self.test = self.tests.setdefault(nodeid, _Bucket())
        self.nodeid = nodeid
        self.thread = threading.get_ident()

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_teardown(self, item: Any) -> Any:
        self.phase = f"{item.nodeid}|teardown"
        used = self.test_fixtures.setdefault(item.nodeid, set())
        info = getattr(item, "_fixtureinfo", None)
        for defs in getattr(info, "name2fixturedefs", {}).values():
            used.update(self._fixture_key(d) for d in defs if d.scope != "function")
        # Fixtures fetched with request.getfixturevalue() are not in the
        # static closure above; pytest keeps them on the request.
        request = getattr(item, "_request", None)
        for fixturedef in getattr(request, "_fixture_defs", {}).values():
            if fixturedef.scope != "function":
                used.add(self._fixture_key(fixturedef))
        yield

    def pytest_runtest_logreport(self, report: Any) -> None:
        if report.failed:
            self.failed.add(report.nodeid)

    def pytest_runtest_logfinish(self) -> None:
        self.test = None
        self.nodeid = None
        if time.monotonic() - self.written >= self.flush_seconds:
            self.write()

    # -- output ------------------------------------------------------------
    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self) -> None:
        # First, so that end-of-session work (reports) is not recorded.
        self.active = False
        _watch_sites(False)
        self.write()

    def write(self) -> None:
        """Write everything recorded so far, replacing this process's file."""
        os.makedirs(self.out_dir, exist_ok=True)
        payload = {
            "version": VERSION,
            "observed": bool(_STATE["observing"]),
            "expected": self.expected,
            "sources": self.sources,
            "failed": sorted(self.failed),
            "tests": {
                nodeid: {**bucket.dump(),
                         "fixtures": sorted(self.test_fixtures.get(nodeid, ())),
                         "caches": sorted(self.test_caches.get(nodeid, ()))}
                for nodeid, bucket in self.tests.items()
                # A test still running has not made all its reads.
                if bucket is not self.test
            },
            "fixtures": {key: b.dump() for key, b in self.fixtures.items()},
            "unwrapped_caches": self.unwrapped_caches(),
            "nested": {key: sorted(inner) for key, inner in self.nested.items()},
            "modules": {key: b.dump() for key, b in self.modules.items()},
            "unattributed": self.unattributed.dump(),
        }
        worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
        target = os.path.join(self.out_dir, f"{worker}-{os.getpid()}.json")
        with open(target + ".tmp", "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(target + ".tmp", target)
        self.written = time.monotonic()


#: The audit hook is installed when this module is imported (``-p`` imports
#: it before any conftest) and cannot be removed. Until a recorder exists it
#: buffers; a run without the option never creates one and drops the buffer.
#: ``root`` is the rootdir (the working directory until pytest names it).
_STATE: dict[str, Any] = {
    "recorder": None, "buffering": True, "observing": False, "watching": False,
    "root": os.path.realpath(os.getcwd()) + os.sep,
}
#: Set, per thread, while this plugin reads a file or evaluates a subject for
#: itself: what happens then is not the test's doing.
_OWN_WORK = threading.local()


def _busy() -> bool:
    return bool(getattr(_OWN_WORK, "busy", False))
_EARLY: list[tuple[str, str, list[tuple[str, str, str]]]] = []


def _route(event: str, what: str, frame: Any) -> None:
    recorder = _STATE["recorder"]
    if recorder is not None:
        recorder.audit(event, what, _stack(frame))
    elif _STATE["buffering"]:
        _EARLY.append((event, what, _stack(frame)))


def _hook(event: str, args: tuple[Any, ...]) -> None:
    """Reduce an audit event to ``open(<.py path>)`` or a spawn, and route it."""
    if event == "open":
        if _busy():
            return
        path, mode = args[0], args[1]
        if isinstance(mode, str) and mode[:1] in "wxa" and "+" not in mode:
            return
        try:
            what = os.fsdecode(path)
        except TypeError:  # a file descriptor
            return
        if not what.endswith(".py"):
            return
        frame = sys._getframe(1)
        if _is_import(frame):
            return
    elif event in SPAWN_EVENTS:
        what = event
        if event == "subprocess.Popen":
            program = os.path.basename(os.fsdecode(args[0] or "?"))
            recorder = _STATE["recorder"]
            if (program == "git" and recorder is not None
                    and recorder.git_runs_elsewhere(args[1], args[2], args[3])):
                program = GIT_ELSEWHERE
            what = f"{event}:{program}"
        frame = sys._getframe(1)
    else:
        return
    _route(event, what, frame)


sys.addaudithook(_hook)


# ── cached functions ────────────────────────────────────────────────────────
#
# A function under ``functools.lru_cache`` (or ``functools.cache``, which
# calls it) runs its body once per argument per process. Coverage labels the
# body, and everything it calls, with the test that happened to call first;
# every later caller is handed the stored value and has no row for that code.
# So ``functools.lru_cache`` is replaced, when this module is imported and
# before any module of the repository is, by a decorator that makes the same
# cache and two more things: the BODY runs under a coverage context of the
# function's own (``|shared|cache|<file>::<qualified name>``), and every
# CALL, hit or miss, is recorded as a use by the running test. A test then
# inherits the rows of every cached function it used (the fold does that).
# What a body read or started is kept per ENTRY and handed to each later
# caller of that entry, here, as the call is made.
#
# With no recorder (the option was not given) both wrappers pass straight
# through. A function that is not repository code is cached as before and
# gets no context. ``cache_info``, ``cache_clear``, ``cache_parameters`` and
# ``__wrapped__`` are the cache's own.

_REAL_LRU_CACHE = functools.lru_cache
#: How functools turns a call's arguments into a cache key (hashable when
#: the arguments are). Private there, and the only way to name an entry the
#: way the cache does.
_MAKE_KEY = functools._make_key  # type: ignore[attr-defined]
#: Where the interpreter and its installed packages live.
_INSTALLED = tuple({os.path.realpath(prefix) + os.sep for prefix in (sys.prefix, sys.base_prefix)}
                   | {os.path.dirname(os.path.realpath(os.__file__)) + os.sep})
#: The type of functools' own cache wrapper (a C type with no public name).
_LRU_WRAPPER = type(_REAL_LRU_CACHE(maxsize=1)(lambda: None))


def _recorded_cache(fn: Any, maxsize: Any, typed: bool) -> Any:
    code = getattr(fn, "__code__", None)
    # A builtin, a class or a callable object has no code to label. The
    # standard library and installed packages are decided here, once, so that
    # their cached functions stay exactly what functools makes. Code with no
    # file of its own (a frozen module of the standard library, ``exec`` of a
    # string) is not the repository's either.
    if code is None or not os.path.isabs(code.co_filename) \
            or code.co_filename.startswith(_INSTALLED) \
            or "site-packages" in code.co_filename:
        return _REAL_LRU_CACHE(maxsize=maxsize, typed=typed)(fn)
    qualname = getattr(fn, "__qualname__", code.co_name)

    @functools.wraps(fn)
    def body(*args: Any, **kwargs: Any) -> Any:
        recorder = _STATE["recorder"]
        key = recorder.cache_key(code, qualname) if recorder is not None else None
        if key is None or not recorder.labels_cache_bodies():
            return fn(*args, **kwargs)
        with recorder.cache_body(key, _MAKE_KEY(args, kwargs, typed)):
            return fn(*args, **kwargs)

    cached = _REAL_LRU_CACHE(maxsize=maxsize, typed=typed)(body)

    @functools.wraps(fn)
    def call(*args: Any, **kwargs: Any) -> Any:
        recorder = _STATE["recorder"]
        if recorder is not None:
            key = recorder.cache_key(code, qualname)
            if key is not None:
                recorder.used_cache(key, lambda: _MAKE_KEY(args, kwargs, typed))
        return cached(*args, **kwargs)

    call.cache_info = cached.cache_info  # type: ignore[attr-defined]
    call.cache_clear = cached.cache_clear  # type: ignore[attr-defined]
    call.cache_parameters = cached.cache_parameters  # type: ignore[attr-defined]
    return call


def _lru_cache(maxsize: Any = 128, typed: bool = False) -> Any:
    """``functools.lru_cache``, with the body labelled and the calls recorded
    (see above). Both spellings: ``@lru_cache`` and ``@lru_cache(...)``."""
    if callable(maxsize) and isinstance(typed, bool):
        return _recorded_cache(maxsize, 128, typed)
    return lambda fn: _recorded_cache(fn, maxsize, typed)


functools.lru_cache = _lru_cache  # type: ignore[assignment]


# ── Work kept by hand (hypergumbo_core.kept_work) ───────────────────────────
#
# A cache written by hand (a dict filled on first use, a module global, a
# warning given once) has no decorator to replace. Such a function marks
# itself: ``kept_work.used(fn, entry)`` on every call and ``with
# kept_work.filling(fn, entry):`` around the work it keeps. Both are treated
# exactly as a cached function's call and body are, under the same name
# (``cache|<file>::<qualname>``), so the record and the fold need nothing new.
# The module finds this object when it is imported after this plugin; this
# plugin hands it over when the module was imported first.


class _KeptWork:
    """``hypergumbo_core.kept_work``'s recorder."""

    @staticmethod
    def _key(recorder: Any, fn: Any) -> Optional[str]:
        return recorder.cache_key(fn.__code__, fn.__qualname__)

    def used(self, fn: Any, entry: Any) -> None:
        recorder = _STATE["recorder"]
        key = self._key(recorder, fn) if recorder is not None else None
        if key is not None:
            recorder.used_cache(key, lambda: entry)

    def filling(self, fn: Any, entry: Any) -> Any:
        recorder = _STATE["recorder"]
        key = self._key(recorder, fn) if recorder is not None else None
        if key is None or not recorder.labels_cache_bodies():
            return contextlib.nullcontext()
        return recorder.cache_body(key, entry)


KEPT_WORK_RECORDER = _KeptWork()
_KEPT_WORK = sys.modules.get("hypergumbo_core.kept_work")
if _KEPT_WORK is not None:
    _KEPT_WORK.HOOK = KEPT_WORK_RECORDER  # type: ignore[attr-defined]

_real_getlines = linecache.getlines


def _getlines(filename: str, module_globals: Any = None) -> list[str]:
    """``linecache.getlines``, recording the caller as a reader of the file."""
    if isinstance(filename, str) and filename.endswith(".py") and not _busy():
        _route(CACHED_READ, filename, sys._getframe(1))
    return _real_getlines(filename, module_globals)


linecache.getlines = _getlines


# ── Watching the sites (sys.monitoring, Python 3.12+) ───────────────────────

_SITES: dict[str, dict[int, list[tuple[str, Optional[str]]]]] = {}
_TOOL = 4
_SELF = os.path.realpath(__file__)


def _sites_of(filename: str) -> dict[int, list[tuple[str, Optional[str]]]]:
    """The sites of one repository file, read once. This plugin's own file,
    anything installed and anything unreadable have none."""
    known = _SITES.get(filename)
    if known is None:
        known = {}
        if (filename.endswith(".py") and filename.startswith(_STATE["root"])
                and "site-packages" not in filename
                and os.path.realpath(filename) != _SELF):
            _OWN_WORK.busy = True
            try:
                with open(filename, encoding="utf-8") as handle:
                    known = sites(handle.read())
            except (OSError, UnicodeDecodeError):
                pass
            finally:
                _OWN_WORK.busy = False
        _SITES[filename] = known
    return known


def _on_start(code: types.CodeType, _offset: int) -> Any:
    """First run of a code object: watch its lines if it holds a site."""
    known = _sites_of(code.co_filename)
    if known and any(line in known for _, _, line in code.co_lines()):
        sys.monitoring.set_local_events(_TOOL, code, sys.monitoring.events.LINE)
    return sys.monitoring.DISABLE


def _on_line(code: types.CodeType, lineno: int) -> Any:
    """A watched line is about to run: record what each site on it reads."""
    here = _SITES.get(code.co_filename, {}).get(lineno)
    if here is None:
        return sys.monitoring.DISABLE
    frame = sys._getframe(1)
    for kind, subject in here:
        what = ANY
        if subject == _OWN:
            what = f"{code.co_filename}::{ANY}"
        elif subject is not None:
            _OWN_WORK.busy = True
            try:
                value = eval(subject, frame.f_globals, frame.f_locals)  # noqa: S307
                if kind == DOC:
                    what = "::".join(_doc_owner(value))
                else:
                    what = _line_owner(value)
            except Exception:  # unevaluable: it read ANY
                what = ANY
            finally:
                _OWN_WORK.busy = False
        _route(kind, what, frame)
    return None


def _watch_sites(on: bool) -> None:
    """Start or stop watching. Without ``sys.monitoring`` (Python < 3.12),
    or with the tool slot taken, nothing is watched and the record says so."""
    monitoring = getattr(sys, "monitoring", None)
    if monitoring is None or on == _STATE["watching"]:
        return
    if on:
        try:
            monitoring.use_tool_id(_TOOL, "source-reads")
        except ValueError:
            return
        monitoring.register_callback(_TOOL, monitoring.events.PY_START, _on_start)
        monitoring.register_callback(_TOOL, monitoring.events.LINE, _on_line)
        monitoring.set_events(_TOOL, monitoring.events.PY_START)
        _STATE["observing"] = True
    else:
        monitoring.set_events(_TOOL, 0)
        monitoring.free_tool_id(_TOOL)
    _STATE["watching"] = on


_watch_sites(True)


def pytest_configure(config: Any) -> None:
    out_dir = config.getoption("--source-reads-dir")
    # An xdist controller runs no test; its own spawns (the workers) and
    # reads (the coverage report) would only be unattributed noise.
    distributing = bool(config.getoption("numprocesses", None)) \
        and not hasattr(config, "workerinput")
    if out_dir and not distributing:
        config.pluginmanager.register(
            SourceReads(out_dir, str(config.rootpath),
                        config.getoption("--source-reads-hash-only"),
                        config.getoption("--source-reads-flush"),
                        plugins=config.pluginmanager),
            "source-reads")
    else:
        _STATE["buffering"] = False
        _EARLY.clear()
        _watch_sites(False)
        _STATE["observing"] = False
