# SPDX-License-Identifier: AGPL-3.0-or-later
"""Copy-paste install steps for the backends' external binaries.

``hypergumbo install-backend`` installs all of them. These steps are for the
machines it has no download for (Alpine, Windows, a processor nothing is
built for): :func:`steps_by_hand` gives a backend's. ``install-rust-analyzer``
also prints rust-analyzer's when rustup or the binary is missing.

The SCIP backends run programs hypergumbo does not ship: ``scip-python``
and ``scip-typescript`` (npm packages), ``scip-go`` (a Go program built by
``go install``), ``rust-analyzer`` (a rustup component) and ``scip-java`` (a
Coursier launcher). Where hypergumbo cannot
install one, the next best thing is the exact commands that do, in order,
ready to paste into a terminal, plus a reference page for the reader who
wants the background.

"Exact" is the point, and it is why the steps are computed rather than
fixed. A single canned line was wrong for real machines: ``npm install -g``
fails without root wherever npm's global prefix is ``/usr``; ``rustup
component add`` cannot help a user without rustup; and a binary installed
into a folder that is not on ``PATH`` looks exactly like a binary that is
not installed, because every probe resolves it through ``shutil.which``.
So each renderer looks at the machine first — which of ``npm`` / ``rustup``
resolve, whether ``~/.local/bin`` is on ``PATH``, whether rustup sits in
``~/.cargo/bin`` unseen — and emits only the steps that machine still needs.
The looking is lookups only (``which``, an environment read, one
``Path.is_file``): rendering advice runs no program. So the Go steps cannot
see how old a ``go`` on ``PATH`` is; they name the version scip-go needs.

Choices the steps make, and why:

* An npm indexer goes into ``~/.local`` with ``npm install -g --prefix``,
  which needs no root and puts the binary in ``~/.local/bin`` — the folder
  pipx installs programs into; the steps put it on ``PATH`` when it is not
  there. Both npm indexers are rendered by one function
  (:func:`_npm_indexer_install_steps`); what differs is the package, its
  pinned version and the Node.js it needs.
* Node.js, when absent, comes from nvm at a pinned release: one route that
  needs no root on Linux and macOS and yields a Node new enough for both
  (scip-python requires Node 16 or newer, scip-typescript 0.4.0 Node 18).
* rustup comes from its official installer one-liner, as the Rust book
  gives it.
* scip-go is built by ``go install`` at the pinned version, which puts it in
  ``$GOBIN`` when that is set, else in ``$(go env GOPATH)/bin`` (``~/go/bin``
  with no ``GOPATH`` in the environment). A missing Go is named with its
  download page, not installed: how Go is installed differs by system, and
  the page says how.

* scip-java comes as a launcher Coursier writes into ``~/.local/bin``
  (``coursier bootstrap``, never ``--standalone``: :mod:`.scip_java_install`
  says why). A missing JDK is named, not installed: which JDK a machine
  should carry is the user's call, and the reference says how. Behind a
  proxy (``https_proxy`` or ``http_proxy`` set) the steps end with making a
  truststore that holds the proxy's CA and naming it in
  ``JAVA_TOOL_OPTIONS``: by owner ruling that stays the user's to run,
  since which certificate to trust is theirs to decide.

The commands are POSIX-shell; on Windows the renderers say so and point at
the references instead of pretending.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Callable, Mapping, Optional

from .backend_install import COURSIER_SHA256, COURSIER_URL, MINIMUM_GO
from .scip_go_install import SCIP_GO_BINARY, SCIP_GO_MODULE, SCIP_GO_PINNED_VERSION
from .scip_python_install import (
    SCIP_PYTHON_BINARY,
    SCIP_PYTHON_NPM_PACKAGE,
    SCIP_PYTHON_PINNED_VERSION,
)
from .scip_java_install import (
    SCIP_JAVA_ARTIFACT,
    SCIP_JAVA_BINARY,
    SCIP_JAVA_MAIN_CLASS,
    SCIP_JAVA_PINNED_VERSION,
)
from .scip_typescript_install import (
    SCIP_TYPESCRIPT_BINARY,
    SCIP_TYPESCRIPT_NPM_PACKAGE,
    SCIP_TYPESCRIPT_PINNED_VERSION,
)

#: The nvm release the Node.js steps pin (its README's install one-liner).
NVM_VERSION = "v0.41.0"

SCIP_PYTHON_REFERENCE = "https://github.com/sourcegraph/scip-python#readme"
SCIP_TYPESCRIPT_REFERENCE = "https://github.com/sourcegraph/scip-typescript#readme"
SCIP_GO_REFERENCE = "https://github.com/scip-code/scip-go#readme"
GO_REFERENCE = "https://go.dev/dl/"
NVM_REFERENCE = "https://github.com/nvm-sh/nvm#install--update-script"
RUSTUP_REFERENCE = "https://doc.rust-lang.org/book/ch01-01-installation.html"
SCIP_JAVA_REFERENCE = "https://github.com/scip-code/scip-java#readme"
COURSIER_REFERENCE = "https://get-coursier.io/docs/cli-installation"
JDK_REFERENCE = "https://adoptium.net/installation/"

#: The Coursier launcher, at the commit ``install-backend`` uses.
COURSIER_LAUNCHER_URL = COURSIER_URL

Which = Callable[[str], Optional[str]]


def _on_path(folder: Path, environ: Mapping[str, str]) -> bool:
    """Whether *folder* is one of the entries of ``environ['PATH']``."""
    target = os.path.normpath(folder)
    return any(
        os.path.normpath(os.path.expanduser(entry)) == target
        for entry in environ.get("PATH", "").split(os.pathsep) if entry
    )


def _profile(environ: Mapping[str, str]) -> str:
    """The startup file of the user's shell: zsh's, else bash's."""
    return "~/.zshrc" if Path(environ.get("SHELL", "")).name == "zsh" else "~/.bashrc"


