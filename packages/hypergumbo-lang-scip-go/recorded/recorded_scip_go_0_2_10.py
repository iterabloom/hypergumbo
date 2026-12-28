# SPDX-License-Identifier: AGPL-3.0-or-later
"""Recorded producer-shaped output of scip-go 0.2.10 (ADR-0057 §12).

scip-go needs the Go toolchain and is not installed in CI, so every
cross-backend test for the Go arms consumes RECORDED output of the real
producer, never anything derived from the syntax arm's own records (a
control that cannot fail is not a control). This module is the one place
that recording is exposed; it lives under the scip-go package's
``recorded/`` directory (owned by the producer's package, not shipped in its
wheel) and is on pytest's ``pythonpath`` so core, mainstream and scip-go
tests import it by its bare name.

TWO RECORDINGS OF ONE TREE: ``sample_module/`` holds two Go modules.

* The root module ``example.com/sample`` (``store/store.go``,
  ``store/store_test.go``, ``cmd/app/main.go``): a struct with methods, an
  interface it satisfies, a constant and a package variable, a test, a
  struct that embeds another package's type, and calls of every shape the
  translation tells apart: a function of this module in another package, a
  method through an in-repository interface (``k.Put``), a promoted method
  (``first.Put``), functions of the standard library (``strings.ToUpper``),
  methods of its structs (``report.String``, ``f.Close``, ``s.mu.Lock``), a
  method of one of its interfaces (``s.out.Write``, an ``io.Writer``) and a
  method of the built-in ``error`` (``err.Error``).
* The nested module ``example.com/sample/tools`` (``tools/seed.go``), which
  requires the root module and replaces it with ``../``: its calls into the
  root module are references from one module of the tree to another.

Each index (``sample_module/index.scip`` for the root module,
``sample_tools/index.scip`` for the nested one, kept beside the tree so that
no index sits inside the module it describes) is what ``scip-go index --module-root <module>
--module-version 0 --output index.scip ./...`` (0.2.10, Go 1.27.5) wrote for
its module on 2026-12-27, run from another directory with ``GOPROXY=off
GOSUMDB=off GOWORK=off CGO_ENABLED=0 GOFLAGS=-buildvcs=false
GOTOOLCHAIN=local``, settings the backend gives every run. The indexes
are committed RAW (protobuf, 15 KB and 2 KB); the one edit is
``metadata.project_root``, rewritten from the recording machine's absolute
path to ``file:///sample_module`` and ``file:///sample_module/tools``.
Re-record (2 s) rather than edit.

What the recording pins about the producer, read off the bytes:

* ``Document.language`` is ``go`` and ``position_encoding`` is UTF-8 bytes
  on every document, and every path is relative to its own module's root
  (``seed.go`` in the tools index, not ``tools/seed.go``).
* Every global symbol carries a declared ``SymbolInformation.kind``. The
  methods an interface lists are ``MethodSpecification`` (67), written with
  a term suffix (``Keeper#Put.``), where a struct's method is ``Method``
  (26) with a method suffix (``Store#Put().``).
* Every global Definition occurrence's ``range`` is the identifier TOKEN and
  its extent is in ``enclosing_range`` (typed fields only: the ``range``
  array is empty until core's reader fills it).
* One symbol of kind ``Package`` per package, defined at the ``package``
  clause of one of its files.
* An outside callee names its DECLARING type: ``t.Fatalf`` is
  ``testing/common#Fatalf().``, the unexported type ``testing.T`` embeds.
  A method of an outside interface is written like a field
  (``io/Writer#Write.``). ``err.Error()`` has no occurrence at all.
* ``external_symbols`` is empty: the index declares no kind for anything the
  module does not define.
* A reference from the tools module to the root module carries the version
  ``0`` (the module is replaced by a directory), the same string the root
  module's own run was told to write.
"""
from __future__ import annotations

from pathlib import Path

_HERE = Path(__file__).resolve().parent

PRODUCER_VERSION = "0.2.10"

#: The module paths of the two modules, as their ``go.mod`` files state them.
SAMPLE_MODULE_PATHS = frozenset({"example.com/sample", "example.com/sample/tools"})


def sample_module_root() -> Path:
    """The committed tree the indexes were recorded on."""
    return _HERE / "sample_module"


