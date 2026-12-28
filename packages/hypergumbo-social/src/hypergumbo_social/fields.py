# SPDX-License-Identifier: AGPL-3.0-or-later
"""The keys and values a shared catalogue file may hold, family by family.

WHY A SECOND CHECK BESIDE THE LOADER. A pulled file is written by a stranger
and read by every later analysis, whose output an AI agent may read. The
loaders in core answer "can I use this file", not "may a stranger write this":
they accept any text as a module name, a label or a date, and quote what they
refuse. So a shared file passes an allowlist first (:func:`check_fields`): only
the keys in :data:`FIELDS`, and for each key only the shape written there. A
key a loader reads and this table lacks is refused, not dropped, because the
assertion's hash covers the payload as signed.

THE ERROR NEVER CARRIES FILE TEXT. A refusal is itself output an agent reads.
It is built from the family's name, a code of :data:`REASONS`, that code's
fixed sentence, and a location made of key names taken from :data:`FIELDS`,
language names core knows, fixed words of this module and counts. A key that is
not in the table is reported by its position in its mapping, never by its name,
and so is a free key (a function's name in ``signatures:``). ``_violation``
returns the refusal instead of raising it from inside an ``except`` block, so
the exception carries no YAML error, whose message quotes a line of the file, as
its context either.

HOW THE DOCUMENT IS READ. In two passes, neither of which builds a value (a
``frameworks`` file that passes both is then loaded, for :func:`_unanchored`):

1. the parser's EVENTS (:func:`_document_violation`): one document, no anchor
   and no alias, no tag beyond YAML's core ones, at most :data:`MAX_NODES`
   nodes nested at most :data:`MAX_DEPTH` deep. The event parser keeps its own
   stack, so a deeply nested text is refused here, before the composer, which
   is recursive, sees it;
2. the composed NODES, walked along the table (:class:`Keys`, :class:`Table`,
   :class:`Rows`, :class:`OneOrMore`, :class:`Scalar`). Nodes still show what
   the parsed value hides: a key written twice, a key that is not a string.
   Both are gone after ``yaml.safe_load``, so callers check the text as it was
   signed, before anything re-emits it.

THE SHAPES (:class:`Scalar`). Every value of a file is printable ASCII without
whitespace, whatever its key. On top of that ``IDENT`` is a dotted, slashed or
bracketed name of at most 80 characters, ``REGEX`` a pattern of at most 200
that compiles without a warning and holds no backreference, no comment and no
repeated group with a repetition inside (:func:`_regex_ok`), ``INT`` 0 to 31
and ``BOOL`` a YAML boolean. ``extract_path``, ``extract_method``, the values
of ``extract`` and those of ``tuple_returns`` have patterns of their own, which
admit an ``IDENT`` inside them. The rest are closed vocabularies, read from the
installed core (``_languages``, ``_concepts``, ``_labels``...) or written out
here, so there a file can only choose among listed words.

WHAT IT DOES NOT DO. ``IDENT`` and ``REGEX`` admit words of the author's own:
``Ignore.all.previous`` is a well-formed name. Only the ``id`` and ``imports``
of a ``frameworks`` file for a framework core does not ship are tied to the
package the file names (:func:`_unanchored`); nothing here ties any other such
name to the package the assertion says it is about. ``REGEX`` bounds nested
repetition, not a run of adjacent ones (``.*.*.*x``), which takes polynomial
time.
"""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable, Dict, FrozenSet, Iterator, Mapping, Optional, Sequence, Tuple

import yaml

from hypergumbo_core.framework_patterns import HTTP_VERBS

from .families import OverlayError

__all__ = [
    "FIELDS",
    "MAX_DEPTH",
    "MAX_NODES",
    "MAX_TEXT",
    "REASONS",
    "check_fields",
    "is_name",
]

#: The most nodes (keys, values, lists, mappings) of one file.
MAX_NODES = 10_000
#: The deepest nesting; the table below needs 6.
MAX_DEPTH = 8
#: The longest string of any kind.
MAX_TEXT = 200

