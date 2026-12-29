# SPDX-License-Identifier: AGPL-3.0-or-later
"""``create_pr`` opens a pull request from a branch that is already pushed.

A push to GitHub opens no pull request, so ``auto-pr`` and ``prepare-release``
open theirs through this function in ``scripts/lib/forgejo-api.sh``: one
``POST /pulls`` whose answer carries the new number.

How it is tested. The library is sourced into a bash subprocess and
``api_post`` is redefined after the source line, so the function's own work is
what runs: the payload it builds, the number it reads back, and what it returns
when the request fails. ``AUTOPR_TEST_CREATE_PR`` is the function's test seam
(a number to return, or ``fail``) for the tests of the scripts that call it;
the first two tests here pin the seam itself.
"""
# covers: scripts/lib/forgejo-api.sh

from __future__ import annotations

import json
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
FORGEJO_LIB = REPO_ROOT / "scripts" / "lib" / "forgejo-api.sh"


def _run_lib(body: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Source forgejo-api.sh and run a bash snippet against its functions."""
    full_env = {"PATH": "/usr/bin:/bin"}
    if env:
        full_env.update(env)
    return subprocess.run(
        ["bash", "-c", f"source '{FORGEJO_LIB}' >/dev/null 2>&1\n{body}"],
        env=full_env,
        capture_output=True,
        text=True,
        timeout=30,
    )


# ----------------------------------------------------------------------
# create_pr
# ----------------------------------------------------------------------
class TestCreatePr:
    def test_seam_returns_number(self) -> None:
        r = _run_lib(
            'AUTOPR_TEST_CREATE_PR=4321 create_pr h b t body; '
            'echo "RC=$? NUM=$CREATED_PR_NUM"'
        )
        assert "RC=0 NUM=4321" in r.stdout, r.stdout + r.stderr

    def test_seam_fail_returns_nonzero(self) -> None:
        r = _run_lib('AUTOPR_TEST_CREATE_PR=fail create_pr h b t body; echo "RC=$?"')
        assert "RC=1" in r.stdout, r.stdout + r.stderr

    def test_real_path_extracts_number_from_api_response(self) -> None:
        # Redefine api_post AFTER sourcing so create_pr uses the mock.
        r = _run_lib(
            'api_post() { API_RESPONSE='"'"'{"number": 99}'"'"'; API_HTTP_CODE=201; return 0; }\n'
            'create_pr mybranch dev "my title" "the body"\n'
            'echo "RC=$? NUM=$CREATED_PR_NUM"'
        )
        assert "RC=0 NUM=99" in r.stdout, r.stdout + r.stderr

    def test_real_path_payload_has_head_base_title(self, tmp_path: Path) -> None:
        cap = tmp_path / "payload.json"
        body = (
            'api_post() { printf "%s" "$2" > CAPFILE; '
            'API_RESPONSE='"'"'{"number": 5}'"'"'; return 0; }\n'
            'create_pr mybranch dev "my title" "the body"\n'
            'echo "RC=$?"'
        ).replace("CAPFILE", str(cap))
        r = _run_lib(body)
        assert "RC=0" in r.stdout, r.stdout + r.stderr
        payload = json.loads(cap.read_text())
        assert payload == {
            "title": "my title",
            "body": "the body",
            "head": "mybranch",
            "base": "dev",
        }, payload

    def test_real_path_api_failure_returns_nonzero(self) -> None:
        r = _run_lib(
            'api_post() { return 1; }\n'
            'create_pr b dev t body; echo "RC=$?"'
        )
        assert "RC=1" in r.stdout, r.stdout + r.stderr
