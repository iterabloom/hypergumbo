<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Reviewing hypergumbo's I/O allowlist, step by step

The README's security section says that every place in hypergumbo's source that writes or deletes a file, starts a
process, opens a network connection, imports code by a name computed at run time, or changes the environment is
listed in an allowlist, [`docs/hypergumbo.io-allowlist.yaml`](hypergumbo.io-allowlist.yaml), and that its author
reviewed every entry of hypergumbo itself, with an LLM. This page shows how that review is prepared and done, from a
fresh clone, so that anyone can repeat it and check the machine's part.

Each step is a few commands whose output you can open and read before going on. Run them all in one shell: they
share the variable `R`, the directory every output goes to. The scripts are short; their opening
docstrings say what each one does and what it does not. The tracker package (`hypergumbo_tracker`) has its own entries
in the same file; this review leaves them out, as the README does.

**What the machine does and what you do.** Steps 1 to 6 are mechanical: they find the places, lay the allowlist's
claims beside them, and print the code around each place, with the code it reaches. Step 7 is the review itself, and
it is judgement: for each entry, do the claims match the code?

**Needs:** Linux or macOS, git, Python 3.10 or newer, Node.js with npm (for step 3), and about 11 GB of free memory
for step 3, which takes 10 to 20 minutes. Every other step takes seconds to a few minutes.

## 0. Get the code and the tools

```bash
git clone https://github.com/iterabloom/hypergumbo
cd hypergumbo
R=../io-review && mkdir -p "$R"          # every output goes here, outside the checkout
git rev-parse HEAD > "$R/commit.txt"      # the code this review is of

python3 -m venv .venv && . .venv/bin/activate
pip install -c .ci/constraints.txt -e packages/hypergumbo-core -e packages/hypergumbo-lang-mainstream \
    -e packages/hypergumbo-lang-common -e packages/hypergumbo-lang-extended1 -e packages/hypergumbo-lang-scip-python

npm install -g --prefix ~/.local/scip-python @sourcegraph/scip-python@0.6.6
export PATH="$HOME/.local/scip-python/bin:$PATH"
```

The `pip` line installs the analyzers that build hypergumbo's map of itself in step 3, at the versions CI uses
(`.ci/constraints.txt`). scip-python 0.6.6 is the version hypergumbo's own tests and scheduled runs use.

## 1. Find every place that needs an entry

```bash
scripts/check-io-allowlist
scripts/check-io-allowlist --list > "$R/all-sites.tsv"
grep -v '^hypergumbo-tracker' "$R/all-sites.tsv" > "$R/sites.tsv"
```

[`scripts/check-io-allowlist`](../scripts/check-io-allowlist) reads the source of every package under `packages/*/src`
with Python's own parser and finds each call of a kind it is told is risky. It imports nothing from hypergumbo, so a
fault in hypergumbo cannot hide a place from it. Run without arguments, it is the gate CI runs: it must print `OK`,
which means every place has an entry and no entry is left over. With `--list` it prints one place per line: package,
module and line, enclosing function, family, call. The `grep` keeps hypergumbo's own places and drops the tracker's.

## 2. Lay each entry beside its places: the reading sheet

```bash
scripts/build-reading-sheet "$R/sites.tsv" > "$R/READING_SHEET.md"
```

[`scripts/build-reading-sheet`](../scripts/build-reading-sheet) writes one table row per allowlist entry: where the
place is (`gitleaks:257` is line 257 of `hypergumbo_core/gitleaks.py`), the function and the call, then the four
things the entry claims (the zone the code may touch, its target, the commands that reach it, its purpose), and an
empty last column for your verdict. The rows are grouped by family and numbered in reading order. It refuses if the
allowlist and the list from step 1 disagree.

## 3. Build hypergumbo's map of its own code

```bash
HYPERGUMBO_SCIP_PYTHON=1 NODE_OPTIONS=--max-old-space-size=11000 \
    python -m hypergumbo_core survey . --out "$R/self-map.json"
```

This is the one step that uses hypergumbo's own analysis (`python -m hypergumbo_core` is the `hypergumbo` command;
the packages installed in step 0 do not include the one that adds the short name). It writes a map of every function in the repository and of
which function calls which. `HYPERGUMBO_SCIP_PYTHON=1` adds the scip-python pass, which works out which class each
method call goes to; without it, the map misses what such calls reach. `NODE_OPTIONS` gives scip-python the memory
this repository needs.

