#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# autopr-gate.sh: auto-pr's way of merging when `origin` tests before it merges.
#
# Sourced by scripts/auto-pr, after lib/forgejo-api.sh. It defines functions
# and does nothing else. A governance file, like the script that sources it
# (AGENTS.md, CODEOWNERS).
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
#   merged                    the trunk holds the tip. The run ends `merged`
#                             (exit 0) after the local cleanup. The commit ids
#                             are the ones pushed: nothing is rewritten.
#   stale, stale-after-run    the trunk moved. The branch is rebased onto it,
#                             pushed again and waited for again, a bounded
#                             number of times and within the run's one
#                             deadline. A branch that holds a merge commit is
#                             never rebased.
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
#   none yet, and refs/waiting/worker names the tip
#                             the worker holds the branch back until its
#                             machine has room (a scheduled run is there or
#                             about to start, or memory is short). The run
#                             says why, and that time is not taken from its
#                             own, up to AUTOPR_GATE_MAX_HELD seconds.
#   none, and origin's branch is no longer the commit pushed
#                             somebody else moved it: `gate_superseded`, exit 1.
#
# FOUR RULES THE REST FOLLOWS FROM.
#
# 1. THE RUN IS ABOUT ONE BRANCH BY NAME, NOT ABOUT WHAT IS CHECKED OUT. It
#    reads and moves refs/heads/<branch>, pushes that commit by id, and
#    rebases in a work tree of its own (_autopr_gate_rebase). Somebody may
#    check another branch out while the run waits; a commit added to the
#    branch meanwhile ends the run (it was asked to merge the branch as it
#    stood) and is never pushed, rebased or deleted by it.
#
# 2. A RESULT IS READ ONLY WHEN IT IS ABOUT THE TIP PUSHED. The result ref
#    keeps the last word on a branch name, which can be about an older tip,
#    or about this tip from before it was asked again. The run notes the
#    result ref's id before it pushes, waits for a different one, and then
#    compares the tip the result names with the tip it pushed.
#
# 3. NOTHING THIS CHECKOUT DID NOT PUT THERE IS REPLACED OR REMOVED. A branch
#    at origin or on GitHub is replaced only when it is still at the tip
#    this checkout recorded pushing (.git/AUTOPR_GATE_PUSHED,
#    .git/AUTOPR_GATE_ON_GITHUB), and removed only while it is still at the
#    tip that merged. A local branch is deleted only when the commit it is at
#    NOW is in origin's trunk. At origin, replacing is a removal and then a
#    push, never a forced push, which a shared repository refuses
#    (_autopr_gate_push).
#
# 4. A RUN MADE AGAIN ON AN UNCHANGED BRANCH KEEPS ITS COMMIT. The owner
#    approved that commit, and the worker's word is about it. So when origin
#    already has the tip, or its trunk already holds it, the caller skips the
#    step that rewrites the test manifest (_autopr_gate_preflight says so),
#    and a tip the worker merged is finished with that id and no push.
#
# NOTHING IS QUEUED LOCALLY. When origin cannot be reached the run fails and
# says so; the commits are on the local branch, and the run is made again.
#
# THE GATE FILE. .git/PR_PENDING holds `gate:<branch>` while a run is under
# way and `gate-held:<branch>` from the moment the worker holds the change
# for the owner (or it waits on GitHub for the server). A held file outlives
# every exit, a signal included, until the change is seen merged or is seen
# to be given up (_autopr_gate_gov_cleanup); a run for another branch is
# refused while it is there.
#
# The exit codes keep the meanings auto-pr's callers know: 0 merged or left
# for the owner, 1 refused or red, 2 no verdict in time, 3 not judged.

# Where the fetched result is kept in this checkout.
AUTOPR_GATE_RESULT_REF="refs/autopr/gate-result"
# Where the worker's word on the branches it holds back is kept in it.
AUTOPR_GATE_WAITING_REF="refs/autopr/gate-waiting"
# The file every change carries a version of. Two changes that are otherwise
# unrelated conflict in it whenever one is rebased over the other.
AUTOPR_GATE_MANIFEST=".ci/affected-tests.txt"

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
#   Returns git_net's status, with GATE_LS empty and GIT_NET_WHY set, when
#   origin did not answer. (No command substitution around git_net: its
#   reason would be set in a subshell and lost.)
# _autopr_gate_ls_id REF
#   The id GATE_LS holds for REF, or nothing.
# ------------------------------------------------------------------
_autopr_gate_ls() {
	GATE_LS=""
	local out rc=0
	out=$(mktemp)
	git_net ls-remote origin "$@" >"$out" 2>/dev/null || rc=$?
	if [[ $rc -eq 0 ]]; then
		GATE_LS=$(cat "$out")
	fi
	rm -f "$out"
	return "$rc"
}

_autopr_gate_ls_id() {
	echo "$GATE_LS" | awk -v ref="$1" '$2 == ref { print $1 }'
}

# ------------------------------------------------------------------
# _autopr_gate_read_result BRANCH
#   Fetch the worker's result for the branch and read it. Sets GATE_STATE,
#   GATE_TIP and GATE_DETAIL. Returns 1, with all three empty, when there is
#   no result or it could not be fetched or read: the caller must not take
#   that for a result about some other commit.
# ------------------------------------------------------------------
_autopr_gate_read_result() {
	local branch="$1" json=""
	GATE_STATE=""
	GATE_TIP=""
	GATE_DETAIL=""
	git_net fetch --quiet origin "+refs/results/heads/$branch:$AUTOPR_GATE_RESULT_REF" 2>/dev/null || return 1
	json=$(git show "$AUTOPR_GATE_RESULT_REF:result.json" 2>/dev/null) || return 1
	GATE_STATE=$(echo "$json" | json_field "state") || true
	GATE_TIP=$(echo "$json" | json_field "tip") || true
	GATE_DETAIL=$(echo "$json" | json_field "detail") || true
	[[ -n "$GATE_STATE" ]]
}

# ------------------------------------------------------------------
# _autopr_gate_went_through BRANCH TIP
#   Whether a commit that origin's trunk holds got there as this branch.
#   Ancestry alone does not say so: a branch with no commit of its own is in
#   the trunk too, and so is any branch somebody names (dev itself, main).
#   Either of two things says so:
#     - this checkout recorded pushing this very commit to origin under this
#       name (.git/AUTOPR_GATE_PUSHED), and the trunk takes commits from
#       nowhere but its worker and what is brought home from GitHub;
#     - the worker's last word on the branch is that it merged this commit.
#   The first holds when the second is gone: the result ref keeps only the
#   last word on a name, and a later push under it replaces that word.
# ------------------------------------------------------------------
_autopr_gate_went_through() {
	if _autopr_gate_pushed_here "$1" "$2"; then
		return 0
	fi
	_autopr_gate_read_result "$1" || return 1
	[[ "$GATE_TIP" == "$2" && ("$GATE_STATE" == "merged" || "$GATE_STATE" == "already-merged") ]]
}

