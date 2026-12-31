# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bridge linker: Tauri IPC for connecting TypeScript/JavaScript invoke() calls to Rust commands.

This linker creates ``calls`` edges (tagged ``meta.protocol="ipc"``) between
TypeScript/JavaScript code that calls Rust functions via Tauri's IPC bridge
(``invoke('command_name', ...)``) and the Rust functions annotated with
``#[tauri::command]``. The IPC / specta distinction lives in ``meta``, not
in the edge type (audit-findings 0002/0014).

How It Works
------------
Four-phase detection:

1. **Rust side**: Iterates all Rust symbols to find functions with
   ``#[tauri::command]`` in their ``meta.annotations``. Builds a command map
   keyed by the exported command name:
   - Default: the Rust function name (snake_case)
   - ``rename_all = "camelCase"``: converts ``get_user_data`` → ``getUserData``
   - ``rename = "customName"``: explicit override

2. **TS/JS side (direct invokes)**: Scans source files for invoke patterns
   with literal command names. Handles three invoke function forms:
   - ``invoke('cmd')`` — standard ``@tauri-apps/api`` import
   - ``TAURI_INVOKE("cmd")`` — tauri-specta generated bindings
   - ``__TAURI_INVOKE__('cmd')`` — older specta / internal Tauri API

3. **TS/JS side (specta wrapper resolution)**: Detects tauri-specta generated
   wrapper files — files that export functions, or const objects with methods,
   whose bodies call ``invoke`` / ``TAURI_INVOKE`` / ``__TAURI_INVOKE__``
   (e.g., ``export function takeScreenshot() { return TAURI_INVOKE("take_screenshot") }``).
   Scans other TS/JS files for relative (``./`` / ``../``) imports from these
   wrapper files (path-alias imports are not followed), and creates ``calls``
   edges (tagged ``meta.framework_dispatch="specta_wrapper"``) from a synthetic
   ``ipc_caller`` node minted per (importing file, imported wrapper name) to
   the synthetic ``ipc_publisher`` node. This closes the "last mile" gap: TS components
   calling ``commands.startRecording()`` are linked through to Rust
   handlers.

4. **Rust→TS events**: Scans Rust files for ``emit`` / ``emit_all`` /
   ``emit_to`` and TS/JS files for ``listen`` / ``once``, then creates
   ``event_publishes`` edges (tagged ``meta.channel_kind="ipc"``,
   ``meta.framework_dispatch="tauri_emit_listen"``) between matching event
   channel names, along with synthetic event-subscriber nodes. This phase
   runs only when step 1 found at least one ``#[tauri::command]`` function;
   with no commands the linker returns before scanning for events.

After building both maps, the linker creates ``calls`` edges
(``meta.protocol="ipc"``) from synthetic TS/JS-side sources to the matching
Rust command functions, and ``calls`` edges
(``meta.framework_dispatch="specta_wrapper"``) from synthetic ``ipc_caller``
nodes in TS/JS files that import specta wrappers to the ipc_publisher nodes.

Why This Design
---------------
- Tauri ``invoke()`` uses string literal command names that are not statically
  analyzable by the JS/TS tree-sitter parser as call targets. The JS analyzer
  creates a call edge to ``invoke`` itself, not to the Rust function.
- Source scanning with regex is sufficient: ``invoke('literal')`` is a rigid
  pattern and Tauri apps consistently use it.
- The ``#[tauri::command]`` attribute is captured by the Rust analyzer's
  annotation extraction, so no additional Rust source scanning is needed.
- Specta wrapper resolution uses a two-pass approach: first identify wrapper
  files (files with an ``export function`` whose body, or an
  ``export const X = {...}`` object whose method bodies, call ``invoke`` /
  ``TAURI_INVOKE`` / ``__TAURI_INVOKE__`` with a literal command), then scan
  relative imports pointing at those files and resolve imported names to
  command names.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path


from .. import resolved_by
from ..analyze.base import make_symbol_id, mint_stand_in_fingerprint
from ..framework_roles import REGISTERED
from ..ir import AnalysisRun, Edge, NodeId, PASS_VERSION, Span, Symbol, make_pass_id
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerRequirement,
    LinkerResult,
    register_linker,
)
from ._text_filters import js_ts_language_from_path, read_masked_source

PASS_ID = make_pass_id("tauri-ipc-linker")

# Matches invoke(), TAURI_INVOKE(), and __TAURI_INVOKE__() with string
# literal command names. Also handles TypeScript generics like invoke<T>().
#
# Matched patterns:
#   invoke('command')              - standard Tauri API
#   invoke<Type>('command')        - TypeScript generic form
#   TAURI_INVOKE("command")        - tauri-specta generated bindings
#   TAURI_INVOKE<T>("command")     - tauri-specta with generics
#   __TAURI_INVOKE__('command')    - older specta / internal Tauri API
#
# Group 1 captures the command name string.
_INVOKE_PATTERN = re.compile(
    r"""(?:__TAURI_INVOKE__|TAURI_INVOKE|invoke)\s*(?:<[^>]*>)?\s*\(\s*['"`]([a-zA-Z0-9_:|\-]+)['"`]""",
)


