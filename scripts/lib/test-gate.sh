# SPDX-License-Identifier: AGPL-3.0-or-later
# test-gate.sh: a pre-PR run announces itself; test and analysis runs in the other checkouts of
# the repository wait for it. Sourced by scripts/prepr, scripts/smart-test,
# scripts/typed-self-map and scripts/check-package-coverage; scripts/lib/prepr_gate.py is its
# Python side (measure-arms survey, the graph rebuild).
#
# WHY. A pre-PR run beside worker test runs and real-repository surveys took 1.3 to 1.9 times
# as long, and the graph rebuild and a survey beside the typed self-map got the map killed for
# memory. A refusal at the pre-PR run's start had to be cleared by asking every worker, by
# message, to pause; and it saw nothing that started after it. Here the pre-PR run holds a
# lock for its whole life, and every run of another checkout queues behind it by itself.
#
# THE FILES, in <git common dir>/hypergumbo-test-gate/ (one directory for every worktree of
# the repository; another clone has its own common directory and is not seen):
#   gate   the pre-PR run holds it EXCLUSIVE from before its first step to its end. Its
#          steps do not inherit the descriptor (prepr starts each with it closed), so the
#          kernel frees it when prepr's own process ends, SIGKILL included.
#   runs   every guarded run holds it SHARED for its whole life (its pytest inherits it). The
#          pre-PR run's start barrier is an EXCLUSIVE wait on it, released at once: it ends
#          when the runs that were live have ended.
#   state  text the pre-PR run rewrites at each step (pid, checkout, since, step). Advisory:
#          shown only when its pid is verified, from the kernel, to hold the gate.
#
# THE TURNSTILE (test_gate_pass). A guarded run takes `gate` SHARED, then `runs` SHARED,
# then releases `gate` on its OWN descriptor. Linux flock has no writer preference: with one
# lock, shared takers arriving every few seconds starve an exclusive waiter for as long as
# they keep arriving. With two, a pre-PR run that holds `gate` admits nobody new, and its
# barrier on `runs` waits only for what was already live: a run queued at the gate holds no
# `runs` lock, so the two can never wait for each other.
#
# WHO PASSES WITHOUT WAITING, in exactly three cases, each decided from the kernel or from
# what the run will do, never from a variable or a flag alone:
#   1. it starts no pytest (smart-test --manifest with no test files and no --background:
#      auto-pr's run; the caller decides it, before calling);
#   2. its checkout is the pre-PR run's (test_gate_own): the state file's pid must be a
#      holder of the gate, read from the kernel (a process whose descriptor is the gate file
#      and carries a `lock:` line in its fdinfo: test_gate_holders), and its /proc/<pid>/cwd
#      is compared with the run's checkout by the shell's -ef (two spellings of one
#      directory are one checkout; both sides are stat-ed through the same view, so
#      overlayfs does not matter). prepr `cd`s to its checkout, so its steps pass; a worker
#      passes only by running in the orchestrator's checkout, where it would test the
#      orchestrator's code;
#   3. an ancestor process holds `runs` (test_gate_in_a_run): a run a test started inside a
#      run that already passed.
# The gate is keyed on the run's checkout (its git common directory, asked with GIT_DIR and
# its kin unset): a run pointed at another repository waits for that one's pre-PR run. When
# the holder cannot be read, the run waits, and reads again at each pass. Only a checkout in
# no git repository does not wait, and the run says so.
#
# NEVER CALL flock ON A DESCRIPTOR YOU INHERITED: `-s` on an inherited exclusive lock
# downgrades it for its owner, and `-u` releases it for everyone. Every function here opens
# the file itself.
#
# BOUNDS (test seams; each takes a positive whole number of seconds, and no value turns a
# wait off):
#   HG_TEST_GATE_GIVE_UP     a waiting run gives up after this long (default 10800, 3 h):
#                            exit 75, nothing ran
#   HG_TEST_GATE_NOTE_EVERY  at most one "still waiting" line per this long (default 600)
#
# A script that sources this file calls `test_gate_pass ... || exit $?`; under `set -e` the
# body then runs without errexit, which the /proc reads here need (a process can vanish
# between two reads).

