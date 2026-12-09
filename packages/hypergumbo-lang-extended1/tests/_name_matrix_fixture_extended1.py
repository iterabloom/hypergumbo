# SPDX-License-Identifier: AGPL-3.0-or-later
"""The name-resolution fixture: one small program per call-emitting analyzer of the extended1 package.

This is NOT a test module (the leading underscore keeps pytest from collecting
it); ``test_name_resolution_matrix_extended1.py`` imports it. Run it as a script to print
the measured rows::

    python packages/hypergumbo-lang-extended1/tests/_name_matrix_fixture_extended1.py [language ...]

The mainstream package's ``_call_matrix_fixture.py`` asks what a receiver's type is, in the 17
languages that have classes. This one asks the question every call-emitting
analyzer has to answer, classes or not: WHICH DECLARATION DOES A NAME MEAN
when two files declare it.

THE PROGRAM. ``util`` declares ``helper`` (it yields 1). A decoy file declares
another ``helper`` and a ``local_fn`` (both yield 2). ``main`` makes ``util``
visible the way the language does it (an import, a ``source``, an
``#include``), declares its own ``local_fn`` (1) and holds two callers;
``bare`` holds the third and makes nothing visible:

===========  =========================================  ==========================
caller       the call                                   what it reaches
===========  =========================================  ==========================
via_import   ``helper()`` in ``main``                   ``util``'s helper
via_own      ``local_fn()`` in ``main``                 ``main``'s own local_fn
via_bare     ``helper()`` in ``bare``, nothing visible   nothing, or by the
                                                        language's own rule
===========  =========================================  ==========================

A declaration is told from its decoy by the digit it yields, read from the
source lines of the symbol the edge lands on.

ARMS. The decoy file is ``a_decoy`` or ``z_decoy``: read before or after every
other file. A cell that differs between the two arms is ``order:<first>/<last>``:
the analyzer bound whichever declaration it read first or last, which is a
guess. ``third=True`` adds a file ``m_spare`` declaring both names again
(yielding 3): a cell that is ``right`` only while a name has two holders shows
here.

CELLS. ``right`` / ``decoy``: the edge lands on that declaration. ``?``: on a
declaration that yields neither digit (the spare, or a prototype).
``unresolved``: an edge to a stand-in. ``no_edge``: no call edge names the
callee. ``n/a``: the caller is not written for this language. ``picked``:
``via_bare`` was bound although nothing in ``bare`` makes a declaration
visible (not used for the languages of ``ONE_NAMESPACE``, where a name needs
no import to be visible and ``right`` is the language's own answer).

Between the two ``RUNNER`` markers the text is the same in every package that
has this fixture (``tests/test_name_matrix_runner_copies.py`` compares them):
a package's tests cannot import another package's, so the runner is copied and
the copies are held equal by that test.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import tempfile
from pathlib import Path
from typing import Any, Callable

from hypergumbo_core.cli import run_behavior_map

Program = dict[str, str]


def ada(dp: str, third: bool) -> Program:
    def unit(name: str, n: int, names: tuple[str, ...]) -> dict[str, str]:
        spec = "".join(f"   function {f} (X : Integer) return Integer;\n" for f in names)
        body = "".join(f"   function {f} (X : Integer) return Integer is begin return {n}; end {f};\n" for f in names)
        return {f"{name.lower()}.ads": f"package {name} is\n{spec}end {name};\n",
                f"{name.lower()}.adb": f"package body {name} is\n{body}end {name};\n"}
    files = {
        **unit("Util", 1, ("Helper",)),
        **unit(f"{dp.upper()}Decoy", 2, ("Helper", "Local_Fn")),
        "main.ads": "package Main is\n   function Via_Import return Integer;\n   function Via_Own return Integer;\nend Main;\n",
        "main.adb": ("with Util; use Util;\n\npackage body Main is\n"
                     "   function Local_Fn (X : Integer) return Integer is begin return 1; end Local_Fn;\n\n"
                     "   function Via_Import return Integer is\n   begin\n      return Helper (0);\n   end Via_Import;\n\n"
                     "   function Via_Own return Integer is\n   begin\n      return Local_Fn (0);\n   end Via_Own;\n"
                     "end Main;\n"),
        "bare.ads": "package Bare is\n   function Via_Bare return Integer;\nend Bare;\n",
        "bare.adb": ("package body Bare is\n   function Via_Bare return Integer is\n   begin\n"
                     "      return Helper (0);\n   end Via_Bare;\nend Bare;\n"),
    }
    if third:
        files.update(unit("M_Spare", 3, ("Helper", "Local_Fn")))
    return files


def apex(dp: str, third: bool) -> Program:
    both = ("public class {c} {{\n    public static Integer helper() {{\n        return {n};\n    }}\n\n"
            "    public static Integer local_fn() {{\n        return {n};\n    }}\n}}\n")
    files = {
        "util.cls": "public class Util {\n    public static Integer helper() {\n        return 1;\n    }\n}\n",
        f"{dp}decoy.cls": both.format(c=f"{dp.upper()}Decoy", n=2),
        "main.cls": ("public class Main {\n    private static Integer local_fn() {\n        return 1;\n    }\n\n"
                     "    public static Integer via_import() {\n        return Util.helper();\n    }\n\n"
                     "    public static Integer via_own() {\n        return local_fn();\n    }\n}\n"),
        "bare.cls": "public class Bare {\n    public static Integer via_bare() {\n        return helper();\n    }\n}\n",
    }
    if third:
        files["m_spare.cls"] = both.format(c="M_Spare", n=3)
    return files


def asm(dp: str, third: bool) -> Program:
    both = "section .text\n\nhelper: mov eax, {n}\n    ret\n\nlocal_fn: mov eax, {n}\n    ret\n"
    files = {
        "util.asm": "section .text\nglobal helper\n\nhelper: mov eax, 1\n    ret\n",
        f"{dp}decoy.asm": both.format(n=2),
        "main.asm": ("section .text\nextern helper\nglobal via_import\nglobal via_own\n\n"
                     "local_fn: mov eax, 1\n    ret\n\n"
                     "via_import:\n    call helper\n    ret\n\nvia_own:\n    call local_fn\n    ret\n"),
        "bare.asm": "section .text\nglobal via_bare\n\nvia_bare:\n    call helper\n    ret\n",
    }
    if third:
        files["m_spare.asm"] = both.format(n=3)
    return files


def circom(dp: str, third: bool) -> Program:
    head = "pragma circom 2.0.0;\n\n"
    both = head + "function helper() {{\n    return {n};\n}}\n\nfunction local_fn() {{\n    return {n};\n}}\n"
    files = {
        "util.circom": head + "function helper() {\n    return 1;\n}\n",
        f"{dp}decoy.circom": both.format(n=2),
        "main.circom": (head + 'include "util.circom";\n\nfunction local_fn() {\n    return 1;\n}\n\n'
                        "function via_import() {\n    return helper();\n}\n\n"
                        "function via_own() {\n    return local_fn();\n}\n"),
        "bare.circom": head + "function via_bare() {\n    return helper();\n}\n",
    }
    if third:
        files["m_spare.circom"] = both.format(n=3)
    return files


def d_lang(dp: str, third: bool) -> Program:
    both = "module {m};\n\nint helper() {{\n    return {n};\n}}\n\nint local_fn() {{\n    return {n};\n}}\n"
    files = {
        "util.d": "module util;\n\nint helper() {\n    return 1;\n}\n",
        f"{dp}decoy.d": both.format(m=f"{dp}decoy", n=2),
        "main.d": ("module main;\n\nimport util;\n\nprivate int local_fn() {\n    return 1;\n}\n\n"
                   "int via_import() {\n    return helper();\n}\n\nint via_own() {\n    return local_fn();\n}\n"),
        "bare.d": "module bare;\n\nint via_bare() {\n    return helper();\n}\n",
    }
    if third:
        files["m_spare.d"] = both.format(m="m_spare", n=3)
    return files


def fennel(dp: str, third: bool) -> Program:
    both = "(fn helper []\n  {n})\n\n(fn local_fn []\n  {n})\n\n{{: helper : local_fn}}\n"
    files = {
        "util.fnl": "(fn helper []\n  1)\n\n{: helper}\n",
        f"{dp}decoy.fnl": both.format(n=2),
        "main.fnl": ('(local {: helper} (require :util))\n\n(fn local_fn []\n  1)\n\n'
                     "(fn via_import []\n  (helper))\n\n(fn via_own []\n  (local_fn))\n\n{: via_import : via_own}\n"),
        "bare.fnl": "(fn via_bare []\n  (helper))\n\n{: via_bare}\n",
    }
    if third:
        files["m_spare.fnl"] = both.format(n=3)
    return files


def fish(dp: str, third: bool) -> Program:
    both = "function helper\n    echo {n}\nend\n\nfunction local_fn\n    echo {n}\nend\n"
    files = {
        "util.fish": "function helper\n    echo 1\nend\n",
        f"{dp}decoy.fish": both.format(n=2),
        "main.fish": ("source ./util.fish\n\nfunction local_fn\n    echo 1\nend\n\n"
                      "function via_import\n    helper\nend\n\nfunction via_own\n    local_fn\nend\n"),
        "bare.fish": "function via_bare\n    helper\nend\n",
    }
    if third:
        files["m_spare.fish"] = both.format(n=3)
    return files


def gdscript(dp: str, third: bool) -> Program:
    both = "extends RefCounted\n\n\nstatic func helper() -> int:\n\treturn {n}\n\n\nstatic func local_fn() -> int:\n\treturn {n}\n"
    files = {
        "util.gd": "extends RefCounted\n\n\nstatic func helper() -> int:\n\treturn 1\n",
        f"{dp}decoy.gd": both.format(n=2),
        "main.gd": ('extends Node\n\nconst Util = preload("res://util.gd")\n\n\n'
                    "func local_fn() -> int:\n\treturn 1\n\n\n"
                    "func via_import() -> int:\n\treturn Util.helper()\n\n\n"
                    "func via_own() -> int:\n\treturn local_fn()\n"),
        "bare.gd": "extends Node\n\n\nfunc via_bare() -> int:\n\treturn helper()\n",
    }
    if third:
        files["m_spare.gd"] = both.format(n=3)
    return files


def gleam(dp: str, third: bool) -> Program:
    both = "pub fn helper() -> Int {{\n  {n}\n}}\n\npub fn local_fn() -> Int {{\n  {n}\n}}\n"
    files = {
        "src/util.gleam": "pub fn helper() -> Int {\n  1\n}\n",
        f"src/{dp}decoy.gleam": both.format(n=2),
        "src/main.gleam": ("import util.{helper}\n\nfn local_fn() -> Int {\n  1\n}\n\n"
                           "pub fn via_import() -> Int {\n  helper()\n}\n\npub fn via_own() -> Int {\n  local_fn()\n}\n"),
        "src/bare.gleam": "pub fn via_bare() -> Int {\n  helper()\n}\n",
    }
    if third:
        files["src/m_spare.gleam"] = both.format(n=3)
    return files


def hack(dp: str, third: bool) -> Program:
    both = ("namespace {ns};\n\nfunction helper(): int {{\n  return {n};\n}}\n\n"
            "function local_fn(): int {{\n  return {n};\n}}\n")
    files = {
        "util.hack": "namespace Util;\n\nfunction helper(): int {\n  return 1;\n}\n",
        f"{dp}decoy.hack": both.format(ns="Decoy", n=2),
        "main.hack": ("namespace Main;\n\nuse function Util\\helper;\n\nfunction local_fn(): int {\n  return 1;\n}\n\n"
                      "function via_import(): int {\n  return helper();\n}\n\n"
                      "function via_own(): int {\n  return local_fn();\n}\n"),
        "bare.hack": "namespace Bare;\n\nfunction via_bare(): int {\n  return helper();\n}\n",
    }
    if third:
        files["m_spare.hack"] = both.format(ns="Spare", n=3)
    return files


def haxe(dp: str, third: bool) -> Program:
    both = ("class {c} {{\n    public static function helper():Int {{\n        return {n};\n    }}\n\n"
            "    public static function local_fn():Int {{\n        return {n};\n    }}\n}}\n")
    decoy = f"{dp.upper()}decoy"
    files = {
        "Util.hx": "class Util {\n    public static function helper():Int {\n        return 1;\n    }\n}\n",
        f"{decoy}.hx": both.format(c=decoy, n=2),
        "Main.hx": ("import Util.helper;\n\nclass Main {\n    static function local_fn():Int {\n        return 1;\n    }\n\n"
                    "    public static function via_import():Int {\n        return helper();\n    }\n\n"
                    "    public static function via_own():Int {\n        return local_fn();\n    }\n}\n"),
        "Bare.hx": "class Bare {\n    public static function via_bare():Int {\n        return helper();\n    }\n}\n",
    }
    if third:
        files["M_spare.hx"] = both.format(c="M_spare", n=3)
    return files


def janet(dp: str, third: bool) -> Program:
    both = "(defn helper []\n  {n})\n\n(defn local_fn []\n  {n})\n"
    files = {
        "util.janet": "(defn helper []\n  1)\n",
        f"{dp}decoy.janet": both.format(n=2),
        "main.janet": ("(use ./util)\n\n(defn- local_fn []\n  1)\n\n"
                       "(defn via_import []\n  (helper))\n\n(defn via_own []\n  (local_fn))\n"),
        "bare.janet": "(defn via_bare []\n  (helper))\n",
    }
    if third:
        files["m_spare.janet"] = both.format(n=3)
    return files


def llvm_ir(dp: str, third: bool) -> Program:
    both = ("define internal i32 @helper() {{\n  ret i32 {n}\n}}\n\n"
            "define internal i32 @local_fn() {{\n  ret i32 {n}\n}}\n")
    files = {
        "util.ll": "define i32 @helper() {\n  ret i32 1\n}\n",
        f"{dp}decoy.ll": both.format(n=2),
        "main.ll": ("declare i32 @helper()\n\ndefine internal i32 @local_fn() {\n  ret i32 1\n}\n\n"
                    "define i32 @via_import() {\n  %r = call i32 @helper()\n  ret i32 %r\n}\n\n"
                    "define i32 @via_own() {\n  %r = call i32 @local_fn()\n  ret i32 %r\n}\n"),
        "bare.ll": "define i32 @via_bare() {\n  %r = call i32 @helper()\n  ret i32 %r\n}\n",
    }
    if third:
        files["m_spare.ll"] = both.format(n=3)
    return files


def luau(dp: str, third: bool) -> Program:
    both = ("local function helper(): number\n\treturn {n}\nend\n\n"
            "local function local_fn(): number\n\treturn {n}\nend\n\nreturn {{ helper = helper, local_fn = local_fn }}\n")
    files = {
        "util.luau": "local function helper(): number\n\treturn 1\nend\n\nreturn { helper = helper }\n",
        f"{dp}decoy.luau": both.format(n=2),
        "main.luau": ('local util = require("./util")\nlocal helper = util.helper\n\n'
                      "local function local_fn(): number\n\treturn 1\nend\n\n"
                      "local function via_import(): number\n\treturn helper()\nend\n\n"
                      "local function via_own(): number\n\treturn local_fn()\nend\n\n"
                      "return { via_import = via_import, via_own = via_own }\n"),
        "bare.luau": ("local function via_bare(): number\n\treturn helper()\nend\n\n"
                      "return { via_bare = via_bare }\n"),
    }
    if third:
        files["m_spare.luau"] = both.format(n=3)
    return files


def nim(dp: str, third: bool) -> Program:
    both = "proc helper*(): int =\n  {n}\n\nproc local_fn*(): int =\n  {n}\n"
    files = {
        "util.nim": "proc helper*(): int =\n  1\n",
        f"{dp}decoy.nim": both.format(n=2),
        "main.nim": ("import util\n\nproc local_fn(): int =\n  1\n\n"
                     "proc via_import*(): int =\n  helper()\n\nproc via_own*(): int =\n  local_fn()\n"),
        "bare.nim": "proc via_bare*(): int =\n  helper()\n",
    }
    if third:
        files["m_spare.nim"] = both.format(n=3)
    return files


def odin(dp: str, third: bool) -> Program:
    both = ("package {p}\n\nhelper :: proc() -> int {{\n\treturn {n}\n}}\n\n"
            "local_fn :: proc() -> int {{\n\treturn {n}\n}}\n")
    files = {
        "util/util.odin": "package util\n\nhelper :: proc() -> int {\n\treturn 1\n}\n",
        f"{dp}decoy/decoy.odin": both.format(p=f"{dp}decoy", n=2),
        "main/main.odin": ('package main\n\nimport "../util"\n\nlocal_fn :: proc() -> int {\n\treturn 1\n}\n\n'
                           "via_import :: proc() -> int {\n\treturn util.helper()\n}\n\n"
                           "via_own :: proc() -> int {\n\treturn local_fn()\n}\n"),
        "bare/bare.odin": "package bare\n\nvia_bare :: proc() -> int {\n\treturn helper()\n}\n",
    }
    if third:
        files["m_spare/spare.odin"] = both.format(p="m_spare", n=3)
    return files


def pascal(dp: str, third: bool) -> Program:
    def unit(name: str, n: int, names: tuple[str, ...]) -> str:
        heads = "".join(f"function {f}: Integer;\n" for f in names)
        bodies = "".join(f"function {f}: Integer;\nbegin\n  {f} := {n};\nend;\n\n" for f in names)
        return f"unit {name};\n\ninterface\n\n{heads}\nimplementation\n\n{bodies}end.\n"
    files = {
        "util.pas": unit("util", 1, ("helper",)),
        f"{dp}decoy.pas": unit(f"{dp}decoy", 2, ("helper", "local_fn")),
        "main.pas": ("unit main;\n\ninterface\n\nfunction via_import: Integer;\nfunction via_own: Integer;\n\n"
                     "implementation\n\nuses util;\n\nfunction local_fn: Integer;\nbegin\n  local_fn := 1;\nend;\n\n"
                     "function via_import: Integer;\nbegin\n  via_import := helper();\nend;\n\n"
                     "function via_own: Integer;\nbegin\n  via_own := local_fn();\nend;\n\nend.\n"),
        "bare.pas": ("unit bare;\n\ninterface\n\nfunction via_bare: Integer;\n\nimplementation\n\n"
                     "function via_bare: Integer;\nbegin\n  via_bare := helper();\nend;\n\nend.\n"),
    }
    if third:
        files["m_spare.pas"] = unit("m_spare", 3, ("helper", "local_fn"))
    return files


def pony(dp: str, third: bool) -> Program:
    both = "primitive {t}\n  fun helper(): U32 =>\n    {n}\n\n  fun local_fn(): U32 =>\n    {n}\n"
    files = {
        "util/util.pony": "primitive Util\n  fun helper(): U32 =>\n    1\n",
        f"{dp}decoy/decoy.pony": both.format(t="Decoy", n=2),
        "main/main.pony": ('use "../util"\n\nactor Main\n  new create(env: Env) =>\n    None\n\n'
                           "  fun local_fn(): U32 =>\n    1\n\n"
                           "  fun via_import(): U32 =>\n    Util.helper()\n\n"
                           "  fun via_own(): U32 =>\n    local_fn()\n"),
        "bare/bare.pony": "primitive Bare\n  fun via_bare(): U32 =>\n    helper()\n",
    }
    if third:
        files["m_spare/spare.pony"] = both.format(t="Spare", n=3)
    return files


def solidity(dp: str, third: bool) -> Program:
    head = "// SPDX-License-Identifier: MIT\npragma solidity ^0.8.0;\n\n"
    both = (head + "function helper() pure returns (uint256) {{\n    return {n};\n}}\n\n"
            "function local_fn() pure returns (uint256) {{\n    return {n};\n}}\n")
    files = {
        "util.sol": head + "function helper() pure returns (uint256) {\n    return 1;\n}\n",
        f"{dp}decoy.sol": both.format(n=2),
        "main.sol": (head + 'import {helper} from "./util.sol";\n\n'
                     "function local_fn() pure returns (uint256) {\n    return 1;\n}\n\n"
                     "function via_import() pure returns (uint256) {\n    return helper();\n}\n\n"
                     "function via_own() pure returns (uint256) {\n    return local_fn();\n}\n"),
        "bare.sol": head + "function via_bare() pure returns (uint256) {\n    return helper();\n}\n",
    }
    if third:
        files["m_spare.sol"] = both.format(n=3)
    return files


def tcl(dp: str, third: bool) -> Program:
    both = "proc helper {{}} {{\n    return {n}\n}}\n\nproc local_fn {{}} {{\n    return {n}\n}}\n"
    files = {
        "util.tcl": "proc helper {} {\n    return 1\n}\n",
        f"{dp}decoy.tcl": both.format(n=2),
        "main.tcl": ("source [file join [file dirname [info script]] util.tcl]\n\n"
                     "proc local_fn {} {\n    return 1\n}\n\n"
                     "proc via_import {} {\n    return [helper]\n}\n\nproc via_own {} {\n    return [local_fn]\n}\n"),
        "bare.tcl": "proc via_bare {} {\n    return [helper]\n}\n",
    }
    if third:
        files["m_spare.tcl"] = both.format(n=3)
    return files


def twig(dp: str, third: bool) -> Program:
    # A macro's span is its ``{% macro %}`` directive, so each declaration is one
    # line holding the digit it yields.
    both = "{{% macro helper(x) %}}{n}{{% endmacro %}}\n{{% macro local_fn(x) %}}{n}{{% endmacro %}}\n"
    files = {
        "util.twig": "{% macro helper(x) %}1{% endmacro %}\n",
        f"{dp}decoy.twig": both.format(n=2),
        # Another template's macro is unresolved (WI-jukag); the template's own,
        # through ``_self``, is bound.
        "main.twig": ("{% import 'util.twig' as util %}\n{% macro local_fn(x) %}1{% endmacro %}\n"
                      "{% macro via_import() %}{{ util.helper(0) }}{% endmacro %}\n"
                      "{% macro via_own() %}{{ _self.local_fn(0) }}{% endmacro %}\n"),
        "bare.twig": "{% macro via_bare() %}{{ helper(0) }}{% endmacro %}\n",
    }
    if third:
        files["m_spare.twig"] = both.format(n=3)
    return files


def v_lang(dp: str, third: bool) -> Program:
    both = "module {m}\n\npub fn helper() int {{\n\treturn {n}\n}}\n\npub fn local_fn() int {{\n\treturn {n}\n}}\n"
    files = {
        "util/util.v": "module util\n\npub fn helper() int {\n\treturn 1\n}\n",
        f"{dp}decoy/decoy.v": both.format(m=f"{dp}decoy", n=2),
        "main/main.v": ("module main\n\nimport util\n\nfn local_fn() int {\n\treturn 1\n}\n\n"
                        "fn via_import() int {\n\treturn util.helper()\n}\n\nfn via_own() int {\n\treturn local_fn()\n}\n"),
        "bare/bare.v": "module bare\n\npub fn via_bare() int {\n\treturn helper()\n}\n",
    }
    if third:
        files["m_spare/spare.v"] = both.format(m="m_spare", n=3)
    return files


def verilog(dp: str, third: bool) -> Program:
    both = ("package {p};\n  function automatic int helper();\n    return {n};\n  endfunction\n\n"
            "  function automatic int local_fn();\n    return {n};\n  endfunction\nendpackage\n")
    files = {
        "util.sv": "package util;\n  function automatic int helper();\n    return 1;\n  endfunction\nendpackage\n",
        f"{dp}decoy.sv": both.format(p=f"{dp}decoy", n=2),
        "main.sv": ("module main;\n  import util::*;\n\n  function automatic int local_fn();\n    return 1;\n  endfunction\n\n"
                    "  function automatic int via_import();\n    return helper();\n  endfunction\n\n"
                    "  function automatic int via_own();\n    return local_fn();\n  endfunction\nendmodule\n"),
        "bare.sv": "module bare;\n  function automatic int via_bare();\n    return helper();\n  endfunction\nendmodule\n",
    }
    if third:
        files["m_spare.sv"] = both.format(p="m_spare", n=3)
    return files


def vhdl(dp: str, third: bool) -> Program:
    def package(name: str, n: int, names: tuple[str, ...]) -> str:
        spec = "".join(f"  function {f}(x : integer) return integer;\n" for f in names)
        body = "".join(f"  function {f}(x : integer) return integer is begin return {n}; end function;\n"
                       for f in names)
        return f"package {name} is\n{spec}end package;\n\npackage body {name} is\n{body}end package body;\n"
    files = {
        "util.vhd": package("util", 1, ("helper",)),
        f"{dp}decoy.vhd": package(f"{dp}decoy", 2, ("helper", "local_fn")),
        # The use clause is the package's context clause; its body sees it (IEEE 1076-2008 §13.4).
        "main.vhd": ("use work.util.all;\n\npackage main is\nend package;\n\npackage body main is\n"
                     "  function local_fn(x : integer) return integer is begin return 1; end function;\n\n"
                     "  function via_import return integer is\n  begin\n    return helper(0);\n  end function;\n\n"
                     "  function via_own return integer is\n  begin\n    return local_fn(0);\n  end function;\n"
                     "end package body;\n"),
        "bare.vhd": ("package bare is\nend package;\n\npackage body bare is\n"
                     "  function via_bare return integer is\n  begin\n    return helper(0);\n  end function;\n"
                     "end package body;\n"),
    }
    if third:
        files["m_spare.vhd"] = package("m_spare", 3, ("helper", "local_fn"))
    return files


def zig(dp: str, third: bool) -> Program:
    both = "fn helper() i32 {{\n    return {n};\n}}\n\nfn local_fn() i32 {{\n    return {n};\n}}\n"
    files = {
        "util.zig": "pub fn helper() i32 {\n    return 1;\n}\n",
        f"{dp}decoy.zig": both.format(n=2),
        "main.zig": ('const util = @import("util.zig");\n\nfn local_fn() i32 {\n    return 1;\n}\n\n'
                     "pub fn via_import() i32 {\n    return util.helper();\n}\n\n"
                     "pub fn via_own() i32 {\n    return local_fn();\n}\n"),
        "bare.zig": "pub fn via_bare() i32 {\n    return helper();\n}\n",
    }
    if third:
        files["m_spare.zig"] = both.format(n=3)
    return files


LANGS: dict[str, Callable[[str, bool], Program]] = {
    "ada": ada, "apex": apex, "asm": asm, "circom": circom, "d_lang": d_lang, "fennel": fennel, "fish": fish,
    "gdscript": gdscript, "gleam": gleam, "hack": hack, "haxe": haxe, "janet": janet, "llvm_ir": llvm_ir,
    "luau": luau, "nim": nim, "odin": odin, "pascal": pascal, "pony": pony, "solidity": solidity, "tcl": tcl,
    "twig": twig, "v_lang": v_lang, "verilog": verilog, "vhdl": vhdl, "zig": zig,
}

#: Languages where a name is visible without anything written in the calling
#: file. None of this package's measured languages: each one's program makes
#: ``util`` visible by a form the bare file lacks (an import, ``use``, ``with``,
#: ``include``, ``source``, ``extern`` / ``declare``, ``uses``, ``require``), so
#: ``via_bare`` bound to a declaration is a pick everywhere here.
ONE_NAMESPACE: frozenset[str] = frozenset()

# --- RUNNER (identical in every package's copy) -------------------------------
SHAPES = [("import", "via_import", "helper"), ("own", "via_own", "local_fn"), ("bare", "via_bare", "helper")]
ARMS = ["a_", "z_"]


def write_arm(root: Path, lang: str, decoy_prefix: str, *, third: bool = False) -> Path:
    """Write one arm of one language under ``root`` and return its directory."""
    directory = root / f"{lang}__{decoy_prefix}th{int(third)}"
    for rel, text in LANGS[lang](decoy_prefix, third).items():
        path = directory / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return directory


def survey(directory: Path) -> dict[str, Any]:
    """The behavior map of ``directory``, as the CLI would write it."""
    with tempfile.TemporaryDirectory() as out:
        sink = io.StringIO()
        with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
            run_behavior_map(directory, out_path=Path(out) / "map.json", progress=False,
                             enable_handler_slices=False, no_sketch_fan_out=True,
                             include_sketch_precomputed=False)
        return json.loads((Path(out) / "map.json").read_text())


def _names(text: str, target: str) -> bool:
    return bool(re.search(rf"(?<![A-Za-z0-9_]){target}(?![A-Za-z0-9_])", text, re.IGNORECASE))


def _side(directory: Path, node: dict[str, Any]) -> str:
    """"right" / "decoy" by the digit the declaration yields; "?" when its lines show neither."""
    span = node.get("span") or {}
    try:
        lines = (directory / node["path"]).read_text().splitlines()
    except OSError:
        return "?"
    text = "\n".join(lines[span.get("start_line", 1) - 1: span.get("end_line", 0)])
    one = bool(re.search(r"(?<![\w.])1(?!\w|\.\d)", text))
    two = bool(re.search(r"(?<![\w.])2(?!\w|\.\d)", text))
    if one != two:
        return "right" if one else "decoy"
    return "?"


def _declared(node: dict[str, Any]) -> bool:
    return bool(node.get("path")) and node.get("kind") != "external_symbol" and not node.get("protocol_origin")


def callers(behavior_map: dict[str, Any], caller: str) -> set[str]:
    """Ids of the declared symbols whose name ends in ``caller`` (an arity suffix, ``name/0``, set aside)."""
    return {n["id"] for n in behavior_map["nodes"] if _declared(n) and n.get("kind") != "file"
            and re.split(r"[.:/#\\]+", re.sub(r"/\d+$", "", n["name"]))[-1].lower() == caller}


def arm_cell(behavior_map: dict[str, Any], directory: Path, lang: str, shape: str, caller: str,
             target: str) -> tuple[str, set[str]]:
    """One arm's verdict for one caller and the resolution marks of the resolved edges behind it."""
    sources = callers(behavior_map, caller)
    if not sources:
        return "n/a", set()
    nodes = {n["id"]: n for n in behavior_map["nodes"]}
    sides: set[str] = set()
    marks: set[str] = set()
    for edge in behavior_map["edges"]:
        if edge["src"] not in sources or edge["type"] != "calls":
            continue
        meta = edge.get("meta") or {}
        if meta.get("superseded_by"):
            continue
        dst = nodes.get(edge["dst"])
        if dst is not None and _names(dst["name"], target):
            sides.add(_side(directory, dst) if _declared(dst) else "unresolved")
        elif dst is None and _names(edge["dst"], target):
            sides.add("unresolved")
        else:
            continue
        marks |= {meta["resolved_by"]} if "resolved_by" in meta else set(meta.get("resolved_by_values", ()))
    if not sides:
        return "no_edge", set()
    if shape == "bare" and lang not in ONE_NAMESPACE and sides & {"right", "decoy", "?"}:
        return "picked", marks
    return "+".join(sorted(sides)), marks


