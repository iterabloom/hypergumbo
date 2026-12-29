# SPDX-License-Identifier: AGPL-3.0-or-later
"""CI and the local dev install take every package version from ``.ci/constraints.txt``.

WHY. Each ``pip install`` used to resolve on its own against PyPI on the day it ran.
Measured on one tree: ruff was 0.15.0 in the local venv, the newest 0.15.x in the lint
step and 0.17.7 in the pytest step (which named ruff bare); pytest was 9.0.3 locally and
8.4.2 in CI, because the tracker's dev extra pulled ``pytest-textual-snapshot~=1.1``,
whose ``syrupy==4.8.0`` requires ``pytest<9``. A rule that passed the local ruff failed
the CI one, and a red run could mean an upstream release rather than the change.

WHAT IS HELD, by the live-tree tests below:

1. every ``pip install`` in the pinned pipelines and in ``scripts/dev-install`` carries
   ``-c .ci/constraints.txt``;
2. the nightly's installs carry none: the nightly is the unpinned early warning that a
   fresh install (the newest versions inside the packages' ranges) broke;
3. every package those installs name, and every requirement of a package extra they
   install, is pinned with ``==`` and the pin satisfies the spec;
4. a ``--no-deps`` install names exact pins, equal to the file's;
5. no package's ``dev`` extra requires the snapshot plugin, and a step that installs a
   ``dev`` extra while the plugin is needed installs the plugin with ``--no-deps``.

The resolver itself (pip over the network) is not run here; its plumbing is tested with a
fake runner. ``scripts/refresh-ci-constraints`` is what runs it for real.
"""

# covers: scripts/lib/ci_constraints.py, scripts/refresh-ci-constraints, .ci/constraints.txt, .woodpecker/woodpecker.yml, .woodpecker/full-suite.yml, .woodpecker/nightly.yml, .woodpecker/scip-java.yml, scripts/dev-install, packages/hypergumbo-core/pyproject.toml, packages/hypergumbo-tracker/pyproject.toml, packages/hypergumbo/pyproject.toml
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_PATH = REPO_ROOT / "scripts" / "lib" / "ci_constraints.py"


