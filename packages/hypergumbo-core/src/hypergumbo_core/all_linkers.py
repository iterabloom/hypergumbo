# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every linker module, imported once so that each registers itself.

A linker registers through the ``@register_linker`` decorator, which runs
when its module is imported, and nothing discovers linker modules by
itself. This module is the one list of them. Whatever needs the registry
filled imports it:

* :mod:`hypergumbo_core.commands.survey`, whose ``run_survey`` runs every
  registered linker;
* :mod:`hypergumbo_core.cli`, so that a caller who imports the command line
  has the linkers too;
* :func:`hypergumbo_core.catalog._register_linkers`, for a catalogue or a
  validator that reads the registry in a process that runs no analysis.

Why one module and not the package's ``__init__``: importing
``hypergumbo_core.linkers.registry`` (for ``LinkerContext``, or to register a
linker) must not import every linker, which would be circular for the
linkers themselves.

Adding a linker is its file plus one line here.
"""
from __future__ import annotations

import hypergumbo_core.linkers.argparse_dispatch as _argparse_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.caddy_module_dispatch as _caddy_module_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.cgo as _cgo_linker  # noqa: F401
import hypergumbo_core.linkers.cloud_functions as _cloud_functions_linker  # noqa: F401
import hypergumbo_core.linkers.containment as _containment_linker  # noqa: F401
import hypergumbo_core.linkers.database_query as _database_query_linker  # noqa: F401
import hypergumbo_core.linkers.di_resolution as _di_resolution_linker  # noqa: F401
import hypergumbo_core.linkers.dependency as _dependency_linker  # noqa: F401
import hypergumbo_core.linkers.event_sourcing as _event_sourcing_linker  # noqa: F401
import hypergumbo_core.linkers.graphql as _graphql_linker  # noqa: F401
import hypergumbo_core.linkers.graphql_resolver as _graphql_resolver_linker  # noqa: F401
import hypergumbo_core.linkers.graphql_sdl as _graphql_sdl_linker  # noqa: F401
import hypergumbo_core.linkers.go_cobra as _go_cobra_linker  # noqa: F401
import hypergumbo_core.linkers.go_memberlist as _go_memberlist_linker  # noqa: F401
import hypergumbo_core.linkers.grpc as _grpc_linker  # noqa: F401
import hypergumbo_core.linkers.http as _http_linker  # noqa: F401
import hypergumbo_core.linkers.in_process_client as _in_process_client_linker  # noqa: F401
import hypergumbo_core.linkers.ipc as _ipc_linker  # noqa: F401
import hypergumbo_core.linkers.ipdl_actor as _ipdl_actor_linker  # noqa: F401
import hypergumbo_core.linkers.jni as _jni_linker  # noqa: F401
import hypergumbo_core.linkers.lua_ffi as _lua_ffi_linker  # noqa: F401
import hypergumbo_core.linkers.message_queue as _message_queue_linker  # noqa: F401
import hypergumbo_core.linkers.napi as _napi_linker  # noqa: F401
import hypergumbo_core.linkers.openapi as _openapi_linker  # noqa: F401
import hypergumbo_core.linkers.otp as _otp_linker  # noqa: F401
import hypergumbo_core.linkers.beam_behaviour as _beam_behaviour_linker  # noqa: F401
import hypergumbo_core.linkers.phoenix_ipc as _phoenix_ipc_linker  # noqa: F401
import hypergumbo_core.linkers.route_handler as _route_handler_linker  # noqa: F401
import hypergumbo_core.linkers.rust_c_ffi as _rust_c_ffi_linker  # noqa: F401
import hypergumbo_core.linkers.subprocess_cli as _subprocess_linker  # noqa: F401
import hypergumbo_core.linkers.swift_objc as _swift_objc_linker  # noqa: F401
import hypergumbo_core.linkers.websocket as _websocket_linker  # noqa: F401
import hypergumbo_core.linkers.inheritance as _inheritance_linker  # noqa: F401
import hypergumbo_core.linkers.inherited_calls as _inherited_calls_linker  # noqa: F401
import hypergumbo_core.linkers.js_module as _js_module_linker  # noqa: F401
import hypergumbo_core.linkers.orm as _orm_linker  # noqa: F401
import hypergumbo_core.linkers.pyffi as _pyffi_linker  # noqa: F401
import hypergumbo_core.linkers.ruby_ffi as _ruby_ffi_linker  # noqa: F401
import hypergumbo_core.linkers.type_hierarchy as _type_hierarchy_linker  # noqa: F401
import hypergumbo_core.linkers.vue_component as _vue_component_linker  # noqa: F401
import hypergumbo_core.linkers.view_template as _view_template_linker  # noqa: F401
import hypergumbo_core.linkers.view_template_django as _view_template_django_linker  # noqa: F401
import hypergumbo_core.linkers.view_template_phoenix as _view_template_phoenix_linker  # noqa: F401
import hypergumbo_core.linkers.view_template_spring as _view_template_spring_linker  # noqa: F401
import hypergumbo_core.linkers.view_template_laravel as _view_template_laravel_linker  # noqa: F401
import hypergumbo_core.linkers.vue_template_method as _vue_template_method_linker  # noqa: F401
import hypergumbo_core.linkers.angular_template as _angular_template_linker  # noqa: F401
import hypergumbo_core.linkers.build_target as _build_target_linker  # noqa: F401
import hypergumbo_core.linkers.decorator_dispatch as _decorator_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.method_call_recovery as _method_call_recovery_linker  # noqa: F401
import hypergumbo_core.linkers.middleware_chain as _middleware_chain_linker  # noqa: F401
import hypergumbo_core.linkers.controller_routes as _controller_routes_linker  # noqa: F401
import hypergumbo_core.linkers.router_routes as _router_routes_linker  # noqa: F401
import hypergumbo_core.linkers.react_component as _react_component_linker  # noqa: F401
import hypergumbo_core.linkers.tauri_ipc as _tauri_ipc_linker  # noqa: F401
import hypergumbo_core.linkers.solidity_abi as _solidity_abi_linker  # noqa: F401
import hypergumbo_core.linkers.wasm_bindgen as _wasm_bindgen_linker  # noqa: F401
import hypergumbo_core.linkers.webidl_binding as _webidl_binding_linker  # noqa: F401
import hypergumbo_core.linkers.xpidl_interface as _xpidl_interface_linker  # noqa: F401
import hypergumbo_core.linkers.yjs_crdt as _yjs_crdt_linker  # noqa: F401
import hypergumbo_core.linkers.annotation_convention as _annotation_convention_linker  # noqa: F401
import hypergumbo_core.linkers.crypto_flow as _crypto_flow_linker  # noqa: F401
import hypergumbo_core.linkers.message_dispatch as _message_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.airflow_framework_dispatch as _airflow_framework_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.jackson_dispatch as _jackson_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.kafka_streams_dispatch as _kafka_streams_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.django_orm_dispatch as _django_orm_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers._third_party_bases as _third_party_bases_linker  # noqa: F401
import hypergumbo_core.linkers.rust_trait_dispatch as _rust_trait_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.receiver_type_dispatch as _receiver_type_dispatch_linker  # noqa: F401
import hypergumbo_core.linkers.single_holder_name as _single_holder_name_linker  # noqa: F401
import hypergumbo_core.linkers.site_resolution as _site_resolution_linker  # noqa: F401
