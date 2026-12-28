<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Archaeology Detect-and-Distill Playbook

A procedure for finding comments and docstrings that tell the history of the code instead of
what is true of it now, and rewriting them as present-tense guidance, without changing one line
of executable code.

**Three owner rules run through it:**
1. **No sub-agent stronger than Opus.** Name the model on every sub-agent call (Phase 4).
2. **Reviewers are not told what is suspected, and they read every block.**
3. **Follow-ups go in separate tracker items.** The round does not fix what it finds in code.

## 1. What archaeology is

A comment states what is true of the code beside it: a rule, a constraint, a hazard, why the
obvious alternative is wrong. **Archaeology** tells how the code came to be:

- what it used to do ("previously", "used to", "the first draft", "was replaced");
- the bug or incident that changed it, and who found what;
- a figure measured once on some corpus or run ("52 of 52", "on 12 repos", "63.9%");
- which PR, commit, audit, phase, batch or date made the change.

That account belongs in the tracker and the commit history, which keep it whole. In a comment
it describes a moment, and the code moves on without it.

**Not archaeology:**
- A tracker or ADR ID on its own. It is a pointer. It may stay, as optional reading; the
  sentence must read complete without it.
- A present-tense rule that contains numbers (a threshold, a cap, a confidence). The scorer
  rates these high; they stay.
- A past incident restated as a present hazard: "doing X without Y produces Z".

## 2. When to run

- When the owner asks for it.
- When the session-start reminder fires. The cadence hook of the concept audit
  (`.agent/hooks/_shared/check_audit_cadence.py`) also counts development commits since the
  last recorded round (`.agent/.last_archaeology_round.json`) and, past the threshold (default
  72, `archaeology.commit_threshold` in `.agent/tracker/config.yaml`), asks the agent to raise
  it with the owner. It is a reminder only: the owner decides whether a round runs and which
  tiers it takes. The two reminders are separate items with separate records.
- After a stretch of fast change by agents. History is written into comments at the moment of
  a fix, so it accumulates with commit volume (section 8 has a measured rate).
- Not in place of the docstring-staleness audit. That audit looks for *wrong* text and picks
  its pool by drift signals; this one looks for *historical* text and picks its pool by
  history score. Reviewers here correct the wrong claims they meet (section 6), but they are
  not sent to look for them.

## 3. Tools

Shipped:
- `scripts/archaeology_heuristic.py`: the scorer. Read its module docstring once; its limits
  are the limits of this procedure.
- `scripts/prose-only-files BASE [--code]`: the `.py` files whose change is comments or
  docstrings only (`--code`: the others). It answers for `.py` files only.
- `scripts/repin-line-citations`: re-pins `path=` / `line=` / `anchor=` citations that an edit
  above them moved.
- `scripts/generate-architecture`: `docs/ARCHITECTURE.md` goes stale when a module docstring's
  first line changes.

Listed in Appendix A, not shipped (WI-mahif asks for them as tested scripts). Copy them to a
working directory outside the repository before a round:
- `sweep.py OUT.json [COMMIT]`: scores every Python file once.
- `counts.py SCAN.json THRESHOLD [TAKEN.tsv ...]`: per-file counts at a threshold, minus the
  files already taken by a higher tier.
- `list_blocks.py FILE`: every comment block and docstring of a file with its line range, no
  judgement.
- `prose_check.py BASE FILE...`: `code` / `docstrings` / `comments` / `unchanged` against a
  base commit. It accepts the extensionless Python scripts that `prose-only-files` skips.

## 4. The procedure

### Phase 0. Pre-work
- No `auto-pr` in flight, dev synced, one branch for the round
  (`<author>/docs/distill-archaeology-<n>`). Every reviewer works in that one checkout.
- Record the base commit: `prose_check.py` takes it as its first argument.

