# SPDX-License-Identifier: AGPL-3.0-or-later
"""``hypergumbo social ...``: the command group, reached through an entry point.

hypergumbo-core hands every argument after the word ``social`` to :func:`main`
(``hypergumbo_core.plugin_commands``), so this parser is this package's own and
core's parser never sees these flags.

EXIT CODES: 0 done; 1 the command ran and failed (no relay accepted, no mirror
or source answered, an overlay was refused, the user declined, an experiment's
analysis failed); 2 bad input (argparse, a malformed key, address, URL or file).

EXPLICIT, NEVER IMPLICIT. Each command writes only what it names: ``init`` the
key, ``follow``/``unfollow`` the follow list, ``relays`` the relay list,
``sources`` the list of Git sources, ``pull`` the installed overlays. Analysis
never calls any of this, so nothing reaches the user's catalogue home unless they
ran ``pull`` (ADR-0047 ruling 4).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Set, Tuple

from hypergumbo_core.safety_zones import user_config_write, user_out_write

from . import attestation, lists, paths, zones
from .applies_to import format_spec, parse_spec
from .evidence import ADJUDICATION_METHODS, CONCLUSIONS, DISCLOSURE
from .families import OverlayError, accepted_families, shown_family
from .identity import IdentityError, create_identity, load_identity, write_public_key

if TYPE_CHECKING:  # pragma: no cover
    from .roles import Signer

__all__ = ["main"]

EXIT_OK, EXIT_FAILED, EXIT_USAGE = 0, 1, 2

#: the onion router's own default SOCKS port on the local machine (not a relay address).
DEFAULT_SOCKS = "127.0.0.1:9050"


def _socks(text: str) -> Tuple[str, int]:
    host, sep, port = text.rpartition(":")
    if not sep or not host or not port.isdigit():
        raise argparse.ArgumentTypeError(f"expected HOST:PORT, got {text!r}")
    return host, int(port)


def _destination(p: argparse.ArgumentParser) -> None:
    dest = p.add_mutually_exclusive_group(required=True)
    dest.add_argument("--to-dir", type=Path, help="write the record under this directory")
    dest.add_argument("--via-onion", action="store_true",
                      help="send to every relay in your relay list over the onion router")
    p.add_argument("--socks", type=_socks, default=_socks(DEFAULT_SOCKS),
                   help=f"the onion router's SOCKS port (default {DEFAULT_SOCKS})")
    p.add_argument("--timeout", type=float, default=120.0)
    p.add_argument("--yes", action="store_true", help="do not ask before publishing")
    p.add_argument("--without-secret-scan", action="store_true",
                   help="publish even though gitleaks cannot check the text first")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="hypergumbo social",
        description="Share catalogue overlays anonymously: publish over the onion router, "
                    "read from relay mirrors and Git sources. Nothing here runs during analysis.")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    ini = sub.add_parser("init", help="create your signing identity (once)")
    ini.add_argument("--agent", action="store_true",
                     help="this key acts for a person (or another agent), who must "
                          "delegate to it before it can publish")
    sub.add_parser("whoami", help="print your public key and role")
    dg = sub.add_parser("delegate", help="let an agent key act for you")
    dg.add_argument("agent_key")
    dg.add_argument("--days", type=int, default=365, help="how long it lasts (default 365)")
    dg.add_argument("--out", type=Path, default=None,
                    help="write the delegation here (default: print it)")
    acc = sub.add_parser("accept-delegation",
                         help="store the delegation a person (or agent) made for this key")
    acc.add_argument("file", type=Path)

    f = sub.add_parser("follow", help="trust an author's overlays")
    f.add_argument("key")
    f.add_argument("--label", default="", help="your own note about this author")
    u = sub.add_parser("unfollow", help="stop trusting an author")
    u.add_argument("key")
    sub.add_parser("following", help="list followed authors")
    rf = sub.add_parser("refuse", help="never install a key's overlays or count its "
                                       "evidence, whatever else says to")
    rf.add_argument("key", help="the key's public key (64 hex characters)")
    rf.add_argument("--label", default="", help="your own note about why")
    ur = sub.add_parser("unrefuse", help="stop refusing a key")
    ur.add_argument("key")
    sub.add_parser("refused", help="list refused keys")

    r = sub.add_parser("relays", help="manage your relay list")
    rsub = r.add_subparsers(dest="relays_cmd", required=True, metavar="ACTION")
    ra = rsub.add_parser("add", help="add a relay (v3 onion address)")
    ra.add_argument("address")
    ra.add_argument("--mirror", default=None,
                    help="https:// URL of the relay's git mirror (omit: publish-only)")
    rr = rsub.add_parser("remove", help="remove a relay")
    rr.add_argument("address")
    rsub.add_parser("list", help="list relays")

    so = sub.add_parser("sources", help="manage your Git sources (read by pull, "
                                        "never published to)")
    sosub = so.add_subparsers(dest="sources_cmd", required=True, metavar="ACTION")
    sa = sosub.add_parser("add", help="add a Git repository that holds signed records")
    sa.add_argument("url", help="https:// URL of the repository (or a local file:// one)")
    sa.add_argument("--label", default="", help="your own note about this source")
    sr = sosub.add_parser("remove", help="remove a Git source")
    sr.add_argument("url")
    sosub.add_parser("list", help="list Git sources")

    pub = sub.add_parser("publish", help="sign an overlay and publish it")
    pub.add_argument("overlay", type=Path)
    pub.add_argument("--family", required=True, choices=accepted_families())
    pub.add_argument("--applies-to", action="append", required=True, metavar="CONDITION",
                     dest="applies_to",
                     help="where the overlay holds, e.g. package:pypi:pydantic:>=2,<3, "
                          "runtime:python:>=3.10, receiver:python:builtins.list, "
                          "convention:python or fingerprint:SHA256 (repeatable)")
    pub.add_argument("--parent", action="append", default=[], metavar="SHA256",
                     help="hash of a catalogue state the overlay builds on, such as "
                          "another assertion's hash (repeatable; default: "
                          "this install's shipped catalogue for the family)")
    _destination(pub)

    ev = sub.add_parser("evidence", help="publish evidence about an assertion")
    evsub = ev.add_subparsers(dest="evidence_cmd", required=True, metavar="METHOD")
    dc = evsub.add_parser(
        "dead-code", help="run dead-code-maybe without and with an assertion, and "
                          "publish what changed")
    dc.add_argument("repo", type=Path, help="the repository to run it on")
    dc.add_argument("--assertion", required=True, metavar="HASH",
                    help="the assertion's hash, or its first 8+ hex digits "
                         "(it must be in your local store: pull or publish it first)")
    dc.add_argument("--seeds", default="entrypoints",
                    choices=list(zones.SEED_VIEWS),
                    help="dead-code-maybe's seed view (default: entrypoints, the strict view)")
    dc.add_argument("--disclosure", required=True, choices=list(DISCLOSURE),
                    help="how much the record says; see the package README")
    dc.add_argument("--conclusion", choices=CONCLUSIONS,
                    help="your reading of this run (asked if not given)")
    dc.add_argument("--adjudication", choices=ADJUDICATION_METHODS,
                    help="how removed and added candidates were judged (asked if not given)")
    dc.add_argument("--detail", default=None,
                    help="the rule, or the model, used to judge them (asked if not given)")
    dc.add_argument("--true-findings-lost", type=int, default=None, metavar="N",
                    help="removed candidates judged really dead (asked if not given)")
    dc.add_argument("--reviewed", type=int, default=None, metavar="N",
                    help="removed and added candidates looked at one by one (asked if not given)")
    dc.add_argument("--limitations", default=None,
                    help="what the run does not show, at most 500 characters")
    dc.add_argument("--reproduction", type=Path, default=None, metavar="FILE",
                    help="a small made-up reproduction (sanitized disclosure only)")
    dc.add_argument("--repository-url", default=None,
                    help="the repository's public URL (full disclosure only)")
    dc.add_argument("--commit", default=None, help="the commit run on (full disclosure only)")
    dc.add_argument("--confirm-full", action="store_true",
                    help="agree in advance to naming the repository (full disclosure)")
    _destination(dc)

    dk = sub.add_parser(
        "dead-code", help="run dead-code-maybe without and with the community files in "
                          "your catalogue home, and list what they change (publishes nothing)")
    dk.add_argument("repo", type=Path, help="the repository to run it on")
    dk.add_argument("--seeds", default="entrypoints",
                    choices=list(zones.SEED_VIEWS),
                    help="dead-code-maybe's seed view (default: entrypoints, the strict view)")
    dk.add_argument("--format", choices=["text", "json"], default="text")

    sg = sub.add_parser("suggest", help="list stored assertions that apply to a repository, "
                                        "with their evidence (installs nothing)")
    sg.add_argument("repo", nargs="?", type=Path, default=Path("."))
    ad = sub.add_parser("adopt", help="install one stored assertion, whoever signed it")
    ad.add_argument("assertion", metavar="HASH")
    ad.add_argument("--repo", type=Path, default=None,
                    help="record what the assertion matched in this repository")
    un = sub.add_parser("unadopt", help="stop installing an adopted assertion")
    un.add_argument("assertion", metavar="HASH")
    sub.add_parser("policy", help="show the install policy in effect")

    pl = sub.add_parser("pull", help="install followed authors' overlays")
    src = pl.add_mutually_exclusive_group(required=True)
    src.add_argument("--from-dir", type=Path, action="append",
                     help="read envelopes from this directory (repeatable)")
    src.add_argument("--from-git", action="store_true",
                     help="clone or fetch every mirror in your relay list and every Git "
                          "source you listed")
    pl.add_argument("--scheduled", action="store_true",
                    help="for a timer: do nothing unless `hypergumbo social schedule on` "
                         "allowed it; ask nothing; print nothing unless new work arrives "
                         "from a key that has withdrawn or contradicted work on record")
    sc = sub.add_parser("schedule", help="allow or stop scheduled pulls, and print the "
                                         "timer lines to install yourself")
    sc.add_argument("state", nargs="?", choices=("on", "off"),
                    help="allow (on) or stop (off) `pull --scheduled`; without it, show "
                         "the setting")
    return p


def _out(text: str) -> None:
    print(text)


def _err(text: str) -> None:
    print(f"hypergumbo social: {text}", file=sys.stderr)


def _cmd_init(args: argparse.Namespace) -> int:
    ident = create_identity(paths.identity_path())
    role = "agent" if args.agent else "person"
    user_config_write(paths.role_path(), role + "\n")
    write_public_key(paths.public_key_path(), ident)
    _out(f"created {paths.identity_path()} ({role} key): PRIVATE, never share or paste it")
    _out(f"your public key, the one to give out (also in {paths.public_key_path()}):")
    _out(ident.public_key_hex)
    if args.agent:
        _out("before it can publish, the person it acts for runs "
             f"`hypergumbo social delegate {ident.public_key_hex}` and you run "
             "`hypergumbo social accept-delegation FILE`")
    return EXIT_OK


def _signer() -> "Signer":
    from .roles import load_signer

    return load_signer(load_identity(paths.identity_path()), paths.role_path(),
                       paths.delegation_path())


def _signing() -> Dict[str, Any]:
    """The role and delegation to sign with; refuses an undelegated agent."""
    signer = _signer()
    signer.require_chain()
    return {"role": signer.role, "delegation": signer.chain}


def _describe_signer(record: Dict[str, Any]) -> str:
    from .roles import answerable

    if record["role"] == "person":
        return f"{record['author']}, as a person who answers for it"
    return f"{record['author']}, as an agent acting for the person {answerable(record)}"


def _cmd_whoami(args: argparse.Namespace) -> int:
    from datetime import datetime, timezone

    from .roles import check_chain

    signer = _signer()
    _out(signer.identity.public_key_hex)
    if signer.role == "person":
        _out("role: person")
    elif not signer.chain:
        _out("role: agent, with no delegation yet")
    else:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        person = check_chain(signer.identity.public_key_hex, signer.chain, today)
        _out(f"role: agent for {person} (delegation expires "
             f"{signer.chain[0]['expires_day']})")
    return EXIT_OK


def _cmd_delegate(args: argparse.Namespace) -> int:
    import json

    from .roles import delegate

    signer = _signer()
    signer.require_chain()
    statement = delegate(signer.identity, signer.role, args.agent_key.strip().lower(),
                         days=args.days)
    text = json.dumps([statement, *signer.chain], indent=2) + "\n"
    if args.out is None:
        _out(text.rstrip("\n"))
    else:
        user_out_write(args.out, text)
        _out(f"wrote {args.out}; give it to the agent key's holder")
    return EXIT_OK


def _cmd_accept_delegation(args: argparse.Namespace) -> int:
    import json
    from datetime import datetime, timezone

    from .roles import check_chain, read_chain

    signer = _signer()
    if signer.role != "agent":
        _err("this is a person key; only an agent key accepts a delegation "
             "(`social init --agent` makes one)")
        return EXIT_USAGE
    chain = read_chain(args.file)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    person = check_chain(signer.identity.public_key_hex, chain, today)
    user_config_write(paths.delegation_path(), json.dumps(chain, indent=2) + "\n")
    _out(f"this key now acts for the person {person} until {chain[0]['expires_day']}")
    return EXIT_OK


def _refused() -> Set[str]:
    return {r.key for r in lists.read_refused(paths.refused_path())}


def _cmd_follow(args: argparse.Namespace) -> int:
    if args.key.strip().lower() in _refused():
        raise lists.ListError(
            "that key is on your refused list; run `hypergumbo social unrefuse KEY` "
            "first if you mean to trust it again")
    new = lists.add_follow(paths.follows_path(), args.key, args.label)
    _out("following" if new else "already following")
    return EXIT_OK


def _cmd_unfollow(args: argparse.Namespace) -> int:
    lists.remove_follow(paths.follows_path(), args.key)
    _out("unfollowed; the next pull removes their installed overlays")
    return EXIT_OK


def _cmd_refuse(args: argparse.Namespace) -> int:
    new = lists.add_refused(paths.refused_path(), args.key, args.label)
    key = args.key.strip().lower()
    unfollowed = any(f.key == key for f in lists.read_follows(paths.follows_path()))
    if unfollowed:
        lists.remove_follow(paths.follows_path(), key)
    _out(("refused" if new else "already refused")
         + ("; it is no longer followed" if unfollowed else "")
         + "; the next pull removes what it installed and stops counting its evidence")
    return EXIT_OK


def _cmd_unrefuse(args: argparse.Namespace) -> int:
    lists.remove_refused(paths.refused_path(), args.key)
    _out("no longer refused; it is not followed either until you follow it")
    return EXIT_OK


def _cmd_refused(args: argparse.Namespace) -> int:
    for entry in lists.read_refused(paths.refused_path()):
        _out(f"{entry.key}  {entry.label}".rstrip())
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


def _cmd_sources(args: argparse.Namespace) -> int:
    path = paths.sources_path()
    if args.sources_cmd == "add":
        new = lists.add_source(path, args.url, args.label)
        _out("added" if new else "already listed")
    elif args.sources_cmd == "remove":
        lists.remove_source(path, args.url)
        _out("removed")
    else:
        for source in lists.read_sources(path):
            _out(f"{source.url}  {source.label}".rstrip())
    return EXIT_OK


def _confirm(prompt: str, ask: Callable[[str], str]) -> bool:
    try:
        return ask(prompt).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _relays(args: argparse.Namespace) -> Optional[List[lists.Relay]]:
    """The relays to send to: [] for --to-dir, None when --via-onion has none."""
    if not args.via_onion:
        return []
    relays = lists.read_relays(paths.relays_path())
    if not relays:
        _err("your relay list is empty; add one with `hypergumbo social relays add`")
        return None
    return relays


def _scanner(args: argparse.Namespace) -> Optional[Callable[[str], Any]]:
    from . import secret_scan

    return None if args.without_secret_scan else secret_scan.gitleaks_scan


def _where(args: argparse.Namespace, relays: List[lists.Relay]) -> str:
    return (f"{len(relays)} relay(s) over the onion router" if args.via_onion
            else f"directory {args.to_dir}")


def _deliver(envelope: Dict[str, Any], args: argparse.Namespace,
             relays: List[lists.Relay]) -> int:
    from .publish import send_via_tor, write_to_dir, write_to_store

    write_to_store(envelope, paths.store_dir())
    if not args.via_onion:
        path, written = write_to_dir(envelope, args.to_dir)
        _out(f"{'wrote' if written else 'already present'}: {path}")
        return EXIT_OK
    results = send_via_tor(envelope, relays, args.socks, args.timeout)
    for result in results:
        _out(f"{'accepted' if result.accepted else 'FAILED  '}  {result.relay}  {result.detail}")
    accepted = sum(r.accepted for r in results)
    _out(f"{accepted} of {len(results)} relay(s) accepted the record")
    return EXIT_OK if accepted else EXIT_FAILED


def _cmd_publish(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    from .envelope import assertion_sha256
    from .publish import prepare

    relays = _relays(args)
    if relays is None:
        return EXIT_USAGE

    conditions = [parse_spec(spec) for spec in args.applies_to]
    envelope = prepare(load_identity(paths.identity_path()), args.family, args.overlay,
                       applies_to=conditions, parents=args.parent,
                       scan=_scanner(args), **_signing())
    _out(f"This exact text will be published as a {args.family} overlay, signed by "
         f"{_describe_signer(envelope)}, to {_where(args, relays)}. It is your file's data alone; its "
         f"comments and formatting are not sent:")
    _out("-" * 72)
    _out(envelope["payload"].rstrip("\n"))
    _out("-" * 72)
    _out(f"parents: {', '.join(envelope['parents'])}")
    _out("applies to: " + "; ".join(format_spec(c) for c in envelope["applies_to"]))
    _out("secret scan: " + ("SKIPPED (--without-secret-scan)" if args.without_secret_scan
                            else "gitleaks found nothing"))
    _out("By publishing, you sign this statement:")
    _out(attestation.ACCEPTED[envelope["attestation_sha256"]].rstrip("\n"))
    if not args.yes and not _confirm("Publish it? [y/N] ", ask):
        _err("not published")
        return EXIT_FAILED
    _out(f"assertion {assertion_sha256(envelope)}")
    return _deliver(envelope, args, relays)


def _ask_value(given: Any, prompt: str, ask: Callable[[str], str],
               parse: Callable[[str], Any]) -> Any:
    """``given``, or the answer to ``prompt`` read by ``parse``."""
    if given is not None:
        return given
    try:
        answer = ask(prompt)
    except EOFError:
        raise ValueError(f"no answer to {prompt.strip()!r}; give it as a flag") from None
    return parse(answer.strip())


def _choice(options: Tuple[str, ...]) -> Callable[[str], str]:
    def parse(text: str) -> str:
        if text not in options:
            raise ValueError(f"answer one of {', '.join(options)}")
        return text
    return parse


def _count(text: str) -> int:
    if not text.isdigit():
        raise ValueError(f"{text!r} is not a count")
    return int(text)


def _cmd_evidence(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    import json

    from hypergumbo_core import __version__

    from . import experiment
    from .families import shipped_state_sha256
    from .evidence import evidence_body, privacy_warnings
    from .publish import prepare_evidence
    from .pull import channel, find_assertion, installed_name

    relays = _relays(args)
    if relays is None:
        return EXIT_USAGE
    level = args.disclosure
    if level == "full" and not (args.repository_url and args.commit):
        _err("full disclosure names the repository: give --repository-url and --commit")
        return EXIT_USAGE
    if level == "sanitized" and args.reproduction is None:
        _err("sanitized disclosure carries a made-up reproduction: give --reproduction FILE")
        return EXIT_USAGE
    if not args.repo.is_dir():
        _err(f"{args.repo} is not a directory")
        return EXIT_USAGE
    reproduction = (args.reproduction.read_text(encoding="utf-8")
                    if args.reproduction is not None else None)
    subject = find_assertion(paths.store_dir(), args.assertion)
    _out(f"running dead-code-maybe --seeds {args.seeds} on {args.repo} without, "
         f"then with, the assertion...")
    outcome = experiment.before_after(
        subject, args.repo, paths.catalogue_home(), str(channel(subject["family"])),
        installed_name(subject), args.seeds, runner=experiment.run_dead_code,
        known=_installed_texts())
    removed, added = outcome.removed, outcome.added
    _out(f"before {len(outcome.before)}, after {len(outcome.after)}: "
         f"{len(removed)} removed, {len(added)} added")
    for _id, label in removed:
        _out(f"  removed  {label}")
    for _id, label in added:
        _out(f"  added    {label}")
    lost = _ask_value(args.true_findings_lost,
                      "How many removed candidates are really dead (true findings lost)? ",
                      ask, _count)
    reviewed = _ask_value(args.reviewed,
                          "How many removed and added candidates did you look at one by one? ",
                          ask, _count)
    if lost > len(removed) or reviewed > len(removed) + len(added):
        _err("those counts are larger than the candidates the run changed")
        return EXIT_USAGE
    adjudication = _ask_value(args.adjudication,
                              f"How were they judged ({', '.join(ADJUDICATION_METHODS)})? ",
                              ask, _choice(ADJUDICATION_METHODS))
    detail = _ask_value(args.detail, "The rule, or the model, used (one line): ", ask, str)
    conclusion = _ask_value(args.conclusion,
                            f"Your reading of this run ({', '.join(CONCLUSIONS)})? ",
                            ask, _choice(CONCLUSIONS))
    limitations = args.limitations or ""
    deps, languages = experiment.repo_facts(args.repo)
    from .applies_to import match

    body = evidence_body(
        subject, disclosure=level, conclusion=conclusion, executed=True,
        counts={"before": len(outcome.before), "after": len(outcome.after),
                "removed": len(removed), "added": len(added), "true_findings_lost": lost,
                "reviewed": reviewed, "reviewed_of": len(removed) + len(added)},
        adjudication=adjudication, adjudication_detail=detail, limitations=limitations,
        environment={"hypergumbo_version": __version__,
                     "catalogue_state": shipped_state_sha256(subject["family"]),
                     "command": f"dead-code-maybe --format json --seeds {args.seeds}"},
        observed=[m.condition for m in match(subject["applies_to"], deps, languages)],
        reproduction=reproduction,
        repository=({"url": args.repository_url, "commit": args.commit}
                    if level == "full" else None),
        catalogue=outcome.catalogue)
    record = prepare_evidence(load_identity(paths.identity_path()), body,
                              scan=_scanner(args), **_signing())
    _out(f"This exact record will be published, signed by {_describe_signer(record)}, to "
         f"{_where(args, relays)}:")
    _out("-" * 72)
    _out(json.dumps({k: v for k, v in record.items() if k != "sig"}, indent=2,
                    ensure_ascii=False))
    _out("-" * 72)
    for warning in privacy_warnings(limitations):
        _out(f"warning: limitations holds {warning}; edit it if that is not meant to be public")
    _out("secret scan: " + ("SKIPPED (--without-secret-scan)" if args.without_secret_scan
                            else "gitleaks found nothing"))
    if level == "full" and not args.confirm_full and not _confirm(
            f"This record names {args.repository_url} at {args.commit}. "
            "Publish the repository's name? [y/N] ", ask):
        _err("not published")
        return EXIT_FAILED
    if not args.yes and not _confirm("Publish it? [y/N] ", ask):
        _err("not published")
        return EXIT_FAILED
    return _deliver(record, args, relays)


def _installed_texts() -> Dict[str, str]:
    """sha256 of the text ``pull`` installs for each stored assertion -> its hash,
    so a run's catalogue files name the assertions they are."""
    import hashlib

    from .envelope import assertion_sha256
    from .families import stamp_community

    stored, _evidence = _stored()
    known: Dict[str, str] = {}
    for envelope in stored.values():
        try:
            text = stamp_community(envelope["payload"])
        except OverlayError:  # pragma: no cover - a stored record verified
            continue
        known[hashlib.sha256(text.encode("utf-8")).hexdigest()] = assertion_sha256(envelope)
    return known