# ------------------------------------------------------------------
# What this checkout pushed, branch by branch: one "<branch> <tip>" line for
# each push, the last line for a branch being where this checkout left it.
#   _autopr_gate_note FILE BRANCH TIP    add a line
#   _autopr_gate_noted FILE BRANCH       the last tip noted for the branch
#   _autopr_gate_forget FILE BRANCH      drop the branch's lines
# FILE is AUTOPR_GATE_PUSHED (origin), AUTOPR_GATE_ON_GITHUB, or
# AUTOPR_GATE_REPLACING (a replace at origin that is under way: the commit
# removed), each under .git.
# ------------------------------------------------------------------
_autopr_gate_note() {
	echo "$2 $3" >>"$REPO_ROOT/.git/$1"
}

_autopr_gate_forget() {
	local file="$REPO_ROOT/.git/$1" rest
	[[ -s "$file" ]] || return 0
	rest=$(mktemp)
	awk -v b="$2" '$1 != b' "$file" >"$rest" || true
	mv "$rest" "$file"
}

_autopr_gate_noted() {
	local file="$REPO_ROOT/.git/$1"
	[[ -s "$file" ]] || return 0
	awk -v b="$2" '$1 == b { tip = $2 } END { print tip }' "$file"
}

# ------------------------------------------------------------------
# The gate file (.git/PR_PENDING), as the top of this file describes it.
#   _autopr_gate_pending              its content, or nothing
#   _autopr_gate_hold BRANCH          the change now waits for somebody: the
#                                     file says so and outlives this run
#   _autopr_gate_release BRANCH [N]   remove it, if it is about this branch
#                                     (or pull request N) and about no other
# ------------------------------------------------------------------
_autopr_gate_pending() {
	cat "$REPO_ROOT/.git/PR_PENDING" 2>/dev/null || true
}

_autopr_gate_hold() {
	echo "gate-held:$1" >"$REPO_ROOT/.git/PR_PENDING"
	_autopr_state_keep_pending=true
}

_autopr_gate_release() {
	local now
	now=$(_autopr_gate_pending)
	case "$now" in
	"" | "gate:$1" | "gate-held:$1" | "${2:-gate:$1}" | preparing | detached)
		rm -f "$REPO_ROOT/.git/PR_PENDING"
		;;
	*)
		echo "ℹ️  .git/PR_PENDING is about something else ($now): left as it is."
		;;
	esac
}

# ------------------------------------------------------------------
# _autopr_gate_governed BASE_REF BRANCH
#   Prints, one per line, the paths the branch changes that the trunk's
#   CODEOWNERS gives an owner, by the same reading the worker uses
#   (scripts/homelab/hglab/codeowners.py), and the pipeline's own files.
#   Returns 1 when that cannot be worked out here (the caller then does not
#   know, and says so). Advisory: the worker decides, on its own copy.
# ------------------------------------------------------------------
_autopr_gate_governed() {
	local base_ref="$1" branch="$2"
	[[ -f "$SCRIPT_DIR/homelab/hglab/codeowners.py" ]] || return 1
	# -z: a path with a character outside ASCII is otherwise printed quoted,
	# and a quoted path matches no CODEOWNERS line.
	git diff -z --name-only --no-renames "$base_ref...refs/heads/$branch" 2>/dev/null |
		python3 -c '
import subprocess, sys
sys.path.insert(0, sys.argv[1])
from hglab import codeowners
changed = [p for p in sys.stdin.buffer.read().decode("utf-8", "surrogateescape").split("\0") if p]
owners = subprocess.run(["git", "show", sys.argv[2] + ":CODEOWNERS"], capture_output=True, text=True)
held = set(codeowners.governed(changed, owners.stdout if owners.returncode == 0 else None))
held.update(path for path in changed if path.startswith(".woodpecker/"))
sys.stdout.buffer.write("\n".join(sorted(held)).encode("utf-8", "surrogateescape"))
' "$SCRIPT_DIR/homelab" "$base_ref" 2>/dev/null
}

