# SPDX-License-Identifier: AGPL-3.0-or-later
"""``install-backend``: what is fetched, checked, run and written, and where it stops.

Nothing here reaches the network or starts a real installer. ``_fetch`` serves
archives made in the test, whose hashes are pinned for its duration, and
``_run`` stands in for npm, coursier, rustup-init and pip: it records each
command and leaves the files that program would leave.
"""
from __future__ import annotations

import importlib
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from hypergumbo_core import backend_install as bi
from hypergumbo_core.type_backends import TypeBackend
from hypergumbo_core.backend_presence import is_backend_installed
from hypergumbo_core.safety_zones import SafetyZoneViolation, backend_tools_extract, backend_tools_remove, backend_tools_write
from hypergumbo_core.tool_path import backend_tools_root, outside_path, resolve_outside


def archive(**members: "str | None") -> bytes:
    """A .tar.gz with everything below ``top/``; ``->x`` is a link to x, None a directory."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tf:
        top = tarfile.TarInfo("top")
        top.type = tarfile.DIRTYPE
        tf.addfile(top)
        for name, body in members.items():
            info = tarfile.TarInfo("top/" + name.replace("__", "/"))
            info.mode = 0o755
            if body is None:
                info.type = tarfile.DIRTYPE
                tf.addfile(info)
            elif body.startswith("->"):
                info.type, info.linkname = tarfile.SYMTYPE, body[2:]
                tf.addfile(info)
            else:
                info.size = len(body)
                tf.addfile(info, io.BytesIO(body.encode()))
    return out.getvalue()


def go_modules() -> "dict[tuple[str, str], str]":
    """The shipped lock's modules, each with its hash (none has a capital letter to escape)."""
    return {(module, version): digest for module, version, digest in (
        line.split() for line in bi._lock("scip-go-0.2.10.sum").splitlines())}


class World:
    """The machine: what is on PATH, what each URL serves, and what was run."""

    def __init__(self, tmp_path: Path, monkeypatch) -> None:
        self.served: "dict[str, bytes]" = {}
        self.commands: "list[list[str]]" = []
        self.environments: "list[dict]" = []
        self.answers: "dict[str, str]" = {}
        self.fails: "dict[str, str]" = {}
        self.jar = b"a jar"
        #: What ``go install`` downloads: (module, version) as the cache spells them -> hash.
        self.modules: "dict[tuple[str, str], str]" = go_modules()
        self.bin = tmp_path / "usr-bin"
        self.bin.mkdir()
        self.said: "list[str]" = []
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        monkeypatch.setenv("PATH", str(self.bin))
        monkeypatch.setattr(bi, "machine", lambda: "linux-x64")
        monkeypatch.setattr(bi.platform, "system", lambda: "Linux")
        monkeypatch.setattr(bi, "_fetch", self.fetch)
        monkeypatch.setattr(bi, "_run", self.run)
        self.monkeypatch = monkeypatch

    def has(self, **programs: str) -> None:
        for name, answer in programs.items():
            (self.bin / name).write_text("#!/bin/sh\n")
            (self.bin / name).chmod(0o755)
            self.answers[str(self.bin / name)] = answer

    def serve(self, url: str, body: bytes) -> str:
        self.served[url] = body
        return hashlib.sha256(body).hexdigest()

    def fetch(self, url: str) -> bytes:
        if url not in self.served:
            raise OSError("no such host")
        return self.served[url]

    def run(self, argv, *, env, cwd, timeout=0):
        self.commands.append(list(argv))
        self.environments.append(dict(env))
        name = Path(argv[0]).name
        if os.path.isabs(argv[0]) and argv[0] not in self.answers and not Path(argv[0]).exists():
            raise FileNotFoundError(argv[0])
        for word, message in self.fails.items():
            if word in argv[0] or word in argv[1:3]:
                return subprocess.CompletedProcess(argv, 1, "", message)
        if name == "npm":
            (Path(cwd) / "node_modules" / ".bin").mkdir(parents=True)
        if name == "coursier":
            (Path(env["COURSIER_CACHE"]) / "maven").mkdir(parents=True)
            (Path(env["COURSIER_CACHE"]) / "maven" / "lib.jar").write_bytes(self.jar)
        if name == "go" and argv[1] == "install":
            for (module, version), digest in self.modules.items():
                kept = Path(env["GOMODCACHE"]) / "cache" / "download" / module / "@v"
                kept.mkdir(parents=True, exist_ok=True)
                (kept / f"{version}.ziphash").write_text(digest)
            Path(env["GOCACHE"]).mkdir()
            Path(env["GOBIN"]).mkdir()
            (Path(env["GOBIN"]) / "scip-go").write_text("built")
        return subprocess.CompletedProcess(argv, 0, self.answers.get(argv[0], f"{name} 22.23.5"), "")

    def halves(self, package: bool, program: "list[bool]") -> None:
        """Whether the package is here, and what successive looks for the program find."""
        self.monkeypatch.setattr(bi, "has_package", lambda _name: package)
        self.monkeypatch.setattr(bi, "has_program",
                                 lambda _name: program.pop(0) if len(program) > 1 else program[0])


