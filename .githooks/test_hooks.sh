#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later

# WI-gokuv: the hooks test the recovery-suppression LOCK, not the file. A helper
# that HOLDS the lock for the duration of one command, the way auto-pr and
# do_sync hold it for a run. `flock -x <fd>` in a subshell that keeps the fd open
# is the whole mechanism; when the subshell exits the OS drops it, which is the
# property the conversion exists for.
with_recover_lock_held() {
  local marker="$1"; shift
  (
    exec 9>"$marker"
    flock -x 9 || exit 1
    printf 'pid=%s started=%s holder=test\n' "$$" "$(date +%s)" >"$marker"
    "$@"
  )
}

# SPDX-License-Identifier: AGPL-3.0-or-later
set -u

# ==============================================================================
# TEST SUITE FOR HYPERGUMBO commit-msg HOOK
# ==============================================================================

# 0. Locate the real hook we're testing
# ------------------------------------------------------------------------------
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REAL_HOOK="$SCRIPT_DIR/commit-msg"

if [[ ! -f "$REAL_HOOK" ]]; then
  echo "❌ ERROR: Cannot find commit-msg hook at $REAL_HOOK" >&2
  exit 1
fi

echo "🔍 Testing hook: $REAL_HOOK"

# 1. Setup Sandbox
# ------------------------------------------------------------------------------
TEST_DIR="$(mktemp -d -t hypergumbo-test.XXXXXX)"
HOOKS_DIR="$TEST_DIR/.githooks"
mkdir -p "$HOOKS_DIR"

cleanup() {
  rm -rf "$TEST_DIR"
}
trap cleanup EXIT

echo "📂 Initialized test sandbox at: $TEST_DIR"

# 2. Populate Configuration Files
# ------------------------------------------------------------------------------

# Added "Stable" to test word boundary behavior
cat > "$HOOKS_DIR/brand-patterns.txt" <<EOF
Claude
Gemini
GPT
Stable
cs:o1
EOF

FERRET_PHRASE="a ferret riding a surface of holographic panels in a mossy Shoney's atrium with a dynasty of pigeons made of pumpernickel crumbs"
cat > "$HOOKS_DIR/absurd-phrases.txt" <<EOF
$FERRET_PHRASE
EOF

FERRET_SLUG=$(echo "$FERRET_PHRASE" | tr '[:upper:]' '[:lower:]' | tr -cs 'a-z0-9' '-' | sed 's/^-//;s/-$//')
BAD_EMAIL="${FERRET_SLUG}@racialcapitalism.isbad"

# 3. Install the Hook script - COPY THE REAL ONE!
# ------------------------------------------------------------------------------
COMMIT_MSG_HOOK="$HOOKS_DIR/commit-msg"
cp "$REAL_HOOK" "$COMMIT_MSG_HOOK"
chmod +x "$COMMIT_MSG_HOOK"

# The hook sources brand-scrub.sh from beside itself, so the sandbox needs it
# too. The sandbox is deliberately bare -- no repo, no git dir -- which is why
# the library resolves by $hook_dir rather than by repo root.
cp "$SCRIPT_DIR/brand-scrub.sh" "$HOOKS_DIR/brand-scrub.sh"

echo "📋 Copied real hook to sandbox"

# 4. Helpers for Testing
# ------------------------------------------------------------------------------
PASS_COUNT=0
FAIL_COUNT=0

run_test() {
  local test_name="$1"
  local input_msg="$2"
  local expected_msg="$3"

  local msg_file_path="$TEST_DIR/COMMIT_EDITMSG"
  printf '%s' "$input_msg" > "$msg_file_path"

  echo "--------------------------------------------------------"
  echo "TEST: $test_name"

  if ! "$COMMIT_MSG_HOOK" "$msg_file_path" 2>/dev/null; then
    echo "❌ CRASH: Hook exited with error."
    ((FAIL_COUNT++))
    return 1
  fi

  local actual_msg
  actual_msg=$(cat "$msg_file_path")

  if [[ "$actual_msg" == "$expected_msg" ]]; then
    echo "✅ PASS"
    ((PASS_COUNT++))
  else
    echo "❌ FAIL"
    echo "--- Expected ---"
    echo "$expected_msg" | cat -A | sed 's/^/  /'
    echo "--- Actual ---"
    echo "$actual_msg" | cat -A | sed 's/^/  /'
    ((FAIL_COUNT++))
    return 1
  fi
}

# 5. Define Basic Text Blocks (Shared)
# ------------------------------------------------------------------------------
read -r -d '' BODY <<'EOF' || true
test: enforce 100% coverage in CI and add missing tests

CI was running pytest without coverage enforcement, allowing the codebase
to ship at 68% coverage despite the 100% requirement in AGENTS.md. This
adds --cov=src --cov-fail-under=100 to CI and the unit tests needed to
achieve full coverage.
EOF

DIRTY_LINE="🤖 Generated with [Claude Code](https://claude.com/claude-code)"
SIGNER="Signed-off-by: jgstern-agent <josh-agent@iterabloom.com>"

# 6. Execute Scenarios
# ------------------------------------------------------------------------------

# SCENARIO 1: "Claude Opus 4.5"
INPUT_1="${BODY}

${DIRTY_LINE}

Co-Authored-By: Claude Opus 4.5 <noreply@anthropic.com>
${SIGNER}
"

EXPECTED_1="${BODY}

Co-Authored-By: ${FERRET_PHRASE} <${BAD_EMAIL}>
${SIGNER}"

run_test "Scenario 1: Claude Opus (Nuclear Replacement)" "$INPUT_1" "$EXPECTED_1"

# SCENARIO 2: "Tom Morello"
INPUT_2="${BODY}

${DIRTY_LINE}

Co-Authored-By: Tom Morello <tmorello@anthropic.com>
${SIGNER}
"

EXPECTED_2="${BODY}

Co-Authored-By: Tom Morello <tmorello@anthropic.com>
${SIGNER}"

run_test "Scenario 2: Tom Morello (Identity Preserved)" "$INPUT_2" "$EXPECTED_2"


# SCENARIO 3: "Claude Shannon"
INPUT_3="${BODY}

Co-Authored-By: Claude Shannon <cshannon@anthropic.com>
${SIGNER}
"

EXPECTED_3="${BODY}

Co-Authored-By: ${FERRET_PHRASE} <${BAD_EMAIL}>
${SIGNER}"

run_test "Scenario 3: Claude Shannon (Prof Shannon Unluckily Wiped)" "$INPUT_3" "$EXPECTED_3"

# SCENARIO 4: DCO Check
echo "--------------------------------------------------------"
echo "TEST: Scenario 4: DCO Check (Expecting Failure)"
echo "Update readme" > "$TEST_DIR/COMMIT_EDITMSG"

if ! "$COMMIT_MSG_HOOK" "$TEST_DIR/COMMIT_EDITMSG" >/dev/null 2>&1; then
    echo "✅ PASS (Hook blocked commit w/o signature)"
    ((PASS_COUNT++))
else
    echo "❌ FAIL (Hook allowed commit w/o signature)"
    ((FAIL_COUNT++))
fi

# SCENARIO 5: Word Boundary - technical terms preserved
# "stable_id" should NOT be replaced even though "Stable" is a brand pattern
INPUT_5="feat: compute stable_id for Python symbols

Signed-off-by: Developer <dev@example.com>
"

EXPECTED_5="feat: compute stable_id for Python symbols

Signed-off-by: Developer <dev@example.com>"

run_test "Scenario 5: stable_id (Word Boundary Preserved)" "$INPUT_5" "$EXPECTED_5"

# SCENARIO 6: Word Boundary - standalone brand SHOULD be replaced
# "Stable Diffusion" should be replaced because "Stable" is a whole word
INPUT_6="feat: add Stable Diffusion integration

Signed-off-by: Developer <dev@example.com>
"

# Note: The expected output depends on the phrase picker, but the key thing is
# that "Stable" gets replaced. We'll check that "Stable" is NOT in the output.
echo "--------------------------------------------------------"
echo "TEST: Scenario 6: Stable Diffusion (Whole Word Replaced)"
printf '%s' "$INPUT_6" > "$TEST_DIR/COMMIT_EDITMSG"

