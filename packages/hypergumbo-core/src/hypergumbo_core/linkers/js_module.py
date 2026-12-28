# SPDX-License-Identifier: AGPL-3.0-or-later
"""Infrastructure linker: JS/TS module resolution for cross-file import edges.

The JS/TS analyzer creates `imports` edges with synthetic dst IDs like
'javascript:./utils:0-0:module:module' where the import path is embedded
in the ID string. These edges are orphaned because no symbol has that ID.

This linker resolves those import paths to actual files on disk, reuses the
canonical `kind="file"` symbol for each resolved target, whatever its language
(minting one with the `make_file_id` id when none exists), and creates two
types of edges.

A minted target node carries the TARGET's own language (`taxonomy.get_language`),
never the importer's: `.ts` importing `./util.js` mints
`javascript:src/util.js`. An imported image or font is a real file with no
source language, so it gets `language=None`, with the importer's language as
`discovery_language` and in the id's language slot (ADR-0036). Labelling it
with the importer's language would make downstream passes parse binaries as
JavaScript (WI-babuk). The edges are:

1. `imports` - from the importing file symbol to the target file symbol
   (file-level dependency; consumers tell a file import from a package
   import by `dst.kind == 'file'`, ADR-0023 §6)
2. `module_exports` - from the target file symbol to each function, method,
   class, getter, setter or constructor that the file EXPORTS (enabling
   cross-file reachability). "Exports" is the analyzer's positive verdict,
   ``Symbol.is_exported is True`` (ESM ``export``; CommonJS
   ``module.exports`` / ``exports.x``). The kind filter alone would also
   admit class members and private helpers, claiming e.g. that
   ``ItemList.render`` is importable. ``False`` and ``None`` (no verdict)
   both withhold the edge; a class member is reached through its exported
   class (WI-sinol).

Together these create a traversable path:
  file_A --imports--> file_B --module_exports--> functionInB

For npm packages (bare/scoped imports like 'lodash', '@vue/test-utils'),
the linker creates `kind="package"` symbols carrying
`meta['package_ecosystem'] == 'npm'` and `imports` edges to them.

A bare specifier whose package a `package.json` IN THE TREE declares (an npm
workspace sibling, `require('@ws/b')`) is not a third-party package: it
resolves to that package's entry file -- `exports["."]`, `module` or `main`,
else its index -- or, for a subpath (`@ws/b/util`), to the file the subpath
names (`_build_workspace_package_index` / `_resolve_workspace_import`),
rather than a tier-3 "third-party" stand-in duplicating the in-tree package
(WI-rilof).

One Resolver, Two Callers
-------------------------
``SpecifierResolver`` answers which file of the repository a specifier names
(relative path, alias or workspace package). This linker calls it for JS/TS
import edges, and the JS/TS analyzer calls it to fill each file's import
table, so a change to its rules also changes how cross-file calls resolve.

Path Alias Resolution
---------------------
Non-relative imports that aren't npm packages may be project aliases:
- **tsconfig.json paths**: `@/*` -> `./src/*` (Next.js, Vite, Angular)
- **Vite resolve.alias**: `dashboard` -> `./app/javascript/dashboard`
``SpecifierResolver`` reads these config files once, at construction, and
tries the aliases before the in-tree workspace packages.
``_build_tsconfig_alias_index`` indexes every
tsconfig.json / jsconfig.json outside node_modules by directory, following
each one's ``extends`` chain (up to ``_MAX_EXTENDS_DEPTH``) for inherited
``paths`` / ``baseUrl``; an importing file uses the nearest ancestor
directory's aliases (``_get_aliases_for_file``), so monorepo packages keep
their own. Vite aliases come only from the repo root and are merged in,
longest prefix first.

File Extension Probing
----------------------
``js_package_entry.probe_file`` tries, in order: the path itself; the path
with each of these extensions appended (never substituted for one it has):
  .js, .ts, .jsx, .tsx, .mjs, .mts, .vue, .json
then the TypeScript twin of a JS-extension path (`./x.js` names `x.ts`); then
a directory's index file: {dir}/index.{ext}
A relative import of a directory that holds a `package.json` resolves to that
package's entry file instead.

Why This Matters
----------------
The analyzer's import edges point at synthetic module IDs that match no
node, so without this linker none of them reaches the imported file, and an
exported symbol that no other edge names looks orphaned. This linker creates
the cross-file edge chain needed to de-orphan it.
"""

from __future__ import annotations

import json as json_module
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING

from ..analyze.base import (
    make_dependency_stable_id, make_file_id, make_file_stable_id, make_symbol_id,
)
from ..supply_chain import own_package_name
from ..ir import (
    NO_ANCHOR_PATH, PASS_VERSION, AnalysisRun, Edge, NodeId, Span, Symbol,
    make_pass_id,
)
from ..taxonomy import get_language
from ._text_filters import note_source_read, read_source_text
from ..js_package_entry import (
    is_node_core_module,
    package_entry as _package_entry,
    probe_file as _probe_file,
)
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerResult,
    register_linker,
)