def _render(intro: str, commands: list[str], references: list[str], platform: str) -> str:
    lines = [intro, "", "Paste these commands into a terminal:", ""]
    lines += [f"  {c}" for c in commands]
    if platform == "win32":
        lines += ["", "These commands are for Linux and macOS; on Windows, follow the references."]
    lines += [""] + [f"Reference: {url}" for url in references]
    return "\n".join(lines)


def _npm_indexer_install_steps(
    binary: str,
    npm_package: str,
    version: str,
    reference: str,
    min_node: int,
    *,
    which: Optional[Which],
    environ: Optional[Mapping[str, str]],
    home: Optional[Path],
    platform: Optional[str],
) -> str:
    """The steps that get a working npm-installed indexer onto ``PATH``."""
    resolve = which if which is not None else shutil.which
    env = environ if environ is not None else os.environ
    home_dir = home if home is not None else Path.home()
    found = resolve(binary)
    package = f"{npm_package}@{version}"

    if found is None:
        intro = f"{binary} {version} is not installed, or not on PATH."
    else:
        intro = (f"{found} was found, but `{binary} --version` failed. It runs on "
                 f"Node.js {min_node} or newer; reinstalling it fixes a broken install.")
    commands: list[str] = []
    references = [reference]
    if resolve("npm") is None:
        nvm_dir = "$XDG_CONFIG_HOME/nvm" if env.get("XDG_CONFIG_HOME") else "$HOME/.nvm"
        commands += [
            "# Node.js and npm (nvm installs them without root):",
            f"curl -o- https://raw.githubusercontent.com/nvm-sh/nvm/{NVM_VERSION}/install.sh | bash",
            f'. "{nvm_dir}/nvm.sh"',
            "nvm install --lts",
        ]
        references.append(NVM_REFERENCE)
    commands += [
        f"# {binary}, into ~/.local/bin (no root needed):",
        f'npm install -g --prefix "$HOME/.local" {package}',
    ]
    if not _on_path(home_dir / ".local" / "bin", env):
        commands += [
            "# put ~/.local/bin on PATH, in this terminal and in new ones:",
            'export PATH="$HOME/.local/bin:$PATH"',
            f"echo 'export PATH=\"$HOME/.local/bin:$PATH\"' >> {_profile(env)}",
        ]
    commands += [
        f"# check: this prints {version}",
        f"{binary} --version",
    ]
    return _render(intro, commands, references, platform if platform is not None else sys.platform)


def scip_python_install_steps(
    *,
    which: Optional[Which] = None,
    environ: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
    platform: Optional[str] = None,
) -> str:
    """The steps that get a working ``scip-python`` onto ``PATH`` on this machine."""
    return _npm_indexer_install_steps(
        SCIP_PYTHON_BINARY, SCIP_PYTHON_NPM_PACKAGE, SCIP_PYTHON_PINNED_VERSION,
        SCIP_PYTHON_REFERENCE, 16,
        which=which, environ=environ, home=home, platform=platform,
    )


