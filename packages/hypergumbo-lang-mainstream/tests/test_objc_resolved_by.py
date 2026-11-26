# SPDX-License-Identifier: AGPL-3.0-or-later
"""WI-hirol: every route by which objc.py binds a ``message_send`` edge states its mark.

``Edge.meta["resolved_by"]`` names what scoped the choice of the callee
(:mod:`hypergumbo_core.resolved_by`). Each test finds the edge first (it must
exist) and pins the value:

- ``[self m]`` bound to the enclosing class's ``m`` declared in the caller's
  file: ``own_type``;
- ``[Foo m]`` bound to the class method ``+m`` of ``Foo`` declared in the
  caller's file: ``qualified`` (the call site names the class).

ADR-0064 (batch 5d) deleted the two other routes: a selector found in the
caller's file table whatever the receiver (``same_file``) and a selector
looked up among every class (``name``; ``own_type`` when it was the enclosing
class's). ``[self polish]``, whose method another file defines, and ``[f
polish]`` on a typed receiver are now unresolved stubs, which
``test_objc_call_facts.py`` pins.
"""

from __future__ import annotations

import pytest

from hypergumbo_lang_mainstream.objc import analyze_objc

_FILES = {
    'src/Foo.h': (
        '@interface Foo : NSObject\n'
        '@end\n'
        '@interface Bar : NSObject\n'
        '@end\n'
    ),
    'src/Foo.m': (
        '#import "Foo.h"\n'
        '\n'
        '@implementation Foo\n'
        '- (void)helper {\n'
        '}\n'
        '- (void)callLocal {\n'
        '    [self helper];\n'
        '}\n'
        '- (void)callOwnFar {\n'
        '    [self polish];\n'
        '}\n'
        '- (void)callOtherReceiver:(Foo *)f {\n'
        '    [f polish];\n'
        '}\n'
        '+ (void)make {\n'
        '}\n'
        '- (void)callClass {\n'
        '    [Foo make];\n'
        '}\n'
        '@end\n'
        '\n'
        'void cFunction(Bar *b) {\n'
        '    [b zap];\n'
        '}\n'
    ),
    'src/Foo+Cat.m': (
        '#import "Foo.h"\n'
        '\n'
        '@implementation Foo (Cat)\n'
        '- (void)polish {\n'
        '}\n'
        '@end\n'
        '\n'
        '@implementation Bar\n'
        '- (void)zap {\n'
        '}\n'
        '@end\n'
    ),
}


@pytest.fixture(scope="module")
def analysis(tmp_path_factory: pytest.TempPathFactory):
    repo = tmp_path_factory.mktemp("objc_mark") / "proj"
    for rel, text in _FILES.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return analyze_objc(repo)


@pytest.mark.parametrize(("caller", "callee", "mark"), [
    ("Foo.callLocal", "Foo.helper", "own_type"),
    ("Foo.callClass", "Foo.make", "qualified"),
])
def test_route_states_its_mark(analysis, caller, callee, mark) -> None:
    by_id = {s.id: s for s in analysis.symbols}
    found = [
        e for e in analysis.edges
        if e.edge_type == "calls" and e.is_resolved
        and e.evidence_type == "message_send"
        and e.src in by_id and by_id[e.src].name == caller
        and e.dst in by_id and by_id[e.dst].name == callee
    ]
    assert len(found) == 1, (caller, callee)
    assert found[0].meta["resolved_by"] == mark


@pytest.mark.parametrize("caller", ["Foo.callOwnFar", "Foo.callOtherReceiver:"])
def test_a_method_of_another_file_is_not_bound_here(analysis, caller) -> None:
    by_id = {s.id: s for s in analysis.symbols}
    assert not [
        e for e in analysis.edges
        if e.edge_type == "calls" and e.is_resolved
        and e.src in by_id and by_id[e.src].name == caller
    ]