### Phase 1. Detect: one scan, three tiers
1. `python3 sweep.py scan.json` from the repository root, virtualenv active. The file set is
   every tracked `*.py` plus every tracked extensionless file whose first line is a Python
   shebang. A file that does not parse is recorded and does not stop the batch.
2. **The floor is 50 words, always.** The scorer's own default is 10. Its weights are fitted
   to comments of 40 or more words and docstrings of 100 or more; below that one word (a
   "was", a version number) saturates the score. At the default floor the flagged set is about
   thirty times larger, and those scores are outside what the fit supports.
3. Cut tiers, each excluding the files of the ones above it:
   - A: `python3 counts.py scan.json 0.9 > A.tsv`
   - B: `python3 counts.py scan.json 0.8 A.tsv > B.tsv`
   - C: `python3 counts.py scan.json 0.5 A.tsv B.tsv > C.tsv`
4. Report per tier to the owner: blocks, files, comments against docstrings, the per-file list
   in descending order, and mean, quartiles and maximum. Say which figures were read and which
   were only counted. The owner chooses which tiers the round takes.
5. **Keep `scan.json` in the lab notebook, named by its commit.** The next round's comparison
   needs it; without it the earlier commit has to be scored again (`sweep.py OUT.json COMMIT`).

**The score picks files to read. It does not pick blocks to cut.** On the scorer's labelled
sample, about half the docstrings scoring 0.5 or more are history, and those are under a third
of the historical ones. A flagged file is reviewed whole (Phase 4), and nothing is deleted on a
score.

### Phase 2. Read a few before spending
Read the flagged blocks of two or three files yourself before any sub-agent starts. It
calibrates the tier (a docstring that says "fitted", "refit" or "held-out" about a present
design scores as history and is not), and it yields a before/after example to show the owner.

### Phase 3. Group the files
- **Related files go to one reviewer, in a stated order**, so that what it learns in one file
  carries into the next: an analyzer with its tests, a linker family, a script with the tests
  that drive it.
- A group is 2 to 25 files. A file with several hundred blocks gets a group of its own.
- Mark governance paths (`.agent/**` and the scripts AGENTS.md lists). Editing them needs the
  owner's approval before the PR, for a comment as for code.

### Phase 4. Brief the reviewers
One sub-agent per group, in parallel, each given the brief of Appendix B with its file list.

**NO SUB-AGENT STRONGER THAN OPUS.** Every sub-agent this procedure starts, the reviewers here
and any helper in another phase, runs on Opus or a weaker model, never a stronger one. **Name
the model on every sub-agent call.** A sub-agent that is given none inherits the session's
model, so a session on a stronger model hands that model to every reviewer of the batch at
once, and a batch is dozens of long-running agents each reading every block of up to 25 files.
Check the model before launching the batch, not after. If the tool at hand cannot set a
sub-agent's model, stop and ask the owner.

Two more rules are the owner's:
- **Do not tell a reviewer how many blocks are suspected, or which.** A reviewer told "three
  blocks" finds three.
- **A reviewer reads every block of every file**, not the flagged ones. `list_blocks.py`
  makes that checkable: the report states blocks listed and blocks read, and the two are
  equal. A reviewer that finds its blocks by score and keyword reads about a third of a large
  file and reports the file done.

Keep every reviewer's report in one file in the lab notebook.

### Phase 5. Integrate
In this order:
1. **The code-change check over every touched file.** `scripts/prose-only-files BASE --code`
   prints nothing; `prose_check.py` covers the extensionless scripts. The lint error count of
   each file is what it was.
2. **Cross-file leftovers.** One reviewer removes a date or a phrase that another group's
   docstring refers to; one finds a false claim in a file another has already finished. The
   orchestrator fixes these, prose only.
3. **Re-pin line citations** with `scripts/repin-line-citations`, as its own commit. It is the
   one edit to a code file in the PR.
4. **Regenerate generated documents:** `docs/ARCHITECTURE.md` when a module docstring's first
   line changed, and whatever else pre-commit names.
