# SPDX-License-Identifier: AGPL-3.0-or-later
"""Twig template analyzer using tree-sitter.

Twig is a modern template engine for PHP, used extensively in Symfony
and other PHP frameworks. Understanding Twig structure helps with
template architecture and component relationships.

How It Works
------------
Uses TreeSitterAnalyzer base class for two-pass orchestration:
1. Pass 1 (``extract_symbols_from_file``): Extract blocks, macros and
   control structures as symbols
2. Pass 2 (``extract_edges_from_file``): Re-walk the AST to emit the
   template inheritance and composition edges (``extends`` / ``includes``);
   they need no cross-file resolution, so the walk is repeated rather than
   resolved against a registry. The same walk collects the macro call sites,
   which are bound against the file's own macros (see "Macro calls")

The base class handles grammar checking, parser creation, file discovery,
and result assembly. This module provides only the Twig-specific extraction
logic.

Symbols Extracted
-----------------
- **Blocks**: Block definitions ({% block name %})
- **Macros**: Reusable template functions ({% macro name() %})
- **For loops**: Iteration structures ({% for item in items %})
- **Conditionals**: ``{% if a %}`` and ``{% elseif b %}`` (named ``if a`` /
  ``elseif b``); ``{% else %}`` tests nothing and is not a symbol
- **Call sites**: each ``{{ func() }}`` output call other than ``include()``
  becomes a symbol of kind ``call_site`` (signature ``{{ func() }}``, meta
  ``arg_count`` and ``call_kind="function"``); a macro call is also an edge
  (below), which starts at the enclosing macro, never at the call site

Edges Extracted
---------------
- **extends**: template file -> ``make_module_import_dst("twig", <name>)``
  for {% extends "base.twig" %}
- **includes**: template file -> ``make_module_import_dst("twig", <name>)``
  for {% include "partial.twig" %} and {{ include() }}; the function form
  (template name taken from its first argument) is marked
  ``meta.form="function"``
- **calls**: enclosing macro (else the template file) -> macro, for a call
  of one of the template's own macros (see "Macro calls")

The dst was ``twig:template:<name>``, no id: finalize folded every template
of a repository into one ``twig:<unknown>:0-0:template`` node (WI-tatop). A
template name is resolved by the application's loader paths, which the
source does not state, so it is not looked up as a file of the tree: an
in-tree template stays a stand-in named as written (``meta.template``).

Macro calls
-----------
Twig's rules, from the Twig 3 documentation of the ``macro`` tag
(``doc/tags/macro.rst``): when "macro usages and definitions are in the same
template", the macros "are automatically available under the special
``_self`` variable"; ``{% import src as a %}`` makes ``a.m()`` call ``src``'s
``m``, and ``{% from src import m as a %}`` makes ``a()`` call it. Under
"Macros Scoping": imported macros "are available in all blocks and other
macros defined in the current template"; imported in a ``block``, they "are
only defined in the current block and they shadow macros defined at the
template level"; and they "are not available in the body of ``embed`` tags,
you need to explicitly re-import macros inside the tag". A bare ``f()`` with
no ``from`` import is a Twig function (``path()``), not a macro.

So every ``function_call`` (in an output, ``set``, ``if``, a filter chain or
an expression) is read, with the directives open around it and the innermost
open ``{% embed %}`` (``_Site``, collected by the pass-2 walk; embeds are
tracked apart from ``_Scopes``, whose chain the stable_ids hash):
``_self.m()`` binds the template's ``m`` (``resolved_by`` ``qualified``); a
name an import of ``_self`` in force binds, its template's ``m``
(``import``). An import is in force at a call when it stands at the
template's level or in a block or macro open around the call, and in the
same embed body as the call (none, outside every embed). An import inside a
macro is read as the macro's own, as one inside a block is the block's: the
documentation shows that form (its caution's example) but states its scope
for blocks only; reading it narrower misses edges, never adds one.
``_self.m()`` inside an embed body is left unresolved: the documentation
does not say whether the automatic ``_self`` import reaches it. The edge
starts at the innermost open macro, else the template's file node. Two
macros of one name in a template leave a call of it unresolved.

An edge from a macro through a template-level import holds when the macro
runs from its own template only: "When a macro is called from another
template, the body of the template where it is defined is not executed. Do
not rely on imports declared at the top level of that template" (the
documentation's caution). The analyzer does not tell the two apart.

A call of another template's macro (``{% import 'forms.twig' as f %}``)
waits on WI-jukag (a template is named by loader paths the source does not
state): an unresolved edge (``make_unresolved_edge`` with ``qualifier``,
``argument_count`` and the template's name as written as ``module_hint``,
so ``dst_ref`` states it). So are ``_self.m()`` naming no macro of the
template and an alias imported twice in one scope. The ``call_site``
symbols are unchanged.

Spans and identity
------------------
tree-sitter-twig attaches the whitespace before a directive to its opening
``{%`` / ``{{`` token, so a directive's node starts where the previous one
ended; ``_directive_span`` starts every symbol, and the line of every
``extends`` / ``includes`` edge, at the delimiter itself; a macro ``calls``
edge carries the line of the call it is read from, which can be a later line
than the delimiter of the directive holding it. Each symbol's stable_id
(``make_doc_symbol_ids``)
hashes the chain of ``block`` / ``macro`` / ``for`` / ``if`` directives open
around it (``_Scopes``: the grammar keeps a directive's body as its siblings,
so the walk tracks open and end tags itself; a block or macro by its name, a
control-flow arm by its keyword alone: ``if``, ``elseif``, ``else``, ``for``),
so the same ``{{ greet(user) }}`` in two
blocks is two identities and deleting one moves nothing; two identical ones in
one scope are a same-scope tie the per-file split pass orders (ADR-0035 §1).

Why This Design
---------------
- Twig is the dominant PHP template engine
- Block/extends patterns reveal template hierarchy
- Include patterns show template composition
- Macros indicate reusable template logic
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, NamedTuple, Optional

from hypergumbo_core import resolved_by
from hypergumbo_core.ir import Edge, Span, Symbol, make_pass_id
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    FileAnalysis,
    TreeSitterAnalyzer,
    make_doc_symbol_ids,
    make_file_id,
    make_module_import_dst,
    make_unresolved_edge,
    distinguish_same_line_ids,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_core.analyze.base import node_own_text as _get_node_text
from hypergumbo_lang_extended1.template_scopes import close_block

if TYPE_CHECKING:
    import tree_sitter
    from hypergumbo_core.ir import AnalysisRun, NodeId
    from hypergumbo_core.symbol_resolution import NameResolver


PASS_ID = make_pass_id("twig")


def find_twig_files(repo_root: Path) -> list[Path]:
    """Find all Twig template files in the repository.

    The analyzer's own discovery (``_find_source_files``), so the two cannot drift.
    """
    return sorted(_analyzer._find_source_files(repo_root))


def is_twig_tree_sitter_available() -> bool:
    """Check if tree-sitter-twig is available."""
    return _analyzer._check_grammar_available()



def _directive_span(node: "tree_sitter.Node") -> Span:
    """The span of a ``{% ... %}`` / ``{{ ... }}`` directive, from its delimiter.

    tree-sitter-twig folds the whitespace BEFORE a directive into its opening
    ``{%`` / ``{{`` token, so the directive node starts where the previous one
    ended: read from the node, a macro on line 2 would sit on line 1, and
    every directive opening a line on the line above. The real start is
    where the delimiter text begins, on the token's last row (the delimiter holds no newline).
    """
    start_row, start_col = node.start_point
    opener = node.children[0] if node.children else None
    if opener is not None and opener.text:
        text = opener.text
        delimiter = text.lstrip()
        if len(delimiter) < len(text):
            start_row = opener.end_point[0]
            start_col = opener.end_point[1] - len(delimiter)
    return Span(
        start_line=start_row + 1,
        start_col=start_col,
        end_line=node.end_point[0] + 1,
        end_col=node.end_point[1],
    )


@dataclass
class _Scopes:
    """The open ``block`` / ``macro`` / ``for`` / ``if`` directives, outermost
    first: the scope chain each symbol's stable_id hashes (WI-tusad).

    The grammar does not nest a directive's body under it (``{% block a %}``,
    its content and ``{% endblock %}`` are siblings), so the walk keeps the
    chain itself: an opening tag pushes ``(kind, label)``, its end tag pops
    back to the nearest open one of that kind (a stray end tag pops nothing;
    ``template_scopes.close_block``, shared with Blade). A block or macro is
    labelled by its declared name (``block content``, ``macro m``). A control-
    flow arm is labelled by its keyword only, never its condition or loop
    expression (since stable-id scheme v21, owner 2026-11-30, as Blade's):
    ``if``, ``for``; ``elseif`` / ``else`` replace the label of the ``if``
    (``else`` also of the ``for``) they continue (:meth:`arm`).
    """

    open: list[tuple[str, str]] = field(default_factory=list)

    def chain(self) -> list[str]:
        """The labels of the open directives, outermost first."""
        return [label for _, label in self.open]

    def push(self, kind: str, label: str) -> None:
        """Open a directive of ``kind``."""
        self.open.append((kind, label))

    def close(self, kind: str) -> None:
        """Close the innermost open directive of ``kind``."""
        close_block(self.open, (kind,))

    def arm(self, kinds: tuple[str, ...], keyword: str) -> list[str] | None:
        """Start the ``keyword`` arm of the innermost open directive of
        ``kinds``; the chain that directive sits in, or None when none is
        open (then nothing changes)."""
        index = close_block(self.open, kinds, arm=keyword)
        return None if index is None else [label for _, label in self.open[:index]]


#: End tag -> the directive kind it closes.
_END_TAGS = {"endblock": "block", "endmacro": "macro", "endfor": "for", "endif": "if"}


def _create_extends_edges(
    rel_path: str, node: "tree_sitter.Node",
    template_name: str, run_id: str,
) -> list[Edge]:
    """Create edge for extends statement.

    No per-extends Symbol is emitted: it would only duplicate this edge
    (audit-findings 0010, Cluster E sub-case (b)). Edge src is the using
    template file id; dst is the parent template's module stand-in.
    """
    line = _directive_span(node).start_line
    edges: list[Edge] = []

    if template_name:
        edge = Edge.create(
            src=make_file_id("twig", str(rel_path)),
            dst=make_module_import_dst("twig", template_name),
            edge_type="extends",
            line=line,
            origin=PASS_ID,
            origin_run_id=run_id,
            evidence_type="extends",
            meta={"template": template_name, "ref_construct": "template"},
        )
        edges.append(edge)

    return edges


def _create_block_symbol(
    rel_path: str, node: "tree_sitter.Node", block_name: str, scope: list[str],
) -> Symbol:
    """Create a symbol for block definition."""
    span = _directive_span(node)
    # Both ids minted together by make_doc_symbol_ids (INV-dulah).
    symbol_id, stable_id = make_doc_symbol_ids(
        "twig", str(rel_path), "block", block_name,
        span.start_line, span.end_line, scope=scope,
    )

    return Symbol(
        id=symbol_id,
        stable_id=stable_id,
        name=block_name,
        kind="block",
        language="twig",
        path=str(rel_path),
        span=span,
        origin=PASS_ID,
        signature=f"{{% block {block_name} %}}",
        meta={},
    )


def _create_include_edges(
    rel_path: str, node: "tree_sitter.Node",
    template_name: str, run_id: str,
) -> list[Edge]:
    """Create edge for {% include %} statement.

    Cluster E sub-case (b) per audit-findings 0010: per-include Symbol
    was redundant. Edge src is the including template file id; dst is
    the included template's module stand-in.
    """
    line = _directive_span(node).start_line
    edges: list[Edge] = []

    if template_name:
        edge = Edge.create(
            src=make_file_id("twig", str(rel_path)),
            dst=make_module_import_dst("twig", template_name),
            edge_type="includes",
            line=line,
            origin=PASS_ID,
            origin_run_id=run_id,
            evidence_type="include",
            meta={"template": template_name, "ref_construct": "template"},
        )
        edges.append(edge)

    return edges


def _create_macro_symbol(
    rel_path: str, node: "tree_sitter.Node", macro_name: str, scope: list[str],
) -> Symbol:
    """Create a symbol for macro definition."""
    span = _directive_span(node)
    # Both ids minted together by make_doc_symbol_ids (INV-dulah).
    symbol_id, stable_id = make_doc_symbol_ids(
        "twig", str(rel_path), "macro", macro_name,
        span.start_line, span.end_line, scope=scope,
    )

    return Symbol(
        id=symbol_id,
        stable_id=stable_id,
        name=macro_name,
        kind="macro",
        language="twig",
        path=str(rel_path),
        span=span,
        origin=PASS_ID,
        signature=f"{{% macro {macro_name}() %}}",
        meta={},
    )


def _create_include_function_edges(
    rel_path: str, node: "tree_sitter.Node",
    template_name: str, run_id: str,
) -> list[Edge]:
    """Create edge for {{ include() }} function call.

    Cluster E sub-case (b) per audit-findings 0010: per-include Symbol
    was redundant. Edge src is the including template file id; dst is
    the included template's module stand-in.
    """
    line = _directive_span(node).start_line
    edge = Edge.create(
        src=make_file_id("twig", str(rel_path)),
        dst=make_module_import_dst("twig", template_name),
        edge_type="includes",
        line=line,
        origin=PASS_ID,
        origin_run_id=run_id,
        evidence_type="include",
        meta={"template": template_name, "form": "function", "ref_construct": "template"},
    )
    return [edge]


def _extract_tag_statement(
    node: "tree_sitter.Node", parent_node: "tree_sitter.Node",
    rel_path: str, run_id: str,
    symbols_out: list[Symbol], edges_out: list[Edge], scopes: _Scopes,
) -> None:
    """Extract tag statements like extends, block, include, and the end tags.

    A block's name is the FIRST variable after ``block``. Anything after it
    is the shorthand ``{% block title "Hi" %}`` / ``{% block t page_title %}``,
    which has no ``endblock`` and so opens no scope; its trailing argument
    (``Hi``, ``page_title``) is the block's content, not its name.
    """
    tag_name = ""
    arg_value = ""
    block_name = ""
    arguments = 0

    for child in node.children:
        if child.type in ("tag", "repeat", "conditional"):
            tag_name = _get_node_text(child)
        elif child.type == "variable":
            arg_value = _get_node_text(child)
            block_name = block_name or arg_value
            arguments += 1
        elif child.type in ("interpolated_string", "string"):
            arguments += 1
            text = _get_node_text(child)
            if text.startswith('"') and text.endswith('"'):
                arg_value = text[1:-1]
            elif text.startswith("'") and text.endswith("'"):
                arg_value = text[1:-1]
            else:  # pragma: no cover
                arg_value = text

    if tag_name == "extends":
        edges_out.extend(_create_extends_edges(rel_path, parent_node, arg_value, run_id))
    elif tag_name == "block" and block_name:
        symbols_out.append(_create_block_symbol(rel_path, parent_node, block_name, scopes.chain()))
        if arguments == 1:
            scopes.push("block", f"block {block_name}")
    elif tag_name == "include":
        edges_out.extend(_create_include_edges(rel_path, parent_node, arg_value, run_id))
    elif tag_name in _END_TAGS:
        scopes.close(_END_TAGS[tag_name])


def _extract_macro_statement(
    node: "tree_sitter.Node", parent_node: "tree_sitter.Node",
    rel_path: str, symbols_out: list[Symbol], scopes: _Scopes,
) -> None:
    """Extract macro definition from macro_statement node."""
    macro_name = ""

    for child in node.children:
        if child.type == "method":
            macro_name = _get_node_text(child)

    if macro_name:
        sym = _create_macro_symbol(rel_path, parent_node, macro_name, scopes.chain())
        symbols_out.append(sym)
        scopes.push("macro", f"macro {macro_name}")


def _extract_for_statement(
    node: "tree_sitter.Node", parent_node: "tree_sitter.Node",
    rel_path: str, symbols_out: list[Symbol], scopes: _Scopes,
) -> None:
    """Extract for loop statement."""
    loop_var = ""
    iterable = ""

    for child in node.children:
        if child.type == "variable":
            if not loop_var:
                loop_var = _get_node_text(child)
            else:
                iterable = _get_node_text(child)

    name = f"for {loop_var} in {iterable}" if iterable else f"for {loop_var}"
    span = _directive_span(parent_node)
    # Both ids minted together by make_doc_symbol_ids (INV-dulah).
    symbol_id, stable_id = make_doc_symbol_ids(
        "twig", str(rel_path), "for_loop", name,
        span.start_line, span.end_line, scope=scopes.chain(),
    )

    symbol = Symbol(
        id=symbol_id,
        stable_id=stable_id,
        name=name,
        kind="for_loop",
        language="twig",
        path=str(rel_path),
        span=span,
        origin=PASS_ID,
        signature=f"{{% {name} %}}",
        meta={"loop_variable": loop_var, "iterable": iterable},
    )
    symbols_out.append(symbol)
    scopes.push("for", "for")


def _extract_if_statement(
    node: "tree_sitter.Node", parent_node: "tree_sitter.Node",
    rel_path: str, symbols_out: list[Symbol], scopes: _Scopes,
) -> None:
    """Extract a conditional: ``if a`` and ``elseif b`` each yield one, named by
    their own keyword, so ``elseif b`` stays distinguishable from ``if b``,
    and an ``elseif`` sits in the chain its ``if`` sits in. ``if`` opens a
    scope labelled ``if``; ``elseif`` and ``else`` start an arm of it (an
    ``else`` also of an open ``for``). ``else`` tests nothing and yields
    none."""
    condition = ""
    keyword = ""

    for child in node.children:
        if child.type == "conditional":
            keyword = _get_node_text(child)
        elif child.type == "variable":
            condition = _get_node_text(child)
            break

    if keyword == "else":
        scopes.arm(("if", "for"), "else")
        return
    # An ``elseif`` sits beside its ``if``, in the chain the ``if`` sits in.
    scope = scopes.arm(("if",), "elseif") if keyword == "elseif" else None
    name = f"{keyword} {condition}"
    span = _directive_span(parent_node)
    # Both ids minted together by make_doc_symbol_ids (INV-dulah).
    symbol_id, stable_id = make_doc_symbol_ids(
        "twig", str(rel_path), "conditional", name,
        span.start_line, span.end_line,
        scope=scopes.chain() if scope is None else scope,
    )

    symbol = Symbol(
        id=symbol_id,
        stable_id=stable_id,
        name=name,
        kind="conditional",
        language="twig",
        path=str(rel_path),
        span=span,
        origin=PASS_ID,
        signature=f"{{% {name} %}}",
        meta={"condition": condition},
    )
    symbols_out.append(symbol)
    if keyword == "if":
        scopes.push("if", "if")


def _extract_statement(
    node: "tree_sitter.Node", rel_path: str, run_id: str,
    symbols_out: list[Symbol], edges_out: list[Edge], scopes: _Scopes,
) -> None:
    """Extract statement directives ({% ... %})."""
    for child in node.children:
        if child.type == "tag_statement":
            _extract_tag_statement(child, node, rel_path, run_id, symbols_out, edges_out, scopes)
        elif child.type == "macro_statement":
            _extract_macro_statement(child, node, rel_path, symbols_out, scopes)
        elif child.type == "for_statement":
            _extract_for_statement(child, node, rel_path, symbols_out, scopes)
        elif child.type == "if_statement":
            _extract_if_statement(child, node, rel_path, symbols_out, scopes)


def _extract_function_call(
    node: "tree_sitter.Node", parent_node: "tree_sitter.Node",
    rel_path: str, run_id: str,
    symbols_out: list[Symbol], edges_out: list[Edge], scopes: _Scopes,
) -> None:
    """Extract function calls in output directives."""
    func_name = ""
    args: list[str] = []

    for child in node.children:
        if child.type == "function_identifier":
            func_name = _get_node_text(child)
        elif child.type == "arguments":
            for arg_child in child.children:
                if arg_child.type == "argument":
                    args.append(_get_node_text(arg_child))

    if not func_name:
        return  # pragma: no cover

    # Handle include() function calls
    if func_name == "include" and args:
        template_name = args[0].strip("'\"")
        edges_out.extend(_create_include_function_edges(
            rel_path, parent_node, template_name, run_id,
        ))
        return

    span = _directive_span(parent_node)
    # Both ids minted together by make_doc_symbol_ids (INV-dulah). The kind
    # word is the Symbol's own kind, ``call_site`` (ADR-0036 Ruling 2); it also
    # feeds the stable id, which hashed ``function_call`` before the v15
    # stable-id scheme.
    symbol_id, stable_id = make_doc_symbol_ids(
        "twig", str(rel_path), "call_site", func_name,
        span.start_line, span.end_line, scope=scopes.chain(),
    )

    symbol = Symbol(
        id=symbol_id,
        stable_id=stable_id,
        name=func_name,
        kind="call_site",
        language="twig",
        path=str(rel_path),
        span=span,
        origin=PASS_ID,
        signature=f"{{{{ {func_name}() }}}}",
        meta={"arg_count": len(args), "call_kind": "function"},
    )
    symbols_out.append(symbol)


def _extract_output(
    node: "tree_sitter.Node", rel_path: str, run_id: str,
    symbols_out: list[Symbol], edges_out: list[Edge], scopes: _Scopes,
) -> None:
    """Extract output directives ({{ ... }}) - specifically function calls."""
    for child in node.children:
        if child.type == "function_call":
            _extract_function_call(child, node, rel_path, run_id, symbols_out, edges_out, scopes)


class _Site(NamedTuple):
    """A macro import or a function call, with the directives open around it
    (``_Scopes.open`` when the walk reached it) and the innermost open
    ``{% embed %}`` (its tag's start byte; None outside every embed)."""

    node: "tree_sitter.Node"
    open: tuple[tuple[str, str], ...]
    embed: Optional[int] = None


@dataclass
class _SiteCollector:
    """What the pass-2 walk collects for ``_macro_call_edges``: the sites and
    the ``{% embed %}`` tags open at the walk's position. Embeds are tracked
    here, not in ``_Scopes``, whose chain every stable_id hashes."""

    sites: list[_Site] = field(default_factory=list)
    embeds: list[int] = field(default_factory=list)

    def see(self, node: "tree_sitter.Node", scopes: "_Scopes") -> None:
        if node.type in _SITE_TYPES:
            self.sites.append(_Site(
                node, tuple(scopes.open), self.embeds[-1] if self.embeds else None,
            ))
        elif node.type == "tag_statement":
            tag = next((c for c in node.children if c.type == "tag"), None)
            word = _get_node_text(tag) if tag is not None else ""
            if word == "embed":
                self.embeds.append(node.start_byte)
            elif word == "endembed" and self.embeds:
                self.embeds.pop()


#: The nodes ``_macro_call_edges`` reads.
_SITE_TYPES = frozenset({"function_call", "import_statement", "from_statement"})


def _extract_twig_symbols(
    node: "tree_sitter.Node", rel_path: str, run_id: str,
    symbols_out: list[Symbol], edges_out: list[Edge], scopes: _Scopes,
    sites: Optional[_SiteCollector] = None,
) -> None:
    """Extract symbols from a syntax tree node, in document order (the order
    ``scopes`` needs to see opening and end tags). ``sites``, when given,
    collects every macro import and function call with its open scopes."""
    if sites is not None:
        sites.see(node, scopes)
    if node.type == "statement_directive":
        _extract_statement(node, rel_path, run_id, symbols_out, edges_out, scopes)
    elif node.type == "output_directive":
        _extract_output(node, rel_path, run_id, symbols_out, edges_out, scopes)

    for child in node.children:
        _extract_twig_symbols(child, rel_path, run_id, symbols_out, edges_out, scopes, sites)


class _Import(NamedTuple):
    """A name a macro import binds: ``{% import src as alias %}`` (``macro``
    None: ``alias.m()`` calls src's ``m``) or ``{% from src import m as alias
    %}`` (``alias()`` calls src's ``m``). ``source`` is ``_self`` or the
    template name as written; ``owner`` the block or macro the import stands
    in, None at the template's top level; ``embed`` the embed it stands in."""

    alias: str
    source: str
    macro: Optional[str]
    owner: Optional[tuple[str, str]]
    embed: Optional[int]


def _owner(open_scopes: tuple[tuple[str, str], ...]) -> Optional[tuple[str, str]]:
    """The innermost open block or macro."""
    return next((s for s in reversed(open_scopes) if s[0] in ("block", "macro")), None)


def _imports_of(site: _Site) -> list[_Import]:
    """The names an ``import_statement`` / ``from_statement`` binds."""
    source = ""
    names: list[str] = []
    alias_next = False
    found: list[_Import] = []
    owner = _owner(site.open)
    for child in site.node.children:
        if child.type == "variable" or child.type in ("string", "interpolated_string"):
            source = source or _get_node_text(child).strip("'\"")
        elif child.type == "keyword":
            alias_next = _get_node_text(child) == "as"
        elif child.type == "name":
            if alias_next and names:
                names[-1] = names[-1].split(" as ")[0] + " as " + _get_node_text(child)
            else:
                names.append(_get_node_text(child))
            alias_next = False
    for entry in names:
        macro, _, alias = entry.partition(" as ")
        if site.node.type == "import_statement":
            found.append(_Import(macro, source, None, owner, site.embed))
        else:
            found.append(_Import(alias or macro, source, macro, owner, site.embed))
    return found


def _macro_call_edges(
    sites: list[_Site], rel_path: str, run_id: str, file_symbols: list[Symbol],
) -> list[Edge]:
    """One ``calls`` edge per macro call (see "Macro calls" in the module
    docstring)."""
    macros: dict[str, list[Symbol]] = {}
    for sym in file_symbols:
        if sym.kind == "macro":
            macros.setdefault(sym.name, []).append(sym)
    imports = [imp for site in sites if site.node.type != "function_call" for imp in _imports_of(site)]
    edges: list[Edge] = []
    for site in sites:
        if site.node.type != "function_call":
            continue
        ident = next((c for c in site.node.children if c.type == "function_identifier"), None)
        if ident is None:
            continue  # pragma: no cover - the grammar requires one
        parts = _get_node_text(ident).split(".")
        qualifier: Optional[str]
        if len(parts) == 2 and parts[0] == "_self":
            # In an embed body, which Twig compiles as a template of its own,
            # ``_self.m()`` is not bound (source ""): unresolved.
            source = "_self" if site.embed is None else ""
            macro, qualifier, mark = parts[1], "_self", resolved_by.QUALIFIED
        elif len(parts) in (1, 2):
            # The import that binds the name here: a block's own import
            # shadows the template's (Twig: "Macros Scoping"); a macro's is
            # read the same way (see "Macro calls" in the module docstring).
            chain = [s for s in site.open if s[0] in ("block", "macro")]
            visible = [
                imp for imp in imports
                if imp.alias == parts[0] and (imp.macro is None) == (len(parts) == 2)
                and (imp.owner is None or imp.owner in chain)
                # An embed body sees only the imports written inside it.
                and imp.embed == site.embed
            ]
            if not visible:
                continue  # a Twig function or a variable's method, not a macro
            depth = max(-1 if imp.owner is None else chain.index(imp.owner) for imp in visible)
            innermost = {
                (imp.source, imp.macro) for imp in visible
                if (-1 if imp.owner is None else chain.index(imp.owner)) == depth
            }
            # Two imports of one alias in one scope: the call is a macro's,
            # which one is not read (source "").
            source, imported = next(iter(innermost)) if len(innermost) == 1 else ("", None)
            macro = parts[1] if len(parts) == 2 else (imported or parts[0])
            qualifier, mark = (parts[0] if len(parts) == 2 else None), resolved_by.IMPORT
        else:
            continue  # ``a.b.c()``: an attribute's method
        line = site.node.start_point[0] + 1
        src = _caller(site.open, line, macros) or make_file_id("twig", rel_path)
        arguments = next((c for c in site.node.children if c.type == "arguments"), None)
        argc = sum(1 for c in arguments.children if c.type == "argument") if arguments else 0
        held = macros.get(macro, []) if source == "_self" else []
        if len(held) == 1:
            edges.append(Edge.create(
                src=src,
                dst=held[0].id,
                edge_type="calls",
                line=line,
                origin=PASS_ID,
                evidence_type="ast_call_direct",
                origin_run_id=run_id,
                resolved_by=mark,
            ))
            continue
        # Another template's macro (its name is resolved by loader paths the
        # source does not state, WI-jukag), or no single macro of the name
        # here: unresolved, with what the site says.
        edges.append(make_unresolved_edge(
            "twig", src, macro, line, PASS_ID, run_id,
            module_hint="" if source in ("_self", "") else source,
            qualifier=qualifier, argument_count=argc,
        ))
    return edges


def _caller(
    open_scopes: tuple[tuple[str, str], ...], line: int, macros: dict[str, list[Symbol]],
) -> Optional["NodeId"]:
    """The macro a call stands in: the innermost open one, by its name and,
    if the file declares the name more than once, the last one declared
    before the call (the walk's position). None outside every macro."""
    name = next((label[len("macro "):] for kind, label in reversed(open_scopes) if kind == "macro"), None)
    if name is None:
        return None
    before = [m for m in macros.get(name, []) if m.span is not None and m.span.start_line <= line]
    return before[-1].id if before else None


class TwigAnalyzer(TreeSitterAnalyzer):
    """Analyzer for Twig template files using TreeSitterAnalyzer base class."""

    lang = "twig"
    file_patterns: ClassVar[list[str]] = ["*.twig", "*.html.twig"]
    # Keeps nothing between files (checked by hypergumbo_core.parallel_parity),
    # so both passes may run in forked workers.
    keeps_no_pass_state = True
    language_pack_name = "twig"

    def extract_symbols_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str, run: "AnalysisRun",
    ) -> FileAnalysis:
        """Extract Twig template symbols and edges from a Twig file.

        Note: the shared walker also collects the ``extends`` / ``includes``
        edges here and serialises them into import_aliases under
        ``__edge_<i>__`` keys, but nothing reads those entries back; the
        emitted edges come from ``extract_edges_from_file`` re-walking the
        AST in Pass 2.
        """
        analysis = FileAnalysis()
        # The shared walker also collects edges; they are not used from here
        # (Pass 2 re-walks the AST, see the docstring).
        edges: list[Edge] = []
        _extract_twig_symbols(
            tree.root_node, rel_path, run.execution_id,
            analysis.symbols, edges, _Scopes(),
        )
        # Two same-name declarations on one line are two symbols with one
        # location id: the later takes its ``@<column>`` (ADR-0036 Ruling 1),
        # before the edge pass reads an id off a symbol.
        distinguish_same_line_ids(analysis.symbols)
        # Serialise the collected edges into import_aliases (unread).
        for i, edge in enumerate(edges):
            analysis.import_aliases[f"__edge_{i}__"] = (
                f"{edge.src}|{edge.dst}|{edge.edge_type}|{edge.line}|"
                f"{edge.origin}|{edge.origin_run_id}|{edge.evidence_type}|{edge.confidence}"
            )
        return analysis

    def extract_edges_from_file(
        self, tree: "tree_sitter.Tree", source: bytes,
        file_path: Path, rel_path: str,
        local_symbols: dict[str, Symbol], global_symbols: dict[str, Symbol],
        run: "AnalysisRun", import_aliases: dict[str, str],
        resolver: "NameResolver",
    ) -> list[Edge]:
        """Re-extract edges from Twig file during Pass 2.

        Since Twig edges don't need cross-file resolution, we simply
        re-extract them from the AST, and resolve the file's macro calls
        against its own macros.
        """
        edges: list[Edge] = []
        symbols: list[Symbol] = []  # discarded
        sites = _SiteCollector()
        _extract_twig_symbols(
            tree.root_node, rel_path, run.execution_id,
            symbols, edges, _Scopes(), sites,
        )
        edges.extend(_macro_call_edges(
            sites.sites, rel_path, run.execution_id, self.file_symbols(local_symbols),
        ))
        return edges


_analyzer = TwigAnalyzer()


@register_analyzer("twig", language_state="no_taxonomy_spec")  # WI-futin
def analyze_twig(repo_root: Path) -> AnalysisResult:
    """Analyze Twig template files in a repository.

    Args:
        repo_root: Path to the repository root

    Returns:
        AnalysisResult containing extracted symbols and edges
    """
    return _analyzer.analyze(repo_root)