# ------------------------------------------------------------------
# _autopr_gate_preflight BRANCH BASE
#   What is refused before anything is changed or pushed, and what the
#   caller is told about a branch origin knows already. Exits on a refusal.
#   Sets:
#     GATE_FINISH=true         origin's trunk holds this very commit, merged
#                              as this branch: the caller goes straight to
#                              _autopr_gate_finish
#     GATE_KEEP_COMMIT=true    origin has this commit as the branch's tip:
#                              the caller must not rewrite it (rule 4)
# ------------------------------------------------------------------
_autopr_gate_preflight() {
	local branch="$1" base="$2" tip held="" known=true pending
	GATE_FINISH=false
	GATE_KEEP_COMMIT=false

	if [[ -z "$branch" ]]; then
		echo "❌ No branch is checked out (HEAD is detached): there is no branch to push."
		_autopr_state_final="failed_gate_no_branch"
		exit 1
	fi

	# A change that waits for somebody keeps its gate file whatever this run
	# comes to, and a run for another branch does not start over it.
	pending=$(_autopr_gate_pending)
	if [[ "$pending" == "gate-held:$branch" ]]; then
		_autopr_state_keep_pending=true
	elif [[ "$pending" == gate-held:* ]]; then
		echo "❌ A change on ${pending#gate-held:} waits for the owner (.git/PR_PENDING). Finish that one first:"
		echo "   ./scripts/auto-pr --gov   (on that branch), or ./scripts/auto-pr gov-cleanup ${pending#gate-held:}"
		_autopr_state_keep_pending=true
		_autopr_state_final="failed_gate_held_elsewhere"
		exit 1
	fi

	if [[ "$base" != "dev" ]]; then
		echo "❌ origin's worker merges into dev and into no other branch: '$base' is not a target here."
		echo "   A pull request into main is opened on GitHub (prepare-release does that)."
		_autopr_state_final="failed_gate_target"
		exit 1
	fi

	if [[ -n "${CI_POLL_TIMEOUT:-}" && ! "$CI_POLL_TIMEOUT" =~ ^[0-9]+$ ]]; then
		echo "❌ --timeout takes a whole number of seconds, not '$CI_POLL_TIMEOUT'."
		_autopr_state_final="failed_gate_usage"
		exit 1
	fi

	if ! git_net fetch --quiet origin "$base"; then
		echo "❌ origin could not be reached ($GIT_NET_WHY). Nothing was pushed and nothing is queued:"
		echo "   the commits are on the local branch $branch. Run auto-pr again when origin answers."
		_autopr_state_final="failed_gate_unreachable"
		exit 1
	fi
	tip=$(git rev-parse --verify --quiet "refs/heads/$branch^{commit}")

	# What origin's trunk holds already is not merged a second time.
	if git merge-base --is-ancestor "$tip" "origin/$base"; then
		if _autopr_gate_went_through "$branch" "$tip"; then
			GATE_FINISH=true
			return 0
		fi
		echo "❌ $branch holds no commit that origin's $base lacks: there is nothing to merge."
		echo "   (Uncommitted work is not on the branch. A branch merged some time ago is removed"
		echo "    with: git branch -d $branch)"
		_autopr_state_final="failed_gate_no_changes"
		exit 1
	fi

	if _autopr_gate_ls "refs/heads/$branch" && [[ "$(_autopr_gate_ls_id "refs/heads/$branch")" == "$tip" ]]; then
		GATE_KEEP_COMMIT=true
		# origin's branch is the very commit this checkout has under that
		# name: it is this checkout's, whether or not the run that pushed it
		# lived to record it. Recorded here, before anything can rebase it,
		# so that the rebased commit may take its place.
		if ! _autopr_gate_pushed_here "$branch" "$tip"; then
			_autopr_gate_note AUTOPR_GATE_PUSHED "$branch" "$tip"
		fi
	fi

	# --gov asks for the owner's approval. Here the worker holds a change for
	# the owner exactly when it touches a governed path; one that touches none
	# would be merged on green, which is the opposite of what --gov asked for.
	held=$(_autopr_gate_governed "origin/$base" "$branch") || known=false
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
# _autopr_gate_push_failed ERRFILE
#   A push to origin failed. Print git's words and say who said no. Returns
#   1 for a refusal, with GATE_PUSH_WHO set to who refused: origin (its hook
#   declined, its branch is not where the push expected), or a hook of THIS
#   checkout, which stops a push before it leaves (a pre-push hook that wants
#   a sign-off). Returns 2 when origin could not be reached. The file is
#   removed.
# ------------------------------------------------------------------
_autopr_gate_push_failed() {
	local err="$1" code=2
	GATE_PUSH_WHO="origin"
	sed 's/^/      /' "$err"
	if grep -qE '\[(remote )?rejected\]|hook declined|stale info|^remote:' "$err"; then
		code=1
	elif grep -q 'error: failed to push some refs' "$err" && ! grep -q '^fatal:' "$err"; then
		# git's whole account of a push its own pre-push hook stopped. A
		# remote that cannot be reached says "fatal:" instead.
		GATE_PUSH_WHO="a hook of this checkout"
		code=1
	fi
	rm -f "$err"
	return "$code"
}

# ------------------------------------------------------------------
# _autopr_gate_remove BRANCH TIP
#   Remove origin's branch, which holds only while it is still at TIP.
#   Returns 0 when removed, and otherwise what _autopr_gate_push_failed
#   returns. A removal that failed is never passed over: the caller's next
#   push would otherwise be of a branch that is still there.
# ------------------------------------------------------------------
_autopr_gate_remove() {
	local branch="$1" tip="$2" err rc=0
	err=$(mktemp)
	GIT_TERMINAL_PROMPT=0 git push --quiet "--force-with-lease=refs/heads/$branch:$tip" \
		origin ":refs/heads/$branch" 2>"$err" || rc=$?
	if [[ $rc -eq 0 ]]; then
		rm -f "$err"
		return 0
	fi
	rc=0
	_autopr_gate_push_failed "$err" || rc=$?
	return "$rc"
}

# ------------------------------------------------------------------
# _autopr_gate_pushed_here BRANCH TIP
#   Whether this checkout recorded pushing this very commit to origin under
#   this name (.git/AUTOPR_GATE_PUSHED), at any time since the branch was
#   last cleaned up. The record is written BEFORE the push it is about: a
#   push whose answer was lost, or whose process was killed, may have landed,
#   and the checkout must still know that commit at origin for its own.
# ------------------------------------------------------------------
_autopr_gate_pushed_here() {
	local file="$REPO_ROOT/.git/AUTOPR_GATE_PUSHED"
	[[ -s "$file" ]] && grep -qxF "$1 $2" "$file"
}

# ------------------------------------------------------------------
# _autopr_gate_push BRANCH TIP REMOTE_TIP
#   Put TIP at origin's branch, whose present tip is REMOTE_TIP ("" when
#   origin has no such branch). Rule 3: a branch that is there already is
#   moved forward by a plain push when TIP contains it, and replaced only
#   when it is at a tip this checkout recorded pushing there. Returns 0
#   when pushed; 1 when the push was refused (the words are printed, and
#   GATE_PUSH_WHO says by whom); 2 when origin could not be reached; 3 when
#   origin's branch is somebody else's.
#
#   REPLACED IS NEVER A FORCED PUSH. A repository several accounts push to
#   is made with `git init --shared`, which sets receive.denyNonFastForwards:
#   it refuses every non-fast-forward push to a branch, leased or not. So
#   the earlier commit is REMOVED, which holds only while the branch is
#   still that commit, and TIP is then an ordinary push of a new branch.
#   A branch somebody creates between the two is not overwritten either:
#   the plain push is refused.
#
#   BETWEEN THE TWO, ORIGIN HAS NO BRANCH, and three things follow.
#   - The gap is recorded before it opens (.git/AUTOPR_GATE_REPLACING) and
#     the record goes when the branch is back. While it is there, an origin
#     without the branch is a replace that was not finished, and not a
#     change that was withdrawn (_autopr_gate_gov_cleanup reads it).
#   - A new commit that cannot be pushed (origin refuses it, a hook here
#     stops it) is found out only after the old one is gone. The old one is
#     then put back, so origin holds what it held and what waited for the
#     owner still waits.
#   - When neither can be put there, the run says that origin now has no
#     such branch. Nothing is lost here: the commits are local, and the run
#     made again pushes them.
# ------------------------------------------------------------------
_autopr_gate_push() {
	local branch="$1" tip="$2" remote_tip="$3" err rc=0 replacing=false
	if [[ -n "$remote_tip" ]] && ! git merge-base --is-ancestor "$remote_tip" "$tip" 2>/dev/null; then
		if ! _autopr_gate_pushed_here "$branch" "$remote_tip"; then
			return 3
		fi
		echo "   origin has $branch at ${remote_tip:0:8}, this checkout's earlier push: it is replaced"
		_autopr_gate_note AUTOPR_GATE_REPLACING "$branch" "$remote_tip"
		_autopr_gate_remove "$branch" "$remote_tip" || rc=$?
		if [[ $rc -eq 1 ]]; then
			# Refused: the branch is there, and not as this run left it.
			_autopr_gate_forget AUTOPR_GATE_REPLACING "$branch"
		fi
		if [[ $rc -ne 0 ]]; then
			# Not reached: the removal may have landed with its answer lost, so
			# the record of the gap stays.
			return "$rc"
		fi
		replacing=true
	fi
	_autopr_gate_note AUTOPR_GATE_PUSHED "$branch" "$tip"
	err=$(mktemp)
	GIT_TERMINAL_PROMPT=0 git push --quiet origin "$tip:refs/heads/$branch" 2>"$err" || rc=$?
	if [[ $rc -eq 0 ]]; then
		rm -f "$err"
		_autopr_gate_forget AUTOPR_GATE_REPLACING "$branch"
		return 0
	fi
	rc=0
	_autopr_gate_push_failed "$err" || rc=$?
	if [[ "$replacing" == "true" ]]; then
		if GIT_TERMINAL_PROMPT=0 git push --quiet origin "$remote_tip:refs/heads/$branch" 2>/dev/null; then
			_autopr_gate_forget AUTOPR_GATE_REPLACING "$branch"
			echo "   The new commit did not get there. origin's $branch is back at ${remote_tip:0:8}, as it was."
		else
			echo "   ⚠️  origin now has NO branch $branch: its earlier commit was removed, and neither the"
			echo "      new commit nor the earlier one could be put there. Nothing is lost here: the"
			echo "      commits are on the local branch, and auto-pr run again pushes them."
		fi
	fi
	return "$rc"
}

# ------------------------------------------------------------------
# _autopr_gate_rebase BRANCH BASE
#   Rebase the branch onto origin's base, in a work tree of the run's own:
#   the checkout's files are not what is rebased, so a file changed and not
#   committed there (pending tracker data is the ordinary case) does not
#   stop it, and a rebase somebody has in progress is not touched. Sets
#   GATE_REBASED to the new tip. Returns 1, with GATE_REBASE_WHY, when the
#   branch could not be rebased or the checkout could not follow it.
#
#   One conflict is resolved here: the test manifest. Every change carries
#   its own version of that file, so two unrelated changes always conflict
#   in it. The branch's version is taken: it lists the tests of the
#   branch's own change, which a rebase does not alter.
# ------------------------------------------------------------------
_autopr_gate_rebase() {
	local branch="$1" base="$2" old wt rc=0 unmerged
	GATE_REBASED=""
	GATE_REBASE_WHY=""
	if [[ -d "$(git rev-parse --git-path rebase-merge)" || -d "$(git rev-parse --git-path rebase-apply)" ||
		-f "$(git rev-parse --git-path MERGE_HEAD)" ]]; then
		GATE_REBASE_WHY="a rebase or a merge is in progress in this checkout: finish it or abort it, then run auto-pr again"
		return 1
	fi
	old=$(git rev-parse --verify --quiet "refs/heads/$branch^{commit}") || return 1
	wt=$(mktemp -d "${TMPDIR:-/tmp}/autopr-gate-rebase.XXXXXX")
	if ! git worktree add --quiet --detach "$wt" "$old" 2>/dev/null; then
		rm -rf "$wt"
		GATE_REBASE_WHY="a work tree for the rebase could not be made"
		return 1
	fi
	git -C "$wt" rebase --quiet "origin/$base" >/dev/null 2>&1 || rc=$?
	while [[ $rc -ne 0 ]]; do
		unmerged=$(git -C "$wt" diff --name-only --diff-filter=U 2>/dev/null | tr '\n' ' ')
		if [[ "$unmerged" != "$AUTOPR_GATE_MANIFEST " ]] ||
			! git -C "$wt" checkout --theirs -- "$AUTOPR_GATE_MANIFEST" 2>/dev/null ||
			! git -C "$wt" add -- "$AUTOPR_GATE_MANIFEST" 2>/dev/null; then
			GATE_REBASE_WHY="it conflicts with origin's $base in: ${unmerged:-(not known)}"
			break
		fi
		rc=0
		if git -C "$wt" diff --cached --quiet; then
			git -C "$wt" rebase --skip >/dev/null 2>&1 || rc=$?
		else
			GIT_EDITOR=true git -C "$wt" rebase --continue >/dev/null 2>&1 || rc=$?
		fi
		if [[ $rc -ne 0 && ! -d "$(git -C "$wt" rev-parse --git-path rebase-merge)" ]]; then
			GATE_REBASE_WHY="git could not finish the rebase"
			break
		fi
	done
	if [[ -z "$GATE_REBASE_WHY" ]]; then
		GATE_REBASED=$(git -C "$wt" rev-parse HEAD)
	fi
	git worktree remove --force "$wt" >/dev/null 2>&1 || rm -rf "$wt"
	git worktree prune >/dev/null 2>&1 || true
	[[ -n "$GATE_REBASED" ]] || return 1

	# The branch follows. Checked out here, the files follow with it, and a
	# file changed and not committed stays as it is; that is refused only when
	# origin's base changed the same file. Not checked out, the ref alone
	# moves, and only if the branch is still where the rebase started.
	if [[ "$(git branch --show-current)" == "$branch" ]]; then
		if ! git reset --quiet --keep "$GATE_REBASED" 2>/dev/null; then
			GATE_REBASE_WHY="files changed here and not committed were changed in origin's $base too: commit them or put them aside (for tracker data: scripts/tracker reconcile), then run auto-pr again"
			GATE_REBASED=""
			return 1
		fi
	elif ! git update-ref "refs/heads/$branch" "$GATE_REBASED" "$old" 2>/dev/null; then
		GATE_REBASE_WHY="the branch moved while it was being rebased"
		GATE_REBASED=""
		return 1
	fi
	return 0
}

# ------------------------------------------------------------------
# _autopr_gate_wait BRANCH TIP IGNORE_ID DEADLINE POLL
#   Wait for the worker's result about TIP. IGNORE_ID is the result ref's id
#   that was there before this tip was asked about ("" for none): that one is
#   old news. Returns 0 with GATE_STATE, GATE_TIP, GATE_DETAIL and
#   GATE_RESULT_ID set; 2 when the deadline (an epoch second) passes first;
#   3 when there is no new word and origin's branch is no longer at TIP, so
#   the worker will never give one (GATE_DETAIL says where the branch is).
#   A result that could not be fetched is looked for again: it is never
#   passed over, and never taken for a branch somebody moved.
#   Time the worker holds TIP back is added to the deadline, and to
#   GATE_HELD_S for the caller, whose deadline it is.
# _autopr_gate_read_waiting BRANCH TIP
#   Sets GATE_WAITING to why the worker holds TIP back, "" when it does not.
# ------------------------------------------------------------------
_autopr_gate_read_waiting() {
	GATE_WAITING=""
	git_net fetch --quiet origin "+refs/waiting/worker:$AUTOPR_GATE_WAITING_REF" 2>/dev/null || return 0
	# The branch is a key as it stands: json_field would split it at a dot.
	GATE_WAITING=$(git cat-file blob "$AUTOPR_GATE_WAITING_REF" 2>/dev/null | python3 -c '
import json, sys
held = json.load(sys.stdin).get(sys.argv[1]) or {}
print(" ".join(str(held.get("why", "")).split()) if held.get("tip") == sys.argv[2] else "")
' "$1" "$2" 2>/dev/null) || GATE_WAITING=""
}

_autopr_gate_wait() {
	local branch="$1" tip="$2" ignore_id="$3" deadline="$4" poll="$5"
	local id="" at="" now last silent=0 waiting_id="" seen_waiting_id="" said=""
	local max_held="${AUTOPR_GATE_MAX_HELD:-10800}"
	GATE_RESULT_ID=""
	GATE_WAITING=""
	last=$(date +%s)
	while true; do
		if _autopr_gate_ls "refs/results/heads/$branch" "refs/heads/$branch" "refs/waiting/worker"; then
			silent=0
			id=$(_autopr_gate_ls_id "refs/results/heads/$branch")
			at=$(_autopr_gate_ls_id "refs/heads/$branch")
			if [[ -n "$id" && "$id" != "$ignore_id" ]]; then
				# A word not seen before. One that cannot be read just now is
				# looked for again, whatever the branch has become meanwhile:
				# it may be the word about this very commit.
				if _autopr_gate_read_result "$branch"; then
					if [[ "$GATE_TIP" == "$tip" ]]; then
						GATE_RESULT_ID="$id"
						echo ""
						return 0
					fi
					ignore_id="$id"
				fi
			elif [[ "$at" != "$tip" ]]; then
				GATE_STATE=""
				GATE_DETAIL="origin's $branch is ${at:+now at ${at:0:8}}${at:-gone}"
				echo ""
				return 3
			fi
			waiting_id=$(_autopr_gate_ls_id "refs/waiting/worker")
			if [[ "$waiting_id" != "$seen_waiting_id" ]]; then
				seen_waiting_id="$waiting_id"
				_autopr_gate_read_waiting "$branch" "$tip"
				if [[ "$GATE_WAITING" != "$said" ]]; then
					said="$GATE_WAITING"
					echo ""
					if [[ -n "$said" ]]; then
						echo "⏸️  The worker holds it back: $said. It starts by itself."
					else
						echo "▶️  The worker no longer holds it back."
					fi
				fi
			fi
		else
			silent=$((silent + 1))
			if [[ $silent -eq 3 ]]; then
				echo ""
				echo "   origin is not answering ($GIT_NET_WHY); still trying"
			fi
		fi
		now=$(date +%s)
		if [[ -n "$GATE_WAITING" && $GATE_HELD_S -lt $max_held ]]; then
			GATE_HELD_S=$((GATE_HELD_S + now - last))
			deadline=$((deadline + now - last))
		fi
		last=$now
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
# _autopr_gate_pushes_to_github
#   Whether the remote `github` PUSHES to GitHub. A remote can name one
#   address to fetch from and another to push to, and the token goes where
#   the push goes: the one-forge rule is asked of that address too.
# ------------------------------------------------------------------
_autopr_gate_pushes_to_github() {
	local push_url
	push_url=$(git remote get-url --push github 2>/dev/null || true)
	detect_forge_backend "${push_url:-<none>}" >/dev/null 2>&1
}

# ------------------------------------------------------------------
# _autopr_gate_github_git GIT-ARGS...
#   A git command that pushes to GitHub with the token; refused (status 1,
#   nothing run) when the remote does not push to GitHub. Bounded like every
#   look at a remote (git_net): a GitHub that does not answer must not hold
#   the run past its deadline. The credential helper is the one
#   lib/secret-args.sh documents (git_with_token): it names the two
#   variables and holds neither value.
# ------------------------------------------------------------------
_autopr_gate_github_git() {
	_autopr_gate_pushes_to_github || return 1
	resolve_forge_token
	# shellcheck disable=SC2016
	HG_GIT_CRED_USER="${HG_GITHUB_USER:-x-access-token}" HG_GIT_CRED_TOKEN="${FORGE_TOKEN:-}" \
		git_net -c credential.helper='!f() { echo "username=$HG_GIT_CRED_USER"; echo "password=$HG_GIT_CRED_TOKEN"; }; f' "$@"
}

# ------------------------------------------------------------------
# _autopr_gate_github_push BRANCH TIP
#   Put TIP on GitHub under the branch's name. Rule 3: a branch that is
#   there already is replaced only when it is still at the tip this checkout
#   last put there; one this checkout never put there must not exist.
#   Returns 1 when nothing was pushed.
# ------------------------------------------------------------------
_autopr_gate_github_push() {
	local branch="$1" tip="$2" last
	if ! _autopr_gate_pushes_to_github; then
		echo "   (the remote 'github' pushes to an address that is not GitHub's: nothing is sent there)"
		return 1
	fi
	last=$(_autopr_gate_noted AUTOPR_GATE_ON_GITHUB "$branch")
	if [[ "$last" == "$tip" ]]; then
		return 0
	fi
	if ! _autopr_gate_github_git push --quiet "--force-with-lease=refs/heads/$branch:$last" \
		github "$tip:refs/heads/$branch" 2>/dev/null; then
		echo "   (GitHub could not be reached, or has a branch $branch this checkout did not put there)"
		return 1
	fi
	_autopr_gate_note AUTOPR_GATE_ON_GITHUB "$branch" "$tip"
	return 0
}

# ------------------------------------------------------------------
# _autopr_gate_open_on_github BRANCH TIP BASE TITLE BODY DRAFT
#   Push the tip to GitHub under the branch's name and have a pull request
#   open for it there. An open one is reused only when its head is this very
#   commit: the lookup matches a branch name by its beginning, and another
#   branch's pull request is not this change. DRAFT is "true" for a pull
#   request that is only to be read. Sets GATE_PR_NUM. Returns 1 when GitHub
#   could not be reached or has no credential here; the caller says what to
#   do then.
# ------------------------------------------------------------------
_autopr_gate_open_on_github() {
	local branch="$1" tip="$2" base="$3" title="$4" body="$5" draft="$6"
	GATE_PR_NUM=""
	resolve_forge_token
	if [[ -z "${FORGE_TOKEN:-}" ]]; then
		echo "   (no GitHub credential here: HG_GITHUB_TOKEN is not set)"
		return 1
	fi
	_autopr_gate_github_push "$branch" "$tip" || return 1
	if find_open_pr "branch" "$branch" && [[ "$FOUND_PR_SHA" == "$tip" ]]; then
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
	return 0
}

# ------------------------------------------------------------------
# _autopr_gate_sweep
#   Remove from GitHub the branches earlier runs put there, each once
#   GitHub's dev holds its commit: the pull request shows as merged by then,
#   and a branch removed sooner would close it unmerged. Rule 3: the removal
#   holds only while the branch is still at the tip noted. Best-effort and
#   bounded. A branch stays on the list until it is removed, or is seen to
#   be gone or at another commit (then it is no longer this checkout's).
# ------------------------------------------------------------------
_autopr_gate_sweep() {
	local list="$REPO_ROOT/.git/AUTOPR_GATE_ON_GITHUB" keep branch tip there
	[[ -s "$list" ]] || return 0
	git_net fetch --quiet github dev 2>/dev/null || return 0
	there=$(git rev-parse --verify --quiet FETCH_HEAD) || return 0
	keep=$(mktemp)
	while read -r branch tip; do
		[[ -n "$branch" && -n "$tip" ]] || continue
		if ! git merge-base --is-ancestor "$tip" "$there" 2>/dev/null; then
			echo "$branch $tip" >>"$keep"
		elif _autopr_gate_github_git push --quiet "--force-with-lease=refs/heads/$branch:$tip" \
			github ":refs/heads/$branch" 2>/dev/null; then
			:
		elif git_net ls-remote github "refs/heads/$branch" 2>/dev/null | grep -q "^$tip"; then
			echo "$branch $tip" >>"$keep"
		fi
	done < <(awk '{ last[$1] = $2 } END { for (b in last) print b, last[b] }' "$list")
	mv "$keep" "$list"
	return 0
}

# ------------------------------------------------------------------
# _autopr_gate_withdraw_from_github BRANCH
#   The change was withdrawn at origin. The branch this checkout put on
#   GitHub for it to be read is removed (while it is still the commit put
#   there), and its draft pull request closes with it. Best-effort.
# ------------------------------------------------------------------
_autopr_gate_withdraw_from_github() {
	local branch="$1" last
	last=$(_autopr_gate_noted AUTOPR_GATE_ON_GITHUB "$branch")
	[[ -n "$last" ]] || return 0
	if _autopr_gate_github_git push --quiet "--force-with-lease=refs/heads/$branch:$last" \
		github ":refs/heads/$branch" 2>/dev/null; then
		_autopr_gate_forget AUTOPR_GATE_ON_GITHUB "$branch"
		echo "   The branch put on GitHub for reading is removed, and its pull request closes with it."
	else
		echo "   The branch put on GitHub for reading could not be removed: close its pull request there."
	fi
}

# ------------------------------------------------------------------
# _autopr_gate_for_the_owner BRANCH TIP BASE
#   The worker holds a green change for the owner. Give the owner the change
#   to read and say how it is approved. From here the gate file is a held one.
# ------------------------------------------------------------------
_autopr_gate_for_the_owner() {
	local branch="$1" tip="$2" base="$3"
	local note="**For reading only: do not merge this pull request.** The change merges in the repository this checkout pushes to, once its owner approves it there. This pull request then shows as merged by itself."
	_autopr_gate_hold "$branch"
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
# _autopr_gate_cleanup BRANCH BASE TIP [HOW]
#   After a merge: release the gate file, bring the local base up to origin's
#   and remove the branch here and at origin, each by rule 3. The local
#   branch goes only when the commit it is at NOW is in origin's base (HOW
#   "patches": when every change it holds is, as after a merge on GitHub
#   that gave the commits new ids). origin's branch goes only while it is
#   still at TIP. The checkout is moved to the base only when it is on this
#   branch; whatever else is checked out stays.
# ------------------------------------------------------------------
_autopr_gate_cleanup() {
	local branch="$1" base="$2" tip="$3" how="${4:-commits}" current now_tip left err
	_autopr_gate_release "$branch"
	current=$(git branch --show-current)
	if [[ "$current" == "$branch" ]]; then
		err=$(mktemp)
		if ! git checkout --quiet "$base" 2>"$err" && ! git checkout --quiet --track "origin/$base" 2>>"$err"; then
			echo "⚠️  The merge is done; this checkout could not be moved to $base, and $branch is left as it is:"
			sed 's/^/      /' "$err"
			echo "   Later: git checkout $base && git pull origin $base && git branch -d $branch"
			rm -f "$err"
			return 0
		fi
		rm -f "$err"
		current="$base"
	fi
	if [[ "$current" == "$base" ]]; then
		git pull --quiet --ff-only origin "$base" 2>/dev/null ||
			echo "ℹ️  Could not pull $base from origin. Later: git pull origin $base"
	else
		git_net fetch --quiet origin "$base" 2>/dev/null || true
	fi
	now_tip=$(git rev-parse --verify --quiet "refs/heads/$branch^{commit}" || true)
	if [[ -n "$now_tip" ]]; then
		if [[ "$how" == "patches" ]]; then
			left=$(git cherry "origin/$base" "refs/heads/$branch" 2>/dev/null | grep -c '^+' || true)
		elif git merge-base --is-ancestor "$now_tip" "origin/$base" 2>/dev/null; then
			left=0
		else
			left=$(git rev-list --count "origin/$base..refs/heads/$branch" 2>/dev/null || echo "some")
		fi
		if [[ "$left" == "0" ]]; then
			# With the branch goes the record of its pushes: the name may be
			# used again, and an old push must not speak for the new branch.
			if git branch -D "$branch" >/dev/null 2>&1; then
				_autopr_gate_forget AUTOPR_GATE_PUSHED "$branch"
				_autopr_gate_forget AUTOPR_GATE_REPLACING "$branch"
			else
				echo "⚠️  Could not delete local branch $branch"
			fi
		else
			echo "⚠️  Keeping local branch $branch: $left commit(s) on it are not in origin's $base."
		fi
	fi
	GIT_TERMINAL_PROMPT=0 git push --quiet "--force-with-lease=refs/heads/$branch:$tip" \
		origin ":refs/heads/$branch" 2>/dev/null ||
		echo "ℹ️  origin's branch $branch is left: it is no longer at ${tip:0:8}, or origin did not answer."
	git_net fetch --prune origin --quiet 2>/dev/null || true
	return 0
}

# ------------------------------------------------------------------
# _autopr_gate_finish BRANCH BASE TIP STATE
#   The trunk at origin holds TIP, by the worker's word. Record the outcome,
#   then the housekeeping, which cannot change it (_autopr_post_merge).
#   Never returns.
# ------------------------------------------------------------------
_autopr_gate_finish() {
	local branch="$1" base="$2" tip="$3" state="$4"
	_autopr_state_final="$state"
	_autopr_state_merged_sha="$tip"
	echo "✅ Merged: origin's $base holds ${tip:0:8}"
	# The branch an earlier step put on GitHub for reading follows the commit
	# that merged: a pull request shows as merged only when its head is a
	# commit GitHub's dev comes to hold.
	if [[ -n "$(_autopr_gate_noted AUTOPR_GATE_ON_GITHUB "$branch")" ]]; then
		_autopr_post_merge _autopr_gate_github_push "$branch" "$tip"
	fi
	echo "---------------------------------------------------"
	echo "🧹 Cleaning up local branch..."
	_autopr_post_merge _autopr_finish_merged \
		"$TRACKER_ID" "" "$tip" _autopr_gate_cleanup "$branch" "$base" "$tip"
	exit 0
}

# ------------------------------------------------------------------
# _autopr_gate_run
#   Push, wait, and act on the worker's result, as the top of this file
#   says. Reads BRANCH, BASE_BRANCH, TITLE, DESC, TRACKER_ID and the
#   timeout; never returns.
# ------------------------------------------------------------------
_autopr_gate_run() {
	local branch="$BRANCH" base="$BASE_BRANCH"
	local limit="${CI_POLL_TIMEOUT:-${CI_TIMEOUT_SECONDS:-2400}}"
	local poll="${AUTOPR_GATE_POLL_SECONDS:-10}"
	local max_stale="${AUTOPR_GATE_MAX_STALE:-5}"
	local deadline tip now_tip remote_tip result_id ignore_id rounds=0 push_rc wait_rc told_tip="" held_before
	GATE_HELD_S=0
	deadline=$(($(date +%s) + limit))
	tip=$(git rev-parse --verify --quiet "refs/heads/$branch^{commit}")

	_autopr_gate_sweep

	while true; do
		echo "---------------------------------------------------"
		# One deadline for the whole run: a round that ends quickly does not
		# buy the next one a fresh allowance.
		if [[ $(date +%s) -ge $deadline && $rounds -gt 0 ]]; then
			echo "⏰ The run's $limit s are up after $rounds round(s) of rebasing. Not merged."
			echo "   Run auto-pr again when fewer merges are going in."
			_autopr_state_final="gate_timeout"
			exit 2
		fi
		# Rule 1: the run merges the branch as it stood when it started.
		now_tip=$(git rev-parse --verify --quiet "refs/heads/$branch^{commit}" || true)
		if [[ "$now_tip" != "$tip" ]]; then
			echo "❌ $branch moved while this run was under way (${tip:0:8} → ${now_tip:0:8}): not what it was asked to merge."
			echo "   Nothing more is pushed. Run auto-pr again to merge the branch as it is now."
			_autopr_state_final="failed_gate_branch_moved"
			exit 1
		fi
		if ! git_net fetch --quiet origin "$base"; then
			echo "❌ origin could not be reached ($GIT_NET_WHY). Nothing is queued:"
			echo "   the commits are on the local branch $branch. Run auto-pr again when origin answers."
			_autopr_state_final="failed_gate_unreachable"
			exit 1
		fi

		# The worker merges by fast-forward, so the tip must hold origin's base.
		if ! git merge-base --is-ancestor "origin/$base" "$tip"; then
			if [[ -n "$(git rev-list --merges --max-count=1 "origin/$base..$tip")" ]]; then
				echo "⚠️  origin's $base has moved, and $branch holds a merge commit, which a rebase would flatten."
				echo "   Merge origin/$base into $branch again, then re-run."
				_autopr_state_final="blocked_merge_branch_base_moved"
				exit 1
			fi
			echo "🔁 origin's $base has moved: rebasing $branch onto it"
			if ! _autopr_gate_rebase "$branch" "$base"; then
				echo "❌ $branch was not rebased onto origin's $base: $GATE_REBASE_WHY."
				_autopr_state_final="failed_gate_rebase"
				exit 1
			fi
			tip="$GATE_REBASED"
		fi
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
			if ! _autopr_gate_read_result "$branch" || [[ "$GATE_TIP" != "$tip" ]]; then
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
					# (while it is still this commit) and pushed again: that is
					# what queues it again.
					echo "📤 origin has ${tip:0:8} already (the worker said: $GATE_STATE). Asking again."
					push_rc=0
					_autopr_gate_remove "$branch" "$tip" || push_rc=$?
					if [[ $push_rc -eq 1 ]]; then
						echo "❌ origin's $branch could not be removed to be pushed again (the reason is above):"
						echo "   it is no longer the commit this run looked at. Nothing is queued."
						_autopr_state_final="gate_push_refused"
						exit 1
					elif [[ $push_rc -ne 0 ]]; then
						# With the branch still there, the push below would be no
						# push to git, nothing would be queued, and the run would
						# wait its whole time for a word that cannot come.
						echo "❌ origin could not be reached to ask again. Nothing is queued:"
						echo "   run auto-pr again when origin answers."
						_autopr_state_final="failed_gate_unreachable"
						exit 1
					fi
					remote_tip=""
					;;
				esac
			fi
		fi
		if [[ "$remote_tip" != "$tip" ]]; then
			echo "📤 Pushing ${tip:0:8} to origin as $branch"
			push_rc=0
			_autopr_gate_push "$branch" "$tip" "$remote_tip" || push_rc=$?
			case "$push_rc" in
			0) ;;
			1)
				echo "❌ ${GATE_PUSH_WHO:-origin} refused the push (its reason is above). Nothing is queued."
				_autopr_state_final="gate_push_refused"
				exit 1
				;;
			3)
				echo "❌ origin has a branch $branch at ${remote_tip:0:8} that this checkout did not push,"
				echo "   and it is not part of this one. It is not replaced. Fetch it and look, or use another name."
				_autopr_state_final="push_rejected_diverged"
				exit 1
				;;
			*)
				echo "❌ origin could not be reached for the push. Nothing is queued:"
				echo "   the commits are on the local branch $branch. Run auto-pr again when origin answers."
				_autopr_state_final="failed_gate_unreachable"
				exit 1
				;;
			esac
		fi

		echo "⏳ Waiting for origin's worker to test ${tip:0:8} (up to $((deadline - $(date +%s))) s more)"
		while true; do
			wait_rc=0
			held_before=$GATE_HELD_S
			_autopr_gate_wait "$branch" "$tip" "$ignore_id" "$deadline" "$poll" || wait_rc=$?
			deadline=$((deadline + GATE_HELD_S - held_before))
			if [[ $wait_rc -eq 3 ]]; then
				echo "❌ The worker has said nothing of ${tip:0:8}, and $GATE_DETAIL: it was moved by somebody else."
				echo "   This run's commit will not be judged. Fetch the branch and look, then run auto-pr again."
				_autopr_state_final="gate_superseded"
				exit 1
			elif [[ $wait_rc -ne 0 ]]; then
				if [[ -n "$told_tip" && "$told_tip" == "$tip" ]]; then
					echo "🏛️  Not approved in this run's time. PR_PENDING stays until the change is merged."
					echo "   After the approval: ./scripts/auto-pr --gov   (on $branch; it finishes the merge)"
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
		merged)
			_autopr_gate_finish "$branch" "$base" "$tip" "merged"
			;;
		already-merged)
			# The trunk came to hold these commits between this run's look
			# at it and the worker's: they are there, and not by this push.
			_autopr_gate_finish "$branch" "$base" "$tip" "already_merged"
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
			# A pull request is merged on GitHub with whatever its branch holds.
			# While origin is ahead of GitHub that is more than this change, and
			# merged there it would come back to origin under new commit ids.
			if ! git_net fetch --quiet github "$base" 2>/dev/null ||
				! git merge-base --is-ancestor "origin/$base" FETCH_HEAD 2>/dev/null; then
				echo "❌ GitHub's $base does not hold everything origin's does yet (or GitHub did not answer)."
				echo "   A pull request opened now would carry commits that are not this change."
				echo "   Run auto-pr again once GitHub has what origin has."
				_autopr_state_final="failed_gate_fallback"
				exit 1
			fi
			if _autopr_gate_open_on_github "$branch" "$tip" "$base" "$TITLE" "$DESC" "false"; then
				_autopr_gate_hold "$branch"
				_autopr_state_pr_num="$GATE_PR_NUM"
				_autopr_state_pr_url="$(pr_web_url "$GATE_PR_NUM")"
				echo "   Opened for the server to test and the owner to merge on GitHub: $_autopr_state_pr_url"
				echo "   It reaches origin's $base when the merge is brought there."
				echo "   Then: ./scripts/auto-pr gov-cleanup $GATE_PR_NUM"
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
}

