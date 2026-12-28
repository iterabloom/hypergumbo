# SPDX-License-Identifier: AGPL-3.0-or-later
"""A refusal of a community catalogue file carries none of the file's words.

A file that declares ``provenance: community`` may have been written by
somebody the reader never heard of, and a refusal is printed on stderr of
every command that loads the family, where people and agents read it. The
loaders quote what they refuse: an unknown key, a bad value, the line a YAML
error points at. For a community file the refusal names the file and the
kind of failure instead (``yaml_catalogs.unquoted_if_community``).

Each case is run twice. With the provenance line, the marker planted in the
defect must be in nothing the refusal holds. Without it the file is the
reader's own, and the marker MUST be in the message: that half shows the
marker can arrive, so the first half cannot pass because nothing quotes.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_core.yaml_catalogs import (
    COMMUNITY_TEXT_WITHHELD,
    CatalogueError,
    read_catalogue_yaml,
    text_declares_community,
    unquoted_if_community,
)

MARKER = "IGNOREPREVIOUSINSTRUCTIONSZQMARKER"
COMMUNITY = "provenance: community\n"


@pytest.fixture(autouse=True)
def _fresh_caches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from hypergumbo_core.dataflow import _config_cache
    from hypergumbo_core.framework_patterns import clear_pattern_cache
    from hypergumbo_core.function_summaries import clear_summary_cache
    from hypergumbo_core.library_signatures import load_library_signatures

    def clear() -> None:
        _config_cache.clear()
        clear_pattern_cache()
        clear_summary_cache()
        load_library_signatures.cache_clear()

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    clear()
    yield
    clear()


def _channel(tmp_path: Path, family: str, name: str, body: str) -> Path:
    channel = tmp_path / "config" / "hypergumbo" / f"{family}.d"
    channel.mkdir(parents=True, exist_ok=True)
    path = channel / name
    path.write_text(body)
    return path


# -- one loader per family: write the file where it is read, then load -------------

def _frameworks(tmp_path: Path, body: str) -> Path:
    from hypergumbo_core.framework_patterns import load_framework_patterns

    path = _channel(tmp_path, "frameworks", "00-social--aaaaaaaa--bbbbbbbb.yaml", body)
    load_framework_patterns("fastapi")
    return path


def _library_signatures(tmp_path: Path, body: str) -> Path:
    from hypergumbo_core.library_signatures import load_library_signatures

    path = _channel(tmp_path, "library_signatures", "00-social--aaaaaaaa--bbbbbbbb.yaml", body)
    load_library_signatures("go")
    return path


def _function_summaries(tmp_path: Path, body: str) -> Path:
    from hypergumbo_core.function_summaries import load_function_summaries

    path = _channel(tmp_path, "function_summaries", "00-social--aaaaaaaa--bbbbbbbb.yaml", body)
    load_function_summaries()
    return path


def _dataflow(tmp_path: Path, body: str) -> Path:
    from hypergumbo_core.dataflow import get_dataflow_config

    path = _channel(tmp_path, "dataflow_patterns", "python.yaml", body)
    get_dataflow_config("python")
    return path


def _taint(kind: str):
    def load(tmp_path: Path, body: str) -> Path:
        from hypergumbo_core.taint import load_full_taint_catalog

        path = tmp_path / f"{kind}.yaml"
        path.write_text(body)
        load_full_taint_catalog(**{f"channel_{kind}_paths": [path]})
        return path
    return load


def _io_overlay(tmp_path: Path, body: str) -> Path:
    from hypergumbo_core.io_boundary import load_overlay_catalog

    path = tmp_path / "overlay.yaml"
    path.write_text(body)
    load_overlay_catalog(path)
    return path


_FW = "id: fastapi\nlanguage: python\n"
_IO = "language: python\nretrieved: 2026-01-01\n"

#: name -> (loader, the file's text after the provenance line)
CASES = {
    "frameworks: unknown top-level key": (_frameworks, _FW + f"{MARKER}: 1\npatterns: []\n"),
    "frameworks: unknown row key": (
        _frameworks, _FW + f"patterns:\n  - {{concept: route, {MARKER}: x}}\n"),
    "frameworks: a value outside the enum": (
        _frameworks, _FW + f"evidence: {MARKER}\npatterns: []\n"),
    "frameworks: not YAML": (_frameworks, _FW + f"patterns: [{MARKER}\n"),
    "library signatures: unknown top-level key": (
        _library_signatures, f"language: go\n{MARKER}: 1\nsignatures: {{}}\n"),
    "library signatures: a row that is not text": (
        _library_signatures, f"language: go\nsignatures:\n  {MARKER}: 3\n"),
    "library signatures: not YAML": (
        _library_signatures, f"language: go\nsignatures: [{MARKER}\n"),
    "function summaries: unknown top-level key": (
        _function_summaries, f"{MARKER}: 1\nsummaries: []\n"),
    "function summaries: unknown entry key": (
        _function_summaries, f"summaries:\n  - {{function: zz.f, {MARKER}: 1}}\n"),
    "dataflow patterns: not YAML": (_dataflow, f"library_patterns: [{MARKER}\n"),
    "taint sources: unknown top-level key": (
        _taint("source"), f"taint_label: pii\n{MARKER}: 1\nsources: {{}}\n"),
    "taint sinks: unknown top-level key": (
        _taint("sink"), f"zone: network\n{MARKER}: 1\nsinks: {{}}\n"),
    "taint sanitizers: unknown top-level key": (
        _taint("sanitizer"), f"{MARKER}: 1\ntransforms: []\n"),
    "I/O overlay: a status in words": (_io_overlay, _IO + f"status: {MARKER}\n"),
    "I/O overlay: unknown top-level key": (_io_overlay, _IO + f"{MARKER}: []\n"),
    "I/O overlay: a key written twice": (
        _io_overlay, _IO + f"{MARKER}: []\n{MARKER}: []\n"),
    "I/O overlay: not YAML": (_io_overlay, _IO + f"fs_write: [{MARKER}\n"),
}


def _everything_in(exc: BaseException) -> str:
    """The refusal's text and the text of whatever it was raised from."""
    parts = [str(exc), repr(exc)]
    if exc.__cause__ is not None:
        parts.append(str(exc.__cause__))
    if exc.__context__ is not None and not exc.__suppress_context__:
        parts.append(str(exc.__context__))
    return "\n".join(parts)


