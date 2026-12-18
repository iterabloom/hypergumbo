# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for event sourcing linker."""

from pathlib import Path
from textwrap import dedent

from hypergumbo_core.analyze.base import make_symbol_id
from hypergumbo_core.ir import Symbol, Span, Edge
from hypergumbo_core.spec_validator import _check_id_format
from hypergumbo_core.linkers.event_sourcing import (
    _create_event_symbol,
    _find_source_files,
    _scan_javascript_events,
    _scan_python_events,
    _scan_java_events,
    _scan_go_events,
    event_sourcing_linker,
    link_events,
    EventPattern,
)
from hypergumbo_core.linkers.registry import LinkerContext
from hypergumbo_core.identity_schemes import STABLE_ID_PREFIX


def _file_symbol(language: str, path: str) -> Symbol:
    return Symbol(
        id=f"{language}:{path}:1-1:file:file", name="file", kind="file",
        language=language, path=path, span=Span(1, 1, 0, 0), meta={},
    )


def _import_edge(src: Symbol, language: str, target: str, name: str) -> Edge:
    return Edge.create(
        src=src.id, dst=f"{language}:{target}:0-0:{name}:external_symbol",
        edge_type="imports", line=1, origin=language, origin_run_id="run:t",
    )


class TestJavaScriptEventPatterns:
    """Tests for JavaScript event detection."""

    def test_emitter_emit(self, tmp_path: Path):
        """Detect EventEmitter.emit() pattern."""
        code = dedent('''
            const EventEmitter = require('events');
            const emitter = new EventEmitter();

            emitter.emit('user:created', { id: 1, name: 'test' });
            emitter.emit("order:completed", order);
        ''')
        file = tmp_path / "events.js"
        file.write_text(code)
        patterns = _scan_javascript_events(file, code)

        publishers = [p for p in patterns if p.pattern_type == "publish"]
        assert len(publishers) == 2
        assert publishers[0].event_name == "user:created"
        assert publishers[1].event_name == "order:completed"

    def test_emitter_on(self, tmp_path: Path):
        """Detect EventEmitter.on() pattern."""
        code = dedent('''
            emitter.on('user:created', (user) => {
                console.log('User created:', user);
            });
            emitter.on("order:completed", handleOrder);
        ''')
        file = tmp_path / "handlers.js"
        file.write_text(code)
        patterns = _scan_javascript_events(file, code)

        subscribers = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subscribers) == 2
        assert subscribers[0].event_name == "user:created"
        assert subscribers[1].event_name == "order:completed"

    def test_emitter_once(self, tmp_path: Path):
        """Detect EventEmitter.once() pattern."""
        code = dedent('''
            emitter.once('init', initialize);
        ''')
        file = tmp_path / "init.js"
        file.write_text(code)
        patterns = _scan_javascript_events(file, code)

        subscribers = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subscribers) == 1
        assert subscribers[0].event_name == "init"

    def test_add_listener(self, tmp_path: Path):
        """Detect addListener() pattern."""
        code = dedent('''
            emitter.addListener('error', handleError);
        ''')
        file = tmp_path / "errors.js"
        file.write_text(code)
        patterns = _scan_javascript_events(file, code)

        subscribers = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subscribers) == 1
        assert subscribers[0].event_name == "error"

    def test_add_event_listener(self, tmp_path: Path):
        """Detect addEventListener() DOM pattern."""
        code = dedent('''
            document.addEventListener('click', handleClick);
            window.addEventListener("resize", () => updateLayout());
            button.addEventListener('submit', onSubmit);
        ''')
        file = tmp_path / "dom.js"
        file.write_text(code)
        patterns = _scan_javascript_events(file, code)

        subscribers = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subscribers) == 3
        assert {s.event_name for s in subscribers} == {"click", "resize", "submit"}

    def test_dispatch_event(self, tmp_path: Path):
        """Detect dispatchEvent(new CustomEvent()) pattern."""
        code = dedent('''
            element.dispatchEvent(new CustomEvent('custom:action', { detail: data }));
            window.dispatchEvent(new Event('resize'));
        ''')
        file = tmp_path / "dispatch.js"
        file.write_text(code)
        patterns = _scan_javascript_events(file, code)

        publishers = [p for p in patterns if p.pattern_type == "publish"]
        assert len(publishers) == 2
        assert publishers[0].event_name == "custom:action"
        assert publishers[1].event_name == "resize"

    def test_typescript_events(self, tmp_path: Path):
        """Detect events in TypeScript files."""
        code = dedent('''
            emitter.emit('data:changed', newData);
            emitter.on('data:changed', (data: DataType) => process(data));
        ''')
        file = tmp_path / "events.ts"
        file.write_text(code)
        patterns = _scan_javascript_events(file, code)

        assert len(patterns) == 2
        publishers = [p for p in patterns if p.pattern_type == "publish"]
        subscribers = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(publishers) == 1
        assert len(subscribers) == 1

    def test_typescript_events_tagged_typescript(self, tmp_path: Path):
        """.ts event patterns carry language=typescript, not javascript (INV-tofun)."""
        code = "emitter.emit('user:created', user);\n"
        file = tmp_path / "events.ts"
        file.write_text(code)
        patterns = _scan_javascript_events(file, code)
        assert patterns
        assert all(p.language == "typescript" for p in patterns)

    def test_javascript_events_still_javascript(self, tmp_path: Path):
        """Regression guard: .js event patterns stay javascript."""
        code = "emitter.emit('user:created', user);\n"
        file = tmp_path / "events.js"
        file.write_text(code)
        patterns = _scan_javascript_events(file, code)
        assert patterns
        assert all(p.language == "javascript" for p in patterns)


