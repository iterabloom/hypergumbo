<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Survey: Rust stdlib module I/O enumeration

**Date:** 2026-08-27, extended 2026-12-30 · **Status:** Complete — 69 granted, 14 refused, of 83 audited
· **Informed:** WI-lutuh (the grants), WI-bupor / WI-gihos / WI-dadog (the rows
they rest on), WI-dukom (the probe fixes), WI-pavob (the two vocabulary rulings)

## Why this is a survey, not an audit-findings doc

It applies an existing method — the python stdlib enumeration, and the evidence
bar that audit established — to a new scope, and emits a per-module verdict
table. No new decision is taken here. The two decisions this audit depends on
(is a futex a boundary; is a clock read a boundary) were taken on WI-pavob and
are cited, not re-argued.

## Context

`module_completeness: complete` asserts that **every** I/O primitive a module
exposes is catalogued. That is what lets a consumer read silence as an
*examined negative* rather than "none I could see". Rust declared **zero** of
them, so no Rust module could ever be an examined negative and every clean Rust
boundary verdict was withheld — WI-lutuh's statement.

A grant is the dangerous direction. A wrong one manufactures a false all-clear
in a security tool. The bar comes from the python audit, whose unaided first
draft got **5 of 32 verdicts wrong and every error on the false-all-clear
side**. Reading is not the bar.

## The rule applied

- **Total surface, not the subset this repo happens to call.** Catalogue
  presence is not catalogue coverage: `std::fs` sat in the catalogue at roughly
  half its surface while never appearing on any "unexamined module" list.
- **Exact matching.** `std::collections` does not vouch for
  `std::collections::HashMap`. Every audited module is declared on its own line
  and no grant is inferred from any other.
- **Refuse by default.** A module that cannot be resolved is refused, not
  skipped.
- **The boundary test is the owner's:** *is it changing state outside of
  itself* — and where that is contested, WI-pavob's recorded tie-breaker is the
  **data-crossing** reading over the asks-the-kernel-for-something reading.

## The probe, and the seven bugs found in it

A mechanical probe over the installed toolchain's `library/` scans each module
for syscall REACH (`sys::`, `libc::`, `RawFd`, …) and I/O-bearing SURFACE
(`File`, `Command`, `read_dir`, …). It **never grants** — any signal refuses,
and a candidate still needs adjudication with the source in hand.

Seven bugs were found in the probe itself. **Every one produced a plausible
wrong answer and none reported an error**; each was caught by disbelieving an
implausible intermediate.

| # | Bug | Direction |
|---|---|---|
| 1 | A directory module resolved to `mod.rs` alone (`is_file()` preceded `is_dir()`) | false all-clear |
| 2 | Bare `std` resolved to `lib.rs` alone and came back CANDIDATE | false all-clear |
| 3 | Trait methods are not `pub fn`, and a generic list precedes the paren | under-report |
| 4 | By-value receivers (`fn f(mut self)`) read as associated functions — a wrong *kind* is unmatchable | under-report |
| 5 | A module can be a file **and** a directory: `std/src/fs.rs` beside `std/src/fs/tests.rs`, and `is_dir()` fired first, so `std::fs` and `std::process` were adjudicated **against their own test files** | false all-clear |
| 6 | **A type is not a file** — wrong in both directions: too big for `ErrorKind` (refused for a sibling declaration), too small for `SocketAddr` (defined in core, impls in std) | both |
| 7 | `crate::` resolved to `std` regardless of the importing file's crate, so core-resident modules were checked against std's tree | false refusal |

Bugs 6 and 7 are the same shape as the one that made the probe resolve
`SystemTime` to a HermitOS shim: **taking the first grep hit in sort order is
not a resolution.** Platform and target trees (`/src/sys/`, `/src/os/`) are now
excluded generally rather than one prefix per bug, and survivors are ranked by
module-path agreement.

Three of the fixes *narrow* what is scanned, which is the false-all-clear
direction, so each was applied alone and measured across all 33 modules against
15 must-refuse and 6 must-candidate controls. **That control set is why two of
the fixes exist**: scoping a type to its own items alone turned
`std::time::SystemTime` (reaches the clock through `use crate::sys::{.., time}`)
and `std::path::PathBuf` (derefs to `Path`, so `pb.read_dir()` is a PathBuf call
site) into grantable candidates. Both are I/O; both would have been granted.

## The finding the probe could not have made

