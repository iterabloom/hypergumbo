# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/cloud_functions.py
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/_deployment_files.py
"""A function a deployment file declares is linked to the handler it names.

One tree holds a SAM application and is surveyed once with the real analyzers:
its handlers have no caller in the code, one of them sends to a queue another
consumes, and a client requests an HTTP route the template declares.

The other tests hand the linker the symbols an analyzer makes and vary one
thing at a time: the spelling of the handler, the directory it is relative to,
the template, the export statement, the queue's variable. Most are negative
controls: where the file does not state the function, there is no edge.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import run_behavior_map
from hypergumbo_core.commands.dead_code import cmd_dead_code_maybe
from hypergumbo_core.ir import Edge, Span, Symbol
from hypergumbo_core.linkers import _deployment_files
from hypergumbo_core.linkers._deployment_files import read_declared_functions
from hypergumbo_core.linkers.cloud_functions import PASS_ID, link_cloud_functions
from hypergumbo_core.linkers.registry import LinkerContext, LinkerResult
from hypergumbo_core.pass_silence import CANDIDATES_UNRESOLVED, NO_CANDIDATE_CONSTRUCT
from hypergumbo_core.slice import SliceQuery, slice_graph

_TREE = {
    "deploy/template.yaml": """\
AWSTemplateFormatVersion: '2010-09-09'
Transform: AWS::Serverless-2016-10-31
Globals:
  Function:
    Runtime: python3.12
    Environment:
      Variables:
        ORDERS_URL: !Ref OrdersQueue
Resources:
  OrdersQueue:
    Type: AWS::SQS::Queue
  Receive:
    Type: AWS::Serverless::Function
    Properties:
      CodeUri: ../src/
      Handler: receive.handle
      Policies:
        - !Sub "arn:${AWS::Partition}:x"
      Events:
        Post:
          Type: HttpApi
          Properties:
            Path: /orders
            Method: post
  Pack:
    Type: AWS::Serverless::Function
    Properties:
      CodeUri: ../src/
      Handler: pack.run
      Events:
        Orders:
          Type: SQS
          Properties:
            Queue: !GetAtt OrdersQueue.Arn
  Sweep:
    Type: AWS::Serverless::Function
    Properties:
      CodeUri: ../src/
      Handler: sweep.run
      Events:
        Nightly:
          Type: Schedule
          Properties:
            Schedule: rate(1 day)