# Matches `export function funcName(...)` followed by TAURI_INVOKE("cmd")
# within the same function body. Used to build wrapper-name → command-name maps
# for specta-generated binding files.
#
# Group 1: the exported function name
# Group 2: the command name string passed to TAURI_INVOKE/invoke
_SPECTA_WRAPPER_PATTERN = re.compile(
    r"""export\s+(?:async\s+)?function\s+(\w+)\s*\([^)]*\)\s*"""
    r"""(?::\s*[^{]*)?\{[^}]*?"""
    r"""(?:__TAURI_INVOKE__|TAURI_INVOKE|invoke)\s*(?:<[^>]*>)?\s*\(\s*['"`]([a-zA-Z0-9_:|\-]+)['"`]""",
)

# Matches `export const objName = { ... }` — the object-method form of specta wrappers.
# Group 1: the exported const name (e.g., "commands")
# Group 2: the object body (everything between the outer braces)
_SPECTA_OBJ_PATTERN = re.compile(
    r"""export\s+const\s+(\w+)\s*=\s*\{""",
)

# Matches object method wrappers inside an exported const object body:
#   async methodName(args) { ... TAURI_INVOKE("cmd") }
#   methodName: (args) => TAURI_INVOKE("cmd")
# Group 1: the method name
# Group 2: the command name string
# Matches the start of a method definition inside an exported object.
# Anchored to line start (after optional whitespace) so it doesn't match
# function calls like TAURI_INVOKE(...) inside method bodies.
# Group 1: method name
# Used by _extract_obj_methods() to split object body into per-method chunks.
_SPECTA_OBJ_METHOD_START = re.compile(
    r"""(?:^|[,\n])\s*(?:async\s+)?(\w+)\s*(?:\([^)]*\)|:\s*(?:async\s+)?\([^)]*\))""",
)

# Simple pattern to find an invoke call within a method body.
# Group 1: command name
_INVOKE_IN_BODY = re.compile(
    r"""(?:__TAURI_INVOKE__|TAURI_INVOKE|invoke)\s*(?:<[^>]*>)?\s*\(\s*['"`]([a-zA-Z0-9_:|\-]+)['"`]""",
)

# Matches import statements from a relative path:
#   import { func1, func2 } from './bindings'
#   import * as commands from './bindings'
#   import { func } from './bindings.ts'
# Group 1 (named imports): the specifier list inside braces, or None
# Group 2 (namespace import): the namespace alias after "* as", or None
# Group 3: the import path
# ---- Phase 5 patterns: Rust→TS event emission ----

# Matches Rust emit/emit_all/emit_to patterns with string literal event names:
#   window.emit("event-name", payload)
#   handle.emit_all("event-name", payload)
#   app.emit_to("label", "event-name", payload)     (Tauri v2)
#   Emitter::emit(&self, "event-name", payload)      (trait-based)
# Group 1: the event name string.
_RUST_EMIT_PATTERN = re.compile(
    r"""(?:"""
    r"""\.emit(?:_all)?\s*\(\s*['"]([a-zA-Z0-9_:\-]+)['"]"""
    r"""|"""
    r"""\.emit_to\s*\(\s*['"][^'"]*['"]\s*,\s*['"]([a-zA-Z0-9_:\-]+)['"]"""
    r"""|"""
    r"""Emitter::emit\s*\([^,]*,\s*['"]([a-zA-Z0-9_:\-]+)['"]"""
    r""")""",
)

# Matches TS/JS listen/once patterns:
#   listen('event-name', handler)
#   once('event-name', handler)
#   appWindow.listen('event-name', handler)
#   window.listen('event-name', handler)
# Group 1: the event name string.
_TS_LISTEN_PATTERN = re.compile(
    r"""(?:\w+\.)?(?:listen|once)\s*(?:<[^>]*>)?\s*\(\s*['"]([a-zA-Z0-9_:\-]+)['"]""",
)

_TS_IMPORT_PATTERN = re.compile(
    r"""import\s+(?:"""
    r"""(?!type\s)"""  # skip `import type`
    r"""(?:"""
    r"""\{([^}]+)\}"""  # named imports: { func1, func2 }
    r"""|"""
    r"""\*\s+as\s+(\w+)"""  # namespace import: * as commands
    r""")"""
    r"""\s+from\s+['"]([^'"]+)['"])""",
)


def _snake_to_camel(name: str) -> str:
    """Convert snake_case to camelCase.

    Examples:
        get_user_data -> getUserData
        greet -> greet  (no change)
    """
    parts = name.split("_")
    return parts[0] + "".join(p.capitalize() for p in parts[1:])


@dataclass
class TauriIPCLinkResult:
    """Result of Tauri IPC linking."""

    edges: list[Edge] = field(default_factory=list)
    symbols: list[Symbol] = field(default_factory=list)
    run: AnalysisRun | None = None


