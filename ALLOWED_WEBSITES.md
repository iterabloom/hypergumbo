<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ALLOWED_WEBSITES.md
# Security boundary: outbound network access is restricted to these domains only. If a link redirects to a non-allowlisted domain, do not follow it.
# Changes to this file require human approval.

## Rules
- Prefer HTTPS.
- Read-only research: GET/HEAD only (no posting credentials, no uploading repo content).
- No authentication tokens may be pasted into URLs or headers.
- If a needed domain is missing, stop and request human approval to add it (domain + rationale).

## Search / discovery
- duckduckgo.com
- bing.com
- google.com
- scholar.google.com

## Source code hosting / forge
- github.com
# GitHub's SSH service on the HTTPS port. CI ONLY, and only for the push of
# the scheduled runs' verdicts to this repository's badges branch
# (scripts/publish-scheduled-verdict): the CI runner cannot reach github.com
# on port 22. Approved by the owner on 2026-11-17.
- ssh.github.com
- raw.githubusercontent.com
- api.github.com
- gitlab.com
- bitbucket.org
- codeberg.org

## CI
# This project's own Woodpecker instance, named by WOODPECKER_SERVER in .env
# rather than written here, so the host is not published in a public repo.
# Needed because CI logs are NOT retrievable through the GitHub API — the
# instance sits behind Cloudflare Access — so a failing pipeline is
# undiagnosable from the agent side without reaching it (WI-solob).
- $WOODPECKER_SERVER  (see .env)
# GitHub Actions results storage. api.github.com answers
# `/actions/jobs/<id>/logs` and `/actions/artifacts/<id>/zip` with a redirect
# to one of GitHub's numbered Azure storage accounts (productionresultssa0,
# productionresultssa1, ...); `scripts/ci-debug --actions logs|artifact`
# follows a redirect only to a host matching an entry here, and one `*`
# stands for exactly one DNS label. RATIONALE: the release workflow runs on
# GitHub Actions, and its job logs and artifacts (the io-manifest gate's
# observed manifest among them) were otherwise unreadable through the
# approved scripts (WI-pubur; owner approval 2026-10-17).
# SCOPE LIMIT, stated rather than left implicit: these hosts only, and only
# the read-only GET of the signed URL GitHub hands out. blob.core.windows.net
# at large — Azure blob storage in general — is deliberately NOT listed.
- productionresultssa*.blob.core.windows.net

## Language-model APIs
# OpenRouter, for the tracker stop hook's precedence gate
# (hypergumbo_tracker.stop_hook._call_openrouter). Approved by the owner on
# 2026-12-14 (WI-puban).
# SCOPE, stated because it is an exception to the Rules above: one POST to
# https://openrouter.ai/api/v1/chat/completions, carrying OPENROUTER_API_KEY
# as a bearer token, and a prompt holding tracker item IDs, their titles and
# the [[tag]] that opens a person's message. It runs only when the tracker
# config sets stop_hook.precedence_gate.enabled and the key is set; the
# built-in default and an absent key are off. No other path on the host.
- openrouter.ai

## Papers / scholarly
- arxiv.org
- openreview.net
- semanticscholar.org
- aclanthology.org
- proceedings.mlr.press
- jmlr.org

