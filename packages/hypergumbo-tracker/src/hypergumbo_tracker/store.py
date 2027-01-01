# SPDX-License-Identifier: MPL-2.0
"""Store for the hypergumbo tracker — YAML I/O, compile, CRUD, Lamport clock.

This module provides the core storage operations for the tracker:

- **YAML serialization:** Writes ops using ruamel.yaml (round-trip-safe,
  canonical field ordering, double-quoted strings for safety). Reads ops
  using PyYAML's CSafeLoader (~5x faster C extension).
- **Nonce-on-every-line:** Post-processes serialized YAML to append
  `  # <nonce>` inline comments on every non-empty line, making each line
  globally unique for merge=union correctness.
- **Proquint IDs:** Content-hash IDs using SHA-256 + proquint encoding.
  Same logical item → same ID, natural deduplication.
- **compile_ops():** Folds an op log into current item state.
  LWW for scalars, accumulation for sets, Lamport-clock-ordered. With signing
  off (the default) it is a pure function of the ops. With a gate, the item's
  ops first pass `gate.screen`, so the result also depends on the gate's
  verdicts, and a check may run `ssh-keygen` and append to the user's
  verified-ops cache.
- **Lamport clock:** Cross-branch causal ordering via git cat-file --batch.
- **SimHash:** Fast locality-sensitive fingerprinting for near-duplicate
  detection on add().
- **CRUD:** add(), update(), discuss(), lock/unlock methods with advisory
  file locking (flock) around appends.
- **Signed ops and principals (ADR-0066, ADR-0067):** Every writer of an
  item op (add(), `_append_op`, TrackerSet's reconcile) goes through
  `seal_op`. It stamps `for` on an agent's op from the config's `acts_for`
  (`stamp_principal`) and, unless `signing.mode` is `off`, signs the op as
  it reads back from its serialized text with the account's key
  (`Store.signing_key`), appending `sig` last. Without a usable key,
  `enforce` refuses the write (SigningError) and `warn` writes the op
  unsigned, warning once per store. On read, compile_ops() screens the
  item's ops through the store's `OpGate` and records each failure in
  `rejected_ops`; under `warn` a failing op is still applied, under
  `enforce` it is dropped, and an item left with no create op raises
  RejectedCreateError. Ops in the global edit-mode log get the `for` stamp
  but are neither signed nor screened. Op fields this release does not
  know (such as `sig`) survive reserialization.
- **Two-user sharing:** A human and an agent uid can share one tracker. Ops
  files are opened 0o664 and `.ops/` is made setgid 2775, with the umask
  cleared so the mode bits hold; `_ensure_dir_group_writable` repairs a
  directory the writer owns. When the other user owns an ops file without
  group-write, `_take_ownership_via_tmp` copies it to a temp file in the
  same directory and renames it over the original atomically, so readers
  never see a half-replaced file. `_append_op` refuses (CorruptFileError)
  to append to an item whose op log does not compile, until a human
  inspects it.
- **Durability:** Each item op is written and fsynced under the per-file flock
  and mirrored to the out-of-repo journal (`journal.mirror_op`) inside the
  same lock, so no working-tree git operation can lose it. The global
  edit-mode log (below) is flocked and fsynced but not mirrored: it is
  gitignored and outside `.ops/`, so checkout and sync never touch it.
- **Custom-field key gate:** add() and update() pass every custom-field key
  being written through `check_field_key` (in the store, not just the CLI, so
  every writer is gated): a key may not reuse a core attribute name, nor differ
  from a field in the kind's `fields_schema` only in spelling unless
  `force_field_key` is set. A removal in update() is never refused, because
  deleting an offending key is the remedy.
- **Person-authority gates:** The actor is resolved from the OS uid
  (`resolve_actor`). Agents get PersonAuthorityError for person-only statuses,
  discuss_clear, lock/unlock, freeze/unfreeze, repair_drift and edit-mode
  on/off, and LockedFieldError for touching a field locked on HEAD or any
  Lamport branch.
- **Discussion limits:** An agent's discuss() on an item is refused with
  DiscussionRateLimitError once that item's discussion today (UTC) reaches
  200,000 estimated tokens (4.4 chars per token, counting the day's
  discuss and summarize messages by anyone). Any discuss() other than a
  clear warns, without refusing, when the item already has 20 or more
  entries, and suggests --summarize.
- **Freeze:** freeze() copies the ops file to a read-only `.frozen` sentinel;
  `_append_op` refuses agent writes while it exists and a human write
  refreshes it. drift_check() compares ops file and sentinel byte-for-byte;
  repair_drift() restores the ops file from the sentinel via temp file plus
  rename.
- **Edit mode and message ops:** Person-only edit_mode_on()/edit_mode_off()
  append to a global log, `.edit-mode/edit-mode.ops`, kept outside `.ops/` so
  sync never touches it and ignored entirely if an agent uid owns it. While a
  window is open, delete_msg()/undelete_msg()/edit_msg_text() append message
  ops to the item's file; edit_mode_status() reports the window. Readers
  compile each item with the global log appended, and the compile pass
  `_apply_edit_mode_message_ops` applies only message ops inside a
  human-opened window, under its per-window cap (undeletes are free). The
  cached read path bypasses the cache whenever the log exists, since the cache
  keys on per-item mtime.
- **Prefix matching:** Resolve unambiguous ID prefixes to full IDs.
- **Read API:** get() (one item by ID or prefix), list_items() and ready()
  (filtered, sorted; ready() drops duplicates, cross-tier conflicts and items
  blocked by an unresolved `isbefore` predecessor), children()/ancestors()
  (parent links), check_before_cycles() (DFS over `isbefore` links), and
  item_ops(), which returns each item's raw op log rather than compiled state,
  for history replays such as `tracker priority-trend`.

The Store operates on a single tier directory (no multi-tier merging —
that lives in TrackerSet). list_items()/ready() accept an optional Cache
for cache-accelerated reads of unchanged ops files.

See ADR-0013 for the full design specification.
"""

from __future__ import annotations

import datetime
import fcntl
import hashlib
import json
import os
import re
import secrets
import subprocess  # nosec B404
import sys
import time
import warnings
from collections import defaultdict
from io import StringIO
from pathlib import Path
from typing import Any

import proquint
import yaml
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.scalarstring import DoubleQuotedScalarString

from hypergumbo_tracker import journal
from hypergumbo_tracker.field_keys import check_field_key
from hypergumbo_tracker.signing import (
    OpGate,
    SigningError,
    SigningKey,
    sign_op,
    user_settings_path,
    user_signing_key,
)
from hypergumbo_tracker.authority import is_person, resolve_actor
from hypergumbo_tracker.models import (
    CompiledItem,
    DiscussionEntry,
    TrackerConfig,
    default_status_for,
    load_config,
)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class ItemExistsError(Exception):
    """Raised when add() finds an item with the same ID already exists."""


class ItemNotFoundError(Exception):
    """Raised when an item ID cannot be resolved."""


class AmbiguousPrefixError(Exception):
    """Raised when an ID prefix matches multiple items."""

    def __init__(self, prefix: str, candidates: list[tuple[str, str]]) -> None:
        self.prefix = prefix
        self.candidates = candidates
        lines = [f"'{prefix}' is ambiguous. Did you mean:"]
        for item_id, title in candidates:
            lines.append(f"  {item_id}  {title}")
        super().__init__("\n".join(lines))


class LockedFieldError(Exception):
    """Raised when an agent attempts to modify a field that is locked."""


class PersonAuthorityError(Exception):
    """Raised when an agent attempts an act reserved to a person (ADR-0067)."""


#: The former name of ``PersonAuthorityError``, kept for code that catches it.
HumanAuthorityError = PersonAuthorityError


class CorruptFileError(Exception):
    """Raised when an ops file cannot be parsed or compiled."""


class RejectedCreateError(CorruptFileError):
    """An item's create op failed its signature under ``enforce``, so the
    item has no state to compile (ADR-0066 decision 8). Reported by
    ``htrac validate``, never silently skipped there."""


class DiscussionRateLimitError(Exception):
    """Raised when discussion rate limit is exceeded for an item."""


class FrozenItemError(Exception):
    """Raised when an agent attempts to write to a frozen item."""


class EditModeNotActiveError(Exception):
    """Raised when a delete-msg/undelete-msg/edit-msg-text op is attempted
    outside a valid edit-mode window (WI-zonur)."""


class CycleError(Exception):
    """Raised when before links would create a cycle."""


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

# Canonical field order for op serialization
_COMMON_FIELD_ORDER = ["op", "at", "by", "actor", "for", "clock", "nonce"]

_CREATE_DATA_FIELD_ORDER = [
    "kind", "title", "status", "priority", "parent", "tags",
    "isbefore", "duplicate_of", "not_duplicate_of", "pr_ref",
    "description", "fields",
]

# Fields that must always be double-quoted in YAML output
_DOUBLE_QUOTED_FIELDS = frozenset({
    "title", "description", "message",
})

# Set-valued fields on items (accumulated via add/remove, not LWW)
_SET_VALUED_FIELDS = frozenset({"tags", "isbefore", "duplicate_of", "not_duplicate_of"})

# Fields that can be locked or updated. Derived from CompiledItem attributes
# that are settable via update/discuss/lock ops. Excludes system-managed
# fields (id, kind, created_at, updated_at, tier, cross_tier_conflict, simhash).
_LOCKABLE_FIELDS = frozenset({
    "title", "status", "priority", "parent",
    "tags", "isbefore", "duplicate_of", "not_duplicate_of",
    "pr_ref", "description",
    "fields", "discussion",
})

# Fields that can appear in update set/add/remove dicts.
# discussion is lockable but not updatable (modified via discuss(), not update()).
_UPDATABLE_FIELDS = frozenset({
    "title", "status", "priority", "parent",
    "tags", "isbefore", "duplicate_of", "not_duplicate_of",
    "pr_ref", "description",
    "fields",
})

# Daily discussion rate limit: 200,000 tokens per item
_DISCUSSION_DAILY_TOKEN_LIMIT = 200_000

# Chars-per-token estimate (no tokenizer dependency)
_CHARS_PER_TOKEN = 4.4

# SimHash fingerprint bit width
_SIMHASH_BITS = 64

# SimHash distance threshold for similarity warning. A looser threshold
# (e.g. 13 bits, 20% of the width) warns on unrelated items that merely share
# tracker vocabulary (statuses, verbs, shared-domain nouns). validation.py
# imports this constant, so add()'s warning and the validation pass use the
# same threshold.
_SIMHASH_THRESHOLD = 8

# Discussion soft cap (entry count)
_DISCUSSION_SOFT_CAP = 20


# ---------------------------------------------------------------------------
# YAML serialization
# ---------------------------------------------------------------------------


_NONCE_RE = re.compile(r"[0-9a-f]{4}")


def _make_nonce() -> str:
    """Generate a 4-character hex nonce for op serialization."""
    return secrets.token_hex(2)


def _double_quote(value: str) -> DoubleQuotedScalarString:
    """Wrap a string in double quotes for ruamel.yaml output."""
    return DoubleQuotedScalarString(value)


def _flow_seq(items: list[Any]) -> CommentedSeq:
    """Wrap a list in a flow-style CommentedSeq for YAML output.

    Flow-style keeps the entire list on one line (e.g., `[a, b, c]`),
    making it atomic under merge=union — git cannot interleave lines
    from different ops within a single-line value.
    """
    seq = CommentedSeq(items)
    seq.fa.set_flow_style()
    return seq


