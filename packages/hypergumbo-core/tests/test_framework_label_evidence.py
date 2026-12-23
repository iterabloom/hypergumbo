# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/framework_evidence.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/framework_patterns.py
"""A framework label needs the framework's language and an import or declared
dependency reaching the symbol's file.

The faults: on a monorepo, C++ classes deriving from their own ``Task``,
``Base``, ``Resource`` or ``Schema`` were labelled Celery, Pyramid and Flask
because a Python tool declared those frameworks; and a compiler's own
``ast.py`` (``class Schema(Node)``, ``class Field(Node)``) was labelled a
GraphQL schema because graphene's ``^(Node|...)$`` row matched its base class
and a vendored requirements file declared graphene.
"""

from __future__ import annotations

from typing import Any

import pytest

from hypergumbo_core.framework_evidence import (
    ImportEvidence,
    language_family,
    unit_of,
)
from hypergumbo_core.framework_patterns import (
    FrameworkPatternDef,
    Pattern,
    UsagePatternSpec,
    clear_pattern_cache,
    enrich_symbols,
    load_framework_patterns,
    match_patterns,
)
from hypergumbo_core.ir import Edge, Span, Symbol, UsageContext


def _class(language: str, path: str, name: str, **meta: Any) -> Symbol:
    return Symbol(
        id=f"{language}:{path}:1-9:{name}:class", name=name, kind="class",
        language=language, path=path, span=Span(1, 9, 0, 0), meta=dict(meta),
    )


def _func(language: str, path: str, name: str, **meta: Any) -> Symbol:
    return Symbol(
        id=f"{language}:{path}:1-9:{name}:function", name=name, kind="function",
        language=language, path=path, span=Span(1, 9, 0, 0), meta=dict(meta),
    )


def _file(language: str, path: str) -> Symbol:
    return Symbol(
        id=f"{language}:{path}:1-1:file:file", name="file", kind="file",
        language=language, path=path, span=Span(1, 1, 0, 0), meta={},
    )


def _imports(src: Symbol, language: str, target: str, name: str = "x") -> Edge:
    """``src``'s file imports ``target``: a module, or a repository file's
    path (the analyzer resolved the import to a symbol of that file)."""
    return Edge.create(
        src=src.id, dst=f"{language}:{target}:0-0:{name}:external_symbol",
        edge_type="imports", line=1, origin=language, origin_run_id="run:t",
    )


def _labels(symbol: Symbol) -> set[tuple[str, str]]:
    return {
        (c.get("framework", ""), c["concept"])
        for c in (symbol.meta or {}).get("concepts", [])
        if c.get("framework")
    }


@pytest.fixture(autouse=True)
def _fresh_patterns() -> None:
    clear_pattern_cache()


# ---------------------------------------------------------------------------
# 1. The language
# ---------------------------------------------------------------------------