@pytest.fixture()
def world(tmp_path: Path, monkeypatch) -> World:
    return World(tmp_path, monkeypatch)


def serve_node(world: World) -> None:
    body = archive(bin=None, bin__node="node", lib__npm="js", bin__npm="->../lib/npm")
    digest = world.serve(f"https://nodejs.org/dist/v{bi.NODE_VERSION}/node-v{bi.NODE_VERSION}-linux-x64.tar.gz", body)
    world.monkeypatch.setitem(bi._NODE_SHA256, "linux-x64", digest)


def test_an_npm_indexer_with_the_users_node_then_the_package(world: World) -> None:
    world.has(node="v20.1.0", npm="10")
    world.halves(False, [False, True])
    bi.install_backend("scip-python", world.said.append)
    root = backend_tools_root()
    npm, pip = world.commands[-2:]
    assert npm == [str(world.bin / "npm"), "ci", "--ignore-scripts", "--no-audit", "--no-fund"]
    assert pip[1:] == ["-m", "pip", "install", f"hypergumbo-lang-scip-python=={bi.__version__}"]
    assert json.loads((root / "scip-python" / "package.json").read_text())["dependencies"] == {
        "@sourcegraph/scip-python": "0.6.6"}
    lock = json.loads((root / "scip-python" / "package-lock.json").read_text())
    assert all(p["integrity"].startswith("sha512-") for path, p in lock["packages"].items() if path)
    starter = (root / "bin" / "scip-python").read_text()
    assert f'export PATH={world.bin}:"$PATH"' in starter and "node_modules/.bin/scip-python" in starter
    assert not (root / "node").exists(), "the user's Node.js is used"


@pytest.mark.parametrize("version", [None, "v16.20.0"])
def test_a_missing_or_old_node_gets_a_private_one(world: World, version) -> None:
    if version:
        world.has(node=version, npm="8")
    serve_node(world)
    world.halves(True, [False, True])
    bi.install_backend("scip-typescript", world.said.append)
    private = backend_tools_root() / "node" / "bin"
    assert (private / "node").read_text() == "node" and os.readlink(private / "npm") == "../lib/npm"
    assert world.commands[-1][0] == str(private / "npm")
    assert world.environments[-1]["PATH"].split(os.pathsep)[0] == str(private)
    assert (backend_tools_root() / "bin" / "node").exists(), "scip-typescript looks for node itself"
    assert any("Node.js" in line for line in world.said)
    world.halves(True, [False, True])
    fetched, world.served = world.served, {}
    bi.install_backend("scip-python", world.said.append)  # the private copy is used again
    assert fetched


def test_a_file_that_is_not_the_pinned_one_is_refused_and_not_written(world: World) -> None:
    serve_node(world)
    world.monkeypatch.setitem(bi._NODE_SHA256, "linux-x64", "0" * 64)
    world.halves(True, [False])
    with pytest.raises(bi.InstallFailed, match="not the file this version of hypergumbo expects"):
        bi.install_backend("scip-python", world.said.append)
    assert not (backend_tools_root() / "node").exists()


def test_no_network_is_a_failure_with_the_address(world: World) -> None:
    world.halves(True, [False])
    with pytest.raises(bi.InstallFailed, match=r"could not download https://nodejs.org/"):
        bi.install_backend("scip-python", world.said.append)


