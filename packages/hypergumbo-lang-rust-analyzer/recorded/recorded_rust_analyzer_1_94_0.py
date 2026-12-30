# SPDX-License-Identifier: AGPL-3.0-or-later
"""Recorded producer-shaped output of rust-analyzer 1.94.0 (ADR-0057 §12, WI-romuh).

rust-analyzer executes the analysed crate's ``build.rs``, is opt-in, and
never runs in CI, so every cross-backend test in this repository consumes
RECORDED output of the real producer rather than something derived from the
tree-sitter arm's own records (a control that cannot fail is not a control;
INV-dolud). This module is the one
place those recordings are exposed; it lives under the rust-analyzer
package's ``recorded/`` directory (owned by the producer's package, not
shipped in its wheel) and is on pytest's ``pythonpath`` so core, mainstream
and rust-analyzer tests import it by its bare name. Feeding a test from
anywhere else is what ``scripts/check-recorded-producer-input`` refuses.

TWO RECORDINGS, ONE PRODUCER: ``rust-analyzer 1.94.0 (4a4ef49 2026-03-02)``.

1. THE SAMPLE CRATE — :data:`SAMPLE_SOURCE` / :data:`DEFINITIONS`, a 33-line
   ``src/lib.rs`` small enough to list every Definition inline. Invoked as
   ``rust-analyzer scip .`` on 2026-09-18 in a scratch crate whose
   ``Cargo.toml`` is::

    [package]
    name = "ra_sample"
    version = "0.1.0"
    edition = "2021"

    [lib]
    path = "src/lib.rs"

and whose ``src/lib.rs`` is :data:`SAMPLE_SOURCE` byte for byte. The
emitted ``index.scip`` was parsed with ``hypergumbo_core.scip._generated
.scip_pb2``; every global (non-``local``) Definition-role Occurrence is
listed in :data:`DEFINITIONS` exactly as emitted:

* ``range`` and ``enclosing_range`` are SCIP's 0-based ``[start_line,
  start_col, end_line, end_col]`` arrays, in the 3-element form
  ``[line, start_col, end_col]`` when the range is single-line — rust-analyzer
  uses the short form for every identifier token;
* ``kind`` is the last descriptor's ``DescriptorKind`` name (what
  ``scip/index.py`` maps onto ``Symbol.kind``); the name is that descriptor's
  name, which is what the SCIP arm emits as ``Symbol.name``.

Two facts these records pin, which the merge anchor declarations rely on:
every callable's ``range`` is the identifier TOKEN (single-line), so the SCIP
arm's ``span_role`` is ``token`` (INV-lodum); and every ``enclosing_range``
is the ITEM extent that the tree-sitter arm spans the same declaration over,
which is what makes an item-against-item comparison possible (WI-kokiz).

Re-record (3 s) rather than edit: create the crate above, run
``rust-analyzer scip .``, parse ``index.scip`` and regenerate the table.

2. AARDVARK-DNS — the crate every ADR-0057 measurement was taken on, committed
   under ``aardvark_dns/crate/`` (upstream containers/aardvark-dns at commit
   ``4444d90fee``, Apache-2.0, ``LICENSE`` retained; ``src/``, ``build.rs``
   and ``Cargo.toml`` only) beside the ``index.scip`` that
   ``rust-analyzer scip <crate>`` emitted for it on 2026-09-18 in 6.3 s.
   The recording was made with upstream's ``Cargo.lock`` at that commit,
   which pins the dependency versions the index's external monikers name
   (``hickory-proto 0.25.2``, ``tokio 1.49.0``, ...). The lockfile is not
   committed: nothing here builds the crate or reads it, and its pins draw
   Dependabot alerts. ``aardvark_dns/README.md`` gives its URL and
   SHA-256 for re-recording.
   The index is committed RAW (protobuf, 428 KB) because that is the byte
   stream production hands to ``translate_scip_to_hg``; the one edit is
   ``metadata.project_root``, rewritten from the recording machine's absolute
   path to ``file:///recorded/aardvark_dns/crate`` (nothing in the tree reads
   it). :func:`aardvark_dns_index_bytes` returns those bytes,
   :func:`aardvark_dns_crate_root` the crate, and :data:`AARDVARK_DNS_COUNTS`
   what the index contains — 16 documents, 169 global Definitions, 500 local
   Definitions (the ones WI-jikok drops), 3,543 reference occurrences — so a
   test that gets a different count is looking at a different recording.
   The producer logs ``Duplicate symbol: rust-analyzer cargo aardvark-dns
   2.0.0-dev crate/`` while indexing this crate — the per-target moniker
   collision (INV-kutid), visible at the source.

   Under the ADR-0057 §10 anchors (tree-sitter: last ``::`` segment over the
   item span; SCIP: name as emitted over the identifier token), the live
   tree-sitter arm run on ``crate/`` pairs
   **150 of the 169** SCIP definitions with exactly one record each and
   none ambiguously; the 19 unpaired are the 18 module namespaces (no
   tree-sitter counterpart by design) and 1 ``static`` item (``DNSBACKEND``,
   ``variable``), a static inside a function body, which the tree-sitter arm
   emits no Symbol for by its module-level rule. The 2 ``type`` aliases
   (``AardvarkResult``, ``ThreadHandleMap``) pair through their
   ``type_alias`` Symbols (WI-bamar).
   :data:`AARDVARK_DNS_PAIRING` pins it, and
   :data:`AARDVARK_DNS_AGREEMENT_TALLY` pins that the paired records agree on
   ``kind`` 150 times out of 150. ADR-0057 §3's 138 of 169 comes from a
   scratch script; the number the committed rule gives on the committed
   input is the one the merge pass (WI-kokiz) must reproduce.

Re-record either fixture rather than editing it: the crate is at
``aardvark_dns/crate``; restore upstream's ``Cargo.lock`` into it (README
has the URL and hash), run ``rust-analyzer scip <crate>`` from an empty
directory, normalise ``project_root``, replace ``index.scip``, update the
counts here and the producer version above, and delete the lockfile again.
"""
from __future__ import annotations

