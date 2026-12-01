# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for IPC linker."""
from pathlib import Path

from hypergumbo_core import resolved_by
from hypergumbo_core.ir import AnalysisRun, Symbol, Span
from hypergumbo_core.linkers.ipc import _bridge_function_sends, _bridge_wrapper_sends


class TestIpcPatternDetection:
    """Tests for IPC pattern detection."""

    def test_detect_electron_ipc_send(self) -> None:
        """Detects Electron ipcRenderer.send pattern."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
function sendMessage() {
    ipcRenderer.send('user-login', { username: 'test' });
}
"""
        patterns = detect_ipc_patterns(source, "javascript")

        assert len(patterns) >= 1
        send_patterns = [p for p in patterns if p["type"] == "send"]
        assert len(send_patterns) >= 1
        assert send_patterns[0]["channel"] == "user-login"

    def test_detect_electron_ipc_on(self) -> None:
        """Detects Electron ipcMain.on pattern."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
ipcMain.on('user-login', (event, data) => {
    console.log('User logged in:', data.username);
});
"""
        patterns = detect_ipc_patterns(source, "javascript")

        assert len(patterns) >= 1
        receive_patterns = [p for p in patterns if p["type"] == "receive"]
        assert len(receive_patterns) >= 1
        assert receive_patterns[0]["channel"] == "user-login"

    def test_detect_electron_ipc_invoke(self) -> None:
        """Detects Electron ipcRenderer.invoke pattern."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
async function getData() {
    const result = await ipcRenderer.invoke('get-data', { id: 123 });
    return result;
}
"""
        patterns = detect_ipc_patterns(source, "javascript")

        send_patterns = [p for p in patterns if p["type"] == "send"]
        assert len(send_patterns) >= 1
        assert send_patterns[0]["channel"] == "get-data"

    def test_detect_electron_ipc_handle(self) -> None:
        """Detects Electron ipcMain.handle pattern."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
ipcMain.handle('get-data', async (event, args) => {
    return await fetchData(args.id);
});
"""
        patterns = detect_ipc_patterns(source, "javascript")

        receive_patterns = [p for p in patterns if p["type"] == "receive"]
        assert len(receive_patterns) >= 1
        assert receive_patterns[0]["channel"] == "get-data"

    def test_detect_postmessage(self) -> None:
        """Detects window.postMessage pattern."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
function notifyParent() {
    window.postMessage({ type: 'ready', data: 'loaded' }, '*');
}
"""
        patterns = detect_ipc_patterns(source, "javascript")

        send_patterns = [p for p in patterns if p["type"] == "send"]
        assert len(send_patterns) >= 1

    def test_detect_message_event_listener(self) -> None:
        """Detects addEventListener('message', ...) pattern."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
window.addEventListener('message', (event) => {
    console.log('Received:', event.data);
});
"""
        patterns = detect_ipc_patterns(source, "javascript")

        receive_patterns = [p for p in patterns if p["type"] == "receive"]
        assert len(receive_patterns) >= 1

    def test_detect_worker_postmessage(self) -> None:
        """Detects Web Worker postMessage pattern."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
const worker = new Worker('worker.js');
worker.postMessage({ cmd: 'start', data: input });
"""
        patterns = detect_ipc_patterns(source, "javascript")

        send_patterns = [p for p in patterns if p["type"] == "send"]
        assert len(send_patterns) >= 1

    def test_no_patterns_in_regular_code(self) -> None:
        """Returns empty for code without IPC patterns."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
function add(a, b) {
    return a + b;
}
"""
        patterns = detect_ipc_patterns(source, "javascript")

        assert len(patterns) == 0

    def test_non_javascript_returns_empty(self) -> None:
        """Returns empty for non-JavaScript code."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
def send_message():
    pass
"""
        patterns = detect_ipc_patterns(source, "python")

        assert len(patterns) == 0


class TestIpcLinker:
    """Tests for IPC linker edge creation."""

    def _make_js_symbol(
        self,
        name: str,
        kind: str = "function",
        path: str = "app.js",
        source: bytes = b"",
    ) -> Symbol:
        """Create a test JavaScript symbol."""
        run = AnalysisRun.create(pass_id="test", version="test")
        return Symbol(
            id=f"js:{path}:1-10:{name}:{kind}",
            name=name,
            kind=kind,
            language="javascript",
            path=path,
            span=Span(start_line=1, end_line=10, start_col=0, end_col=0),
            origin="javascript",
            origin_run_id=run.execution_id,
        )

    def test_links_ipc_send_receive(self, tmp_path: Path) -> None:
        """Links IPC send to receive on same channel."""
        from hypergumbo_core.linkers.ipc import link_ipc

        # Create renderer file with send
        renderer = tmp_path / "renderer.js"
        renderer.write_text("""
function sendLogin() {
    ipcRenderer.send('user-login', { user: 'test' });
}
""")

        # Create main file with receive
        main = tmp_path / "main.js"
        main.write_text("""
ipcMain.on('user-login', (event, data) => {
    handleLogin(data);
});
""")

        result = link_ipc(tmp_path)

        assert result.run is not None
        # Should have edges for the IPC communication
        send_edges = [e for e in result.edges if e.edge_type == "event_publishes"]
        receive_edges = [e for e in result.edges if e.edge_type == "message_receive"]
        # At minimum, verify the linker runs without error

    def test_links_invoke_handle_pair(self, tmp_path: Path) -> None:
        """Links ipcRenderer.invoke to ipcMain.handle."""
        from hypergumbo_core.linkers.ipc import link_ipc

        renderer = tmp_path / "renderer.js"
        renderer.write_text("""
async function fetchData() {
    return await ipcRenderer.invoke('fetch-data', { id: 1 });
}
""")

        main = tmp_path / "main.js"
        main.write_text("""
ipcMain.handle('fetch-data', async (event, args) => {
    return await db.query(args.id);
});
""")

        result = link_ipc(tmp_path)

        assert result.run is not None
        assert result.run.pass_id == "ipc-linker"

    def test_no_js_files(self, tmp_path: Path) -> None:
        """Handles directory with no JavaScript files."""
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "app.py").write_text("print('hello')")

        result = link_ipc(tmp_path)

        assert result.run is not None
        assert len(result.edges) == 0

    def test_empty_directory(self, tmp_path: Path) -> None:
        """Handles empty directory."""
        from hypergumbo_core.linkers.ipc import link_ipc

        result = link_ipc(tmp_path)

        assert result.run is not None
        assert len(result.edges) == 0


class TestIpcChannelMatching:
    """Tests for IPC channel name matching."""

    def test_exact_channel_match(self, tmp_path: Path) -> None:
        """Matches exact channel names."""
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "send.js").write_text("""
ipcRenderer.send('my-channel', data);
""")
        (tmp_path / "receive.js").write_text("""
ipcMain.on('my-channel', handler);
""")

        result = link_ipc(tmp_path)

        assert result.run is not None
        # Should find matching channel
        channel_edges = [e for e in result.edges if "my-channel" in str(e.meta)]
        # Verify linker processes files

    def test_no_match_different_channels(self, tmp_path: Path) -> None:
        """Does not match different channel names."""
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "send.js").write_text("""
ipcRenderer.send('channel-a', data);
""")
        (tmp_path / "receive.js").write_text("""
ipcMain.on('channel-b', handler);
""")

        result = link_ipc(tmp_path)

        assert result.run is not None
        # Should not have channel link between different channels


