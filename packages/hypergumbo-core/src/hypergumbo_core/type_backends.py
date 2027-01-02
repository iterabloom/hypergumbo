# SPDX-License-Identifier: AGPL-3.0-or-later
"""What hypergumbo knows of each type-checker backend, in one place.

A type-checker backend runs another project's indexer (scip-go, rust-analyzer)
and adds what it says to the built-in analyzer's map. Its code is an optional
package, which core cannot import, and core still has to name it: to offer it
to ``--backend``, to install it, to ask before it runs the repository's code,
to key the results cache. :data:`TYPE_BACKENDS` is the one list of them. Each
entry is a :class:`TypeBackend`, and every other list in core is made from it,
so adding a backend edits this table and no other.

WHAT FOLLOWS FROM THE PROGRAM'S NAME. ``scip-go`` is what ``--backend`` and
``install-backend`` are given and what the indexer calls itself in the index it
writes; ``scip_go`` is the analyzer's registration name, the pass id of its run
and its key in a config file or the trust store; ``HYPERGUMBO_SCIP_GO`` is its
environment variable; ``hypergumbo_lang_scip_go`` is its package.

WHAT A BACKEND MAY RUN. ``runs_code`` is ``None`` for an indexer that only
reads the repository. Such a backend is on by default and is switched like any
preference (ADR-0045 ruling 5). Otherwise it is a :class:`RunsCode`, which says
what would run and holds the check that answers for one repository: the backend
is then a trust grant (flag > environment > recorded grant), off until somebody
says yes, and :mod:`.backend_consent` asks. Some indexers run the repository's
code only in some repositories: scip-clang starts the compilers that the
compile database names, and those may lie inside the repository. That one sets
``only_where_found``: where the check finds nothing, nothing would run, and the
backend is on without a question.

WHAT IS NOT HERE. How the indexer is started and how its index is translated is
the package's, through :mod:`.backend_runner`. The wrapper that launches it is
in :mod:`.safety_zones`, one for each backend, because what each launch may
touch is a separate claim.

The functions below import the modules they ask when they are called: those
modules read this table while they load.
"""
from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, FrozenSet, Optional, Tuple

#: What turns every type backend off, whatever the repository's language.
OFF_FLAGS: FrozenSet[str] = frozenset({"tree-sitter", "tree_sitter", "default"})


@dataclass(frozen=True)
class RunsCode:
    """That an indexer runs the analysed repository's code, and when.

    ``found`` says what in a repository it would be used on (``"a Maven
    build"``), or ``None`` when there is nothing. ``target`` and ``runs``
    complete the question a person is asked: to analyse *target* precisely,
    hypergumbo would run *runs*. ``revoking`` are the files whose change
    withdraws a recorded yes, ``advisory`` those shown beside them.
    """

    found: Callable[[Path], Optional[str]]
    target: str
    runs: str
    briefly: str
    revoking: Tuple[str, ...]
    advisory: Tuple[str, ...] = ()
    digest: Optional[Callable[[Path], str]] = None
    only_where_found: bool = False


@dataclass(frozen=True)
class TypeBackend:
    """One type-checker backend (see the module docstring).

    ``reads`` names its languages to a person, ``languages`` to the registry.
    ``beside`` are the built-in analyzers whose records its own are merged
    with. ``missing`` answers ``None`` when the program is usable from outside
    the repository, else why not. ``steps`` are the instructions for
    installing it by hand, ``install`` does it, and ``download_mb`` is
    what that downloads and leaves on disk. ``needs`` are the private
    toolchains it shares with others, ``home`` its own folder.
    """

    program: str
    reads: str
    languages: Tuple[str, ...]
    beside: Tuple[str, ...]
    missing: Callable[[Optional[Path]], Optional[str]]
    steps: Callable[[], str]
    install: Callable[[Callable[[str], None]], None]
    download_mb: Tuple[int, int]
    needs: Tuple[str, ...] = ()
    home: str = ""
    runs_code: Optional[RunsCode] = None
    #: Its index run starts programs with the repository as their working
    #: directory, so the repository's own config file may not switch it.
    starts_programs_in_project: bool = False
    #: Further spellings ``--backend`` accepts for it, and for turning it off.
    also_on: FrozenSet[str] = frozenset()
    also_off: FrozenSet[str] = frozenset()
    #: Its indexes leave the position encoding unset and count UTF-16 units.
    counts_utf16: bool = False
    #: Its package hands over what the index says at each place a name is used
    #: (``AnalysisResult.site_references``, read by ``linkers.site_resolution``).
    gives_sites: bool = False
    #: What an index run takes for a megabyte of source, in MB: an upper bound
    #: where it was measured (scip-python, scip-typescript), else the default.
    memory_mb_per_mb: int = 260
    #: The files of its index it covers, when the indexer also reads others.
    suffixes: Tuple[str, ...] = ()

    @property
    def name(self) -> str:
        """The analyzer's registration name and its run's pass id."""
        return self.program.replace("-", "_")

    @property
    def variable(self) -> str:
        """The environment variable that switches it."""
        return f"HYPERGUMBO_{self.name.upper()}"

    @property
    def package(self) -> str:
        """The import name of the package that holds its code."""
        return f"hypergumbo_lang_{self.name}"

    @property
    def on_flags(self) -> FrozenSet[str]:
        return frozenset({self.program, self.name}) | self.also_on

    @property
    def off_flags(self) -> FrozenSet[str]:
        return OFF_FLAGS | self.also_off

    def has_package(self) -> bool:
        """Whether its package can be imported (nothing is imported)."""
        return importlib.util.find_spec(self.package) is not None

    def has_program(self, repo_root: Optional[Path] = None) -> bool:
        """Whether its program answers, found outside ``repo_root``."""
        return self.missing(repo_root) is None

    def on_by_default(self, repo_root: Optional[Path]) -> bool:
        """Whether it is used when nobody said anything: when it runs none of
        ``repo_root``'s code. Without a repository the answer is for any."""
        if self.runs_code is None:
            return True
        return (self.runs_code.only_where_found and repo_root is not None
                and self.runs_code.found(repo_root) is None)


