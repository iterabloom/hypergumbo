# SPDX-License-Identifier: AGPL-3.0-or-later
"""The relay program, the SOCKS5 client, and publish --via-onion end to end in-process."""

from __future__ import annotations

import subprocess
import threading

import pytest

from hypergumbo_social import socks5
from hypergumbo_social.envelope import build_envelope, mirror_path, serialize
from hypergumbo_social.lists import Relay
from hypergumbo_social.publish import send_via_tor
from hypergumbo_social.relay import server as relay_server
from hypergumbo_social.relay.server import RelayStore, make_server

from fake_socks import FakeSocks
from social_helpers import APPLIES, new_identity, onion, summary_overlay

DAY = 86400.0


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def _env(ident=None, fn="zz.f", family="function_summaries", payload=None):
    return build_envelope(ident or new_identity(), family, payload or summary_overlay(fn),
                          applies_to=APPLIES, parents=["ab" * 32])


@pytest.fixture
def store(tmp_path):
    logs = []
    s = RelayStore(tmp_path / "relay", daily_cap=2, clock=Clock(), log=logs.append)
    s.logs = logs
    return s


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True,
                          check=True).stdout


def test_accepts_stores_and_answers_duplicates(store):
    env = _env()
    assert store.accept(serialize(env)) == (202, "accepted")
    assert (store.repo / mirror_path(env)).read_bytes() == serialize(env)
    assert store.accept(serialize(env)) == (200, "duplicate")


@pytest.mark.parametrize("body,status", [
    (b"x" * (64 * 1024 + 1), 413),
    (b"{}", 400),
])
def test_size_and_envelope_rejections(store, body, status):
    assert store.accept(body)[0] == status


def test_unshareable_family_and_non_mapping_payloads_are_refused(store):
    assert store.accept(serialize(_env(family="cfg_nodes", payload="a: 1\n")))[0] == 422
    assert store.accept(serialize(_env(payload="- a list\n")))[0] == 422
    assert store.accept(serialize(_env(payload="a: [\n")))[0] == 422


def test_daily_cap_counts_new_envelopes_and_resets_at_utc_midnight(store):
    ident = new_identity()
    assert store.accept(serialize(_env(ident, "zz.1")))[0] == 202
    assert store.accept(serialize(_env(ident, "zz.2")))[0] == 202
    assert store.accept(serialize(_env(ident, "zz.3")))[0] == 429
    assert store.accept(serialize(_env(new_identity(), "zz.4")))[0] == 202
    store._clock.t += DAY
    assert store.accept(serialize(_env(ident, "zz.3")))[0] == 202


def test_batching_commits_once_per_flush_not_per_upload(store):
    assert store.flush() == 0
    for i in range(2):
        store.accept(serialize(_env(fn=f"zz.{i}")))
    # Accepted but not committed yet: no commit exists until the batch runs.
    assert subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=store.repo,
                          capture_output=True).returncode != 0
    assert store.flush() == 2
    log = _git(store.repo, "log", "--format=%an <%ae> %cn <%ce> %s").splitlines()
    fixed = "hypergumbo-social-relay <relay@hypergumbo-social.invalid>"
    assert log == [f"{fixed} {fixed} batch: 2 record(s)"]
    assert store.flush() == 0


def test_flush_pushes_to_the_mirror_and_reports_a_failed_push(tmp_path):
    bare = tmp_path / "mirror.git"
    subprocess.run(["git", "init", "--quiet", "--bare", str(bare)], check=True)
    logs = []
    s = RelayStore(tmp_path / "r", mirror_remote=str(bare), log=logs.append)
    s.accept(serialize(_env()))
    s.flush()
    assert "batch" in _git(bare, "log", "--format=%s", "--all")
    s.mirror_remote = str(tmp_path / "nowhere")
    s.accept(serialize(_env(fn="zz.other")))
    s.flush()
    assert any("push" in line and "failed" in line for line in logs)


def test_existing_repository_is_reused(tmp_path):
    RelayStore(tmp_path / "r", log=lambda _: None)
    RelayStore(tmp_path / "r", log=lambda _: None)


def test_git_failure_raises(store):
    with pytest.raises(OSError):
        store._git("not-a-git-command")


@pytest.fixture
def relays(tmp_path):
    """Two relays served over HTTP on localhost, each behind its own fake SOCKS proxy."""
    made = []
    for name in ("one", "two"):
        logs = []
        st = RelayStore(tmp_path / name, log=logs.append)
        st.logs = logs
        srv = make_server(st)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        proxy = FakeSocks(srv.server_address)
        made.append((st, srv, proxy))
    yield made
    for _, srv, proxy in made:
        proxy.close()
        srv.shutdown()
        srv.server_close()


def test_publish_via_tor_reaches_both_relays_with_isolated_circuits(relays):
    env = _env()
    results = []
    for st, _srv, proxy in relays:
        addr = onion()
        results += send_via_tor(env, [Relay(addr)], proxy.address, timeout=10)
        (host, port, creds), = proxy.requests
        assert (host, port) == (addr, 80)
        st.flush()
    assert all(r.accepted for r in results) and len(results) == 2
    creds = [p.requests[0][2] for _, _, p in relays]
    assert creds[0] != creds[1]
    for st, _, _ in relays:
        assert (st.repo / mirror_path(env)).is_file()
        # No client address anywhere: not in the repository, not in the log.
        blob = b"".join(p.read_bytes() for p in st.repo.rglob("*") if p.is_file())
        assert b"127.0.0.1" not in blob
        assert not any("127.0.0.1" in line for line in st.logs)


