# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared Tier-B harness for GitHub-backend behavioral tests.

This is NOT a test module — the leading underscore keeps pytest from collecting
it (``python_files`` only matches ``test_*``/``*_test``/``BRANCHES_*``). It is
imported by the per-script github-arm test files (among them
``test_ci_debug_github.py``, ``test_list_my_prs_github.py``,
``test_contribute_github.py``, ``test_autopr_github_arm.py``).

Why a shared module rather than the repo's usual per-file harness copy: the
github-arm test files all need the *same* fake network boundary, so
centralizing it avoids one copy per file and gives one place to evolve the
stubs. Bash contributes no Python coverage (Tier B), so nothing here
counts toward the 100% gate — these are pure behavioral subprocess assertions.

The network boundary is stubbed by *replacing* ``PATH``, not prepending to it.
That distinction is the whole point: a prepended stub dir intercepts only the
tools it remembers to fake and passes everything else through to the real
binary, which is an allowlist implemented as a blocklist and fails silently
because the un-faked tool simply works. Prepended, ``bindir_with_fakes(gh=False)``
would leave ``/usr/bin/gh`` reachable: ``scripts/contribute``'s ``gh_is_usable``
probe finds the real ``gh`` and ``TestGitHubFallbackWhenGhAbsent`` runs it
against the live ``api.github.com`` — passing only on a runner with no ``gh``
installed.

No prepend-side trick avoids that: a shim satisfies ``command -v``; a directory or
dangling symlink named ``gh`` is skipped and the search continues; and ``gh``
sits in ``/usr/bin`` alongside ``git``, ``sed`` and ``awk``, so dropping its
directory would take the script's real dependencies with it. Hence
``_gh_free_path()`` — a shadow directory holding one symlink per executable on
the inherited ``PATH``, minus ``gh``. Scripts run with the fake bindir followed
by that shadow, so the only ``gh`` a harnessed script can reach is one a test
explicitly asked for.

The network boundary is stubbed two ways, both placed on ``PATH``:

* a fake ``curl`` (Python) that records every invocation to ``$CURL_LOG`` and
  returns responses fixtured via ``$CURL_FIXTURES`` (a JSON list of
  ``{match: "GET /pulls", code, body}`` matched against ``"<METHOD> <url>"``);
  byte-compatible with the fixture format in ``test_forge_backend_github.py``.
* a fake ``gh`` (Python) for ``contribute`` — records argv to ``$GH_LOG`` and
  emits fixtured stdout/exit for ``pr create`` / ``pr list`` / ``pr view``.

``git`` is not faked: the scripts' own git work on the throwaway repo is what many
tests are about. It is kept off the network by ``GIT_ALLOW_PROTOCOL=file``, set for
every harnessed subprocess: the repo's origin is a real URL (backend detection reads
it), and without the setting each ``git fetch origin`` a script makes is a connection
to the real host, refused quickly when the network is up and waited on for minutes
when it is cut. A remote that is a path on disk works as before.

