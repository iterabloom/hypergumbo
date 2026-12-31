# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/_registration_sites.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/registry.py
"""A slice crosses a queue or an event, from the publisher to the consumer.

A linker joins two STAND-INS: ``sqs:publish:orders`` to ``sqs:subscribe:orders``.
A forward slice from the function that publishes reaches the function that
consumes only when the receive stand-in has an edge out to it, and a reverse
slice from the consumer reaches the publisher over the same edge. Which
function that is depends on the form of the site: the one around it (a pull
read), the one it marks (a decorator, an annotation) or the one it hands over (a
callback). A site that does not say, or whose name unrelated senders share, has
no edge out. Phoenix's ``def handle_in`` is tested beside the Elixir analyzer.

One repository holds a pair of each form under its own topic. It is surveyed
once by the real analyzers, and every slice is the ``slice`` command's.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, NamedTuple

import pytest

FILES = {
    "package.json": '{"name": "app", "dependencies": {"electron": "30", "yjs": "13.0.0"}}\n',
    "requirements.txt": "django\n",
    "go.mod": "module app\n",
    # Pull, python: two consumers of one topic.
    "sqs_a.py": (
        "import boto3\n"
        'sqs = boto3.client("sqs")\n'
        "def enqueue(body):\n"
        '    sqs.send_message(QueueUrl="orders", MessageBody=body)\n'
    ),
    "sqs_b.py": (
        "import boto3\n"
        'sqs = boto3.client("sqs")\n'
        "def process(msg):\n"
        "    print(msg)\n"
        "def poll():\n"
        '    resp = sqs.receive_message(QueueUrl="orders")\n'
        '    for m in resp["Messages"]:\n'
        "        process(m)\n"
    ),
    "sqs_c.py": (
        "import boto3\n"
        'sqs = boto3.client("sqs")\n'
        "def archive(msg):\n"
        "    print(msg)\n"
        "def drain():\n"
        '    resp = sqs.receive_message(QueueUrl="orders")\n'
        '    for m in resp["Messages"]:\n'
        "        archive(m)\n"
    ),
    # Registered: the callback on a later line of the call.
    "pika_a.py": (
        "channel = None\n"
        "def pika_send():\n"
        "    channel.basic_publish(exchange='', routing_key='bills', body='x')\n"
    ),
    "pika_b.py": (
        "channel = None\n"
        "def pika_work(m):\n"
        "    print(m)\n"
        "def pika_handle(ch, method, props, body):\n"
        "    pika_work(body)\n"
        "def pika_setup():\n"
        "    channel.basic_consume(\n"
        "        queue='bills',\n"
        "        on_message_callback=pika_handle,\n"
        "    )\n"
    ),
    # Subscribed and read in one block; subscribed and read elsewhere.
    "kafka_a.py": (
        "producer = None\n"
        "def kafka_send():\n"
        "    producer.send('clicks', b'x')\n"
        "def lost_send():\n"
        "    producer.send('views', b'x')\n"
    ),
    "kafka_b.py": (
        "consumer = None\n"
        "def kafka_work(m):\n"
        "    print(m)\n"
        "def kafka_loop():\n"
        "    consumer.subscribe(['clicks'])\n"
        "    for m in consumer:\n"
        "        kafka_work(m)\n"
        "def lost_setup():\n"
        "    consumer.subscribe(['views'])\n"
        "    lost_other()\n"
        "def lost_other():\n"
        "    pass\n"
    ),
    # A function the call passes for another purpose, and one an inline
    # handler passes on.
    "wrong_a.py": (
        "from bus import event_bus\n"
        "def send_moves():\n"
        "    producer.send('moves', b'x')\n"
        "def send_stock():\n"
        "    event_bus.publish('stock_low', 1)\n"
    ),
    "wrong_b.py": (
        "from bus import event_bus\n"
        "def audit(m):\n"
        "    print(m)\n"
        "def rebalanced(consumer, parts):\n"
        "    print(parts)\n"
        "def wrong_setup(consumer):\n"
        "    consumer.subscribe(['moves'], on_assign=rebalanced)\n"
        "    event_bus.subscribe('stock_low', lambda ms: list(\n"
        "        map(audit, ms)))\n"
    ),
    # Declared: a decorator, and the same name as a call and as a decorator.
    "bus_a.py": (
        "from bus import event_bus\n"
        "def bus_place():\n"
        "    event_bus.publish('order_placed', 1)\n"
    ),
    "bus_b.py": (
        "from bus import event_bus, subscribe\n"
        "def bus_work():\n"
        "    print(1)\n"
        "def bus_setup():\n"
        "    @subscribe('order_placed')\n"
        "    @other(\n"
        "        1)\n"
        "    def bus_decorated(x):\n"
        "        bus_work()\n"
        "    @event_bus.on('order_placed')\n"
        "    async def bus_method_decorated(x):\n"
        "        bus_work()\n"
        "def bus_called(x):\n"
        "    bus_work()\n"
        "def bus_wire():\n"
        "    event_bus.subscribe('order_placed', bus_called)\n"
    ),
    "notes_a.py": "def note_place():\n    # @hg:publishes notes\n    pass\n",
    "notes_b.py": "def note_take():\n    # @hg:subscribes notes\n    pass\n",
    # Registered, JS: named, inline, not resolved.
    "bus.js": "const E = require('events');\nconst bus = new E();\nmodule.exports = { bus };\n",
    "emit_a.js": (
        "const { bus } = require('./bus');\n"
        "function emitNamed() { bus.emit('job:named', 1); }\n"
        "function emitInline() { bus.emit('job:inline', 1); }\n"
        "function emitLost() { bus.emit('job:lost', 1); }\n"
        "function emitData() { bus.emit('data', 1); }\n"
        "module.exports = { emitNamed, emitInline, emitLost, emitData };\n"
    ),
    "emit_b.js": (
        "const { bus } = require('./bus');\n"
        "const ext = require('ext');\n"
        "function unrelated() { return 1; }\n"
        "function inlineWork(m) { console.log(m); }\n"
        "function onNamed(m) { console.log(m); }\n"
        "function wire() {\n"
        "  bus.on('job:named', onNamed);\n"
        "  bus.on('job:lost', ext.handler);\n"
        "  bus.on('job:inline', (m) => {\n"
        "    inlineWork(m);\n"
        "  });\n"
        "  unrelated();\n"
        "}\n"
        "module.exports = { wire };\n"
    ),
    "emit_c.js": (
        "const { bus } = require('./bus');\n"
        "function onNamedToo(m) { console.log(m); }\n"
        "function wireToo() { bus.on('job:named', onNamedToo); }\n"
        "function onLostToo(m) { console.log(m); }\n"
        "function wireLost() { bus.on('job:lost', onLostToo); }\n"
        "function onChunk(m) { console.log(m); }\n"
        "function readFile(stream) { stream.on('data', onChunk); }\n"
        "module.exports = { wireToo, wireLost, readFile };\n"
    ),
    # One line: a registration inside another callback, and two in a row.
    "line_a.js": (
        "const { bus } = require('./bus');\n"
        "function sendLeft() { bus.emit('peer:left', 1); }\n"
        "function sendFirst() { bus.emit('line:first', 1); }\n"
        "module.exports = { sendLeft, sendFirst };\n"
    ),
    "line_b.js": (
        "function cleanup(p) { console.log(p); }\n"
        "function count(p) { console.log(p); }\n"
        "function wireLine(peers, bus) {\n"
        "  peers.forEach((p) => { count(p); p.on('peer:left', () => cleanup(p)); });\n"
        "  bus.on('line:first', (é) => cleanup(é)); bus.on('line:second', () => count(1));\n"
        "}\n"
        "module.exports = { wireLine };\n"
    ),
    # A subscribe call of an object that is no queue client, and one that is.
    "store_a.js": (
        "function sendTick(client) { client.publish('tick', 1); }\n"
        "module.exports = { sendTick };\n"
    ),
    "store_b.js": (
        "function draw(m) { console.log(m); }\n"
        "function onTick(m) { console.log(m); }\n"
        "function wireStore(store, redisClient) {\n"
        "  store.subscribe('tick', draw);\n"
        "  redisClient.subscribe('tick', onTick);\n"
        "}\n"
        "module.exports = { wireStore };\n"
    ),
    # Django: a signal two files share, and two parameters of one name.
    "sig_a.py": (
        "from django.dispatch import Signal\n"
        "order_paid = Signal()\n"
        "def finish():\n"
        "    order_paid.send(sender=None)\n"
        "def notify_all(signal):\n"
        "    signal.send(sender=None)\n"
    ),
    "sig_b.py": (
        "from django.dispatch import receiver\n"
        "from sig_a import order_paid\n"
        "def receipt(sender, **kw):\n"
        "    print(sender)\n"
        "def purge(sender, **kw):\n"
        "    print(sender)\n"
        "def sig_setup():\n"
        "    order_paid.connect(receipt)\n"
        "def hook(signal):\n"
        "    signal.connect(purge)\n"
    ),
    # A read that tests the message, a Yjs point read, and an observer.
    "disp_a.js": (
        "function sendPing(ws) { ws.send(JSON.stringify({ type: 'ping_msg' })); }\n"
        "module.exports = { sendPing };\n"
    ),
    "disp_b.js": (
        "function processPing(m) { console.log(m); }\n"
        "function onMsg(msg) {\n"
        "  switch (msg.type) {\n"
        "    case 'ping_msg':\n"
        "      processPing(msg);\n"
        "  }\n"
        "}\n"
        "module.exports = { onMsg };\n"
    ),
    "yjs_a.js": (
        "export function writeDoc(doc) {\n"
        "  const m = doc.getMap('meta');\n"
        "  m.set('pages', 1);\n"
        "}\n"
        "export function writeAny(ymap) { ymap.set('any', 1); }\n"
    ),
    "yjs_b.js": (
        "export function readDoc(doc) {\n"
        "  const m = doc.getMap('meta');\n"
        "  return m.get('pages');\n"
        "}\n"
        "function onAny(e) { console.log(e); }\n"
        "export function watchAny(ytext) { ytext.observe(onAny); }\n"
    ),
    # Electron and socket.io: the edges their nodes have are pinned below.
    "ipc_a.js": (
        "const { ipcRenderer } = require('electron');\n"
        "function ask() { return ipcRenderer.invoke('fetch-orders'); }\n"
        "module.exports = { ask };\n"
    ),
    "ipc_b.js": (
        "const { ipcMain } = require('electron');\n"
        "function onOrders(m) { console.log(m); }\n"
        "function ipcSetup() {\n"
        "  ipcMain.handle('fetch-orders', onOrders);\n"
        "}\n"
        "module.exports = { ipcSetup };\n"
    ),
    "sock.js": (
        "const { Server } = require('socket.io');\n"
        "const io = new Server();\n"
        "function onConn(s) { console.log(s); }\n"
        "function sockSetup() { io.on('connection', onConn); }\n"
        "module.exports = { sockSetup };\n"
    ),
    "Pub.java": (
        "import org.springframework.context.ApplicationEventPublisher;\n"
        "public class Pub {\n"
        "  ApplicationEventPublisher publisher;\n"
        "  public void sendKafka() { kafkaTemplate.send(\"jorders\", \"x\"); }\n"
        "  public void sendSpring() { publisher.publishEvent(new Object()); }\n"
        "  public void sendNamed() { bus.fire(\"job.java\", 1); }\n"
        "  public void sendLambda() { bus.fire(\"job.lambda\", 1); }\n"
        "}\n"
    ),
    "Sub.java": (
        "import org.springframework.context.event.EventListener;\n"
        "import org.springframework.kafka.annotation.KafkaListener;\n"
        "public class Sub {\n"
        "  void work(Object m) { System.out.println(m); }\n"
        "  @Deprecated\n"
        "  @KafkaListener(topics = \"jorders\")\n"
        "  public void onKafka(String m) { work(m); }\n"
        "  @EventListener\n"
        "  public void onSpring(Object m) {\n"
        "    work(m);\n"
        "  }\n"
        "  void onJavaNamed(Object m) { work(m); }\n"
        "  void javaSetup() { bus.register(\"job.java\", this::onJavaNamed); }\n"
        "  void javaAudit(Object m) { System.out.println(m); }\n"
        "  void javaLambda() {\n"
        "    bus.register(\"job.lambda\", m -> {\n"
        "      List.of(m).forEach(this::javaAudit);\n"
        "    });\n"
        "  }\n"
        "}\n"
    ),
    "a.go": (
        "package main\n"
        "var orders = make(chan int)\n"
        "func goSend() {\n"
        "\torders <- 1\n"
        "}\n"
        "func busSend() { bus.Publish(\"job:go\", 1) }\n"
        "func litSend() { bus.Publish(\"job:lit\", 1) }\n"
    ),
    "b.go": (
        "package main\n"
        "func goWork(m int) { println(m) }\n"
        "func goPoll() {\n"
        "\tm := <-orders\n"
        "\tgoWork(m)\n"
        "}\n"
        "func onGoNamed(m int) { goWork(m) }\n"
        "func goSetup() { bus.Subscribe(\"job:go\", onGoNamed) }\n"
        "func goAudit(m int) { println(m) }\n"
        "func goLit() {\n"
        "\tbus.Subscribe(\"job:lit\", func(m int) {\n"
        "\t\teach(m, goAudit)\n"
        "\t})\n"
        "}\n"
    ),
}


class Surveyed(NamedTuple):
    root: Path
    map_path: Path
    behavior_map: dict[str, Any]

    def names(self) -> dict[str, str]:
        """Node id -> its name without the scope before it."""
        return {
            n["id"]: n["name"].split(".")[-1].split("#")[-1]
            for n in self.behavior_map["nodes"]
        }

    def slice_names(self, entry: str, *flags: str) -> set[str]:
        from hypergumbo_core.cli import main

        ids = [i for i, name in self.names().items() if name == entry]
        assert len(ids) == 1, (entry, ids)
        out = self.root.parent / "slice.json"
        code = main([
            "slice", str(self.root), "--input", str(self.map_path),
            "--entry", ids[0], "--out", str(out), *flags,
        ])
        assert code == 0
        names = self.names()
        return {names[i] for i in json.loads(out.read_text())["feature"]["node_ids"]}

    def edges_at(self, stand_in: str) -> set[tuple[str, str, str]]:
        """``(source, type, target)`` of every edge touching a node of this name."""
        full = {n["id"]: n["name"] for n in self.behavior_map["nodes"]}
        return {
            (full.get(e["src"], e["src"]), e["type"], full.get(e["dst"], e["dst"]))
            for e in self.behavior_map["edges"]
            if stand_in in (full.get(e["src"]), full.get(e["dst"]))
        }


@pytest.fixture(scope="module")
def surveyed(tmp_path_factory: pytest.TempPathFactory) -> Surveyed:
    from hypergumbo_core.cli import run_behavior_map

    root = tmp_path_factory.mktemp("queues") / "app"
    root.mkdir()
    for name, text in FILES.items():
        (root / name).write_text(text)
    out = root.parent / "map.json"
    run_behavior_map(repo_root=root, out_path=out, include_sketch_precomputed=False)
    return Surveyed(root, out, json.loads(out.read_text()))


@pytest.mark.parametrize("sender, reached", [
    # pull
    ("enqueue", {"poll", "process", "drain", "archive"}),
    ("kafka_send", {"kafka_loop", "kafka_work"}),
    ("writeDoc", {"readDoc"}),
    # declared
    ("sendKafka", {"onKafka", "work"}),
    ("note_place", {"note_take"}),
    ("bus_place", {"bus_decorated", "bus_method_decorated", "bus_called", "bus_work"}),
    # registered
    ("pika_send", {"pika_handle", "pika_work"}),
    ("emitNamed", {"onNamed", "onNamedToo"}),
    ("emitInline", {"inlineWork"}),
    ("sendNamed", {"onJavaNamed", "work"}),
    ("busSend", {"onGoNamed", "goWork"}),
    ("ask", {"onOrders"}),
    ("sendLeft", {"cleanup"}),
    ("sendFirst", {"cleanup"}),
    ("sendTick", {"onTick"}),
    ("finish", {"receipt"}),
])
def test_a_forward_slice_from_the_sender_reaches_the_consumer(
    surveyed: Surveyed, sender: str, reached: set[str],
) -> None:
    assert reached <= surveyed.slice_names(sender)


@pytest.mark.parametrize("consumer, sender", [
    ("process", "enqueue"),
    ("archive", "enqueue"),
    ("kafka_work", "kafka_send"),
    ("onKafka", "sendKafka"),
    ("bus_decorated", "bus_place"),
    ("pika_work", "pika_send"),
    ("onNamed", "emitNamed"),
])
def test_a_reverse_slice_from_the_consumer_reaches_the_sender(
    surveyed: Surveyed, consumer: str, sender: str,
) -> None:
    assert sender in surveyed.slice_names(consumer, "--reverse")


@pytest.mark.parametrize("sender, registrar", [
    ("pika_send", "pika_setup"),
    ("emitNamed", "wire"),
    ("emitInline", "wire"),
    ("bus_place", "bus_setup"),
    ("bus_place", "bus_wire"),
    ("ask", "ipcSetup"),
    # The callback around the registration, the other one of the line, and a
    # listener of an object that is no client of the queue.
    ("sendLeft", "count"),
    ("sendFirst", "count"),
    ("sendTick", "draw"),
])
def test_the_function_that_only_registers_is_not_reached(
    surveyed: Surveyed, sender: str, registrar: str,
) -> None:
    assert registrar not in surveyed.slice_names(sender)


@pytest.mark.parametrize("sender, stand_in, not_reached", [
    # A Go channel's name is a local variable.
    ("goSend", "event_subscriber:orders", {"goPoll", "goWork"}),
    # One word any emitter may use, a wire type any message may carry, a
    # listener of a type the scan does not read, an observer of any map.
    ("emitData", "event_subscriber:data", {"onChunk", "readFile"}),
    ("sendPing", "message_handler:ping_msg", {"onMsg", "processPing"}),
    ("notify_all", "event_subscriber:signal", {"purge", "hook"}),
    ("sendSpring", "event_subscriber:ApplicationEvent", {"onSpring", "work"}),
    ("writeAny", "crdt_subscriber:yjs", {"onAny", "watchAny"}),
    # The call passes a function, but not as its message handler.
    ("send_moves", "kafka:subscribe:moves", {"rebalanced", "wrong_setup"}),
    ("send_stock", "event_subscriber:stock_low", {"audit", "wrong_setup"}),
    ("sendLambda", "event_subscriber:job.lambda", {"javaAudit", "javaLambda"}),
    ("litSend", "event_subscriber:job:lit", {"goAudit", "goLit"}),
])
def test_a_slice_stops_at_a_site_that_names_no_consumer(
    surveyed: Surveyed, sender: str, stand_in: str, not_reached: set[str],
) -> None:
    full = {n["id"]: n["name"] for n in surveyed.behavior_map["nodes"]}
    assert stand_in in full.values()
    assert not {
        full[e["dst"]] for e in surveyed.behavior_map["edges"]
        if full.get(e["src"]) == stand_in and e["type"] == "dispatches_to"
    }
    assert not not_reached & surveyed.slice_names(sender)


def test_one_consumer_of_a_topic_does_not_reach_another(surveyed: Surveyed) -> None:
    """All sites of a topic are one node, so an edge INTO it from one consumer
    would lead on to every other."""
    assert not {"drain", "archive"} & surveyed.slice_names("poll")
    assert "drain" not in surveyed.slice_names("process", "--reverse")
    assert "onNamedToo" not in surveyed.slice_names("wire")
    assert "wireToo" not in surveyed.slice_names("onNamed", "--reverse")
    # Nor from a site whose own handler is not known.
    assert "onLostToo" not in surveyed.slice_names("wire")
    assert "wire" not in surveyed.slice_names("onLostToo", "--reverse")


def test_a_handler_that_is_not_known_is_not_guessed(surveyed: Surveyed) -> None:
    assert surveyed.edges_at("event_subscriber:job:lost") == {
        ("event_publisher:job:lost", "event_publishes", "event_subscriber:job:lost"),
        ("event_subscriber:job:lost", "dispatches_to", "onLostToo"),
    }
    assert not {"wire", "unrelated"} & surveyed.slice_names("emitLost")


def test_a_consumer_read_elsewhere_is_not_guessed(surveyed: Surveyed) -> None:
    assert surveyed.edges_at("kafka:subscribe:views") == {
        ("kafka:publish:views", "event_publishes", "kafka:subscribe:views"),
    }
    assert not {"lost_setup", "lost_other"} & surveyed.slice_names("lost_send")


def test_electron_and_socket_io_nodes_keep_their_edges(surveyed: Surveyed) -> None:
    assert surveyed.edges_at("ipc:receive:fetch-orders") == {
        ("ipc:send:fetch-orders", "event_publishes", "ipc:receive:fetch-orders"),
        ("ipc:receive:fetch-orders", "dispatches_to", "onOrders"),
        ("ipcSetup", "uses", "ipc:receive:fetch-orders"),
    }
    assert surveyed.edges_at("ws:connection") == {
        ("sock.js", "references", "ws:connection"),
        ("ws:connection", "dispatches_to", "onConn"),
        ("sockSetup", "uses", "ws:connection"),
    }


def test_no_receive_node_dispatches_to_a_file_or_a_class(surveyed: Surveyed) -> None:
    nodes = {n["id"]: n for n in surveyed.behavior_map["nodes"]}
    targets = {
        nodes[e["dst"]]["kind"] for e in surveyed.behavior_map["edges"]
        if e["type"] == "dispatches_to"
        and (nodes[e["src"]].get("meta") or {}).get("receive_form")
    }
    assert targets == {"function", "method"}


def test_a_stand_in_is_no_key_symbol(surveyed: Surveyed) -> None:
    from hypergumbo_core.ir import Symbol
    from hypergumbo_core.selection.filters import key_symbols

    symbols = [Symbol.from_dict(n) for n in surveyed.behavior_map["nodes"]]
    shown = {s.name for s in key_symbols(symbols)}
    assert "enqueue" in shown
    assert not {s for s in shown if ":subscribe:" in s or s.startswith("event_")}
