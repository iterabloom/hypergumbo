# SPDX-License-Identifier: AGPL-3.0-or-later
"""What an evidence record says about the catalogue files its run rested on."""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path

import pytest

from hypergumbo_social import cli, experiment
from hypergumbo_social.envelope import (
    EnvelopeError,
    build_envelope,
    parse,
    verify_envelope,
)
from hypergumbo_social.evidence import (
    CATALOGUE_FORM,
    MAX_CATALOGUE_FILES,
    build_evidence,
    describe,
    evidence_body,
)
from hypergumbo_social.families import stamp_community
from hypergumbo_social.paths import catalogue_home, store_dir
from hypergumbo_social.pull import find_assertion, installed_name

from social_helpers import sample_overlay
from social_helpers import APPLIES, clean_scan, new_identity, summary_overlay

IDENT = new_identity()
SUBJECT = build_envelope(IDENT, "function_summaries", summary_overlay("x.f"),
                         applies_to=APPLIES, parents=["ab" * 32])
COUNTS = dict.fromkeys(("before", "after", "removed", "added", "true_findings_lost",
                        "reviewed", "reviewed_of"), 1)
FILES = [{"family": "frameworks", "tier": "yours", "sha256": "ee" * 32},
         {"family": "frameworks", "tier": "community", "assertion": "aa" * 32},
         {"family": "frameworks", "tier": "community", "assertion": "cc" * 32},
         {"family": "library_signatures", "tier": "community", "assertion": "bb" * 32}]


def body(level, files=FILES, **over):
    kwargs = {"disclosure": level, "conclusion": "supports", "executed": True,
              "counts": COUNTS, "adjudication": "human", "adjudication_detail": "read",
              "environment": {"hypergumbo_version": "1", "catalogue_state": "cd" * 32,
                              "command": "dead-code-maybe"},
              "observed": [], "reproduction": "x", "repository": {"url": "u", "commit": "c"},
              "catalogue": files}
    kwargs.update(over)
    return evidence_body(SUBJECT, **kwargs)


def record(level, **over):
    return build_evidence(IDENT, body(level, **over), created_day="2026-12-23")


# -- the field at each disclosure level ----------------------------------------------

def test_low_levels_carry_no_catalogue_and_need_none():
    for level in ("minimal", "quantitative"):
        assert CATALOGUE_FORM[level] is None
        assert record(level, files=None)["catalogue"] is None
        assert record(level)["catalogue"] is None


def test_contextual_counts_files_by_family_and_tier_and_names_none():
    cat = record("contextual")["catalogue"]
    assert cat == {"form": "counted", "files": [
        {"family": "frameworks", "tier": "community", "count": 2},
        {"family": "frameworks", "tier": "yours", "count": 1},
        {"family": "library_signatures", "tier": "community", "count": 1}]}
    assert "aa" * 32 not in str(cat) and "ee" * 32 not in str(cat)


@pytest.mark.parametrize("level", ["sanitized", "full"])
def test_sanitized_and_full_name_each_file_sorted_and_once(level):
    doubled = [*FILES, dict(FILES[1])]
    cat = record(level, files=list(reversed(doubled)))["catalogue"]
    assert cat["form"] == "named"
    assert cat["files"] == sorted(FILES, key=lambda f: (
        f["family"], f["tier"], f.get("assertion", ""), f.get("sha256", "")))


def test_an_empty_list_says_the_run_read_no_channel_file():
    assert record("contextual", files=[])["catalogue"] == {"form": "counted", "files": []}
    assert record("full", files=[])["catalogue"] == {"form": "named", "files": []}


def test_a_level_that_carries_it_requires_it_and_caps_what_it_names():
    with pytest.raises(EnvelopeError, match="give them"):
        body("contextual", files=None)
    many = [{"family": "frameworks", "tier": "yours", "sha256": f"{i:064x}"}
            for i in range(MAX_CATALOGUE_FILES + 1)]
    with pytest.raises(EnvelopeError, match="contextual disclosure counts them"):
        body("full", files=many)
    assert record("contextual", files=many)["catalogue"]["files"][0]["count"] == len(many)


