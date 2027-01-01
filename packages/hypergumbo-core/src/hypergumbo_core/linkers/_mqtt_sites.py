# SPDX-License-Identifier: AGPL-3.0-or-later
"""Infrastructure linker helper: the MQTT publishes and subscriptions of a file.

``publish`` and ``subscribe`` are methods of every event library, so a call
counts here only when its object is SHOWN to be an MQTT client in the file:
made by a library the file imports or includes, or declared with that
library's type. Neither the object's name nor the method's is evidence. The
clients read are:

- **Python**: paho-mqtt's ``Client`` and boto3's ``iot-data`` client, through
  the bindings :class:`ClientSource` reads, scope by scope. A parameter is a
  client when it is annotated as one, or when it is the first parameter of a
  function given to a client as a callback (``client.on_connect = f``): paho
  passes the client there, and most programs subscribe in ``on_connect``.
  ``paho.mqtt.publish.single`` is a publish with no client.
- **JavaScript / TypeScript**: what MQTT.js' ``connect`` returns, and a name
  declared ``MqttClient``. Scopes are not read, so a name the file also binds
  to anything else is no client there.
- **C++**: an object declared ``PubSubClient`` in a file that includes its
  header; the same limit on names holds.

The subscription and its handler
--------------------------------
No MQTT client takes the handler in its ``subscribe`` call. The handler is
given to the client, for all its subscriptions (``on_message``,
``on('message', f)``, ``setCallback(f)``), or for one filter
(``message_callback_add``). A subscription is therefore read as the pair of a
filter and a handler of the SAME client, and its site stands where messages
arrive: at the registration of the handler, which the enclosure pass reads as
it does every other registering call (``_registration_sites``). A Python method
of the object itself (``self.on_message``) is stated at its own ``def``, as a
declared handler, when the class defines it once and assigns it nowhere.

A subscription stays at its own line with no handler (``unresolved``) when the
file shows none, when the handler is not one function, and when one name of a
JS or C++ file may be two clients: which of them has the handler is not known.
MQTT.js calls every listener; the other two keep the last one given, so two
there are none.

Topics
------
A topic is read through string concatenation, f-strings, template literals,
``%`` and ``.format``, ``snprintf``, C macros and adjacent C literals, and
through names bound once. What is not known becomes ``UNKNOWN_PART``
(``_mqtt_topics``). A name imported from another file is not known.

Not read: a client held in a container, returned by a function or declared in
another file (a ``PubSubClient`` member declared in a header), a subclass of
paho's ``Client``, a handler passed to ``PubSubClient``'s constructor, and the
other MQTT libraries.
"""
from __future__ import annotations

import ast
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Hashable, Iterable, NamedTuple

from ..analyze.base import find_matching_paren, split_params_top_level
from ..framework_roles import DECLARED, REGISTERED, UNRESOLVED
from ..taxonomy import JS_TS_LANGUAGES
from ._client_source import UNKNOWN_PART, ClientSource, FunctionNode, parse_client_source
from ._http_client_instances import _UNREAD, _JsFile, template_of
from ._mqtt_topics import topic_arg
from ._name_args import KIND_UNRESOLVED, NameArg
from ._registration_sites import HandlerArgument, handler_argument

#: The word every C++ file with a client holds: its library's class and header.
PUBSUBCLIENT = "PubSubClient"

#: How many names a topic is followed through.
_MAX_STEPS = 5
#: How far a call is read for its arguments, in characters.
_CALL_WINDOW = 2000


@dataclass(frozen=True)
class MqttSite:
    """One publish, or one filter with the function that serves it."""

    type: str  # 'publish' or 'subscribe'
    arg: NameArg
    line: int
    receive_form: str | None = None  # subscribe only (``framework_roles``)
    handler: HandlerArgument | None = None
    #: The filters whose messages the client hands to another function.
    handled_apart: tuple[str, ...] = ()


class MqttSites(NamedTuple):
    """The sites of a file, and the lines whose calls are an MQTT client's."""

    sites: list[MqttSite]
    call_lines: set[int]


