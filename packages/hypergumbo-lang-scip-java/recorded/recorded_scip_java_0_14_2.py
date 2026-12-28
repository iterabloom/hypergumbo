# SPDX-License-Identifier: AGPL-3.0-or-later
"""Recorded producer-shaped output of scip-java 0.14.2 (ADR-0057 §12).

scip-java needs a JDK and a build tool, neither of which CI installs on a
pull request, so every cross-backend test for the Java and Kotlin arms
consumes RECORDED output of the real producer rather than anything derived
from the syntax arms' records (a control that cannot fail is not a control).
This module is the one place those recordings are exposed; it lives under
the scip-java package's ``recorded/`` directory (owned by the producer's
package, not shipped in its wheel) and is on pytest's ``pythonpath`` so
tests import it by its bare name.

TWO RECORDINGS, each beside the ``index.scip`` that
``hypergumbo_lang_scip_java.invoke.run_scip_java_index`` produced for it with
scip-java 0.14.2 on Zulu JDK 21.0.13 (2026-12-04), from a scratch copy of the
directory (the build writes ``target/`` and ``build/``), with empty Maven and
Gradle caches, through an HTTPS proxy given only as ``https_proxy`` (the
launch code put it into ``JAVA_TOOL_OPTIONS`` and a Maven global settings
file):

* ``maven_sample/``: Maven 3.9.16, Java only, no dependency. 13 s cold.
* ``gradle_sample/``: Gradle 9.6.1 with the Kotlin plugin 2.2.21, Kotlin and
  Java in one module, no dependency beyond the Kotlin standard library.
  1 min 42 s cold (the Kotlin plugin's download).

The one edit is ``metadata.project_root``, rewritten from the recording
machine's scratch path to ``file:///<sample>``; the index is otherwise the
producer's bytes re-serialized once. Re-record rather than edit: put a JDK,
the build tool and ``scip-java`` on ``PATH``, copy the sample to a scratch
directory, call ``run_scip_java_index(<copy>, scratch=<dir>, log=print)``, set
the project root, write the bytes.

What the samples hold, and why each is there:

* overloads: ``Circle.scale(int)`` / ``scale(double)`` (Java), ``scale(Int)``
  / ``scale(Double)`` (Kotlin), each called once: the index names the
  overload the compiler chose (WI-tosut).
* constructions: ``new Circle(2.0)``, ``this(1.0)``, a Kotlin primary
  constructor (``class Circle(private val radius: Double)``), a secondary one
  (``constructor() : this(1.0)``), a data class's, a Java constructor called
  from Kotlin and a Kotlin one from Java; and a class with NO declared
  constructor (``Registry``, ``Client``), whose construction is a reference
  to the class (WI-bajik).
* the receiver shape of WI-hugir: a local bound to a call's result, then a
  method called on it (``val call = client.newCall(..); call.execute()``).
* an interface implemented twice, a default method, a companion object, an
  ``object``, a data class, a top-level Kotlin function, a lambda.
* a test source set (``src/test``): the build compiles it, and so it is
  indexed.

What the recordings pin about the producer, read off the bytes:

* every position is in the TYPED range fields (8-11) and the deprecated
  ``range`` array is empty on every occurrence;
* ``SymbolInformation.kind`` is declared on every global symbol and
  ``Document.language`` is ``java`` or ``kotlin``;
* a constructor is ``<init>``; an implicit one (javac's default, a Kotlin
  class with no parameter list, an ``object``'s) is defined at the class's
  own name; Kotlin parameters are global symbols; a Kotlin property's getter
  and a data class's ``component1`` / ``equals`` / ``hashCode`` /
  ``toString`` are defined at the property's or the class's name.
"""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List, Tuple

_HERE = Path(__file__).resolve().parent

#: The index's ``metadata.tool_info.version``. ``scip-java --version`` prints
#: ``0.0.0-SNAPSHOT`` for this release (the launcher is built from a snapshot
#: version string), so the availability probe checks only that it exits 0.
PRODUCER_VERSION = "0.14.2"

SAMPLES = ("maven_sample", "gradle_sample")


