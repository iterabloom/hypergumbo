# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hypergumbo SCIP-backed Python analyzer (scip-python / pyright), WI-nanom.

An optional fidelity backend that executes nothing from the analysed
repository. Its parts:

- ``invoke.py`` shells out to ``scip-python index`` to produce a SCIP blob.
- ``translate.py`` turns that blob into ``(symbols, edges)`` through the
  shared importer, plus what scip-python's output needs: it drops
  the PARAMETER and META symbols the syntax arm never models, an external
  callee keeps the class or module that declares it, and a callee declared
  at an interface (``typing.Mapping``) states no module.
- ``analyzer.py`` registers ``scip_python`` beside the ``python`` analyzer
  with the merge anchor the ADR-0057 pass pairs on.

Whether it runs, how a run ends and what that says are every backend's
(:mod:`hypergumbo_core.backend_runner`); what hypergumbo knows of it, and where
the user's choice is read, is its entry in :mod:`hypergumbo_core.type_backends`.
"""
from hypergumbo_lang_scip_python.invoke import (
    run_scip_python_index,
)
from hypergumbo_lang_scip_python.translate import translate_scip_python_to_hg

__version__ = "12.0.0"

#: Module paths for analyzer discovery via entry-points (ADR-0012 Step 1).
ANALYZER_MODULES = [
    "hypergumbo_lang_scip_python.analyzer",
]

__all__ = [
    "ANALYZER_MODULES",
    "run_scip_python_index",
    "translate_scip_python_to_hg",
]
