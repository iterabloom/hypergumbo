#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# autopr-gate.sh: auto-pr's way of merging when `origin` tests before it merges.
#
# Sourced by scripts/auto-pr, after lib/forgejo-api.sh. It defines functions
# and does nothing else.
#
# WHEN THIS IS THE WAY (_autopr_gate_mode). origin is a repository that is not
# GitHub's, and GitHub is a second remote named `github` (lib/forge-remote.sh).
# Such an origin has no pull requests. A pushed branch is queued there, one
# worker tests it, and on green the worker itself fast-forwards the trunk to
# the branch's tip (scripts/homelab). So auto-pr does not open a pull request,
# poll a CI server, or merge. It pushes the branch to origin and waits for the
# worker's word, which the worker leaves at refs/results/heads/<branch>: a
# commit that holds result.json (state, detail, the tip it is about) and the
# run's log. A checkout whose origin is GitHub's never comes here.
#
# WHAT EACH RESULT MEANS FOR THE RUN (_autopr_gate_run):
#   merged, already-merged    the trunk holds the tip. The run ends `merged`
#                             (exit 0) after the local cleanup. The commit ids
#                             are the ones pushed: nothing is rewritten.
#   stale, stale-after-run    the trunk moved. The branch is rebased onto it,
#                             pushed again and waited for again, a bounded
#                             number of times. A branch that holds a merge
#                             commit is never rebased.
#   red                       a step failed: `ci_failed`, exit 1.
#   awaiting-approval         green, and the change touches a path CODEOWNERS
#                             gives an owner. The owner is given the change to
#                             read (a draft pull request on GitHub when it can
#                             be reached, the diff command when it cannot),
#                             and the run goes on waiting for the approval's
#                             outcome until its time is up; then it ends
#                             `governance_pending`, exit 0, with PR_PENDING
#                             kept. Running auto-pr on the branch again takes
#                             it up where it stands.
#   fallback                  the change touches the pipeline's own files,
#                             which the worker does not run. A pull request on
#                             GitHub is opened for the server to test and the
#                             owner to merge there: `governance_pending`.
#   blocked-scheduled-red     the scheduled-run gate refuses: exit 1.
#   machine-failure, error    the change was not judged: `gate_not_judged`,
#                             exit 3. Running auto-pr again asks again.
#   no-changes, refused       exit 1, with the worker's reason.
#   none in time              `gate_timeout`, exit 2. The branch is still
#                             queued; running auto-pr again goes on waiting.
#
# A RESULT IS READ ONLY WHEN IT IS ABOUT THE TIP PUSHED. The result ref keeps
# the last word on a branch name, which can be about an older tip, or about
# this tip from before it was asked again. So the run notes the result ref's
# id before it pushes and waits for a different one, and then compares the tip
# the result names with the tip it pushed.
#
# NOTHING IS QUEUED LOCALLY. When origin cannot be reached the run fails and
# says so; the commits are on the local branch, and the run is made again.
#
# The exit codes keep the meanings auto-pr's callers know: 0 merged or left
# for the owner, 1 refused or red, 2 no verdict in time, 3 not judged.

# Where the fetched result is kept in this checkout.
AUTOPR_GATE_RESULT_REF="refs/autopr/gate-result"

# ------------------------------------------------------------------
# _autopr_gate_mode
#   Whether this checkout merges through origin's gate: origin is not
#   GitHub's and a remote named `github` exists. Whether that remote IS
#   GitHub's is asked by the caller (detect_forge_backend), which refuses
#   the run when it is not.
# ------------------------------------------------------------------
_autopr_gate_mode() {
	[[ "$(forge_remote)" == "github" ]]
}