## Official docs / standards (high-signal references)
- docs.python.org
- developer.mozilla.org
- rfc-editor.org
- tree-sitter.github.io
- woodpecker-ci.org
# Apple's developer documentation, needed to ADJUDICATE CATALOGUE ROWS.
# RATIONALE: WI-vafad's INV-nular remainder sweep confirms or refutes each
# catalogue row's declared I/O boundary against the PRIMARY SOURCE for the
# function. For python and rust that source is on-disk stdlib; for the eight
# languages whose stdlib is git-hosted it is raw.githubusercontent.com. objc
# and swift have NEITHER — Foundation and the Swift stdlib's documented
# behaviour lives only here — so 98 rows were REFUSED in tranche 1 and their
# boundaries remain unverified rather than wrong. This is the only route to
# adjudicating them.
# SCOPE LIMIT, stated rather than left implicit: DOCUMENTATION PAGES ONLY,
# read-only GET. Apple serves SDKs, Xcode and release artifacts from
# download.developer.apple.com and devimages-cdn.apple.com, which are
# deliberately NOT added here — the download route stays outside the
# allowlist. No Apple ID, no authentication, nothing behind a login wall.
- developer.apple.com
# Language reference documentation, needed to CHECK ANALYZER RULES AND NAME
# LISTS AGAINST THEIR SOURCE. RATIONALE: the shared call-resolution work
# (ADR-0064) wrote, per language, a screen of library names (Ruby's 515 core
# names, Lua's library tables, Swift's 154 standard-library members, C++'s)
# and a scoping rule (OCaml open / include, R's function lookup and
# testthat's environment, Robot Framework's namespace order, Erlang's
# include search, Clojure's special forms and per-platform load order,
# Elixir's language forms, Tcl's command resolution, Pascal's unit scoping,
# NASM's local labels). Each was written with no manual at hand and is
# cited to a reference nobody could open; none has been checked against it
# (WI-dolut; owner approval 2026-11-29).
# SCOPE LIMIT, stated rather than left implicit: these hosts exactly, the
# reference and manual pages only, read-only GET. No downloads of
# interpreters, toolchains or packages from them (hexdocs.pm serves
# documentation; packages come from hex.pm, which is NOT listed). The host
# names were written from memory before any could be opened: one that
# redirects to an unlisted host is not followed, and is brought back to the
# owner.
- docs.ruby-lang.org
- www.lua.org
- luajit.org
- openresty.org
- docs.swift.org
- en.cppreference.com
- ocaml.org
- cran.r-project.org
- testthat.r-lib.org
- robotframework.org
- www.erlang.org
- clojure.org
- clojurescript.org
- hexdocs.pm
# hexdocs.pm redirects the Elixir standard library's pages to this host
# (found 2026-11-29: the redirect was not followed, and the owner approved
# the host the same day). Same scope limit as the list above.
- elixir.hexdocs.pm
# Laravel's documentation (the Blade template directives). Approved by the
# owner on 2026-11-30. Same scope limit as the list above; the host name was
# written from memory before it could be opened: a redirect to an unlisted
# host is not followed and goes back to the owner.
- laravel.com
- www.tcl-lang.org
- www.freepascal.org
- www.nasm.us
# Chrome's developer documentation (the extension APIs: DevTools pages,
# native messaging, manifest keys, content-script worlds). RATIONALE: a
# design for an extension that runs in both Chrome and Firefox states what
# each browser does; developer.mozilla.org, listed above, covers Firefox and
# says little about Chrome's own limits, paths and versions, so those
# statements stay unchecked without this host. Approved by the owner on
# 2026-12-12. SCOPE LIMIT: documentation pages only, read-only GET, no
# sign-in. The Chrome Web Store (chromewebstore.google.com) and Chrome's
# download hosts are NOT added. The host name was written from memory before
# it could be opened: a redirect to an unlisted host is not followed and goes
# back to the owner.
- developer.chrome.com

