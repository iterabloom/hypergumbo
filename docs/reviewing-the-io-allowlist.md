<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Reviewing hypergumbo's I/O allowlist, step by step

[`scripts/check-io-allowlist`](../scripts/check-io-allowlist) hardcodes a list of risky calls, such as `os.remove` and
`subprocess.run`. It searches hypergumbo's source for them, and each one it finds must have an entry in
[an allowlist](hypergumbo.io-allowlist.yaml), saying what the call is for and what it may touch. In other words, each
entry in the allowlist is an excuse. A justification. A reason. Those excuses were written by AI agents, so they need
checking.

josh-iterabloom reviewed every individual entry of hypergumbo.io-allowlist.yaml himself, in dialog with a frontier LLM,
on [DATE FORTHCOMING, TRANSCRIPT FORTHCOMING].[^1] Here is his method.[^2]

Steps 1 to 6 are mechanical: they find the risky calls and print the code around each one. Step 7 is the review itself,
and it is judgement: for each entry, do the allowlist's claims match the code?

**Needs:** Linux or macOS, git, Python 3.10 or newer, and, for step 3, a machine with 16 GB of memory.

## 0. Install hypergumbo, and get the code to review

This step uses hypergumbo, to install the scip-python backend.

Make a Python environment for the review, and install hypergumbo in it:

```bash
python3 -m venv io-review-env
source io-review-env/bin/activate
pip install hypergumbo==11.2.0
```

Add the scip-python backend[^3]:

```bash
hypergumbo install-backend scip-python
```

Get the code to review, the source that release 11.2.0 was built from[^4]:

```bash
git clone --branch v11.2.0 https://github.com/iterabloom/hypergumbo
cd hypergumbo
```

Make a directory for everything the steps write, outside the clone, and note in it which commit is under review:

```bash
mkdir ../io-review
git rev-parse HEAD > ../io-review/commit.txt
```

Run every command below in this terminal, from inside the clone.

## 1. Find every risky call

```bash
scripts/check-io-allowlist
scripts/check-io-allowlist --list > ../io-review/all-sites.tsv
grep -v '^hypergumbo-tracker' ../io-review/all-sites.tsv > ../io-review/sites.tsv
```

The first command must print `OK`: every risky call it found has an entry, and no entry is left over. The second lists
those calls, one per line, and the third drops the tracker's. This step does not use hypergumbo.

## 2. Lay each entry beside its risky calls: the reading sheet

```bash
scripts/build-reading-sheet ../io-review/sites.tsv > ../io-review/READING_SHEET.md
```

[`scripts/build-reading-sheet`](../scripts/build-reading-sheet) helps you keep track of your verdicts.[^5] This
step does not use hypergumbo.

## 3. Build hypergumbo's map of its own code

```bash
hypergumbo survey . --out ../io-review/self-map.json
```

This step uses hypergumbo: it runs hypergumbo on its own source code. It writes a map of every function in the repository
and of which function calls which.[^6]

## 4. Cut out what each function with a risky call reaches

```bash
scripts/site-slices --map ../io-review/self-map.json --sites ../io-review/sites.tsv --out ../io-review/slices
```

[`scripts/site-slices`](../scripts/site-slices) writes, for each function that makes a risky call, the functions it calls
and refers to, two calls deep[^7]. This step uses hypergumbo, to follow the calls in the map.

## 5. Print the helpers that many of those functions share, once

```bash
mkdir -p ../io-review/reports
scripts/show-site-reach --shared-from ../io-review/slices --at-least 4 > ../io-review/shared.tsv
scripts/show-site-reach --print-shared ../io-review/shared.tsv > ../io-review/reports/000_SHARED_HELPERS.txt
```

Some helpers are reached from many of those functions. This prints the code of those reached from 4 or more, once, so
that the reports in step 6 can name them without repeating them[^8]. This step does not use hypergumbo; it reads what
step 4 wrote.

## 6. Write one report per row

