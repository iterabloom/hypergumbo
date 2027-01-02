# SPDX-License-Identifier: AGPL-3.0-or-later
"""The third python completeness leg: rows for the working set, then grants (WI-dupok).

These tests pin the python catalogue's coverage of the stdlib modules that reach
the uncatalogued-module gate in real code (glob, threading, unittest, struct,
pickle, errno, atexit, queue, string, ctypes, multiprocessing, xml.dom.minidom,
ssl and others). The order is the rule: rows FIRST for every I/O-capable module
(recall that stands on its own), grants after, each dated and citing its probe
verdict (sequence: WI-lutuh, WI-dupok).

THE PROBE (``~/hypergumbo_lab_notebook/dupok_python_09062026/probe_py.py``, the
python twin of the rust-src and node probes): public members one level deep,
``inspect.getsource`` scanned for ``open(`` / ``os.`` / ``sys.std*`` / socket
signals; a C-implemented member is NATIVE and opaque. It never grants. Its
signals are what the rows below answer -- glob walks directories, mimetypes
opens the mime.types files, pprint / traceback / unittest / doctest / optparse
write default streams, cProfile / pstats dump and load paths, codecs.open and
ctypes.CDLL open paths, multiprocessing.Process launches and signals, ssl's
socket surface sends and receives (without rows it would be a false confirm,
INV-buzab) -- and the grants are the modules whose remaining surface is
in-memory.

TWO RULES THE ROWS FOLLOW. A read from a CALLER-OPENED object is the caller's
I/O (tomllib): pickle.load, marshal.load, xml.dom.minidom.parse(fileobj) and
ssl.SSLObject.read (INV-kazuk) get no row. A WRITE into a caller-opened object
is rowed where the value enters it (json.dump): pickle.dump keeps its fs_write
row, but only because a file object is a boundary; SSLObject.write enters a
MemoryBIO, and memory is not.

WITHHELD, so the list can be checked: tkinter (a display is a boundary the
vocabulary does not name), ssl (rowed, but its descriptor plumbing is not read
one by one; its MemoryBIO surface has been read member by member and rows
nothing, INV-kazuk), unittest.mock, multiprocessing's Manager / shared_memory /
connection surface, and select (outside this leg's working set). ``socket`` is
granted separately, with its own date (see ``WITHHELD``'s comment).
"""
from __future__ import annotations

import datetime as _dt
import importlib
import pathlib

import pytest
import yaml

from hypergumbo_core import io_boundary
from hypergumbo_core.io_boundary import classify_call, load_catalog
from hypergumbo_core.verify_claims import compute_boundary_coverage

CATALOGS = {"python": load_catalog("python")}


def _boundary(module: str, name: str) -> str | None:
    dst = f"python:{module}:0-0:{name}:external_symbol"
    primitive = classify_call(CATALOGS, dst, None)
    return primitive.boundary if primitive else None