if TYPE_CHECKING:
    pass

PASS_ID = make_pass_id("js-module-linker")


# Symbol kinds that represent exportable callable code in a JS/TS module.
# A kind is necessary, not sufficient: module_exports also requires
# ``is_exported is True`` (WI-sinol).
#
# All members are AXIS_LANGUAGE_CONSTRUCT kinds (ADR-0027). JS ``export``
# declarations only wrap source-language constructs; framework roles reach
# this consumer as kind="function" / kind="method" or via framework_role
# meta, so the language-construct subset covers them (WI-jukav).
_EXPORTABLE_KINDS = frozenset({
    "function", "method", "class", "getter", "setter", "constructor",
})

# Languages that use JS-style module imports.
_JS_LANGUAGES = frozenset({"javascript", "typescript"})

# Regex to parse file symbol IDs: {lang}:{path}:{start}-{end}:{name}:{kind}
# Works with absolute paths (/foo/bar.js) and relative paths (src/bar.js).
_FILE_ID_RE = re.compile(r"^[^:]+:(.+?):\d+-\d+:[^:]+:[^:]+$")

# Config file search order for tsconfig-style path aliases.
_TSCONFIG_NAMES = ("tsconfig.json", "tsconfig.base.json", "jsconfig.json")

# Vite config file names in search priority order.
_VITE_CONFIG_NAMES = (
    "vite.config.ts", "vite.config.js",
    "vite.config.mts", "vite.config.mjs",
)

# Regex for extracting alias entries from Vite config files.
# Matches patterns like:
#   dashboard: resolve('./app/javascript/dashboard'),
#   '@': path.resolve(__dirname, 'src'),
#   'utils': resolve("./src/utils"),
_VITE_ALIAS_RE = re.compile(
    r"""
    ['"]?                           # optional quotes around key
    ([\w@][\w@/.-]*)                # alias name (group 1)
    ['"]?                           # optional closing quote
    \s*:\s*                         # colon separator
    (?:                             # value alternatives:
        (?:path\.)?resolve\s*\(     #   resolve( or path.resolve(
        (?:__dirname\s*,\s*)?       #   optional __dirname,
        ['"`]([^'"`]+)['"`]         #   quoted path (group 2)
        \s*\)                       #   closing paren
    |                               # OR:
        ['"`](\./[^'"`]+)['"`]      #   plain quoted relative path (group 3)
    )
    """,
    re.VERBOSE,
)

# Maximum depth for following tsconfig extends chains (prevents infinite loops).
_MAX_EXTENDS_DEPTH = 5


def _extract_path_from_id(symbol_id: str) -> str | None:
    """Extract file path from a symbol ID.

    Symbol IDs follow the format: {lang}:{path}:{start}-{end}:{name}:{kind}
    This extracts the {path} component.

    Args:
        symbol_id: The full symbol ID string.

    Returns:
        The file path or None if the ID doesn't match the expected format.
    """
    m = _FILE_ID_RE.match(symbol_id)
    if m:
        return m.group(1)
    return None


def _extract_import_path(dst: str) -> tuple[str, str] | None:
    """Extract language and import path from an unresolved module dst ID.

    The JS/TS analyzer creates dst IDs with format:
        {lang}:{import_path}:0-0:module:module

    Args:
        dst: The edge dst string.

    Returns:
        Tuple of (language, import_path) or None if not a module reference.
    """
    # Must end with :0-0:module:module
    if not dst.endswith(":0-0:module:module"):
        return None

    # Strip the suffix
    prefix = dst[: -len(":0-0:module:module")]

    # Split on first colon to get language
    colon_idx = prefix.find(":")
    if colon_idx < 0:
        return None

    lang = prefix[:colon_idx]
    import_path = prefix[colon_idx + 1 :]

    if not import_path:
        return None

    return (lang, import_path)


def _make_npm_package_id(package_name: str, lang: str) -> NodeId:
    """Create a stable symbol ID for an npm_package symbol.

    The canonical schema (ADR-0034) is
    ``<language>:<path>:<start>-<end>:<name>:<kind>`` (5 colon-
    separated segments). npm package stand-ins have no source file or
    span, so the path slot uses ``"npm"`` as a synthetic locator and
    the span slot uses ``0-0``. The colon-containing ``@scope/name``
    form is preserved with the slash so it stays parseable.

    Args:
        package_name: The npm package name (e.g., 'lodash', '@vue/test-utils').
        lang: Language of the import.

    Returns:
        Symbol ID in canonical 5-segment form:
        ``'{lang}:npm:0-0:{package_name}:package'`` (ADR-0036 Ruling 2: the
        kind slot is ``package`` — the Symbol's own kind; the npm ecosystem
        distinction lives on ``meta['package_ecosystem']='npm'``).
    """
    # Sanitize any ``:`` in the name segment (defensive — npm names
    # don't normally contain colons but the canonical schema requires
    # the name segment be colon-free for parse round-tripping).
    safe_name = package_name.replace(":", "_")
    # ADR-0036 Ruling 2: kind slot == Symbol.kind (``package``); the
    # ecosystem lives on meta.package_ecosystem.
    return make_symbol_id(lang, "npm", 0, 0, safe_name, "package")