if ! "$COMMIT_MSG_HOOK" "$TEST_DIR/COMMIT_EDITMSG" 2>/dev/null; then
    echo "❌ CRASH: Hook exited with error."
    ((FAIL_COUNT++))
else
    actual_msg=$(cat "$TEST_DIR/COMMIT_EDITMSG")
    # Check that "Stable" (case-insensitive) is no longer present
    if echo "$actual_msg" | grep -qi "Stable"; then
        echo "❌ FAIL (Stable was NOT replaced)"
        echo "--- Actual ---"
        echo "$actual_msg" | cat -A | sed 's/^/  /'
        ((FAIL_COUNT++))
    else
        echo "✅ PASS (Stable was correctly replaced)"
        ((PASS_COUNT++))
    fi
fi

# SCENARIO 7: Word Boundary - prefix/suffix should be preserved
# "unstable" should NOT be replaced even though it contains "stable"
INPUT_7="fix: handle unstable network connections

Signed-off-by: Developer <dev@example.com>
"

EXPECTED_7="fix: handle unstable network connections

Signed-off-by: Developer <dev@example.com>"

run_test "Scenario 7: unstable (Prefix Preserved)" "$INPUT_7" "$EXPECTED_7"

# ------------------------------------------------------------------------------
# Scenarios 8-12: a brand in a trailer KEY, and the body scan window.
#
# The key used to pass through untouched -- only the VALUE was tested, and
# "${key}${ws}${val}" put the key back verbatim. The scrub removed the half that
# IMPLIES a vendor (the hostname) and kept the half that NAMES one.
# ------------------------------------------------------------------------------

INPUT_8="fix: a thing

Body line.

Claude-Session: https://claude.ai/code/session_01ABC
Signed-off-by: Jane Doe <jane@example.com>"
EXPECTED_8="fix: a thing

Body line.

Racial-Capitalism-Is-Bad: $FERRET_PHRASE
Signed-off-by: Jane Doe <jane@example.com>"
run_test "Scenario 8: branded trailer KEY is replaced" "$INPUT_8" "$EXPECTED_8"

# Pins a deliberate policy choice, not an incidental behaviour: a vendor-named
# key means the WHOLE trailer is vendor provenance, so the value goes too even
# when it carries no brand of its own. Without this, a scrubbed key over an
# intact value would still publish the session id the key pointed at.
INPUT_9="fix: a thing

Body line.

Claude-Session: 12345-plain-identifier
Signed-off-by: Jane Doe <jane@example.com>"
EXPECTED_9="fix: a thing

Body line.

Racial-Capitalism-Is-Bad: $FERRET_PHRASE
Signed-off-by: Jane Doe <jane@example.com>"
run_test "Scenario 9: branded KEY forces a CLEAN value to be replaced too" "$INPUT_9" "$EXPECTED_9"

# git-semantic keys are never renamed: interpret-trailers, %(trailers:key=...)
# and DCO validation all key off the exact token.
INPUT_10="fix: a thing

Body line.

Signed-off-by: Jane Doe <jane@example.com>"
EXPECTED_10="fix: a thing

Body line.

Signed-off-by: Jane Doe <jane@example.com>"
run_test "Scenario 10: Signed-off-by survives verbatim" "$INPUT_10" "$EXPECTED_10"

# The allowlist is matched case-insensitively via nocasematch, set ~100 lines
# earlier in the hook. This history carries BOTH spellings of the key, so the
# capitalised one is the discriminating case: with nocasematch off it would fall
# through to the wildcard arm and be renamed.
INPUT_11="fix: a thing

Body line.

Co-Authored-By: Claude <noreply@anthropic.com>
Signed-off-by: Jane Doe <jane@example.com>"
EXPECTED_11="fix: a thing

Body line.

Co-Authored-By: $FERRET_PHRASE <$BAD_EMAIL>
Signed-off-by: Jane Doe <jane@example.com>"
run_test "Scenario 11: Co-Authored-By key survives, value is scrubbed" "$INPUT_11" "$EXPECTED_11"

# Idempotence. `git commit --amend` re-runs commit-msg over already-scrubbed
# text, so the rewrite must be a fixed point. The whole design rests on
# "Racial-Capitalism-Is-Bad" not matching brand_re -- an invariant that spans
# two files, so a future brand-patterns.txt edit could break it silently.
echo "--------------------------------------------------------"
echo "TEST: Scenario 12: rewrite is idempotent under --amend"
IDEM_FILE="$TEST_DIR/COMMIT_EDITMSG_IDEM"
printf '%s' "$INPUT_8" > "$IDEM_FILE"
"$COMMIT_MSG_HOOK" "$IDEM_FILE" 2>/dev/null
IDEM_PASS1="$(cat "$IDEM_FILE")"
"$COMMIT_MSG_HOOK" "$IDEM_FILE" 2>/dev/null
IDEM_PASS2="$(cat "$IDEM_FILE")"
if [[ "$IDEM_PASS1" == "$IDEM_PASS2" ]]; then
  echo "✅ PASS"
  ((PASS_COUNT++))
else
  echo "❌ FAIL: second pass changed the message"
  printf 'pass1:\n%s\npass2:\n%s\n' "$IDEM_PASS1" "$IDEM_PASS2"
  ((FAIL_COUNT++))
fi

# The body scan window. A body hit DELETES THE WHOLE LINE with no marker, so a
# false positive is silent and unrecoverable -- and the pattern list contains
# ordinary English words. `Stable` stands in here for the real-world case:
# `falcon` is a web framework this project SUPPORTS (it ships falcon.yaml), so
# an ordinary commit about the falcon analyzer lost a body line.
#
# Vendor self-attribution clusters at the subject and the trailers, both of
# which are scanned unconditionally by their own passes. The window narrows only
# the body sweep. Window=1 here so the fixture stays short; the shipped default
# is 10.
echo "--------------------------------------------------------"
echo "TEST: Scenario 13: body scan window spares the middle, scans both ends"
WIN_FILE="$TEST_DIR/COMMIT_EDITMSG_WIN"
printf 'fix: a thing\n\nStable at the top.\nordinary prose\nStable in the middle.\nordinary prose\nStable at the bottom.\n\nSigned-off-by: J <j@e.com>\n' > "$WIN_FILE"
HOOK_BODY_SCAN_WINDOW=2 "$COMMIT_MSG_HOOK" "$WIN_FILE" 2>/dev/null
WIN_OUT="$(cat "$WIN_FILE")"
if [[ "$WIN_OUT" == *"Stable in the middle."* ]] \
   && [[ "$WIN_OUT" != *"Stable at the top."* ]] \
   && [[ "$WIN_OUT" != *"Stable at the bottom."* ]]; then
  echo "✅ PASS"
  ((PASS_COUNT++))
else
  echo "❌ FAIL: window did not discriminate"
  printf '%s\n' "$WIN_OUT"
  ((FAIL_COUNT++))
fi

# Non-vacuity floor for the window: with the window wide open the SAME fixture
# must lose all three lines. Without this, a sweep that deleted nothing at all
# would satisfy the "middle survives" half above.
echo "--------------------------------------------------------"
echo "TEST: Scenario 14: control — a wide window deletes all three"
printf 'fix: a thing\n\nStable at the top.\nordinary prose\nStable in the middle.\nordinary prose\nStable at the bottom.\n\nSigned-off-by: J <j@e.com>\n' > "$WIN_FILE"
HOOK_BODY_SCAN_WINDOW=99 "$COMMIT_MSG_HOOK" "$WIN_FILE" 2>/dev/null
if ! grep -q "Stable" "$WIN_FILE"; then
  echo "✅ PASS"
  ((PASS_COUNT++))
else
  echo "❌ FAIL: wide window left a brand line behind"
  cat "$WIN_FILE"
  ((FAIL_COUNT++))
fi

# 7. Pre-commit branch guard tests
# ------------------------------------------------------------------------------

echo ""
echo "========================================================"
echo "PRE-COMMIT BRANCH GUARD TESTS"
echo "========================================================"

PRE_COMMIT_HOOK="$SCRIPT_DIR/pre-commit"

