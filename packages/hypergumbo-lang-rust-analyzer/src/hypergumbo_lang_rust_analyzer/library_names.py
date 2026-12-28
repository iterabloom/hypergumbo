# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a rust-analyzer symbol outside the workspace is called in code.

The site table says, per token, what the index references there
(``hypergumbo_core.scip.sites``). For a token that names a member of the
standard library or of a dependency, the entry is a module and a name, the
way a call of it is written: ``std::collections::HashMap`` and ``insert``
for ``m.insert(k, v)``. A call the syntax analyzer left without a module
takes that module in the merge pass. This module turns a symbol string into
that pair, or into nothing.

WHAT THE SYMBOL SAYS

rust-analyzer writes where an item is DECLARED, and four shapes name
something a call can be written against:

- ``<modules>/impl#[`Vec<T, A>`]len().``: a method of an inherent impl. The
  bracket holds the impl's ``Self`` type as source spells it.
- ``<modules>/impl#[File][Write]write_all().``: a method of a trait impl:
  the ``Self`` type, then the trait. Neither bracket says which crate
  declares the type or the trait; the package is the impl's.
- ``<modules>/Iterator#filter().``: a method a trait declares, called
  through a bound, a ``dyn`` or a default body.
- ``<modules>/Result#Ok#``: an enum's variant (``Ok(x)`` is written as a
  call), and ``<modules>/remove_file().``, a free function.

A method of an inherent impl is its type's. A method of a trait impl is the
TRAIT's, whatever type it is called on, as a method the trait declares is:
``file.write_all(b)`` is ``std::io::Write`` and ``write_all``, and
``"host:80".to_socket_addrs()`` is ``std::net::ToSocketAddrs``, not ``str``.
Two reasons. The member is the trait's: what it does is stated per trait
(``Write`` crosses a boundary, ``Clone`` does not), and a statement about a
type's own methods (``str`` does no I/O) must not swallow a trait's method
that happens to be called on that type. And the trait can be named: Rust
resolves a trait method only with the trait in scope, so the calling file
imports it or the prelude holds it, where the ``Self`` type is often a value
the file was handed and never names. The syntax analyzer, reading a typed
receiver, writes such a call on the receiver's type; the two conventions do
not meet on one edge, since only an edge with no module is completed.

WHERE THE OWNER IS, AS CODE WRITES IT

The modules in the symbol are where the impl or the declaration sits, and
that is often not a path code can write: ``HashMap`` is declared in
``std::collections::hash::map`` and written ``std::collections::HashMap``;
``Iterator`` in ``core::iter::traits::iterator`` and written
``std::iter::Iterator``. No part of the index says which modules are
public. So a module is stated only from one of three sources that are what
code writes, in this order:

1. A primitive (``str``, ``usize``, ``[T]`` as ``slice``) is its own name.
2. A name the prelude brings into every module is the path the prelude
   re-exports it from (:data:`PRELUDE`, read from ``std/src/prelude/v1.rs``
   and ``core/src/prelude/mod.rs`` of Rust 1.94.0: the 2024 edition's list,
   which holds the earlier ones).
3. A path some ``use`` declaration of the workspace writes for that name
   (:class:`WrittenPaths`), the calling file's before any other file's;
   ``use std::io::prelude::*`` writes its four.
   When the symbol says which crate and modules declare the owner, the
   written path must agree: it starts at that crate (``std``, ``core`` and
   ``alloc`` are one) and its own modules occur, in order, among the
   declaring ones (``std::sync::Mutex`` against ``sync/poison/mutex``).
   Two different paths that both agree name nothing.

Anything else names nothing, and the call stays without a module: a type
the workspace uses only as a value it was handed (``Chars`` from
``s.chars()``), a type written by its full path at every use and never
imported, a free function no ``use`` names.

LIMITS

- A generic parameter and a type are told apart by spelling: a ``Self``
  type of one capital letter is read as a parameter. A longer parameter
  name (``Fut``) is looked up as a type and found in neither source.
- The trait of a trait impl is looked up by name alone, since its crate is
  not stated: a dependency's own trait named ``Clone`` or ``Iterator``,
  implemented for some type, would be read as the prelude's.
- A trait in scope by a glob import is in no use table, and its methods
  are not named, except ``use std::io::prelude::*``, whose four names are a
  fixed list (:data:`GLOB_PRELUDES`). Nor is one in scope by a ``use``
  inside a block.
- A raw pointer, a tuple, a function pointer and a closure have no name
  here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Mapping, Optional, Set, Tuple

from hypergumbo_core.scip.descriptor import DescriptorKind, parse_scip_symbol

