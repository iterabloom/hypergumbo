# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo install-backend``: everything one type-checker backend needs.

A backend has two halves: a hypergumbo package (``hypergumbo-lang-scip-python``)
and a program (``scip-python``). This installs both, and what the program itself
needs when the machine lacks it: Node.js, a JDK, a Rust toolchain.

PRIVATE COPIES. Programs go under :func:`~hypergumbo_core.tool_path
.backend_tools_root`, one directory each, and a small script in its ``bin``
starts each with the environment it needs. The user's ``PATH``, shell files and
own Node.js, Java or Rust are not touched, and a suitable one they have is used
instead of a second copy. ``bin`` is the last place hypergumbo looks, so a
backend the user installed wins over one installed here.

PINNED. What is downloaded is named and hashed here, so a file that changed
since is refused, whoever changed it:

* Node.js, the JDK, coursier and rustup-init: a SHA-256 per platform below;
* the npm indexers: a lockfile with a hash for every package
  (``backend_locks``), installed by ``npm ci``, which refuses a mismatch, with
  ``--ignore-scripts``, so no package runs code while it is installed;
* scip-java: coursier fetches its jars, and each is then compared with
  ``backend_locks/scip-java-0.14.2.sha256``;
* Rust: rustup checks every component against the release's manifest, and the
  manifest is compared with the hash here first.

A hash says the bytes are the ones this version of hypergumbo was released
with. It does not say they were good.

THREE OUTCOMES, kept apart because the caller treats them differently:
installed (or present already); :class:`CannotInstall`, this machine is one the
backend cannot be installed on, which is no failure; :class:`InstallFailed`,
something went wrong, a hash that does not match above all.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import shlex
import shutil
import subprocess  # nosec B404 - npm, rustup-init, coursier and pip, at the user's request
import sys
import urllib.request
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Callable, Mapping, Optional

from . import __version__
from .safety_zones import (
    backend_tools_extract,
    backend_tools_mkdir,
    backend_tools_remove,
    backend_tools_write,
)
from .tool_path import backend_tools_root, neutral_directory, outside_path

NODE_VERSION = "22.23.5"
_NODE_SHA256 = {
    "linux-x64": "c54118104acc524633b5abe106bbf44a53126ec8b4e5fa105cb92b5d7de8a1a1",
    "linux-arm64": "8bd3dc69eee8f3f226315a80d7d1d4faccf217a4c8fae500168ac2e38f3bdba3",
    "darwin-x64": "c53383238206b9ae4db23c5d8a63645e2e753bec8ab51a49cc81939aa64e9422",
    "darwin-arm64": "e7131995759b61a0170b646010d2ad35a5d37b4cb0d471f3e8317eac6f742f3d",
}
#: The oldest Node.js both indexers run on (scip-typescript's is the higher).
MINIMUM_NODE = 18

JDK_RELEASE = "zulu17.70.201-ca-jdk17.0.21.1"
_JDK = {
    "linux-x64": ("linux_x64", "2837aee74267e02106ee6006809bb0de23ccfa43bf5005621517194b79975695"),
    "linux-arm64": ("linux_aarch64", "bf8a41fb9d469e6d645cd64d9bd4726a35d496ff821e812c42046e6fe77b4587"),
    "darwin-x64": ("macosx_x64", "7390536cc1fc2105d26885e0a8f272ebe8e7f975f68dace4c6d0924895cff3ec"),
    "darwin-arm64": ("macosx_aarch64", "098dbf65069d8e0886aaa7f1fd90adc8d8e41e4b80a1bca8d88e308f3c91f97c"),
}
MINIMUM_JDK = 17

#: The Coursier launcher, by the commit that holds it: it runs on any JVM.
_COURSIER_COMMIT = "0b517e90d84ca2397372f3968527ad0f41d33d1d"
COURSIER_URL = f"https://raw.githubusercontent.com/coursier/launchers/{_COURSIER_COMMIT}/coursier"
COURSIER_SHA256 = "3ca246c74dd46225cc9c1e708a06a50529aa0b554cd5bff93324bf5e6fe065a6"

