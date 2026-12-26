<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# What `verify-claims` can and cannot see

`hypergumbo verify-claims` answers security claims about a repository — *"no
environment value reaches a log sink"*, *"nothing read from the network reaches
a subprocess"* — and it is meant to be run in CI, where a passing exit code is
an assertion someone will rely on.

**This page is the scope of that assertion.** Everything here is a limit the
analysis knows about and declares. It is published for the reason AGENTS.md
requires of every status claim in this project: *explicit gaps over implicit
completeness.* If you are gating a pipeline on this tool, read the exit-code
contract and the caveat vocabulary; if you are reading a report, read *"What a
clean verdict does not mean"*.

## The verdict ladder, and the exit code you must not treat as success

| verdict | meaning |
|---|---|
| `confirmed` | The claim held everywhere the analysis could look. |
| `confirmed_with_caveats` | The claim held, **and something a reader has to see** qualified it. Every instance names its subject; the kinds are listed below. |
| `violated` | At least one flow or boundary chain contradicts the claim. |
| `inconclusive` | The analysis could not check the claim. **Not a pass.** |

Exit codes, in precedence order — the first that applies wins:

| code | condition |
|---:|---|
| `2` | **bad input**, before any verdict: a claims file that is missing, unreadable, fails validation or holds no claims, a `--input` map that is missing, a directory or not a usable behavior map (a record field of the wrong type included), a catalogue that does not load, a bad argument |
| `1` | any `violated` |
| `4` | any `inconclusive` (and no violation) |
| `3` | any `confirmed_with_caveats` (and none of the above) |
| `0` | everything `confirmed`, no caveats |

Bad input never combines with a verdict: the run stops before any claim is
checked.