def _find_tauri_commands(
    rust_symbols: list[Symbol],
) -> dict[str, Symbol]:
    """Build command name → Symbol map from Rust #[tauri::command] functions.

    A single Rust function may be registered under multiple names:
    - The raw function name (default)
    - camelCase-converted name (if rename_all="camelCase")
    - Explicit rename (if rename="customName")
    """
    command_map: dict[str, Symbol] = {}

    for sym in rust_symbols:
        if sym.language != "rust":
            continue
        if sym.kind not in ("function", "method"):
            continue
        if sym.meta is None:
            continue

        annotations = sym.meta.get("annotations")
        if not annotations or not isinstance(annotations, list):
            continue

        is_tauri_command = False
        rename_all = None
        explicit_rename = None

        for ann in annotations:
            if not isinstance(ann, dict):
                continue  # pragma: no cover
            name = ann.get("name", "")
            if name in ("tauri::command", "command"):
                is_tauri_command = True
                kwargs = ann.get("kwargs", {})
                if "rename_all" in kwargs:
                    rename_all = kwargs["rename_all"]
                if "rename" in kwargs:
                    explicit_rename = kwargs["rename"]

        if not is_tauri_command:
            continue

        # Register under the raw function name (always)
        command_map[sym.name] = sym

        # Register under camelCase name if rename_all is set
        if rename_all == "camelCase":
            camel_name = _snake_to_camel(sym.name)
            if camel_name != sym.name:
                command_map[camel_name] = sym

        # Register under explicit rename if set
        if explicit_rename and isinstance(explicit_rename, str):
            command_map[explicit_rename] = sym

    return command_map


def _scan_ts_js_file_for_invoke(
    file_path: Path,
) -> list[str]:
    """Scan a TypeScript/JavaScript file for Tauri invoke() calls.

    Returns a list of command names found in invoke('command_name') calls.
    For plugin invokes like invoke('plugin:name|command'), returns the
    command portion after the pipe.
    """
    try:
        content = read_masked_source(file_path, encoding="utf-8", errors="replace")
    except OSError:  # pragma: no cover - defensive for I/O errors
        return []

    commands: list[str] = []
    for match in _INVOKE_PATTERN.finditer(content):
        raw_cmd = match.group(1)
        # Handle plugin pattern: invoke('plugin:name|command')
        if "|" in raw_cmd:
            raw_cmd = raw_cmd.split("|", 1)[1]
        commands.append(raw_cmd)

    return commands


def _extract_obj_methods(obj_body: str) -> list[tuple[str, str]]:
    """Extract (method_name, method_body) pairs from an object literal body.

    Uses brace-depth tracking to correctly delimit each method body, handling
    nested braces from object arguments (e.g., ``TAURI_INVOKE("cmd", { key })``).
    Arrow functions without braces are delimited by the next comma or end of body.
    """
    results: list[tuple[str, str]] = []
    # Find all method start positions
    starts = list(_SPECTA_OBJ_METHOD_START.finditer(obj_body))
    for m in starts:
        method_name = m.group(1)
        # The method body starts after the matched signature
        body_start = m.end()
        # Scan forward to find the method boundary.
        # For brace-delimited bodies: find the opening { and track depth.
        # For arrow functions without braces: delimit at top-level comma or end.
        pos = body_start
        # Skip whitespace and optional return type annotation up to { or =>
        found_brace = False
        while pos < len(obj_body):
            ch = obj_body[pos]
            if ch == "{":
                # Brace-delimited method body
                depth = 1
                pos += 1
                while pos < len(obj_body) and depth > 0:
                    if obj_body[pos] == "{":
                        depth += 1
                    elif obj_body[pos] == "}":
                        depth -= 1
                    pos += 1
                found_brace = True
                break
            if ch == "=" and pos + 1 < len(obj_body) and obj_body[pos + 1] == ">":
                # Arrow function — body follows =>
                pos += 2
                break
            pos += 1

        if found_brace:
            body_end = pos
        else:
            # Arrow without braces: scan to next top-level comma or end
            depth = 0
            body_end = pos
            while body_end < len(obj_body):
                ch = obj_body[body_end]
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
                elif ch == "," and depth == 0:
                    break
                body_end += 1

        results.append((method_name, obj_body[body_start:body_end]))
    return results


