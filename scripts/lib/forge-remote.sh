#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# forge-remote.sh: which git remote of this checkout is the GitHub repository.
#
# Sourced, never run. It defines two functions and does nothing else, so a
# script that only needs the remote's NAME (tag-release, release-check) takes
# it from here without the API library.
#
# The rule (forge_remote):
#   1. `origin`, when origin's URL is a github.com repository. Every checkout
#      cloned from GitHub is this case, and a remote named `github` beside it
#      is not read: such a checkout behaves as if this file did not exist.
#   2. `github`, when origin is some other repository and a remote of that
#      name exists. A checkout can take its branches from a repository that is
#      not GitHub's and name GitHub by this remote.
#   3. `origin` otherwise.
#
# The name is not a verdict. The caller still holds the named remote's URL to
# the one-forge rule (detect_forge_backend in forgejo-api.sh): a remote called
# `github` whose URL is not GitHub's is refused there, and so is an origin
# that is not GitHub's with nothing else named.
#
# What does NOT use this: a script that pushes a branch to `origin` and opens
# the pull request on the repository it pushed to must have origin itself be
# GitHub's, and asks about origin by name (detect_forge_backend_of_origin).

# ------------------------------------------------------------------
# _forge_url_is_github URL
#   Whether the URL's HOST is github.com (or ssh.github.com, GitHub's SSH on
#   port 443). The host is matched, not the string: a URL that merely
#   contains "github.com" in a longer host name or in its path is not
#   GitHub's.
# ------------------------------------------------------------------
_forge_url_is_github() {
	[[ "$1" =~ ^(https?://([^/@]+@)?|ssh://([^/@]+@)?|[^/@:]+@)(ssh\.)?github\.com([:/]|$) ]]
}

# ------------------------------------------------------------------
# forge_remote
#   Prints the name of the remote that stands for GitHub here: `origin` or
#   `github`, by the rule at the top of this file. Always prints a name and
#   returns 0; whether that remote exists and is GitHub's is the caller's
#   question.
# ------------------------------------------------------------------
forge_remote() {
	local origin_url
	origin_url="$(git remote get-url origin 2>/dev/null || true)"
	if ! _forge_url_is_github "$origin_url" && git remote get-url github >/dev/null 2>&1; then
		echo "github"
	else
		echo "origin"
	fi
}
