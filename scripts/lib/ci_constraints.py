# SPDX-License-Identifier: AGPL-3.0-or-later
"""One set of package versions for CI and the local dev install: ``.ci/constraints.txt``.

WHAT IT IS. A pip constraints file: one ``name==version`` line for every package, direct
or transitive, that the pinned installs can put in an environment. Every ``pip install``
in the pinned pipelines (:data:`PINNED_PIPELINES`) and in ``scripts/dev-install`` passes
``-c .ci/constraints.txt``, so a package gets the same version in the lint step, the
pytest step, the scheduled full-suite and a developer's venv. A constraint only limits a
package that something else asks for; it installs nothing by itself, so one file serves
steps that install very different sets.

WHY. Without it each install resolved on its own against PyPI on the day it ran, and the
packages' own ``~=`` ranges (right for people installing hypergumbo) let every patch
release in. One tree had three ruff versions (0.15.0 locally, the newest 0.15.x in lint,
0.17.7 in the pytest step, which named ruff bare) and two pytest majors (9.0.3 locally,
8.4.2 in CI). A rule passed the local ruff and failed CI's; a red run could mean an
upstream release rather than the change under test. Pinned, an upgrade is a change of its
own: a refresh, reviewed and tested in a pull request.

WHAT STAYS UNPINNED, on purpose (:data:`UNPINNED_PIPELINES`):

* the nightly matrix (Python 3.10-3.13). It is the early warning: it installs what a user
  installing hypergumbo today would get, so an upstream release that breaks hypergumbo
  turns the nightly red while pull requests stay green and keep merging;
* the scip-java pipeline. It installs into its image's own Python (3.14), building some
  packages from source there; pip can only resolve for another Python version from
  prebuilt wheels, so pins for 3.14 cannot be checked from a developer's machine.

HOW THE FILE IS MADE (:func:`refresh`, run by ``scripts/refresh-ci-constraints``). The
install lines themselves are the list of what to pin, so there is no second list to keep
in step: every pinned install is parsed (:func:`pip_installs`, :class:`Install`), and the
union of what they name, together with every local package and extra they install
editable, is resolved in ONE pip dry run (``--dry-run --report``). Resolving the union at
once is what makes the pins mutually consistent: two steps that install overlapping sets
get versions that also work together. A plain refresh resolves freely and so takes every
newer release; ``--keep`` holds the pins the file already has and adds only what a changed
install line or dependency needs, so that change and an upgrade can be reviewed apart.

The dry run resolves for the Python that runs the script. It cannot resolve for another:
pip does that only from prebuilt wheels, and some dependencies (``tree-sitter-cmake``)
publish source only. So two steps cover the Pythons that read the file
(:data:`CHECKED_PYTHONS`: CI's 3.11, and 3.12 for one full-suite step and the local
venvs), and the file is written only after both:

* every pin is looked up for each of them with ``--no-deps --python-version``, which pip
  allows with source packages, as ``name<=pinned`` (:func:`newest_available`). Where a
  Python's newest version is older than the pin (a release that requires a newer Python:
  resolving on 3.12 picked ``networkx==3.7``, which requires 3.12), that older version
  becomes a ceiling and the union is resolved again under it, until no pin is lowered.
  The pins are then installable on every checked Python by construction;
* a dependency that only another Python needs (declared behind a ``python_version``
  marker, such as ``typing-extensions; python_version < "3.12"``) is not in a resolution
  made on 3.12, so it would float unpinned on 3.11. Every resolved package's declared
  requirements are read from the report and their markers evaluated for each checked
  Python; one that applies and is not pinned stops the refresh
  (:func:`unpinned_marker_deps`). Running the script under that Python resolves it.

``--no-deps`` installs are the one exception to "resolve the union". They exist because a
package declares a dependency range that is wrong in practice: ``pytest-textual-snapshot``
1.1.0 requires ``syrupy==4.8.0``, which requires ``pytest<9``, and both work with pytest 9.
Resolved normally they drag pytest down a major. So they are installed with
``--no-deps`` at exact pins written on the install line, kept out of the resolution, and
copied into the file as written (:func:`exact_pin` refuses anything but ``==``). For the
same reason no package's ``dev`` extra may require them.

BUILD BACKENDS ARE PINNED TOO (:func:`build_requirements`). An editable install builds
the package in an isolated environment, and pip fetches that package's
``[build-system].requires`` (``hatchling``) for it from the index. A ``-c`` option on the
command line does not reach that environment; the ``PIP_CONSTRAINT`` variable does, because
pip passes its environment on. So each editable package's build requirements join the one
resolution, and the pipeline's steps set ``PIP_CONSTRAINT`` to this file
(``scripts/ci-step-env``).

THE FILES' HASHES ARE RECORDED TOO (``.ci/wheel-hashes.txt``, :func:`hash_lines`). A pin
names a version; the hash list names the files. For every pin it holds the SHA-256 PyPI
publishes for each file of that release that CI's Python can install (Python 3.11 on
linux x86_64: :func:`cache_tags`), and for the source archive. It is written in the same
refresh as the pins, so the two change in one reviewed pull request. Its reader is the
package cache (``scripts/lib/ci_cache.py``): the builder refuses a downloaded file that
is not in the list, and every pipeline run checks the mounted cache against it. pip
itself cannot be the checker: a hash in any requirements or constraints file switches pip
to its require-hashes mode for the whole command, and that mode refuses editable
installs, which is how the pipeline installs the repository's own packages.

WHAT IS NOT PINNED HERE: the container images (``python:3.11-bookworm`` is a moving tag),
and apt packages such as ``jq``.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shlex
import subprocess
import sys
import tempfile
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

import yaml
from packaging.markers import Marker
from packaging.requirements import Requirement
from packaging.tags import Tag, compatible_tags, cpython_tags
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - 3.10 has no tomllib; pytest brings tomli there
    import tomli as tomllib

REPO_ROOT = Path(__file__).resolve().parents[2]
CONSTRAINTS = ".ci/constraints.txt"
HASHES = ".ci/wheel-hashes.txt"
#: Where a release's file list is read: PyPI's JSON API, one request for each pin.
PYPI_JSON = "https://pypi.org/pypi/{name}/{version}/json"
#: What the package cache is built for: the Python and the C library of the steps'
#: image (``python:3.11-bookworm``, glibc 2.36), on x86_64.
CACHE_PYTHON = (3, 11)
CACHE_GLIBC_MINOR = 36
PINNED_PIPELINES = (".woodpecker/woodpecker.yml", ".woodpecker/full-suite.yml")
UNPINNED_PIPELINES = (".woodpecker/nightly.yml", ".woodpecker/scip-java.yml")
DEV_INSTALL = "scripts/dev-install"
#: Every Python that installs from the file: CI's image (3.11), and 3.12 (one full-suite
#: step's image, and the local venvs).
CHECKED_PYTHONS = ("3.11", "3.12")
#: The repository's own packages, installed from their directories, never pinned.
OWN_PREFIX = "hypergumbo"
#: What a build backend asks for, beyond ``[build-system].requires``, when pip builds a
#: package EDITABLE (PEP 660's ``get_requires_for_build_editable``), by the backend's
#: top-level module. pip installs these into the isolated build environment, and no
#: resolution report names them: left out, they are pinned by nothing, and an install
#: with no index cannot find them. hatchling's is its ``EDITABLES_REQUIREMENT``.
EDITABLE_BACKEND_REQUIRES: dict[str, tuple[str, ...]] = {
    "hatchling": ("editables~=0.3",),
    "setuptools": (),
}
#: Resolve-and-lower rounds before :func:`refresh` gives up (each round can only lower).
MAX_ROUNDS = 6

#: pip install options that take a value, so the value is not read as a requirement.
_VALUE_OPTIONS = frozenset({
    "-c", "--constraint", "-r", "--requirement", "-e", "--editable", "-i", "--index-url",
    "--extra-index-url", "-f", "--find-links", "-t", "--target", "--python-version",
    "--platform", "--report", "--prefix", "--root",
})
_LOCAL_PATH = ("./", "../", "/", "packages/")
_PIN_LINE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==(\S+)$")

Runner = Callable[..., "subprocess.CompletedProcess[str]"]
#: ``fetch(url) -> the response body``. Tests pass their own; nothing else may reach PyPI.
Fetcher = Callable[[str], bytes]


class ResolveError(RuntimeError):
    """pip could not resolve, or the resolution contradicts a ``--no-deps`` pin."""


def pip_installs(script: str) -> list[list[str]]:
    """The argument lists of every ``pip install`` in a shell script, in order.

    Comments are dropped and backslash continuations joined; a command is split off at
    ``&&``, ``||``, ``;`` and newlines, then read with :func:`shlex.split`. A command that
    shlex cannot read (a quoted ``;`` split it in two) is skipped: it is never an install
    in these files. ``pip``, ``pip3``, ``python -m pip`` and ``/some/venv/bin/pip`` all
    count.
    """
    lines = [line for line in script.splitlines() if not line.lstrip().startswith("#")]
    joined = re.sub(r"\\\n", " ", "\n".join(lines))
    found = []
    for command in re.split(r"&&|\|\||;|\n", joined):
        try:
            words = shlex.split(command)
        except ValueError:
            continue
        for at, word in enumerate(words[:-1]):
            if re.fullmatch(r"(\S*/)?pip3?", word) and words[at + 1] == "install":
                found.append(words[at + 2:])
                break
    return found


@dataclass(frozen=True)
class Install:
    """One ``pip install``: where it is (``file`` or ``file:step``) and its arguments."""

    where: str
    args: tuple[str, ...]
    _options: dict[str, list[str]] = field(init=False, repr=False, compare=False)
    _positional: list[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        options: dict[str, list[str]] = {}
        positional: list[str] = []
        words = iter(self.args)
        for word in words:
            if word.startswith("--") and "=" in word:
                name, value = word.split("=", 1)
                options.setdefault(name, []).append(value)
            elif word in _VALUE_OPTIONS:
                options.setdefault(word, []).append(next(words, ""))
            elif word.startswith("-"):
                options.setdefault(word, [])
            else:
                positional.append(word)
        object.__setattr__(self, "_options", options)
        object.__setattr__(self, "_positional", positional)

    def _values(self, *names: str) -> list[str]:
        return [v for name in names for v in self._options.get(name, [])]

    @property
    def constraint_files(self) -> list[str]:
        return self._values("-c", "--constraint")

    @property
    def editables(self) -> list[str]:
        return self._values("-e", "--editable")

    @property
    def no_deps(self) -> bool:
        return "--no-deps" in self._options

    @property
    def requirements(self) -> list[str]:
        """Requirement strings: arguments that are neither options nor local paths."""
        return [p for p in self._positional if p != "." and not p.startswith(_LOCAL_PATH)]


def extras_of(editable: str) -> list[str]:
    match = re.search(r"\[([^\]]*)\]", editable)
    return [e.strip() for e in match.group(1).split(",")] if match else []


def package_dir(editable: str) -> str:
    return re.sub(r"\[[^\]]*\]", "", editable)


def extra_requirements_of(package: Path, extra: str) -> list[str]:
    """The requirement strings of one optional-dependency extra in a ``pyproject.toml``."""
    data = tomllib.loads((package / "pyproject.toml").read_text(encoding="utf-8"))
    extras = data.get("project", {}).get("optional-dependencies", {})
    return list(extras.get(extra, []))


def extra_requirements(root: Path, install: Install) -> list[str]:
    """Every requirement an install brings through the extras of its editable packages."""
    return [r for e in install.editables for extra in extras_of(e)
            for r in extra_requirements_of(root / package_dir(e), extra)]


def build_backend(build_system: dict[str, Any]) -> str:
    """The top-level module of a ``[build-system]`` table's backend (PEP 517's default
    when the table names none)."""
    named = str(build_system.get("build-backend", "setuptools.build_meta"))
    return named.split(":")[0].split(".")[0]


def build_requirements(root: Path, installs: Iterable[Install]) -> list[str]:
    """What pip installs to BUILD every package the installs build editable.

    Each package's ``[build-system].requires``, and what its backend then asks for
    (:data:`EDITABLE_BACKEND_REQUIRES`). A backend that table does not name stops the
    generator: its answer has to be looked up and written there, or an install with no
    index fails on a package nothing pinned.
    """
    found: list[str] = []
    for install in installs:
        for editable in install.editables:
            pyproject = root / package_dir(editable) / "pyproject.toml"
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            build_system = data.get("build-system", {})
            found.extend(build_system.get("requires", []))
            backend = build_backend(build_system)
            if backend not in EDITABLE_BACKEND_REQUIRES:
                raise ResolveError(
                    f"{pyproject}: the build backend {backend!r} is not in "
                    f"EDITABLE_BACKEND_REQUIRES. Add it, with what its "
                    f"get_requires_for_build_editable hook returns.")
            found.extend(EDITABLE_BACKEND_REQUIRES[backend])
    return _unique(found)


def installs_in(root: Path, rel: str) -> list[Install]:
    """The installs in a Woodpecker pipeline (one ``where`` per step) or a shell script."""
    text = (root / rel).read_text(encoding="utf-8")
    if not rel.endswith((".yml", ".yaml")):
        return [Install(rel, tuple(args)) for args in pip_installs(text)]
    found = []
    for step in yaml.safe_load(text).get("steps") or []:
        script = "\n".join(step.get("commands") or [])
        found.extend(Install(f"{rel}:{step['name']}", tuple(args))
                     for args in pip_installs(script))
    return found


def pinned_installs(root: Path) -> list[Install]:
    return [i for rel in (*PINNED_PIPELINES, DEV_INSTALL) for i in installs_in(root, rel)]


def unpinned_installs(root: Path) -> list[Install]:
    return [i for rel in UNPINNED_PIPELINES for i in installs_in(root, rel)]


def read_pins(path: Path) -> dict[str, str]:
    """``{canonical name: version}`` from a constraints file of ``name==version`` lines."""
    pins = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _PIN_LINE.match(line.strip())
        if match is None:
            raise ValueError(f"{path}: not a name==version line: {line!r}")
        pins[canonicalize_name(match.group(1))] = match.group(2)
    return pins


def exact_pin(text: str) -> tuple[str, str]:
    """``(canonical name, version)`` for ``name==version``; anything else is refused."""
    req = Requirement(text)
    specs = list(req.specifier)
    if len(specs) != 1 or specs[0].operator != "==" or "*" in specs[0].version:
        raise ValueError(f"a --no-deps install must name an exact pin, not {text!r}")
    return canonicalize_name(req.name), specs[0].version


@dataclass
class Request:
    """What one resolution asks for, and the ``--no-deps`` pins kept out of it."""

    requirements: list[str]
    editables: list[str]
    exact: dict[str, str]


def _unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))


def build_request(installs: Iterable[Install], build: Iterable[str] = ()) -> Request:
    """What to resolve: the installs' requirements, then ``build`` (the build backends)."""
    requirements: list[str] = []
    editables: list[str] = []
    exact: dict[str, str] = {}
    for install in installs:
        editables.extend(install.editables)
        if not install.no_deps:
            requirements.extend(install.requirements)
            continue
        for text in install.requirements:
            name, version = exact_pin(text)
            if exact.setdefault(name, version) != version:
                raise ValueError(f"{name}: two --no-deps pins, {exact[name]} and {version}")
    requirements.extend(build)
    return Request(_unique(requirements), _unique(editables), exact)