def _scan_specta_wrappers(
    file_path: Path,
) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    """Scan a specta-generated file for wrapper-name → command-name mappings.

    Detects two forms of specta bindings:

    1. Function exports (older specta style)::

        export function takeScreenshot() { return TAURI_INVOKE("take_screenshot") }

    2. Object method exports (newer specta style)::

        export const commands = {
            async takeScreenshot() { return await TAURI_INVOKE("take_screenshot") },
        };

    Returns:
        A tuple of (flat_wrappers, obj_wrappers) where:
        - flat_wrappers: {func_name: cmd_name} for function-level exports
        - obj_wrappers: {obj_name: {method_name: cmd_name}} for object exports
    """
    try:
        content = read_masked_source(file_path, encoding="utf-8", errors="replace")
    except OSError:  # pragma: no cover - defensive for I/O errors
        return {}, {}

    flat_wrappers: dict[str, str] = {}
    obj_wrappers: dict[str, dict[str, str]] = {}

    # Phase A: Detect function-level wrappers
    for match in _SPECTA_WRAPPER_PATTERN.finditer(content):
        func_name = match.group(1)
        raw_cmd = match.group(2)
        if "|" in raw_cmd:
            raw_cmd = raw_cmd.split("|", 1)[1]
        flat_wrappers[func_name] = raw_cmd

    # Phase B: Detect object-method wrappers (e.g., export const commands = { ... })
    for obj_match in _SPECTA_OBJ_PATTERN.finditer(content):
        obj_name = obj_match.group(1)
        obj_start = obj_match.end()  # position right after the opening {

        # Find the matching closing brace. We track brace depth since
        # method bodies contain their own braces.
        depth = 1
        pos = obj_start
        while pos < len(content) and depth > 0:
            ch = content[pos]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
            pos += 1

        if depth != 0:
            continue  # pragma: no cover - defensive for malformed input

        obj_body = content[obj_start:pos - 1]

        methods: dict[str, str] = {}
        for method_name, method_body in _extract_obj_methods(obj_body):
            invoke_match = _INVOKE_IN_BODY.search(method_body)
            if invoke_match:
                raw_cmd = invoke_match.group(1)
                if "|" in raw_cmd:
                    raw_cmd = raw_cmd.split("|", 1)[1]
                methods[method_name] = raw_cmd

        if methods:
            obj_wrappers[obj_name] = methods

    return flat_wrappers, obj_wrappers


def _resolve_import_path(
    import_path: str,
    importer_dir: Path,
) -> Path | None:
    """Resolve a relative import path to an absolute file path.

    Tries the path as-is first, then with common TS/JS extensions.
    Returns None if unresolvable or not a relative import.
    """
    if not import_path.startswith("."):
        return None

    base = importer_dir / import_path
    # Try exact path first (e.g., import from './bindings.ts')
    if base.exists() and base.is_file():
        return base

    # Try appending common extensions (for extensionless imports)
    for ext in (".ts", ".tsx", ".js", ".jsx"):
        candidate = Path(str(base) + ext)
        if candidate.exists() and candidate.is_file():
            return candidate

    return None


def _scan_imports_from_wrapper(
    file_path: Path,
    wrapper_paths: set[str],
    wrapper_maps: dict[str, dict[str, str]],
    obj_wrapper_maps: dict[str, dict[str, dict[str, str]]],
) -> list[tuple[str, str]]:
    """Scan a TS/JS file for imports from known specta wrapper files.

    Args:
        file_path: The file to scan for import statements.
        wrapper_paths: Set of absolute path strings for known wrapper files.
        wrapper_maps: Maps absolute wrapper path → {func_name: cmd_name}
            for function-level exports.
        obj_wrapper_maps: Maps absolute wrapper path → {obj_name: {method: cmd}}
            for object-method exports.

    Returns:
        List of (wrapper_func_name, command_name) pairs imported in this file.
    """
    try:
        content = read_masked_source(file_path, encoding="utf-8", errors="replace")
    except OSError:  # pragma: no cover - defensive for I/O errors
        return []

    results: list[tuple[str, str]] = []
    importer_dir = file_path.parent

    for match in _TS_IMPORT_PATTERN.finditer(content):
        named_specs = match.group(1)  # e.g., "getUser, saveUser as save"
        namespace = match.group(2)     # e.g., "commands"
        import_path = match.group(3)   # e.g., "./bindings"

        resolved = _resolve_import_path(import_path, importer_dir)
        if resolved is None:
            continue

        abs_resolved = str(resolved.resolve())
        if abs_resolved not in wrapper_paths:
            continue

        flat_map = wrapper_maps.get(abs_resolved, {})
        obj_map = obj_wrapper_maps.get(abs_resolved, {})

        if not flat_map and not obj_map:
            continue  # pragma: no cover

        if named_specs:
            # Named imports: { getUser, saveUser as save }
            for spec in named_specs.split(","):
                spec = spec.strip()
                if not spec:
                    continue
                parts = spec.split()
                original_name = parts[0] if parts else ""

                # Check flat function wrappers first
                if original_name in flat_map:
                    results.append((original_name, flat_map[original_name]))
                # Check if importing an exported object (e.g., { commands })
                elif original_name in obj_map:
                    # Treat as namespace: all methods become accessible
                    for method_name, cmd_name in obj_map[original_name].items():
                        results.append((method_name, cmd_name))

        elif namespace:
            # Namespace import: * as commands
            # All wrapper functions are accessible via commands.funcName()
            for func_name, cmd_name in flat_map.items():
                results.append((func_name, cmd_name))
            # Also include all methods from all exported objects
            for _obj_name, methods in obj_map.items():
                for method_name, cmd_name in methods.items():
                    results.append((method_name, cmd_name))

    return results