class _Handler(NamedTuple):
    """Where a client's message handler is stated, and how."""

    line: int
    receive_form: str
    argument: HandlerArgument | None = None


@dataclass
class _Client:
    """What a file says of one client."""

    filters: list[tuple[NameArg, int]] = field(default_factory=list)
    handlers: list[_Handler] = field(default_factory=list)
    #: The handlers of one filter each, and the line that gives it.
    apart: list[tuple[NameArg, int, _Handler]] = field(default_factory=list)

    def subscriptions(self) -> Iterable[MqttSite]:
        """One site for each filter and each handler it has."""
        known = [handler for handler in self.handlers if handler.receive_form != UNRESOLVED]
        handled_apart = tuple(arg.value for arg, _line, _handler in self.apart if arg.value)
        for arg, line in self.filters:
            for at in known or [_Handler(line, UNRESOLVED)]:
                yield _subscription(arg, line, at, handled_apart)
        for arg, line, at in self.apart:
            yield _subscription(arg, line, at, ())


def _subscription(
    arg: NameArg, line: int, at: _Handler, handled_apart: tuple[str, ...],
) -> MqttSite:
    if arg.kind == KIND_UNRESOLVED:
        at = _Handler(line, UNRESOLVED)
    return MqttSite("subscribe", arg, at.line, at.receive_form, at.argument, handled_apart)


def mqtt_sites(file_path: Path, content: str, language: str) -> MqttSites:
    """The MQTT sites of a file, given its masked text."""
    clients: dict[Hashable, _Client] = defaultdict(_Client)
    found = MqttSites([], set())
    if language == "python":
        if "paho" in content or "iot-data" in content:
            source = parse_client_source(file_path)
            if source is not None:
                _PythonReader(source, clients, found).find_sites()
    elif language in JS_TS_LANGUAGES:
        if _JS_LIBRARY.search(content):
            _read_script(_JsFile(str(file_path), content, []), clients, found)
    elif language == "cpp" and _CPP_INCLUDE.search(content):
        _read_cpp(content, clients, found)
    for client in clients.values():
        found.sites.extend(client.subscriptions())
    # One filter subscribed in two places has one handler, and is one site.
    return MqttSites(list(dict.fromkeys(found.sites)), found.call_lines)


# -- Python --------------------------------------------------------------------

_PAHO_CLIENT = "paho.mqtt.client.Client"
_PAHO_PUBLISH = "paho.mqtt.publish.single"
_AWS_MODULES = frozenset({"boto3", "aioboto3"})
_FORMAT_FIELD = re.compile(r"\{(\w*)[^{}]*\}")
_PERCENT = re.compile(r"%(?:%|(?:\(\w+\))?[-+ #0]*\d*(?:\.\d+)?(?:hh?|ll?|z)?[a-zA-Z])")


def _percent_formatted(template: str, parts: list[str]) -> str:
    """A ``%`` format with its parts put in."""
    left = iter(parts)
    return _PERCENT.sub(
        lambda found: "%" if found.group() == "%%" else next(left, UNKNOWN_PART), template)