def _dry_run(args: list[str], root: Path, what: str, run: Runner) -> list[dict[str, Any]]:
    """Run ``pip install --dry-run --report`` with ``args``; the report's install items.

    ``--isolated`` keeps the developer's pip configuration and ``PIP_*`` variables out of
    it; ``--ignore-installed`` makes the report list every package, not just the ones the
    running environment lacks.
    """
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report.json"
        cmd = [sys.executable, "-m", "pip", "install", "--dry-run", "--ignore-installed",
               "--isolated", "--quiet", "--report", str(report), *args]
        done = run(cmd, cwd=root, capture_output=True, text=True, check=False)
        if done.returncode != 0:
            raise ResolveError(f"pip could not {what}:\n"
                               + "\n".join(done.stderr.splitlines()[-20:]))
        items: list[dict[str, Any]] = json.loads(
            report.read_text(encoding="utf-8")).get("install", [])
    return items


def resolve(request: Request, root: Path, *, ceilings: dict[str, str] | None = None,
            held: dict[str, str] | None = None,
            run: Runner = subprocess.run) -> list[dict[str, Any]]:
    """Resolve a request for the running Python.

    ``ceilings`` are ``name<=version`` limits; ``held`` are ``name==version`` pins the
    resolution may not move. A ceiling below a held pin wins: the pin is then one a
    checked Python cannot install, and holding it would write a file that Python
    cannot use.
    """
    args = [*request.requirements, *(w for e in request.editables for w in ("-e", e))]
    what = f"resolve on Python {platform.python_version()}"
    ceilings = ceilings or {}
    lines = [f"{n}<={v}\n" for n, v in sorted(ceilings.items())]
    lines += [f"{n}=={v}\n" for n, v in sorted((held or {}).items()) if n not in ceilings]
    if not lines:
        return _dry_run(args, root, what, run)
    with tempfile.TemporaryDirectory() as tmp:
        limits = Path(tmp) / "limits.txt"
        limits.write_text("".join(lines), encoding="utf-8")
        return _dry_run(["-c", str(limits), *args], root, what, run)


