# SPDX-License-Identifier: AGPL-3.0-or-later
"""A catalogue row of the user's that names no call is reported, not ignored.

A source, sink or sanitizer row is the user's statement that their code calls
something. When no call matches -- a misspelled module, a function filed under
the wrong language, a name the analyzer spells differently -- the row derives
nothing, and a claim about its label or zone ends ``inconclusive`` or
``confirmed`` for a reason the output never names. These tests pin the census
(:func:`taint.user_rows_matching_no_call`) and what it must not report: a row
that matches, a shipped row, and a callee-seeded row matched by a declaration.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_core.taint import (
    load_full_taint_catalog,
    user_rows_in_unanalysed_languages,
    user_rows_matching_no_call,
)

_SOURCES = """\
taint_label: customer_data
sources:
  python:
    - module: crm.client
      functions: [fetch_record]
    - module: crm.klient
      functions: [fetch_record_typo]
    - module: app
      functions: [handler]
      start_at: callee
  go:
    - module: crm
      functions: [Fetch]
"""

_SINKS = """\
zone: audit_log
trust_level: untrusted
sinks:
  python:
    - module: audit
      functions: [record, never_called]
"""

_SANITIZERS = """\
transforms:
  - input_taint: customer_data
    output_taint: redacted
    functions:
      python:
        - privacy.Redactor.redact
        - privacy.Redactor.never_called
"""

_EDGES = [
    {"src": "python:app.py:1-9:handler:function",
     "dst": "python:crm.client:0-0:fetch_record:external_symbol",
     "type": "calls", "is_resolved": True},
    {"src": "python:app.py:1-9:handler:function",
     "dst": "python:audit:0-0:record:external_symbol",
     "type": "calls", "is_resolved": True},
    {"src": "python:app.py:1-9:handler:function",
     "dst": "python:privacy.Redactor:0-0:redact:external_symbol",
     "type": "calls", "is_resolved": True,
     "meta": {"call_construct": "method"}},
]


def _catalog(tmp_path: Path):
    files = {}
    for name, text in (
        ("sources.yaml", _SOURCES), ("sinks.yaml", _SINKS),
        ("sanitizers.yaml", _SANITIZERS),
    ):
        files[name] = tmp_path / name
        files[name].write_text(text, encoding="utf-8")
    return load_full_taint_catalog(
        cli_source_paths=[files["sources.yaml"]],
        cli_sink_paths=[files["sinks.yaml"]],
        cli_sanitizer_paths=[files["sanitizers.yaml"]],
    )


def test_only_the_rows_no_call_matches_are_reported(tmp_path: Path) -> None:
    unmatched = user_rows_matching_no_call(
        _catalog(tmp_path), "python", _EDGES, frozenset())
    assert [(row.role, row.qualified_name, row.declares) for row in unmatched] == [
        ("source", "crm.klient.fetch_record_typo", "customer_data"),
        ("source", "app.handler", "customer_data"),
        ("sink", "audit.never_called", "audit_log"),
        ("sanitizer", "privacy.Redactor.never_called", "customer_data"),
    ]
    assert all(row.language == "python" for row in unmatched)


def test_a_declared_entry_point_nothing_calls_is_named_as_that(
    tmp_path: Path,
) -> None:
    """``app.handler`` is declared and has no caller: the name is right.

    A callee-seeded row mints only where a call reaches it (INV-zuhig), so
    the row derives nothing here, and the report says which kind of nothing.
    """
    unmatched = user_rows_matching_no_call(
        _catalog(tmp_path), "python", _EDGES, frozenset())
    (row,) = [r for r in unmatched if r.qualified_name == "app.handler"]
    assert row.declared_but_never_called
    assert not any(
        r.declared_but_never_called for r in unmatched if r is not row)


def test_a_called_entry_point_is_matched(tmp_path: Path) -> None:
    edges = [*_EDGES, {
        "src": "python:main.py:1-3:main:function",
        "dst": "python:app.py:1-9:handler:function",
        "type": "calls", "is_resolved": True,
    }]
    unmatched = user_rows_matching_no_call(
        _catalog(tmp_path), "python", edges, frozenset())
    assert "app.handler" not in {row.qualified_name for row in unmatched}


def test_with_no_calls_every_user_row_is_reported_and_no_shipped_one(
    tmp_path: Path,
) -> None:
    catalog = _catalog(tmp_path)
    unmatched = user_rows_matching_no_call(catalog, "python", [], frozenset())
    assert {row.qualified_name for row in unmatched} == {
        "crm.client.fetch_record", "crm.klient.fetch_record_typo", "app.handler",
        "audit.record", "audit.never_called",
        "privacy.Redactor.redact", "privacy.Redactor.never_called",
    }
    # The shipped python catalogue has hundreds of rows; none is the user's.
    assert len(catalog.sources_for_language("python")) > len(unmatched)


def test_a_catalogue_with_no_user_layer_reports_nothing() -> None:
    catalog = load_full_taint_catalog()
    assert user_rows_matching_no_call(catalog, "python", [], frozenset()) == []
    assert user_rows_in_unanalysed_languages(catalog, ()) == {}


def test_rows_for_a_language_the_run_never_reached_are_counted_apart(
    tmp_path: Path,
) -> None:
    """A row under ``go:`` in a Python repository was never asked anything."""
    catalog = _catalog(tmp_path)
    assert user_rows_in_unanalysed_languages(catalog, ["python"]) == {"go": 1}
    assert user_rows_in_unanalysed_languages(catalog, ["python", "go"]) == {}


def test_a_row_serialises_for_the_json_view(tmp_path: Path) -> None:
    row = user_rows_matching_no_call(
        _catalog(tmp_path), "python", _EDGES, frozenset())[0]
    assert row.to_dict() == {
        "role": "source", "language": "python",
        "qualified_name": "crm.klient.fetch_record_typo",
        "declares": "customer_data", "named_for_this_run": True,
        "declared_but_never_called": False,
        "same_name_calls_recorded_under": [],
    }


def test_a_wrong_module_is_answered_with_the_module_the_call_was_recorded_under(
    tmp_path: Path,
) -> None:
    """The row has the function right and the module wrong; say the right one."""
    wrong = tmp_path / "wrong.yaml"
    wrong.write_text(
        "taint_label: customer_data\nsources:\n  python:\n"
        "    - module: crm.klient\n      functions: [fetch_record]\n",
        encoding="utf-8")
    catalog = load_full_taint_catalog(cli_source_paths=[wrong])
    (row,) = user_rows_matching_no_call(catalog, "python", _EDGES, frozenset())
    assert row.qualified_name == "crm.klient.fetch_record"
    assert row.same_name_calls_recorded_under == ("crm.client",)


# ---------------------------------------------------------------------------
# End to end: the verdict, the text note and the JSON view
# ---------------------------------------------------------------------------

_APP = '''\
def main(argv):
    handler(argv[1], argv[2])


def handler(payload, path):
    save(payload, path)


def webhook(payload, path):
    save(payload, path)


def save(data, path):
    with open(path, "w") as f:
        f.write(data)
'''

_ENTRY_ROW = """\
taint_label: customer_data
sources:
  python:
    - module: app
      functions: [{name}]
      start_at: callee
