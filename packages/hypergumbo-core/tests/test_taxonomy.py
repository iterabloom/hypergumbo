# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for file taxonomy classification (ADR-0004).

Tests the two-dimensional classification system:
- Tier (provenance): Where does the file come from?
- Role (purpose): What is the file for?

See docs/adr/0004-file-taxonomy.md for the design rationale.
"""

from pathlib import Path

import pytest

from hypergumbo_core.taxonomy import (
    FileRole,
    LanguageSpec,
    LANGUAGES,
    get_language,
    get_role,
    is_analyzable,
    is_code,
    CODE_ROLES,
)


class TestFileRole:
    """Tests for the FileRole enum."""

    def test_roles_are_flags(self) -> None:
        """FileRole supports bitwise operations for ambiguous types."""
        combined = FileRole.CONFIG | FileRole.DATA
        assert FileRole.CONFIG in combined
        assert FileRole.DATA in combined
        assert FileRole.ANALYZABLE not in combined

    def test_code_roles_excludes_data(self) -> None:
        """CODE_ROLES includes analyzable, config, docs but not data."""
        assert FileRole.ANALYZABLE in CODE_ROLES
        assert FileRole.CONFIG in CODE_ROLES
        assert FileRole.DOCUMENTATION in CODE_ROLES
        assert FileRole.DATA not in CODE_ROLES


class TestLanguageSpec:
    """Tests for the LanguageSpec dataclass."""

    def test_basic_language(self) -> None:
        """Basic language spec with single role."""
        spec = LanguageSpec(
            name="python",
            extensions=["*.py", "*.pyi"],
            roles=FileRole.ANALYZABLE,
        )
        assert spec.name == "python"
        assert "*.py" in spec.extensions
        assert spec.roles == FileRole.ANALYZABLE

    def test_ambiguous_language(self) -> None:
        """Language spec with multiple roles and disambiguation rules."""
        spec = LanguageSpec(
            name="json",
            extensions=["*.json"],
            roles=FileRole.CONFIG | FileRole.DATA,
            config_files=["package.json", "tsconfig.json"],
            data_patterns=["*_data.json", "**/fixtures/*.json"],
        )
        assert FileRole.CONFIG in spec.roles
        assert FileRole.DATA in spec.roles
        assert "package.json" in spec.config_files
        assert "*_data.json" in spec.data_patterns

    def test_rails_view_templates_registered_as_config(self) -> None:
        """WI-novob: erb/haml/slim (Rails view templates) are registered as
        CONFIG (human ruling: like html/makefile — structural markup with
        embedded logic, not prose). CONFIG vs DOCUMENTATION give identical
        LOC/Additional-Files behavior, so CONFIG is the correct semantic label.
        Not ANALYZABLE (no analyzer), not folded to ruby (an .html.erb is an
        HTML template with embedded Ruby, not Ruby source)."""
        for name, ext in (("erb", "*.erb"), ("haml", "*.haml"), ("slim", "*.slim")):
            assert name in LANGUAGES, f"{name} not registered in taxonomy.LANGUAGES"
            spec = LANGUAGES[name]
            assert spec.roles == FileRole.CONFIG, f"{name} role should be CONFIG"
            assert ext in spec.extensions, f"{name} should match {ext}"
            assert FileRole.ANALYZABLE not in spec.roles, f"{name} has no analyzer"


class TestLanguagesRegistry:
    """Tests for the LANGUAGES registry."""

    def test_python_is_analyzable(self) -> None:
        """Python is registered as analyzable."""
        assert "python" in LANGUAGES
        assert LANGUAGES["python"].roles == FileRole.ANALYZABLE
        assert "*.py" in LANGUAGES["python"].extensions

    def test_markdown_is_documentation(self) -> None:
        """Markdown is registered as documentation."""
        assert "markdown" in LANGUAGES
        assert LANGUAGES["markdown"].roles == FileRole.DOCUMENTATION

    def test_json_is_ambiguous(self) -> None:
        """JSON is registered with both CONFIG and DATA roles."""
        assert "json" in LANGUAGES
        spec = LANGUAGES["json"]
        assert FileRole.CONFIG in spec.roles
        assert FileRole.DATA in spec.roles
        assert spec.config_files is not None
        assert "package.json" in spec.config_files

    def test_yaml_is_config(self) -> None:
        """YAML is registered as config."""
        assert "yaml" in LANGUAGES
        assert LANGUAGES["yaml"].roles == FileRole.CONFIG

    def test_jupyter_is_analyzable(self) -> None:
        """Jupyter notebooks are registered as analyzable."""
        assert "jupyter" in LANGUAGES
        assert LANGUAGES["jupyter"].roles == FileRole.ANALYZABLE
        assert "*.ipynb" in LANGUAGES["jupyter"].extensions

    def test_jsonnet_is_config(self) -> None:
        """WI-gijot: jsonnet is a real templating language with a tree-sitter
        grammar and a working analyzer in hypergumbo-lang-extended1; it must
        appear in the LANGUAGES taxonomy so the INV-nodij invariant
        (boundary node language ∈ known langs) is satisfied for boundary
        nodes synthesized from jsonnet sources (e.g., Grafonnet dashboards
        in alertmanager / prometheus). Both .jsonnet and .libsonnet
        extensions are registered."""
        assert "jsonnet" in LANGUAGES
        spec = LANGUAGES["jsonnet"]
        assert spec.roles == FileRole.CONFIG
        assert "*.jsonnet" in spec.extensions
        assert "*.libsonnet" in spec.extensions


class TestGetLanguage:
    """Tests for language detection from file path."""

    def test_python_file(self, tmp_path: Path) -> None:
        """Detects Python from .py extension."""
        f = tmp_path / "main.py"
        f.touch()
        assert get_language(f) == "python"

    def test_python_stub(self, tmp_path: Path) -> None:
        """Detects Python from .pyi extension."""
        f = tmp_path / "types.pyi"
        f.touch()
        assert get_language(f) == "python"

    def test_jupyter_notebook(self, tmp_path: Path) -> None:
        """Detects Jupyter from .ipynb extension."""
        f = tmp_path / "analysis.ipynb"
        f.touch()
        assert get_language(f) == "jupyter"

    def test_tlaplus_file(self, tmp_path: Path) -> None:
        """Detects TLA+ from .tla extension."""
        f = tmp_path / "Raft.tla"
        f.touch()
        assert get_language(f) == "tlaplus"

    def test_markdown_file(self, tmp_path: Path) -> None:
        """Detects Markdown from .md extension."""
        f = tmp_path / "README.md"
        f.touch()
        assert get_language(f) == "markdown"

    def test_json_file(self, tmp_path: Path) -> None:
        """Detects JSON from .json extension."""
        f = tmp_path / "config.json"
        f.touch()
        assert get_language(f) == "json"

    def test_unknown_extension(self, tmp_path: Path) -> None:
        """Returns None for unknown extensions."""
        f = tmp_path / "mystery.xyz"
        f.touch()
        assert get_language(f) is None

    def test_dockerfile_exact_match(self, tmp_path: Path) -> None:
        """Detects Dockerfile by exact filename match."""
        f = tmp_path / "Dockerfile"
        f.touch()
        assert get_language(f) == "dockerfile"

    def test_makefile_exact_match(self, tmp_path: Path) -> None:
        """Detects Makefile by exact filename match."""
        f = tmp_path / "Makefile"
        f.touch()
        assert get_language(f) == "makefile"


class TestGetRole:
    """Tests for role classification."""

    def test_python_is_analyzable(self, tmp_path: Path) -> None:
        """Python files are ANALYZABLE."""
        f = tmp_path / "main.py"
        f.touch()
        assert get_role(f) == FileRole.ANALYZABLE

    def test_markdown_is_documentation(self, tmp_path: Path) -> None:
        """Markdown files are DOCUMENTATION."""
        f = tmp_path / "README.md"
        f.touch()
        assert get_role(f) == FileRole.DOCUMENTATION

    def test_yaml_is_config(self, tmp_path: Path) -> None:
        """YAML files are CONFIG."""
        f = tmp_path / "config.yaml"
        f.touch()
        assert get_role(f) == FileRole.CONFIG

    def test_package_json_is_config(self, tmp_path: Path) -> None:
        """package.json is CONFIG (filename override)."""
        f = tmp_path / "package.json"
        f.write_text("{}")
        assert get_role(f) == FileRole.CONFIG

    def test_tsconfig_is_config(self, tmp_path: Path) -> None:
        """tsconfig.json is CONFIG (filename override)."""
        f = tmp_path / "tsconfig.json"
        f.write_text("{}")
        assert get_role(f) == FileRole.CONFIG

    def test_data_json_is_data(self, tmp_path: Path) -> None:
        """Files matching data patterns are DATA."""
        f = tmp_path / "prices_data.json"
        f.write_text("{}")
        assert get_role(f) == FileRole.DATA

    def test_fixtures_json_is_data(self, tmp_path: Path) -> None:
        """JSON in fixtures directory is DATA (path pattern match)."""
        fixtures = tmp_path / "fixtures"
        fixtures.mkdir()
        f = fixtures / "users.json"
        f.write_text("{}")
        assert get_role(f) == FileRole.DATA

    def test_nested_fixtures_json_is_data(self, tmp_path: Path) -> None:
        """JSON in nested fixtures directory is DATA (path pattern match)."""
        nested = tmp_path / "tests" / "fixtures"
        nested.mkdir(parents=True)
        f = nested / "mock_response.json"
        f.write_text("{}")
        assert get_role(f) == FileRole.DATA

    def test_large_json_is_data(self, tmp_path: Path) -> None:
        """Large JSON files (>100KB) default to DATA."""
        f = tmp_path / "huge.json"
        # Write >100KB of content
        f.write_text('{"data": "' + "x" * 110000 + '"}')
        assert get_role(f) == FileRole.DATA

    def test_small_generic_json_is_config(self, tmp_path: Path) -> None:
        """Small generic JSON files default to CONFIG."""
        f = tmp_path / "settings.json"
        f.write_text('{"key": "value"}')
        assert get_role(f) == FileRole.CONFIG

    def test_unknown_file_returns_none(self, tmp_path: Path) -> None:
        """Unknown file types return None role."""
        f = tmp_path / "mystery.xyz"
        f.touch()
        assert get_role(f) is None


class TestIsAnalyzable:
    """Tests for is_analyzable helper."""

    def test_python_is_analyzable(self, tmp_path: Path) -> None:
        """Python files are analyzable."""
        f = tmp_path / "main.py"
        f.touch()
        assert is_analyzable(f) is True

    def test_markdown_not_analyzable(self, tmp_path: Path) -> None:
        """Markdown files are not analyzable."""
        f = tmp_path / "README.md"
        f.touch()
        assert is_analyzable(f) is False

    def test_json_not_analyzable(self, tmp_path: Path) -> None:
        """JSON files are not analyzable (no symbols to extract)."""
        f = tmp_path / "config.json"
        f.touch()
        assert is_analyzable(f) is False


class TestIsCode:
    """Tests for is_code helper (what counts for LOC)."""

    def test_python_is_code(self, tmp_path: Path) -> None:
        """Python counts as code."""
        f = tmp_path / "main.py"
        f.touch()
        assert is_code(f) is True

    def test_markdown_is_code(self, tmp_path: Path) -> None:
        """Markdown counts as code (documentation is code)."""
        f = tmp_path / "README.md"
        f.touch()
        assert is_code(f) is True

    def test_config_json_is_code(self, tmp_path: Path) -> None:
        """Config JSON counts as code."""
        f = tmp_path / "package.json"
        f.write_text("{}")
        assert is_code(f) is True

    def test_data_json_not_code(self, tmp_path: Path) -> None:
        """Data JSON does not count as code."""
        f = tmp_path / "prices_data.json"
        f.write_text("{}")
        assert is_code(f) is False

    def test_unknown_not_code(self, tmp_path: Path) -> None:
        """Unknown files don't count as code."""
        f = tmp_path / "mystery.xyz"
        f.touch()
        assert is_code(f) is False


