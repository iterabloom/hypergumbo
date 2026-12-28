# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every ``depends_on`` clause checked here is an ENUMERATED producer set (WI-rasal).

``depends_on`` is defined as *"passes whose output this pass reads"* — a
statement about this tree. The easy mistake is to write *"languages where this
concept exists"* — a statement about the world. Both readings produce a
plausible list of language names, so the difference goes unnoticed unless
something checks it (history: WI-jijor).

A list copied from a registry is also only a snapshot, and the registry keeps
moving: ``inherited-calls-linker``'s clause mirrors ``_MRO_WALKERS``, which
grows as MRO walkers are added (INV-fahub).

So these tests derive the producer set rather than restating it. Two gates:

- **Registry drift** — every language in ``_MRO_WALKERS`` must appear in the
  clause, mapped through the analyzer registry (``_MRO_WALKERS`` is keyed on
  ``Symbol.language``, which is a WIDER vocabulary than pass ids: ``typescript``
  is a language value with no pass of its own, since ``js_ts`` registers as
  ``javascript``).
- **Source drift** — the analyzers that actually write the metadata or emit the
  edge type a linker consumes, enumerated from their ASTs. String literals and
  keyword-argument names both count, because a hint key reaches ``Edge.meta``
  either as a dict key or as a kwarg to the shared ``make_unresolved_edge``
  helper; comments and prose do not count, which is why this is an AST walk and
  not a grep. Emitted EDGE TYPES are read with the L3 registry gate's own
  classifier (``producer_coherence.scan_file_emits``), which follows a label
  chosen from data back to its literals (WI-nakur); the sites it cannot follow
  are listed, with a reason each, in ``_UNENUMERABLE_EDGE_TYPE_SITES``.