"""

_CLAIM = """\
claims:
  - id: no-customer-data-to-disk
    text: customer data never reaches the filesystem
    constraint:
      taint_flow:
        source_taint: customer_data
        prohibited_sink_zone: host_fs
"""


def _run(tmp_path: Path, monkeypatch, capsys, *flags: str, name: str,
         channel: bool = False) -> "tuple[int, str]":
    """Run verify-claims on the one-file repo with a source row naming ``name``.

    The row arrives by ``--taint-sources``, or with ``channel`` from the
    user's own ``taint_sources.d/``.
    """
    from hypergumbo_core.cli import main

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(_APP, encoding="utf-8")
    claims = tmp_path / "claims.yaml"
    claims.write_text(_CLAIM, encoding="utf-8")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    argv = ["verify-claims", str(repo), "--claims", str(claims), *flags]
    if channel:
        home = tmp_path / "config" / "hypergumbo" / "taint_sources.d"
        home.mkdir(parents=True)
        (home / "mine.yaml").write_text(
            _ENTRY_ROW.format(name=name), encoding="utf-8")
    else:
        row = tmp_path / "sources.yaml"
        row.write_text(_ENTRY_ROW.format(name=name), encoding="utf-8")
        argv += ["--taint-sources", str(row)]
    code = main(argv)
    return code, capsys.readouterr().out


def test_the_correct_row_is_a_violation(tmp_path, monkeypatch, capsys) -> None:
    """The control: with the name spelled right the flow is found."""
    code, out = _run(tmp_path, monkeypatch, capsys, name="handler")
    assert code == 1
    assert "matched no call" not in out


def test_a_misspelled_row_named_for_the_run_cannot_confirm_unqualified(
    tmp_path, monkeypatch, capsys,
) -> None:
    """One wrong letter must not turn exit 1 into a plain exit 0.

    The row was handed to this run about this repository, so its matching
    nothing bears on the claim: the verdict is qualified (exit 3) and names
    the row.
    """
    import json

    code, out = _run(
        tmp_path, monkeypatch, capsys, "--format", "json", name="handlr")
    envelope = json.loads(out)
    assert code == 3
    (verdict,) = envelope["verdicts"]
    assert verdict["verdict"] == "confirmed_with_caveats"
    (caveat,) = [
        c for c in verdict["caveats"] if c["kind"] == "unmatched_user_row"]
    assert caveat["entries"] == ["python:app.handlr [source/customer_data]"]
    assert envelope["unmatched_user_rows"] == {
        "rows": [{
            "role": "source", "language": "python",
            "qualified_name": "app.handlr", "declares": "customer_data",
            "named_for_this_run": True, "declared_but_never_called": False,
            "same_name_calls_recorded_under": [],
        }],
        "languages_not_analysed": {},
    }


def test_an_entry_point_nothing_calls_qualifies_the_verdict_and_says_why(
    tmp_path, monkeypatch, capsys,
) -> None:
    """``webhook`` is spelled right and nothing in the repository calls it.

    The row mints nothing (INV-zuhig), so the claim is clean; the verdict is
    qualified and both views say the function is declared and never called,
    which is a different repair from a misspelling.
    """
    code, out = _run(tmp_path, monkeypatch, capsys, name="webhook")
    assert code == 3
    assert "Declared here and never called: python:app.webhook" in out
    assert "app.webhook  (customer_data)  -- declared here, never called" in out
    assert "takes effect only where a call" in out


def test_the_text_view_names_the_row(tmp_path, monkeypatch, capsys) -> None:
    code, out = _run(tmp_path, monkeypatch, capsys, name="handlr")
    assert code == 3
    assert "CAVEAT (unmatched_user_row)" in out
    assert "1 catalogue row(s) of yours matched no call" in out
    assert "source     python  app.handlr  (customer_data)" in out


def test_a_row_from_the_users_own_directory_is_noted_and_does_not_qualify(
    tmp_path, monkeypatch, capsys,
) -> None:
    """A persistent ``taint_sources.d/`` holds rows for many repositories.

    A row there that matches nothing here is reported, but it is not a
    statement about this repository, so the verdict stays what it was.
    """
    code, out = _run(tmp_path, monkeypatch, capsys, name="handlr", channel=True)
    assert code == 0
    assert "CAVEAT (unmatched_user_row)" not in out
    assert "1 catalogue row(s) of yours matched no call" in out


def test_a_run_with_no_user_rows_says_nothing(
    tmp_path, monkeypatch, capsys,
) -> None:
    import json

    from hypergumbo_core.cli import main

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(_APP, encoding="utf-8")
    claims = tmp_path / "claims.yaml"
    claims.write_text(
        _CLAIM.replace("customer_data", "host_secret"), encoding="utf-8")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    main(["verify-claims", str(repo), "--claims", str(claims)])
    assert "matched no call" not in capsys.readouterr().out
    main(["verify-claims", str(repo), "--claims", str(claims), "--json"])
    assert json.loads(capsys.readouterr().out)["unmatched_user_rows"] == {
        "rows": [], "languages_not_analysed": {},
    }


def test_the_text_note_says_where_the_functions_calls_were_recorded() -> None:
    """The repair for a wrong ``module:`` is printed under the row."""
    from hypergumbo_core.taint import UnmatchedUserRow
    from hypergumbo_core.verify_claims import render_unmatched_user_rows_text

    row = UnmatchedUserRow(
        "source", "python", "crm.klient.fetch_record", "customer_data", True,
        same_name_calls_recorded_under=("crm.client",))
    lines = render_unmatched_user_rows_text([row], {"go": 2})
    assert "  source     python  crm.klient.fetch_record  (customer_data)" in lines
    assert (
        "      calls named fetch_record are recorded under module: crm.client"
        in lines)
    assert any("asked nothing: go (2)." in line for line in lines)
    assert render_unmatched_user_rows_text([], {}) == []