def newest_available(pins: dict[str, str], python_version: str, root: Path, *,
                     run: Runner = subprocess.run) -> dict[str, str]:
    """For each pin, the newest version not above it that ``python_version`` can install."""
    args = ["--no-deps", "--python-version", python_version,
            *(f"{name}<={pins[name]}" for name in sorted(pins))]
    what = f"find the pinned packages for Python {python_version}"
    return pins_of(_dry_run(args, root, what, run))


def _lowered(pins: dict[str, str], root: Path, run: Runner) -> dict[str, str]:
    """``{name: version}`` for each pin some checked Python can only have older."""
    lowered: dict[str, str] = {}
    for python_version in CHECKED_PYTHONS:
        for name, version in newest_available(pins, python_version, root, run=run).items():
            if name in pins and Version(version) < Version(pins[name]):
                if name not in lowered or Version(version) < Version(lowered[name]):
                    lowered[name] = version
    return lowered


def pins_of(items: Iterable[dict[str, Any]]) -> dict[str, str]:
    """``{canonical name: version}`` from report items, the repository's own left out."""
    pins = {}
    for item in items:
        name = canonicalize_name(item["metadata"]["name"])
        if not name.startswith(OWN_PREFIX):
            pins[name] = item["metadata"]["version"]
    return pins