# WITH_PARENT starts a command so that the kernel sends it SIGTERM when the calling shell
# dies, whatever killed the shell: the parent-death signal, set by setpriv (util-linux) or,
# where an image lacks it, by a small Python wrapper that sets it with prctl and then execs
# the command, so the behaviour is the same on every machine. The wrapper is given the pid
# of the shell that starts it ($BASHPID when the array is made) and ends itself at once when
# its parent is no longer that shell: a shell that died before the signal was set. Python
# ignores SIGPIPE and SIGXFSZ, and an exec keeps an ignored disposition, so the wrapper
# restores both before the exec (`yes | head` then ends as under setpriv). The one
# definition: scripts/smart-test, scripts/typed-self-map, scripts/check-package-coverage and
# prepr's steps take it from here. A subshell that starts commands under it calls
# test_gate_with_parent first, so that the pid is its own.
test_gate_with_parent() {
    WITH_PARENT=()
    if command -v setpriv >/dev/null 2>&1; then
        WITH_PARENT=(setpriv --pdeathsig TERM)
    elif command -v python3 >/dev/null 2>&1; then
        WITH_PARENT=(python3 -I -c 'import ctypes, os, signal, sys
ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG
shell = int(sys.argv[1])  # the starting shell; this is it when the shell exec-ed it
if os.getppid() != shell and os.getpid() != shell:
    os.kill(os.getpid(), signal.SIGTERM)
signal.signal(signal.SIGPIPE, signal.SIG_DFL)
signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
os.execvp(sys.argv[2], sys.argv[2:])' "$BASHPID")
    fi
}
test_gate_with_parent

# The descriptor of `runs` a guarded run holds; a helper detached to outlive the run closes
# it (scripts/smart-test, start_graph_rebuild and the cycle-log collector).
TEST_GATE_RUNS_FD=""

# The gate directory of the repository <checkout> belongs to. Asked with EVERY GIT_* variable
# removed from git's environment: a git hook sets GIT_DIR and its kin, GIT_CONFIG_COUNT or
# GIT_CONFIG_PARAMETERS can break the command, and the gate belongs to the checkout the run
# tests, not to the caller's environment. Returns 0 and prints the directory; 1 when git says
# the checkout is not a git repository (nothing printed); 2 on any other failure of git,
# printing git's message (a broken environment: neither waited for nor run through).
test_gate_dir() {
    local -a clean=()
    local name common err rc
    for name in $(compgen -e); do
        [[ $name == GIT_* ]] && clean+=(-u "$name")
    done
    err=$(mktemp 2>/dev/null) || err=/dev/null
    common=$(env ${clean[@]+"${clean[@]}"} git -C "$1" rev-parse --path-format=absolute \
        --git-common-dir 2>"$err"); rc=$?
    if [ $rc = 0 ] && [ -n "$common" ]; then
        [ "$err" = /dev/null ] || rm -f "$err"
        printf '%s/hypergumbo-test-gate\n' "$common"
        return 0
    fi
    if grep -qs 'not a git repository' "$err"; then rc=1; else
        printf '%s\n' "$(head -1 "$err" 2>/dev/null)${common:+ (git printed: $common)}"
        rc=2
    fi
    [ "$err" = /dev/null ] || rm -f "$err"
    return $rc
}

# A seam's value: the default when unset, else a positive whole number or an error.
test_gate_seconds() {
    local value=${!1:-}
    if [ -z "$value" ]; then
        echo "$2"
    elif [[ "$value" =~ ^[1-9][0-9]*$ ]]; then
        echo "$value"
    else
        echo "$1=$value: a positive whole number of seconds (no value turns the wait off)" >&2
        return 1
    fi
}

# The pids that hold a <WRITE|READ|ANY> flock on <file>, one a line, read from /proc alone: a
# process holds it when one of its descriptors IS that file (the link /proc/<pid>/fd/<n> reads
# the file's canonical path) and that descriptor's /proc/<pid>/fdinfo/<n> has a `lock:` line of
# that kind. Only a descriptor whose open file holds the lock has one: a waiter and a plain
# opener have none. Never by the device and inode /proc/locks prints: on overlayfs (CI's
# containers) and btrfs they are not the numbers stat gives. One `find` walks /proc, pruned to
# the fd directories (a glob of every descriptor of every process could pass ARG_MAX).
test_gate_holders() {
    local path kind=$2 pid fd
    path=$(realpath -e -- "$1" 2>/dev/null) || return 0
    [ "$kind" != ANY ] || kind='(READ|WRITE)'
    find /proc -maxdepth 3 \( -path '/proc/*/*' ! -path '/proc/[0-9]*/fd' ! -path '/proc/[0-9]*/fd/*' -prune \) \
            -o -path '/proc/[0-9]*/fd/*' -printf '%p\t%l\n' 2>/dev/null \
        | W=$path awk -F'\t' '$2 == ENVIRON["W"] { print $1 }' \
        | while IFS=/ read -r _ _ pid _ fd; do
            grep -qsE "^lock:.*FLOCK +ADVISORY +$kind " "/proc/$pid/fdinfo/$fd" && echo "$pid"
        done | sort -un
}

test_gate_clock() { date -u -d "@$1" +%H:%MZ; }

# A length of time in words: "3 h", "47 min", "12 s".
test_gate_span() {
    if [ "$1" -ge 3600 ] && [ $(($1 % 3600)) = 0 ]; then echo "$(($1 / 3600)) h"
    elif [ "$1" -ge 60 ]; then echo "$(($1 / 60)) min"
    else echo "$1 s"; fi
}

# A key of the state file, only when its pid is one of <holders>.
test_gate_state() {
    local dir=$1 holders=$2 key=$3 pid
    pid=$(sed -n 's/^pid=//p' "$dir/state" 2>/dev/null)
    [ -n "$pid" ] && [[ " $(echo $holders) " == *" $pid "* ]] || return 1
    sed -n "s/^$key=//p" "$dir/state" 2>/dev/null
}

# "the pre-PR run of <checkout> (pid N, since T, at "<step>" since T)", from the state file
# when its pid is a verified holder, else what the kernel says of the holder.
test_gate_describe_holder() {
    local dir=$1 holders=$2 pid checkout since step step_since h cwd
    if pid=$(test_gate_state "$dir" "$holders" pid); then
        checkout=$(test_gate_state "$dir" "$holders" checkout)
        since=$(test_gate_state "$dir" "$holders" since)
        step=$(test_gate_state "$dir" "$holders" step)
        step_since=$(test_gate_state "$dir" "$holders" step_since)
        printf 'the pre-PR run of %s (pid %s, since %s, at "%s" since %s)\n' "$checkout" "$pid" \
            "$(test_gate_clock "$since")" "$step" "$(test_gate_clock "$step_since")"
        return 0
    fi
    for h in $holders; do
        if cwd=$(readlink "/proc/$h/cwd" 2>/dev/null); then
            printf 'the pre-PR run of %s (pid %s)\n' "$cwd" "$h"
            return 0
        fi
    done
    echo "a pre-PR run of this repository (its process could not be read)"
}

# CASE 2: whether <root> is the checkout of the pre-PR run: the state file's pid, verified to be
# one of the gate's <holders> (prepr's own shell writes it), has its cwd there. Only that one
# process counts: any child of prepr not started through `step` shares the lock too, and one
# that has changed directory (a subshell of the start barrier) would otherwise open the gate
# for the checkout it visits.
test_gate_own() {
    local pid
    pid=$(test_gate_state "$1" "$2" pid) || return 1
    [ "/proc/$pid/cwd" -ef "$3" ]
}

# The parent of process <pid>, from /proc/<pid>/stat (the command name may hold ") ").
test_gate_parent() {
    sed -n 's/.*) [A-Za-z] \([0-9][0-9]*\) .*/\1/p' "/proc/$1/stat" 2>/dev/null
}

# CASE 3: whether a process above this one holds a lock on <runs file>: this run was started
# (by a test) inside a run that already passed the gate, and waiting would stall that run and,
# through it, the pre-PR run's start barrier. Each ancestor is asked whether one of its
# descriptors is the runs file with a lock line in its fdinfo; nothing is inherited for it
# (Python's subprocess closes descriptors).
test_gate_in_a_run() {
    local path p
    path=$(realpath -e -- "$1" 2>/dev/null) || return 1
    p=$(test_gate_parent "$BASHPID")
    while [ -n "$p" ] && [ "$p" -gt 1 ]; do
        find "/proc/$p/fd" -mindepth 1 -maxdepth 1 -printf '%f\t%l\n' 2>/dev/null \
            | W=$path awk -F'\t' '$2 == ENVIRON["W"] { print $1 }' \
            | while read -r fd; do
                grep -qsE '^lock:.*FLOCK +ADVISORY +(READ|WRITE) ' "/proc/$p/fdinfo/$fd" && echo yes
            done | grep -q yes && return 0
        p=$(test_gate_parent "$p")
    done
    return 1
}

# THE TURNSTILE: test_gate_pass <name> <checkout> [<pid file>]. Returns 0 admitted (holding
# `runs` shared on TEST_GATE_RUNS_FD, unless case 2 or 3 let it by), 75 after giving up, 2 on a
# seam's bad value. While the gate is held it passes without waiting only in case 2 (its
# checkout is the pre-PR run's) or case 3 (an ancestor holds `runs`); case 1 (the run starts
# no pytest) is the caller's to decide, before calling. No variable is read for any of them. Prints to stderr. While it waits, the pid file
# (the checkout lock's, when the caller has one) gets a second line, `waiting <checkout>`,
# so that a second run in the same checkout is told the first is queued, not stuck.
test_gate_pass() {
    local who=$1 root=$2 pidfile=${3:-} dir g give_up note began now left chunk holders
    local said="" seen="" ended h step said_step="" last_note
    dir=$(test_gate_dir "$root")
    case $? in
        0) ;;
        1) echo "$who: $root is in no git repository: this run waits for no pre-PR run" >&2
           return 0 ;;
        *) echo "$who: git fails in $root, so the test gate cannot be found: ${dir:-no message};" \
               "fix the environment (nothing ran)" >&2
           return 2 ;;
    esac
    give_up=$(test_gate_seconds HG_TEST_GATE_GIVE_UP 10800) || return 2
    note=$(test_gate_seconds HG_TEST_GATE_NOTE_EVERY 600) || return 2
    if ! mkdir -p "$dir" 2>/dev/null || ! exec {g}<>"$dir/gate"; then
        echo "$who: the test gate $dir cannot be opened: this run does not wait for a pre-PR run" >&2
        return 0
    fi
    if ! flock -n -s "$g"; then
        began=$(date +%s)
        last_note=$began
        while :; do
            holders=$(test_gate_holders "$dir/gate" WRITE)
            # Let go between the two reads: no pre-PR run to wait for.
            if [ -z "$holders" ] && flock -n -s "$g"; then
                break
            fi
            if test_gate_own "$dir" "$holders" "$root" || test_gate_in_a_run "$dir/runs"; then
                # The pre-PR run's own steps, or a run inside an admitted one: no turnstile, no
                # runs lock of its own.
                exec {g}>&-
                [ -z "$said" ] || { [ -z "$pidfile" ] || echo $$ > "$pidfile"; }
                return 0
            fi
            now=$(date +%s)
            step=$(test_gate_state "$dir" "$holders" step) || step=""
            # The pre-PR run waited behind, verified: what it wrote last says how it ended.
            if h=$(test_gate_state "$dir" "$holders" pid); then seen=$h; fi
            if [ -z "$said" ]; then
                # The pid file first: a second run started on seeing the line below must
                # already be told this one is queued.
                [ -z "$pidfile" ] || printf '%s\nwaiting %s\n' $$ \
                    "$(test_gate_state "$dir" "$holders" checkout || echo "this repository")" > "$pidfile"
                echo "$who: WAITING: $(test_gate_describe_holder "$dir" "$holders") has the machine." \
                    "This run starts by itself when it ends; it gives up at" \
                    "$(test_gate_clock $((began + give_up))) (exit 75). Run this command in the" \
                    "background (a foreground call is cut at 600 s) and keep writing code meanwhile;" \
                    "do not kill either run, and do not run pytest directly." >&2
                said=1
                said_step=$step
            elif [ "$step" != "$said_step" ] && [ $((now - last_note)) -ge "$note" ]; then
                echo "$who: still waiting: the pre-PR run is at \"$step\" since" \
                    "$(test_gate_clock "$(test_gate_state "$dir" "$holders" step_since || echo "$now")")" >&2
                said_step=$step
                last_note=$now
            fi
            left=$((began + give_up - now))
            if [ "$left" -le 0 ]; then
                echo "$who: GAVE UP after $(test_gate_span "$give_up"): $(test_gate_describe_holder "$dir" "$holders")" \
                    "is still going; nothing ran; run this again later, in the background" >&2
                exec {g}>&-
                [ -z "$pidfile" ] || echo $$ > "$pidfile"
                return 75
            fi
            # It wakes four times per note period, and every 10 s at the least: a step change is
            # seen soon, and the note's own bound (above) is what limits the "still waiting"
            # lines. The 10 s is also the longest a stopped run lingers: a signal that lands
            # between bash's last look for one and its wait for the helper is acted on only
            # when the helper ends.
            chunk=$((note / 4))
            [ "$chunk" -ge 1 ] || chunk=1
            [ "$chunk" -le 10 ] || chunk=10
            [ "$left" -lt "$chunk" ] && chunk=$left
            # The helper that waits is started without fd 9 (smart-test's checkout lock) and
            # under WITH_PARENT: a waiting run killed or cut leaves no helper holding its
            # checkout locked, so the next run there starts at once.
            ${WITH_PARENT[@]+"${WITH_PARENT[@]}"} flock -s -w "$chunk" "$g" 9>&- && break
        done
        if [ -n "$said" ]; then
            now=$(date +%s)
            ended="ended at $(test_gate_clock "$now")"
            if [ -n "$seen" ] && [ "$(sed -n 's/^pid=//p' "$dir/state" 2>/dev/null)" = "$seen" ] \
                    && [ "$(sed -n 's/^step=//p' "$dir/state" 2>/dev/null)" = "gave way" ]; then
                ended="gave way at $(test_gate_clock "$now") (REFUSED at its start: the runs it waited for were still going)"
            fi
            echo "$who: the pre-PR run $ended; waited" \
                "$(test_gate_span $((now - began))); starting" >&2
            [ -z "$pidfile" ] || echo $$ > "$pidfile"
        fi
    fi
    exec {TEST_GATE_RUNS_FD}>>"$dir/runs"
    flock -s "$TEST_GATE_RUNS_FD"
    flock -u "$g"
    exec {g}>&-
    return 0
}

