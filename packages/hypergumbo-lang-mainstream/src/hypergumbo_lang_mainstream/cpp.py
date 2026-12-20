# SPDX-License-Identifier: AGPL-3.0-or-later
"""C++ analysis pass using tree-sitter-cpp.

This analyzer uses tree-sitter to parse C++ files and extract:
- Class, struct and union DEFINITIONS (``_emit_cpp_type_definition``). A
  specifier without a body mints nothing when it only names a type: a
  forward declaration (``class Fwd;``, nested ``class Impl;``), a ``friend
  class F;``, an elaborated type specifier (``void f(class X *p)``)
  (``_cpp_names_a_type``, WI-rosog): a ``class`` node for each beside the
  definition would tie same-named ones in the stable id (scheme v21). A class
  the analyzed files forward-declare and never define keeps ONE node, its
  first forward declaration by path (``_cpp_undefined_forward_classes``):
  rocksdb's ``db/`` defines ``DB::Put`` against ``class DB;`` alone. A
  bodiless class head that is parse recovery is still minted: it is the only
  symbol that class has. Three class-macro shapes that produce such
  recovery (``class EXPORT X : B {``, ``class X FINAL : B {``, a member
  macro call with no ``;``) are blanked for the parse of a damaged file,
  or of one whose parse misreads a class head with no ERROR
  (``struct MOZ_STACK_CLASS Closure {``, ``cpp_misread_class_heads``)
  (``CppAnalyzer.parse_source``, ``_cpp_macro_respelling``; WI-divus);
  attribute macros beside a declarator
  (``void Lock() MOZ_CAPABILITY_ACQUIRE() {``) are blanked where that has
  less damage (``_cpp_blank_attribute_macros``)
- Gecko's XPCOM and cycle-collection macros (``cpp_xpcom``, one table):
  their calls are blanked for the parse of every file that makes one,
  unless that parse has more damage than the parse without it; the
  members they DEFINE are ``method`` symbols at the macro
  (``Foo::QueryInterface`` at ``NS_IMPL_ISUPPORTS``, with
  ``meta.expanded_from_macro``), and those they only declare join the
  class's ``virtual_members`` / ``override_members``
  (``_emit_xpcom_members``)
- Base classes: a class or struct with a base list records it in
  ``meta["base_classes"]`` (``_extract_base_classes_cpp``) for the
  inheritance linker, and ``meta["virtual_members"]`` /
  ``["override_members"]`` / ``["static_members"]`` (``_cpp_member_dispatch_meta``,
  WI-digaj): the member-function names declared ``virtual`` (or
  ``override`` / ``final``), ``override`` / ``final``, and ``static`` in the
  class body (``["declared_members"]``: the others it declares with no body). These keywords exist only on the in-class declaration, never
  on an out-of-line definition, so the class carries them for
  ``type_hierarchy``; a member DEFINED inline also carries its own as
  ``modifiers``
- Enum declarations
- Function definitions (standalone and class methods). A definition is
  public API (``is_exported``) when it is inside ``extern "C"``, or when it
  is a ``function`` (not a member), not ``static``, not in an unnamed
  namespace, and the file or a header it reaches declares its name with an
  export macro (``_mark_exported_functions`` over
  ``include_closure.exported_functions``); a definition with neither fact
  leaves ``is_exported`` unset (unobserved)
- A member the language runs by itself on values of its class carries
  ``meta["runs_with_type"]``, read from the grammar's name leaf
  (``_cpp_language_run_leaf``): a destructor (``destructor_name``, ``~C``)
  ``"destructor"``, an operator (``operator_name``: ``operator==``,
  ``operator=``, ``operator()``, ``operator[]``, ``operator<<``, ``operator
  new``) ``"operator"``, a conversion function (``operator_cast``:
  ``operator bool``, ``operator T``) ``"conversion"``. No call expression
  names these, so no ``calls`` edge reaches them; the dead-code reader's
  hop from a constructed type to the members it ``contains`` reads the
  fact. It is written on a ``method`` alone, defined in the class body or
  out of it (``D::~D() {}``, ``bool D::operator==(..) const {}``), of a
  class template too, and on a ``= default`` or pure virtual (``virtual
  ~I() = 0;``) definition. Not on: a constructor (the construction hop
  reaches it), a member ``= delete`` (it never runs), a declaration without
  a body (no symbol is emitted for it; the fact sits on its definition).
  LIMITS: a free operator function (``bool operator==(const E&, const
  E&)``, a ``friend`` defined in the body) is a ``function`` and has no
  owner type for the hop to start from, so it carries no fact although the
  language runs it too; a free operator defined under a namespace
  qualifier (``bool ns::operator==(..)``) is read as a ``method`` by its
  qualified name and carries the fact with no class containing it
- Pure-virtual methods, which carry ``modifiers=[visibility, "virtual",
  "abstract"]``; the enclosing class is marked ``abstract`` in turn
  (``_emit_cpp_pure_virtual`` / ``_cpp_has_pure_virtual``). Each records its
  ``meta["parameters"]`` and takes the ADR-0035 producer stable_id over them
  (``declared_arity_stable_id``), so ``find(int)`` / ``find(int, int)`` differ
- Data-member fields, one ``field`` Symbol per class/struct member
  (``_emit_cpp_field_symbols``)
- Enum members, one ``field`` Symbol per enumerator named ``Color::Red``
  (WI-dorop)
- Namespace- and module-scope variables (``variable`` Symbols)
- Namespace aliases (used as resolution path hints, ADR-0007)
- An import table per file (``_cpp_import_scope``, ADR-0064), handed to
  the linkers in ``AnalysisResult.import_scopes``: a using-directive
  (``using namespace N;``) is an open wildcard, a using-declaration
  (``using N::f;``) or a namespace alias a named binding, and the file's
  unnamed namespace and namespace-scope ``static`` declarations a wildcard
  on the file's own unit (``_cpp_unit``)
- Each declaration's full declared name in ``qualified_name``
  (``_cpp_full_name``): the enclosing namespaces and classes, then the
  name (``N::C::f``). A member of a class-template specialization is under
  the specialization, its arguments in one spelling (``N::Tp<a::B>::f``);
  one of the primary template is under the template (``N::Tp::f``). A source
  file's unnamed namespace and namespace-scope ``static`` declarations sit under a scope
  named after the file (``(anonymous namespace of a.cpp)``), so two files'
  internal ``helper`` stay apart; a header's get no such scope
- Function call relationships: a call is bound here only to a member of
  the caller's own class (``own_member``) or an internal-linkage function
  (``own_internal``) that this file defines, to the one definition a
  ``using Base::f;`` of the caller's class brings in (``brought_in``), to
  the one definition its receiver's declared type selects
  (``report_receiver_call``), to a member of a class-template
  specialization (``report_template_call``), or to the destructors that
  ``delete p``, ``p->~T()`` or a destructor runs (``report_destruction``,
  ``destroyed_with``); every other
  call goes out as an unresolved stub with its facts, and the linkers bind it (ADR-0064;
  details below)
- Include directives
- Object instantiation (new expressions, ``std::make_unique<T>`` /
  ``make_shared<T>``, stack construction, and compound literals). Each is
  an ``instantiates`` stub naming the type as written, with its argument
  count; the linkers bind it to the class (ADR-0064) and draw a second edge to the one declared
  constructor that takes the count. A count of one chooses none (it may be a copy); then, or when
  several take the count, a walk reaches every constructor of the class (``construction``)
- Constructions a constructor makes before its body (WI-rosog): each direct
  base and each data member that is an object (no pointer, reference or
  array declarator, not ``static``), with the arguments the initializer list
  gives it (``: Base(x), m_(y)``), or a braced default member initializer
  (``M q{1, 2};``), or none (its default constructor); a defaulted copy or
  move constructor passes each its one argument, a delegating constructor
  (``D() : D(1)``) constructs its own class only, a deleted one nothing. A
  class that declares no constructor makes them from the class itself (its
  implicit constructor). Each is the stub a ``T x;`` gets
  (``_cpp_constructed_parts``, ``construct_parts``); a class defined twice
  under one qualified name with different members gets none
- Dispatch table edges (function pointers in array initializers, static or
  not, at file scope or inside a function),
  plus ``references`` edges carrying ``meta.ref_construct='dispatch_table'``
  for the USE of a dispatch table inside a lookup function, which completes
  the chain from caller through lookup to dispatched target
- Function-pointer references (address-of expressions like `&func` or `&Class::method`)
- Bare-value function references: a function named as a value -- a pointer
  initialiser (``int (*q)(void) = f1;``, at file scope too), an assignment,
  a return operand, a designated or positional aggregate element outside an
  array table -- gives a ``references`` edge with
  ``evidence_type="function_reference"``. A bare name that a parameter,
  template parameter, local, range-for variable, enumerator or file-scope
  variable declares (``c_family_declares_local``), or that reads as a class
  member (``_cpp_bare_value_is_a_member``), gets none
- Module attribute references for iostream IO (`std::cout`/`std::cerr`/`std::cin` and namespace-alias attribute reads; feeds io-boundaries)

Call-edge details:

- **Anchor**: a call in no function (a global initialiser) is anchored on
  the file's anchor symbol (``file_anchor_symbol``), except for
  ``c_family_is_not_a_call`` shapes. Every edge inside a definition the
  analyzer cannot honestly name (``PFX(f)(args)``, the export-macro class
  misparse ``class API X : public MoveOnly<X, Y> {..}``) is drawn from the
  enclosing context -- an outer function, or the file anchor -- and carries
  ``meta["src_stands_in_for"] = "unnamed_definition"`` (WI-tikop). The
  enclosing definition is found by its
  POSITION (``symbols_at`` / ``symbol_declared_by`` over ``file_symbols()``),
  never its short name: the name-keyed view keeps one symbol per name, so of
  ``P::run``/``Q::run`` or two overloads every call, ``new``, dispatch-table
  use and ``std::cout`` read would be drawn from the last (WI-saduj).
- **Definition names**: found at any declarator depth by the shared
  ``c_family_declarator`` walk (``hypergumbo_core.analyze.c_family``) (``char **f()``, ``int *&f()``, a function
  returning a function pointer), and for every leaf tree-sitter-cpp gives a
  definition: qualified and plain identifiers, an explicit specialisation
  (``template <> void f<int>(int)``, named ``f``), ``operator==``, a
  destructor and a conversion operator (WI-saduj). A definition in a class
  body -- directly, as a member template, or in a ``#if`` block of the body
  (``_cpp_in_class_body``) -- is a ``method`` named ``C::name``: the
  constructor ``C() {}`` is ``C::C`` as an out-of-class ``C::C() {}`` is, and
  ``template <class T> void f(T) {}`` is ``C::f`` (WI-rugin). A ``friend``
  defined there is a free function.
- **Qualified class names** (INV-tohuj): a class, struct or enum DEFINED under
  a qualified name -- the pimpl idiom's ``class OnlineStream::Impl { .. }`` --
  is named as declared, template arguments dropped unless its last part has
  them (``template <> struct IPC::Tp<int>`` keeps them; ``_cpp_type_name``), with
  its fields and enumerators; its members are ``OnlineStream::Impl::m``, the
  name an out-of-line ``void OnlineStream::Impl::m() {}`` already has, and a
  bare call in its body binds its own member. A union owns its members
  (``U::U``, ``U::um``). An explicit receiver whose declared type names a
  class nested in the caller's class (``unique_ptr<Impl> impl_`` in
  ``OnlineStream``) goes out unresolved with that type (``Impl``) in
  ``receiver_type_hint``, and the inherited_calls linker binds the pimpl
  forward ``impl_->Run()`` to ``OnlineStream::Impl::Run``.
- **Member calls**: ``this->a->b()`` is typed through class field types
  (``_resolve_cpp_field_chain``), and that type is its
  ``receiver_type_hint``. A member call whose receiver is not
  typed -- neither by the ``this->`` field chain nor by a declared receiver
  type (see **Explicit receivers**) -- goes out as an unresolved call, marked
  ``stdlib_member_name`` when its method name is in ``_CPP_STL_METHODS``
  (``v.clear()``); no step binds it by its name, whatever the name
  (``LIBRARY_NAMES_SCREENED`` is off). A bare or ``this->`` call that is
  neither a member of the caller's own class defined in this file
  (``own_member``), an internal-linkage function of this file
  (``own_internal``) nor the one base member a ``using Base::f;`` of its
  class brings in (``brought_in``) goes out unresolved, with ``enclosing_class`` in a
  member function; the linkers decide it.
- **Explicit receivers** (WI-lamij): ``impl_->Generate()`` / ``m.Forward()`` is
  a call on a VALUE. Its receiver is typed where the source declares it -- a
  local or parameter of the enclosing function, else a field of the caller's
  class (``class_field_types``, which unwraps ``unique_ptr<T>`` / ``T*``); a
  smart pointer's own ``.`` member is not the pointee's
  (``_cpp_receiver_class``). A typed call is bound here to the one
  definition its declared type selects (``report_receiver_call``); one the
  argument count leaves among overloads goes out unresolved with them in
  ``candidates``, one whose member the tree declares and does not define
  names that class as its module, and one whose member no known class
  declares goes out unresolved with its type in ``receiver_type_hint``,
  which the inherited_calls linker looks up and walks. An untyped one
  never takes the enclosing class as its hint, a same-file short-name hit or
  an ``enclosing_class`` stamp: those are implicit-``this`` evidence, and the
  pimpl idiom (``X::Generate`` forwarding to ``impl_->Generate``) turns them
  into a false SELF-call.
- **Class-template specializations** (``cpp_templates``): ``Tp<X>::f()``, and
  ``x.f()`` on an ``x`` declared ``Tp<X>``, where the run specializes ``Tp``,
  is bound here to the member of the specialization ``X`` selects (or of the
  class it inherits ``f`` from), and is otherwise unresolved with the
  definitions it can mean as its ``candidates``; no linker binds it to the
  primary template's ``f``. A call of a free function template whose body
  calls ``Tp<P>::m(..)`` gets, beside its own edge, one to the ``m`` that the
  declared types of its arguments select, with the function template in
  ``derived_from`` (``report_template_call``).
- **Included-header primitives**: a free, unqualified call of a name the I/O
  catalogue says a header the file sees declares
  (``declared_by_an_included_header``) is emitted unresolved with the
  include-set module hint, and the name goes into the file's
  ``ImportScope.library_globals``. Where the linkers' scope walk reaches the
  global namespace for it, only a definition in the calling file answers, so
  a same-named shim elsewhere in the repo does not capture a libc call; an
  enclosing namespace or class that declares the name still answers first.
- **Unresolved module hint**: for a call on no receiver, when the file has
  any ``#include``, the hint
  is the comma-joined set of headers it can see -- its own includes, quoted
  and angled, and everything a header found in the repository includes,
  transitively (``include_closure``, INV-zikul), less the names of in-repo
  headers reached only transitively, which are read but not named
  (``transitive_in_repo=False``) -- prefixed with ``std``
  when the call names ``std::`` or the file has ``using namespace std``
  (``_CPP_CATALOGUE_NAMESPACES``); otherwise the ``external`` sentinel.
  A set of two or more is written as a ``module-set-`` handle and stored
  once in the map's ``module_sets`` (``hypergumbo_core.module_sets``,
  INV-jahuf); io_boundary expands it back, so the two quantifiers read the
  same list.
  Member calls carry ``call_construct="method"``; an unresolved one carries
  the ``external`` sentinel: its home is the receiver's type, which no
  header names.
- **Scope** (INV-fabih): every stable_id's qualified-name slot holds the
  enclosing namespaces and classes the name does not already spell
  (``_cpp_scope_slot``), so two nested ``class Inner`` (or two in sibling
  namespaces, or two namespace-level ``run``) and their members do not tie.
  Top-level declarations and members of top-level classes hash an empty
  slot. The preprocessor branches open at a declaration are in the slot
  too (scheme v19), at the level they open in (``c_family_open_guards``,
  WI-sifar; a whole-file include guard is not a branch), so ``K::run`` under
  ``#ifdef FAST`` and under its ``#else`` do not tie; and so are the
  functions and bound lambdas enclosing a local declaration, by name and
  hashed parameter types (WI-finam: the locals of ``h(int)`` and
  ``h(double)`` do not tie), and its cv- and ref-qualifiers (v20).
- **Qualified members** (WI-pohom-turot): a member function's ``const`` /
  ``volatile`` / ``&`` / ``&&`` after its parameter list fill the
  decorators slot (``c_family_function_qualifiers``), so ``T& data()`` and
  ``const T& data() const`` do not tie; an in-class definition, an
  out-of-class one and a pure virtual read them off the same declarator.
- **Overloads** (WI-hilum): every definition records its parameters in
  ``meta["parameters"]`` (``hypergumbo_core.overload_arity``), and its
  stable_id hashes them (``node_declared_arity_stable_id``, WI-tusad; they sit
  under the declarator, where ``compute_stable_id`` alone does not find them
  and would tie ``run()`` / ``run(int)`` on ``param_count 0``), with a
  default written only on a separate prototype merged in at registration
  (``_merge_prototype_defaults``). The stable id hashes each parameter type
  as the file's using-declarations spell it out (``_cpp_hashed_parameters``);
  ``meta["parameters"]`` keeps the type as written. A call the analyzer
  binds itself (a member of the caller's own class, or an internal-linkage
  function, that this file defines) is chosen among those definitions by
  the call's argument count (``choose``, over ``choose_overload``); a call
  on a receiver of known declared type is chosen by its count, then by its
  argument types (``on_receiver``); every other call carries
  ``argument_count`` and the linkers choose. Several that
  can take the call are a tie (ADR-0064 ruling 4), except ``#if``
  alternatives with one signature: the call is the unresolved stub any
  other call of that shape is (its argument count, ``enclosing_class``,
  ``call_construct``) and lists them in ``meta["candidates"]``; a linker
  that finds the same overloads keeps the tie (``inherited_calls``). When
  none can, a single definition is still bound, and of several none is.
  The overload set includes member templates and constructors, which are
  members of their class (WI-rugin), so ``Init()`` in a constructor binds
  the zero-parameter ``Init``, not ``template <class M> Init(M*)``
  (WI-jidot). A non-template beside a function template that both take the
  count is a tie too: C++ prefers the non-template only when the two are
  equally good for the arguments, which their types decide, and they are
  not read (a ``Manager*`` argument makes only the template viable).
  A ``new`` is an ``instantiates`` stub with its argument count
  (``new T`` and ``new T[n]`` pass none, ``new T{a, b}`` two), chosen
  among the constructors as any construction is.
  A call on an explicit receiver other than ``this`` is not
  re-chosen: with no receiver type the overload set is a guess, and in the
  pimpl idiom its arity match is the caller itself.
- **Callbacks**: a bare identifier argument that names a function of the
  run, and no local value of the caller, is reported as an unresolved call
  of that name (a callback the callee will make); the linkers bind it.
- **I/O stamps**: ``stamp_io_mode_from_call`` records a literal mode
  argument as ``io_mode``, and ``_cpp_stream_target_kind`` stamps
  ``io_target_kind`` on ``std::getline`` from ``std::cin`` or the stream's
  declared type (``ifstream`` -> ``host_path``, ``stringstream`` ->
  ``in_memory``); anything unproven stamps nothing.

If tree-sitter with C++ support is not installed, the analyzer
warns and returns a skipped result.

How It Works
------------
1. Check if tree-sitter-cpp is available
2. If not available, return skipped result (not an error)
3. Two-pass analysis:
   - Pass 1: Parse all files, extract all symbols into global registry
   - Pass 2: Report calls and instantiations with their facts; bind only a
     call of the caller's own class's member, of an internal-linkage
     function this file defines, of a base member a using-declaration
     brings in, of the one definition its receiver's declared type
     selects, of a member of a class-template specialization, or of a
     destructor that ``delete`` or a destructor runs (the linkers decide
     the rest, ADR-0064)
4. Detect include directives and new expressions
5. Header dedup: a ``.h`` file is included only when ``header_owner``
   gives it to C++: the repo holds a C++ file (``.cpp``/``.cc``/``.cxx``
   or ``.hpp``/``.hxx``) and the header carries no ObjC marker.  In pure C
   repos, ``.h`` files belong to the C analyzer.
6. Objective-C++: a ``.mm`` file, and a ``.h`` that ``header_owner`` gives
   to ObjC but that holds C++, are read as well. ObjC owns them; this
   analyzer parses their C++ view (``objcxx.cpp_view``: the same length,
   the ObjC respelled for tree-sitter-cpp), and a run that reads every
   file keeps their C++ functions for the ObjC analyzer
   (``share_cxx_functions``).

Why This Design
---------------
- Optional dependency keeps base install lightweight
- Uses tree-sitter-cpp package for grammar
- Two passes let a file ask the run's class and function names: a filter
  on which calls and constructions it reports, and the target of a
  function named as a value (``&f``, ``= f``)
- Same pattern as other language analyzers for consistency
- Header dedup avoids phantom C++ symbols in pure C repos (e.g., git, Linux kernel)
- Uses iterative traversal to avoid RecursionError on deeply nested code
"""
from __future__ import annotations

import bisect
import hashlib
import re
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Iterator, NamedTuple, Optional, TypeAlias

from hypergumbo_core.discovery import file_budget_active, find_files
from hypergumbo_core.module_sets import module_slot
from hypergumbo_core.ir import (
    AnalysisRun, Edge, NodeId, Span, Symbol, UsageContext, make_pass_id,
)
from hypergumbo_core.overload_arity import (
    PARAMETERS_KEY, choose_overload, declared_arity,
    declared_arity_stable_id, narrow_by_arity, nested_member_qualified_name,
    nested_qualified_name, node_declared_arity_stable_id,
)
from hypergumbo_core.member_names import mask_type_arguments, split_outside_arguments
from hypergumbo_core.symbol_kinds import is_initializer
from hypergumbo_core.symbol_resolution import NameResolver
from hypergumbo_core.import_scope import ImportScope
from hypergumbo_core import resolved_by
from hypergumbo_core.analyze.c_family import (
    c_family_array_declarator, c_family_declarator, c_family_declares_local,
    c_family_file_scope_variables, c_family_has_c_linkage, c_family_in_unnamed_namespace,
    c_family_is_static, c_family_is_value_operand,
    c_family_parameter_list, c_family_parameters,
    CFamilyAncestors, c_family_around,
    c_family_callable_label, c_family_function_qualifiers, c_family_parse_damage,
    c_family_scope_chain, c_family_with_guards,
)
from hypergumbo_core.analyze.edge_source import mark_stand_in
from hypergumbo_lang_mainstream.c import c_family_is_not_a_call
from hypergumbo_lang_mainstream.cpp_templates import (
    OPAQUE, READ_NODES, CppType, Place, Reached, call_arguments,
    explicit_arguments, parse_type, qualified_callee,
)
from hypergumbo_lang_mainstream.cpp_receivers import CppReceivers, Member, same_but_namespaces
from hypergumbo_lang_mainstream.cpp_xpcom import (
    foreign_definitions, run_foreign_definitions, runtime_caller, xpcom_macro_calls,
    xpcom_members, xpcom_parse,
)
from hypergumbo_lang_mainstream.header_owner import cpp_headers
from hypergumbo_lang_mainstream.objcxx import cpp_view, share_cxx_functions
from hypergumbo_lang_mainstream.cpp_for_condition import for_condition_respelling
from hypergumbo_lang_mainstream.include_closure import IncludeClosure
from hypergumbo_core.analyze.base import (
    AnalysisResult,
    ArityFlags,
    FileAnalysis,
    FileTypeNames,
    TreeSitterAnalyzer,
    assemble_stable_id,
    canonical_type_names,
    emit_module_attribute_refs,
    file_type_names,
    find_child_by_type as _find_child_by_type,
    iter_tree,
    file_anchor_symbol,
    make_file_id as _base_make_file_id,
    make_symbol_id as _base_make_symbol_id,
    make_unresolved_edge,
    node_text as _node_text,
    resolving_type_names,
    stamp_io_mode_from_call,
    symbol_declared_by,
    symbols_at,
)
from hypergumbo_core.analyze.registry import register_analyzer
from hypergumbo_lang_mainstream.symbol_introspection import (
    compute_cyclomatic_complexity,
)

if TYPE_CHECKING:
    import tree_sitter

PASS_ID = make_pass_id("cpp")

#: The member functions the C++ standard library declares on its types, by
#: the class templates that declare them (ADR-0064's screen of library names).
#: An untyped receiver's call of one of these names is reported with
#: ``stdlib_member_name``: the library is a second holder of the name, so the
#: shared name step (``single_holder_name``) does not bind it to the
#: repository's one method of that name. A typed receiver is not screened: its
#: type decides. Each family holds the public member functions the standard
#: library reference (en.cppreference.com) lists for the class templates its
#: comment names, inherited members included. Operators
#: (``operator[]``, ``operator()``) are not names a call writes. Not listed:
#: the protected members of the stream buffers and of ``basic_ios``
#: (``setg``, ``underflow``, ``pbump``): only a derived class calls them, as a
#: bare or ``this->`` call, which carries its class and is not screened.
_CPP_STL_METHODS_BY_FAMILY: dict[str, frozenset[str]] = {
    # Containers library: vector, deque, list, forward_list, array, the
    # (multi)set / (multi)map and their unordered forms, span, and the
    # adaptors stack, queue, priority_queue.
    "containers": frozenset({
        "assign", "assign_range", "get_allocator", "at", "front", "back", "data",
        "begin", "cbegin", "end", "cend", "rbegin", "crbegin", "rend", "crend",
        "empty", "size", "max_size", "reserve", "capacity", "shrink_to_fit",
        "clear", "insert", "insert_range", "insert_or_assign", "emplace",
        "emplace_hint", "try_emplace", "erase", "push_back", "emplace_back",
        "append_range", "pop_back", "push_front", "emplace_front",
        "prepend_range", "pop_front", "resize", "swap", "extract", "merge",
        "splice", "remove", "remove_if", "reverse", "unique", "sort",
        "before_begin", "cbefore_begin", "insert_after", "emplace_after",
        "insert_range_after", "erase_after", "splice_after", "fill", "count",
        "find", "contains", "equal_range", "lower_bound", "upper_bound",
        "key_comp", "value_comp", "bucket_count", "max_bucket_count",
        "bucket_size", "bucket", "load_factor", "max_load_factor", "rehash",
        "hash_function", "key_eq", "top", "push", "push_range", "pop",
        "first", "last", "subspan", "size_bytes",
    }),
    # Strings library: basic_string, basic_string_view.
    "strings": frozenset({
        "c_str", "length", "substr", "append", "replace",
        "replace_with_range", "rfind", "find_first_of", "find_first_not_of",
        "find_last_of", "find_last_not_of", "compare", "starts_with",
        "ends_with", "copy", "resize_and_overwrite", "remove_prefix",
        "remove_suffix", "subview",
    }),
    # Input/output library: ios_base, basic_ios, basic_istream,
    # basic_ostream, the file and string streams, basic_streambuf.
    "streams": frozenset({
        "flags", "setf", "unsetf", "precision", "width", "imbue", "getloc",
        "good", "eof", "fail", "bad", "rdstate", "setstate", "copyfmt",
        "exceptions", "tie", "rdbuf", "narrow", "widen", "get", "peek",
        "unget", "putback", "getline", "ignore", "read", "readsome", "gcount",
        "tellg", "seekg", "sync", "put", "write", "tellp", "seekp", "flush",
        "is_open", "open", "close", "str", "view", "pubsetbuf", "pubseekoff",
        "pubseekpos", "pubsync", "in_avail", "snextc", "sbumpc", "sgetc",
        "sgetn", "sputbackc", "sungetc", "sputc", "sputn", "pubimbue",
        "stossc", "iword", "pword", "register_callback", "xalloc",
        "sync_with_stdio",
    }),
    # Memory library: unique_ptr, shared_ptr, weak_ptr, allocator.
    "smart_pointers": frozenset({
        "release", "reset", "get", "get_deleter", "use_count", "owner_before",
        "expired", "lock", "allocate", "deallocate", "owner_equal",
        "owner_hash", "address", "construct", "destroy", "allocate_at_least",
    }),
    # Utilities: optional, variant, any, function, bitset, pair / tuple,
    # error_code, exception, type_info, chrono durations and time points.
    "utilities": frozenset({
        "has_value", "value", "value_or", "and_then", "transform", "or_else",
        "index", "valueless_by_exception", "type", "target", "target_type",
        "test", "set", "flip", "all", "any", "none", "to_string", "to_ulong",
        "to_ullong", "category", "message", "default_error_condition", "what",
        "name", "hash_code", "time_since_epoch", "before", "zero", "min",
        "max", "visit",
    }),
    # Concurrency support library: thread, jthread, the mutexes and locks,
    # condition_variable, future / shared_future / promise / packaged_task,
    # atomic, atomic_flag.
    "concurrency": frozenset({
        "join", "detach", "joinable", "get_id", "native_handle",
        "request_stop", "get_stop_source", "get_stop_token", "unlock",
        "try_lock", "try_lock_for", "try_lock_until", "lock_shared",
        "unlock_shared", "try_lock_shared", "owns_lock", "mutex", "notify_one",
        "notify_all", "wait", "wait_for", "wait_until", "valid", "share",
        "get_future", "set_value", "set_exception", "make_ready_at_thread_exit",
        "load", "store", "exchange", "compare_exchange_weak",
        "compare_exchange_strong", "fetch_add", "fetch_sub", "fetch_and",
        "fetch_or", "fetch_xor", "is_lock_free", "test_and_set", "fetch_max",
        "fetch_min", "hardware_concurrency", "set_value_at_thread_exit",
        "set_exception_at_thread_exit", "try_lock_shared_for",
        "try_lock_shared_until",
    }),
}
_CPP_STL_METHODS: frozenset[str] = frozenset().union(*_CPP_STL_METHODS_BY_FAMILY.values())

#: ``ImportScope.library_names_screened`` for every C++ file's table: OFF.
#: The analyzer marks the library's member names (``_CPP_STL_METHODS``) on its
#: stubs all the same, but does not let the shared name step bind an untyped
#: receiver's call to the repository's one method of its name (ADR-0064).
#: Turned ON, that step binds a call on a receiver typed by an interface the
#: tree does not declare to the tree's one implementation of it, which need
#: not be the object the receiver holds.
LIBRARY_NAMES_SCREENED = False