class _PythonReader:
    """The sites of one Python file."""

    def __init__(
        self, source: ClientSource, clients: dict[Hashable, _Client], found: MqttSites,
    ) -> None:
        self._source = source
        self._clients = clients
        self._found = found
        self._uses_aws = any(
            name.partition(".")[0] in _AWS_MODULES for name in source.imported.values())
        #: The clients a callback is given to, by the line of its ``def``.
        self._calls_back: dict[int, list[Hashable]] = defaultdict(list)

    def find_sites(self) -> None:
        given = [(target, value, keys) for target, value in self._source.member_values
                 if target.attr.startswith("on_") and (keys := self._clients_of(target.value))]
        for target, value, keys in given:
            function = self._function(value)
            if function is not None:
                self._calls_back[function.lineno].extend(keys)
            if target.attr == "on_message":
                for key in keys:
                    self._clients[key].handlers.append(self._handler(value))
        for client in self._clients.values():
            if len(set(client.handlers)) > 1:
                client.handlers.clear()
        for call, receiver in self._source.calls.values():
            self._read_call(call, receiver)

    def _read_call(self, call: ast.Call, receiver: ast.expr) -> None:
        assert isinstance(call.func, ast.Attribute)  # a method call, as ``calls`` holds
        method = call.func.attr
        if self._source.dotted(call.func) == _PAHO_PUBLISH:
            keys: list[Hashable] = [""]
        elif method not in ("publish", "subscribe", "message_callback_add"):
            return
        else:
            keys = self._clients_of(receiver)
        stated = {keyword.arg: keyword.value for keyword in call.keywords}
        name = "sub" if method == "message_callback_add" else "topic"
        written = call.args[0] if call.args else stated.get(name)
        if not keys or written is None:
            return
        self._found.call_lines.add(call.lineno)
        if method == "message_callback_add":
            callback = call.args[1] if len(call.args) > 1 else stated.get("callback")
            if callback is not None:
                for key in keys:
                    self._clients[key].apart.append(
                        (self._arg(written), call.lineno, self._handler(callback)))
        elif method == "subscribe":
            for key in keys:
                self._clients[key].filters.extend(
                    (self._arg(node), call.lineno) for node in _python_filters(written))
        else:
            self._found.sites.append(MqttSite("publish", self._arg(written), call.lineno))

    # The clients.

    def _clients_of(self, node: ast.expr, steps: int = 0) -> list[Hashable]:
        """The clients an expression may be, by the scope and the name that
        hold each; none for anything not shown to be one."""
        if steps > _MAX_STEPS:
            return []
        scope: int
        if isinstance(node, ast.Name):
            function = self._source.binding_function(node)
            scope = function.lineno if function else 0
            held = self._source.bound_to(node, function)
            if not held:
                return self._parameter(function, node.id) if function else []
        elif isinstance(node, ast.Attribute):
            scope, held = self._source.class_at(node.lineno), self._source.bound_to(node, None)
        else:
            return []
        values = [value for value in held
                  if not (isinstance(value, ast.Constant) and value.value is None)]
        if values and all(
            value is not None and (self._makes_a_client(value) or self._clients_of(value, steps + 1))
            for value in values
        ):
            return [(scope, ast.unparse(node))]
        return []

    def _makes_a_client(self, value: ast.expr) -> bool:
        if not isinstance(value, ast.Call):
            return False
        if self._source.dotted(value.func) == _PAHO_CLIENT:
            return True
        service = value.args[0] if value.args else None
        return (self._uses_aws and isinstance(value.func, ast.Attribute)
                and value.func.attr == "client"
                and isinstance(service, ast.Constant) and service.value == "iot-data")

    def _parameter(self, function: FunctionNode, name: str) -> list[Hashable]:
        """The clients a parameter is: the one it is annotated as, or those
        the function is a callback of."""
        arguments = [*function.args.posonlyargs, *function.args.args]
        for argument in [*arguments, *function.args.kwonlyargs]:
            if argument.arg == name and argument.annotation is not None:
                typed = any(self._source.dotted(part) == _PAHO_CLIENT
                            for part in ast.walk(argument.annotation) if isinstance(part, ast.expr))
                return [(function.lineno, name)] if typed else []
        own = [argument.arg for argument in arguments if argument.arg not in ("self", "cls")]
        return self._calls_back.get(function.lineno, []) if own[:1] == [name] else []

    # The handlers.

    def _function(self, value: ast.expr) -> FunctionNode | None:
        """The one function of the file a callback names."""
        if isinstance(value, ast.Name):
            owner, name = 0, value.id
        elif isinstance(value, ast.Attribute) and ast.unparse(value.value) == "self":
            owner, name = self._source.class_at(value.lineno), value.attr
            if (owner, name) in self._source.field_values:
                return None
        else:
            return None
        named = [function for function in self._source.functions.values()
                 if function.name == name and self._source.class_at(function.lineno) == owner]
        return named[0] if len(named) == 1 else None

    def _handler(self, value: ast.expr) -> _Handler:
        if isinstance(value, ast.Name):
            argument = HandlerArgument(value.id, value.lineno, value.col_offset, value.id)
            return _Handler(value.lineno, REGISTERED, argument)
        function = self._function(value)
        if function is None:
            return _Handler(value.lineno, UNRESOLVED)
        return _Handler(function.lineno, DECLARED)

    # The topics.

    def _arg(self, node: ast.expr) -> NameArg:
        return topic_arg(self._topic(node), ast.unparse(node), isinstance(node, ast.Constant))

    def _topic(self, node: ast.expr, steps: int = 0) -> str:
        """The string an expression makes, as a template."""
        def read(part: ast.expr) -> str:
            return self._topic(part, steps + 1)

        if steps > _MAX_STEPS:
            return UNKNOWN_PART
        if isinstance(node, (ast.Name, ast.Attribute)):
            function = self._source.binding_function(node) if isinstance(node, ast.Name) else None
            held = self._source.bound_to(node, function)
            return read(held[0]) if len(held) == 1 and held[0] is not None else UNKNOWN_PART
        if isinstance(node, ast.JoinedStr):
            return "".join(read(part) for part in node.values)
        if isinstance(node, ast.FormattedValue):
            return UNKNOWN_PART if node.format_spec else read(node.value)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return read(node.left) + read(node.right)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            given = node.right.elts if isinstance(node.right, ast.Tuple) else [node.right]
            return _percent_formatted(read(node.left), [read(part) for part in given])
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "format"):
            left = iter(node.args)
            return _FORMAT_FIELD.sub(
                lambda found: read(part) if not found[1] and (part := next(left, None))
                else UNKNOWN_PART,
                read(node.func.value))
        return self._source.text(node)


