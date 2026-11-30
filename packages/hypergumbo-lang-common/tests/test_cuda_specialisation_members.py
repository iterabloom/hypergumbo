# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/analyze/c_family.py
"""A CUDA member function of a class-template specialisation hashes its
class (WI-rosog).

``c_family_scope_chain`` read a struct's name from its ``type_identifier``
only, so ``template <> struct Tr<int>`` (named by a ``template_type``)
contributed nothing, and ``Tr<int>``'s and ``Tr<float>``'s ``f`` tied (whisper
ggml-cuda: ``get_alpha`` x3). The specialisation is now in the chain as
written, arguments kept.
"""
from __future__ import annotations

from pathlib import Path

from hypergumbo_lang_common.cuda import analyze_cuda_files

_CU = """\
struct A { __device__ int get() { return 1; } };
template <typename T> struct Tr { static int f() { return 0; } };
template <> struct Tr<int> { static int f() { return 1; } };
template <> struct Tr<float> { static int f() { return 2; } };
"""


def test_specialisation_members_do_not_tie(tmp_path: Path) -> None:
    (tmp_path / "a.cu").write_text(_CU)
    fs = [s for s in analyze_cuda_files(tmp_path).symbols if s.name == "f"]
    assert sorted(s.span.start_line for s in fs) == [2, 3, 4]  # reach: primary + 2
    assert len({s.stable_id for s in fs}) == 3


def test_the_primary_and_a_plain_struct_hash_as_before(tmp_path: Path) -> None:
    """Control: a struct named by a ``type_identifier`` contributes it as
    before; the primary template's and ``A``'s members have the ids they
    have in a file without the specialisations."""
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "a.cu").write_text(_CU)
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "a.cu").write_text("\n".join(_CU.splitlines()[:2]) + "\n")

    def ids(root: Path) -> dict[tuple[str, int], str | None]:
        return {(s.name, s.span.start_line): s.stable_id for s in analyze_cuda_files(root).symbols}

    with_specs, plain = ids(tmp_path / "s"), ids(tmp_path / "p")
    assert set(plain) == {("get", 1), ("f", 2)}
    for key, value in plain.items():
        assert with_specs[key] == value
