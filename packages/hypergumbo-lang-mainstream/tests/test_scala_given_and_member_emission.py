# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/scala.py
"""Scala declarations emitted or dropped by WI-nugod's no-bump parts.

- An anonymous ``given`` is named as the Scala 3 compiler names it
  (``given_Ord_Long``; scala3's ``Desugar.inventGivenName``).
- A ``def`` or ``val`` listed by a structural type or a refinement declares
  nothing and is no symbol.
- A class parameter that is a member (``val`` / ``var``, or a case class's
  first clause) is a ``field``.

Each test runs the real analyzer on source text: reach first, then the
property, then a control that must stay as it was.
"""
from pathlib import Path

from hypergumbo_lang_mainstream.scala import analyze_scala


def _symbols(root: Path, text: str):
    (root / "A.scala").write_text(text)
    return analyze_scala(root).symbols


class TestAnonymousGivenNames:
    SOURCE = """package p
object Inst {
  given Ordering[Long] = Ordering.Long
  given intOrd: Ordering[Int] = Ordering.Int
  given [T](using o: Ord[T]): Ord[List[T]] = null
  given Conversion[String, Int] = _.length
  given (Int, String) = (1, "")
  given Conversion[Int => String, A | B] = null
  given (Int => String) = null
  given (A | B) = null
  given a.b.Ord[x.type] = null
  given Ord[Int] @unchecked = null
  given ("a") = null
}
"""

    def test_names_follow_the_compiler(self, tmp_path: Path) -> None:
        instances = [s for s in _symbols(tmp_path, self.SOURCE) if s.kind == "instance"]
        assert [s.name for s in instances] == [
            "given_Ordering_Long", "intOrd", "given_Ord_List", "given_Conversion_String_Int",
            "given_Int_String", "given_Conversion_Function_|", "given_Int_to_String",
            "given_|_A_B", "given_Ord_x_type", "given_Ord_Int", "given_",
        ]
        first = instances[0]
        assert first.qualified_name == "p.Inst.given_Ordering_Long"
        assert len({s.stable_id for s in instances}) == len(instances)
        assert all(s.stable_id for s in instances)

    def test_a_template_given_the_grammar_misreads_is_not_named(self, tmp_path: Path) -> None:
        # Control: ``given T with { .. }`` parses as an error that swallows the
        # next given; no name is invented from a type that is not its own.
        symbols = _symbols(tmp_path, """object Inst {
  given Show[Long] with { def show(a: Long): String = "" }
  given Conversion[String, Int] = _.length
}
""")
        assert not [s for s in symbols if s.kind == "instance"]

    def test_a_local_or_misparsed_anonymous_given_is_not_emitted(self, tmp_path: Path) -> None:
        symbols = _symbols(tmp_path, """object Q {
  def value(using F[T]): Int =
    given Quotes = null
    1
  given named: [N <: Tuple] => (ord: Ordering[N]) => Ordering[List[N]]:
    def compare(x: Int, y: Int): Int = 1
  given Ord[Long] = null
}
""")
        # Control: the member anonymous given in the same object is emitted.
        assert [s.name for s in symbols if s.kind == "instance"] == ["given_Ord_Long"]


class TestStructuralTypeMembers:
    SOURCE = """package p
class K {
  def st(r: { def close(): Unit; val n: Int }): Int = 1
  type Closeable = { def close(): Unit; val m: Int }
  val x: AnyRef { def foo: Int } = null
  def real(): Int = 1
  val y: Int = 2
}
"""

    def test_listed_members_are_no_symbols(self, tmp_path: Path) -> None:
        names = {s.name for s in _symbols(tmp_path, self.SOURCE)}
        assert {"K.st", "K.x", "K.real", "K.y"} <= names
        assert not names & {"K.close", "K.n", "K.m", "K.foo"}


class TestClassParameterFields:
    SOURCE = """package p
case class P(a: Int, var b: String)(implicit c: Ord)
class C(val a: Int, b: String, private val d: Long = 3) { val e: Int = 1 }
"""

    def test_member_parameters_are_fields(self, tmp_path: Path) -> None:
        fields = {s.name: s for s in _symbols(tmp_path, self.SOURCE) if s.kind == "field"}
        assert set(fields) == {"P.a", "P.b", "C.a", "C.d", "C.e"}
        assert fields["C.d"].modifiers == ["private"]
        assert fields["C.d"].is_exported is False
        assert fields["P.a"].signature == "Int"
        assert fields["P.a"].qualified_name == "p.P.a"
        assert len({s.stable_id for s in fields.values()}) == len(fields)

    def test_parameter_field_hashes_as_the_body_val_would(self, tmp_path: Path) -> None:
        # A ``class C(val a: Int)`` and a ``class C { val a: Int = 0 }`` declare
        # one member; both spellings hash alike.
        (tmp_path / "x").mkdir()
        (tmp_path / "y").mkdir()
        param = next(s for s in _symbols(tmp_path / "x", "class C(val a: Int)\n") if s.name == "C.a")
        body = next(s for s in _symbols(tmp_path / "y", "class C { val a: Int = 0 }\n") if s.name == "C.a")
        assert param.stable_id == body.stable_id


