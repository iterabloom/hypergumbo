# SPDX-License-Identifier: AGPL-3.0-or-later
"""Precedence resolution for backend opt-in (ADR-0045 ruling 4, INV-*).

The flag must outrank the environment in both directions: if ``--backend
tree-sitter`` did not disable a backend enabled via the environment, the
opt-out the tool advertises in its own warning would be inert and the run
would execute the analysed repo's ``build.rs`` anyway.

The distinction these tests pin hardest is **explicit-off vs no-opinion**.
Both resolve to "do not run the backend" when no lower tier speaks, so a test
suite that only checked the boolean outcome would pass with the two collapsed —
even though an explicit ``HYPERGUMBO_RUST_ANALYZER=0`` would then lose to a
lower tier (a trust grant; for scip-python, a config file) that says on. The three-valued return
is the whole point of the module.
"""

from __future__ import annotations

import pytest

from hypergumbo_core.backend_selection import resolve_optin, resolved_backend_set

ENV = "HYPERGUMBO_RUST_ANALYZER"
#: The scip-typescript and scip-go backends are on by default and this machine
#: may have their binaries: the tests of the other arms' resolved set turn them
#: off, so that what they assert does not depend on what is installed where they run.
TS_AND_GO_OFF = {"HYPERGUMBO_SCIP_TYPESCRIPT": "0", "HYPERGUMBO_SCIP_GO": "0"}
#: The three that are on once installed, off: what is left is the Rust arm.
RUST_ONLY = {**TS_AND_GO_OFF, "HYPERGUMBO_SCIP_PYTHON": "0"}
ON = frozenset({"rust-analyzer", "rust_analyzer", "scip"})
OFF = frozenset({"tree-sitter", "tree_sitter", "default"})


def _resolve(flag=None, environ=None):
    return resolve_optin(
        flag_choice=flag,
        environ={} if environ is None else environ,
        env_var=ENV,
        on_flag_values=ON,
        off_flag_values=OFF,
    )


class TestTheFlagOutranksTheEnvironment:
    """The flag outranks the environment, in both directions."""

    def test_flag_off_beats_env_on(self) -> None:
        # The case that matters: HYPERGUMBO_RUST_ANALYZER=1 exported globally,
        # then opted out for one untrusted repo. Resolving True here would run
        # the repo's build.rs.
        assert _resolve(flag="tree-sitter", environ={ENV: "1"}) is False

    def test_flag_on_beats_env_off(self) -> None:
        assert _resolve(flag="rust-analyzer", environ={ENV: "0"}) is True

    @pytest.mark.parametrize("flag", sorted(OFF))
    def test_every_off_spelling_beats_env_on(self, flag: str) -> None:
        assert _resolve(flag=flag, environ={ENV: "1"}) is False

    @pytest.mark.parametrize("flag", sorted(ON))
    def test_every_on_spelling_beats_env_off(self, flag: str) -> None:
        assert _resolve(flag=flag, environ={ENV: "0"}) is True

    def test_case_and_whitespace_do_not_smuggle_a_flag_past_the_gate(self) -> None:
        assert _resolve(flag=" TREE-SITTER ", environ={ENV: "1"}) is False


class TestExplicitOffIsNotTheSameAsSilence:
    """The three-valued contract.

    ``None`` means no tier consulted so far expressed an opinion, so a
    lower-precedence tier (the trust record for rust-analyzer; project config,
    then user config for scip-python -- ADR-0045 ruling 4) is still entitled
    to decide. ``False`` means a tier said no and the lower tiers must not be
    asked. Collapsing them is the bug this module exists to prevent, and it is
    pinned here at the generic resolver.
    """

    def test_absent_env_is_no_opinion(self) -> None:
        assert _resolve(environ={}) is None

    def test_explicit_env_off_is_a_decision(self) -> None:
        assert _resolve(environ={ENV: "0"}) is False

    def test_a_flag_naming_neither_backend_is_no_opinion_at_the_flag_tier(
        self,
    ) -> None:
        # `--backend other` must fall THROUGH to the env var rather than
        # being read as a refusal; otherwise an unrecognised spelling would
        # silently override an explicit opt-in.
        assert _resolve(flag="other", environ={ENV: "1"}) is True
        assert _resolve(flag="other", environ={}) is None

    def test_no_flag_and_no_env_is_no_opinion(self) -> None:
        assert _resolve() is None