def _is_relative_import(import_path: str) -> bool:
    """Check if an import path is relative: ``./`` / ``../``, or exactly ``.`` / ``..``.

    The bare ``require('.')`` / ``require('..')`` name a directory; read as
    bare specifiers they would become an npm package named ``.`` / ``..``
    (WI-pulid).
    """
    return import_path in (".", "..") or import_path.startswith(("./", "../"))


def _is_dynamic_import(import_path: str) -> bool:
    """Check if an import path is a dynamic require (variable-based)."""
    return import_path.startswith("<dynamic:")


def _is_npm_package(import_path: str) -> bool:
    """Check if an import path refers to an npm package (bare or scoped).

    npm packages are non-relative, non-dynamic imports. Examples:
    - 'lodash' (bare)
    - '@vue/test-utils' (scoped)
    - 'tailwindcss/defaultTheme' (bare with subpath)
    """
    if _is_relative_import(import_path):
        return False
    if _is_dynamic_import(import_path):
        return False
    # At this point it's either a bare module or a project alias
    return True


def _strip_jsonc_comments(text: str) -> str:
    """Strip JSONC comments (// and /* */) and trailing commas from text.

    tsconfig.json files commonly use JSONC format with single-line comments,
    block comments, and trailing commas. Python's json module can't parse these,
    so we strip them before parsing.

    Handles strings correctly: // inside "..." is preserved (not a comment).

    Args:
        text: JSONC text content.

    Returns:
        JSON-compatible text with comments and trailing commas removed.
    """
    result: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        # String literal — pass through unchanged
        if text[i] in ('"', "'"):
            quote = text[i]
            result.append(quote)
            i += 1
            while i < n and text[i] != quote:
                if text[i] == "\\" and i + 1 < n:
                    result.append(text[i : i + 2])
                    i += 2
                else:
                    result.append(text[i])
                    i += 1
            if i < n:
                result.append(text[i])
                i += 1
        # Single-line comment
        elif text[i : i + 2] == "//":
            # Skip until end of line
            while i < n and text[i] != "\n":
                i += 1
        # Block comment
        elif text[i : i + 2] == "/*":
            i += 2
            while i < n - 1 and text[i : i + 2] != "*/":
                i += 1
            if i < n - 1:
                i += 2  # skip */
        else:
            result.append(text[i])
            i += 1

    cleaned = "".join(result)
    # Remove trailing commas before } or ]
    cleaned = re.sub(r",\s*([\]}])", r"\1", cleaned)
    return cleaned


def _parse_tsconfig_paths(config_path: Path) -> list[tuple[str, Path]]:
    """Parse path aliases from a specific tsconfig.json file.

    Follows 'extends' chains up to _MAX_EXTENDS_DEPTH to find inherited paths.
    Resolves paths relative to the config file's baseUrl.

    For wildcard patterns like '@/*' → ['./src/*']:
      Returns ("@/", config_dir / "src")
    For exact patterns like 'shared' → ['./packages/shared/src/index']:
      Returns ("shared", config_dir / "packages/shared/src/index")

    Args:
        config_path: Path to a tsconfig.json or jsconfig.json file.

    Returns:
        List of (prefix, target_dir) tuples sorted by prefix length
        (longest first for most-specific matching).
    """
    if not config_path.is_file():
        return []

    # Follow extends chain to find compilerOptions with paths
    base_url = "."
    paths: dict[str, list[str]] = {}
    visited: set[str] = set()

    current = config_path
    for _ in range(_MAX_EXTENDS_DEPTH):
        current_str = str(current)
        if current_str in visited or not current.is_file():
            break
        visited.add(current_str)

        try:
            raw = read_source_text(current, encoding="utf-8")
            data = json_module.loads(_strip_jsonc_comments(raw))
        except (json_module.JSONDecodeError, OSError):
            break

        compiler_opts = data.get("compilerOptions", {})

        # Inherit baseUrl and paths from this level if present
        if "baseUrl" in compiler_opts and not paths:
            base_url = compiler_opts["baseUrl"]
        if "paths" in compiler_opts and not paths:
            paths = compiler_opts["paths"]

        # Follow extends chain
        extends = data.get("extends")
        if extends and isinstance(extends, str):
            # Resolve relative to current config file's directory
            parent_dir = current.parent
            ext_path = (parent_dir / extends).resolve()
            # Add .json if no extension
            if not ext_path.suffix:
                ext_path = ext_path.with_suffix(".json")
            current = ext_path
        else:
            break

    if not paths:
        return []

    # Resolve baseUrl relative to the original config file's directory
    base_dir = (config_path.parent / base_url).resolve()

    aliases: list[tuple[str, Path]] = []
    for pattern, targets in paths.items():
        if not targets:
            continue
        target = targets[0]  # TypeScript supports fallbacks; use first

        if pattern.endswith("/*") and target.endswith("/*"):
            # Wildcard: @/* → ./src/*
            prefix = pattern[:-1]  # "@/" (strip trailing *)
            target_rel = target[:-1]  # "./src/" (strip trailing *)
            # Strip leading ./ for path resolution
            if target_rel.startswith("./"):
                target_rel = target_rel[2:]
            target_dir = (base_dir / target_rel).resolve()
            aliases.append((prefix, target_dir))
        else:
            # Exact: shared → ./packages/shared/src/index
            prefix = pattern
            target_rel = target
            if target_rel.startswith("./"):
                target_rel = target_rel[2:]
            target_path = (base_dir / target_rel).resolve()
            aliases.append((prefix, target_path))

    # Sort by prefix length (longest first) for most-specific matching
    aliases.sort(key=lambda a: len(a[0]), reverse=True)
    return aliases


