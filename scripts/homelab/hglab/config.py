# SPDX-License-Identifier: AGPL-3.0-or-later
"""The machine's settings, read from one JSON file.

The file's path is ``$HG_HOMELAB_CONFIG``, or ``/etc/hg-homelab/config.json``. A hook
is started by git with the environment SSH gave it, so the path is fixed, or set
by whoever installs the hooks; a pusher cannot choose it (the SSH server admits one
variable from a key's options, ``HG_PUSHER``, and no other).

Every setting that decides what may be merged has no default that permits: an
unknown pusher is refused, and a missing ``pushers`` table refuses everyone.

The least a file holds (the three paths and who pushes; every other setting has a
default, listed on :class:`Config`)::

    {
      "repo": "/srv/git/project.git",
      "state_dir": "/var/lib/hg-homelab",
      "work_dir": "/var/lib/hg-homelab/work",
      "pushers": {"owner": "owner", "agent-1": "agent", "runner-1": "runner"}
    }

``state_dir`` is written by the hooks, which run as whichever account pushed, and by
the worker and the cleanup; ``work_dir`` by the worker alone. Each of those scripts
calls :func:`share_state` first, so what it creates there can be used by the others
through the directory's group and by nobody else. The machine gives ``state_dir`` a
group all those accounts are in, and the set-group-id bit, so that what is created in
it belongs to that group.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_PATH = "/etc/hg-homelab/config.json"
#: The one variable a key's options may set: who is pushing.
PUSHER_VARIABLE = "HG_PUSHER"
#: What a pusher may be. ``agent`` is also what a local model's account is.
ROLES = ("owner", "agent", "runner")
#: Names a pusher cannot have: each is a ref namespace of the worker's own.
RESERVED_IDS = ("worker", "heads")


class ConfigError(RuntimeError):
    """The settings file is missing, unreadable, or says something impossible."""


@dataclass(frozen=True)
class Config:
    #: The bare repository.
    repo: Path
    #: The queue, the records and the lock. Not inside ``refs/``: nothing here is pushed.
    state_dir: Path
    #: Where the worker makes its clones.
    work_dir: Path
    #: ``{pusher id: role}``. The id is what ``HG_PUSHER`` holds; for an agent it is
    #: also the name of its own ``refs/scratch/<id>/`` and ``refs/jobs/<id>/``.
    pushers: dict[str, str]
    #: The branch the worker moves.
    trunk: str = "dev"
    #: Branches nobody may push: the worker and the sync job set them.
    protected: tuple[str, ...] = ("dev", "main", "badges")
    #: This machine's name, as the note records it.
    machine: str = "ci"
    #: The command that runs one pipeline and writes its result (``run-exec``).
    run_command: tuple[str, ...] = ()
    #: The scheduled-run gate, run in a clone. ``{tip}`` and ``{trunk}`` are filled in.
    #: Empty means the ``scripts/scheduled-gate`` installed beside these scripts, never
    #: the copy in the repository being served.
    gate_command: tuple[str, ...] = ()
    #: Tells whether the internet is up: exit 0 when it is. Empty means "not asked",
    #: and a run is then never told it has no network.
    network_check: tuple[str, ...] = ()
    #: The package cache directory to mount into every step, or empty for none.
    cache_dir: str = ""
    #: The repository's name on GitHub, which the server sets and ``exec`` does not.
    repo_slug: str = "iterabloom/hypergumbo"
    #: How long a job waits for a runner to claim it before it is run here.
    claim_wait_seconds: float = 120.0
    #: How long a claimed job may take before its runner is taken for lost.
    result_wait_seconds: float = 7200.0
    #: WHEN A MERGE RUN WAITS FOR ROOM ON THIS MACHINE (:mod:`hglab.room`). The command
    #: that prints a line for each step container of any pipeline; empty: not asked.
    pipelines_check: tuple[str, ...] = (
        "docker", "ps", "--filter", "label=wp_step", "--format", "{{.Names}}")
    #: Seconds between the two looks that must both find no pipeline.
    pipelines_look_seconds: float = 5.0
    #: When the server's scheduled workflows start (``HH:MM``, UTC), and for how many
    #: minutes before that no run is begun: about what one takes. They are set in the
    #: server, so a change there is made here too.
    scheduled_starts: tuple[str, ...] = ("01:00", "05:30", "09:00", "21:00")
    scheduled_margin_minutes: float = 25.0
    #: Memory that must be available: 8 pytest workers took 0.7 to 1.2 GB each. 0: not
    #: asked.
    run_memory_mb: int = 10_000
    #: ``woodpecker exec``'s own ``--timeout``.
    exec_timeout: str = "2h"
    #: Age at which scratch, job, claim and result refs are removed.
    cleanup_days: float = 7.0
    #: Age at which an approval or waiver ref is removed whether or not it was used.
    approval_days: float = 30.0
    #: Changed files that make a run "a change to code": the pytest step must then
    #: have run and passed for the run to count as green. The defaults are the pytest
    #: step's own path filter in the pipeline file, and a test holds the two together.
    code_patterns: tuple[str, ...] = (
        "**/*.py", "**/*.json", "**/*.toml", "scripts/**", ".github/workflows/**",
        ".woodpecker.yml", ".woodpecker/**", "**/*.yml", "**/*.yaml")
    code_exclude: tuple[str, ...] = (".agent/tracker/**", ".agent/tracker-workspace/**")
    #: Workflow files the worker ALSO runs, each only when a branch changes one of the
    #: paths the file itself names under ``when:`` (``.woodpecker/scip-java.yml``). Empty,
    #: the default, means none: the merge is decided by the main pipeline alone. Each
    #: needs its images on this machine, and whatever its steps download.
    path_workflows: tuple[str, ...] = ()
    #: Whether those workflows download as they run. While they do, a branch that
    #: starts one is not run when the machine has no network (``network_check``), and
    #: that is the machine's failure, not a red. Set to false once their toolchains are
    #: pinned and cached on this machine.
    path_workflows_need_network: bool = True
    #: THE SYNC JOB (:mod:`hglab.sync`). The repository on GitHub, as git reaches it
    #: from this machine. Empty, the default, means there is none: the job does nothing.
    github_url: str = ""
    #: GitHub's API, and the file that holds the token the job posts statuses and opens
    #: pull requests with. The token is read from the file at each use, sent to this
    #: address alone, and never put on a command line.
    github_api: str = "https://api.github.com"
    github_token_file: str = ""
    #: The status GitHub requires on a commit before it takes a push to the trunk.
    required_status: str = "ci/woodpecker/pr/woodpecker"
    #: Workflow files the sync job runs on the tip before it publishes, each when a
    #: file under the paths it names changed since the last sync. A red one stops
    #: publishing. The default is the two the server runs on pull requests by path;
    #: an empty list means the job checks none.
    sync_workflows: tuple[str, ...] = (".woodpecker/scip-java.yml",
                                       ".woodpecker/installed-backends.yml")
    #: A workflow file that runs the dependency audit alone. The sync job runs it when
    #: a merge it is about to publish was tested with no network. Empty means there is
    #: none, and such a batch is then sent to a pull request for the server to test.
    sync_audit_workflow: str = ""
    #: Whether the worker's notes (``refs/notes/ci``) are pushed to GitHub with the
    #: trunk. They name this machine, the runners and paths here.
    publish_notes: bool = False
    #: How long one git command of the sync job may talk to GitHub.
    sync_git_seconds: float = 600.0
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def owners(self) -> frozenset[str]:
        return frozenset(p for p, role in self.pushers.items() if role == "owner")

    def role_of(self, pusher: str) -> str:
        """The pusher's role, or ``""`` for anyone the table does not name."""
        return self.pushers.get(pusher, "")


