# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ask hypergumbo for the map its own analyzers make, whatever backends this machine has.

An installed type-checker backend is on by default, and one that runs the
analysed code makes a run without a terminal stop and ask for an answer. A
script here measures, compares or gates on a map, so the map must not depend on
what happens to be installed. ``plain_map()`` says no to the three backends that
change what a run of these scripts has always measured, unless the caller set
the variable: ``HYPERGUMBO_SCIP_PYTHON=1 scripts/measure-arms ...`` still asks
for the typed map. scip-typescript is left as it was. The shell scripts say the
same in one ``export`` line; ``tests/test_plain_map.py`` holds the two together.
"""
from __future__ import annotations

import os
from typing import MutableMapping

BACKENDS_OFF = ("HYPERGUMBO_SCIP_PYTHON", "HYPERGUMBO_SCIP_JAVA", "HYPERGUMBO_RUST_ANALYZER")


def plain_map(environ: "MutableMapping[str, str] | None" = None) -> None:
    """Turn those backends off in ``environ`` (this process's), where nobody has said otherwise."""
    for name in BACKENDS_OFF:
        (os.environ if environ is None else environ).setdefault(name, "0")
