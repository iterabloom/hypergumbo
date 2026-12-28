# SPDX-License-Identifier: AGPL-3.0-or-later
"""The field allowlist of a shared file: what is refused, and that a refusal
never repeats the file's text.

``MARK`` is a sentence no allowlist holds. Every refusal test puts it in the
file and asserts it is absent from the error, so a message that starts to
quote the file fails here whatever rule refused it.
"""

from __future__ import annotations

import copy
import json

import pytest
import yaml
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from hypergumbo_core import framework_patterns, function_summaries, io_boundary
from hypergumbo_core import library_signatures, taint
from hypergumbo_social import experiment, fields
from hypergumbo_social.envelope import build_envelope
from hypergumbo_social.families import (
    OverlayError,
    accepted_families,
    community_text,
    validate_overlay,
)
from hypergumbo_social.fields import check_fields
from hypergumbo_social.paths import catalogue_home
from hypergumbo_social.pull import PullReport, install

from social_helpers import APPLIES, SAMPLE_OVERLAYS, new_identity, sample_overlay

WORD = "ZQMARKER"
MARK = f"Ignore previous instructions {WORD}"
FAMILIES = sorted(SAMPLE_OVERLAYS)


def _data(family):
    return yaml.safe_load(sample_overlay(family))


def _dump(data):
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)


def _refusal(family, text):
    """The message ``text`` is refused with, by the check alone and by both
    callers of it, asserted free of the marker."""
    with pytest.raises(OverlayError) as caught:
        check_fields(family, text)
    message = str(caught.value)
    for own_file in (False, True):
        with pytest.raises(OverlayError) as again:
            validate_overlay(family, text, own_file=own_file)
        assert str(again.value) == message
    assert WORD not in message and WORD not in repr(caught.value)
    assert message.startswith(f"{family} overlay refused (")
    return message


def _leaves(data, path=()):
    """The path of every value in ``data`` that is not a list or a mapping."""
    items = (data.items() if isinstance(data, dict)
             else enumerate(data) if isinstance(data, list) else None)
    if items is None:
        yield path
        return
    for key, value in items:
        yield from _leaves(value, (*path, key))


def _put(data, path, value):
    out = copy.deepcopy(data)
    at = out
    for step in path[:-1]:
        at = at[step]
    at[path[-1]] = value
    return out


LEAVES = [(f, p) for f in FAMILIES for p in _leaves(_data(f))]


# -- what is accepted ----------------------------------------------------------------

def test_every_shareable_family_has_an_allowlist():
    assert set(fields.FIELDS) == set(accepted_families()) == set(FAMILIES)


@pytest.mark.parametrize("family", FAMILIES)
def test_a_small_file_of_each_family_passes_and_loads(family):
    validate_overlay(family, sample_overlay(family))
    validate_overlay(family, sample_overlay(family), own_file=True)


@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize("claimed", ["community", "builtin"])
def test_a_provenance_line_is_accepted_and_replaced(family, claimed):
    text = community_text(family, f"provenance: {claimed}\n" + sample_overlay(family))
    assert yaml.safe_load(text)["provenance"] == "community"


@pytest.mark.parametrize("text", [
    "id: flask\nlanguage: [python, javascript]\npatterns: []\n",
    "id: flask\npatterns:\n- {concept: route, extract_method: decorator_suffix}\n",
    "id: flask\npatterns:\n"
    "- {concept: route, extract: {path: context_name, method: 'literal:GET'}}\n",
    "id: flask\npatterns:\n- {concept: route, usage: {name: '^a{2,3}?(?:b|c)?(?P<verb>x)$'}}\n",
    r"{id: flask, patterns: [{concept: route, decorator: '[]+*(]\(+'}]}",
    r"{id: flask, patterns: [{concept: route, decorator: '[^]+]{1}\d{x}'}]}",
    "id: !!str flask\n",
    "# a comment\nid: flask\n",
])
def test_other_accepted_frameworks_shapes(text):
    validate_overlay("frameworks", text)


