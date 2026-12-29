#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# git-net.sh: a git command that talks to a remote, bounded.
#
# Sourced by scripts/auto-pr and scripts/merge-pr (through lib/forgejo-api.sh).
# A file of its own so that a test which runs one function of those scripts in
# isolation can load this and nothing else.
# A governance file, like the scripts that depend on it (AGENTS.md, CODEOWNERS).
#
# WHY IT EXISTS. The pull-request scripts fetch from the remote to LOOK before
# they act: is this queued change merged, has the base moved, what is the merged
# tip. Made with plain `git fetch`, each such look waits as long as the network
# makes it wait, and with the internet cut and packets dropped that is minutes,
# once per call.
#
# ------------------------------------------------------------------
# git_net GIT-ARGS...
#   A git command that talks to a remote, made to LOOK before acting (a fetch
#   of the base: is this merged, has the base moved, what is the merged tip),
#   where "the remote did not answer" is an answer the caller handles. Returns
#   git's status, and sets GIT_NET_WHY to why it did not succeed ("" when it
#   did). Two things a plain `git fetch` does not do:
#
#   * It ends. The command gets HG_GIT_NET_TIMEOUT seconds (30 unless set to
#     a whole number above 0), and at the bound everything git started ends
#     with it: status 124, "no answer in N s". With the network cut and
#     packets dropped, a plain fetch waits minutes for a connection, once per
#     call.
#   * It is not tried at all when the run was told it has no network
#     (HG_CI_NETWORK=none, as a pipeline step is told): status 125.
#
#   git cannot ask for a credential here: it has no terminal while bounded,
#   so a question it would ask is a failure at once and not a wait. Not for a
#   command that writes the work tree (pull, checkout): the bound ends git
#   where it stands. Not for the push or the read that a run exists to make.
# ------------------------------------------------------------------
git_net_limit() {
	local limit="${HG_GIT_NET_TIMEOUT:-30}"
	if ! [[ "$limit" =~ ^[0-9]+$ ]] || [[ "$limit" -eq 0 ]]; then
		limit=30
	fi
	echo "$limit"
}

git_net() {
	GIT_NET_WHY=""
	if [[ "${HG_CI_NETWORK:-}" == "none" ]]; then
		GIT_NET_WHY="not tried: this run was told it has no network (HG_CI_NETWORK=none)"
		return 125
	fi
	local limit rc=0
	limit="$(git_net_limit)"
	if command -v timeout >/dev/null 2>&1; then
		# Without --foreground: timeout then signals git's whole process
		# group, so the transport git started (ssh, the https helper) ends
		# too and does not outlive the script holding its output open.
		GIT_TERMINAL_PROMPT=0 timeout --kill-after=5 "$limit" git "$@" || rc=$?
	else
		GIT_TERMINAL_PROMPT=0 git "$@" || rc=$?
	fi
	case "$rc" in
	0) ;;
	124 | 137)
		GIT_NET_WHY="no answer in $limit s"
		rc=124
		;;
	*) GIT_NET_WHY="git exited $rc" ;;
	esac
	return "$rc"
}