def _load_module() -> Any:
    spec = importlib.util.spec_from_file_location("ci_constraints", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclasses look their module up in sys.modules while the class is built.
    sys.modules["ci_constraints"] = module
    spec.loader.exec_module(module)
    return module


cc = _load_module()
CONSTRAINTS = REPO_ROOT / cc.CONSTRAINTS
HASHES = REPO_ROOT / cc.HASHES


def _release(name: str, version: str) -> dict[str, Any]:
    """What PyPI's JSON API says of a release: one pure wheel and the source archive."""
    stem = f"{name.replace('-', '_')}-{version}"
    return {"urls": [
        {"filename": f"{stem}-py3-none-any.whl", "packagetype": "bdist_wheel",
         "digests": {"sha256": "a" * 64}},
        {"filename": f"{stem}.tar.gz", "packagetype": "sdist",
         "digests": {"sha256": "b" * 64}},
    ]}


class FakePyPI:
    """Stands in for PyPI's JSON API: every release has a pure wheel and a source archive."""

    def __init__(self, fail_on: str | None = None) -> None:
        self.fail_on = fail_on
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        name, version = url.split("/")[-3:-1]
        if name == self.fail_on:
            raise OSError("no route to host")
        return json.dumps(_release(name, version)).encode()


@pytest.fixture(autouse=True)
def _no_request_reaches_pypi(monkeypatch: pytest.MonkeyPatch) -> FakePyPI:
    """``refresh`` reads PyPI unless it is given a fetcher; no test may."""
    fake = FakePyPI()
    monkeypatch.setattr(cc, "fetch_url", fake)
    return fake


# ── the live tree ────────────────────────────────────────────────────────────

def _pinned() -> list[Any]:
    return cc.pinned_installs(REPO_ROOT)


def test_the_pinned_installs_are_found() -> None:
    """Reach: every check below could pass by finding nothing."""
    wheres = {i.where.split(":")[0] for i in _pinned()}
    assert wheres == {*cc.PINNED_PIPELINES, cc.DEV_INSTALL}
    assert len(_pinned()) >= 30
    assert cc.unpinned_installs(REPO_ROOT)


def test_every_pinned_install_carries_the_constraints_file() -> None:
    missing = [f"{i.where}: pip install {' '.join(i.args)}"
               for i in _pinned() if cc.CONSTRAINTS not in i.constraint_files]
    assert missing == [], "add -c .ci/constraints.txt to:\n" + "\n".join(missing)


def test_the_unpinned_pipelines_carry_no_constraints_file() -> None:
    pinned = [f"{i.where}: pip install {' '.join(i.args)}"
              for i in cc.unpinned_installs(REPO_ROOT) if i.constraint_files]
    assert pinned == []


def test_every_named_package_is_pinned_and_satisfies_its_spec() -> None:
    pins = cc.read_pins(CONSTRAINTS)
    problems = []
    for install in _pinned():
        for text in install.requirements + cc.extra_requirements(REPO_ROOT, install):
            req = Requirement(text)
            name = canonicalize_name(req.name)
            if name.startswith(cc.OWN_PREFIX):
                continue
            if name not in pins:
                problems.append(f"{install.where}: {text} is not pinned")
            elif not req.specifier.contains(pins[name], prereleases=True):
                problems.append(f"{install.where}: {text} excludes the pin {pins[name]}")
    assert problems == [], ("run scripts/refresh-ci-constraints:\n"
                            + "\n".join(problems))


def test_every_build_backend_is_pinned_and_satisfies_its_spec() -> None:
    """An editable install builds the package in an isolated environment, and
    pip fetches the build backend for it. The pin reaches that environment
    through PIP_CONSTRAINT, so the backend has to be in the file."""
    pins = cc.read_pins(CONSTRAINTS)
    wanted = cc.build_requirements(REPO_ROOT, _pinned())
    assert {"hatchling", "editables"} <= {canonicalize_name(Requirement(t).name)
                                          for t in wanted}
    problems = []
    for text in wanted:
        req = Requirement(text)
        name = canonicalize_name(req.name)
        if name not in pins:
            problems.append(f"{text} is not pinned")
        elif not req.specifier.contains(pins[name], prereleases=True):
            problems.append(f"{text} excludes the pin {pins[name]}")
    assert problems == [], ("run scripts/refresh-ci-constraints:\n" + "\n".join(problems))


def test_a_no_deps_install_names_the_files_exact_pins() -> None:
    pins = cc.read_pins(CONSTRAINTS)
    seen = 0
    for install in _pinned():
        if not install.no_deps:
            continue
        for text in install.requirements:
            seen += 1
            name, version = cc.exact_pin(text)
            assert pins.get(name) == version, (install.where, text)
    assert seen >= 2


def test_the_constraints_file_is_canonical() -> None:
    lines = [line for line in CONSTRAINTS.read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.startswith("#")]
    pins = cc.read_pins(CONSTRAINTS)
    assert lines == [f"{name}=={pins[name]}" for name in sorted(pins)]
    assert not any(name.startswith(cc.OWN_PREFIX) for name in pins)


def test_the_hash_list_names_a_file_for_every_pin_and_for_nothing_else() -> None:
    """A pin with no hash could not be cached; a hash for no pin is a stale line."""
    from packaging.utils import parse_sdist_filename, parse_wheel_filename

    pins = cc.read_pins(CONSTRAINTS)
    files = cc.read_hashes(HASHES)
    named: dict[str, set[str]] = {}
    for filename in files:
        parse = parse_wheel_filename if filename.endswith(".whl") else parse_sdist_filename
        parsed = parse(filename)
        named.setdefault(canonicalize_name(parsed[0]), set()).add(str(parsed[1]))
    problems = [f"{name}=={pins[name]}: no file" for name in pins if name not in named]
    problems += [f"{name} {sorted(versions)}: not the pin"
                 for name, versions in named.items() if versions != {pins.get(name)}]
    assert problems == [], ("run scripts/refresh-ci-constraints --hashes-only:\n"
                            + "\n".join(problems))


def test_the_hash_list_is_canonical() -> None:
    files = cc.read_hashes(HASHES)
    assert HASHES.read_text(encoding="utf-8") == cc.render_hashes(files)
    tags = cc.cache_tags()
    from packaging.utils import parse_wheel_filename
    wheels = [f for f in files if f.endswith(".whl")]
    assert wheels and all(tags & parse_wheel_filename(f)[3] for f in wheels)


@pytest.mark.parametrize("package", ["hypergumbo-core", "hypergumbo-tracker", "hypergumbo"])
def test_no_dev_extra_requires_the_snapshot_plugin(package: str) -> None:
    """Its ``syrupy==4.8.0`` requires ``pytest<9``: as a dependency it drags pytest down."""
    names = {canonicalize_name(Requirement(r).name)
             for r in cc.extra_requirements_of(REPO_ROOT / "packages" / package, "dev")}
    assert not names & {"pytest-textual-snapshot", "syrupy"}


def test_the_tracker_dev_extra_names_the_pytest_core_names() -> None:
    def spec(package: str) -> str:
        found = [r for r in cc.extra_requirements_of(REPO_ROOT / "packages" / package, "dev")
                 if canonicalize_name(Requirement(r).name) == "pytest"]
        assert len(found) == 1, (package, found)
        return found[0]
    assert spec("hypergumbo-tracker") == spec("hypergumbo-core")


def test_a_step_with_the_tracker_dev_extra_installs_the_snapshot_plugin() -> None:
    by_step: dict[str, list[Any]] = {}
    for install in _pinned() + cc.unpinned_installs(REPO_ROOT):
        by_step.setdefault(install.where, []).append(install)
    lacking = []
    for where, installs in by_step.items():
        dev = any(e.startswith("packages/hypergumbo-tracker[") and "dev" in cc.extras_of(e)
                  for i in installs for e in i.editables)
        plugin = any(i.no_deps and any(canonicalize_name(Requirement(r).name)
                                       == "pytest-textual-snapshot" for r in i.requirements)
                     for i in installs)
        if dev and not plugin:
            lacking.append(where)
    assert lacking == []


# ── parsing ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("script, expected", [
    ("pip install pytest", [["pytest"]]),
    ("pip install --upgrade pip && pip install 'pytest~=9.0.2'",
     [["--upgrade", "pip"], ["pytest~=9.0.2"]]),
    ("python -m pip install pytest-cov pytest", [["pytest-cov", "pytest"]]),
    ("/tmp/venv/bin/pip install -e packages/x", [["-e", "packages/x"]]),
    ("pip install pytest \\\n  -e 'packages/hypergumbo-core[dev]'",
     [["pytest", "-e", "packages/hypergumbo-core[dev]"]]),
    ("# pip install pytest\npip install jsonschema", [["jsonschema"]]),
    ("echo 'a;b' 'c", []),
    ("pip list", []),
])
def test_pip_installs(script: str, expected: list[list[str]]) -> None:
    assert cc.pip_installs(script) == expected


