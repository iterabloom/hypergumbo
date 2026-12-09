# SPDX-License-Identifier: AGPL-3.0-or-later
"""Where an untyped receiver's value comes from, as the caller's code states it (WI-sisam).

A method call whose receiver has no inferred type goes out as an ``external``
stub. The method-call-recovery linker then guesses its receiver is a class the
caller constructs (``class_hint``), and that guess is wrong whenever the code
says otherwise: ``f"{v:,}".replace(..)`` is ``str.replace``, ``F.col(c).max()``
is whatever ``col`` returns, ``out = []; out.append(x)`` is ``list.append``.

The stub now carries what the analyzer read:

- ``receiver_builtin_value``: every value the receiver can hold is builtin (a
  literal, an f-string, a display, a comprehension, a call of an unshadowed
  builtin value constructor);
- ``receiver_produced_by``: every non-builtin value is the result of a call of
  one callable short name.

Neither is stamped when any value has another source (a parameter, a loop
target, an attribute ...). Each test asserts the fact on the stub of the call it
is about, with a control beside it.
"""

from __future__ import annotations

import ast
from pathlib import Path

from hypergumbo_lang_mainstream.py import (
    _receiver_value_bindings,
    _receiver_value_facts,
    analyze_python,
)

_FACTS = ("receiver_builtin_value", "receiver_produced_by")


def _facts(tmp_path: Path, source: str, method: str) -> dict:
    """The receiver-value facts on the one stub of ``.<method>()``."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "app.py").write_text(source)
    stubs = [
        e for e in analyze_python(tmp_path).edges
        if e.dst.endswith(f":{method}:unresolved")
    ]
    assert len(stubs) == 1, [e.dst for e in stubs]  # reach: the call has its stub
    meta = stubs[0].meta or {}
    return {k: meta[k] for k in _FACTS if k in meta}


class TestTheStubSaysWhereTheReceiverComesFrom:
    def test_an_f_string_receiver_is_a_builtin_value(self, tmp_path: Path) -> None:
        src = 'def f(v, sep):\n    return f"{v:,}".replace(",", sep)\n'
        assert _facts(tmp_path, src, "replace") == {"receiver_builtin_value": True}

    def test_a_list_local_is_a_builtin_value(self, tmp_path: Path) -> None:
        src = "def f(xs):\n    out = []\n    out.append(xs)\n    return out\n"
        assert _facts(tmp_path, src, "append") == {"receiver_builtin_value": True}

    def test_a_builtin_constructor_local_is_a_builtin_value(self, tmp_path: Path) -> None:
        src = "def f(x):\n    seen = set()\n    seen.add(x)\n    return seen\n"
        assert _facts(tmp_path, src, "add") == {"receiver_builtin_value": True}

    def test_a_rebound_builtin_name_is_an_ordinary_call(self, tmp_path: Path) -> None:
        """Control: ``set`` imported from elsewhere is not the builtin."""
        src = (
            "from bag import set\n\n"
            "def f(x):\n    seen = set()\n    seen.add(x)\n    return seen\n"
        )
        assert _facts(tmp_path, src, "add") == {"receiver_produced_by": "set"}

    def test_a_call_result_receiver_names_its_producer(self, tmp_path: Path) -> None:
        src = "import F\n\ndef f(c):\n    return F.col(c).max()\n"
        assert _facts(tmp_path, src, "max") == {"receiver_produced_by": "col"}

    def test_a_local_assigned_from_a_call_names_its_producer(self, tmp_path: Path) -> None:
        src = (
            "from lib import constraint_of\n\n"
            "def f(m):\n    t = constraint_of(m)\n    return t.difference(m)\n"
        )
        assert _facts(tmp_path, src, "difference") == {
            "receiver_produced_by": "constraint_of",
        }

    def test_a_builtin_value_beside_one_producer_names_the_producer(
        self, tmp_path: Path,
    ) -> None:
        src = (
            "def f(c, make):\n    x = None\n    if c:\n        x = make()\n"
            "    return x.run()\n"
        )
        assert _facts(tmp_path, src, "run") == {"receiver_produced_by": "make"}

    def test_two_producers_state_nothing(self, tmp_path: Path) -> None:
        src = (
            "def f(c, a, b):\n    x = a.one()\n    if c:\n        x = b.two()\n"
            "    return x.run()\n"
        )
        assert _facts(tmp_path, src, "run") == {}

    def test_a_parameter_states_nothing(self, tmp_path: Path) -> None:
        src = "def f(p):\n    p = p or []\n    return p.append(1)\n"
        assert _facts(tmp_path, src, "append") == {}

    def test_a_loop_target_states_nothing(self, tmp_path: Path) -> None:
        src = "def f(ps):\n    p = []\n    for p in ps:\n        p.append(1)\n"
        assert _facts(tmp_path, src, "append") == {}

    def test_a_local_from_an_attribute_states_nothing(self, tmp_path: Path) -> None:
        src = "def f(o):\n    x = o.items\n    return x.append(1)\n"
        assert _facts(tmp_path, src, "append") == {}

    def test_a_module_global_is_read_from_the_module(self, tmp_path: Path) -> None:
        src = "REG = {}\n\ndef f(k):\n    return REG.get(k)\n"
        assert _facts(tmp_path, src, "get") == {"receiver_builtin_value": True}

    def test_a_module_global_a_function_rebinds_states_nothing(
        self, tmp_path: Path,
    ) -> None:
        src = (
            "REG = {}\n\ndef reset(make):\n    global REG\n    REG = make()\n\n"
            "def f(k):\n    return REG.get(k)\n"
        )
        assert _facts(tmp_path, src, "get") == {}

    def test_a_closure_variable_states_nothing(self, tmp_path: Path) -> None:
        """The enclosing function binds the name: not the module's ``REG``."""
        src = (
            "REG = {}\n\ndef outer(reg):\n    REG = reg\n"
            "    def inner(k):\n        return REG.get(k)\n    return inner\n"
        )
        assert _facts(tmp_path, src, "get") == {}

    def test_an_imported_name_states_nothing(self, tmp_path: Path) -> None:
        src = "from lib import REG\n\ndef f(k):\n    return REG.get(k)\n"
        assert _facts(tmp_path, src, "get") == {}

    def test_a_subscript_receiver_states_nothing(self, tmp_path: Path) -> None:
        src = "def f(xs):\n    return xs[0].append(1)\n"
        assert _facts(tmp_path, src, "append") == {}

    def test_module_level_code_reads_the_module(self, tmp_path: Path) -> None:
        src = "out = []\nout.append(1)\n"
        assert _facts(tmp_path, src, "append") == {"receiver_builtin_value": True}

    def test_a_typed_receiver_carries_its_type_not_these_facts(
        self, tmp_path: Path,
    ) -> None:
        """Control: a local constructed from a class of the file is typed."""
        src = (
            "class Box:\n    pass\n\n"
            "def f():\n    b = Box()\n    return b.inherited()\n"
        )
        tmp_path.mkdir(parents=True, exist_ok=True)
        (tmp_path / "app.py").write_text(src)
        stub = next(
            e for e in analyze_python(tmp_path).edges
            if e.dst.endswith(":inherited:unresolved")
        )
        assert (stub.meta or {}).get("receiver_type_hint") == "Box"
        assert not set(_FACTS) & set(stub.meta or {})


