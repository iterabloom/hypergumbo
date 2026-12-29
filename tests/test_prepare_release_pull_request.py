# SPDX-License-Identifier: AGPL-3.0-or-later
"""How ``scripts/prepare-release`` opens the dev-to-main pull request (step 7).

The release commit reaches ``dev`` in step 6, by ``auto-pr``. Step 7 then
opens the pull request from ``dev`` into ``main`` through the forge library:
``load_env`` for the token, ``detect_api_base`` for the repository, and
``create_pr "dev" "main"``, the same function ``auto-pr`` uses. There is no
other way in the script to open it, and no raw API call.

A pull request that could not be opened is said to be so. The release commit
is already on ``dev`` by then, so the script prints how to open the pull
request by hand and goes on to the handoff; what it must not do is print a
link or a "created" line for a pull request that does not exist.

The script changes directory to the checkout it lives in, so it is not run
here. These tests read its text; the forge check it makes before step 2 is
run, as a block, in ``test_forge_one_backend.py``.
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
PREPARE_RELEASE = REPO_ROOT / "scripts" / "prepare-release"


def _step7() -> str:
    """The text from the pull request's title to the handoff banner."""
    text = PREPARE_RELEASE.read_text(encoding="utf-8")
    start = text.index('PR_TITLE="Release v$VERSION"')
    return text[start:text.index("HANDOFF TO HUMAN", start)]


def test_the_pull_request_is_opened_through_the_forge_library() -> None:
    text = PREPARE_RELEASE.read_text(encoding="utf-8")
    assert text.count('source "$SCRIPT_DIR/lib/forgejo-api.sh"') == 1
    step = _step7()
    load, detect, create = (step.index(s) for s in ("load_env", "detect_api_base", "create_pr "))
    assert load < detect < create
    assert re.search(r'create_pr\s+"dev"\s+"main"', step)


def test_there_is_one_way_to_open_it() -> None:
    step = _step7()
    assert step.count("create_pr ") == 1
    assert "git push" not in step
    assert "curl" not in step
    assert "refs/for/" not in PREPARE_RELEASE.read_text(encoding="utf-8")


def test_a_pull_request_that_was_not_opened_is_not_reported_as_opened() -> None:
    step = _step7()
    failed = step[step.index("else", step.index("create_pr ")):]
    failed = failed[:failed.index("\nfi\n")]
    assert "Could not auto-create" in failed
    assert 'PR_URL="(create manually' in failed
    assert "PR created" not in failed
    # The call is the condition of an `if`: its failure is read, not passed
    # over by `|| true`, and not left to end the script under `set -e` after
    # the release commit has already been merged.
    assert re.search(r'if create_pr "dev" "main"', step)
    assert "|| true" not in step


def test_the_title_and_the_description_are_one_line_each() -> None:
    """They are built from a version string and fixed words; a newline in
    either would be the first sign that authored prose had been let in."""
    step = _step7()
    for var in ("PR_TITLE", "PR_DESCRIPTION"):
        values = re.findall(rf'^\s*{var}=("(?:[^"\\]|\\.)*")', step, flags=re.MULTILINE | re.DOTALL)
        assert values, var
        assert not [v for v in values if "\n" in v], var
