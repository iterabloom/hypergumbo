# SPDX-License-Identifier: AGPL-3.0-or-later
"""INV-gujus: no runtime subcommand downloads an embedding model.

``runtime-cli-no-network`` says embeddings downloads happen only through the
install path, never from analysis. Two things keep it true:

* the runtime loader, ``_load_st_model_offline_first``, is cache-only: a
  ``local_files_only=True`` attempt and NO download-allowed retry. A fallback
  to a network-allowed ``SentenceTransformer(name)`` on a cache miss would make
  the first ``sketch`` fetch ``microsoft/unixcoder-base`` from huggingface.co.
  On a miss it degrades with the remedy named.
* the install path (``install-embeddings``, ``add-extras``) fetches the
  weights, not only the library.

A pip extra (``pip install 'hypergumbo[embeddings]'``) cannot fetch weights, so
for that path the degradation warning is the remedy.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from hypergumbo_core import cli, sketch_embeddings
from hypergumbo_core.sketch_embeddings import (
    EMBEDDING_MODEL_REVISION,
    EMBEDDING_MODEL_SHA256,
    EMBEDDING_MODELS,
    EmbeddingsUnavailable,
    _load_st_model_offline_first,
    fetch_embedding_models,
)


def test_the_runtime_loader_never_retries_with_the_network() -> None:
    st_cls = MagicMock(side_effect=OSError("not cached"))
    with pytest.raises(EmbeddingsUnavailable, match="install-embeddings"):
        _load_st_model_offline_first(st_cls, "m", truncate_dim=8)
    assert st_cls.call_count == 1
    assert st_cls.call_args.kwargs.get("local_files_only") is True
    assert st_cls.call_args.kwargs.get("revision") == EMBEDDING_MODEL_REVISION


def test_a_value_error_cache_miss_also_degrades() -> None:
    st_cls = MagicMock(side_effect=ValueError("no local entry"))
    with pytest.raises(EmbeddingsUnavailable):
        _load_st_model_offline_first(st_cls, "m")
    assert st_cls.call_count == 1


def test_a_failed_cached_load_restores_the_callers_offline_setting(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    with pytest.raises(EmbeddingsUnavailable):
        _load_st_model_offline_first(MagicMock(side_effect=OSError()), "m")
    assert "HF_HUB_OFFLINE" not in __import__("os").environ


def test_the_warning_names_a_remedy_that_fetches_the_weights() -> None:
    sketch_embeddings._EMBEDDINGS_UNAVAILABLE_WARNED = False
    try:
        with pytest.warns(UserWarning) as rec:
            sketch_embeddings._warn_embeddings_unavailable(OSError("x"))
    finally:
        sketch_embeddings._EMBEDDINGS_UNAVAILABLE_WARNED = False
    text = str(rec[0].message)
    assert "hypergumbo install-embeddings" in text
    assert "downloads" in text and "never" in text


def _a_model(folder: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A model of two small files, pinned for the test."""
    folder.mkdir(parents=True)
    pins = {"config.json": b"{}", "pytorch_model.bin": b"weights"}
    for name, body in pins.items():
        (folder / name).write_bytes(body)
    monkeypatch.setattr(sketch_embeddings, "EMBEDDING_MODEL_SHA256",
                        {name: hashlib.sha256(body).hexdigest() for name, body in pins.items()})
    return folder


def _the_library(monkeypatch: pytest.MonkeyPatch, download: object) -> None:
    """Stand in for ``huggingface_hub``, which the embeddings extra brings."""
    library = types.ModuleType("huggingface_hub")
    library.snapshot_download = download  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "huggingface_hub", library)