def _load_tsconfig_aliases(repo_root: Path) -> list[tuple[str, Path]]:
    """Load path aliases from root-level tsconfig.json (or jsconfig.json).

    Convenience wrapper that searches for a config file at the repo root
    and delegates to _parse_tsconfig_paths.

    Args:
        repo_root: Repository root directory.

    Returns:
        List of (prefix, target_dir) tuples sorted by prefix length
        (longest first for most-specific matching).
    """
    for name in _TSCONFIG_NAMES:
        candidate = repo_root / name
        if candidate.is_file():
            return _parse_tsconfig_paths(candidate)
    return []


def _build_tsconfig_alias_index(
    repo_root: Path,
) -> dict[str, list[tuple[str, Path]]]:
    """Build directory→aliases index from ALL tsconfig.json files in the repo.

    Recursively discovers tsconfig.json and jsconfig.json files (excluding
    node_modules) and loads path aliases from each. The result maps each
    config file's directory to its aliases.

    This enables monorepo support: packages/frontend/tsconfig.json provides
    aliases for files under packages/frontend/, while packages/backend/
    may have different aliases.

    Args:
        repo_root: Repository root directory.

    Returns:
        Dict mapping directory path (str) → list of (prefix, target_dir) tuples.
    """
    index: dict[str, list[tuple[str, Path]]] = {}

    from hypergumbo_core.discovery import get_file_index
    file_index = get_file_index()
    for name in ("tsconfig.json", "jsconfig.json"):
        if file_index is not None and file_index.repo_root == repo_root:
            config_paths = file_index.by_name(name)
        else:
            config_paths = repo_root.rglob(name)
        for config_path in config_paths:
            # Skip node_modules — contains thousands of unrelated configs
            if "node_modules" in config_path.parts:
                continue

            dir_str = str(config_path.parent)
            if dir_str in index:
                continue  # First config found wins per directory

            aliases = _parse_tsconfig_paths(config_path)
            if aliases:
                index[dir_str] = aliases

    return index


def _get_aliases_for_file(
    src_path: str,
    tsconfig_index: dict[str, list[tuple[str, Path]]],
    repo_root: Path,
) -> list[tuple[str, Path]]:
    """Find the nearest ancestor tsconfig aliases for a source file.

    Walks up from the source file's directory to the repo root, checking
    each directory against the tsconfig index. Returns aliases from the
    nearest ancestor that has a tsconfig with paths.

    Args:
        src_path: Absolute path to the source file.
        tsconfig_index: Directory→aliases mapping from _build_tsconfig_alias_index.
        repo_root: Repository root directory.

    Returns:
        Aliases from the nearest ancestor tsconfig, or empty list.
    """
    current = Path(src_path).parent
    root_resolved = repo_root.resolve()
    root_str = str(root_resolved)

    while True:
        cur_str = str(current)
        if cur_str in tsconfig_index:
            return tsconfig_index[cur_str]
        if cur_str == root_str or current == current.parent:
            break
        current = current.parent

    return []


def _load_vite_aliases(repo_root: Path) -> list[tuple[str, Path]]:
    """Load path aliases from Vite config files (vite.config.ts/js).

    Uses regex to extract alias definitions from the JavaScript/TypeScript
    config file. Handles common patterns:
    - resolve('./path') and resolve("./path")
    - path.resolve(__dirname, 'path')
    - Quoted and unquoted alias keys

    Args:
        repo_root: Repository root directory.

    Returns:
        List of (alias_name, target_dir) tuples.
    """
    config_path = None
    for name in _VITE_CONFIG_NAMES:
        candidate = repo_root / name
        if candidate.is_file():
            config_path = candidate
            break

    if config_path is None:
        return []

    try:
        content = read_source_text(config_path, encoding="utf-8")
    except OSError:
        return []

    aliases: list[tuple[str, Path]] = []
    for match in _VITE_ALIAS_RE.finditer(content):
        alias_name = match.group(1)
        # group(2) is from resolve() call, group(3) is plain string
        raw_path = match.group(2) or match.group(3)
        if not raw_path:
            continue  # pragma: no cover

        # Strip leading ./ for path resolution
        clean_path = raw_path
        if clean_path.startswith("./"):
            clean_path = clean_path[2:]

        target_dir = (repo_root / clean_path).resolve()
        aliases.append((alias_name, target_dir))

    return aliases


