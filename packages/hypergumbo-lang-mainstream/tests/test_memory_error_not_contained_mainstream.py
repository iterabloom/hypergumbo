# SPDX-License-Identifier: AGPL-3.0-or-later
"""A MemoryError while reading one file is not contained as that file's failure.

The per-file loops of these analyzers catch ``Exception`` to skip a file they
cannot read or parse. ``MemoryError`` is an ``Exception``: caught there, the
next file met the same shortage and the run went on to write a partial map.
Each loop now lets it through, and the run stops (``cli``: exit 75).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core import memory_headroom
from hypergumbo_lang_mainstream.cmake import analyze_cmake_files
from hypergumbo_lang_mainstream.dockerfile import analyze_dockerfiles
from hypergumbo_lang_mainstream.json_config import analyze_json_files
from hypergumbo_lang_mainstream.make import analyze_make_files
from hypergumbo_lang_mainstream.xml_config import analyze_xml_files


@pytest.mark.parametrize("analyze, name, text", [
    (analyze_cmake_files, "CMakeLists.txt", "add_executable(a a.c)\n"),
    (analyze_dockerfiles, "Dockerfile", "FROM scratch\n"),
    (analyze_json_files, "package.json", "{}\n"),
    (analyze_make_files, "Makefile", "all:\n\techo hi\n"),
    (analyze_xml_files, "pom.xml", "<project/>\n"),
], ids=["cmake", "dockerfile", "json", "make", "xml"])
def test_a_memory_error_reading_a_file_stops_the_analyzer(
    analyze, name: str, text: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / name).write_text(text)
    monkeypatch.setattr(memory_headroom, "MIN_AVAILABLE_MB", 0)
    real = Path.read_bytes

    def _read_bytes(self: Path) -> bytes:
        if self.name == name:
            raise MemoryError("cannot allocate")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", _read_bytes)
    with pytest.raises(MemoryError, match="cannot allocate"):
        analyze(tmp_path)