`std::collections::HashMap` came back with **no signal**, yet `HashMap::new()`
returns `HashMap<K, V, RandomState>`, and `RandomState`'s initialiser calls
`crate::sys::random::hashmap_random_keys` — an OS entropy read. It is invisible
to a text scan of `map.rs` because `RandomState` is defined in another module.

**A default type parameter can carry a boundary.** That is the same shape as
`Deref`: the module's own text is clean and the reach arrives through a name it
imported. The probe's own docstring predicted the class ("a re-export can carry
I/O in from a module whose own text is clean"); this is the instance.

It did **not** cost the grant, and the reason is cross-language consistency
rather than judgement. The shipped python catalogue grants `secrets`, `random`
**and** `uuid` — all three draw on the OS RNG — on the recorded reasoning that
OS-RNG seeding belongs to the row of the module that *performs* it
(`os.urandom`), not to the surface of the module that consumes it. `os.getrandom`
was removed from `env_read` outright with *"a CSPRNG read is not an environment
read under any reading"*, so this vocabulary has **no kind for entropy at all**.
Refusing rust's hash collections on a read python grants would make
`module_completeness` mean different things per language — the failure mode the
axis discipline exists to prevent.

## Verdict: GRANTED — 20 modules

| Module | Evidence |
|---|---|
| `std::borrow::Cow` | clone-on-write value wrapper |
| `std::cmp` | ordering and comparison only |
| `std::collections` | container re-exports; RandomState reach only |
| `std::collections::BTreeSet` | ordered set, no hasher |
| `std::collections::HashMap` | RandomState entropy; python precedent |
| `std::collections::HashSet` | as HashMap |
| `std::collections::hash_map::Entry` | entropy read belongs to map construction |
| `std::ffi::CStr` | borrowed NUL-terminated view |
| `std::io::ErrorKind` | plain enum: **zero** pub fns |
| `std::iter` | lazy adapters over whatever they wrap |
| `std::mem` | size/align/swap/replace |
| `std::net::IpAddr` | naming an address is not contacting it |
| `std::net::SocketAddr` | 7 value accessors; its only std impl is the identity |
| `std::ptr` | `ptr::metadata` is fat-pointer metadata |
| `std::slice` | over-broad net finds nothing |
| `std::sync` | WI-pavob: thread contention moves no data |
| `std::sync::Arc` | atomic refcount |
| `std::sync::Mutex` | WI-pavob |
| `std::sync::mpsc` | intra-process, so not `ipc_recv` |
| `std::time::Duration` | pure arithmetic, defined in core |

## Verdict: REFUSED — 13 modules, and why each earns it

| Module | Why |
|---|---|
| `std` | granting the whole stdlib turns every unmatched call into an examined negative — the single most dangerous permit available here |
| `std::env` | `env_read` / `env_write` surface |
| `std::fs` | the filesystem surface |
| `std::io` | the I/O module |
| `std::io::BufReader` | implements `Read`; delegated I/O is still I/O |
| `std::os::windows::fs` | platform filesystem extensions |
| `std::path` · `std::path::Path` | `canonicalize` / `fs::metadata` / `read_dir` |
| `std::path::PathBuf` | **derefs to `Path`**, inheriting its whole surface |
| `std::process` | subprocess surface |
| `std::thread` | reaches `libc` / `sys` |
| `std::time` · `std::time::SystemTime` | WI-pavob ruled a clock read **is** `host_info_read`, so these need **rows**, not a no-I/O declaration. The rows are WI-tubij's cross-language scope. |

Note on `std::ptr`: it publicly exports `read`, `write`, `copy` and
`read_volatile` — names colliding exactly with I/O verbs. Granting it is
*protective* as well as correct: it makes those calls an examined negative
rather than leaving the spelling to be guessed at.

## What this audit does NOT do

- It does not grant `std`, and no future audit should without a separate
  argument.
- It does not touch third-party crates. Catalogues are stdlib-scoped by standing
  ruling; third-party surfaces belong in overlays.
- It does not settle whether an **entropy read** is a boundary. It records that
  this vocabulary has no kind for one, and follows python's precedent. If a kind
  is ever added, four grants here (`collections`, `HashMap`, `HashSet`,
  `hash_map::Entry`) must be revisited — pinned by a test, not by this sentence.
- It does not enumerate `std::time`'s rows. That is WI-tubij, and its window
  closes when baseline measurements start.

