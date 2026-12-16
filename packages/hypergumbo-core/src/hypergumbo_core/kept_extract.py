# SPDX-License-Identifier: AGPL-3.0-or-later
"""A linker's per-file extraction, kept across runs by the text (ADR-0068).

WHY. Plan step 11 makes the linkers incremental one at a time by splitting
each into two halves: what it reads out of one file's text (call sites,
registration pairs, names), which depends on nothing but that text, and the
match of those facts against the whole run's symbols, which runs every time.
The first half is what this module keeps. A later run over the same text
gets the stored facts back and skips the parse and the walk.

HOW. ``kept_extract(name, text, extract)`` runs ``extract(text)`` unless
``HYPERGUMBO_LINKER_EXTRACT_CACHE`` names a directory. When it does, the
result is kept as a pickle under sha256 of the analyzer identity (every
hypergumbo package's code and data, the grammars and the interpreter), the
extraction's ``name`` and the text, and read back for the same three later.

WHAT THE CALLER OWES. ``extract`` must be a function of ``text`` alone:
nothing about the file's path, the run or the symbol table may reach its
result, because none of them is in the key. A linker that needs the path
joins it to the facts after the call. ``name`` must differ between
extractions that return different things for one text.

FAILURES. An entry that cannot be read or unpickled is extracted again and
replaced; a value that cannot be pickled, or a directory that cannot be
written, is returned without being kept. Either way the caller gets what
``extract`` returns, so output never depends on the cache. The module lives
outside ``linkers/`` because its own reads are of kept entries, not source,
and ``linkers/`` reads source only through ``_text_filters``'s counted log.
"""
from __future__ import annotations

import hashlib
import os
import pickle
from pathlib import Path
from typing import Callable, TypeVar

T = TypeVar("T")

LINKER_EXTRACT_CACHE_ENV = "HYPERGUMBO_LINKER_EXTRACT_CACHE"


def kept_extract(name: str, text: str, extract: Callable[[str], T]) -> T:
    """``extract(text)``, kept across runs when the cache directory is set."""
    directory = os.environ.get(LINKER_EXTRACT_CACHE_ENV)
    if not directory:
        return extract(text)
    from .analyzer_identity import compute_analyzer_identity_hash

    digest = hashlib.sha256()
    for part in (compute_analyzer_identity_hash(), name):
        digest.update(part.encode("utf-8"))
        digest.update(b"\0")
    digest.update(text.encode("utf-8", "surrogatepass"))
    key = digest.hexdigest()
    entry = Path(directory) / key[:2] / f"{key}.pickle"
    try:
        kept: T = pickle.loads(entry.read_bytes())  # noqa: S301 - own entries
        return kept
    except (OSError, pickle.UnpicklingError, EOFError, ValueError, TypeError,
            AttributeError, IndexError):
        pass
    value = extract(text)
    try:
        data = pickle.dumps(value)
        entry.parent.mkdir(parents=True, exist_ok=True)
        partial = entry.with_suffix(f".{os.getpid()}.part")
        partial.write_bytes(data)
        os.replace(partial, entry)
    except (OSError, pickle.PicklingError, TypeError, AttributeError):
        pass
    return value