class TestPythonEventPatterns:
    """Tests for Python event detection."""

    def test_django_signal_send(self, tmp_path: Path):
        """Detect Django signal.send() pattern."""
        code = dedent('''
            from django.db.models.signals import post_save

            post_save.send(sender=User, instance=user)
            my_signal.send_robust(sender=self.__class__, data=data)
        ''')
        file = tmp_path / "signals.py"
        file.write_text(code)
        patterns = _scan_python_events(file, code)

        publishers = [p for p in patterns if p.pattern_type == "publish"]
        assert len(publishers) == 2
        assert publishers[0].event_name == "post_save"
        assert publishers[0].framework == "django"
        assert publishers[1].event_name == "my_signal"

    def test_django_signal_connect(self, tmp_path: Path):
        """Detect Django signal.connect() pattern."""
        code = dedent('''
            post_save.connect(on_user_saved, sender=User)
            pre_delete.connect(cleanup_handler)
        ''')
        file = tmp_path / "handlers.py"
        file.write_text(code)
        patterns = _scan_python_events(file, code)

        subscribers = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subscribers) == 2
        assert subscribers[0].event_name == "post_save"
        assert subscribers[1].event_name == "pre_delete"

    def test_django_receiver_decorator(self, tmp_path: Path):
        """Detect Django @receiver() decorator pattern."""
        code = dedent('''
            from django.dispatch import receiver
            from django.db.models.signals import post_save

            @receiver(post_save, sender=User)
            def on_user_saved(sender, instance, **kwargs):
                pass

            @receiver(pre_delete)
            def on_delete(sender, **kwargs):
                pass
        ''')
        file = tmp_path / "receivers.py"
        file.write_text(code)
        patterns = _scan_python_events(file, code)

        subscribers = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subscribers) == 2
        assert subscribers[0].event_name == "post_save"
        assert subscribers[1].event_name == "pre_delete"

    def test_django_signals_gated_on_framework_detection(self, tmp_path: Path):
        """The Django-signal sub-scans only fire when Django is detected
        (WI-pitit). On a repo where Django is NOT in detected_frameworks, a
        framework-blind sqlite3.connect / socket.send call must not produce
        phantom framework='django' event symbols."""
        (tmp_path / "db.py").write_text(
            "import sqlite3\n"
            "import socket\n"
            "def f(db_path, payload):\n"
            "    conn = sqlite3.connect(db_path)\n"
            "    sock = socket.socket()\n"
            "    sock.send(payload)\n"
            "    return conn\n"
        )
        ctx = LinkerContext(
            symbols=[], edges=[], repo_root=tmp_path, detected_frameworks=set(),
        )
        result = event_sourcing_linker(ctx)
        django_syms = [
            s for s in result.symbols if (s.meta or {}).get("framework") == "django"
        ]
        assert django_syms == [], (
            "Django signal patterns fired without Django detected: "
            f"{[(s.name, (s.meta or {}).get('framework_role')) for s in django_syms]}"
        )

    def test_django_signals_fire_when_django_detected(self, tmp_path: Path):
        """With Django in detected_frameworks the gate is not over-tight —
        genuine Django signals still produce django symbols (WI-pitit)."""
        (tmp_path / "handlers.py").write_text(
            "from django.db.models.signals import post_save\n"
            "post_save.connect(on_user_saved, sender=User)\n"
        )
        handlers = _file_symbol("python", "handlers.py")
        ctx = LinkerContext(
            symbols=[handlers],
            edges=[_import_edge(handlers, "python", "django.db.models.signals", "post_save")],
            repo_root=tmp_path, detected_frameworks={"django"},
        )
        result = event_sourcing_linker(ctx)
        django_syms = [
            s for s in result.symbols if (s.meta or {}).get("framework") == "django"
        ]
        assert django_syms, "expected a Django signal symbol when django is detected"

    def test_a_django_signal_site_needs_django_in_its_file(self, tmp_path: Path):
        """A repository that uses Django somewhere: ``conn.send(...)`` in a
        socket module that imports no Django is no signal (the language and
        the import, as for any framework label)."""
        (tmp_path / "net.py").write_text(
            "import socket\n"
            "def push(conn, data):\n"
            "    conn.send(data)\n"
            "    db.connect(handler)\n"
            "    EventBus.publish('net:sent', data)\n"
        )
        net = _file_symbol("python", "net.py")
        ctx = LinkerContext(
            symbols=[net], edges=[_import_edge(net, "python", "socket", "socket")],
            repo_root=tmp_path, detected_frameworks={"django"},
        )
        result = event_sourcing_linker(ctx)
        assert sorted(
            ((s.meta or {}).get("framework"), s.name) for s in result.symbols
        ) == [("event_bus", "event_publisher:net:sent")]

    def test_a_django_signal_reaches_django_along_its_name(self, tmp_path: Path):
        """``from .signals import order_placed`` then ``order_placed.send(...)``:
        the signal is made in a module that imports django.dispatch. A name
        from a module that imports no Django carries nothing of Django's."""
        (tmp_path / "signals.py").write_text(
            "from django.dispatch import Signal\norder_placed = Signal()\n"
        )
        (tmp_path / "orders.py").write_text(
            "from signals import order_placed\nfrom utils import helper\n"
            "def place(o):\n"
            "    order_placed.send(sender=o)\n"
            "    helper.send(o)\n"
        )
        (tmp_path / "utils.py").write_text("import json\nhelper = None\n")
        signals = _file_symbol("python", "signals.py")
        orders = _file_symbol("python", "orders.py")
        utils = _file_symbol("python", "utils.py")
        edges = [
            _import_edge(signals, "python", "django.dispatch", "Signal"),
            _import_edge(utils, "python", "json", "json"),
            _import_edge(orders, "python", "signals.py", "order_placed"),
            _import_edge(orders, "python", "utils.py", "helper"),
        ]
        ctx = LinkerContext(
            symbols=[signals, orders, utils], edges=edges, repo_root=tmp_path,
            detected_frameworks={"django"},
        )
        result = event_sourcing_linker(ctx)
        names = sorted(
            s.name for s in result.symbols
            if (s.meta or {}).get("framework") == "django"
        )
        assert names == ["event_publisher:order_placed"]

    def test_a_spring_event_listener_needs_spring_in_its_package(
        self, tmp_path: Path,
    ):
        """``@EventListener`` is Spring's only where the package imports
        Spring: an annotation of the project's own is not."""
        own = tmp_path / "own"
        own.mkdir()
        (own / "Bus.java").write_text(
            "package own;\nclass Bus {\n  @EventListener\n  void on(E e) {}\n}\n"
        )
        spring = tmp_path / "app"
        spring.mkdir()
        (spring / "Listener.java").write_text(
            "package app;\n"
            "import org.springframework.context.event.EventListener;\n"
            "class Listener {\n  @EventListener\n  void on(E e) {}\n}\n"
        )
        bus = _file_symbol("java", "own/Bus.java")
        listener = _file_symbol("java", "app/Listener.java")
        ctx = LinkerContext(
            symbols=[bus, listener],
            edges=[_import_edge(
                listener, "java", "org.springframework.context.event.EventListener",
                "EventListener",
            )],
            repo_root=tmp_path, detected_frameworks={"spring-boot"},
        )
        result = event_sourcing_linker(ctx)
        paths = sorted(
            s.path for s in result.symbols
            if (s.meta or {}).get("framework") == "spring"
        )
        assert [Path(p).relative_to(tmp_path).as_posix() for p in paths] == [
            "app/Listener.java",
        ]

    def test_event_bus_publish(self, tmp_path: Path):
        """Detect EventBus.publish() pattern."""
        code = dedent('''
            EventBus.publish('user:created', user_data)
            event_bus.emit('order:placed', order)
            events.fire('notification:sent', message)
        ''')
        file = tmp_path / "publisher.py"
        file.write_text(code)
        patterns = _scan_python_events(file, code)

        publishers = [p for p in patterns if p.pattern_type == "publish"]
        assert len(publishers) == 3
        assert {p.event_name for p in publishers} == {"user:created", "order:placed", "notification:sent"}

    def test_event_bus_subscribe(self, tmp_path: Path):
        """Detect EventBus.subscribe() pattern."""
        code = dedent('''
            EventBus.subscribe('user:created', handle_user)
            event_bus.on('order:placed', process_order)
            events.listen('notification:sent', log_notification)
        ''')
        file = tmp_path / "subscriber.py"
        file.write_text(code)
        patterns = _scan_python_events(file, code)

        subscribers = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subscribers) == 3
        assert {s.event_name for s in subscribers} == {"user:created", "order:placed", "notification:sent"}

    def test_event_handler_decorator(self, tmp_path: Path):
        """Detect @on_event() decorator pattern."""
        code = dedent('''
            @on_event('user:created')
            def handle_user_created(event):
                pass

            @event_handler("order:completed")
            async def handle_order(event):
                pass
        ''')
        file = tmp_path / "handlers.py"
        file.write_text(code)
        patterns = _scan_python_events(file, code)

        subscribers = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subscribers) == 2
        assert {s.event_name for s in subscribers} == {"user:created", "order:completed"}