class TestLanguage:
    def test_a_cpp_class_is_not_a_celery_task(self) -> None:
        celery = load_framework_patterns("celery")
        assert celery is not None
        cpp = _class("cpp", "src/engine/task.h", "Compile", base_classes=["Task"])
        assert match_patterns(cpp, [celery]) == []

    def test_a_python_class_is(self) -> None:
        celery = load_framework_patterns("celery")
        assert celery is not None
        py = _class("python", "tasks.py", "Compile", base_classes=["Task"])
        assert [m["concept"] for m in match_patterns(py, [celery])] == ["task"]

    @pytest.mark.parametrize("language", ["javascript", "typescript", "vue", "svelte"])
    def test_the_javascript_family_is_one(self, language: str) -> None:
        nestjs = load_framework_patterns("nestjs")
        assert nestjs is not None and nestjs.language == "javascript"
        sym = _class(language, "src/app.ts", "AppController",
                     decorators=[{"name": "Controller", "args": []}])
        assert match_patterns(sym, [nestjs])

    @pytest.mark.parametrize("language", ["java", "kotlin", "scala", "groovy"])
    def test_the_jvm_family_is_one(self, language: str) -> None:
        spring = load_framework_patterns("spring-boot")
        assert spring is not None and spring.language == "java"
        sym = _class(language, "src/Hello.kt", "Hello",
                     decorators=[{"name": "RestController", "args": []}])
        assert match_patterns(sym, [spring])

    def test_c_and_cpp_are_one(self) -> None:
        assert language_family("cpp") == language_family("c")

    @pytest.mark.parametrize("value", ["multi", "unknown", "", None, [], 3])
    def test_a_file_that_names_no_language_admits_every_one(self, value: Any) -> None:
        assert language_family(value) is None

    def test_a_list_widens_each_name(self) -> None:
        assert language_family(["python", "kotlin"]) == frozenset(
            {"python", "java", "kotlin", "scala", "groovy"},
        )

    def test_the_convention_files_still_match_every_language(self) -> None:
        main = load_framework_patterns("main-functions")
        assert main is not None and main.languages is None
        sym = _func("c", "main.c", "main")
        assert any(m["concept"] == "main_function" for m in match_patterns(sym, [main]))

    def test_a_symbol_without_a_language_takes_no_framework_label(self) -> None:
        celery = load_framework_patterns("celery")
        assert celery is not None
        sym = _class("python", "tasks.py", "T", base_classes=["Task"])
        sym.language = ""
        assert match_patterns(sym, [celery]) == []


# ---------------------------------------------------------------------------
# 2. The import, per file
# ---------------------------------------------------------------------------