**Exit 4 is not a pass: the claim was not checked.** It is the one most often
mistaken for success in a shell pipeline. The verdict says why after
`NOT CONFIRMED:`. The commonest cause is a call into a library no catalogue
row classifies (hypergumbo's own rows cover the standard library): declare
what the library does in a file under `$XDG_CONFIG_HOME/hypergumbo/io_primitives.d/`
(`hypergumbo catalog-inventory --guide`), or vouch for a community file
`hypergumbo init-catalogs` copied there by deleting its `provenance: community`
line. The other causes: a language with no I/O or taint catalogue, or whose
analyzer produced no calls; an analysis that found no calls at all; a claim
with no constraint it can check.

**A gate written `verify-claims … || exit 1` fails on exit 3.** That is
deliberate and fail-closed. If you want caveated verdicts to pass, accept `3`
explicitly — do not widen the gate to "anything non-zero is fine", which would
also swallow `1`, `2`, `4`, `70` and `75`.

Three codes are not verdicts and are the same for every hypergumbo command:

| code | condition |
|---:|---|
| `70` | a crash inside hypergumbo itself (`hypergumbo: internal error: …`, "This is a bug") |
| `75` | the run stopped out of memory (`hypergumbo: error: stopped: out of memory …`): the headroom fell below `HYPERGUMBO_MIN_MEMORY_MB`, or an allocation failed; no claim was checked |
| `141` | broken pipe: the reader of stdout or stderr went away (`… \| head`, `… 2>&1 \| head`) |

So `1` means a violated claim and nothing else; a crash and a broken pipe both
exited `1` until hypergumbo gave them codes of their own.

## The caveat vocabulary

A `confirmed_with_caveats` verdict carries `caveats[]` in the JSON envelope,
each with a `kind`. These are the kinds the tool can emit:

| `kind` | what it tells you |
|---|---|
| `user_supplied_sanitizer` | A sanitizer **that did not ship with hypergumbo** — from `--taint-sanitizers`, the claims file's `extra_catalogs:`, or your `taint_sanitizers.d/` — is credited with removing a flow that would otherwise have been reported. The tool cannot check that assertion; it takes that file's word that the named function neutralises the taint. |
| `displaced_shipped_entry` | A catalogue entry hypergumbo ships was **replaced** by one the repository supplied, and the replaced entry is the kind that could have produced evidence for *this* claim. |
| `unmatched_user_row` | A source row for this claim's label or a sink row for its zone, in a catalogue file **a flag or the claims file named for this run**, matched no call, and its name could not be verified: either calls of that name exist under another module, or nothing in the repository calls or declares it. A misspelling and a function the repository does not use look the same, so the verdict names the row. Not raised for a row whose function is declared and never called, for a method row called only on receivers of unknown type (`unknown_receiver_scope` names it), for a row in your own `taint_*.d/`, or for a sanitizer; `unmatched_user_rows` in the envelope lists every unmatched row with its `standing`. |
| `opaque_boundary` | The claim held everywhere the analysis could see, and at named call sites control passes to something the analysis cannot follow: a **launched program** not in the edge set, or a call to a sink hypergumbo ships for evaluating data as code or writing it into the page as markup (`eval`, `window.eval`, `document.write`, `document.writeln` in JavaScript/TypeScript), whose evaluated code or written markup — a `fetch`, an `<img src>` request — is in no edge. Beside a module the I/O catalog could not classify, the verdict stays `inconclusive` instead. |
| `untyped_receiver` | Named call sites reach a method the catalogue declares **for this boundary** through a receiver whose type could not be determined — e.g. `sock.sendall(payload)` where `sock` is an unannotated parameter. The flow could be neither constructed nor ruled out. Sites whose method name the catalogue lists in `ambiguous_names` (a known collision with a common non-I/O method: `str.replace`, `dict.get`) are still disclosed, but listed last, named in a clause of their own and carried in `known_collisions`. |
| `accessor_name_receiver` | A receiver's type was inferred from a declared relation-accessor **name** (an ORM relation such as `user.orders`) rather than from a typed object, so the calls on it are typed but rest on the name. Without this the sites would silently leave the `untyped_receiver` count. |
| `unknown_receiver_scope` | The scope statement for the whole verdict: a clean result is **closed-world over the receivers the analysis could type**, reported with a count, a denominator and the distinct method names. Unlike the row above it is not boundary-scoped, because matching a method *name* against a catalogue is exactly what an untyped receiver makes meaningless. |
| `community_typed_receiver` | Some method calls are on receivers whose type a **community** `library_signatures` file gives as a library result. The calls were classified by that type, but nobody vouches for a community file, and without it those receivers would be counted under `unknown_receiver_scope`: so a clean verdict keeps a caveat, with the count, the denominator, the distinct method names and the files. Not boundary-scoped, and raised on both arms. It counts every receiver of such a type, including one the code's own constructor typed. To vouch for a file, delete its `provenance: community` line. |
| `analyzer_method_call_blind` | The verdict rests on a language whose analyzer **cannot see external instance-method calls at all**. Declared, not inferred. |
| `analyzer_suppressed_methods` | The verdict rests on a language whose analyzer deliberately declines to model some method names, and the catalogue declares some of those names as I/O sinks. |
| `analyzer_construct_blind` | The verdict rests on a language whose catalogue declares rows that source reaches by a construct which is **not a call**, so the analyzer emits no edge for them at all. Declared and dated, and derived against the shipped catalogue at render time, so the rows named are the ones your catalogue actually carries. **No language declares one as of 2026-09-10** — the only entry there has ever been was javascript's handler assignment (`ws.onmessage = handler`), retired when the analyzer learned to emit the registration edge — so this caveat cannot currently appear on any verdict. It is documented because the shape recurs: the next analyzer to meet a catalogued row reached only by a construct it does not model declares it here rather than leaving the verdict silently closed-world. |
| `unreached_sink_shapes` | The claim's sink zone is `code_execution` or `dom_injection`, and in a language present in the repository some shapes of that zone emit no call edge — `new Function(s)`, a string `setTimeout`, an `innerHTML` assignment. The verdict holds for the sinks the analysis could see and names each shape it could not. (A language with **no** sink in the zone withholds the verdict instead: `inconclusive`.) |
| `sink_before_source_only` | Every flow found for the claim has each sink call on an earlier line than its source in the same function, so the walk did not run and the flows are reported without carrying the verdict. See "A sink written before its source is ordered by its line, unless it runs later". |
| `higher_fidelity_available` | A higher-fidelity analyzer for a language in this repository is **installed on this machine and was not used** (e.g. rust-analyzer without `--backend rust-analyzer`). |

## What a clean verdict does not mean

### The catalogue is stdlib-scoped, on purpose

The shipped `io_primitives` catalogues cover **standard-library I/O only**, and
third-party libraries are **not** detected transitively. `requests`, `httpx`
and `urllib3` have zero rows in the Python catalogue. The reason is structural
rather than a backlog: hypergumbo analyses *your* repository, not
`site-packages`, so there are no edges into a third-party client's internals to
follow down to the stdlib call it eventually makes.

If your project's egress goes through a third-party client the tool ships no
rows for, a claim about the network boundary will be clean because the tool
never saw the call. Eight community overlays ship in the wheel and load by
default — Python HTTP clients and web/ORM, Go web frameworks and x/sys+gRPC,
Elixir web and DB, Haskell network and extras, SwiftNIO and logging — and every
run that uses them says so on stderr, because hypergumbo does **not** vouch for
those rows (see [CATALOGUES.md](CATALOGUES.md), or `hypergumbo catalog-inventory --guide`). They make third-party egress *visible*; they never
license a clean verdict, so a call they classify still counts as unexamined and
no claim is confirmed on their strength. For anything they do not cover, supply
your own overlay in `$XDG_CONFIG_HOME/hypergumbo/io_primitives.d/` or via
`--io-primitives`; `--no-default-overlays` omits the shipped ones.

### A language with no taint catalogue is not verified

Every run prints the languages it has no taint-flow catalogue for:

> *Note: no taint-flow catalog for language(s): … Claims touching these
> languages are NOT actually verified — taint-flow has no sources/sinks to
> trace. Treat 'confirmed' verdicts on these languages as inconclusive.*

Read it. A repository that is 90% one of those languages produces a clean
verdict that means almost nothing.

Such a language also **withholds** a clean verdict from every taint claim over
built-in labels (`untrusted_input`, `host_secret`, …), since any language can
produce that data. A label **your own source catalogue declares** is scoped
instead: a no-catalogue language counts against it only if the
label is declared there, or code the flow can be in calls into it directly. A
verdict that set a language aside names it in its details. The scoping trusts
your catalogue's list of languages: a label declared only in python says the
flow cannot start anywhere else.

### A `module_completeness` grant in your overlay turns a gate OFF

An overlay entry marked `completeness: complete` is a **closed-world claim**:
it asserts that an unmatched call into that module is an examined negative, and
it disables the uncovered-module gate for it. It is the most powerful line you
can write in an overlay. Every grant is disclosed **by module name** in the
run's provenance output, not merely as the file it came in — check that list
against what you meant to claim.

**What a grant is, from the ground.** Think of the I/O catalogue as a table
with one row per library call the checker knows about, and a column saying
what that call does to the outside world: filesystem, network, process launch,
environment, or nothing. A call with no row is not "no I/O". It is a missing
cell, and one missing cell anywhere on a reachable path blocks a `confirmed`
verdict, because a security claim that treats silence as innocence is
worthless: a dependency can do anything. A `module_completeness` grant is the
fill-in rule for one module, written by a person and dated: *for every call
into this module that has no row, read the cell as "no I/O", because I looked
and the rows are the whole list.* Nothing checks a grant. It is trusted as
written, which is why the shipped catalogues grant only modules whose entire
public surface is computation over values already in memory, and why the
header of hypergumbo's own overlay records a six-line overlay whose single
grant for `telnetlib` turned a program that writes an API key into a telnet
session from `inconclusive` to `confirmed`.

**What a grant covers.** A grant names an owner path and vouches for that path
and for the **types defined at it**, never for a child module or package. A
grant on `numpy` answers for `numpy.ndarray`, because the audit that read
`numpy` read its classes, and says nothing about `numpy.linalg`, a different
module with its own surface; a grant on Go's `os` answers for `os.File` and
not for `os/exec`. Audit accordingly: "complete" includes the methods of the
module's types, and a type that performs I/O needs rows at the type key.

A grant answers for its types only when its row says the types were read, with
the date: `types_read: "2026-12-14"` beside `retrieved:`. A grant without that
line, which is every grant written before the rule, still answers for the
module's own name alone. Add the line when you have read the module's classes,
not before.

How the gate tells a type from a child module is decided per language from
facts the tool already holds. Read today: the producer's statement (scip-python marks a call on a
type with the module the type is defined at) and Go's spelling (`os.File` is a
member of `os`, `os/exec` a package). Not read yet: a statement from the
tree-sitter Python arm, and Python's standard-library list, which names
top-level modules only. Where none applies, the slot must be granted
exactly.