class TestJavaEventPatterns:
    """Tests for Java Spring event detection."""

    def test_spring_publish_event(self, tmp_path: Path):
        """Detect Spring applicationEventPublisher.publishEvent() pattern."""
        code = dedent('''
            @Service
            public class UserService {
                @Autowired
                private ApplicationEventPublisher applicationEventPublisher;

                public void createUser(User user) {
                    userRepository.save(user);
                    applicationEventPublisher.publishEvent(new UserCreatedEvent(user));
                }
            }
        ''')
        file = tmp_path / "UserService.java"
        file.write_text(code)
        patterns = _scan_java_events(file, code)

        publishers = [p for p in patterns if p.pattern_type == "publish"]
        assert len(publishers) == 1
        assert publishers[0].framework == "spring"

    def test_spring_event_listener(self, tmp_path: Path):
        """Detect Spring @EventListener annotation."""
        code = dedent('''
            @Component
            public class UserEventListener {

                @EventListener
                public void handleUserCreated(UserCreatedEvent event) {
                    log.info("User created: {}", event.getUser());
                }

                @EventListener(classes = OrderCompletedEvent.class)
                public void handleOrderCompleted(OrderCompletedEvent event) {
                    sendNotification(event);
                }
            }
        ''')
        file = tmp_path / "UserEventListener.java"
        file.write_text(code)
        patterns = _scan_java_events(file, code)

        subscribers = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subscribers) == 2
        assert all(s.framework == "spring" for s in subscribers)

    def test_spring_transactional_event_listener(self, tmp_path: Path):
        """Detect Spring @TransactionalEventListener annotation."""
        code = dedent('''
            @Component
            public class AuditListener {

                @TransactionalEventListener
                public void auditEvent(AuditEvent event) {
                    auditLog.record(event);
                }

                @TransactionalEventListener(phase = TransactionPhase.AFTER_COMMIT)
                public void afterCommit(DataChangedEvent event) {
                    notifyExternalSystem(event);
                }
            }
        ''')
        file = tmp_path / "AuditListener.java"
        file.write_text(code)
        patterns = _scan_java_events(file, code)

        subscribers = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subscribers) == 2


class TestEventSourcingLinker:
    """Tests for the full linker integration."""

    def test_links_publisher_to_subscriber(self, tmp_path: Path):
        """Creates edges from event publishers to subscribers."""
        publisher = tmp_path / "publisher.js"
        publisher.write_text(dedent('''
            emitter.emit('user:created', user);
        '''))

        subscriber = tmp_path / "subscriber.js"
        subscriber.write_text(dedent('''
            emitter.on('user:created', handleUser);
        '''))

        result = link_events(tmp_path)

        assert len(result.symbols) == 2
        publishers = [s for s in result.symbols if (s.meta or {}).get("framework_role") == "event_publisher"]
        subscribers = [s for s in result.symbols if (s.meta or {}).get("framework_role") == "event_subscriber"]
        assert len(publishers) == 1
        assert len(subscribers) == 1

        # Should have event_publishes edge
        assert len(result.edges) == 1
        assert result.edges[0].edge_type == "event_publishes"
        assert result.edges[0].meta["event_name"] == "user:created"
        # Dataflow annotations set by Edge.create's kwargs must persist
        # alongside the linker's own meta (INV-forim). dest_access_mode is
        # not an edge field (ADR-0038), so it must be absent.
        assert result.edges[0].meta["access_mode"] == "write"
        assert result.edges[0].meta.get("dest_access_mode") is None
        assert result.edges[0].meta["channel"] == "user:created"

    def test_typescript_symbol_discovery_language_and_id(self, tmp_path: Path):
        """A synthetic stand-in discovered in a .ts file carries
        discovery_language=typescript and a typescript-prefixed id (INV-tofun).

        Symbol.language stays None (ADR-0031 Class B); the host-language signal
        lives in discovery_language, which feeds the id's first segment.
        """
        (tmp_path / "publisher.ts").write_text("emitter.emit('user:created', user);\n")
        (tmp_path / "subscriber.ts").write_text("emitter.on('user:created', handleUser);\n")

        result = link_events(tmp_path)

        assert result.symbols
        for sym in result.symbols:
            assert sym.language is None
            assert sym.discovery_language == "typescript"
            assert sym.id.split(":")[0] == "typescript"

    def test_cross_language_event_linking(self, tmp_path: Path):
        """Links Python publishers to JavaScript subscribers."""
        py_publisher = tmp_path / "publisher.py"
        py_publisher.write_text(dedent('''
            EventBus.publish('data:updated', data)
        '''))

        js_subscriber = tmp_path / "subscriber.js"
        js_subscriber.write_text(dedent('''
            emitter.on('data:updated', handleData);
        '''))

        result = link_events(tmp_path)

        assert len(result.edges) == 1

    def test_multiple_subscribers_same_event(self, tmp_path: Path):
        """Multiple subscribers for the same event create multiple edges."""
        publisher = tmp_path / "publisher.js"
        publisher.write_text("emitter.emit('event', data);")

        sub1 = tmp_path / "sub1.js"
        sub1.write_text("emitter.on('event', handler1);")

        sub2 = tmp_path / "sub2.js"
        sub2.write_text("emitter.on('event', handler2);")

        result = link_events(tmp_path)

        assert len(result.symbols) == 3  # 1 publisher + 2 subscribers
        assert len(result.edges) == 2  # publisher -> each subscriber

    def test_no_edges_without_matching_events(self, tmp_path: Path):
        """No edges created when event names don't match."""
        publisher = tmp_path / "publisher.js"
        publisher.write_text("emitter.emit('eventA', data);")

        subscriber = tmp_path / "subscriber.js"
        subscriber.write_text("emitter.on('eventB', handler);")

        result = link_events(tmp_path)

        assert len(result.symbols) == 2
        assert len(result.edges) == 0  # No match

    def test_case_insensitive_event_matching(self, tmp_path: Path):
        """Event matching is case-insensitive."""
        publisher = tmp_path / "publisher.js"
        publisher.write_text("emitter.emit('UserCreated', data);")

        subscriber = tmp_path / "subscriber.js"
        subscriber.write_text("emitter.on('usercreated', handler);")

        result = link_events(tmp_path)

        # Should match despite case difference
        assert len(result.edges) == 1

    def test_analysis_run_metadata(self, tmp_path: Path):
        """Analysis run includes proper metadata."""
        file = tmp_path / "events.js"
        file.write_text("emitter.emit('test', data);")

        result = link_events(tmp_path)

        assert result.run is not None
        assert result.run.pass_id == "event-sourcing-linker"
        assert result.run.files_analyzed >= 1
        assert result.run.duration_ms >= 0

    def test_symbol_metadata(self, tmp_path: Path):
        """Event symbols have proper metadata."""
        file = tmp_path / "events.py"
        file.write_text("EventBus.publish('user:created', data)")

        result = link_events(tmp_path)

        assert len(result.symbols) == 1
        symbol = result.symbols[0]
        assert symbol.kind == "function"
        assert (symbol.meta or {}).get("framework_role") == "event_publisher"
        assert symbol.meta["event_name"] == "user:created"
        assert symbol.meta["framework"] == "event_bus"
        # stable_id uses the canonical ``hgstableid<N>:<16hex>`` shape from
        # ``make_protocol_stable_id`` (INV-hunup). The event_name stays
        # addressable via ``meta["event_name"]`` (asserted above) for any
        # downstream consumer that needs the human-readable identity
        # component.
        from hypergumbo_core.analyze.base import make_protocol_stable_id
        assert symbol.stable_id == make_protocol_stable_id(
            "event_sourcing", "event_bus", "publish", "user:created"
        )
        assert symbol.stable_id.startswith(STABLE_ID_PREFIX)

    def test_django_signal_linking(self, tmp_path: Path):
        """Links Django signal publishers to receivers."""
        publisher = tmp_path / "signals.py"
        publisher.write_text(dedent('''
            post_save.send(sender=User, instance=user)
        '''))

        receiver = tmp_path / "handlers.py"
        receiver.write_text(dedent('''
            @receiver(post_save)
            def handle_post_save(sender, **kwargs):
                pass
        '''))

        result = link_events(tmp_path)

        assert len(result.symbols) == 2
        assert len(result.edges) == 1
        assert result.edges[0].meta["publisher_framework"] == "django"
        assert result.edges[0].meta["subscriber_framework"] == "django"

    def test_empty_directory(self, tmp_path: Path):
        """Handles empty directory gracefully."""
        result = link_events(tmp_path)

        assert result.symbols == []
        assert result.edges == []
        assert result.run is not None