Each gate is one-directional: it asserts the declaration COVERS the enumerated
producers. A clause may name more (a producer that exists but is not yet
enumerable here), and the exact-value tests below pin what each one currently
says so that widening is a deliberate edit.
"""
from __future__ import annotations

import ast
import importlib
from functools import lru_cache
from pathlib import Path
from typing import Iterable

import pytest

import hypergumbo_core.cli  # linkers register by import side-effect
from hypergumbo_core.analyze.all_analyzers import get_analyzers
from hypergumbo_core.catalog import get_default_catalog
from hypergumbo_core.linkers.inherited_calls import _MRO_WALKERS
from hypergumbo_core.producer_coherence import FileEmits, scan_file_emits

# Every test here runs on ONE xdist worker (smart-test and CI pass
# --dist=loadgroup; see dist_args_for_run in scripts/smart-test). The scans
# below read every analyzer module and are kept per process: the edge-type
# scan alone takes seconds, and handed out test by test it would be repeated
# in every worker.
pytestmark = pytest.mark.xdist_group("test_depends_on_producer_sets")


@lru_cache(maxsize=1)
def _analyzer_modules() -> tuple[tuple[Path, str, tuple[str, ...]], ...]:
    """(module path, module source, pass ids) for every registered analyzer.

    One module may register under several pass ids, and one pass id may be
    served by a module registering several analyzers, so this is a list of
    triples rather than either direction of a dict.
    """
    by_file: dict[str, list[str]] = {}
    for analyzer in get_analyzers():
        module = importlib.import_module(analyzer.module_path)
        path = module.__file__
        assert path is not None
        by_file.setdefault(path, []).append(analyzer.name)
    out = []
    for path, names in sorted(by_file.items()):
        with open(path, encoding="utf-8") as handle:
            out.append((Path(path), handle.read(), tuple(sorted(names))))
    return tuple(out)


def _analyzer_sources() -> tuple[tuple[str, tuple[str, ...]], ...]:
    """(module source, pass ids) for every registered analyzer."""
    return tuple((source, names) for _path, source, names in _analyzer_modules())


#: stable_id helpers whose keyword names are hash inputs, never meta keys.
_IDENTITY_HELPERS: frozenset[str] = frozenset({
    "make_typed_stable_id", "declared_arity_stable_id", "assemble_stable_id",
    "scoped_stable_id", "pass_minted_stable_id",
})


@lru_cache(maxsize=1)
def _analyzer_module_facts() -> tuple[tuple[frozenset[str], frozenset[str], tuple[str, ...]], ...]:
    """(data tokens, called names, pass ids) for every analyzer module.

    One parse and one walk per module, kept for the process: the scanners
    below are each called by several tests with different arguments, and
    parsing and walking every analyzer module on each call would dominate
    their run time.

    *Data tokens* are what :func:`_pass_ids_writing` matches: every string
    constant, and every keyword-argument name except those of the stable_id
    helpers. *Called names* are what :func:`_pass_ids_calling` matches: for
    each call, the function's own name (``f(...)`` or ``x.f(...)``) and, for
    ``x.f(...)`` on a plain name, ``x`` as well.
    """
    out = []
    for source, names in _analyzer_sources():
        tokens: set[str] = set()
        called: set[str] = set()
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                tokens.add(node.value)
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Name):
                called.add(func.id)
            elif isinstance(func, ast.Attribute):
                called.add(func.attr)
                if isinstance(func.value, ast.Name):
                    called.add(func.value.id)
            if not (isinstance(func, ast.Name) and func.id in _IDENTITY_HELPERS):
                tokens.update(keyword.arg for keyword in node.keywords if keyword.arg)
        out.append((frozenset(tokens), frozenset(called), names))
    return tuple(out)


def _pass_ids_writing(*tokens: str) -> set[str]:
    """Analyzer pass ids whose module names any of ``tokens`` as data.

    Data is a string constant or a keyword-argument name (see the module
    docstring), except a keyword of the stable_id helpers
    (:data:`_IDENTITY_HELPERS`): their ``decorators=`` is a hash input that
    writes nothing to ``meta``, so it is no route record a reader can match.
    """
    wanted = set(tokens)
    found: set[str] = set()
    for seen, _called, names in _analyzer_module_facts():
        if seen & wanted:
            found.update(names)
    return found


@lru_cache(maxsize=None)
def _edge_type_emits(path: Path) -> FileEmits:
    """What one analyzer module's ``Edge`` sites emit as ``edge_type``.

    The SAME classifier the L3 registry gate uses
    (:func:`~hypergumbo_core.producer_coherence.scan_file_emits`), not a
    private scan. Counting only a LITERAL ``edge_type="extends"`` keyword
    would miss an analyzer choosing the label from data -- Dart's
    ``edge_type=ref.edge_type`` (the clause a base is written in, carried
    through a dataclass), js_ts's ``edge_type=edge_type`` (a ternary, and a
    tuple splatted into a helper) -- and deleting it from a clause would
    leave this gate green (WI-nakur).
    """
    return scan_file_emits(
        path,
        constructor_names=frozenset({"Edge", "Edge.create"}),
        keyword_arg="edge_type",
        descend_helpers=True,
    )


def _pass_ids_emitting_edge_type(*edge_types: str) -> set[str]:
    """Analyzer pass ids with a producer site whose ``edge_type`` can be one of ``edge_types``.

    Narrower than :func:`_pass_ids_writing` on purpose: ``"extends"`` and
    ``"implements"`` are ordinary English words that appear in prose and in
    unrelated identifiers, so only a value that reaches ``Edge(edge_type=)``
    counts -- whether written there or carried there.
    """
    wanted = set(edge_types)
    found: set[str] = set()
    for path, _source, names in _analyzer_modules():
        if wanted & set(_edge_type_emits(path).values):
            found.update(names)
    return found


def _clause_containing(pass_id: str, literal: str) -> list[str]:
    """The one clause of ``pass_id``'s CNF that names ``literal``."""
    declared = {p.id: p for p in get_default_catalog().passes}
    matches = [c for c in declared[pass_id].depends_on if literal in c]
    assert len(matches) == 1, (
        f"{pass_id} has {len(matches)} clauses naming {literal!r}; "
        "the test can no longer identify which one it is about"
    )
    return matches[0]


def _pass_ids_for_language(language: str) -> list[str]:
    """Every producer of ``language`` (WI-juzig: rust has two)."""
    return [a.name for a in get_analyzers() if language in a.languages]