def sample_root(name: str) -> Path:
    """The committed project the index was recorded on."""
    return _HERE / name


def sample_index_bytes(name: str) -> bytes:
    """The recorded ``index.scip``, exactly as ``translate_scip_java_to_hg`` reads it."""
    return (_HERE / name / "index.scip").read_bytes()


#: What each recording holds, counted off the bytes.
COUNTS: Dict[str, Dict[str, int]] = {
    "maven_sample": {"documents": 6, "deprecated_ranges": 0},
    "gradle_sample": {"documents": 4, "deprecated_ranges": 0},
}

#: (path, line, kind, name) of every record the translation emits, written
#: from the source.
SYMBOLS: Dict[str, List[Tuple[str, int, str, str]]] = {
    "maven_sample": [
        ("src/main/java/sample/app/App.java", 8, "class", "App"),
        ("src/main/java/sample/app/App.java", 9, "method", "run"),
        ("src/main/java/sample/app/App.java", 19, "method", "main"),
        ("src/main/java/sample/app/Registry.java", 8, "class", "Registry"),
        ("src/main/java/sample/app/Registry.java", 9, "field", "shapes"),
        ("src/main/java/sample/app/Registry.java", 11, "method", "add"),
        ("src/main/java/sample/app/Registry.java", 16, "method", "total"),
        ("src/main/java/sample/shapes/Circle.java", 4, "class", "Circle"),
        ("src/main/java/sample/shapes/Circle.java", 5, "field", "radius"),
        ("src/main/java/sample/shapes/Circle.java", 7, "constructor", "<init>"),
        ("src/main/java/sample/shapes/Circle.java", 11, "constructor", "<init>"),
        ("src/main/java/sample/shapes/Circle.java", 16, "method", "area"),
        ("src/main/java/sample/shapes/Circle.java", 20, "method", "scale"),
        ("src/main/java/sample/shapes/Circle.java", 24, "method", "scale"),
        ("src/main/java/sample/shapes/Shape.java", 4, "interface", "Shape"),
        ("src/main/java/sample/shapes/Shape.java", 5, "method", "area"),
        ("src/main/java/sample/shapes/Shape.java", 7, "method", "describe"),
        ("src/main/java/sample/shapes/Square.java", 4, "class", "Square"),
        ("src/main/java/sample/shapes/Square.java", 5, "field", "side"),
        ("src/main/java/sample/shapes/Square.java", 7, "constructor", "<init>"),
        ("src/main/java/sample/shapes/Square.java", 12, "method", "area"),
        ("src/main/java/sample/shapes/Square.java", 16, "method", "unit"),
        ("src/test/java/sample/app/AppCheck.java", 6, "class", "AppCheck"),
        ("src/test/java/sample/app/AppCheck.java", 7, "method", "check"),
    ],
    "gradle_sample": [
        ("src/main/java/sample/legacy/Legacy.java", 6, "class", "Legacy"),
        ("src/main/java/sample/legacy/Legacy.java", 7, "field", "size"),
        ("src/main/java/sample/legacy/Legacy.java", 9, "constructor", "<init>"),
        ("src/main/java/sample/legacy/Legacy.java", 13, "method", "weight"),
        ("src/main/kotlin/sample/Client.kt", 4, "class", "Call"),
        ("src/main/kotlin/sample/Client.kt", 4, "constructor", "<init>"),
        ("src/main/kotlin/sample/Client.kt", 4, "property", "shape"),
        ("src/main/kotlin/sample/Client.kt", 5, "method", "execute"),
        ("src/main/kotlin/sample/Client.kt", 8, "class", "Client"),
        ("src/main/kotlin/sample/Client.kt", 9, "method", "newCall"),
        ("src/main/kotlin/sample/Client.kt", 12, "function", "run"),
        ("src/main/kotlin/sample/Shapes.kt", 4, "interface", "Shape"),
        ("src/main/kotlin/sample/Shapes.kt", 5, "method", "area"),
        ("src/main/kotlin/sample/Shapes.kt", 8, "class", "Circle"),
        ("src/main/kotlin/sample/Shapes.kt", 8, "constructor", "<init>"),
        ("src/main/kotlin/sample/Shapes.kt", 8, "property", "radius"),
        ("src/main/kotlin/sample/Shapes.kt", 9, "constructor", "<init>"),
        ("src/main/kotlin/sample/Shapes.kt", 11, "method", "area"),
        ("src/main/kotlin/sample/Shapes.kt", 13, "method", "scale"),
        ("src/main/kotlin/sample/Shapes.kt", 15, "method", "scale"),
        ("src/main/kotlin/sample/Shapes.kt", 17, "class", "Companion"),
        ("src/main/kotlin/sample/Shapes.kt", 18, "method", "unit"),
        ("src/main/kotlin/sample/Shapes.kt", 22, "class", "Square"),
        ("src/main/kotlin/sample/Shapes.kt", 22, "constructor", "<init>"),
        # The data class's generated ``copy``: its Definition is at the
        # parameter list, not at a declaration's name, so it is not folded
        # (the README's stated limit).
        ("src/main/kotlin/sample/Shapes.kt", 22, "method", "copy"),
        ("src/main/kotlin/sample/Shapes.kt", 22, "property", "side"),
        ("src/main/kotlin/sample/Shapes.kt", 23, "method", "area"),
        ("src/main/kotlin/sample/Shapes.kt", 26, "function", "totalArea"),
        ("src/test/kotlin/sample/RunCheck.kt", 4, "class", "RunCheck"),
        ("src/test/kotlin/sample/RunCheck.kt", 5, "method", "check"),
    ],
}

