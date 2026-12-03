# SPDX-License-Identifier: AGPL-3.0-or-later
"""A construction with no module in hand does not match a row that is read.

``new URL(s)`` constructs the global ``URL`` class. Its stub names no module,
so the short-name gate (:func:`gate_named_entry`) decides, and the JavaScript
catalogue rows ``document.URL`` (an attribute: the page's address) under
``navigation_read`` and ``env_read``. A construction calls a type; an
attribute row is read, not called (``io_primitive_kinds.read_not_called``),
so the two sharing a short name is no match. Measured before the rule, on
nest: ``new URL(request.url, ..)`` in the WebSocket adapter was reported as a
``navigation_read`` and an ``env_read`` of ``document.URL``.

A function-kind row still matches a construction by its name: that is how a
row that names a constructor (``Command::new``) is reached.
"""
from __future__ import annotations

from hypergumbo_core.io_boundary import IoPrimitive, gate_named_entry, load_catalog


def _row(module: str, name: str, kind: str) -> IoPrimitive:
    return IoPrimitive(boundary="navigation_read", module=module, name=name, kind=kind)


def test_an_attribute_row_is_not_what_a_construction_reaches() -> None:
    hits = [_row("document", "URL", "attribute")]
    assert gate_named_entry(hits, "URL", "external", frozenset(), call_construct="constructor") is None
    # Read as an attribute, or with no construct stated, it is the row it was.
    assert gate_named_entry(hits, "URL", "external", frozenset()) is hits[0]


def test_a_function_row_of_the_name_is_still_reached() -> None:
    hits = [_row("document", "URL", "attribute"), _row("std::process", "Command", "function")]
    hit = gate_named_entry(hits, "Command", None, frozenset(), call_construct="constructor")
    assert hit is hits[1]


def test_the_javascript_catalogue_does_not_read_new_url_as_the_page_address() -> None:
    catalogue = load_catalog("javascript")
    assert catalogue.lookup_with_module("URL", "external", call_construct="constructor") is None
    # The row is there, and an attribute read with the owner named still finds it.
    read = catalogue.lookup_with_module("URL", "document")
    assert read is not None and read.module == "document"