class TestLanguageExtensions:
    """Tests for LANGUAGE_EXTENSIONS derivation (Phase 2 ADR-0004)."""

    def test_language_extensions_derived_from_languages(self) -> None:
        """LANGUAGE_EXTENSIONS is derived from LANGUAGES registry."""
        from hypergumbo_core.taxonomy import LANGUAGE_EXTENSIONS, LANGUAGES

        # Check that all LANGUAGES entries are in LANGUAGE_EXTENSIONS
        for name in LANGUAGES:
            assert name in LANGUAGE_EXTENSIONS
            assert LANGUAGE_EXTENSIONS[name] == list(LANGUAGES[name].extensions)

    def test_no_alias_keys_in_language_extensions(self) -> None:
        """INV-tosum: aliases must not appear as top-level keys.

        LANGUAGE_EXTENSIONS keyed by alias would cause profile.py to
        double-count files (10 .sh files surfacing under both 'bash'
        and 'shell'). Resolution lives in LANGUAGE_ALIASES instead.
        """
        from hypergumbo_core.taxonomy import LANGUAGE_ALIASES, LANGUAGE_EXTENSIONS

        assert set(LANGUAGE_EXTENSIONS).isdisjoint(LANGUAGE_ALIASES), (
            f"alias keys leaked into LANGUAGE_EXTENSIONS: "
            f"{set(LANGUAGE_EXTENSIONS) & set(LANGUAGE_ALIASES)}"
        )

    def test_shell_alias_resolves_via_alias_table(self) -> None:
        """Alias resolution lives in LANGUAGE_ALIASES, not as a duplicate key."""
        from hypergumbo_core.taxonomy import LANGUAGE_ALIASES, LANGUAGES

        assert LANGUAGE_ALIASES.get("shell") == "bash"
        assert "bash" in LANGUAGES

    def test_language_extensions_has_expected_count(self) -> None:
        """LANGUAGE_EXTENSIONS has exactly one entry per LANGUAGES entry — no alias bloat."""
        from hypergumbo_core.taxonomy import LANGUAGE_EXTENSIONS, LANGUAGES

        assert len(LANGUAGE_EXTENSIONS) == len(LANGUAGES)

    def test_get_language_extensions_returns_copy(self) -> None:
        """get_language_extensions returns a new dict each call."""
        from hypergumbo_core.taxonomy import get_language_extensions

        result1 = get_language_extensions()
        result2 = get_language_extensions()
        assert result1 is not result2
        assert result1 == result2


