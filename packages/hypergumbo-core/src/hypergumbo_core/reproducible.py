# SPDX-License-Identifier: AGPL-3.0-or-later
"""``survey --reproducible``: the fixed values a byte-reproducible survey writes.

A default survey is reproducible at L2 only (``reproducibility_context``): its
nodes, edges, ``stable_id`` values and ``run_signature`` values come out the
same for the same tree, but each analysis run carries a fresh ``uuid:``
``execution_id`` (copied into the ``origin_run_id`` of every node and edge it
produced) and wall-clock readings (``generated_at``, ``started_at``,
``duration_ms``, ``cpu_ms``). Two surveys of an unchanged tree therefore differ
on every node and edge, which hides any real change from a plain ``diff``.

Under ``--reproducible`` those values are replaced, so two surveys of the same
tree with the same hypergumbo, Python and grammars are byte-identical:

* each run id becomes a ``sha256:`` digest of what the run is (pass id, final
  ``run_signature``, ``repo_fingerprint``), minted by
  ``ir.deterministic_execution_id`` and rewritten into every node and edge by
  ``finalize._finalize_reproducible_runs``. A start time is deliberately not
  hashed: it is the value that changes between runs;
* ``generated_at`` and every ``started_at`` take one fixed time
  (:func:`reproducible_timestamp`);
* ``duration_ms`` is :data:`REPRODUCIBLE_DURATION_MS` and ``cpu_ms`` is
  ``null``: the run was not timed in a form the map records (``cpu_ms`` null
  already means "not measured");
* ``reproducibility_context.byte_reproducible`` is ``true``, so a reader can
  tell the fixed values from measured ones.

Why a flag and not the default: the uuid default keeps every human run's
``execution_id`` distinct, which the ``origin_run_id`` provenance join and the
``uuid:`` form asserted by tests rely on; the flag serves callers that compare
surveys (two surveys of one tree, or a survey layer that always passes it).

The fixed time follows the reproducible-builds convention: ``SOURCE_DATE_EPOCH``
(integer seconds since the epoch) when it is set and not empty, else the epoch
itself. A malformed value is refused rather than ignored, because a silently
ignored value would give a timestamp the caller did not ask for.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone

#: The fixed timestamp when ``SOURCE_DATE_EPOCH`` is not set.
EPOCH_ZERO = "1970-01-01T00:00:00Z"

#: ``duration_ms`` of every run in a reproducible survey: not measured.
REPRODUCIBLE_DURATION_MS = 0


def reproducible_timestamp() -> str:
    """The ISO-8601 UTC time a reproducible survey writes for every timestamp.

    ``SOURCE_DATE_EPOCH`` when set to a non-negative integer, the epoch when
    unset or empty; ``ValueError`` naming the variable for any other value.
    """
    raw = os.environ.get("SOURCE_DATE_EPOCH", "").strip()
    if not raw:
        return EPOCH_ZERO
    if not raw.isdigit():
        raise ValueError(
            f"SOURCE_DATE_EPOCH must be a non-negative integer number of "
            f"seconds, got {raw!r}"
        )
    moment = datetime.fromtimestamp(int(raw), tz=timezone.utc)
    return moment.isoformat().replace("+00:00", "Z")