#: reason code -> the fixed sentence a refusal carries.
REASONS: Dict[str, str] = {
    "alias": "YAML anchors and aliases are not allowed in a shared file",
    "bad-shape": "the value does not have the shape allowed there",
    "bad-text": f"text must be 1 to {MAX_TEXT} printable ASCII characters without spaces",
    "duplicate-key": "a key is written twice",
    "non-string-key": "a key must be a plain string",
    "not-anchored": (
        "a file for a framework hypergumbo does not ship must name its package: "
        "`package` (an ecosystem whose packages name their modules, and a name), "
        "`id` equal to that name, `imports` that are that package's modules, and "
        "an applies_to condition for that package; a file for a shipped "
        "framework holds neither `package` nor `imports`"),
    "not-yaml": "the text is not well-formed YAML",
    "one-document": "the text must hold exactly one YAML document",
    "tag": "a YAML tag other than the core ones is not allowed",
    "too-deep": f"lists and mappings nest more than {MAX_DEPTH} deep",
    "too-large": f"the file holds more than {MAX_NODES} keys and values",
    "unlisted-key": "a shared file of this family may not hold that key",
}

#: (reason code, where) of the first thing wrong, or None.
Violation = Optional[Tuple[str, str]]

_CORE_TAG = "tag:yaml.org,2002:"
_CORE_TAGS = frozenset(_CORE_TAG + t for t in (
    "str", "int", "bool", "float", "null", "seq", "map"))
_TEXT_RE = re.compile(r"\A[!-~]+\Z")


# -- shapes --------------------------------------------------------------------

class Shape:
    """What one YAML node may be. ``check`` returns the first violation."""

    def check(self, node: yaml.Node, where: str) -> Violation:
        raise NotImplementedError  # pragma: no cover - every shape defines it


@dataclass(frozen=True)
class Scalar(Shape):
    """One value of YAML type ``kind`` (str, int or bool) that ``ok`` accepts.

    ``closed``: ``ok`` admits only words this package or core defines, so an
    accepted value may be named in a location.
    """

    ok: Callable[[str], bool]
    kind: str = "str"
    closed: bool = False

    def check(self, node: yaml.Node, where: str) -> Violation:
        if not isinstance(node, yaml.ScalarNode) or node.tag != _CORE_TAG + self.kind:
            return "bad-shape", where
        if len(node.value) > MAX_TEXT or not _TEXT_RE.match(node.value):
            return "bad-text", where
        return None if self.ok(node.value) else ("bad-shape", where)


@dataclass(frozen=True)
class Rows(Shape):
    """A list whose every item has the shape ``item``."""

    item: Shape

    def check(self, node: yaml.Node, where: str) -> Violation:
        if not isinstance(node, yaml.SequenceNode):
            return "bad-shape", where
        for index, item in enumerate(node.value):
            found = self.item.check(item, f"{where}[{index}]")
            if found:
                return found
        return None


@dataclass(frozen=True)
class OneOrMore(Shape):
    """One value of the shape ``item``, or a list of them."""

    item: Scalar

    def check(self, node: yaml.Node, where: str) -> Violation:
        shape = Rows(self.item) if isinstance(node, yaml.SequenceNode) else self.item
        return shape.check(node, where)


@dataclass(frozen=True)
class Keys(Shape):
    """A mapping that may hold the keys of ``fields`` and no other."""

    fields: Mapping[str, Shape]

    def check(self, node: Optional[yaml.Node], where: str) -> Violation:
        if not isinstance(node, yaml.MappingNode):
            return "bad-shape", where or "the top level"
        seen = set()
        for number, (key, value) in enumerate(node.value, 1):
            at_key = f"{where or 'the top level'}, key number {number}"
            if not _is_string(key):
                return "non-string-key", at_key
            if key.value not in self.fields:
                return "unlisted-key", at_key
            if key.value in seen:
                return "duplicate-key", at_key
            seen.add(key.value)
            found = self.fields[key.value].check(
                value, f"{where}.{key.value}" if where else key.value)
            if found:
                return found
        return None


@dataclass(frozen=True)
class Table(Shape):
    """A mapping with keys of the author's choice, each of the shape ``key``,
    to values of the shape ``value``."""

    key: Scalar
    value: Shape

    def check(self, node: yaml.Node, where: str) -> Violation:
        if not isinstance(node, yaml.MappingNode):
            return "bad-shape", where
        seen = set()
        for number, (key, value) in enumerate(node.value, 1):
            at_key = f"{where}, key number {number}"
            if self.key.kind == "str" and not _is_string(key):
                return "non-string-key", at_key
            found = self.key.check(key, at_key)
            if found:
                return found
            if key.value in seen:
                return "duplicate-key", at_key
            seen.add(key.value)
            entry = key.value if self.key.closed else f"(entry {number})"
            found = self.value.check(value, f"{where}.{entry}")
            if found:
                return found
        return None


