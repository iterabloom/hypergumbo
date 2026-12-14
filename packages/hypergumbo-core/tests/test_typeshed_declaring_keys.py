# SPDX-License-Identifier: AGPL-3.0-or-later
"""A python.yaml row reaches scip-python's label for the call (WI-zufis).

scip-python names a call by where its typeshed stub DECLARES the callee, not
by the receiver or the module the program wrote: ``socket.socket().send`` is
``_socket.socket.send``, ``sqlite3.connect`` is ``sqlite3.dbapi2.connect``,
``os.path.exists`` is ``genericpath.exists`` (measured on scip-python 0.6.6).
A row keyed only at the receiver (``socket.socket``) never matches such a
call, and under the scip map it lands on an unrowed slot. The tree-sitter
producer keys by what it can see, so the receiver rows stay; this test holds
that the DECLARING key carries the row too.

The declaring keys come from ``fixtures/typeshed_declarers.tsv``, which
``scripts/typeshed-declarers`` writes from scip-python's bundled typeshed
(CI has no scip-python; ``--check`` there finds a stale table). The test
reads the table, not the stubs.

DEFERRED. A declarer in a generic module (``typing.IO``, ``typing.Mapping``,
the ``io`` classes) is shared by receivers that have nothing to do with I/O
or with each other: ``sys.stdout.write`` arrives as ``typing.IO.write``, and
so does a write to any ``IO``-typed value; ``os.environ.get`` arrives as
``typing.Mapping.get``, and so does every annotated mapping's ``get``. A row
there would classify all of them, so those labels wait for the receiver to
survive into the label (WI-pajoj).

AGREEMENT. Where every receiver row of a declaring name is in the same
sections, the declaring row is in exactly those. Where they differ (the
socketserver servers: TCP ``net_listen``, Unix ``ipc_listen``, one
``BaseServer.serve_forever``), the declaring row takes a non-empty subset by
an existing rule, named in its note (WI-gaziv: a call that may bind either
medium stays ``net_listen``).
"""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import ClassVar

import yaml

import hypergumbo_core

TABLE = Path(__file__).parent / "fixtures" / "typeshed_declarers.tsv"
CATALOGUE = Path(hypergumbo_core.__file__).parent / "io_primitives" / "python.yaml"
NOT_ROWS = frozenset({"ambiguous_names", "stdlib_modules", "stdlib_provenance",
                      "module_completeness"})

# Generic declarers: a row there would classify every call on the type. The
# receiver-identity question is WI-pajoj.
GENERIC_MODULES = frozenset({"typing", "typing_extensions", "io", "_io",
                             "builtins", "abc", "collections.abc", "_collections_abc"})
DEFERRED_KEYS = frozenset({"typing.IO", "typing.Mapping", "typing.MutableMapping",
                           "io.TextIOWrapper", "io.TextIOBase", "io.BufferedIOBase",
                           "io.IOBase"})


def _table() -> list[tuple[str, str, str, str, str]]:
    out = []
    for line in TABLE.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            key, kind, name, dkey, dname = line.split("\t")
            out.append((key, kind, name, dkey, dname))
    return out