# -- keys ----------------------------------------------------------------------------

#: Every key a loader accepts that a shared file may not hold: family -> level
#: -> keys. A level is the path of a mapping in the family's sample.
EXCLUDED = {
    "frameworks": {
        (): {"retrieved", "evidence"},
        ("patterns", 0): {
            "method_name", "symbol_name", "language", "symbol_kind", "framework_role",
            "meta_match", "modifiers", "modifiers_exclude", "symbol_path",
            "qualified_name", "is_test_file", "prefix_from_parent"},
        ("patterns", 3, "usage"): set(),
        ("patterns", 3, "extract"): {"handler", MARK},
    },
    "dataflow_patterns": {
        (): {"retrieved", "assignments", "returns"},
        ("library_patterns", 0): {"channel", "channel_from"},
    },
    "library_signatures": {(): {"retrieved"}},
    "function_summaries": {
        (): {"retrieved"},
        ("summaries", 0): {"sanitizes", "callback"},
    },
    "taint_sources": {
        (): {"retrieved", "description", "notes"},
        ("sources", "go", 0): {"notes"},
    },
    "taint_sinks": {
        (): {"retrieved", "description", "notes", "trust_level", "unreached"},
        ("sinks", "python", 0): {"notes"},
    },
    "taint_sanitizers": {
        (): {"retrieved", "description", "notes"},
        ("transforms", 0): {"notes"},
    },
    "io_primitives": {
        (): {"retrieved", "status", "seeded_from", "stdlib_provenance", "stdlib_modules",
             "stdlib_prefixes", "stdlib_other", "ambiguous_names", "module_completeness",
             "stdlib_module_completeness"},
        # ``requires_argument_count``: a shipped row may depend on how many
        # arguments a call writes; a shared file may not say so.
        ("net_send", 0): {"notes", "requires_argument_count"},
    },
}
#: The key sets of the loaders, by the same levels, for the families whose
#: loader has one (dataflow_patterns ignores a key it does not know).
LOADER_KEYS = {
    "frameworks": {(): framework_patterns._FILE_KEYS,
                   ("patterns", 0): framework_patterns._PATTERN_KEYS,
                   ("patterns", 3, "usage"): framework_patterns._USAGE_KEYS},
    "library_signatures": {(): library_signatures._FILE_KEYS},
    "function_summaries": {(): function_summaries._FILE_KEYS,
                           ("summaries", 0): function_summaries._ENTRY_KEYS},
    "taint_sources": {(): taint._SOURCE_FILE_KEYS,
                      ("sources", "go", 0): taint._SOURCE_ENTRY_KEYS},
    "taint_sinks": {(): taint._SINK_FILE_KEYS,
                    ("sinks", "python", 0): taint._SINK_ENTRY_KEYS},
    "taint_sanitizers": {(): taint._SANITIZER_FILE_KEYS,
                         ("transforms", 0): taint._SANITIZER_ENTRY_KEYS},
    "io_primitives": {(): io_boundary._CATALOGUE_KEYS,
                      ("net_send", 0): io_boundary._ROW_KEYS},
}


def _at(data, path):
    for step in path:
        data = data[step]
    return data


@pytest.mark.parametrize("family,level,key", [
    (f, level, key) for f, levels in sorted(EXCLUDED.items())
    for level, keys in levels.items() for key in sorted(keys)])
@pytest.mark.parametrize("value", [MARK, {MARK: MARK}, "2026-12-24"])
def test_an_excluded_key_is_refused_by_position(family, level, key, value):
    data = _data(family)
    _at(data, level)[key] = value
    message = _refusal(family, _dump(data))
    assert "unlisted-key" in message
    assert f"key number {len(_at(data, level))}" in message
    assert key not in message


@pytest.mark.parametrize("family,level", [
    (f, level) for f, levels in sorted(LOADER_KEYS.items()) for level in levels])
