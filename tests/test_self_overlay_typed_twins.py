# SPDX-License-Identifier: AGPL-3.0-or-later
"""A type-keyed entry of hypergumbo's own overlay reaches scip-python's label.

``docs/io-primitives-overlays/hypergumbo-self.yaml`` declares the library
classes hypergumbo's own code calls, and ``scripts/check-self-claims`` judges
the security claims with it on two maps. scip-python names a call by the class
whose typeshed stub DECLARES the method (``socket.socket().bind`` is
``_socket.socket.bind``), so an entry keyed only at the receiver's class is
seen by the default map and missed by the typed one. Two shapes of entry, two
failure directions:

- a ``module_completeness`` entry with no entry at the declaring class leaves
  that class's slot unclassified on the typed map, and every self-claim is
  withheld there (loud, and only the typed map shows it);
- an I/O row with no row at the declaring class is the quiet one: the typed
  map does not count the call as I/O, and nothing says so.

``test_typeshed_declaring_keys.py`` holds the same rule for the shipped
``python.yaml`` rows. This file holds it for the overlay, whose entries are
read ON TOP of the shipped catalogue: a twin may live in either file, so
both rules are put to the catalogue ``verify-claims`` builds from the two
(``io_boundary.load_catalog``), the lookup production uses.

The declaring classes come from ``fixtures/typeshed_declarers_self_overlay.tsv``,
which ``scripts/typeshed-declarers`` writes from scip-python's bundled typeshed
(CI has no scip-python; ``--check`` there finds a stale table). A line whose
name column is ``*`` says the declaring class declares public methods of a
type the overlay grants completeness to.

NOT HELD HERE. A call whose typed label is a class NO overlay entry is keyed
near (``server_close`` on an ``http.server.ThreadingHTTPServer`` arrives as
``socketserver.ThreadingMixIn.server_close``, and the overlay has no entry for
the server class at all): only a typed map of the tree shows that. Keys with
no bundled stub (the third-party ones, ``nostub`` in the table) are not
checked either.

A ROOT TEST, so that a pull request changing only the overlay runs it: the
test selector unions the root tests that read ``docs/`` when ``docs/`` changes,
and the ``covers`` line below adds the script and the shipped catalogue.
"""
# covers: scripts/typeshed-declarers, docs/io-primitives-overlays/hypergumbo-self.yaml, packages/hypergumbo-core/src/hypergumbo_core/io_primitives/python.yaml
from __future__ import annotations

import copy
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

from hypergumbo_core.interface_declarers import is_interface_declarer
from hypergumbo_core.io_boundary import IoBoundaryCatalog, load_catalog

TABLE = Path(__file__).parent / "fixtures" / "typeshed_declarers_self_overlay.tsv"
OVERLAY = (Path(__file__).resolve().parents[1] / "docs" / "io-primitives-overlays"
           / "hypergumbo-self.yaml")
NOT_ROWS = frozenset({"ambiguous_names", "stdlib_modules", "stdlib_provenance",
                      "module_completeness"})

Line = tuple[str, str, str, str, str]


def _table() -> list[Line]:
    out = []
    for line in TABLE.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            key, kind, name, dkey, dname = line.split("\t")
            out.append((key, kind, name, dkey, dname))
    return out


def _load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _rows(data: dict[str, Any]) -> dict[tuple[str, str], set[str]]:
    """``(key, name) -> {section, ...}`` over the I/O rows of one file."""
    found: dict[tuple[str, str], set[str]] = defaultdict(set)
    for section, entries in data.items():
        if section in NOT_ROWS or not isinstance(entries, list):
            continue
        for row in entries:
            if isinstance(row, dict) and "module" in row:
                for kind in ("functions", "methods"):
                    for name in row.get(kind) or []:
                        found[(row["module"], name)].add(section)
    return found


def _complete(data: dict[str, Any]) -> set[str]:
    return {e["module"] for e in data.get("module_completeness") or []
            if isinstance(e, dict) and "module" in e}


def _is_interface(dkey: str) -> bool:
    return is_interface_declarer(dkey.rpartition(".")[0], dkey)


def _row_moves(table: list[Line]) -> list[Line]:
    """The rows scip-python labels at another class than the one they are keyed at."""
    return [t for t in table
            if t[2] != "*" and t[3] not in ("", "-") and (t[3], t[4]) != (t[0], t[2])]


def _catalogue(overlay: Path) -> IoBoundaryCatalog:
    """The shipped Python catalogue with ``overlay`` on top: what
    ``verify-claims`` judges hypergumbo's own claims with. The questions below
    are put to it, the production lookup, and not to a second reading of the
    two files."""
    return load_catalog("python", [overlay], include_defaults=False)


def row_problems(table: list[Line], overlay: Path) -> list[str]:
    """Overlay rows that the typed label of the same call does not reach, or
    reaches under a boundary the row does not state."""
    mine, cat = _rows(_load(overlay)), _catalogue(overlay)
    problems = []
    for key, kind, name, dkey, dname in _row_moves(table):
        if _is_interface(dkey) or (key, name) not in mine:
            continue
        want = mine[(key, name)]
        hit = cat.lookup_with_module(
            dname, dkey, call_construct="function" if kind == "module" else "method")
        if hit is None:
            problems.append(f"{dkey} [{dname}] has no row (the row at {key} is in "
                            f"{sorted(want)})")
        elif hit.boundary not in want:
            problems.append(f"{dkey} [{dname}] is {hit.boundary}; the row at {key} is in "
                            f"{sorted(want)}")
    return problems


