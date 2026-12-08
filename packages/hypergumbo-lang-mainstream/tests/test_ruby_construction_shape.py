# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/ruby.py
"""What a Ruby ``X.new`` of a class the run declares draws (the construction
ruling of 2026-12-08, WI-gaduf).

Every such site has ONE ``instantiates`` edge, to the class ``X``. The
initializer it runs is a ``calls`` edge from the same caller at the same line,
marked ``call_construct="constructor"``:

* ``X#initialize`` declared in one file: the analyzer draws it;
* not declared on ``X`` but ``X`` records an ancestor (a superclass or a
  mixin, ``base_classes`` / ``included_modules``) that could declare it: an
  unresolved ``initialize`` stub qualified by ``X``'s path, which the
  inherited-calls pass answers through the ancestor chain;
* no ancestor recorded: nothing but the type edge (``Object#initialize``
  runs, which no declaration of the repository is).

No ``instantiates`` edge lands on an initializer. A library receiver
(``Pathname.new``) keeps its external stand-in: it already names the type,
and the io-boundary rows are keyed on it.

The analyzer's own edges are read first; the pass's answer is read through
``_run_inherited_calls_pipeline`` (inheritance, then inherited calls).
"""
from __future__ import annotations

import json
from pathlib import Path

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.construction import construction_calls
from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.ruby import analyze_ruby

from test_ruby import _run_inherited_calls_pipeline

_SHAPES = """\
class Base
  def initialize(a)
    @a = a
  end
end

class Child < Base
  def go; end
end

class Own
  def initialize(x)
    @x = x
  end
end

class Plain
  def hello; end
end

module Greet
  def initialize
  end
end

class Mixed
  include Greet
end

class Lib < ActiveRecord::Base
end

def driver
  Own.new(1)
  Child.new(2)
  Plain.new
  Mixed.new
  Lib.new
  Pathname.new("x")
end
"""

# Lines of the ``driver`` body above.
_OWN, _CHILD, _PLAIN, _MIXED, _LIB, _PATHNAME = 34, 35, 36, 37, 38, 39


def _analyzed(root: Path, files: dict[str, str]):
    for rel, text in files.items():
        (root / rel).write_text(text)
    result = analyze_ruby(root)
    names = {s.id: s.name for s in result.symbols}
    return result, names


def _at(edges: list[Edge], names: dict[str, str], line: int) -> list[tuple]:
    """``(type, dst name or id, resolved, call_construct)`` of the call-family
    edges written on ``line``, sorted."""
    return sorted(
        (e.edge_type, names.get(e.dst, e.dst), e.is_resolved,
         (e.meta or {}).get("call_construct"))
        for e in edges
        if e.line == line and e.edge_type in ("calls", "instantiates")
    )


def test_a_declared_initialize_is_a_marked_calls_beside_the_type_edge(tmp_path: Path) -> None:
    result, names = _analyzed(tmp_path, {"shapes.rb": _SHAPES})
    assert _at(result.edges, names, _OWN) == [
        ("calls", "Own#initialize", True, "constructor"),
        ("instantiates", "Own", True, "constructor"),
    ]
    by_type = {e.edge_type: e for e in result.edges if e.line == _OWN}
    assert by_type["instantiates"].src == by_type["calls"].src
    assert by_type["instantiates"].evidence_type == "ast_new"
    assert by_type["calls"].resolved_by == "qualified"


def test_an_inherited_initialize_is_the_pass_s_answer_beside_the_type_edge(
    tmp_path: Path,
) -> None:
    result, names = _analyzed(tmp_path, {"shapes.rb": _SHAPES})
    # The analyzer: the type edge, and the stub the pass answers.
    assert _at(result.edges, names, _CHILD) == [
        ("calls", "ruby:Child:0-0:initialize:unresolved", False, "constructor"),
        ("instantiates", "Child", True, "constructor"),
    ]
    # After the pass: the chain's initializer, and still one type edge.
    after = _run_inherited_calls_pipeline(result)
    resolved = [t for t in _at(after, names, _CHILD) if t[2]]
    assert resolved == [
        ("calls", "Base#initialize", True, "constructor"),
        ("instantiates", "Child", True, "constructor"),
    ]
    # A mixin is an ancestor too.
    assert [t for t in _at(after, names, _MIXED) if t[2]] == [
        ("calls", "Greet.initialize", True, "constructor"),
        ("instantiates", "Mixed", True, "constructor"),
    ]


