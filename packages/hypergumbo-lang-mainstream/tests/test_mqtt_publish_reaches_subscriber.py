# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/_mqtt_sites.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/_mqtt_topics.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/_registration_sites.py
"""A slice crosses MQTT, from a backend's publish to the firmware's callback.

One repository, surveyed once by the real analyzers: a Python backend that
commands devices through AWS IoT, the C++ firmware that receives the commands
and reports state, a Python service and a TypeScript dashboard that read the
state. Each subscriber has a neighbour a wrong join would reach: another topic
of the same device, a Redis channel and an emitter event of the same name.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

FILES = {
    "backend/commands.py": (
        "import boto3\n"
        "import redis\n"
        'iot = boto3.client("iot-data")\n'
        "cache = redis.Redis()\n"
        "def send_command(device_id, body):\n"
        '    iot.publish(topic=f"devices/{device_id}/cmd", qos=1, payload=body)\n'
        "def send_config(device_id, body):\n"
        '    iot.publish(topic=f"devices/{device_id}/config", payload=body)\n'
        "def send_cached(body):\n"
        '    cache.publish("devices/7/cmd", body)\n'
    ),
    "firmware/main.cpp": (
        "#include <PubSubClient.h>\n"
        '#define CMD_TOPIC "devices/+/cmd"\n'
        "WiFiClient net;\n"
        "PubSubClient client(net);\n"
        "void setRelay(int on) { digitalWrite(4, on); }\n"
        "void onCommand(char* topic, byte* payload, unsigned int length) {\n"
        "  setRelay(payload[0]);\n"
        "}\n"
        "void reconnect() { client.subscribe(CMD_TOPIC); }\n"
        "void setup() { client.setCallback(onCommand); }\n"
        "void reportState(const char* id) {\n"
        '  char topic[64]; snprintf(topic, sizeof(topic), "devices/%s/state", id);\n'
        '  client.publish(topic, "on");\n'
        "}\n"
    ),
    "service/states.py": (
        "import paho.mqtt.client as mqtt\n"
        "class States:\n"
        "    def __init__(self):\n"
        "        self.client = mqtt.Client()\n"
        "        self.client.on_connect = self.on_connect\n"
        "        self.client.on_message = self.on_message\n"
        "    def on_connect(self, client, userdata, flags, rc):\n"
        '        client.subscribe("devices/+/state")\n'
        "    def on_message(self, client, userdata, msg):\n"
        "        save_state(msg)\n"
        "def save_state(msg):\n"
        "    print(msg)\n"
    ),
    "web/dashboard.ts": (
        'import mqtt from "mqtt";\n'
        'import { EventEmitter } from "events";\n'
        'const client = mqtt.connect("wss://broker");\n'
        "const bus = new EventEmitter();\n"
        "function drawState(payload: Buffer) { console.log(payload); }\n"
        "function drawCommand(payload: Buffer) { console.log(payload); }\n"
        'client.subscribe("$share/web/devices/#");\n'
        'client.on("message", (topic, payload) => { drawState(payload); });\n'
        'bus.on("devices/7/cmd", drawCommand);\n'
    ),
}


@pytest.fixture(scope="module")
def surveyed(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from hypergumbo_core.cli import run_behavior_map

    root = tmp_path_factory.mktemp("mqtt") / "app"
    for name, text in FILES.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    out = root.parent / "map.json"
    run_behavior_map(repo_root=root, out_path=out, include_sketch_precomputed=False)
    return out


def _slice(surveyed: Path, entry: str, *flags: str) -> set[str]:
    from hypergumbo_core.cli import main

    names = {n["id"]: n["name"].split(".")[-1] for n in json.loads(surveyed.read_text())["nodes"]}
    (entry_id,) = (i for i, name in names.items() if name == entry)
    out = surveyed.parent / "slice.json"
    assert main(["slice", str(surveyed.parent / "app"), "--input", str(surveyed),
                 "--entry", entry_id, "--out", str(out), *flags]) == 0
    return {names[i] for i in json.loads(out.read_text())["feature"]["node_ids"]}


@pytest.mark.parametrize("sender, reached, missed", [
    # Python to C++, into the callback's body; the dashboard reads all of it.
    ("send_command", {"onCommand", "setRelay", "drawState"}, {"save_state", "drawCommand"}),
    ("send_config", {"drawState"}, {"onCommand", "save_state"}),
    # C++ to Python and TypeScript.
    ("reportState", {"on_message", "save_state", "drawState"}, {"onCommand", "drawCommand"}),
    # A Redis channel of the same name.
    ("send_cached", set(), {"onCommand", "save_state", "drawState"}),
])
def test_a_forward_slice_reaches_the_handlers_body(
    surveyed: Path, sender: str, reached: set[str], missed: set[str],
) -> None:
    found = _slice(surveyed, sender)
    assert reached <= found
    assert not missed & found


@pytest.mark.parametrize("receiver, senders, others", [
    ("setRelay", {"onCommand", "send_command"}, {"send_config", "send_cached", "reportState"}),
    ("save_state", {"on_message", "reportState"}, {"send_command", "send_config"}),
    ("drawCommand", set(), {"send_command", "send_cached"}),
])
def test_a_reverse_slice_finds_the_publishers(
    surveyed: Path, receiver: str, senders: set[str], others: set[str],
) -> None:
    found = _slice(surveyed, receiver, "--reverse")
    assert senders <= found
    assert not others & found
