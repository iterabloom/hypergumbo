<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Linkers

Linkers are Tier 2 passes that recover edges the language analyzers could not see statically. They run automatically during `hypergumbo run` after all analyzers complete, consuming the combined symbol graph and emitting new edges.

## Subcategories

Per [ADR-3aaa §2.4](adr/3aaa-architectural-analysis-and-revision-plan.md) and the extension in [ADR-3bbb: Linker Subcategory Restoration](adr/3bbb-linker-subcategory-restoration.md), every linker falls into one of four subcategories:

- **Protocol** — framework-agnostic pattern matching (URL paths, SQL table names, message topics, event names, developer annotations). Activates regardless of detected frameworks.
- **Bridge** — language-pair-specific FFI or runtime-bridging conventions. Activates when both languages of the pair are present (e.g., JNI activates when Java + C are both detected).
- **Framework** — framework-specific dispatch conventions (DI containers, decorator registries, ORM method dispatch, UI-component composition). Activates when the relevant framework is detected.
- **Infrastructure** — graph-structural utilities that populate skeletal relationships (`contains`, `extends`, `depends_on_manifest`, module-import resolution) for other linkers and downstream queries to consume. Not dispatch recovery.

Prioritisation of linker investment ranks by expected false-positive reduction on the current prospector corpus, not by novelty of language pair.

## Linker Catalogue