from pathlib import Path
from typing import Final, TypedDict

PRODUCER_VERSION: Final = "rust-analyzer 1.94.0 (4a4ef49 2026-03-02)"

_HERE: Final = Path(__file__).resolve().parent

SAMPLE_SOURCE: Final = """\
pub fn top_level_add(x: i32, y: i32) -> i32 {
    x + y
}

fn private_helper(name: &str) -> String {
    name.to_string()
}

pub struct Counter {
    value: i32,
}

impl Counter {
    pub fn increment(&mut self, by: i32) -> i32 {
        self.value += by;
        self.value
    }

    fn reset(&mut self) {
        self.value = 0;
    }
}

pub trait Greeter {
    fn greet(&self, name: &str) -> String;
}

impl Greeter for Counter {
    fn greet(&self, name: &str) -> String {
        format!("hi {}", name)
    }
}
"""


class RecordedDefinition(TypedDict):
    symbol: str
    name: str
    kind: str
    range: list[int]
    enclosing_range: list[int]


DEFINITIONS: Final[list[RecordedDefinition]] = [
    {"symbol": "rust-analyzer cargo ra_sample 0.1.0 crate/",
     "name": "crate", "kind": "NAMESPACE",
     "range": [0, 0, 32, 0], "enclosing_range": [0, 0, 32, 0]},
    {"symbol": "rust-analyzer cargo ra_sample 0.1.0 top_level_add().",
     "name": "top_level_add", "kind": "METHOD",
     "range": [0, 7, 20], "enclosing_range": [0, 0, 2, 1]},
    {"symbol": "rust-analyzer cargo ra_sample 0.1.0 private_helper().",
     "name": "private_helper", "kind": "METHOD",
     "range": [4, 3, 17], "enclosing_range": [4, 0, 6, 1]},
    {"symbol": "rust-analyzer cargo ra_sample 0.1.0 Counter#",
     "name": "Counter", "kind": "TYPE",
     "range": [8, 11, 18], "enclosing_range": [8, 0, 10, 1]},
    {"symbol": "rust-analyzer cargo ra_sample 0.1.0 Counter#value.",
     "name": "value", "kind": "TERM",
     "range": [9, 4, 9], "enclosing_range": [9, 4, 14]},
    {"symbol": "rust-analyzer cargo ra_sample 0.1.0 impl#[Counter]increment().",
     "name": "increment", "kind": "METHOD",
     "range": [13, 11, 20], "enclosing_range": [13, 4, 16, 5]},
    {"symbol": "rust-analyzer cargo ra_sample 0.1.0 impl#[Counter]reset().",
     "name": "reset", "kind": "METHOD",
     "range": [18, 7, 12], "enclosing_range": [18, 4, 20, 5]},
    {"symbol": "rust-analyzer cargo ra_sample 0.1.0 Greeter#",
     "name": "Greeter", "kind": "TYPE",
     "range": [23, 10, 17], "enclosing_range": [23, 0, 25, 1]},
    {"symbol": "rust-analyzer cargo ra_sample 0.1.0 Greeter#greet().",
     "name": "greet", "kind": "METHOD",
     "range": [24, 7, 12], "enclosing_range": [24, 4, 42]},
    {"symbol": "rust-analyzer cargo ra_sample 0.1.0 impl#[Counter][Greeter]greet().",
     "name": "greet", "kind": "METHOD",
     "range": [28, 7, 12], "enclosing_range": [28, 4, 30, 5]},
]