if [[ -f "$PRE_COMMIT_HOOK" ]]; then
  # Helper: test pre-commit branch guard by mocking `git branch --show-current`
  run_branch_guard_test() {
    local test_name="$1"
    local branch_name="$2"
    local expect_result="$3"  # "block" or "allow"

    echo "--------------------------------------------------------"
    echo "TEST: $test_name"

    # Create a wrapper that overrides `git` to return a fake branch name,
    # then runs only the branch guard portion of the pre-commit hook
    local guard_script
    guard_script=$(mktemp)
    cat > "$guard_script" <<GUARD_EOF
#!/usr/bin/env bash
set -euo pipefail
git() {
  if [[ "\$1" == "branch" && "\$2" == "--show-current" ]]; then
    echo "$branch_name"
    return 0
  fi
  command git "\$@"
}
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
NC='\033[0m'
current_branch=\$(git branch --show-current 2>/dev/null || true)
if [[ "\$current_branch" == "dev" || "\$current_branch" == "main" ]]; then
    exit 1
fi
exit 0
GUARD_EOF
    chmod +x "$guard_script"

    if bash "$guard_script" >/dev/null 2>&1; then
      if [[ "$expect_result" == "allow" ]]; then
        echo "  ✅ PASS (commit allowed on branch '$branch_name')"
        ((PASS_COUNT++))
      else
        echo "  ❌ FAIL (commit should have been blocked on '$branch_name')"
        ((FAIL_COUNT++))
      fi
    else
      if [[ "$expect_result" == "block" ]]; then
        echo "  ✅ PASS (commit blocked on branch '$branch_name')"
        ((PASS_COUNT++))
      else
        echo "  ❌ FAIL (commit should have been allowed on '$branch_name')"
        ((FAIL_COUNT++))
      fi
    fi
    rm -f "$guard_script"
  }

  run_branch_guard_test "Pre-commit: block commit on dev" "dev" "block"
  run_branch_guard_test "Pre-commit: block commit on main" "main" "block"
  run_branch_guard_test "Pre-commit: allow commit on feature branch" "jgstern/feat/test" "allow"
  run_branch_guard_test "Pre-commit: allow commit on tracker-sync branch" "tracker-sync/20260305-120000" "allow"
fi

# 7b. Pre-push hook tests
# ------------------------------------------------------------------------------

PRE_PUSH_HOOK="$SCRIPT_DIR/pre-push"

if [[ -f "$PRE_PUSH_HOOK" ]]; then
  echo ""
  echo "========================================================"
  echo "PRE-PUSH HOOK TESTS"
  echo "========================================================"

  # Create a clean .git dir for the pre-push tests
  CLEAN_GIT_DIR="$(mktemp -d -t hypergumbo-clean-git.XXXXXX)"

  # Helper: simulate pre-push stdin (local_ref local_sha remote_ref remote_sha)
  run_pre_push_test() {
    local test_name="$1"
    local remote_ref="$2"
    local expect_block="$3"  # "block" or "allow"

    local stdin_line="refs/heads/test abc123 $remote_ref def456"

    echo "--------------------------------------------------------"
    echo "TEST: $test_name"

    if echo "$stdin_line" | GIT_DIR="$CLEAN_GIT_DIR" "$PRE_PUSH_HOOK" "origin" "https://example.com" >/dev/null 2>&1; then
      if [[ "$expect_block" == "allow" ]]; then
        echo "  PASS (push allowed as expected)"
        ((PASS_COUNT++))
      else
        echo "  FAIL (push should have been blocked)"
        ((FAIL_COUNT++))
      fi
    else
      if [[ "$expect_block" == "block" ]]; then
        echo "  PASS (push blocked as expected)"
        ((PASS_COUNT++))
      else
        echo "  FAIL (push should have been allowed)"
        ((FAIL_COUNT++))
      fi
    fi
  }

  run_pre_push_test "Pre-push: block push to dev" "refs/heads/dev" "block"
  run_pre_push_test "Pre-push: block push to main" "refs/heads/main" "block"
  run_pre_push_test "Pre-push: allow push to feature branch" "refs/heads/jgstern/feat/test" "allow"
  run_pre_push_test "Pre-push: allow push to refs/for/dev (Forgejo PR)" "refs/for/dev/my-branch" "allow"

  rm -rf "$CLEAN_GIT_DIR"

  # 7c. Pre-push DCO sign-off tests
  # --------------------------------------------------------------------------
  echo ""
  echo "========================================================"
  echo "PRE-PUSH DCO SIGN-OFF TESTS"
  echo "========================================================"

  DCO_REPO="$(mktemp -d -t hypergumbo-dco-test.XXXXXX)"
  git -C "$DCO_REPO" init -q
  git -C "$DCO_REPO" config user.name "Test"
  git -C "$DCO_REPO" config user.email "test@example.com"
  git -C "$DCO_REPO" config commit.gpgsign false
  # hooks off in the fixture so prepare-commit-msg doesn't auto-add the sign-off
  git -C "$DCO_REPO" -c core.hooksPath=/dev/null commit -q --allow-empty -s -m "signed root"
  dco_root=$(git -C "$DCO_REPO" rev-parse HEAD)
  git -C "$DCO_REPO" -c core.hooksPath=/dev/null commit -q --allow-empty -s -m "signed second"
  dco_signed=$(git -C "$DCO_REPO" rev-parse HEAD)
  git -C "$DCO_REPO" -c core.hooksPath=/dev/null commit -q --allow-empty -m "unsigned commit"
  dco_unsigned=$(git -C "$DCO_REPO" rev-parse HEAD)

  # Run the pre-push hook inside the fixture repo with a given stdin line.
  dco_hook() { ( cd "$DCO_REPO" && echo "$1" | "$PRE_PUSH_HOOK" origin "https://example.com" >/dev/null 2>&1 ); }

  echo "--------------------------------------------------------"
  echo "TEST: Pre-push DCO: allow a signed-only range"
  if dco_hook "refs/heads/t $dco_signed refs/heads/t $dco_root"; then
    echo "  PASS (signed range allowed)"; ((PASS_COUNT++))
  else
    echo "  FAIL (signed range should be allowed)"; ((FAIL_COUNT++))
  fi

  echo "--------------------------------------------------------"
  echo "TEST: Pre-push DCO: ALLOW an unsigned commit on refs/notes/* (INV-nihaz)"
  # The same unsigned commit that is blocked on a branch must pass on a notes
  # ref: git writes notes commits itself and they can never carry a trailer.
  if dco_hook "refs/notes/commits $dco_unsigned refs/notes/commits $dco_signed"; then
    echo "  PASS (notes ref exempt from DCO)"; ((PASS_COUNT++))
  else
    echo "  FAIL (notes ref must be exempt — it can never carry a sign-off)"; ((FAIL_COUNT++))
  fi

  echo "--------------------------------------------------------"
  echo "TEST: Pre-push DCO: block a range containing an unsigned commit"
  if dco_hook "refs/heads/t $dco_unsigned refs/heads/t $dco_signed"; then
    echo "  FAIL (unsigned commit should be blocked)"; ((FAIL_COUNT++))
  else
    echo "  PASS (unsigned commit blocked)"; ((PASS_COUNT++))
  fi

  echo "--------------------------------------------------------"
  echo "TEST: Pre-push DCO: block a new branch (zero base) with an unsigned commit"
  if dco_hook "refs/heads/t $dco_unsigned refs/heads/t 0000000000000000000000000000000000000000"; then
    echo "  FAIL (unsigned commit on a new branch should be blocked)"; ((FAIL_COUNT++))
  else
    echo "  PASS (unsigned commit on a new branch blocked)"; ((PASS_COUNT++))
  fi

  rm -rf "$DCO_REPO"

fi

# 8. Stop hook state file tests
# ------------------------------------------------------------------------------

echo ""
echo "========================================================"
echo "STOP HOOK STATE FILE TESTS"
echo "========================================================"

# Find the Claude Code stop hook (canonical adapter for testing)
STOP_HOOK="$SCRIPT_DIR/../.agent/hooks/claude-code/stop.sh"

