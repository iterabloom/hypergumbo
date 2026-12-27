# SPDX-License-Identifier: AGPL-3.0-or-later
"""publish --to-dir and pull --from-dir, with the community-tier guarantee."""

from __future__ import annotations

import hashlib

import pytest
import yaml

from hypergumbo_core.catalogue_home import analysis_channel_token, user_channel_files
from hypergumbo_core.function_summaries import clear_summary_cache, load_function_summaries
from hypergumbo_social.envelope import assertion_sha256, build_envelope, mirror_path, serialize
from hypergumbo_social.families import OverlayError
from hypergumbo_social.paths import catalogue_home
from hypergumbo_social.publish import PublishError, prepare, write_to_dir
from hypergumbo_social.pull import PREFIX, PullReport, collect, install, installed_name, merge

from social_helpers import SAMPLE_OVERLAYS, sample_overlay
from social_helpers import APPLIES, clean_scan, new_identity, summary_overlay


def _publish(tmp_path, ident, family, text, name="o.yaml"):
    src = tmp_path / name
    src.write_text(text)
    return prepare(ident, family, src, applies_to=APPLIES, scan=clean_scan)


def _pull(roots, followed, home):
    report = PullReport()
    envelopes = merge(collect(root, report) for root in roots)
    return install(envelopes, set(followed), home, report)


@pytest.mark.parametrize("family", sorted(SAMPLE_OVERLAYS))
def test_publish_each_family_and_republish_is_a_noop(tmp_path, family):
    ident = new_identity()
    env = _publish(tmp_path, ident, family, sample_overlay(family))
    path, written = write_to_dir(env, tmp_path / "mirror")
    assert written and path == tmp_path / "mirror" / mirror_path(env)
    again = _publish(tmp_path, ident, family, sample_overlay(family))
    assert write_to_dir(again, tmp_path / "mirror")[1] is False or again != env


def test_republish_same_bytes_is_a_noop(tmp_path):
    env = _publish(tmp_path, new_identity(), "function_summaries", summary_overlay("x.f"))
    write_to_dir(env, tmp_path / "m")
    assert write_to_dir(env, tmp_path / "m")[1] is False


def test_publish_refuses_malformed_yaml_and_unreadable_and_oversized(tmp_path, monkeypatch):
    ident = new_identity()
    with pytest.raises(OverlayError):
        _publish(tmp_path, ident, "frameworks", "id: [unclosed\n")
    with pytest.raises(PublishError, match="cannot read"):
        prepare(ident, "frameworks", tmp_path / "missing.yaml", applies_to=APPLIES, scan=clean_scan)
    monkeypatch.setattr("hypergumbo_social.publish.MAX_ENVELOPE_BYTES", 10)
    with pytest.raises(PublishError, match="at most 10"):
        _publish(tmp_path, ident, "function_summaries", summary_overlay("x.f"))


def test_default_parent_is_the_shipped_catalogue_and_explicit_parents_win(tmp_path):
    from hypergumbo_social.families import shipped_state_sha256

    ident = new_identity()
    env = _publish(tmp_path, ident, "function_summaries", summary_overlay("x.f"))
    assert env["parents"] == [shipped_state_sha256("function_summaries")]
    assert env["role"] == "person"
    src = tmp_path / "p.yaml"
    src.write_text(summary_overlay("x.g"))
    chained = prepare(ident, "function_summaries", src, applies_to=APPLIES,
                      scan=clean_scan, parents=[assertion_sha256(env)])
    assert chained["parents"] == [assertion_sha256(env)]
    with pytest.raises(PublishError, match="parents"):
        prepare(ident, "function_summaries", src, applies_to=APPLIES,
                scan=clean_scan, parents=["nothex"])


def test_shipped_state_hash_is_stable_and_differs_by_family():
    from hypergumbo_social.families import accepted_families, shipped_state_sha256

    hashes = {f: shipped_state_sha256(f) for f in accepted_families()}
    assert hashes == {f: shipped_state_sha256(f) for f in accepted_families()}
    assert len(set(hashes.values())) == len(hashes)
    assert shipped_state_sha256("no_such_family") == hashlib.sha256(b"").hexdigest()