def test_an_install_splits_its_arguments() -> None:
    install = cc.Install("f:s", (
        "--upgrade", "-e", "packages/a[dev, x]", "--editable=packages/b", "ruff~=0.15.0",
        "-c", ".ci/constraints.txt", "--constraint=other.txt", "-q", "./local",
        "--no-deps", "-r", "req.txt", "pip"))
    assert install.editables == ["packages/a[dev, x]", "packages/b"]
    assert install.constraint_files == [".ci/constraints.txt", "other.txt"]
    assert install.requirements == ["ruff~=0.15.0", "pip"]
    assert install.no_deps
    assert cc.extras_of("packages/a[dev, x]") == ["dev", "x"]
    assert cc.extras_of("packages/b") == []
    assert cc.package_dir("packages/a[dev, x]") == "packages/a"


def test_a_shell_script_is_read_whole(tmp_path: Path) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / cc.DEV_INSTALL).write_text("pip install a\npip install b -c x\n")
    found = cc.installs_in(tmp_path, cc.DEV_INSTALL)
    assert [(i.where, i.args) for i in found] == [
        (cc.DEV_INSTALL, ("a",)), (cc.DEV_INSTALL, ("b", "-c", "x"))]


def test_a_pipeline_is_read_per_step(tmp_path: Path) -> None:
    (tmp_path / ".woodpecker").mkdir()
    (tmp_path / ".woodpecker" / "p.yml").write_text(
        "steps:\n  - name: one\n    commands:\n      - pip install a\n"
        "  - name: two\n    image: x\n")
    found = cc.installs_in(tmp_path, ".woodpecker/p.yml")
    assert [(i.where, i.args) for i in found] == [(".woodpecker/p.yml:one", ("a",))]