## Package registries (lookup + installs, depending on language)
# Container artifacts
- hub.docker.com
- quay.io
# Machine-learning artifacts
- huggingface.co
# Python
- pypi.org
- files.pythonhosted.org
# The Python community forum. RATIONALE: PyPI and the PSF publish packaging
# security notices here first. The 2026-10-20 eMudhra/emSign CA notice gave
# the fixed pip, certifi and uv versions that the dev environment needed, and
# reading it took a one-off owner approval (owner approval 2026-10-20).
# SCOPE LIMIT, stated rather than left implicit: read-only GET of public
# topics. No account, no login, no posting or replying.
- discuss.python.org
# Rust
- crates.io
- docs.rs
# Node
- npmjs.com
- registry.npmjs.org
# .NET
- nuget.org
# Ruby
- rubygems.org
# PHP
- packagist.org
# Conda (optional)
- conda-forge.org
- anaconda.org
# Developer CLI tooling
# GitHub CLI (`gh`) apt repository and its signing key, both served from
# this host (`/packages`, `/packages/githubcli-archive-keyring.gpg`).
# RATIONALE: `scripts/contribute` genuinely invokes `gh pr list` / `gh pr
# create` for the fork-based external-contributor flow, so a working `gh`
# is a real dependency of shipped tooling, not a convenience. The
# distro-packaged build (Ubuntu 2.45.0-1ubuntu0.3) emits a malformed
# User-Agent — `GitHub CLI ` with a trailing space, the version string
# never injected — which api.github.com rejects as an HTTP/2
# PROTOCOL_ERROR, so *every* gh API call fails on that build. Upstream
# builds set the header correctly.
# SCOPE LIMIT, stated rather than left implicit: this covers the apt path
# ONLY. GitHub serves release-tarball assets from
# objects.githubusercontent.com, which is deliberately NOT added here — the
# tarball route remains outside the allowlist.
- cli.github.com
# Toolchain installers for the opt-in SCIP backends' binaries.
# RATIONALE: when scip-python or rust-analyzer is missing, hypergumbo prints
# copy-paste install steps (install_steps.py). Their Node.js route installs
# Node through nvm, which downloads it from nodejs.org, and their Rust route
# starts from rustup.rs. Listing these lets those steps be run end to end
# rather than only compared against their upstream docs (owner approval
# 2026-11-09).
# SCOPE LIMIT, stated rather than left implicit: these two hosts exactly.
# Entries match whole host names, so sh.rustup.rs (the installer one-liner's
# script) is NOT covered and is not added here.
- nodejs.org
- rustup.rs
# The Rust project's download host. RATIONALE: `hypergumbo install-backend
# rust-analyzer` keeps a private Rust toolchain for that backend, and both
# rustup-init (at a pinned version, checked against a pinned SHA-256) and the
# toolchain rustup then fetches come from here (owner approval 2026-12-16).
# SCOPE LIMIT, stated rather than left implicit: read-only GET of rustup and
# Rust toolchain releases. Crates a project depends on come from the two
# hosts below.
- static.rust-lang.org
# The crates.io registry as Cargo reads it. RATIONALE: the rust-analyzer
# backend does not read source alone. It loads the workspace through Cargo,
# which resolves the project's declared dependencies against the registry
# index and downloads each crate before the type checker can name a callee
# in it. Without these two hosts every Rust repository with a dependency
# gives no type-backend result. Needed for the per-language count of calls
# the map cannot place, on the Rust repositories of the measurement set
# (owner approval 2026-12-26: "you can add any allowlist entries needed. I
# approve", after agreeing that rust-analyzer and scip-java may run
# repository builds on this machine).
#   index.crates.io    the sparse registry index (Cargo's default protocol)
#   static.crates.io   the crate files the index points at
# SCOPE LIMIT, stated rather than left implicit: these two hosts, read-only
# GET, for loading a repository under analysis. Loading a Rust workspace
# RUNS that repository's build scripts and procedural macros, so it is done
# only on repositories the owner has agreed to (the measurement set), never
# as part of a default hypergumbo run on an unknown repository. Not listed,
# on purpose: alternative registries a project may configure, and any host
# a build script downloads from; a load that asks for one stops there, and
# the host goes back to the owner with what asked for it. A git dependency
# is fetched from its own host and succeeds only if that host is listed
# (github.com is). The two names were written from Cargo's documentation of
# the sparse protocol and were not opened before this entry existed.
- index.crates.io
- static.crates.io
# JVM builds, for a Java / Kotlin / Scala type-checker backend through
# scip-java (WI-sopab). RATIONALE: scip-java does not read source alone. It
# runs the project's own Maven or Gradle build with a compiler plugin, so it
# needs a JDK, the scip-java artifacts, the build tool, and every dependency
# and build plugin the project declares. The first use is a feasibility run
# on two measurement repositories (jedis: Maven; okhttp: Gradle with Android
# modules). Neither a container runtime nor a system package manager is
# usable from the agent's account, so each piece comes as a user-space
# download (owner instruction 2026-12-03: "make it so").
#   cdn.azul.com                 a JDK tarball (Azul Zulu builds of OpenJDK)
#   repo1.maven.org              Maven Central: the scip-java artifacts
#                                (org.scip-code), Coursier's default
#   repo.maven.apache.org        Maven Central under the name Maven and the
#                                Maven wrapper use (dependencies, plugins,
#                                the Maven distribution itself)
#   services.gradle.org          the Gradle wrapper's distribution URL (it
#                                serves nothing itself: see the carve-out
#                                below)
#   plugins.gradle.org           the Gradle Plugin Portal
#   plugins-artifacts.gradle.org where the portal sends an artifact download
#   dl.google.com                Google's Maven repository (the Android
#                                Gradle plugin and AndroidX, which okhttp's
#                                build declares)
# The Coursier launcher that fetches scip-java is read from its repository
# on github.com / raw.githubusercontent.com, both listed above.
# SCOPE LIMIT, stated rather than left implicit: these hosts exactly,
# read-only GET, for running the build of a repository under analysis in a
# scratch directory. Running such a build EXECUTES that repository's build
# scripts: it is done only on repositories the owner has named for
# measurement, never as part of a default hypergumbo run. Not listed, on
# purpose: GitHub's release-asset hosts (so a JDK or a tool published only
# as a GitHub release is not fetched), ghcr.io (the scip-java container
# image; no usable container runtime), the sbt and Scala repositories
# (repo.scala-sbt.org, repo.typesafe.com: no sbt build is run yet), JitPack
# and vendor snapshot repositories. The host names were written from memory
# and from scip-java's own getting-started page before any could be opened:
# a build that is redirected to, or declares, a host not listed here stops
# there, and the host goes back to the owner with what asked for it.
# (Checked on 2026-12-03 with HEAD requests, redirects not followed: every
# host answers directly except plugins.gradle.org, which redirects to
# plugins-artifacts.gradle.org, and services.gradle.org, below.)
- cdn.azul.com
- repo1.maven.org
- repo.maven.apache.org
- services.gradle.org
- plugins.gradle.org
- plugins-artifacts.gradle.org
- dl.google.com
# CARVE-OUT: a GitHub release asset reached by redirect from a trusted URL.
# release-assets.githubusercontent.com serves the release downloads of every
# repository on GitHub, so it is NOT allowed in general (see the GitHub CLI
# note above). It is allowed only as the LAST hop of a download that starts
# at one of the origins named here and passes through the github.com path
# named beside it (owner, 2026-12-03):
#   https://services.gradle.org/distributions/<file>
#     -> https://github.com/gradle/gradle-distributions/releases/download/...
#     -> https://release-assets.githubusercontent.com/... (a signed URL)
#   https://github.com/leanprover/lean4/releases/download/<tag>/<file>
#   https://github.com/leanprover/elan/releases/download/<tag>/<file>
#   https://github.com/leanprover-community/static-curl/releases/download/<tag>/<file>
#     -> https://release-assets.githubusercontent.com/... (a signed URL)
#   (owner, 2026-12-28: the Lean toolchain, its installer, and the curl
#   build Mathlib's cache tool fetches; see "The Lean toolchain" below)
#   https://github.com/sourcegraph/scip-clang/releases/download/<tag>/<file>
#     -> https://release-assets.githubusercontent.com/... (a signed URL)
#   https://github.com/pioarduino/platform-espressif32/releases/download/<tag>/<file>
#   https://github.com/pioarduino/esp_install/releases/download/<tag>/<file>
#   https://github.com/pioarduino/registry/releases/download/<tag>/<file>
#   https://github.com/espressif/arduino-esp32/releases/download/<tag>/<file>
#     -> https://release-assets.githubusercontent.com/... (a signed URL)
#   (owner, 2027-01-01: the C and C++ indexer, and what OpenMQTTGateway's
#   ESP32 builds need. Its settings name the pioarduino platform, which names
#   the other three. The same settings also name a build of the ESP32
#   libraries from a fork, theengs/esp32-arduino-lib-builder: that one is not
#   allowed, and Espressif's own, the platform's default, is used instead. See
#   "The C# and C/C++ indexer trials" below)
# HOW IT IS KEPT, since a host entry alone cannot say "only by this route":
# the download is made by hand, one hop at a time with redirects not
# followed automatically, and stops if a hop is not the one written above;
# the file's SHA-256 is checked against the one the project's
# gradle-wrapper.properties states, or the one Gradle publishes beside the
# distribution; and the result is placed in the Gradle wrapper's cache, so
# the wrapper, which follows redirects on its own, downloads nothing. A new
# origin is a new line here, approved by the owner. Any other URL on this
# host, however it was reached, is outside the allowlist.
# The entry below is written so that a program reading this file's
# `- domain` bullets does NOT take it for an allowed host: scripts/ci-debug
# follows a redirect to any host it finds as such a bullet, and this host is
# not to be followed by it (tests/test_ci_debug_actions.py checks that).
- (by the routes named above only) release-assets.githubusercontent.com
# The Go toolchain and module hosts, for a Go type-checker backend through
# scip-go. RATIONALE: Go is the one language of the measurement set with a
# large share of calls the map cannot place and no type backend (every one a
# method call on a receiver whose type the syntax analyzer does not know).
# scip-go does not read source alone: it is built with the Go toolchain
# (`go install github.com/scip-code/scip-go/cmd/scip-go@<version>`), and it
# loads the packages of the repository under analysis, which resolves that
# repository's declared module dependencies (owner approval 2026-12-27: "you
# should plan to build the Go backend ... I approve the needed URLs").
#   go.dev             the Go release files (`https://go.dev/dl/<file>`) and
#                      the list of releases with their SHA-256
#                      (`https://go.dev/dl/?mode=json`)
#   dl.google.com      where go.dev sends a release download (`/go/<file>`).
#                      Already listed above for Google's Maven repository;
#                      this adds that one path.
#   proxy.golang.org   the Go module proxy: scip-go's own source and
#                      dependencies, and the modules a repository under
#                      analysis requires
#   sum.golang.org     the checksum database the `go` command verifies each
#                      module against
# SCOPE LIMIT, stated rather than left implicit: these hosts exactly,
# read-only GET, to install the Go toolchain and scip-go and to load a
# repository under analysis. The toolchain tarball is checked against the
# SHA-256 go.dev publishes for it. Loading a Go module downloads the modules
# it requires and, for a package that uses cgo, may run the C compiler and
# pkg-config; it runs no script of the repository's, and `go generate` is
# never run. Not listed, on
# purpose: a private or alternative module proxy a repository configures
# (GOPROXY, GOPRIVATE, GONOSUMDB), a version-control host a module is fetched
# from directly when the proxy does not have it (succeeds only if that host
# is listed; github.com is), and storage.googleapis.com. The host names were
# written from Go's and scip-go's documentation before any could be opened:
# a download that is redirected to a host not listed here stops there, and
# the host goes back to the owner with what asked for it.
- go.dev
- proxy.golang.org
- sum.golang.org

