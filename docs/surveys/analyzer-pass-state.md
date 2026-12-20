<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Survey: What Each Tree-sitter Analyzer Keeps Between Its Two Passes

- **Date:** 2026-12-19, on `jgstern-agent/feat/speedup-iter-tree-cursor` (dev `76e374537` plus the cursor walk).
- **Purpose:** the inventory a parallel pass 1 or pass 2 needs: what an analyzer carries from pass 1 to pass 2, and what pass 2 leaves behind besides its edges. Work split across processes loses whatever a worker writes to `self` or to module state unless it is handed back and merged.
- **Method:** a static pass over every `TreeSitterAnalyzer` subclass (105 classes in the `hypergumbo-lang-*` packages), then a reading of the C++ analyzer by hand. The script is `/mnt/project-files/speedup/scripts/survey_state2.py` (not part of the repository).

## What the static pass counts, and what it cannot see

For each class, the pass starts from the base class's template methods and follows calls to the class's own methods (`self.helper()`), transitively:

- **pass 1:** `extract_symbols_from_file`, `parse_source`, `get_import_aliases`, `register_symbol`, `_find_source_files`;
- **pass 2:** `extract_edges_from_file`, `extract_usage_contexts_from_file`;
- **set up in `analyze()`:** attributes an `analyze()` override assigns before or after calling the base loop.

It records an attribute of `self` as **written** when it is assigned or subscript-assigned, or a mutating method (`append`, `add`, `update`, `setdefault`, ...) is called on it, and as **handed to helpers** when it is passed to a function or a method other than those is called on it. A helper may or may not change what it is handed: the static pass does not follow module functions, so "handed to helpers" is a list of places to read, not a finding. Inherited methods other than the base class's are not followed.

Not seen by the static pass at all: changes to the `Symbol` objects of pass 1 made during pass 2, writes to the `AnalysisRun` (`skipping_failed_file`, `record_partial_parse`), and module-level state. The run-level and module-level items are listed by hand below; a mutation of pass-1 symbols in pass 2 shows only in a comparison of a parallel run's output with a serial run's, which is how the parallel passes are checked.

## Which analyzers the base loop drives

