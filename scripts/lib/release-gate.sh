#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# release-gate.sh: what a release has to ask in a checkout whose origin is not
# GitHub's.
#
# Sourced, never run, by scripts/prepare-release, after lib/forgejo-api.sh: it
# calls that library's forge_remote and its bounded git_net.
#
# THE SITUATION. In such a checkout a change merges at origin first: a branch
# is pushed there, origin's worker tests it and moves `dev`, and a job on
# origin's machine publishes `dev` to GitHub some minutes later, commit ids
# unchanged. A release, though, is made on GitHub: `main` and the tags live
# there, the pull request from `dev` to `main` is opened there, and the release
# workflow runs there. So a release has two questions an ordinary change never
# asks, and both are about ONE commit id being on both sides:
#
#   * before it starts: is GitHub's `dev` the commit origin's `dev` is? If not,
#     the release would be cut from a `dev` GitHub does not have yet, and the
#     scheduled run's verdict would be about an older commit than the one
#     being released (release_require_level);
#   * after the release commit has merged at origin: has it reached GitHub? The
#     pull request to `main` is opened from GitHub's `dev`, and opened too
#     early it proposes a `main` without the version bump
#     (release_wait_published).
#
# Both ask the two remotes themselves (`git ls-remote`), never this checkout's
# copies of their branches: a copy says what was true at the last fetch.
#
# In a checkout whose origin IS GitHub's, release_gate_mode is false and the
# callers ask neither question: there is one `dev`.

# ------------------------------------------------------------------
# release_gate_mode
#   Whether this checkout merges through an origin that is not GitHub's and
#   names GitHub with the remote `github` (the rule of lib/forge-remote.sh).
# ------------------------------------------------------------------
release_gate_mode() {
	[[ "$(forge_remote)" == "github" ]]
}

# ------------------------------------------------------------------
# release_tip_at REMOTE BRANCH
#   Prints the commit REMOTE's branch is at, asked of the remote itself; an
#   empty line when it has no such branch. Returns 2, printing nothing, when
#   the remote did not answer (git_net bounds the wait).
# ------------------------------------------------------------------
release_tip_at() {
	local out
	out=$(git_net ls-remote "$1" "refs/heads/$2" 2>/dev/null) || return 2
	echo "${out%%[[:space:]]*}"
}

# ------------------------------------------------------------------
# release_require_level
#   The precondition of a release: GitHub answers, and its `dev` is the commit
#   origin's `dev` is. Returns 0 and sets RELEASE_LEVEL_AT to that commit, or
#   prints why not (both commits, and how far origin is ahead when this
#   checkout can count it) and returns 1.
# ------------------------------------------------------------------
release_require_level() {
	local hub hub_tip home ahead
	hub="$(forge_remote)"
	RELEASE_LEVEL_AT=""
	if ! home=$(release_tip_at origin dev); then
		echo "✗ origin did not answer: a release starts from origin's dev."
		return 1
	fi
	if ! hub_tip=$(release_tip_at "$hub" dev); then
		echo "✗ GitHub did not answer. A release needs GitHub: main and the tags live there."
		return 1
	fi
	if [[ -z "$home" || -z "$hub_tip" ]]; then
		echo "✗ dev is missing: origin has '${home:0:12}', GitHub has '${hub_tip:0:12}'."
		return 1
	fi
	if [[ "$home" != "$hub_tip" ]]; then
		echo "✗ GitHub's dev is not origin's dev: a release waits until the sync job has published."
		echo "    origin: ${home:0:12}"
		echo "    GitHub: ${hub_tip:0:12}"
		ahead=$(git rev-list --count "$hub_tip..$home" 2>/dev/null || true)
		if [[ -n "$ahead" ]]; then
			echo "    origin is $ahead commit(s) ahead."
		fi
		echo "  The job publishes every few minutes; the session-start line says when it cannot."
		return 1
	fi
	RELEASE_LEVEL_AT="$home"
	return 0
}

# ------------------------------------------------------------------
# release_commit_merged SUBJECT VERSION
#   Whether origin's dev, as origin has it now, holds the release commit: a
#   commit with that subject among its last 50, and core's version at its tip
#   being VERSION. Fetches origin's dev first. Used by --resume to tell "the
#   release commit merged at origin and the run stopped waiting for GitHub"
#   from "nothing has merged".
# ------------------------------------------------------------------
release_commit_merged() {
	local subject="$1" version="$2" subjects manifest stated
	git_net fetch --quiet origin dev 2>/dev/null || return 1
	# Each read is taken whole before it is searched: under `set -o pipefail`
	# a reader that stops at its first match ends the writer with SIGPIPE, and
	# the pipeline then fails on a match.
	subjects=$(git log -50 --format=%s origin/dev 2>/dev/null) || return 1
	grep -qxF "$subject" <<<"$subjects" || return 1
	manifest=$(git show origin/dev:packages/hypergumbo-core/pyproject.toml 2>/dev/null) || return 1
	stated=$(sed -n 's/^version[[:space:]]*=[^"]*"\([^"]*\)".*/\1/p' <<<"$manifest")
	[[ "${stated%%$'\n'*}" == "$version" ]]
}

# ------------------------------------------------------------------
# release_wait_published TIP
#   Wait until GitHub's `dev` is TIP, the commit origin's `dev` is after the
#   release commit merged there. Returns 0 when it is; 1 when the limit passed
#   first (the caller says how to continue). GitHub is asked every
#   RELEASE_SYNC_POLL seconds (20) for at most RELEASE_SYNC_WAIT seconds (900:
#   three runs of a job that runs every five minutes). A remote that does not
#   answer is asked again, like one that answers with an older commit.
# ------------------------------------------------------------------
release_wait_published() {
	local tip="$1" hub limit poll started at=""
	hub="$(forge_remote)"
	limit="${RELEASE_SYNC_WAIT:-900}"
	poll="${RELEASE_SYNC_POLL:-20}"
	[[ "$limit" =~ ^[0-9]+$ ]] || limit=900
	[[ "$poll" =~ ^[0-9]+(\.[0-9]+)?$ ]] || poll=20
	started=$SECONDS
	echo "⏳ Waiting for the sync job to publish ${tip:0:12} to GitHub's dev (up to $limit s, asking every $poll s)"
	while :; do
		at=$(release_tip_at "$hub" dev) || at=""
		if [[ "$at" == "$tip" ]]; then
			echo "✓ GitHub's dev is ${tip:0:12}"
			return 0
		fi
		if ((SECONDS - started >= limit)); then
			echo "✗ After $limit s GitHub's dev is '${at:0:12}', not ${tip:0:12}."
			return 1
		fi
		sleep "$poll"
	done
}
