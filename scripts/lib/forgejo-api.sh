#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# ------------------------------------------------------------------
# forgejo-api.sh: the forge library. It talks to GitHub's REST API and to
# nothing else (detect_forge_backend refuses any other remote). The file's
# name is older than that rule and is what every caller sources.
#
# Sourceable by auto-pr, ci-debug, contribute, list-my-prs, and merge-pr.
# Provides: environment loading, API calls with JSON safety,
# CI polling with timeout, PR search, and merge helpers.
#
# Exit code scheme (all scripts):
#   0 = success
#   1 = failure (CI failed, merge rejected, auth error)
#   2 = timeout (CI still pending after deadline)
#
# Environment variables:
#   API_TIMEOUT       Per-HTTP-call timeout in seconds (default: 15)
#   CI_TIMEOUT_SECONDS  CI polling timeout in seconds (default: 2400 = 40 min)
# ------------------------------------------------------------------

# Guard against double-sourcing
[[ -n "${_FORGEJO_API_LOADED:-}" ]] && return 0
_FORGEJO_API_LOADED=1

# The merge, the branch delete, the CI log and the Woodpecker step reads live
# in github-api.sh. It is sourced here so a caller's one ``source
# forgejo-api.sh`` line gets both. Bash resolves function names at call time,
# so the two files may call each other whatever the source order.
# shellcheck source=scripts/lib/secret-args.sh
source "${BASH_SOURCE[0]%/*}/secret-args.sh"
# shellcheck source=scripts/lib/github-api.sh
source "${BASH_SOURCE[0]%/*}/github-api.sh"
# What the branch a pull request merges into allows (trunk or not, built by CI
# or not) and whether the branch being pushed holds a merge commit.
# shellcheck source=scripts/lib/pr-target.sh
source "${BASH_SOURCE[0]%/*}/pr-target.sh"
# git_net: the bounded fetch every look at the remote goes through.
source "${BASH_SOURCE[0]%/*}/git-net.sh"

# WI-sidot: the vendor-attribution scrub. Every script that publishes text to
# the forge sources THIS file, so wiring the scrub here is what makes one
# pattern list govern every channel -- rather than the commit-msg hook governing
# one channel and five others going unscrubbed because nobody thought of them.
#
# FAIL CLOSED. If the library is missing we do not quietly continue with no
# scrub -- that is exactly the state this work exists to end. We install stubs
# that refuse, so an attempt to publish dies loudly instead of publishing
# unscrubbed text. A missing library is a broken checkout, not a licence.
_FA_BRAND_SCRUB="$(cd "${BASH_SOURCE[0]%/*}/../.." 2>/dev/null && pwd)/.githooks/brand-scrub.sh"
if [[ -r "$_FA_BRAND_SCRUB" ]]; then
	# shellcheck source=.githooks/brand-scrub.sh
	source "$_FA_BRAND_SCRUB"
	bs_init
else
	bs_scrub_title() {
		echo "❌ brand-scrub.sh not found at $_FA_BRAND_SCRUB — refusing to publish unscrubbed text" >&2
		exit 1
	}
	bs_scrub_body() { bs_scrub_title "$@"; }
	bs_report_scrub() { :; }
fi

# ------------------------------------------------------------------
# _forge_url_for_display URL
#   The URL with any ``user:password@`` removed. A remote's URL can hold a
#   token, and this text goes to the terminal and into logs.
# ------------------------------------------------------------------
_forge_url_for_display() {
	printf '%s\n' "$1" | sed -E 's#//[^/@]*@#//#'
}

# Which remote is GitHub (forge_remote), and what a GitHub URL is
# (_forge_url_is_github): one small file, which the scripts that need only the
# remote's name source by itself.
# shellcheck source=scripts/lib/forge-remote.sh
source "$(dirname "${BASH_SOURCE[0]}")/forge-remote.sh"

# ------------------------------------------------------------------
# detect_forge_backend [REMOTE_URL]
#   These scripts talk to ONE forge, GitHub. Sets FORGE_BACKEND=github and
#   returns 0 when the remote is a github.com repository. For any other
#   remote it prints why, leaves FORGE_BACKEND empty and returns 1: no
#   address is derived and no request is made to any host.
#
#   With no URL given, the remote is the one forge_remote names: origin, or
#   the remote named `github` in a checkout whose origin is another
#   repository (lib/forge-remote.sh).
#
#   There is deliberately no second forge and no default address. A remote
#   that is not GitHub's is somebody's private repository as far as these
#   scripts can tell, and guessing a forge for it would send a credential,
#   and a repository name cut from that remote's URL, to a third party.
#
#   HYPERGUMBO_FORGE_BACKEND=github is a TEST HOOK, and a narrow one: it
#   lets a remote that is a LOCAL PATH (a bare repository in a temporary
#   directory, behind a fake curl) count as GitHub. It does nothing for a
#   remote on another host, which is refused with or without it: no variable
#   can make these scripts address such a remote. Any other value is refused.
# ------------------------------------------------------------------
detect_forge_backend() {
	local remote_url="${1:-$(git remote get-url "$(forge_remote)" 2>/dev/null)}"
	FORGE_BACKEND=""
	if [[ -n "${HYPERGUMBO_FORGE_BACKEND:-}" && "$HYPERGUMBO_FORGE_BACKEND" != "github" ]]; then
		echo "❌ HYPERGUMBO_FORGE_BACKEND='$HYPERGUMBO_FORGE_BACKEND': GitHub is the only forge these scripts talk to. Unset it." >&2
		return 1
	fi
	if _forge_url_is_github "$remote_url"; then
		FORGE_BACKEND="github"
		return 0
	fi
	if [[ "${HYPERGUMBO_FORGE_BACKEND:-}" == "github" && ( "$remote_url" == /* || "$remote_url" == file:///* ) ]]; then
		FORGE_BACKEND="github"
		return 0
	fi
	echo "❌ The remote '$(_forge_url_for_display "${remote_url:-<none>}")' is not a github.com repository." >&2
	echo "   These scripts talk to GitHub and to no other forge. Stopping here: no request was made to any host." >&2
	echo "   (A checkout whose origin is another repository names GitHub with a remote named 'github'.)" >&2
	return 1
}

# ------------------------------------------------------------------
# detect_forge_backend_of_origin
#   detect_forge_backend, asked of `origin` itself and of no other remote.
#   For a script that pushes a branch to origin and opens the pull request on
#   the repository it pushed to: a remote named `github` beside an origin that
#   is another repository must not get such a script past this, or it would
#   push to one repository and open the pull request on another. A checkout
#   with no origin is refused like one whose origin is not GitHub's.
# ------------------------------------------------------------------
detect_forge_backend_of_origin() {
	local origin_url
	origin_url="$(git remote get-url origin 2>/dev/null || true)"
	detect_forge_backend "${origin_url:-<none>}"
}

# ------------------------------------------------------------------
# resolve_forge_token
#   The API and push credential: HG_GITHUB_TOKEN, and nothing else. Sets
#   FORGE_TOKEN (empty when the variable is unset; the callers say so).
# ------------------------------------------------------------------
resolve_forge_token() {
	FORGE_TOKEN="${HG_GITHUB_TOKEN:-}"
}

# ------------------------------------------------------------------
# load_env: Load .env (HG_GITHUB_TOKEN and the rest), set REPO_ROOT
# ------------------------------------------------------------------
load_env() {
	REPO_ROOT="$(git rev-parse --show-toplevel 2>/dev/null || echo ".")"
	if [[ -f "$REPO_ROOT/.env" ]]; then
		set -o allexport
		# shellcheck disable=SC1091
		source "$REPO_ROOT/.env"
		set +o allexport
	fi
}

# ------------------------------------------------------------------
# detect_api_base: Set FORGE_REMOTE, and API_BASE and REPO_SLUG from that
#   remote's URL. FORGE_REMOTE is the name forge_remote gives: origin, or the
#   remote named `github` in a checkout whose origin is another repository.
#   Returns 1, with API_BASE and REPO_SLUG left empty, when that remote is
#   not a github.com repository (detect_forge_backend says why). Under
#   `set -e` a caller that calls it as a plain command stops there.
# ------------------------------------------------------------------
detect_api_base() {
	local remote_url
	FORGE_REMOTE="$(forge_remote)"
	remote_url="$(git remote get-url "$FORGE_REMOTE" 2>/dev/null || true)"
	API_BASE=""
	REPO_SLUG=""
	detect_forge_backend "${remote_url:-<none>}" || return 1
	REPO_SLUG="$(echo "$remote_url" | sed 's/\.git$//' | awk -F'[:/]' '{print $(NF-1)"/"$NF}')"
	API_BASE="https://api.github.com/repos/$REPO_SLUG"
}

# ------------------------------------------------------------------
# pr_web_url PR_NUM
#   The pull request's web address, for a person to open. One home for it:
#   every script that prints a link calls this.
# ------------------------------------------------------------------
pr_web_url() {
	echo "https://github.com/$REPO_SLUG/pull/$1"
}

# ------------------------------------------------------------------
# api_call METHOD URL [DATA]
#   Safe HTTP wrapper. Sets $API_RESPONSE and $API_HTTP_CODE.
#   Returns: 0 = 2xx, 1 = non-2xx, 2 = curl failure, non-JSON response, or
#   a URL that is not GitHub's API (nothing is sent)
#
#   THE TOKEN GOES TO https://api.github.com/ AND TO NO OTHER ADDRESS. This
#   is the one place the token is attached to a request, so the rule is
#   checked here as well as in detect_api_base: a URL built any other way
#   (from an API_BASE left empty by a refused remote, from a variable set by
#   hand) is not requested at all.
# ------------------------------------------------------------------
api_call() {
	local method="$1" url="$2" data="${3:-}"
	local timeout="${API_TIMEOUT:-15}"

	if [[ "$url" != https://api.github.com/* ]]; then
		echo "❌ Not sent: '$(_forge_url_for_display "$url")' is not an address of GitHub's API, and the token goes nowhere else." >&2
		API_RESPONSE=""
		API_HTTP_CODE="000"
		return 2
	fi

	local tmp_file
	tmp_file="$(mktemp)"

	resolve_forge_token

	local curl_args=(
		-s
		--max-time "$timeout"
		-o "$tmp_file"
		-w "%{http_code}"
		-X "$method"
		-H "Content-Type: application/json"
	)

	# GitHub's REST API wants an explicit Accept and a pinned API version.
	curl_args+=(-H "Accept: application/vnd.github+json")
	curl_args+=(-H "X-GitHub-Api-Version: 2022-11-28")

	if [[ -n "$data" ]]; then
		curl_args+=(-d "$data")
	fi

	# The Authorization header goes to curl on standard input, never on its
	# command line (secret-args.sh).
	API_HTTP_CODE=$(curl_with_secret_headers "Authorization: token ${FORGE_TOKEN:-}" -- \
		"${curl_args[@]}" "$url" 2>/dev/null) || {
		API_RESPONSE=""
		API_HTTP_CODE="000"
		rm -f "$tmp_file"
		return 2
	}

	API_RESPONSE="$(cat "$tmp_file" 2>/dev/null || echo "")"
	rm -f "$tmp_file"

	# Validate response looks like JSON (starts with { or [)
	local trimmed
	trimmed="$(echo "$API_RESPONSE" | sed 's/^[[:space:]]*//')"
	if [[ -n "$trimmed" ]] && [[ "${trimmed:0:1}" != "{" ]] && [[ "${trimmed:0:1}" != "[" ]]; then
		# Non-JSON response (HTML error page, timeout message, etc.)
		return 2
	fi

	# Check HTTP status code
	if [[ "$API_HTTP_CODE" =~ ^2[0-9][0-9]$ ]]; then
		return 0
	else
		return 1
	fi
}

