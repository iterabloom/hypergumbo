# SPDX-License-Identifier: AGPL-3.0-or-later
"""The package cache of the per-PR pipeline: its key, its check and its builder.

WHAT IT IS. A directory a CI machine mounts read-only into every step container at
``/ci-cache``::

    /ci-cache/KEY            what the cache was built for (:func:`cache_key`)
    /ci-cache/wheels/        the files PyPI publishes for what the pipeline installs
    /ci-cache/bin/jq         the tools the steps would otherwise install with apt

With it mounted, the steps of ``.woodpecker/woodpecker.yml`` install from ``wheels/``
alone (``PIP_NO_INDEX=1 PIP_FIND_LINKS=/ci-cache/wheels``, set by ``scripts/ci-step-env``),
so a run needs nothing from the internet. A machine without the mount installs from PyPI.
The mount decides, not whether the network is up: a machine that has the cache uses it on
every run, so there is no install path that only an outage exercises.

WHO MOUNTS IT. The machine, never the pipeline file: a Woodpecker agent with
``WOODPECKER_BACKEND_DOCKER_VOLUMES=<dir>:/ci-cache:ro``, or ``woodpecker exec`` with
``--backend-docker-volumes``. A ``volumes:`` entry in the pipeline file would need the
repository marked trusted on the server, and would let a pipeline file name host paths.

THE KEY (:func:`cache_key`). A cache is right for a checkout when everything that decides
what the steps install is the same as when it was built: the pins, the hash list, the
pipeline's own ``pip`` lines, what each local package declares it depends on, and the
tools' versions. The key is a hash over exactly those. A pull request that adds a
dependency changes one of them even when it forgets to refresh the pins, so its run finds
a cache built for something else and installs from PyPI; it does not fail with pip told
to look nowhere. It is computed with the standard library alone, because the step that
computes it runs before anything is installed.

THE CHECK (:func:`check`, the pipeline's ``cache-check`` step, once in each run). It
compares the key, then hashes every file in the cache against ``.ci/wheel-hashes.txt``,
which ``scripts/refresh-ci-constraints`` writes from the digests PyPI publishes and which
is reviewed in the pull request that changes the pins. A file that is not listed, or whose
hash differs, fails the run. The verdict is left in ``.ci-run/cache-verdict`` for the
steps: ``use <dir>`` or ``pypi``. pip cannot do this checking itself: a hash in any
requirements or constraints file switches it to require-hashes mode, which refuses the
editable installs the pipeline is made of.

THE BUILDER (:func:`build`, ``scripts/build-ci-cache``). It runs inside the steps' image,
because ``pip download`` fetches for the Python that runs it. It downloads what the
pipeline's install lines ask for, under the pins: PyPI's files as they are, a wheel where
there is one and the source archive where there is not. A source archive is built by pip
on each run, as it is when installing from PyPI, so the builder also downloads what each
archive needs to build. Nothing is built into a wheel here: a wheel built on one machine
has a hash no other record can confirm. Every downloaded file must then be in the hash
list with the hash it has, which is what catches a bad download: the list was made on
another machine and reviewed. The list cannot say a file is MISSING, so the builder then
proves the cache is enough: every install line of the pipeline must resolve from it with
no index (:func:`prove`). That is what finds a package only a build backend asks for.
The cache is filled in a fresh directory beside the destination and moved into place
only when it has passed both checks, and the one it replaces is kept as
``<dir>.previous`` until the next build, so a step that is running keeps the files it
started with and no run sees half a cache.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - 3.10 has no tomllib; pytest brings tomli there
    import tomli as tomllib

REPO_ROOT = Path(__file__).resolve().parents[2]
CONSTRAINTS = ".ci/constraints.txt"
HASHES = ".ci/wheel-hashes.txt"
PIPELINE = ".woodpecker/woodpecker.yml"
#: Scripts the pipeline's steps run that install with pip themselves.
PIP_SCRIPTS = ("scripts/build-source-grammars",)
#: Where a machine mounts the cache in a step container. ``HG_CI_CACHE`` names another
#: directory (the tests' own).
MOUNT = "/ci-cache"
#: The check's verdict, in the workspace every step of a run shares.
VERDICT = ".ci-run/cache-verdict"
#: The image the cache is built in and for.
CACHE_PYTHON = (3, 11)
#: Rounds of "download what the new source archives need to build" before giving up.
MAX_ROUNDS = 5

_PIP_LINE = re.compile(r"\bpip3?\s+(install|wheel|download)\b")
_SDIST_SUFFIXES = (".tar.gz", ".zip")

Runner = Callable[..., "subprocess.CompletedProcess[str]"]
Fetcher = Callable[[str], bytes]


@dataclass(frozen=True)
class Tool:
    """A program the steps need that is not a Python package: one file, one hash."""

    version: str
    url: str
    sha256: str


#: jq, which the hook tests and the script tests call. The version Debian bookworm's apt
#: installs, so a step gets the same jq from the cache as from ``apt-get``; the hash is
#: the one jq's repository publishes (``sig/v1.6/sha256sum.txt``).
TOOLS: dict[str, Tool] = {
    "jq": Tool(
        version="1.6",
        url="https://github.com/jqlang/jq/releases/download/jq-1.6/jq-linux64",
        sha256="af986793a515d500ab2d35f8d2aecd656e764504b789b66d7e1a0b727a124c44",
    ),
}


class CacheError(RuntimeError):
    """The cache could not be built, and the one in place was left as it was."""


# ── the key ─────────────────────────────────────────────────────────────────

def pip_lines(text: str) -> list[str]:
    """Every line of a script or pipeline file that runs pip, stripped."""
    return [line.strip() for line in text.splitlines() if _PIP_LINE.search(line)]


def declared_dependencies(pyproject: str) -> dict[str, Any]:
    """What a ``pyproject.toml`` says the package needs: to run, as extras, and to build."""
    data = tomllib.loads(pyproject)
    project = data.get("project", {})
    return {
        "dependencies": project.get("dependencies", []),
        "optional-dependencies": project.get("optional-dependencies", {}),
        "build-requires": data.get("build-system", {}).get("requires", []),
    }


def key_inputs(root: Path, tools: dict[str, Tool] | None = None) -> dict[str, Any]:
    """Everything that decides what the pipeline's steps install, as one JSON-able value."""
    tools = TOOLS if tools is None else tools
    return {
        "files": {rel: hashlib.sha256((root / rel).read_bytes()).hexdigest()
                  for rel in (CONSTRAINTS, HASHES)},
        "pip-lines": {rel: pip_lines((root / rel).read_text(encoding="utf-8"))
                      for rel in (PIPELINE, *PIP_SCRIPTS)},
        "packages": {path.parent.name: declared_dependencies(path.read_text(encoding="utf-8"))
                     for path in sorted(root.glob("packages/*/pyproject.toml"))},
        "tools": {name: [tool.version, tool.sha256] for name, tool in sorted(tools.items())},
        "python": list(CACHE_PYTHON),
    }


