# SPDX-License-Identifier: AGPL-3.0-or-later
"""``io.ReadAll`` / ``io.ReadFull`` / ``io.Copy`` cross their READER'S origin (WI-mamar).

These drain an arbitrary ``io.Reader``, so which boundary the bytes cross is
the argument's origin, exactly as for ``bufio.NewReader`` (WI-lipis): a child's
``cmd.StdoutPipe()`` is IPC, an HTTP response body is the network,
``os.Stdin`` is a stream, an ``os.Open`` handle is a file, and a
``strings.NewReader`` crosses nothing. ``go.py`` stamps that origin as
``io_target_kind`` on the drain's own call edge and ``go.yaml``'s dual rows
narrow on it; these tests pin the STAMP. The verdict end to end is pinned in
the core package (``test_go_drain_reader_mints_by_origin.py``).

``io.Copy(dst, src)`` reads ``src``, its SECOND argument, so a file
destination must not decide its kind: the control below is a copy into a file.

A body is read through a selector, ``resp.Body`` / ``r.Body``, which the
identifier hop alone cannot follow. Its owner must be PROVABLY an HTTP message
-- bound to a ``net/http`` client call or declared ``*http.Request`` /
``*http.Response`` -- and an in-repo struct with a ``Body`` field stamps
nothing (control).
"""

from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.go import analyze_go

_PRELUDE = (
    "package main\n\n"
    'import (\n\t"io"\n\t"io/ioutil"\n\t"net/http"\n'
    '\t"os"\n\t"os/exec"\n\t"strings"\n)\n\n'
    "var _ = ioutil.ReadAll\nvar _ = strings.NewReader\nvar _ = exec.Command\n"
    "var _ = http.Get\nvar _ = os.Open\n\n"
)


def _stamps(tmp_path: Path, body: str, module: str, name: str) -> list:
    """``io_target_kind`` on every ``calls`` edge into ``module``'s ``name``.

    An unstamped edge contributes ``None``, so "reached but unstamped" and
    "not reached" are different answers: the list is empty only when the call
    edge itself is missing.
    """
    (tmp_path / "m.go").write_text(_PRELUDE + body, encoding="utf-8")
    result = analyze_go(tmp_path)
    assert not result.skipped
    return [
        (e.meta or {}).get("io_target_kind")
        for e in result.edges
        if e.edge_type == "calls"
        and e.dst.startswith(f"go:{module}:")
        and e.dst.split(":")[-2] == name
    ]


class TestTheReadersOriginDecides:
    def test_a_child_stdout_pipe_is_a_pipe(self, tmp_path) -> None:
        assert _stamps(tmp_path, """
func f() {
\tcmd := exec.Command("cat")
\tout, _ := cmd.StdoutPipe()
\tb, _ := io.ReadAll(out)
\t_ = b
}
""", "io", "ReadAll") == ["pipe"]

    def test_stdin_is_a_stream(self, tmp_path) -> None:
        assert _stamps(tmp_path, """
func f() {
\tb, _ := io.ReadAll(os.Stdin)
\t_ = b
}
""", "io", "ReadAll") == ["std_stream"]

    def test_the_deprecated_ioutil_spelling_is_the_same_call(self, tmp_path) -> None:
        assert _stamps(tmp_path, """
func f() {
\tb, _ := ioutil.ReadAll(os.Stdin)
\t_ = b
}
""", "io/ioutil", "ReadAll") == ["std_stream"]

    def test_a_client_response_body_is_the_network(self, tmp_path) -> None:
        assert _stamps(tmp_path, """
func f(u string) {
\tresp, _ := http.Get(u)
\tb, _ := io.ReadAll(resp.Body)
\t_ = b
}
""", "io", "ReadAll") == ["net_stream"]

    def test_a_typed_client_do_response_body_is_the_network(self, tmp_path) -> None:
        assert _stamps(tmp_path, """
func f(req *http.Request) {
\tclient := &http.Client{}
\tresp, _ := client.Do(req)
\tb, _ := io.ReadAll(resp.Body)
\t_ = b
}
""", "io", "ReadAll") == ["net_stream"]

    def test_the_default_client_response_body_is_the_network(self, tmp_path) -> None:
        assert _stamps(tmp_path, """
func f(req *http.Request) {
\tresp, _ := http.DefaultClient.Do(req)
\tb, _ := io.ReadAll(resp.Body)
\t_ = b
}
""", "io", "ReadAll") == ["net_stream"]

    def test_a_handler_request_body_is_the_network(self, tmp_path) -> None:
        """A server handler's request body: declared ``*http.Request``."""
        assert _stamps(tmp_path, """
func h(w http.ResponseWriter, r *http.Request) {
\tb, _ := io.ReadAll(r.Body)
\t_ = b
}
""", "io", "ReadAll") == ["net_stream"]

    def test_read_full_reads_its_first_argument(self, tmp_path) -> None:
        assert _stamps(tmp_path, """
func f() {
\tcmd := exec.Command("cat")
\tout, _ := cmd.StdoutPipe()
\tbuf := make([]byte, 8)
\tio.ReadFull(out, buf)
}
""", "io", "ReadFull") == ["pipe"]

    def test_copy_reads_its_second_argument(self, tmp_path) -> None:
        """The destination is a FILE; reading argument 0 would say host_path."""
        assert _stamps(tmp_path, """
func f(u string) {
\tresp, _ := http.Get(u)
\tdst, _ := os.Create("/tmp/x")
\tio.Copy(dst, resp.Body)
}
""", "io", "Copy") == ["net_stream"]