``run_script`` runs a real script as a subprocess in a throwaway git repo whose
``origin`` (and optional ``upstream``) drive backend detection; ``run_lib``
sources the lib and runs a snippet (for lib-level functions like
``resolve_forge_token``).
"""

from __future__ import annotations

import atexit
import functools
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
from pathlib import Path


@functools.lru_cache(maxsize=1)
def _gh_free_path() -> str:
    """A ``PATH`` carrying every executable the environment had, minus ``gh``.

    Built once per process — a few hundred milliseconds of symlinking, reused
    by every harnessed subprocess — so that "no fake gh was requested" and "gh
    cannot be found" are the same statement. Replacing ``PATH`` wholesale is
    what makes that true; see the module docstring for why every cheaper trick
    fails.

    The directory is removed when the process exits. It holds one symlink per
    executable (thousands), and every test process builds its own, xdist
    workers included; left behind, they exhaust a tmpfs ``/tmp``'s inodes and
    unrelated tests fail with ``No space left on device`` while blocks are
    still free. ``atexit`` does not run
    when a process is killed by a signal or leaves through ``os._exit``: such
    a process still leaves its directory behind.
    """
    root = tempfile.mkdtemp(prefix="hg-gh-free-path-")
    atexit.register(shutil.rmtree, root, ignore_errors=True)
    shadow = Path(root) / "bin"
    shadow.mkdir()
    seen: set[str] = set()
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        source = Path(directory)
        if not source.is_dir():
            continue
        try:
            entries = sorted(source.iterdir())
        except OSError:  # pragma: no cover - unreadable dir on PATH
            continue
        for entry in entries:
            # Earlier PATH entries win, exactly as a real lookup would.
            if entry.name == "gh" or entry.name in seen:
                continue
            if entry.is_dir() or not os.access(entry, os.X_OK):
                continue
            (shadow / entry.name).symlink_to(entry)
            seen.add(entry.name)
    return str(shadow)


REPO_ROOT = Path(__file__).resolve().parent.parent
LIB = REPO_ROOT / "scripts" / "lib" / "forgejo-api.sh"
SCRIPTS = REPO_ROOT / "scripts"

# Fake ``curl``: parses -X/-o/-H/-d/-w/-L + the URL, logs the invocation, and
# returns a fixtured body/code. Mirrors test_forge_backend_github.py's fake so
# fixtures are interchangeable. Fixture keys beyond ``match``/``code``/``body``:
# ``location`` (the response is a redirect to that URL: without ``-L`` the
# body is empty and ``%{redirect_url}`` renders it; with ``-L`` the fake makes
# a second, logged request to it and serves THAT url's fixture) and
# ``body_b64`` (a binary body, for zips). ``-w`` formats ``%{http_code}`` and
# ``%{redirect_url}`` like real curl does.
FAKE_CURL = r'''#!/usr/bin/env python3
import base64, json, os, sys
args = sys.argv[1:]
method = "GET"
outfile = None
url = None
headers = []
data = None
w_fmt = None
follow = False
i = 0
while i < len(args):
    a = args[i]
    if a == "-X":
        method = args[i + 1]; i += 2; continue
    if a == "-o":
        outfile = args[i + 1]; i += 2; continue
    if a == "-H":
        # ``-H @-``: the headers come on standard input, one per line. That is
        # how the scripts pass a secret header (scripts/lib/secret-args.sh).
        if args[i + 1] == "@-":
            headers.extend(h for h in sys.stdin.read().splitlines() if h)
        else:
            headers.append(args[i + 1])
        i += 2; continue
    if a == "-d":
        data = args[i + 1]; i += 2; continue
    if a == "-w":
        w_fmt = args[i + 1]; i += 2; continue
    if a == "--max-time":
        i += 2; continue
    if a.startswith("-"):
        if not a.startswith("--") and "L" in a[1:]:
            follow = True
        i += 1; continue
    url = a; i += 1
fixtures = json.loads(os.environ.get("CURL_FIXTURES", "[]"))
log = os.environ.get("CURL_LOG")

def record(u):
    if log:
        with open(log, "a") as fh:
            fh.write(json.dumps({"method": method, "url": u, "headers": headers, "data": data,
                                 "argv": args}) + "\n")

def lookup(u):
    key = f"{method} {u or ''}"
    for fx in fixtures:
        if fx["match"] in key:
            return fx
    return None

record(url)
fx = lookup(url)
code = str(fx.get("code", 200)) if fx else "200"
raw = (base64.b64decode(fx["body_b64"]) if fx and "body_b64" in fx
       else (fx.get("body", "{}") if fx else "{}").encode())
location = (fx or {}).get("location", "")
if location and follow:
    # Real curl: a second request to the Location, served by ITS fixture.
    record(location)
    fx2 = lookup(location)
    code = str(fx2.get("code", 200)) if fx2 else "404"
    raw = (base64.b64decode(fx2["body_b64"]) if fx2 and "body_b64" in fx2
           else (fx2.get("body", "") if fx2 else "").encode())
    location = ""
elif location:
    raw = b""
trailer = ""
if w_fmt is not None:
    trailer = (w_fmt.replace("\\n", "\n").replace("%{http_code}", code)
               .replace("%{redirect_url}", location))
if outfile:
    # Real curl: body to the file, the -w format to stdout.
    with open(outfile, "wb") as fh:
        fh.write(raw)
    sys.stdout.write(trailer if w_fmt is not None else code)
else:
    # Real curl without -o: body to stdout; a trailing -w '\n%{http_code}'
    # appends the code on its own line (the Woodpecker log-fetch shape).
    # WI-ratam: this fake claimed to mirror test_forge_backend_github.py's
    # and had drifted from it here -- it printed the CODE alone, so the
    # first green-path log fetch through this harness parsed "200" as the
    # log body ("returned int, not a log-entry list").
    sys.stdout.buffer.write(raw)
    sys.stdout.flush()
    if w_fmt is not None:
        sys.stdout.write(trailer)
'''

# Fake ``gh`` for contribute: logs argv; ``auth status`` exits $GH_AUTH_EXIT
# (contribute's usability probe), ``pr list`` prints $GH_PR_LIST, ``pr create``
# prints $GH_PR_CREATE_URL (default a github.com pull URL) and exits $GH_EXIT,
# ``pr view`` prints $GH_PR_VIEW.
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
log = os.environ.get("GH_LOG")
if log:
    with open(log, "a") as fh:
        fh.write(json.dumps(argv) + "\n")
sub = " ".join(argv[:2])
if sub == "auth status":
    # contribute's gh_is_usable probe. Its OWN knob, deliberately not GH_EXIT:
    # a test that makes `pr create` fail (GH_EXIT=1) still needs the probe to
    # succeed, or the script would route to the curl arm and that test would
    # silently stop covering the gh failure path it was written for.
    sys.exit(int(os.environ.get("GH_AUTH_EXIT", "0")))
if sub == "pr list":
    sys.stdout.write(os.environ.get("GH_PR_LIST", ""))
    sys.exit(0)
if sub == "pr create":
    sys.stdout.write(os.environ.get("GH_PR_CREATE_URL", "https://github.com/o/r/pull/7") + "\n")
    sys.exit(int(os.environ.get("GH_EXIT", "0")))
if sub == "pr view":
    sys.stdout.write(os.environ.get("GH_PR_VIEW", "{}"))
    sys.exit(0)
sys.exit(int(os.environ.get("GH_EXIT", "0")))
'''


def fake_repo(
    tmp_path: Path,
    origin: str,
    *,
    upstream: str | None = None,
    branch: str | None = None,
) -> Path:
    """A throwaway git repo. ``origin`` (and optional ``upstream``) drive backend
    detection; ``branch`` checks out a feature branch with one extra commit."""
    root = tmp_path / "repo"
    root.mkdir()

    def run(*a: str) -> None:
        subprocess.run(["git", *a], cwd=root, check=True, capture_output=True)

    run("init", "-q", "-b", "dev")
    run("config", "user.email", "t@e.com")
    run("config", "user.name", "T")
    run("commit", "--allow-empty", "-m", "seed")
    run("remote", "add", "origin", origin)
    if upstream:
        run("remote", "add", "upstream", upstream)
    if branch:
        run("checkout", "-q", "-b", branch)
        run("commit", "--allow-empty", "-m", "work")
    return root


def fake_fork_repo(
    tmp_path: Path,
    *,
    upstream: str,
    branch: str = "feature",
    fork_owner: str = "myuser",
    fork_name: str = "hypergumbo",
) -> Path:
    """A contributor fork checkout for ``scripts/contribute``.

    ``origin`` is a *pushable* local bare repo (so the real ``git push`` in
    contribute succeeds offline) whose path ends in ``<fork_owner>/<fork_name>``
    → a predictable ``FORK_SLUG`` for assertions. ``upstream`` is a URL string
    that drives backend detection (github.com → gh arm, else curl arm). The
    checkout is on ``branch``, one commit ahead of ``dev``.
    """
    bare = tmp_path / fork_owner / (fork_name + ".git")
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)

    root = tmp_path / "repo"
    root.mkdir()

    def run(*a: str) -> None:
        subprocess.run(["git", *a], cwd=root, check=True, capture_output=True)

    run("init", "-q", "-b", "dev")
    run("config", "user.email", "t@e.com")
    run("config", "user.name", "T")
    run("commit", "--allow-empty", "-m", "seed")
    run("remote", "add", "origin", str(bare))
    run("remote", "add", "upstream", upstream)
    run("push", "-q", "origin", "dev")
    run("checkout", "-q", "-b", branch)
    run("commit", "--allow-empty", "-m", "work")
    return root


def bindir_with_fakes(tmp_path: Path, *, gh: bool = False) -> Path:
    """A PATH-prependable dir holding the fake ``curl`` (+ optional ``gh``)."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    curl = bindir / "curl"
    curl.write_text(FAKE_CURL)
    curl.chmod(0o755)
    if gh:
        g = bindir / "gh"
        g.write_text(FAKE_GH)
        g.chmod(0o755)
    return bindir