def test_a_system_nothing_is_built_for_is_not_a_failure(world: World) -> None:
    world.monkeypatch.setattr(bi, "machine", lambda: None)
    world.halves(True, [False])
    for name, needs in (("scip-python", "Node.js 18"), ("scip-go", "Go 1.26 or newer"), ("scip-java", "a JDK, 17"), ("rust-analyzer", "needs Rust")):
        with pytest.raises(bi.CannotInstall, match=needs):
            bi.install_backend(name, world.said.append)


def serve_java(world: World) -> None:
    folder, _ = bi._JDK["linux-x64"]
    body = archive(bin__javac="javac", bin__java="java")
    digest = world.serve(f"https://cdn.azul.com/zulu/bin/{bi.JDK_RELEASE}-{folder}.tar.gz", body)
    world.monkeypatch.setitem(bi._JDK, "linux-x64", (folder, digest))
    world.monkeypatch.setattr(bi, "COURSIER_SHA256", world.serve(bi.COURSIER_URL, b"#!/bin/sh\n"))
    real = bi._lock
    world.monkeypatch.setattr(bi, "_lock", lambda name: (
        f"{hashlib.sha256(b'a jar').hexdigest()}  lib.jar\n" if name.endswith(".sha256") else real(name)))


def test_scip_java_with_a_private_jdk_behind_a_proxy(world: World) -> None:
    serve_java(world)
    world.monkeypatch.setenv("https_proxy", "http://proxy.example:3128")
    world.halves(True, [False, True])
    bi.install_backend("scip-java", world.said.append)
    root = backend_tools_root()
    command, env = world.commands[-1], world.environments[-1]
    assert command[1:3] == ["bootstrap", "org.scip-code:scip-java:0.14.2"] and "--standalone" not in command
    assert env["JAVA_HOME"] == str(root / "jdk") and "-Dhttps.proxyHost=proxy.example" in env["JAVA_TOOL_OPTIONS"]
    starter = (root / "bin" / "scip-java").read_text()
    assert f"export JAVA_HOME={root / 'jdk'}" in starter and f"export COURSIER_CACHE={root / 'scip-java' / 'cache'}" in starter


def test_scip_java_with_the_users_jdk(world: World) -> None:
    serve_java(world)
    world.has(java='openjdk version "21.0.1" 2023-10-17', javac="javac 21.0.1")
    world.halves(True, [False, True])
    bi.install_backend("scip-java", world.said.append)
    assert not (backend_tools_root() / "jdk").exists()
    assert "JAVA_HOME" not in (backend_tools_root() / "bin" / "scip-java").read_text()


def test_a_private_jdk_is_used_again_and_a_macs_is_found_in_its_bundle(world: World) -> None:
    world.monkeypatch.setattr(bi.platform, "system", lambda: "Darwin")
    home = backend_tools_root() / "jdk" / "Contents" / "Home"
    assert bi._answers(None) == ""
    world.answers[str(home / "bin" / "javac")] = "javac 17.0.21"
    assert bi._jdk(world.said.append) == home


@pytest.mark.parametrize("jar, says", [(b"another jar", "lib.jar"), (None, "none was downloaded")])
def test_a_library_that_is_not_the_pinned_one_is_refused(world: World, tmp_path: Path, jar, says) -> None:
    serve_java(world)
    cache = tmp_path / "cache"
    cache.mkdir()
    if jar:
        (cache / "lib.jar").write_bytes(jar)
    with pytest.raises(bi.InstallFailed, match=says):
        bi._check_jars(cache)


def serve_go(world: World) -> None:
    """The archive Go publishes, in small: its top directory is ``go/``."""
    platform_name, _ = bi._GO_SHA256["linux-x64"]
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tf:
        for name in ("go/bin/go", "go/src/fmt/print.go"):
            info = tarfile.TarInfo(name)
            info.mode, info.size = 0o755, 2
            tf.addfile(info, io.BytesIO(b"go"))
    digest = world.serve(f"https://go.dev/dl/go{bi.GO_VERSION}.{platform_name}.tar.gz", out.getvalue())
    world.monkeypatch.setitem(bi._GO_SHA256, "linux-x64", (platform_name, digest))


