# SPDX-License-Identifier: AGPL-3.0-or-later
"""Bash and SQL give the same output with their passes run in forked
workers as in one process: SQL's arity table merges in file order, and
Bash's repository index is built once, before Pass 2, in this process. The
forked runs here are in this process, so the merges are measured."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_mainstream.bash import BashAnalyzer
from hypergumbo_lang_mainstream.sql import SqlAnalyzer

FIXTURES: dict[type, dict[str, str]] = {
    BashAnalyzer: {
        "lib/common.sh": "#!/bin/bash\nAPI_URL=https://example.invalid\nlog() { echo \"$1\"; }\n",
        "bin/run.sh": "#!/bin/bash\n. ../lib/common.sh\nmain() { log \"$API_URL\"; }\nmain\n",
        "bin/other.sh": "#!/bin/bash\necho \"$HOME\"\n",
    },
    SqlAnalyzer: {
        "db/funcs.sql": "CREATE FUNCTION twice(x int) RETURNS int AS $$ SELECT 2 * x $$ LANGUAGE sql;\n",
        "db/more.sql": "CREATE FUNCTION add(a int, b int DEFAULT 0) RETURNS int "
                       "AS $$ SELECT a + b $$ LANGUAGE sql;\n",
        "db/use.sql": "CREATE VIEW v AS SELECT twice(1), add(1), add(1, 2), twice(1, 2);\n",
    },
}


@pytest.mark.parametrize("cls", list(FIXTURES), ids=lambda c: c.__name__)
def test_forked_passes_give_the_serial_output(
    cls: type, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    for rel, text in FIXTURES[cls].items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setattr(forked_workers, "stats", {"workers": 0, "failed": 0})
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    serial = output_of(cls().analyze(tmp_path))
    assert serial["edges"]
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        assert output_of(cls().analyze(tmp_path)) == serial
    assert forked_workers.stats["workers"] >= 4 and forked_workers.stats["failed"] == 0


def test_bash_builds_its_index_before_pass_2_only_inside_a_run(tmp_path: Path) -> None:
    analyzer = BashAnalyzer()
    assert analyzer.pass2_facts() == () and analyzer._bash_repo_index is None
    analyzer._run_root = tmp_path
    analyzer.pass2_facts()
    assert analyzer._bash_repo_index is not None
    assert analyzer._bash_repo_index[0] == tmp_path


def test_sql_worker_starts_from_an_empty_arity_table() -> None:
    analyzer = SqlAnalyzer()
    analyzer._call_bounds[("a.sql", 1, 0)] = (1, 1)  # type: ignore[assignment]
    table = analyzer.fresh_pass1_state()
    assert table is analyzer._call_bounds == {}