class TestSourceExtensions:
    """Tests for SOURCE_EXTENSIONS derivation (Phase 3 ADR-0004)."""

    def test_source_extensions_only_analyzable(self) -> None:
        """SOURCE_EXTENSIONS only includes ANALYZABLE languages.

        After INV-tosum: aliases no longer appear as keys, so every key
        must be a canonical LANGUAGES entry with role ANALYZABLE.
        """
        from hypergumbo_core.taxonomy import SOURCE_EXTENSIONS, LANGUAGES, FileRole

        for name in SOURCE_EXTENSIONS:
            assert name in LANGUAGES
            assert LANGUAGES[name].roles == FileRole.ANALYZABLE

    def test_source_extensions_includes_python(self) -> None:
        """SOURCE_EXTENSIONS includes Python (an analyzable language)."""
        from hypergumbo_core.taxonomy import SOURCE_EXTENSIONS

        assert "python" in SOURCE_EXTENSIONS
        assert "*.py" in SOURCE_EXTENSIONS["python"]

    def test_source_extensions_excludes_markdown(self) -> None:
        """SOURCE_EXTENSIONS excludes Markdown (documentation, not analyzable)."""
        from hypergumbo_core.taxonomy import SOURCE_EXTENSIONS

        assert "markdown" not in SOURCE_EXTENSIONS

    def test_source_extensions_excludes_json(self) -> None:
        """SOURCE_EXTENSIONS excludes JSON (config/data, not analyzable)."""
        from hypergumbo_core.taxonomy import SOURCE_EXTENSIONS

        assert "json" not in SOURCE_EXTENSIONS

    def test_no_alias_keys_in_source_extensions(self) -> None:
        """INV-tosum: aliases must not appear as top-level keys in SOURCE_EXTENSIONS.

        Same invariant as test_no_alias_keys_in_language_extensions, applied
        to the analyzable-only derivative.
        """
        from hypergumbo_core.taxonomy import LANGUAGE_ALIASES, SOURCE_EXTENSIONS

        assert set(SOURCE_EXTENSIONS).isdisjoint(LANGUAGE_ALIASES), (
            f"alias keys leaked into SOURCE_EXTENSIONS: "
            f"{set(SOURCE_EXTENSIONS) & set(LANGUAGE_ALIASES)}"
        )
        # Bash extensions are still reachable via the canonical key.
        assert "*.sh" in SOURCE_EXTENSIONS["bash"]

    def test_get_analyzable_extensions_returns_copy(self) -> None:
        """get_analyzable_extensions returns a new dict each call."""
        from hypergumbo_core.taxonomy import get_analyzable_extensions

        result1 = get_analyzable_extensions()
        result2 = get_analyzable_extensions()
        assert result1 is not result2
        assert result1 == result2