if [[ -f "$STOP_HOOK" ]]; then
  # Setup: create a minimal repo-like structure in the sandbox
  STOP_TEST_DIR="$(mktemp -d -t hypergumbo-stop-test.XXXXXX)"
  stop_cleanup() {
    rm -rf "$STOP_TEST_DIR"
  }
  # Chain cleanup (original cleanup trap is for TEST_DIR)

  mkdir -p "$STOP_TEST_DIR/.agent/hooks/claude-code"
  mkdir -p "$STOP_TEST_DIR/.agent"

  # Enable autonomous mode and loop sentinel.
  # Store the current test shell's PID ($$) in AUTONOMOUS_MODE.txt so that
  # stop_logic.sh's _is_pid_ancestor() walk (running inside each $(...)
  # subshell) finds $$ as an ancestor and classifies the session as
  # autonomous. Prior to this fix, scenario 8a left behind the PID of a
  # transient command-substitution subshell that had already exited by
  # the time scenarios 8c/8d-1 ran, causing them to take the
  # "dead stored PID → non-autonomous" branch and silently fail.
  echo "BROAD pid=$$" > "$STOP_TEST_DIR/AUTONOMOUS_MODE.txt"
  touch "$STOP_TEST_DIR/.agent/LOOP"

  # Provide stop_reflect.md and cooldown_prompt.md
  echo "Reflect here" > "$STOP_TEST_DIR/.agent/stop_reflect.md"
  echo "Cooldown here" > "$STOP_TEST_DIR/.agent/cooldown_prompt.md"

  # Copy the hook and patch REPO_ROOT to our sandbox
  # We can't easily patch the hook, so we'll create a wrapper that sets REPO_ROOT
  cat > "$STOP_TEST_DIR/run_stop_hook.sh" <<'WRAPPER'
#!/bin/bash
set -euo pipefail
export REPO_ROOT="$1"
# Source the hook logic inline by rewriting SCRIPT_DIR
SCRIPT_DIR="$REPO_ROOT/.agent/hooks/claude-code"
# We need to re-derive REPO_ROOT from the hook's perspective.
# The hook uses: REPO_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
# So we need the hook at the right relative path.
exec "$REPO_ROOT/.agent/hooks/claude-code/stop.sh"
WRAPPER
  chmod +x "$STOP_TEST_DIR/run_stop_hook.sh"

  # Copy the real hook — it will derive REPO_ROOT from its own location
  cp "$STOP_HOOK" "$STOP_TEST_DIR/.agent/hooks/claude-code/stop.sh"
  chmod +x "$STOP_TEST_DIR/.agent/hooks/claude-code/stop.sh"

  # Copy shared stop logic (sourced by the hook)
  mkdir -p "$STOP_TEST_DIR/.agent/hooks/_shared"
  cp "$SCRIPT_DIR/../.agent/hooks/_shared/stop_logic.sh" "$STOP_TEST_DIR/.agent/hooks/_shared/stop_logic.sh"

  # Provide a minimal tracker setup so count-todos works (returns 0)
  mkdir -p "$STOP_TEST_DIR/scripts"
  cat > "$STOP_TEST_DIR/scripts/tracker" <<'TRACKER_STUB'
#!/bin/bash
# Stub tracker for stop hook tests — returns 0 for count-todos, empty for guidance
case "$1" in
  count-todos) echo 0 ;;
  guidance) echo "" ;;
  *) echo "" ;;
esac
TRACKER_STUB
  chmod +x "$STOP_TEST_DIR/scripts/tracker"

  # Isolate $HOME so stop_logic.sh reads sandbox state, not real state.
  # Create a fake $HOME with the expected notebook structure.
  # stop_logic.sh computes GUIDANCE_LOG_DIR as
  # "$HOME/${_REPO_NAME}_lab_notebook/guidance_log" where _REPO_NAME is the
  # basename of REPO_ROOT. REPO_ROOT in this sandbox is STOP_TEST_DIR, so
  # _REPO_NAME is its basename — we must match that path exactly, not a
  # hardcoded "hypergumbo" prefix.
  FAKE_HOME="$(mktemp -d -t hypergumbo-fakehome.XXXXXX)"
  SANDBOX_REPO_NAME="$(basename "$STOP_TEST_DIR")"
  SANDBOX_NOTEBOOK="$FAKE_HOME/${SANDBOX_REPO_NAME}_lab_notebook/guidance_log"
  mkdir -p "$SANDBOX_NOTEBOOK"

  # SCENARIO 8a: stop_hook_state.json with recent timestamp → cooldown
  echo "--------------------------------------------------------"
  echo "TEST: Scenario 8a: Stop hook reads stop_hook_state.json (cooldown)"
  RECENT_TS=$(date -u +%Y-%m-%dT%H:%M:%SZ)
  printf '{"last_completed_utc": "%s", "current_branch": "dev"}\n' "$RECENT_TS" > "$SANDBOX_NOTEBOOK/stop_hook_state.json"

  OUTPUT=$(HOME="$FAKE_HOME" "$STOP_TEST_DIR/.agent/hooks/claude-code/stop.sh" 2>&1)
  if echo "$OUTPUT" | grep -q '"decision":"block"' && echo "$OUTPUT" | grep -q "Cooldown"; then
    echo "  ✅ PASS (cooldown triggered from stop_hook_state.json)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (expected cooldown block from stop_hook_state.json)"
    echo "  Output: $OUTPUT"
    ((FAIL_COUNT++))
  fi

  # SCENARIO 8c: No state file → full reflection (Path 3)
  # Reset AUTONOMOUS_MODE.txt to our test shell's PID before this scenario
  # (8a writes guidance_file into stop_hook_state.json which has now been
  # removed, so Path 2 cooldown gating falls through to Path 3).
  echo "--------------------------------------------------------"
  echo "TEST: Scenario 8c: No state file → full reflection checklist"
  echo "BROAD pid=$$" > "$STOP_TEST_DIR/AUTONOMOUS_MODE.txt"
  rm -f "$SANDBOX_NOTEBOOK/stop_hook_state.json"

  OUTPUT=$(HOME="$FAKE_HOME" "$STOP_TEST_DIR/.agent/hooks/claude-code/stop.sh" 2>&1)
  if echo "$OUTPUT" | grep -q '"decision":"block"' && echo "$OUTPUT" | grep -q "Stale reflection"; then
    echo "  ✅ PASS (full reflection triggered when no state file)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (expected full reflection when no state file)"
    echo "  Output: $OUTPUT"
    ((FAIL_COUNT++))
  fi

  # SCENARIO 8d-1: Dead PID in AUTONOMOUS_MODE.txt → approve as non-autonomous
  # (NOT auto-reclaim). Per stop_logic.sh lines 74-78: when the stored PID
  # is dead, the hook deliberately refuses to auto-reclaim ownership — the
  # autonomous agent must be restarted via loop-toggle, which will set a
  # fresh PID. This scenario asserts that contract. A previous version of
  # this test asserted auto-reclaim, which silently failed for months
  # because the auto-reclaim behavior was deliberately removed without
  # updating the test (INV-pofam).
  echo "--------------------------------------------------------"
  echo "TEST: Scenario 8d-1: Dead PID → approve (no auto-reclaim)"
  # Use a PID that definitely doesn't exist (max pid + 1 style)
  echo "BROAD pid=999999999" > "$STOP_TEST_DIR/AUTONOMOUS_MODE.txt"
  rm -f "$SANDBOX_NOTEBOOK/stop_hook_state.json"

  OUTPUT=$(HOME="$FAKE_HOME" "$STOP_TEST_DIR/.agent/hooks/claude-code/stop.sh" 2>&1)
  if echo "$OUTPUT" | grep -q '"decision": "approve"' \
     && echo "$OUTPUT" | grep -q "Interactive session"; then
    # Verify the hook did NOT modify AUTONOMOUS_MODE.txt
    UNCHANGED_MODE=$(cat "$STOP_TEST_DIR/AUTONOMOUS_MODE.txt")
    if [[ "$UNCHANGED_MODE" == "BROAD pid=999999999" ]]; then
      echo "  ✅ PASS (dead PID → approve, AUTONOMOUS_MODE.txt unchanged)"
      ((PASS_COUNT++))
    else
      echo "  ❌ FAIL (hook approved but modified AUTONOMOUS_MODE.txt to: $UNCHANGED_MODE)"
      ((FAIL_COUNT++))
    fi
  else
    echo "  ❌ FAIL (expected approve with 'Interactive session' reason for dead PID)"
    echo "  Output: $OUTPUT"
    ((FAIL_COUNT++))
  fi

  # SCENARIO 8d-2: Live PID that is NOT our ancestor → approve (interactive)
  echo "--------------------------------------------------------"
  echo "TEST: Scenario 8d-2: Live non-ancestor PID → approve as interactive"
  # PID 1 (init/systemd) is always alive and never our ancestor via the walk
  echo "BROAD pid=1" > "$STOP_TEST_DIR/AUTONOMOUS_MODE.txt"

  OUTPUT=$(HOME="$FAKE_HOME" "$STOP_TEST_DIR/.agent/hooks/claude-code/stop.sh" 2>&1)
  if echo "$OUTPUT" | grep -q '"decision": "approve"' && echo "$OUTPUT" | grep -q "Interactive"; then
    echo "  ✅ PASS (live non-ancestor PID → approved as interactive)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (expected approve for live non-ancestor PID)"
    echo "  Output: $OUTPUT"
    ((FAIL_COUNT++))
  fi

  # Reset for remaining tests
  echo "BROAD" > "$STOP_TEST_DIR/AUTONOMOUS_MODE.txt"

  rm -rf "$STOP_TEST_DIR" "$FAKE_HOME"
