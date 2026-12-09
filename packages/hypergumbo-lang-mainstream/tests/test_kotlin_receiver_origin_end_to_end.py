# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Kotlin stubs' ``receiver_origin`` through the whole pipeline (ADR-0064 step 1).

The analyzer says where an untyped receiver came from; the shared pass
(``linkers.inherited_calls``) resolves that producing call itself, reads the
declared return type its callee writes (``Symbol.meta["return_type"]``) from
the callee's own place, and answers the call on that type, marked
``receiver_type``. Each case has a namesake in another package, so that a
bind by name alone would tie or reach the wrong one, and a control.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from hypergumbo_core.cli import run_behavior_map


def _map(tmp_path: Path, files: dict[str, str]) -> dict[str, Any]:
    repo = tmp_path / "repo"
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    out = tmp_path / "map.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    return json.loads(out.read_text())


def _resolved(data: dict[str, Any], caller: str, callee: str) -> list[tuple[str, str]]:
    """(target's qualified name, mark) of each resolved call from ``caller``
    to a declaration whose short name is ``callee``. A linker draws one edge
    per caller and target, so each case below is its own caller."""
    nodes = {n["id"]: n for n in data["nodes"]}
    return sorted(
        (nodes[e["dst"]].get("qualified_name") or "", (e.get("meta") or {}).get("resolved_by"))
        for e in data["edges"]
        if e["type"] == "calls" and e.get("is_resolved")
        and not (e.get("meta") or {}).get("superseded_by")
        and nodes.get(e["src"], {}).get("name") == caller
        and e["dst"] in nodes and nodes[e["dst"]]["name"].rsplit(".", 1)[-1] == callee
    )


_OKHTTP = {
    "okhttp3/OkHttpClient.kt": (
        "package okhttp3\n\n"
        "class OkHttpClient {\n    fun newCall(request: Request): Call = RealCall()\n}\n"
    ),
    "okhttp3/Call.kt": (
        "package okhttp3\n\n"
        "interface Call {\n    fun execute(): Response\n    fun cancel()\n}\n"
        "class RealCall : Call {\n"
        "    override fun execute(): Response = Response()\n"
        "    override fun cancel() {}\n}\n"
    ),
    "okhttp3/Request.kt": "package okhttp3\n\nclass Request\n",
    "okhttp3/Response.kt": "package okhttp3\n\nclass Response {\n    fun close() {}\n}\n",
    # A namesake of each in another package: a bind by name ties.
    "mock/Call.kt": (
        "package mock\n\n"
        "class Call {\n    fun execute(): Int = 1\n    fun cancel() {}\n    fun close() {}\n}\n"
    ),
}


def test_a_local_and_an_inline_call_result_reach_the_declared_return_type(
    tmp_path: Path,
) -> None:
    data = _map(tmp_path, {**_OKHTTP, "app/Main.kt": (
        "package app\n\n"
        "import okhttp3.OkHttpClient\nimport okhttp3.Request\n\n"
        "fun local(client: OkHttpClient, r: Request) {\n"
        "    val call = client.newCall(r)\n    call.execute()\n}\n"
        "fun inline(client: OkHttpClient, r: Request) {\n"
        "    client.newCall(r).cancel()\n}\n"
        "fun twoLinks(client: OkHttpClient, r: Request) {\n"
        "    client.newCall(r).execute().close()\n}\n"
        "fun untyped(client: Any, r: Request) {\n"
        "    client.newCall(r).cancel()\n}\n"
    )})
    assert _resolved(data, "local", "execute") == [("okhttp3.Call.execute", "receiver_type")]
    assert _resolved(data, "inline", "cancel") == [("okhttp3.Call.cancel", "receiver_type")]
    # Two links: ``execute``'s declared ``Response`` types ``close``'s receiver.
    assert _resolved(data, "twoLinks", "execute") == [("okhttp3.Call.execute", "receiver_type")]
    assert _resolved(data, "twoLinks", "close") == [("okhttp3.Response.close", "receiver_type")]
    # Control: a producing call on a receiver of no repository type types nothing.
    assert _resolved(data, "untyped", "cancel") == []


