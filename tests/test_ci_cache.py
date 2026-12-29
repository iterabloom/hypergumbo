# SPDX-License-Identifier: AGPL-3.0-or-later
"""The per-PR pipeline's package cache: the key, the check, the builder, the step settings.

``scripts/lib/ci_cache.py`` says what the cache is and why each part is the way it is.
These tests pin the behaviour each part promises:

* **the key** changes with everything that decides what the steps install, and with
  nothing else, so a checkout either finds a cache built for it or installs from PyPI;
* **the check** uses a cache only when its key is this checkout's and every file in it has
  the hash the committed list records, and fails the run for a file it cannot account for;
* **the builder** puts a cache in place only when it is complete and every download is in
  the hash list, and leaves the cache already there untouched when anything goes wrong;
* **the step settings** (``scripts/ci-step-env``, POSIX sh) turn the check's verdict into
  pip's settings, and a step that needs the network ends early only when it was told
  there is none;
* **the pipeline file** runs the check first and has every installing step read the
  settings before it installs.

Nothing here reaches the network or runs pip: the builder is given a stand-in for
``pip download`` that writes the files a test names, and a stand-in for the tool download.
The shell tests run the real ``scripts/ci-step-env`` under ``sh`` in a throwaway directory.
"""
# covers: scripts/lib/ci_cache.py
# covers: scripts/ci-step-env
# covers: scripts/ci-cache-check
# covers: scripts/build-ci-cache
# covers: .woodpecker/woodpecker.yml

from __future__ import annotations

import ast
import hashlib
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
LIB = REPO_ROOT / "scripts" / "lib"
STEP_ENV = REPO_ROOT / "scripts" / "ci-step-env"


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, LIB / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# The builder imports the constraints generator by name; load both the same way.
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))
cache = _load("ci_cache")