else
  echo "⚠️  Skipping stop hook tests: $STOP_HOOK not found"
fi

# 8b. reference-transaction hook tests (auto-recover dropped tracker ops)
# ------------------------------------------------------------------------------
# The reference-transaction hook fires `tracker recover` after a ref update so a
# working-tree-rewriting command (git reset --hard / git checkout — both update
# the worktree BEFORE the ref, so the hook fires after the ops are dropped) is
# self-healed from the out-of-repo journal. This is a REQUIRED hook (committed to
# .githooks/), so its absence is a failure, not a skip.

REFTX_HOOK="$SCRIPT_DIR/reference-transaction"

echo ""
echo "========================================================"
echo "REFERENCE-TRANSACTION HOOK TESTS"
echo "========================================================"

# TEST: the hook file exists (required hook).
echo "--------------------------------------------------------"
echo "TEST: reference-transaction hook file exists"
if [[ -f "$REFTX_HOOK" ]]; then
  echo "  ✅ PASS"
  ((PASS_COUNT++))
else
  echo "  ❌ FAIL (required hook $REFTX_HOOK is missing)"
  ((FAIL_COUNT++))
fi

if [[ -f "$REFTX_HOOK" ]]; then
  REFTX_DIR="$(mktemp -d -t hypergumbo-reftx-test.XXXXXX)"

  # Sandbox git repo: real reference-transaction hook installed via core.hooksPath,
  # plus a stub scripts/tracker that records each invocation (and drops a sentinel
  # on `recover`). The log/sentinel paths are baked in absolutely so the stub works
  # regardless of the CWD git hands the hook.
  git -C "$REFTX_DIR" init -q
  git -C "$REFTX_DIR" config user.email test@example.com
  git -C "$REFTX_DIR" config user.name "Test"
  mkdir -p "$REFTX_DIR/.githooks" "$REFTX_DIR/scripts"
  cp "$REFTX_HOOK" "$REFTX_DIR/.githooks/reference-transaction"
  chmod +x "$REFTX_DIR/.githooks/reference-transaction"
  git -C "$REFTX_DIR" config core.hooksPath .githooks

  cat > "$REFTX_DIR/scripts/tracker" <<TRK
#!/bin/bash
echo "\$*" >> "$REFTX_DIR/.tracker-calls"
[[ "\$1" == "recover" ]] && : > "$REFTX_DIR/.recover-ran"
exit 0
TRK
  chmod +x "$REFTX_DIR/scripts/tracker"

  reftx_calls() { cat "$REFTX_DIR/.tracker-calls" 2>/dev/null; }
  reset_reftx_log() { rm -f "$REFTX_DIR/.tracker-calls" "$REFTX_DIR/.recover-ran"; }

  # TEST: state=committed → hook invokes `tracker recover`.
  echo "--------------------------------------------------------"
  echo "TEST: reference-transaction committed → calls 'tracker recover'"
  reset_reftx_log
  ( cd "$REFTX_DIR" && echo "" | ./.githooks/reference-transaction committed ) >/dev/null 2>&1
  if reftx_calls | grep -qx "recover"; then
    echo "  ✅ PASS (recover invoked on committed)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (expected 'recover' on committed; got: $(reftx_calls))"
    ((FAIL_COUNT++))
  fi


  # TEST: recover-suppression lock HELD → hook SKIPS recover.
  # The tracker's own git operations (do_sync, auto-pr) hold this lock for their
  # whole run so the hook does not restore journalled-uncommitted ops mid-merge —
  # which otherwise collides with the very ff that reconciles them.
  echo "--------------------------------------------------------"
  echo "TEST: reference-transaction committed + recover lock HELD → skips recover"
  reset_reftx_log
  with_recover_lock_held "$REFTX_DIR/.git/tracker-recover-disabled" \
    bash -c 'cd "$1" && echo "" | ./.githooks/reference-transaction committed' _ "$REFTX_DIR" >/dev/null 2>&1
  if [[ -z "$(reftx_calls)" ]]; then
    echo "  ✅ PASS (recover skipped while the lock is held)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (a held lock must suppress recover; got: $(reftx_calls))"
    ((FAIL_COUNT++))
  fi
  rm -f "$REFTX_DIR/.git/tracker-recover-disabled"

  # TEST: the file left behind with NO live holder → hook still recovers.
  # This is the shape a SIGKILLed auto-pr leaves, and the exact state that used
  # to disable self-healing silently for ten hours (WI-pohir). It must now be
  # inert — this is the difference arm that makes the test above mean something.
  echo "--------------------------------------------------------"
  echo "TEST: reference-transaction committed + UNHELD leftover file → still recovers"
  reset_reftx_log
  touch "$REFTX_DIR/.git/tracker-recover-disabled"
  ( cd "$REFTX_DIR" && echo "" | ./.githooks/reference-transaction committed ) >/dev/null 2>&1
  if [[ -n "$(reftx_calls)" ]]; then
    echo "  ✅ PASS (a leftover file suppresses nothing)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (an unheld leftover file must NOT suppress recover)"
    ((FAIL_COUNT++))
  fi
  rm -f "$REFTX_DIR/.git/tracker-recover-disabled"

  # TEST: state=prepared → no tracker call.
  echo "--------------------------------------------------------"
  echo "TEST: reference-transaction prepared → no tracker call"
  reset_reftx_log
  ( cd "$REFTX_DIR" && echo "" | ./.githooks/reference-transaction prepared ) >/dev/null 2>&1
  if [[ -z "$(reftx_calls)" ]]; then
    echo "  ✅ PASS (no call on prepared)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (prepared should be a no-op; got: $(reftx_calls))"
    ((FAIL_COUNT++))
  fi

  # TEST: state=aborted → no tracker call.
  echo "--------------------------------------------------------"
  echo "TEST: reference-transaction aborted → no tracker call"
  reset_reftx_log
  ( cd "$REFTX_DIR" && echo "" | ./.githooks/reference-transaction aborted ) >/dev/null 2>&1
  if [[ -z "$(reftx_calls)" ]]; then
    echo "  ✅ PASS (no call on aborted)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (aborted should be a no-op; got: $(reftx_calls))"
    ((FAIL_COUNT++))
  fi

  # TEST: a real `git reset --hard` fires the hook (state=committed) → recover runs.
  # This proves the wiring end-to-end: git reset --hard updates the worktree, THEN
  # the ref, firing reference-transaction committed → our hook → tracker recover.
  echo "--------------------------------------------------------"
  echo "TEST: real 'git reset --hard' fires hook → recover runs"
  git -C "$REFTX_DIR" commit -q --allow-empty -m c1
  git -C "$REFTX_DIR" commit -q --allow-empty -m c2
  reset_reftx_log   # clear the calls the two commits themselves triggered
  git -C "$REFTX_DIR" reset --hard HEAD~1 -q >/dev/null 2>&1
  if [[ -f "$REFTX_DIR/.recover-ran" ]]; then
    echo "  ✅ PASS (reset --hard triggered hook → recover)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (reset --hard did not trigger recover)"
    ((FAIL_COUNT++))
  fi

  # TEST: missing scripts/tracker → hook still exits 0 (must never block a git op).
  echo "--------------------------------------------------------"
  echo "TEST: missing scripts/tracker → hook exits 0 (degrades silently)"
  REFTX_NOTRK="$(mktemp -d -t hypergumbo-reftx-notrk.XXXXXX)"
  git -C "$REFTX_NOTRK" init -q
  cp "$REFTX_HOOK" "$REFTX_NOTRK/reference-transaction"
  chmod +x "$REFTX_NOTRK/reference-transaction"
  if ( cd "$REFTX_NOTRK" && echo "" | ./reference-transaction committed ) >/dev/null 2>&1; then
    echo "  ✅ PASS (hook exits 0 without scripts/tracker)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (hook should exit 0 even without scripts/tracker)"
    ((FAIL_COUNT++))
  fi
  rm -rf "$REFTX_NOTRK"

  # TEST: GIT_REFLOG_ACTION=merge → skip recover (a constructive merge/pull/rebase
  # brings ops rather than dropping them; recover would restore a journalled op
  # untracked and abort the merge's own ff).
  echo "--------------------------------------------------------"
  echo "TEST: reference-transaction committed + GIT_REFLOG_ACTION=merge → skips recover"
  reset_reftx_log
  ( cd "$REFTX_DIR" && echo "" | GIT_REFLOG_ACTION="merge origin/dev" ./.githooks/reference-transaction committed ) >/dev/null 2>&1
  if [[ -z "$(reftx_calls)" ]]; then
    echo "  ✅ PASS (recover skipped for merge reflog action)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (merge reflog action should skip recover; got: $(reftx_calls))"
    ((FAIL_COUNT++))
  fi

  # TEST: stdin lists only remote-tracking refs → skip recover (a fetch never
  # drops working-tree ops, so there is nothing to recover).
  echo "--------------------------------------------------------"
  echo "TEST: reference-transaction committed + only remote-tracking refs → skips recover"
  reset_reftx_log
  ( cd "$REFTX_DIR" && printf '%s %s %s\n' 0000 1111 refs/remotes/origin/dev | env -u GIT_REFLOG_ACTION ./.githooks/reference-transaction committed ) >/dev/null 2>&1
  if [[ -z "$(reftx_calls)" ]]; then
    echo "  ✅ PASS (recover skipped for fetch — only remote-tracking refs)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (remote-tracking-only update should skip recover; got: $(reftx_calls))"
    ((FAIL_COUNT++))
  fi

  # TEST: a LOCAL ref update (refs/heads) with no merge/pull/rebase reflog action
  # still recovers — preserves the reset --hard durability path.
  echo "--------------------------------------------------------"
  echo "TEST: reference-transaction committed + local refs/heads → still recovers"
  reset_reftx_log
  ( cd "$REFTX_DIR" && printf '%s %s %s\n' 0000 1111 refs/heads/dev | env -u GIT_REFLOG_ACTION ./.githooks/reference-transaction committed ) >/dev/null 2>&1
  if reftx_calls | grep -qx "recover"; then
    echo "  ✅ PASS (local ref update still recovers — reset --hard path intact)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (local ref update must still recover; got: $(reftx_calls))"
    ((FAIL_COUNT++))
  fi

  rm -rf "$REFTX_DIR"
