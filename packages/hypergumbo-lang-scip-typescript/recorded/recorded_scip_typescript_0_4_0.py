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

SEVERAL RECORDINGS. The first is ``sample_project/``, beside the ``index.scip`` that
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

The second, ``site_project/``, holds a call of each construct the
site-resolution linker is checked on; it and each later recording are
described where their expectations are, after the first's.

What the first recording pins about the producer, read off the bytes:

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
#: its ``map`` callback's.
SAMPLE_PROJECT_CALLS = [
    ("src/app.ts", "main", "src/app.ts", "constructor", 28),
    ("src/app.ts", "main", "src/app.ts", "names", 29),
    ("src/app.ts", "main", "src/app.ts", "total", 30),
    ("src/app.ts", "main", "src/shapes.ts", "constructor", 28),
    ("src/app.ts", "names", "src/shapes.ts", "label", 16),
    ("src/app.ts", "total", "src/shapes.ts", "area", 9),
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
    ("src/shapes.ts", 33, "label", "the caller is a class-field arrow: a member with no extent"),
]

#: Edge counts by type. ``Square.area`` implementing ``Shape.area`` is the
#: one ``overrides`` (two METHOD descriptors); its Relationship also carries
#: ``is_reference``, a Find-references hint that is no edge of its own.
#: ``Square`` -> ``Shape`` and the field ``name`` -> ``Shape.name`` stay
#: ``implements``; the ``Shape`` token of ``class Square implements Shape`` is
#: that ``implements`` edge, not a ``references`` of its own. The getter and
#: the setter reading ``side`` (lines 22 and 26) are members with no extent:
#: those references are credited to none, not to ``Square``.
SAMPLE_PROJECT_EDGE_TYPES = {"calls": 9, "references": 10, "implements": 2, "overrides": 1}

#: The syntax arm's records the index's records pair with, under the two
#: declared anchors: every one of the 25, none ambiguous. The syntax arm
#: alone holds 9 more: the 4 files, the 3 callbacks, the object-literal
#: method ``double`` and the arrow function ``run``.
SAMPLE_PROJECT_PAIRING = {"scip_symbols": 25, "paired": 25, "ambiguous": 0, "syntax_only": 9}

#: Kinds on which the two arms differ among the paired records: the two
#: constructors, which the syntax arm calls methods.
SAMPLE_PROJECT_KIND_DIFFERENCES = [("constructor", "method"), ("constructor", "method")]


# ---------------------------------------------------------------------------
# SECOND RECORDING: ``site_project/`` (2026-12-05), the same producer and the
# same procedure, with ``metadata.project_root`` rewritten to
# ``file:///site_project``. It holds the constructs of the WI-figag design
# review, each a call the syntax arm leaves as an unresolved stub, so the
# site-resolution linker can be checked against the source:
#
# * ``src/app.ts`` line 3: a decorator call ``@Track()``, which the syntax arm
#   credits to the file;
# * line 8: ``this.foo.foo()`` through a parameter property;
# * line 11: a call in a class-field arrow, credited to the file;
# * lines 14-17: a fluent chain of library calls over several lines, a
#   callback calling a ``const double = () =>`` function, and a call of a
#   repository method inside a library call's argument;
# * lines 21-22: ``store`` on one line, ``.load("key")`` on the next;
# * line 26: ``side.run()`` on a ``Left | Right``: two references at one
#   token; and ``callback()``, a parameter;
# * lines 30-33: an object-literal method calling two functions;
# * lines 37-39: a callback, a call after ``"é😀"`` (the indexer's column and
#   the byte column differ), and a call of the object-literal method.
# ---------------------------------------------------------------------------


def site_project_root() -> Path:
    """The second committed project (``site_project/``)."""
    return _HERE / "site_project"


def site_project_index_bytes() -> bytes:
    """The recorded ``index.scip`` of ``site_project/``."""
    return (_HERE / "site_project" / "index.scip").read_bytes()


