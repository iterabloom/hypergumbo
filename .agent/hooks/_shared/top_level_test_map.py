#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Map top-level source files to matching ``tests/test_*.py`` (WI-jozan).

`scripts/smart-test` uses `hypergumbo slice --files` for reverse-slice to
find test files that depend on changed source. That reverse-slice covers
the `packages/*/src/**` tree (what hypergumbo understands as source), but
not the top-level Python infrastructure — `.agent/hooks/_shared/*.py` and
`scripts/*`. A PR that only touches those produces an empty slice result
and the per-PR gate (`.woodpecker/woodpecker.yml`) skips pytest entirely, so agent
infrastructure regressions are not caught until the 4-hour full-suite
cycle (the gap closed by WI-javan at full-suite level; this module
closes it at the per-PR level).

The mapping rule is a **separator-insensitive prefix match**: a changed
source maps to every ``tests/test_<stem>*.py`` whose stem, reduced to
lowercase alphanumerics, starts with the source's basename reduced the
same way. So ``scripts/agent-supervisor`` reaches both
``test_agent_supervisor.py`` and ``test_agent_supervisor_meta_breaker.py``.
Files with no matching test are silently skipped; the caller falls back to
its normal behaviour (running only the slice-found tests, or writing an
empty manifest). False positives (a test that does not actually exercise
the changed file) are preferred over false negatives (a regression that
sneaks past the per-PR gate), which is why this module does not try to
enforce import-graph correctness — that is the reverse-slice's job for the
code it can reach.

Both halves of that rule are load-bearing, and the original 1:1 exact-match
rule failed WI-bisar on both (measured 2026-07-30: 27 of 73 root tests were
reachable from any top-level source):

* **Prefix**, because a script's tests are routinely split across files —
  one exact name reached one of them and left the rest selected by nothing.
* **Separator-insensitive**, because separator placement drifts between a
  script's name and its tests. ``scripts/auto-pr`` collapses to ``auto_pr``
  while its eleven test files are named ``test_autopr_*``; a plain prefix
  match still reaches **zero** of them, since ``test_autopr_x`` does not
  start with ``test_auto_pr``. Comparing with separators removed is the only
  one of the two that fixes the case that motivated the change.

``_shared/`` accepts ``.sh`` as well as ``.py``. That directory holds 13
shell helpers against 8 Python ones, so requiring ``.py`` there left most of
a directory this module claims to cover unreachable — while ``scripts/``
already accepted ``.py``, ``.sh`` and extensionless names. The asymmetry was
not a decision, just an omission.

Vendor hook dirs (``.agent/hooks/<vendor>/<name>.(sh|py)``, INV-lizor
re-scope 2026-08-01) map two ways at once: the name-based rule above (so
``session-start.sh`` reaches ``test_session_start_*``), UNIONED with the
cross-vendor parity floor ``VENDOR_HOOK_PARITY_TESTS`` — every vendor hook
is a thin wrapper sourcing ``_shared`` logic (the AGENTS.md Vendor Parity
table), so the tests that pin that wiring must run for ANY vendor-hook
change, including hooks whose names match no test at all
(``post-tool-use-transcript.sh``). The floor is existence-checked, never
invented.