class TestIsAdditionalFileCandidate:
    """Tests for is_additional_file_candidate (Phase 4 ADR-0004)."""

    def test_config_yaml_is_candidate(self, tmp_path: Path) -> None:
        """YAML config files are candidates for Additional Files."""
        from hypergumbo_core.taxonomy import is_additional_file_candidate

        f = tmp_path / "config.yaml"
        f.touch()
        assert is_additional_file_candidate(f) is True

    def test_markdown_is_candidate(self, tmp_path: Path) -> None:
        """Markdown documentation files are candidates."""
        from hypergumbo_core.taxonomy import is_additional_file_candidate

        f = tmp_path / "README.md"
        f.touch()
        assert is_additional_file_candidate(f) is True

    def test_python_is_not_candidate(self, tmp_path: Path) -> None:
        """Python source files are ANALYZABLE, not candidates."""
        from hypergumbo_core.taxonomy import is_additional_file_candidate

        f = tmp_path / "main.py"
        f.touch()
        assert is_additional_file_candidate(f) is False

    def test_data_json_is_not_candidate(self, tmp_path: Path) -> None:
        """DATA JSON files are not candidates."""
        from hypergumbo_core.taxonomy import is_additional_file_candidate

        f = tmp_path / "prices_data.json"
        f.write_text("{}")
        assert is_additional_file_candidate(f) is False

    def test_unknown_file_is_not_candidate(self, tmp_path: Path) -> None:
        """Unknown file types (binary, etc.) are not candidates."""
        from hypergumbo_core.taxonomy import is_additional_file_candidate

        f = tmp_path / "image.png"
        f.touch()
        assert is_additional_file_candidate(f) is False

    def test_config_json_is_candidate(self, tmp_path: Path) -> None:
        """CONFIG JSON files are candidates."""
        from hypergumbo_core.taxonomy import is_additional_file_candidate

        f = tmp_path / "package.json"
        f.write_text("{}")
        assert is_additional_file_candidate(f) is True


