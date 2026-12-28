# SPDX-License-Identifier: AGPL-3.0-or-later
"""The relay: accept signed records, keep them in git, push in batches.

WHAT IT ACCEPTS (:meth:`RelayStore.accept`), cheapest check first:

1. size at most ``max_bytes`` (64 KiB by default; refused from the
   ``Content-Length`` header before the body is read);
2. a v1 record whose hash and signature verify
   (:func:`hypergumbo_social.envelope.parse`);
3. for an assertion, a family hypergumbo lets users extend and a payload that
   parses as a YAML mapping (the relay does not run the family loaders:
   readers do that before installing, and the relay need not track core's
   schema versions); for evidence, at most ``evidence_max_bytes`` (8 KiB); for
   a retraction, at most ``MAX_RETRACTION_BYTES`` (8 KiB). Whether a retraction
   names records of its own signer is not checked: the relay need not hold them,
   and readers check it (``pull.py``);
4. under the author's daily cap (UTC): ``daily_cap`` (20) new assertions and
   retractions together (ADR-0069 answer 3), and
   separately ``evidence_daily_cap`` (50) new evidence records, at most
   ``evidence_subject_cap`` (5) of them about any one assertion (ADR-0069
   answer 6: evidence is small but frequent, and a shared cap would let it
   crowd out assertions). The caps stand in for proof-of-work and bound what
   each key adds to the mirror every reader downloads whole. They reset at
   midnight UTC and are kept in memory, so a restart resets them; that is the
   trade for keeping no per-author records on disk beyond the records
   themselves.

A record already stored is answered 200 "duplicate" and does not count
against any cap: the same record reaching many relays, or being re-sent, is
normal.

BATCHED COMMITS. Accepted records are written to their mirror path
(``envelope.mirror_path``) at once but committed only by
:meth:`RelayStore.flush`, which the server runs on a timer (hourly by default) and
once when it is interrupted (Ctrl-C, SIGINT); SIGTERM ends it without that last
flush. One commit per batch, never one per upload, so the mirror's
commit times do not reveal when anyone uploaded.
Commits use a fixed author ("hypergumbo-social-relay") so the repository holds
nothing about the operator's machine either.

THE BATCH IS WHAT GIT SEES, not a list kept in memory. ``flush`` stages
everything under ``feeds/``, ``evidence/`` and ``retractions/`` and commits what
is staged, so an envelope accepted before a failed commit, a crash or a restart
is in the next batch: nothing accepted is left on disk uncommitted. Each envelope is written to a temporary
file inside ``.git`` and renamed into place, so a crash mid-write leaves no
half-written envelope to commit. The rename is core's
``safety_zones.user_out_rename``, which refuses either end outside the store.

PUSHING. After a commit, and at every later flush until a push succeeds, the
repository is pushed to the configured mirror remote; a failed push is logged
and tried again at the next flush, whether or not new envelopes arrived. That a
push is owed is kept in memory, so after a restart the next push comes with the
next commit.

NO CLIENT ADDRESSES IN THE REPOSITORY OR THE REQUEST LOG. Behind the onion
router a relay sees only its own onion router daemon, but the code must not
record what it is given: the request handler's ``log_message`` and
``log_request`` leave the peer address out. A test posts from 127.0.0.1 and checks
that the address appears in neither the repository nor the log. One gap: a
request that ends in an uncaught exception, such as a connection reset while
the body is read, is reported by the standard library's ``handle_error``, which
prints the peer address to stderr.

Bind to 127.0.0.1 (the default) and let the onion router's ``HiddenServicePort`` forward to
it; binding a public interface would let clients bypass the onion router.
"""

from __future__ import annotations

import argparse
import os
import subprocess  # nosec B404 - git is the relay's storage
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import yaml
from hypergumbo_core.safety_zones import (
    user_out_mkdir,
    user_out_rename,
    user_out_write_bytes,
)

from ..envelope import (
    KIND,
    KIND_EVIDENCE,
    MAX_RETRACTION_BYTES,
    Envelope,
    EnvelopeError,
    mirror_path,
    parse,
    serialize,
)
from ..families import accepted_families
from ..zones import outside_git

__all__ = ["RelayStore", "main", "make_server"]

_STORED = ("feeds", "evidence", "retractions")
_COMMIT_IDENTITY = ("hypergumbo-social-relay", "relay@hypergumbo-social.invalid")