| Linker | Subcategory | Description |
|--------|-------------|-------------|
| airflow_framework_dispatch | Framework | Airflow class-based plugin dispatch: subclasses of `BaseOperator` / `BaseHook` / `BaseSensor` / `BaseTrigger` → their framework-called lifecycle methods (`execute`, `poke`, `run`, `on_kill`, …) via `dispatches_to` edges. |
| angular_template | Framework | Angular template bindings (`(click)`, `[x]`, `[(x)]`, `*ngIf`, `{{ }}`, `@if`), in a `templateUrl` file or an inline `template`, → the methods, function fields and getters of the component whose decorator states the template; also its child components by tag, and a child's `@Output()` → the one parent template that hears it. |
| annotation_convention | Protocol | Developer-provided comment directives (`@hg:dispatches`, `@hg:publishes`, `@hg:subscribes`) for cases where pattern-matching alone cannot recover the edge. |
| argparse_dispatch | Framework | Python `argparse` subcommand dispatch: `set_defaults(func=...)` registrations → the handler function the parser dispatches to. |
| beam_behaviour | Bridge | Elixir `@behaviour :erlang_module` (an atom-named behaviour) ↔ the in-repo Erlang module: `implements`, and each Erlang `-callback` `dispatches_to` the Elixir function admitting its arity. |
| build_target | Infrastructure | Build manifest files (`Dockerfile`, `Makefile`, entry scripts) → `main()` function or equivalent entry point. |
| caddy_module_dispatch | Framework | Caddy module structs (identified by the `CaddyModule()` marker method) → their framework-called handler methods via `dispatches_to` edges. |
| cgo | Bridge | Go `C.funcName()` calls via `import "C"` pseudo-package ↔ C/C++ function implementations. |
| cloud_functions | Framework | A function a cloud deployment file declares → the handler it names, via `dispatches_to`: AWS SAM and CloudFormation templates, `serverless.yml`; Python, JavaScript / TypeScript and JVM handlers, looked up by path. Each HTTP event becomes a route, so a client's request reaches the handler, and an SQS send `event_publishes` to the functions the queue starts when the file sets the variable the sender reads. |
| containment | Infrastructure | Class / interface symbols → their member method / getter / setter symbols via `contains` edges. Consumed by slice, method-call-recovery, and other linkers that assume structural containment. |
| controller_routes | Framework | Symbols tagged `concept: controller` (class groupings per framework YAML) → the route-handler method symbols whose spans nest within the controller's span in the same file, via `contains_routes` edges (NestJS, Spring Boot, ASP.NET, Laravel, Symfony, Phoenix, Micronaut, Ktor, Grails, CakePHP). |
| crypto_flow | Protocol | Cryptographic API call sites (WebCrypto in JS/TS, `aes-gcm` in Rust, similar in others) connected by key-material and ciphertext flow. |
| database_query | Protocol | SQL queries embedded in application code (Python, JavaScript, Java) ↔ table definitions in schema files. |
| decorator_dispatch | Framework | Decorator-based registries (`@register_analyzer("go")`, Flask `@app.route`, Click `@command`) → dispatch call sites that iterate the registry. |
| dependency | Infrastructure | Manifest dependency declarations (`Cargo.toml`, `pyproject.toml`, `package.json`) → code imports that consume them. |
| di_resolution | Framework | Interface methods → DI-bound implementation methods via `di_resolves` edges. Supports Guice, Spring `@Bean`, ASP.NET Core DI, NestJS/Angular, InversifyJS, Koin, Python `injector`, Java SPI. Heuristic fallbacks for single-impl and naming conventions. |
| django_orm_dispatch | Framework | Django ORM/admin/form dispatch: subclasses of Django `Model` / `Manager` / `QuerySet` (and form/admin/DRF/Wagtail bases) → their framework-called override methods (`save`, `delete`, `clean`, `get_queryset`, `__str__`, …) via `dispatches_to` edges. |
| _third_party_bases | Framework | Registers `django-third-party-dispatch-linker`: third-party Django/DRF/Wagtail/hierarkey subclasses → framework-called override methods via `dispatches_to` edges. Cascade partner to `django_orm_dispatch`, covering bases that live in third-party packages whose `meta.base_classes` in-tree analysis cannot see. |
| event_sourcing | Protocol | Event publishers (`EventEmitter.emit`, Django signals, Spring `@EventListener`) → subscribers by event name; a subscriber `dispatches_to` its handler when the event's name is specific (`peer-left`, not `data`) and the call names the handler. |
| go_cobra | Framework | Cobra `cobra.Command{Run: handler}` struct-literal dispatch → `RunE`/`PreRunE` handler functions. |
| go_memberlist | Framework | HashiCorp `memberlist.Create(delegate)` call sites → `NodeMeta` / `NotifyJoin` / etc. delegate callback methods. |
| graphql | Framework | `gql` client queries / mutations → GraphQL schema type definitions. |
| graphql_resolver | Framework | Resolver implementations (JS, Python) → GraphQL schema type / field definitions. |
| graphql_sdl | Infrastructure | GraphQL SDL embedded in `gql` tagged template literals → schema type / interface / field symbols, for the two linkers above. Emits no edges. |
| grpc | Framework | Protobuf services, generated stubs, and servicer implementations across languages. Cross-language in use, but framework-specific by protocol. |
| http | Protocol | `fetch()`, `axios`, `requests`, `http.Get`, `RestTemplate`, etc. HTTP client calls → server route handlers via URL pattern matching. Also calls on a client object, known by where it comes from and joined to its base URL: an `axios.create()` instance (imported ones too), `axios({method, url})`, Angular's `HttpClient`, `requests.Session`, `httpx.Client` / `AsyncClient`, `aiohttp.ClientSession`. Not in `.vue` or `.svelte` files, and a Python client only in a file that makes it or declares its type. |
| in_process_client | Framework | A Python test client's request → the handler that answers it, as a direct `calls` edge: `TestClient(app).post("/orders")`, Flask `app.test_client()`, Django and DRF clients, an `httpx` client built with the app, or a pytest fixture that hands one over. Keyed on the receiver's type, never a variable's name; linked only when one endpoint has the method and path. |
| inheritance | Infrastructure | `base_classes` analyzer metadata → `extends` / `implements` edges. Shared across all languages. |
| inherited_calls | Infrastructure | Inheritance-aware call resolution: unresolved `field.method()` / `super().method()` / inherited-method call sites → the ancestor-defined target by walking the class's base chain (Java sites + Ruby `include`/`extend` mixins). |
| ipc | Protocol | Electron `ipcRenderer` / `ipcMain`, Web Workers, `postMessage` patterns. Publisher → handler by channel name. |
| ipdl_actor | Framework | Gecko IPDL: each message of an `.ipdl` protocol → the `Recv` (and, for a constructor, `Alloc`) method of the C++ class implementing the receiving side, via `dispatches_to`; `SendFoo(...)` call sites on the sending side → the message; a message → the `ParamTraits<T>::Read` / `Write` of each parameter type. |
| jackson_dispatch | Framework | Jackson / JavaBean serialization dispatch: classes the Jackson / JAX-B / Spring-binding runtime reflects over → their bean-convention accessors (`getX` / `setX` / `isX`) via `dispatches_to` edges (Java, Kotlin, Scala). |
| jni | Bridge | Java `native` method declarations ↔ C / C++ / Rust JNI function implementations (`Java_ClassName_methodName` naming convention). |
| js_module | Infrastructure | JS / TS `import` path → resolved file. Creates `module_file` symbols and cross-file edge chains. |
| kafka_streams_dispatch | Framework | Kafka Streams topology-builder dispatch: concrete impls of Kafka Streams callback interfaces → the framework-called interface methods via `dispatches_to` edges (Java, Kotlin, Scala). |
| lua_ffi | Bridge | LuaJIT FFI (`ffi.C.funcname`, `ffi.load`) ↔ C function implementations. |
| message_dispatch | Protocol | Typed wire-protocol messages (JS/TS object discriminators, Rust `#[serde(tag)]` enums) — senders ↔ handlers by message-type name. |
| message_queue | Protocol | Kafka, RabbitMQ, SQS, Redis Pub/Sub, MQTT (paho-mqtt, MQTT.js, boto3 `iot-data`, PubSubClient) — publishers ↔ subscribers by topic / queue name, for MQTT by topic filter (`+`, `#`); a subscriber `dispatches_to` the function that reads or handles its messages, where the call names it. |
| method_call_recovery | Protocol | Recovers `Class().method()` chained-call edges at the IR level. Language-agnostic post-analysis rewrite consuming the `unresolved-call` convention emitted by JS/TS, Java, Kotlin, Python, and Go analyzers. |
| middleware_chain | Framework | Consecutive middleware symbols in the same file, ordered by source line. Works with 58+ middleware-concept-tagged framework patterns (Flask, Django, FastAPI, Go, Rails, etc.). |
| napi | Bridge | JavaScript / TypeScript calls ↔ C / C++ addon functions registered via Node-API or node-addon-api. |
| openapi | Framework | OpenAPI / Swagger spec files → route handlers in the same application code via operationId / path matching. |
| orm | Framework | ORM query patterns (Django, Flask-SQLAlchemy, ActiveRecord) → `Model` symbols via `model_reference` edges. |
| otp | Framework | Elixir / Erlang `GenServer.call` / `GenServer.cast` call sites → `handle_call` / `handle_cast` handler functions. |
| phoenix_ipc | Framework | Phoenix Channels (`broadcast!`, `push`, `handle_in`) and LiveView event dispatch in Elixir. |
| pyffi | Bridge | Python `ctypes` / `cffi` calls, PyO3 bindings ↔ C / C++ / Rust function implementations. |
| react_component | Framework | JSX `<ComponentName />` usage → component definitions via `renders_component` edges. |
| receiver_type_dispatch | Infrastructure | Unresolved calls carrying a `receiver_type_hint` → the extension method or UFCS free function whose declared receiver / first-parameter type matches, via a receiver-type-keyed index. |
| route_handler | Framework | Route symbols → handler functions using framework-specific resolution (Rails, Phoenix, Laravel, Express, Django). |
| router_routes | Framework | Symbols tagged `concept: router` (module / combinator / route-table groupings per framework YAML) → the `concept: route` registration symbols whose spans nest within the router's span in the same file, via `registers_routes` edges (Phoenix, http4s, Nuxt/Remix filesystem routes, Yesod `parseRoutes`). |
| ruby_ffi | Bridge | Ruby `FFI.attach_function` / `rb_define_method` C extension registrations ↔ C / C++ function implementations. |
| rust_c_ffi | Bridge | C / C++ calls by bare name ↔ Rust `#[no_mangle]` / `#[export_name]` functions; Rust calls through `extern "C"` declarations ↔ C / C++ definitions with C linkage. |
| rust_trait_dispatch | Framework | Rust trait-impl method dispatch: consumes the analyzer's `implements` edges (one per `impl Trait for Struct`) and emits `dispatches_to` edges from the trait to every concrete method, resolving static (generic-bound) and dynamic (`&dyn Trait`) dispatch targets. |
| single_holder_name | Infrastructure | The last resort of the shared call resolution (ADR-0064): an unresolved call no earlier pass bound → the one method (a call on a receiver) or function (a bare call) of the caller's language that has its name, marked `resolved_by: name`; refused when several declarations hold the name or the call's own facts point elsewhere. Only for files whose analyzer hands over an import table and declares that it screens the names of the language's own library (JavaScript / TypeScript, Rust, Kotlin). |
| site_resolution | Infrastructure | With the scip-typescript backend on: a call the JavaScript / TypeScript analyzer left unresolved → the one in-repository function or method the TypeScript index references at that call's callee token (line and byte column), keeping the analyzer's caller; no name inference. Granted stub demotion (audit 0032). |
| solidity_abi | Bridge | TypeScript / JavaScript contract calls via `ethers.js` / `viem` ↔ Solidity function implementations via ABI function-name matching. |
| subprocess_cli | Protocol | `subprocess.run` / `subprocess.call` / `Popen` invocations (Python) → CLI command entry points (Click, Typer, argparse) in the same repository. |
| swift_objc | Bridge | Swift ↔ Objective-C interop via `@objc` annotations, `NSObject` subclasses, `#selector()`, bridging headers. |
| tauri_ipc | Bridge | TypeScript / JavaScript `invoke()` call sites ↔ Rust functions annotated with `#[tauri::command]`. |
| type_hierarchy | Framework | Interface / abstract-class methods → concrete implementations via `dispatches_to` edges. Polymorphic dispatch resolution. |
| view_template | Framework | Convention-based controller → template rendering across 5 frameworks: Rails (`app/views/<ctrl>/<action>.{erb,haml,...}`), Django (`render(...)` calls + class-based view `template_name`), Phoenix (1.x `lib/<app>_web/templates/...` + 1.7+ co-located `controllers/<ctx>_html/...`), Spring MVC (`@Controller` returning view-name strings; Thymeleaf / FreeMarker / Velocity / JSP), Laravel Blade (`view(...)` / `View::make(...)` → `.blade.php`). Per-framework strategy lives in `linkers/_view_template_core.py`. |
| view_template_django | Framework | Django controller action → view template binding: `render(...)` string args, `TemplateView.template_name` class attributes, and generic-CBV model+suffix defaults → the resolved template file via `renders` edges (re-parses view source with stdlib `ast`). |
| view_template_laravel | Framework | Laravel Blade view-helper → template binding: `view('users.show')` / `View::make('users.show')` dotted view names in controllers under `app/Http/Controllers/` → `resources/views/users/show.blade.php` (re-parses controller source with tree-sitter PHP). |
| view_template_phoenix | Framework | Phoenix controller action → template binding by convention: 1.x `lib/<app_web>/templates/<resource>/<action>.html.<ext>` and 1.7+ co-located `controllers/<resource>_html/<action>.html.heex` (including the parallel `*HTML` helper module). |
| view_template_spring | Framework | Spring MVC view-name → template binding: a `@Controller` mapping method's string return value (and `ModelAndView` view name) → `templates/<name>.{html,ftl,vm}` or `WEB-INF/views/<name>.jsp` (re-parses controller source with tree-sitter Java). |
| vue_component | Infrastructure | Vue `import` paths → `.vue` component files, establishing composition edges. |
| vue_template_method | Framework | Vue template event-handler directives → script methods via `handler_expression` metadata matching within the same file. |
| wasm_bindgen | Bridge | JavaScript / TypeScript imports from a wasm-pack `pkg/` directory ↔ Rust functions annotated with `#[wasm_bindgen]`. |
| webidl_binding | Framework | Gecko WebIDL: each operation, attribute and constructor → the C++ method the generated binding calls (`Foo.open` → `Foo::Open`), on the class `Bindings.conf` names or `mozilla::dom::<Interface>`, via `dispatches_to`. |
| websocket | Protocol | Socket.io, native WebSocket, Django Channels, FastAPI WebSocket — senders ↔ receivers by event name. |
| xpidl_interface | Framework | Gecko XPCOM: each method and attribute of an `.idl` interface → the C++ methods (`GetFoo` / `SetFoo` for an attribute) of every class deriving from it, via `dispatches_to`. |
| yjs_crdt | Framework | Yjs shared-type reactive data flow — writers → observers via `crdt_publishes` edges. |