#: A ``curl`` for the tests that run a script with the rest of ``PATH`` as it
#: is: it never connects, and answers as curl does for a host it cannot reach
#: (exit 7; ``000`` where ``-w %{http_code}`` was asked for).
UNREACHABLE_CURL = """#!/usr/bin/env bash
for a in "$@"; do
  [[ "$a" == *"%{http_code}"* ]] && printf '000'
done
exit 7
"""


@functools.lru_cache(maxsize=1)
def unreachable_curl_dir() -> str:
    """A directory holding only :data:`UNREACHABLE_CURL`, to put first on ``PATH``.

    For a test that drives a script to a simulated stop (an outage seam, a
    refusal) and must not depend on the network on the way: any request the
    script still makes fails at once, on every machine alike.
    """
    d = Path(tempfile.mkdtemp(prefix="hg-unreachable-curl-"))
    atexit.register(shutil.rmtree, d, ignore_errors=True)
    curl = d / "curl"
    curl.write_text(UNREACHABLE_CURL)
    curl.chmod(0o755)
    return str(d)


def without_network(env: dict[str, str]) -> dict[str, str]:
    """``env`` changed so the script it is given to reaches no network.

    ``curl`` is :data:`UNREACHABLE_CURL`, and git is allowed the ``file``
    transport alone, so a fetch from or a push to an ``https`` or ``ssh``
    remote is refused by git itself before it connects. For the tests that
    keep the rest of ``PATH`` and give their repository a github.com remote
    only so the scripts accept it.
    """
    env["PATH"] = unreachable_curl_dir() + os.pathsep + env.get("PATH", "")
    env["GIT_ALLOW_PROTOCOL"] = "file"
    return env


