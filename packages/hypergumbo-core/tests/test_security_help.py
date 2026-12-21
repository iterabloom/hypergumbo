# SPDX-License-Identifier: AGPL-3.0-or-later
"""The security commands' help is generated from what the analysis reads.

A label the help lists and the validator refuses, or a row key the loader
accepts and the help omits, is the defect these tests exist for: each list in
``security_help`` is compared with the structure it claims to describe.
"""

from __future__ import annotations

import pytest
import yaml

from hypergumbo_core import security_help, security_show, taint
from hypergumbo_core.cli import build_parser, main


def _verify_claims_parser():
    parser = build_parser()
    for action in parser._actions:
        choices = getattr(action, "choices", None)
        if isinstance(choices, dict) and "verify-claims" in choices:
            return choices["verify-claims"]
    raise AssertionError("no verify-claims subparser")  # pragma: no cover


@pytest.fixture(scope="module")
def verify_claims_help() -> str:
    return _verify_claims_parser().format_help()


def test_the_labels_and_zones_are_the_shipped_catalogues() -> None:
    catalog = taint.load_builtin_taint_catalog()
    assert set(security_help.source_labels()) == set(catalog.all_source_labels())
    assert set(security_help.sink_zones()) == set(catalog.all_sink_zones())


def test_each_label_names_every_boundary_that_derives_it() -> None:
    labels = security_help.source_labels()
    for boundary, label in taint.AUTO_SOURCE_LABEL_MAP.items():
        assert boundary in labels[label]
    zones = security_help.sink_zones()
    for boundary, (zone, _trust) in taint.AUTO_SINK_ZONE_MAP.items():
        assert boundary in zones[zone]


def test_every_row_key_the_loader_accepts_is_explained() -> None:
    assert set(security_help.ROW_KEY_MEANING["source"]) == set(
        taint._SOURCE_ENTRY_KEYS)
    assert set(security_help.ROW_KEY_MEANING["sink"]) == set(
        taint._SINK_ENTRY_KEYS)
    assert set(security_help.ROW_KEY_MEANING["sanitizer"]) == set(
        taint._SANITIZER_ENTRY_KEYS)


def test_the_example_rows_in_the_help_load(tmp_path) -> None:
    """The three example files are real: the loader accepts each as written."""
    blocks = security_help._ROW_EXAMPLES.split("\n\n")
    assert len(blocks) == 3
    paths = []
    for index, block in enumerate(blocks):
        heading, body = block.split("\n", 1)
        assert heading.startswith("A ")
        path = tmp_path / f"{index}.yaml"
        path.write_text(
            "\n".join(line[2:] for line in body.splitlines()) + "\n",
            encoding="utf-8")
        paths.append(path)
    catalog = taint.load_full_taint_catalog(
        cli_source_paths=[paths[0]], cli_sink_paths=[paths[1]],
        cli_sanitizer_paths=[paths[2]])
    assert "customer_data" in catalog.all_source_labels()
    assert "audit_log" in catalog.all_sink_zones()
    assert [row.qualified_name for row in catalog._user_sanitizers["python"]] == [
        "privacy.Redactor.redact"]


def test_the_method_per_language_is_the_registry_and_the_catalogue() -> None:
    from hypergumbo_core.dataflow_scope import (
        ensure_def_use_extractors_registered,
        registered_ddg_languages,
    )

    ensure_def_use_extractors_registered()
    methods = security_show.taint_methods()
    assert set(methods.value) <= set(registered_ddg_languages())
    assert not set(methods.value) & set(methods.call_path)
    assert methods.of("python") == "value"
    assert methods.of("cpp") == "call_path"
    assert methods.of("php") == "none"
    catalog = taint.load_builtin_taint_catalog()
    for language in (*methods.value, *methods.call_path):
        assert catalog.sources_for_language(language)
        assert catalog.sinks_for_language(language)


def test_the_languages_typed_into_the_help_are_the_derived_ones() -> None:
    """The help cannot load the catalogue, so it holds a copy; hold it equal."""
    methods = security_show.taint_methods()
    assert security_help.HELP_TAINT_METHODS == {
        "value": methods.value, "call_path": methods.call_path,
    }
    assert security_show.show_vocabulary() == security_help.taint_vocabulary_help()
    for language in ("python", "cpp", "php"):
        assert security_help.typed_taint_method(language) == methods.of(language)


def test_the_help_half_names_nothing_that_loads_the_catalogue() -> None:
    """``security_help`` is reached by every command's parser.

    A catalogue load imports every analyzer plug-in module, so no function of
    this module may name one that does, a module-level table included.
    """
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(security_help))
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    names |= {
        alias.name for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) for alias in node.names
    }
    assert not names & {
        "load_builtin_taint_catalog", "load_full_taint_catalog", "load_catalog",
        "compute_dataflow_scope", "taint_methods", "SHOW_TOPICS",
    }


def test_the_parser_does_not_build_the_taint_block() -> None:
    """Built when help is printed: the parser keeps the marker until then."""
    parser = _verify_claims_parser()
    assert security_help.EPILOG_MARKER in parser.epilog
    assert security_help.EPILOG_MARKER not in parser.format_help()
    assert security_help.EPILOG_MARKER in parser.epilog