**Count:** 72 linkers — Protocol 11, Bridge 12, Framework 38, Infrastructure 11. One row is keyed by module rather than linker name: `_third_party_bases` registers `django-third-party-dispatch-linker`.

Subcategory assignments above are the initial baseline per ADR-3bbb Appendix B; borderline cases (e.g., `grpc` is framework-specific in protocol but cross-language in use) are documented in that ADR's appendix and will be refined as the subcategory vocabulary matures.

## Disambiguation-fallback contract (cross-linker)

When a linker resolves a simple name (e.g. `User`) to a structurally
ambiguous target — multiple in-tree classes with that name, two `.proto`
services declaring the same short-name service, a method name colliding
across implementations — the resulting `Edge` carries:

- `Edge.confidence ≤ 0.5`
- `Edge.meta["disambiguation_fallback"] = True`

21 linkers currently implement this contract:
`airflow_framework_dispatch`, `annotation_convention`, `database_query`,
`di_resolution`, `django_orm_dispatch`, `go_cobra`, `grpc`, `inheritance`,
`jackson_dispatch`, `kafka_streams_dispatch`, `method_call_recovery`, `orm`,
`react_component`, `route_handler`, `subprocess_cli`, and the FFI bridges
(`cgo`, `napi`, `lua_ffi`, `ruby_ffi`, `jni`, `pyffi`). A static linter
(`scripts/check-fallback-coherence`) pins the contract at every linker
emission site.