5. The changelog entry.

### Phase 6. Test and ship
- **Run the tests first and write the test manifest second.** `smart-test` counts uncommitted
  changes as part of the change under test, so a manifest written before the run is itself a
  change and the two selections differ.
- The prose-only rule selects tests from recorded evidence, so a round of a few hundred files
  still runs several hundred test files.
- One PR per round, through `auto-pr --detach`. Code fixes do not ride in it: they are filed
  (Phase 8).

### Phase 7. Re-score and report
1. Scan again and give the before/after table at the same thresholds and the same floor.
   **No file is newly flagged.** Keep this scan beside the first.
2. Read a sample of what still scores high and say what it is.
3. Report to the owner:
   - files changed, and files that needed nothing;
   - claims that were false about the code and are corrected, with examples;
   - defects in code or tests that reviewers found and could not touch, with the tracker item
     of each (Phase 8);
   - history deliberately left, and why;
   - stale text out of the round's reach (section 5).
4. After the prose PR merges, record the round so the reminder counts from it:
   `scripts/concept-audit-record --archaeology <round>` (for example `round-4`). It refuses
   unless a Markdown write-up whose path contains "archaeology" (the round's
   `archaeology_<name>_<date>/README.md` in the lab notebook) postdates the previous round.

### Phase 8. Follow-ups go in separate tracker items
Reviewers are confined to prose, so what they find in code is listed, not fixed, and **each
finding becomes its own tracker item**. The round's output is the prose PR plus those items.
After the prose PR merges:
1. Confirm each finding with a repro. A reviewer's report is a claim.
2. Check the tracker for an existing item on the same mechanism before filing.
3. File one item per confirmed finding, with the repro, the file and line, and the reviewer
   group that reported it. A test that does not test what its name says is an `invariant`
   item whose statement is what the test must be able to catch.
4. File the leftovers of section 5 as well, where the text is wrong about the code and not
   only historical.
5. Report the item IDs to the owner. When each is worked is the owner's call, through
   `tracker ready` like any other item.

## 5. What a reviewer cannot change, and where history therefore stays
- Assertion messages, test names, argparse help strings.
- Strings placed under dataclass fields and module constants. The parser does not treat them
  as docstrings, so editing one is a code change.
- Text inside rendered output strings.
- Files that are not Python (`cfg_nodes/*.yaml`, comments in CI workflows).
- Text a test or a tool reads: a `__doc__` use, a phrase a validator searches for, a module
  docstring that is the script's `--help`, the `SCHEMA_VERSION` line `prepare-release` reads.

List these in the report. They are leftovers by construction, not misses.

## 6. What the pass finds besides history
Checking the claims that are kept against the code is about half the value of a round. Expect:
- **False claims**, on the order of one for every three files reviewed: worked numbers the
  code does not compute, wrong thresholds and defaults, dead line citations, names of
  functions, tests and paths that do not exist, a protection a docstring describes and the
  code does not implement.
- **Tests that do not test what their names say:** an assertion that is always true, an
  outcome that depends on file order, a limit that lives in a component the test never runs,
  fixtures that do not produce the condition under test.
- **Code defects:** a crash on a rarely used path, a declared dependency nothing reads, values
  nothing reads.
- **A latent test failure**, because a round's test run puts files in one process that a
  smaller change never runs together.

All of these go to Phase 8.

## 7. Hazards
- **A sub-agent inherits the session's model unless it is given one.** The cap is Opus
  (Phase 4).
- **Concurrent reviewers share one checkout.** Other reviewers' files are off limits, and so
  are state-changing git commands and test runs. The brief forbids all three for that reason.
- **A machine-read comment is code to the check.** Moving a real `# pragma:` to another line
  classifies as `code`, correctly: it changes which lines coverage excludes. Text that quotes
  a directive inside a docstring is prose.