#: The crates code reaches through ``std``.
_STD_CRATES = frozenset({"std", "core", "alloc"})

#: Path heads that name the workspace's own code, never a library.
_OWN_HEADS = frozenset({"crate", "self", "super"})

#: A type or trait the prelude brings into every module -> the path it is
#: re-exported from. ``Debug`` and ``Hash`` are absent: the prelude exports
#: the derive macros of those names, not the traits.
PRELUDE: Mapping[str, str] = {
    **{name: f"std::marker::{name}" for name in ("Copy", "Send", "Sized", "Sync", "Unpin")},
    **{name: f"std::ops::{name}" for name in (
        "Drop", "Fn", "FnMut", "FnOnce", "AsyncFn", "AsyncFnMut", "AsyncFnOnce")},
    **{name: f"std::convert::{name}" for name in (
        "AsMut", "AsRef", "From", "Into", "TryFrom", "TryInto")},
    **{name: f"std::iter::{name}" for name in (
        "DoubleEndedIterator", "ExactSizeIterator", "Extend", "IntoIterator",
        "Iterator", "FromIterator")},
    **{name: f"std::cmp::{name}" for name in ("Eq", "Ord", "PartialEq", "PartialOrd")},
    **{name: f"std::future::{name}" for name in ("Future", "IntoFuture")},
    "Option": "std::option::Option",
    "Result": "std::result::Result",
    "Clone": "std::clone::Clone",
    "Default": "std::default::Default",
    "ToOwned": "std::borrow::ToOwned",
    "Box": "std::boxed::Box",
    "String": "std::string::String",
    "ToString": "std::string::ToString",
    "Vec": "std::vec::Vec",
}

#: A module code imports whole for its names -> what each name is. Read from
#: ``std/src/io/prelude.rs`` of Rust 1.94.0. A glob import of any other
#: module binds names this package cannot list.
GLOB_PRELUDES: Mapping[str, Mapping[str, str]] = {
    "std::io::prelude": {
        name: f"std::io::{name}" for name in ("BufRead", "Read", "Seek", "Write")},
}

#: A free function the prelude brings into every module -> its module.
PRELUDE_FUNCTIONS: Mapping[str, str] = dict.fromkeys(
    ("drop", "align_of", "align_of_val", "size_of", "size_of_val"), "std::mem")

_PRIMITIVES = frozenset({
    "bool", "char", "str", "f32", "f64",
    "u8", "u16", "u32", "u64", "u128", "usize",
    "i8", "i16", "i32", "i64", "i128", "isize",
})

#: What a ``Self`` type is written behind: a reference, with or without a
#: lifetime and ``mut``, and ``dyn``.
_BORROWED = re.compile(r"^(?:&\s*(?:'\w+\s+)?(?:mut\s+)?|dyn\s+)+")
_NAME = re.compile(r"^[^\W\d]\w*$")


def owner_name(written: str) -> Optional[str]:
    """The name a ``Self`` type or a trait is called by, from the text of its
    bracket, else None.

    ``Vec<T, A>`` is ``Vec``; ``&'a str`` is ``str``; ``[T]`` is ``slice``
    and ``[T; N]`` is ``array``; ``PartialEq<&B>`` is ``PartialEq``. One
    capital letter is a generic parameter and names nothing, as do a raw
    pointer, a tuple and a function pointer.
    """
    text = _BORROWED.sub("", written.strip())
    if text.startswith("[") and text.endswith("]"):
        return "array" if ";" in text else "slice"
    name = text.split("<", 1)[0].rsplit("::", 1)[-1].strip()
    if not _NAME.match(name) or (len(name) == 1 and name.isupper()):
        return None
    return name


def _crate(package: str) -> str:
    """A Cargo package as a path names it."""
    return "std" if package in _STD_CRATES else package.replace("-", "_")


@dataclass(frozen=True)
class Owner:
    """A type, a trait or (for a free function) nothing, that a member is
    written against, with what the symbol says of where it is declared."""

    name: Optional[str]  # axis: free-text — the type's or trait's name as source spells it; None for a free function
    crate: Optional[str]  # axis: free-text — the declaring crate as a path names it; None when the symbol does not say
    modules: Tuple[str, ...] = ()


@dataclass(frozen=True)
class Member:
    """What a symbol outside the workspace names: a member and the owners it
    can be written against, the first that can be named winning."""

    name: str  # axis: free-text — the member's name
    owners: Tuple[Owner, ...]