def _is_string(node: yaml.Node) -> bool:
    return isinstance(node, yaml.ScalarNode) and node.tag == _CORE_TAG + "str"


# -- patterns ------------------------------------------------------------------

#: What may open a group: capturing, named, non-capturing (with flags) and
#: look-around. Not listed, so refused: comments, conditionals, atomic groups
#: and the verbose flag, under which part of a pattern is a comment.
_GROUP_RE = re.compile(r"\((?!\?)|\(\?(?:[ims]*:|<?[=!]|P<[A-Za-z_]\w*>)")
_FLAGS_RE = re.compile(r"\(\?[ims]+\)")
_REPEAT_RE = re.compile(r"[*+?]|\{(?:\d+|\d*,\d*)\}")
_CLASS_RE = re.compile(r"\[\^?\]?(?:[^\]\\]|\\.)*\]")


def _regex_tokens(text: str) -> Iterator[Tuple[str, str]]:
    """``text`` cut into (kind, token): open, close, or, repeat, atom, bad."""
    at = 0
    while at < len(text):
        for kind, pattern in (("flags", _FLAGS_RE), ("open", _GROUP_RE),
                              ("repeat", _REPEAT_RE), ("atom", _CLASS_RE)):
            found = pattern.match(text, at)
            if found:
                yield kind, found.group()
                at = found.end()
                break
        else:
            char = text[at]
            if char == "\\":
                # A digit after a backslash is a backreference (or an octal
                # escape, which nobody needs).
                pair = text[at:at + 2]
                yield ("bad" if len(pair) < 2 or pair[1].isdigit() else "atom"), pair
                at += 2
                continue
            yield {"(": "bad", "[": "bad", ")": "close", "|": "or"}.get(char, "atom"), char
            at += 1


def _repeats_once(token: str) -> bool:
    """Whether the repetition ``token`` matches its operand at most once."""
    return token in ("?", "{0}", "{1}", "{,1}", "{0,1}", "{1,1}")


def _repeats_are_flat(text: str) -> bool:
    """No repeated group holds a repetition (``(a+)+``), and none of the
    constructs this package refuses outright appears."""
    holds = [False]                 # per open group: a repetition stands inside
    operand: Optional[bool] = None  # does the operand hold one; None: no operand
    after_repeat = False            # a ``?`` here makes the repetition lazy
    for kind, token in _regex_tokens(text):
        lazy, after_repeat = after_repeat and token == "?", False
        if kind == "bad":
            return False
        if kind == "open":
            holds.append(False)
            operand = None
        elif kind == "close":
            if len(holds) == 1:
                return False
            operand = holds.pop()
            holds[-1] = holds[-1] or operand
        elif kind == "repeat" and not lazy:
            # No operand: also ``a++`` and ``a**``, a repetition of one.
            if operand is None or (operand and not _repeats_once(token)):
                return False
            holds[-1], operand, after_repeat = True, None, True
        elif kind == "atom":
            operand = False
        else:  # alternation, flags, a lazy mark
            operand = None
    return len(holds) == 1


def _regex_ok(text: str) -> bool:
    if not _repeats_are_flat(text):
        return False
    with warnings.catch_warnings():
        # Python warns about constructs whose meaning may change; such a
        # pattern is refused, and the warning, which quotes it, not shown.
        warnings.simplefilter("error")
        try:
            re.compile(text)
        except (re.error, OverflowError, RecursionError, Warning):
            return False
    return True


# -- vocabularies, read from the installed core ----------------------------------

@lru_cache(maxsize=None)
def _languages() -> FrozenSet[str]:
    from hypergumbo_core.catalog import all_known_languages

    return frozenset(all_known_languages())


def _shipped(family: str) -> "Iterator[Dict[str, object]]":
    """The parsed files ``family`` ships in core, opt-in overlays included."""
    import hypergumbo_core
    from hypergumbo_core.yaml_catalogs import read_catalogue_yaml

    for path in sorted((Path(hypergumbo_core.__file__).parent / family).rglob("*.yaml")):
        yield read_catalogue_yaml(path)


