# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/go.py
"""A Go method on a generic receiver is named after the receiver's type.

``_extract_receiver_type_from_node`` read a receiver's ``type_identifier`` and
a ``pointer_type`` around one, and nothing else, so a receiver written as a
``generic_type`` (``s *Stack[T]``, ``s Stack[T]``, ``(Stack[T])``) gave the
empty string: the method was named ``Push``, its ``qualified_name`` and hashed
name were the package's ``p.Push``, and ``Stack.Push`` and ``Queue.Push`` of
one file tied, their run's occurrence split telling them apart by order only
(WI-ruduh). The receiver is now read through the ``generic_type`` to its base
type, without its type arguments, as a non-generic receiver is read through its
``*``: ``Stack.Push``, ``p.Stack.Push``. The type parameters' names are no part
of the name, so renaming ``T`` moves nothing there.
"""
from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path

from hypergumbo_core.cli import main
from hypergumbo_core.ir import Symbol
from hypergumbo_lang_mainstream.go import analyze_go

_SRC = (
    "package p\n\n"
    "type Stack[T any] struct{ xs []T }\n\n"
    "func (s *Stack[T]) Push(x T) {}\n"
    "func (s Stack[T]) Len() int { return len(s.xs) }\n"
    "func (Stack[T]) Cap() int { return 0 }\n\n"
    "type Pair[K comparable, V any] struct{}\n\n"
    "func (p *Pair[K, V]) Push(x K) {}\n\n"
    "type Queue[T any] struct{}\n\n"
    "func (q *Queue[T]) Push(x T) {}\n\n"
    "type Plain struct{}\n\n"
    "func (p *Plain) Push(x int) {}\n"
)


def _analyze(root: Path, text: str):  # type: ignore[no-untyped-def]
    root.mkdir(parents=True, exist_ok=True)
    (root / "s.go").write_text(text)
    return analyze_go(root)


def _methods(root: Path, text: str) -> dict[str, Symbol]:
    return {s.name: s for s in _analyze(root, text).symbols if s.kind == "method"}


def test_a_generic_receiver_names_its_type(tmp_path: Path) -> None:
    found = _methods(tmp_path / "r", _SRC)
    assert set(found) == {
        "Stack.Push", "Stack.Len", "Stack.Cap", "Pair.Push", "Queue.Push", "Plain.Push",
    }
    assert found["Stack.Push"].qualified_name == "p.Stack.Push"
    assert found["Pair.Push"].qualified_name == "p.Pair.Push"
    # Control: a non-generic receiver is named as before.
    assert found["Plain.Push"].qualified_name == "p.Plain.Push"


def test_two_generic_types_methods_of_one_name_do_not_tie(tmp_path: Path) -> None:
    found = _methods(tmp_path / "r", _SRC)
    stack, queue = found["Stack.Push"], found["Queue.Push"]
    assert stack.signature == queue.signature
    assert stack.stable_id is not None and stack.stable_id != queue.stable_id
    # Deleting Stack.Push moves no id of Queue.Push (no occurrence split).
    without = _methods(tmp_path / "w", _SRC.replace("func (s *Stack[T]) Push(x T) {}\n", ""))
    assert without["Queue.Push"].stable_id == queue.stable_id


def test_a_type_parameter_rename_keeps_the_name(tmp_path: Path) -> None:
    renamed = _methods(tmp_path / "e", _SRC.replace("func (s Stack[T]) Len()", "func (s Stack[E]) Len()"))
    assert "Stack.Len" in renamed
    assert renamed["Stack.Len"].stable_id == _methods(tmp_path / "r", _SRC)["Stack.Len"].stable_id




def test_a_call_on_the_generic_receiver_reaches_its_method(tmp_path: Path) -> None:
    # The receiver ``s`` is typed ``Stack``, so the run binds ``s.Push`` to
    # ``Stack.Push``; read as no type, it stayed unresolved.
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "s.go").write_text(_SRC + "func (s *Stack[T]) Twice(x T) { s.Push(x) }\n")
    out = tmp_path / "map.json"
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        main(["run", str(repo), "--out", str(out), "--no-sketch-fan-out"])
    edges = json.loads(out.read_text())["edges"]
    assert any(
        e["type"] == "calls" and e["src"].endswith(":Stack.Twice:method")
        and e["dst"].endswith(":Stack.Push:method")
        for e in edges
    )
