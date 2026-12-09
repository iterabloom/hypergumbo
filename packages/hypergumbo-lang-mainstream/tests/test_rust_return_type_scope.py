# SPDX-License-Identifier: AGPL-3.0-or-later
"""A receiver typed by another file's return type means THAT file's type (WI-zosik).

``let d = make_b(); d.commit()``: ``d`` is typed from ``make_b``'s declared
return type, ``-> Doc``. The name ``Doc`` is written in ``mk.rs``, which says
``use b::Doc;``; the call is in ``main.rs``, which says ``use a::Doc;``. The
receiver used to carry the bare name ``Doc``, and the shared pass read it in
the CALLER's scope, so the call bound ``a``'s ``Doc::commit`` -- a different
type that happens to share the name. (Seen on loro: an example's
``init_large_sheet(..).commit()``, where three crates declare a ``LoroDoc``.)

The rule pinned here: a type name that crosses from the declaring file to the
caller is carried as the declaring file's ``use`` path when the caller reads
that path the same way (``b::Doc``), kept bare when both files mean the same
type or the caller binds no such name, and dropped (the call left without a
receiver type) when the caller means a different type and the declaring
file's meaning has no path the caller can read.
"""
from __future__ import annotations

from pathlib import Path

from _rust_shared_pass import analyze_and_link

_DOC = (
    "pub struct Doc;\n"
    "impl Doc {\n"
    "    pub fn new() -> Doc { Doc }\n"
    "    pub fn commit(&self) {}\n"
    "}\n"
)


def _workspace(root: Path, files: dict[str, str]) -> None:
    """Crates ``a`` and ``b`` each declare a ``Doc`` with ``commit``; ``app``
    depends on both."""
    tree = {
        "Cargo.toml": '[workspace]\nmembers = ["a", "b", "app"]\n',
        "a/Cargo.toml": '[package]\nname = "a"\nversion = "0.1.0"\n',
        "a/src/lib.rs": _DOC,
        "b/Cargo.toml": '[package]\nname = "b"\nversion = "0.1.0"\n',
        "b/src/lib.rs": _DOC,
        "app/Cargo.toml": (
            '[package]\nname = "app"\nversion = "0.1.0"\n'
            '[dependencies]\na = { path = "../a" }\nb = { path = "../b" }\n'
        ),
        **files,
    }
    for rel, text in tree.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _commit_calls(root: Path) -> dict[str, set[str]]:
    """Caller name -> the files of the ``Doc::commit`` it binds; a caller
    whose ``commit`` call stayed unresolved maps to ``{"unresolved"}``."""
    result = analyze_and_link(root)
    by_id = {s.id: s for s in result.symbols}
    out: dict[str, set[str]] = {}
    for e in result.edges:
        if e.edge_type != "calls" or e.src not in by_id:
            continue
        target = by_id.get(e.dst)
        if target is not None and target.name == "Doc::commit":
            out.setdefault(by_id[e.src].name, set()).add(target.path)
        elif target is None and (e.meta or {}).get("callee_name") == "commit":
            out.setdefault(by_id[e.src].name, set()).add("unresolved")
    return out


_MAKE_B = "use b::Doc;\n\npub fn make_b() -> Doc { Doc::new() }\n"


