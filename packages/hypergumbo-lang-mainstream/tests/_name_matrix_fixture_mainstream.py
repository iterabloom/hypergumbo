# SPDX-License-Identifier: AGPL-3.0-or-later
"""The name-resolution fixture: one small program per analyzer that the class fixture does not cover.

This is NOT a test module (the leading underscore keeps pytest from collecting
it); ``test_name_resolution_matrix_mainstream.py`` imports it. Run it as a script to print
the measured rows::

    python packages/hypergumbo-lang-mainstream/tests/_name_matrix_fixture_mainstream.py [language ...]

``_call_matrix_fixture.py`` asks what a receiver's type is, in the 17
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


def bash(dp: str, third: bool) -> Program:
    files = {
        "util.sh": "helper() {\n  echo 1\n}\n",
        f"{dp}decoy.sh": "helper() {\n  echo 2\n}\n\nlocal_fn() {\n  echo 2\n}\n",
        "main.sh": ("#!/bin/bash\nsource ./util.sh\n\nlocal_fn() {\n  echo 1\n}\n\n"
                    "via_import() {\n  helper\n}\n\nvia_own() {\n  local_fn\n}\n"),
        "bare.sh": "#!/bin/bash\nvia_bare() {\n  helper\n}\n",
    }
    if third:
        files["m_spare.sh"] = "helper() {\n  echo 3\n}\n\nlocal_fn() {\n  echo 3\n}\n"
    return files


def c(dp: str, third: bool) -> Program:
    static = "static int helper(void) {{\n  return {n};\n}}\n\nstatic int local_fn(void) {{\n  return {n};\n}}\n"
    files = {
        "util.h": "int helper(void);\n",
        "util.c": '#include "util.h"\n\nint helper(void) {\n  return 1;\n}\n',
        f"{dp}decoy.c": static.format(n=2) + "\nint decoy_user(void) {\n  return helper() + local_fn();\n}\n",
        "main.c": ('#include "util.h"\n\nstatic int local_fn(void) {\n  return 1;\n}\n\n'
                   "int via_import(void) {\n  return helper();\n}\n\nint via_own(void) {\n  return local_fn();\n}\n"),
        "bare.c": "int helper(void);\n\nint via_bare(void) {\n  return helper();\n}\n",
    }
    if third:
        files["m_spare.c"] = static.format(n=3) + "\nint spare_user(void) {\n  return helper() + local_fn();\n}\n"
    return files


def makefile(dp: str, third: bool) -> Program:
    # ``main`` is the Makefile and ``include``s util; ``bare`` is a fragment
    # nothing includes. A ``define`` is the function ``$(call ...)`` expands.
    both = "define helper\n{n}\nendef\n\ndefine local_fn\n{n}\nendef\n"
    files = {
        "util.mk": "define helper\n1\nendef\n",
        f"{dp}decoy.mk": both.format(n=2),
        "Makefile": ("include util.mk\n\ndefine local_fn\n1\nendef\n\n"
                     "via_import:\n\t@echo $(call helper)\n\nvia_own:\n\t@echo $(call local_fn)\n"),
        "bare.mk": "via_bare:\n\t@echo $(call helper)\n",
    }
    if third:
        files["m_spare.mk"] = both.format(n=3)
    return files


def powershell(dp: str, third: bool) -> Program:
    both = "function helper {{\n  return {n}\n}}\n\nfunction local_fn {{\n  return {n}\n}}\n"
    files = {
        "util.ps1": "function helper {\n  return 1\n}\n",
        f"{dp}decoy.ps1": both.format(n=2),
        "main.ps1": (". ./util.ps1\n\nfunction local_fn {\n  return 1\n}\n\n"
                     "function via_import {\n  helper\n}\n\nfunction via_own {\n  local_fn\n}\n"),
        "bare.ps1": "function via_bare {\n  helper\n}\n",
    }
    if third:
        files["m_spare.ps1"] = both.format(n=3)
    return files


def cmake(dp: str, third: bool) -> Program:
    # ``main`` is the root CMakeLists.txt and ``include()``s util; ``bare``
    # is a module no file includes, so nothing it can see defines helper.
    both = "function(helper)\n  set(R {n})\nendfunction()\n\nfunction(local_fn)\n  set(R {n})\nendfunction()\n"
    files = {
        "util.cmake": "function(helper)\n  set(R 1)\nendfunction()\n",
        f"{dp}decoy.cmake": both.format(n=2),
        "CMakeLists.txt": ("include(util.cmake)\n\nfunction(local_fn)\n  set(R 1)\nendfunction()\n\n"
                           "function(via_import)\n  helper()\nendfunction()\n\n"
                           "function(via_own)\n  local_fn()\nendfunction()\n"),
        "bare.cmake": "function(via_bare)\n  helper()\nendfunction()\n",
    }
    if third:
        files["m_spare.cmake"] = both.format(n=3)
    return files


def sql(dp: str, third: bool) -> Program:
    # One database holds every file's functions and nothing is imported. The
    # decoy's helper is in schema ``decoy`` (not on the search path); its
    # local_fn() redefines main's (CREATE OR REPLACE in another migration:
    # same name and argument count, a tie only the caller's file settles).
    # The spare redefines both again.
    fn = "CREATE {replace}FUNCTION {name}({args}) RETURNS integer AS $$ SELECT {n} $$ LANGUAGE sql;\n"
    files = {
        "util.sql": fn.format(replace="", name="helper", args="", n=1),
        f"{dp}decoy.sql": (fn.format(replace="", name="decoy.helper", args="", n=2) + "\n"
                           + fn.format(replace="OR REPLACE ", name="local_fn", args="", n=2)),
        "main.sql": (fn.format(replace="", name="local_fn", args="", n=1) + "\n"
                     + fn.format(replace="", name="via_import", args="", n="helper()") + "\n"
                     + fn.format(replace="", name="via_own", args="", n="local_fn()")),
        "bare.sql": fn.format(replace="", name="via_bare", args="", n="helper()"),
    }
    if third:
        files["m_spare.sql"] = (fn.format(replace="OR REPLACE ", name="helper", args="", n=3) + "\n"
                                + fn.format(replace="OR REPLACE ", name="local_fn", args="", n=3))
    return files


LANGS: dict[str, Callable[[str, bool], Program]] = {
    "bash": bash, "c": c, "cmake": cmake, "makefile": makefile, "powershell": powershell, "sql": sql,
}

#: Languages where a name is visible without anything written in the calling
#: file, so ``via_bare`` bound to ``util``'s helper is the language's answer
#: and not a pick.
ONE_NAMESPACE: frozenset[str] = frozenset({
    # C: external linkage across translation units.
    "c",
    # SQL: every file is applied to one database, whose schemas hold the
    # functions; an unqualified name is looked up through the search path,
    # with no import (PostgreSQL manual, section "Schemas", subsection "The
    # Schema Search Path"). A name declared once is the function a call means.
    "sql",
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