**For consumers of the JSON output:** filtering on `confidence > 0.5`
reliably excludes ambiguous-resolution edges; querying on
`meta.get("disambiguation_fallback")` finds them when wanted.

## How Linkers Work

Linkers operate on the combined output of all language analyzers:

1. **Receive** the `LinkerContext` (symbols, edges, captured_symbols) from all Tier 1 analyzers.
2. **Match** using the linker's specific recovery strategy (regex on call sites, metadata comparison, structural traversal, manifest parsing, etc.).
3. **Emit** new `Edge` objects with subcategory-appropriate evidence types (`http_url_match`, `jni_naming_convention`, `di_resolves`, `dispatches_to`, etc.).
4. **Tag provenance** — each edge records its `origin` (which linker) and `origin_run_id` so downstream slice / explain / dead-code passes can distinguish analyzer-emitted from linker-recovered edges.

For example, the HTTP linker (Protocol subcategory):
- Scans for `fetch("/api/users")` calls in JavaScript.
- Scans for `@app.get("/api/users")` route handlers in Python (or equivalent in other languages via the YAML framework-pattern system).
- Emits a canonical `calls` edge with `meta["protocol"] = "http"` from the client call site symbol to the server handler symbol (post-migration; pre-fold edge_type was `http_calls`).

## Why Linkers Matter