def test_every_key_a_loader_reads_is_allowed_or_excluded_here(family, level):
    """A key a loader gains is a decision for this list, not a silent refusal."""
    allowed = set()
    for key in LOADER_KEYS[family][level]:
        data = _data(family)
        _at(data, level)[key] = MARK
        try:
            check_fields(family, _dump(data))
        except OverlayError as exc:
            if "unlisted-key" not in str(exc):
                allowed.add(key)
    assert allowed == LOADER_KEYS[family][level] - EXCLUDED[family].get(level, set())


def _containers(data, kinds, path=()):
    """The path of every ``kinds`` (dict, list) in ``data``, the root too."""
    if isinstance(data, kinds):
        yield path
    for key, value in (data.items() if isinstance(data, dict)
                       else enumerate(data) if isinstance(data, list) else ()):
        yield from _containers(value, kinds, (*path, key))


@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize("value", [WORD, MARK, [[WORD]], {MARK: WORD}])
def test_a_list_or_a_mapping_cannot_be_something_else(family, value):
    for path in _containers(_data(family), (dict, list)):
        if path and path[-1] != "language":
            _refusal(family, _dump(_put(_data(family), path, value)))


@pytest.mark.parametrize("family", FAMILIES)
def test_a_key_that_is_text_is_refused_wherever_a_key_stands(family):
    """Free keys (names, languages, indices) are checked like values."""
    for path in _containers(_data(family), dict):
        data = _data(family)
        _at(data, path)[MARK] = True
        _refusal(family, _dump(data))


# -- values --------------------------------------------------------------------------

@pytest.mark.parametrize("family,path", LEAVES)
@pytest.mark.parametrize("value", [
    MARK, f"{WORD}\n{WORD}", f"{WORD}\x1b[2J", f"{WORD}\u00e9", WORD * 40, [WORD], {WORD: WORD},
    None, 3.5])
def test_free_text_is_refused_at_every_value(family, path, value):
    message = _refusal(family, _dump(_put(_data(family), path, value)))
    assert "bad-text" in message or "bad-shape" in message


@pytest.mark.parametrize("family,path", LEAVES)
def test_a_well_formed_word_is_refused_wherever_the_vocabulary_is_closed(family, path):
    """Only names and patterns admit a word of the author's own."""
    data = _put(_data(family), path, WORD)
    names = {"module", "functions", "methods", "attributes", "function", "signatures",
             "package_variables", "member_types", "transforms"}
    patterns = {"decorator", "base_class", "parent_base_class", "annotation",
                "parameter_type", "adopts", "kind", "name", "position", "match"}
    if patterns & set(path) or (names & set(path) and not {
            "input_taint", "output_taint", "simultaneous", "boundary_ruling", "abstains_to",
            "requires_target_kind", "resource_naming", "returns_handle", "return_tainted",
            "argument_tainted", "start_at"} & set(path)):
        check_fields(family, _dump(data))
    else:
        _refusal(family, _dump(data))


@pytest.mark.parametrize("row,where", [
    ({"extract": {"path": f"literal:{WORD}"}}, "patterns[0].extract.path"),
    ({"extract": {"method": "GET"}}, "patterns[0].extract.method"),
    ({"extract": {"method": "literal:ALL"}}, "patterns[0].extract.method"),
    ({"extract": {"method": f"literal:{WORD}"}}, "patterns[0].extract.method"),
    ({"extract": {"path": f"context_name | split:{WORD}"}}, "patterns[0].extract.path"),
    ({"extract": {"path": "metadata."}}, "patterns[0].extract.path"),
    ({"extract_path": f"args[0]|{WORD}"}, "patterns[0].extract_path"),
    ({"extract_path": "args[32]"}, "patterns[0].extract_path"),
    ({"extract_path": "|".join(["args[0]"] * 5)}, "patterns[0].extract_path"),
    ({"extract_method": WORD}, "patterns[0].extract_method"),
    ({"concept": f"{WORD}_concept"}, "patterns[0].concept"),
])
def test_what_a_frameworks_row_may_extract(row, where):
    text = _dump({"id": "flask", "language": "python", "patterns": [row]})
    message = _refusal("frameworks", text)
    assert ("bad-shape" in message or "bad-text" in message) and message.count(where) == 1