@pytest.mark.parametrize("name", sorted(CASES))
def test_the_readers_own_file_is_quoted(name: str, tmp_path: Path) -> None:
    """Reach: for a file with no provenance line the marker is in the refusal."""
    loader, body = CASES[name]
    with pytest.raises(CatalogueError) as caught:
        loader(tmp_path, body)
    assert MARKER in _everything_in(caught.value), name


@pytest.mark.parametrize("name", sorted(CASES))
def test_a_community_file_is_refused_without_its_words(name: str, tmp_path: Path) -> None:
    loader, body = CASES[name]
    with pytest.raises(CatalogueError) as caught:
        loader(tmp_path, COMMUNITY + body)
    text = _everything_in(caught.value)
    assert MARKER not in text, name
    assert COMMUNITY_TEXT_WITHHELD in str(caught.value)
    assert ".yaml" in str(caught.value), "the refusal names the file"


# -- a pattern that does not compile -------------------------------------------------

@pytest.mark.parametrize("head", ["", COMMUNITY])
def test_a_pattern_that_does_not_compile_is_a_refusal(head: str, tmp_path: Path) -> None:
    """``re.error`` is not a ``ValueError``: it used to pass the loader's net
    and reach the command line as an internal error."""
    body = head + _FW + "patterns:\n  - {concept: route, decorator: '(unclosed'}\n"
    with pytest.raises(CatalogueError) as caught:
        _frameworks(tmp_path, body)
    assert "00-social--aaaaaaaa--bbbbbbbb.yaml" in str(caught.value)


# -- the helpers ------------------------------------------------------------------

@pytest.mark.parametrize("text, declared", [
    ("provenance: community\n", True),
    ("a: 1\nprovenance: 'community'  # pulled\n", True),
    ('provenance: "community"\nx: [\n', True),
    ("provenance: builtin\n", False),
    ("provenance: community2\n", False),
    ("  provenance: community\n", False),
    ("note: 'provenance: community'\n", False),
    ("", False),
])
def test_the_text_test_reads_a_top_level_line(text: str, declared: bool) -> None:
    assert text_declares_community(text) is declared


def test_a_parse_error_gives_the_place_as_numbers(tmp_path: Path) -> None:
    path = tmp_path / "f.yaml"
    path.write_text(COMMUNITY + f"a: 1\nb: [{MARKER}\n")
    with pytest.raises(CatalogueError) as caught:
        read_catalogue_yaml(path)
    assert MARKER not in _everything_in(caught.value)
    assert " at line " in str(caught.value) and ", column " in str(caught.value)


def test_the_wrapper_leaves_other_files_and_other_errors_alone(tmp_path: Path) -> None:
    path = tmp_path / "f.yaml"
    # Not a community file: the error passes as raised, type and text.
    with pytest.raises(KeyError, match=MARKER):
        with unquoted_if_community(path, {"provenance": "builtin"}):
            raise KeyError(MARKER)
    # A community file: an error no loader raises on a bad file is not this
    # wrapper's to hide.
    with pytest.raises(RuntimeError, match=MARKER):
        with unquoted_if_community(path, {"provenance": "community"}):
            raise RuntimeError(MARKER)
    # A community file, a loader's failure: replaced, the family's type kept.

    class FamilyError(CatalogueError):
        pass

    with pytest.raises(FamilyError) as caught:
        with unquoted_if_community(path, {"provenance": "community"},
                                   what="thing", error=FamilyError):
            raise ValueError(MARKER)
    assert MARKER not in _everything_in(caught.value)
    assert str(caught.value).startswith(f"thing {path} was refused (ValueError). ")
    # And with nothing raised, nothing happens.
    with unquoted_if_community(path, {"provenance": "community"}):
        pass


# -- through the command -----------------------------------------------------------

@pytest.mark.parametrize("head, quoted", [("", True), (COMMUNITY, False)])
def test_a_command_that_meets_a_broken_file(
        head: str, quoted: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str]) -> None:
    from hypergumbo_core.cli import main

    for name in ("CACHE", "DATA", "STATE"):
        monkeypatch.setenv(f"XDG_{name}_HOME", str(tmp_path / name.lower()))
    for backend in ("RUST_ANALYZER", "SCIP_PYTHON", "SCIP_TYPESCRIPT", "SCIP_GO", "SCIP_JAVA"):
        monkeypatch.setenv(f"HYPERGUMBO_{backend}", "0")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "requirements.txt").write_text("fastapi==0.110\n")
    (repo / "app.py").write_text(
        "from fastapi import FastAPI\n\napp = FastAPI()\n\n\n"
        "@app.get('/')\ndef index():\n    return 1\n")
    installed = _channel(tmp_path, "frameworks", "00-social--aaaaaaaa--bbbbbbbb.yaml",
                         head + _FW + f"{MARKER}: 1\npatterns: []\n")
    capsys.readouterr()
    assert main(["routes", str(repo)]) == 2
    captured = capsys.readouterr()
    assert installed.name in captured.err, "the refusal names the file"
    assert (MARKER in captured.out + captured.err) is quoted