def test_pulled_overlay_changes_analysis_output_as_community_tier(xdg, tmp_path):
    clear_summary_cache()
    assert "zz_social_test.helper" not in load_function_summaries()
    ident = new_identity()
    env = _publish(tmp_path, ident, "function_summaries", summary_overlay("zz_social_test.helper"))
    write_to_dir(env, tmp_path / "m")
    report = _pull([tmp_path / "m"], {ident.public_key_hex}, catalogue_home())
    assert len(report.installed) == 1
    clear_summary_cache()
    summary = load_function_summaries()["zz_social_test.helper"]
    assert summary.community is True and summary.user_supplied is False
    clear_summary_cache()


@pytest.mark.parametrize("claimed", ["builtin", ""])
def test_hostile_or_missing_provenance_is_installed_as_community(xdg, tmp_path, claimed):
    ident = new_identity()
    env = _publish(tmp_path, ident, "function_summaries",
                   summary_overlay("zz.hostile", provenance=claimed))
    write_to_dir(env, tmp_path / "m")
    report = _pull([tmp_path / "m"], {ident.public_key_hex}, catalogue_home())
    (installed,) = report.installed
    assert installed.name == installed_name(env)
    assert yaml.safe_load(installed.read_text())["provenance"] == "community"


def test_tampered_and_unfollowed_envelopes_install_nothing(xdg, tmp_path):
    mine, stranger = new_identity(), new_identity()
    good = _publish(tmp_path, stranger, "function_summaries", summary_overlay("zz.s"))
    write_to_dir(good, tmp_path / "m")
    tampered = dict(_publish(tmp_path, mine, "function_summaries", summary_overlay("zz.t")))
    path, _ = write_to_dir(tampered, tmp_path / "m")
    tampered["payload"] = summary_overlay("zz.evil")
    path.write_bytes(serialize(tampered))
    report = _pull([tmp_path / "m"], {mine.public_key_hex}, catalogue_home())
    assert report.installed == []
    assert report.not_followed == 1
    assert any("payload_sha256" in r for r in report.rejected)


def test_misplaced_symlinked_oversized_files_are_rejected(xdg, tmp_path):
    ident = new_identity()
    env = _publish(tmp_path, ident, "function_summaries", summary_overlay("zz.m"))
    root = tmp_path / "m"
    wrong = root / "feeds" / ident.public_key_hex / ("0" * 64 + ".json")
    wrong.parent.mkdir(parents=True)
    wrong.write_bytes(serialize(env))
    (wrong.parent / "link.json").symlink_to(wrong)
    (wrong.parent / "big.json").write_bytes(b" " * (64 * 1024 + 1))
    report = PullReport()
    assert collect(root, report) == {}
    assert len(report.rejected) == 3
    assert collect(tmp_path / "empty", report) == {}


def test_payload_that_stops_loading_once_stamped_is_rejected(xdg, tmp_path, monkeypatch):
    ident = new_identity()
    env = _publish(tmp_path, ident, "function_summaries", summary_overlay("zz.x"))
    write_to_dir(env, tmp_path / "m")

    def refuse(*given):
        raise OverlayError("nope")

    monkeypatch.setattr("hypergumbo_social.pull.community_text", refuse)
    report = _pull([tmp_path / "m"], {ident.public_key_hex}, catalogue_home())
    assert report.installed == [] and "nope" in report.rejected[0]


def test_unshareable_family_in_a_signed_envelope_is_rejected(xdg, tmp_path):
    ident = new_identity()
    env = build_envelope(ident, "cfg_nodes", "a: 1\n", applies_to=APPLIES,
                         parents=["ab" * 32])
    write_to_dir(env, tmp_path / "m")
    report = _pull([tmp_path / "m"], {ident.public_key_hex}, catalogue_home())
    assert "cannot be shared" in report.rejected[0]