def cache_key(root: Path, tools: dict[str, Tool] | None = None) -> str:
    text = json.dumps(key_inputs(root, tools), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ── the check ───────────────────────────────────────────────────────────────

def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_hashes(path: Path) -> dict[str, str]:
    """``{filename: sha256}`` from the hash list (``sha256sum``'s format)."""
    files = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        digest, _, filename = line.partition("  ")
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or not filename:
            raise ValueError(f"{path}: not a '<sha256>  <file>' line: {line!r}")
        files[filename] = digest
    return files


def file_problems(directory: Path, expected: dict[str, str]) -> list[str]:
    """What is wrong with ``directory`` against ``{filename: sha256}``: one line each.

    A file that is not expected is a problem, as is one whose hash differs, and anything
    that is not a plain file. A file that is expected and absent is not: the list covers
    every pin, and a cache holds what the pipeline installs.
    """
    problems = []
    for path in sorted(directory.iterdir()):
        if path.is_symlink() or not path.is_file():
            problems.append(f"{path.name}: not a plain file")
        elif path.name not in expected:
            problems.append(f"{path.name}: not in the hash list")
        else:
            actual = sha256_of(path)
            if actual != expected[path.name]:
                problems.append(f"{path.name}: sha256 is {actual}, "
                                f"the hash list says {expected[path.name]}")
    return problems


@dataclass(frozen=True)
class Check:
    """``verdict`` is ``absent``, ``other``, ``use`` or ``bad``; ``lines`` say why."""

    verdict: str
    lines: list[str] = field(default_factory=list)


def check(cache: Path, root: Path, tools: dict[str, Tool] | None = None) -> Check:
    """Is the cache at ``cache`` there, built for this checkout, and what it should be?"""
    tools = TOOLS if tools is None else tools
    key_file = cache / "KEY"
    if not key_file.is_file():
        return Check("absent", [f"no cache is mounted at {cache}: the steps install from PyPI"])
    built_for, wanted = key_file.read_text(encoding="utf-8").strip(), cache_key(root, tools)
    if built_for != wanted:
        return Check("other", [
            f"the cache at {cache} was built for other pins or install lines "
            f"(its key {built_for[:12]}, this checkout's {wanted[:12]}): "
            "the steps install from PyPI"])
    problems = [f"wheels/{p}" for p in file_problems(cache / "wheels",
                                                     read_hashes(root / HASHES))]
    problems += [f"bin/{p}" for p in file_problems(
        cache / "bin", {name: tool.sha256 for name, tool in tools.items()})]
    problems += [f"bin/{name}: missing" for name in sorted(tools)
                 if not (cache / "bin" / name).is_file()]
    extra = sorted(p.name for p in cache.iterdir() if p.name not in ("KEY", "wheels", "bin"))
    problems += [f"{name}: not part of a cache" for name in extra]
    if problems:
        return Check("bad", [f"the cache at {cache} is not what the hash list describes:",
                             *(f"  {p}" for p in problems)])
    count = sum(1 for _ in (cache / "wheels").iterdir())
    return Check("use", [f"the cache at {cache} matches this checkout (key {wanted[:12]}): "
                         f"{count} files checked against {HASHES}"])


def main_check(argv: list[str] | None = None) -> int:
    """The ``cache-check`` step: print the verdict, leave it for the steps, fail on ``bad``."""
    parser = argparse.ArgumentParser(description="Check the mounted package cache.")
    parser.add_argument("--root", type=Path, default=Path.cwd(),
                        help="the checkout (default: the current directory)")
    parser.add_argument("--cache", type=Path,
                        default=Path(os.environ.get("HG_CI_CACHE", MOUNT)),
                        help=f"the cache directory (default: $HG_CI_CACHE, else {MOUNT})")
    parser.add_argument("--key", action="store_true",
                        help="print this checkout's cache key and do nothing else")
    args = parser.parse_args(argv)
    if args.key:
        print(cache_key(args.root))
        return 0
    result = check(args.cache, args.root)
    for line in result.lines:
        print(f"cache-check: {line}")
    if result.verdict == "bad":
        return 1
    verdict = args.root / VERDICT
    verdict.parent.mkdir(parents=True, exist_ok=True)
    verdict.write_text(f"use {args.cache}\n" if result.verdict == "use" else "pypi\n",
                       encoding="utf-8")
    return 0


# ── the builder ─────────────────────────────────────────────────────────────

def fetch_url(url: str) -> bytes:  # pragma: no cover - the one place that opens a socket
    """GET a tool's file. Only an https address is asked for."""
    if not url.startswith("https://"):
        raise ValueError(f"not an https address: {url}")
    with urllib.request.urlopen(url, timeout=300) as response:  # noqa: S310  # nosec B310
        body: bytes = response.read()
    return body


@dataclass(frozen=True)
class Wanted:
    """What to download: requirements pip resolves, and ``--no-deps`` exact pins."""

    requirements: list[str]
    exact: list[str]


def wanted(root: Path) -> Wanted:
    """What the pipeline's install lines put in an environment, the local packages aside.

    The named requirements, the extras and the declared dependencies of every package
    installed editable, and the build requirements of those packages. Read with the
    constraints generator's own parser, so the cache and the pins come from one reading
    of the install lines.
    """
    import ci_constraints as cc
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    installs = cc.installs_in(root, PIPELINE)
    request = cc.build_request(installs, cc.build_requirements(root, installs))
    found = list(request.requirements)
    for install in installs:
        found.extend(cc.extra_requirements(root, install))
        for editable in install.editables:
            pyproject = root / cc.package_dir(editable) / "pyproject.toml"
            found.extend(declared_dependencies(
                pyproject.read_text(encoding="utf-8"))["dependencies"])
    theirs = [text for text in dict.fromkeys(found)
              if not canonicalize_name(Requirement(text).name).startswith(cc.OWN_PREFIX)]
    return Wanted(theirs, [f"{name}=={version}" for name, version in
                           sorted(request.exact.items())])


def sdist_build_requirements(archive: Path) -> list[str]:
    """The ``[build-system].requires`` of a source archive; pip's default when it has none."""
    text = None
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as bundle:
            names = [n for n in bundle.namelist() if n.count("/") == 1
                     and n.endswith("/pyproject.toml")]
            if names:
                text = bundle.read(names[0]).decode("utf-8")
    else:
        with tarfile.open(archive) as bundle:
            for member in bundle:
                if member.name.count("/") == 1 and member.name.endswith("/pyproject.toml"):
                    handle = bundle.extractfile(member)
                    text = handle.read().decode("utf-8") if handle else None
                    break
    requires = tomllib.loads(text).get("build-system", {}).get("requires") if text else None
    return list(requires) if requires is not None else ["setuptools>=40.8.0", "wheel"]


def _download(args: list[str], wheels: Path, root: Path, run: Runner) -> None:
    cmd = [sys.executable, "-m", "pip", "download", "--isolated", "--quiet",
           "--dest", str(wheels), "-c", str(root / CONSTRAINTS), *args]
    done = run(cmd, cwd=root, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise CacheError("pip download failed:\n" + "\n".join(done.stderr.splitlines()[-20:]))


def _sdists(wheels: Path) -> list[Path]:
    return sorted(p for p in wheels.iterdir() if p.name.endswith(_SDIST_SUFFIXES))


def fill(new: Path, root: Path, *, run: Runner, fetch: Fetcher,
         tools: dict[str, Tool]) -> list[str]:
    """Fill the fresh directory ``new``; the problems found, empty when it is complete."""
    wheels, bindir = new / "wheels", new / "bin"
    wheels.mkdir(parents=True)
    bindir.mkdir()
    want = wanted(root)
    _download(want.requirements, wheels, root, run)
    if want.exact:
        _download(["--no-deps", *want.exact], wheels, root, run)
    seen: set[Path] = set()
    asked: set[str] = set(want.requirements)
    for _ in range(MAX_ROUNDS):
        fresh = [p for p in _sdists(wheels) if p not in seen]
        seen.update(fresh)
        needs = [r for p in fresh for r in sdist_build_requirements(p) if r not in asked]
        if not needs:
            break
        asked.update(needs)
        _download(list(dict.fromkeys(needs)), wheels, root, run)
    else:
        raise CacheError(f"the source archives' build requirements did not settle in "
                         f"{MAX_ROUNDS} rounds")
    problems = [f"wheels/{p}" for p in file_problems(wheels, read_hashes(root / HASHES))]
    for name, tool in sorted(tools.items()):
        body = fetch(tool.url)
        actual = hashlib.sha256(body).hexdigest()
        if actual != tool.sha256:
            problems.append(f"bin/{name}: sha256 of the download is {actual}, "
                            f"expected {tool.sha256}")
            continue
        target = bindir / name
        target.write_bytes(body)
        target.chmod(0o755)
    return problems


def prove(new: Path, root: Path, run: Runner) -> None:
    """Show the fresh cache is ENOUGH: each install line of the pipeline resolves from it.

    The hash list says every file in the cache is the right file. It cannot say a file is
    missing. So each distinct install line is given to ``pip install --dry-run
    --ignore-installed`` with no index and the fresh cache as the one place to look, under
    the settings ``scripts/ci-step-env`` gives a step. A dry-run installs nothing, and
    still prepares every package's metadata; for a package installed editable that means
    installing its build backend, and whatever the backend then asks for, into an
    isolated environment. Those are the files no resolution names. ``--ignore-installed``
    keeps what the builder's own environment holds from standing in for a file the cache
    lacks. A line that does not resolve stops the build, with pip's own words.

    Not proven here: the ``pip wheel`` lines of ``scripts/build-source-grammars``, whose
    package directories exist only while that script runs.
    """
    import ci_constraints as cc

    env = {**os.environ, "PIP_NO_INDEX": "1", "PIP_FIND_LINKS": str(new / "wheels"),
           "PIP_CONSTRAINT": str(root / CONSTRAINTS)}
    seen: set[tuple[str, ...]] = set()
    for install in cc.installs_in(root, PIPELINE):
        if install.args in seen:
            continue
        seen.add(install.args)
        cmd = [sys.executable, "-m", "pip", "install", "--dry-run", "--ignore-installed",
               "--quiet", *install.args]
        done = run(cmd, cwd=root, env=env, capture_output=True, text=True, check=False)
        if done.returncode != 0:
            raise CacheError(
                f"the cache is not enough for {install.where}: with no index, "
                f"pip install {' '.join(install.args)} does not resolve from it:\n"
                + "\n".join(done.stderr.splitlines()[-40:]))


def build(root: Path, dest: Path, *, run: Runner = subprocess.run,
          fetch: Fetcher | None = None, tools: dict[str, Tool] | None = None) -> int:
    """Build the cache for ``root`` and put it at ``dest``; the number of files it holds.

    ``dest`` is replaced only by a cache that is complete, whose every file the hash
    list describes, and from which every install line of the pipeline resolves with no
    index (:func:`prove`). On any failure it is left exactly as it was, and the fresh
    directory is removed.
    """
    tools = TOOLS if tools is None else tools
    dest = dest.resolve()
    new = dest.with_name(f".{dest.name}.new-{os.getpid()}")
    previous = dest.with_name(f"{dest.name}.previous")
    shutil.rmtree(new, ignore_errors=True)
    try:
        problems = fill(new, root, run=run, fetch=fetch or fetch_url, tools=tools)
        if problems:
            raise CacheError(
                "the downloads are not what the hash list describes; nothing was changed:\n"
                + "\n".join(f"  {p}" for p in problems)
                + f"\nA file that is not in the list belongs to no pin: pin it "
                f"(scripts/refresh-ci-constraints writes {HASHES}).")
        prove(new, root, run)
        (new / "KEY").write_text(cache_key(root, tools) + "\n", encoding="utf-8")
        count = sum(1 for _ in (new / "wheels").iterdir())
        if dest.exists():
            shutil.rmtree(previous, ignore_errors=True)
            os.rename(dest, previous)
        os.rename(new, dest)
    finally:
        shutil.rmtree(new, ignore_errors=True)
    return count


def main_build(argv: list[str] | None = None, *, run: Runner = subprocess.run,
               fetch: Fetcher | None = None,
               python: Iterable[int] = sys.version_info[:2]) -> int:
    parser = argparse.ArgumentParser(
        description="Build the per-PR pipeline's package cache (run it inside "
                    "python:3.11-bookworm, with the internet up).")
    parser.add_argument("dest", type=Path, help="the cache directory to build or replace")
    parser.add_argument("--root", type=Path, default=REPO_ROOT,
                        help="the checkout to build for (default: this one)")
    args = parser.parse_args(argv)
    if tuple(python) != CACHE_PYTHON:
        print(f"build-ci-cache: this is Python {'.'.join(map(str, python))}; the cache is "
              f"for the steps' image, Python {'.'.join(map(str, CACHE_PYTHON))}. pip "
              "downloads for the Python that runs it, so run this inside that image.",
              file=sys.stderr)
        return 2
    try:
        count = build(args.root, args.dest, run=run, fetch=fetch)
    except (CacheError, ValueError, OSError) as error:
        print(f"build-ci-cache: {error}", file=sys.stderr)
        return 1
    print(f"built {args.dest}: {count} files, key {cache_key(args.root)[:12]}")
    return 0
