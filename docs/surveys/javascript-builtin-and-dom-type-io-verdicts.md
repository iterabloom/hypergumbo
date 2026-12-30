<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Survey: JavaScript built-in and DOM type I/O verdicts

**Date:** 2026-12-30 · **Status:** Complete for the names listed — 51 granted, 32 withheld, of 83
· **Informed:** WI-natak (the grants and the withheld list), WI-mihor (the method)

## Why this is a survey, not an audit-findings doc

It applies the method of the 2026-12-28 grants of the language's built-in
types (the comment above `module: Array` in
`io_primitives/javascript.yaml`) to more names, and emits one verdict per
name. One thing here is new and is no ruling: a construction written through
a global (`new Intl.Collator()`) is now an edge, so a row can match one.

## Context

With a type backend on, a call on a value of a built-in type names the type
as its module (ADR-0057 section 15.8): `d.format(x)` is
`Intl.DateTimeFormat.format`, `el.appendChild(n)` is `Node.appendChild`. A
module no one read withholds verify-claims' all-clear, and a module granted
complete turns every call that matches no row into an examined negative. So
each name is either granted, with a row for each member that crosses a
boundary, or withheld, with the reason in the catalogue's "deliberately
withheld" comment.

## The rule applied

- **Basis.** Every member of every declaration of the name in the TypeScript
  5.9.3 library (the version the scip-typescript backend carries):
  `lib.es*.d.ts` for the language's names, `lib.dom*.d.ts` for the DOM's,
  with `lib.webworker*.d.ts` compared for the names both declare (no member
  differs). The static side is included. Listed by `lib_members.py`; the
  script and its outputs are kept outside the repository with the other
  measurement material of the item.
- **A grant is of the members a name's own declarations list.** A member a
  type inherits is named by the type that declares it, so `Element` is not
  vouched for by a grant on a type that extends it, nor the reverse.
- **Read against** ECMA-262, ECMA-402 and the DOM, URL, Encoding, Fetch and
  HTML standards. **No probe was run**: the DOM has no implementation on the
  machine the audit ran on, and Intl under Node was not instrumented. The
  Python and Rust enumerations set a higher bar (a syscall probe, then
  source); these verdicts rest on reading alone, as the 2026-12-28 ones do.
- **Withheld by default.** A name is granted only where an existing ruling
  covers every member that reaches outside the program: host locale, time
  zone and clock are `host_info_read`; the storage objects are
  `browser_storage_read` / `browser_storage_write`. Where granting would
  need a boundary no ruling names for JavaScript (a response body as
  `net_recv`, worker messages as `ipc_*`, a worker's or a WebSocket's
  construction as `net_send`, WebAssembly as a `code_execution` sink), the
  name is withheld and the missing ruling is its reason.

## Verdicts