def member(symbol: str) -> Optional[Member]:
    """The member ``symbol`` names (module docstring, WHAT THE SYMBOL SAYS),
    else None: a type, a module, a field, a macro, or a shape not listed."""
    try:
        parsed = parse_scip_symbol(symbol)
    except ValueError:
        return None
    descriptors = parsed.descriptors
    if parsed.is_local or len(descriptors) < 2:
        return None
    crate = _crate(parsed.package_name)
    leaf = descriptors[-1]
    slot = descriptors[:-1]
    modules: List[str] = []
    for descriptor in slot:
        if descriptor.kind is not DescriptorKind.NAMESPACE:
            break
        modules.append(descriptor.name)
    rest = slot[len(modules):]
    declared_in = tuple(modules)
    if leaf.kind is DescriptorKind.TYPE:
        # ``Result#Ok#``: a variant under its enum.
        if len(rest) == 1 and rest[0].kind is DescriptorKind.TYPE and rest[0].name != "impl":
            return Member(leaf.name, (Owner(rest[0].name, crate, declared_in),))
        return None
    if leaf.kind is not DescriptorKind.METHOD:
        return None
    if not rest:
        return Member(leaf.name, (Owner(None, crate, declared_in),))
    if rest[0].kind is not DescriptorKind.TYPE:
        return None
    if rest[0].name != "impl":
        # A method the trait (or type) itself declares.
        return Member(leaf.name, (Owner(rest[0].name, crate, declared_in),)) if len(rest) == 1 else None
    brackets = rest[1:]
    if not 1 <= len(brackets) <= 2 or any(
            b.kind is not DescriptorKind.TYPE_PARAMETER for b in brackets):
        return None
    self_type = owner_name(brackets[0].name)
    if len(brackets) == 1:
        # An inherent impl sits in the crate that declares the type.
        return Member(leaf.name, (Owner(self_type, crate, declared_in),)) if self_type else None
    # A trait impl's method is the trait's (module docstring).
    trait = owner_name(brackets[1].name)
    return Member(leaf.name, (Owner(trait, None),)) if trait else None


def _agrees(path: str, owner: Owner) -> bool:
    """Whether a written path can be ``owner``'s, by what the symbol says of
    where the owner is declared (module docstring, source 3)."""
    head, *middle = path.split("::")[:-1]
    if owner.crate is None:
        return True
    if head != owner.crate and not (owner.crate == "std" and head in _STD_CRATES):
        return False
    declared = iter(owner.modules)
    return all(module in declared for module in middle)


class WrittenPaths:
    """The library paths the workspace's ``use`` declarations write, by the
    name each ends in.

    ``tables`` maps a document to its use table (local name -> the full path
    it names, the syntax analyzer's reading of the file). A path into the
    workspace itself (``crate::``, ``self::``, ``super::``) and a bare
    one-segment path are not library paths and are left out.
    """

    def __init__(self, tables: Mapping[str, Mapping[str, str]]) -> None:
        self._in_file: Dict[str, Dict[str, Set[str]]] = {}
        self._anywhere: Dict[str, Set[str]] = {}
        for document, table in tables.items():
            for path in table.values():
                parts = path.split("::")
                if len(parts) < 2 or parts[0] in _OWN_HEADS:
                    continue
                self._in_file.setdefault(document, {}).setdefault(parts[-1], set()).add(path)
                self._anywhere.setdefault(parts[-1], set()).add(path)

    def path_of(self, document: str, name: str, owner: Owner) -> Optional[str]:
        """The one written path ending in ``name`` that agrees with
        ``owner``: the calling file's, else the workspace's, else None."""
        for candidates in (self._in_file.get(document, {}).get(name, ()), self._anywhere.get(name, ())):
            agreeing = sorted(path for path in candidates if _agrees(path, owner))
            if len(agreeing) == 1:
                return agreeing[0]
            if agreeing:
                return None
        return None


def module_of(found: Member, document: str, written: WrittenPaths) -> Optional[str]:
    """The module a call of ``found`` is written against in ``document``
    (module docstring, WHERE THE OWNER IS), else None."""
    for owner in found.owners:
        of_std = owner.crate in (None, "std")
        if owner.name is None:
            if of_std and found.name in PRELUDE_FUNCTIONS:
                return PRELUDE_FUNCTIONS[found.name]
            path = written.path_of(document, found.name, owner)
            if path is not None:
                return path.rsplit("::", 1)[0]
            continue
        if of_std and (owner.name in _PRIMITIVES or owner.name in ("slice", "array")):
            return owner.name
        if of_std and owner.name in PRELUDE:
            return PRELUDE[owner.name]
        path = written.path_of(document, owner.name, owner)
        if path is not None:
            return path
    return None