""",
    "src/receive.py": '''\
import os

import boto3

sqs = boto3.client("sqs")
ORDERS_URL = os.environ["ORDERS_URL"]


def handle(event, context):
    sqs.send_message(QueueUrl=ORDERS_URL, MessageBody=event["body"])
''',
    "src/pack.py": "def run(event, context):\n    return store(event)\n\n\n"
                   "def store(event):\n    return event\n",
    "src/sweep.py": "def run(event, context):\n    return 0\n\n\ndef unused():\n    return 1\n",
    "web/order.py": 'import requests\n\n\ndef order():\n'
                    '    return requests.post("https://shop.example/orders")\n',
}


def _write(root: Path, tree: dict[str, str]) -> Path:
    for name, text in tree.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


@pytest.fixture(scope="module")
def survey(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = _write(tmp_path_factory.mktemp("sam") / "repo", _TREE)
    out = root.parent / "survey.json"
    run_behavior_map(
        repo_root=root, out_path=out, include_sketch_precomputed=False,
        progress=False, enable_handler_slices=False)
    result: dict[str, Any] = json.loads(out.read_text())
    return result


def _reached(survey: dict[str, Any], start: str, reverse: bool = False) -> set[str]:
    """The names a slice from ``start`` holds."""
    nodes = [Symbol.from_dict(n) for n in survey["nodes"]]
    found = slice_graph(
        nodes, [Edge.from_dict(e) for e in survey["edges"]],
        SliceQuery(entrypoint=start, reverse=reverse))
    return {n.name for n in nodes if n.id in found.node_ids}


def _edges(survey: dict[str, Any]) -> set[tuple[str, str, str]]:
    names = {n["id"]: n["name"] for n in survey["nodes"]}
    return {
        (names[e["src"]], e["type"], names[e["dst"]])
        for e in survey["edges"] if PASS_ID in str(e["meta"]) + str(e.get("origin"))
    }


def test_each_declaration_dispatches_to_its_handler(survey: dict[str, Any]) -> None:
    assert _edges(survey) == {
        ("Receive", "dispatches_to", "handle"),
        ("POST /orders", "dispatches_to", "handle"),
        ("Pack", "dispatches_to", "run"),
        ("Sweep", "dispatches_to", "run"),
        ("sqs:publish:ORDERS_URL", "event_publishes", "Pack"),
    }
    paths = {n["id"]: n["path"] for n in survey["nodes"]}
    names = {n["id"]: n["name"] for n in survey["nodes"]}
    assert {
        (names[e["src"]], paths[e["dst"]]) for e in survey["edges"]
        if e["type"] == "dispatches_to" and names[e["dst"]] == "run"
    } == {("Pack", "src/pack.py"), ("Sweep", "src/sweep.py")}


def test_the_declaration_is_the_entry_point(survey: dict[str, Any]) -> None:
    names = {n["id"]: n["name"] for n in survey["nodes"]}
    entries = {(names[e["symbol_id"]], e["kind"]) for e in survey["entrypoints"]}
    assert {
        ("Receive", "http_route"), ("POST /orders", "http_route"),
        ("Pack", "event_handler"), ("Sweep", "scheduled_task"),
    } <= entries
    ingress = {names[e["symbol_id"]] for e in survey["request_ingress"]}
    assert ingress == {"Receive", "POST /orders"}


def test_a_slice_crosses_the_queue_and_the_route(survey: dict[str, Any]) -> None:
    assert {"Pack", "run", "store"} <= _reached(survey, "handle")
    assert {"POST /orders", "handle", "store"} <= _reached(survey, "order")
    assert {"Pack", "handle", "order"} <= _reached(survey, "store", reverse=True)
    assert "unused" not in _reached(survey, "order")


def _dead(survey: dict[str, Any], out: Path, capsys: pytest.CaptureFixture[str]) -> set[str]:
    """``path:name`` of each callable ``dead-code-maybe`` lists."""
    out.write_text(json.dumps(survey))
    assert cmd_dead_code_maybe(argparse.Namespace(
        path=str(out.parent), input=str(out), format="json", seeds="entrypoints",
        min_confidence=0.0)) == 0
    listed = json.loads(capsys.readouterr().out)["dead_candidates"]
    return {f"{c['path']}:{c['name']}" for c in listed}


def test_a_declared_handler_is_not_dead_code(
    survey: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Against the same map without what this pass made."""
    made = {n["id"] for n in survey["nodes"] if n["path"].endswith("template.yaml")}
    without = {
        **survey, "nodes": [n for n in survey["nodes"] if n["id"] not in made],
        "edges": [e for e in survey["edges"] if not {e["src"], e["dst"]} & made]}
    declared = {"src/receive.py:handle", "src/pack.py:run", "src/pack.py:store",
                "src/sweep.py:run"}
    assert _dead(survey, tmp_path / "with.json", capsys) & declared == set()
    assert "src/sweep.py:unused" in _dead(survey, tmp_path / "with.json", capsys)
    assert _dead(without, tmp_path / "without.json", capsys) & declared


# ---------------------------------------------------------------------------
# One template, the symbols made by hand
# ---------------------------------------------------------------------------


def _symbol(
    path: str, name: str, kind: str = "function", language: str = "python",
    qualified: str | None = None, line: int = 1,
) -> Symbol:
    return Symbol(
        id=f"{language}:{path}:{line}-{line}:{name}:{kind}", name=name, kind=kind,
        language=language, path=path, span=Span(line, line, 0, 0), qualified_name=qualified)


def _link(root: Path, *symbols: Symbol) -> LinkerResult:
    files = {s.path: s for s in symbols}
    made = [_symbol(p, p, "file", s.language or "") for p, s in files.items()]
    return link_cloud_functions(LinkerContext(repo_root=root, symbols=[*symbols, *made]))


def _targets(result: LinkerResult) -> list[str]:
    """``path:name`` of each handler a declaration was linked to."""
    return [
        ":".join(e.dst.split(":")[1::2]) for e in result.edges
        if e.edge_type == "dispatches_to" and ":resource" in e.src
    ]


def _sam(body: str, resource: str = "AWS::Serverless::Function") -> str:
    return (
        "Transform: AWS::Serverless-2016-10-31\nResources:\n  F:\n"
        f"    Type: {resource}\n    Properties: {{{body}}}\n")


