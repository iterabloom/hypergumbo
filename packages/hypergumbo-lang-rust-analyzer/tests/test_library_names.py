# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-rust-analyzer/src/hypergumbo_lang_rust_analyzer/library_names.py
"""A rust-analyzer symbol outside the workspace is named the way code writes
a call of it, or not at all.

The symbol strings are the ones rust-analyzer 1.94.0 wrote for the recorded
aardvark-dns crate (``recorded/aardvark_dns/index.scip``), with the package
version shortened. Each test states one rule of the module's docstring and a
control beside it that must name nothing.
"""
from __future__ import annotations

from typing import Optional

import pytest

from hypergumbo_lang_rust_analyzer.library_names import (
    PRELUDE,
    PRELUDE_FUNCTIONS,
    Member,
    Owner,
    WrittenPaths,
    member,
    module_of,
    owner_name,
)

STD = "rust-analyzer cargo std https://github.com/rust-lang/rust/library/std "
CORE = "rust-analyzer cargo core https://github.com/rust-lang/rust/library/core "
ALLOC = "rust-analyzer cargo alloc https://github.com/rust-lang/rust/library/alloc "
HICKORY = "rust-analyzer cargo hickory-proto 0.25.2 "
TOKIO = "rust-analyzer cargo tokio 1.48.0 "

NOTHING_WRITTEN = WrittenPaths({})


def _named(symbol: str, written: WrittenPaths = NOTHING_WRITTEN,
           document: str = "src/main.rs") -> Optional[tuple[str, str]]:
    found = member(symbol)
    if found is None:
        return None
    module = module_of(found, document, written)
    return (module, found.name) if module is not None else None


class TestTheNameInABracket:
    @pytest.mark.parametrize(("written", "name"), [
        ("Vec<T, A>", "Vec"),
        ("HashMap<K, V, S, A>", "HashMap"),
        ("String", "String"),
        ("str", "str"),
        ("&str", "str"),
        ("&'a str", "str"),
        ("&mut Vec<T>", "Vec"),
        ("&'a mut Vec<T>", "Vec"),
        ("dyn Error", "Error"),
        ("&dyn Error", "Error"),
        ("[T]", "slice"),
        ("&[T]", "slice"),
        ("[T; N]", "array"),
        ("PartialEq<&B>", "PartialEq"),
        ("Extend<&'a T>", "Extend"),
        ("io::Error", "Error"),
        ("usize", "usize"),
    ])
    def test_a_type_or_a_trait(self, written: str, name: str) -> None:
        assert owner_name(written) == name

    @pytest.mark.parametrize("written", [
        "T", "&A", "&mut T",         # a generic parameter, by its spelling
        "*const T", "*mut u8",       # a raw pointer
        "(A, B)", "()",              # a tuple
        "fn(A) -> B",                # a function pointer
        "!", "",
    ])
    def test_what_has_no_name(self, written: str) -> None:
        assert owner_name(written) is None