class TestPerFileImport:
    def test_a_class_whose_file_imports_nothing_is_not_a_graphql_schema(self) -> None:
        schema = _class("python", "compiler/ast.py", "Schema", base_classes=["Node"])
        enrich_symbols([schema, _file("python", "compiler/ast.py")], {"graphql-python"},
                       edges=[])
        assert _labels(schema) == set()

    def test_the_same_class_importing_graphene_is(self) -> None:
        schema = _class("python", "api/schema.py", "Schema", base_classes=["Node"])
        f = _file("python", "api/schema.py")
        enrich_symbols([schema, f], {"graphql-python"},
                       edges=[_imports(f, "python", "graphene", "relay")])
        assert ("graphql-python", "graphql_schema") in _labels(schema)

    def test_an_import_in_another_language_does_not_count(self) -> None:
        schema = _class("python", "api/schema.py", "Schema", base_classes=["Node"])
        f = _file("python", "api/schema.py")
        enrich_symbols([schema, f], {"graphql-python"},
                       edges=[_imports(f, "ruby", "graphene")])
        assert _labels(schema) == set()

    def test_one_tool_using_celery_labels_only_its_own_files(self) -> None:
        worker = _func("python", "tools/q/worker.py", "add",
                       decorators=[{"name": "app.task", "args": []}])
        worker_file = _file("python", "tools/q/worker.py")
        other = _class("python", "compiler/passes.py", "Lower", base_classes=["Task"])
        enrich_symbols(
            [worker, worker_file, other, _file("python", "compiler/passes.py")],
            {"celery"}, edges=[_imports(worker_file, "python", "celery", "Celery")],
        )
        assert ("celery", "task") in _labels(worker)
        assert _labels(other) == set()

    def test_a_local_module_that_imports_the_framework_carries_it(self) -> None:
        """``from .app import celery, Task`` then ``@celery.task`` and
        ``class Heavy(Task)``."""
        app = _file("python", "proj/app.py")
        tasks = _file("python", "proj/tasks.py")
        celery_var = Symbol(
            id="python:proj/app.py:3-3:celery:variable", name="celery", kind="variable",
            language="python", path="proj/app.py", span=Span(3, 3, 0, 0), meta={},
        )
        work = _func("python", "proj/tasks.py", "work",
                     decorators=[{"name": "celery.task", "args": []}])
        heavy = _class("python", "proj/tasks.py", "Heavy", base_classes=["Task"])
        resolved = Edge.create(src=tasks.id, dst=celery_var.id, edge_type="imports",
                               line=1, origin="python", origin_run_id="run:t")
        enrich_symbols(
            [app, tasks, celery_var, work, heavy], {"celery"},
            edges=[_imports(app, "python", "celery", "Celery"), resolved,
                   _imports(tasks, "python", "proj/app.py", "Task")],
        )
        assert ("celery", "task") in _labels(work)
        assert ("celery", "task") in _labels(heavy)

    def test_a_dotted_import_names_the_one_file_it_ends_with(self) -> None:
        """``from pkg.compat import Task`` with ``proj/pkg/compat.py``
        re-exporting ``app.py``'s, two hops."""
        app = _file("python", "proj/pkg/app.py")
        compat = _file("python", "proj/pkg/compat.py")
        jobs = _file("python", "proj/pkg/jobs.py")
        job = _class("python", "proj/pkg/jobs.py", "Job", base_classes=["Task"])
        enrich_symbols(
            [app, compat, jobs, job], {"celery"},
            edges=[
                _imports(app, "python", "celery", "Task"),
                _imports(compat, "python", "proj/pkg/app.py", "Task"),
                _imports(jobs, "python", "pkg.compat", "Task"),
            ],
        )
        assert ("celery", "task") in _labels(job)

    def test_a_python_chain_follows_the_name_the_label_rests_on(self) -> None:
        """``from .util import helper``, util importing celery, says nothing
        of the file's own ``class Task`` and its subclass: the chain runs
        through the import of the matched name only."""
        util = _file("python", "p/util.py")
        jobs = _file("python", "p/jobs.py")
        job = _class("python", "p/jobs.py", "Job", base_classes=["Task"])
        enrich_symbols(
            [util, jobs, job], {"celery"},
            edges=[_imports(util, "python", "celery", "Celery"),
                   _imports(jobs, "python", "p/util.py", "helper")],
        )
        assert _labels(job) == set()

    def test_a_python_row_that_matched_no_name_takes_no_chain(self) -> None:
        """A label whose row matched no name of the file (a symbol's own
        name, its kind) has no import to follow: the file must import the
        framework itself."""
        from hypergumbo_core.framework_patterns import _LabelGate

        app = _file("python", "p/app.py")
        jobs = _file("python", "p/jobs.py")
        gate = _LabelGate(
            [load_framework_patterns("celery")], [app, jobs],
            [_imports(app, "python", "celery", "Celery"),
             _imports(jobs, "python", "p/app.py", "celery")],
        )
        named = {"framework": "celery", "concept": "task", "matched_decorator": "celery.task"}
        unnamed = {"framework": "celery", "concept": "task", "matched_symbol_name": "run"}
        assert gate.admits(named, "p/jobs.py", "python")
        assert not gate.admits(unnamed, "p/jobs.py", "python")

    def test_a_python_method_follows_its_class_base(self) -> None:
        """A graphene resolver whose class's ``ObjectType`` comes from the
        repository's own ``schema_base`` module, which imports graphene."""
        base = _file("python", "api/schema_base.py")
        schema = _file("python", "api/schema.py")
        resolver = Symbol(
            id="python:api/schema.py:3-9:Query.resolve_hello:method",
            name="Query.resolve_hello", kind="method", language="python",
            path="api/schema.py", span=Span(3, 9, 0, 0),
            meta={"parent_base_classes": ["ObjectType"]},
        )
        enrich_symbols(
            [base, schema, resolver], {"graphql-python"},
            edges=[_imports(base, "python", "graphene", "ObjectType"),
                   _imports(schema, "python", "api/schema_base.py", "ObjectType")],
        )
        assert ("graphql-python", "graphql_resolver") in _labels(resolver)

    def test_a_python_usage_row_follows_the_callee(self) -> None:
        """``from .web import router`` then ``router.add_api_route('/x',
        view_func=handler)`` in a file that imports no web framework: the
        callee's root is the name followed."""
        web = _file("python", "p/web.py")
        routes = _file("python", "p/routes.py")
        handler = _func("python", "p/routes.py", "items")
        ctx = UsageContext.create(
            kind="call", context_name="router.add_api_route", position="view_func",
            path="p/routes.py", span=Span(3, 3, 0, 9), symbol_ref=handler.id,
            metadata={"args": ["/x"]},
        )
        edges = [_imports(web, "python", "fastapi", "APIRouter"),
                 _imports(routes, "python", "p/web.py", "router")]
        enrich_symbols([web, routes, handler], {"fastapi"}, usage_contexts=[ctx],
                       edges=edges)
        followed = _labels(handler)
        clear_pattern_cache()
        handler.meta = {}
        enrich_symbols([web, routes, handler], {"fastapi"}, usage_contexts=[ctx],
                       edges=edges[:1] + [_imports(routes, "python", "p/web.py", "db")])
        assert followed and _labels(handler) == set()

    def test_a_javascript_chain_follows_the_module(self) -> None:
        """JavaScript import edges name the module, not the names: a file
        importing ``./app``, which imports express, reaches express."""
        app = _file("javascript", "src/app.js")
        routes = _file("javascript", "src/routes.js")
        handler = _func("javascript", "src/routes.js", "list")
        ctx = UsageContext.create(
            kind="call", context_name="router.get", position="args[last]",
            path="src/routes.js", span=Span(3, 3, 0, 9), symbol_ref=handler.id,
            metadata={"args": ["/x"]},
        )
        enrich_symbols(
            [app, routes, handler], {"express"}, usage_contexts=[ctx],
            edges=[_imports(app, "javascript", "express", "module"),
                   _imports(routes, "javascript", "./app", "module")],
        )
        assert any(fw == "express" for fw, _c in _labels(handler))

    def test_a_chain_longer_than_two_hops_is_not_evidence(self) -> None:
        files = [_file("python", f"p/m{i}.py") for i in range(4)]
        job = _class("python", "p/m3.py", "Job", base_classes=["Task"])
        edges = [_imports(files[0], "python", "celery", "Task")] + [
            _imports(files[i + 1], "python", f"p/m{i}.py", "Task") for i in range(3)
        ]
        enrich_symbols([*files, job], {"celery"}, edges=edges)
        assert _labels(job) == set()

    def test_the_chain_runs_from_importer_to_imported_only(self) -> None:
        """A module a celery user imports does not use celery itself."""
        user = _file("python", "p/user.py")
        util = _file("python", "p/util.py")
        job = _class("python", "p/util.py", "Job", base_classes=["Task"])
        enrich_symbols(
            [user, util, job], {"celery"},
            edges=[_imports(user, "python", "celery"),
                   _imports(user, "python", "p/util.py")],
        )
        assert _labels(job) == set()

    def test_a_qualified_name_is_its_own_import(self) -> None:
        """``#[actix_web::get("/")]`` needs no ``use``."""
        handler = _func("rust", "src/other.rs", "other",
                        annotations=[{"name": "actix_web::get", "args": ["/o"]}])
        enrich_symbols([handler, _file("rust", "src/other.rs")], {"actix-web"}, edges=[])
        assert ("rust-web", "route") in _labels(handler)

    def test_a_package_scoped_language_sees_its_directory(self) -> None:
        """Go: the service's package imports gin in a sibling file."""
        main = _file("go", "srv/main.go")
        handler = _class("go", "srv/handlers.go", "greeter",
                         base_classes=["pb.UnimplementedGreeterServer"])
        enrich_symbols([main, handler, _file("go", "srv/handlers.go")], {"gin"},
                       edges=[_imports(main, "go", "github.com/gin-gonic/gin")])
        assert any(fw == "go-web" for fw, _c in _labels(handler))

    def test_another_package_does_not(self) -> None:
        main = _file("go", "srv/main.go")
        handler = _class("go", "tools/x/handlers.go", "greeter",
                         base_classes=["pb.UnimplementedGreeterServer"])
        enrich_symbols([main, handler], {"gin"},
                       edges=[_imports(main, "go", "github.com/gin-gonic/gin")])
        assert _labels(handler) == set()

    def test_a_package_importing_a_package_that_imports_the_framework_does_not(
        self,
    ) -> None:
        """Java has no re-export: a class whose package imports another
        package of the repository, one that uses Guice, takes none of
        Guice's names from it (an event bus ``@Subscribe`` of its own is not
        Guice's)."""
        glue = _file("java", "src/org/x/glue/Module.java")
        listener = _file("java", "src/org/x/bus/Listener.java")
        handle = Symbol(
            id="java:src/org/x/bus/Listener.java:3-9:Listener.handle:method",
            name="Listener.handle", kind="method", language="java",
            path="src/org/x/bus/Listener.java", span=Span(3, 9, 0, 0),
            meta={"decorators": [{"name": "Subscribe", "args": []}]},
        )
        enrich_symbols(
            [glue, listener, handle], {"guice"},
            edges=[
                _imports(glue, "java", "com.google.inject.AbstractModule"),
                _imports(listener, "java", "src/org/x/glue/Module.java"),
            ],
        )
        assert _labels(handle) == set()

    def test_a_convention_language_takes_the_declared_dependency(self) -> None:
        """Rails: a model names ApplicationRecord and imports nothing."""
        model = _class("ruby", "app/models/user.rb", "User",
                       base_classes=["ApplicationRecord"])
        enrich_symbols([model], {"rails"}, edges=[])
        assert ("rails", "model") in _labels(model)

    def test_a_convention_framework_needs_no_import(self) -> None:
        """Next.js: a page exports ``getServerSideProps`` and imports nothing."""
        page = _func("javascript", "pages/index.js", "getServerSideProps")
        enrich_symbols([page], {"next"}, edges=[])
        assert ("nextjs", "data_fetcher") in _labels(page)

    def test_without_edges_there_is_no_file_gate(self) -> None:
        """A caller that has no import graph (a pattern unit test) gets the
        language gate only."""
        schema = _class("python", "compiler/ast.py", "Schema", base_classes=["Node"])
        enrich_symbols([schema], {"graphql-python"})
        assert ("graphql-python", "graphql_schema") in _labels(schema)

    def test_a_usage_row_asks_the_file_the_call_is_in(self) -> None:
        """Django ``path('x', views.index)``: the urls module imports django,
        the view's own module need not."""
        urls = _file("python", "app/urls.py")
        view = _func("python", "app/views.py", "index")
        ctx = UsageContext.create(
            kind="call", context_name="path", position="args[1]", path="app/urls.py",
            span=Span(3, 3, 0, 9), symbol_ref=view.id, metadata={"args": ["x"]},
        )
        enrich_symbols([urls, view, _file("python", "app/views.py")], {"django"},
                       usage_contexts=[ctx],
                       edges=[_imports(urls, "python", "django.urls", "path")])
        assert any(fw == "django" for fw, _c in _labels(view))

    def test_a_usage_row_in_a_file_without_the_import_is_not(self) -> None:
        urls = _file("python", "tools/urls.py")
        view = _func("python", "tools/views.py", "index")
        ctx = UsageContext.create(
            kind="call", context_name="path", position="args[1]", path="tools/urls.py",
            span=Span(3, 3, 0, 9), symbol_ref=view.id, metadata={"args": ["x"]},
        )
        enrich_symbols([urls, view], {"django"}, usage_contexts=[ctx], edges=[])
        assert _labels(view) == set()