class TestTheScannerCanReturnBothAnswers:
    """LIVE.md §1.6: a control that cannot fail is not a control."""

    def test_a_token_no_analyzer_writes_is_not_found(self) -> None:
        assert _pass_ids_writing("wi_rasal_token_no_analyzer_writes") == set()

    def test_a_token_analyzers_do_write_is_found(self) -> None:
        assert "python" in _pass_ids_writing("base_classes")

    def test_an_identity_helper_keyword_is_not_a_meta_write(self) -> None:
        """commonlisp passes ``decorators=`` (method qualifiers) only to
        ``declared_arity_stable_id``; it writes no ``meta["decorators"]``."""
        assert "commonlisp" not in _pass_ids_writing("decorators")

    def test_edge_type_scan_ignores_the_word_outside_the_argument(self) -> None:
        """``includes`` appears in prose in most analyzers and as an
        ``edge_type`` in only a few; only the argument position counts."""
        emitters = _pass_ids_emitting_edge_type("includes")
        assert emitters
        assert "python" not in emitters

    def test_edge_type_scan_sees_a_label_chosen_from_data(self) -> None:
        """Neither analyzer writes ``edge_type="extends"`` (WI-nakur).

        Dart picks extends / implements / includes from the clause a base is
        written in and emits ``edge_type=ref.edge_type`` off a dataclass;
        js_ts emits ``edge_type=edge_type`` from a ternary and from a tuple a
        helper returns and the caller splats. A literal-only scan finds
        neither, so deleting either from type-hierarchy-linker's clause would
        leave ``test_every_direct_analyzer_emitter_is_declared`` green.
        """
        emitters = _pass_ids_emitting_edge_type("extends", "implements")
        assert "dart" in emitters
        assert "javascript" in emitters

    def test_a_data_driven_scan_still_answers_no(self) -> None:
        """The control on the data-driven scan: a value no producer can carry
        is absent, so the scan does not degrade to "every analyzer"."""
        assert _pass_ids_emitting_edge_type("wi_nakur_no_such_edge_type") == set()
        assert "dart" not in _pass_ids_emitting_edge_type("defines_target")


# Analyzer ``Edge`` sites whose ``edge_type`` the shared classifier cannot
# enumerate, each with the reason it cannot introduce a value of its own.
# Keyed by (module file name, value source) so line drift does not break it.
# The test below asserts EQUALITY: a new unenumerable site fails until it is
# either made enumerable or justified here, and a justified site that became
# enumerable must be removed. Without it the producer-set gates above are
# vacuously green for exactly the producers they cannot read (WI-nakur).
_UNENUMERABLE_EDGE_TYPE_SITES: dict[tuple[str, str], str] = {
    ("yaml_ansible.py", "edge.edge_type"): (
        "Jinja fan-out copies an edge this analyzer already emitted; the loop "
        "skips every edge whose type is not \"imports\" first, so the copy is "
        "always \"imports\". Statement-level narrowing is not modelled."
    ),
}


class TestEveryAnalyzerEdgeTypeSiteIsEnumerable:
    """The producer-set scan must say where it is blind, not be silent there."""

    def test_unenumerable_sites_are_exactly_the_acknowledged_ones(self) -> None:
        found = {
            (path.name, source)
            for path, _source, _names in _analyzer_modules()
            for _line, source in _edge_type_emits(path).unresolved
        }
        assert found == set(_UNENUMERABLE_EDGE_TYPE_SITES)


