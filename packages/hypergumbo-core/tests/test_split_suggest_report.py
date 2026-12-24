# SPDX-License-Identifier: AGPL-3.0-or-later
"""The parts of ``split-suggest`` that are not the partition (ADR-0068 rulings 4, 6a).

Unresolved calls (:mod:`hypergumbo_core.split_suggest.unseen`), mentions with
no link, move costs (:mod:`.costs`) and the text report (:mod:`.text`). The
behavior maps are written by hand, as in ``test_split_suggest.py``, whose
helpers these tests reuse.
"""
from __future__ import annotations

import json
import random
import re
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import main
from hypergumbo_core.split_suggest import costs, report, text, units, unseen
from hypergumbo_core.split_suggest.graph import Link

from test_split_suggest import F, clique, edge, node, two_features


def unresolved(src: dict[str, Any], callee: str, line: Any = 3, **extra: Any) -> dict[str, Any]:
    return {"src": src["id"], "dst": f"unresolved:{callee}", "type": "calls", "line": line,
            "is_resolved": False, "meta": {"callee_name": callee}, **extra}


# ---------------------------------------------------------------- unresolved calls


def test_short_name_cuts_after_the_last_separator() -> None:
    assert unseen.short_name("a.b.c") == "c"
    assert unseen.short_name("ns::T::run") == "run"
    assert unseen.short_name("Foo#bar") == "bar"
    assert unseen.short_name("plain") == "plain"


def test_unresolved_calls_name_candidates_and_say_which_may_cross() -> None:
    nodes, edges = two_features()
    a0, a1, b1 = nodes[0], nodes[1], nodes[4]
    outside = node("far", 1, 5, path="pkg/far.py")
    nodes.append(outside)
    edges += [
        unresolved(a0, "self.b1"),                                  # other part: may cross
        {**unresolved(a0, "x"), "meta": {}, "dst_ref": {"name": "Thing.a1"}},  # same part
        unresolved(a0, "nowhere"),                                  # no candidate here
        unresolved(a1, "a1", line="?"),                             # only itself
        {**unresolved(a0, "b1"), "meta": {"callee_name": "b1", "superseded_by": "e9"}},
        {**unresolved(a0, "b1"), "type": "references"},             # not the call family
        unresolved(outside, "b1"),                                  # not from this file
        {**unresolved(a0, "y"), "meta": None, "dst_ref": None},     # no name at all
    ]
    payload = report.build({"nodes": nodes, "edges": edges}, F)
    calls = payload["unresolved_calls"]
    assert calls["unresolved_calls"] == 5
    assert calls["superseded_skipped"] == 1
    assert calls["naming_a_definition_here"] == 2
    assert calls["may_cross"] == 1
    crossing = [c for c in calls["calls"] if c["may_cross"]]
    assert crossing[0]["candidates"] == [b1["id"]]
    assert crossing[0]["callee"] == "self.b1"
    same = next(c for c in calls["calls"] if not c["may_cross"])
    assert same["callee"] == "Thing.a1" and same["line"] == 3
    assert payload["summary"]["unresolved_may_cross"] == 1


def test_a_function_nested_in_a_function_is_no_candidate_a_method_is() -> None:
    """A name is a candidate only when a call from elsewhere could reach it.

    ``helper`` is defined inside ``b0``: nothing outside ``b0`` can call it, so
    a call to some other ``helper`` (``path.helper()``) names no definition of
    the file. A method of a class can be called from anywhere, and stays a
    candidate, but a method of a class defined inside a function does not.
    """
    nodes, edges = two_features()
    a0, b0 = nodes[0], nodes[3]
    nested = node("helper", b0["span"]["start_line"] + 5, b0["span"]["start_line"] + 9)
    local_class = node("Local", b0["span"]["start_line"] + 20, b0["span"]["start_line"] + 40,
                       kind="class")
    local_method = node("Local.spin", b0["span"]["start_line"] + 22,
                        b0["span"]["start_line"] + 30, kind="method")
    klass = node("Service", 3001, 3200, kind="class")
    method = node("Service.run", 3010, 3020, kind="method")
    nodes += [nested, local_class, local_method, klass, method]
    edges += [unresolved(a0, "path.helper", line=7), unresolved(a0, "thing.spin", line=8),
              unresolved(a0, "svc.run", line=9)]
    calls = report.build({"nodes": nodes, "edges": edges}, F)["unresolved_calls"]
    assert calls["unresolved_calls"] == 3
    assert [(c["callee"], c["candidates"]) for c in calls["calls"]] == [
        ("svc.run", [klass["id"]])]