#: The site-resolution linker's edges on ``site_project``, written from the
#: SOURCE: (caller's file, caller as the syntax arm names it, callee's file,
#: callee, the stub's line). The caller is the syntax arm's: the file for the
#: decorator and the class-field arrow, the callback, the object-literal method.
SITE_PROJECT_RESOLVED = [
    ("src/app.ts", "src/app.ts", "src/service.ts", "Track", 3),
    ("src/app.ts", "src/app.ts", "src/service.ts", "helper", 11),
    ("src/app.ts", "_cb_map", "src/service.ts", "double", 15),
    ("src/app.ts", "twice", "src/service.ts", "double", 32),
    ("src/app.ts", "twice", "src/service.ts", "helper", 32),
    ("src/app.ts", "_cb_forEach", "src/service.ts", "helper", 37),
]

#: Stubs the linker answers to a target their caller already reaches by the
#: backend's own edge (the caller is a declaration the index models), so it
#: states them consumed and makes no edge: (stub's line, caller, callee).
SITE_PROJECT_CONSUMED = [
    (8, "Bar.run", "FooService.foo"),
    (17, "Bar.chain", "Store.load"),
    (21, "Bar.fetch", "Store.load"),
    (38, "main", "Store.load"),
]

#: Stubs answered by nothing, and why: (stub's line, callee, why).
SITE_PROJECT_UNANSWERED = [
    (14, "map", "a library method"),
    (14, "filter", "a library method"),
    (14, "join", "a library method"),
    (26, "run", "two references at the token: Left#run and Right#run"),
    (37, "forEach", "a library method"),
    (39, "twice", "an object-literal member: a local of the index"),
]


# ---------------------------------------------------------------------------
# THIRD RECORDING: ``heritage_project/`` (2026-12-05), the same producer and
# procedure, ``metadata.project_root`` rewritten to ``file:///heritage_project``.
# It holds the type headers the relationship and occurrence shims both report,
# in ``src/main.ts``:
#
# * line 9: ``interface IDerived extends IBase``: the indexer gives an
#   interface's ``extends`` no Relationship, only the token;
# * line 19: ``class Single implements IService {``, the header on one line
#   (the schema-coverage corpus's shape);
# * lines 25-27: ``class MyService`` / ``extends Base`` / ``implements
#   IService, IDerived {``, a header over three lines; a field typed
#   ``IService`` (line 28); ``run`` naming ``IService`` in its body (31),
#   calling ``super.run()`` (32) and ``this.inner.run()`` (33);
# * line 40: ``class Tiny implements IBase { other: IBase ...; ping() }``, a
#   header and a member's type on one line.
#
# Read off the bytes: every class's base, interface or class, is a
# Relationship with ``is_implementation`` alone (``MyService`` also to
# ``IBase``, through ``IDerived``: no token names it); every method's is
# ``is_implementation`` with ``is_reference``.
# ---------------------------------------------------------------------------


def heritage_project_root() -> Path:
    """The third committed project (``heritage_project/``)."""
    return _HERE / "heritage_project"


def heritage_project_index_bytes() -> bytes:
    """The recorded ``index.scip`` of ``heritage_project/``."""
    return (_HERE / "heritage_project" / "index.scip").read_bytes()


#: The heritage edges the translation emits, written from the SOURCE: (src,
#: type, dst, line). A class's heritage is one ``implements`` edge on the
#: line of the class's name, its token no ``references`` of its own; a
#: relationship no token states (``MyService`` -> ``IBase``) is on that line
#: too, where its class is declared.
#: The class ``extends Base`` is ``implements`` too: the indexer does not
#: tell a base class from an interface.
HERITAGE_PROJECT_IMPLEMENTS = [
    ("MyService", "implements", "IBase", 25),
    ("MyService", "implements", "IDerived", 25),
    ("MyService", "implements", "IService", 25),
    ("Single", "implements", "IService", 19),
    ("Tiny", "implements", "IBase", 40),
]

#: A class extending a class (an ``is_implementation`` Relationship the
#: compiler also writes for ``extends``) and an interface extending an
#: interface (no Relationship: the heritage token itself): ``extends``, on the
#: type's name line, where the syntax arm puts it.
HERITAGE_PROJECT_EXTENDS = [
    ("IDerived", "extends", "IBase", 9),
    ("MyService", "extends", "Base", 25),
]

#: Each method implementing a method: ``overrides``, child to parent, on the
#: line the child method is named on.
HERITAGE_PROJECT_OVERRIDES = [
    ("MyService.ping", "IBase.ping", 36),
    ("MyService.pong", "IDerived.pong", 37),
    ("MyService.run", "Base.run", 30),
    ("MyService.run", "IService.run", 30),
    ("Single.run", "IService.run", 20),
    ("Tiny.ping", "IBase.ping", 40),
]