# ------------------------------------------------------------------
# _autopr_gate_ls REF...
#   What origin has at the refs named. Sets GATE_LS to ls-remote's lines.
#   Returns 1, with GATE_LS empty, when origin did not answer.
# _autopr_gate_ls_id REF
#   The id GATE_LS holds for REF, or nothing.
# ------------------------------------------------------------------
_autopr_gate_ls() {
	GATE_LS=""
	local out=""
	out=$(git_net ls-remote origin "$@" 2>/dev/null) || return 1
	GATE_LS="$out"
	return 0
}

_autopr_gate_ls_id() {
	echo "$GATE_LS" | awk -v ref="$1" '$2 == ref { print $1 }'
}

# ------------------------------------------------------------------
# _autopr_gate_read_result BRANCH
#   Fetch the worker's result for the branch and read it. Sets GATE_STATE,
#   GATE_TIP and GATE_DETAIL; all three empty when there is no result or it
#   cannot be read. Always returns 0.
# ------------------------------------------------------------------
_autopr_gate_read_result() {
	local branch="$1" json=""
	GATE_STATE=""
	GATE_TIP=""
	GATE_DETAIL=""
	git_net fetch --quiet origin "+refs/results/heads/$branch:$AUTOPR_GATE_RESULT_REF" 2>/dev/null || return 0
	json=$(git show "$AUTOPR_GATE_RESULT_REF:result.json" 2>/dev/null) || return 0
	GATE_STATE=$(echo "$json" | json_field "state") || true
	GATE_TIP=$(echo "$json" | json_field "tip") || true
	GATE_DETAIL=$(echo "$json" | json_field "detail") || true
	return 0
}

# ------------------------------------------------------------------
# _autopr_gate_governed BASE_REF
#   Prints, one per line, the paths this branch changes that the trunk's
#   CODEOWNERS gives an owner, by the same reading the worker uses
#   (scripts/homelab/hglab/codeowners.py), and the pipeline's own files.
#   Returns 1 when that cannot be worked out here (the caller then does not
#   know, and says so). Advisory: the worker decides, on its own copy.
# ------------------------------------------------------------------
_autopr_gate_governed() {
	local base_ref="$1"
	[[ -f "$SCRIPT_DIR/homelab/hglab/codeowners.py" ]] || return 1
	git diff --name-only --no-renames "$base_ref...HEAD" 2>/dev/null |
		python3 -c '
import subprocess, sys
sys.path.insert(0, sys.argv[1])
from hglab import codeowners
changed = [line for line in sys.stdin.read().splitlines() if line]
owners = subprocess.run(["git", "show", sys.argv[2] + ":CODEOWNERS"], capture_output=True, text=True)
held = set(codeowners.governed(changed, owners.stdout if owners.returncode == 0 else None))
held.update(path for path in changed if path.startswith(".woodpecker/"))
print("\n".join(sorted(held)))
' "$SCRIPT_DIR/homelab" "$base_ref" 2>/dev/null
}

# ------------------------------------------------------------------
# _autopr_gate_preflight BRANCH BASE
#   What is refused before anything is changed or pushed. Exits on a refusal.
# ------------------------------------------------------------------
_autopr_gate_preflight() {
	local branch="$1" base="$2"

	if [[ "$base" != "dev" ]]; then
		echo "❌ origin's worker merges into dev and into no other branch: '$base' is not a target here."
		echo "   A pull request into main is opened on GitHub (prepare-release does that)."
		_autopr_state_final="failed_gate_target"
		exit 1
	fi

	local queued
	queued=$(queue_count)
	if [[ "$queued" -gt 0 ]]; then
		echo "❌ .git/PR_QUEUE holds $queued vPR(s). The queue was for pull requests on GitHub, and"
		echo "   this checkout merges through origin, which needs no queue."
		echo "   Its entries are local branches stacked on one another: check out the last one"
		echo "   ($(queue_tip)), delete .git/PR_QUEUE, and run auto-pr there. That delivers all of them."
		_autopr_state_final="failed_gate_queue_not_empty"
		exit 1
	fi

	# --gov asks for the owner's approval. Here the worker holds a change for
	# the owner exactly when it touches a governed path; one that touches none
	# would be merged on green, which is the opposite of what --gov asked for.
	local held="" known=true
	held=$(_autopr_gate_governed "origin/$base") || known=false
	if [[ "$known" == "true" && -n "$held" ]]; then
		echo "🏛️  This change touches $(echo "$held" | grep -c .) path(s) that need the owner's approval:"
		echo "$held" | sed 's/^/      /'
	fi
	if [[ "${GOVERNANCE_MODE:-false}" == "true" && "$known" == "true" && -z "$held" ]]; then
		echo "❌ --gov asks for the owner's approval, and this change touches no path that CODEOWNERS"
		echo "   gives an owner: origin's worker would merge it as soon as it is green."
		echo "   Nothing was pushed. Run auto-pr without --gov to merge it on green, or ask the owner first."
		_autopr_state_final="failed_gov_nothing_governed"
		exit 1
	fi
	return 0
}