api_get() { api_call GET "$@"; }
api_post() { api_call POST "$@"; }
api_patch() { api_call PATCH "$@"; }

# ------------------------------------------------------------------
# json_field DOTPATH
#   Safe field extraction from JSON on stdin.
#   Returns empty string on failure, never crashes.
#   Supports dotted paths: "head.sha", "head.repo.full_name"
# ------------------------------------------------------------------
json_field() {
	local dotpath="$1"
	python3 -c "
import sys, json, functools
try:
    data = json.load(sys.stdin)
    val = functools.reduce(lambda d, k: d[k], '$dotpath'.split('.'), data)
    if val is None:
        print('')
    else:
        print(val)
except Exception:
    print('')
" 2>/dev/null || echo ""
}

# ------------------------------------------------------------------
# json_bool_state FIELD_PATH   (JSON object on stdin)
#   Print exactly one of: true | false | null | absent | other | unreadable
#
#   WHY THIS EXISTS (INV-rahib Surface 1). json_field cannot tell these
#   apart: it prints the empty string for a JSON null, the empty string for
#   a missing key, AND the empty string on a parse failure. Any caller that
#   branches on its output therefore reads "the forge has not computed this
#   yet" as "the forge says no" — a conflation the call site cannot detect
#   and cannot work around.
#
#   That is not hypothetical. GitHub computes a pull request's mergeability
#   ASYNCHRONOUSLY and reports `mergeable: null` until the background job
#   finishes, which is the normal state in the seconds after a push. The
#   Scenario B gate below fires exactly in that window, so reading null as
#   false made it order a close-and-repush of PRs whose CI was green.
#
#   Use json_field for strings; use this for anything you branch on as a
#   boolean, so that "unknown" stays a distinguishable answer.
# ------------------------------------------------------------------
json_bool_state() {
	local dotpath="$1"
	python3 -c "
import sys, json, functools
try:
    data = json.load(sys.stdin)
except Exception:
    print('unreadable'); raise SystemExit(0)
try:
    val = functools.reduce(lambda d, k: d[k], '$dotpath'.split('.'), data)
except Exception:
    print('absent'); raise SystemExit(0)
if val is None:
    print('null')
elif val is True:
    print('true')
elif val is False:
    print('false')
else:
    print('other')
" 2>/dev/null || echo "unreadable"
}

# ------------------------------------------------------------------
# json_text_state FIELD_PATH   (JSON object on stdin)
#   Print exactly one of: present | empty | null | absent | other | unreadable
#
#   json_bool_state's sibling, for STRING fields, and it exists for the same
#   reason: json_field answers every one of these questions with the empty
#   string, so a caller cannot tell "the field is genuinely empty" from "the
#   key is gone" from "the response was not JSON at all".
#
#   The case that forced it is a pull request's `body`. "This PR has no
#   description" is a true statement about the PR; "the fetch came back as
#   garbage" is a statement about the fetch. Rendering both as nothing turns
#   the second into a false version of the first, and the caller reports a
#   blank description with no indication it never read one.
#
#   `empty` covers whitespace-only too — a body of "\n\n" carries no more
#   information than "" and a caller branching on it wants the same answer.
#   A non-string (a number, an object) is `other`, never silently stringified.
# ------------------------------------------------------------------
json_text_state() {
	local dotpath="$1"
	python3 -c "
import sys, json, functools
try:
    data = json.load(sys.stdin)
except Exception:
    print('unreadable'); raise SystemExit(0)
try:
    val = functools.reduce(lambda d, k: d[k], '$dotpath'.split('.'), data)
except Exception:
    print('absent'); raise SystemExit(0)
if val is None:
    print('null')
elif not isinstance(val, str):
    print('other')
elif val.strip() == '':
    print('empty')
else:
    print('present')
" 2>/dev/null || echo "unreadable"
}

# ------------------------------------------------------------------
# json_array_find FIELD_PATH VALUE
#   Find element in JSON array (on stdin) by field match.
#   Prints the matching JSON object. Returns 1 if not found.
# ------------------------------------------------------------------
json_array_find() {
	local field="$1" value="$2"
	python3 -c "
import sys, json, functools
try:
    data = json.load(sys.stdin)
    for item in data:
        val = functools.reduce(lambda d, k: d[k], '$field'.split('.'), item)
        if str(val).startswith('$value'):
            print(json.dumps(item))
            sys.exit(0)
    sys.exit(1)
except Exception:
    sys.exit(1)
" 2>/dev/null
}