class RelayStore:
    """The relay's state: its repository, today's per-author counts, the batch."""

    def __init__(
        self, repo: Path, *, max_bytes: int = 64 * 1024, daily_cap: int = 20,
        evidence_max_bytes: int = 8 * 1024, evidence_daily_cap: int = 50,
        evidence_subject_cap: int = 5, mirror_remote: Optional[str] = None, clock: Callable[[], float] = time.time,
        log: Callable[[str], None] = lambda line: print(line, file=sys.stderr),
    ) -> None:
        self.repo = repo
        self.max_bytes = max_bytes
        self.daily_cap = daily_cap
        self.evidence_max_bytes = evidence_max_bytes
        self.evidence_daily_cap = evidence_daily_cap
        self.evidence_subject_cap = evidence_subject_cap
        self.mirror_remote = mirror_remote
        self._clock = clock
        self._log = log
        self._lock = threading.Lock()
        self._day = ""
        self._counts: Dict[Tuple[str, ...], int] = {}
        self._unpushed = False
        self._families = frozenset(accepted_families())
        self._init_repo()

    # -- git ------------------------------------------------------------

    def _git(self, *args: str) -> str:
        name, email = _COMMIT_IDENTITY
        # Resolved outside the store, never by bare name: see zones.outside_git.
        git, env = outside_git(os.environ)
        done = subprocess.run(  # noqa: S603  # nosec B603 - fixed argv, no shell
            [git, "-c", f"user.name={name}", "-c", f"user.email={email}",
             "-c", "commit.gpgsign=false", *args],
            cwd=self.repo, env=env, capture_output=True, text=True, check=False)
        if done.returncode != 0:
            raise OSError((done.stderr or done.stdout).strip())
        return done.stdout

    def _init_repo(self) -> None:
        user_out_mkdir(self.repo, parents=True, exist_ok=True)
        if not (self.repo / ".git").exists():
            self._git("init", "--quiet")

    # -- accepting --------------------------------------------------------

    def _today(self) -> str:
        return datetime.fromtimestamp(self._clock(), timezone.utc).strftime("%Y-%m-%d")

    def _check_assertion(self, envelope: Envelope) -> Optional[Tuple[int, str]]:
        if envelope["family"] not in self._families:
            return 422, f"family {envelope['family']!r} cannot be shared"
        try:
            parsed = yaml.safe_load(envelope["payload"])
        except yaml.YAMLError:
            parsed = None
        if not isinstance(parsed, dict):
            return 422, "payload is not a YAML mapping"
        return None

    def _caps(self, envelope: Envelope) -> List[Tuple[Tuple[str, ...], int, str]]:
        """The counters this record adds to: (key, cap, what the cap is)."""
        author = envelope["author"]
        if envelope["kind"] != KIND_EVIDENCE:
            return [(("assertion", author), self.daily_cap,
                     f"daily cap of {self.daily_cap} assertions and retractions")]
        return [(("evidence", author), self.evidence_daily_cap,
                 f"daily cap of {self.evidence_daily_cap} evidence records"),
                (("subject", author, envelope["subject"]), self.evidence_subject_cap,
                 f"daily cap of {self.evidence_subject_cap} evidence records "
                 "about one assertion")]

    def accept(self, body: bytes) -> Tuple[int, str]:
        """Check and store one record; (HTTP status, short reason)."""
        if len(body) > self.max_bytes:
            return 413, f"record larger than {self.max_bytes} bytes"
        try:
            envelope = parse(body)
        except EnvelopeError as exc:
            return 400, f"invalid record: {exc}"
        if envelope["kind"] == KIND:
            refused = self._check_assertion(envelope)
            if refused:
                return refused
        elif envelope["kind"] == KIND_EVIDENCE:
            if len(body) > self.evidence_max_bytes:
                return 413, f"evidence record larger than {self.evidence_max_bytes} bytes"
        elif len(body) > MAX_RETRACTION_BYTES:
            return 413, f"retraction larger than {MAX_RETRACTION_BYTES} bytes"
        target = self.repo / mirror_path(envelope)
        with self._lock:
            if target.is_file():
                return 200, "duplicate"
            day = self._today()
            if day != self._day:
                self._day, self._counts = day, {}
            caps = self._caps(envelope)
            for key, cap, what in caps:
                if self._counts.get(key, 0) >= cap:
                    return 429, f"{what} reached for this author"
            user_out_mkdir(target.parent, parents=True, exist_ok=True)
            tmp = self.repo / ".git" / f"incoming-{os.getpid()}-{threading.get_ident()}"
            user_out_write_bytes(tmp, serialize(envelope))
            user_out_rename(tmp, target, self.repo)
            for key, _cap, _what in caps:
                self._counts[key] = self._counts.get(key, 0) + 1
        return 202, "accepted"

    # -- batching -------------------------------------------------------------

    def flush(self) -> int:
        """Commit every record not yet committed, then push; the count committed.

        Raises OSError when git fails to stage or commit; whatever was not
        committed stays on disk and goes into the next flush.
        """
        count = 0
        with self._lock:
            present = [d for d in _STORED if (self.repo / d).is_dir()]
            if present:
                self._git("add", "--", *present)
                staged = self._git("diff", "--cached", "--name-only", "--", *present).split()
                if staged:
                    self._git("commit", "--quiet", "-m", f"batch: {len(staged)} record(s)")
                    count, self._unpushed = len(staged), True
        if count:
            self._log(f"committed a batch of {count}")
        if self.mirror_remote and self._unpushed:
            try:
                self._git("push", "--quiet", self.mirror_remote, "HEAD")
            except OSError as exc:
                self._log(f"push to {self.mirror_remote} failed, will retry next batch: {exc}")
            else:
                self._unpushed = False
        return count


