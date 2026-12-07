# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/language_attributes.py
"""A language's own attributes, apart from what a program brings."""
from __future__ import annotations

from hypergumbo_core.language_attributes import (
    SWIFT_EVERY_MEMBER_ATTRIBUTES,
    SWIFT_LANGUAGE_ATTRIBUTES,
    SWIFT_RUNTIME_REACHED_ATTRIBUTES,
    is_language_attribute,
    signalling_decorators,
)


def test_swift_names_its_own_attributes() -> None:
    for name in ("available", "usableFromInline", "inlinable", "objc", "MainActor",
                 "propertyWrapper", "resultBuilder", "frozen", "discardableResult"):
        assert is_language_attribute("swift", name), name
    # The compiler's underscored spellings, listed or not.
    assert is_language_attribute("swift", "_spi")
    assert is_language_attribute("swift", "_someFutureCompilerAttribute")


def test_control_a_macro_or_a_wrapper_is_not_the_languages() -> None:
    for name in ("Reducer", "Observable", "DependencyClient", "Published", "ViewBuilder",
                 "Test", "Suite"):
        assert not is_language_attribute("swift", name), name
        assert name not in SWIFT_LANGUAGE_ATTRIBUTES


def test_a_language_with_no_table_owns_nothing() -> None:
    assert not is_language_attribute("python", "available")
    assert not is_language_attribute(None, "_spi")


def test_the_signalling_entries_keep_their_order_and_shape() -> None:
    decorators = [{"name": "available"}, {"name": "Reducer"}, "inlinable", "Observable", {}]
    assert signalling_decorators("swift", decorators) == [{"name": "Reducer"}, "Observable", {}]
    assert signalling_decorators("java", decorators) == decorators


def test_an_attribute_a_runtime_calls_through_still_signals() -> None:
    assert SWIFT_RUNTIME_REACHED_ATTRIBUTES <= SWIFT_LANGUAGE_ATTRIBUTES
    decorators = [{"name": "IBAction"}, {"name": "inlinable"}, {"name": "objc"}, "main"]
    assert signalling_decorators("swift", decorators) == [
        {"name": "IBAction"}, {"name": "objc"}, "main",
    ]


def test_on_a_type_only_an_attribute_that_exposes_every_member_signals() -> None:
    assert SWIFT_EVERY_MEMBER_ATTRIBUTES <= SWIFT_RUNTIME_REACHED_ATTRIBUTES
    decorators = ["dynamicMemberLookup", "main", "objc", "objcMembers", "Reducer"]
    assert signalling_decorators("swift", decorators, on_type=True) == ["objcMembers", "Reducer"]
    assert signalling_decorators("java", decorators, on_type=True) == decorators
