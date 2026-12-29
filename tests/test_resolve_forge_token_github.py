# SPDX-License-Identifier: AGPL-3.0-or-later
"""``resolve_forge_token`` reads one credential: ``HG_GITHUB_TOKEN``.

The forge library talks to GitHub alone, and its token is the one setting
named for it. Nothing else is read in its place: a ``FORGEJO_TOKEN`` left in
an old ``.env`` is not a fallback, because a fallback would send a credential
issued by one service to another. With ``HG_GITHUB_TOKEN`` unset the result is
empty, and each script says which setting is missing.
"""

# covers: scripts/lib/forgejo-api.sh

from __future__ import annotations

from _forge_github_harness import fake_repo, run_lib

_SNIPPET = (
    "resolve_forge_token\n"
    'echo "TOKEN=[$FORGE_TOKEN]"\n'
)


def _resolve(repo, env):
    r, _ = run_lib(repo, _SNIPPET, env=env)
    return r


def test_hg_github_token_is_the_credential(tmp_path):
    repo = fake_repo(tmp_path, "https://github.com/o/r.git")
    r = _resolve(repo, {"HG_GITHUB_TOKEN": "ghp_x"})
    assert "TOKEN=[ghp_x]" in r.stdout


def test_it_wins_over_any_other_token_in_the_environment(tmp_path):
    repo = fake_repo(tmp_path, "https://github.com/o/r.git")
    r = _resolve(repo, {"HG_GITHUB_TOKEN": "ghp_x", "FORGEJO_TOKEN": "other"})
    assert "TOKEN=[ghp_x]" in r.stdout


def test_unset_gives_an_empty_token_and_no_fallback(tmp_path):
    repo = fake_repo(tmp_path, "https://github.com/o/r.git")
    r = _resolve(repo, {"HG_GITHUB_TOKEN": "", "FORGEJO_TOKEN": "other"})
    assert "TOKEN=[]" in r.stdout


def test_a_token_in_the_dot_env_file_is_read(tmp_path):
    repo = fake_repo(tmp_path, "https://github.com/o/r.git")
    (repo / ".env").write_text("HG_GITHUB_TOKEN=from-file\nFORGEJO_TOKEN=other\n")
    r = _resolve(repo, {"HG_GITHUB_TOKEN": ""})
    assert "TOKEN=[from-file]" in r.stdout