def _cmd_dead_code(args: argparse.Namespace) -> int:
    import json

    from . import experiment

    if not args.repo.is_dir():
        _err(f"{args.repo} is not a directory")
        return EXIT_USAGE
    home = paths.catalogue_home()
    text = args.format == "text"
    if text:
        _out(f"running dead-code-maybe --seeds {args.seeds} on {args.repo} without, then "
             f"with, the community files in {home}...")
    outcome = experiment.without_community(args.repo, home, args.seeds,
                                           runner=experiment.run_dead_code)
    hidden, added = outcome.removed, outcome.added
    if not text:
        _out(json.dumps({
            "seeds": args.seeds,
            "left_out": outcome.left_out,
            "without": [{"id": i, "label": label} for i, label in sorted(outcome.before.items())],
            "hidden_by_them": [{"id": i, "label": label} for i, label in hidden],
            "added_by_them": [{"id": i, "label": label} for i, label in added],
        }, indent=2))
        return EXIT_OK
    if not outcome.left_out:
        _out("no file in your catalogue home declares provenance: community; nothing ran")
        return EXIT_OK
    _out(f"left out of the first run ({len(outcome.left_out)}):")
    for name in outcome.left_out:
        _out(f"  {name}")
    _out(f"without them {len(outcome.before)} candidates, with them {len(outcome.after)}: "
         f"{len(hidden)} hidden by them, {len(added)} added by them")
    for _id, label in hidden:
        _out(f"  hidden   {label}")
    for _id, label in added:
        _out(f"  added    {label}")
    return EXIT_OK


