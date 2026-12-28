# SPDX-License-Identifier: AGPL-3.0-or-later
"""A SCIP index re-encoded into the other of the two forms positions are written in.

Shared by the tests of core's reader and of the rust-analyzer, scip-java,
scip-python and scip-typescript backends. This directory is a pytest
``pythonpath`` entry of the root ``pyproject.toml``, so the backends' tests
import it by its bare name; core's load it by path, since a run of core's
tests alone reads core's own ``pyproject.toml``.

SCIP writes an occurrence's position either in the integer arrays ``range`` /
``enclosing_range`` or in the typed fields 8 to 11 that replace them; core's
bindings predate the typed fields, so a message keeps them as unknown fields
only when it is PARSED from bytes that hold them. Hence the round trips
through wire bytes below.
"""
from __future__ import annotations

from typing import Any, List

from hypergumbo_core.scip._generated import scip_pb2
from hypergumbo_core.scip.read import adopt_typed_ranges

_gen: Any = scip_pb2


def varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def typed(field: int, values: List[int]) -> bytes:
    """One typed range message; a zero value is left off the wire, as proto3 does."""
    body = b"".join(varint((n << 3) | 0) + varint(v) for n, v in enumerate(values, 1) if v)
    return varint((field << 3) | 2) + varint(len(body)) + body


def typed_ranges(rng: List[int], enclosing: List[int]) -> bytes:
    """The wire bytes of the typed fields that stand for the two arrays."""
    data = b""
    if rng:
        data += typed(8 if len(rng) == 3 else 9, rng)
    if enclosing:
        data += typed(10 if len(enclosing) == 3 else 11, enclosing)
    return data


def in_the_other_form(scip_bytes: bytes, *, enclosing_only: bool = False) -> bytes:
    """``scip_bytes`` with every position moved to the form it was NOT written in.

    An index in the arrays comes back in the typed fields with the arrays
    empty; one in the typed fields comes back in the arrays with the typed
    fields gone. ``enclosing_only`` (array input only) moves just the
    enclosing ranges and leaves ``range`` where it was.
    """
    index = _gen.Index()
    index.ParseFromString(scip_bytes)
    typed_already = adopt_typed_ranges(index)
    for doc in index.documents:
        moved = []
        for occ in doc.occurrences:
            if typed_already:
                occ.DiscardUnknownFields()
                moved.append(occ)
                continue
            rng, enclosing = list(occ.range), list(occ.enclosing_range)
            del occ.enclosing_range[:]
            if enclosing_only:
                rng = []
            else:
                del occ.range[:]
            parsed = _gen.Occurrence()
            parsed.ParseFromString(occ.SerializeToString() + typed_ranges(rng, enclosing))
            moved.append(parsed)
        del doc.occurrences[:]
        for occ in moved:
            doc.occurrences.add().CopyFrom(occ)
    return bytes(index.SerializeToString())