_PUSHER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
_TUPLES = ("protected", "run_command", "gate_command", "network_check", "code_patterns",
           "code_exclude", "path_workflows", "sync_workflows", "pipelines_check",
           "scheduled_starts")
_PATHS = ("repo", "state_dir", "work_dir")


def from_dict(data: dict[str, Any]) -> Config:
    known = set(Config.__dataclass_fields__) - {"extra"}
    values: dict[str, Any] = {}
    for key, value in data.items():
        if key not in known:
            raise ConfigError(f"unknown setting: {key}")
        values[key] = value
    for key in _PATHS:
        if key not in values:
            raise ConfigError(f"missing setting: {key}")
        values[key] = Path(values[key])
    for key in _TUPLES:
        if key in values:
            values[key] = tuple(values[key])
    for start in values.get("scheduled_starts", ()):
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(start)):
            raise ConfigError(f"scheduled_starts: {start!r} is not a time of day, HH:MM")
    pushers = values.get("pushers")
    if not isinstance(pushers, dict):
        raise ConfigError("missing setting: pushers")
    for pusher, role in pushers.items():
        if role not in ROLES:
            raise ConfigError(f"pusher {pusher!r}: role {role!r} is not one of {', '.join(ROLES)}")
        if not _PUSHER_ID.match(pusher) or pusher in RESERVED_IDS:
            raise ConfigError(f"pusher id {pusher!r} cannot name a ref namespace")
    return Config(**values)


#: What a script that writes the state leaves off the permissions of what it creates:
#: nothing for the owner and the group, everything for anyone else.
SHARED_UMASK = 0o007


def share_state() -> None:
    """Make what this process creates usable by its group, and by nobody else.

    The queue, the records and the lock are created by whichever of several accounts
    gets there first and used by all of them. With an account's own default, the first
    to push makes the queue a directory the next cannot add to, and its push then ends
    in an error after git has taken it.
    """
    os.umask(SHARED_UMASK)


def load(path: str | os.PathLike[str] | None = None) -> Config:
    source = Path(path or os.environ.get("HG_HOMELAB_CONFIG") or DEFAULT_PATH)
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ConfigError(f"cannot read the settings at {source}: {error}") from error
    if not isinstance(data, dict):
        raise ConfigError(f"{source}: not a JSON object")
    return from_dict(data)