RUSTUP_VERSION = "1.29.3"
_RUSTUP = {
    "linux-x64": ("x86_64-unknown-linux-gnu", "b1c8cb14e30889e7e2999e6b69e62d9e9b9ffc0f4df8180564d306d9680e6c55"),
    "linux-arm64": ("aarch64-unknown-linux-gnu", "9f608c142e0e38a78957d0661ba1dfaf0b6fb37184cfaa4b9a0aa57af6184282"),
    "darwin-x64": ("x86_64-apple-darwin", "bc107f1fb0228de7fa32413c89c1b305cea9cd256e94b01150cd054128145429"),
    "darwin-arm64": ("aarch64-apple-darwin", "63752a1919a3a4793173ec70f8f212621a7ce38ba6a246095984482f4de20f9f"),
}
#: The release the backend's recorded fixtures were made with.
RUST_VERSION = "1.94.0"
RUST_MANIFEST_SHA256 = "aaa177def36e01d539bee6bde95295230b9ce378f81057845db8d0ebe97898ee"

#: Roughly what each backend downloads and leaves on disk when the machine has
#: none of what it needs, in megabytes. Said before anything is fetched.
SIZES_MB = {
    "scip-python": (90, 330), "scip-typescript": (90, 260),
    "scip-java": (340, 470), "rust-analyzer": (250, 690),
}
BACKENDS = tuple(SIZES_MB)


class CannotInstall(Exception):
    """This machine is one the backend cannot be installed on; the message says why."""


class InstallFailed(Exception):
    """The installation went wrong; the message says what."""


def _fetch(url: str) -> bytes:  # pragma: no cover - the network; tests replace it
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310  # nosec B310 - https URLs built here
        body: bytes = response.read()
    return body


def _run(
    argv: "list[str]", *, env: Mapping[str, str], cwd: "str | Path", timeout: float = 1800.0,
) -> "subprocess.CompletedProcess[str]":
    """Run one installer program, its output kept for the error message."""
    return subprocess.run(  # noqa: S603  # nosec B603 - programs this module named
        argv, env=dict(env), cwd=str(cwd), capture_output=True, text=True, timeout=timeout, check=False,
    )


def _checked(argv: "list[str]", what: str, *, env: Mapping[str, str], cwd: "str | Path") -> str:
    """The program's output, or :class:`InstallFailed` with its last lines."""
    try:
        done = _run(argv, env=env, cwd=cwd)
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallFailed(f"{what} did not run: {exc}") from exc
    if done.returncode != 0:
        tail = "\n".join((done.stdout + done.stderr).strip().splitlines()[-12:])
        raise InstallFailed(f"{what} failed (exit {done.returncode}):\n{tail}")
    return done.stdout + done.stderr


def _download(url: str, sha256: str) -> bytes:
    """The file at ``url``, or :class:`InstallFailed` when it is not the pinned one."""
    try:
        data = _fetch(url)
    except OSError as exc:
        raise InstallFailed(f"could not download {url}: {exc}") from exc
    actual = hashlib.sha256(data).hexdigest()
    if actual != sha256:
        raise InstallFailed(
            f"{url} is not the file this version of hypergumbo expects, so it was not used.\n"
            f"  expected SHA-256 {sha256}\n  got              {actual}")
    return data


def machine() -> Optional[str]:
    """``linux-x64`` and its like, or None where nothing here is built for this machine."""
    system = {"Linux": "linux", "Darwin": "darwin"}.get(platform.system())
    processor = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(platform.machine().lower())
    if system is None or processor is None:
        return None
    if system == "linux" and platform.libc_ver()[0] != "glibc":
        return None  # Alpine's musl: none of these programs is built for it
    return f"{system}-{processor}"