# The C# and C/C++ indexer trials. RATIONALE: hypergumbo has no type backend
# for C#, C or C++. Before one is built, scip-dotnet and scip-clang are each
# tried on a few well-known public repositories, and the result decides
# whether the backend is worth building (owner approval 2027-01-01).
#   mcr.microsoft.com  Microsoft's container registry: the .NET SDK image the
#                      C# trial runs in
#   api.nuget.org      the NuGet package service: scip-dotnet itself, and the
#                      packages a repository under trial declares
#                      (nuget.org, listed above, is the web site)
#   api.registry.platformio.org, api.registry.nm1.platformio.org
#   dl.registry.platformio.org, dl.registry.nm1.platformio.org
#                      PlatformIO's package registry and its mirror: the ESP32
#                      compiler, the Arduino core and the libraries a firmware
#                      project declares. Read from the source of PlatformIO
#                      Core 6.2.0, the version the trial pins; later versions
#                      move to another domain, which is not listed
# scip-clang is one release file on GitHub, allowed by its own route in the
# carve-out above. PlatformIO itself comes from PyPI, with its telemetry
# switched off.
# SCOPE LIMIT, stated rather than left implicit: these hosts exactly,
# read-only GET, no sign-in. `dotnet restore`, loading a .NET project and
# configuring a firmware project can run build steps that the project or its
# packages define, so they happen only in a throwaway rootless container that
# mounts a copy of the repository, no home directory, no credentials and no
# Docker socket. Packages are fetched first; the index is then made with the
# container's network off. The image is pinned by digest, and the scip-clang
# file's SHA-256 is recorded with the trial's result. Not listed, on purpose:
# any other package feed a repository's NuGet.config names, and GitHub
# release files outside the routes in the carve-out. OpenMQTTGateway's
# Arduino libraries are cloned from github.com at the version it names, since
# their archive links redirect to a host that is not listed. The Microsoft
# and NuGet host names were written from memory, and none of the hosts had
# been opened when this was written: a download that is redirected to a host
# not listed here stops there, and the host goes back to the owner with what
# asked for it.
- mcr.microsoft.com
- api.nuget.org
- api.registry.platformio.org
- api.registry.nm1.platformio.org
- dl.registry.platformio.org
- dl.registry.nm1.platformio.org