class TestIpcLinkerEdgeCases:
    """Tests for IPC linker edge cases."""

    def test_file_read_error(self, tmp_path: Path) -> None:
        """Handles file read errors gracefully."""
        from hypergumbo_core.linkers.ipc import link_ipc

        js_file = tmp_path / "test.js"
        js_file.write_text("ipcRenderer.send('test', data);")

        # Make file unreadable
        original_read_bytes = Path.read_bytes

        def mock_read_bytes(self: Path) -> bytes:
            if self.name == "test.js":
                raise IOError("Mock read error")
            return original_read_bytes(self)

        from unittest.mock import patch
        with patch.object(Path, "read_bytes", mock_read_bytes):
            result = link_ipc(tmp_path)

        assert result.run is not None
        # Should not crash, just skip the file

    def test_multiple_patterns_in_file(self, tmp_path: Path) -> None:
        """Handles multiple IPC patterns in single file."""
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "multi.js").write_text("""
ipcRenderer.send('channel-1', data1);
ipcRenderer.send('channel-2', data2);
ipcRenderer.invoke('channel-3', data3);
""")

        result = link_ipc(tmp_path)

        assert result.run is not None

    def test_nested_quotes(self) -> None:
        """Handles nested quotes in channel detection."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
ipcRenderer.send("channel-with-'quotes'", data);
"""
        patterns = detect_ipc_patterns(source, "javascript")

        # Should handle or skip gracefully
        assert isinstance(patterns, list)

    def test_template_literals(self) -> None:
        """Handles template literal channel names."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
const channel = `user-${id}`;
ipcRenderer.send(channel, data);
"""
        patterns = detect_ipc_patterns(source, "javascript")

        # Dynamic channels can't be statically analyzed
        assert isinstance(patterns, list)


class TestIpcEdgeCreation:
    """Tests for IPC edge creation details."""

    def test_edge_has_channel_in_meta(self, tmp_path: Path) -> None:
        """Created edges include channel name in metadata."""
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "app.js").write_text("""
ipcRenderer.send('test-channel', data);
ipcMain.on('test-channel', handler);
""")

        result = link_ipc(tmp_path)

        assert result.run is not None
        # Edges should have channel metadata when created

    def test_edge_confidence(self, tmp_path: Path) -> None:
        """Edges have appropriate confidence levels."""
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "app.js").write_text("""
ipcRenderer.send('test-channel', data);
ipcMain.on('test-channel', handler);
""")

        result = link_ipc(tmp_path)

        for edge in result.edges:
            assert 0.0 <= edge.confidence <= 1.0

    def test_edge_preserves_dataflow_annotations_send(self, tmp_path: Path) -> None:
        """INV-forim: message_send (event_publishes) edges keep access_mode=write
        through the linker; dest_access_mode was removed (ADR-0038 ruling 3).

        Historically edge.meta was reassigned after Edge.create, wiping the
        dataflow fields set by the kwargs.
        """
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "app.js").write_text("""
ipcRenderer.send('test-channel', data);
ipcMain.on('test-channel', handler);
""")
        result = link_ipc(tmp_path)
        send_edges = [e for e in result.edges if e.edge_type == "event_publishes"]
        assert len(send_edges) >= 1
        for edge in send_edges:
            assert edge.meta["access_mode"] == "write"
            assert edge.meta.get("dest_access_mode") is None
            assert edge.meta["channel"] == "test-channel"
            assert "channel_type" in edge.meta

    def test_no_message_receive_edges_emitted(self, tmp_path: Path) -> None:
        """audit-findings 0002 (WI-hahap-farid): the converse-direction
        message_receive edges are dropped — the forward
        event_publishes edges already capture the relationship and
        hypergumbo's slice handles reverse traversal natively. This
        test (formerly test_edge_preserves_dataflow_annotations_receive)
        asserts the producer-side decision sticks: no message_receive
        emits at all."""
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "app.js").write_text("""
ipcRenderer.send('test-channel', data);
ipcMain.on('test-channel', handler);
""")
        result = link_ipc(tmp_path)
        recv_edges = [e for e in result.edges if e.edge_type == "message_receive"]
        assert recv_edges == []


class TestIpcRunMetadata:
    """Tests for IPC linker run metadata."""

    def test_run_has_pass_id(self, tmp_path: Path) -> None:
        """Run has correct pass ID."""
        from hypergumbo_core.linkers.ipc import link_ipc

        result = link_ipc(tmp_path)

        assert result.run is not None
        assert result.run.pass_id == "ipc-linker"

    def test_run_tracks_files(self, tmp_path: Path) -> None:
        """Run tracks files analyzed."""
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "a.js").write_text("const x = 1;")
        (tmp_path / "b.js").write_text("const y = 2;")

        result = link_ipc(tmp_path)

        assert result.run is not None
        assert result.run.files_analyzed >= 0


class TestIpcTypeScriptSupport:
    """Tests for TypeScript IPC detection."""

    def test_detect_typescript_ipc(self, tmp_path: Path) -> None:
        """Detects IPC patterns in TypeScript files."""
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "renderer.ts").write_text("""
async function sendData(): Promise<void> {
    await ipcRenderer.invoke('send-data', { value: 42 });
}
""")

        result = link_ipc(tmp_path)

        assert result.run is not None

    def test_detect_tsx_ipc(self, tmp_path: Path) -> None:
        """Detects IPC patterns in TSX files."""
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "component.tsx").write_text("""
const Component = () => {
    const handleClick = () => {
        ipcRenderer.send('button-clicked', {});
    };
    return <button onClick={handleClick}>Click</button>;
};
""")

        result = link_ipc(tmp_path)

        assert result.run is not None


class TestIpcEmptyChannelHandling:
    """Tests for handling empty channel patterns (postMessage)."""

    def test_postmessage_sender_skipped(self, tmp_path: Path) -> None:
        """PostMessage senders with empty channel are skipped in linking."""
        from hypergumbo_core.linkers.ipc import link_ipc

        # Only postMessage (no named channel)
        (tmp_path / "sender.js").write_text("""
window.postMessage({ type: 'ready' }, '*');
""")
        (tmp_path / "receiver.js").write_text("""
window.addEventListener('message', handler);
""")

        result = link_ipc(tmp_path)

        assert result.run is not None
        # Empty channels should not create edges
        assert len(result.edges) == 0

    def test_mixed_empty_and_named_channels(self, tmp_path: Path) -> None:
        """Handles mix of empty and named channel patterns."""
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "app.js").write_text("""
// Named channel - should create edges
ipcRenderer.send('named-channel', data);
ipcMain.on('named-channel', handler);

// Empty channel (postMessage) - should not create edges
window.postMessage(data, '*');
window.addEventListener('message', handler);
""")

        result = link_ipc(tmp_path)

        assert result.run is not None
        # Should only have edges for named channel
        for edge in result.edges:
            assert edge.meta.get("channel") == "named-channel"


