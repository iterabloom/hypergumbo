# SPDX-License-Identifier: MPL-2.0
"""Data model for the hypergumbo tracker.

Defines the operation types (frozen dataclasses), compiled item state,
tracker configuration with config loading chain, actor resolution,
three-tier visibility (``Tier``), and field schema types.

``OP_TYPE_MAP`` covers the twelve op types that carry a payload dataclass.
It is deliberately not the full set of ops the store can emit: the edit-mode
and message-editing families (``edit-mode-on`` / ``edit-mode-off``,
``delete-msg`` / ``undelete-msg`` / ``edit-msg-text``) are written and read by
``store.py`` without a dataclass here, and ``dict_to_op`` raises
``ValueError`` on them by design rather than silently constructing a
half-typed op.

Design rationale:
- All ops are frozen dataclasses for immutability — the append-only log
  must never mutate existing ops.
- CompiledItem is mutable because ``compile_ops()`` (in ``store.py``)
  builds it incrementally by folding ops in Lamport clock order.
- Config loading is preceded by an authoritative host-protected
  ``/etc/hypergumbo-tracker/<repo-id>*/config.yaml`` layer (see
  ``protected_config``). When the host root exists and the config dir is
  inside a git repo, a missing protected config refuses to load instead of
  falling back. Otherwise loading follows the config.yaml →
  config.yaml.template → defaults chain, matching the .env.example → .env
  pattern.
- Actor resolution uses os.getuid() which is non-forgeable — the agent
  cannot become the person's UID without sudo, which it doesn't have.
- Roles (ADR-0067): a **person** is an account acting on its own behalf, an
  **agent** one acting on a person's behalf. The person role is STORED as
  ``by: human`` and always will be, so older trackers read new ops unchanged;
  everything a reader sees says "person" (``role_label``). Code asks
  ``is_person(by)``, never compares the stored string itself.

See ADR-0013 for the full design specification.
"""

from __future__ import annotations

import fnmatch
import os
import pwd
import re
from dataclasses import dataclass, field, fields
from enum import Enum
from pathlib import Path
from typing import Any

import yaml

from hypergumbo_tracker.user_state import STATE_DIR_XDG


# ---------------------------------------------------------------------------
# Tier enum
# ---------------------------------------------------------------------------

class Tier(Enum):
    """Visibility tier for tracker items.

    Items live in one of three tiers determined by their physical directory:
    - CANONICAL: committed, shared with upstream (.agent/tracker/.ops/)
    - WORKSPACE: committed, fork-local (.agent/tracker-workspace/.ops/)
    - STEALTH: gitignored, local-only (.agent/tracker-workspace/stealth/)
    """

    CANONICAL = "canonical"
    WORKSPACE = "workspace"
    STEALTH = "stealth"


# ---------------------------------------------------------------------------
# Op dataclasses — frozen, immutable
# ---------------------------------------------------------------------------
# Every op carries these common fields:
#   op: str          — the op type name
#   at: str          — ISO 8601 UTC timestamp
#   by: str          — "agent" or "human" (the person role's stored spelling)
#   actor: str       — OS username (e.g. jgstern_agent)
#   clock: int       — Lamport clock value
#   nonce: str       — 4 random hex chars


@dataclass(frozen=True)
class CreateOp:
    """Initialize an item with all fields.

    The data dict contains: kind, title, status, priority, parent, tags,
    before, duplicate_of, not_duplicate_of, pr_ref,
    description, fields.
    """

    op: str
    at: str
    by: str
    actor: str
    clock: int
    nonce: str
    data: dict[str, Any]

    def __post_init__(self) -> None:
        if self.op != "create":
            raise ValueError(f"CreateOp.op must be 'create', got {self.op!r}")


