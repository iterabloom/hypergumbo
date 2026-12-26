# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-scip-typescript/src/hypergumbo_lang_scip_typescript/translate.py
"""The translation gives the same records whichever form the index writes positions in.

SCIP writes an occurrence's position in the integer arrays or in the typed
fields that replace them. scip-typescript 0.4.0 writes the arrays; a
user's own newer scip-typescript is run in preference to the pinned one and may
write the other. The recording is re-encoded into the other form
(``helpers_scip_forms``) and translated again: every symbol and every edge
must come out the same.

A second re-encoding moves only the enclosing ranges and leaves ``range``
in the array. Read without core's reader that index raises nothing: each
function's extent shrinks to its name, and the calls in its body are lost.
"""
from __future__ import annotations

from typing import Any, List, Tuple

import pytest

from hypergumbo_core.ir import Edge, Symbol
from helpers_scip_forms import in_the_other_form
from hypergumbo_lang_scip_typescript.translate import translate_scip_typescript_to_hg

from recorded_scip_typescript_0_4_0 import (
    corpus_project_index_bytes,
    heritage_project_index_bytes,
    sample_project_index_bytes,
    site_project_index_bytes,
)


def _records(translated: Tuple[List[Symbol], List[Edge]]) -> Tuple[List[Any], List[Any]]:
    symbols, edges = translated
    return [s.to_dict() for s in symbols], [e.to_dict() for e in edges]


RECORDINGS = (sample_project_index_bytes, site_project_index_bytes,
              heritage_project_index_bytes, corpus_project_index_bytes)


@pytest.mark.parametrize("recording", RECORDINGS, ids=lambda f: f.__name__)
class TestPositionForms:
    def test_the_typed_form_translates_to_the_same_records(self, recording: Any) -> None:
        recorded = recording()
        typed = in_the_other_form(recorded)
        assert typed != recorded, "reach: the index really is in the other form"
        was = _records(translate_scip_typescript_to_hg(recorded, run_id="scip-run"))
        assert was[0] and was[1], "reach: an empty translation would pass vacuously"
        assert _records(translate_scip_typescript_to_hg(typed, run_id="scip-run")) == was

    def test_typed_enclosing_ranges_alone_translate_to_the_same_records(self, recording: Any) -> None:
        recorded = recording()
        partly = in_the_other_form(recorded, enclosing_only=True)
        assert partly != recorded, "reach: the recording has enclosing ranges to move"
        assert _records(translate_scip_typescript_to_hg(partly, run_id="scip-run")) == _records(translate_scip_typescript_to_hg(recorded, run_id="scip-run"))