# ---- the pre-PR run's side (scripts/prepr) ----

# test_gate_take <checkout>: take the gate EXCLUSIVE for this shell's life, on
# TEST_GATE_FD. 0 taken; 3 another pre-PR run holds it (TEST_GATE_WHY names it); 1 no gate
# (TEST_GATE_WHY says why). Shared holders are runs inside the turnstile for milliseconds, so
# a failed take is retried; an exclusive holder is another pre-PR run.
test_gate_take() {
    local dir holders tries=0
    TEST_GATE_WHY=""
    dir=$(test_gate_dir "$1")
    case $? in
        0) ;;
        1) TEST_GATE_WHY="$1 is in no git repository"; return 1 ;;
        *) TEST_GATE_WHY="git fails in $1: ${dir:-no message}"; return 1 ;;
    esac
    if ! mkdir -p "$dir" 2>/dev/null || ! exec {TEST_GATE_FD}<>"$dir/gate"; then
        TEST_GATE_WHY="cannot open $dir/gate"
        return 1
    fi
    TEST_GATE_DIR=$dir
    while :; do
        holders=$(test_gate_holders "$dir/gate" WRITE)
        if [ -n "$holders" ]; then
            TEST_GATE_WHY="another pre-PR run of this repository is going: $(test_gate_describe_holder \
                "$dir" "$holders" | sed 's/^the pre-PR run of //')"
            exec {TEST_GATE_FD}>&-
            return 3
        fi
        flock -x -w 1 "$TEST_GATE_FD" && return 0
        tries=$((tries + 1))
        if [ $tries -ge 60 ]; then
            TEST_GATE_WHY="the test gate $dir/gate was not free in 60 s"
            exec {TEST_GATE_FD}>&-
            return 1
        fi
    done
}