def scip_typescript_install_steps(
    *,
    which: Optional[Which] = None,
    environ: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
    platform: Optional[str] = None,
) -> str:
    """The steps that get a working ``scip-typescript`` onto ``PATH`` on this machine."""
    return _npm_indexer_install_steps(
        SCIP_TYPESCRIPT_BINARY, SCIP_TYPESCRIPT_NPM_PACKAGE, SCIP_TYPESCRIPT_PINNED_VERSION,
        SCIP_TYPESCRIPT_REFERENCE, 18,
        which=which, environ=environ, home=home, platform=platform,
    )


def scip_go_install_steps(
    *,
    which: Optional[Which] = None,
    environ: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
    platform: Optional[str] = None,
) -> str:
    """The steps that get a working ``scip-go`` onto ``PATH`` on this machine."""
    resolve = which if which is not None else shutil.which
    env = environ if environ is not None else os.environ
    home_dir = home if home is not None else Path.home()
    found = resolve(SCIP_GO_BINARY)
    has_go = resolve("go") is not None
    needed = ".".join(map(str, MINIMUM_GO))

    if found is None:
        intro = f"{SCIP_GO_BINARY} {SCIP_GO_PINNED_VERSION} is not installed, or not on PATH."
    elif not has_go:
        intro = f"{found} was found, but no `go`. {SCIP_GO_BINARY} needs the Go toolchain, {needed} or newer."
    else:
        intro = (f"{found} was found, but `{SCIP_GO_BINARY} --version` failed. "
                 "Building it again fixes a broken install.")
    commands: list[str] = []
    references = [SCIP_GO_REFERENCE]
    if has_go:
        commands.append(f"# Go {needed} or newer is needed; if `go version` prints an older one, "
                        f"update it from {GO_REFERENCE}")
    else:
        commands += [
            f"# Go, {needed} or newer, is needed and was not found (no go on PATH):",
            f"# install it from {GO_REFERENCE}, then open a new terminal.",
        ]
    references.append(GO_REFERENCE)
    commands += [
        f"# {SCIP_GO_BINARY}, into Go's own bin folder (no root needed):",
        f"go install {SCIP_GO_MODULE}/cmd/scip-go@v{SCIP_GO_PINNED_VERSION}",
    ]
    # GOPATH may list several folders; `go install` uses the first.
    gobin, gopath = env.get("GOBIN"), env.get("GOPATH", "").split(os.pathsep)[0]
    folder = Path(gobin) if gobin else (Path(gopath) if gopath else home_dir / "go") / "bin"
    if not _on_path(folder, env):
        written = "$GOBIN" if gobin else "$(go env GOPATH)/bin"
        commands += [
            "# put that folder on PATH, in this terminal and in new ones:",
            f'export PATH="{written}:$PATH"',
            f"echo 'export PATH=\"{written}:$PATH\"' >> {_profile(env)}",
        ]
    commands += [
        f"# check: this prints {SCIP_GO_PINNED_VERSION}",
        f"{SCIP_GO_BINARY} --version",
    ]
    return _render(intro, commands, references, platform if platform is not None else sys.platform)


def rust_analyzer_install_steps(
    *,
    which: Optional[Which] = None,
    environ: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
    platform: Optional[str] = None,
    is_file: Optional[Callable[[Path], bool]] = None,
) -> str:
    """The steps that get a working ``rust-analyzer`` onto ``PATH`` on this machine."""
    resolve = which if which is not None else shutil.which
    env = environ if environ is not None else os.environ
    home_dir = home if home is not None else Path.home()
    exists = is_file if is_file is not None else Path.is_file
    found = resolve("rust-analyzer")

    if found is None:
        intro = "rust-analyzer is not installed, or not on PATH."
    else:
        intro = (f"{found} was found, but `rust-analyzer --version` failed. A rustup "
                 "proxy whose rust-analyzer component is not installed does this.")
    cargo_home = env.get("CARGO_HOME")
    cargo_env = '"$CARGO_HOME/env"' if cargo_home else '"$HOME/.cargo/env"'
    rustup_dir = Path(cargo_home) if cargo_home else home_dir / ".cargo"
    commands: list[str] = []
    if resolve("rustup") is None:
        if exists(rustup_dir / "bin" / "rustup"):
            commands += [
                f"# rustup is installed in {rustup_dir / 'bin'}, which is not on PATH;",
                "# add it, in this terminal and in new ones:",
                f". {cargo_env}",
                f"echo '. {cargo_env}' >> {_profile(env)}",
            ]
        else:
            commands += [
                "# rustup, the Rust toolchain installer (it asks before changing anything):",
                "curl --proto '=https' --tlsv1.2 https://sh.rustup.rs -sSf | sh",
                f". {cargo_env}",
            ]
    commands += [
        "# the rust-analyzer component (or: hypergumbo install-rust-analyzer):",
        "rustup component add rust-analyzer",
        "# check: this prints a version",
        "rust-analyzer --version",
    ]
    return _render(intro, commands, [RUSTUP_REFERENCE], platform if platform is not None else sys.platform)


