# SPDX-License-Identifier: AGPL-3.0-or-later
"""declared_dependency_names: the profile's dependency reading, per ecosystem."""

from __future__ import annotations

import json

from hypergumbo_core.profile import (
    _collect_json_manifest_deps,
    _detect_js_frameworks,
    _detect_php_frameworks,
    declared_dependency_names,
)


def test_each_ecosystem_reads_its_own_manifests(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\ndependencies = ["pydantic>=2", "Flask"]\n')
    web = tmp_path / "web"
    web.mkdir()
    (web / "package.json").write_text(json.dumps(
        {"dependencies": {"react": "^18"}, "devDependencies": {"vitest": "1"}}))
    (tmp_path / "Cargo.toml").write_text('[package]\nname="x"\n[dependencies]\nserde = "1"\n')
    (tmp_path / "go.mod").write_text("module x\n\nrequire github.com/gin-gonic/gin v1.9.0\n")
    (tmp_path / "composer.json").write_text(json.dumps(
        {"require": {"laravel/framework": "^10"}, "require-dev": {"phpunit/phpunit": "*"}}))
    (tmp_path / "Gemfile").write_text("gem 'rails'  # web\n# gem 'sinatra'\n")
    (tmp_path / "pom.xml").write_text(
        "<project><dependencies><dependency><groupId>org.springframework</groupId>"
        "<artifactId>spring-core</artifactId></dependency></dependencies></project>")

    found = declared_dependency_names(tmp_path)
    assert set(found) == {"pypi", "npm", "cargo", "go", "packagist", "maven", "rubygems"}
    assert {"pydantic", "flask"} <= found["pypi"]
    assert found["npm"] == {"react", "vitest"}
    assert found["cargo"] == {"serde"}
    assert "github.com/gin-gonic/gin" in found["go"]
    assert found["packagist"] == {"laravel/framework", "phpunit/phpunit"}
    assert found["rubygems"] == {"rails"}
    assert "org.springframework:spring-core" in found["maven"]


def test_an_empty_repository_declares_nothing(tmp_path):
    assert all(not names for names in declared_dependency_names(tmp_path).values())


def test_malformed_json_manifests_add_nothing(tmp_path):
    for i, text in enumerate(["{not json", "[1, 2]", json.dumps({"dependencies": ["a"]}),
                              json.dumps({"dependencies": {"ok": "1"}})]):
        d = tmp_path / f"p{i}"
        d.mkdir()
        (d / "package.json").write_text(text)
    assert _collect_json_manifest_deps(tmp_path, "package.json", ("dependencies",)) == {"ok"}


def test_framework_detection_still_reads_the_same_sections(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"devDependencies": {"next": "14"}}))
    (tmp_path / "composer.json").write_text(json.dumps({"require": {"laravel/framework": "1"}}))
    assert _detect_js_frameworks(tmp_path) == ["next"]
    assert _detect_php_frameworks(tmp_path) == ["laravel"]