def _bindings(source: str) -> dict:
    fn = ast.parse(source).body[0]
    assert isinstance(fn, ast.FunctionDef)
    return _receiver_value_bindings(fn)


def test_a_module_table_reads_globals_and_any_global_statement() -> None:
    table = _receiver_value_bindings(ast.parse(
        "A = []\nB = 1\ndef f():\n    global B\n    B = 2\n",
    ))
    assert [type(v).__name__ for v in table["A"]] == ["List"]
    assert table["B"] is None
    assert table["f"] is None


class TestEveryOtherBindingMakesTheNameUnknown:
    """The table maps a name to its assigned values only when plain assignments
    are ALL of its bindings; each other binding form makes it ``None``."""

    def test_plain_annotated_and_walrus_assignments_are_read(self) -> None:
        table = _bindings(
            "def f():\n    a = 1\n    b: list = []\n    c: int\n"
            "    if (d := g()):\n        pass\n"
        )
        assert [type(v).__name__ for v in table["a"]] == ["Constant"]
        assert [type(v).__name__ for v in table["b"]] == ["List"]
        assert "c" not in table  # an annotation alone binds nothing
        assert [type(v).__name__ for v in table["d"]] == ["Call"]

    def test_each_other_binding_form_is_unknown(self) -> None:
        table = _bindings(
            "def f(p, *va, k=1, **kw):\n"
            "    a = 1\n    a += 1\n"
            "    b = 1\n    b, z = 1, 2\n"
            "    c = 1\n    for c in x:\n        pass\n"
            "    d = 1\n    [0 for d in x]\n"
            "    e = 1\n    with g() as e:\n        pass\n"
            "    h = 1\n    try:\n        pass\n    except E as h:\n        pass\n"
            "    i = 1\n    import i\n"
            "    j = 1\n    global j\n"
            "    m = 1\n    def m():\n        inner = 1\n"
            "    n = 1\n    class n:\n        pass\n"
            "    o = 1\n    q = lambda o: o\n"
            "    r = 1\n    match x:\n"
            "        case [*r]:\n            pass\n"
            "        case {'k': s, **t}:\n            pass\n"
        )
        for name in ("p", "va", "k", "kw", "a", "b", "z", "c", "d", "e", "h",
                     "i", "j", "m", "n", "o", "r", "s", "t"):
            assert table[name] is None, name
        assert "inner" not in table  # a nested def is another scope
        assert table["q"] is not None  # control: a plain assignment is read

    def test_a_store_into_an_item_or_attribute_rebinds_nothing(self) -> None:
        """``out[-1] = v`` and ``out.x = v`` read ``out``; measured on polars,
        reading them as bindings let ``out_rows.append(row)`` (``out_rows:
        list[Series] = []``) keep a wrong class-hint bind."""
        table = _bindings(
            "def f(v):\n    out = []\n    out[-1] = v\n    out.x = v\n"
            "    out[0] += 1\n    first, *rest = v\n    for out[1] in v:\n        pass\n"
        )
        assert [type(x).__name__ for x in table["out"]] == ["List"]
        assert table["first"] is None and table["rest"] is None


class TestTheFactsFromValues:
    @staticmethod
    def _expr(text: str) -> ast.expr:
        return ast.parse(text, mode="eval").body

    def test_no_values_state_nothing(self) -> None:
        assert _receiver_value_facts([], lambda _n: False) == {}

    def test_a_call_of_a_call_states_nothing(self) -> None:
        assert _receiver_value_facts([self._expr("f()()")], lambda _n: False) == {}

    def test_shadowing_turns_a_builtin_constructor_into_a_producer(self) -> None:
        call = self._expr("dict()")
        assert _receiver_value_facts([call], lambda _n: False) == {
            "receiver_builtin_value": True,
        }
        assert _receiver_value_facts([call], lambda n: n == "dict") == {
            "receiver_produced_by": "dict",
        }