def _resolve_alias(
    import_path: str,
    aliases: list[tuple[str, Path]],
) -> Path | None:
    """Try to resolve an import path using project aliases.

    Supports two alias types:
    1. Wildcard (prefix ends with '/'): '@/' matches '@/foo/bar'
       - Strips prefix, appends remainder to target directory
    2. Exact: 'dashboard' matches 'dashboard' and 'dashboard/foo'
       - Exact match resolves to target directory itself
       - Subpath match appends the path after alias name

    Aliases should be sorted by prefix length (longest first) so that
    more specific aliases take priority over general ones.

    Args:
        import_path: The non-relative import path to resolve.
        aliases: List of (prefix, target_dir) tuples.

    Returns:
        Resolved file Path if found, None otherwise.
    """
    for prefix, target_dir in aliases:
        if prefix.endswith("/"):
            # Wildcard alias: @/ matches @/foo
            if import_path.startswith(prefix):
                remainder = import_path[len(prefix):]
                base_path = target_dir / remainder if remainder else target_dir
                resolved = _probe_file(base_path)
                if resolved is not None:
                    return resolved
        else:
            # Exact alias: 'dashboard' matches 'dashboard' and 'dashboard/foo'
            if import_path == prefix:
                resolved = _probe_file(target_dir)
                if resolved is not None:
                    return resolved
            elif import_path.startswith(prefix + "/"):
                remainder = import_path[len(prefix) + 1:]
                base_path = target_dir / remainder
                resolved = _probe_file(base_path)
                if resolved is not None:
                    return resolved

    return None


def _build_workspace_package_index(repo_root: Path) -> dict[str, Path]:
    """Map each package name a ``package.json`` in the tree declares to its
    directory (WI-rilof). ``node_modules`` is skipped: an installed copy is
    the third-party package, not source in the tree. A name two manifests
    declare names NEITHER: which of the two an import means cannot be told
    from the name, and keeping the first in path order was a guess (the
    JS/TS analyzer's own resolver, which this one replaced under ADR-0064,
    refused the tie; a guard test of that analyzer pins it).
    """
    from hypergumbo_core.discovery import get_file_index
    file_index = get_file_index()
    if file_index is not None and file_index.repo_root == repo_root:
        manifests = list(file_index.by_name("package.json"))
    else:
        manifests = list(repo_root.rglob("package.json"))
    index: dict[str, Path] = {}
    declared_twice: set[str] = set()
    for manifest in sorted(manifests):
        if "node_modules" in manifest.parts:
            continue
        # own_package_name reads through supply_chain, outside the counted
        # readers, so the read is logged here (WI-finij).
        note_source_read(manifest)
        name = own_package_name(manifest)
        if name is None:
            continue
        if name in index:
            declared_twice.add(name)
        index[name] = manifest.parent.resolve()
    return {name: root for name, root in index.items() if name not in declared_twice}


def _resolve_workspace_import(
    import_path: str, workspace_packages: dict[str, Path],
) -> Path | None:
    """The file a bare specifier names inside an in-tree package, or None."""
    package = _get_npm_package_name(import_path)
    root = workspace_packages.get(package)
    if root is None:
        return None
    subpath = import_path[len(package):].lstrip("/")
    if subpath:
        return _probe_file(root / subpath) or _probe_file(root / "src" / subpath)
    return _package_entry(root)


def _get_npm_package_name(import_path: str) -> str:
    """Extract the npm package name from an import path.

    For scoped packages (@scope/name), returns '@scope/name'.
    For bare packages with subpaths (lodash/get), returns 'lodash'.

    Args:
        import_path: The import path string.

    Returns:
        The npm package name.
    """
    if import_path.startswith("@"):
        # Scoped: @scope/name or @scope/name/subpath
        parts = import_path.split("/")
        if len(parts) >= 2:
            return f"{parts[0]}/{parts[1]}"
        return import_path
    # Bare: name or name/subpath
    return import_path.split("/")[0]


