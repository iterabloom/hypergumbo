# SPDX-License-Identifier: AGPL-3.0-or-later
"""User and project configuration files (ADR-0045 rulings 1, 2, 3).

The rule these tests exist to enforce is not "config files work" — it is
**which facts are allowed to live in a config file at all**. hypergumbo has
one setting whose value is a grant of arbitrary code execution (the SCIP
backend indexes by running the analysed crate's ``build.rs`` as the invoking
user), and ``~/.config`` is a directory people deliberately sync between
machines and commit to dotfiles repositories. A trust grant that travels that
way is the global-environment-variable footgun with better syntax.

So the deny tests below are the load-bearing ones, and they are written to
fail loudly rather than quietly: a rejected key raises, because a key that is
silently dropped teaches the user it took effect.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.user_config import (
    ConfigError,
    load_layered_config,
    project_config_path,
    user_config_path,
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


class TestWhereTheFilesLive:
    def test_user_config_honours_xdg_config_home(self, tmp_path: Path) -> None:
        got = user_config_path(environ={"XDG_CONFIG_HOME": str(tmp_path)})
        assert got == tmp_path / "hypergumbo" / "config.toml"

    def test_user_config_falls_back_to_dot_config(self, tmp_path: Path) -> None:
        got = user_config_path(environ={}, home=tmp_path)
        assert got == tmp_path / ".config" / "hypergumbo" / "config.toml"

    def test_project_config_is_a_dotfile_at_the_repo_root(
        self, tmp_path: Path,
    ) -> None:
        # NOT `.hypergumbo/config.toml`: `.hypergumbo` is already an OUTPUT
        # artifact name carried in discovery.py's ignore list, and putting
        # config inside an ignored output directory invites a cleanup script
        # to delete it.
        assert project_config_path(tmp_path) == tmp_path / ".hypergumbo.toml"


class TestATrustGrantIsNeverAConfigKey:
    """ADR-0045 ruling 2 — rejected in EVERY tier, user config included.

    This is the one that stops the ADR being an elaborate way to re-create
    the problem it was written about.
    """

    @pytest.mark.parametrize("tier", ["user", "project"])
    def test_enabling_an_executing_backend_is_refused(
        self, tmp_path: Path, tier: str,
    ) -> None:
        body = "[backends]\nrust_analyzer = true\n"
        if tier == "user":
            cfg = _write(tmp_path / "xdg" / "hypergumbo" / "config.toml", body)
            environ = {"XDG_CONFIG_HOME": str(cfg.parent.parent)}
            repo = tmp_path / "repo"
            repo.mkdir()
        else:
            repo = tmp_path / "repo"
            _write(repo / ".hypergumbo.toml", body)
            environ = {"XDG_CONFIG_HOME": str(tmp_path / "empty")}

        with pytest.raises(ConfigError) as exc:
            load_layered_config(repo_root=repo, environ=environ)
        message = str(exc.value)
        assert "rust_analyzer" in message
        # The error must say WHERE the setting belongs instead, or the user
        # simply deletes the line and goes back to the global env var.
        assert "trust" in message.lower()

    def test_disabling_an_executing_backend_is_also_refused(
        self, tmp_path: Path,
    ) -> None:
        """Even the safe direction is refused, deliberately.

        Allowing ``rust_analyzer = false`` would make the key look supported,
        and a user who set it to false today would reasonably expect true to
        work tomorrow. One rule is easier to hold than a directional one.
        """
        repo = tmp_path / "repo"
        _write(repo / ".hypergumbo.toml", "[backends]\nrust_analyzer = false\n")
        with pytest.raises(ConfigError):
            load_layered_config(
                repo_root=repo, environ={"XDG_CONFIG_HOME": str(tmp_path / "e")},
            )


class TestAProjectMayNotTrustItself:
    """ADR-0045 ruling 3 — the inversion of ADR-0016's overlay precedence.

    For catalogs, project-local outranks built-in and that is correct. For a
    security gate it is exactly backwards: a repository shipping its own
    "trust me" marker is the attack the gate exists to prevent. The two
    rulings currently forbid the same single key, which is why the test names
    the rule rather than the key — they will diverge the moment a second
    gated setting exists.
    """

    def test_a_security_gated_key_is_refused_from_the_project_tier(
        self, tmp_path: Path,
    ) -> None:
        repo = tmp_path / "repo"
        _write(repo / ".hypergumbo.toml", "[backends]\nrust_analyzer = true\n")
        with pytest.raises(ConfigError) as exc:
            load_layered_config(
                repo_root=repo, environ={"XDG_CONFIG_HOME": str(tmp_path / "e")},
            )
        assert ".hypergumbo.toml" in str(exc.value)


class TestOverlayPathsAreAnOrdinaryPreference:
    """The first real key: stop retyping --io-primitives on every invocation."""

    def test_user_tier_paths_are_read(self, tmp_path: Path) -> None:
        xdg = tmp_path / "xdg"
        _write(
            xdg / "hypergumbo" / "config.toml",
            'io_primitives = ["overlays/boto3.yaml"]\n',
        )
        repo = tmp_path / "repo"
        repo.mkdir()
        cfg = load_layered_config(
            repo_root=repo, environ={"XDG_CONFIG_HOME": str(xdg)},
        )
        assert cfg.io_primitives == [
            xdg / "hypergumbo" / "overlays" / "boto3.yaml",
        ]

    def test_relative_paths_resolve_against_their_own_config_file(
        self, tmp_path: Path,
    ) -> None:
        """A project path must not resolve against the user's home.

        Two tiers with relative paths is exactly where a single "resolve
        against cwd" rule silently picks the wrong file.
        """
        repo = tmp_path / "repo"
        _write(repo / ".hypergumbo.toml", 'io_primitives = ["ov.yaml"]\n')
        cfg = load_layered_config(
            repo_root=repo, environ={"XDG_CONFIG_HOME": str(tmp_path / "e")},
        )
        assert cfg.in_repo_io_primitives == [repo / "ov.yaml"]

    def test_the_project_tier_is_kept_apart_from_the_user_tier(
        self, tmp_path: Path,
    ) -> None:
        """ADR-0061 ruling 4 (INV-hamin): the project tier's catalogue paths
        are IN-REPO data, which loads only on opt-in, so they never merge into
        the user's list -- the opt-in gate needs them separate to gate them."""
        xdg = tmp_path / "xdg"
        _write(xdg / "hypergumbo" / "config.toml", 'io_primitives = ["u.yaml"]\n')
        repo = tmp_path / "repo"
        _write(repo / ".hypergumbo.toml", 'io_primitives = ["p.yaml"]\n')
        cfg = load_layered_config(
            repo_root=repo, environ={"XDG_CONFIG_HOME": str(xdg)},
        )
        assert cfg.io_primitives == [xdg / "hypergumbo" / "u.yaml"]
        assert cfg.in_repo_io_primitives == [repo / "p.yaml"]