def test_relay_http_errors(relays):
    st, srv, proxy = relays[0]
    creds = socks5.isolation_credentials()
    assert socks5.post(proxy.address, onion(), "/other", b"{}", creds, timeout=10)[0] == 404
    conn = socks5.SocksHTTPConnection(onion(), 80, proxy.address, creds, timeout=10)
    conn.request("GET", "/")
    assert conn.getresponse().status == 404
    conn.close()
    for length in ("abc", str(10**9)):
        conn = socks5.SocksHTTPConnection(onion(), 80, proxy.address, creds, timeout=10)
        conn.putrequest("POST", "/envelope")
        conn.putheader("Content-Length", length)
        conn.endheaders()
        assert conn.getresponse().status in (411, 413)
        conn.close()


def test_send_reports_refusals_and_unreachable_relays():
    env = _env()

    down, up = onion(), onion()

    def poster(proxy, host, path, body, creds, timeout):
        if host == down:
            raise OSError("connection refused")
        return 422, "nope\n"

    results = send_via_tor(env, [Relay(down), Relay(up)], ("h", 1), poster=poster)
    assert [r.accepted for r in results] == [False, False]
    assert "unreachable" in results[0].detail and results[1].detail == "422 nope"


@pytest.mark.parametrize("script,match", [
    ({"close_early": True}, "closed the connection"),
    ({"version": 4}, "not a SOCKS5 server"),
    ({"method": 0xFF}, "refused username/password"),
    ({"auth_status": 1}, "rejected the stream-isolation"),
    ({"reply_version": 4}, "malformed SOCKS5 reply"),
    ({"reply": 5}, "connection refused"),
    ({"reply": 77}, "77"),
    ({"atyp": 9}, "unknown address type"),
])
def test_socks_client_errors(script, match):
    proxy = FakeSocks(("127.0.0.1", 9), script)
    try:
        with pytest.raises(socks5.SocksError, match=match):
            socks5.open_tunnel(proxy.address, onion(), 80, ("u", "p"), timeout=5)
    finally:
        proxy.close()


@pytest.mark.parametrize("atyp", [3, 4])
def test_socks_reply_address_types(atyp):
    import socket
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    proxy = FakeSocks(listener.getsockname(), {"atyp": atyp})
    try:
        sock = socks5.open_tunnel(proxy.address, "x.onion", 80, ("u", "p"), timeout=5)
        sock.close()
    finally:
        proxy.close()
        listener.close()


@pytest.mark.parametrize("host,match", [("a" * 300, "too long"), ("caf\u00e9.onion", "ASCII")])
def test_socks_refuses_bad_names_before_connecting(host, match):
    with pytest.raises(socks5.SocksError, match=match):
        socks5.open_tunnel(("127.0.0.1", 9), host, 80, ("u", "p"))


def test_relay_main_serves_until_interrupted(tmp_path, monkeypatch):
    class Fake:
        server_address = ("127.0.0.1", 1234)

        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            self.closed = True

    fake = Fake()
    monkeypatch.setattr(relay_server, "make_server", lambda store, host, port: fake)
    assert relay_server.main(["--repo", str(tmp_path / "r"), "--batch-seconds", "0.01"]) == 0
    assert fake.closed


def test_batch_loop_flushes_and_survives_git_errors(store):
    stop = threading.Event()
    calls = []

    def flush():
        calls.append(1)
        if len(calls) == 1:
            raise OSError("disk full")
        stop.set()
        return 0

    store.flush = flush
    relay_server._batch_loop(store, 0.001, stop)
    assert len(calls) == 2 and any("disk full" in line for line in store.logs)


def test_server_error_log_lines_never_carry_the_address(store):
    from types import SimpleNamespace

    from hypergumbo_social.relay.server import _Handler

    store.logs.clear()
    _Handler.log_message(SimpleNamespace(store=store), "code %d, message %s", 400, "Bad")
    assert store.logs == ["relay: code 400, message Bad"]


def test_a_failed_commit_keeps_the_batch_for_the_next_flush(store, monkeypatch):
    store.accept(serialize(_env(fn="zz.a")))
    real = store._git

    def broken(*args):
        if args[0] == "commit":
            raise OSError("disk full")
        return real(*args)

    monkeypatch.setattr(store, "_git", broken)
    with pytest.raises(OSError, match="disk full"):
        store.flush()
    monkeypatch.setattr(store, "_git", real)
    store.accept(serialize(_env(fn="zz.b")))
    assert store.flush() == 2
    assert _git(store.repo, "status", "--porcelain") == ""


def test_a_restarted_relay_commits_what_the_last_one_accepted(tmp_path):
    first = RelayStore(tmp_path / "r", log=lambda _: None)
    first.accept(serialize(_env(fn="zz.a")))
    # The process dies before its batch: a new store on the same repository.
    second = RelayStore(tmp_path / "r", log=lambda _: None)
    assert second.flush() == 1
    assert _git(second.repo, "ls-files").strip().endswith(".json")
    assert not list((second.repo / ".git").glob("incoming-*"))


def test_a_failed_push_is_retried_with_no_new_upload(tmp_path):
    bare = tmp_path / "mirror.git"
    logs = []
    s = RelayStore(tmp_path / "r", mirror_remote=str(bare), log=logs.append)
    s.accept(serialize(_env()))
    s.flush()                                  # the mirror does not exist yet
    assert any("failed" in line for line in logs)
    subprocess.run(["git", "init", "--quiet", "--bare", str(bare)], check=True)
    assert s.flush() == 0                      # nothing new, but it pushes
    assert "batch" in _git(bare, "log", "--format=%s", "--all")
    logs.clear()
    assert s.flush() == 0 and logs == []       # pushed: nothing to retry