Modern applications use dispatch mechanisms that analyzers cannot see statically:

- **Cross-language boundaries** — TypeScript frontend calling Python API endpoints (HTTP — Protocol subcategory), Java service calling C performance-critical code (JNI — Bridge subcategory), TypeScript UI sending IPC to a Rust back-end (Tauri IPC — Bridge subcategory).
- **Within-language framework dispatch** — a Spring controller resolved via `@Autowired` (DI Resolution — Framework subcategory), a Django URL configuration routing to a view (Route Handler — Framework subcategory), a React component mounted via JSX (React Component — Framework subcategory), a Kafka Streams topology dispatching to a `ValueMapper.apply` implementation at runtime.
- **Graph-structural relationships** — class-to-method containment (Containment — Infrastructure), inheritance hierarchies (Inheritance — Infrastructure), module import resolution (js_module — Infrastructure).

Without these edges, a slice or dead-code analysis sees isolated subgraphs (per language, per framework, per dispatch mechanism) and over-reports false-positive dead code. The within-language framework-dispatch subcategories are empirically the dominant false-positive driver, which is why linker investment is prioritised by expected false-positive-reduction volume on the current prospector corpus.

## Adding a New Linker

See `packages/hypergumbo-core/src/hypergumbo_core/linkers/` for examples. Two requirements:

1. **Declare the subcategory in the module docstring.** The opening sentence of the file's top-level docstring must be of the form:
   ```python
   """Protocol linker: <one-line purpose>.

   <rest of docstring...>
   """
   ```
   One of `Protocol`, `Bridge`, `Framework`, or `Infrastructure`.

2. **Register via decorator.** Activation conditions follow the subcategory:
   ```python
   from hypergumbo_core.linkers.registry import register_linker, LinkerContext, LinkerResult, LinkerActivation

   @register_linker(
       "myprotocol",
       priority=50,
       activation=LinkerActivation(always=True),  # Protocol: always; Bridge: language_pairs=[...]; Framework: frameworks=[...]
   )
   def link_myprotocol(ctx: LinkerContext) -> LinkerResult:
       # Recover edges, return as LinkerResult(edges=..., symbols=...)
       ...
   ```

3. **Add a row to the table above.** Cite any framework or language pair the linker targets.

## Future Work

### Subprocess Linker Extensions

The subprocess linker currently supports Python. Future extensions:

| Language | Patterns | Project Detection |
|----------|----------|-------------------|
| JavaScript | `child_process.spawn`, `execa`, `shelljs` | `package.json` bin |
| Go | `exec.Command`, `os.Exec` | `go.mod` module name |
| Rust | `std::process::Command` | `Cargo.toml [[bin]]` |
| Ruby | `system()`, `Open3`, backticks | Gemspec executables |

### Coverage Estimation Optimization

The transitive BFS for test coverage estimation currently builds an adjacency list on each call. For very large repos (>100K functions), consider:

- Caching the adjacency list if edges haven't changed
- Using integer IDs instead of string IDs for memory efficiency
- Providing a streaming/incremental mode for huge monorepos

### Framework-Subcategory Linker Pipeline

Linker investment is ranked by false-positive-reduction volume. Current highest-value follow-ups in the Framework subcategory: Jackson / JavaBean serialisation reflection, Airflow Hook / Sensor / Trigger / Operator dispatch, and Kafka Streams topology-builder. Each is a Framework-subcategory linker in the ADR-3bbb sense — the dispatch is framework-injected within one language, even where the downstream effect crosses a language boundary.
