# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/io_primitives_overlays/ruby-activerecord.yaml
"""Rails model calls classify as database I/O through the shipped ActiveRecord overlay.

THE SHAPE UNDER TEST (WI-fivor). ``class ApplicationRecord < ActiveRecord::Base``,
``class User < ApplicationRecord``, called as ``User.where(...)`` /
``User.find(id)`` / ``User.create(...)``. The call stays unresolved (none of
those is a member of User), and finalize's owner_ancestry step stamps the edge
``external_owner_ancestors: ["ActiveRecord.Base"]``: the parent with the
qualifier the inheritance linker keeps. Before
``io_primitives_overlays/ruby-activerecord.yaml`` Ruby had no I/O rows at all, so
io-boundaries reported it unsupported and none of these calls classified.

The edges here have the dst and meta the ruby analyzer and finalize emit
(trimmed to the keys the matcher reads); the analyzer-to-stamp half runs end to
end in the ruby package (``test_ruby_activerecord_io.py``).
"""

from __future__ import annotations

from typing import Any

import pytest

from hypergumbo_core.io_boundary import (
    CATALOG_STATUS_UNSUPPORTED,
    DEFERRED_CROSSING_SHADOWS,
    _scan_default_overlays,
    classify_call,
    load_catalog,
)
from hypergumbo_core.owner_ancestry import EXTERNAL_OWNER_ANCESTORS_KEY

_OVERLAY = "ruby-activerecord.yaml"
_ROW = "ActiveRecord::Base"


def _meta(*ancestors: str) -> dict[str, Any]:
    meta: dict[str, Any] = {"call_construct": "method", "qualifier": "User"}
    if ancestors:
        meta[EXTERNAL_OWNER_ANCESTORS_KEY] = list(ancestors)
    return meta


def _catalogs(*, include_defaults: bool = True) -> dict[str, Any]:
    return {"ruby": load_catalog("ruby", include_defaults=include_defaults)}


def _classify(method: str, *ancestors: str, owner: str = "User",
              include_defaults: bool = True) -> Any:
    dst = f"ruby:{owner}:0-0:{method}:external_symbol"
    return classify_call(
        _catalogs(include_defaults=include_defaults), dst, _meta(*ancestors),
    )


#: (method, expected boundary)
_CONTRACT = [
    ("find", "db_read"),
    ("find_by", "db_read"),
    ("find_by!", "db_read"),
    ("exists?", "db_read"),
    ("pluck", "db_read"),
    ("count", "db_read"),
    ("first", "db_read"),
    ("find_by_sql", "db_read"),
    ("create", "db_write"),
    ("create!", "db_write"),
    ("update", "db_write"),
    ("save", "db_write"),
    ("destroy", "db_write"),
    ("delete_all", "db_write"),
    ("update_all", "db_write"),
    ("insert_all", "db_write"),
    ("upsert_all", "db_write"),
    ("find_or_create_by", "db_write"),
    ("transaction", "db_write"),
    ("where", "db_compose"),
    ("all", "db_compose"),
    ("order", "db_compose"),
    ("joins", "db_compose"),
    ("includes", "db_compose"),
]


def test_the_overlay_ships_as_a_dated_community_default_for_ruby() -> None:
    found = [o for o in _scan_default_overlays() if o.path.name == _OVERLAY]
    assert len(found) == 1
    assert found[0].language == "ruby"
    assert found[0].provenance == "community"
    assert found[0].retrieved and found[0].retrieved.count("-") == 2


@pytest.mark.parametrize("method,boundary", _CONTRACT)
def test_a_stamped_model_call_classifies(method: str, boundary: str) -> None:
    hit = _classify(method, "ActiveRecord.Base")
    assert hit is not None, f"User.{method} did not reach a row"
    assert (hit.module, hit.boundary) == (_ROW, boundary)
    # A community row: it adds a finding and is marked so (ADR-0061 ruling 2).
    assert hit.unvouched is True


def test_the_relation_builders_are_a_disclosure_that_shadows_db_read() -> None:
    """ADR-0049 ruling 4 (Lazy), the WI-fasap shape: ``where`` composes a
    Relation and reads nothing, so it is ``db_compose``, which mints no taint
    and withholds a clean ``db_read`` verdict while present."""
    hit = _classify("where", "ActiveRecord.Base")
    assert hit is not None and hit.boundary == "db_compose"
    assert DEFERRED_CROSSING_SHADOWS["db_compose"] == "db_read"


def test_a_direct_call_on_the_library_class_classifies() -> None:
    hit = classify_call(
        _catalogs(), "ruby:ActiveRecord::Base:0-0:transaction:external_symbol",
        {"call_construct": "method"},
    )
    assert hit is not None and hit.boundary == "db_write"


def test_control_another_librarys_base_does_not_reach_the_rows() -> None:
    """``class Job < ActiveJob::Base`` called as ``Job.find``: the qualified
    ancestor names a different class. Under the last-segment stamp the linker
    used to write (``Base``) the component-suffix rule took it to
    ``ActiveRecord::Base``, which is why the qualifier has to be kept."""
    assert _classify("find", "ActiveJob.Base", owner="Job") is None
    assert _classify("create", "ActionMailer.Base", owner="Mailer") is None
    # The reason, pinned: the bare spelling is ambiguous and does match.
    assert _classify("find", "Base", owner="Job") is not None


def test_control_the_same_call_without_the_stamp_stays_unclassified() -> None:
    """The rows are method rows keyed on a module: ``User.find`` on a User the
    analysis does not know descends from ActiveRecord, and an untyped
    ``record.save``, are no database I/O."""
    assert _classify("find") is None
    assert classify_call(
        _catalogs(), "ruby:external:0-0:save:external_symbol",
        {"call_construct": "method"},
    ) is None


def test_control_a_name_the_rows_do_not_hold_stays_unclassified() -> None:
    """``new`` builds an unsaved record; ``find_by_email`` is a dynamic finder."""
    assert _classify("new", "ActiveRecord.Base") is None
    assert _classify("find_by_email", "ActiveRecord.Base") is None


def test_ruby_is_overlay_only_with_the_default_and_unsupported_without() -> None:
    """With the shipped default Ruby's rows classify (``is_supported``), the
    run says they are all Ruby has (``overlay_only``), and the status still
    says no stdlib catalogue ships (a community row cannot claim one). With
    ``--no-default-overlays`` Ruby is unsupported, as before."""
    with_default = load_catalog("ruby")
    assert with_default.is_supported is True
    assert with_default.overlay_only is True
    assert with_default.status == CATALOG_STATUS_UNSUPPORTED
    assert with_default.stdlib_provenance is None
    assert with_default.module_completeness == {}
    assert {p.module for p in with_default.primitives} == {_ROW}

    without = load_catalog("ruby", include_defaults=False)
    assert without.is_supported is False
    assert without.primitives == []
    assert _classify("find", "ActiveRecord.Base", include_defaults=False) is None
