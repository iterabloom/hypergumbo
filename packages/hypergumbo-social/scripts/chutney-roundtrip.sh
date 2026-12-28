#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# ------------------------------------------------------------------
# chutney-roundtrip.sh: publish and pull through a private onion router network.
#
# What it proves: `hypergumbo social publish --via-onion` reaches two relays
# that run as v3 onion services, both relays store the envelope, and
# `hypergumbo social pull` installs it from their repositories, both as
# plain directories and as file:// git mirrors. Every onion router node runs on
# this machine; chutney (the onion router's own test-network tool) builds the network,
# so nothing here touches the live onion router network.
#
# What it needs, none of which it installs:
#   * the onion router and its certificate tool on PATH (install the onion
#     router from your system's packages);
#   * git, and network access to github.com for the one chutney clone;
#   * hypergumbo-core and hypergumbo-social installed in the active Python
#     (`pip install -e packages/hypergumbo-core -e packages/hypergumbo-social`).
#
# chutney comes from its own repository at a pinned commit. Never
# `pip install chutney`: that name on PyPI is an unrelated project.
#
# Usage:
#   packages/hypergumbo-social/scripts/chutney-roundtrip.sh [WORK_DIR]
#
# WORK_DIR (default: a new temporary directory) receives the chutney
# checkout, the network's data, both relay repositories and an isolated
# home for the publishing user. It is kept afterwards for inspection.
# Exit 0 means every check passed; anything else names the failed step.
# ------------------------------------------------------------------
set -euo pipefail

CHUTNEY_REPO="https://github.com/torproject/chutney"
CHUTNEY_COMMIT="62b54a55215c94eb14adc22c5acd17b2ada04b76"
RELAY_A_PORT="${RELAY_A_PORT:-47471}"
RELAY_B_PORT="${RELAY_B_PORT:-47472}"
BOOTSTRAP_SECONDS="${BOOTSTRAP_SECONDS:-300}"

step() { printf '\n== %s\n' "$*"; }
fail() { printf 'FAILED: %s\n' "$*" >&2; exit 1; }

for tool in tor tor-gencert git python3 hypergumbo-social-relay; do
    command -v "$tool" >/dev/null || fail "$tool is not on PATH"
done
python3 -c 'import hypergumbo_social' 2>/dev/null \
    || fail "hypergumbo_social is not importable; install packages/hypergumbo-social"

WORK="${1:-$(mktemp -d -t hg-social-chutney.XXXXXX)}"
mkdir -p "$WORK"
WORK="$(cd "$WORK" && pwd)"
CHUTNEY="$WORK/chutney"
export CHUTNEY_DATA_DIR="$WORK/net"
echo "work directory: $WORK"

RELAY_PIDS=()
cleanup() {
    status=$?
    for pid in "${RELAY_PIDS[@]}"; do kill -INT "$pid" 2>/dev/null || true; done
    if [[ -x "$CHUTNEY/chutney" && -d "$CHUTNEY_DATA_DIR/nodes" ]]; then
        "$CHUTNEY/chutney" stop "$CHUTNEY/networks/hypergumbo-social" >/dev/null 2>&1 || true
    fi
    echo "work directory kept: $WORK"
    exit "$status"
}
trap cleanup EXIT

step "chutney at $CHUTNEY_COMMIT"
if [[ ! -d "$CHUTNEY/.git" ]]; then
    git clone --quiet "$CHUTNEY_REPO" "$CHUTNEY"
fi
git -C "$CHUTNEY" -c advice.detachedHead=false checkout --quiet "$CHUTNEY_COMMIT"
[[ "$(git -C "$CHUTNEY" rev-parse HEAD)" == "$CHUTNEY_COMMIT" ]] || fail "chutney is not at the pinned commit"

step "network: 3 authorities, 5 relays, 1 client, 2 onion services"
# chutney's own hs-v3.tmpl forwards every onion service to the same local
# port, so each relay gets a template of its own.
for name in a b; do
    port_var="RELAY_${name^^}_PORT"
    cat > "$CHUTNEY/torrc_templates/hg-social-$name.tmpl" <<EOF
\${include:common.i}
SocksPort 0
Address \$ip
HiddenServiceDir \${dir}/hidden_service
HiddenServiceVersion 3
HiddenServicePort 80 127.0.0.1:${!port_var}
EOF
done
cat > "$CHUTNEY/networks/hypergumbo-social" <<'EOF'
Authority = Node(tag="a", authority=1, relay=1, torrc="authority.tmpl")
ExitRelay = Node(tag="r", relay=1, exit=1, torrc="relay.tmpl")
Client = Node(tag="c", client=1, torrc="client.tmpl", launch_phase=2)
RelayA = Node(tag="h", hs=1, torrc="hg-social-a.tmpl", launch_phase=2)
RelayB = Node(tag="i", hs=1, torrc="hg-social-b.tmpl", launch_phase=2)
NODES = Authority.getN(3) + ExitRelay.getN(5) + Client.getN(1) + RelayA.getN(1) + RelayB.getN(1)
ConfigureNodes(NODES)
EOF