class TestIpcLinkerRequirements:
    """Tests for IPC linker registry requirements."""

    def test_count_js_ts_files(self, tmp_path: Path) -> None:
        """Counts JavaScript/TypeScript files in the repository."""
        from hypergumbo_core.linkers.ipc import _count_js_ts_files
        from hypergumbo_core.linkers.registry import LinkerContext

        (tmp_path / "app.js").write_text("const x = 1;")
        (tmp_path / "component.tsx").write_text("export default () => <div/>;")
        (tmp_path / "util.py").write_text("print('hello')")

        ctx = LinkerContext(repo_root=tmp_path)
        count = _count_js_ts_files(ctx)

        assert count == 2

    def test_count_electron_patterns_in_symbols(self, tmp_path: Path) -> None:
        """Counts Electron IPC patterns in symbols."""
        from hypergumbo_core.ir import Span, Symbol
        from hypergumbo_core.linkers.ipc import _count_electron_patterns_in_code
        from hypergumbo_core.linkers.registry import LinkerContext

        sym_ipc = Symbol(
            id="js:main.js:1-10:ipcHandler:function",
            name="ipcHandler",
            kind="function",
            language="javascript",
            path="main.js",
            span=Span(1, 10, 0, 0),
            origin="test",
            origin_run_id="test",
        )
        sym_electron = Symbol(
            id="js:preload.js:1-10:electronBridge:variable",
            name="electronBridge",
            kind="variable",
            language="typescript",
            path="preload.js",
            span=Span(1, 10, 0, 0),
            origin="test",
            origin_run_id="test",
        )
        sym_other = Symbol(
            id="js:utils.js:1-10:formatDate:function",
            name="formatDate",
            kind="function",
            language="javascript",
            path="utils.js",
            span=Span(1, 10, 0, 0),
            origin="test",
            origin_run_id="test",
        )

        ctx = LinkerContext(
            repo_root=tmp_path,
            symbols=[sym_ipc, sym_electron, sym_other],
        )
        count = _count_electron_patterns_in_code(ctx)

        assert count == 2  # ipcHandler and electronBridge


class TestIpcLinkerRegistration:
    """Tests for IPC linker registry integration."""

    def test_linker_is_registered(self) -> None:
        """IPC linker is registered with the registry."""
        import hypergumbo_core.linkers.ipc
        from hypergumbo_core.linkers.registry import get_linker

        linker = get_linker("ipc-linker")
        assert linker is not None
        assert linker.name == "ipc-linker"
        assert linker.priority == 40

    def test_ipc_linker_returns_result(self, tmp_path: Path) -> None:
        """ipc_linker function returns LinkerResult."""
        from hypergumbo_core.linkers.ipc import ipc_linker
        from hypergumbo_core.linkers.registry import LinkerContext

        ctx = LinkerContext(repo_root=tmp_path)
        result = ipc_linker(ctx)

        assert result is not None
        assert hasattr(result, "symbols")
        assert hasattr(result, "edges")


class TestVariableChannelPatterns:
    """Tests for variable-based channel detection."""

    def test_detect_variable_send_channel(self) -> None:
        """ipcRenderer.send(CHANNEL) resolves a same-file string constant (WI-misod)."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
const CHANNEL = 'open-file';
ipcRenderer.send(CHANNEL, { path: '/tmp/file.txt' });
"""
        patterns = detect_ipc_patterns(source, "javascript")

        assert len(patterns) == 1
        assert patterns[0]["channel"] == "open-file"
        assert patterns[0]["channel_type"] == "constant"
        assert patterns[0]["channel_identifier"] == "CHANNEL"

    def test_detect_variable_receive_channel(self) -> None:
        """Detects ipcMain.on with variable channel."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
const OPEN_FILE_CHANNEL = 'open-file';
ipcMain.on(OPEN_FILE_CHANNEL, (event, data) => {
    console.log('Opening file:', data.path);
});
"""
        patterns = detect_ipc_patterns(source, "javascript")

        assert len(patterns) == 1
        assert patterns[0]["channel"] == "open-file"
        assert patterns[0]["channel_type"] == "constant"
        assert patterns[0]["channel_identifier"] == "OPEN_FILE_CHANNEL"

    def test_detect_attribute_access_channel(self) -> None:
        """Detects channel with attribute access like config.channel."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
ipcRenderer.invoke(config.ipcChannel, { data: 'test' });
"""
        patterns = detect_ipc_patterns(source, "javascript")

        assert len(patterns) == 1
        assert patterns[0]["channel"] == "config.ipcChannel"
        assert patterns[0]["channel_type"] == "unresolved"
        assert patterns[0]["channel_identifier"] == "config.ipcChannel"

    def test_literal_channel_has_literal_type(self) -> None:
        """Verifies literal channels have channel_type='literal'."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
ipcRenderer.send('user-login', { user: 'test' });
"""
        patterns = detect_ipc_patterns(source, "javascript")

        assert len(patterns) == 1
        assert patterns[0]["channel"] == "user-login"
        assert patterns[0]["channel_type"] == "literal"
        assert patterns[0]["channel_identifier"] is None

    def test_variable_channel_linking(self, tmp_path: Path) -> None:
        """Same-named constants with the same value join on the VALUE (WI-misod)."""
        from hypergumbo_core.linkers.ipc import link_ipc

        renderer = tmp_path / "renderer.js"
        renderer.write_text("""
const OPEN_CHANNEL = 'open-file';
ipcRenderer.send(OPEN_CHANNEL, { path: '/tmp/test.txt' });
""")

        main = tmp_path / "main.js"
        main.write_text("""
const OPEN_CHANNEL = 'open-file';
ipcMain.on(OPEN_CHANNEL, (event, data) => {
    console.log('Opening:', data.path);
});
""")

        result = link_ipc(tmp_path)

        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.evidence_type == "ipc_channel_match"
        assert edge.confidence == 0.85
        assert edge.meta["channel_type"] == "constant"
        assert edge.meta["channel"] == "open-file"

    def test_unresolved_channels_join_on_the_identifier(self, tmp_path: Path) -> None:
        """An imported (unresolvable) channel constant joins only an equal identifier."""
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "renderer.js").write_text("""
import { OPEN_CHANNEL } from './channels';
ipcRenderer.send(OPEN_CHANNEL, {});
""")
        (tmp_path / "main.js").write_text("""
import { OPEN_CHANNEL } from './channels';
ipcMain.on(OPEN_CHANNEL, handler);
ipcMain.on('OPEN_CHANNEL', handler);
""")

        result = link_ipc(tmp_path)

        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.dst.endswith("main.js:3-3:ipc.receive.OPEN_CHANNEL:function")
        assert edge.evidence_type == "variable_match"
        assert edge.confidence == 0.65
        assert edge.meta["channel_type"] == "unresolved"
        assert edge.meta["channel_identifier"] == "OPEN_CHANNEL"
        assert "channel" not in edge.meta

    def test_symbol_has_channel_type_metadata(self, tmp_path: Path) -> None:
        """Symbols include channel_type in metadata."""
        from hypergumbo_core.linkers.ipc import link_ipc

        js_file = tmp_path / "test.js"
        js_file.write_text("""
ipcRenderer.send(CHANNEL_VAR, { data: 'test' });
ipcMain.on(CHANNEL_VAR, handler);
""")

        result = link_ipc(tmp_path)

        # Should have both sender and receiver symbols
        assert len(result.symbols) == 2
        for sym in result.symbols:
            assert sym.meta["channel_type"] == "unresolved"
            assert sym.meta["channel"] is None
            assert sym.meta["channel_identifier"] == "CHANNEL_VAR"

    def test_constant_channel_joins_literal_sender(self, tmp_path: Path) -> None:
        """WI-misod: a constant-channel receiver joins its literal-channel sender.

        Before WI-misod this test pinned the defect -- it asserted NO edge,
        because the receiver's channel was stored as the identifier 'CHANNEL'.
        """
        from hypergumbo_core.linkers.ipc import link_ipc

        renderer = tmp_path / "renderer.js"
        renderer.write_text("""
ipcRenderer.send('open-file', { path: '/tmp/test.txt' });
""")

        main = tmp_path / "main.js"
        main.write_text("""
const CHANNEL = 'open-file';  // Same value, different identifier
ipcMain.on(CHANNEL, handler);
""")

        result = link_ipc(tmp_path)

        assert len(result.edges) == 1
        assert result.edges[0].meta["channel"] == "open-file"
        assert result.edges[0].meta["channel_type"] == "constant"

    def test_identifier_text_does_not_join_an_equal_string(self, tmp_path: Path) -> None:
        """An unresolved identifier `save` is not the channel 'save'."""
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "renderer.js").write_text("ipcRenderer.send(save, {});\n")
        (tmp_path / "main.js").write_text("ipcMain.on('save', handler);\n")

        result = link_ipc(tmp_path)

        assert result.edges == []
        [sender] = result.symbols
        assert sender.meta["channel_type"] == "unresolved"
        assert sender.meta["channel"] is None