class TestRepositoryFiles:
    """Which of the repository's files an import names."""

    def _evidence(self, *paths: str) -> ImportEvidence:
        return ImportEvidence([_file("python", p) for p in paths], [])

    def test_a_unique_suffix(self) -> None:
        ev = self._evidence("src/pkg/compat.py", "src/other/x.py")
        assert ev._repository_file("pkg.compat", "src/a.py") == "src/pkg/compat.py"

    def test_a_package_module(self) -> None:
        ev = self._evidence("src/pkg/__init__.py")
        assert ev._repository_file("pkg", "src/a.py") == "src/pkg/__init__.py"

    def test_an_ambiguous_name_names_none(self) -> None:
        ev = self._evidence("a/util.py", "b/util.py")
        assert ev._repository_file("util", "c.py") is None

    def test_the_whole_name_must_end_the_path(self) -> None:
        ev = self._evidence("a/pkg/util.py", "b/util.py", "app/urls.py")
        assert ev._repository_file("pkg.util", "c.py") == "a/pkg/util.py"
        assert ev._repository_file("django.urls", "c.py") is None

    def test_a_python_relative_import(self) -> None:
        ev = self._evidence("p/q/app.py", "p/util.py")
        assert ev._repository_file(".app", "p/q/tasks.py") == "p/q/app.py"
        assert ev._repository_file("..util", "p/q/tasks.py") == "p/util.py"

    def test_a_relative_path(self) -> None:
        ev = ImportEvidence([_file("javascript", "js/src/routes/users.js")], [])
        assert ev._repository_file("./routes/users", "js/src/app.js") == (
            "js/src/routes/users.js"
        )
        assert ev._repository_file("./routes/other", "js/src/app.js") is None

    def test_a_file_of_a_convention_language_is_not_indexed(self) -> None:
        ev = ImportEvidence([_file("ruby", "lib/util.rb")], [])
        assert ev._repository_file("util", "x.py") is None

    def test_a_name_with_no_parts_names_none(self) -> None:
        ev = self._evidence("a/util.py")
        assert ev._repository_file("::", "c.py") is None

    def test_what_is_not_an_import_of_a_scoped_file_is_not_read(self) -> None:
        """A call edge, an edge whose target has no module field, and an
        import written in a convention language's file add nothing."""
        py = _file("python", "a.py")
        rb = _file("ruby", "lib/a.rb")
        edges = [
            Edge.create(src=py.id, dst="python:celery:0-0:x:external_symbol",
                        edge_type="calls", line=1, origin="python", origin_run_id="r"),
            Edge.create(src=py.id, dst="celery", edge_type="imports", line=1,
                        origin="python", origin_run_id="r"),
            _imports(rb, "ruby", "celery"),
        ]
        ev = ImportEvidence([py, rb], edges)
        assert ev.reach(frozenset({"celery"}), None) == {}

    def test_units(self) -> None:
        assert unit_of("a/b.py", "python") == "a/b.py"
        assert unit_of("a/b.go", "go") == "a/"
        assert unit_of("a/b.rb", "ruby") is None