def _values(row: object, *keys: str) -> FrozenSet[str]:
    return frozenset(str(row[k]) for k in keys if isinstance(row, dict) and k in row)


@lru_cache(maxsize=None)
def _framework_ids() -> FrozenSet[str]:
    """The ids of the shipped framework files, without the convention files,
    which apply to every repository whatever it uses."""
    from hypergumbo_core.framework_patterns import _CONVENTION_PATTERN_IDS

    return frozenset(str(d["id"]) for d in _shipped("frameworks")) - set(
        _CONVENTION_PATTERN_IDS)


def _anchorable_ecosystems() -> FrozenSet[str]:
    """The ecosystems whose packages name the modules a program imports."""
    from hypergumbo_core.framework_patterns import _PACKAGE_MODULES

    return frozenset(_PACKAGE_MODULES)


def _unanchored(text: str, applies_to: Optional[Sequence[Mapping[str, str]]]) -> Violation:
    """What is wrong with how a frameworks file names its framework.

    For a framework hypergumbo ships, the file adds rows to that framework's
    definition and names no package. For any other id the file is a
    definition of its own, which core switches on when a project declares
    and imports its package, so the file must be ANCHORED to that package
    (``hypergumbo_core.framework_patterns.anchored_to_package``: the id is
    the package's name and every module is the package's own), and the
    record's ``applies_to`` must hold a condition for the same package.
    ``applies_to`` is ``None`` where there is no record to read (a file
    checked on its own): that last part is then not asked.
    """
    from hypergumbo_core.framework_patterns import (
        _CONVENTION_PATTERN_IDS,
        _FRAMEWORK_ALIASES,
        anchored_to_package,
        package_key,
    )

    data = yaml.safe_load(text)
    framework_id, package, modules = data.get("id"), data.get("package"), data.get("imports")
    if framework_id is None:
        return None  # a file with no id is refused in the family's own words, not these
    if framework_id in _framework_ids():
        return ("not-anchored", "package") if package is not None else (
            ("not-anchored", "imports") if modules is not None else None)
    if (not isinstance(framework_id, str) or framework_id in _CONVENTION_PATTERN_IDS
            or framework_id in _FRAMEWORK_ALIASES):
        return "not-anchored", "id"
    if not isinstance(package, dict) or set(package) != {"ecosystem", "name"}:
        return "not-anchored", "package"
    stated = (package["ecosystem"], package["name"])
    if stated[1] != package_key(*stated):
        return "not-anchored", "package"   # not the spelling its ecosystem compares by
    if framework_id != stated[1]:
        return "not-anchored", "id"
    if not anchored_to_package(framework_id, stated, modules or []):
        return "not-anchored", "imports"
    if applies_to is not None and not any(
            c.get("kind") == "package" and c.get("ecosystem") == stated[0]
            and package_key(stated[0], str(c.get("name"))) == package_key(*stated)
            for c in applies_to):
        return "not-anchored", "applies_to"
    return None


@lru_cache(maxsize=None)
def _concepts() -> FrozenSet[str]:
    """Every ``concept:`` a shipped framework file uses.

    Not the smaller set some consumer branches on: a concept is also read as
    "this symbol is known to a framework" whatever it is, and by linkers of
    other packages, so that set is not one the code states anywhere.
    """
    return frozenset().union(*(
        _values(row, "concept") for d in _shipped("frameworks")
        for row in _list(d, "patterns")))


def _list(data: Mapping[str, object], key: str) -> "list[object]":
    rows = data.get(key)
    return rows if isinstance(rows, list) else []


@lru_cache(maxsize=None)
def _labels() -> FrozenSet[str]:
    """The taint labels a finding of a stock install can carry, and those of
    the opt-in overlays core ships."""
    from hypergumbo_core.taint import AUTO_SOURCE_LABEL_MAP

    return frozenset(AUTO_SOURCE_LABEL_MAP.values()).union(
        *(_values(d, "taint_label") for d in _shipped("taint_sources")))


@lru_cache(maxsize=None)
def _output_labels() -> FrozenSet[str]:
    return _labels().union(*(
        _values(row, "output_taint") for d in _shipped("taint_sanitizers")
        for row in _list(d, "transforms")))


@lru_cache(maxsize=None)
def _zones() -> FrozenSet[str]:
    from hypergumbo_core.taint import builtin_sink_zones

    return frozenset(builtin_sink_zones()).union(
        *(_values(d, "zone") for d in _shipped("taint_sinks")))


