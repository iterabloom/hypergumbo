<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ADR-0045: User Configuration and Backend Trust Are Separate Stores

- Status: Accepted
- Date: 2026-08-23 (adopted by the owner the same day, with implementation authorised)
- Related: ADR-0012 (Pass Unification and Multi-Fidelity — the backends this configures), ADR-0013 (Structured Tracker — the `$XDG_CACHE_HOME` out-of-tree-state and human-owned-config-file patterns reused here), ADR-0016 §35 / ADR-0017 §370 (overlay precedence, which this deliberately *inverts* for trust), ADR-0061 (catalogue tiers, including when in-repo catalogue data loads), ADR-0022 (Per-Language Configuration Surface — a different sense of "configuration"; see §Naming below); tracker items WI-sobig (the trigger), WI-jivim, WI-nanom (the next backend this must serve), WI-gojum.

## Context

### hypergumbo has no user configuration of any kind

Read in code 2026-08-23. There is no `$XDG_CONFIG_HOME` reader anywhere in `packages/*/src/`, no `hypergumbo.toml`, no per-repo config loader. (`.hypergumbo` in `discovery.py` is an *output-artifact* name in an ignore list, not config.) Every preference is expressed per-invocation or through the environment.

This has been survivable because the CLI's options were per-run choices. It stops being survivable at the point where an option encodes a decision the user wants to make **once**, and in particular where that decision is a security decision.

### The trigger: the only durable opt-in has the wrong scope

The SCIP-backed Rust backend is gated behind `should_use_rust_analyzer_backend`, which accepts exactly two inputs — the `HYPERGUMBO_RUST_ANALYZER` environment variable, and `--backend rust-analyzer`, which `cli.py` **normalises into that same environment variable** (`cli.py:11311`, `11319`). `install-rust-analyzer` installs the binary via rustup and enables nothing.

The gate exists because indexing **executes the analysed workspace's `build.rs` and proc macros as the invoking user**. The tool says so in its own warning text, and AGENTS.md carries the standing rule: *never on untrusted repos*.

So the only way to make the choice durable today is exporting `HYPERGUMBO_RUST_ANALYZER=1` from a shell profile. That is **global**: it opts in every Rust repository the user ever analyses, including ones cloned specifically to audit or triage. **The only persistence hypergumbo offers has exactly the wrong scope for the property its gate exists to enforce**, which is presumably why the tool never suggests it.

### Two smaller pressures, independent of trust

- **Overlay paths are retyped every run.** ADR-0016 §35 granted the boundary arm an overlay channel (`--io-primitives`, repeatable, later outranks earlier, all outrank built-in), extending the taint-arm pattern from ADR-0017 §370. A project that has authored overlays must name them on every invocation.
- **The opt-in nudge cannot be dismissed.** `check_rust_analyzer_disclosure` fires the "installed but NOT enabled" arm on every run against every Rust repo whenever the binary is on `PATH`. A user who has deliberately chosen tree-sitter has no way to say so. The project has already written down why this matters, in `TestRustAnalyzerDisclosureRespectsTheGate`: *"A nudge that fires when it is already moot trains people to skim past the one sentence that must land."* That reasoning was applied to the backend-*active* case and fixed there; it applies equally to a user who has answered and keeps being asked.

### Naming: this is not ADR-0022's "configuration surface"

ADR-0022 is titled *Per-Language Configuration Surface* and concerns **package-internal YAML catalogs** — which rules ship *with hypergumbo* for language X (`io_primitives/`, `frameworks/`, `dataflow_patterns/`, …). That is data the tool carries. This ADR concerns **user preferences and user trust decisions** — data the user carries. The two are disjoint and must not be conflated in code or docs; where ambiguity is possible, say "catalog surface" (0022) and "user config" (this ADR).

### What already exists and should be reused

ADR-0013 supplies two directly applicable patterns:

1. **Out-of-tree state under `$XDG_*`**, keyed so that multiple checkouts behave sensibly (`$XDG_CACHE_HOME/hypergumbo-tracker/<repo-fingerprint>/`).
2. **A human-owned config file the agent may read but not write** — `config.yaml` is gitignored, `chown <human_user>`, `chmod 644`, with the OS enforcing the boundary: *"The agent can read config (needs to, for validation) but cannot write it."*

The second is load-bearing here and is generalised by ruling 6.

## Decision

**Introduce user-level configuration, and keep backend trust out of it.** Preferences and trust grants are different kinds of fact with different portability requirements, and they get different stores.

1. **Two stores.**
   - `$XDG_CONFIG_HOME/hypergumbo/config.toml` — preferences. Hand-edited, portable, safe to commit to a dotfiles repo.
   - `$XDG_STATE_HOME/hypergumbo/trust.d/` — backend trust grants. Machine-written, not meant to travel.

   `~/.config` is *designed* to be synced across machines; that is correct for preferences and disqualifying for a grant of code execution. A `backend = "rust-analyzer"` line in a dotfiles repo reproduces the global-environment-variable footgun with nicer syntax and follows the user to every machine they clone to.

2. **A trust grant is never a config key.** No config file, at any tier, may enable a backend that executes analysed-repo code. The loader **rejects** such a key with a named error rather than ignoring it — a silently-dropped key trains the user to believe it took effect.

3. **Project config may not set security-gated keys.** A repository that ships its own "trust me" marker is precisely the attack the gate exists to prevent. Enforced as a deny-list at load time, with the error naming both the key and the file. Catalogue data in project config is governed by ADR-0061 ruling 4: it loads only when the operator opts in.