class _Handler(BaseHTTPRequestHandler):
    store: RelayStore  # set on the class made by make_server
    server_version = "hypergumbo-social-relay"
    sys_version = ""

    def _reply(self, status: int, text: str) -> None:
        data = (text + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self) -> None:
        if self.path != "/envelope":
            self._reply(404, "POST envelopes to /envelope")
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._reply(411, "Content-Length required")
            return
        if length < 0 or length > self.store.max_bytes:
            self._reply(413, f"envelope larger than {self.store.max_bytes} bytes")
            return
        self._reply(*self.store.accept(self.rfile.read(length)))

    def do_GET(self) -> None:
        self._reply(404, "this relay only accepts writes; read its git mirror")

    # Never the client address: request line and status only.
    def log_message(self, format: str, *args: object) -> None:
        self.store._log("relay: " + (format % args))

    def log_request(self, code: object = "-", size: object = "-") -> None:
        self.store._log(f"relay: {self.command} {self.path} {code}")


def make_server(store: RelayStore, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    """An HTTP server (not yet serving) bound to ``host:port`` for ``store``."""
    handler = type("RelayHandler", (_Handler,), {"store": store})
    return ThreadingHTTPServer((host, port), handler)


def _batch_loop(store: RelayStore, seconds: float, stop: threading.Event) -> None:
    while not stop.wait(seconds):
        try:
            store.flush()
        except OSError as exc:
            store._log(f"batch commit failed, will retry: {exc}")


def main(argv: Optional[List[str]] = None) -> int:
    """Run a relay until interrupted."""
    p = argparse.ArgumentParser(
        prog="hypergumbo-social-relay",
        description="Accept signed hypergumbo-social records and keep them in git.")
    p.add_argument("--repo", required=True, type=Path, help="git repository to store envelopes in")
    p.add_argument("--host", default="127.0.0.1", help="address to bind (default 127.0.0.1)")
    p.add_argument("--port", type=int, default=8080)
    p.add_argument("--mirror-remote", default=None,
                   help="git remote to push to after each batch (e.g. origin)")
    p.add_argument("--batch-seconds", type=float, default=3600.0)
    p.add_argument("--daily-cap", type=int, default=20)
    p.add_argument("--max-bytes", type=int, default=64 * 1024)
    p.add_argument("--evidence-daily-cap", type=int, default=50)
    p.add_argument("--evidence-subject-cap", type=int, default=5)
    p.add_argument("--evidence-max-bytes", type=int, default=8 * 1024)
    args = p.parse_args(argv)
    store = RelayStore(args.repo, max_bytes=args.max_bytes, daily_cap=args.daily_cap,
                       evidence_max_bytes=args.evidence_max_bytes,
                       evidence_daily_cap=args.evidence_daily_cap,
                       evidence_subject_cap=args.evidence_subject_cap,
                       mirror_remote=args.mirror_remote)
    server = make_server(store, args.host, args.port)
    stop = threading.Event()
    batcher = threading.Thread(target=_batch_loop, args=(store, args.batch_seconds, stop),
                               daemon=True)
    batcher.start()
    store._log(f"relay listening on {args.host}:{server.server_address[1]}, "
               f"pid {os.getpid()}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        server.server_close()
        store.flush()
    return 0


# ``python -m hypergumbo_social.relay.server`` runs the relay, as the script does.
if __name__ == "__main__":  # pragma: no cover - subprocess-only
    sys.exit(main())
