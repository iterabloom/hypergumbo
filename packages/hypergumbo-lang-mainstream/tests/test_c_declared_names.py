# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/c.py
"""A C typedef and a function declared through a parameter-list macro are
named by the identifier they declare (WI-virir forms 1 and 2).

Form 1: a typedef was named after its last direct ``type_identifier``,
which for an array, pointer or function-pointer typedef is the BASE type:
``typedef U32 Table[16];`` was a typedef ``U32``, tied with the real ``U32``
and with every other ``U32[..]`` table of the file, and ``typedef int
(*handler_fn)(int);`` / ``typedef const char *cstr;`` (a primitive base)
emitted nothing. The name is now read through the declarator
(``c_family_declarator``): ``Table``, ``handler_fn``, ``cstr``.

Form 2: zlib's K&R compatibility macro, ``ZEXTERN const char * ZEXPORT
z_zlibVersion _Z_OF((void)) { .. }``, parses as a function ``_Z_OF`` whose
one parameter is the real, doubly parenthesised list and whose "return
type" is the real name. Such a definition or prototype is now named by that
identifier (``z_zlibVersion``).
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_mainstream.c import analyze_c

_TYPEDEFS = """\
typedef unsigned int U32;
typedef U32 Table[16];
typedef int (*handler_fn)(int);
typedef U32 Other[8];
typedef U32 (*fp_t)(U32);
typedef long NTSTATUS;
typedef NTSTATUS* PNTSTATUS;
typedef const char *cstr;
typedef struct S { int a; } S_t;
"""

_MACRO_LISTS = """\
#define _Z_OF(args) args
ZEXTERN const char * ZEXPORT z_zlibVersion _Z_OF((void)) { return 0; }
ZEXTERN long ZEXPORT z_inflateMark _Z_OF((z_streamp strm)) { return 0; }
int ZEXPORT deflateEnd _Z_OF((z_streamp strm));
int plain(int x) { return x; }
int _Z_OF((void)) { return 1; }
U32 takes_fn(U32 (U32)) { return 0; }
"""


def _named(root: Path, rel: str, text: str, kind: str) -> list[tuple[int, str]]:
    root.mkdir(parents=True, exist_ok=True)
    (root / rel).write_text(text)
    return sorted(
        (s.span.start_line, s.name) for s in analyze_c(root).symbols if s.kind == kind
    )


def test_typedefs_are_named_by_their_declarator(tmp_path: Path) -> None:
    assert _named(tmp_path, "t.c", _TYPEDEFS, "typedef") == [
        (1, "U32"), (2, "Table"), (3, "handler_fn"), (4, "Other"), (5, "fp_t"),
        (6, "NTSTATUS"), (7, "PNTSTATUS"), (8, "cstr"), (9, "S_t"),
    ]


def test_renamed_typedefs_no_longer_tie(tmp_path: Path) -> None:
    (tmp_path / "t.c").write_text(_TYPEDEFS)
    ids = [s.stable_id for s in analyze_c(tmp_path).symbols if s.kind == "typedef"]
    assert len(ids) == 9 and len(set(ids)) == 9


def test_a_parameter_list_macro_names_nothing(tmp_path: Path) -> None:
    assert _named(tmp_path, "z.c", _MACRO_LISTS, "function") == [
        (2, "z_zlibVersion"), (3, "z_inflateMark"), (4, "deflateEnd"), (5, "plain"),
        # Control: nothing names the function before the macro, so the macro's
        # name is all there is (as before).
        (6, "_Z_OF"),
        # Control: a parameter of function type (``U32 (U32)``) is no macro list.
        (7, "takes_fn"),
    ]


def test_a_typedef_whose_declarator_is_damaged_names_nothing(tmp_path: Path) -> None:
    """Control: parse recovery reads ``__attribute__((may_alias))`` as the
    declarator and leaves ``aliased_u32`` outside; wepoll's ``VOID(NTAPI*
    PIO_APC_ROUTINE)(..)`` damages the list. Neither is named after a
    stray identifier."""
    assert _named(tmp_path, "t.c", (
        "typedef uint32_t __attribute__((may_alias)) aliased_u32;\n"
        "typedef VOID(NTAPI* PIO_APC_ROUTINE)(PVOID ApcContext, ULONG Reserved);\n"
        "typedef int ok_t;\n"
    ), "typedef") == [(3, "ok_t")]
