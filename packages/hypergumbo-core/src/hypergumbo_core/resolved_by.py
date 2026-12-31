# SPDX-License-Identifier: AGPL-3.0-or-later
"""The declared vocabulary of ``Edge.resolved_by``: what scoped the choice of a call's target.

THE AXIOM. ``resolved_by`` names the evidence that scoped the choice of a
call-family edge's in-repository target (``calls`` and ``instantiates``, the
scope ``call_construct`` declares: a constructor call names a type, and "which
type of that name" is the same question). It answers one thing: why this
declaration and not another of the same name. A resolved call-family edge
carries exactly one value; an unresolved one carries none, because nothing was
chosen.

WHY IT EXISTS. Answered in parts — a receiver-flavoured ``evidence_type``,
a ``meta`` key in some analyzers, a grade folded into ``confidence``, a shared
resolver's ``match_type`` that never leaves the resolver — the question has no
total answer, and a call bound through an import and a call bound to the only
function of that name in the repository are the same record
(``docs/audits/0030-call-target-resolution.md`` surveys those parts). One
field with one vocabulary makes "how many resolved calls rest on a name
alone" a count.

WHAT THE FIELD MUST NOT CARRY.

* A grade. How good the match was is ``Edge.confidence`` (ADR-0039 ruling 6).
* The number of candidates. It is derivable from the nodes: ``same_file`` with
  two same-named declarations in the file is a pick by declaration order,
  ``name`` with two in the repository is a pick among them, and a census
  counts both without a value for either.
* Where the target lives. That is ``Edge.is_resolved`` (ADR-0037).
* The construct at the call site (``call_construct``) or the shape of the
  receiver expression (``receiver``).

THE RULE FOR CHOOSING A VALUE. Name what scoped the SEARCH, not a check made
on its result. A name looked up among every declaration of the repository and
then admitted because the match was unique is ``name``. One exception, in one
helper (:func:`hypergumbo_core.analyze.base.resolved_by_for_bare_call`): a
bare call whose candidate is a method of the caller's own enclosing type is
``own_type`` whatever lookup produced the candidate, because that is the
language's implicit-receiver rule. A call on an explicit receiver that is not
``self`` / ``this`` never gets that treatment: found by name on an untyped
receiver, it is ``name`` even when the method belongs to the caller's type.

A nearness heuristic with no language rule behind it (same directory, same
npm package, nearest line) scopes nothing: the value is ``name``.

WHY AN ALLOWLIST. ``call_construct`` is the precedent
(:mod:`hypergumbo_core.call_constructs`): a key whose values are declared
nowhere admits a new spelling of an old fact with no review. A value is added
HERE, with its statement, before a producer may pass it; ``Edge.create``
raises on any other.

TWO READERS DECIDE ON IT, each by its own question and its own table over
every value. ``receiver_blind_magnets`` asks the mark first whether the type
that owns the target was established (``MARK_IDENTIFIES_TARGET``): the typed
binds and the inherited-call recoveries are spelled ``ast_call``, like a bind
by name, and only the mark tells them apart. ``change_reach`` asks whether a
rule of the language or a compiler-grade backend ties the call to that
declaration (``MARK_TIES_CALL``), and calls the link declared or inferred. An
import answers the second and not the first. Everything else writes and counts
the mark.
"""

from __future__ import annotations

from typing import Final

#: The name of the ``Edge`` field, and the key it is written under inside the
#: JSON form's ``meta`` (the way ``evidence_type`` is: ``Edge.to_dict``). In
#: memory it is a field, not a ``meta`` key: many producer modules write it,
#: ADR-0024's fold-residue rule promotes a key that two or more write, and a
#: field cannot be dropped by a linker that replaces ``edge.meta`` after
#: creation, as a key can (ADR-0064 open question 2).
RESOLVED_BY_KEY: Final = "resolved_by"