def test_scip_go_is_built_with_the_users_go_from_the_pinned_modules_alone(world: World) -> None:
    world.has(go="go version go1.26.0 linux/amd64")
    for name in [name for name in os.environ if name.startswith(("GO", "CGO"))]:
        world.monkeypatch.delenv(name)  # this machine's own Go settings
    world.monkeypatch.setenv("GOFLAGS", "-mod=mod")
    world.monkeypatch.setenv("GOPROXY", "direct")
    # Settings that would build for another machine or fetch from elsewhere.
    for name, value in (("GOOS", "windows"), ("GOROOT", "/opt/old-go"), ("GOPRIVATE", "*"),
                        ("GONOPROXY", "github.com/*"), ("GO111MODULE", "off"), ("CGO_CFLAGS", "-O0"),
                        ("GO_EXTLINK_ENABLED", "1")):
        world.monkeypatch.setenv(name, value)
    world.monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/k.json")  # no setting of Go's
    world.halves(True, [False, True])
    bi.install_backend("scip-go", world.said.append)
    root = backend_tools_root()
    home = root / "scip-go"
    assert world.commands == [
        [str(world.bin / "go"), "version"],
        [str(world.bin / "go"), "install", "github.com/scip-code/scip-go/cmd/scip-go@v0.2.10"]]
    asked, env = world.environments
    assert env.pop("GOOGLE_APPLICATION_CREDENTIALS") == "/k.json"
    assert {name: value for name, value in env.items() if name.startswith(("GO", "CGO"))} == {
        "GOBIN": str(home / "bin"), "GOMODCACHE": str(home / "mod"), "GOCACHE": str(home / "build"),
        "GOPATH": str(home / "gopath"), "GOFLAGS": "-modcacherw", "GOPROXY": "https://proxy.golang.org",
        "GOSUMDB": "sum.golang.org", "GOTOOLCHAIN": "local", "GOENV": "off", "CGO_ENABLED": "0",
        "GOTELEMETRY": "off"}
    assert asked["GOTOOLCHAIN"] == "local" and asked["GOENV"] == "off", "asked as it is then used"
    assert env["PATH"].split(os.pathsep)[0] == str(world.bin)
    assert not (home / "build").exists(), "the compiler's cache is of no use after the build"
    starter = (root / "bin" / "scip-go").read_text()
    assert f'export PATH={world.bin}:"$PATH"' in starter and f'exec {home / "bin" / "scip-go"} "$@"' in starter
    assert not (root / "go").exists() and not (root / "bin" / "go").exists(), "the user's Go is used"


@pytest.mark.parametrize("version", [
    None, "go version go1.25.9 linux/amd64", "go version devel go1.28-0f3ab1c Thu Dec 3 linux/amd64",
    "go version go1.26rc1 linux/amd64",
])
def test_a_missing_or_old_go_gets_a_private_one(world: World, version: "str | None") -> None:
    if version:
        world.has(go=version)
    serve_go(world)
    world.halves(True, [False, True])
    bi.install_backend("scip-go", world.said.append)
    root = backend_tools_root()
    private = root / "go" / "bin"
    assert (private / "go").read_text() == "go" and os.access(private / "go", os.X_OK)
    assert (root / "go" / "src" / "fmt" / "print.go").exists()
    assert world.commands[-1][:2] == [str(private / "go"), "install"]
    assert world.environments[-1]["PATH"].split(os.pathsep)[0] == str(private)
    assert (root / "bin" / "go").exists(), "scip-go's probe looks for go itself"
    assert any("Downloading Go" in line for line in world.said)
    # Asked again, the private copy that answers with the pinned version is used again.
    world.served.clear()
    world.answers[str(private / "go")] = f"go version go{bi.GO_VERSION} linux/amd64"
    assert bi._go(world.said.append) == private


