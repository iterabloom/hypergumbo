# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo social`` end to end through main(), in an isolated home."""

from __future__ import annotations

import threading

import pytest

from hypergumbo_social import cli
from hypergumbo_social.paths import catalogue_home, identity_path
from hypergumbo_social.relay.server import RelayStore, make_server

from .conftest import sample_overlay
from .fake_socks import FakeSocks
from .helpers import onion, summary_overlay
from .test_mirrors import make_mirror


def run(capsys, *argv, ask=lambda prompt: "n"):
    code = cli.main(list(argv), ask=ask)
    out = capsys.readouterr()
    return code, out.out, out.err


def test_init_whoami_and_second_init(xdg, capsys):
    code, out, _ = run(capsys, "init")
    assert code == 0 and identity_path().is_file()
    key = out.splitlines()[-1]
    assert run(capsys, "whoami")[1].strip() == key
    code, _, err = run(capsys, "init")
    assert code == 2 and "already exists" in err


def test_whoami_without_identity_is_a_usage_error(xdg, capsys):
    code, _, err = run(capsys, "whoami")
    assert code == 2 and "social init" in err


def test_help_and_bad_arguments(xdg, capsys):
    assert run(capsys, "--help")[0] == 0
    assert run(capsys, "publish")[0] == 2
    assert run(capsys, "publish", "x.yaml", "--family", "frameworks", "--via-tor",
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
    args = ("publish", str(src), "--family", "function_summaries", "--origin", "human",
            "--to-dir", str(tmp_path / "m"))
    code, out, err = run(capsys, *args)                        # declined
    assert code == 1 and "zz.cli" in out and "not published" in err
    assert "origin: human" in out and "publisher attestation, version 1" in out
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
    code, _, err = run(capsys, "publish", str(src), "--family", "frameworks", "--origin", "human",
                       "--to-dir", str(tmp_path / "m"), "--yes")
    assert code == 2 and "does not load" in err


def test_publish_via_tor_needs_relays_then_reports_each(xdg, tmp_path, capsys):
    run(capsys, "init")
    src = tmp_path / "o.yaml"
    src.write_text(summary_overlay("zz.tor"))
    base = ("publish", str(src), "--family", "function_summaries", "--origin", "agent",
            "--via-tor", "--yes")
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
    me = run(capsys, "whoami")[1].strip()
    src = tmp_path / "o.yaml"
    src.write_text(summary_overlay("zz.pull"))
    run(capsys, "publish", str(src), "--family", "function_summaries", "--origin", "human",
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
    assert code == 1 and "no mirror could be fetched" in err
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