@pytest.mark.parametrize(("body", "path", "name"), [
    ("CodeUri: src/, Handler: app.run", "src/app.py", "run"),
    ("CodeUri: ./src, Handler: app.run, Runtime: python3.9", "src/app.py", "run"),
    ("CodeUri: ., Handler: src/pkg/app.run", "src/pkg/app.py", "run"),
    ("CodeUri: src, Handler: pkg.app.run", "src/pkg/app.py", "run"),
    ("CodeUri: src, Handler: pkg.run", "src/pkg/__init__.py", "run"),
])
def test_a_python_handler_is_looked_up_by_path(
    tmp_path: Path, body: str, path: str, name: str,
) -> None:
    _write(tmp_path, {"template.yaml": _sam(body)})
    result = _link(tmp_path, _symbol(path, name), _symbol("other/app.py", "run", line=2))
    assert _targets(result) == [f"{path}:{name}"]


@pytest.mark.parametrize("body", [
    "CodeUri: lib/, Handler: app.run",  # another directory
    "CodeUri: src/, Handler: app.start",  # another name
    "CodeUri: src/, Handler: run",  # no file
    "CodeUri: src/, Handler: app.run, Runtime: nodejs20.x",
    "CodeUri: src/, Handler: app.run, Runtime: go1.x",
    "CodeUri: src/, Handler: !Ref Name",
    "CodeUri: src/",
    "Handler: src/app.run",  # no code directory stated
    "CodeUri: s3://bucket/src, Handler: app.run",
    "CodeUri: {Bucket: b, Key: src}, Handler: app.run",
    "CodeUri: /src, Handler: app.run",
    "CodeUri: ../src, Handler: app.run",
    "CodeUri: src.zip, Handler: src/app.run",
    "<<: {Handler: app.other}, CodeUri: src/, Handler: app.run",
])
def test_a_handler_the_template_does_not_place_gives_nothing(tmp_path: Path, body: str) -> None:
    _write(tmp_path, {"template.yaml": _sam(body)})
    result = _link(tmp_path, _symbol("src/app.py", "run"))
    assert (result.symbols, result.edges) == ([], [])


@pytest.mark.parametrize("second", [
    _symbol("src/app.py", "run", line=9),  # defined twice
    _symbol("src/app.py", "run", "variable", line=9),  # ``run = wrap(run)``
    _symbol("src/app/__init__.py", "run"),  # a module and a package
])
def test_two_candidates_give_no_edge(tmp_path: Path, second: Symbol) -> None:
    _write(tmp_path, {"template.yaml": _sam("CodeUri: src/, Handler: app.run")})
    result = _link(tmp_path, _symbol("src/app.py", "run"), second)
    assert result.edges == []
    assert result.run is not None and result.run.silence_reason == CANDIDATES_UNRESOLVED


def test_a_value_is_no_handler(tmp_path: Path) -> None:
    _write(tmp_path, {"template.yaml": _sam("CodeUri: src/, Handler: app.run")})
    assert _link(tmp_path, _symbol("src/app.py", "run", "variable")).edges == []


def test_a_linkers_own_node_is_no_handler(tmp_path: Path) -> None:
    _write(tmp_path, {"template.yaml": _sam("CodeUri: src/, Handler: app.run")})
    made = _symbol("src/app.py", "run")
    made.protocol_origin = "message_queue"
    assert _link(tmp_path, made).edges == []


@pytest.mark.parametrize(("source", "local"), [
    ("export const run = async (e) => 1;", "run"),
    ("export async function run(e) {}", "run"),
    ("export { start as run };", "start"),
    ("export {\n  other,\n  run,\n};", "run"),
    ("exports.run = start;", "start"),
    ("module.exports.run = run", "run"),
    ("module.exports = { other, run };", "run"),
    ("module.exports = { run: start };", "start"),
    ("exports.run = async () => 1;", "run"),
    ("exports.run = async (\n  event,\n  { a } = make(),\n) => {};", "run"),
    ("module.exports.run = e => 1;", "run"),
    ("exports.run = async function start(e) {};", "run"),
])
def test_a_javascript_handler_is_what_the_file_exports(
    tmp_path: Path, source: str, local: str,
) -> None:
    _write(tmp_path, {
        "template.yaml": _sam("CodeUri: src, Handler: api/app.run, Runtime: nodejs20.x"),
        "src/api/app.ts": source + "\n"})
    result = _link(tmp_path, *(
        _symbol("src/api/app.ts", name, language="typescript", line=line)
        for line, name in enumerate(("run", "start", "other"), 1)))
    assert _targets(result) == [f"src/api/app.ts:{local}"]