def scip_java_install_steps(
    *,
    which: Optional[Which] = None,
    environ: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
    platform: Optional[str] = None,
) -> str:
    """The steps that get a working ``scip-java`` launcher onto ``PATH`` on this machine."""
    resolve = which if which is not None else shutil.which
    env = environ if environ is not None else os.environ
    home_dir = home if home is not None else Path.home()
    found = resolve(SCIP_JAVA_BINARY)

    if found is None:
        intro = f"{SCIP_JAVA_BINARY} {SCIP_JAVA_PINNED_VERSION} is not installed, or not on PATH."
    else:
        intro = (f"{found} was found, but `{SCIP_JAVA_BINARY} --version` failed. It "
                 "starts a JVM: a missing or broken `java` does this.")
    commands: list[str] = []
    references = [SCIP_JAVA_REFERENCE]
    if resolve("java") is None and not env.get("JAVA_HOME"):
        commands += [
            "# a JDK, 17 or newer, is needed and was not found (no java on PATH, no",
            "# JAVA_HOME): install one with your package manager or from the reference.",
        ]
        references.append(JDK_REFERENCE)
    coursier = "coursier"
    if resolve("coursier") is None and resolve("cs") is None:
        coursier = "~/.local/bin/coursier"
        commands += [
            "# Coursier, the launcher that fetches scip-java (no root needed):",
            'mkdir -p "$HOME/.local/bin"',
            f'curl -fL {COURSIER_LAUNCHER_URL} -o "$HOME/.local/bin/coursier"',
            f'echo "{COURSIER_SHA256}  $HOME/.local/bin/coursier" | shasum -a 256 -c',
            'chmod +x "$HOME/.local/bin/coursier"',
        ]
        references.append(COURSIER_REFERENCE)
    elif resolve("coursier") is None:
        coursier = "cs"
    commands += [
        f"# {SCIP_JAVA_BINARY}, into ~/.local/bin (never --standalone: it breaks Kotlin):",
        f"{coursier} bootstrap {SCIP_JAVA_ARTIFACT}:{SCIP_JAVA_PINNED_VERSION} "
        f'--main {SCIP_JAVA_MAIN_CLASS} -o "$HOME/.local/bin/{SCIP_JAVA_BINARY}"',
    ]
    if not _on_path(home_dir / ".local" / "bin", env):
        commands += [
            "# put ~/.local/bin on PATH, in this terminal and in new ones:",
            'export PATH="$HOME/.local/bin:$PATH"',
            f"echo 'export PATH=\"$HOME/.local/bin:$PATH\"' >> {_profile(env)}",
        ]
    commands += [
        "# check: this prints a version (the first run fetches scip-java's jars)",
        f"{SCIP_JAVA_BINARY} --version",
    ]
    if any(env.get(name) for name in ("https_proxy", "HTTPS_PROXY", "http_proxy", "HTTP_PROXY")):
        # Owner ruling: the truststore stays manual. A JVM reads no system CA
        # bundle, so a proxy that re-signs HTTPS fails every download the
        # build makes until its certificate is in a truststore the user names.
        store = '"$HOME/.local/share/hypergumbo-cacerts"'
        commands += [
            "# behind a proxy that re-signs HTTPS, the JVM must trust its certificate;",
            "# hypergumbo does not set this up. With the proxy's CA certificate in PROXY-CA.pem:",
            f'cp "$JAVA_HOME/lib/security/cacerts" {store}',
            "keytool -importcert -noprompt -alias proxy-ca -file PROXY-CA.pem "
            f"-keystore {store} -storepass changeit",
            'export JAVA_TOOL_OPTIONS="-Djavax.net.ssl.trustStore=$HOME/.local/share/'
            'hypergumbo-cacerts -Djavax.net.ssl.trustStorePassword=changeit"',
        ]
    return _render(intro, commands, references, platform if platform is not None else sys.platform)


def steps_by_hand(backend: str) -> str:
    """The steps for ``backend``, by its ``--backend`` name."""
    return {
        "scip-python": scip_python_install_steps,
        "scip-typescript": scip_typescript_install_steps,
        "scip-go": scip_go_install_steps,
        "scip-java": scip_java_install_steps,
        "rust-analyzer": rust_analyzer_install_steps,
    }[backend]()