def test_a_private_go_of_another_version_is_replaced(world: World) -> None:
    """Its starter is found on hypergumbo's own ``PATH`` entry and is not the user's Go."""
    serve_go(world)
    root = backend_tools_root()
    for path in (root / "go" / "bin" / "go", root / "bin" / "go"):
        path.parent.mkdir(parents=True)
        path.write_text("older")
        path.chmod(0o755)
        world.answers[str(path)] = "go version go1.26.3 linux/amd64"
    assert bi._go(world.said.append) == root / "go" / "bin"
    assert (root / "go" / "bin" / "go").read_text() == "go"


def test_go_modules_other_than_the_pinned_ones_are_refused(world: World) -> None:
    """Another hash, one more module and one missing are each named, and nothing starts the program."""
    world.has(go="go version go1.27.5 linux/amd64")
    world.halves(True, [False])
    whole = go_modules()
    kong = ("github.com/alecthomas/kong", "v1.17.0")
    for modules, named in (
        ({**whole, kong: "h1:other"}, r": github.com/alecthomas/kong v1.17.0$"),
        # The cache writes a capital letter as `!` and its small letter.
        ({**whole, ("github.com/!burnt!sushi/toml", "v1.0.0-!r!c1"): "h1:x"}, r": github.com/BurntSushi/toml v1.0.0-RC1$"),
        ({key: digest for key, digest in whole.items() if key != kong}, r": github.com/alecthomas/kong v1.17.0$"),
        (dict.fromkeys(whole, "h1:x"), r"expects: ([^,]+, ){4}[^,]+$"),
        ({}, "none was downloaded"),
    ):
        world.modules = modules
        with pytest.raises(bi.InstallFailed, match=named):
            bi.install_backend("scip-go", world.said.append)
        assert not (backend_tools_root() / "bin" / "scip-go").exists()


def test_the_lock_folder_holds_one_lock_per_backend_that_needs_one() -> None:
    folder = Path(bi.__file__).parent / "backend_locks"
    assert sorted(path.name for path in folder.iterdir()) == [
        "scip-go-0.2.10.sum", "scip-java-0.14.2.sha256", "scip-python.lock.json", "scip-typescript.lock.json"]
    from hypergumbo_core.scip_go_install import SCIP_GO_MODULE, SCIP_GO_PINNED_VERSION

    modules = go_modules()
    assert len(modules) == 10 and (SCIP_GO_MODULE, f"v{SCIP_GO_PINNED_VERSION}") in modules
    assert all(digest.startswith("h1:") for digest in modules.values())


def rust_manifest(**hashes: str) -> str:
    return "".join(f'[pkg.{name}]\nurl = "https://h/{name}.gz"\nhash = "{digest * 64}"\n'
                   f'xz_url = "https://h/{name}.xz"\nxz_hash = "{digest * 64}"\n' for name, digest in hashes.items())


def serve_rust(world: World, kept: "str | None") -> None:
    """The two files hypergumbo fetches, and a rustup that keeps ``kept`` as the manifest it used."""
    target, _ = bi._RUSTUP["linux-x64"]
    manifest = world.serve(f"https://static.rust-lang.org/dist/channel-rust-{bi.RUST_VERSION}.toml",
                           rust_manifest(cargo="a", rustc="b").encode())
    init = world.serve(f"https://static.rust-lang.org/rustup/archive/{bi.RUSTUP_VERSION}/{target}/rustup-init", b"elf")
    world.monkeypatch.setattr(bi, "RUST_MANIFEST_SHA256", manifest)
    world.monkeypatch.setitem(bi._RUSTUP, "linux-x64", (target, init))
    world.halves(True, [False, True])
    ran = world.run

    def run(argv, *, env, cwd, timeout=0):
        if argv[0].endswith("rustup-init") and kept is not None:
            lib = Path(env["RUSTUP_HOME"]) / "toolchains" / "1.94.0-x" / "lib" / "rustlib"
            lib.mkdir(parents=True)
            (lib / "multirust-channel-manifest.toml").write_text(kept)
        return ran(argv, env=env, cwd=cwd, timeout=timeout)

    world.monkeypatch.setattr(bi, "_run", run)