class TestGivenTypeHashed:
    """Scheme v21 (WI-nugod part 3): a given's type is hashed, read as a
    ``def``'s signature is; before, the slot was empty."""

    def _given(self, root: Path, sub: str, text: str):
        (root / sub).mkdir()
        return next(s for s in _symbols(root / sub, text) if s.kind == "instance")

    def test_retyping_a_given_moves_its_id_layout_does_not(self, tmp_path: Path) -> None:
        a = self._given(tmp_path, "a", "object O {\n  given a: Ordering[Int] = null\n}\n")
        b = self._given(tmp_path, "b", "object O {\n  given a: Ordering[Short] = null\n}\n")
        c = self._given(tmp_path, "c", "object O {\n\n  given a:   Ordering[ Int ] = null\n}\n")
        assert a.stable_id != b.stable_id
        assert a.stable_id == c.stable_id

    def test_type_parameters_and_using_clauses_are_hashed(self, tmp_path: Path) -> None:
        a = self._given(tmp_path, "a", "object O {\n  given ol[T](using o: Ord[T]): Ord[List[T]] = null\n}\n")
        b = self._given(tmp_path, "b", "object O {\n  given ol[U](using o: Ord[U]): Ord[List[U]] = null\n}\n")
        c = self._given(tmp_path, "c", "object O {\n  given ol[T]: Ord[List[T]] = null\n}\n")
        assert a.stable_id == b.stable_id
        assert a.stable_id != c.stable_id


class TestCompanionLabel:
    """Scheme v21 (WI-zopan): a companion object's label is ``companion A``,
    the word Kotlin's companion members carry."""

    SOURCE = """package p
class A { def m(x: Int): Int = 1 }
object A { def m(x: Int): Int = 2 }
trait T { def t(): Int }
object T { def t(): Int = 1 }
object Lone { def m(x: Int): Int = 3 }
"""

    def test_companion_and_class_members_do_not_tie(self, tmp_path: Path) -> None:
        methods = [s for s in _symbols(tmp_path, self.SOURCE) if s.name in ("A.m", "T.t")]
        assert len(methods) == 4
        assert len({s.stable_id for s in methods}) == 4
        # The reader's name is unchanged: no label word in it.
        assert {s.qualified_name for s in methods} == {"p.A.m", "p.T.t"}

    def test_an_object_without_a_companion_type_is_unlabelled(self, tmp_path: Path) -> None:
        # Control: ``object Lone``'s member hashes as before (no companion),
        # and the companion objects' own ids do not hash their own label.
        for sub in ("h", "x", "y"):
            (tmp_path / sub).mkdir()
        alone = _symbols(tmp_path / "x", "package p\nobject Lone { def m(x: Int): Int = 3 }\n")
        paired = _symbols(tmp_path / "y", "package p\nclass Lone\nobject Lone { def m(x: Int): Int = 3 }\n")
        here = {s.kind: s.stable_id for s in _symbols(tmp_path / "h", self.SOURCE) if s.name in ("Lone", "Lone.m")}
        assert here["method"] == next(s.stable_id for s in alone if s.name == "Lone.m")
        assert next(s.stable_id for s in paired if s.name == "Lone.m") != here["method"]
        assert next(s.stable_id for s in paired if s.kind == "object") == next(
            s.stable_id for s in alone if s.kind == "object")


class TestRootPrefixFold:
    """Scheme v21 (WI-jogih): ``_root_.`` no longer keeps a default type out
    of the fold inside a type argument."""

    def _f(self, root: Path, sub: str, param: str):
        (root / sub).mkdir()
        text = f"package p\nclass S {{ def f(xs: {param}): Unit = () }}\n"
        return next(s for s in _symbols(root / sub, text) if s.name == "S.f").stable_id

    def test_rooted_default_type_folds(self, tmp_path: Path) -> None:
        plain = self._f(tmp_path, "a", "Option[Int]")
        assert self._f(tmp_path, "b", "Option[_root_.scala.Int]") == plain
        assert self._f(tmp_path, "c", "Option[scala.Int]") == plain

    def test_a_rooted_path_that_is_no_default_is_kept(self, tmp_path: Path) -> None:
        # Control: a rooted project path keeps its root (``_root_.a.Foo`` may
        # not be the ``a.Foo`` a nested package declares).
        assert self._f(tmp_path, "a", "Option[_root_.a.Foo]") != self._f(tmp_path, "b", "Option[Int]")
        assert self._f(tmp_path, "c", "Option[_root_.a.Foo]") != self._f(tmp_path, "d", "Option[a.Foo]")