```bash
scripts/write-site-reports ../io-review/READING_SHEET.md ../io-review/slices ../io-review/shared.tsv ../io-review/reports
```

[`scripts/write-site-reports`](../scripts/write-site-reports) saves one report per row as `reports/NNN_<site>.txt`,
where `NNN` is the row's number[^9]. Each report holds, top to bottom:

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

This step does not use hypergumbo. Part 5 comes from what step 4 wrote, so it rests on hypergumbo's map; the other parts
do not[^10].

## 7. Read each row and decide

Read `reports/000_SHARED_HELPERS.txt` first. Then, for each row of `READING_SHEET.md`, open its report and write in
the verdict column either `agree` or the doubt in a few words. A doubt is enough; you do not need to prove it. This step
does not use hypergumbo.

What to check, by family:

- **network:** a download happens only from an install command (`install-gitleaks`, `install-backend`,
  `install-embeddings`, `add-extras`). Where an embedding model is loaded during analysis, it is loaded from the local
  cache only and never fetched.
- **process:** each program started is the one the row names, and the program and its options are fixed by hypergumbo,
  not read from the analysed repository, unless the row says so. Read the target column of each analysis backend: two
  of them run the analysed repository's own code (rust-analyzer its `build.rs` and proc macros, scip-java its Maven or
  Gradle build). Check that neither starts without a yes from the user.
- **fs_write:** each write lands inside the zone the row names. The `safety_zones` rows come first: check that each
  wrapper's zone matches its name and that the wrappers that delete check their zone. Every other row writes only
  through a wrapper, or to the zone it names.
- **dynamic_import:** the name imported is one hypergumbo defines, never one read from the analysed repository.
- **env_write:** the variable is one of this process, set from a value hypergumbo defines or saved itself, never from
  the analysed repository; one set during analysis is restored afterwards, or gives way to a value you set.

## 8. Keep the result

Keep `READING_SHEET.md` with its verdicts, and `commit.txt` beside it: together they say which code was read and what
was decided. A row you disagree with is a bug report: open an issue, or, if it could be exploited, report it as
[SECURITY.md](../SECURITY.md#reporting-a-vulnerability) describes. This step does not use hypergumbo.

[^1]: The tracker package's entries are left out.

[^2]: This is how josh-iterabloom checked the excuses. However, this method might have failed to notice every situation
    requiring an excuse; the beginning comments of `check-io-allowlist` explain more. Improving the noticing of risky
    patterns is ongoing.

[^3]: This installs [scip-python](https://github.com/sourcegraph/scip-python), and Node.js to run it if you have none,
    in a folder of hypergumbo's own.

[^4]: This is a second copy of hypergumbo, with a different job. The installed one is the tool, and the tool reads this
    one as it would read any other repository.

[^5]: The script writes one table row per allowlist entry: the line, the function and the call, then the four
    things the entry claims (the zone the code may touch, its target, the commands that reach it, its purpose), and an
    empty last column for your verdict. The rows are grouped by family and numbered in reading order. It refuses if the
    allowlist and the list from step 1 disagree.

[^6]: Because scip-python is installed, hypergumbo uses it to work out which class each method call goes to; without it,
    the map misses what such calls reach.

[^7]: It refuses a map that scip-python did not contribute to:
    if scip-python failed, for want of memory say, hypergumbo carries on without it. It writes one slice per function,
    and `slices/index.tsv`, which gives each function's first and last line.

[^8]: They are things like the zone roots and the checks every safety-zone wrapper makes. The first command lists them,
    the second prints their code. [`scripts/show-site-reach`](../scripts/show-site-reach) is the script step 6 runs too.

[^9]: It runs `scripts/show-site-reach SITE --whole` for each row. It prints one line per row and a total, and exits 1 if
    any report failed.

[^10]: The others read the source with Python's parser alone. A call the map did not resolve is absent from part 5, and
    the cross-check catches such a miss only for names the function uses directly. A function printed at the second step
    is not followed further.
