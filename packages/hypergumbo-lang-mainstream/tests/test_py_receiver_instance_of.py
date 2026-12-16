# SPDX-License-Identifier: AGPL-3.0-or-later
"""An untyped receiver an ``isinstance`` test narrowed (WI-sisam).

``lit(value: Any, ..)`` in polars tests ``isinstance(value, datetime)`` and
then calls ``value.replace(tzinfo=..)``; the stub of that call has no
receiver type, and the method-call-recovery linker bound it to
``Series.replace`` because ``lit`` constructs a ``Series``. The code says
what the receiver is, so the stub now carries it:

- ``receiver_instance_of``: the short names of the types the ``isinstance``
  the call sits under tests for (sorted, one entry per type);
- ``receiver_produced_by`` beside it, when the narrowed region rebinds the
  name to the result of one callable (``value = value.astimezone(UTC)``).

A call sits under the test when it is in the body of an ``if`` / ``elif``
whose test is the ``isinstance`` or an ``and`` with it as a conjunct, in the
body of a conditional expression with such a test, or in a later conjunct of
such an ``and``. The name must be the caller's own local and the type
written as a class name. Each test asserts the facts on the stub of the
call it is about, with a control beside it.
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.py import analyze_python

_FACTS = ("receiver_instance_of", "receiver_produced_by", "receiver_builtin_value")


def _facts(tmp_path: Path, source: str, method: str) -> dict:
    """The receiver facts on the one stub of ``.<method>()``."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "app.py").write_text(source)
    stubs = [
        e for e in analyze_python(tmp_path).edges
        if e.dst.endswith(f":{method}:unresolved")
    ]
    assert len(stubs) == 1, [e.dst for e in stubs]  # reach: the call has its stub
    meta = stubs[0].meta or {}
    return {k: meta[k] for k in _FACTS if k in meta}


class TestTheTypeTestTheCallSitsUnder:
    def test_an_if_body_narrows_a_parameter(self, tmp_path: Path) -> None:
        src = (
            "from datetime import datetime\n\n"
            "def lit(value):\n"
            "    if isinstance(value, datetime):\n"
            "        return value.replace(tzinfo=None)\n"
        )
        assert _facts(tmp_path, src, "replace") == {
            "receiver_instance_of": ["datetime"],
        }

    def test_a_qualified_type_is_named_by_its_short_name(self, tmp_path: Path) -> None:
        src = (
            "import numpy as np\n\n"
            "def lit(value):\n"
            "    if isinstance(value, np.generic):\n"
            "        return value.item()\n"
        )
        assert _facts(tmp_path, src, "item") == {"receiver_instance_of": ["generic"]}

    def test_a_tuple_of_types_names_each(self, tmp_path: Path) -> None:
        src = (
            "from datetime import date, datetime\n\n"
            "def f(v):\n"
            "    if isinstance(v, (datetime, date, datetime)):\n"
            "        return v.isoformat()\n"
        )
        assert _facts(tmp_path, src, "isoformat") == {
            "receiver_instance_of": ["date", "datetime"],
        }

    def test_a_conjunct_of_the_test_narrows_the_body(self, tmp_path: Path) -> None:
        """The polars ``lit.py`` shape: ``_check_for_numpy(value) and
        isinstance(value, np.generic)``."""
        src = (
            "import numpy as np\n\n"
            "def lit(value, check):\n"
            "    if check(value) and isinstance(value, np.generic):\n"
            "        item = value.item()\n"
            "        return item\n"
        )
        assert _facts(tmp_path, src, "item") == {"receiver_instance_of": ["generic"]}

    def test_a_class_the_module_defines_or_the_function_imports(
        self, tmp_path: Path,
    ) -> None:
        src = (
            "class Alpha:\n    pass\n\n"
            "def f(v):\n"
            "    from zoneinfo import ZoneInfo\n"
            "    if isinstance(v, (Alpha, ZoneInfo)):\n        return v.size()\n"
        )
        assert _facts(tmp_path, src, "size") == {
            "receiver_instance_of": ["Alpha", "ZoneInfo"],
        }

    def test_an_elif_narrows_its_own_body(self, tmp_path: Path) -> None:
        src = (
            "from kinds import Alpha, Beta\n\n"
            "def f(v):\n"
            "    if isinstance(v, Alpha):\n        return 1\n"
            "    elif isinstance(v, Beta):\n        return v.size()\n"
        )
        assert _facts(tmp_path, src, "size") == {"receiver_instance_of": ["Beta"]}

    def test_a_later_conjunct_is_narrowed(self, tmp_path: Path) -> None:
        src = "from kinds import Alpha\n\ndef f(v):\n    return isinstance(v, Alpha) and v.ok()\n"
        assert _facts(tmp_path, src, "ok") == {"receiver_instance_of": ["Alpha"]}

    def test_a_conditional_expression_narrows_its_body(self, tmp_path: Path) -> None:
        src = "from kinds import Alpha\n\ndef f(v):\n    return v.size() if isinstance(v, Alpha) else 0\n"
        assert _facts(tmp_path, src, "size") == {"receiver_instance_of": ["Alpha"]}

    def test_the_inner_of_two_tests_is_stated(self, tmp_path: Path) -> None:
        src = (
            "from kinds import Alpha, Beta\n\n"
            "def f(v):\n"
            "    if isinstance(v, Alpha):\n"
            "        if isinstance(v, Beta):\n            return v.size()\n"
        )
        assert _facts(tmp_path, src, "size") == {"receiver_instance_of": ["Beta"]}