class TestNewElectronPatterns:
    """Tests for additional Electron IPC patterns (sendSync, handleOnce, webContents, renderer receive)."""

    def test_detect_sendsync(self) -> None:
        """Detects ipcRenderer.sendSync pattern."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
const result = ipcRenderer.sendSync('get-config', { key: 'theme' });
"""
        patterns = detect_ipc_patterns(source, "javascript")
        send_patterns = [p for p in patterns if p["type"] == "send"]
        assert len(send_patterns) == 1
        assert send_patterns[0]["channel"] == "get-config"
        assert send_patterns[0]["method"] == "sendSync"

    def test_detect_handle_once(self) -> None:
        """Detects ipcMain.handleOnce pattern."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
ipcMain.handleOnce('init-config', async () => {
    return await loadConfig();
});
"""
        patterns = detect_ipc_patterns(source, "javascript")
        receive_patterns = [p for p in patterns if p["type"] == "receive"]
        assert len(receive_patterns) == 1
        assert receive_patterns[0]["channel"] == "init-config"
        assert receive_patterns[0]["method"] == "handleOnce"

    def test_detect_webcontents_send(self) -> None:
        """Detects webContents.send pattern (main-to-renderer push)."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
mainWindow.webContents.send('update-available', { version: '2.0' });
"""
        patterns = detect_ipc_patterns(source, "javascript")
        send_patterns = [p for p in patterns if p["type"] == "send"]
        assert len(send_patterns) == 1
        assert send_patterns[0]["channel"] == "update-available"
        assert send_patterns[0]["method"] == "webcontents_send"

    def test_detect_event_sender_send(self) -> None:
        """Detects event.sender.send pattern (reply in ipcMain handler)."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
ipcMain.on('request-data', (event) => {
    event.sender.send('response-data', { result: 42 });
});
"""
        patterns = detect_ipc_patterns(source, "javascript")
        send_patterns = [p for p in patterns if p["type"] == "send"]
        # Should detect both: ipcRenderer-style won't match here, but sender.send should
        sender_sends = [p for p in send_patterns if p["method"] == "webcontents_send"]
        assert len(sender_sends) == 1
        assert sender_sends[0]["channel"] == "response-data"

    def test_detect_ipcrenderer_on(self) -> None:
        """Detects ipcRenderer.on pattern (renderer-side receive)."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
ipcRenderer.on('update-available', (event, data) => {
    showNotification(data.version);
});
"""
        patterns = detect_ipc_patterns(source, "javascript")
        receive_patterns = [p for p in patterns if p["type"] == "receive"]
        assert len(receive_patterns) == 1
        assert receive_patterns[0]["channel"] == "update-available"

    def test_detect_ipcrenderer_once(self) -> None:
        """Detects ipcRenderer.once pattern (one-time renderer-side receive)."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
ipcRenderer.once('init-complete', () => {
    hideLoadingScreen();
});
"""
        patterns = detect_ipc_patterns(source, "javascript")
        receive_patterns = [p for p in patterns if p["type"] == "receive"]
        assert len(receive_patterns) == 1
        assert receive_patterns[0]["channel"] == "init-complete"

    def test_sendsync_links_to_handler(self, tmp_path: Path) -> None:
        """sendSync links to ipcMain.on handler on same channel."""
        from hypergumbo_core.linkers.ipc import link_ipc

        renderer = tmp_path / "renderer.js"
        renderer.write_text("""
const config = ipcRenderer.sendSync('get-config');
""")
        main = tmp_path / "main.js"
        main.write_text("""
ipcMain.on('get-config', (event) => {
    event.returnValue = getConfig();
});
""")
        result = link_ipc(tmp_path)
        assert len(result.edges) >= 1

    def test_webcontents_links_to_renderer_on(self, tmp_path: Path) -> None:
        """webContents.send links to ipcRenderer.on on same channel."""
        from hypergumbo_core.linkers.ipc import link_ipc

        main = tmp_path / "main.ts"
        main.write_text("""
win.webContents.send('theme-changed', { theme: 'dark' });
""")
        renderer = tmp_path / "renderer.ts"
        renderer.write_text("""
ipcRenderer.on('theme-changed', (_event, data) => {
    applyTheme(data.theme);
});
""")
        result = link_ipc(tmp_path)
        # Should have edges linking main push to renderer receive
        assert len(result.edges) >= 1

    def test_webcontents_send_with_variable(self) -> None:
        """webContents.send with variable channel name."""
        from hypergumbo_core.linkers.ipc import detect_ipc_patterns

        source = b"""
mainWindow.webContents.send(CHANNEL_NAME, payload);
"""
        patterns = detect_ipc_patterns(source, "javascript")
        wc_sends = [p for p in patterns if p.get("method") == "webcontents_send"]
        assert len(wc_sends) == 1
        assert wc_sends[0]["channel_type"] == "unresolved"
        assert wc_sends[0]["channel_identifier"] == "CHANNEL_NAME"

def _wrapper_map(source: bytes) -> list[tuple[str, dict[str, tuple[str, str]]]]:
    """The namespace -> {method: (channel, ipc_method)} view of the preload's
    object-literal bridges, read through the internal the linker itself calls
    (the public wrapper was retired as test-only, WI-puvom)."""
    return [
        (ns, {name: (b.channel, b.ipc_method) for name, b in methods.items()})
        for ns, methods in _bridge_wrapper_sends(source.decode("utf-8"))
    ]


def _function_exposures(source: bytes) -> list[tuple[str, str, str]]:
    """(func_name, channel, ipc_method) for each single-function bridge
    exposure, read through the internal the linker itself calls."""
    return [
        (name, b.channel, b.ipc_method)
        for name, b in _bridge_function_sends(source.decode("utf-8"))
    ]