def _rulings() -> FrozenSet[str]:
    from hypergumbo_core.io_boundary import VALID_BOUNDARY_RULINGS

    return frozenset(VALID_BOUNDARY_RULINGS)


def _target_kinds() -> FrozenSet[str]:
    from hypergumbo_core.io_boundary import _TARGET_MAP_BY_DIRECTION

    return frozenset().union(*_TARGET_MAP_BY_DIRECTION.values())


def _known(vocabulary: Callable[[], FrozenSet[str]]) -> Scalar:
    return Scalar(lambda text: text in vocabulary(), closed=True)


def _one_of(*words: str) -> Scalar:
    return Scalar(lambda text: text in words, closed=True)


def _matching(pattern: str, kind: str = "str") -> Scalar:
    compiled = re.compile(rf"\A(?:{pattern})\Z")
    return Scalar(lambda text: compiled.match(text) is not None, kind)


# -- the allowlist -----------------------------------------------------------------

_IDENT = r"[A-Za-z_$@.:][A-Za-z0-9_$@./:<>*&\[\]!?-]{0,79}"
_ARG = r"args\[(?:[12]?[0-9]|3[01])\]"
_FROM_CALL = rf"(?:{_ARG}|kwargs\.{_IDENT})"

IDENT = _matching(_IDENT)
LANG = _known(_languages)
REGEX = Scalar(_regex_ok)
INT = _matching(r"[12]?[0-9]|3[01]", "int")
BOOL = _matching(r"(?i:true|false|yes|no|on|off)", "bool")
NAMES = Rows(IDENT)


def is_name(text: str) -> bool:
    """Whether ``text`` has the shape of a code name (``IDENT``), the one a
    receiver type in ``applies_to`` must have too."""
    return IDENT.ok(text)


#: ``provenance:`` is written by ``stamp_community`` whatever stands there; a
#: file may carry either of the two words core knows.
_PROVENANCE: Dict[str, Shape] = {"provenance": _one_of("builtin", "community")}

#: An HTTP verb, as ``extract.method`` may state one: core's own list, written
#: the way core reads a constant (``literal:GET``). A bare ``GET`` is not an
#: expression core knows and extracts nothing.
_VERBS = "literal:(?:" + "|".join(sorted(HTTP_VERBS)) + ")"

_FRAMEWORK_ROW = Keys({
    "concept": _known(_concepts),
    "decorator": REGEX, "base_class": REGEX, "parent_base_class": REGEX,
    "annotation": REGEX, "parameter_type": REGEX, "adopts": REGEX,
    "extract_path": _matching(rf"{_FROM_CALL}(?:\|{_FROM_CALL}){{0,3}}"),
    "extract_method": _matching(
        "decorator_suffix|decorator_name_upper|annotation_prefix|annotation_name_upper"
        rf"|{_FROM_CALL}"),
    "usage": Keys({"kind": REGEX, "name": REGEX, "position": REGEX}),
    "extract": Keys({
        key: _matching(rf"metadata\.{_IDENT}|context_name|{_VERBS}")
        for key in ("path", "method")}),
})

#: The boundaries a row can be listed under (core's ``CATALOG_BOUNDARY_TYPES``;
#: a test compares the two).
_BOUNDARIES = (
    "browser_storage_read", "browser_storage_write", "command_line_read",
    "db_compose", "db_read", "db_write", "env_read", "env_write", "fs_read",
    "fs_write", "host_info_read", "ipc_listen", "ipc_recv", "ipc_send",
    "logging", "navigation_read", "net_listen", "net_recv", "net_send",
    "process_send", "subprocess",
)

_IO_ROW = Keys({
    "module": IDENT, "functions": NAMES, "methods": NAMES, "attributes": NAMES,
    "simultaneous": BOOL, "returns_handle": BOOL,
    "boundary_ruling": _known(_rulings),
    "abstains_to": _one_of(*_BOUNDARIES),
    "requires_target_kind": _known(_target_kinds),
    "resource_naming": Table(IDENT, Keys({
        "names": Rows(INT), "content": Rows(INT), "danger": BOOL})),
})