_NO_ANSWER = "the probe did not answer"


def _rust_missing(repo_root: Optional[Path]) -> Optional[str]:
    from . import rust_analyzer_install, tool_probe

    if rust_analyzer_install.is_rust_analyzer_available(repo_root=repo_root):
        return None
    return tool_probe.unavailable_reason("rust-analyzer", timeout=5.0, repo_root=repo_root) or _NO_ANSWER


def _go_missing(repo_root: Optional[Path]) -> Optional[str]:
    from . import scip_go_install

    if scip_go_install.is_scip_go_available(repo_root=repo_root):
        return None
    return scip_go_install.scip_go_unavailable_reason(repo_root=repo_root) or _NO_ANSWER


def _java_missing(repo_root: Optional[Path]) -> Optional[str]:
    from . import scip_java_install, tool_probe

    if scip_java_install.is_scip_java_available(repo_root=repo_root):
        return None
    return tool_probe.unavailable_reason("scip-java", timeout=60.0, repo_root=repo_root) or _NO_ANSWER


def _python_missing(repo_root: Optional[Path]) -> Optional[str]:
    from . import scip_python_install, tool_probe

    if scip_python_install.is_scip_python_available(repo_root=repo_root):
        return None
    return tool_probe.unavailable_reason("scip-python", timeout=5.0, repo_root=repo_root) or _NO_ANSWER


def _typescript_missing(repo_root: Optional[Path]) -> Optional[str]:
    from . import scip_typescript_install

    if scip_typescript_install.is_scip_typescript_available(repo_root=repo_root):
        return None
    return scip_typescript_install.scip_typescript_unavailable_reason(repo_root=repo_root) or _NO_ANSWER


def _rust_steps() -> str:
    from .install_steps import rust_analyzer_install_steps

    return rust_analyzer_install_steps()


def _go_steps() -> str:
    from .install_steps import scip_go_install_steps

    return scip_go_install_steps()


def _java_steps() -> str:
    from .install_steps import scip_java_install_steps

    return scip_java_install_steps()


def _python_steps() -> str:
    from .install_steps import scip_python_install_steps

    return scip_python_install_steps()


def _typescript_steps() -> str:
    from .install_steps import scip_typescript_install_steps

    return scip_typescript_install_steps()


def _install_rust(say: Callable[[str], None]) -> None:
    from .backend_install import install_rust_analyzer_program

    install_rust_analyzer_program(say)


def _install_go(say: Callable[[str], None]) -> None:
    from .backend_install import install_scip_go_program

    install_scip_go_program(say)


def _install_java(say: Callable[[str], None]) -> None:
    from .backend_install import install_scip_java_program

    install_scip_java_program(say)


def _install_python(say: Callable[[str], None]) -> None:
    from .backend_install import install_npm_indexer

    install_npm_indexer("scip-python", say)


def _install_typescript(say: Callable[[str], None]) -> None:
    from .backend_install import install_npm_indexer

    install_npm_indexer("scip-typescript", say)


def _rust_found(repo_root: Path) -> Optional[str]:
    from .rust_analyzer_install import finds_a_cargo_project

    return "Rust code" if finds_a_cargo_project(repo_root) else None


#: The build files scip-java looks for at the repository root, per tool.
_JVM_BUILDS = (
    ("Maven", ("pom.xml",)),
    ("Gradle", ("build.gradle", "build.gradle.kts", "settings.gradle", "settings.gradle.kts")),
)