_APP = "src/main/java/sample/app/App.java"
_REGISTRY = "src/main/java/sample/app/Registry.java"
_CIRCLE = "src/main/java/sample/shapes/Circle.java"
_SHAPE = "src/main/java/sample/shapes/Shape.java"
_SQUARE = "src/main/java/sample/shapes/Square.java"
_CHECK = "src/test/java/sample/app/AppCheck.java"
_LEGACY = "src/main/java/sample/legacy/Legacy.java"
_CLIENT = "src/main/kotlin/sample/Client.kt"
_SHAPES = "src/main/kotlin/sample/Shapes.kt"
_RUNCHECK = "src/test/kotlin/sample/RunCheck.kt"

#: (caller path, caller name, callee path, callee name, callee line, call
#: line) of every ``calls`` edge, written from the source. The callee's line
#: says WHICH overload or constructor the call names.
CALLS: Dict[str, List[Tuple[str, str, str, str, int, int]]] = {
    "maven_sample": [
        (_APP, "run", _CIRCLE, "<init>", 7, 10),        # new Circle(2.0)
        (_APP, "run", _CIRCLE, "scale", 20, 11),        # circle.scale(3): the int one
        (_APP, "run", _CIRCLE, "scale", 24, 12),        # circle.scale(0.5): the double one
        (_APP, "run", _SQUARE, "unit", 16, 13),
        (_APP, "run", _REGISTRY, "add", 11, 14),
        (_APP, "run", _REGISTRY, "add", 11, 14),
        (_APP, "run", _REGISTRY, "add", 11, 14),
        (_APP, "run", _SHAPE, "describe", 7, 15),       # through the interface type
        (_APP, "run", _REGISTRY, "total", 16, 16),
        (_APP, "main", _APP, "run", 9, 20),
        (_REGISTRY, "total", _SHAPE, "area", 5, 19),
        (_CIRCLE, "<init>", _CIRCLE, "<init>", 7, 12),  # this(1.0)
        (_CIRCLE, "scale", _CIRCLE, "<init>", 7, 21),
        (_CIRCLE, "scale", _CIRCLE, "<init>", 7, 25),
        (_SHAPE, "describe", _SHAPE, "area", 5, 8),
        (_SQUARE, "unit", _SQUARE, "<init>", 7, 17),
        (_CHECK, "check", _APP, "run", 9, 8),
        (_CHECK, "check", _CIRCLE, "<init>", 11, 8),    # new Circle(): the no-argument one
        (_CHECK, "check", _CIRCLE, "area", 16, 8),
    ],
    "gradle_sample": [
        (_LEGACY, "weight", _SHAPES, "<init>", 8, 14),  # Java constructing a Kotlin class
        (_LEGACY, "weight", _SHAPES, "area", 11, 14),
        (_CLIENT, "execute", _SHAPES, "area", 5, 5),
        (_CLIENT, "newCall", _CLIENT, "<init>", 4, 9),  # Call(shape): the primary constructor
        (_CLIENT, "run", _CLIENT, "newCall", 9, 14),
        (_CLIENT, "run", _SHAPES, "<init>", 8, 14),     # Circle(2.0)
        (_CLIENT, "run", _CLIENT, "execute", 5, 15),    # call.execute(): WI-hugir's shape
        (_CLIENT, "run", _SHAPES, "unit", 18, 16),      # through the companion
        (_CLIENT, "run", _SHAPES, "scale", 13, 16),     # scale(3): the Int one
        (_CLIENT, "run", _SHAPES, "scale", 15, 17),     # scale(0.5): the Double one
        (_CLIENT, "run", _LEGACY, "<init>", 9, 18),     # Kotlin constructing a Java class
        (_CLIENT, "run", _SHAPES, "totalArea", 26, 19),
        (_CLIENT, "run", _SHAPES, "<init>", 22, 19),    # Square(1.0): the data class's
        (_CLIENT, "run", _LEGACY, "weight", 13, 19),
        (_SHAPES, "scale", _SHAPES, "<init>", 8, 13),
        (_SHAPES, "scale", _SHAPES, "<init>", 8, 15),
        (_SHAPES, "unit", _SHAPES, "<init>", 9, 18),    # Circle(): the secondary constructor
        (_SHAPES, "totalArea", _SHAPES, "area", 5, 26), # inside the lambda
        (_RUNCHECK, "check", _CLIENT, "run", 12, 5),
        (_RUNCHECK, "check", _SHAPES, "<init>", 9, 5),
        (_RUNCHECK, "check", _SHAPES, "area", 11, 5),
    ],
}