class SpecifierResolver:
    """Which file of the repository a JavaScript / TypeScript import names.

    One resolver for the two places that need the answer: this linker, which
    turns an ``imports`` edge to a specifier into an edge to a file, and the
    JS/TS analyzer, which records in each file's import table the file a
    binding comes from (ADR-0064, piece b). Two resolvers would disagree the
    first time one of them learned a rule the other had not.

    The tsconfig / jsconfig alias index, the Vite aliases and the workspace
    package index are built once, at construction.
    """

    def __init__(self, repo_root: Path) -> None:
        self._repo_root = repo_root
        self._repo_root_abs = repo_root.resolve()
        # tsconfig index: maps directory → aliases from the nearest
        # tsconfig.json. Supports monorepos where packages/frontend/ and
        # packages/backend/ have different path aliases.
        self._tsconfig_index = _build_tsconfig_alias_index(repo_root)
        # Vite aliases are global (always at repo root).
        self._vite_aliases = _load_vite_aliases(repo_root)
        # Source directory → combined aliases, longest prefix first.
        self._aliases_cache: dict[str, list[tuple[str, Path]]] = {}
        self._workspace_packages = _build_workspace_package_index(repo_root)

    def resolve(self, importer_path: str, import_path: str) -> tuple[Path | None, bool]:
        """The file ``import_path`` names when written in ``importer_path``
        (repo-relative or absolute), and whether an alias supplied it.

        ``(None, False)`` when the specifier names no file of the repository:
        an npm package, a Node core module, a path that does not exist.
        """
        # ANCHOR ON THE REPO ROOT. Symbol paths are repo-relative
        # ('src/a.ts'); read as-is they would resolve relative imports against
        # the process CWD, losing imports whenever the repository is analyzed
        # from outside its own directory, and the tsconfig ancestor walk would
        # never meet the index's absolute keys. ``root / path`` leaves an
        # already-absolute path unchanged (WI-fukaf).
        abs_src = self._repo_root_abs / importer_path

        if _is_relative_import(import_path):
            # Relative import: resolve from source file's directory
            base_path = (abs_src.parent / import_path).resolve()
            # Node's LOAD_AS_DIRECTORY: a directory with a package.json loads
            # its entry (``main`` / ``exports``), else its ``index``.
            return (
                _package_entry(base_path)
                if (base_path / "package.json").is_file()
                else _probe_file(base_path)
            ), False

        # Non-relative: get per-file aliases (nearest tsconfig + Vite)
        src_dir = str(abs_src.parent)
        if src_dir not in self._aliases_cache:
            file_aliases = _get_aliases_for_file(
                str(abs_src), self._tsconfig_index, self._repo_root
            )
            combined = file_aliases + self._vite_aliases
            combined.sort(key=lambda a: len(a[0]), reverse=True)
            self._aliases_cache[src_dir] = combined
        aliases = self._aliases_cache[src_dir]

        if aliases:
            resolved = _resolve_alias(import_path, aliases)
            if resolved is not None:
                return resolved, True
        return _resolve_workspace_import(import_path, self._workspace_packages), False