def unpinned_marker_deps(items: Iterable[dict[str, Any]], pins: dict[str, str],
                         pythons: Iterable[str]) -> dict[str, list[str]]:
    """Requirements that apply on one of ``pythons`` but are missing from ``pins``.

    Each resolved package's ``requires_dist`` is read with its markers evaluated for each
    Python (the platform stays the running one's), under each extra the package was
    requested with. ``{name: [pythons it applies on]}``.
    """
    missing: dict[str, list[str]] = {}
    for item in items:
        extras = item.get("requested_extras") or [""]
        for text in item["metadata"].get("requires_dist") or []:
            req = Requirement(text)
            name = canonicalize_name(req.name)
            if req.marker is None or name in pins or name.startswith(OWN_PREFIX):
                continue
            marker: Marker = req.marker
            for version in pythons:
                env = {"python_version": version, "python_full_version": f"{version}.0"}
                if any(marker.evaluate({**env, "extra": extra}) for extra in extras):
                    missing.setdefault(name, [])
                    if version not in missing[name]:
                        missing[name].append(version)
    return missing


def fetch_url(url: str) -> bytes:  # pragma: no cover - the one place that opens a socket
    """GET ``url`` from PyPI. Any other address is refused, whatever built it."""
    if not url.startswith("https://pypi.org/"):
        raise ValueError(f"not a PyPI address: {url}")
    request = urllib.request.Request(  # noqa: S310 - the prefix is checked above
        url, headers={"Accept": "application/json", "User-Agent": "ci-constraints"})
    with urllib.request.urlopen(request, timeout=60) as response:  # noqa: S310  # nosec B310
        body: bytes = response.read()
    return body