class TestVariableEventPatterns:
    """Tests for variable event name detection."""

    def test_js_emit_with_variable(self, tmp_path: Path):
        """emitter.emit(EVENT_NAME) resolves a same-file string constant (WI-misod)."""
        code = dedent('''
            const EVENT_NAME = 'user:created';
            emitter.emit(EVENT_NAME, data);
        ''')
        file = tmp_path / "events.js"
        file.write_text(code)
        patterns = _scan_javascript_events(file, code)

        publishers = [p for p in patterns if p.pattern_type == "publish"]
        assert len(publishers) == 1
        assert publishers[0].event_name == "user:created"
        assert publishers[0].event_type == "constant"
        assert publishers[0].event_identifier == "EVENT_NAME"

    def test_js_emit_with_literal(self, tmp_path: Path):
        """Verifies literal event names have event_type='literal'."""
        code = dedent('''
            emitter.emit('user:created', data);
        ''')
        file = tmp_path / "events.js"
        file.write_text(code)
        patterns = _scan_javascript_events(file, code)

        publishers = [p for p in patterns if p.pattern_type == "publish"]
        assert len(publishers) == 1
        assert publishers[0].event_name == "user:created"
        assert publishers[0].event_type == "literal"

    def test_js_on_with_variable(self, tmp_path: Path):
        """Detects emitter.on(EVENT_NAME, handler) with variable event."""
        code = dedent('''
            const EVENT = 'user:created';
            emitter.on(EVENT, handleUser);
        ''')
        file = tmp_path / "handlers.js"
        file.write_text(code)
        patterns = _scan_javascript_events(file, code)

        subscribers = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subscribers) == 1
        assert subscribers[0].event_name == "user:created"
        assert subscribers[0].event_type == "constant"
        assert subscribers[0].event_identifier == "EVENT"

    def test_js_add_event_listener_with_variable(self, tmp_path: Path):
        """Detects addEventListener(EVENT, handler) with variable event."""
        code = dedent('''
            const CLICK = 'click';
            button.addEventListener(CLICK, handleClick);
        ''')
        file = tmp_path / "dom.js"
        file.write_text(code)
        patterns = _scan_javascript_events(file, code)

        subscribers = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subscribers) == 1
        assert subscribers[0].event_name == "click"
        assert subscribers[0].event_type == "constant"
        assert subscribers[0].event_identifier == "CLICK"

    def test_js_dotted_variable(self, tmp_path: Path):
        """Detects emitter.emit(events.USER_CREATED) with dotted variable."""
        code = dedent('''
            emitter.emit(events.USER_CREATED, data);
        ''')
        file = tmp_path / "events.js"
        file.write_text(code)
        patterns = _scan_javascript_events(file, code)

        publishers = [p for p in patterns if p.pattern_type == "publish"]
        assert len(publishers) == 1
        assert publishers[0].event_name == "events.USER_CREATED"
        assert publishers[0].event_type == "unresolved"
        assert publishers[0].event_identifier == "events.USER_CREATED"
        assert publishers[0].known_name is None

    def test_python_event_bus_with_variable(self, tmp_path: Path):
        """Detects EventBus.publish(EVENT_NAME) with variable event."""
        code = dedent('''
            EVENT_NAME = 'user:created'
            EventBus.publish(EVENT_NAME, data)
        ''')
        file = tmp_path / "publisher.py"
        file.write_text(code)
        patterns = _scan_python_events(file, code)

        publishers = [p for p in patterns if p.pattern_type == "publish"]
        assert len(publishers) == 1
        assert publishers[0].event_name == "user:created"
        assert publishers[0].event_type == "constant"
        assert publishers[0].event_identifier == "EVENT_NAME"

    def test_python_event_bus_with_literal(self, tmp_path: Path):
        """Verifies literal event names have event_type='literal'."""
        code = dedent('''
            EventBus.publish('user:created', data)
        ''')
        file = tmp_path / "publisher.py"
        file.write_text(code)
        patterns = _scan_python_events(file, code)

        publishers = [p for p in patterns if p.pattern_type == "publish"]
        assert len(publishers) == 1
        assert publishers[0].event_name == "user:created"
        assert publishers[0].event_type == "literal"

    def test_python_subscribe_with_variable(self, tmp_path: Path):
        """Detects EventBus.subscribe(EVENT) with variable event."""
        code = dedent('''
            EventBus.subscribe(USER_CREATED, handler)
        ''')
        file = tmp_path / "subscriber.py"
        file.write_text(code)
        patterns = _scan_python_events(file, code)

        subscribers = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subscribers) == 1
        assert subscribers[0].event_name == "USER_CREATED"
        assert subscribers[0].event_type == "unresolved"

    def test_python_decorator_with_variable(self, tmp_path: Path):
        """Detects @on_event(EVENT) with variable event."""
        code = dedent('''
            @on_event(USER_CREATED)
            def handle(event):
                pass
        ''')
        file = tmp_path / "handlers.py"
        file.write_text(code)
        patterns = _scan_python_events(file, code)

        subscribers = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subscribers) == 1
        assert subscribers[0].event_name == "USER_CREATED"
        assert subscribers[0].event_type == "unresolved"

    def test_django_signals_always_variable(self, tmp_path: Path):
        """Django signals use identifiers, so always event_type='variable'."""
        code = dedent('''
            post_save.send(sender=User)
        ''')
        file = tmp_path / "signals.py"
        file.write_text(code)
        patterns = _scan_python_events(file, code)

        publishers = [p for p in patterns if p.pattern_type == "publish"]
        assert len(publishers) == 1
        assert publishers[0].event_name == "post_save"
        assert publishers[0].event_type == "variable"
        assert publishers[0].event_identifier == "post_save"
        # A signal object's identifier IS its identity: a known name.
        assert publishers[0].known_name == "post_save"

    def test_symbol_includes_event_type(self, tmp_path: Path):
        """Verifies event_type is included in symbol meta."""
        file = tmp_path / "events.js"
        file.write_text("emitter.emit(EVENT_NAME, data);")

        result = link_events(tmp_path)

        assert len(result.symbols) == 1
        assert result.symbols[0].meta["event_type"] == "unresolved"
        assert result.symbols[0].meta["event_name"] is None
        assert result.symbols[0].meta["event_identifier"] == "EVENT_NAME"

    def test_edge_includes_event_type(self, tmp_path: Path):
        """Verifies event types are included in edge meta."""
        pub = tmp_path / "publisher.js"
        pub.write_text("emitter.emit(EVENT, data);")

        sub = tmp_path / "subscriber.js"
        sub.write_text("emitter.on(EVENT, handler);")

        result = link_events(tmp_path)

        assert len(result.edges) == 1
        assert result.edges[0].meta["publisher_event_type"] == "unresolved"
        assert result.edges[0].meta["subscriber_event_type"] == "unresolved"
        assert result.edges[0].meta["event_name"] is None
        assert result.edges[0].meta["event_identifier"] == "EVENT"
        assert "channel" not in result.edges[0].meta
        assert result.edges[0].confidence == 0.65

    def test_literal_event_higher_confidence(self, tmp_path: Path):
        """Verifies literal events have higher confidence than variables."""
        pub = tmp_path / "publisher.js"
        pub.write_text("emitter.emit('user:created', data);")

        sub = tmp_path / "subscriber.js"
        sub.write_text("emitter.on('user:created', handler);")

        result = link_events(tmp_path)

        assert len(result.edges) == 1
        assert result.edges[0].meta["publisher_event_type"] == "literal"
        assert result.edges[0].meta["subscriber_event_type"] == "literal"
        assert result.edges[0].confidence == 0.85

    def test_identifier_text_does_not_join_an_equal_string(self, tmp_path: Path):
        """An unresolved identifier MYEVENT is not the event 'myevent' (WI-misod).

        The identifier's text must not be case-folded and joined to the
        literal as an identifier match.
        """
        pub = tmp_path / "publisher.js"
        pub.write_text("emitter.emit('myevent', data);")

        sub = tmp_path / "subscriber.js"
        sub.write_text("emitter.on(MYEVENT, handler);")

        result = link_events(tmp_path)

        assert result.edges == []

    def test_constant_joins_its_value_not_its_name(self, tmp_path: Path):
        """emit(CREATED) with CREATED = 'user:created' joins on('user:created'),
        not on('created') -- the constant's value, not its name (WI-misod)."""
        (tmp_path / "pub.js").write_text(
            "const CREATED = 'user:created';\nemitter.emit(CREATED, data);\n"
        )
        (tmp_path / "sub.js").write_text(
            "emitter.on('user:created', a);\nemitter.on('created', b);\n"
        )

        result = link_events(tmp_path)

        assert len(result.edges) == 1
        edge = result.edges[0]
        # The id's name slot folds ':' to '.'; the edge names the event.
        assert edge.dst.endswith("sub.js:1-1:event_subscriber.user.created:function")
        assert edge.meta["event_name"] == "user:created"
        assert edge.meta["publisher_event_type"] == "constant"
        assert edge.confidence == 0.85

    def test_signal_identity_join_keeps_its_name(self, tmp_path: Path):
        """Django signals (identity = identifier) still join each other, and the
        edge asserts the signal name; they never join an equal string."""
        (tmp_path / "signals.py").write_text(
            "post_save.send(sender=User)\n"
            "post_save.connect(handler)\n"
            "EventBus.subscribe('post_save', other)\n"
        )

        result = link_events(tmp_path)

        assert len(result.edges) == 1
        edge = result.edges[0]
        assert edge.dst.endswith("signals.py:2-2:event_subscriber.post_save:function")
        assert edge.meta["event_name"] == "post_save"
        assert edge.meta["channel"] == "post_save"
        assert edge.confidence == 0.65

    def test_same_line_publishers_keep_their_own_symbols(self, tmp_path: Path):
        """Two publishers on one line each source their own edge."""
        (tmp_path / "pub.js").write_text("a.emit('x'); b.emit('y');\n")
        (tmp_path / "sub.js").write_text("a.on('x', f);\nb.on('y', g);\n")

        result = link_events(tmp_path)

        pairs = sorted((e.src.split(":")[-2], e.dst.split(":")[-2]) for e in result.edges)
        assert pairs == [
            ("event_publisher.x", "event_subscriber.x"),
            ("event_publisher.y", "event_subscriber.y"),
        ]