def _prepare_op_for_yaml(op_dict: dict[str, Any]) -> CommentedMap:
    """Convert an op dict to a CommentedMap with canonical ordering and quoting.

    Applies double-quoting to fields that need it (title, description, message,
    fields.* string values) and canonical field ordering.
    Common fields (op, at, by, actor, clock, nonce) never need double-quoting;
    ``for`` is an account name like ``actor``. Any field not named here is
    kept, double-quoted when a string, after the known ones.
    """
    op_type = op_dict.get("op", "")
    result = CommentedMap()

    # Common fields first (none of these are in _DOUBLE_QUOTED_FIELDS)
    for key in _COMMON_FIELD_ORDER:
        if key in op_dict:
            result[key] = op_dict[key]

    # Op-specific fields
    if op_type == "create" and "data" in op_dict:
        data_raw = op_dict["data"]
        data_cm = CommentedMap()
        for key in _CREATE_DATA_FIELD_ORDER:
            if key in data_raw:
                val = data_raw[key]
                if key in _DOUBLE_QUOTED_FIELDS and isinstance(val, str):
                    val = _double_quote(val)
                elif key == "fields" and isinstance(val, dict):
                    fields_cm = CommentedMap()
                    for fk, fv in val.items():
                        if isinstance(fv, str):
                            fields_cm[fk] = _double_quote(fv)
                        else:
                            fields_cm[fk] = fv
                    val = fields_cm
                data_cm[key] = val
        # Any remaining data keys not in canonical order
        for key in data_raw:
            if key not in data_cm:
                data_cm[key] = data_raw[key]
        result["data"] = data_cm
    elif op_type == "update":
        if "set" in op_dict:
            set_cm = CommentedMap()
            for k, v in op_dict["set"].items():
                if k in _DOUBLE_QUOTED_FIELDS and isinstance(v, str):
                    set_cm[k] = _double_quote(v)
                elif k == "fields" and isinstance(v, dict):
                    fields_cm = CommentedMap()
                    for fk, fv in v.items():
                        if isinstance(fv, str):
                            fields_cm[fk] = _double_quote(fv)
                        else:
                            fields_cm[fk] = fv
                    set_cm[k] = fields_cm
                else:
                    set_cm[k] = v
            result["set"] = set_cm
        if "add" in op_dict:
            add_cm = CommentedMap()
            for k, v in op_dict["add"].items():
                add_cm[k] = _flow_seq(v) if isinstance(v, list) else v
            result["add"] = add_cm
        if "remove" in op_dict:
            remove_cm = CommentedMap()
            for k, v in op_dict["remove"].items():
                remove_cm[k] = _flow_seq(v) if isinstance(v, list) else v
            result["remove"] = remove_cm
    elif op_type == "discuss" and "message" in op_dict:
        result["message"] = _double_quote(op_dict["message"])
    elif op_type == "discuss_summarize" and "message" in op_dict:
        result["message"] = _double_quote(op_dict["message"])
    elif op_type == "lock" and "lock" in op_dict:
        result["lock"] = op_dict["lock"]
    elif op_type == "unlock" and "unlock" in op_dict:
        result["unlock"] = op_dict["unlock"]
    elif op_type == "reconcile":
        if "from_tier" in op_dict:
            result["from_tier"] = op_dict["from_tier"]
        if "reason" in op_dict:
            result["reason"] = _double_quote(op_dict["reason"])
    elif op_type == "edit-mode-on":
        if "ttl_seconds" in op_dict:
            result["ttl_seconds"] = op_dict["ttl_seconds"]
        if "cap_max" in op_dict:
            result["cap_max"] = op_dict["cap_max"]
    elif op_type == "edit-mode-off":
        pass  # no op-specific fields
    elif op_type in ("delete-msg", "undelete-msg", "edit-msg-text"):
        if "item" in op_dict:
            result["item"] = op_dict["item"]
        if "target_nonce" in op_dict:
            result["target_nonce"] = op_dict["target_nonce"]
        if op_type == "edit-msg-text" and "new_text" in op_dict:
            result["new_text"] = _double_quote(op_dict["new_text"])
        if "reason" in op_dict:
            result["reason"] = _double_quote(op_dict["reason"])

    # Fields this release does not know are kept, after the ones it does:
    # ops are rewritten when an item moves or is reconciled between tiers,
    # and a field added by a later release (``sig``, ADR-0066) must survive
    # that. Releases up to 0.12.1 drop them (ADR-0067, open question 1).
    for key, val in op_dict.items():
        if key not in result:
            result[key] = _double_quote(val) if isinstance(val, str) else val

    return result


def stamp_principal(op_dict: dict[str, Any], acts_for: dict[str, str]) -> None:
    """Record whom an agent op is for (ADR-0067 decision 3), in place.

    Every writer of a new op calls this just before serializing it, so the
    field cannot depend on which command wrote the op. A person's op is for
    its author and gets no field; an agent account root has not mapped gets
    none either, and reads as "for: not recorded". An op that already says
    whom it is for keeps it (ops are copied between tiers, never re-authored).
    """
    if "for" in op_dict or is_person(op_dict.get("by")):
        return
    principal = acts_for.get(str(op_dict.get("actor", "")))
    if principal:
        op_dict["for"] = principal


#: ``Store._signing_key`` before the user's settings are read.
_UNRESOLVED = object()

def seal_op(item_id: str, op_dict: dict[str, Any], store: Store) -> str:
    """The text of a new op, as every writer of an item op appends it.

    Stamps ``for`` (ADR-0067), serializes, and, unless ``signing.mode`` is
    ``off``, signs the op as it reads back from that text (ADR-0066 decision
    2: values as ``compile()`` reads them) and serializes it again with the
    ``sig`` field last. Without a usable key, ``enforce`` refuses the write
    (``SigningError``) and ``warn`` writes the op unsigned and says so on
    stderr, once per store (so once per command), so turning on ``warn`` before every account
    has a key does not stop anyone writing.
    """
    stamp_principal(op_dict, store.config.acts_for)
    op_dict.setdefault("nonce", _make_nonce())
    text = _serialize_op(op_dict)
    mode = store.config.signing_mode
    if mode == "off":
        return text
    try:
        key = store.signing_key()
        if key is None:
            raise SigningError(
                "this account has no signing key: set signing.key in "
                f"{user_settings_path()} (htrac keys setup makes one)"
            )
        written = _parse_ops_bytes(text.encode())[0]
        op_dict["sig"] = sign_op(item_id, written, key)
    except SigningError as e:
        if mode == "enforce":
            raise SigningError(f"not written (signing.mode is enforce): {e}") from e
        if not store.warned_unsigned:
            store.warned_unsigned = True
            print(f"warning: ops are written unsigned: {e}", file=sys.stderr)
        return text
    return _serialize_op(op_dict)


def _serialize_op(op_dict: dict[str, Any]) -> str:
    """Serialize a single op dict to YAML with nonce-on-every-line.

    Uses ruamel.yaml for proper quoting/ordering, then post-processes
    to append `  # <nonce>` to every non-empty line.

    Returns the serialized YAML string (including the leading `- ` for
    YAML sequence items) with trailing newline.
    """
    nonce = op_dict.get("nonce", _make_nonce())

    prepared = _prepare_op_for_yaml(op_dict)

    ry = YAML()
    ry.default_flow_style = False
    # ruamel.yaml folds long double-quoted scalars at the width boundary,
    # inserting a newline + indent; the per-line nonce post-processor below
    # would then inject `# <nonce>` into the middle of the scalar value
    # (CSafeLoader treats `#` as literal inside double-quoted strings on
    # read-back). Setting width to sys.maxsize disables folding for any
    # realistic scalar, so each scalar occupies one physical line and the
    # nonce-on-every-line invariant holds. (history: WI-pusif-bukor)
    ry.width = sys.maxsize

    stream = StringIO()
    ry.dump([prepared], stream)
    raw_yaml = stream.getvalue()

    # Post-process: add nonce comment to every non-empty line
    lines = raw_yaml.split("\n")
    result_lines = []
    for line in lines:
        stripped = line.rstrip()
        if stripped:
            # Don't add duplicate nonce if it somehow already has one
            if not stripped.endswith(f"# {nonce}"):
                result_lines.append(f"{stripped}  # {nonce}")
            else:  # pragma: no cover — defensive: ruamel.yaml won't produce this
                result_lines.append(stripped)
        else:
            result_lines.append("")

    result = "\n".join(result_lines)
    # Ensure trailing newline
    if not result.endswith("\n"):  # pragma: no cover — defensive: ruamel.yaml always adds \n
        result += "\n"
    return result


_OPS_READ_MAX_ATTEMPTS = 6
_OPS_READ_BASE_BACKOFF_S = 0.02
_OPS_READ_BACKOFF_CAP_S = 0.25


def _parse_ops_file(filepath: Path) -> list[dict[str, Any]]:
    """Parse an ops file using PyYAML CSafeLoader (fast C extension).

    Returns a list of op dicts. Raises CorruptFileError if the file
    cannot be parsed as valid YAML.

    Transient ``PermissionError`` and ``FileNotFoundError`` are retried
    up to ``_OPS_READ_MAX_ATTEMPTS`` times with capped exponential
    backoff (``_OPS_READ_BASE_BACKOFF_S * 2**(attempt-1)``, clamped
    by ``_OPS_READ_BACKOFF_CAP_S``). These occur when a concurrent
    writer atomically replaces the file (``mkstemp + fchmod + rename``)
    and the reader lands in the brief window between the old inode
    vanishing and the new inode being visible, which a long-running
    ``htrac tui`` session or a ``git checkout`` during auto-sync can both
    hit. The total budget is ~0.55 s before re-raise; a budget much
    shorter than that (e.g. ~0.06 s) is too short to absorb a checkout.
    Every retry (and the final re-raise) is recorded in the race log;
    see ``race_log.py``.
    """
    from . import race_log

    for attempt in range(1, _OPS_READ_MAX_ATTEMPTS + 1):
        try:
            with open(filepath) as f:
                content = f.read()
            if not content.strip():
                return []
            data = yaml.load(content, Loader=yaml.CSafeLoader)
            if data is None:
                return []
            if not isinstance(data, list):
                raise CorruptFileError(
                    f"{filepath}: expected YAML list, got {type(data).__name__}",
                )
            return data
        except (PermissionError, FileNotFoundError) as e:
            final = attempt >= _OPS_READ_MAX_ATTEMPTS
            race_log.log_read_race(
                filepath, attempt, _OPS_READ_MAX_ATTEMPTS, e, final=final,
            )
            if final:
                raise
            backoff = min(
                _OPS_READ_BASE_BACKOFF_S * (2 ** (attempt - 1)),
                _OPS_READ_BACKOFF_CAP_S,
            )
            time.sleep(backoff)
        except yaml.YAMLError as e:
            raise CorruptFileError(f"{filepath}: {e}") from e
    raise AssertionError("unreachable")  # pragma: no cover — loop always returns or raises


def _parse_ops_bytes(content: bytes) -> list[dict[str, Any]]:
    """Parse YAML op bytes using CSafeLoader. For cross-branch peek."""
    try:
        data = yaml.load(content, Loader=yaml.CSafeLoader)
        if data is None:
            return []
        if not isinstance(data, list):
            return []
        return data
    except yaml.YAMLError:
        return []


# ---------------------------------------------------------------------------
# ID generation (proquint-encoded SHA-256)
# ---------------------------------------------------------------------------


def _compute_id(kind_prefix: str, data: dict[str, Any], salt: str = "") -> str:
    """Compute a content-hash ID for an item.

    SHA-256 of the canonicalized data dict (sorted keys JSON), first 128 bits
    encoded as 8 proquint syllables, prefixed with the kind prefix.

    The hash input is the data dict (excluding at, by, clock, nonce) so
    the same logical item created at different times by different actors
    gets the same ID.

    The proquint library's uint2quint() takes a 32-bit integer and produces
    two syllables (CVCVC-CVCVC). Four 32-bit words encode 128 bits as
    8 syllables total.

    Args:
        kind_prefix: e.g. "INV", "META", "WI"
        data: the create op's data dict
        salt: optional salt for hash collision resolution
    """
    canonical = json.dumps(data, sort_keys=True) + salt
    digest = hashlib.sha256(canonical.encode()).digest()

    # First 128 bits = 16 bytes = 4 x 32-bit words
    # proquint.uint2quint encodes a 32-bit int as two syllables (e.g. "lusab-bired")
    first_128 = digest[:16]

    # Convert to list of 32-bit integers
    words_32: list[int] = []
    for i in range(0, 16, 4):
        w = (first_128[i] << 24) | (first_128[i + 1] << 16) | \
            (first_128[i + 2] << 8) | first_128[i + 3]
        words_32.append(w)

    # Encode each 32-bit word as two proquint syllables
    syllable_pairs = [proquint.uint2quint(w) for w in words_32]
    proquint_str = "-".join(syllable_pairs)

    return f"{kind_prefix}-{proquint_str}"


# ---------------------------------------------------------------------------
# SimHash (locality-sensitive fingerprint)
# ---------------------------------------------------------------------------


def _tokenize(text: str) -> list[str]:
    """Tokenize text for SimHash: lowercase, split on whitespace/punctuation."""
    # Simple tokenization: lowercase, split on non-alphanumeric
    import re
    return re.findall(r"[a-z0-9]+", text.lower())


