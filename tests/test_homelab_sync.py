# SPDX-License-Identifier: AGPL-3.0-or-later
"""The homelab sync job: GitHub's trunk catches up by the same commits, or says why not.

The job is ``scripts/homelab/sync`` (``hglab/sync.py``, with ``hglab/forge.py`` for the
API). Each test has two repositories: the lab's (``tests/_homelab_harness.py``: the real
hooks, the real worker, a stand-in for the pipeline tool) and a stand-in for GitHub,
:class:`Hub`, which is a bare repository plus a small HTTP server on the loopback
address. The stand-in keeps the one rule of GitHub's the job is built on, as it was
observed on a protected branch: a push to the trunk is refused unless the pushed TIP
carries the required status as a success, and a status can be posted only on a commit
the repository already has.

What is pinned, by the ending each case must reach:

* **published**: a merge here reaches GitHub's trunk with the same commit id, the
  status is posted on the tip alone, no pull request is opened, and the side branch is
  gone afterwards;
* **GitHub comes home**: its trunk (a fast-forward here), ``main``, ``badges``, the
  tags and ``refs/notes/commits``, and nothing of those is ever pushed back;
* **the notes must vouch** for every position, or the job posts no status: the batch
  goes to a pull request, and is published by the same push once the server's own
  status is on the tip;
* **both moved**: the trunk here is set to GitHub's and what was only here is queued
  again, rebased; kept for a person when it cannot be;
* **a red path-triggered workflow** stops publishing for the whole batch, is not run
  again for the same tip within the hour, and a fix merged here publishes everything;
* **a waiver** counts from the owner's key alone, for one tip and one check, is said in
  the note and on GitHub, and leaves the check owed until it has passed once;
* **a merge tested with no network** needs the audit before the job vouches for it;
* **the record** at ``refs/sync/status`` shows the lag growing while GitHub cannot be
  reached and gone after a sync.
"""
# covers: scripts/homelab/sync
# covers: scripts/homelab/hglab/sync.py
# covers: scripts/homelab/hglab/forge.py

from __future__ import annotations

import fcntl
import json
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator
from urllib.parse import parse_qs, urlsplit

import pytest
from _homelab_harness import HOMELAB, Clone, Lab, make_lab
from hglab import forge as lab_forge
from hglab import gitio, sync, worker

REQUIRED = "ci/woodpecker/pr/woodpecker"
TOKEN = "a-token-only-the-stand-in-knows"
SLUG = "acme/project"
CODE = {"src/app.py": "print('changed')\n"}
DOCS = {"README.md": "changed\n"}
DOWN = [sys.executable, "-c", "raise SystemExit(1)"]
NOW = 1_800_000_000.0

FLOW_FILE = ".woodpecker/recording.yml"
FLOW = ("when:\n  - event: cron\n    cron: weekly\n  - event: pull_request\n    path:\n"
        "      - backend/**\n"
        "steps:\n  - name: recording\n    commands:\n      - echo the recording workflow\n")
OTHER_FILE = ".woodpecker/installed.yml"
OTHER = ("when:\n  - event: pull_request\n    path:\n      - installer/**\n"
         "steps:\n  - name: installed\n    commands:\n      - echo the installed workflow\n")
AUDIT_FILE = ".woodpecker/sync-audit.yml"
AUDIT = "steps:\n  - name: audit\n    commands:\n      - echo the audit workflow\n"
BACKEND = {"backend/index.py": "print('changed')\n"}

HUB_GUARD = """#!{python}
import json, sys
from pathlib import Path

hub = Path(__file__).resolve().parent.parent.parent
statuses = json.loads((hub / "statuses.json").read_text())
closed = (hub / "TRUNK-CLOSED").exists()
for line in sys.stdin:
    old, new, ref = line.split()
    for space in ("refs/heads/homelab-sync/", "refs/notes/"):
        if ref.startswith(space) and (hub / "ALSO-CLOSED").exists():
            print("refused: " + ref, file=sys.stderr)
            sys.exit(1)
    if ref != "refs/heads/dev":
        continue
    if closed or statuses.get(new, {{}}).get("{required}", {{}}).get("state") != "success":
        print("GH006: Protected branch update failed for refs/heads/dev.", file=sys.stderr)
        print('- Required status check "{required}" is expected.', file=sys.stderr)
        sys.exit(1)
"""


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                          check=False)
    if check:
        assert done.returncode == 0, f"git {' '.join(args)}: {done.stderr}"
    return done


class _Api(BaseHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        del args

    def _answer(self, code: int, body: Any, headers: dict[str, str] | None = None) -> None:
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)

    def _serve(self, method: str) -> None:
        hub: Hub = self.server.hub  # type: ignore[attr-defined]
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        url = urlsplit(self.path)
        hub.requests.append({"method": method, "path": self.path, "body": body,
                             "authorization": self.headers.get("Authorization", "")})
        if url.path.startswith("/elsewhere"):
            hub.elsewhere.append(self.headers.get("Authorization", ""))
            return self._answer(200, {"statuses": [{"context": REQUIRED, "state": "success"}]})
        if hub.redirect:
            return self._answer(302, {}, {"Location": f"/elsewhere{url.path}"})
        if self.headers.get("Authorization") != f"token {TOKEN}":
            return self._answer(401, {"message": "Bad credentials"})
        prefix = f"/repos/{SLUG}/"
        assert url.path.startswith(prefix), url.path
        parts = url.path[len(prefix):].split("/")
        if parts[0] == "plain":
            self.send_response(502)
            self.end_headers()
            self.wfile.write(b"<html>a gateway's page</html>")
            return None
        if parts[0] == "cut":
            self.send_response(200)
            self.send_header("Content-Length", "500")
            self.end_headers()
            self.wfile.write(b'{"statuses": [')
            return None
        if method == "POST" and parts[0] == "statuses":
            if hub.refuse_statuses or (hub.refuse_context
                                       and body["context"].startswith(hub.refuse_context)):
                return self._answer(403, {"message": "Resource not accessible by personal "
                                                     "access token"})
            if not hub.has(parts[1]):
                return self._answer(422, {"message": "No commit found for SHA: " + parts[1]})
            hub.set_status(parts[1], body["context"], body["state"], body["description"])
            return self._answer(201, body)
        if method == "GET" and parts[0] == "commits" and parts[-1] == "status":
            if not hub.has(parts[1]):
                return self._answer(422, {"message": "No commit found for SHA: " + parts[1]})
            return self._answer(500 if hub.fail_reads else 200, {"statuses": [
                {"context": context, **status}
                for context, status in sorted(hub.statuses().get(parts[1], {}).items())]})
        if method == "POST" and parts[0] == "pulls":
            if hub.refuse_pulls:
                return self._answer(403, {"message": "pull requests are off"})
            if any(pull["head"] == body["head"] and pull["state"] == "open"
                   for pull in hub.pulls) or not hub.ref(f"refs/heads/{body['head']}"):
                return self._answer(422, {"message": "Validation Failed"})
            hub.pulls.append({**body, "number": 40 + len(hub.pulls), "state": "open"})
            return self._answer(201, hub.pulls[-1])
        if method == "GET" and parts[0] == "pulls" and len(parts) == 2:
            found = [p for p in hub.pulls if str(p["number"]) == parts[1]]
            return self._answer(200, found[0]) if found else self._answer(404, {})
        if method == "GET" and parts[0] == "pulls":
            query = parse_qs(url.query)
            head = query["head"][0].split(":", 1)[1]
            return self._answer(200, [p for p in hub.pulls if p["head"] == head
                                      and p["base"] == query["base"][0]
                                      and p["state"] == query["state"][0]])
        return self._answer(404, {"message": "Not Found"})

    def do_GET(self) -> None:
        self._serve("GET")

    def do_POST(self) -> None:
        self._serve("POST")


class Hub:
    """A stand-in for GitHub: the repository, its one protection rule, and its API."""

    def __init__(self, tmp: Path, lab: Lab) -> None:
        self.dir = tmp / "hub"
        self.bare = self.dir / "repo.git"
        self.dir.mkdir()
        (self.dir / "statuses.json").write_text("{}")
        subprocess.run(["git", "init", "--quiet", "--bare", "--initial-branch=dev",
                        str(self.bare)], capture_output=True, check=True)
        _git(self.bare, "fetch", "--quiet", str(lab.bare), "+refs/heads/dev:refs/heads/dev")
        guard = self.bare / "hooks" / "pre-receive"
        guard.write_text(HUB_GUARD.format(python=sys.executable, required=REQUIRED))
        guard.chmod(0o755)
        self.requests: list[dict[str, Any]] = []
        self.posted: list[dict[str, str]] = []
        self.pulls: list[dict[str, Any]] = []
        self.elsewhere: list[str] = []
        self.refuse_statuses = self.refuse_pulls = self.redirect = False
        self.refuse_context = ""
        self.fail_reads = False
        self._clones = 0
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Api)
        self.server.hub = self  # type: ignore[attr-defined]
        self.api = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def has(self, commit: str) -> bool:
        return _git(self.bare, "cat-file", "-e", f"{commit}^{{commit}}", check=False).returncode == 0

    def statuses(self) -> dict[str, dict[str, dict[str, str]]]:
        found: dict[str, dict[str, dict[str, str]]] = json.loads(
            (self.dir / "statuses.json").read_text())
        return found

    def set_status(self, commit: str, context: str, state: str,
                   description: str = "posted by the server") -> None:
        """Post a status, as the job does through the API or the server does by itself."""
        statuses = self.statuses()
        statuses.setdefault(commit, {})[context] = {"state": state, "description": description}
        (self.dir / "statuses.json").write_text(json.dumps(statuses))
        self.posted.append({"sha": commit, "context": context, "state": state,
                            "description": description})

    def close_trunk(self, closed: bool = True) -> None:
        """Refuse every push to the trunk, whatever status the tip carries."""
        marker = self.dir / "TRUNK-CLOSED"
        marker.touch() if closed else marker.unlink()

    def delete_branch(self, name: str) -> None:
        _git(self.bare, "update-ref", "-d", f"refs/heads/{name}")

    def close_pull(self, number: int) -> None:
        """A pull request ends, merged or closed by a person: GitHub calls both closed."""
        for pull in self.pulls:
            if pull["number"] == number:
                pull["state"] = "closed"

    def close_the_rest(self, closed: bool = True) -> None:
        """Refuse every push to a side branch or to the notes."""
        marker = self.dir / "ALSO-CLOSED"
        marker.touch() if closed else marker.unlink()

    def ref(self, name: str) -> str:
        return gitio.resolve(self.bare, name)

    def dev(self) -> str:
        return self.ref("refs/heads/dev")

    def heads(self) -> dict[str, str]:
        return gitio.refs_under(self.bare, "refs/heads/")

    def gains(self, files: dict[str, str | None], message: str = "merged on GitHub",
              branch: str = "dev") -> str:
        """A commit lands on one of GitHub's branches, as a merge there does."""
        self._clones += 1
        clone = self.dir / f"clone-{self._clones}"
        subprocess.run(["git", "clone", "--quiet", str(self.bare), str(clone)],
                       capture_output=True, check=True)
        _git(clone, "checkout", "--quiet", "-B", branch, "origin/dev" if branch not in
             {name.rsplit("/", 1)[-1] for name in self.heads()} else f"origin/{branch}")
        for name, text in files.items():
            target = clone / name
            if text is None:
                target.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
        _git(clone, "add", "--all")
        _git(clone, "commit", "--quiet", "--allow-empty", "-m", message)
        tip = _git(clone, "rev-parse", "HEAD").stdout.strip()
        _git(self.bare, "fetch", "--quiet", str(clone), f"+HEAD:refs/heads/{branch}")
        return tip


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lab:
    return make_lab(tmp_path, monkeypatch)


@pytest.fixture
def hub(tmp_path: Path, lab: Lab) -> Iterator[Hub]:
    """GitHub's stand-in, at the lab's first commit, and the lab's settings naming it.
    No path-triggered workflow is checked unless a test names one."""
    made = Hub(tmp_path, lab)
    token = tmp_path / "token"
    token.write_text(TOKEN + "\n")
    lab.set(github_url=str(made.bare), github_api=made.api, github_token_file=str(token),
            repo_slug=SLUG, sync_workflows=[])
    yield made
    made.close()


@pytest.fixture
def agent(lab: Lab) -> Clone:
    return lab.clone("agent-a")


def merge(lab: Lab, agent: Clone, branch: str, files: dict[str, str | None]) -> str:
    """A branch is pushed and the worker merges it; the trunk's new tip."""
    tip = agent.work(branch, files)
    assert lab.states()[-1] == "merged"      # a waiver's push is an entry of its own
    assert lab.dev() == tip
    return tip


def run(lab: Lab, now: float = NOW) -> sync.Report:
    return sync.run_once(lab.config(), now)


def record(lab: Lab) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(lab.show(sync.STATUS_REF))
    return found


def statuses_on(hub: Hub, commit: str) -> dict[str, str]:
    return {context: status["state"] for context, status in hub.statuses().get(commit, {}).items()}


def workflow_runs(lab: Lab, phrase: str = "the recording workflow") -> list[dict[str, Any]]:
    return [r for r in lab.runs() if phrase in r["pipeline"]]


def both_get(lab: Lab, hub: Hub, files: dict[str, str | None]) -> None:
    """A file reaches GitHub's trunk and comes home: where a workflow file comes from."""
    hub.gains(files)
    assert run(lab).state == "brought-home"


# ── the stand-in keeps GitHub's rule ────────────────────────────────────────

