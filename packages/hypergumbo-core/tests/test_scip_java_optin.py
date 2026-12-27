# SPDX-License-Identifier: AGPL-3.0-or-later
"""The scip-java backend's opt-in, trust grant, install probe and steps, CLI arm and launch wrapper.

The backend is the fourth opt-in arm and the second, after rust-analyzer,
whose indexing EXECUTES the analysed repository's code: scip-java runs the
project's Maven or Gradle build. So it has rust-analyzer's tiers, not the
npm indexers': flag > environment > the per-repository trust grant, and no
config tier at all; ``--backend scip-java`` is gated on the wrapper package
and the launcher, with the install steps printed at exit 2; a grant is
revoked when any of the build's top-level files changes.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from unittest.mock import patch

import pytest

from hypergumbo_core.backend_selection import (
    RUST_ANALYZER_ENV_VAR,
    SCIP_JAVA_ENV_VAR,
    SCIP_PYTHON_ENV_VAR,
    SCIP_GO_ENV_VAR,
    SCIP_TYPESCRIPT_ENV_VAR,
    resolve_rust_analyzer_optin,
    resolve_scip_java_optin,
    resolved_backend_set,
)
from hypergumbo_core.backend_trust import (
    jvm_build_files,
    manifests_of,
    read_decision,
    record_decision,
)
from hypergumbo_core.cli import BACKEND_CHOICES, build_parser, main
from hypergumbo_core.install_steps import (
    COURSIER_REFERENCE,
    JDK_REFERENCE,
    SCIP_JAVA_REFERENCE,
    scip_java_install_steps,
)
from hypergumbo_core.scip_java_install import (
    SCIP_JAVA_BINARY,
    SCIP_JAVA_MAIN_CLASS,
    SCIP_JAVA_PINNED_VERSION,
    is_scip_java_available,
    is_scip_java_integration_installed,
)

ENV = SCIP_JAVA_ENV_VAR
#: The scip-typescript and scip-go backends are on by default and this machine
#: may have their binaries: a test of this arm's resolved set, which passes
#: ``environ`` itself (so no conftest pin reaches it), turns those backends off,
#: so that what it asserts does not depend on what is installed where it runs.
TS_AND_GO_OFF = {SCIP_TYPESCRIPT_ENV_VAR: "0", SCIP_GO_ENV_VAR: "0"}
HOME = Path("/home/u")
LOCAL_BIN_ON_PATH = {"PATH": "/usr/bin:/home/u/.local/bin"}


def _which(*present: str):
    def which(name: str) -> Optional[str]:
        return f"/usr/bin/{name}" if name in present else None
    return which


@dataclass
class _Completed:
    returncode: int = 0


@pytest.fixture
def a_registered_java_arm():
    """The trust store accepts a backend only when its registration declares
    that it executes the analysed code."""
    from hypergumbo_core.analyze import registry as reg
    from hypergumbo_core.analyze.base import AnalysisResult
    from hypergumbo_core.analyze.registry import (
        SPAN_ROLE_TOKEN, MergeAnchor, as_emitted, register_analyzer,
    )

    saved, saved_flag = dict(reg._ANALYZER_REGISTRY), reg._discovered
    reg._ANALYZER_REGISTRY.clear()
    reg._discovered = True
    register_analyzer("scip_java", languages=["java", "kotlin"], backend="scip", priority=45,
                      executes_analysed_code=True,
                      merge=MergeAnchor(name_key=as_emitted, span_role=SPAN_ROLE_TOKEN))(
        lambda root: AnalysisResult(symbols=[], edges=[], run=None))
    yield
    reg._ANALYZER_REGISTRY.clear()
    reg._ANALYZER_REGISTRY.update(saved)
    reg._discovered = saved_flag


class TestTheOptin:
    def test_the_flag_outranks_the_environment_both_ways(self) -> None:
        assert resolve_scip_java_optin(flag_choice="scip-java", environ={ENV: "0"}) is True
        assert resolve_scip_java_optin(flag_choice="tree-sitter", environ={ENV: "1"}) is False
        assert resolve_scip_java_optin(environ={ENV: "yes"}) is True
        assert resolve_scip_java_optin(environ={}) is None

    def test_another_backends_flag_says_nothing_about_this_one(self) -> None:
        assert resolve_scip_java_optin(flag_choice="scip-typescript", environ={}) is None
        assert resolve_rust_analyzer_optin(flag_choice="scip-java", environ={}) is None

    def test_a_trust_grant_is_the_durable_opt_in(
        self, tmp_path: Path, a_registered_java_arm: None,
    ) -> None:
        state = {"XDG_STATE_HOME": str(tmp_path / "state")}
        repo = tmp_path / "repo"
        repo.mkdir()
        assert resolve_scip_java_optin(environ=state, repo_root=repo) is None
        record_decision(repo, "scip_java", True, environ=state)
        assert resolve_scip_java_optin(environ=state, repo_root=repo) is True
        # The environment's explicit no is not overridden by the grant.
        assert resolve_scip_java_optin(environ={**state, ENV: "0"}, repo_root=repo) is False

    def test_a_config_file_cannot_turn_it_on(self, tmp_path: Path) -> None:
        """No config tier: a ``.hypergumbo.toml`` the analysed repository ships
        must never start its build."""
        repo = tmp_path / "repo"
        (repo).mkdir()
        (repo / ".hypergumbo.toml").write_text("[backends]\nscip_java = true\n")
        env = {"XDG_STATE_HOME": str(tmp_path / "state"), "XDG_CONFIG_HOME": str(tmp_path / "cfg")}
        assert resolve_scip_java_optin(environ=env, repo_root=repo) is None


def _write(root: Path, rel: str, text: str = "x\n") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


#: A multi-project Gradle build and a multi-module Maven build in one tree,
#: with every kind of file the build executes or reads, and its outputs.
_TREE = (
    "settings.gradle.kts", "build.gradle.kts", "app/build.gradle.kts", "lib/build.gradle",
    "lib/publish.gradle", "gradle/plugins.gradle.kts", "gradle.properties",
    "gradle/libs.versions.toml", "gradle/test.versions.toml",
    "gradle/wrapper/gradle-wrapper.properties", "gradle/wrapper/gradle-wrapper.jar",
    "gradlew", "gradlew.bat", "buildSrc/build.gradle.kts", "buildSrc/src/main/kotlin/Conv.kt",
    "build-logic/convention/src/main/kotlin/Lint.kt",
    "pom.xml", "core/pom.xml", "core/sub/pom.xml", "mvnw", "mvnw.cmd",
    ".mvn/extensions.xml", ".mvn/jvm.config", ".mvn/maven.config",
    ".mvn/wrapper/maven-wrapper.properties",
)
#: Never part of the build: sources, docs, and what a build writes.
_NOT_BUILD = (
    "app/src/main/java/App.java", "README.md", "gradle/README.md",
    "build/tmp/x.gradle.kts", "app/build/generated/y.gradle", "target/pom.xml",
    "core/target/classes/pom.xml", "buildSrc/build/kotlin-dsl/z.gradle.kts",
    ".gradle/8.0/w.gradle", "buildSrc/.gradle/v.gradle",
    "node_modules/m/pom.xml", ".git/hooks/pom.xml",
)


class TestTheTrustGrant:
    def test_the_named_patterns_are_the_revoking_ones(self) -> None:
        revoking, advisory = manifests_of("scip_java")
        assert {"pom.xml", "*.gradle", "*.gradle.kts", "gradle.properties", "gradlew",
                "gradle/wrapper/*", ".mvn/**", "buildSrc/**", "build-logic/**"} <= set(revoking)
        assert advisory == ()
        assert manifests_of("rust_analyzer") == (("build.rs",), ("Cargo.toml",))

    def test_every_build_file_of_the_tree_is_watched_and_nothing_else(self, tmp_path: Path) -> None:
        for rel in _TREE + _NOT_BUILD:
            _write(tmp_path, rel)
        assert jvm_build_files(tmp_path) == sorted(_TREE)

    def test_an_included_build_is_watched_wherever_settings_puts_it(self, tmp_path: Path) -> None:
        _write(tmp_path, "settings.gradle.kts",
               'pluginManagement { includeBuild("tools/conventions") }\nincludeBuild(\'../outside\')\n')
        _write(tmp_path, "tools/conventions/src/main/kotlin/A.kt")
        _write(tmp_path, "tools/conventions/build/out.kt")
        _write(tmp_path, "tools/other/B.kt")
        assert jvm_build_files(tmp_path) == [
            "settings.gradle.kts", "tools/conventions/src/main/kotlin/A.kt"]

    def test_a_groovy_include_build_is_read_too(self, tmp_path: Path) -> None:
        _write(tmp_path, "settings.gradle", "includeBuild 'plugins'\n")
        _write(tmp_path, "plugins/src/P.groovy")
        assert jvm_build_files(tmp_path) == ["plugins/src/P.groovy", "settings.gradle"]

    def test_a_symlinked_directory_is_named_not_followed(self, tmp_path: Path) -> None:
        _write(tmp_path / "elsewhere", "pom.xml")
        repo = tmp_path / "repo"
        _write(repo, "pom.xml")
        os.symlink(tmp_path / "elsewhere", repo / "buildSrc")
        os.symlink(tmp_path / "elsewhere", repo / "docs")
        assert jvm_build_files(repo) == ["buildSrc", "pom.xml"]

    def test_a_symlink_is_hashed_by_its_target_even_when_dangling(
        self, tmp_path: Path, a_registered_java_arm: None,
    ) -> None:
        state = {"XDG_STATE_HOME": str(tmp_path / "state")}
        repo = tmp_path / "repo"
        _write(repo, "real.xml")
        _write(repo, "twin.xml")  # the same bytes: only the link's target differs
        os.symlink("real.xml", repo / "pom.xml")
        record_decision(repo, "scip_java", True, environ=state)
        (repo / "pom.xml").unlink()
        os.symlink("twin.xml", repo / "pom.xml")
        decision = read_decision(repo, "scip_java", environ=state)
        assert decision is not None and decision.build_changed and not decision.granted
        (repo / "pom.xml").unlink()
        os.symlink("missing.xml", repo / "pom.xml")
        decision = read_decision(repo, "scip_java", environ=state)
        assert decision is not None and decision.build_changed

    @pytest.mark.parametrize("changed", [
        "app/build.gradle.kts",             # a subproject's build script
        "buildSrc/src/main/kotlin/Conv.kt",  # buildSrc
        "core/sub/pom.xml",                  # a module of a multi-module pom
        "build-logic/convention/src/main/kotlin/Lint.kt",
        "gradle/libs.versions.toml", "gradle.properties", ".mvn/jvm.config", "mvnw.cmd",
    ])
    def test_a_change_to_any_build_file_revokes(
        self, tmp_path: Path, a_registered_java_arm: None, changed: str,
    ) -> None:
        state = {"XDG_STATE_HOME": str(tmp_path / "state")}
        repo = tmp_path / "repo"
        for rel in _TREE + _NOT_BUILD:
            _write(repo, rel)
        record_decision(repo, "scip_java", True, environ=state)
        for rel in _NOT_BUILD:  # the control: none of these revokes
            _write(repo, rel, "changed\n")
        decision = read_decision(repo, "scip_java", environ=state)
        assert decision is not None and decision.granted and not decision.build_changed
        _write(repo, changed, "changed\n")
        decision = read_decision(repo, "scip_java", environ=state)
        assert decision is not None and decision.build_changed and not decision.granted

    @pytest.mark.parametrize("change", ["add", "remove", "rename"])
    def test_a_build_file_appearing_leaving_or_moving_revokes(
        self, tmp_path: Path, a_registered_java_arm: None, change: str,
    ) -> None:
        """Paths are in the digest, and a tree with no build file has a digest
        too, so a build script that appears later is a change."""
        state = {"XDG_STATE_HOME": str(tmp_path / "state")}
        repo = tmp_path / "repo"
        repo.mkdir()
        if change != "add":
            _write(repo, "a/build.gradle")
        record_decision(repo, "scip_java", True, environ=state)
        if change == "add":
            _write(repo, "a/build.gradle")
        elif change == "remove":
            (repo / "a" / "build.gradle").unlink()
        else:
            (repo / "a").rename(repo / "b")
        decision = read_decision(repo, "scip_java", environ=state)
        assert decision is not None and decision.build_changed and not decision.granted

    def test_the_digest_does_not_depend_on_the_order_files_were_made(
        self, tmp_path: Path, a_registered_java_arm: None,
    ) -> None:
        state = {"XDG_STATE_HOME": str(tmp_path / "state")}
        first, second = tmp_path / "one", tmp_path / "two"
        for rel in _TREE:
            _write(first, rel, rel)
        for rel in reversed(_TREE):
            _write(second, rel, rel)
        assert (record_decision(first, "scip_java", True, environ=state).build_digest
                == record_decision(second, "scip_java", True, environ=state).build_digest)

    def test_rust_still_hashes_its_top_level_pair_only(self, tmp_path: Path) -> None:
        """Unchanged for Rust: a nested build.rs is not watched."""
        state = {"XDG_STATE_HOME": str(tmp_path / "state")}
        repo = tmp_path / "repo"
        _write(repo, "build.rs")
        _write(repo, "crates/a/build.rs")
        record_decision(repo, "rust_analyzer", True, environ=state)
        _write(repo, "crates/a/build.rs", "changed\n")
        decision = read_decision(repo, "rust_analyzer", environ=state)
        assert decision is not None and decision.granted
        _write(repo, "build.rs", "changed\n")
        decision = read_decision(repo, "rust_analyzer", environ=state)
        assert decision is not None and not decision.granted

    def test_a_changed_pom_revokes_and_an_untouched_one_does_not(
        self, tmp_path: Path, a_registered_java_arm: None,
    ) -> None:
        state = {"XDG_STATE_HOME": str(tmp_path / "state")}
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "pom.xml").write_text("<project/>\n")
        record_decision(repo, "scip_java", True, environ=state)
        decision = read_decision(repo, "scip_java", environ=state)
        assert decision is not None and decision.granted and not decision.build_changed
        (repo / "pom.xml").write_text("<project><build/></project>\n")
        decision = read_decision(repo, "scip_java", environ=state)
        assert decision is not None and decision.recorded_grant and not decision.granted
        assert decision.build_changed

    def test_a_changed_wrapper_properties_file_revokes(
        self, tmp_path: Path, a_registered_java_arm: None,
    ) -> None:
        state = {"XDG_STATE_HOME": str(tmp_path / "state")}
        repo = tmp_path / "repo"
        props = repo / "gradle" / "wrapper" / "gradle-wrapper.properties"
        props.parent.mkdir(parents=True)
        props.write_text("distributionUrl=a\n")
        record_decision(repo, "scip_java", True, environ=state)
        props.write_text("distributionUrl=b\n")
        decision = read_decision(repo, "scip_java", environ=state)
        assert decision is not None and decision.build_changed and not decision.granted

    def test_the_cli_says_what_a_grant_runs_and_which_files_revoke(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str], a_registered_java_arm: None,
    ) -> None:
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "build.gradle.kts").write_text("plugins {}\n")
        assert main(["trust-backend", "scip_java", str(repo)]) == 0
        out = capsys.readouterr().out
        assert "Granted scip_java" in out and "Maven or Gradle build" in out
        (repo / "build.gradle.kts").write_text("plugins { id(\"x\") }\n")
        assert main(["trust-backend", "--show", "scip_java", str(repo)]) == 0
        out = capsys.readouterr().out
        assert "REVOKED" in out and "A build file (pom.xml, *.gradle" in out


class TestTheResolvedBackendSet:
    def test_it_names_the_arm_when_it_will_run(self, tmp_path: Path) -> None:
        assert resolved_backend_set(
            repo_root=tmp_path, environ={ENV: "1", **TS_AND_GO_OFF, "HYPERGUMBO_SCIP_PYTHON": "0"},
            is_scip_java_available=lambda: True,
        ) == ("scip_java",)
        assert resolved_backend_set(
            repo_root=tmp_path, environ={ENV: "1", **TS_AND_GO_OFF, "HYPERGUMBO_SCIP_PYTHON": "0"},
            is_scip_java_available=lambda: False,
        ) == ()

    def test_the_default_probe_is_the_real_one(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import hypergumbo_core.scip_java_install as install

        monkeypatch.setattr(install, "is_scip_java_available", lambda **_: True)
        assert resolved_backend_set(
            repo_root=tmp_path, environ={ENV: "1", **TS_AND_GO_OFF, "HYPERGUMBO_SCIP_PYTHON": "0"}) == ("scip_java",)
        monkeypatch.setattr(install, "is_scip_java_available", lambda **_: False)
        assert resolved_backend_set(repo_root=tmp_path, environ={ENV: "1", **TS_AND_GO_OFF, "HYPERGUMBO_SCIP_PYTHON": "0"}) == ()


class TestTheProbes:
    def test_the_constants_name_the_pinned_artifact(self) -> None:
        assert SCIP_JAVA_BINARY == "scip-java"
        assert SCIP_JAVA_PINNED_VERSION == "0.14.2"
        assert SCIP_JAVA_MAIN_CLASS == "org.scip_code.scip_java.ScipJava"

    def test_a_missing_launcher_is_unavailable_without_running_anything(self) -> None:
        calls: list = []
        assert is_scip_java_available(
            which=lambda n, **_: None, runner=lambda argv, **kw: calls.append(argv)) is False
        assert calls == []

    def test_a_working_launcher_is_available_and_a_failing_one_is_not(self) -> None:
        seen: list = []

        def runner(argv, **kwargs):
            seen.append((argv, kwargs["timeout"]))
            return _Completed(0)

        assert is_scip_java_available(which=lambda n, **_: f"/x/{n}", runner=runner) is True
        assert seen == [(["/x/scip-java", "--version"], 60.0)]
        assert is_scip_java_available(
            which=lambda n, **_: f"/x/{n}", runner=lambda argv, **kw: _Completed(1)) is False

    def test_a_launcher_that_hangs_or_cannot_start_is_unavailable(self) -> None:
        import subprocess

        def hangs(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, 60)

        def broken(argv, **kwargs):
            raise OSError("exec format error")

        for runner in (hangs, broken):
            assert is_scip_java_available(which=lambda n, **_: f"/x/{n}", runner=runner) is False

    def test_the_integration_probe_looks_the_module_up(self) -> None:
        asked: list = []
        assert is_scip_java_integration_installed(
            find_spec=lambda name: asked.append(name) or object()) is True
        assert asked == ["hypergumbo_lang_scip_java"]
        assert is_scip_java_integration_installed(find_spec=lambda name: None) is False


class TestTheInstallSteps:
    @pytest.mark.parametrize("proxy", ["https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY"])
    def test_behind_a_proxy_the_steps_name_the_truststore_the_user_makes(self, proxy: str) -> None:
        """Owner ruling: the truststore stays manual; the steps say how."""
        text = scip_java_install_steps(
            which=_which("java", "coursier"), environ={**LOCAL_BIN_ON_PATH, proxy: "http://p:1"},
            home=HOME, platform="linux")
        commands = [line.strip() for line in text.splitlines() if line.startswith("  ")]
        assert commands[-3:] == [
            'cp "$JAVA_HOME/lib/security/cacerts" "$HOME/.local/share/hypergumbo-cacerts"',
            "keytool -importcert -noprompt -alias proxy-ca -file PROXY-CA.pem "
            '-keystore "$HOME/.local/share/hypergumbo-cacerts" -storepass changeit',
            'export JAVA_TOOL_OPTIONS="-Djavax.net.ssl.trustStore=$HOME/.local/share/'
            'hypergumbo-cacerts -Djavax.net.ssl.trustStorePassword=changeit"',
        ]
        assert "re-signs HTTPS" in text

    def test_without_a_proxy_there_is_no_truststore_step(self) -> None:
        text = scip_java_install_steps(
            which=_which("java", "coursier"), environ=LOCAL_BIN_ON_PATH, home=HOME, platform="linux")
        assert "keytool" not in text and "trustStore" not in text

    def test_with_java_and_coursier_present_the_steps_are_the_bootstrap_and_the_check(self) -> None:
        text = scip_java_install_steps(
            which=_which("java", "coursier"), environ=LOCAL_BIN_ON_PATH, home=HOME,
            platform="linux")
        commands = [line.strip() for line in text.splitlines() if line.startswith("  ")]
        assert commands == [
            "# scip-java, into ~/.local/bin (never --standalone: it breaks Kotlin):",
            "coursier bootstrap org.scip-code:scip-java:0.14.2 --main "
            'org.scip_code.scip_java.ScipJava -o "$HOME/.local/bin/scip-java"',
            "# check: this prints a version (the first run fetches scip-java's jars)",
            "scip-java --version",
        ]
        assert text.startswith("scip-java 0.14.2 is not installed, or not on PATH.")
        assert f"Reference: {SCIP_JAVA_REFERENCE}" in text

    def test_without_coursier_it_is_fetched_first_and_cs_counts_as_coursier(self) -> None:
        text = scip_java_install_steps(
            which=_which("java"), environ=LOCAL_BIN_ON_PATH, home=HOME, platform="linux")
        assert text.index("coursier/launchers") < text.index("~/.local/bin/coursier bootstrap")
        assert f"Reference: {COURSIER_REFERENCE}" in text
        text = scip_java_install_steps(
            which=_which("java", "cs"), environ=LOCAL_BIN_ON_PATH, home=HOME, platform="linux")
        assert "\n  cs bootstrap org.scip-code" in text and "coursier/launchers" not in text

    def test_a_missing_jdk_is_named_and_java_home_counts(self) -> None:
        text = scip_java_install_steps(
            which=_which("coursier"), environ=LOCAL_BIN_ON_PATH, home=HOME, platform="linux")
        assert "a JDK, 17 or newer" in text and f"Reference: {JDK_REFERENCE}" in text
        text = scip_java_install_steps(
            which=_which("coursier"), environ={**LOCAL_BIN_ON_PATH, "JAVA_HOME": "/jdk"},
            home=HOME, platform="linux")
        assert "a JDK" not in text

    def test_a_broken_launcher_and_a_path_without_local_bin(self) -> None:
        text = scip_java_install_steps(
            which=_which("java", "coursier", "scip-java"), environ={"PATH": "/usr/bin"},
            home=HOME, platform="linux")
        assert text.startswith("/usr/bin/scip-java was found, but `scip-java --version` failed.")
        assert 'export PATH="$HOME/.local/bin:$PATH"' in text

    def test_the_defaults_read_this_machine(self) -> None:
        assert "scip-java --version" in scip_java_install_steps()


class TestTheFlag:
    @pytest.fixture(autouse=True)
    def _scrub(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for name in (ENV, SCIP_PYTHON_ENV_VAR, SCIP_TYPESCRIPT_ENV_VAR, RUST_ANALYZER_ENV_VAR):
            monkeypatch.delenv(name, raising=False)

    def test_it_is_an_accepted_choice(self) -> None:
        assert "scip-java" in BACKEND_CHOICES
        parsed = build_parser().parse_args(["--backend", "scip-java", "cache-status"])
        assert parsed.backend == "scip-java"

    def test_a_missing_package_exits_two_saying_how_to_set_it_up(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        with patch("hypergumbo_core.scip_java_install.is_scip_java_integration_installed",
                   return_value=False):
            with pytest.raises(SystemExit) as exc_info:
                main(["--backend", "scip-java", "cache-status", "--quiet"])
        assert exc_info.value.code == 2
        assert ENV not in os.environ
        err = capsys.readouterr().err
        assert "--backend scip-java isn't set up yet" in err
        assert "hypergumbo install-backend scip-java" in err

    def test_a_missing_launcher_exits_two_the_same_way(
        self, capsys: pytest.CaptureFixture[str],
    ) -> None:
        with patch("hypergumbo_core.scip_java_install.is_scip_java_integration_installed",
                   return_value=True), \
             patch("hypergumbo_core.scip_java_install.is_scip_java_available",
                   return_value=False):
            with pytest.raises(SystemExit) as exc_info:
                main(["--backend", "scip-java", "cache-status", "--quiet"])
        assert exc_info.value.code == 2
        assert ENV not in os.environ
        err = capsys.readouterr().err
        assert "--backend scip-java isn't set up yet" in err
        assert "hypergumbo install-backend scip-java" in err

    def test_present_and_available_sets_the_transport_and_no_other(self) -> None:
        with patch("hypergumbo_core.scip_java_install.is_scip_java_integration_installed",
                   return_value=True), \
             patch("hypergumbo_core.scip_java_install.is_scip_java_available",
                   return_value=True), \
             patch("hypergumbo_core.cli.cmd_cache_status", return_value=0):
            assert main(["--backend", "scip-java", "cache-status", "--quiet"]) == 0
        assert os.environ.get(ENV) == "1"
        assert SCIP_TYPESCRIPT_ENV_VAR not in os.environ and RUST_ANALYZER_ENV_VAR not in os.environ

    def test_tree_sitter_turns_it_off(self) -> None:
        with patch("hypergumbo_core.cli.cmd_cache_status", return_value=0):
            assert main(["--backend", "tree-sitter", "cache-status", "--quiet"]) == 0
        assert os.environ.get(ENV) == "0"