def test_unresolved_call_with_a_line_that_is_not_a_number() -> None:
    nodes, edges = two_features()
    edges.append(unresolved(nodes[0], "b1", line="?"))
    calls = report.build({"nodes": nodes, "edges": edges}, F)["unresolved_calls"]["calls"]
    assert calls[0]["line"] is None


# ---------------------------------------------------------------- mentions


def _fu() -> units.FileUnits:
    nodes = [node("alpha", 1, 3), node("beta", 5, 7), node("go", 9, 9), node("gamma", 11, 12)]
    return units.file_units(nodes, F)


def test_mentions_outside_a_units_lines_with_no_link_in_are_listed() -> None:
    fu = _fu()
    ids = {u.name: u.id for u in fu.units}
    source = "\n".join([
        "def alpha():", "    beta_x = 1", "    return 0", "",
        "def beta():", "    alpha", "    return 0", "",
        "go()", "", "def gamma():", "  # gamma is a comment here",
        "TABLE = {'b': beta, 'g': go}", "// alpha", "x = gamma",
    ])
    links = [Link(ids["beta"], ids["alpha"], "calls", 6, "call")]
    found = unseen.mentioned_without_link(fu, links, source)
    assert found["checked"] is True
    assert [u["name"] for u in found["units"]] == ["beta", "gamma"]
    beta = found["units"][0]
    assert beta["lines"] == [13] and beta["mentions"] == 1
    assert found["units"][1]["lines"] == [15]
    assert found["limits"] == unseen.LIMITS["python"]


def test_mentions_not_checked_without_the_text_and_default_limits() -> None:
    fu = units.file_units([node("alpha", 1, 3, lang="cobol")], F)
    found = unseen.mentioned_without_link(fu, [], None)
    assert found == {"checked": False, "reason": "the file could not be read", "units": [],
                     "limits": ["no audit of this language's analyzer for split-suggest yet"]}


# ---------------------------------------------------------------- costs


@pytest.mark.parametrize(("path", "module"), [
    ("packages/hypergumbo-core/src/hypergumbo_core/cli.py", "hypergumbo_core.cli"),
    ("pkg/big.py", "pkg.big"),
    ("pkg/__init__.py", "pkg"),
    ("my-scripts/x.py", None),
    ("main.go", None),
    ("__init__.py", None),
])
def test_module_name(path: str, module: str | None) -> None:
    assert costs.module_name(path) == module


def test_patch_strings_find_the_quoted_dotted_name() -> None:
    texts = {
        "t/a.py": 'patch("pkg.big.helper")',
        "t/b.py": "patch('pkg.big.helper.attr')",
        "t/c.py": "pkg.big.helper  # not quoted",
        "t/d.py": 'patch("pkg.big.helpers")',
    }
    assert costs.patch_strings("pkg.big", ["helper", "helper", "other"], texts) == {
        "helper": ["t/a.py", "t/b.py"]}


def _patch_strings_one_name_at_a_time(
        module: str, names: list[str], texts: dict[str, str]) -> dict[str, list[str]]:
    """The scan stated as its rule, one search per name per file: the oracle
    the one-pass scan is held to."""
    found: dict[str, list[str]] = {}
    for name in sorted(set(names)):
        word = re.compile(r"[\"']" + re.escape(f"{module}.{name}") + r"(?:[\"'.])")
        hits = sorted(path for path, text in texts.items() if word.search(text))
        if hits:
            found[name] = hits
    return found


