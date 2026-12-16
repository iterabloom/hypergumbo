# SPDX-License-Identifier: AGPL-3.0-or-later
"""Assemble ``ui_map.json``: from a UI trigger to the server code it runs.

The map is what the DevTools extension reads (design notebook 2026-12-05,
§4). It is built from two sources, and each claim in it says which:

* **the survey** (hypergumbo's own analysis of the repository): the module
  and function spans, and the call edges with their line numbers. The call
  cascade under a handler, and the effects in it, are walks over these
  edges, so they are as good as hypergumbo's Elixir call graph.
* **the source text**, read by :mod:`.source_text` and
  :mod:`hypergumbo_core.liveview_sites`: the template bindings, the
  ``JS.push`` arguments, the ``handle_event`` clause heads and their
  ``case`` arms, the routes, and the hook code. The survey merges a
  function's clauses into one symbol; the map splits them here, by line,
  and gives each edge to the clause whose lines hold it.

Rules the map keeps (§4): every trigger and handler states ``how_found`` and
a ``confidence``; every lookup key is something a production page exposes
(event names, hook names, element ids, URL paths), with file and line kept
for display only; effects are typed (:mod:`.effects`), so the extension's
plain-language text comes from fixed templates.

Resolution of a trigger to a handler, in order of confidence:

1. ``phx-target={@myself}`` / ``target: @myself`` → the component that owns
   the template (high);
2. ``target: "#id"`` → the module that element id belongs to (a
   ``live_render(..., id: "id")``, a ``live_component`` with that id, or a
   literal ``id="..."`` in a LiveView's or component's own template) (high);
3. no target → the LiveView that owns the template (high), or, for a
   LiveComponent's template, the LiveViews that render that component
   (medium);
4. otherwise every clause with that event name, as candidates (low).

Lifecycle hooks (``attach_hook(socket, name, :handle_event, ...)``) see
every event of every LiveView that mounts them; they are listed as
candidates beside the resolved handler, never instead of it.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from ..discovery import find_non_test_files
from ..liveview_sites import (
    BUILTIN_EVENTS,
    CLIENT,
    EVENT_BINDINGS,
    LIVEVIEW,
    SCANNED_GLOBS,
    SERVER,
    detect_sites,
)
from ..taxonomy import get_language
from .effects import IRREVERSIBLE_KINDS, effect_kind, module_from_line, short_call
from .source_text import (
    Branch,
    FunctionClause,
    SourceText,
    branch_of,
    called_helpers,
    enclosing_tag,
    first_level_branches,
    function_clauses,
    js_navigations,
    js_pushes,
    literal_string,
    literal_value,
    map_literal_entries,
    matching_close,
)

SCHEMA = "hypergumbo.ui_map/1"

#: How deep the call cascade under a handler is expanded. Deeper calls are
#: cut with ``"folded": true``; the extension says so.
MAX_CASCADE_DEPTH = 4
#: How deep template helpers are followed to find a ``JS.push``.
MAX_HELPER_DEPTH = 3


# =============================================================================
# The survey, as the builder reads it
# =============================================================================

@dataclass
class Graph:
    """The parts of a survey the map needs: nodes, spans and call edges."""

    nodes: dict[str, dict[str, Any]] = field(default_factory=dict)
    out_calls: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    functions_by_path: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    modules_by_path: dict[str, list[dict[str, Any]]] = field(default_factory=dict)

    @classmethod
    def from_survey(cls, survey: dict[str, Any]) -> "Graph":
        g = cls()
        for n in survey.get("nodes", []):
            g.nodes[n["id"]] = n
            if n.get("language") != "elixir":
                continue
            if n.get("kind") == "function":
                g.functions_by_path.setdefault(n["path"], []).append(n)
            elif n.get("kind") == "module":
                g.modules_by_path.setdefault(n["path"], []).append(n)
        for e in survey.get("edges", []):
            if e.get("type") == "calls":
                g.out_calls.setdefault(e["src"], []).append(e)
        for lst in (*g.functions_by_path.values(), *g.modules_by_path.values()):
            lst.sort(key=lambda n: (n["span"]["start_line"], -n["span"]["end_line"]))
        return g

    def function_at(self, path: str, line: int) -> dict[str, Any] | None:
        """The innermost survey function whose span holds ``line``."""
        best = None
        for n in self.functions_by_path.get(path, []):
            s = n["span"]
            if s["start_line"] <= line <= s["end_line"]:
                if best is None or s["start_line"] >= best["span"]["start_line"]:
                    best = n
        return best

    def is_first_party_function(self, node_id: str) -> bool:
        n = self.nodes.get(node_id)
        return bool(n and n.get("kind") == "function" and n.get("language") == "elixir"
                    and not node_id.endswith(":external_symbol"))


# =============================================================================
# Modules
# =============================================================================

_DEFMODULE = re.compile(r"^\s*defmodule\s+([\w.]+)\s+do\b", re.MULTILINE)
_USE_KIND = (
    (re.compile(r"\buse\s+[\w.]+,\s*\{?\s*:live_view\b|\buse\s+Phoenix\.LiveView\b"), "live_view"),
    (re.compile(r"\buse\s+[\w.]+,\s*\{?\s*:live_component\b|\buse\s+Phoenix\.LiveComponent\b"),
     "live_component"),
    (re.compile(r"\buse\s+[\w.]+,\s*:router\b|\buse\s+Phoenix\.Router\b"), "router"),
    (re.compile(r"\buse\s+[\w.]+,\s*:(?:html|component|live_component_html)\b"
                r"|\buse\s+Phoenix\.Component\b"), "component"),
)


@dataclass
class Module:
    name: str
    path: str
    start_line: int
    end_line: int
    kind: str  # live_view | live_component | component | router | other
    lifecycle_hook: bool = False

    @property
    def short(self) -> str:
        return self.name.rsplit(".", 1)[-1]


def _modules_in(src: SourceText, graph: Graph) -> list[Module]:
    found: list[tuple[str, int, int]] = []
    survey_mods = graph.modules_by_path.get(src.rel_path, [])
    if survey_mods:
        for n in survey_mods:
            found.append((n["name"], n["span"]["start_line"], n["span"]["end_line"]))
    else:
        starts = [(m.group(1), src.line_of(m.start())) for m in _DEFMODULE.finditer(src.text)]
        for k, (name, line) in enumerate(starts):
            end = starts[k + 1][1] - 1 if k + 1 < len(starts) else len(src.lines)
            found.append((name, line, end))
    mods = []
    for name, start, end in found:
        body = src.span_text(start, end)
        kind = "other"
        for rx, use_kind in _USE_KIND:
            if rx.search(body):
                kind = use_kind
                break
        hook = bool(re.search(r"attach_hook\([^)]*:handle_event", body))
        mods.append(Module(name, src.rel_path, start, end, kind, hook))
    return mods


def _module_at(mods: list[Module], line: int) -> Module | None:
    best = None
    for m in mods:
        if m.start_line <= line <= m.end_line:
            if best is None or m.start_line >= best.start_line:
                best = m
    return best


# =============================================================================
# The builder
# =============================================================================

@dataclass
class Handler:
    hid: str
    module: Module
    clause: FunctionClause
    event: str
    src: SourceText


class UiMapBuilder:
    """Reads one repository (and its survey) and assembles the map."""

    def __init__(self, repo_root: Path, survey: dict[str, Any] | None) -> None:
        self.root = repo_root
        self.graph = Graph.from_survey(survey or {})
        self.files: dict[str, SourceText] = {}
        self.blobs: dict[str, str] = {}
        self.languages: dict[str, str] = {}
        self.modules: dict[str, list[Module]] = {}
        self.module_by_name: dict[str, Module] = {}
        self.clauses: dict[str, list[FunctionClause]] = {}
        self.handlers: list[Handler] = []
        self.info_clauses: list[tuple[Module, FunctionClause, SourceText]] = []
        self._receiver_push_cache: dict[tuple[str, int], list[str]] = {}
        self.template_owner: dict[str, Module | None] = {}
        self.dom_ids: dict[str, tuple[str, str]] = {}  # id -> (module, how)
        self._hooks_cache: dict[str, dict[str, Any]] | None = None
        self.hook_elements: dict[str, list[str]] = {}

    # --- reading -------------------------------------------------------------

    def read_sources(self) -> None:
        for path in sorted(find_non_test_files(self.root, SCANNED_GLOBS)):
            language = get_language(path)
            if language is None:  # pragma: no cover - globs match known languages
                continue
            try:
                data = path.read_bytes()
            except OSError:  # pragma: no cover - a vanished file
                continue
            rel = path.relative_to(self.root).as_posix()
            self.blobs[rel] = blob_sha1(data)
            self.files[rel] = SourceText(rel, data.decode("utf-8", errors="replace"))
            self.languages[rel] = language
        for rel, src in self.files.items():
            if self.languages[rel] != "elixir":
                continue
            mods = _modules_in(src, self.graph)
            self.modules[rel] = mods
            for m in mods:
                self.module_by_name.setdefault(m.name, m)
            clauses = function_clauses(src)
            # A clause inside a survey function span ends no later than it.
            for c in clauses:
                fn = self.graph.function_at(rel, c.start_line)
                if fn is not None:
                    c.end_line = max(c.start_line, min(c.end_line, fn["span"]["end_line"]))
            self.clauses[rel] = clauses
            for c in clauses:
                mod = _module_at(mods, c.start_line)
                if mod is None:
                    continue
                if c.name == "handle_event" and c.args:
                    event = literal_string(c.args[0])
                    if event is not None:
                        hid = f"h:{mod.short}:{event}:{c.start_line}"
                        self.handlers.append(Handler(hid, mod, c, event, src))
                elif c.name == "handle_info" and c.args:
                    self.info_clauses.append((mod, c, src))
        self._templates()
        self._dom_ids()

    def _templates(self) -> None:
        embeds: list[tuple[Module, str]] = []
        for rel, mods in self.modules.items():
            src = self.files[rel]
            for m in re.finditer(r"\bembed_templates\s+\"([^\"]+)\"", src.text):
                mod = _module_at(mods, src.line_of(m.start()))
                if mod is not None:
                    base = str(Path(rel).parent / m.group(1))
                    embeds.append((mod, base))
        for rel, language in self.languages.items():
            if language not in ("heex", "eex", "leex"):
                continue
            owner = None
            stem = rel.split(".", 1)[0]
            sibling = stem + ".ex"
            if self.modules.get(sibling):
                owner = self.modules[sibling][0]
            else:
                for mod, pattern in embeds:
                    if Path(rel).match(pattern + ".*") or Path(rel).match(pattern):
                        owner = mod
                        break
            self.template_owner[rel] = owner

    def owner_at(self, rel: str, line: int) -> Module | None:
        if rel in self.template_owner:
            return self.template_owner[rel]
        return _module_at(self.modules.get(rel, []), line)

    def _dom_ids(self) -> None:
        live_render = re.compile(r"live_render\(\s*[@\w]+\s*,\s*([\w.]+)\s*,[^)]*?\bid:\s*\"([^\"]+)\"")
        component_call = re.compile(r"live_component\(\s*([\w.]+)\s*,[^)]*?\bid:\s*\"([^\"]+)\"")
        for rel, src in self.files.items():
            if self.languages[rel] not in ("elixir", "heex", "eex", "leex"):
                continue
            for m in live_render.finditer(src.text):
                self._add_dom_id(m.group(2), m.group(1), rel, src.line_of(m.start()), "live_render id")
            for m in component_call.finditer(src.text):
                self._add_dom_id(m.group(2), m.group(1), rel, src.line_of(m.start()),
                                 "live_component id")
            for m in re.finditer(r"<\.live_component\b", src.text):
                tag = enclosing_tag(src.text, m.start() + 1)
                if tag is None:  # pragma: no cover - the match is a tag
                    continue
                module = tag.attrs.get("module", "").strip("{} ")
                dom = literal_string(tag.attrs.get("id", ""))
                if module and dom:
                    self._add_dom_id(dom, module, rel, src.line_of(m.start()), "live_component id")
            for m in re.finditer(r"\bid=\"([A-Za-z][\w-]*)\"", src.text):
                owner = self.owner_at(rel, src.line_of(m.start()))
                if owner is not None and owner.kind in ("live_view", "live_component"):
                    self._add_dom_id(m.group(1), owner.name, rel, src.line_of(m.start()),
                                     "element id in its template")

    def _add_dom_id(self, dom: str, module: str, rel: str, line: int, how: str) -> None:
        full = self._resolve_module_name(module, rel, line)
        if dom not in self.dom_ids:
            self.dom_ids[dom] = (full, f"{how} at {rel}:{line}")

    def _resolve_module_name(self, name: str, rel: str, line: int) -> str:
        """An alias (``PlayerLive``) to the full name, when one module ends so."""
        if name in self.module_by_name:
            return name
        hits = [m for m in self.module_by_name if m.endswith("." + name)]
        if len(hits) == 1:
            return hits[0]
        here = self.owner_at(rel, line)
        if here is not None:
            prefix = here.name.rsplit(".", 1)[0]
            for cand in (f"{prefix}.{name}", f"{here.name}.{name}"):
                if cand in self.module_by_name:
                    return cand
        return name

    # --- helpers -------------------------------------------------------------

    def _helper_bodies(self, name: str, near: Module | None) -> list[tuple[Module, str, int]]:
        """Bodies of functions called ``name``: same module first, then any."""
        found: list[tuple[Module, str, int]] = []
        for rel, clauses in self.clauses.items():
            src = self.files[rel]
            for c in clauses:
                if c.name != name:
                    continue
                mod = _module_at(self.modules[rel], c.start_line)
                if mod is None:  # pragma: no cover - a def outside a module
                    continue
                found.append((mod, src.span_text(c.start_line, c.end_line), c.start_line))
        if near is not None:
            local = [f for f in found if f[0].name == near.name]
            if local:
                return local
        return found

    def _resolve_expression(self, expr: str, owner: Module | None,
                            depth: int = 0, trail: tuple[str, ...] = ()) -> tuple[list[dict[str, Any]], list[str], list[str]]:
        """``(pushes, navigations, how_found)`` for a template expression."""
        pushes = [
            {"event": p.event, "target": p.target, "value_keys": p.value_keys,
             "via": list(trail)}
            for p in js_pushes(expr)
        ]
        navs = js_navigations(expr)
        how: list[str] = []
        if pushes:
            how.append("JS.push(" + ", ".join(f'"{p["event"]}"' for p in pushes) + ")"
                       + (" in " + trail[-1] + "()" if trail else ""))
        if depth >= MAX_HELPER_DEPTH:
            return pushes, navs, how
        for name in called_helpers(expr):
            if name in trail:
                continue
            for mod, body, _line in self._helper_bodies(name, owner)[:3]:
                body_expr = body.split("\n", 1)[1] if "\n" in body else body
                p2, n2, h2 = self._resolve_expression(body_expr, mod, depth + 1, (*trail, name))
                if p2 or n2:
                    how.append(f"calls helper {name}()")
                pushes.extend(p2)
                navs.extend(n2)
                how.extend(h for h in h2 if h not in how)
        return pushes, navs, how

    # --- triggers ------------------------------------------------------------

    def triggers(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        attr_rx = re.compile(r"\b(phx-[a-z][a-z-]*|[a-z_][\w]*)=(\"|\{)")
        for rel in sorted(self.files):
            language = self.languages[rel]
            if language not in ("elixir", "heex", "eex", "leex"):
                continue
            src = self.files[rel]
            for m in attr_rx.finditer(src.text):
                name = m.group(1)
                is_binding = name.startswith("phx-")
                if is_binding and name[4:] not in EVENT_BINDINGS:
                    continue
                value_start = m.end() - 1
                if src.text[value_start] == "{":
                    close = matching_close(src.text, value_start)
                    if close < 0:
                        continue
                    raw = src.text[value_start:close + 1]
                else:
                    close = src.text.find('"', value_start + 1)
                    raw = src.text[value_start:close + 1]
                if not is_binding and "JS.push" not in raw:
                    continue
                if is_binding and raw.startswith('"') and language == "elixir" and not self._in_sigil(src, m.start()):
                    continue
                line = src.line_of(m.start())
                trig = self._trigger(rel, src, line, m.start(), name, raw)
                if trig is not None:
                    out.append(trig)
        out.extend(self._hook_triggers())
        for k, t in enumerate(out, 1):
            t["id"] = f"t{k:03d}"
        return out

    @staticmethod
    def _in_sigil(src: SourceText, offset: int) -> bool:
        before = src.text[:offset]
        return before.count('~H"""') > before.count('"""') - before.count('~H"""')

    def _trigger(self, rel: str, src: SourceText, line: int, offset: int,
                 attribute: str, raw: str) -> dict[str, Any] | None:
        owner = self.owner_at(rel, line)
        tag = enclosing_tag(src.text, offset)
        tag_name = tag.name if tag else None
        attrs = tag.attrs if tag else {}
        dom_id = literal_string(attrs.get("id", "")) if attrs.get("id") else None
        tag_target = attrs.get("phx-target")
        how: list[str] = []
        literal = literal_string(raw) if raw.startswith('"') else None
        if attribute == "phx-auto-recover" and literal == "ignore":
            return None
        if literal is not None:
            pushes: list[dict[str, Any]] = [
                {"event": literal, "target": None, "value_keys": [], "via": []}]
            navs: list[str] = []
            how.append(f'{attribute}="{literal}"')
        else:
            pushes, navs, how = self._resolve_expression(raw, owner)
        if tag_target:
            t = tag_target.strip("{} ")
            lit = literal_string(tag_target)
            for p in pushes:
                if p["target"] is None:
                    p["target"] = lit if lit is not None else t
            how.append(f"phx-target={tag_target}")
        trig: dict[str, Any] = {
            "file": rel, "line": line, "tag": tag_name, "attribute": attribute,
            "dom_id": dom_id, "owner": owner.name if owner else None,
            "how_found": how,
        }
        if not attribute.startswith("phx-"):
            trig["how_found"] = [f"passed to component attribute {attribute}"] + how
        if pushes:
            builtin = all(p["event"] in BUILTIN_EVENTS for p in pushes)
            trig["kind"] = "builtin" if builtin else "server_event"
            trig["event"] = pushes[0]["event"]
            trig["pushes"] = pushes
            trig["target"] = pushes[0]["target"]
            if builtin:
                trig["handlers"] = []
                trig["confidence"] = "high"
                trig["how_found"].append("LiveView's own event, answered by LiveView itself")
            else:
                self._resolve_handlers(trig, owner)
        elif navs:
            trig["kind"] = "patch" if "patch" in navs else "navigate"
            trig["event"] = None
            trig["handlers"] = []
            trig["confidence"] = "medium"
            trig["how_found"].append(
                "changes the URL in the page: the server runs handle_params of the "
                "LiveView for the new URL" if trig["kind"] == "patch"
                else "navigates to another LiveView, which mounts on the server")
        else:
            if attribute.startswith("phx-") and raw.startswith("{"):
                trig["kind"] = "client_only"
                trig["event"] = None
                trig["handlers"] = []
                trig["confidence"] = "medium"
                trig["how_found"].append("no JS.push found: runs in the browser only")
            else:
                return None
        return trig

    def _candidate_modules(self, push: dict[str, Any], owner: Module | None) -> tuple[list[str], str, str]:
        """(module names, confidence, how) for where one push goes."""
        target = push.get("target")
        if target == "@myself":
            if owner is not None:
                return [owner.name], "high", f"targets @myself, the component {owner.short}"
        elif isinstance(target, str) and target.startswith("#"):
            hit = self.dom_ids.get(target[1:])
            if hit:
                return [hit[0]], "high", f'target "{target}" is {hit[0].rsplit(".", 1)[-1]} ({hit[1]})'
            return [], "low", f'target "{target}" names no element id the map knows'
        elif target:
            return [], "low", f"target {target} is computed; candidates by event name"
        if owner is not None and owner.kind == "live_view":
            return [owner.name], "high", f"no target: goes to the LiveView {owner.short}"
        if owner is not None and owner.kind == "live_component":
            parents = self._renderers_of(owner)
            if parents:
                return parents, "medium", (
                    f"no target inside the component {owner.short}: goes to the LiveView "
                    "that renders it")
        return [], "low", "no target, and the template's LiveView is not known"

    def _renderers_of(self, component: Module) -> list[str]:
        out: list[str] = []
        pat = re.compile(r"module=\{\s*(" + re.escape(component.name) + "|" +
                         re.escape(component.short) + r")\s*\}|live_component\(\s*(?:"
                         + re.escape(component.name) + "|" + re.escape(component.short) + r")\b")
        for rel, src in self.files.items():
            for m in pat.finditer(src.text):
                owner = self.owner_at(rel, src.line_of(m.start()))
                if owner is None or owner.name == component.name:
                    continue  # a render in no module's text, or a component rendering itself
                if owner.kind == "live_view" and owner.name not in out:
                    out.append(owner.name)
                elif owner.kind == "live_component":
                    for p in self._renderers_of(owner):
                        if p not in out:
                            out.append(p)
        return out

    def _resolve_handlers(self, trig: dict[str, Any], owner: Module | None) -> None:
        hids: list[str] = []
        confidence = "high"
        for push in trig["pushes"]:
            if push["event"] in BUILTIN_EVENTS:
                continue
            modules, conf, how = self._candidate_modules(push, owner)
            trig["how_found"].append(how)
            matched = [h for h in self.handlers if h.event == push["event"] and h.module.name in modules]
            if not matched:
                matched = [h for h in self.handlers if h.event == push["event"] and not h.module.lifecycle_hook]
                if matched:
                    conf = "low"
                    trig["how_found"].append(
                        f'one of {len(matched)} handle_event("{push["event"]}") clauses by name')
            hooks = [h for h in self.handlers if h.event == push["event"] and h.module.lifecycle_hook
                     and h not in matched]
            if hooks and matched:
                trig["how_found"].append("a lifecycle hook (attach_hook) also sees this event")
            elif hooks:
                conf = "medium"
                trig["how_found"].append(
                    "taken by a lifecycle hook (attach_hook), which sees this event in every "
                    "LiveView that mounts it")
            for h in [*matched, *hooks]:
                if h.hid not in hids:
                    hids.append(h.hid)
            confidence = _weaker(confidence, conf if (matched or hooks) else "none")
        trig["handlers"] = hids
        trig["confidence"] = confidence if hids else "none"
        if not hids:
            trig["how_found"].append("no handle_event clause takes this event")

    def _hook_triggers(self) -> list[dict[str, Any]]:
        out = []
        for hook, info in sorted(self.hooks().items()):
            for send in info["sends"]:
                trig = {
                    "file": info["file"], "line": send["line"], "tag": None,
                    "attribute": f"hook:{hook}", "dom_id": None, "owner": None,
                    "how_found": [f'this.pushEvent("{send["event"]}") in hook {hook}'],
                    "kind": "server_event", "event": send["event"],
                    "pushes": [{"event": send["event"], "target": None, "value_keys": [],
                                "via": []}],
                    "target": None,
                }
                hook_owners = self.hook_elements.get(hook, [])
                owners = [self.module_by_name[o] for o in hook_owners if o in self.module_by_name]
                owner = owners[0] if len(owners) == 1 else None
                if owner:
                    trig["owner"] = owner.name
                self._resolve_handlers(trig, owner)
                out.append(trig)
            for dyn in info.get("dynamic_sends", []):
                out.extend(self._dataset_triggers(hook, info["file"], dyn))
        return out

    def _dataset_triggers(self, hook: str, js_file: str, dyn: dict[str, Any]) -> list[dict[str, Any]]:
        """Triggers for a hook that pushes the event named in a data attribute.

        ``this.pushEvent(this.el.dataset["drop"], ...)`` sends whatever the
        element's ``data-drop`` says. A literal ``data-drop="e"`` names the
        event; ``data-drop={@attr}`` in a component names it at each place
        that renders the component with ``attr="e"`` (or an expression
        holding the string ``"e"``). Those call sites are the triggers, and
        their template's LiveView is the target (medium confidence: the
        expression may yield no event at all).
        """
        attr_name = dyn["data_attribute"]
        out: list[dict[str, Any]] = []
        sites: list[tuple[str, int, str, str]] = []  # (file, line, event, how)
        assign_rx = re.compile(re.escape(attr_name) + r"=(?:\"([^\"]+)\"|\{\s*@(\w+)\s*\})")
        passed: set[str] = set()
        for rel, src in sorted(self.files.items()):
            if self.languages[rel] not in ("elixir", "heex", "eex", "leex"):
                continue
            for m in assign_rx.finditer(src.text):
                if m.group(1):
                    sites.append((rel, src.line_of(m.start()), m.group(1),
                                  f'{attr_name}="{m.group(1)}"'))
                else:
                    passed.add(m.group(2))
        for assign in sorted(passed):
            rx = re.compile(r"(?<![@\w-])" + re.escape(assign) + r"=(\"[^\"]*\"|\{)")
            for rel, src in sorted(self.files.items()):
                if self.languages[rel] not in ("elixir", "heex", "eex", "leex"):
                    continue
                for m in rx.finditer(src.text):
                    raw = m.group(1)
                    if raw == "{":
                        close = matching_close(src.text, m.end() - 1)
                        raw = src.text[m.end() - 1:close + 1] if close >= 0 else ""
                    for ev in re.findall(r"\"([\w:.-]+)\"", raw):
                        sites.append((rel, src.line_of(m.start()), ev,
                                      f"{assign}={raw} renders {attr_name}={{@{assign}}}"))
        for rel, line, event, how in sites:
            owner = self.owner_at(rel, line)
            trig: dict[str, Any] = {
                "file": rel, "line": line, "tag": None, "attribute": f"hook:{hook}",
                "dom_id": None, "owner": owner.name if owner else None,
                "how_found": [f"hook {hook} pushes the event named by {attr_name} "
                              f"({js_file}:{dyn['line']})", how],
                "kind": "server_event", "event": event,
                "pushes": [{"event": event, "target": None, "value_keys": [], "via": []}],
                "target": None,
            }
            self._resolve_handlers(trig, owner)
            trig["confidence"] = _weaker(trig["confidence"], "medium")
            out.append(trig)
        return out

    # --- hooks ---------------------------------------------------------------

    def hooks(self) -> dict[str, dict[str, Any]]:
        """JS hooks: where each is defined and what it sends and receives."""
        if self._hooks_cache is not None:
            return self._hooks_cache
        hooks: dict[str, dict[str, Any]] = {}
        define = re.compile(r"(?:Hooks\.(\w+)\s*=|^\s*(?:let|const|var)\s+(\w+)\s*=\s*\{\s*$"
                            r"|^\s{2,}([A-Z]\w*)\s*:\s*\{)", re.MULTILINE)
        for rel in sorted(self.files):
            if self.languages[rel] not in ("javascript", "typescript"):
                continue
            src = self.files[rel]
            defs = [(m.group(1) or m.group(2) or m.group(3), src.line_of(m.start()))
                    for m in define.finditer(src.text)]
            if not defs:
                continue
            for site in detect_sites(src.text, self.languages[rel]):
                if site.protocol != LIVEVIEW:
                    continue
                name = None
                for d_name, d_line in defs:
                    if d_line <= site.line:
                        name = d_name
                if name is None:
                    continue
                entry = hooks.setdefault(name, {"file": rel, "line": dict(defs)[name],
                                                "sends": [], "receives": []})
                key = "sends" if site.role == "send" else "receives"
                entry[key].append({"event": site.event, "line": site.line})
            for d_name, d_line in defs:
                hooks.setdefault(d_name, {"file": rel, "line": d_line, "sends": [], "receives": []})
            for m in _DATASET_PUSH.finditer(src.text):
                line = src.line_of(m.start())
                name = None
                for d_name, d_line in defs:
                    if d_line <= line:
                        name = d_name
                if name is None:  # pragma: no cover - defs precede their bodies
                    continue
                key = m.group(1) or m.group(2)
                attr = "data-" + re.sub(r"([A-Z])", lambda c: "-" + c.group(1).lower(), key)
                hooks[name].setdefault("dynamic_sends", []).append(
                    {"data_attribute": attr, "line": line})
        # Which modules' templates name each hook.
        elements: dict[str, list[str]] = {}
        for rel, src in self.files.items():
            if self.languages[rel] not in ("elixir", "heex", "eex", "leex"):
                continue
            for m in re.finditer(r"phx-hook=(?:\"(\w+)\"|\{[^}]*?\"(\w+)\"[^}]*\})", src.text):
                name = m.group(1) or m.group(2)
                owner = self.owner_at(rel, src.line_of(m.start()))
                if owner is not None:
                    elements.setdefault(name, [])
                    if owner.name not in elements[name]:
                        elements[name].append(owner.name)
        # Only names a template uses, or that send/receive, are hooks.
        self._hooks_cache = {k: v for k, v in hooks.items()
                             if k in elements or v["sends"] or v["receives"]
                             or v.get("dynamic_sends")}
        self.hook_elements = elements
        for name, mods in elements.items():
            if name in self._hooks_cache:
                self._hooks_cache[name]["used_by"] = mods
        return self._hooks_cache

    # --- handlers and their cascade -----------------------------------------

    def handler_entry(self, h: Handler) -> dict[str, Any]:
        c = h.clause
        pattern = c.args[1] if len(c.args) > 1 else ""
        entries = map_literal_entries(pattern)
        literals: dict[str, Any] = {}
        for k, v in entries.items():
            lit = literal_value(v)
            if lit is not None:
                literals[k] = lit
        branches = first_level_branches(h.src, c.head_end_line, c.end_line)
        fn = self.graph.function_at(h.src.rel_path, c.start_line)
        calls: list[dict[str, Any]] = []
        effects: list[dict[str, Any]] = []
        replies: list[dict[str, Any]] = []
        if fn is not None:
            edges = [e for e in self.graph.out_calls.get(fn["id"], [])
                     if c.start_line <= int(e.get("line") or 0) <= c.end_line]
            calls, effects, replies = self._cascade(
                h.src, edges, depth=1, stack=(fn["id"],), via=(), branches=branches)
        # push_event written in the clause itself (an imported call the survey
        # may not hold as an edge).
        for site in detect_sites(h.src.span_text(c.start_line, c.end_line), "elixir"):
            if site.role == "send" and site.side == SERVER and site.protocol == LIVEVIEW:
                line = c.start_line + site.line - 1
                if not any(r["push_event"] == site.event and r["at"].endswith(f":{line}")
                           for r in replies):
                    replies.append({"push_event": site.event, "at": f"{h.src.rel_path}:{line}",
                                    "via": [], "branch": branch_of(branches, line)})
        for r in replies:
            r["js_receivers"] = self.js_receivers(r["push_event"])
        self._attach_receivers(effects)
        entry: dict[str, Any] = {
            "module": h.module.name,
            "module_kind": h.module.kind,
            "event": h.event,
            "file": h.src.rel_path,
            "line": c.start_line,
            "end_line": c.end_line,
            "clause": f"{h.src.rel_path}:{c.start_line}-{c.end_line}",
            "lifecycle_hook": h.module.lifecycle_hook,
            "private": c.private,
            "params_pattern": " ".join(pattern.split()),
            "param_keys": sorted(entries),
            "param_literals": literals,
            "guard": c.guard,
            "branches": [
                {"head": b.head, "lines": [b.start_line, b.end_line]} for b in branches
            ],
            "calls": calls,
            "effects": effects,
            "replies": replies,
            "how_found": [
                f'def{"p" if c.private else ""} handle_event("{h.event}", ...) at '
                f"{h.src.rel_path}:{c.start_line}",
                "clause lines split from the survey's merged handle_event by the next clause head",
            ] + (["the module attaches it with attach_hook(..., :handle_event, ...)"]
                 if h.module.lifecycle_hook else []),
        }
        if fn is None:
            entry["how_found"].append("the survey has no function here: no call cascade")
        return entry

    def _cascade(self, src: SourceText, edges: Iterable[dict[str, Any]], depth: int,
                 stack: tuple[str, ...], via: tuple[str, ...],
                 branches: list[Branch] | None = None
                 ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        calls: list[dict[str, Any]] = []
        effects: list[dict[str, Any]] = []
        replies: list[dict[str, Any]] = []
        seen: set[tuple[str, int]] = set()
        for e in sorted(edges, key=lambda e: (int(e.get("line") or 0), e["dst"])):
            line = int(e.get("line") or 0)
            key = (e["dst"], line)
            if key in seen:
                continue
            seen.add(key)
            branch = branch_of(branches, line) if branches else None
            at = f"{src.rel_path}:{line}"
            if self.graph.is_first_party_function(e["dst"]):
                node = self.graph.nodes[e["dst"]]
                qname = node.get("name") or node["id"]
                call: dict[str, Any] = {
                    "function": qname,
                    "at": f'{node["path"]}:{node["span"]["start_line"]}',
                    "called_at": at,
                    "branch": branch,
                }
                if e["dst"] in stack:
                    call["folded"] = True
                    call["fold_reason"] = "recursive"
                elif depth >= MAX_CASCADE_DEPTH:
                    call["folded"] = True
                    call["fold_reason"] = "depth"
                else:
                    callee_src = self.files.get(node["path"])
                    if callee_src is not None:
                        sub_c, sub_e, sub_r = self._cascade(
                            callee_src, self.graph.out_calls.get(e["dst"], []), depth + 1,
                            (*stack, e["dst"]), (*via, qname.rsplit(".", 1)[-1]))
                        call["calls"] = sub_c
                        call["effects"] = sub_e
                        for r in sub_r:
                            r["branch"] = branch
                        replies.extend(sub_r)
                        for sub_fx in sub_e:
                            fx_copy = dict(sub_fx)
                            fx_copy["branch"] = branch
                            if fx_copy["kind"] == "broadcast" and not fx_copy.get("message_tags"):
                                # The message may be an argument here, at the call site.
                                fx_copy["message_tags"] = _message_tags(
                                    _call_text(src, line, qname.rsplit(".", 1)[-1]))
                            effects.append(fx_copy)
                    else:  # pragma: no cover - the survey's own file
                        call["folded"] = True
                        call["fold_reason"] = "source not read"
                calls.append(call)
                continue
            ref = e.get("dst_ref") or {}
            name = ref.get("name") or e["dst"].split(":")[-2]
            module = ref.get("module_path")
            line_text = src.line_text(line)
            if not module or module == "external":
                module = module_from_line(line_text, name)
            kind = effect_kind(module, name)
            if kind is None:
                continue
            fx: dict[str, Any] = {
                "kind": kind,
                "call": short_call(module, name),
                "at": at,
                "via": list(via),
                "branch": branch,
                "irreversible": kind in IRREVERSIBLE_KINDS,
            }
            if kind == "push_to_browser":
                ev = [s.event for s in detect_sites(line_text, "elixir")
                      if s.role == "send" and s.protocol == LIVEVIEW]
                if ev:
                    fx["event"] = ev[0]
                    replies.append({"push_event": ev[0], "at": at, "via": list(via),
                                    "branch": branch})
            if kind == "broadcast":
                fx["message_tags"] = _message_tags(_call_text(src, line, name))
            effects.append(fx)
        return calls, effects, replies

    def _attach_receivers(self, effects: list[dict[str, Any]]) -> None:
        for fx in effects:
            if fx["kind"] != "broadcast":
                continue
            tags = fx.get("message_tags", [])
            receivers = []
            for mod, clause, src in self.info_clauses:
                head = clause.args[0] if clause.args else ""
                for tag in tags:
                    if (tag.startswith(":") and re.search(r"\{\s*" + re.escape(tag) + r"\b", head)) or \
                       (not tag.startswith(":") and re.search(r"\b" + re.escape(tag) + r"\{", head)):
                        receivers.append({
                            "module": mod.name, "module_kind": mod.kind,
                            "at": f"{src.rel_path}:{clause.start_line}",
                            "how_found": f"handle_info head matches {tag}",
                            "pushes": self._receiver_pushes(clause, src),
                        })
                        break
            fx["receivers"] = receivers

    def _receiver_pushes(self, clause: FunctionClause, src: SourceText) -> list[str]:
        """The events a ``handle_info`` clause pushes to its browser.

        A broadcast reaches the browser as the receivers' ``push_event``s, not
        in the reply to the click, so these names are what lets the extension
        tell which branch of a handler ran (play versus pause) from the events
        that come back.
        """
        key = (src.rel_path, clause.start_line)
        cached = self._receiver_push_cache.get(key)
        if cached is not None:
            return cached
        events: set[str] = set()
        fn = self.graph.function_at(src.rel_path, clause.start_line)
        if fn is not None:
            edges = [e for e in self.graph.out_calls.get(fn["id"], [])
                     if clause.start_line <= int(e.get("line") or 0) <= clause.end_line]
            _calls, _effects, replies = self._cascade(
                src, edges, depth=1, stack=(fn["id"],), via=())
            events.update(r["push_event"] for r in replies)
        for site in detect_sites(src.span_text(clause.start_line, clause.end_line), "elixir"):
            if site.role == "send" and site.side == SERVER and site.protocol == LIVEVIEW:
                events.add(site.event)
        result = sorted(events)
        self._receiver_push_cache[key] = result
        return result

    def js_receivers(self, event: str) -> list[str]:
        out = []
        for rel, src in self.files.items():
            if self.languages[rel] not in ("javascript", "typescript"):
                continue
            for site in detect_sites(src.text, self.languages[rel]):
                if site.role == "receive" and site.side == CLIENT and site.protocol == LIVEVIEW \
                        and site.event == event:
                    out.append(f"{rel}:{site.line}")
        return out

    # --- routes --------------------------------------------------------------

    def routes(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for rel, mods in sorted(self.modules.items()):
            if not any(m.kind == "router" for m in mods):
                continue
            src = self.files[rel]
            stack: list[tuple[int, str, str]] = []  # (indent, path prefix, alias)
            for lineno, text in enumerate(src.lines, 1):
                stripped = text.strip()
                indent = len(text) - len(text.lstrip())
                while stack and stripped == "end" and indent <= stack[-1][0]:
                    stack.pop()
                    break
                sm = re.match(r"scope\s+\"([^\"]*)\"(?:\s*,\s*([\w.]+))?.*\bdo\s*$", stripped)
                if sm:
                    stack.append((indent, sm.group(1), sm.group(2) or ""))
                    continue
                if re.match(r"(live_session|pipe_through)\b.*\bdo\s*$", stripped):
                    stack.append((indent, "", ""))
                    continue
                lm = re.match(r"live\s+\"([^\"]*)\"\s*,\s*([\w.]+)(?:\s*,\s*:(\w+))?", stripped)
                if not lm:
                    continue
                prefix = "".join(p for _i, p, _a in stack).replace("//", "/")
                alias = ".".join(a for _i, _p, a in stack if a)
                path = (prefix.rstrip("/") + "/" + lm.group(1).lstrip("/")) if prefix else lm.group(1)
                path = "/" + path.strip("/") if path.strip("/") else "/"
                module = f"{alias}.{lm.group(2)}" if alias else lm.group(2)
                out.append({"pattern": path, "live_view": module, "action": lm.group(3),
                            "at": f"{rel}:{lineno}"})
        return out

    # --- the whole map -------------------------------------------------------

    def build(self) -> dict[str, Any]:
        self.read_sources()
        self.hooks()
        triggers = self.triggers()
        handlers = {h.hid: self.handler_entry(h) for h in self.handlers}
        routes = self.routes()

        by_event: dict[str, list[str]] = {}
        by_module_event: dict[str, list[str]] = {}
        for hid, h in handlers.items():
            by_event.setdefault(h["event"], []).append(hid)
            by_module_event.setdefault(f'{h["module"]}|{h["event"]}', []).append(hid)
        by_trigger_event: dict[str, list[str]] = {}
        for t in triggers:
            for p in t.get("pushes", []):
                lst = by_trigger_event.setdefault(p["event"], [])
                if t["id"] not in lst:
                    lst.append(t["id"])
        hooks = self.hooks()
        by_hook = {
            name: {"defined_at": f'{info["file"]}:{info["line"]}',
                   "triggers": [t["id"] for t in triggers if t["attribute"] == f"hook:{name}"],
                   "sends": [s["event"] for s in info["sends"]],
                   "receives": [r["event"] for r in info["receives"]],
                   "used_by": info.get("used_by", [])}
            for name, info in sorted(hooks.items())
        }
        modules = {
            m.name: {"kind": m.kind, "at": f"{m.path}:{m.start_line}",
                     "lifecycle_hook": m.lifecycle_hook}
            for mods in self.modules.values() for m in mods
            if m.kind in ("live_view", "live_component", "component") or m.lifecycle_hook
        }

        triggered = {hid for t in triggers for hid in t.get("handlers", [])}
        unresolved = [
            {"trigger": t["id"], "event": t.get("event"), "at": f'{t["file"]}:{t["line"]}',
             "reason": "no handle_event clause takes this event; clicking it crashes the "
                       "LiveView process"}
            for t in triggers if t.get("kind") == "server_event" and not t.get("handlers")
        ]
        rendered = set()
        for src in self.files.values():
            for m in re.finditer(r"module=\{\s*([\w.]+)\s*\}|live_component\(\s*([\w.]+)", src.text):
                rendered.add((m.group(1) or m.group(2)).rsplit(".", 1)[-1])
        checks = {
            "unhandled_events": unresolved,
            "untriggered_handlers": [
                {"handler": hid, "event": h["event"], "at": h["clause"]}
                for hid, h in handlers.items()
                if hid not in triggered and not h["lifecycle_hook"]
            ],
            "unrendered_components": [
                {"module": m.name, "at": f"{m.path}:{m.start_line}"}
                for mods in self.modules.values() for m in mods
                if m.kind == "live_component" and m.short not in rendered
            ],
        }
        counts: dict[str, int] = {}
        for t in triggers:
            k = t.get("kind", "?")
            if k == "server_event" and not t.get("handlers"):
                k = "unresolved"
            counts[k] = counts.get(k, 0) + 1
        commit, dirty = source_state(self.root, self.blobs)
        return {
            "schema": SCHEMA,
            "repo": self.root.name,
            "commit": commit,
            "dirty": dirty,
            "inputs": len(self.files),
            "frameworks": ["phoenix_live_view"] if any(
                m.kind == "live_view" for mods in self.modules.values() for m in mods) else [],
            "routes": routes,
            "modules": modules,
            "triggers": triggers,
            "trigger_counts": counts,
            "handlers": handlers,
            "hooks": by_hook,
            "lookup": {
                "by_event": by_event,
                "by_module_event": by_module_event,
                # The design's name for the same table: the route gives the module.
                "by_route_event": by_module_event,
                "by_trigger_event": by_trigger_event,
                "by_hook": {k: v["triggers"] for k, v in by_hook.items()},
                "by_dom_id": {k: v[0] for k, v in sorted(self.dom_ids.items())},
            },
            "checks": checks,
            "unresolved": unresolved,
        }


_DATASET_PUSH = re.compile(
    r"\.pushEvent(?:To)?\(\s*(?:[^,()]+,\s*)?this\.el\.dataset(?:\[\s*[\"'](\w+)[\"']\s*\]|\.(\w+))")

_CONF_ORDER = {"high": 3, "medium": 2, "low": 1, "none": 0}


def _weaker(a: str, b: str) -> str:
    return a if _CONF_ORDER[a] <= _CONF_ORDER[b] else b


_STRUCT = re.compile(r"%((?:[A-Z]\w*\.)*([A-Z]\w*))\{")
_TUPLE_ATOM = re.compile(r"\{\s*(:\w+)")


def _message_tags(line_text: str) -> list[str]:
    """What identifies a broadcast message on its line: struct names, tuple tags."""
    tags = [m.group(2) for m in _STRUCT.finditer(line_text)]
    tags += [m.group(1) for m in _TUPLE_ATOM.finditer(line_text) if m.group(1) not in tags]
    return tags


def _call_text(src: SourceText, line: int, name: str) -> str:
    """The text of the call to ``name`` on ``line``, with all its arguments.

    A call's arguments often run past its first line (``broadcast!(id,\n
    %Events.Play{...})``); the message tags of a broadcast are read from
    them. Falls back to the line itself when no bracketed call is found.
    """
    start = src.offset_of(line)
    at = src.text.find(name + "(", start, start + len(src.line_text(line)) + 1)
    if at < 0:
        return src.line_text(line)
    close = matching_close(src.text, at + len(name))
    if close < 0:
        return src.line_text(line)
    return src.text[at:close + 1]


def blob_sha1(data: bytes) -> str:
    """git's object id for ``data`` as a blob."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def source_state(root: Path, blobs: dict[str, str]) -> tuple[str | None, bool | None]:
    """``(commit, dirty)`` for the files the map was read from.

    ``commit`` is HEAD. ``dirty`` says whether any input file differs from
    HEAD's copy (or is not in HEAD): the git blob id of each file read is
    compared with ``git ls-tree -r HEAD``. ``git status`` is not used: it
    runs the repository's own clean filters (see
    :func:`hypergumbo_core.safety_zones.repo_inspect_git`). Both are None
    outside a git repository; the extension then shows no drift.
    """
    import subprocess  # nosec B404 - only for SubprocessError; the call goes through repo_inspect_git

    from ..safety_zones import repo_inspect_git

    def git(*args: str) -> str | None:
        try:
            proc = repo_inspect_git(["git", "-C", str(root), *args], capture_output=True,
                                    text=True, check=False, timeout=30)
        except (OSError, subprocess.SubprocessError):  # pragma: no cover - no git on the machine
            return None
        return proc.stdout if proc.returncode == 0 else None

    head = git("rev-parse", "HEAD")
    if not head:
        return None, None
    tree = git("ls-tree", "-r", "--full-tree", "HEAD")
    if tree is None:  # pragma: no cover - HEAD resolved but its tree did not
        return head.strip(), None
    committed: dict[str, str] = {}
    for row in tree.splitlines():
        meta, _tab, path = row.partition("\t")
        parts = meta.split()
        if len(parts) == 3 and parts[1] == "blob":
            committed[path] = parts[2]
    prefix = git("rev-parse", "--show-prefix") or ""
    prefix = prefix.strip()
    dirty = any(committed.get(prefix + rel) != sha for rel, sha in blobs.items())
    return head.strip(), dirty


def build_ui_map(repo_root: Path, survey: dict[str, Any] | None) -> dict[str, Any]:
    """The map for ``repo_root``, from its survey (None: no call cascade)."""
    return UiMapBuilder(repo_root, survey).build()