@pytest.mark.parametrize("source", [
    "function run() {}",  # not exported
    "exports.run = middy(run);",
    "exports.run = (wrap(() => 1));",
    "exports.run = functions.run;",
    "module.exports = { other: run };",
    "module.exports = { run: wrap(run) };",
    "export { run as other };",
    "export { run } from './start';",
    "exports.run = run;\nexports.run = start;",
])
def test_an_export_that_names_no_function_gives_no_edge(tmp_path: Path, source: str) -> None:
    _write(tmp_path, {
        "template.yaml": _sam("CodeUri: src, Handler: app.run, Runtime: nodejs20.x"),
        "src/app.js": source + "\n"})
    assert _link(tmp_path, _symbol("src/app.js", "run", language="javascript")).edges == []


def test_two_javascript_files_of_one_stem_give_no_edge(tmp_path: Path) -> None:
    _write(tmp_path, {
        "template.yaml": _sam("CodeUri: src, Handler: app.run"),
        "src/app.js": "exports.run = run;\n", "src/app.ts": "export function run() {}\n"})
    assert _link(
        tmp_path, _symbol("src/app.js", "run", language="javascript"),
        _symbol("src/app.ts", "run", language="typescript")).edges == []


_JAVA = "api/src/main/java/shop/Orders.java"


@pytest.mark.parametrize(("body", "linked"), [
    ("CodeUri: api, Handler: 'shop.Orders::take', Runtime: java21", True),
    ("CodeUri: api/target/api.jar, Handler: 'shop.Orders::take', Runtime: java21", True),
    ("CodeUri: /built/api.jar, Handler: 'shop.Orders::take', Runtime: java21", False),
    ("CodeUri: api, Handler: shop.Orders, Runtime: java21", False),  # handleRequest
    ("CodeUri: api, Handler: 'Orders::take', Runtime: java21", False),  # no package
    ("CodeUri: web, Handler: 'shop.Orders::take', Runtime: java21", False),
])
def test_a_java_handler_is_a_qualified_name(tmp_path: Path, body: str, linked: bool) -> None:
    _write(tmp_path, {"template.yaml": _sam(body)})
    result = _link(tmp_path, _symbol(
        _JAVA, "Orders.take", "method", "java", qualified="shop.Orders.take"))
    assert _targets(result) == ([f"{_JAVA}:Orders.take"] if linked else [])


def test_a_java_class_alone_means_the_interface_method(tmp_path: Path) -> None:
    _write(tmp_path, {"template.yaml": _sam("CodeUri: api, Handler: shop.Out$Orders")})
    result = _link(tmp_path, _symbol(
        _JAVA, "Out.Orders.handleRequest", "method", "java",
        qualified="shop.Out.Orders.handleRequest"))
    assert _targets(result) == [f"{_JAVA}:Out.Orders.handleRequest"]


def test_plain_cloudformation_takes_a_code_path_and_no_globals(tmp_path: Path) -> None:
    function = "AWS::Lambda::Function"
    _write(tmp_path, {
        "a/template.yml": _sam("Code: src, Handler: app.run", function),
        "b/template.yml": _sam("Code: {ZipFile: 'x'}, Handler: app.run", function),
        "c/template.yml": "Globals: {Function: {Handler: app.run}}\n"
                          + _sam("Code: src", function)})
    result = _link(tmp_path, *(_symbol(f"{d}/src/app.py", "run") for d in "abc"))
    assert _targets(result) == ["a/src/app.py:run"]


