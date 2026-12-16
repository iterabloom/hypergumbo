# SPDX-License-Identifier: AGPL-3.0-or-later
"""``scripts/show-site-reach``: the code a site's function reaches, from a forward slice.

A small repository and a hand-written slice of one function, so each rule of
the script is seen on a case that can be read whole: what is printed in full,
what is only named and why, and the cross-check that says when the slice lacks
something the source plainly uses.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"

FETCH = '''\
from urllib.request import urlopen

from .tables import HASHES
from .zones import check, write_out

BASE = "https://example.invalid"
LIMIT = 60


def _suffix():
    return "/x"


def _url():
    return BASE + _suffix(), HASHES["a"]


def _deep():
    return 1


def _log(msg):
    _deep()
    print(msg)


def _note(data):
    return len(data)


class Refused(Exception):
    pass


def get(dest):
    _log("start")
    url, want = _url()
    if not check(dest):
        raise Refused(dest)
    data = urlopen(url, timeout=LIMIT).read()
    write_out(dest, data)
    size = _note(data)
'''

ZONES = '''\
def check(dest):
    return bool(dest)


def write_out(dest, data):
    dest.write_text(data)
'''

TABLES = 'HASHES = {\n    "a": "00",\n}\n'

ALLOWLIST = '''\
modules:
  demo.fetch:
    zone: install
    sites:
      - {function: get, family: network, primitive: urllib.request.urlopen, purpose: fetch}
  demo.zones:
    zone: user_out
    sites:
      - {function: write_out, family: fs_write, primitive: "*.write_text", purpose: write}
'''

SRC = "packages/demo/src/demo"
MARKED = 40  # data = urlopen(url, ...).read()


def _load():
    loader = importlib.machinery.SourceFileLoader("show_site_reach", str(SCRIPTS / "show-site-reach"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("show_site_reach", loader))
    loader.exec_module(module)
    return module


reach = _load()


def _node(name: str, kind: str, file: str, first: int, last: int) -> dict:
    path = f"{SRC}/{file}" if file else ""
    return {"id": f"py:{path}:{first}-{last}:{name}:{kind}", "name": name, "kind": kind, "path": path,
            "span": {"start_line": first, "end_line": last} if first else None}


NODES = {n["name"]: n for n in (
    _node("get", "function", "fetch.py", 35, 42), _node("_url", "function", "fetch.py", 14, 15),
    _node("_suffix", "function", "fetch.py", 10, 11), _node("_log", "function", "fetch.py", 22, 24),
    _node("_deep", "function", "fetch.py", 18, 19), _node("_note", "function", "fetch.py", 27, 28),
    _node("Refused", "class", "fetch.py", 31, 32), _node("BASE", "variable", "fetch.py", 6, 6),
    _node("LIMIT", "variable", "fetch.py", 7, 7), _node("HASHES", "variable", "tables.py", 1, 3),
    _node("check", "function", "zones.py", 1, 2), _node("write_out", "function", "zones.py", 5, 6),
    _node("urlopen", "external_symbol", "", 0, 0),
)}
EDGES = [("get", "_log", 36), ("get", "_url", 37), ("get", "check", 38), ("get", "Refused", 39),
         ("get", "urlopen", MARKED), ("get", "LIMIT", MARKED), ("get", "write_out", 41), ("get", "_note", 42),
         ("_url", "BASE", 15), ("_url", "_suffix", 15), ("_url", "HASHES", 15), ("_log", "_deep", 23)]


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / SRC).mkdir(parents=True)
    (root / "docs").mkdir()
    (root / SRC / "__init__.py").write_text("")
    (root / SRC / "fetch.py").write_text(FETCH)
    (root / SRC / "zones.py").write_text(ZONES)
    (root / SRC / "tables.py").write_text(TABLES)
    (root / "docs" / "hypergumbo.io-allowlist.yaml").write_text(ALLOWLIST)
    lines = FETCH.splitlines()
    for name, node in NODES.items():  # the spans written above are the file's own
        if node["path"].endswith("fetch.py") and node["kind"] in ("function", "class"):
            assert lines[node["span"]["start_line"] - 1].startswith((f"def {name}(", f"class {name}(")), name
    assert lines[MARKED - 1].strip().startswith("data = urlopen("), lines[MARKED - 1]
    return root


def _slice(tmp_path: Path, drop: tuple = (), entry: str = "get", moved: dict | None = None) -> Path:
    """A slice of ``entry``; ``moved`` maps a node's name to the lines its span moved down by."""
    edges = [{"src": NODES[s]["id"], "dst": NODES[d]["id"], "line": line} for s, d, line in EDGES
             if s not in drop and d not in drop]
    nodes = [n if name not in (moved or {}) else {**n, "span": {k: v + moved[name] for k, v in n["span"].items()}}
             for name, n in NODES.items() if name not in drop]
    feature = {"entry_nodes": [NODES[entry]["id"]], "query": {"hops": 2}, "nodes": nodes, "edges": edges}
    path = tmp_path / "get.slice.json"
    path.write_text(json.dumps({"view": "slice", "feature": feature}))
    return path