def missing_declarations(behavior_map: dict[str, Any], directory: Path) -> set[str]:
    """Declarations of the program that have no symbol: ``"<name>:<right|decoy>"``."""
    missing = set()
    for target in ("helper", "local_fn"):
        got = {_side(directory, n) for n in behavior_map["nodes"]
               if _declared(n) and n.get("kind") != "file" and _names(n["name"], target)}
        missing |= {f"{target}:{want}" for want in ("right", "decoy") if want not in got}
    return missing


class Measured:
    """What one language's arms gave: per shape the collapsed cell over the two
    arms, the resolution marks behind it (sorted, joined with ``|``; ``-`` for
    none) and the cell with a third holder of each name; the declarations with
    no symbol in some arm, and the callers with none."""

    def __init__(self) -> None:
        self.cells: dict[str, str] = {}
        self.marks: dict[str, str] = {}
        self.third: dict[str, str] = {}
        self.missing: set[str] = set()
        self.absent_callers: set[str] = set()


def _collapse(first: str, last: str) -> str:
    return first if first == last else f"order:{first}/{last}"


def measure(root: Path, lang: str) -> Measured:
    """Run the arms of ``lang`` under ``root``."""
    out = Measured()
    per: dict[bool, dict[str, list[str]]] = {third: {shape: [] for shape, _, _ in SHAPES} for third in (False, True)}
    marks: dict[str, set[str]] = {shape: set() for shape, _, _ in SHAPES}
    for third in (False, True):
        for prefix in ARMS:
            directory = write_arm(root, lang, prefix, third=third)
            behavior_map = survey(directory)
            if not third:
                out.missing |= missing_declarations(behavior_map, directory)
                out.absent_callers |= {caller for _, caller, _ in SHAPES if not callers(behavior_map, caller)}
            for shape, caller, target in SHAPES:
                verdict, by = arm_cell(behavior_map, directory, lang, shape, caller, target)
                per[third][shape].append(verdict)
                if not third:
                    marks[shape] |= by
    for shape, _, _ in SHAPES:
        out.cells[shape] = _collapse(*per[False][shape])
        out.third[shape] = _collapse(*per[True][shape])
        out.marks[shape] = "|".join(sorted(marks[shape])) or "-"
    return out


def main() -> None:  # pragma: no cover - a printing aid, run by hand
    """Print the measured rows of the languages named on the command line (all of them when none is)."""
    import sys
    shapes = [shape for shape, _, _ in SHAPES]
    print("| language | " + " | ".join(shapes) + " | no symbol for | no caller |")
    print("|---|" + "---|" * (len(shapes) + 2))
    with tempfile.TemporaryDirectory() as root:
        for lang in sys.argv[1:] or sorted(LANGS):
            got = measure(Path(root), lang)
            row = []
            for shape in shapes:
                cell = got.cells[shape]
                cell += f" [{got.marks[shape]}]" if got.marks[shape] != "-" else ""
                cell += f" {{3: {got.third[shape]}}}" if got.third[shape] != got.cells[shape] else ""
                row.append(cell)
            print(f"| {lang} | " + " | ".join(row) + " | " + (", ".join(sorted(got.missing)) or "-")
                  + " | " + (", ".join(sorted(got.absent_callers)) or "-") + " |")
# --- END RUNNER ---------------------------------------------------------------


if __name__ == "__main__":
    main()