#: The companion ``ir._absorb_call_site`` writes into ``Edge.meta`` when the
#: call sites that collapsed into one edge disagree: the field is then
#: ``None`` (no one value is true of the relationship) and this key lists the
#: distinct values, ``None`` for a site that had none.
RESOLVED_BY_VALUES_KEY: Final = "resolved_by_values"

#: The schema's description of the field (``scripts/generate_schema_lib.py``).
FIELD_DESCRIPTION: Final = (
    "What scoped the choice of a call-family edge's in-repository target: why "
    "this declaration and not another of the same name ('receiver_type', "
    "'import', 'same_file', 'name', ...). A field of ``Edge``, written inside "
    "``meta`` in the JSON form. The values and the rule for choosing one are "
    "declared in ``hypergumbo_core.resolved_by``; ``Edge.create`` refuses any "
    "other. Present on a call-family edge if and only if ``is_resolved`` is "
    "true and every call site that collapsed into the edge agreed (otherwise "
    "see ``resolved_by_values``): every creation site passes it and finalize's "
    "edge-resolution verdict removes it from an edge that leaves the "
    "repository. It is not a grade (``confidence``), not a candidate count "
    "(derivable from the nodes) and not the receiver's shape (``receiver``)."
)

RECEIVER_TYPE: Final = "receiver_type"
OWN_TYPE: Final = "own_type"
QUALIFIED: Final = "qualified"
IMPORT: Final = "import"
LEXICAL_SCOPE: Final = "lexical_scope"
SAME_FILE: Final = "same_file"
SAME_MODULE: Final = "same_module"
NAME: Final = "name"
CLASS_HINT: Final = "class_hint"
KEY_MATCH: Final = "key_match"
SEMANTIC_BACKEND: Final = "semantic_backend"

#: value -> the target was chosen because ...
RESOLVED_BY_VALUES: Final[dict[str, str]] = {
    RECEIVER_TYPE: (
        "the receiver's type was established (an annotation, a constructor, a "
        "parameter, a field, a declared return type) and the method was "
        "looked up on that type or its ancestors"
    ),
    OWN_TYPE: (
        "the receiver is the enclosing object (self, this, implicit) and the "
        "method was looked up on the enclosing type or its ancestors"
    ),
    QUALIFIED: (
        "the call site names the owner type or module, matched to the "
        "declaration's owner by that name"
    ),
    IMPORT: (
        "an import in the caller's file binds the called name, or its "
        "qualifier, to the declaring file or module"
    ),
    LEXICAL_SCOPE: (
        "a scope-aware binder found the declaration the call site sees (a "
        "nested function, a local binding resolved by position)"
    ),
    SAME_FILE: (
        "the name was looked up in a table of the caller's own file's "
        "declarations, with no scope rule behind it"
    ),
    SAME_MODULE: (
        "the language makes the declarations of the caller's own package, "
        "namespace or module visible without an import, and the name was "
        "looked up among them"
    ),
    NAME: (
        "the name was looked up among the declarations of the whole "
        "repository: nothing scoped it"
    ),
    CLASS_HINT: (
        "the caller constructs or names a class elsewhere in its body and "
        "that class has a member of this name"
    ),
    KEY_MATCH: (
        "a linker matched a key both sides declare (a route, a topic, an "
        "exported symbol, a build target), not a name in the caller's language"
    ),
    SEMANTIC_BACKEND: (
        "a compiler-grade backend supplied the target"
    ),
}


def all_resolved_by_names() -> frozenset[str]:
    """Every declared value: the legal values of ``Edge.resolved_by`` (the ``resolved-by`` axis)."""
    return frozenset(RESOLVED_BY_VALUES)


def require_declared(value: str) -> str:
    """Return ``value`` if it is declared; raise ``ValueError`` if not."""
    if value not in RESOLVED_BY_VALUES:
        raise ValueError(
            f"resolved_by={value!r} is not declared in "
            "hypergumbo_core.resolved_by.RESOLVED_BY_VALUES; declare it there, "
            "with the evidence it names, before passing it"
        )
    return value
