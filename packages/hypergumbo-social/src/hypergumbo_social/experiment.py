# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``dead-code-before-after`` experiment behind ``social evidence dead-code``.

ADR-0069 section 9: the expensive part of a contribution is an investigation
someone has already done, so the rest should cost one command. This module
does what the first bakeoff did by hand: run ``hypergumbo dead-code-maybe`` on
one repository twice, without and with one assertion installed, and report
which candidates the assertion removed and which it added.

HOW THE TWO RUNS DIFFER BY ONE FILE AND NOTHING ELSE. Each run gets a
temporary ``XDG_CONFIG_HOME`` whose catalogue home is a copy of the user's own
(every ``<family>.d`` channel and file, minus the ``social/`` directory, which
holds the signing key and is not a catalogue). The copy leaves out the file
``pull`` would install for this assertion, if the user has it; the second run
adds it back exactly as ``pull`` installs it (``families.community_text``,
named by ``pull.installed_name``). The user's real catalogue home is never
written, and every write here goes through core's ``tmp_artifact`` wrappers,
which name the zone and, for a copied or written file, refuse a destination
outside the system's temporary directory. The results cache is the user's own: its key covers the channel
files, so the two runs cannot share an entry by mistake.

The command runs in a child process (``python -m hypergumbo_core``) so that
environment variables and core's in-process caches of catalogue files cannot
carry over from one run to the other. ``runner`` is injectable; the tests use a
fake one, since a real analysis takes seconds to minutes.

WHAT COMES BACK is the candidate lists, not a judgement: which removed
candidates were really dead is for the person or agent running it to decide,
and :mod:`hypergumbo_social.cli` asks.

WITHOUT THE COMMUNITY FILES (``social dead-code``). :func:`without_community`
runs the same command twice on two copies of the catalogue home, one with
every file that declares ``provenance: community`` left out of the channels
and one as it is, so a user sees what everything they pulled and have not
vouched for changes. The tier is the file's own line, the test core's loaders
and ``--no-default-overlays`` apply, so a pulled file the user vouched for (by
deleting that line) stays in both runs, as theirs. Core's own
``community_frameworks_together`` answers part of this inside one run, for
definition-based framework rows; a real second run also covers ``usage:``
rows and the community files of the other analysis channels.

WHAT THE RUN RESTED ON (:func:`catalogue_files`). Every file in the analysis
channels of the copy the first run read, each with its tier as core's
``verify-claims`` gives it (``verify_claims.catalogue_tiers``: ``community``
by its own line, otherwise ``yours``), identified by the assertion it is when
its bytes are exactly what ``pull`` installs for a stored assertion, and by
its sha256 otherwise. Never by its name or path: a file name in a user's own
channel can say what they work on. The second run adds the subject's file to
exactly these. The evidence record decides how much of this it carries
(``evidence.CATALOGUE_FORM``).

RELEVANCE. :func:`repo_facts` reads the dependency names a repository's
manifests declare (``hypergumbo_core.profile.declared_dependency_names``) and
the languages the profile detects, for ``applies_to.match``: the conditions
that hold where the experiment ran are the record's ``observed`` field, and
``suggest`` uses the same reading.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess  # nosec B404 - runs hypergumbo itself
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Set, Tuple

from hypergumbo_core.safety_zones import (
    tmp_artifact_copy,
    tmp_artifact_copytree,
    tmp_artifact_dir,
    tmp_artifact_mkdir,
    tmp_artifact_write_bytes,
)

from .applies_to import normalize_name
from .envelope import Envelope
from .families import community_text

__all__ = [
    "ExperimentError",
    "Outcome",
    "before_after",
    "catalogue_files",
    "declares_community",
    "repo_facts",
    "run_dead_code",
    "without_community",
]

#: (repository, XDG_CONFIG_HOME for the run, seeds view) -> dead_candidates
Runner = Callable[[Path, Path, str], List[Mapping[str, Any]]]


class ExperimentError(RuntimeError):
    """The experiment could not be run."""


