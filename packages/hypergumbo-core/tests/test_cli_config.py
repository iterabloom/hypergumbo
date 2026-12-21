# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for 'hypergumbo config show <lang>' subcommand (WI-siran)."""
import json
from io import StringIO
from unittest.mock import patch

import pytest

from hypergumbo_core.cli import cmd_config, main


class FakeArgs:
    """Minimal namespace for testing command functions."""
    pass


class TestCmdConfig:
    """Tests for cmd_config (WI-siran)."""

    def test_known_language_returns_config(self) -> None:
        """Config for a known language (go) returns non-empty JSON."""
        args = FakeArgs()
        args.language = "go"
        args.format = "json"

        buf = StringIO()
        with patch("sys.stdout", buf):
            result = cmd_config(args)

        assert result == 0
        data = json.loads(buf.getvalue())
        assert "dataflow_patterns" in data
        assert data["dataflow_patterns"] is not None
        # INV-pazum: config JSON now carries the schema envelope (spread, so
        # dataflow_patterns / io_primitives stay top-level)
        assert data["schema_version"] == "0.1.0"
        assert data["view"] == "config"

    def test_known_language_io_primitives(self) -> None:
        """Config for go includes io_primitives section."""
        args = FakeArgs()
        args.language = "go"
        args.format = "json"

        buf = StringIO()
        with patch("sys.stdout", buf):
            cmd_config(args)

        data = json.loads(buf.getvalue())
        assert "io_primitives" in data
        assert data["io_primitives"] is not None

    def test_non_language_name_rejected(self) -> None:
        """INV-gufod: a non-language name (not in the language catalog) is
        rejected with exit 2 and an error — not silently accepted as an
        all-null config at exit 0."""
        args = FakeArgs()
        args.language = "brainfuck"  # not a known language
        args.format = "json"

        buf = StringIO()
        err_buf = StringIO()
        with patch("sys.stdout", buf), patch("sys.stderr", err_buf):
            result = cmd_config(args)

        assert result == 2
        assert buf.getvalue() == ""  # no JSON emitted on rejection
        assert "not a known language" in err_buf.getvalue().lower()

    def test_framework_linker_name_rejected(self) -> None:
        """INV-gufod: a framework/linker name (the original repro) is rejected,
        not treated as a language."""
        args = FakeArgs()
        args.language = "airflow-framework-dispatch-linker"
        args.format = "json"

        err_buf = StringIO()
        with patch("sys.stdout", StringIO()), patch("sys.stderr", err_buf):
            result = cmd_config(args)

        assert result == 2
        assert "not a known language" in err_buf.getvalue().lower()

    def test_did_you_mean_suggestion_for_near_miss(self) -> None:
        """INV-gufod: a near-miss typo of a real language gets a 'Did you mean'
        suggestion (exercises the difflib branch)."""
        args = FakeArgs()
        args.language = "pythonn"  # typo of python
        args.format = "json"

        err_buf = StringIO()
        with patch("sys.stdout", StringIO()), patch("sys.stderr", err_buf):
            result = cmd_config(args)

        assert result == 2
        err = err_buf.getvalue().lower()
        assert "did you mean" in err and "python" in err

    def test_known_language_without_config_warns(self) -> None:
        """A real language with no config yaml is still VALID (exit 0): it
        returns all-null sections with a warning. Only non-languages error."""
        args = FakeArgs()
        args.language = "agda"  # a known language with no config yaml
        args.format = "json"

        buf = StringIO()
        err_buf = StringIO()
        with patch("sys.stdout", buf), patch("sys.stderr", err_buf):
            result = cmd_config(args)

        assert result == 0
        data = json.loads(buf.getvalue())
        assert data["dataflow_patterns"] is None
        assert data["io_primitives"] is None
        assert "no configuration" in err_buf.getvalue().lower()

    def test_text_format(self) -> None:
        """Text format outputs human-readable summary."""
        args = FakeArgs()
        args.language = "python"
        args.format = "text"

        buf = StringIO()
        with patch("sys.stdout", buf):
            result = cmd_config(args)

        assert result == 0
        output = buf.getvalue()
        assert "python" in output.lower()
        assert "dataflow_patterns" in output

    def test_yaml_format(self) -> None:
        """YAML format outputs valid YAML."""
        args = FakeArgs()
        args.language = "go"
        args.format = "yaml"

        buf = StringIO()
        with patch("sys.stdout", buf):
            result = cmd_config(args)

        assert result == 0
        output = buf.getvalue()
        assert "dataflow_patterns:" in output

    def test_missing_sections_degrade_gracefully(self) -> None:
        """Language with partial config (e.g., only dataflow, no io) works."""
        args = FakeArgs()
        # lua has dataflow_patterns but no io_primitives
        args.language = "lua"
        args.format = "json"

        buf = StringIO()
        with patch("sys.stdout", buf):
            result = cmd_config(args)

        assert result == 0
        data = json.loads(buf.getvalue())
        assert data["dataflow_patterns"] is not None
        assert data["io_primitives"] is None

    def test_config_subcommand_in_main(self) -> None:
        """'config show go' is recognized by main()."""
        buf = StringIO()
        with patch("sys.stdout", buf):
            result = main(["config", "go", "--format", "json"])

        assert result == 0
        data = json.loads(buf.getvalue())
        assert "dataflow_patterns" in data

    def test_yaml_parse_error_degrades_gracefully(self) -> None:
        """Corrupted YAML produces None for that section."""
        import yaml

        from hypergumbo_core.catalog import all_known_languages

        args = FakeArgs()
        args.language = "go"
        args.format = "json"

        # Test-isolation: cmd_config validates args.language against
        # all_known_languages(), which cold-loads catalog YAMLs via
        # yaml.safe_load on first use (module-cached thereafter). This test's
        # mock raises on the FIRST safe_load call, expecting that call to be
        # cmd_config's dataflow_patterns section load. Warm the catalog loads
        # BEFORE installing the mock so a *cold* catalog cache (which happens
        # when this test runs first in a shard/order — the CI failure mode)
        # cannot consume the raising call ahead of the section load and leave
        # dataflow_patterns non-None.
        all_known_languages()

        original_safe_load = yaml.safe_load
        call_count = 0

        def mock_safe_load(text):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise ValueError("mock YAML parse error")
            return original_safe_load(text)

        buf = StringIO()
        with patch.object(yaml, "safe_load", side_effect=mock_safe_load), \
             patch("sys.stdout", buf):
            result = cmd_config(args)

        assert result == 0
        data = json.loads(buf.getvalue())
        # The first section (dataflow_patterns) should be None due to error
        assert data["dataflow_patterns"] is None