class TestAdditionalFileCandidates:
    """Tests for additional_file_candidates (file-anchor:F1+F4 shared selector)."""

    @staticmethod
    def _mk(tmp_path: Path, *rels: str) -> "list[Path]":
        files = []
        for rel in rels:
            f = tmp_path / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("x\ny\n")
            files.append(f)
        return files

    def test_accepts_config_and_doc(self, tmp_path: Path) -> None:
        from hypergumbo_core.taxonomy import additional_file_candidates

        files = self._mk(tmp_path, "config.yaml", "docs/guide.md")
        got = additional_file_candidates(tmp_path, files, set(), [])
        assert {str(p.relative_to(tmp_path)) for p in got} == {
            "config.yaml", "docs/guide.md"}

    def test_skips_content_source_paths(self, tmp_path: Path) -> None:
        from hypergumbo_core.taxonomy import additional_file_candidates

        files = self._mk(tmp_path, "config.yaml", "docs/guide.md")
        got = additional_file_candidates(tmp_path, files, {"config.yaml"}, [])
        assert {str(p.relative_to(tmp_path)) for p in got} == {"docs/guide.md"}

    def test_skips_hidden(self, tmp_path: Path) -> None:
        from hypergumbo_core.taxonomy import additional_file_candidates

        files = self._mk(tmp_path, ".secret.yaml", ".hidden/inner.yaml")
        assert additional_file_candidates(tmp_path, files, set(), []) == []

    def test_skips_non_candidates(self, tmp_path: Path) -> None:
        from hypergumbo_core.taxonomy import additional_file_candidates

        files = self._mk(tmp_path, "main.py", "prices_data.json")
        assert additional_file_candidates(tmp_path, files, set(), []) == []

    def test_skips_excluded_by_name(self, tmp_path: Path) -> None:
        from hypergumbo_core.taxonomy import additional_file_candidates

        files = self._mk(tmp_path, "config.yaml", "docs/guide.md")
        got = additional_file_candidates(tmp_path, files, set(), ["config.yaml"])
        assert {str(p.relative_to(tmp_path)) for p in got} == {"docs/guide.md"}

    def test_skips_excluded_by_path_part(self, tmp_path: Path) -> None:
        from hypergumbo_core.taxonomy import additional_file_candidates

        files = self._mk(tmp_path, "config.yaml", "vendor/lib.yaml")
        got = additional_file_candidates(tmp_path, files, set(), ["vendor"])
        assert {str(p.relative_to(tmp_path)) for p in got} == {"config.yaml"}

    def test_returns_absolute_paths(self, tmp_path: Path) -> None:
        from hypergumbo_core.taxonomy import additional_file_candidates

        files = self._mk(tmp_path, "config.yaml")
        got = additional_file_candidates(tmp_path, files, set(), [])
        assert got == [tmp_path / "config.yaml"]
        assert got[0].is_absolute()

    def test_skips_broken_symlink(self, tmp_path: Path) -> None:
        from hypergumbo_core.taxonomy import additional_file_candidates

        good = tmp_path / "config.yaml"
        good.write_text("x: 1\n")
        broken = tmp_path / "broken.yaml"
        broken.symlink_to(tmp_path / "nonexistent.yaml")  # target absent
        got = additional_file_candidates(tmp_path, [good, broken], set(), [])
        assert {str(p.relative_to(tmp_path)) for p in got} == {"config.yaml"}


