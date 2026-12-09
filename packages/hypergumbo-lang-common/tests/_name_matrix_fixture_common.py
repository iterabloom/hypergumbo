# SPDX-License-Identifier: AGPL-3.0-or-later
"""The name-resolution fixture for the common languages: one small program per call-emitting analyzer.

This is NOT a test module (the leading underscore keeps pytest from collecting
it); ``test_name_resolution_matrix_common.py`` imports it. Run it as a script to print
the measured rows::

    python packages/hypergumbo-lang-common/tests/_name_matrix_fixture_common.py [language ...]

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


def clojure(dp: str, third: bool) -> Program:
    both = "(ns {ns})\n\n(defn helper []\n  {n})\n\n(defn local_fn []\n  {n})\n"
    files = {
        "util.clj": "(ns util)\n\n(defn helper []\n  1)\n",
        f"{dp}decoy.clj": both.format(ns=f"{dp[0]}-decoy", n=2),
        "main.clj": ("(ns main\n  (:require [util :refer [helper]]))\n\n(defn local_fn []\n  1)\n\n"
                     "(defn via_import []\n  (helper))\n\n(defn via_own []\n  (local_fn))\n"),
        "bare.clj": "(ns bare)\n\n(defn via_bare []\n  (helper))\n",
    }
    if third:
        files["m_spare.clj"] = both.format(ns="m-spare", n=3)
    return files


def commonlisp(dp: str, third: bool) -> Program:
    both = ("(defpackage :{pkg}\n  (:use :cl)\n  (:export #:helper #:local_fn))\n\n(in-package :{pkg})\n\n"
            "(defun helper ()\n  {n})\n\n(defun local_fn ()\n  {n})\n")
    files = {
        "util.lisp": "(defpackage :util\n  (:use :cl)\n  (:export #:helper))\n\n(in-package :util)\n\n"
                     "(defun helper ()\n  1)\n",
        f"{dp}decoy.lisp": both.format(pkg=f"{dp[0]}-decoy", n=2),
        "main.lisp": ("(defpackage :main\n  (:use :cl :util))\n\n(in-package :main)\n\n(defun local_fn ()\n  1)\n\n"
                      "(defun via_import ()\n  (helper))\n\n(defun via_own ()\n  (local_fn))\n"),
        "bare.lisp": "(defpackage :bare\n  (:use :cl))\n\n(in-package :bare)\n\n(defun via_bare ()\n  (helper))\n",
    }
    if third:
        files["m_spare.lisp"] = both.format(pkg="m-spare", n=3)
    return files


def cuda(dp: str, third: bool) -> Program:
    static = ("static __device__ int helper() {{\n  return {n};\n}}\n\n"
              "static __device__ int local_fn() {{\n  return {n};\n}}\n")
    files = {
        "util.cuh": "__device__ int helper();\n",
        "util.cu": '#include "util.cuh"\n\n__device__ int helper() {\n  return 1;\n}\n',
        f"{dp}decoy.cu": static.format(n=2) + "\n__device__ int decoy_user() {\n  return helper() + local_fn();\n}\n",
        "main.cu": ('#include "util.cuh"\n\nstatic __device__ int local_fn() {\n  return 1;\n}\n\n'
                    "__device__ int via_import() {\n  return helper();\n}\n\n"
                    "__device__ int via_own() {\n  return local_fn();\n}\n"),
        "bare.cu": "__device__ int helper();\n\n__device__ int via_bare() {\n  return helper();\n}\n",
    }
    if third:
        files["m_spare.cu"] = static.format(n=3) + "\n__device__ int spare_user() {\n  return helper() + local_fn();\n}\n"
    return files


def dart(dp: str, third: bool) -> Program:
    # A Dart library sees its own top-level declarations, then what its
    # imports bring in: ``main`` binds its own ``local_fn`` and imports
    # ``util``'s ``helper``; ``bare`` imports nothing.
    both = "int helper() {{\n  return {n};\n}}\n\nint local_fn() {{\n  return {n};\n}}\n"
    files = {
        "util.dart": "int helper() {\n  return 1;\n}\n",
        f"{dp}decoy.dart": both.format(n=2),
        "main.dart": ("import 'util.dart';\n\nint local_fn() {\n  return 1;\n}\n\n"
                      "int via_import() {\n  return helper();\n}\n\nvoid via_own() {\n  var x = local_fn();\n}\n"),
        "bare.dart": "void via_bare() {\n  helper();\n}\n",
    }
    if third:
        files["m_spare.dart"] = both.format(n=3)
    return files


def elixir(dp: str, third: bool) -> Program:
    both = ("defmodule {mod} do\n  def helper do\n    {n}\n  end\n\n  def local_fn do\n    {n}\n  end\nend\n")
    files = {
        "util.ex": "defmodule Util do\n  def helper do\n    1\n  end\nend\n",
        f"{dp}decoy.ex": both.format(mod="Decoy", n=2),
        "main.ex": ("defmodule Main do\n  import Util\n\n  def local_fn do\n    1\n  end\n\n"
                    "  def via_import do\n    helper()\n  end\n\n  def via_own do\n    local_fn()\n  end\nend\n"),
        "bare.ex": "defmodule Bare do\n  def via_bare do\n    helper()\n  end\nend\n",
    }
    if third:
        files["m_spare.ex"] = both.format(mod="Spare", n=3)
    return files


def erlang(dp: str, third: bool) -> Program:
    both = ("-module({m}).\n-export([helper/0, local_fn/0]).\n\nhelper() ->\n    {n}.\n\n"
            "local_fn() ->\n    {n}.\n")
    files = {
        "util.erl": "-module(util).\n-export([helper/0]).\n\nhelper() ->\n    1.\n",
        f"{dp}decoy.erl": both.format(m=f"{dp}decoy", n=2),
        "main.erl": ("-module(main).\n-export([via_import/0, via_own/0]).\n-import(util, [helper/0]).\n\n"
                     "local_fn() ->\n    1.\n\nvia_import() ->\n    helper().\n\nvia_own() ->\n    local_fn().\n"),
        "bare.erl": "-module(bare).\n-export([via_bare/0]).\n\nvia_bare() ->\n    helper().\n",
    }
    if third:
        files["m_spare.erl"] = both.format(m="m_spare", n=3)
    return files


def elm(dp: str, third: bool) -> Program:
    # Elm ties a module to its file name, capitalised: the prefix stays on the file.
    both = ("module {mod} exposing (helper, local_fn)\n\n\nhelper : Int -> Int\nhelper _ =\n    {n}\n\n\n"
            "local_fn : Int -> Int\nlocal_fn _ =\n    {n}\n")
    decoy = f"{dp.capitalize()}decoy"
    files = {
        "Util.elm": "module Util exposing (helper)\n\n\nhelper : Int -> Int\nhelper _ =\n    1\n",
        f"{decoy}.elm": both.format(mod=decoy, n=2),
        "Main.elm": ("module Main exposing (via_import, via_own)\n\nimport Util exposing (helper)\n\n\n"
                     "local_fn : Int -> Int\nlocal_fn _ =\n    1\n\n\n"
                     "via_import : Int -> Int\nvia_import x =\n    helper x\n\n\n"
                     "via_own : Int -> Int\nvia_own x =\n    local_fn x\n"),
        "Bare.elm": "module Bare exposing (via_bare)\n\n\nvia_bare : Int -> Int\nvia_bare x =\n    helper x\n",
    }
    if third:
        files["M_spare.elm"] = both.format(mod="M_spare", n=3)
    return files


def fortran(dp: str, third: bool) -> Program:
    # Subroutines and ``call``: the analyzer reads the ``call`` statement only,
    # not a function reference inside an expression.
    def sub(name: str, body: str) -> str:
        return f"  subroutine {name}(r)\n    integer, intent(out) :: r\n    {body}\n  end subroutine {name}\n"

    def module(name: str, uses: str, *subs: str) -> str:
        return f"module {name}\n{uses}  implicit none\ncontains\n" + "\n".join(subs) + f"end module {name}\n"

    def both(name: str, n: int) -> str:
        return module(name, "", sub("helper", f"r = {n}"), sub("local_fn", f"r = {n}"))

    files = {
        "util.f90": module("util", "", sub("helper", "r = 1")),
        f"{dp}decoy.f90": both(f"{dp}decoy", 2),
        "main.f90": module("main_mod", "  use util\n", sub("local_fn", "r = 1"), sub("via_import", "call helper(r)"),
                           sub("via_own", "call local_fn(r)")),
        "bare.f90": module("bare", "", sub("via_bare", "call helper(r)")),
    }
    if third:
        files["m_spare.f90"] = both("m_spare", 3)
    return files


def fsharp(dp: str, third: bool) -> Program:
    both = "module {mod}\n\nlet helper () =\n    {n}\n\nlet local_fn () =\n    {n}\n"
    files = {
        "util.fs": "module Util\n\nlet helper () =\n    1\n",
        f"{dp}decoy.fs": both.format(mod="Decoy", n=2),
        "main.fs": ("module Main\n\nopen Util\n\nlet local_fn () =\n    1\n\n"
                    "let via_import () =\n    helper ()\n\nlet via_own () =\n    local_fn ()\n"),
        "bare.fs": "module Bare\n\nlet via_bare () =\n    helper ()\n",
    }
    if third:
        files["m_spare.fs"] = both.format(mod="Spare", n=3)
    return files


def glsl(dp: str, third: bool) -> Program:
    both = "int helper() {{\n  return {n};\n}}\n\nint local_fn() {{\n  return {n};\n}}\n"
    files = {
        "util.glsl": "int helper() {\n  return 1;\n}\n",
        f"{dp}decoy.glsl": both.format(n=2),
        "main.glsl": ('#version 450\n#extension GL_GOOGLE_include_directive : require\n#include "util.glsl"\n\n'
                      "int local_fn() {\n  return 1;\n}\n\nint via_import() {\n  return helper();\n}\n\n"
                      "int via_own() {\n  return local_fn();\n}\n"),
        "bare.glsl": "#version 450\n\nint via_bare() {\n  return helper();\n}\n",
    }
    if third:
        files["m_spare.glsl"] = both.format(n=3)
    return files


def haskell(dp: str, third: bool) -> Program:
    # Haskell ties a module to its file name, capitalised: the prefix stays on the file.
    both = ("module {mod} (helper, local_fn) where\n\nhelper :: Int -> Int\nhelper _ = {n}\n\n"
            "local_fn :: Int -> Int\nlocal_fn _ = {n}\n")
    decoy = f"{dp.capitalize()}decoy"
    files = {
        "Util.hs": "module Util (helper) where\n\nhelper :: Int -> Int\nhelper _ = 1\n",
        f"{decoy}.hs": both.format(mod=decoy, n=2),
        "Main.hs": ("module Main (via_import, via_own) where\n\nimport Util (helper)\n\n"
                    "local_fn :: Int -> Int\nlocal_fn _ = 1\n\nvia_import :: Int -> Int\nvia_import x = helper x\n\n"
                    "via_own :: Int -> Int\nvia_own x = local_fn x\n"),
        "Bare.hs": "module Bare (via_bare) where\n\nvia_bare :: Int -> Int\nvia_bare x = helper x\n",
    }
    if third:
        files["M_spare.hs"] = both.format(mod="M_spare", n=3)
    return files


def hlsl(dp: str, third: bool) -> Program:
    both = "int helper() {{\n  return {n};\n}}\n\nint local_fn() {{\n  return {n};\n}}\n"
    files = {
        "util.hlsli": "int helper() {\n  return 1;\n}\n",
        f"{dp}decoy.hlsl": both.format(n=2),
        "main.hlsl": ('#include "util.hlsli"\n\nint local_fn() {\n  return 1;\n}\n\n'
                      "int via_import() {\n  return helper();\n}\n\nint via_own() {\n  return local_fn();\n}\n"),
        "bare.hlsl": "int via_bare() {\n  return helper();\n}\n",
    }
    if third:
        files["m_spare.hlsl"] = both.format(n=3)
    return files


def julia(dp: str, third: bool) -> Program:
    both = ("module {mod}\n\nexport helper, local_fn\n\nfunction helper()\n    return {n}\nend\n\n"
            "function local_fn()\n    return {n}\nend\n\nend\n")
    files = {
        "util.jl": "module Util\n\nexport helper\n\nfunction helper()\n    return 1\nend\n\nend\n",
        f"{dp}decoy.jl": both.format(mod="Decoy", n=2),
        "main.jl": ('include("util.jl")\nusing .Util: helper\n\nfunction local_fn()\n    return 1\nend\n\n'
                    "function via_import()\n    return helper()\nend\n\nfunction via_own()\n    return local_fn()\nend\n"),
        "bare.jl": "function via_bare()\n    return helper()\nend\n",
    }
    if third:
        files["m_spare.jl"] = both.format(mod="Spare", n=3)
    return files


def matlab(dp: str, third: bool) -> Program:
    # MATLAB ties a function to its file and a package to a ``+`` folder: each
    # package sits in a folder put on the path, the decoy's and spare's prefixed.
    files = {
        "lib/+util/helper.m": "function r = helper()\n  r = 1;\nend\n",
        f"{dp}decoy/+decoy/helper.m": "function r = helper()\n  r = 2;\nend\n",
        f"{dp}decoy/+decoy/local_fn.m": "function r = local_fn()\n  r = 2;\nend\n",
        "main.m": ("function main()\n  via_import();\n  via_own();\nend\n\nfunction r = local_fn()\n  r = 1;\nend\n\n"
                   "function r = via_import()\n  import util.*\n  r = helper();\nend\n\n"
                   "function r = via_own()\n  r = local_fn();\nend\n"),
        "bare.m": "function r = via_bare()\n  r = helper();\nend\n",
    }
    if third:
        files["m_spare/+spare/helper.m"] = "function r = helper()\n  r = 3;\nend\n"
        files["m_spare/+spare/local_fn.m"] = "function r = local_fn()\n  r = 3;\nend\n"
    return files


def nix(dp: str, third: bool) -> Program:
    both = "{{\n  helper = x: {n};\n\n  local_fn = x: {n};\n}}\n"
    files = {
        "util.nix": "{\n  helper = x: 1;\n}\n",
        f"{dp}decoy.nix": both.format(n=2),
        "main.nix": ("let\n  util = import ./util.nix;\n  inherit (util) helper;\n\n  local_fn = x: 1;\nin\n{\n"
                     "  via_import = x: helper x;\n\n  via_own = x: local_fn x;\n}\n"),
        "bare.nix": "{\n  via_bare = x: helper x;\n}\n",
    }
    if third:
        files["m_spare.nix"] = both.format(n=3)
    return files


def ocaml(dp: str, third: bool) -> Program:
    both = "let helper () =\n  {n}\n\nlet local_fn () =\n  {n}\n"
    files = {
        "util.ml": "let helper () =\n  1\n",
        f"{dp}decoy.ml": both.format(n=2),
        "main.ml": ("open Util\n\nlet local_fn () =\n  1\n\nlet via_import () =\n  helper ()\n\n"
                    "let via_own () =\n  local_fn ()\n"),
        "bare.ml": "let via_bare () =\n  helper ()\n",
    }
    if third:
        files["m_spare.ml"] = both.format(n=3)
    return files


def purescript(dp: str, third: bool) -> Program:
    both = ("module {mod} (helper, local_fn) where\n\nhelper :: Int -> Int\nhelper _ = {n}\n\n"
            "local_fn :: Int -> Int\nlocal_fn _ = {n}\n")
    files = {
        "util.purs": "module Util (helper) where\n\nhelper :: Int -> Int\nhelper _ = 1\n",
        f"{dp}decoy.purs": both.format(mod="Decoy", n=2),
        "main.purs": ("module Main (via_import, via_own) where\n\nimport Util (helper)\n\n"
                      "local_fn :: Int -> Int\nlocal_fn _ = 1\n\nvia_import :: Int -> Int\nvia_import x = helper x\n\n"
                      "via_own :: Int -> Int\nvia_own x = local_fn x\n"),
        "bare.purs": "module Bare (via_bare) where\n\nvia_bare :: Int -> Int\nvia_bare x = helper x\n",
    }
    if third:
        files["m_spare.purs"] = both.format(mod="Spare", n=3)
    return files


def qml(dp: str, third: bool) -> Program:
    # A QML file is a component named after it: ``main`` makes ``Util`` visible by the
    # directory's implicit import and reaches its ``helper`` through the id of an instance.
    # Each declaration is one line: a QML symbol spans only its own line.
    both = "Item {{\n    function helper() {{ return {n} }}\n    function local_fn() {{ return {n} }}\n}}\n"
    files = {
        "Util.qml": "Item {\n    function helper() { return 1 }\n}\n",
        f"{dp}decoy.qml": both.format(n=2),
        "main.qml": ("import QtQuick 2.0\nItem {\n    Util { id: util }\n    function local_fn() { return 1 }\n"
                     "    function via_import() { return util.helper() }\n"
                     "    function via_own() { return local_fn() }\n}\n"),
        "bare.qml": "Item {\n    function via_bare() { return helper() }\n}\n",
    }
    if third:
        files["m_spare.qml"] = both.format(n=3)
    return files


def r_lang(dp: str, third: bool) -> Program:
    both = "helper <- function() {{\n  {n}\n}}\n\nlocal_fn <- function() {{\n  {n}\n}}\n"
    files = {
        "util.R": "helper <- function() {\n  1\n}\n",
        f"{dp}decoy.R": both.format(n=2),
        "main.R": ('source("util.R")\n\nlocal_fn <- function() {\n  1\n}\n\n'
                   "via_import <- function() {\n  helper()\n}\n\nvia_own <- function() {\n  local_fn()\n}\n"),
        "bare.R": "via_bare <- function() {\n  helper()\n}\n",
    }
    if third:
        files["m_spare.R"] = both.format(n=3)
    return files


def racket(dp: str, third: bool) -> Program:
    both = "#lang racket\n\n(provide helper local_fn)\n\n(define (helper)\n  {n})\n\n(define (local_fn)\n  {n})\n"
    files = {
        "util.rkt": "#lang racket\n\n(provide helper)\n\n(define (helper)\n  1)\n",
        f"{dp}decoy.rkt": both.format(n=2),
        "main.rkt": ('#lang racket\n\n(require "util.rkt")\n\n(define (local_fn)\n  1)\n\n'
                     "(define (via_import)\n  (helper))\n\n(define (via_own)\n  (local_fn))\n"),
        "bare.rkt": "#lang racket\n\n(define (via_bare)\n  (helper))\n",
    }
    if third:
        files["m_spare.rkt"] = both.format(n=3)
    return files


def robot(dp: str, third: bool) -> Program:
    both = "*** Keywords ***\nhelper\n    RETURN    {n}\n\nlocal_fn\n    RETURN    {n}\n"
    files = {
        "util.resource": "*** Keywords ***\nhelper\n    RETURN    1\n",
        f"{dp}decoy.resource": both.format(n=2),
        "main.robot": ("*** Settings ***\nResource    util.resource\n\n*** Test Cases ***\nMain\n    via_import\n"
                       "    via_own\n\n*** Keywords ***\nlocal_fn\n    RETURN    1\n\nvia_import\n    helper\n\n"
                       "via_own\n    local_fn\n"),
        "bare.robot": "*** Test Cases ***\nBare\n    via_bare\n\n*** Keywords ***\nvia_bare\n    helper\n",
    }
    if third:
        files["m_spare.resource"] = both.format(n=3)
    return files


def scheme(dp: str, third: bool) -> Program:
    both = ("(define-library ({lib})\n  (export helper local_fn)\n  (import (scheme base))\n  (begin\n"
            "    (define (helper)\n      {n})\n\n    (define (local_fn)\n      {n})))\n")
    files = {
        "util.scm": ("(define-library (util)\n  (export helper)\n  (import (scheme base))\n  (begin\n"
                     "    (define (helper)\n      1)))\n"),
        f"{dp}decoy.scm": both.format(lib=f"{dp}decoy", n=2),
        "main.scm": ("(import (scheme base) (util))\n\n(define (local_fn)\n  1)\n\n"
                     "(define (via_import)\n  (helper))\n\n(define (via_own)\n  (local_fn))\n"),
        "bare.scm": "(import (scheme base))\n\n(define (via_bare)\n  (helper))\n",
    }
    if third:
        files["m_spare.scm"] = both.format(lib="m_spare", n=3)
    return files


def starlark(dp: str, third: bool) -> Program:
    both = "def helper():\n    return {n}\n\ndef local_fn():\n    return {n}\n"
    files = {
        "util.bzl": "def helper():\n    return 1\n",
        f"{dp}decoy.bzl": both.format(n=2),
        "main.bzl": ('load(":util.bzl", "helper")\n\ndef local_fn():\n    return 1\n\n'
                     "def via_import():\n    return helper()\n\ndef via_own():\n    return local_fn()\n"),
        "bare.bzl": "def via_bare():\n    return helper()\n",
    }
    if third:
        files["m_spare.bzl"] = both.format(n=3)
    return files


def wgsl(dp: str, third: bool) -> Program:
    # WGSL has no import: a module is one shader source, so ``via_import`` is not written.
    both = "fn helper() -> i32 {{\n  return {n};\n}}\n\nfn local_fn() -> i32 {{\n  return {n};\n}}\n"
    files = {
        "util.wgsl": "fn helper() -> i32 {\n  return 1;\n}\n",
        f"{dp}decoy.wgsl": both.format(n=2),
        "main.wgsl": "fn local_fn() -> i32 {\n  return 1;\n}\n\nfn via_own() -> i32 {\n  return local_fn();\n}\n",
        "bare.wgsl": "fn via_bare() -> i32 {\n  return helper();\n}\n",
    }
    if third:
        files["m_spare.wgsl"] = both.format(n=3)
    return files


LANGS: dict[str, Callable[[str, bool], Program]] = {
    "clojure": clojure, "commonlisp": commonlisp, "cuda": cuda, "dart": dart, "elixir": elixir, "elm": elm, "erlang": erlang,
    "fortran": fortran, "fsharp": fsharp, "glsl": glsl, "haskell": haskell, "hlsl": hlsl,
    "julia": julia, "matlab": matlab, "nix": nix, "ocaml": ocaml, "purescript": purescript, "r_lang": r_lang,
    "racket": racket, "robot": robot, "scheme": scheme, "starlark": starlark, "wgsl": wgsl,
    "qml": qml,
}

#: Languages where a name is visible without anything written in the calling
#: file, so ``via_bare`` bound to ``util``'s helper is the language's answer
#: and not a pick.
ONE_NAMESPACE: frozenset[str] = frozenset({
    # CUDA: C++ external linkage across translation units (``bare.cu`` declares
    # the prototype the linker resolves to ``util.cu``'s definition).
    "cuda",
})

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