class TestControls:
    def test_a_file_is_a_host_path(self, tmp_path) -> None:
        assert _stamps(tmp_path, """
func f(p string) {
\tfh, _ := os.Open(p)
\tb, _ := io.ReadAll(fh)
\t_ = b
}
""", "io", "ReadAll") == ["host_path"]

    def test_an_in_memory_reader_crosses_nothing(self, tmp_path) -> None:
        assert _stamps(tmp_path, """
func f(s string) {
\tb, _ := io.ReadAll(strings.NewReader(s))
\t_ = b
}
""", "io", "ReadAll") == ["in_memory"]

    def test_an_in_repo_struct_body_stamps_nothing(self, tmp_path) -> None:
        """A ``Body`` field on a type that is not ``net/http``'s proves nothing."""
        assert _stamps(tmp_path, """
type msg struct{ Body io.Reader }

func f(m *msg, p string) {
\tb, _ := io.ReadAll(m.Body)
\tc := msg{}
\tc2, _ := io.ReadAll(c.Body)
\tfh, _ := os.Open(p)
\td := struct{ Body io.Reader }{fh}
\td2, _ := io.ReadAll(d.Body)
\t_, _, _ = b, c2, d2
}
""", "io", "ReadAll") == [None, None, None]

    def test_a_body_of_a_non_http_call_stamps_nothing(self, tmp_path) -> None:
        """The owner's binding is a call, but not an HTTP client's."""
        assert _stamps(tmp_path, """
type msg struct{ Body io.Reader }

func load(u string) *msg { return nil }

func f(u string) {
\tresp := load(u)
\tb, _ := io.ReadAll(resp.Body)
\t_ = b
}
""", "io", "ReadAll") == [None]

    def test_a_do_on_an_untyped_receiver_stamps_nothing(self, tmp_path) -> None:
        """``Do`` is a common method name; only an ``http.Client`` proves it."""
        assert _stamps(tmp_path, """
type cl struct{}
type msg struct{ Body io.Reader }

func (cl) Do(u string) *msg { return nil }

func f(c cl, u string) {
\tresp := c.Do(u)
\tb, _ := io.ReadAll(resp.Body)
\t_ = b
}
""", "io", "ReadAll") == [None]

    def test_a_reader_parameter_stamps_nothing(self, tmp_path) -> None:
        """An ``io.Reader`` parameter: its origin is in the caller's scope."""
        assert _stamps(tmp_path, """
func f(r io.Reader) {
\tb, _ := io.ReadAll(r)
\t_ = b
}
""", "io", "ReadAll") == [None]
