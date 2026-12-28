<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Site-resolution-linker supersession precision — hocuspocus and nest

| | |
|---|---|
| **Axis** | ADR-0057 §14.1 supersession grant (`RegisteredLinker.supersedes_consumed_stub`) |
| **Date** | 2026-12-04 |
| **Artifact** | `hypergumbo --backend scip-typescript survey` on hocuspocus and nest: base dev `69d2ef6e7`, branch `233c0b8f3` (the linker without the grant); plus a survey of dev with the backend off |
| **Instrument** | an A/B of the two backend-on surveys by (src, dst, edge type); a mechanical check of EVERY linker edge (the identifier at its callee token is the target's name); a hand read of 100 edges per tree, 60 drawn from the pairs no dev pass made and 40 from the pairs a dev pass also made (seed 20261204), each against the source |
| **Outcome** | GRANTED: 200 of 200 read correct; 5,648 of 5,649 tokens name their target, the one other an aliased import (`Module as ModuleDecorator`), also correct |

```yaml
kind: linker_supersession_precision
artifact: hocuspocus-nest-2026-12-04
date: 2026-12-04
passes:
  - pass: site-resolution-linker
    edges_emitted: 5649
    audited: 200
    wrong_in_audit: 0
    structurally_consistent: 5649
    verdict: GRANTED
```

## What the pass consumes

The JavaScript/TypeScript analyzer emits a call it cannot bind as an unresolved
`calls` stub, sourced at the right caller (a callback, an object-literal method, a
class-field arrow, top-level code) with no target. The scip-typescript index has the
target and no symbol for those callers. Both now record where the callee's name token
is (`meta.callee_token`, line and UTF-8 byte column), and the backend hands over every
occurrence its index has at each token. The linker answers a stub when, at every one
of its tokens, exactly one occurrence sits there and it references a function, method
or constructor node: the edge keeps the stub's `src`, names the stub in
`derived_from`, and says `resolved_by: semantic_backend`. A caller that already
reaches the target is stated consumed instead. No name match and no line-only match;
two occurrences at a token (a union receiver's two members), a library or local
reference, or a non-callable target answer nothing.

## The A/B

| | hocuspocus | nest |
|---|---:|---:|
| nodes, dev / branch (backend on) | 3,457 / 3,457 | 24,392 / 24,392 |
| edges, dev / branch (backend on) | 12,071 / 12,236 | 90,311 / 90,734 |
| linker edges | 860 | 4,789 |
| — a pair no dev pass made (new) | 165 | 450 |
| — a pair dev's `inherited-calls-linker` made | 619 | 4,132 |
| — a pair dev's `single-holder-name-linker` made | 73 | 172 |
| — a pair dev's `method-call-recovery-linker` made | 3 | 35 |
| stubs stated consumed by the linker | 130 | 1,719 |
| edges removed (in dev, not in branch) | 0 | 27 |
| edges of the backend-off survey missing from branch | 0 | 71 (44 already missing on dev with the backend on, plus the 27) |
| stubs demoted, dev / branch | 1,165 / 1,165 | 12,162 / 12,162 |
| linker wall time | 14 ms | 194 ms |

Every added edge is the linker's (`calls`). On no stub does the linker name a target
another pass also answers differently. The pairs dev's passes also made now come from
this pass, which runs at priority 17, before `inherited-calls-linker` (18); those stubs
are still demoted through that pass's stated consumption, so the demoted count is
unchanged.

### The 27 edges nest loses

Each is a later pass's answer to a stub this linker answered first
(`method-call-recovery-linker` 26, `single-holder-name-linker` 1):

| calls | dev's answer | the linker's | which is right |
|---|---|---|---|
| `app.listen()` / `app.close()` on `createNestApplication(new ExpressAdapter(...))`, 15 | `ExpressAdapter.listen` / `FastifyAdapter.close` … | `INestApplication.listen` / `.close` | the linker's: `app` is an `INestApplication`; at run time `NestApplication.listen` runs, not the adapter's |
| `app.getHttpAdapter().getInstance()` with a Fastify app, 10 | `FastifyAdapter.getInstance` | `HttpServer.getInstance` | both: the linker names the declaration the checker binds, dev named the body that runs |
| `moduleRef.addProvider(...)` on `container.addModule(...)`'s module, 1 | `NestContainer.addProvider` | `Module.addProvider` | the linker's |
| `(await ...compile()).createNestApplication()`, 1 | an unresolved placeholder | `TestingModule.createNestApplication` | the linker's |

## The audit

| tree | stratum | read | right | wrong | unclear |
|---|---|---:|---:|---:|---:|
| hocuspocus | new | 60 | 60 | 0 | 0 |
| hocuspocus | also made on dev | 40 | 40 | 0 | 0 |
| nest | new | 60 | 60 | 0 | 0 |
| nest | also made on dev | 40 | 40 | 0 | 0 |

"Right" is: the token is a call of that declaration as TypeScript binds it. In
hocuspocus every target read has a body (methods of `HocuspocusProvider`,
`HocuspocusProviderWebsocket`, `DirectConnection`, `Hocuspocus` — `server` is the
`Hocuspocus` that `newHocuspocus` resolves to — and `EventEmitter.on`, which the
provider inherits). In nest, 32 of the 100 read (22 new, 10 also made on dev) are
bodiless declarations — an interface member (`INestApplication.listen`,
`HttpServer.getInstance`, `LoggerService.error`, `NestInterceptor.intercept`,
`Serializer.serialize`), an abstract method (`ModuleRef.get`, `Server.listen`) or a
type-literal member (kafka's `Consumer.on`). They are the declaration the receiver's
declared type has, and so right by the rule; the body that runs is an implementer's,
which the index does not say. By a text check (no `{` body after the parameter list,
no `=>`), which misses 2 of the 32, 1,152 of nest's 4,789 linker edges and 2 of
hocuspocus's 860 end at such a declaration.

The mechanical check: for every linker edge the identifier starting at the edge's
callee token in the caller's file equals the last segment of the target's name —
860 of 860 in hocuspocus, 4,788 of 4,789 in nest; the other is
`@ModuleDecorator({})` under `import { Module as ModuleDecorator }`, bound to
`Module`, correct.

## The grant

The grant lets finalize demote the stub each edge names (and each stub the pass states
consumed) beside the linker's edge. With 0 wrong in 200 read and every token naming
its target, it is granted. The bodiless share in nest (32 of 100 read) is the cost to
weigh: a stub whose answer is an interface member is ranked below that member, not
below the implementer's body. Where `method-call-recovery-linker` named that body
(10 nest stubs, above) the linker now answers first and that pass, refused the grant
(`0020`), no longer runs on the stub; that happens with or without this grant.

**Not asserted:** the 5,449 linker edges not read (they pass the token check); that a
union or intersection receiver never yields one occurrence naming one member; a
precision for repositories outside these two TypeScript monorepos; anything about
`.js` files (not measured); the grant's effect, which was not surveyed (one
measurement, without it).

## Rust, through rust-analyzer (2026-12-28)

The rust-analyzer backend hands over a site table too, and the Rust analyzer states
callee tokens, so the pass now reads Rust stubs under the same grant. Measured on
ripgrep and mini-redis (rust-analyzer 1.94.0), by running the Rust analyzer, the
translation of the kept index, the merge pass and `resolve_at_sites` in that order:

| tree | edges made | stubs stated consumed | token names the target | other |
|---|---:|---:|---:|---:|
| ripgrep | 11 | 3,471 | 3,472 | 10 |
| mini-redis | 1 | 178 | 179 | 0 |

The 10 others are one shape, all in `crates/core/main.rs`: a function called under
the name a `pub use ... as ...` gives it (`flags::generate_man_page()` for
`man::generate`), read against `crates/core/flags/mod.rs`, and each is the right
function. Read by hand: the 7 linker edges that reach ripgrep's survey (a function
called through a re-exported path, and methods called on a closure's parameter),
and 25 consumption statements drawn at random (seed 11): 32 of 32 name the function
the source calls.

Not measured for Rust: an A/B of two surveys by (src, dst, edge type), which the
TypeScript measurement above has; any other Rust repository.

## Other measurements

- The schema-coverage corpus with the backend on, both arms: the same 3
  un-allow-listed runtime_coherence offenders (TypeScript `method → method`
  `dispatches_to` / `implements` / `references`; TypeScript `class → interface`
  `implements` / `references`; Java `class → interface` `decorated_by` / `implements`).
  The linker changes none.
- No backend edge (origin `scip`) is sourced at a file or namespace in either tree or
  arm: their sources are classes, methods, functions, fields, types, interfaces,
  constructors and enums. Linker edges are sourced at the stub's caller, which for a
  call in top-level code (a class decorator is one; 22 such edges in hocuspocus, 507 in nest) is the
  analyzer's file node.

## Related

- [ADR-0057 §14.1](../adr/0057-attribute-level-coexistence.md) — the grant and its
  measured passes (this pass is not yet in its list).
- [`0020`](0020-recovery-linker-supersession-precision.md),
  [`0024`](0024-build-target-supersession-precision.md),
  [`0025`](0025-js-module-supersession-precision.md) — the other grant measurements.
