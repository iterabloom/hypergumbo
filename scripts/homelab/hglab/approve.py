# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hg-approve <branch>``: the owner's approval of a governed change, in one command.

Run on the owner's machine, in a clone that has the homelab repository as a remote. It

1. fetches the branch and the trunk AS THEY ARE NOW, into refs of its own that it
   removes again, so nothing in the clone moves;
2. lists what the branch changes, marks the files the trunk's ``CODEOWNERS`` gives an
   owner (read with the worker's own reader, so the two cannot disagree about which),
   and shows the diff of those files;
3. says what the worker last reported for the branch, and says so loudly when that
   report lists other files than the ones shown: the trunk has moved since, and the
   report is not what would be approved;
4. asks, at a terminal, and takes only ``y`` or ``yes`` for a yes;
5. looks at the remote once more, and pushes nothing if the trunk or the branch moved
   while the diff was being read;
6. pushes ``refs/approvals/<commit>``, shows what the remote answered, and exits
   non-zero when the remote did not count the approval.

WHY A COMMAND AND NOT A BARE ``git push``. An approval is of the change as it stands
when it is pushed (:mod:`hglab.approvals`). A diff read earlier, against a trunk that
has since moved, is not that change. This shows the diff and pushes the approval
against the same two commits, or pushes nothing.

It approves; it does not merge. The worker merges when the approval covers a green tip.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, TextIO

from . import codeowners, gitio, policy

#: The remote that is the homelab repository, unless ``--remote`` or this variable says.
REMOTE_VARIABLE = "HG_HOMELAB_REMOTE"
DEFAULT_REMOTE = "homelab"
#: Where the branch, the trunk and the branch's result are fetched to, and removed from.
SPACE = "refs/hg-approve"
YES = ("y", "yes")


class Stop(Exception):
    """The command ends here: the message is for the owner, the code for the shell."""

    def __init__(self, message: str, code: int = 2) -> None:
        super().__init__(message)
        self.code = code


def _worker_said(repo: Path) -> dict[str, Any]:
    """The worker's last result for the branch, or ``{}``."""
    done = gitio.run(repo, "show", f"{SPACE}/result:result.json")
    if done.returncode != 0:
        return {}
    try:
        said = json.loads(done.stdout)
    except ValueError:
        return {}
    return said if isinstance(said, dict) else {}


def _remote_refs(repo: Path, remote: str, *refs: str) -> dict[str, str]:
    done = gitio.run(repo, "ls-remote", remote, *refs)
    if done.returncode != 0:
        raise Stop(f"{remote} cannot be reached: {done.stderr.strip()}")
    found = {}
    for line in done.stdout.split("\n"):
        sha, _, name = line.partition("\t")
        if name:
            found[name] = sha
    return found


def _name(path: str) -> str:
    """A file name as it can be shown: one that is not plain text, as an escape."""
    return path if path.isprintable() else repr(path)[1:-1]


def approve(repo: Path, branch: str, remote: str, trunk: str, *, show_all: bool,
            stdin: TextIO, out: TextIO, err: TextIO, interactive: bool) -> int:
    if not policy.REF_NAME.match(f"refs/heads/{branch}"):
        raise Stop(f"{branch!r} is not a branch name the homelab repository takes")
    if gitio.run(repo, "remote", "get-url", remote).returncode != 0:
        known = ", ".join(gitio.git(repo, "remote").split()) or "none"
        raise Stop(f"this clone has no remote named {remote!r} (it has: {known}). Name the "
                   f"homelab remote with --remote, or set {REMOTE_VARIABLE}.")
    fetched = gitio.run(repo, "fetch", "--quiet", "--no-tags", remote,
                        f"+refs/heads/{branch}:{SPACE}/tip", f"+refs/heads/{trunk}:{SPACE}/trunk")
    if fetched.returncode != 0:
        raise Stop(f"{branch} or {trunk} could not be fetched from {remote}:\n"
                   f"{fetched.stderr.strip()}")
    gitio.run(repo, "fetch", "--quiet", "--no-tags", remote,
              f"+refs/results/heads/{branch}:{SPACE}/result")
    tip, trunk_at = gitio.resolve(repo, f"{SPACE}/tip"), gitio.resolve(repo, f"{SPACE}/trunk")
    print(f"{branch} is at {tip[:12]}; {trunk} is at {trunk_at[:12]} (on {remote}, just now)",
          file=out)
    if gitio.is_ancestor(repo, tip, trunk_at):
        print(f"{trunk} already contains it: there is nothing to approve.", file=out)
        return 0
    fork = gitio.git(repo, "merge-base", trunk_at, tip)
    changed = gitio.changed_files(repo, trunk_at, tip)
    owners = gitio.run(repo, "show", f"{trunk_at}:CODEOWNERS")
    governed = codeowners.governed(changed, owners.stdout if owners.returncode == 0 else None)

    said = _worker_said(repo)
    if said:
        where = "this tip" if said.get("tip") == tip else f"ANOTHER tip, {str(said.get('tip'))[:12]}"
        print(f"The worker's last word on {branch}, for {where}: {said.get('state')}", file=out)
        needs = said.get("needs")
        if said.get("tip") == tip and isinstance(needs, list) and sorted(needs) != sorted(governed):
            print(f"\nNOTE: the worker reported {len(needs)} file(s) needing approval "
                  f"({', '.join(_name(str(n)) for n in needs)}), and {len(governed)} need it "
                  f"now. {trunk} has moved since that report. What is shown below is the "
                  "change as it stands now; the remote will not count an approval of a "
                  "commit whose change is no longer the one reported, and it then needs a "
                  "new commit.\n", file=out)
    if fork != trunk_at:
        print(f"NOTE: the branch does not contain {trunk} as it is now. The worker will ask "
              "for a rebase; an approval given now covers the rebased tip if the rebase "
              "changes none of these files.", file=out)
    if not governed:
        print(f"None of the {len(changed)} file(s) it changes needs your approval.", file=out)
        return 0

    print(f"\nIt changes {len(changed)} file(s); the {len(governed)} marked * need your "
          "approval:", file=out)
    for path in changed:
        print(f"  {'*' if path in governed else ' '} {_name(path)}", file=out)
    shown = changed if show_all else governed
    colour = ["--color=always"] if getattr(out, "isatty", lambda: False)() else []
    diff = gitio.run(repo, "diff", "--no-renames", *colour, fork, tip, "--",
                     *(f":(literal){path}" for path in shown))
    print(file=out)
    out.write(diff.stdout)
    if not show_all and len(changed) > len(governed):
        print(f"\n({len(changed) - len(governed)} other file(s) are changed and not shown: "
              "--all shows the whole diff.)", file=out)
    out.flush()

    existing = _remote_refs(repo, remote, f"refs/approvals/{tip}")
    if existing:
        print(f"\n{tip[:12]} already has an approval ref on {remote}. Pushing it again "
              "records nothing. If that approval was spent, or was not counted, the change "
              "needs a new commit (or wait for the daily cleanup to remove the old ref).",
              file=out)
        return 1
    if not interactive:
        raise Stop("an approval is given by a person at a terminal: nothing was pushed")
    print(f"\nApprove {tip[:12]} of {branch}, for the {len(governed)} file(s) marked *? "
          "[y/N] ", end="", file=err, flush=True)
    if stdin.readline().strip().lower() not in YES:
        print("Not approved: nothing was pushed.", file=err)
        return 1

    now = _remote_refs(repo, remote, f"refs/heads/{branch}", f"refs/heads/{trunk}")
    if now.get(f"refs/heads/{trunk}") != trunk_at or now.get(f"refs/heads/{branch}") != tip:
        raise Stop(f"{trunk} or {branch} moved on {remote} while you were reading: what you "
                   "saw is no longer what would be approved. Nothing was pushed; run it again.",
                   code=1)
    pushed = gitio.run(repo, "push", remote, f"{tip}:refs/approvals/{tip}")
    err.write(pushed.stderr)
    if pushed.returncode != 0:
        raise Stop("the push was refused: nothing was approved", code=1)
    if "APPROVAL NOT COUNTED" in pushed.stderr or "approval recorded" not in pushed.stderr:
        raise Stop("the remote did not say it recorded the approval (see above): take it as "
                   "NOT approved", code=1)
    print(f"Approved. The worker merges {branch} when this covers a green tip.", file=err)
    return 0


def main(argv: list[str] | None = None, *, cwd: Path | None = None, stdin: TextIO | None = None,
         out: TextIO | None = None, err: TextIO | None = None,
         interactive: bool | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="hg-approve",
        description="Show the governed files a branch on the homelab repository changes, "
                    "ask, and push the owner's approval of that change.")
    parser.add_argument("branch", help="the branch on the homelab repository")
    parser.add_argument("--remote", default=os.environ.get(REMOTE_VARIABLE, DEFAULT_REMOTE),
                        help=f"the homelab remote (default: ${REMOTE_VARIABLE}, else "
                             f"{DEFAULT_REMOTE})")
    parser.add_argument("--trunk", default="dev", help="the branch it merges into (default: dev)")
    parser.add_argument("--all", action="store_true", dest="show_all",
                        help="show the whole diff, not only the governed files")
    args = parser.parse_args(argv)
    stdin = sys.stdin if stdin is None else stdin
    out = sys.stdout if out is None else out
    err = sys.stderr if err is None else err
    interactive = stdin.isatty() if interactive is None else interactive
    top = gitio.run(cwd or Path.cwd(), "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        print("hg-approve: run it inside a clone that has the homelab repository as a remote",
              file=err)
        return 2
    repo = Path(top.stdout.strip())
    try:
        return approve(repo, args.branch, args.remote, args.trunk, show_all=args.show_all,
                       stdin=stdin, out=out, err=err, interactive=interactive)
    except Stop as stop:
        print(f"hg-approve: {stop}", file=err)
        return stop.code
    finally:
        for ref in gitio.refs_under(repo, f"{SPACE}/"):
            gitio.run(repo, "update-ref", "-d", ref)