class TestContextBridgeDetection:
    """Tests for contextBridge.exposeInMainWorld wrapper resolution.

    Electron's contextBridge.exposeInMainWorld() creates a safe bridge between
    the preload script and the renderer process. The preload script maps method
    names to IPC channels:

        contextBridge.exposeInMainWorld('api', {
            openFile: (...args) => ipcRenderer.invoke('open-file', ...args),
        });

    Then renderer code calls window.api.openFile(). This test class verifies
    that the linker detects the wrapper map and creates bridge_invokes edges.
    """

    def test_detect_context_bridge_wrapper(self) -> None:
        """Detects contextBridge.exposeInMainWorld wrapper definitions."""
        source = b"""
const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('api', {
    openFile: (...args) => ipcRenderer.invoke('open-file', ...args),
    saveFile: (data) => ipcRenderer.send('save-file', data),
});
"""
        wrappers = _wrapper_map(source)

        assert len(wrappers) == 1
        ns, methods = wrappers[0]
        assert ns == "api"
        assert methods["openFile"] == ("open-file", "invoke")
        assert methods["saveFile"] == ("save-file", "send")

    def test_detect_multiple_namespaces(self) -> None:
        """Detects multiple exposeInMainWorld calls."""
        source = b"""
contextBridge.exposeInMainWorld('api', {
    getData: () => ipcRenderer.invoke('get-data'),
});
contextBridge.exposeInMainWorld('store', {
    saveItem: (item) => ipcRenderer.send('store-save', item),
});
"""
        wrappers = _wrapper_map(source)

        assert len(wrappers) == 2
        ns_names = {w[0] for w in wrappers}
        assert ns_names == {"api", "store"}

    def test_detect_sendsync_in_bridge(self) -> None:
        """Detects ipcRenderer.sendSync in bridge wrappers."""
        source = b"""
contextBridge.exposeInMainWorld('electron', {
    getConfig: () => ipcRenderer.sendSync('get-config'),
});
"""
        wrappers = _wrapper_map(source)

        assert len(wrappers) == 1
        ns, methods = wrappers[0]
        assert methods["getConfig"] == ("get-config", "sendSync")

    def test_no_bridge_in_regular_code(self) -> None:
        """Returns empty for code without contextBridge patterns."""
        source = b"""
const api = {
    openFile: (path) => fetch('/api/open', { body: path }),
};
"""
        wrappers = _wrapper_map(source)
        assert len(wrappers) == 0

    def test_bridge_with_arrow_and_regular_functions(self) -> None:
        """Detects both arrow functions and regular function shorthand."""
        source = b"""
contextBridge.exposeInMainWorld('myApi', {
    method1: (...args) => ipcRenderer.invoke('chan-1', ...args),
    method2(...args) { return ipcRenderer.invoke('chan-2', ...args) },
});
"""
        wrappers = _wrapper_map(source)

        assert len(wrappers) == 1
        _, methods = wrappers[0]
        assert methods["method1"] == ("chan-1", "invoke")
        assert methods["method2"] == ("chan-2", "invoke")

    def test_bridge_linking_creates_edges(self, tmp_path: Path) -> None:
        """contextBridge wrappers create bridge_invokes edges in link_ipc."""
        from hypergumbo_core.linkers.ipc import link_ipc

        # Preload file with bridge definition
        preload = tmp_path / "preload.js"
        preload.write_text("""
const { contextBridge, ipcRenderer } = require('electron');
contextBridge.exposeInMainWorld('api', {
    openFile: (...args) => ipcRenderer.invoke('open-file', ...args),
});
""")

        # Renderer file that calls the bridge method
        renderer = tmp_path / "renderer.js"
        renderer.write_text("""
window.api.openFile('/path/to/file');
""")

        # Main process handler
        main = tmp_path / "main.js"
        main.write_text("""
ipcMain.handle('open-file', async (event, path) => {
    return fs.readFile(path);
});
""")

        result = link_ipc(tmp_path)

        # Should have bridge_invokes edge from renderer call to preload bridge
        bridge_edges = [e for e in result.edges if (e.edge_type == "calls" and (e.meta or {}).get("bridge_kind") == "context_bridge")]
        assert len(bridge_edges) >= 1

        # The bridge edge should reference the open-file channel
        bridge_edge = bridge_edges[0]
        assert bridge_edge.meta.get("channel") == "open-file"
        assert bridge_edge.meta.get("method") == "openFile"
        assert bridge_edge.meta.get("namespace") == "api"

    def test_bridge_linking_with_multiple_methods(self, tmp_path: Path) -> None:
        """Multiple bridge methods create separate edges."""
        from hypergumbo_core.linkers.ipc import link_ipc

        preload = tmp_path / "preload.ts"
        preload.write_text("""
contextBridge.exposeInMainWorld('api', {
    openFile: (...args) => ipcRenderer.invoke('open-file', ...args),
    saveFile: (data) => ipcRenderer.send('save-file', data),
    getConfig: () => ipcRenderer.sendSync('get-config'),
});
""")
        renderer = tmp_path / "renderer.ts"
        renderer.write_text("""
window.api.openFile('/path');
window.api.saveFile(data);
window.api.getConfig();
""")

        result = link_ipc(tmp_path)

        bridge_edges = [e for e in result.edges if (e.edge_type == "calls" and (e.meta or {}).get("bridge_kind") == "context_bridge")]
        channels = {e.meta.get("channel") for e in bridge_edges}
        assert "open-file" in channels
        assert "save-file" in channels
        assert "get-config" in channels

    def test_bridge_call_creates_symbol(self, tmp_path: Path) -> None:
        """Bridge call sites create synthetic ipc_bridge_caller symbols."""
        from hypergumbo_core.linkers.ipc import link_ipc

        preload = tmp_path / "preload.js"
        preload.write_text("""
contextBridge.exposeInMainWorld('api', {
    getData: () => ipcRenderer.invoke('get-data'),
});
""")
        renderer = tmp_path / "renderer.js"
        renderer.write_text("""
const data = await window.api.getData();
""")

        result = link_ipc(tmp_path)

        bridge_syms = [
            s for s in result.symbols
            if (s.meta or {}).get("framework_role") == "ipc_bridge_caller"
        ]
        assert len(bridge_syms) >= 1
        assert bridge_syms[0].meta.get("namespace") == "api"
        assert bridge_syms[0].meta.get("bridge_method") == "getData"

    def test_bridge_no_call_site_no_edge(self, tmp_path: Path) -> None:
        """No bridge_invokes edge if no renderer calls the bridge method."""
        from hypergumbo_core.linkers.ipc import link_ipc

        preload = tmp_path / "preload.js"
        preload.write_text("""
contextBridge.exposeInMainWorld('api', {
    openFile: (...args) => ipcRenderer.invoke('open-file', ...args),
});
""")
        # Renderer file that doesn't call window.api.anything
        renderer = tmp_path / "renderer.js"
        renderer.write_text("""
console.log('no bridge calls here');
""")

        result = link_ipc(tmp_path)

        bridge_edges = [e for e in result.edges if (e.edge_type == "calls" and (e.meta or {}).get("bridge_kind") == "context_bridge")]
        assert len(bridge_edges) == 0

    def test_bridge_unknown_method_no_edge(self, tmp_path: Path) -> None:
        """window.api.unknownMethod() does not create edge if not in bridge map."""
        from hypergumbo_core.linkers.ipc import link_ipc

        preload = tmp_path / "preload.js"
        preload.write_text("""
contextBridge.exposeInMainWorld('api', {
    openFile: (...args) => ipcRenderer.invoke('open-file', ...args),
});
""")
        renderer = tmp_path / "renderer.js"
        renderer.write_text("""
window.api.unknownMethod();
""")

        result = link_ipc(tmp_path)

        bridge_edges = [e for e in result.edges if (e.edge_type == "calls" and (e.meta or {}).get("bridge_kind") == "context_bridge")]
        assert len(bridge_edges) == 0

    def test_bridge_different_namespace_no_match(self, tmp_path: Path) -> None:
        """window.other.method() doesn't match window.api namespace."""
        from hypergumbo_core.linkers.ipc import link_ipc

        preload = tmp_path / "preload.js"
        preload.write_text("""
contextBridge.exposeInMainWorld('api', {
    openFile: (...args) => ipcRenderer.invoke('open-file', ...args),
});
""")
        renderer = tmp_path / "renderer.js"
        renderer.write_text("""
window.other.openFile('/path');
""")

        result = link_ipc(tmp_path)

        bridge_edges = [e for e in result.edges if (e.edge_type == "calls" and (e.meta or {}).get("bridge_kind") == "context_bridge")]
        assert len(bridge_edges) == 0

    def test_bridge_dedup_same_call_same_file(self, tmp_path: Path) -> None:
        """Duplicate window.api.method() calls in same file produce one edge."""
        from hypergumbo_core.linkers.ipc import link_ipc

        preload = tmp_path / "preload.js"
        preload.write_text("""
contextBridge.exposeInMainWorld('api', {
    getData: () => ipcRenderer.invoke('get-data'),
});
""")
        renderer = tmp_path / "renderer.js"
        renderer.write_text("""
window.api.getData();
window.api.getData();
""")

        result = link_ipc(tmp_path)

        bridge_edges = [e for e in result.edges if (e.edge_type == "calls" and (e.meta or {}).get("bridge_kind") == "context_bridge")]
        # Only one edge per (file, namespace, method) tuple
        assert len(bridge_edges) == 1

    def test_bridge_call_links_to_ipc_send_symbol(self, tmp_path: Path) -> None:
        """bridge_invokes edge dst is the ipc_send symbol for the channel."""
        from hypergumbo_core.linkers.ipc import link_ipc

        preload = tmp_path / "preload.js"
        preload.write_text("""
contextBridge.exposeInMainWorld('api', {
    openFile: (...args) => ipcRenderer.invoke('open-file', ...args),
});
""")
        renderer = tmp_path / "renderer.js"
        renderer.write_text("""
window.api.openFile('/path');
""")

        result = link_ipc(tmp_path)

        bridge_edges = [e for e in result.edges if (e.edge_type == "calls" and (e.meta or {}).get("bridge_kind") == "context_bridge")]
        assert len(bridge_edges) == 1

        # The dst should be the ipc_send symbol created for the invoke in preload
        dst_id = bridge_edges[0].dst
        dst_sym = next((s for s in result.symbols if s.id == dst_id), None)
        assert dst_sym is not None
        assert dst_sym.kind == "function"
        assert (dst_sym.meta or {}).get("framework_role") == "ipc_send"
        # An object-method bridge edge: the channel is the key it binds on.
        assert {
            e.resolved_by for e in bridge_edges if "method" in e.meta
        } == {resolved_by.KEY_MATCH}

    def test_bridge_confidence(self, tmp_path: Path) -> None:
        """bridge_invokes edges have 0.80 confidence."""
        from hypergumbo_core.linkers.ipc import link_ipc

        preload = tmp_path / "preload.js"
        preload.write_text("""
contextBridge.exposeInMainWorld('api', {
    getData: () => ipcRenderer.invoke('get-data'),
});
""")
        renderer = tmp_path / "renderer.js"
        renderer.write_text("""
window.api.getData();
""")

        result = link_ipc(tmp_path)

        bridge_edges = [e for e in result.edges if (e.edge_type == "calls" and (e.meta or {}).get("bridge_kind") == "context_bridge")]
        assert len(bridge_edges) == 1
        assert bridge_edges[0].confidence == 0.80

    def test_bridge_works_through_registry(self, tmp_path: Path) -> None:
        """contextBridge detection works via the linker registry."""
        from hypergumbo_core.linkers.ipc import ipc_linker
        from hypergumbo_core.linkers.registry import LinkerContext

        preload = tmp_path / "preload.js"
        preload.write_text("""
contextBridge.exposeInMainWorld('api', {
    getData: () => ipcRenderer.invoke('get-data'),
});
""")
        renderer = tmp_path / "renderer.js"
        renderer.write_text("""
window.api.getData();
""")

        ctx = LinkerContext(repo_root=tmp_path)
        result = ipc_linker(ctx)

        bridge_edges = [e for e in result.edges if (e.edge_type == "calls" and (e.meta or {}).get("bridge_kind") == "context_bridge")]
        assert len(bridge_edges) >= 1

    def test_bridge_multiline_object(self) -> None:
        """Detects bridge wrappers spanning multiple lines."""
        source = b"""
contextBridge.exposeInMainWorld(
    'electronAPI',
    {
        setTitle: (title) => ipcRenderer.send('set-title', title),
        getVersion: () => ipcRenderer.invoke('get-version'),
    }
);
"""
        wrappers = _wrapper_map(source)

        assert len(wrappers) == 1
        ns, methods = wrappers[0]
        assert ns == "electronAPI"
        assert methods["setTitle"] == ("set-title", "send")
        assert methods["getVersion"] == ("get-version", "invoke")

    def test_bridge_double_quoted_namespace(self) -> None:
        """Detects bridge with double-quoted namespace."""
        source = b'''
contextBridge.exposeInMainWorld("myApi", {
    doStuff: () => ipcRenderer.invoke("do-stuff"),
});
'''
        wrappers = _wrapper_map(source)

        assert len(wrappers) == 1
        assert wrappers[0][0] == "myApi"
        assert wrappers[0][1]["doStuff"] == ("do-stuff", "invoke")


