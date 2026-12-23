# SPDX-License-Identifier: AGPL-3.0-or-later
"""Single home for the owner/member separator vocabulary in ``Symbol.name``.

Analyzers qualify a member's ``Symbol.name`` with its owner, and the joining
character differs by language: ``User.save`` (java, python, typescript,
dart, kotlin, scala, php), ``User#save`` (ruby instance methods),
``MyTrait::method`` (rust, cpp, hack, tcl). Any consumer that wants to
recover "which type owns this member?" or "what is its short name?" has to
know that vocabulary.

Why this module exists
----------------------
It was recorded in three places and they disagreed (INV-tihim):

* ``linkers/containment`` — ``("#", "::", ".")``, correct;
* ``linkers/type_hierarchy`` — hand-rolled ``#`` and ``.`` and **not**
  ``::``, so ``_get_class_name_from_method`` returned ``None`` for every
  Rust member and ``_get_method_short_name("MyTrait::method")`` returned the
  whole string. The linker that emits interface-method → impl-method
  dispatch for every language was therefore structurally incapable of firing
  for Rust, which is why a Rust-specific dispatch linker exists at all;
* ``linkers/method_call_recovery`` — a third complete copy of the tuple.

Not the same fact as ``qualified_name_axis``
--------------------------------------------
That module maps a language to the separator of its fully-qualified *module
path* (``rust`` → ``::``, ``php`` → ``\\``). This one is the separator
between an **owner and its member** in ``Symbol.name``. The two coincide for
Rust and diverge for PHP, whose members are emitted dotted (``Square.area``)
while its qualified names use a backslash. Folding them would silently
mis-split every PHP member — the same one-word-two-meanings shape the
fundamental-concept audit exists to catch.

The boundary is the last separator in the name
----------------------------------------------
A name can carry more than one separator: Ruby's namespaced instance method
is ``Foo::Bar#baz`` and its namespaced class method ``Foo::Bar.baz``. In
both the member is what follows the LAST separator, whichever it is. The
rule this module began with tried ``#`` and ``::`` before ``.``; that is
right for the first name and wrong for the second, which it split into the
namespace ``Foo`` and a member ``Bar.baz`` that is no method's name. A
separator with nothing before it or nothing after it is not a boundary
(Scala's cons method ``List.::`` is owned by ``List``; ``::Top`` and
``.PHONY`` have no owner). This is the kind of detail that decays when each
caller re-derives it, which is why the split is one function.

A separator inside template or generic arguments is not a boundary either:
C++ names the member of a class-template specialization
``ParamTraits<mozilla::Maybe<T>>::Write``, whose owner is
``ParamTraits<mozilla::Maybe<T>>``, a type with no owner of its own
(``mask_type_arguments``).

What it still gets wrong: a member whose own name contains a separator. A
JavaScript private member written ``Foo.#secret`` would split at the ``#``;
a Kotlin or Groovy method named by a string with a dot in it splits at that
dot. No analyzer output seen so far carries the first form.

Re-declaration is enforced by ``find_hand_rolled_separator_literals``, which
fails the build on any literal tuple/list/set in hypergumbo-core's source made
only of these separators (two or more of them); single separators, collections
containing any other separator, and per-language analyzer packages are exempt.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Final

# The separators, in no order that matters: the split takes whichever stands
# last in the name (see the module docstring). Do not re-declare this tuple
# elsewhere; ``find_hand_rolled_separator_literals`` fails the build.
MEMBER_NAME_SEPARATORS: Final[tuple[str, ...]] = ("#", "::", ".")


_WORD_CHARACTER = re.compile(r"\w")


def _opens_arguments(name: str, at: int) -> bool:
    """Whether the ``<`` at ``name[at]`` opens an argument list: a name
    stands before it. An operator's own name (``operator<``, Ruby
    ``Foo#<=>``) is no such name. Only that one word is read, whatever
    stands before it: ``name`` can be the text of a long method chain with
    arguments at every link."""
    end = at
    while end and name[end - 1].isspace():
        end -= 1
    start = end
    while start and _WORD_CHARACTER.match(name[start - 1]):
        start -= 1
    return start < end and name[start:end] != "operator"


def mask_type_arguments(name: str) -> str:
    """``name`` with the text between each outermost ``<`` and its ``>``
    blanked, every other character at its own index: where the separators
    that split ``name`` are, not those inside an argument
    (``Tp<a::B>::f`` -> ``Tp<    >::f``). A ``<`` that nothing closes, an
    operator's (``operator<<``) and the ``>`` of ``->`` open or close
    nothing."""
    if "<" not in name:
        return name
    out = list(name)
    opened: list[int] = []
    for at, char in enumerate(name):
        if char == "<" and (opened or _opens_arguments(name, at)):
            opened.append(at)
        elif char == ">" and opened and name[at - 1] != "-":
            start = opened.pop()
            if not opened:
                out[start + 1:at] = " " * (at - start - 1)
    return "".join(out)


def split_outside_arguments(name: str, separator: str) -> list[str]:
    """``name`` split on each ``separator`` that is not inside type arguments:
    ``n::Tp<a::B>::f`` on ``::`` is ``n``, ``Tp<a::B>``, ``f``."""
    outside = mask_type_arguments(name)
    parts: list[str] = []
    at = 0
    while (end := outside.find(separator, at)) >= 0:
        parts.append(name[at:end])
        at = end + len(separator)
    return [*parts, name[at:]]


def specialized_template(name: str) -> str | None:
    """The template a TYPE's name specializes: ``ns::Tp`` for
    ``ns::Tp<a::B>``, None for a name that ends in no argument list (a type
    nested in a specialization, ``Tp<int>::Inner``, among them)."""
    masked = mask_type_arguments(name)
    return name[:masked.rfind("<")] if masked.endswith(">") and "<" in masked else None


def split_member_name(name: str) -> tuple[str | None, str]:
    """Split a qualified member name into ``(owner, short_name)``.

    The split is at the LAST separator that has text on both sides, so the
    owner is the *immediate* one: ``com.example.UserService.getUsers`` yields
    the enclosing type rather than the root package, and ``Foo::Bar.baz``
    yields ``Foo::Bar``. An unqualified name yields ``(None, name)``.
    """
    member_starts = 0
    owner: str | None = None
    outside = mask_type_arguments(name)
    for separator in MEMBER_NAME_SEPARATORS:
        at = outside.rfind(separator)
        after = at + len(separator)
        if at > 0 and member_starts < after < len(name):
            member_starts, owner = after, name[:at]
    return owner, name[member_starts:]


def member_owner(name: str) -> str | None:
    """The owning type's name, or None when *name* is unqualified."""
    return split_member_name(name)[0]