class TestWhatASymbolNames:
    def test_a_method_of_an_inherent_impl_is_on_the_self_type(self) -> None:
        assert member(ALLOC + "vec/impl#[`Vec<T, A>`]len().") == Member(
            "len", (Owner("Vec", "std", ("vec",)),))
        assert member(STD + "collections/hash/map/impl#[`HashMap<K, V, S, A>`]contains_key().") == Member(
            "contains_key", (Owner("HashMap", "std", ("collections", "hash", "map")),))

    def test_a_method_of_a_trait_impl_is_the_trait_s(self) -> None:
        """Whatever type it is called on; the bracket does not say which
        crate declares the trait."""
        assert member(HICKORY + "op/message/impl#[Message][Clone]clone().") == Member(
            "clone", (Owner("Clone", None),))
        assert member(CORE + "convert/impl#[T][`Into<U>`]into().") == Member(
            "into", (Owner("Into", None),))

    def test_a_trait_s_method_called_on_a_primitive_is_not_the_primitive_s(self) -> None:
        """``"host:80".to_socket_addrs()`` resolves a name: it is
        ``ToSocketAddrs``'s method, and no statement about ``str`` covers it."""
        symbol = STD + "net/socket_addr/impl#[str][ToSocketAddrs]to_socket_addrs()."
        assert member(symbol) == Member("to_socket_addrs", (Owner("ToSocketAddrs", None),))
        assert _named(symbol) is None
        written = WrittenPaths({"src/main.rs": {"ToSocketAddrs": "std::net::ToSocketAddrs"}})
        assert _named(symbol, written) == ("std::net::ToSocketAddrs", "to_socket_addrs")

    def test_a_method_a_trait_declares(self) -> None:
        assert member(CORE + "iter/traits/iterator/Iterator#filter().") == Member(
            "filter", (Owner("Iterator", "std", ("iter", "traits", "iterator")),))

    def test_a_variant_is_a_member_of_its_enum(self) -> None:
        assert member(CORE + "result/Result#Ok#") == Member(
            "Ok", (Owner("Result", "std", ("result",)),))

    def test_a_free_function_has_no_owner(self) -> None:
        assert member(STD + "fs/remove_file().") == Member(
            "remove_file", (Owner(None, "std", ("fs",)),))

    def test_a_dependency_s_crate_is_spelled_as_a_path_spells_it(self) -> None:
        found = member(HICKORY + "rr/resource/impl#[`Record<R>`]name().")
        assert found is not None and found.owners[0].crate == "hickory_proto"

    @pytest.mark.parametrize("symbol", [
        STD + "collections/hash/map/HashMap#",                 # a type
        STD + "fs/",                                           # a module
        STD + "io/error/Error#kind.",                          # a field
        STD + "macros/println!",                               # a macro
        CORE + "ptr/const_ptr/impl#[`*const T`]add().",        # a Self type with no name
        CORE + "tuple/impl#[`(T,)`][`PartialEq<(U,)>`][X]eq().",  # three brackets
        CORE + "cmp/impls/impl#[`&A`][`(B, C)`]eq().",          # a trait bracket with no name
        CORE + "iter/traits/iterator/Iterator#Item#next().",   # a method under two types
        CORE + "result/impl#",                                 # an impl itself
        CORE + "result/impl#[`Result<T, E>`]",                 # a bracket and no member
        "local 7",
        "not a symbol",
        STD + "remove_file().",                                # one descriptor
        STD + "fs/read().inner().",                            # a function inside a function
    ])
    def test_what_names_no_member(self, symbol: str) -> None:
        assert member(symbol) is None


class TestAPrimitiveIsItsOwnName:
    @pytest.mark.parametrize(("symbol", "named"), [
        (CORE + "str/impl#[str]parse().", ("str", "parse")),
        (ALLOC + "str/impl#[str]to_lowercase().", ("str", "to_lowercase")),
        (CORE + "slice/impl#[`[T]`]iter().", ("slice", "iter")),
        (CORE + "array/impl#[`[T; N]`]map().", ("array", "map")),
        (CORE + "num/impl#[usize]checked_add().", ("usize", "checked_add")),
    ])
    def test_named_with_nothing_written(self, symbol: str, named: tuple[str, str]) -> None:
        assert _named(symbol) == named

    def test_a_dependency_s_type_of_a_primitive_s_name_is_not_the_primitive(self) -> None:
        assert _named(HICKORY + "rr/impl#[str]label().") is None