# ------------------------------------------------------------------
# _autopr_gate_push BRANCH TIP REMOTE_TIP
#   Put TIP at origin's branch, whose present tip is REMOTE_TIP ("" when
#   origin has no such branch). A branch already there at another tip is this
#   checkout's own earlier push, and is replaced only if it is still at the
#   id just read. Returns 0 when pushed; 1 when origin refused it (its words
#   are printed); 2 when origin could not be reached.
# ------------------------------------------------------------------
_autopr_gate_push() {
	local branch="$1" tip="$2" remote_tip="$3" err rc=0
	local -a how=()
	if [[ -n "$remote_tip" ]]; then
		how=("--force-with-lease=refs/heads/$branch:$remote_tip")
		echo "   origin has $branch at ${remote_tip:0:8}, an earlier push: it is replaced"
	fi
	err=$(mktemp)
	GIT_TERMINAL_PROMPT=0 git push --quiet "${how[@]}" origin "$tip:refs/heads/$branch" 2>"$err" || rc=$?
	if [[ $rc -eq 0 ]]; then
		rm -f "$err"
		return 0
	fi
	sed 's/^/      /' "$err"
	if grep -qE '\[(remote )?rejected\]|hook declined|stale info' "$err"; then
		rm -f "$err"
		return 1
	fi
	rm -f "$err"
	return 2
}

# ------------------------------------------------------------------
# _autopr_gate_wait BRANCH TIP IGNORE_ID DEADLINE POLL
#   Wait for the worker's result about TIP. IGNORE_ID is the result ref's id
#   that was there before this tip was asked about ("" for none): that one is
#   old news. Returns 0 with GATE_STATE, GATE_TIP, GATE_DETAIL and
#   GATE_RESULT_ID set; 2 when the deadline (an epoch second) passes first.
# ------------------------------------------------------------------
_autopr_gate_wait() {
	local branch="$1" tip="$2" ignore_id="$3" deadline="$4" poll="$5"
	local id="" now silent=0
	GATE_RESULT_ID=""
	while true; do
		if _autopr_gate_ls "refs/results/heads/$branch"; then
			silent=0
			id=$(_autopr_gate_ls_id "refs/results/heads/$branch")
			if [[ -n "$id" && "$id" != "$ignore_id" ]]; then
				_autopr_gate_read_result "$branch"
				if [[ "$GATE_TIP" == "$tip" && -n "$GATE_STATE" ]]; then
					GATE_RESULT_ID="$id"
					echo ""
					return 0
				fi
				ignore_id="$id"
			fi
		else
			silent=$((silent + 1))
			if [[ $silent -eq 3 ]]; then
				echo ""
				echo "   origin is not answering ($GIT_NET_WHY); still trying"
			fi
		fi
		now=$(date +%s)
		if [[ $now -ge $deadline ]]; then
			echo ""
			return 2
		fi
		printf '.'
		sleep "$poll"
	done
}