#: References to a type that stay references: (src, dst, line). A method
#: naming the interface in its body. A field's type, on its own line (28)
#: and on the header's (40), is none: the field has no extent in the index,
#: and its type is not the class's reference.
HERITAGE_PROJECT_REFERENCES = [
    ("MyService.run", "IService", 31),
]


# ---------------------------------------------------------------------------
# FOURTH RECORDING: ``corpus_project/`` (2026-12-05), the same producer and
# procedure, ``metadata.project_root`` rewritten to ``file:///corpus_project``.
# ``src/main.ts`` is a copy of the schema-coverage corpus's
# ``typescript/main.ts`` (``tests/fixtures/schema-coverage-corpus``): an
# interface with a method, a class implementing both (line 23), and the
# corpus's other TypeScript constructs. It lets a survey run with the backend
# ON in CI, where scip-typescript is not installed, and be checked for edge-type
# coherence (ADR-0023 section 3).
# ---------------------------------------------------------------------------


def corpus_project_root() -> Path:
    """The fourth committed project (``corpus_project/``)."""
    return _HERE / "corpus_project"


def corpus_project_index_bytes() -> bytes:
    """The recorded ``index.scip`` of ``corpus_project/``."""
    return (_HERE / "corpus_project" / "index.scip").read_bytes()


# ---------------------------------------------------------------------------
# FIFTH RECORDING: ``library_project/`` (2026-12-28), the calls that LEAVE
# the repository: into the language's own library (``lib.*.d.ts`` of
# typescript 5.9.3, which the producer carries), into Node's
# (``@types/node`` 25.9.13) and into two dependencies (``@types/react``
# 19.3.4, ``@testing-library/react`` 16.3.3). ``metadata.project_root`` is
# rewritten to ``file:///library_project``.
#
# NOT the analyzer's own launch, in one respect: the producer was started
# with the PROJECT as its process directory. scip-typescript 0.4.0 parses a
# ``tsconfig.json`` without telling the compiler the file's name, so the
# compiler looks for ``node_modules/@types`` under the process directory;
# started from a scratch directory (as ``run_scip_typescript_index`` starts
# it) it loads no ``@types`` package, and the index holds no reference into
# ``fs``, ``net`` or ``process`` at all. To re-record: install the three
# packages named above into ``library_project/node_modules`` (not
# committed), call ``index_repository(root, <scratch>, log=print,
# index=<index_projects with cwd=root>)``, delete the ``index*.scip`` the
# producer leaves in the project, set the project root, write the bytes.
#
# The index's two Documents are ``src/calls.ts`` (the project's) and
# ``scripts/tool.js`` (no project includes it: hypergumbo's own).
# ---------------------------------------------------------------------------


def library_project_root() -> Path:
    """The fifth committed project (``library_project/``)."""
    return _HERE / "library_project"


def library_project_index_bytes() -> bytes:
    """The recorded ``index.scip`` of ``library_project/``."""
    return (_HERE / "library_project" / "index.scip").read_bytes()