class TestPatternFileKeys:
    def test_evidence_must_be_import_or_dependency(self) -> None:
        with pytest.raises(ValueError, match="evidence"):
            FrameworkPatternDef.from_dict({"id": "x", "language": "python",
                                           "evidence": "vibes", "patterns": []})

    def test_imports_name_the_modules(self) -> None:
        d = FrameworkPatternDef.from_dict({
            "id": "inhouse", "language": "python", "imports": ["acme.web"],
            "patterns": [{"concept": "route", "decorator": "^route$"}],
        })
        handler = _func("python", "svc/h.py", "h", decorators=[{"name": "route"}])
        f = _file("python", "svc/h.py")
        from unittest.mock import patch
        with patch("hypergumbo_core.framework_patterns.load_framework_patterns",
                   side_effect=lambda fw: d if fw == "inhouse" else None):
            enrich_symbols([handler, f], {"inhouse"},
                           edges=[_imports(f, "python", "acme.web.app")])
        assert ("inhouse", "route") in _labels(handler)

    def test_a_framework_with_no_known_module_keeps_the_dependency_gate(self) -> None:
        """A user's own framework file the profile has no modules for: the
        user named it, and there is no import to ask for."""
        d = FrameworkPatternDef(id="inhouse", language="python", patterns=[
            Pattern(concept="route", decorator="^route$"),
        ])
        handler = _func("python", "svc/h.py", "h", decorators=[{"name": "route"}])
        from unittest.mock import patch
        with patch("hypergumbo_core.framework_patterns.load_framework_patterns",
                   side_effect=lambda fw: d if fw == "inhouse" else None):
            enrich_symbols([handler], {"inhouse"}, edges=[])
        assert ("inhouse", "route") in _labels(handler)