fi

# 8c. post-checkout hook tests (branch checkout self-heals dropped tracker ops)
# ------------------------------------------------------------------------------
# `git checkout <branch>` retargets HEAD as a SYMBOLIC ref, which does NOT fire
# `reference-transaction` — so the reference-transaction hook can't self-heal a
# checkout that drops pending ops. post-checkout fires after a branch switch and
# closes that gap. Only on branch checkouts ($3 == 1), and skipped while the
# tracker's own reconciliation holds the recover-disabled marker.

PCO_HOOK="$SCRIPT_DIR/post-checkout"

echo ""
echo "========================================================"
echo "POST-CHECKOUT HOOK TESTS"
echo "========================================================"

if [[ -f "$PCO_HOOK" ]]; then
  PCO_DIR="$(mktemp -d -t hypergumbo-pco-test.XXXXXX)"
  git -C "$PCO_DIR" init -q
  mkdir -p "$PCO_DIR/.githooks" "$PCO_DIR/scripts"
  cp "$PCO_HOOK" "$PCO_DIR/.githooks/post-checkout"
  chmod +x "$PCO_DIR/.githooks/post-checkout"
  git -C "$PCO_DIR" config core.hooksPath .githooks

  cat > "$PCO_DIR/scripts/tracker" <<TRK
#!/bin/bash
[[ "\$1" == "recover" ]] && : > "$PCO_DIR/.recover-ran"
exit 0
TRK
  chmod +x "$PCO_DIR/scripts/tracker"

  pco_ran() { [[ -f "$PCO_DIR/.recover-ran" ]]; }
  reset_pco() { rm -f "$PCO_DIR/.recover-ran"; }

  # TEST: branch checkout (flag 1) → recover runs.
  echo "--------------------------------------------------------"
  echo "TEST: post-checkout branch switch (flag=1) → calls 'tracker recover'"
  reset_pco
  ( cd "$PCO_DIR" && ./.githooks/post-checkout 0000000 1111111 1 ) >/dev/null 2>&1
  if pco_ran; then
    echo "  ✅ PASS (recover invoked on branch checkout)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (branch checkout should self-heal via recover)"
    ((FAIL_COUNT++))
  fi

  # TEST: file checkout (flag 0) → no recover (`git checkout -- file`).
  echo "--------------------------------------------------------"
  echo "TEST: post-checkout file checkout (flag=0) → no recover"
  reset_pco
  ( cd "$PCO_DIR" && ./.githooks/post-checkout 0000000 1111111 0 ) >/dev/null 2>&1
  if ! pco_ran; then
    echo "  ✅ PASS (no recover on file checkout)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (file checkout must not trigger recover)"
    ((FAIL_COUNT++))
  fi

  # TEST: branch checkout + recover lock HELD → skip recover.
  echo "--------------------------------------------------------"
  echo "TEST: post-checkout branch switch + recover lock HELD → skips recover"
  reset_pco
  with_recover_lock_held "$PCO_DIR/.git/tracker-recover-disabled" \
    bash -c 'cd "$1" && ./.githooks/post-checkout 0000000 1111111 1' _ "$PCO_DIR" >/dev/null 2>&1
  if ! pco_ran; then
    echo "  ✅ PASS (recover skipped while the lock is held)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (a held lock must suppress recover on checkout)"
    ((FAIL_COUNT++))
  fi
  rm -f "$PCO_DIR/.git/tracker-recover-disabled"

  # TEST: UNHELD leftover file → post-checkout still recovers. The difference
  # arm for the test above; see the reference-transaction pair for why.
  echo "--------------------------------------------------------"
  echo "TEST: post-checkout branch switch + UNHELD leftover file → still recovers"
  reset_pco
  touch "$PCO_DIR/.git/tracker-recover-disabled"
  ( cd "$PCO_DIR" && ./.githooks/post-checkout 0000000 1111111 1 ) >/dev/null 2>&1
  if pco_ran; then
    echo "  ✅ PASS (a leftover file suppresses nothing)"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL (an unheld leftover file must NOT suppress recover)"
    ((FAIL_COUNT++))
  fi
  rm -f "$PCO_DIR/.git/tracker-recover-disabled"

  rm -rf "$PCO_DIR"
else
  echo "⚠️  Skipping post-checkout tests: $PCO_HOOK not found"
fi

# 8b. Brand-scrub library + forge-text egress
# ------------------------------------------------------------------------------
# WI-sidot. The scrub was a commit-msg hook and nothing else, so every PR body
# reached the forge unscrubbed -- a channel gap, not a matching failure. These
# tests cover the extracted library and the egress linter that keeps a SIXTH
# channel from appearing unrouted.

