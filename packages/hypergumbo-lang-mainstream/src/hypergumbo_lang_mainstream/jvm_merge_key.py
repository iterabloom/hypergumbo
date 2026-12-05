# SPDX-License-Identifier: AGPL-3.0-or-later
"""The merge key the JVM languages' producers share (ADR-0057 §10).

The merge pass pairs two producers' records for one declaration when they
sit in one file, their spans fit, and their ``MergeAnchor.name_key`` maps
both names to one key. For most declarations the key is the last dotted
segment: the syntax arms qualify a member by its class (``Circle.area``),
scip-java names it bare (``area``).

A CONSTRUCTOR is the exception, and the reason this module exists. Each
producer spells it differently: the Java syntax arm ``Circle.Circle``, the
Kotlin syntax arm ``Circle.constructor``, scip-java ``<init>`` (the JVM's
name). Under the plain last segment the Java constructor's key would be the
class's own name, and since a constructor's name token lies inside its
class's item, scip-java's records for the class and the constructor would
both claim one item: the merge pass refuses such a pair as ambiguous and
folds neither. So every spelling of a constructor maps to one key,
:data:`CONSTRUCTOR_KEY`, that no other declaration can have (``<`` is not a
legal identifier character in Java or Kotlin).

What it reads into a name: a Java constructor is the one member whose last
two segments are equal. A Java METHOD named like its class (legal, and rare)
reads as a constructor too; its key then matches nothing of scip-java's, and
both records stay unfolded, which is the merge pass's answer for any
disagreement. (On jedis, ``LCSParams.LCSParams()``: the static method and
its class both stay unfolded, since scip-java's bare method name then keys
as the class does.)

A Kotlin name in backticks (``fun `happy path`()``) keys without them: the
Kotlin syntax arm keeps the backticks, scip-java does not (221 records on
okhttp stayed unfolded on that alone).
"""
from __future__ import annotations

#: The key every spelling of a constructor maps to.
CONSTRUCTOR_KEY = "<init>"

#: The Kotlin syntax arm's last segment for a secondary constructor.
_KOTLIN_CONSTRUCTOR = "constructor"


def jvm_member_key(name: str) -> str:
    """The backend-neutral declaration name of a JVM producer's record."""
    segments = name.split(".")
    last = segments[-1]
    if len(last) > 2 and last[0] == last[-1] == "`":
        last = last[1:-1]
    if last == CONSTRUCTOR_KEY:
        return CONSTRUCTOR_KEY
    if len(segments) >= 2 and (last == _KOTLIN_CONSTRUCTOR or last == segments[-2]):
        return CONSTRUCTOR_KEY
    return last
