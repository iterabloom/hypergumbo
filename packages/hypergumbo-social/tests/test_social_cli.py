# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo social`` end to end through main(), in an isolated home."""

from __future__ import annotations

import threading

import pytest

from hypergumbo_social import cli
from hypergumbo_social.paths import catalogue_home, identity_path, public_key_path
from hypergumbo_social.relay.server import RelayStore, make_server

from social_helpers import sample_overlay
from fake_socks import FakeSocks
from social_helpers import clean_scan, onion, summary_overlay
from test_mirrors import make_mirror

APPLY = ("--applies-to", "convention:python")


@pytest.fixture(autouse=True)
def _no_gitleaks(monkeypatch):
    """gitleaks is not installed in tests; each test says what it scans."""
    monkeypatch.setattr("hypergumbo_social.secret_scan.gitleaks_scan", clean_scan)


def run(capsys, *argv, ask=lambda prompt: "n"):
    code = cli.main(list(argv), ask=ask)
    out = capsys.readouterr()
    return code, out.out, out.err


def test_init_whoami_and_second_init(xdg, capsys):
    code, out, _ = run(capsys, "init")
    assert code == 0 and identity_path().is_file()
    key = out.splitlines()[-1]
    assert run(capsys, "whoami")[1].splitlines()[0] == key
    code, _, err = run(capsys, "init")
    assert code == 2 and "already exists" in err


def test_init_says_which_file_is_private_and_writes_the_public_one(xdg, capsys):
    code, out, _ = run(capsys, "init")
    lines = out.splitlines()
    key = lines[-1]
    assert code == 0 and len(key) == 64
    assert str(identity_path()) in lines[0] and "PRIVATE" in lines[0] and "never" in lines[0]
    assert str(public_key_path()) in lines[1] and "public" in lines[1]
    assert public_key_path().read_text(encoding="ascii") == key + "\n"
    assert identity_path().read_text(encoding="ascii").strip() not in out


def test_an_agent_init_names_both_files_too(xdg, capsys):
    code, out, _ = run(capsys, "init", "--agent")
    lines = out.splitlines()
    assert code == 0 and "PRIVATE" in lines[0] and "(agent key)" in lines[0]
    assert public_key_path().read_text(encoding="ascii").strip() == lines[2]
    assert "accept-delegation" in lines[-1]


def test_every_command_that_needs_the_key_refuses_one_under_the_old_name(xdg, capsys):
    run(capsys, "init")
    new = identity_path()
    old = new.with_name("identity.key")
    new.rename(old)
    public_key_path().unlink()
    before = old.read_bytes()
    for argv in (["whoami"], ["init"], ["init", "--agent"],
                 ["delegate", "ab" * 32]):
        code, out, err = run(capsys, *argv)
        assert code == 2, argv
        assert f"mv {old} {new}" in err, argv
        assert before.decode().strip() not in out + err, argv
    assert old.read_bytes() == before
    assert not new.exists() and not public_key_path().exists()
    old.rename(new)
    assert run(capsys, "whoami")[0] == 0


def test_whoami_without_identity_is_a_usage_error(xdg, capsys):
    code, _, err = run(capsys, "whoami")
    assert code == 2 and "social init" in err


def test_help_and_bad_arguments(xdg, capsys):
    assert run(capsys, "--help")[0] == 0
    assert run(capsys, "publish")[0] == 2
    assert run(capsys, "publish", "x.yaml", "--family", "frameworks", "--via-onion",
               "--socks", "nope")[0] == 2


def test_follow_unfollow_following(xdg, capsys):
    key = "c" * 64
    assert run(capsys, "follow", key, "--label", "carol")[1].strip() == "following"
    assert run(capsys, "follow", key, "--label", "carol")[1].strip() == "already following"
    assert run(capsys, "following")[1].strip() == f"{key}  carol"
    assert run(capsys, "unfollow", key)[0] == 0
    code, _, err = run(capsys, "unfollow", key)
    assert code == 2 and "not following" in err


def test_relays_add_list_remove(xdg, capsys):
    a = onion()
    assert run(capsys, "relays", "add", a)[1].strip() == "added"
    assert run(capsys, "relays", "add", a)[1].strip() == "already listed"
    assert run(capsys, "relays", "list")[1].strip() == f"{a}  (publish-only)"
    assert run(capsys, "relays", "remove", a)[1].strip() == "removed"
    assert run(capsys, "relays", "add", "nope.onion")[0] == 2


