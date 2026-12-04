# SPDX-License-Identifier: AGPL-3.0-or-later
"""What names the tree and the environment a test run saw."""
from __future__ import annotations

from hypergumbo_core.run_state import TreeState, environment_id, state_id


class TestStateId:
    def test_it_names_content_and_not_only_the_commit(self) -> None:
        clean = state_id(TreeState("c1"))
        edited = state_id(TreeState("c1", {"a.py": "100644 x"}))
        assert clean != edited
        assert edited != state_id(TreeState("c1", {"a.py": "100644 y"}))
        assert edited != state_id(TreeState("c1", {"a.py": None})), "gone is not edited"

    def test_the_mode_is_content(self) -> None:
        """A script made executable is a change a test can see."""
        assert state_id(TreeState("c1", {"s": "100644 x"})) != state_id(
            TreeState("c1", {"s": "100755 x"}))

    def test_the_same_edit_on_another_commit_is_another_state(self) -> None:
        assert state_id(TreeState("c1", {"a.py": "100644 x"})) != state_id(
            TreeState("c2", {"a.py": "100644 x"}))

    def test_it_does_not_depend_on_the_order_paths_were_listed_in(self) -> None:
        assert state_id(TreeState("c1", {"a.py": "100644 x", "b.py": "100644 y"})) == state_id(
            TreeState("c1", {"b.py": "100644 y", "a.py": "100644 x"}))

    def test_a_path_cannot_be_mistaken_for_what_it_holds(self) -> None:
        assert state_id(TreeState("c1", {"a": "b c"})) != state_id(TreeState("c1", {"a b": "c"}))


class TestEnvironmentId:
    def test_the_python_version_is_part_of_it(self) -> None:
        dists = [("pytest", "8.0"), ("coverage", "7.4")]
        assert environment_id("3.12.3", dists) != environment_id("3.11.9", dists)

    def test_an_installed_version_is_part_of_it(self) -> None:
        assert environment_id("3.12.3", [("pytest", "8.0")]) != environment_id(
            "3.12.3", [("pytest", "8.1")])

    def test_a_distribution_added_is_part_of_it(self) -> None:
        assert environment_id("3.12.3", [("pytest", "8.0")]) != environment_id(
            "3.12.3", [("pytest", "8.0"), ("numpy", "2.0")])

    def test_listing_order_and_name_spelling_are_not(self) -> None:
        """One distribution is listed as ``Foo_Bar`` or ``foo-bar`` by turns."""
        assert environment_id("3.12.3", [("Foo_Bar", "1"), ("a", "2")]) == environment_id(
            "3.12.3", [("a", "2"), ("foo-bar", "1")])