def test_patch_strings_one_pass_agrees_with_one_search_per_name() -> None:
    """Names with dots (a member of an opened type), names that are a prefix
    of another, names holding characters no identifier has, and texts where
    the module is quoted, unquoted, a prefix of another module, or followed
    by something that is not a quote or a dot."""
    rng = random.Random(7)  # noqa: S311 (a seeded generator of test inputs)
    names = ["a", "b", "A.x", "a_b", "b.a", "x", "é", "a$", "a b", "a.b.c", "__init__", "A",
             "A.x.y", "<lambda>"]

    def piece(module: str) -> str:
        quote = rng.choice(['"', "'", "", "`"])
        name = rng.choice([*names, "zz", "a.b", "A.x.q"])
        end = rng.choice(['"', "'", ".", "(", " ", "", ".more'", "x"])
        mod = rng.choice([module, module, module, module + "x", "other", module.upper()])
        return f"{quote}{mod}.{name}{end}"

    with_hits = 0
    for _ in range(1500):
        module = rng.choice(["pkg.mod", "m", "pkg"])
        asked = rng.sample(names, rng.randint(1, 8))
        texts = {
            f"t{i}.py": rng.choice(["", " ", "\n", "x="]).join(
                piece(module) for _ in range(rng.randint(0, 6)))
            for i in range(rng.randint(0, 4))
        }
        expected = _patch_strings_one_name_at_a_time(module, asked, texts)
        got = costs.patch_strings(module, asked, texts)
        assert got == expected and list(got) == list(expected), (module, asked, texts)
        with_hits += bool(expected)
    assert with_hits > 300  # the generator reaches the thing it tests