# ---------------------------------------------------------------------------
# What a declaration says
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("extra", "concept", "routes"), [
    ("", "event_handler", []),
    ("Events: {A: {Type: S3}}", "event_handler", []),
    ("Events: {A: {Type: Schedule}, B: {Type: ScheduleV2}}", "scheduled_task", []),
    ("Events: {A: {Type: Schedule}, B: {Type: SNS}}", "event_handler", []),
    ("Events: {A: {Type: HttpApi}, B: {Type: SQS}}", "route_handler", []),
    ("FunctionUrlConfig: {AuthType: NONE}", "route_handler", []),
    ("Events: {A: {Type: Api, Properties: {Path: '/{id}', Method: any}}}",
     "route_handler", ["ANY /{id}"]),
    ("Events: {A: {Type: Api, Properties: {Path: !Ref P, Method: get}}}",
     "route_handler", []),
    ("Events: {A: {Type: S3, Properties: {Path: /x, Method: get}}}", "event_handler", []),
])
def test_the_events_say_what_starts_it(
    tmp_path: Path, extra: str, concept: str, routes: list[str],
) -> None:
    _write(tmp_path, {"template.yaml": _sam(
        ", ".join(filter(None, ("CodeUri: src, Handler: app.run", extra))))})
    declaration, *markers = _link(tmp_path, _symbol("src/app.py", "run")).symbols
    assert declaration.meta == {
        "concepts": [{"concept": concept, "framework": "AWS Lambda"}]}
    assert (declaration.kind, declaration.path, declaration.span) == (
        "resource", "template.yaml", Span(3, 5, 0, 0))
    assert [m.name for m in markers] == routes


_SERVERLESS = """\
service: shop
provider:
  name: aws
  runtime: python3.12
  environment:
    ORDERS_URL: !Ref Orders
functions:
  api:
    handler: src/app.run
    events:
      - http: GET orders/list
      - httpApi: {path: /orders, method: '*'}
      - httpApi: '*'
  pack:
    handler: src/pack.run
    events:
      - sqs: {arn: !GetAtt [Orders, Arn]}
      - sqs: !GetAtt Orders.Arn
  nightly:
    handler: src/sweep.run
    events:
      - schedule: rate(1 day)
  open:
    handler: src/open.run
    url: true
  closed:
    handler: src/closed.run
    url: false
  hidden:
    <<: {handler: src/app.run}
    handler: src/hidden.run
  docker:
    image: shop
resources:
  Resources:
    Orders: {Type: 'AWS::SQS::Queue'}
"""


def test_a_serverless_service_file(tmp_path: Path) -> None:
    _write(tmp_path, {
        "svc/serverless.yml": _SERVERLESS,
        "svc/src/app.py": 'import os\n\n\ndef run(e, c):\n'
                          '    q.send_message(QueueUrl=os.environ["ORDERS_URL"])\n'})
    names = ("app", "pack", "sweep", "open", "closed", "hidden")
    sender = _publisher(tmp_path, "svc/src/app.py", 5)
    result = _link(tmp_path, sender, *(_symbol(f"svc/src/{n}.py", "run") for n in names))
    assert _targets(result) == [
        f"svc/src/{n}.py:run" for n in ("app", "pack", "sweep", "open", "closed")]
    assert {
        s.name: (s.meta or {})["concepts"][0]["concept"]
        for s in result.symbols if s.kind == "resource"
    } == {"api": "route_handler", "pack": "event_handler", "nightly": "scheduled_task",
          "open": "route_handler", "closed": "event_handler"}
    assert [s.name for s in result.symbols if s.kind == "function"] == [
        "GET /orders/list", "ANY /orders"]
    assert _published(result) == ["pack", "pack"]


@pytest.mark.parametrize(("provider", "linked"), [
    ("provider: aws", True), ("provider: {name: google}", False), ("x: 1", False),
])
def test_only_an_aws_service_is_read(tmp_path: Path, provider: str, linked: bool) -> None:
    _write(tmp_path, {
        "serverless.yml": f"{provider}\nfunctions:\n  f:\n    handler: app.run\n"})
    assert bool(_link(tmp_path, _symbol("app.py", "run")).edges) is linked


# ---------------------------------------------------------------------------
# Which files are read
# ---------------------------------------------------------------------------


def test_a_yaml_file_that_is_no_template_is_read_for_its_head_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> str:
        raise AssertionError("read in full")

    _write(tmp_path, {
        "k8s.yaml": "kind: Deployment\n" * 500 + "AWSTemplateFormatVersion: x\n"})
    monkeypatch.setattr(_deployment_files, "read_source_text", refuse)
    result = _link(tmp_path)
    assert result.run is not None
    assert result.run.silence_reason == NO_CANDIDATE_CONSTRUCT