def _scan_rust_file_for_emit(file_path: Path) -> list[str]:
    """Scan a Rust source file for emit/emit_all/emit_to event names.

    Returns a list of event name strings found in the file.
    """
    try:
        content = read_masked_source(file_path, errors="replace")
    except OSError:  # pragma: no cover
        return []

    events: list[str] = []
    for m in _RUST_EMIT_PATTERN.finditer(content):
        # Groups: (1) emit/emit_all name, (2) emit_to name, (3) Emitter::emit name
        event = m.group(1) or m.group(2) or m.group(3)
        if event:
            events.append(event)
    return events


def _scan_ts_js_file_for_listen(file_path: Path) -> list[str]:
    """Scan a TS/JS source file for listen/once event names.

    Returns a list of event name strings found in the file.
    """
    try:
        content = read_masked_source(file_path, errors="replace")
    except OSError:  # pragma: no cover
        return []

    events: list[str] = []
    for m in _TS_LISTEN_PATTERN.finditer(content):
        event = m.group(1)
        if event:
            events.append(event)
    return events


def _stand_in_name(name: str, role: str) -> str:
    """A stand-in's ``Symbol.name``: ``<role>:<name>`` (``ipc_publisher:greet``);
    the bare command or event is ``meta["tauri_command"]`` /
    ``meta["tauri_event"]``."""
    return f"{role}:{name}"


def _stand_in_id(lang: str, path: str, name: str, role: str) -> NodeId:
    """The node id of a stand-in this linker mints for a file.

    ADR-0036 Ruling 2: the kind slot is the Symbol's kind, ``function``. The
    role (``ipc_publisher`` / ``ipc_caller`` / ``event_emitter`` /
    ``event_listener``) used to sit there, a word no symbol kind has. It is in
    the NAME (:func:`_stand_in_name`), and the name is the name slot (Ruling
    1): these ids are keyed by file with a ``0-0`` span, so without it a file
    that invokes command ``sync`` and listens for event ``sync`` would mint one
    id twice.
    """
    return make_symbol_id(lang, path, 0, 0, _stand_in_name(name, role), "function")