| Name | Verdict | Members and reason |
|------|---------|--------------------|
| `Intl` | granted | `getCanonicalLocales` and `supportedValuesOf` answer from the implementation's own tables. The nine service names are rowed `host_info_read` under it: three may be called without `new`, and a type backend names a construction the syntax left unnamed this way. |
| `Intl.Collator` | granted | Construction rowed `host_info_read`. `compare`, `resolvedOptions` compute on what it captured; `supportedLocalesOf` answers from the implementation's tables. |
| `Intl.DateTimeFormat` | granted | Construction rowed (locale and time zone). `format`, `formatToParts` rowed: with no argument each reads the clock, and a call states no argument count. `formatRange`, `formatRangeToParts`, `resolvedOptions`, `supportedLocalesOf` not rowed. |
| `Intl.DisplayNames` | granted | Construction rowed. `of`, `resolvedOptions`, `supportedLocalesOf`. |
| `Intl.ListFormat` | granted | Construction rowed. `format`, `formatToParts`, `resolvedOptions`, `supportedLocalesOf`. |
| `Intl.Locale` | granted | The construction parses the tag it is given and reads no default. `maximize`, `minimize` use the likely-subtags table; the rest are the tag's fields. |
| `Intl.NumberFormat` | granted | Construction rowed. `format`, `formatToParts`, `formatRange`, `formatRangeToParts`, `resolvedOptions`, `supportedLocalesOf`. |
| `Intl.PluralRules` | granted | Construction rowed. `select`, `resolvedOptions`, `supportedLocalesOf`. |
| `Intl.RelativeTimeFormat` | granted | Construction rowed. `format` and `formatToParts` take the value and the unit; neither reads a clock. |
| `Intl.Segmenter` | granted | Construction rowed. `segment`, `resolvedOptions`, `supportedLocalesOf`. |
| `Intl.Segments` | granted | `containing`, `[Symbol.iterator]`, over the string given. |
| `Intl.SegmentIterator` | granted | `[Symbol.iterator]`; `next` is `Iterator`'s. |
| `Intl.DurationFormat` | withheld | Not declared in the library read (TypeScript 5.9.3). Its construction is rowed `host_info_read` from ECMA-402; its members were not listed, so no grant. |
| `DisposableStack` | granted | `use`, `adopt`, `defer`, `move`, `dispose`, `[Symbol.dispose]`: each holds or runs a callback or disposer the caller gave. |
| `AsyncDisposableStack` | granted | As `DisposableStack`, with `disposeAsync` and `[Symbol.asyncDispose]`. |
| `SuppressedError` | granted | `error`, `suppressed`. |
| `Disposable` | granted | `[Symbol.dispose]` runs the object's own code. |
| `AsyncDisposable` | granted | `[Symbol.asyncDispose]` runs the object's own code. |
| `Iterable` | granted | `[Symbol.iterator]` returns the object's own iterator. |
| `AsyncIterable` | granted | `[Symbol.asyncIterator]` returns the object's own iterator. |
| `ArrayLike` | granted | `length` and the indexed elements. |
| `ArrayBufferView` | granted | `buffer`, `byteLength`, `byteOffset`. |
| `ConcatArray` | granted | `length`, `join`, `slice`. |
| `IArguments` | granted | `length`, `callee`, the indexed arguments, `[Symbol.iterator]`. |
| `TemplateStringsArray` | granted | `raw`. |
| `RegExpMatchArray` | granted | `index`, `input`, `groups`, `indices`. |
| `RegExpExecArray` | granted | `index`, `input`, `groups`, `indices`. |
| `RegExpIndicesArray` | granted | `groups`. |
| `PropertyDescriptor` | granted | The descriptor's fields; `get` and `set` are functions the program holds. |
| `TypedPropertyDescriptor` | granted | As `PropertyDescriptor`. |
| `ProxyHandler` | granted | The 13 traps, each the caller's own function. |
| `PromiseWithResolvers` | granted | `promise`, `resolve`, `reject`. |
| `ReadonlySetLike` | granted | `keys`, `has`, `size`. |
| `Function` | withheld | Owner ruling 2026-12-28: `new Function(code)` evaluates source. |
| `GeneratorFunction` | withheld | Its constructor builds a function from source text, as `Function`'s does. |
| `AsyncGeneratorFunction` | withheld | As `GeneratorFunction`. |
| `ImportMeta` | withheld | Declared empty by the language; its members are the host's or the bundler's, and `import.meta.resolve` under Node walks the package files. |
| `URL` | granted | 13 instance members; `canParse`, `parse`, `createObjectURL`, `revokeObjectURL` (the page's own table of object URLs). |
| `URLSearchParams` | granted | 14 members over the query string given. |
| `TextDecoder` | granted | `decode`. |
| `TextDecoderCommon` | granted | `encoding`, `fatal`, `ignoreBOM`. |
| `TextEncoder` | granted | `encode`, `encodeInto`. |
| `TextEncoderCommon` | granted | `encoding`. |
| `AbortController` | granted | `signal`, `abort`. |
| `AbortSignal` | granted | `aborted`, `reason`, `throwIfAborted`, `onabort`, its own `addEventListener` / `removeEventListener`; static `abort`, `any`, `timeout` (a timer). |
| `Event` | granted | 18 members and the constructor. `timeStamp` rowed `host_info_read` (a clock value). |
| `UIEvent` | granted | `detail`, `view`, `which`, `initUIEvent`. |
| `KeyboardEvent` | granted | The key's fields, `getModifierState`, `initKeyboardEvent`. |
| `NodeList` | granted | `length`, `item`, `forEach`, the iterators. |
| `NodeListOf` | granted | `item`, `forEach`, the iterators. |
| `MutationObserver` | granted | `observe`, `disconnect`, `takeRecords`. |
| `Storage` | granted | Every member rowed: `setItem`, `removeItem`, `clear` write; `getItem`, `key`, `length` read. |
| `localStorage` | granted | A `Storage`, rowed under the global's name. |
| `sessionStorage` | granted | A `Storage`, rowed under the global's name. |
| `CustomElementRegistry` | granted | `define`, `get`, `getName`, `upgrade`, `whenDefined`. |
| `customElements` | granted | The page's `CustomElementRegistry`, named by its global. |
| `Node` | withheld | The tree: `appendChild` or `insertBefore` of a script, an image, a link or a frame starts a fetch or runs code, depending on the node. |
| `ParentNode` | withheld | The tree: `append`, `prepend`, `replaceChildren` insert as `Node.appendChild` does. |
| `ChildNode` | withheld | The tree: `after`, `before`, `replaceWith` insert. |
| `Element` | withheld | The tree: `setAttribute` of `src` or `href` can start a fetch; `insertAdjacentHTML` writes markup (a `dom_injection` sink not rowed on this type). |
| `HTMLElement` | withheld | The tree: `click` on an anchor navigates and on a submit button sends a form. |
| `HTMLTextAreaElement` | withheld | The tree, as every element type. |
| `Document` | withheld | The tree: `write`, `open`, `createElement`, and the cookie, location and referrer properties rowed under the global `document`. |
| `DOMTokenList` | withheld | The tree: it writes an element's attribute, and a link's `relList` can start a fetch. |
| `EventTarget` | withheld | The base of every event source: `addEventListener` on a value typed so may be a WebSocket's or a Worker's receive. |
| `XMLHttpRequest` | withheld | Send side rowed. Receive side (`getResponseHeader`, `getAllResponseHeaders`, the response properties, the load handlers) not rowed. |
| `XMLHttpRequestUpload` | withheld | With `XMLHttpRequest`. |
| `WebSocket` | withheld | `send` and the message handlers rowed. The construction (opens the connection) and `close(code, reason)` (sends a reason) not rowed. |
| `Body` | withheld | `text`, `json`, `arrayBuffer`, `blob`, `bytes`, `formData` read what the far side sent. Not rowed: not ruled `net_recv` for JavaScript. |
| `Response` | withheld | With `Body`. |
| `Request` | withheld | With `Body`. |
| `Headers` | withheld | `get`, `getSetCookie`, `has`, the iterators on a response's headers read what the far side sent. |
| `Blob` | withheld | On a `File`, `text`, `arrayBuffer`, `bytes`, `stream` read a file the user picked. |
| `ReadableStream` | withheld | A read is whatever the stream's source is. |
| `ReadableStreamDefaultReader` | withheld | With `ReadableStream`. |
| `ReadableStreamDefaultController` | withheld | With `ReadableStream`. |
| `Worker` | withheld | `postMessage` and the message handlers pass data between execution contexts; the construction fetches a script and runs it. Not ruled. |
| `SharedWorker` | withheld | With `Worker`. |
| `MessagePort` | withheld | With `Worker`. |
| `self` | withheld | The global object: its members are the whole platform. |
| `window` | withheld | The global object. |
| `globalThis` | withheld | The global object. |
| `WebAssembly` | withheld | `compile` and `instantiate` run code they are given; the streaming forms take a response. Not ruled. |

Not in the table, and no module a call names: the library's type aliases
(`Partial`, `Awaited`, ...), its option bags and result records with fields
only (`ErrorOptions`, `PromiseFulfilledResult`, ...), and the global
functions (`parseInt`, `encodeURIComponent`, ...), for a bare call of which
no edge names a module. Not read at all: every DOM type not in the table,
the Node types, and the decorator context types of `lib.decorators.d.ts`.

## What the rows do not report

- `new Intl.X()` through a longer path (`new window.Intl.Collator()`) or
  through a variable the file binds (`const I = Intl; new I.Collator()`)
  writes no edge.
- `Intl.DateTimeFormat.format` is reported whatever it is given, because a
  call edge states no argument count; only the no-argument form reads the
  clock.
- A storage key read or written as a property (`localStorage.token`) is the
  same read or write and is no call.
- `Event.timeStamp` and `Storage.length` are property reads on a typed
  receiver: rowed, and reached only where an edge names the type.

## Measurement

Completed calls (a call whose module the scip-typescript backend stated)
that name a DOM type with no grant, on three repositories, before and after
these grants:

| Repository | Completed calls | Ungranted DOM, before | Ungranted DOM, after |
|------------|-----------------|-----------------------|----------------------|
| zustand | 683 | 6 (0.9%) | 5 (0.7%) |
| rxjs | 2,186 | 147 (6.7%) | 115 (5.3%) |
| vite | 3,445 | 291 (8.4%) | 180 (5.2%) |

Both columns are of the surveys taken on 2026-12-28, classified by the
catalogue before and after. Fresh surveys with the analyzer change give the
same 115 of 2,186 on rxjs and 179 of 3,444 on vite: one construction through
`window` is now an edge of the syntax arm's, the two calls on the value it
binds are named by that arm, and `new Intl.DateTimeFormat()` in vite's
logger is a `host_info_read` it was not. (zustand's checkout no longer has
its dependencies installed, so a fresh survey of it completes 208 calls, 5
of them ungranted.) Completed calls naming an ungranted name of the
language itself: zustand 0, rxjs 1 (`Function`), vite 15 (`Function` 12,
`ImportMeta` 3), from 0, 1 and 16.

What is left ungranted, most frequent first. rxjs: `Node` 23, `ParentNode`
19, `Element` 11, `XMLHttpRequest` 11, `ReadableStreamDefaultController` 10,
`ReadableStream` 6, `Worker` 4, `HTMLElement` 4, `DOMTokenList` 3, `Body` 3,
`WebSocket` 3, then 12 names with one or two calls each. vite: `self` 42,
`Worker` 25, `Element` 18, `Node` 16, `MessagePort` 15, `DOMTokenList` 14,
`Headers` 8, `Body` 8, `ParentNode` 6, `WebSocket` 6, `WebAssembly` 4, then
9 names with three or fewer.

The share falls by what was granted; what remains is the withheld list. For
rxjs and vite, the types that make up 90% of the ungranted calls measured
before are each in the table above, granted or withheld.