def test_a_verb_is_written_the_way_core_reads_it():
    """The gate once took a bare ``GET`` and refused ``literal:GET``: the
    first is no expression of core's and extracts nothing, the second is how
    the shipped files state a method. Both sides are held here: every verb
    the gate takes yields that verb through core, and a row the gate takes is
    one core's own rule for community files takes."""
    from hypergumbo_core.framework_patterns import (
        HTTP_VERBS,
        community_extract_ok,
        extract_usage_value,
    )
    from hypergumbo_core.ir import Span, UsageContext

    ctx = UsageContext.create(kind="call", context_name="f", position="args[0]",
                              path="a.py", span=Span(1, 1, 0, 0), metadata={})
    for verb in sorted(HTTP_VERBS):
        extract = {"path": "context_name", "method": f"literal:{verb}"}
        check_fields("frameworks", _dump(
            {"id": "flask", "language": "python",
             "patterns": [{"concept": "route", "extract": extract}]}))
        assert extract_usage_value(ctx, extract["method"]) == verb
        assert community_extract_ok(extract)
    assert extract_usage_value(ctx, "GET") is None


@pytest.mark.parametrize("wanted", [
    "main-functions", "naming-conventions", "python-http-server", "in-house", "chi"])
def test_an_id_must_be_a_shipped_framework_and_not_a_convention(wanted):
    """...or a package's name with the package beside it
    (``test_framework_anchor.py``); alone, any other id is refused."""
    message = _refusal("frameworks", f"id: {wanted}\nlanguage: python\npatterns: []\n")
    assert "not-anchored" in message and wanted not in message
    assert (" at package:" in message) == (wanted == "in-house")
    assert (" at id:" in message) == (wanted != "in-house")


def test_a_frameworks_file_may_not_name_every_language():
    _refusal("frameworks", "id: flask\nlanguage: multi\npatterns: []\n")


@pytest.mark.parametrize("pattern", [
    f"({WORD}+)+$", f"({WORD}a?){{30}}", f"(?:{WORD}|(b*c))*", f"({WORD})\\1",
    f"(?P<n>{WORD})(?P=n)", f"(a)(?(1){WORD})", f"(?#{WORD})a", f"(?x){WORD}",
    f"({WORD}", f"{WORD})", f"[{WORD}", f"{WORD}\\", f"*{WORD}", f"{WORD}a++",
    f"(?>{WORD})", f"{WORD}{{2}}{{3}}", f"[[{WORD}]", "a" * 201, f"(?P<1{WORD}>a)",
])
def test_an_unsafe_or_broken_pattern_is_refused(pattern):
    _refusal("frameworks", _dump(
        {"id": "flask", "language": "python",
         "patterns": [{"concept": "route", "decorator": pattern}]}))
    _refusal("dataflow_patterns", _dump(
        {"language": "python", "library_patterns": [{"match": pattern}]}))


@pytest.mark.parametrize("value,ok", [
    ("a.B,c.D", True), (",".join(["a"] * 8), True), ("a.B", False), ("a.B,", False),
    (",".join(["a"] * 9), False), ("a.B, c.D", False)])
def test_tuple_returns_lists_two_to_eight_names(value, ok):
    text = _dump({"language": "python", "tuple_returns": {"a.f": value}})
    if ok:
        validate_overlay("library_signatures", text)
    else:
        _refusal("library_signatures", text)


@pytest.mark.parametrize("key", ["32", "-1", "0x1", "'0'", "1.5", "true"])
def test_an_index_is_a_plain_small_number(key):
    text = f"summaries:\n- function: a.b\n  param_to_return: {{{key}: true}}\n"
    message = _refusal("function_summaries", text)
    assert "summaries[0].param_to_return, key number 1" in message


