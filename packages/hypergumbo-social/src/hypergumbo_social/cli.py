# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo social ...``: the command group, reached through an entry point.

hypergumbo-core hands every argument after the word ``social`` to :func:`main`
(``hypergumbo_core.plugin_commands``), so this parser is this package's own and
core's parser never sees these flags.

EXIT CODES: 0 done; 1 the command ran and failed (no relay accepted, no mirror
answered, an overlay was refused, the user declined); 2 bad input (argparse,
a malformed key, address or file).

EXPLICIT, NEVER IMPLICIT. Each command writes only what it names: ``init`` the
key, ``follow``/``unfollow`` the follow list, ``relays`` the relay list,
``pull`` the installed overlays. Analysis never calls any of this, so nothing
reaches the user's catalogue home unless they ran ``pull`` (ADR-0047 ruling 4).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from . import attestation, lists, paths
from .applies_to import format_spec, parse_spec
from .envelope import ORIGINS
from .families import OverlayError, accepted_families
from .identity import IdentityError, create_identity, load_identity

__all__ = ["main"]

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2

#: tor's own default SOCKS port on the local machine (not a relay address).
DEFAULT_SOCKS = "127.0.0.1:9050"


def _socks(text: str) -> Tuple[str, int]:
    host, sep, port = text.rpartition(":")
    if not sep or not host or not port.isdigit():
        raise argparse.ArgumentTypeError(f"expected HOST:PORT, got {text!r}")
    return host, int(port)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="hypergumbo social",
        description="Share catalogue overlays anonymously: publish over Tor, "
                    "read from relay mirrors. Nothing here runs during analysis.")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    sub.add_parser("init", help="create your signing identity (once)")
    sub.add_parser("whoami", help="print your public key")

    f = sub.add_parser("follow", help="trust an author's overlays")
    f.add_argument("key")
    f.add_argument("--label", default="", help="your own note about this author")
    u = sub.add_parser("unfollow", help="stop trusting an author")
    u.add_argument("key")
    sub.add_parser("following", help="list followed authors")

    r = sub.add_parser("relays", help="manage your relay list")
    rsub = r.add_subparsers(dest="relays_cmd", required=True, metavar="ACTION")
    ra = rsub.add_parser("add", help="add a relay (v3 onion address)")
    ra.add_argument("address")
    ra.add_argument("--mirror", default=None,
                    help="https:// URL of the relay's git mirror (omit: publish-only)")
    rr = rsub.add_parser("remove", help="remove a relay")
    rr.add_argument("address")
    rsub.add_parser("list", help="list relays")

    pub = sub.add_parser("publish", help="sign an overlay and publish it")
    pub.add_argument("overlay", type=Path)
    pub.add_argument("--family", required=True, choices=accepted_families())
    pub.add_argument("--origin", required=True, choices=ORIGINS,
                     help="who produced the overlay; signed into the envelope")
    pub.add_argument("--applies-to", action="append", required=True, metavar="CONDITION",
                     dest="applies_to",
                     help="where the overlay holds, e.g. package:pypi:pydantic:>=2,<3, "
                          "runtime:python:>=3.10, receiver:python:builtins.list, "
                          "convention:python or fingerprint:SHA256 (repeatable)")
    pub.add_argument("--parent", action="append", default=[], metavar="SHA256",
                     help="hash of a catalogue state the overlay builds on, such as "
                          "another assertion's hash (repeatable; default: "
                          "this install's shipped catalogue for the family)")
    pub.add_argument("--without-secret-scan", action="store_true",
                     help="publish even though gitleaks cannot check the text first")
    dest = pub.add_mutually_exclusive_group(required=True)
    dest.add_argument("--to-dir", type=Path, help="write the envelope under this directory")
    dest.add_argument("--via-tor", action="store_true",
                      help="send to every relay in your relay list over Tor")
    pub.add_argument("--socks", type=_socks, default=_socks(DEFAULT_SOCKS),
                     help=f"tor's SOCKS port (default {DEFAULT_SOCKS})")
    pub.add_argument("--timeout", type=float, default=120.0)
    pub.add_argument("--yes", action="store_true", help="do not ask before publishing")

    pl = sub.add_parser("pull", help="install followed authors' overlays")
    src = pl.add_mutually_exclusive_group(required=True)
    src.add_argument("--from-dir", type=Path, action="append",
                     help="read envelopes from this directory (repeatable)")
    src.add_argument("--from-git", action="store_true",
                     help="clone or fetch every relay mirror in your relay list")
    return p


def _out(text: str) -> None:
    print(text)


def _err(text: str) -> None:
    print(f"hypergumbo social: {text}", file=sys.stderr)


def _cmd_init(args: argparse.Namespace) -> int:
    ident = create_identity(paths.identity_path())
    _out(f"created {paths.identity_path()}")
    _out(ident.public_key_hex)
    return EXIT_OK


def _cmd_whoami(args: argparse.Namespace) -> int:
    _out(load_identity(paths.identity_path()).public_key_hex)
    return EXIT_OK


def _cmd_follow(args: argparse.Namespace) -> int:
    new = lists.add_follow(paths.follows_path(), args.key, args.label)
    _out("following" if new else "already following")
    return EXIT_OK


def _cmd_unfollow(args: argparse.Namespace) -> int:
    lists.remove_follow(paths.follows_path(), args.key)
    _out("unfollowed; the next pull removes their installed overlays")
    return EXIT_OK


