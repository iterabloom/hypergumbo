# SPDX-License-Identifier: AGPL-3.0-or-later
"""The interface set is what the interpreter says it is (WI-pajoj)."""
from __future__ import annotations

import abc
import collections.abc
import io

from hypergumbo_core.interface_declarers import (
    INTERFACE_MODULES,
    INTERFACE_TYPES,
    is_interface_declarer,
)


def test_the_io_interfaces_are_exactly_its_abstract_bases() -> None:
    abstract = {f"io.{name}" for name, value in vars(io).items()
                if isinstance(value, type) and type(value) is abc.ABCMeta}
    assert {t for t in INTERFACE_TYPES if t.startswith("io.")} == abstract
    assert "io.TextIOWrapper" not in INTERFACE_TYPES and "io.StringIO" not in INTERFACE_TYPES


def test_every_public_class_of_collections_abc_is_abstract() -> None:
    assert "collections.abc" in INTERFACE_MODULES
    # The module's PUBLIC classes are its __all__, not its namespace: on
    # Python 3.13 vars(collections.abc) also holds _collections_abc's private
    # helpers (dict_keys, bytes_iterator, ABCMeta, FunctionType, ...), none of
    # them an ABC, and enumerating them turned the 3.13 nightly leg red.
    public = [(name, getattr(collections.abc, name)) for name in collections.abc.__all__]
    assert len(public) >= 25 and ("Mapping", collections.abc.Mapping) in public
    concrete = [name for name, value in public
                if isinstance(value, type) and type(value) is not abc.ABCMeta]
    # ByteString's metaclass is its own deprecation shim on some versions.
    assert set(concrete) <= {"ByteString"}, concrete


def test_an_interface_is_recognised_by_its_module_or_by_name() -> None:
    assert is_interface_declarer("typing", "typing.Mapping")
    assert is_interface_declarer("collections.abc", "collections.abc.MutableMapping")
    assert is_interface_declarer("io", "io.TextIOBase")
    assert not is_interface_declarer("io", "io.TextIOWrapper")
    assert not is_interface_declarer("pathlib", "pathlib.Path")
    assert not is_interface_declarer("builtins", "builtins.dict")
