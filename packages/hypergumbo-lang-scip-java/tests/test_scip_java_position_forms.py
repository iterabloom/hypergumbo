# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-scip-java/src/hypergumbo_lang_scip_java/translate.py
"""The translation gives the same records whichever form the index writes positions in.

SCIP writes an occurrence's position in the integer arrays or in the typed
fields that replace them. scip-java 0.14.2 writes the typed fields; a
user's own newer scip-java is run in preference to the pinned one and may
write the other. The recording is re-encoded into the other form
(``helpers_scip_forms``) and translated again: every symbol and every edge
must come out the same.
"""
from __future__ import annotations

from typing import Any, List, Tuple

import pytest

from hypergumbo_core.ir import Edge, Symbol
from helpers_scip_forms import in_the_other_form
from hypergumbo_lang_scip_java.translate import translate_scip_java_to_hg

from recorded_scip_java_0_14_2 import SAMPLES, sample_index_bytes


def _records(translated: Tuple[List[Symbol], List[Edge]]) -> Tuple[List[Any], List[Any]]:
    symbols, edges = translated
    return [s.to_dict() for s in symbols], [e.to_dict() for e in edges]


@pytest.mark.parametrize("name", SAMPLES)
class TestPositionForms:
    def test_the_array_form_translates_to_the_same_records(self, name: str) -> None:
        recorded = sample_index_bytes(name)
        arrays = in_the_other_form(recorded)
        assert arrays != recorded, "reach: the index really is in the other form"
        was = _records(translate_scip_java_to_hg(recorded, run_id="scip-run"))
        assert was[0] and was[1], "reach: an empty translation would pass vacuously"
        assert _records(translate_scip_java_to_hg(arrays, run_id="scip-run")) == was