def _this_machine(needs: str) -> str:
    here = machine()
    if here is None:
        raise CannotInstall(f"needs {needs}, and there is no download of it for this system")
    return here


def _environment(*first: Path) -> "dict[str, str]":
    """The user's environment, with ``first`` in front of a ``PATH`` that has no relative entry."""
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([*map(str, first), outside_path(None, os.environ)])
    return env


def _first_number(text: str) -> int:
    digits = "".join(c if c.isdigit() else " " for c in text).split()
    return int(digits[0]) if digits else 0


def _answers(program: Optional[str], *arguments: str) -> str:
    """What an installed program prints, or ``""`` when it is missing or fails."""
    if program is None:
        return ""
    try:
        done = _run([program, *arguments], env=_environment(), cwd=neutral_directory(), timeout=60.0)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout + done.stderr if done.returncode == 0 else ""


def _look(name: str) -> Optional[str]:
    """``name`` on the user's ``PATH``, leaving out relative entries."""
    return shutil.which(name, path=outside_path(None, os.environ))


def _look_first(name: str) -> bool:
    """Whether a copy of the user's own is found before the private one."""
    found = _look(name)
    return found is not None and Path(found).parent != backend_tools_root() / "bin"


def _fresh(name: str) -> Path:
    """An empty directory for one program, whatever an earlier attempt left there."""
    home = backend_tools_root() / name
    if home.exists():
        backend_tools_remove(home)
    backend_tools_mkdir(home)
    return home


def _starter(name: str, program: Path, *, first: "tuple[Path, ...]" = (), **variables: Path) -> None:
    """Write ``bin/<name>``, which starts ``program`` with the environment it needs."""
    lines = ["#!/bin/sh", "# Written by `hypergumbo install-backend`."]
    lines += [f"export {key}={shlex.quote(str(value))}" for key, value in variables.items()]
    if first:
        lines.append(f'export PATH={shlex.quote(os.pathsep.join(map(str, first)))}:"$PATH"')
    lines.append(f'exec {shlex.quote(str(program))} "$@"')
    backend_tools_mkdir(backend_tools_root() / "bin")
    backend_tools_write(backend_tools_root() / "bin" / name, ("\n".join(lines) + "\n").encode(), executable=True)


def _node(say: Callable[[str], None]) -> Path:
    """The directory of a Node.js (with npm) new enough for the indexers: the user's, else a private one."""
    node, npm = _look("node"), _look("npm")
    if node and npm and _first_number(_answers(node, "--version")) >= MINIMUM_NODE:
        return Path(node).parent
    private = backend_tools_root() / "node" / "bin"
    if (private / "node").exists() and NODE_VERSION in _answers(str(private / "node"), "--version"):
        return private
    here = _this_machine(f"Node.js {MINIMUM_NODE} or newer")
    say(f"Downloading Node.js {NODE_VERSION}...")
    name = f"node-v{NODE_VERSION}-{here}"
    archive = _download(f"https://nodejs.org/dist/v{NODE_VERSION}/{name}.tar.gz", _NODE_SHA256[here])
    backend_tools_extract(archive, _fresh("node"))
    # scip-typescript is refused when no `node` is found outside the repository.
    _starter("node", private / "node")
    return private


def _lock(name: str) -> str:
    return (files("hypergumbo_core") / "backend_locks" / name).read_text(encoding="utf-8")