The **shipped catalogues make the same claim** — python's `module_completeness`
block carries over a hundred dated audits — and a clean verdict that rests on
one says so: the provenance block's `load_bearing_grants` (and the
`NOTE: the coverage gate PASSED these modules on completeness grants` lines in
text mode) name, per language, the modules your code called into that no row
classified and a grant declared examined. Every confirmed verdict in the run
rests on them. It lists only what *this* run's gate passed on, shipped or
overlay, so it stays short; the full audit list, with dates, is the
catalogue's `module_completeness` block.

A grant in your overlay for a **dependency whose source was not analysed**
(installed dependency source is not parsed by default) still
confirms: it is your dated vouch. The verdict says so. Its `details` end with
"Rests on an overlay's module_completeness grant for module(s) whose source this
analysis did not read (…): the dependency source was not traced", and the
provenance row lists those modules under `untraced_vouched`. Without such a
grant, a call into untraced dependency source keeps the verdict `inconclusive`,
and the reason names it as untraced dependency source.

### A source outside any walked function is never data-flow adjudicated

The value walk that adjudicates a flow inside one function is **intraprocedural**. Its guard is "is the source's
enclosing symbol a function we built a CFG for", and a value read at **module
top level** has no enclosing function — its source anchor is the file itself.
Such a flow comes out `analysis_method: structural` no matter how good the
extractor is, and no per-language capability improvement can change that. It is
a property of the analysis, not a wiring gap.