def test_usage_rows_take_the_family_too() -> None:
    d = FrameworkPatternDef(id="t", language="java", patterns=[
        Pattern(concept="route", usage=UsagePatternSpec(kind="^call$", name="^boot$")),
    ])
    from hypergumbo_core.framework_patterns import match_usage_patterns
    ctx = UsageContext.create(
        kind="call", context_name="boot", position="caller", path="A.kt",
        span=Span(1, 1, 0, 1), symbol_ref=None, metadata={},
    )
    assert match_usage_patterns(ctx, [d], frozenset({"kotlin"}))
    assert not match_usage_patterns(ctx, [d], frozenset({"python"}))


# ---------------------------------------------------------------------------
# 3. The repository level: what the profile counts as a declared dependency
# ---------------------------------------------------------------------------


class TestProfile:
    def test_a_vendored_requirements_file_declares_nothing(self, tmp_path: Any) -> None:
        from hypergumbo_core.profile import _detect_python_frameworks

        (tmp_path / "third_party" / "somelib").mkdir(parents=True)
        (tmp_path / "third_party" / "somelib" / "requirements.txt").write_text("graphene\n")
        (tmp_path / "tools").mkdir()
        (tmp_path / "tools" / "requirements.txt").write_text("celery\n")
        assert _detect_python_frameworks(tmp_path) == ["celery"]

    def test_an_import_in_another_language_confirms_nothing(self) -> None:
        """Python has imports, none of celery; a JavaScript ``require('celery')``
        is not one."""
        from hypergumbo_core.profile import RepoProfile, refine_frameworks

        py = _file("python", "tool/main.py")
        js = _file("javascript", "web/app.js")
        profile = RepoProfile(languages={}, frameworks=["celery"], framework_mode="auto")
        refined = refine_frameworks(
            profile,
            [_imports(py, "python", "os"), _imports(js, "javascript", "celery")],
            [py, js],
        )
        assert refined.frameworks == []
        assert refined.dev_frameworks == ["celery"]

    def test_an_import_in_the_frameworks_language_confirms_it(self) -> None:
        from hypergumbo_core.profile import RepoProfile, refine_frameworks

        py = _file("python", "tool/main.py")
        profile = RepoProfile(languages={}, frameworks=["celery"], framework_mode="auto")
        refined = refine_frameworks(profile, [_imports(py, "python", "celery")], [py])
        assert refined.frameworks == ["celery"]