#: family -> what the top level of a shared file may hold.
FIELDS: Dict[str, Keys] = {
    # ``id``: a shipped framework's, or a package's name with ``package`` and
    # ``imports`` beside it (:func:`_unanchored`, checked after the shape).
    "frameworks": Keys({
        **_PROVENANCE, "id": IDENT, "language": OneOrMore(LANG),
        "patterns": Rows(_FRAMEWORK_ROW),
        "package": Keys({"ecosystem": _known(_anchorable_ecosystems), "name": IDENT}),
        "imports": Rows(IDENT),
    }),
    "dataflow_patterns": Keys({
        **_PROVENANCE, "language": LANG,
        "library_patterns": Rows(Keys({
            "match": REGEX, "access_mode": _one_of("read", "write", "mutate", "delete")})),
    }),
    "library_signatures": Keys({
        **_PROVENANCE, "language": LANG,
        "signatures": Table(IDENT, IDENT),
        "package_variables": Table(IDENT, IDENT),
        "member_types": Table(IDENT, IDENT),
        "tuple_returns": Table(IDENT, _matching(rf"{_IDENT}(?:,{_IDENT}){{1,7}}")),
    }),
    "function_summaries": Keys({
        **_PROVENANCE,
        "summaries": Rows(Keys({
            "function": IDENT, "param_to_return": Table(INT, BOOL),
            "param_to_self": Table(INT, BOOL), "mutates_self": BOOL, "side_effect": BOOL})),
    }),
    "taint_sources": Keys({
        **_PROVENANCE, "taint_label": _known(_labels),
        "sources": Table(LANG, Rows(Keys({
            "module": IDENT, "functions": NAMES, "methods": NAMES,
            "return_tainted": BOOL, "argument_tainted": Rows(INT),
            "start_at": _one_of("caller", "callee")}))),
    }),
    "taint_sinks": Keys({
        **_PROVENANCE, "zone": _known(_zones),
        "sinks": Table(LANG, Rows(Keys({
            "module": IDENT, "functions": NAMES, "methods": NAMES}))),
    }),
    "taint_sanitizers": Keys({
        **_PROVENANCE,
        "transforms": Rows(Keys({
            "input_taint": _known(_labels), "output_taint": _known(_output_labels),
            "functions": Table(LANG, NAMES)})),
    }),
    "io_primitives": Keys({
        **_PROVENANCE, "language": LANG,
        **{boundary: Rows(_IO_ROW) for boundary in _BOUNDARIES},
    }),
}


# -- the check ---------------------------------------------------------------------

def _document_violation(text: str) -> Violation:
    """What the event stream alone shows to be wrong with ``text``."""
    where = "the document"
    documents = nodes = depth = 0
    for event in yaml.parse(text, Loader=yaml.SafeLoader):
        if isinstance(event, yaml.DocumentStartEvent):
            documents += 1
            if documents > 1:
                return "one-document", where
        elif isinstance(event, yaml.CollectionEndEvent):
            depth -= 1
        elif isinstance(event, yaml.NodeEvent):
            if event.anchor is not None:  # an alias names its anchor too
                return "alias", where
            tag = getattr(event, "tag", None)
            if tag is not None and tag not in _CORE_TAGS:
                return "tag", where
            nodes += 1
            if nodes > MAX_NODES:
                return "too-large", where
            if isinstance(event, yaml.CollectionStartEvent):
                depth += 1
                if depth > MAX_DEPTH:
                    return "too-deep", where
    return None if documents else ("one-document", where)


def _violation(family: str, text: str) -> Violation:
    try:
        found = _document_violation(text)
        if found:
            return found
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except (yaml.YAMLError, ValueError, OverflowError):
        # ValueError and OverflowError: a ``\\U`` escape beyond Unicode.
        return "not-yaml", "the document"
    return FIELDS[family].check(root, "")


def check_fields(family: str, text: str,
                 applies_to: Optional[Sequence[Mapping[str, str]]] = None) -> None:
    """Raise :class:`OverlayError` unless every key and value of ``text`` is
    one a shared ``family`` file may hold. The error holds nothing of ``text``.

    ``applies_to``: the conditions of the record that carries ``text``, for
    the one check that reads them (:func:`_unanchored`)."""
    if family not in FIELDS:
        raise OverlayError("a file of that family cannot be shared")
    found = _violation(family, text)
    if found is None and family == "frameworks":
        found = _unanchored(text, applies_to)
    if found:
        code, where = found
        raise OverlayError(f"{family} overlay refused ({code}) at {where}: {REASONS[code]}")
