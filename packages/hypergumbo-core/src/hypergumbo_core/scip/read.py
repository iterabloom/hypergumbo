# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reading a SCIP index from its bytes, whichever form its positions are in.

SCIP has two ways to write where an occurrence is. The older is a pair of
integer arrays on the ``Occurrence``: ``range`` (three integers for a span
on one line, four for a span over several) and ``enclosing_range``. The
newer is four typed fields that replace them: ``single_line_range`` = 8,
``multi_line_range`` = 9, ``single_line_enclosing_range`` = 10,
``multi_line_enclosing_range`` = 11. A producer may write either, and the
schema gives the typed field precedence when both are set.

The bindings this package carries (``_generated/scip_pb2.py``) predate the
typed fields. Protobuf therefore keeps them as UNKNOWN fields of a parsed
``Occurrence``, and every importer here (:mod:`.index`, :mod:`.calls`,
:mod:`.edges`, :mod:`.sites`) reads the arrays. :func:`read_index` is the
one place the two meet: it parses the bytes and copies each typed field
into the array it stands for, so the importers see one form.

Why it lives beside the bindings and not in a backend: the copy works only
while the bindings do not name fields 8 to 11. Bindings regenerated from a
newer ``scip.proto`` would parse them as known fields, the unknown-field
set would be empty, and the copy would find nothing; the reader and the
bindings have to change together. And every backend needs it: the pinned
scip-java and scip-go write the typed form only, and a user's own newer
indexer is run in preference to the pinned one
(:mod:`hypergumbo_core.backend_install`), so any of the other three may
hand over an index in the typed form too. Read without the copy, such an
index has no position: the first definition raises ``ValueError`` ("SCIP range
must have 3 or 4 elements; got 0") and the whole pass is recorded as
crashed. An index that keeps ``range`` and moves only the enclosing ranges
raises nothing and is worse: a function's extent falls back to its name
token, and the calls in its body are attributed to nobody.

What it does not do: decide what happens to an occurrence that has no
position in either form. That stays with each backend (scip-java drops and
counts them; for the others it is the loud failure above).
"""
from __future__ import annotations

from typing import Any, Dict, Tuple

from google.protobuf import unknown_fields

from ._generated import scip_pb2

#: The generated protobuf module carries no type information; read it as Any.
_generated: Any = scip_pb2

#: Typed-range field number -> (the array it stands for, its integer count).
#: SingleLineRange is ``line, start_character, end_character``;
#: MultiLineRange ``start_line, start_character, end_line, end_character``;
#: both 0-based, as the arrays are.
_TYPED_RANGE_FIELDS: Dict[int, Tuple[str, int]] = {
    8: ("range", 3),
    9: ("range", 4),
    10: ("enclosing_range", 3),
    11: ("enclosing_range", 4),
}

_WIRE_LENGTH_DELIMITED = 2


def _varint_fields(data: bytes) -> Dict[int, int]:
    """``field number -> value`` of a message whose fields are all varints."""
    values: Dict[int, int] = {}
    position = 0

    def varint() -> int:
        nonlocal position
        value = shift = 0
        while True:
            byte = data[position]
            position += 1
            value |= (byte & 0x7F) << shift
            shift += 7
            if not byte & 0x80:
                return value

    while position < len(data):
        key = varint()
        values[key >> 3] = varint()
    return values


def adopt_typed_ranges(index: Any) -> int:
    """Copy each occurrence's typed range fields into the arrays; return how many.

    The schema gives the typed field precedence when both are set, so it
    overwrites. A field a typed message leaves off the wire is zero (proto3
    writes no default). A typed message whose bytes are not the varints the
    schema defines raises ``IndexError`` here rather than inventing a
    position.
    """
    adopted = 0
    for doc in index.documents:
        for occ in doc.occurrences:
            for unknown in unknown_fields.UnknownFieldSet(occ):
                target = _TYPED_RANGE_FIELDS.get(unknown.field_number)
                if target is None or unknown.wire_type != _WIRE_LENGTH_DELIMITED:
                    continue
                name, count = target
                values = _varint_fields(unknown.data)
                array = getattr(occ, name)
                del array[:]
                array.extend(values.get(number, 0) for number in range(1, count + 1))
                adopted += 1
    return adopted


def read_index(scip_bytes: bytes) -> Any:
    """Parse ``scip_bytes`` into an ``Index`` whose positions are in the arrays.

    Raises protobuf's ``DecodeError`` for bytes that are not an index, as
    ``ParseFromString`` does: the backends catch that class.
    """
    index = _generated.Index()
    index.ParseFromString(scip_bytes)
    adopt_typed_ranges(index)
    return index
