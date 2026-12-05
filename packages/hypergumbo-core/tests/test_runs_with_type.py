# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/construction.py
"""A member the language runs on values of its type: the ``runs_with_type``
fact and what reads it.

A C++ destructor or operator, a Rust ``impl Drop`` / ``PartialEq`` / ``Debug``
method runs with no call expression naming it, so no call edge lands on it.
Each analyzer records how the language runs such a member as the symbol meta
key ``runs_with_type``, one of the four values of
``construction.RUNS_WITH_TYPE_VALUES``. The registry entry describes the key;
the value set has one home, the module that reads it.
"""
from __future__ import annotations

from hypergumbo_core.axis_meta_keys import (
    AXIS_SYMBOL_META,
    DISCIPLINE_SINGLE_WRITER,
    find_meta_key,
)
from hypergumbo_core.construction import RUNS_WITH_TYPE_VALUES


class TestTheFactIsRegistered:
    def test_the_key_is_a_symbol_meta_key_with_one_writer_per_record(self) -> None:
        spec = find_meta_key("runs_with_type")
        assert spec is not None
        assert spec.axis == AXIS_SYMBOL_META
        assert spec.write_discipline == DISCIPLINE_SINGLE_WRITER
        assert "partition" in spec.discipline_note

    def test_the_value_set_is_the_contracts_four(self) -> None:
        assert RUNS_WITH_TYPE_VALUES == frozenset({
            "destructor", "operator", "conversion", "trait_impl",
        })

    def test_the_description_names_every_value_and_the_values_home(self) -> None:
        """The description states the values for a reader of the registry;
        the set the hop reads is ``RUNS_WITH_TYPE_VALUES``. A value added to
        one and not the other goes red here."""
        spec = find_meta_key("runs_with_type")
        assert spec is not None
        assert "RUNS_WITH_TYPE_VALUES" in spec.description
        for value in sorted(RUNS_WITH_TYPE_VALUES):
            assert f"'{value}'" in spec.description, value