It is not a rare shape. On the five-repository census in
[measurement 0005](measurements/0005-taint-precision-after-vocabulary-split.md)
(caddy, mitmproxy, poetry, express, apollo-server), **10 of 37 reported
situations (27.0%) and 17 of 170 rows (10.0%)** were anchored on a file rather
than a function, and **every one of them was labelled `structural`**. The
concentration is very uneven — express 3 of 3, caddy 0 of 16 — because
module-level configuration reads are idiomatic in JavaScript and Python and
rare in Go.

`dataflow_coverage` publishes capability per **language**. This limit is
per-**flow** and applies to every language equally.

### A value the walk loses through an unfollowed construct withholds the verdict

A taint verdict that finds no flow is clean only if the analysis followed the
value wherever it went. Some constructs carry it where neither the §3a walk
nor the call graph goes. An analyzer can stamp such a call site
`unfollowed_construct`; when the walk sees a source's value reach one, every
clean verdict on that source's **label** reads `inconclusive`, naming the
sites. The scope is the label, not the claim's zone: where the value went is
exactly what is unknown. A non-production source counts only under
`--include-non-production-sources`, as a flow from it would.

C stamps four: a call to a project function that writes through a
pointer parameter (`set_pass(p, &g_conf)`), a copy into memory the function
does not own (`snprintf(config->user, ...)`, `strcpy(g_buf, p)`), a call to a
function-like macro the file can see (`DBG(...)`), and arguments in a project
function's `...` tail. Measured on torsocks: its getenv'd SOCKS5 password is
copied into a global and sent from another function, and its pid/time
username is written into a pointer parameter; `host-secret-no-network`,
`host-secret-no-logging` and `host-description-no-network` read
`confirmed_with_caveats` and are now `inconclusive`. crun, tmate and redis
moved no verdict. A plain ASSIGNMENT into such memory (`g_secret = p;`,
`c->pass = p;` through a pointer parameter) is not a call, so each C function
records its own such lines instead (`meta.non_local_store_lines`) and they are
read the same way: `g_secret = getenv("K")` in one function and a send of
`g_secret` from another reads `inconclusive`, not `confirmed`. On crun, tmate
and redis about 29% of functions record one; no verdict there moved.

Following the value through each construct is separate work (out-parameter
summaries, cross-function global state, macro expansion, variadic tails).
When one lands, its construct stops withholding.

### A walk over a value another name may reach withholds the verdict

The §3a walk follows a value through the names that reaching definitions
connect; it does not know which other names refer to the same object. So in

