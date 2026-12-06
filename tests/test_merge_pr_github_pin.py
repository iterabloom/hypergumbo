# SPDX-License-Identifier: AGPL-3.0-or-later
"""The commit a merge is checked on is the commit that is merged (GitHub arm).

``merge-pr`` reads a pull request's head once and then polls or reads that
commit's CI status. The forge can be behind a push by seconds, and a push can
land while CI is polled: without a pin, the merge request named no commit, so a
head that no CI run had checked could be merged on another commit's green. The
lib records the commit a poll passed on (``CI_PASSED_SHA``) and the merge
request carries it as ``sha``; GitHub then refuses a head that moved (409).

These cases drive the real ``scripts/merge-pr`` and the real lib against the
fake ``curl`` of ``_forge_github_harness``. The fixture for ``GET /pulls/42``
answers every read of the pull request, the one after the merge request too,
so a run here never ends "merged": what is asserted is the merge request that
was sent, or that none was.
"""
# covers: scripts/merge-pr
from __future__ import annotations

import json

from _forge_github_harness import bindir_with_fakes, calls, fake_repo, run_lib, run_script

_GH = {"HYPERGUMBO_FORGE_BACKEND": "github", "HG_GITHUB_TOKEN": "tok"}
SHA = "a1" * 20
PULL = "https://api.github.com/repos/o/r/pulls/42"


def _pull(merged: bool = False) -> str:
    return json.dumps({"state": "open", "merged": merged, "title": "t", "body": "b",
                       "head": {"sha": SHA, "ref": "feat"}, "base": {"ref": "dev"}})


def _status(state: str) -> dict:
    return {"match": f"/commits/{SHA}/status", "code": 200,
            "body": json.dumps({"state": state, "statuses": []})}


def _merge_requests(log) -> list[dict]:
    return [json.loads(c["data"]) for c in calls(log)
            if c["method"] == "PUT" and (c["url"] or "").endswith("/pulls/42/merge")]


def _run_merge_pr(tmp_path, fixtures, *argv: str, **env: str):
    repo = fake_repo(tmp_path, "https://github.com/o/r.git")
    return run_script("merge-pr", repo, ("42", *argv), fixtures=fixtures, env={**_GH, **env},
                      bindir=bindir_with_fakes(tmp_path))


_MERGE_OK = {"match": f"PUT {PULL}/merge", "code": 200, "body": json.dumps({"merged": True})}
_PULL_OPEN = {"match": f"GET {PULL}", "code": 200, "body": _pull()}


class TestMergePrPinsTheCommitItChecked:
    def test_a_green_status_is_merged_on_that_commit_and_no_other(self, tmp_path) -> None:
        r, logs = _run_merge_pr(tmp_path, [
            {"match": f"PUT {PULL}/merge", "code": 200, "body": json.dumps({"merged": True})},
            _status("success"),
            {"match": f"GET {PULL}", "code": 200, "body": _pull()},
        ])
        sent = _merge_requests(logs["curl"])
        assert sent, r.stdout + r.stderr  # reach: a merge was asked for
        assert sent[0] == {"merge_method": "rebase", "sha": SHA}

    def test_a_head_that_moved_is_refused_and_the_run_says_so(self, tmp_path) -> None:
        r, logs = _run_merge_pr(tmp_path, [
            {"match": f"PUT {PULL}/merge", "code": 409,
             "body": json.dumps({"message": "Head branch was modified. Review and try the merge again."})},
            _status("success"),
            {"match": f"GET {PULL}", "code": 200, "body": _pull()},
        ])
        assert r.returncode == 1, r.stdout + r.stderr
        assert _merge_requests(logs["curl"]), "no merge was asked for"  # reach
        assert f"head is not the commit CI passed on ({SHA[:7]})" in r.stdout, r.stdout
        assert "nothing was merged" in r.stdout

    def test_a_poll_that_passes_is_merged_on_the_commit_it_polled(self, tmp_path) -> None:
        """``--wait-for-ci``: the poll (its test seam answers "passed") and the merge request
        in one run of the real script."""
        r, logs = _run_merge_pr(tmp_path, [_MERGE_OK, _PULL_OPEN], "--wait-for-ci",
                                AUTOPR_TEST_POLL_EXITS="0",
                                AUTOPR_TEST_POLL_EXITS_POS=str(tmp_path / "pos"))
        sent = _merge_requests(logs["curl"])
        assert sent, r.stdout + r.stderr  # reach
        assert sent[0] == {"merge_method": "rebase", "sha": SHA}

    def test_a_red_aggregate_whose_gate_job_passed_is_merged_pinned(self, tmp_path) -> None:
        """GitHub's status entries carry ``state``; the gate job is read by that key."""
        body = json.dumps({"state": "failure", "statuses": [
            {"context": "ci/x/pytest", "state": "failure"},
            {"context": "ci/x/ci-complete", "state": "success"}]})
        r, logs = _run_merge_pr(tmp_path, [
            _MERGE_OK, {"match": f"/commits/{SHA}/status", "code": 200, "body": body}, _PULL_OPEN])
        sent = _merge_requests(logs["curl"])
        assert sent, r.stdout + r.stderr  # reach
        assert sent[0] == {"merge_method": "rebase", "sha": SHA}

    def test_a_status_that_cannot_be_read_asks_for_no_merge(self, tmp_path) -> None:
        """It used to "proceed with caution": a merge with no CI verdict and no pin."""
        r, logs = _run_merge_pr(tmp_path, [
            _MERGE_OK, {"match": f"/commits/{SHA}/status", "code": 500, "body": "{}"}, _PULL_OPEN])
        assert r.returncode == 1, r.stdout + r.stderr
        assert "refusing to merge" in r.stdout and "--wait-for-ci" in r.stdout, r.stdout
        assert not _merge_requests(logs["curl"])

    def test_a_status_with_no_known_state_asks_for_no_merge(self, tmp_path) -> None:
        r, logs = _run_merge_pr(tmp_path, [_MERGE_OK, _status(""), _PULL_OPEN])
        assert r.returncode == 1, r.stdout + r.stderr
        assert "refusing to merge" in r.stdout, r.stdout
        assert not _merge_requests(logs["curl"])

    def test_a_pending_status_asks_for_no_merge(self, tmp_path) -> None:
        """Control: the refusal that was already there."""
        r, logs = _run_merge_pr(tmp_path, [
            _status("pending"),
            {"match": f"GET {PULL}", "code": 200, "body": _pull()},
        ])
        assert r.returncode == 1 and not _merge_requests(logs["curl"]), r.stdout


