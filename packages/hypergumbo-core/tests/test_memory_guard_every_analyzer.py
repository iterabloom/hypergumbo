# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every registered analyzer's file loop calls the memory guard.

The guard (``memory_headroom.check_memory_pressure``) once sat only in
``TreeSitterAnalyzer``'s shared loop, so the analyzers with a loop of their
own (python, js_ts, java, c, go, csharp, kotlin, ruby, php and others) never
called it, and on a repository in those languages the threshold never fired.
It is now called where every loop passes: ``discovery.find_files`` before
each file it yields, ``discovery.within_file_budget`` for the finders that
cannot use it, and ``skipping_failed_file`` before each file's body.

The check is structural: each registered analyzer is run on a one-file
repository of its language with ``HYPERGUMBO_MIN_MEMORY_MB`` beyond any
machine, and must stop with ``MemoryPressureError``. A new analyzer whose
loop reaches neither hook fails here. The file is named after the
taxonomy's first extension for the analyzer's language; an analyzer whose
language has no taxonomy entry needs a row in ``_SAMPLES`` (the test fails
and says so).

Not run: the SCIP backends (``backend == "scip"``). They are off unless
installed and consented, and their work happens in an external indexer
whose output they read whole.
"""
from __future__ import annotations

import warnings
from pathlib import Path

import pytest

from hypergumbo_core import memory_headroom
from hypergumbo_core.analyze.registry import ensure_discovered, get_all_analyzers
from hypergumbo_core.memory_headroom import MemoryPressureError
from hypergumbo_core.taxonomy import LANGUAGES

#: analyzer name -> (relative path, content), for languages the taxonomy
#: does not list, and for analyzers that claim a file by its content.
_SAMPLES: "dict[str, tuple[str, str]]" = {
    "apex": ("a.cls", "x\n"),
    "astro": ("a.astro", "x\n"),
    "bibtex": ("a.bib", "x\n"),
    "bitbake": ("a.bb", "x\n"),
    "fennel": ("a.fnl", "x\n"),
    "gitignore": (".gitignore", "x\n"),
    "gleam": ("a.gleam", "x\n"),
    "hack": ("a.hack", "x\n"),
    "haxe": ("a.hx", "x\n"),
    "janet": ("a.janet", "x\n"),
    "kdl": ("a.kdl", "x\n"),
    "luau": ("a.luau", "x\n"),
    "manifest_targets": ("build.gradle", "x\n"),
    "matlab": ("a.m", "x\n"),
    "meson": ("meson.build", "x\n"),
    "odin": ("a.odin", "x\n"),
    "pascal": ("a.pas", "x\n"),
    "play-routes": ("conf/a.routes", "GET / controllers.A.b\n"),
    "pony": ("a.pony", "x\n"),
    "prisma": ("a.prisma", "x\n"),
    "properties": ("a.properties", "x=1\n"),
    "puppet": ("a.pp", "x\n"),
    "racket": ("a.rkt", "x\n"),
    "requirements": ("requirements.txt", "x\n"),
    "robot": ("a.robot", "x\n"),
    "scheme": ("a.scm", "x\n"),
    "scss": ("a.scss", "x\n"),
    "smithy": ("a.smithy", "x\n"),
    "sparql": ("a.sparql", "x\n"),
    "tcl": ("a.tcl", "x\n"),
    "twig": ("a.twig", "x\n"),
    "v": ("a.v", "x\n"),
    "xpidl": ("a.idl", "x\n"),
    "yaml_ansible": ("site.yml", "- hosts: all\n  tasks: []\n"),
}


def _analyzers() -> list:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        ensure_discovered()
    return [a for a in get_all_analyzers() if a.backend != "scip"]


def _sample(analyzer) -> "tuple[str, str] | None":
    if analyzer.name in _SAMPLES:
        return _SAMPLES[analyzer.name]
    for lang in analyzer.languages:
        spec = LANGUAGES.get(lang)
        if spec is not None and spec.extensions:
            return spec.extensions[0].replace("*", "a"), "x\n"
    return None


@pytest.mark.parametrize("analyzer", _analyzers(), ids=lambda a: a.name)
def test_every_analyzer_stops_below_the_threshold(
    analyzer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    sample = _sample(analyzer)
    assert sample is not None, (
        f"{analyzer.name}: no taxonomy extension for {analyzer.languages}; "
        "add a sample file to _SAMPLES"
    )
    rel, content = sample
    path = tmp_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    monkeypatch.setattr(memory_headroom, "MIN_AVAILABLE_MB", 10**9)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with pytest.raises(MemoryPressureError) as caught:
            analyzer.get_func()(tmp_path)
    assert caught.value.threshold_mb == 10**9
