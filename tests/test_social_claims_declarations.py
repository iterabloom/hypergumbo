# SPDX-License-Identifier: AGPL-3.0-or-later
"""The claims about ``hypergumbo social`` name every command and close over every zone.

``docs/hypergumbo.claims.yaml`` holds twelve claims about the optional
hypergumbo-social package. They say something only about the handlers the
source files under ``docs/hypergumbo-self-catalog/`` list, and about the
zones a claim names, so three things can go quiet without any verdict
changing, and this file holds each:

- A NEW COMMAND NOBODY DECLARED. A ``_cmd_*`` handler missing from the source
  files is a command the claims are silent about. Every handler in
  ``hypergumbo_social/cli.py`` must be in ``social_cli_entry`` and in exactly
  one of the three groups.
- A ZONE NOBODY PROHIBITED. A claim that prohibits ``network`` or
  ``subprocess`` does not see a crossing into a declared zone (measured when
  the claims were written). So for every group and every social zone, the
  zone is either in ``PERMITTED`` below or prohibited by a claim.
- AN ALLOWLIST ENTRY THAT SAYS OTHERWISE. ``docs/hypergumbo.io-allowlist.yaml``
  lists, for each of the three sites, the commands that reach it; a command
  listed there must be in a group that zone is permitted for.
  ``scripts/check-allowlist-commands`` leaves the social package out (it
  follows core's parser), so this is the check those lists get.

The handlers and wrappers are read with ``ast``: this is a root test and runs
where the social package is not installed.
"""
# covers: docs/hypergumbo.claims.yaml, docs/hypergumbo.io-allowlist.yaml, docs/hypergumbo-self-catalog/social_cli_sources.yaml, docs/hypergumbo-self-catalog/social_local_sources.yaml, docs/hypergumbo-self-catalog/social_send_sources.yaml, docs/hypergumbo-self-catalog/social_pull_sources.yaml, packages/hypergumbo-social/src/hypergumbo_social/cli.py, packages/hypergumbo-social/src/hypergumbo_social/zones.py
from __future__ import annotations

import ast
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]
CATALOGUE = REPO / "docs" / "hypergumbo-self-catalog"
SOCIAL = REPO / "packages" / "hypergumbo-social" / "src" / "hypergumbo_social"

GROUPS = ("social_local_entry", "social_send_entry", "social_pull_entry")
ZONES = {"social_record_send": "send_record", "social_nested_run": "run_own_dead_code",
         "social_mirror_fetch": "mirror_git"}
#: The zones each group of commands may reach; the claims file's comment
#: carries the same table.
PERMITTED = {
    "social_local_entry": {"social_nested_run"},
    "social_send_entry": {"social_record_send", "social_nested_run"},
    "social_pull_entry": {"social_mirror_fetch"},
}
#: The allowlist site that is each zone's one door.
SITES = {
    "social_record_send": ("hypergumbo_social.socks5", "open_tunnel"),
    "social_nested_run": ("hypergumbo_social.zones", "run_own_dead_code"),
    "social_mirror_fetch": ("hypergumbo_social.zones", "mirror_git"),
}


def _handlers() -> set[str]:
    tree = ast.parse((SOCIAL / "cli.py").read_text(encoding="utf-8"))
    return {n.name for n in tree.body
            if isinstance(n, ast.FunctionDef) and n.name.startswith("_cmd_")}


def _declared(label: str) -> set[str]:
    data = yaml.safe_load(
        (CATALOGUE / f"{label.removesuffix('_entry')}_sources.yaml").read_text())
    assert data["taint_label"] == label
    (row,) = data["sources"]["python"]
    assert row["module"] == "hypergumbo_social.cli" and row["start_at"] == "callee"
    return set(row["functions"])


def _claims() -> list[dict]:
    return yaml.safe_load((REPO / "docs" / "hypergumbo.claims.yaml").read_text())["claims"]


def test_every_command_handler_is_a_declared_source_in_exactly_one_group() -> None:
    handlers = _handlers()
    assert len(handlers) >= 20, "the handlers were not found: the test proves nothing"
    assert _declared("social_cli_entry") == handlers
    groups = [_declared(g) for g in GROUPS]
    assert set().union(*groups) == handlers
    assert sum(len(g) for g in groups) == len(handlers), "a handler is in two groups"


def test_each_zone_file_names_a_wrapper_that_exists() -> None:
    tree = ast.parse((SOCIAL / "zones.py").read_text(encoding="utf-8"))
    defined = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    for zone, function in ZONES.items():
        data = yaml.safe_load((CATALOGUE / f"{zone}_sinks.yaml").read_text())
        assert data["zone"] == zone
        assert data["sinks"]["python"] == [
            {"module": "hypergumbo_social.zones", "functions": [function]}]
        assert function in defined


def test_every_zone_a_group_is_not_permitted_is_prohibited_by_a_claim() -> None:
    prohibited = {(c["constraint"]["taint_flow"]["source_taint"],
                   c["constraint"]["taint_flow"]["prohibited_sink_zone"])
                  for c in _claims() if "taint_flow" in c.get("constraint", {})}
    missing = [(group, zone) for group in GROUPS for zone in ZONES
               if zone not in PERMITTED[group] and (group, zone) not in prohibited]
    assert not missing, f"no claim prohibits: {missing}"
    contradicted = [(group, zone) for group in GROUPS for zone in PERMITTED[group]
                    if (group, zone) in prohibited]
    assert not contradicted, f"permitted here and prohibited by a claim: {contradicted}"
    # The raw boundaries, per group, and the write claim over every command.
    for group in GROUPS:
        assert (group, "network") in prohibited and (group, "subprocess") in prohibited
    assert ("social_cli_entry", "host_fs") in prohibited


def test_the_allowlist_lists_only_commands_whose_group_may_reach_the_zone() -> None:
    allowlist = yaml.safe_load((REPO / "docs" / "hypergumbo.io-allowlist.yaml").read_text())
    modules = allowlist.get("modules", allowlist)
    group_of = {h: g for g in GROUPS for h in _declared(g)}
    for zone, (module, function) in SITES.items():
        (site,) = [s for s in modules[module]["sites"] if s["function"] == function]
        assert site["zone"] == zone
        assert site["commands"], f"{module}.{function} lists no command"
        for command in site["commands"]:
            words = command.split()
            assert words[0] == "social", command
            handler = "_cmd_" + words[1].replace("-", "_")
            assert handler in group_of, f"{command!r} names no handler"
            assert zone in PERMITTED[group_of[handler]], (
                f"the allowlist says {command!r} reaches {zone}, which the claims "
                f"prohibit for {group_of[handler]}")
