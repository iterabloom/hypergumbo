# SPDX-License-Identifier: AGPL-3.0-or-later
"""Records shown as their dicts: the survey's nodes and edges without a dict copy.

``finalize`` commits the reconciled Symbols and Edges into ``behavior_map["nodes"]``
and ``["edges"]``, and everything after it (metrics, handler slices, budget tiers,
compact, the JSON writer) reads those keys as lists of dicts. Holding every record
twice, once as the object the survey keeps to the end and once as its dict, costs
about 1.2 KB per node and 0.6 KB per edge: on a large tree the dict copy is bigger
than the objects.

How: :class:`RecordDicts` is a list of the records themselves that answers every
read with ``record.to_dict()``, made when it is read and dropped when the reader
lets go of it. Iterating, indexing, slicing, ``in``, ``==``, ``copy``, ``index``
and ``count`` all see dicts; ``len`` is the record count. It refuses every
mutation, because a change to a dict made on the fly would be lost (the no-mutation
contract finalize already states for its consumers). It is a ``list`` subclass
because the JSON encoder that ``json.dump(..., indent=2)`` uses writes any
``list`` it meets item by item through iteration, so the writer streams one dict
at a time and the whole dict form never exists. (The C encoder, used only without
``indent``, takes a list that is not exactly ``list`` through iteration as well,
into one transient list of dicts: right output, without the saving.)

The dicts are made from the records as they are when read, so a record changed
after finalize would show the change; finalize's no-mutation contract covers the
records too.

:func:`select_dicts` filters on record fields before converting, so a consumer that
wants a few entries (one handler's slice, one tier's induced edges) does not
convert the whole list to find them.
"""
from __future__ import annotations

from typing import Any, Callable, Iterable, Iterator, Protocol, Sequence


class _Record(Protocol):
    def to_dict(self) -> dict[str, Any]: ...  # pragma: no cover - protocol


class RecordDicts(list[Any]):
    """A read-only list of records whose reads return ``record.to_dict()``."""

    __slots__ = ()

    def __init__(self, records: Iterable[_Record] = ()) -> None:
        super().__init__(records)

    def records(self) -> Iterator[Any]:
        """The records themselves, in order."""
        return super().__iter__()

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return (record.to_dict() for record in super().__iter__())

    def __reversed__(self) -> Iterator[dict[str, Any]]:
        return (record.to_dict() for record in super().__reversed__())

    def __getitem__(self, index: Any) -> Any:
        if isinstance(index, slice):
            return [record.to_dict() for record in super().__getitem__(index)]
        return super().__getitem__(index).to_dict()

    def __contains__(self, item: object) -> bool:
        return any(entry == item for entry in self)

    def __eq__(self, other: object) -> bool:
        return list(self) == other

    def __ne__(self, other: object) -> bool:
        return not self == other

    __hash__ = None  # a list is not hashable

    def copy(self) -> list[dict[str, Any]]:
        return list(self)

    def index(self, value: Any, *args: Any) -> int:
        return list(self).index(value, *args)

    def count(self, value: Any) -> int:
        return list(self).count(value)

    def _refuse(self, *args: Any, **kwargs: Any) -> Any:
        raise TypeError(
            "RecordDicts is read-only: its dicts are made on each read, "
            "so a change to one would be lost"
        )

    append = extend = insert = pop = remove = clear = _refuse
    sort = reverse = __setitem__ = __delitem__ = _refuse
    __iadd__ = __imul__ = _refuse


def select_dicts(
    entries: Sequence[Any],
    fields: tuple[str, ...],
    keep: Callable[..., bool],
) -> list[dict[str, Any]]:
    """The dicts of the entries whose ``fields`` values pass ``keep``, in order.

    ``entries`` is a :class:`RecordDicts` (``keep`` gets the record's attributes,
    and only the kept records are converted) or a plain list of dicts (``keep``
    gets ``dict.get`` of each field). The fields must be ones ``to_dict`` writes
    under the attribute's own name (``id``, ``src``, ``dst``).
    """
    if isinstance(entries, RecordDicts):
        return [
            record.to_dict() for record in entries.records()
            if keep(*(getattr(record, name) for name in fields))
        ]
    return [d for d in entries if keep(*(d.get(name) for name in fields))]