def _python_filters(written: ast.expr) -> list[ast.expr]:
    """The filters ``subscribe`` is given: one, one with its QoS
    (``("a/b", 1)``), or a list of either."""
    if isinstance(written, ast.List):
        return [topic for item in written.elts for topic in _python_filters(item)]
    return written.elts[:1] if isinstance(written, ast.Tuple) else [written]


# -- JavaScript / TypeScript and C++ ---------------------------------------------

_NAME = r"[A-Za-z_$][\w$]*"
_MQTT_JS = r"""['"](?:async-)?mqtt(?:/[^'"\n]*)?['"]"""
_JS_LIBRARY = re.compile(_MQTT_JS)
_JS_MODULE_NAME = re.compile(
    rf"\bimport\s+(?:type\s+(?!from\b))?(?:\*\s*as\s+)?({_NAME})\b[^;'\"]*\bfrom\s*{_MQTT_JS}"
    rf"|(?<![\w$.])({_NAME})\s*=\s*(?:await\s+)?(?:require|import)\(\s*{_MQTT_JS}\s*\)")
_JS_MEMBER_NAMES = re.compile(
    rf"\bimport\b[^;'\"{{]*\{{([^{{}}]*)\}}\s*from\s*{_MQTT_JS}"
    rf"|\{{([^{{}}]*)\}}\s*=\s*(?:await\s+)?(?:require|import)\(\s*{_MQTT_JS}\s*\)")
_JS_MEMBER = re.compile(rf"(?:type\s+)?({_NAME})(?:\s*(?:\bas\b|:)\s*({_NAME}))?\s*\Z")
_JS_CONNECT = frozenset({"connect", "connectAsync"})
_NO_VALUE = r"(?:null|undefined)\b"
_NESTED_CALL = re.compile(r"\((?:[^()'\"]*\([^()'\"]*\))+[^()'\"]*\)")


class _Named(NamedTuple):
    """A client as a file names it."""

    written: str  # ``client``, or ``this.client`` for a field
    is_one: bool  # whether the name is one client all over the file


def _cpp_arguments(content: str, opened: int) -> list[str]:
    """The arguments of the C++ call whose parenthesis is at ``opened``, those of
    a longer call than is read left out."""
    window = content[opened:opened + _CALL_WINDOW]
    close = find_matching_paren(window, 0)
    arguments = split_params_top_level(window[1:close] if close >= 0 else window[1:])
    return arguments if close >= 0 else arguments[:-1]