class TestAPreludeNameIsThePreludesPath:
    @pytest.mark.parametrize(("symbol", "named"), [
        (CORE + "result/impl#[`Result<T, E>`]unwrap().", ("std::result::Result", "unwrap")),
        (CORE + "option/impl#[`Option<T>`]is_some().", ("std::option::Option", "is_some")),
        (CORE + "result/Result#Err#", ("std::result::Result", "Err")),
        (CORE + "option/Option#Some#", ("std::option::Option", "Some")),
        (ALLOC + "vec/impl#[`Vec<T, A>`]push().", ("std::vec::Vec", "push")),
        (ALLOC + "string/impl#[String]from_utf8().", ("std::string::String", "from_utf8")),
        (ALLOC + "string/ToString#to_string().", ("std::string::ToString", "to_string")),
        (CORE + "iter/traits/iterator/Iterator#collect().", ("std::iter::Iterator", "collect")),
        (CORE + "convert/impl#[T][`Into<U>`]into().", ("std::convert::Into", "into")),
        (CORE + "future/future/Future#poll().", ("std::future::Future", "poll")),
        # A trait impl: the trait, by name alone.
        (ALLOC + "string/impl#[String][Clone]clone().", ("std::clone::Clone", "clone")),
        (CORE + "ops/bit/impl#[bool][Not]not().", None),          # ``Not`` is in no prelude
        (CORE + "mem/drop().", ("std::mem", "drop")),
    ])
    def test_named_with_nothing_written(
        self, symbol: str, named: Optional[tuple[str, str]],
    ) -> None:
        assert _named(symbol) == named

    def test_the_table_is_the_2024_prelude(self) -> None:
        """``std/src/prelude/v1.rs`` and ``core/src/prelude/mod.rs`` of Rust
        1.94.0: 39 types and traits, 5 functions. ``Debug`` and ``Hash`` are
        the derive macros there, not the traits."""
        assert len(PRELUDE) == 39 and len(PRELUDE_FUNCTIONS) == 5
        assert "Debug" not in PRELUDE and "Hash" not in PRELUDE
        assert all(path.rsplit("::", 1)[-1] == name for name, path in PRELUDE.items())

    def test_a_dependency_s_own_type_of_a_prelude_name(self) -> None:
        """An inherent impl says its crate: ``anyhow``'s is not the
        prelude's, and nothing imports it here."""
        assert _named("rust-analyzer cargo mycrate 1.0.0 result/impl#[`Result<T>`]context().") is None

    def test_a_dependency_s_function_of_a_prelude_name(self) -> None:
        assert _named(TOKIO + "task/drop().") is None