def test_no_ancestor_draws_the_type_edge_alone(tmp_path: Path) -> None:
    result, names = _analyzed(tmp_path, {"shapes.rb": _SHAPES})
    assert _at(result.edges, names, _PLAIN) == [("instantiates", "Plain", True, "constructor")]
    # Control: a superclass the run does not declare could still declare
    # ``initialize``, so that site keeps its stub.
    assert ("calls", "ruby:Lib:0-0:initialize:unresolved", False, "constructor") in _at(
        result.edges, names, _LIB)


def test_no_instantiates_edge_lands_on_an_initializer(tmp_path: Path) -> None:
    result, names = _analyzed(tmp_path, {"shapes.rb": _SHAPES})
    after = _run_inherited_calls_pipeline(result)
    kinds = {s.id: s.kind for s in result.symbols}
    landed = {kinds.get(e.dst, "unresolved") for e in after if e.edge_type == "instantiates"}
    assert landed == {"class", "unresolved"}


def test_a_library_receiver_keeps_its_external_stand_in(tmp_path: Path) -> None:
    result, names = _analyzed(tmp_path, {"shapes.rb": _SHAPES})
    assert _at(result.edges, names, _PATHNAME) == [
        ("instantiates", "ruby:Pathname:0-0:new:unresolved", False, "constructor"),
    ]


def test_the_site_reaches_the_initializer_it_chose(tmp_path: Path) -> None:
    """In the whole map the shared readers pair the type edge with the marked
    ``calls``: the construction of ``Own`` reaches ``Own#initialize`` alone
    from its caller, and ``Child``'s and ``Plain``'s, which declare none,
    reach nothing through a construction step."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "shapes.rb").write_text(_SHAPES)
    out = tmp_path / "out.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    data = json.loads(out.read_text())
    names = {n["id"]: n["name"] for n in data["nodes"] if n["kind"] != "external_symbol"}
    reached = {
        (names[src], names[init], line)
        for src, init, line in construction_calls(data["nodes"], data["edges"])
    }
    assert reached == {("driver", "Own#initialize", _OWN)}
    live = [
        e for e in data["edges"]
        if e["type"] == "instantiates" and not (e.get("meta") or {}).get("superseded_by")
    ]
    assert sorted(names.get(e["dst"], e["dst"]) for e in live) == [
        "Child", "Lib", "Mixed", "Own", "Plain", "ruby:Pathname:0-0:new:external_symbol"]


def test_initialize_two_files_declare_stays_a_stub(tmp_path: Path) -> None:
    """Ruby keeps whichever file loaded last: neither declaration is the
    callee by the source, and the class records no ancestor."""
    result, names = _analyzed(tmp_path, {
        "a.rb": "class Two\n  def initialize; end\nend\n",
        "b.rb": "class Two\n  def initialize(x); end\nend\n",
        "c.rb": "def make\n  Two.new\nend\n",
    })
    made = [e for e in result.edges if ":c.rb:" in e.src and e.line == 2]
    assert sorted((e.edge_type, names.get(e.dst, e.dst)) for e in made) == [
        ("calls", "ruby:Two:0-0:initialize:unresolved"),
        ("instantiates", "Two"),
    ]


def test_a_construction_inside_its_own_initialize_draws_no_self_call(
    tmp_path: Path,
) -> None:
    result, names = _analyzed(tmp_path, {
        "a.rb": "class Node\n  def initialize\n    @next = Node.new\n  end\nend\n",
    })
    assert _at(result.edges, names, 3) == [("instantiates", "Node", True, "constructor")]


def test_a_module_receiver_is_no_construction(tmp_path: Path) -> None:
    """``Mod.new`` on a module calls a singleton ``new`` the module declares
    (a module has no allocator): it names no type to instantiate."""
    result, names = _analyzed(tmp_path, {
        "a.rb": (
            "module Factory\n  def self.new(x)\n  end\nend\n"
            "def make\n  Factory.new(1)\nend\n"
        ),
    })
    assert _at(result.edges, names, 6) == [("calls", "Factory.new", True, "method")]