def cache_tags() -> frozenset[Tag]:
    """Every wheel tag CI's Python can install: CPython 3.11 on linux x86_64, glibc 2.36."""
    platforms = [f"manylinux_2_{minor}_x86_64" for minor in range(CACHE_GLIBC_MINOR, 4, -1)]
    platforms += ["manylinux2014_x86_64", "manylinux2010_x86_64", "manylinux1_x86_64",
                  "linux_x86_64"]
    interpreter = f"cp{CACHE_PYTHON[0]}{CACHE_PYTHON[1]}"
    return frozenset([
        *cpython_tags(python_version=CACHE_PYTHON, abis=[interpreter], platforms=platforms),
        *compatible_tags(python_version=CACHE_PYTHON, interpreter=interpreter,
                         platforms=platforms),
    ])


def installable_files(release: dict[str, Any], tags: frozenset[Tag]) -> dict[str, str]:
    """``{filename: sha256}`` for a release's source archive and each wheel ``tags`` allow."""
    found: dict[str, str] = {}
    for item in release.get("urls") or []:
        filename, digest = item["filename"], item["digests"]["sha256"]
        if item.get("packagetype") == "sdist":
            found[filename] = digest
        elif filename.endswith(".whl") and tags & parse_wheel_filename(filename)[3]:
            found[filename] = digest
    return found