class TestEventSymbolFormat:
    """Tests for event symbol ID format.

    Event symbol IDs must follow the standard format:
      {language}:{path}:{start}-{end}:{name}:{kind}

    The first segment must be a language, never a file path (a malformed id
    looks like 'web_src/js/utils/dom.js::event_publisher::42' where
    'javascript:web_src/js/utils/dom.js:42-42:user_created:function' is
    expected). The kind-slot is "function" per ADR-0036 Ruling 2; the role is
    on meta.framework_role.
    """

    def test_event_publisher_id_format(self, tmp_path: Path):
        """Publisher symbol ID uses language prefix, not file path."""
        pattern = EventPattern(
            file_path=str(tmp_path / "events.js"),
            line=42,
            event_name="user_created",
            pattern_type="publish",
            framework="EventEmitter",
            language="javascript",
            event_type="literal",
        )
        sym = _create_event_symbol(pattern, tmp_path)

        # ID must start with language, not file path
        assert sym.id.startswith("javascript:"), (
            f"Event symbol ID '{sym.id}' uses file path as prefix instead of "
            f"language. Expected format: javascript:events.js:42-42:user_created:function"
        )
        # ADR-0036 Ruling 2: the id kind-slot is the node's own kind
        # ("function"); the role lives on meta.framework_role, not the id-slot.
        assert sym.id.rsplit(":", 1)[-1] == "function"
        assert sym.meta["framework_role"] == "event_publisher"

    def test_event_subscriber_id_format(self, tmp_path: Path):
        """Subscriber symbol ID uses language prefix."""
        pattern = EventPattern(
            file_path=str(tmp_path / "handlers.py"),
            line=10,
            event_name="order_completed",
            pattern_type="subscribe",
            framework="signals",
            language="python",
            event_type="literal",
        )
        sym = _create_event_symbol(pattern, tmp_path)

        assert sym.id.startswith("python:"), (
            f"Event symbol ID '{sym.id}' should start with 'python:'"
        )
        # ADR-0036 Ruling 2: kind-slot is "function"; role on meta.framework_role.
        assert sym.id.rsplit(":", 1)[-1] == "function"
        assert sym.meta["framework_role"] == "event_subscriber"

    def test_event_name_with_a_colon_parses_back_into_five_slots(
        self, tmp_path: Path,
    ):
        """An event string such as ``'mouse:up'`` is the symbol's NAME; the
        ``:`` it holds is folded in the id's name slot, so the id parses back
        into language, path, span, name and kind (fabric.js on pretix)."""
        (tmp_path / "canvas.js").write_text(
            "canvas.on('mouse:up', handler);\n"
            "emitter.emit('user:created', data);\n"
        )

        result = link_events(tmp_path)

        by_name = {s.name: s for s in result.symbols}
        assert set(by_name) == {
            "event_subscriber:mouse:up", "event_publisher:user:created",
        }
        assert _check_id_format(result.symbols) == []
        for name, line in (
            ("event_subscriber:mouse:up", 1), ("event_publisher:user:created", 2),
        ):
            sym = by_name[name]
            assert sym.id == make_symbol_id(
                "javascript", "canvas.js", line, line, name, "function",
            )
            assert sym.id.split(":") == [
                "javascript", "canvas.js", f"{line}-{line}",
                name.replace(":", "."), "function",
            ]

    def test_link_events_produces_valid_symbol_ids(self, tmp_path: Path):
        """End-to-end: linked event symbols have valid IDs."""
        pub = tmp_path / "publisher.js"
        pub.write_text("emitter.emit('order:created', data);")

        sub = tmp_path / "subscriber.js"
        sub.write_text("emitter.on('order:created', handler);")

        result = link_events(tmp_path)

        for sym in result.symbols:
            # Must start with a language prefix, not a file path
            assert ":" in sym.id
            prefix = sym.id.split(":")[0]
            assert prefix in ("javascript", "python", "java"), (
                f"Symbol ID '{sym.id}' has unexpected prefix '{prefix}'. "
                f"Expected a language identifier."
            )