def test_the_help_lists_the_vocabulary_the_method_and_the_row_keys(
    verify_claims_help: str,
) -> None:
    for name in (*security_help.source_labels(), *security_help.sink_zones()):
        assert f"  {name} " in verify_claims_help
    for meanings in security_help.ROW_KEY_MEANING.values():
        for key in meanings:
            assert f"    {key}: " in verify_claims_help
    methods = security_show.taint_methods()
    assert ", ".join(methods.value) in verify_claims_help
    assert ", ".join(methods.call_path) in verify_claims_help
    assert "Call path only" in verify_claims_help
    assert "--format json" in verify_claims_help
    assert "unmatched_user_rows" in verify_claims_help


def test_the_help_names_no_file_a_pip_install_lacks() -> None:
    """Every help page: a ``docs/`` path is a dead reference for a pip user.

    ``catalog-inventory --guide`` may say which repository page it is the
    same as; that line names the command that prints it.
    """
    parser = build_parser()
    pages = [parser.format_help()]
    for action in parser._actions:
        choices = getattr(action, "choices", None)
        if isinstance(choices, dict):
            pages += [sub.format_help() for sub in set(choices.values())]
    offenders = [
        line.strip() for page in pages for line in page.splitlines()
        if ("docs/CATALOGUES.md" in line or "docs/concept-axes.md" in line)
        and "rendered from this" not in line and "same page" not in line
    ]
    assert offenders == []


@pytest.mark.parametrize("topic", sorted(security_show.SHOW_TOPICS))
def test_each_topic_prints_and_needs_no_claims_file(topic: str, capsys) -> None:
    assert main(["verify-claims", "--show", topic]) == 0
    out = capsys.readouterr().out
    assert len(out.splitlines()) > 10
    assert set(security_help.SHOW_TOPIC_SUMMARY) == set(security_show.SHOW_TOPICS)


def test_show_with_no_topic_lists_them(capsys) -> None:
    assert main(["verify-claims", "--show"]) == 0
    out = capsys.readouterr().out
    for topic in security_show.SHOW_TOPICS:
        assert f"  {topic} " in out


def test_an_unknown_topic_is_refused(capsys) -> None:
    assert main(["verify-claims", "--show", "overlay"]) == 2
    err = capsys.readouterr().err
    assert "Did you mean: overlays?" in err
    assert "example-claims" in err


def test_claims_is_still_required_without_show(capsys) -> None:
    assert main(["verify-claims"]) == 2
    assert "--claims FILE is required" in capsys.readouterr().err


def test_the_starter_claims_are_a_valid_claims_file(tmp_path, capsys) -> None:
    """What ``--show example-claims > claims.yaml`` writes loads and validates."""
    from hypergumbo_core.verify_claims import (
        load_claims,
        validate_taint_flow_vocabulary,
    )

    assert main(["verify-claims", "--show", "example-claims"]) == 0
    printed = capsys.readouterr().out
    assert printed == security_show.show_example_claims()
    path = tmp_path / "claims.yaml"
    path.write_text(printed, encoding="utf-8")
    claims = load_claims(path)
    assert len(claims) >= 6
    catalog = taint.load_builtin_taint_catalog()
    validate_taint_flow_vocabulary(
        claims, catalog.all_source_labels(), catalog.all_sink_zones())


def test_the_overlay_list_is_what_ships(capsys) -> None:
    described = {o["name"]: o for o in security_show.overlay_descriptions()}
    assert set(described) == set(taint.shipped_taint_overlays())
    gecko = described["gecko_ipc"]
    assert gecko["labels"] == ["ipc_message"]
    assert "raw_memory_copy" in gecko["zones"] and len(gecko["zones"]) == 4
    assert gecko["languages"] == ["cpp"] and gecko["follows_values"]
    assert main(["verify-claims", "--show", "overlays"]) == 0
    out = capsys.readouterr().out
    for zone in gecko["zones"]:
        assert zone in out
    assert "You cannot add an overlay" in out


def test_an_unknown_overlay_points_at_the_list() -> None:
    with pytest.raises(taint.TaintCatalogError, match="--show overlays"):
        taint.shipped_taint_overlay_paths(["gecko"])


def test_every_boundary_type_is_described(capsys) -> None:
    from hypergumbo_core.io_boundary_types import all_io_boundary_names

    out = security_show.show_boundaries()
    for name in all_io_boundary_names():
        assert f"\n{name}" in out


def test_the_catalogue_guide_prints_from_the_installation(capsys) -> None:
    from hypergumbo_core.catalogues_doc import render_catalogues_markdown
    from hypergumbo_core.security_help import for_reader

    assert main(["catalog-inventory", "--guide"]) == 0
    assert capsys.readouterr().out == (
        for_reader(render_catalogues_markdown()) + "\n")


def test_the_shipped_documents_parse() -> None:
    assert "claims" in yaml.safe_load(security_show.show_example_claims())
    assert security_show.show_scope().lstrip().startswith(("#", "<!--"))


def test_the_top_level_help_shows_a_security_workflow() -> None:
    text = build_parser().format_help()
    start = text.index("Security review")
    block = text[start:text.index("positional arguments", start)]
    for command in (
        "hypergumbo io-boundaries .",
        "hypergumbo verify-claims --show example-claims > claims.yaml",
        "hypergumbo verify-claims --claims claims.yaml .",
        "hypergumbo explain NAME",
        "hypergumbo verify-claims --help",
    ):
        assert command in block


def test_the_io_boundaries_help_explains_its_tags() -> None:
    parser = build_parser()
    for action in parser._actions:
        choices = getattr(action, "choices", None)
        if isinstance(choices, dict) and "io-boundaries" in choices:
            text = choices["io-boundaries"].format_help()
    for tag in ("[tier-N NAME]", "[HIGH RISK]", "external_potential", "exits 2"):
        assert tag in text