class TestReturnTypeIsReadWhereItIsWritten:
    def test_caller_binding_another_type_of_the_name(self, tmp_path: Path) -> None:
        _workspace(tmp_path, {
            "app/src/mk.rs": _MAKE_B,
            "app/src/main.rs": (
                "mod mk;\n"
                "use mk::make_b;\n"
                "use a::Doc;\n"
                "fn own() { let x = Doc::new(); x.commit(); }\n"
                "fn via_binding() { let d = make_b(); d.commit(); }\n"
                "fn via_chain() { make_b().commit(); }\n"
                "fn main() { own(); via_binding(); via_chain(); }\n"
            ),
        })
        calls = _commit_calls(tmp_path)
        assert calls.get("own") == {"a/src/lib.rs"}, "control: the caller's own Doc is a's"
        assert calls.get("via_binding") == {"b/src/lib.rs"}
        assert calls.get("via_chain") == {"b/src/lib.rs"}

    def test_caller_binding_no_type_of_the_name(self, tmp_path: Path) -> None:
        """The loro shape: the caller imports no ``Doc``; two crates declare
        one, so the bare name alone could not choose."""
        _workspace(tmp_path, {
            "app/src/mk.rs": _MAKE_B,
            "app/src/main.rs": (
                "mod mk;\n"
                "use mk::make_b;\n"
                "fn via_binding() { let d = make_b(); d.commit(); }\n"
                "fn main() { via_binding(); }\n"
            ),
        })
        assert _commit_calls(tmp_path).get("via_binding") == {"b/src/lib.rs"}

    def test_same_type_both_sides_is_unchanged(self, tmp_path: Path) -> None:
        """Control: both files ``use b::Doc``."""
        _workspace(tmp_path, {
            "app/src/mk.rs": _MAKE_B,
            "app/src/main.rs": (
                "mod mk;\n"
                "use mk::make_b;\n"
                "use b::Doc;\n"
                "fn via_binding() { let d = make_b(); d.commit(); }\n"
                "fn keep(_: Doc) {}\n"
                "fn main() { via_binding(); }\n"
            ),
        })
        assert _commit_calls(tmp_path).get("via_binding") == {"b/src/lib.rs"}

    def test_no_readable_path_leaves_the_call_unresolved(self, tmp_path: Path) -> None:
        """``mk.rs`` declares its OWN ``Doc``; the caller means ``a``'s. With
        no path the caller reads as ``mk``'s type, the call is not bound to
        ``a``'s namesake."""
        _workspace(tmp_path, {
            "app/src/mk.rs": (
                "pub struct Doc;\n"
                "impl Doc { pub fn commit(&self) {} }\n"
                "pub fn make_own() -> Doc { Doc }\n"
            ),
            "app/src/main.rs": (
                "mod mk;\n"
                "use mk::make_own;\n"
                "use a::Doc;\n"
                "fn via_binding() { let d = make_own(); d.commit(); }\n"
                "fn keep(_: Doc) {}\n"
                "fn main() { via_binding(); }\n"
            ),
        })
        calls = _commit_calls(tmp_path).get("via_binding")
        assert calls, "reach: the commit call is in the graph"
        assert "a/src/lib.rs" not in calls

    def test_declaring_file_naming_a_library_type(self, tmp_path: Path) -> None:
        """``use extlib::Doc;`` in the declaring file: the receiver carries
        ``extlib::Doc``, a path the caller reads the same way, so the call
        is the library's (its module slot says so), not ``a``'s namesake."""
        _workspace(tmp_path, {
            "app/src/mk.rs": "use extlib::Doc;\n\npub fn make_ext() -> Doc { Doc::new() }\n",
            "app/src/main.rs": (
                "mod mk;\n"
                "use mk::make_ext;\n"
                "use a::Doc;\n"
                "fn via_binding() { let d = make_ext(); d.commit(); }\n"
                "fn keep(_: Doc) {}\n"
                "fn main() { via_binding(); }\n"
            ),
        })
        assert _commit_calls(tmp_path).get("via_binding") == {"unresolved"}
        result = analyze_and_link(tmp_path)
        slots = {
            e.dst_ref.module_path for e in result.edges
            if (e.meta or {}).get("callee_name") == "commit" and e.dst_ref is not None
        }
        assert "extlib::Doc" in slots

    def test_two_cfg_bindings_of_the_name_settle_nothing(self, tmp_path: Path) -> None:
        """``#[cfg(x)] use a::Doc; #[cfg(not(x))] use b::Doc;`` in the
        declaring file: which ``Doc`` is returned depends on the build, so the
        caller's call gets no receiver type, and binds neither."""
        _workspace(tmp_path, {
            "app/src/mk.rs": (
                "#[cfg(feature = \"x\")]\nuse a::Doc;\n"
                "#[cfg(not(feature = \"x\"))]\nuse b::Doc;\n"
                "pub fn make_either() -> Doc { Doc::new() }\n"
            ),
            "app/src/main.rs": (
                "mod mk;\n"
                "use mk::make_either;\n"
                "use a::Doc;\n"
                "fn via_binding() { let d = make_either(); d.commit(); }\n"
                "fn keep(_: Doc) {}\n"
                "fn main() { via_binding(); }\n"
            ),
        })
        assert _commit_calls(tmp_path).get("via_binding") == {"unresolved"}


def test_a_crate_rooted_path_the_layout_cannot_follow_is_unknown() -> None:
    """``use crate::m::Doc`` read with no crate layout: what it means is not
    settled, which is not the same as "a library"."""
    from hypergumbo_lang_mainstream.rust import _RUST_MEANING_UNKNOWN, _rust_type_meaning

    bindings = [("use", "Doc", "crate::m::Doc", ())]
    assert _rust_type_meaning("src/x.rs", "Doc", bindings, {}, None) == _RUST_MEANING_UNKNOWN
    library = [("use", "Doc", "extlib::Doc", ())]
    assert _rust_type_meaning("src/x.rs", "Doc", library, {}, None) == ("", "extlib::Doc")


def test_one_type_of_the_name_passes_through_a_re_export(tmp_path: Path) -> None:
    """Control: ``Unique`` is declared once in the tree, in ``model/inner.rs``,
    and the caller imports it through ``model``'s re-export. The two files'
    ``use`` paths reach different files, but there is no other ``Unique`` to
    misread it as: the bare name goes to the shared pass, which follows the
    re-export and binds."""
    _workspace(tmp_path, {
        "app/src/model/mod.rs": "pub mod inner;\npub use inner::Unique;\n",
        "app/src/model/inner.rs": (
            "pub struct Unique;\n"
            "impl Unique { pub fn go(&self) {} }\n"
            "pub fn make() -> Unique { Unique }\n"
        ),
        "app/src/main.rs": (
            "mod model;\n"
            "use model::Unique;\n"
            "use model::inner::make;\n"
            "fn via_binding() { let u = make(); u.go(); }\n"
            "fn keep(_: Unique) {}\n"
            "fn main() { via_binding(); }\n"
        ),
    })
    result = analyze_and_link(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    bound = [
        e for e in result.edges
        if e.edge_type == "calls" and e.dst in by_id and by_id[e.dst].name == "Unique::go"
    ]
    assert len(bound) == 1