class TestFailuresAreLoud:
    def test_missing_files_are_not_an_error(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        cfg = load_layered_config(
            repo_root=repo, environ={"XDG_CONFIG_HOME": str(tmp_path / "nope")},
        )
        assert cfg.io_primitives == []

    def test_malformed_toml_names_the_file(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        _write(repo / ".hypergumbo.toml", "io_primitives = [unclosed\n")
        with pytest.raises(ConfigError) as exc:
            load_layered_config(
                repo_root=repo, environ={"XDG_CONFIG_HOME": str(tmp_path / "e")},
            )
        assert ".hypergumbo.toml" in str(exc.value)

    def test_an_unknown_key_is_refused_rather_than_ignored(
        self, tmp_path: Path,
    ) -> None:
        """Deliberate, and it has a cost worth naming.

        Silently ignoring an unrecognised key is how a user spends an
        afternoon believing a setting is in effect. The cost is forward
        compatibility: an older hypergumbo reading a config written for a
        newer one will refuse it rather than degrade. ADR-0045 OQ4 (schema
        versioning) is where that gets resolved; until it does, loud is the
        safer of the two failure modes.
        """
        repo = tmp_path / "repo"
        _write(repo / ".hypergumbo.toml", 'not_a_setting = "x"\n')
        with pytest.raises(ConfigError) as exc:
            load_layered_config(
                repo_root=repo, environ={"XDG_CONFIG_HOME": str(tmp_path / "e")},
            )
        assert "not_a_setting" in str(exc.value)

    def test_a_wrongly_typed_value_names_the_key_and_the_type(
        self, tmp_path: Path,
    ) -> None:
        repo = tmp_path / "repo"
        _write(repo / ".hypergumbo.toml", 'io_primitives = "not-a-list"\n')
        with pytest.raises(ConfigError) as exc:
            load_layered_config(
                repo_root=repo, environ={"XDG_CONFIG_HOME": str(tmp_path / "e")},
            )
        assert "io_primitives" in str(exc.value)


class TestTheConfigTierActuallyReachesTheOverlayResolver:
    """The wiring, tested separately from the loader.

    A loader that parses perfectly and a resolver that never calls it is the
    failure mode this project has paid for before ("a predicate is inert
    until its call sites pass it"), so the two halves get separate tests and
    this one asserts the join.
    """

    def _resolve(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, opt_in: bool,
    ) -> "list[Path]":
        import argparse

        from hypergumbo_core.cli import _resolve_io_overlay_layers

        repo = tmp_path / "repo"
        _write(repo / ".hypergumbo.toml", 'io_primitives = ["from_project.yaml"]\n')
        xdg = tmp_path / "xdg"
        _write(
            xdg / "hypergumbo" / "config.toml",
            'io_primitives = ["from_user.yaml"]\n',
        )
        monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
        loaded, _omitted = _resolve_io_overlay_layers(
            argparse.Namespace(io_primitives=["from_flag.yaml"],
                               in_repo_catalogues=opt_in),
            [Path("from_claims.yaml")],
            repo_root=repo,
        )
        return [p for p, _ in loaded]

    def test_the_project_tier_is_not_loaded_without_an_opt_in(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """ADR-0061 ruling 4 (INV-hamin): the repository's own catalogue
        data waits for the operator."""
        got = self._resolve(tmp_path, monkeypatch, opt_in=False)
        assert [p.name for p in got] == [
            "from_user.yaml", "from_claims.yaml", "from_flag.yaml",
        ]

    def test_config_paths_land_below_claims_and_flag_paths(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        got = self._resolve(tmp_path, monkeypatch, opt_in=True)
        # Ascending precedence: user < project < claims < flag.
        assert [p.name for p in got] == [
            "from_user.yaml",
            "from_project.yaml",
            "from_claims.yaml",
            "from_flag.yaml",
        ]

    def test_no_repo_root_means_no_config_tiers_rather_than_a_crash(
        self,
    ) -> None:
        import argparse

        from hypergumbo_core.cli import _resolve_io_overlay_layers

        got = _resolve_io_overlay_layers(argparse.Namespace(io_primitives=[]))
        assert got == ([], [])


class TestARejectedSettingExitsCleanly:
    """A traceback is not an error message.

    The two cases that reach here are a typo and a repository trying to grant
    itself execution rights; both deserve a sentence, and the second deserves
    one that says where the setting does belong.
    """

    def test_a_trust_key_in_project_config_exits_two_with_a_reason(
        self, tmp_path, capsys,
    ) -> None:
        from hypergumbo_core.cli import _load_config_or_exit

        repo = tmp_path / "repo"
        _write(repo / ".hypergumbo.toml", "[backends]\nrust_analyzer = true\n")
        import os

        prior = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = str(tmp_path / "empty")
        try:
            with pytest.raises(SystemExit) as exc:
                _load_config_or_exit(repo)
        finally:
            if prior is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = prior
        assert exc.value.code == 2
        err = capsys.readouterr().err
        assert "rust_analyzer" in err
        assert "trust" in err.lower()

    def test_a_clean_repo_returns_a_config_rather_than_exiting(
        self, tmp_path,
    ) -> None:
        from hypergumbo_core.cli import _load_config_or_exit

        repo = tmp_path / "repo"
        repo.mkdir()
        import os

        prior = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = str(tmp_path / "empty")
        try:
            assert _load_config_or_exit(repo).io_primitives == []
        finally:
            if prior is None:
                os.environ.pop("XDG_CONFIG_HOME", None)
            else:
                os.environ["XDG_CONFIG_HOME"] = prior


class TestTheTrustDenyListIsDerivedFromTheRegistry:
    """ADR-0045 §5 / ADR-0057 §10 (WI-hohuh): ``executes_analysed_code`` is a
    per-backend DECLARATION on ``@register_analyzer``; the set of keys no
    config tier may carry is derived from it. Before this the set was a
    hardcoded ``frozenset({"rust_analyzer"})`` — exactly the list ADR-0045
    said the next backend must not depend on someone remembering to update.
    """

    @pytest.fixture(autouse=True)
    def isolated_registry(self):
        from hypergumbo_core.analyze import registry as reg

        saved, saved_flag = dict(reg._ANALYZER_REGISTRY), reg._discovered
        reg._ANALYZER_REGISTRY.clear()
        reg._discovered = True  # nothing to discover; the test registers
        yield
        reg._ANALYZER_REGISTRY.clear()
        reg._ANALYZER_REGISTRY.update(saved)
        reg._discovered = saved_flag

    def test_a_declared_executing_backend_is_refused_from_config(self, tmp_path: Path) -> None:
        from hypergumbo_core.analyze.base import AnalysisResult
        from hypergumbo_core.analyze.registry import register_analyzer

        @register_analyzer("fakeexec", languages=["python"], executes_analysed_code=True)
        def _fake(repo_root: Path) -> AnalysisResult:
            return AnalysisResult(symbols=[], edges=[], run=None)  # pragma: no cover

        repo = tmp_path / "repo"
        _write(repo / ".hypergumbo.toml", "[backends]\nfakeexec = true\n")
        with pytest.raises(ConfigError) as exc:
            load_layered_config(
                repo_root=repo, environ={"XDG_CONFIG_HOME": str(tmp_path / "e")},
            )
        assert "fakeexec" in str(exc.value)
        assert "trust" in str(exc.value).lower()

    def test_a_backend_that_is_not_declared_executing_is_merely_unknown(self, tmp_path: Path) -> None:
        """With the SCIP package absent, ``backends.rust_analyzer`` is an
        unknown setting, not a trust key — still refused, fail-closed, but the
        message must not claim a trust store for a backend that is not there."""
        repo = tmp_path / "repo"
        _write(repo / ".hypergumbo.toml", "[backends]\nrust_analyzer = true\n")
        with pytest.raises(ConfigError) as exc:
            load_layered_config(
                repo_root=repo, environ={"XDG_CONFIG_HOME": str(tmp_path / "e")},
            )
        message = str(exc.value)
        assert "unknown setting" in message
        assert "trust" not in message.lower()


class TestANonExecutingBackendIsAnOrdinaryPreference:
    """ADR-0045 ruling 5, the other half (WI-nanom): a backend that declares
    ``executes_analysed_code=False`` and is an alternative arm (``scip``) may
    be enabled from EITHER config tier with ``[backends] <name> = true`` — a
    preference, not a trust grant. The allow-list is derived from the
    registry the same way the deny-list is."""

    @pytest.fixture(autouse=True)
    def isolated_registry(self):
        from hypergumbo_core.analyze import registry as reg
        from hypergumbo_core.analyze.base import AnalysisResult
        from hypergumbo_core.analyze.registry import (
            SPAN_ROLE_TOKEN, MergeAnchor, as_emitted, register_analyzer,
        )

        saved, saved_flag = dict(reg._ANALYZER_REGISTRY), reg._discovered
        reg._ANALYZER_REGISTRY.clear()
        reg._discovered = True
        register_analyzer("scip_python", languages=["python"], backend="scip",
                          starts_programs_in_project=True,
                          merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN))(
            lambda root: AnalysisResult(symbols=[], edges=[], run=None))
        register_analyzer("fakepref", languages=["python"], backend="scip",
                          merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN))(
            lambda root: AnalysisResult(symbols=[], edges=[], run=None))
        register_analyzer("fakeexec", languages=["python"], backend="scip", executes_analysed_code=True)(
            lambda root: AnalysisResult(symbols=[], edges=[], run=None))
        yield
        reg._ANALYZER_REGISTRY.clear()
        reg._ANALYZER_REGISTRY.update(saved)
        reg._discovered = saved_flag

    def test_it_is_read_from_both_tiers_project_winning(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        _write(tmp_path / "x" / "hypergumbo" / "config.toml", "[backends]\nfakepref = true\n")
        env = {"XDG_CONFIG_HOME": str(tmp_path / "x")}
        assert load_layered_config(repo_root=repo, environ=env).backends == {"fakepref": True}
        _write(repo / ".hypergumbo.toml", "[backends]\nfakepref = false\n")
        assert load_layered_config(repo_root=repo, environ=env).backends == {"fakepref": False}

    def test_one_that_starts_programs_in_the_project_is_read_from_the_user_tier(
        self, tmp_path: Path,
    ) -> None:
        _write(tmp_path / "x" / "hypergumbo" / "config.toml", "[backends]\nscip_python = true\n")
        env = {"XDG_CONFIG_HOME": str(tmp_path / "x")}
        assert load_layered_config(repo_root=tmp_path / "repo", environ=env).backends == {
            "scip_python": True}

    @pytest.mark.parametrize("value", ["true", "false"])
    def test_one_that_starts_programs_in_the_project_is_refused_from_the_project_tier(
        self, tmp_path: Path, value: str,
    ) -> None:
        """ADR-0045 ruling 3: a key, whatever its value. Control: the same
        line for a backend that starts nothing in the project loads."""
        repo = tmp_path / "repo"
        env = {"XDG_CONFIG_HOME": str(tmp_path / "x")}
        _write(repo / ".hypergumbo.toml", f"[backends]\nfakepref = {value}\n")
        assert load_layered_config(repo_root=repo, environ=env).backends == {"fakepref": value == "true"}
        _write(repo / ".hypergumbo.toml", f"[backends]\nscip_python = {value}\n")
        with pytest.raises(ConfigError) as exc:
            load_layered_config(repo_root=repo, environ=env)
        message = str(exc.value)
        assert str(repo / ".hypergumbo.toml") in message and "'backends.scip_python'" in message
        assert "cannot be set by the repository being analysed" in message
        assert "your own config.toml" in message

    def test_it_must_be_a_bool(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        _write(tmp_path / "x" / "hypergumbo" / "config.toml", "[backends]\nscip_python = 'on'\n")
        with pytest.raises(ConfigError, match=r"backends\.scip_python.*bool"):
            load_layered_config(repo_root=repo, environ={"XDG_CONFIG_HOME": str(tmp_path / "x")})

    def test_the_executing_one_beside_it_is_still_a_trust_key(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        _write(repo / ".hypergumbo.toml", "[backends]\nfakeexec = true\n")
        with pytest.raises(ConfigError, match="trust"):
            load_layered_config(repo_root=repo, environ={"XDG_CONFIG_HOME": str(tmp_path / "x")})

    def test_the_allow_list_is_derived_from_the_registry(self) -> None:
        from hypergumbo_core.analyze.registry import config_optin_backends

        from hypergumbo_core.user_config import project_forbidden_settings

        assert config_optin_backends() == frozenset({"scip_python", "fakepref"})
        assert project_forbidden_settings() == frozenset(
            {"backends.scip_python", "backends.fakeexec"})


class TestAnUnknownKeyNamesItsLikelyCause:
    """An unknown key stays an error (fail closed: a later key may be a
    withholding gate, and a warning would let an older hypergumbo skip it
    silently). What changes is the message: when a repository adopts a key
    a newer hypergumbo added, the likeliest cause is an older hypergumbo, so
    the refusal says so and says which version this is.

    The version is read from the package at the time of the refusal, never
    written into the message: the monkeypatched ``__version__`` below is what
    the message must carry."""

    @pytest.fixture
    def fake_version(self, monkeypatch: pytest.MonkeyPatch) -> str:
        import hypergumbo_core

        monkeypatch.setattr(hypergumbo_core, "__version__", "0.0.0-probe")
        return "0.0.0-probe"

    def _refusal(self, tmp_path: Path, text: str, *, user_tier: bool = False) -> str:
        repo = tmp_path / "repo"
        repo.mkdir(parents=True, exist_ok=True)
        xdg = tmp_path / "xdg"
        target = xdg / "hypergumbo" / "config.toml" if user_tier else repo / ".hypergumbo.toml"
        _write(target, text)
        with pytest.raises(ConfigError) as exc:
            load_layered_config(repo_root=repo, environ={"XDG_CONFIG_HOME": str(xdg)})
        return str(exc.value)

    def test_a_project_tier_unknown_key_names_a_newer_hypergumbo(
        self, tmp_path: Path, fake_version: str,
    ) -> None:
        message = self._refusal(tmp_path, 'withhold_secrets = true\n')
        assert "unknown setting 'withhold_secrets'" in message
        assert "may need a newer hypergumbo" in message
        assert f"this is hypergumbo {fake_version}" in message

    def test_a_user_tier_unknown_key_names_it_too(
        self, tmp_path: Path, fake_version: str,
    ) -> None:
        """Same cause: the user tier is the file people sync between
        machines, so a key written by a newer install reaches an older one."""
        message = self._refusal(tmp_path, 'withhold_secrets = true\n', user_tier=True)
        assert "config.toml" in message
        assert "may need a newer hypergumbo" in message
        assert fake_version in message

    def test_an_unknown_arbitrated_attribute_names_it(
        self, tmp_path: Path, fake_version: str,
    ) -> None:
        """A newer hypergumbo may arbitrate an attribute this one does not."""
        message = self._refusal(
            tmp_path, '[merge.prefer_by_attribute]\ncolour = ["scip"]\n',
        )
        assert "'colour' is not an arbitrated attribute" in message
        assert "may need a newer hypergumbo" in message
        assert fake_version in message

    def test_an_unknown_backend_names_both_causes(
        self, tmp_path: Path, fake_version: str,
    ) -> None:
        """A backend nothing declares is either a package that is not
        installed or a backend a newer hypergumbo added; the message names
        both and still does not claim a trust store."""
        message = self._refusal(tmp_path, "[backends]\nquantum = true\n")
        assert "unknown setting 'backends.quantum'" in message
        assert "provides backend 'quantum' may not be installed" in message
        assert "may need a newer hypergumbo" in message
        assert fake_version in message
        assert "trust" not in message.lower()

    def test_a_merge_order_naming_an_undeclared_backend_names_both_causes(
        self, tmp_path: Path, fake_version: str,
    ) -> None:
        message = self._refusal(tmp_path, '[merge]\nprefer = ["quantum"]\n')
        assert "names backend 'quantum'" in message
        assert "provides backend 'quantum' may not be installed" in message
        assert fake_version in message

    @pytest.mark.parametrize("text", [
        'trace_deps = 3\n',                     # wrong type
        'io_primitives = "one.yaml"\n',         # wrong type
        '[merge]\ncorroborated_confidence = 2\n',  # out of range
    ])
    def test_a_refusal_with_another_cause_does_not_blame_the_version(
        self, tmp_path: Path, text: str,
    ) -> None:
        """A wrong type or an out-of-range value is the file's own mistake in
        every version that knows the key; naming an upgrade there would send
        the reader the wrong way."""
        assert "newer hypergumbo" not in self._refusal(tmp_path, text)