class TestCompoundExtensions:
    """A Blade template is ``blade`` by its whole extension (WI-luroj): the
    last suffix alone read ``x.blade.php`` as ``php``, so the ``blade``
    LanguageSpec was unreachable and the file node kept the ``php:`` slot."""

    def test_blade_template(self) -> None:
        assert get_language(Path("resources/views/welcome.blade.php")) == "blade"
        assert get_language(Path("A.BLADE.PHP")) == "blade"
        assert get_role(Path("a.blade.php")) == FileRole.ANALYZABLE

    def test_controls(self) -> None:
        # a plain PHP file, and names that only contain the extension
        assert get_language(Path("app/Http/Kernel.php")) == "php"
        assert get_language(Path("notblade.php")) == "php"
        assert get_language(Path("x.blade.php.bak")) is None

    def test_other_declared_compound_extensions_are_unchanged(self) -> None:
        """Every compound extension LANGUAGES declares, and what it reads as.
        ``.d.ts`` is TypeScript either way; ``.lagda.md`` (Agda) still reads
        by its last suffix: its role would change too (DOCUMENTATION to
        ANALYZABLE), a decision of its own."""
        from hypergumbo_core.taxonomy import LANGUAGES

        compound = sorted(
            ext for spec in LANGUAGES.values() for ext in spec.extensions
            if ext.startswith("*.") and ext.count(".") >= 2
        )
        assert compound == ["*.blade.php", "*.d.ts", "*.lagda.md"]
        assert get_language(Path("x.d.ts")) == "typescript"
        assert get_language(Path("x.lagda.md")) == "markdown"