def member_short_name(name: str) -> str:
    """The member's own name, with any owner qualification stripped."""
    return split_member_name(name)[1]


def find_hand_rolled_separator_literals(repo_root: Path) -> list[str]:
    """Find modules re-declaring the separator vocabulary as a literal.

    Flags a literal collection containing two or more separators — the shape
    every prior copy took. Three exemptions, each principled:

    * A *single* separator is not flagged. ``name.rsplit(".", 1)`` on a value
      known to be dotted uses one member of the vocabulary rather than
      re-declaring it, and flagging those would drown the signal.
    * A set containing a separator **outside** this vocabulary is a different,
      broader one and is left alone. ``{".", "::", "\\\\"}`` is about
      namespaced *qualified names* — PHP members are emitted dotted, so a site
      that reaches for ``\\\\`` is not asking this module's question. Folding
      those in would recreate the one-word-two-meanings confusion this module
      exists to avoid.
    * Per-language analyzer packages are exempt: ``ruby.py`` naming ``#`` and
      ``.`` is correct — those are Ruby's separators, not a general policy.
    """
    seps = set(MEMBER_NAME_SEPARATORS)
    offenders: list[str] = []
    for pkg_src in sorted((repo_root / "packages").glob("*/src")):
        if not pkg_src.parent.name.startswith("hypergumbo-core"):
            continue
        for path in sorted(pkg_src.rglob("*.py")):
            if path.name == "member_names.py":
                continue
            try:
                tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
            except SyntaxError:  # pragma: no cover - package source is valid
                continue
            for node in ast.walk(tree):
                if not isinstance(node, (ast.Tuple, ast.List, ast.Set)):
                    continue
                values = [
                    e.value for e in node.elts
                    if isinstance(e, ast.Constant) and isinstance(e.value, str)
                ]
                if len(values) != len(node.elts):
                    continue
                present = set(values)
                if len(present & seps) < 2 or not present <= seps:
                    continue
                offenders.append(
                    f"{path.relative_to(repo_root)}:{node.lineno}: {values} "
                    f"re-declares the member-name separator vocabulary — import "
                    f"MEMBER_NAME_SEPARATORS or call split_member_name()",
                )
    return offenders
