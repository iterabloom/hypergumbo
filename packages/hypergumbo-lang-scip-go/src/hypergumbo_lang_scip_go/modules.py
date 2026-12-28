# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which modules scip-go is run on, and how their indexes become one.

scip-go indexes one Go module per run: the packages under one ``go.mod``,
with every path in the index relative to that module's directory. A
repository can hold several modules (a ``tools/go.mod`` beside the root's,
one per example, one per plugin), and a nested module's packages are not
part of its parent's. So the backend runs the indexer once per module and
this module turns each run's index into a piece of one index of the
repository.

WHICH MODULES (:func:`repository_modules`). The ones the syntax arm found
(:func:`hypergumbo_lang_mainstream.go.go_modules`): every ``go.mod`` that file
discovery reaches, so a module in an ignored directory is not one and a
module under a committed ``vendor`` is. Shallowest first, then by path: the
order of the runs and of the documents in the joined index.

TWO EDITS PER INDEX (:func:`place_module`), on the parsed protobuf:

1. **Paths.** ``Document.relative_path`` gets the module's directory in
   front, so it names the file from the repository root as every other
   record of the map does.

2. **One version for the tree's own modules.** A scip-go symbol carries the
   module path and a version (``scip-go gomod example.com/m v1.4.0
   `example.com/m/store`/New().``). Each run is told to write
   :data:`TREE_VERSION` for the module it indexes; a reference from one
   module of the tree to another carries whatever version the referring
   ``go.mod`` requires, which is not the string the other module's own run
   wrote. Every symbol whose module path is one of the tree's is rewritten
   to :data:`TREE_VERSION`, so the reference and the definition are one
   symbol and the edge binds to the tree's source. That is the syntax arm's
   rule too: a module of the tree that another imports is bound to its
   source here, whatever version the importer pins.

The bytes returned are a serialized ``Index`` again. Protobuf reads two
serialized messages laid end to end as one merged message, so the pieces are
joined by concatenation, as the scip-typescript backend joins its runs.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Collection, Dict, List, NamedTuple

from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_lang_mainstream.go import go_modules

#: The generated bindings carry no type information.
_generated: Any = scip_pb2

#: The version every run is told to write for the module it indexes
#: (``--module-version``), and the one every symbol of a module of the tree
#: is given. Without it scip-go asks ``git`` for the version.
TREE_VERSION = "0"

_SCHEME = "scip-go gomod "


class ModuleDir(NamedTuple):
    """One module of the repository: its ``module`` line, where it is, and
    that place from the repository root (``""`` for the root itself)."""

    path: str
    directory: Path
    relative: str


def repository_modules(repo_root: Path) -> List[ModuleDir]:
    """The repository's modules, shallowest first, then by relative path."""
    root = repo_root.resolve()
    found: List[ModuleDir] = []
    for module in go_modules(repo_root):
        directory = Path(module.directory).resolve()
        relative = directory.relative_to(root).as_posix()
        found.append(ModuleDir(module.path, directory, "" if relative == "." else relative))
    return sorted(found, key=lambda m: (len(Path(m.relative).parts) if m.relative else 0, m.relative))


def tree_version(symbol: str, tree_modules: Collection[str]) -> str:
    """``symbol`` with :data:`TREE_VERSION` when it names a module of the tree."""
    if not symbol.startswith(_SCHEME):
        return symbol
    fields = symbol.split(" ", 4)
    if len(fields) < 5 or fields[2] not in tree_modules or fields[3] == TREE_VERSION:
        return symbol
    fields[3] = TREE_VERSION
    return " ".join(fields)


def place_module(scip_bytes: bytes, directory: str, tree_modules: Collection[str]) -> bytes:
    """One run's index as a piece of the repository's (module docstring, TWO EDITS)."""
    index = _generated.Index()
    index.ParseFromString(scip_bytes)
    renamed: Dict[str, str] = {}

    def one(symbol: str) -> str:
        if symbol not in renamed:
            renamed[symbol] = tree_version(symbol, tree_modules)
        return renamed[symbol]

    def information(info: Any) -> None:
        info.symbol = one(info.symbol)
        if info.enclosing_symbol:
            info.enclosing_symbol = one(info.enclosing_symbol)
        for relationship in info.relationships:
            relationship.symbol = one(relationship.symbol)

    for document in index.documents:
        if directory:
            document.relative_path = f"{directory}/{document.relative_path}"
        for occurrence in document.occurrences:
            occurrence.symbol = one(occurrence.symbol)
        for info in document.symbols:
            information(info)
    for info in index.external_symbols:
        information(info)
    return bytes(index.SerializeToString())
