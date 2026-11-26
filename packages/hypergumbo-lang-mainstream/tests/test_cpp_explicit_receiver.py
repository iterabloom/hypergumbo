# SPDX-License-Identifier: AGPL-3.0-or-later
"""A C++ member call on an explicit receiver resolves on the receiver's type (WI-lamij).

Binding ``impl_->Generate(a, b)`` through ``local_symbols["Generate"]`` --
whichever same-file method of ANY class registered last -- turns the pimpl
idiom (``X::Generate`` forwarding to ``impl_->Generate``) into a false
SELF-call. The receiver is typed where the source declares it (a local, a
parameter, a field of the caller's class), and an untyped receiver is never
bound by short name nor read as implicit ``this``.

Since ADR-0064 the analyzer REPORTS such a call with the type it found
(``receiver_type_hint``) and the shared linkers bind it; the tests that pin
the target run the whole pipeline (``_linked``).
"""
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/cpp.py
from __future__ import annotations

import json
from pathlib import Path

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_lang_mainstream.cpp import analyze_cpp

_CLASSES = """\
#include <memory>
class Impl { public: int Generate(int a, int b); };
class Model { public: int Forward(int x); };
class Other { public: int Forward(int x); int Generate(int a, int b); };
class Base { public: void Hook(); };
class Derived : public Base { };
class Tts {
 public:
  int Generate(int a, int b) const;
  int Run(int x);
  int Forward(int x);
 private:
  std::unique_ptr<Impl> impl_;
  Model* model_;
};
int Impl::Generate(int a, int b) { return a + b; }
int Model::Forward(int x) { return x; }
int Other::Forward(int x) { return x; }
int Other::Generate(int a, int b) { return a; }
void Base::Hook() { }
"""


def _calls(tmp_path: Path, body: str) -> dict[str, list[tuple[str, dict]]]:
    (tmp_path / "t.cc").write_text(_CLASSES + body)
    result = analyze_cpp(tmp_path)
    names = {s.id: s.name for s in result.symbols}
    out: dict[str, list[tuple[str, dict]]] = {}
    for e in result.edges:
        if e.edge_type == "calls" and e.src in names:
            out.setdefault(names[e.src], []).append((names.get(e.dst, e.dst), dict(e.meta or {})))
    return out


def _linked(tmp_path: Path, body: str) -> dict[str, list[str]]:
    """Each caller's resolved ``calls`` targets once the shared linkers ran."""
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "t.cc").write_text(_CLASSES + body)
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    data = json.loads(out.read_text())
    names = {n["id"]: n["name"] for n in data["nodes"]}
    found: dict[str, list[str]] = {}
    for e in data["edges"]:
        if e["type"] == "calls" and e.get("is_resolved") and e["src"] in names and e["dst"] in names:
            found.setdefault(names[e["src"]], []).append(names[e["dst"]])
    return found


def test_a_pimpl_forward_is_not_a_self_call(tmp_path: Path) -> None:
    calls = _linked(tmp_path, (
        "int Tts::Generate(int a, int b) const { return impl_->Generate(a, b); }\n"
        "int Tts::Run(int x) { return model_->Forward(x); }\n"
    ))
    assert calls["Tts::Generate"] == ["Impl::Generate"]
    assert calls["Tts::Run"] == ["Model::Forward"]


def test_a_local_or_parameter_names_its_class(tmp_path: Path) -> None:
    calls = _linked(tmp_path, (
        "int f() { Model m; return m.Forward(1); }\n"
        "int g(Model* p, const Other& o) { return p->Forward(1) + o.Forward(2); }\n"
    ))
    assert calls["f"] == ["Model::Forward"]
    # Each receiver's call is reported with its own type ...
    result = analyze_cpp(tmp_path / "repo")
    g = next(s.id for s in result.symbols if s.name == "g")
    assert sorted(
        e.meta["receiver_type_hint"] for e in result.edges
        if e.src == g and e.edge_type == "calls"
    ) == ["Model", "Other"]
    # ... and the linkers bind the first. Two stubs of one name from one
    # caller collapse into one before any linker runs (a known gap of the
    # shared layer, ADR-0064), so ``o.Forward(2)`` is not bound.
    assert calls["g"] == ["Model::Forward"]


def test_an_inherited_member_is_hinted_with_the_receiver_type(tmp_path: Path) -> None:
    calls = _calls(tmp_path, "void h(Derived d) { d.Hook(); }\n")
    ((target, meta),) = calls["h"]
    assert target.endswith(":0-0:Hook:unresolved")
    assert meta.get("receiver_type_hint") == "Derived"
    assert meta.get("call_construct") == "method"


def test_an_untyped_receiver_is_not_bound_by_short_name(tmp_path: Path) -> None:
    """Not to the caller's own class (the pimpl self-call), and not stamped
    ``enclosing_class``: the call is not on implicit ``this``."""
    calls = _calls(tmp_path, (
        "int Tts::Forward(int x) { auto w = make(); return w->Forward(x); }\n"
    ))
    targets = dict(calls["Tts::Forward"])
    assert "Tts::Forward" not in targets and "Model::Forward" not in targets
    # The module slot is the file's #include set (WI-rupik), here ``memory``.
    (meta,) = [m for t, m in targets.items() if t.endswith(":0-0:Forward:unresolved")]
    assert meta.get("call_construct") == "method"
    assert meta.get("enclosing_class") is None


def test_implicit_and_explicit_this_still_bind_the_own_class(tmp_path: Path) -> None:
    calls = _calls(tmp_path, (
        "int Tts::Forward(int x) { return x; }\n"
        "int Tts::Run(int x) { return Forward(x) + this->Forward(x); }\n"
    ))
    assert [t for t, _ in calls["Tts::Run"]] == ["Tts::Forward", "Tts::Forward"]


def test_a_smart_pointer_s_own_member_is_not_the_pointee_s(tmp_path: Path) -> None:
    """``p.reset()`` is the unique_ptr's; ``p->Generate()`` is the Impl's."""
    calls = _linked(tmp_path, (
        "int k(std::unique_ptr<Impl> p) { p.reset(); return p->Generate(1, 2); }\n"
    ))
    targets = calls["k"]
    assert "Impl::Generate" in targets
    assert not any("reset" in t and "Impl" in t for t in targets)


def test_a_wrapped_declarator_and_an_inline_member_type_the_receiver(tmp_path: Path) -> None:
    """A function returning a pointer wraps its ``function_declarator``; a
    member defined in its class body finds its fields through that body."""
    calls = _linked(tmp_path, (
        "Model* make(Impl* p) { p->Generate(1, 2); return nullptr; }\n"
        "class Holder {\n"
        "  Model* m_;\n"
        "  int Go() { return m_->Forward(1); }\n"
        "};\n"
    ))
    assert calls["make"] == ["Impl::Generate"]
    assert calls["Holder::Go"] == ["Model::Forward"]