def _base_env(bindir: Path | None, repo: Path, fixtures: list | None) -> tuple[dict, dict]:
    env = dict(os.environ)
    for k in (
        "FORGEJO_TOKEN",
        "SELFHOSTED_FORGEJO_TOKEN",
        "HYPERGUMBO_FORGE_BACKEND",
        "HG_GITHUB_TOKEN",
        # The fork owner ``contribute`` reads; a caller's own value must not
        # decide whether its guard passes.
        "HG_GITHUB_USER",
        "FORGEJO_USER",
        # ``gh`` reads none of the four above; it reads these. Left set, a
        # live, privileged token reaches any real gh a harnessed script can
        # resolve.
        "GH_TOKEN",
        "GITHUB_TOKEN",
        "GH_ENTERPRISE_TOKEN",
        # Whether the run was told it has no network. The scripts act on it
        # (git_net does not start git), so a test that means it passes it in
        # its own env; no script gets it from where the tests happen to run.
        "HG_CI_NETWORK",
    ):
        env.pop(k, None)
    # The one credential the scripts read. A test of the missing-credential
    # path passes HG_GITHUB_TOKEN="" in its own env.
    env["HG_GITHUB_TOKEN"] = "tok"
    logs: dict[str, Path] = {}
    # Replace PATH rather than prepend, so an un-faked tool is genuinely
    # unresolvable instead of silently real. Applied even without a bindir:
    # no harnessed subprocess should ever reach the operator's gh.
    env["PATH"] = _gh_free_path()
    # git is the real one, and a throwaway repo's origin is a real URL. Local paths
    # only: a fetch or push a script makes fails at once, as it did when github.com
    # refused it, and never waits on a network that does not answer.
    env["GIT_ALLOW_PROTOCOL"] = "file"
    if bindir is not None:
        env["PATH"] = f"{bindir}{os.pathsep}{env['PATH']}"
        logs["curl"] = repo / "curl.log"
        env["CURL_LOG"] = str(logs["curl"])
        env["CURL_FIXTURES"] = json.dumps(fixtures or [])
        logs["gh"] = repo / "gh.log"
        env["GH_LOG"] = str(logs["gh"])
    return env, logs


def run_script(
    script: str | Path,
    repo: Path,
    argv: tuple[str, ...] = (),
    *,
    fixtures: list | None = None,
    env: dict | None = None,
    bindir: Path | None = None,
    timeout: float = 90,
) -> tuple[subprocess.CompletedProcess[str], dict[str, Path]]:
    """Run ``scripts/<script>`` as a subprocess in ``repo``. Returns (result, logs)."""
    script_path = script if Path(script).is_absolute() else SCRIPTS / script
    full_env, logs = _base_env(bindir, repo, fixtures)
    if env:
        full_env.update(env)
    result = subprocess.run(
        ["bash", str(script_path), *argv],
        cwd=repo,
        capture_output=True,
        text=True,
        env=full_env,
        timeout=timeout,
    )
    return result, logs