def hash_lines(pins: dict[str, str], fetch: Fetcher) -> dict[str, str]:
    """``{filename: sha256}`` over every pin, from what PyPI publishes for each release."""
    tags = cache_tags()
    files: dict[str, str] = {}
    for name in sorted(pins):
        url = PYPI_JSON.format(name=name, version=pins[name])
        try:
            release = json.loads(fetch(url))
        except (OSError, ValueError) as error:
            raise ResolveError(f"{name}=={pins[name]}: could not read {url}: {error}") from error
        found = installable_files(release, tags)
        if not found:
            raise ResolveError(f"{name}=={pins[name]}: PyPI lists no file that Python "
                               f"{CACHE_PYTHON[0]}.{CACHE_PYTHON[1]} on linux x86_64 can "
                               "install, and no source archive")
        files.update(found)
    return files


def render_hashes(files: dict[str, str]) -> str:
    header = (
        "# SHA-256 of every file CI may install for the pins in constraints.txt, as PyPI\n"
        "# publishes them. GENERATED with the pins by scripts/refresh-ci-constraints: do not\n"
        f"# edit by hand. Wheels for Python {CACHE_PYTHON[0]}.{CACHE_PYTHON[1]} on linux x86_64, "
        "and source archives.\n"
        "# Read by the package cache: scripts/lib/ci_cache.py.\n"
    )
    return header + "".join(f"{files[name]}  {name}\n" for name in sorted(files))


def read_hashes(path: Path) -> dict[str, str]:
    """``{filename: sha256}`` from a hash list (``sha256sum``'s format)."""
    files = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        digest, _, filename = line.partition("  ")
        if not re.fullmatch(r"[0-9a-f]{64}", digest) or not filename:
            raise ValueError(f"{path}: not a '<sha256>  <file>' line: {line!r}")
        files[filename] = digest
    return files


def _write(target: Path, text: str) -> None:
    """Write ``text`` beside ``target`` and move it into place: all of it or none."""
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.stem}-", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def render(pins: dict[str, str]) -> str:
    header = (
        "# Package versions for CI and scripts/dev-install. GENERATED: do not edit by hand.\n"
        "# Regenerate with scripts/refresh-ci-constraints after changing an install line\n"
        "# or a package's dependencies, or to take newer releases.\n"
        f"# Resolved on Python {platform.python_version()}; every pin checked for Python "
        f"{', '.join(CHECKED_PYTHONS)}.\n"
        "# The nightly does not read it. Why, and what it leaves out: "
        "scripts/lib/ci_constraints.py.\n"
    )
    return header + "".join(f"{name}=={pins[name]}\n" for name in sorted(pins))