def _install_npm_indexer(name: str, say: Callable[[str], None]) -> None:
    node = _node(say)
    lock = _lock(f"{name}.lock.json")
    root = json.loads(lock)["packages"][""]
    home = _fresh(name)
    manifest = {"name": root["name"], "private": True, "dependencies": root["dependencies"]}
    backend_tools_write(home / "package.json", json.dumps(manifest).encode())
    backend_tools_write(home / "package-lock.json", lock.encode())
    say(f"Installing {name} {next(iter(root['dependencies'].values()))}...")
    npm = shutil.which("npm", path=str(node)) or _look("npm") or "npm"
    _checked([npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund"], "npm", env=_environment(node), cwd=home)
    _starter(name, home / "node_modules" / ".bin" / name, first=(node,))


def _jdk(say: Callable[[str], None]) -> Optional[Path]:
    """A private JDK's directory, or None when the user's own is new enough."""
    java, javac = _look("java"), _look("javac")
    version = _answers(java, "-version").partition("version")[2]
    if javac and _first_number(version) >= MINIMUM_JDK:
        return None
    private = backend_tools_root() / "jdk"
    home = private / "Contents" / "Home" if platform.system() == "Darwin" else private
    if _answers(str(home / "bin" / "javac"), "-version"):
        return home
    folder, sha256 = _JDK[_this_machine(f"a JDK, {MINIMUM_JDK} or newer")]
    say("Downloading a JDK (Azul Zulu 17)...")
    archive = _download(f"https://cdn.azul.com/zulu/bin/{JDK_RELEASE}-{folder}.tar.gz", sha256)
    backend_tools_extract(archive, _fresh("jdk"))
    return home if (home / "bin" / "javac").exists() else private


def _check_jars(cache: Path) -> None:
    """Every jar coursier fetched is one of the pinned ones, by name and content."""
    pinned = {name: digest for digest, name in (line.split() for line in _lock("scip-java-0.14.2.sha256").splitlines())}
    jars = sorted(cache.rglob("*.jar"))
    wrong = [jar.name for jar in jars if hashlib.sha256(jar.read_bytes()).hexdigest() != pinned.get(jar.name)]
    if wrong or not jars:
        raise InstallFailed("scip-java's libraries are not the ones this version of hypergumbo expects: "
                            + (", ".join(wrong[:5]) or "none was downloaded"))


def _install_scip_java(say: Callable[[str], None]) -> None:
    from .jvm_proxy import build_environment
    from .scip_java_install import SCIP_JAVA_ARTIFACT, SCIP_JAVA_MAIN_CLASS, SCIP_JAVA_PINNED_VERSION

    jdk = _jdk(say)
    home = _fresh("scip-java")
    cache, launcher = home / "cache", home / "scip-java"
    env = build_environment(_environment(*([jdk / "bin"] if jdk else [])))
    env["COURSIER_CACHE"] = str(cache)
    if jdk:
        env["JAVA_HOME"] = str(jdk)
    say(f"Installing scip-java {SCIP_JAVA_PINNED_VERSION}...")
    backend_tools_write(home / "coursier", _download(COURSIER_URL, COURSIER_SHA256), executable=True)
    # Never --standalone: that packaging breaks the Kotlin indexer (scip_java_install).
    _checked([str(home / "coursier"), "bootstrap", f"{SCIP_JAVA_ARTIFACT}:{SCIP_JAVA_PINNED_VERSION}",
              "--main", SCIP_JAVA_MAIN_CLASS, "-o", str(launcher)], "coursier", env=env, cwd=home)
    _check_jars(cache)
    own = {"JAVA_HOME": jdk} if jdk else {}
    _starter("scip-java", launcher, first=(jdk / "bin",) if jdk else (), COURSIER_CACHE=cache, **own)


def _install_rust_analyzer(say: Callable[[str], None]) -> None:
    from .rust_analyzer_install import install_rust_analyzer

    if _look("rustup"):
        if not install_rust_analyzer(quiet=True):
            raise InstallFailed("your own rustup could not add rust-analyzer")
        return
    target, sha256 = _RUSTUP[_this_machine("Rust")]
    home = _fresh("rust")
    env = _environment()
    env.update(RUSTUP_HOME=str(home / "rustup"), CARGO_HOME=str(home / "cargo"))
    say(f"Installing Rust {RUST_VERSION} with rust-analyzer...")
    _download(f"https://static.rust-lang.org/dist/channel-rust-{RUST_VERSION}.toml", RUST_MANIFEST_SHA256)
    installer = home / "rustup-init"
    backend_tools_write(installer, _download(
        f"https://static.rust-lang.org/rustup/archive/{RUSTUP_VERSION}/{target}/rustup-init", sha256), executable=True)
    _checked([str(installer), "-y", "--no-modify-path", "--profile", "minimal", "--default-toolchain", RUST_VERSION,
              "-c", "rust-analyzer", "-c", "rust-src"], "rustup", env=env, cwd=home)
    cargo = home / "cargo" / "bin"
    _starter("rust-analyzer", cargo / "rust-analyzer", first=(cargo,),
             RUSTUP_HOME=home / "rustup", CARGO_HOME=home / "cargo")


@dataclass(frozen=True)
class _Backend:
    """How one backend is looked for and installed."""

    has_package: Callable[[], bool]
    has_program: Callable[..., bool]
    install_program: Callable[[Callable[[str], None]], None]
    private: "tuple[str, ...]"


def _backend(name: str) -> _Backend:
    from . import rust_analyzer_install, scip_java_install, scip_python_install, scip_typescript_install

    if name == "scip-python":
        return _Backend(scip_python_install.is_scip_python_integration_installed,
                        scip_python_install.is_scip_python_available,
                        lambda say: _install_npm_indexer(name, say), (name,))
    if name == "scip-typescript":
        return _Backend(scip_typescript_install.is_scip_typescript_integration_installed,
                        scip_typescript_install.is_scip_typescript_available,
                        lambda say: _install_npm_indexer(name, say), (name,))
    if name == "scip-java":
        return _Backend(scip_java_install.is_scip_java_integration_installed,
                        scip_java_install.is_scip_java_available, _install_scip_java, (name,))
    return _Backend(rust_analyzer_install.is_rust_analyzer_integration_installed,
                    rust_analyzer_install.is_rust_analyzer_available, _install_rust_analyzer, ("rust",))


def is_backend_installed(name: str, *, repo_root: Optional[Path] = None) -> bool:
    """Whether both halves are here, the program outside ``repo_root``."""
    backend = _backend(name)
    return backend.has_package() and backend.has_program(repo_root=repo_root)


def install_backend(name: str, say: Callable[[str], None]) -> None:
    """Install what is missing of ``name``'s two halves.

    Raises :class:`CannotInstall` or :class:`InstallFailed`. The program comes
    first: where it cannot be installed, the package would be of no use.
    """
    backend = _backend(name)
    if not backend.has_program():
        backend.install_program(say)
        if not backend.has_program():
            raise InstallFailed(
                f"{name} was installed, but {_look(name) or name} does not answer --version"
                + ("; it comes first on your PATH, so remove or repair it" if _look_first(name) else ""))
    if not backend.has_package():
        say(f"Installing hypergumbo-lang-{name} {__version__}...")
        _checked([sys.executable, "-m", "pip", "install", f"hypergumbo-lang-{name}=={__version__}"],
                 "pip", env=os.environ, cwd=neutral_directory())


def remove_backend(name: str) -> bool:
    """Delete the private copy of ``name``'s program; False when hypergumbo installed none.

    Node.js and the JDK go with the last program that used them. The hypergumbo
    package stays: without its program it does nothing.
    """
    root = backend_tools_root()
    starter = root / "bin" / name
    if not starter.exists():
        return False
    gone = [root / part for part in _backend(name).private]
    left = {other for other in BACKENDS if other != name and (root / "bin" / other).exists()}
    if not left & {"scip-python", "scip-typescript"}:
        gone.append(root / "node")
    if "scip-java" not in left:
        gone.append(root / "jdk")
    for directory in gone:
        if directory.exists():
            backend_tools_remove(directory)
    backend_tools_remove(starter if left else root)
    return True