# Backwards compatibility alias
CppAnalysisResult: TypeAlias = AnalysisResult


def find_cpp_files(repo_root: Path) -> Iterator[Path]:
    """Yield all C++ files in the repository.

    ``.hpp`` / ``.hxx`` are always C++. A plain ``.h`` is C++'s when
    ``header_owner`` gives it to C++: the repo holds a C++ file and the header
    is not an ObjC one (WI-rizas, WI-somod).

    Headers are yielded before source files so that definitions can replace
    declarations when building the symbol registry.

    Objective-C++ files (a ``.mm``, an ObjC header holding C++) are read too:
    ObjC owns them, and this analyzer parses their C++ view (``objcxx.py``).
    """
    yield from cpp_headers(repo_root)
    yield from find_files(repo_root, ["*.hpp", "*.hxx", "*.cpp", "*.cc", "*.cxx", "*.mm"])


def _make_symbol_id(path: str, start_line: int, end_line: int, name: str, kind: str) -> NodeId:
    """Generate location-based ID."""
    return _base_make_symbol_id("cpp", path, start_line, end_line, name, kind)


def _make_file_id(path: str) -> NodeId:
    """Generate ID for a C++ file node (used as include edge source)."""
    return _base_make_file_id("cpp", path)


def _cpp_pure_virtual_name(
    field_decl: "tree_sitter.Node", source: bytes,
) -> "str | None":
    """The method name if *field_decl* is a PURE virtual, else None.

    A pure virtual is ``virtual T f() = 0;`` — the grammar gives it a
    ``virtual`` child, a ``function_declarator`` (inside the declarator of a
    pointer or a reference, for a function that returns one), and an ``=``
    followed by a ``number_literal`` of ``0``. Scoped to pure virtuals on purpose: a
    non-pure declaration has its definition in another translation unit and
    hypergumbo has no decl/def merging for cpp, so emitting those would yield
    two symbols for one method. A pure virtual has no definition anywhere by
    construction (audit-findings 0018).
    """
    if not any(c.type == "virtual" for c in field_decl.children):
        return None
    saw_equals = False
    for child in field_decl.children:
        if child.type == "=":
            saw_equals = True
        elif saw_equals and child.type == "number_literal":
            if _node_text(child, source).strip() != "0":
                return None  # pragma: no cover - `virtual T f() = 1;` is not
                # valid C++; tree-sitter parses permissively, so the guard is
                # kept for malformed or macro-expanded input.
            declarator = _cpp_member_function_declarator(field_decl)
            if declarator is None:
                return None  # pragma: no cover - a `virtual` data member with
                # an initializer (`virtual int x = 0;`) is not valid C++, so no
                # well-formed input reaches this branch.
            ident = _find_child_by_type(declarator, "field_identifier") or \
                _find_child_by_type(declarator, "identifier")
            return _node_text(ident, source) if ident is not None else None
    return None


def _cpp_has_pure_virtual(type_node: "tree_sitter.Node", source: bytes) -> bool:
    """Whether a class/struct body declares any pure virtual — i.e. is abstract."""
    body = _find_child_by_type(type_node, "field_declaration_list")
    if body is None:
        return False
    return any(
        child.type == "field_declaration"
        and _cpp_pure_virtual_name(child, source) is not None
        for child in _cpp_branch_members(body)
    )


def _cpp_scope_slot(node: "tree_sitter.Node", source: bytes, name: str) -> str:
    """The qualified-name slot a C++ stable_id hashes (INV-fabih).

    A cpp name spells at most the nearest class (``Inner::go``, ``Inner``),
    so with an empty qualified name two nested ``class Inner`` in ``A`` and
    ``B`` -- or two in namespaces ``a`` and ``b``, or two ``run`` in two
    namespaces -- would tie, and deleting the first would move the second's
    id. This is ``overload_arity.nested_member_qualified_name`` over the
    enclosing namespaces and classes (``c_family_scope_chain``), which drops
    the trailing ones ``name`` already spells: ``""`` for a top-level
    declaration and a member of a top-level class, ``A/Inner::go`` for a
    member of a nested one.

    The preprocessor branches open at ``node`` are in the chain too, at the
    level they open in (``c_family_open_guards``, WI-sifar; scheme v19), so
    ``#ifdef FAST int run(int)`` and ``#else int run(int)`` in one class do
    not tie. A branch label (it starts with ``#``) is never a name the member
    spells, so the drop skips it: ``K::run`` under ``#ifdef FAST`` in ``class
    K`` hashes ``#ifdef FAST/K::run``. An unguarded declaration's slot holds
    no branch label.

    The functions and bound lambdas enclosing ``node`` are in the slot too
    (WI-finam, scheme v19), by name and hashed parameter types: a local
    ``struct L`` of ``f()`` and of ``g()``, of ``h(int)`` and ``h(double)``,
    of two constructors or of two lambdas bound to ``a`` and ``b`` would
    otherwise tie, its fields and methods with it. A declaration outside
    every function has no callable in its slot.
    """
    chain = _cpp_scope_chain(node, source, guards=True, functions=True, hashed=True)
    scopes = [i for i, label in enumerate(chain) if not label.startswith("#")]
    names = [chain[i] for i in scopes]
    if names == chain:
        return nested_member_qualified_name(chain, name, "::")
    spelled = name.split("::")[:-1]
    if spelled and names[-len(spelled):] == spelled:
        dropped = set(scopes[-len(spelled):])
        chain = [label for i, label in enumerate(chain) if i not in dropped]
    return nested_qualified_name(chain, name)


#: Specifiers that are classes for member ownership: a union's constructor
#: and member functions are its members as a class's are.
_CPP_CLASS_SPECIFIERS = frozenset({
    "class_specifier", "struct_specifier", "union_specifier",
})
#: The body that makes a specifier a DEFINITION, per specifier type.
_CPP_TYPE_BODIES = frozenset({"field_declaration_list", "enumerator_list"})


def _cpp_strip_template_args(text: str) -> str:
    """``A<T>::B`` -> ``A::B``: template arguments (nested ones too),
    whitespace and a leading global ``::`` dropped."""
    previous = None
    while previous != text:
        previous, text = text, re.sub(r"<[^<>]*>", "", text)
    return "".join(text.split()).lstrip(":")


_AROUND_PUNCTUATION = re.compile(r"\s*(::|[<>*&(){}\[\]])\s*")


def _cpp_spelled_arguments(name: str) -> str:
    """``name`` with the whitespace of its template arguments in one form, so
    a specialization has one name wherever it is written: ``Tp<\n  a::B >``
    is ``Tp<a::B>``, ``M<K,V *>`` is ``M<K, V*>``. The text outside the
    argument lists (``operator bool``) is left as written."""
    if "<" not in name:
        return name
    outside = mask_type_arguments(name)
    parts: list[str] = []
    at = 0
    while (start := outside.find("<", at)) >= 0:
        end = outside.find(">", start)
        if end < 0 or outside[start + 1:end].strip():
            break  # an operator's ``<``, or one nothing closes
        arguments = " ".join(name[start + 1:end].split())
        arguments = _AROUND_PUNCTUATION.sub(r"\1", arguments)
        arguments = re.sub(r"\s*,\s*", ", ", arguments)
        # ``const T* const``, ``T* volatile``: a word after ``*`` stays apart.
        arguments = re.sub(r"(?<=[\w>])([*&]+|>)(?=\w)", r"\1 ", arguments)
        parts.append(f"{name[at:start].rstrip()}<{arguments}>")
        at = end + 1
        scope = re.match(r"\s*::\s*", name[at:])
        if scope is not None:
            parts.append("::")
            at += scope.end()
    return "".join(parts) + name[at:]


def _cpp_segments(name: str) -> list[str]:
    """``name`` split on ``::``, not on one inside template arguments:
    ``IPC::Tp<a::B>::f`` is ``IPC``, ``Tp<a::B>``, ``f``."""
    return split_outside_arguments(name, "::")


def _cpp_owner_name(qualified_name: str) -> str:
    """The qualified name without its last segment, ``""`` for one segment."""
    return "::".join(_cpp_segments(qualified_name)[:-1])


def _cpp_type_name(
    node: "tree_sitter.Node", source: bytes, *, hashed: bool = False,
) -> Optional[str]:
    """The name a class / struct / union / enum specifier declares, or None.

    A plain ``type_identifier`` is the name as written. A DEFINITION may name
    its type with a ``qualified_identifier`` instead -- the out-of-line
    definition of a nested type, ``class OnlineStream::Impl { .. }`` (the
    pimpl idiom), ``enum class E::Color { .. }`` -- and is then named as
    declared, template arguments dropped (``template <class T> struct
    A<T>::B`` is ``A::B``) (INV-tohuj), unless its last part has them: a
    specialisation defined from outside its namespace (``template <> struct
    IPC::Tp<int> {..}``) keeps them, as one inside it does. A qualified name
    with no body (``friend class A::B;``) declares nothing and gives None.

    ``hashed`` gives the name a stable id hashes (scheme v21): a template_type
    as the file spells it, whitespace included, and every qualified name
    without its arguments. The name shown moved away from it (one spelling of
    the arguments, ``IPC::Tp<int>`` kept apart from ``IPC::Tp<char>``) where
    moving the hash would relabel every stable id.

    An explicit or partial specialisation's DEFINITION names its class with a
    ``template_type`` (``template <> struct Tp<int> { .. }``, ``template
    <class T> struct Tp<T*> { .. }``) and is named as written, arguments
    kept (``_cpp_spelled_arguments``): ``Tp<int>``, whose members are
    ``Tp<int>::z``, the name the
    out-of-class definition ``int Tp<int>::z()`` has. Read as no class, the
    members of ``Tp<int>`` and ``Tp<double>`` would both be bare ``z`` and
    tie (history: WI-rosog).
    """
    name_node = _find_child_by_type(node, "type_identifier")
    if name_node is not None:
        return _node_text(name_node, source)
    if not any(c.type in _CPP_TYPE_BODIES for c in node.children):
        return None
    specialised = _find_child_by_type(node, "template_type")
    if specialised is not None:
        written = _node_text(specialised, source)
        return written if hashed else _cpp_spelled_arguments(written)
    qualified = _find_child_by_type(node, "qualified_identifier")
    if qualified is None:
        return None
    last = qualified
    while last.type == "qualified_identifier":
        inner = last.child_by_field_name("name")
        if inner is None:  # pragma: no cover - a qualified name always names one
            break
        last = inner
    if last.type == "template_type" and not hashed:
        return _cpp_spelled_arguments(_node_text(qualified, source))
    return _cpp_strip_template_args(_node_text(qualified, source))


def _cpp_scope_chain(
    node: "tree_sitter.Node", source: bytes, *, guards: bool = False, functions: bool = False,
    anonymous: Optional[str] = None, hashed: bool = False,
) -> list[str]:
    """``c_family_scope_chain`` for C++, with each enclosing class declared
    under a qualified name contributing every part of it (``A::B`` is ``A``,
    ``B``), so a member of ``class A::B`` has the chain an in-body member of
    a nested ``B`` in ``A`` has. Every other scope is read as
    ``c_family_scope_chain`` reads it, ``guards`` included; ``functions``
    adds the enclosing functions and bound lambdas, each labelled by
    ``c_family_callable_label`` (``h(int)``, ``a = []``; WI-finam).
    ``anonymous``, when given, is what an unnamed namespace contributes
    (``_cpp_unit``); without it, nothing (the stable-id slot's reading).
    ``hashed``: the labels a stable id hashes, a class's name split at every
    ``::`` (``_cpp_type_name``)."""
    chain: list[tuple[int, str]] = []
    child, current = node, node.parent
    while current is not None:
        if current.type in _CPP_CLASS_SPECIFIERS:
            name = _cpp_type_name(current, source, hashed=hashed)
            if name is not None:
                parts = name.split("::") if hashed else _cpp_segments(name)
                chain.extend((current.start_byte, part) for part in reversed(parts))
        elif current.type == "namespace_definition":
            ns = next(
                (c for c in current.children if c.type in (
                    "namespace_identifier", "nested_namespace_specifier", "identifier",
                )),
                None,
            )
            if ns is not None:
                chain.append((current.start_byte, _node_text(ns, source)))
            elif anonymous is not None:
                chain.append((current.start_byte, anonymous))
        elif functions and current.type in ("function_definition", "lambda_expression"):
            label = c_family_callable_label(current, child, source)
            if label is not None:
                chain.append((current.start_byte, label))
        child, current = current, current.parent
    if guards:
        return c_family_with_guards(node, source, chain)
    return [label for _start, label in reversed(chain)]


#: Suffixes of the files that are included, not compiled.
_CPP_HEADER_SUFFIXES = (".h", ".hh", ".hpp", ".hxx", ".h++", ".inl", ".ipp", ".tpp")


#: How the name of a file's own scope starts (``_cpp_unit``).
_CPP_UNIT_PREFIX = "(anonymous namespace of "


def _cpp_unit(rel_path: str) -> Optional[str]:
    """The name ``_cpp_full_name`` gives the unnamed namespace of the file
    ``rel_path``: C++ gives each translation unit's unnamed namespace a name
    unique to it, and makes its members visible in that unit only
    ([namespace.unnamed]); a ``static`` function or variable at namespace
    scope has the same internal linkage. Naming it keeps two files' internal
    ``helper`` two declarations, and out of every other file's lookup.

    None for a HEADER: it is part of every unit that includes it, where its
    internal declarations are visible (``static inline`` shims), and which
    units those are is not read (``_cpp_import_scope``); its unnamed
    namespace and statics are named as if they were not."""
    if rel_path.lower().endswith(_CPP_HEADER_SUFFIXES):
        return None
    return f"{_CPP_UNIT_PREFIX}{rel_path})"


def _cpp_internal(node: "tree_sitter.Node", source: bytes) -> bool:
    """Whether ``node`` declares a ``static`` function or variable at
    namespace scope (internal linkage; a ``static`` member is not, nor is a
    function's ``static`` local)."""
    if not c_family_is_static(node, source):
        return False
    parent = node.parent
    while parent is not None:
        if parent.type in _CPP_CLASS_SPECIFIERS or parent.type == "compound_statement":
            return False
        parent = parent.parent
    return True


def _cpp_full_name(
    node: "tree_sitter.Node", source: bytes, name: str, unit: Optional[str],
) -> str:
    """The full declared name of the declaration ``name`` at ``node``, for
    ``Symbol.qualified_name`` (ADR-0064): the enclosing namespaces and
    classes, then ``name`` as the analyzer spells it. Template arguments are
    kept where they tell declarations apart: those of a class-template
    specialization that owns the name (``IPC::Tp<a::B>::f``), not a primary
    template's own parameters (``Tp<T>::operator bool``). The last part's
    are dropped, and its whitespace (``operatorbool``). ``Symbol.name`` keeps the spelling (it is
    an id and stable-id input); this field is neither.

    A member defined in its class body is spelled ``C::f`` and its chain
    already ends in ``C``; a member defined out of class is spelled with the
    qualifier it was written with (``C::k`` inside ``namespace N``, or
    ``N::C::h`` at file scope), which is looked up from the enclosing
    namespaces. Either way the full name is the chain with the trailing
    entries the spelling repeats dropped, then the spelling: ``N::C::f``,
    ``N::C::k``, ``N::C::h``. An unnamed namespace, and a ``static`` function
    or variable at namespace scope, are the file's own (``unit``,
    ``_cpp_unit``). An enclosing function contributes nothing: a local class
    is named as it is spelled."""
    *owners, last = _cpp_segments(name)
    parameters = {"".join(", ".join(p).split()) for p in _cpp_template_parameter_names(node, source)}
    leading = [
        _cpp_strip_template_args(o)
        if "<" not in o or "".join(o.partition("<")[2].split())[:-1] in parameters else o.strip()
        for o in owners
    ]
    if leading and not leading[0]:
        leading = leading[1:]  # ``::ns::f``: rooted at the global namespace
    chain = _cpp_scope_chain(node, source, anonymous=unit)
    if unit is not None and unit not in chain and _cpp_internal(node, source):
        chain.append(unit)
    kept = [*leading, _cpp_strip_template_args(last)]
    for overlap in range(min(len(leading), len(chain)), 0, -1):
        if chain[-overlap:] == leading[:overlap]:
            chain = chain[:-overlap]
            break
    return "::".join([*chain, *kept])


def _emit_cpp_pure_virtual(
    field_decl: "tree_sitter.Node",
    method_name: str,
    owner_name: str,
    hashed_owner: str,
    visibility: str,
    file_path: "Path",
    file_stable_id: str,
    source: bytes,
    analysis: FileAnalysis,
    run: AnalysisRun,
    unit: Optional[str],
) -> None:
    """Emit a ``kind="method"`` Symbol for one pure virtual declaration.

    Named ``Owner::method`` to match every other cpp member, so the shared
    member-name splitter recovers the owner. Carries the ``abstract``
    modifier, which is where ``is_abstract_type`` reads abstractness.

    Its parameters go to ``meta["parameters"]`` like a definition's, and its
    stable_id is the ADR-0035 producer formula over them
    (``declared_arity_stable_id``, WI-tusad): ``virtual int find(int) = 0`` and
    ``find(int, int)`` in one class would otherwise tie on the backstop floor
    key and both go null. ``abstract,virtual`` is its decorator string, so it never
    ties with an out-of-line definition of the same pure virtual in the file;
    its cv- and ref-qualifiers join it (``abstract,const,virtual``;
    WI-pohom-turot), so ``f() const = 0`` and ``f() = 0`` do not tie.
    """
    start_line = field_decl.start_point[0] + 1
    end_line = field_decl.end_point[0] + 1
    full_name = f"{owner_name}::{method_name}"
    hashed = f"{hashed_owner}::{method_name}"
    declarator = _cpp_member_function_declarator(field_decl)
    param_list = (
        _find_child_by_type(declarator, "parameter_list")
        if declarator is not None else None
    )
    meta = (
        {PARAMETERS_KEY: c_family_parameters(param_list, source)}
        if param_list is not None else None
    )
    analysis.add_symbol(Symbol(
        id=_make_symbol_id(str(file_path), start_line, end_line, full_name, "method"),
        name=full_name,
        qualified_name=_cpp_full_name(field_decl, source, full_name, unit),
        kind="method",
        language="cpp",
        path=str(file_path),
        span=Span(
            start_line=start_line,
            end_line=end_line,
            start_col=field_decl.start_point[1],
            end_col=field_decl.end_point[1],
        ),
        origin=PASS_ID,
        origin_run_id=run.execution_id,
        modifiers=[visibility, "virtual", "abstract"],
        line_span=end_line - start_line + 1,
        meta=meta,
        stable_id=declared_arity_stable_id(
            kind="method", lang="cpp", path=str(file_path), name=hashed,
            qualified_name=_cpp_scope_slot(field_decl, source, hashed),
            arity=declared_arity(_cpp_hashed_parameters(meta)),
            decorators=",".join(sorted([
                "abstract", "virtual", *c_family_function_qualifiers(field_decl, source),
            ])),
            containing_stable_id=file_stable_id,
        ),
    ))


def _extract_base_classes_cpp(node: "tree_sitter.Node", source: bytes) -> list[str]:
    """Extract base classes from C++ class/struct declaration.

    C++ uses single and multiple inheritance with optional access specifiers:
        class Dog : public Animal { }
        class Cat : Animal, public Printable { }
        struct Vector : public BaseType { }

    The AST has a `base_class_clause` containing `type_identifier` or
    `qualified_identifier` nodes for each base class.
    """
    base_classes: list[str] = []

    base_clause = _find_child_by_type(node, "base_class_clause")
    if base_clause is None:
        return base_classes

    for child in base_clause.children:
        if child.type == "type_identifier":
            # Simple base class name
            base_classes.append(_node_text(child, source))
        elif child.type == "qualified_identifier":
            # Qualified name like std::runtime_error. A name split across lines
            # (`ns::Engine::\n    Endpoint::Info`) keeps its whitespace in the
            # node text, which would reach an id's module slot (INV-kurup); the
            # whitespace around `::` is not part of the name.
            base_classes.append(_QUALIFIER_SPACE.sub("::", _node_text(child, source)))

    return base_classes


_QUALIFIER_SPACE = re.compile(r"\s*::\s*")


def _extract_field_types_cpp(
    class_node: "tree_sitter.Node",
    source: bytes,
) -> dict[str, str]:
    """Field name -> its declared type AS WRITTEN, for a class/struct body.

    The type is what ``_cpp_class_of_type`` reads for a call made with
    ``->``: ``Repo`` for ``Repo* _repo``, ``MyNs::MyClass`` (the namespace
    kept: the linkers read the name from the caller's place, ADR-0064),
    ``Db`` for ``std::unique_ptr<Db>`` / ``unique_ptr<Db>`` (the pointee a
    member call reaches), ``std::vector<Item>`` for a vector (its own
    members, not an element's). Primitive types and ``auto`` have no
    members and are skipped. The field's name is a direct
    ``field_identifier`` or one inside a pointer / reference declarator.
    """
    fields: dict[str, str] = {}
    body = _find_child_by_type(class_node, "field_declaration_list")
    if body is None:
        return fields
    for field_decl in _cpp_branch_members(body):
        if field_decl.type != "field_declaration":
            continue
        type_node = field_decl.child_by_field_name("type")
        type_name = (
            _cpp_class_of_type(type_node, source, arrow=True) if type_node is not None else None
        )
        if type_name is None:
            continue
        field_name: str | None = None
        for child in field_decl.children:
            if child.type == "field_identifier":
                field_name = _node_text(child, source)
                break
            if child.type in ("pointer_declarator", "reference_declarator"):
                fid = _find_child_by_type(child, "field_identifier")
                if fid:
                    field_name = _node_text(fid, source)
                    break
        if field_name:
            fields[field_name] = type_name
    return fields


class _CppConstructedParts(NamedTuple):
    """What a constructor of one class constructs before its body runs
    (WI-rosog), read from the class's definition: its direct bases as
    written, its data members that are OBJECTS (a member declared without a
    pointer, reference or array declarator, and not ``static``) as ``(name,
    type as written, arguments)``, the names of all its data members, and
    whether it declares a constructor of its own. ``arguments`` is what the
    member is constructed with when no initializer list names it: 0 by its
    default constructor, the count of a braced default member initializer
    (``M q{1, 2};``), None for ``M q = expr;`` (the expression constructs it,
    and the walk reports that call where it stands)."""

    bases: tuple[str, ...]
    members: tuple[tuple[str, str, Optional[int]], ...]
    fields: frozenset[str]
    declares_constructor: bool


def _cpp_constructed_parts(
    type_node: "tree_sitter.Node", source: bytes,
) -> Optional[_CppConstructedParts]:
    """``_CppConstructedParts`` of a class or struct definition, None for a
    specifier without a body or a name."""
    body = _find_child_by_type(type_node, "field_declaration_list")
    name = _cpp_type_name(type_node, source)
    if body is None or name is None:
        return None
    short = _cpp_strip_template_args(name).rsplit("::", 1)[-1]
    members: list[tuple[str, str, Optional[int]]] = []
    fields: set[str] = set()
    declares_constructor = False
    for member in _cpp_branch_members(body):
        if member.type == "template_declaration":
            member = member.named_children[-1]
        declarator = _cpp_member_function_declarator(member)
        if declarator is not None:
            named = declarator.child_by_field_name("declarator")
            declares_constructor = declares_constructor or (
                named is not None
                and _cpp_strip_template_args(_node_text(named, source)) == short
            )
            continue
        if member.type != "field_declaration":
            continue
        names, _is_function, nested = _cpp_data_declarators(member, source)
        fields.update(names)
        type_node_ = member.child_by_field_name("type")
        objects = [
            d for d in member.children_by_field_name("declarator")
            if d.type == "field_identifier"
        ]
        if (
            nested or not objects or type_node_ is None
            or type_node_.type not in ("type_identifier", "qualified_identifier", "template_type")
            or c_family_is_static(member, source)
        ):
            continue
        default = member.child_by_field_name("default_value")
        arguments = (
            0 if default is None
            else _cpp_argument_count(default) if default.type == "initializer_list"
            else None
        )
        written = _cpp_strip_template_args(_node_text(type_node_, source))
        members.extend((_node_text(d, source), written, arguments) for d in objects)
    return _CppConstructedParts(
        tuple(_extract_base_classes_cpp(type_node, source)), tuple(members),
        frozenset(fields), declares_constructor,
    )


def _record_constructed_parts(
    analysis: "FileAnalysis", source: bytes,
    registry: dict[str, Optional[_CppConstructedParts]],
) -> None:
    """Add this file's classes and structs to ``registry`` by qualified name.
    A constructor defined out of class (``D::D() {}`` in a ``.cc``) finds its
    class's parts there. Two definitions of one name that disagree (``#if``
    alternatives, a header copied for two platforms) record None: which one a
    constructor belongs to is not known, so neither is used."""
    for symbol in analysis.symbols:
        node = analysis.node_for_symbol.get(symbol.id)
        if (
            symbol.kind not in ("class", "struct") or node is None
            or node.type not in ("class_specifier", "struct_specifier")
            or not symbol.qualified_name
        ):
            continue
        parts = _cpp_constructed_parts(node, source)
        if parts is None:
            continue
        key = symbol.qualified_name
        registry[key] = parts if registry.get(key, parts) == parts else None


def _cpp_call_arity(call_node: "tree_sitter.Node") -> Optional[int]:
    """How many arguments a call or a ``new`` passes; None when it cannot be
    counted.

    A pack expansion (``f(args...)``) passes an unknown number. A comment
    between arguments is a named node and is not an argument. ``new T`` and
    ``new T[n]`` have no argument list and default-construct: none; the
    braces of ``new T{a, b}`` count as ``new T(a, b)`` does.
    """
    args = call_node.child_by_field_name("arguments")
    if args is None:
        if call_node.type == "new_expression":
            return 0
        return None  # pragma: no cover - every call_expression has an argument_list
    return _cpp_argument_count(args)


def _cpp_argument_count(args: "tree_sitter.Node") -> Optional[int]:
    """The arguments an ``argument_list`` / ``initializer_list`` passes."""
    count = 0
    for child in args.named_children:
        if child.type == "comment":
            continue
        if child.type == "parameter_pack_expansion":
            return None
        count += 1
    return count


def _cpp_declarator_arity(declarator: "tree_sitter.Node") -> Optional[int]:
    """The arguments a declarator constructs its object with, or None when it
    constructs nothing by itself: ``C x;`` passes none, ``C x(1)`` and
    ``C x{1}`` one. A pointer, reference, array or ``= expr`` declarator is
    not counted (``C x = C(1)`` is the call's construction).

    ``C x(a, b);`` whose arguments are all plain names is read by tree-sitter
    as a FUNCTION declarator whose parameters are the types ``a`` and ``b``
    (C++'s own ambiguity: it is a function declaration only when the names
    are types). Every parameter a bare name and none declared: a
    construction with that many arguments. ``C x();`` (no parameters: C++
    declares a function) and a parameter with a declarator or a built-in
    type (``C f(int);``) are prototypes and construct nothing."""
    if declarator.type == "identifier":
        return 0
    if declarator.type == "function_declarator":
        inner = declarator.child_by_field_name("declarator")
        params = declarator.child_by_field_name("parameters")
        named = [c for c in params.named_children if c.type != "comment"] if params else []
        if inner is None or inner.type != "identifier" or not named or not all(
            c.type == "parameter_declaration"
            and c.child_by_field_name("declarator") is None
            and (t := c.child_by_field_name("type")) is not None
            and t.type in ("type_identifier", "qualified_identifier")
            for c in named
        ):
            return None
        return len(named)
    if declarator.type != "init_declarator":
        return None
    inner = declarator.child_by_field_name("declarator")
    value = declarator.child_by_field_name("value")
    if (
        inner is None or inner.type != "identifier" or value is None
        or value.type not in ("argument_list", "initializer_list")
    ):
        return None
    return _cpp_argument_count(value)


#: The standard factories that construct their template argument with the
#: call's arguments: ``std::make_unique<T>(a, b)`` constructs a ``T(a, b)``.
_CPP_MAKE_FUNCTIONS = frozenset({"make_unique", "make_shared"})