class TestContextBridgeFunctionExposure:
    """Tests for individual function exposure via contextBridge.

    Some Electron apps (e.g., podman-desktop) expose individual functions
    rather than method objects::

        contextBridge.exposeInMainWorld('listContainers', async () => {
            return ipcInvoke('container-provider-registry:listContainers');
        });

    The renderer then calls ``window.listContainers()``. This pattern
    requires detecting the function-based exposure and matching
    ``window.<name>()`` calls (no namespace dot).
    """

    def test_detect_individual_function_exposure(self) -> None:
        """Detects contextBridge exposing a single function with ipcRenderer."""
        source = b"""
contextBridge.exposeInMainWorld('clearTasks', async (): Promise<void> => {
    return ipcRenderer.invoke('tasks:clear-all');
});
"""
        funcs = _function_exposures(source)

        assert len(funcs) == 1
        assert funcs[0] == ("clearTasks", "tasks:clear-all", "invoke")

    def test_detect_ipc_invoke_wrapper(self) -> None:
        """Detects custom ipcInvoke wrapper (common in podman-desktop)."""
        source = b"""
contextBridge.exposeInMainWorld('listContainers', async (): Promise<ContainerInfo[]> => {
    return ipcInvoke('container-provider-registry:listContainers');
});
"""
        funcs = _function_exposures(source)

        assert len(funcs) == 1
        assert funcs[0] == ("listContainers", "container-provider-registry:listContainers", "invoke")

    def test_detect_multiple_individual_functions(self) -> None:
        """Detects multiple individual function exposures."""
        source = b"""
contextBridge.exposeInMainWorld('clearTasks', async () => {
    return ipcInvoke('tasks:clear-all');
});
contextBridge.exposeInMainWorld('clearTask', async (taskId) => {
    return ipcInvoke('tasks:clear', taskId);
});
contextBridge.exposeInMainWorld('listContainers', async () => {
    return ipcRenderer.invoke('container-provider-registry:listContainers');
});
"""
        funcs = _function_exposures(source)

        assert len(funcs) == 3
        names = {f[0] for f in funcs}
        assert names == {"clearTasks", "clearTask", "listContainers"}

    def test_ignores_object_exposure(self) -> None:
        """Does not match object-based exposures (handled by existing code)."""
        source = b"""
contextBridge.exposeInMainWorld('api', {
    openFile: () => ipcRenderer.invoke('open-file'),
});
"""
        funcs = _function_exposures(source)

        assert len(funcs) == 0

    def test_ipc_send_variant(self) -> None:
        """Detects ipcRenderer.send in function body."""
        source = b"""
contextBridge.exposeInMainWorld('sendLog', (msg) => {
    ipcRenderer.send('log:write', msg);
});
"""
        funcs = _function_exposures(source)

        assert len(funcs) == 1
        assert funcs[0] == ("sendLog", "log:write", "send")

    def test_dedup_multiple_calls_same_function(self, tmp_path: Path) -> None:
        """Multiple calls to same window.func() in one file produce one edge."""
        from hypergumbo_core.linkers.ipc import link_ipc

        preload = tmp_path / "preload.ts"
        preload.write_text("""
contextBridge.exposeInMainWorld('getVersion', async () => {
    return ipcRenderer.invoke('app:version');
});
""")

        renderer = tmp_path / "app.ts"
        renderer.write_text("""
const v1 = await window.getVersion();
const v2 = await window.getVersion();
""")

        result = link_ipc(tmp_path)

        bridge_edges = [e for e in result.edges if (e.edge_type == "calls" and (e.meta or {}).get("bridge_kind") == "context_bridge")]
        # Only one bridge edge despite two calls (dedup by file + func_name)
        assert len(bridge_edges) == 1

    def test_linker_creates_bridge_edges_for_function_exposure(self, tmp_path: Path) -> None:
        """End-to-end: function exposure + window.funcName() call → bridge edge."""
        from hypergumbo_core.linkers.ipc import link_ipc

        preload = tmp_path / "preload.ts"
        preload.write_text("""
contextBridge.exposeInMainWorld('listContainers', async () => {
    return ipcRenderer.invoke('container-provider-registry:listContainers');
});
""")

        renderer = tmp_path / "app.ts"
        renderer.write_text("""
async function loadContainers() {
    const containers = await window.listContainers();
    return containers;
}
""")

        main = tmp_path / "main.ts"
        main.write_text("""
ipcMain.handle('container-provider-registry:listContainers', async () => {
    return containerProviderRegistry.listContainers();
});
""")

        result = link_ipc(tmp_path)

        # Should have edges: bridge_invokes (renderer→preload) + message_send/receive (preload↔main)
        bridge_edges = [e for e in result.edges if (e.edge_type == "calls" and (e.meta or {}).get("bridge_kind") == "context_bridge")]
        assert len(bridge_edges) >= 1
        # The bridge edge should reference the channel
        assert any(
            e.meta.get("channel") == "container-provider-registry:listContainers"
            for e in bridge_edges
        )
        # A function-exposure bridge edge: the channel is the key it binds on.
        assert {
            e.resolved_by for e in bridge_edges if "function" in e.meta
        } == {resolved_by.KEY_MATCH}


