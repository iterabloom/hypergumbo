# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/cuda.py
# covers: packages/hypergumbo-lang-common/src/hypergumbo_lang_common/glsl.py
"""A CUDA or GLSL function several files define is the caller's own file's,
or nobody's (ADR-0064, batch 5g).

Both analyzers looked a call up in a table of the whole run keyed by the
LOWERCASED name, the last file read winning. A shader file is a program of
its own, and so is a CUDA translation unit with its own helper: on whisper's
Vulkan shaders 38 of 403 resolved calls went to another file's function
when the caller's file defines the name and 134 more were on a name several
files define; on two CUDA trees 59 and 108 of 2,317. The caller's own file's
definition is bound (``core.own_file_first``); a name several files define
and the caller's does not is unresolved; a name one other file defines keeps
its bind and its mark ``name`` (no ``#include`` is read). Both languages are
case-sensitive, and the name is looked up as written.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_common.cuda import analyze_cuda_files
from hypergumbo_lang_common.glsl import analyze_glsl_files

_ORDERS = [("a", "z"), ("z", "a")]
_LANGUAGES = [
    (analyze_cuda_files, "cu", "__device__ float {name}(float x) {{ return x; }}\n",
     "void run_{tag}(float* a) {{ a[0] = {name}(a[0]); }}\n"),
    (analyze_glsl_files, "comp", "float {name}(float x) {{ return x; }}\n",
     "void run_{tag}() {{ float y = {name}(1.0); }}\n"),
]


def _calls(result) -> dict[tuple[str, str], tuple[str, str | None]]:
    """``{(caller file, callee name): (target file or "unresolved", mark)}``."""
    by_id = {s.id: s for s in result.symbols}
    out: dict[tuple[str, str], tuple[str, str | None]] = {}
    for e in result.edges:
        if e.edge_type != "calls":
            continue
        target = by_id.get(e.dst)
        name = target.name if target is not None else (e.meta or {}).get("callee_name", e.dst)
        out[(by_id[e.src].path, name)] = (
            target.path if target is not None and e.is_resolved else "unresolved",
            (e.meta or {}).get("resolved_by"),
        )
    return out


def _write(tmp_path: Path, files: dict[str, str]) -> Path:
    for rel, text in files.items():
        (tmp_path / rel).write_text(text, encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("analyze, ext, define, call", _LANGUAGES, ids=["cuda", "glsl"])
@pytest.mark.parametrize("first, second", _ORDERS)
def test_two_files_with_one_helper_name_each_call_their_own(
    tmp_path, analyze, ext, define, call, first, second,
) -> None:
    calls = _calls(analyze(_write(tmp_path, {
        f"{name}.{ext}": define.format(name="helper") + call.format(name="helper", tag=name)
        for name in (first, second)
    })))
    assert calls[(f"{first}.{ext}", "helper")] == (f"{first}.{ext}", "same_file")
    assert calls[(f"{second}.{ext}", "helper")] == (f"{second}.{ext}", "same_file")


@pytest.mark.parametrize("analyze, ext, define, call", _LANGUAGES, ids=["cuda", "glsl"])
@pytest.mark.parametrize("first, second", _ORDERS)
def test_a_name_two_other_files_define_is_unresolved(
    tmp_path, analyze, ext, define, call, first, second,
) -> None:
    calls = _calls(analyze(_write(tmp_path, {
        f"{first}.{ext}": define.format(name="helper"),
        f"{second}.{ext}": define.format(name="helper"),
        f"m.{ext}": call.format(name="helper", tag="m"),
    })))
    assert calls[(f"m.{ext}", "helper")] == ("unresolved", None)


@pytest.mark.parametrize("analyze, ext, define, call", _LANGUAGES, ids=["cuda", "glsl"])
def test_a_name_one_other_file_defines_keeps_its_bind_and_says_name(
    tmp_path, analyze, ext, define, call,
) -> None:
    calls = _calls(analyze(_write(tmp_path, {
        f"lib.{ext}": define.format(name="scaleRows"),
        f"m.{ext}": call.format(name="scaleRows", tag="m"),
    })))
    assert calls[(f"m.{ext}", "scaleRows")] == (f"lib.{ext}", "name")


@pytest.mark.parametrize("analyze, ext, define, call", _LANGUAGES, ids=["cuda", "glsl"])
def test_a_name_is_looked_up_as_written(tmp_path, analyze, ext, define, call) -> None:
    """``Scale`` and ``scale`` are two names in both languages."""
    calls = _calls(analyze(_write(tmp_path, {
        f"lib.{ext}": define.format(name="Scale"),
        f"m.{ext}": call.format(name="scale", tag="m"),
    })))
    assert calls[(f"m.{ext}", "scale")] == ("unresolved", None)


_POOL = "struct {tag}_pool {{ int alloc(int n) {{ return n; }} }};\n"


@pytest.mark.parametrize("first, second", _ORDERS)
def test_a_cuda_call_through_a_receiver_is_not_given_to_the_callers_own_file(tmp_path, first, second) -> None:
    """whisper's ggml-cuda.cu: ``src0_dd_alloc.alloc(pool, size)`` is the
    member of the receiver's class, declared in common.cuh; the file's own
    ``alloc`` belongs to another class. Which file the call is written in
    says nothing about a member: several holders, no bind."""
    calls = _calls(analyze_cuda_files(_write(tmp_path, {
        f"{first}.cu": _POOL.format(tag=first) + f"int run_{first}({second}_pool& p) {{ return p.alloc(1); }}\n",
        f"{second}.cuh": _POOL.format(tag=second),
    })))
    assert calls[(f"{first}.cu", "alloc")] == ("unresolved", None)


def test_a_cuda_call_through_a_receiver_keeps_the_one_member_of_its_name(tmp_path) -> None:
    calls = _calls(analyze_cuda_files(_write(tmp_path, {
        "lib.cuh": _POOL.format(tag="vmm"),
        "m.cu": "int run(vmm_pool& p) { return p.alloc(1); }\n",
        "own.cu": "struct own_pool { int take(int n) { return n; } };\nint go(own_pool& p) { return p.take(2); }\n",
    })))
    assert calls[("m.cu", "alloc")] == ("lib.cuh", "name")
    # The one member of the name, in the caller's own file: found among every
    # function of the run all the same, since a member is not the file's.
    assert calls[("own.cu", "take")] == ("own.cu", "name")
