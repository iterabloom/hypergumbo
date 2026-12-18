# SPDX-License-Identifier: AGPL-3.0-or-later
"""One home for "how a language qualifies a member name onto its owner".

Recorded independently in several consumers, this fact drifts: a linker
that hand-rolls ``#`` and ``.`` but **not** ``::`` returns ``owner=None`` for
every Rust member and cannot fire for that language at all (history:
INV-tihim).

Deliberately NOT folded into ``qualified_name_axis``. That module maps a
language to the separator of its *fully-qualified module path* (``php`` →
``\\``, ``rust`` → ``::``). This one is about the separator between an
**owner and its member** in ``Symbol.name``. They coincide for Rust and
diverge for PHP, whose members are emitted dotted while its qualified names
use a backslash — so reusing the qualified-name policy here would silently
mis-split every PHP member.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.member_names import (
    MEMBER_NAME_SEPARATORS,
    find_hand_rolled_separator_literals,
    mask_type_arguments,
    member_owner,
    member_short_name,
    specialized_template,
    split_member_name,
    split_outside_arguments,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_splits_every_separator_the_analyzers_emit() -> None:
    assert split_member_name("User.save") == ("User", "save")
    assert split_member_name("User#save") == ("User", "save")          # ruby
    assert split_member_name("MyTrait::method") == ("MyTrait", "method")  # rust / cpp
    assert split_member_name("save") == (None, "save")


def test_rsplit_keeps_the_immediate_owner_not_the_root() -> None:
    """A dotted FQN's owner is the enclosing type, not the top package."""
    assert split_member_name("com.example.UserService.getUsers") == (
        "com.example.UserService", "getUsers",
    )
    assert split_member_name("Outer.Inner.do_thing") == ("Outer.Inner", "do_thing")


def test_the_member_boundary_is_the_last_separator_in_the_name() -> None:
    """Whichever separator stands last is the one before the member.

    Ruby emits ``Foo::Bar#baz`` for a namespaced instance method and
    ``Foo::Bar.baz`` for a namespaced class method. A fixed order that
    tries ``#`` and ``::`` before ``.`` is right for the first name and
    wrong for the second: it answers ``("Foo", "Bar.baz")``, an owner that
    is the namespace and a member that is no method's name, so the method
    is contained by the wrong module or class.
    """
    assert split_member_name("Foo::Bar#baz") == ("Foo::Bar", "baz")
    assert split_member_name("Foo::Bar.baz") == ("Foo::Bar", "baz")
    assert split_member_name("a.b::c") == ("a.b", "c")
    assert split_member_name("::Top::Service.using") == ("::Top::Service", "using")
    assert MEMBER_NAME_SEPARATORS == ("#", "::", ".")


def test_a_separator_with_nothing_on_one_side_is_not_a_boundary() -> None:
    """A member is named something, and so is its owner.

    Scala's cons method is ``List.::``: the ``::`` ends the name, so it is
    the member, and the boundary is the dot. A leading separator has no owner
    before it (Ruby's ``::Top``, a Makefile's ``.PHONY``).
    """
    assert split_member_name("List.::") == ("List", "::")
    assert split_member_name("::Top") == (None, "::Top")
    assert split_member_name(".PHONY") == (None, ".PHONY")
    assert split_member_name("Foo#") == (None, "Foo#")


def test_owner_and_short_name_are_consistent_with_split() -> None:
    for name in ("User.save", "User#save", "MyTrait::method", "save",
                 "com.example.S.get", "Foo::Bar#baz", "Foo::Bar.baz", "List.::"):
        owner, short = split_member_name(name)
        assert member_owner(name) == owner
        assert member_short_name(name) == short


def test_short_name_of_an_unqualified_name_is_itself() -> None:
    """Only an unqualified name is its own short name.

    A short name of ``"MyTrait::method"`` that is the WHOLE name means the
    name-match against an implementor's ``"Square::area"`` can never
    succeed. An unqualified name returning itself is correct; a *qualified*
    one returning itself is the defect.
    """
    assert member_short_name("area") == "area"
    assert member_short_name("MyTrait::area") == "area"


