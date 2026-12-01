# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/sql.py
"""A trigger's function, and a function a view, index, table or body uses, is a ``calls`` edge.

PostgreSQL resolves a function name in the database's schemas: an
unqualified name through the search path, a qualified ``app.f`` in schema
``app`` (PostgreSQL manual, "Schemas", "The Schema Search Path"; "Function
Type Resolution" for the choice among overloads by argument count and types). Every ``.sql`` file of a repository is
applied to the one database, so a name the repository declares once is the
function a call means (``same_module``; ``qualified`` when the call and the
declaration name the same schema). A name several declarations hold
(overloads, or the same function redefined in two migrations) is a tie the
caller's own file settles, else unresolved. A name no file declares is a
builtin (``count``, ``lower``) or an extension's, and makes no edge.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core import resolved_by
from hypergumbo_core.analyze.base import make_file_id
from hypergumbo_core.ir import Edge
from hypergumbo_lang_mainstream.sql import analyze_sql_files


def _write(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _calls(result) -> set[tuple[str, str, object]]:  # type: ignore[no-untyped-def]
    """(caller name or src id, callee "path:name" or dst id, resolved_by) per calls edge."""
    by_id = {s.id: s for s in result.symbols}
    out = set()
    for e in result.edges:
        if e.edge_type != "calls":
            continue
        src = by_id.get(e.src)
        dst = by_id.get(e.dst)
        out.add((
            src.name if src is not None else e.src,
            f"{dst.path}:{dst.name}" if dst is not None else e.dst,
            e.resolved_by,
        ))
    return out


def _call_edges(result) -> list[Edge]:  # type: ignore[no-untyped-def]
    return [e for e in result.edges if e.edge_type == "calls"]


SCHEMA = """\
CREATE TABLE t (id int, name text);
CREATE FUNCTION audit() RETURNS trigger AS $$ BEGIN RETURN NEW; END; $$ LANGUAGE plpgsql;
CREATE TRIGGER t_audit BEFORE INSERT ON t FOR EACH ROW EXECUTE FUNCTION audit();
CREATE TRIGGER t_audit_old AFTER INSERT ON t FOR EACH ROW EXECUTE PROCEDURE audit();
CREATE FUNCTION twice(x int) RETURNS int AS $$ SELECT x * 2 $$ LANGUAGE sql;
CREATE FUNCTION quad(x int) RETURNS int AS $$ SELECT twice(twice(x)) $$ LANGUAGE sql;
CREATE FUNCTION half(x int) RETURNS int LANGUAGE sql RETURN twice(x) / 4;
CREATE VIEW v AS SELECT twice(id), count(*), lower(name) FROM t GROUP BY id, name;
CREATE INDEX t_twice ON t (twice(id));
"""


def test_trigger_view_index_and_body_calls_bind_in_the_one_namespace(tmp_path: Path) -> None:
    _write(tmp_path, {"schema.sql": SCHEMA})
    result = analyze_sql_files(tmp_path)
    assert _calls(result) == {
        ("t_audit", "schema.sql:audit", resolved_by.SAME_MODULE),
        ("t_audit_old", "schema.sql:audit", resolved_by.SAME_MODULE),
        ("quad", "schema.sql:twice", resolved_by.SAME_MODULE),
        ("half", "schema.sql:twice", resolved_by.SAME_MODULE),
        ("v", "schema.sql:twice", resolved_by.SAME_MODULE),
        ("t_twice", "schema.sql:twice", resolved_by.SAME_MODULE),
    }
    # ``count`` and ``lower`` are builtins: no edge names them.
    assert not any("count" in e.dst or "lower" in e.dst for e in result.edges)
    assert all(e.is_resolved and e.evidence_type == "ast_call" for e in _call_edges(result))
    # One edge per call site: ``twice(twice(x))`` is two.
    assert sum(1 for e in _call_edges(result) if e.dst.endswith(":twice:function")) == 5


def test_a_function_another_file_declares_binds_across_files(tmp_path: Path) -> None:
    _write(tmp_path, {
        "001_fn.sql": "CREATE FUNCTION audit() RETURNS trigger AS $$ BEGIN RETURN NEW; END; $$ LANGUAGE plpgsql;\n",
        "002_trg.sql": (
            "CREATE TABLE t (id int DEFAULT next_id(), CHECK (positive(id)));\n"
            "CREATE TRIGGER t_audit BEFORE INSERT ON t FOR EACH ROW EXECUTE FUNCTION audit();\n"
            "SELECT next_id();\n"
        ),
        "003_ids.sql": (
            "CREATE FUNCTION next_id() RETURNS int AS $$ SELECT 1 $$ LANGUAGE sql;\n"
            "CREATE FUNCTION positive(x int) RETURNS boolean AS $$ SELECT x > 0 $$ LANGUAGE sql;\n"
        ),
    })
    result = analyze_sql_files(tmp_path)
    assert _calls(result) == {
        ("t_audit", "001_fn.sql:audit", resolved_by.SAME_MODULE),
        ("t", "003_ids.sql:next_id", resolved_by.SAME_MODULE),
        ("t", "003_ids.sql:positive", resolved_by.SAME_MODULE),
        # A statement outside any declaration calls from the file.
        (make_file_id("sql", "002_trg.sql"), "003_ids.sql:next_id", resolved_by.SAME_MODULE),
    }


def test_schema_qualified_names_are_the_qualifier(tmp_path: Path) -> None:
    _write(tmp_path, {"s.sql": (
        "CREATE FUNCTION app.f() RETURNS trigger AS $$ BEGIN RETURN NEW; END; $$ LANGUAGE plpgsql;\n"
        "CREATE FUNCTION g() RETURNS int AS $$ SELECT 1 $$ LANGUAGE sql;\n"
        "CREATE TABLE t (id int);\n"
        "CREATE TRIGGER t1 BEFORE INSERT ON t FOR EACH ROW EXECUTE FUNCTION app.f();\n"
        # ``f`` unqualified: app.f only when ``app`` is on the search path.
        "CREATE TRIGGER t2 BEFORE INSERT ON t FOR EACH ROW EXECUTE FUNCTION f();\n"
        # ``app.g``: the repository declares ``g`` in no named schema.
        "CREATE VIEW v AS SELECT app.g(), other.nothing() FROM t;\n"
    )})
    result = analyze_sql_files(tmp_path)
    assert _calls(result) == {
        ("t1", "s.sql:app.f", resolved_by.QUALIFIED),
        ("t2", "sql:external:0-0:f:unresolved", None),
        ("v", "sql:app:0-0:g:unresolved", None),
    }
    (app_g,) = [e for e in _call_edges(result) if e.dst == "sql:app:0-0:g:unresolved"]
    assert app_g.meta.get("qualifier") == "app" and not app_g.is_resolved


def test_overloads_and_redefinitions_are_a_tie_the_callers_file_alone_settles(tmp_path: Path) -> None:
    _write(tmp_path, {
        "001.sql": "CREATE FUNCTION f(x int) RETURNS int AS $$ SELECT 1 $$ LANGUAGE sql;\n",
        "002.sql": (
            "CREATE OR REPLACE FUNCTION f(x int) RETURNS int AS $$ SELECT 2 $$ LANGUAGE sql;\n"
            "CREATE VIEW mine AS SELECT f(1);\n"
        ),
        "003.sql": "CREATE VIEW theirs AS SELECT f(1);\n",
        "004.sql": (
            # Overloads of one argument count: the types decide, not read here.
            "CREATE FUNCTION o(x int) RETURNS int AS $$ SELECT 1 $$ LANGUAGE sql;\n"
            "CREATE FUNCTION o(x text) RETURNS int AS $$ SELECT 2 $$ LANGUAGE sql;\n"
            "CREATE VIEW ov AS SELECT o(1);\n"
        ),
    })
    result = analyze_sql_files(tmp_path)
    assert _calls(result) == {
        ("mine", "002.sql:f", resolved_by.SAME_FILE),
        ("theirs", "sql:external:0-0:f:unresolved", None),
        ("ov", "sql:external:0-0:o:unresolved", None),
    }


def test_plpgsql_bodies_are_read_where_the_grammar_builds_a_call(tmp_path: Path) -> None:
    _write(tmp_path, {"p.sql": (
        "CREATE FUNCTION helper(x int) RETURNS int AS $$ SELECT x $$ LANGUAGE sql;\n"
        "CREATE TABLE t (id int);\n"
        "CREATE FUNCTION p() RETURNS int AS $$\nDECLARE v int;\nBEGIN\n"
        "  v := helper(1);\n  PERFORM helper(3);\n"
        "  SELECT helper(4) INTO v;\n  INSERT INTO t VALUES (helper(5));\n  RETURN helper(6);\nEND;\n"
        "$$ LANGUAGE plpgsql;\n"
    )})
    result = analyze_sql_files(tmp_path)
    lines = sorted(e.line for e in _call_edges(result))
    # SELECT .. INTO, INSERT and RETURN parse; ``:=`` and PERFORM are ERROR nodes.
    assert lines == [8, 9, 10]
    assert {(c, d) for c, d, _ in _calls(result)} == {("p", "p.sql:helper")}


def test_a_table_of_the_same_name_is_not_a_callee(tmp_path: Path) -> None:
    _write(tmp_path, {"s.sql": (
        "CREATE TABLE stamp (at timestamp);\n"
        "CREATE FUNCTION stamp() RETURNS timestamp AS $$ SELECT now() $$ LANGUAGE sql;\n"
        "CREATE VIEW latest AS SELECT stamp();\n"
    )})
    result = analyze_sql_files(tmp_path)
    assert _calls(result) == {("latest", "s.sql:stamp", resolved_by.SAME_MODULE)}
    (edge,) = _call_edges(result)
    assert edge.dst.endswith(":stamp:function")


def test_a_quoted_name_keeps_its_case_and_an_unquoted_one_folds(tmp_path: Path) -> None:
    # PostgreSQL manual, "Identifiers and Key Words": FOO, foo and "foo" are
    # one name; "Foo" and "FOO" are two others.
    _write(tmp_path, {"q.sql": (
        'CREATE FUNCTION "Foo"() RETURNS int AS $$ SELECT 1 $$ LANGUAGE sql;\n'
        "CREATE FUNCTION foo() RETURNS int AS $$ SELECT 2 $$ LANGUAGE sql;\n"
        'CREATE FUNCTION app."Bar"() RETURNS int AS $$ SELECT 3 $$ LANGUAGE sql;\n'
        'CREATE VIEW quoted AS SELECT "Foo"();\n'
        "CREATE VIEW upper_unquoted AS SELECT FOO();\n"
        'CREATE VIEW quoted_lower AS SELECT "foo"();\n'
        'CREATE VIEW quoted_upper AS SELECT "FOO"();\n'
        'CREATE VIEW qualified AS SELECT APP."Bar"();\n'
    )})
    result = analyze_sql_files(tmp_path)
    assert _calls(result) == {
        ("quoted", 'q.sql:"Foo"', resolved_by.SAME_MODULE),
        ("upper_unquoted", "q.sql:foo", resolved_by.SAME_MODULE),
        ("quoted_lower", "q.sql:foo", resolved_by.SAME_MODULE),
        ("qualified", 'q.sql:app."Bar"', resolved_by.QUALIFIED),
    }


def test_a_quoted_table_name_keeps_its_case_for_a_foreign_key(tmp_path: Path) -> None:
    _write(tmp_path, {"t.sql": (
        'CREATE TABLE "Users" (id int PRIMARY KEY);\n'
        "CREATE TABLE users (id int PRIMARY KEY);\n"
        'CREATE TABLE a (u int REFERENCES "Users"(id));\n'
        "CREATE TABLE b (u int REFERENCES USERS(id));\n"
    )})
    result = analyze_sql_files(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    refs = {(by_id[e.src].name, by_id[e.dst].name) for e in result.edges if e.edge_type == "references"}
    assert refs == {("a", '"Users"'), ("b", "users")}


def test_overloads_are_narrowed_by_the_number_of_arguments(tmp_path: Path) -> None:
    # PostgreSQL manual, "Function Type Resolution" step 1: the functions
    # considered have the matching name AND argument count. OUT parameters
    # are not part of the calling signature; a parameter with a DEFAULT may
    # be omitted; a VARIADIC one takes any number.
    _write(tmp_path, {
        "fns.sql": (
            "CREATE FUNCTION o(x int) RETURNS int AS $$ SELECT 1 $$ LANGUAGE sql;\n"
            "CREATE FUNCTION o(x int, y int) RETURNS int AS $$ SELECT 2 $$ LANGUAGE sql;\n"
            "CREATE FUNCTION d(x int, y int DEFAULT 0) RETURNS int AS $$ SELECT 1 $$ LANGUAGE sql;\n"
            "CREATE FUNCTION d(x int, y int, z int) RETURNS int AS $$ SELECT 2 $$ LANGUAGE sql;\n"
            "CREATE FUNCTION r(a int, OUT b int, OUT c int) RETURNS record AS $$ SELECT 1, 2 $$ LANGUAGE sql;\n"
            "CREATE FUNCTION r(a int, b int) RETURNS int AS $$ SELECT 2 $$ LANGUAGE sql;\n"
            "CREATE FUNCTION v(VARIADIC xs int[]) RETURNS int AS $$ SELECT 1 $$ LANGUAGE sql;\n"
            "CREATE FUNCTION v(a int, b int) RETURNS int AS $$ SELECT 2 $$ LANGUAGE sql;\n"
            "CREATE FUNCTION trg() RETURNS trigger AS $$ BEGIN RETURN NEW; END; $$ LANGUAGE plpgsql;\n"
            "CREATE FUNCTION trg(x int) RETURNS int AS $$ SELECT x $$ LANGUAGE sql;\n"
        ),
        "use.sql": (
            "CREATE TABLE t (id int);\n"
            "CREATE VIEW o1 AS SELECT o(1);\n"
            "CREATE VIEW o2 AS SELECT o(1, 2);\n"
            "CREATE VIEW o3 AS SELECT o(1, 2, 3);\n"
            "CREATE VIEW d1 AS SELECT d(1);\n"
            "CREATE VIEW d2 AS SELECT d(1, 2);\n"
            "CREATE VIEW d3 AS SELECT d(1, 2, 3);\n"
            "CREATE VIEW r1 AS SELECT r(1);\n"
            "CREATE VIEW v3 AS SELECT v(1, 2, 3);\n"
            "CREATE VIEW v2 AS SELECT v(1, 2);\n"
            # A trigger's function takes no arguments; the ones written go to TG_ARGV.
            "CREATE TRIGGER tt BEFORE INSERT ON t FOR EACH ROW EXECUTE FUNCTION trg('a', 'b');\n"
        ),
    })
    result = analyze_sql_files(tmp_path)
    by_id = {s.id: s for s in result.symbols}
    got = {}
    for e in result.edges:
        if e.edge_type == "calls":
            dst = by_id.get(e.dst)
            got[by_id[e.src].name] = (dst.signature if dst is not None else e.dst, e.resolved_by)
    assert got == {
        "o1": ("(x int) RETURNS int", resolved_by.SAME_MODULE),
        "o2": ("(x int, y int) RETURNS int", resolved_by.SAME_MODULE),
        # No declaration takes three: a function of the name, not chosen.
        "o3": ("sql:external:0-0:o:unresolved", None),
        "d1": ("(x int, y int DEFAULT 0) RETURNS int", resolved_by.SAME_MODULE),
        # Two arguments: d(x, y DEFAULT 0) and nothing else.
        "d2": ("(x int, y int DEFAULT 0) RETURNS int", resolved_by.SAME_MODULE),
        "d3": ("(x int, y int, z int) RETURNS int", resolved_by.SAME_MODULE),
        "r1": ("(a int, OUT b int, OUT c int) RETURNS record", resolved_by.SAME_MODULE),
        "v3": ("(VARIADIC xs int[]) RETURNS int", resolved_by.SAME_MODULE),
        # v(1, 2): the variadic one and v(a, b) both take two.
        "v2": ("sql:external:0-0:v:unresolved", None),
        "tt": ("() RETURNS trigger", resolved_by.SAME_MODULE),
    }