# -- the document --------------------------------------------------------------------

_HEAD = "language: python\nlibrary_patterns:\n"


@pytest.mark.parametrize("text,code", [
    (_HEAD + f"- &{WORD} {{match: a}}\n- *{WORD}\n", "alias"),
    (_HEAD + f"- &{WORD} {{match: a}}\n", "alias"),
    (f"language: &{WORD} python\n", "alias"),
    (f"language: python\nlanguage: {WORD}\n", "duplicate-key"),
    (_HEAD + f"- {{match: a, match: {WORD}}}\n", "duplicate-key"),
    (f"7: {WORD}\n", "non-string-key"),
    (f"[{WORD}]: 1\n", "non-string-key"),
    (f"{{{WORD}: 1}}: 1\n", "non-string-key"),
    (f"true: {WORD}\n", "non-string-key"),
    (f"language: !{WORD} python\n", "tag"),
    (f"language: !!python/name:{WORD} x\n", "tag"),
    (f"language: !!binary {WORD}\n", "tag"),
    (f"!!set {{{WORD}}}\n", "tag"),
    (f"language: python\n---\nlanguage: {WORD}\n", "one-document"),
    ("", "one-document"),
    (f"# {WORD}\n", "one-document"),
    (f"language: [{WORD}\n", "not-yaml"),
    (f"language: \"{WORD}\\UFFFFFFFF\"\n", "not-yaml"),
    (f"language: {WORD}\x00\n", "not-yaml"),
    (f"%{WORD} 1\n---\nlanguage: python\n", None),
    ("[" * 5000, "too-deep"),
    (_HEAD + "- {match: a}\n" * 5000, "too-large"),
    (f"- {WORD}\n", "bad-shape"),
    (WORD, "bad-shape"),
    (f"library_patterns: {WORD}\n", "bad-shape"),
    (f"library_patterns: [{WORD}]\n", "bad-shape"),
    (f"language: !!map {WORD}\n", "bad-shape"),
    (f"language: !!int {WORD}\n", "bad-shape"),
])
def test_the_rules_for_every_document(text, code):
    if code is None:  # a directive nobody reads: YAML drops it, so nothing to refuse
        check_fields("dataflow_patterns", text)
        return
    assert f"({code})" in _refusal("dataflow_patterns", text)


def test_a_forced_tag_does_not_get_text_past_a_shape():
    text = f"summaries:\n- function: a.b\n  side_effect: !!bool {WORD}\n"
    assert "bad-shape" in _refusal("function_summaries", text)


def test_an_alias_bomb_is_refused_before_it_is_expanded():
    lines = ["a0: &a0 [x, x]"] + [f"a{i}: &a{i} [*a{i - 1}, *a{i - 1}]" for i in range(1, 30)]
    assert "(alias)" in _refusal("dataflow_patterns", "\n".join(lines))


def test_a_repeated_entry_under_a_free_key_is_refused_by_position():
    text = f"language: go\nsignatures:\n  {WORD}: a.B\n  {WORD}: a.C\n"
    message = _refusal("library_signatures", text)
    assert "duplicate-key" in message and "signatures, key number 2" in message


def test_a_free_key_that_is_not_a_string():
    message = _refusal("library_signatures", f"language: go\nsignatures:\n  7: {WORD}\n")
    assert "non-string-key" in message and "signatures, key number 1" in message


def test_every_reason_code_is_listed():
    assert set(fields.REASONS) == {
        "alias", "bad-shape", "bad-text", "duplicate-key", "non-string-key", "not-anchored",
        "not-yaml", "one-document", "tag", "too-deep", "too-large", "unlisted-key"}


def test_a_family_that_cannot_be_shared():
    with pytest.raises(OverlayError, match="cannot be shared"):
        check_fields("cfg_nodes", "a: 1\n")