class TestJavaEventPipeline:
    """Tests for Java events through the full link_events pipeline."""

    def test_java_events_through_pipeline(self, tmp_path: Path):
        """Java Spring ApplicationEventPublisher goes through full pipeline."""
        pub = tmp_path / "EventService.java"
        pub.write_text(
            'eventPublisher.publishEvent(new UserCreatedEvent(this));'
        )

        sub = tmp_path / "EventListener.java"
        sub.write_text(
            '@EventListener\npublic void handle(UserCreatedEvent event) {}'
        )

        result = link_events(tmp_path)

        # Both publisher and subscriber symbols should have java: prefix
        for sym in result.symbols:
            assert sym.id.startswith("java:"), (
                f"Java event symbol '{sym.id}' should start with 'java:'"
            )
            # ADR-0031: Class B synthetic stand-ins carry language=None;
            # discovery_language carries the host.
            assert sym.language is None
            assert sym.discovery_language == "java"
            assert sym.protocol_origin == "event_sourcing"


class TestEventSourcingLinkerRegistry:
    """Tests for the registry-based event_sourcing_linker wrapper."""

    def test_registry_wrapper(self, tmp_path: Path):
        """event_sourcing_linker() returns LinkerResult with valid data."""
        pub = tmp_path / "publisher.js"
        pub.write_text("emitter.emit('test:event', data);")

        sub = tmp_path / "subscriber.js"
        sub.write_text("emitter.on('test:event', handler);")

        ctx = LinkerContext(
            repo_root=tmp_path,
            symbols=[],
            edges=[],
        )
        result = event_sourcing_linker(ctx)

        assert len(result.symbols) >= 2
        assert len(result.edges) >= 1
        assert result.run is not None


class TestFindSourceFiles:
    """Tests for _find_source_files minified file filtering."""

    def test_skips_minified_js(self, tmp_path: Path):
        """Minified .min.js files are excluded from scanning."""
        normal = tmp_path / "app.js"
        normal.write_text("emitter.emit('start');")
        minified = tmp_path / "d3.v4.min.js"
        minified.write_text("emitter.emit('start');")

        found = [p.name for p in _find_source_files(tmp_path)]
        assert "app.js" in found
        assert "d3.v4.min.js" not in found

    def test_skips_minified_ts(self, tmp_path: Path):
        """Minified .min.ts files are excluded from scanning."""
        normal = tmp_path / "app.ts"
        normal.write_text("emitter.emit('start');")
        minified = tmp_path / "vendor.min.ts"
        minified.write_text("emitter.emit('start');")

        found = [p.name for p in _find_source_files(tmp_path)]
        assert "app.ts" in found
        assert "vendor.min.ts" not in found

    def test_keeps_non_minified(self, tmp_path: Path):
        """Files with 'min' in the name but not as .min suffix are kept."""
        admin = tmp_path / "admin.js"
        admin.write_text("emitter.emit('start');")
        minimum = tmp_path / "minimum.ts"
        minimum.write_text("emitter.emit('start');")

        found = [p.name for p in _find_source_files(tmp_path)]
        assert "admin.js" in found
        assert "minimum.ts" in found

    def test_skips_test_files(self, tmp_path: Path):
        """Test files are excluded from scanning.

        Hardhat/Chai test assertions like `expect(...).to.emit()` match the
        JS_EMIT_PATTERN regex and would mint orphan event_publisher nodes.
        Test files are skipped because event patterns in tests are
        assertions, not real event wiring.
        """
        # Source file — should be included
        src = tmp_path / "events.js"
        src.write_text("emitter.emit('start');")

        # Test files — should be excluded
        test_dir = tmp_path / "test"
        test_dir.mkdir()
        test_file = test_dir / "events.test.js"
        test_file.write_text("emitter.emit('start');")
        spec_file = tmp_path / "events.spec.ts"
        spec_file.write_text("emitter.emit('start');")
        test_prefix = tmp_path / "test_events.py"
        test_prefix.write_text("EventBus.publish('start', data)")

        found = [str(p) for p in _find_source_files(tmp_path)]
        found_names = [Path(p).name for p in found]

        assert "events.js" in found_names
        assert "events.test.js" not in found_names
        assert "events.spec.ts" not in found_names
        assert "test_events.py" not in found_names

    def test_link_events_excludes_test_files(self, tmp_path: Path):
        """link_events produces no symbols from test files.

        End-to-end test: even if test files contain event patterns,
        they should not generate event_publisher/event_subscriber symbols.
        """
        # Real source
        src = tmp_path / "emitter.js"
        src.write_text("emitter.emit('transfer', data);")

        # Test file with Hardhat-style assertion
        test_dir = tmp_path / "test"
        test_dir.mkdir()
        test_file = test_dir / "emitter.test.js"
        test_file.write_text(
            "await expect(tx).to.emit(contract, 'Transfer');\n"
            "this.mock.emit('Transfer', from, to, amount);\n"
        )

        result = link_events(tmp_path)

        # Only the source file's symbol should exist
        assert len(result.symbols) == 1
        assert result.symbols[0].kind == "function"
        assert (result.symbols[0].meta or {}).get("framework_role") == "event_publisher"
        # The symbol should be from the source file, not the test dir
        assert Path(result.symbols[0].path).name == "emitter.js"


