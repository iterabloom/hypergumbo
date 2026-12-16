# SPDX-License-Identifier: AGPL-3.0-or-later
"""Granted python modules row every I/O-performing name the re-read found
(INV-nipog), and the host's timezone is host information (owner ruling
2026-12-14).

A ``module_completeness`` grant says a call into its module with no row does
no I/O. The ADR-0016 §7 re-read of 19 granted stdlib modules found names in
them that do I/O and had no row, so a call to one was an examined negative:
``inspect.stack()`` passed "never reads the host filesystem". This file pins
each found name to its boundary, and pins the shipped command's behaviour on
a program whose only I/O is one of them: the chain is reported.

The timezone rows follow the owner's ruling that a conversion to or from
local time reads the host's timezone (TZ, else /etc/localtime), so it is
``host_info_read`` like a clock read. Before it, the ``time`` row refused
``localtime``/``ctime``/``strftime`` as pure conversions.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/io_primitives/python.yaml
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

import pytest

from hypergumbo_core.cli import main
from hypergumbo_core.io_boundary import load_catalog, mode_argument_for

PY = load_catalog("python")


def _boundaries(qualified: str) -> set[str]:
    return {p.boundary for p in PY.primitives if f"{p.module}.{p.name}" == qualified}


FOUND = {
    "fs_read": [
        "inspect.findsource", "inspect.getcomments", "inspect.getabsfile",
        "inspect.getframeinfo", "inspect.getouterframes", "inspect.getinnerframes",
        "inspect.stack", "inspect.trace", "tarfile.TarFile.add",
        "tarfile.TarFile.gettarinfo", "argparse.ArgumentParser._read_args_from_files",
    ],
    "fs_write": [
        "os.removedirs", "os.renames", "os.lchmod", "os.chflags", "os.lchflags",
        "os.lockf", "os.sync", "tarfile.TarFile.makefile", "tarfile.TarFile.makelink",
        "tarfile.TarFile.chown", "tarfile.TarFile.utime", "tarfile.TarFile.addfile",
        "pathlib.Path.link_to",
    ],
    "logging": [
        "logging.warn", "logging.fatal", "threading.excepthook", "threading.__excepthook__",
        "builtins.input", "tarfile.TarFile.list", "argparse.ArgumentParser.exit",
        "argparse.ArgumentParser._print_message", "argparse.Action.__call__",
    ],
    "env_read": ["os.getenvb", "os.environb", "argparse.ArgumentParser",
                 "argparse.ArgumentParser.parse_intermixed_args"],
    "command_line_read": ["argparse.ArgumentParser",
                          "argparse.ArgumentParser.parse_known_intermixed_args"],
    "env_write": ["os.setresuid", "os.setgroups", "os.initgroups", "os.sched_setaffinity"],
    "host_info_read": [
        "os.get_terminal_size", "os.getresuid", "os.getloadavg", "resource.getrlimit",
        "resource.getrusage",
        # the timezone ruling
        "time.localtime", "time.mktime", "time.ctime", "time.strftime", "time.tzset",
        "time.tzname", "time.timezone", "datetime.datetime.fromtimestamp",
        "datetime.datetime.astimezone", "datetime.datetime.timestamp",
        "datetime.date.fromtimestamp",
    ],
}


@pytest.mark.parametrize(("boundary", "name"), [(b, n) for b, ns in FOUND.items() for n in ns])
def test_each_found_name_has_its_row(boundary: str, name: str) -> None:
    assert boundary in _boundaries(name), (name, sorted(_boundaries(name)))


def test_gmtime_stays_unrowed() -> None:
    """UTC conversion reads no timezone: the ruling does not reach it."""
    assert _boundaries("time.gmtime") == set()


@pytest.mark.parametrize(("name", "position"), [
    ("taropen", 1), ("gzopen", 1), ("bz2open", 1), ("xzopen", 1), ("FileType", 0),
])
def test_the_new_read_write_pairs_choose_by_their_mode_argument(name: str, position: int) -> None:
    mode = mode_argument_for("python", name)
    assert mode is not None and mode.position == position and mode.keyword == "mode"


def test_input_reads_stdin_and_writes_its_prompt_at_once() -> None:
    assert PY.simultaneous_boundaries_for("builtins.input") == {"ipc_recv", "logging"}


def _chains(tmp_path: Path, source: str, monkeypatch: pytest.MonkeyPatch) -> set[tuple[str, str]]:
    """(boundary, primitive) from the shipped ``io-boundaries`` command."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text(source)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
        main(["io-boundaries", str(repo), "--format", "json"])
    return {(b, c["primitive"]) for b, v in json.loads(buf.getvalue())["boundaries"].items()
            for c in v["chains"]}


@pytest.mark.parametrize(("source", "chain"), [
    ("import inspect\n\ndef where():\n    return inspect.stack()\n",
     ("fs_read", "inspect.stack")),
    ("import os\n\ndef prune(p):\n    os.removedirs(p)\n",
     ("fs_write", "os.removedirs")),
    ("import time\n\ndef stamp(t):\n    return time.localtime(t)\n",
     ("host_info_read", "time.localtime")),
    # A read/write pair the analyzer decides by the mode argument, read from
    # core's table: 'w' at position 0 is a write.
    ("import argparse\n\ndef out():\n    return argparse.FileType('w')\n",
     ("fs_write", "argparse.FileType")),
])
def test_a_program_whose_only_io_is_a_found_name_reports_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str, chain: tuple[str, str],
) -> None:
    assert chain in _chains(tmp_path, source, monkeypatch)