def test_extras_are_read_from_a_pyproject(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\n[project.optional-dependencies]\n'
        'dev = [\n  "pytest~=9.0.2",  # a comment\n  # "commented-out",\n'
        '  "ruff~=0.15.0",\n]\nother = ["a"]\n')
    assert cc.extra_requirements_of(tmp_path, "dev") == ["pytest~=9.0.2", "ruff~=0.15.0"]
    assert cc.extra_requirements_of(tmp_path, "other") == ["a"]
    assert cc.extra_requirements_of(tmp_path, "missing") == []
    install = cc.Install("w", ("-e", "pkg[dev]"))
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "pyproject.toml").write_text(
        (tmp_path / "pyproject.toml").read_text())
    assert cc.extra_requirements(tmp_path, install) == ["pytest~=9.0.2", "ruff~=0.15.0"]


def test_read_pins(tmp_path: Path) -> None:
    path = tmp_path / "c.txt"
    path.write_text("# header\n\nRuff==0.15.12\npytest==9.0.3\n")
    assert cc.read_pins(path) == {"ruff": "0.15.12", "pytest": "9.0.3"}
    path.write_text("ruff>=1\n")
    with pytest.raises(ValueError, match="ruff>=1"):
        cc.read_pins(path)


@pytest.mark.parametrize("text, expected", [
    ("syrupy==4.8.0", ("syrupy", "4.8.0")),
    ("Pytest_Textual_Snapshot==1.1.0", ("pytest-textual-snapshot", "1.1.0")),
])
def test_exact_pin(text: str, expected: tuple[str, str]) -> None:
    assert cc.exact_pin(text) == expected


@pytest.mark.parametrize("text", ["syrupy", "syrupy>=4", "syrupy==4.*", "a==1,<2"])
def test_exact_pin_refuses_a_range(text: str) -> None:
    with pytest.raises(ValueError, match="exact"):
        cc.exact_pin(text)


# ── the request, the resolver and the refresh ────────────────────────────────

def test_build_request() -> None:
    request = cc.build_request([
        cc.Install("a", ("--upgrade", "pip", "-c", "x")),
        cc.Install("b", ("ruff~=0.15.0", "pip", "-e", "packages/c[dev]")),
        cc.Install("c", ("--no-deps", "syrupy==4.8.0")),
        cc.Install("d", ("--no-deps", "Syrupy==4.8.0", "-e", "packages/c[dev]")),
    ])
    assert request.requirements == ["pip", "ruff~=0.15.0"]
    assert request.editables == ["packages/c[dev]"]
    assert request.exact == {"syrupy": "4.8.0"}


def test_build_request_adds_the_build_requirements() -> None:
    request = cc.build_request(
        [cc.Install("a", ("ruff~=0.15.0", "-e", "packages/c"))],
        ["hatchling>=1.24", "ruff~=0.15.0"],
    )
    assert request.requirements == ["ruff~=0.15.0", "hatchling>=1.24"]


def test_build_requirements_are_read_from_each_editable_package(tmp_path: Path) -> None:
    for name, table in (
            ("a", 'requires = ["hatchling>=1.24"]\nbuild-backend = "hatchling.build"'),
            ("b", 'requires = ["setuptools>=70", "wheel"]')):
        (tmp_path / "packages" / name).mkdir(parents=True)
        (tmp_path / "packages" / name / "pyproject.toml").write_text(
            f"[build-system]\n{table}\n")
    (tmp_path / "packages" / "c").mkdir()
    (tmp_path / "packages" / "c" / "pyproject.toml").write_text("[project]\nname = 'c'\n")
    installs = [
        cc.Install("x", ("-e", "packages/a[dev]", "-e", "packages/b")),
        cc.Install("y", ("-e", "packages/a", "-e", "packages/c", "ruff")),
    ]
    # hatchling asks for editables when it builds an editable install; a table that
    # names no backend, and a package with no table, get PEP 517's default, setuptools,
    # which asks for nothing more.
    assert cc.build_requirements(tmp_path, installs) == [
        "hatchling>=1.24", "editables~=0.3", "setuptools>=70", "wheel"]


@pytest.mark.parametrize(("table", "backend"), [
    ({"build-backend": "hatchling.build"}, "hatchling"),
    ({"build-backend": "setuptools.build_meta:__legacy__"}, "setuptools"),
    ({"build-backend": "flit_core.buildapi"}, "flit_core"),
    ({"requires": ["setuptools"]}, "setuptools"),
    ({}, "setuptools"),
])
def test_build_backend_is_the_backends_top_module(table: dict[str, object],
                                                  backend: str) -> None:
    assert cc.build_backend(table) == backend


