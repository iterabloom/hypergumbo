# SPDX-License-Identifier: AGPL-3.0-or-later
"""A name that several files declare: the caller's own file's, or nobody's.

WHY. An analyzer whose language has one flat namespace of callables (Tcl's
global procs, Pascal's routines, an assembler's labels) keeps a registry of
the whole run keyed by name, and a second file declaring the name replaces
the first: a call is then bound to whichever file was read last. Two files
that each declare one name are, in such languages, two programs (two test
files that each define ``setup``, two example programs with their own
``main`` helper): they are not loaded or linked together, and a call in one
of them means its own. A call from a third file cannot tell which is meant.
ADR-0064's ruling for that case is "unresolved beats a guess".

HOW. The registry stays the ``dict[str, Symbol]`` every analyzer is handed.
:func:`record_declaration` writes three things for a declaration: the key
itself (so every existing reader of the registry sees what it saw), a key
for "the declaration of this name in this file", and, when a second FILE
declares the name, a marker key. :func:`declaration_meant` answers a call:
the caller's own file's declaration; else nothing when several files
declare the name; else the one declaration there is. The extra keys begin
with a NUL character, which no source name and no path contains, so they
collide with no key an analyzer builds; a reader that walks the registry's
VALUES sees a symbol more than once and must not count by entry.

A declaration only its own file can see (a C function with internal
linkage) is recorded with ``seen_from_other_files=False``: its file gets it,
and for every other file it is no declaration of the name, so it makes no
tie with the one that can be linked to. A language with includes or imports
asks one question more when several files declare a name: which of them the
caller can see (:func:`declaration_in`, asked per visible file).

A second declaration of a name in ONE file replaces the first by default:
within a file "the later definition wins" is the rule of Tcl and Pascal.
It is not the rule of assembly, where two local labels of one name in one
file belong to two functions: with ``later_in_file_replaces=False`` such a
name is declared and means no declaration, for a caller of any file.
"""
from __future__ import annotations

from typing import Optional

from .ir import Symbol

_SEVERAL_FILES = "\x00several:"
_SEVERAL_IN_A_FILE = "\x00twice:"
_IN_FILE = "\x00in:"


def _in_file(key: str, path: str) -> str:
    return f"{_IN_FILE}{path}\x00{key}"


def record_declaration(
    registry: dict[str, Symbol], key: str, symbol: Symbol, *,
    later_in_file_replaces: bool = True,
    seen_from_other_files: bool = True,
) -> None:
    """Register ``symbol`` as the declaration of ``key`` in its file."""
    if seen_from_other_files:
        earlier = registry.get(key)
        if earlier is not None and earlier.path != symbol.path:
            registry[_SEVERAL_FILES + key] = symbol
        registry[key] = symbol
    if not later_in_file_replaces and _in_file(key, symbol.path) in registry:
        registry[_SEVERAL_IN_A_FILE + key] = symbol
    registry[_in_file(key, symbol.path)] = symbol


def declaration_in(
    registry: dict[str, Symbol], key: str, path: str,
) -> Optional[Symbol]:
    """The declaration of ``key`` in the file ``path``, if it has one."""
    return registry.get(_in_file(key, path))


def declaration_meant(
    registry: dict[str, Symbol], key: str, caller_path: Optional[str],
) -> tuple[Optional[Symbol], bool]:
    """``(declaration, declared)`` for a call of ``key`` from ``caller_path``.

    ``declared`` says whether the run declares the name at all, so that a
    caller trying several names in order (a namespace, then the global one)
    stops at the first one that exists. The declaration is the caller's own
    file's; ``None`` when several files declare the name and the caller's
    does not; else the single one.

    ``caller_path=None``: the file the call is written in is no evidence of
    what it means (a call through a receiver names a member of the
    receiver's type). Then no file is preferred: a name several files
    declare means nothing, a name one file declares means that one.
    """
    if _SEVERAL_IN_A_FILE + key in registry:
        return None, True
    own = declaration_in(registry, key, caller_path) if caller_path is not None else None
    if own is not None:
        return own, True
    if _SEVERAL_FILES + key in registry:
        return None, True
    found = registry.get(key)
    return found, found is not None