def _report(repo: Path, tmp_path: Path, ref: str = f"fetch:{MARKED}", **kw) -> str:
    shared = kw.pop("shared", {})
    return "\n".join(reach.report(repo, ref, _slice(tmp_path, **kw), shared))


def _section(text: str, title: str) -> str:
    """The lines under the heading that starts with `title`, to the next blank line."""
    tail = text.split("\n" + title, 1)[1]
    return tail.split("\n\n", 1)[0]


def test_what_feeds_or_guards_the_marked_line_is_printed_in_full(repo: Path, tmp_path: Path) -> None:
    text = _report(repo, tmp_path)
    full = text.split("in full:", 1)[1].split("\nconstants the function reads", 1)[0]
    assert "hop 1  _url  demo.fetch:" in full and 'return BASE + _suffix(), HASHES["a"]' in full
    assert "hop 1  check  demo.zones:1-2" in full, "the test of an `if` that raises guards the line"
    assert "hop 2  _suffix" in full and 'return "/x"' in full
    assert "hop 2  BASE  demo.fetch:6-6" in full and 'BASE = "https://example.invalid"' in full
    assert "hop 2  HASHES  demo.tables:1-3" in full and '"a": "00",' in full, "a constant prints whole"
    assert "a function printed at hop 2 is not followed" in text


def test_a_callee_that_neither_feeds_nor_guards_is_one_line_and_not_followed(repo: Path, tmp_path: Path) -> None:
    text = _report(repo, tmp_path)
    listed = _section(text, "called in this function, neither feeding nor guarding")
    assert "_log  demo.fetch:" in listed and "called at line 36" in listed
    assert "_note  demo.fetch:" in listed and "called at line 42" in listed, "it only consumes the result"
    assert "_deep" not in text, "what an unfollowed function calls is not reached"
    assert "print(msg)" not in text


def test_a_function_with_rows_of_its_own_is_named_with_them(repo: Path, tmp_path: Path) -> None:
    text = _report(repo, tmp_path)
    own = _section(text, "has allowlist rows of its own")
    assert "write_out  demo.zones:5-6  fs_write *.write_text x1" in own
    assert "dest.write_text(data)" not in text


def test_the_rest_is_named_in_the_list_that_says_why(repo: Path, tmp_path: Path) -> None:
    text = _report(repo, tmp_path)
    assert "LIMIT" in _section(text, "constants the function reads from its own module")
    assert "LIMIT = 60" not in text, "show-site prints the function's own constants"
    assert "Refused  demo.fetch:" in _section(text, "class (")
    assert _section(text, "outside the repository").strip() == "(names only):\n  urlopen"


def test_with_no_marked_line_everything_reached_is_printed(repo: Path, tmp_path: Path) -> None:
    text = _report(repo, tmp_path, ref="fetch:get")
    assert "in full: what the function reaches" in text
    assert "hop 1  _log" in text and "hop 2  _deep" in text and "hop 1  _note" in text
    assert "neither feeding nor guarding" not in text


def test_a_shared_helper_is_named_here_and_printed_once_elsewhere(repo: Path, tmp_path: Path) -> None:
    check = NODES["check"]
    key = (check["path"], check["span"]["start_line"], check["span"]["end_line"])
    text = _report(repo, tmp_path, shared={key: "check"})
    assert "check  demo.zones:1-2" in _section(text, "shared helper")
    assert "return bool(dest)" not in text
    printed = "\n".join(reach.print_shared(repo, {key: "check"}))
    assert "check  demo.zones:1-2" in printed and "return bool(dest)" in printed


def test_the_shared_listing_counts_the_slices_that_reach_a_helper(repo: Path, tmp_path: Path) -> None:
    for name in ("a", "b"):
        (tmp_path / f"{name}.slice.json").write_text(_slice(tmp_path).read_text())
    rows = reach.shared_from(tmp_path, 3)
    assert any(r.split("\t")[3:] == ["check", "3"] for r in rows), rows  # get.slice.json and its two copies
    assert not any("\tget\t" in r for r in rows), "an entry is not a helper"
    assert reach.shared_from(tmp_path, 4) == []
    listing = tmp_path / "shared.tsv"
    listing.write_text("\n".join(rows) + "\n")
    assert ("packages/demo/src/demo/zones.py", 1, 2) in reach.read_shared(listing)


def test_the_cross_check_passes_when_the_slice_has_what_the_source_uses(repo: Path, tmp_path: Path) -> None:
    text = _report(repo, tmp_path)
    assert "ok: all " in text.split("cross-check against the plain reading", 1)[1]