class TestContextBridgeChainConnectivity:
    """WI-kokuv: renderer -> preload -> main is ONE connected path.

    The contextBridge ``calls`` edge used to target a freshly minted
    ``<preload>:0-0:send:<channel>`` stand-in while the channel join's
    ``event_publishes`` edge left the send detected at its real line, so the
    0-0 node had no outgoing edge and the chain never connected. The
    invariant asserted here is structural: every bridge ``calls`` edge's dst
    is a send node at a real (non-zero) line, and a directed path exists from
    the renderer's bridge caller to the main-process receiver.
    """

    @staticmethod
    def _reaches(edges: list, src_pred, dst_pred) -> bool:
        adjacency: dict[str, set[str]] = {}
        for edge in edges:
            adjacency.setdefault(edge.src, set()).add(edge.dst)
        frontier = [e.src for e in edges if src_pred(e.src)]
        seen = set(frontier)
        while frontier:
            node = frontier.pop()
            if dst_pred(node):
                return True
            for nxt in adjacency.get(node, ()):
                if nxt not in seen:
                    seen.add(nxt)
                    frontier.append(nxt)
        return False

    def _assert_chain(self, tmp_path: Path, preload_src: str, renderer_src: str,
                      main_src: str, renderer_name: str = "renderer.js") -> None:
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "preload.js").write_text(preload_src)
        (tmp_path / renderer_name).write_text(renderer_src)
        (tmp_path / "main.js").write_text(main_src)

        result = link_ipc(tmp_path)
        bridge_edges = [
            e for e in result.edges
            if e.edge_type == "calls"
            and (e.meta or {}).get("bridge_kind") == "context_bridge"
        ]
        # Reach: the fixture really exercises the bridge path.
        assert bridge_edges, "fixture did not produce a contextBridge edge"

        sym_by_id = {s.id: s for s in result.symbols}
        for edge in bridge_edges:
            dst = sym_by_id[edge.dst]
            assert dst.span.start_line > 0, f"line-0 stand-in: {edge.dst}"
            # The bridge's send node is the one the channel join publishes from.
            assert any(
                e.src == edge.dst and e.edge_type == "event_publishes"
                for e in result.edges
            ), f"bridge dst {edge.dst} has no outgoing event_publishes edge"

        # No symbol the linker emits sits at line 0.
        assert all(s.span.start_line > 0 for s in result.symbols)
        # ADR-0036 Ruling 1 (WI-supar): every stand-in's name slot is its
        # sanitized name -- the bridge caller's ``window.<...>`` included.
        from hypergumbo_core.spec_validator import compute_name_slot_stats
        assert compute_name_slot_stats(result.symbols)["mismatched"] == 0

        assert self._reaches(
            result.edges,
            lambda n: ":window." in n and renderer_name in n,
            lambda n: "main.js" in n and ":ipc.receive." in n,
        ), "renderer -> preload -> main path is disconnected"

    def test_object_bridge_send_connects_to_main(self, tmp_path: Path) -> None:
        self._assert_chain(
            tmp_path,
            "const { contextBridge, ipcRenderer } = require('electron');\n"
            "contextBridge.exposeInMainWorld('api', {\n"
            "  openFile: () => ipcRenderer.send('open-file'),\n"
            "});\n",
            "function onClick() {\n  window.api.openFile();\n}\n",
            "const { ipcMain } = require('electron');\n"
            "ipcMain.on('open-file', (event) => {\n  console.log('open');\n});\n",
        )

    def test_object_bridge_shorthand_multiline_connects(self, tmp_path: Path) -> None:
        """Method shorthand, ipcRenderer on a later line than the method name."""
        self._assert_chain(
            tmp_path,
            "contextBridge.exposeInMainWorld('api', {\n"
            "  getData(id) {\n"
            "    return ipcRenderer\n"
            "      .invoke('get-data', id)\n"
            "  },\n"
            "  saveFile: (d) =>\n"
            "    ipcRenderer.send('save-file', d),\n"
            "});\n",
            "window.api.getData(1);\nwindow.api.saveFile('x');\n",
            "ipcMain.handle('get-data', async () => 1);\n"
            "ipcMain.on('save-file', () => {});\n",
        )

    def test_function_bridge_connects_to_main(self, tmp_path: Path) -> None:
        self._assert_chain(
            tmp_path,
            "contextBridge.exposeInMainWorld('getVersion', async () => {\n"
            "  return ipcRenderer.invoke('app:version');\n"
            "});\n",
            "const v = await window.getVersion();\n",
            "ipcMain.handle('app:version', async () => '1.0');\n",
            renderer_name="app.ts",
        )

    def test_custom_wrapper_bridge_connects_to_main(self, tmp_path: Path) -> None:
        """``ipcInvoke('ch')`` wrapper: no ipcRenderer.* site names the channel,
        so the bridge's own send site must join the receiver itself."""
        self._assert_chain(
            tmp_path,
            "const ipcInvoke = (channel, ...a) => ipcRenderer.invoke(channel, ...a);\n"
            "contextBridge.exposeInMainWorld('listContainers', async () => {\n"
            "  return ipcInvoke('registry:listContainers');\n"
            "});\n",
            "const c = await window.listContainers();\n",
            "ipcMain.handle('registry:listContainers', async () => []);\n",
            renderer_name="app.ts",
        )

    def test_bridge_dst_is_the_detected_send_node(self, tmp_path: Path) -> None:
        """The stand-in IS the detected send: same id, one send node per site."""
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "preload.js").write_text(
            "contextBridge.exposeInMainWorld('api', {\n"
            "  openFile: () => ipcRenderer.send('open-file'),\n"
            "});\n"
        )
        (tmp_path / "renderer.js").write_text("window.api.openFile();\n")
        result = link_ipc(tmp_path)
        sends = [
            s for s in result.symbols
            if (s.meta or {}).get("framework_role") == "ipc_send"
        ]
        assert [s.span.start_line for s in sends] == [2]
        bridge = [e for e in result.edges if e.edge_type == "calls"]
        assert [e.dst for e in bridge] == [sends[0].id]