@dataclass
class Outcome:
    before: Dict[str, str] = field(default_factory=dict)   # candidate id -> label
    after: Dict[str, str] = field(default_factory=dict)
    #: the analysis-channel files the first run read (:func:`catalogue_files`)
    catalogue: List[Dict[str, str]] = field(default_factory=list)
    #: channel-relative names of the files left out of the first run
    left_out: List[str] = field(default_factory=list)

    @property
    def removed(self) -> List[Tuple[str, str]]:
        return sorted((i, label) for i, label in self.before.items() if i not in self.after)

    @property
    def added(self) -> List[Tuple[str, str]]:
        return sorted((i, label) for i, label in self.after.items() if i not in self.before)


def run_dead_code(
    repo: Path, config_home: Path, seeds: str,
) -> List[Mapping[str, Any]]:
    """``hypergumbo dead-code-maybe REPO --format json --seeds SEEDS`` in a child
    process whose catalogue home is under ``config_home``.

    THE CHILD STARTS IN NO REPOSITORY (``tool_path.neutral_directory``).
    ``python -m`` puts the working directory first on ``sys.path``, and an
    inherited one is wherever the user typed the command, very often the
    repository being analysed: a ``hypergumbo_core`` package planted there
    would run in place of this one. So the two paths the child is given are
    made absolute first; relative, they would name other directories there.
    """
    from hypergumbo_core.tool_path import neutral_directory

    env = dict(os.environ, XDG_CONFIG_HOME=str(config_home.resolve()))
    done = subprocess.run(  # noqa: S603  # nosec B603 - fixed argv, no shell
        [sys.executable, "-m", "hypergumbo_core", "dead-code-maybe", str(repo.resolve()),
         "--format", "json", "--seeds", seeds],
        env=env, cwd=neutral_directory(), capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise ExperimentError(f"dead-code-maybe failed: {done.stderr.strip()[-500:]}")
    try:
        result = json.loads(done.stdout)
        return list(result["dead_candidates"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ExperimentError(f"dead-code-maybe printed no result: {exc}") from exc


def _labels(candidates: List[Mapping[str, Any]]) -> Dict[str, str]:
    return {str(c["id"]): f"{c.get('path', '?')}:{c.get('name', '?')}" for c in candidates}


def declares_community(path: Path) -> bool:
    """Whether the catalogue file at ``path`` declares ``provenance: community``.

    A file that cannot be read or parsed counts as not community: it stays in
    every run, where core's loader reports it.
    """
    import yaml
    from hypergumbo_core.yaml_catalogs import declares_community as declares, safe_load_once

    try:
        return bool(declares(safe_load_once(path.read_text(encoding="utf-8"))))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return False


def _copy_catalogue(home: Path, dest: Path,
                    leave_out: Callable[[Path], bool]) -> List[str]:
    """Copy ``home`` to ``dest`` without ``social/``, symlinks and every file
    ``leave_out`` names; return the left-out files, relative to ``home``."""
    tmp_artifact_mkdir(dest, parents=True)
    skipped: List[str] = []
    if not home.is_dir():
        return skipped

    def ignore(directory: str, names: List[str]) -> List[str]:
        out = []
        for name in names:
            path = Path(directory) / name
            if path.is_file() and not path.is_symlink() and leave_out(path):
                skipped.append(path.relative_to(home).as_posix())
                out.append(name)
        return out

    for entry in sorted(home.iterdir()):
        if entry.name == "social" or entry.is_symlink():
            continue
        if entry.is_dir():
            tmp_artifact_copytree(entry, dest / entry.name, ignore=ignore)
        elif not leave_out(entry):
            tmp_artifact_copy(entry, dest / entry.name)
        else:
            skipped.append(entry.name)
    return sorted(skipped)


def catalogue_files(
    config: Path, known: Optional[Mapping[str, str]] = None,
) -> List[Dict[str, str]]:
    """The files in the analysis channels of the catalogue home under
    ``config`` (an ``XDG_CONFIG_HOME``), by family and tier, sorted.

    Each is ``{"family", "tier", "assertion"}`` when the sha256 of its bytes
    is a key of ``known`` (file sha256 -> assertion hash: what ``pull`` writes
    for each stored assertion), else ``{"family", "tier", "sha256"}``. The
    channels are the ones core's results cache keys on
    (``CHANNEL_STAGE_ANALYSIS``), the only ones ``dead-code-maybe`` reads.
    """
    from hypergumbo_core.catalogue_home import user_channel_files
    from hypergumbo_core.verify_claims import LoadedCatalogueFile, catalogue_tiers
    from hypergumbo_core.yaml_catalogs import CHANNEL_STAGE_ANALYSIS, YAML_CATALOGS

    environ = {"XDG_CONFIG_HOME": str(config)}
    loaded = [
        LoadedCatalogueFile(spec.directory, path, shipped=False, stage="analysis")
        for spec in YAML_CATALOGS if spec.channel_stage == CHANNEL_STAGE_ANALYSIS
        for path in user_channel_files(spec.directory, environ)
    ]
    known = known or {}
    out: List[Dict[str, str]] = []
    for tier, entries in catalogue_tiers(loaded, None).items():
        for entry in entries:
            digest = hashlib.sha256(Path(entry["path"]).read_bytes()).hexdigest()
            record = {"family": entry["family"], "tier": tier}
            if digest in known:
                record["assertion"] = known[digest]
            else:
                record["sha256"] = digest
            out.append(record)
    return sorted(out, key=lambda r: (r["family"], r["tier"],
                                      r.get("assertion", ""), r.get("sha256", "")))


def before_after(
    assertion: Envelope, repo: Path, home: Path, channel: str, file_name: str,
    seeds: str, runner: Runner = run_dead_code,
    known: Optional[Mapping[str, str]] = None,
) -> Outcome:
    """Run dead-code-maybe on ``repo`` without, then with, ``assertion``.

    ``home`` is the user's catalogue home, ``channel`` the family's channel
    directory name in it and ``file_name`` the name ``pull`` installs the
    assertion under. ``known`` names stored assertions by the sha256 of their
    installed text, for :func:`catalogue_files`. A payload ``pull`` would
    refuse raises ``families.OverlayError`` before anything runs.
    """
    text = community_text(assertion["family"], assertion["payload"])
    outcome = Outcome()
    with tmp_artifact_dir(prefix="hypergumbo-social-") as tmp:
        config = Path(tmp) / "config"
        catalogue = config / "hypergumbo"
        outcome.left_out = _copy_catalogue(home, catalogue,
                                           lambda path: path.name == file_name)
        outcome.catalogue = catalogue_files(config, known)
        outcome.before = _labels(runner(repo, config, seeds))
        target = catalogue / channel / file_name
        tmp_artifact_mkdir(target.parent, parents=True, exist_ok=True)
        tmp_artifact_write_bytes(target, text.encode("utf-8"))
        outcome.after = _labels(runner(repo, config, seeds))
    return outcome


def without_community(
    repo: Path, home: Path, seeds: str, runner: Runner = run_dead_code,
) -> Outcome:
    """Run dead-code-maybe on ``repo`` without, then with, the community files.

    ``before`` is the run on a copy of ``home`` with every file that declares
    ``provenance: community`` left out (named in ``left_out``), ``after`` the
    run on a copy with them. When ``home`` holds no community file nothing is
    run and both are empty.
    """
    outcome = Outcome()
    with tmp_artifact_dir(prefix="hypergumbo-social-") as tmp:
        without = Path(tmp) / "without"
        outcome.left_out = _copy_catalogue(home, without / "hypergumbo", declares_community)
        if not outcome.left_out:
            return outcome
        with_them = Path(tmp) / "with"
        _copy_catalogue(home, with_them / "hypergumbo", lambda path: False)
        outcome.catalogue = catalogue_files(without)
        outcome.before = _labels(runner(repo, without, seeds))
        outcome.after = _labels(runner(repo, with_them, seeds))
    return outcome


def repo_facts(repo: Path) -> Tuple[Dict[str, Set[str]], Set[str]]:
    """(declared dependency names per ecosystem, normalized; detected languages)."""
    from hypergumbo_core.profile import declared_dependency_names, detect_profile

    declared = declared_dependency_names(repo)
    deps = {eco: {normalize_name(eco, n) for n in names} for eco, names in declared.items()}
    languages = set(detect_profile(repo, frameworks="none").languages)
    return deps, languages