```go
s := []string{""}
t := s
t[0] = os.Getenv("API_KEY")
fmt.Println(len(t))
os.WriteFile("o.txt", []byte(s[0]), 0o600)
```

the walk follows `t`, finds it only in `fmt.Println`, and cannot see `s[0]`.
Such a walk does not remove the flow. When the walk exhausts every route it
can follow but relied on a definition another name may reach, the flow is
**withheld**: neither removed nor reported, and a `confirmed` or
`confirmed_with_caveats` verdict on a claim with the same source label **and
sink zone** reads `inconclusive` (exit 4). A definition counts when it is

- an in-place store into the variable: an element, field or dereference
  target (`t[0] = …`, `b.f = …`, `*p = …`, `t[0] += …`), read from the
  assignment's target node;
- a definition that also reads the variable (`s = append(s, k)`, `s += k`);
- a variable whose address the function takes anywhere (`&buf`), including
  a Go method value or call through a pointer receiver: `get := t.Get` or
  `t.Get()`, where `Get` is declared `func (b *Box) Get()`, takes `&t`, so
  `get := t.Get; t = Box{v: secret}; write(get())` reads `inconclusive` (exit
  4), not `confirmed`. A value receiver (`func (b Box) Get()`) copies `t` when
  `t.Get` is evaluated and keeps the refutation. Method names are matched by
  name over the repository's own declarations, so a pointer-receiver method
  of a type declared outside the repository (`u.String` on a `url.URL`) is
  not seen;
- a variable mentioned by a form that reads it later than where it is
  written: a closure, arrow function, local function or method, a Python
  `lambda` or generator expression, a JavaScript / TypeScript class field
  initialiser.

A closure is read when it RUNS, so a definition placed after it reaches its
read: `const get = () => x; x = process.env.K; console.log(x);
fs.writeFileSync("o.txt", get())` reads `violated` (exit 1), not withheld. The
same holds for a block body, a TypeScript arrow and a Python `lambda`, measured
on that shape. A Rust `|| x` and a Java `() -> x` gain the same read; their
verdict on that shape was already `violated`, because the walk escapes at the
print call.

The same walk earns no `sanitized` credit when a sanitizer sits in the
source's own function: `t[0] = decrypt(ct); write(encrypt(t[0])); write(s[0])`
reads `violated`, not sanitized. A non-production source counts only under
`--include-non-production-sources`, as a flow from it would.

Where it shows: the verdict's `details` ("… each relied on a value another
name may reach (host_secret from os.Getenv stored into `t` at main.go:11), and
the walk does not follow aliases …"), the per-verdict `withheld_flows` count,
`dataflow_coverage.flows_withheld_by_walk`, `dataflow_coverage.walk_verdicts.withheld`,
and the text footer line "Flows WITHHELD by the walk this run: N."

Known limits, measured on the shapes they name:

- **A real copy the syntax cannot tell from an alias is withheld too.**
  Python `t = s[:]; t[0] = secret; send(s[0])` (a slice copies) and a Go struct
  value copy `b := a; b.F = secret; write(a.F)` both read `inconclusive`
  (exit 4, `withheld_flows: 1`) where they read `confirmed_with_caveats` (exit
  3) and `confirmed` (exit 0) before; the value never reaches the sink in
  either.
- **Every in-place store withholds, alias or not.** A function that stores the
  secret into a fresh local container and only prints it withholds the same
  way: the rule asks whether the walk relied on an exposed definition, not
  whether a second name was found.
- **Not seen:** a store made by a call the walk treats as terminating:
  `buf = io.StringIO(); print(x, file=buf); sock.sendall(buf.getvalue().encode())`
  reads `confirmed_with_caveats` (exit 3) with the flow removed, because the
  `builtins.print` summary terminates whatever `file=` names.
- **A JavaScript / TypeScript `static` field initialiser counts as a capture
  scope** although it runs where it is written: `class K { static v = x; }`
  followed by `x = secret` and a write of `K.v` reads `inconclusive` (exit 4)
  where the same function with `static v = ""` reads `confirmed` (exit 0).