## 4. Cut out what each place's function reaches

```bash
scripts/site-slices --map "$R/self-map.json" --sites "$R/sites.tsv" --out "$R/slices"
```

[`scripts/site-slices`](../scripts/site-slices) takes, for each function that holds a place, hypergumbo's forward
slice from it: the functions it calls and refers to, two calls deep. It refuses a map that the scip-python pass did
not contribute to, because that backend falls back to the plain map without a word. It writes one slice per function
and `slices/index.tsv`, which gives each function's first and last line.

## 5. Print the helpers that many places share, once

```bash
mkdir -p "$R/reports"
scripts/show-site-reach --shared-from "$R/slices" --at-least 4 > "$R/shared.tsv"
scripts/show-site-reach --print-shared "$R/shared.tsv" > "$R/reports/000_SHARED_HELPERS.txt"
```

A few helpers (the zone roots, the checks every safety-zone wrapper makes) are reached from many places. These two
commands list the ones reached from 4 or more functions and print their code once, so that the reports in step 6
can name them without repeating them. [`scripts/show-site-reach`](../scripts/show-site-reach) is the script step 6
runs too.

## 6. Write one report per row

```bash
scripts/write-site-reports "$R/READING_SHEET.md" "$R/slices" "$R/shared.tsv" "$R/reports"
```

[`scripts/write-site-reports`](../scripts/write-site-reports) runs `scripts/show-site-reach SITE --whole` for each
row and saves what it prints as `reports/NNN_<site>.txt`, where `NNN` is the row's number. It prints one line per row
and a total, and exits 1 if any report failed. Each report holds, top to bottom:

1. **What the allowlist claims** about the function, all of its entries, from
   [`scripts/show-site`](../scripts/show-site).
2. **The whole function**, never cut, with the listed lines marked `>`.
3. **What it reads from its own module:** constants in full, other functions by name and length.
4. **Who calls or refers to it**, one step back, found by name.
5. Under a line of `=`, **what it reaches**, from the slice of step 4: in full, the functions and constants that
   feed or guard the marked lines; by name only, each with its reason, everything else the slice reached (a
   function it calls that neither feeds nor guards them, with the line of the call; a function with rows of its own;
   a shared helper from step 5; a class; a name outside the repository).
6. **A cross-check** that does not rely on hypergumbo: every module-level name the function uses, read plainly from
   its source, must be in the slice. A name that is not is printed as `NOT IN THE SLICE`, and its code is then not
   among what the report prints in full.

Parts 1 to 4 and the cross-check read the source with Python's parser alone. Part 5 rests on hypergumbo's map: a call
the map did not resolve is absent from it, and the cross-check catches such a miss only for names the function uses
directly. A function printed at the second step is not followed further.

## 7. Read each row and decide

Read `reports/000_SHARED_HELPERS.txt` first. Then, for each row of `READING_SHEET.md`, open its report and write in
the verdict column either `agree` or the doubt in a few words. A doubt is enough; you do not need to prove it.

What to check, by family:

- **network:** a download happens only from an install command (`install-gitleaks`, `install-embeddings`,
  `add-extras`). Where an embedding model is loaded during analysis, it is loaded from the local cache only and
  never fetched.
- **process:** each program started is the one the row names, and the program and its options are fixed by
  hypergumbo, not read from the analysed repository, unless the row says so. Read the target column of each analysis
  backend: two of them run the analysed repository's own code (rust-analyzer its `build.rs` and proc macros, scip-java its Maven or Gradle
  build). Check what turns each one on.
- **fs_write:** each write lands inside the zone the row names. The `safety_zones` rows come first: check that each
  wrapper's zone matches its name and that the wrappers that delete check their zone. Every other row writes
  only through a wrapper, or to the zone it names.
- **dynamic_import:** the name imported is one hypergumbo defines, never one read from the analysed repository.
- **env_write:** the variable is one of this process, set from a value hypergumbo defines or saved itself, never from
  the analysed repository; one set during analysis is restored afterwards, or gives way to a value you set.

## 8. Keep the result

Keep `READING_SHEET.md` with its verdicts, and `commit.txt` beside it: together they say what was read and what was
decided. A row you disagree with is a bug report: open an issue, or, if it could be exploited, report it as
[SECURITY.md](../SECURITY.md#reporting-a-vulnerability) describes.