@dataclass(frozen=True)
class UpdateOp:
    """Update scalar fields (LWW) and/or set-valued fields (add/remove).

    set: dict of field→value for LWW overwrites.
    add: optional dict of field→[values] for set accumulation.
    remove: optional dict of field→[values] for set subtraction.
    """

    op: str
    at: str
    by: str
    actor: str
    clock: int
    nonce: str
    set: dict[str, Any]
    add: dict[str, list[Any]] = field(default_factory=dict)
    remove: dict[str, list[Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.op != "update":
            raise ValueError(f"UpdateOp.op must be 'update', got {self.op!r}")


@dataclass(frozen=True)
class DiscussOp:
    """Append a discussion entry."""

    op: str
    at: str
    by: str
    actor: str
    clock: int
    nonce: str
    message: str

    def __post_init__(self) -> None:
        if self.op != "discuss":
            raise ValueError(f"DiscussOp.op must be 'discuss', got {self.op!r}")


@dataclass(frozen=True)
class DiscussClearOp:
    """Clear all previous discussion entries. Reserved to a person."""

    op: str
    at: str
    by: str
    actor: str
    clock: int
    nonce: str

    def __post_init__(self) -> None:
        if self.op != "discuss_clear":
            raise ValueError(f"DiscussClearOp.op must be 'discuss_clear', got {self.op!r}")


@dataclass(frozen=True)
class DiscussSummarizeOp:
    """Replace discussion with a single summary."""

    op: str
    at: str
    by: str
    actor: str
    clock: int
    nonce: str
    message: str

    def __post_init__(self) -> None:
        if self.op != "discuss_summarize":
            raise ValueError(
                f"DiscussSummarizeOp.op must be 'discuss_summarize', got {self.op!r}"
            )


@dataclass(frozen=True)
class LockOp:
    """Add fields to the locked set. Reserved to a person."""

    op: str
    at: str
    by: str
    actor: str
    clock: int
    nonce: str
    lock: list[str]

    def __post_init__(self) -> None:
        if self.op != "lock":
            raise ValueError(f"LockOp.op must be 'lock', got {self.op!r}")


@dataclass(frozen=True)
class UnlockOp:
    """Remove fields from the locked set. Reserved to a person."""

    op: str
    at: str
    by: str
    actor: str
    clock: int
    nonce: str
    unlock: list[str]

    def __post_init__(self) -> None:
        if self.op != "unlock":
            raise ValueError(f"UnlockOp.op must be 'unlock', got {self.op!r}")


@dataclass(frozen=True)
class PromoteOp:
    """Record promotion (workspace → canonical)."""

    op: str
    at: str
    by: str
    actor: str
    clock: int
    nonce: str

    def __post_init__(self) -> None:
        if self.op != "promote":
            raise ValueError(f"PromoteOp.op must be 'promote', got {self.op!r}")


@dataclass(frozen=True)
class DemoteOp:
    """Record demotion (canonical → workspace)."""

    op: str
    at: str
    by: str
    actor: str
    clock: int
    nonce: str

    def __post_init__(self) -> None:
        if self.op != "demote":
            raise ValueError(f"DemoteOp.op must be 'demote', got {self.op!r}")


@dataclass(frozen=True)
class StealthOp:
    """Record move to stealth (workspace → stealth). Reserved to a person."""

    op: str
    at: str
    by: str
    actor: str
    clock: int
    nonce: str

    def __post_init__(self) -> None:
        if self.op != "stealth":
            raise ValueError(f"StealthOp.op must be 'stealth', got {self.op!r}")


@dataclass(frozen=True)
class UnstealthOp:
    """Record move from stealth (stealth → workspace). Reserved to a person."""

    op: str
    at: str
    by: str
    actor: str
    clock: int
    nonce: str

    def __post_init__(self) -> None:
        if self.op != "unstealth":
            raise ValueError(f"UnstealthOp.op must be 'unstealth', got {self.op!r}")


@dataclass(frozen=True)
class ReconcileOp:
    """Record automated cross-tier duplicate resolution."""

    op: str
    at: str
    by: str
    actor: str
    clock: int
    nonce: str
    from_tier: str
    reason: str

    def __post_init__(self) -> None:
        if self.op != "reconcile":
            raise ValueError(f"ReconcileOp.op must be 'reconcile', got {self.op!r}")


# Union type for all ops
Op = (
    CreateOp
    | UpdateOp
    | DiscussOp
    | DiscussClearOp
    | DiscussSummarizeOp
    | LockOp
    | UnlockOp
    | PromoteOp
    | DemoteOp
    | StealthOp
    | UnstealthOp
    | ReconcileOp
)

# Maps op type name → dataclass
OP_TYPE_MAP: dict[str, type] = {
    "create": CreateOp,
    "update": UpdateOp,
    "discuss": DiscussOp,
    "discuss_clear": DiscussClearOp,
    "discuss_summarize": DiscussSummarizeOp,
    "lock": LockOp,
    "unlock": UnlockOp,
    "promote": PromoteOp,
    "demote": DemoteOp,
    "stealth": StealthOp,
    "unstealth": UnstealthOp,
    "reconcile": ReconcileOp,
}

# Ops that only a person can perform (ADR-0067)
PERSON_AUTHORITY_OPS: frozenset[str] = frozenset({
    "lock",
    "unlock",
    "discuss_clear",
    "stealth",
    "unstealth",
})
#: The former name of ``PERSON_AUTHORITY_OPS``.
HUMAN_AUTHORITY_OPS = PERSON_AUTHORITY_OPS


def dict_to_op(d: dict[str, Any]) -> Op:
    """Convert a parsed YAML dict to a typed Op dataclass.

    Looks up the op type from the 'op' field and constructs the appropriate
    frozen dataclass. Raises ValueError for unknown op types or missing fields.
    """
    op_type = d.get("op")
    if op_type not in OP_TYPE_MAP:
        raise ValueError(f"Unknown op type: {op_type!r}")

    cls = OP_TYPE_MAP[op_type]

    # Extract only fields the dataclass expects. dataclasses.fields is the
    # public API (OP_TYPE_MAP values are all dataclasses with no ClassVar/
    # InitVar, so this is exactly __dataclass_fields__.values() minus the
    # attr-defined false positive on the dict[str, type] element type).
    field_names = {f.name for f in fields(cls)}
    kwargs = {k: v for k, v in d.items() if k in field_names}
    return cls(**kwargs)


# ---------------------------------------------------------------------------
# CompiledItem — mutable, built by store.compile_ops()
# ---------------------------------------------------------------------------


@dataclass
class DiscussionEntry:
    """A single discussion entry in a compiled item.

    The fields `nonce`, `is_tombstoned` and `edit_history` drive the
    edit-mode rendering (history: WI-zonur): `nonce` is the source-of-truth identity used by
    `delete-msg`/`undelete-msg`/`edit-msg-text` ops; `is_tombstoned` is True
    when a surviving delete-msg targets this entry's nonce (overridden by a
    later undelete-msg); `edit_history` holds prior message texts oldest-first
    (the live `message` is the latest text and is NOT duplicated in
    `edit_history`).
    """

    by: str
    actor: str
    at: str
    message: str
    is_summary: bool = False
    nonce: str = ""
    is_tombstoned: bool = False
    edit_history: list[str] = field(default_factory=list)
    principal: str = ""  # the op's ``for`` (ADR-0067); "" = not recorded


@dataclass
class CompiledItem:
    """The current state of a tracker item, derived by ``compile_ops`` from ops.

    Mutable because ``store.compile_ops()`` builds it incrementally by folding
    ops in Lamport clock order. Fields correspond to the ADR-0013 compiled
    item spec.

    ``rejected_ops`` is derived, never stored in an op: the ops of this item
    whose signature failed when it was compiled with a gate (ADR-0066
    decision 8), each ``{op, at, actor, nonce, reason}``. Under ``warn`` they
    were applied all the same; under ``enforce`` they were not.
    """

    id: str
    kind: str
    title: str
    status: str
    priority: int = 2
    parent: str | None = None
    tags: list[str] = field(default_factory=list)
    isbefore: list[str] = field(default_factory=list)
    duplicate_of: list[str] = field(default_factory=list)
    not_duplicate_of: list[str] = field(default_factory=list)
    pr_ref: str | None = None
    description: str = ""
    fields: dict[str, Any] = field(default_factory=dict)
    locked_fields: set[str] = field(default_factory=set)
    discussion: list[DiscussionEntry] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    cross_tier_conflict: bool = False
    frozen: bool = False
    simhash: int | None = None
    tier: Tier | None = None
    rejected_ops: list[dict[str, Any]] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Field schema types
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FieldSchema:
    """Schema definition for a field within a kind's fields_schema.

    Supported types: text, integer (with optional min/max), list, boolean.
    """

    type: str
    required: bool = False
    description: str = ""
    min: int | None = None
    max: int | None = None

    def __post_init__(self) -> None:
        valid_types = {"text", "integer", "list", "boolean"}
        if self.type not in valid_types:
            raise ValueError(
                f"FieldSchema type must be one of {valid_types}, got {self.type!r}"
            )
        if self.type != "integer" and (self.min is not None or self.max is not None):
            raise ValueError("min/max only valid for integer type fields")


@dataclass(frozen=True)
class KindConfig:
    """Configuration for a tracker item kind.

    prefix: Short uppercase prefix for IDs (e.g. INV, META, WI).
    description: Human-readable description of the kind.
    fields_schema: Optional dict of field_name → FieldSchema. If None or empty,
      the kind's fields dict accepts arbitrary keys with no validation.
    allowed_statuses: Optional list of statuses valid for this kind. If None,
      all global statuses are valid. Used to restrict invariant-kind items to
      perpetual-truth statuses (satisfied, violated, needs_human_review, deleted).
    deprecated_statuses: Optional list of statuses that are accepted when reading
      historical ops but rejected on new create/update operations. This allows
      renaming statuses without rewriting the append-only ops log.
    """

    prefix: str
    description: str = ""
    fields_schema: dict[str, FieldSchema] | None = None
    allowed_statuses: list[str] | None = None
    deprecated_statuses: list[str] | None = None


# ---------------------------------------------------------------------------
# Tracker configuration
# ---------------------------------------------------------------------------


class ConfigValidationError(Exception):
    """Raised when tracker config fails validation."""


#: The OpenRouter model the stop hook's precedence gate asks when the config
#: names none (``stop_hook.precedence_gate.model``).
DEFAULT_PRECEDENCE_GATE_MODEL = "mistralai/mistral-small-3.2-24b-instruct"

#: ``sync.github_token_env`` when the key is absent: hypergumbo's variable
#: alone, so a config written before the key existed sends no other token.
ABSENT_GITHUB_TOKEN_ENV: tuple[str, ...] = ("HG_GITHUB_TOKEN",)


#: ``signing.mode`` values (ADR-0066 decision 9).
SIGNING_MODES = ("off", "warn", "enforce")


@dataclass
class TrackerConfig:
    """Tracker configuration loaded from config.yaml or template.

    Holds kinds, statuses, stop hook settings, actor resolution patterns,
    well-known tags, and Lamport clock branch configuration.

    Keys added after a deployment's config was written keep that deployment's
    behaviour when the key is ABSENT: the field default below is the old
    behaviour, and the built-in defaults (``_DEFAULT_CONFIG_RAW``, from which a
    fresh repository's config template is generated) carry the new value
    explicitly. A config owned by someone else (``/etc`` under host
    protection) therefore never moves until its owner adds the key.

    - ``check_engineering_rules`` (``setup.check_engineering_rules``): whether
      ``htrac setup`` asks the repository's AGENTS.md for the engineering
      rules (structural fix, TDD, 100% coverage) as well as the tracker-usage
      concepts. Absent: true (asked). Built-in default: false.
    - ``create_wrapper_scripts`` (``setup.create_wrapper_scripts``): whether
      ``htrac setup`` installs the ``scripts/tracker`` and
      ``scripts/tracker-textconv`` shims. The package's console scripts
      (``htrac``, ``hypergumbo-tracker textconv``) need none. Absent: true
      (installed). Built-in default: false.
    - ``install_recovery_hooks`` (``setup.install_recovery_hooks``): whether
      ``htrac setup`` writes the ``reference-transaction`` and
      ``post-checkout`` hooks that restore pending ops from the journal
      (``git_hooks``) into the repository's git directory. Absent: false.
      Built-in default: false. Off both ways because it writes into a
      directory git runs programs from, which the user must ask for (owner
      ruling D4).
    - ``signing_mode`` (``signing.mode``): ``off``, ``warn`` or ``enforce``
      (ADR-0066 decision 9). ``off``: nothing is signed or verified. ``warn``:
      new ops are signed, every op is verified, failures are reported and
      applied. ``enforce``: failures are not applied. Absent: ``off``.
    - ``signing_accepted`` (``signing.accepted``): the signature schemes that
      count (ADR-0066 decision 13); a signature of another scheme is ignored.
      Absent: ``[sshsig]``.
    - ``default_status``: the status ``add`` gives an item when none is
      named. Must be a configured status, not one reserved to a person. A kind whose
      ``allowed_statuses`` exclude it (invariants) keeps the rule below.
      Absent: the first blocking status the kind allows (else the kind's first
      allowed status). Built-in default: ``todo_soft`` ("resolve normally";
      it still blocks stopping, as ``todo_hard`` does).
    - ``precedence_gate_enabled`` / ``precedence_gate_model``
      (``stop_hook.precedence_gate.enabled`` / ``.model``): whether
      ``htrac guidance`` asks an OpenRouter model if a ``[[tag]]``-prefaced
      message from a person takes precedence, and which model. The call sends item
      titles and the tag to openrouter.ai, so it is OFF unless the config turns
      it on, absent key included (owner ruling D1, the one exception to the
      absent-key rule above), and it also needs ``OPENROUTER_API_KEY``. A key
      set for other tools does not by itself send tracker text anywhere.
      Only the clone's own ``config.yaml`` or the host-protected config can
      turn it on: when the config in force is the committed
      ``config.yaml.template``, ``load_config`` keeps the gate off and says so
      in ``notices`` (owner ruling B). Sending data off the machine is the
      choice of whoever owns the machine, not of whoever last edited a shared
      file, and any account with repository write, or any merged pull
      request, can edit the template. The model may still come from it.
    - ``notices``: one line each for a setting the loader read and did not
      apply. ``htrac setup`` and ``htrac guidance`` print them. Not a config
      key.
    - ``renamed_keys``: the keys the config spells by a former name, which
      are read and applied (``stop_hook.human_only_statuses``, now
      ``person_only_statuses``, ADR-0067). ``htrac setup`` reports them;
      ``htrac setup configure`` rewrites them. Not a config key.
    - ``acts_for`` (``actor_resolution.acts_for``): agent account -> the
      person it acts for (ADR-0067 decision 3), many to one: a person may have
      several agent accounts, an agent account acts for exactly one person, so
      each value is one account name, never a list. Agent ops record it as
      ``for``. Read only from the host-protected config, because an account
      must not choose whom it speaks for: from any other file it is dropped
      with a notice. Each key must match ``agent_usernames`` and no value may.
    - ``state_dir`` / ``guidance_dir`` (``paths.state_dir`` /
      ``paths.guidance_dir``): where this user's files outside the repository
      live (the ops journal, guidance output, reflection state,
      ``work_items.md``; see ``user_state``). ``state_dir`` is ``xdg``
      (``$XDG_STATE_HOME/hypergumbo-tracker``) or an absolute directory (``~``
      expanded); ``guidance_dir`` likewise names the guidance directory
      outright. Absent ``state_dir``: the shared paths under
      ``~/hypergumbo_lab_notebook/``. Built-in default: ``xdg``. Absent
      ``guidance_dir``: derived from ``state_dir``; it has no built-in value.
    - ``sync_remote`` / ``sync_branch`` (``sync.remote`` / ``sync.branch``):
      the git remote ``htrac sync`` pushes to and reads the forge from, and the
      branch its pull requests target. Pending ops are counted against
      ``<remote>/<branch>``. Absent: ``origin`` and ``dev``. Built-in defaults:
      ``origin`` and ``main``. ``sync.branch`` is a branch of the remote; the
      ``lamport_branches`` are LOCAL branches whose copies of an item's ops
      the Lamport clock reads, the first also being the one unmerged branches
      are measured against. Synced ops reach the local ``sync.branch`` when it
      is fast-forwarded, so it belongs in that list; nothing checks that it is
      there. The built-in defaults list ``dev`` and ``main``.
    - ``sync_github_token_env`` (``sync.github_token_env``): the environment
      variables (each read from ``.env``, then the environment; first set
      wins) ``htrac sync`` and ``htrac setup`` read a GitHub remote's token
      from. Names of letters, digits and ``_``, not starting with a digit.
      Absent: ``HG_GITHUB_TOKEN`` alone. Built-in default: ``HG_GITHUB_TOKEN``,
      ``GITHUB_TOKEN``, ``GH_TOKEN``. A Forgejo remote's token is
      ``FORGEJO_TOKEN`` whatever the list says.
    """

    kinds: dict[str, KindConfig]
    statuses: list[str]
    blocking_statuses: list[str]
    resolved_statuses: list[str]
    person_only_statuses: list[str] = field(default_factory=list)
    well_known_tags: list[str] = field(default_factory=list)
    agent_usernames: list[str] = field(default_factory=lambda: ["*_agent"])
    acts_for: dict[str, str] = field(default_factory=dict)
    scope: str = "all"
    lamport_branches: list[str] = field(default_factory=lambda: ["dev", "main"])
    check_engineering_rules: bool = True
    create_wrapper_scripts: bool = True
    install_recovery_hooks: bool = False
    signing_mode: str = "off"
    signing_accepted: list[str] = field(default_factory=lambda: ["sshsig"])
    default_status: str | None = None
    precedence_gate_enabled: bool = False
    precedence_gate_model: str = DEFAULT_PRECEDENCE_GATE_MODEL
    state_dir: str | None = None
    guidance_dir: str | None = None
    sync_remote: str = "origin"
    sync_branch: str = "dev"
    sync_github_token_env: tuple[str, ...] = ABSENT_GITHUB_TOKEN_ENV
    notices: tuple[str, ...] = ()
    renamed_keys: tuple[str, ...] = ()

    @property
    def human_only_statuses(self) -> list[str]:
        """The former name of ``person_only_statuses`` (ADR-0067), kept for
        code written against it."""
        return self.person_only_statuses


def _optional_bool(
    section: dict[str, Any], key: str, absent: bool, where: str
) -> bool:
    """``section[key]`` validated as a boolean, or ``absent`` when it is missing."""
    value = section.get(key, absent)
    if not isinstance(value, bool):
        raise ConfigValidationError(
            f"'{where}.{key}' must be true or false, got {value!r}"
        )
    return value


def _optional_section(
    container: dict[str, Any], key: str, where: str
) -> dict[str, Any]:
    """The mapping under ``container[key]`` (``where`` names it in errors).

    An absent or empty (null) key is ``{}``.
    """
    section = container.get(key)
    if section is None:
        return {}
    if not isinstance(section, dict):
        raise ConfigValidationError(
            f"'{where}' must be a mapping, got {type(section).__name__}"
        )
    return section


def _optional_directory(
    section: dict[str, Any], key: str, where: str, *, allow: tuple[str, ...] = ()
) -> str | None:
    """``section[key]`` validated as a directory, or None when it is missing.

    The value must be absolute once ``~`` is expanded (a relative one would
    follow the working directory), or one of the words in ``allow``. A
    ``~user`` naming no account cannot be expanded: that is refused here, at
    load, rather than raised by the first command to use the path.
    """
    value = section.get(key)
    if value is None:
        return None
    words = "".join(f"{w!r} or " for w in allow)
    if not isinstance(value, str) or not (
        value in allow or _expanded(value, f"'{where}.{key}'").is_absolute()
    ):
        raise ConfigValidationError(
            f"'{where}.{key}' must be {words}an absolute directory "
            f"('~' allowed), got {value!r}"
        )
    return value


def _expanded(value: str, name: str) -> Path:
    """``value`` with ``~`` expanded; a home that cannot be found is a
    ConfigValidationError naming ``name``."""
    try:
        return Path(value).expanduser()
    except RuntimeError as exc:
        raise ConfigValidationError(
            f"{name}: cannot expand {value!r} ({exc})"
        ) from None


_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _optional_env_names(
    section: dict[str, Any], key: str, absent: tuple[str, ...], where: str,
) -> tuple[str, ...]:
    """``section[key]`` validated as a non-empty list of environment variable
    names, or ``absent`` when it is missing."""
    value = section.get(key)
    if value is None:
        return absent
    if (
        not isinstance(value, list) or not value
        or not all(isinstance(v, str) and _ENV_NAME.fullmatch(v) for v in value)
    ):
        raise ConfigValidationError(
            f"'{where}.{key}' must be a non-empty list of environment variable "
            f"names (letters, digits and '_', not starting with a digit), "
            f"got {value!r}"
        )
    return tuple(value)


#: Characters ``git check-ref-format`` refuses anywhere in a ref name.
_REF_FORBIDDEN = frozenset(" ~^:?*[\\")


def ref_name_problem(name: str, *, branch: bool) -> str | None:
    """Why git would refuse ``name`` as a branch (``branch``) or remote name.

    The ``git check-ref-format`` rules, applied to ``name`` as one or more
    ``/``-separated components (a branch, ``--branch`` mode) or as the
    ``<name>`` of ``refs/remotes/<name>/...`` (a remote), plus: no leading
    ``-``. The config's ``sync.remote`` and ``sync.branch`` become git
    arguments (``git fetch <remote> <branch>``, ``git push <remote> ...``),
    so a value git would read as an option (``--upload-pack=<program>``
    runs ``<program>``) must never get that far. None when the name is valid.
    """
    if not name:
        return "it is empty"
    if name.startswith("-"):
        return "it starts with '-' (git would read it as an option)"
    if name == "@" or "@{" in name:
        return "it is '@' or contains '@{'"
    if branch and name == "HEAD":
        return "HEAD is not a branch name"
    if any(ord(c) < 0x20 or ord(c) == 0x7F or c in _REF_FORBIDDEN for c in name):
        return "it contains a space, a control character or one of ~^:?*[\\"
    if ".." in name or "//" in name or name.startswith("/") or name.endswith(("/", ".")):
        return "it contains '..' or '//', or starts with '/' or ends with '/' or '.'"
    for component in name.split("/"):
        if component.startswith(".") or component.endswith(".lock"):
            return "a '/'-separated part starts with '.' or ends with '.lock'"
    return None


def _optional_name(
    section: dict[str, Any], key: str, absent: str, where: str, *, branch: bool,
) -> str:
    """``section[key]`` validated as a git branch (``branch``) or remote name,
    or ``absent``. See :func:`ref_name_problem` for the rules."""
    value: object = section.get(key, absent)
    if isinstance(value, str):
        problem = ref_name_problem(value, branch=branch)
        if problem is None:
            return value
    else:
        problem = "it is not a string"
    kind = "branch" if branch else "remote"
    raise ConfigValidationError(
        f"'{where}.{key}' must be a valid git {kind} name, got {value!r}: "
        f"{problem}"
    )


def _parse_fields_schema(raw: dict[str, Any] | None) -> dict[str, FieldSchema] | None:
    """Parse a raw fields_schema dict from config YAML into FieldSchema objects."""
    if not raw:
        return None
    result: dict[str, FieldSchema] = {}
    for name, spec in raw.items():
        if not isinstance(spec, dict):
            raise ConfigValidationError(
                f"Field schema for '{name}' must be a dict, got {type(spec).__name__}"
            )
        result[name] = FieldSchema(
            type=spec.get("type", "text"),
            required=spec.get("required", False),
            description=spec.get("description", ""),
            min=spec.get("min"),
            max=spec.get("max"),
        )
    return result


def _parse_acts_for(raw: object, agent_patterns: list[str]) -> dict[str, str]:
    """``actor_resolution.acts_for``: agent account -> person, many to one.

    Refused: a value that is not one account name (a list would make one
    agent act for several persons, which ADR-0067 rules out), a key that
    matches no agent pattern (it would describe a person as acting for
    someone), and a value that matches one (an agent acting for an agent).
    """
    if not isinstance(raw, dict):
        raise ConfigValidationError(
            "'actor_resolution.acts_for' must be a mapping of agent account "
            "to person"
        )
    acts_for: dict[str, str] = {}
    for agent, person in raw.items():
        if not isinstance(agent, str) or not isinstance(person, str) or not person:
            raise ConfigValidationError(
                f"'actor_resolution.acts_for': {agent!r} must map to one "
                f"person's account name, got {person!r}"
            )
        if not any(fnmatch.fnmatch(agent, p) for p in agent_patterns):
            raise ConfigValidationError(
                f"'actor_resolution.acts_for': {agent!r} is not an agent "
                f"account (it matches no actor_resolution.agent_usernames pattern)"
            )
        if any(fnmatch.fnmatch(person, p) for p in agent_patterns):
            raise ConfigValidationError(
                f"'actor_resolution.acts_for': {agent!r} maps to {person!r}, "
                f"which is an agent account; an agent acts for a person"
            )
        acts_for[agent] = person
    return acts_for


def _parse_config_dict(raw: dict[str, Any]) -> TrackerConfig:
    """Parse a raw config dict into a TrackerConfig, validating constraints.

    Validation enforces:
    - All referenced statuses exist in the statuses list
    - blocking_statuses and resolved_statuses don't overlap
    - blocking_statuses is non-empty
    - agent_usernames is a non-empty list
    - lamport_branches is a non-empty list
    """
    # Parse kinds
    kinds_raw = raw.get("kinds", {})
    kinds: dict[str, KindConfig] = {}
    for kind_name, kind_spec in kinds_raw.items():
        if not isinstance(kind_spec, dict):
            raise ConfigValidationError(
                f"Kind '{kind_name}' must be a dict, got {type(kind_spec).__name__}"
            )
        raw_allowed = kind_spec.get("allowed_statuses")
        if raw_allowed is not None and not isinstance(raw_allowed, list):
            raise ConfigValidationError(
                f"Kind '{kind_name}': allowed_statuses must be a list"
            )
        raw_deprecated = kind_spec.get("deprecated_statuses")
        if raw_deprecated is not None and not isinstance(raw_deprecated, list):
            raise ConfigValidationError(
                f"Kind '{kind_name}': deprecated_statuses must be a list"
            )
        kinds[kind_name] = KindConfig(
            prefix=kind_spec.get("prefix", kind_name.upper()[:3]),
            description=kind_spec.get("description", ""),
            fields_schema=_parse_fields_schema(kind_spec.get("fields_schema")),
            allowed_statuses=raw_allowed,
            deprecated_statuses=raw_deprecated,
        )

    # Parse statuses
    statuses = raw.get("statuses", [])
    if not isinstance(statuses, list) or not statuses:
        raise ConfigValidationError("'statuses' must be a non-empty list")

    # Parse stop hook
    stop_hook = raw.get("stop_hook", {})
    blocking = stop_hook.get("blocking_statuses", [])
    resolved = stop_hook.get("resolved_statuses", [])

    if not isinstance(blocking, list) or not blocking:
        raise ConfigValidationError("'stop_hook.blocking_statuses' must be a non-empty list")

    if not isinstance(resolved, list):
        raise ConfigValidationError("'stop_hook.resolved_statuses' must be a list")

    # Validate all referenced statuses exist
    status_set = set(statuses)
    for s in blocking:
        if s not in status_set:
            raise ConfigValidationError(
                f"blocking_statuses references unknown status '{s}'"
            )
    for s in resolved:
        if s not in status_set:
            raise ConfigValidationError(
                f"resolved_statuses references unknown status '{s}'"
            )

    # Validate no overlap
    overlap = set(blocking) & set(resolved)
    if overlap:
        raise ConfigValidationError(
            f"blocking_statuses and resolved_statuses overlap: {overlap}"
        )

    # Parse person_only_statuses (ADR-0067). The former key,
    # human_only_statuses, is read when the new one is absent, so a config
    # written for an older tracker keeps its reserved statuses; a config that
    # sets both to different lists is refused rather than guessed between.
    if "person_only_statuses" in stop_hook:
        person_only = stop_hook["person_only_statuses"]
        if (
            "human_only_statuses" in stop_hook
            and stop_hook["human_only_statuses"] != person_only
        ):
            raise ConfigValidationError(
                "'stop_hook.person_only_statuses' and its former name "
                "'stop_hook.human_only_statuses' are both set, to different "
                "lists; keep person_only_statuses"
            )
    else:
        person_only = stop_hook.get("human_only_statuses", [])
    renamed_keys: tuple[str, ...] = ()
    if "human_only_statuses" in stop_hook:
        renamed_keys = (
            "stop_hook.human_only_statuses is now stop_hook.person_only_statuses",
        )
    if not isinstance(person_only, list):
        raise ConfigValidationError(
            "'stop_hook.person_only_statuses' must be a list"
        )
    for s in person_only:
        if s not in status_set:
            raise ConfigValidationError(
                f"person_only_statuses references unknown status '{s}'"
            )
    person_only_blocking_overlap = set(person_only) & set(blocking)
    if person_only_blocking_overlap:
        raise ConfigValidationError(
            f"person_only_statuses and blocking_statuses overlap: "
            f"{person_only_blocking_overlap}"
        )

    # Validate per-kind allowed_statuses and deprecated_statuses
    for kind_name, kind_config in kinds.items():
        if kind_config.allowed_statuses is not None:
            for s in kind_config.allowed_statuses:
                if s not in status_set:
                    raise ConfigValidationError(
                        f"Kind '{kind_name}': allowed_statuses references "
                        f"unknown status '{s}'"
                    )
        if kind_config.deprecated_statuses is not None:
            for s in kind_config.deprecated_statuses:
                if s not in status_set:
                    raise ConfigValidationError(
                        f"Kind '{kind_name}': deprecated_statuses references "
                        f"unknown status '{s}'"
                    )
            # Deprecated must not overlap with allowed
            if kind_config.allowed_statuses is not None:
                overlap = set(kind_config.deprecated_statuses) & set(kind_config.allowed_statuses)
                if overlap:
                    raise ConfigValidationError(
                        f"Kind '{kind_name}': deprecated_statuses and "
                        f"allowed_statuses overlap: {overlap}"
                    )

    # Parse the precedence gate (off unless turned on, absent included)
    gate_section = _optional_section(
        stop_hook, "precedence_gate", "stop_hook.precedence_gate",
    )
    precedence_gate_enabled = _optional_bool(
        gate_section, "enabled", False, "stop_hook.precedence_gate",
    )
    precedence_gate_model = gate_section.get("model", DEFAULT_PRECEDENCE_GATE_MODEL)
    if not isinstance(precedence_gate_model, str) or not precedence_gate_model.strip():
        raise ConfigValidationError(
            "'stop_hook.precedence_gate.model' must be a non-empty string, "
            f"got {precedence_gate_model!r}"
        )

    # Parse the default status of a new item (None: the blocking-status rule)
    default_status = raw.get("default_status")
    if default_status is not None:
        if not isinstance(default_status, str):
            raise ConfigValidationError(
                "'default_status' must be a status name, got "
                f"{type(default_status).__name__} {default_status!r}"
            )
        if default_status not in status_set:
            raise ConfigValidationError(
                f"'default_status' references unknown status {default_status!r}"
            )
        if default_status in person_only:
            raise ConfigValidationError(
                f"'default_status' is reserved to a person: {default_status!r}"
            )

    # Parse actor resolution
    actor_res = raw.get("actor_resolution", {})
    agent_usernames = actor_res.get("agent_usernames", ["*_agent"])
    if not isinstance(agent_usernames, list) or not agent_usernames:
        raise ConfigValidationError(
            "'actor_resolution.agent_usernames' must be a non-empty list"
        )
    acts_for = _parse_acts_for(actor_res.get("acts_for", {}), agent_usernames)

    # Parse scope
    scope = stop_hook.get("scope", "all")
    if scope not in ("all", "workspace"):
        raise ConfigValidationError(
            f"'stop_hook.scope' must be 'all' or 'workspace', got {scope!r}"
        )

    # Parse lamport branches
    lamport_branches = raw.get("lamport_branches", ["dev", "main"])
    if not isinstance(lamport_branches, list) or not lamport_branches:
        raise ConfigValidationError(
            "'lamport_branches' must be a non-empty list"
        )

    # Parse well-known tags
    well_known_tags = raw.get("well_known_tags", [])

    # Parse the keys ``htrac setup`` reads
    setup_section = _optional_section(raw, "setup", "setup")
    check_engineering_rules = _optional_bool(
        setup_section, "check_engineering_rules", True, "setup",
    )
    create_wrapper_scripts = _optional_bool(
        setup_section, "create_wrapper_scripts", True, "setup",
    )
    install_recovery_hooks = _optional_bool(
        setup_section, "install_recovery_hooks", False, "setup",
    )

    # Parse the signing policy (ADR-0066 decisions 9 and 13)
    signing_section = _optional_section(raw, "signing", "signing")
    signing_mode = signing_section.get("mode", "off")
    if signing_mode not in SIGNING_MODES:
        raise ConfigValidationError(
            f"'signing.mode' must be one of {', '.join(SIGNING_MODES)}, "
            f"got {signing_mode!r}"
        )
    signing_accepted = signing_section.get("accepted", ["sshsig"])
    if (
        not isinstance(signing_accepted, list)
        or not all(isinstance(x, str) and x for x in signing_accepted)
    ):
        raise ConfigValidationError(
            "'signing.accepted' must be a list of scheme names"
        )

    # Parse where this user's files outside the repository live
    paths_section = _optional_section(raw, "paths", "paths")
    state_dir = _optional_directory(
        paths_section, "state_dir", "paths", allow=(STATE_DIR_XDG,),
    )
    guidance_dir = _optional_directory(paths_section, "guidance_dir", "paths")

    # Parse the remote and branch ``htrac sync`` targets
    sync_section = _optional_section(raw, "sync", "sync")
    sync_remote = _optional_name(
        sync_section, "remote", "origin", "sync", branch=False,
    )
    sync_branch = _optional_name(
        sync_section, "branch", "dev", "sync", branch=True,
    )
    sync_github_token_env = _optional_env_names(
        sync_section, "github_token_env", ABSENT_GITHUB_TOKEN_ENV, "sync",
    )

    return TrackerConfig(
        kinds=kinds,
        statuses=statuses,
        blocking_statuses=blocking,
        resolved_statuses=resolved,
        person_only_statuses=person_only,
        renamed_keys=renamed_keys,
        well_known_tags=well_known_tags,
        agent_usernames=agent_usernames,
        acts_for=acts_for,
        scope=scope,
        lamport_branches=lamport_branches,
        check_engineering_rules=check_engineering_rules,
        create_wrapper_scripts=create_wrapper_scripts,
        install_recovery_hooks=install_recovery_hooks,
        signing_mode=signing_mode,
        signing_accepted=signing_accepted,
        default_status=default_status,
        precedence_gate_enabled=precedence_gate_enabled,
        precedence_gate_model=precedence_gate_model,
        state_dir=state_dir,
        guidance_dir=guidance_dir,
        sync_remote=sync_remote,
        sync_branch=sync_branch,
        sync_github_token_env=sync_github_token_env,
    )


# Built-in default config — used when no config.yaml or template exists
_DEFAULT_CONFIG_RAW: dict[str, Any] = {
    "kinds": {
        "invariant": {
            "prefix": "INV",
            "description": "Discovered invariant with root cause analysis",
            "fields_schema": {
                "statement": {"type": "text", "required": True},
                "root_cause": {"type": "text", "required": True},
            },
        },
        "work_item": {
            "prefix": "WI",
            "description": "Backlog item",
        },
    },
    "statuses": [
        "todo_hard",
        "todo_soft",
        "in_progress",
        "needs_human_review",
        "done",
        "wont_do",
        "deleted",
    ],
    "default_status": "todo_soft",
    "stop_hook": {
        "blocking_statuses": ["todo_hard", "todo_soft"],
        "resolved_statuses": ["done", "wont_do", "deleted"],
        "person_only_statuses": ["deleted"],
        "precedence_gate": {
            "enabled": False,
            "model": DEFAULT_PRECEDENCE_GATE_MODEL,
        },
    },
    "well_known_tags": [],
    "actor_resolution": {"agent_usernames": ["*_agent"]},
    "lamport_branches": ["dev", "main"],
    "setup": {
        "check_engineering_rules": False,
        "create_wrapper_scripts": False,
        "install_recovery_hooks": False,
    },
    "paths": {"state_dir": STATE_DIR_XDG},
    "signing": {"mode": "off", "accepted": ["sshsig"]},
    "sync": {
        "remote": "origin",
        "branch": "main",
        "github_token_env": ["HG_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"],
    },
}


def default_status_for(config: TrackerConfig, kind: str) -> str:
    """The status a new item of ``kind`` gets when none is named.

    ``default_status`` when the kind allows it; otherwise (key absent, or the
    kind's ``allowed_statuses`` exclude it) the first blocking status the kind
    allows, else the kind's first allowed status. ``Store.add`` and the TUI's
    New Item dialog both use this, so the dialog preselects what ``add``
    would choose.
    """
    kind_config = config.kinds[kind]
    allowed = kind_config.allowed_statuses
    configured = config.default_status
    if configured is not None and (allowed is None or configured in allowed):
        return configured
    if allowed is not None:
        return next(
            (s for s in config.blocking_statuses if s in allowed), allowed[0],
        )
    return config.blocking_statuses[0] if config.blocking_statuses else "todo_hard"


def _repo_root_for_config_dir(config_dir: Path) -> Path | None:
    """Git toplevel containing ``config_dir``, or None outside a repo.

    **The ``resolve()`` is load-bearing security, not tidiness.**
    ``_find_git_dir`` walks ``current.parent`` until it stops changing, which
    for a RELATIVE path is ``Path('.')`` — so it never sees the ``.git`` one
    level up and returns None. ``load_config`` treats None as "outside a repo"
    and falls through to the in-repo config, which is the file the agent can
    write. Since the agent controls its own argv, without the ``resolve()``
    ``--tracker-root ./.agent`` alone would bypass the whole protected-config
    layer. Resolving first collapses that case into the absolute one, leaving None to mean only
    what it is documented to mean: genuinely outside any git repository.

    Lazy import: ``store`` imports this module, so a top-level import here
    would close a cycle.
    """
    from hypergumbo_tracker.store import _find_git_dir

    git_dir = _find_git_dir(config_dir.resolve())
    return git_dir.parent if git_dir is not None else None


def config_source(
    config_dir: Path, *, protected_root: Path | None = None
) -> Path | None:
    """The file ``load_config`` reads for ``config_dir``, or None for the
    built-in defaults.

    Loading chain:
    0. ``/etc/hypergumbo-tracker/<repo-id>*/config.yaml`` — HOST-PROTECTED. When
       the host root exists at all, this layer is authoritative and the in-repo
       config is ignored entirely; a repo with no config under it raises
       ``ProtectedConfigError`` rather than falling back. See
       ``protected_config`` for why absence is fatal (silent fallback is the
       downgrade attack) and why the in-repo file cannot be protected by
       permissions.
    1. config.yaml (gitignored, owned by a person) — if it exists, use it
    2. config.yaml.template (tracked, shared governance) — fallback
    3. Built-in defaults — if neither exists (returns None)

    This is a fallback chain (not a merge): whichever file is found first
    is used in its entirety. It is one function so that every reader of the
    config, including the commands that run before a valid config exists
    (``agent_patterns_for``), takes the same file.

    ``protected_root`` exists so tests can point the host layer at a tmp_path.
    It is NEVER read from the environment — the agent controls its own
    environment, so an env-redirectable root would reopen the hole.
    """
    from hypergumbo_tracker.protected_config import (
        PROTECTED_ROOT,
        find_protected_config,
        missing_config_error,
        protection_enabled,
    )

    root = PROTECTED_ROOT if protected_root is None else protected_root
    if protection_enabled(root):
        repo_root = _repo_root_for_config_dir(config_dir)
        if repo_root is not None:
            protected = find_protected_config(repo_root, root)
            if protected is None:
                raise missing_config_error(repo_root, root)
            return protected

    for name in ("config.yaml", TEMPLATE_NAME):
        candidate = config_dir / name
        if candidate.is_file():
            return candidate
    return None


def load_config(
    config_dir: Path, *, protected_root: Path | None = None
) -> TrackerConfig:
    """Load tracker config from the file ``config_source`` names.

    Raises ``ProtectedConfigError`` where ``config_source`` does: the host
    has opted into protection and this repository has no protected config.
    """
    source = config_source(config_dir, protected_root=protected_root)
    raw: dict[str, Any]
    if source is None:
        raw = dict(_DEFAULT_CONFIG_RAW)
    else:
        with open(source) as f:
            raw = yaml.safe_load(f) or {}
    config = _parse_config_dict(raw)
    if config.acts_for and not _is_protected_source(source, protected_root):
        config.acts_for = {}
        config.notices = (*config.notices, ACTS_FOR_NOTICE)
    if (
        source is not None
        and source.name == TEMPLATE_NAME
        and config.precedence_gate_enabled
    ):
        config.precedence_gate_enabled = False
        config.notices = (*config.notices, TEMPLATE_GATE_NOTICE)
    return config


TEMPLATE_NAME = "config.yaml.template"

#: Said when a config other than the host-protected one sets ``acts_for``.
ACTS_FOR_NOTICE = (
    "actor_resolution.acts_for is read only from the host-protected config "
    "(an account must not choose whom it speaks for); agent ops record no "
    "'for' until root sets it there"
)


def _is_protected_source(source: Path | None, protected_root: Path | None) -> bool:
    """Whether ``config_source`` chose the host-protected config."""
    from hypergumbo_tracker.protected_config import PROTECTED_ROOT

    root = PROTECTED_ROOT if protected_root is None else protected_root
    return source is not None and source.is_relative_to(root)

#: Printed by ``htrac setup`` and ``htrac guidance`` when the committed
#: template turns the precedence gate on and nothing else does.
TEMPLATE_GATE_NOTICE = (
    "the committed config.yaml.template turns on the precedence gate "
    "(stop_hook.precedence_gate.enabled), which sends item titles to "
    "openrouter.ai; this clone ignores that: set it in "
    ".agent/tracker/config.yaml to use it"
)


DEFAULT_AGENT_PATTERNS: tuple[str, ...] = ("*_agent",)


def agent_patterns_for(
    config_dir: Path, *, protected_root: Path | None = None
) -> list[str]:
    """``actor_resolution.agent_usernames`` from the file ``config_source``
    names, read without validating the rest of it.

    For the commands that decide who may act before a valid config can be
    loaded: ``init`` (nothing exists yet), ``setup`` and ``configure`` (the
    config may be the thing being repaired), and setup's ownership guard. Any
    other source lets the agent choose its own role: reading the in-repo file
    on a protected host would let the agent pass the check by writing a
    config whose patterns match nobody (history: WI-furub).

    The built-in default is returned when there is no file, when the host is
    protected and this repository has no protected config (or two), and when
    the file is unreadable or does not hold a non-empty list: never the in-repo
    file in place of a missing protected one.
    """
    from hypergumbo_tracker.protected_config import ProtectedConfigError

    default = list(DEFAULT_AGENT_PATTERNS)
    try:
        source = config_source(config_dir, protected_root=protected_root)
    except ProtectedConfigError:
        return default
    if source is None:
        return default
    try:
        with open(source) as f:
            raw = yaml.safe_load(f)
    except (yaml.YAMLError, OSError):
        return default
    actor_res = raw.get("actor_resolution") if isinstance(raw, dict) else None
    configured = (
        actor_res.get("agent_usernames") if isinstance(actor_res, dict) else None
    )
    if isinstance(configured, list) and configured:
        return [str(p) for p in configured]
    return default


# ---------------------------------------------------------------------------
# Actor resolution
# ---------------------------------------------------------------------------


#: The stored spelling of the person role in ``by`` (ADR-0067 decision 2).
PERSON = "human"
#: The stored spelling of the agent role.
AGENT = "agent"


def is_person(by: object) -> bool:
    """Whether an op's ``by`` is the person role.

    The one place the stored spelling is compared: authority checks, the
    tie-break between equal clocks and the scrutiny policies all ask this,
    so they cannot disagree about a missing or unexpected value (which is
    never a person).
    """
    return by == PERSON


def role_label(by: object) -> str:
    """What a reader sees for an op's ``by``: ``person`` or ``agent``.

    Any other value is shown as it is, so a malformed op is visible rather
    than relabelled.
    """
    if by == PERSON:
        return "person"
    if by == AGENT:
        return "agent"
    return str(by) if by else "unknown"


def author_label(by: object, actor: str, principal: str = "") -> str:
    """Who wrote an op, as a reader sees it (ADR-0067 decision 3).

    ``alice (person)``; ``alice_agent for alice (agent)``; an agent op with
    no ``for`` (every op written before it existed, and any written where
    root has not set ``acts_for``) reads ``alice_agent (agent; for: not
    recorded)``.
    """
    role = role_label(by)
    if is_person(by):
        return f"{actor} ({role})"
    if principal:
        return f"{actor} for {principal} ({role})"
    return f"{actor} ({role}; for: not recorded)"


#: Statuses whose stored name a reader sees differently (ADR-0067 decision 2:
#: the stored name stays, because it is data in ops and configs).
STATUS_LABELS: dict[str, str] = {"needs_human_review": "needs a person's review"}


def status_label(status: str) -> str:
    """A status as text to read (``show``, the TUI). Where a status is a value
    to type (list columns, ``--status``, JSON) the stored name is used."""
    return STATUS_LABELS.get(status, status)



def resolve_actor(agent_patterns: list[str] | None = None) -> tuple[str, str]:
    """Resolve the current OS user to (by, actor) tuple.

    Returns:
        (by, actor) where by is ``AGENT`` or ``PERSON`` (stored as "human")
        and actor is the OS username.

    The resolution is based on os.getuid() — non-forgeable. The username
    is matched against glob patterns from config (default: ["*_agent"]).
    If the username matches any pattern, the actor is an agent; otherwise a
    person.
    """
    if agent_patterns is None:
        agent_patterns = ["*_agent"]

    uid = os.getuid()
    pw_entry = pwd.getpwuid(uid)
    username = pw_entry.pw_name

    for pattern in agent_patterns:
        if fnmatch.fnmatch(username, pattern):
            return (AGENT, username)
    return (PERSON, username)
