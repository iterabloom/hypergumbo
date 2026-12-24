<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ADR-0068: `hypergumbo split-suggest` — Proposing How To Split One Long File, For The Reader

Status: Accepted (2026-12-23, owner approval; proposed 2026-12-16)
Date: 2026-12-16
Related: [ADR-0064](0064-shared-call-resolution.md) ("unresolved beats a guess"), [ADR-0065](0065-jank-churn-over-history.md) (a consumer subcommand's shape; joins never blended into one score), [ADR-0049](0049-deferred-crossings-are-disclosed-not-minted.md) (disclose, do not mint), [ADR-0037](0037-edge-resolution-semantics.md) (what `is_resolved` means), spec Appendix C (the read-view envelope)
Implementation item: WI-rizur

## Context

Long files cost their readers first: the owner reviewing a change, a
contributor meeting the file whole, and an agent reading it in pages. They
also collide between branches (from 2026-11-12 to 12-12, 78 of 1,103 commits
that touched package source touched `cli.py`, 59 touched `analyze/base.py`),
pin test line numbers, and carry module docstrings that go stale when any one
of their features changes (WI-rizur, note of 2026-12-12).

The survey already holds what a split needs: every same-file call,
construction and reference between a file's definitions, which other files
use which definition, and the module-level state. A first probe (2026-12-01,
`cli.py` surveyed alone) found Louvain parts over the same-file edges that
read as features, a hub (`build_parser`) that pulls every part together, and
a determinism defect: the same seeded library Louvain gave 15 parts in one
process and 14 in another, because its node order followed Python's string
hashing.

A ceiling measurement (2026-12-12) showed that splitting for **test
selection** is a different problem: the saving is concentrated in about ten
Python files of this repository, and it depends on the importers' name sets,
not on the same-file edges.

## Decision

### 1. One subcommand, `hypergumbo split-suggest FILE`, for the reader

```
hypergumbo split-suggest FILE [path] [--input SURVEY] [--min-part-lines N] [--format text|json] [--out FILE]
```

It reads a survey (`--input`, or the one `survey` cached) and never runs one.
It proposes parts for ONE file and moves nothing. The objective is the
reader's, **cohesion**: code that calls, constructs or names other code of
the file stays in one part. The payload says so (`objective: "cohesion"`).

The test-selection objective (the importers' name sets) is NOT part of v1.
Its input exists in one language: only the Python analyzer emits an `imports`
edge from the importing file to the imported symbol (section 7), and its
benefit has been measured only through this repository's own Python test
selector. It is recorded here in outline (section 8) and gated on a
measurement. The two objectives are never blended into one score.

### 2. Same-file edges alone decide the parts

The units are the file's top-level definitions (members roll up to their
type; a type covering 80% or more of the file's units is opened into its
members, the one-class file of Java, C# and PHP; `file`, `module`, `package`
and `namespace` nodes hold definitions and are not units).

Only a kind that holds members is opened (the symbol-kind registry's
container kinds). A function is never opened, whatever it covers: a nested
function reads its enclosing function's locals and cannot move to another
module. On a planted file of one function holding twelve closures the
command had read "split" over two parts of closures; on 12 of 257 files of
the second trial it had opened a function (10 JavaScript and TypeScript test
files through their outer `describe` callback). The same holds for a file
wrapped whole in an immediately-invoked function: the survey records it as
one anonymous function, as it records a callback, and telling the two apart
would rest on the name an analyzer gives it. When one definition holds 80%
or more of the lines in definitions and is not opened, the payload names it
(`dominant_unit`) and the report says that no part can be smaller than it.

A node that stands in for a SITE is not a unit: a route registration, an
event subscriber or publisher, a message sender or handler, an HTTP or
subprocess call (ADR-0031 Class B). The test is the node's truthy
`protocol_origin`, the mark ADR-0031 gives such a node and the spec validator
enforces both ways; `meta.framework_role` is not the test, since a real
declaration can carry one (a proto `rpc`). Such a node is counted
(`stand_in_nodes`), covers no line and gives no link. Before this rule a
route materialized from a file node carried the file's span, became the
dominant unit and was "opened" (express `lib/application.js`: "23 definitions
in 632 lines" of a 631-line file), and a file of 150 route registrations read
as 150 definitions; a file that holds only such nodes is now refused, with
their count. Six same-file links on 276 trial files ran through such a node.

Third trial (2026-12-23), four rules on what a unit is and where a type goes:

- **A constructor does not come out of an opened type.** The code that runs
  on construction (`symbol_kinds.is_initializer`: the `constructor` kind, a
  method with the language's reserved name, in C++ the member named after its
  class) cannot move to a helper type. It stays in the type's own unit, with
  its lines and links, and a type opens only when two members besides
  constructors could move.
- **An opened type stays.** Its own unit is in the facade whatever its links
  say, never in the base, marked `placed_by: opened_type`, with every unit
  that uses it (the facade's rule for a hub). Measured on the 2,673 trial
  files with an opened type: as it was, the own unit sat in `unconnected` in
  2,384 and 564 constructors were in another part than their type. Moving
  the own unit alone left 1,824 constructors behind; joining the
  constructors to it and no more made every method that builds the type
  import the facade (cycles 8 to 27); with the units that use it, cut links
  stayed level (2,623 to 2,606), cycles went 8 to 11 and 17 verdicts
  changed: 12 files newly read `split` or `weak_structure` because the class
  left behind now counts as a part reaching the floor, and 5 no longer do
  because one of their two parts was the class itself.
- **Two nodes on the very same lines are one unit** when one's columns lie
  within the other's (a variable and the function assigned to it, an enum
  on one line and its values), named after the outer one. Two that do not
  nest by columns stay two, and so do two names that each hold a value
  (`a, b = 1, 2`: each name's span runs to the end of the statement, so the
  second lies within the first): 123 pairs of Python variables on the
  trial's surveys, and every other pair nested by columns was a holder and
  what it holds.
- **`dominant_unit` is tested over the lines in definitions**, the total the
  report prints it against. Tested over an opened type's members alone, 73
  of 7,288 files named one below the 80% (one at 43%).

The links are the
resolved edges between two units of the file: `calls`, `instantiates`,
`references`, `decorated_by`, `extends`, `inherits`, `implements`,
`module_attr_ref`, `dispatches_to`, `wraps`, `uses`. `contains` and
`imports` are not links.

Each unit's outside fingerprint (the other files that use it, the other files
it uses) does NOT weigh in the partition. Measured on `cli.py`,
`analyze/base.py` and `discovery.py` (hypergumbo-core survey, a stdlib
prototype): blended at weight 0.25, 0.5 or 1.0, it moved 29 to 77 units per
file, 2 to 25 of them away from their own same-file links, and `cli.py`'s cut
edges went from 58 to 87 across that range; nothing in the spec grounds one
weight over another. Fingerprint alone moved 124 to 204 units per file, 112
to 188 of them away from their own links (modularity over the same-file
edges 0.02 to 0.06). The fingerprint has two jobs instead: it
places a unit that has no same-file link at all (marked `placed_by:
"fingerprint"`; with nothing shared, `placed_by: "none"` in the `unconnected`
part), and it is reported per part as its own columns.

The partition is Louvain, written in the standard library, over sorted ids
with ties broken by the smaller id and no random draw: byte-identical output
in separate processes and whatever the input order.

Hubs: a unit that uses units in three or more other parts goes to the
**facade** (the module left at the file's path) with every unit that uses
it; a unit used by three or more other parts goes to the **base** with every
unit it uses. A part below `--min-part-lines` (default 200) merges into the
part it has the most links with. A group still below the floor has no link
to any other part (its links, if any, go to the facade or the base): it
stays in the file, in the facade, marked `placed_by: "below_floor"`. Listed
as parts of their own such groups read as modules of two lines (on one Go
file, 17 of 21 parts held 2 to 28 lines), and on 52 files of ten languages
none of them had a link to another ordinary part, so staying cuts nothing
new: re-run with the rule, no file's cut links rose and no file's cycles
changed. A unit with no same-file link is still placed by its fingerprint,
into a group that reached the floor; on a Rust file whose 983 definitions
had 9 links, 761 of them had been placed into a linked group of 22 lines
and shown as a part of 4,082, and are now `unconnected`.

A type with no same-file link whose members are units of their own (Rust, Go)
is placed where most of its placed members are, marked `placed_by: members`,
before the fingerprint is asked: the struct belongs with its methods before
it belongs with the outside files that name it. This reads no link and moves
no linked unit, so the partition and its one objective are untouched. On the
third trial 61 of the 174 types listed "apart from their members" were
themselves `unconnected`, 20 of them with every member in one part; a type
or a member in `unconnected` is no longer listed as apart. The type is
asked after the orphans among its members have been placed by their outside
files, and after a type it holds: asked before, one struct stayed
`unconnected` with both its methods in one part, and another sat in the
facade with 5 members while 8 were in a part. On the trial's 7,288 outside
files 218 types are placed this way and the types listed apart went from
448 to 91.

The summary carries a `verdict`, so a file with nothing to split does not
read as a proposal: `no_split` when fewer than two parts (the facade and the
base count, `unconnected` does not) reach the floor; `weak_structure` when
two do but the modularity is below 0.3, under the 0.3 to 0.7 that networks
with groups show (Newman and Girvan, 2004); `split` otherwise. Both levels
come from outside the proposal: the floor is the caller's option and 0.3 is
the literature's. The parts are listed in all three cases; the text report
opens with the verdict in words when it is not `split`. Because `no_split`
rests on the one number the caller chose, the summary also carries
`parts_reaching_floor` and `verdict_at_other_floors`: the verdict and the
count at a third of the floor and at three times it, said in one sentence of
the text report (none at a floor of 0). The grouping does not depend on the
floor, so it is made once and placed three times, and `weak_structure` is the
same at every floor. On the 52 files:
26 `split`, 20 `no_split`, 6 `weak_structure` (among the last a Java class
of 1,028 members whose links nearly all lead to one helper: modularity 0.05,
893 of 916 links cut).

Owner rulings, 2026-12-23: groups below the floor stay in the file (kept,
with the consequence for fingerprint placement stated above); the verdict
(kept, and extended with the two other floors at the owner's word); the 0.3
level (kept as a borrowed convention, not measured on source files); and
`SPLIT_SUGGEST_SCHEMA_VERSION` stays 0.1.0 until the first release that
ships the command, whatever fields are added before then.

Owner rulings, 2026-12-23, after the third trial (points I to P of the
trial's note): the orphan type goes with its members; the opened type's
constructors and own unit, by the measurement above; a partly parsed file is
said to be one, with no verdict withheld and no grading by damage size; a
definition is named with its first line; the report names its survey's date
and backends; one change of wording (a legend, the headline, cycle costs in
words); and the small ones of section 6.

### 3. Cycles between parts are reported, never merged

Each cycle (a strongly connected group of parts over the cut links) is listed
with the links that close it, whether each binds at **load** time (a
decorator, a base type, a use whose source is not a function or method) or
at **call** time, its consequence in the file's language, and break
candidates (each direction between two parts of the cycle, fewest links
first) and a break set: directions whose removal leaves the cycle's parts
with no cycle, with the fewest links of any such set and, among those, the
fewest at load time. Between two parts one direction is the break set. Among
three or more, one direction seldom breaks anything: of 24 such cycles on the
second trial's 309 files (this repository's `cli.py` among them) the
direction with the fewest links left a cycle in 23, and in 5 of the 8 that
were enumerated it was in no smallest breaking set. So the text names the
break set and calls no single direction a break. The set is exact, from a
table over the subsets of the cycle's parts, for cycles of up to 12 parts;
above that it is null and the text names the direction with the fewest links
as no more than that. There is no merge flag. Merging undoes the objective: on `cli.py`
merging the cycles put 49% of the file back into one part. What a cycle costs
depends on what a part is:

| `split_unit` | Languages | A cycle costs |
|---|---|---|
| `module` | Python | `load_failure` when two parts have load-time links both ways; else `lazy_import_fixes` |
| `es_module` | TypeScript, JavaScript | `load_failure` both ways at load; `load_order_hazard` with a load-time link; else `none` |
| `file_same_package` | Go | `none` (one package, one namespace) |
| `module_same_crate` | Rust | `none` |
| `type_same_package` | Java, Kotlin, Scala, C# | `none` |
| `header_source_pair` | C, C++ | `needs_complete_type` with a load-time link; else `needs_forward_declaration` |
| `file_autoloaded` | PHP | `none` |

A cycle whose closing links all run between units that came out of ONE
opened type is `within_one_type`, wherever the table's answer would have been
a cost: the parts are pieces of a type, its methods reach each other through
the instance, and no piece imports another, whatever the pieces become (a
mixin, a helper type). Each such unit names its type (`member_of`), and where
a part is not already a type the report says that a part holding members of
an opened type would be a new type, not a module.

A Python annotation is not a use like another. No edge says "this is an
annotation", and the two backends err in opposite directions: the
scip-python map records `uses: tuple[Use, ...]` in a class body as a
`references` edge from the class, a load-time link by its source, though
under `from __future__ import annotations` nothing evaluates it; the
tree-sitter analyzer records some annotations and not others, so one that
Python does read while the class body runs can be no link at all. The
command parses the file's own text (`ast`) and binds a `references` link
whose line holds the name only in an annotation as Python reads it:
`annotation` (never evaluated) under the future import, inside a function
body or inside quotes, `load` at module and class level and in a signature defined there. An
annotation read at load that names another definition and has no link is
listed (`annotations.read_at_load_without_link`) and, when it crosses parts,
named under the cycles; no link is made from the text. Python 3.14
evaluates every annotation lazily; the survey does not say which Python the
code is for, and the command reads as 3.13 does.

`acyclic` is said over what was seen (`acyclic_over:
"resolved_same_file_links"`): an edge the analyzer never recorded (getattr
dispatch, a table of callbacks) can hide a cycle.

### 4. Calls the run saw but did not bind are counted and named, never links

An unresolved call (`is_resolved: false`) whose callee name matches a
definition of the file is listed with its caller, line and candidates, and
flagged `may_cross` when a candidate sits in another part than the caller.
A definition whose lines lie inside a function or method (a nested function, a
class defined in a function) is no candidate, since no call from outside that
function can reach it; a method of a top-level type is one.
It never becomes a link: that would be the guess ADR-0064 rules out, and
`unresolved_call_hops` says such pairs "join no emitted edge". An unresolved
edge marked `superseded_by` (the twin a second resolver pass leaves beside a
resolved edge, in Rust, C++, Java, Go, C# and PHP) is skipped. On three long
Python files only 9 of 1,655 unresolved calls had a same-name candidate in the
file; one of them, `GroupedSubcommandHelpFormatter -> _format_action`, names a
method that argparse also defines, and a weak link would have bound it to the
file's own.

An unresolved edge can still say what the call is on: `dst_ref.module_path`,
`meta.receiver_type_hint`, `meta.qualifier` (`errors.New` ends at an external
symbol of module `errors`). A candidate stays only when that name is its own,
its owning type's, or the file's module; a call left with none is counted
(`tied_elsewhere_by_the_survey`) and not listed. On the third trial 651 of
1,268 listed calls were such, 504 of the 857 flagged as possibly crossing. A
receiver typed as a base declared elsewhere rules out an override in this
file: not measured.

Calls never recorded cannot be counted from the graph. The report states the
language's limit (section 7) and counts, from the file's text, the units
whose name appears outside their own span with no same-file link into them.

### 5. Ranking which files to split is a separate item

Which files are worth splitting is a whole-repository question, and the
reader's signal for it (how many unrelated features a file holds) is this
command's own output. It is filed apart and built after this command; the
test-selection ranking (the 2026-12-12 measurement) stays repository tooling.

### 6. Output

`view: "split_suggest"`, `SPLIT_SUGGEST_SCHEMA_VERSION` 0.1.0, in the read
view envelope. The payload holds `file`, `language`, `objective`,
`split_unit`, `settings`, `summary` (units, parts, modularity, links, cut
links, cycles, `acyclic`, `acyclic_over`, how many units each placement
rule placed), `opened_types`, `parts` (each with its role, units and
`placed_by`, lines, the outside-file columns, `imports_from`,
`imported_by`), `cut_links` and `cycles`. The text report and the move costs
(section 6a) follow in the same release.

The summary says whose the cut links are: `cut_links_from_facade` (the facade
imports every part by design; a link from the facade into the base counts
here), `cut_links_into_base` and `cut_links_between_parts`. The one count read
whole misleads wherever there is a facade: on 33 of this repository's 37
files that read `split`, 80% or more of the cut links were the facade's or
led into the base (median 92%), and on `cli.py` 21 of 229 ran between the
other parts.

`types_apart` lists each type, not opened, that sits in another part than
members of its own, with how many and where, and `cost`: what that costs in
the language (section 7). It reads the survey's `contains` edges from a type
to a unit; `contains` stays no link.

The summary also says how much of the file the proposal covers:
`file_lines`, `lines_in_definitions` (the union of the units' spans) and
`lines_outside_definitions`, null when the file's text was not read. A
proposal covers the definitions the survey records, not the file: on a
JavaScript file of `res.send = function` assignments 880 of 1,047 lines were
in no definition, and the report read as a proposal for the whole file. The
text report states the count, and how many definitions each placement rule
placed (on a Rust file 968 of 983 were placed by the outside files that use
them and 13 by links).

The payload says what the survey could not give. `parse` is
`{complete, reason}` from `limits.failed_files` (a file read through
tree-sitter's error recovery), null when the survey carries no such list;
the text says the file was read only in part. On one C++ file the three
largest functions (677 lines) were in no unit and the report read "40%
outside every definition" and "Cycles: None". `survey` holds when the survey
was made, by which version, and which backends ran beside the tree-sitter
analyzers (null when it lists no runs): on 52 files of this repository the
default backends and tree-sitter alone gave the same grouping in 14.

The text report names a definition with its first line (`parse_set:1351`):
overloads share a name, and a callback carries one the analyzer made up
(`_cb_describe`, on 1,291 of 7,288 files) that occurs nowhere in the file.
Its headline counts the parts that would be files (`unconnected` is said in
the placement sentence), a cycle's cost is said in words with the identifier
in brackets, and it ends with the words it used (part, facade, base,
unconnected, modularity): three readers given a report and the help text
could define none of them.

6a. Move costs, per unit: how many outside files use it (each needs a
re-export or a new import), for Python the test files that name it in a
string (`"pkg.mod.name"`, the target of `mock.patch`, found by a text scan
and labelled so), and the decorators it carries (registration order moves
with the import order).
The scan reads the test files the survey names, under the repository root
only: a path that resolves outside it (`..`, a symlink) is not read, because
a survey can come from someone else.

### 7. Languages: v1 is evaluated on nine

Python, Rust, C++, Java, TypeScript and Go (owner), and C#, C and PHP (each a
separate analyzer with a large body of real code; JavaScript shares the
TypeScript analyzer and gave the same results on the same fixture shapes, so
`.js` files belong to the TypeScript evaluation).

What each analyzer emits for this command (one small fixture per language,
2026-12-16; a YES means "emitted on that fixture"):

| Language | Same-file call edges | Methods tied to their type | Module-level variables | Importer → symbol edge | Notes |
|---|---|---|---|---|---|
| Python | yes | yes | yes | **yes** | the only name-level import edge |
| Rust | yes | yes | yes | no (file → file) | methods are top-level units (no impl node) |
| C++ | yes | partial | yes | no (to a header) | class in the `.h`, out-of-line methods in the `.cc`: their tie crosses files |
| Java | yes | yes | as fields | partial (name kept, not linked) | one class per file: opened into members |
| TypeScript | yes | yes | yes | no (file → file) | |
| Go | yes | yes | `var` yes, `const` no | no (to a package) | |
| C# | yes | yes | as fields | no (to a namespace) | `#if` blocks can cut a class's span (see below) |
| C | yes | n/a | **no** | **no include edge** | globals have no node |
| PHP | yes | yes | yes | partial (name kept, not linked) | one class per file: opened into members |

Outside Python, reads of a module-level variable were not edges on any
fixture, so variables are placed by fingerprint or left `unconnected`.

Where methods are units of their own (Rust, Go), the links alone place them,
and a type can land apart from most of its methods: in all 18 Rust files of
the second trial that read `split` or `weak_structure` (one struct in the
facade, 43 of its 50 methods elsewhere). The partition is not changed for
it: keeping a type with its methods would be a second objective, and would
leave a one-type Rust file with nothing to cut, the case a Java class is
opened for. It is reported (`types_apart`, section 6) with its cost by what a
part is: `wider_field_visibility` for a module of the same crate (a method
in a sibling module reaches a struct's private fields only if they are made
`pub(super)` or wider), `none` for a file of the same package, `unknown`
elsewhere.

The command on one real long file per language (surveyed alone, pinned to a
tag; units / parts / modularity / same-file links / cut links / cycles /
placed by fingerprint / unconnected):

| Language | File | Result |
|---|---|---|
| Python | hypergumbo `cli.py` (15,391 lines; hypergumbo-core survey) | 257 / 13 / 0.68 / 401 / 153 / 1 (`lazy_import_fixes`) / 6 / 4 |
| Python | the same `cli.py`, whole-repository survey | 257 / 12 / 0.68 / 401 / 147 / 0 / 6 / 4 |
| Python | hypergumbo `analyze/base.py` | 203 / 16 / 0.77 / 244 / 36 / 1 (`lazy_import_fixes`) / 2 / 11 |
| Python | hypergumbo `discovery.py` | 162 / 14 / 0.77 / 162 / 23 / 0 / 12 / 15 |
| Rust | serde_json `de.rs` (2,697) | 116 / 9 / 0.41 / 271 / 162 / 0 / 0 / 14 |
| C++ | rocksdb `db_impl.cc` (6,871) | 193 / 16 / 0.81 / 131 / 12 / 1 (`needs_forward_declaration`) / 4 / 70 |
| C++ | rocksdb `db_impl.h` (3,115) | 209 (type opened) / 6 / 0.78 / 6 / 0 / 0 / 18 / 181 |
| Java | OpenJDK `HashMap.java` (2,587) | 84 (type opened) / 7 / 0.54 / 86 / 11 / 0 / 0 / 29 |
| TypeScript | VS Code `textModel.ts` (2,533) | 29 / 6 / 0.24 / 101 / 53 / 0 / 0 / 7 |
| Go | Go `net/http/server.go` (3,908) | 198 / 11 / 0.68 / 207 / 53 / 1 (`none`) / 0 / 52 |
| C# | Newtonsoft `JsonSerializerInternalReader.cs` (2,645) | 51 (type opened) / 5 / 0.33 / 140 / 12 / 0 / 0 / 3 |
| C# | Newtonsoft `JsonTextReader.cs` (2,656) | 71 / 1 / 0 / **0** / 0 / 0 / 0 / 71 |
| C | redis `networking.c` (4,578) | 153 / 10 / 0.59 / 260 / 117 / 1 (`needs_forward_declaration`) / 0 / 8 |
| PHP | Laravel `Query/Builder.php` (4,440) | 261 (type opened) / 14 / 0.72 / 296 / 68 / 0 / 0 / 50 |

Limits these runs show, which the command discloses or which are analyzer
work:

- **C#, `#if` inside a method:** in `JsonTextReader.cs` the preprocessor
  blocks split an `else if` chain and the class span ends at line 244 of
  2,656; 67 methods become top-level, no same-file call resolves, and the
  command finds no link at all. An analyzer defect, not fixed here.
- **C++ header and source:** a `.cc` file's methods have no same-file link to
  their class; most of a header is fields with no links (181 of 209 units
  unconnected in `db_impl.h`).
- **Low modularity** (TypeScript 0.24, C# 0.33, Rust 0.41): files whose
  definitions all call one another have no feature boundary for the graph to
  find; the proposal still lists the cut links, and a reader should weigh it
  by its modularity.
- **Small parts that link only to the facade or the base** do not merge
  (`analyze/base.py` keeps parts of 15 to 31 lines); they have no regular
  neighbour to merge into.
- **The partition follows the node ids' order.** The same `cli.py` with the
  same 401 links gave 13 parts and one cycle from the hypergumbo-core survey,
  and 12 parts and no cycle from the whole-repository survey: the ids carry
  the path (`src/...` against `packages/hypergumbo-core/src/...`), and
  Louvain breaks ties in id order. Each survey gives the same answer on every
  run; two surveys rooted differently need not.
- Nobody has yet read any proposal as a split. That is the evaluation's next
  step (section 9).

### 8. The test-selection objective, in outline

`--objective importers`: parts that keep each importer's name set together,
scored by the test files each part is loaded by. Its precondition, before it
is built: on the ten Python files with the largest measured saving, it cuts
differently from `cohesion`; and, per language, where name sets exist
(Python's `imports` edges; Java's and PHP's import edges keep the name in
`dst_ref.module_path` without linking it; elsewhere only cross-file call
edges grouped by file).

### 9. Evaluation still to do

- The owner reads the `cli.py` and `analyze/base.py` proposals as splits.
- Replay this repository's past splits of long files from the commit before
  each, scored by pairwise same-part agreement (symbols joined on
  `fingerprint`, since `stable_id` changes when a file moves).
- The nine languages on more than one file each. A second trial
  (2026-12-23: 257 proposals on 15 repositories, 52 on this one) ran ten
  languages without a failure; in C# and PHP every file read `no_split`
  (none above 660 lines), so no split in either was read.
- A third trial (2026-12-23) recomputed every document from its survey (308
  through the command, 10,326 built from every file of 16 surveys): units,
  links, cut links, break sets (199 cycles, each the smallest) and
  `types_apart` agree. Of nine proposals three readers were given, they
  would carry out one, with changes. C# did not split at any floor tried,
  PHP only at 67 lines; Kotlin and Scala had no file.
  The rules that trial led to were run on the same files, each document
  recomputed from its survey again: on the 7,288 outside files 14 verdicts
  changed (12 newly `split` or `weak_structure`, 2 no longer), cut links
  went from 5,150 to 5,220 and cycles from 38 to 39; 133 types are no
  longer opened (fewer than two members besides constructors); calls listed
  as naming a definition of the file went from 3,335 to 2,075; on Python,
  100 annotations read at load cross parts with no link, in 26 of 882
  files. On this repository's 3,038 files 1,167 cut links are annotations
  nothing evaluates and one of two cycles that read `load_failure` no
  longer does.

## Consequences

- One new package, `hypergumbo_core.split_suggest`, standard library only,
  and one thin command in `cli.py`. No core dataclass changes.
- `cli.py` grows by one command; the command is one of the tools for
  shrinking it.
- WI-rizur's close condition narrows to the reader's objective; ranking and
  the importers objective become their own items.

## Alternatives considered

- **Blend the outside fingerprint into the partition**: rejected (section 2,
  measured).
- **Merge cycles by default, or behind a flag**: rejected (section 3).
- **Use unresolved calls as weak links**: rejected (section 4).
- **A graph library (networkx) for Louvain**: rejected; no such dependency
  exists, and the library's order defect is the one measured in the probe.
- **Ship both objectives at once**: rejected (section 1).