# ------------------------------------------------------------------
# _autopr_gate_show_log
#   The end of the run's log, which the worker leaves beside its result.
# ------------------------------------------------------------------
_autopr_gate_show_log() {
	local log=""
	log=$(git show "$AUTOPR_GATE_RESULT_REF:log.txt" 2>/dev/null | tail -40) || true
	if [[ -n "$log" ]]; then
		echo "   The end of the run's log:"
		echo "$log" | sed 's/^/      /'
	fi
	echo "   The whole log: git show $AUTOPR_GATE_RESULT_REF:log.txt"
}

# ------------------------------------------------------------------
# _autopr_gate_open_on_github BRANCH TIP BASE TITLE BODY DRAFT
#   Push the tip to GitHub under the branch's name and have a pull request
#   open for it there (an open one for the branch is reused: the push moved
#   its head). DRAFT is "true" for a pull request that is only to be read.
#   Sets GATE_PR_NUM. Returns 1 when GitHub could not be reached or has no
#   credential here; the caller says what to do then.
# ------------------------------------------------------------------
_autopr_gate_open_on_github() {
	local branch="$1" tip="$2" base="$3" title="$4" body="$5" draft="$6"
	GATE_PR_NUM=""
	resolve_forge_token
	if [[ -z "${FORGE_TOKEN:-}" ]]; then
		echo "   (no GitHub credential here: HG_GITHUB_TOKEN is not set)"
		return 1
	fi
	if ! git_with_token "${HG_GITHUB_USER:-x-access-token}" "$FORGE_TOKEN" \
		push --quiet --force-with-lease github "$tip:refs/heads/$branch" 2>/dev/null; then
		echo "   (GitHub could not be reached, or would not take the branch)"
		return 1
	fi
	if find_open_pr "branch" "$branch"; then
		GATE_PR_NUM="$FOUND_PR_NUM"
	elif create_pr "$branch" "$base" "$title" "$body" "$draft"; then
		GATE_PR_NUM="$CREATED_PR_NUM"
	elif [[ "$draft" == "true" ]] && create_pr "$branch" "$base" "$title" "$body"; then
		# A repository that has no draft pull requests refuses the first ask.
		GATE_PR_NUM="$CREATED_PR_NUM"
	else
		echo "   (the branch is on GitHub; the pull request could not be opened: HTTP ${API_HTTP_CODE:-none})"
		return 1
	fi
	# Remembered, so that a later run can remove the branch from GitHub once
	# GitHub's dev holds the commit (_autopr_gate_sweep).
	echo "$branch $tip" >>"$REPO_ROOT/.git/AUTOPR_GATE_ON_GITHUB"
	return 0
}

# ------------------------------------------------------------------
# _autopr_gate_sweep
#   Remove from GitHub the branches earlier runs pushed there for reading,
#   each once GitHub's dev holds its commit: the pull request shows as merged
#   by then, and a branch removed sooner would close it unmerged. Best-effort
#   and bounded; whatever cannot be decided now stays on the list.
# ------------------------------------------------------------------
_autopr_gate_sweep() {
	local list="$REPO_ROOT/.git/AUTOPR_GATE_ON_GITHUB" keep branch tip
	[[ -s "$list" ]] || return 0
	git_net fetch --quiet github dev 2>/dev/null || return 0
	keep=$(mktemp)
	# One line per branch: the tip recorded last is where its branch is now.
	while read -r branch tip; do
		[[ -n "$branch" && -n "$tip" ]] || continue
		if git merge-base --is-ancestor "$tip" FETCH_HEAD 2>/dev/null; then
			resolve_forge_token
			git_with_token "${HG_GITHUB_USER:-x-access-token}" "${FORGE_TOKEN:-}" \
				push --quiet github ":refs/heads/$branch" 2>/dev/null ||
				true
		else
			echo "$branch $tip" >>"$keep"
		fi
	done < <(awk '{ last[$1] = $2 } END { for (b in last) print b, last[b] }' "$list")
	mv "$keep" "$list"
	return 0
}