step "two relays on 127.0.0.1:$RELAY_A_PORT and :$RELAY_B_PORT"
for name in a b; do
    port_var="RELAY_${name^^}_PORT"
    hypergumbo-social-relay --repo "$WORK/relay-$name" \
        --port "${!port_var}" --batch-seconds 2 >"$WORK/relay-$name.log" 2>&1 &
    RELAY_PIDS+=("$!")
done
sleep 2
for pid in "${RELAY_PIDS[@]}"; do kill -0 "$pid" 2>/dev/null || fail "a relay did not start (see $WORK/relay-*.log)"; done

step "start the network and wait for it to bootstrap (up to ${BOOTSTRAP_SECONDS}s)"
NET="$CHUTNEY/networks/hypergumbo-social"
"$CHUTNEY/chutney" configure "$NET"
"$CHUTNEY/chutney" start "$NET"
CHUTNEY_START_TIME="$BOOTSTRAP_SECONDS" "$CHUTNEY/chutney" wait_for_bootstrap "$NET" \
    || fail "the network did not bootstrap"

onion_of() {
    local file
    file=$(ls "$CHUTNEY_DATA_DIR"/nodes/*"$1"/hidden_service/hostname 2>/dev/null | head -1)
    [[ -n "$file" ]] || fail "no onion hostname for node tag $1"
    tr -d '\n' < "$file"
}
ONION_A=$(onion_of h)
ONION_B=$(onion_of i)
CLIENT_TORRC=$(ls "$CHUTNEY_DATA_DIR"/nodes/*c/torrc | head -1)
SOCKS_PORT=$(awk '$1 == "SocksPort" {print $2; exit}' "$CLIENT_TORRC")
[[ -n "$SOCKS_PORT" ]] || fail "no SocksPort in $CLIENT_TORRC"
echo "relay a: $ONION_A"
echo "relay b: $ONION_B"
echo "client SOCKS port: $SOCKS_PORT"

step "publish from an isolated home"
export HOME="$WORK/home"
export XDG_CONFIG_HOME="$HOME/.config" XDG_CACHE_HOME="$HOME/.cache"
mkdir -p "$HOME"
hg() { python3 -m hypergumbo_core social "$@"; }
hg init
ME=$(hg whoami)
hg relays add "$ONION_A"
hg relays add "$ONION_B"
cat > "$WORK/overlay.yaml" <<'EOF'
summaries:
  - function: "chutney_roundtrip.example"
    param_to_return: {0: true}
EOF
# Onion services can take a while to become reachable after bootstrap. The
# overlay is the fixed text above, so the secret scan is skipped: this script
# tests the transport, and need not depend on gitleaks being installed.
published=""
for attempt in 1 2 3 4 5 6; do
    if hg publish "$WORK/overlay.yaml" --family function_summaries \
        --applies-to convention:python --without-secret-scan --via-onion --socks "127.0.0.1:$SOCKS_PORT" --timeout 60 --yes; then
        published=yes
        break
    fi
    echo "attempt $attempt did not reach both relays; retrying in 20s"
    sleep 20
done
[[ -n "$published" ]] || fail "publish over the chutney network"

step "both relays stored it"
for pid in "${RELAY_PIDS[@]}"; do kill -INT "$pid"; done
for pid in "${RELAY_PIDS[@]}"; do wait "$pid" || true; done
RELAY_PIDS=()
for name in a b; do
    count=$(find "$WORK/relay-$name/feeds/$ME" -name '*.json' | wc -l)
    [[ "$count" -ge 1 ]] || fail "relay $name holds no envelope from $ME"
    git -C "$WORK/relay-$name" log --oneline -1 >/dev/null || fail "relay $name has no commit"
    if grep -rq "127.0.0.1" "$WORK/relay-$name/feeds"; then fail "relay $name stored an address"; fi
done

step "pull: from the directories, then from the git mirrors"
hg follow "$ME"
hg pull --from-dir "$WORK/relay-a" --from-dir "$WORK/relay-b"
ls "$XDG_CONFIG_HOME"/hypergumbo/function_summaries.d/00-social--* >/dev/null \
    || fail "pull --from-dir installed nothing"
rm -f "$XDG_CONFIG_HOME"/hypergumbo/function_summaries.d/00-social--*
hg relays remove "$ONION_A"
hg relays remove "$ONION_B"
hg relays add "$ONION_A" --mirror "file://$WORK/relay-a"
hg relays add "$ONION_B" --mirror "file://$WORK/relay-b"
hg pull --from-git
ls "$XDG_CONFIG_HOME"/hypergumbo/function_summaries.d/00-social--* >/dev/null \
    || fail "pull --from-git installed nothing"

step "round trip passed"