class TestEnvironmentParsingMatchesTheShippedGate:
    """The accepted truthy / falsy spellings are pinned.

    A resolver that quietly widened or narrowed the accepted set would change
    who has the backend enabled without anyone asking for it.
    """

    @pytest.mark.parametrize("raw", ["1", "true", "TRUE", "yes", "on", " 1 "])
    def test_truthy_spellings(self, raw: str) -> None:
        assert _resolve(environ={ENV: raw}) is True

    @pytest.mark.parametrize("raw", ["0", "false", "no", "off", " off "])
    def test_falsy_spellings(self, raw: str) -> None:
        assert _resolve(environ={ENV: raw}) is False

    @pytest.mark.parametrize("raw", ["", "garbage", "2", "maybe"])
    def test_unrecognised_values_fail_safe_to_off_not_to_silence(
        self, raw: str,
    ) -> None:
        # Deliberate: anything non-truthy is "not enabled". Resolving these to
        # None instead would let a lower tier turn the backend ON for a user
        # whose env var says something the parser did not understand. Fail
        # safe, and fail as a DECISION.
        assert _resolve(environ={ENV: raw}) is False


class TestTheResolvedBackendSet:
    """WI-givib: the set of opt-in backends that WILL RUN for a repository —
    the output of the precedence chain AND the binary being installed —
    is what the results cache must key on. It names what runs, not what
    was asked for: an opt-in with no binary on PATH falls through to the
    tree-sitter arm (WI-luvud), so it must key as tree-sitter-only."""

    def test_opted_in_and_installed_names_the_scip_arm(self, tmp_path) -> None:
        got = resolved_backend_set(
            repo_root=tmp_path, environ={ENV: "1", **RUST_ONLY}, is_available=lambda: True,
        )
        assert got == ("rust_analyzer",)

    def test_opted_in_but_not_installed_is_tree_sitter_only(self, tmp_path) -> None:
        got = resolved_backend_set(
            repo_root=tmp_path, environ={ENV: "1", **RUST_ONLY}, is_available=lambda: False,
        )
        assert got == ()

    def test_silent_tiers_are_tree_sitter_only(self, tmp_path) -> None:
        assert resolved_backend_set(repo_root=tmp_path, environ=RUST_ONLY, is_available=lambda: True) == ()

    def test_an_explicit_off_beats_env_on(self, tmp_path) -> None:
        got = resolved_backend_set(
            repo_root=tmp_path, environ={ENV: "1"}, flag_choice="tree-sitter",
            is_available=lambda: True,
        )
        assert got == ()

    def test_a_trust_grant_is_consulted_when_env_is_silent(self, tmp_path) -> None:
        from hypergumbo_core.backend_trust import record_decision
        from hypergumbo_core.analyze.registry import ensure_discovered

        ensure_discovered()
        environ = {"XDG_STATE_HOME": str(tmp_path / "state"), **RUST_ONLY}
        repo = tmp_path / "repo"
        repo.mkdir()
        record_decision(repo, "rust_analyzer", True, environ=environ)
        assert resolved_backend_set(repo_root=repo, environ=environ, is_available=lambda: True) == ("rust_analyzer",)

    def test_the_binary_check_is_not_consulted_when_not_opted_in(self, tmp_path) -> None:
        calls: list[int] = []

        def probe() -> bool:
            calls.append(1)
            return True

        assert resolved_backend_set(repo_root=tmp_path, environ={ENV: "0", **RUST_ONLY}, is_available=probe) == ()
        assert calls == []


# ---------------------------------------------------------------------------
# WI-nanom: the second opt-in backend, scip-python. It executes nothing, so
# ADR-0045 ruling 4's CONFIG tiers are consulted below the environment.
# ---------------------------------------------------------------------------