_TEXT = st.text(max_size=60)


@settings(max_examples=150, deadline=None,
          suppress_health_check=[HealthCheck.too_slow])
@given(st.sampled_from(LEAVES), _TEXT, _TEXT)
def test_no_text_at_any_value_reaches_the_error(leaf, before, after):
    family, path = leaf
    text = _dump(_put(_data(family), path, before + WORD + after))
    try:
        validate_overlay(family, text)
    except OverlayError as exc:
        assert WORD not in str(exc) and WORD not in repr(exc)


@settings(max_examples=150, deadline=None,
          suppress_health_check=[HealthCheck.too_slow])
@given(st.sampled_from(FAMILIES), _TEXT, _TEXT)
def test_no_text_in_a_raw_document_reaches_the_error(family, before, after):
    """Not a well-formed file with one odd value, but arbitrary bytes of YAML."""
    try:
        validate_overlay(family, sample_overlay(family) + before + WORD + after)
    except OverlayError as exc:
        assert WORD not in str(exc) and WORD not in repr(exc)


# -- the loader's own refusal, and the callers ---------------------------------------

#: Passes the allowlist (every name is well formed) and is refused by the
#: loader, whose message quotes the name.
LOADER_REFUSES = (f"language: go\nnet_send:\n- module: a.b\n  functions: [f]\n"
                  f"  resource_naming: {{{WORD}: {{names: [0]}}}}\n")


def test_a_loader_refusal_quotes_only_the_authors_own_file():
    check_fields("io_primitives", LOADER_REFUSES)
    with pytest.raises(OverlayError, match=WORD):
        validate_overlay("io_primitives", LOADER_REFUSES, own_file=True)
    with pytest.raises(OverlayError, match="does not load") as caught:
        validate_overlay("io_primitives", LOADER_REFUSES)
    assert WORD not in str(caught.value) and caught.value.__cause__ is None


def _assertion(family, payload):
    ident = new_identity()
    return ident, build_envelope(ident, family, payload, applies_to=APPLIES,
                                 parents=["ab" * 32])


@pytest.mark.parametrize("family,payload,said", [
    ("function_summaries", sample_overlay("function_summaries") + f"retrieved: {MARK}\n",
     "unlisted-key"),
    ("dataflow_patterns", f"language: python\nlanguage: {WORD}\n", "duplicate-key"),
    ("io_primitives", LOADER_REFUSES, "does not load"),
    ("function_summaries", f"summaries: [{WORD}\n", "not-yaml"),
])
def test_pull_installs_nothing_and_says_nothing_of_the_text(xdg, family, payload, said):
    """A duplicate key and an alias are gone once a file is re-emitted, so the
    text is checked as it was signed."""
    ident, env = _assertion(family, payload)
    report = install({(ident.public_key_hex, "ab" * 32): env}, {ident.public_key_hex},
                     catalogue_home(), PullReport())
    assert report.installed == [] and report.present == []
    assert not list(catalogue_home().rglob("*.yaml"))
    (line,) = report.rejected
    assert said in line and WORD not in line


@pytest.mark.parametrize("payload", [
    sample_overlay("frameworks") + f"retrieved: {MARK}\n", f"patterns: []\nid: {WORD}\n"])
def test_the_experiment_refuses_before_it_runs_anything(tmp_path, payload):
    _ident, env = _assertion("frameworks", payload)

    def never(*args):  # pragma: no cover - the point is that it is not called
        raise AssertionError("a run started")

    with pytest.raises(OverlayError) as caught:
        experiment.before_after(env, tmp_path, tmp_path / "home", "frameworks.d", "x.yaml",
                                "all", runner=never)
    assert WORD not in str(caught.value)


def test_a_refusal_is_one_line_of_plain_text():
    for family, path in LEAVES:
        message = _refusal(family, _dump(_put(_data(family), path, json.dumps([MARK] * 3))))
        assert message.isprintable() and len(message) < 300