def test_an_unknown_build_backend_stops_the_generator(tmp_path: Path) -> None:
    """What a backend asks for in an editable build is named by no resolution, so it is
    written down for each backend; one nobody has looked up is not guessed at."""
    (tmp_path / "packages" / "a").mkdir(parents=True)
    (tmp_path / "packages" / "a" / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["flit_core>=3"]\nbuild-backend = "flit_core.buildapi"\n')
    with pytest.raises(cc.ResolveError, match="'flit_core' is not in EDITABLE_BACKEND_REQUIRES"):
        cc.build_requirements(tmp_path, [cc.Install("x", ("-e", "packages/a"))])


def test_build_request_refuses_two_exact_pins_for_one_package() -> None:
    with pytest.raises(ValueError, match="syrupy"):
        cc.build_request([cc.Install("a", ("--no-deps", "syrupy==4.8.0")),
                          cc.Install("b", ("--no-deps", "syrupy==5.0.0"))])


class FakePip:
    """Stands in for ``python -m pip install --dry-run --report``.

    A resolve (no ``--no-deps``) reports ``resolved``, or calls it with the ceilings it
    was given. An availability lookup (``--no-deps``, ``name<=version``) reports each
    asked version, or the older one ``available[(python, name)]`` names. ``fail_on``
    makes any command containing it fail.
    """

    def __init__(self, resolved: Any, fail_on: str | None = None,
                 available: dict[tuple[str, str], str] | None = None) -> None:
        self.resolved = resolved
        self.fail_on = fail_on
        self.available = available or {}
        self.calls: list[list[str]] = []
        self.ceilings: list[str] = []

    def __call__(self, cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(cmd)
        if self.fail_on is not None and self.fail_on in cmd:
            return subprocess.CompletedProcess(cmd, 1, "", "ResolutionImpossible: no way\n")
        if "--no-deps" in cmd:
            python = cmd[cmd.index("--python-version") + 1]
            items = []
            for arg in cmd:
                if "<=" in arg:
                    name, version = arg.split("<=")
                    items.append(_item(name, self.available.get((python, name), version)))
        else:
            self.ceilings = (Path(cmd[cmd.index("-c") + 1]).read_text().split()
                             if "-c" in cmd else [])
            items = self.resolved(self.ceilings) if callable(self.resolved) else self.resolved
        report = cmd[cmd.index("--report") + 1]
        Path(report).write_text(json.dumps({"install": items}))
        return subprocess.CompletedProcess(cmd, 0, "", "")


def _item(name: str, version: str, requires: list[str] | None = None,
          extras: list[str] | None = None) -> dict[str, Any]:
    item: dict[str, Any] = {"metadata": {"name": name, "version": version}}
    if requires is not None:
        item["metadata"]["requires_dist"] = requires
    if extras is not None:
        item["requested_extras"] = extras
    return item


def test_resolve_builds_the_command(tmp_path: Path) -> None:
    pip = FakePip([_item("Ruff", "0.15.12"), _item("hypergumbo-core", "11.0.0")])
    request = cc.Request(["ruff~=0.15.0"], ["packages/c[dev]"], {})
    items = cc.resolve(request, tmp_path, run=pip)
    assert cc.pins_of(items) == {"ruff": "0.15.12"}
    cmd = pip.calls[0]
    assert cmd[:4] == [sys.executable, "-m", "pip", "install"]
    for flag in ("--dry-run", "--ignore-installed", "--isolated"):
        assert flag in cmd
    assert "--python-version" not in cmd and "--no-deps" not in cmd
    assert cmd[-3:] == ["ruff~=0.15.0", "-e", "packages/c[dev]"]


def test_resolve_passes_ceilings_as_a_constraints_file(tmp_path: Path) -> None:
    pip = FakePip([])
    cc.resolve(cc.Request(["a"], [], {}), tmp_path, ceilings={"networkx": "3.6.1"}, run=pip)
    assert pip.ceilings == ["networkx<=3.6.1"]
    assert pip.calls[0][-1] == "a"


def test_newest_available_asks_for_every_pin_without_dependencies(tmp_path: Path) -> None:
    pip = FakePip([], available={("3.11", "networkx"): "3.6.1"})
    found = cc.newest_available({"networkx": "3.7", "attrs": "25.1.0"}, "3.11", tmp_path,
                                run=pip)
    assert found == {"networkx": "3.6.1", "attrs": "25.1.0"}
    cmd = pip.calls[0]
    assert cmd[cmd.index("--python-version") + 1] == "3.11"
    assert "--no-deps" in cmd
    assert cmd[-2:] == ["attrs<=25.1.0", "networkx<=3.7"]


def test_pips_refusal_is_reported(tmp_path: Path) -> None:
    with pytest.raises(cc.ResolveError, match="ResolutionImpossible"):
        cc.resolve(cc.Request(["a"], [], {}), tmp_path, run=FakePip([], fail_on="a"))


def test_unpinned_marker_deps() -> None:
    items = [
        _item("a", "1", ['typing-extensions>=4; python_version < "3.12"',
                         'tomli; python_version < "3.11"',
                         'colorama; sys_platform == "never"',
                         'attrs; python_version >= "3.8"',
                         'hypergumbo-core; python_version < "3.12"',
                         "plain"]),
        _item("b", "1", ['pytest; extra == "test"', 'rich; extra == "other"'], ["test"]),
        _item("c", "1"),
    ]
    assert cc.unpinned_marker_deps(items, {"attrs": "1"}, ("3.11", "3.12")) == {
        "typing-extensions": ["3.11"], "pytest": ["3.11", "3.12"]}


def _tree(tmp_path: Path) -> Path:
    (tmp_path / ".woodpecker").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / ".ci").mkdir()
    for rel in cc.PINNED_PIPELINES:
        (tmp_path / rel).write_text(
            "steps:\n  - name: s\n    commands:\n      - pip install ruff~=0.15.0\n")
    (tmp_path / cc.DEV_INSTALL).write_text(
        "pip install --no-deps syrupy==4.8.0 -c .ci/constraints.txt\n")
    return tmp_path


def test_refresh_writes_the_resolved_and_exact_pins(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    pip = FakePip([_item("ruff", "0.15.12")])
    assert cc.refresh(root, run=pip) == {"ruff": "0.15.12", "syrupy": "4.8.0"}
    text = (root / cc.CONSTRAINTS).read_text()
    assert text.startswith("# ")
    assert text.endswith("ruff==0.15.12\nsyrupy==4.8.0\n")
    assert "--python-version" not in pip.calls[0]
    checks = pip.calls[1:]
    assert [c[c.index("--python-version") + 1] for c in checks] == list(cc.CHECKED_PYTHONS)
    assert all(c[-2:] == ["ruff<=0.15.12", "syrupy<=4.8.0"] for c in checks)


def _networkx(ceilings: list[str]) -> list[dict[str, Any]]:
    """A resolver that picks networkx 3.7 unless a ceiling holds it at 3.6.1."""
    return [_item("networkx", "3.6.1" if "networkx<=3.6.1" in ceilings else "3.7")]


def test_refresh_resolves_the_build_backend_with_everything_else(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (root / "packages" / "p").mkdir(parents=True)
    (root / "packages" / "p" / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["hatchling>=1.24"]\n')
    (root / cc.DEV_INSTALL).write_text("pip install -e packages/p -c .ci/constraints.txt\n")
    pip = FakePip([_item("ruff", "0.15.12"), _item("hatchling", "1.30.0")])
    assert cc.refresh(root, run=pip) == {"ruff": "0.15.12", "hatchling": "1.30.0"}
    assert "hatchling>=1.24" in pip.calls[0]


def test_refresh_keep_holds_every_pin_the_file_has(tmp_path: Path) -> None:
    """``--keep`` adds what a new install line needs and takes no newer release."""
    root = _tree(tmp_path)
    (root / cc.CONSTRAINTS).write_text("# header\nruff==0.15.3\nsyrupy==4.8.0\n")
    pip = FakePip(lambda held: [_item("ruff", "0.15.3" if "ruff==0.15.3" in held else "0.15.12"),
                                _item("hatchling", "1.33.0")])
    assert cc.refresh(root, keep=True, run=pip) == {
        "ruff": "0.15.3", "hatchling": "1.33.0", "syrupy": "4.8.0"}
    assert pip.ceilings == ["ruff==0.15.3", "syrupy==4.8.0"]


def test_refresh_keep_with_no_file_yet_is_a_plain_refresh(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    pip = FakePip([_item("ruff", "0.15.12")])
    assert cc.refresh(root, keep=True, run=pip) == {"ruff": "0.15.12", "syrupy": "4.8.0"}
    assert "-c" not in pip.calls[0]


def test_refresh_lowers_a_pin_one_python_cannot_install(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    pip = FakePip(_networkx, available={("3.11", "networkx"): "3.6.1"})
    assert cc.refresh(root, run=pip)["networkx"] == "3.6.1"
    assert pip.ceilings == ["networkx<=3.6.1"]


def test_refresh_gives_up_when_a_resolution_never_settles(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    pip = FakePip([_item("networkx", "3.7")], available={("3.11", "networkx"): "3.6.1"})
    with pytest.raises(cc.ResolveError, match=r"settled.*networkx<=3\.6\.1"):
        cc.refresh(root, run=pip)


def test_refresh_lowers_to_the_oldest_any_python_needs(tmp_path: Path) -> None:
    pins = {"a": "3"}
    pip = FakePip([], available={("3.11", "a"): "1", ("3.12", "a"): "2"})
    assert cc._lowered(pins, tmp_path, pip) == {"a": "1"}
    pip = FakePip([], available={("3.11", "a"): "2", ("3.12", "a"): "1"})
    assert cc._lowered(pins, tmp_path, pip) == {"a": "1"}


def test_refresh_refuses_a_no_deps_pin_a_python_lacks(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    pip = FakePip([_item("ruff", "0.15.12")], available={("3.11", "syrupy"): "4.7.0"})
    with pytest.raises(cc.ResolveError, match="syrupy"):
        cc.refresh(root, run=pip)


def test_refresh_refuses_an_exact_pin_the_resolver_also_chose(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    with pytest.raises(cc.ResolveError, match="syrupy"):
        cc.refresh(root, run=FakePip([_item("syrupy", "7.0.4")]))
    assert not (root / cc.CONSTRAINTS).exists()


def test_refresh_refuses_a_dependency_only_another_python_needs(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    pip = FakePip([_item("ruff", "0.15.12", ['backport; python_version < "3.12"'])])
    with pytest.raises(cc.ResolveError, match=r"backport \(Python 3\.11\)"):
        cc.refresh(root, run=pip)


def test_refresh_keeps_the_old_file_when_a_check_fails(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (root / cc.CONSTRAINTS).write_text("old\n")
    with pytest.raises(cc.ResolveError):
        cc.refresh(root, run=FakePip([_item("ruff", "0.15.12")],
                                     fail_on=cc.CHECKED_PYTHONS[-1]))
    assert (root / cc.CONSTRAINTS).read_text() == "old\n"
    assert [f.name for f in (root / ".ci").iterdir()] == ["constraints.txt"]


# ── the hash list ───────────────────────────────────────────────────────────

@pytest.mark.parametrize(("filename", "kept"), [
    ("idna-3.11-py3-none-any.whl", True),
    ("numpy-2.4.6-cp311-cp311-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl", True),
    ("cryptography-51.0.1-cp311-abi3-manylinux_2_34_x86_64.whl", True),
    ("x-1-cp38-abi3-manylinux2014_x86_64.whl", True),
    ("numpy-2.4.6-cp312-cp312-manylinux_2_28_x86_64.whl", False),
    ("x-1-cp311-cp311-musllinux_1_2_x86_64.whl", False),
    ("x-1-cp311-cp311-manylinux_2_39_x86_64.whl", False),
    ("x-1-cp311-cp311-manylinux_2_28_aarch64.whl", False),
    ("x-1-cp311-cp311-win_amd64.whl", False),
])
def test_installable_files_keeps_what_the_steps_python_can_install(filename: str,
                                                                 kept: bool) -> None:
    release = {"urls": [
        {"filename": filename, "packagetype": "bdist_wheel", "digests": {"sha256": "c" * 64}},
        {"filename": "x-1.tar.gz", "packagetype": "sdist", "digests": {"sha256": "d" * 64}},
    ]}
    found = cc.installable_files(release, cc.cache_tags())
    assert found["x-1.tar.gz"] == "d" * 64
    assert (filename in found) is kept


def test_hash_lines_asks_pypi_once_for_each_pin() -> None:
    pypi = FakePyPI()
    files = cc.hash_lines({"ruff": "0.15.12", "idna": "3.11"}, pypi)
    assert pypi.urls == ["https://pypi.org/pypi/idna/3.11/json",
                         "https://pypi.org/pypi/ruff/0.15.12/json"]
    assert files == {"idna-3.11-py3-none-any.whl": "a" * 64, "idna-3.11.tar.gz": "b" * 64,
                     "ruff-0.15.12-py3-none-any.whl": "a" * 64,
                     "ruff-0.15.12.tar.gz": "b" * 64}


def test_hash_lines_refuses_a_pin_with_nothing_to_install() -> None:
    def only_windows(url: str) -> bytes:
        return json.dumps({"urls": [{"filename": "x-1-cp311-cp311-win_amd64.whl",
                                     "packagetype": "bdist_wheel",
                                     "digests": {"sha256": "c" * 64}}]}).encode()
    with pytest.raises(cc.ResolveError, match=r"x==1: PyPI lists no file"):
        cc.hash_lines({"x": "1"}, only_windows)


def test_hash_lines_reports_a_release_it_could_not_read() -> None:
    with pytest.raises(cc.ResolveError, match=r"ruff==0\.15\.12: could not read"):
        cc.hash_lines({"ruff": "0.15.12"}, FakePyPI(fail_on="ruff"))


def test_read_hashes_round_trips_and_refuses_another_format(tmp_path: Path) -> None:
    files = {"b-1.tar.gz": "b" * 64, "a-1-py3-none-any.whl": "a" * 64}
    path = tmp_path / "hashes.txt"
    path.write_text(cc.render_hashes(files))
    assert cc.read_hashes(path) == files
    assert path.read_text().splitlines()[-2:] == [f"{'a' * 64}  a-1-py3-none-any.whl",
                                                  f"{'b' * 64}  b-1.tar.gz"]
    path.write_text("a-1-py3-none-any.whl==abc\n")
    with pytest.raises(ValueError, match="not a '<sha256>  <file>' line"):
        cc.read_hashes(path)


def test_refresh_writes_the_hash_list_with_the_pins(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    cc.refresh(root, run=FakePip([_item("ruff", "0.15.12")]))
    assert cc.read_hashes(root / cc.HASHES) == {
        "ruff-0.15.12-py3-none-any.whl": "a" * 64, "ruff-0.15.12.tar.gz": "b" * 64,
        "syrupy-4.8.0-py3-none-any.whl": "a" * 64, "syrupy-4.8.0.tar.gz": "b" * 64}


def test_refresh_writes_neither_file_when_a_hash_cannot_be_fetched(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (root / cc.CONSTRAINTS).write_text("old\n")
    (root / cc.HASHES).write_text("old hashes\n")
    with pytest.raises(cc.ResolveError, match="could not read"):
        cc.refresh(root, run=FakePip([_item("ruff", "0.15.12")]), fetch=FakePyPI(fail_on="ruff"))
    assert (root / cc.CONSTRAINTS).read_text() == "old\n"
    assert (root / cc.HASHES).read_text() == "old hashes\n"
    assert sorted(f.name for f in (root / ".ci").iterdir()) == ["constraints.txt",
                                                                "wheel-hashes.txt"]


def test_refresh_hashes_resolves_nothing(tmp_path: Path) -> None:
    root = _tree(tmp_path)
    (root / cc.CONSTRAINTS).write_text("idna==3.11\n")
    assert sorted(cc.refresh_hashes(root)) == ["idna-3.11-py3-none-any.whl", "idna-3.11.tar.gz"]
    assert (root / cc.CONSTRAINTS).read_text() == "idna==3.11\n"


def test_main(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _tree(tmp_path)
    assert cc.main(["--root", str(root)], run=FakePip([_item("ruff", "0.15.12")])) == 0
    assert "2 pins" in capsys.readouterr().out
    assert cc.main(["--root", str(root), "--keep"],
                   run=FakePip([_item("ruff", "0.15.12")])) == 0
    assert "kept" in capsys.readouterr().out
    assert cc.main(["--root", str(root), "--hashes-only"]) == 0
    assert "wheel-hashes.txt: 4 files" in capsys.readouterr().out
    assert cc.main(["--root", str(root)],
                   run=FakePip([], fail_on="ruff~=0.15.0")) == 1
    assert "ResolutionImpossible" in capsys.readouterr().err