def test_describe_counts_the_files_by_tier():
    line = describe(record("full"))
    assert "rested on 3 community, 1 yours catalogue file(s) besides the subject" in line
    assert "rested on no catalogue file(s)" in describe(record("contextual", files=[]))
    assert "rested on" not in describe(record("quantitative"))


# -- strict reading -------------------------------------------------------------------

def _tampered(level, change):
    r = copy.deepcopy(record(level))
    change(r)
    return r


@pytest.mark.parametrize("level,change,message", [
    ("quantitative", lambda r: r.__setitem__("catalogue", {"form": "counted", "files": []}),
     "carries no catalogue"),
    ("contextual", lambda r: r.__setitem__("catalogue", None), "catalogue is"),
    ("contextual", lambda r: r["catalogue"].__setitem__("form", "named"), "catalogue is"),
    ("full", lambda r: r["catalogue"].__setitem__("files", {}), "catalogue is"),
    ("full", lambda r: r["catalogue"]["files"].append("x"), "is an object"),
    ("full", lambda r: r["catalogue"]["files"][0].__setitem__("assertion", "nope"),
     "not a valid named"),
    ("full", lambda r: r["catalogue"]["files"][0].__setitem__("sha256", "ee" * 32),
     "not a valid named"),
    ("full", lambda r: r["catalogue"]["files"][0].__setitem__("path", "/home/x"),
     "not a valid named"),
    ("full", lambda r: r["catalogue"]["files"][0].__setitem__("tier", "builtin"),
     "not a valid named"),
    ("full", lambda r: r["catalogue"]["files"][0].__setitem__("family", "../etc"),
     "not a valid named"),
    ("full", lambda r: r["catalogue"]["files"].reverse(), "sorted"),
    ("full", lambda r: r["catalogue"].__setitem__(
        "files", [dict(r["catalogue"]["files"][0])] * (MAX_CATALOGUE_FILES + 1)),
     "at most"),
    ("contextual", lambda r: r["catalogue"]["files"][0].__setitem__("count", 0),
     "not a valid counted"),
    ("contextual", lambda r: r["catalogue"]["files"][0].__setitem__("count", True),
     "not a valid counted"),
    ("contextual", lambda r: r["catalogue"]["files"].append(
        dict(r["catalogue"]["files"][0])), "sorted"),
])
def test_a_malformed_catalogue_is_refused(level, change, message):
    with pytest.raises(EnvelopeError, match=message):
        verify_envelope(_tampered(level, change))


def test_a_well_formed_catalogue_verifies():
    for level in ("contextual", "sanitized", "full"):
        assert verify_envelope(record(level)) == record(level)


# -- what the run rested on ------------------------------------------------------------

def test_catalogue_files_tiers_and_names_the_analysis_channels(xdg):
    home = catalogue_home()
    for channel in ("frameworks.d", "library_signatures.d", "io_primitives.d"):
        (home / channel).mkdir(parents=True)
    pulled = stamp_community(sample_overlay("frameworks"))
    (home / "frameworks.d" / "00-social--x.yaml").write_text(pulled)
    (home / "frameworks.d" / "edited.yaml").write_text(pulled + "# mine now\n")
    (home / "library_signatures.d" / "own.yaml").write_text("language: go\n")
    (home / "io_primitives.d" / "net.yaml").write_text("language: go\n")  # command stage
    known = {hashlib.sha256(pulled.encode()).hexdigest(): "aa" * 32}
    files = experiment.catalogue_files(xdg, known)
    edited = hashlib.sha256((pulled + "# mine now\n").encode()).hexdigest()
    own = hashlib.sha256(b"language: go\n").hexdigest()
    assert files == [
        {"family": "frameworks", "tier": "community", "sha256": edited},
        {"family": "frameworks", "tier": "community", "assertion": "aa" * 32},
        {"family": "library_signatures", "tier": "yours", "sha256": own}]
    assert {"family": "frameworks", "tier": "community",
            "sha256": hashlib.sha256(pulled.encode()).hexdigest()} in experiment.catalogue_files(xdg)
    assert experiment.catalogue_files(xdg / "nowhere") == []


