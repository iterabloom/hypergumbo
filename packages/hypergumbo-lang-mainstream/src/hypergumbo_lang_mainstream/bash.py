# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bash/shell script analyzer using tree-sitter.

This analyzer extracts functions, exported variables, aliases, and source statements
from Bash and shell scripts. It also emits a per-file ``file`` pseudo-node Symbol
stamped with a ``shell_script`` entrypoint concept (INV-tajap), since every parsed
bash/.sh/.bash file is treated as an executable entry point and is consumed by
entrypoints.py as a SHELL_SCRIPT entrypoint. It uses tree-sitter-bash for parsing
when available; when the grammar is not installed it warns and returns a
skipped result.

Node types handled:
- function_definition: Both 'function name()' and 'name()' styles
- declaration_command with 'export': Exported variables -- ONE ``export``
  Symbol per variable per file, at the first statement that exports it,
  for every literal operand (``export A=1 B=2``, bare ``export X``);
  ``export -f`` / ``export -n`` export no variable (WI-nasil, see
  ``_exported_variable_names``)
- command with 'alias': Alias definitions
- command with 'source' or '.': Source/import statements
- command: Function calls (when command_name matches a known function)

Two-pass analysis:
- Pass 1: Extract all symbols (functions, exports, aliases) from all files
- Pass 2: Resolve function calls using global symbol registry

How It Works
------------
Uses the TreeSitterAnalyzer base class for two-pass orchestration:
1. extract_symbols_from_file: extracts functions, exports, aliases
2. register_symbol: registers function and file symbols for cross-file resolution (the file pseudo-node, per INV-kokaj, so top-level calls outside any function can be attributed to it)
3. extract_edges_from_file: resolves source/dot imports and function calls
4. _find_source_files: overridden for shebang-based file discovery
5. parse_source: overridden to blank an appended binary payload
   (``shell_text``, WI-fisoh) while preserving byte length

The edge pass also emits I/O and environment edges:

- **Environment reads**: each ``$VAR`` / ``${VAR}`` expansion of a name that
  is not assigned in the file (or in a file joined to it by ``source``) and
  is not bash-maintained shell state becomes a ``module_attr_ref`` edge with
  ``meta.env_var``, from the enclosing function or the file node. A name
  the file assigns but also reads with a default operator (``${VAR:-x}``)
  still counts as unassigned (INV-sihom). Host description names
  (``OSTYPE``) target a host-info node instead of the environment node.
- **Redirects**: each ``file_redirect`` with a modelled operator (``>``,
  ``>>``, ...) becomes an unresolved ``calls`` edge carrying
  ``io_primitive`` (``redirect.<op>``), ``io_mode``, ``io_target_kind``
  (``host_path``, ``std_stream``, ``null_device`` or ``unresolved``) and,
  for a write operator in a file that parsed cleanly,
  ``redirect_origin_names``: the
  environment-derived names that can reach what the shell writes there.
- **External programs**: a command that is not a defined function, not
  resolved by the resolver, not in ``SHELL_BUILTINS``, and whose name passes
  ``_plausible_command_name`` (printable, no whitespace, not a shell reserved
  word) becomes one unresolved ``calls`` edge per (caller, command) with
  ``meta.io_boundary="command_launch"``.

``_RepoBashIndex`` is built once per repo: it records the names each bash
file assigns and resolves the ``source`` graph (both directions,
transitively), so a name assigned in a sourcing or sourced script is not
reported as an environment read. Unresolvable ``source`` targets contribute
no names.

