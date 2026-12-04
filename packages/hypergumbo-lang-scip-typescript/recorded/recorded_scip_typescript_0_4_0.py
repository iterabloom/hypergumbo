# SPDX-License-Identifier: AGPL-3.0-or-later
"""Recorded producer-shaped output of scip-typescript 0.4.0 (ADR-0057 §12).

scip-typescript is an npm package that is not installed in CI, so every
cross-backend test for the TypeScript and JavaScript arms consumes RECORDED
output of the real producer rather than anything derived from the syntax
arm's own records (a control that cannot fail is not a control). This module
is the one place that recording is exposed; it lives under the
scip-typescript package's ``recorded/`` directory (owned by the producer's
package, not shipped in its wheel) and is on pytest's ``pythonpath`` so
tests import it by its bare name.

ONE RECORDING: ``sample_project/``, beside the ``index.scip`` that
``hypergumbo_lang_scip_typescript.analyzer.index_repository`` produced for it
with scip-typescript 0.4.0 on node 20 (2026-12-04). That is the two runs the
analyzer makes, concatenated: the repository's projects (``tsconfig.json``
and ``tools/tsconfig.json``), then hypergumbo's own project for the one file
neither includes (``scripts/build.js``). The index is committed as protobuf
re-serialized once; the one edit is ``metadata.project_root``, rewritten
from the recording machine's absolute path to ``file:///sample_project``.
Re-record rather than edit: put ``scip-typescript`` on ``PATH``, call
``index_repository(sample_project_root(), <scratch>, log=print)``, set the
project root, write the bytes.

What the sample holds, and why each is there:

* ``src/shapes.ts``: an interface with a field and a method signature, a
  type alias, an enum, a class with a field, a constructor, a getter and a
  setter of one name, a method and a class-field arrow function; a function
  with two overload signatures; a ``const`` bound to an arrow function that
  starts on the NEXT line.
* ``src/app.ts``: a class whose methods call through callbacks (one of them
  in a fluent chain written over three lines), an object literal with a
  method, a function, and a call in top-level code.
* ``tools/report.ts`` with its own ``tsconfig.json`` that also includes
  ``src/shapes.ts``: one file in two projects.
* ``scripts/build.js``: plain JavaScript that no project includes.
* ``package.json``: the indexer names every symbol by the npm package its
  file belongs to and the path inside it. With no ``package.json`` above a
  file it writes the file's ABSOLUTE path into the symbol string instead,
  which would put the recording machine's directories into the recording.
  The repository's ``.gitignore`` ignores the name ``package.json``; this
  one is committed with ``git add -f``.

What the recording pins about the producer, read off the bytes:

* ``src/shapes.ts`` has TWO Documents, one per project that includes it.
* ``Document.language`` is empty and ``SymbolInformation.kind`` is 0 on
  every symbol; the construct is the first word of ``documentation[0]``.
* ``scale`` has three Definition occurrences under one symbol string.
* An accessor's name is ``<get>size`` / ``<set>size``, a constructor's
  ``<constructor>``; each parameter, each object-literal member and each
  file is a global symbol.
* A Definition's ``enclosing_range`` is set for classes, interfaces, enums,
  type aliases, constructors, methods with a body, functions and a
  ``const`` bound to a function; not for accessors, fields or signatures.
"""
from __future__ import annotations

from pathlib import Path

_HERE = Path(__file__).resolve().parent

PRODUCER_VERSION = "0.4.0"


def sample_project_root() -> Path:
    """The committed project the index was recorded on."""
    return _HERE / "sample_project"


def sample_project_index_bytes() -> bytes:
    """The recorded ``index.scip``, exactly as ``translate_scip_typescript_to_hg`` reads it."""
    return (_HERE / "sample_project" / "index.scip").read_bytes()


#: What the recording holds, counted off the bytes.
SAMPLE_PROJECT_COUNTS = {
    "documents": 5,
    "paths": 4,
    "global_symbols": 68,
}

#: The source files of the sample, as the index names them.
SAMPLE_PROJECT_PATHS = ("scripts/build.js", "src/app.ts", "src/shapes.ts", "tools/report.ts")