def sample_module_index_bytes() -> bytes:
    """The recorded index of the root module, exactly as scip-go wrote it."""
    return (_HERE / "sample_module" / "index.scip").read_bytes()


def sample_tools_index_bytes() -> bytes:
    """The recorded index of the nested ``tools`` module."""
    return (_HERE / "sample_tools" / "index.scip").read_bytes()


#: What the two indexes hold, counted from the bytes.
SAMPLE_MODULE_COUNTS = {
    "documents": 3,
    "tools_documents": 1,
    "global_symbols": 21,
    "tools_global_symbols": 3,
    "package_symbols": 2,
    "tools_package_symbols": 1,
    "method_specifications": 2,
}

# What the two Go arms do with the recording (ADR-0057 §3/§5/§13/§14), as the
# fixture tests pin them and `hypergumbo backend-agreement` reports them. The
# translation keeps 21 of the 24 global symbols of the two indexes: the three
# package symbols are dropped. Every one of the syntax arm's 18 records that
# are not files pairs; the SCIP-only leftovers are the embedded field of
# ``named`` (``*store.Store``), the package variable ``Count`` and the constant
# ``DefaultName``, none of which the syntax arm emits a Symbol for.
SAMPLE_MODULE_PAIRING = {
    "scip_symbols": 21,
    "paired": 18,
    "ambiguous": 0,
    "unpaired": {"constant": 1, "field": 1, "variable": 1},
}
# Per attribute over the 18 paired records: (agree, disagree, go only, scip_go only).
# `name`: nine methods and fields are `Store.Put` here and `Put` there.
# `span`: token against item, by construction. `stable_id`: the arms hash
# different things. Everything else only the syntax arm computes.
SAMPLE_MODULE_ATTRIBUTE_AGREEMENT = {
    "docstring": (0, 0, 5, 0),
    "is_exported": (0, 0, 18, 0),
    "kind": (18, 0, 0, 0),
    "modifiers": (0, 0, 18, 0),
    "name": (9, 9, 0, 0),
    "qualified_name": (0, 0, 18, 0),
    "signature": (0, 0, 13, 0),
    "span": (0, 18, 0, 0),
    "stable_id": (0, 18, 0, 0),
}
# Per (edge type, resolved) after the fold: (both, go only, scip_go only).
# Unresolved `calls`, BOTH 15: every call into the standard library, where
# the two arms name one module and one callee. Go-only 9: the seven calls on
# a receiver the syntax arm could not type and its two `store.New(...)`, which
# it names by import path and a linker binds later; the SCIP arm resolves
# eight of the nine in the tree (resolved `calls`, scip_go-only 8) and those
# stubs are superseded. The ninth is `err.Error()`.
SAMPLE_MODULE_EDGE_OVERLAP = {
    ("calls", True): (3, 0, 8),
    ("calls", False): (15, 9, 0),
    ("implements", True): (0, 0, 4),
    ("module_attr_ref", False): (0, 5, 0),
    ("references", True): (0, 0, 20),
}
# The syntax arm's module-less stubs (`go:external:0-0:<name>:unresolved`), as
# (callee, line). The SCIP arm resolves six in the tree, so each is superseded
# (§14). `Error` is a method of the built-in `error`, which has no symbol in a
# scip-go index: it is the one stub left open. Seven in, one out.
SAMPLE_MODULE_MODULE_LESS_STUBS = [
    ("Error", 33), ("Get", 12), ("Put", 11), ("Put", 16), ("Put", 23), ("Put", 29), ("log", 40),
]
#: Stubs the SCIP arm's resolved edges supersede: the six above and the two
#: `store.New(...)` the syntax arm names by import path.
SAMPLE_MODULE_SUPERSEDED = 8
#: §13: the 18 folds on identical ids pair two distinct pathways.
SAMPLE_MODULE_CORROBORATED = 18
#: §15: `t.Fatalf` and `t.Fatal`, where the syntax arm's edge is completed by
#: the module the SCIP arm states (`testing.common`, the type that declares them).
SAMPLE_MODULE_EXTERNAL_FOLDS = 2
SAMPLE_MODULE_ABSORBED = [("Fatal", "testing.common"), ("Fatalf", "testing.common")]