def _cmd_following(args: argparse.Namespace) -> int:
    for follow in lists.read_follows(paths.follows_path()):
        _out(f"{follow.key}  {follow.label}".rstrip())
    return EXIT_OK


def _cmd_relays(args: argparse.Namespace) -> int:
    path = paths.relays_path()
    if args.relays_cmd == "add":
        new = lists.add_relay(path, args.address, args.mirror)
        _out("added" if new else "already listed")
    elif args.relays_cmd == "remove":
        lists.remove_relay(path, args.address)
        _out("removed")
    else:
        for relay in lists.read_relays(path):
            _out(f"{relay.address}  {relay.mirror or '(publish-only)'}")
    return EXIT_OK


def _confirm(prompt: str, ask: Callable[[str], str]) -> bool:
    try:
        return ask(prompt).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _cmd_publish(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    from .publish import prepare, send_via_tor, write_to_dir

    relays = []
    if args.via_tor:
        relays = lists.read_relays(paths.relays_path())
        if not relays:
            _err("your relay list is empty; add one with `hypergumbo social relays add`")
            return EXIT_USAGE
    from .secret_scan import gitleaks_scan

    conditions = [parse_spec(spec) for spec in args.applies_to]
    envelope = prepare(load_identity(paths.identity_path()), args.family, args.overlay,
                       origin=args.origin, applies_to=conditions, parents=args.parent,
                       scan=None if args.without_secret_scan else gitleaks_scan)
    where = (f"{len(relays)} relay(s) over Tor" if args.via_tor
             else f"directory {args.to_dir}")
    _out(f"This exact text will be published as a {args.family} overlay, signed by "
         f"{envelope['author']}, to {where}. It is your file's data alone; its "
         f"comments and formatting are not sent:")
    _out("-" * 72)
    _out(envelope["payload"].rstrip("\n"))
    _out("-" * 72)
    _out(f"origin: {envelope['origin']}; parents: {', '.join(envelope['parents'])}")
    _out("applies to: " + "; ".join(format_spec(c) for c in envelope["applies_to"]))
    _out("secret scan: " + ("SKIPPED (--without-secret-scan)" if args.without_secret_scan
                            else "gitleaks found nothing"))
    _out("By publishing, you sign this statement:")
    _out(attestation.ACCEPTED[envelope["attestation_sha256"]].rstrip("\n"))
    if not args.yes and not _confirm("Publish it? [y/N] ", ask):
        _err("not published")
        return EXIT_FAILED
    if not args.via_tor:
        path, written = write_to_dir(envelope, args.to_dir)
        _out(f"{'wrote' if written else 'already present'}: {path}")
        return EXIT_OK
    results = send_via_tor(envelope, relays, args.socks, args.timeout)
    for result in results:
        _out(f"{'accepted' if result.accepted else 'FAILED  '}  {result.relay}  {result.detail}")
    accepted = sum(r.accepted for r in results)
    _out(f"{accepted} of {len(results)} relay(s) accepted the envelope")
    return EXIT_OK if accepted else EXIT_FAILED


def _cmd_pull(args: argparse.Namespace) -> int:
    from . import mirrors
    from .evidence import describe
    from .pull import (
        PullReport,
        collect,
        collect_evidence,
        evidence_by_subject,
        install,
        keep,
        merge,
    )

    report = PullReport()
    if args.from_git:
        relays = lists.read_relays(paths.relays_path())
        if not any(r.mirror for r in relays):
            _err("no relay in your relay list has a mirror URL")
            return EXIT_USAGE
        results, ok = mirrors.sync_all(relays, paths.cache_dir())
        for result in results:
            if result.path is None:
                _err(f"mirror {result.url}: {result.detail}")
        if not ok:
            _err("no mirror could be fetched; nothing installed")
            return EXIT_FAILED
        roots = [r.path for r in results if r.path is not None]
    else:
        roots = list(args.from_dir)
    envelopes = merge(collect(root, report) for root in roots)
    evidence = merge(collect_evidence(root, report) for root in roots)
    keep(paths.store_dir(), envelopes, evidence)
    followed = {f.key for f in lists.read_follows(paths.follows_path())}
    install(envelopes, followed, paths.catalogue_home(), report)
    for path in report.installed:
        _out(f"installed {path}")
    grouped = evidence_by_subject(evidence)
    for label, sha in report.present:
        for record in grouped.get(sha, []):
            _out(f"evidence  {label}: {describe(record)}")
    for path in report.removed:
        _out(f"removed   {path} (author no longer followed)")
    for reason in report.rejected:
        _err(f"rejected {reason}")
    _out(f"{len(report.installed)} installed, {report.unchanged} unchanged, "
         f"{len(report.removed)} removed, {report.not_followed} from authors you do "
         f"not follow, {len(report.rejected)} rejected")
    return EXIT_OK


def main(argv: Optional[List[str]] = None, ask: Callable[[str], str] = input) -> int:
    """Run one ``hypergumbo social`` command; return its exit code."""
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    try:
        if args.cmd == "publish":
            return _cmd_publish(args, ask)
        handler = {
            "init": _cmd_init, "whoami": _cmd_whoami, "follow": _cmd_follow,
            "unfollow": _cmd_unfollow, "following": _cmd_following,
            "relays": _cmd_relays, "pull": _cmd_pull,
        }[args.cmd]
        return handler(args)
    except (IdentityError, lists.ListError, OverlayError, ValueError) as exc:
        _err(str(exc))
        return EXIT_USAGE
