# SPDX-License-Identifier: AGPL-3.0-or-later
"""Framework linker: Go spf13/cobra CLI command dispatch.

Bridges ``cobra.Command`` struct literals to their handler functions.
The ``github.com/spf13/cobra`` library dispatches CLI subcommand
handlers via callback fields (``RunE``, ``PreRunE``, etc.) on the
``cobra.Command`` struct. Runtime dispatch happens inside
``cobra.Command.Execute()``, which the analyzer cannot reach without
an explicit edge from the construction site to the handler.

Supported handler fields
------------------------
- ``Run``, ``RunE``
- ``PreRun``, ``PreRunE``
- ``PostRun``, ``PostRunE``
- ``PersistentPreRun``, ``PersistentPreRunE``
- ``PersistentPostRun``, ``PersistentPostRunE``

Matching strategy
-----------------
1. Scan ``.go`` files for the literal ``cobra.Command{`` (or the
   pointer form ``&cobra.Command{``) — this is the idiom used by every
   cobra-based CLI. Only files that also import
   ``github.com/spf13/cobra`` are considered.
2. In each such file, capture occurrences of the form
   ``FieldName: identifier`` on a line inside a ``cobra.Command{...}``
   literal (the literal's braces are matched, skipping braces in
   strings, runes, raw strings and comments; ``_cobra_literal_lines``),
   where ``FieldName`` is one of the handler fields above and
   ``identifier`` is a Go identifier (optionally
   package-qualified like ``pkg.runCmd``). A ``Run: f`` of another
   struct in the same file is not cobra's (WI-movur). Lines whose value
   starts with ``func`` are ignored — those are inline function
   literals, already reachable via containment.
3. For each captured ``(field, identifier)`` pair, resolve
   ``identifier`` to a GO Symbol via ``ctx.find_symbols_by_name`` (the
   field holds a Go func value, so a same-named Python / JS symbol is a
   name coincidence, WI-gopok) and emit
   a ``dispatches_to`` edge from the enclosing function to the handler.
   When the cobra.Command literal is at package level (inside a
   ``var … = &cobra.Command{…}`` declaration), the edge source is the
   enclosing variable symbol, and the file only when no variable
   encloses the line (WI-movur: the file node, which spans every line,
   used to be found first).
4. A resolved handler gets confidence 0.85. When the name resolves to
   more than one symbol (a cross-package short-name collision, INV-zuhub),
   every candidate gets an edge at confidence 0.5 with
   ``meta["disambiguation_fallback"] = True`` (see ``is_fallback`` in
   ``go_cobra_linker``).

Why regex and not tree-sitter
-----------------------------
Cobra struct literals are a narrow syntactic pattern — we only need to
match the ``FieldName: identifier`` shape inside the brace pair that
follows ``cobra.Command{``. A tree-sitter query would walk the full
composite-literal syntax, which is overkill for a five-line regex with
existing sibling linkers (``otp.py``, ``http.py``,
``database_query.py``) establishing the convention. The regex is
intentionally conservative: it skips function literals and does not
track brace nesting at all.

Why ``dispatches_to`` edges
---------------------------
The handler is NOT directly called from the construction site. Cobra
calls it later from within ``Execute()``. ``dispatches_to`` is the
schema-correct edge type for "runtime dispatch picks one of these at
call time" — the same edge type used by the decorator-dispatch linker
for registry-based dispatch. BFS over ``dispatches_to`` is how
dead-code-maybe's forward slice crosses the framework boundary.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

from ..discovery import find_non_test_files
from ..ir import AnalysisRun, Edge, PASS_VERSION, make_pass_id
from ..pass_silence import silence_reason_for_candidates
from .registry import LinkerActivation, LinkerContext, LinkerResult, register_linker
from ._text_filters import read_masked_source

PASS_ID = make_pass_id("go-cobra-linker")

# Handler field names on cobra.Command that take a function reference.
# Listed explicitly (rather than a regex alternation inside a larger
# regex) so the match group captures the exact field name for
# edge metadata.
_HANDLER_FIELDS = (
    "Run",
    "RunE",
    "PreRun",
    "PreRunE",
    "PostRun",
    "PostRunE",
    "PersistentPreRun",
    "PersistentPreRunE",
    "PersistentPostRun",
    "PersistentPostRunE",
)

# Languages a cobra handler field can denote (WI-gopok): ``RunE: runCmd``
# assigns a Go func value, so only a Go symbol can be the handler.
_HANDLER_LANGUAGES = frozenset({"go"})

# Anchor: match both ``cobra.Command{`` and ``&cobra.Command{``.
# Used only to decide whether a file is a cobra client; the handler
# match below is brace-agnostic and runs over the full file.  Compiled
# as a bytes pattern because callers pass raw file contents.
_COBRA_COMMAND_ANCHOR = re.compile(rb"\bcobra\.Command\s*\{")

# Matches ``FieldName: identifier`` where FieldName is one of the
# handler fields and identifier is a Go identifier (optionally
# package-qualified). A trailing comma or close-brace must follow so
# we don't accidentally match method-call chains. Lines whose value is
# ``func(`` are ignored inside the caller, not the regex, so we can
# still log them if debugging.
_FIELD_ASSIGN_PATTERN = re.compile(
    rb"\b(?P<field>"
    + "|".join(_HANDLER_FIELDS).encode()
    + rb")\s*:\s*"
    rb"(?P<handler>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?)"
    rb"\s*(?:,|\}|$)",
)

_COBRA_IMPORT_MARKER = re.compile(
    rb'"github\.com/spf13/cobra"',
)


def _file_imports_cobra(source: bytes) -> bool:
    """Return True if *source* imports ``github.com/spf13/cobra``."""
    return _COBRA_IMPORT_MARKER.search(source) is not None


def _find_handler_assignments(
    source: bytes,
) -> list[tuple[str, str, int]]:
    """Locate ``FieldName: handler`` inside cobra.Command literals.

    Returns a list of ``(field, handler_identifier, line_number)``
    tuples. Only yields sites that sit in a file containing at least
    one ``cobra.Command{`` anchor (caller ensures this); does not
    verify the match is textually inside a matching brace pair —
    cobra.Command struct literal is idiomatic and the field names are
    distinctive enough that false positives are rare, and would be
    filtered at resolution time anyway (unknown handler → no edge).

    A handler value of ``func`` (an inline function literal) or
    ``nil`` is skipped: the first is already reachable via
    containment, and the second is a no-op registration.
    """
    results: list[tuple[str, str, int]] = []
    for m in _FIELD_ASSIGN_PATTERN.finditer(source):
        # Line number (1-based) of the match start.
        line = source.count(b"\n", 0, m.start()) + 1
        field = m.group("field").decode("utf-8", errors="replace")
        handler = m.group("handler").decode("utf-8", errors="replace")
        if not handler or handler in {"nil", "func"}:
            continue
        results.append((field, handler, line))
    return results


def _cobra_literal_lines(source: bytes) -> list[tuple[int, int]]:
    """1-based first and last line of each ``cobra.Command{...}`` literal.

    The closing brace is found by counting braces from the anchor's ``{``,
    skipping what is between the quotes of a string, rune or raw string and
    what a ``//`` or ``/* */`` comment holds. An unclosed literal runs to the
    end of the file.
    """
    spans: list[tuple[int, int]] = []
    for match in _COBRA_COMMAND_ANCHOR.finditer(source):
        close = _closing_brace(source, match.end() - 1)
        spans.append((
            source.count(b"\n", 0, match.start()) + 1,
            source.count(b"\n", 0, close) + 1,
        ))
    return spans


def _closing_brace(source: bytes, opening: int) -> int:
    """Offset of the ``}`` that closes the ``{`` at ``opening`` (or the end)."""
    depth = 0
    i = opening
    while i < len(source):
        if source.startswith(b"//", i):
            newline = source.find(b"\n", i)
            i = len(source) if newline < 0 else newline
            continue
        if source.startswith(b"/*", i):
            end = source.find(b"*/", i + 2)
            i = len(source) if end < 0 else end + 2
            continue
        char = source[i:i + 1]
        if char in (b'"', b"'", b"`"):
            i += 1
            while i < len(source) and source[i:i + 1] != char:
                i += 2 if char != b"`" and source[i:i + 1] == b"\\" else 1
        elif char == b"{":
            depth += 1
        elif char == b"}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return len(source)


def _find_go_files(repo_root: Path):
    """Yield all ``.go`` files under the repo, respecting default excludes."""
    yield from find_non_test_files(
        repo_root,
        patterns=["*.go"],
    )


@register_linker(
    "go-cobra-linker",
    priority=45,
    description="Go spf13/cobra CLI command dispatch (RunE, PreRunE, etc.)",
    activation=LinkerActivation(always=True),
    # CNF: cobra is Go-only.
    depends_on=[["go"]],
)
def go_cobra_linker(ctx: LinkerContext) -> LinkerResult:
    """Emit ``dispatches_to`` edges from cobra.Command sites to handlers.

    No-ops when the repo has no Go files. Each emitted edge is
    deduplicated by (src, dst, edge_type) so that multiple cobra.Command
    literals referencing the same handler from the same enclosing
    function do not produce duplicate edges.
    """
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    if "go" not in ctx.detected_languages:
        run.duration_ms = 0
        return LinkerResult(run=run)

    edges: list[Edge] = []
    seen_pairs: set[tuple[str, str]] = set()
    # WI-lisan: every cobra.Command handler assignment the scan finds.
    found_assignments: list[tuple[str, str, int]] = []
    files_analyzed = 0
    files_skipped = 0

    for file_path in _find_go_files(ctx.repo_root):
        try:
            # Comments masked (INV-lafop): a pattern in prose is no registration.
            source = read_masked_source(file_path, language="go").encode(
                "utf-8", errors="replace",
            )
        except (OSError, IOError) as e:  # pragma: no cover
            files_skipped += 1
            run.record_failed_file(
                str(file_path.relative_to(ctx.repo_root)),
                f"{type(e).__name__}: {e}",
            )
            continue

        # Cheap pre-filter: both the anchor "cobra.Command{" and the
        # spf13/cobra import must be present. Skip otherwise.
        if not _COBRA_COMMAND_ANCHOR.search(source):
            files_analyzed += 1
            continue
        if not _file_imports_cobra(source):
            files_analyzed += 1
            continue

        literal_lines = _cobra_literal_lines(source)
        assignments = [
            found for found in _find_handler_assignments(source)
            if any(first <= found[2] <= last for first, last in literal_lines)
        ]
        found_assignments.extend(assignments)
        if not assignments:
            files_analyzed += 1
            continue

        for field, handler_name, line in assignments:
            # Resolve handler. Try the bare name first; if the
            # analyzer records receiver-qualified method names
            # (``Type.Method``), strip the package prefix and retry.
            candidates = ctx.find_symbols_by_name(
                handler_name, languages=_HANDLER_LANGUAGES,
            )
            if not candidates and "." in handler_name:
                candidates = ctx.find_symbols_by_name(
                    handler_name.split(".", 1)[-1],
                    languages=_HANDLER_LANGUAGES,
                )
            if not candidates:
                continue

            # Find the enclosing function. If the cobra.Command literal
            # is outside any function (e.g., a package-level var init),
            # fall back to the enclosing variable symbol — the most
            # common Go cobra pattern is ``var rootCmd = &cobra.Command{…}``.
            # The FILE node spans every line, so it is asked for last: a
            # package-level literal's edge starts at its variable (WI-movur).
            enclosing = ctx.find_enclosing_symbol(
                str(file_path), line, kinds=("function", "method", "class", "module"),
            )
            if enclosing is None:
                enclosing = ctx.find_enclosing_symbol(
                    str(file_path), line, kinds=("variable",),
                )
            if enclosing is None:
                enclosing = ctx.find_enclosing_symbol(
                    str(file_path), line, kinds=("file",),
                )
            if enclosing is None:
                continue

            # INV-zuhub: when ``find_symbols_by_name(handler_name)``
            # yields more than one in-tree candidate (cross-package
            # short-name collision — common in Go where multiple
            # packages each declare a ``Run`` / ``Execute`` /
            # ``Validate`` handler), the cobra dispatch target is
            # unresolvable from the assignment alone. Every emitted
            # edge in such a batch is a simple-name fallback.
            is_fallback = len(candidates) > 1
            for handler_sym in candidates:
                pair = (enclosing.id, handler_sym.id)
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                confidence = 0.5 if is_fallback else 0.85
                edge_meta: dict[str, object] = {
                    "cobra_field": field,
                    "handler_name": handler_name,
                    "framework_dispatch": "cobra",
                }
                if is_fallback:
                    edge_meta["disambiguation_fallback"] = True
                edges.append(
                    Edge.create(
                        src=enclosing.id,
                        dst=handler_sym.id,
                        edge_type="dispatches_to",
                        confidence=confidence,
                        line=line,
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        evidence_type="ast_call_direct",
                        meta=edge_meta,
                        # derived-from endpoints: the enclosing symbol plus a handler-name match;
                        #   both strings are in meta
                        derived_from=[enclosing.id, handler_sym.id],
                    ),
                )

        files_analyzed += 1

    run.files_analyzed = files_analyzed
    run.files_skipped = files_skipped
    if files_analyzed:  # none read: the orchestrator's no_candidate_files
        run.silence_reason = silence_reason_for_candidates(found_assignments)
    run.duration_ms = int((time.time() - start_time) * 1000)
    return LinkerResult(run=run, edges=edges)
