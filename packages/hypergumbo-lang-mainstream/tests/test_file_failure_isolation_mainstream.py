# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/c.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/csharp.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/go.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/jupyter.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/lua.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/php.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/play_routes.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/ruby.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/toml_config.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/yaml_ansible.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/css.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/html.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/java.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/kotlin.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/objc.py
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/py.py
"""In every analyzer with its own loop over files, one file that raises costs that file.

The analyzers that do not run the shared ``TreeSitterAnalyzer`` loop keep
their own; each wraps the reading of one file in
``analyze.base.skipping_failed_file``, so an exception (a ``RecursionError``
on a nesting too deep, a contract refusing a shape error recovery produced)
records the file in ``limits.failed_files`` with an ``analysis_error`` reason
and the other files are analysed. Here each step is made to raise for the
file named ``bad.*`` only, and the ``ok.*`` file must still come out whole.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import pytest

from hypergumbo_lang_mainstream import (
    c, csharp, css, go, html, java, jupyter, kotlin, lua, objc, php, play_routes, py, ruby,
    toml_config, yaml_ansible,
)
from hypergumbo_lang_mainstream.c import analyze_c
from hypergumbo_lang_mainstream.csharp import analyze_csharp
from hypergumbo_lang_mainstream.css import analyze_css_files
from hypergumbo_lang_mainstream.go import analyze_go
from hypergumbo_lang_mainstream.html import analyze_html
from hypergumbo_lang_mainstream.java import analyze_java
from hypergumbo_lang_mainstream.jupyter import analyze_jupyter
from hypergumbo_lang_mainstream.kotlin import analyze_kotlin
from hypergumbo_lang_mainstream.objc import analyze_objc
from hypergumbo_lang_mainstream.py import analyze_python
from hypergumbo_lang_mainstream.toml_config import analyze_toml_files
from hypergumbo_lang_mainstream.yaml_ansible import analyze_ansible


def _names_bad(value: object) -> bool:
    """A path (or a per-file record's ``path`` / ``rel_path``) of the file
    ``bad``: its stem, or a directory, for a file whose name is fixed."""
    if isinstance(value, (str, Path)) and len(str(value)) < 300:
        return _file_key(str(value)) == "bad"
    return any(
        isinstance(getattr(value, name, None), (str, Path)) and _names_bad(getattr(value, name))
        for name in ("rel_path", "path")
    )


def _file_key(path: str) -> str:
    """``bad`` / ``ok`` for a file of the test's repository, else ``""``."""
    parts = Path(path).parts
    return next((k for k in ("bad", "ok") if k in parts or Path(path).stem == k), "")


def _raising_for_bad(real: Callable[..., Any]) -> Callable[..., Any]:
    def patched(*args: Any, **kwargs: Any) -> Any:
        if any(_names_bad(a) for a in (*args, *kwargs.values())):
            raise RecursionError("maximum recursion depth exceeded")
        return real(*args, **kwargs)
    return patched


C_FILES = {"bad.c": "int bad(void) { return ok(); }\n", "ok.c": "int ok(void) { return bad(); }\n"}
JAVA_FILES = {
    "bad.java": "class Bad { void b() { new Ok().o(); } }\n",
    "ok.java": "class Ok { void o() { new Bad().b(); } }\n",
}
KT_FILES = {"bad.kt": "fun bad() { ok() }\n", "ok.kt": "fun ok() { bad() }\n"}
PY_FILES = {"bad.py": "import os\ndef bad():\n    ok()\n", "ok.py": "import os\ndef ok():\n    bad()\n"}
HTML_FILES = {"bad.html": '<script src="a.js"></script>', "ok.html": '<script src="a.js"></script>'}
CSS_FILES = {"bad.css": '@import "a.css";\n.b {}\n', "ok.css": '@import "a.css";\n.o {}\n'}
OBJC_FILES = {
    "bad.mm": "@interface B : NSObject\n- (void)b;\n@end\n@implementation B\n- (void)b { [x b]; }\n@end\n",
    "ok.mm": "@interface O : NSObject\n- (void)o;\n@end\n@implementation O\n- (void)o { [x o]; }\n@end\n",
}

CS_FILES = {
    "bad.cs": "class Bad { void B() { new Ok().O(); } }\n",
    "ok.cs": "class Ok { public void O() { new Bad().B(); } }\n",
}
GO_FILES = {
    "bad.go": "package p\nfunc Bad() { Ok() }\n",
    "ok.go": "package p\nfunc Ok() { Bad() }\n",
}
TOML_FILES = {"bad.toml": '[a]\nb = "c"\n', "ok.toml": '[a]\nb = "c"\n'}
ANSIBLE_FILES = {
    "bad.yml": "- hosts: all\n  tasks:\n    - name: b\n      debug: msg=b\n",
    "ok.yml": "- hosts: all\n  tasks:\n    - name: o\n      debug: msg=o\n",
}
def _notebook(name: str) -> str:
    cell = {"cell_type": "code", "source": [f"def {name}():\n", "    pass\n"],
            "metadata": {}, "outputs": [], "execution_count": None}
    metadata = {"kernelspec": {"language": "python", "name": "python3"},
                "language_info": {"name": "python"}}
    return json.dumps({"cells": [cell], "metadata": metadata, "nbformat": 4, "nbformat_minor": 5})


NOTEBOOK_FILES = {"bad.ipynb": _notebook("b"), "ok.ipynb": _notebook("o")}

LUA_FILES = {"bad.lua": "local function b() o() end\n", "ok.lua": "local function o() b() end\n"}
PHP_FILES = {
    "bad.php": "<?php\nfunction b() { o(); }\nRoute::get('/b', 'B@b');\n",
    "ok.php": "<?php\nfunction o() { b(); }\nRoute::get('/o', 'O@o');\n",
}
RUBY_FILES = {
    "bad.rb": "class B < ApplicationRecord\n  has_many :os\n  delegate :x, to: :o\n"
              "  before_action :b\n  def b; o; end\nend\nget '/b' do\nend\n",
    "ok.rb": "class O < ApplicationRecord\n  def o; b; end\nend\n",
}
PLAY_FILES = {
    "bad/conf/routes": "GET /b controllers.B.b()\n",
    "ok/conf/routes": "GET /o controllers.O.o()\n",
}

CASES = [
    # (analyze, files, owner, attribute, step, symbols of the failed file kept)
    (analyze_c, C_FILES, c.CAnalyzer, "extract_symbols_from_file", "symbols", False),
    (analyze_c, C_FILES, c.CAnalyzer, "extract_edges_from_file", "edges", True),
    (analyze_java, JAVA_FILES, java, "_extract_symbols", "symbols", False),
    (analyze_java, JAVA_FILES, java, "_extract_edges", "edges", True),
    (analyze_kotlin, KT_FILES, kotlin, "_extract_symbols_from_file", "symbols", False),
    (analyze_kotlin, KT_FILES, kotlin, "_extract_edges_from_file", "edges", True),
    (analyze_python, PY_FILES, py, "_extract_file_analysis", "symbols", False),
    (analyze_python, PY_FILES, py, "_extract_import_edges", "edges", True),
    (analyze_html, HTML_FILES, html, "_resolve_script_src", "symbols", False),
    (analyze_css_files, CSS_FILES, css, "_process_css_tree", "symbols", False),
    # The C++ reading runs before the symbols: a file it fails is dropped.
    (analyze_objc, OBJC_FILES, objc, "_objcxx_cpp_callers", "objective-c++ scan", False),
    (analyze_csharp, CS_FILES, csharp, "_extract_symbols_from_file", "symbols", False),
    (analyze_csharp, CS_FILES, csharp, "_extract_edges_from_file", "edges", True),
    (analyze_go, GO_FILES, go, "_extract_symbols_from_file", "symbols", False),
    (analyze_go, GO_FILES, go, "_extract_edges_from_file", "edges", True),
    (analyze_toml_files, TOML_FILES, toml_config, "_process_toml_tree", "symbols", False),
    (analyze_ansible, ANSIBLE_FILES, yaml_ansible, "_extract_symbols_from_file", "symbols", True),
    (analyze_jupyter, NOTEBOOK_FILES, jupyter, "_analyze_notebook_file", "symbols", False),
    (lua.analyze_lua, LUA_FILES, lua, "_extract_symbols_from_file", "symbols", False),
    (lua.analyze_lua, LUA_FILES, lua, "_extract_edges_from_file", "edges", True),
    (php.analyze_php, PHP_FILES, php, "_extract_symbols", "symbols", False),
    (php.analyze_php, PHP_FILES, php, "_extract_edges", "edges", True),
    (php.analyze_php, PHP_FILES, php, "_extract_laravel_routes", "usage contexts", True),
    (ruby.analyze_ruby, RUBY_FILES, ruby, "_extract_symbols_from_file", "symbols", False),
    (ruby.analyze_ruby, RUBY_FILES, ruby, "_extract_edges_from_file", "edges", True),
    (ruby.analyze_ruby, RUBY_FILES, ruby, "_extract_rails_callbacks", "rails callbacks", True),
    (ruby.analyze_ruby, RUBY_FILES, ruby, "_extract_activerecord_associations", "associations",
     True),
    (ruby.analyze_ruby, RUBY_FILES, ruby, "_extract_ruby_delegates", "delegates", True),
    (ruby.analyze_ruby, RUBY_FILES, ruby, "_extract_rails_routes", "routes", True),
    (play_routes.analyze_play_routes, PLAY_FILES, play_routes, "parse_play_routes", "symbols",
     False),
]


@pytest.mark.parametrize(
    ("analyze", "files", "owner", "attribute", "step", "kept"), CASES,
    ids=[f"{case[2].__name__}.{case[3]}" for case in CASES],
)
def test_one_file_that_raises_is_skipped_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    analyze: Callable[[Path], Any], files: dict[str, str], owner: Any, attribute: str,
    step: str, kept: bool,
) -> None:
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    monkeypatch.setattr(owner, attribute, _raising_for_bad(getattr(owner, attribute)))
    result = analyze(tmp_path)
    paths = {_file_key(s.path) for s in result.symbols}
    assert "ok" in paths
    assert ("bad" in paths) is kept
    reasons = {_file_key(f["path"]): f["reason"] for f in result.run.failed_files
               if f["reason"].startswith("analysis_error")}
    assert reasons["bad"].startswith(f"analysis_error: {step}: RecursionError: ")
    assert "ok" not in reasons
    if not kept:
        assert result.run.files_skipped >= 1


def test_a_script_src_no_path_can_hold_names_no_file(tmp_path: Path) -> None:
    """A ``src`` past the file system's name length makes ``stat`` raise
    ``ENAMETOOLONG``, which ``Path.is_file`` passes on: it names no file of
    the repository, and the page is analysed."""
    (tmp_path / "a.html").write_text('<script src="' + "a" * 300 + '.js"></script>')
    result = analyze_html(tmp_path)
    assert [s.name for s in result.symbols] == ["a.html"]
    assert len(result.edges) == 1
    assert result.run.failed_files == []


def test_a_css_import_no_path_can_hold_names_no_file(tmp_path: Path) -> None:
    """The same for an ``@import`` (``edge_target.in_tree_file_id``)."""
    (tmp_path / "a.css").write_text('@import "' + "a" * 300 + '.css";\n.x {}\n')
    result = analyze_css_files(tmp_path)
    assert len(result.edges) == 1
    assert result.run.failed_files == []