- **A prose edit can fail an unrelated gate.** A reworded docstring moves line citations
  (Phase 5 step 3) and can stale a generated document (step 4).
- **"LIVE.md rule N" in shipped code** points at a file outside the repository. Decide per
  round whether reviewers remove such references.
- **Governance files** need approval before the PR.

## 8. Calibration
Sizes and yields to plan a round by, each from one round on this repository (2026-11-12 and
2026-11-13) and one re-scan (2026-12-01). They are single measurements.

| | Tier A round | Tier B + C round |
|---|---|---|
| Files reviewed | 81, in 12 groups | 330, in 22 groups |
| Files changed | 76 | 321 |
| Flagged blocks, before → after | 95 → 25 at 0.9 | 71 → 17 at 0.8; 405 → 76 at 0.5 |
| False claims corrected | dozens | about 120 |
| Test files the round's run selected | 566 | 479 |

- **What remains after a round** is present-tense rules with numbers in them, and the files of
  a tier the round did not take.
- **Rate of return:** 18 days and about 1,100 commits after the second round, blocks scoring 0.5
  or more had gone from 124 to 256 (files scored: 1,938 to 2,468). Of the 256, 119 were text
  the rounds had left in place, 71 were new or changed text in existing files, and 66 were in
  new files.
- **A round over new text only:** 8 days and about 670 commits after the third round, blocks
  scoring 0.5 or more were 169 in 119 files, but only 18 blocks (in 18 files) were text the
  rounds had not read; the rest had been read and left. A round over those 18 files (2026-12-08:
  774 blocks, 5 groups) changed 16, corrected 17 claims its reviewers found false about the code, and
  took the 0.5 count to 158. To find that text, compare each flagged block's text against the
  previous round's after-scan, file by file.
- **When the new text is not history:** 7 days and about 300 commits after the fourth round, 6
  flagged blocks (in 6 files) were new text, and all 6 were present-tense rules. A round over
  those files (2026-12-15: 904 blocks, 4 groups) still changed all 6: 11 blocks of history the
  score had not flagged, and 10 claims false about the code. The 0.5 count did not move (164).
- **A round over new text only:** 5 days and about 400 commits after the fifth round, 9 flagged
  blocks (in 9 files) were new text. A round over those files (2026-12-20: 1,628 blocks, 4 groups)
  changed 41 blocks in 7 files and corrected 5 claims false about the code; the 0.5 count went
  171 to 170.
- **A round over new text only:** 7 days and about 280 commits after the sixth round, 12 flagged
  blocks (in 12 files) were new text, compared by block text so that text moved by a file split
  does not count as new. A round over those files (2026-12-27: 340 blocks, 3 groups) changed 27
  blocks in 10 files and corrected 28 claims false about the code; the 0.5 count went 181 to 175.
  Its reviewers wrote helper scripts into one shared scratch directory and one overwrote
  another's: give each reviewer a directory of its own in the brief.
- **The scan** takes under 20 seconds on about 2,500 files.

## Appendix A. Helper listings

Run each from the repository root with the virtualenv active. They call the scorer's functions
by name (`blocks_of`, `assess`), so a change to `scripts/archaeology_heuristic.py` can break
them; nothing tests that.

`sweep.py`:

```python
"""python3 sweep.py OUT.json [COMMIT] -> every block of 50+ words in every Python file, scored once.

Without COMMIT the tracked files of the working tree are read; with it, that commit's blobs
(for a baseline of an earlier state). The scorer is the working tree's either way.
"""
import importlib.util, json, subprocess, sys, tokenize
spec = importlib.util.spec_from_file_location("ah", "scripts/archaeology_heuristic.py")
ah = importlib.util.module_from_spec(spec); sys.modules["ah"] = ah; spec.loader.exec_module(ah)
out, commit, floor = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else None), 50
def git(*a):
    return subprocess.run(["git", *a], capture_output=True, check=True).stdout
names = (git("ls-tree", "-r", "--name-only", commit) if commit else git("ls-files")).decode().splitlines()
def raw(p):
    return git("show", f"{commit}:{p}") if commit else open(p, "rb").read()
files, blocks, unreadable = [], [], []
for p in names:
    if not p.endswith(".py"):
        if "." in p.rsplit("/", 1)[-1]:
            continue
        try:
            first = raw(p).split(b"\n", 1)[0]
        except OSError:
            continue
        if not (first.startswith(b"#!") and b"python" in first):
            continue
    files.append(p)
    try:
        for b in ah.blocks_of(raw(p).decode("utf-8"), "all"):
            a = ah.assess(b.text)
            if a.words >= floor:
                blocks.append({"file": p, "start": b.start, "end": b.end, "kind": b.kind,
                               "probability": round(a.probability, 4), "text": b.text})
    except (OSError, UnicodeDecodeError, tokenize.TokenError, SyntaxError, ValueError) as exc:
        unreadable.append([p, str(exc)])
json.dump({"commit": commit, "files": files, "unreadable": unreadable, "blocks": blocks}, open(out, "w"))
print(f"{len(files)} files, {len(unreadable)} unreadable, {len(blocks)} blocks of {floor}+ words", file=sys.stderr)
```

`counts.py`:

```python
"""python3 counts.py SCAN.json THRESHOLD [TAKEN.tsv ...] -> "count<TAB>file", descending, minus files already taken."""
import collections, json, statistics, sys
scan, t = json.load(open(sys.argv[1])), float(sys.argv[2])
taken = {line.split("\t")[-1].strip() for f in sys.argv[3:] for line in open(f) if line.strip()}
per = collections.Counter(b["file"] for b in scan["blocks"] if b["probability"] >= t and b["file"] not in taken)
for path, n in sorted(per.items(), key=lambda kv: (-kv[1], kv[0])):
    print(f"{n}\t{path}")
pool = [per.get(f, 0) for f in scan["files"] if f not in taken]
q = statistics.quantiles(pool, n=4)
print(f"{sum(per.values())} blocks in {len(per)} of {len(pool)} files; mean {statistics.mean(pool):.3f}, "
      f"quartiles {q[0]:g} / {q[1]:g} / {q[2]:g}, max {max(pool)}", file=sys.stderr)
```

`list_blocks.py`:

```python
"""python3 list_blocks.py FILE -> every comment block and docstring with its line range, in file order."""
import importlib.util, sys
spec = importlib.util.spec_from_file_location("ah", "scripts/archaeology_heuristic.py")
ah = importlib.util.module_from_spec(spec); sys.modules["ah"] = ah; spec.loader.exec_module(ah)
path = sys.argv[1]
blocks = ah.blocks_of(open(path, encoding="utf-8").read(), "all")
for b in blocks:
    print(f"===== {path}:{b.start}-{b.end} {b.kind}")
    print(b.text)
print(f"# {len(blocks)} blocks listed", file=sys.stderr)
```

`prose_check.py`:

```python
"""python3 prose_check.py BASE FILE... -> per file: code / docstrings / comments / unchanged against commit BASE."""
import subprocess, sys
from pathlib import Path
from hypergumbo_core.prose_only import classify
base = sys.argv[1]
for p in sys.argv[2:]:
    old = subprocess.run(["git", "show", f"{base}:{p}"], capture_output=True, text=True)
    new = Path(p).read_text(encoding="utf-8")
    was = old.stdout if old.returncode == 0 else None
    print("unchanged" if was == new else classify(was, new), p)
```

## Appendix B. The reviewer brief

Fill `{branch}`, `{base}`, `{desc}`, `{files}` and `{tmp}` (the directory holding the helper
listings) for each group. Write it to a file and hand the sub-agent the path.