# ------------------------------------------------------------------
# find_open_pr TYPE VALUE
#   Find open PR by "sha" or "branch".
#   Sets FOUND_PR_NUM and FOUND_PR_SHA on success. Returns 1 if not found.
# ------------------------------------------------------------------
find_open_pr() {
	local search_type="$1" search_value="$2"
	FOUND_PR_NUM=""
	FOUND_PR_SHA=""

	# GitHub's pulls list: newest update first, 100 a page (its maximum).
	local pulls_query="state=open&sort=updated&direction=desc&per_page=100"
	if ! api_get "$API_BASE/pulls?$pulls_query"; then
		return 1
	fi

	local match
	case "$search_type" in
	sha)
		match=$(echo "$API_RESPONSE" | json_array_find "head.sha" "$search_value") || return 1
		;;
	branch)
		match=$(echo "$API_RESPONSE" | json_array_find "head.ref" "$search_value") || return 1
		;;
	*)
		echo "find_open_pr: unknown type '$search_type'" >&2
		return 1
		;;
	esac

	FOUND_PR_NUM=$(echo "$match" | json_field "number")
	FOUND_PR_SHA=$(echo "$match" | json_field "head.sha")

	if [[ -z "$FOUND_PR_NUM" || "$FOUND_PR_NUM" == "None" ]]; then
		return 1
	fi
	return 0
}

# ------------------------------------------------------------------
# create_pr HEAD BASE TITLE BODY [DRAFT]
#   Create a pull request from a branch already pushed (POST /pulls). A
#   push to GitHub does not open one, so this is how auto-pr opens every
#   pull request. DRAFT "true" asks for a draft: one that is to be read and
#   not merged.
#   Sets CREATED_PR_NUM on success. Returns 1 on failure.
#   Test seam: AUTOPR_TEST_CREATE_PR=<num> returns that number without an
#   API call; AUTOPR_TEST_CREATE_PR=fail simulates an API failure.
# ------------------------------------------------------------------
create_pr() {
	local head="$1" base="$2" title="$3" body="$4" draft="${5:-false}"
	CREATED_PR_NUM=""

	if [[ -n "${AUTOPR_TEST_CREATE_PR:-}" ]]; then
		if [[ "$AUTOPR_TEST_CREATE_PR" == "fail" ]]; then
			return 1
		fi
		CREATED_PR_NUM="$AUTOPR_TEST_CREATE_PR"
		return 0
	fi

	# WI-sidot: scrub at the shared sink as well as at each caller. Callers
	# scrub so the PUSH-OPTION copy of the same text is covered too (a `-o
	# description=` never reaches this function); this scrubs so a caller that
	# forgets still cannot publish. Idempotent, so the double pass is free.
	local _scrub_seed="$title" _body_before="$body"
	title="$(bs_scrub_title "$_scrub_seed" "$title")"
	body="$(bs_scrub_body "$body")"
	bs_report_scrub "$_body_before" "the PR body"

	local payload
	payload=$(python3 -c "import json,sys; d={'title': sys.argv[1], 'body': sys.argv[2], 'head': sys.argv[3], 'base': sys.argv[4]}; d.update({'draft': True} if sys.argv[5] == 'true' else {}); print(json.dumps(d))" \
		"$title" "$body" "$head" "$base" "$draft") || return 1

	# forge-egress: scrubbed
	if ! api_post "$API_BASE/pulls" "$payload"; then
		return 1
	fi

	CREATED_PR_NUM=$(echo "$API_RESPONSE" | json_field "number")
	if [[ -z "$CREATED_PR_NUM" || "$CREATED_PR_NUM" == "None" ]]; then
		return 1
	fi
	return 0
}

