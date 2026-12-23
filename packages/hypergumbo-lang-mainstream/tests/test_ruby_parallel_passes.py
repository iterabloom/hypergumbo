# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Ruby analyzer shares Pass 1 and the steps after it among forked
workers and gives the serial output; a step that raises in one file is
recorded where a serial run records it: every step's records in file order,
one step after another."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
import hypergumbo_lang_mainstream.ruby as ruby
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_mainstream.ruby import RubyAnalyzer

FILES = {
    "app/models/user.rb": "class User < ApplicationRecord\n  has_many :posts\n"
                          "  before_save :normalize\n  delegate :name, to: :profile\n"
                          "  def normalize; end\nend\n",
    "app/models/post.rb": "class Post < ApplicationRecord\n  belongs_to :user\nend\n",
    "app/services/greeter.rb": "class Greeter\n  def hello(user)\n    user.normalize\n  end\nend\n",
    "lib/tool.rb": "module Tool\n  def self.run\n    Greeter.new.hello(User.new)\n  end\nend\n",
}


def _repo(tmp_path: Path) -> Path:
    for rel, text in FILES.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


def _breaking(real, name):
    def broken(tree, source, rb_file, *rest):
        if rb_file.name == name:
            raise RuntimeError(f"broken {name}")
        return real(tree, source, rb_file, *rest)
    return broken


def test_forked_steps_give_the_serial_output_and_record_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _repo(tmp_path)
    monkeypatch.setattr(ruby, "_extract_activerecord_associations",
                        _breaking(ruby._extract_activerecord_associations, "user.rb"))
    monkeypatch.setattr(ruby, "_extract_ruby_delegates",
                        _breaking(ruby._extract_ruby_delegates, "post.rb"))
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    result = RubyAnalyzer().analyze(repo)
    serial = output_of(result)
    # Every file's associations before any file's delegates, as the serial
    # loops (one per step) recorded them, though post.rb is read first.
    assert [(f["path"], "associations" in f["reason"]) for f in result.run.failed_files] == [
        ("app/models/user.rb", True), ("app/models/post.rb", False),
    ]
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert output_of(RubyAnalyzer().analyze(repo)) == serial