class TestWhatTheTypeTestDoesNotReach:
    def test_the_else_branch_is_not_narrowed(self, tmp_path: Path) -> None:
        src = (
            "from kinds import Alpha\n\ndef f(v):\n"
            "    if isinstance(v, Alpha):\n        return 1\n"
            "    else:\n        return v.size()\n"
        )
        assert _facts(tmp_path, src, "size") == {}

    def test_code_after_the_if_is_not_narrowed(self, tmp_path: Path) -> None:
        src = (
            "from kinds import Alpha\n\ndef f(v):\n"
            "    if isinstance(v, Alpha):\n        pass\n"
            "    return v.size()\n"
        )
        assert _facts(tmp_path, src, "size") == {}

    def test_an_or_is_not_a_narrowing(self, tmp_path: Path) -> None:
        src = (
            "from kinds import Alpha\n\ndef f(v, c):\n"
            "    if c or isinstance(v, Alpha):\n        return v.size()\n"
        )
        assert _facts(tmp_path, src, "size") == {}

    def test_a_test_of_another_name_does_not_narrow(self, tmp_path: Path) -> None:
        src = (
            "from kinds import Alpha\n\ndef f(v, w):\n"
            "    if isinstance(w, Alpha):\n        return v.size()\n"
        )
        assert _facts(tmp_path, src, "size") == {}

    def test_a_type_that_is_not_a_class_name_states_nothing(
        self, tmp_path: Path,
    ) -> None:
        """A computed type, a name written in capitals (a constant by
        convention, often a tuple of types), a variable the function or
        module assigns, a parameter: none is known to name one class."""
        for test in (
            "isinstance(v, type(w))",
            "isinstance(v, NUMERIC_TYPES)",
            "isinstance(v, lib.NUMERIC)",
            "isinstance(v, kinds)",
            "isinstance(v, KINDS)",
            "isinstance(v, (Alpha, kinds))",
            "isinstance(v)",
            "isinstance(v, Alpha, Beta)",
            "isinstance(v, Alpha, key=1)",
            "isinstance(v.x, Alpha)",
            "isinstance(v, cls)",
        ):
            src = (
                "import lib\nfrom kinds import Alpha, Beta\n\nKINDS = (int, str)\n\n"
                "def f(v, w, cls):\n"
                "    kinds = (Alpha, Beta)\n"
                f"    if {test}:\n        return v.size()\n"
            )
            assert _facts(tmp_path / str(abs(hash(test))), src, "size") == {}, test

    def test_a_module_level_call_is_not_narrowed(self, tmp_path: Path) -> None:
        src = "import lib\n\nif isinstance(lib.v, int):\n    pass\nX = lib.v\nif isinstance(X, dict):\n    X.size()\n"
        assert "receiver_instance_of" not in _facts(tmp_path, src, "size")

    def test_a_global_or_nonlocal_name_is_not_narrowed(self, tmp_path: Path) -> None:
        """Another function can rebind it while the body runs."""
        src = (
            "G = None\n\n"
            "from kinds import Alpha\n\n"
            "def f():\n    global G\n"
            "    if isinstance(G, Alpha):\n        return G.size()\n"
        )
        assert _facts(tmp_path, src, "size") == {}
        src = (
            "from kinds import Alpha\n\ndef f(v, make):\n"
            "    def reset():\n        nonlocal v\n        v = make()\n"
            "    if isinstance(v, Alpha):\n        reset()\n        return v.size()\n"
        )
        assert _facts(tmp_path / "nl", src, "size") == {}

    def test_a_closure_variable_is_not_narrowed(self, tmp_path: Path) -> None:
        src = (
            "from kinds import Alpha\n\ndef outer(v):\n"
            "    def inner():\n"
            "        if isinstance(v, Alpha):\n            return v.size()\n"
            "    return inner\n"
        )
        assert _facts(tmp_path, src, "size") == {}

    def test_a_lambda_in_the_body_is_not_narrowed(self, tmp_path: Path) -> None:
        """The lambda runs later, when the name may hold something else."""
        src = (
            "from kinds import Alpha\n\ndef f(v):\n"
            "    if isinstance(v, Alpha):\n        return lambda: v.size()\n"
        )
        assert _facts(tmp_path, src, "size") == {}

    def test_a_rebound_isinstance_is_not_the_builtin(self, tmp_path: Path) -> None:
        src = (
            "from checks import isinstance\n\n"
            "from kinds import Alpha\n\ndef f(v):\n"
            "    if isinstance(v, Alpha):\n        return v.size()\n"
        )
        assert _facts(tmp_path, src, "size") == {}

    def test_a_typed_receiver_keeps_its_type(self, tmp_path: Path) -> None:
        """Control: an annotated parameter is typed, and that type is the
        fact the stub carries."""
        src = (
            "class Box:\n    pass\n\n"
            "from kinds import Alpha\n\ndef f(v: Box):\n"
            "    if isinstance(v, Alpha):\n        return v.size()\n"
        )
        assert _facts(tmp_path, src, "size") == {}