@pytest.mark.parametrize(("dropped", "where"), [("_url", "fetch.py"), ("check", "zones.py"), ("LIMIT", "fetch.py")])
def test_the_cross_check_names_what_the_slice_lacks(repo: Path, tmp_path: Path, dropped: str, where: str) -> None:
    """A same-file def, a name imported from another file, a constant: each is
    plainly used by the function, so a slice without it is a map that missed it."""
    text = _report(repo, tmp_path, drop=(dropped,))
    check = text.split("cross-check against the plain reading", 1)[1]
    assert f"NOT IN THE SLICE: {dropped}  ({SRC}/{where}:" in check and "ok: all" not in check


def test_a_slice_of_another_function_or_without_nodes_is_refused(repo: Path, tmp_path: Path, capsys) -> None:
    other = _slice(tmp_path, entry="_url")
    assert reach.main([f"fetch:{MARKED}", "--slice", str(other), "--root", str(repo)]) == 2
    assert "is not a slice of get" in capsys.readouterr().err
    bare = tmp_path / "bare.json"
    bare.write_text(json.dumps({"feature": {"node_ids": [], "edge_ids": []}}))
    assert reach.main([f"fetch:{MARKED}", "--slice", str(bare), "--root", str(repo)]) == 2
    assert "carries no nodes" in capsys.readouterr().err
    assert reach.main([]) == 2
    assert reach.main(["fetch", "--slice", str(other), "--root", str(repo)]) == 2


def test_main_prints_the_report(repo: Path, tmp_path: Path, capsys) -> None:
    assert reach.main([f"fetch:{MARKED}", "--slice", str(_slice(tmp_path)), "--root", str(repo)]) == 0
    assert capsys.readouterr().out.startswith("reached from get (get.slice.json; 13 nodes in the slice)")


def test_whole_puts_the_site_report_first(repo: Path, tmp_path: Path, capsys) -> None:
    assert reach.main([f"fetch:{MARKED}", "--slice", str(_slice(tmp_path)), "--root", str(repo), "--whole"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"fetch:{MARKED}  {SRC}/fetch.py")
    assert out.index("allowlist says") < out.index("called or referenced from") < out.index("reached from get (")


def test_a_slice_of_another_tree_is_refused_not_printed(repo: Path, tmp_path: Path, capsys) -> None:
    """The bodies are read from the files as they are now, at the lines the slice
    gives. Lines that no longer hold the def would print some other code under
    its name."""
    path = _slice(tmp_path)
    (repo / SRC / "fetch.py").write_text(FETCH.replace("def _url():", "def _address():").replace("_url()", "_address()"))
    assert reach.main([f"fetch:{MARKED}", "--slice", str(path), "--root", str(repo)]) == 2
    assert "has no def _url at lines 14-15: the slice is of another tree" in capsys.readouterr().err


def test_a_decorated_def_prints_from_its_first_decorator(repo: Path, tmp_path: Path) -> None:
    (repo / SRC / "zones.py").write_text("import functools\n\n\n@functools.cache\n" + ZONES)
    text = _report(repo, tmp_path, moved={"check": 4, "write_out": 4})
    printed = [line.split(None, 1)[1] for line in text.splitlines() if line.strip()[:1].isdigit()]
    assert printed[printed.index("def check(dest):") - 1] == "@functools.cache"


class TestWhatDecidesTheMarkedLine:
    """``data_path_lines`` on functions small enough to check by eye."""

    @staticmethod
    def _lines(source: str, *marked: int) -> set:
        import ast
        return reach.data_path_lines(ast.parse(source).body[0], list(marked))

    def test_a_statement_feeds_through_the_names_it_assigns(self) -> None:
        source = "def f(p):\n    a = one()\n    b = two(a)\n    c = three()\n    send(b)\n    done(c)\n"
        assert self._lines(source, 5) == {2, 3, 5}

    def test_what_only_uses_the_result_is_not_on_the_path(self) -> None:
        source = "def f():\n    r = fetch()\n    keep(r)\n"
        assert self._lines(source, 2) == {2}

    def test_guards_are_on_the_path_and_their_bodies_are_not(self) -> None:
        source = ("def f(p):\n    ok = allowed(p)\n    if not ok:\n        complain(0)\n        return\n"
                  "    with lock(p):\n        send(p)\n")
        assert self._lines(source, 7) == {2, 3, 6, 7}

    def test_a_call_on_a_name_assigns_it_and_attributes_match_as_written(self) -> None:
        source = ("def f(self):\n    parts = []\n    parts.append(one())\n    self.x = two()\n    other = three()\n"
                  "    send(parts, self.x.y)\n")
        assert self._lines(source, 6) == {2, 3, 4, 6}

    def test_a_call_for_its_effect_may_change_what_it_is_passed(self) -> None:
        source = "def f(o):\n    cmd = []\n    add_flags(cmd, extra=o.x)\n    note(other)\n    n = fill(cmd)\n    run(cmd, o.x)\n"
        assert self._lines(source, 6) == {2, 3, 6}, "line 5 keeps its result: the rule's blind spot, said in the docstring"

    def test_no_marked_line_is_no_answer(self) -> None:
        assert self._lines("def f():\n    send()\n") is None