def test_a_private_rust(world: World) -> None:
    serve_rust(world, rust_manifest(rustc="b", cargo="a"))  # rustup writes it in its own order
    bi.install_backend("rust-analyzer", world.said.append)
    home = backend_tools_root() / "rust"
    command, env = world.commands[-1], world.environments[-1]
    assert command[0] == str(home / "rustup-init") and "--no-modify-path" in command
    assert command[command.index("--default-toolchain") + 1] == bi.RUST_VERSION
    assert env["RUSTUP_HOME"] == str(home / "rustup") and env["CARGO_HOME"] == str(home / "cargo")
    assert f"export RUSTUP_HOME={home / 'rustup'}" in (backend_tools_root() / "bin" / "rust-analyzer").read_text()


@pytest.mark.parametrize("kept", [
    pytest.param(rust_manifest(cargo="a", rustc="c"), id="another hash"),
    pytest.param(rust_manifest(cargo="a", extra="a"), id="another file"),
    pytest.param(rust_manifest(cargo="a") + 'hash = "x"\n', id="a hash with no file beside it"),
    pytest.param("", id="nothing in it"),
    pytest.param(None, id="none kept"),
])
def test_rustup_worked_from_the_pinned_manifest(world: World, kept: "str | None") -> None:
    """rustup fetches the manifest again for itself, so the copy IT used is the one to
    check. Until it is, no script in ``bin`` starts what was installed."""
    serve_rust(world, kept)
    with pytest.raises(bi.InstallFailed, match="not the one this version of hypergumbo expects"):
        bi.install_backend("rust-analyzer", world.said.append)
    assert world.commands[-1][0].endswith("rustup-init")
    assert not (backend_tools_root() / "bin" / "rust-analyzer").exists()


@pytest.mark.parametrize("worked", [True, False])
def test_the_users_own_rustup_is_used(world: World, worked: bool) -> None:
    world.has(rustup="rustup 1.28")
    world.monkeypatch.setattr("hypergumbo_core.rust_analyzer_install.install_rust_analyzer", lambda quiet: worked)
    world.halves(True, [False, True])
    if worked:
        bi.install_backend("rust-analyzer", world.said.append)
    else:
        with pytest.raises(bi.InstallFailed, match="your own rustup"):
            bi.install_backend("rust-analyzer", world.said.append)
    assert not (backend_tools_root() / "rust").exists()


def test_what_is_here_already_is_left_alone(world: World) -> None:
    world.halves(True, [True])
    bi.install_backend("scip-java", world.said.append)
    assert world.commands == [] and world.said == []


def test_a_program_that_fails_is_quoted_and_one_that_does_not_answer_is_said(world: World) -> None:
    world.has(node="v22.0.0", npm="10")
    world.halves(False, [False])
    with pytest.raises(bi.InstallFailed, match="does not answer --version"):
        bi.install_backend("scip-python", world.said.append)
    world.fails["npm"] = "EINTEGRITY sha512 mismatch"
    with pytest.raises(bi.InstallFailed, match=r"npm failed \(exit 1\):\nEINTEGRITY"):
        bi.install_backend("scip-python", world.said.append)

    def missing(*_a, **_k):
        raise OSError("gone")

    world.monkeypatch.setattr(bi, "_run", missing)
    with pytest.raises(bi.InstallFailed, match="npm did not run: gone"):
        bi._checked(["npm"], "npm", env={}, cwd="/")
    assert bi._answers("/usr/bin/anything") == ""
    assert bi._first_number("no digits") == 0


def test_remove_takes_only_what_was_installed_here(world: World) -> None:
    root = backend_tools_root()
    assert bi.remove_backend("scip-python") is False
    for name in ("scip-python", "scip-typescript", "scip-go", "scip-java", "node", "go", "jdk"):
        (root / name).mkdir(parents=True)
    (root / "bin").mkdir()
    for name in ("scip-python", "scip-typescript", "scip-go", "scip-java", "go"):
        backend_tools_write(root / "bin" / name, b"", executable=True)
    assert bi.remove_backend("scip-python")
    assert (root / "node").exists(), "scip-typescript still uses it"
    assert bi.remove_backend("scip-typescript")
    assert not (root / "node").exists() and (root / "jdk").exists() and (root / "go").exists()
    assert bi.remove_backend("scip-go")
    assert not (root / "go").exists() and not (root / "bin" / "go").exists(), "nothing else uses Go"
    assert bi.remove_backend("scip-java")
    assert not root.exists(), "the last one takes the folder with it"