class TestThePollRecordsWhatItPassedOn:
    def _poll(self, tmp_path, exits: str) -> str:
        repo = fake_repo(tmp_path, "https://github.com/o/r.git")
        r, _ = run_lib(
            repo, f'detect_api_base; poll_ci {SHA} >/dev/null; echo "RC=$? PIN=${{CI_PASSED_SHA:-none}}"',
            env={**_GH, "AUTOPR_TEST_POLL_EXITS": exits,
                 "AUTOPR_TEST_POLL_EXITS_POS": str(tmp_path / "pos")},
            bindir=bindir_with_fakes(tmp_path))
        return r.stdout.strip().splitlines()[-1]

    def test_a_poll_that_passes_records_its_commit(self, tmp_path) -> None:
        assert self._poll(tmp_path, "0") == f"RC=0 PIN={SHA}"

    def test_a_poll_that_fails_after_one_that_passed_leaves_nothing_recorded(self, tmp_path) -> None:
        repo = fake_repo(tmp_path, "https://github.com/o/r.git")
        r, _ = run_lib(
            repo, f'detect_api_base; poll_ci {SHA} >/dev/null; poll_ci {"b2" * 20} >/dev/null; '
                  'echo "RC=$? PIN=${CI_PASSED_SHA:-none}"',
            env={**_GH, "AUTOPR_TEST_POLL_EXITS": "0:1",
                 "AUTOPR_TEST_POLL_EXITS_POS": str(tmp_path / "pos")},
            bindir=bindir_with_fakes(tmp_path))
        assert r.stdout.strip().splitlines()[-1] == "RC=1 PIN=none", r.stdout

    def test_a_poll_that_does_not_pass_records_nothing(self, tmp_path) -> None:
        assert self._poll(tmp_path, "1") == "RC=1 PIN=none"
        timed_out = tmp_path / "timed-out"
        timed_out.mkdir()
        assert self._poll(timed_out, "2") == "RC=2 PIN=none"


class TestTheMergeRequest:
    def _merge(self, tmp_path, assignment: str, code: int = 200, **env: str):
        repo = fake_repo(tmp_path, "https://github.com/o/r.git")
        return run_lib(
            repo, f'detect_api_base; {assignment} do_merge 42 "t" "d" "abc123"; echo "RC=$?"',
            fixtures=[
                {"match": f"PUT {PULL}/merge", "code": code, "body": json.dumps({"merged": code == 200})},
                {"match": f"GET {PULL}", "code": 200, "body": json.dumps({"merged": False})},
            ], env={**_GH, **env}, bindir=bindir_with_fakes(tmp_path))

    def test_a_value_from_the_callers_environment_is_not_a_poll_that_passed(self, tmp_path) -> None:
        _r, log = self._merge(tmp_path, "", CI_PASSED_SHA="b2" * 20)
        assert _merge_requests(log)[0] == {"merge_method": "rebase"}

    def test_with_no_poll_recorded_the_request_names_no_commit(self, tmp_path) -> None:
        """A caller that checked nothing through the lib is not given a pin it did not earn."""
        _r, log = self._merge(tmp_path, "")
        assert _merge_requests(log)[0] == {"merge_method": "rebase"}

    def test_a_recorded_value_that_is_no_commit_id_asks_for_no_merge(self, tmp_path) -> None:
        r, log = self._merge(tmp_path, "CI_PASSED_SHA=abc123;")
        assert "RC=1" in r.stdout and not _merge_requests(log), r.stdout
        assert "is not a commit id" in r.stdout