def test_the_stand_in_refuses_a_tip_with_no_status_and_takes_it_with_one(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    """The control for every test below: what stops a push here is the status."""
    tip = merge(lab, agent, "feat/a", CODE)
    refused = _git(lab.bare, "push", str(hub.bare), f"{tip}:refs/heads/dev", check=False)
    assert refused.returncode != 0 and "GH006" in refused.stderr
    assert hub.dev() != tip
    hub.set_status(tip, REQUIRED, "success")
    _git(lab.bare, "push", str(hub.bare), f"{tip}:refs/heads/dev")
    assert hub.dev() == tip


# ── publishing ──────────────────────────────────────────────────────────────

def test_a_merge_here_reaches_github_s_trunk_with_the_same_commit(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    before = hub.dev()
    tip = merge(lab, agent, "feat/a", CODE)
    report = run(lab)
    assert report.state == "published", report.detail
    assert hub.dev() == tip != before
    assert statuses_on(hub, tip) == {REQUIRED: "success"}
    tree = gitio.git(lab.bare, "rev-parse", f"{tip}^{{tree}}")
    assert hub.posted[0]["description"] == f"Tested by the homelab worker; tree {tree[:12]}"
    assert hub.pulls == []
    assert hub.heads() == {"refs/heads/dev": tip}, "the side branch is removed"
    assert lab.ref(sync.github_ref(lab.config())) == tip


def test_the_status_goes_on_the_tip_alone_for_a_batch(lab: Lab, hub: Hub,
                                                      agent: Clone) -> None:
    first = merge(lab, agent, "feat/a", CODE)
    second = merge(lab, agent, "feat/b", DOCS)
    assert run(lab).state == "published"
    assert hub.dev() == second
    assert statuses_on(hub, first) == {}
    assert statuses_on(hub, second) == {REQUIRED: "success"}


def test_the_record_says_where_both_stand_after_a_sync(lab: Lab, hub: Hub,
                                                       agent: Clone) -> None:
    tip = merge(lab, agent, "feat/a", CODE)
    run(lab, NOW)
    said = record(lab)
    assert (said["state"], said["here"], said["github"]) == ("published", tip, tip)
    assert (said["ahead"], said["last_success_at"], said["github_reachable"]) == (0, NOW, True)
    assert said["blocked"] is None and said["side"] is None


def test_with_nothing_to_do_the_two_are_in_sync(lab: Lab, hub: Hub) -> None:
    report = run(lab)
    assert report.state == "in-sync"
    assert hub.requests == [], "nothing is asked of the API when nothing is published"
    assert record(lab)["ahead"] == 0


def test_with_no_repository_named_nothing_is_synced(lab: Lab) -> None:
    report = run(lab)
    assert report.state == "not-configured"
    assert lab.ref(sync.STATUS_REF) == ""


def test_the_notes_stay_here_unless_the_settings_say_otherwise(lab: Lab, hub: Hub,
                                                              agent: Clone) -> None:
    """A note names this machine and paths on it."""
    merge(lab, agent, "feat/a", CODE)
    assert run(lab).state == "published"
    assert hub.ref(worker.NOTES_REF) == ""
    lab.set(publish_notes=True)
    merge(lab, agent, "feat/b", DOCS)
    assert run(lab).state == "published"
    assert hub.ref(worker.NOTES_REF) == lab.ref(worker.NOTES_REF) != ""


def test_notes_github_does_not_take_are_said_and_the_publishing_stands(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    lab.set(publish_notes=True)
    tip = merge(lab, agent, "feat/a", CODE)
    run(lab)                       # the side branch is there; now close the notes
    assert hub.dev() == tip
    later = merge(lab, agent, "feat/b", DOCS)
    memory = sync.read_memory(lab.config())
    assert memory["side"] == {}
    real = sync._push_side

    def then_close(*args: Any) -> str:
        why = real(*args)
        hub.close_the_rest()
        return why

    sync._push_side = then_close            # type: ignore[assignment]
    try:
        report = run(lab)
    finally:
        sync._push_side = real              # type: ignore[assignment]
    assert report.state == "published" and "THE NOTES WERE NOT PUSHED" in report.detail
    assert hub.dev() == later
    assert record(lab)["drop"] == ["homelab-sync/2"], "its removal is tried again later"
    hub.close_the_rest(False)
    assert run(lab).state == "in-sync"
    assert hub.heads() == {"refs/heads/dev": later}


def test_a_side_branch_github_does_not_take_stops_the_run(lab: Lab, hub: Hub,
                                                          agent: Clone) -> None:
    there = hub.dev()
    tip = merge(lab, agent, "feat/a", CODE)
    hub.close_the_rest()
    report = run(lab)
    assert report.state == "error" and "side branch could not be pushed" in report.detail
    assert hub.dev() == there and hub.posted == []
    _drop_note(lab, tip)
    report = run(lab)
    assert report.state == "error" and "side branch could not be pushed" in report.detail
    assert hub.pulls == []


def test_a_record_that_cannot_be_written_is_said_in_the_ending(
        lab: Lab, hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*args: Any) -> str:
        raise gitio.GitError("no space left")

    monkeypatch.setattr(gitio, "store_blob", full)
    report = run(lab)
    assert report.state == "in-sync"
    assert "the record at refs/sync/status could not be written: no space left" in report.detail


# ── GitHub cannot be reached ────────────────────────────────────────────────

def test_the_lag_grows_while_github_cannot_be_reached_and_goes_after_a_sync(
        lab: Lab, hub: Hub, agent: Clone, tmp_path: Path) -> None:
    assert run(lab, NOW).state == "in-sync"
    lab.set(github_url=str(tmp_path / "nowhere.git"))
    merge(lab, agent, "feat/a", CODE)
    report = run(lab, NOW + 600)
    assert report.state == "unreachable"
    said = record(lab)
    assert (said["ahead"], said["last_success_at"], said["github_reachable"]) == (1, NOW, False)
    merge(lab, agent, "feat/b", DOCS)
    run(lab, NOW + 1200)
    assert record(lab)["ahead"] == 2 and record(lab)["last_success_at"] == NOW
    lab.set(github_url=str(hub.bare))
    assert run(lab, NOW + 1800).state == "published"
    said = record(lab)
    assert (said["ahead"], said["last_success_at"], said["github_reachable"]) == (0, NOW + 1800, True)


def test_a_github_with_no_trunk_is_an_error_and_nothing_moves(lab: Lab, hub: Hub) -> None:
    _git(hub.bare, "update-ref", "-d", "refs/heads/dev")
    before = lab.dev()
    report = run(lab)
    assert report.state == "error" and "no dev" in report.detail
    assert lab.dev() == before


# ── GitHub comes home ───────────────────────────────────────────────────────

def test_a_merge_on_github_reaches_the_trunk_here(lab: Lab, hub: Hub) -> None:
    there = hub.gains(DOCS)
    report = run(lab)
    assert report.state == "brought-home"
    assert lab.dev() == there
    assert record(lab)["ahead"] == 0 and record(lab)["last_success_at"] == NOW


def test_main_badges_tags_and_the_commit_notes_come_home(lab: Lab, hub: Hub) -> None:
    main = hub.gains({"VERSION": "1.0\n"}, "a release", branch="main")
    badges = hub.gains({"scheduled/full-suite.json": "{}\n"}, "a verdict", branch="badges")
    _git(hub.bare, "tag", "v1.0", main)
    _git(hub.bare, "update-ref", "refs/notes/commits", badges)
    assert run(lab).state == "in-sync"
    assert lab.ref("refs/heads/main") == main
    assert lab.ref("refs/heads/badges") == badges
    assert lab.ref("refs/tags/v1.0") == main
    assert lab.ref("refs/notes/commits") == badges


def test_what_github_is_the_source_of_follows_it_and_is_never_pushed_back(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    main = hub.gains({"VERSION": "1.0\n"}, "a release", branch="main")
    _git(hub.bare, "tag", "v1.0", main)
    _git(hub.bare, "tag", "v0.9", main)
    run(lab)
    later = hub.gains({"VERSION": "1.1\n"}, "another release", branch="main")
    _git(hub.bare, "tag", "-d", "v0.9")
    merge(lab, agent, "feat/a", CODE)
    assert run(lab).state == "published"
    assert lab.ref("refs/heads/main") == later
    assert lab.ref("refs/tags/v0.9") == "", "a tag GitHub no longer has goes here too"
    assert lab.ref("refs/tags/v1.0") == main
    assert sorted(gitio.refs_under(hub.bare, "refs/")) == [
        "refs/heads/dev", "refs/heads/main", "refs/tags/v1.0"]


def _then_the_worker_merges(lab: Lab, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    """Have the worker merge a branch at the job's first comparison of the two trunks:
    after it has read the trunk here, before it moves it."""
    real, done = gitio.is_ancestor, []

    def is_ancestor(*args: Any) -> bool:
        if not done:
            done.append(True)
            merge(lab, agent, "feat/meanwhile", {"src/meanwhile.py": "m = 1\n"})
        return real(*args)

    monkeypatch.setattr(gitio, "is_ancestor", is_ancestor)


def test_a_trunk_that_moved_while_github_s_was_fetched_is_left_for_the_next_run(
        lab: Lab, hub: Hub, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    """The worker merges between the job's reading of the trunk and its moving it: the
    compare-and-swap refuses, and the worker's merge stands."""
    hub.gains(DOCS)
    stood = lab.dev()
    _then_the_worker_merges(lab, agent, monkeypatch)
    report = run(lab)
    assert report.state == "retry", report.detail
    assert lab.dev() != stood and lab.dev() != hub.dev(), "the worker's merge stands"


# ── the notes must vouch ────────────────────────────────────────────────────

def _drop_note(lab: Lab, commit: str) -> None:
    _git(lab.bare, "notes", "--ref", worker.NOTES_REF, "remove", commit)


def _rewrite_note(lab: Lab, commit: str, **changes: Any) -> None:
    note = lab.note(commit)
    assert note is not None
    subprocess.run(["git", "-C", str(lab.bare), "notes", "--ref", worker.NOTES_REF, "add",
                    "--force", "--file", "-", commit], input=json.dumps({**note, **changes}),
                   text=True, capture_output=True, check=True)


def test_a_merge_with_no_note_goes_to_a_pull_request_and_the_job_posts_nothing(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    before = hub.dev()
    tip = merge(lab, agent, "feat/a", CODE)
    _drop_note(lab, tip)
    report = run(lab)
    assert report.state == "fallback", report.detail
    assert "no note" in report.detail and "#40" in report.detail
    assert hub.dev() == before
    assert hub.posted == [], "the job does not turn the check green for it"
    assert [(p["head"], p["base"]) for p in hub.pulls] == [("homelab-sync/1", "dev")]
    assert hub.heads()["refs/heads/homelab-sync/1"] == tip
    assert "no note" in hub.pulls[0]["body"]
    assert record(lab)["side"] == {"branch": "homelab-sync/1", "tip": tip, "pull": 40}


def test_the_pull_request_s_own_green_publishes_the_same_commit(lab: Lab, hub: Hub,
                                                                agent: Clone) -> None:
    tip = merge(lab, agent, "feat/a", CODE)
    _drop_note(lab, tip)
    run(lab)
    assert run(lab).state == "fallback"
    assert len(hub.pulls) == 1, "one pull request, however many runs find it open"
    hub.set_status(tip, REQUIRED, "failure")
    report = run(lab)
    assert report.state == "fallback" and "failure" in report.detail
    hub.set_status(tip, REQUIRED, "success")
    report = run(lab)
    assert report.state == "published", report.detail
    assert "server's own run" in report.detail
    assert hub.dev() == tip
    assert [p["description"] for p in hub.posted] == ["posted by the server"] * 2
    assert "refs/heads/homelab-sync/1" in hub.heads(), (
        "left for one more run: GitHub shows a pull request whose branch goes before it "
        "has seen the push as closed, not merged")
    assert run(lab).state == "in-sync"
    assert hub.heads() == {"refs/heads/dev": tip}


def test_the_pull_request_follows_the_tip(lab: Lab, hub: Hub, agent: Clone) -> None:
    first = merge(lab, agent, "feat/a", CODE)
    _drop_note(lab, first)
    run(lab)
    second = merge(lab, agent, "feat/b", DOCS)
    report = run(lab)
    assert report.state == "fallback"
    assert len(hub.pulls) == 1
    assert hub.heads()["refs/heads/homelab-sync/1"] == second
    assert record(lab)["side"]["tip"] == second


def test_a_pull_request_found_open_is_taken_up_and_not_opened_again(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    """The memory of the side branch can be lost; GitHub's refusal to open a second
    pull request from one branch is then answered by finding the first."""
    tip = merge(lab, agent, "feat/a", CODE)
    _drop_note(lab, tip)
    run(lab)
    memory = sync.read_memory(lab.config())
    memory["side"]["pull"] = 0
    sync.write_memory(lab.config(), memory)
    report = run(lab)
    assert report.state == "fallback" and "#40" in report.detail
    assert len(hub.pulls) == 1


def test_a_pull_request_that_cannot_be_opened_is_an_error(lab: Lab, hub: Hub,
                                                          agent: Clone) -> None:
    tip = merge(lab, agent, "feat/a", CODE)
    _drop_note(lab, tip)
    hub.refuse_pulls = True
    report = run(lab)
    assert report.state == "error" and "HTTP 403: pull requests are off" in report.detail
    assert hub.dev() != tip


def test_a_new_batch_does_not_ride_a_pull_request_that_is_already_merged(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    """The first batch is published through its pull request, and a second unvouched
    merge arrives before the next run. The server runs nothing more on a merged pull
    request, so the second batch needs a branch and a pull request of its own."""
    first = merge(lab, agent, "feat/a", CODE)
    _drop_note(lab, first)
    run(lab)
    hub.set_status(first, REQUIRED, "success")
    assert run(lab).state == "published"
    hub.close_pull(40)                       # GitHub: merged, when it saw the push
    second = merge(lab, agent, "feat/b", DOCS)
    _drop_note(lab, second)
    report = run(lab)
    assert report.state == "fallback" and "#41" in report.detail
    assert [(p["number"], p["head"], p["state"]) for p in hub.pulls] == [
        (40, "homelab-sync/1", "closed"), (41, "homelab-sync/3", "open")]
    assert hub.heads() == {"refs/heads/dev": first, "refs/heads/homelab-sync/3": second}


def test_a_pull_request_a_person_closed_is_replaced(lab: Lab, hub: Hub,
                                                    agent: Clone) -> None:
    tip = merge(lab, agent, "feat/a", CODE)
    _drop_note(lab, tip)
    run(lab)
    hub.close_pull(40)
    report = run(lab)
    assert report.state == "fallback" and "#41" in report.detail
    assert [(p["number"], p["state"]) for p in hub.pulls] == [(40, "closed"), (41, "open")]
    assert run(lab).state == "fallback" and len(hub.pulls) == 2


def test_a_pull_request_closed_with_its_branch_deleted_is_replaced(lab: Lab, hub: Hub,
                                                                   agent: Clone) -> None:
    """The job remembers a side branch at this tip; GitHub no longer has it. The branch
    is pushed again before a pull request is asked for."""
    tip = merge(lab, agent, "feat/a", CODE)
    _drop_note(lab, tip)
    run(lab)
    hub.close_pull(40)
    hub.delete_branch("homelab-sync/1")
    report = run(lab)
    assert report.state == "fallback" and "#41" in report.detail, report.detail
    assert hub.heads()["refs/heads/homelab-sync/1"] == tip


@pytest.mark.parametrize("state", ["failure", "error", "pending"])
def test_the_job_posts_no_green_over_a_run_of_the_server_s_that_is_not_green(
        lab: Lab, hub: Hub, agent: Clone, state: str) -> None:
    """Red, or still running: somebody restarted it, and its verdict is not in."""
    there = hub.dev()
    tip = merge(lab, agent, "feat/a", CODE)
    _git(lab.bare, "push", "--quiet", str(hub.bare), f"{tip}:refs/heads/elsewhere")
    hub.set_status(tip, REQUIRED, state, "the server's own run")
    report = run(lab)
    assert report.state == "disputed" and f"is {state}" in report.detail
    assert statuses_on(hub, tip) == {REQUIRED: state} and hub.dev() == there


def test_a_status_that_cannot_be_read_is_not_taken_for_none(lab: Lab, hub: Hub,
                                                            agent: Clone) -> None:
    """The server's red is on the commit and the API does not answer. Posting now would
    put a green over a red the job could not see."""
    there = hub.dev()
    tip = merge(lab, agent, "feat/a", CODE)
    _git(lab.bare, "push", "--quiet", str(hub.bare), f"{tip}:refs/heads/elsewhere")
    hub.set_status(tip, REQUIRED, "failure", "the server's own run")
    hub.fail_reads = True
    report = run(lab)
    assert report.state == "error" and "could not be read" in report.detail
    assert statuses_on(hub, tip) == {REQUIRED: "failure"} and hub.dev() == there
    assert hub.heads().get("refs/heads/homelab-sync/1") is None, "nothing was pushed"
    hub.fail_reads = False
    assert run(lab).state == "disputed"


def test_the_job_s_own_green_is_never_taken_for_the_server_s(lab: Lab, hub: Hub,
                                                             agent: Clone) -> None:
    """The job vouched and posted, GitHub refused the push, and the notes then stopped
    vouching. The green on the commit is the job's own word, already withdrawn."""
    there = hub.dev()
    tip = merge(lab, agent, "feat/a", CODE)
    hub.close_trunk()
    assert run(lab).state == "push-refused"
    assert statuses_on(hub, tip) == {REQUIRED: "success"}
    hub.close_trunk(False)
    _rewrite_note(lab, tip, verdict="failed")
    report = run(lab)
    assert report.state == "fallback", report.detail
    assert "its status is" not in report.detail
    assert hub.dev() == there and len(hub.pulls) == 1
    hub.set_status(tip, REQUIRED, "success", "the server's own run")
    report = run(lab)
    assert report.state == "published" and "server's own run" in report.detail


def test_a_new_tip_after_a_dispute_is_judged_afresh(lab: Lab, hub: Hub,
                                                    agent: Clone) -> None:
    tip = merge(lab, agent, "feat/a", CODE)
    _git(lab.bare, "push", "--quiet", str(hub.bare), f"{tip}:refs/heads/elsewhere")
    hub.set_status(tip, REQUIRED, "failure", "the server's own run")
    assert run(lab).state == "disputed"
    later = merge(lab, agent, "feat/b", DOCS)
    assert run(lab).state == "published" and hub.dev() == later


def test_a_trunk_github_moved_since_the_fetch_is_never_overwritten(
        lab: Lab, hub: Hub, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    """A merge lands on GitHub between the job's fetch and its push. The push is a
    plain one: GitHub refuses it, and the commit that landed there stands."""
    merge(lab, agent, "feat/a", CODE)
    real, landed = sync._push_side, []

    def then_github_gains(*args: Any) -> str:
        why = real(*args)
        landed.append(hub.gains(DOCS))
        hub.set_status(landed[0], REQUIRED, "success")
        return why

    monkeypatch.setattr(sync, "_push_side", then_github_gains)
    report = run(lab)
    assert report.state == "push-refused", report.detail
    assert hub.dev() == landed[0]
    monkeypatch.setattr(sync, "_push_side", real)
    assert run(lab).state == "requeued"


CHAIN_BREAKS: dict[str, Any] = {
    "does not say passed": lambda lab, a, b, root: _rewrite_note(lab, b, verdict="failed"),
    "is of another commit": lambda lab, a, b, root: _rewrite_note(lab, b, tip=a),
    "is of another tree": lambda lab, a, b, root: _rewrite_note(lab, b, tree="0" * 40),
    "names no position before it": lambda lab, a, b, root: _rewrite_note(lab, b, previous="x"),
    "names no position before it ": lambda lab, a, b, root: _rewrite_note(
        lab, b, previous="1" * 40),
    "gives another tree for the position before it": lambda lab, a, b, root: _rewrite_note(
        lab, b, previous_tree="0" * 40),
    "names a position that is not behind it": lambda lab, a, b, root: _rewrite_note(
        lab, a, previous=b, previous_tree=gitio.git(lab.bare, "rev-parse", f"{b}^{{tree}}")),
    "do not lead back to GitHub's trunk": lambda lab, a, b, root: _rewrite_note(
        lab, a, previous=root, previous_tree=gitio.git(lab.bare, "rev-parse", f"{root}^{{tree}}")),
    "carries no note that can be read": lambda lab, a, b, root: _drop_note(lab, a),
    "carries no note that can be read ": lambda lab, a, b, root: subprocess.run(
        ["git", "-C", str(lab.bare), "notes", "--ref", worker.NOTES_REF, "add", "--force",
         "-m", "not JSON", a], check=True, capture_output=True),
    "carries no note that can be read  ": lambda lab, a, b, root: subprocess.run(
        ["git", "-C", str(lab.bare), "notes", "--ref", worker.NOTES_REF, "add", "--force",
         "-m", "[1, 2]", a], check=True, capture_output=True),
}


@pytest.mark.parametrize("problem", sorted(CHAIN_BREAKS))
def test_a_chain_of_notes_that_does_not_hold_vouches_for_nothing(
        lab: Lab, hub: Hub, agent: Clone, problem: str) -> None:
    """Three positions above GitHub's trunk; one note is damaged; nothing is posted."""
    root = lab.dev()
    hub.gains(DOCS)
    run(lab)
    there = lab.dev()
    first = merge(lab, agent, "feat/a", CODE)
    second = merge(lab, agent, "feat/b", {"src/b.py": "b = 1\n"})
    assert sync.check_chain(lab.bare, there, second)[0] == []
    assert len(sync.check_chain(lab.bare, there, second)[1]) == 2
    CHAIN_BREAKS[problem](lab, first, second, root)
    problems, _notes = sync.check_chain(lab.bare, there, second)
    assert len(problems) == 1 and problem.strip() in problems[0]
    assert run(lab).state == "fallback"
    assert hub.posted == [] and hub.dev() == there


# ── the worker and the job share the trunk ──────────────────────────────────

def _while_the_trunk_is_locked(lab: Lab, act: Any) -> tuple[threading.Thread, Any]:
    """Start ``act`` on a thread while another holder has the trunk's lock; the thread
    and the function that lets go."""
    lab.state.mkdir(exist_ok=True)
    held = worker.trunk_lock(lab.config()).open("a")
    fcntl.flock(held, fcntl.LOCK_EX)
    thread = threading.Thread(target=act, daemon=True)
    thread.start()
    return thread, held.close


def test_the_job_reads_the_trunk_under_the_lock_the_worker_writes_it_under(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    """Between the worker's moving the trunk and its writing that position's note, a
    reader would find a merge with no note, and send a tested change to a pull request."""
    tip = merge(lab, agent, "feat/a", CODE)
    reports: list[sync.Report] = []
    thread, let_go = _while_the_trunk_is_locked(lab, lambda: reports.append(run(lab)))
    thread.join(timeout=1.0)
    assert thread.is_alive() and hub.dev() != tip, "it waits for the lock"
    let_go()
    thread.join(timeout=60)
    assert [r.state for r in reports] == ["published"]


def test_the_worker_moves_the_trunk_and_writes_its_note_under_that_lock(
        lab: Lab, agent: Clone) -> None:
    before = lab.dev()
    tip = agent.work("feat/a", CODE)
    states: list[str] = []
    thread, let_go = _while_the_trunk_is_locked(lab, lambda: states.extend(lab.states()))
    thread.join(timeout=1.0)
    assert thread.is_alive() and lab.dev() == before, "it waits for the lock"
    let_go()
    thread.join(timeout=60)
    assert states == ["merged"] and lab.dev() == tip and lab.note(tip) is not None


def _lock_held_at_each_note_write(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Whether the trunk's lock is held each time a note is written from here on."""
    lab.state.mkdir(exist_ok=True)
    real, held = gitio.run, []

    def run_git(repo: Path, *args: str, **more: Any) -> Any:
        if args[:1] == ("notes",) and "add" in args:
            with worker.trunk_lock(lab.config()).open("a") as probe:
                try:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    held.append(False)
                except OSError:
                    held.append(True)
        return real(repo, *args, **more)

    monkeypatch.setattr(gitio, "run", run_git)
    return held


def test_the_worker_s_note_is_written_while_it_holds_the_lock(
        lab: Lab, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    held = _lock_held_at_each_note_write(lab, monkeypatch)
    merge(lab, agent, "feat/a", CODE)
    assert held == [True]


@pytest.mark.usefixtures("flow")
def test_a_waiver_is_written_into_the_note_while_the_job_holds_the_lock(
        lab: Lab, hub: Hub, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two writers of one notes ref lose each other's notes with no error."""
    _plan(lab, recording={"steps": {"recording": 1}})
    tip = merge(lab, agent, "feat/backend", BACKEND)
    assert run(lab, NOW).state == "blocked"
    owner = lab.clone("owner")
    owner.git("fetch", "--quiet", "origin")
    assert owner.push(f"{tip}:refs/approvals/sync-waive/recording/{tip}").returncode == 0
    held = _lock_held_at_each_note_write(lab, monkeypatch)
    assert run(lab, NOW + 60).state == "published"
    assert held == [True]


# ── both moved ──────────────────────────────────────────────────────────────

def test_when_both_moved_what_was_only_here_is_tested_again_on_github_s_trunk(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    old = merge(lab, agent, "feat/a", CODE)
    there = hub.gains(DOCS)
    report = run(lab)
    assert report.state == "requeued", report.detail
    assert lab.dev() == there, "the trunk here is GitHub's"
    kept, branch = f"refs/sync/stranded/{old}", f"sync-requeue/{old[:12]}"
    assert lab.ref(kept) == old, "the old tip is kept"
    rebased = lab.ref(f"refs/heads/{branch}")
    assert gitio.git(lab.bare, "rev-parse", f"{rebased}^") == there
    assert gitio.changed_files(lab.bare, there, rebased) == ["src/app.py"]
    assert [(e["branch"], e["tip"], e["pusher"]) for e in lab.queue()] == [
        (branch, rebased, "sync")]
    assert hub.dev() == there and hub.posted == []

    assert lab.states() == ["merged"]
    assert lab.dev() == rebased
    assert run(lab).state == "published"
    assert hub.dev() == rebased
    assert run(lab).state == "in-sync"
    assert lab.ref(f"refs/heads/{branch}") == "", "the job removes its own branch"
    assert lab.ref(kept) == "" and lab.ref(f"refs/sync/resolved/{old}") == old, (
        "the tip it was made from is accounted for: its commits are in the trunk")
    assert record(lab)["stranded"] == [] and record(lab)["requeued"] == []


def test_the_author_of_a_requeued_commit_is_kept(lab: Lab, hub: Hub, agent: Clone) -> None:
    old = merge(lab, agent, "feat/a", CODE)
    hub.gains(DOCS)
    run(lab)
    rebased = lab.ref(f"refs/heads/sync-requeue/{old[:12]}")
    show = lambda commit, what: gitio.git(lab.bare, "log", "-1", f"--format={what}", commit)  # noqa: E731
    assert show(rebased, "%an|%ae|%s") == show(old, "%an|%ae|%s")
    assert show(rebased, "%cn") == "homelab sync"


def test_commits_that_do_not_rebase_cleanly_are_kept_for_a_person(lab: Lab, hub: Hub,
                                                                  agent: Clone) -> None:
    old = merge(lab, agent, "feat/a", CODE)
    there = hub.gains({"src/app.py": "print('changed on GitHub')\n"})
    report = run(lab)
    assert report.state == "stranded", report.detail
    kept = f"refs/sync/stranded/{old}"
    assert "do not rebase cleanly" in report.detail and kept in report.detail
    assert lab.dev() == there
    assert lab.ref(kept) == old
    assert lab.queue() == [] and gitio.refs_under(lab.bare, "refs/heads/sync-requeue/") == {}
    assert list((lab.work).glob("sync-rebase-*")) == [], "the clone it tried in is removed"


def test_a_merge_commit_among_them_is_not_flattened(lab: Lab, hub: Hub,
                                                    agent: Clone) -> None:
    agent.start("feat/side")
    agent.commit({"src/side.py": "side = 1\n"})
    agent.git("checkout", "--quiet", "-B", "feat/merge", "origin/dev")
    agent.commit(CODE)
    agent.git("merge", "--quiet", "--no-ff", "-m", "a merge", "feat/side")
    assert agent.push("HEAD:refs/heads/feat/merge").returncode == 0
    assert lab.states() == ["merged"]
    old = lab.dev()
    there = hub.gains(DOCS)
    report = run(lab)
    assert report.state == "stranded" and "merge commit" in report.detail
    assert lab.dev() == there and lab.ref(f"refs/sync/stranded/{old}") == old
    assert lab.queue() == []


def test_changes_github_already_holds_are_not_queued_again(lab: Lab, hub: Hub,
                                                           agent: Clone) -> None:
    merge(lab, agent, "feat/a", CODE)
    there = hub.gains(CODE, "the same change, merged there under another id")
    report = run(lab)
    assert report.state == "reset", report.detail
    assert lab.dev() == there and lab.queue() == []
    assert run(lab).state == "in-sync"


def test_a_trunk_the_worker_moved_meanwhile_is_not_reset(
        lab: Lab, hub: Hub, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    merge(lab, agent, "feat/a", CODE)
    hub.gains(DOCS)
    real = sync._rebased

    def and_the_worker_merges(*args: Any) -> tuple[str, str]:
        done = real(*args)
        merge(lab, agent, "feat/b", {"src/b.py": "b = 1\n"})
        return done

    monkeypatch.setattr(sync, "_rebased", and_the_worker_merges)
    report = run(lab)
    assert report.state == "retry", report.detail
    assert gitio.refs_under(lab.bare, "refs/sync/stranded/") == {}
    assert gitio.refs_under(lab.bare, "refs/heads/sync-requeue/") == {}
    assert lab.queue() == []
    monkeypatch.setattr(sync, "_rebased", real)
    assert run(lab).state == "requeued"
    (requeued,) = gitio.refs_under(lab.bare, "refs/heads/sync-requeue/").values()
    assert int(gitio.git(lab.bare, "rev-list", "--count", f"{hub.dev()}..{requeued}")) == 2


def test_a_kept_tip_that_is_accounted_for_goes_at_the_cleanup_s_age(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    """Every change of it was in GitHub's trunk already: applied there, it changes
    nothing. It is never named, and kept a week more in case that was wrong."""
    old = merge(lab, agent, "feat/a", CODE)
    hub.gains(CODE, "the same change, merged there under another id")
    report = run(lab, NOW)
    assert report.state == "reset" and "MERGED HERE ONCE" not in report.detail
    assert lab.ref(f"refs/sync/stranded/{old}") == ""
    assert lab.ref(f"refs/sync/resolved/{old}") == old
    assert record(lab)["stranded"] == []
    run(lab, NOW + 6 * sync.DAY)
    assert lab.ref(f"refs/sync/resolved/{old}") == old
    run(lab, NOW + 8 * sync.DAY)
    assert lab.ref(f"refs/sync/resolved/{old}") == ""


def test_a_kept_tip_nobody_has_dealt_with_is_never_removed_and_is_named_at_every_run(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    """It is the only thing that holds commits somebody merged."""
    old = merge(lab, agent, "feat/a", CODE)
    kept = f"refs/sync/stranded/{old}"
    hub.gains({"src/app.py": "print('changed on GitHub')\n"})
    report = run(lab, NOW)
    assert report.state == "stranded"
    assert f"refs/approvals/sync-dismiss/{old}" in report.detail
    later = run(lab, NOW + 400 * sync.DAY)
    assert later.state == "in-sync"
    assert f"MERGED HERE ONCE AND NOT IN dev NOW: {kept}" in later.detail
    assert lab.ref(kept) == old
    assert record(lab)["stranded"] == [kept]


def test_a_kept_tip_the_job_has_forgotten_is_not_removed_on_sight(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    """The memory file can be lost. A tip that is accounted for is then dated from when
    it is next seen, and a later reset can never take its name: the name is the old
    tip's own id."""
    old = merge(lab, agent, "feat/a", CODE)
    kept = f"refs/sync/resolved/{old}"
    hub.gains(CODE, "the same change, merged there under another id")
    run(lab, NOW)
    sync.memory_file(lab.config()).unlink()
    run(lab, NOW + 30 * sync.DAY)
    assert lab.ref(kept) == old
    run(lab, NOW + 36 * sync.DAY)
    assert lab.ref(kept) == old
    run(lab, NOW + 38 * sync.DAY)
    assert lab.ref(kept) == ""


F_BASE = "def f(x):\n    if x:\n        g()\n"


def test_the_same_lines_at_another_indentation_are_not_the_same_change(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    """Home merged ``h()`` inside the ``if``; GitHub merged it outside. git's own
    comparison of patches ignores white space and calls the two one change. The kept
    tip is not accounted for, is named at every run, and is never removed."""
    both_get(lab, hub, {"src/f.py": F_BASE})
    old = merge(lab, agent, "feat/inside", {"src/f.py": F_BASE + "        h()\n"})
    hub.gains({"src/f.py": F_BASE + "    h()\n"})
    report = run(lab, NOW)
    assert report.state == "stranded", report.detail
    kept = f"refs/sync/stranded/{old}"
    assert record(lab)["stranded"] == [kept]
    later = run(lab, NOW + 9 * sync.DAY)
    assert lab.ref(kept) == old and kept in later.detail


def test_a_commit_whose_patch_github_has_but_for_white_space_is_not_left_out(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    """``git cherry`` and ``git patch-id`` call these two one change. The job applies
    the commit, it does not apply, and it is kept for a person: never "GitHub holds
    it already"."""
    both_get(lab, hub, {"src/v.py": "a = 1\nvalue = 1\nb = 1\n"})
    old = merge(lab, agent, "feat/v", {"src/v.py": "a = 1\nvalue = 2\nb = 1\n"})
    hub.gains({"src/v.py": "a = 1\nvalue  =  2\nb = 1\n"})
    report = run(lab, NOW)
    assert report.state == "stranded", report.detail
    assert record(lab)["stranded"] == [f"refs/sync/stranded/{old}"]


def test_the_owner_dismisses_a_kept_tip_and_nobody_else_can(lab: Lab, hub: Hub,
                                                            agent: Clone) -> None:
    old = merge(lab, agent, "feat/a", CODE)
    kept, word = f"refs/sync/stranded/{old}", f"refs/approvals/sync-dismiss/{old}"
    hub.gains({"src/app.py": "print('changed on GitHub')\n"})
    assert run(lab, NOW).state == "stranded"
    agent.git("fetch", "--quiet", "origin", f"{kept}:refs/kept")
    refused = agent.push(f"refs/kept:{word}")
    assert refused.returncode != 0 and "only the owner approves" in refused.stderr
    _git(lab.bare, "update-ref", word, old)                 # there, and nobody pushed it
    assert kept in run(lab, NOW + 300).detail
    _git(lab.bare, "update-ref", "-d", word)
    owner = lab.clone("owner")
    owner.git("fetch", "--quiet", "origin", f"{kept}:refs/kept")
    assert owner.push(f"refs/kept:{word}").returncode == 0
    report = run(lab, NOW + 600)
    assert "MERGED HERE ONCE" not in report.detail and record(lab)["stranded"] == []
    assert lab.ref(kept) == "" and lab.ref(f"refs/sync/resolved/{old}") == old
    run(lab, NOW + 600 + 8 * sync.DAY)
    assert lab.ref(f"refs/sync/resolved/{old}") == ""


# ── a branch the job queued is seen through ─────────────────────────────────

def _requeued(lab: Lab, hub: Hub, agent: Clone) -> tuple[str, str]:
    """Both moved, and the home-only commit is queued again; the branch and its tip."""
    old = merge(lab, agent, "feat/a", CODE)
    hub.gains(DOCS)
    assert run(lab, NOW).state == "requeued"
    branch = f"sync-requeue/{old[:12]}"
    return branch, lab.ref(f"refs/heads/{branch}")


def test_a_requeued_branch_the_trunk_overtook_is_rebased_and_queued_again(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    """GitHub gains another merge before the worker reaches the branch. The worker would
    call it stale and tell its pusher to rebase; its pusher is this job."""
    branch, first = _requeued(lab, hub, agent)
    there = hub.gains({"docs/more.md": "more\n"})
    report = run(lab, NOW + 300)
    assert report.state == "brought-home"
    again = lab.ref(f"refs/heads/{branch}")
    assert again != first and gitio.git(lab.bare, "rev-parse", f"{again}^") == there
    assert f"{branch} (queued)" in report.detail
    assert record(lab)["requeued"] == [{"branch": branch, "tip": again, "state": "queued"}]
    assert lab.states() == ["superseded", "merged"]
    assert lab.dev() == again
    assert run(lab, NOW + 600).state == "published" and hub.dev() == again
    assert record(lab)["requeued"] == []


def test_a_requeued_branch_that_goes_red_is_named_at_every_run(lab: Lab, hub: Hub,
                                                               agent: Clone) -> None:
    branch, tip = _requeued(lab, hub, agent)
    lab.plan(steps={"lint": 0, "pytest": 1})
    assert lab.states() == ["red"]
    report = run(lab, NOW + 300)
    assert report.state == "in-sync"
    assert f"MERGED HERE ONCE AND NOT IN dev NOW: {branch} (red)" in report.detail
    assert record(lab)["requeued"] == [{"branch": branch, "tip": tip, "state": "red"}]
    assert lab.queue() == [], "a red is not queued again: a person mends it"
    run(lab, NOW + 2 * sync.RECHECK_SECONDS)
    assert lab.queue() == []


def test_a_requeued_branch_the_worker_could_not_judge_is_queued_again_each_hour(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    branch, tip = _requeued(lab, hub, agent)
    lab.plan(machine_failure="docker would not start")
    assert lab.states() == ["machine-failure"]
    run(lab, NOW + 300)
    assert lab.queue() == [], "not every few minutes"
    assert record(lab)["requeued"][0]["state"] == "machine-failure"
    run(lab, NOW + sync.RECHECK_SECONDS)
    assert [(e["branch"], e["tip"]) for e in lab.queue()] == [(branch, tip)]
    lab.plan()
    assert lab.states() == ["merged"]


def test_a_requeue_nothing_is_testing_is_queued_and_not_at_every_run(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    """Its entry is gone from the queue and the worker left no result: a queue that
    lost it, or a worker that could not leave its result. Queued again, once an hour."""
    branch, tip = _requeued(lab, hub, agent)
    for entry in (lab.state / "queue").iterdir():
        entry.unlink()
    run(lab, NOW + 300)
    assert lab.queue() == [], "it was queued five minutes ago"
    run(lab, NOW + sync.RECHECK_SECONDS)
    assert [(e["branch"], e["tip"], e["pusher"]) for e in lab.queue()] == [(branch, tip, "sync")]
    run(lab, NOW + sync.RECHECK_SECONDS + 300)
    assert len(lab.queue()) == 1


def test_a_requeue_the_job_does_not_remember_queueing_is_queued_at_once(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    """A run cut off between resetting the trunk and saving what it had done."""
    branch, tip = _requeued(lab, hub, agent)
    for entry in (lab.state / "queue").iterdir():
        entry.unlink()
    sync.memory_file(lab.config()).unlink()
    run(lab, NOW + 300)
    assert [(e["branch"], e["tip"]) for e in lab.queue()] == [(branch, tip)]


def test_what_is_in_neither_trunk_is_seen_to_while_github_cannot_be_reached(
        lab: Lab, hub: Hub, agent: Clone, tmp_path: Path) -> None:
    """Nothing of this needs GitHub. An outage, or a fetch that fails at every run, must
    not leave a branch untested and unnamed."""
    branch, tip = _requeued(lab, hub, agent)
    for entry in (lab.state / "queue").iterdir():
        entry.unlink()
    sync.memory_file(lab.config()).unlink()
    lab.set(github_url=str(tmp_path / "nowhere.git"))
    report = run(lab, NOW + 300)
    assert report.state == "unreachable"
    assert f"MERGED HERE ONCE AND NOT IN dev NOW: {branch} (queued)" in report.detail
    assert [(e["branch"], e["tip"]) for e in lab.queue()] == [(branch, tip)]
    assert record(lab)["requeued"] == [{"branch": branch, "tip": tip, "state": "queued"}]
    assert len(record(lab)["stranded"]) == 1, "a lost memory does not empty the list"


def test_a_red_requeued_branch_is_not_run_again_each_time_the_trunk_moves(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    """A red does not turn green by being rebased onto somebody else's merge."""
    branch, tip = _requeued(lab, hub, agent)
    lab.plan(steps={"lint": 0, "pytest": 1})
    assert lab.states() == ["red"]
    for step in (1, 2, 3):
        hub.gains({f"docs/{step}.md": "more\n"})
        assert run(lab, NOW + 300 * step).state == "brought-home"
        assert lab.queue() == [] and lab.ref(f"refs/heads/{branch}") == tip
    assert record(lab)["requeued"] == [{"branch": branch, "tip": tip, "state": "red"}]


def test_a_red_whose_result_the_cleanup_removed_is_not_run_again(lab: Lab, hub: Hub,
                                                                 agent: Clone) -> None:
    branch, tip = _requeued(lab, hub, agent)
    lab.plan(steps={"lint": 0, "pytest": 1})
    assert lab.states() == ["red"]
    run(lab, NOW + 300)
    _git(lab.bare, "update-ref", "-d", f"refs/results/heads/{branch}")
    run(lab, NOW + 8 * sync.DAY)
    assert lab.queue() == []
    assert record(lab)["requeued"] == [{"branch": branch, "tip": tip, "state": "red"}]


@pytest.mark.parametrize("ending", ["machine-failure", "blocked-scheduled-red", "error"])
def test_each_ending_that_says_nothing_against_the_change_is_answered_by_the_job(
        lab: Lab, hub: Hub, agent: Clone, ending: str) -> None:
    """The worker tells the pusher of such a branch to push it again; the job is that
    pusher."""
    branch, tip = _requeued(lab, hub, agent)
    for entry in (lab.state / "queue").iterdir():
        entry.unlink()
    worker.leave_result(lab.config(), branch, tip, worker.Outcome(ending, "said the worker"))
    run(lab, NOW + 300)
    assert lab.queue() == []
    assert record(lab)["requeued"] == [{"branch": branch, "tip": tip, "state": ending}]
    run(lab, NOW + sync.RECHECK_SECONDS)
    assert [(e["branch"], e["tip"]) for e in lab.queue()] == [(branch, tip)]


def test_a_requeued_branch_whose_every_change_reached_the_trunk_is_done(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    """GitHub gains the very same change before the worker reaches the branch. Rebased
    onto the trunk the branch changes nothing: an exact test, made by applying it."""
    old = merge(lab, agent, "feat/a", CODE)
    hub.gains(DOCS)
    assert run(lab, NOW).state == "requeued"
    hub.gains(CODE, "the same change, merged there under another id")
    report = run(lab, NOW + 300)
    assert report.state == "brought-home" and "MERGED HERE ONCE" not in report.detail
    assert gitio.refs_under(lab.bare, "refs/heads/sync-requeue/") == {}
    assert lab.ref(f"refs/sync/resolved/{old}") == old and record(lab)["stranded"] == []


def test_a_requeue_a_later_reset_took_up_is_not_queued_twice(lab: Lab, hub: Hub,
                                                             agent: Clone) -> None:
    """Its branch merged here, and GitHub moved again before that was published: the
    second reset keeps a tip that contains the first branch, and queues one branch for
    all of it."""
    first, _tip = _requeued(lab, hub, agent)
    assert lab.states() == ["merged"]
    hub.gains({"docs/more.md": "more\n"})
    assert run(lab, NOW + 300).state == "requeued"
    branches = gitio.refs_under(lab.bare, "refs/heads/sync-requeue/")
    assert len(branches) == 1 and f"refs/heads/{first}" not in branches
    assert len(record(lab)["stranded"]) == 1 and len(lab.queue()) == 1


def test_a_change_and_its_revert_leave_nothing_to_queue(lab: Lab, hub: Hub,
                                                        agent: Clone) -> None:
    """Rebased, the two change nothing against the trunk, and the worker would refuse
    such a branch at every run. There is nothing of theirs for either trunk to hold."""
    merge(lab, agent, "feat/a", CODE)
    merge(lab, agent, "revert/a", {"src/app.py": "print('hello')\n"})
    hub.gains(DOCS)
    report = run(lab, NOW)
    assert report.state == "requeued"
    assert gitio.refs_under(lab.bare, "refs/heads/sync-requeue/") == {}
    assert record(lab)["stranded"] == [] and "MERGED HERE ONCE" not in report.detail


def test_a_clean_rebase_over_a_change_to_the_same_file_is_accounted_for_when_it_merges(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    """The rebased commit's patch has other lines round it than the original's, so by
    patch the two are different commits. The branch merged: that is what counts."""
    lines = [f"line {n}\n" for n in range(1, 13)]
    both_get(lab, hub, {"src/long.py": "".join(lines)})
    home = list(lines)
    home[9] = "line 10, changed here\n"
    merge(lab, agent, "feat/ten", {"src/long.py": "".join(home)})
    there = list(lines)
    there[1] = "line 2, changed on GitHub\n"
    hub.gains({"src/long.py": "".join(there)})
    assert run(lab, NOW).state == "requeued"
    assert lab.states() == ["merged"]
    report = run(lab, NOW + 300)
    assert report.state == "published" and "MERGED HERE ONCE" not in report.detail
    assert record(lab)["stranded"] == [] and record(lab)["requeued"] == []


def test_a_requeued_branch_that_moved_under_the_job_is_left_as_it_is(
        lab: Lab, hub: Hub, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    """The job moves its branch by compare-and-swap, and a run whose follow-up fails
    keeps its own ending."""
    branch, first = _requeued(lab, hub, agent)
    hub.gains({"docs/more.md": "more\n"})
    real = sync._rebased

    def and_it_moves(*args: Any) -> tuple[str, str]:
        done = real(*args)
        _git(lab.bare, "update-ref", f"refs/heads/{branch}", hub.dev())
        return done

    monkeypatch.setattr(sync, "_rebased", and_it_moves)
    report = run(lab, NOW + 300)
    assert report.state == "brought-home", "the run's own ending stands"
    assert "could not be looked at" in report.detail
    assert lab.ref(f"refs/heads/{branch}") == hub.dev(), "not overwritten"


def test_nobody_pushes_a_branch_under_the_job_s_own_name(lab: Lab, hub: Hub,
                                                         agent: Clone) -> None:
    """The job moves and removes what is under that name; a pushed branch there would
    be taken for one of its own."""
    agent.start("feat/x")
    agent.commit(CODE)
    for pusher in ("agent-a", "owner"):
        refused = agent.push("HEAD:refs/heads/sync-requeue/mine", pusher=pusher)
        assert refused.returncode != 0 and "the sync job queues" in refused.stderr
    branch, _tip = _requeued(lab, hub, lab.clone("agent-b"))
    assert agent.push(f":refs/heads/{branch}").returncode != 0, "nor deletes one"


def test_the_requeue_is_in_the_queue_before_anything_else_is_done_for_the_reset(
        lab: Lab, hub: Hub, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    """The trunk has been reset: from here every step can be cut off (the next ones
    talk to GitHub), and the rebased commits must already be queued."""
    old = merge(lab, agent, "feat/a", CODE)
    there = hub.gains(DOCS)

    def killed(*args: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(sync, "_retire_side", killed)
    with pytest.raises(KeyboardInterrupt):
        run(lab, NOW)
    assert lab.dev() == there, "the trunk was reset"
    branch = f"sync-requeue/{old[:12]}"
    assert [(e["branch"], e["tip"]) for e in lab.queue()] == [
        (branch, lab.ref(f"refs/heads/{branch}"))]


def test_a_requeued_branch_that_no_longer_rebases_is_left_for_a_person(
        lab: Lab, hub: Hub, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    branch, tip = _requeued(lab, hub, agent)
    hub.gains({"src/app.py": "print('changed on GitHub')\n"})
    report = run(lab, NOW + 300)
    assert f"{branch} (needs-a-person)" in report.detail
    assert lab.ref(f"refs/heads/{branch}") == tip
    calls: list[Any] = []
    monkeypatch.setattr(sync, "_rebased", lambda *args: calls.append(args) or ("x", ""))
    run(lab, NOW + 600)
    assert calls == [], "the same trunk is not tried twice"
    assert record(lab)["requeued"] == [{"branch": branch, "tip": tip, "state": "needs-a-person"}]


def test_a_requeued_branch_mended_under_another_name_stays_until_the_owner_dismisses_it(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    """The mended branch merges under a name of its own. Whether that is the same work
    is a person's judgement, not a comparison of patches: the owner says so."""
    old = merge(lab, agent, "feat/a", CODE)
    hub.gains(DOCS)
    assert run(lab, NOW).state == "requeued"
    branch = f"sync-requeue/{old[:12]}"
    lab.plan(steps={"lint": 0, "pytest": 1})
    assert lab.states() == ["red"]
    lab.plan()
    merge(lab, agent, "fix/again", {"src/app.py": "print('changed, and mended')\n"})
    report = run(lab, NOW + 300)
    assert report.state == "published"
    assert f"MERGED HERE ONCE AND NOT IN dev NOW: {branch} (red)" in report.detail
    owner = lab.clone("owner")
    owner.git("fetch", "--quiet", "origin", f"refs/sync/stranded/{old}:refs/kept")
    assert owner.push(f"refs/kept:refs/approvals/sync-dismiss/{old}").returncode == 0
    report = run(lab, NOW + 600)
    assert "MERGED HERE ONCE" not in report.detail
    assert lab.ref(f"refs/heads/{branch}") == "", "the job's branch goes with it"
    assert record(lab)["requeued"] == [] and record(lab)["stranded"] == []


# ── the path-triggered workflows ────────────────────────────────────────────

@pytest.fixture
def flow(lab: Lab, hub: Hub) -> None:
    """Both trunks hold a path-triggered workflow, the settings name it for the sync,
    and its runs find its one step passed unless a test plans otherwise."""
    both_get(lab, hub, {FLOW_FILE: FLOW, OTHER_FILE: OTHER, "backend/index.py": "x = 1\n",
                        "installer/run.py": "y = 1\n"})
    lab.set(sync_workflows=[FLOW_FILE])
    lab.plan(by_pipeline={"the recording workflow": {"steps": {"recording": 0}}})


def _plan(lab: Lab, **steps_by_phrase: dict[str, Any]) -> None:
    lab.plan(by_pipeline={f"the {name} workflow": plan for name, plan in steps_by_phrase.items()})


@pytest.mark.usefixtures("flow")
def test_a_change_under_a_workflow_s_paths_is_checked_before_it_is_published(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    there = lab.dev()
    tip = merge(lab, agent, "feat/backend", BACKEND)
    assert workflow_runs(lab) == [], "the worker does not run it: the settings name none for it"
    assert run(lab).state == "published"
    ran = workflow_runs(lab)
    assert [(r["head"], r["trunk"], r["branch"]) for r in ran] == [(tip, there, "sync")]
    assert statuses_on(hub, tip) == {REQUIRED: "success", "homelab/sync/recording": "success"}


@pytest.mark.usefixtures("flow")
def test_a_change_elsewhere_starts_no_workflow(lab: Lab, hub: Hub, agent: Clone) -> None:
    tip = merge(lab, agent, "feat/a", CODE)
    assert run(lab).state == "published"
    assert workflow_runs(lab) == []
    assert statuses_on(hub, tip) == {REQUIRED: "success"}


@pytest.mark.usefixtures("flow")
def test_a_red_workflow_stops_publishing_and_the_record_says_which(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    there = hub.dev()
    _plan(lab, recording={"steps": {"recording": 1}})
    tip = merge(lab, agent, "feat/backend", BACKEND)
    report = run(lab, NOW)
    assert report.state == "blocked", report.detail
    assert "recording is red" in report.detail
    assert f"refs/approvals/sync-waive/recording/{tip}" in report.detail
    assert hub.dev() == there and hub.posted == [] and hub.heads() == {"refs/heads/dev": there}
    said = record(lab)
    assert said["state"] == "blocked" and said["ahead"] == 1
    assert said["blocked"] == {"check": "recording", "tip": tip, "since": NOW, "also": [],
                               "problems": [f"{FLOW_FILE}: recording: exit 1"]}


@pytest.mark.usefixtures("flow")
def test_a_red_stops_everything_merged_since_and_the_homelab_keeps_merging(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    there = hub.dev()
    _plan(lab, recording={"steps": {"recording": 1}})
    merge(lab, agent, "feat/backend", BACKEND)
    run(lab, NOW)
    later = merge(lab, agent, "feat/unrelated", DOCS)
    report = run(lab, NOW + 60)
    assert report.state == "blocked"
    assert hub.dev() == there, "the unrelated change waits too"
    said = record(lab)
    assert said["ahead"] == 2
    assert (said["blocked"]["tip"], said["blocked"]["since"]) == (later, NOW)


@pytest.mark.usefixtures("flow")
def test_a_red_tip_is_run_again_when_the_tip_changes_and_once_an_hour(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    _plan(lab, recording={"steps": {"recording": 1}})
    merge(lab, agent, "feat/backend", BACKEND)
    run(lab, NOW)
    run(lab, NOW + 300)
    run(lab, NOW + 3599)
    assert len(workflow_runs(lab)) == 1, "not every few minutes"
    run(lab, NOW + 3600)
    assert len(workflow_runs(lab)) == 2, "an upstream failure heals by itself"
    merge(lab, agent, "feat/more", {"backend/more.py": "z = 1\n"})
    run(lab, NOW + 3700)
    assert len(workflow_runs(lab)) == 3, "a new tip is checked at once"


@pytest.mark.usefixtures("flow")
def test_a_fix_merged_here_publishes_the_whole_batch(lab: Lab, hub: Hub,
                                                     agent: Clone) -> None:
    _plan(lab, recording={"steps": {"recording": 1}})
    broken = merge(lab, agent, "feat/backend", BACKEND)
    assert run(lab, NOW).state == "blocked"
    _plan(lab, recording={"steps": {"recording": 0}})
    fixed = merge(lab, agent, "fix/backend", {"backend/index.py": "print('fixed')\n"})
    report = run(lab, NOW + 60)
    assert report.state == "published", report.detail
    assert hub.dev() == fixed
    assert gitio.is_ancestor(hub.bare, broken, fixed)
    assert record(lab)["blocked"] is None
    assert statuses_on(hub, broken) == {}


@pytest.mark.usefixtures("flow")
def test_the_workflow_file_that_is_read_and_run_is_github_s_trunk_s(lab: Lab,
                                                                    hub: Hub) -> None:
    """Never the tip's: a pushed pipeline could ask for a privileged container, and a
    pushed path list could say the workflow is not due. The worker sends a branch that
    changes one to GitHub, so a tip holds another only if it reached the trunk here
    some other way. Here the tip's copy names paths the change does not touch."""
    source = lab.clone(None)
    source.git("checkout", "--quiet", "-B", "dev", "origin/dev")
    source.commit({FLOW_FILE: FLOW.replace("backend/**", "nothing/**").replace(
        "echo the recording workflow", "echo the recording workflow, rewritten"),
                   "backend/index.py": "x = 2\n"}, "a pipeline changed here")
    lab.bring(source.path, "dev")
    run(lab)
    (ran,) = workflow_runs(lab)
    assert ran["pipeline"].strip() == FLOW.strip()


@pytest.mark.usefixtures("flow")
def test_a_machine_failure_does_not_erase_a_red_that_stood(lab: Lab, hub: Hub,
                                                           agent: Clone) -> None:
    _plan(lab, recording={"steps": {"recording": 1}})
    tip = merge(lab, agent, "feat/backend", BACKEND)
    assert run(lab, NOW).state == "blocked"
    _plan(lab, recording={"machine_failure": "docker would not start"})
    assert run(lab, NOW + sync.RECHECK_SECONDS).state == "machine-failure"
    assert record(lab)["blocked"]["since"] == NOW and record(lab)["blocked"]["tip"] == tip
    _plan(lab, recording={"steps": {"recording": 1}})
    assert run(lab, NOW + sync.RECHECK_SECONDS + 300).state == "blocked"
    assert record(lab)["blocked"]["since"] == NOW


@pytest.mark.usefixtures("flow")
def test_since_when_publishing_stopped_does_not_restart(lab: Lab, hub: Hub,
                                                        agent: Clone) -> None:
    """Not when a second check, one that sorts first, turns red too; and not when the
    job's memory is lost."""
    lab.set(sync_workflows=[FLOW_FILE, OTHER_FILE])
    _plan(lab, recording={"steps": {"recording": 1}}, installed={"steps": {"installed": 0}})
    merge(lab, agent, "feat/backend", BACKEND)
    assert run(lab, NOW).state == "blocked"
    _plan(lab, recording={"steps": {"recording": 1}}, installed={"steps": {"installed": 1}})
    merge(lab, agent, "feat/installer", {"installer/run.py": "y = 2\n"})
    report = run(lab, NOW + 7200)
    assert report.data["check"] == "installed"
    assert record(lab)["blocked"]["since"] == NOW
    sync.memory_file(lab.config()).unlink()
    assert run(lab, NOW + 7500).state == "blocked"
    assert record(lab)["blocked"]["since"] == NOW


@pytest.mark.usefixtures("flow")
def test_a_green_verdict_is_kept_for_its_tip(lab: Lab, hub: Hub, agent: Clone) -> None:
    tip = merge(lab, agent, "feat/backend", BACKEND)
    hub.close_trunk()
    report = run(lab)
    assert report.state == "push-refused" and "GH006" in report.detail
    assert hub.heads()["refs/heads/homelab-sync/2"] == tip, "the side branch waits"
    hub.close_trunk(False)
    assert run(lab).state == "published"
    assert len(workflow_runs(lab)) == 1
    assert hub.heads() == {"refs/heads/dev": tip}


@pytest.mark.usefixtures("flow")
@pytest.mark.parametrize("its_plan, problem", [
    ({"steps": {}}, "its step recording did not run"),
    ({"steps": {"recording": None}}, "its end was not seen"),
    ({"steps": {"recording": 0}, "exit": 3}, "the pipeline tool exited 3"),
    ({"steps": {"recording": 0}, "outcomes": {"recording": "no network"}}, "want of a network"),
])
def test_what_makes_a_workflow_s_run_red(lab: Lab, hub: Hub, agent: Clone,
                                         its_plan: dict[str, Any], problem: str) -> None:
    _plan(lab, recording=its_plan)
    merge(lab, agent, "feat/backend", BACKEND)
    report = run(lab)
    assert report.state == "blocked" and problem in report.detail


@pytest.mark.usefixtures("flow")
def test_a_machine_that_cannot_run_a_workflow_has_given_no_verdict(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    there = hub.dev()
    _plan(lab, recording={"machine_failure": "docker would not start"})
    tip = merge(lab, agent, "feat/backend", BACKEND)
    report = run(lab, NOW)
    assert report.state == "machine-failure" and "docker would not start" in report.detail
    assert hub.dev() == there and record(lab)["blocked"] is None
    _plan(lab, recording={"steps": {"recording": 0}})
    assert run(lab, NOW + 300).state == "published", "tried again at the next run"
    assert hub.dev() == tip


def test_a_workflow_the_settings_name_and_github_does_not_hold_is_a_red(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    lab.set(sync_workflows=[FLOW_FILE])
    merge(lab, agent, "feat/a", CODE)
    report = run(lab)
    assert report.state == "blocked" and "does not hold it" in report.detail


def test_a_workflow_file_the_reader_cannot_follow_is_a_red(lab: Lab, hub: Hub,
                                                           agent: Clone) -> None:
    both_get(lab, hub, {FLOW_FILE: FLOW.replace("    path:\n      - backend/**\n",
                                                "    path: [backend/**]\n")})
    lab.set(sync_workflows=[FLOW_FILE])
    merge(lab, agent, "feat/a", CODE)
    report = run(lab)
    assert report.state == "blocked" and "cannot be read" in report.detail


def test_the_default_is_the_two_workflows_the_server_runs_by_path() -> None:
    """With nothing said the job checks them; a missing default would check none."""
    from hglab import config as lab_config
    made = lab_config.from_dict({"repo": "/r", "state_dir": "/s", "work_dir": "/w",
                                 "pushers": {}})
    assert made.sync_workflows == (".woodpecker/scip-java.yml",
                                   ".woodpecker/installed-backends.yml")
    root = HOMELAB.parent.parent
    for file in made.sync_workflows:
        assert (root / file).is_file(), file
    assert sync.check_names(made)[0] == {"scip-java": made.sync_workflows[0],
                                         "installed-backends": made.sync_workflows[1]}


@pytest.mark.parametrize("files, problem", [
    ([".woodpecker/a.yml", "elsewhere/a.yml"], "give one check name"),
    ([".woodpecker/audit.yml"], "gives no usable check name"),
    ([".woodpecker/-x.yml"], "gives no usable check name"),
])
def test_two_workflows_cannot_share_a_check_s_name(lab: Lab, hub: Hub, agent: Clone,
                                                   files: list[str], problem: str) -> None:
    lab.set(sync_workflows=files)
    merge(lab, agent, "feat/a", CODE)
    report = run(lab)
    assert report.state == "error" and problem in report.detail
    assert hub.posted == []


# ── waivers ─────────────────────────────────────────────────────────────────

def _waive(lab: Lab, who: Clone, check: str, tip: str) -> subprocess.CompletedProcess[str]:
    who.git("fetch", "--quiet", "origin")
    return who.push(f"{tip}:refs/approvals/sync-waive/{check}/{tip}")


@pytest.fixture
def red_tip(lab: Lab, hub: Hub, agent: Clone, flow: None) -> str:
    """A tip whose recording check is red, and a sync that found it so."""
    del flow
    _plan(lab, recording={"steps": {"recording": 1}})
    tip = merge(lab, agent, "feat/backend", BACKEND)
    assert run(lab, NOW).state == "blocked"
    return tip


def test_the_owner_s_waiver_publishes_that_tip_and_says_so_in_both_places(
        lab: Lab, hub: Hub, red_tip: str) -> None:
    owner = lab.clone("owner")
    assert _waive(lab, owner, "recording", red_tip).returncode == 0
    waived_at = lab.approvals()[-1]["at"]
    report = run(lab, NOW + 60)
    assert report.state == "published", report.detail
    assert "waived: recording" in report.detail
    assert hub.dev() == red_tip
    note = lab.note(red_tip)
    assert note is not None and note["verdict"] == "passed", "the worker's note is kept"
    assert note["sync_waived"] == {"recording": {
        "problems": [f"{FLOW_FILE}: recording: exit 1"], "waived_by": "owner",
        "waived_at": waived_at}}
    assert statuses_on(hub, red_tip) == {REQUIRED: "success",
                                         "homelab/sync/recording": "failure"}
    said = [p for p in hub.posted if p["context"] == "homelab/sync/recording"]
    assert said[0]["description"] == f"waived by owner, {sync._when(waived_at)}"
    assert record(lab)["owed"] == {"recording": {"waived_at": red_tip, "by": "owner",
                                                 "at": waived_at}}


def test_a_waiver_from_any_other_key_is_refused(lab: Lab, hub: Hub, agent: Clone,
                                                red_tip: str) -> None:
    refused = _waive(lab, agent, "recording", red_tip)
    assert refused.returncode != 0 and "only the owner approves" in refused.stderr
    assert run(lab, NOW + 60).state == "blocked"
    assert hub.dev() != red_tip


def test_a_waiver_ref_no_owner_is_on_record_as_pushing_counts_for_nothing(
        lab: Lab, hub: Hub, red_tip: str) -> None:
    """A ref that reached the namespace any other way than the owner's push."""
    _git(lab.bare, "update-ref", f"refs/approvals/sync-waive/recording/{red_tip}", red_tip)
    assert run(lab, NOW + 60).state == "blocked"
    assert hub.dev() != red_tip


def test_a_waiver_named_for_one_commit_and_pointing_at_another_counts_for_nothing(
        lab: Lab, hub: Hub, red_tip: str) -> None:
    owner = lab.clone("owner")
    owner.git("fetch", "--quiet", "origin")
    pushed = owner.push(f"{red_tip}^:refs/approvals/sync-waive/recording/{red_tip}")
    assert pushed.returncode == 0
    assert run(lab, NOW + 60).state == "blocked"


def test_a_waiver_the_owner_has_moved_off_its_tip_is_withdrawn(lab: Lab, hub: Hub,
                                                               red_tip: str) -> None:
    """Nobody deletes an approval ref by a push, so moving it is how the owner takes a
    waiver back. The record of the first push is still there; the ref is what counts."""
    owner = lab.clone("owner")
    assert _waive(lab, owner, "recording", red_tip).returncode == 0
    assert sync.waiver(lab.config(), "recording", red_tip)["pusher"] == "owner"
    moved = owner.push(f"{red_tip}^:refs/approvals/sync-waive/recording/{red_tip}", force=True)
    assert moved.returncode == 0, moved.stderr
    assert sync.waiver(lab.config(), "recording", red_tip) == {}
    assert run(lab, NOW + 60).state == "blocked"
    assert hub.dev() != red_tip


def test_a_waiver_covers_one_tip_and_the_next_needs_its_own(lab: Lab, hub: Hub,
                                                            agent: Clone, red_tip: str) -> None:
    owner = lab.clone("owner")
    later = merge(lab, agent, "feat/more", {"backend/more.py": "z = 1\n"})
    assert _waive(lab, owner, "recording", red_tip).returncode == 0
    report = run(lab, NOW + 60)
    assert report.state == "blocked" and later[:12] in report.detail
    assert hub.dev() != later


def test_a_waiver_for_one_check_does_not_publish_a_tip_whose_other_check_is_red(
        lab: Lab, hub: Hub, agent: Clone, flow: None) -> None:
    del flow
    lab.set(sync_workflows=[FLOW_FILE, OTHER_FILE])
    _plan(lab, recording={"steps": {"recording": 1}}, installed={"steps": {"installed": 1}})
    tip = merge(lab, agent, "feat/both", {**BACKEND, "installer/run.py": "y = 2\n"})
    report = run(lab, NOW)
    assert report.state == "blocked" and report.data == {**report.data, "check": "installed",
                                                         "also": ["recording"]}
    owner = lab.clone("owner")
    assert _waive(lab, owner, "installed", tip).returncode == 0
    report = run(lab, NOW + 60)
    assert report.state == "blocked" and "recording is red" in report.detail
    assert hub.dev() != tip
    assert _waive(lab, owner, "recording", tip).returncode == 0
    assert run(lab, NOW + 120).state == "published"
    assert statuses_on(hub, tip) == {REQUIRED: "success", "homelab/sync/recording": "failure",
                                     "homelab/sync/installed": "failure"}


def test_a_waived_check_is_owed_and_runs_on_a_tip_that_changed_nothing_under_its_paths(
        lab: Lab, hub: Hub, agent: Clone, red_tip: str) -> None:
    owner = lab.clone("owner")
    _waive(lab, owner, "recording", red_tip)
    assert run(lab, NOW + 60).state == "published"
    before = len(workflow_runs(lab))

    later = merge(lab, agent, "feat/docs", DOCS)
    report = run(lab, NOW + 120)
    assert report.state == "blocked", "still red, and this tip has no waiver of its own"
    assert hub.dev() == red_tip
    ran = workflow_runs(lab)[before:]
    assert [r["head"] for r in ran] == [later]
    changed = ran[0]["argv"][ran[0]["argv"].index("--pipeline-changed-files") + 1]
    assert changed == "backend/index.py", "a list the workflow's own path filter matches"


def _the_push_s_answer_is_lost(monkeypatch: pytest.MonkeyPatch, *, github_gone: bool) -> Any:
    """The push to GitHub's trunk lands and reports failure; with ``github_gone`` the
    question that follows it gets no answer either. Returns the real function."""
    real, pushed = sync._remote, []

    def answer_lost(config: Any, *args: str) -> tuple[bool, str, str]:
        if pushed and github_gone and args[0] == "ls-remote":
            return False, "", "no answer in 600 s"
        done = real(config, *args)
        if args[0] == "push" and args[-1].endswith(":refs/heads/dev"):
            pushed.append(True)
            return False, "", "no answer in 600 s"
        return done

    monkeypatch.setattr(sync, "_remote", answer_lost)
    return real


def test_a_push_that_landed_with_its_answer_lost_is_seen_to_have_landed(
        lab: Lab, hub: Hub, agent: Clone, red_tip: str,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub is asked where its trunk is; its answer decides, not the push's."""
    owner = lab.clone("owner")
    _waive(lab, owner, "recording", red_tip)
    _the_push_s_answer_is_lost(monkeypatch, github_gone=False)
    assert run(lab, NOW + 60).state == "published"
    assert hub.dev() == red_tip and list(record(lab)["owed"]) == ["recording"]


def test_a_check_stays_owed_when_the_push_landed_and_nothing_said_so(
        lab: Lab, hub: Hub, agent: Clone, red_tip: str,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """The next run finds the two trunks equal and has nothing else to tell it."""
    owner = lab.clone("owner")
    _waive(lab, owner, "recording", red_tip)
    real = _the_push_s_answer_is_lost(monkeypatch, github_gone=True)
    assert run(lab, NOW + 60).state == "push-refused"
    assert hub.dev() == red_tip, "it landed"
    monkeypatch.setattr(sync, "_remote", real)
    assert run(lab, NOW + 120).state == "in-sync"
    assert list(record(lab)["owed"]) == ["recording"]
    before = len(workflow_runs(lab))
    merge(lab, agent, "feat/docs", DOCS)
    assert run(lab, NOW + 180).state == "blocked"
    assert len(workflow_runs(lab)) == before + 1


def test_a_waived_tip_github_refused_leaves_nothing_owed(lab: Lab, hub: Hub, agent: Clone,
                                                         red_tip: str) -> None:
    """No tip was published on the waiver. A revert merged here afterwards leaves the
    batch with no change under the check's paths, and it is published without it."""
    owner = lab.clone("owner")
    _waive(lab, owner, "recording", red_tip)
    hub.close_trunk()
    assert run(lab, NOW + 60).state == "push-refused"
    assert record(lab)["owed"] == {}
    hub.close_trunk(False)
    before = len(workflow_runs(lab))
    reverted = merge(lab, agent, "revert/backend", {"backend/index.py": "x = 1\n"})
    assert run(lab, NOW + 120).state == "published"
    assert hub.dev() == reverted and len(workflow_runs(lab)) == before
    assert record(lab)["owed"] == {}


def test_a_refused_push_leaves_an_older_debt_as_it_was(lab: Lab, hub: Hub, agent: Clone,
                                                       red_tip: str) -> None:
    owner = lab.clone("owner")
    _waive(lab, owner, "recording", red_tip)
    assert run(lab, NOW + 60).state == "published"
    first = record(lab)["owed"]
    later = merge(lab, agent, "feat/more", {"backend/more.py": "z = 1\n"})
    _waive(lab, owner, "recording", later)
    hub.close_trunk()
    assert run(lab, NOW + 120).state == "push-refused"
    assert record(lab)["owed"] == first, "still owed since the first waiver, not the second"


def test_a_debt_for_a_tip_that_reached_neither_trunk_is_dropped(
        lab: Lab, hub: Hub, agent: Clone, flow: None) -> None:
    """As after a job killed between saving and a push GitHub then refused, and a reset
    that took the tip out of the trunk here."""
    del flow
    stray = _git(lab.bare, "commit-tree", "-m", "in neither trunk",
                 gitio.git(lab.bare, "rev-parse", "refs/heads/dev^{tree}")).stdout.strip()
    memory = sync.read_memory(lab.config())
    memory["owed"] = {"recording": {"waived_at": stray, "by": "owner", "at": NOW}}
    sync.write_memory(lab.config(), memory)
    merge(lab, agent, "feat/docs", DOCS)
    assert run(lab, NOW + 60).state == "published"
    assert workflow_runs(lab) == [] and record(lab)["owed"] == {}


def test_a_debt_counts_from_when_the_waived_tip_is_in_github_s_trunk(
        lab: Lab, hub: Hub, agent: Clone, red_tip: str) -> None:
    """Saved before the push, so it can be there for a tip that was never published.
    Until that tip is in GitHub's trunk the waived change is still in this batch, where
    the check is due by its paths; a batch that takes the change back out owes nothing."""
    memory = sync.read_memory(lab.config())
    memory["owed"] = {"recording": {"waived_at": red_tip, "by": "owner", "at": NOW}}
    sync.write_memory(lab.config(), memory)
    before = len(workflow_runs(lab))
    reverted = merge(lab, agent, "revert/backend", {"backend/index.py": "x = 1\n"})
    assert run(lab, NOW + 60).state == "published" and hub.dev() == reverted
    assert len(workflow_runs(lab)) == before


def test_a_check_the_settings_no_longer_name_is_owed_no_longer_and_the_run_says_so(
        lab: Lab, hub: Hub, agent: Clone, red_tip: str) -> None:
    """The settings are the owner's and can turn a check off outright. A debt for a
    check they do not name could never be paid, and would stop publishing for good."""
    owner = lab.clone("owner")
    _waive(lab, owner, "recording", red_tip)
    assert run(lab, NOW + 60).state == "published"
    lab.set(sync_workflows=[])
    later = merge(lab, agent, "feat/docs", DOCS)
    report = run(lab, NOW + 120)
    assert report.state == "published" and hub.dev() == later
    assert "recording was owed since a waiver and the settings no longer name it" in report.detail
    assert record(lab)["owed"] == {} and len(record(lab)["told"]) == 1


def test_a_check_stays_owed_when_the_job_is_killed_as_the_push_lands(
        lab: Lab, hub: Hub, agent: Clone, red_tip: str,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """Nothing after the push runs, the end-of-run saving included. What is owed was
    saved before it."""
    owner = lab.clone("owner")
    _waive(lab, owner, "recording", red_tip)
    real = sync._remote

    def killed(config: Any, *args: str) -> tuple[bool, str, str]:
        done = real(config, *args)
        if args[0] == "push" and args[-1].endswith(":refs/heads/dev"):
            raise KeyboardInterrupt
        return done

    monkeypatch.setattr(sync, "_remote", killed)
    with pytest.raises(KeyboardInterrupt):
        run(lab, NOW + 60)
    assert hub.dev() == red_tip, "it landed"
    monkeypatch.setattr(sync, "_remote", real)
    assert run(lab, NOW + 120).state == "in-sync"
    assert list(record(lab)["owed"]) == ["recording"]


def test_a_side_branch_is_not_forgotten_when_the_job_is_killed_as_the_push_lands(
        lab: Lab, hub: Hub, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    """No waiver here: the side branch alone is what the job must still know of, or it
    stays on GitHub for good."""
    tip = merge(lab, agent, "feat/a", CODE)
    real = sync._remote

    def killed(config: Any, *args: str) -> tuple[bool, str, str]:
        done = real(config, *args)
        if args[0] == "push" and args[-1].endswith(":refs/heads/dev"):
            raise KeyboardInterrupt
        return done

    monkeypatch.setattr(sync, "_remote", killed)
    with pytest.raises(KeyboardInterrupt):
        run(lab)
    assert hub.heads() == {"refs/heads/dev": tip, "refs/heads/homelab-sync/1": tip}
    monkeypatch.setattr(sync, "_remote", real)
    assert run(lab).state == "in-sync"
    assert hub.heads() == {"refs/heads/dev": tip}


def test_a_run_killed_after_pushing_the_side_branch_leaves_none_behind(
        lab: Lab, hub: Hub, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    """Killed between pushing the side branch and posting the status, with nothing
    saved: the next run has the same number, takes the same name, and removes the
    branch when it is done."""
    tip = merge(lab, agent, "feat/a", CODE)

    def killed(*args: Any) -> str:
        raise KeyboardInterrupt

    monkeypatch.setattr(lab_forge.Forge, "post_status", killed)
    with pytest.raises(KeyboardInterrupt):
        run(lab)
    assert "refs/heads/homelab-sync/1" in hub.heads()
    monkeypatch.undo()
    make_env(monkeypatch, lab)
    assert run(lab).state == "published"
    assert hub.heads() == {"refs/heads/dev": tip}


def test_a_side_branch_and_its_pull_request_survive_a_lost_memory(lab: Lab, hub: Hub,
                                                                  agent: Clone) -> None:
    """Rebuilt from the record: no second pull request, no branch left behind."""
    tip = merge(lab, agent, "feat/a", CODE)
    _drop_note(lab, tip)
    assert run(lab).state == "fallback"
    sync.memory_file(lab.config()).unlink()
    assert run(lab).state == "fallback" and len(hub.pulls) == 1
    hub.set_status(tip, REQUIRED, "success")
    assert run(lab).state == "published"
    sync.memory_file(lab.config()).unlink()
    assert run(lab).state == "in-sync"
    assert hub.heads() == {"refs/heads/dev": tip}, "the retired branch was still known"


@pytest.mark.parametrize("lost", ['{"run": 9, "owed": ', None])
def test_a_check_stays_owed_when_the_job_s_memory_is_lost(
        lab: Lab, hub: Hub, agent: Clone, red_tip: str, lost: str | None) -> None:
    owner = lab.clone("owner")
    _waive(lab, owner, "recording", red_tip)
    assert run(lab, NOW + 60).state == "published"
    file = sync.memory_file(lab.config())
    file.write_text(lost) if lost is not None else file.unlink()
    before = len(workflow_runs(lab))
    later = merge(lab, agent, "feat/docs", DOCS)
    assert run(lab, NOW + 120).state == "blocked", "the waiver did not become permanent"
    assert len(workflow_runs(lab)) == before + 1 and hub.dev() != later


def test_an_owed_check_that_passes_once_is_owed_no_longer(lab: Lab, hub: Hub, agent: Clone,
                                                          red_tip: str) -> None:
    owner = lab.clone("owner")
    _waive(lab, owner, "recording", red_tip)
    run(lab, NOW + 60)
    _plan(lab, recording={"steps": {"recording": 0}})
    later = merge(lab, agent, "feat/docs", DOCS)
    assert run(lab, NOW + 120).state == "published"
    assert statuses_on(hub, later)["homelab/sync/recording"] == "success"
    assert record(lab)["owed"] == {}
    before = len(workflow_runs(lab))
    merge(lab, agent, "feat/more-docs", {"README.md": "changed again\n"})
    assert run(lab, NOW + 180).state == "published"
    assert len(workflow_runs(lab)) == before, "back to running by path alone"


def test_an_owed_check_with_nothing_left_under_its_paths_cannot_be_run(
        lab: Lab, hub: Hub, agent: Clone, red_tip: str) -> None:
    """Owed, and every file under its paths has gone: the pipeline tool would not start
    the workflow for any list, so the job says it cannot be run. That is a red."""
    owner = lab.clone("owner")
    _waive(lab, owner, "recording", red_tip)
    assert run(lab, NOW + 60).state == "published"
    gone = merge(lab, agent, "feat/remove", {"backend/index.py": None})
    assert run(lab, NOW + 120).state == "blocked"
    _waive(lab, owner, "recording", gone)
    assert run(lab, NOW + 180).state == "published"
    assert sync._stand_in(lab.bare, gone, ("backend/**",)) == []
    before = len(workflow_runs(lab))
    merge(lab, agent, "feat/docs", DOCS)
    report = run(lab, NOW + 240)
    assert report.state == "blocked" and "holds no file under its paths" in report.detail
    assert len(workflow_runs(lab)) == before


@pytest.mark.usefixtures("flow")
def test_a_changed_file_the_pipeline_tool_cannot_be_given_is_a_red(lab: Lab,
                                                                  hub: Hub) -> None:
    """A name with a comma cannot be in the tool's comma list; the worker refuses such
    a branch, so it reaches the trunk here only another way."""
    source = lab.clone(None)
    source.git("checkout", "--quiet", "-B", "dev", "origin/dev")
    source.commit({"backend/a,b.py": "x = 1\n"}, "a name with a comma")
    lab.bring(source.path, "dev")
    report = run(lab)
    assert report.state == "blocked" and "it cannot be run" in report.detail
    assert workflow_runs(lab) == []


def test_a_status_for_a_check_that_cannot_be_posted_stops_the_push(
        lab: Lab, hub: Hub, red_tip: str) -> None:
    """The record on GitHub is a condition of the waiver: no record, no push."""
    owner = lab.clone("owner")
    _waive(lab, owner, "recording", red_tip)
    hub.refuse_context = "homelab/sync/"
    report = run(lab, NOW + 60)
    assert report.state == "error", report.detail
    assert "the status of recording could not be posted" in report.detail
    assert "nothing was pushed" in report.detail
    assert hub.dev() != red_tip
    assert statuses_on(hub, red_tip) == {REQUIRED: "success"}
    hub.refuse_context = ""
    assert run(lab, NOW + 120).state == "published"
    assert statuses_on(hub, red_tip)["homelab/sync/recording"] == "failure"


# ── a merge tested with no network ──────────────────────────────────────────

def _offline_merge(lab: Lab, agent: Clone) -> str:
    lab.set(network_check=DOWN)
    tip = merge(lab, agent, "feat/offline", CODE)
    note = lab.note(tip)
    assert note is not None and note["offline"] is True
    lab.set(network_check=[])
    return tip


def test_an_offline_merge_with_no_audit_named_goes_to_a_pull_request(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    tip = _offline_merge(lab, agent)
    report = run(lab)
    assert report.state == "fallback" and "dependency audit" in report.detail
    assert hub.posted == [] and hub.dev() != tip


def test_an_offline_merge_is_published_once_the_audit_passes_on_the_tip(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    both_get(lab, hub, {AUDIT_FILE: AUDIT})
    lab.set(sync_audit_workflow=AUDIT_FILE)
    there = lab.dev()
    _plan(lab, audit={"steps": {"audit": 0}})
    tip = _offline_merge(lab, agent)
    assert run(lab).state == "published"
    ran = workflow_runs(lab, "the audit workflow")
    assert [(r["head"], r["trunk"]) for r in ran] == [(tip, there)]
    assert statuses_on(hub, tip) == {REQUIRED: "success"}


def test_an_audit_that_finds_something_sends_the_batch_to_a_pull_request(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    both_get(lab, hub, {AUDIT_FILE: AUDIT})
    lab.set(sync_audit_workflow=AUDIT_FILE)
    _plan(lab, audit={"steps": {"audit": 1}})
    tip = _offline_merge(lab, agent)
    report = run(lab)
    assert report.state == "fallback" and "audit: exit 1" in report.detail
    assert hub.posted == [] and hub.dev() != tip


def test_an_online_merge_needs_no_audit(lab: Lab, hub: Hub, agent: Clone) -> None:
    both_get(lab, hub, {AUDIT_FILE: AUDIT})
    lab.set(sync_audit_workflow=AUDIT_FILE)
    merge(lab, agent, "feat/a", CODE)
    assert run(lab).state == "published"
    assert workflow_runs(lab, "the audit workflow") == []


@pytest.mark.parametrize("held, its_plan, state, said", [
    (None, {}, "fallback", "does not hold it"),
    ("steps: [audit]\n# the audit workflow\n", {}, "fallback", "cannot be read"),
    (AUDIT, {"machine_failure": "no docker"}, "machine-failure", "no docker"),
])
def test_an_audit_that_cannot_be_run_vouches_for_nothing(
        lab: Lab, hub: Hub, agent: Clone, held: str | None, its_plan: dict[str, Any],
        state: str, said: str) -> None:
    if held is not None:
        both_get(lab, hub, {AUDIT_FILE: held})
    lab.set(sync_audit_workflow=AUDIT_FILE)
    _plan(lab, audit=its_plan)
    tip = _offline_merge(lab, agent)
    report = run(lab)
    assert report.state == state and said in report.detail
    assert hub.posted == [] and hub.dev() != tip


# ── the token and the API ───────────────────────────────────────────────────

def test_with_no_token_nothing_is_pushed(lab: Lab, hub: Hub, agent: Clone,
                                         tmp_path: Path) -> None:
    there = hub.dev()
    merge(lab, agent, "feat/a", CODE)
    for file, said in (("", "name no token file"), (str(tmp_path / "missing"), "cannot be read"),
                       (str(tmp_path / "empty"), "is empty")):
        (tmp_path / "empty").write_text("\n")
        lab.set(github_token_file=file)
        report = run(lab)
        assert report.state == "error" and said in report.detail
        assert hub.heads() == {"refs/heads/dev": there}, "not even the side branch"


def test_a_status_the_token_may_not_post_stops_the_push_and_the_next_run_finishes(
        lab: Lab, hub: Hub, agent: Clone) -> None:
    there = hub.dev()
    tip = merge(lab, agent, "feat/a", CODE)
    hub.refuse_statuses = True
    report = run(lab)
    assert report.state == "error"
    assert "HTTP 403: Resource not accessible by personal access token" in report.detail
    assert hub.dev() == there
    assert TOKEN not in report.detail and TOKEN not in lab.show(sync.STATUS_REF)
    assert TOKEN not in sync.memory_file(lab.config()).read_text()
    hub.refuse_statuses = False
    assert run(lab).state == "published"
    assert hub.heads() == {"refs/heads/dev": tip}, "the one side branch was used again"


def test_the_token_is_sent_to_the_api_and_follows_no_redirect(lab: Lab, hub: Hub,
                                                              agent: Clone) -> None:
    """A redirect answered would carry the token to wherever it pointed; here it would
    also have come back as a green status on a commit that has none."""
    tip = merge(lab, agent, "feat/a", CODE)
    _drop_note(lab, tip)
    hub.redirect = True
    client = lab_forge.Forge(hub.api, SLUG, lab.config().github_token_file)
    assert client.status_of(tip, REQUIRED) is None, "not known, which is not none"
    assert client.request("GET", f"commits/{tip}/status")[0] == 302
    assert hub.elsewhere == []
    assert {r["authorization"] for r in hub.requests} == {f"token {TOKEN}"}


@pytest.mark.parametrize("api", ["http://api.example.invalid", "ftp://127.0.0.1/x",
                                 "api.example.invalid"])
def test_the_token_goes_over_https_or_to_this_machine_only(tmp_path: Path, api: str) -> None:
    token = tmp_path / "token"
    token.write_text(TOKEN)
    with pytest.raises(lab_forge.ForgeError, match="must be https"):
        lab_forge.Forge(api, SLUG, str(token))
    assert lab_forge.Forge("https://api.example.invalid", SLUG, str(token)).owner == "acme"


def test_an_api_that_does_not_answer_is_not_a_green(tmp_path: Path) -> None:
    token = tmp_path / "token"
    token.write_text(TOKEN)
    client = lab_forge.Forge("http://127.0.0.1:9", SLUG, str(token), timeout=2)
    assert client.request("GET", "commits/abc/status") == (0, None)
    assert client.status_of("abc", REQUIRED) is None
    assert client.pull_is_open(40) is True, "not known is not closed"
    assert client.post_status("abc", REQUIRED, "success", "x") == "no answer from the API"
    assert client.open_pull("a", "dev", "t", "b") == (0, "no answer from the API")


def test_an_answer_that_is_not_json_is_read_as_its_code_alone(lab: Lab, hub: Hub) -> None:
    client = lab_forge.Forge(hub.api, SLUG, lab.config().github_token_file)
    assert client.request("GET", "nothing/here") == (404, {"message": "Not Found"})
    assert client.request("GET", "plain") == (502, None)
    assert lab_forge._said(500, None) == "HTTP 500"
    assert client.post_status("0" * 40, REQUIRED, "success", "d" * 500).startswith("HTTP 422")
    assert client.request("GET", "cut") == (0, None), "an answer cut short is no answer"
    hub.set_status(hub.dev(), "another/check", "success")
    assert client.status_of(hub.dev(), REQUIRED) == ("", "")
    assert client.status_of("0" * 40, REQUIRED) == ("", "")
    hub.set_status(hub.dev(), REQUIRED, "success", "by the server")
    assert client.status_of(hub.dev(), REQUIRED) == ("success", "by the server")
    hub.fail_reads = True
    assert client.status_of(hub.dev(), REQUIRED) is None, (
        "a body that says success under a code that says failure is not a success")
    assert client.pull_is_open(99) is True and client.pull_is_open(40) is True


def test_a_long_description_is_cut_to_what_github_takes(lab: Lab, hub: Hub) -> None:
    client = lab_forge.Forge(hub.api, SLUG, lab.config().github_token_file)
    assert client.post_status(hub.dev(), "x", "success", "d" * 500) == ""
    assert len(hub.posted[-1]["description"]) == lab_forge.DESCRIPTION_LIMIT


# ── a run that fails, and the script ────────────────────────────────────────

def test_a_run_that_raises_is_recorded_and_the_next_one_starts_afresh(
        lab: Lab, hub: Hub, agent: Clone, monkeypatch: pytest.MonkeyPatch) -> None:
    tip = merge(lab, agent, "feat/a", CODE)

    def broken(*args: Any) -> None:
        raise gitio.GitError("the disk is full")

    monkeypatch.setattr(sync, "check_chain", broken)
    report = run(lab)
    assert report.state == "error" and "GitError: the disk is full" in report.detail
    assert record(lab)["state"] == "error" and record(lab)["run"] == 1
    monkeypatch.undo()
    make_env(monkeypatch, lab)
    assert run(lab).state == "published" and hub.dev() == tip
    assert record(lab)["run"] == 2


def make_env(monkeypatch: pytest.MonkeyPatch, lab: Lab) -> None:
    """Put back what ``monkeypatch.undo`` took with the one patch a test wanted gone."""
    from _homelab_harness import GIT_ENV
    for name, value in GIT_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("HG_HOMELAB_CONFIG", str(lab.config_file))


EMPTY = {"run": 0, "last_success_at": None, "checks": {}, "owed": {}, "side": {},
         "blocked": {}, "resolved": {}, "requeues": {}, "drop": [], "requeued": [], "kept": [],
         "tell": []}


def test_a_memory_file_that_cannot_be_read_is_rebuilt_from_the_record(lab: Lab,
                                                                      hub: Hub) -> None:
    lab.state.mkdir(exist_ok=True)
    file = sync.memory_file(lab.config())
    assert sync.read_memory(lab.config()) == EMPTY, "no file and no record: a first run"
    file.write_text('{"run": 7, "checks": 3, "drop": {}}')
    assert sync.read_memory(lab.config()) == {**EMPTY, "run": 7}
    run(lab)
    for lost in ('{"run": 7, "checks": [', "[]", None):
        file.write_text(lost) if lost is not None else file.unlink()
        assert sync.read_memory(lab.config()) == {**EMPTY, "run": 8, "last_success_at": NOW}
    _git(lab.bare, "update-ref", sync.STATUS_REF,
         gitio.store_blob(lab.bare, "not JSON"))
    assert sync.read_memory(lab.config()) == EMPTY
    _git(lab.bare, "update-ref", sync.STATUS_REF, gitio.store_blob(lab.bare, "[1]"))
    assert sync.read_memory(lab.config()) == EMPTY


def test_a_memory_that_cannot_be_saved_is_said_and_the_record_is_still_written(
        lab: Lab, hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    def full(*args: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(sync, "write_memory", full)
    report = run(lab)
    assert report.state == "in-sync"
    assert "what the job remembers could not be saved" in report.detail
    assert record(lab)["run"] == 1


def test_the_memory_is_on_the_disk_before_it_takes_the_old_file_s_place(
        lab: Lab, hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    """The file, and then the directory that holds its new name."""
    lab.state.mkdir(exist_ok=True)
    order: list[str] = []
    real_sync, real_replace = sync.os.fsync, sync.os.replace
    monkeypatch.setattr(sync.os, "fsync", lambda fd: (order.append("fsync"), real_sync(fd))[1])
    monkeypatch.setattr(sync.os, "replace",
                        lambda a, b: (order.append("replace"), real_replace(a, b))[1])
    sync.write_memory(lab.config(), {"run": 3})
    assert order == ["fsync", "replace", "fsync"]
    assert sync.read_memory(lab.config())["run"] == 3


def test_a_git_command_that_gets_no_answer_has_failed(lab: Lab, hub: Hub,
                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    def never(*args: Any, **kwargs: Any) -> None:
        raise subprocess.TimeoutExpired(cmd="git", timeout=kwargs["timeout"])

    monkeypatch.setattr(sync.subprocess, "run", never)
    assert sync._remote(lab.config(), "ls-remote", "x") == (False, "", "no answer in 600 s")
    assert sync.bring_home(lab.config()) == ("unreachable", "no answer in 600 s")


def test_a_fetch_that_fails_after_the_listing_is_an_error_not_an_outage(
        lab: Lab, hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    real = sync._remote

    def fetch_fails(config: Any, *args: str) -> tuple[bool, str, str]:
        return (False, "", "fatal: the connection dropped") if args[0] == "fetch" else real(
            config, *args)

    monkeypatch.setattr(sync, "_remote", fetch_fails)
    report = run(lab)
    assert report.state == "error" and "the connection dropped" in report.detail
    assert record(lab)["github_reachable"] is True, "GitHub answered the listing"


@pytest.mark.parametrize("said", [
    "git@github.com: Permission denied (publickey).\nfatal: Could not read from remote",
    "remote: Invalid username or password.\nfatal: Authentication failed for 'https://x/'",
    "fatal: could not read Username for 'https://github.com': terminal prompts disabled",
    "fatal: could not read Password for 'https://u@github.com': terminal prompts disabled",
    "ERROR: Repository not found.\nfatal: Could not read from remote repository.",
    "Host key verification failed.\nfatal: Could not read from remote repository.",
    "fatal: unable to access 'https://github.com/a/b/': The requested URL returned error: 403",
    "fatal: unable to access 'https://github.com/a/b/': The requested URL returned error: 401",
])
def test_a_github_that_answers_and_refuses_is_not_called_unreachable(
        lab: Lab, hub: Hub, monkeypatch: pytest.MonkeyPatch, said: str) -> None:
    """The warning that waits for GitHub to be reachable must not stay quiet for this."""
    monkeypatch.setattr(sync, "_remote", lambda config, *args: (False, "", said))
    report = run(lab)
    assert report.state == "error" and "would not have this machine" in report.detail
    assert record(lab)["github_reachable"] is True


def test_a_github_that_does_not_answer_is_unreachable(
        lab: Lab, hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sync, "_remote", lambda config, *args: (
        False, "", "ssh: connect to host github.com port 22: Connection timed out"))
    assert run(lab).state == "unreachable"
    assert record(lab)["github_reachable"] is False


def test_the_script_runs_once_and_says_how_it_ended(lab: Lab, hub: Hub, agent: Clone,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    tip = merge(lab, agent, "feat/a", CODE)
    assert sync.main(["--once"]) == 0
    assert f"sync: published: GitHub's dev is now {tip[:12]} (1 commit(s))" in capsys.readouterr().out
    assert hub.dev() == tip


def test_there_is_one_sync_job(lab: Lab, hub: Hub, capsys: pytest.CaptureFixture[str]) -> None:
    lab.state.mkdir(exist_ok=True)
    with (lab.state / "sync.lock").open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert sync.main(["--once"]) == 1
    assert "another sync holds the lock" in capsys.readouterr().err


def test_the_installed_script_starts_and_says_it_has_nothing_to_sync(lab: Lab) -> None:
    done = subprocess.run([sys.executable, str(HOMELAB / "sync"), "--once"],
                          capture_output=True, text=True, check=False)
    assert done.returncode == 1, done.stderr
    assert done.stdout.startswith("sync: not-configured:")


def test_the_job_goes_on_running_until_stopped(lab: Lab, hub: Hub,
                                               monkeypatch: pytest.MonkeyPatch,
                                               capsys: pytest.CaptureFixture[str]) -> None:
    slept: list[float] = []

    def stop_after_two(seconds: float) -> None:
        slept.append(seconds)
        if len(slept) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(sync, "time", SimpleNamespace(
        time=time.time, sleep=stop_after_two, strftime=time.strftime, gmtime=time.gmtime))
    with pytest.raises(KeyboardInterrupt):
        sync.main(["--interval", "7"])
    assert slept == [7.0, 7.0]
    assert capsys.readouterr().out.count("sync: in-sync:") == 2