```
You are revising the comments and docstrings in a set of related files in this repository (a
Python code-analysis tool). Work from the repository root. The branch `{branch}` is already
checked out. Other reviewers are editing OTHER files in the same checkout at the same time.

YOUR FILES ({desc}; in this order; finish one before starting the next, and carry what you
learn into the next file):
{files}

WHAT COUNTS AS ARCHAEOLOGY: text that tells how the code came to be rather than what is true
of it now — what it used to do, the bug or incident that changed it, a figure measured once on
some corpus or run ("52 of 52", "on 12 repos", "63.9%"), which PR, commit, audit, phase, batch
or date made a change, "previously", "the first draft", "was replaced", "we found that...", who
found what.

WHAT TO DO: review EVERY comment block and docstring (module, class, function) in each file.
To make sure none is missed, list them with
    source .venv/bin/activate && python3 {tmp}/list_blocks.py <file>
which prints every comment block and docstring with its line range, in file order (it makes no
judgement about them). Read each one, and read the code around it when you need to know what
is true now. Where you find archaeology, distill and consolidate it into reader-friendly,
concise, useful, straightforward prose that is pertinent to the code as it is now: the rule,
constraint, hazard, or the reason the obvious alternative is wrong. Keep what a maintainer
needs — if a past incident is the reason for a guard, state it as a present-tense hazard
("doing X without Y produces Z"), not as a story. Delete narrative that carries no present-day
guidance. Tracker work-item IDs (WI-xxxxx, INV-xxxxx) and ADR references may stay, but as
optional pointers for readers interested in the history (e.g. a trailing "(history: WI-foo)");
the sentence must read complete without them. Don't rewrite prose that is already fine, and
don't restyle comments that contain no archaeology. Check the claims you keep against the code
— a comment can be wrong; if one you keep is false about the current code (including a cited
path, name or function that does not exist), correct it to match the code and report it.

HARD CONSTRAINTS:
- Edit ONLY comments and docstrings, and ONLY in your listed files. Do not change executable
  code, non-docstring string literals (including argparse help strings and assertion
  messages), test assertions, or any other file.
- Leave machine-read comments untouched: `# pragma: ...`, `# covers: ...`, `# type: ...`,
  `# noqa ...`, `# axis: ...`, `# fmt: ...`, shebangs, SPDX and encoding lines.
- Keep a module docstring's first line a one-line summary. A linker module's docstring must
  keep opening with "<Subcategory> linker: ...".
- Some tests read docstrings (`__doc__`, `inspect.getdoc`) or grep source text, and some
  scripts print their module docstring as `--help`. Before removing a distinctive phrase,
  search `tests/`, `packages/*/tests/` and `scripts/` for it and for `__doc__` uses on your
  file; if something reads it, keep that text and say so.
- Line-number citations elsewhere may point into your files; ignore them — they are re-pinned
  afterward.
- Run `source .venv/bin/activate && ruff check <file>` on every file you edit (it works on an
  extensionless script too); it must pass if it passed before.
- Do NOT run pytest or smart-test. Do NOT run git commands that change state (add, commit,
  checkout, restore, stash, clean). Never read files ending in `.ops`.
- After finishing each file run, from the repository root:
  `source .venv/bin/activate && python3 {tmp}/prose_check.py {base} <file>`. It must print
  `docstrings`, `comments` or `unchanged` for that file — never `code`. `code` means you
  changed something executable (or broke parsing): fix it before moving on.
- If you find a defect in code or in a test, do not fix it. Report it: it becomes a tracker
  item.

FINAL REPORT (plain text, your final message): per file — how many blocks list_blocks.py listed
and how many you read (they should be equal; if not, say which you skipped and why); how many
blocks you changed, and for each a one-line gist (what history was removed, what present-tense
guidance was kept); any claim you corrected because it was false about the current code; any
defect in code or tests you found and did not touch, with file and line; any archaeology you
deliberately left and why; files you judged to need no change; the final prose_check output
line for each file.
```