def test_publish_to_dir_shows_payload_and_asks(xdg, tmp_path, capsys):
    run(capsys, "init")
    src = tmp_path / "o.yaml"
    src.write_text(summary_overlay("zz.cli"))
    args = ("publish", str(src), "--family", "function_summaries", *APPLY,
            "--to-dir", str(tmp_path / "m"))
    code, out, err = run(capsys, *args)                        # declined
    assert code == 1 and "zz.cli" in out and "not published" in err
    assert "as a person who answers for it" in out
    assert "publisher attestation, version 1" in out
    assert "comments and formatting are not sent" in out
    assert not (tmp_path / "m").exists()

    def eof(prompt):
        raise EOFError

    assert run(capsys, *args, ask=eof)[0] == 1                 # no terminal: declined
    code, out, _ = run(capsys, *args, ask=lambda p: "y")
    assert code == 0 and "wrote" in out
    code, out, _ = run(capsys, *args, "--yes")
    assert code == 0 and "already present" in out


def test_publish_refuses_a_malformed_overlay(xdg, tmp_path, capsys):
    run(capsys, "init")
    src = tmp_path / "o.yaml"
    src.write_text("- not a mapping\n")
    code, _, err = run(capsys, "publish", str(src), "--family", "frameworks", *APPLY,
                       "--to-dir", str(tmp_path / "m"), "--yes")
    assert code == 2 and "bad-shape" in err


def test_publish_via_tor_needs_relays_then_reports_each(xdg, tmp_path, capsys):
    run(capsys, "init")
    src = tmp_path / "o.yaml"
    src.write_text(summary_overlay("zz.tor"))
    base = ("publish", str(src), "--family", "function_summaries", *APPLY,
            "--via-onion", "--yes")
    code, _, err = run(capsys, *base)
    assert code == 2 and "relay list is empty" in err

    store = RelayStore(tmp_path / "relay", log=lambda _: None)
    srv = make_server(store)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    proxy = FakeSocks(srv.server_address)
    try:
        run(capsys, "relays", "add", onion())
        socks = f"{proxy.address[0]}:{proxy.address[1]}"
        code, out, _ = run(capsys, *base, "--socks", socks, "--timeout", "10")
        assert code == 0 and "1 of 1 relay(s) accepted" in out
        code, out, _ = run(capsys, *base, "--socks", "127.0.0.1:9", "--timeout", "5")
        assert code == 1 and "FAILED" in out
    finally:
        proxy.close()
        srv.shutdown()
        srv.server_close()


def test_pull_from_dir_and_from_git(xdg, tmp_path, capsys):
    run(capsys, "init")
    me = run(capsys, "whoami")[1].splitlines()[0]
    src = tmp_path / "o.yaml"
    src.write_text(summary_overlay("zz.pull"))
    run(capsys, "publish", str(src), "--family", "function_summaries", *APPLY,
        "--to-dir", str(tmp_path / "m"), "--yes")
    # A bad file in the mirror is reported, not fatal.
    bad = tmp_path / "m" / "feeds" / me / ("0" * 64 + ".json")
    bad.write_text("{}")

    code, out, err = run(capsys, "pull", "--from-dir", str(tmp_path / "m"))
    assert code == 0 and "0 installed" in out and "1 from authors you do not follow" in out
    assert "rejected" in err
    run(capsys, "follow", me)
    code, out, _ = run(capsys, "pull", "--from-dir", str(tmp_path / "m"))
    assert "1 installed" in out
    run(capsys, "unfollow", me)
    assert "removed" in run(capsys, "pull", "--from-dir", str(tmp_path / "m"))[1]

    # --from-git: no mirror configured, then a dead one, then a live one.
    run(capsys, "follow", me)
    assert run(capsys, "pull", "--from-git")[0] == 2
    run(capsys, "relays", "add", onion(), "--mirror", f"file://{tmp_path}/gone.git")
    code, _, err = run(capsys, "pull", "--from-git")
    assert code == 1 and "no mirror or source could be fetched" in err
    import shutil
    shutil.copytree(tmp_path / "m" / "feeds", tmp_path / "feeds-copy")
    (tmp_path / "m" / "feeds" / me / ("0" * 64 + ".json")).unlink()
    from hypergumbo_social.envelope import parse
    envs = [parse(p.read_bytes()) for p in (tmp_path / "m" / "feeds").rglob("*.json")]
    _, _, url = make_mirror(tmp_path, "live", envs)
    run(capsys, "relays", "add", onion(), "--mirror", url)
    code, out, err = run(capsys, "pull", "--from-git")
    assert code == 0 and "1 installed" in out and "gone.git" in err
    assert list((catalogue_home() / "function_summaries.d").glob("00-social--*"))