class TestAPathTheWorkspaceWrites:
    WRITTEN = WrittenPaths({
        "src/main.rs": {
            "HashMap": "std::collections::HashMap",
            "Map": "std::collections::BTreeMap",          # an alias
            "Mutex": "std::sync::Mutex",
            "Write": "std::io::Write",
            "Message": "hickory_proto::op::Message",
            "spawn": "tokio::spawn",
            "DnsHandle": "hickory_proto::xfer::DnsHandle",
            "config": "crate::config",                    # the workspace's own
            "helper": "super::helper",
            "serde": "serde",                             # one segment
        },
        "src/fmt.rs": {"Write": "std::fmt::Write", "Display": "std::fmt::Display"},
        "src/net.rs": {"Ipv4Addr": "std::net::Ipv4Addr", "Error": "std::io::Error"},
        "src/other.rs": {"Error": "std::fmt::Error"},
    })

    @pytest.mark.parametrize(("symbol", "named"), [
        # Declared in private modules, written by the public path.
        (STD + "collections/hash/map/impl#[`HashMap<K, V, S, A>`]insert().",
         ("std::collections::HashMap", "insert")),
        (STD + "sync/poison/mutex/impl#[`Mutex<T>`]lock().", ("std::sync::Mutex", "lock")),
        # An import under another name is still the path of the type.
        (ALLOC + "collections/btree/map/impl#[`BTreeMap<K, V, A>`]get().",
         ("std::collections::BTreeMap", "get")),
        # Another file of the workspace writes it.
        (CORE + "net/ip_addr/impl#[Ipv4Addr]new().", ("std::net::Ipv4Addr", "new")),
        # A dependency.
        (HICKORY + "op/message/impl#[Message]new().", ("hickory_proto::op::Message", "new")),
        # A trait impl of a dependency's trait, by the path a file imports.
        (HICKORY + "client/impl#[Client][DnsHandle]send().",
         ("hickory_proto::xfer::DnsHandle", "send")),
        # A free function: the module its written path is in.
        (TOKIO + "task/spawn/spawn().", ("tokio", "spawn")),
    ])
    def test_named_by_the_written_path(self, symbol: str, named: tuple[str, str]) -> None:
        assert _named(symbol, self.WRITTEN) == named

    def test_the_calling_file_s_path_comes_before_another_file_s(self) -> None:
        """``Write`` is ``std::io::Write`` in one file and ``std::fmt::Write``
        in another; the trait impl does not say which, the file does."""
        symbol = STD + "fs/impl#[`&File`][Write]write_all()."
        assert _named(symbol, self.WRITTEN, "src/main.rs") == ("std::io::Write", "write_all")
        assert _named(symbol, self.WRITTEN, "src/fmt.rs") == ("std::fmt::Write", "write_all")

    def test_what_the_symbol_says_picks_between_two_written_paths(self) -> None:
        """A method the trait declares states its modules: ``fmt`` is among
        ``core::fmt``'s, ``io`` is not."""
        symbol = CORE + "fmt/Write#write_str()."
        assert _named(symbol, self.WRITTEN, "src/lib.rs") == ("std::fmt::Write", "write_str")
        assert _named(symbol, self.WRITTEN, "src/main.rs") == ("std::fmt::Write", "write_str")

    def test_two_written_paths_that_both_agree_name_nothing(self) -> None:
        """``Write`` is written ``std::io::Write`` and ``std::fmt::Write``,
        and a trait impl's trait is looked up by name alone: in a file that
        imports neither, the two files' paths tie."""
        assert _named(STD + "fs/impl#[`&File`][Write]write_all().", self.WRITTEN, "src/lib.rs") is None

    def test_the_calling_file_s_two_paths_name_nothing(self) -> None:
        """Two paths in the calling file itself: the other files are not
        asked to break the tie."""
        written = WrittenPaths({
            "src/a.rs": {"Write": "std::io::Write", "FmtWrite": "std::fmt::Write"},
            "src/b.rs": {"Write": "std::io::Write"},
        })
        symbol = STD + "x/impl#[Sink][Write]flush()."
        assert _named(symbol, written, "src/a.rs") is None
        assert _named(symbol, written, "src/b.rs") == ("std::io::Write", "flush")

    def test_a_written_path_of_another_crate_does_not_agree(self) -> None:
        assert _named("rust-analyzer cargo other 1.0.0 op/impl#[Message]new().", self.WRITTEN) is None

    def test_a_written_path_through_other_modules_does_not_agree(self) -> None:
        """``std::sync::Mutex`` is not the ``Mutex`` declared in ``std::thread``."""
        assert _named(STD + "thread/impl#[`Mutex<T>`]lock().", self.WRITTEN) is None

    @pytest.mark.parametrize("symbol", [
        STD + "str/pattern/impl#[`Chars<'a>`]next().",       # a type nothing imports
        STD + "fs/remove_file().",                           # a function nothing imports
        "rust-analyzer cargo mycrate 1.0.0 config/impl#[config]load().",   # only `crate::config` is written
        "rust-analyzer cargo mycrate 1.0.0 impl#[serde]run().",            # only a one-segment path
        "rust-analyzer cargo mycrate 1.0.0 x/impl#[helper]run().",         # only `super::helper`
    ])
    def test_what_no_use_declaration_names(self, symbol: str) -> None:
        assert _named(symbol, self.WRITTEN) is None

    def test_a_document_with_no_table(self) -> None:
        assert _named(STD + "collections/hash/map/impl#[`HashMap<K, V, S, A>`]insert().",
                      self.WRITTEN, "src/absent.rs") == ("std::collections::HashMap", "insert")