JQ = b"#!/bin/sh\necho jq\n"
TOOLS = {"jq": cache.Tool("1.6", "https://example.invalid/jq", hashlib.sha256(JQ).hexdigest())}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sdist(name: str, requires: str | None) -> bytes:
    """A source archive, with a ``[build-system]`` table when ``requires`` is given."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as bundle:
        files = {"setup.py": b"# setup\n"}
        if requires is not None:
            files["pyproject.toml"] = f"[build-system]\nrequires = {requires}\n".encode()
        for member, body in files.items():
            info = tarfile.TarInfo(f"{name}/{member}")
            info.size = len(body)
            bundle.addfile(info, io.BytesIO(body))
    return buffer.getvalue()


#: What the stand-in for PyPI serves: requirement name -> (filename, bytes).
PYPI: dict[str, tuple[str, bytes]] = {
    "ruff": ("ruff-0.15.3-py3-none-manylinux_2_17_x86_64.whl", b"ruff wheel"),
    "idna": ("idna-3.11-py3-none-any.whl", b"idna wheel"),
    "hatchling": ("hatchling-1.33.0-py3-none-any.whl", b"hatchling wheel"),
    "editables": ("editables-0.6-py3-none-any.whl", b"editables wheel"),
    "syrupy": ("syrupy-4.8.0-py3-none-any.whl", b"syrupy wheel"),
    "proquint": ("proquint-0.2.1.tar.gz", _sdist("proquint-0.2.1", '["flit_core>=3"]')),
    "flit-core": ("flit_core-3.12.0-py3-none-any.whl", b"flit wheel"),
}


def _tree(tmp_path: Path, *, hashes: dict[str, str] | None = None) -> Path:
    """A checkout with one pipeline step, one local package, pins and a hash list."""
    root = tmp_path / "checkout"
    (root / ".woodpecker").mkdir(parents=True)
    (root / ".ci").mkdir()
    (root / "scripts").mkdir()
    (root / "packages" / "p").mkdir(parents=True)
    (root / cache.PIPELINE).write_text(
        "steps:\n"
        "  - name: s\n"
        "    commands:\n"
        "      - echo hello\n"
        "      - pip install ruff~=0.15.0 -e packages/p -c .ci/constraints.txt\n"
        "      - pip install --no-deps syrupy==4.8.0 -c .ci/constraints.txt\n")
    (root / "scripts" / "build-source-grammars").write_text(
        "#!/bin/sh\npython3 -m pip wheel \"$pkg_dir\"\n")
    (root / "packages" / "p" / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["hatchling>=1.24"]\nbuild-backend = "hatchling.build"\n'
        '[project]\nname = "hypergumbo-p"\nversion = "1.0"\n'
        'dependencies = ["idna>=3", "hypergumbo-core>=1"]\n')
    (root / cache.CONSTRAINTS).write_text(
        "editables==0.6\nhatchling==1.33.0\nidna==3.11\nruff==0.15.3\nsyrupy==4.8.0\n")
    listed = hashes if hashes is not None else {name: _sha(body) for name, body in PYPI.values()}
    (root / cache.HASHES).write_text(
        "# header\n" + "".join(f"{listed[name]}  {name}\n" for name in sorted(listed)))
    return root


class FakePip:
    """Stands in for pip. ``pip download`` writes what was asked for into ``--dest``;
    ``pip install --dry-run``, the builder's proof that the cache is enough, is recorded
    with the settings it ran under.

    ``serve`` maps a requirement's name to the file PyPI would give. ``fail_on`` makes a
    download naming that requirement fail. ``during`` is called before each download, so a
    test can look at the destination while the build is under way. ``unresolved`` makes
    the proof of an install line holding that word fail, as pip does for a line the cache
    cannot satisfy.
    """

    def __init__(self, serve: dict[str, tuple[str, bytes]] | None = None,
                 fail_on: str | None = None, during: Any = None,
                 unresolved: str | None = None) -> None:
        self.serve = PYPI if serve is None else serve
        self.fail_on = fail_on
        self.during = during
        self.unresolved = unresolved
        self.calls: list[list[str]] = []
        self.proofs: list[tuple[list[str], dict[str, str]]] = []

    def __call__(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "install" in cmd:
            self.proofs.append((cmd, dict(kwargs.get("env") or {})))
            if self.unresolved is not None and self.unresolved in cmd:
                return subprocess.CompletedProcess(
                    cmd, 1, "", "ERROR: No matching distribution found for editables~=0.3\n")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        self.calls.append(cmd)
        if self.during is not None:
            self.during()
        dest = Path(cmd[cmd.index("--dest") + 1])
        wanted = cmd[cmd.index("-c") + 2:]
        for text in wanted:
            if text.startswith("-"):
                continue
            name = text.replace("_", "-")
            for sep in ("~=", "==", ">=", "<=", ">", "<", "["):
                name = name.split(sep)[0]
            if name == self.fail_on:
                return subprocess.CompletedProcess(cmd, 1, "", f"no distribution for {name}\n")
            if name in self.serve:
                filename, body = self.serve[name]
                (dest / filename).write_bytes(body)
        return subprocess.CompletedProcess(cmd, 0, "", "")


def _fetch(url: str) -> bytes:
    assert url == TOOLS["jq"].url
    return JQ


def _build(root: Path, dest: Path, **kwargs: Any) -> int:
    kwargs.setdefault("run", FakePip())
    kwargs.setdefault("fetch", _fetch)
    return cache.build(root, dest, tools=TOOLS, **kwargs)


# ── the key ─────────────────────────────────────────────────────────────────

def test_the_key_is_stable(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert cache.cache_key(root, TOOLS) == cache.cache_key(root, TOOLS)
    assert len(cache.cache_key(root, TOOLS)) == 64


def _edit(root: Path, rel: str, old: str, new: str) -> None:
    path = root / rel
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


@pytest.mark.parametrize(("rel", "old", "new"), [
    (cache.CONSTRAINTS, "ruff==0.15.3", "ruff==0.15.4"),
    (cache.HASHES, "# header", "# another header"),
    (cache.PIPELINE, "pip install ruff~=0.15.0", "pip install ruff~=0.15.0 click"),
    ("scripts/build-source-grammars", 'pip wheel "$pkg_dir"', 'pip wheel "$pkg_dir" --no-deps'),
    ("packages/p/pyproject.toml", '"idna>=3"', '"idna>=3", "click>=8"'),
    ("packages/p/pyproject.toml", '"hatchling>=1.24"', '"hatchling>=1.30"'),
    ("packages/p/pyproject.toml", 'version = "1.0"\n',
     'version = "1.0"\n[project.optional-dependencies]\ndev = ["pytest"]\n'),
])
def test_the_key_changes_with_what_decides_an_install(tmp_path: Path, rel: str, old: str,
                                                      new: str) -> None:
    root = _tree(tmp_path)
    before = cache.cache_key(root, TOOLS)
    _edit(root, rel, old, new)
    assert cache.cache_key(root, TOOLS) != before


@pytest.mark.parametrize(("rel", "old", "new"), [
    (cache.PIPELINE, "echo hello", "echo goodbye"),
    ("packages/p/pyproject.toml", 'version = "1.0"', 'version = "2.0"'),
    ("scripts/build-source-grammars", "#!/bin/sh", "#!/bin/sh\n# a comment"),
])
def test_the_key_does_not_change_with_anything_else(tmp_path: Path, rel: str, old: str,
                                                    new: str) -> None:
    root = _tree(tmp_path)
    before = cache.cache_key(root, TOOLS)
    _edit(root, rel, old, new)
    assert cache.cache_key(root, TOOLS) == before


def test_the_key_changes_with_a_tool(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    other = {"jq": cache.Tool("1.7", TOOLS["jq"].url, "0" * 64)}
    assert cache.cache_key(root, other) != cache.cache_key(root, TOOLS)


def test_pip_lines_are_the_lines_that_run_pip() -> None:
    text = ("  - pip install a\n  - echo pipeline\n  python3 -m pip wheel x\n"
            "  pip3 download y\n  # a pip cache purge\n")
    assert cache.pip_lines(text) == ["- pip install a", "python3 -m pip wheel x",
                                     "pip3 download y"]


# ── the builder ─────────────────────────────────────────────────────────────

def test_wanted_reads_the_install_lines_and_what_the_local_packages_declare(
        tmp_path: Path) -> None:
    want = cache.wanted(_tree(tmp_path))
    assert want.requirements == ["ruff~=0.15.0", "hatchling>=1.24", "editables~=0.3",
                                 "idna>=3"]
    assert want.exact == ["syrupy==4.8.0"]


def test_a_build_fills_the_cache_and_the_check_accepts_it(tmp_path: Path) -> None:
    root, dest = _tree(tmp_path), tmp_path / "ci-cache"
    pip = FakePip()
    assert _build(root, dest, run=pip) == 5
    assert sorted(p.name for p in (dest / "wheels").iterdir()) == sorted(
        PYPI[n][0] for n in ("ruff", "idna", "hatchling", "editables", "syrupy"))
    assert (dest / "bin" / "jq").read_bytes() == JQ
    assert os.access(dest / "bin" / "jq", os.X_OK)
    assert (dest / "KEY").read_text().strip() == cache.cache_key(root, TOOLS)
    assert cache.check(dest, root, TOOLS).verdict == "use"
    first, second = pip.calls
    assert first[first.index("-c") + 1] == str(root / cache.CONSTRAINTS)
    assert first[-4:] == ["ruff~=0.15.0", "hatchling>=1.24", "editables~=0.3", "idna>=3"]
    assert second[-2:] == ["--no-deps", "syrupy==4.8.0"]
    assert [p.name for p in tmp_path.iterdir() if "new-" in p.name] == []


def test_a_source_archives_build_requirements_are_downloaded_too(tmp_path: Path) -> None:
    root, dest = _tree(tmp_path), tmp_path / "ci-cache"
    _edit(root, "packages/p/pyproject.toml", '"idna>=3"', '"idna>=3", "proquint"')
    pip = FakePip()
    _build(root, dest, run=pip)
    assert pip.calls[-1][-1] == "flit_core>=3"
    assert (dest / "wheels" / "flit_core-3.12.0-py3-none-any.whl").is_file()
    assert (dest / "wheels" / "proquint-0.2.1.tar.gz").is_file()


def test_an_archive_with_no_build_table_gets_pips_default(tmp_path: Path) -> None:
    archive = tmp_path / "old-1.0.tar.gz"
    archive.write_bytes(_sdist("old-1.0", None))
    assert cache.sdist_build_requirements(archive) == ["setuptools>=40.8.0", "wheel"]
    zipped = tmp_path / "z-1.0.zip"
    with zipfile.ZipFile(zipped, "w") as bundle:
        bundle.writestr("z-1.0/pyproject.toml", '[build-system]\nrequires = ["flit_core"]\n')
    assert cache.sdist_build_requirements(zipped) == ["flit_core"]
    empty = tmp_path / "e-1.0.zip"
    with zipfile.ZipFile(empty, "w") as bundle:
        bundle.writestr("e-1.0/setup.py", "")
    assert cache.sdist_build_requirements(empty) == ["setuptools>=40.8.0", "wheel"]


def _old_cache(dest: Path) -> None:
    (dest / "wheels").mkdir(parents=True)
    (dest / "wheels" / "old.whl").write_bytes(b"old")
    (dest / "KEY").write_text("old key\n")


def test_the_cache_in_place_is_whole_while_a_build_is_under_way(tmp_path: Path) -> None:
    root, dest = _tree(tmp_path), tmp_path / "ci-cache"
    _old_cache(dest)
    seen: list[str] = []

    def during() -> None:
        seen.append((dest / "KEY").read_text())
        assert sorted(p.name for p in (dest / "wheels").iterdir()) == ["old.whl"]

    _build(root, dest, run=FakePip(during=during))
    assert seen == ["old key\n", "old key\n"]
    assert (dest / "KEY").read_text().strip() == cache.cache_key(root, TOOLS)


def test_the_replaced_cache_is_kept_until_the_next_build(tmp_path: Path) -> None:
    root, dest = _tree(tmp_path), tmp_path / "ci-cache"
    previous = tmp_path / "ci-cache.previous"
    _old_cache(dest)
    _build(root, dest)
    assert (previous / "KEY").read_text() == "old key\n"
    _build(root, dest)
    assert (previous / "KEY").read_text().strip() == cache.cache_key(root, TOOLS)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["checkout", "ci-cache",
                                                          "ci-cache.previous"]


def test_a_build_proves_each_install_line_resolves_from_the_fresh_cache_alone(
        tmp_path: Path) -> None:
    """The hash list cannot say a file is MISSING. hatchling asks for a package named
    editables only when it builds an editable install, and no resolution names it; a
    cache without it passed every hash check and failed every editable install."""
    root, dest = _tree(tmp_path), tmp_path / "ci-cache"
    _edit(root, cache.PIPELINE, "      - echo hello\n",
          "      - echo hello\n      - pip install ruff~=0.15.0 -e packages/p "
          "-c .ci/constraints.txt\n")
    pip = FakePip()
    _build(root, dest, run=pip)
    lines = [cmd[cmd.index("--quiet") + 1:] for cmd, _env in pip.proofs]
    assert lines == [["ruff~=0.15.0", "-e", "packages/p", "-c", ".ci/constraints.txt"],
                     ["--no-deps", "syrupy==4.8.0", "-c", ".ci/constraints.txt"]]
    for cmd, env in pip.proofs:
        assert cmd[1:6] == ["-m", "pip", "install", "--dry-run", "--ignore-installed"]
        assert env["PIP_NO_INDEX"] == "1"
        assert env["PIP_CONSTRAINT"] == str(root / cache.CONSTRAINTS)
        fresh = Path(env["PIP_FIND_LINKS"])
        assert fresh.name == "wheels" and ".ci-cache.new-" in fresh.parent.name


@pytest.mark.parametrize("case", ["pip fails", "a file not in the list", "a wrong hash",
                                  "a tool with another hash", "the tool download fails",
                                  "the cache is not enough"])
def test_a_failed_build_changes_nothing(tmp_path: Path, case: str) -> None:
    listed = {name: _sha(body) for name, body in PYPI.values()}
    kwargs: dict[str, Any] = {}
    if case == "pip fails":
        kwargs["run"] = FakePip(fail_on="syrupy")
    elif case == "a file not in the list":
        del listed[PYPI["idna"][0]]
    elif case == "a wrong hash":
        listed[PYPI["ruff"][0]] = "0" * 64
    elif case == "a tool with another hash":
        kwargs["fetch"] = lambda url: b"not jq"
    elif case == "the cache is not enough":
        kwargs["run"] = FakePip(unresolved="packages/p")
    else:
        def refuse(url: str) -> bytes:
            raise OSError("no route to host")
        kwargs["fetch"] = refuse
    root, dest = _tree(tmp_path, hashes=listed), tmp_path / "ci-cache"
    _old_cache(dest)
    with pytest.raises((cache.CacheError, OSError)) as caught:
        _build(root, dest, **kwargs)
    assert (dest / "KEY").read_text() == "old key\n"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["checkout", "ci-cache"]
    expected = {"pip fails": "no distribution for syrupy",
                "a file not in the list": f"wheels/{PYPI['idna'][0]}: not in the hash list",
                "a wrong hash": f"wheels/{PYPI['ruff'][0]}: sha256 is",
                "a tool with another hash": "bin/jq: sha256 of the download is",
                "the cache is not enough": "No matching distribution found for editables~=0.3",
                "the tool download fails": "no route to host"}[case]
    assert expected in str(caught.value)


def test_main_build_refuses_another_python(tmp_path: Path,
                                           capsys: pytest.CaptureFixture[str]) -> None:
    root = _tree(tmp_path)
    args = [str(tmp_path / "ci-cache"), "--root", str(root)]
    assert cache.main_build(args, run=FakePip(), fetch=_fetch, python=(3, 12)) == 2
    assert "run this inside that image" in capsys.readouterr().err
    assert not (tmp_path / "ci-cache").exists()


def test_main_build_reports_a_failure_and_a_success(tmp_path: Path,
                                                    monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    root = _tree(tmp_path)
    monkeypatch.setattr(cache, "TOOLS", TOOLS)
    args = [str(tmp_path / "ci-cache"), "--root", str(root)]
    assert cache.main_build(args, run=FakePip(fail_on="ruff"), fetch=_fetch,
                            python=cache.CACHE_PYTHON) == 1
    assert "pip download failed" in capsys.readouterr().err
    assert cache.main_build(args, run=FakePip(), fetch=_fetch, python=cache.CACHE_PYTHON) == 0
    assert "5 files, key " in capsys.readouterr().out


# ── the check ───────────────────────────────────────────────────────────────

def _built(tmp_path: Path) -> tuple[Path, Path]:
    root, dest = _tree(tmp_path), tmp_path / "ci-cache"
    _build(root, dest)
    return root, dest


def test_no_cache_is_absent(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    assert cache.check(tmp_path / "nothing", root, TOOLS).verdict == "absent"
    (tmp_path / "empty").mkdir()
    result = cache.check(tmp_path / "empty", root, TOOLS)
    assert result.verdict == "absent"
    assert "install from PyPI" in result.lines[0]


@pytest.mark.parametrize(("rel", "old", "new"), [
    (cache.CONSTRAINTS, "ruff==0.15.3", "ruff==0.15.4"),
    (cache.PIPELINE, "pip install ruff~=0.15.0", "pip install ruff~=0.15.0 click"),
    ("packages/p/pyproject.toml", '"idna>=3"', '"idna>=3", "click>=8"'),
])
def test_a_cache_built_for_something_else_is_not_used(tmp_path: Path, rel: str, old: str,
                                                     new: str) -> None:
    """A pull request that adds a dependency installs from PyPI; it does not fail with pip
    told to look nowhere."""
    root, dest = _built(tmp_path)
    _edit(root, rel, old, new)
    result = cache.check(dest, root, TOOLS)
    assert result.verdict == "other"
    assert "built for other pins or install lines" in result.lines[0]


@pytest.mark.parametrize("case", ["a changed file", "a file not in the list", "a symlink",
                                  "a directory", "a missing tool", "a changed tool",
                                  "something else in the cache"])
def test_a_cache_that_is_not_what_the_list_describes_is_bad(tmp_path: Path, case: str) -> None:
    root, dest = _built(tmp_path)
    wheel = dest / "wheels" / PYPI["ruff"][0]
    if case == "a changed file":
        wheel.write_bytes(b"something else")
        expected = f"wheels/{wheel.name}: sha256 is"
    elif case == "a file not in the list":
        (dest / "wheels" / "extra-1.0-py3-none-any.whl").write_bytes(b"x")
        expected = "wheels/extra-1.0-py3-none-any.whl: not in the hash list"
    elif case == "a symlink":
        wheel.unlink()
        wheel.symlink_to(dest / "wheels" / PYPI["idna"][0])
        expected = f"wheels/{wheel.name}: not a plain file"
    elif case == "a directory":
        (dest / "wheels" / "sub").mkdir()
        expected = "wheels/sub: not a plain file"
    elif case == "a missing tool":
        (dest / "bin" / "jq").unlink()
        expected = "bin/jq: missing"
    elif case == "a changed tool":
        (dest / "bin" / "jq").write_bytes(b"not jq")
        expected = "bin/jq: sha256 is"
    else:
        (dest / "notes.txt").write_text("hello")
        expected = "notes.txt: not part of a cache"
    result = cache.check(dest, root, TOOLS)
    assert result.verdict == "bad"
    assert any(expected in line for line in result.lines), result.lines


def test_the_check_step_leaves_its_verdict_for_the_steps(tmp_path: Path,
                                                        monkeypatch: pytest.MonkeyPatch,
                                                        capsys: pytest.CaptureFixture[str]
                                                        ) -> None:
    root, dest = _built(tmp_path)
    monkeypatch.setattr(cache, "TOOLS", TOOLS)
    verdict = root / cache.VERDICT
    assert cache.main_check(["--root", str(root), "--cache", str(dest)]) == 0
    assert verdict.read_text() == f"use {dest}\n"
    assert "5 files checked" in capsys.readouterr().out
    assert cache.main_check(["--root", str(root), "--cache", str(tmp_path / "nothing")]) == 0
    assert verdict.read_text() == "pypi\n"
    _edit(root, cache.CONSTRAINTS, "ruff==0.15.3", "ruff==0.15.4")
    assert cache.main_check(["--root", str(root), "--cache", str(dest)]) == 0
    assert verdict.read_text() == "pypi\n"


def test_a_bad_cache_fails_the_step_and_leaves_no_verdict(tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str]
                                                         ) -> None:
    root, dest = _built(tmp_path)
    monkeypatch.setattr(cache, "TOOLS", TOOLS)
    (dest / "wheels" / PYPI["ruff"][0]).write_bytes(b"something else")
    assert cache.main_check(["--root", str(root), "--cache", str(dest)]) == 1
    assert not (root / cache.VERDICT).exists()
    assert "is not what the hash list describes" in capsys.readouterr().out


def test_the_cache_directory_comes_from_the_environment(tmp_path: Path,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    root, dest = _built(tmp_path)
    monkeypatch.setattr(cache, "TOOLS", TOOLS)
    monkeypatch.setenv("HG_CI_CACHE", str(dest))
    monkeypatch.chdir(root)
    assert cache.main_check([]) == 0
    assert (root / cache.VERDICT).read_text() == f"use {dest}\n"


def test_key_option_prints_the_key(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _tree(tmp_path)
    assert cache.main_check(["--root", str(root), "--key"]) == 0
    assert capsys.readouterr().out.strip() == cache.cache_key(root)
    assert not (root / cache.VERDICT).exists()


def test_read_hashes_refuses_another_format(tmp_path: Path) -> None:
    path = tmp_path / "hashes.txt"
    path.write_text("# header\n\nabc  file\n")
    with pytest.raises(ValueError, match="not a '<sha256>  <file>' line"):
        cache.read_hashes(path)


# ── the step settings (scripts/ci-step-env, run under sh) ───────────────────

SH = shutil.which("dash") or shutil.which("sh") or "sh"


def _workspace(tmp_path: Path, verdict: str | None = None) -> Path:
    work = tmp_path / "work"
    (work / ".ci").mkdir(parents=True)
    (work / ".ci" / "constraints.txt").write_text("")
    if verdict is not None:
        (work / ".ci-run").mkdir()
        (work / ".ci-run" / "cache-verdict").write_text(verdict)
    return work


def _sh(work: Path, script: str, env: dict[str, str] | None = None
        ) -> subprocess.CompletedProcess[str]:
    full = {"PATH": os.environ["PATH"], **(env or {})}
    return subprocess.run([SH, "-e", "-c", f'. "{STEP_ENV}"\n{script}'], cwd=work, env=full,
                          capture_output=True, text=True, timeout=60)


_SHOW = ('echo "constraint=[${PIP_CONSTRAINT:-}] index=[${PIP_NO_INDEX:-}] '
         'links=[${PIP_FIND_LINKS:-}] path=[$PATH]"')


def test_with_no_verdict_only_the_pins_are_set(tmp_path: Path) -> None:
    work = _workspace(tmp_path)
    done = _sh(work, _SHOW)
    assert done.returncode == 0, done.stderr
    assert f"constraint=[{work}/.ci/constraints.txt] index=[] links=[]" in done.stdout
    assert "installing from PyPI" in done.stdout


def test_a_use_verdict_points_pip_at_the_cache_and_at_nothing_else(tmp_path: Path) -> None:
    mount = tmp_path / "mount"
    (mount / "wheels").mkdir(parents=True)
    work = _workspace(tmp_path, f"use {mount}\n")
    done = _sh(work, _SHOW)
    assert done.returncode == 0, done.stderr
    assert f"index=[1] links=[{mount}/wheels] path=[{mount}/bin:" in done.stdout
    assert f"installing from the package cache at {mount}" in done.stdout


@pytest.mark.parametrize("verdict", ["pypi\n", "use /nowhere/at/all\n", "", "bad\n"])
def test_any_other_verdict_installs_from_pypi(tmp_path: Path, verdict: str) -> None:
    done = _sh(_workspace(tmp_path, verdict), _SHOW)
    assert done.returncode == 0, done.stderr
    assert "index=[] links=[]" in done.stdout


def test_a_step_that_needs_the_network_goes_on_unless_told_there_is_none(
        tmp_path: Path) -> None:
    work = _workspace(tmp_path)
    script = 'ci_needs_network audit skipped "it looks things up" || exit 0\necho WENT-ON'
    done = _sh(work, script)
    assert "WENT-ON" in done.stdout
    assert not (work / ".ci-run" / "outcomes").exists()
    done = _sh(work, script, env={"HG_CI_NETWORK": "none"})
    assert done.returncode == 0
    assert "WENT-ON" not in done.stdout
    assert "audit: skipped, no network (it looks things up)" in done.stdout
    assert (work / ".ci-run" / "outcomes" / "audit").read_text() == (
        "skipped: it looks things up\n")


def test_any_other_value_of_the_variable_is_not_no_network(tmp_path: Path) -> None:
    done = _sh(_workspace(tmp_path), "ci_needs_network audit skipped why || exit 0\necho ON",
               env={"HG_CI_NETWORK": "down"})
    assert "ON" in done.stdout


def test_jq_from_the_cache_needs_no_apt(tmp_path: Path) -> None:
    mount = tmp_path / "mount"
    (mount / "wheels").mkdir(parents=True)
    (mount / "bin").mkdir()
    jq = mount / "bin" / "jq"
    jq.write_text("#!/bin/sh\necho cached-jq\n")
    jq.chmod(0o755)
    fakes = tmp_path / "fakes"
    fakes.mkdir()
    apt = fakes / "apt-get"
    apt.write_text("#!/bin/sh\necho APT-WAS-CALLED\nexit 1\n")
    apt.chmod(0o755)
    work = _workspace(tmp_path, f"use {mount}\n")
    done = _sh(work, "ci_need_jq\njq", env={"PATH": f"{fakes}:/usr/bin:/bin"})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "cached-jq" in done.stdout
    assert "APT-WAS-CALLED" not in done.stdout


def test_without_jq_apt_installs_it(tmp_path: Path) -> None:
    fakes = tmp_path / "fakes"
    fakes.mkdir()
    for tool in ("sh", "dash", "cat", "mkdir", "printf", "echo"):
        found = shutil.which(tool)
        if found:
            (fakes / tool).symlink_to(found)
    apt = fakes / "apt-get"
    apt.write_text('#!/bin/sh\necho "apt-get $*"\n')
    apt.chmod(0o755)
    done = _sh(_workspace(tmp_path), "ci_need_jq", env={"PATH": str(fakes)})
    assert done.returncode == 0, done.stdout + done.stderr
    assert "apt-get update" in done.stdout
    assert "apt-get install -y jq" in done.stdout


def test_the_pip_settings_can_be_taken_off_before_tests_run(tmp_path: Path) -> None:
    mount = tmp_path / "mount"
    (mount / "wheels").mkdir(parents=True)
    done = _sh(_workspace(tmp_path, f"use {mount}\n"), f"ci_pip_env_off\n{_SHOW}")
    assert "constraint=[] index=[] links=[]" in done.stdout


# ── the pipeline file and the live tree ─────────────────────────────────────

def _steps() -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = yaml.safe_load(
        (REPO_ROOT / cache.PIPELINE).read_text(encoding="utf-8"))["steps"]
    return steps


def _script(step: dict[str, Any]) -> str:
    return "\n".join(step.get("commands") or [])


def test_the_check_is_the_first_step_and_needs_nothing_installed() -> None:
    first = _steps()[0]
    assert first["name"] == "cache-check"
    assert first.get("depends_on") == []
    assert "when" not in first
    assert first["commands"] == ["python3 scripts/ci-cache-check"]
    tree = ast.parse((LIB / "ci_cache.py").read_text(encoding="utf-8"))
    top = {alias.name.split(".")[0] for node in tree.body if isinstance(node, ast.Import)
           for alias in node.names}
    top |= {node.module.split(".")[0] for node in tree.body
            if isinstance(node, ast.ImportFrom) and node.module}
    assert top <= set(sys.stdlib_module_names), top - set(sys.stdlib_module_names)


def test_every_step_that_installs_reads_the_settings_first_and_waits_for_the_check() -> None:
    installing = [s for s in _steps() if cache.pip_lines(_script(s)) or "ci_need_jq" in _script(s)
                  or "build-source-grammars" in _script(s)]
    assert len(installing) >= 12
    for step in installing:
        assert step["commands"][0] == ". scripts/ci-step-env", step["name"]
        assert "cache-check" in step["depends_on"], step["name"]


def test_no_step_installs_with_apt_itself() -> None:
    assert [s["name"] for s in _steps() if "apt-get" in _script(s)] == []


@pytest.mark.parametrize(("name", "word", "command"), [
    ("audit", "skipped", "pip-audit --skip-editable"),
    ("verdict-transport-probe", "blocked", "scripts/publish-scheduled-verdict probe"),
])
def test_the_two_steps_that_need_the_network_end_early_when_told_there_is_none(
        name: str, word: str, command: str) -> None:
    step = next(s for s in _steps() if s["name"] == name)
    assert step["commands"][0] == ". scripts/ci-step-env"
    guard = step["commands"][1]
    assert guard.startswith(f"ci_needs_network {name} {word} ")
    assert guard.endswith("|| exit 0")
    assert command in _script(step).split(guard)[1]


@pytest.mark.parametrize("name", ["pytest", "forge-arms"])
def test_the_steps_that_run_tests_take_the_pip_settings_off_first(name: str) -> None:
    script = _script(next(s for s in _steps() if s["name"] == name))
    off = script.index("ci_pip_env_off")
    assert max(script.rfind(line) for line in cache.pip_lines(script)) < off
    assert script.rfind("build-source-grammars") < off
    assert off < script.index("pytest ", off)


def test_what_the_live_pipeline_wants_is_pinned() -> None:
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    import ci_constraints as cc

    want = cache.wanted(REPO_ROOT)
    pins = cc.read_pins(REPO_ROOT / cache.CONSTRAINTS)
    names = {canonicalize_name(Requirement(text).name) for text in want.requirements}
    assert {"hatchling", "editables"} <= names
    assert not [n for n in names if n.startswith(cc.OWN_PREFIX)]
    assert sorted(names - set(pins)) == []
    assert want.exact == sorted(want.exact) and all("==" in text for text in want.exact)


def test_the_tools_are_named_by_a_full_hash_and_an_https_address() -> None:
    for tool in cache.TOOLS.values():
        assert len(tool.sha256) == 64 and set(tool.sha256) <= set("0123456789abcdef")
        assert tool.url.startswith("https://github.com/")