def _rows() -> dict[tuple[str, str], dict[str, set[str]]]:
    """``(key, name) -> {section: {"functions" | "methods", ...}}``."""
    data = yaml.safe_load(CATALOGUE.read_text(encoding="utf-8"))
    found: dict[tuple[str, str], dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for section, entries in data.items():
        if section in NOT_ROWS or not isinstance(entries, list):
            continue
        for row in entries:
            if not isinstance(row, dict) or "module" not in row:
                continue
            for kind in ("functions", "methods"):
                for name in row.get(kind) or []:
                    found[(row["module"], name)][section].add(kind)
    return found


def _is_generic(dkey: str) -> bool:
    return any(dkey == m or (dkey.startswith(m + ".") and dkey.count(".") == m.count(".") + 1)
               for m in GENERIC_MODULES)


class TestTheTableMatchesTheCatalogue:
    def test_every_row_name_is_in_the_table(self) -> None:
        rows = _rows()
        table = {(k, n) for k, kind, n, _d, _dn in _table() if kind != "nostub"}
        nostub = {k for k, kind, *_ in _table() if kind == "nostub"}
        missing = sorted(kn for kn in rows if kn not in table and kn[0] not in nostub)
        assert not missing, (
            f"rows not in {TABLE.name}: {missing[:10]} -- rerun scripts/typeshed-declarers"
        )

    def test_the_table_names_no_row_that_is_gone(self) -> None:
        rows = _rows()
        keys = {k for k, _n in rows}
        stale = sorted((k, n) for k, kind, n, *_ in _table()
                       if (kind != "nostub" and (k, n) not in rows) or k not in keys)
        assert not stale, f"{TABLE.name} names rows python.yaml no longer has: {stale[:10]}"


class TestTheDeclaringKeyCarriesTheRow:
    def _moves(self) -> list[tuple[str, str, str, str, str]]:
        return [t for t in _table()
                if t[3] not in ("", "-") and (t[3], t[4]) != (t[0], t[2])]

    def test_only_the_known_generic_declarers_are_deferred(self) -> None:
        generic = {t[3] for t in self._moves() if _is_generic(t[3])}
        assert generic <= DEFERRED_KEYS, (
            f"new generic declarers {sorted(generic - DEFERRED_KEYS)}: a row there "
            "classifies every call on the type; defer it here, with a reason"
        )

    def test_every_declaring_key_has_the_row(self) -> None:
        rows = _rows()
        by_target: dict[tuple[str, str], list[tuple[str, str, str]]] = defaultdict(list)
        for key, kind, name, dkey, dname in self._moves():
            if not _is_generic(dkey):
                by_target[(dkey, dname)].append((key, kind, name))
        problems = []
        for (dkey, dname), receivers in sorted(by_target.items()):
            # Either kind: with a module hint the lookup matches a method
            # call to a functions: row (``datetime.date`` ``today``, a
            # classmethod, is rowed so and matches scip's method call).
            have_sections = set(rows.get((dkey, dname), {}))
            per_receiver = [frozenset(rows[(r, n)]) for r, _k, n in receivers]
            union = frozenset().union(*per_receiver)
            if not have_sections:
                problems.append(f"{dkey} [{dname}] missing (receivers "
                                f"{sorted({r for r, _k, _n in receivers})}, sections {sorted(union)})")
            elif len(set(per_receiver)) == 1 and have_sections != set(union):
                problems.append(f"{dkey}.{dname} in {sorted(have_sections)}, receivers in {sorted(union)}")
            elif not have_sections <= union:
                problems.append(f"{dkey}.{dname} in {sorted(have_sections - union)}, which no receiver row is")
        assert not problems, "\n".join(problems)


class TestScipLabelsClassify:
    """The production lookup, fed the labels scip-python 0.6.6 gave real calls
    (a fixture run, WI-zufis): each classifies, and the generic ones stay
    unrowed."""

    MEASURED: ClassVar[list[tuple[str, str, str, str]]] = [
        ("send", "_socket.socket", "method", "net_send"),        # sock.send(b)
        ("connect", "sqlite3.dbapi2", "function", "db_read"),     # sqlite3.connect(p)
        ("gethostbyname", "_socket", "function", "net_recv"),     # socket.gethostbyname(h)
        ("exists", "genericpath", "function", "fs_read"),          # os.path.exists(p)
        ("warn", "_warnings", "function", "logging"),             # warnings.warn(m)
        ("copy", "os._Environ", "method", "env_read"),            # os.environ.copy()
        ("LoadLibrary", "ctypes.LibraryLoader", "method", "fs_read"),
        ("serve_forever", "socketserver.BaseServer", "method", "net_listen"),
        ("today", "datetime.date", "method", "host_info_read"),   # datetime.datetime.today()
    ]

    def test_each_measured_label_classifies(self) -> None:
        from hypergumbo_core.io_boundary import load_catalog
        cat = load_catalog("python", include_defaults=False)
        got = {(n, m): (h.boundary if (h := cat.lookup_with_module(n, m, call_construct=c)) else None)
               for n, m, c, _b in self.MEASURED}
        assert got == {(n, m): b for n, m, _c, b in self.MEASURED}

    def test_the_generic_labels_stay_unrowed(self) -> None:
        # sys.stdout.write -> typing.IO.write; os.environ.get -> typing.Mapping.get.
        from hypergumbo_core.io_boundary import load_catalog
        cat = load_catalog("python", include_defaults=False)
        assert cat.lookup_with_module("write", "typing.IO", call_construct="method") is None
        assert cat.lookup_with_module("get", "typing.Mapping", call_construct="method") is None


def test_a_popen_close_is_no_crossing() -> None:
    """``os.popen(cmd).close()`` waits for the child and returns its exit
    status, os.waitpid's shape: no crossing (WI-lanos). The ipc_recv row
    listed it against its own note (WI-zufis)."""
    from hypergumbo_core.io_boundary import load_catalog
    cat = load_catalog("python", include_defaults=False)
    assert cat.lookup_with_module("close", "os._wrap_close", call_construct="method") is None
    assert cat.lookup_with_module("read", "os._wrap_close", call_construct="method").boundary == "ipc_recv"
