# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which Python classes are INTERFACES: a call labelled by one names no receiver.

A type-aware producer (scip-python, through pyright and typeshed) labels a
method call by the class whose stub DECLARES the method. For a concrete class
that is also where the code that runs lives: ``pathlib.Path.glob`` is a call
into ``pathlib``. For an interface it is not. ``os.environ.get(k)`` is
labelled ``typing.Mapping.get``, ``sys.stderr.write(s)`` is
``typing.IO.write``, and so is ``get`` on every annotated mapping and
``write`` on every ``IO``-typed value: the label names the protocol the
receiver satisfies, and the method that runs is in a class the label does not
name.

THE RULE (owner, 2026-12-15, WI-pajoj). A call labelled only by an interface
is an ABSTENTION about the receiver's module, not a statement of it. The
producer therefore states no module for it (ADR-0057 §15: ``dst_ref`` is
``None``) and keeps the interface as a separate fact on the edge
(``meta["interface_declarer"]``). Everything downstream is then an existing
rule: where the syntax arm names the receiver (``os.environ``) §15 folds the
two into one edge; elsewhere the call is an untyped receiver, disclosed under
that caveat, and ``taint_refine`` may still bind it. A catalogue row or a
completeness grant at an interface would classify every receiver that
satisfies it, so none is placed there.

WHAT COUNTS, and why it is a list and not an inference. The index does not
carry "abstract" for a class, and the stub does not mark every base: the
``io`` bases declare no abstract method. So the set is stated here and held
to the interpreter by a test:

- every class of :data:`INTERFACE_MODULES`. ``typing``, ``typing_extensions``
  and ``collections.abc`` define the vocabulary annotations are written in; a
  receiver is never "a ``typing.Mapping``", only something that satisfies it.
  This takes ``typing.NamedTuple`` with it: the receiver is a subclass.
- :data:`INTERFACE_TYPES`: the abstract bases of ``io``, the classes of that
  module whose metaclass is ``abc.ABCMeta``.

``io.TextIOWrapper`` and the other concrete ``io`` classes are NOT here: a
call labelled by one is a call on a stream of that kind (or a subclass), and
the catalogue rows it.

This module lives in core, though only the scip-python translator applies the
rule, because the catalogue's own test (which labels need a row) reads the
same set and tests live with the code they cover.
"""
from __future__ import annotations

#: Modules every class of which is an interface.
INTERFACE_MODULES = frozenset({
    "typing", "typing_extensions", "collections.abc", "_collections_abc",
})

#: Interfaces in modules that also define concrete classes: ``io``'s abstract
#: bases (``type(cls) is abc.ABCMeta``, pinned by test).
INTERFACE_TYPES = frozenset({
    "io.IOBase", "io.RawIOBase", "io.BufferedIOBase", "io.TextIOBase",
})


def is_interface_declarer(owner: str, slot: str) -> bool:
    """Is the type at *slot* (``owner.Type``), defined at module *owner*, an
    interface: a label that names no receiver?"""
    return owner in INTERFACE_MODULES or slot in INTERFACE_TYPES