def _jvm_build_found(repo_root: Path) -> Optional[str]:
    """The build at the root, when there is Java or Kotlin to read."""
    from .discovery import find_files

    for tool, names in _JVM_BUILDS:
        if any((repo_root / name).is_file() for name in names):
            source = next(iter(find_files(repo_root, ["*.java", "*.kt"])), None)
            return f"a {tool} build" if source is not None else None
    return None


def _jvm_build_digest(repo_root: Path) -> str:
    from .backend_trust import jvm_build_digest

    return jvm_build_digest(repo_root)


TYPE_BACKENDS: Tuple[TypeBackend, ...] = (
    TypeBackend(
        program="rust-analyzer", reads="Rust", languages=("rust",), beside=("rust",),
        missing=_rust_missing, steps=_rust_steps, install=_install_rust,
        download_mb=(250, 690), home="rust", also_on=frozenset({"scip"}), gives_sites=True,
        runs_code=RunsCode(
            found=_rust_found, target="the Rust here",
            runs="its code as you:\nits build scripts (build.rs) and its proc macros.",
            briefly="its build scripts (build.rs) and proc macros",
            # ``build.rs`` is what executes, and it changes rarely, so a
            # question about it carries information. ``Cargo.toml`` changes with
            # every dependency bump: asking again for that teaches a person to
            # click through the question that matters. Only TOP-LEVEL files are
            # hashed, so nothing here covers a dependency's build script.
            revoking=("build.rs",), advisory=("Cargo.toml",),
        ),
    ),
    TypeBackend(
        program="scip-python", reads="Python", languages=("python",), beside=("python",),
        missing=_python_missing, steps=_python_steps, install=_install_python,
        download_mb=(90, 330), needs=("node",), starts_programs_in_project=True,
        also_on=frozenset({"pyright"}), also_off=frozenset({"ast"}), counts_utf16=True,
    ),
    TypeBackend(
        program="scip-typescript", reads="TypeScript and JavaScript",
        languages=("typescript", "javascript"), beside=("javascript",),
        missing=_typescript_missing, steps=_typescript_steps, install=_install_typescript,
        download_mb=(90, 260), needs=("node",), counts_utf16=True, gives_sites=True,
        memory_mb_per_mb=170,
    ),
    TypeBackend(
        program="scip-go", reads="Go", languages=("go",), beside=("go",),
        missing=_go_missing, steps=_go_steps, install=_install_go,
        download_mb=(125, 360), needs=("go",), starts_programs_in_project=True,
    ),
    TypeBackend(
        program="scip-java", reads="Java and Kotlin", languages=("java", "kotlin"),
        beside=("java", "kotlin"),
        missing=_java_missing, steps=_java_steps, install=_install_java,
        download_mb=(340, 470), needs=("jdk",), counts_utf16=True,
        # The indexer also reads Scala, which the backend does not claim.
        suffixes=(".java", ".kt", ".kts"),
        runs_code=RunsCode(
            found=_jvm_build_found, target="the Java and Kotlin here",
            runs="that build as you:\nits scripts, its plugins, and whatever they download.",
            briefly="its Maven or Gradle build, and every build script and plugin it declares,",
            # What executes is spread over the whole tree: every Gradle script,
            # ``buildSrc`` and the included builds are programs, every
            # ``pom.xml`` names plugins that run, catalogs, properties and
            # wrappers choose what is downloaded. So a change to any such file,
            # anywhere, revokes. This is what a person reads; the matching is
            # ``backend_trust.jvm_build_files``'.
            revoking=(
                "pom.xml", "*.gradle", "*.gradle.kts", "gradle.properties", "gradle/*.versions.toml",
                "gradle/wrapper/*", "gradlew", "gradlew.bat", "mvnw", "mvnw.cmd", ".mvn/**",
                "buildSrc/**", "build-logic/**", "includeBuild(...) directories",
            ),
            digest=_jvm_build_digest,
        ),
    ),
)


def backends_by_name() -> Dict[str, TypeBackend]:
    """Every backend under both of its names: ``scip-go`` and ``scip_go``."""
    return {spelling: one for one in TYPE_BACKENDS for spelling in (one.program, one.name)}


def type_backend(name: str) -> TypeBackend:
    """The backend of that name, in either spelling."""
    return backends_by_name()[name]


def producers_of(analyzer: str) -> list[str]:
    """The built-in ``analyzer`` and the backends that read what it reads.

    A linker that needs records of a language, whoever made them, declares
    this as one clause of its ``depends_on``.
    """
    return [analyzer, *sorted(one.name for one in TYPE_BACKENDS if analyzer in one.beside)]
