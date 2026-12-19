# SPDX-License-Identifier: AGPL-3.0-or-later
"""The CSS, JSON, XML, TOML, Ansible and Dockerfile analyzers share their
single pass's files among forked workers and give the serial output: the
same symbols, edges and failed-file records, in the same order. A Dockerfile
stage named by a later Dockerfile still links to it: the links are drawn in
the parent, in file order, on the stages of the files before."""
from __future__ import annotations

from pathlib import Path

import pytest

import hypergumbo_core.forked_workers as forked_workers
from hypergumbo_core.parallel_parity import output_of
from hypergumbo_lang_mainstream.css import CSSAnalyzer
from hypergumbo_lang_mainstream.dockerfile import DockerfileAnalyzer
from hypergumbo_lang_mainstream.json_config import JsonTreeSitterAnalyzer
from hypergumbo_lang_mainstream.toml_config import TomlAnalyzer
from hypergumbo_lang_mainstream.xml_config import XmlAnalyzer
from hypergumbo_lang_mainstream.yaml_ansible import AnsibleAnalyzer

POM = (
    '<project xmlns="http://maven.apache.org/POM/4.0.0">\n'
    "  <groupId>com.demo</groupId><artifactId>{name}</artifactId>\n"
    "  <dependencies><dependency><groupId>org.x</groupId>"
    "<artifactId>lib-{name}</artifactId><version>1</version></dependency>"
    "</dependencies>\n</project>\n"
)

TREES: dict[str, dict[str, str]] = {
    "css": {
        "a.css": "@import 'b.css';\n:root { --main: red; }\n.btn { color: var(--main); }\n",
        "b.css": "@media print { .btn { display: none; } }\n#main { margin: 0; }\n",
        "c/d.css": "@import url('https://example.com/x.css');\n@keyframes spin { to { opacity: 1; } }\n",
        "c/e.css": "@font-face { font-family: 'Demo'; }\n.card, .card .title { padding: 1px; }\n",
    },
    "json": {
        "package.json": '{"name": "app", "main": "index.js", "dependencies": {"left-pad": "1"},'
                        ' "scripts": {"build": "tsc"}}\n',
        "tsconfig.json": '{"references": [{"path": "./lib"}]}\n',
        "lib/package.json": '{"name": "lib", "bin": {"lib": "cli.js"}, "devDependencies": {"jest": "1"}}\n',
        "php/composer.json": '{"name": "a/b", "require": {"monolog/monolog": "2"}}\n',
        "other.json": '{"x": 1}\n',
    },
    "xml": {
        "pom.xml": POM.format(name="root"),
        "a/pom.xml": POM.format(name="a"),
        "b/pom.xml": POM.format(name="b"),
        "app/AndroidManifest.xml": (
            '<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="com.demo">\n'
            '  <uses-permission android:name="android.permission.CAMERA"/>\n'
            '  <application><activity android:name=".Main"/></application>\n</manifest>\n'
        ),
        "plain.xml": "<root><x/></root>\n",
    },
    "toml": {
        "Cargo.toml": '[package]\nname = "app"\n\n[dependencies]\nserde = "1"\n',
        "crates/a/Cargo.toml": '[package]\nname = "a"\n\n[dev-dependencies]\nrand = "0.8"\n',
        "pyproject.toml": '[project]\nname = "py"\ndependencies = ["requests>=2"]\n'
                          '\n[project.scripts]\npy = "py.cli:main"\n',
        "conf/settings.toml": '[server]\nport = 8080\n',
    },
    "ansible": {
        "site.yml": "- hosts: all\n  roles:\n    - web\n  tasks:\n"
                    "    - name: Include extra\n      include_tasks: extra.yml\n",
        "roles/web/tasks/main.yml": "- name: Install nginx\n  apt:\n    name: nginx\n"
                                    "- import_tasks: setup.yml\n",
        "roles/web/tasks/setup.yml": "- name: Configure\n  template:\n    src: a.j2\n    dest: /etc/a\n",
        "roles/web/handlers/main.yml": "- name: restart nginx\n  service:\n    name: nginx\n",
        "roles/web/tasks/extra.yml": "- name: Extra\n  debug:\n    msg: hi\n",
    },
    "dockerfile": {
        "a/Dockerfile": "FROM alpine AS base\nARG VERSION\nENV A=1 B=2\nEXPOSE 80\n",
        "b/Dockerfile": "FROM base AS build\nCOPY --from=base /x /y\nRUN make\n",
        "c/Dockerfile": "FROM build\nCOPY --from=build /app /app\nFROM scratch AS final\n"
                        "COPY --from=0 /app /app\n",
        "d/Dockerfile.prod": "COPY --from=base /early /early\nFROM base\nEXPOSE 443\n",
    },
}

ANALYZERS = {
    "css": CSSAnalyzer,
    "json": JsonTreeSitterAnalyzer,
    "xml": XmlAnalyzer,
    "toml": TomlAnalyzer,
    "ansible": AnsibleAnalyzer,
    "dockerfile": DockerfileAnalyzer,
}


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path


@pytest.mark.parametrize("lang", list(ANALYZERS))
def test_forked_files_give_the_serial_output(
    lang: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _repo(tmp_path, TREES[lang])
    analyzer = ANALYZERS[lang]
    if not analyzer()._check_grammar_available():  # pragma: no cover - grammar missing
        pytest.skip(f"{lang} grammar not available")
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "1")
    serial = output_of(analyzer().analyze(repo))
    assert serial["symbols"]
    for workers in ("2", "3"):
        monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", workers)
        forked_workers.stats.update(workers=0, failed=0)
        assert output_of(analyzer().analyze(repo)) == serial
        assert forked_workers.stats["workers"] and not forked_workers.stats["failed"]


def test_a_dockerfile_stage_links_to_a_stage_of_an_earlier_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _repo(tmp_path, TREES["dockerfile"])
    monkeypatch.setattr(forked_workers, "MIN_ITEMS_PER_WORKER", 1)
    monkeypatch.setenv("HYPERGUMBO_ANALYZER_WORKERS", "3")
    result = DockerfileAnalyzer().analyze(repo)
    path_of = {sym.id: sym.path for sym in result.symbols}
    crossing = {
        (path_of[edge.src], path_of[edge.dst], edge.evidence_type)
        for edge in result.edges
        if path_of[edge.src] != path_of[edge.dst]
    }
    assert ("b/Dockerfile", "a/Dockerfile", "dockerfile_from") in crossing
    assert ("b/Dockerfile", "a/Dockerfile", "dockerfile_copy_from") in crossing
    # A COPY --from before the file's first FROM has no stage to link from.
    assert not any(src == "d/Dockerfile.prod" and kind == "dockerfile_copy_from"
                   for src, _, kind in crossing)