#: Every record the translation emits: (path, line, kind, name), written from
#: the SOURCE. Line 38 is ``scale``'s implementation, not its first
#: signature; line 43 is where ``label``'s arrow function starts, the line
#: after its name; the accessors keep their own kinds under one name.
SAMPLE_PROJECT_SYMBOLS = [
    ("scripts/build.js", 1, "function", "clean"),
    ("src/app.ts", 3, "class", "Registry"),
    ("src/app.ts", 4, "constructor", "constructor"),
    ("src/app.ts", 6, "method", "total"),
    ("src/app.ts", 14, "method", "names"),
    ("src/app.ts", 21, "variable", "handlers"),
    ("src/app.ts", 27, "function", "main"),
    ("src/shapes.ts", 1, "interface", "Shape"),
    ("src/shapes.ts", 2, "field", "name"),
    ("src/shapes.ts", 3, "method", "area"),
    ("src/shapes.ts", 6, "type", "Sides"),
    ("src/shapes.ts", 8, "enum", "Colour"),
    ("src/shapes.ts", 9, "field", "Red"),
    ("src/shapes.ts", 10, "field", "Blue"),
    ("src/shapes.ts", 13, "class", "Square"),
    ("src/shapes.ts", 14, "field", "name"),
    ("src/shapes.ts", 15, "field", "side"),
    ("src/shapes.ts", 17, "constructor", "constructor"),
    ("src/shapes.ts", 21, "getter", "size"),
    ("src/shapes.ts", 25, "setter", "size"),
    ("src/shapes.ts", 29, "method", "area"),
    ("src/shapes.ts", 33, "field", "describe"),
    ("src/shapes.ts", 38, "function", "scale"),
    ("src/shapes.ts", 43, "function", "label"),
    ("tools/report.ts", 3, "function", "report"),
]

#: Every ``calls`` edge: (caller's file, caller, callee's file, callee, line).
#: Read against the source, each is a call the caller's own body makes,
#: except the two the docstring of the analyzer warns of: ``total`` is
#: credited with the call its ``forEach`` callback makes and ``names`` with
#: its ``map`` callback's, and the class ``Square`` with the call in its
#: class-field arrow.
SAMPLE_PROJECT_CALLS = [
    ("src/app.ts", "main", "src/app.ts", "constructor", 28),
    ("src/app.ts", "main", "src/app.ts", "names", 29),
    ("src/app.ts", "main", "src/app.ts", "total", 30),
    ("src/app.ts", "main", "src/shapes.ts", "constructor", 28),
    ("src/app.ts", "names", "src/shapes.ts", "label", 16),
    ("src/app.ts", "total", "src/shapes.ts", "area", 9),
    ("src/shapes.ts", "Square", "src/shapes.ts", "label", 33),
    ("src/shapes.ts", "area", "src/shapes.ts", "scale", 30),
    ("src/shapes.ts", "label", "src/shapes.ts", "area", 44),
    ("tools/report.ts", "report", "src/shapes.ts", "constructor", 4),
]

#: Calls the SOURCE makes that the arm does not emit, each for a reason the
#: analyzer's docstring gives: (file, line, callee, why).
SAMPLE_PROJECT_CALLS_NOT_EMITTED = [
    ("src/app.ts", 23, "scale", "the caller is an object-literal method: no symbol with an extent"),
    ("src/app.ts", 30, "double", "the callee is an object-literal method: a dropped symbol"),
    ("src/app.ts", 33, "main", "top-level code: no enclosing declaration"),
    ("scripts/build.js", 5, "clean", "the caller is an arrow function in an object literal"),
    ("tools/report.ts", 4, "describe", "the callee is a field holding a function: a reference"),
]

#: Edge counts by type.
SAMPLE_PROJECT_EDGE_TYPES = {"calls": 10, "references": 15, "implements": 3}

#: The syntax arm's records the index's records pair with, under the two
#: declared anchors: every one of the 25, none ambiguous. The syntax arm
#: alone holds 9 more: the 4 files, the 3 callbacks, the object-literal
#: method ``double`` and the arrow function ``run``.
SAMPLE_PROJECT_PAIRING = {"scip_symbols": 25, "paired": 25, "ambiguous": 0, "syntax_only": 9}

#: Kinds on which the two arms differ among the paired records: the two
#: constructors, which the syntax arm calls methods.
SAMPLE_PROJECT_KIND_DIFFERENCES = [("constructor", "method"), ("constructor", "method")]