# ---------------------------------------------------------------------------
# 4. The shipped pattern files
# ---------------------------------------------------------------------------


def _shipped() -> list[FrameworkPatternDef]:
    from hypergumbo_core.framework_patterns import get_frameworks_dir

    defs = [load_framework_patterns(p.stem) for p in sorted(get_frameworks_dir().glob("*.yaml"))]
    return [d for d in defs if d is not None]


def test_every_shipped_language_is_a_language() -> None:
    from hypergumbo_core.taxonomy import LANGUAGE_EXTENSIONS

    for d in _shipped():
        assert d.languages is None or d.languages <= set(LANGUAGE_EXTENSIONS), d.id


def test_every_shipped_framework_that_asks_for_an_import_names_one() -> None:
    """A file-scoped or package-scoped framework file with no module to look
    for would keep its labels everywhere the dependency is declared."""
    from hypergumbo_core.framework_evidence import (
        FILE_SCOPED_LANGUAGES,
        PACKAGE_SCOPED_LANGUAGES,
    )
    from hypergumbo_core.framework_patterns import _CONVENTION_PATTERN_IDS, _evidence_modules

    scoped = FILE_SCOPED_LANGUAGES | PACKAGE_SCOPED_LANGUAGES
    for d in _shipped():
        if d.id in _CONVENTION_PATTERN_IDS or d.evidence == "dependency":
            continue
        if d.languages is not None and d.languages & scoped:
            assert _evidence_modules(d), d.id