@pytest.mark.parametrize("text", [
    "Resources: {}\n",  # declares no function
    "Resources:\n  F: {Type: 'AWS::Lambda::Function'\n",  # no YAML
    "- AWS::Lambda::Function\n",  # no mapping
    "a: AWS::Lambda::Function\n---\nb: 1\n",  # two documents
    "Resources: {? [x] : 1, F: {Type: 'AWS::Lambda::Function'}}\n",
])
def test_a_file_that_declares_nothing_it_can_read(tmp_path: Path, text: str) -> None:
    _write(tmp_path, {"template.yaml": text})
    assert read_declared_functions(tmp_path) == []


def test_a_tag_constructs_nothing(tmp_path: Path) -> None:
    _write(tmp_path, {"template.yaml": _sam(
        "CodeUri: src, Handler: app.run, X: !!python/object/apply:os.mkdir [made]")})
    assert [f.name for f in read_declared_functions(tmp_path)] == ["F"]
    assert not (Path.cwd() / "made").exists()


def test_a_file_that_cannot_be_opened_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write(tmp_path, {"template.yaml": "x", "other.yaml": "x"})

    def gone(*_args: Any, **_kwargs: Any) -> str:
        raise OSError

    monkeypatch.setattr(_deployment_files, "read_source_text", gone)
    monkeypatch.setattr(Path, "open", gone)
    assert read_declared_functions(tmp_path) == []


# ---------------------------------------------------------------------------
# The queue
# ---------------------------------------------------------------------------


def _publisher(root: Path, path: str, line: int, queue_type: str = "sqs") -> Symbol:
    """The node the message-queue linker makes: an absolute path."""
    made = _symbol(str(root / path), "sqs:publish:x", line=line)
    made.language, made.protocol_origin = None, "message_queue"
    made.discovery_language = "typescript" if path.endswith(".ts") else "python"
    made.meta = {"framework_role": "mq_publisher", "queue_type": queue_type}
    return made


def _published(result: LinkerResult) -> list[str]:
    return [e.dst.split(":")[3] for e in result.edges if e.edge_type == "event_publishes"]


def _application(
    sends: str = "!Ref Q", also: str = "", consumes: str = "!GetAtt Q.Arn",
    queue: str = "AWS::SQS::Queue",
) -> str:
    """A sender in ``src/``, a consumer in ``work/``, and one more function in
    ``src/`` whose ``URL`` is ``also``."""
    def function(code: str, rest: str) -> str:
        return (
            "{Type: 'AWS::Serverless::Function', "
            f"Properties: {{CodeUri: {code}, Handler: app.run, {rest}}}}}")

    return (
        "Resources:\n"
        f"  Q: {{Type: '{queue}'}}\n  R: {{Type: '{queue}'}}\n"
        f"  Send: {function('src', f'Environment: {{Variables: {{URL: {sends}}}}}')}\n"
        f"  Work: {function('work', f'Events: {{E: {{Type: SQS, Properties: {{Queue: {consumes}}}}}}}')}\n"
        + (f"  Also: {function('src', f'Environment: {{Variables: {{{also}}}}}')}\n"
           if also else ""))


_SENDER = 'import os\nURL = os.environ["URL"]\nq.send_message(QueueUrl=URL, MessageBody=b)\n'


def _send(
    root: Path, template: str, source: str = _SENDER, line: int = 3, path: str = "src/send.py",
    queue_type: str = "sqs",
) -> list[str]:
    _write(root, {"template.yaml": template, path: source})
    return _published(_link(
        root, _publisher(root, path, line, queue_type), _symbol("work/app.py", "run")))


@pytest.mark.parametrize("template", [
    _application(),
    _application(sends="{Ref: Q}", consumes="{'Fn::GetAtt': [Q, Arn]}"),
    _application(sends="!GetAtt Q.QueueUrl", consumes="!GetAtt [Q, Arn]"),
    _application(also="URL: !Ref Q"),
    _application(also="OTHER: !Ref R"),
])
def test_a_publisher_reaches_the_function_its_queue_starts(tmp_path: Path, template: str) -> None:
    assert _send(tmp_path, template) == ["Work"]


