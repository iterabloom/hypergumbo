# SPDX-License-Identifier: AGPL-3.0-or-later
"""The registered ``scip_python`` analyzer: registration, skip, failure codes, success."""
from __future__ import annotations

from pathlib import Path

import pytest
from google.protobuf.message import DecodeError

from hypergumbo_core.analyze.registry import (
    SPAN_ROLE_TOKEN,
    MergeAnchor,
    ensure_discovered,
    get_analyzer,
    incumbent_first,
    merge_participants,
)
from hypergumbo_core.pass_silence import (
    BACKEND_DISABLED,
    DEPENDENCY_UNAVAILABLE,
    PASS_CRASHED,
    UNREPORTED,
)
from hypergumbo_lang_scip_python.analyzer import (
    analyze_python_with_scip,
    analyze_python_with_scip_impl,
)
from hypergumbo_lang_scip_python.invoke import (
    ScipPythonInvocationFailed,
    ScipPythonNoOutput,
    ScipPythonNotInstalled,
)

from recorded_scip_python_0_6_6 import sample_project_index_bytes


class TestRegistration:
    def test_it_is_a_second_non_executing_backend_for_python(self) -> None:
        ensure_discovered()
        a = get_analyzer("scip_python")
        assert a is not None
        assert (a.backend, a.languages, a.executes_analysed_code, a.priority) == ("scip", ["python"], False, 45)
        assert isinstance(a.merge, MergeAnchor) and a.merge.span_role == SPAN_ROLE_TOKEN
        assert a.merge.name_key("Shape.area") == "Shape.area"  # as emitted

    def test_the_syntax_arm_is_the_incumbent(self) -> None:
        ensure_discovered()
        assert [a.name for a in incumbent_first(merge_participants("python"))] == ["python", "scip_python"]


class TestTheGateOff:
    def test_disabled_is_an_honest_skip(self, tmp_path: Path) -> None:
        result = analyze_python_with_scip_impl(tmp_path, gate=lambda **kw: False)
        assert result.skipped is True and result.skip_reason_code == BACKEND_DISABLED

    def test_the_registered_entry_point_uses_the_real_gate(self, tmp_path: Path) -> None:
        result = analyze_python_with_scip(tmp_path)  # no env, no config: off
        assert result.skipped is True and result.skip_reason_code == BACKEND_DISABLED


class TestFailuresKeepTheirCode:
    @pytest.mark.parametrize("exc, code", [
        (ScipPythonNotInstalled("gone"), DEPENDENCY_UNAVAILABLE),
        (ScipPythonInvocationFailed("died", b"", returncode=1), PASS_CRASHED),
        (ScipPythonNoOutput("nothing", b""), UNREPORTED),
        (DecodeError("truncated"), PASS_CRASHED),
    ])
    def test_each_failure_is_a_skip_with_its_own_code(self, tmp_path: Path, exc, code) -> None:
        logged: list[str] = []

        def invoke(project, *, cwd, project_name):
            raise exc

        result = analyze_python_with_scip_impl(tmp_path, gate=lambda **kw: True, invoke=invoke, log=logged.append)
        assert result.skipped is True and result.skip_reason_code == code
        assert logged and "scip-python backend did not run" in logged[0]