Why override _find_source_files: Bash scripts can have no extension but
a shebang line (#!/bin/bash), requiring special detection beyond glob patterns.

Alias identity (WI-tusad): an ``alias`` mints
``overload_arity.scoped_stable_id`` with the functions enclosing it as the
scope chain, so the same alias defined in two functions is two symbols
rather than two that tie on the floor key ``(kind, path, name)``. A function
nested in another hashes the same chain in ``compute_stable_id``'s
qualified-name slot (``overload_arity.nested_qualified_name``:
``outer_a/run``), so ``run`` inside ``outer_a`` and ``run`` inside
``outer_b`` do not tie and deleting ``outer_a`` does not renumber the other;
a top-level function hashes an empty qualified name.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Final, Iterator, Optional

from hypergumbo_core.discovery import find_files, is_excluded, within_file_budget
from hypergumbo_core.ir import (
    AnalysisRun,
    Edge,
    ExternalRef,
    Span,
    Symbol,
    make_pass_id,
)
from hypergumbo_core import resolved_by
from hypergumbo_core.symbol_resolution import NameResolver
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    ancestor_labels,
    find_child_by_type,
    iter_tree,
    make_file_id,
    make_symbol_id,
    node_text,
    symbol_declared_by,
    symbols_at,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.overload_arity import nested_qualified_name, scoped_stable_id
from hypergumbo_lang_mainstream.symbol_introspection import (
    compute_cyclomatic_complexity,
)

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("bash")

# WI-javoh: shell BUILTINS run in-process — they are NOT external-program
# launches, so they never emit a ``command_launch`` subprocess edge. A command
# surviving this denylist that is also neither a defined shell function nor a
# resolver-resolved symbol is an EXTERNAL PROGRAM launch (curl/rm/git/grep/…),
# i.e. a subprocess crossing (arbitrary code execution). This is a CLASSIFICATION
# gate (launch vs builtin), NOT an I/O-relevance curation: every launch is a
# subprocess crossing per ADR-0016 §1's "all launches risky" invariant, so the
# gate must not try to distinguish curl from git (no clean invariant separates
# them, and hand-curating "risky" programs is ruled out; see WI-tijos). The
# high VOLUME of low-signal launches (git/grep/sed) is handled downstream as a
# COUNT question: ``command_launch`` is a DISCLOSED cohort excluded from
# ``total_io_edges`` (io_boundary.py), mirroring ``external_potential`` — the
# established count-vs-disclose doctrine (WI-huhit/WI-foduh), never hidden.
SHELL_BUILTINS: frozenset[str] = frozenset({
    # POSIX special builtins + control
    ":", ".", "source", "break", "continue", "eval", "exec", "exit",
    "export", "readonly", "return", "set", "shift", "times", "trap", "unset",
    # test / conditionals
    "[", "[[", "test", "true", "false",
    # variable / arithmetic / input
    "declare", "typeset", "local", "let", "read", "readarray", "mapfile",
    "getopts", "printf", "echo", "unalias", "alias",
    # directory / job control
    "cd", "pwd", "pushd", "popd", "dirs", "jobs", "fg", "bg", "kill",
    "disown", "suspend", "wait", "umask",
    # introspection / shell control
    "command", "builtin", "type", "hash", "enable", "help", "history", "fc",
    "bind", "caller", "complete", "compgen", "compopt", "logout", "shopt",
    "time",
})


def is_bash_tree_sitter_available() -> bool:
    """Check if tree-sitter and bash grammar are available."""
    return _analyzer._check_grammar_available()


def _is_bash_shebang(first_line: str) -> bool:
    """Check if a shebang line indicates a bash/sh script."""
    if not first_line.startswith("#!"):
        return False
    shebang = first_line[2:].strip()
    # Match /bin/bash, /usr/bin/bash, /bin/sh, /usr/bin/env bash, etc.
    bash_patterns = ["/bash", "/sh", "env bash", "env sh"]
    return any(p in shebang for p in bash_patterns)


#: Every byte to a space except the newline, so a blanked region keeps its
#: line count and every span below it still points at the real file.
_BLANK_BUT_NEWLINES: Final[bytes] = bytes(
    0x0A if b == 0x0A else 0x20 for b in range(256)
)


def shell_text(data: bytes) -> bytes:
    """The script a shell would run: ``data`` with any BINARY PAYLOAD blanked.

    WI-fisoh. A self-executing archive is a short shell prefix with a binary
    appended -- coursier's launcher and ``java -jar "$0"`` stubs are a ZIP
    after one or two lines of ``sh``, and makeself installers append a tarball.
    The shebang makes the file a bash file, and parsed whole, tree-sitter
    reads the payload as commands, so ``command_launch`` would report
    control-character blobs and an EMPTY STRING as launched programs. The
    prefix is real shell (``exec java -jar "$0"`` is a real launch), so the
    file is not skipped whole as js_ts skips a NUL-bearing ``.ts``; the payload
    is.

    THE CUT IS THE START OF THE LINE HOLDING THE FIRST NUL. The ZIP local
    header ``PK\\x03\\x04`` precedes its first NUL on that line, so cutting at
    the NUL itself would leave ``PK\\x03\\x04`` to be parsed as a command.

    BYTE LENGTH IS PRESERVED (``TreeSitterAnalyzer.parse_source`` rule 1):
    the payload becomes spaces with its newlines kept. A file with no NUL is
    returned unchanged, so no ordinary script moves.
    """
    nul = data.find(b"\x00")
    if nul < 0:
        return data
    start = data.rfind(b"\n", 0, nul) + 1
    return data[:start] + data[start:].translate(_BLANK_BUT_NEWLINES)


#: The shell's reserved words (POSIX 2.4, plus bash's ``select``/``function``
#: and the ``[[``-free compound openers). In command position the shell reads
#: them as syntax, so no program of these names runs there unquoted. A
#: ``command_name`` holding one is tree-sitter-bash's recovery of a compound
#: command it did not parse: ``for arg do ... done`` (the POSIX loop over
#: ``"$@"`` with no ``in`` list, in every Gradle wrapper) and a ``while``
#: whose condition spans lines. Without this set, Maven and Gradle wrapper
#: scripts (``mvnw``, ``gradlew``) report ``do``, ``done`` and ``while`` as
#: launched programs.
SHELL_RESERVED_WORDS: frozenset[str] = frozenset({
    "if", "then", "else", "elif", "fi", "do", "done", "case", "esac",
    "while", "until", "for", "in", "select", "function", "!", "{", "}",
})


def _plausible_command_name(name: str) -> bool:
    """A launched program's name is printable and not shell syntax (WI-fisoh).

    The second line of defence behind :func:`shell_text`: whatever the parse
    hands over, a primitive named ``''`` or ``'\\x1e\\x0ez4'`` is not a program
    anyone can act on, and an empty name matches anything on short-name
    lookup. Nor is a reserved word (:data:`SHELL_RESERVED_WORDS`), which a
    parse recovers as a ``command_name`` only when it misread the compound
    command around it.
    """
    return (
        bool(name) and name.isprintable() and not any(c.isspace() for c in name)
        and name not in SHELL_RESERVED_WORDS
    )


def find_bash_files(root: Path) -> list[Path]:
    """Find all Bash/shell script files in a directory tree, excluding vendor dirs.

    Identifies files by:
    - .sh extension
    - .bash extension
    - No extension but with bash/sh shebang
    """
    bash_files: list[Path] = []

    # Get .sh and .bash files using find_files (respects DEFAULT_EXCLUDES)
    bash_files.extend(find_files(root, ["*.sh", "*.bash"]))

    # For files without extension, check shebang.
    # Use the global FileIndex if available to avoid a redundant walk.
    from hypergumbo_core.discovery import get_file_index
    file_index = get_file_index()
    if file_index is not None and file_index.repo_root == root:
        candidates = (f for f in file_index.all_files() if f.suffix == "")
    else:
        candidates = (
            p for p in root.rglob("*")
            if p.is_file() and p.suffix == "" and not is_excluded(p, root)
        )
    for path in candidates:
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                first_line = f.readline()
                if _is_bash_shebang(first_line) and within_file_budget(path):
                    bash_files.append(path)
        except (OSError, IOError):  # pragma: no cover
            pass

    return bash_files


def _extract_function_name(node: "tree_sitter.Node", source: bytes) -> str | None:
    """Extract function name from function_definition node."""
    word_node = find_child_by_type(node, "word")
    if word_node:
        return node_text(word_node, source)
    return None  # pragma: no cover


def _enclosing_function_names(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """The functions ``node`` is defined inside, outermost first: the scope
    chain of a nested function or alias (WI-tusad)."""
    return ancestor_labels(
        node, lambda n: _extract_function_name(n, source)
        if n.type == "function_definition" else None,
    )


def _extract_alias_info(node: "tree_sitter.Node", source: bytes) -> str | None:
    """Extract alias name from alias command.

    alias name='value' or alias name="value"
    """
    children = [c for c in node.children if c.type not in ("command_name",)]
    if not children:
        return None  # pragma: no cover

    for child in children:
        if child.type == "word":
            text = node_text(child, source)
            if "=" in text:
                return text.split("=")[0]
            return text  # pragma: no cover - unusual alias format
        elif child.type == "concatenation":
            first = find_child_by_type(child, "word")
            if first:
                text = node_text(first, source)
                # Remove trailing = if present (alias ll='value' parses as 'll=')
                if text.endswith("="):
                    return text[:-1]
                return text  # pragma: no cover - unusual alias format

    return None  # pragma: no cover


def _exported_variable_names(
    node: "tree_sitter.Node", source: bytes,
) -> list[str]:
    """The variables one ``export`` statement marks for export (WI-nasil).

    ``node`` is a ``declaration_command``; any keyword other than ``export``
    yields ``[]``. ``declare -x`` / ``typeset -x`` / ``local -x`` also export,
    but inside a function they make the variable function-LOCAL, which a
    file-scoped ``(path, name)`` export identity cannot represent, so they are
    left out deliberately (WI-luzit); ``readonly`` does not export at all.

    Every OPERAND is read, not only the first: ``export A=1 B=2`` exports
    both, and a bare ``export X`` marks a variable assigned elsewhere. An
    operand whose name is not a literal (``export "$V"=1``,
    ``export $(cat .env)``) parses as a concatenation or substitution, not a
    ``variable_name``, and contributes nothing: the name is not known.

    OPTIONS, read the way bash reads them -- only up to ``--`` or the first
    operand, so ``export X=1 -n`` still exports X (bash rejects the ``-n``
    operand as an invalid identifier; verified on GNU bash 5.2.21):

    - ``-f`` exports FUNCTIONS; its operands are not variables -> ``[]``.
    - ``-n`` REMOVES the export attribute -> ``[]``.
    - ``-p`` prints the exported set and is otherwise inert: alone it names
      nothing, and with operands bash still exports them.
    """
    if find_child_by_type(node, "export") is None:
        return []
    names: list[str] = []
    options_open = True
    for child in node.children:
        if child.type == "word":
            text = node_text(child, source)
            if options_open and text == "--":
                options_open = False
            elif (options_open and text.startswith("-")
                  and ("f" in text or "n" in text)):
                return []
            continue
        if child.type == "variable_assignment":
            name_node = find_child_by_type(child, "variable_name")
        elif child.type == "variable_name":
            name_node = child
        else:
            # ``export`` itself before the first operand; a dynamic operand
            # (concatenation / substitution) after it.
            if child.type != "export":
                options_open = False
            continue
        options_open = False
        if name_node is not None:
            names.append(node_text(name_node, source))
    return names


# INV-nular. Variables BASH ITSELF assigns, from the shell manual's "Shell
# Variables" section. A parameter expansion of one of these is not a read of
# anything the caller supplied, so it is not an environment read — the same
# reason a name the SCRIPT assigns is excluded (INV-jurif). Splitting them
# by SETTER rather than by apparent sensitivity is deliberate: a
# "which names are secrets" list is exactly the curated enumeration the
# env_read row refuses, wrong the moment a repo invents a name and wrong
# silently.
#
# NOT AN EXHAUSTIVE MODEL OF BASH. It is the documented shell-variable set;
# a name bash gains in a future release reads as an environment variable until
# it is added here, which is the same fail-open direction the rest of this
# analyzer takes for sources.
_SHELL_STATE_NAMES: frozenset[str] = frozenset({
    "_", "BASH", "BASHOPTS", "BASHPID", "BASH_ALIASES", "BASH_ARGC",
    "BASH_ARGV", "BASH_ARGV0", "BASH_CMDS", "BASH_COMMAND",
    "BASH_EXECUTION_STRING", "BASH_LINENO", "BASH_LOADABLES_PATH",
    "BASH_MONOSECONDS", "BASH_REMATCH", "BASH_SOURCE", "BASH_SUBSHELL",
    "BASH_TRAPSIG", "BASH_VERSINFO", "BASH_VERSION", "COMP_CWORD", "COMP_KEY",
    "COMP_LINE", "COMP_POINT", "COMP_TYPE", "COMP_WORDBREAKS", "COMP_WORDS",
    "COPROC", "DIRSTACK", "EPOCHREALTIME", "EPOCHSECONDS", "FUNCNAME",
    "GROUPS", "HISTCMD", "LINENO", "MAPFILE", "OPTARG", "OPTIND",
    "PIPESTATUS", "PPID", "RANDOM", "READLINE_ARGUMENT", "READLINE_LINE",
    "READLINE_MARK", "READLINE_POINT", "REPLY", "SECONDS", "SHELLOPTS",
    "SHLVL", "SRANDOM",
})

# The bash-assigned names that describe the HOST or the USER rather than the
# shell's own bookkeeping. They are read as `host_info_read`, not `env_read`:
# env_read auto-derives the `host_secret` taint label, so a host DESCRIPTION
# read would count as a credential flow and make every host-secret-* claim
# fire on it. Python's catalogue puts the syscall equivalents of every one of
# these under host_info_read (`getcwd`, `getuid`, `uname`), so this is the
# same classification reached through bash's syntax rather than a new
# judgement (INV-tutar).
_HOST_DESCRIPTION_NAMES: frozenset[str] = frozenset({
    "EUID", "HOSTNAME", "HOSTTYPE", "MACHTYPE", "OLDPWD", "OSTYPE", "PWD",
    "UID",
})


#: Commands whose STDOUT is content the far side chose, so their arguments
#: SELECT a resource rather than being interpolated into what they emit.
#:
#: ADR-0049 ruling 1, read on a shell command instead of a function call: does
#: this call hand back a value whose content is chosen by the party on the far
#: side of the boundary? For `curl -L "$URL"` it plainly does — the bytes are
#: the HTTP response body — so a redirect capturing that stdout writes nothing
#: this program held, and crediting curl's arguments to that write would be a
#: false finding (INV-fumod shape (b)). It is ADR-0016's own prohibition
#: stated positively: that ADR
#: forbids attributing a launched program's I/O TO the shell, and this
#: declines, on the same grounds, to attribute the child's BYTES to it.
#:
#: DELIBERATELY TINY, AND NOT IN THE CATALOGUE. `io_primitives/bash.yaml` is
#: scoped to "the shell's REDIRECTION surface" — the primitives the SHELL
#: performs — and these are properties of other programs, so the catalogue is
#: the wrong home rather than merely an unused one. Every other external
#: command stays creditable, which is the fail-closed direction:
#: `sed -E "s#x#${v}#" f > out` really does interpolate an in-process value
#: through an external command, so a broad "external writer" rule is wrong.
#: An addition here needs the same measured argument curl and wget have.
_FAR_SIDE_FETCH_COMMANDS: frozenset[str] = frozenset({"curl", "wget"})


#: Redirection operators under which the SHELL performs a write. ``<`` is a
#: read and is excluded: this map answers "what did the shell put there".
_WRITE_REDIRECT_OPS: frozenset[str] = frozenset({">", ">|", ">>"})


def _expansion_names(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Every variable name expanded anywhere under ``node``.

    Walks the whole subtree, so a name inside a command substitution counts —
    ``$(basename "$X")`` really does carry ``X`` into the result. That matches
    the env-read rule one level up, which is also purely syntactic over
    expansions: a subprocess that reads the environment ITSELF (``$(printenv
    S)``) is invisible to both, so this introduces no gap the source side does
    not already have.
    """
    return [
        node_text(v, source)
        for n in iter_tree(node)
        if n.type in ("simple_expansion", "expansion")
        for v in (find_child_by_type(n, "variable_name"),)
        if v is not None
    ]


def _stage_expansion_names(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Expansions a producing stage contributes to what the SHELL writes.

    Every stage's arguments count EXCEPT a far-side fetch's, whose stdout is
    the remote party's bytes (:data:`_FAR_SIDE_FETCH_COMMANDS`). Recurses into
    pipelines and lists so `curl "$URL" | tar -xz > out` drops curl's argument
    while keeping tar's, and `echo "$S" | curl -T - url > log` keeps echo's.
    """
    if node.type in ("pipeline", "list", "subshell", "compound_statement"):
        return [
            name
            for child in node.children
            for name in _stage_expansion_names(child, source)
        ]
    if node.type == "command":
        name_node = find_child_by_type(node, "command_name")
        word = (find_child_by_type(name_node, "word")
                if name_node is not None else None)
        if (word is not None
                and node_text(word, source) in _FAR_SIDE_FETCH_COMMANDS):
            return []
    return _expansion_names(node, source)


#: Characters that make a ``source`` argument non-literal.
_DYNAMIC_ARG = re.compile(r"[$`*?]")


def _strip_quotes(text: str) -> str:
    """``"$SCRIPT"`` -> ``$SCRIPT``. Only a matched outer pair is removed."""
    s = text.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ("'", '"'):
        return s[1:-1]
    return s


def _literal_tail(arg: str) -> Optional[str]:
    """The trailing path component of *arg*, when it is fully literal.

    ``source $TOOL_LIB_PATH/gitlib.sh`` is dynamic in the PREFIX and literal in
    the TAIL, which is the commonest shape a dynamic target takes.
    A bare ``$ENV_FILE`` has no literal tail and must decline.
    """
    a = _strip_quotes(arg)
    tail = a.rsplit("/", 1)[-1] if "/" in a else a
    if not tail or _DYNAMIC_ARG.search(tail):
        return None
    return tail


def _source_command_arg(
    node: "tree_sitter.Node", source: bytes,
) -> Optional[str]:
    """The raw first-argument text of a ``source``/``.`` command node.

    Deliberately WIDER than the ``sources`` edge emitter in
    ``BashAnalyzer.extract_edges_from_file``, which takes
    only children of type ``word``: a quoted or substituted target is a
    ``string`` / ``command_substitution`` node, and most dynamic targets
    take that form.
    """
    name_node = find_child_by_type(node, "command_name")
    if name_node is None:  # pragma: no cover - a command always has a name
        return None
    word = find_child_by_type(name_node, "word")
    if word is None or node_text(word, source) not in ("source", "."):
        return None
    for child in node.children:
        if child.type == "command_name":
            continue
        if child.type in (
            "word", "string", "simple_expansion", "expansion",
            "concatenation", "command_substitution",
        ):
            return str(node_text(child, source))
    return None


def _for_loop_words(
    node: "tree_sitter.Node", source: bytes, var: str,
) -> list[str]:
    """The iteration words of an enclosing ``for <var> in ...`` around *node*.

    The shape this serves is ``for SCRIPT in /opt/guacamole/build.d/*.sh; do
    source "$SCRIPT"; done`` -- the argument names a loop variable, so the
    target is whatever the loop iterates (INV-pujob).
    """
    current = node.parent
    while current is not None:
        if current.type == "for_statement":
            name_node = find_child_by_type(current, "variable_name")
            if name_node is not None and node_text(name_node, source) == var:
                return [
                    node_text(c, source)
                    for c in current.children
                    if c.type in ("word", "string", "concatenation")
                ]
        current = current.parent
    return []


class _RepoBashIndex:
    """Repository-wide bash facts, built once and reused across both passes.

    Holds the per-file assignment sets and the ``source`` graph, so the
    env-read discriminator can ask "is this name assigned in a file joined to
    mine by ``source``?" rather than only "assigned in mine".
    """

    def __init__(self, root: Path, parser: "tree_sitter.Parser") -> None:
        self.root = root
        self._parser = parser
        self.assigned: dict[str, set[str]] = {}
        self.sources: dict[str, set[str]] = {}
        self._reach: dict[str, set[str]] = {}
        self._build()

    # -- construction ----------------------------------------------------
    def _build(self) -> None:
        try:
            files = find_bash_files(self.root)
        except OSError:  # pragma: no cover - defensive
            return
        parser = self._parser
        trees: dict[str, tuple["tree_sitter.Tree", bytes]] = {}
        for path in files:
            try:
                data = shell_text(path.read_bytes())  # WI-fisoh
                rel = str(path.relative_to(self.root))
            except (OSError, ValueError):  # pragma: no cover - defensive
                continue
            trees[rel] = (parser.parse(data), data)
            self.assigned[rel] = _assigned_names(trees[rel][0], data)

        by_name: dict[str, list[str]] = {}
        by_dir: dict[str, list[str]] = {}
        for rel in trees:
            by_name.setdefault(rel.rsplit("/", 1)[-1], []).append(rel)
            parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
            by_dir.setdefault(parent.rsplit("/", 1)[-1], [])
            if parent not in by_dir[parent.rsplit("/", 1)[-1]]:
                by_dir[parent.rsplit("/", 1)[-1]].append(parent)

        for rel, (tree, data) in trees.items():
            targets: set[str] = set()
            for node in iter_tree(tree.root_node):
                if node.type != "command":
                    continue
                arg = _source_command_arg(node, data)
                if arg is None:
                    continue
                targets |= self._resolve(
                    arg, node, data, rel, trees, by_name, by_dir,
                )
            self.sources[rel] = targets
        self._compute_reach()

    def _compute_reach(self) -> None:
        """Per-file visible-assignment sets, computed once for the whole repo.

        Precomputed rather than memoised on demand: every file is asked exactly
        once, so a lazy cache would never be read a second time and the branch
        that reads it could not be tested honestly.
        """
        undirected: dict[str, set[str]] = {}
        for a, targets in self.sources.items():
            for b in targets:
                undirected.setdefault(a, set()).add(b)
                undirected.setdefault(b, set()).add(a)
        for rel in self.assigned:
            seen = {rel}
            stack = [rel]
            while stack:
                cur = stack.pop()
                for nxt in undirected.get(cur, ()):
                    if nxt not in seen:
                        seen.add(nxt)
                        stack.append(nxt)
            out: set[str] = set()
            for other in seen:
                if other != rel:
                    out |= self.assigned.get(other, set())
            self._reach[rel] = out

    def _resolve(
        self,
        arg: str,
        node: "tree_sitter.Node",
        data: bytes,
        rel: str,
        trees: dict[str, tuple["tree_sitter.Tree", bytes]],
        by_name: dict[str, list[str]],
        by_dir: dict[str, list[str]],
    ) -> set[str]:
        """Repo-relative bash files *arg* may name. EMPTY means DECLINE.

        Fail-closed at every branch: this removes taint sources, so an
        ambiguous or unrecognised target must contribute nothing rather than
        guess. Ambiguity is not hypothetical -- two ``common.sh`` in different
        directories is ordinary.
        """
        raw = _strip_quotes(arg)
        # A bare variable: the only binding this understands is an enclosing
        # for-loop, which is the glob-loop shape.
        if raw.startswith("$") and "/" not in raw:
            var = raw.lstrip("$").strip("{}")
            out: set[str] = set()
            for word in _for_loop_words(node, data, var):
                out |= self._resolve_glob(word, by_dir, trees)
            return out
        if "*" in raw or "?" in raw:
            return self._resolve_glob(raw, by_dir, trees)
        if not _DYNAMIC_ARG.search(raw):
            here = rel.rsplit("/", 1)[0] if "/" in rel else ""
            cand = _norm_join(here, raw)
            if cand in trees:
                return {cand}
        tail = _literal_tail(raw)
        if tail is None:
            return set()
        matches = by_name.get(tail, [])
        return {matches[0]} if len(matches) == 1 else set()

    def _resolve_glob(
        self, word: str, by_dir: dict[str, list[str]],
        trees: dict[str, tuple["tree_sitter.Tree", bytes]],
    ) -> set[str]:
        """Files named by a glob, matched on its DIRECTORY's last component.

        A glob such as ``/opt/guacamole/build.d/*.sh`` can be a CONTAINER path
        with no counterpart in the tree, the repo's own ``build.d`` joined
        to it only by a Dockerfile ``COPY``. Matching the trailing directory
        component recovers it without teaching bash about Dockerfiles.
        """
        w = _strip_quotes(word)
        if "*" not in w and "?" not in w:
            return set()
        parent = w.rsplit("/", 1)[0] if "/" in w else ""
        comp = parent.rsplit("/", 1)[-1]
        if not comp or _DYNAMIC_ARG.search(comp):
            return set()
        dirs = by_dir.get(comp, [])
        if len(dirs) != 1:
            return set()
        target_dir = dirs[0]
        return {
            rel for rel in trees
            if (rel.rsplit("/", 1)[0] if "/" in rel else "") == target_dir
        }

    # -- query -----------------------------------------------------------
    def names_visible_to(self, rel: str) -> set[str]:
        """Names assigned in any file joined to *rel* by ``source``.

        BOTH DIRECTIONS, because bash is dynamically scoped: a sourced script
        sees the sourcer's assignments and the sourcer sees the sourced
        script's. Transitive, and cycle-safe -- scripts can source each other
        in a cycle.
        """
        return self._reach.get(rel, set())


def _norm_join(base: str, rel: str) -> str:
    """POSIX-join *base* and *rel*, collapsing ``.``/``..``. No filesystem."""
    parts: list[str] = []
    for chunk in (base.split("/") if base else []) + rel.split("/"):
        if chunk in ("", "."):
            continue
        if chunk == "..":
            if parts:
                parts.pop()
            continue
        parts.append(chunk)
    return "/".join(parts)


#: A parameter expansion that supplies a DEFAULT, an ALTERNATE or an ERROR for
#: an unset name. Writing any of these is the script declaring the name may
#: arrive from outside: ``${VAR:-x}`` means "if VAR is unset or null, use x".
#:
#: Deliberately NOT the transforming forms -- ``${VAR#p}``, ``${VAR%p}``,
#: ``${VAR/a/b}``, ``${#VAR}`` -- which operate on a value the script already
#: holds and say nothing about its origin. Treating those as evidence of
#: external supply would make every local string manipulation a taint source.
_DEFAULTED_EXPANSION = re.compile(
    r"\$\{([A-Za-z_][A-Za-z0-9_]*):?[-=?+]"
)


def _externally_defaulted_names(
    tree: "tree_sitter.Tree", source: bytes,
) -> set[str]:
    """Names the file assigns AND still reads from its environment (INV-sihom).

    The conditional-default idiom is one of the commonest ways a shell script
    reads its environment -- test whether the environment supplied the name,
    assign a FALLBACK only when it did not:

        if [[ -z ${TMPDIR:-} ]]; then TMPDIR=/var/tmp; fi

    Read through the whole-file assignment rule alone, the fallback
    assignment is proof ``TMPDIR`` is a local. It is the opposite: it is the
    script saying the value MAY come from outside, and treating it as a
    definition drops real environment reads.

    Read off ``expansion`` NODES rather than the raw file so a ``${VAR:-}``
    inside a comment cannot mint a source. String interiors are deliberately
    included: the shell expands inside double quotes.
    """
    names: set[str] = set()
    for node in iter_tree(tree.root_node):
        if node.type == "expansion":
            names.update(_DEFAULTED_EXPANSION.findall(node_text(node, source)))
    return names


def _assigned_names(tree: "tree_sitter.Tree", source: bytes) -> set[str]:
    """Names this file SETS ITSELF -- INV-jurif's whole-file discriminator.

    Not simply "names assigned": a name the file assigns is excluded again
    when the file also reads it with a default operator, because that
    assignment is a fallback rather than a definition (INV-sihom). The
    subtraction lives here, in the ONE HOME, rather than at either consumer:
    the edge extractor and the repo index must agree exactly, and a second
    copy of this rule is how the two drift into calling different things an
    environment read.
    """
    names: set[str] = set()
    for node in iter_tree(tree.root_node):
        if node.type in ("variable_assignment", "for_statement"):
            name_node = find_child_by_type(node, "variable_name")
            if name_node is not None:
                names.add(node_text(name_node, source))
    return names - _externally_defaulted_names(tree, source)


def _redirect_origin_names(
    tree: "tree_sitter.Tree",
    source: bytes,
    assigned_names: set[str],
) -> dict[int, tuple[str, ...]]:
    """Per write redirect, the EXTERNALLY-DERIVED names the shell can put there.

    bash carries no dataflow (``dataflow_capable=False``), so without this
    map a taint finding in a shell script is call-graph reachability alone:
    "this file reads the environment somewhere AND reaches a function that
    writes somewhere". Most environment names a file reads cannot reach what
    the shell writes, so a redirect sink is narrowed to the names that can
    (WI-zovuz).

    WHAT THE SHELL CONTRIBUTES, and it is exactly three things:

    1. the redirect's TARGET operand — ``> "$OUT"`` chooses *where* with a
       value this program holds;
    2. a HEREDOC body, which the shell expands itself before handing the
       result to the command's stdin. Missing this is a false ALL-CLEAR over
       ``cat > cfg <<EOF\npassword = $DB_PASSWORD\nEOF`` — every stage is
       external there and the secret is still written. A quoted delimiter
       (``<<'EOF'``) suppresses expansion, and the grammar already reflects
       that by emitting no expansion node;
    3. the ARGUMENTS of every producing stage. Deliberately every stage, not
       only shell builtins: ``sed -E "s#x#${v}#" f > out``
       interpolates an in-process value THROUGH an external command, and
       ``echo "$SECRET" | base64 -d > cert`` carries a real signing
       certificate from stage one while the stage feeding the redirect is
       external. Both are why the byte-producer question ("is the writer
       external?") is the WRONG one; this asks whether a NAME can reach.

    Returns a mapping keyed by the ``file_redirect`` node's start byte, which
    is unique per site — deliberately not by line, because two redirects on
    one line must not collapse (INV-vukiv).
    """
    # A PARSE FAILURE IS NOT A PROOF OF EMPTINESS, and the damage is not
    # local. tree-sitter recovers from a shape it cannot model with an ERROR
    # node, and an unparsed heredoc body is then attached NOWHERE —
    # `<<EOF cat >/etc/dnsmasq.conf` lands the ERROR on a SIBLING statement
    # while the redirect itself parses cleanly, so a parent-scoped check reads
    # it as "no name reaches" over a body that writes a value read from the
    # environment. Answering for the whole file only when the whole file
    # parsed is the only scope that holds. Few bash files carrying a redirect
    # contain an ERROR or MISSING node, so the conservative scope costs
    # little.
    if any(n.type == "ERROR" or n.is_missing
           for n in iter_tree(tree.root_node)):
        return {}

    def _is_external(name: str) -> bool:
        # The same discriminator the env-read branch uses one level up: a name
        # this file assigns is not external, and neither is one BASH assigns.
        # Host-DESCRIPTION names stay in (INV-tutar routes them to a different
        # label, but they are still a taint source, so a gate built on this set
        # must not let them through unseen).
        return bool(
            name
            and name not in assigned_names
            and (name[0].isalpha() or name[0] == "_")
            and name not in _SHELL_STATE_NAMES
        )

    derived: dict[str, set[str]] = {}
    for node in iter_tree(tree.root_node):
        # A LOOP VARIABLE IS A BINDING, and missing it is a false ALL-CLEAR.
        # `for f in $SECRET_LIST; do echo "$f" > out; done` writes the secret,
        # and the env-read rule one level up already treats `f` as ASSIGNED
        # (``for_statement`` is in its own set), so without this clause `f`
        # would be neither an external name nor derived from one, and the
        # redirect would report reaching nothing.
        if node.type not in ("variable_assignment", "for_statement"):
            continue
        target = find_child_by_type(node, "variable_name")
        if target is None:  # pragma: no cover - grammar always yields one
            continue
        rhs: list[str] = []
        for child in node.children:
            if child is target or child.type == "=":
                continue
            # A for-statement's body is not part of the binding — only the
            # word list it iterates is. Taking the body too would credit every
            # name mentioned anywhere in the loop.
            if node.type == "for_statement" and child.type in ("do_group",
                                                               "compound_statement"):
                continue
            rhs.extend(_expansion_names(child, source))
        derived.setdefault(node_text(target, source), set()).update(rhs)

    # Positional binding: `download "$A" "$B"` binds $1/$2 inside download.
    # Whole-file and union-over-call-sites, matching the assigned_names rule's
    # own reason — bash is dynamically scoped, so a per-call-site answer would
    # claim a precision the language does not offer.
    functions = {
        name: node
        for node in iter_tree(tree.root_node)
        if node.type == "function_definition"
        for name in (_extract_function_name(node, source),)
        if name
    }
    positional: dict[str, dict[str, set[str]]] = {}
    for node in iter_tree(tree.root_node):
        if node.type != "command":
            continue
        name_node = find_child_by_type(node, "command_name")
        if name_node is None:  # pragma: no cover - grammar always yields one
            # tree-sitter-bash synthesizes a `command_name` for every
            # `command`, inserting a MISSING word rather than omitting the
            # node (verified on `FOO=bar > out`). The `word` guard below is
            # the one that actually fires.
            continue
        word = find_child_by_type(name_node, "word")
        if word is None:
            continue
        called = node_text(word, source)
        if called not in functions:
            continue
        args = [c for c in node.children if c is not name_node]
        slot = positional.setdefault(called, {})
        for index, arg in enumerate(args, start=1):
            slot.setdefault(str(index), set()).update(
                _expansion_names(arg, source))

    def _enclosing_function(node: "tree_sitter.Node") -> Optional[str]:
        current = node.parent
        while current is not None:
            if current.type == "function_definition":
                return _extract_function_name(current, source)
            current = current.parent
        return None

    def _origins(name: str, fn: Optional[str],
                 seen: frozenset[str]) -> set[str]:
        if name in seen:  # a = "$b"; b = "$a" must terminate
            return set()
        seen = seen | {name}
        if _is_external(name):
            return {name}
        if name.isdigit() and fn is not None:
            return {
                origin
                for bound in positional.get(fn, {}).get(name, ())
                for origin in _origins(bound, fn, seen)
            }
        return {
            origin
            for parent in derived.get(name, ())
            for origin in _origins(parent, fn, seen)
        }

    out: dict[int, tuple[str, ...]] = {}
    for node in iter_tree(tree.root_node):
        if node.type != "file_redirect":
            continue
        if not any(c.type in _WRITE_REDIRECT_OPS for c in node.children):
            continue
        parent = node.parent
        fn = _enclosing_function(node)
        names: list[str] = []
        target = next(
            (c for c in node.children
             if c.type in ("word", "string", "raw_string", "concatenation",
                           "simple_expansion", "expansion")),
            None,
        )
        if target is not None:
            names.extend(_expansion_names(target, source))
        if parent is not None:
            for sibling in parent.children:
                # Skip EVERY file_redirect, not just this one by identity:
                # tree-sitter hands out a fresh Node wrapper per access, so an
                # `is` comparison silently never matches. Skipping the type is
                # also the more correct rule — in `cmd > out 2> "$LOG"` the
                # second redirect's target is not what the first one writes.
                if sibling.type == "file_redirect":
                    continue
                names.extend(_stage_expansion_names(sibling, source))
        origins: set[str] = set()
        for name in names:
            origins |= _origins(name, fn, frozenset())
        out[node.start_byte] = tuple(sorted(origins))
    return out


class BashAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based Bash/shell script analyzer.

    Uses tree-sitter-bash to parse .sh, .bash, and extensionless shebang files.
    Extracts functions, exported variables, aliases, source/dot imports, and
    function call edges.

    Overrides ``_find_source_files`` because bash scripts can lack file extensions
    and require shebang-line detection (#!/bin/bash).

    Overrides ``register_symbol`` to register only function symbols and the
    file pseudo-node for cross-file call resolution (exports and aliases are
    file-local).
    """

    lang = "bash"
    file_patterns: ClassVar[list[str]] = ["*.sh", "*.bash"]
    grammar_module = "tree_sitter_bash"
    #: Pass 1 keeps nothing between files; Pass 2 keeps only the repository
    #: index (:meth:`_repo_index`), read from disk, which :meth:`pass2_facts`
    #: builds before Pass 2 so forked workers share it.
    keeps_no_pass_state: ClassVar[bool] = True
    #: The tree of the run in progress (:meth:`analyze`); ``None`` outside one.
    _run_root: Optional[Path] = None

    def analyze(self, repo_root: Path, max_files: Optional[int] = None) -> AnalysisResult:
        """The base two-pass analysis, with the tree kept for
        :meth:`pass2_facts`."""
        self._run_root = repo_root
        try:
            return super().analyze(repo_root, max_files)
        finally:
            self._run_root = None

    def pass2_facts(self) -> tuple[()]:
        """No facts; the repository index is built here, in this process,
        once, rather than by every forked worker of Pass 2 (the first file
        whose Pass 2 asks for it would build it; this builds the same one)."""
        if self._run_root is not None:
            # ``_repo_index`` takes the root from a file's path and its
            # relative path; any name under the root gives the root.
            self._repo_index(self._run_root / "_", "_")
        return ()

    def _find_source_files(self, repo_root: Path) -> Iterator[Path]:
        """Yield bash source files, including extensionless shebang scripts."""
        yield from find_bash_files(repo_root)

    def parse_source(
        self, parser: "tree_sitter.Parser", source: bytes,
    ) -> "tuple[bytes, tree_sitter.Tree]":
        """Parse the script a shell would run, not an appended binary (WI-fisoh).

        :func:`shell_text` keeps byte length, so both of the base class's rules
        for this hook hold: every span still points at the real file, and the
        hook is idempotent (its output holds no NUL, so ``shell_text`` returns
        it unchanged and Pass 2's re-parse through the hook gives this tree).
        """
        text = shell_text(source)
        return text, parser.parse(text)

    def extract_symbols_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        run: AnalysisRun,
    ) -> FileAnalysis:
        """Extract symbols from a single Bash file.

        Detects function definitions (both 'function name()' and 'name()' styles),
        exported variables (one Symbol per variable the file exports, however
        many statements export it -- WI-nasil), and alias definitions.
        """
        analysis = FileAnalysis()

        # File-identity anchor for this file's symbols (WI-bokab).
        # ``rel_path`` is the repo-relative path (the base-class extract
        # contract passes it). Folded into compute_stable_id's
        # containing_stable_id slot so same-name functions in different files
        # hash distinctly. Computed once and reused across this file's symbols.
        file_anchor = self._file_anchor(rel_path)

        # Emit the file pseudo-node as kind="file" with the canonical file-id
        # shape so the orchestrator file-symbol synthesizer dedups against it
        # (existing_ids check) rather than adding a second Symbol for the
        # same path when an edge targets the file id (INV-kokaj). File-kind
        # is the cross-language canonical for
        # "this file" (see analyze.base.make_file_id); this Symbol provides
        # an enclosing scope for module-level edges (function calls outside
        # any function definition) so the script remains reachable in slice
        # traversal.
        end_line = tree.root_node.end_point[0] + 1
        # INV-tajap: every bash file we successfully parse is an executable
        # entry point — either it has a shebang (find_bash_files's discovery
        # criterion for extensionless files) or it has a .sh / .bash extension
        # (executable by convention). Stamp a ``shell_script`` concept on the
        # file Symbol so entrypoints.py's concept-driven pipeline picks it up
        # as a SHELL_SCRIPT entrypoint (parallel to Python's ``main_guard``).
        module_symbol = Symbol(
            id=make_file_id("bash", rel_path),
            name=rel_path,
            kind="file",
            language="bash",
            path=rel_path,
            span=Span(start_line=1, end_line=end_line, start_col=0, end_col=0),
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            meta={"concepts": [{"concept": "shell_script", "framework": "bash"}]},
        )
        analysis.add_symbol(module_symbol)

        # Names this file already has an export Symbol for (WI-nasil).
        exported_names: set[str] = set()

        for node in iter_tree(tree.root_node):
            if node.type == "function_definition":
                func_name = _extract_function_name(node, source)
                if func_name:
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    symbol_id = make_symbol_id("bash", rel_path, start_line, end_line, func_name, "function")

                    # Bash functions don't have formal parameters - they use $1, $2, etc.
                    # Signature is always "()" since there's no parameter declaration syntax
                    symbol = Symbol(
                        id=symbol_id,
                        name=func_name,
                        kind="function",
                        language="bash",
                        path=rel_path,
                        span=Span(
                            start_line=start_line,
                            end_line=end_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        signature="()",
                        # end_line - start_line + 1, the convention in the
                        # ``Symbol.line_span`` docstring (ir.py). Without it,
                        # bash function symbols render as ``? LOC`` in
                        # dead-code-maybe output (WI-pulor).
                        line_span=end_line - start_line + 1,
                        # INV-loguk: McCabe complexity over the bash grammar's
                        # if/elif/for/while/case decision points.
                        cyclomatic_complexity=compute_cyclomatic_complexity(
                            node, "bash",
                        ),
                        stable_id=self.compute_stable_id(
                            node, kind="function", name=func_name,
                            qualified_name=nested_qualified_name(
                                _enclosing_function_names(node, source), func_name,
                            ),
                            file_stable_id=file_anchor,
                        ),
                    )
                    analysis.add_symbol(symbol, node)
                    analysis.symbol_by_name[func_name] = symbol

            elif node.type == "declaration_command":
                # WI-nasil: ONE export Symbol per exported VARIABLE per file,
                # at the first statement that exports it. Exporting is an
                # attribute of the variable: `export X=2` after `export X=1`
                # re-assigns it and a bare `export X` re-sets the attribute;
                # neither makes a second exported variable -- and the
                # kind's identity factory (`make_export_stable_id`) is
                # `(language, path, name)`. One Symbol per STATEMENT would give
                # a re-exported name several same-(path, name, kind) nodes that
                # only the `:occ:<n>` re-hash tells apart.
                for var_name in _exported_variable_names(node, source):
                    if var_name in exported_names:
                        continue
                    exported_names.add(var_name)
                    start_line = node.start_point[0] + 1
                    symbol_id = make_symbol_id("bash", rel_path, start_line, start_line, var_name, "export")

                    symbol = Symbol(
                        id=symbol_id,
                        name=var_name,
                        kind="export",
                        language="bash",
                        path=rel_path,
                        span=Span(
                            start_line=start_line,
                            end_line=start_line,
                            start_col=node.start_point[1],
                            end_col=node.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                    )
                    analysis.add_symbol(symbol, node)

            elif node.type == "command":
                cmd_name_node = find_child_by_type(node, "command_name")
                if cmd_name_node:
                    word_node = find_child_by_type(cmd_name_node, "word")
                    if word_node:
                        cmd_name = node_text(word_node, source)

                        if cmd_name == "alias":
                            alias_name = _extract_alias_info(node, source)
                            if alias_name:
                                start_line = node.start_point[0] + 1
                                symbol_id = make_symbol_id("bash", rel_path, start_line, start_line, alias_name, "alias")

                                symbol = Symbol(
                                    id=symbol_id,
                                    stable_id=scoped_stable_id(
                                        kind="alias", lang="bash", path=rel_path,
                                        name=alias_name,
                                        scope=_enclosing_function_names(node, source),
                                    ),
                                    name=alias_name,
                                    kind="alias",
                                    language="bash",
                                    path=rel_path,
                                    span=Span(
                                        start_line=start_line,
                                        end_line=start_line,
                                        start_col=node.start_point[1],
                                        end_col=node.end_point[1],
                                    ),
                                    origin=PASS_ID,
                                    origin_run_id=run.execution_id,
                                )
                                analysis.add_symbol(symbol, node)

        return analysis

    def register_symbol(
        self,
        symbol: Symbol,
        global_symbols: dict,
    ) -> None:
        """Register function symbols (and the file pseudo-node) for resolution.

        Exports and aliases are file-local; only functions can be called
        from other files via 'source' + function-name invocation.

        ``file`` is registered alongside ``function`` so the file pseudo-node
        is reachable from the global registry — Pass 2 looks up the file
        Symbol by name to attribute top-level calls (calls outside any
        function definition) to it (INV-kokaj).
        """
        if symbol.kind in ("function", "file"):
            global_symbols[symbol.name] = symbol

    #: (repo root, index) for the tree most recently analyzed. The module
    #: keeps ONE analyzer instance, so this is reset when the root changes
    #: rather than accumulating an entry per repository.
    _bash_repo_index: Optional[tuple[Path, "_RepoBashIndex"]] = None

    def _repo_index(
        self, file_path: Path, rel_path: str,
    ) -> Optional["_RepoBashIndex"]:
        """The repo-wide bash index for the tree *file_path* lives in.

        Built once per repository root and cached on the analyzer. The root is
        recovered from the file's own path rather than threaded through the
        base-class signature, which keeps this entirely inside bash.py.
        """
        try:
            root = Path(str(file_path)[: -len(rel_path)] or ".")
        except (TypeError, ValueError):  # pragma: no cover - defensive
            return None
        cached = self._bash_repo_index
        if cached is not None and cached[0] == root:
            return cached[1]
        try:
            index = _RepoBashIndex(root, self._create_parser())
        except Exception:  # pragma: no cover - never fail analysis for this
            return None
        self._bash_repo_index = (root, index)
        return index

    def extract_edges_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        local_symbols: dict[str, Symbol],
        global_symbols: dict,
        run: AnalysisRun,
        import_aliases: dict[str, str],
        resolver: NameResolver,
    ) -> list[Edge]:
        """Extract edges from a file using global symbol knowledge.

        Detects:
        - source/dot imports (source utils.sh, . ./local.sh)
        - function calls (both local and cross-file via resolver)
        """
        edges: list[Edge] = []
        _caller_path = str(file_path)
        file_id = make_file_id("bash", rel_path)

        # Look up the file pseudo-node by its canonical name (the rel_path
        # the Pass 1 emitter stamped) for top-level call attribution
        # (INV-kokaj).
        module_symbol: Symbol | None = global_symbols.get(rel_path)

        # By the declaration's POSITION, never its name (:func:`symbols_at`):
        # two definitions of one function, on one line or two, are two symbols
        # and each anchors its own calls.
        functions_at = symbols_at([
            s for s in self.file_symbols(local_symbols) if s.kind == "function"
        ])

        def _get_enclosing_function(node: "tree_sitter.Node") -> Optional[Symbol]:
            """Walk up the tree to find enclosing function."""
            current = node.parent
            while current is not None:
                if current.type == "function_definition":
                    sym = symbol_declared_by(current, functions_at)
                    if sym is not None:
                        return sym
                current = current.parent
            return None  # pragma: no cover - defensive

        # WI-javoh: dedup external-command launches per (caller, command_name).
        # A script that calls ``git`` N times from one function is ONE launch
        # relationship, not N — hygiene that keeps the disclosed
        # ``command_launch`` cohort honest (an invocation-count multiplicity,
        # not a distinct boundary each time).
        seen_launches: set[tuple[str, str]] = set()

        # Names ASSIGNED anywhere in this file (INV-jurif). A name that is
        # expanded but never assigned here (or in a file joined by `source`,
        # below) came from the environment. Deliberately whole-file rather
        # than per-scope: bash assignment is dynamically scoped and a name
        # assigned in one function is visible in another it calls, so a
        # per-scope rule would call an assigned name an env read and
        # over-report. Erring toward FEWER sources is the right
        # direction for a taint SOURCE — a missed source under-reports, an
        # invented one manufactures findings that do not exist.
        assigned_names = _assigned_names(tree, source)

        # Plus names assigned in any file joined to this one by `source`
        # (INV-pujob). bash is dynamically scoped in BOTH directions -- the
        # sourced script sees the sourcer's assignments (a DESTINATION
        # assigned in a build script and read by every script it sources) and
        # the sourcer sees the sourced script's (a GHCURL assigned in a sourced
        # library). The file alone would call DESTINATION an environment read
        # and a host_secret source.
        #
        # FAILS CLOSED BY CONSTRUCTION: the index contributes names only for
        # `source` targets it RESOLVED, and every ambiguous or unrecognised
        # target resolves to nothing. This direction removes taint SOURCES, so
        # an over-eager resolution is a false all-clear, not a false positive.
        index = self._repo_index(file_path, rel_path)
        if index is not None:
            assigned_names = assigned_names | index.names_visible_to(rel_path)

        # Which externally-derived names can reach what the SHELL writes at
        # each redirect (WI-zovuz). Computed once per file — the derivation
        # closure is whole-file, so recomputing it per redirect would be the
        # same answer at N times the cost.
        redirect_origins = _redirect_origin_names(tree, source, assigned_names)

        for node in iter_tree(tree.root_node):
            if node.type in ("simple_expansion", "expansion"):
                # `$API_KEY` reads the environment. This is bash's taint
                # SOURCE half (the redirect branch below is the SINK half):
                # with no sources, bash fails the both-halves predicate and
                # every claim on a repo containing a shell script is
                # `inconclusive` (INV-jurif).
                #
                # Emitted as module_attr_ref on the shipped os.environ
                # precedent: an environment read is an attribute access, not a
                # call. One catalogue row matches every variable, exactly as
                # `os.environ` matches any subscript of it — enumerating
                # variable names would be a curated list that is wrong the
                # moment a repo invents a name.
                name_node = find_child_by_type(node, "variable_name")
                if name_node is None:
                    continue
                var_name = node_text(name_node, source)
                if not var_name or var_name in assigned_names:
                    continue
                # Positional/special params ($1, $?, $$) are shell state, not
                # environment.
                if not var_name[0].isalpha() and var_name[0] != "_":
                    continue
                # Names bash itself maintains ($BASH_SOURCE, $RANDOM,
                # $LINENO) are not environment reads either (INV-nular).
                #
                # THE RULE IS WHO SET THE VARIABLE, not whether the name looks
                # sensitive — a sensitivity list is the curated name list the
                # env_read row exists to refuse (it is wrong the moment a repo
                # invents a name, and wrong in the SILENT direction). It is
                # the assigned-names discriminator one level out: a name the
                # SCRIPT assigns is not an environment read, and neither is a
                # name BASH assigns. $HOME stays an env read because bash does
                # not set it, it inherits it.
                if var_name in _SHELL_STATE_NAMES:
                    continue
                if var_name in _HOST_DESCRIPTION_NAMES:
                    # env_read auto-derives the host_secret label, so routing
                    # OSTYPE through it would count a host DESCRIPTION read as
                    # a credential flow. The read is real and stays reported —
                    # reclassified, not suppressed (INV-tutar).
                    dst = "bash:shell:0-0:shell.hostinfo:attribute"
                else:
                    dst = "bash:env:0-0:env.environ:attribute"
                owner = _get_enclosing_function(node) or module_symbol
                if owner is None:  # pragma: no cover - defensive
                    continue
                edges.append(Edge.create(
                    src=owner.id,
                    dst=dst,
                    edge_type="module_attr_ref",
                    line=node.start_point[0] + 1,
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    evidence_type="module_attribute_reference",
                    meta={"env_var": var_name},
                ))
            elif node.type == "file_redirect":
                # INV-vavup: the SHELL'S OWN write, which is a different
                # surface from a launched program's I/O. ADR-0016 forbids
                # attributing curl's network activity to the script that ran
                # it; it says nothing about `echo x > file`, where the shell
                # itself opens and writes the target (echo is a builtin, and
                # even for an external command the redirection is established
                # before exec). Attributing fs_write here is the same standing
                # os.remove has in python.
                #
                # ANALYZER EMITS, CATALOGUE CLASSIFIES — the shipped
                # module_attr_ref precedent (os.environ is an attribute
                # access, not a call, and reaches the boundary pipeline as a
                # synthesized edge). The row lives in io_primitives/bash.yaml.
                # Compute the enclosing symbol HERE rather than reading the
                # `current_function` the command branch happens to have left
                # behind: that binding depends on tree-walk order, so a
                # redirect reached before any command would read a stale
                # value or none at all.
                edge = self._redirect_edge(
                    node, source,
                    _get_enclosing_function(node) or module_symbol, run,
                    redirect_origins.get(node.start_byte),
                )
                if edge is not None:
                    edges.append(edge)
            elif node.type == "command":
                cmd_name_node = find_child_by_type(node, "command_name")
                if cmd_name_node:
                    word_node = find_child_by_type(cmd_name_node, "word")
                    if word_node:
                        cmd_name = node_text(word_node, source)
                        line = node.start_point[0] + 1

                        # Handle source/. commands
                        if cmd_name in ("source", "."):
                            words = [
                                c for c in node.children if c.type == "word" and c != word_node
                            ]
                            if words:
                                sourced_path = node_text(words[0], source)
                                # dst is a well-formed 5-part id, not the raw
                                # sourced_path: a bare path such as
                                # '/etc/kafka/docker/launch' falls through
                                # ir._parse_dangling_id and lands in the
                                # language slot of the synthesized boundary
                                # node. sourced_path rides on edge.meta for
                                # path-based consumers (WI-hugom).
                                dst_basename = (
                                    sourced_path.rsplit("/", 1)[-1]
                                    or sourced_path
                                )
                                # Minted, so a ``:`` in the basename folds to
                                # ``.`` in the name slot (ADR-0036 Ruling 1).
                                dst_id = make_symbol_id(
                                    "bash", sourced_path, 0, 0, dst_basename, "file",
                                )
                                edges.append(Edge.create(
                                    src=file_id,
                                    dst=dst_id,
                                    edge_type="sources",
                                    line=line,
                                    evidence_type="source_statement",
                                    origin=PASS_ID,
                                    origin_run_id=run.execution_id,
                                    meta={"sourced_path": sourced_path},
                                ))

                        # Track function calls
                        else:
                            current_function = _get_enclosing_function(node) or module_symbol
                            if current_function is not None:
                                if cmd_name in local_symbols:
                                    callee = local_symbols[cmd_name]
                                    edges.append(Edge.create(
                                        src=current_function.id,
                                        dst=callee.id,
                                        edge_type="calls",
                                        line=line,
                                        evidence_type="ast_call",
                                        origin=PASS_ID,
                                        origin_run_id=run.execution_id,
                                        meta={"call_construct": "function"},
                                        resolved_by=resolved_by.SAME_FILE,
                                    ))
                                else:
                                    # Check global symbols via resolver
                                    lookup_result = resolver.lookup(cmd_name, caller_path=_caller_path)
                                    if lookup_result.found and lookup_result.symbol is not None:
                                        edges.append(Edge.create(
                                            src=current_function.id,
                                            dst=lookup_result.symbol.id,
                                            edge_type="calls",
                                            line=line,
                                            evidence_type="ast_call",
                                            resolution_score=lookup_result.confidence,
                                            origin=PASS_ID,
                                            origin_run_id=run.execution_id,
                                            meta={"call_locality": "cross_file"},
                                            resolved_by=lookup_result.resolved_by,
                                        ))
                                    elif (
                                        cmd_name not in SHELL_BUILTINS
                                        # WI-fisoh: never a blob or ''.
                                        and _plausible_command_name(cmd_name)
                                    ):
                                        # WI-javoh: an EXTERNAL PROGRAM launch —
                                        # neither a defined shell function nor a
                                        # resolver-resolved symbol nor a builtin.
                                        # A subprocess crossing (arbitrary code
                                        # execution). Prestamp io_boundary so it
                                        # rides the io-boundary aggregation as a
                                        # DISCLOSED ``command_launch`` chain
                                        # (excluded from total_io_edges). Opacity
                                        # is carried by is_resolved=False (the
                                        # launched program has no in-tree source);
                                        # dst_ref gives the external identity.
                                        key = (current_function.id, cmd_name)
                                        if key not in seen_launches:
                                            seen_launches.add(key)
                                            edges.append(Edge.create(
                                                src=current_function.id,
                                                # Minted: a command written
                                                # ``file:close`` keeps its
                                                # name in dst_ref, and the
                                                # id's name slot folds ``:``.
                                                dst=make_symbol_id(
                                                    "bash", cmd_name, 0, 0,
                                                    cmd_name, "unresolved",
                                                ),
                                                dst_ref=ExternalRef(
                                                    lang="bash",
                                                    module_path=cmd_name,
                                                    name=cmd_name,
                                                ),
                                                edge_type="calls",
                                                line=line,
                                                evidence_type="ast_call",
                                                is_resolved=False,
                                                origin=PASS_ID,
                                                origin_run_id=run.execution_id,
                                                meta={
                                                    "io_boundary": "command_launch",
                                                    "io_primitive": cmd_name,
                                                    "call_construct": "function",
                                                },
                                            ))

        return edges

    # POSIX redirection operators, mapped to the mode they open the target
    # in. `>` and `>>` are ONE primitive at two modes, not two primitives —
    # the truncate/append distinction rides on io_mode (the builtins.open
    # pattern) so it cannot become an INV-zumin row-order collision. `>|` is
    # `>` with noclobber defeated: same write, same mode.
    # The MODE only. Which BOUNDARY an operator crosses is the catalogue's
    # call (io_primitives/bash.yaml), not the analyzer's — ADR-0016's
    # amendment puts the operator in data so a divergent shell (tcsh, fish)
    # can be given different rows without touching this file.
    _REDIRECT_OPS: ClassVar[dict[str, str]] = {
        ">": "w", ">|": "w", ">>": "a", "<": "r",
    }

    #: Targets that name a KERNEL DEVICE rather than a place in a filesystem.
    #: Read as a filesystem write, `echo "$API_KEY" > /dev/null` would violate
    #: `{boundary: fs_write, must_not_exist: true}`, yet nothing is written to
    #: any filesystem — the kernel discards the bytes, so no observation
    #: anywhere differs because the redirect ran. That is what makes such a
    #: finding VACUOUS rather than merely imprecise (INV-nular).
    #:
    #: `/dev/null` is separated from the STANDARD STREAMS because they are not
    #: the same fact. A write to `/dev/stderr` really does leave the process
    #: and really can publish a secret — it is a `logging` crossing, not a
    #: filesystem one — so it is MARKED here and deliberately not reclassified:
    #: which boundary a marked target crosses is the boundary layer's call
    #: (`io_boundary`'s target-kind maps and the bash catalogue), not this
    #: analyzer's (INV-vaduk shape 4).
    _NULL_DEVICE_TARGETS: ClassVar[frozenset[str]] = frozenset({
        "/dev/null",
    })
    _STD_STREAM_TARGETS: ClassVar[frozenset[str]] = frozenset({
        "/dev/stdout", "/dev/stderr", "/dev/stdin", "/dev/tty", "/dev/console",
    })

    @classmethod
    def _target_kind(cls, target: str, resolved: bool) -> str:
        """Classify a redirect target for the boundary pipeline.

        The catalogue cannot answer this: `redirect.>` is ONE row, and whether
        it crosses a filesystem boundary depends on the target at the CALL
        SITE. That is exactly the shape `io_mode` already has — `open(p)` and
        `open(p, 'w')` are one row and two boundaries — so the analyzer stamps
        the discriminator and `io_boundary.classify_call` reads it, which is
        the one place both the boundary tagger and the coverage gate inherit.
        """
        if not resolved:
            return "unresolved"
        if target in cls._NULL_DEVICE_TARGETS:
            return "null_device"
        if (target in cls._STD_STREAM_TARGETS
                or target.startswith("/dev/fd/")):
            return "std_stream"
        return "host_path"

    def _redirect_edge(
        self,
        node: "tree_sitter.Node",
        source: bytes,
        enclosing: Optional[Symbol],
        run: AnalysisRun,
        origin_names: Optional[tuple[str, ...]] = None,
    ) -> Optional[Edge]:
        """One synthesized edge for a `file_redirect`, or None.

        Returns None for an operator outside :attr:`_REDIRECT_OPS` (fd
        duplication such as `2>&1`, and bash's `&>` / `&>>` / `>&`) and when
        there is no enclosing symbol — NOT for an unresolvable target. A
        redirect whose target is a variable (`> "$OUT"`) or a process
        substitution (`> >(tee log)`) still emits, marked unresolved: the
        write happened, and staying silent about it would fail open. An honest
        "wrote somewhere I cannot name" is strictly better than nothing. A
        here-doc is a `heredoc_redirect`, not a `file_redirect`, and never
        reaches this method.
        """
        op_node = next(
            (c for c in node.children if c.type in self._REDIRECT_OPS), None,
        )
        if op_node is None or enclosing is None:
            return None
        operator = op_node.type
        mode = self._REDIRECT_OPS[operator]

        target_node = next(
            (c for c in node.children
             if c.type in ("word", "string", "raw_string",
                           "concatenation", "simple_expansion", "expansion")),
            None,
        )
        target = node_text(target_node, source) if target_node is not None else ""
        target = target.strip('"\'')
        # A target naming a variable cannot be resolved to a path here; the
        # DDG is where that would be answered, not the analyzer.
        resolved = bool(target) and "$" not in target

        return Edge.create(
            src=enclosing.id,
            dst=f"bash:redirect:0-0:{operator}:unresolved",
            dst_ref=ExternalRef(
                lang="bash", module_path="redirect", name=operator,
            ),
            edge_type="calls",
            line=node.start_point[0] + 1,
            evidence_type="ast_call",
            is_resolved=False,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            meta={
                "io_primitive": f"redirect.{operator}",
                "io_mode": mode,
                "redirect_target": target or "<unresolved>",
                "redirect_target_resolved": resolved,
                "io_target_kind": self._target_kind(target, resolved),
                # ABSENT, not empty, when the closure could not answer: an
                # empty list is a PROOF the consumer acts on.
                **({} if origin_names is None
                   else {"redirect_origin_names": list(origin_names)}),
            },
        )


_analyzer = BashAnalyzer()


@register_analyzer("bash", find_files=find_bash_files)
def analyze_bash(root: Path) -> AnalysisResult:
    """Analyze Bash/shell scripts in a directory.

    Uses tree-sitter-bash for parsing. Falls back gracefully if not available.
    """
    return _analyzer.analyze(root)