class TestInheritedCallsDeclaresItsWalkers:
    """The clause covers every ``_MRO_WALKERS`` language, checked against the registry."""

    def test_every_registered_mro_walker_language_is_declared(self) -> None:
        clause = _clause_containing("inherited-calls-linker", "java")
        missing = sorted(
            f"{language}:{pid}"
            for language in _MRO_WALKERS
            for pid in _pass_ids_for_language(language)
            if pid not in clause
        )
        assert missing == [], (
            f"_MRO_WALKERS registers walkers for {missing} and "
            "inherited-calls-linker's depends_on does not name them — the "
            "declaration has drifted from the registry it says it mirrors"
        )

    def test_every_site_2_and_site_3_hint_producer_is_declared(self) -> None:
        """Sites 2 and 3 emit WITHOUT a walker: step 1 resolves the method
        directly on the inferred type, so a language that stamps only the hint
        still makes this linker produce edges."""
        clause = _clause_containing("inherited-calls-linker", "java")
        producers = _pass_ids_writing(
            "receiver_type_hint", "inherited_field_receiver",
        )
        assert sorted(producers - set(clause)) == []

    def test_every_analyzer_that_hands_over_an_import_table_is_declared(self) -> None:
        """ADR-0064: a bare call or a construction is bound through the
        caller's file's table, with no hint and no walker. An analyzer that
        builds an ``ImportScope`` can therefore make this linker emit. (The
        constructor call is what every adopter has in common: some return the
        tables as a keyword argument, some assign the attribute.)"""
        clause = _clause_containing("inherited-calls-linker", "java")
        adopters = _pass_ids_calling("ImportScope")
        assert {"csharp", "javascript", "rust", "perl"} <= adopters
        assert sorted(adopters - set(clause)) == []

    def test_the_clause_is_exactly_this(self) -> None:
        assert _clause_containing("inherited-calls-linker", "java") == [
            "c", "clojure", "cpp", "csharp", "d", "dart", "elixir", "erlang", "go",
            "groovy", "java", "javascript", "kotlin", "lua", "objc", "ocaml",
            "perl", "php", "python", "qml", "r", "ruby", "rust",
            "rust_analyzer",  # WI-juzig: rust's second producer
            "scala",
            "scip_go",  # go's second producer
            "scip_java",  # java's and kotlin's second producer
            "scip_python",  # WI-nanom: python's second producer
            "scip_typescript",  # javascript's and typescript's second producer
            "swift",
        ]

    def test_the_inheritance_linker_conjunct_is_gone(self) -> None:
        """No ``inheritance-linker`` conjunct: the dependency is false, since
        Site-2 step 1 binds a method the type itself declares with no
        inheritance edges in the graph at all. The ordering fact (priority 18, after
        inheritance's 15) is carried by ``priority``, not by this axis."""
        declared = {p.id: p for p in get_default_catalog().passes}
        clauses = declared["inherited-calls-linker"].depends_on
        assert ["inheritance-linker"] not in clauses
        assert len(clauses) == 1


class TestInheritanceDeclaresItsMetadataProducers:
    """The linker reads two Symbol.meta keys and nothing else."""

    def test_every_base_classes_and_included_modules_producer_is_declared(
        self,
    ) -> None:
        clause = _clause_containing("inheritance-linker", "java")
        producers = _pass_ids_writing("base_classes", "included_modules")
        assert sorted(producers - set(clause)) == []

    def test_the_clause_is_exactly_this(self) -> None:
        assert _clause_containing("inheritance-linker", "java") == [
            "apex", "cpp", "csharp", "go", "groovy", "haskell", "java",
            "javascript", "kotlin", "lua", "objc", "php", "python", "ruby",
            "scala",
            "swift",
            "xpidl",
        ]

    def test_rust_dart_and_elixir_are_no_longer_declared(self) -> None:
        """None of these supplies what this linker reads. ``rust`` emits
        ``implements`` EDGES directly — which feeds ``type-hierarchy-linker``,
        not this linker, and it is declared there. ``dart`` and ``elixir``
        write neither metadata key."""
        clause = _clause_containing("inheritance-linker", "java")
        assert [x for x in ("rust", "dart", "elixir") if x in clause] == []