def lines_of(scip_range: list[int]) -> tuple[int, int]:
    """1-based ``(start_line, end_line)`` of a SCIP range, either form."""
    if len(scip_range) == 3:
        return scip_range[0] + 1, scip_range[0] + 1
    return scip_range[0] + 1, scip_range[2] + 1


def callable_item_to_token_lines() -> dict[tuple[int, int], tuple[int, int]]:
    """``{item (start, end): token (start, end)}`` for every recorded callable.

    The shape the ``rust_scip`` parity test consumes: keys are the ITEM
    spans (``enclosing_range``, what rust.py spans a callable over), values
    the identifier-token spans rust-analyzer puts in the Definition
    ``range`` — what production actually feeds the parity helper.
    """
    return {
        lines_of(d["enclosing_range"]): lines_of(d["range"])
        for d in DEFINITIONS
        if d["kind"] == "METHOD"
    }


# ---------------------------------------------------------------------------
# aardvark-dns
# ---------------------------------------------------------------------------

AARDVARK_DNS_UPSTREAM_COMMIT: Final = "4444d90fee"

AARDVARK_DNS_COUNTS: Final[dict[str, int]] = {
    "documents": 16,
    "global_definitions": 169,
    "local_definitions": 500,
    "reference_occurrences": 3543,
}

#: What the declared anchors pair on the committed input (see docstring).
AARDVARK_DNS_PAIRING: Final[dict[str, int]] = {
    "scip_definitions": 169,
    "paired": 150,
    "ambiguous": 0,
    "unpaired_namespace": 18,
    "unpaired_type_alias": 0,
    "unpaired_variable": 1,
}

#: On the 150 paired records, how often the two arms say the same ``kind``.
#: (Named without the word "kind": the axis-drift collector reads any
#: identifier containing it as a Symbol.kind value set, and these are counters.)
#: (The SCIP arm reads the producer's declared kind; WI-gapup.) They agree on
#: all 150. The 15 ``const`` items are ``const`` on both arms: rust.py emits the
#: registry's ``const`` kind for a module-level ``const`` and the Rust SCIP
#: translation refines SCIP's ``Constant`` (generic ``constant``) to the same
#: kind. Statics agree (``variable`` on both).
AARDVARK_DNS_AGREEMENT_TALLY: Final[dict[str, int]] = {
    "paired": 150,
    "agree": 150,
    "disagree": 0,
    "const_on_both": 15,
    # The provenance slot on the 150 merged records (WI-binis): ``span`` is
    # contested (token vs item) on all but the 2 unit enum variants, whose
    # tree-sitter span IS the bare name; ``stable_id`` is contested (moniker
    # hash vs rust.py's) on all 150 -- no pair shares an id (INV-dolud). All
    # 150 only because the harness runs the declaration backstop, which gives
    # the 14 struct/enum/trait records an incumbent value to contest (WI-paluk).
    "span_alternatives": 148,
    "stable_id_alternatives": 150,
}

