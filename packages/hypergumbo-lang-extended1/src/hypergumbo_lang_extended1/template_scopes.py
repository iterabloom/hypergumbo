# SPDX-License-Identifier: AGPL-3.0-or-later
"""The open-block stack the Blade and Twig analyzers keep for scope chains.

Neither template grammar nests a block's body under its opening tag (Blade
has no grammar at all; tree-sitter-twig keeps ``{% if %}``, its body and
``{% endif %}`` as siblings), so each analyzer walks the tags in source
order and keeps the blocks open at each one as a stack of ``(kind, label)``
pairs, outermost first. The labels are the scope chain a symbol's stable id
hashes.

Both analyzers close and continue blocks with one function, so the rules
live here once (:func:`close_block`):

- a closer ends the innermost open block of its kind and every block opened
  inside it (a block left open inside it ends with it);
- a closer with no open block of its kind changes nothing;
- an ARM (Blade's ``@else``, Twig's ``{% elseif %}``) keeps the block open
  but replaces its label with the arm's own keyword, and ends what the
  previous arm left open. A control-flow block is labelled by its arm's
  keyword only, never its condition (the rule of decision C1; Twig since
  the owner's 2026-11-30 ruling), so editing a condition moves no id and the
  symbols of two arms are two identities; two arms of one keyword in one
  scope still share a chain, which the per-file occurrence split orders;
- an optional ``barrier`` stops the search at a block of a kind it accepts,
  so a closer or arm inside that block does not reach the blocks outside
  it. Only Blade passes one (its opaque blocks, ``_is_opaque``); Twig
  passes none.
"""
from __future__ import annotations

from typing import Callable, Collection, Optional, TypeVar

Label = TypeVar("Label")


def close_block(
    open_blocks: list[tuple[str, Label]],
    kinds: Collection[str],
    arm: Optional[Label] = None,
    barrier: Optional[Callable[[str], bool]] = None,
) -> Optional[int]:
    """End the innermost open block whose kind is in ``kinds``, and every
    block opened inside it; with ``arm``, keep that block open, labelled by
    the arm. Returns the block's index in ``open_blocks`` (the blocks before
    it are the chain it sits in), or None when no such block is open (then
    nothing changes). The search stops at a block whose kind ``barrier``
    accepts (Blade's opaque blocks): a closer or arm inside it does not
    reach the blocks outside it."""
    for i in range(len(open_blocks) - 1, -1, -1):
        if barrier is not None and barrier(open_blocks[i][0]):
            return None
        if open_blocks[i][0] in kinds:
            del open_blocks[i if arm is None else i + 1:]
            if arm is not None:
                open_blocks[i] = (open_blocks[i][0], arm)
            return i
    return None