| Pass loop | Classes | Meaning for a parallel pass |
|---|---|---|
| base | 51 | `TreeSitterAnalyzer._analyze_body` runs both passes; a parallel loop in the base class reaches them once they declare their state. |
| base, through an `analyze()` override that sets up state and calls the base | 21 | Same, but the state they set up is exactly what must be declared. |
| own loop | 33 | `analyze()` does not call the base loop (C, C#, Go, Java, JS/TS, Kotlin, ObjC, PHP, Ruby, Lua and the config-file analyzers among them). A base-class parallel loop does not reach them until they move onto it. |

There are 132 `register_analyzer` registrations in all; the ones that are not tree-sitter analyzers (Python's `ast` analyzer, the SCIP and rust-analyzer backends, regex analyzers) are outside this survey.

The 33 analyzers with their own loop: AnsibleAnalyzer (yaml_ansible.py), CAnalyzer (c.py), CMakeAnalyzer (cmake.py), CSSAnalyzer (css.py), CSharpAnalyzer (csharp.py), DockerfileAnalyzer (dockerfile.py), GoTreeSitterAnalyzer (go.py), JavaTreeSitterAnalyzer (java.py), JsonTreeSitterAnalyzer (json_config.py), JstsTreeSitterAnalyzer (js_ts.py), KotlinAnalyzer (kotlin.py), LatexAnalyzer (latex.py), LuaAnalyzer (lua.py), MakeAnalyzer (make.py), MatlabAnalyzer (matlab.py), MesonAnalyzer (meson.py), ObjCAnalyzer (objc.py), PHPAnalyzer (php.py), ProtoAnalyzer (proto.py), PureScriptAnalyzer (purescript.py), RAnalyzer (r_lang.py), RSTAnalyzer (rst.py), RacketAnalyzer (racket.py), RobotAnalyzer (robot.py), RubyAnalyzer (ruby.py), SchemeAnalyzer (scheme.py), ScssAnalyzer (scss.py), StarlarkAnalyzer (starlark.py), SvelteAnalyzer (svelte.py), ThriftAnalyzer (thrift.py), TomlAnalyzer (toml_config.py), VueAnalyzer (vue.py), XmlAnalyzer (xml_config.py).

## Analyzers on the base loop that keep no state of their own (49)

No attribute of `self` is written or handed to a helper from either pass, and `analyze()` is not overridden or sets nothing up. Pass 2 of these reads only what the base loop hands it (the file's `FileAnalysis`, the global symbol registry, the resolver, the field-type and method-return registries), so they can run pass 2 in parallel with no per-analyzer change beyond opting in: AgdaAnalyzer (`agda.py`), ApexAnalyzer (`apex.py`), AsmAnalyzer (`asm.py`), AstroAnalyzer (`astro.py`), BibtexAnalyzer (`bibtex.py`), BitBakeAnalyzer (`bitbake.py`), CapnpAnalyzer (`capnp.py`), CobolAnalyzer (`cobol.py`), CommonLispAnalyzer (`commonlisp.py`), CudaAnalyzer (`cuda.py`), DAnalyzer (`d_lang.py`), ElmAnalyzer (`elm.py`), FennelAnalyzer (`fennel.py`), FishAnalyzer (`fish.py`), FortranAnalyzer (`fortran.py`), GDScriptAnalyzer (`gdscript.py`), GitignoreAnalyzer (`gitignore.py`), GleamAnalyzer (`gleam.py`), GlslAnalyzer (`glsl.py`), GraphqlAnalyzer (`graphql.py`), HackAnalyzer (`hack.py`), HaskellAnalyzer (`haskell.py`), HaxeAnalyzer (`haxe.py`), HclAnalyzer (`hcl.py`), HlslAnalyzer (`hlsl.py`), IniTreeSitterAnalyzer (`ini.py`), JanetAnalyzer (`janet.py`), JsonnetAnalyzer (`jsonnet.py`), JuliaAnalyzer (`julia.py`), KdlAnalyzer (`kdl.py`), LlvmIrAnalyzer (`llvm_ir.py`), LuauAnalyzer (`luau.py`), NixAnalyzer (`nix.py`), OdinAnalyzer (`odin.py`), PascalAnalyzer (`pascal.py`), PonyAnalyzer (`pony.py`), PowerShellAnalyzer (`powershell.py`), PrismaAnalyzer (`prisma.py`), PropertiesAnalyzer (`properties.py`), PuppetAnalyzer (`puppet.py`), SPARQLAnalyzer (`sparql.py`), SmithyAnalyzer (`smithy.py`), TLAPlusAnalyzer (`tlaplus.py`), TclAnalyzer (`tcl.py`), TwigAnalyzer (`twig.py`), VAnalyzer (`v_lang.py`), WgslAnalyzer (`wgsl.py`), WolframAnalyzer (`wolfram.py`), ZigAnalyzer (`zig.py`).

## Analyzers on the base loop that keep state (23 classes)

Base-class state (`_field_type_registry`, `_method_return_type_registry`, `_current_file_symbols`) is left out of the "hands to helpers" columns; the base loop builds and clears it.

| Analyzer | Module | Pass loop | Set up in `analyze()` | Pass 1 writes | Pass 1 hands to helpers | Pass 2 writes | Pass 2 hands to helpers |
|---|---|---|---|---|---|---|---|
| AdaAnalyzer | `ada.py` | base(via override) | `_package_index` | — | — | `_package_index` | — |
| BashAnalyzer | `bash.py` | base | — | — | — | `_bash_repo_index` | — |
| CircomTreeSitterAnalyzer | `circom.py` | base(via override) | `_record`, `_scope` | `_record` | — | `_record`, `_scope` | — |
| ClojureAnalyzer | `clojure.py` | base(via override) | `_import_scopes`, `_namespace_files` | `_main_guard_paths`, `_namespace_files` | — | `_import_scopes` | `_namespace_files` |
| CppAnalyzer | `cpp.py` | base(via override) | `_constructed_parts`, `_forward_classes`, `_import_scopes`, `_include_closure`, `_namespaces`, `_prototypes`, `_respelled`, `_run_files`, `_shares_run_facts`, `_table_symbols`, `_templates`, `_xpcom_foreign` | `_namespaces`, `_respelled` | `_constructed_parts`, `_forward_classes`, `_include_closure`, `_prototypes`, `_templates` | — | `_import_scopes`, `_include_closure`, `_table_symbols`, `_templates` |
| DartAnalyzer | `dart.py` | base(via override) | `_facts`, `_heritage_refs` | `_facts`, `_heritage_refs` | — | — | — |
| ElixirAnalyzer | `elixir.py` | base(via override) | `_current_run_id`, `_import_scopes`, `_pending_registration_contexts`, `_pending_route_symbols`, `_protocols`, `_public_names`, `_using_index` | `_current_run_id`, `_public_names`, `_using_index` | `_protocols` | `_import_scopes`, `_pending_registration_contexts`, `_pending_route_symbols` | `_public_names`, `_using_index` |
| ErlangAnalyzer | `erlang.py` | base(via override) | `_callbacks_by_module`, `_file_module_names`, `_functions_of`, `_import_scopes`, `_module_files`, `_module_symbols`, `_paths` | `_callbacks_by_module`, `_file_module_names`, `_functions_of`, `_module_files`, `_module_symbols`, `_paths` | — | `_import_scopes` | `_callbacks_by_module`, `_functions_of`, `_module_files`, `_module_symbols`, `_paths` |
| FsharpAnalyzer | `fsharp.py` | base(via override) | `_fsharp_index` | — | `_fsharp_index` | — | `_fsharp_index` |
| GroovyAnalyzer | `groovy.py` | base(via override) | `_import_scopes` | — | — | `_import_scopes` | — |
| LeanAnalyzer | `lean.py` | base | — | — | — | `_known_lean_paths`, `_known_paths_run_id` | — |
| MarkdownAnalyzer | `markdown.py` | base(via override) | `_pending_edges` | `_pending_edges` | — | — | — |
| NimAnalyzer | `nim.py` | base(via override) | `_scope` | `_scope` | — | — | — |
| OcamlAnalyzer | `ocaml.py` | base(via override) | `_declared_modules`, `_import_scopes`, `_modules` | `_declared_modules` | — | `_import_scopes` | `_declared_modules`, `_modules` |
| PerlAnalyzer | `perl.py` | base(via override) | — | `_exports`, `_file_packages`, `_import_scopes`, `_run_id` | — | `_import_scopes` | `_exports_of`, `_file_packages` |
| RequirementsAnalyzer | `requirements.py` | base(via override) | `_pending_edges` | `_pending_edges` | — | — | — |
| RustAnalyzer | `rust.py` | base(via override) | — | `_crates`, `_free_fn_return`, `_import_scopes`, `_kind_index_cache`, `_method_owner`, `_seen_files`, `_use_bindings` | — | `_crates`, `_import_scopes`, `_run_index_cache` | — |
| ScalaAnalyzer | `scala.py` | base(via override) | `_callables`, `_declared_names`, `_element_types`, `_file_packages`, `_import_scopes`, `_project_packages`, `_symbols_by_name`, `_type_contexts` | `_declared_names`, `_file_packages`, `_symbols_by_name`, `_type_contexts` | `_callables`, `_element_types` | `_project_packages`, `_type_contexts` | `_callables`, `_element_types`, `_file_packages`, `_import_scopes`, `_symbols_by_name` |
| SolidityAnalyzer | `solidity.py` | base | — | `_file_scopes`, `_file_symbols` | — | — | `_file_scopes`, `_file_symbols` |
| SqlAnalyzer | `sql.py` | base(via override) | `_call_bounds` | `_call_bounds` | — | — | `_call_bounds` |
| SwiftAnalyzer | `swift.py` | base(via override) | `_extensions`, `_file_imports`, `_import_scopes`, `_modules` | `_extensions`, `_file_imports`, `_initializers`, `_local_types`, `_type_decls`, `_type_parameters`, `_typealiases` | `_modules` | `_extensions`, `_import_scopes`, `_pending_route_symbols` | `_file_imports`, `_initializers`, `_local_types`, `_module`, `_modules`, `_type_decls`, `_type_parameters`, `_typealiases` |
| VerilogAnalyzer | `verilog.py` | base(via override) | `_record` | `_record` | — | `_record` | — |
| VhdlAnalyzer | `vhdl.py` | base(via override) | `_record` | — | — | `_uses_cache` | — |

Patterns in the table:

- **Per-file results written in pass 2** (`_import_scopes` in Clojure, Elixir, Erlang, Groovy, OCaml, Perl, Rust, Scala, Swift; C++ through its helper): each file writes its own key, so a worker can hand back its files' entries and the parent can add them in file order.
- **Lists that pass 2 appends to and `post_process` reads** (Elixir `_pending_registration_contexts` and `_pending_route_symbols`, Swift `_pending_route_symbols`, C++ `_table_symbols`): order matters, since `post_process` appends them to the output; merged in file order they come out as a serial run's.
- **Caches filled lazily in pass 2** (Ada `_package_index`, Bash `_bash_repo_index`, Lean `_known_lean_paths`, VHDL `_uses_cache`, Rust `_run_index_cache`, Circom and Verilog `_record`): what a worker computes is lost when it exits, which costs only the work to compute it again, as long as the value does not depend on the order in which files ask for it. That holds when the cache is a function of pass-1 facts alone; it has to be checked per analyzer (Circom's `_scope` and Scala's `_type_contexts` / `_project_packages` are written in pass 2 and need a reading).
- **Facts that pass 1 accumulates across files and pass 2 reads** (Erlang's module tables, Scala's name and type registries, Swift's type and extension tables, Clojure's namespace files, C++ below): these are what a parallel pass 1 has to return per file and merge, in file order where a list keeps order, before pass 2 starts.

## C++ in detail

`CppAnalyzer.analyze` sets up twelve attributes, runs the base loop and clears them in `finally`.

| State | Built in | Read in | Kind |
|---|---|---|---|
| `_run_files` | `analyze()`: `find_cpp_files` | `_find_source_files` | the run's file list (headers first) |
| `_shares_run_facts` | `analyze()` | pass 1 | flag: no `max_files`, no file budget |
| `_xpcom_foreign` | `analyze()`: XPCOM definitions of the run (run memo) | pass 1 (`_emit_xpcom_members`) | run fact, read only |
| `_respelled` | `parse_source` (pass 1 and pass 2) | `parse_source` | cache of attribute-macro respellings, per file |
| `_prototypes` | pass 1: `_record_cpp_prototype` appends parameter lists by qualified name | `register_symbol` (`_merge_prototype_defaults`) | pass-1 fact, append-only, order kept per name |
| `_forward_classes` | pass 1: appended per forward declaration | `post_process` | pass-1 fact, list in file order |
| `_templates` (`_CppTemplateMembers`) | pass 1: `index(symbols)` and `declared.read_declarations` | pass 2 (template calls, receivers, destruction) | pass-1 fact; pass 2 fills memo tables inside it (`_found`, `_bases`, `_made`, `_holders`, `_overloads`, ...) |
| `_namespaces` | pass 1: names of the namespaces each file defines | pass 2 (`run_namespaces`) | pass-1 fact, a set |
| `_constructed_parts` | pass 1: `_record_constructed_parts` | pass 2 | pass-1 fact, by class |
| `_include_closure` (`IncludeClosure`) | `analyze()`; pass 1 asks `exported_functions`, pass 2 asks `stamp` | both passes | include graph; everything it keeps is a memo of file reads |
| `_import_scopes` | pass 2: `import_scopes[str(file_path)] = scope` | `analyze()` copies it to `result.import_scopes` for the linkers | pass-2 output, one entry per file, in file order |
| `_table_symbols` | pass 2: dispatch-table variables appended | `post_process` adds them to the symbols | pass-2 output, list in file order |

Outside `self`:

- **`share_cxx_functions`** (pass 1, Objective-C++ files only) puts the file's C++ functions in the run memo (`discovery.run_memo`) for the ObjC analyzer. Whichever analyzer asks first computes the value by the same parse, so an entry lost with a worker is computed again by ObjC, at a cost and with the same answer.
- **The `AnalysisRun`**: `record_partial_parse` (pass 1) and `skipping_failed_file` (both passes) record files with parse errors or a raised exception. A worker's records have to come back to the parent.
- **The resolver** (`NameResolver`) keeps lookup memos; lost with a worker, recomputed.

So for C++ a parallel pass 2 needs from pass 1: the file analyses and global registry the base loop already passes, plus `_templates`, `_namespaces`, `_constructed_parts`, `_include_closure` and the field-type registry. It must hand back per file: the edges, the import scope and the table symbols, plus any failed-file records. A parallel pass 1 must hand back per file the analysis, the import aliases, the respelled source, the prototypes, forward classes, namespace names, constructed parts and template declarations it found, and the parent must merge them in file order so that `_prototypes` and `_forward_classes` keep a serial run's order.

## Run-level and module-level state shared by every analyzer

- `TreeSitterAnalyzer` keeps `_field_type_registry`, `_method_return_type_registry` (built between the passes from every file's `FileAnalysis`) and `_current_file_symbols` (set per file in pass 2). A worker forked after the registries are built has them; one started fresh needs them handed over.
- `discovery.run_memo` (run-scoped facts on the FileIndex) is used by `header_owner`, `objcxx` and `cpp_xpcom`. Values are the same whichever analyzer computes them, so a lost write costs time only.
- `c.py` keeps a module global `_C_AMBIGUOUS_CACHE` (a frozenset built once from a catalogue): process-wide, read-only once built.
- The orchestrator (`all_analyzers.run_all_analyzers`) runs analyzers on a thread pool. A pass that forks workers does so from one of those threads while others run, so a worker must not need a lock another thread may hold at the fork.

## What this survey did not check

- Whether each "hands to helpers" attribute is changed by the helper, except for C++.
- Whether the lazily filled caches of Circom, Scala, Swift, VHDL and Rust answer the same whatever order files ask in.
- The 33 own-loop analyzers' state: they are out of reach of a base-class parallel loop until they move onto it.
- Pass-2 mutation of pass-1 `Symbol` objects, for any analyzer: a parallel run's output compared with a serial run's is the check.

## What a serial-versus-forked comparison found (2026-12-19)

`python -m hypergumbo_core.parallel_parity --trial` ran every tree-sitter analyzer serially and with 2 and 3 forked workers on the trees its own unit tests write, treating each as if it kept no state between files (`keeps_no_pass_state`):

| Outcome | Analyzers |
|---|---|
| Same output (47 of the 49 that look stateless above) | opted in with `keeps_no_pass_state` |
| Same output, but keeps state by the table above | Ada, Bash, SQL, Verilog, VHDL (lazily filled caches; each needs a reading before it opts in) |
| Different output | BitBake (listed above as stateless: Pass 1 fills the module-level `_pending_ref_store`, which this survey's static pass does not see), Clojure, Dart, Elixir, Erlang, F#, Groovy, Markdown, Nim, OCaml, Perl, requirements files, Rust, Scala, Solidity, Swift |
| Not compared: grammar not installed | Circom, Lean, Wolfram (grammars built from source) |
| Not compared: own loop, so no worker forks | the 33 listed above |

A match covers the input the tests write and nothing more; a difference is a fact.