#: What the site table names at the token of each callee, written from the
#: SOURCE: (path, line, the token, module, name). The module is the one code
#: writes (the translation's module docstring, WHAT A TOKEN NAMES OUTSIDE
#: THE REPOSITORY):
#:
#: * lines 8-9, a function of the global scope is its own module (the
#:   ``setTimeout`` of line 9 is also a namespace Node declares, the same
#:   name);
#: * lines 10-17, a member written on a global is named by that global,
#:   through ``?.`` (15) and ``!.`` (16) too; ``window.fetch`` (17) is one
#:   name though the index lists the global ``fetch`` beside the member;
#: * lines 18-22, a member of a value is named by the type that declares
#:   it, the static side by the name code writes (``ArrayConstructor``, 22);
#: * line 24, ``console`` is on line 23: no receiver is read across lines,
#:   and the declaring type is ``Console``;
#: * lines 28-32, Node's modules, ``node:`` taken off; a member of a class
#:   of a module (30); ``process`` is a global (31); a declared constructor
#:   names its class in the class's module (32);
#: * lines 36-37, a dependency by the name it is imported under
#:   (``@types/react`` is ``react``);
#: * line 41, a method that is mentioned and not called is named as any
#:   other token: whether a token is a call is the syntax arm's to say;
#: * lines 45-46, a value and a type of the global scope are their own
#:   module, as a global function is;
#: * line 49, top-level code, where the index has no caller to give.
LIBRARY_PROJECT_NAMES = [
    ("scripts/tool.js", 4, "log", "console", "log"),
    ("scripts/tool.js", 5, "readFileSync", "fs", "readFileSync"),
    ("src/calls.ts", 8, "fetch", "fetch", "fetch"),
    ("src/calls.ts", 9, "setTimeout", "setTimeout", "setTimeout"),
    ("src/calls.ts", 10, "log", "console", "log"),
    ("src/calls.ts", 11, "stringify", "JSON", "stringify"),
    ("src/calls.ts", 12, "assign", "Object", "assign"),
    ("src/calls.ts", 13, "all", "Promise", "all"),
    ("src/calls.ts", 14, "setItem", "localStorage", "setItem"),
    ("src/calls.ts", 15, "removeItem", "localStorage", "removeItem"),
    ("src/calls.ts", 16, "alert", "window", "alert"),
    ("src/calls.ts", 17, "fetch", "window", "fetch"),
    ("src/calls.ts", 18, "push", "Array", "push"),
    ("src/calls.ts", 19, "get", "Map", "get"),
    ("src/calls.ts", 20, "send", "WebSocket", "send"),
    ("src/calls.ts", 21, "toUpperCase", "String", "toUpperCase"),
    ("src/calls.ts", 22, "isArray", "Array", "isArray"),
    ("src/calls.ts", 24, "warn", "Console", "warn"),
    ("src/calls.ts", 28, "readFileSync", "fs", "readFileSync"),
    ("src/calls.ts", 29, "readFile", "fs/promises", "readFile"),
    ("src/calls.ts", 30, "write", "net.Socket", "write"),
    ("src/calls.ts", 31, "exit", "process", "exit"),
    ("src/calls.ts", 32, "Socket", "net", "Socket"),
    ("src/calls.ts", 36, "useRef", "react", "useRef"),
    ("src/calls.ts", 37, "render", "@testing-library/react", "render"),
    ("src/calls.ts", 41, "getTime", "Date", "getTime"),
    ("src/calls.ts", 45, "String", "String", "String"),
    ("src/calls.ts", 46, "Map", "Map", "Map"),
    ("src/calls.ts", 49, "log", "console", "log"),
]

#: The same tokens with no source text to read a receiver from, where the
#: name differs: (path, line, module, name). A member written on a global
#: is then named by its declaring type, and where the index lists a global
#: function beside it (``window.alert``, ``window.fetch``) by that function.
LIBRARY_PROJECT_NAMES_WITHOUT_THE_TEXT = [
    ("scripts/tool.js", 4, "Console", "log"),
    ("src/calls.ts", 10, "Console", "log"),
    ("src/calls.ts", 14, "Storage", "setItem"),
    ("src/calls.ts", 15, "Storage", "removeItem"),
    ("src/calls.ts", 16, "alert", "alert"),
    ("src/calls.ts", 17, "fetch", "fetch"),
    ("src/calls.ts", 31, "NodeJS.Process", "exit"),
    ("src/calls.ts", 49, "Console", "log"),
]

#: The calls of ``src/calls.ts`` the syntax arm leaves without a module and
#: the merge pass completes from the table (ADR-0057 section 15.8): (line of
#: the callee's name, module, name).
LIBRARY_PROJECT_COMPLETED = [
    (11, "JSON", "stringify"),
    (12, "Object", "assign"),
    (13, "Promise", "all"),
    (16, "window", "alert"),
    (18, "Array", "push"),
    (19, "Map", "get"),
    (21, "String", "toUpperCase"),
    (22, "Array", "isArray"),
]

#: Calls the syntax arm names a module for itself, which stay as it wrote
#: them whatever the table names: (line of the callee's name, the syntax
#: arm's module, the table's).
LIBRARY_PROJECT_LEFT_AS_WRITTEN = [
    (24, "console", "Console"),
    (30, "net", "net.Socket"),
]

#: A call the table names and no pass completes: (line, callee, why).
LIBRARY_PROJECT_NOT_COMPLETED = [
    (46, "Map", "the syntax arm states a callee token on its calls edges, not on a construction"),
]