def link_js_modules(
    *,
    repo_root: Path,
    symbols: list[Symbol],
    edges: list[Edge],
) -> LinkerResult:
    """Resolve JS/TS import edges to file-level and npm package symbols.

    For each unresolved import edge:
    1. Relative imports (./foo, ../bar) → resolve to actual file, reuse or
       create its file symbol and emit imports + module_exports edges.
    2. npm packages (lodash, @vue/x) → create a package symbol and
       imports edge.
    3. Dynamic imports (<dynamic:var>) → skip.

    Args:
        repo_root: Repository root path.
        symbols: All symbols in the graph.
        edges: All edges in the graph.

    Returns:
        LinkerResult with new symbols and edges.
    """
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    new_symbols: list[Symbol] = []
    new_edges: list[Edge] = []

    # Build map: symbol_id -> path (for resolving src file location)
    path_by_id: dict[str, str] = {}
    # Cross-producer canonical file lookup: when the orchestrator's
    # file-symbol synthesizer (or a language analyzer) has already emitted a
    # kind="file" Symbol for a path, this linker reuses it rather than
    # minting a parallel shadow node (INV-movor).
    #
    # Keyed by PATH, over file Symbols of EVERY language, so a .ts importing
    # ./util.js or ./style.css finds the real javascript / css node instead
    # of minting one in the importer's language beside it (WI-babuk).
    existing_file_symbol_by_path: dict[str, Symbol] = {}
    for sym in symbols:
        path_by_id[sym.id] = sym.path
        if sym.kind == "file":
            existing_file_symbol_by_path.setdefault(sym.path, sym)

    # Build map: normalized_file_path -> list of EXPORTED symbols.
    # The kind filter alone would admit class members and private helpers
    # (WI-sinol). ``is_exported is True`` is the analyzer's positive verdict
    # (ESM ``export``, CommonJS ``module.exports`` / ``exports.x``); ``False``
    # (measured private) and ``None`` (no verdict) both withhold the edge.
    symbols_by_file: dict[str, list[Symbol]] = defaultdict(list)
    for sym in symbols:
        if (
            sym.kind in _EXPORTABLE_KINDS
            and sym.language in _JS_LANGUAGES
            and sym.is_exported is True
        ):
            symbols_by_file[sym.path].append(sym)

    # Cache for module_file and npm_package symbols to avoid duplicates
    module_file_cache: dict[str, Symbol] = {}
    npm_package_cache: dict[str, Symbol] = {}
    # Track which module_files have had their exports wired
    wired_exports: set[str] = set()

    # Find import edges
    import_edges = [e for e in edges if e.edge_type == "imports"]
    if not import_edges:
        run.duration_ms = int((time.time() - start_time) * 1000)
        return LinkerResult(symbols=[], edges=[], run=run)

    repo_root_abs = repo_root.resolve()

    resolver = SpecifierResolver(repo_root)

    for edge in import_edges:
        # Parse the dst to extract import path
        parsed = _extract_import_path(edge.dst)
        if parsed is None:
            continue
        lang, import_path = parsed

        # Only process JS/TS imports — other languages (Rust, etc.) use the
        # same :0-0:module:module suffix but should not create npm_package
        # phantom nodes for their unresolved crate/module references.
        if lang not in _JS_LANGUAGES:
            continue

        # Skip dynamic imports
        if _is_dynamic_import(import_path):
            continue

        # Get source file path (from symbol list, or fallback to parsing ID)
        src_path = path_by_id.get(edge.src) or _extract_path_from_id(edge.src)
        if not src_path:
            continue

        # Resolve import path to actual file on disk
        resolved, through_alias = resolver.resolve(src_path, import_path)
        evidence_type = "alias_resolution" if through_alias else "import_resolution"
        import_confidence = 0.85 if through_alias else 0.90

        if resolved is not None:
            # Compute path relative to repo_root for the symbol
            try:
                rel_path = str(resolved.relative_to(repo_root_abs))
            except ValueError:
                # Resolved path outside repo — use absolute
                rel_path = str(resolved)

            resolved_str = str(resolved)

            # Get or create module-file symbol: kind="file" plus
            # meta["module_system"] ("commonjs" for .cjs, else "esm";
            # audit-findings 0005).
            #
            # The id is the canonical ``make_file_id`` shape so id-equality
            # dedup works cross-producer against the orchestrator's
            # file-symbol synthesizer. When a file Symbol already exists in
            # ``symbols`` for this path, it is reused — no new Symbol — and
            # only the imports edge points at the existing id (INV-movor; the
            # websocket linker follows the same pattern).
            if rel_path not in module_file_cache:
                existing = existing_file_symbol_by_path.get(rel_path)
                if existing is not None:
                    # Reuse the canonical Symbol from upstream producers.
                    module_file_cache[rel_path] = existing
                else:
                    # WI-babuk: the TARGET's own language, from the core
                    # registry; never the importer's. A target with no source
                    # language (an image, a font) is still a real file
                    # (kind="file" is ADR-0031's Class A exception):
                    # language=None, and the id's language slot carries the
                    # importer's language as discovery_language (ADR-0036).
                    target_lang = get_language(resolved)
                    id_lang = target_lang or lang
                    meta: dict[str, object] = {}
                    if target_lang is not None:  # an asset is no module
                        meta["module_system"] = (
                            "commonjs" if resolved.suffix.lower() == ".cjs"
                            else "esm"
                        )
                    mod_sym = Symbol(
                        id=make_file_id(id_lang, rel_path),
                        stable_id=make_file_stable_id(id_lang, rel_path),
                        name=resolved.stem,
                        kind="file",
                        language=target_lang,
                        discovery_language=None if target_lang else lang,
                        path=rel_path,
                        span=Span(start_line=1, end_line=1, start_col=0, end_col=0),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        meta=meta,
                    )
                    module_file_cache[rel_path] = mod_sym
                    new_symbols.append(mod_sym)

            mod_sym = module_file_cache[rel_path]

            # Canonical 'imports' edge; consumers query dst.kind == 'file'
            # to single out file imports (ADR-0023 §6).
            new_edges.append(Edge.create(
                src=edge.src,
                dst=mod_sym.id,
                edge_type="imports",
                line=edge.line,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type=evidence_type,
                confidence=import_confidence,
                derived_from=[edge.src, edge.id],
            ))

            # Create module_exports edges (only once per module_file)
            if rel_path not in wired_exports:
                wired_exports.add(rel_path)
                # Find symbols in the resolved file (try both abs and rel paths)
                file_symbols = symbols_by_file.get(
                    resolved_str, symbols_by_file.get(rel_path, [])
                )
                for file_sym in file_symbols:
                    # INV-piroh: Edge.line is constrained to minimum=1 in
                    # docs/schema.json. The module_exports edge is
                    # synthesized ("this module exports this symbol")
                    # with no specific source line where the relationship
                    # is expressed; use the exported symbol's own start
                    # line as the meaningful anchor. Falls back to 1 for
                    # the synthetic file-kind Symbol case (span = (1,1)).
                    export_line = (
                        file_sym.span.start_line
                        if file_sym.span and file_sym.span.start_line >= 1
                        else 1
                    )
                    new_edges.append(Edge.create(
                        src=mod_sym.id,
                        dst=file_sym.id,
                        edge_type="module_exports",
                        line=export_line,
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        evidence_type="module_export_heuristic",
                        confidence=0.75,
                        derived_from=[file_sym.id, edge.id],
                    ))

        elif not _is_relative_import(import_path) and not is_node_core_module(import_path):
            # Non-relative import that didn't resolve via alias → npm package.
            # A Node core module (``fs``, ``node:path``) is the runtime's own,
            # not a third-party package: no package node, and the import stays
            # the analyzer's external stand-in (WI-tufob).
            pkg_name = _get_npm_package_name(import_path)
            if not pkg_name:
                # ``'/'`` or an absolute ``'/x'`` names no npm package: no
                # package node named '' (WI-sagur); the analyzer's stand-in
                # stays the dst.
                continue

            if pkg_name not in npm_package_cache:
                pkg_id = _make_npm_package_id(pkg_name, lang)
                # ADR-0031 Class B: synthetic stand-in for an npm package; the
                # package has no source-language declaration of its own — the
                # discovery context is the importing file's language.
                # stable_id uses the canonical hgstableid<N>:<16hex> dependency
                # factory (ADR-0034).
                pkg_sym = Symbol(
                    id=pkg_id,
                    # Synthetic external-package stand-in (an unresolved import), not a
                    # manifest declaration — no declaring manifest path, so the stable
                    # id's manifest path is "" and the package is one logical node
                    # (ADR-0035 §4 governs manifest-declared deps).
                    stable_id=make_dependency_stable_id(lang, "", pkg_name),
                    name=pkg_name,
                    kind="package",
                    language=None,
                    discovery_language=lang,
                    protocol_origin="js_module",
                    # No file in the tree anchors it: ADR-0036 Ruling 3's
                    # sentinel, as on every boundary node. Symbol.path is the
                    # filesystem anchor, not the stable id's manifest path
                    # above, so the stable id does not move with it.
                    path=NO_ANCHOR_PATH,
                    span=Span(start_line=0, end_line=0, start_col=0, end_col=0),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta={
                        "package_name": pkg_name,
                        "package_ecosystem": "npm",
                    },
                    supply_chain_tier=3,
                    supply_chain_reason="npm_package (third-party dependency)",
                )
                npm_package_cache[pkg_name] = pkg_sym
                new_symbols.append(pkg_sym)

            pkg_sym = npm_package_cache[pkg_name]

            # Canonical 'imports' edge; consumers query dst.kind == 'package'
            # (with meta.package_ecosystem == 'npm') to single out npm
            # imports (ADR-0023 §6).
            new_edges.append(Edge.create(
                src=edge.src,
                dst=pkg_sym.id,
                edge_type="imports",
                line=edge.line,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type="ast_import",
                confidence=0.95,
                meta={"framework_dispatch": "npm_package"},
                derived_from=[edge.src, edge.id],
            ))

    run.files_analyzed = len(module_file_cache)
    run.duration_ms = int((time.time() - start_time) * 1000)

    return LinkerResult(symbols=new_symbols, edges=new_edges, run=run)