def _compute_simhash(text: str) -> int:
    """Compute a SimHash fingerprint for text.

    ~30 lines of pure Python, runs in microseconds, no dependencies.
    Hash each token with a lightweight hash, accumulate bit-position votes,
    threshold to produce a fingerprint of _SIMHASH_BITS width.

    Hashes each token with SHA-1 (``usedforsecurity=False``) masked to
    the low _SIMHASH_BITS bits, for good distribution within the target
    bit range.
    """
    tokens = _tokenize(text)
    if not tokens:
        return 0

    # Accumulator for each bit position
    v = [0] * _SIMHASH_BITS
    mask = (1 << _SIMHASH_BITS) - 1

    for token in tokens:
        # SHA-1 of the token, masked to _SIMHASH_BITS
        h = int(hashlib.sha1(token.encode(), usedforsecurity=False).hexdigest(), 16) & mask
        for i in range(_SIMHASH_BITS):
            if h & (1 << i):
                v[i] += 1
            else:
                v[i] -= 1

    # Threshold: positive votes → 1, else → 0
    fingerprint = 0
    for i in range(_SIMHASH_BITS):
        if v[i] > 0:
            fingerprint |= (1 << i)

    return fingerprint


def _hamming_distance(a: int, b: int) -> int:
    """Compute Hamming distance between two SimHash fingerprints."""
    return bin(a ^ b).count("1")


def _item_text_for_simhash(data: dict[str, Any]) -> str:
    """Extract text from a create op's data dict for SimHash computation."""
    parts = [
        data.get("title", ""),
        data.get("description", ""),
    ]
    fields = data.get("fields", {})
    if isinstance(fields, dict):
        for v in fields.values():
            if isinstance(v, str):
                parts.append(v)
            elif isinstance(v, list):
                parts.extend(str(item) for item in v)
    return " ".join(parts)


# ---------------------------------------------------------------------------
# compile() — fold an op log (gate-screened when signing is on)
# ---------------------------------------------------------------------------


def _op_sort_key(op_dict: dict[str, Any]) -> tuple[int, str, int, str]:
    """Sort key for ops: (clock, timestamp, actor_rank, nonce).

    actor_rank: human=0 (higher priority), agent=1.
    Lower rank wins in tiebreaker.  Nonce provides a final
    deterministic tiebreaker when all other fields match.
    """
    clock = op_dict.get("clock", 0)
    at = op_dict.get("at", "")
    by = op_dict.get("by", "agent")
    actor_rank = 0 if is_person(by) else 1
    nonce = op_dict.get("nonce", "")
    return (clock, at, actor_rank, nonce)


def _principal_of(op_dict: dict[str, Any]) -> str:
    """An op's ``for``, or "" when it records none. A person's op is for its
    author, so a ``for`` on one is not read; a value that is not one account
    name reads as not recorded rather than failing the compile."""
    principal = op_dict.get("for")
    if is_person(op_dict.get("by")) or not isinstance(principal, str):
        return ""
    return principal


def compile_ops(
    ops: list[dict[str, Any]],
    item_id: str = "",
    *,
    gate: OpGate | None = None,
    local_ops: list[dict[str, Any]] | None = None,
) -> CompiledItem:
    """Compile an op log (list of op dicts) into a CompiledItem.

    Deterministic given the same input ops (regardless of order in the
    file) and the same gate verdicts. Sorts ops by (clock, timestamp,
    actor_rank) and folds them to produce current state.

    Args:
        ops: List of parsed op dicts from an ops file.
        item_id: The item's ID (used for the compiled item's id field).
        gate: The signature gate (ADR-0066 decisions 5 and 8), or None when
            ``signing.mode`` is ``off``. Every production call passes it
            by name, None included where it says why
            (``test_signing.py::test_every_production_compile_names_its_gate``),
            so no caller compiles past it by omission. The item's ops go through
            ``gate.screen``; its rejections become ``rejected_ops``.
        local_ops: Ops from this clone's edit-mode log, applied without the
            gate: that log never leaves the clone, and its file's owner is
            what ``Store._read_edit_mode_ops`` checks. An edit-mode op
            inside the item's own file is screened like any other.

    Returns:
        CompiledItem with all fields populated from the op log.

    Raises:
        CorruptFileError: If no create op is found, including when the
            gate rejected the item's create op under ``enforce``.
    """
    if not ops:
        raise CorruptFileError("Empty op log — no create op found")
    rejected: list[dict[str, Any]] = []
    if gate is not None:
        ops, rejected = gate.screen(item_id, ops)
        refused_create = next((r for r in rejected if r["op"] == "create"), None)
        if refused_create is not None and gate.mode != "warn" and not any(
            o.get("op") == "create" for o in ops
        ):
            raise RejectedCreateError(
                f"create op rejected (signing.mode enforce): {refused_create['reason']}"
            )
    ops = ops + (local_ops or [])

    # Sort by Lamport clock order
    sorted_ops = sorted(ops, key=_op_sort_key)

    # Find the first create op (lowest clock)
    create_ops = [o for o in sorted_ops if o.get("op") == "create"]
    if not create_ops:
        raise CorruptFileError("Op log has no create op")

    first_create = create_ops[0]
    data = first_create.get("data", {})

    # Initialize compiled item from first create
    item = CompiledItem(
        id=item_id,
        kind=data.get("kind", ""),
        title=data.get("title", ""),
        status=data.get("status", ""),
        priority=data.get("priority", 2),
        parent=data.get("parent"),
        tags=list(data.get("tags", [])),
        isbefore=list(data.get("isbefore", data.get("before", []))),
        duplicate_of=list(data.get("duplicate_of", [])),
        not_duplicate_of=list(data.get("not_duplicate_of", [])),
        pr_ref=data.get("pr_ref"),
        description=data.get("description", ""),
        fields=dict(data.get("fields", {})),
        created_at=first_create.get("at", ""),
    )

    # Fold subsequent ops
    for op_dict in sorted_ops:
        op_type = op_dict.get("op", "")
        item.updated_at = op_dict.get("at", item.updated_at)

        if op_type == "create":
            # Duplicate create (cross-branch merge): use earliest, skip rest
            if op_dict is not first_create:
                # Use earliest timestamp for created_at
                op_at = op_dict.get("at", "")
                if op_at and (not item.created_at or op_at < item.created_at):
                    item.created_at = op_at
            continue

        elif op_type == "update":
            # LWW for scalar fields in `set`
            # ``get(k, {})`` returns the default only when the key is absent;
            # an op with explicit ``"set": null`` yields None, so ``or {}``
            # also covers null (a null set/add/remove means "no changes").
            set_dict = op_dict.get("set") or {}
            for key, value in set_dict.items():
                # Legacy ops spell this key "before"; it is read as "isbefore".
                if key == "before":
                    key = "isbefore"
                if key == "fields" and isinstance(value, dict):
                    # Per-key LWW for fields dict.
                    # None values delete the key (WI-lorip --remove-field).
                    for fk, fv in value.items():
                        if fv is None:
                            item.fields.pop(fk, None)
                        else:
                            item.fields[fk] = fv
                elif key in _SET_VALUED_FIELDS:
                    # `set` on a set-valued field replaces wholesale
                    setattr(item, key, list(value) if isinstance(value, list) else [value])
                elif hasattr(item, key):
                    setattr(item, key, value)

            # Accumulate add ops (set-valued fields)
            add_dict = op_dict.get("add") or {}
            for key, values in add_dict.items():
                # Legacy ops spell this key "before"; it is read as "isbefore".
                if key == "before":
                    key = "isbefore"
                if key in _SET_VALUED_FIELDS and hasattr(item, key):
                    current = getattr(item, key)
                    for v in values:
                        if v not in current:
                            current.append(v)

            # Accumulate remove ops (set-valued fields)
            remove_dict = op_dict.get("remove") or {}
            for key, values in remove_dict.items():
                # Legacy ops spell this key "before"; it is read as "isbefore".
                if key == "before":
                    key = "isbefore"
                if key in _SET_VALUED_FIELDS and hasattr(item, key):
                    current = getattr(item, key)
                    for v in values:
                        if v in current:
                            current.remove(v)

        elif op_type == "discuss":
            item.discussion.append(DiscussionEntry(
                by=op_dict.get("by", ""),
                actor=op_dict.get("actor", ""),
                at=op_dict.get("at", ""),
                message=op_dict.get("message", ""),
                nonce=op_dict.get("nonce", ""),
                principal=_principal_of(op_dict),
            ))

        elif op_type == "discuss_clear":
            item.discussion = []

        elif op_type == "discuss_summarize":
            item.discussion = [DiscussionEntry(
                by=op_dict.get("by", ""),
                actor=op_dict.get("actor", ""),
                at=op_dict.get("at", ""),
                message=op_dict.get("message", ""),
                is_summary=True,
                nonce=op_dict.get("nonce", ""),
                principal=_principal_of(op_dict),
            )]

        elif op_type == "lock":
            for field_name in op_dict.get("lock", []):
                # Legacy ops spell this key "before"; it is read as "isbefore".
                fn = "isbefore" if field_name.lower() == "before" else field_name.lower()
                item.locked_fields.add(fn)

        elif op_type == "unlock":
            for field_name in op_dict.get("unlock", []):
                # Legacy ops spell this key "before"; it is read as "isbefore".
                fn = "isbefore" if field_name.lower() == "before" else field_name.lower()
                item.locked_fields.discard(fn)

        # promote, demote, stealth, unstealth, reconcile: audit-only, no state change
        # edit-mode-on / edit-mode-off / delete-msg / undelete-msg / edit-msg-text:
        # handled by _apply_edit_mode_message_ops below (intentionally skipped here).

    # Edit-mode window tracking + message-op application (history: WI-zonur).
    _apply_edit_mode_message_ops(item, sorted_ops)

    # Clamp updated_at: wall-clock timestamps may not correlate with
    # Lamport clock order (clock drift, cross-branch merges).
    if item.updated_at < item.created_at:
        item.updated_at = item.created_at

    item.rejected_ops = rejected
    return item


def _parse_iso_timestamp(value: str) -> datetime.datetime | None:
    """Parse a tracker `at` ISO-8601 timestamp; return None on failure.

    Most tracker ops use `%Y-%m-%dT%H:%M:%SZ` (whole-second UTC); edit-mode
    and message ops use `%Y-%m-%dT%H:%M:%S.%fZ` (microseconds). Both parse:
    the trailing 'Z' is stripped and the rest goes to fromisoformat.
    """
    if not value:
        return None
    s = value.rstrip("Z")
    try:
        dt = datetime.datetime.fromisoformat(s)
    except ValueError:  # pragma: no cover — malformed timestamp
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def _apply_edit_mode_message_ops(
    item: CompiledItem,
    sorted_ops: list[dict[str, Any]],
) -> None:
    """Walk edit-mode ops + message-mutation ops, mutate item.discussion.

    Builds the list of valid edit-mode windows from `edit-mode-on` (by:human only)
    and `edit-mode-off` ops; then applies surviving `delete-msg` / `undelete-msg`
    / `edit-msg-text` ops in clock order with per-window cap enforcement.

    Rules:
    - Windows are half-open: [start, min(start+ttl, next_terminator)).
    - A later `edit-mode-on` REPLACES (preempts) any open window.
    - `edit-mode-off` (by:human only) terminates the current window early.
    - Message-mutation ops outside any valid window are filtered.
    - Per-window cap counts only successful `delete-msg` + `edit-msg-text`;
      `undelete-msg` is free.
    - `edit-msg-text` targeting a currently-tombstoned message is rejected
      (must undelete first).
    - Unknown `target_nonce` is silently ignored.

    (history: WI-zonur)
    """
    # First, build the entry index by nonce for fast lookup.
    by_nonce: dict[str, DiscussionEntry] = {
        e.nonce: e for e in item.discussion if e.nonce
    }
    if not by_nonce:
        # No discuss messages with nonces → nothing edit-mode can do.
        # Bail out only if there are no edit-mode mutation ops at all.
        has_msg_ops = any(
            op.get("op") in ("delete-msg", "undelete-msg", "edit-msg-text")
            for op in sorted_ops
        )
        if not has_msg_ops:
            return

    # Build window list: each window is (start_dt, end_dt, cap_max).
    windows: list[tuple[datetime.datetime, datetime.datetime, int]] = []
    open_start: datetime.datetime | None = None
    open_end: datetime.datetime | None = None
    open_cap: int = 0

    for op in sorted_ops:
        op_type = op.get("op")
        if op_type == "edit-mode-on":
            # By-human gate (defense in depth; OS-perm verification lives elsewhere)
            if not is_person(op.get("by")):
                continue
            at = _parse_iso_timestamp(op.get("at", ""))
            if at is None:
                continue  # pragma: no cover — malformed timestamp
            ttl = int(op.get("ttl_seconds", 1800))
            cap = int(op.get("cap_max", 500))
            # Close any open window at the new on op's `at` (preempt).
            if open_start is not None and open_end is not None:
                windows.append((open_start, min(open_end, at), open_cap))
            open_start = at
            open_end = at + datetime.timedelta(seconds=ttl)
            open_cap = cap
        elif op_type == "edit-mode-off":
            if not is_person(op.get("by")):
                continue
            at = _parse_iso_timestamp(op.get("at", ""))
            if at is None:
                continue  # pragma: no cover — malformed timestamp
            if open_start is not None and open_end is not None:
                windows.append((open_start, min(open_end, at), open_cap))
                open_start = open_end = None
                open_cap = 0

    if open_start is not None and open_end is not None:
        windows.append((open_start, open_end, open_cap))

    if not windows:
        return  # Every message-mutation op is filtered.

    # Per-window cap counter, indexed by window-start timestamp.
    cap_used: dict[datetime.datetime, int] = {w[0]: 0 for w in windows}

    def _window_for(at: datetime.datetime) -> tuple[datetime.datetime, int] | None:
        """Return (window_start, window_cap) if `at` is inside any window."""
        for ws, we, wc in windows:
            if ws <= at < we:
                return ws, wc
        return None

    # Apply message ops in clock order.
    for op in sorted_ops:
        op_type = op.get("op")
        if op_type not in ("delete-msg", "undelete-msg", "edit-msg-text"):
            continue
        at = _parse_iso_timestamp(op.get("at", ""))
        if at is None:
            continue  # pragma: no cover — malformed timestamp
        win = _window_for(at)
        if win is None:
            continue  # Outside any window — filtered.
        ws, wc = win

        target = op.get("target_nonce", "")
        entry = by_nonce.get(target)
        if entry is None:
            continue  # Unknown target — silently dropped.

        if op_type == "delete-msg":
            if cap_used[ws] >= wc:
                continue  # Cap exhausted.
            entry.is_tombstoned = True
            cap_used[ws] += 1
        elif op_type == "undelete-msg":
            # Uncapped; only flips state if currently tombstoned.
            entry.is_tombstoned = False
        elif op_type == "edit-msg-text":
            if entry.is_tombstoned:
                continue  # Reject edit on tombstoned; undelete first.
            if cap_used[ws] >= wc:
                continue
            new_text = op.get("new_text", "")
            entry.edit_history.append(entry.message)
            entry.message = new_text
            cap_used[ws] += 1


