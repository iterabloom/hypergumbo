# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Kotlin ``calls`` edge states where its callee's NAME is written.

``meta["callee_token"]`` is ``[line, column]`` of the token that names the
callee: the line 1-indexed, the column 0-indexed in UTF-8 bytes.
``Edge.line`` is where the call EXPRESSION starts, and a call on a receiver
starts where the receiver starts, so in a chain written over several lines
every call has the chain's first line. A semantic backend's index records a
call at its token, so the token is the position two producers' accounts of
one call agree on, and ``line`` stays the position the statement-level passes
join on.

Every token is checked against the source text: the callee's name is written
at that byte position. A callee that writes no name token, and an edge whose
callee the token does not name (``p.inputStream`` calls ``getInputStream``),
carry none.
"""
from pathlib import Path

from hypergumbo_core.ir import Edge

from hypergumbo_lang_mainstream.kotlin import analyze_kotlin


def _calls(tmp_path: Path, source: str) -> list[tuple[str, Edge]]:
    """``(callee's last name segment, edge)`` for every ``calls`` edge of one
    file, by token position; each token names the callee in the source."""
    (tmp_path / "Main.kt").write_text(source, encoding="utf-8")
    result = analyze_kotlin(tmp_path)
    lines = source.encode().split(b"\n")
    calls = []
    for edge in result.edges:
        token = (edge.meta or {}).get("callee_token")
        if edge.edge_type != "calls":
            assert token is None, edge
            continue
        name = edge.dst.split(":")[-2].rpartition(".")[2]
        if token is not None:
            line, column = token
            written = name.encode()
            assert lines[line - 1][column:column + len(written)] == written, edge
        calls.append((name, edge))
    return sorted(calls, key=lambda c: ((c[1].meta or {}).get("callee_token") or [0], c[0]))


def _stated(tmp_path: Path, source: str) -> list[tuple[str, int, list[int] | None]]:
    """``(name, line, callee_token)`` for every ``calls`` edge of one file."""
    return [(name, edge.line, (edge.meta or {}).get("callee_token"))
            for name, edge in _calls(tmp_path, source)]


def test_each_call_of_a_chain_states_its_own_token(tmp_path: Path) -> None:
    """The line stays the chain's first; the token is the name's."""
    assert _stated(tmp_path, """fun run(xs: List<Int>): List<Int> {
    return xs.map { it + 1 }
        .filter { it > 1 }
        .sorted()
}
""") == [("map", 2, [2, 14]), ("filter", 2, [3, 9]), ("sorted", 2, [4, 9])]


def test_a_safe_call(tmp_path: Path) -> None:
    assert _stated(tmp_path, """fun run(a: Conn?) {
    a
        ?.open()
        ?.close()
}
""") == [("open", 2, [3, 10]), ("close", 2, [4, 10])]


def test_a_name_on_the_line_after_its_dot(tmp_path: Path) -> None:
    """The name's token, not the dot; a comment between them moves nothing."""
    assert _stated(tmp_path, """fun run(a: Conn) {
    a. // the connection
        open()
}
""") == [("open", 2, [3, 8])]


def test_the_column_counts_bytes(tmp_path: Path) -> None:
    source = """fun run(a: Conn) {
    a.tag("é😀").send()
}
"""
    assert _stated(tmp_path, source) == [("tag", 2, [2, 6]), ("send", 2, [2, 20])]
    assert source.split("\n")[1].index("send") == 16


def test_a_call_on_one_line_has_its_token_on_that_line(tmp_path: Path) -> None:
    """Arguments on later lines move neither the line nor the token."""
    assert _stated(tmp_path, """fun run(a: Conn) {
    a.send(
        1,
        2,
    )
}
""") == [("send", 2, [2, 6])]


def test_a_trailing_lambda_after_arguments(tmp_path: Path) -> None:
    """One call, one edge, one token: the outer call the lambda hangs on
    writes no name."""
    assert _stated(tmp_path, """fun run(xs: List<Int>) {
    xs
        .fold(0) { a, b -> a + b }
}
""") == [("fold", 2, [3, 9])]


def test_a_bare_call_and_a_construction(tmp_path: Path) -> None:
    """A construction is written, and reported, as a call of the type's name;
    the token of a qualified one is its last name."""
    assert _stated(tmp_path, """class Box(val n: Int)
fun helper(n: Int) = n
fun run() {
    helper(1)
    Box(2)
    Request
        .Builder()
}
""") == [("helper", 4, [4, 4]), ("Box", 5, [5, 4]), ("Builder", 6, [7, 9])]


def test_the_enclosing_types_own_member(tmp_path: Path) -> None:
    """Edges resolved here state it too: on ``this``, and called bare."""
    calls = _calls(tmp_path, """class Svc {
    fun step() {}
    fun run() {
        this
            .step()
        step()
    }
}
""")
    assert [(name, e.line, e.is_resolved, e.meta["callee_token"]) for name, e in calls] == [
        ("step", 4, True, [5, 13]), ("step", 6, True, [6, 8])]


def test_a_stub_keeps_the_facts_it_states(tmp_path: Path) -> None:
    ((_, edge),) = _calls(tmp_path, """fun run(a: Conn) {
    a
        .open()
}
""")
    assert edge.meta["callee_token"] == [3, 9]
    assert (edge.meta["callee_name"], edge.meta["receiver_type_hint"]) == ("open", "Conn")


def test_a_call_on_a_named_owner(tmp_path: Path) -> None:
    """A static call, and one through a package path."""
    assert _stated(tmp_path, """import java.nio.file.Files
fun run(p: java.nio.file.Path) {
    Files
        .readAllBytes(p)
    java.nio.file.Files
        .delete(p)
}
""") == [("readAllBytes", 3, [4, 9]), ("delete", 5, [6, 9])]


def test_a_write_to_the_standard_stream(tmp_path: Path) -> None:
    ((name, edge),) = _calls(tmp_path, """fun run() {
    System.err
        .println("x")
}
""")
    assert (name, edge.line, edge.meta["callee_token"]) == ("println", 2, [3, 9])
    assert edge.meta["io_target_kind"] == "std_stream"


def test_a_getter_read_as_a_property_states_it_when_the_property_names_it(
    tmp_path: Path,
) -> None:
    """``.isDirectory`` writes the method's name; ``.inputStream`` calls
    ``getInputStream``, which is written nowhere."""
    assert _stated(tmp_path, """import java.io.File
fun run(c: String, f: File) {
    Runtime.getRuntime().exec(c).inputStream
    f
        .isDirectory
}
""") == [
        ("getInputStream", 3, None), ("getRuntime", 3, [3, 12]),
        ("exec", 3, [3, 25]), ("isDirectory", 4, [5, 9])]


def test_a_callee_that_writes_no_name_adds_no_token(tmp_path: Path) -> None:
    """``(make())()`` calls what ``make()`` returns: the one edge, and the one
    token, are ``make``'s."""
    assert _stated(tmp_path, """fun run() {
    (make())()
}
""") == [("make", 2, [2, 5])]