class TestTypeHierarchyDeclaresItsEdgeSources:
    """The linker indexes extends/implements EDGES, not language constructs."""

    def test_the_language_agnostic_producer_is_declared(self) -> None:
        clause = _clause_containing("type-hierarchy-linker", "inheritance-linker")
        assert "inheritance-linker" in clause

    def test_every_direct_analyzer_emitter_is_declared(self) -> None:
        clause = _clause_containing("type-hierarchy-linker", "inheritance-linker")
        producers = _pass_ids_emitting_edge_type("extends", "implements")
        assert sorted(producers - set(clause)) == []

    def test_the_clause_is_exactly_this(self) -> None:
        assert _clause_containing("type-hierarchy-linker", "inheritance-linker") == [
            "inheritance-linker", "blade", "dart", "elixir", "haskell", "java",
            "javascript", "kotlin", "python", "ruby", "rust", "rust_analyzer",
            "scip_go", "scip_java", "scip_python", "scip_typescript", "twig", "vhdl",
            "webidl",
        ]

    def test_kotlin_is_declared_because_it_emits_both_labels(self) -> None:
        """``kotlin`` writes ``edge_type`` from a function-local ternary,
        which a literal-only scan would not count (WI-nakur)."""
        assert "kotlin" in _pass_ids_emitting_edge_type("extends")
        assert "kotlin" in _pass_ids_emitting_edge_type("implements")


class TestBuildTargetDeclaresItsManifestProducers:
    def test_every_defines_target_producer_is_declared(self) -> None:
        clause = _clause_containing("build-target-linker", "toml")
        producers = _pass_ids_emitting_edge_type("defines_target")
        assert sorted(producers - set(clause)) == []

    def test_the_clause_is_exactly_this(self) -> None:
        assert _clause_containing("build-target-linker", "toml") == [
            "json", "manifest_targets", "toml", "xml",
        ]

    def test_the_entry_point_conjunct_is_gone(self) -> None:
        """No entry-point conjunct. The linker matches a function or method
        symbol literally named ``main`` (or the manifest's
        ``target_function``), which every analyzer that emits functions can
        supply — so the honest enumeration is every such analyzer and a
        narrow one is false. A conjunct satisfied by everything states nothing
        the empty list does not."""
        declared = {p.id: p for p in get_default_catalog().passes}
        clauses = declared["build-target-linker"].depends_on
        assert clauses == [["json", "manifest_targets", "toml", "xml"]]


class TestDatabaseQueryWasNotRepaired:
    """The ``sql`` conjunct is correct even where the falsification detector flags it.

    A run whose output is nodes and ZERO edges — the linker minting one query
    symbol per SQL string scraped from a host file, with no ``kind="table"``
    dst to link it to — is not a falsification of the clause. ``sql`` is the
    only analyzer that emits that kind, so the declaration is right. Pinned
    here so the clause is not "tidied" away.
    """

    def test_the_sql_conjunct_is_still_declared(self) -> None:
        declared = {p.id: p for p in get_default_catalog().passes}
        assert ["sql"] in declared["database-query-linker"].depends_on


def _flatten(clauses: Iterable[Iterable[str]]) -> set[str]:
    return {literal for clause in clauses for literal in clause}


class TestEveryRepairedLiteralResolves:
    """A clause must not introduce a literal that names no pass.

    ``_MRO_WALKERS`` is keyed on ``Symbol.language``, which includes
    ``typescript`` — a language with no pass of its own. Deriving the clause
    from the walker keys without mapping through the registry would
    declare a dependency on a pass that does not exist, and
    ``validate_pass_name_resolution`` has no production call site to catch it.
    """

    def test_no_repaired_clause_names_an_unknown_pass(self) -> None:
        catalog = get_default_catalog()
        known = {p.id for p in catalog.passes}
        declared = {p.id: p for p in catalog.passes}
        repaired = (
            "inherited-calls-linker", "inheritance-linker",
            "type-hierarchy-linker", "build-target-linker",
        )
        unknown = sorted(
            _flatten(
                clause
                for pass_id in repaired
                for clause in declared[pass_id].depends_on
            )
            - known
        )
        assert unknown == []