class TestEventSubscriberToMethodEdges:
    """Tests asserting that subscriber→enclosing-method edges are NOT
    emitted (audit-findings 0001; WI-vasik-jofiv).

    An ``event_subscribes`` edge from subscriber → enclosing method would
    express structural containment under a name suggesting pub-sub
    semantics, so it is DEPRECATE-NO-FOLD (audit-findings 0001). The
    subscriber-is-enclosed-by-method information is recoverable from
    Symbol.span (the subscriber's span fits inside the method's span), so
    the edge would be a denormalization no downstream consumer needs.
    Same verdict pattern as message_receive (audit-findings 0002).

    These tests pin that no event_subscribes edge is emitted, regardless
    of input shape.
    """

    def test_no_event_subscribes_edge_emitted_with_enclosing_method(
        self, tmp_path: Path
    ) -> None:
        """Even with enclosing method present, no event_subscribes edge."""
        # Create JS files with emit and on patterns
        pub_file = tmp_path / "emitter.js"
        pub_file.write_text("this.emit('data:ready', payload);")

        sub_file = tmp_path / "handler.js"
        sub_file.write_text("emitter.on('data:ready', this.handleData);")

        # Create enclosing method symbol that contains the subscriber
        handler_method = Symbol(
            id="javascript:handler.js:1-1:Controller.setup:method",
            name="Controller.setup",
            kind="method",
            language="javascript",
            path=str(sub_file),
            span=Span(start_line=1, end_line=1, start_col=0, end_col=50),
        )

        ctx = LinkerContext(
            symbols=[handler_method],
            edges=[],
            repo_root=tmp_path,
        )

        result = event_sourcing_linker(ctx)

        # event_publishes edges still emitted (publisher → subscriber)
        pub_edges = [e for e in result.edges if e.edge_type == "event_publishes"]
        assert len(pub_edges) == 1

        # event_subscribes edges are NOT emitted (WI-vasik-jofiv).
        sub_edges = [e for e in result.edges if e.edge_type == "event_subscribes"]
        assert sub_edges == []

    def test_no_subscribes_edge_when_no_subscribers(
        self, tmp_path: Path
    ) -> None:
        """No event_subscribes edges when there are only publishers."""
        pub_file = tmp_path / "emitter.js"
        pub_file.write_text("this.emit('data:ready', payload);")

        ctx = LinkerContext(
            symbols=[],
            edges=[],
            repo_root=tmp_path,
        )

        result = event_sourcing_linker(ctx)

        # Should have publisher symbol but no subscriber symbols
        pub_syms = [s for s in result.symbols if (s.meta or {}).get("framework_role") == "event_publisher"]
        sub_syms = [s for s in result.symbols if (s.meta or {}).get("framework_role") == "event_subscriber"]
        assert len(pub_syms) >= 1
        assert len(sub_syms) == 0

        # No event_subscribes edges
        sub_edges = [e for e in result.edges if e.edge_type == "event_subscribes"]
        assert len(sub_edges) == 0

    def test_no_subscribes_edge_when_no_enclosing_method(
        self, tmp_path: Path
    ) -> None:
        """No event_subscribes edge when subscriber has no enclosing method."""
        sub_file = tmp_path / "standalone.js"
        sub_file.write_text("emitter.on('data:ready', handleData);")

        # No method symbols covering this line
        ctx = LinkerContext(
            symbols=[],
            edges=[],
            repo_root=tmp_path,
        )

        result = event_sourcing_linker(ctx)

        sub_edges = [e for e in result.edges if e.edge_type == "event_subscribes"]
        assert len(sub_edges) == 0

    def test_no_event_subscribes_edge_with_relative_context_paths(
        self, tmp_path: Path
    ) -> None:
        """No event_subscribes edge regardless of context-symbol path
        format.

        A context symbol with a relative path (as the CLI pipeline
        normalizes) against the linker's absolute scan paths drives the
        tombstone's suffix-matching path fallback, which bridges the
        absolute-vs-relative mismatch; no event_subscribes edge is emitted
        at the end.
        """
        pub_file = tmp_path / "emitter.js"
        pub_file.write_text("this.emit('data:ready', payload);")

        sub_file = tmp_path / "handler.js"
        sub_file.write_text("emitter.on('data:ready', this.handleData);")

        # Context symbol with RELATIVE path (as the CLI pipeline normalizes)
        handler_method = Symbol(
            id="javascript:handler.js:1-1:Controller.setup:method",
            name="Controller.setup",
            kind="method",
            language="javascript",
            path="handler.js",  # relative, not absolute
            span=Span(start_line=1, end_line=1, start_col=0, end_col=50),
        )

        ctx = LinkerContext(
            symbols=[handler_method],
            edges=[],
            repo_root=tmp_path,
        )

        result = event_sourcing_linker(ctx)

        sub_edges = [e for e in result.edges if e.edge_type == "event_subscribes"]
        assert sub_edges == []