# ------------------------------------------------------------------
# _autopr_gate_github_follows BRANCH TIP
#   When an earlier step put this branch on GitHub at another tip (a rebase
#   came between), move it there to TIP: the pull request opened from it shows
#   as merged only when its head is a commit GitHub's dev comes to hold.
#   Best-effort; does nothing for a branch that was never put on GitHub.
# ------------------------------------------------------------------
_autopr_gate_github_follows() {
	local branch="$1" tip="$2" list="$REPO_ROOT/.git/AUTOPR_GATE_ON_GITHUB" last=""
	[[ -s "$list" ]] || return 0
	last=$(awk -v b="$branch" '$1 == b { tip = $2 } END { print tip }' "$list")
	[[ -n "$last" && "$last" != "$tip" ]] || return 0
	resolve_forge_token
	if git_with_token "${HG_GITHUB_USER:-x-access-token}" "${FORGE_TOKEN:-}" \
		push --quiet --force-with-lease github "$tip:refs/heads/$branch" 2>/dev/null; then
		echo "$branch $tip" >>"$list"
	else
		echo "ℹ️  The pull request on GitHub for $branch still shows ${last:0:8}; its branch could not be moved to ${tip:0:8}."
	fi
	return 0
}

# ------------------------------------------------------------------
# _autopr_gate_for_the_owner BRANCH TIP BASE
#   The worker holds a green change for the owner. Give the owner the change
#   to read and say how it is approved.
# ------------------------------------------------------------------
_autopr_gate_for_the_owner() {
	local branch="$1" tip="$2" base="$3"
	local note="**For reading only: do not merge this pull request.** The change merges in the repository this checkout pushes to, once its owner approves it there. This pull request then shows as merged by itself."
	echo "---------------------------------------------------"
	echo "🏛️  The worker ran ${tip:0:8} green and holds it for the owner's approval."
	[[ -n "$GATE_DETAIL" ]] && echo "   $GATE_DETAIL"
	if _autopr_gate_open_on_github "$branch" "$tip" "$base" "$TITLE" "$note

$DESC" "true"; then
		_autopr_state_pr_num="$GATE_PR_NUM"
		_autopr_state_pr_url="$(pr_web_url "$GATE_PR_NUM")"
		echo "   To read: $_autopr_state_pr_url  (a draft; it is never merged there)"
	else
		echo "   To read, in a clone of origin:"
		echo "     git fetch origin $branch && git diff origin/$base...FETCH_HEAD"
	fi
	echo "   To approve: the owner's approval of $tip at origin (hg-approve $branch)."
}

# ------------------------------------------------------------------
# _autopr_gate_cleanup BRANCH BASE TIP
#   After a merge: release the gate file, bring the local base up to origin's,
#   and remove the branch here and at origin once origin's base holds its tip.
# ------------------------------------------------------------------
_autopr_gate_cleanup() {
	local branch="$1" base="$2" tip="$3"
	rm -f "$REPO_ROOT/.git/PR_PENDING"
	git checkout --quiet "$base"
	if ! git pull --quiet --ff-only origin "$base"; then
		echo "ℹ️  Could not pull $base from origin. Later: git pull origin $base && git branch -d $branch"
		return 0
	fi
	if git merge-base --is-ancestor "$tip" "origin/$base" 2>/dev/null; then
		git branch -D "$branch" >/dev/null 2>&1 || echo "⚠️  Could not delete local branch $branch"
		GIT_TERMINAL_PROMPT=0 git push --quiet origin ":refs/heads/$branch" 2>/dev/null ||
			echo "ℹ️  origin still has the branch $branch (it could not be removed now)"
	else
		echo "⚠️  Keeping $branch: origin's $base does not hold ${tip:0:8} yet"
	fi
	git_net fetch --prune origin --quiet || true
	return 0
}