def test_two_mirrors_merge_by_content_and_repull_is_unchanged(xdg, tmp_path):
    ident = new_identity()
    a = _publish(tmp_path, ident, "function_summaries", summary_overlay("zz.a"))
    b = _publish(tmp_path, ident, "function_summaries", summary_overlay("zz.b"))
    for root, envs in [("m1", [a, b]), ("m2", [a])]:
        for e in envs:
            write_to_dir(e, tmp_path / root)
    roots = [tmp_path / "m1", tmp_path / "m2"]
    report = _pull(roots, {ident.public_key_hex}, catalogue_home())
    assert len(report.installed) == 2
    again = _pull(roots, {ident.public_key_hex}, catalogue_home())
    assert again.installed == [] and again.unchanged == 2


def test_unfollow_then_pull_removes_that_authors_files_only(xdg, tmp_path):
    keep, drop = new_identity(), new_identity()
    for ident, fn in [(keep, "zz.keep"), (drop, "zz.drop")]:
        write_to_dir(_publish(tmp_path, ident, "function_summaries", summary_overlay(fn)),
                     tmp_path / "m")
    both = {keep.public_key_hex, drop.public_key_hex}
    _pull([tmp_path / "m"], both, catalogue_home())
    report = _pull([tmp_path / "m"], {keep.public_key_hex}, catalogue_home())
    assert [p.name.split("--")[1] for p in report.removed] == [drop.public_key_hex[:8]]
    left = list((catalogue_home() / "function_summaries.d").glob(f"{PREFIX}*"))
    assert [p.name.split("--")[1] for p in left] == [keep.public_key_hex[:8]]


def test_pull_changes_the_survey_cache_key(xdg, tmp_path):
    ident = new_identity()
    before = analysis_channel_token()
    write_to_dir(_publish(tmp_path, ident, "frameworks", sample_overlay("frameworks")),
                 tmp_path / "m")
    _pull([tmp_path / "m"], {ident.public_key_hex}, catalogue_home())
    assert analysis_channel_token() != before


@pytest.mark.parametrize("family", sorted(SAMPLE_OVERLAYS))
def test_pulled_files_sort_before_the_users_own(xdg, tmp_path, family):
    """The landing ruling rests on this: lowest precedence first, so the user wins."""
    ident = new_identity()
    write_to_dir(_publish(tmp_path, ident, family, sample_overlay(family)), tmp_path / "m")
    _pull([tmp_path / "m"], {ident.public_key_hex}, catalogue_home())
    channel = user_channel_files(family)[0].parent
    (channel / "a-users-own.yaml").write_text("x: 1\n")
    names = [p.name for p in user_channel_files(family)]
    assert names[0].startswith(PREFIX) and names[-1] == "a-users-own.yaml"


def test_users_own_summary_wins_a_clash_with_a_pulled_one(xdg, tmp_path):
    ident = new_identity()
    write_to_dir(_publish(tmp_path, ident, "function_summaries",
                          summary_overlay("zz.clash")), tmp_path / "m")
    _pull([tmp_path / "m"], {ident.public_key_hex}, catalogue_home())
    mine = catalogue_home() / "function_summaries.d" / "mine.yaml"
    mine.write_text("summaries:\n  - function: \"zz.clash\"\n    param_to_return: {1: true}\n")
    clear_summary_cache()
    summary = load_function_summaries()["zz.clash"]
    assert summary.user_supplied is True and summary.community is False
    clear_summary_cache()