def _count_js_import_edges(ctx: LinkerContext) -> int:
    """Count JS/TS import edges with unresolved module destinations.

    Used as activation check for the linker.

    Args:
        ctx: LinkerContext with edges.

    Returns:
        Count of import edges with module:module dst format.
    """
    count = 0
    for edge in ctx.edges:
        if edge.edge_type != "imports":
            continue
        if _extract_import_path(edge.dst) is not None:
            count += 1
    return count


@register_linker(
    "js-module-linker",
    priority=20,  # Before Vue component linker (25) since it handles JS imports
    description="JS/TS module import resolution",
    activation=LinkerActivation(
        language_pairs=[
            ("javascript", "javascript"),
            ("typescript", "typescript"),
            ("javascript", "typescript"),
        ],
    ),
    # CNF: JS/TS module resolution; JS/TS share the "javascript" analyzer pass id.
    depends_on=[["javascript"]],
    # ADR-0057 section 14.1: the analyzer's ``<spec>:0-0:module`` import stub this
    # pass consumed (named in each edge's derived_from) is stamped
    # superseded_by and kept in superseded_stubs. Granted on docs/audits/0025, which checked this pass's
    # edges against Node's resolution on 7 repositories (mechanically where
    # possible, by hand-read sample for the rest).
    supersedes_consumed_stub=True,
)
def link_js_module(ctx: LinkerContext) -> LinkerResult:
    """Entry point for the JS module linker via the registry.

    Args:
        ctx: LinkerContext with repo_root, symbols, and edges.

    Returns:
        LinkerResult with resolved module symbols and edges.
    """
    return link_js_modules(
        repo_root=ctx.repo_root,
        symbols=ctx.symbols,
        edges=ctx.edges,
    )
