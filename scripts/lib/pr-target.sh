#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# pr-target.sh: what the branch a pull request merges INTO allows.
#
# Sourced by scripts/auto-pr (through lib/forgejo-api.sh) and scripts/smart-test.
# Pure functions: each answers one question about a target branch or about the
# branch being pushed, from git and from the CI workflow file, and changes
# nothing.
#
# WHY IT EXISTS. The pull-request tooling grew up on one flow: a short, linear
# branch that merges into dev. Several of its steps are only right for that
# flow, and each used to run whatever the target was:
#
#   - the test manifest's baseline was the target's name read as a LOCAL ref,
#     so a local copy of the target that was behind the remote gave a manifest
#     computed against a commit the pull request does not merge into;
#   - a branch was rebased onto a target that moved, and pushed by force, which
#     flattens a branch whose content is a merge commit;
#   - a target the CI workflow does not build has no status, ever, and the
#     missing status was read as a hung run: the pull request was closed,
#     reopened and re-pushed, up to four times;
#   - the run merged the pull request itself.
#
# The rule here: a step that is right only for the trunk flow asks one of
# these functions first. For dev and main every answer is what the old code
# assumed, so that flow does not change.
#
# TRUNK. dev and main: the branches CI builds, the scheduled suite judges and
# auto-pr merges into. Any other target is someone's long-lived branch: auto-pr
# pushes, opens the pull request, reports CI when there is one, and stops. It
# never merges, rebases, closes or re-pushes there.

# The branch name in $1 without a remote or ref prefix.
#   origin/dev -> dev      refs/heads/a/b -> a/b      a/b -> a/b
pr_target_name() {
	local name="$1"
	name="${name#refs/remotes/origin/}"
	name="${name#refs/heads/}"
	name="${name#origin/}"
	printf '%s\n' "$name"
}

# The ref to diff against for a pull request into $1: origin/<name> when the
# remote-tracking ref exists, else $1 as given (a repository with no such
# remote branch: a test fixture, or a caller that named a local ref on
# purpose). Never the local branch of the same name when the remote one
# exists: the pull request merges into the remote branch, and a local copy
# can be any number of commits behind it.
pr_target_remote_ref() {
	local given="$1" name
	name="$(pr_target_name "$given")"
	if git rev-parse --quiet --verify "refs/remotes/origin/$name^{commit}" >/dev/null 2>&1; then
		printf 'origin/%s\n' "$name"
	else
		printf '%s\n' "$given"
	fi
}

# 0 when $1 names dev or main.
pr_target_is_trunk() {
	case "$(pr_target_name "$1")" in
	dev | main) return 0 ;;
	*) return 1 ;;
	esac
}

# 0 when the CI workflow in $2 builds pull requests into $1, 1 when it does
# not. A workflow that is missing or cannot be read answers 0: "not known" must
# not turn a CI wait into "there is no CI".
#
# Read from the workflow's top-level `when:` block, the same list Woodpecker
# filters on. An entry applies to pull requests when its `event:` names
# pull_request or it has no `event:`. The target is built when an applying
# entry has no `branch:` or one of its patterns matches (shell globs, as
# Woodpecker's are). A `when:` with no entries builds everything.
pr_target_ci_built() {
	local name workflow="${2:-.woodpecker/woodpecker.yml}"
	name="$(pr_target_name "$1")"
	[[ -r "$workflow" ]] || return 0
	python3 - "$name" "$workflow" <<'PY'
import fnmatch
import re
import sys

name, path = sys.argv[1], sys.argv[2]
try:
    lines = open(path, encoding="utf-8").read().splitlines()
except OSError:
    sys.exit(0)


def values(text):
    """The scalars of an inline `[a, b]` list or a single scalar."""
    text = text.split(" #")[0].strip()
    if text.startswith("["):
        text = text.strip("[]")
        return [v.strip().strip("'\"") for v in text.split(",") if v.strip()]
    return [text.strip("'\"")] if text else []


# The top-level `when:` block: from the line `when:` to the next line that
# starts in column 0 with a key.
block, inside = [], False
for line in lines:
    if re.match(r"when:\s*(#.*)?$", line):
        inside = True
        continue
    if inside:
        if line and not line[0].isspace() and not line.startswith("#"):
            break
        block.append(line)
if not inside:
    sys.exit(0)  # no filter: every pull request is built

entries, current, key = [], None, None
for line in block:
    stripped = line.strip()
    if not stripped or stripped.startswith("#"):
        continue
    if stripped.startswith("- ") and re.match(r"\s*- \w+:", line):
        current = {}
        entries.append(current)
        stripped = stripped[2:]
    if current is None:
        continue
    m = re.match(r"(\w+):\s*(.*)$", stripped)
    if m:
        key = m.group(1)
        current[key] = values(m.group(2))
    elif stripped.startswith("- ") and key:
        current[key].extend(values(stripped[2:]))
if not entries:
    sys.exit(0)

for entry in entries:
    events = entry.get("event")
    if events and "pull_request" not in events:
        continue
    branches = entry.get("branch")
    if not branches or any(fnmatch.fnmatchcase(name, pat) for pat in branches):
        sys.exit(0)
sys.exit(1)
PY
}

# 0 when the commits of $2 (default HEAD) that are not in $1 include a merge
# commit. Rebasing such a branch replays both sides of the merge as single
# commits: the merge is gone and its conflict resolutions with it.
pr_branch_has_merges() {
	local base="$1" head="${2:-HEAD}" count
	count=$(git rev-list --merges --count "$base..$head" 2>/dev/null) || return 1
	[[ "${count:-0}" -gt 0 ]]
}