def _simple(written: str) -> str:
    """An expression with each call that holds a call emptied
    (``String(ESP.getChipId(), HEX)``): neither is known, and the reader of
    templates steps over one level."""
    while (reduced := _NESTED_CALL.sub("()", written)) != written:
        written = reduced
    return written


def _topic_of(written: str, value: Callable[[str], str | None]) -> str:
    template = template_of(_simple(written), lambda name: value(name) or UNKNOWN_PART)
    return UNKNOWN_PART if template == _UNREAD else template


def _calls_on(
    content: str, receiver: str, methods: str,
) -> Iterable[tuple[str, int, int, int]]:
    """Each call of one of ``methods`` on a client, ``receiver`` being the
    pattern of its name and what follows: the method, where the call begins,
    its line, and its opening parenthesis."""
    called = re.compile(rf"(?<![\w$.>]){receiver}\s*(?P<method>{methods})\s*(?=\()")
    for found in called.finditer(content):
        yield (found["method"], found.start(), content.count("\n", 0, found.start()) + 1,
               found.end())


# JavaScript / TypeScript.

def _read_script(file: _JsFile, clients: dict[Hashable, _Client], found: MqttSites) -> None:
    def arg(written: str, at: int) -> NameArg:
        return topic_arg(_js_topic(file, written, at), " ".join(written.split())[:80],
                         written[:1] in "'\"`")

    for named in _js_clients(file):
        client = clients[named.written]
        for method, at, line, opened in _calls_on(
                file.text, rf"{re.escape(named.written)}\s*[?!]?\.",
                r"(?:publish|subscribe)(?:Async)?|on"):
            arguments = [written for _place, written in file.arguments(opened + 1)]
            if not arguments:
                continue
            if method == "on":
                if arguments[0].strip("'\"`") == "message" and named.is_one:
                    handler = handler_argument(file.text, at, line, file.language, 1)
                    client.handlers.append(
                        _Handler(line, REGISTERED if handler else UNRESOLVED, handler))
                continue
            found.call_lines.add(line)
            if method.startswith("subscribe"):
                client.filters.extend(
                    (arg(written, at), line) for written in _js_filters(arguments[0]))
            else:
                found.sites.append(MqttSite("publish", arg(arguments[0], at), line))


def _js_filters(written: str) -> list[str]:
    """The filters ``subscribe`` is given: one, an array, or the keys of an
    object (``{'a/b': {qos: 1}}``)."""
    if written.startswith("["):
        return split_params_top_level(written[1:-1])
    if written.startswith("{"):
        keys = (re.match(rf"""(?:('[^']*'|"[^"]*"|{_NAME})|\[([^\[\]]*)\])\s*:""", item)
                for item in split_params_top_level(written[1:-1]))
        # An unquoted key is its own text.
        return [key[2] or (key[1] if key[1][0] in "'\"" else f"'{key[1]}'") for key in keys if key]
    return [written]


def _js_topic(file: _JsFile, written: str, at: int, steps: int = 0) -> str:
    def value(name: str) -> str | None:
        constant = file.constant(name, at)
        if constant is not None or steps == _MAX_STEPS or not re.fullmatch(_NAME, name):
            return constant
        given = list(re.finditer(
            rf"\b(?:const|let|var)\s+{re.escape(name)}\s*(?::[^=;\n]+)?=\s*([^;\n]+)", file.text))
        if len(given) != 1 or file.is_bound_beside(name, [given[0].span()]):
            return None
        return _js_topic(file, given[0][1].strip(), at, steps + 1)

    return _topic_of(written, value)