class TestTheRowsCameFirst:
    """Every SIGNAL member the probe flagged that opens, writes, launches or
    signals is rowed, through the real matcher."""

    @pytest.mark.parametrize("module,name,boundary", [
        ("glob", "glob", "fs_read"), ("glob", "iglob", "fs_read"),
        ("mimetypes", "init", "fs_read"), ("mimetypes", "guess_type", "fs_read"),
        ("mimetypes.MimeTypes", "read", "fs_read"),
        ("filecmp", "cmp", "fs_read"), ("filecmp", "cmpfiles", "fs_read"),
        ("sysconfig", "get_config_h_filename", "fs_read"), ("sysconfig", "get_platform", "env_read"),
        ("cProfile", "run", "fs_write"), ("cProfile.Profile", "dump_stats", "fs_write"),
        ("pstats.Stats", "load_stats", "fs_read"), ("pstats.Stats", "dump_stats", "fs_write"), ("pstats.Stats", "print_stats", "logging"),
        ("xml.dom.minidom", "parse", "fs_read"), ("xml.dom", "getDOMImplementation", "env_read"),
        ("unittest.TestLoader", "discover", "fs_read"), ("unittest", "main", "logging"),
        ("unittest.TextTestRunner", "run", "logging"),
        ("optparse.Values", "read_file", "fs_read"), ("optparse.OptionParser", "print_help", "logging"),
        ("doctest", "testfile", "fs_read"), ("doctest", "testmod", "logging"),
        ("codecs", "open", "fs_read"),
        ("ctypes", "CDLL", "fs_read"), ("ctypes.cdll", "LoadLibrary", "fs_read"), ("ctypes.util", "find_library", "fs_read"),
        ("pprint", "pprint", "logging"), ("pprint.PrettyPrinter", "pprint", "logging"),
        ("traceback", "print_exc", "logging"), ("traceback.TracebackException", "print", "logging"),
        ("multiprocessing.Process", "start", "subprocess"), ("multiprocessing", "Pool", "subprocess"),
        ("multiprocessing.Process", "kill", "ipc_send"),
        ("socket", "create_connection", "net_send"), ("socket", "create_server", "net_listen"),
        ("ssl.SSLSocket", "sendall", "net_send"), ("ssl.SSLSocket", "recv", "net_recv"),
        ("ssl.SSLSocket", "connect", "net_send"),
        ("ssl", "get_server_certificate", "net_recv"),
        ("ssl.SSLContext", "load_cert_chain", "fs_read"),
    ])
    def test_row_classifies(self, module: str, name: str, boundary: str) -> None:
        assert _boundary(module, name) == boundary

    def test_codecs_open_is_dual_like_builtins_open(self) -> None:
        both = {p.boundary for p in CATALOGS["python"].primitives if p.module == "codecs" and p.name == "open"}
        assert both == {"fs_read", "fs_write"}, both

    def test_the_caller_opened_object_rule_holds(self) -> None:
        """Reads from a caller-opened object are the caller's I/O; the write
        into one is rowed where the value enters it (json.dump's precedent)."""
        assert _boundary("pickle", "load") is None
        assert _boundary("pickle", "dump") == "fs_write"
        assert _boundary("marshal", "load") is None
        assert _boundary("xml.dom.minidom", "parseString") is None

    def test_the_rule_reaches_ssl_sslobject_too(self) -> None:
        """INV-kazuk. ``SSLContext.wrap_bio`` is handed two ``MemoryBIO``s the
        CALLER made and feeds, so ``SSLObject`` is a caller-opened object and
        rows nothing -- while its socket-backed twin keeps every row. The
        finding-level proof lives in ``test_sslobject_bio_rows.py``."""
        assert _boundary("ssl.SSLObject", "read") is None
        assert _boundary("ssl.SSLObject", "write") is None
        assert _boundary("ssl.SSLObject", "do_handshake") is None
        assert _boundary("ssl.SSLSocket", "read") == "net_recv"
        assert _boundary("ssl.SSLSocket", "sendall") == "net_send"


GRANTED = [
    "errno", "xml", "xml.etree", "xml.dom", "xml.dom.minidom", "glob", "mimetypes", "mimetypes.MimeTypes",
    "filecmp", "filecmp.dircmp", "sysconfig", "pprint", "pprint.PrettyPrinter", "traceback",
    "traceback.TracebackException", "threading", "cProfile", "cProfile.Profile", "pstats", "pstats.Stats",
    "struct", "binascii", "operator", "marshal", "zlib", "decimal", "enum", "string", "atexit", "queue",
    "pickle", "codecs", "ctypes", "ctypes.util", "optparse", "optparse.OptionParser", "optparse.Values",
    "doctest", "doctest.DocTestRunner", "unittest", "unittest.TestLoader", "unittest.TextTestRunner",
    "multiprocessing.Process", "multiprocessing.Pool",
]
#: ``socket`` is not on this list. Its withholding reason -- "DNS resolvers
#: unruled: net_recv or host_info_read" -- is discharged by the ruling that
#: they are net_recv, and its grant rests on all 35 module-level callables
#: adjudicated against the live module (WI-dozul). It is asserted below with
#: its own date (2026-09-08) rather than folded into GRANTED, because GRANTED
#: is the cohort dated 2026-09-06: a grant that borrowed that date would
#: misdate its own audit.
WITHHELD = [
    ("tkinter", "GUI I/O to a display; out of scope"),
    ("ssl", "rowed but not read one by one; PARTIAL"),
    ("unittest.mock", "patches module state; not read"),
    ("multiprocessing", "Manager / shared_memory / connection not read"),
    ("select", "not in this leg's working set"),
]