# ------------------------------------------------------------------
# find_merged_pr TYPE VALUE
#   Find a merged (state=closed AND merged=true) PR by "sha" or "branch".
#   Used by auto-pr to tell that a branch's work is already in the base:
#   the lookup is by branch name (the most reliable, while the branch still
#   exists) or by HEAD SHA.
#
#   Sets FOUND_MERGED_PR_NUM and FOUND_MERGED_PR_SHA on success. Returns 1
#   if no merged PR matches (the rejection might have a different cause).
#
#   The API has no state=merged: the closed list is filtered here by
#   `merged_at`, which is null for a pull request closed without merging.
# ------------------------------------------------------------------
find_merged_pr() {
	local search_type="$1" search_value="$2"
	FOUND_MERGED_PR_NUM=""
	FOUND_MERGED_PR_SHA=""

	local pulls_query="state=closed&sort=updated&direction=desc&per_page=100"
	if ! api_get "$API_BASE/pulls?$pulls_query"; then
		return 1
	fi

	# Filter to merged-only client-side, then search by the requested key.
	local match
	match=$(echo "$API_RESPONSE" | python3 -c "
import json
import sys

try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(1)
search_type = '$search_type'
search_value = '$search_value'
# A pull request in GitHub's list carries 'merged_at': a timestamp, or null
# when it was closed without merging.
merged_key = 'merged_at'
if search_type == 'sha':
    field_path = ('head', 'sha')
elif search_type == 'branch':
    field_path = ('head', 'ref')
else:
    print('find_merged_pr: unknown type', search_type, file=sys.stderr)
    sys.exit(1)
for item in data:
    if not item.get(merged_key):
        continue
    val = item
    for key in field_path:
        val = val.get(key) if isinstance(val, dict) else None
        if val is None:
            break
    if val and str(val).startswith(search_value):
        print(json.dumps(item))
        sys.exit(0)
sys.exit(1)
" 2>/dev/null) || return 1

	FOUND_MERGED_PR_NUM=$(echo "$match" | json_field "number")
	FOUND_MERGED_PR_SHA=$(echo "$match" | json_field "head.sha")

	if [[ -z "$FOUND_MERGED_PR_NUM" || "$FOUND_MERGED_PR_NUM" == "None" ]]; then
		return 1
	fi
	return 0
}

# ------------------------------------------------------------------
# find_open_tracker_sync_prs
#   Enumerate every currently-open PR whose head ref begins with
#   "tracker-sync/" — the deterministic shape produced by
#   ``packages/hypergumbo-tracker/src/hypergumbo_tracker/sync.py`` (the
#   sync branch is built as ``f"tracker-sync/{timestamp}"`` at sync.py
#   line 854 and the PR title as ``f"tracker: sync N file(s)"`` at
#   sync.py line 963; the helper identifies by ``head.ref`` because
#   that's stable even if title formatting drifts).
#
#   Uses API_BASE and HG_GITHUB_TOKEN from environment.  Reuses the
#   existing ``api_get`` plumbing — no new auth path, no new vendor
#   dependency.
#
#   Each result is emitted on stdout as a tab-separated row:
#       PR_NUM<TAB>BRANCH<TAB>CREATED_EPOCH<TAB>AGE_SECONDS
#   where ``CREATED_EPOCH`` is the PR's ``created_at`` parsed to Unix
#   seconds and ``AGE_SECONDS`` is computed against the caller's clock.
#   No stdout output if there are zero open tracker-sync PRs.
#
#   Return codes:
#       0 — call succeeded; zero or more rows emitted (silence is OK).
#       1 — API call failed or json parsing errored; nothing emitted.
#
#   Motivating incident: WI-dofaz / session_retrospective_04262026_1911
#   Finding 4 — sync PR #3376 was created mid-cycle but never picked up;
#   it sat open for ~3 hours until the user noticed.  This helper lets
#   ``auto-pr``'s post-success path detect orphans and surface them
#   before the local view diverges further from origin.
# ------------------------------------------------------------------
find_open_tracker_sync_prs() {
	local pulls_query="state=open&sort=updated&direction=desc&per_page=100"
	if ! api_get "$API_BASE/pulls?$pulls_query"; then
		return 1
	fi

	echo "$API_RESPONSE" | python3 -c "
import json
import sys
import time
from datetime import datetime, timezone

try:
    data = json.load(sys.stdin)
except Exception:
    sys.exit(1)

now = int(time.time())
for item in data:
    head = item.get('head') or {}
    ref = head.get('ref') or ''
    if not ref.startswith('tracker-sync/'):
        continue
    pr_num = item.get('number')
    if not pr_num:
        continue
    created_at = item.get('created_at') or ''
    created_epoch = 0
    if created_at:
        try:
            # The API gives RFC 3339 with a 'Z' suffix or '+00:00'.
            iso = created_at.replace('Z', '+00:00')
            created_epoch = int(
                datetime.fromisoformat(iso).astimezone(timezone.utc).timestamp()
            )
        except (TypeError, ValueError):
            created_epoch = 0
    age = max(0, now - created_epoch) if created_epoch else 0
    print(f'{pr_num}\t{ref}\t{created_epoch}\t{age}')
" 2>/dev/null
}

# ------------------------------------------------------------------
# poll_ci HEAD_SHA
#   CI polling with timeout and ci-complete bypass (Scenario A/B).
#   Uses API_BASE and HG_GITHUB_TOKEN from environment.
#   Returns: 0 = success, 1 = failure, 2 = timeout, 3 = never dispatched
#
#   The "3" above was missing from this comment for as long as exit 3 existed,
#   and four call sites omitted it from their handling — see WI-ditav and
#   ci_verdict_permits_merge below. Any new verdict added here MUST be added to
#   this list, but callers are no longer allowed to depend on that: they route
#   through ci_verdict_permits_merge, which permits ONLY zero.
# ------------------------------------------------------------------
# poll_ci HEAD_SHA: the verdict of _poll_ci_verdict, and on a pass (exit 0) the
# commit it passed on, in CI_PASSED_SHA. The merge request carries that commit
# (_github_do_merge), so the forge refuses a head that is no longer the one
# that was polled: a push that lands during the poll, or a pull request whose
# head the API reported stale, is never merged on another commit's green.
# Recorded here, in the function auto-pr and merge-pr poll through, so neither
# has to remember it. (The tracker's auto-sync polls and merges with code of
# its own, hypergumbo_tracker/sync.py, and is not pinned by this.)
# It holds a value only for a poll that passed IN THIS PROCESS: it is emptied
# when the lib is sourced, so a value in the caller's environment is nothing,
# and a poll that does not pass empties it again.
CI_PASSED_SHA=""
poll_ci() {
	local _verdict=0
	_poll_ci_verdict "$@" || _verdict=$?
	CI_PASSED_SHA=""
	if [[ $_verdict -eq 0 ]]; then
		CI_PASSED_SHA="${1:-}"
	fi
	return "$_verdict"
}

_poll_ci_verdict() {
	local head_sha="$1"

	# WI-dotod test seam: when AUTOPR_TEST_POLL_EXITS is set, return exit
	# codes from a colon-separated sequence (e.g. "2:0" yields 2 on the
	# first call and 0 on the second). The position is tracked in
	# ${AUTOPR_TEST_POLL_EXITS}.pos. Mirrors AUTO_PR_SIMULATE_OUTAGE
	# pattern — exists only to let the Exit 2 retry loop be tested
	# without a live forge.
	if [[ -n "${AUTOPR_TEST_POLL_EXITS:-}" ]]; then
		local _pos_file="${AUTOPR_TEST_POLL_EXITS_POS:-/tmp/autopr_test_poll_pos}"
		local _pos
		_pos=$(cat "$_pos_file" 2>/dev/null || echo 0)
		local -a _exits
		IFS=':' read -ra _exits <<< "$AUTOPR_TEST_POLL_EXITS"
		local _code
		if [[ $_pos -ge ${#_exits[@]} ]]; then
			_code=0
		else
			_code="${_exits[$_pos]}"
		fi
		echo $((_pos + 1)) > "$_pos_file"
		echo "[test-seam] poll_ci call #$((_pos + 1)) returning $_code"
		return "$_code"
	fi

	local timeout="${CI_TIMEOUT_SECONDS:-2400}"
	local stale_pending_threshold="${CI_STALE_PENDING_SECONDS:-300}"  # 5 min default
	local start_time elapsed
	start_time=$(date +%s)

	# Track how long ci-complete has been the sole holdout (Scenario A)
	local ci_complete_sole_holdout_since=0
	local poll_count=0
	local prev_summary=""

	# WI-ninar. Track whether the pipeline was ever DISPATCHED — which is a
	# different question from "has any job finished", and the confusion between
	# the two made this check structurally unsatisfiable on Woodpecker.
	#
	# The original predicate asked whether any status context had gone
	# NON-pending. That was correct for Forgejo Actions, which posted one
	# context PER JOB: as individual jobs finished, non-pending contexts
	# appeared while the rest still ran. Woodpecker posts exactly ONE AGGREGATE
	# context (ci/woodpecker/pr/woodpecker) and it stays `pending` for the
	# entire pipeline, flipping only when the whole run ends — so "has anything
	# gone non-pending" was FALSE for the full duration of every run, and any
	# pipeline outliving stale_pending_threshold (300s default, against a ~360s
	# suite) was declared a hung runner. It was not detecting anything.
	#
	# The right question is whether a context EXISTS AT ALL. Woodpecker posts it
	# when it creates the run, so its presence is proof of dispatch and its
	# absence is the dispatch failure this check was written to catch.
	local run_dispatched=false

	# INV-rahib (confirmation re-poll): a single failure snapshot during
	# concurrent CI activity can be transiently inconsistent — e.g. a cancelled
	# concurrent run's error status shadowing the live run's still-pending
	# status for the same context. Require the failure-with-no-pending signal
	# to be STABLE across FAILURE_CONFIRM_POLLS consecutive polls before
	# declaring CI failed, so a stale/transient failure can never preempt a
	# still-live run. Reset to 0 whenever a poll shows pending/in-progress.
	local failure_confirm_count=0
	local failure_confirm_polls="${FAILURE_CONFIRM_POLLS:-2}"

	# Testability: with CI_POLL_NO_SLEEP set, skip the inter-poll sleeps so the
	# convergence loop can be exercised against a scripted api_get sequence in
	# milliseconds (the INV-rahib behavioral harness). Unset in production.
	_poll_sleep() { [[ -n "${CI_POLL_NO_SLEEP:-}" ]] || sleep "$1"; }

	while true; do
		elapsed=$(( $(date +%s) - start_time ))
		poll_count=$((poll_count + 1))
		if [[ $elapsed -ge $timeout ]]; then
			echo ""
			echo "⏰ CI polling timed out after ${timeout}s (exit code 2)"
			echo ""
			echo "Scenario B: CI is stuck or slow. Recovery steps:"
			echo "  1. Do NOT accumulate more changes to hypergumbo code"
			echo "  2. Run: ./scripts/ci-debug status"
			echo "  3. When CI recovers: ./scripts/merge-pr <PR_NUM> --wait-for-ci"
			return 2
		fi

		if ! api_get "$API_BASE/commits/$head_sha/status"; then
			printf "?"
			_poll_sleep 10
			continue
		fi

		local state
		state=$(echo "$API_RESPONSE" | json_field "state")

		# Dispatch detection (WI-ninar). Once a context exists for this SHA the
		# run was accepted and we stop asking; if NOTHING has been posted by the
		# time the threshold elapses, the run was never created.
		#
		# 'unknown' (a parse failure) deliberately matches neither arm: we keep
		# polling rather than declare a hung runner on a malformed payload. The
		# overall CI_TIMEOUT_SECONDS still bounds the wait, so an unparseable
		# backend surfaces as an honest timeout (2) instead of a fabricated
		# dispatch failure (3).
		if [[ "$run_dispatched" == "false" ]]; then
			local _has_context
			_has_context=$(echo "$API_RESPONSE" | python3 -c "
import sys, json
try:
    data = json.load(sys.stdin)
    print('yes' if data.get('statuses') else 'no')
except Exception:
    print('unknown')
" 2>/dev/null || echo "unknown")
			if [[ "$_has_context" == "yes" ]]; then
				run_dispatched=true
			elif [[ "$_has_context" == "no" && $elapsed -ge $stale_pending_threshold ]]; then
				echo ""
				echo "⚠️  No CI status context exists for $head_sha after ${stale_pending_threshold}s"
				echo "    — the pipeline was never dispatched (exit code 3)."
				return 3
			fi
		fi

		if [[ "$state" == "success" ]]; then
			echo ""
			echo "✅ CI Passed!"
			return 0
		elif [[ "$state" == "failure" || "$state" == "error" ]]; then
			# Aggregate status is failure, but ci-complete (the gate job)
			# may have succeeded — e.g., pytest failed but pytest-retry passed.
			local ci_complete_state
			ci_complete_state=$(echo "$API_RESPONSE" | python3 -c "
import sys, json
try:
    data = json.load(sys.stdin)
    for s in data.get('statuses', []):
        if 'ci-complete' in s.get('context', ''):
            print(s.get('state') or s.get('status') or '')
            break
    else:
        print('not_found')
except Exception:
    print('error')
" 2>/dev/null || echo "error")

			if [[ "$ci_complete_state" == "success" ]]; then
				echo ""
				echo "✅ CI Passed! (ci-complete succeeded; primary job failures were recovered by retries)"
				return 0
			fi

			# Check if there are still pending jobs (e.g., pytest-retry).
			# If so, keep polling — the retry may succeed and ci-complete
			# will flip to success.
			local has_pending
			has_pending=$(echo "$API_RESPONSE" | python3 -c "
import sys, json
try:
    data = json.load(sys.stdin)
    pending = [s.get('context', '') for s in data.get('statuses', [])
               if (s.get('state') or s.get('status')) == 'pending']
    print('yes' if pending else 'no')
except Exception:
    print('no')
" 2>/dev/null || echo "no")

			if [[ "$has_pending" == "yes" ]]; then
				# Jobs still running — keep polling. A pending sibling means we
				# are NOT in a stable failure: reset the confirmation counter.
				failure_confirm_count=0
				printf "."
				_poll_sleep 16
				continue
			fi

			# INV-rahib: require the failure-with-no-pending signal to be stable
			# across consecutive polls before declaring failure. A single
			# snapshot can be a stale concurrent/cancelled run shadowing the
			# live run; re-poll until confirmed (or a pending sibling / success
			# resets the counter).
			failure_confirm_count=$((failure_confirm_count + 1))
			if [[ $failure_confirm_count -lt $failure_confirm_polls ]]; then
				printf "f"
				_poll_sleep 16
				continue
			fi

			local failed_contexts
			failed_contexts=$(echo "$API_RESPONSE" | python3 -c "
import sys, json
try:
    data = json.load(sys.stdin)
    failed = [s.get('context', 'unknown') for s in data.get('statuses', [])
              if (s.get('state') or s.get('status')) in ('failure', 'error')]
    print(', '.join(failed) if failed else 'unknown')
except Exception:
    print('unknown')
" 2>/dev/null || echo "unknown")
			echo ""
			echo "❌ CI Failed. Contexts: $failed_contexts"
			echo ""
			# Extract first failed job's short name (e.g., "pytest" from "CI / pytest (pull_request)")
			local first_failed_job
			first_failed_job=$(echo "$failed_contexts" | sed 's/,.*//' | sed 's/.*\/ *//' | sed 's/ *(.*//')
			echo "📋 Fetching failed job log..."
			local log_output
			if log_output=$(fetch_job_log "$head_sha" "$first_failed_job" 2>/dev/null); then
				echo "--- Last 30 lines ---"
				echo "$log_output" | tail -30
				echo "--- End of log snippet ---"
			else
				echo "   (could not retrieve log automatically)"
			fi
			echo "💡 Full log: ./scripts/ci-debug logs ${first_failed_job:-}"
			return 1
		fi

		# Reached here ⇒ state is pending/in-progress (the failure branch above
		# always continues or returns), so we are NOT in a stable failure:
		# reset the confirmation counter (INV-rahib).
		failure_confirm_count=0

		# Scenario A check: is ci-complete the sole holdout?
		local scenario_a_result
		scenario_a_result=$(echo "$API_RESPONSE" | python3 -c "
import sys, json
try:
    data = json.load(sys.stdin)
    statuses = data.get('statuses', [])
    if not statuses:
        print('no_statuses')
        sys.exit(0)
    pending = []
    terminal = []
    for s in statuses:
        st = s.get('state') or s.get('status') or 'unknown'
        ctx = s.get('context', 'unknown')
        if st in ('success', 'failure', 'error'):
            terminal.append((ctx, st))
        else:
            pending.append(ctx)
    # All terminal are success, and only ci-complete is pending
    all_terminal_success = all(st == 'success' for _, st in terminal)
    ci_only_pending = len(pending) == 1 and any('ci-complete' in p.lower() for p in pending)
    if all_terminal_success and ci_only_pending and len(terminal) > 0:
        print('ci_complete_sole')
    else:
        print('mixed')
except Exception:
    print('error')
" 2>/dev/null || echo "error")

		if [[ "$scenario_a_result" == "ci_complete_sole" ]]; then
			if [[ $ci_complete_sole_holdout_since -eq 0 ]]; then
				ci_complete_sole_holdout_since=$(date +%s)
				echo ""
				echo "⏳ All jobs passed; waiting for ci-complete gate to catch up..."
			fi
			local holdout_elapsed=$(( $(date +%s) - ci_complete_sole_holdout_since ))
			if [[ $holdout_elapsed -ge 300 ]]; then
				echo ""
				echo "✅ CI Passed! (all jobs succeeded; ci-complete gate still propagating, but we don't care, because that's just weird runner behavior that happens occasionally; we can merge)"
				return 0
			fi
		else
			# Reset if the situation changes
			ci_complete_sole_holdout_since=0
		fi

		# Telemetry: only print when job statuses change (reuses API_RESPONSE,
		# no extra API call)
		local cur_summary
		cur_summary=$(ci_job_summary)
		if [[ "$cur_summary" != "$prev_summary" ]]; then
			echo ""
			echo "  [${elapsed}s] $cur_summary"
			prev_summary="$cur_summary"
		else
			printf "."
		fi

		_poll_sleep 10
	done
}

# ------------------------------------------------------------------
# ci_verdict_permits_merge RC
#   The ONE place that decides whether a poll_ci verdict allows a merge.
#   Returns 0 only when RC is 0. Every other value — allocated or not —
#   is a refusal, and RC is preserved as this function's exit status so
#   callers can keep propagating it. Sets CI_VERDICT_STATE to the
#   auto-pr state name for the verdict.
#
#   WHY THIS EXISTS (WI-ditav). Four call sites each hand-rolled the same
#   decision by enumerating the codes that BLOCK:
#       if [[ $rc -eq 1 ]] ... elif [[ $rc -eq 2 ]] ... ; then merge
#   Exit 3 was added later, by a different fix, for the hung-runner path.
#   Every one of those guards was correct the day it was written and became
#   a PERMIT the moment the producer learned a new verdict — merge-pr and
#   auto-pr's post-rebase path fell through to the merge on exit 3 as
#   shipped, and PR #160 merged with CI still pending. Branch protection did
#   not stop it either (the repo's "do not allow bypassing" was unticked, so
#   the rules did not apply to the merging account).
#
#   The fix is not "also handle 3" — that reproduces the same shape one code
#   later. A guard must enumerate the PERMITTING case and deny by default
#   (L54). Two sites already did this correctly and needed no change, which is
#   the argument for making it the only available spelling.
#
#   Per-site RECOVERY TEXT deliberately stays at the call sites: the flush
#   path, the main path and the post-rebase path legitimately advise different
#   next steps. This owns the field that must be uniform (may we merge?) and
#   leaves the ones that legitimately differ to the callers (ADR-0027 / L27).
# ------------------------------------------------------------------
ci_verdict_permits_merge() {
	local rc="${1-}"

	if ! [[ "$rc" =~ ^[0-9]+$ ]]; then
		CI_VERDICT_STATE="ci_unknown"
		echo ""
		echo "⚠️  CI verdict is not a number ('$rc') — refusing to merge."
		return 1
	fi

	if [[ "$rc" -eq 0 ]]; then
		CI_VERDICT_STATE=""
		return 0
	fi

	case "$rc" in
		1) CI_VERDICT_STATE="ci_failed" ;;
		2) CI_VERDICT_STATE="ci_timeout" ;;
		3) CI_VERDICT_STATE="ci_hung" ;;
		*)
			CI_VERDICT_STATE="ci_unknown"
			echo ""
			echo "⚠️  poll_ci returned an unrecognised verdict ($rc) — refusing to merge."
			echo "    A guard that enumerates the codes it knows about fails OPEN the"
			echo "    moment a new one is added; that is exactly how exit 3 became a"
			echo "    permit and merged PR #160 with CI pending. If this code is real,"
			echo "    add it to poll_ci's header comment and to this case block."
			;;
	esac
	return "$rc"
}

# ------------------------------------------------------------------
# ci_job_summary
#   Format one-line job status summary from API_RESPONSE (commit status).
#   Call after api_get ".../commits/$sha/status".
# ------------------------------------------------------------------
ci_job_summary() {
	echo "$API_RESPONSE" | python3 -c "
import sys, json
try:
    data = json.load(sys.stdin)
    statuses = data.get('statuses', [])
    done = 0
    pending = []
    failed = []
    for s in statuses:
        ctx = s.get('context', '?')
        name = ctx.split(' / ')[-1].split(' (')[0] if ' / ' in ctx else ctx
        st = s.get('state') or s.get('status') or '?'
        if st == 'success':
            done += 1
        elif st in ('failure', 'error'):
            failed.append(name)
        else:
            pending.append(name)
    total = len(statuses)
    pending.sort()
    failed.sort()
    parts = []
    if done:
        parts.append(f'{done}/{total} passed')
    if pending:
        parts.append(f'waiting: {\" \".join(pending)}')
    if failed:
        parts.append(f'failed: {\" \".join(failed)}')
    print(', '.join(parts) if parts else '(no jobs yet)')
except Exception:
    print('(unavailable)')
" 2>/dev/null || echo "(unavailable)"
}

# ------------------------------------------------------------------
# fetch_job_log HEAD_SHA [JOB_NAME]
#   The log of one CI job (default: the first failed one) for a commit, on
#   stdout. The work is in github-api.sh.
# ------------------------------------------------------------------
fetch_job_log() {
	_github_fetch_job_log "$@"
}

# ------------------------------------------------------------------
# do_merge PR_NUM TITLE DESC ORIG_SHA [--squash]
#   Merge helper: tries fast-forward, falls back to rebase on divergence,
#   or squash if --squash is explicitly requested.
#   When merge fails with "head behind base branch" (e.g., tracker
#   auto-sync advanced dev during CI), rebases locally + force-pushes
#   + retries the merge automatically.
#   Uses API_BASE and HG_GITHUB_TOKEN from environment.
#   Returns: 0 = success, 1 = failure
# ------------------------------------------------------------------
# ------------------------------------------------------------------
# _manifest_selected_tests FILE
#   Emit the SELECTED_TESTS section of a manifest, one path per line.
#   The manifest is SECTIONED: CI reads everything after the
#   "# === SELECTED_TESTS ===" marker as the test list, and the region
#   between "# === CHANGED_SOURCE_FILES ===" and that marker as the
#   changed-source list. A path-prefix match is NOT a valid reader here —
#   entries are "tests/..." for root-level tests and
#   "packages/<pkg>/tests/..." for package tests, and which of the two a
#   given manifest holds depends entirely on what was selected.
#
#   AN EMPTY SELECTION IS A SUCCESS, NOT AN ERROR (INV-zamoh). Both branches
#   end in `grep`, and a `grep` that matches nothing exits 1. On a manifest
#   that selects no tests -- what smart-test correctly writes for ANY
#   docs-only or config-only diff -- the marker line is the only thing `sed`
#   emits, `grep -v '^#'` drops it and exits 1, and the trailing `grep -v '^$'`
#   gets no input and exits 1 too. Callers run under `set -euo pipefail`
#   (scripts/auto-pr:3), so that status killed the shell BEFORE the `return 0`
#   below could mask it: auto-pr died mid-push with no PR, no PR_PENDING gate
#   and no branch on the remote. The `|| true` on each branch makes "this
#   manifest selects nothing" the empty-output success it always meant to be.
#   It is deliberately on BOTH arms: the else arm is reached by any manifest
#   written before the sections existed, and half a fix is how a defect
#   survives its own patch.
# ------------------------------------------------------------------
_manifest_selected_tests() {
	local f="$1"
	[[ -f "$f" ]] || return 0
	if grep -q '^# === SELECTED_TESTS ===' "$f" 2>/dev/null; then
		sed -n '/^# === SELECTED_TESTS ===/,$p' "$f" \
			| grep -v '^#' | grep -v '^$' || true
	else
		grep -v '^#' "$f" 2>/dev/null | grep -v '^$' || true
	fi
	return 0
}

# ------------------------------------------------------------------
# _manifest_test_count FILE
#   How many tests a manifest selects. Exists as its own function because
#   the caller's first cut counted with `grep -c '^packages/'` — the same
#   path-prefix mistake _manifest_selected_tests was written to remove,
#   left behind in the REPORTING path after the merge path was fixed. The
#   count came out 0 for any manifest of root-level `tests/...` entries,
#   which is the common shape, so the "kept N entries" line that makes a
#   silent narrowing VISIBLE never printed. A diagnostic that cannot fire
#   is worse than none: it reads as "nothing was preserved" either way.
# ------------------------------------------------------------------
_manifest_test_count() {
	_manifest_selected_tests "$1" | grep -c '' || true
}

# ------------------------------------------------------------------
# _manifest_union — the union of two test manifests
#
# Arguments: committed_file regen_file out_file
#
# WHY THIS EXISTS. auto-pr regenerates .ci/affected-tests.txt during the
# push so a STALE manifest — one missing a test the new diff affects —
# cannot reach CI. It did that by overwriting the committed manifest with
# the slicer's output, and an overwrite destroys authored intent.
#
# The slicer has no data-file -> test edge (INV-bigaz): a change to
# io_primitives/*.yaml, or any other pure-data input, slices to roughly ONE
# test file. An author who deliberately widens the manifest to the tests
# that actually exercise the changed data had it silently narrowed back
# during the push — the commit looked right locally and CI ran one file.
# Measured across three merged catalogue PRs: every one shipped a 1-file
# manifest while its notes recorded a working 19-file extension.
#
# THIS IS WI-buhov'S BUG ONE DIRECTORY OVER, and it takes WI-buhov's
# remedy: the regen MAY ADD, and MUST NEVER DROP. Union keeps the regen's
# real job intact while making the destructive half impossible.
#
# STRUCTURE IS PRESERVED, NOT REBUILT. Everything up to and including the
# SELECTED_TESTS marker is copied VERBATIM from the regenerated file: it
# carries the "# Mode:" line the pre-commit hook gates on and the
# CHANGED_SOURCE_FILES section CI parses separately. Only the test list
# below the marker is merged.
#
# Pure: no git, no network, cwd-relative existence checks only — so it is
# testable directly, exactly like its sibling below.
# ------------------------------------------------------------------
_manifest_union() {
	local committed_file="$1"
	local regen_file="$2"
	local out_file="$3"
	local tmp_body tmp_kept
	tmp_body="$(mktemp)" || return 1
	tmp_kept="$(mktemp)" || { rm -f "$tmp_body"; return 1; }

	if grep -q '^# === SELECTED_TESTS ===' "$regen_file" 2>/dev/null; then
		sed -n '1,/^# === SELECTED_TESTS ===/p' "$regen_file" > "$out_file"
	else
		grep '^#' "$regen_file" 2>/dev/null > "$out_file" || : > "$out_file"
	fi

	{
		_manifest_selected_tests "$committed_file"
		_manifest_selected_tests "$regen_file"
	} | sed '/^$/d' | sort -u > "$tmp_body"

	# Existence filter: a deleted test must not come back from the
	# committed side of the union. (It also drops any non-path junk a
	# marker-less manifest may carry.)
	while IFS= read -r _mu_path; do
		[[ -n "$_mu_path" && -f "$_mu_path" ]] && printf '%s\n' "$_mu_path"
	done < "$tmp_body" > "$tmp_kept"

	# FAIL-SAFE. The existence check is cwd-relative, matching this
	# caller's long-standing assumption that auto-pr runs from the repo
	# root (the surrounding `grep .ci/affected-tests.txt` and
	# `git add .ci/affected-tests.txt` already assume it). Should that
	# assumption ever break, EVERY path would fail -f and the manifest
	# would empty — turning a guard against silent loss into silent loss,
	# and CI would run nothing while reporting success. A filter that
	# removed absolutely everything is not a believable answer, so fall
	# back to the unfiltered union and let CI complain about a missing
	# path instead of passing vacuously.
	if [[ -s "$tmp_body" && ! -s "$tmp_kept" ]]; then
		cat "$tmp_body" >> "$out_file"
	else
		cat "$tmp_kept" >> "$out_file"
	fi
	rm -f "$tmp_body" "$tmp_kept"

	# THE HEADER MUST NOT CONTRADICT THE BODY (INV-zamoh, second defect).
	# Copying the header verbatim is what preserves "# Mode:" and the
	# CHANGED_SOURCE_FILES section -- but it also copies the regen's own
	# "# Selected tests:" count, which describes a body this function just
	# replaced. After a docs-only union the file reads "Selected tests: 0"
	# over three real paths. Nothing consumes the count today (the
	# per-PR pipeline recomputes it from the body it is about to run), so this is a manifest
	# that LIES rather than one that breaks -- but "CI runs nothing while
	# reporting success" is the precise failure the fail-safe above exists to
	# prevent, and a header already reading 0 is that failure pre-staged for
	# whichever consumer trusts it first. Restate it from what was written.
	#
	# Only ever a CORRECTION: a header with no count line does not gain one,
	# because the header is the generator's and this is not a licence to
	# author lines it did not write.
	if grep -q '^# Selected tests:' "$out_file"; then
		local union_count
		union_count="$(_manifest_test_count "$out_file")"
		sed -i "s/^# Selected tests:.*/# Selected tests: ${union_count}/" \
			"$out_file"
	fi
	return 0
}

# ------------------------------------------------------------------
# do_merge PR_NUM TITLE DESC ORIG_SHA [--squash]
#   Merge a pull request whose CI has passed. The work is in github-api.sh
#   (rebase merge first, a merge commit if GitHub refuses it). Callers use
#   do_merge_guarded, which wraps this with the tracker-closure checks.
# ------------------------------------------------------------------
do_merge() {
	_github_do_merge "$@"
}

# ------------------------------------------------------------------
# WI-bunag — commit-message / PR-body tracker-closure guard (HYBRID)
# ------------------------------------------------------------------
# This tracker is CLI-driven; a bare "Closes WI-…" line in a commit message or
# PR body is INERT (neither auto-pr nor merge-pr parses it), so closure
# expressed only that way leaves the item stale (the WI-kafar/WI-himoj/WI-dafun
# stale-after-merge class). do_merge_guarded() wraps do_merge with the
# human-approved (2026-06-17) hybrid guard:
#
#   PRE-merge  — a bare Closes|Fixes|Resolves (WI|INV|META)-<id> referencing a
#                still-OPEN item ABORTS the merge (hard-warn). The agent must
#                close it explicitly (preserving the closure-evidence
#                discipline, WI-dafun) or use the evidence opt-in below.
#   POST-merge — a "Closes-with-evidence: <id> (<evidence>)" line AUTO-CLOSES
#                the item (status done; --note carries the evidence + PR ref).
#                Runs ONLY after do_merge succeeds — post-merge, post-rebase,
#                bash-sequential — so it never races the merge/rebase or the
#                rebase-restore .ops backup.
#
# Shared here so BOTH auto-pr and merge-pr get it by calling do_merge_guarded.

_RESOLVED_STATUSES="done satisfied wont_do"

# Resolve scripts/tracker relative to this lib; AUTOPR_TRACKER_CLI overrides
# (used by the seam tests to inject a stub tracker).
_tracker_cli() {
	if [[ -n "${AUTOPR_TRACKER_CLI:-}" ]]; then
		echo "$AUTOPR_TRACKER_CLI"
	else
		echo "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/tracker"
	fi
}

# Extract closure references from $1. $2=mode:
#   bare      → print each Closes|Fixes|Resolves <id> (NOT the evidence form)
#   evidence  → print "<id>\t<evidence>" for each Closes-with-evidence: line
_closure_refs() {
	AUTOPR_CLOSURE_TEXT="$1" python3 - "$2" <<'PY'
import os, re, sys
text = os.environ.get("AUTOPR_CLOSURE_TEXT", "")
mode = sys.argv[1]
ID = r'(?:WI|INV|META)-[a-z0-9]+(?:-[a-z0-9]+)*'
seen = set()
if mode == "bare":
    for m in re.finditer(r'(?i)\b(?:closes|fixes|resolves)(?!-with-evidence)\b[\s:]+(' + ID + ')', text):
        cid = m.group(1)
        if cid not in seen:
            seen.add(cid); print(cid)
elif mode == "evidence":
    for m in re.finditer(r'(?i)\bcloses-with-evidence\b[\s:]+(' + ID + r')\s*(.*)', text):
        cid = m.group(1)
        if cid not in seen:
            seen.add(cid); print(cid + "\t" + m.group(2).strip())
PY
}

# Return 0 if tracker item <id> is OPEN (not done/satisfied/wont_do); 1 if
# resolved OR unknown (fail-open: an unknown id must not block the merge).
_closure_item_open() {
	local cid="$1" status
	status=$("$(_tracker_cli)" show "$cid" 2>/dev/null \
		| grep -oE 'status: [a-z_]+' | head -1 | awk '{print $2}')
	[[ -z "$status" ]] && return 1
	case " $_RESOLVED_STATUSES " in
		*" $status "*) return 1 ;;
		*) return 0 ;;
	esac
}

# PRE-merge gate. Aborts (return 1) when a bare closure reference targets an
# open item. $1=scan_text.
_closure_guard_pre_merge() {
	local scan_text="$1" cid
	local -a open_ids=()
	while IFS= read -r cid; do
		[[ -z "$cid" ]] && continue
		if _closure_item_open "$cid"; then
			open_ids+=("$cid")
		fi
	done < <(_closure_refs "$scan_text" bare)

	if [[ ${#open_ids[@]} -gt 0 ]]; then
		echo "" >&2
		echo "❌ WI-bunag closure guard: bare 'Closes …' reference(s) to STILL-OPEN tracker item(s):" >&2
		printf '     - %s\n' "${open_ids[@]}" >&2
		echo "   This tracker is CLI-driven — a bare Closes line does NOT close the item, so" >&2
		echo "   merging now would leave it stale. Before merging, EITHER:" >&2
		echo "     1. close it explicitly (with evidence):" >&2
		echo "          scripts/tracker update <ID> --status done --note \"…repro/PR…\"" >&2
		echo "     2. or use the auto-close opt-in line in the commit/PR body:" >&2
		echo "          Closes-with-evidence: <ID> (PR #N; repro: <cmd> -> <result>)" >&2
		echo "" >&2
		echo "   WHEN YOU REWRITE THE MESSAGE: describe the CHANGE. Do NOT narrate" >&2
		echo "   this rejection in it. The scan is a REGEX over the whole message" >&2
		echo "   and does not care that you are quoting the offending phrase" >&2
		echo "   disapprovingly — writing \"...said 'Fixes <ID>' and tripped the" >&2
		echo "   guard\" RE-TRIPS IT, verbatim, and costs another CI cycle. If the" >&2
		echo "   supersession needs recording, it belongs in the PR comment or the" >&2
		echo "   tracker item, not the commit body. Verify before pushing:" >&2
		echo "     git log -1 --format=%B | grep -inE '(closes|fixes|resolves)[[:space:]:]+(WI|INV|META)-'" >&2
		return 1
	fi
	return 0
}

# POST-merge auto-close for the evidence opt-in. $1=scan_text $2=pr_num $3=sha.
_closure_guard_post_merge() {
	local scan_text="$1" pr_num="$2" sha="$3" line cid evidence
	local short_sha="${3:0:12}"
	while IFS= read -r line; do
		[[ -z "$line" ]] && continue
		cid="${line%%$'\t'*}"
		evidence="${line#*$'\t'}"
		echo "🔖 WI-bunag: auto-closing $cid (Closes-with-evidence, PR #$pr_num)" >&2
		"$(_tracker_cli)" update "$cid" --status done \
			--note "Closed by PR #$pr_num ($short_sha) via Closes-with-evidence. $evidence" \
			>&2 2>&1 || echo "   ⚠️  auto-close of $cid failed — close it manually" >&2
	done < <(_closure_refs "$scan_text" evidence)
}

# Guarded merge: pre-gate → do_merge → post-merge auto-close. Drop-in for
# do_merge; both auto-pr and merge-pr call THIS (WI-bunag).
do_merge_guarded() {
	local pr_num="$1" title="$2" desc="$3" orig_sha="$4" force_squash="${5:-false}"
	local commit_msg
	commit_msg="$(git log -1 --format=%B "$orig_sha" 2>/dev/null || echo "")"
	local scan_text="$title"$'\n'"$desc"$'\n'"$commit_msg"

	if ! _closure_guard_pre_merge "$scan_text"; then
		return 1
	fi
	if ! do_merge "$pr_num" "$title" "$desc" "$orig_sha" "$force_squash"; then
		return 1
	fi
	_closure_guard_post_merge "$scan_text" "$pr_num" "$orig_sha"
	return 0
}

# ------------------------------------------------------------------
# _check_pr_merged PR_NUM  (internal helper)
# ------------------------------------------------------------------
_check_pr_merged() {
	local pr_num="$1"
	if api_get "$API_BASE/pulls/$pr_num"; then
		local merged
		merged=$(echo "$API_RESPONSE" | json_field "merged")
		[[ "$merged" == "True" || "$merged" == "true" ]]
	else
		return 1
	fi
}

# ------------------------------------------------------------------
# _pre_scenario_b_gate PR_NUM HEAD_SHA  (WI-rahib Surface 1)
#
#   Verification gate at the close-and-repush boundary in Scenario B
#   (timeout-recovery and hung-run paths). Two sub-cases caught:
#
#     (1) Merged-during-timeout: PR actually merged but the timed-out
#         poller didn't see it. _check_pr_merged catches this; gate
#         sets AUTOPR_GATE_MERGED=true and returns 0.
#
#     (2) About-to-merge with poll-endpoint flake: CI green, PR
#         mergeable, but /pulls/<n>/statuses was 502'ing intermittently.
#         Gate fetches /pulls/<n>, reads mergeability as a TRI-STATE, then
#         retries poll_ci once with a short timeout. If both pass, returns
#         0 with AUTOPR_GATE_MERGED=false (caller falls through to merge
#         instead of close-and-repush).
#
#         Mergeability is read with json_bool_state, not json_field. This
#         sub-case was INERT on the live backend for as long as it existed:
#         json_field prints '' for a JSON null exactly as it does for a
#         missing key, so GitHub's `mergeable: null` — the documented value
#         while mergeability is still being computed asynchronously, i.e.
#         the normal value in the seconds after a push, i.e. exactly when
#         this gate fires — was indistinguishable from `false`, and the gate
#         silently ordered the close it was written to prevent. An unknown
#         mergeability now re-queries once and then defers to a green CI.
#
#   Returns:
#     0 = "skip the close" (caller checks AUTOPR_GATE_MERGED to know
#         whether to exit success or fall through to a merge attempt)
#     1 = "proceed with close-and-repush as today"
# ------------------------------------------------------------------
_pre_scenario_b_gate() {
	local pr_num="$1"
	local head_sha="$2"
	AUTOPR_GATE_MERGED=false

	if _check_pr_merged "$pr_num"; then
		echo "   ✅ Verified: PR #$pr_num was already merged (poll endpoint flake hid the merge)"
		AUTOPR_GATE_MERGED=true
		return 0
	fi

	if api_get "$API_BASE/pulls/$pr_num"; then
		local mergeable
		mergeable=$(echo "$API_RESPONSE" | json_bool_state "mergeable")

		# GitHub computes mergeability asynchronously, and the first read is
		# often what SCHEDULES that computation — so a single re-query after a
		# short delay usually turns null into a real boolean. Do it once before
		# concluding anything, rather than deciding a PR's fate on a field the
		# forge has not filled in yet.
		if [[ "$mergeable" == "null" ]]; then
			echo "   ℹ️  PR #$pr_num mergeable=null (not yet computed); re-querying once..."
			[[ -n "${CI_POLL_NO_SLEEP:-}" ]] || sleep "${GATE_MERGEABLE_RECHECK_SECONDS:-3}"
			if api_get "$API_BASE/pulls/$pr_num"; then
				mergeable=$(echo "$API_RESPONSE" | json_bool_state "mergeable")
			fi
		fi

		# `true` and a STILL-unknown `null` both reach the CI retry, for
		# different reasons. true: the forge says this can merge, so a red poll
		# was likely an endpoint flake. null: we still do not know, and closing
		# and re-pushing a PR whose CI is GREEN is precisely the destructive
		# churn this gate exists to prevent — so a green CI decides, rather
		# than an unread field. `false`, `absent` and `unreadable` fall through
		# to the close: the conservative direction on a payload we can read as
		# a refusal, or cannot read at all.
		if [[ "$mergeable" == "true" || "$mergeable" == "null" ]]; then
			if [[ "$mergeable" == "true" ]]; then
				echo "   ℹ️  PR #$pr_num mergeable=true; retrying CI poll once with short timeout..."
			else
				echo "   ⚠️  PR #$pr_num mergeability still uncomputed after a re-query;"
				echo "       deferring to CI rather than closing a possibly-green PR..."
			fi
			local _saved_timeout="${CI_TIMEOUT_SECONDS:-}"
			export CI_TIMEOUT_SECONDS=120
			local _gate_poll_rc=0
			poll_ci "$head_sha" || _gate_poll_rc=$?
			if [[ -n "$_saved_timeout" ]]; then
				export CI_TIMEOUT_SECONDS="$_saved_timeout"
			else
				unset CI_TIMEOUT_SECONDS
			fi
			if [[ $_gate_poll_rc -eq 0 ]]; then
				echo "   ✅ CI green on retry; skipping close-and-repush in favor of merge attempt"
				return 0
			fi
		fi
	fi

	return 1
}

# ------------------------------------------------------------------
# _attach_git_note DESC ORIG_SHA  (internal helper for squash merges)
# ------------------------------------------------------------------
_attach_git_note() {
	local desc="$1" orig_sha="$2"
	if [[ -z "$desc" ]]; then
		return 0
	fi

	# The squashed commit is on GitHub, and so is the notes ref: both are
	# read from and pushed to the remote the API calls went to.
	local base_branch="${BASE_BRANCH:-dev}" remote="${FORGE_REMOTE:-origin}"
	git_net fetch "$remote" "$base_branch" --quiet 2>/dev/null || return 0
	local new_sha
	new_sha=$(git rev-parse --verify "$remote/$base_branch^{commit}" 2>/dev/null) || return 0

	echo "📝 Attaching git note with original commit body..."
	git notes add -f -m "Original commit body from $orig_sha:

$desc" "$new_sha" 2>/dev/null || true

	# NON-FATAL BUT NOT SILENT (INV-nihaz). This used to end in
	# `2>/dev/null || true`, which discarded both the error text and the exit
	# status -- so when the pre-push DCO gate rejected every notes push for
	# eight months (726 of them), nothing ever surfaced: the merge had already
	# landed and this step reported nothing. A failure here must not fail a
	# merge that succeeded, but it must be VISIBLE on the first occurrence
	# rather than the 726th.
	local notes_err
	notes_err=$(mktemp -t htrac-notes-push.XXXXXX)
	if git push "$remote" refs/notes/commits --quiet 2>"$notes_err"; then
		echo "   Note attached to $new_sha and pushed"
	else
		echo "⚠️  Note attached to $new_sha LOCALLY, but the push FAILED (non-fatal — the merge is unaffected):" >&2
		sed 's/^/     /' "$notes_err" >&2
		echo "     The note exists only in this working copy until the push succeeds." >&2
	fi
	rm -f "$notes_err"
}
