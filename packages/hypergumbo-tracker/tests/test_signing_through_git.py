# SPDX-License-Identifier: MPL-2.0
"""Threats 1-4 of WI-zolif, end to end through git (ADR-0066).

One repository, two clones. Clone A writes legitimately signed ops and
pushes them. Clone B, as an account that can write the repository but holds
only the keys it holds, writes forged ops straight into the item's ops file,
commits and pushes. Clone A pulls, and under ``signing.mode: enforce``:

1. agent as person: ``by: human`` signed with an agent's key;
2. person as another person: ``actor: bob`` signed with alice's key;
3. agent as another agent: ``actor: other_agent`` signed with
   ``alice_agent``'s key;
4. replay: a genuine signed op of another item copied in verbatim, and a
   genuine op of this item copied with its clock moved;

are each rejected with the reason that names the principal or the payload,
while the legitimately signed ops are applied. Real ``ssh-keygen`` keys
(``test_signing.Keys``) and real git.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from helpers import make_test_config_dict
from test_signing import Keys

from hypergumbo_tracker import signing
from hypergumbo_tracker.store import _parse_ops_file, _serialize_op
from hypergumbo_tracker.trackerset import TrackerSet

_GIT = shutil.which("git") or "git"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [_GIT, "-C", str(repo), *args], check=True, capture_output=True, text=True,
    )


def _signed(item_id: str, op: dict[str, Any], key: signing.SigningKey) -> str:
    """The op's text with its signature, signed as it reads back."""
    scratch = _serialize_op(op)
    back = yaml.safe_load(scratch)[0]
    back["sig"] = signing.sign_op(item_id, back, key)
    return _serialize_op(back)


def _op(kind: str, actor: str, by: str, clock: int, nonce: str, **rest: Any) -> dict[str, Any]:
    return {"op": kind, "at": f"2026-12-14T0{clock}:00:00Z", "by": by,
            "actor": actor, "clock": clock, "nonce": nonce, **rest}


_CREATE_DATA = {"kind": "work_item", "title": "Signed", "status": "todo_hard", "priority": 2}


@pytest.fixture()
def keys(tmp_path_factory: pytest.TempPathFactory) -> Keys:
    return Keys(tmp_path_factory.mktemp("keys"))


@pytest.fixture(autouse=True)
def unprotected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hypergumbo_tracker import protected_config

    monkeypatch.setattr(protected_config, "PROTECTED_ROOT", tmp_path / "absent")


def _clone_a(tmp_path: Path, keys: Keys) -> tuple[Path, Path]:
    """The shared repository and clone A, holding two legitimately signed
    items, pushed."""
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(origin))
    a = tmp_path / "a"
    _git(tmp_path, "clone", "-q", str(origin), str(a))
    for repo in (a,):
        _git(repo, "config", "user.name", "A")
        _git(repo, "config", "user.email", "a@example.com")
    tracker = a / ".agent" / "tracker"
    (tracker / ".ops").mkdir(parents=True)
    (a / ".agent" / "tracker-workspace" / ".ops").mkdir(parents=True)
    (a / ".agent" / "tracker-workspace" / ".ops" / ".keep").write_text("")
    (tracker / "config.yaml").write_text(
        yaml.safe_dump(make_test_config_dict(signing={"mode": "enforce"})),
    )
    (tracker / "allowed_signers").write_text(keys.trust.allowed_signers.read_text())
    (tracker / ".ops" / ".WI-t.ops").write_text(
        _signed("WI-t", _op("create", "alice", "human", 1, "c1", data=_CREATE_DATA), keys.alice)
        + _signed("WI-t", _op("update", "alice_agent", "agent", 2, "u1",
                              set={"priority": 1}), keys.agent)
    )
    (tracker / ".ops" / ".WI-u.ops").write_text(
        _signed("WI-u", _op("create", "alice", "human", 1, "c2", data=_CREATE_DATA), keys.alice)
        + _signed("WI-u", _op("update", "alice", "human", 3, "u2",
                              set={"status": "done"}), keys.alice)
    )
    _git(a, "add", "-A")
    _git(a, "commit", "-q", "-m", "signed ops")
    _git(a, "push", "-q", "origin", "HEAD")
    return origin, a


def test_threats_1_to_4_are_rejected_after_a_pull(
    tmp_path: Path, keys: Keys,
) -> None:
    origin, a = _clone_a(tmp_path, keys)

    # Clone B forges, holding the agent's key and alice's (as a compromised
    # or careless account would); it writes the file, not the CLI.
    b = tmp_path / "b"
    _git(tmp_path, "clone", "-q", str(origin), str(b))
    _git(b, "config", "user.name", "B")
    _git(b, "config", "user.email", "b@example.com")
    ops_file = b / ".agent" / "tracker" / ".ops" / ".WI-t.ops"
    genuine_u = _parse_ops_file(b / ".agent" / "tracker" / ".ops" / ".WI-u.ops")[1]
    genuine_t = _parse_ops_file(ops_file)[1]
    forged = (
        # 1. agent as person
        _signed("WI-t", _op("update", "alice_agent", "human", 4, "t1",
                            set={"status": "done"}), keys.agent)
        # 2. person as another person
        + _signed("WI-t", _op("update", "bob", "human", 5, "t2",
                              set={"priority": 0}), keys.alice)
        # 3. agent as another agent
        + _signed("WI-t", _op("update", "other_agent", "agent", 6, "t3",
                              set={"title": "Changed"}), keys.agent)
        # 4a. a genuine op of another item, copied verbatim
        + _serialize_op(genuine_u)
        # 4b. a genuine op of this item, re-dated to sort after the rest
        + _serialize_op({**genuine_t, "clock": 9, "nonce": "t4b"})
    )
    ops_file.write_text(ops_file.read_text() + forged)
    _git(b, "commit", "-q", "-am", "forged ops")
    _git(b, "push", "-q", "origin", "HEAD")

    _git(a, "pull", "-q", "--ff-only")
    item = TrackerSet(a / ".agent").get("WI-t")

    reasons = {r["nonce"]: r["reason"] for r in item.rejected_ops}
    assert reasons == {
        "t1": "signature does not verify for person:alice_agent",
        "t2": "signature does not verify for person:bob",
        "t3": "signature does not verify for agent:other_agent",
        "u2": "signature does not verify for person:alice",
        "t4b": "signature does not verify for agent:alice_agent",
    }
    # The legitimate ops are applied; none of the forged changes is.
    assert (item.title, item.status, item.priority) == ("Signed", "todo_hard", 1)
    # The other item, untouched by the forger, reads clean.
    assert TrackerSet(a / ".agent").get("WI-u").rejected_ops == []