def test_only_the_file_convention_frameworks_take_the_dependency_alone() -> None:
    assert {d.id for d in _shipped() if d.evidence == "dependency"} == {
        "nextjs", "nuxt", "remix", "sveltekit",
    }


def test_a_vendored_copy_of_the_framework_keeps_the_import_evidence() -> None:
    """``import django.urls`` with the repository vendoring ``django/urls.py``
    is still an import of django."""
    urls = _file("python", "app/urls.py")
    vendored = _file("python", "vendor/django/urls.py")
    view = _class("python", "app/urls.py", "Home", base_classes=["View"])
    enrich_symbols([urls, vendored, view], {"django"},
                   edges=[_imports(urls, "python", "django.urls")])
    assert any(fw == "django" for fw, _c in _labels(view))


class TestPreloadBridge:
    """A renderer file of an Electron app imports nothing of Electron's: it
    calls ``window.electron.ipcRenderer.on(...)``, an object a preload file
    hands to the page with ``contextBridge.exposeInMainWorld('electron',
    ...)``. A call through ``window.<name>.`` reaches the framework that the
    file exposing ``<name>`` reaches."""

    @staticmethod
    def _run(exposed: list[str], preload_imports: str, called: str) -> set:
        preload = _file("typescript", "src/preload/index.ts")
        renderer = _file("typescript", "src/renderer/Auth.tsx")
        handler = _func("typescript", "src/renderer/Auth.tsx", "onAuthSuccess")
        bridge = UsageContext.create(
            kind="call", context_name="contextBridge.exposeInMainWorld",
            position="caller", path="src/preload/index.ts", span=Span(9, 9, 0, 9),
            symbol_ref=preload.id,
            metadata={"bridge_function": "contextBridge.exposeInMainWorld",
                      "bridge_names": exposed},
        )
        listen = UsageContext.create(
            kind="call", context_name=called, position="args[1]",
            path="src/renderer/Auth.tsx", span=Span(5, 5, 0, 9),
            symbol_ref=handler.id, metadata={"args": ["auth-success"]},
        )
        enrich_symbols(
            [preload, renderer, handler], {"electron"}, usage_contexts=[bridge, listen],
            edges=[_imports(preload, "typescript", preload_imports, "contextBridge"),
                   _imports(renderer, "typescript", "react", "useEffect")],
        )
        return {c for fw, c in _labels(handler) if fw == "electron"}

    def test_a_listener_through_the_exposed_object(self) -> None:
        assert self._run(["electron", "api"], "electron",
                         "window.electron.ipcRenderer.on") == {"ipc_handler"}

    def test_an_object_no_preload_exposes(self) -> None:
        assert self._run(["api"], "electron", "window.electron.ipcRenderer.on") == set()

    def test_an_exposing_file_that_imports_no_electron(self) -> None:
        assert self._run(["electron"], "./bridge", "window.electron.ipcRenderer.on") == set()

    def test_a_bare_name_is_not_the_page_global(self) -> None:
        """``electron.ipcRenderer.on`` without ``window.`` is a name of the
        file's own: an import, a parameter, a local."""
        assert self._run(["electron"], "electron", "electron.ipcRenderer.on") == set()