# ---------------------------------------------------------------------------
# Lamport clock
# ---------------------------------------------------------------------------


def _compute_lamport_clock(
    filepath: Path,
    lamport_branches: list[str],
    git_dir: Path | None = None,
) -> int:
    """Compute the next Lamport clock value for an op to be appended.

    Peeks at the ops file on configured branches, HEAD, and any unmerged
    branches via `git cat-file --batch`. Returns max(all clocks) + 1.

    Falls back gracefully when branches are missing or git is unavailable.
    """
    max_clock = 0

    # Read local file for current max clock
    if filepath.exists():
        try:
            ops = _parse_ops_file(filepath)
            for op_dict in ops:
                c = op_dict.get("clock", 0)
                if c > max_clock:
                    max_clock = c
        except CorruptFileError:
            pass

    # Cross-branch peek via git cat-file --batch
    if git_dir is None:
        git_dir = _find_git_dir(filepath)

    if git_dir is not None:
        # Build list of refs to peek
        try:
            rel_path = filepath.relative_to(git_dir.parent)
        except ValueError:
            return max_clock + 1

        refs_to_check = []

        # Configured branches
        for branch in lamport_branches:
            refs_to_check.append(f"{branch}:{rel_path}")

        # HEAD
        refs_to_check.append(f"HEAD:{rel_path}")

        # Unmerged branches (best effort)
        primary = lamport_branches[0] if lamport_branches else "dev"
        try:
            result = subprocess.run(  # noqa: S603  # nosec B603, B607
                ["git", "branch", "--no-merged", primary, "--format=%(refname:short)"],  # noqa: S607
                capture_output=True, text=True, timeout=5,
                cwd=str(git_dir.parent),
            )
            if result.returncode == 0:
                for branch in result.stdout.strip().split("\n"):
                    branch = branch.strip()
                    if branch:
                        refs_to_check.append(f"{branch}:{rel_path}")
        except (subprocess.TimeoutExpired, OSError):
            pass

        # Batch peek
        max_clock = max(max_clock, _batch_peek_clocks(refs_to_check, git_dir))

    return max_clock + 1


def _batch_peek_clocks(refs: list[str], git_dir: Path) -> int:
    """Peek at clock values across branches using git cat-file --batch.

    Returns the maximum clock value found across all refs.
    """
    if not refs:
        return 0

    max_clock = 0

    try:
        proc = subprocess.Popen(  # nosec B603, B607
            ["git", "cat-file", "--batch"],  # noqa: S607
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(git_dir.parent),
        )

        input_data = "\n".join(refs) + "\n"
        stdout, _ = proc.communicate(input=input_data.encode(), timeout=10)

        # Parse batch output: each ref produces either a header + content
        # or a "missing" line
        pos = 0
        output = stdout
        while pos < len(output):
            # Read header line
            nl = output.find(b"\n", pos)
            if nl == -1:
                break
            header = output[pos:nl].decode(errors="replace")
            pos = nl + 1

            if "missing" in header:
                continue

            # Parse header: "<ref> <type> <size>"
            parts = header.split()
            if len(parts) < 3:
                continue

            try:
                size = int(parts[-1])
            except ValueError:
                continue

            # Read content
            if pos + size > len(output):
                break
            content = output[pos:pos + size]
            pos += size + 1  # +1 for trailing newline after content

            # Parse YAML content for clock values
            ops = _parse_ops_bytes(content)
            for op_dict in ops:
                c = op_dict.get("clock", 0)
                if c > max_clock:
                    max_clock = c

    except (subprocess.TimeoutExpired, OSError):
        pass

    return max_clock


def _find_git_dir(path: Path) -> Path | None:
    """Find the .git directory for the given path."""
    current = path if path.is_dir() else path.parent
    while current != current.parent:
        git_dir = current / ".git"
        if git_dir.is_dir():
            return git_dir
        # Handle gitdir files (worktrees)
        if git_dir.is_file():
            return git_dir
        current = current.parent
    return None


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