class TestARebindingInsideTheNarrowedBody:
    def test_a_call_result_rebinding_names_its_producer_too(
        self, tmp_path: Path,
    ) -> None:
        """The polars ``lit.py`` datetime branch: ``value = value.astimezone(UTC)``
        on one path before ``value.replace(tzinfo=UTC)``."""
        src = (
            "from datetime import datetime\n\n"
            "def lit(value, c, utc):\n"
            "    if isinstance(value, datetime):\n"
            "        if c:\n            value = value.astimezone(utc)\n"
            "        return value.replace(tzinfo=utc)\n"
        )
        assert _facts(tmp_path, src, "replace") == {
            "receiver_instance_of": ["datetime"],
            "receiver_produced_by": "astimezone",
        }

    def test_a_builtin_rebinding_adds_nothing(self, tmp_path: Path) -> None:
        src = (
            "from kinds import Alpha\n\ndef f(v, c):\n"
            "    if isinstance(v, Alpha):\n"
            "        if c:\n            v = []\n"
            "        return v.size()\n"
        )
        assert _facts(tmp_path, src, "size") == {"receiver_instance_of": ["Alpha"]}

    def test_a_rebinding_in_the_test_counts(self, tmp_path: Path) -> None:
        src = (
            "from kinds import Alpha\n\ndef f(v, make):\n"
            "    if isinstance(v, Alpha) and (v := make()):\n        return v.size()\n"
        )
        assert _facts(tmp_path, src, "size") == {
            "receiver_instance_of": ["Alpha"], "receiver_produced_by": "make",
        }

    def test_a_rebinding_of_unknown_shape_states_nothing(
        self, tmp_path: Path,
    ) -> None:
        for rebind in ("v = v._s", "for v in w:\n                pass", "v += 1"):
            src = (
                "from kinds import Alpha\n\ndef f(v, w, c):\n"
                "    if isinstance(v, Alpha):\n"
                f"        if c:\n            {rebind}\n"
                "        return v.size()\n"
            )
            assert _facts(tmp_path / str(abs(hash(rebind))), src, "size") == {}, rebind
