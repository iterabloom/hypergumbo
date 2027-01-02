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

from hypergumbo_core.backend_selection import resolve_optin

ENV = "HYPERGUMBO_RUST_ANALYZER"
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


# ---------------------------------------------------------------------------
# WI-nanom: the second opt-in backend, scip-python. It executes nothing, so
# ADR-0045 ruling 4's CONFIG tiers are consulted below the environment.
# ---------------------------------------------------------------------------