@pytest.mark.parametrize("template", [
    _application(sends="!Ref R"),  # another queue
    _application(sends="!GetAtt Q.Arn"),  # not its URL
    _application(sends="!Sub '${Q}'"),
    _application(sends="Q"),  # a literal, not a reference
    _application(also="URL: !Ref R"),  # two functions of one directory disagree
    _application(also="URL: https://sqs.example/1/q"),
    _application(consumes="!Ref Q"),
    _application(consumes="!GetAtt [Q, Arn, x]"),
    _application(consumes="arn:aws:sqs:::q"),
    _application(queue="AWS::SNS::Topic"),
])
def test_a_queue_the_template_does_not_join_gives_no_edge(tmp_path: Path, template: str) -> None:
    assert _send(tmp_path, template) == []


@pytest.mark.parametrize(("path", "source", "line"), [
    ("src/a.py", 'import os\nq.send_message(QueueUrl=os.getenv("URL"), MessageBody=b)\n', 2),
    ("src/a.py", 'q.send_message(QueueUrl=os.environ["URL"]', 1),  # the file stops here
    ("src/a.py", 'import os\nq.send_message(\n  MessageBody=b,\n'
                 '  QueueUrl=os.environ.get("URL", "")\n)\n', 2),
    ("src/a.ts", "sqs.sendMessage({ QueueUrl: process.env.URL!, MessageBody });\n", 1),
    ("src/a.ts", "export const URL = process.env['URL'] || '';\n"
                 "sqs.sendMessage({ QueueUrl: URL });\n", 2),
])
def test_the_ways_a_sender_reads_the_variable(
    tmp_path: Path, path: str, source: str, line: int,
) -> None:
    assert _send(tmp_path, _application(), source, line, path) == ["Work"]


@pytest.mark.parametrize(("path", "source", "line"), [
    ("lib/a.py", _SENDER, 3),  # no declared function holds the file
    ("src/a.py", _SENDER.replace('"URL"', '"OTHER"'), 3),
    ("src/a.py", _SENDER.replace("=URL,", '=URL + "-dead",'), 3),
    ("src/a.py", _SENDER.replace('"]\n', '"] + "-dead"\n'), 3),
    ("src/a.py", 'q.send_message(QueueUrl=os.environ["URL"] + "-dead")\n', 1),
    ("src/a.py", "URL = pick()\n" + _SENDER, 4),  # bound twice
    ("src/a.py", "def f(URL):\n  q.send_message(QueueUrl=URL)\n", 2),
    # The call ends before the next one's queue.
    ("src/a.py", 'q.send_message(**given)\nq.send_message(QueueUrl=os.environ["URL"])\n', 1),
    ("src/a.py", 'q.send_message(\n  **given, QueueUr="(")\nsend(QueueUrl=os.environ["URL"])\n', 1),
    ("src/a.py", _SENDER.replace("URL, M", "URL, X='QueueUrl', M"), 3),
    ("src/a.py", "q.send_message(MessageBody=b)\n", 1),
])
def test_a_value_the_sender_does_not_read_gives_no_edge(
    tmp_path: Path, path: str, source: str, line: int,
) -> None:
    assert _send(tmp_path, _application(), source, line, path) == []


def test_another_queue_family_is_not_joined(tmp_path: Path) -> None:
    assert _send(tmp_path, _application(), queue_type="kafka") == []


def test_a_queue_edge_states_the_variable_and_the_queue(tmp_path: Path) -> None:
    _write(tmp_path, {"template.yaml": _application(), "src/send.py": _SENDER})
    result = _link(
        tmp_path, _publisher(tmp_path, "src/send.py", 3), _symbol("work/app.py", "run"))
    (edge,) = [e for e in result.edges if e.edge_type == "event_publishes"]
    assert edge.meta is not None
    assert {k: edge.meta[k] for k in ("channel", "channel_kind", "topic_identifier")} == {
        "channel": "Q", "channel_kind": "queue", "topic_identifier": "URL"}


def test_a_node_handler_written_in_place_is_linked_from_its_template(tmp_path: Path) -> None:
    """The commonest way to write one; the JavaScript analyzer names it."""
    _write(tmp_path, {
        "template.yaml": _sam("CodeUri: src/, Handler: app.handler, Runtime: nodejs20.x"),
        "src/app.js": "exports.handler = async (event) => work(event);\nfunction work(e) {}\n"})
    out = tmp_path / "out.json"
    run_behavior_map(tmp_path, out)
    made = json.loads(out.read_text())
    names = {n["id"]: n["name"] for n in made["nodes"]}
    assert "handler" in {
        names[e["dst"]] for e in made["edges"]
        if e["type"] == "dispatches_to" and ":resource" in e["src"]}