#: Calls in the source that are NOT ``calls`` edges of this arm, and why:
#: (path, line, callee as written, why).
CALLS_NOT_EMITTED: Dict[str, List[Tuple[str, int, str, str]]] = {
    "maven_sample": [
        (_APP, 14, "Registry", "no declared constructor: a reference to the class"),
    ],
    "gradle_sample": [
        (_CLIENT, 13, "Client", "no declared constructor: a reference to the class"),
    ],
}

#: Every call that leaves the repository, written from the SOURCE of the
#: samples: (path, the record that calls, line, edge type, language, the
#: module the edge names, the name). The module is the type that DECLARES the
#: member: ``shapes.add(shape)`` on a ``List<Shape>`` field is ``List.add``.
#: A construction is ``instantiates`` from Java and ``calls`` from Kotlin,
#: under the class's name.
LIBRARY_CALLS: Dict[str, List[Tuple[str, str, int, str, str, str, str]]] = {
    "maven_sample": [
        (_REGISTRY, "shapes", 9, "instantiates", "java", "java.util.ArrayList", "ArrayList"),
        (_REGISTRY, "add", 12, "calls", "java", "java.util.List", "add"),
        (_APP, "run", 15, "calls", "java", "java.io.PrintStream", "println"),
        (_APP, "main", 20, "calls", "java", "java.io.PrintStream", "println"),
    ],
    "gradle_sample": [
        (_CLIENT, "run", 19, "calls", "kotlin", "kotlin.collections", "listOf"),
        (_SHAPES, "totalArea", 26, "calls", "kotlin", "kotlin.collections.Iterable", "sumOf"),
    ],
}