class TestJavaCustomEventBusPatterns:
    """Tests for custom Java event bus patterns beyond Spring.

    Covers Guava EventBus, generic fire/dispatch/register patterns,
    and @Subscribe annotations.
    """

    def test_guava_eventbus_post(self, tmp_path: Path):
        """Detect Guava EventBus.post() pattern."""
        f = tmp_path / "Publisher.java"
        f.write_text(dedent("""\
            public class Publisher {
                private EventBus eventBus;
                public void publish() {
                    eventBus.post(new UserCreatedEvent());
                }
            }
        """))
        patterns = _scan_java_events(f, f.read_text())
        pubs = [p for p in patterns if p.pattern_type == "publish"]
        assert len(pubs) >= 1
        assert any(p.framework == "event_bus" for p in pubs)

    def test_guava_subscribe_annotation(self, tmp_path: Path):
        """Detect @Subscribe annotation (Guava EventBus)."""
        f = tmp_path / "Handler.java"
        f.write_text(dedent("""\
            public class Handler {
                @Subscribe
                public void onUserCreated(UserCreatedEvent event) {
                    // handle it
                }
            }
        """))
        patterns = _scan_java_events(f, f.read_text())
        subs = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subs) >= 1
        assert any(p.framework == "event_bus" for p in subs)

    def test_generic_java_fire_dispatch(self, tmp_path: Path):
        """Detect generic fire()/dispatch() event publishing patterns."""
        f = tmp_path / "Notifier.java"
        f.write_text(dedent("""\
            public class Notifier {
                public void notify() {
                    eventManager.fire("user.created", payload);
                    dispatcher.dispatch("order.completed", data);
                }
            }
        """))
        patterns = _scan_java_events(f, f.read_text())
        pubs = [p for p in patterns if p.pattern_type == "publish"]
        assert len(pubs) >= 2

    def test_generic_java_register_listener(self, tmp_path: Path):
        """Detect generic register()/addListener() subscriber patterns."""
        f = tmp_path / "Setup.java"
        f.write_text(dedent("""\
            public class Setup {
                public void init() {
                    eventManager.register("user.created", handler);
                    bus.addListener("order.completed", listener);
                }
            }
        """))
        patterns = _scan_java_events(f, f.read_text())
        subs = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subs) >= 2


class TestGoEventPatterns:
    """Tests for Go channel-based and event bus patterns."""

    def test_go_channel_send(self, tmp_path: Path):
        """Detect Go channel send operator as event publish."""
        f = tmp_path / "publisher.go"
        f.write_text(dedent("""\
            package events

            func publish(ch chan Event) {
                ch <- Event{Type: "user.created"}
            }
        """))
        patterns = _scan_go_events(f, f.read_text())
        pubs = [p for p in patterns if p.pattern_type == "publish"]
        assert len(pubs) >= 1
        assert pubs[0].language == "go"

    def test_go_channel_receive(self, tmp_path: Path):
        """Detect Go channel receive as event subscribe."""
        f = tmp_path / "subscriber.go"
        f.write_text(dedent("""\
            package events

            func listen(ch chan Event) {
                event := <-ch
                handle(event)
            }
        """))
        patterns = _scan_go_events(f, f.read_text())
        subs = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subs) >= 1
        assert subs[0].language == "go"

    def test_go_select_channel_receive(self, tmp_path: Path):
        """Detect channel receives inside select statements."""
        f = tmp_path / "listener.go"
        f.write_text(dedent("""\
            package events

            func listen(events chan Event, done chan struct{}) {
                for {
                    select {
                    case evt := <-events:
                        handle(evt)
                    case <-done:
                        return
                    }
                }
            }
        """))
        patterns = _scan_go_events(f, f.read_text())
        subs = [p for p in patterns if p.pattern_type == "subscribe"]
        # Should detect at least the events channel receive
        assert len(subs) >= 1

    def test_go_event_bus_emit(self, tmp_path: Path):
        """Detect Go event bus Publish/Emit method calls."""
        f = tmp_path / "bus.go"
        f.write_text(dedent("""\
            package events

            func notify(bus *EventBus) {
                bus.Publish("user.created", payload)
                bus.Emit("order.completed", data)
            }
        """))
        patterns = _scan_go_events(f, f.read_text())
        pubs = [p for p in patterns if p.pattern_type == "publish"]
        assert len(pubs) >= 2

    def test_go_event_bus_subscribe(self, tmp_path: Path):
        """Detect Go event bus Subscribe/On method calls."""
        f = tmp_path / "sub.go"
        f.write_text(dedent("""\
            package events

            func setup(bus *EventBus) {
                bus.Subscribe("user.created", handler)
                bus.On("order.completed", listener)
            }
        """))
        patterns = _scan_go_events(f, f.read_text())
        subs = [p for p in patterns if p.pattern_type == "subscribe"]
        assert len(subs) >= 2

    def test_go_files_scanned(self, tmp_path: Path):
        """Go files (.go) are included in source file scanning."""
        (tmp_path / "main.go").write_text("package main")
        (tmp_path / "util.py").write_text("# python")
        files = list(_find_source_files(tmp_path))
        go_files = [f for f in files if f.suffix == ".go"]
        assert len(go_files) == 1


class TestGoEventPipeline:
    """End-to-end Go event linking tests."""

    def test_go_event_bus_link(self, tmp_path: Path):
        """Go event bus publisher and subscriber are linked."""
        pub = tmp_path / "pub.go"
        pub.write_text(dedent("""\
            package events

            func publish(bus *EventBus) {
                bus.Publish("user.created", data)
            }
        """))
        sub = tmp_path / "sub.go"
        sub.write_text(dedent("""\
            package events

            func subscribe(bus *EventBus) {
                bus.Subscribe("user.created", handler)
            }
        """))
        result = link_events(tmp_path)
        assert len(result.edges) >= 1
        pub_edges = [e for e in result.edges if e.edge_type == "event_publishes"]
        assert len(pub_edges) >= 1


class TestStandInNameSlotIsTheName:
    """WI-supar / ADR-0036 Ruling 1: the stand-in's name carries its role,
    ``event_publisher:<event>``, and the id's name slot is that name
    sanitized. With the bare event in the slot, a one-line function the
    analyzer declared under the event's name on that line had the stand-in's
    id."""

    def test_a_one_line_function_named_like_the_event_keeps_its_own_id(self, tmp_path: Path):
        from hypergumbo_core.spec_validator import compute_name_slot_stats

        (tmp_path / "pub.js").write_text(
            "const bus = makeBus();\nfunction save() { bus.emit('save', 1); }\n"
        )
        (tmp_path / "sub.js").write_text("bus.on('save', (x) => x);\n")
        declared = make_symbol_id("javascript", "pub.js", 2, 2, "save", "function")

        result = link_events(tmp_path)

        # Reach: the publisher stand-in sits on the declared function's line.
        (pub,) = [s for s in result.symbols if s.meta["framework_role"] == "event_publisher"]
        assert (pub.path.endswith("pub.js"), pub.span.start_line) == (True, 2)
        assert pub.name == "event_publisher:save"
        assert pub.meta["event_name"] == "save"
        assert pub.id != declared and pub.id.endswith(":2-2:event_publisher.save:function")
        assert compute_name_slot_stats(result.symbols)["mismatched"] == 0
        assert [e.src for e in result.edges] == [pub.id]

    def test_an_emit_and_a_listen_of_one_event_on_one_line_are_two_ids(self, tmp_path: Path):
        """Control on the other collision the role resolves."""
        (tmp_path / "relay.js").write_text("bus.on('ping', () => bus.emit('ping', 1));\n")
        (tmp_path / "a.js").write_text("bus.emit('ping', 2);\n")
        (tmp_path / "b.js").write_text("bus.on('ping', f);\n")

        result = link_events(tmp_path)

        relay = [s for s in result.symbols if s.path.endswith("relay.js")]
        assert sorted(s.name for s in relay) == ["event_publisher:ping", "event_subscriber:ping"]
        assert len({s.id for s in result.symbols}) == len(result.symbols)