class TestDatabaseQueryDeclaresOnlyItsDestinationSupplier:
    """A linker that OPENS THE FILES ITSELF depends on no host analyzer, and
    saying otherwise is the too-wide shape falsification cannot see (WI-ditir).

    A conjunct of host languages the linker merely scans names neither a pass
    whose output it reads nor, for most of them, a file it opens. Too wide is
    the FALSE-ALL-CLEAR direction here: a clause is an inner-OR, so any one
    member satisfies it, and never-scanned languages keep it satisfiable on
    repos where the linker cannot have read anything.
    ``find_falsified_dependencies`` is backward-looking and can only catch a
    clause that is too NARROW, so it cannot report this.

    The clause follows the ``graphql-linker`` precedent (WI-dinum) -- name
    what supplies the edge DESTINATION, not where the source pattern was
    found. Here that is ``sql``, whose ``kind="table"`` symbols are
    the only pass output this linker consumes; the query side it reads off disk
    itself, through ``_find_source_files``.

    NOT DONE HERE, deliberately: recording the scan capability on
    ``activation``. ``LinkerActivation`` has no file-shape field, so that is a
    core-dataclass change with its own axis-declaration obligations, and it
    remains residual.
    """

    def test_the_clause_is_exactly_this(self) -> None:
        declared = {p.id: p for p in get_default_catalog().passes}
        assert declared["database-query-linker"].depends_on == [["sql"]]

    def test_the_host_language_conjunct_is_gone(self) -> None:
        declared = {p.id: p for p in get_default_catalog().passes}
        clauses = declared["database-query-linker"].depends_on
        assert len(clauses) == 1
        assert [c for c in clauses if "python" in c] == []

    def test_the_linker_opens_source_files_itself(self, tmp_path: Path) -> None:
        """The justification, derived rather than asserted: the linker finds its
        own files on disk, so the query side arrives from disk and not from a
        host analyzer's output. Checked by running its finder over files no
        analyzer has seen -- not by matching its glob literals, which for
        JS/TS come from ``taxonomy.extension_globs`` (WI-hizon)."""
        from hypergumbo_core.linkers.database_query import _find_source_files
        from hypergumbo_core.taxonomy import JS_TS_LANGUAGES, extension_suffixes

        suffixes = {".py", ".java", *extension_suffixes(*JS_TS_LANGUAGES)}
        for suffix in suffixes:
            (tmp_path / f"q{suffix}").write_text("")
        assert {p.suffix for p in _find_source_files(tmp_path)} == suffixes

    def test_sql_still_supplies_the_destination(self) -> None:
        """The control: the clause still names ``sql`` — dropping the wrong
        conjunct would leave the linker declaring no producer for its edge
        destination."""
        declared = {p.id: p for p in get_default_catalog().passes}
        known = {p.id for p in get_default_catalog().passes}
        assert "sql" in known
        assert ["sql"] in declared["database-query-linker"].depends_on


class TestMessageQueueDeclaresNothingBecauseItConsumesNothing:
    """``message-queue-linker`` consumes no pass output, so it declares none.

    Same family as database-query-linker (WI-ditir; WI-zujan). Its wrapper is

        result = link_message_queues(ctx.repo_root)

    and ``link_message_queues(root: Path)`` takes the repository root and
    nothing else. It reads no ``ctx.symbols``, no ``ctx.edges``, and no pass
    output of any kind; it scans four globs itself and MINTS BOTH ENDS of every
    edge it emits (its result carries ``symbols`` as well as ``edges``). So no
    pass supplies its destination either, and the honest declaration is the
    empty CNF — the registry's documented default.

    "Kafka/RabbitMQ/SQS/Redis pub-sub clients exist across all common backend
    languages" is a statement about THE WORLD, where ``depends_on`` is defined
    as the passes whose OUTPUT this pass reads. Both readings produce a
    plausible list of language names (the WI-rasal diagnosis).

    This is a stricter case than database-query-linker, which genuinely
    consumes ``sql``'s ``kind="table"`` symbols and keeps ``[["sql"]]``. Here
    there is nothing to keep.
    """

    def test_the_clause_is_gone_entirely(self) -> None:
        declared = {p.id: p for p in get_default_catalog().passes}
        assert declared["message-queue-linker"].depends_on == []

    def test_no_host_language_is_declared(self) -> None:
        declared = {p.id: p for p in get_default_catalog().passes}
        flat = _flatten(declared["message-queue-linker"].depends_on)
        assert sorted(flat & {"python", "javascript", "ruby", "java", "go"}) == []

    def test_the_wrapper_passes_only_the_repo_root(self) -> None:
        """The justification, derived from the source rather than asserted: the
        linker's entry point takes one parameter and it is the root."""
        import inspect

        from hypergumbo_core.linkers.message_queue import link_message_queues

        params = list(inspect.signature(link_message_queues).parameters)
        assert params == ["root"]

    def test_the_control_can_fail(self) -> None:
        """A linker that DOES consume a pass still declares it — so an empty
        clause here is a finding about this linker, not about the assertion."""
        declared = {p.id: p for p in get_default_catalog().passes}
        assert declared["database-query-linker"].depends_on == [["sql"]]