@pytest.mark.parametrize("name", bi.BACKENDS)
def test_installed_means_the_package_and_the_program(name: str, monkeypatch, tmp_path: Path) -> None:
    stem = name.replace("-", "_")
    module = importlib.import_module(f"hypergumbo_core.{stem}_install")
    asked: "list[Path | None]" = []
    for package, program in ((True, True), (True, False), (False, True)):
        monkeypatch.setattr(TypeBackend, "has_package", lambda _self, package=package: package)
        monkeypatch.setattr(module, f"is_{stem}_available",
                            lambda repo_root=None, program=program: asked.append(repo_root) or program)
        assert is_backend_installed(name, repo_root=tmp_path) is (package and program)
    assert set(asked) == {tmp_path}, "a program inside the repository must not count"


def test_asking_whether_a_backend_is_installed_cannot_install_one() -> None:
    """Analysis asks; only an install command may download (see ``backend_presence``)."""
    done = subprocess.run(
        [sys.executable, "-c", "import sys; from hypergumbo_core.backend_presence import is_backend_installed as here\n"
         "here('scip-python'); print('hypergumbo_core.backend_install' in sys.modules)"],
        capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "False"


def test_hypergumbos_own_programs_are_looked_for_last(tmp_path: Path, monkeypatch) -> None:
    environ = {"XDG_DATA_HOME": str(tmp_path / "data"), "PATH": "/usr/bin"}
    assert outside_path(None, environ) == "/usr/bin"
    own = backend_tools_root(environ) / "bin"
    own.mkdir(parents=True)
    (own / "scip-demo").write_text("#!/bin/sh\n")
    (own / "scip-demo").chmod(0o755)
    assert outside_path(None, environ) == f"/usr/bin{os.pathsep}{own}"
    assert resolve_outside("scip-demo", None, environ) == (str(own / "scip-demo"), None)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert backend_tools_root({}) == tmp_path / ".local" / "share" / "hypergumbo" / "backends"


@pytest.mark.parametrize("member", [
    {"evil": "->/etc/passwd"}, {"evil": "->../../../out"}, {"d": "->..", "d__x": "through a link"},
])
def test_an_archive_cannot_write_or_point_outside_its_directory(world: World, member) -> None:
    dest = backend_tools_root() / "demo"
    dest.mkdir(parents=True)
    with pytest.raises(SafetyZoneViolation):
        backend_tools_extract(archive(**member), dest)


def test_an_archive_with_a_hard_link_is_refused_and_so_is_a_path_outside(world: World, tmp_path: Path) -> None:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tf:
        info = tarfile.TarInfo("top/hard")
        info.type, info.linkname = tarfile.LNKTYPE, "top/other"
        tf.addfile(info)
    dest = backend_tools_root() / "demo"
    dest.mkdir(parents=True)
    with pytest.raises(SafetyZoneViolation, match="not a file"):
        backend_tools_extract(out.getvalue(), dest)
    for call in (lambda: backend_tools_remove(tmp_path), lambda: backend_tools_write(tmp_path / "x", b"")):
        with pytest.raises(SafetyZoneViolation):
            call()


@pytest.mark.parametrize("system, processor, libc, expected", [
    ("Linux", "x86_64", "glibc", "linux-x64"), ("Linux", "aarch64", "glibc", "linux-arm64"),
    ("Darwin", "arm64", "", "darwin-arm64"), ("Linux", "x86_64", "", None),
    ("Windows", "AMD64", "", None), ("Linux", "riscv64", "glibc", None),
])
def test_the_machines_there_are_downloads_for(monkeypatch, system, processor, libc, expected) -> None:
    monkeypatch.setattr(bi.platform, "system", lambda: system)
    monkeypatch.setattr(bi.platform, "machine", lambda: processor)
    monkeypatch.setattr(bi.platform, "libc_ver", lambda: (libc, ""))
    assert bi.machine() == expected


def test_run_is_a_plain_subprocess(tmp_path: Path) -> None:
    done = bi._run(["/bin/sh", "-c", "echo $WHO"], env={"WHO": "me"}, cwd=tmp_path)
    assert (done.returncode, done.stdout) == (0, "me\n")
