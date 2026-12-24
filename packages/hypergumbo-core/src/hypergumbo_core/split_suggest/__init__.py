# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo split-suggest``: how a long source file could be cut into modules.

ADR-0068. The command reads a survey (it never runs one) and proposes parts
for ONE file from the graph's edges between the file's own definitions. It
moves nothing: the output is a proposal a person reads and decides on.

WHAT IT OPTIMISES. The reader (ADR-0068 ruling 1): keep code that calls,
constructs or names other code of the file in one part. Test selection, the
other reason to split, is a different objective (the importers' name sets),
deferred to its own item; a proposal names the objective it serves and never
blends the two into one score.

The modules, in the order data flows through them:

* :mod:`.units` cuts the file into units: its top-level definitions, members
  rolled up to their type, and a type that covers most of the file opened up
  into its members (the one-class file of Java, C# and PHP).
* :mod:`.graph` reads the same-file edges between units (what decides the
  parts), whether each binds at load time or call time, and each unit's
  outside-file fingerprint (what places a unit with no same-file edge).
* :mod:`.annotation_uses` reads a Python file's own text for the names that
  are only annotations and when Python evaluates each, which no edge says.
* :mod:`.louvain` partitions a weighted graph deterministically.
* :mod:`.partition` runs it and moves hubs to a facade or a base module
  (``group``), then merges parts below a line floor, keeps what is still
  below it in the file, and places the units with no same-file edge
  (``place``).
* :mod:`.cycles` finds the parts that would import each other in a cycle and
  says what that costs in the file's language. Cycles are reported, never
  merged (ADR-0068 ruling 3).
* :mod:`.members` lists the types that sit apart from members of their own,
  :mod:`.unseen` the calls and uses that never became links, :mod:`.costs`
  what moving each unit would touch outside the file.
* :mod:`.report` builds the ``split_suggest`` payload the CLI wraps, and
  :mod:`.text` renders it for a reader.

Only the standard library is used.
"""