class TestGraphqlResolverDeclaresItsSchemaSuppliers:
    """``graphql-resolver-linker`` declares its schema suppliers, not host languages.

    The sibling of ``graphql-linker`` (WI-dinum; WI-zujan). Its only read of pass output is ``_get_graphql_schema_symbols``, which
    filters ``ctx.symbols`` on ``language == "graphql"`` and
    ``kind in ("type", "field", "interface")`` — and nothing else. The RESOLVER
    side, which is where those five host languages would matter, is read off
    disk by ``link_graphql_resolvers(ctx.repo_root, schema_symbols)``.

    Of the two readings, "resolvers live in the language hosting the GraphQL
    server" is a statement about the world; "Schema docs via the graphql
    analyzer carry the type/field targets" is the actual dependency.

    BOTH suppliers are declared, not just the analyzer. ``graphql-sdl-linker``
    emits ``kind == "field"`` symbols at ``language="graphql"`` from SDL
    embedded in a ``gql`` template, and ``_get_graphql_schema_field_symbols``
    records that "the GraphQL analyzer has never emitted this kind". So a
    ``field`` target can come from either, which is the same pair
    ``graphql-linker`` declares (WI-dinum).
    """

    def test_the_clause_is_exactly_this(self) -> None:
        declared = {p.id: p for p in get_default_catalog().passes}
        assert declared["graphql-resolver-linker"].depends_on == [
            ["graphql", "graphql-sdl-linker"]
        ]

    def test_the_host_languages_are_gone(self) -> None:
        declared = {p.id: p for p in get_default_catalog().passes}
        flat = _flatten(declared["graphql-resolver-linker"].depends_on)
        assert sorted(flat & {"javascript", "python", "java", "ruby", "go"}) == []

    def test_it_matches_the_sibling_wi_dinum_already_repaired(self) -> None:
        """Both halves of the GraphQL pair name the same suppliers, which
        is the point: they consume the same schema symbols."""
        declared = {p.id: p for p in get_default_catalog().passes}
        assert (
            declared["graphql-resolver-linker"].depends_on
            == declared["graphql-linker"].depends_on
        )

    def test_both_declared_suppliers_are_real_passes(self) -> None:
        known = {p.id for p in get_default_catalog().passes}
        assert {"graphql", "graphql-sdl-linker"} <= known


# ---------------------------------------------------------------------------
# Linkers whose clause is derived by reading what the linker consumes
# (WI-zujan). Each names the passes that supply the records the linker READS,
# not the languages where its own disk scan finds the other end (the WI-dinum
# shape).
# ---------------------------------------------------------------------------


def _pass_ids_calling(*callee_names: str) -> set[str]:
    """Analyzer pass ids whose module CALLS any of ``callee_names``.

    For producers that reach a record through a helper — ``make_route_symbol``
    writes ``route_path`` for its callers, so a literal scan of the caller's own
    source misses them — or construct a record type (``UsageContext``).
    """
    wanted = set(callee_names)
    found: set[str] = set()
    for _seen, called, names in _analyzer_module_facts():
        if called & wanted:
            found.update(names)
    return found


def _declared(pass_id: str) -> list[list[str]]:
    declared = {p.id: p for p in get_default_catalog().passes}
    return declared[pass_id].depends_on


class TestZujanScannerControls:
    def test_the_call_scanner_finds_a_known_caller_and_not_a_fiction(self) -> None:
        assert "python" in _pass_ids_calling("make_route_symbol")
        assert _pass_ids_calling("wi_zujan_no_such_callee") == set()