def _js_clients(file: _JsFile) -> list[_Named]:
    """The clients a JS / TS file names, each name at most once bare and once
    as a field."""
    modules = "|".join(re.escape(a or b) for a, b in _JS_MODULE_NAME.findall(file.text)) or r"(?!)"
    members = [member for a, b in _JS_MEMBER_NAMES.findall(file.text)
               for item in (a or b).split(",") if (member := _JS_MEMBER.match(item.strip()))]
    connects = "|".join(re.escape(m[2] or m[1]) for m in members if m[1] in _JS_CONNECT) or r"(?!)"
    types = "|".join(re.escape(m[2] or m[1]) for m in members if m[1] == "MqttClient") or r"(?!)"
    maker = rf"(?:await\s+)?(?:(?:{modules})\s*\.\s*connect(?:Async)?|(?:{connects}))\s*\("
    made = list(re.finditer(
        rf"(?:\b(?P<local>const|let|var)\s+|(?<![\w$.])(?P<field>this\.)?)(?P<name>#?{_NAME})"
        rf"\s*(?::[^=;\n]+)?=\s*{maker}", file.text))
    typed = list(re.finditer(
        rf"(?P<parameter>[(,]\s*)?(?:\b(?:private|public|protected|readonly|const|let|var)\s+)*"
        rf"(?<![\w$.])(?P<name>#?{_NAME})\s*[?!]?\s*:\s*(?:{_NO_VALUE}\s*\|\s*)?"
        rf"(?:(?:{modules})\.MqttClient|(?:{types}))\b", file.text))
    clients: list[_Named] = []
    for name in dict.fromkeys(found["name"] for found in [*made, *typed]):
        makings = [found for found in made if found["name"] == name]
        types_of = [found for found in typed if found["name"] == name]
        given = sum(1 for found in types_of if found["parameter"])
        declared = len(types_of) - given
        bare = [found for found in makings if not found["field"]]
        if (bare or types_of) and _is_only_a_client(file, name, [*bare, *types_of]):
            clients.append(_Named(name, len(bare) + given <= 1 and declared <= 1))
        bare_names = "|".join(re.escape(client.written) for client in clients) or r"(?!)"
        value = re.compile(rf"\s*(?:{maker}|{_NO_VALUE}|(?:{bare_names})\s*(?:;|\n|\Z))")
        fields = file.field_bindings(name, (0, len(file.text)))
        if (makings or types_of) and all(value.match(file.text, at) for at in fields):
            clients.append(_Named(f"this.{name}", max(len(makings), given, declared) <= 1))
    return clients


def _is_only_a_client(file: _JsFile, name: str, known: list[re.Match[str]]) -> bool:
    """Whether the file binds a name to nothing but a client."""
    empty = re.finditer(
        rf"(?:\b(?:let|var)\s+)?(?<![\w$.])(?P<name>{re.escape(name)})\s*(?::[^=;\n]+)?=\s*{_NO_VALUE}",
        file.text)
    rest = file.text
    for found in [*known, *empty]:
        # A declaring word goes too; the parenthesis of a parameter list stays.
        begin = found.start("name") if rest[found.start()] in "(," else found.start()
        rest = rest[:begin] + " " * (found.end() - begin) + rest[found.end():]
    return not _JsFile(file.path, rest, []).is_bound_beside(name, [])


# C++.

_CPP_INCLUDE = re.compile(rf"^[ \t]*#\s*include\s*[<\"][^>\"\n]*\b{PUBSUBCLIENT}\.h[>\"]", re.MULTILINE)
_CPP_CLIENT = re.compile(rf"\b{PUBSUBCLIENT}(?:\s*[*&]\s*|\s+)([A-Za-z_]\w*)\s*(?=[;(,)={{\[])")
#: What wraps a string and keeps its text.
_CPP_WRAPPED = re.compile(r"(?:String|F|PSTR|std::string)?\s*\((.*)\)", re.DOTALL)
_CPP_LITERAL_OR_NAME = r'(?:"[^"\n]*"|[A-Za-z_]\w*)'
#: Literals and macros side by side, which the compiler joins.
_CPP_ADJACENT = re.compile(rf"{_CPP_LITERAL_OR_NAME}(?:\s*{_CPP_LITERAL_OR_NAME})+")


