# SPDX-License-Identifier: AGPL-3.0-or-later
"""Spring Data repository calls classify as database I/O through the shipped overlay.

THE SHAPE UNDER TEST (WI-tafum). ``interface UserRepo extends
JpaRepository<User, Long>`` called as ``userRepo.save(u)``. The call stays
unresolved (``save`` is not a member of UserRepo) and finalize's owner_ancestry
step stamps the edge ``external_owner_ancestors: ["JpaRepository"]`` -- the
parent as the Java and Kotlin analyzers write it, UNQUALIFIED. Before
``io_primitives_overlays/java-spring-data.yaml`` no catalogue had a row for that
ancestor, so every repository call fell into ``external_potential`` and
spring-petclinic showed no database I/O at all.

The edges here are the ones the analyzers emit, copied from a fixture survey
(``meta`` trimmed to the keys the matcher reads), so a change to the overlay's
module spelling that the component-suffix rule no longer reaches fails here.
The analyzer half (that the stamp is written) is pinned by
``test_owner_ancestry``.
"""

from __future__ import annotations

from typing import Any

import pytest

from hypergumbo_core.io_boundary import (
    _scan_default_overlays,
    classify_call,
    load_catalog,
)
from hypergumbo_core.owner_ancestry import EXTERNAL_OWNER_ANCESTORS_KEY

_OVERLAY = "java-spring-data.yaml"


def _meta(*ancestors: str) -> dict[str, Any]:
    meta: dict[str, Any] = {"call_construct": "method", "receiver_type_hint": "UserRepo"}
    if ancestors:
        meta[EXTERNAL_OWNER_ANCESTORS_KEY] = list(ancestors)
    return meta


def _catalogs(language: str, *, include_defaults: bool = True) -> dict[str, Any]:
    return {language: load_catalog(language, include_defaults=include_defaults)}


#: (ancestor as the analyzer writes it, method, expected boundary, expected row module)
_CONTRACT = [
    ("JpaRepository", "findAll", "db_read", "org.springframework.data.jpa.repository.JpaRepository"),
    ("JpaRepository", "findById", "db_read", "org.springframework.data.jpa.repository.JpaRepository"),
    ("JpaRepository", "count", "db_read", "org.springframework.data.jpa.repository.JpaRepository"),
    ("JpaRepository", "save", "db_write", "org.springframework.data.jpa.repository.JpaRepository"),
    ("JpaRepository", "saveAndFlush", "db_write", "org.springframework.data.jpa.repository.JpaRepository"),
    ("JpaRepository", "deleteAllInBatch", "db_write", "org.springframework.data.jpa.repository.JpaRepository"),
    ("CrudRepository", "existsById", "db_read", "org.springframework.data.repository.CrudRepository"),
    ("CrudRepository", "deleteById", "db_write", "org.springframework.data.repository.CrudRepository"),
    ("ListCrudRepository", "findAllById", "db_read", "org.springframework.data.repository.ListCrudRepository"),
    ("ListCrudRepository", "saveAll", "db_write", "org.springframework.data.repository.ListCrudRepository"),
    ("PagingAndSortingRepository", "findAll", "db_read",
     "org.springframework.data.repository.PagingAndSortingRepository"),
    ("PagingAndSortingRepository", "save", "db_write",
     "org.springframework.data.repository.PagingAndSortingRepository"),
    ("ListPagingAndSortingRepository", "findAll", "db_read",
     "org.springframework.data.repository.ListPagingAndSortingRepository"),
    ("QueryByExampleExecutor", "findOne", "db_read",
     "org.springframework.data.repository.query.QueryByExampleExecutor"),
]


def test_the_overlay_ships_as_a_dated_community_default_for_java() -> None:
    found = [o for o in _scan_default_overlays() if o.path.name == _OVERLAY]
    assert len(found) == 1
    assert found[0].language == "java"
    assert found[0].provenance == "community"
    assert found[0].retrieved and found[0].retrieved.count("-") == 2


@pytest.mark.parametrize("language", ["java", "kotlin"])
@pytest.mark.parametrize("ancestor,method,boundary,module", _CONTRACT)
def test_a_stamped_repository_call_classifies(
    language: str, ancestor: str, method: str, boundary: str, module: str,
) -> None:
    dst = f"{language}:external:0-0:{method}:external_symbol"
    hit = classify_call(_catalogs(language), dst, _meta(ancestor))
    assert hit is not None, f"{ancestor}.{method} did not reach a row"
    assert hit.boundary == boundary
    assert hit.module == module
    # A community row: it adds a finding and is marked so (ADR-0061 ruling 2).
    assert hit.unvouched is True


@pytest.mark.parametrize("language", ["java", "kotlin"])
def test_control_the_same_call_without_the_stamp_stays_unclassified(language: str) -> None:
    """The rows are method rows: a bare ``x.save()`` with no owner evidence is no
    database write, and the short-name gate keeps it that way."""
    dst = f"{language}:external:0-0:save:external_symbol"
    assert classify_call(_catalogs(language), dst, _meta()) is None


def test_control_the_rows_come_from_the_overlay_and_leave_with_it() -> None:
    dst = "java:external:0-0:save:external_symbol"
    assert classify_call(_catalogs("java"), dst, _meta("JpaRepository")) is not None
    assert classify_call(
        _catalogs("java", include_defaults=False), dst, _meta("JpaRepository"),
    ) is None


def test_a_derived_query_name_is_not_a_fixed_row() -> None:
    """``findByLastName`` is the application's own interface member; no row
    names it, so a stamped call to it stays unclassified rather than guessed."""
    dst = "java:external:0-0:findByLastName:external_symbol"
    assert classify_call(_catalogs("java"), dst, _meta("JpaRepository")) is None


def test_a_receiver_typed_as_the_library_interface_classifies_without_a_stamp() -> None:
    """A field declared ``CrudRepository<User, Long> repo`` gets the qualified
    type as its module slot; the row matches it directly."""
    dst = "java:org.springframework.data.repository.CrudRepository:0-0:delete:external_symbol"
    hit = classify_call(_catalogs("java"), dst, {"call_construct": "method"})
    assert hit is not None and hit.boundary == "db_write"
