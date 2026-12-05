# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo jank``: churn over git history, joined to complexity, callers and tests.

The family the owner named "jank across space and time" (ADR-0065): *space*
is where in the code (packages, files, the functions in them and their
callers), *time* is the history (churn per period), and *jank* is what the
joins show (changes often, hard to read, many callers, untested). Every
number keeps a plain name; "jank" is only the command's.

The modules, in the order data flows through them:

* :mod:`.history` reads ``git log --first-parent`` once and splits every
  commit, file by file, into new code, churn and whole-file deletions.
* :mod:`.space` replays that history to know, at every commit, each file's
  size and package, and records package lineage (moves, splits, merges).
* :mod:`.periods` cuts time into quarters, months or releases.
* :mod:`.mechanical` flags formatter-style and listed commits and the
  generated or vendored paths that are left out of the cells.
* :mod:`.report` builds the cells, ``jank.json`` and the agents' text table.
* :mod:`.joins` adds the survey's columns (complexity, readability band,
  callers, untested) beside churn, never blended with it.

Only the standard library and the ``git`` executable are used; the
``git`` runs go through :func:`hypergumbo_core.safety_zones.repo_inspect_git`.
"""
