# SPDX-License-Identifier: AGPL-3.0-or-later
"""Per-repository backend trust grants (ADR-0045 rulings 5-8).

WHAT IS BEING STORED, AND WHY IT IS NOT CONFIGURATION. Enabling the SCIP Rust
backend makes indexing execute the analysed crate's ``build.rs`` and proc
macros as the invoking user. That decision is per-repository.
``export HYPERGUMBO_RUST_ANALYZER=1`` from a shell profile persists it, but
GLOBALLY: it opts in every Rust repository the user will ever analyse,
including ones cloned specifically to audit or triage (WI-sobig), so it has
the wrong scope for a durable answer.

Configuration was not the answer either, and that is ADR-0045's central
ruling: ``$XDG_CONFIG_HOME`` is a directory people deliberately sync between
machines and commit to dotfiles repositories. That portability is the entire
point of it and is disqualifying for a grant of code execution — a synced
``rust_analyzer = true`` is the global environment variable again, reached by
a nicer route. So grants live under ``$XDG_STATE_HOME`` ("state that persists
but is not configuration"), which is also where direnv keeps its equivalent.

KEYED BY RESOLVED ABSOLUTE PATH — deliberately NOT by ADR-0013's
repo-fingerprint (remote URL + first commit SHA). That key exists so multiple
checkouts SHARE a cache, which is right for a cache and exactly wrong here: two
clones of one remote can have entirely different working trees, and it is the
tree whose ``build.rs`` runs. Paths are resolved so the same tree reached
through a symlink cannot acquire a second, divergent decision.

A DECLINE IS A DECISION. ``read_decision`` returns ``None`` for "never asked"
and a ``TrustDecision`` with ``granted=False`` for "asked and said no" — the
same three-valued discipline :mod:`hypergumbo_core.backend_selection` uses, and
for the same reason: a consumer that cannot tell absence from refusal will keep
asking someone who has already answered, and this project has already written
down (``TestRustAnalyzerDisclosureRespectsTheGate``) that a prompt firing when
it is moot trains people to skim the one that matters.

A CHANGED ``build.rs`` REVOKES; A CHANGED ``Cargo.toml`` DOES NOT (ADR-0045
OQ1). The split is the substance:
``build.rs`` is the file that actually EXECUTES during indexing and it changes
rarely, so a prompt about it carries information, while ``Cargo.toml`` churns
with routine dependency bumps and re-prompting on that is how a person learns
to click through the prompt that matters. Revocation is applied inside
:func:`read_decision` rather than at each call site, because a consumer that
had to remember the check would eventually forget, and forgetting fails OPEN.

HONEST LIMIT: only TOP-LEVEL manifests are hashed, so no form of this
protects against a *dependency's* build script.
It catches tampering with this project's own build script, and nothing else.

THE FILES ARE THE BACKEND'S (:func:`manifests_of`). The paragraphs above are
the Rust backend's pair. The scip-java backend runs a Maven or Gradle build,
and what executes there is spread over the tree: every Gradle script and
``pom.xml`` of a multi-project build, ``buildSrc``, the included builds, the
version catalogs, ``gradle.properties``, the wrappers and ``.mvn``. A change
to any of them, anywhere in the tree, revokes; none is advisory
(:func:`jvm_build_files` walks the tree, ``_SCIP_JAVA_REVOKING_BUILD_FILES``
says why ``pom.xml`` is among them). What stays unwatched there: an
included build OUTSIDE the repository (``includeBuild("../x")``), one named
through a variable rather than a string literal, the build tool's own
caches (``~/.m2``, ``~/.gradle``: an init script in ``~/.gradle/init.d``
runs too), and the dependencies the build downloads.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

from .safety_zones import user_state_write
from .user_config import backends_executing_analysed_code

#: Files whose change REVOKES a grant (ADR-0045 OQ1). ``build.rs`` is the
#: file that actually EXECUTES during
#: indexing and it changes rarely, so a prompt about it carries information.
#: ``Cargo.toml`` is deliberately NOT here — it churns with routine dependency
#: bumps, and re-prompting on that is how a person learns to click through the
#: prompt that matters (the reasoning this project already wrote down in
#: ``TestRustAnalyzerDisclosureRespectsTheGate``).
#:
#: HONEST LIMIT: only TOP-LEVEL manifests are hashed, so no form of this
#: protects against a *dependency's* build script.
#: It catches tampering with this project's own build script, and nothing else.
_REVOKING_MANIFESTS = ("build.rs",)

#: Hashed and reported, but never revoking — a changed ``Cargo.toml`` is worth
#: seeing on ``--show`` and is not worth interrupting a run for.
_ADVISORY_MANIFESTS = ("Cargo.toml",)

#: The scip-java backend runs the project's Maven or Gradle build. What
#: EXECUTES there is spread over the whole tree: every Gradle script of a
#: multi-project build, ``buildSrc`` and the included builds
#: (``build-logic``) are programs; every ``pom.xml`` of a multi-module build
#: names plugins that run (an ``exec`` plugin bound to the compile phase runs
#: any command); version catalogs and ``gradle.properties`` choose what is
#: downloaded and how the JVM starts; the wrappers choose which build tool
#: is downloaded and run; ``.mvn`` loads extensions into Maven and sets its
#: JVM. So a change to ANY such file, anywhere in the tree, revokes
#: (:func:`jvm_build_files` says how the tree is walked). ``pom.xml`` revokes
#: although it changes with every dependency bump: it is the file that says
#: what runs, and with the plugin list inside it there is no quieter file to
#: watch instead. Each entry is matched anywhere in the tree, not only at the
#: top. The tuple is what a person reads on ``--show``: it is never handed to
#: ``find_files`` (:func:`jvm_build_files` does the matching), and its last
#: entry is prose.
_SCIP_JAVA_REVOKING_BUILD_FILES = (
    "pom.xml", "*.gradle", "*.gradle.kts", "gradle.properties", "gradle/*.versions.toml",
    "gradle/wrapper/*", "gradlew", "gradlew.bat", "mvnw", "mvnw.cmd", ".mvn/**",
    "buildSrc/**", "build-logic/**", "includeBuild(...) directories",
)

#: Per backend: (revoking files, advisory files). A backend not listed here
#: has the Rust pair, the store's original and only one before scip-java.
_MANIFESTS_BY_BACKEND: Dict[str, "tuple[tuple[str, ...], tuple[str, ...]]"] = {
    "scip_java": (_SCIP_JAVA_REVOKING_BUILD_FILES, ()),
}


def manifests_of(backend: str) -> "tuple[tuple[str, ...], tuple[str, ...]]":
    """``(revoking, advisory)`` for ``backend``'s grant, as a person reads them.

    For Rust these are the top-level files hashed; for scip-java the
    patterns :func:`jvm_build_files` matches anywhere in the tree.
    """
    return _MANIFESTS_BY_BACKEND.get(backend, (_REVOKING_MANIFESTS, _ADVISORY_MANIFESTS))


#: A JVM build file wherever it sits.
_JVM_BUILD_NAMES = frozenset({
    "pom.xml", "gradle.properties", "gradlew", "gradlew.bat", "mvnw", "mvnw.cmd",
})
_JVM_BUILD_SUFFIXES = (".gradle", ".gradle.kts")
#: Directories every file under which belongs to the build.
_JVM_BUILD_DIRS = frozenset({"buildSrc", "build-logic", ".mvn"})
#: Directories never walked: version control, and what a build or a package
#: manager writes. A build rewrites its outputs on every run (the backend's
#: own goals begin with ``clean``), so watching them would revoke the grant
#: each time it was used.
_JVM_PRUNED_DIRS = frozenset({
    ".git", ".hg", ".svn", "build", "target", ".gradle", ".kotlin", "node_modules",
})
#: ``includeBuild("path")`` / ``includeBuild 'path'`` in a settings script.
_INCLUDE_BUILD = re.compile(r"""includeBuild\s*\(?\s*["']([^"'\n]+)["']""")


def _included_builds(root: Path, settings: "list[Path]") -> "set[Path]":
    """The directories inside ``root`` that ``settings`` scripts include as builds."""
    found = set()
    for script in settings:
        text = script.read_text(encoding="utf-8", errors="replace")
        for target in _INCLUDE_BUILD.findall(text):
            directory = Path(os.path.normpath(script.parent / target))
            if directory == root or root in directory.parents:
                found.add(directory)
    return found


def jvm_build_files(repo_root: Path) -> "list[str]":
    """Sorted POSIX paths, relative to ``repo_root``, of every file the build reads as build.

    One ``os.walk`` from the root, symlinks NOT followed. A file is a build
    file when its name is in ``_JVM_BUILD_NAMES``, ends in ``.gradle`` or
    ``.gradle.kts``, is a ``*.versions.toml`` in a ``gradle`` directory, sits
    in a ``gradle/wrapper`` directory, or lies anywhere under ``buildSrc``,
    ``build-logic``, ``.mvn`` or a directory a settings script includes with
    ``includeBuild``. A symlinked directory is listed by its own path (its
    target string goes into the digest) and not entered. Directories in
    ``_JVM_PRUNED_DIRS`` are not entered at any depth, so outputs under
    ``buildSrc/build`` are skipped too.

    The repository's ignore rules are NOT applied: an ignored file in the
    working tree (a local ``gradle.properties``) is still read by the build,
    so excluding it would leave a file that runs unwatched. Pruning the
    output directories by name is what keeps the walk off what builds write.
    """
    root = Path(repo_root).resolve()
    walked: "list[tuple[Path, list[str], list[str]]]" = []
    for current, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _JVM_PRUNED_DIRS]
        walked.append((Path(current), list(dirs), files))
    settings = [
        here / name for here, _, files in walked for name in files
        if name in ("settings.gradle", "settings.gradle.kts")
    ]
    included = _included_builds(root, settings)
    chosen = []
    for here, dirs, files in walked:
        rel_dir = here.relative_to(root)
        parts = rel_dir.parts
        whole = any(part in _JVM_BUILD_DIRS for part in parts) or any(
            here == d or d in here.parents for d in included)
        in_gradle = bool(parts) and parts[-1] == "gradle"
        in_wrapper = parts[-2:] == ("gradle", "wrapper")
        for name in files:
            if (whole or in_wrapper or name in _JVM_BUILD_NAMES
                    or name.endswith(_JVM_BUILD_SUFFIXES)
                    or (in_gradle and name.endswith(".versions.toml"))):
                chosen.append((rel_dir / name).as_posix())
        for name in dirs:
            if (here / name).is_symlink() and (whole or name in _JVM_BUILD_DIRS):
                chosen.append((rel_dir / name).as_posix())
    return sorted(chosen)


def _jvm_build_digest(repo_root: Path) -> str:
    """Digest of every JVM build file's relative path and content, in sorted order.

    Never empty, unlike :func:`_digest_of`: a tree with no build file has a
    digest too, so a build script that appears after the grant revokes it.
    A symlink contributes its target string, and, when it reaches a file,
    that file's bytes; a dangling one contributes its target string alone.
    """
    root = Path(repo_root).resolve()
    hasher = hashlib.sha256(b"jvm-build-files:1\0")
    for rel in jvm_build_files(root):
        path = root / rel
        body = b"link:" + os.readlink(path).encode("utf-8") + b"\0" if path.is_symlink() else b""
        if path.is_file():
            body += path.read_bytes()
        hasher.update(rel.encode("utf-8") + b"\0" + str(len(body)).encode() + b"\0" + body)
    return hasher.hexdigest()


def _build_digest(repo_root: Path, backend: str) -> str:
    """The revoking digest for ``backend``: the JVM tree walk, or the Rust top-level files."""
    if backend == "scip_java":
        return _jvm_build_digest(repo_root)
    return _digest_of(repo_root, manifests_of(backend)[0])

_STORE_DIRNAME = "trust.d"


@dataclass(frozen=True)
class TrustDecision:
    """One recorded answer about one backend on one repository path."""

    backend: str
    #: The EFFECTIVE answer: a grant whose ``build.rs`` has changed reports
    #: ``False`` here, because that change is revoking (ADR-0045 OQ1).
    #: ``recorded_grant`` keeps what was actually written down, so a
    #: caller can tell "you said no" from "you said yes and the build script
    #: then changed" — two very different things to show a person.
    granted: bool
    repo_path: str
    build_digest: str
    advisory_digest: str
    #: ``build.rs`` differs from the grant. REVOKING (ADR-0045 ruling 7 as
    #: amended).
    build_changed: bool = False
    #: ``Cargo.toml`` differs. Reported, never revoking.
    advisory_changed: bool = False
    #: What was written down, before revocation is applied.
    recorded_grant: bool = False


def trust_store_root(
    environ: Optional[Mapping[str, str]] = None,
    home: Optional[Path] = None,
) -> Path:
    """``$XDG_STATE_HOME/hypergumbo/trust.d``, or the XDG default.

    Separate from :func:`hypergumbo_core.user_config.user_config_path` on
    purpose; a test asserts the two do not nest, so that a later tidy-up
    cannot quietly move grants into the portable directory.
    """
    env = os.environ if environ is None else environ
    base = env.get("XDG_STATE_HOME")
    root = Path(base) if base else (home or Path.home()) / ".local" / "state"
    return root / "hypergumbo" / _STORE_DIRNAME


def _repo_key(repo_root: Path) -> str:
    """Stable filename for a repository PATH.

    Hashed rather than path-escaped so the store stays a flat directory of
    fixed-length names — a path with separators, spaces or non-UTF-8 bytes
    would otherwise have to be encoded, and every encoding scheme has a
    collision story. The readable path is kept INSIDE the record.
    """
    resolved = str(Path(repo_root).resolve())
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:16]


def _digest_of(repo_root: Path, names: "tuple[str, ...]") -> str:
    """Digest of ``names`` under ``repo_root``, or ``""`` if none are present.

    The empty string is a meaningful value rather than a missing one: a
    repository with no build script has nothing for the hash to protect, so a
    later "changed" report about it would be pure noise.
    """
    hasher = hashlib.sha256()
    found = False
    for name in names:
        candidate = Path(repo_root) / name
        if not candidate.is_file():
            continue
        found = True
        hasher.update(name.encode("utf-8"))
        hasher.update(candidate.read_bytes())
    return hasher.hexdigest() if found else ""


def _record_path(repo_root: Path, environ: Optional[Mapping[str, str]]) -> Path:
    return trust_store_root(environ=environ) / f"{_repo_key(repo_root)}.json"


def record_decision(
    repo_root: Path,
    backend: str,
    granted: bool,
    *,
    environ: Optional[Mapping[str, str]] = None,
) -> TrustDecision:
    """Record a grant or a decline for ``backend`` on ``repo_root``.

    Refuses any backend that does not DECLARE ``executes_analysed_code`` on
    its registration (ruling 5; ADR-0057 §10 puts the bit on the
    declaration): such a backend's opt-in is an ordinary
    preference and belongs in the config file. Accepting it here would give
    one setting two homes. An unregistered name is refused the same way —
    the message names the backends the store does accept, so a typo is
    visible rather than silently recorded.
    """
    executing = backends_executing_analysed_code()
    if backend not in executing:
        accepted = ", ".join(sorted(executing)) or "none registered"
        raise ValueError(
            f"backend {backend!r} does not execute analysed-repository code, "
            f"so its opt-in is a preference and belongs in hypergumbo's "
            f"configuration file, not the trust store (backends that declare "
            f"executes_analysed_code: {accepted}).",
        )
    resolved = Path(repo_root).resolve()
    advisory = manifests_of(backend)[1]
    decision = TrustDecision(
        backend=backend,
        granted=granted,
        recorded_grant=granted,
        repo_path=str(resolved),
        build_digest=_build_digest(resolved, backend),
        advisory_digest=_digest_of(resolved, advisory),
    )
    path = _record_path(resolved, environ)
    existing = _load_record(path)
    existing[backend] = {
        "granted": decision.recorded_grant,
        "repo_path": decision.repo_path,
        "build_digest": decision.build_digest,
        "advisory_digest": decision.advisory_digest,
    }
    # 0o600: the grant is the user's own, and nothing else on the machine has
    # business reading which repositories they have agreed to execute.
    user_state_write(path, json.dumps(existing, indent=2, sort_keys=True), private=True)
    return decision


def _load_record(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        loaded: Dict[str, Any] = dict(
            json.loads(path.read_text(encoding="utf-8")),
        )
        return loaded
    except (json.JSONDecodeError, OSError):  # pragma: no cover - corrupt store
        # A corrupt store must read as NO DECISION, never as a grant.
        return {}


def read_decision(
    repo_root: Path,
    backend: str,
    *,
    environ: Optional[Mapping[str, str]] = None,
) -> Optional[TrustDecision]:
    """The recorded decision, or ``None`` when none was ever made.

    ``None`` and ``granted=False`` are different answers; see the module
    docstring on why collapsing them makes the opt-in nudge unable to stop.
    """
    resolved = Path(repo_root).resolve()
    entry = _load_record(_record_path(resolved, environ)).get(backend)
    if entry is None:
        return None
    recorded_build = str(entry.get("build_digest", ""))
    recorded_adv = str(entry.get("advisory_digest", ""))
    advisory = manifests_of(backend)[1]
    build_changed = bool(recorded_build) and recorded_build != _build_digest(resolved, backend)
    recorded_grant = bool(entry.get("granted", False))
    return TrustDecision(
        backend=backend,
        # The revocation is applied HERE, at the one place every consumer
        # reads through, rather than at each caller. A gate that had to
        # remember to check build_changed itself is a gate that eventually
        # forgets — and forgetting fails OPEN, executing a build script the
        # user never approved.
        granted=recorded_grant and not build_changed,
        recorded_grant=recorded_grant,
        repo_path=str(entry.get("repo_path", str(resolved))),
        build_digest=recorded_build,
        advisory_digest=recorded_adv,
        build_changed=build_changed,
        advisory_changed=bool(recorded_adv) and recorded_adv != _digest_of(
            resolved, advisory,
        ),
    )