# -- end to end: social evidence dead-code ----------------------------------------------

def _publish(capsys, tmp_path, name, text):
    src = tmp_path / f"{name}.yaml"
    src.write_text(text)
    code = cli.main(["publish", str(src), "--family", "frameworks", "--applies-to",
                     "convention:python", "--to-dir", str(tmp_path / "m"), "--yes"])
    out = capsys.readouterr().out
    assert code == 0
    return next(x.split()[1] for x in out.splitlines() if x.startswith("assertion "))


def test_the_record_names_the_other_pulled_overlays_the_run_had(xdg, tmp_path, capsys,
                                                                monkeypatch):
    import hypergumbo_core

    monkeypatch.setattr("hypergumbo_social.secret_scan.gitleaks_scan", clean_scan)
    monkeypatch.setattr(experiment, "run_dead_code",
                        lambda repo, config, seeds: [{"id": "a", "path": "m.py", "name": "a"}])
    monkeypatch.setattr(experiment, "repo_facts", lambda repo: ({}, {"python"}))
    assert cli.main(["init"]) == 0
    bottle = (Path(hypergumbo_core.__file__).parent / "frameworks" / "bottle.yaml").read_text()
    subject = _publish(capsys, tmp_path, "subject", sample_overlay("frameworks"))
    other = _publish(capsys, tmp_path, "other", bottle)
    # both installed as pull installs them, and one file of the user's own
    frameworks = catalogue_home() / "frameworks.d"
    frameworks.mkdir(parents=True)
    for sha in (subject, other):
        env = find_assertion(store_dir(), sha)
        (frameworks / installed_name(env)).write_text(stamp_community(env["payload"]))
    (frameworks / "mine.yaml").write_text("id: mine\n")
    (catalogue_home() / "function_summaries.d").mkdir()
    (catalogue_home() / "function_summaries.d" / "s.yaml").write_text("summaries: []\n")
    repo = tmp_path / "repo"
    repo.mkdir()
    flags = ("--true-findings-lost", "0", "--reviewed", "0", "--adjudication", "human",
             "--detail", "x", "--conclusion", "supports", "--yes")
    for level, extra in (("full", ("--repository-url", "https://example.org/r",
                                   "--commit", "abc", "--confirm-full")),
                         ("contextual", ())):
        code = cli.main(["evidence", "dead-code", str(repo), "--assertion", subject,
                         "--disclosure", level, *extra, "--to-dir", str(tmp_path / level),
                         *flags])
        assert code == 0, capsys.readouterr().err
    (path,) = (tmp_path / "full" / "evidence").rglob("*.json")
    # the subject's own file is not listed (the second run adds it), and
    # function_summaries.d is read by commands, not the analysis
    assert parse(path.read_bytes())["catalogue"] == {"form": "named", "files": [
        {"family": "frameworks", "tier": "community", "assertion": other},
        {"family": "frameworks", "tier": "yours",
         "sha256": hashlib.sha256(b"id: mine\n").hexdigest()}]}
    (path,) = (tmp_path / "contextual" / "evidence").rglob("*.json")
    assert parse(path.read_bytes())["catalogue"]["files"] == [
        {"family": "frameworks", "tier": "community", "count": 1},
        {"family": "frameworks", "tier": "yours", "count": 1}]
    out = capsys.readouterr().out
    assert '"catalogue"' in out  # the preview the user agrees to shows it