class Store:
    """Single-tier store for tracker items.

    Operates on a single .ops/ directory. No TrackerSet and no multi-tier
    merging; :meth:`list_items` can read through a cache (``cache=``).

    Args:
        ops_dir: Path to the .ops/ directory (must exist).
        config: TrackerConfig to use. If None, loads from the ops_dir's
            parent directory.
    """

    def __init__(
        self, ops_dir: Path, config: TrackerConfig | None = None,
        gate: OpGate | None = None,
    ) -> None:
        self._ops_dir = ops_dir
        #: The signature gate every compile of this store's items passes
        #: (ADR-0066); None when ``signing.mode`` is ``off``.
        self.gate = gate
        if config is None:
            config = load_config(ops_dir.parent)
        self._config = config
        self._last_list: list[str] = []
        self._signing_key: SigningKey | None | object = _UNRESOLVED
        #: Whether ``seal_op`` has said it wrote an op of this store unsigned.
        self.warned_unsigned = False

    def signing_key(self) -> SigningKey | None:
        """This account's key (``signing.key`` in the user's settings), read
        once per store; ``SigningError`` when the setting is unusable."""
        if self._signing_key is _UNRESOLVED:
            self._signing_key = user_signing_key()
        return self._signing_key  # type: ignore[return-value]

    @property
    def ops_dir(self) -> Path:
        return self._ops_dir

    @property
    def config(self) -> TrackerConfig:
        return self._config

    # -----------------------------------------------------------------------
    # File operations
    # -----------------------------------------------------------------------

    def item_path(self, item_id: str) -> Path:
        """Get the filesystem path for an item's ops file."""
        return self._ops_dir / f".{item_id}.ops"

    def edit_mode_log_path(self) -> Path:
        """Path to the global edit-mode log file (WI-zonur).

        Placement: a `.edit-mode/` subdirectory at the tier's root, NOT
        inside `.ops/`. This is deliberate — the sync code (`_OPS_PATHS`
        in sync.py) sweeps everything under `.ops/`, and the OS-perm gate
        makes the file human-owned so the agent-run auto-sync cleanup
        can't `unlink` it. Putting the log outside `.ops/` keeps it out
        of every sync code path. The directory is also gitignored so it
        never accidentally lands in commits.

        Holds all `edit-mode-on` / `edit-mode-off` ops; these authorize
        `delete-msg` / `undelete-msg` / `edit-msg-text` ops on per-item
        files for a bounded time window.
        """
        return self._ops_dir.parent / ".edit-mode" / "edit-mode.ops"

    def _ensure_edit_mode_dir(self) -> None:
        """Create `.edit-mode/` subdir with mode 0755 if absent (WI-zonur).

        The directory must exist before the log file can be created in it;
        the log file's owner uid (not the directory's) is what the OS-perm
        gate (`_path_is_agent_owned`) checks at read time. Idempotent — no
        chmod is applied when the directory already exists, so a separate
        `chmod` performed at setup time stays put.
        """
        d = self.edit_mode_log_path().parent
        if not d.exists():
            d.mkdir(mode=0o755, parents=True, exist_ok=True)

    @staticmethod
    def _username_for_uid(uid: int) -> str | None:
        """Look up the OS username for a uid; return None if unknown.

        Wrapped for monkeypatch convenience in tests — production callers
        always go through `pwd.getpwuid` directly via this helper.
        """
        import pwd

        try:
            return pwd.getpwuid(uid).pw_name
        except KeyError:  # pragma: no cover — uid without pwd entry
            return None

    def _path_is_agent_owned(self, path: Path) -> bool:
        """True when `path`'s OS owner uid maps to an agent username.

        Defense in depth: even if an agent forges the `by:human`
        field by writing the YAML directly, the file's OS owner is the
        agent's uid. Mapping the uid to a username and pattern-matching
        against `agent_usernames` catches the forge.
        """
        from fnmatch import fnmatch

        try:
            st = path.stat()
        except OSError:  # pragma: no cover — defensive
            return False
        owner_name = self._username_for_uid(st.st_uid)
        if owner_name is None:  # pragma: no cover — defensive
            return False
        patterns = self._config.agent_usernames or ["*_agent"]
        return any(fnmatch(owner_name, pat) for pat in patterns)

    def _read_edit_mode_ops(self) -> list[dict[str, Any]]:
        """Return all edit-mode-on/off ops from the global log; [] if absent.

        OS-perm gate: if the log file is owned by an agent (its uid
        maps to an agent_usernames pattern), all ops are filtered. The file
        is NOT removed — silent filtering preserves the forensic trail and
        avoids destructive recovery if a misconfiguration is in play.
        """
        p = self.edit_mode_log_path()
        if not p.exists():
            return []
        if self._path_is_agent_owned(p):
            return []
        return _parse_ops_file(p)

    def frozen_path(self, item_id: str) -> Path:
        """Get the path for an item's freeze sentinel file."""
        return self._ops_dir / f".{item_id}.frozen"

    def is_frozen(self, item_id: str) -> bool:
        """Check if an item has a freeze sentinel file."""
        return self.frozen_path(item_id).exists()

    def item_ids(self) -> list[str]:
        """Return all item IDs in this store."""
        return [self._id_from_filename(p) for p in self._list_item_files()]

    def _list_item_files(self) -> list[Path]:
        """List all item ops files in the directory."""
        if not self._ops_dir.exists():
            return []
        return sorted(
            p for p in self._ops_dir.iterdir()
            if p.name.startswith(".") and p.name.endswith(".ops") and p.is_file()
        )

    def _id_from_filename(self, path: Path) -> str:
        """Extract item ID from a .ops filename."""
        # .INV-lusab-bired-....ops → INV-lusab-bired-...
        name = path.name
        if name.startswith(".") and name.endswith(".ops"):
            return name[1:-4]
        return name

    # -----------------------------------------------------------------------
    # CRUD: add()
    # -----------------------------------------------------------------------

    def add(
        self,
        kind: str,
        title: str,
        status: str | None = None,
        priority: int = 2,
        parent: str | None = None,
        tags: list[str] | None = None,
        isbefore: list[str] | None = None,
        description: str = "",
        fields: dict[str, Any] | None = None,
        duplicate_of: list[str] | None = None,
        not_duplicate_of: list[str] | None = None,
        pr_ref: str | None = None,
        force_field_key: bool = False,
    ) -> str:
        """Add a new item to the store.

        Creates a .ops file with a single create op. Returns the item ID.

        Raises:
            ItemExistsError: If an item with the same content hash already exists.
            ValueError: If kind is not recognized in config, or if required
                fields from the kind's fields_schema are missing.
        """
        if kind not in self._config.kinds:
            raise ValueError(
                f"Unknown kind '{kind}'. Valid kinds: {list(self._config.kinds.keys())}"
            )

        kind_config = self._config.kinds[kind]
        if status is None:
            status = default_status_for(self._config, kind)

        # Check per-kind allowed_statuses (reject deprecated with helpful message)
        if kind_config.allowed_statuses is not None and status not in kind_config.allowed_statuses:
            if (
                kind_config.deprecated_statuses is not None
                and status in kind_config.deprecated_statuses
            ):
                raise ValueError(
                    f"Status '{status}' is deprecated for kind '{kind}'. "
                    f"Use one of: {kind_config.allowed_statuses}"
                )
            raise ValueError(
                f"Status '{status}' is not allowed for kind '{kind}'. "
                f"Allowed: {kind_config.allowed_statuses}"
            )

        # A custom field key may not shadow a core attribute, and may not
        # differ from a declared one only in spelling. Checked HERE rather
        # than in the CLI because a gate that lives only in the CLI is
        # bypassed by every other writer of the store.
        # (history: INV-varil, INV-linan)
        for custom_key in (fields or {}):
            check_field_key(
                custom_key,
                declared=(kind_config.fields_schema or {}),
                force=force_field_key,
            )

        # Validate required fields from fields_schema at creation time
        if kind_config.fields_schema:
            provided = fields or {}
            missing = [
                name
                for name, fs in kind_config.fields_schema.items()
                if fs.required and name not in provided
            ]
            if missing:
                raise ValueError(
                    f"Kind '{kind}' requires field(s): {', '.join(missing)}. "
                    f"Use --field {missing[0]}=..."
                )

        by, actor = resolve_actor(self._config.agent_usernames)

        # Check person-only statuses
        if not is_person(by) and status in self._config.person_only_statuses:
            raise PersonAuthorityError(
                f"Status '{status}' requires a person."
            )

        nonce = _make_nonce()
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        data: dict[str, Any] = {
            "kind": kind,
            "title": title,
            "status": status,
            "priority": priority,
            "parent": parent,
            "tags": tags or [],
            "isbefore": isbefore or [],
            "duplicate_of": duplicate_of or [],
            "not_duplicate_of": not_duplicate_of or [],
            "pr_ref": pr_ref,
            "description": description,
            "fields": fields or {},
        }

        # Compute content-hash ID
        item_id = _compute_id(kind_config.prefix, data)

        # Check for existing item with same ID
        item_path = self.item_path(item_id)
        if item_path.exists():
            # Same data → refuse, report existing
            existing_ops = _parse_ops_file(item_path)
            existing_creates = [o for o in existing_ops if o.get("op") == "create"]
            if existing_creates:
                existing_title = existing_creates[0].get("data", {}).get("title", "")
                raise ItemExistsError(
                    f"{item_id} already exists (title: '{existing_title}'). "
                    f"Use 'update' to modify it."
                )
            # Different data but same hash → collision, auto-salt
            item_id = _compute_id(kind_config.prefix, data, salt=nonce)
            item_path = self.item_path(item_id)

        # Compute SimHash
        simhash = _compute_simhash(_item_text_for_simhash(data))

        # Check for similar items
        self._check_similarity(item_id, simhash, data)

        # Compute Lamport clock (placeholder path for new file)
        clock = _compute_lamport_clock(item_path, self._config.lamport_branches)

        # Build and write create op
        op_dict: dict[str, Any] = {
            "op": "create",
            "at": now,
            "by": by,
            "actor": actor,
            "clock": clock,
            "nonce": nonce,
            "data": data,
        }

        serialized = seal_op(item_id, op_dict, self)

        # Write with flock.  Use os.open with explicit mode (0o664) and
        # temporarily clear umask so group-write is preserved for two-user
        # setups where agent and human share the ops directory.
        import stat as stat_mod

        # Create .ops/ directory with group-write + setgid (2775) for
        # two-user sharing.  Must clear umask so mkdir honours mode bits.
        old_umask_dir = os.umask(0)
        try:
            self._ops_dir.mkdir(parents=True, exist_ok=True, mode=0o2775)
        finally:
            os.umask(old_umask_dir)
        # Also repair an existing dir that lacks group-write + setgid
        self._ensure_dir_group_writable(self._ops_dir)
        wr_flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        wr_mode = (
            stat_mod.S_IRUSR | stat_mod.S_IWUSR
            | stat_mod.S_IRGRP | stat_mod.S_IWGRP
            | stat_mod.S_IROTH
        )
        old_umask = os.umask(0)
        try:
            fd = os.open(item_path, wr_flags, wr_mode)
        finally:
            os.umask(old_umask)
        with os.fdopen(fd, "w") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                f.write(serialized)
                f.flush()
                os.fsync(f.fileno())
                # Durability: mirror to the out-of-repo journal inside the
                # flock so no working-tree git op can lose this create op.
                journal.mirror_op(item_path, serialized, self._config.state_dir)
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)

        return item_id

    # -----------------------------------------------------------------------
    # CRUD: update()
    # -----------------------------------------------------------------------

    def update(
        self,
        item_id: str,
        set_fields: dict[str, Any] | None = None,
        add_fields: dict[str, list[Any]] | None = None,
        remove_fields: dict[str, list[Any]] | None = None,
        force_field_key: bool = False,
    ) -> None:
        """Append an update op to an item.

        Raises:
            ItemNotFoundError: If the item doesn't exist.
            LockedFieldError: If an agent tries to modify a locked field.
            CorruptFileError: If the ops file is corrupt.
        """
        item_id = self._resolve_id(item_id)
        item_path = self.item_path(item_id)

        if not item_path.exists():
            raise ItemNotFoundError(f"Item not found: {item_id}")

        by, actor = resolve_actor(self._config.agent_usernames)

        # Check person-only statuses
        if not is_person(by) and set_fields:
            new_status = set_fields.get("status")
            if new_status and new_status in self._config.person_only_statuses:
                raise PersonAuthorityError(
                    f"Status '{new_status}' requires a person."
                )

        # Check per-kind allowed_statuses (reject deprecated with helpful message)
        if set_fields and "status" in set_fields:
            ops = _parse_ops_file(item_path)
            compiled = compile_ops(ops, item_id, gate=self.gate)
            kind_config = self._config.kinds.get(compiled.kind)
            if kind_config and kind_config.allowed_statuses is not None:
                new_status = set_fields["status"]
                if new_status not in kind_config.allowed_statuses:
                    if (
                        kind_config.deprecated_statuses is not None
                        and new_status in kind_config.deprecated_statuses
                    ):
                        raise ValueError(
                            f"Status '{new_status}' is deprecated for kind "
                            f"'{compiled.kind}'. "
                            f"Use one of: {kind_config.allowed_statuses}"
                        )
                    raise ValueError(
                        f"Status '{new_status}' is not allowed for kind "
                        f"'{compiled.kind}'. "
                        f"Allowed: {kind_config.allowed_statuses}"
                    )

        # Validate field names
        all_dicts = [
            (set_fields, "set"),
            (add_fields, "add"),
            (remove_fields, "remove"),
        ]
        for field_dict, label in all_dicts:
            if field_dict:
                for key in field_dict:
                    if key not in _UPDATABLE_FIELDS:
                        raise ValueError(
                            f"Unknown field '{key}' in {label}. "
                            f"Valid fields: {', '.join(sorted(_UPDATABLE_FIELDS))}"
                        )

        # The loop above validates the TOP-LEVEL keys and never looks inside
        # ``set_fields["fields"]`` -- which is exactly where a custom key goes,
        # so without this check a ``fields.status`` can be written that
        # disagrees with the top-level ``status`` (history: INV-linan).
        # A REMOVAL (``--remove-field status`` -> value None) must never be
        # refused: deleting an offending key is the remedy, and a gate that
        # blocked it would leave already-broken items stuck in their broken
        # state. Only keys being WRITTEN are checked.
        # The nested dict is bound to a local before it is iterated: mypy
        # cannot narrow `field_dict["fields"]` from an `isinstance` test on
        # `field_dict.get("fields")`, because those are two expressions.
        custom_keys: list[str] = []
        for field_dict, _label in all_dicts:
            if not field_dict:
                continue
            nested = field_dict.get("fields")
            if not isinstance(nested, dict):
                continue
            custom_keys.extend(k for k, v in nested.items() if v is not None)
        if custom_keys:
            kind_for_fields = compile_ops(
                _parse_ops_file(item_path), item_id, gate=self.gate,
            ).kind
            kind_config_for_fields = self._config.kinds.get(kind_for_fields)
            declared = (
                (kind_config_for_fields.fields_schema or {})
                if kind_config_for_fields
                else {}
            )
            for custom_key in custom_keys:
                check_field_key(
                    custom_key, declared=declared, force=force_field_key,
                )

        # Check locked fields
        if not is_person(by):
            ops = _parse_ops_file(item_path)
            compiled = compile_ops(ops, item_id, gate=self.gate)
            all_fields_touched: set[str] = set()
            if set_fields:
                all_fields_touched.update(set_fields.keys())
                if "fields" in set_fields and isinstance(set_fields["fields"], dict):
                    all_fields_touched.update(
                        f"fields.{k}" for k in set_fields["fields"]
                    )
            if add_fields:
                all_fields_touched.update(add_fields.keys())
            if remove_fields:
                all_fields_touched.update(remove_fields.keys())

            locked = compiled.locked_fields
            # Cross-branch lock check
            locked = locked | self._cross_branch_locked_fields(item_path, item_id)
            for field_name in all_fields_touched:
                if field_name in locked:
                    raise LockedFieldError(
                        f"Field '{field_name}' on {item_id} is locked. "
                        f"Ask a person to unlock it."
                    )

        nonce = _make_nonce()
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        op_dict: dict[str, Any] = {
            "op": "update",
            "at": now,
            "by": by,
            "actor": actor,
            "clock": 0,  # placeholder
            "nonce": nonce,
            "set": set_fields or {},
        }
        if add_fields:
            op_dict["add"] = add_fields
        if remove_fields:
            op_dict["remove"] = remove_fields

        self._append_op(item_path, op_dict)

    # -----------------------------------------------------------------------
    # CRUD: discuss()
    # -----------------------------------------------------------------------

    def discuss(
        self,
        item_id: str,
        message: str,
        clear: bool = False,
        summarize: bool = False,
    ) -> None:
        """Append a discussion op to an item.

        Args:
            item_id: Item ID or prefix.
            message: Discussion message (ignored if clear=True).
            clear: If True, append a discuss_clear op (person-authority only).
            summarize: If True, append a discuss_summarize op.

        Raises:
            ItemNotFoundError: If item doesn't exist.
            PersonAuthorityError: If agent tries discuss_clear.
            LockedFieldError: If discussion is locked for agent.
            DiscussionRateLimitError: If daily rate limit exceeded.
        """
        item_id = self._resolve_id(item_id)
        item_path = self.item_path(item_id)

        if not item_path.exists():
            raise ItemNotFoundError(f"Item not found: {item_id}")

        by, actor = resolve_actor(self._config.agent_usernames)

        if clear:
            if not is_person(by):
                raise PersonAuthorityError(
                    "discuss_clear requires a person"
                )
            op_dict: dict[str, Any] = {
                "op": "discuss_clear",
                "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "by": by,
                "actor": actor,
                "clock": 0,
                "nonce": _make_nonce(),
            }
            self._append_op(item_path, op_dict)
            return

        # Check locked discussion field for agents
        if not is_person(by):
            ops = _parse_ops_file(item_path)
            compiled = compile_ops(ops, item_id, gate=self.gate)
            locked = compiled.locked_fields | self._cross_branch_locked_fields(item_path, item_id)
            if "discussion" in locked:
                raise LockedFieldError(
                    f"Discussion on {item_id} is locked. "
                    f"Ask a person to unlock it."
                )

            # Check rate limit
            self._check_discussion_rate_limit(item_path, item_id)

        # Emit soft cap warning
        ops = _parse_ops_file(item_path)
        compiled = compile_ops(ops, item_id, gate=self.gate)
        if len(compiled.discussion) >= _DISCUSSION_SOFT_CAP:
            warnings.warn(
                f"Discussion on {item_id} has {len(compiled.discussion)} entries "
                f"(soft cap: {_DISCUSSION_SOFT_CAP}). Consider using --summarize.",
                stacklevel=2,
            )

        nonce = _make_nonce()
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        if summarize:
            op_dict = {
                "op": "discuss_summarize",
                "at": now,
                "by": by,
                "actor": actor,
                "clock": 0,
                "nonce": nonce,
                "message": message,
            }
        else:
            op_dict = {
                "op": "discuss",
                "at": now,
                "by": by,
                "actor": actor,
                "clock": 0,
                "nonce": nonce,
                "message": message,
            }

        self._append_op(item_path, op_dict)

    # -----------------------------------------------------------------------
    # Edit mode + message ops (history: WI-zonur)
    # -----------------------------------------------------------------------

    def edit_mode_on(self, ttl_seconds: int = 1800, cap_max: int = 500) -> None:
        """Open an edit-mode window. Reserved to a person.

        The window is half-open, `[start, start+ttl)`. ttl_seconds defaults
        to 30 min and may be 1 s to 60 min; cap_max (delete-msg +
        edit-msg-text ops allowed in the window) defaults to 500, the maximum.

        Raises:
            PersonAuthorityError: If called by an agent.
            ValueError: If ttl_seconds or cap_max out of accepted range.
        """
        if ttl_seconds < 1 or ttl_seconds > 3600:
            raise ValueError("ttl_seconds must be in [1, 3600]")
        if cap_max < 1 or cap_max > 500:
            raise ValueError("cap_max must be in [1, 500]")
        by, actor = resolve_actor(self._config.agent_usernames)
        if not is_person(by):
            raise PersonAuthorityError("edit-mode-on requires a person")
        op_dict: dict[str, Any] = {
            "op": "edit-mode-on",
            # microsecond precision keeps adjacent global-log ops well-ordered
            "at": datetime.datetime.now(datetime.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S.%fZ",
            ),
            "by": by,
            "actor": actor,
            "clock": 0,
            "nonce": _make_nonce(),
            "ttl_seconds": ttl_seconds,
            "cap_max": cap_max,
        }
        self._append_global_op(op_dict)

    def edit_mode_off(self) -> None:
        """Close any open edit-mode window early. Reserved to a person.

        Idempotent — writing edit-mode-off when no window is open is harmless
        (the compile pass simply ignores terminator ops with no open window).

        Raises:
            PersonAuthorityError: If called by an agent.
        """
        by, actor = resolve_actor(self._config.agent_usernames)
        if not is_person(by):
            raise PersonAuthorityError("edit-mode-off requires a person")
        op_dict: dict[str, Any] = {
            "op": "edit-mode-off",
            "at": datetime.datetime.now(datetime.timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S.%fZ",
            ),
            "by": by,
            "actor": actor,
            "clock": 0,
            "nonce": _make_nonce(),
        }
        self._append_global_op(op_dict)

    def edit_mode_status(self) -> dict[str, Any]:
        """Return the current edit-mode window state.

        Result dict keys:
        - on: True if a window is open at current wall-clock
        - remaining_s: int seconds until the window closes (0 if off)
        - ttl_seconds: window's full ttl
        - cap_max: window's cap
        - ops_used: total delete-msg + edit-msg-text ops issued in this window
          across all items (uncapped undeletes excluded)

        `tracker edit-mode status` prints this and is not person-gated. A
        message op attempted with no window open raises
        EditModeNotActiveError, so a caller that skips the status check
        still gets a clear refusal.
        """
        ops = self._read_edit_mode_ops()
        now = datetime.datetime.now(datetime.timezone.utc)
        open_start: datetime.datetime | None = None
        open_end: datetime.datetime | None = None
        open_cap = 0
        open_ttl = 0
        for op in sorted(ops, key=_op_sort_key):
            if not is_person(op.get("by")):
                continue
            op_type = op.get("op")
            at = _parse_iso_timestamp(op.get("at", ""))
            if at is None:
                continue  # pragma: no cover — malformed timestamp
            if op_type == "edit-mode-on":
                ttl = int(op.get("ttl_seconds", 1800))
                open_start = at
                open_end = at + datetime.timedelta(seconds=ttl)
                open_cap = int(op.get("cap_max", 500))
                open_ttl = ttl
            elif op_type == "edit-mode-off":
                open_start = open_end = None
                open_cap = 0
                open_ttl = 0
        # Auto-expire if past end
        if open_end is not None and now >= open_end:
            open_start = open_end = None
            open_cap = 0
            open_ttl = 0
        if open_end is None or open_start is None:
            return {
                "on": False,
                "remaining_s": 0,
                "ttl_seconds": 0,
                "cap_max": 0,
                "ops_used": 0,
            }
        remaining = int((open_end - now).total_seconds())
        # Count message-mutation ops issued inside this window across all items.
        ops_used = 0
        for path in self._list_item_files():
            try:
                item_ops = _parse_ops_file(path)
            except (CorruptFileError, OSError):  # pragma: no cover — defensive
                continue
            for op in item_ops:
                if op.get("op") not in ("delete-msg", "edit-msg-text"):
                    continue
                at = _parse_iso_timestamp(op.get("at", ""))
                if at is None:
                    continue  # pragma: no cover — malformed timestamp
                if open_start <= at < open_end:
                    ops_used += 1
        return {
            "on": True,
            "remaining_s": max(0, remaining),
            "ttl_seconds": open_ttl,
            "cap_max": open_cap,
            "ops_used": ops_used,
        }

    def delete_msg(self, item_id: str, target_nonce: str, reason: str) -> None:
        """Tombstone a discussion message by its nonce. Edit-mode must be active.

        Reason is required and capped at 100 chars.

        Raises:
            ItemNotFoundError: If item doesn't exist.
            ValueError: If reason is empty / >100 chars, or target_nonce isn't
                a 4-char hex string.
            EditModeNotActiveError: If no edit-mode window is currently open.
        """
        self._write_msg_op(
            op_type="delete-msg",
            item_id=item_id,
            target_nonce=target_nonce,
            reason=reason,
        )

    def undelete_msg(self, item_id: str, target_nonce: str, reason: str) -> None:
        """Restore a tombstoned discussion message. Edit-mode must be active.

        Uncapped — undeletes do not consume the window's cap.

        Raises:
            ItemNotFoundError: If item doesn't exist.
            ValueError: If reason is empty / >100 chars, or target_nonce isn't
                a 4-char hex string.
            EditModeNotActiveError: If no edit-mode window is currently open.
        """
        self._write_msg_op(
            op_type="undelete-msg",
            item_id=item_id,
            target_nonce=target_nonce,
            reason=reason,
        )

    def edit_msg_text(
        self, item_id: str, target_nonce: str, new_text: str, reason: str,
    ) -> None:
        """Replace the text of a discussion message. Edit-mode must be active.

        Rejects if the target is currently tombstoned (undelete it first).
        Preserves the target's nonce; latest text
        wins on the rendering side.

        Raises:
            ItemNotFoundError: If item doesn't exist.
            ValueError: If reason is empty/>100 chars, target_nonce malformed,
                target is currently tombstoned, or target message doesn't
                exist on the item.
            EditModeNotActiveError: If no edit-mode window is currently open.
        """
        self._write_msg_op(
            op_type="edit-msg-text",
            item_id=item_id,
            target_nonce=target_nonce,
            reason=reason,
            new_text=new_text,
        )

    def _write_msg_op(
        self,
        *,
        op_type: str,
        item_id: str,
        target_nonce: str,
        reason: str,
        new_text: str | None = None,
    ) -> None:
        """Internal: validate + write a delete-msg/undelete-msg/edit-msg-text op."""
        if not reason or len(reason) > 100:
            raise ValueError("reason is required and must be 1-100 chars")
        if not _NONCE_RE.fullmatch(target_nonce):
            raise ValueError(
                f"target_nonce must be 4 lowercase hex chars, got {target_nonce!r}"
            )

        item_id = self._resolve_id(item_id)
        item_path = self.item_path(item_id)
        if not item_path.exists():  # pragma: no cover — _resolve_id raises ItemNotFoundError first
            raise ItemNotFoundError(f"Item not found: {item_id}")

        # Implicit edit-mode check: the error tells the caller (agent or
        # human) that no window is open and how a human opens one.
        status = self.edit_mode_status()
        if not status["on"]:
            raise EditModeNotActiveError(
                "Edit-mode is not active. This op cannot be applied. "
                '(A person can run "htrac edit-mode on" to enable.)'
            )

        # Read current state to validate target message and tombstone status.
        compiled = compile_ops(
            _parse_ops_file(item_path), item_id, gate=self.gate,
            local_ops=self._read_edit_mode_ops(),
        )
        target_entry: DiscussionEntry | None = next(
            (d for d in compiled.discussion if d.nonce == target_nonce),
            None,
        )
        if target_entry is None:
            raise ValueError(
                f"No discussion message with nonce {target_nonce!r} on {item_id}"
            )
        if op_type == "edit-msg-text" and target_entry.is_tombstoned:
            raise ValueError(
                f"Message {target_nonce!r} is tombstoned; "
                "run undelete-msg first before editing"
            )

        by, actor = resolve_actor(self._config.agent_usernames)
        # Microsecond precision matches edit-mode-on/off precision so windows
        # bound the message ops correctly when they fall in the same wall-clock
        # second (common in bulk-edit flows).
        now_iso = datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S.%fZ",
        )
        op_dict: dict[str, Any] = {
            "op": op_type,
            "at": now_iso,
            "by": by,
            "actor": actor,
            "clock": 0,
            "nonce": _make_nonce(),
            "item": item_id,
            "target_nonce": target_nonce,
            "reason": reason,
        }
        if op_type == "edit-msg-text":
            # Canonical order: item, target_nonce, new_text, reason
            op_dict = {
                "op": op_type,
                "at": now_iso,
                "by": by,
                "actor": actor,
                "clock": 0,
                "nonce": op_dict["nonce"],
                "item": item_id,
                "target_nonce": target_nonce,
                "new_text": new_text or "",
                "reason": reason,
            }
        self._append_op(item_path, op_dict)

    def _append_global_op(self, op_dict: dict[str, Any]) -> None:
        """Append an op to the global edit-mode log (WI-zonur).

        Lighter than `_append_op` — no per-item Lamport clock, no freeze
        check, no item-level locks. The log is single-writer-friendly enough
        that we rely on flock for atomicity.

        Ensures the `.edit-mode/` subdir exists so the log file can be
        created; that file's owner uid is what the OS-perm gate checks at
        read time.
        """
        self._ensure_dir_group_writable(self._ops_dir)
        self._ensure_edit_mode_dir()
        log_path = self.edit_mode_log_path()
        stamp_principal(op_dict, self._config.acts_for)
        op_text = _serialize_op(op_dict) + "\n"
        # Open in append mode with O_CREAT so the file is created if absent.
        fd = os.open(
            log_path,
            os.O_WRONLY | os.O_CREAT | os.O_APPEND,
            0o664,
        )
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                os.write(fd, op_text.encode("utf-8"))
                os.fsync(fd)
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    # -----------------------------------------------------------------------
    # CRUD: lock() / unlock()
    # -----------------------------------------------------------------------

    def lock(self, item_id: str, field_names: list[str]) -> None:
        """Lock fields on an item. Reserved to a person.

        Raises:
            PersonAuthorityError: If called by an agent.
            ItemNotFoundError: If item doesn't exist.
        """
        item_id = self._resolve_id(item_id)
        item_path = self.item_path(item_id)

        if not item_path.exists():
            raise ItemNotFoundError(f"Item not found: {item_id}")

        by, actor = resolve_actor(self._config.agent_usernames)
        if not is_person(by):
            raise PersonAuthorityError("lock requires a person")

        for f in field_names:
            normalized = f.lower()
            if normalized not in _LOCKABLE_FIELDS and not normalized.startswith("fields."):
                raise ValueError(
                    f"Unknown field '{f}'. Lockable fields: "
                    f"{', '.join(sorted(_LOCKABLE_FIELDS))}, fields.<custom>"
                )

        op_dict: dict[str, Any] = {
            "op": "lock",
            "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "by": by,
            "actor": actor,
            "clock": 0,
            "nonce": _make_nonce(),
            "lock": [f.lower() for f in field_names],
        }
        self._append_op(item_path, op_dict)

    def unlock(self, item_id: str, field_names: list[str]) -> None:
        """Unlock fields on an item. Reserved to a person.

        Raises:
            PersonAuthorityError: If called by an agent.
            ItemNotFoundError: If item doesn't exist.
        """
        item_id = self._resolve_id(item_id)
        item_path = self.item_path(item_id)

        if not item_path.exists():
            raise ItemNotFoundError(f"Item not found: {item_id}")

        by, actor = resolve_actor(self._config.agent_usernames)
        if not is_person(by):
            raise PersonAuthorityError("unlock requires a person")

        for f in field_names:
            normalized = f.lower()
            if normalized not in _LOCKABLE_FIELDS and not normalized.startswith("fields."):
                raise ValueError(
                    f"Unknown field '{f}'. Lockable fields: "
                    f"{', '.join(sorted(_LOCKABLE_FIELDS))}, fields.<custom>"
                )

        op_dict: dict[str, Any] = {
            "op": "unlock",
            "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "by": by,
            "actor": actor,
            "clock": 0,
            "nonce": _make_nonce(),
            "unlock": [f.lower() for f in field_names],
        }
        self._append_op(item_path, op_dict)

    # -----------------------------------------------------------------------
    # CRUD: freeze() / unfreeze()
    # -----------------------------------------------------------------------

    def freeze(self, item_id: str) -> None:
        """Freeze an item by creating a sentinel file. Reserved to a person.

        Copies the .ops file to .frozen. The sentinel blocks agent writes
        in _append_op(). The human can still modify the item.

        Raises:
            PersonAuthorityError: If called by an agent.
            ItemNotFoundError: If item doesn't exist.
            ValueError: If item is already frozen.
        """
        item_id = self._resolve_id(item_id)
        item_path = self.item_path(item_id)
        if not item_path.exists():
            raise ItemNotFoundError(f"Item not found: {item_id}")

        by, actor = resolve_actor(self._config.agent_usernames)
        if not is_person(by):
            raise PersonAuthorityError("freeze requires a person")

        fp = self.frozen_path(item_id)
        if fp.exists():
            raise ValueError(f"Item {item_id} is already frozen")

        import shutil
        shutil.copy2(item_path, fp)
        os.chmod(fp, 0o444)

    def unfreeze(self, item_id: str) -> None:
        """Remove the freeze sentinel file. Reserved to a person.

        Raises:
            PersonAuthorityError: If called by an agent.
            ItemNotFoundError: If item doesn't exist.
            ValueError: If item is not frozen.
        """
        item_id = self._resolve_id(item_id)
        item_path = self.item_path(item_id)
        if not item_path.exists():
            raise ItemNotFoundError(f"Item not found: {item_id}")

        by, actor = resolve_actor(self._config.agent_usernames)
        if not is_person(by):
            raise PersonAuthorityError("unfreeze requires a person")

        fp = self.frozen_path(item_id)
        if not fp.exists():
            raise ValueError(f"Item {item_id} is not frozen")

        fp.unlink()

    # -----------------------------------------------------------------------
    # Freeze drift detection
    # -----------------------------------------------------------------------

    def drift_check(self, item_id: str) -> bool | None:
        """Compare .ops against .frozen sentinel for drift detection.

        Returns True if the item has been modified since freeze, False if
        identical, or None if the item is not frozen.
        """
        item_id = self._resolve_id(item_id)
        fp = self.frozen_path(item_id)
        if not fp.exists():
            return None
        ip = self.item_path(item_id)
        if not ip.exists():
            return None
        return ip.read_bytes() != fp.read_bytes()

    def repair_drift(self, item_id: str) -> None:
        """Restore the .ops file from the .frozen sentinel.

        The sentinel is authoritative — repair means reverting the ops
        file to the approved frozen state. Reserved to a person.

        Raises:
            PersonAuthorityError: If called by an agent.
            ValueError: If item is not frozen.
        """
        item_id = self._resolve_id(item_id)
        fp = self.frozen_path(item_id)
        if not fp.exists():
            raise ValueError(f"Item {item_id} is not frozen")

        by, actor = resolve_actor(self._config.agent_usernames)
        if not is_person(by):
            raise PersonAuthorityError("repair-drift requires a person")

        import stat
        import tempfile
        ip = self.item_path(item_id)
        # Write to temp file then rename — avoids needing write permission on
        # the .ops file itself (which may be owned by a different user in a
        # two-user setup). rename() only needs write permission on the directory.
        fd, tmp = tempfile.mkstemp(dir=ip.parent, prefix=".repair-")
        closed = False
        try:
            with open(fp, "rb") as src:
                os.write(fd, src.read())
            os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP
                      | stat.S_IWGRP | stat.S_IROTH)  # 0o664
            os.close(fd)
            closed = True
            os.rename(tmp, ip)
        except BaseException:
            if not closed:
                os.close(fd)
            Path(tmp).unlink(missing_ok=True)
            raise

    # -----------------------------------------------------------------------
    # Internal: _append_op
    # -----------------------------------------------------------------------

    @staticmethod
    def _ensure_dir_group_writable(dir_path: Path) -> None:
        """Ensure the directory has group-write + setgid for two-user sharing.

        Only succeeds when the current user owns the directory.  Silently
        returns when permissions are already correct, the directory doesn't
        exist, or we're not the owner (non-owners will hit the PermissionError
        path instead).
        """
        import stat

        try:
            st = dir_path.stat()
        except OSError:
            return
        needed = stat.S_IWGRP | stat.S_ISGID
        if (st.st_mode & needed) == needed:
            return
        if st.st_uid != os.getuid():
            return
        try:
            target = st.st_mode | stat.S_IWGRP | stat.S_IXGRP | stat.S_ISGID
            os.chmod(dir_path, target)
        except OSError:
            pass

    @staticmethod
    def _take_ownership_via_tmp(filepath: Path, mode: int) -> None:
        """Atomic rename-via-sibling-tmpfile to take ownership of an ops file.

        In a two-user setup, the other user may own the file with 0o644
        and no group-write, which blocks direct append. Write a copy to a
        temp file in the SAME directory as the target, then ``os.rename``
        it over the target atomically. The new file is owned by the
        current user with the requested mode.

        Same-directory temp + atomic rename is load-bearing, not
        incidental. A temp file in ``/tmp`` (``mkstemp()``'s default),
        moved with ``shutil.move``, degrades to a cross-filesystem
        copy+delete when ``/tmp`` is a separate tmpfs; that leaves a
        window where the target dentry is absent or carries
        umask-respecting perms, and live-update readers (notably the TUI's
        inotify watcher, running as the other user) crash on it with
        EACCES. Keeping the temp in the target's own directory forces
        ``os.rename`` to the single-syscall atomic replace path — readers
        see either the old inode or the new inode, never an intermediate
        state.
        """
        import tempfile

        # Proactively repair directory permissions if we own the dir
        Store._ensure_dir_group_writable(filepath.parent)

        fd, tmp_str = tempfile.mkstemp(
            suffix=".ops", prefix=".htrac_", dir=str(filepath.parent),
        )
        tmp = Path(tmp_str)
        closed = False
        try:
            with open(filepath, "rb") as src:
                os.write(fd, src.read())
            os.fchmod(fd, mode)
            os.close(fd)
            closed = True
            try:
                os.rename(tmp, filepath)
            except PermissionError:
                tmp.unlink(missing_ok=True)
                raise PermissionError(
                    13,
                    f"Cannot take ownership of {filepath.name}: the .ops/ "
                    f"directory lacks group-write permission and is owned by "
                    f"uid {filepath.parent.stat().st_uid}. The directory owner "
                    f"must run any tracker command first to trigger automatic "
                    f"permission repair, or manually run: "
                    f"chmod g+ws '{filepath.parent}'",
                ) from None
        except BaseException:
            if not closed:
                os.close(fd)
            tmp.unlink(missing_ok=True)
            raise

    def _append_op(self, filepath: Path, op_dict: dict[str, Any]) -> None:
        """Append an op to a file with flock and Lamport clock.

        Pre-write validation: refuses to append to items whose op log can't
        compile (e.g. missing create op, corrupt YAML). The item is frozen
        until a human inspects the ops file. This check is done before the
        flock to avoid holding the lock during compilation (TOCTOU is
        acceptable — a corrupt file won't spontaneously heal).

        The critical section: acquire lock → compute clock → serialize → write → fsync → release.
        """
        # Proactively repair directory permissions for two-user setups.
        # If the current user owns the .ops/ dir, this adds g+w + setgid.
        self._ensure_dir_group_writable(filepath.parent)

        # Pre-write validation: refuse to append to uncompilable items
        if filepath.exists():
            existing_ops = _parse_ops_file(filepath)
            if existing_ops:
                item_id = filepath.stem.lstrip(".")
                try:
                    compile_ops(existing_ops, item_id, gate=self.gate)
                except CorruptFileError:
                    raise CorruptFileError(
                        f"{filepath.name}: item is uncompilable (frozen). "
                        f"A person must inspect the ops file before further writes."
                    ) from None

        # Check freeze sentinel — block agent writes to frozen items
        if filepath.exists():
            item_id = filepath.stem.lstrip(".")
            sentinel = self.frozen_path(item_id)
            if sentinel.exists():
                by = op_dict.get("by", "")
                if not is_person(by):
                    raise FrozenItemError(
                        f"Item {item_id} is frozen. "
                        f"Ask a person to unfreeze it."
                    )

        # Open with explicit mode (0o664 = rw-rw-r--) so both human and
        # agent users can append in a two-user setup.  Plain open("a")
        # respects umask, which typically strips group-write (0o022).
        # Temporarily clear the umask so os.open honours our mode bits.
        import stat

        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        mode = stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IWGRP | stat.S_IROTH
        old_umask = os.umask(0)
        try:
            try:
                fd = os.open(filepath, flags, mode)
            except PermissionError:
                self._take_ownership_via_tmp(filepath, mode)
                fd = os.open(filepath, flags, mode)
        finally:
            os.umask(old_umask)
        with os.fdopen(fd, "a") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                # For existing files opened by the owner, ensure g+w is
                # set even if the file was created without it.  Non-owners
                # cannot fchmod, so tolerate OSError silently.
                st_mode = os.fstat(f.fileno()).st_mode
                if not (st_mode & stat.S_IWGRP):
                    try:
                        os.fchmod(f.fileno(), st_mode | stat.S_IWGRP)
                    except OSError:
                        pass  # non-owner — can't chmod, but can still append if g+w

                clock = _compute_lamport_clock(filepath, self._config.lamport_branches)
                op_dict["clock"] = clock
                serialized = seal_op(
                    self._id_from_filename(filepath), op_dict, self,
                )
                f.write(serialized)
                f.flush()
                os.fsync(f.fileno())
                # Durability: mirror to the out-of-repo journal inside the
                # flock so no working-tree git op can lose this appended op.
                journal.mirror_op(filepath, serialized, self._config.state_dir)
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)

        # Refresh frozen sentinel after successful human write
        if filepath.exists():
            item_id = filepath.stem.lstrip(".")
            sentinel = self.frozen_path(item_id)
            if sentinel.exists() and is_person(op_dict.get("by")):
                import shutil
                sentinel.unlink()
                shutil.copyfile(filepath, sentinel)
                os.chmod(sentinel, 0o444)

    # -----------------------------------------------------------------------
    # Internal: cross-branch lock check
    # -----------------------------------------------------------------------

    def _cross_branch_locked_fields(self, filepath: Path, item_id: str) -> set[str]:
        """Check locked fields across branches via git cat-file --batch.

        Returns the union of locked_fields from all branches.
        """
        locked: set[str] = set()
        git_dir = _find_git_dir(filepath)
        if git_dir is None:
            return locked

        try:
            rel_path = filepath.relative_to(git_dir.parent)
        except ValueError:
            return locked

        refs = []
        for branch in self._config.lamport_branches:
            refs.append(f"{branch}:{rel_path}")
        refs.append(f"HEAD:{rel_path}")

        if not refs:  # pragma: no cover — always True: HEAD ref added above
            return locked

        try:
            proc = subprocess.Popen(  # nosec B603, B607
                ["git", "cat-file", "--batch"],  # noqa: S607
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(git_dir.parent),
            )
            input_data = "\n".join(refs) + "\n"
            stdout, _ = proc.communicate(input=input_data.encode(), timeout=10)

            pos = 0
            output = stdout
            while pos < len(output):
                nl = output.find(b"\n", pos)
                if nl == -1:
                    break
                header = output[pos:nl].decode(errors="replace")
                pos = nl + 1

                if "missing" in header:
                    continue

                parts = header.split()
                if len(parts) < 3:
                    continue

                try:
                    size = int(parts[-1])
                except ValueError:
                    continue

                if pos + size > len(output):
                    break
                content = output[pos:pos + size]
                pos += size + 1

                ops = _parse_ops_bytes(content)
                if ops:
                    try:
                        compiled = compile_ops(ops, item_id, gate=self.gate)
                        locked |= compiled.locked_fields
                    except CorruptFileError:
                        pass

        except (subprocess.TimeoutExpired, OSError):
            pass

        return locked

    # -----------------------------------------------------------------------
    # Internal: similarity check
    # -----------------------------------------------------------------------

    def _check_similarity(
        self, new_id: str, new_simhash: int, new_data: dict[str, Any]
    ) -> None:
        """Check new item SimHash against existing items; warn if similar."""
        for path in self._list_item_files():
            existing_id = self._id_from_filename(path)
            if existing_id == new_id:  # pragma: no cover — defensive: add() checks first
                continue

            try:
                ops = _parse_ops_file(path)
                compile_ops(ops, existing_id, gate=self.gate)
            except CorruptFileError:
                continue

            # Skip if marked as not-duplicate
            if existing_id in new_data.get("not_duplicate_of", []):
                continue

            # Compute SimHash for existing item
            create_ops = [o for o in ops if o.get("op") == "create"]
            if not create_ops:  # pragma: no cover — compile_ops above ensures create exists
                continue
            existing_text = _item_text_for_simhash(create_ops[0].get("data", {}))
            existing_simhash = _compute_simhash(existing_text)

            distance = _hamming_distance(new_simhash, existing_simhash)
            if distance <= _SIMHASH_THRESHOLD:
                warnings.warn(
                    f"{new_id} is similar to existing {existing_id} "
                    f"(SimHash distance: {distance} bits). "
                    f"Creating anyway. Use 'update {new_id} --add-duplicate-of "
                    f"{existing_id}' to mark as duplicate, or 'update {new_id} "
                    f"--add-not-duplicate-of {existing_id}' to suppress.",
                    stacklevel=3,
                )

    # -----------------------------------------------------------------------
    # Internal: discussion rate limit
    # -----------------------------------------------------------------------

    def _check_discussion_rate_limit(self, filepath: Path, item_id: str) -> None:
        """Check discussion rate limit for an item (200k tokens/day)."""
        ops = _parse_ops_file(filepath)
        today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
        tokens_today = 0.0

        for op_dict in ops:
            op_type = op_dict.get("op", "")
            if op_type in ("discuss", "discuss_summarize"):
                op_date = op_dict.get("at", "")[:10]
                if op_date == today:
                    msg = op_dict.get("message", "")
                    tokens_today += len(msg) / _CHARS_PER_TOKEN

        if tokens_today >= _DISCUSSION_DAILY_TOKEN_LIMIT:
            raise DiscussionRateLimitError(
                f"Discussion rate limit reached on {item_id} "
                f"({_DISCUSSION_DAILY_TOKEN_LIMIT:,} tokens today). "
                f"Further discussion deferred until tomorrow, "
                f"or run --summarize to reset."
            )

    # -----------------------------------------------------------------------
    # Prefix matching and aliases
    # -----------------------------------------------------------------------

    def _resolve_id(self, prefix: str) -> str:
        """Resolve an ID prefix or positional alias to a full item ID.

        Accepts:
        - Full ID: returned as-is if it exists
        - Prefix with kind: e.g. "INV-lus" matches "INV-lusab-..."
        - Prefix without kind: e.g. "lus" matches across all kinds
        - Positional alias: ":1" refers to first item from last list output

        Raises:
            ItemNotFoundError: If no items match.
            AmbiguousPrefixError: If multiple items match.
        """
        # Positional alias
        if prefix.startswith(":"):
            try:
                idx = int(prefix[1:]) - 1
            except ValueError:
                raise ItemNotFoundError(f"Invalid positional alias: {prefix}") from None
            if 0 <= idx < len(self._last_list):
                return self._last_list[idx]
            raise ItemNotFoundError(
                f"Positional alias {prefix} out of range "
                f"(last list had {len(self._last_list)} items)"
            )

        # Check for exact match first
        exact_path = self.item_path(prefix)
        if exact_path.exists():
            return prefix

        # Prefix match
        candidates: list[tuple[str, str]] = []
        for path in self._list_item_files():
            item_id = self._id_from_filename(path)
            if item_id.startswith(prefix) or (
                "-" not in prefix and any(
                    part.startswith(prefix)
                    for part in item_id.split("-", 1)[1:]
                )
            ):
                # Get title for error message
                try:
                    ops = _parse_ops_file(path)
                    creates = [o for o in ops if o.get("op") == "create"]
                    title = creates[0].get("data", {}).get("title", "") if creates else ""
                except CorruptFileError:
                    title = ""
                candidates.append((item_id, title))

        if len(candidates) == 1:
            return candidates[0][0]
        elif len(candidates) > 1:
            raise AmbiguousPrefixError(prefix, candidates)
        else:
            raise ItemNotFoundError(f"No items match prefix: {prefix}")

    # -----------------------------------------------------------------------
    # Queries: ready, list_items, children, ancestors
    # -----------------------------------------------------------------------

    def list_items(
        self,
        status: str | list[str] | None = None,
        kind: str | None = None,
        tag: str | None = None,
        cache: Any | None = None,
    ) -> list[CompiledItem]:
        """List all items, optionally filtered and sorted.

        Sorted by (priority, created_at); isbefore links do not affect the
        order. Updates the positional alias stash.

        Args:
            status: Single status string or list of statuses to filter by.
            cache: Optional Cache instance. If provided, uses cached compiled
                items when source files haven't changed (write-through on miss).
        """
        items = self._compile_all_cached(cache) if cache is not None else self._compile_all()

        # Apply filters
        if status is not None:
            if isinstance(status, list):
                status_set = set(status)
                items = [i for i in items if i.status in status_set]
            else:
                items = [i for i in items if i.status == status]
        if kind is not None:
            items = [i for i in items if i.kind == kind]
        if tag is not None:
            items = [i for i in items if tag in i.tags]

        # Sort by (priority, created_at); no topological ordering by isbefore.
        items.sort(key=lambda i: (i.priority, i.created_at))

        # Update positional alias stash
        self._last_list = [i.id for i in items]

        return items

    def ready(self, cache: Any | None = None) -> list[CompiledItem]:
        """Return items that are actionable and unblocked.

        An item is ready if:
        - Its status is in blocking_statuses
        - No unresolved item X has X.isbefore containing this item's ID
          (i.e., no unresolved predecessors block it)
        - It has no non-empty duplicate_of
        - It has no cross_tier_conflict

        Isbefore semantics: X.isbefore = [Y] means "X blocks Y — finish X before Y."
        So Y is not ready until X is resolved.

        Sorted by (priority, created_at).

        Args:
            cache: Optional Cache instance for cache-accelerated reads.
        """
        all_items = self._compile_all_cached(cache) if cache is not None else self._compile_all()

        # Build resolved set: items with status in resolved_statuses
        resolved_ids: set[str] = set()
        for item in all_items:
            if item.status in self._config.resolved_statuses:
                resolved_ids.add(item.id)

        # Build blocked set: for each item X with isbefore: [Y, Z, ...],
        # Y and Z are blocked if X is not resolved.
        blocked_ids: set[str] = set()
        for item in all_items:
            if item.id not in resolved_ids:
                for target_id in item.isbefore:
                    blocked_ids.add(target_id)

        blocking_set = set(self._config.blocking_statuses)
        ready_items: list[CompiledItem] = []

        for item in all_items:
            # Must be in blocking status
            if item.status not in blocking_set:
                continue

            # Must not be a duplicate
            if item.duplicate_of:
                continue

            # Must not have cross-tier conflict
            if item.cross_tier_conflict:
                continue

            # Must not be blocked by an unresolved predecessor
            if item.id in blocked_ids:
                continue

            ready_items.append(item)

        ready_items.sort(key=lambda i: (i.priority, i.created_at))

        # Update positional alias stash
        self._last_list = [i.id for i in ready_items]

        return ready_items

    def children(self, item_id: str) -> list[CompiledItem]:
        """Return direct children of the given item."""
        item_id = self._resolve_id(item_id)
        all_items = self._compile_all()
        return [i for i in all_items if i.parent == item_id]

    def ancestors(self, item_id: str) -> list[CompiledItem]:
        """Return all ancestors of the given item (parent chain to root)."""
        item_id = self._resolve_id(item_id)
        all_items = self._compile_all()
        item_map = {i.id: i for i in all_items}

        result: list[CompiledItem] = []
        current_id = item_id

        # Walk up the parent chain
        visited: set[str] = set()
        while current_id in item_map:
            item = item_map[current_id]
            if item.parent is None or item.parent in visited:
                break
            visited.add(item.parent)
            if item.parent in item_map:
                result.append(item_map[item.parent])
                current_id = item.parent
            else:
                break

        return result

    def get(self, item_id: str) -> CompiledItem:
        """Get a single compiled item by ID or prefix.

        Raises:
            ItemNotFoundError: If item not found.
            AmbiguousPrefixError: If prefix is ambiguous.
        """
        item_id = self._resolve_id(item_id)
        item_path = self.item_path(item_id)
        if not item_path.exists():
            raise ItemNotFoundError(f"Item not found: {item_id}")
        item = compile_ops(
            _parse_ops_file(item_path), item_id, gate=self.gate,
            local_ops=self._read_edit_mode_ops(),
        )
        item.frozen = self.is_frozen(item_id)
        return item

    def _compile_all(self) -> list[CompiledItem]:
        """Compile all items in the store."""
        from . import race_log

        edit_mode_ops = self._read_edit_mode_ops()
        items: list[CompiledItem] = []
        for path in self._list_item_files():
            item_id = self._id_from_filename(path)
            try:
                item = compile_ops(
                    _parse_ops_file(path), item_id, gate=self.gate,
                    local_ops=edit_mode_ops,
                )
                item.frozen = self.is_frozen(item_id)
                items.append(item)
            except CorruptFileError:
                continue
            except OSError as exc:
                race_log.log_compile_suppression(path, exc)
                continue
        return items

    def item_ops(self) -> list[tuple[str, list[dict[str, Any]]]]:
        """Every item's raw op log as ``(item_id, ops)``, for analyses of an item's history.

        Compiled state answers only "what is true now"; ``priority_trend`` replays
        these logs day by day. Unreadable files are skipped as ``_compile_all``
        skips them: a corrupt file silently, any other OSError into the race log.
        """
        from . import race_log

        out: list[tuple[str, list[dict[str, Any]]]] = []
        for path in self._list_item_files():
            try:
                out.append((self._id_from_filename(path), _parse_ops_file(path)))
            except CorruptFileError:
                continue
            except OSError as exc:
                race_log.log_compile_suppression(path, exc)
        return out

    def _compile_all_cached(self, cache: Any) -> list[CompiledItem]:
        """Compile all items, using cache for unchanged files.

        For each ops file on disk:
        - Cache hit (mtime unchanged) → return cached CompiledItem directly
        - Cache miss → parse + compile + upsert into cache (write-through on read)

        Falls back to _compile_all() when an edit-mode log exists: caching keys
        on per-item mtime, which doesn't capture global-log changes — so any
        edit-mode session bypasses the cache.

        Falls back to _compile_all() if cache is None.
        """
        # When the global edit-mode log exists at all, bypass the per-item
        # cache: cached items can't reflect tombstone/edit state derived from
        # a file whose mtime isn't part of the cache key. (history: WI-zonur)
        if self.edit_mode_log_path().exists():
            return self._compile_all()

        from . import race_log

        items: list[CompiledItem] = []
        for path in self._list_item_files():
            item_id = self._id_from_filename(path)
            try:
                cached_item = cache.get_compiled(item_id)
                if cached_item is not None:
                    cached_item.frozen = self.is_frozen(item_id)
                    items.append(cached_item)
                    continue
                # Cache miss — parse, compile, upsert
                ops = _parse_ops_file(path)
                item = compile_ops(ops, item_id, gate=self.gate)
                item.frozen = self.is_frozen(item_id)
                stat = path.stat()
                cache.upsert(item_id, item, stat.st_mtime, stat.st_size)
                items.append(item)
            except CorruptFileError:
                continue
            except OSError as exc:
                race_log.log_compile_suppression(path, exc)
                continue
        return items

    # -----------------------------------------------------------------------
    # isbefore-cycle detection
    # -----------------------------------------------------------------------

    def check_before_cycles(self) -> list[list[str]]:
        """Detect cycles in isbefore links across all items.

        Returns a list of cycles found, where each cycle is a list of item IDs.
        """
        all_items = self._compile_all()

        # Build adjacency: item → items it blocks (via isbefore)
        # If X has isbefore: [Y], then X blocks Y (Y must wait for X)
        # adjacency: X → [Y] means "X must be done before Y"
        blocked_by: dict[str, list[str]] = defaultdict(list)
        for item in all_items:
            for isbefore_id in item.isbefore:
                blocked_by[isbefore_id].append(item.id)

        # DFS cycle detection
        WHITE, GRAY, BLACK = 0, 1, 2
        color: dict[str, int] = defaultdict(int)
        cycles: list[list[str]] = []

        def dfs(node: str, path: list[str]) -> None:
            color[node] = GRAY
            path.append(node)
            for neighbor in blocked_by.get(node, []):
                if color[neighbor] == GRAY:
                    # Found cycle
                    cycle_start = path.index(neighbor)
                    cycles.append(path[cycle_start:] + [neighbor])
                elif color[neighbor] == WHITE:
                    dfs(neighbor, path)
            path.pop()
            color[node] = BLACK

        item_ids = {i.id for i in all_items}
        for item_id in item_ids:
            if color[item_id] == WHITE:
                dfs(item_id, [])

        return cycles