class TestSuccess:
    def test_the_recording_translates_into_a_run_that_owns_every_record(self, tmp_path: Path) -> None:
        seen: dict = {}

        def invoke(project, *, cwd, project_name):
            seen["cwd_exists"] = Path(cwd).is_dir()
            seen["project_name"] = project_name
            return sample_project_index_bytes()

        result = analyze_python_with_scip_impl(tmp_path, gate=lambda **kw: True, invoke=invoke)
        assert result.skipped is False and result.run is not None
        assert seen == {"cwd_exists": True, "project_name": tmp_path.name}
        assert result.symbols and all(s.origin_run_id == result.run.execution_id for s in result.symbols)
        assert result.edges and all(e.origin_run_id == result.run.execution_id for e in result.edges)

    def test_no_symbols_on_a_python_repo_is_a_warning_not_a_skip(self, tmp_path: Path) -> None:
        (tmp_path / "a.py").write_text("x = 1\n")
        logged: list[str] = []
        result = analyze_python_with_scip_impl(
            tmp_path, gate=lambda **kw: True, invoke=lambda p, *, cwd, project_name: b"",
            translate=lambda b, *, run_id, log=None: ([], []), log=logged.append,
        )
        assert result.skipped is False and result.run is not None and result.symbols == []
        assert logged and "produced no symbols" in logged[0]
        # Not ``no_candidate_construct``: that says the files were read and held
        # nothing, and it is routine, so the [passes] line never names it. An
        # index with no symbols for a tree with Python in it is CANNOT-DETERMINE
        # (WI-nijod: every run indexed an empty scratch dir and looked clean).
        assert result.run.silence_reason == UNREPORTED

    def test_a_missing_binary_warning_carries_the_install_steps(self, tmp_path: Path) -> None:
        """A backend switched on by config, not the flag, never passes the CLI's
        exit-2 gate, so this warning is where that user learns how to install."""
        logged: list[str] = []
        analyze_python_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append,
            invoke=lambda p, *, cwd, project_name: (_ for _ in ()).throw(ScipPythonNotInstalled("gone")),
        )
        assert len(logged) == 1
        assert "did not run" in logged[0] and "hypergumbo install-backend scip-python" in logged[0]

    def test_a_refused_binary_says_why_and_carries_no_install_steps(self, tmp_path: Path) -> None:
        """Installing does not help when the answer is the repository's own."""
        from hypergumbo_lang_scip_python.invoke import ScipPythonRefused

        logged: list[str] = []
        result = analyze_python_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append,
            invoke=lambda p, *, cwd, project_name: (_ for _ in ()).throw(
                ScipPythonRefused("'scip-python' resolves inside the analysed repository (x)")),
        )
        assert result.skip_reason_code == DEPENDENCY_UNAVAILABLE
        assert len(logged) == 1 and "inside the analysed repository" in logged[0]
        assert "install-backend" not in logged[0]

    def test_other_failures_carry_no_install_steps(self, tmp_path: Path) -> None:
        logged: list[str] = []
        analyze_python_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append,
            invoke=lambda p, *, cwd, project_name: (_ for _ in ()).throw(
                ScipPythonInvocationFailed("exit 1", b"boom", returncode=1)),
        )
        assert len(logged) == 1 and "--version" not in logged[0]

    @pytest.mark.parametrize("exc", [
        ScipPythonInvocationFailed("scip-python index exited 1 on repo", b"trace\nError: no python\n", returncode=1),
        ScipPythonNoOutput("scip-python index exited 0 but wrote no index.scip", b"Error: no python\n"),
    ])
    def test_the_warning_carries_what_the_tool_printed_last(
        self, tmp_path: Path, exc: Exception,
    ) -> None:
        """"exited 1" alone sends the user to run the tool by hand to learn why."""
        logged: list[str] = []
        result = analyze_python_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append,
            invoke=lambda p, *, cwd, project_name: (_ for _ in ()).throw(exc),
        )
        assert len(logged) == 1
        assert logged[0].endswith(f"{exc} | stderr-tail: " + exc.stderr.decode().rstrip())
        # the map's skip reason keeps the bare message
        assert result.skip_reason == f"scip-python backend: {exc}"

    def test_a_failure_that_printed_nothing_carries_no_tail(self, tmp_path: Path) -> None:
        logged: list[str] = []
        analyze_python_with_scip_impl(
            tmp_path, gate=lambda **kw: True, log=logged.append,
            invoke=lambda p, *, cwd, project_name: (_ for _ in ()).throw(
                ScipPythonInvocationFailed("exit 1", b"", returncode=1)),
        )
        assert len(logged) == 1 and "stderr-tail" not in logged[0]

    def test_the_default_warning_channel_is_a_user_warning(self, tmp_path: Path) -> None:
        with pytest.warns(UserWarning, match="did not run"):
            analyze_python_with_scip_impl(
                tmp_path, gate=lambda **kw: True,
                invoke=lambda p, *, cwd, project_name: (_ for _ in ()).throw(ScipPythonNotInstalled("gone")),
            )


def test_the_scratch_dir_comes_from_the_tmp_artifact_zone(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """INV-tusos: the index output directory is the ``tmp_artifact`` wrapper's,
    not a raw ``tempfile.TemporaryDirectory`` outside every zone."""
    import contextlib

    import hypergumbo_lang_scip_python.analyzer as analyzer_mod

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    prefixes: list[object] = []

    @contextlib.contextmanager
    def zone_dir(*, prefix=None):
        prefixes.append(prefix)
        yield str(scratch)

    monkeypatch.setattr(analyzer_mod, "tmp_artifact_dir", zone_dir)
    cwds: list[Path] = []

    def invoke(project, *, cwd, project_name):
        cwds.append(cwd)
        return b""

    analyze_python_with_scip_impl(
        tmp_path, gate=lambda **kw: True, invoke=invoke,
        translate=lambda b, *, run_id, log=None: ([], []), log=lambda m: None,
    )
    assert prefixes == ["hypergumbo-scip-python-"]
    assert cwds == [scratch]