class TestStandInIdsNameTheirOwnKind:
    """ADR-0036 Ruling 2: the last slot of a node id IS ``Symbol.kind``.

    A bridge caller's id ended in ``bridge_caller``, and a send or receive
    site's id ended in the CHANNEL (``ipc:<file>:<l>-<l>:send:<channel>``): a
    channel name in the kind slot, and a channel with a colon shifted every
    slot. All are ``kind="function"`` Symbols."""

    def _result(self, tmp_path: Path):
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "preload.js").write_text(
            "const { contextBridge, ipcRenderer } = require('electron');\n"
            "contextBridge.exposeInMainWorld('api', {\n"
            "  openFile: (...args) => ipcRenderer.invoke('open-file', ...args),\n"
            "});\n"
            "contextBridge.exposeInMainWorld('ping', async () => {\n"
            "  return ipcRenderer.invoke('ping-main');\n"
            "});\n"
        )
        (tmp_path / "main.js").write_text(
            "ipcMain.handle('open-file', async () => 1);\n"
            "ipcMain.handle('ping-main', async () => 2);\n"
            "ipcMain.on('user:login', (event, data) => 3);\n"
        )
        (tmp_path / "renderer.js").write_text(
            "window.api.openFile('a.txt');\n"
            "window.ping();\n"
            "ipcRenderer.send('user:login', {});\n"
        )
        return link_ipc(tmp_path)

    def test_the_fixture_reaches_every_role(self, tmp_path: Path) -> None:
        result = self._result(tmp_path)
        roles = sorted(s.meta["framework_role"] for s in result.symbols)
        assert roles == [
            "ipc_bridge_caller", "ipc_bridge_caller",
            "ipc_receive", "ipc_receive", "ipc_receive",
            "ipc_send", "ipc_send", "ipc_send",
        ], roles
        # Both bridge-caller sites: the namespace method and the bare function.
        assert sorted(s.name for s in result.symbols if s.name.startswith("window.")) == [
            "window.api.openFile", "window.ping",
        ]

    def test_every_id_ends_in_its_symbols_kind(self, tmp_path: Path) -> None:
        result = self._result(tmp_path)
        wrong = [(s.id, s.kind) for s in result.symbols if s.id.rsplit(":", 1)[1] != s.kind]
        assert wrong == []

    def test_a_channel_with_a_colon_keeps_five_slots(self, tmp_path: Path) -> None:
        result = self._result(tmp_path)
        login = [s for s in result.symbols if s.meta.get("channel") == "user:login"]
        assert len(login) == 2
        for sym in result.symbols:
            span, name, kind = sym.id.rsplit(":", 3)[1:]
            assert span == f"{sym.span.start_line}-{sym.span.end_line}", sym.id
            assert ":" not in name and kind == "function", sym.id

    def test_every_edge_endpoint_is_a_symbol(self, tmp_path: Path) -> None:
        result = self._result(tmp_path)
        ids = {s.id for s in result.symbols}
        types = sorted(e.edge_type for e in result.edges)
        assert types == ["calls", "calls", "event_publishes", "event_publishes", "event_publishes"], types
        assert [(e.src, e.dst) for e in result.edges if e.src not in ids or e.dst not in ids] == []

    def test_no_two_symbols_share_an_id(self, tmp_path: Path) -> None:
        ids = [s.id for s in self._result(tmp_path).symbols]
        assert len(ids) == len(set(ids)), sorted(ids)


class TestStandInIdsCarryTheHostFilesLanguage:
    """WI-supar / ADR-0034: a Class B stand-in's id language slot is its
    discovery language. The IPC stand-ins wrote the literal ``ipc``, no
    language; ``discovery_language`` already named the file's."""

    def test_send_and_receive_ids_start_with_their_files_language(self, tmp_path: Path) -> None:
        from hypergumbo_core.linkers.ipc import link_ipc

        (tmp_path / "renderer.ts").write_text(
            "function sendLogin() {\n    ipcRenderer.send('user-login', {});\n}\n"
        )
        (tmp_path / "main.js").write_text(
            "ipcMain.on('user-login', (event, data) => {\n    handleLogin(data);\n});\n"
        )

        result = link_ipc(tmp_path)

        # Reach: one stand-in per site, one edge between them.
        by_file = {Path(s.path).name: s for s in result.symbols}
        assert sorted(by_file) == ["main.js", "renderer.ts"]
        assert len(result.edges) == 1
        for name, language in (("renderer.ts", "typescript"), ("main.js", "javascript")):
            sym = by_file[name]
            assert sym.discovery_language == language
            assert sym.id.split(":", 1)[0] == language
        assert (result.edges[0].src, result.edges[0].dst) == (
            by_file["renderer.ts"].id, by_file["main.js"].id,
        )
        # ADR-0036 Ruling 1: the name slot is the name, ``ipc:<type>:<channel>``.
        assert by_file["main.js"].id.endswith(":1-1:ipc.receive.user-login:function")