def test_no_module_hand_rolls_the_separator_tuple() -> None:
    """Live-tree linter: the fact has one home.

    Flags any module outside ``member_names`` that enumerates two or more of
    the separators as a literal collection — the shape a re-declared copy
    takes. Per-site uses of a single separator (``name.rsplit(".", 1)`` for a
    known-dotted value) are not flagged; the defect is re-declaring the
    *vocabulary*, not using one member of it.
    """
    offenders = find_hand_rolled_separator_literals(REPO_ROOT)
    assert offenders == [], (
        "modules re-declare the member-name separator vocabulary; import "
        "MEMBER_NAME_SEPARATORS / split_member_name instead:\n  "
        + "\n  ".join(offenders)
    )


def test_linter_detects_a_planted_copy(tmp_path: Path) -> None:
    """Non-vacuity — the live-tree test must be able to fail."""
    pkg = tmp_path / "packages" / "hypergumbo-core" / "src" / "hypergumbo_core"
    pkg.mkdir(parents=True)
    (pkg / "offender.py").write_text('SEPS = ("#", "::", ".")\n')
    offenders = find_hand_rolled_separator_literals(tmp_path)
    assert len(offenders) == 1
    assert "offender.py" in offenders[0]


def test_linter_ignores_single_separator_use(tmp_path: Path) -> None:
    """Using one separator is not re-declaring the vocabulary."""
    pkg = tmp_path / "packages" / "hypergumbo-core" / "src" / "hypergumbo_core"
    pkg.mkdir(parents=True)
    (pkg / "fine.py").write_text('def f(n):\n    return n.rsplit(".", 1)[-1]\n')
    assert find_hand_rolled_separator_literals(tmp_path) == []


def test_a_separator_inside_type_arguments_is_no_boundary() -> None:
    """A C++ specialization's name holds its arguments, ``::`` and ``.`` among
    them; its owner and its own name are read outside them."""
    assert split_member_name("Tp<a::Maybe<T>>::Write") == ("Tp<a::Maybe<T>>", "Write")
    assert split_member_name("n::Tp<a::B, c::D>") == ("n", "Tp<a::B, c::D>")
    assert split_member_name("Tp<Args...>") == (None, "Tp<Args...>")
    assert split_member_name("F<auto(a::B)->c::D>::f") == ("F<auto(a::B)->c::D>", "f")


def test_an_operator_opens_no_argument_list() -> None:
    """Controls: the ``<`` of an operator's name, and one nothing closes."""
    assert split_member_name("A::operator<") == ("A", "operator<")
    assert split_member_name("A<b::C>::operator<=>") == ("A<b::C>", "operator<=>")
    assert split_member_name("A::operator->") == ("A", "operator->")
    assert split_member_name("Foo#<=>") == ("Foo", "<=>")
    assert split_member_name("a::f<b::c") == ("a::f<b", "c")
    assert mask_type_arguments("myoperator<a::b>::f") == "myoperator<    >::f"


def test_a_name_is_split_outside_its_arguments() -> None:
    assert split_outside_arguments("n::Tp<a::B>::f", "::") == ["n", "Tp<a::B>", "f"]
    assert split_outside_arguments("f", "::") == ["f"]


def test_the_template_a_specialization_names() -> None:
    assert specialized_template("n::Tp<a::B<C>>") == "n::Tp"
    assert specialized_template("n::Tp<a::B>::Inner") is None
    assert specialized_template("n::Tp") is None


def test_only_the_word_before_a_bracket_is_read() -> None:
    """The text before each outermost ``<`` is not searched again for it: 20,000
    argument lists in one text (a generated method chain) are masked at once."""
    chain = ".Add<a::B>(1)" * 20_000
    assert mask_type_arguments(chain) == ".Add<    >(1)" * 20_000
    assert mask_type_arguments("f <a::b>") == "f <    >"
    assert mask_type_arguments("operator <a>") == "operator <a>"
    assert mask_type_arguments("<a>") == "<a>"