# ------------------------------------------------------------------
# _autopr_gate_run
#   Push, wait, and act on the worker's result, as the top of this file
#   says. Reads BRANCH, BASE_BRANCH, LOCAL_SHA, TITLE, DESC, TRACKER_ID and
#   the timeout; never returns.
# ------------------------------------------------------------------
_autopr_gate_run() {
	local branch="$BRANCH" base="$BASE_BRANCH"
	local limit="${CI_POLL_TIMEOUT:-${CI_TIMEOUT_SECONDS:-2400}}"
	local poll="${AUTOPR_GATE_POLL_SECONDS:-10}"
	local max_stale="${AUTOPR_GATE_MAX_STALE:-5}"
	local deadline tip remote_tip result_id ignore_id rounds=0 push_rc wait_rc told_tip=""
	deadline=$(($(date +%s) + limit))

	_autopr_gate_sweep

	while true; do
		echo "---------------------------------------------------"
		if ! git_net fetch --quiet origin "$base"; then
			echo "❌ origin could not be reached ($GIT_NET_WHY). Nothing was pushed and nothing is queued:"
			echo "   the commits are on the local branch $branch. Run auto-pr again when origin answers."
			_autopr_state_final="failed_gate_unreachable"
			exit 1
		fi

		# The worker merges by fast-forward, so the tip must hold origin's base.
		if ! git merge-base --is-ancestor "origin/$base" HEAD; then
			if pr_branch_has_merges "origin/$base"; then
				echo "⚠️  origin's $base has moved, and $branch holds a merge commit, which a rebase would flatten."
				echo "   Merge origin/$base into $branch again, then re-run."
				_autopr_state_final="blocked_merge_branch_base_moved"
				exit 1
			fi
			echo "🔁 origin's $base has moved: rebasing $branch onto it"
			if ! git rebase --quiet "origin/$base" 2>/dev/null; then
				git rebase --abort 2>/dev/null || true
				echo "❌ $branch does not rebase onto origin's $base (a conflict, or uncommitted changes)."
				echo "   Rebase it by hand, then run auto-pr again."
				_autopr_state_final="failed_gate_rebase"
				exit 1
			fi
		fi
		tip=$(git rev-parse HEAD)
		LOCAL_SHA="$tip"

		if ! _autopr_gate_ls "refs/heads/$branch" "refs/results/heads/$branch"; then
			echo "❌ origin could not be reached ($GIT_NET_WHY). Nothing is queued: run auto-pr again when it answers."
			_autopr_state_final="failed_gate_unreachable"
			exit 1
		fi
		remote_tip=$(_autopr_gate_ls_id "refs/heads/$branch")
		result_id=$(_autopr_gate_ls_id "refs/results/heads/$branch")
		ignore_id="$result_id"

		if [[ "$remote_tip" == "$tip" ]]; then
			# origin has this very tip: an earlier run pushed it. What the worker
			# has said of it decides whether it is asked again.
			_autopr_gate_read_result "$branch"
			if [[ "$GATE_TIP" != "$tip" || -z "$GATE_STATE" ]]; then
				echo "📤 origin has ${tip:0:8} already and has not judged it yet: waiting for the worker"
			else
				case "$GATE_STATE" in
				merged | already-merged | awaiting-approval | fallback)
					echo "📤 origin has ${tip:0:8} already; the worker's last word on it: $GATE_STATE"
					ignore_id=""
					;;
				*)
					# Judged, or dropped, with nothing merged. A second push of
					# the same commit is no push to git, so the branch is removed
					# and pushed again: that is what queues it again.
					echo "📤 origin has ${tip:0:8} already (the worker said: $GATE_STATE). Asking again."
					GIT_TERMINAL_PROMPT=0 git push --quiet origin ":refs/heads/$branch" 2>/dev/null || true
					remote_tip=""
					;;
				esac
			fi
		fi
		if [[ "$remote_tip" != "$tip" ]]; then
			echo "📤 Pushing ${tip:0:8} to origin as $branch"
			push_rc=0
			_autopr_gate_push "$branch" "$tip" "$remote_tip" || push_rc=$?
			if [[ $push_rc -eq 1 ]]; then
				echo "❌ origin refused the push (its reason is above). Nothing is queued."
				_autopr_state_final="gate_push_refused"
				exit 1
			elif [[ $push_rc -ne 0 ]]; then
				echo "❌ origin could not be reached for the push. Nothing is queued:"
				echo "   the commits are on the local branch $branch. Run auto-pr again when origin answers."
				_autopr_state_final="failed_gate_unreachable"
				exit 1
			fi
		fi

		echo "⏳ Waiting for origin's worker to test ${tip:0:8} (up to $((deadline - $(date +%s))) s more)"
		while true; do
			wait_rc=0
			_autopr_gate_wait "$branch" "$tip" "$ignore_id" "$deadline" "$poll" || wait_rc=$?
			if [[ $wait_rc -ne 0 ]]; then
				if [[ -n "$told_tip" && "$told_tip" == "$tip" ]]; then
					echo "🏛️  Not approved in this run's time. PR_PENDING stays until the change is merged."
					echo "   After the approval: ./scripts/auto-pr --gov   (on $branch; it finishes the merge)"
					_autopr_state_keep_pending=true
					_autopr_state_final="governance_pending"
					exit 0
				fi
				echo "⏰ No result for ${tip:0:8} in $limit s. The branch is still queued at origin:"
				echo "   run auto-pr again to go on waiting (nothing is pushed twice)."
				_autopr_state_final="gate_timeout"
				exit 2
			fi
			if [[ "$GATE_STATE" != "awaiting-approval" ]]; then
				break
			fi
			# Held for the owner. Said once for each tip: after a rebase the
			# owner is shown the commit that is now waiting.
			if [[ "$told_tip" != "$tip" ]]; then
				_autopr_gate_for_the_owner "$branch" "$tip" "$base"
				told_tip="$tip"
				echo "⏳ Waiting for the approval (up to $((deadline - $(date +%s))) s more)"
			fi
			ignore_id="$GATE_RESULT_ID"
		done

		echo "🧾 origin's worker: $GATE_STATE${GATE_DETAIL:+ ($GATE_DETAIL)}"
		case "$GATE_STATE" in
		merged | already-merged)
			break
			;;
		stale | stale-after-run)
			rounds=$((rounds + 1))
			if [[ $rounds -gt $max_stale ]]; then
				echo "❌ origin's $base moved under this branch $rounds times in a row. Not merged."
				echo "   Run auto-pr again when fewer merges are going in."
				_autopr_state_final="failed_gate_stale"
				exit 1
			fi
			continue
			;;
		red)
			echo "❌ A step failed on ${tip:0:8}. Not merged."
			_autopr_gate_show_log
			echo "Recovery: fix it, commit, and run auto-pr again."
			_autopr_state_final="ci_failed"
			exit 1
			;;
		fallback)
			echo "---------------------------------------------------"
			echo "ℹ️  The change touches the pipeline's own files, which origin's worker does not run."
			if _autopr_gate_open_on_github "$branch" "$tip" "$base" "$TITLE" "$DESC" "false"; then
				_autopr_state_pr_num="$GATE_PR_NUM"
				_autopr_state_pr_url="$(pr_web_url "$GATE_PR_NUM")"
				echo "   Opened for the server to test and the owner to merge on GitHub: $_autopr_state_pr_url"
				echo "   It reaches origin's $base when the merge is brought there."
				echo "   Then: ./scripts/auto-pr gov-cleanup $GATE_PR_NUM"
				_autopr_state_keep_pending=true
				_autopr_state_final="governance_pending"
				exit 0
			fi
			echo "❌ No pull request could be opened on GitHub for it. Run auto-pr again when GitHub answers."
			_autopr_state_final="failed_gate_fallback"
			exit 1
			;;
		blocked-scheduled-red)
			echo "❌ The scheduled-run gate refuses the merge at origin. Not merged."
			_autopr_state_final="blocked_scheduled_red"
			exit 1
			;;
		machine-failure | error)
			echo "❌ origin's worker could not judge ${tip:0:8}: this is not a red. Not merged."
			_autopr_gate_show_log
			echo "Recovery: run auto-pr again; it asks the worker again."
			_autopr_state_final="gate_not_judged"
			exit 3
			;;
		no-changes)
			echo "❌ The branch changes no file against origin's $base: there is nothing to merge."
			_autopr_state_final="failed_gate_no_changes"
			exit 1
			;;
		*)
			echo "❌ origin's worker did not merge ${tip:0:8} (it said: $GATE_STATE)."
			_autopr_state_final="gate_refused"
			exit 1
			;;
		esac
	done

	# Merged. The trunk at origin holds the tip under the id that was pushed.
	git_net fetch --quiet origin "$base" 2>/dev/null || true
	_autopr_state_final="merged"
	_autopr_state_merged_sha="$tip"
	echo "✅ Merged: origin's $base holds ${tip:0:8}"
	_autopr_post_merge _autopr_gate_github_follows "$branch" "$tip"

	# --- INV-rahib: past this line the outcome is decided (_autopr_post_merge). ---
	echo "---------------------------------------------------"
	echo "🧹 Cleaning up local branch..."
	_autopr_post_merge _autopr_finish_merged \
		"$TRACKER_ID" "" "$tip" _autopr_gate_cleanup "$branch" "$base" "$tip"
	exit 0
}