def link_tauri_ipc(
    repo_root: Path,
    ts_js_symbols: list[Symbol],
    rust_symbols: list[Symbol],
) -> TauriIPCLinkResult:
    """Link Tauri invoke() calls to their Rust #[tauri::command] functions.

    Args:
        repo_root: Repository root path.
        ts_js_symbols: TypeScript/JavaScript symbols from analyzers.
        rust_symbols: Rust symbols from analyzers.

    Returns:
        TauriIPCLinkResult with ``calls`` edges (``meta.framework_dispatch`` =
        ``"tauri_invoke"`` or ``"specta_wrapper"``) and ``event_publishes``
        edges (``meta.framework_dispatch="tauri_emit_listen"``).
    """
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    result_edges: list[Edge] = []
    result_symbols: list[Symbol] = []
    seen_publisher_ids: set[str] = set()

    # Phase 1: Build command map from Rust symbols
    command_map = _find_tauri_commands(rust_symbols)
    if not command_map:
        run.duration_ms = int((time.time() - start_time) * 1000)
        return TauriIPCLinkResult(edges=[], run=run)

    # Phase 2: Scan TS/JS files for invoke() calls
    # Deduplicate by file path
    seen_paths: set[str] = set()
    ts_js_files: list[Path] = []
    for sym in ts_js_symbols:
        if sym.language not in ("javascript", "typescript"):
            continue
        if sym.path in seen_paths:
            continue
        seen_paths.add(sym.path)

        file_path = Path(sym.path)
        if not file_path.is_absolute():
            file_path = repo_root / file_path
        ts_js_files.append(file_path)

    # Phase 3: Match invoke calls to Rust commands
    seen_edges: set[tuple[str, str]] = set()  # (file_path, command_name)

    for file_path in ts_js_files:
        if not file_path.exists():
            continue

        invoke_commands = _scan_ts_js_file_for_invoke(file_path)

        for cmd_name in invoke_commands:
            target_sym = command_map.get(cmd_name)
            if target_sym is None:
                continue

            dedup_key = (str(file_path), cmd_name)
            if dedup_key in seen_edges:
                continue
            seen_edges.add(dedup_key)

            # Build a synthetic source ID for the TS/JS invoke call site.
            # Use the file path as-is from the symbol to maintain consistency
            # with the rest of the behavior map.
            rel_path = str(file_path)
            # Try to make relative to repo root for cleaner IDs
            try:
                rel_path = str(file_path.relative_to(repo_root))
            except ValueError:
                pass

            # The host file's language, not a literal (ADR-0031 Class B via
            # js_ts_language_from_path): a fixed `typescript:` prefix would
            # give a .js frontend ids with no typescript node behind them
            # (WI-dovog).
            host_language = js_ts_language_from_path(Path(rel_path))
            src_id = _stand_in_id(host_language, rel_path, cmd_name, "ipc_publisher")

            # Create synthetic Symbol node for the IPC publisher so the
            # slicer's BFS can traverse through it. Without this node,
            # reverse slices from Rust handlers would dead-end because
            # node_by_id.get(edge.src) returns None.
            if src_id not in seen_publisher_ids:
                seen_publisher_ids.add(src_id)
                # ADR-0031 Class B: synthetic stand-in for a Tauri invoke
                # publisher.
                result_symbols.append(Symbol(
                    id=src_id,
                    stable_id=None,
                    shape_id=None,
                    display_label=f"invoke('{cmd_name}')",  # ADR-0032
                    fingerprint=mint_stand_in_fingerprint(src_id),
                    # Canonical kind="function"; the role is carried in
                    # meta["framework_role"] (ADR-0027, audit-findings 0013).
                    kind="function",
                    name=_stand_in_name(cmd_name, "ipc_publisher"),
                    path=rel_path,
                    language=None,
                    discovery_language=host_language,
                    protocol_origin="tauri_ipc",
                    span=Span(start_line=0, end_line=0, start_col=0, end_col=0),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta={
                        "tauri_command": cmd_name,
                        "framework_role": "ipc_publisher",
                    },
                    # NO supply_chain_tier stamp: the tier names supply-chain
                    # distance only. _classify_symbols recognizes this node as
                    # a protocol stand-in by its protocol_origin marker and
                    # gives it its file's distance (INV-bonup, ADR-0041 §1).
                    supply_chain_reason="synthetic IPC bridge node",
                ))

            # Tauri's invoke IS a call and "ipc" is the mechanism: canonical
            # 'calls' + meta['protocol']='ipc' (ADR-0023 §6, audit-findings
            # 0002). evidence_type is the canonical ast_call_direct; the
            # dispatching framework is named in
            # meta["framework_dispatch"]="tauri_invoke" (ADR-0028).
            result_edges.append(Edge.create(
                src=src_id,
                dst=target_sym.id,
                edge_type="calls",
                line=0,
                confidence=0.90,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type="ast_call_direct",
                data_direction="src_to_dst",
                meta={
                    "protocol": "ipc",
                    "framework_dispatch": "tauri_invoke",
                },
                # derived-from endpoints: the publisher node is minted here; the command is joined
                #   by name
                derived_from=[target_sym.id],
                resolved_by=resolved_by.KEY_MATCH,
            ))

    # Phase 4: Specta wrapper resolution
    # Files exporting functions/const-object methods that call invoke /
    # TAURI_INVOKE / __TAURI_INVOKE__ are wrapper files. Build wrapper maps,
    # then scan other files for imports from those wrappers.
    wrapper_file_paths: set[str] = set()  # absolute paths of wrapper files
    wrapper_maps: dict[str, dict[str, str]] = {}  # abs_path → {func: cmd}
    obj_wrapper_maps: dict[str, dict[str, dict[str, str]]] = {}  # abs → {obj: {m: c}}

    for file_path in ts_js_files:
        if not file_path.exists():
            continue
        flat_wrappers, obj_wrappers = _scan_specta_wrappers(file_path)
        if flat_wrappers or obj_wrappers:
            abs_key = str(file_path.resolve())
            wrapper_file_paths.add(abs_key)
            if flat_wrappers:
                wrapper_maps[abs_key] = flat_wrappers
            if obj_wrappers:
                obj_wrapper_maps[abs_key] = obj_wrappers

    if wrapper_file_paths:
        # Build publisher_id lookup: cmd_name → ipc_publisher src_id
        publisher_id_by_cmd: dict[str, str] = {}
        for sym in result_symbols:
            # ipc_publisher symbols carry kind="function" +
            # meta["framework_role"]="ipc_publisher" (audit-findings 0013).
            if (sym.meta or {}).get("framework_role") == "ipc_publisher":
                cmd = (sym.meta or {}).get("tauri_command", "")
                if cmd:
                    publisher_id_by_cmd[cmd] = sym.id

        seen_caller_edges: set[tuple[str, str]] = set()
        seen_caller_ids: set[str] = set()

        for file_path in ts_js_files:
            if not file_path.exists():
                continue
            # Skip wrapper files themselves
            if str(file_path.resolve()) in wrapper_file_paths:
                continue

            imported = _scan_imports_from_wrapper(
                file_path, wrapper_file_paths, wrapper_maps,
                obj_wrapper_maps,
            )
            if not imported:
                continue

            rel_path = str(file_path)
            try:
                rel_path = str(file_path.relative_to(repo_root))
            except ValueError:
                pass

            for func_name, cmd_name in imported:
                publisher_id = publisher_id_by_cmd.get(cmd_name)
                if publisher_id is None:
                    continue

                dedup_key = (rel_path, cmd_name)
                if dedup_key in seen_caller_edges:
                    continue
                seen_caller_edges.add(dedup_key)

                caller_language = js_ts_language_from_path(Path(rel_path))
                caller_id = _stand_in_id(
                    caller_language, rel_path, func_name, "ipc_caller",
                )

                if caller_id not in seen_caller_ids:
                    seen_caller_ids.add(caller_id)
                    # ADR-0031 Class B: synthetic stand-in for a Tauri IPC
                    # caller.
                    result_symbols.append(Symbol(
                        id=caller_id,
                        stable_id=None,
                        shape_id=None,
                        display_label=f"{func_name}()",  # ADR-0032
                        fingerprint=mint_stand_in_fingerprint(caller_id),
                        # Canonical kind="function"; the role is carried in
                        # meta["framework_role"] (ADR-0027, audit-findings 0013).
                        kind="function",
                        name=_stand_in_name(func_name, "ipc_caller"),
                        path=rel_path,
                        language=None,
                        discovery_language=caller_language,
                        protocol_origin="tauri_ipc",
                        span=Span(
                            start_line=0, end_line=0,
                            start_col=0, end_col=0,
                        ),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        meta={
                            "tauri_command": cmd_name,
                            "framework_role": "ipc_caller",
                        },
                        supply_chain_reason="synthetic IPC caller node",
                    ))

                # The underlying inference is an import: canonical ast_import
                # evidence, with the dispatching framework named in
                # meta["framework_dispatch"]="specta_wrapper" (ADR-0028,
                # audit-findings 0014).
                result_edges.append(Edge.create(
                    src=caller_id,
                    dst=publisher_id,
                    edge_type="calls",
                    line=0,
                    confidence=0.80,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="ast_import",
                    data_direction="src_to_dst",
                    meta={"framework_dispatch": "specta_wrapper", "protocol": "ipc"},
                    # derived-from consumed-none: both ends are minted by this pass and joined on
                    #   the command name
                    derived_from=[],
                    resolved_by=resolved_by.KEY_MATCH,
                ))

    # Phase 5: Rust→TS event emission (emit/emit_all/emit_to → listen/once)
    # Scan Rust files for emit patterns and TS/JS files for listen patterns,
    # then create event_publishes edges (meta.framework_dispatch=
    # "tauri_emit_listen") for matching event channel names.
    rust_emit_map: dict[str, list[str]] = {}  # event_name → [rust_file_paths]
    rust_scanned_paths: set[str] = set()
    for sym in rust_symbols:
        if sym.language != "rust":
            continue
        if sym.path in rust_scanned_paths:
            continue
        rust_scanned_paths.add(sym.path)
        file_path = Path(sym.path)
        if not file_path.is_absolute():
            file_path = repo_root / file_path
        if not file_path.exists():
            continue
        events = _scan_rust_file_for_emit(file_path)
        for event in events:
            rust_emit_map.setdefault(event, [])
            if sym.path not in rust_emit_map[event]:
                rust_emit_map[event].append(sym.path)

    if rust_emit_map:
        ts_listen_map: dict[str, list[str]] = {}  # event_name → [ts_file_paths]
        for file_path in ts_js_files:
            if not file_path.exists():  # pragma: no cover
                continue
            events = _scan_ts_js_file_for_listen(file_path)
            rel_path = str(file_path)
            try:
                rel_path = str(file_path.relative_to(repo_root))
            except ValueError:  # pragma: no cover
                pass
            for event in events:
                ts_listen_map.setdefault(event, [])
                if rel_path not in ts_listen_map[event]:
                    ts_listen_map[event].append(rel_path)

        # Match emit → listen by event name
        seen_event_edges: set[tuple[str, str, str]] = set()
        for event_name, rust_paths in rust_emit_map.items():
            ts_paths = ts_listen_map.get(event_name, [])
            for rust_path in rust_paths:
                for ts_path in ts_paths:
                    dedup = (rust_path, ts_path, event_name)
                    if dedup in seen_event_edges:  # pragma: no cover
                        continue
                    seen_event_edges.add(dedup)

                    src_id = _stand_in_id("rust", rust_path, event_name, "event_emitter")
                    listener_language = js_ts_language_from_path(Path(ts_path))
                    dst_id = _stand_in_id(
                        listener_language, ts_path, event_name, "event_listener",
                    )

                    # Create synthetic symbols for emitter and listener
                    if src_id not in seen_publisher_ids:
                        seen_publisher_ids.add(src_id)
                        # ADR-0031 Class B: synthetic stand-in for a Tauri
                        # event emit (Rust-side).
                        result_symbols.append(Symbol(
                            id=src_id,
                            stable_id=None,
                            shape_id=None,
                            display_label=f"emit('{event_name}')",  # ADR-0032
                            fingerprint=mint_stand_in_fingerprint(src_id),
                            # Role in meta["framework_role"], not the kind
                            # (ADR-0027, audit-findings 0013).
                            kind="function",
                            name=_stand_in_name(event_name, "event_emitter"),
                            path=rust_path,
                            language=None,
                            discovery_language="rust",
                            protocol_origin="tauri_ipc",
                            span=Span(start_line=0, end_line=0, start_col=0, end_col=0),
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            meta={
                                "tauri_event": event_name,
                                "framework_role": "event_publisher",
                            },
                            supply_chain_reason="synthetic Tauri event emitter",
                        ))

                    listener_seen_key = f"listener:{dst_id}"
                    if listener_seen_key not in seen_publisher_ids:
                        seen_publisher_ids.add(listener_seen_key)
                        # ADR-0031 Class B: synthetic stand-in for a Tauri
                        # event listen (TS-side).
                        result_symbols.append(Symbol(
                            id=dst_id,
                            stable_id=None,
                            shape_id=None,
                            display_label=f"listen('{event_name}')",  # ADR-0032
                            fingerprint=mint_stand_in_fingerprint(dst_id),
                            # Role in meta["framework_role"], not the kind
                            # (ADR-0027, audit-findings 0013).
                            kind="function",
                            name=_stand_in_name(event_name, "event_listener"),
                            path=ts_path,
                            language=None,
                            discovery_language=listener_language,
                            protocol_origin="tauri_ipc",
                            span=Span(start_line=0, end_line=0, start_col=0, end_col=0),
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            meta={
                                "tauri_event": event_name,
                                "framework_role": "event_subscriber",
                                # Its span records no line, so no handler is
                                # read for it.
                                "receive_form": REGISTERED,
                            },
                            supply_chain_reason="synthetic Tauri event listener",
                        ))

                    # Tauri emit/listen IS publish and "ipc" is the channel
                    # kind: canonical 'event_publishes' +
                    # meta['channel_kind']='ipc' (ADR-0023 §6, audit-findings
                    # 0002). evidence_type is the canonical ast_call_direct;
                    # the dispatching framework is named in
                    # meta["framework_dispatch"]="tauri_emit_listen" (ADR-0028).
                    result_edges.append(Edge.create(
                        src=src_id,
                        dst=dst_id,
                        edge_type="event_publishes",
                        line=0,
                        confidence=0.85,
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        evidence_type="ast_call_direct",
                        access_mode="write",
                        channel=event_name,
                        meta={
                            "channel_kind": "ipc",
                            "framework_dispatch": "tauri_emit_listen",
                        },
                        # derived-from consumed-none: both ends are minted from a file scan and
                        #   joined on the event name
                        derived_from=[],
                    ))

    run.duration_ms = int((time.time() - start_time) * 1000)

    return TauriIPCLinkResult(
        edges=result_edges, symbols=result_symbols, run=run,
    )


