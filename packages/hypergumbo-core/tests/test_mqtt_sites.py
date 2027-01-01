# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/_mqtt_sites.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/message_queue.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/_client_source.py
"""Which calls are an MQTT client's, on which topic, and who handles them.

Each test writes files and reads the message-queue linker's nodes. A publish is
``pub <topic>``, a subscription ``sub <filter> -> <handler>``: the handler as
written, ``def:<line>`` for a method of the object, ``?`` when it is not known.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.linkers.message_queue import link_message_queues

PAHO = "import paho.mqtt.client as mqtt\n"
AWS = "import boto3\niot = boto3.client('iot-data')\n"
JS = "const mqtt = require('mqtt');\nconst client = mqtt.connect('mqtt://h');\n"
TS = "import mqtt, { MqttClient } from 'mqtt';\n"
CPP = "#include <PubSubClient.h>\nWiFiClient net;\nPubSubClient client(net);\n"


def _nodes(tmp_path: Path, name: str, source: str) -> set[str]:
    """The MQTT nodes of a file; those of another broker by their own name."""
    (tmp_path / name).write_text(source)
    shown = set()
    for symbol in link_message_queues(tmp_path).symbols:
        meta = symbol.meta or {}
        topic = symbol.name.split(":", 2)[2]
        if meta["queue_type"] != "mqtt":
            shown.add(symbol.name)
        elif meta["message_type"] == "publish":
            shown.add(f"pub {topic}")
        else:
            handler = {
                "registered": meta.get("handler_argument"), "unresolved": "?",
                "declared": f"def:{symbol.span.start_line}",
            }[meta["receive_form"]]
            shown.add(f"sub {topic} -> {handler}")
    return shown


@pytest.mark.parametrize("source, nodes", [
    # How a client is made, held and passed.
    ("c = mqtt.Client()\nc.publish('a/b', 1)\n", {"pub a/b"}),
    ("from paho.mqtt.client import Client as C\nc = C()\nc.publish(topic='a/b')\n", {"pub a/b"}),
    ("import paho.mqtt.client\nc = paho.mqtt.client.Client()\nc.publish('a/b')\n", {"pub a/b"}),
    ("def f(c: mqtt.Client):\n    c.publish('a/b')\n", {"pub a/b"}),
    ("def f(*, c: mqtt.Client | None):\n    c.publish('a/b')\n", {"pub a/b"}),
    ("class A:\n  def __init__(self, c: mqtt.Client):\n    self.c = None\n    self.c = c\n"
     "  def f(self):\n    self.c.publish('a/b')\n", {"pub a/b"}),
    ("from paho.mqtt import publish\npublish.single('a/b', 1, hostname='h')\n", {"pub a/b"}),
    # Not shown to be a client, whatever it is called.
    ("def f(client):\n    client.hub.publish('a/b')\n", set()),
    ("def f(mqtt_client: Bus):\n    mqtt_client.hub.publish('a/b')\n", set()),
    ("def f():\n    mqtt_bus.publish('a/b')\n", set()),
    ("bus = mqtt.Client() if on else Bus()\nbus.publish('a/b')\n", set()),
    ("bus = mqtt.Client()\nbus = Bus()\nbus.publish('a/b')\n", set()),
    ("for bus in buses:\n    bus.publish('a/b')\n", set()),
    ("a = b\nb = a\na.publish('a/b')\n", set()),
    ("make().publish('a/b')\n", set()),
    # A Redis client beside it stays one.
    ("import redis\nr = redis.Redis()\nc = mqtt.Client()\nr.publish('a/b', 1)\n"
     "c.publish('a/c', 1)\n", {"redis:publish:a/b", "pub a/c"}),
    # A call with nothing to read.
    ("c = mqtt.Client()\nc.publish()\nc.message_callback_add('a/b')\nc.loop()\n", set()),
])
def test_a_python_client(tmp_path: Path, source: str, nodes: set[str]) -> None:
    assert _nodes(tmp_path, "a.py", PAHO + source) == nodes


@pytest.mark.parametrize("source, nodes", [
    (AWS + "iot.publish(topic='a/b', payload=b'')\n", {"pub a/b"}),
    ("import boto3\nclass A:\n  def __init__(self):\n"
     "    self.iot = boto3.session.Session().client('iot-data')\n"
     "  def f(self):\n    self.iot.publish(topic='a/b')\n", {"pub a/b"}),
    ("import boto3\nsns = boto3.client('sns')\nsns.publish(topic='a/b')\nother = 'iot-data'\n", set()),
    ("iot = registry.client('iot-data')\niot.publish(topic='a/b')\n", set()),
    ("import boto3\nx = boto3.client()\nx.publish('iot-data')\n", set()),
    ("iot-data = (\n", set()),
])
def test_an_aws_iot_client(tmp_path: Path, source: str, nodes: set[str]) -> None:
    assert _nodes(tmp_path, "a.py", source) == nodes


@pytest.mark.parametrize("source, topic", [
    ("iot.publish(topic=f'devices/{i}/cmd')", "devices/{}/cmd"),
    ("iot.publish(topic='devices/' + i + '/cmd')", "devices/{}/cmd"),
    ("iot.publish(topic='devices/%s/cmd' % i)", "devices/{}/cmd"),
    ("iot.publish(topic='%s/%d%%/cmd' % (ROOT, i))", "fleet/{}%/cmd"),
    ("iot.publish(topic='{}/{}/cmd'.format(ROOT, i))", "fleet/{}/cmd"),
    ("iot.publish(topic='{r}/{}/{}/cmd'.format(ROOT, r=i))", "{}/fleet/{}/cmd"),
    ("iot.publish(topic=f'{ROOT}/cmd')", "fleet/cmd"),
    ("iot.publish(topic=f'{ROOT:>9}/cmd')", "{}/cmd"),
    ("t = f'{ROOT}/{i}'\n    iot.publish(topic=t)", "fleet/{}"),
    ("iot.publish(topic=ROOT)", "fleet"),
    # Not one value, or not known: the text written there.
    ("t = 'a/b'\n    t += i\n    iot.publish(topic=t)", "t"),
    ("iot.publish(topic=i)", "i"),
    ("iot.publish(topic=settings.TOPIC)", "settings.TOPIC"),
    ("iot.publish(topic=topic_of(i))", "topic_of(i)"),
    ("a = b\n    b = a\n    iot.publish(topic=a)", "a"),
])
def test_a_python_topic(tmp_path: Path, source: str, topic: str) -> None:
    body = AWS + "ROOT = 'fleet'\ndef f(i):\n    " + source + "\n"
    assert _nodes(tmp_path, "a.py", body) == {f"pub {topic}"}


@pytest.mark.parametrize("source, nodes", [
    # One handler for every subscription of the client.
    ("c = mqtt.Client()\nc.on_message = got\nc.subscribe('a/b')\nc.subscribe([('a/c', 0), 'a/d'])\n"
     "c.subscribe(('a/e', 1))\n",
     {"sub a/b -> got", "sub a/c -> got", "sub a/d -> got", "sub a/e -> got"}),
    # Subscribed in on_connect, where paho passes the client.
    ("def joined(cl, data, flags, rc):\n    cl.subscribe('a/b')\n    data.subscribe('a/x')\n"
     "def main():\n    c = mqtt.Client()\n    c.on_connect = joined\n    c.on_message = got\n",
     {"sub a/b -> got", "redis:subscribe:a/x"}),
    # The same parameter of a function no client is given.
    ("def joined(cl, data):\n    cl.subscribe('a/b')\nc = mqtt.Client()\nc.on_message = got\n",
     {"redis:subscribe:a/b"}),
    # A method of the object, at its ``def``.
    ("class A:\n  def __init__(self):\n    self.c = mqtt.Client()\n"
     "    self.c.on_connect = self.joined\n    self.c.on_message = self.got\n"
     "  def joined(self, c, *a):\n    c.subscribe('a/b')\n  def got(self, c, d, m):\n    pass\n",
     {"sub a/b -> def:9"}),
    # Another class's method of that name, a field that holds a function.
    ("class B:\n  def got(self): pass\nclass A:\n  def f(self):\n    c = mqtt.Client()\n"
     "    c.on_message = self.got\n    c.subscribe('a/b')\n", {"sub a/b -> ?"}),
    ("class A:\n  def got(self): pass\n  def f(self):\n    self.got = other\n"
     "    c = mqtt.Client()\n    c.on_message = self.got\n    c.subscribe('a/b')\n",
     {"sub a/b -> ?"}),
    # No handler, two, or an expression.
    ("c = mqtt.Client()\nc.subscribe('a/b')\n", {"sub a/b -> ?"}),
    ("c = mqtt.Client()\nc.on_message = f\nc.on_message = g\nc.subscribe('a/b')\n",
     {"sub a/b -> ?"}),
    ("c = mqtt.Client()\nc.on_message = lambda *a: f(a)\nc.subscribe('a/b')\n", {"sub a/b -> ?"}),
    # Two clients: each has its own handler.
    ("def one():\n    c = mqtt.Client()\n    c.on_message = f\n    c.subscribe('a/b')\n"
     "def two():\n    c = mqtt.Client()\n    c.on_message = g\n    c.subscribe('a/c')\n",
     {"sub a/b -> f", "sub a/c -> g"}),
    # A filter with a handler of its own.
    ("c = mqtt.Client()\nc.on_message = f\nc.message_callback_add('a/b', g)\nc.subscribe('a/#')\n"
     "c.message_callback_add(sub='a/c', callback=h)\n",
     {"sub a/# -> f", "sub a/b -> g", "sub a/c -> h"}),
    # A filter that is not known has no handler to be crossed to.
    ("c = mqtt.Client()\nc.on_message = f\nc.subscribe(topic)\nc.subscribe(f'a/{i}')\n",
     {"sub topic -> ?", "sub a/{} -> f"}),
])
def test_a_python_subscription(tmp_path: Path, source: str, nodes: set[str]) -> None:
    assert _nodes(tmp_path, "a.py", PAHO + source) == nodes


@pytest.mark.parametrize("source, nodes", [
    (JS + "client.publish('a/b', x);\nclient?.publishAsync(`d/${id}/c`, x);\n",
     {"pub a/b", "pub d/{}/c"}),
    ("import * as m from 'mqtt';\nlet c;\nc = m.connect(u);\nc.publish('a/b');\n", {"pub a/b"}),
    ("import { connectAsync as open } from 'mqtt';\nconst c = await open(u);\nc.publish('a/b');\n",
     {"pub a/b"}),
    ("const { connect: open } = require('async-mqtt');\nconst c = open(u);\nc.publish('a/b');\n",
     {"pub a/b"}),
    (TS + "function f(c: MqttClient) { c.publish('a/b'); }\n", {"pub a/b"}),
    (TS + "let c: mqtt.MqttClient | null = null;\nc = mqtt.connect(u);\nc!.publish('a/b');\n",
     {"pub a/b"}),
    (TS + "class A {\n  private c?: MqttClient;\n  constructor() { this.c = mqtt.connect(u); }\n"
     "  stop() { this.c = undefined; }\n  f() { this.c.publish('a/b'); }\n}\n", {"pub a/b"}),
    (TS + "class A {\n  c = mqtt.connect(u);\n  f() { this.c.publish('a/b'); }\n}\n", {"pub a/b"}),
    (TS + "class A {\n  constructor(c: MqttClient) { this.c = c; }\n"
     "  f() { this.c.publish('a/b'); }\n}\n", {"pub a/b"}),
    # Another library's object, and a name the file binds to one as well.
    (JS + "const bus = new EventEmitter();\nbus.publish('a/b');\n", set()),
    (JS + "function f(client) { client.publish('a/b'); }\n", {"redis:publish:a/b"}),
    (TS + "class A {\n  c: MqttClient;\n  f() { this.c = new Bus(); this.c.publish('a/b'); }\n}\n",
     set()),
    ("import { MqttClient } from './mine';\nfunction f(c: MqttClient) { c.publish('a/b'); }\n",
     set()),
    (JS.replace("'mqtt'", "'./mqtt'") + "client.publish('a/b');\n", {"redis:publish:a/b"}),
    # Two clients under one name, or two libraries in one file.
    (JS + "const r = new Redis();\nr.publish('a/c');\nclient.publish('a/b');\n",
     {"pub a/b", "redis:publish:a/c"}),
    (JS + "client.publish();\nclient.on();\nclient.publish(\n", set()),
])
def test_a_js_client(tmp_path: Path, source: str, nodes: set[str]) -> None:
    assert _nodes(tmp_path, "a.ts", source) == nodes


@pytest.mark.parametrize("source, topic", [
    ("client.publish('d/' + id + '/c');", "d/{}/c"),
    ("client.publish('d/' + String(f(g(id))) + '/c');", "d/{}/c"),
    ("client.publish(`${ROOT}/c`);", "fleet/c"),
    ("const t = `${ROOT}/${id}/c`;\n  client.publish(t);", "fleet/{}/c"),
    ("const t = on ? 'a/b' : 'a/c';\n  client.publish(t);", "t"),
    ("const t = 'a/b' + i;\n  { const t = 'a/c' + i; }\n  client.publish(t);", "t"),
    ("client.publish(TOPICS.cmd);", "TOPICS.cmd"),
    ("const a = b + '';\n  const b = a + '';\n  client.publish(a);", "a"),
])
def test_a_js_topic(tmp_path: Path, source: str, topic: str) -> None:
    body = JS + "const ROOT = 'fleet';\nfunction f(id) {\n  " + source + "\n}\n"
    assert _nodes(tmp_path, "a.js", body) == {f"pub {topic}"}


@pytest.mark.parametrize("source, nodes", [
    (JS + "client.on('connect', () => { client.subscribe('a/b'); });\nclient.on('message', got);\n",
     {"sub a/b -> got"}),
    (JS + "client.on('message', (t, p) => { use(p); });\nclient.subscribe(['a/b', `c/${d}`], cb);\n",
     {"sub a/b -> <inline>", "sub c/{} -> <inline>"}),
    (JS + "client.on('message', got);\n"
     "client.subscribe({'a/b': {qos: 1}, a: {qos: 0}, [`c/${d}`]: {qos: 0}, ...more});\n",
     {"sub a/b -> got", "sub a -> got", "sub c/{} -> got"}),
    # Every listener of ``message`` is called, and no other.
    (JS + "client.on('message', f);\nclient.on('message', g);\nclient.subscribe('a/b');\n"
     "client.on('error', h);\n", {"sub a/b -> f", "sub a/b -> g"}),
    (JS + "client.on('message', wrap(f));\nclient.subscribe('a/b', f);\n", {"sub a/b -> ?"}),
    # Two clients in one file.
    (JS + "const other = mqtt.connect('mqtt://i');\nclient.on('message', f);\n"
     "other.on('message', g);\nclient.subscribe('a/b');\nother.subscribe('a/c');\n",
     {"sub a/b -> f", "sub a/c -> g"}),
    # And under one name: whose handler is whose is not known.
    ("const mqtt = require('mqtt');\n"
     "function one() { const c = mqtt.connect(u); c.on('message', f); c.subscribe('a/b'); }\n"
     "function two() { const c = mqtt.connect(u); c.on('message', g); c.subscribe('a/c'); }\n",
     {"sub a/b -> ?", "sub a/c -> ?"}),
])
def test_a_js_subscription(tmp_path: Path, source: str, nodes: set[str]) -> None:
    assert _nodes(tmp_path, "a.js", source) == nodes


@pytest.mark.parametrize("source, nodes", [
    ('void f() { client.publish("a/b", "1"); client.subscribe("a/c", 1); }\n'
     "void s() { client.setCallback(got); }\n", {"pub a/b", "sub a/c -> got"}),
    ("void s(PubSubClient &other) { other.setCallback(&app::got); "
     'other.subscribe("a/b"); client.subscribe("a/c"); }\n',
     {"sub a/b -> &app::got", "sub a/c -> ?"}),
    ("struct N { PubSubClient* mq = new PubSubClient(net);\n"
     '  void f() { this->mq->publish("a/b", x); mq->beginPublish("a/c", 1, false); } };\n',
     {"pub a/b", "pub a/c"}),
    # Two handlers, a lambda, a name that is two clients or something else too.
    ('void s() { client.setCallback(f); client.setCallback(g); client.subscribe("a/b"); }\n',
     {"sub a/b -> ?"}),
    ('void s() { client.setCallback([](char* t) { f(t); }); client.subscribe("a/b"); }\n',
     {"sub a/b -> ?"}),
    ('void s(PubSubClient& client) { client.setCallback(f); client.subscribe("a/b"); }\n',
     {"sub a/b -> ?"}),
    ('void s(RedisClient& client) { client.publish("a/b", "1"); }\n', set()),
    ('void s() { bus.publish("a/b", "1"); redis.publish("a/c", "1"); client.publish(); }\n', set()),
    # A comment is no code.
    ('// client.publish("a/b", "1");\n', set()),
])
def test_a_cpp_client(tmp_path: Path, source: str, nodes: set[str]) -> None:
    assert _nodes(tmp_path, "a.cpp", CPP + source) == nodes


def test_a_cpp_file_without_the_header_has_no_client(tmp_path: Path) -> None:
    source = 'class PubSubClient;\nPubSubClient client;\nvoid f() { client.publish("a/b"); }\n'
    assert _nodes(tmp_path, "a.cpp", source) == set()
    assert _nodes(tmp_path, "b.h", "#pragma once\n#include <PubSubClient.h>\n" + source) == {
        "pub a/b"}


@pytest.mark.parametrize("before, body, topic", [
    ('#define ROOT "fleet"\n#define CMD ROOT "/cmd"\n', "publish(CMD, x);", "fleet/cmd"),
    ('#define ROOT "fleet"\n', 'publish(ROOT "/cmd", x);', "fleet/cmd"),
    ('const char* T = "a/b";\n', "publish(T, x);", "a/b"),
    ('static const char T[] PROGMEM = "a/b";\n', "publish(T, x);", "T"),
    ('static const char T[] = "a/b";\n', "publish_P(T, x);", "a/b"),
    ("", 'publish(("d/" + String(ESP.getChipId(), HEX) + "/c").c_str(), x);', "d/{}/c"),
    ("", 'publish((String("d/") + id + F("/c")).c_str(), x);', "d/{}/c"),
    ("", 'String t = "d/" + id; client.publish(t.c_str(), x);', "d/{}"),
    ("", 'String t = "d/"; t += "x/y"; client.publish(t.c_str(), x);', "t.c_str()"),
    ('#define ROOT "fleet"\n',
     'char t[64]; snprintf(t, sizeof(t), "%s/%d/c", ROOT, id); client.publish(t, x);',
     "fleet/{}/c"),
    ("", 'char t[64]; sprintf(t, "d/%s/c", id); client.publish(t, x);', "d/{}/c"),
    ("", 'char t[64]; sprintf(t, "a/b"); strcat(t, id); client.publish(t, x);', "t"),
    ("", "char t[64]; snprintf(t, 64); client.publish(t, x);", "t"),
    # The last write before the call, in its own function.
    ("", 'char t[9]; sprintf(t, "a/b"); use(t); sprintf(t, "a/c"); client.publish(t, x);', "a/c"),
    ('void g() {\n  char t[9]; sprintf(t, "a/b");\n}\nvoid h() {\n  char t[9]; sprintf(t, "a/c");\n}\n',
     "publish(t, x);", "t"),
    # A parameter hides the constant of its name.
    ('const char* id = "a/b";\n', "publish(id, x);", "id"),
    ("", "publish(cfg->topic, x);", "cfg->topic"),
    ("#define A B\n#define B A\n", "publish(A, x);", "A"),
])
def test_a_cpp_topic(tmp_path: Path, before: str, body: str, topic: str) -> None:
    call = body if "client." in body else f"client.{body}"
    source = CPP + before + "void f(const char* id) {\n  " + call + "\n}\n"
    assert _nodes(tmp_path, "a.cpp", source) == {f"pub {topic}"}


def _edges(tmp_path: Path) -> dict[tuple[str, str], tuple[float, str, str | None, str]]:
    result = link_message_queues(tmp_path)
    names = {symbol.id: symbol.name for symbol in result.symbols}
    return {
        (names[e.src], names[e.dst]):
            (round(e.confidence, 2), e.evidence_type, e.meta["topic"], e.meta["topic_type"])
        for e in result.edges}


def test_a_publish_is_linked_to_the_filters_that_receive_it(tmp_path: Path) -> None:
    (tmp_path / "cloud.py").write_text(
        AWS + "def send(i):\n    iot.publish(topic=f'devices/{i}/cmd')\n"
        "    iot.publish(topic='fleet/all/cmd')\n    iot.publish(topic=i)\n")
    (tmp_path / "fw.cpp").write_text(
        CPP + 'void on() { client.subscribe("devices/+/cmd"); client.subscribe("fleet/#");\n'
        '  client.subscribe("devices/+/state"); client.subscribe("#"); client.subscribe(i); }\n')
    (tmp_path / "local.py").write_text(
        PAHO + "import redis\nredis.subscribe('fleet/all/cmd')\n"
        "c = mqtt.Client()\nc.subscribe('fleet/+/cmd')\n")
    assert _edges(tmp_path) == {
        ("mqtt:publish:devices/{}/cmd", "mqtt:subscribe:devices/+/cmd"):
            (0.55, "variable_match", None, "pattern"),
        ("mqtt:publish:fleet/all/cmd", "mqtt:subscribe:fleet/#"):
            (0.8, "topic_match", "fleet/all/cmd", "literal"),
        ("mqtt:publish:fleet/all/cmd", "mqtt:subscribe:fleet/+/cmd"):
            (0.9, "topic_match", "fleet/all/cmd", "literal"),
    }


def test_a_message_goes_to_the_handler_of_its_own_filter(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text(
        PAHO + "c = mqtt.Client()\nc.on_message = f\nc.message_callback_add('a/b', g)\n"
        "c.subscribe('a/#')\nc.publish('a/b')\nc.publish('a/c')\n")
    assert set(_edges(tmp_path)) == {
        ("mqtt:publish:a/b", "mqtt:subscribe:a/b"), ("mqtt:publish:a/c", "mqtt:subscribe:a/#")}