# ------------------------------------------------------------------
# _autopr_gate_gov_cleanup WHAT
#   `auto-pr gov-cleanup` in a checkout that merges through origin. WHAT is a
#   branch name (a change the owner approved at origin) or a pull request's
#   number (a pipeline change merged on GitHub). Either way the local cleanup
#   happens only when origin's dev holds the branch's tip, and until then the
#   PR_PENDING file stays (the caller, gov_cleanup, sees to that). Never
#   returns.
# ------------------------------------------------------------------
_autopr_gate_gov_cleanup() {
	local what="$1" branch="" tip=""
	if [[ "$what" =~ ^[0-9]+$ ]]; then
		detect_api_base
		_autopr_state_pr_num="$what"
		if ! api_get "$API_BASE/pulls/$what"; then
			echo "❌ Failed to fetch PR #$what (HTTP $API_HTTP_CODE)"
			_autopr_state_final="failed_pr_lookup"
			exit 1
		fi
		branch=$(echo "$API_RESPONSE" | json_field "head.ref")
		if [[ -z "$branch" ]]; then
			echo "❌ GitHub's answer for PR #$what names no branch."
			_autopr_state_final="failed_pr_lookup"
			exit 1
		fi
	else
		branch="$what"
	fi
	tip=$(git rev-parse --verify --quiet "refs/heads/$branch^{commit}" || true)
	if [[ -z "$tip" ]]; then
		echo "❌ There is no local branch '$branch' to clean up."
		_autopr_state_final="failed_gate_no_branch"
		exit 1
	fi
	git_net fetch --quiet origin dev || true
	if ! git merge-base --is-ancestor "$tip" origin/dev 2>/dev/null; then
		echo "❌ origin's dev does not hold ${tip:0:8} of $branch yet."
		echo "   Approved at origin: run ./scripts/auto-pr --gov on $branch, which finishes the merge."
		echo "   Merged on GitHub: it reaches origin when it is brought there; run this again then."
		_autopr_state_final="failed_not_merged"
		exit 1
	fi
	echo "✅ origin's dev holds ${tip:0:8} of $branch."
	_autopr_state_final="merged"
	_autopr_state_merged_sha="$tip"
	_autopr_post_merge _autopr_gate_cleanup "$branch" "dev" "$tip"
	echo "✅ Done. Ready for next auto-pr."
	exit 0
}