def test_publish_refuses_on_a_secret_or_a_missing_scanner(xdg, tmp_path, capsys,
                                                          monkeypatch):
    run(capsys, "init")
    src = tmp_path / "o.yaml"
    src.write_text(summary_overlay("zz.secret"))
    args = ("publish", str(src), "--family", "function_summaries",
            *APPLY, "--to-dir", str(tmp_path / "m"), "--yes")
    monkeypatch.setattr("hypergumbo_social.secret_scan.gitleaks_scan",
                        lambda text: [("generic-api-key", "Generic API Key", 2)])
    code, _, err = run(capsys, *args)
    assert code == 2 and "generic-api-key" in err and "line 2 of the overlay" in err
    monkeypatch.setattr("hypergumbo_social.secret_scan.gitleaks_scan", lambda text: None)
    code, _, err = run(capsys, *args)
    assert code == 2 and "hypergumbo install-gitleaks" in err
    assert not (tmp_path / "m").exists()
    code, out, _ = run(capsys, *args, "--without-secret-scan")
    assert code == 0 and "secret scan: SKIPPED" in out


def test_publish_shows_where_the_overlay_applies(xdg, tmp_path, capsys):
    run(capsys, "init")
    src = tmp_path / "o.yaml"
    src.write_text(summary_overlay("zz.dom"))
    code, out, _ = run(capsys, "publish", str(src), "--family", "function_summaries",
                       "--applies-to", "package:pypi:pydantic:>=2",
                       "--applies-to", "runtime:python", "--to-dir", str(tmp_path / "m"),
                       "--yes")
    assert code == 0
    assert "applies to: package:pypi:pydantic:>=2; runtime:python" in out
    assert "secret scan: gitleaks found nothing" in out
    code, _, err = run(capsys, "publish", str(src), "--family", "function_summaries",
                       "--applies-to", "package:pip:x",
                       "--to-dir", str(tmp_path / "m"), "--yes")
    assert code == 2 and "unknown ecosystem" in err


def test_pull_lists_each_installed_assertions_evidence(xdg, tmp_path, capsys):
    from hypergumbo_social.envelope import parse
    from hypergumbo_social.evidence import evidence_body
    from hypergumbo_social.publish import prepare_evidence, write_to_dir

    from social_helpers import new_identity

    run(capsys, "init")
    me = run(capsys, "whoami")[1].splitlines()[0]
    src = tmp_path / "o.yaml"
    src.write_text(summary_overlay("zz.ev"))
    run(capsys, "publish", str(src), "--family", "function_summaries",
        *APPLY, "--to-dir", str(tmp_path / "m"), "--yes")
    (subject_path,) = (tmp_path / "m" / "feeds").rglob("*.json")
    subject = parse(subject_path.read_bytes())
    body = evidence_body(subject, disclosure="quantitative", conclusion="contradicts",
                         executed=True, counts=dict.fromkeys(("before", "after", "removed", "added", "true_findings_lost", "reviewed", "reviewed_of"), 0),
                         adjudication="mechanical", adjudication_detail="diff",
                         limitations="")
    write_to_dir(prepare_evidence(new_identity(), body, scan=clean_scan), tmp_path / "m")
    run(capsys, "follow", me)
    code, out, _ = run(capsys, "pull", "--from-dir", str(tmp_path / "m"))
    assert code == 0 and "1 installed" in out
    (line,) = [x for x in out.splitlines() if x.startswith("evidence")]
    assert "their reading: contradicts" in line and "removed 0" in line