def _read_cpp(content: str, clients: dict[Hashable, _Client], found: MqttSites) -> None:
    def arg(written: str, at: int) -> NameArg:
        return topic_arg(_cpp_topic(content, written, at), " ".join(written.split())[:80],
                         re.fullmatch(r'"[^"]*"', written) is not None)

    declared = [match[1] for match in _CPP_CLIENT.finditer(content)]
    for name in dict.fromkeys(declared):
        if _cpp_declares_another(content, name):
            continue
        client = clients[name]
        for method, at, line, opened in _calls_on(
                content, rf"(?:this\s*->\s*)?{name}\s*(?:\.|->)",
                r"publish(?:_P)?|beginPublish|subscribe|setCallback"):
            arguments = _cpp_arguments(content, opened)
            if not arguments:
                continue
            if method == "setCallback":
                handler = handler_argument(content, at, line, "cpp", 0)
                client.handlers.append(
                    _Handler(line, REGISTERED if handler else UNRESOLVED, handler))
                continue
            found.call_lines.add(line)
            if method == "subscribe":
                client.filters.append((arg(arguments[0], at), line))
            else:
                found.sites.append(MqttSite("publish", arg(arguments[0], at), line))
        if len(client.handlers) != 1 or declared.count(name) != 1:
            client.handlers.clear()


def _cpp_declares_another(content: str, name: str) -> bool:
    """Whether the file declares ``name`` with another type too."""
    return re.search(
        rf"\b(?!(?:return|else|delete|new|case|{PUBSUBCLIENT})\b)[A-Za-z_]\w*"
        rf"(?:\s*[*&]\s*|\s+){name}\s*[;,)=({{]", content) is not None


def _cpp_topic(content: str, written: str, at: int, steps: int = 0) -> str:
    """The string a C++ expression, written at ``at``, makes, as a template."""
    written = written.strip().removesuffix(".c_str()")
    wrapped = _CPP_WRAPPED.fullmatch(written)
    if wrapped and find_matching_paren(written, written.index("(")) == len(written) - 1:
        return _cpp_topic(content, wrapped[1], at, steps)
    if _CPP_ADJACENT.fullmatch(written):
        written = "+".join(re.findall(_CPP_LITERAL_OR_NAME, written))

    def value(name: str) -> str | None:
        if re.fullmatch(r"[A-Za-z_]\w*", name) is None:
            # ``String("a/")`` inside a sum; not a call of anything else.
            inner = _CPP_WRAPPED.fullmatch(name)
            return _cpp_topic(content, inner[1], at, steps) if inner else None
        return _cpp_held(content, name, at, steps + 1) if steps < _MAX_STEPS else None

    return _topic_of(written, value)


def _cpp_held(content: str, name: str, at: int, steps: int) -> str | None:
    """The string a C++ name holds at ``at``.

    The last write before it in its function counts, which is how firmware
    fills one buffer again and again (``snprintf(topic, n, "a/%s", id)``);
    with none there, the one the whole file has. A function's body begins
    after the last brace that closes at the margin. A parameter declared after
    the last write is not known.
    """
    writes = re.compile(
        rf"^[ \t]*#\s*define\s+{name}\s+(?P<define>[^\n]+)"
        rf"|(?<![\w.>]){name}\s*(?:\[\w*\])?\s*(?P<more>\+?)=(?!=)\s*(?P<value>[^;]+);"
        rf"|\bs(?P<sized>n?)printf\w*\s*(?P<format>\()\s*{name}\s*,"
        rf"|\bstr\w*(?:cpy|cat)\w*\s*\(\s*{name}\b", re.MULTILINE)
    parameter = re.compile(
        rf"[(,]\s*(?:[\w:]+\s+)*[\w:]+(?:\s*[*&]\s*|\s+){name}\s*(?:\[\w*\])?\s*[,)]")
    begins = content.rfind("\n}", 0, at) + 1
    given = [found.start() for found in parameter.finditer(content, begins, at)]
    written = list(writes.finditer(content, begins, at))
    if given and (not written or written[-1].start() < given[-1]):
        return None
    if not written:
        written = list(writes.finditer(content))
        if len(written) != 1:
            return None
    last = written[-1]
    if last["define"] or (last["value"] and not last["more"]):
        return _cpp_topic(content, last["define"] or last["value"], last.start(), steps)
    if not last["format"]:
        return None
    arguments = _cpp_arguments(content, last.start("format"))[2 if last["sized"] else 1:]
    parts = [_cpp_topic(content, part, last.start(), steps) for part in arguments]
    return _percent_formatted(parts[0], parts[1:]) if parts else None