#: The SCIP arm's occurrence edges on the recording and their tree-sitter
#: twins (WI-zapuk). A "twin" is a tree-sitter edge on the same (src, dst)
#: after both endpoints are paired through the declared anchors. A variant
#: CONSTRUCTION site is ``references`` onto the variant in both arms
#: (``twins_references_references``); a struct expression is ``references``
#: onto the struct in the SCIP arm and ``instantiates`` in the tree-sitter arm
#: (``twins_references_instantiates``), which also draws ``instantiates`` onto
#: the enum of a variant it builds, where the SCIP arm has no edge. The four
#: ``twins_references_calls`` are reads of the field ``DNSBackend::ip_mappings``
#: inside ``assert_eq!`` in src/test/test.rs, which the tree-sitter arm's
#: macro-body scan labels ``calls``. (Named without "edge type": see
#: AARDVARK_DNS_AGREEMENT_TALLY.)
AARDVARK_DNS_CALL_SITE_TALLY: Final[dict[str, int]] = {
    "scip_edges": 498,
    "calls": 130,
    "references": 368,
    "field_target_references": 113,
    # The three `impl From<_> for AardvarkError` share the name
    # `AardvarkError::from`; the tree-sitter arm tells them apart by span, so
    # both `IOError(e)` constructions have a SCIP twin (INV-midag).
    # src/test/test.rs:37 ``config::parse_configs(..)`` (after
    # ``use aardvark_dns::config``) binds src/config/mod.rs, the edge SCIP
    # emits (WI-lirik).
    # The tree-sitter arm ALONE binds a call only on Rust's own evidence in
    # hand (its own module, a declaration of this file, a rooted path it
    # followed, ADR-0064); every other call goes out as a stub with facts and
    # is bound AFTER the merge, by the shared linkers, which this harness does
    # not run (it stops where the backend-agreement instrument reads). Of the
    # 68 SCIP calls whose tree-sitter counterpart is such a stub here, 67 are
    # calls into another file (a qualifier 29, a receiver type 18, no fact
    # 20) and one a `Self::` call inside `tokio::select!`. Through the whole
    # pipeline on this crate (not pinned here), the analyzer plus the linkers
    # reach the same target as SCIP on 118 of the 129 paired SCIP calls.
    "twins": 79,
    "twins_calls_calls": 61,
    "twins_references_calls": 4,
    "twins_references_references": 5,
    "twins_references_instantiates": 9,
    # After the merge pass rewires endpoints (WI-kokiz), the 61 calls/calls
    # twins fall onto 55 DISTINCT (src, dst, edge_type) keys — SCIP emits one
    # edge per call occurrence and within-arm dedup already folds repeats —
    # so deduplicate_edges removes exactly 55 cross-arm duplicates.
    "shared_call_keys_after_fold": 55,
    # The five variant-construction references both arms emit are five
    # distinct keys, folded and corroborated the same way.
    "shared_reference_keys_after_fold": 5,
    # Edges the fold absorbs into those 60 survivors (WI-binis): the 61 SCIP
    # call twins and the 5 reference twins, plus each arm's own repeats of the
    # same key — a producer's repeated call sites are absorbed the same way,
    # their lines unioned into call_lines.
    "edges_absorbed_by_fold": 72,
    # ADR-0057 §14 (WI-lihis), after the fold and the resolution verdict: of
    # the tree-sitter call edges that end at an external stub, how many share
    # a src, a call line, the edge type AND the declared callee name with a
    # resolved edge from a producer they lack (superseded), and how many share
    # the site and type but name a DIFFERENT callee (two calls on one line:
    # never demoted). The tree-sitter arm reports with facts every call it
    # does not bind on Rust's own evidence, so SCIP's resolved edge
    # supersedes 34 of its stubs here (`AardvarkError::msg`,
    # `DNSBackend::lookup`, `Result::wrap`, ...); in a whole run the shared
    # linkers then bind most of those stubs themselves. Nine of the 34 are
    # calls whose name is written below the line their expression starts on
    # (`backend` on one line, `.lookup(..)` three lines down, eight times in
    # src/test/test.rs and once in src/server/serve.rs): the two arms' edges
    # for such a call meet at the callee's token (INV-ruzon).
    # Includes `std::io::Error::new(..)` at src/server/serve.rs:384, written
    # with its full path, which names its owner, so the generic-method guard
    # does not suppress it (INV-duzom). Also includes the 11 calls in `const`
    # initialisers (`Duration::from_secs(5)` in src/dns/coredns.rs, the
    # `SocketAddr` / `Ipv4Addr` / `Ipv6Addr` constants in src/server/serve.rs
    # and src/test/test.rs), anchored on the file rather than dropped
    # (INV-bamij). Those are file-sourced, so AARDVARK_DNS_EDGE_OVERLAP, which
    # pairs records by symbol, does not see them: 309 of the 320 are
    # symbol-sourced.
    # One fewer since a local bound to a module's function has no type:
    # `log::...map(..)` at src/main.rs:58 was a stub only because its
    # receiver was typed `log`, and `map` on a receiver of no known type is
    # a name the analyzer writes no stub for.
    # A stub's module slot comes from its own function's binding, never from
    # a same-named variable of ANOTHER function (which would give `err.into()`
    # in `impl From<nix::Error>` the slot `std::io::Error`, and `ctrs.push(..)`
    # on a Vec `std::collections::HashMap`); a call with no binding of its own
    # keeps the `external` placeholder or folds into a stub of the same name
    # the caller already has (INV-zabud).
    "stub_calls": 320,
    "superseded_stubs": 34,
    # Six fewer than before the two arms met at the callee's token: six of
    # the nine chained calls above start on a line that also holds a resolved
    # call to another callee, and were counted here while they were open.
    "co_located_same_type_not_superseded": 46,
}