class TestTheGrants:
    @pytest.mark.parametrize("module", GRANTED)
    def test_is_enumerated(self, module: str) -> None:
        assert CATALOGS["python"].module_io_is_enumerated(module), module

    @pytest.mark.parametrize("module,why", WITHHELD)
    def test_is_not_enumerated(self, module: str, why: str) -> None:
        assert not CATALOGS["python"].module_io_is_enumerated(module), (module, why)

    def test_socket_graduated_on_its_own_date_and_carries_its_reason(
        self,
    ) -> None:
        """The withheld reason was discharged, not waived (WI-dozul).

        socket was withheld for a specific reason (unruled DNS resolvers),
        which a ruling discharged. Asserting the grant here, with its own date
        and the enumeration it rests on, keeps that discharge checkable.
        """
        import datetime as _d

        path = (pathlib.Path(io_boundary.__file__).parent / "io_primitives"
                / "python.yaml")
        entries = {e["module"]: e
                   for e in yaml.safe_load(path.read_text())["module_completeness"]}
        entry = entries["socket"]
        assert entry["completeness"] == "complete"
        assert _d.date.fromisoformat(str(entry["retrieved"])) == _d.date(2026, 9, 8)
        assert "35 module-level callables" in entry["notes"], (
            "the grant must name the enumeration it rests on -- a grant makes "
            "silence mean 'crosses no boundary', so the audit is the evidence"
        )
        assert CATALOGS["python"].module_io_is_enumerated("socket")

    def test_every_new_entry_is_dated_today_and_carries_its_verdict(self) -> None:
        path = pathlib.Path(io_boundary.__file__).parent / "io_primitives" / "python.yaml"
        raw = yaml.safe_load(path.read_text())
        entries = {e["module"]: e for e in raw.get("module_completeness") or []}
        for module in GRANTED:
            e = entries[module]
            assert e.get("completeness") == "complete", module
            assert _dt.date.fromisoformat(str(e["retrieved"])) == _dt.date(2026, 9, 6), module
            assert e.get("notes"), f"{module}: a grant names the probe verdict it rests on"
        assert len({e["module"] for e in raw["module_completeness"]}) == len(raw["module_completeness"])


def _call_into(module: str, name: str) -> list[dict]:
    return [
        {"src": "python:src/app.py:1-1:file:file", "dst": f"python:{module}:0-0:{name}:external_symbol", "type": "imports"},
        {"src": "python:src/app.py:3-5:run:function", "dst": f"python:{module}:0-0:{name}:external_symbol", "type": "calls"},
    ]


class TestTheGrantsPermitACleanVerdict:
    def test_a_granted_module_is_adjudicable(self) -> None:
        coverage = compute_boundary_coverage(_call_into("struct", "pack"), {"python"}, CATALOGS)
        assert coverage.complete is True, coverage.reason

    def test_a_withheld_module_still_withholds(self) -> None:
        coverage = compute_boundary_coverage(_call_into("tkinter", "Tk"), {"python"}, CATALOGS)
        assert coverage.complete is False and "tkinter" in coverage.reason

    def test_a_third_party_package_still_withholds(self) -> None:
        coverage = compute_boundary_coverage(_call_into("httpx", "get"), {"python"}, CATALOGS)
        assert coverage.complete is False and "httpx" in coverage.reason


@pytest.mark.parametrize("module, members", [
    ("statistics.NormalDist", {"cdf", "from_samples", "inv_cdf", "overlap", "pdf", "quantiles", "samples", "zscore",
                               "mean", "median", "mode", "stdev", "variance"}),
    ("_stat", {"S_IFMT", "S_IMODE", "S_ISDIR", "S_ISLNK", "S_ISREG", "filemode"}),
])
def test_the_slot_a_type_backend_names_is_vouched_itself(module: str, members: set[str]) -> None:
    """Matching is exact: ``statistics`` says nothing of its class, nor ``stat`` of the C module behind it."""
    assert CATALOGS["python"].module_io_is_enumerated(module)
    parent, _, name = module.rpartition(".")
    home = getattr(importlib.import_module(parent), name) if parent else importlib.import_module(name)
    assert members <= set(dir(home))