class TestHttpDeclaresItsRouteProducers:
    """http-linker reads exactly one thing from the graph: path-bearing route
    records, its edge DESTINATION (``_get_route_symbols`` -> ``route_of``). The
    client side comes off disk, which is why ``elm`` (scanned for client calls,
    never a route producer) is not declared and ``play-routes`` (the Play
    route producer) is.

    ``route_of`` has two arms and both collapse to the HOST analyzer: the marker
    arm's records are minted by an analyzer via ``make_route_symbol``; the
    concept arm's are the framework-YAML enrichment of a host analyzer's record,
    matched on ``decorators``/``annotations`` meta or on a ``UsageContext``.
    The enrichment is not a pass (it records no AnalysisRun), and its framework
    gating is an activation fact, not a dependency.
    """

    def test_every_route_record_producer_is_declared(self) -> None:
        (clause,) = _declared("http-linker")
        producers = (
            _pass_ids_calling("make_route_symbol", "UsageContext")
            | _pass_ids_writing("decorators", "annotations")
        )
        assert sorted(producers - set(clause)) == []

    def test_the_clause_is_exactly_this(self) -> None:
        assert _declared("http-linker") == [[
            "clojure", "csharp", "elixir", "fsharp", "go", "groovy", "java",
            "javascript", "kotlin", "php", "play-routes", "python", "r", "ruby",
            "rust", "scala", "swift",
        ]]

    def test_elm_is_no_longer_declared(self) -> None:
        """The linker scans ``.elm`` files for CLIENT calls; no elm pass emits
        a route record, so a clause naming it would be satisfied on an
        Elm-only repo where nothing can be matched."""
        (clause,) = _declared("http-linker")
        assert "elm" not in clause


class TestCryptoFlowDeclaresItsFileListProducers:
    """crypto-flow-linker has no glob of its own: every file it scans comes from
    ``ctx.symbols`` filtered to ``_CRYPTO_LANGUAGES``, so the passes emitting
    symbols in those languages are a STRUCTURAL requirement — without them the
    file list is empty and the linker returns nothing. Both edge ends are
    minted, which is why this is not an empty clause."""

    def test_the_clause_is_every_producer_of_a_scanned_language(self) -> None:
        from hypergumbo_core.linkers.crypto_flow import _CRYPTO_LANGUAGES

        producers = sorted({
            pid for language in _CRYPTO_LANGUAGES
            for pid in _pass_ids_for_language(language)
        })
        assert _declared("crypto-flow-linker") == [producers]

    def test_the_clause_is_exactly_this(self) -> None:
        assert _declared("crypto-flow-linker") == [["javascript", "rust", "rust_analyzer", "scip_typescript"]]


class TestPythonOnlyLinkersDeclarePython:
    """Both scan ``**/*.py`` only and read records only a Python producer
    writes."""

    def test_subprocess_names_both_python_producers(self) -> None:
        """Destinations: ``concept=command`` (written onto the ``python``
        analyzer's decorators/base_classes by enrichment), argparse handlers
        (resolvable on ``scip_python`` records too), ``fire.Fire`` methods."""
        assert _declared("subprocess-linker") == [
            sorted(_pass_ids_for_language("python")),
        ]

    def test_orm_names_the_python_analyzer_only(self) -> None:
        """Destinations are ``concept=model`` symbols, matched on
        ``base_classes`` — which ``scip_python`` never writes — so it alone
        cannot produce an edge."""
        producers = set(_pass_ids_for_language("python")) & _pass_ids_writing(
            "base_classes",
        )
        assert _declared("orm-linker") == [sorted(producers)]
        assert _declared("orm-linker") == [["python"]]


class TestSelfScanningLinkersDeclareNothing:
    """Both mint the records their edges join and read no pass output that
    their core edges need. The WI-dilab allowance requires the fixed phrase."""

    def test_event_sourcing_is_empty(self) -> None:
        assert _declared("event-sourcing-linker") == []

    def test_grpc_is_empty(self) -> None:
        assert _declared("grpc-linker") == []