class TestConfigSaysWhatSecurityAnalysisRuns:
    """``config LANG`` answers "what security analysis runs for this language".

    The text view used to print rule counts for three YAML sections and say
    nothing about taint: whether the language has sources and sinks, whether a
    flow is followed by value or by call path, and which rows are loaded.
    """

    @staticmethod
    def _run(language: str, fmt: str) -> str:
        args = FakeArgs()
        args.language = language
        args.format = fmt
        buf = StringIO()
        with patch("sys.stdout", buf), patch("sys.stderr", StringIO()):
            assert cmd_config(args) == 0
        return buf.getvalue()

    def test_json_carries_the_method_and_every_row(self) -> None:
        from hypergumbo_core.taint import load_builtin_taint_catalog

        facts = json.loads(self._run("python", "json"))["security_analysis"]
        assert facts["taint_method"] == "value"
        assert facts["io_catalogue"] == "provenance_declared"
        catalog = load_builtin_taint_catalog()
        assert sum(len(v) for v in facts["taint_sources"].values()) == len(
            catalog.sources_for_language("python"))
        assert sum(len(v) for v in facts["taint_sinks"].values()) == len(
            catalog.sinks_for_language("python"))
        assert "subprocess.run" in facts["taint_sinks"]["subprocess"]
        assert facts["io_overlays"]

    def test_a_call_path_language_says_so(self) -> None:
        facts = json.loads(self._run("cpp", "json"))["security_analysis"]
        assert facts["taint_method"] == "call_path"
        assert "not that the value flows" in facts["taint_method_meaning"]
        text = self._run("cpp", "text")
        assert "taint method: call_path" in text
        assert "means some chain reaches both" in " ".join(text.split())
        assert "I/O catalogue: in_progress" in text

    def test_a_language_with_no_catalogue_says_nothing_is_checked(self) -> None:
        facts = json.loads(self._run("php", "json"))["security_analysis"]
        assert facts["taint_method"] == "none"
        assert facts["io_catalogue"] == "unsupported"
        assert facts["taint_sources"] == {} and facts["taint_sinks"] == {}
        text = self._run("php", "text")
        assert "taint method: none" in text
        assert "is not checked" in text

    def test_text_names_rows_and_counts_the_rest(self) -> None:
        text = self._run("python", "text")
        assert "security_analysis:" in text
        assert "taint method: value" in text
        assert "  taint sources: " in text and "  taint sinks: " in text
        line = next(ln for ln in text.splitlines() if ln.startswith("    subprocess ("))
        assert "more)" in line and "subprocess." in line
        assert "--format json lists every row" in text

    def test_yaml_carries_the_section(self) -> None:
        import yaml

        data = yaml.safe_load(self._run("go", "yaml"))
        assert data["security_analysis"]["taint_method"] == "value"