``.githooks/**`` is deliberately NOT mapped — a considered decision, not an
omission: its hooks (``reference-transaction``, ``post-checkout``) have no
name-shaped tests, and smart-test's root-suite fallback for unmapped
top-level sources covers them with over-selection instead. Same treatment
as ``scripts/lib/`` (generic basenames would over-match), except that both
now fail LOUD-AND-BROAD in smart-test rather than silently selecting
nothing.

Name-based mapping has a floor: a test named for the *behaviour* it pins
rather than the *file* it covers cannot be reached by any rule of this
shape, and neither can one covering several sources or a non-source
artifact. Those are enumerated in ``KNOWN_UNREACHABLE`` in
``tests/test_top_level_test_map.py``, which ratchets two-sidedly so the list
can only shrink and cannot rot.

THE DECLARATIVE MARKER THAT FLOOR NEEDED NOW EXISTS. A root test may name
its own subjects in its header::

    # covers: .woodpecker/*.yml, scripts/lib/forgejo-api.sh

and every changed path matching one of those globs selects it, beside the
name rules rather than instead of them. This is deliberately a declaration
and not a cleverer heuristic: the tests it exists for are precisely the ones
whose subject no naming convention can express — a pipeline YAML, a
governance file, several sources at once, or the whole production tree. The
patterns are ``fnmatch`` globs against repo-relative paths, so ``*`` crosses
``/`` and over-selects, which is the direction a selector is allowed to be
wrong in. ``tests/test_top_level_test_map.py`` ratchets them two-sidedly
too: a marker that matches nothing in the tree has rotted and fails.

CLI: reads newline-separated changed paths from stdin (each relative to
the repo root), prints one matching ``tests/test_*.py`` path per line,
sorted and deduplicated. Exit code is always 0 — the absence of a match
is normal, not an error.
"""
from __future__ import annotations

import ast
import fnmatch
import re
import sys
from pathlib import Path
from typing import Iterable, List, Tuple


#: Cross-vendor parity tests every vendor-hook change must select (the
#: "floor"). These pin the wiring the AGENTS.md Vendor Parity table
#: requires of every vendor: per-turn hook sources the heartbeat helper,
#: session-start hook sources the shared session-start logic.
VENDOR_HOOK_PARITY_TESTS = (
    "test_touch_heartbeat.py",
    "test_session_start_respawn.py",
)


def _normalized(name: str) -> str:
    """Reduce a name to lowercase alphanumerics for comparison.

    Dropping separators entirely is what lets ``auto-pr`` match
    ``test_autopr_*``; keeping them (in any form) does not.
    """
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _candidate_test_basename(path: str) -> str | None:
    """Return the base name of the expected ``test_<base>.py`` file, or None.

    Rules:
    - ``.agent/hooks/_shared/<name>.py`` or ``.sh`` → ``<name>`` (no
      transformation; those filenames are already snake_case).
    - ``scripts/<name>`` (exactly one path component under ``scripts/``)
      → ``<name>`` with hyphens collapsed to underscores so that
      ``auto-pr`` maps to ``auto_pr`` and ``agent-supervisor`` to
      ``agent_supervisor``. Subdirectory entries (``scripts/lib/x.sh``)
      are skipped because their basenames tend to be generic
      (``forgejo-api.sh``) and the hyphen→underscore heuristic would
      over-match unrelated tests.
    - All other paths return None.
    """
    if path.startswith(".agent/hooks/_shared/"):
        rel = path[len(".agent/hooks/_shared/"):]
        if "/" in rel:
            return None
        for ext in (".py", ".sh"):
            if rel.endswith(ext):
                return rel[: -len(ext)]
        return None
    if path.startswith("scripts/"):
        rel = path[len("scripts/"):]
        if not rel or "/" in rel:
            return None
        # Strip a .py / .sh extension if present, then collapse hyphens.
        stem = rel
        for ext in (".py", ".sh"):
            if stem.endswith(ext):
                stem = stem[: -len(ext)]
                break
        return stem.replace("-", "_")
    return None


def _vendor_hook_basename(path: str) -> str | None:
    """``.agent/hooks/<vendor>/<name>.(sh|py)`` → ``<name>`` with hyphens
    collapsed, or None. ``_shared/`` is not a vendor (it has its own rule),
    and deeper nesting falls through to smart-test's root-suite fallback."""
    if not path.startswith(".agent/hooks/"):
        return None
    parts = path[len(".agent/hooks/"):].split("/")
    if len(parts) != 2 or parts[0] == "_shared":
        return None
    name = parts[1]
    for ext in (".py", ".sh"):
        if name.endswith(ext):
            return name[: -len(ext)].replace("-", "_")
    return None


#: ``# covers: <glob>[, <glob>...]`` in a root test's HEADER — the declarative
#: marker this module's docstring has been promising and ``KNOWN_UNREACHABLE``
#: has been asking for by name. Name-based mapping has a floor, and the floor
#: is not a heuristic problem: a test named for the BEHAVIOUR it pins, or
#: covering several sources, or whose subject is a YAML pipeline file rather
#: than a source at all, cannot be reached by any rule of that shape. Those
#: tests can say what they cover, and nothing else can say it for them.
_COVERS_MARKER = re.compile(r"^#[ \t]*covers:[ \t]*(.+?)[ \t]*$", re.MULTILINE)

#: The header ends at the first real statement. Scanning only the header is what
#: keeps a marker-shaped string inside a test's own FIXTURE from registering as
#: a real declaration — ``test_top_level_test_map.py`` necessarily contains
#: example markers, and they are test data, not claims.
_HEADER_END = re.compile(r"^(import |from |def |class |@)", re.MULTILINE)


def _module_header(text: str) -> str:
    """The part of a module above its first statement, docstring excluded.

    PARSED, NOT PATTERN-MATCHED, and that is not fastidiousness. The regex
    below was the first implementation and it cut the header at the first line
    BEGINNING with ``import `` — which in ``test_rct_public_api_pinned.py`` is
    a line of English inside the module docstring ("the variants attach by /
    import path + signature"). The marker sat after the docstring, the scan
    stopped before it, and the declaration silently did nothing: the test still
    read as unreachable and the failure named the test rather than the parser.
    ``ast`` knows where the docstring ends; a line-start pattern cannot.

    The regex survives as the fallback for a file that does not parse, where
    over-scanning is better than reading no header at all.
    """
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):  # pragma: no cover - unparseable test file
        match = _HEADER_END.search(text)
        return text[: match.start()] if match else text

    body = list(tree.body)
    if body and isinstance(body[0], ast.Expr) and isinstance(
        getattr(body[0], "value", None), ast.Constant
    ) and isinstance(body[0].value.value, str):
        body = body[1:]
    if not body:
        return text
    lines = text.splitlines(keepends=True)
    return "".join(lines[: body[0].lineno - 1])


def declared_coverage(tests_dir: Path) -> List[Tuple[str, str]]:
    """``(glob, test basename)`` for every ``# covers:`` marker in the suite."""
    declared: List[Tuple[str, str]] = []
    for path in sorted(tests_dir.glob("test_*.py")):
        try:
            header = _module_header(path.read_text(encoding="utf-8", errors="ignore"))
        except OSError:  # pragma: no cover - unreadable file on a listed path
            continue
        for raw in _COVERS_MARKER.findall(header):
            for pattern in raw.replace(",", " ").split():
                declared.append((pattern, path.name))
    return declared


def map_to_tests(
    changed_files: Iterable[str],
    repo_root: Path,
    declarations: bool = True,
) -> List[str]:
    """Return sorted deduplicated list of matching ``tests/test_*.py`` paths.

    ``declarations=False`` asks ONLY the name rules, and that distinction is
    load-bearing rather than a convenience. smart-test unions the whole root
    suite for a top-level source the map cannot reach — deliberate
    over-selection for ``.githooks/**`` and ``scripts/lib/**``, whose
    basenames are too generic to map. A ``# covers:`` marker naming
    ``.githooks/*`` would make those paths "mapped" and switch that fallback
    OFF, trading 108 tests for one. A declaration must be able to ADD a test;
    it must never be able to withdraw over-selection. So the fallback asks the
    name rules and the union asks both.

    ``changed_files`` is materialised because it is walked twice — once for
    the name rules and once for the declarations. Passing a generator in and
    silently getting an empty second pass is the shape this repo keeps
    finding.
    """
    changed_files = list(changed_files)
    tests_dir = repo_root / "tests"
    if not tests_dir.is_dir():
        return []
    candidates = [
        (p.name, _normalized(p.name[len("test_"):-len(".py")]))
        for p in sorted(tests_dir.glob("test_*.py"))
    ]
    out: set[str] = set()
    vendor_seen = False
    for raw in changed_files:
        path = raw.strip()
        if not path:
            continue
        base = _vendor_hook_basename(path)
        if base is not None:
            vendor_seen = True
        else:
            base = _candidate_test_basename(path)
        if base is None:
            continue
        prefix = _normalized(base)
        if not prefix:
            # A stem with no alphanumerics (``scripts/-``) would make every
            # ``startswith`` true and select the entire root suite.
            continue
        for name, stem in candidates:
            if stem.startswith(prefix):
                out.add(f"tests/{name}")
    if vendor_seen:
        for name in VENDOR_HOOK_PARITY_TESTS:
            if (tests_dir / name).is_file():
                out.add(f"tests/{name}")

    # The declarative layer runs BESIDE the name rules, not instead of them,
    # and it is additive for the reason INV-lizor limb (a) exists: a source
    # that name-maps to SOME test still leaves coverage living in a
    # map-unreachable one, so a declaration must be able to ADD a test the
    # name rules already decided against.
    declared = declared_coverage(tests_dir) if declarations else []
    if declared:
        for raw in changed_files:
            path = raw.strip()
            if not path:
                continue
            for pattern, name in declared:
                if fnmatch.fnmatchcase(path, pattern):
                    out.add(f"tests/{name}")
    return sorted(out)


def main(argv: List[str]) -> int:
    args = [a for a in argv[1:] if not a.startswith("--")]
    flags = {a for a in argv[1:] if a.startswith("--")}
    if len(args) < 1:
        sys.stderr.write(
            "usage: top_level_test_map.py [--names-only] <repo_root>\n"
        )
        return 2
    repo_root = Path(args[0]).resolve()
    changed = sys.stdin.read().splitlines()
    for match in map_to_tests(
        changed, repo_root, declarations="--names-only" not in flags
    ):
        print(match)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main(sys.argv))