def test_a_property_whose_initializer_is_a_call_reaches_its_return_type(
    tmp_path: Path,
) -> None:
    data = _map(tmp_path, {**_OKHTTP, "app/CallTest.kt": (
        "package app\n\n"
        "import okhttp3.OkHttpClient\nimport okhttp3.Request\n\n"
        "class ClientRule {\n    fun newClient(): OkHttpClient = OkHttpClient()\n}\n"
        "class CallTest {\n"
        "    val clientTestRule = ClientRule()\n"
        "    private var client = clientTestRule.newClient()\n"
        "    fun bare(r: Request) {\n        client.newCall(r)\n    }\n"
        "    fun viaThis(r: Request) {\n        this.client.newCall(r)\n    }\n"
        "}\n"
    )})
    for caller in ("CallTest.bare", "CallTest.viaThis"):
        assert _resolved(data, caller, "newCall") == [
            ("okhttp3.OkHttpClient.newCall", "receiver_type")], caller


def test_the_return_type_is_read_where_the_callee_is_declared(tmp_path: Path) -> None:
    """okhttp's ``Response.newBuilder(): Builder`` is ``Response.Builder``
    because it is declared inside ``Response``, though the caller imports
    ``Request`` and ``Request.Builder`` declares a ``build`` too."""
    data = _map(tmp_path, {
        "okhttp3/Response.kt": (
            "package okhttp3\n\n"
            "class Response {\n"
            "    fun newBuilder(): Builder = Builder()\n"
            "    class Builder {\n        fun build(): Response = Response()\n    }\n"
            "}\n"
        ),
        "okhttp3/Request.kt": (
            "package okhttp3\n\n"
            "class Request {\n"
            "    class Builder {\n        fun build(): Request = Request()\n    }\n"
            "}\n"
        ),
        "app/Main.kt": (
            "package app\n\n"
            "import okhttp3.Request.Builder\nimport okhttp3.Response\n\n"
            "fun viaResponse(response: Response) {\n    response.newBuilder().build()\n}\n"
            "fun control() {\n    Builder().build()\n}\n"
        ),
    })
    assert _resolved(data, "viaResponse", "build") == [
        ("okhttp3.Response.Builder.build", "receiver_type")]
    assert _resolved(data, "control", "build") == [
        ("okhttp3.Request.Builder.build", "receiver_type")]


def test_a_callee_with_no_declared_return_type_types_nothing(tmp_path: Path) -> None:
    """``fun make() = RealCall()`` declares nothing: Kotlin infers it, and
    neither the analyzer nor the pass does. Control: the same callee with
    its type written."""
    data = _map(tmp_path, {**_OKHTTP, "app/Main.kt": (
        "package app\n\n"
        "import okhttp3.Call\nimport okhttp3.RealCall\n\n"
        "fun inferred() = RealCall()\n"
        "fun written(): Call = RealCall()\n"
        "fun viaInferred() {\n    inferred().cancel()\n}\n"
        "fun viaWritten() {\n    written().cancel()\n}\n"
    )})
    assert _resolved(data, "viaInferred", "cancel") == []
    assert _resolved(data, "viaWritten", "cancel") == [("okhttp3.Call.cancel", "receiver_type")]


def test_a_literal_receiver_is_not_bound_by_name(tmp_path: Path) -> None:
    """``"x".drain()`` is a call on a string: the one ``drain`` of the
    repository is not it. Control: the same call on a value nothing traced
    is bound by the name step, as before."""
    data = _map(tmp_path, {
        "io/Pipe.kt": "package io\n\nclass Pipe {\n    fun drain() {}\n}\n",
        "app/Main.kt": (
            "package app\n\n"
            "fun literal() {\n    \"x\".drain()\n}\n"
            "fun untraced(xs: List<Any>) {\n    xs[0].drain()\n}\n"
        ),
    })
    assert _resolved(data, "literal", "drain") == []
    assert _resolved(data, "untraced", "drain") == [("io.Pipe.drain", "name")]


def test_an_extension_on_a_literal_is_bound_by_name(tmp_path: Path) -> None:
    """``"x".toUrl()`` with ``fun String.toUrl()`` declared in the
    repository: the extension names the type it is called on, so it holds
    the name for a literal receiver. A class's method of the same name
    beside it does not make it a tie for the literal."""
    data = _map(tmp_path, {
        "net/Urls.kt": "package net\n\nfun String.toUrl(): Int = 1\n",
        "net/Link.kt": "package net\n\nclass Link {\n    fun toUrl(): Int = 2\n}\n",
        "app/Main.kt": "package app\n\nfun literal() {\n    \"x\".toUrl()\n}\n",
    })
    assert _resolved(data, "literal", "toUrl") == [("net.toUrl", "name")]