echo ""
echo "========================================================"
echo "BRAND-SCRUB LIBRARY + FORGE EGRESS TESTS"
echo "========================================================"

BS_LIB="$SCRIPT_DIR/brand-scrub.sh"

if [[ ! -f "$BS_LIB" ]]; then
  echo "❌ FAIL: brand-scrub library not found at $BS_LIB"
  ((FAIL_COUNT++))
else
  # Sandbox the library's inputs so these tests never touch the real key or
  # the shipped pattern list.
  BS_SECRET_PATH="$TEST_DIR/brand-scrub.key"
  printf 'test-secret-not-a-real-key\n' > "$BS_SECRET_PATH"

  # shellcheck source=/dev/null
  BRAND_SCRUB_SECRET_FILE="$BS_SECRET_PATH" source "$BS_LIB"
  bs_init "$HOOKS_DIR/brand-patterns.txt" "$HOOKS_DIR/absurd-phrases.txt"

  bs_case() {
    local name="$1" got="$2" want="$3"
    echo "--------------------------------------------------------"
    echo "TEST: $name"
    if [[ "$got" == "$want" ]]; then
      echo "  ✅ PASS"
      ((PASS_COUNT++))
    else
      echo "  ❌ FAIL"
      echo "  --- expected ---"; printf '%s\n' "$want" | sed 's/^/    /'
      echo "  --- actual ---";   printf '%s\n' "$got"  | sed 's/^/    /'
      ((FAIL_COUNT++))
    fi
  }

  # The fixture. Synthetic on purpose: committing the real observed URL would
  # publish a live session id permanently in THIS file, which the scrubber never
  # sees -- the fix would have leaked the thing it exists to catch.
  FIXTURE_URL="https://claude.ai/up/your_buttANdaroundthEcorner92"

  # 1. The defect itself: a vendor URL on a PR body line is removed.
  OUT="$(bs_scrub_body "a real change"$'\n'"${FIXTURE_URL}")"
  if [[ "$OUT" != *"claude"* && "$OUT" == *"a real change"* ]]; then
    echo "--------------------------------------------------------"
    echo "TEST: vendor URL line is swept from a PR body"
    echo "  ✅ PASS"
    ((PASS_COUNT++))
  else
    echo "--------------------------------------------------------"
    echo "TEST: vendor URL line is swept from a PR body"
    echo "  ❌ FAIL: got [$OUT]"
    ((FAIL_COUNT++))
  fi

  # 2. The sweep reports what it did. Silent deletion is the accepted policy;
  #    an invisible MECHANISM is not -- INV-nihaz. Absent a count there is no
  #    signal the scrub runs at all, which is how this gap survived.
  bs_scrub_body "x"$'\n'"${FIXTURE_URL}" >/dev/null
  bs_case "sweep reports a scrubbed-line count" "$BS_SCRUBBED_COUNT" "1"

  bs_scrub_body "nothing to see here" >/dev/null
  bs_case "clean body reports a zero count" "$BS_SCRUBBED_COUNT" "0"

  # REGRESSION (WI-sidot). The real call shape at every egress site is
  #     X="$(bs_scrub_body "$X")"
  # which is a SUBSHELL. A reporter that read BS_SCRUBBED_COUNT back from the
  # parent therefore died on an unbound variable under `set -u` -- and because
  # auto-pr's `exec {FD}>>"$f" 2>/dev/null` makes that stderr redirect
  # PERMANENT, the message went to /dev/null and the whole run surfaced as
  # `exit 1` with empty stdout AND empty stderr. Nothing in the suite would
  # have caught it: every library test calls the sweep directly, where the
  # variable does survive. This test uses the shape the callers actually use.
  echo "--------------------------------------------------------"
  echo "TEST: scrub + report survives set -u inside command substitution"
  SUBSH="$TEST_DIR/subshell_case.sh"
  cat > "$SUBSH" <<SUBEOF
set -euo pipefail
export BRAND_SCRUB_SECRET_FILE="$BS_SECRET_PATH"
source "$BS_LIB"
bs_init "$HOOKS_DIR/brand-patterns.txt" "$HOOKS_DIR/absurd-phrases.txt"
D="keep this"\$'\n'"$FIXTURE_URL"
BEFORE="\$D"
D="\$(bs_scrub_body "\$D")"
bs_report_scrub "\$BEFORE" "the PR body"
[[ "\$D" == "keep this" ]]
SUBEOF
  if bash "$SUBSH" 2>/dev/null; then
    echo "  ✅ PASS"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL: the caller-shaped invocation did not survive set -u"
    bash "$SUBSH"
    ((FAIL_COUNT++))
  fi

  # The report must be VISIBLE on stderr when it fires -- INV-nihaz. A scrub
  # nobody can see running is how five channels went unenforced.
  echo "--------------------------------------------------------"
  echo "TEST: the scrub announces itself on stderr"
  REPORT="$(bash "$SUBSH" 2>&1 >/dev/null || true)"
  if [[ "$REPORT" == *"brand scrub"* && "$REPORT" == *"1 line"* ]]; then
    echo "  ✅ PASS"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL: expected a scrub report on stderr, got [$REPORT]"
    ((FAIL_COUNT++))
  fi

  # REGRESSION (WI-sidot): the library is SOURCED at forge-script start-up, so
  # it must survive an environment with no HOME. Reading $HOME eagerly under
  # `set -u` turned a missing one into an unbound variable, which killed the
  # source and exited the caller 1 with no output at all. The auto-pr suite
  # runs with `env={"PATH": "/usr/bin:/bin"}` precisely to reproduce the real
  # caller's shell, and that is what surfaced it.
  echo "--------------------------------------------------------"
  echo "TEST: library sources and scrubs with no HOME in the environment"
  NOHOME="$TEST_DIR/nohome.sh"
  cat > "$NOHOME" <<NHEOF