def _cpp_made_type(call: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """``T`` for ``std::make_unique<T>(..)`` / ``make_shared<T>(..)``, its
    template arguments dropped; None for any other call."""
    function = call.child_by_field_name("function")
    if function is not None and function.type == "qualified_identifier":
        scope = function.child_by_field_name("scope")
        if scope is None or _node_text(scope, source) != "std":
            return None
        function = function.child_by_field_name("name")
    if function is None or function.type != "template_function":
        return None
    name = function.child_by_field_name("name")
    if name is None or _node_text(name, source) not in _CPP_MAKE_FUNCTIONS:
        return None
    arguments = function.child_by_field_name("arguments")
    made = next(
        (c for c in arguments.named_children if c.type == "type_descriptor"), None,
    ) if arguments is not None else None
    if made is None:
        return None
    return _cpp_strip_template_args(_node_text(made, source))


#: Where a function prototype can stand: file and namespace scope, a class
#: body, a template. A declaration in a function body declares a local.
_CPP_PROTOTYPE_SCOPES = frozenset({
    "translation_unit", "declaration_list", "field_declaration_list",
    "template_declaration",
})
#: Blocks a prototype can sit in at any of those scopes: a header's include
#: guard holds every prototype it declares, and a region tree-sitter could not
#: parse (an ``ERROR``, often a macro the grammar cannot expand) still holds
#: the prototypes it was able to read.
_CPP_PREPROC_BLOCKS = frozenset({
    "preproc_ifdef", "preproc_if", "preproc_else", "preproc_elif", "preproc_elifdef",
    "ERROR",
})


def _cpp_prototype_scope(node: "tree_sitter.Node") -> bool:
    """Whether ``node`` stands where a prototype can: one of
    ``_CPP_PROTOTYPE_SCOPES``, through any ``#if`` blocks and unparsed
    regions around it. Without them, a default written on a header's prototype
    (``void setup(int timeout = 60);`` inside the include guard) would never
    reach the definition, and a call ``setup()`` could take no definition by
    its argument count (ADR-0064's stubs carry it)."""
    parent = node.parent
    while parent is not None and parent.type in _CPP_PREPROC_BLOCKS:
        parent = parent.parent
    return parent is not None and parent.type in _CPP_PROTOTYPE_SCOPES


def _alternatives_of_one_function(candidates: tuple[Symbol, ...]) -> bool:
    """Same file, same parameter types: ``#if`` / ``#else`` definitions of one
    function, not overloads (WI-hilum)."""
    shapes: set[tuple[str, tuple[Any, ...]]] = set()
    for c in candidates:
        entries = (c.meta or {}).get(PARAMETERS_KEY)
        if entries is None:
            return False  # an unknown signature is not known to be identical
        shapes.add((c.path, tuple(e.get("type") for e in entries)))
    return len(shapes) == 1


def _record_cpp_prototype(
    node: "tree_sitter.Node",
    source: bytes,
    prototypes: dict[str, list[list[dict[str, Any]]]],
) -> None:
    """Record a function PROTOTYPE's parameters by qualified name.

    C++ writes a default argument on the declaration a call sees, which for an
    out-of-line definition is NOT the definition: ``void g(int a, int b = 0);``
    in the class, ``void T::g(int a, int b) {..}`` in the .cpp. The
    definition's own list says ``g`` needs two arguments; the call ``g(1)`` is
    legal. Prototypes are therefore collected here and their defaults merged
    into the matching definition when the run's symbols are registered.
    """
    param_list = c_family_parameter_list(node)
    if param_list is None:
        return
    shape = c_family_declarator(node)
    if shape.name is None:
        return  # pragma: no cover - a function_declarator always names something
    name = _node_text(shape.name, source)
    if "::" not in name:
        owner = _get_enclosing_class(node, source)
        if owner:
            name = f"{owner}::{name}"
    prototypes.setdefault(name, []).append(c_family_parameters(param_list, source))


def _extract_cpp_signature(
    node: "tree_sitter.Node", source: bytes
) -> Optional[str]:
    """Extract function signature from a C++ function definition or declaration.

    Returns signature like "(int x, std::string& name) int" or "(void)".
    """
    if node.type not in ("function_definition", "declaration"):
        return None  # pragma: no cover

    shape = c_family_declarator(node)
    param_list = c_family_parameter_list(node)
    if not param_list:
        return None  # pragma: no cover - every definition shape names its parameters

    # Extract parameters
    param_strs: list[str] = []
    for child in param_list.children:
        if child.type == "parameter_declaration":
            param_text = _node_text(child, source).strip()
            param_strs.append(param_text)

    # Build signature with parameters
    sig = "(" + ", ".join(param_strs) + ")"

    # A function returning a function pointer: its return type is spelled
    # around the name (``int (*f(void))(int)``), so it is not rendered, rather
    # than rendered as a false ``int``.
    if shape.returns_function:
        return sig

    # Extract return type (collect nodes before the declarator, which is the
    # name itself for a conversion operator: ``S::operator int`` is no type)
    declarator_node = node.child_by_field_name("declarator")
    return_type_parts: list[str] = []
    for child in node.children:
        if child == declarator_node:
            break
        if child.type in (
            "primitive_type", "type_identifier", "qualified_identifier",
            "sized_type_specifier", "template_type", "auto",
            "storage_class_specifier", "type_qualifier",
        ):
            return_type_parts.append(_node_text(child, source))

    if return_type_parts:
        return_type = " ".join(return_type_parts)
        if return_type and return_type != "void":
            sig += f" {return_type}"

    return sig


def _cpp_operator_cast_name(node: "tree_sitter.Node", source: bytes) -> str:
    """``operator bool`` for the ``operator_cast`` of ``operator bool() const``:
    the text before its parameter list, whitespace collapsed."""
    params = next(
        (n for n in iter_tree(node) if n.type == "parameter_list"), None,
    )
    end = params.start_byte if params is not None else node.end_byte
    return " ".join(source[node.start_byte:end].decode("utf-8", errors="replace").split())


#: What may stand between a member definition and its class body: a member
#: template's ``template <..>`` and a ``#if`` / ``#ifdef`` / ``#else`` block of
#: the body (sherpa-onnx's ``#if __ANDROID_API__ >= 9`` constructors).
_CPP_MEMBER_WRAPPERS = frozenset({
    "template_declaration", "preproc_if", "preproc_ifdef", "preproc_else",
    "preproc_elif", "preproc_elifdef",
})


def _cpp_in_class_body(node: "tree_sitter.Node") -> bool:
    """Whether a ``function_definition`` is a member defined in a class body
    (directly, as a member template, or inside a preprocessor block of the
    body). A ``friend`` definition is not: its parent is the
    ``friend_declaration``, and it defines a free function."""
    parent = node.parent
    while parent is not None and parent.type in _CPP_MEMBER_WRAPPERS:
        parent = parent.parent
    return parent is not None and parent.type == "field_declaration_list"


#: The ``#if`` / ``#ifdef`` / ``#else`` blocks of a body or a scope.
_CPP_BRANCH_BLOCKS = _CPP_MEMBER_WRAPPERS - {"template_declaration"}


def _cpp_branch_members(block: "tree_sitter.Node") -> Iterator["tree_sitter.Node"]:
    """The children of a class body, an enumerator list or a scope, with
    those of its ``#if`` / ``#ifdef`` / ``#else`` blocks in their place
    (WI-rivin): ``struct Q { #ifdef A int x; #endif int y; }`` has the
    members ``x`` and ``y``. Every branch's members are read, as the
    analyzer reads every branch's definitions."""
    for child in block.children:
        if child.type in _CPP_BRANCH_BLOCKS:
            yield from _cpp_branch_members(child)
        else:
            yield child


def _cpp_in_scope(node: "tree_sitter.Node") -> Optional["tree_sitter.Node"]:
    """The scope a declaration stands in, through the ``#if`` blocks
    around it: ``int v;`` under a file-scope ``#ifdef A`` (an include guard
    too) is at file scope (WI-rivin)."""
    parent = node.parent
    while parent is not None and parent.type in _CPP_BRANCH_BLOCKS:
        parent = parent.parent
    return parent


def _cpp_template_parameter_names(node: "tree_sitter.Node", source: bytes) -> list[tuple[str, ...]]:
    """The parameter names of each ``template <..>`` around ``node``, as a
    template argument list spells them: ``T``, ``N``, a pack ``Ts...``."""
    lists: list[tuple[str, ...]] = []
    parent = node.parent
    while parent is not None and parent.type == "template_declaration":
        plist = parent.child_by_field_name("parameters")
        names: list[str] = []
        for param in plist.named_children if plist is not None else ():
            # ``int N`` / ``size_t N``: the declarator; ``class T = int``: the
            # name field; ``class T`` / ``class... Ts``: the type identifier.
            held = param.child_by_field_name("declarator") or param.child_by_field_name("name")
            ident = next(
                (n for n in iter_tree(held) if n.type in ("identifier", "type_identifier")), None,
            ) if held is not None else next(
                (c for c in param.children if c.type == "type_identifier"), None,
            )
            if ident is None:
                continue
            pack = "..." if "variadic" in param.type else ""
            names.append(_node_text(ident, source) + pack)
        lists.append(tuple(names))
        parent = parent.parent
    return lists


def _cpp_template_member_name(
    node: "tree_sitter.Node", leaf: "tree_sitter.Node", source: bytes,
) -> str:
    """The name of an out-of-class member ``A<T>::f``: the class template's
    name, ``A::f``, the name its in-class siblings have (WI-rosog, decision
    C9). Only arguments that ARE the template's own parameters, in order, are
    dropped (``template <class K, class V> .. M<K, V>::put`` is ``M::put``):
    an explicit specialisation's (``A<int>::get``) and a partial
    specialisation's (``A<T*>::get``) are kept, since they tell the
    specialisations' members apart."""
    parameter_lists = _cpp_template_parameter_names(node, source)
    if not parameter_lists:
        return _node_text(leaf, source)
    cuts: list[tuple[int, int]] = []
    current: Optional["tree_sitter.Node"] = leaf
    while current is not None and current.type == "qualified_identifier":
        scope = current.child_by_field_name("scope")
        args = scope.child_by_field_name("arguments") if scope is not None and scope.type == "template_type" else None
        if args is not None:
            spelled = tuple(
                "".join(_node_text(a, source).split()) for a in args.named_children
                if a.type != "comment"
            )
            if spelled in parameter_lists:
                cuts.append((args.start_byte, args.end_byte))
        current = current.child_by_field_name("name")
    text = source[leaf.start_byte:leaf.end_byte]
    for start, end in reversed(cuts):
        text = text[:start - leaf.start_byte] + text[end - leaf.start_byte:]
    return text.decode("utf-8", errors="replace")


#: A run of whitespace that holds a line break.
_CPP_NAME_LINE_BREAK = re.compile(r"\s*\n\s*")


def _cpp_one_line_name(name: str) -> str:
    """A qualified name as if written on one line. Gecko breaks a long one
    after its ``::`` (``LongClass::\\n    LongClass()``), and the raw text
    kept the break and the indent in the name and the id. A run of
    whitespace holding a line break goes; it leaves one space only between
    two word characters (``operator\\n bool`` is ``operator bool``, and
    ``A::\\n B``, ``D::~\\n D`` and ``operator\\n ()`` close up). A name with
    no line break comes back unchanged, so the ids of names written on one
    line stay."""
    if "\n" not in name:
        return name
    return _CPP_NAME_LINE_BREAK.sub(
        lambda m: " " if _cpp_word_on_both_sides(name, m.start(), m.end()) else "", name,
    )


def _cpp_word_on_both_sides(text: str, start: int, end: int) -> bool:
    """Whether ``text[start:end]`` sits between two word characters."""
    return 0 < start and end < len(text) and (text[start - 1].isalnum() or text[start - 1] == "_") and (
        text[end].isalnum() or text[end] == "_"
    )


#: C++'s keywords. No function or method is named by one: tree-sitter-cpp reads
#: a statement macro written without its semicolon, then ``if (ready) {..}``,
#: as a definition whose return type is the macro and whose name is ``if``.
_CPP_KEYWORDS = frozenset("""
    alignas alignof and and_eq asm auto bitand bitor bool break case catch char
    char8_t char16_t char32_t class compl concept const consteval constexpr
    constinit const_cast continue co_await co_return co_yield decltype default
    delete do double dynamic_cast else enum explicit export extern false float
    for friend goto if inline int long mutable namespace new noexcept not not_eq
    nullptr operator or or_eq private protected public register
    reinterpret_cast requires return short signed sizeof static static_assert
    static_cast struct switch template this thread_local throw true try typedef
    typeid typename union unsigned using virtual void volatile wchar_t while xor
    xor_eq
""".split())


def _cpp_unkeyworded(name: str, declarator: "tree_sitter.Node") -> Optional[str]:
    """``name`` when its last segment is no C++ keyword. A keyword is the
    name of no function: when an ``ERROR`` holding ``operator`` stands just
    before the declarator, the definition is a conversion operator whose
    ``operator`` a macro before it pushed out of the parse
    (``EXPORT_IMPLICIT operator bool() const``), named ``operator bool``;
    otherwise None, and the definition gives no symbol (its calls are drawn
    from the enclosing context, as for any definition with no honest name)."""
    head, sep, last = name.rpartition("::")
    if last not in _CPP_KEYWORDS:
        return name
    before = declarator.prev_sibling
    if before is not None and before.type == "ERROR" and before.text == b"operator":
        return f"{head}{sep}operator {last}"
    return None


#: The preprocessor branches a definition can sit in, inside a body.
_CPP_PREPROC_BRANCHES = frozenset({
    "preproc_if", "preproc_ifdef", "preproc_else", "preproc_elif", "preproc_elifdef",
})


def _extract_function_name(node: "tree_sitter.Node", source: bytes) -> Optional[tuple[str, str]]:
    """Extract function name and kind from a ``function_definition``.

    Returns (name, kind) tuple where kind is 'function' or 'method'. The name
    is found at any declarator depth by ``c_family_declarator`` (WI-saduj):
    ``char **f()``, ``int *&f()`` and a function returning a function pointer
    each nest the name more than one wrapper level deep. The leaf
    decides the name and kind:

    - ``qualified_identifier`` (``A::run``, ``A::operator bool``): method.
    - ``field_identifier`` (an in-class method): method.
    - ``identifier``: a method when defined in a class body, else a function.
      tree-sitter-cpp gives a plain ``identifier`` to the two member shapes
      that have no ``field_identifier``: an in-class constructor (``C() {}``,
      ``C(const C&) = default;``, ``template <class T> C(T) {}``) and an
      in-class member template (``template <class T> void f(T) {}``). Read as
      free functions they were ``function C`` / ``function f`` beside the
      method ``C::C`` an out-of-class constructor is (WI-rugin).
    - ``template_function`` (an explicit specialisation ``template <> void
      f<int>(int)``): the template's name, ``f``, so it sits beside the primary
      template the way an overload sits beside its siblings.
    - ``operator_name``, ``destructor_name``, ``operator_cast``: a method when
      defined in a class body, else a function (a free or ``friend``
      ``operator==``).

    "In a class body" is ``_cpp_in_class_body``: a ``friend`` defined there is
    not, and stays a function.

    A name that is a C++ keyword is ``_cpp_unkeyworded``'s: ``operator bool``
    when the parse lost the ``operator``, else no name at all.

    A definition directly in a function's body (its parent a
    ``compound_statement``, through any ``#if`` / ``#ifdef`` / ``#else``
    around it) whose name is spelled as a macro in capitals has
    no name either: C++ has no nested functions, so it is a statement the
    parse misread, ``if NS_FAILED (rv) {`` read as a definition of
    ``NS_FAILED``, ``QM_TRY_INSPECT(const auto& x, F());`` of
    ``QM_TRY_INSPECT``. Its calls are drawn from the enclosing function, as
    for a keyword. Any other definition there is kept: damage before it
    (an unclosed body) puts real functions and members in a
    ``compound_statement`` too (Gecko's ``IToplevelProtocol::Open``), and
    those are named as written. A lambda's body and a local class's methods
    are not this shape (a ``lambda_expression``, a ``field_declaration_list``).
    """
    named = _extract_spelled_function_name(node, source)
    if named is None:
        return None
    holder = node.parent
    while holder is not None and holder.type in _CPP_PREPROC_BRANCHES:
        holder = holder.parent
    if (
        holder is not None and holder.type == "compound_statement"
        and re.fullmatch(_CPP_ATTRIBUTE_NAME, named[0].rpartition("::")[2].encode())
    ):
        return None
    declarator = c_family_declarator(node).function_declarator
    name = _cpp_unkeyworded(named[0], declarator) if declarator is not None else named[0]
    return None if name is None else (name, named[1])


def _extract_spelled_function_name(
    node: "tree_sitter.Node", source: bytes,
) -> Optional[tuple[str, str]]:
    """``_extract_function_name``'s reading of the name as the parse spells it."""
    shape = c_family_declarator(node)
    leaf = shape.name
    if leaf is None:
        return None  # a macro-call-shaped declarator (``c_family_declarator``)
    # A definition with no function_declarator is a function only when it is a
    # conversion operator. Otherwise it is a macro tree-sitter could not expand,
    # e.g. ``class API X : public MoveOnly<X, Y> {..}`` read as a definition
    # whose declarator is the template ``MoveOnly<..>``: naming that would mint
    # a phantom function and anchor the class body's calls on it.
    if shape.function_declarator is None and not any(
        n.type == "operator_cast" for n in iter_tree(leaf)
    ):
        return None
    if leaf.type == "qualified_identifier":
        # namespace::class::method or class::method; a conversion operator's
        # leaf spans its parameter list, which is not part of its name.
        cast = next((n for n in iter_tree(leaf) if n.type == "operator_cast"), None)
        if cast is not None:
            prefix = source[leaf.start_byte:cast.start_byte].decode("utf-8", errors="replace")
            return (_cpp_one_line_name(prefix + _cpp_operator_cast_name(cast, source)), "method")
        return (_cpp_one_line_name(_cpp_template_member_name(node, leaf, source)), "method")
    if leaf.type == "field_identifier":
        return (_node_text(leaf, source), "method")
    if leaf.type == "identifier":
        name = _node_text(leaf, source)
    elif leaf.type == "template_function":
        name = _node_text(leaf, source).split("<", 1)[0].strip()
    elif leaf.type == "operator_cast":
        name = _cpp_operator_cast_name(leaf, source)
    elif leaf.type in ("operator_name", "destructor_name"):
        name = _node_text(leaf, source)
    else:
        return None  # pragma: no cover - no other name leaf in tree-sitter-cpp
    return (name, "method" if _cpp_in_class_body(node) else "function")


#: The name leaves of a member C++ runs by itself on values of its class: a
#: destructor (``~C``), an operator (``operator==``, ``operator()``,
#: ``operator new``) and a conversion function (``operator bool``).
_CPP_LANGUAGE_RUN_LEAVES = frozenset({"destructor_name", "operator_name", "operator_cast"})


def _cpp_language_run_leaf(node: "tree_sitter.Node") -> Optional[str]:
    """The grammar type of a ``function_definition``'s name leaf when it is
    one of ``_CPP_LANGUAGE_RUN_LEAVES``, else None. A qualified name
    (``ns::D::~D``, ``D::operator int``) is read through to its last part. A
    definition ``= delete`` never runs and gives None."""
    if any(c.type == "delete_method_clause" for c in node.children):
        return None
    leaf = c_family_declarator(node).name
    while leaf is not None and leaf.type == "qualified_identifier":
        leaf = leaf.child_by_field_name("name")
    if leaf is not None and leaf.type in _CPP_LANGUAGE_RUN_LEAVES:
        return leaf.type
    return None


# WI-jusus: node-type sets for field/variable (data-member) emission.
# A declarator chain wraps the declared name; a function_declarator inside one
# marks the declaration as a FUNCTION (member fn / prototype), never a data
# member. A nested type specifier marks a nested type declaration, not a field.
_CPP_DECLARATOR_TYPES = frozenset({
    "identifier", "field_identifier", "init_declarator", "pointer_declarator",
    "reference_declarator", "array_declarator", "parenthesized_declarator",
    "function_declarator",
})
_CPP_NESTED_TYPE_NODES = frozenset({
    "struct_specifier", "class_specifier", "enum_specifier", "union_specifier",
})


def _cpp_declarator_info(
    node: "tree_sitter.Node", source: bytes,
) -> tuple[str | None, bool]:
    """Resolve a C++ declarator chain to (innermost data name, is_function).

    Descends through init_/pointer_/reference_/array_/parenthesized_declarator
    to the leaf identifier. Returns ``(None, True)`` when the chain is a
    ``function_declarator`` (a member-function declaration or a prototype, not a
    data member), and ``(name, False)`` for a real data declarator.
    """
    inner: Optional["tree_sitter.Node"] = node
    while inner is not None:
        if inner.type in ("identifier", "field_identifier"):
            return _node_text(inner, source), False
        if inner.type == "function_declarator":
            return None, True
        inner = next((c for c in inner.children if c.type in _CPP_DECLARATOR_TYPES), None)
    return None, False  # pragma: no cover - defensive: a declarator group always wraps an inner declarator


def _cpp_data_declarators(
    decl_node: "tree_sitter.Node", source: bytes,
) -> tuple[list[str], bool, bool]:
    """Collect data-member names from a ``field_declaration`` / ``declaration``.

    Returns ``(names, is_function, has_nested_type)``: ``names`` is one entry per
    declarator (so ``int a, b;`` yields both, ``int arr[4]`` yields ``arr``,
    ``char* p`` yields ``p``); ``is_function`` is True if any declarator is a
    function declarator (member fn / prototype); ``has_nested_type`` is True if a
    nested struct/class/enum/union specifier is present (a nested type decl).
    A default member initializer (``int mY = other;``, the ``default_value``
    field) declares nothing: its identifier is a value, not a member.
    """
    names: list[str] = []
    is_function = False
    has_nested_type = False
    values = {node.id for node in decl_node.children_by_field_name("default_value")}
    for child in decl_node.children:
        if child.id in values:
            continue
        if child.type in _CPP_NESTED_TYPE_NODES:
            has_nested_type = True
        elif child.type in _CPP_DECLARATOR_TYPES:
            name, is_func = _cpp_declarator_info(child, source)
            if is_func:
                is_function = True
            elif name is not None:
                names.append(name)
    return names, is_function, has_nested_type


def _cpp_leading_type(decl_node: "tree_sitter.Node", source: bytes) -> str:
    """Declared type text (qualifiers + type node) preceding the declarators.

    Storage-class specifiers (``static``, ``extern``) are modifiers, not type,
    and are excluded; iteration stops at the first declarator.
    """
    parts: list[str] = []
    for child in decl_node.children:
        if child.type == "storage_class_specifier":
            continue
        if child.type in _CPP_DECLARATOR_TYPES or child.type in _CPP_NESTED_TYPE_NODES:
            break
        text = _node_text(child, source).strip()
        if text and text != ";":
            parts.append(text)
    return " ".join(parts).strip()


# Declarator wrappers a member function's ``function_declarator`` can sit
# inside: ``Shape* Create()`` and ``const Shape& self()`` wrap it once.
_CPP_DECLARATOR_WRAPPERS = frozenset({"pointer_declarator", "reference_declarator"})


def _cpp_member_function_declarator(
    member: "tree_sitter.Node",
) -> Optional["tree_sitter.Node"]:
    """The ``function_declarator`` of a member declaration or definition, or
    None for a data member."""
    for child in member.children:
        node: Optional["tree_sitter.Node"] = child
        while node is not None and node.type in _CPP_DECLARATOR_WRAPPERS:
            node = next(
                (c for c in node.children
                 if c.type == "function_declarator" or c.type in _CPP_DECLARATOR_WRAPPERS),
                None,
            )
        if node is not None and node.type == "function_declarator":
            return node
    return None


def _cpp_member_keywords(
    member: "tree_sitter.Node", source: bytes,
) -> Optional[tuple[str, set[str]]]:
    """``(name, keywords)`` for a member function, keywords drawn from
    ``virtual`` / ``override`` / ``final`` / ``static``; None for a data member.

    WI-digaj: these keywords exist only on the in-class declaration. An
    out-of-line definition (``int Square::area() { ... }``) repeats none of
    them, so they are read here, from the class body.
    """
    declarator = _cpp_member_function_declarator(member)
    if declarator is None or not declarator.named_children:
        return None
    name = _node_text(declarator.named_children[0], source).strip()
    keywords: set[str] = set()
    if any(c.type == "virtual" for c in member.children):
        keywords.add("virtual")
    for spec in declarator.children:
        if spec.type == "virtual_specifier":
            keywords.add(_node_text(spec, source).strip())
    if c_family_is_static(member, source):
        keywords.add("static")
    return name, keywords


#: What may stand between a class body and the declarator of a bodiless member.
_CPP_BODILESS = frozenset({
    "field_declaration", "declaration", "template_declaration", "function_definition",
    "pointer_declarator", "reference_declarator", "ERROR",
})


def _cpp_bodiless_names(member: "tree_sitter.Node", source: bytes) -> Iterator[str]:
    """The function names a class member declares with no body: a template's
    too, and one the grammar puts in an ``ERROR`` (``bool f() MOZ_EXCLUDES(m);``)."""
    pending = [member]
    while pending:
        node = pending.pop()
        if node.type == "function_declarator" and node.named_children[0].type.endswith("identifier"):
            yield _node_text(node.named_children[0], source)
        elif node.type in _CPP_BODILESS and _find_child_by_type(node, "compound_statement") is None:
            pending.extend(node.children)


def _cpp_member_dispatch_meta(
    type_node: "tree_sitter.Node", source: bytes,
) -> dict[str, list[str]]:
    """Per-class member-dispatch facts for ``type_hierarchy`` (WI-digaj).

    ``virtual_members``: names that are virtual IN this class (declared
    ``virtual``, ``override`` or ``final``). ``override_members``: names
    declared ``override`` / ``final``, which proves the base's member is
    virtual too. ``static_members``: names declared ``static``.
    ``declared_members``: every other name a member function is declared under
    with no body here (its definition may be in a file the run lacks; it hides
    a base's member of that name). Recorded on the
    class because the header that holds the class is the one place the
    keywords are written. Empty lists are omitted.
    """
    body = _find_child_by_type(type_node, "field_declaration_list")
    virtual: set[str] = set()
    overrides: set[str] = set()
    static: set[str] = set()
    declared: set[str] = set()
    for member in _cpp_branch_members(body) if body is not None else ():
        declared.update(_cpp_bodiless_names(member, source))
        # ``virtual ~T();`` is a ``declaration``, as every member with no
        # type before its name is.
        if member.type not in ("field_declaration", "function_definition", "declaration"):
            continue
        found = _cpp_member_keywords(member, source)
        if found is None:
            continue
        name, keywords = found
        if keywords & {"virtual", "override", "final"}:
            virtual.add(name)
        if keywords & {"override", "final"}:
            overrides.add(name)
        if "static" in keywords:
            static.add(name)
    name_node = type_node.child_by_field_name("name")
    if name_node is not None:  # a constructor's
        declared.discard(_node_text(name_node, source))
    facts = {
        "virtual_members": sorted(virtual),
        "override_members": sorted(overrides),
        "static_members": sorted(static),
        "declared_members": sorted(declared - virtual - static),
    }
    return {key: names for key, names in facts.items() if names}


def _cpp_type_meta(
    base_classes: list[str], type_node: "tree_sitter.Node", source: bytes,
) -> Optional[dict[str, Any]]:
    """A class / struct symbol's meta: its bases and its member-dispatch facts."""
    meta: dict[str, Any] = {}
    if base_classes:
        meta["base_classes"] = base_classes
    meta.update(_cpp_member_dispatch_meta(type_node, source))
    return meta or None


def _cpp_inline_member_modifiers(
    definition: "tree_sitter.Node", source: bytes,
) -> list[str]:
    """Keywords on a member function DEFINED inside its class body (WI-digaj),
    and ``deleted`` on one that is ``= delete``: no call ever runs it."""
    if definition.parent is None or definition.parent.type != "field_declaration_list":
        return []
    found = _cpp_member_keywords(definition, source)
    keywords = found[1] if found is not None else set()
    if _find_child_by_type(definition, "delete_method_clause") is not None:
        keywords.add("deleted")
    return sorted(keywords)


def _emit_cpp_field_symbols(
    analysis: "FileAnalysis",
    type_node: "tree_sitter.Node",
    owner_name: str,
    default_visibility: str,
    file_path: Path,
    file_stable_id: str,
    source: bytes,
    run: AnalysisRun,
    unit: Optional[str],
) -> None:
    """Emit kind="field" Symbols for a class/struct body's data members (WI-jusus).

    ``field_declaration`` is structurally distinct (it never appears in a
    function body) so NO scope walk is needed. Member-function declarations
    (``void move();``) and nested type declarations (``struct Inner {};``) also
    parse as ``field_declaration`` and are filtered out. Visibility follows the
    most recent ``access_specifier`` (C++ default: private for a class body,
    public for a struct body). Field symbols are appended to ``analysis.symbols``
    (they still reach output/search/centrality) but deliberately NOT to
    ``analysis.symbol_by_name`` — a data member is never a call target, and the
    ``register_symbol`` chokepoint likewise keeps it out of the global registry.
    """
    body = _find_child_by_type(type_node, "field_declaration_list")
    if body is None:
        return
    current_visibility = default_visibility
    hashed_owner = _cpp_type_name(type_node, source, hashed=True) or owner_name
    for child in _cpp_branch_members(body):
        if child.type == "access_specifier":
            current_visibility = _node_text(child, source).strip()
            continue
        if child.type != "field_declaration":
            continue
        pure_virtual = _cpp_pure_virtual_name(child, source)
        if pure_virtual is not None:
            _emit_cpp_pure_virtual(
                child, pure_virtual, owner_name, hashed_owner, current_visibility,
                file_path, file_stable_id, source, analysis, run, unit,
            )
            continue
        names, is_function, has_nested_type = _cpp_data_declarators(child, source)
        if is_function or has_nested_type or not names:
            continue
        field_type = _cpp_leading_type(child, source)
        modifiers = [current_visibility]
        if c_family_is_static(child, source):
            modifiers.append("static")
        start_line = child.start_point[0] + 1
        end_line = child.end_point[0] + 1
        for field_name in names:
            full_name = f"{owner_name}::{field_name}"
            symbol = Symbol(
                id=_make_symbol_id(
                    str(file_path), start_line, end_line, full_name, "field",
                ),
                name=full_name,
                qualified_name=_cpp_full_name(child, source, full_name, unit),
                kind="field",
                language="cpp",
                path=str(file_path),
                span=Span(
                    start_line=start_line,
                    end_line=end_line,
                    start_col=child.start_point[1],
                    end_col=child.end_point[1],
                ),
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                signature=field_type or None,
                modifiers=modifiers,
                is_exported=(current_visibility == "public"),
                line_span=end_line - start_line + 1,
                stable_id=_analyzer.compute_stable_id(
                    child, kind="field", name=f"{hashed_owner}::{field_name}",
                    qualified_name=_cpp_scope_slot(
                        child, source, f"{hashed_owner}::{field_name}"),
                    file_stable_id=file_stable_id,
                ),
            )
            analysis.add_symbol(symbol, child)


#: The specifiers ``_emit_cpp_type_definition`` mints a type for: the kind
#: and the default member visibility of each.
_CPP_TYPE_DEFINITIONS: dict[str, tuple[str, str]] = {
    "class_specifier": ("class", "private"),
    "struct_specifier": ("struct", "public"),
    "union_specifier": ("union", "public"),
}


#: Parents under which a bodiless specifier is a type NAME: a parameter's
#: type, a template argument or ``sizeof`` operand, a typedef's base type, a
#: ``friend class F;``.
_CPP_TYPE_NAME_PARENTS = frozenset({
    "parameter_declaration", "optional_parameter_declaration",
    "variadic_parameter_declaration", "type_descriptor", "type_definition",
    "friend_declaration",
})
#: Declarators that make a bodiless specifier the type of a declared name
#: (``class trie_t *node;``, ``class X &r = ..;``).
_CPP_ELABORATED_DECLARATORS = frozenset({
    "pointer_declarator", "reference_declarator", "array_declarator",
    "init_declarator", "abstract_pointer_declarator",
    "abstract_reference_declarator",
})
#: What may follow ``class X x`` in a declaration of ``x``.
_CPP_DECLARATOR_ENDS = frozenset({";", ",", "="})


def _cpp_names_a_type(node: "tree_sitter.Node") -> bool:
    """Whether a bodiless class specifier only names a type (WI-rosog): a
    forward declaration (``class Fwd;``, nested ``class Impl;``, ``template
    <class T> class TF;``) or an explicit instantiation (``template class
    A<int>;``), both followed by ``;``; or an elaborated type specifier
    (``void f(class X *p)``, ``class trie_t *node;``, ``static class S s;``,
    ``friend class F;``). Anything else -- what follows is an ``ERROR``, a
    ``parenthesized_declarator`` or a name that no ``;`` / ``,`` / ``=``
    ends -- is parse recovery around a class the grammar could not read
    (``class X MACRO : public B {``, ``class ALIGN_AS(64) X {``) and is
    not asserted to declare nothing."""
    parent = node.parent
    after = node.next_sibling
    if after is not None and after.type == ";":
        return True
    if parent is None:  # pragma: no cover - a specifier always has a parent
        return False
    if parent.type in _CPP_TYPE_NAME_PARENTS:
        return True
    if after is None or parent.type not in (
        "declaration", "field_declaration", "function_definition",
    ):
        return False
    if after.type in _CPP_ELABORATED_DECLARATORS:
        return True
    following = after.next_sibling
    return (
        after.type in ("identifier", "field_identifier")
        and following is not None and following.type in _CPP_DECLARATOR_ENDS
    )


def _cpp_forward_declares(node: "tree_sitter.Node") -> bool:
    """Whether a bodiless class specifier is a forward DECLARATION: one that
    ends its own declaration (``class DB;``, nested ``class Impl;`` in a
    class body, ``template <class T> class TF;``). Such a declaration names
    the class in the scope it stands in. An elaborated specifier (``class X
    *p``) refers to a class of the enclosing namespace, which the scope
    chain of its position does not spell (``class X *node;`` in ``struct
    N`` is not ``N::X``), so it is not offered. (tree-sitter-cpp reads
    ``friend class F;`` with no ``class_specifier`` at all.)"""
    after = node.next_sibling
    return after is not None and after.type == ";"


def _emit_cpp_type_definition(
    node: "tree_sitter.Node",
    source: bytes,
    file_path: Path,
    file_stable_id: str,
    run: AnalysisRun,
    unit: Optional[str],
    analysis: "FileAnalysis",
    forward_classes: Optional[list[Symbol]] = None,
) -> None:
    """Mint the class / struct / union a specifier WITH a body defines, and
    its data members (WI-jusus). A struct or union without one mints nothing.
    A class without one mints nothing when its context shows it only NAMES a
    type (``_cpp_names_a_type``, WI-rosog); one whose context is parse
    recovery is kept: ``class X ZMQ_FINAL : public B { .. }``
    reads as a bodiless ``class X`` beside an ``ERROR``, and that symbol is
    the only one the misparsed class has (WI-divus). A union is a type as a
    struct is: its members are its fields, and a member function is its
    member (``_get_enclosing_class``).

    A class only FORWARD-DECLARED here (``_cpp_forward_declares``) is
    offered to ``forward_classes``, when given, as the symbol it would be:
    the run keeps one for a class the analyzed files never define
    (``_cpp_undefined_forward_classes``)."""
    has_body = any(c.type == "field_declaration_list" for c in node.children)
    names_only = not has_body and (
        node.type != "class_specifier" or _cpp_names_a_type(node)
    )
    if names_only and (
        forward_classes is None
        or node.type != "class_specifier"
        or not _cpp_forward_declares(node)
    ):
        return
    name = _cpp_type_name(node, source)
    if name is None:
        return
    hashed = _cpp_type_name(node, source, hashed=True) or name
    kind, default_visibility = _CPP_TYPE_DEFINITIONS[node.type]
    start_line = node.start_point[0] + 1
    end_line = node.end_point[0] + 1

    # Extract base classes for inheritance linker
    base_classes = _extract_base_classes_cpp(node, source)
    meta = _cpp_type_meta(base_classes, node, source)

    # A cpp class declaring a pure virtual IS abstract. Recorded in
    # modifiers, where the shared type-family predicate reads it;
    # without it abstract bases read as concrete (audit 0018).
    modifiers = (
        ["abstract"] if kind == "class" and _cpp_has_pure_virtual(node, source) else []
    )
    symbol = Symbol(
        id=_make_symbol_id(str(file_path), start_line, end_line, name, kind),
        name=name,
        kind=kind,
        # WI-pivap: the namespace-qualified name lets the core
        # inheritance linker check a qualified base's qualifier
        # (``std::exception`` is not ``mylib::exception``).
        qualified_name="::".join([*_cpp_scope_chain(node, source), name]),
        modifiers=modifiers,
        language="cpp",
        path=str(file_path),
        span=Span(
            start_line=start_line,
            end_line=end_line,
            start_col=node.start_point[1],
            end_col=node.end_point[1],
        ),
        origin=PASS_ID,
        origin_run_id=run.execution_id,
        meta=meta,
        stable_id=_analyzer.compute_stable_id(
            node, kind=kind, name=hashed,
            qualified_name=_cpp_scope_slot(node, source, hashed),
            file_stable_id=file_stable_id,
        ),
    )
    if names_only:
        assert forward_classes is not None  # checked above
        symbol.shape_id = _analyzer.compute_shape_id(node)
        forward_classes.append(symbol)
        return
    analysis.add_symbol(symbol, node)
    analysis.symbol_by_name[name] = symbol

    # Extract field types for chained member resolution
    field_types = _extract_field_types_cpp(node, source)
    if field_types:
        analysis.class_field_types[name] = field_types

    _emit_cpp_field_symbols(
        analysis, node, name, default_visibility,
        file_path, file_stable_id, source, run, unit,
    )


def _extract_symbols_from_tree(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    rel_path: str,
    run: AnalysisRun,
    prototypes: Optional[dict[str, list[list[dict[str, Any]]]]] = None,
    forward_classes: Optional[list[Symbol]] = None,
    templates: Optional["_CppTemplateMembers"] = None,
) -> FileAnalysis:
    """:func:`_extract_file_symbols` with the file's hashed parameter types
    written through its using-declarations (``_cpp_type_names``)."""
    with resolving_type_names(_cpp_type_names(tree.root_node, source)):
        return _extract_file_symbols(
            tree, source, file_path, rel_path, run, prototypes, forward_classes, templates,
        )


def _extract_file_symbols(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    rel_path: str,
    run: AnalysisRun,
    prototypes: Optional[dict[str, list[list[dict[str, Any]]]]] = None,
    forward_classes: Optional[list[Symbol]] = None,
    templates: Optional["_CppTemplateMembers"] = None,
) -> FileAnalysis:
    """Extract symbols from a single C++ file.

    ``prototypes``, when given, collects every function prototype's parameters
    by qualified name (``_record_cpp_prototype``, WI-hilum); ``forward_classes``
    the class each forward declaration or elaborated specifier would mint
    (``_emit_cpp_type_definition``); ``templates`` what the file declares of
    class templates, aliases and member types (``_CppTemplateMembers``).
    """
    analysis = FileAnalysis()

    # File-identity anchor for this file's symbols (WI-bokab, v7). ``rel_path`` is
    # the repo-relative path (the base class computes it via
    # ``source_file.relative_to(repo_root)`` and the extract override threads it
    # here). Folded into compute_stable_id's containing slot so same-name
    # classes/structs/enums/functions/methods in different files hash distinctly.
    # Reuses the base helper so the value byte-matches the file Symbol's own
    # stable_id (both use make_file_stable_id("cpp", normalize_path(rel_path))).
    file_stable_id = _analyzer._file_anchor(rel_path)
    unit = _cpp_unit(rel_path)

    # Extract namespace aliases for ADR-0007
    analysis.import_aliases = _extract_namespace_aliases(tree.root_node, source)

    # Use iterative traversal to avoid RecursionError on deeply nested code
    for node in iter_tree(tree.root_node):
        if (
            prototypes is not None
            and node.type in ("declaration", "field_declaration")
            and _cpp_prototype_scope(node)
        ):
            _record_cpp_prototype(node, source, prototypes)
        if templates is not None and node.type in READ_NODES:
            templates.declared.read_declarations(node, source, str(file_path))

        # Class / struct / union DEFINITION. A specifier with no body -- a
        # forward declaration (``class Fwd;``, nested ``class Impl;``), a
        # ``friend class F;``, an elaborated type specifier (``void f(class
        # X *p)``) -- declares nothing new and mints no symbol (WI-rosog).
        if node.type in _CPP_TYPE_DEFINITIONS:
            _emit_cpp_type_definition(
                node, source, file_path, file_stable_id, run, unit, analysis,
                forward_classes,
            )

        # Enum definition (with body only — skip references and
        # forward declarations)
        if node.type == "enum_specifier":
            has_body = any(c.type == "enumerator_list" for c in node.children)
            name_node = _find_child_by_type(node, "type_identifier") if has_body else None
            # WI-pusan: `enum : uint16_t { ... }` has no name, and tree-sitter
            # fills the slot with a zero-width MISSING type_identifier. Read as
            # a name it would yield a nameless enum id and owner-less `::kA`
            # fields.
            enum_name = (
                None if name_node is not None and name_node.is_missing
                else _cpp_type_name(node, source) if has_body else None
            )
            if enum_name:
                name = enum_name
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1

                symbol = Symbol(
                    id=_make_symbol_id(str(file_path), start_line, end_line, name, "enum"),
                    name=name,
                    qualified_name=_cpp_full_name(node, source, name, unit),
                    kind="enum",
                    language="cpp",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    stable_id=_analyzer.compute_stable_id(
                        node, kind="enum", name=name,
                        qualified_name=_cpp_scope_slot(node, source, name),
                        file_stable_id=file_stable_id,
                    ),
                )
                analysis.add_symbol(symbol, node)
                analysis.symbol_by_name[name] = symbol

                # WI-dorop: one kind="field" per enumerator, named
                # `Color::Red` — the `::` separator cpp already uses for its
                # fields (`f"{owner_name}::{field_name}"`) and methods, and one
                # the containment linker splits on. Without these the enum is a
                # container with nothing in it and a reverse slice from it
                # returns the container alone.
                #
                # Deliberately INSIDE the `if name_node:` guard. An anonymous
                # enum (`typedef enum { P, Q } Anon;`) has no `type_identifier`
                # and emits no container, so emitting its members here would
                # produce symbols whose dotted owner does not exist — orphans by
                # construction, which is worse than the recall miss. Scoped
                # (`enum class`) and unscoped enums are the same
                # `enum_specifier` node; the scope keyword is just a token, so
                # both are covered. A forward declaration has no
                # `enumerator_list` and is already excluded by `has_body`.
                member_list = _find_child_by_type(node, "enumerator_list")
                for member in _cpp_branch_members(member_list) if member_list else ():
                    if member.type != "enumerator":
                        continue
                    m_name_node = _find_child_by_type(member, "identifier")
                    if m_name_node is None:  # pragma: no cover - always names
                        continue
                    m_name = _node_text(m_name_node, source)
                    m_full = f"{name}::{m_name}"
                    m_start = member.start_point[0] + 1
                    m_end = member.end_point[0] + 1
                    m_sym = Symbol(
                        id=_make_symbol_id(
                            str(file_path), m_start, m_end, m_full, "field",
                        ),
                        name=m_full,
                        qualified_name=_cpp_full_name(node, source, m_full, unit),
                        kind="field",
                        language="cpp",
                        path=str(file_path),
                        span=Span(
                            start_line=m_start,
                            end_line=m_end,
                            start_col=member.start_point[1],
                            end_col=member.end_point[1],
                        ),
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        # An enumerator is as reachable as its enum; C++ has no
                        # per-enumerator access specifier.
                        modifiers=["public"],
                        is_exported=True,
                        stable_id=_analyzer.compute_stable_id(
                            member, kind="field", name=m_full,
                            qualified_name=_cpp_scope_slot(node, source, m_full),
                            file_stable_id=file_stable_id,
                        ),
                        line_span=m_end - m_start + 1,
                    )
                    analysis.add_symbol(m_sym, member)

        # Function definition
        elif node.type == "function_definition":
            result = _extract_function_name(node, source)
            if result:
                hashed, kind = result
                name = _cpp_spelled_arguments(hashed)
                # Qualify inline method names with the enclosing class.
                # Without this, Parser::Initialize and Packager::Initialize
                # both register as just "Initialize", colliding in the registry.
                if kind == "method" and "::" not in name:
                    enclosing_cls = _get_enclosing_class(node, source)
                    if enclosing_cls:
                        name = f"{enclosing_cls}::{name}"
                        hashed = f"{_get_enclosing_class(node, source, hashed=True)}::{hashed}"
                start_line = node.start_point[0] + 1
                end_line = node.end_point[0] + 1
                signature = _extract_cpp_signature(node, source)
                # WI-hilum: the arity fact's declared home (ADR-0058), read by
                # overload selection in Pass 2. Written for every definition,
                # ``[]`` included: absent would mean UNKNOWN.
                param_list = c_family_parameter_list(node)
                fn_meta: Optional[dict[str, Any]] = (
                    {PARAMETERS_KEY: c_family_parameters(param_list, source)}
                    if param_list is not None else None
                )
                # A member the language runs by itself on values of its
                # class, read from the name leaf (``_cpp_language_run_leaf``).
                run_leaf = _cpp_language_run_leaf(node) if kind == "method" else None
                if run_leaf is not None:
                    fn_meta = fn_meta if fn_meta is not None else {}
                    if run_leaf == "destructor_name":
                        fn_meta["runs_with_type"] = "destructor"
                    elif run_leaf == "operator_cast":
                        fn_meta["runs_with_type"] = "conversion"
                    else:
                        fn_meta["runs_with_type"] = "operator"
                # A definition with C language linkage is the one a foreign
                # ``extern "C"`` declaration (Rust, cgo) links to by name.
                c_linkage = c_family_has_c_linkage(node, source)
                if c_linkage:
                    fn_meta = fn_meta if fn_meta is not None else {}
                    fn_meta["c_linkage"] = True

                symbol = Symbol(
                    id=_make_symbol_id(str(file_path), start_line, end_line, name, kind),
                    name=name,
                    qualified_name=_cpp_full_name(node, source, name, unit),
                    kind=kind,
                    language="cpp",
                    path=str(file_path),
                    span=Span(
                        start_line=start_line,
                        end_line=end_line,
                        start_col=node.start_point[1],
                        end_col=node.end_point[1],
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    signature=signature,
                    meta=fn_meta,
                    # A function defined ``extern "C"`` is callable from
                    # outside the program: public API. Any other definition
                    # says nothing about who may call it (unobserved).
                    is_exported=True if c_linkage else None,
                    # WI-digaj: an inline in-class definition carries its own
                    # virtual / override / final / static keywords.
                    modifiers=_cpp_inline_member_modifiers(node, source),
                    # INV-loguk: analytical fields for C++ functions/methods.
                    line_span=end_line - start_line + 1,
                    cyclomatic_complexity=compute_cyclomatic_complexity(
                        node, "cpp",
                    ),
                    # WI-tusad: arity from meta["parameters"] (the declarator's
                    # list compute_stable_id never finds), so run() / run(int)
                    # do not tie on param_count 0.
                    stable_id=node_declared_arity_stable_id(
                        _analyzer, node, kind=kind, name=hashed,
                        meta=_cpp_hashed_parameters(fn_meta),
                        file_stable_id=file_stable_id,
                        qualified_name=_cpp_scope_slot(node, source, hashed),
                        # WI-pohom-turot: ``d()`` / ``d() const`` and
                        # ``r() &`` / ``r() &&`` are different members.
                        qualifiers=c_family_function_qualifiers(node, source),
                    ),
                )
                analysis.add_symbol(symbol, node)
                # Store by both full name and short name
                analysis.symbol_by_name[name] = symbol
                short_name = _cpp_segments(name)[-1]
                if short_name != name:
                    analysis.symbol_by_name[short_name] = symbol

        # WI-jusus: top-level / namespace variable (kind="variable"). A
        # ``declaration`` node is shared between module-scope globals and
        # function-body locals, so only module-scope ones are variables
        # (INV-sidab). Function prototypes (a function_declarator) and forward
        # type declarations must not leak. Like fields, variables go to
        # analysis.symbols only, never symbol_by_name.
        elif node.type == "declaration":
            parent = _cpp_in_scope(node)
            is_module_scope = parent is not None and (
                parent.type == "translation_unit"
                or (
                    parent.type == "declaration_list"
                    and parent.parent is not None
                    and parent.parent.type == "namespace_definition"
                )
            )
            if is_module_scope:
                names, is_function, has_nested_type = _cpp_data_declarators(
                    node, source,
                )
                if names and not is_function and not has_nested_type:
                    var_type = _cpp_leading_type(node, source)
                    modifiers = (
                        ["static"] if c_family_is_static(node, source) else []
                    )
                    start_line = node.start_point[0] + 1
                    end_line = node.end_point[0] + 1
                    for var_name in names:
                        symbol = Symbol(
                            id=_make_symbol_id(
                                str(file_path), start_line, end_line,
                                var_name, "variable",
                            ),
                            name=var_name,
                            qualified_name=_cpp_full_name(node, source, var_name, unit),
                            kind="variable",
                            language="cpp",
                            path=str(file_path),
                            span=Span(
                                start_line=start_line,
                                end_line=end_line,
                                start_col=node.start_point[1],
                                end_col=node.end_point[1],
                            ),
                            origin=PASS_ID,
                            origin_run_id=run.execution_id,
                            signature=var_type or None,
                            modifiers=modifiers,
                            is_exported="static" not in modifiers,
                            line_span=end_line - start_line + 1,
                            stable_id=_analyzer.compute_stable_id(
                                node, kind="variable", name=var_name,
                                qualified_name=_cpp_scope_slot(node, source, var_name),
                                file_stable_id=file_stable_id,
                            ),
                        )
                        analysis.add_symbol(symbol, node)

    return analysis


class _CppTemplateMembers:
    """The run's class templates (``cpp_templates.CppTemplates``) and the
    symbols their members and forwarding functions are."""

    def __init__(self) -> None:
        self.declared = CppReceivers(_cpp_scope_chain, _cpp_type_name, self._defined)
        self._methods: dict[tuple[str, str], list[tuple[str, Symbol]]] = {}
        self._functions: dict[tuple[str, int, int], Symbol] = {}
        self._possible: dict[tuple[int, str], list[str]] = {}

    def __getstate__(self) -> dict[str, object]:
        """What Pass 1 built (a forked Pass-1 worker sends it back): the
        declarations and the indexed functions and methods. ``_possible`` is
        a Pass-2 memo keyed by ``id()``, meaningless in another process."""
        return {"declared": self.declared, "_methods": self._methods, "_functions": self._functions}

    def __setstate__(self, state: dict[str, object]) -> None:
        self.__dict__.update(state)
        self._possible = {}

    def merge(self, other: "_CppTemplateMembers") -> None:
        """Add what Pass 1 of later files built into ``other``."""
        self.declared.merge_declarations(other.declared)
        self._functions.update(other._functions)
        for key, held in other._methods.items():
            self._methods.setdefault(key, []).extend(held)

    def index(self, symbols: list[Symbol]) -> None:
        """Take in one file's functions and methods."""
        for symbol in symbols:
            if symbol.kind in ("function", "method") and symbol.span is not None:
                position = (symbol.path, symbol.span.start_line, symbol.span.start_col)
                self._functions[position] = symbol
            if symbol.kind == "method" and symbol.qualified_name:
                owner = [
                    s for s in _cpp_segments(_cpp_owner_name(symbol.qualified_name))
                    if not s.startswith(_CPP_UNIT_PREFIX)
                ]
                self._methods.setdefault(
                    (owner[-1] if owner else "", _cpp_segments(symbol.qualified_name)[-1]), [],
                ).append(("::".join(owner), symbol))

    def target(self, reached: Optional[Reached], caller: Symbol) -> Optional[Symbol]:
        """The one definition ``reached`` is: the member of that class, of
        those that take the argument count and, for a forwarded value, of
        ``f(const T&)`` and ``f(T&&)`` the one its value category chooses.
        None when the tree holds no definition, or several remain. The owner
        a definition is named under may have lost or gained an enclosing
        namespace to parse recovery (``_cpp_undefined_forward_classes``): the
        member of a longer or shorter name answers when the tree declares no
        class of that name (it is then no other namespace's ``Tp<int>``)."""
        if reached is None:
            return None
        held = self._methods.get((_cpp_segments(reached.qualified)[-1], reached.method), ())
        found = [s for owner, s in held if owner == reached.qualified] or [
            s for owner, s in held
            if not self.declared.defines(owner) and (
                f"::{owner}".endswith(f"::{reached.qualified}")
                or f"::{reached.qualified}".endswith(f"::{owner}"))
        ]
        if reached.at:
            found = [self._functions[p] for p in reached.at if p in self._functions]
        found = [s for s in found if any(narrow_by_arity([s], n) for n in reached.arguments)]
        if len(found) > 1 and reached.rvalue is not None:
            def takes_rvalue(symbol: Symbol) -> bool:
                entries = (symbol.meta or {}).get(PARAMETERS_KEY) or [{}]
                return str(entries[-1].get("declarator", "")).endswith("&&")
            found = [s for s in found if takes_rvalue(s) == reached.rvalue] or found
        if len(found) > 1 and not _alternatives_of_one_function(tuple(found)):
            return None
        return found[0] if found and found[0].id != caller.id else None

    def _defined(self, qualified: str, method: str) -> bool:
        held = self._methods.get((_cpp_segments(qualified)[-1], method), ())
        return any(owner == qualified for owner, _symbol in held)

    def _definitions(self, member: Member) -> list[Symbol]:
        """The definitions of ``member``. An owner that the tree declares no
        type of, and whose name is ``member``'s with a namespace missing or
        added, is that class after parse recovery."""
        held = self._methods.get((_cpp_segments(member.qualified)[-1], member.method), ())
        exact = [s for owner, s in held if owner == member.qualified]
        if exact:
            return exact
        return [
            s for owner, s in held if not self.declared.declares_type(owner)
            and same_but_namespaces(_cpp_segments(member.qualified), _cpp_segments(owner))
        ]

    def on_receiver(
        self, call: "tree_sitter.Node", method: str, arguments: Optional[int],
        place: Place, source: bytes,
    ) -> tuple[str, Optional[list[Symbol]]]:
        """What the member call ``call`` runs, by the declared type of its
        receiver (``cpp_receivers``): the class that declares the member and
        its definitions, one when the call is settled, none when the tree
        holds no definition, several for overloads the count leaves. Where no
        class is known to declare it, ``None`` for the definitions, with the
        receiver's class if that is one the tree does not declare."""
        owner = self.declared.receiver(call, place, source)
        member = self.declared.member_on(owner, method, arguments)
        if member is None:
            outside = owner.args is None and owner != OPAQUE and (
                not self.declared.declares_type(owner.name))
            return owner.name if outside else "", None
        found = self._definitions(member)
        taking = narrow_by_arity(found, arguments)
        if len(taking) < 2:
            return member.qualified, taking if member.overloads < 2 else []
        written = [
            [f"{e.get('type')} {e.get('declarator', '')}" for e in (s.meta or {}).get(PARAMETERS_KEY) or ()]
            for s in taking
        ]
        if all(w == written[0] for w in written):
            # ``f()`` and ``f() const``, by the object; or the definitions of
            # one function in the branches of an ``#if``.
            taking = [s for s in taking if self._is_const(s) == owner.const] or taking
            return member.qualified, taking[:1] if _alternatives_of_one_function(tuple(taking)) else taking
        exact = [s for s, w in zip(taking, written, strict=True) if self.declared.exactly_takes(
            member, w, call_arguments(call), place, source)]
        return member.qualified, exact if len(exact) == 1 else taking

    def declared_only(self, name: str, arguments: Optional[int], place: Place) -> str:
        """The class whose member a bare ``name(..)`` in ``place`` runs, when
        the tree declares that member and defines none of the name in that
        class; else ``""``."""
        member = self.declared.own_member(place, name, arguments)
        known = member is not None and member.overloads and not self._definitions(member)
        return member.qualified if member is not None and known else ""

    def brought_in(self, name: str, arguments: Optional[int], place: Place) -> Optional[Symbol]:
        """The definition a bare ``name(..)`` in ``place`` runs by a
        ``using Base::name;`` of its class, when one function alone takes the
        arguments. The linkers see the class's own declarations of the name
        and not the using-declaration."""
        member = self.declared.brought_in(place, name, arguments)
        ran = narrow_by_arity(self._definitions(member), arguments) if member is not None else []
        return ran[0] if member is not None and member.overloads == 1 == len(ran) else None

    def _is_const(self, symbol: Symbol) -> bool:
        return symbol.span is not None and self.declared.is_const(
            (symbol.path, symbol.span.start_line, symbol.span.start_col))

    def destroyed(
        self, node: "tree_sitter.Node", place: Place, source: bytes,
    ) -> list[Symbol]:
        """The destructors that ``delete p`` or ``p->~T()`` runs and the tree
        defines."""
        return self._one_each(self.declared.destructors_run(node, place, source))

    def destroyed_with(self, destructor: Symbol) -> list[Symbol]:
        """The base classes' destructors that ``destructor`` runs last."""
        return self._one_each(self.declared.base_destructors("::".join(
            s for s in _cpp_segments(_cpp_owner_name(destructor.qualified_name or ""))
            if not s.startswith(_CPP_UNIT_PREFIX)), _cpp_segments(destructor.name)[-1]))

    def _one_each(self, members: list[Member]) -> list[Symbol]:
        """The definition of each of ``members`` that has exactly one, once:
        two bases can be instances of one template."""
        return list({
            found[0].id: found[0] for member in members
            if len(found := self._definitions(member)) == 1
        }.values())

    def possible(self, owner: CppType, method: str, place: Place) -> list[str]:
        """The ids of the definitions ``owner::method`` can mean."""
        names = self.declared.possible(owner, method, place)
        if (id(names), method) not in self._possible:
            self._possible[id(names), method] = [
                symbol.id for named in dict.fromkeys(names)
                for held, symbol in self._methods.get((_cpp_segments(named)[-1], method), ())
                if held == named
            ]
        return self._possible[id(names), method]

    def forwarder(self, reached: Reached) -> list[str]:
        """The id of the function template that forwards."""
        symbol = self._functions.get(reached.through) if reached.through is not None else None
        return [symbol.id] if symbol is not None else []


def _mark_exported_functions(analysis: FileAnalysis, source: bytes, exported: set[str]) -> None:
    """Set ``is_exported`` on each function of ``analysis`` that the file, or
    a header it reaches, declares with an export macro (``include_closure``,
    EXPORTED FUNCTIONS; ``exported`` holds the declared names).

    The prototype names the function by its last segment, so the definition
    is matched by its own (``n::f`` by ``f``). A ``static`` function and one
    in an unnamed namespace have internal linkage, whatever a header says of
    the name. A member function is not read: its class's declaration, not a
    prototype, is where it would be marked.
    """
    if not exported:
        return
    for symbol in analysis.symbols:
        node = analysis.node_for_symbol.get(symbol.id)
        if (
            symbol.kind == "function"
            and node is not None
            and symbol.name.rsplit("::", 1)[-1] in exported
            and not c_family_is_static(node, source)
            and not c_family_in_unnamed_namespace(node)
        ):
            symbol.is_exported = True


def _extract_namespace_aliases(
    root_node: "tree_sitter.Node",
    source: bytes,
) -> dict[str, str]:
    """Extract namespace aliases from C++ source (ADR-0007).

    Namespace alias syntax:
        namespace fs = std::filesystem;

    Returns dict mapping alias -> qualified_namespace (e.g., "fs" -> "std::filesystem").
    """
    aliases: dict[str, str] = {}
    for node in iter_tree(root_node):
        if node.type == "namespace_alias_definition":
            alias_name = None
            target_namespace = None
            for child in node.children:
                if child.type == "namespace_identifier" and alias_name is None:
                    alias_name = _node_text(child, source)
                elif child.type == "nested_namespace_specifier":
                    target_namespace = _node_text(child, source)
            if alias_name and target_namespace:
                aliases[alias_name] = target_namespace
    return aliases


def _cpp_namespace_names(root: "tree_sitter.Node", source: bytes) -> set[str]:
    """Every segment of every namespace a file defines (``namespace a::b {``
    is ``a`` and ``b``)."""
    names: set[str] = set()
    for node in iter_tree(root):
        if node.type == "namespace_definition":
            name = node.child_by_field_name("name")
            if name is not None:
                names.update(_node_text(name, source).split("::"))
    return names


def _cpp_import_scope(
    root: "tree_sitter.Node", source: bytes, unit: Optional[str],
) -> tuple[ImportScope, frozenset[str]]:
    """The file's import table (ADR-0064) and the namespace names it declares.

    A table of NAMESPACES with ``own_namespace=None``: C++ namespaces nest and
    reopen, and a name is looked up from the innermost enclosing scope out
    (C#'s rule, ``type_visibility``). ``library_names_screened`` is
    ``LIBRARY_NAMES_SCREENED``, OFF: with the shared name step on, a call on
    an interface the tree does not declare is bound to its one
    implementation (the constant says more). What fills it:

    - ``using namespace N;`` / ``using namespace a::b;`` brings every name of
      the namespace into scope: ``add_open_wildcard``;
    - ``using N::f;`` (a using-declaration at file or namespace scope) binds
      one name: ``add_named(module="N", name="f")``; one inside a class body
      is a member's (``using Base::m;``), not an import, and is left out;
    - ``namespace X = A::B;`` (and ``namespace x = y;``) aliases a namespace:
      ``add_named(module="A", name="B", alias="X")``, which the declared-name
      rule expands where ``X`` is written as an owner;
    - an unnamed namespace, and a ``static`` function or variable at
      namespace scope, are the file's own (``_cpp_unit``): C++ makes the
      unnamed namespace's members visible in its enclosing namespace by an
      implied using-directive, ``add_open_wildcard("<enclosing>::<unit>")``.

    The table is the file's own: a using-directive or -declaration in a
    HEADER the file includes is in scope in the file too, and is not added.
    A directive is read file-wide, where C++
    scopes one inside a namespace or function body to that block. A leading
    ``::`` is dropped. Type aliases (``using T = X;``, ``typedef``) name a
    type, not a namespace, and are not read.

    The second answer is every namespace name this file declares (each
    segment of a namespace definition, an alias, a using-directive's target):
    a qualifier made only of them names a namespace (``report_call`` in the
    edge pass)."""
    scope = ImportScope(library_names_screened=LIBRARY_NAMES_SCREENED)
    namespaces = _cpp_namespace_names(root, source)
    for node in iter_tree(root):
        if node.type == "namespace_definition":
            if node.child_by_field_name("name") is None and unit is not None:
                scope.add_open_wildcard("::".join(
                    [*_cpp_scope_chain(node, source, anonymous=unit), unit],
                ))
        elif (
            unit is not None and node.type in ("function_definition", "declaration")
            and _cpp_internal(node, source)
        ):
            chain = _cpp_scope_chain(node, source, anonymous=unit)
            if unit not in chain:
                scope.add_open_wildcard("::".join([*chain, unit]))
        elif node.type == "namespace_alias_definition":
            alias = node.child_by_field_name("name")
            target = next((
                c for c in node.children[2:]
                if c.type in ("namespace_identifier", "nested_namespace_specifier")
            ), None)
            if alias is not None and target is not None:
                module, _, name = _cpp_strip_template_args(
                    _node_text(target, source),
                ).rpartition("::")
                scope.add_named(module=module, name=name, alias=_node_text(alias, source))
                namespaces.add(_node_text(alias, source))
        elif node.type == "using_declaration":
            target = next((
                c for c in node.children
                if c.type in ("identifier", "qualified_identifier")
            ), None)
            if target is None:  # pragma: no cover - the grammar always names one
                continue
            written = _cpp_strip_template_args(_node_text(target, source))
            if any(c.type == "namespace" for c in node.children):
                scope.add_open_wildcard(written)
                namespaces.update(written.split("::"))
            elif _cpp_using_binds(node):
                module, _, name = written.rpartition("::")
                scope.add_named(module=module, name=name)
    return scope, frozenset(namespaces)


def _cpp_using_binds(node: "tree_sitter.Node") -> bool:
    """Whether a ``using_declaration`` binds a name for the file: ``using
    N::f;`` at file or namespace scope, not a using-directive (``using
    namespace N;``) and not a member's (``using Base::m;`` in a class)."""
    return (
        not any(c.type == "namespace" for c in node.children)
        and node.parent is not None and node.parent.type != "field_declaration_list"
    )


def _cpp_type_names(root: "tree_sitter.Node", source: bytes) -> FileTypeNames:
    """What the file's using-declarations make a type name mean in a hashed
    parameter type (WI-korur, decision C10): ``using std::string;`` binds
    ``string`` to ``std::string``, so ``f(string)`` and ``f(std::string)``
    hash alike, the rule C#, Java and Rust hash with (``FileTypeNames``). A
    name bound to two paths in one file is bound to neither."""
    bindings: list[tuple[str, str]] = []
    for node in iter_tree(root):
        if node.type != "using_declaration" or not _cpp_using_binds(node):
            continue
        target = next((
            c for c in node.children if c.type in ("identifier", "qualified_identifier")
        ), None)
        if target is None:  # pragma: no cover - the grammar always names one
            continue
        written = _cpp_strip_template_args(_node_text(target, source))
        bindings.append((written.rpartition("::")[2], written))
    return file_type_names(bindings, separator="::")


def _cpp_hashed_parameters(meta: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """``meta`` with each parameter type written through the file's
    using-declarations (``canonical_type_names`` inside the file's
    ``resolving_type_names`` block), for the stable id only: what
    ``meta["parameters"]`` shows stays as written."""
    if not meta or not isinstance(meta.get(PARAMETERS_KEY), list):
        return meta
    entries: list[Any] = []
    for entry in meta[PARAMETERS_KEY]:
        if isinstance(entry, dict) and isinstance(entry.get("type"), str):
            entry = {**entry, "type": canonical_type_names(entry["type"])}
        entries.append(entry)
    return {**meta, PARAMETERS_KEY: entries}


def _get_enclosing_class(
    node: "tree_sitter.Node", source: bytes, *, hashed: bool = False,
    ancestors: Optional[CFamilyAncestors] = None,
) -> str | None:
    """Walk up the AST to find the enclosing class / struct / union name.

    A class declared under a qualified name (``class OnlineStream::Impl``) is
    named as declared (``_cpp_type_name``), so its members are
    ``OnlineStream::Impl::m`` -- the name an out-of-line definition of the
    same member already has -- and a union owns its members (INV-tohuj).
    ``hashed``: the name a stable id hashes (``_cpp_type_name``).
    """
    for parent in c_family_around(node, ancestors):
        if parent.type in _CPP_CLASS_SPECIFIERS:
            name = _cpp_type_name(parent, source, hashed=hashed)
            if name is not None:
                return name
    return None


#: googletest's macros that define a test as a member function of a class
#: DERIVED from the fixture their first argument names (``TEST`` is not one:
#: its first argument names a suite, no class).
_GTEST_FIXTURE_MACROS = frozenset({"TEST_F", "TEST_P", "TYPED_TEST", "TYPED_TEST_P"})


def _cpp_gtest_fixture(
    node: "tree_sitter.Node", source: bytes, ancestors: CFamilyAncestors,
) -> Optional[str]:
    """The fixture class of the googletest test body ``node`` is in, or None.

    ``TEST_F(Fixture, Name) { Reopen(); }`` expands to a member function of a
    class derived from ``Fixture``, so a bare call in the body is asked of
    ``Fixture`` and its bases like a call in any member function. The grammar
    reads the unexpanded macro as a function named ``TEST_F`` whose first
    parameter's type is the fixture: that spelling is what is read here.
    Without it such a call has no class to ask.
    """
    parent = next((a for a in ancestors(node) if a.type == "function_definition"), None)
    declarator = parent.child_by_field_name("declarator") if parent is not None else None
    if declarator is None or declarator.type != "function_declarator":
        return None
    name = declarator.child_by_field_name("declarator")
    parameters = declarator.child_by_field_name("parameters")
    if (
        name is None or parameters is None or not parameters.named_children
        or _node_text(name, source) not in _GTEST_FIXTURE_MACROS
    ):
        return None
    fixture = parameters.named_children[0].child_by_field_name("type")
    return _node_text(fixture, source) if fixture is not None else None


def _resolve_cpp_field_chain(
    receiver_node: "tree_sitter.Node",
    source: bytes,
    registry: dict[str, dict[str, str]],
    owner: Optional[str],
) -> str | None:
    """Walk a ``this->field->field`` chain and resolve to the final type.

    Decomposes nested ``field_expression`` nodes leaf-to-root, validates
    the root is ``this``, then walks root-to-leaf through the registry from
    the caller's class (``_cpp_owner_class``: its class body, or the
    qualifier of an out-of-class definition), read against the registry's
    classes by ``_cpp_class_key``. The result is a TYPE NAME as the field
    declaration wrote it, which the caller reports as ``receiver_type_hint``.
    """
    enclosing_type = _cpp_class_key(owner, registry) if owner else None
    if enclosing_type is None:
        return None

    # Decompose: walk field_expression chain leaf-to-root
    segments: list[str] = []
    node = receiver_node
    while node.type == "field_expression":
        field_node = node.child_by_field_name("field")
        if field_node is None:  # pragma: no cover — tree-sitter guarantees field
            return None
        segments.append(_node_text(field_node, source))
        argument = node.child_by_field_name("argument")
        if argument is None:  # pragma: no cover — tree-sitter guarantees argument
            return None
        node = argument

    # Root must be "this"
    if node.type != "this":
        return None

    # Reverse to walk root-to-leaf
    segments.reverse()

    # Walk through registry
    current_type = enclosing_type
    for field_name in segments:
        key = _cpp_class_key(_cpp_strip_template_args(current_type), registry)
        fields = registry.get(key) if key is not None else None
        if fields is None:
            return None
        next_type = fields.get(field_name)
        if next_type is None:
            return None
        current_type = next_type

    return current_type


#: Namespaces whose qualified calls name a MODULE the catalogue keys on.
#:
#: cpp.yaml rows std::cout / std::cerr / std::cin under ``module: std``, and
#: the ATTRIBUTE path emits ``std``; the CALL path adds the namespace to the
#: file's #include list, since from the list alone (``iostream,fstream,string``
#: for ``std::getline(...)``) no ``std`` row could match. (WI-bapuk) Keyed here rather than derived because an arbitrary namespace is a PROJECT's,
#: and writing it into the module slot would be a present-but-wrong hint -- the
#: INV-kotob shape, worse than untyped.
_CPP_CATALOGUE_NAMESPACES: frozenset[str] = frozenset({"std"})

#: Which ARGUMENT of a C++ stream read carries the stream (WI-bapuk).
#:
#: ``std::getline(stream, str)`` takes it FIRST, unlike C's ``fgets``, which is
#: why this is a separate table from ``_C_STREAM_ARG_INDEX`` rather than an
#: import of it: same mechanism, different argument order, and one table
#: serving both would have to encode the language too.
_CPP_STREAM_ARG_INDEX: dict[str, int] = {"getline": 0}

#: Expressions naming a standard stream.
_CPP_STD_STREAM_EXPRS: frozenset[str] = frozenset({"std::cin", "cin"})

#: Declared types that name a filesystem stream.
_CPP_PATH_STREAM_TYPES: frozenset[str] = frozenset({
    "ifstream", "fstream", "ofstream",
})

#: Declared types over an in-process buffer.
_CPP_MEMORY_STREAM_TYPES: frozenset[str] = frozenset({
    "istringstream", "ostringstream", "stringstream", "istrstream",
})


def _cpp_short_type(text: str) -> str:
    """Last ``::`` component of a type spelling, template arguments stripped."""
    return text.strip().split("<", 1)[0].strip().rsplit("::", 1)[-1]


def _cpp_classify_stream_text(text: str) -> Optional[str]:
    """``io_target_kind`` for an expression that names a stream, or None.

    ONE PLACE, so an inline ``std::getline(std::cin, s)`` and a resolved
    declaration cannot drift into disagreeing -- the same reason
    ``_c_classify_stream_text`` is one place.
    """
    stripped = text.strip()
    if stripped in _CPP_STD_STREAM_EXPRS:
        return "std_stream"
    return None


#: Declarator wrappers between a declaration and the name it declares.
_CPP_NAME_DECLARATOR_WRAPPERS = frozenset({
    "init_declarator", "pointer_declarator", "reference_declarator",
    "function_declarator",
})


def _cpp_declared_name(declarator: "tree_sitter.Node", source: bytes) -> Optional[str]:
    """The identifier a declarator declares, through ``*`` / ``&`` / ``= v`` /
    the most-vexing-parse ``function_declarator`` (``std::ifstream in(p)``)."""
    node: Optional["tree_sitter.Node"] = declarator
    while node is not None and node.type in _CPP_NAME_DECLARATOR_WRAPPERS:
        node = node.child_by_field_name("declarator") or next(
            (c for c in node.named_children
             if c.type == "identifier" or c.type in _CPP_NAME_DECLARATOR_WRAPPERS),
            None)
    return _node_text(node, source) if node is not None and node.type == "identifier" else None


@lru_cache(maxsize=8)
def _cpp_body_declarations(
    body: "tree_sitter.Node", source: bytes,
) -> dict[str, list[tuple[int, Optional["tree_sitter.Node"]]]]:
    """Each name a function body declares: the line and the type node of its
    declarations, of two on one line the first written last. Read once for a
    body, which every receiver and stream argument in it asks about."""
    found: dict[str, list[tuple[int, Optional["tree_sitter.Node"]]]] = {}
    stack = [body]
    while stack:
        cur = stack.pop()
        stack.extend(cur.children)
        if cur.type != "declaration":
            continue
        for declarator in cur.children_by_field_name("declarator"):
            declared = _cpp_declared_name(declarator, source)
            if declared is not None:
                found.setdefault(declared, []).append(
                    (cur.start_point[0], cur.child_by_field_name("type")))
    return found


def _cpp_declared_type_node(
    node: "tree_sitter.Node", source: bytes, name: str, *, parameters: bool,
    ancestors: Optional[CFamilyAncestors] = None,
) -> Optional["tree_sitter.Node"]:
    """The type node of *name*'s nearest declaration before *node* in the
    enclosing function, then (``parameters``) of the parameter so named."""
    around = c_family_around(node, ancestors)
    function = next((a for a in around if a.type == "function_definition"), None)
    if function is None:
        return None
    use_line = node.start_point[0]
    best_line = -1
    best: Optional["tree_sitter.Node"] = None
    body = function.child_by_field_name("body")
    for line, type_node in _cpp_body_declarations(body, source).get(name, ()) if body is not None else ():
        if best_line <= line <= use_line:
            best, best_line = type_node, line
    if best is not None or not parameters:
        return best
    declarator = function.child_by_field_name("declarator")
    while declarator is not None and declarator.type != "function_declarator":
        declarator = declarator.child_by_field_name("declarator")
    params = declarator.child_by_field_name("parameters") if declarator is not None else None
    for param in params.named_children if params is not None else []:
        inner = param.child_by_field_name("declarator")
        if inner is not None and _cpp_declared_name(inner, source) == name:
            return param.child_by_field_name("type")
    return None


def _cpp_declared_type_kind(
    node: "tree_sitter.Node", source: bytes, name: str,
) -> Optional[str]:
    """``io_target_kind`` from the DECLARED TYPE of *name*, or None.

    C++ WRITES THE TYPE DOWN, so this reads it rather than chasing a value
    origin the way c and go must. ``std::ifstream in(p);`` is the most-vexing-
    parse shape -- a ``declaration`` whose type field is ``std::ifstream`` and
    whose declarator is a ``function_declarator`` -- and ``std::ifstream in =
    std::ifstream(p);`` is an ``init_declarator`` under the same declaration, so
    both reach the same type node.

    Scoped to the enclosing function and to DECLARATIONS, so a parameter
    (``std::istream& is``) answers nothing: an istream may be a file, a pipe or
    a buffer, and INV-zumin's rule is one answer per call site or none.
    """
    type_node = _cpp_declared_type_node(node, source, name, parameters=False)
    if type_node is None:
        return None
    short = _cpp_short_type(_node_text(type_node, source))
    if short in _CPP_PATH_STREAM_TYPES:
        return "host_path"
    if short in _CPP_MEMORY_STREAM_TYPES:
        return "in_memory"
    return None


#: Smart pointers: ``->`` reaches the pointee, ``.`` the pointer itself.
_CPP_SMART_POINTERS = frozenset({"unique_ptr", "shared_ptr", "weak_ptr", "auto_ptr"})


def _cpp_class_of_type(
    type_node: "tree_sitter.Node", source: bytes, *, arrow: bool,
) -> Optional[str]:
    """The type a declared type names for a member call made with ``->``
    (``arrow``) or ``.`` (WI-lamij), AS WRITTEN: ``Model``, ``ns::Model``,
    ``Box<int>`` (``Model*`` is ``Model``; the pointer is in the declarator;
    ``class ns::Model *m`` is ``ns::Model``).
    The pointee of a smart pointer reached by ``->``; the smart pointer itself
    for its own ``.`` member (``p.reset()`` is ``std::unique_ptr``'s, a library
    type); None for ``auto`` or a primitive. Which declaration the written
    name means is the linkers' question (ADR-0064): the namespace written is
    kept for it."""
    if type_node.type in _CPP_CLASS_SPECIFIERS and not any(
        c.type == "field_declaration_list" for c in type_node.children
    ):
        # An elaborated type specifier (``class zmq::socket_base_t *s``):
        # the name it writes.
        name = type_node.child_by_field_name("name")
        return _cpp_class_of_type(name, source, arrow=arrow) if name is not None else None
    if type_node.type not in ("type_identifier", "qualified_identifier", "template_type"):
        return None
    last = type_node
    while last.type == "qualified_identifier":
        inner = last.child_by_field_name("name")
        if inner is None:  # pragma: no cover - a qualified name always names one
            break
        last = inner
    outer = last.child_by_field_name("name") if last.type == "template_type" else None
    if arrow and outer is not None and _node_text(outer, source) in _CPP_SMART_POINTERS:
        args = last.child_by_field_name("arguments")
        desc = _find_child_by_type(args, "type_descriptor") if args is not None else None
        pointee = desc.child_by_field_name("type") if desc is not None else None
        return _cpp_class_of_type(pointee, source, arrow=False) if pointee is not None else None
    return "".join(_node_text(type_node, source).split())


def _cpp_owner_class(
    node: "tree_sitter.Node", source: bytes, function: Optional[Symbol],
    ancestors: Optional[CFamilyAncestors] = None,
) -> Optional[str]:
    """The class a member function belongs to: the class body it sits in, or,
    defined out of line (``int Tts::Run()``), the qualifier of its name."""
    enclosing = _get_enclosing_class(node, source, ancestors=ancestors)
    if enclosing is not None:
        return enclosing
    if function is not None and function.kind == "method" and "::" in function.name:
        # The whole qualifier: ``OnlineStream::Impl`` for
        # ``OnlineStream::Impl::Out``; ``_cpp_class_key`` reads it against the
        # classes the run knows, longest suffix first (``ns::Tts`` -> ``Tts``).
        return _cpp_owner_name(function.name)
    return None


def _cpp_class_key(owner: str, known: Any) -> Optional[str]:
    """The longest ``::``-suffix of ``owner`` that ``known`` holds, or None:
    ``ns::Tts`` is the class ``Tts`` when no class is named ``ns::Tts``."""
    parts = _cpp_segments(owner)
    for start in range(len(parts)):
        key = "::".join(parts[start:])
        if key in known:
            return key
    return None


def _cpp_receiver_class(
    call: "tree_sitter.Node",
    receiver: "tree_sitter.Node",
    source: bytes,
    owner_class: Optional[str],
    field_types: dict[str, dict[str, str]],
    ancestors: Optional[CFamilyAncestors] = None,
) -> Optional[str]:
    """The type an explicit identifier receiver is declared as, or None
    (WI-lamij): a local or parameter of the enclosing function first (C++'s
    own scoping), as written (``_cpp_class_of_type``), then a field of the
    caller's class from ``class_field_types``, which already unwraps
    ``unique_ptr<T>`` / ``T*`` to ``T``."""
    function = call.child_by_field_name("function")
    operator = function.child_by_field_name("operator") if function is not None else None
    arrow = operator is not None and _node_text(operator, source) == "->"
    name = _node_text(receiver, source)
    declared = _cpp_declared_type_node(call, source, name, parameters=True, ancestors=ancestors)
    if declared is not None:
        return _cpp_class_of_type(declared, source, arrow=arrow)
    key = _cpp_class_key(owner_class, field_types) if owner_class else None
    return field_types[key].get(name) if key is not None else None


def _cpp_stream_target_kind(
    call_node: "tree_sitter.Node", source: bytes, callee: str,
) -> Optional[str]:
    """``io_target_kind`` for a C++ stream read, or None to stay silent.

    Returns None for everything not provable -- a parameter, a field, a stream
    from a function this file does not declare. An unstamped edge falls to
    the catalogue's first-declared row.
    """
    index = _CPP_STREAM_ARG_INDEX.get(_cpp_short_type(callee))
    if index is None:
        return None
    args = call_node.child_by_field_name("arguments")
    if args is None:  # pragma: no cover - a call always carries arguments
        return None
    actual = [c for c in args.children if c.is_named]
    if index >= len(actual):
        return None
    arg_text = _node_text(actual[index], source)
    direct = _cpp_classify_stream_text(arg_text)
    if direct is not None:
        return direct
    bare = arg_text.strip()
    if not bare.isidentifier():
        return None
    return _cpp_declared_type_kind(call_node, source, bare)


def _cpp_bare_value_is_a_member(
    node: "tree_sitter.Node",
    target: Symbol,
    current_function: Symbol,
    file_path: str,
) -> bool:
    """Whether a BARE value identifier is (likely) a class member, not ``target``.

    C++ spells a member function as a value ``&C::m``, so a bare name never
    names one; in a member function a bare value is usually a DATA member of
    that name. Neither side always says so: a class declared with an export
    macro (``class APT_PUBLIC pkgCache::RlsFileIterator { ... }``) parses with
    no class at all, its inline members come out as free ``function`` symbols
    (INV-tohuj's family), and apt's ``return Origin;`` (a data member) would
    bind one. So:

    - in code tree-sitter misread (:func:`_cpp_in_a_misread_region`) a bare
      value is never taken -- apt's export-macro classes put data members and
      accessors side by side in such regions, same file or not;
    - in MEMBER context -- a method, a ``X::f`` definition, code inside a
      class body -- only a function of this same file is taken: x265's
      ``CUData::initialize`` storing its file's ``bcast64`` is kept, a data
      member that shares a name with another file's function is not. The cost
      is a member storing another file's free function: x265's
      ``hpelcomp = sad;`` (a template in pixel.cpp) is not linked.
    """
    if _cpp_in_a_misread_region(node):
        return True
    member_context = current_function.kind == "method" or "::" in current_function.name
    current = node.parent
    while current is not None and not member_context:
        member_context = current.type in (
            "class_specifier", "struct_specifier", "field_declaration_list",
        )
        current = current.parent
    return member_context and target.path != file_path


#: Block parents that mean a file-scope ``{ ... }`` -- a class body tree-sitter
#: could not read as one (C++ has no file-scope blocks).
_CPP_FILE_SCOPE_PARENTS: frozenset[str] = frozenset({
    "translation_unit", "preproc_ifdef", "preproc_if", "preproc_else",
    "preproc_elif", "preproc_elifdef",
})


def _cpp_in_a_misread_region(node: "tree_sitter.Node") -> bool:
    """Whether ``node`` sits in code tree-sitter could not read as written,
    where a bare name is as likely a member as anything (apt's export-macro
    classes, ``class APT_PUBLIC X { ... }``): an ERROR; a function definition
    inside another (C++ has no nested functions); an access label
    (``public:``) read as a statement label; or a block at file scope. An
    ERROR beyond the enclosing definition is not evidence: that definition
    parsed."""
    definitions = 0
    current = node.parent
    while current is not None:
        # An ERROR counts only where no well-formed definition stands between
        # it and ``node``: x265 files carry a file-level ERROR (macros around
        # a namespace) over functions that parsed cleanly beneath it.
        if current.type == "ERROR" and definitions == 0:
            return True
        if current.type == "function_definition":
            definitions += 1
            if definitions > 1:
                return True
        if current.type == "labeled_statement":
            label = current.child_by_field_name("label")
            if label is not None and label.text in (b"public", b"protected", b"private"):
                return True
        if (
            current.type == "compound_statement"
            and current.parent is not None
            and current.parent.type in _CPP_FILE_SCOPE_PARENTS
        ):
            return True
        current = current.parent
    return False


def _cpp_in_array_table(node: "tree_sitter.Node") -> bool:
    """Whether ``node`` is an element of an ARRAY initialiser -- the
    dispatch-table pass's, which links it from the table (META-mino)."""
    current = node.parent
    while current is not None and current.type in ("initializer_list", "initializer_pair"):
        current = current.parent
    if node.parent is None or node.parent.type not in ("initializer_list", "initializer_pair"):
        return False
    if current is None or current.type != "init_declarator":
        return False
    declarator = current.child_by_field_name("declarator")
    return declarator is not None and c_family_array_declarator(declarator) is not None


def _extract_edges_from_tree(
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    rel_path: str,
    local_symbols: dict[str, Symbol],
    global_symbols: dict[str, Symbol],
    run: AnalysisRun,
    resolver: NameResolver,
    namespace_aliases: dict[str, str] | None = None,
    field_type_registry: dict[str, dict[str, str]] | None = None,
    *,
    file_symbols: list[Symbol],
    import_scopes: dict[str, ImportScope] | None = None,
    include_closure: IncludeClosure | None = None,
    run_namespaces: "frozenset[str] | set[str]" = frozenset(),
    table_symbols: list[Symbol] | None = None,
    constructed_parts: Optional[dict[str, Optional[_CppConstructedParts]]] = None,
    templates: Optional[_CppTemplateMembers] = None,
) -> list[Edge]:
    """Extract include, call, and instantiation edges from a parsed tree.

    Uses iterative traversal to avoid RecursionError on deeply nested code.

    Args:
        namespace_aliases: Mapping of alias -> qualified_namespace for path_hint (ADR-0007)
        field_type_registry: Class field types for chained ``this->`` resolution.
        file_symbols: Every symbol of this file (``file_symbols()``). The
            definition an edge is drawn from is found in it by POSITION
            (INV-midag, WI-saduj); ``local_symbols`` keeps one symbol per name,
            so of ``P::run``/``Q::run`` or two overloads it would draw every
            edge from the last. Required, so no caller can fall back to that
            view.
        import_scopes: Where the file's import table (``_cpp_import_scope``)
            is put, keyed by the file's path as ``Symbol.path`` spells it.
        run_namespaces: Every namespace name the run's files define
            (``CppAnalyzer._namespaces``).
        include_closure: The run's include graph
            (``CppAnalyzer._include_closure``). Without one the file's own
            directory stands in for the repository.
        constructed_parts: What each class's constructors construct, by
            the class's qualified name (``CppAnalyzer._constructed_parts``):
            a constructor, or a class that declares none, reports the
            construction of its bases and object members
            (``construct_parts``).
        templates: The run's class templates (``CppAnalyzer._templates``),
            asked which specialization a call reaches
            (``report_template_call``).
    """
    if namespace_aliases is None:
        namespace_aliases = {}  # pragma: no cover - always passed by caller
    # Only callables: a struct defined in a function's return type
    # (``struct S {..} f() {..}``) starts at the same position as the definition.
    decl_index = symbols_at([s for s in file_symbols if s.kind in ("function", "method")])
    type_index = symbols_at([s for s in file_symbols if s.kind in ("class", "struct")])
    parts_by_class = constructed_parts or {}
    edges: list[Edge] = []
    _caller_path = str(file_path)
    file_id = _make_file_id(str(file_path))
    # INV-bamij: the walk's context at the root, so a call in no function (a
    # global initialiser, a lambda bound to a global) is anchored on the file
    # instead of being dropped.
    file_anchor = file_anchor_symbol("cpp", str(file_path), PASS_ID, run.execution_id)

    # The headers this file can see, so the unresolved-call emit path can
    # attribute calls to them (WI-rupik / WI-mafik). Without this,
    # ``std::printf(...)`` after ``#include <cstdio>`` produces a dst with no
    # header context.
    #
    # EVERY header the file can see, not its own angle includes (INV-zikul).
    # The coverage gate reads the slot as the complete list of a call's
    # possible homes (INV-zimud), so a header left out is a false all-clear:
    # a file including ``<cstdint>`` and ``"util.h"`` (which includes
    # ``<cstdio>``) must carry ``cstdio`` too, or ``fopen(p, "w")`` reads as
    # ``cstdint``'s, the module filter refuses the stdio row, and the gate
    # passes. Same mechanism as c.py; see ``include_closure`` for what an
    # unfound header contributes.
    if include_closure is None:
        include_closure = IncludeClosure(file_path.parent)
    visible_headers = include_closure.stamp(file_path, source, transitive_in_repo=False)
    # The file's import table (ADR-0064): its using-directives, using-
    # declarations and namespace aliases (``_cpp_import_scope``), handed to
    # the linkers by ``CppAnalyzer.analyze``. A using-directive also names
    # the module slot of an unresolved call (WI-bapuk: `using namespace std;`
    # makes an UNQUALIFIED `getline(cin, s)` resolvable in std).
    unit = _cpp_unit(rel_path)
    scope, file_namespaces = _cpp_import_scope(tree.root_node, source, unit)
    if import_scopes is not None:
        import_scopes[str(file_path)] = scope
    using_namespaces = [
        n for n in scope.wildcard_modules if n in _CPP_CATALOGUE_NAMESPACES
    ]
    # Imported here, as c.py imports it: the catalogue is loaded on first use.
    from hypergumbo_core.io_boundary import declared_by_an_included_header
    # The definitions of this file by their declared name, for a member
    # function's call of its own class's member (``own_member``).
    own_definitions: dict[str, list[Symbol]] = {}
    for _s in file_symbols:
        if _s.kind in ("function", "method") and _s.qualified_name:
            own_definitions.setdefault(_s.qualified_name, []).append(_s)

    def choose(
        group: list[Symbol], call: "tree_sitter.Node", caller: Symbol,
    ) -> Optional[tuple[Optional[Symbol], tuple[Symbol, ...]]]:
        """One of ``group`` (definitions of one declared name in this file)
        by the call's argument count, as ``(symbol, ())``. Several the count
        cannot separate are a tie, ``(None, admitted)`` (ADR-0064 ruling 4),
        except ``#if`` alternatives of one function (WI-hilum), of which the
        first is the one; none that takes the count: one definition stands,
        several are not chosen among (``None``)."""
        arity = _cpp_call_arity(call)
        choice = choose_overload([group], arity)
        if choice.ambiguous and any(c.id == caller.id for c in choice.admitted):
            # ADR-0064's rule for a call of its own name (``best_by_arity``'s
            # ``caller_id``): among definitions that take the call, the one it
            # is written in is left out when another remains; an overload
            # calling its name delegates to a sibling, and is never among a
            # tie's candidates.
            choice = choose_overload(
                [[c for c in choice.admitted if c.id != caller.id]], arity,
            )
        if choice.symbol is None:
            return (group[0], ()) if len(group) == 1 else None
        if choice.ambiguous and not _alternatives_of_one_function(choice.admitted):
            return None, choice.admitted
        return choice.symbol, ()

    def own_member(
        caller: Symbol, call: "tree_sitter.Node", short: str,
    ) -> Optional[tuple[Optional[Symbol], tuple[Symbol, ...]]]:
        """The member ``short`` of the caller's own class that THIS file
        defines (``choose``). C++ looks a bare name up in the class of the
        member function it is written in before any namespace
        ([basic.lookup.unqual]); the class is the one the caller is declared
        in, which the caller's own declared name gives (its class body, or
        the qualifier of an out-of-class definition). A member another file
        defines, or an inherited one, is the linkers' (``enclosing_class``)."""
        if caller.kind != "method" or not caller.qualified_name:
            return None
        owner = _cpp_owner_name(caller.qualified_name)
        group = own_definitions.get(f"{owner}::{short}", []) if owner else []
        return choose(group, call, caller) if group else None

    def own_internal(
        caller: Symbol, call: "tree_sitter.Node", short: str,
    ) -> Optional[tuple[Optional[Symbol], tuple[Symbol, ...]]]:
        """The function ``short`` of internal linkage (a ``static`` or an
        unnamed namespace's, ``_cpp_unit``) that THIS file defines in a
        namespace around the caller. Only this file sees it, and C++ forbids
        another declaration of that name and signature beside it, so it is
        the callee where it is the nearest: the caller's namespaces are
        searched from the innermost out, and a scope where this file defines
        the name with external linkage ends the search (that call is the
        linkers'). A nearer declaration in ANOTHER file is not seen here."""
        if unit is None or not caller.qualified_name:
            return None
        parts = _cpp_segments(caller.qualified_name)[:-1]
        for end in range(len(parts), -1, -1):
            prefix = "::".join(parts[:end])
            plain = f"{prefix}::{short}" if prefix else short
            hidden = f"{prefix}::{unit}::{short}" if prefix else f"{unit}::{short}"
            found = own_definitions.get(plain, []) + own_definitions.get(hidden, [])
            if found:
                return choose(found, call, caller) if all(unit in (f.qualified_name or "") for f in found) else None
        return None

    def construct_parts(
        constructor: Symbol, parts: _CppConstructedParts,
        definition: "tree_sitter.Node",
    ) -> None:
        """The constructions a constructor makes before its body (WI-rosog):
        each base and object member the initializer list names, with its
        arguments, at the initializer's line; every other base and object
        member at the definition's line, by default (or by its braced
        default member initializer); a defaulted copy or move constructor
        passes each its one argument. A delegating constructor (``D() :
        D(1)``) constructs its own class and leaves the rest to the one it
        delegates to. Each is the ``instantiates`` stub a declaration ``T x;``
        gets, for a type the run declares a class or struct of, so the
        linkers bind it and ``construction.initializer_hops`` reaches the
        constructors. ``constructor`` is the class itself for the implicit
        constructor of a class that declares none (``definition`` is the
        class)."""
        line = definition.start_point[0] + 1
        defaulted = _find_child_by_type(definition, "default_method_clause") is not None
        implicit_arguments = (
            len((constructor.meta or {}).get(PARAMETERS_KEY) or ()) if defaulted else 0
        )
        own = (constructor.qualified_name or "").rpartition("::")[2]
        made: set[tuple[str, Optional[int], int]] = set()

        def construct(written: str, arguments: Optional[int], at: int) -> None:
            constructed = global_symbols.get(written.rsplit("::", 1)[-1])
            if constructed is None or constructed.kind not in ("class", "struct"):
                return
            if (written, arguments, at) not in made:
                made.add((written, arguments, at))
                edges.append(make_unresolved_edge(
                    "cpp", constructor.id, written, at, PASS_ID, run.execution_id,
                    instantiates=True, argument_count=arguments,
                ))

        named: set[str] = set()
        initializers = _find_child_by_type(definition, "field_initializer_list")
        for init in initializers.named_children if initializers is not None else ():
            if init.type != "field_initializer":
                continue
            target, args = init.named_children[0], init.named_children[-1]
            written = _cpp_strip_template_args(_node_text(target, source))
            short = written.rsplit("::", 1)[-1]
            arguments = _cpp_argument_count(args)
            at = init.start_point[0] + 1
            if short == own:
                construct(written, arguments, at)
                return  # delegating: the target constructor does the rest
            if written in parts.fields:
                named.add(written)
                for member, member_type, _default in parts.members:
                    if member == written:
                        construct(member_type, arguments, at)
            elif any(base.rsplit("::", 1)[-1] == short for base in parts.bases):
                named.add(short)
                construct(written, arguments, at)
        for base in parts.bases:
            if base.rsplit("::", 1)[-1] not in named:
                construct(base, implicit_arguments, line)
        for member, member_type, default in parts.members:
            if member not in named and default is not None:
                construct(member_type, implicit_arguments if defaulted else default, line)

    def stub(
        caller: Symbol, call: "tree_sitter.Node", written: str, name: str, *,
        method: bool = False, **facts: Any,
    ) -> None:
        """Report a call with its facts (ADR-0064): the linkers decide. An
        untyped call on a receiver (``method``) names no module: its home is
        the receiver's type, which no header names. Any other call carries
        the headers the file can see (WI-rupik / INV-zikul), with ``std``
        when the call or a using-directive names it (WI-bapuk)."""
        namespace = written.split("::")[0] if "::" in written else ""
        _slots: list[str] = []
        if namespace in _CPP_CATALOGUE_NAMESPACES:
            _slots.append(namespace)
        elif not namespace:
            _slots.extend(using_namespaces)
        # ONLY when the file HAS includes. With none, the slot stays the
        # `external` SENTINEL, and that sentinel is load-bearing: it is what
        # enables `lookup_with_module`'s SHORT-NAME FALLBACK. Naming `std`
        # there asserts a module the catalogue keys nothing under -- cpp.yaml
        # files chrono under `std::chrono::system_clock`, not `std` -- so the
        # fallback would switch off and the classification be DELETED.
        _slots = _slots + list(visible_headers) if visible_headers and not method else []
        # Two or more homes are stored once and named by a handle, so a long
        # list is not repeated in every id, label and dst (INV-jahuf).
        module_hint = module_slot(_slots) if _slots else "external"
        if (
            not method and written == name and not facts.get("qualifier")
            and declared_by_an_included_header("cpp", name, visible_headers)
        ):
            # A bare call of a name a header the file sees declares in the
            # global namespace: where the linkers' walk reaches that
            # namespace, the header's declaration is the callee unless this
            # file defines the name (``ImportScope.library_globals``, the
            # WI-rimon rule that c.py applies in its own lookup).
            scope.library_globals.add(name)
        edge = make_unresolved_edge(
            "cpp", caller.id, name, call.start_point[0] + 1, PASS_ID, run.execution_id,
            module_hint=module_hint,
            call_construct="method" if method else None,
            argument_count=_cpp_call_arity(call),
            **facts,
        )
        target_kind = _cpp_stream_target_kind(call, source, written)
        if target_kind is not None:
            # Rebuilt, not indexed: Edge.meta is Optional and `meta[k] = v` on
            # it is the mypy ratchet's `index` code.
            edge.meta = {**(edge.meta or {}), "io_target_kind": target_kind}
        edges.append(edge)

    def get_callee_name(node: "tree_sitter.Node") -> Optional[str]:
        """Extract the function name being called from a call_expression.

        Handles plain calls, qualified calls, field (method) calls,
        and template instantiation variants of each:
          - process<int>(42)       -> template_function -> identifier
          - obj.get<int>()         -> field_expression -> template_method -> field_identifier
          - obj.template get<T>()  -> the same, inside a dependent_name
          - obj.Base::get()        -> field_expression -> qualified_identifier: Base::get
          - NS::make<T>()          -> qualified_identifier (contains template_function)
        """
        # Check for field_expression (obj.method() or obj.method<T>())
        field_expr = _find_child_by_type(node, "field_expression")
        if field_expr:
            # Plain method: field_identifier is a direct child
            field_ident = _find_child_by_type(field_expr, "field_identifier")
            if field_ident:
                return _node_text(field_ident, source)
            # Template method: field_expression -> template_method -> field_identifier
            tmpl_method = _find_child_by_type(
                _find_child_by_type(field_expr, "dependent_name") or field_expr, "template_method")
            if tmpl_method:
                field_ident = _find_child_by_type(tmpl_method, "field_identifier")
                if field_ident:
                    return _node_text(field_ident, source)
            named_in = _find_child_by_type(field_expr, "qualified_identifier")
            if named_in is not None and "~" not in _node_text(named_in, source):
                return _node_text(named_in, source)

        # Check for qualified_identifier (Class::method() or NS::func<T>())
        qualified = _find_child_by_type(node, "qualified_identifier")
        if qualified:
            # If the qualified name contains a template_function,
            # reconstruct without template args: NS::func<T> -> NS::func
            tmpl_in_qual = _find_child_by_type(qualified, "template_function")
            if tmpl_in_qual:
                ident = _find_child_by_type(tmpl_in_qual, "identifier")
                if ident:
                    ns_node = _find_child_by_type(qualified, "namespace_identifier")
                    if ns_node:
                        return _node_text(ns_node, source) + "::" + _node_text(ident, source)
                    return _node_text(ident, source)  # pragma: no cover - defensive
            return _node_text(qualified, source)

        # Check for template_function (process<int>(42))
        tmpl_func = _find_child_by_type(node, "template_function")
        if tmpl_func:
            ident = _find_child_by_type(tmpl_func, "identifier")
            if ident:
                return _node_text(ident, source)

        # Check for simple identifier (function())
        ident = _find_child_by_type(node, "identifier")
        if ident:
            return _node_text(ident, source)

        return None  # pragma: no cover - defensive

    def bound(
        caller: Symbol, call: "tree_sitter.Node", callee: Symbol, scoped: str,
        call_construct: str, consumed: Optional[list[str]] = None,
    ) -> None:
        """Report a call this pass decides: ``scoped`` is what scoped the
        choice (``resolved_by``), ``consumed`` the symbols it was made
        through."""
        edges.append(Edge.create(
            src=caller.id,
            dst=callee.id,
            edge_type="calls",
            line=call.start_point[0] + 1,
            evidence_type="ast_call",
            resolution_score=1.0,
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            meta={"call_construct": call_construct},
            resolved_by=scoped,
            derived_from=consumed,
        ))

    def place_of(
        declared: CppReceivers, node: "tree_sitter.Node", caller: Symbol,
    ) -> Place:
        """The place (``cpp_templates``) of an expression in ``caller``."""
        around = (
            _cpp_segments(caller.qualified_name)[:-1] if caller.qualified_name
            else _cpp_scope_chain(node, source)
        )
        scope = tuple(s for s in around if not s.startswith(_CPP_UNIT_PREFIX))
        return declared.place_of_call(
            node, source, declared.scope_meant(scope, _caller_path), _caller_path)

    def report_receiver_call(
        node: "tree_sitter.Node", caller: Symbol, short: str,
    ) -> tuple[bool, str]:
        """A call on a receiver whose declared type says which class's member
        it runs (``_CppTemplateMembers.on_receiver``): bound to the one
        definition; left among overloads the count does not separate, as
        ``candidates``; or, for a member the tree declares and does not
        define, unresolved and naming that class as its module, so no linker
        takes a base's hidden member for it. ``(False, type)`` for one left
        to ``report_call``, with the type to hint if one is known."""
        if templates is None:  # pragma: no cover - a run always has them
            return False, ""
        owner, ran = templates.on_receiver(
            node, short, _cpp_call_arity(node), place_of(templates.declared, node, caller), source)
        if ran is None:
            return False, owner
        if len(ran) == 1:
            bound(caller, node, ran[0], resolved_by.RECEIVER_TYPE, "method")
            return True, owner
        edges.append(make_unresolved_edge(
            "cpp", caller.id, short, node.start_point[0] + 1, PASS_ID, run.execution_id,
            module_hint="external" if ran else owner, call_construct="method",
            argument_count=_cpp_call_arity(node),
            receiver_type_hint=owner if ran else None, candidates=[s.id for s in ran],
        ))
        return True, owner

    def report_destruction(node: "tree_sitter.Node", caller: Optional[Symbol]) -> None:
        """``delete p`` / ``p->~T()``: a call of the destructor of the class
        ``p`` is declared to point to (``CppReceivers.destructors_run``). A
        class the source does not say, or one whose destructor the tree does
        not define, is not reported."""
        if caller is not None and templates is not None:
            for ran in templates.destroyed(node, place_of(templates.declared, node, caller), source):
                bound(caller, node, ran, resolved_by.RECEIVER_TYPE, call_construct="destructor")

    def report_template_call(
        node: "tree_sitter.Node", caller: Symbol, short: str, hint: Optional[str],
        receiver: bool,
    ) -> bool:
        """A call that a class-template specialization answers
        (``cpp_templates``); True when the call is thereby reported.

        - ``Tp<X>::f(..)``, and ``x.f()`` on an ``x`` declared ``Tp<X>``
          (``hint``), where the run specializes ``Tp``: the member of the
          specialization ``X`` selects, or of the class it inherits ``f``
          from. Where the source does not say which, the call is unresolved,
          keeps ``Tp<X>`` as written (the linkers do not bind it to the
          primary template's ``f``) and lists the definitions it can mean in
          ``meta["candidates"]``.
        - ``f(reader, &x)`` where ``f`` is a function template whose body
          calls ``Tp<P>::m(..)``: a second call edge, beside the one to ``f``,
          to the ``m`` that the declared type of ``x`` selects. It names ``f``
          in ``derived_from``."""
        if templates is None:
            return False
        written, method = (hint, short) if receiver else qualified_callee(node, source)
        forwards = not receiver and written is None and templates.declared.forwards(short)
        if not forwards and (written is None or "<" not in written):
            return False
        place = place_of(templates.declared, node, caller)
        arguments = call_arguments(node)
        if written is None:
            name = _cpp_strip_template_args(get_callee_name(node) or "")
            reached = templates.declared.forwarded(
                name, explicit_arguments(node, source), arguments, place, source,
            )
            target = templates.target(reached, caller)
            if reached is not None and target is not None:
                bound(
                    caller, node, target, resolved_by.QUALIFIED, "function",
                    templates.forwarder(reached),
                )
            return False
        owner = parse_type(written)
        if not templates.declared.specialized(owner, place):
            return False
        target = templates.target(
            templates.declared.member_called(written, method, len(arguments), place), caller,
        )
        if target is not None:
            bound(
                caller, node, target,
                resolved_by.RECEIVER_TYPE if receiver else resolved_by.QUALIFIED,
                "method" if receiver else "function",
            )
        elif receiver:
            stub(
                caller, node, short, short, method=True, receiver_type_hint=written,
                candidates=templates.possible(owner, method, place),
            )
        else:
            stub(
                caller, node, f"{written}::{method}", method,
                qualifier=_cpp_spelled_arguments(written),
                candidates=templates.possible(owner, method, place),
            )
        return True

    def report_call(
        node: "tree_sitter.Node", callee_name: str, caller: Symbol,
        file_scope_vars: frozenset[str],
    ) -> None:
        """One call: bound here only to the caller's own class's member this
        file defines (``own_member``), to a function of internal linkage this
        file defines around the caller (``own_internal``), or to a member of
        a class-template specialization (``report_template_call``); every other
        call is reported with its facts and decided by the linkers through
        the file's table (ADR-0064):

        - ``x.m()`` / ``p->m()`` on a receiver whose type the source declares
          (a local or parameter of the enclosing function, a field of the
          caller's class, a ``this->a->b`` chain of fields): the type as
          written (``receiver_type_hint``);
        - ``x.Base::m()`` / ``p->Base::m()``: ``qualifier=Base``;
        - on any other receiver: the bare name, ``call_construct="method"``,
          and ``stdlib_member_name`` when the standard library defines a
          member of that name (``_CPP_STL_METHODS``);
        - ``N::f()`` whose every qualifier segment names a namespace (one
          this file declares, aliases or uses, or one the run's files
          define) and whose last one names no class of the run: the name as
          written, a function the linker finds by its declared name; any
          other ``X::f()``: ``qualifier=X``, a type's member (a static
          member, ``Base::f()``). The run's names choose which of the two
          FORMS the call is reported in; neither binds it (the linkers'
          table and scope walk do). ``std::`` is the library's: qualified;
        - a bare ``f()`` / ``this->f()`` in a member function, of a member the
          class or the nearest base that has it declares and the run does not
          define: unresolved, with that class as its module
          (``declared_only``), so that no hidden member of a base and no
          function outside is taken for it; of any other name: its class
          (``enclosing_class``; in a googletest fixture test body the
          fixture, ``_cpp_gtest_fixture``); outside one: the bare name. A bare name the
          caller declares as a local value (a parameter, a local, a lambda, a
          file-scope variable) is not a function's and is not reported;
        - ``T(a)`` / ``ns::T(a)`` where the run declares a class or struct
          ``T`` (asked as a filter on what is reported, not to bind): an
          ``instantiates`` stub of the type as written.
        Every stub says how many arguments the call writes."""
        written = _cpp_strip_template_args(callee_name)
        short = written.rsplit("::", 1)[-1]
        function = node.child_by_field_name("function")
        receiver = (
            function.child_by_field_name("argument")
            if function is not None and function.type == "field_expression" else None
        )
        owner = _get_enclosing_class(node, source, ancestors=ancestors) or (
            _cpp_segments(_cpp_owner_name(caller.qualified_name))[-1]
            if caller.kind == "method" and caller.qualified_name else None
        ) or _cpp_gtest_fixture(node, source, ancestors)
        if receiver is not None and "::" in written:
            # ``p->Base::f()`` runs the ``f`` of ``Base``, whatever ``p`` is.
            stub(
                caller, node, written, short, method=True, qualifier=written.rpartition("::")[0])
            return
        if receiver is not None and receiver.type != "this":
            reported, outside = report_receiver_call(node, caller, short)
            if reported:
                return
            hint = None
            if receiver.type == "field_expression" and field_type_registry:
                hint = _resolve_cpp_field_chain(
                    receiver, source, field_type_registry,
                    _cpp_owner_class(node, source, caller, ancestors),
                )
            elif receiver.type == "identifier":
                hint = _cpp_receiver_class(
                    node, receiver, source, _cpp_owner_class(node, source, caller, ancestors),
                    field_type_registry or {}, ancestors,
                )
            if report_template_call(node, caller, short, hint, True):
                return
            hint = outside or hint
            if hint:
                stub(caller, node, short, short, method=True, receiver_type_hint=hint)
            else:
                stub(
                    caller, node, short, short, method=True,
                    stdlib_member_name=short in _CPP_STL_METHODS,
                )
            return
        if receiver is None and "::" not in written and c_family_declares_local(
            node, short, source, file_scope_vars, ancestors,
        ):
            return
        if receiver is None and report_template_call(node, caller, short, None, False):
            return
        constructed = global_symbols.get(short) if receiver is None else None
        if constructed is not None and constructed.kind in ("class", "struct"):
            # ``T(a)`` / ``ns::T{..}`` written as a call: a construction of
            # ``T``, which the linkers bind to the class the name means.
            stub(caller, node, written, written, instantiates=True)
            return
        if "::" in written:
            qualifier = written.rpartition("::")[0]
            parts = qualifier.split("::")
            named = global_symbols.get(parts[-1])
            if parts[0] not in _CPP_CATALOGUE_NAMESPACES and all(
                part in file_namespaces or part in run_namespaces for part in parts
            ) and (named is None or named.kind not in ("class", "struct")):
                stub(caller, node, written, written)
            else:
                stub(caller, node, written, short, qualifier=qualifier)
            return
        mine = own_member(caller, node, short)
        if mine is None and templates is not None and caller.kind == "method":
            at = place_of(templates.declared, node, caller)
            used = templates.brought_in(short, _cpp_call_arity(node), at)
            if used is not None:
                bound(caller, node, used, resolved_by.OWN_TYPE,
                      "method" if receiver is not None else "function")
                return
            hiding = templates.declared_only(short, _cpp_call_arity(node), at)
            if hiding:
                edges.append(make_unresolved_edge(
                    "cpp", caller.id, short, node.start_point[0] + 1, PASS_ID, run.execution_id,
                    module_hint=hiding, call_construct="method" if receiver is not None else None,
                    argument_count=_cpp_call_arity(node), enclosing_class=owner,
                ))
                return
        found = mine if mine is not None or receiver is not None else own_internal(
            caller, node, short,
        )
        if found is not None:
            callee, tied = found
            if callee is None:
                # A tie the count leaves (ADR-0064 ruling 4): the call is
                # unresolved and keeps what it was left among.
                stub(
                    caller, node, short, short, method=receiver is not None,
                    enclosing_class=owner, candidates=[c.id for c in tied],
                )
            else:
                # ``this->f()`` is written on a receiver; ``f()`` is not.
                bound(
                    caller, node, callee,
                    resolved_by.OWN_TYPE if mine is not None else resolved_by.LEXICAL_SCOPE,
                    "method" if receiver is not None else "function",
                )
        elif receiver is not None:
            stub(caller, node, short, short, method=True, enclosing_class=owner)
        else:
            stub(caller, node, short, short, enclosing_class=owner)

    def report_callback_arguments(
        node: "tree_sitter.Node", caller: Symbol, file_scope_vars: frozenset[str],
    ) -> None:
        """A bare identifier argument that names a function, not a variable of
        the caller (``c_family_declares_local``), is reported as a call of
        that function: a callback the callee will make. The run's functions
        are asked only whether the name is one (a filter); which function it
        is, is the linkers' question."""
        arg_list = node.child_by_field_name("arguments")
        for arg in arg_list.children if arg_list is not None else ():
            if arg.type != "identifier":
                continue
            arg_name = _node_text(arg, source)
            named = resolver.lookup(arg_name, caller_path=_caller_path).symbol
            if (
                named is None or named.kind != "function" or named.id == caller.id
                or c_family_declares_local(arg, arg_name, source, file_scope_vars, ancestors)
            ):
                continue
            edges.append(make_unresolved_edge(
                "cpp", caller.id, arg_name, node.start_point[0] + 1,
                PASS_ID, run.execution_id,
            ))

    # Stack entries: (node, the symbol its edges are drawn from, whether that
    # symbol STANDS IN for a definition with no symbol of its own).
    stack: list[tuple["tree_sitter.Node", Optional[Symbol], bool]] = [
        (tree.root_node, file_anchor, False)
    ]
    # META-mino: the file's file-scope variables, computed on the first value
    # reference (a variable shadows a same-named function elsewhere).
    file_scope_vars: Optional[frozenset[str]] = None
    ancestors = CFamilyAncestors(tree.root_node)

    while stack:
        node, current_function, stands_in = stack.pop()
        edges_before_node = len(edges)

        new_function = current_function
        new_stands_in = stands_in

        # Track current function for call edges
        if node.type == "function_definition":
            # WI-saduj: found by the definition's POSITION, never its short name.
            own = symbol_declared_by(node, decl_index)
            if own is not None:
                new_function, new_stands_in = own, False
                _parts = parts_by_class.get(
                    _cpp_owner_name(own.qualified_name or ""),
                ) if is_initializer(own.kind, own.name, "cpp") else None
                if _parts is not None and _find_child_by_type(
                    node, "delete_method_clause",
                ) is None:
                    construct_parts(own, _parts, node)
                if templates is not None and "::~" in own.name:
                    for _ran in templates.destroyed_with(own):
                        bound(own, node, _ran, resolved_by.OWN_TYPE, call_construct="destructor")
            else:
                # WI-tikop: a definition named by a macro tree-sitter cannot
                # expand (``PFX(f)(args)``, the export-macro class misparse)
                # has no symbol and no honest name. Its edges are drawn from
                # the enclosing context -- an outer function, or the file
                # anchor -- and marked as standing in, rather than dropped
                # (which would say there is no call) or named after the macro.
                new_stands_in = True

        # A class that declares no constructor has an implicit one, which
        # constructs its bases and object members as a declared one does.
        elif node.type in ("class_specifier", "struct_specifier"):
            _class = symbol_declared_by(node, type_index)
            _parts = parts_by_class.get(_class.qualified_name or "") if _class is not None else None
            if _class is not None and _parts is not None and not _parts.declares_constructor:
                construct_parts(_class, _parts, node)

        # Include directive
        elif node.type == "preproc_include":
            # Get the included file
            path_node = _find_child_by_type(node, "string_literal")
            if path_node:
                # Local include: #include "header.h"
                content = _find_child_by_type(path_node, "string_content")
                if content:
                    include_path = _node_text(content, source)
                    edges.append(Edge.create(
                        src=file_id,
                        dst=f"cpp:{include_path}:0-0:header:header",
                        edge_type="imports",
                        line=node.start_point[0] + 1,
                        evidence_type="include_directive",
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                    ))
            else:
                # System include: #include <header>
                sys_lib = _find_child_by_type(node, "system_lib_string")
                if sys_lib:
                    include_path = _node_text(sys_lib, source)
                    edges.append(Edge.create(
                        src=file_id,
                        dst=f"cpp:{include_path}:0-0:header:header",
                        edge_type="imports",
                        line=node.start_point[0] + 1,
                        evidence_type="include_directive",
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                    ))

        # Function call
        elif node.type == "call_expression":
            # INV-kaduh — see the identical anchor in c.py. C++ inherits the C
            # catalogue (``_CATALOG_PARENTS['cpp'] = 'c'``), so
            # ``mode_argument_for`` walks the same parent link rather than
            # growing a second ``cpp`` table to drift.
            _edges_before_call = len(edges)
            _made = _cpp_made_type(node, source) if current_function is not None else None
            if _made is not None and current_function is not None:
                # ``std::make_unique<T>(a, b)`` constructs ``T(a, b)``: a
                # construction of ``T`` (as ``new T(a, b)`` is), besides the
                # call of the factory itself.
                stub(current_function, node, _made, _made, instantiates=True)
            if current_function is not None and not (
                current_function is file_anchor and c_family_is_not_a_call(node)
            ):
                callee_name = get_callee_name(node)
                if callee_name is not None:
                    # ``(*fp)(1)``, ``f()(x)``, ``[]{..}()`` have no name to
                    # report; ``p->~T()`` is below.
                    if file_scope_vars is None:
                        file_scope_vars = c_family_file_scope_variables(tree.root_node, source)
                    report_call(node, callee_name, current_function, file_scope_vars)
                    report_callback_arguments(node, current_function, file_scope_vars)
                else:
                    report_destruction(node, current_function)
            stamp_io_mode_from_call(
                edges, _edges_before_call, node, source, "cpp",
            )

        # Constructions: ``new T(..)`` always names a type; a declaration
        # ``T x(..);`` / ``T x;`` in a function and a compound literal
        # ``T{..}`` construct a class only when ``T`` is one, which the run's
        # class names are asked (a filter on what is reported, not a bind:
        # which ``T`` is meant is the linkers' question, ADR-0064).
        elif node.type == "new_expression":
            _type = node.child_by_field_name("type")
            if current_function is not None and _type is not None:
                _written = _cpp_strip_template_args(_node_text(_type, source))
                stub(current_function, node, _written, _written, instantiates=True)

        elif node.type == "delete_expression":
            report_destruction(node, current_function)

        elif node.type in ("declaration", "compound_literal_expression"):
            # A declaration in function scope only, unlike the call arm
            # (INV-bamij): at file scope it is as often ``extern Widget w;``
            # or a member prototype ``static Widget Create();`` as a
            # construction. A compound literal ``R{a, b}`` constructs wherever
            # it is written, a file-scope table's initialiser too.
            _type = node.child_by_field_name("type")
            if (
                current_function is not None
                and (current_function is not file_anchor or node.type == "compound_literal_expression")
                and _type is not None
                and _type.type in ("type_identifier", "qualified_identifier", "template_type")
            ):
                _written = _cpp_strip_template_args(_node_text(_type, source))
                _class = global_symbols.get(_written.rsplit("::", 1)[-1])
                if _class is not None and _class.kind in ("class", "struct"):
                    # A declarator constructs when it is the object itself
                    # (``T x;``, ``T x(a)``, ``T x{a}``): a pointer or a
                    # reference constructs nothing, and ``T x = T(a)`` is the
                    # call's construction. One stub per declaration.
                    _value = node.child_by_field_name("value")
                    _arities = (
                        [a for a in map(
                            _cpp_declarator_arity, node.children_by_field_name("declarator"),
                        ) if a is not None]
                        if node.type == "declaration"
                        else [_cpp_argument_count(_value) if _value is not None else None]
                    )
                    for _arity in _arities[:1]:
                        edges.append(make_unresolved_edge(
                            "cpp", current_function.id, _written,
                            node.start_point[0] + 1, PASS_ID, run.execution_id,
                            instantiates=True, argument_count=_arity,
                        ))

        # Explicit function pointer: &process or &Class::method
        elif node.type == "pointer_expression":
            if current_function is not None:
                children = node.children
                # Must start with '&' (address-of, not dereference '*')
                if children and _node_text(children[0], source) == "&":
                    ref_name = None
                    ident = _find_child_by_type(node, "identifier")
                    if ident:
                        ref_name = _node_text(ident, source)
                    else:
                        qual = _find_child_by_type(node, "qualified_identifier")
                        if qual:
                            inner = _find_child_by_type(qual, "identifier")
                            if inner:
                                ref_name = _node_text(inner, source)
                    if ref_name:
                        target = local_symbols.get(ref_name)
                        if target is None:
                            lk = resolver.lookup(ref_name, caller_path=_caller_path)
                            if lk.found and lk.symbol is not None:
                                target = lk.symbol
                        if (
                            target is not None
                            and target.kind in ("function", "method")
                            and target.id != current_function.id
                        ):
                            edges.append(Edge.create(
                                src=current_function.id,
                                dst=target.id,
                                edge_type="references",
                                line=node.start_point[0] + 1,
                                evidence_type="function_pointer",
                                origin=PASS_ID,
                                origin_run_id=run.execution_id,
                            ))

        # META-mino: a function named as a VALUE -- a pointer initialiser
        # (``int (*f)(void) = g;``, at file scope too), an assignment, a return
        # operand, a designated or positional aggregate element
        # (``{ .run = g }``). An array table's elements are the dispatch-table
        # pass's (below); a call argument is ``report_callback_arguments``'s.
        elif (
            node.type in ("identifier", "qualified_identifier")
            and c_family_is_value_operand(node)
            and not _cpp_in_array_table(node)
        ):
            ref_name = _node_text(node, source)
            target = local_symbols.get(ref_name)
            if target is None:
                lk = resolver.lookup(ref_name, caller_path=_caller_path)
                if lk.found and lk.symbol is not None:
                    target = lk.symbol
            # A BARE name as a value names a free function; a member is
            # spelled ``&C::m`` (or ``C::m`` for a static). A suffix
            # lookup would bind ``dst += size`` to a member ``PicList::size``.
            kinds = ("function",) if node.type == "identifier" else ("function", "method")
            # The lookup is the cheap filter: only a name that IS some
            # function pays for the scope checks.
            if (
                current_function is not None
                and target is not None
                and target.kind in kinds
                and target.id != current_function.id
            ):
                if file_scope_vars is None:
                    file_scope_vars = c_family_file_scope_variables(tree.root_node, source)
                if not (
                    node.type == "identifier"
                    and (
                        c_family_declares_local(node, ref_name, source, file_scope_vars, ancestors)
                        or _cpp_bare_value_is_a_member(
                            node, target, current_function, str(file_path),
                        )
                    )
                ):
                    edges.append(Edge.create(
                        src=current_function.id,
                        dst=target.id,
                        edge_type="references",
                        line=node.start_point[0] + 1,
                        evidence_type="function_reference",
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                    ))

        if stands_in and current_function is not None:
            mark_stand_in(edges, edges_before_node, current_function.id)

        # Add children to stack with updated context
        for child in reversed(node.children):
            stack.append((child, new_function, new_stands_in))

    # Dispatch table detection: function pointers in static array initializers.
    # Pattern: static struct Foo table[] = { { "name", func_ptr }, ... };
    # Identifiers in initializer lists that resolve to known functions
    # become dispatches_to edges. Same pattern as C — C++ codebases use
    # identical dispatch tables (command dispatch, plugin registries, etc.).
    #
    # After detecting dispatch tables, scan function bodies for references
    # to the dispatch table variable, creating `references` edges carrying
    # meta.ref_construct='dispatch_table'.
    dispatch_tables: dict[str, str] = {}  # variable name -> symbol ID
    emitted_tables: set[str] = set()

    def _table_symbol(declaration: "tree_sitter.Node", name: str, table_id: NodeId) -> None:
        """Emit the table variable once it holds a function (WI-dirij's C++
        twin): every ``dispatches_to`` edge starts at its id, and without the
        symbol the src names no node and finalize drops every edge."""
        if table_symbols is None or table_id in emitted_tables:
            return
        emitted_tables.add(table_id)
        line = declaration.start_point[0] + 1
        table_symbols.append(Symbol(
            id=table_id,
            name=name,
            # The declaration around the declarator says ``static``.
            qualified_name=_cpp_full_name(declaration.parent or declaration, source, name, unit),
            kind="variable",
            language="cpp",
            path=str(file_path),
            span=Span(
                start_line=line, end_line=line,
                start_col=declaration.start_point[1], end_col=declaration.end_point[1],
            ),
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            stable_id=_analyzer.compute_stable_id(
                declaration, kind="variable", name=name,
                qualified_name=nested_qualified_name(
                    c_family_scope_chain(
                        declaration, source, functions=True, guards=True, signatures=True,
                    ), name,
                ),
                file_stable_id=_analyzer._file_anchor(rel_path),
            ),
        ))

    for dt_node in iter_tree(tree.root_node):
        if dt_node.type != "init_declarator":
            continue
        # Must sit in a declaration (at file scope or inside a function body)
        if not dt_node.parent or dt_node.parent.type != "declaration":
            continue  # pragma: no cover - defensive
        array_decl = None
        init_list = None
        for child in dt_node.children:
            if child.type == "initializer_list":
                init_list = child
            elif array_decl is None:
                # Through the wrappers an array of function POINTERS adds
                # (``int (*t[])(void)``), as C's pass does (WI-dirij).
                array_decl = c_family_array_declarator(child)
        if array_decl is None or init_list is None:
            continue

        # Get the array variable name
        array_name = None
        for child in array_decl.children:
            if child.type == "identifier":
                array_name = _node_text(child, source)
                break
        if not array_name:
            continue  # pragma: no cover - defensive

        # Build a stable src ID for the dispatch table (array variable)
        array_line = dt_node.start_point[0] + 1
        array_src_id = _base_make_symbol_id(
            "cpp", str(file_path), array_line, array_line, array_name, "variable",
        )

        # Scan nested initializer lists for identifiers matching functions
        seen_funcs: set[str] = set()
        for inner_node in iter_tree(init_list):
            if inner_node.type != "identifier":
                continue
            ident_name = _node_text(inner_node, source)
            if ident_name in seen_funcs:
                continue
            # Only link to known function symbols
            lookup_result = resolver.lookup(ident_name, caller_path=_caller_path)
            if not lookup_result.found or lookup_result.symbol is None:
                continue
            if lookup_result.symbol.kind != "function":
                continue  # pragma: no cover - type names parse as type_identifier
            seen_funcs.add(ident_name)
            _table_symbol(dt_node, array_name, array_src_id)
            edges.append(Edge.create(
                src=array_src_id,
                dst=lookup_result.symbol.id,
                edge_type="dispatches_to",
                line=inner_node.start_point[0] + 1,
                resolution_score=lookup_result.confidence,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type="dispatch_table_initializer",
            ))

        # Only record tables that actually have function pointer entries
        if seen_funcs:
            dispatch_tables[array_name] = array_src_id

    # Scan function bodies for references to discovered dispatch table
    # variables, creating `references` edges carrying
    # meta.ref_construct='dispatch_table'.
    if dispatch_tables:
        for dt_node in iter_tree(tree.root_node):
            if dt_node.type != "function_definition":
                continue
            # The referring definition, by POSITION (WI-saduj), as in the walk.
            func_sym = symbol_declared_by(dt_node, decl_index)
            if func_sym is None:
                continue  # pragma: no cover - a definition the symbol pass could not name
            body = dt_node.child_by_field_name("body")
            if body is None:
                continue  # pragma: no cover - defensive
            seen_tables: set[str] = set()
            for inner in iter_tree(body):
                if inner.type != "identifier":
                    continue
                name = _node_text(inner, source)
                if name in dispatch_tables and name not in seen_tables:
                    seen_tables.add(name)
                    # Same as c.py — a function referencing a dispatch-
                    # table data symbol is a canonical 'references' edge +
                    # meta['ref_construct']='dispatch_table'
                    # (ADR-0023 §6, audit-findings 0001; WI-vasik-jofiv).
                    edges.append(Edge.create(
                        src=func_sym.id,
                        dst=dispatch_tables[name],
                        edge_type="references",
                        line=inner.start_point[0] + 1,
                        origin=PASS_ID,
                        origin_run_id=run.execution_id,
                        evidence_type="dispatch_table_reference",
                        meta={"ref_construct": "dispatch_table"},
                    ))

    # Emit module_attr_ref edges (WI-zojid) for scoped attribute reads on
    # ``std::``-prefixed iostream symbols (``std::cout`` / ``std::cerr`` /
    # ``std::cin``) and any other namespace alias the analyser tracks.
    # Pairs with ``attributes:`` entries in io_primitives/cpp.yaml; without
    # this wire-up the iostream IO would never reach
    # ``hypergumbo io-boundaries`` on tree-sitter parses.  The cross-language
    # helper (WI-vipur) also serves Rust's ``scoped_identifier``; C++'s
    # ``qualified_identifier`` has the same left-recursive ``scope`` / ``name``
    # shape so the same helper applies with ``scoped_path=True``.
    # ``std`` is injected as an implicit import — the C++ standard library
    # is in scope without an explicit ``using`` declaration.  Namespace
    # aliases declared with ``namespace fs = std::filesystem;`` are merged
    # in so attribute reads through the alias also resolve.
    attr_imports = dict(namespace_aliases)
    attr_imports.setdefault("std", "std")
    file_pseudo_symbol = Symbol(
        id=file_id,
        name=Path(_caller_path).name,
        kind="module",
        language="cpp",
        path=_caller_path,
        span=Span(start_line=0, end_line=0, start_col=0, end_col=0),
        origin=PASS_ID,
        origin_run_id=run.execution_id,
    )
    emit_module_attribute_refs(
        tree.root_node,
        source,
        attr_imports,
        file_pseudo_symbol,
        "cpp",
        edges,
        node_kinds=("qualified_identifier",),
        object_field_names=("scope",),
        property_field_names=("name",),
        pass_id=PASS_ID,
        run_id=run.execution_id,
        call_node_kinds=("call_expression",),
        call_function_field_names=("function",),
        scoped_path=True,
        # Contexts where a scoped path NAMES A TYPE and reads no value, so it
        # is not an attribute read (INV-pusin, INV-sibij): `using std::string;`
        # is an import and `std::string f(int)` is a type. A declaration's type
        # sits DIRECTLY under the declaring node here (no
        # `scoped_type_identifier` wrapper as in rust), so the declaration
        # kinds themselves are the skip context -- a genuine read resolves to
        # `binary_expression` / `init_declarator` instead and is unaffected.
        # In the cpp grammar `type_descriptor` also covers casts and template
        # arguments; each form, checked against the production
        # `_scoped_context_kind`, NAMES a type and reads no value:
        #
        #   using S = std::string;              type_descriptor   type alias
        #   static_cast<std::string>(y)         type_descriptor   cast
        #   std::vector<std::string> v;         type_descriptor   template arg
        #
        # `base_class_clause` too: `class A : public std::exception {}` NAMES
        # a type.
        #
        # `call_expression` is deliberately NOT skipped: it is where genuine
        # calls live, an I/O call (`std::ofstream("f")`) is one, and
        # suppressing it would be a silent recall loss. Likewise
        # `binary_expression` (`std::cout << 1`) and `init_declarator`
        # (`std::string::npos`) are VALUE reads and keep emitting — pinned by
        # positive controls in test_base.py, because removing withholding is
        # the false-all-clear direction. `for_range_loop` is deliberately
        # ABSENT too -- that context covers BOTH halves of the loop:
        #     for (std::string x : v)   -> std::string  TYPE
        #     for (auto& l : std::cin)  -> std::cin     VALUE, a real stream
        # so skipping it would suppress a genuine read, the same hazard as
        # `std::cout << 1`. Separating the loop variable's TYPE from the RANGE
        # EXPRESSION needs FIELD-level granularity, which this parameter does
        # not have -- it matches ancestor KIND only. The residual over-
        # withholds, which is the safe direction.
        skip_context_kinds=(
            "using_declaration", "function_definition", "declaration",
            "parameter_declaration", "field_declaration", "type_descriptor",
            "base_class_clause",
        ),
        # INV-fafol: anchor each read to the callable that performs it, not to
        # the file. A source and a sink must share a caller to propagate.
        # The full list, not the name-keyed view: a read in an overload the
        # view drops would fall to the file anchor (WI-saduj).
        enclosing_symbols=file_symbols,
    )

    return edges


def _cpp_written_alike(
    proto: list[dict[str, Any]], entries: list[dict[str, Any]],
) -> bool:
    """Whether a prototype writes each parameter as a definition does: the
    same type name and declarator marks (``int`` / ``*``), names aside."""
    return all(
        (p.get("type"), p.get("declarator", "")) == (e.get("type"), e.get("declarator", ""))
        for p, e in zip(proto, entries, strict=True)
    )


def _merge_prototype_defaults(
    symbol: Symbol, prototypes: dict[str, list[list[dict[str, Any]]]],
) -> None:
    """Mark a definition's parameters defaulted where a prototype defaults them.

    A prototype matches when it has the definition's qualified name and the
    same parameter count (a different count is another overload), and, when
    one of those writes every parameter as the definition does (type and
    declarator marks, ``_cpp_written_alike``), only such prototypes: with
    ``g(int a = 0)`` and ``g(int* a)`` declared, ``T::g(int* a)`` is not
    given the other overload's default (WI-dujor). With none written alike
    (a typedef or using-declared spelling) every same-count prototype
    contributes. Several matching prototypes contribute the UNION
    of their defaults: a looser bound can only keep a candidate, never
    exclude one. The merge runs after the stable id is minted; it changes
    ``meta`` only.
    """
    entries = (symbol.meta or {}).get(PARAMETERS_KEY)
    if not entries:
        return
    same_count = [p for p in prototypes.get(symbol.name, ()) if len(p) == len(entries)]
    alike = [p for p in same_count if _cpp_written_alike(p, entries)]
    for proto in alike or same_count:
        for i, p_entry in enumerate(proto):
            if p_entry.get("default") and not entries[i].get("default"):
                entries[i] = {**entries[i], "default": True}


#: A class head with two names before its base list or body: an export
#: macro before the name (sherpa-onnx ``class SHERPA_ONNX_API X : ..``) or a
#: macro after it (libzmq ``class pipe_t ZMQ_FINAL : ..``) (WI-divus). The
#: first may take arguments (Gecko ``class MOZ_CAPABILITY("mutex") Mutex``)
#: and be followed by more macros in capitals, with arguments or not (``class
#: MOZ_RAII MOZ_IS_SMARTPTR_TO_REFCOUNTED RootedCallback``), all in group 2;
#: the last name may be followed by ``final``.
_CPP_TWO_NAME_CLASS_HEAD = re.compile(
    rb"\b(?:class|struct|union)[ \t]+([A-Za-z_]\w*)((?:[ \t]*\((?:[^()\n]|\([^()\n]*\))*\))?"
    rb"(?:[ \t\r\n]+[A-Z][A-Z0-9_]{2,}(?:[ \t]*\((?:[^()\n]|\([^()\n]*\))*\))?(?=[ \t\r\n]+\w))*)"
    rb"[ \t\r\n]+([A-Za-z_]\w*)(?=(?:[ \t\r\n]+final\b)?[ \t\r\n]*[:{])"
)
#: A macro's spelling: capitals, digits and underscores, three or more.
_CPP_MACRO_NAME = re.compile(rb"[A-Z][A-Z0-9_]{2,}")
#: A line that is one macro call and nothing else, no ``;``: libzmq's
#: ``ZMQ_NON_COPYABLE_NOR_MOVABLE (trie_t)`` in a class body.
_CPP_MACRO_LINE = re.compile(
    rb"^[ \t]*[A-Z][A-Z0-9_]{2,}[ \t]*\((?:[^()\n]|\([^()\n]*\))*\)[ \t]*$", re.MULTILINE,
)


def _cpp_bytes_in_class_body(tree: "tree_sitter.Tree", start: int, end: int) -> bool:
    """Whether bytes ``start``..``end`` sit in a class body, not in a
    function's: the nearest enclosing body is a ``field_declaration_list``."""
    current: Optional["tree_sitter.Node"] = tree.root_node.descendant_for_byte_range(start, end)
    while current is not None:
        if current.type == "field_declaration_list":
            return True
        if current.type in ("compound_statement", "translation_unit"):
            return False
        current = current.parent
    return False  # pragma: no cover - every node is under the translation_unit


def _cpp_head_misread(tree: "tree_sitter.Tree", head: "re.Match[bytes]") -> bool:
    """Whether the parse misread the class head ``head`` (a match of
    ``_CPP_TWO_NAME_CLASS_HEAD``): its keyword opens a class with no body
    under a function definition, an ERROR or a damaged declaration
    (``class MOZ_RAII R final : public T, ..`` reads as a declaration of a
    variable ``R`` with an ERROR for its base list). ``struct MOZ_STACK_CLASS
    Closure { .. };`` parses, with no ERROR, as a function ``Closure``
    returning ``struct MOZ_STACK_CLASS``. A class with its body is read
    right, and so is an undamaged declaration (``struct timeval tv{0, 0};``)."""
    keyword = tree.root_node.descendant_for_byte_range(head.start(), head.start() + 1)
    specifier = keyword.parent if keyword is not None else None
    return (
        specifier is not None
        and specifier.type in ("class_specifier", "struct_specifier", "union_specifier")
        and specifier.child_by_field_name("body") is None
        and specifier.parent is not None
        and (specifier.parent.type in ("function_definition", "ERROR") or specifier.parent.has_error)
    )


def _cpp_class_head_macro(tree: "tree_sitter.Tree", head: "re.Match[bytes]") -> tuple[int, int]:
    """The bytes of the misread class head ``head`` to blank (none when the
    parse read it right): the name spelled as a macro, the first when both
    are, with the first's arguments; when neither is spelled as one, the
    first name, which the misread put where the class name goes (a macro
    named in lower case)."""
    if not _cpp_head_misread(tree, head):
        return head.start(1), head.start(1)
    for group in (1, 3):
        if _CPP_MACRO_NAME.fullmatch(head.group(group)):
            return head.start(group), head.end(2 if group == 1 else 3)
    if not head.group(2):
        return head.start(1), head.end(1)
    return head.start(1), head.start(1)


def cpp_misread_class_heads(tree: "tree_sitter.Tree", source: bytes) -> int:
    """How many class heads of ``source`` (two names, as in
    ``_CPP_TWO_NAME_CLASS_HEAD``) the parse ``tree`` read as a bodiless class
    named by the first name: the shape a class macro leaves, damage or not."""
    return sum(1 for head in _CPP_TWO_NAME_CLASS_HEAD.finditer(source) if _cpp_head_misread(tree, head))


def _cpp_macro_respelling(tree: "tree_sitter.Tree", source: bytes) -> bytes:
    """``source`` with the class macros tree-sitter-cpp cannot read blanked,
    byte for byte (WI-divus):

    - of a class head with two names before its base list or body, the one
      spelled as a macro (the first when both are), with its arguments, or
      when neither is the first, and only where the parse misread the head
      (:func:`_cpp_class_head_macro`). Unblanked, ``class
      SHERPA_ONNX_API X : public MoveOnly<..> {`` parses as a function
      definition whose class and methods have no symbol, beside a one-line
      class ``SHERPA_ONNX_API``; ``class pipe_t ZMQ_FINAL : public object_t
      {`` (``ZMQ_FINAL`` is ``final``) as a file-scope compound literal;
    - a line holding one macro call and no ``;`` in a class body.
      Unblanked, ``ZMQ_NON_COPYABLE_NOR_MOVABLE (trie_t)`` before ``};``
      puts the next class inside this one (losing ``zmq::``) and mints a
      field ``trie_t::trie_t``. Outside a class body such a line is a definition's
      head (``TEST(A, B)`` then ``{``) and is left alone.
    """
    out = bytearray(_cpp_blank_body_macro_lines(tree, source))
    for head in _CPP_TWO_NAME_CLASS_HEAD.finditer(source):
        start, end = _cpp_class_head_macro(tree, head)
        out[start:end] = b" " * (end - start)
    return bytes(out)


def _cpp_blank_body_macro_lines(
    tree: "tree_sitter.Tree", source: bytes, start: int = 0, end: Optional[int] = None,
) -> bytes:
    """``source`` with each line between ``start`` and ``end`` (the whole file
    by default) that holds one macro call and no ``;`` blanked where ``tree``
    puts it in a class body (:func:`_cpp_macro_respelling`)."""
    out = bytearray(source)
    for line in _CPP_MACRO_LINE.finditer(source, start, len(source) if end is None else end):
        if _cpp_bytes_in_class_body(tree, line.start(), line.end()):
            out[line.start():line.end()] = b" " * (line.end() - line.start())
    return bytes(out)


#: An attribute macro's spelling: capitals and digits with an underscore
#: (``MOZ_OWNING_REF``, ``NS_FASTCALL``, ``MOZ_GUARDED_BY``).
_CPP_ATTRIBUTE_NAME = rb"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b"
#: Its arguments, if it takes any: two levels of parentheses, any lines.
_CPP_ATTRIBUTE_ARGS = rb"(?:[ \t]*\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\))?"
#: After a parameter list and its qualifiers, one macro or several:
#: ``void Lock() MOZ_CAPABILITY_ACQUIRE() {``, ``bool Connect(L* l)
#: MOZ_EXCLUDES(M()) = 0;``, ``void F() MOZ_REQUIRES(*this) MOZ_ASSERT_CAPABILITY(a) {``.
#: Group 1 is the ``)``. At most nine macros: the repeat crosses lines, and
#: unbounded, from each ``)`` of ``E(A, 1)`` lines (an error table, damaged
#: elsewhere) it took in every line after it, time quadratic in the lines.
#: A run of ``&`` is read in one way only (``&&?(?!&)``): read as ``&&`` or
#: ``&`` at each step, ``)`` and a ruler of them took time exponential in it.
_CPP_ATTRIBUTE_AFTER_PARAMETERS = re.compile(
    rb"(\))(?:[ \t]*(?:const\b|volatile\b|override\b|final\b|noexcept\b|&&?(?!&)))*\s*("
    + _CPP_ATTRIBUTE_NAME + _CPP_ATTRIBUTE_ARGS
    + rb"(?:\s+" + _CPP_ATTRIBUTE_NAME + _CPP_ATTRIBUTE_ARGS + rb"){0,8}"
    + rb")(?=\s*(?:\{|;|=|:|->|override\b|final\b|const\b|noexcept\b))"
)
#: Between a type and the declarator: ``T* MOZ_OWNING_REF mRawPtr;``,
#: ``nsresult NS_FASTCALL operator()(..)``, ``void MOZ_ALWAYS_INLINE F() {``,
#: ``T* const MOZ_NON_OWNING_REF mObject;``, the name on the next line or not.
#: Group 1 is the word or symbol before it.
_CPP_ATTRIBUTE_BEFORE_DECLARATOR = re.compile(
    rb"(\b[A-Za-z_]\w*|[*&>]|[*&][ \t]*const)[ \t]+(" + _CPP_ATTRIBUTE_NAME + _CPP_ATTRIBUTE_ARGS
    + rb")(?=\s+(?:operator\b|~?[A-Za-z_]\w*(?:::~?[A-Za-z_]\w*)*[ \t]*[(;=\[{,]))"
)
#: After a field or variable name: ``Mutex mMutex MOZ_UNANNOTATED;``,
#: ``nsresult mStatus MOZ_GUARDED_BY(*mMutex) = NS_OK;``. Group 1 is the type's
#: last word, group 2 the name.
_CPP_ATTRIBUTE_AFTER_NAME = re.compile(
    rb"\b([A-Za-z_]\w*)(?:[ \t]*[*&]+[ \t]*|[ \t]+)([A-Za-z_]\w*)[ \t]+("
    + _CPP_ATTRIBUTE_NAME + _CPP_ATTRIBUTE_ARGS + rb")(?=[ \t]*(?:=|;|\{|,))"
)
#: At the head of a declaration, before its type or a constructor
#: (``MOZ_CAN_RUN_SCRIPT void F();``, ``MOZ_IMPLICIT nsCOMPtr(std::nullptr_t)
#: : mRawPtr(nullptr) {}``, ``MOZ_IMPLICIT operator bool() const;``): group 1,
#: and group 2 the word after it when that word alone could be the declared
#: name (a constructor's, checked against the file's classes).
_CPP_ATTRIBUTE_LEADING = re.compile(
    rb"^[ \t]*(?:\[\[[^\]\n]*\]\][ \t]*)?(" + _CPP_ATTRIBUTE_NAME + _CPP_ATTRIBUTE_ARGS
    + rb")[ \t]+(?:operator\b|(?:static|virtual|inline|constexpr|explicit|friend|const|unsigned"
    + rb"|signed)\b|[A-Za-z_][\w:]*(?=[ \t]*[<*&]|[ \t]+[A-Za-z_~])|(~?[A-Za-z_]\w*)(?=[ \t]*\())",
    re.MULTILINE,
)
#: A class or struct the file defines, through the macros in its head.
_CPP_CLASS_NAME = re.compile(
    rb"\b(?:class|struct)[ \t\r\n]+(?:[A-Z][A-Z0-9_]*(?:[ \t]*\([^()\n]*\))?[ \t\r\n]+)*([A-Za-z_]\w*)"
)
#: Words after which no declarator follows: a statement's, or a type's head.
_CPP_STATEMENT_WORDS = frozenset({
    b"return", b"case", b"throw", b"goto", b"else", b"do", b"new", b"delete",
    b"co_return", b"co_yield", b"co_await", b"sizeof", b"typedef", b"using",
    b"namespace", b"class", b"struct", b"union", b"enum", b"typename",
    b"template", b"public", b"private", b"protected", b"if", b"while", b"for",
    b"switch", b"catch", b"decltype", b"alignof", b"noexcept", b"static_assert",
    b"operator",
})
#: Those and the qualifiers, after which a word in capitals is the type
#: (``const ULONG_PTR handle``), not an attribute.
_CPP_NOT_BEFORE_DECLARATOR = _CPP_STATEMENT_WORDS | frozenset({
    b"const", b"volatile", b"static", b"extern", b"inline", b"virtual",
    b"explicit", b"friend", b"constexpr", b"mutable", b"unsigned", b"signed",
})
#: The built-in type words a declared name cannot be.
_CPP_BUILTIN_TYPE_WORDS = frozenset({
    b"int", b"char", b"short", b"long", b"float", b"double", b"bool", b"void",
    b"auto", b"unsigned", b"signed", b"wchar_t", b"char8_t", b"char16_t", b"char32_t",
})


#: How far back :func:`_cpp_parameters_owner` looks for a ``)``'s ``(``.
_CPP_PARAMETERS_REACH = 4096
_CPP_PAREN = re.compile(rb"[()]")


def _cpp_parameters_owner(source: bytes, close: int) -> bool:
    """Whether the ``)`` at ``close`` ends a function's parameter list: the
    word before its ``(`` names a function (not a macro in capitals, not
    ``if`` / ``while`` and the other words after which ``(`` is no parameter
    list), or ``operator`` precedes it. The ``(`` is looked for within
    ``_CPP_PARAMETERS_REACH`` bytes: an unmatched ``)`` would otherwise send
    each search back to the file's start."""
    depth, stop = 0, max(0, close - _CPP_PARAMETERS_REACH)
    i = stop - 1
    for paren in reversed([found.start() for found in _CPP_PAREN.finditer(source, stop, close + 1)]):
        depth += 1 if source[paren] == 0x29 else -1
        if depth == 0:
            i = paren
            break
    head = re.search(rb"(\b[A-Za-z_~]\w*|operator\s*\S{1,3})\s*$", source[max(0, i - 200):max(i, 0)])
    if i < stop or head is None:
        return False
    word = head.group(1)
    return word.startswith(b"operator") or (
        word not in _CPP_NOT_BEFORE_DECLARATOR
        and re.fullmatch(_CPP_ATTRIBUTE_NAME, word) is None
    )


def cpp_attribute_macro_spans(source: bytes) -> list[tuple[int, int]]:
    """Where ``source`` writes an attribute macro in capitals beside a
    declarator, where the grammar expects nothing: at the head of a
    declaration before its type or a constructor of a class the file
    defines, after a function's parameter list, between a type and the
    declared name, or after a field's or variable's name, each with its
    arguments (module-level patterns).
    tree-sitter-cpp reads such a macro as the declared name
    (``TraceLogMutex::MOZ_CAPABILITY_ACQUIRE``, ``StaticRefPtr::MOZ_OWNING_REF``).
    A shape only: :func:`_cpp_blank_attribute_macros` keeps a blanking only
    where the parse has less damage."""
    spans: set[tuple[int, int]] = set()
    classes: Optional[set[bytes]] = None
    for match in _CPP_ATTRIBUTE_LEADING.finditer(source):
        if match.group(2) is not None:
            if classes is None:
                classes = {found.group(1) for found in _CPP_CLASS_NAME.finditer(source)}
            if match.group(2).lstrip(b"~") not in classes:
                continue  # ``NS_IMETHOD Run()``: a macro that is the type
        spans.add(match.span(1))
    for match in _CPP_ATTRIBUTE_AFTER_PARAMETERS.finditer(source):
        if _cpp_parameters_owner(source, match.start(1)):
            spans.add(match.span(2))
    for match in _CPP_ATTRIBUTE_BEFORE_DECLARATOR.finditer(source):
        if match.group(1).endswith(b"const") and match.group(1)[:1] in b"*&":
            spans.add(match.span(2))  # ``T* const ATTR name``: a const pointer
        elif match.group(1) not in _CPP_NOT_BEFORE_DECLARATOR:
            spans.add(match.span(2))
    for match in _CPP_ATTRIBUTE_AFTER_NAME.finditer(source):
        type_word, name = match.group(1), match.group(2)
        if not (
            (type_word in _CPP_NOT_BEFORE_DECLARATOR and type_word not in _CPP_BUILTIN_TYPE_WORDS)
            or name in _CPP_NOT_BEFORE_DECLARATOR
            or name in _CPP_BUILTIN_TYPE_WORDS or re.fullmatch(_CPP_ATTRIBUTE_NAME, name)
        ):
            spans.add(match.span(3))
    return sorted(spans)


#: How many bytes a file's one-at-a-time retries may parse again in all, for
#: each of the two steps that try blankings singly. Every try parses the whole
#: file, so without a limit a file with many spans costs spans x size; past
#: the limit the best parse so far stands.
_CPP_RETRY_BYTES = 1_000_000


def _cpp_blank_attribute_macros(
    parser: "tree_sitter.Parser", tree: "tree_sitter.Tree", source: bytes,
) -> "tuple[bytes, tree_sitter.Tree]":
    """``source`` with its attribute macros (:func:`cpp_attribute_macro_spans`)
    blanked byte for byte, and its parse: all at once when that has less
    damage (ERROR and MISSING nodes), else each on its own, kept when it has
    less, within ``_CPP_RETRY_BYTES``; ``source`` and ``tree`` when none has,
    or when the parse has no damage to remove. A macro the parse took for a
    declared name always leaves damage beside it (the real name in an ERROR,
    or a ``;`` MISSING before it), so a blanking that removes none is of a
    word that was no such macro."""
    spans = cpp_attribute_macro_spans(source) if tree.root_node.has_error else []
    if not spans:
        return source, tree

    whole = bytearray(source)
    for start, end in spans:
        whole[start:end] = re.sub(rb"[^\r\n]", b" ", source[start:end])
    retry = parser.parse(bytes(whole))
    least = c_family_parse_damage(tree)
    if c_family_parse_damage(retry) < least:
        return bytes(whole), retry
    text, best = source, tree
    for start, end in spans[:max(1, _CPP_RETRY_BYTES // len(source))]:
        trial = text[:start] + re.sub(rb"[^\r\n]", b" ", text[start:end]) + text[end:]
        retry = parser.parse(trial)
        if (damage := c_family_parse_damage(retry)) < least:
            text, best, least = trial, retry, damage
    return text, best


def _cpp_better_parse(retry: "tree_sitter.Tree", tree: "tree_sitter.Tree", source: bytes) -> bool:
    """Whether ``retry`` reads ``source`` better than ``tree``: less damage
    (ERROR and MISSING nodes), or as much and fewer misread class heads."""
    damage, before = c_family_parse_damage(retry), c_family_parse_damage(tree)
    return damage < before or (
        damage == before
        and cpp_misread_class_heads(retry, source) < cpp_misread_class_heads(tree, source)
    )


def _cpp_reparse(
    parser: "tree_sitter.Parser", tree: "tree_sitter.Tree", source: bytes,
) -> "tuple[bytes, tree_sitter.Tree]":
    """The best parse of ``source`` (byte for byte: its spans are the file's)
    that its class macros blanked give, ``tree`` when none is better
    (:func:`_cpp_better_parse`; WI-divus), and the text it is the parse of.

    First the whole respelling (:func:`_cpp_macro_respelling`). Then each
    class head the best parse so far still misreads, one at a time on top of
    it, each kept only when better: blanking one head can repair its class
    and let damage further down show, so all heads at once can read worse
    than the original while some of them alone read better."""
    best, text = tree, source
    respelled = _cpp_macro_respelling(tree, source)
    if respelled != source:
        retry = parser.parse(respelled)
        if _cpp_better_parse(retry, best, source):
            best, text = retry, respelled
    return _cpp_respell_heads(parser, best, text, source)


def _cpp_respell_heads(
    parser: "tree_sitter.Parser", best: "tree_sitter.Tree", text: bytes, source: bytes,
) -> "tuple[bytes, tree_sitter.Tree]":
    """``best`` (the parse of ``text``, ``source`` partly blanked) improved by
    blanking, one at a time, each class head it still misreads, with the
    macro lines its repaired class body then holds, each kept only when the
    parse is better (:func:`_cpp_reparse`), within ``_CPP_RETRY_BYTES``."""
    left = max(len(text), _CPP_RETRY_BYTES)
    for head in _CPP_TWO_NAME_CLASS_HEAD.finditer(source):
        start, end = _cpp_class_head_macro(best, head)
        if start == end:
            continue  # read right: no copy of the file for each such head
        trial = text[:start] + b" " * (end - start) + text[end:]
        if trial == text:
            continue
        if left < len(text):
            break
        left -= len(text)
        retry = parser.parse(trial)
        # The head read as a class puts its body's macro lines in a class
        # body (``FORWARD_WRITE(Bool, bool)`` in ``class MOZ_STACK_CLASS
        # MessageWriter final {``): blank those of this class too before
        # judging, and no other class's.
        keyword = retry.root_node.descendant_for_byte_range(head.start(), head.start() + 1)
        body = keyword.parent.child_by_field_name("body") if keyword and keyword.parent else None
        lines = (
            _cpp_blank_body_macro_lines(retry, trial, body.start_byte, body.end_byte)
            if body is not None else trial
        )
        if lines != trial:
            trial, retry = lines, parser.parse(lines)
        if _cpp_better_parse(retry, best, source):
            best, text = retry, trial
    return text, best


def _cpp_digest(source: bytes) -> bytes:
    """What names a file's bytes without holding them."""
    return hashlib.blake2b(source, digest_size=16).digest()


def _cpp_replaced(source: bytes, text: bytes) -> tuple[tuple[int, bytes], ...]:
    """Where ``text``, of the length of ``source``, has other bytes, and
    which: each run of them with its offset."""
    if text == source:
        return ()
    apart = (int.from_bytes(source, "big") ^ int.from_bytes(text, "big")).to_bytes(len(source), "big")
    return tuple((run.start(), text[run.start():run.end()]) for run in re.finditer(rb"[^\0]+", apart))


def _xpcom_qualified_name(
    scope: "tree_sitter.Node", source: bytes, name: str, unit: Optional[str],
) -> str:
    """The full name of the member ``name`` an XPCOM macro at namespace scope
    defines (``Foo::AddRef``, spelled with the macro's class argument): under
    the enclosing namespaces, with the trailing ones the class argument
    repeats dropped segment by segment (``NS_IMPL_ISUPPORTS(cache::ReadStream,
    ..)`` in ``namespace mozilla::dom::cache`` is
    ``mozilla::dom::cache::ReadStream``), and at the global namespace for a
    ``::``-rooted argument."""
    chain = [
        part for label in _cpp_scope_chain(scope, source, anonymous=unit)
        for part in label.split("::")
    ]
    written = name.split("::")
    if not written[0]:
        chain, written = [], written[1:]
    for overlap in range(min(len(written), len(chain)), 0, -1):
        if chain[-overlap:] == written[:overlap]:
            chain = chain[:-overlap]
            break
    return "::".join([*chain, *written])


def _emit_xpcom_members(
    analysis: FileAnalysis,
    tree: "tree_sitter.Tree",
    source: bytes,
    file_path: Path,
    rel_path: str,
    run: AnalysisRun,
    foreign: frozenset[str],
) -> None:
    """The members Gecko's XPCOM macros declare or define in this file
    (``cpp_xpcom``): a defined one is a ``method`` at the macro's span unless
    the file defines that qualified name by hand; a declared one joins its
    class's ``virtual_members`` / ``override_members``; ``NS_DECL_NSIFOO``
    adds ``nsIFoo`` to the class's ``declares_interfaces``."""
    calls = xpcom_macro_calls(tree, source, foreign)
    if not calls:
        return
    classes = {
        node.id: symbol for symbol in analysis.symbols
        if symbol.kind in _CPP_TYPE_KINDS
        and (node := analysis.node_for_symbol.get(symbol.id)) is not None
    }
    bases = {key: list((sym.meta or {}).get("base_classes") or ()) for key, sym in classes.items()}
    taken = {s.qualified_name for s in analysis.symbols if s.kind == "method"}
    unit = _cpp_unit(rel_path)
    file_stable_id = _analyzer._file_anchor(rel_path)
    newlines = [i for i, byte in enumerate(source) if byte == 0x0A]
    no_parameters = ArityFlags(
        param_count=0, has_defaults=False, has_varargs=False, has_kwargs=False,
    ).as_flags_str()
    for found in xpcom_members(tree, calls, bases):
        cls = classes.get(found.owner.id) if found.owner is not None else None
        if found.owner is not None and cls is None:
            continue  # a class the analyzer did not mint (unnamed)
        if not found.defined:
            assert cls is not None  # a declaration sits in a class body
            meta = cls.meta = cls.meta or {}
            if found.interface is not None:
                keys: tuple[str, ...] = ("declares_interfaces",)
                value = found.interface
            else:
                keys, value = ("virtual_members", "override_members"), found.member
            for key in keys:
                meta[key] = sorted({*meta.get(key, ()), value})
            continue
        name = f"{cls.name if cls is not None else found.written}::{found.member}"
        qualified = (
            f"{cls.qualified_name or cls.name}::{found.member}" if cls is not None
            else _xpcom_qualified_name(found.scope, source, name, unit)
        )
        name = name.removeprefix("::")
        if qualified in taken:
            continue
        taken.add(qualified)
        call = found.call
        start_line = bisect.bisect_left(newlines, call.start) + 1
        end_line = bisect.bisect_left(newlines, call.end) + 1
        symbol = Symbol(
            id=_make_symbol_id(str(file_path), start_line, end_line, name, "method"),
            name=name,
            qualified_name=qualified,
            kind="method",
            language="cpp",
            path=str(file_path),
            span=Span(
                start_line=start_line, end_line=end_line,
                start_col=call.start - (source.rfind(b"\n", 0, call.start) + 1),
                end_col=call.end - (source.rfind(b"\n", 0, call.end) + 1),
            ),
            origin=PASS_ID,
            origin_run_id=run.execution_id,
            meta={
                "expanded_from_macro": call.name, "runs_with_type": "trait_impl",
                "called_by_runtime": runtime_caller(found.member),
            },
            # No node of its own: no parameters, decorators or async marker
            # to read, so the shared formula takes them as absent, at a cost
            # that does not grow with the scope (a file of macros).
            stable_id=assemble_stable_id(
                "method", 0, no_parameters, "", file_stable_id, name,
                _cpp_scope_slot(found.scope, source, name),
            ),
        )
        analysis.add_symbol(symbol)
        analysis.symbol_by_name.setdefault(name, symbol)


#: The kinds that define a type a forward declaration names.
_CPP_TYPE_KINDS = frozenset({"class", "struct", "union"})


def _cpp_name_suffixes(name: str) -> list[str]:
    """``a::b::C`` -> ``["a::b::C", "b::C", "C"]``."""
    parts = name.split("::")
    return ["::".join(parts[i:]) for i in range(len(parts))]


def _cpp_undefined_forward_classes(
    candidates: list[Symbol], symbols: list[Symbol],
) -> list[Symbol]:
    """One class node per class the analyzed files name but never define.

    A forward declaration or elaborated specifier mints no class beside a
    definition (WI-rosog). A tree may hold none: rocksdb's ``db/`` declares
    ``class DB;`` and defines ``DB::Put`` out of class, the class itself
    being in ``include/``, outside the tree. The type's node is what the
    linkers bind ``DB::Open(..)``, a ``DB*`` receiver and the dispatch from
    ``DB::Put`` through, so such a class keeps ONE: its first forward
    declaration by path and position.
    Decided once every file is read, so neither the read order nor which
    file comes first decides it.

    Matched by ``qualified_name`` (namespaces and enclosing classes, template
    arguments dropped: a specialisation ``dbuffer_t<msg_t>`` defines
    ``dbuffer_t``), as a definition of ``ns::Outer::Impl`` meets ``class
    Impl;`` in ``Outer``; and when one of the two names is a ``::``-suffix
    of the other, since parse recovery can drop the namespace around one of
    them (libzmq's req.hpp reads ``namespace zmq { class socket_base_t; ..``
    as an ERROR, so its forward declaration is ``socket_base_t`` beside the
    definition ``zmq::socket_base_t``). ``a::X`` and ``b::X`` do not match.
    """
    defined: set[str] = set()
    suffixes: set[str] = set()
    for s in symbols:
        if s.kind in _CPP_TYPE_KINDS and s.qualified_name:
            name = _cpp_strip_template_args(s.qualified_name)
            defined.add(name)
            suffixes.update(_cpp_name_suffixes(name))
    first: dict[Optional[str], tuple[tuple[str, int, int], Symbol]] = {}
    for sym in candidates:
        name = _cpp_strip_template_args(sym.qualified_name or "")
        if name in suffixes or any(part in defined for part in _cpp_name_suffixes(name)):
            continue
        assert sym.span is not None  # minted with one
        key = (sym.path, sym.span.start_line, sym.span.start_col)
        if sym.qualified_name not in first or key < first[sym.qualified_name][0]:
            first[sym.qualified_name] = (key, sym)
    return [sym for _key, sym in sorted(first.values(), key=lambda pair: pair[0])]


class CppPass2Facts(NamedTuple):
    """What C++ Pass 2 reads from the run's Pass 1 besides the base loop's
    arguments (``CppAnalyzer.pass2_facts``). Every field is complete once
    Pass 1 ends, and Pass 2 only asks it questions: ``templates`` and
    ``include_closure`` fill memo tables as they answer, which a worker may
    lose and compute again with the same answer."""

    templates: Optional[_CppTemplateMembers]
    namespaces: "frozenset[str] | set[str]"
    constructed_parts: dict[str, Optional[_CppConstructedParts]]
    include_closure: Optional[IncludeClosure]


class CppPass1State(NamedTuple):
    """What C++ Pass 1 adds to for the run (``CppAnalyzer.fresh_pass1_state``):
    every field only gains entries as files are read, and no file's Pass 1
    reads what another's added."""

    prototypes: dict[str, list[list[dict[str, Any]]]]
    forward_classes: list[Symbol]
    templates: "_CppTemplateMembers"
    namespaces: set[str]
    constructed_parts: dict[str, Optional[_CppConstructedParts]]
    respelled: dict[bytes, tuple[tuple[int, bytes], ...]]


class CppFileEffects(NamedTuple):
    """What C++ Pass 2 of one file leaves for the run besides its edges
    (``CppAnalyzer.extract_file_edges``): its import table, keyed by the
    path as ``Symbol.path`` spells it, and the dispatch-table variables it
    drew calls from (``table_symbols`` of ``_extract_edges_from_tree``)."""

    import_scopes: dict[str, ImportScope]
    table_symbols: list[Symbol]


class CppAnalyzer(TreeSitterAnalyzer):
    """Tree-sitter-based C++ analyzer.

    Uses tree-sitter-cpp to parse C++ files and extract classes, structs,
    enums, functions, methods, include directives, call edges, and
    instantiation edges. Overrides ``register_symbol`` to prefer
    definitions (.cpp/.cc/.cxx) over declarations (.h/.hpp/.hxx).
    """

    lang = "cpp"
    file_patterns: ClassVar[list[str]] = ["*.cpp", "*.cc", "*.cxx", "*.h", "*.hpp", "*.hxx"]
    grammar_module = "tree_sitter_cpp"
    self_keywords: ClassVar[frozenset[str]] = frozenset({"this"})

    def parse_source(
        self, parser: "tree_sitter.Parser", source: bytes,
        foreign: Optional[frozenset[str]] = None,
    ) -> "tuple[bytes, tree_sitter.Tree]":
        """The file's own bytes and its parse, first with the attribute
        macros beside a declarator blanked where that has less damage
        (``void Lock() MOZ_CAPABILITY_ACQUIRE() {``;
        :func:`_cpp_blank_attribute_macros`); then, for a damaged file or one whose parse
        misreads a class head (``struct MOZ_STACK_CLASS Closure {`` parses,
        with no ERROR, as a function ``Closure``), the best parse with its
        class macros blanked (``_cpp_reparse``; WI-divus); for a
        file that calls Gecko's XPCOM macros, those calls blanked first and
        the class macros then whenever that adds no damage (``xpcom_parse``),
        kept when its damage is no greater than the parse it started from's
        (a damaged call, ``NS_DECL_NSIFOO{`` with a stray brace, can blank
        badly); else the file goes on as one with no calls. The members the
        calls declare are found either way (``_emit_xpcom_members`` reads the
        calls from the source). The
        analyzer reads text from the bytes, which the respelling does not
        change; both passes reparse through here, so they read one tree.
        An Objective-C++ file is first replaced by its C++ view
        (``objcxx.cpp_view``: same length; the same bytes for C++ with no
        ObjC, and for the view itself). A damaged parse is first retried with
        each declaration in a ``for`` condition respelled
        (``for_condition_respelling``), kept when it has less damage, and the
        later steps parse those bytes. ``foreign``: the XPCOM table names the
        tree defines itself, for a caller outside ``analyze()`` (the ObjC
        analyzer's reading of Objective-C++ files); else the run's.

        Inside ``analyze()`` the choice is made once for a file: Pass 2 asks
        again with the bytes returned here and parses the text chosen in
        Pass 1 (``_respelled``). A caller that names ``foreign`` is another
        analyzer, possibly on another thread while this one's run is going,
        and its set may differ from the run's, so its answer is neither kept
        nor taken from what is kept."""
        if self._respelled is None or foreign is not None:
            source, _text, tree = self._respell(parser, source, foreign)
            return source, tree
        replaced = self._respelled.get(_cpp_digest(source))
        if replaced is not None:
            chosen = bytearray(source)
            for at, other in replaced:
                chosen[at:at + len(other)] = other
            return source, parser.parse(bytes(chosen))
        source, text, tree = self._respell(parser, source, None)
        self._respelled[_cpp_digest(source)] = _cpp_replaced(source, text)
        return source, tree

    def _respell(
        self, parser: "tree_sitter.Parser", source: bytes,
        foreign: Optional[frozenset[str]],
    ) -> "tuple[bytes, bytes, tree_sitter.Tree]":
        """``parse_source``'s bytes, the text of the same length its tree is
        the parse of, and that tree."""
        source = cpp_view(source)
        tree = parser.parse(source)
        parsed = source
        respelled = for_condition_respelling(source) if tree.root_node.has_error else source
        if respelled != source:
            retry = parser.parse(respelled)
            if c_family_parse_damage(retry) < c_family_parse_damage(tree):
                tree, parsed = retry, respelled
        if foreign is None:
            foreign = self._xpcom_foreign or frozenset()
        calls = xpcom_macro_calls(tree, parsed, foreign)
        text, tree = _cpp_blank_attribute_macros(parser, tree, parsed)
        if calls:
            blanked, retry = xpcom_parse(parser, text, calls, _cpp_macro_respelling)
            if c_family_parse_damage(retry) <= c_family_parse_damage(tree):
                return (source, *_cpp_respell_heads(parser, retry, blanked, parsed))
        if not tree.root_node.has_error and not cpp_misread_class_heads(tree, text):
            return source, text, tree
        return (source, *_cpp_reparse(parser, tree, text))

    #: WI-hilum, live only inside ``analyze()``. Every prototype's parameters
    #: by qualified name (Pass 1), merged into the matching definitions'
    #: defaults at registration; and every callable definition by its name, so
    #: Pass 2 sees an overload set where ``global_symbols`` keeps one per name.
    _prototypes: Optional[dict[str, list[list[dict[str, Any]]]]] = None
    #: Every file's import table (``_cpp_import_scope``), live only inside
    #: ``analyze()``, handed over in ``AnalysisResult.import_scopes``.
    _import_scopes: Optional[dict[str, ImportScope]] = None
    #: What each class's constructors construct (``_cpp_constructed_parts``),
    #: by the class's qualified name; None where two definitions of one name
    #: disagree. Live only inside ``analyze()``.
    _constructed_parts: Optional[dict[str, Optional[_CppConstructedParts]]] = None
    #: What the run's files declare of class templates, and their members'
    #: symbols (``report_template_call``). Live only inside ``analyze()``.
    _templates: Optional[_CppTemplateMembers] = None
    #: Every namespace name the run's files define (each segment), live only
    #: inside ``analyze()``: which form a qualified call is reported in
    #: (``report_call``).
    _namespaces: Optional[set[str]] = None
    #: INV-zikul: the run's include graph, live only inside ``analyze()``.
    _include_closure: Optional[IncludeClosure] = None
    #: Dispatch-table variables the edge pass emits, added in ``post_process``.
    _table_symbols: Optional[list[Symbol]] = None
    #: The class every forward declaration or elaborated specifier would
    #: mint; ``post_process`` keeps one per class the run never defines.
    _forward_classes: Optional[list[Symbol]] = None
    #: The XPCOM table macros the run's tree ``#define``s with its own meaning
    #: (``cpp_xpcom.foreign_definitions``), live only inside ``analyze()``.
    _xpcom_foreign: Optional[frozenset[str]] = None
    #: What Pass 1 respelled of each file for its parse (``_cpp_replaced``),
    #: by the digest of the file's bytes, live only inside ``analyze()``: the
    #: offsets and bytes alone, no text and no tree.
    _respelled: Optional[dict[bytes, tuple[tuple[int, bytes], ...]]] = None
    #: The run's files (``find_cpp_files``), found once: the XPCOM pre-scan
    #: and pass 1 walk this list. Live only inside ``analyze()``.
    _run_files: Optional[list[Path]] = None
    #: Whether this run reads every file (no cap): its XPCOM set and its
    #: Objective-C++ files' functions are then the run's, shared with ObjC.
    _shares_run_facts: bool = False

    def _readable_files(
        self, repo_root: Path, max_files: Optional[int],
    ) -> Iterator[tuple[str, bytes]]:
        """The files Pass 1 reads, as ``(path, bytes)``, for the XPCOM
        pre-scan: in its order, an unreadable one skipped as Pass 1 skips it
        (an ``OSError``), and no more than ``max_files`` read ones."""
        read = 0
        for path in self._find_source_files(repo_root):
            if max_files is not None and read >= max_files:
                return
            try:
                data = path.read_bytes()
            except OSError:
                continue
            read += 1
            yield str(path), data

    def analyze(
        self, repo_root: Path, max_files: Optional[int] = None,
    ) -> AnalysisResult:
        """Run the base two-pass analysis with fresh overload indexes."""
        self._prototypes = {}
        self._import_scopes = {}
        self._constructed_parts = {}
        self._templates = _CppTemplateMembers()
        self._namespaces = set()
        self._include_closure = IncludeClosure(repo_root)
        self._table_symbols = []
        self._forward_classes = []
        self._run_files = list(find_cpp_files(repo_root))
        self._shares_run_facts = max_files is None and not file_budget_active()
        self._xpcom_foreign = (
            run_foreign_definitions(repo_root, lambda: self._run_files or ())
            if self._shares_run_facts
            else foreign_definitions(self._readable_files(repo_root, max_files))
        )
        self._respelled = {}
        try:
            result = super().analyze(repo_root, max_files)
            result.import_scopes = dict(self._import_scopes)
            return result
        finally:
            self._prototypes = None
            self._import_scopes = None
            self._constructed_parts = None
            self._templates = None
            self._namespaces = None
            self._include_closure = None
            self._table_symbols = None
            self._forward_classes = None
            self._xpcom_foreign = None
            self._respelled = None
            self._run_files = None
            self._shares_run_facts = False

    def post_process(
        self,
        symbols: list[Symbol],
        edges: list[Edge],
        usage_contexts: list[UsageContext],
        run: AnalysisRun,
    ) -> tuple[list[Symbol], list[Edge], list[UsageContext]]:
        """Add the dispatch-table variables the edge pass emitted (WI-dirij),
        and the class nodes of the classes the run only forward-declares
        (``_cpp_undefined_forward_classes``, WI-rosog)."""
        kept = _cpp_undefined_forward_classes(self._forward_classes or [], symbols)
        return symbols + list(self._table_symbols or ()) + kept, edges, usage_contexts

    def _find_source_files(self, repo_root: Path) -> Iterator[Path]:
        """Yield C++ files (headers before sources for declaration ordering):
        inside ``analyze()``, the one list its pre-scan and pass 1 share."""
        yield from self._run_files if self._run_files is not None else find_cpp_files(repo_root)

    def extract_symbols_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        run: AnalysisRun,
    ) -> FileAnalysis:
        analysis = _extract_symbols_from_tree(
            tree, source, file_path, rel_path, run, prototypes=self._prototypes,
            forward_classes=self._forward_classes, templates=self._templates,
        )
        if self._shares_run_facts:
            share_cxx_functions(file_path, analysis.symbols)
        _emit_xpcom_members(
            analysis, tree, source, file_path, rel_path, run, self._xpcom_foreign or frozenset(),
        )
        if self._templates is not None:
            self._templates.index(analysis.symbols)
        if self._namespaces is not None:
            self._namespaces.update(_cpp_namespace_names(tree.root_node, source))
        if self._constructed_parts is not None:
            _record_constructed_parts(analysis, source, self._constructed_parts)
        if self._include_closure is not None:
            _mark_exported_functions(
                analysis, source, self._include_closure.exported_functions(file_path, source))
        return analysis

    def register_symbol(
        self,
        symbol: Symbol,
        global_symbols: dict,
    ) -> None:
        """Register symbol by qualified name, preferring source over headers.

        Does NOT register short names — the ``NameResolver`` suffix index
        handles ``"compute"`` → ``"MyClass::compute"`` lookups. Registering
        short names would cause false exact matches when multiple types share
        a method name.

        WI-jusus chokepoint: field/variable data anchors are kept OUT of the
        call-resolution registry. A member field / global variable is never a
        call target, so registering it under its (possibly bare) name would
        clobber a same-named function's flat key or become a suffix-matched
        spurious call target. They remain in ``analysis.symbols`` (search /
        centrality / io-boundaries) since the output set is built independently
        of this registry.
        """
        if symbol.kind in ("field", "variable"):
            return
        if symbol.kind in ("function", "method"):
            _merge_prototype_defaults(symbol, self._prototypes or {})
        existing = global_symbols.get(symbol.name)
        if existing is None:
            global_symbols[symbol.name] = symbol
        else:
            sym_is_source = any(
                symbol.path.endswith(ext) for ext in ('.cpp', '.cc', '.cxx', '.mm')
            )
            existing_is_source = any(
                existing.path.endswith(ext) for ext in ('.cpp', '.cc', '.cxx', '.mm')
            )
            if sym_is_source and not existing_is_source:
                global_symbols[symbol.name] = symbol  # pragma: no cover

    declares_pass1_state: ClassVar[bool] = True
    #: Pass 2 reads what :meth:`pass2_facts` returns; it may run in forked
    #: workers.
    declares_pass2_facts: ClassVar[bool] = True

    def fresh_pass1_state(self) -> CppPass1State:
        """Empty Pass-1 state on ``self``, for a forked Pass-1 worker."""
        state = CppPass1State(
            prototypes={}, forward_classes=[], templates=_CppTemplateMembers(),
            namespaces=set(), constructed_parts={}, respelled={},
        )
        self._prototypes = state.prototypes
        self._forward_classes = state.forward_classes
        self._templates = state.templates
        self._namespaces = state.namespaces
        self._constructed_parts = state.constructed_parts
        self._respelled = state.respelled
        return state

    def merge_pass1_state(self, state: CppPass1State) -> None:
        """Add a run of later files' Pass-1 state to the run's: prototypes,
        forward declarations and template declarations keep file order; two
        files that disagree on a class's constructed parts leave None, as
        ``_record_constructed_parts`` does within one run."""
        if self._prototypes is not None:
            for name, lists in state.prototypes.items():
                self._prototypes.setdefault(name, []).extend(lists)
        if self._forward_classes is not None:
            self._forward_classes.extend(state.forward_classes)
        if self._templates is not None:
            self._templates.merge(state.templates)
        if self._namespaces is not None:
            self._namespaces.update(state.namespaces)
        if self._constructed_parts is not None:
            parts = self._constructed_parts
            for key, found in state.constructed_parts.items():
                parts[key] = found if parts.get(key, found) == found else None
        if self._respelled is not None:
            self._respelled.update(state.respelled)

    def pass2_facts(self) -> CppPass2Facts:
        """The Pass-1 facts C++ Pass 2 reads (``CppPass2Facts``)."""
        return CppPass2Facts(
            templates=self._templates,
            namespaces=self._namespaces or frozenset(),
            constructed_parts=self._constructed_parts or {},
            include_closure=self._include_closure,
        )

    def extract_file_edges(
        self,
        facts: CppPass2Facts,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        local_symbols: dict[str, Symbol],
        global_symbols: dict,
        run: AnalysisRun,
        import_aliases: dict[str, str],
        resolver: NameResolver,
    ) -> tuple[list[Edge], CppFileEffects]:
        """Pass 2 of one file from ``facts`` alone: its edges, and its
        import table and dispatch-table variables as its effects, which
        ``merge_file_effects`` adds to the run's."""
        effects = CppFileEffects(import_scopes={}, table_symbols=[])
        edges = _extract_edges_from_tree(
            tree, source, file_path, rel_path,
            local_symbols, global_symbols, run, resolver,
            namespace_aliases=import_aliases,
            field_type_registry=getattr(self, "_field_type_registry", None),
            file_symbols=self.file_symbols(local_symbols),
            import_scopes=effects.import_scopes,
            constructed_parts=facts.constructed_parts,
            templates=facts.templates,
            run_namespaces=facts.namespaces,
            include_closure=facts.include_closure,
            table_symbols=effects.table_symbols,
        )
        return edges, effects

    def merge_file_effects(self, facts: CppPass2Facts, effects: CppFileEffects) -> None:
        """Add one file's import table and dispatch-table variables to the
        run's (``_import_scopes``, ``_table_symbols``), in file order."""
        if self._import_scopes is not None:
            self._import_scopes.update(effects.import_scopes)
        if self._table_symbols is not None:
            self._table_symbols.extend(effects.table_symbols)

    def extract_edges_from_file(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
        file_path: Path,
        rel_path: str,
        local_symbols: dict[str, Symbol],
        global_symbols: dict,
        run: AnalysisRun,
        import_aliases: dict[str, str],
        resolver: NameResolver,
    ) -> list[Edge]:
        """One file's edges, its effects merged at once: what a caller
        outside the base loop (a test, another analyzer) gets."""
        facts = self.pass2_facts()
        edges, effects = self.extract_file_edges(
            facts, tree, source, file_path, rel_path, local_symbols,
            global_symbols, run, import_aliases, resolver,
        )
        self.merge_file_effects(facts, effects)
        return edges

    def get_import_aliases(
        self,
        tree: "tree_sitter.Tree",
        source: bytes,
    ) -> dict[str, str]:
        """Extract namespace aliases from C++ source (ADR-0007)."""
        return _extract_namespace_aliases(tree.root_node, source)


_analyzer = CppAnalyzer()


def is_cpp_tree_sitter_available() -> bool:
    """Check if tree-sitter with C++ grammar is available."""
    return _analyzer._check_grammar_available()


@register_analyzer("cpp", find_files=find_cpp_files)
def analyze_cpp(repo_root: Path) -> CppAnalysisResult:
    """Analyze all C++ files in a repository.

    Returns a CppAnalysisResult with symbols, edges, and provenance.
    If tree-sitter-cpp is not available, returns a skipped result.
    """
    return _analyzer.analyze(repo_root)