## 2026-12-30: the prelude types, the primitives and the prelude traits

**Status:** 49 granted, 1 refused, of 50 audited · **Informed:** WI-fabil

### Why these, now

With the rust-analyzer backend on, a call the syntax arm wrote with no module
takes the module the index names at its callee token. On ripgrep 1,872 calls
are completed so, and the most frequent names are the language's own:
`std::result::Result` 545, `std::option::Option` 416, `str` 179, `slice` 90,
`std::iter::Iterator` 70, `std::string::String` 46. None was among the 33
modules above, so each such call withheld `verify-claims`' all-clear.

### What a grant on one of these names covers

**A method is named by what DECLARES it.** An inherent method is named by its
type (`Option.map`, `str.trim`); a method of a trait impl by the TRAIT
(`x.clone()` is `std::clone::Clone.clone`, `"h:80".to_socket_addrs()` is
`std::net::ToSocketAddrs`, never `str`). Checked on the ripgrep index: under
the type names above only inherent methods and variant constructors appear
(`Result`: `Ok`, `unwrap`, `Err`, `map_err`, ...; `str`: `as_bytes`,
`replace`, `chars`, `trim`, ...), and `clone`, `as_ref`, `from`, `default`,
`to_string`, `into_iter`, `next_back` appear under their traits. So:

- a grant on a **type** or a **primitive** is of its inherent impls alone, in
  every crate that has one (`impl str` in core and in alloc; `impl f32` in
  core and in std);
- a grant on a **trait** is of the trait's own text: its provided methods
  call the required ones, which run the implementor's code.

**An implementor that reads is accounted for where it is made.** `next` on an
`fs::ReadDir`, an `io::Lines` or a `net::Incoming` reads a directory, a file
or a socket. The call that made the iterator is rowed (`fs::read_dir`,
`Path::read_dir`, `Stdin::lines`, `TcpListener::incoming`, `env::args`,
`env::vars`) or names a module with no grant (`std::io::BufRead`,
`std::io::Read`, `std::backtrace`, any crate), so a program that reads this
way is not given an all-clear by the trait's grant. This is the reasoning
`std::iter` was granted on above ("lazy adapters over whatever they wrap").
A trait impl of the repository itself is a declaration of the repository:
the call is bound to it and its body is analysed.

### The probe

The module probe above was run on the five types and the 26 traits: 30
CANDIDATE, `std::string::String` REFUSE. A second probe was written for
inherent impls (`probe_inherent.py`, kept with the audit's material outside
the repository): it finds every inherent impl block of a name in
`library/{core,alloc,std}/src` of the installed toolchain (rustc 1.94.0),
platform trees left out, and scans the blocks with the module probe's own
three signals, loaded from it, not copied. Two gaps were found in its first
run by disbelieving its output, both in the false-all-clear direction:

| # | Gap | Caught by |
|---|---|---|
| 1 | An impl block that is one macro call (`impl u32 { uint_impl! { ... } }`) was scanned as its one line; the methods are in the macro's file | the integer types reported 0 `pub fn` |
| 2 | A block's file imports were not read, so `cmath::tanf(self)` in `impl f32` showed no reach though the file has `use crate::sys::cmath` | the module probe's own rule for a type (its items plus its file's imports) |

After both fixes: 22 of 24 CANDIDATE; `f32` and `f64` REFUSE.

### Adjudication of the three refusals

- `std::string::String` (module probe): the two signals are `impl fmt::Write
  for String`, the in-memory formatter trait and no `io::Write`, and a `sys::`
  in `std/src/ffi/os_str.rs`, another type's file. `String`'s inherent impl
  is one block in `alloc/src/string.rs`; the inherent probe finds no signal
  in it. GRANTED.
- `f32`, `f64` (inherent probe): `use crate::sys::cmath` in
  `std/src/num/f32.rs` and `f64.rs`. `cmath` is the C math library
  (`tanf`, `expm1`, `lgamma`): a computation on the argument. GRANTED.

### Verdict: GRANTED — 49 names

| Name | Evidence |
|---|---|
| `std::option::Option` | 51 `pub fn` in `core/src/option.rs`; core has no OS access. `unwrap` and `expect` panic: the hook that prints is std's, and a panic is rowed in no language |
| `std::result::Result` | 38 `pub fn` in `core/src/result.rs`. Its `Termination` impl prints, and is a trait's |
| `std::vec::Vec` | 66 `pub fn` in `alloc/src/vec/mod.rs`; alloc reaches the allocator alone. Derefs to `slice`, granted below |
| `std::string::String` | 48 `pub fn` in `alloc/src/string.rs`; see the adjudication. Derefs to `str` |
| `str` | 88 `pub fn`, core and alloc. `parse` runs the target type's `FromStr`, an implementor's code |
| `slice` | 155 `pub fn` in five files of core and alloc; a closure given to `sort_by` or `iter().map` is the caller's own |
| `array` | 13 `pub fn`, core |
| `bool` | 4 `pub fn`, core |
| `char` | 46 `pub fn`, core |
| `u8` `u16` `u32` `u64` `u128` `usize` | about 158 `pub fn` each, from `uint_impl!` and its sibling macros in core |
| `i8` `i16` `i32` `i64` `i128` `isize` | about 160 `pub fn` each, from `int_impl!` in core |
| `f32` `f64` | 79 and 81 `pub fn`, core and std; see the adjudication |
| `std::iter::Iterator` `IntoIterator` `Extend` `FromIterator` `DoubleEndedIterator` `ExactSizeIterator` | the trait's text in core; an iterator that reads is accounted for where it is made |
| `std::clone::Clone` | no std type that holds a descriptor is `Clone` (`File::try_clone` is inherent) |
| `std::convert::From` `Into` `TryFrom` `TryInto` `AsRef` `AsMut` | conversions; `File::from(OwnedFd)`, `Stdio::from(File)` move a handle and no data |
| `std::default::Default` | `RandomState::default` draws entropy: the python precedent above |
| `std::cmp::PartialEq` `Eq` `PartialOrd` `Ord` | comparison; `std::cmp` is granted above |
| `std::string::ToString` | runs the implementor's `Display`. `Backtrace`'s reads debug information when printed; a `Backtrace` is made by `std::backtrace`, which has no grant |
| `std::borrow::ToOwned` | a clone |
| `std::ops::Drop` `Fn` `FnMut` `FnOnce` | `drop` cannot be called by name; `call` runs a function the caller holds |
| `std::future::Future` `IntoFuture` | `poll` drives the implementor; std has no future that performs I/O |

### Verdict: REFUSED — 1 name

| Name | Why |
|---|---|
| `std::boxed::Box` | **derefs to whatever it holds.** Its 50 inherent `pub fn` are clean, and with the backend on a method reached through the deref is named by the type that declares it. With no backend a call on a local the source types `std::boxed::Box` states that module whatever the method is, so a grant would make `b.set_len(0)` on a boxed `File` an examined negative: `PathBuf`'s reason above |

### Measured on ripgrep

On a survey of ripgrep with the rust-analyzer backend on (the 1,872 completed
calls above), read with the catalogue before and after these grants:

| | before | after |
|---|---|---|
| completed calls that name a granted module | 7 | 1,544 |
| modules `verify-claims` lists as classified by no row | 128 | 104 |

The 24 names that left the list: `std::option::Option`, `std::result::Result`,
`std::vec::Vec`, `std::string::String`, `str`, `slice`, `bool`, `char`, `u8`,
`u64`, `usize`, and the traits `Iterator`, `IntoIterator`, `FromIterator`,
`DoubleEndedIterator`, `Clone`, `From`, `Into`, `TryFrom`, `AsRef`, `Default`,
`Ord`, `ToString`, `ToOwned`. None joined it. Of the 104 left, 43 are
the standard library's and were not taken up here (`std::path::Path` and
`std::path::PathBuf`, refused above; `std::cell::RefCell`, `std::fs::Metadata`,
`std::io::Read`, `std::ffi::OsStr`, `std::error::Error`, ...), and the rest
are the dependencies' (`bstr`, `regex_automata`, `termcolor`, ...).

### What this audit does NOT do

- It does not read the implementors. A trait grant says the trait adds no
  I/O of its own; it rests on the producer of every reading implementor being
  rowed or ungranted, checked for the std iterators named above and for
  nothing else.
- It does not cover a call the syntax arm types by a written path when the
  method is the element's (`v.extend(lines)` reads through `lines`, made
  elsewhere).
- It does not audit `std::rc::Rc`, `std::cell::RefCell`, `std::ffi::OsStr`,
  `std::error::Error` or `std::borrow::Borrow`, which the same index names.