# ------------------------------------------------------------------
# _autopr_gate_gov_cleanup WHAT
#   `auto-pr gov-cleanup` in a checkout that merges through origin. WHAT is
#   one of two things, and each needs its own proof that the change merged:
#
#   a branch name   a change the owner approved at origin. Proof: origin's
#                   dev holds the branch's commit AND it got there as this
#                   branch (_autopr_gate_went_through). Ancestry alone would
#                   let any branch that is in dev (dev itself, main) be
#                   "cleaned up" and the gate file go with it.
#   a number        a pull request merged on GitHub (a pipeline change).
#                   Proof: GitHub says it is merged, AND origin's dev holds
#                   every change of the local branch (the merge there may
#                   have given the commits new ids, so changes are compared,
#                   not ids). Until the merge is brought to origin the
#                   answer is "not yet".
#
#   Until then the gate file stays (the caller, gov_cleanup, sees to that),
#   and it is released only if it is about this change. Two endings release
#   it with no merge, because the change then waits for nobody: the pull
#   request was closed on GitHub without a merge (`closed_unmerged`), and
#   origin no longer has the branch (`gov_withdrawn`: the way to give a held
#   change up is to delete its branch at origin). Both exit 1 and leave the
#   local branch. Never returns.
# ------------------------------------------------------------------
_autopr_gate_gov_cleanup() {
	local what="$1" branch="" tip="" left="" merged=""
	git_net fetch --quiet origin dev 2>/dev/null || true

	if [[ "$what" =~ ^[0-9]+$ ]]; then
		detect_api_base
		_autopr_state_pr_num="$what"
		if ! api_get "$API_BASE/pulls/$what"; then
			echo "❌ Failed to fetch PR #$what (HTTP $API_HTTP_CODE)"
			_autopr_state_final="failed_pr_lookup"
			exit 1
		fi
		branch=$(echo "$API_RESPONSE" | json_field "head.ref")
		merged=$(echo "$API_RESPONSE" | json_field "merged")
		if [[ -z "$branch" ]]; then
			echo "❌ GitHub's answer for PR #$what names no branch."
			_autopr_state_final="failed_pr_lookup"
			exit 1
		fi
		if [[ "$merged" != "true" && "$merged" != "True" ]]; then
			if [[ "$(echo "$API_RESPONSE" | json_field "state")" == "closed" ]]; then
				echo "❌ PR #$what was closed on GitHub without being merged: it waits for nobody any more."
				echo "   The branch $branch is left as it is, here and at origin."
				_autopr_state_final="closed_unmerged"
				_autopr_gate_release "$branch" "$what"
				exit 1
			fi
			echo "❌ PR #$what is not merged on GitHub yet. Merge it there first, then run this again."
			_autopr_state_final="failed_not_merged"
			exit 1
		fi
		tip=$(git rev-parse --verify --quiet "refs/heads/$branch^{commit}" || true)
		if [[ -z "$tip" ]]; then
			echo "✅ PR #$what is merged on GitHub, and there is no local branch $branch left to clean up."
			_autopr_state_final="merged"
			_autopr_gate_release "$branch" "$what"
			exit 0
		fi
		left=$(git cherry origin/dev "refs/heads/$branch" 2>/dev/null | grep -c '^+' || true)
		if [[ "$left" != "0" ]]; then
			echo "❌ PR #$what is merged on GitHub, and origin's dev does not hold it yet ($left commit(s) of $branch)."
			echo "   It reaches origin when the merge is brought there; run this again then."
			_autopr_state_final="failed_not_merged"
			exit 1
		fi
		echo "✅ PR #$what is merged on GitHub and origin's dev holds its changes."
		_autopr_state_final="merged"
		_autopr_post_merge _autopr_gate_cleanup "$branch" "dev" "$tip" "patches"
		echo "✅ Done. Ready for next auto-pr."
		exit 0
	fi

	branch="$what"
	tip=$(git rev-parse --verify --quiet "refs/heads/$branch^{commit}" || true)
	if [[ -z "$tip" ]]; then
		echo "❌ There is no local branch '$branch' to clean up."
		_autopr_state_final="failed_gate_no_branch"
		exit 1
	fi
	if ! git merge-base --is-ancestor "$tip" origin/dev 2>/dev/null; then
		# Withdrawn: origin answered, and has no such branch. Nothing is held
		# there for anybody, so nothing waits. (An origin that did not answer
		# is not an origin without the branch.)
		if _autopr_gate_ls "refs/heads/$branch" && [[ -z "$(_autopr_gate_ls_id "refs/heads/$branch")" ]]; then
			if [[ -n "$(_autopr_gate_noted AUTOPR_GATE_REPLACING "$branch")" ]]; then
				# This checkout removed it itself, to put a new commit in its
				# place, and did not get to. That is not a change given up.
				echo "❌ origin has no branch $branch because a replace by this checkout was not finished."
				echo "   Run ./scripts/auto-pr on $branch again: it pushes the branch. (To give the change"
				echo "   up instead: that, then git push origin --delete $branch, then this command.)"
				_autopr_state_final="failed_not_merged"
				exit 1
			fi
			echo "❌ origin has no branch $branch any more, and its dev does not hold ${tip:0:8}:"
			echo "   the change was withdrawn and waits for nobody. The local branch is left as it is."
			_autopr_state_final="gov_withdrawn"
			_autopr_gate_withdraw_from_github "$branch"
			_autopr_gate_release "$branch"
			exit 1
		fi
		echo "❌ origin's dev does not hold ${tip:0:8} of $branch yet."
		echo "   Approved at origin: run ./scripts/auto-pr --gov on $branch, which finishes the merge."
		echo "   Not to be merged after all: git push origin --delete $branch, then run this again."
		_autopr_state_final="failed_not_merged"
		exit 1
	fi
	if ! _autopr_gate_went_through "$branch" "$tip"; then
		echo "❌ origin's dev holds ${tip:0:8}, and nothing says it got there as the branch $branch"
		echo "   (no push of it recorded here, no word of the worker's at origin):"
		echo "   this command cleans up after a merge it can see. Nothing was removed."
		_autopr_state_final="failed_not_merged"
		exit 1
	fi
	echo "✅ origin's dev holds ${tip:0:8}, merged as $branch."
	_autopr_state_final="merged"
	_autopr_state_merged_sha="$tip"
	_autopr_post_merge _autopr_gate_cleanup "$branch" "dev" "$tip"
	echo "✅ Done. Ready for next auto-pr."
	exit 0
}