def test_patch_strings_search_each_file_once_whatever_the_number_of_names(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """One pattern for the module, not one per name: on a file with a few
    hundred definitions and a repository with a few thousand test files, a
    pattern per name was 720,202 searches and 35 of the command's 45 seconds."""
    compiled: list[str] = []
    real = re.compile
    monkeypatch.setattr(costs.re, "compile", lambda p, *a: compiled.append(p) or real(p, *a))
    names = [f"name_{i}" for i in range(50)]
    texts = {"tests/test_a.py": "patch('pkg.big.name_7')", "tests/test_b.py": "nothing"}
    assert costs.patch_strings("pkg.big", names, texts) == {"name_7": ["tests/test_a.py"]}
    assert len(compiled) == 1


def test_unit_costs_count_users_tests_patches_and_decorators() -> None:
    nodes, edges = two_features()
    a0, b0 = nodes[0], nodes[3]
    user = node("user", 1, 5, path="pkg/user.py")
    tester = node("test_a0", 1, 5, path="tests/test_big.py")
    other_test = node("test_x", 1, 5, path="tests/test_other.py")
    deco = node("register", 1, 5, path="pkg/reg.py")
    nameless = {"id": "anon", "kind": "function"}
    nodes += [user, tester, other_test, deco, nameless]
    edges += [
        edge(user, a0), edge(user, a0, "imports"), edge(tester, a0),
        edge(a0, deco, "decorated_by"),
        edge(user, b0, resolved=False),           # unresolved: no user
        edge(user, b0, "contains"),               # not a link type
        {"src": "anon", "dst": a0["id"], "type": "calls"},  # a source with no path
    ]
    read = {"tests/test_big.py": 'mock.patch("pkg.big.a0")'}
    fu = units.file_units(nodes, F)
    got = costs.unit_costs(nodes, edges, fu, read.get)
    assert got[a0["id"]] == {"outside_user_files": 1, "outside_test_files": 1,
                             "patch_string_files": ["tests/test_big.py"], "decorators": 1}
    assert got[b0["id"]]["outside_user_files"] == 0
    assert costs.part_costs([a0["id"], b0["id"]], got) == {
        "units_used_outside": 1, "patch_strings": 1, "decorated_units": 1}
    assert costs.unit_costs(nodes, edges, fu)[a0["id"]]["patch_string_files"] == []


def test_no_patch_scan_outside_python() -> None:
    nodes = [node("a", 1, 5, lang="go", path="x.go"),
             node("t", 1, 5, lang="python", path="tests/test_x.py")]
    fu = units.file_units(nodes, "x.go")
    calls: list[str] = []
    got = costs.unit_costs(nodes, [], fu, lambda p: calls.append(p) or "")
    assert calls == [] and got[nodes[0]["id"]]["patch_string_files"] == []


# ---------------------------------------------------------------- text report


def _payload_with_everything() -> dict[str, Any]:
    nodes, edges = two_features()
    a0, a1, b0 = nodes[0], nodes[1], nodes[3]
    edges.append(edge(b0, a1, line=9))
    edges.append({**edge(nodes[4], nodes[2], "decorated_by"), "line": 11})
    user = node("user", 1, 5, path="pkg/user.py")
    tester = node("test_a0", 1, 5, path="tests/test_big.py")
    nodes += [user, tester]
    edges += [edge(user, a0), edge(tester, b0)]
    edges += [unresolved(a0, f"b{i % 3}", line=i) for i in range(10)]
    source = "\n".join(f"x{i}" for i in range(1, 2000))
    return report.build({"nodes": nodes, "edges": edges}, F, source=source,
                        read_text={"tests/test_big.py": "patch('pkg.big.b0')"}.get)


def test_text_report_names_parts_cycles_calls_and_costs() -> None:
    out = text.render(_payload_with_everything())
    assert out.startswith("split-suggest: pkg/big.py (python; each part would be a module)\n")
    assert "Nothing is moved." in out
    assert "[lazy_import_fixes]. No cycle is left once these links are gone: part-" in out
    assert "10 calls from this file not bound to a definition; 10 name a definition here" in out
    assert "... and 2 more (see --format json)" in out
    assert "0 definitions without a link in" in out
    assert "used by 1 outside file" in out
    assert "1 test file, patched by name in 1 test file" in out
    assert "1 decorator" in out
    assert out.endswith("\n")


def test_text_report_for_a_quiet_file() -> None:
    payload = report.build({"nodes": [node("a", 1, 5), node("bb", 6, 9)], "edges": []}, F)
    out = text.render(payload)
    assert "None among the links seen" in out
    assert "Text not checked: the file could not be read." in out
    assert "Costliest to move\n  No definition is used from other files" in out
    assert "1 call" not in out and "0 calls from this file" in out


def test_text_report_lists_opened_types_long_lists_and_escapes_names() -> None:
    nodes = [node("Big", 1, 2000, kind="class")]
    nodes += [node(f"m{i}\x1b", 10 + i * 100, 90 + i * 100, kind="method") for i in range(12)]
    source = "\n".join(f"m{i}\x1b" for i in range(12)) + "\n" * 2000 + "\n".join(
        f"m{i}\x1b" for i in range(12))
    edges = [unresolved(nodes[1], "Big"), unresolved(nodes[2], "q")]
    payload = report.build({"nodes": nodes, "edges": edges}, F, source=source)
    members = next(p for p in payload["parts"] if p["role"] == "unconnected")["units"]
    members[0]["costs"]["outside_user_files"] = 1
    for u in members[:10]:
        u["costs"]["decorators"] = 1
    out = text.render(payload)
    assert "Opened into their members: Big." in out
    assert "\x1b" not in out
    assert "... and 4 more" in out          # the mention list
    assert "... and 2 more" in out          # the costs list


# ---------------------------------------------------------------- CLI


def test_cli_prints_text_by_default_and_reads_the_file(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    nodes, edges = two_features()
    survey = tmp_path / "survey.json"
    survey.write_text(json.dumps({"nodes": nodes, "edges": edges}))
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "big.py").write_text("a0\n" * 5)
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "split.txt"
    assert main(["split-suggest", F, str(tmp_path), "--input", str(survey),
                 "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert printed.startswith("split-suggest: pkg/big.py")
    assert "Text not checked" not in printed
    assert out.read_text() == printed


def test_cli_reads_no_file_outside_the_repository(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """A survey names the test files the patch-string scan reads. A path that
    leaves the repository root, by ``..`` or through a symlink, is not read: a
    survey can come from someone else, and the report would say which outside
    file holds a string."""
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "pkg" / "big.py").write_text("a0\n" * 5)
    patching = 'mock.patch("pkg.big.a0")\n'
    (repo / "tests" / "test_in.py").write_text(patching)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "test_out.py").write_text(patching)
    (repo / "tests" / "test_link.py").symlink_to(outside / "test_out.py")
    nodes, edges = two_features()
    for path in ("tests/test_in.py", "../outside/test_out.py", "tests/test_link.py"):
        nodes.append(node("test_it", 1, 1, path=path))
    survey = tmp_path / "survey.json"
    survey.write_text(json.dumps({"nodes": nodes, "edges": edges}))
    monkeypatch.chdir(repo)
    assert main(["split-suggest", F, str(repo), "--input", str(survey), "--format", "json"]) == 0
    document = json.loads(capsys.readouterr().out)
    a0 = next(u for p in document["parts"] for u in p["units"] if u["name"] == "a0")
    assert a0["costs"]["patch_string_files"] == ["tests/test_in.py"]



@pytest.mark.parametrize(("language", "phrase"), [
    ("python", "each part would be a module"),
    ("javascript", "each part would be a JavaScript or TypeScript module"),
    ("typescript", "each part would be a JavaScript or TypeScript module"),
    ("go", "each part would be a file of the same package"),
    ("rust", "each part would be a module of the same crate"),
    ("java", "each part would be a type of the same package"),
    ("c", "each part would be a header and source pair"),
    ("php", "each part would be a file the autoloader loads"),
    ("cobol", "what a part would be is not known for this language"),
])
def test_text_report_says_what_a_part_is_in_words(language: str, phrase: str) -> None:
    """The header reads as a sentence: the payload's ``split_unit`` is an
    identifier (``es_module``, ``type_same_package``), the report's is prose."""
    payload = report.build({"nodes": [node("a", 1, 5, lang=language)], "edges": []}, F)
    assert text.render(payload).startswith(
        f"split-suggest: pkg/big.py ({language}; {phrase})\n")


def test_text_report_counts_one_of_a_thing_in_the_singular() -> None:
    out = text.render(report.build({"nodes": [node("a", 1, 5)], "edges": []}, F))
    assert "1 definition in 5 lines -> no part " in out          # it is not placed
    assert "   1 definition " in out
    assert "1 definitions" not in out and "1 parts" not in out
    one, one_edges = clique("a", 1)
    assert "-> 1 part (" in text.render(report.build({"nodes": one, "edges": one_edges}, F))


def test_cli_refuses_a_negative_floor(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        main(["split-suggest", F, str(tmp_path), "--min-part-lines", "-5"])
    assert stop.value.code == 2
    assert "--min-part-lines must be a non-negative integer" in capsys.readouterr().err


def test_cli_says_why_a_file_has_no_proposal(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Two different mistakes, two different messages: a path with no file
    under the repository root, and a file that is there but holds no
    definition the survey records (an empty ``__init__.py``)."""
    nodes, edges = two_features()
    survey = tmp_path / "survey.json"
    survey.write_text(json.dumps({"nodes": nodes, "edges": edges}))
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "empty.py").write_text("")
    monkeypatch.chdir(tmp_path)
    assert main(["split-suggest", "pkg/nope.py", str(tmp_path), "--input", str(survey)]) == 2
    err = capsys.readouterr().err
    assert "no file 'pkg/nope.py' under" in err and str(tmp_path) in err
    assert "relative to the repository root" in err
    assert main(["split-suggest", "pkg/empty.py", str(tmp_path), "--input", str(survey)]) == 2
    err = capsys.readouterr().err
    assert "'pkg/empty.py' is there, but the survey records no definition in it" in err
    assert "relative to the repository root" not in err


def test_cli_without_a_survey_names_the_root_and_the_backends(
        tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """A survey is cached per repository root and per set of backends, so the
    message names both: run from a sub-directory, or with other ``--backend``
    flags than the survey's, the cached one is not found."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("hypergumbo_core.cli._discover_input_file", lambda root: None)
    assert main(["split-suggest", "x.py", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert f"no survey found for {tmp_path}" in err
    assert "same --backend" in err and "--input" in err


# ---------------------------------------------------------------- what the report covers


def test_report_says_how_much_of_the_file_is_in_no_definition() -> None:
    """A proposal covers the definitions the survey records, not the file. A
    JavaScript file of ``res.send = function`` assignments can have most of
    its lines in no definition; the report says so instead of reading as a
    proposal for the whole file."""
    nodes = [node("a", 3, 6), node("b", 5, 8), node("inner", 4, 5), node("c", 21, 30)]
    source = "x\n" * 40
    payload = report.build({"nodes": nodes, "edges": []}, F, source=source)
    summary = payload["summary"]
    assert summary["file_lines"] == 40
    assert summary["lines_in_definitions"] == 16     # 3-8 and 21-30, overlap counted once
    assert summary["lines_outside_definitions"] == 24
    out = text.render(payload)
    assert ("The file has 40 lines; 24 (60%) are outside every definition the survey "
            "records and belong to no part.") in out


def test_report_counts_no_line_past_the_end_of_the_file_and_none_without_its_text() -> None:
    nodes = [node("a", 1, 5), node("late", 8, 50)]
    payload = report.build({"nodes": nodes, "edges": []}, F, source="x\n" * 10)
    assert payload["summary"]["lines_in_definitions"] == 8  # 1-5 and 8-10: the survey is older
    assert payload["summary"]["lines_outside_definitions"] == 2
    unread = report.build({"nodes": nodes, "edges": []}, F)
    assert unread["summary"]["file_lines"] is None
    assert unread["summary"]["lines_in_definitions"] is None
    assert unread["summary"]["lines_outside_definitions"] is None
    assert "The file has" not in text.render(unread)
    whole = report.build({"nodes": [node("a", 1, 10)], "edges": []}, F, source="x\n" * 10)
    assert whole["summary"]["lines_outside_definitions"] == 0
    assert "The file has" not in text.render(whole)


def test_text_report_says_how_the_definitions_were_placed() -> None:
    """The parts come from links only for the definitions that have one; the
    rest are placed by the outside files that use them, or not at all. A file
    whose proposal is 968 placements by outside users and 13 by links must
    not read as a link-based one."""
    nodes, edges = two_features()
    user = node("user", 1, 5, path="pkg/user.py")
    shared = node("shared", 5001, 5005)
    lonely = node("lonely", 6001, 6002)
    nodes += [user, shared, lonely]
    edges += [edge(user, nodes[0]), edge(user, shared)]
    payload = report.build({"nodes": nodes, "edges": edges}, F)
    assert (payload["summary"]["placed_by_same_file_links"],
            payload["summary"]["placed_by_fingerprint"],
            payload["summary"]["placed_by_none"]) == (6, 1, 1)
    assert ("Placed by their links inside the file: 6 definitions; by the outside files "
            "that use them: 1; not placed (unconnected): 1.") in text.render(payload)


# ---------------------------------------------------------------- the verdict


def _two_groups_much_tied_together() -> tuple[list[dict], list[dict]]:
    """Two groups of three with four links across: the best grouping is
    still the two groups, at modularity 0.25."""
    a, a_edges = clique("a", 1)
    b, b_edges = clique("b", 5001)
    across = [edge(a[0], b[0]), edge(a[1], b[1]), edge(a[2], b[2]), edge(a[0], b[1])]
    return a + b, a_edges + b_edges + across


def test_verdict_split_when_two_parts_reach_the_floor_and_the_groups_are_real() -> None:
    nodes, edges = two_features()
    payload = report.build({"nodes": nodes, "edges": edges}, F)
    assert payload["summary"]["verdict"] == "split"
    out = text.render(payload)
    assert "No split is proposed" not in out and "Weak grouping" not in out


def test_verdict_no_split_when_fewer_than_two_parts_reach_the_floor() -> None:
    """One group, or groups that all stay in the file: the report says in
    words that it proposes no split, instead of listing one part."""
    one, one_edges = clique("a", 1)
    payload = report.build({"nodes": one, "edges": one_edges}, F)
    assert payload["summary"]["verdict"] == "no_split"
    assert ("No split is proposed: fewer than two parts reach 200 lines, so the file's own "
            "links give no reason to cut it.") in text.render(payload)
    small, small_edges = [], []
    for i in range(4):
        pair, pair_edges = clique(f"s{i}", 1 + i * 100, n=2, size=30)
        small += pair
        small_edges += pair_edges
    short = report.build({"nodes": small, "edges": small_edges}, F)
    assert [p["role"] for p in short["parts"]] == ["facade"]
    assert short["summary"]["verdict"] == "no_split"
    unlinked = report.build({"nodes": [node("a", 1, 500), node("b", 501, 900)], "edges": []}, F)
    assert unlinked["summary"]["verdict"] == "no_split"  # `unconnected` is not a part to move


def test_verdict_weak_structure_below_the_modularity_of_real_groups() -> None:
    """Two parts reach the floor, but the grouping is barely better than
    chance (below 0.3, under the 0.3 to 0.7 that networks with real groups
    show): the parts are listed, and called a guess."""
    nodes, edges = _two_groups_much_tied_together()
    payload = report.build({"nodes": nodes, "edges": edges}, F)
    assert [p["lines"] for p in payload["parts"]] == [300, 300]
    assert payload["summary"]["modularity"] == 0.25
    assert payload["summary"]["verdict"] == "weak_structure"
    assert ("Weak grouping: modularity 0.25 is below 0.3, under the range where a network "
            "is usually said to have groups (0.3 to 0.7); read the parts as a guess."
            ) in text.render(payload)


def test_text_report_says_which_definitions_stay_for_being_below_the_floor() -> None:
    nodes, edges = two_features()
    pair, pair_edges = clique("s", 5000, n=2, size=10)
    payload = report.build({"nodes": nodes + pair, "edges": edges + pair_edges}, F)
    assert ("2 more are in groups below 200 lines that link to no other part; they stay in "
            "the file (the facade).") in text.render(payload)
    assert "stay in the file" not in text.render(
        report.build({"nodes": nodes, "edges": edges}, F))


# ---------------------------------------------------------------- the verdict at other floors


def _four_groups_of_eighty_lines() -> tuple[list[dict], list[dict]]:
    nodes: list[dict] = []
    edges: list[dict] = []
    for i in range(4):
        pair, pair_edges = clique(f"g{i}", 1 + i * 100, n=2, size=40)
        nodes += pair
        edges += pair_edges
    return nodes, edges


def test_report_says_the_bottom_line_at_a_third_and_at_three_times_the_floor() -> None:
    """The verdict rests on one number the caller chose. The report says what
    it would be at a floor three times smaller and three times larger, so a
    "no split" that a smaller floor would turn into four parts is not read
    as the last word (owner, 2026-12-23)."""
    nodes, edges = _four_groups_of_eighty_lines()
    payload = report.build({"nodes": nodes, "edges": edges}, F)
    summary = payload["summary"]
    assert (summary["verdict"], summary["parts_reaching_floor"]) == ("no_split", 1)
    assert summary["verdict_at_other_floors"] == [
        {"min_part_lines": 67, "verdict": "split", "parts_reaching_floor": 4},
        {"min_part_lines": 600, "verdict": "no_split", "parts_reaching_floor": 0},
    ]
    assert ("This is at --min-part-lines 200. With 67 it would read: a split, 4 parts reach it. "
            "With 600: no split.") in text.render(payload)
    # Asking about other floors leaves the answer for this one as it was.
    assert [(p["role"], p["lines"]) for p in payload["parts"]] == [("facade", 320)]


def test_other_floors_for_a_file_that_splits_at_the_floor_asked() -> None:
    nodes, edges = two_features()
    payload = report.build({"nodes": nodes, "edges": edges}, F)
    assert payload["summary"]["parts_reaching_floor"] == 2
    # At 600 the two groups of 300 lines merge along their one link: one part.
    assert payload["summary"]["verdict_at_other_floors"] == [
        {"min_part_lines": 67, "verdict": "split", "parts_reaching_floor": 2},
        {"min_part_lines": 600, "verdict": "no_split", "parts_reaching_floor": 1},
    ]
    assert ("This is at --min-part-lines 200. With 67 it would read: a split, 2 parts reach it. "
            "With 600: no split.") in text.render(payload)


def test_a_weak_grouping_is_weak_at_every_floor_and_one_part_is_one_part() -> None:
    """The grouping, and so its modularity, does not depend on the floor."""
    nodes, edges = _two_groups_much_tied_together()
    payload = report.build({"nodes": nodes, "edges": edges}, F, min_part_lines=300)
    assert payload["summary"]["verdict_at_other_floors"] == [
        {"min_part_lines": 100, "verdict": "weak_structure", "parts_reaching_floor": 2},
        {"min_part_lines": 900, "verdict": "no_split", "parts_reaching_floor": 0},
    ]
    assert ("This is at --min-part-lines 300. With 100 it would read: a split, 2 parts reach it."
            ) in text.render(payload)
    one, one_edges = clique("a", 1)
    alone = report.build({"nodes": one, "edges": one_edges}, F, min_part_lines=900)
    assert alone["summary"]["verdict_at_other_floors"][0] == {
        "min_part_lines": 300, "verdict": "no_split", "parts_reaching_floor": 1}
    assert ("This is at --min-part-lines 900. With 300 it would read: no split."
            ) in text.render(alone)


def test_no_other_floors_at_a_floor_of_zero() -> None:
    nodes, edges = two_features()
    payload = report.build({"nodes": nodes, "edges": edges}, F, min_part_lines=0)
    assert payload["summary"]["verdict_at_other_floors"] == []
    assert "it would read" not in text.render(payload)

