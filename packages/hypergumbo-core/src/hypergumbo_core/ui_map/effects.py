# SPDX-License-Identifier: AGPL-3.0-or-later
"""Typing a call as an effect a person would care about.

The DevTools extension turns each effect into a plain-language line from a
fixed template ("reads from the database", "runs a separate program on the
server"). Templates can only be fixed if the effects are typed, so this
module maps a call, named by its module and function, to one kind from a
closed list, :data:`EFFECT_KINDS`. A call that matches no rule is not an
effect: it is either a first-party call (followed in the cascade) or a call
nobody needs explained (``assign``, ``Enum.map``).

The rules read the qualified name the survey gives a call edge
(``dst_ref.module_path`` + ``name``), and fall back to the text of the call
line when the survey has no module (an imported function such as
``put_flash`` or a call through an alias it could not resolve). The module
match is on the last segment(s), so ``LiveBeats.Repo`` and ``MyApp.Repo``
are both ``Repo``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

#: Every effect kind the map can carry. The extension's plain-language
#: templates are keyed on these, so a new kind needs a template there too.
EFFECT_KINDS = (
    "db_read", "db_write", "db_delete", "db_transaction",
    "file_read", "file_write", "file_delete",
    "external_program", "external_http",
    "broadcast", "push_to_browser", "navigation", "flash", "process_message",
)

#: Effects that cannot be taken back from inside the app. The extension
#: emphasises these on a page marked production (design §8).
IRREVERSIBLE_KINDS = frozenset({
    "db_write", "db_delete", "db_transaction", "file_write", "file_delete",
    "external_program", "broadcast",
})


@dataclass(frozen=True)
class EffectRule:
    module: str | None  # regex on the module path's tail; None: unqualified call
    name: str  # regex on the function name
    kind: str


_RULES: tuple[EffectRule, ...] = (
    EffectRule(r"(?:^|\.)Repo$", r"transaction|transact", "db_transaction"),
    EffectRule(r"(?:^|\.)Repo$", r"delete(?:_all)?!?", "db_delete"),
    EffectRule(r"(?:^|\.)Repo$",
               r"(?:insert|update|insert_or_update|insert_all|update_all)!?", "db_write"),
    EffectRule(r"(?:^|\.)Repo$",
               r"(?:get|get_by|one|all|exists\?|aggregate|preload|stream|reload)!?", "db_read"),
    EffectRule(r"(?:^|\.)Multi$", r"delete(?:_all)?", "db_delete"),
    EffectRule(r"(?:^|\.)Multi$", r"insert|update|insert_or_update|insert_all|update_all|run",
               "db_write"),
    EffectRule(r"^File$", r"rm(?:_rf)?!?", "file_delete"),
    EffectRule(r"^File$", r"(?:write|cp|cp_r|rename|mkdir|mkdir_p|touch|ln_s)!?", "file_write"),
    EffectRule(r"^File$", r"(?:read|stream|ls|stat|exists\?)!?", "file_read"),
    EffectRule(r"^System$", r"cmd|shell", "external_program"),
    EffectRule(r"^:os$", r"cmd", "external_program"),
    EffectRule(r"^Port$", r"open", "external_program"),
    EffectRule(r"(?:^|\.)(?:Req|HTTPoison|Finch|Tesla|Mint\.HTTP)$",
               r"get|post|put|patch|delete|request|request!|get!|post!|build", "external_http"),
    EffectRule(r"(?:^|\.)PubSub$", r"broadcast!?|broadcast_from!?|local_broadcast", "broadcast"),
    EffectRule(r"(?:^|\.)Endpoint$", r"broadcast!?|broadcast_from!?", "broadcast"),
    EffectRule(None, r"push_event", "push_to_browser"),
    EffectRule(r"(?:^|\.)LiveView$", r"push_event", "push_to_browser"),
    EffectRule(None, r"push_navigate|push_redirect|push_patch|redirect", "navigation"),
    EffectRule(r"(?:^|\.)LiveView$", r"push_navigate|push_redirect|push_patch|redirect",
               "navigation"),
    EffectRule(None, r"put_flash", "flash"),
    EffectRule(r"(?:^|\.)LiveView$", r"put_flash", "flash"),
    EffectRule(None, r"send", "process_message"),
    EffectRule(r"^Process$", r"send|send_after", "process_message"),
    EffectRule(None, r"consume_uploaded_entries|consume_uploaded_entry", "file_write"),
)

_COMPILED = tuple(
    (None if r.module is None else re.compile(r.module), re.compile(rf"^(?:{r.name})$"), r.kind)
    for r in _RULES
)


def effect_kind(module: str | None, name: str) -> str | None:
    """The effect kind of a call ``module.name``, or None."""
    for mod_rx, name_rx, kind in _COMPILED:
        if not name_rx.match(name):
            continue
        if mod_rx is None:
            if not module:
                return kind
            continue
        if module and mod_rx.search(module):
            return kind
    return None


_QUALIFIED_CALL = re.compile(r"((?:[A-Z][\w]*\.)*[A-Z][\w]*|:\w+)\.([a-z_][\w]*[?!]?)\s*\(")
_PIPED_QUALIFIED = re.compile(r"\|>\s*((?:[A-Z][\w]*\.)*[A-Z][\w]*)\.([a-z_][\w]*[?!]?)\b")


def module_from_line(line_text: str, name: str) -> str | None:
    """The module a call to ``name`` is qualified with on this line, if any."""
    for rx in (_QUALIFIED_CALL, _PIPED_QUALIFIED):
        for m in rx.finditer(line_text):
            if m.group(2) == name:
                return m.group(1)
    return None


def short_call(module: str | None, name: str) -> str:
    """``LiveBeats.Repo`` + ``one`` → ``Repo.one``; no module → ``name``."""
    if not module:
        return name
    return f"{module.rsplit('.', 1)[-1]}.{name}"