# The Lean toolchain, for a machine-checked model of hypergumbo-social's
# three invariants (a community row never makes a verdict cleaner; a rounded
# count never hides a lost true finding; a refused key changes nothing a
# reader sees). Owner approval 2026-12-28: "you have my go-ahead to do that
# and add official lean websites to the allow list"; "you can include
# mathlib and the github fallback too".
#   lean-lang.org                  Lean's own site: install instructions and
#                                  the language reference
#   release.lean-lang.org          the release index elan reads (elan's
#                                  source, src/elan-dist/src/manifestation.rs)
#   cache.mathlib.org              Mathlib's prebuilt-olean cache (mathlib4,
#                                  Cache/Infra.lean, publicCacheEndpoint)
#   leanprover-community.github.io Mathlib's documentation
# The toolchain archive and elan themselves are GitHub release assets of
# leanprover/lean4 and leanprover/elan: github.com is listed above, and the
# last hop is in the release-assets carve-out above, kept as that carve-out
# says (by hand, one hop at a time, checksum checked).
# SCOPE LIMIT: read-only GET, to install one pinned Lean toolchain on the
# development machine and, if the model comes to need it, Mathlib with its
# cache. CI installs none of it. The host names were read from elan's and
# Mathlib's own source on raw.githubusercontent.com before any could be
# opened: a download that is redirected to a host not listed here stops
# there, and the host goes back to the owner with what asked for it
# (cache.mathlib.org may hand a request on to a storage host).
- lean-lang.org
- release.lean-lang.org
- cache.mathlib.org
- leanprover-community.github.io

## Security advisories / CVEs
- osv.dev
- nvd.nist.gov
- cve.org
- github.com