def _count_js_ts_files(ctx: LinkerContext) -> int:
    """Count JavaScript/TypeScript files."""
    seen_paths: set[str] = set()
    for sym in ctx.symbols:
        if sym.language in ("javascript", "typescript"):
            if sym.path not in seen_paths:
                seen_paths.add(sym.path)
    return len(seen_paths)


def _count_tauri_commands(ctx: LinkerContext) -> int:
    """Count Rust symbols with #[tauri::command] annotation."""
    count = 0
    for sym in ctx.symbols:
        if sym.language != "rust" or sym.kind not in ("function", "method"):
            continue
        if sym.meta is None:
            continue
        annotations = sym.meta.get("annotations")
        if not annotations or not isinstance(annotations, list):
            continue
        for ann in annotations:
            if isinstance(ann, dict) and ann.get("name") in (
                "tauri::command", "command",
            ):
                count += 1
                break
    return count


TAURI_IPC_REQUIREMENTS = [
    LinkerRequirement(
        name="js_ts_files",
        description="JavaScript/TypeScript files (potential Tauri invoke callers)",
        check=_count_js_ts_files,
        languages=("javascript", "typescript"),
    ),
    LinkerRequirement(
        name="tauri_command_functions",
        description="Rust #[tauri::command] functions (IPC targets)",
        check=_count_tauri_commands,
        languages=("rust",),
    ),
]


