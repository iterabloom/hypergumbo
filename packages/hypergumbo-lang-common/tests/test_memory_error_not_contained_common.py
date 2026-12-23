# SPDX-License-Identifier: AGPL-3.0-or-later
"""A MemoryError while reading one R file is not contained as that file's failure.

The R analyzer's per-file loop catches ``Exception`` to skip a file it cannot
read or parse; ``MemoryError`` is an ``Exception``, and caught there the run
went on into the same shortage. It now passes through and the run stops
(``cli``: exit 75).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core import memory_headroom
from hypergumbo_lang_common.r_lang import analyze_r_files


def test_a_memory_error_reading_an_r_file_stops_the_analyzer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "a.R").write_text("f <- function() 1\n")
    monkeypatch.setattr(memory_headroom, "MIN_AVAILABLE_MB", 0)
    real = Path.read_bytes

    def _read_bytes(self: Path) -> bytes:
        if self.name == "a.R":
            raise MemoryError("cannot allocate")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", _read_bytes)
    with pytest.raises(MemoryError, match="cannot allocate"):
        analyze_r_files(tmp_path)