4. **Precedence, and stop laundering the flag through the environment.** The order is: **CLI flag > environment variable > project config > user config > built-in default** (the default is ruling 9's). `cli.py` currently normalises `--backend rust-analyzer` into `HYPERGUMBO_RUST_ANALYZER=1`, which erases the distinction between the two highest tiers. Untangle that *before* adding a third source, not after.

5. **Backend opt-in is two concepts, and gets two homes.** A backend that executes analysed-repo code (rust-analyzer) is a **trust grant**. A backend that does not (pyright, tsserver, gopls — pyright performs pure static inference and executes nothing) is an ordinary **preference**. They must not share one key. Each backend declares `executes_analysed_code: bool`, and which store its opt-in lands in follows from that bit rather than from a hardcoded list — so the next backend cannot be added into the wrong store by omission.

   *(Amended 2026-12-06.)* A preference backend has a second declaration, `starts_programs_in_project: bool`: its index run executes no code of the repository, but starts other programs with the repository as their working directory. Such a backend stays a preference of the **user** (flag, environment, the user's `config.toml`), and its key is refused in the project tier under ruling 3. scip-python declares it: scip-python 0.6.6 changes into the project and starts `pip3`/`pip` and `python3`/`python` from `PATH`, and a version-manager shim (asdf, mise) resolves those from the project's `.tool-versions`, so a repository that shipped both `[backends] scip_python = true` and a version file chose a program a default `survey` ran. "pyright executes nothing" above holds for the analysis; it did not hold for the launch.

   *(Amended 2026-12-16.)* The launch is closed: which python scip-python starts is settled first, from a neutral directory, and starters for that one interpreter come first on its `PATH` (`hypergumbo_lang_scip_python.invoke.settle_python`), so a shim never reads the project's version file. A trap test with a shim and a version file holds it. The declaration and the project-tier refusal stay: the programs still run with the repository as their working directory.

   *(Amended 2026-12-27.)* scip-go is the second backend to declare `starts_programs_in_project`: it loads packages by starting `go list` with the module as its directory. What that `go` may do is fixed by the environment hypergumbo gives the run (`hypergumbo_lang_scip_go.invoke.GO_SETTINGS`): no download of a module or a toolchain (by proxy or straight from a version-control host), no C compiler, no version-control program, no workspace file, and a build cache under hypergumbo's own cache directory. `go` and `scip-go` are found outside the repository and the process runs in a scratch directory. The Go toolchain runs no script of a module while loading it, so the backend is a preference, on once installed; its key is refused in the project tier like scip-python's.

6. **The trust store is human-owned, agent-readable, agent-unwritable.** ADR-0013's config-ownership pattern (`chown <human>`, `chmod 644`) applies with more force here than it does to the tracker: in a repository whose agents invoke hypergumbo autonomously, **a trust store the agent can write is not a trust store**. The command that writes it is human-invoked.

7. **Grants are keyed by absolute resolved path; a changed `build.rs` revokes, a changed `Cargo.toml` does not.** *(Amended 2026-08-23, resolving OQ1 — the original wording made the whole hash advisory.)* Keying is not by ADR-0013's repo-fingerprint: that key deliberately *shares across checkouts*, which is right for a cache and wrong for trust — two clones of one remote can have different working trees. The split is the substance: `build.rs` is the file that actually **executes** and it changes rarely, so a prompt about it carries information, while `Cargo.toml` churns with routine dependency bumps and re-prompting on that is how a person learns to click through the prompt that matters. **What this does not buy, and this was on the table when it was decided:** neither form protects against a *dependency's* build script, because only the top-level manifests are hashed. It catches tampering with this project's own build script, and nothing else.

8. **A decision, either way, silences the nudge.** The store records declines as well as grants, so "I have chosen tree-sitter for this repo" is expressible. The nudge goes quiet for any path with a recorded decision and keeps its security disclosure for paths without one.

9. **Installed means on; running the repository's code needs a yes.** *(Added 2026-12-16.)* In the owner's words: "they should all be on by default, they should all be easily installable, and if something is about to execute arbitrary code without being explicitly asked to do so, that is when to annoy the user."
   - A backend that executes nothing of the repository (scip-typescript, scip-python, scip-go) is used whenever it is installed. The built-in default at the end of ruling 4's order is **on**.
   - A backend that executes the repository's code (rust-analyzer, scip-java) is never on by default and never silently off. Installed, with work in the repository and no answer at any tier, it makes the run **ask before anything starts** (`hypergumbo_core.backend_consent`): yes for this run, always for this repository (a ruling 7 grant), no for this run, never for this repository (a recorded decline). hypergumbo waits for the answer and assumes none.
   - With no terminal there is nobody to ask, and the run **stops with exit 2** before it analyses. The flag is the answer in advance: `--backend tree-sitter` is no, `--backend <name>` is yes, and it can be given more than once. The environment variable and a recorded decision are answers too.
   - A grant that lapsed (ruling 7) is asked about again, and the question says why.
   - Installing is one command, `hypergumbo install-backend <name>`. It answers nothing: installing a backend is not a yes to running any repository's code.

   **What this changes in ruling 8.** The nudge "installed but not enabled" is replaced by the question. **What it does not close:** ruling 6's gap. An agent that has a real terminal can type the answer, and hypergumbo cannot tell it from a person.

   **Cost accepted:** a script that ran without a terminal on a machine with rust-analyzer or scip-java installed, and used to fall back to the built-in analyzer, now stops until it says which it wants.

## Consequences

### Positive

- The durable opt-in acquires the granularity the trust decision actually has: per repository, not per machine.
- The security disclosure stops firing at people who have already read it, so it retains the attention it needs on first encounter.
- Overlay paths, output defaults, and every future backend get a home, so this is not one-key infrastructure.
- Ruling 5 means WI-nanom's pyright backend needs no trust machinery at all — its opt-in is a plain preference — while the machinery exists for any future backend that does execute code.

### Negative

- **This is hypergumbo's first user-config mechanism**, so it becomes a compatibility surface: schema, versioning, and precedence are now things that can break. That cost is the reason this is an ADR and not a ticket.
- Two stores are more to explain than one. The alternative is one store that is wrong for half its contents.
- Ruling 4 requires a small refactor of a working code path before any of the new value lands.

### Neutral

- No behaviour changes for users who set nothing: the built-in default is unchanged and the gate's existing two inputs keep working at their existing precedence.
- The trust store is additive to the gate, consulted only after flag and environment.

## Alternatives Considered

**A1 — One config file with a `backends.rust_analyzer = true` key.** Simplest, and the shape the trigger question naturally suggests. Rejected: it reproduces the global-environment-variable hazard with better ergonomics, and `~/.config` is *more* likely to be synced across machines than a shell profile, not less. The convenience and the hazard are the same feature.

**A2 — Hash-strict revocation on ANY manifest change.** Rejected 2026-08-23 in favour of the `build.rs`-only split now in ruling 7. Full strictness re-prompts on every ordinary dependency bump, and per `TestRustAnalyzerDisclosureRespectsTheGate` an alarm that fires when it is moot trains people to skim the one that isn't — so it buys the same protection as the split while spending the attention that makes any prompt work.

**A3 — Key grants by repo-fingerprint (remote URL + first commit SHA), per ADR-0013.** Rejected for trust, endorsed for cache. Fingerprint keying exists so multiple checkouts *share*; trusting one clone must not trust another clone at a different path with a different working tree.

**A4 — In-repo `<repo>/.hypergumbo.toml` only.** Allowed for non-gated keys (ruling 3 permits project config), forbidden for gated ones. In-repo config alone cannot express a trust decision for the same reason ruling 3 gives.

**A5 — Do nothing; document the environment variable.** Rejected. Documenting it would be documenting the footgun: the scope mismatch in §Context is a property of the mechanism, not of its documentation.

## Implementation status (2026-08-23)

- **Ruling 4 — landed** (`hypergumbo_core.backend_selection`). Fixing it uncovered a live defect rather than the tidy-up this ADR anticipated: `--backend tree-sitter` did not disable a backend enabled via the environment, so the opt-out the tool advertises in its own security warning was inert and the analysed repository's `build.rs` ran anyway. Filed and closed as INV-funam.
- **Rulings 1 (config half), 2, 3 — landed** (`hypergumbo_core.user_config`). Two tiers (`$XDG_CONFIG_HOME/hypergumbo/config.toml`, `<repo>/.hypergumbo.toml`), the trust-key deny-list, and `io_primitives` overlay paths as the first real setting (in the project tier it still loads without an opt-in; ADR-0061 ruling 4 is not yet implemented). The second is the `[merge]` table (ADR-0057 §5, WI-hukuf): backend precedence for contested attributes, per-attribute overrides, and the two declared levels — a preference in both tiers, project replacing user key by key, every value validated against the registry's declared backends and the merge pass's arbitrated attributes.
- **`test_input_dirs` — the first project-tier-only key** (ADR-0004 point 10, 2026-11-16). It lists directories of the analysed repository that hold test input, a fact about one repository's layout, so the user tier refuses it. It executes nothing and loads by default like the preferences; every run that applies it discloses it.
- **Ruling 4's config tiers inside `resolve_optin` — LANDED with the trigger (WI-nanom, the first non-executing backend).** `resolve_optin` takes the merged config decision as the tier below the environment; `backend_selection.backend_decision` supplies it from `LayeredConfig.backends`; `[backends] <name> = true|false` is accepted for exactly the registry's `config_optin_backends()` (an alternative arm declaring `executes_analysed_code=False`), project replacing user, and refused as a trust key for the executing ones — both lists derived from the same declaration.
- **Rulings 1 (trust half), 5, 7, 8 — landed** (`hypergumbo_core.backend_trust`, `hypergumbo trust-backend`). Grants live under `$XDG_STATE_HOME/hypergumbo/trust.d`, keyed by resolved absolute path, `0600`, with a decline recorded as a decision so the nudge can stop asking. The trust store is the lowest tier of the opt-in chain (flag > env > grant), and `executes_analysed_code` now gates the store from *both* sides — config refuses an executing backend, the store refuses a non-executing one. Since WI-hohuh (ADR-0057 §10) the bit is a declaration on `@register_analyzer` and both gates derive their sets from the registry; until then it was a hardcoded `frozenset({"rust_analyzer"})` in `user_config.py`, the list ruling 5 says the next backend must not depend on.
- **Ruling 6 — partially landed, and the gap is stated rather than papered over.** The store is `0600` and lives outside every synced directory. The stronger property the ruling asks for — a store the human owns and an automated agent cannot write — is enforceable only by the operating system, and only when the agent runs as a different user: hypergumbo cannot distinguish an agent from a person sharing a uid. An operator who wants it must `chown` the store to the human account, exactly as `tracker init` does for its config. `hypergumbo trust-backend` documents this in its own docstring.
- **A defect found while wiring ruling 8, worth recording because it inverted the disclosure.** `rust_analyzer_backend_enabled` read the environment variable alone. Once a *grant* could enable the backend, a granted run had no variable set, so it reported not-enabled, took the nudge branch, and was then suppressed by its own recorded decision — a run that **was** executing the repository's build scripts printed nothing about it. Fixed by resolving "enabled" through the whole precedence chain; pinned by `test_a_recorded_grant_still_discloses_that_scripts_are_running`.
- **The project tier for `scip_python` — WITHDRAWN (2026-12-06).** `[backends] scip_python` in `<repo>/.hypergumbo.toml` is refused whatever its value (exit 2, naming the file and the key, and saying how the user turns the backend on). The deny-list is derived, not listed: `project_forbidden_settings()` is the trust-only keys plus `backends.<name>` for every registered backend that declares `starts_programs_in_project` (ruling 5's amendment). `scip_typescript` stays in both tiers: its binary and `node` are resolved outside the repository, it runs from a scratch directory, and it starts no package manager. *(Since 2026-12-16 the backend is on by default and the shim exposure below is closed another way; see ruling 5's second amendment. The refusal stays.)* **What would re-admit `scip_python`:** hypergumbo runs it with `--environment <file>` generated from an interpreter that is pinned and run from a neutral directory, a trap test with a shim and a version file shows no launch, and the declaration is set to False. Until then a user who turns scip-python on carries the shim exposure, which `SECURITY.md` states. **A cost:** a repository can now make a default run exit 2 by shipping that one line; the message names the file and the key.

## Open Questions

- **OQ1 — RESOLVED 2026-08-23 by the owner: revoke on `build.rs`, ignore `Cargo.toml`.** Ruling 7 is amended above. The original advisory-for-everything form traded a real safety property for friction avoidance on a judgement about human behaviour rather than a measurement; the split keeps most of the protection at close to none of the noise. The residual limit (transitive build scripts are not covered) is stated in ruling 7 rather than left as doubt.
- **OQ2 — TOML vs YAML.** The repo is YAML-heavy, but every existing YAML is *data the tool carries* (ADR-0022's catalog surface), not a hand-edited user preference file. TOML is recommended for the config file on those grounds. Not load-bearing; settle at implementation.
- **OQ3 — Does the project-config tier justify itself on day one**, or should the user tier ship alone with project config deferred until an overlay-carrying project asks? Rulings 3 and 4 are written to hold either way.
- **OQ4 — Schema versioning strategy is not settled here.** Whatever is chosen should be decided before the first release that reads the file, since the migration cost is asymmetric.
- **OQ5 — Not measured:** no user has reported this. The trigger came from an authored fixture (`~/hypergumbo_lab_notebook/rust_fidelity_probe_08232026/`) and a code read, not from a report. The reasoning stands on the scope mismatch being structural, but the *demand* is inferred.