@register_linker(
    "tauri-ipc-linker",
    priority=14,  # After NAPI (13), before cgo (15)
    description=(
        "Tauri IPC bridge - links TypeScript/JavaScript invoke() calls "
        "to Rust #[tauri::command] functions"
    ),
    requirements=TAURI_IPC_REQUIREMENTS,
    activation=LinkerActivation(
        frameworks=["tauri"],
        language_pairs=[
            ("typescript", "rust"),
            ("javascript", "rust"),
        ],
    ),
    # CNF: javascript (JS/TS share the analyzer pass id) AND rust — both
    # required for Tauri's invoke() ↔ #[command] bridge.
    # rust has two producers (tree-sitter ``rust``, SCIP ``rust_analyzer``) (WI-juzig).
    depends_on=[["javascript", "scip_typescript"], ["rust", "rust_analyzer"]],
)
def tauri_ipc_linker(ctx: LinkerContext) -> LinkerResult:
    """Tauri IPC linker for registry-based dispatch.

    Wraps link_tauri_ipc() to use the LinkerContext/LinkerResult interface.
    """
    ts_js_symbols = [
        s for s in ctx.symbols if s.language in ("javascript", "typescript")
    ]
    rust_symbols = [s for s in ctx.symbols if s.language == "rust"]

    result = link_tauri_ipc(ctx.repo_root, ts_js_symbols, rust_symbols)

    return LinkerResult(
        symbols=result.symbols,
        edges=result.edges,
        run=result.run,
    )