def completeness_problems(table: list[Line], overlay: Path) -> list[str]:
    """Overlay completeness entries whose declaring classes are not vouched
    for: by an entry of their own, or by a grant on the module that defines
    them which says its types were read (``module_io_is_enumerated``, given
    the owner the typed producer stamps)."""
    granted, cat = _complete(_load(overlay)), _catalogue(overlay)
    return [f"{dkey} is not vouched for (it declares public methods of {key}, which "
            f"has a module_completeness entry)"
            for key, _kind, name, dkey, _dname in table
            if name == "*" and key in granted and not _is_interface(dkey)
            and not cat.module_io_is_enumerated(dkey, type_owner=dkey.rpartition(".")[0])]


class TestTheTableMatchesTheOverlay:
    def test_every_row_name_is_in_the_table(self) -> None:
        table = {(k, n) for k, kind, n, _d, _dn in _table() if kind != "nostub"}
        nostub = {k for k, kind, *_ in _table() if kind == "nostub"}
        missing = sorted(kn for kn in _rows(_load(OVERLAY))
                         if kn not in table and kn[0] not in nostub)
        assert not missing, (
            f"rows not in {TABLE.name}: {missing[:10]} -- rerun scripts/typeshed-declarers")

    def test_the_table_names_nothing_that_is_gone(self) -> None:
        overlay = _load(OVERLAY)
        rows, granted = _rows(overlay), _complete(overlay)
        keys = {k for k, _n in rows} | granted
        stale = sorted(
            (k, n) for k, kind, n, *_ in _table()
            if k not in keys
            or (n == "*" and k not in granted)
            or (n != "*" and kind != "nostub" and (k, n) not in rows))
        assert not stale, f"{TABLE.name} names entries the overlay no longer has: {stale[:10]}"

    def test_the_table_reaches_the_case_it_was_built_for(self) -> None:
        """The check below is empty of meaning on a table with no moves in it."""
        table = _table()
        assert ("socket.socket", "type", "bind", "_socket.socket", "bind") in table
        assert ("socket.socket", "type", "*", "_socket.socket", "*") in table


class TestTheDeclaringClassCarriesTheEntry:
    def test_no_interface_is_exempted_on_this_overlay(self) -> None:
        """An interface declarer is skipped, as for python.yaml. None is today,
        so a first one is seen here and named."""
        table = _table()
        moved = {t[3] for t in _row_moves(table)} | {t[3] for t in table if t[2] == "*"}
        assert {d for d in moved if _is_interface(d)} == set()

    def test_every_row_has_its_row_at_the_declaring_class(self) -> None:
        problems = row_problems(_table(), OVERLAY)
        assert not problems, "\n".join(problems)

    def test_every_completeness_entry_is_vouched_for_at_each_declaring_class(self) -> None:
        problems = completeness_problems(_table(), OVERLAY)
        assert not problems, "\n".join(problems)

    def test_a_twin_in_the_shipped_catalogue_counts(self) -> None:
        """recvmsg_into is rowed at _socket.socket by python.yaml, not here."""
        rows = _rows(_load(OVERLAY))
        assert ("socket.socket", "recvmsg_into") in rows
        assert ("_socket.socket", "recvmsg_into") not in rows
        hit = _catalogue(OVERLAY).lookup_with_module(
            "recvmsg_into", "_socket.socket", call_construct="method")
        assert hit is not None and hit.boundary == "net_recv"


class TestTheCheckCanFail:
    """Each rule, on the live overlay with one entry taken out or moved."""

    def _edited(self, tmp_path: Path, section: str, module: str,
                move_to: str | None = None) -> Path:
        overlay = copy.deepcopy(_load(OVERLAY))
        taken = [e for e in overlay[section] if e.get("module") == module]
        assert taken, f"no {module} entry in {section} to remove"
        overlay[section] = [e for e in overlay[section] if e.get("module") != module]
        if move_to is not None:
            overlay[move_to].extend(taken)
        out = tmp_path / "hypergumbo-self.yaml"
        out.write_text(yaml.safe_dump(overlay, sort_keys=False), encoding="utf-8")
        return out

    def test_the_unedited_copy_is_clean(self, tmp_path: Path) -> None:
        """A round trip through the YAML writer changes no answer: what the
        three tests below report is the edit, not the rewriting."""
        out = tmp_path / "hypergumbo-self.yaml"
        out.write_text(yaml.safe_dump(_load(OVERLAY), sort_keys=False), encoding="utf-8")
        assert not row_problems(_table(), out)
        assert not completeness_problems(_table(), out)

    def test_a_missing_completeness_twin_is_reported(self, tmp_path: Path) -> None:
        out = self._edited(tmp_path, "module_completeness", "_socket.socket")
        assert completeness_problems(_table(), out) == [
            "_socket.socket is not vouched for (it declares public methods of "
            "socket.socket, which has a module_completeness entry)"]

    def test_a_missing_row_twin_is_reported(self, tmp_path: Path) -> None:
        out = self._edited(tmp_path, "net_listen", "_socket.socket")
        assert row_problems(_table(), out) == [
            "_socket.socket [bind] has no row (the row at socket.socket is in ['net_listen'])",
            "_socket.socket [listen] has no row (the row at socket.socket is in ['net_listen'])",
        ]

    def test_a_twin_under_another_boundary_is_reported(self, tmp_path: Path) -> None:
        out = self._edited(tmp_path, "net_listen", "_socket.socket", move_to="net_send")
        assert row_problems(_table(), out) == [
            "_socket.socket [bind] is net_send; the row at socket.socket is in ['net_listen']",
            "_socket.socket [listen] is net_send; the row at socket.socket is in ['net_listen']",
        ]
