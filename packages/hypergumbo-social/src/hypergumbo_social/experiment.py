# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``dead-code-before-after`` experiment behind ``social evidence dead-code``.

ADR-0068 section 9: the expensive part of a contribution is an investigation
someone has already done, so the rest should cost one command. This module
does what the first bakeoff did by hand: run ``hypergumbo dead-code-maybe`` on
one repository twice, without and with one assertion installed, and report
which candidates the assertion removed and which it added.

HOW THE TWO RUNS DIFFER BY ONE FILE AND NOTHING ELSE. Each run gets a
temporary ``XDG_CONFIG_HOME`` whose catalogue home is a copy of the user's own
(every ``<family>.d`` channel and file, minus the ``social/`` directory, which
holds the signing key and is not a catalogue). The copy leaves out the file
``pull`` would install for this assertion, if the user has it; the second run
adds it back exactly as ``pull`` installs it (``families.stamp_community``,
named by ``pull.installed_name``). The user's real catalogue home is never
written. The results cache is the user's own: its key covers the channel
files, so the two runs cannot share an entry by mistake.

The command runs in a child process (``python -m hypergumbo_core``) so that
environment variables and core's in-process caches of catalogue files cannot
carry over from one run to the other. ``runner`` is injectable; the tests use a
fake one, since a real analysis takes seconds to minutes.

WHAT COMES BACK is the candidate lists, not a judgement: which removed
candidates were really dead is for the person or agent running it to decide,
and :mod:`hypergumbo_social.cli` asks.

RELEVANCE. :func:`repo_facts` reads the dependency names a repository's
manifests declare (``hypergumbo_core.profile.declared_dependency_names``) and
the languages the profile detects, for ``applies_to.match``: the conditions
that hold where the experiment ran are the record's ``observed`` field, and
``suggest`` uses the same reading.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess  # nosec B404 - runs hypergumbo itself
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Set, Tuple

from .applies_to import normalize_name
from .envelope import Envelope
from .families import stamp_community

__all__ = [
    "ExperimentError",
    "Outcome",
    "before_after",
    "repo_facts",
    "run_dead_code",
]

#: (repository, XDG_CONFIG_HOME for the run, seeds view) -> dead_candidates
Runner = Callable[[Path, Path, str], List[Mapping[str, Any]]]


class ExperimentError(RuntimeError):
    """The experiment could not be run."""


@dataclass
class Outcome:
    before: Dict[str, str] = field(default_factory=dict)   # candidate id -> label
    after: Dict[str, str] = field(default_factory=dict)

    @property
    def removed(self) -> List[Tuple[str, str]]:
        return sorted((i, label) for i, label in self.before.items() if i not in self.after)

    @property
    def added(self) -> List[Tuple[str, str]]:
        return sorted((i, label) for i, label in self.after.items() if i not in self.before)


def run_dead_code(
    repo: Path, config_home: Path, seeds: str,
) -> List[Mapping[str, Any]]:  # pragma: no cover - runs a full analysis
    """``hypergumbo dead-code-maybe REPO --format json --seeds SEEDS`` in a child
    process whose catalogue home is under ``config_home``."""
    env = dict(os.environ, XDG_CONFIG_HOME=str(config_home))
    done = subprocess.run(  # noqa: S603  # nosec B603 - fixed argv, no shell
        [sys.executable, "-m", "hypergumbo_core", "dead-code-maybe", str(repo),
         "--format", "json", "--seeds", seeds],
        env=env, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise ExperimentError(f"dead-code-maybe failed: {done.stderr.strip()[-500:]}")
    try:
        result = json.loads(done.stdout)
        return list(result["dead_candidates"])
    except (ValueError, KeyError, TypeError) as exc:
        raise ExperimentError(f"dead-code-maybe printed no result: {exc}") from exc


def _labels(candidates: List[Mapping[str, Any]]) -> Dict[str, str]:
    return {str(c["id"]): f"{c.get('path', '?')}:{c.get('name', '?')}" for c in candidates}


def _copy_catalogue(home: Path, dest: Path, skip: str) -> None:
    dest.mkdir(parents=True)
    if not home.is_dir():
        return
    for entry in sorted(home.iterdir()):
        if entry.name == "social" or entry.is_symlink():
            continue
        if entry.is_dir():
            shutil.copytree(entry, dest / entry.name, symlinks=False,
                            ignore=shutil.ignore_patterns(skip))
        else:
            shutil.copy2(entry, dest / entry.name)


def before_after(
    assertion: Envelope, repo: Path, home: Path, channel: str, file_name: str,
    seeds: str, runner: Runner = run_dead_code,
) -> Outcome:
    """Run dead-code-maybe on ``repo`` without, then with, ``assertion``.

    ``home`` is the user's catalogue home, ``channel`` the family's channel
    directory name in it and ``file_name`` the name ``pull`` installs the
    assertion under.
    """
    outcome = Outcome()
    with tempfile.TemporaryDirectory(prefix="hypergumbo-social-") as tmp:
        config = Path(tmp) / "config"
        catalogue = config / "hypergumbo"
        _copy_catalogue(home, catalogue, file_name)
        outcome.before = _labels(runner(repo, config, seeds))
        target = catalogue / channel / file_name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(stamp_community(assertion["payload"]), encoding="utf-8")
        outcome.after = _labels(runner(repo, config, seeds))
    return outcome


def repo_facts(repo: Path) -> Tuple[Dict[str, Set[str]], Set[str]]:
    """(declared dependency names per ecosystem, normalized; detected languages)."""
    from hypergumbo_core.profile import declared_dependency_names, detect_profile

    declared = declared_dependency_names(repo)
    deps = {eco: {normalize_name(eco, n) for n in names} for eco, names in declared.items()}
    languages = set(detect_profile(repo, frameworks="none").languages)
    return deps, languages