def refresh_hashes(root: Path, *, fetch: Fetcher | None = None) -> dict[str, str]:
    """Write the hash list for the pins the constraints file has now; resolve nothing."""
    files = hash_lines(read_pins(root / CONSTRAINTS), fetch or fetch_url)
    _write(root / HASHES, render_hashes(files))
    return files


def refresh(root: Path, *, keep: bool = False, run: Runner = subprocess.run,
            fetch: Fetcher | None = None) -> dict[str, str]:
    """Resolve the pinned installs, lower what a checked Python lacks, write both files.

    With ``keep`` every pin the file already has is held where it is, so the result
    differs from the file only by what a changed install line or dependency adds or no
    longer needs. Without it the resolution is free and takes newer releases. The hash
    list is fetched for the new pins before either file is written, so a failed fetch
    leaves both as they were.
    """
    installs = pinned_installs(root)
    request = build_request(installs, build_requirements(root, installs))
    target = root / CONSTRAINTS
    held = read_pins(target) if keep and target.exists() else {}
    ceilings: dict[str, str] = {}
    for _ in range(MAX_ROUNDS):
        items = resolve(request, root, ceilings=ceilings, held=held, run=run)
        pins = pins_of(items)
        clash = sorted(set(pins) & set(request.exact))
        if clash:
            raise ResolveError(f"{', '.join(clash)}: pinned exactly for a --no-deps "
                               "install, but something else in the resolution also "
                               "requires it")
        pins.update(request.exact)
        lowered = _lowered(pins, root, run)
        stuck = sorted(set(lowered) & set(request.exact))
        if stuck:
            raise ResolveError(f"{', '.join(stuck)}: the --no-deps pin is not available "
                               f"on every Python in {', '.join(CHECKED_PYTHONS)}")
        if not lowered:
            break
        ceilings.update(lowered)
    else:
        raise ResolveError(f"no resolution settled in {MAX_ROUNDS} rounds; still lowering "
                           + ", ".join(f"{n}<={v}" for n, v in sorted(lowered.items())))
    missing = unpinned_marker_deps(items, pins, CHECKED_PYTHONS)
    if missing:
        listed = "; ".join(f"{n} (Python {', '.join(v)})" for n, v in sorted(missing.items()))
        raise ResolveError(f"needed on another Python but not in a resolution on "
                           f"{platform.python_version()}: {listed}. Run this script with "
                           "that Python to resolve for it.")
    files = hash_lines(pins, fetch or fetch_url)
    _write(target, render(pins))
    _write(root / HASHES, render_hashes(files))
    return pins


def main(argv: list[str] | None = None, *, run: Runner = subprocess.run,
         fetch: Fetcher | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=REPO_ROOT,
                        help="repository root (default: this checkout)")
    parser.add_argument("--hashes-only", action="store_true",
                        help="rewrite the hash list for the pins the file has; resolve nothing")
    parser.add_argument("--keep", action="store_true",
                        help="hold every pin the file already has: add what a changed "
                             "install line or dependency needs, and take no newer release")
    args = parser.parse_args(argv)
    try:
        if args.hashes_only:
            files = refresh_hashes(args.root, fetch=fetch)
            print(f"wrote {HASHES}: {len(files)} files")
            return 0
        pins = refresh(args.root, keep=args.keep, run=run, fetch=fetch)
    except (ResolveError, ValueError) as error:
        print(f"refresh-ci-constraints: {error}", file=sys.stderr)
        return 1
    print(f"wrote {CONSTRAINTS}: {len(pins)} pins (resolved on Python "
          f"{platform.python_version()}; checked for {', '.join(CHECKED_PYTHONS)}"
          + ("; existing pins kept" if args.keep else "") + ")")
    return 0
