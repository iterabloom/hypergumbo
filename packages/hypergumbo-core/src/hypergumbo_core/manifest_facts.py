# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a project's own manifest says to somebody about to work on it.

The sketch's Configuration section gives one line per manifest: its name,
version and licence. For the manifests at the root of the repository this adds
what comes next: which language version it needs, what it is built on, and the
commands that test and build it. Each is read from the field that states it,
never picked by likeness, so a fact is either shown whole or not at all.

Dependencies are the direct ones, in the manifest's order and without their
versions: the first :data:`_NAMED`, and how many more there are. Commands are
the names a contributor looks for (:data:`_COMMANDS`), from ``package.json``'s
``scripts`` with their text and from a ``Makefile`` or ``justfile`` by name. A command longer
than :data:`_LONGEST` characters is named without its text. A C or C++ project
has no such manifest, so its build file gives the name and version.

Every function takes text or parsed data and returns lines indented by two, to
stand under the manifest's own line. A malformed field is left out.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

#: Dependencies named before "and N more".
_NAMED = 10
#: The longest command shown whole.
_LONGEST = 100
#: The commands shown, in this order.
_COMMANDS = ("build", "test", "check", "lint", "format", "typecheck", "start", "dev")
_REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9][\w.-]*(?:\[[^\]]*\])?)")
_GO_REQUIRE = re.compile(r"^\s*(?:require\s+)?([\w.~/-]+\.[\w.~/-]+)\s+v\S+(\s*//\s*indirect)?\s*$", re.M)
#: The program that runs a file's targets, and how the file writes one.
_TARGETS = {
    "Makefile": ("make", re.compile(r"^([A-Za-z][\w-]*)\s*:(?![:=])", re.M)),
    "justfile": ("just", re.compile(r"^@?([A-Za-z][\w-]*)(?:\s[^:\n]*)?:(?!=)", re.M)),
}

_WORD = r"[\w.+-]+"
#: How each native build file names the project and its version.
_NATIVE = {
    "CMakeLists.txt": re.compile(
        rf"^\s*project\s*\(\s*\"?(?P<name>{_WORD})\"?(?=[\s)])"
        rf"(?:[^)]*?\bVERSION\s+(?P<version>{_WORD})(?=[\s)]))?", re.IGNORECASE | re.MULTILINE),
    "configure.ac": re.compile(
        rf"^AC_INIT\(\s*\[?(?P<name>{_WORD})\]?\s*,\s*(?:\[?(?P<version>{_WORD})\]?\s*[,)])?",
        re.MULTILINE),
    "meson.build": re.compile(
        rf"^project\(\s*'(?P<name>{_WORD})'(?:[^)]*?\bversion\s*:\s*'(?P<version>{_WORD})')?",
        re.MULTILINE),
}


def _text(value: object) -> str | None:
    """A short single-line string as itself. A code fence in it would end the
    block the section is printed in."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if text and "\n" not in text and "```" not in text else None


def _names(label: str, names: Iterable[str]) -> list[str]:
    found = list(dict.fromkeys(name for name in names if _text(name)))
    if not found:
        return []
    more = f" and {len(found) - _NAMED} more" if len(found) > _NAMED else ""
    return [f"  {label}: {', '.join(found[:_NAMED])}{more}"]


def _table(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _strings(value: object) -> list[str]:
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def package_json(data: Mapping[str, Any]) -> list[str]:
    """Engines, dependencies and scripts of a parsed ``package.json``."""
    lines = []
    node = _text(_table(data.get("engines")).get("node"))
    if node:
        lines.append(f"  node: {node}")
    lines += _names("dependencies", _table(data.get("dependencies")))
    lines += _names("workspaces", _strings(data.get("workspaces")))
    scripts = _table(data.get("scripts"))
    for name in _COMMANDS:
        command = _text(scripts.get(name))
        if command:
            lines.append(f"  {name}: {command}" if len(command) <= _LONGEST
                         else f"  {name}: npm run {name}")
    return lines


def pyproject(data: Mapping[str, Any]) -> list[str]:
    """Python version, dependencies, extras and build backend of a parsed
    ``pyproject.toml``, from ``[project]`` or else ``[tool.poetry]``."""
    project = _table(data.get("project"))
    poetry = _table(_table(data.get("tool")).get("poetry"))
    wanted = _table(poetry.get("dependencies"))
    lines = []
    version = _text(project.get("requires-python")) or _text(wanted.get("python"))
    if version:
        lines.append(f"  python: {version}")
    names = [found.group(1) for found in map(
        _REQUIREMENT_NAME.match, _strings(project.get("dependencies"))) if found]
    lines += _names("dependencies", names or (name for name in wanted if name != "python"))
    lines += _names("extras", _table(project.get("optional-dependencies"))
                    or _table(poetry.get("extras")))
    backend = _text(_table(data.get("build-system")).get("build-backend"))
    if backend:
        lines.append(f"  build backend: {backend}")
    return lines


def cargo(data: Mapping[str, Any]) -> list[str]:
    """Dependencies, features and workspace members of a parsed ``Cargo.toml``."""
    workspace = _table(data.get("workspace"))
    return [
        *_names("dependencies", _table(data.get("dependencies"))
                or _table(workspace.get("dependencies"))),
        *_names("features", (name for name in _table(data.get("features")) if name != "default")),
        *_names("workspace members", _strings(workspace.get("members"))),
    ]


def go_mod(content: str) -> list[str]:
    """The modules a ``go.mod`` requires directly."""
    return _names("dependencies", (
        found.group(1) for found in _GO_REQUIRE.finditer(content) if not found.group(2)))


def makefile(content: str, file: str = "Makefile") -> list[str]:
    """Which of the usual commands a ``Makefile`` or ``justfile`` has a target for."""
    program, written = _TARGETS[file]
    targets = set(written.findall(content))
    named = [f"{program} {name}" for name in _COMMANDS if name in targets]
    return [f"{file}: {', '.join(named)}"] if named else []


def native(name: str, content: str) -> list[str]:
    """The project a C or C++ build file names: ``CMakeLists.txt``,
    ``configure.ac`` or ``meson.build``. A value that is computed (a variable
    or a macro) is left out."""
    declared = _NATIVE[name].search(content)
    if not declared:
        return []
    project, version = declared.group("name"), declared.group("version")
    return [f"{name}: name: {project}" + (f"; version: {version}" if version else "")]
