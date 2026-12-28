# SPDX-License-Identifier: AGPL-3.0-or-later
"""SCIP → rust.py stable_id mapping helper (WI-bajuz; typed tier, spec §6).

The typed tier (spec §6, ADR-0035 §1) governs this helper: ``name`` and
``qualified_name`` are mandatory stable_id inputs (since v5), and so is
the file anchor (since v7), which is why the input list below has six
items.

How It Works
------------
Given a source blob and the 1-based line range of a function definition, parse
the source with tree-sitter-rust, locate the unique ``function_item`` or
``function_signature_item`` (trait method declarations, WI-duguk; foreign
``extern``-block declarations, INV-lopus, which own no type and so take the
``function`` kind) whose line span matches, and feed the same inputs rust.py uses into
``make_typed_stable_id`` — kind, normalized signature and visibility, plus
``name``, ``qualified_name`` (mandatory since v5 / ADR-0035 §1) and
``file_stable_id`` (v7). The output is byte-for-byte identical to the
stable_id rust.py would assign the same function, provided the caller passes
``rel_path`` AND the item's own span; without ``rel_path`` the file anchor is
empty and parity is lost.

**In production the second condition is never met (INV-dolud, 2026-09-18).**
The caller, ``reassign_rust_stable_ids``, passes the SCIP Definition-occurrence
range, and rust-analyzer's definition range is the identifier TOKEN — line 14
for a method whose ``function_item`` runs 14-17. The exact-match predicate below
therefore abstains for every multi-line item and the SCIP symbol keeps its
path-and-moniker id (``scip/index.py::scip_stable_id``); measured on aardvark-dns, 0 of 52 functions emitted by
both arms share a stable_id. The two arms carry independent identities today.
This is stated rather than fixed because making parity hold would also require
``split_within_file_stable_id_collisions`` to spare cross-backend groups (it
re-mints the second member of any same-file group as a second SITE), and
whether the arms should share one identity at all is WI-gojum's parked
question. The helper is readiness for that ruling, not a contract in force.

The file anchor is ``make_file_stable_id("rust", normalize_path(rel_path))``.
It exists because v7 folded the containing file into stable identity, so two
identically-signed functions in different files no longer collide — which
also means a caller that omits ``rel_path`` is not merely losing precision,
it is computing a different id than rust.py will.

Why This Design
---------------
The rust-analyzer SCIP backend (WI-duzul, shipped) sees every symbol rust.py sees,
plus extra symbols rust.py cannot resolve (trait-dispatched methods, cross-crate
references). For cross-pass dedup to work, **shared** symbols must carry the
same stable_id under both backends — otherwise every Rust symbol would be
double-counted in cached analyses.

The obvious alternative is to reimplement rust.py's signature extractor on top
of SCIP's ``signature_documentation.text`` string. That path drifts: any future
change to rust.py's extraction logic requires a coordinated edit to a parallel
SCIP-side extractor. Instead, this helper re-uses rust.py's existing helpers
verbatim. The cost is one tree-sitter parse per SCIP symbol the translator
emits; the benefit is parity of the EXTRACTION — which, per the paragraph
above, production does not currently reach because of the span it supplies.

WI-zakub established that rust-analyzer's SCIP output uses line/col UTF-8
column units for source spans, and that macro-expanded items do not surface
as SCIP symbols. This helper therefore operates on original-source spans and
does not attempt to model macro expansion.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from hypergumbo_core.analyze.base import (
    make_file_stable_id,
    make_typed_stable_id,
    node_text,
    visibility_from_modifiers,
)
from hypergumbo_core.paths import normalize_path

from hypergumbo_lang_mainstream.rust import (
    _extract_modifiers_rust,
    _extract_use_aliases,
    _extract_rust_signature,
    _find_child_by_field,
    _get_impl_target,
    _get_trait_owner,
    _rust_use_bindings,
    is_rust_tree_sitter_available,
    normalize_rust_signature,
    rust_hashed_qualified_name,
)

if TYPE_CHECKING:
    import tree_sitter

    from hypergumbo_core.ir import StableId


def _parse_rust_source(source: bytes) -> Optional["tree_sitter.Tree"]:
    """Parse Rust source, returning None when tree-sitter-rust is unavailable."""
    if not is_rust_tree_sitter_available():
        return None
    import tree_sitter
    import tree_sitter_rust

    language = tree_sitter.Language(tree_sitter_rust.language())
    parser = tree_sitter.Parser(language)
    return parser.parse(source)


def rust_use_paths(source: bytes) -> "tuple[dict[str, str], tuple[str, ...]]":
    """The use table of one Rust file, and the modules it imports whole.

    The table maps each name a module-scope ``use`` declaration binds to the
    full path it names (``HashMap`` to ``std::collections::HashMap``): the
    one the syntax analyzer resolves a call's qualifier and a receiver's
    type through, so a backend that names a library type by it writes the
    type as that analyzer does. The second value is the path of each glob
    import (``std::io::prelude`` for ``use std::io::prelude::*``), which
    binds names the file does not write. Both are empty when the grammar is
    not installed or the file does not parse to a tree.
    """
    tree = _parse_rust_source(source)
    if tree is None:
        return {}, ()
    globs = tuple(
        path for kind, _name, path, _modules in _rust_use_bindings(tree.root_node, source)
        if kind == "wildcard")
    return _extract_use_aliases(tree, source), globs


def compute_rust_stable_id_from_source(
    source: bytes,
    start_line: int,
    end_line: int,
    rel_path: str = "",
) -> Optional[StableId]:
    """Derive rust.py-compatible stable_id for the function at the given span.

    Arguments are 1-based inclusive line numbers, matching the convention
    used by ``Symbol.span`` across the codebase and by rust-analyzer's SCIP
    emit (per WI-zakub). Column precision is not required: a function
    definition is uniquely identified by its start line in well-formed Rust.

    ``rel_path`` is the symbol's repo-relative path (WI-bokab v7). It is folded
    into the typed-tier ``file_stable_id`` exactly as ``rust.py`` does — both call
    ``make_file_stable_id("rust", normalize_path(path))`` — so the byte-for-byte
    parity contract survives file-anchoring. Callers MUST pass the SAME repo-relative
    path rust.py sees for the file; an empty ``rel_path`` reproduces the pre-v7
    (file-less) id and would NOT match rust.py's anchored id.

    Returns ``None`` when:

    * tree-sitter-rust is unavailable (opt-in backend, graceful-degrade)
    * no ``function_item`` starts at ``start_line`` and ends at ``end_line``
    * signature extraction fails (rust.py itself would return
      ``stable_id=None`` in this case)

    The returned string is identical to what ``rust.py`` would compute for
    the same function definition, enabling dedup when the SCIP-backed
    rust-analyzer pass and the tree-sitter ``rust.py`` pass both index the
    same workspace.
    """
    tree = _parse_rust_source(source)
    if tree is None:
        return None

    # WI-bokab (v7): the file anchor, byte-identical to rust.py's for the same path.
    file_stable_id = make_file_stable_id("rust", normalize_path(rel_path)) if rel_path else ""

    from hypergumbo_core.analyze.base import resolving_type_names
    from hypergumbo_lang_mainstream.rust import _rust_type_names

    # WI-palus: rust.py hashes each type through the file's ``use``
    # declarations; so does this, or parity is lost for every imported type.
    with resolving_type_names(_rust_type_names(tree, source)):
        return _stable_id_at(tree, source, start_line, end_line, file_stable_id)


def _stable_id_at(
    tree: "tree_sitter.Tree", source: bytes, start_line: int, end_line: int,
    file_stable_id: str,
) -> Optional[StableId]:
    """The stable_id rust.py assigns the function spanning the given lines
    (:func:`compute_rust_stable_id_from_source`), or ``None``."""
    from hypergumbo_core.analyze.base import iter_tree

    for node in iter_tree(tree.root_node):
        # WI-duguk: `function_signature_item` (a trait method with no default
        # body) is now emitted by rust.py as a `method` owned by its trait, so
        # it must be recomputable here too or the dedup contract breaks for
        # every trait declaration — rust-analyzer's SCIP emit indexes trait
        # method declarations, so these are exactly the symbols both passes see.
        if node.type not in ("function_item", "function_signature_item"):
            continue
        node_start = node.start_point[0] + 1
        node_end = node.end_point[0] + 1
        if node_start != start_line or node_end != end_line:
            continue

        signature = _extract_rust_signature(node, source)
        if signature is None:
            return None  # pragma: no cover
        norm_sig = normalize_rust_signature(signature)
        if norm_sig is None:
            return None  # pragma: no cover

        modifiers = _extract_modifiers_rust(node, source)
        visibility = visibility_from_modifiers(modifiers)
        impl_target = _get_impl_target(node, source)
        # WI-duguk: mirrors rust.py's owner resolution — an impl block wins, a
        # trait owns its own declared members, and only a genuinely free
        # function stays unowned.
        owner = impl_target or _get_trait_owner(node, source)
        kind = "method" if owner else "function"

        # Dedup contract (WI-zakub): name/qualified_name must be byte-identical
        # to what rust.py:_analyze_rust computes for the same function_item, so
        # the resulting stable_id matches. rust.py uses func_name (the bare
        # ``name`` field) and ``rust_hashed_qualified_name`` (enclosing mods and
        # functions, the owner, the name; INV-fabih), which this calls too.
        name_node = _find_child_by_field(node, "name")
        func_name = node_text(name_node, source) if name_node else ""

        return make_typed_stable_id(
            kind, norm_sig, visibility,
            name=func_name,
            qualified_name=rust_hashed_qualified_name(node, source, owner, func_name),
            file_stable_id=file_stable_id,
        )

    return None