- **A value a helper returns through an alias is withheld, not reported.**
  The walk that decides whether a source's value reaches a function's
  `return` (and so is lifted into its callers) follows names too. In
  `def load(): s = [""]; t = s; t[0] = os.getenv("K"); print(len(t)); return s`,
  with a caller that writes `load()[0]` to a file, it follows `t` and never
  reaches `return s`. When that walk relied on an exposed definition and
  reached no return, the lift is TENTATIVE: it is made only into a return
  statement that names a variable of the exposed one's alias group (the names
  a call-free statement of the function connects it to: `t = s`,
  `t := obj.items`, `p := &buf`), callers are seeded as usual, and every flow
  that descends from it is withheld: a `confirmed` or `confirmed_with_caveats`
  verdict on its (label, sink zone) reads `inconclusive` (exit 4), and the
  details say "… stored into `t` at app.py:7, so load returns it only if
  another name holds it". The Python and Go versions read `confirmed` (exit 0)
  before; the control that stores into `s` itself (`s[0] = os.getenv("K")`)
  reads `violated`, as before. A tentative flow is never reported as a
  violation, because the analysis did not find that the returned object holds
  the value. Not seen: a name that gets the object from a call (`s :=
  wrap(t)`), since a call is not followed into the group; a return that names
  no variable of the group (`return 0`) is not lifted. The group is
  flow-insensitive and also joins the right-hand side of a field store
  (`cmd.Dir = tmpDir` puts `tmpDir` in `cmd`'s group), so some tentative lifts
  return an unrelated value. Measured on 39 repositories with the generic
  claims: 879 functions read a source, rely on an exposed definition and reach
  no return; 107 helpers lift tentatively; no verdict moved (none was
  confirming); `flows_withheld_by_walk` rises by 156,524, counted per
  source/sink pair without collapsing (141,401 of them in nats-server).
- **The value comes back in every result position it was stored into.** A Go
  helper that stores the secret into the object it returns first and returns
  the secret second (`a.key = k; return a, k`), called as `mApp, _ :=
  NewApp()` and followed by a write of `mApp.key`, read `confirmed` (exit 0)
  with the flow removed, because the lift recorded only the second slot. The
  lift now records the positions that name the walk's reaching variable AND
  any variable the value was stored into on its way (an exposed definition on
  its route), and that caller reads `violated`. An heir that is not a store
  target (`v, err := f(secret)` makes `err` one) still adds no position.
- **A value that reaches an unfollowed construct through an alias withholds
  the verdict.** The pass behind "A value the walk loses through an unfollowed
  construct withholds the verdict" applies the same rule: when its walk relied
  on an exposed definition and did not see the value reach a construct, each
  construct whose statement uses a name of that variable's alias group is an
  escape. C's `char **t = box; t[0] = getenv("PASS"); set_pass(box[0],
  &g_conf)` and `char **pp = &p; *pp = getenv("PASS"); set_pass(p, &g_conf)`
  read `confirmed` (exit 0) before and `inconclusive` (exit 4) now, naming the
  site "(stdlib.getenv, if a name the walk does not follow holds `t`)".
- Java, C and Rust carry the same rule, but none of the measured alias shapes
  produced a refutation in those languages to begin with: their walks escape
  at the print call, which has no terminating summary.

### A sink written before its source is ordered by its line, unless it runs later

When every sink call of a flow sits on an earlier line than the source call in
the same function, the walk does not run, and the flow cannot hold a claim at
`violated`: it is reported as evidence under the caveat
`sink_before_source_only`, and the verdict reads `confirmed_with_caveats`
(exit 3), or `inconclusive` (exit 4) when another gate also withholds it.

A sink inside a nested function (a closure, arrow function or `lambda`) is not
ordered by its line when a definition made on or after the source's line
reaches that function's reads: the function runs when it is called, and a
definition placed after it reaches what it reads (see the section above). The
walk then runs and decides. So

```go
k := ""
defer func() { os.WriteFile("o.txt", []byte(k), 0o600) }()
k = os.Getenv("API_KEY")
fmt.Println(len(k))
```

reads `violated` (exit 1); it read `confirmed_with_caveats` (exit 3) before.
Measured the same way, each `confirmed_with_caveats` or `inconclusive` before
and `violated` (exit 1) after: Go `defer run(func() { … })` and
`go func() { … }()`; Python `atexit.register(lambda: …)` and
`stack.callback(lambda: …)` on a `contextlib.ExitStack`.

Line order stands, measured `confirmed_with_caveats` (exit 3) before and after,
for:

- a deferred **direct** call, `defer os.WriteFile("o.txt", []byte(k), 0o600)`
  above `k = os.Getenv("API_KEY")`. Go evaluates a deferred call's arguments
  at the `defer` statement, so this writes the value `k` held there, not the
  secret. A `go` statement's arguments are evaluated the same way.
- a deferred closure that reads nothing defined on or after the source's line
  (`m := "static"; defer func() { os.WriteFile("o.txt", []byte(m), 0o600) }()`).
- a closure invoked where it is written: `func() { … }()`, `(() => { … })()`,
  `(lambda: …)()`, `(|| …)()`. It has run before the assignment below it. An
  `async` or generator function invoked that way, and a closure a `defer` or
  `go` statement invokes, are not invoked in place.

Already correct before, measured `violated` (exit 1) before and after: a
Python `finally:` block (it is written after its `try` body, so line order is
execution order), and JavaScript `process.on("exit", () => …)` and
`promise.then(() => …)` (the analyzer makes each arrow function its own
symbol, so the flow is call-graph reachability, `walk_blocked_by:
cross_function`, not an ordered walk).

Known limits, measured on the shapes they name:

- **A function registered by name is not followed.** A Python local
  `def flush(): open("o.txt", "w").write(k)` registered with
  `atexit.register(flush)` above `k = os.environ["API_KEY"]` reads `confirmed`
  (exit 0) with no flow, before and after. The call graph holds a `references`
  edge from the enclosing function to `flush`, not a call, and taint
  reachability follows calls only. This is not line order: the flow is never
  found. Measured on Python only.
- **Rust `Drop` is not followed.** A `Drop::drop` that writes a field the
  function filled with the secret reads `confirmed_with_caveats` (exit 3) with
  no flow (caveats `analyzer_suppressed_methods`, `higher_fidelity_available`):
  the drop runs at the end of the scope through no call in the source.
- **A closure stored and called before the assignment reads late.** The rule
  asks whether a later definition reaches the closure, not when the closure is
  called, so `f := func() { os.WriteFile("o.txt", []byte(k), 0o600) }; f();
  k = os.Getenv("API_KEY")` reads `violated` (exit 1) though the write runs
  first; it read `confirmed_with_caveats` (exit 3) before. The same closure
  called AFTER the assignment, which does write the secret, read
  `confirmed_with_caveats` (exit 3) before and reads `violated` (exit 1) now.

### A partially parsed file is read from the parser's error recovery, and no verdict consults it

When tree-sitter cannot parse part of a file, the analysis carries on from its
error recovery and lists the file in `limits.failed_files` with a reason
starting `partial_parse:`. **No verdict reads that list.** A clean verdict does
not change, gain a caveat or lose its exit code because a file it depends on
parsed only partly. If your claim rests on particular files, check the list
yourself.

A caveat was considered and has not been added, because no rule we
measured tells a verdict that could be affected from one that could not:

- **In C and C++ a partial parse is common.** crun: 65 of 127 C files. sherpa-onnx:
  132 partially parsed files of all languages, even after removing the
  rows that came from the wrong grammar reading a header. A caveat on "any partially parsed file" would sit on almost
  every verdict there.
- **Restricting it to the files a taint walk passes through does not narrow it
  enough.** On crun, the functions reachable from `host_secret` sources span 30
  of the 66 partially parsed files, and every built-in label on crun and on
  sherpa-onnx reaches at least one.
- **The size of the damage does not predict what was lost.** crun's
  `signals.c` and `mount_flags.c` and AFNetworking's `AFURLSessionManager.m`
  are wholly inside an error region, and every function and method in them is
  still extracted. Meanwhile AFNetworking's `AFHTTPSessionManager.h` loses all
  four of its `@property` declarations, and no error node surrounds them: the
  parser misread the `@interface` block and recovered the properties as
  top-level expressions.

What the list is reliable for: which files parsed only partly, and how many
damaged nodes each has. It is not a measure of what the analysis missed in
them.

The phoenix partial parses (112) are all generator templates: `.ex` files full
of `<%= %>` EEx markup, which are not Elixir.

### `analysis_method` is not a confidence score

The label records **how the flow was included**, not how likely it is to be
real:

- `ddg` — the walk confirmed a data dependence;
- `ddg_mixed` — reaching-definition data covered the source function, but the
  walk did not confirm. That covers three different facts, and the finer
  `walk_verdict` field (on every JSON evidence row, and in the text view's
  "§3a walk verdicts" line) says which: `not_attempted` (a guard above the walk
  failed, so it never ran), `escaped` (it ran and lost the value), or
  `refuted` (it ran to exhaustion and found no dependence; such a flow is
  removed, so it never survives into a report). A fourth outcome never
  appears on a row either: `withheld` (it ran to exhaustion over a value
  another name may reach; the flow is set aside and counted, see "A walk over
  a value another name may reach withholds the verdict"). **Most `ddg_mixed` rows never
  ran a walk at all**: on measurement 0007's cohort re-run on 2026-09-22,
  `not_attempted` was 242 of 282 `ddg_mixed` rows (85.8%) by default and 551 of
  625 (88.2%) with `--include-non-production-sources`, two thirds of them
  stopped by `cross_function` (source and sink in different functions, which
  the intraprocedural walk cannot follow by construction);
- `structural` — no reaching-definition data was available.

Measured three times now, on three different populations, `ddg_mixed` scores
**below** `structural` for precision. Do not filter a report by
`analysis_method` expecting to keep the real findings: on measurement 0005,
keeping only `ddg` would have kept 3 flows and discarded **7 of the 8** true
positives.

## What a `violated` verdict is worth

Precision — how many reported violations are real — is measured on real
repositories and published, not asserted. The current figure is
[measurement 0005](measurements/0005-taint-precision-after-vocabulary-split.md):
**21.6% per situation, 10.0% per row** on a five-repository census, adjudicated
against source by four independent readers plus an adversarial pass.

Treat a `violated` verdict as **a place to look**, not as a finding. The
dominant false-positive mechanisms, in order, are: the sink is reached across
the call graph while nothing on the route carries the value; source and sink
merely co-located in one function; and the source value reaching a branch
condition that guards the sink rather than being one of its arguments.

Precision says nothing about **recall**. A repository with one reported flow
and forty real ones scores 100%.

Three caveat kinds ride a `violated` verdict rather than a clean one, because
they qualify a reported finding:

| `kind` | what it tells you |
|---|---|
| `choice_shaped_source` | Some evidence rows are rooted at a source whose value the far side *chose* from a constrained set rather than authored, so the finding can only be a selection, never an injected payload. |
| `withheld_community_sanitizer` | Some reported flows pass through a sanitizer from a **community** catalogue file — third-party rows hypergumbo ships without maintaining — which was not credited. Vouched for, it would have cleared them; the evidence rows name it under `withheld_sanitizers`. To vouch for one, copy its file into `$XDG_CONFIG_HOME/hypergumbo/taint_sanitizers.d/` and delete its `provenance: community` line: the flow is then cleared under `user_supplied_sanitizer`. |
| `withheld_community_trust` | A reported flow reaches a sink that a **community** file declares `trust_level: trusted`, and the trust was not credited: trust only removes flows from the evidence, which an unmaintained row may not do. To vouch for one, copy its file into `$XDG_CONFIG_HOME/hypergumbo/taint_sinks.d/` and delete its `provenance: community` line. |
| `withheld_community_summary` | This run's call graph calls function summaries from a **community** file that would *end* a taint branch (e.g. testify's `require.*`), and they were not allowed to: an unmaintained row may not remove a finding. Run-scoped, so it may name a summary no reported flow crossed. To vouch for one, copy its file into `$XDG_CONFIG_HOME/hypergumbo/function_summaries.d/` and delete its `provenance: community` line. |

## Related

- [`docs/hypergumbo-spec.md`](hypergumbo-spec.md) — the `verify-claims` design contract.
- [`docs/adr/0016-io-boundary-analysis.md`](adr/0016-io-boundary-analysis.md) — the boundary vocabulary and catalogue scope.
- [`docs/measurements/`](measurements/) — every published precision and coverage measurement.
- [`docs/adr/0047-catalogue-scope-and-user-visible-homes.md`](adr/0047-catalogue-scope-and-user-visible-homes.md) — what hypergumbo vouches for, and where a user's own catalogue rows live.