def run_lib(
    repo: Path,
    snippet: str,
    *,
    fixtures: list | None = None,
    env: dict | None = None,
    bindir: Path | None = None,
) -> tuple[subprocess.CompletedProcess[str], Path | None]:
    """Source the lib in ``repo`` and run ``snippet``. Returns (result, curl_log)."""
    full_env, logs = _base_env(bindir, repo, fixtures)
    if env:
        full_env.update(env)
    script = f'source "{LIB}"\nload_env\n{snippet}\n'
    result = subprocess.run(
        ["bash", "-c", script],
        cwd=repo,
        capture_output=True,
        text=True,
        env=full_env,
    )
    return result, logs.get("curl")


def calls(log: Path | None) -> list[dict]:
    """Parse a $CURL_LOG (or $GH_LOG) into a list of records."""
    if not log or not Path(log).exists():
        return []
    return [json.loads(ln) for ln in Path(log).read_text().splitlines() if ln.strip()]


#: A stand-in for ``ssh``, for a test that means git to use a remote. It notes each
#: start (its own process id, then its arguments) in ``$SSH_LOG`` and then does what
#: ``$SSH_STAND_IN`` says: ``hang`` never answers, ``refuse`` fails as ssh does for a
#: host that refuses it, and anything else is a bare repository on disk to answer
#: from. See :func:`ssh_stand_in`.
STAND_IN_SSH = r"""#!/bin/sh
echo "$$ $*" >> "$SSH_LOG"
case "${SSH_STAND_IN:-refuse}" in
hang)
    exec sleep 120 ;;
refuse)
    echo "ssh: connect to host github.com port 22: Connection refused" >&2
    exit 255 ;;
*)
    case "$*" in
    *git-upload-pack*) exec git upload-pack "$SSH_STAND_IN" ;;
    *git-receive-pack*) exec git receive-pack "$SSH_STAND_IN" ;;
    esac
    exit 255 ;;
esac
"""

#: An origin git reaches through ssh, and so through the stand-in.
SSH_ORIGIN = "git@github.com:test/repo.git"


def ssh_stand_in(tmp_path: Path, does: str | Path) -> tuple[dict[str, str], Path]:
    """Settings that send a harnessed script's git through :data:`STAND_IN_SSH`, and
    the log of its starts (absent until the first).

    ``does`` is ``"hang"``, ``"refuse"``, or a bare repository to answer from. The
    repository under test needs an ssh origin (:data:`SSH_ORIGIN`). The settings allow
    git the ssh transport, which the harness otherwise refuses: nothing leaves the
    machine, because the only ssh git is given is the stand-in.
    """
    script = tmp_path / "stand-in-ssh"
    script.write_text(STAND_IN_SSH)
    script.chmod(0o755)
    log = tmp_path / "ssh.log"
    return {"GIT_ALLOW_PROTOCOL": "file:ssh", "GIT_SSH": str(script), "GIT_SSH_VARIANT": "ssh",
            "SSH_LOG": str(log), "SSH_STAND_IN": str(does)}, log


def ssh_starts(log: Path) -> list[str]:
    """One line per start of the stand-in ssh: ``<pid> <arguments>``."""
    return log.read_text().splitlines() if log.exists() else []


class Listener:
    """A local port that notes every connection made to it and closes it at once."""

    def __init__(self) -> None:
        self.hits: list[bytes] = []
        self._server = socket.socket()
        self._server.bind(("127.0.0.1", 0))
        self._server.listen(16)
        self._server.settimeout(0.2)
        self.port = self._server.getsockname()[1]
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._server.accept()
            except OSError:
                continue
            with conn:
                conn.settimeout(1)
                try:
                    self.hits.append(conn.recv(200))
                except OSError:
                    self.hits.append(b"")

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self._server.close()

    def as_gits_proxy(self) -> dict[str, str]:
        """Settings that send every http(s) connection git makes to this port."""
        proxy = f"http://127.0.0.1:{self.port}"
        return {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.proxy",
                "GIT_CONFIG_VALUE_0": proxy, "https_proxy": proxy, "HTTPS_PROXY": proxy,
                "http_proxy": proxy, "HTTP_PROXY": proxy, "no_proxy": "", "NO_PROXY": ""}