class TestTheScipPythonOptin:
    def _write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    @pytest.fixture(autouse=True)
    def a_non_executing_scip_backend(self):
        from hypergumbo_core.analyze import registry as reg
        from hypergumbo_core.analyze.base import AnalysisResult
        from hypergumbo_core.analyze.registry import (
            SPAN_ROLE_TOKEN, MergeAnchor, as_emitted, register_analyzer,
        )

        saved, saved_flag = dict(reg._ANALYZER_REGISTRY), reg._discovered
        reg._ANALYZER_REGISTRY.clear()
        reg._discovered = True
        register_analyzer("scip_python", languages=["python"], backend="scip", priority=45,
                          starts_programs_in_project=True,
                          merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN))(
            lambda root: AnalysisResult(symbols=[], edges=[], run=None))
        yield
        reg._ANALYZER_REGISTRY.clear()
        reg._ANALYZER_REGISTRY.update(saved)
        reg._discovered = saved_flag

    def test_the_flag_outranks_the_environment_both_ways(self) -> None:
        from hypergumbo_core.backend_selection import SCIP_PYTHON_ENV_VAR, resolve_scip_python_optin

        assert resolve_scip_python_optin(flag_choice="scip-python", environ={SCIP_PYTHON_ENV_VAR: "0"}) is True
        assert resolve_scip_python_optin(flag_choice="tree-sitter", environ={SCIP_PYTHON_ENV_VAR: "1"}) is False
        assert resolve_scip_python_optin(flag_choice="rust-analyzer", environ={}) is None  # the other backend's flag
        assert resolve_scip_python_optin(flag_choice=None, environ={SCIP_PYTHON_ENV_VAR: "yes"}) is True

    def test_the_config_tiers_are_consulted_below_the_environment(self, tmp_path) -> None:
        from hypergumbo_core.backend_selection import SCIP_PYTHON_ENV_VAR, resolve_scip_python_optin

        repo = tmp_path / "repo"
        repo.mkdir()
        self._write(tmp_path / "xdg" / "hypergumbo" / "config.toml", "[backends]\nscip_python = true\n")
        env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
        assert resolve_scip_python_optin(environ=env, repo_root=repo) is True
        assert resolve_scip_python_optin(environ={**env, SCIP_PYTHON_ENV_VAR: "0"}, repo_root=repo) is False
        assert resolve_scip_python_optin(environ=env) is None  # no repo, no config tier

    def test_the_analysed_repository_cannot_turn_it_on(self, tmp_path) -> None:
        """ADR-0045 ruling 3: scip-python's index run starts pip and python in
        the project, so the project tier may not carry its key. The file is
        refused (``run_survey`` reports it at exit 2); here the tier abstains."""
        from hypergumbo_core.backend_selection import resolve_scip_python_optin

        repo = tmp_path / "repo"
        env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
        self._write(repo / ".hypergumbo.toml", "[backends]\nscip_python = true\n")
        assert resolve_scip_python_optin(environ=env, repo_root=repo) is None

    def test_a_bad_config_file_is_no_opinion_here_the_cli_reports_it(self, tmp_path) -> None:
        """The gate runs deep inside the registry; run_survey validates the
        config before any analysis, so a bad file never reaches here in
        production — and if it does, the tier abstains rather than crashes."""
        from hypergumbo_core.backend_selection import resolve_scip_python_optin

        repo = tmp_path / "repo"
        self._write(repo / ".hypergumbo.toml", "[backends]\nscip_python = 'yes'\n")
        assert resolve_scip_python_optin(environ={"XDG_CONFIG_HOME": str(tmp_path / "xdg")}, repo_root=repo) is None

    def test_the_resolved_backend_set_names_both_arms_when_both_will_run(self, tmp_path) -> None:
        from hypergumbo_core.backend_selection import (
            RUST_ANALYZER_ENV_VAR, SCIP_PYTHON_ENV_VAR, resolved_backend_set,
        )

        env = {RUST_ANALYZER_ENV_VAR: "1", SCIP_PYTHON_ENV_VAR: "1", **TS_AND_GO_OFF}
        both = resolved_backend_set(repo_root=tmp_path, environ=env,
                                    is_available=lambda: True, is_scip_python_available=lambda: True)
        assert both == ("rust_analyzer", "scip_python")
        only_python = resolved_backend_set(repo_root=tmp_path, environ=env,
                                           is_available=lambda: False, is_scip_python_available=lambda: True)
        assert only_python == ("scip_python",)
        not_installed = resolved_backend_set(repo_root=tmp_path, environ=env,
                                             is_available=lambda: False, is_scip_python_available=lambda: False)
        assert not_installed == ()

    def test_the_default_rust_probe_is_the_real_one(self, tmp_path, monkeypatch) -> None:
        """The rust twin of the python test below. Every other rust test here
        injects ``is_available``, so without this one the default-probe branch
        would be covered only when some OTHER test in the same xdist worker had
        left HYPERGUMBO_RUST_ANALYZER=1 set before a production call — coverage
        that depends on test order."""
        import hypergumbo_core.rust_analyzer_install as install

        monkeypatch.setattr(install, "is_rust_analyzer_available", lambda **_: True)
        assert resolved_backend_set(repo_root=tmp_path, environ={ENV: "1", **RUST_ONLY}) == ("rust_analyzer",)
        monkeypatch.setattr(install, "is_rust_analyzer_available", lambda **_: False)
        assert resolved_backend_set(repo_root=tmp_path, environ={ENV: "1", **RUST_ONLY}) == ()

    def test_the_default_python_probe_is_the_real_one(self, tmp_path, monkeypatch) -> None:
        import hypergumbo_core.scip_python_install as install
        from hypergumbo_core.backend_selection import SCIP_PYTHON_ENV_VAR, resolved_backend_set

        monkeypatch.setattr(install, "is_scip_python_available", lambda **_: True)
        assert resolved_backend_set(
            repo_root=tmp_path, environ={SCIP_PYTHON_ENV_VAR: "1", **TS_AND_GO_OFF}) == ("scip_python",)
        monkeypatch.setattr(install, "is_scip_python_available", lambda **_: False)
        assert resolved_backend_set(repo_root=tmp_path, environ={SCIP_PYTHON_ENV_VAR: "1", **TS_AND_GO_OFF}) == ()