#: The same calls after the merge pass has put this arm beside the live
#: syntax arms: (line, edge type, destination, the arms the edge is from).
#: Three outcomes. Both arms name one module: one edge from both
#: (``println``). The syntax arm names none: its stub is absorbed and the
#: edge names this arm's module (``listOf``, ``sumOf``). Both name a module
#: and they differ: two edges (``shapes.add``: the Java arm reads the field's
#: initialiser, ``new ArrayList<>()``; the compiler names ``List``, the
#: field's type). The construction in a field initialiser is two edges for
#: another reason: the syntax arm's is from the class, this arm's from the
#: field.
MERGED_LIBRARY_CALLS: Dict[str, List[Tuple[int, str, str, Tuple[str, ...]]]] = {
    "maven_sample": [
        (9, "instantiates", "java:external:0-0:ArrayList:unresolved", ("java",)),
        (9, "instantiates", "java:java.util.ArrayList:0-0:ArrayList:unresolved", ("scip",)),
        (12, "calls", "java:java.util.ArrayList:0-0:add:unresolved", ("java",)),
        (12, "calls", "java:java.util.List:0-0:add:unresolved", ("scip",)),
        (15, "calls", "java:java.io.PrintStream:0-0:println:unresolved", ("java", "scip")),
        (20, "calls", "java:java.io.PrintStream:0-0:println:unresolved", ("java", "scip")),
    ],
    "gradle_sample": [
        (19, "calls", "kotlin:kotlin.collections:0-0:listOf:unresolved", ("kotlin", "scip")),
        (26, "calls", "kotlin:kotlin.collections.Iterable:0-0:sumOf:unresolved",
         ("kotlin", "scip")),
    ],
}

#: References to an outside method that the source does not write by its
#: name, each left out: (path, line, the text written, the method the
#: compiler chose). All are Kotlin operators on ``Double``.
NOT_WRITTEN_BY_NAME: Dict[str, List[Tuple[str, int, str, str]]] = {
    "maven_sample": [],
    "gradle_sample": [
        (_RUNCHECK, 5, ">", "compareTo"),
        (_CLIENT, 19, "+", "plus"),
        (_CLIENT, 19, "+", "plus"),
        (_SHAPES, 11, "*", "times"),
        (_SHAPES, 11, "*", "times"),
        (_SHAPES, 13, "*", "times"),
        (_SHAPES, 15, "*", "times"),
        (_SHAPES, 23, "*", "times"),
    ],
}

#: Edge counts by type. ``implements``: Circle and Square to the interface
#: Shape. ``overrides``: each ``area`` to ``Shape.area`` (right), AND
#: ``Shape.area`` to each ``area`` (WRONG: the interface method overrides
#: nothing). scip-java writes an implementation relationship on the interface
#: method too, pointing at its implementations, and the shared importer reads
#: every relationship as source-implements-target. Pinned as it is, so that a
#: fix of the reverse direction shows here.
EDGE_COUNTS: Dict[str, Dict[str, int]] = {
    "maven_sample": {"calls": 22, "instantiates": 1, "references": 27, "implements": 2,
                     "overrides": 4},
    "gradle_sample": {"calls": 23, "references": 27, "implements": 2, "overrides": 4},
}

#: Under the declared anchors, against the live syntax arms (``java`` for
#: Java files, ``kotlin`` for Kotlin files) on the same sample. The three
#: Kotlin primary constructors (``Call``, ``Circle``, ``Square``) pair with
#: the syntax arm's primary-constructor symbols: scip-java defines each on
#: the class's line, inside the parameter list's lines.
PAIRING: Dict[str, Dict[str, int]] = {
    "maven_sample": {"scip_symbols": 24, "paired": 24, "ambiguous": 0, "syntax_only": 0},
    "gradle_sample": {"scip_symbols": 30, "paired": 28, "ambiguous": 0, "syntax_only": 0},
}

#: (kind, name, line) of the records only this arm holds, and why.
INDEX_ONLY: Dict[str, List[Tuple[str, str, int, str]]] = {
    "maven_sample": [],
    "gradle_sample": [
        ("class", "Companion", 17, "companion object: the syntax arm models none"),
        ("method", "copy", 22, "a data class's generated copy (not folded)"),
    ],
}

#: (scip kind, syntax-arm kind) of every pair whose kinds differ.
PAIRS_THAT_DISAGREE: Dict[str, List[Tuple[str, str]]] = {
    "maven_sample": [],
    "gradle_sample": [
        ("class", "object"), ("property", "field"), ("property", "field"), ("property", "field"),
    ],
}