def _stored() -> Tuple[Dict[Tuple[str, str], Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    from .pull import PullReport, collect, collect_evidence

    report = PullReport()  # the store holds only records this client wrote
    return collect(paths.store_dir(), report), collect_evidence(paths.store_dir(), report)


def _withdrawn() -> Set[Tuple[str, str]]:
    """What the stored retractions withdraw, as (key, record hash)."""
    from .pull import PullReport, collect_retractions, withdrawn_by

    return withdrawn_by(collect_retractions(paths.store_dir(), PullReport()))


def _reasons(stored: Dict[Tuple[str, str], Dict[str, Any]],
             evidence: Dict[str, Dict[str, Any]], followed: Set[str],
             refused: Set[str]) -> Dict[str, str]:
    """Assertion hash -> why it installs although no followed key signed it."""
    from .policy import decide, load_policy

    reasons = {a.hash: f"adopted ({a.basis})" if a.basis else "adopted"
               for a in lists.read_adopted(paths.adopted_path())}
    for sha, why in decide(load_policy(paths.policy_path()), stored, evidence,
                           followed, refused).items():
        reasons.setdefault(sha, why)
    return reasons


def _counted_evidence(followed: Set[str],
                      refused: Set[str]) -> Callable[[Dict[str, Any]], bool]:
    """The test for evidence from one of the reader's evidence keys."""
    from .policy import load_policy
    from .pull import is_refused

    policy = load_policy(paths.policy_path())
    return lambda record: (policy.counts_evidence_from(record, followed)
                           and not is_refused(record, refused))


def _is_terminal() -> bool:
    """Whether a person is at both ends: the question can be read and answered."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def _offer_project_key(ask: Callable[[str], str]) -> None:
    """Put, at most once, the question whether to follow the project's key.

    Only when the follow list is empty, the question was never answered, the
    reader does not refuse that key, and a person is at a terminal: a script,
    a pipe or an agent's shell is never asked, and nothing is remembered for
    them, so the person is still asked later. Why this is a question and not
    a default: ``lists.py``, OFFERS."""
    follows, offers = paths.follows_path(), paths.offers_path()
    if (lists.read_follows(follows)
            or lists.OFFER_PROJECT_KEY in lists.read_offers(offers)
            or lists.PROJECT_KEY in _refused() or not _is_terminal()):
        return
    _out("You follow no key yet, so pull installs nothing.")
    _out("The hypergumbo project signs its own catalogue additions with the key")
    _out(f"  {lists.PROJECT_KEY}")
    _out("Following it installs what that key, and the agents it delegates to, sign:")
    _out("as community files, which can add findings and never remove one.")
    _out("This is asked once. `hypergumbo social follow KEY` and `unfollow KEY` "
         "change it later.")
    accepted = _confirm("Follow the project's key? [y/N] ", ask)
    if accepted:
        lists.add_follow(follows, lists.PROJECT_KEY, lists.PROJECT_LABEL)
    lists.record_offer(offers, lists.OFFER_PROJECT_KEY, accepted)
    _out("following the project's key" if accepted else "not followed")


def _scheduled_report(report: Any, stored: Any, evidence: Any, withdrawn: Any,
                      followed: Set[str], refused: Any) -> None:
    """What a scheduled pull prints: nothing, unless new work arrived from a
    person who has withdrawn or contradicted work on record here. Then the
    new files of that person and those lines, as ``pull`` prints them."""
    from .envelope import assertion_sha256
    from .pull import installed_name, is_refused, on_record
    from .roles import answerable

    counts = _counted_evidence(followed, refused)
    by_name = {installed_name(e): e for e in stored.values() if not is_refused(e, refused)}
    new = [(path, by_name[path.name]) for path in report.installed]
    for person in sorted({answerable(e) for _path, e in new}):
        lines = on_record(person, stored, evidence, withdrawn, counts,
                          {assertion_sha256(e) for _path, e in new})
        if not lines:
            continue
        for path, envelope in new:
            if answerable(envelope) == person:
                _out(f"installed {path}")
        _out(f"on record for {person[:8]}, who answers for new work above:")
        for line in lines:
            _out(f"  {line}")


def _scheduled_pull_allowed() -> Optional[bool]:
    """Whether the reader allowed scheduled pulls; None when never asked."""
    answer = lists.read_offers(paths.offers_path()).get(lists.OFFER_SCHEDULED_PULL)
    return None if answer is None else answer == lists.OFFER_ANSWERS[0]


def _offer_scheduled_pull(ask: Callable[[str], str]) -> None:
    """Put, at most once, the question whether pull may run on a schedule.

    Asked of a person at a terminal by their first ``social pull``, after the
    question about the project's key when that one is put. Enter means no.
    hypergumbo installs no timer: a yes only lets ``pull --scheduled`` work,
    and ``social schedule`` prints the lines a reader adds themselves."""
    if _scheduled_pull_allowed() is not None or not _is_terminal():
        return
    _out("Pull can also run on a schedule. It is off unless you say yes.")
    _out("A scheduled pull fetches and installs as this one does, and prints")
    _out("nothing unless new work arrives from a key that has withdrawn or")
    _out("contradicted work on record. hypergumbo installs no timer itself:")
    _out("`hypergumbo social schedule` prints the lines to add. Publishing is")
    _out("never scheduled.")
    _out("This is asked once. `hypergumbo social schedule on` and `off` change "
         "it later.")
    accepted = _confirm("Allow scheduled pulls? [y/N] ", ask)
    lists.record_offer(paths.offers_path(), lists.OFFER_SCHEDULED_PULL, accepted)
    _out("scheduled pulls allowed; `hypergumbo social schedule` prints the timer lines"
         if accepted else "scheduled pulls not allowed")


#: What ``social schedule`` prints for the reader to install. hypergumbo
#: writes to no crontab and no unit directory itself.
SCHEDULE_LINES = (
    "To run it every six hours, add ONE of these yourself:",
    "",
    "  cron (`crontab -e`):",
    "    17 */6 * * * hypergumbo social pull --from-git --scheduled",
    "",
    "  systemd, two files in ~/.config/systemd/user/, then",
    "  `systemctl --user enable --now hypergumbo-social-pull.timer`:",
    "    hypergumbo-social-pull.service",
    "      [Service]",
    "      Type=oneshot",
    "      ExecStart=hypergumbo social pull --from-git --scheduled",
    "    hypergumbo-social-pull.timer",
    "      [Timer]",
    "      OnCalendar=0/6:17",
    "      Persistent=true",
    "      [Install]",
    "      WantedBy=timers.target",
    "",
    "A scheduled pull prints nothing unless new work arrives from a key that",
    "has withdrawn or contradicted work on record. Publishing is never",
    "scheduled.",
)


def _cmd_schedule(args: argparse.Namespace) -> int:
    if args.state is not None:
        lists.record_offer(paths.offers_path(), lists.OFFER_SCHEDULED_PULL,
                           args.state == "on")
    allowed = _scheduled_pull_allowed()
    if not allowed:
        _out("scheduled pulls: not allowed"
             + (" (never asked)" if allowed is None else "")
             + "; `hypergumbo social schedule on` allows them")
        return EXIT_OK
    _out("scheduled pulls: allowed; `hypergumbo social schedule off` stops them")
    for line in SCHEDULE_LINES:
        _out(line)
    return EXIT_OK


def _cmd_pull(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    from . import mirrors
    from .evidence import describe
    from .pull import (
        PullReport,
        collect,
        collect_evidence,
        collect_retractions,
        evidence_by_subject,
        install,
        installed_name,
        is_refused,
        keep,
        merge,
        on_record,
        reject_foreign,
        standing,
    )
    from .envelope import assertion_sha256
    from .roles import answerable

    if args.scheduled and not _scheduled_pull_allowed():
        _err("scheduled pulls are not allowed: nothing fetched, nothing installed. "
             "`hypergumbo social schedule on` allows them")
        return EXIT_USAGE
    report = PullReport()
    if args.from_git:
        relays = lists.read_relays(paths.relays_path())
        sources = lists.read_sources(paths.sources_path())
        if not sources and not any(r.mirror for r in relays):
            _err("nothing to pull from: add a Git source with `hypergumbo social "
                 "sources add URL`, or a relay that has a mirror with `hypergumbo "
                 "social relays add ADDRESS --mirror URL`")
            return EXIT_USAGE
        results, ok = mirrors.sync_all(relays, paths.cache_dir(), sources)
        for result in results:
            if result.path is None:
                _err(f"could not fetch {result.url}: {result.detail}")
        if not ok:
            _err("no mirror or source could be fetched; nothing installed")
            return EXIT_FAILED
        roots = [r.path for r in results if r.path is not None]
    else:
        roots = list(args.from_dir)
    retractions = merge(collect_retractions(root, report) for root in roots)
    keep(paths.store_dir(), merge(collect(root, report) for root in roots),
         merge(collect_evidence(root, report) for root in roots), retractions)
    stored, evidence = _stored()
    if not args.scheduled:
        _offer_project_key(ask)
        _offer_scheduled_pull(ask)
    followed = {f.key for f in lists.read_follows(paths.follows_path())}
    refused = _refused()
    reject_foreign(retractions, [*stored.values(), *evidence.values()], report, refused)
    withdrawn = _withdrawn()
    evidence = standing(evidence, withdrawn, refused)
    install(stored, followed, paths.catalogue_home(), report,
            _reasons(standing(stored, withdrawn, refused), evidence, followed, refused),
            refused=refused, withdrawn=withdrawn)
    if args.scheduled:
        _scheduled_report(report, stored, evidence, withdrawn, followed, refused)
        return EXIT_OK
    for path in report.installed:
        _out(f"installed {path}")
    grouped = evidence_by_subject(evidence)
    hidden = 0
    for label, sha in report.present:
        if sha in report.because:
            _out(f"because   {label}: {report.because[sha]}")
        for record in grouped.get(sha, []):
            if is_refused(record, refused):
                hidden += 1
            else:
                _out(f"evidence  {label}: {describe(record)}")
    for label in report.withdrawn:
        _out(f"withdrawn {label}: withdrawn by its author")
    # Beside new work, what else its person has on record here (the acts,
    # never a number: ``pull.on_record``).
    counts = _counted_evidence(followed, refused)
    by_name = {installed_name(e): e for e in stored.values() if not is_refused(e, refused)}
    new = [by_name[path.name] for path in report.installed]
    for person in sorted({answerable(e) for e in new}):
        lines = on_record(person, stored, evidence, withdrawn, counts,
                          {assertion_sha256(e) for e in new})
        if lines:
            _out(f"on record for {person[:8]}, who answers for new work above:")
        for line in lines:
            _out(f"  {line}")
    for path in report.removed:
        _out(f"removed   {path} "
             + ("(signed by a key you refuse)" if path in report.removed_refused else
                "(withdrawn by its author)" if path in report.removed_withdrawn else
                "(no longer followed, adopted or admitted by your policy)"))
    for path in report.kept_vouched:
        _out(f"kept      {path} (withdrawn by its author, but you vouched for it)")
    for reason in report.rejected:
        _err(f"rejected {reason}")
    if hidden:
        _out(f"{hidden} evidence record(s) from keys you refuse not shown")
    _out(f"{len(report.installed)} installed, {report.unchanged} unchanged, "
         f"{len(report.removed)} removed, {report.not_followed} from authors you do "
         f"not follow, {report.refused} from keys you refuse, "
         f"{len(report.withdrawn)} withdrawn by their authors, "
         f"{len(report.rejected)} rejected")
    return EXIT_OK


def _cmd_suggest(args: argparse.Namespace) -> int:
    from . import experiment
    from .applies_to import format_spec, match
    from .evidence import describe
    from .policy import load_policy
    from .pull import evidence_by_subject, is_followed, is_refused, on_record, standing
    from .roles import answerable, signed_by

    if not args.repo.is_dir():
        _err(f"{args.repo} is not a directory")
        return EXIT_USAGE
    deps, languages = experiment.repo_facts(args.repo)
    everything, evidence = _stored()
    followed = {f.key for f in lists.read_follows(paths.follows_path())}
    policy = load_policy(paths.policy_path())
    refused = _refused()
    withdrawn = _withdrawn()
    stored = standing(everything, withdrawn, refused)
    evidence = standing(evidence, withdrawn, refused)
    reasons = _reasons(stored, evidence, followed, refused)
    grouped = evidence_by_subject(evidence)
    authors: Dict[str, List[str]] = {}
    first: Dict[str, Dict[str, Any]] = {}
    left_out: Dict[str, Dict[str, Any]] = {}
    for (author, sha), envelope in sorted(stored.items()):
        if is_refused(envelope, refused):
            left_out[sha] = envelope
            continue
        authors.setdefault(sha, []).append(author)
        first.setdefault(sha, envelope)
    # An assertion signed only by refused keys is not offered at all.
    skipped = sum(1 for sha, envelope in left_out.items() if sha not in first
                  and match(envelope["applies_to"], deps, languages))
    offered = {sha for _author, sha in stored}
    gone = {sha for (_author, sha), envelope in everything.items() if sha not in offered
            and match(envelope["applies_to"], deps, languages)}
    shown = 0
    for sha in sorted(first, key=lambda s: (first[s]["family"], s)):
        envelope = first[sha]
        found = match(envelope["applies_to"], deps, languages)
        if not found:
            continue
        shown += 1
        signers = authors[sha]
        if any(is_followed(stored[(a, sha)], followed) for a in signers):
            status = "installed: you follow its author"
        elif sha in reasons:
            status = f"installed: {reasons[sha]}"
        else:
            status = "not installed"
        _out(f"{sha[:16]}  {shown_family(envelope['family'])}  by "
             f"{', '.join(signed_by(stored[(a, sha)]) for a in signers)}  "
             f"[{status}]")
        matched = [m.condition for m in found]
        _out("    applies here: " + "; ".join(
            f"{format_spec(m.condition)} ({m.basis})" for m in found))
        rest = [c for c in envelope["applies_to"] if c not in matched]
        if rest:
            _out("    not seen here: " + "; ".join(format_spec(c) for c in rest))
        for record in grouped.get(sha, []):
            if is_refused(record, refused):
                continue
            counted = policy.counts_evidence_from(record, followed)
            _out(f"    evidence: {describe(record)}"
                 + ("" if counted else "  (not from one of your evidence keys)"))
        for person in sorted({answerable(stored[(a, sha)]) for a in signers}):
            for line in on_record(person, everything, evidence, withdrawn,
                                  _counted_evidence(followed, refused), {sha}):
                _out(f"    on record for {person[:8]}: {line}")
    if skipped:
        _out(f"{skipped} left out: signed only by keys you refuse")
    if gone:
        _out(f"{len(gone)} left out: withdrawn by their authors")
    _out(f"{shown} stored assertion(s) apply to {args.repo}; nothing was installed. "
         "Install one with `hypergumbo social adopt HASH --repo REPO`.")
    return EXIT_OK


def _cmd_adopt(args: argparse.Namespace) -> int:
    from datetime import datetime, timezone

    from . import experiment
    from .applies_to import format_spec, match
    from .envelope import assertion_sha256
    from .pull import PullReport, find_assertion, install, is_refused

    refused = _refused()
    withdrawn = _withdrawn()
    envelope = find_assertion(paths.store_dir(), args.assertion, refused, withdrawn)
    sha = assertion_sha256(envelope)
    if is_refused(envelope, refused):
        _err("that assertion is signed only by a key you refuse; nothing was installed")
        return EXIT_FAILED
    if (envelope["author"], sha) in withdrawn:
        _err("that assertion was withdrawn by its author; nothing was installed")
        return EXIT_FAILED
    if args.repo is None:
        basis = "adopted by hash; no repository checked"
    else:
        found = match(envelope["applies_to"], *experiment.repo_facts(args.repo))
        basis = ("; ".join(f"{format_spec(m.condition)}: {m.basis}" for m in found)
                 or "nothing it names was seen in the repository")
    report = install({(envelope["author"], sha): envelope}, set(), paths.catalogue_home(),
                     PullReport(), {sha: "adopted"}, remove=False)
    if report.rejected:
        _err(f"rejected {report.rejected[0]}")
        return EXIT_FAILED
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    new = lists.add_adopted(paths.adopted_path(), lists.Adopted(sha, basis, day))
    for path in report.installed:
        _out(f"installed {path}")
    _out(f"{'adopted' if new else 'already adopted'} {sha} ({basis})")
    return EXIT_OK


def _cmd_unadopt(args: argparse.Namespace) -> int:
    matches = [a for a in lists.read_adopted(paths.adopted_path())
               if a.hash.startswith(args.assertion)]
    if len(matches) != 1 or len(args.assertion) < 8:
        _err(f"{args.assertion!r} does not name exactly one adopted assertion "
             "(give at least 8 hex digits)")
        return EXIT_USAGE
    lists.remove_adopted(paths.adopted_path(), matches[0].hash)
    _out("unadopted; the next pull removes it unless you follow its author or your "
         "policy admits it")
    return EXIT_OK


def _cmd_policy(args: argparse.Namespace) -> int:
    from .policy import describe_policy, load_policy

    path = paths.policy_path()
    _out(f"{path}{'' if path.is_file() else ' (absent: the default applies)'}")
    for line in describe_policy(load_policy(path)):
        _out(line)
    # Not part of the policy file, and stronger than every line above.
    refused = len(_refused())
    _out("refused keys: " + (
        f"{refused} (their assertions never install, their evidence never counts)"
        if refused else "none"))
    return EXIT_OK


def main(argv: Optional[List[str]] = None, ask: Callable[[str], str] = input) -> int:
    """Run one ``hypergumbo social`` command; return its exit code."""
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    try:
        return _run(args, ask)
    except (IdentityError, lists.ListError, OverlayError, ValueError) as exc:
        _err(str(exc))
        return EXIT_USAGE
    except OSError as exc:
        _err(str(exc))
        return EXIT_USAGE
    except RuntimeError as exc:  # the experiment could not run
        _err(str(exc))
        return EXIT_FAILED


def _run(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    """Run the parsed command with the repository it names declared.

    A PLUGIN COMMAND DECLARES ITS OWN ANALYSIS ROOT (owner's ruling,
    2026-12-25). ``hypergumbo`` hands ``social ...`` to this package before it
    has declared one, so this is where it is declared: for every command whose
    arguments name a repository (``args.repo``), before the command does
    anything, and until it returns or raises. ``tool_path`` then leaves that
    repository's directories out of every ``PATH`` it filters for a launch.
    Asked of the parsed arguments, not listed by command, so a command added
    with a ``repo`` argument is covered without a line here.
    """
    from hypergumbo_core.tool_path import restore_analysis_root, set_analysis_root

    repo = getattr(args, "repo", None)
    if repo is None:
        return _dispatch(args, ask)
    previous = set_analysis_root(repo)
    try:
        return _dispatch(args, ask)
    finally:
        restore_analysis_root(previous)


def _dispatch(args: argparse.Namespace, ask: Callable[[str], str]) -> int:
    if args.cmd == "publish":
        return _cmd_publish(args, ask)
    if args.cmd == "evidence":
        return _cmd_evidence(args, ask)
    if args.cmd == "pull":
        return _cmd_pull(args, ask)
    handler = {
        "init": _cmd_init, "whoami": _cmd_whoami, "follow": _cmd_follow,
        "delegate": _cmd_delegate, "accept-delegation": _cmd_accept_delegation,
        "unfollow": _cmd_unfollow, "following": _cmd_following,
        "refuse": _cmd_refuse, "unrefuse": _cmd_unrefuse, "refused": _cmd_refused,
        "relays": _cmd_relays, "sources": _cmd_sources,
        "suggest": _cmd_suggest,
        "adopt": _cmd_adopt, "unadopt": _cmd_unadopt, "policy": _cmd_policy,
        "dead-code": _cmd_dead_code, "schedule": _cmd_schedule,
    }[args.cmd]
    return handler(args)


# ``python -m hypergumbo_social.cli`` runs the command, as the entry point does.
if __name__ == "__main__":  # pragma: no cover - subprocess-only
    sys.exit(main())