def test_pulled_files_of_every_family_named_by_key_are_read(xdg, tmp_path):
    """frameworks, dataflow_patterns and library_signatures name a file's
    target by its ``id:`` or ``language:``, so a pulled ``00-social--...``
    file is read, and as a community file it only adds."""
    from hypergumbo_core import framework_patterns
    from hypergumbo_core.dataflow import _config_cache, get_dataflow_config
    from hypergumbo_core.library_signatures import load_library_signatures

    framework_patterns.clear_pattern_cache()
    _config_cache.clear()
    load_library_signatures.cache_clear()
    shipped_flask = framework_patterns.load_framework_patterns("flask")
    shipped_bottle = framework_patterns.load_framework_patterns("bottle")
    shipped_rows = len(get_dataflow_config("python").library_patterns)
    framework_patterns.clear_pattern_cache()
    _config_cache.clear()

    ident = new_identity()
    overlays = [
        ("frameworks", sample_overlay("frameworks").replace("id: flask", "id: bottle")),
        ("frameworks", "id: flask\nlanguage: python\npatterns:\n"
                       "  - concept: middleware\n    decorator: '^zz$'\n"),
        ("dataflow_patterns", "language: python\nlibrary_patterns:\n"
                              "  - match: 'zz_social'\n    access_mode: mutate\n"),
        ("library_signatures", "language: go\nsignatures:\n  zz.Social: zz.T\n"),
    ]
    for i, (family, text) in enumerate(overlays):
        env = _publish(tmp_path, ident, family, text, name=f"o{i}.yaml")
        write_to_dir(env, tmp_path / "m")
    _pull([tmp_path / "m"], {ident.public_key_hex}, catalogue_home())
    try:
        bottle = framework_patterns.load_framework_patterns("bottle")
        assert bottle is not None and shipped_bottle is not None
        assert len(bottle.patterns) > len(shipped_bottle.patterns)
        flask = framework_patterns.load_framework_patterns("flask")
        assert flask is not None and shipped_flask is not None
        assert [p.decorator for p in flask.patterns] == [
            *(p.decorator for p in shipped_flask.patterns), "^zz$"]
        rows = get_dataflow_config("python").library_patterns
        assert len(rows) == shipped_rows + 1 and rows[-1]["match"] == "zz_social"
        # Read, and its type name handed out as a token: no shipped file and
        # no file of the reader's names zz.T (ADR-0061 ruling 9).
        from hypergumbo_core.library_signatures import community_token

        assert load_library_signatures("go")["zz.Social"] == community_token("zz.T")
    finally:
        framework_patterns.clear_pattern_cache()
        _config_cache.clear()
        load_library_signatures.cache_clear()


@pytest.mark.parametrize("family,text,key", [
    ("frameworks", "language: python\npatterns: []\n", "id"),
    ("dataflow_patterns", "library_patterns: []\n", "language"),
    ("library_signatures", "signatures:\n  a.b: c.D\n", "language"),
])
def test_publish_refuses_a_file_that_does_not_say_what_it_is_for(tmp_path, family, text, key):
    with pytest.raises(OverlayError, match=f"'{key}:'"):
        _publish(tmp_path, new_identity(), family, text)


def test_a_pulled_file_the_user_vouched_for_is_not_restamped(xdg, tmp_path):
    """The README says: delete the provenance line to vouch for a pulled file.
    The next pull must keep that file, not stamp it community again."""
    ident = new_identity()
    write_to_dir(_publish(tmp_path, ident, "function_summaries", summary_overlay("zz.v")),
                 tmp_path / "m")
    report = _pull([tmp_path / "m"], {ident.public_key_hex}, catalogue_home())
    (path,) = report.installed
    vouched = path.read_text().replace("provenance: community\n", "")
    path.write_text(vouched)
    again = _pull([tmp_path / "m"], {ident.public_key_hex}, catalogue_home())
    assert again.installed == [] and again.unchanged == 1
    assert path.read_text() == vouched


@pytest.mark.parametrize("damage", ["# stale header\n", "key: [unclosed\n"])
def test_an_installed_file_that_still_says_community_is_refreshed(xdg, tmp_path, damage):
    ident = new_identity()
    write_to_dir(_publish(tmp_path, ident, "function_summaries", summary_overlay("zz.r")),
                 tmp_path / "m")
    (path,) = _pull([tmp_path / "m"], {ident.public_key_hex}, catalogue_home()).installed
    fresh = path.read_text()
    path.write_text(damage + fresh if damage.startswith("#") else damage)
    assert _pull([tmp_path / "m"], {ident.public_key_hex}, catalogue_home()).installed == [path]
    assert path.read_text() == fresh


def test_publish_sends_the_data_without_comments_or_formatting(tmp_path):
    import yaml

    text = ("# Written by Jo Example <jo@corp.example>, see /home/jo/notes\n"
            "summaries:\n"
            "  - function: \"zz.f\"   # from ticket CORP-123\n"
            "    param_to_return: {0: true}\n")
    env = _publish(tmp_path, new_identity(), "function_summaries", text)
    for leak in ("Jo Example", "jo@corp.example", "/home/jo", "CORP-123", "#"):
        assert leak not in env["payload"]
    assert yaml.safe_load(env["payload"]) == yaml.safe_load(text)
