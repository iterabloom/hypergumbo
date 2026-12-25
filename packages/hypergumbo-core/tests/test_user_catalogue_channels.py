# SPDX-License-Identifier: AGPL-3.0-or-later
"""ADR-0047 ruling 10 (WI-sofov) — the frameworks and dataflow user channels.

RULING 10'S TEST IS "DOES THE FAMILY DESCRIBE THE USER'S WORLD OR THE
LANGUAGE'S", and these two answer it differently, which is why they are wired
differently rather than by one shared rule:

``frameworks`` describes conventions, including in-house ones, and a
``FrameworkPatternDef`` is a COHERENT WHOLE — its detectors, route extraction
and usage patterns are written to agree with each other. So a user file
REPLACES the shipped definition for that framework id rather than merging into
it: half-merging two definitions yields one neither author wrote. That is not
an inconsistency with the io_primitives channel, where rows are keyed by
qualified name and "later wins per row" is well defined.

``dataflow_patterns`` is MIXED and its channel is SECTION-SCOPED. Grammar rows
(node types, field names) are internal by the ``cfg_nodes`` argument — a user
cannot know better than the grammar, and a wrong row silently breaks the CFG,
which silently breaks the taint walk. ``library_patterns`` rows are regexes over
call syntax matched by method name regardless of receiver type, which a user
with an in-house collection type can legitimately extend. So only that section
is read, and the grammar keys in a user file are IGNORED rather than refused —
a user file that also carries them must not break the run, and a test pins that
they have no effect.

BOTH CHANNELS ONLY WIDEN RECOGNITION. Neither can silence a finding, which is
why they ship ahead of the ``function_summaries`` channel: a user-supplied
TERMINATING summary deletes a real finding and needs the
``CAVEAT_USER_SUPPLIED_SANITIZER`` gate before its channel can exist at all.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.catalogue_home import user_channel_files


@pytest.fixture(autouse=True)
def _clean_caches():
    """Both loaders cache, so a test that writes a user file after another test
    already loaded the language would otherwise read the earlier answer."""
    from hypergumbo_core.dataflow import _config_cache
    from hypergumbo_core.framework_patterns import clear_pattern_cache
    _config_cache.clear()
    clear_pattern_cache()
    yield
    _config_cache.clear()
    clear_pattern_cache()


# ------------------------------------------------------- the shared primitive

def test_the_channel_name_comes_from_the_registry(tmp_path) -> None:
    """One join, not four. A family whose channel is renamed cannot leave one
    loader reading the old directory."""
    env = {"XDG_CONFIG_HOME": str(tmp_path)}
    channel = tmp_path / "hypergumbo" / "frameworks.d"
    channel.mkdir(parents=True)
    (channel / "acme.yaml").write_text("id: acme\n")
    assert [p.name for p in user_channel_files("frameworks", env)] == ["acme.yaml"]


def test_a_family_with_no_channel_answers_no_rather_than_raising(tmp_path) -> None:
    """Asking "has the user extended cfg_nodes" is a fair question with the
    answer "no"; raising would make every caller guard the call."""
    assert user_channel_files("cfg_nodes", {"XDG_CONFIG_HOME": str(tmp_path)}) == []


# ------------------------------------------------------------------ frameworks

def test_an_in_house_framework_is_loaded_from_the_user_channel(
    tmp_path, monkeypatch,
) -> None:
    """THE CASE THIS CHANNEL EXISTS FOR: a convention hypergumbo has never
    heard of."""
    from hypergumbo_core.framework_patterns import load_framework_patterns
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    channel = tmp_path / "hypergumbo" / "frameworks.d"
    channel.mkdir(parents=True)
    # WI-hapon: this fixture used to read ``name:`` / ``symbol_patterns:`` /
    # ``decorators:`` -- none of them keys -- and loaded ZERO patterns while
    # the assertion below only asked for "not None". Unread keys are refused
    # now, so the fixture says what an author must write.
    (channel / "acmeweb.yaml").write_text(
        "id: acmeweb\nlanguage: python\n"
        "patterns:\n"
        "  - concept: route\n"
        "    decorator: '^acme\\.route$'\n"
    )
    loaded = load_framework_patterns("acmeweb")
    assert loaded is not None
    assert [p.concept for p in loaded.patterns] == ["route"]


def test_a_user_definition_replaces_the_shipped_one_whole(
    tmp_path, monkeypatch,
) -> None:
    """Replacement, not merge — and asserted, because the alternative is a
    definition neither author wrote."""
    from hypergumbo_core.framework_patterns import load_framework_patterns
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    shipped = load_framework_patterns("fastapi")
    assert shipped is not None, "fixture wrong: fastapi is not shipped"

    channel = tmp_path / "hypergumbo" / "frameworks.d"
    channel.mkdir(parents=True)
    (channel / "fastapi.yaml").write_text(
        "id: fastapi\nlanguage: ruby\npatterns: []\n"
    )
    from hypergumbo_core.framework_patterns import clear_pattern_cache
    clear_pattern_cache()
    mine = load_framework_patterns("fastapi")
    assert mine is not None
    # Wholesale: the user's file decides BOTH fields, so nothing of the
    # shipped definition survives to be half-merged with it.
    assert mine.language == "ruby"
    assert mine.patterns == []
    assert shipped.patterns, "fixture wrong: shipped fastapi had no patterns"


def test_an_unknown_framework_is_still_none(tmp_path, monkeypatch) -> None:
    """CONTROL. The channel must not turn every unknown id into a hit."""
    from hypergumbo_core.framework_patterns import load_framework_patterns
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert load_framework_patterns("no-such-framework-anywhere") is None


def test_shipped_frameworks_still_load_with_no_user_channel(
    tmp_path, monkeypatch,
) -> None:
    """CONTROL, and the one that would catch the worst regression: an empty or
    absent channel must not shadow the 107 shipped definitions."""
    from hypergumbo_core.framework_patterns import load_framework_patterns
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "empty"))
    assert load_framework_patterns("fastapi") is not None


# ------------------------------------------------------------------- dataflow

def _write_user_dataflow(tmp_path: Path, body: str) -> None:
    channel = tmp_path / "hypergumbo" / "dataflow_patterns.d"
    channel.mkdir(parents=True, exist_ok=True)
    (channel / "python.yaml").write_text(body)


def test_user_library_patterns_are_appended(tmp_path, monkeypatch) -> None:
    from hypergumbo_core.dataflow import get_dataflow_config
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    baseline = len(get_dataflow_config("python").library_patterns)

    from hypergumbo_core.dataflow import _config_cache
    _config_cache.clear()
    _write_user_dataflow(tmp_path, (
        "library_patterns:\n"
        "  - pattern: '\\\\.acme_push\\\\('\n"
        "    access_mode: mutate\n"
    ))
    widened = get_dataflow_config("python").library_patterns
    assert len(widened) == baseline + 1
    assert widened[-1]["access_mode"] == "mutate", "user row must be LAST"


def test_the_grammar_section_of_a_user_file_is_ignored(
    tmp_path, monkeypatch,
) -> None:
    """THE SCOPING, ASSERTED. A user file carrying grammar keys must not have
    them take effect — that is the half of this family that stays internal,
    because a wrong node type silently empties the CFG and therefore the taint
    walk. Ignored rather than refused, so such a file does not break the run."""
    from hypergumbo_core.dataflow import get_dataflow_config
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    shipped = get_dataflow_config("python")
    shipped_assignments = list(shipped.assignments)

    from hypergumbo_core.dataflow import _config_cache
    _config_cache.clear()
    _write_user_dataflow(tmp_path, (
        "assignments:\n"
        "  - node_type: totally_made_up_node\n"
        "    field: nonsense\n"
        "library_patterns:\n"
        "  - pattern: '\\\\.acme_push\\\\('\n"
        "    access_mode: mutate\n"
    ))
    after = get_dataflow_config("python")
    assert after.assignments == shipped_assignments, (
        "a user file's grammar rows took effect; the channel is scoped to "
        "library_patterns and granting the whole file hands over the CFG"
    )
    assert len(after.library_patterns) == len(shipped.library_patterns) + 1


def test_a_user_file_for_another_language_is_not_applied(
    tmp_path, monkeypatch,
) -> None:
    """CONTROL. The channel is per-language by filename; a rust file must not
    widen python."""
    from hypergumbo_core.dataflow import _config_cache, get_dataflow_config
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    baseline = len(get_dataflow_config("python").library_patterns)
    _config_cache.clear()
    channel = tmp_path / "hypergumbo" / "dataflow_patterns.d"
    channel.mkdir(parents=True)
    (channel / "rust.yaml").write_text(
        "library_patterns:\n  - pattern: 'x'\n    access_mode: mutate\n")
    assert len(get_dataflow_config("python").library_patterns) == baseline


def test_a_language_with_no_shipped_config_stays_none(
    tmp_path, monkeypatch,
) -> None:
    """CONTROL on the branch order: the user channel widens an existing config
    and does not manufacture one for a language hypergumbo has no rules for."""
    from hypergumbo_core.dataflow import get_dataflow_config
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    assert get_dataflow_config("not-a-language") is None


# ------------------------------------- files named for neither id nor language
#
# A channel file names what it is for by its ``id:`` (frameworks) or its
# ``language:`` (dataflow_patterns, library_signatures) as well as by its file
# name, so a file installed under a name of its own -- a pulled
# ``00-social--<author>--<hash>.yaml`` -- is read. A file that declares
# ``provenance: community`` only adds (ADR-0061 ruling 2).

_ODD = "00-social--aaaaaaaa--bbbbbbbb.yaml"


def _channel(tmp_path: Path, family: str, monkeypatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    channel = tmp_path / "hypergumbo" / f"{family}.d"
    channel.mkdir(parents=True, exist_ok=True)
    return channel


_ROUTE = ("patterns:\n  - concept: {concept}\n"
          "    decorator: '^{name}$'\n")


def test_a_framework_file_is_found_by_its_id(tmp_path, monkeypatch) -> None:
    from hypergumbo_core.framework_patterns import load_framework_patterns
    channel = _channel(tmp_path, "frameworks", monkeypatch)
    (channel / _ODD).write_text(
        "id: acmeweb\nlanguage: python\n" + _ROUTE.format(concept="route", name="acme"))
    loaded = load_framework_patterns("acmeweb")
    assert loaded is not None and [p.concept for p in loaded.patterns] == ["route"]


def test_a_community_framework_file_adds_to_the_shipped_one(tmp_path, monkeypatch) -> None:
    from hypergumbo_core.framework_patterns import clear_pattern_cache, load_framework_patterns
    shipped = load_framework_patterns("fastapi")
    assert shipped is not None and shipped.patterns
    clear_pattern_cache()
    channel = _channel(tmp_path, "frameworks", monkeypatch)
    (channel / _ODD).write_text(
        "provenance: community\nid: fastapi\nlanguage: ruby\n"
        + _ROUTE.format(concept="zz_pulled", name="zz"))
    merged = load_framework_patterns("fastapi")
    assert merged is not None
    assert merged.language == shipped.language, "a community file replaced the definition"
    assert [p.concept for p in merged.patterns] == [
        *(p.concept for p in shipped.patterns), "zz_pulled"]


def _shipped_ids_with_their_own_evidence() -> "list[str]":
    """Every shipped framework id whose file sets ``evidence:`` or ``imports:``."""
    import yaml

    from hypergumbo_core.framework_patterns import get_frameworks_dir
    found = []
    for path in sorted(get_frameworks_dir().glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if data.get("evidence") or data.get("imports"):
            found.append(path.stem)
    return found


def test_some_shipped_definition_sets_each_of_evidence_and_imports() -> None:
    """Reach: the test below has both kinds to hold."""
    from hypergumbo_core.framework_patterns import load_framework_patterns
    loaded = [load_framework_patterns(i) for i in _shipped_ids_with_their_own_evidence()]
    assert any(d is not None and d.evidence == "dependency" for d in loaded)
    assert any(d is not None and d.imports for d in loaded)


@pytest.mark.parametrize("framework_id", _shipped_ids_with_their_own_evidence())
def test_a_community_file_leaves_the_shipped_evidence_rule_in_force(
        framework_id, tmp_path, monkeypatch) -> None:
    """A community file for a shipped id adds rows and changes nothing else:
    what counts as evidence of the framework (``evidence:``, ``imports:``)
    stays the shipped definition's, whatever the community file says there.
    Losing ``evidence: dependency`` makes the label gate ask for an import
    a file-convention framework never has, which REMOVES matches."""
    from hypergumbo_core.framework_patterns import (
        _LabelGate,
        clear_pattern_cache,
        load_framework_patterns,
    )
    shipped = load_framework_patterns(framework_id)
    assert shipped is not None
    clear_pattern_cache()
    channel = _channel(tmp_path, "frameworks", monkeypatch)
    theirs = "import" if shipped.evidence == "dependency" else "dependency"
    (channel / _ODD).write_text(
        f"provenance: community\nid: {framework_id}\nlanguage: {shipped.language}\n"
        f"evidence: {theirs}\nimports: [zz_not_the_framework]\n"
        + _ROUTE.format(concept="zz_pulled", name="zz"))
    merged = load_framework_patterns(framework_id)
    assert merged is not None and merged.patterns[-1].concept == "zz_pulled"
    assert (merged.evidence, merged.imports) == (shipped.evidence, shipped.imports)
    # The same, where it decides a match: the gate asks the same of both.
    assert (_LabelGate([merged], [], [])._needs_import
            == _LabelGate([shipped], [], [])._needs_import)


def test_community_files_stand_alone_and_follow_the_users_own(tmp_path, monkeypatch) -> None:
    from hypergumbo_core.framework_patterns import clear_pattern_cache, load_framework_patterns
    channel = _channel(tmp_path, "frameworks", monkeypatch)
    for i in (1, 2):
        (channel / f"00-social--{i}.yaml").write_text(
            "provenance: community\nid: inhouse\nlanguage: python\n"
            + _ROUTE.format(concept=f"c{i}", name=f"n{i}"))
    alone = load_framework_patterns("inhouse")
    assert alone is not None and [p.concept for p in alone.patterns] == ["c1", "c2"]
    clear_pattern_cache()
    (channel / "inhouse.yaml").write_text(
        "id: inhouse\nlanguage: python\n" + _ROUTE.format(concept="mine", name="m"))
    with_mine = load_framework_patterns("inhouse")
    assert with_mine is not None
    assert [p.concept for p in with_mine.patterns] == ["mine", "c1", "c2"]


def test_usage_rows_of_a_file_found_by_its_id_are_counted(tmp_path, monkeypatch) -> None:
    from hypergumbo_core.framework_patterns import usage_row_names_call
    channel = _channel(tmp_path, "frameworks", monkeypatch)
    assert not usage_row_names_call("zz_register_handler", "python")
    from hypergumbo_core.framework_patterns import clear_pattern_cache
    clear_pattern_cache()
    (channel / _ODD).write_text(
        "provenance: community\nid: zzusage\nlanguage: python\n"
        "patterns:\n  - concept: handler\n    usage:\n"
        "      kind: '^call$'\n      name: '^zz_register_handler$'\n")
    # A file with no ``id:`` is still named by its file name, and an ``id:``
    # that is not text names nothing.
    (channel / "noid.yaml").write_text("language: python\npatterns: []\n")
    (channel / "numid.yaml").write_text("id: [1]\nlanguage: python\npatterns: []\n")
    assert usage_row_names_call("zz_register_handler", "python")


def test_dataflow_file_found_by_language_and_community_rows_come_last(
    tmp_path, monkeypatch,
) -> None:
    from hypergumbo_core.dataflow import _config_cache, get_dataflow_config
    baseline = len(get_dataflow_config("python").library_patterns)
    _config_cache.clear()
    channel = _channel(tmp_path, "dataflow_patterns", monkeypatch)
    (channel / "00-social--a.yaml").write_text(
        "provenance: community\nlanguage: python\nlibrary_patterns:\n"
        "  - pattern: 'community'\n    access_mode: read\n")
    (channel / "zz-mine.yaml").write_text(
        "language: python\nlibrary_patterns:\n"
        "  - pattern: 'mine'\n    access_mode: mutate\n")
    (channel / "00-social--b.yaml").write_text(
        "provenance: community\nlanguage: rust\nlibrary_patterns:\n"
        "  - pattern: 'rust'\n    access_mode: read\n")
    rows = get_dataflow_config("python").library_patterns
    assert len(rows) == baseline + 2
    assert [r["pattern"] for r in rows[-2:]] == ["mine", "community"]


def test_library_signatures_found_by_language_community_only_adds(
    tmp_path, monkeypatch,
) -> None:
    from hypergumbo_core.library_signatures import load_library_signatures
    load_library_signatures.cache_clear()
    shipped = load_library_signatures("go")
    key = next(iter(shipped))
    load_library_signatures.cache_clear()
    channel = _channel(tmp_path, "library_signatures", monkeypatch)
    (channel / _ODD).write_text(
        "provenance: community\nlanguage: go\nsignatures:\n"
        f"  {key}: pulled.Displaced\n  zz.Pulled: pulled.Added\n")
    (channel / "mine-go.yaml").write_text(
        "language: go\nsignatures:\n  zz.Mine: mine.Type\n  zz.Pulled: mine.Wins\n")
    try:
        rows = load_library_signatures("go")
        assert rows[key] == shipped[key], "a community row displaced a built-in one"
        assert rows["zz.Mine"] == "mine.Type"
        assert rows["zz.Pulled"] == "mine.Wins", "the user's own row must win"
        assert "zz.Pulled" in rows and load_library_signatures("rust").get("zz.Mine") is None
    finally:
        load_library_signatures.cache_clear()