def test_the_install_path_fetches_every_model_at_the_pinned_revision(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    snapshot = _a_model(tmp_path / "m" / "snapshots" / "r", monkeypatch)
    seen: list[tuple[str, dict, object]] = []

    def download(name: str, **kw: object) -> str:
        seen.append((name, dict(kw), os.environ.get("HF_HUB_OFFLINE")))
        return str(snapshot)

    monkeypatch.setattr(sketch_embeddings, "_hf_model_is_cached", lambda name: False)
    _the_library(monkeypatch, download)
    fetch_embedding_models()
    assert [s[0] for s in seen] == list(EMBEDDING_MODELS)
    assert all(s[1] == {"revision": EMBEDDING_MODEL_REVISION,
                        "allow_patterns": ["config.json", "pytorch_model.bin"]} and s[2] is None for s in seen)
    assert os.environ["HF_HUB_OFFLINE"] == "1"


def test_weights_that_are_not_the_pinned_ones_are_refused(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    snapshot = _a_model(tmp_path / "m" / "snapshots" / "r", monkeypatch)
    (snapshot / "pytorch_model.bin").write_bytes(b"other weights")
    monkeypatch.setattr(sketch_embeddings, "_hf_model_is_cached", lambda name: False)
    _the_library(monkeypatch, lambda name, **kw: str(snapshot))
    with pytest.raises(RuntimeError, match="is not the file this version of hypergumbo expects"):
        fetch_embedding_models()


def test_only_the_pinned_revision_whole_counts_as_cached(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HF_HOME", str(tmp_path))
    snapshots = tmp_path / "hub" / "models--org--m" / "snapshots"
    assert "pytorch_model.bin" in EMBEDDING_MODEL_SHA256
    _a_model(snapshots / "another-revision", monkeypatch)
    assert sketch_embeddings._hf_model_is_cached("org/m") is False
    pinned = _a_model(snapshots / EMBEDDING_MODEL_REVISION, monkeypatch)
    assert sketch_embeddings._hf_model_is_cached("org/m") is True
    (pinned / "config.json").unlink()
    assert sketch_embeddings._hf_model_is_cached("org/m") is False


def test_a_cached_model_is_not_fetched_again(monkeypatch: pytest.MonkeyPatch) -> None:
    download = MagicMock()
    monkeypatch.setattr(sketch_embeddings, "_hf_model_is_cached", lambda name: True)
    _the_library(monkeypatch, download)
    fetch_embedding_models()
    download.assert_not_called()


def _args(**kw: bool) -> argparse.Namespace:
    return argparse.Namespace(check=kw.get("check", False), quiet=kw.get("quiet", True))


def _fetch_calls(run: MagicMock) -> list[list[str]]:
    return [c.args[0] for c in run.call_args_list
            if "fetch_embedding_models" in " ".join(c.args[0])]


def test_install_embeddings_fetches_the_weights_after_pip() -> None:
    ok = MagicMock(returncode=0)
    with patch.object(cli, "_is_embeddings_available", return_value=False), \
            patch.object(cli, "_embedding_models_cached", return_value=False), \
            patch.object(subprocess, "run", return_value=ok) as run:
        assert cli.cmd_install_embeddings(_args()) == 0
    assert len(_fetch_calls(run)) == 1


def test_an_already_installed_library_still_gets_its_weights() -> None:
    ok = MagicMock(returncode=0)
    with patch.object(cli, "_is_embeddings_available", return_value=True), \
            patch.object(cli, "_get_embeddings_version", return_value="5.7.0"), \
            patch.object(cli, "_embedding_models_cached", return_value=False), \
            patch.object(subprocess, "run", return_value=ok) as run:
        assert cli.cmd_install_embeddings(_args()) == 0
    (cmd,) = [c.args[0] for c in run.call_args_list]
    assert "fetch_embedding_models" in " ".join(cmd)


def test_a_failed_fetch_fails_the_install(capsys: pytest.CaptureFixture[str]) -> None:
    def run(cmd, **kw):
        return MagicMock(returncode=1 if "fetch_embedding_models" in " ".join(cmd) else 0)

    with patch.object(cli, "_is_embeddings_available", return_value=False), \
            patch.object(cli, "_embedding_models_cached", return_value=False), \
            patch.object(subprocess, "run", side_effect=run):
        assert cli.cmd_install_embeddings(_args()) == 1
    assert "model" in capsys.readouterr().err


def test_add_extras_embeddings_also_fetches_the_weights() -> None:
    ok = MagicMock(returncode=0)
    with patch.object(cli, "_embedding_models_cached", return_value=False), \
            patch.object(subprocess, "run", return_value=ok) as run:
        assert cli._install_embeddings_impl(quiet=True) is True
    assert len(_fetch_calls(run)) == 1


def test_install_fetches_only_models_a_loader_loads() -> None:
    """A model in EMBEDDING_MODELS that no loader passes to the cache-only
    constructor is a download nothing uses. The Additional Files ranking's
    model was one from the day that ranking stopped using it (measurement
    0033) until it was taken off this list."""
    import inspect
    import re

    source = inspect.getsource(sketch_embeddings)
    constants = set(re.findall(
        r"_load_st_model_offline_first\(\s*\w+,\s*(_[A-Z_]+)", source))
    assert constants, "no loader call found: the pattern no longer matches the code"
    loaded = {getattr(sketch_embeddings, name) for name in constants}
    assert set(EMBEDDING_MODELS) == loaded


def test_a_fetch_that_cannot_start_is_a_failure(capsys: pytest.CaptureFixture[str]) -> None:
    with patch.object(cli, "_embedding_models_cached", return_value=False), \
            patch.object(subprocess, "run", side_effect=OSError("no interpreter")):
        assert cli._fetch_embedding_models(quiet=False) is False
    captured = capsys.readouterr()
    assert "Downloading the embedding model weights" in captured.out
    assert "no interpreter" in captured.err


def test_the_cache_probe_asks_about_every_model(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []
    monkeypatch.setattr(sketch_embeddings, "_hf_model_is_cached",
                        lambda name: asked.append(name) or True)
    assert cli._embedding_models_cached() is True
    assert asked == list(EMBEDDING_MODELS)


def test_add_extras_fails_when_the_weights_cannot_be_fetched() -> None:
    ok = MagicMock(returncode=0)
    with patch.object(cli, "_fetch_embedding_models", return_value=False), \
            patch.object(subprocess, "run", return_value=ok):
        assert cli._install_embeddings_impl(quiet=True) is False


def test_check_fails_when_the_library_is_there_but_the_weights_are_not(
        capsys: pytest.CaptureFixture[str]) -> None:
    """``--check`` reports a working install, and without the weights analysis
    degrades, so the library alone is not one."""
    with patch.object(cli, "_is_embeddings_available", return_value=True), \
            patch.object(cli, "_get_embeddings_version", return_value="5.7.0"), \
            patch.object(cli, "_embedding_models_cached", return_value=False):
        assert cli.cmd_install_embeddings(_args(check=True)) == 1
    assert "weights have not been downloaded" in capsys.readouterr().out


def test_the_child_imports_the_fetcher_by_its_own_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ``-c`` program is built from the function object, so it names the
    function that exists rather than a string that can drift from it; and
    the reference is what lets the test-only-reachability gate see that the
    install path reaches ``fetch_embedding_models`` (a string-only spelling
    leaves the gate red). Run the generated program against a recorder."""
    ok = MagicMock(returncode=0)
    with patch.object(cli, "_embedding_models_cached", return_value=False), \
            patch.object(subprocess, "run", return_value=ok) as run:
        assert cli._fetch_embedding_models(quiet=True) is True
    (cmd,) = [c.args[0] for c in run.call_args_list]
    assert cmd[1] == "-c"
    # Built from the real function; run it against a recorder in its place.
    calls: list[str] = []
    monkeypatch.setattr(
        sketch_embeddings, "fetch_embedding_models", lambda: calls.append("fetched"),
    )
    exec(cmd[2], {})  # noqa: S102 - the program the child would run
    assert calls == ["fetched"]