# What `hypergumbo backend-agreement` (ADR-0057 §5, WI-dajif) reads off the
# two-arm artifact — the merge pass, edge dedup, the resolution verdict and
# supersession, as `_two_arm_artifact()` in test_recorded_fixtures builds it.
# These are the numbers in docs/audits/0019-backend-agreement-rust-aardvark-dns.md.
# Pairing per Symbol category: every one of the 150 paired records has both
# producers, the two `type` aliases among them (WI-bamar); the 19 SCIP-only
# records are the 18 namespaces and the one `static` the tree-sitter arm emits
# nothing for.
AARDVARK_DNS_PAIRED_PER_CATEGORY = {
    "const": 15, "enum": 3, "field": 38, "function": 52, "method": 27, "struct": 10,
    "trait": 1, "type_alias": 2, "variable": 2,
}
AARDVARK_DNS_SCIP_ONLY_PER_CATEGORY = {"namespace": 18, "variable": 1}
# Per attribute over the 150 paired records: (agree, disagree, rust only, rust_analyzer only).
# `name`: the 38 fields and 27 methods tree-sitter qualifies as `Type::member`
# and SCIP emits bare — the anchors' name_key folds them, the carried scalar
# keeps the incumbent's form. `is_exported`: one-sided to the incumbent on all
# 150 — `rust.py` computes exportedness for every item it emits (`"pub" in
# modifiers`) and the SCIP arm computes none, so its records carry no value at
# all rather than a `False` that would read as a measurement (INV-kubup). `span`: the
# item/token role split of §10, by construction. `stable_id`: disagrees on all
# 150, because the arms hash different things. tree-sitter uses the typed id, or the
# orchestrator's declaration backstop for struct/enum/trait (WI-rihob); SCIP uses
# `sha256(moniker)`, and its parity reassignment abstains (INV-dolud, WI-gojum). The
# harness runs the backstop a survey runs before the merge, so it reads 0 / 150 / 0 / 0
# as a live survey does (WI-paluk). The one-sided rust-only columns
# are attributes the SCIP translation never fills (signature, docstring, modifiers,
# qualified_name).
AARDVARK_DNS_ATTRIBUTE_AGREEMENT = {
    "docstring": (0, 0, 63, 0),
    "is_exported": (0, 0, 150, 0),
    "kind": (150, 0, 0, 0),
    "modifiers": (0, 0, 36, 0),
    "name": (85, 65, 0, 0),
    "qualified_name": (0, 0, 150, 0),
    "signature": (0, 0, 127, 0),
    "span": (2, 148, 0, 0),
    "stable_id": (0, 150, 0, 0),
}
# Per (edge type, resolved) after the fold: (both producers, rust only, rust_analyzer only).
# The 55 "both" calls are the corroborated edges; the tree-sitter arm reports
# the rest as stubs the shared linkers bind after the merge, so here they are
# SCIP's alone (45). The incumbent emits no `references` edge and the SCIP arm
# no edge to an external stub.
AARDVARK_DNS_EDGE_OVERLAP = {
    # The harness's dedup drops self-loops as a survey's does (WI-vosop), and
    # test.rs:37 binds config/mod.rs, corroborated by SCIP (WI-lirik).
    ("calls", True): (55, 2, 45),
    # Open stubs only: the 34 answered ones are in ``superseded_stubs``, not
    # in the edge list (ADR-0057 §14.2). 310 symbol-sourced stubs (see
    # stub_calls), each answered at every one of its call lines or at none;
    # 310 - 34.
    ("calls", False): (0, 275, 0),
    ("decorated_by", False): (0, 1, 0),
    ("implements", False): (0, 2, 0),
    ("module_attr_ref", False): (0, 26, 0),
    # main.rs:6's ``use aardvark_dns::commands`` and lib.rs:2's own
    # ``pub mod commands;`` each keep their real source rather than sharing the
    # ``crate/`` moniker, so the fold does not merge them and both survive
    # (INV-sipod).
    # The tree-sitter arm draws a construction as ``instantiates`` onto the
    # struct or enum (12), where the SCIP arm has ``references``; the five
    # variant references are the ones both arms emit.
    ("instantiates", True): (0, 12, 0),
    ("references", True): (5, 0, 265),
}


def aardvark_dns_crate_root() -> Path:
    """The committed aardvark-dns crate the index was recorded on."""
    return _HERE / "aardvark_dns" / "crate"


def aardvark_dns_index_bytes() -> bytes:
    """The recorded ``index.scip``, exactly as ``translate_scip_to_hg`` reads it."""
    return (_HERE / "aardvark_dns" / "index.scip").read_bytes()