set -euo pipefail
source "$BS_LIB"
bs_init "$HOOKS_DIR/brand-patterns.txt" "$HOOKS_DIR/absurd-phrases.txt"
OUT="\$(bs_scrub_body "keep me"\$'\n'"$FIXTURE_URL")"
[[ "\$OUT" == "keep me" ]]
# phrase selection is the ONLY consumer of the key; exercise it too
T="\$(bs_scrub_title seed "fix: teach Claude to behave")"
[[ -n "\$T" && "\$T" != *Claude* ]]
NHEOF
  if env -i PATH=/usr/bin:/bin TMPDIR="$TEST_DIR" bash "$NOHOME" 2>/dev/null; then
    echo "  ✅ PASS"
    ((PASS_COUNT++))
  else
    echo "  ❌ FAIL: library did not survive a HOME-less environment"
    env -i PATH=/usr/bin:/bin TMPDIR="$TEST_DIR" bash "$NOHOME"
    ((FAIL_COUNT++))
  fi

  # 3. Window parity with commit-msg (HUMAN DECISION, WI-sidot). The first and
  #    last N lines are swept; a long body's middle is deliberately NOT. The
  #    unscanned middle is the accepted cost of strict parity -- pin it, so a
  #    later "why not just sweep everything" cannot silently widen it.
  LONGBODY="$(printf 'Stable at the top.\nfiller\nfiller\nStable in the middle.\nfiller\nfiller\nStable at the bottom.')"
  OUT="$(BS_BODY_SCAN_WINDOW=2 bs_scrub_body "$LONGBODY")"
  if [[ "$OUT" == *"Stable in the middle."* \
     && "$OUT" != *"Stable at the top."* \
     && "$OUT" != *"Stable at the bottom."* ]]; then
    echo "--------------------------------------------------------"
    echo "TEST: body window spares the middle, sweeps both ends"
    echo "  ✅ PASS"
    ((PASS_COUNT++))
  else
    echo "--------------------------------------------------------"
    echo "TEST: body window spares the middle, sweeps both ends"
    echo "  ❌ FAIL: got [$OUT]"
    ((FAIL_COUNT++))
  fi

  # 4. Non-vacuity floor for the window: wide open, the SAME fixture loses all
  #    three. Without this a sweep that deleted nothing would satisfy test 3.
  OUT="$(BS_BODY_SCAN_WINDOW=99 bs_scrub_body "$LONGBODY")"
  if [[ "$OUT" != *"Stable"* ]]; then
    echo "--------------------------------------------------------"
    echo "TEST: control — a wide window sweeps all three"
    echo "  ✅ PASS"
    ((PASS_COUNT++))
  else
    echo "--------------------------------------------------------"
    echo "TEST: control — a wide window sweeps all three"
    echo "  ❌ FAIL: got [$OUT]"
    ((FAIL_COUNT++))
  fi

  # 5. A FALSE POSITIVE COSTS A LINE, NOT A RUN. The pattern list is ordinary
  #    English -- Nova, Titan, Granite, Arctic, Falcon, Phi. `falcon` is a
  #    framework this project ships support for. The human priced this
  #    explicitly: a fulsome PR body losing a few words beats handing a human a
  #    blocked PR. So the sweep must DROP the line and SUCCEED, never refuse.
  if OUT="$(bs_scrub_body "we fixed the Stable analyzer")" && [[ -z "$OUT" ]]; then
    echo "--------------------------------------------------------"
    echo "TEST: a false-positive line is dropped, exit stays 0"
    echo "  ✅ PASS"
    ((PASS_COUNT++))
  else
    echo "--------------------------------------------------------"
    echo "TEST: a false-positive line is dropped, exit stays 0"
    echo "  ❌ FAIL: rc=$? out=[$OUT]"
    ((FAIL_COUNT++))
  fi

  # 6. A TITLE IS SUBSTITUTED, NOT DELETED. Same rule the subject line has
  #    always had: a PR with no title is not a PR.
  OUT="$(bs_scrub_title "seed" "fix: teach Claude to behave")"
  if [[ -n "$OUT" && "$OUT" != *"Claude"* && "$OUT" == *"fix: teach"* ]]; then
    echo "--------------------------------------------------------"
    echo "TEST: a branded title is substituted, not emptied"
    echo "  ✅ PASS"
    ((PASS_COUNT++))
  else
    echo "--------------------------------------------------------"
    echo "TEST: a branded title is substituted, not emptied"
    echo "  ❌ FAIL: got [$OUT]"
    ((FAIL_COUNT++))
  fi

  # 7. Idempotence. auto-pr PATCHes a body it may have already pushed, so the
  #    scrub runs twice over the same text on the normal path.
  ONCE="$(bs_scrub_body "keep this"$'\n'"${FIXTURE_URL}")"
  TWICE="$(bs_scrub_body "$ONCE")"
  bs_case "body sweep is idempotent" "$TWICE" "$ONCE"

  T_ONCE="$(bs_scrub_title "seed" "fix: teach Claude to behave")"
  T_TWICE="$(bs_scrub_title "seed" "$T_ONCE")"
  bs_case "title substitution is idempotent" "$T_TWICE" "$T_ONCE"
fi

# The egress linter. The real structural guard: there is no single choke point
# (auto-pr alone emits a body at three distinct points), so the gate lives at
# each construction site AND a linter refuses a new unrouted one.
EGRESS_LINTER="$SCRIPT_DIR/../scripts/check-forge-text-egress"

echo "--------------------------------------------------------"
echo "TEST: egress linter passes on the live tree"
if [[ ! -x "$EGRESS_LINTER" ]]; then
  echo "  ❌ FAIL: linter missing or not executable at $EGRESS_LINTER"
  ((FAIL_COUNT++))
elif "$EGRESS_LINTER" >/dev/null 2>&1; then
  echo "  ✅ PASS"
  ((PASS_COUNT++))
else
  echo "  ❌ FAIL: linter reports an unrouted egress site on the live tree"
  "$EGRESS_LINTER" 2>&1 | sed 's/^/    /'
  ((FAIL_COUNT++))
fi

# Non-vacuity: a linter that passes everything is not a linter. Plant an
# unrouted egress site in a throwaway tree and require a refusal.
echo "--------------------------------------------------------"
echo "TEST: egress linter refuses a planted unrouted site"
if [[ -x "$EGRESS_LINTER" ]]; then
  PLANT_DIR="$TEST_DIR/plant/scripts"
  mkdir -p "$PLANT_DIR"
  printf '#!/usr/bin/env bash\napi_patch "$API_BASE/pulls/1" "$unscrubbed_payload"\n' \
    > "$PLANT_DIR/rogue-script"
  if FORGE_EGRESS_SCAN_ROOT="$TEST_DIR/plant" "$EGRESS_LINTER" >/dev/null 2>&1; then
    echo "  ❌ FAIL: linter accepted an unrouted api_patch"
    ((FAIL_COUNT++))
  else
    echo "  ✅ PASS"
    ((PASS_COUNT++))
  fi
else
  echo "  ⏭️  SKIP (linter missing; covered by the test above)"
fi

# 8b. Case-sensitive patterns (`cs:` prefix) and the rewrite notice
# ------------------------------------------------------------------------------
# A `cs:` line matches with case: `o1` (a model name) is scrubbed while `O1`
# (one of our own labels) passes. Every other line stays case-insensitive.
echo ""
echo "========================================================"
echo "CASE-SENSITIVE PATTERNS AND THE REWRITE NOTICE"
echo "========================================================"
BRAND_SCRUB_SECRET_FILE="$TEST_DIR/brand-scrub.key" source "$SCRIPT_DIR/brand-scrub.sh"
bs_init "$HOOKS_DIR/brand-patterns.txt" "$HOOKS_DIR/absurd-phrases.txt"
cs_check() {
  local name="$1" got="$2" want="$3"
  echo "--------------------------------------------------------"
  echo "TEST: $name"
  if [[ "$got" == "$want" ]]; then echo "  ✅ PASS"; ((PASS_COUNT++))
  else echo "  ❌ FAIL: want [$want] got [$got]"; ((FAIL_COUNT++)); fi
}
cs_match() { if bs_matches "$1"; then echo hit; else echo miss; fi; }
cs_check "cs: lowercase model name matches" "$(cs_match "use o1 here")" hit
cs_check "cs: capitalised label passes" "$(cs_match "fix O1 gate")" miss
cs_check "case-insensitive lines still ignore case" "$(cs_match "a gpt reply")" hit
cs_check "cs: matching does not leak nocasematch" "$(shopt -u nocasematch; bs_matches "x o1" >/dev/null; shopt -q nocasematch && echo on || echo off)" off
cs_check "cs: matching keeps a caller's nocasematch" "$(shopt -s nocasematch; bs_matches "x O1" >/dev/null; shopt -q nocasematch && echo on || echo off)" on
cs_check "cs: body sweep removes only the model-name line" \
  "$(bs_scrub_body "$(printf 'keep O1 here\nuse o1 here\nlast')")" "$(printf 'keep O1 here\nlast')"
cs_check "cs: replacement touches only the lowercase name" \
  "$(bs_replace_ci "X" "o1 and O1")" "X and O1"
CS_FILE="$TEST_DIR/COMMIT_EDITMSG_CS"
printf 'fix O1 gate\n\nbody\n\nSigned-off-by: a <a@b.c>\n' > "$CS_FILE"
"$COMMIT_MSG_HOOK" "$CS_FILE" 2>"$TEST_DIR/cs.err"
cs_check "hook: a subject naming our label is kept" "$(head -1 "$CS_FILE")" "fix O1 gate"
cs_check "hook: no notice when nothing was rewritten" "$(cat "$TEST_DIR/cs.err")" ""
printf 'use o1 now\n\nbody\n\nSigned-off-by: a <a@b.c>\n' > "$CS_FILE"
"$COMMIT_MSG_HOOK" "$CS_FILE" 2>"$TEST_DIR/cs.err"
cs_check "hook: a subject naming the model is rewritten" "$(head -1 "$CS_FILE" | grep -c 'o1')" 0
cs_check "hook: a rewritten subject is announced as the deliberate scrub" \
  "$(grep -c 'brand scrub' "$TEST_DIR/cs.err")" 1

# 9. Summary
# ------------------------------------------------------------------------------
echo ""
echo "========================================================"
echo "SUMMARY: $PASS_COUNT passed, $FAIL_COUNT failed"
if (( FAIL_COUNT > 0 )); then
  exit 1
fi

