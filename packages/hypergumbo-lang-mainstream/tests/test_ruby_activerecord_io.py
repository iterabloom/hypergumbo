# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/io_primitives_overlays/ruby-activerecord.yaml
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/inheritance.py
"""Rails model calls reach the database boundaries, end to end (WI-fivor).

``class ApplicationRecord < ActiveRecord::Base``; ``class User <
ApplicationRecord``; ``User.where / find / create``. Two things must hold. The
inheritance linker names the external base by its qualified name
(``ActiveRecord.Base``), not its last segment: stamped ``Base``, every model
call would share its owner ancestry with an ``ActiveJob::Base`` subclass's.
And the default ``ruby-activerecord`` overlay supplies Ruby's database rows:
without it, io-boundaries lists Ruby under ``unsupported_languages``. This
file runs the ruby analyzer, the linkers, finalize and ``io-boundaries`` over
a small Rails tree; ``test_activerecord_overlay`` in core pins the rows
themselves.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hypergumbo_core.cli import main, run_behavior_map

_FILES = {
    "app/models/application_record.rb": (
        "class ApplicationRecord < ActiveRecord::Base\n"
        "  self.abstract_class = true\n"
        "end\n"
    ),
    "app/models/user.rb": "class User < ApplicationRecord\nend\n",
    "app/jobs/sync_job.rb": "class SyncJob < ActiveJob::Base\nend\n",
    "app/services/svc.rb": (
        "class Svc\n"
        "  def run(id)\n"
        "    u = User.find(id)\n"
        "    rows = User.where(active: true)\n"
        "    User.create(name: 'x')\n"
        "    User.delete_all\n"
        "    SyncJob.find(id)\n"
        "  end\n"
        "end\n"
    ),
}


def _repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = tmp_path / "repo"
    for name, text in _FILES.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return repo


def _io(repo: Path, capsys: pytest.CaptureFixture[str], *extra: str) -> dict[str, Any]:
    assert main(["io-boundaries", str(repo), "--format", "json", *extra]) == 0
    return json.loads(capsys.readouterr().out)


def _dsts(report: dict[str, Any], boundary: str) -> set[str]:
    chains = report["boundaries"].get(boundary, {}).get("chains", [])
    # ``ruby:User:0-0:find:external_symbol`` -> ``User:0-0:find``
    return {c["io_edge_dst"].split(":", 1)[1].rsplit(":", 1)[0] for c in chains}


def test_model_calls_are_stamped_with_the_qualified_base(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _repo(tmp_path, monkeypatch)
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    edges = json.loads(out.read_text())["edges"]
    extends = {e["dst"] for e in edges if e["type"] == "extends"}
    assert "ruby:ActiveRecord:0-0:Base:external_symbol" in extends
    assert "ruby:ActiveJob:0-0:Base:external_symbol" in extends
    assert not any(":external:0-0:Base:" in d for d in extends)
    stamps = {
        e["dst"]: (e.get("meta") or {}).get("external_owner_ancestors")
        for e in edges if e["type"] == "calls"
    }
    assert stamps["ruby:User:0-0:find:external_symbol"] == ["ActiveRecord.Base"]
    assert stamps["ruby:SyncJob:0-0:find:external_symbol"] == ["ActiveJob.Base"]


def test_io_boundaries_classifies_the_model_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report = _io(_repo(tmp_path, monkeypatch), capsys)
    assert "ruby" not in report["unsupported_languages"]
    assert _dsts(report, "db_read") == {"User:0-0:find"}
    assert _dsts(report, "db_write") == {"User:0-0:create", "User:0-0:delete_all"}
    # ADR-0049: the lazy Relation is disclosed, not minted as a read.
    assert _dsts(report, "db_compose") == {"User:0-0:where"}
    # Control: ActiveJob::Base's find is not ActiveRecord's.
    for boundary in ("db_read", "db_write", "db_compose"):
        assert "SyncJob:0-0:find" not in _dsts(report, boundary)


def test_control_without_the_default_overlay_ruby_is_unsupported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    report = _io(_repo(tmp_path, monkeypatch), capsys, "--no-default-overlays")
    assert report["unsupported_languages"] == ["ruby"]
    for boundary in ("db_read", "db_write", "db_compose"):
        assert _dsts(report, boundary) == set()
