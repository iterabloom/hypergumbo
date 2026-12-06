# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/csharp.py
"""What the C# analyzer hands the shared pass to type a call's result (ADR-0064 step 1).

The analyzer types a call's result only where it binds the call itself.
Where it does not, the shared pass resolves the producing call and reads the
type its declaration returns. For that:

* every method and local function records ``meta["return_type"]``, the type
  its declaration returns AS WRITTEN (type arguments kept, ``Task<User>`` not
  unwrapped), no key for ``void``.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_core.linkers.inherited_calls import _written_return_type
from hypergumbo_lang_mainstream.csharp import analyze_csharp


def _write(root: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


# ------------------------------------------------------------ return_type

_RETURNS = (
    "using System.Threading.Tasks;\n"
    "using System.Collections.Generic;\n"
    "namespace App {\n"
    "public class Outer { public class Inner {} }\n"
    "public class User {}\n"
    "public class S {\n"
    "    public Task<User> A() => null;\n"
    "    public IEnumerable<T> B<T>() => null;\n"
    "    public User? C() => null;\n"
    "    public int? D() => null;\n"
    "    public Outer.Inner E() => null;\n"
    "    public Dictionary<string,   int> F() => null;\n"
    "    public User[] G() => null;\n"
    "    public (int, string) H() => default;\n"
    "    public void V() {}\n"
    "    public async Task W() {}\n"
    "    public int Run() {\n"
    "        User Local() => null;\n"
    "        void Quiet() {}\n"
    "        return 0;\n"
    "    }\n"
    "}\n"
    "}\n"
)


def _return_types(tmp_path: Path) -> dict[str, object]:
    result = analyze_csharp(_write(tmp_path, {"S.cs": _RETURNS}))
    return {
        s.name: (s.meta or {}).get("return_type", "<none>")
        for s in result.symbols if s.kind in ("method", "function")
    }


def test_a_method_records_its_return_type_as_written(tmp_path: Path) -> None:
    found = _return_types(tmp_path)
    # Reach: every method of the fixture is a symbol.
    assert {"S.A", "S.B", "S.V", "S.W", "S.Run"} <= set(found)
    assert found["S.A"] == "Task<User>"  # not unwrapped
    assert found["S.B"] == "IEnumerable<T>"
    assert found["S.C"] == "User?"
    assert found["S.D"] == "int?"
    assert found["S.E"] == "Outer.Inner"
    assert found["S.F"] == "Dictionary<string, int>"  # one space per run
    assert found["S.G"] == "User[]"
    assert found["S.H"] == "(int, string)"
    assert found["S.Run"] == "int"
    assert found["S.W"] == "Task"


def test_void_records_no_return_type(tmp_path: Path) -> None:
    found = _return_types(tmp_path)
    assert found["S.V"] == "<none>"
    # Control: a method beside it that returns a type records it.
    assert found["S.Run"] == "int"


def test_a_local_function_records_its_return_type(tmp_path: Path) -> None:
    found = _return_types(tmp_path)
    assert found["S.Run.Local"] == "User"
    assert found["S.Run.Quiet"] == "<none>"


def test_the_shared_reader_takes_the_spellings_that_name_one_type() -> None:
    """What the shared pass (``inherited_calls._written_return_type``) makes
    of what this analyzer writes: a type it can look up, or nothing. A
    ``Task<User>`` is a ``Task`` (no unwrap), a ``User?`` a ``User``; an
    array and a tuple name no type whose methods the receiver has."""
    assert _written_return_type("User?") == "User"
    assert _written_return_type("Task<User>") == "Task<User>"
    assert _written_return_type("Outer.Inner") == "Outer.Inner"
    assert _written_return_type("Dictionary<string, int>") == "Dictionary<string, int>"
    assert _written_return_type("User[]") is None
    assert _written_return_type("(int, string)") is None