# test_gate_step <name>: the state file, rewritten whole (a reader never sees half of it).
test_gate_step() {
    local now
    now=$(date +%s)
    : "${TEST_GATE_SINCE:=$now}"
    printf 'pid=%s\ncheckout=%s\nsince=%s\nstep=%s\nstep_since=%s\n' "$BASHPID" "$PWD" "$TEST_GATE_SINCE" \
        "$1" "$now" > "$TEST_GATE_DIR/state.$$" && mv -f "$TEST_GATE_DIR/state.$$" "$TEST_GATE_DIR/state"
}

# The runs that hold `runs` now, one entry per checkout (the directory the run was started
# in): "<dir> (<script> since HH:MMZ); ...". Read from the kernel, like the gate's holder.
test_gate_live_runs() {
    local p cwd start name btime tck seen=""
    btime=$(awk '/^btime/ { print $2 }' /proc/stat)
    tck=$(getconf CLK_TCK 2>/dev/null || echo 100)
    for p in $(test_gate_holders "$1" READ); do
        cwd=$(readlink "/proc/$p/cwd" 2>/dev/null) || continue
        start=$(sed 's/.*) //' "/proc/$p/stat" 2>/dev/null | cut -d' ' -f20) || continue
        # The script the run is: the first argument naming one, else the program.
        name=$(tr '\0' '\n' < "/proc/$p/cmdline" 2>/dev/null \
            | grep -m1 -oE '(smart-test|typed-self-map|check-package-coverage|measure-arms)$') \
            || name=$(basename "$(tr '\0' '\n' < "/proc/$p/cmdline" 2>/dev/null | head -1)")
        echo "$start|$cwd|$name"
    done | sort -t'|' -k1,1n | while IFS='|' read -r start cwd name; do
        [[ " $seen " == *" $cwd "* ]] && continue
        seen="$seen $cwd"
        printf '%s (%s since %s); ' "$cwd" "$name" "$(test_gate_clock $((btime + start / tck)))"
    done
}
