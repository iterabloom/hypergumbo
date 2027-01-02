# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hypergumbo's internal write wrappers — declare each write's safety zone.

These thin wrappers exist for one purpose: give the verify-claims taint
analysis distinct callees per safety zone. The structural taint pass
matches sinks by callee name, not by argument value, so two
``path.write_text(...)`` call sites are indistinguishable to it even when
one writes to ``~/.cache/hypergumbo/`` and the other to a user-supplied
``--out`` path. Wrapping each write in a uniquely-named function gives
each safety zone a distinct sink callee, which the project-local catalog
at ``docs/hypergumbo-self-catalog/`` declares in its corresponding zone.

Most wrappers are otherwise transparent — they delegate to
``Path.write_text`` / ``Path.write_bytes`` / ``shutil.copy2`` etc. with no
behavior change relative to a direct call.
The ZONE-ENFORCED ones are not: :func:`cache_rmtree`, :func:`cache_unlink`,
:func:`cache_write_zip`, :func:`cache_rename` (both endpoints),
:func:`tmp_artifact_write_bytes`, :func:`tmp_artifact_rmtree`,
:func:`tmp_artifact_extract` (``dest`` and
every archive member; non-regular tar members refused) and
:func:`install_artifact_copy`, :func:`install_artifact_chmod`,
:func:`install_artifact_unlink`, :func:`worker_pipe_write` (the descriptor
must be a pipe), the four ``backend_tools_*`` wrappers
(``dest`` and every archive member for :func:`backend_tools_extract`),
:func:`tmp_artifact_copy` and :func:`tmp_artifact_copytree` (the destination)
and :func:`user_out_rename` (both endpoints, against the directory the caller
says the user named) first resolve the path and raise
:class:`SafetyZoneViolation` if it escapes its zone root (symlinks
included). :func:`user_config_unlink` raises the same way on a path not under
the catalogue home, but compares names and follows no symlink: the links there
are the user's own. These checks are real runtime guards, not labels.

One launch wrapper is not transparent either. :func:`repo_inspect_git` is
the one place hypergumbo starts git, and it hardens every run so the analysed
repository's configuration can start no program (:func:`_git_launch`): it
refuses a subcommand outside ``_GIT_SUBCOMMANDS``, passes the ``-c`` options
of ``_GIT_CONFIG_OVERRIDES`` (fsmonitor, hooks, pager, credential helper,
signature display and every transport off; a bare repository git only finds
refused), drops the ``GIT_*`` variables that point git elsewhere, inject
configuration, name a program to start or loosen the transport rules, sets
``GIT_NO_LAZY_FETCH`` and its kin (``_GIT_ENV_SET``), resolves git outside
the repository (``tool_path.resolve_outside``), and runs it from
``neutral_directory()`` with stdin at ``DEVNULL`` unless the caller hands git
``input``. Its docstring sweeps what each closes; the ``repo_inspection``
section comment says why.

Four wrappers PUBLISH rather than write in place: :func:`user_config_publish`
(a sibling ``.tmp``, for the user's own lists), :func:`user_out_open_json_dump`,
:func:`user_out_open_json_dump_gzip` and :func:`install_artifact_copy` write a
hidden sibling and rename it over the target only once it is complete
(:func:`_publish_when_complete` for the two ``user_out`` ones; the install copy
does the same in its own zone). Each target is one a reader trusts by its
existence alone -- the results-cache ``survey.json``, the installed gitleaks,
the list of authors a user follows -- so a write that dies part-way must leave the old file whole, never a truncated
one under the trusted name.

How to use — the full wrapper inventory, by zone:

- **user_cache** (``~/.cache/hypergumbo/<fingerprint>/...``):
  :func:`cache_write`, :func:`cache_write_bytes`, :func:`cache_mkdir`; and the zone-enforced :func:`cache_write_zip`
  (soft-delete archives), :func:`cache_rename`, :func:`cache_unlink`,
  :func:`cache_rmtree`.
- **user_out** (a user-supplied ``--out`` path): :func:`user_out_write`,
  :func:`user_out_write_bytes`,
  :func:`user_out_open_json_dump` (the ``with open(...) as f:
  json.dump(...)`` pattern), :func:`user_out_open_json_dump_gzip`,
  :func:`user_out_mkdir`; and the zone-enforced :func:`user_out_rename`.
- **tmp_artifact** (ephemeral ``/tmp/`` — grammar build dirs, the gitleaks
  download and its extraction, the throwaway catalogue home an experiment
  runs against): :func:`tmp_artifact_write`,
  :func:`tmp_artifact_mkdir`, :func:`tmp_artifact_dir` (a context-managed
  scratch directory), and the zone-enforced :func:`tmp_artifact_write_bytes`,
  :func:`tmp_artifact_rmtree`, :func:`tmp_artifact_extract`,
  :func:`tmp_artifact_copy` and :func:`tmp_artifact_copytree`.
- **install_artifact** (the installed gitleaks binary under ``~/.local/bin``,
  and the programs ``install-backend`` keeps under
  ``tool_path.backend_tools_root()``): :func:`install_artifact_mkdir`, and the
  zone-enforced :func:`install_artifact_copy`, :func:`install_artifact_chmod`,
  :func:`install_artifact_unlink`, :func:`backend_tools_mkdir`,
  :func:`backend_tools_write`, :func:`backend_tools_remove` and
  :func:`backend_tools_extract`.

- **repo_inspection** — not writes at all. This family wraps SUBPROCESS
  launches against the analysed repository so the taint pass can bin them
  the same way, narrowing as it goes: :func:`repo_inspect_git` (read-only git
  plumbing: cache-key fingerprinting, repo identity, discovery's submodule,
  committed-directory and ignored-and-untracked checks, in-repo catalogue
  checks and ``jank`` history), :func:`repo_inspect_scan`
  (a read-only content scanner — today the ``gitleaks`` secret scan), and
  :func:`repo_inspect_probe`, the narrowest member, which reads nothing at
  all — not the repository, not the environment — and only asks an external
  tool whether it is installed and at what version.
- **user_state** — :func:`user_state_write`, the per-user decisions under
  ``$XDG_STATE_HOME/hypergumbo/``: trust grants, in-repo catalogue grants and
  the repo-tier offer's answer (INV-kuroj); and :func:`user_state_update`, the
  file the user's runs share to say what memory they will take.
- **user_config** — the catalogue home (``$XDG_CONFIG_HOME/hypergumbo/``, or
  the directory ``--home`` names): :func:`user_config_mkdir` /
  :func:`user_config_write`, which ``init-catalogs`` seeds it through and the
  sharing package (``hypergumbo-social``) installs overlays through; and, for
  that package's own files, :func:`user_config_publish` (its lists),
  :func:`user_config_create_private` (its signing key) and the zone-enforced
  :func:`user_config_unlink` (an overlay it installed).
- **developer_checkout** — :func:`developer_checkout_write`, the example tree
  the repo-tier offer places in ``~/hypergumbo`` on a "y" (ADR-0047 ruling 9).
- **worker_pipe** — :func:`worker_pipe_write`, a forked worker's pickled
  result written to the pipe its parent made before the fork
  (``forked_workers``, ``parallel_parity``). Zone-enforced: a descriptor that
  is not a pipe raises.
- **analyser_backend** — the SCIP indexers (scip-python, scip-typescript and
  scip-go run whenever they are installed, rust-analyzer and scip-java only after a yes:
  ADR-0045 ruling 9), which READ the analysed
  repository and act on it, so they sit outside ``repo_inspection`` (whose
  split trigger is exactly that): :func:`backend_index_scip_python` (static
  inference: runs none of the project's code, though it launches pip and
  python from ``PATH``), :func:`backend_index_scip_typescript` (static
  inference: launches nothing), :func:`backend_index_scip_go` (static inference:
  runs none of the project's code, though it launches ``go list`` in the
  module),
  :func:`backend_index_rust_analyzer`, which EXECUTES the project's
  ``build.rs`` and proc macros, and :func:`backend_index_scip_java`, which
  EXECUTES the project's Maven or Gradle build. One wrapper each, so a claim
  can permit one and prohibit another (INV-tusos).

What this pattern does NOT do:
- It does NOT prevent misuse for the NON-enforced wrappers — a
  developer who calls ``tmp_artifact_write`` on a cache path still gets
  the wrong zone label, silently. For those the pattern is a
  declarative-honesty discipline; the linter or audit catches drift.
  The zone-enforced wrappers listed above are the exception: they enforce
  containment at runtime, because a mislabelled delete, rename or archive
  extraction is not recoverable the way a mislabelled plain write is.
- It does NOT extend hypergumbo-the-tool's analyzer with new
  capabilities. The analyzer still works on call-graph BFS by callee
  name. The wrappers just give the BFS distinct callees to bin into
  zones.
- It is NOT a public API for consumers. It ships inside hypergumbo-core
  only so hypergumbo's OWN code can be zone-tagged; the
  pattern is documented in ``SECURITY.md`` as the recommended
  technique for any hypergumbo user wanting path-bounded claims in
  their own code (in any language). Each project authors its own
  wrappers in its own language.
"""
from __future__ import annotations

import os
import secrets
import shutil
import stat
# The repo_inspection zone below is built on this; see its section header.
import subprocess  # nosec B404
import time
from contextlib import contextmanager
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any, Mapping

from .tool_path import backend_tools_root, neutral_directory, outside_path, resolve_outside


class SafetyZoneViolation(RuntimeError):
    """A zone wrapper was handed a path outside the zone it declares.

    Raised rather than silently no-oping: a caller asking to delete
    ``$HOME`` through the cache wrapper has a bug, and swallowing it would
    hide the bug while still failing to do what the caller asked.
    """


def _cache_zone_root() -> Path:
    """Root of the ``user_cache`` zone: ``$XDG_CACHE_HOME/hypergumbo``.

    Resolved at call time, not import time, so a test (or a user) changing
    ``XDG_CACHE_HOME`` moves the zone with it. Duplicating
    ``repo_cache._get_xdg_cache_base`` is deliberate and narrow:
    that module imports this one for its writes.
    """
    import os

    xdg = os.environ.get("XDG_CACHE_HOME")
    base = Path(xdg) if xdg else Path.home() / ".cache"
    return base / "hypergumbo"


def user_cache_root() -> Path:
    """``$XDG_CACHE_HOME/hypergumbo``, for a caller that keeps a file of its
    own there (the root of the ``user_cache`` zone, :func:`_cache_zone_root`)."""
    return _cache_zone_root()


def _tmp_zone_root() -> Path:
    """Root of the ``tmp_artifact`` zone: the system temp directory."""
    import tempfile

    return Path(tempfile.gettempdir())


def _install_zone_root() -> Path:
    """Root of the ``install_artifact`` zone: ``~/.local/bin``.

    Kept as a literal rather than imported from :mod:`gitleaks` (which owns
    ``GITLEAKS_INSTALL_DIR``) so this module stays import-light and so the
    zone boundary is stated where it is enforced. ``test_safety_zones``
    pins the two against each other, so they cannot drift apart silently.
    """
    return Path.home() / ".local" / "bin"


def _require_within_zone(path: Path, root: Path, zone: str) -> None:
    """Refuse ``path`` unless it is inside ``root``.

    The escape this closes, stated plainly because a guard whose reason is
    forgotten gets removed: ``pathlib`` discards the left operand when the
    right is ABSOLUTE, so a target built as ``cache_dir / repo`` with
    ``--repo /home/you/thesis`` IS ``/home/you/thesis``, and deleting it
    recursively deletes the user's directory while reporting a routine cache
    eviction. A relative ``../..`` escapes the same way. Checking ``is_dir()``
    tests existence, not containment.

    Both paths are ``resolve()``d first, so a symlink pointing out of the
    zone is refused too; checking the unresolved path would let
    ``<cache>/evil -> /`` through.

    ``root`` itself is permitted (clearing the whole cache is legitimate);
    anything above or beside it is not.
    """
    try:
        resolved = path.resolve()
        resolved_root = root.resolve()
    except OSError as exc:  # pragma: no cover - unreadable path component
        raise SafetyZoneViolation(
            f"cannot resolve {path} to check the {zone} zone: {exc}",
        ) from exc
    if resolved != resolved_root and not resolved.is_relative_to(resolved_root):
        raise SafetyZoneViolation(
            f"refusing to operate on {resolved}: outside the {zone!r} safety "
            f"zone rooted at {resolved_root}",
        )


def _require_within_zone_by_name(path: Path, root: Path, zone: str) -> None:
    """Refuse ``path`` unless it is spelled as something below ``root``.

    :func:`_require_within_zone` for a zone whose symlinks are the user's own.
    A dotfiles manager links a channel directory of the catalogue home to a
    checkout elsewhere, and a resolving check would refuse that user's own
    files. The two escapes that function describes, an absolute right-hand
    side and a ``..``, are refused here by their spelling. A symlink that
    leads out is NOT refused, so this is for a directory only the user writes.
    ``root`` itself is refused too.
    """
    below = path.parts[len(root.parts):] if path.is_relative_to(root) else ()
    if not below or ".." in below:
        raise SafetyZoneViolation(
            f"refusing to operate on {path}: not below {root}, the root of "
            f"the {zone!r} safety zone",
        )


def _safety_zone_barrier() -> None:
    """Structural-taint-pass barrier marker. Invoked by every wrapper below.

    The wrapper functions in this module each call this marker exactly
    once. Declaring ``_safety_zone_barrier`` as a sanitizer for every
    entry-point taint label in
    ``docs/hypergumbo-self-catalog/zone_barrier_sanitizers.yaml`` makes
    each wrapper itself behave as a sanitizer node in the structural
    BFS: the BFS records the wrapper as a zone sink (correct) but does
    NOT propagate forward into the wrapper's internal
    ``open`` / ``json.dump`` / ``Path.write_text`` calls — which would
    otherwise spuriously fire a ``host_fs`` finding for every
    user_out / user_cache / tmp_artifact write.

    Body is a no-op at runtime. The presence of the call is what makes
    each wrapper a sanitizer node.
    """


def cache_write(path: Path, content: str) -> None:
    """Write content to a hypergumbo cache path under ``~/.cache/hypergumbo/``.

    SAFETY ZONE: ``user_cache``. Only invoke for paths under the
    hypergumbo cache directory; never for arbitrary user paths.
    """
    _safety_zone_barrier()
    path.write_text(content)


def cache_write_bytes(path: Path, data: bytes) -> None:
    """Binary version of :func:`cache_write` for non-text cache entries.

    SAFETY ZONE: ``user_cache``.
    """
    _safety_zone_barrier()
    path.write_bytes(data)


def cache_rmtree(
    path: Path, zone_root: Path | None = None, *, missing_ok: bool = False
) -> None:
    """Recursively delete a cache directory under ``~/.cache/hypergumbo/``.

    SAFETY ZONE: ``user_cache``. Used by ``cache-clear`` to remove entries, and
    by the end-of-run eviction after ``survey`` (``_maybe_evict_cache`` and
    ``_archive_entry``) to drop what it reclaims. Wrapping ``shutil.rmtree``
    here gives the structural-taint pass a distinct callee: a bare ``.rmtree``
    callee match cannot tell a cache eviction apart from an arbitrary
    filesystem delete reachable from the runtime CLI.

    ENFORCED, not merely declared: a path outside the cache root raises
    :class:`SafetyZoneViolation`. See :func:`_require_within_zone` for the
    escape this closes.

    ``zone_root`` lets a caller that already resolved the cache base pass it
    in, so the guard is checked against the SAME root the caller is
    operating in rather than a second, independently-derived one. Omitting
    it falls back to the XDG-derived default — a caller that forgets is
    still guarded, just against the default zone.

    ``missing_ok`` is for trees another process may be removing at the same
    time (INV-durin: two runs evicting together). A ``FileNotFoundError`` then
    means the other process removed that part first; the walk is retried until
    nothing is left, which terminates because nothing adds to a tree that is
    being reclaimed. Any other error still propagates.
    """
    _safety_zone_barrier()
    _require_within_zone(path, zone_root or _cache_zone_root(), "user_cache")
    while True:
        try:
            shutil.rmtree(path)
            return
        except FileNotFoundError:
            if not missing_ok:
                raise
            if not os.path.lexists(path):
                return


def cache_write_zip(
    path: Path,
    root: Path,
    members: "list[Path]",
    zone_root: Path | None = None,
) -> None:
    """Write a deflate zip of *members* (arcnames relative to *root*) into the cache.

    SAFETY ZONE: ``user_cache``. Soft-deleted cache entries are archived rather
    than destroyed, and building that archive is a cache WRITE like any other —
    it belongs behind a wrapper for the same reason ``cache_write`` does.
    Constructing a ``ZipFile`` inside runtime-path code would be an unwrapped
    fs-write primitive: the zone-barrier sanitizer would not apply, the write
    would land as an unsanitized ``host_fs`` flow, and the discipline gate
    (``test_runtime_fs_write_wrapper_discipline``) fires on it — correctly, and
    by NAME, since a syntactic check cannot tell a path-backed ZipFile from an
    in-memory one.

    ENFORCED, not merely declared: a destination outside the cache root raises
    :class:`SafetyZoneViolation`.

    The archive is assembled in memory and written in one call, so peak
    additional memory is the COMPRESSED size rather than the size of the
    inputs, which are streamed through the compressor.
    """
    import io
    import zipfile

    _safety_zone_barrier()
    _require_within_zone(path, zone_root or _cache_zone_root(), "user_cache")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for member in members:
            zf.write(member, member.relative_to(root))
    path.write_bytes(buf.getvalue())


def cache_unlink(path: Path, zone_root: Path | None = None) -> None:
    """Delete a single file under ``~/.cache/hypergumbo/``.

    SAFETY ZONE: ``user_cache``. The soft-delete folders hold one zip per
    evicted entry, so bounding them means unlinking FILES rather than trees —
    ``cache_rmtree``'s shape does not fit, and a bare ``Path.unlink`` would be
    an unwrapped filesystem delete reachable from the runtime CLI, which the
    ``runtime-cli-no-host-fs`` claim reports as a ``host_fs`` flow.

    ENFORCED, not merely declared: a path outside the cache root raises
    :class:`SafetyZoneViolation`, via the same guard ``cache_rmtree`` uses.
    """
    _safety_zone_barrier()
    _require_within_zone(path, zone_root or _cache_zone_root(), "user_cache")
    path.unlink()


def cache_rename(src: Path, dst: Path, zone_root: Path | None = None) -> None:
    """Rename a path within ``~/.cache/hypergumbo/``.

    SAFETY ZONE: ``user_cache``. Used by ``_archive_entry`` to publish a
    ``.partial`` archive under its final name and to move an evicted entry to
    the ``.evicting-`` scratch name — the rename-before-delete ordering that
    is the whole crash-safety argument for soft eviction.

    WHY A WRAPPER. ``Path.rename`` is a catalogued ``host_fs`` sink, so a bare
    rename in ``_archive_entry`` (reachable from ``cmd_run`` and
    ``cmd_cache_status`` via ``_maybe_evict_cache``) violates
    ``runtime-cli-no-host-fs`` even though both endpoints are inside the
    cache: what the claim needs is the barrier that says so. This is the same
    argument ``cache_unlink``'s docstring makes about a bare ``Path.unlink``.

    ENFORCED, not merely declared: **both** endpoints must lie within the
    cache root or :class:`SafetyZoneViolation` is raised. Checking only the
    source would leave the wrapper able to deposit cache bytes anywhere on
    the host, which is the one way a rename's guard differs in shape from
    every single-path wrapper above.

    ``zone_root`` has the same meaning as in :func:`cache_rmtree`: a caller
    that already resolved the cache base passes it in so the guard is checked
    against the SAME root it is operating in.
    """
    _safety_zone_barrier()
    root = zone_root or _cache_zone_root()
    _require_within_zone(src, root, "user_cache")
    _require_within_zone(dst, root, "user_cache")
    src.rename(dst)


def user_out_write(path: Path, content: str) -> None:
    """Write content to a user-supplied ``--out`` / ``--output`` path.

    SAFETY ZONE: ``user_out``. Used by ``slice --files --output``,
    ``backend-agreement --out``, ``jank --out`` and the handler-slice index that ``run``
    writes beside its ``--out``. The user typed the path; they own it.
    (``run_survey`` also reaches this wrapper when no ``--out`` was given and
    the path is the results cache: a mislabel, INV-supod.)
    """
    _safety_zone_barrier()
    path.write_text(content)


def user_out_write_bytes(path: Path, data: bytes) -> None:
    """Binary version of :func:`user_out_write`. SAFETY ZONE: ``user_out``.

    Used for a signed record, whose bytes are what was hashed, in the
    directory the user named (``social publish --to-dir``, a relay's
    ``--repo``).
    """
    _safety_zone_barrier()
    path.write_bytes(data)


def user_out_rename(src: Path, dst: Path, zone_root: Path) -> None:
    """Move a finished file over ``dst``, inside a directory the user named.

    SAFETY ZONE: ``user_out``. Used by the relay, which writes a record it has
    accepted under ``.git`` in the store its operator named and moves it into
    place whole, so a batch commit never picks up half of one. ``os.replace``:
    an existing ``dst`` is replaced.

    ENFORCED: **both** endpoints must lie within ``zone_root`` or
    :class:`SafetyZoneViolation` is raised, as in :func:`cache_rename`. No
    default root can exist, since the user names it, so the caller must.
    """
    _safety_zone_barrier()
    _require_within_zone(src, zone_root, "user_out")
    _require_within_zone(dst, zone_root, "user_out")
    os.replace(src, dst)


def _scratch_sibling(target: Path) -> Path:
    """The hidden name a publishing write uses before renaming onto ``target``.

    Unique per process and call, so two runs never share one; no reader looks
    for a ``.writing`` name, so a scratch file left by a SIGKILL is inert.
    """
    return target.with_name(
        f".{target.name}.{os.getpid()}.{secrets.token_hex(4)}.writing",
    )


@contextmanager
def _publish_when_complete(path: Path, *, keep_mode: bool) -> Iterator[Path]:
    """Yield a hidden sibling of ``path`` to write; rename it over ``path`` after.

    Not a wrapper: the ``user_out`` JSON wrappers call it after their barrier
    (``install_artifact_copy`` publishes the same way, in its own zone).
    The caller creates the yielded file. When its block finishes, the file is
    renamed over ``path`` (``os.replace``, atomic on one filesystem); when the
    block raises -- or the process is interrupted -- the sibling is removed and
    ``path`` is exactly what it was before.

    WHY. ``survey.json`` in the results cache is found by existence alone, so a
    survey killed while writing it in place (Ctrl-C, the OOM killer on a big
    map, a full disk) would leave a truncated file that every read command
    serves as a cache hit and fails on, "not valid JSON", until the user
    re-surveys. Likewise a gitleaks install that dies mid-copy would leave a
    partial binary shadowing a working one on PATH. Eviction follows the same
    rule: publish whole files only.

    A symlinked ``path`` is resolved first, so the link keeps pointing at the
    file it named and that file is what is replaced. ``keep_mode`` carries an
    existing target's permission bits over, so a user who narrowed their output
    file does not see it widened by the rename. A SIGKILL can still leave the
    sibling (:func:`_scratch_sibling`).
    """
    target = Path(os.path.realpath(path))
    scratch = _scratch_sibling(target)
    try:
        yield scratch
        if keep_mode and target.exists():
            os.chmod(scratch, stat.S_IMODE(target.stat().st_mode))
        os.replace(scratch, target)
    except BaseException:
        if os.path.lexists(scratch):
            os.unlink(scratch)
        raise


def user_out_open_json_dump(path: Path, obj: Any) -> None:
    """``with open(path, "w") as f: json.dump(obj, f, ...)`` in one call.

    SAFETY ZONE: ``user_out``. Same semantics as ``user_out_write`` but
    for the common ``open() + json.dump()`` shape used by ``cmd_compact``,
    ``cmd_run``, and similar. Always ``indent=2, sort_keys=True`` to
    keep output deterministic — required so the safety claim's
    re-verification can run on a freshly-generated artifact and produce
    byte-identical output.

    PUBLISHED WHOLE (:func:`_publish_when_complete`): a dump that dies part-way
    leaves the previous file intact, because ``survey.json`` in the results
    cache is trusted by its existence alone.
    """
    _safety_zone_barrier()
    from .json_chunks import iter_indented_json
    with _publish_when_complete(path, keep_mode=True) as scratch:
        with open(scratch, "x") as f:
            f.writelines(iter_indented_json(obj))


def user_out_open_json_dump_gzip(
    path: Path, obj: Any, *, reproducible: bool = False,
) -> None:
    """``gzip.open + json.dump`` in one call. Same semantics as
    :func:`user_out_open_json_dump` but writes a gzipped JSON payload.

    SAFETY ZONE: ``user_out``. Used by ``cmd_run`` when ``--gzip`` is
    set, on both the main output and the budget-tier outputs. The
    inner JSON encoding is identical to the uncompressed path
    (``indent=2, sort_keys=True``) so ``gunzip <out>.json.gz`` produces
    byte-identical content to the uncompressed path's output. Published whole,
    as :func:`user_out_open_json_dump` is.

    The gzip header records a modification time and the name of the file
    written, here a scratch sibling; ``reproducible`` (``survey
    --reproducible``) writes a zero time and no name, so two runs give the
    same compressed bytes and not only the same JSON.
    """
    _safety_zone_barrier()
    import gzip
    import io
    from .json_chunks import iter_indented_json
    with _publish_when_complete(path, keep_mode=True) as scratch:
        if reproducible:
            with open(scratch, "xb") as raw, gzip.GzipFile(
                filename="", mode="wb", fileobj=raw, mtime=0,
            ) as packed, io.TextIOWrapper(packed, encoding="utf-8") as f:
                f.writelines(iter_indented_json(obj))
        else:
            with gzip.open(scratch, "xt") as f:
                f.writelines(iter_indented_json(obj))


def user_out_mkdir(path: Path, *, parents: bool = False, exist_ok: bool = False) -> None:
    """Create the parent directory of a user-supplied ``--out`` path.

    SAFETY ZONE: ``user_out``. A wrapped :func:`user_out_write` /
    :func:`user_out_open_json_dump` is often preceded by the ``mkdir`` that
    creates its directory; that ``mkdir`` needs a wrapper of the same zone, or
    it surfaces as a raw ``host_fs`` flow beside a correctly wrapped write.
    (history: INV-zudak)

    DELIBERATELY NOT ZONE-BOUNDED, unlike :func:`tmp_artifact_rmtree` and
    :func:`cache_rmtree`. There is no zone root to check against: the user
    names this path with ``--out``, and any directory they can write to is a
    legitimate destination. What the wrapper buys is not restriction but
    ATTRIBUTION — the zone-barrier sanitizer stops the taint walk here, so the
    write is recorded as a ``user_out`` crossing instead of surfacing as an
    unsanitized ``host_fs`` flow that ``runtime-cli-no-host-fs`` must report.
    Creating the directory the user asked for is correct behaviour; doing it
    through a bare ``Path.mkdir`` makes it indistinguishable from arbitrary
    directory creation.
    """
    _safety_zone_barrier()
    path.mkdir(parents=parents, exist_ok=exist_ok)


def cache_mkdir(path: Path, *, parents: bool = False, exist_ok: bool = False) -> None:
    """Create a cache directory (typically under ``~/.cache/hypergumbo/``).

    SAFETY ZONE: ``user_cache``. INV-zudak: ``Path.mkdir`` is an
    fs-write primitive that needs to route through the wrapper just like
    ``cache_write`` / ``cache_write_bytes`` do, so the verify-claims
    pass can distinguish ``user_cache`` scaffolding from arbitrary
    ``host_fs`` directory creation.
    """
    _safety_zone_barrier()
    path.mkdir(parents=parents, exist_ok=exist_ok)


def tmp_artifact_write(path: Path, content: str, *, executable: bool = False) -> None:
    """Write content to an ephemeral path under ``/tmp/`` or a tempdir.

    SAFETY ZONE: ``tmp_artifact``. Used by ``build_grammar`` for the
    tree-sitter package scaffolding (``__init__.py``, ``binding.c``,
    ``setup.py``). These writes are intentionally ephemeral — the OS clears
    them on reboot — and not audit-load-bearing the way cache writes are.
    ``executable`` is for the scripts scip-python starts pip and python
    through (``hypergumbo_lang_scip_python.invoke``).
    """
    _safety_zone_barrier()
    path.write_text(content)
    if executable:
        path.chmod(0o700)


def tmp_artifact_write_bytes(path: Path, data: bytes) -> None:
    """Write downloaded bytes into the tmp zone.

    SAFETY ZONE: ``tmp_artifact``. Used by ``install-gitleaks`` to land the
    release archive inside a :func:`tmp_artifact_dir` before
    :func:`tmp_artifact_extract` unpacks it; only the extracted binary
    reaches the install zone (:func:`install_artifact_copy`). Writing the
    archive through an ``install_artifact`` wrapper would make verify-claims
    count a scratch write as an install.

    ENFORCED, though its one caller's path is inside the zone by
    construction: the check makes the name true of every future caller too.
    """
    _safety_zone_barrier()
    _require_within_zone(path, _tmp_zone_root(), "tmp_artifact")
    path.write_bytes(data)


def tmp_artifact_copy(src: Path, dst: Path) -> None:
    """Copy one file into the tmp zone (``shutil.copy2``).

    SAFETY ZONE: ``tmp_artifact``. Used by the ``social`` experiments, which
    run an analysis against a throwaway copy of the user's catalogue home.

    ENFORCED for ``dst``. ``src`` is only read and may be anywhere.
    """
    _safety_zone_barrier()
    _require_within_zone(dst, _tmp_zone_root(), "tmp_artifact")
    shutil.copy2(src, dst)


def tmp_artifact_copytree(
    src: Path, dst: Path, *,
    ignore: "Callable[[str, list[str]], Iterable[str]] | None" = None,
) -> None:
    """Copy a directory into the tmp zone; ``dst`` must not exist yet.

    SAFETY ZONE: ``tmp_artifact``. :func:`tmp_artifact_copy` for a whole
    directory. ``ignore`` is ``shutil.copytree``'s: called with each directory
    and its names, it returns the names to leave out. A symlink inside ``src``
    is followed and its target's content copied (``symlinks=False``).

    ENFORCED for ``dst``. The names below it are ``src``'s directory entries,
    which cannot spell a way out.
    """
    _safety_zone_barrier()
    _require_within_zone(dst, _tmp_zone_root(), "tmp_artifact")
    shutil.copytree(src, dst, symlinks=False, ignore=ignore)


def tmp_artifact_mkdir(path: Path, *, parents: bool = False, exist_ok: bool = False) -> None:
    """Create an ephemeral build directory under ``/tmp/`` or a tempdir.

    SAFETY ZONE: ``tmp_artifact``. INV-zudak: pairs with
    :func:`tmp_artifact_write` and :func:`tmp_artifact_rmtree` so that
    every fs-write primitive used by ``build_grammars.py`` routes
    through the wrapper. Without this, ``Path.mkdir`` callsites in
    grammar-scaffolding code surface as raw ``host_fs`` flows.
    """
    _safety_zone_barrier()
    path.mkdir(parents=parents, exist_ok=exist_ok)


def tmp_artifact_rmtree(path: Path) -> None:
    """Recursively delete an ephemeral build directory under ``/tmp/``.

    SAFETY ZONE: ``tmp_artifact``. Used by ``build_grammars.py`` to
    refresh the per-grammar scaffold directory before regenerating it, and by
    ``sketch`` to remove the legacy sketch-compare directory.
    Distinct wrapper from :func:`cache_rmtree` so verify-claims can
    distinguish cache eviction from grammar-build scaffold reset.

    ENFORCED: a path outside the system temp directory raises
    :class:`SafetyZoneViolation`.
    """
    _safety_zone_barrier()
    _require_within_zone(path, _tmp_zone_root(), "tmp_artifact")
    shutil.rmtree(path)


def tmp_artifact_extract(archive: Path, dest: Path) -> None:
    """Unarchive INTO the tmp_artifact zone, member by member.

    SAFETY ZONE: ``tmp_artifact``. ENFORCED, and enforced TWICE OVER, because
    an archive is the one input that NAMES ITS OWN DESTINATIONS: the caller's
    ``dest`` must lie in the zone, and so must every member path after
    resolution. Checking only ``dest`` would repeat the escape
    :func:`_require_within_zone` describes one level down -- containment of
    the argument you looked at, while the thing doing the writing supplies
    paths you did not.

    Extraction is a filesystem write even though ``extractall`` is not in the
    enumerated list of fs-write primitives (write_text / mkdir / unlink / ...):
    the taint pass sees it through the catalogued ``zipfile.ZipFile`` /
    ``tarfile`` receivers, and unwrapped it violates
    ``install-gitleaks-no-host-fs``, which asserts that writes go ONLY through
    wrappers. (history: INV-lalad, INV-zudak, WI-jabus)

    THE TAR BRANCH IS THE DANGEROUS ONE, and it is the one almost every user
    takes: ``_get_download_url`` picks ``.zip`` only on Windows. CPython's
    ``zipfile._extract_member`` already strips drives, leading separators and
    every ``..`` component, so a zip genuinely cannot escape; ``tarfile``'s
    default extraction filter is ``fully_trusted`` and can write through
    ``..``, through an absolute member name, and through a symlink whose
    TARGET no path check sees. So symlinks, hardlinks and every other
    non-regular member are refused outright rather than validated.

    ``filter="data"`` is deliberately NOT relied upon. ``requires-python`` is
    ``>=3.10`` and the parameter raises ``TypeError`` before 3.10.12, so it
    would be a guarantee on some interpreters and an exception on others --
    and a stdlib promise is not a repo-enforced barrier anyway. The explicit
    loop below is the barrier, on every supported version.
    """
    import tarfile
    import zipfile

    _safety_zone_barrier()
    _require_within_zone(dest, _tmp_zone_root(), "tmp_artifact")
    dest_root = dest.resolve()
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            for name in zf.namelist():
                _require_within_zone(dest / name, dest_root, "tmp_artifact")
            # The suppressions sit HERE, one line under the loop that earns
            # them: every member was resolved against dest_root immediately
            # above. A suppression with no such check before it is a waiver,
            # not a mitigation.
            zf.extractall(dest)  # noqa: S202  # nosec B202
        return
    with tarfile.open(archive, "r:gz") as tf:
        for member in tf.getmembers():
            if not (member.isreg() or member.isdir()):
                raise SafetyZoneViolation(
                    f"refusing to extract {member.name!r} from {archive}: "
                    f"only regular files and directories are permitted in the "
                    f"'tmp_artifact' zone, and this member is neither (a "
                    f"symlink or device node names a target no path check "
                    f"sees)",
                )
            _require_within_zone(dest / member.name, dest_root, "tmp_artifact")
        # As above: validated member-by-member, and non-regular members
        # refused outright, which is more than `filter="data"` would give on
        # the interpreters this package supports.
        tf.extractall(dest)  # noqa: S202  # nosec B202


@contextmanager
def tmp_artifact_dir(*, prefix: str | None = None) -> Iterator[str]:
    """Create (and clean up) an ephemeral scratch DIRECTORY in the tmp zone.

    SAFETY ZONE: ``tmp_artifact``. The context-manager sibling of
    :func:`tmp_artifact_write` / :func:`tmp_artifact_mkdir` /
    :func:`tmp_artifact_rmtree`, for callers that need a whole throwaway
    directory rather than a named path — ``gitleaks.install_gitleaks`` (archive
    extraction), ``gitleaks._scan`` (the scan's working directory),
    ``build_grammars.build_all_grammars`` (the default grammar build directory,
    which must be private: pip runs the ``setup.py`` written into it), the
    rust-analyzer run in ``graceful_degrade``, scip-python's and scip-java's
    index scratch, and scip-typescript's (its index, and the scratch project that names the
    files no ``tsconfig.json`` of the repository includes; its availability
    probe runs from the filesystem root, not from here).

    WHY A WRAPPER. Every fs-write primitive on a claimed entry point must
    route through a wrapper, and ``tempfile.TemporaryDirectory`` creates a
    directory without being one of the enumerated primitives (write_text /
    mkdir / unlink / chmod / copy2 / rmtree / replace): it is
    CONSTRUCTOR-shaped, visible to the taint walk only through the
    ``instantiates`` edges in ``TAINT_CALL_EDGE_TYPES``. An enumerated list of
    primitives is only as complete as the analysis that would notice a
    missing one. (history: INV-lalad, INV-zudak)

    No ``_require_within_zone`` check: unlike the other wrappers this does not
    accept a caller-supplied path — ``TemporaryDirectory`` allocates inside
    :func:`_tmp_zone_root` by construction, so the zone is guaranteed by the
    primitive rather than asserted against an argument.
    """
    import tempfile

    _safety_zone_barrier()
    with tempfile.TemporaryDirectory(prefix=prefix) as tmpdir:
        yield tmpdir


def install_artifact_mkdir(path: Path, *, parents: bool = False, exist_ok: bool = False) -> None:
    """Create an install-target directory (typically under ``~/.local/`` or
    an extras install dir).

    SAFETY ZONE: ``install_artifact``. INV-zudak: pairs with
    :func:`install_artifact_copy` so the install zone has a complete
    sink surface for verify-claims. Used by ``install-gitleaks`` to
    scaffold ``GITLEAKS_INSTALL_DIR`` before landing the binary.
    """
    _safety_zone_barrier()
    path.mkdir(parents=parents, exist_ok=exist_ok)


def install_artifact_copy(src: Path, dst: Path) -> None:
    """Copy a built/extracted binary to its installation target path.

    SAFETY ZONE: ``install_artifact``. Used by ``install-gitleaks`` to
    place the gitleaks binary under ``~/.local/bin/``. Wraps
    ``shutil.copy2`` so the install-artifact zone has a distinct sink
    callee, separate from the general filesystem zone.

    ENFORCED: ``dst`` is resolved, so a ``~/.local/bin/gitleaks`` that is a
    symlink to a binary elsewhere (a dotfile manager's, ``~/go/bin``'s) raises
    :class:`SafetyZoneViolation` instead of being overwritten through the link
    -- the same file :func:`install_artifact_unlink` refuses to remove.

    PUBLISHED WHOLE, as :func:`_publish_when_complete` does for ``user_out``:
    a copy that dies part-way leaves the previous binary intact. A partial one
    would be preferred over a good gitleaks on PATH, could not run, and would
    turn every later secret scan off. Inline rather than through that helper so each
    zone's writes stay in a function of that zone.
    """
    _safety_zone_barrier()
    _require_within_zone(dst, _install_zone_root(), "install_artifact")
    target = Path(os.path.realpath(dst))
    scratch = _scratch_sibling(target)
    try:
        shutil.copy2(src, scratch)
        os.replace(scratch, target)
    except BaseException:
        if os.path.lexists(scratch):
            os.unlink(scratch)
        raise


def install_artifact_chmod(path: Path, mode: int) -> None:
    """Set the mode bits on an installed binary (typically +x).

    SAFETY ZONE: ``install_artifact``. Called immediately after
    ``install_artifact_copy`` lands a binary, to make it executable.
    Distinct wrapper so verify-claims can distinguish hypergumbo's own
    post-install ``chmod`` from arbitrary mode-bit mutation on the
    user's filesystem.

    ENFORCED, as :func:`install_artifact_copy` is: ``chmod`` follows a
    symlink, so an unchecked one would re-mode a file outside the zone.
    """
    _safety_zone_barrier()
    _require_within_zone(path, _install_zone_root(), "install_artifact")
    path.chmod(mode)


def install_artifact_unlink(path: Path) -> None:
    """Remove an installed binary (uninstall path).

    SAFETY ZONE: ``install_artifact``. Used by ``cmd_uninstall_gitleaks``
    to evict the hypergumbo-managed binary. Distinct wrapper so
    verify-claims's overapproximate ``.unlink`` matches don't conflate
    install/uninstall flows with arbitrary file removal.

    ENFORCED: a path outside ``~/.local/bin`` raises
    :class:`SafetyZoneViolation`.
    """
    _safety_zone_barrier()
    _require_within_zone(path, _install_zone_root(), "install_artifact")
    path.unlink()


def backend_tools_mkdir(path: Path) -> None:
    """Create a directory for a backend's programs, parents included.

    SAFETY ZONE: ``install_artifact``, below
    :func:`~hypergumbo_core.tool_path.backend_tools_root`: where
    ``install-backend`` keeps the programs it installs, apart from everything
    the user installed. ENFORCED, as every ``backend_tools_*`` wrapper is.
    """
    _safety_zone_barrier()
    _require_within_zone(path, backend_tools_root(), "install_artifact")
    path.mkdir(parents=True, exist_ok=True)


def backend_tools_write(path: Path, data: bytes, *, executable: bool = False) -> None:
    """Write one file of a backend's programs. SAFETY ZONE: ``install_artifact``, ENFORCED."""
    _safety_zone_barrier()
    _require_within_zone(path, backend_tools_root(), "install_artifact")
    path.write_bytes(data)
    if executable:
        path.chmod(0o755)


def backend_tools_remove(path: Path) -> None:
    """Delete one backend's directory, or one file. SAFETY ZONE: ``install_artifact``, ENFORCED."""
    _safety_zone_barrier()
    _require_within_zone(path, backend_tools_root(), "install_artifact")
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def backend_tools_extract(archive: bytes, dest: Path) -> None:
    """Unpack a ``.tar.gz`` of a program into ``dest``, without its top directory.

    SAFETY ZONE: ``install_artifact``, ENFORCED for ``dest`` and again for every
    member, as :func:`tmp_artifact_extract` says: an archive names its own
    destinations. Node.js and the JDK hold symbolic links, which that wrapper
    refuses outright. Here one is made when it is relative and what it names
    lies inside ``dest``. Members are written one by one, each parent resolved
    first, so a link made earlier cannot lead a later member out. A hard link
    or a device is refused.
    """
    import io
    import tarfile

    _safety_zone_barrier()
    _require_within_zone(dest, backend_tools_root(), "install_artifact")
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tf:
        for member in tf:
            parts = Path(member.name).parts[1:]
            if not parts:
                continue
            target = dest.joinpath(*parts)
            _require_within_zone(target.parent, dest, "install_artifact")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if member.issym():
                if os.path.isabs(member.linkname):
                    raise SafetyZoneViolation(f"refusing {member.name!r}: a link to {member.linkname!r}")
                _require_within_zone(target.parent / member.linkname, dest, "install_artifact")
                os.symlink(member.linkname, target)
                continue
            body = tf.extractfile(member) if member.isreg() else None
            if body is None:
                raise SafetyZoneViolation(f"refusing {member.name!r}: not a file, directory or symbolic link")
            with open(target, "xb") as out:
                shutil.copyfileobj(body, out)
            target.chmod(member.mode & 0o755)


# ---------------------------------------------------------------------------
# repo_inspection zone (WI-fasuv)
# ---------------------------------------------------------------------------
#
# WHY THIS ZONE EXISTS. Runtime CLI subcommands DO launch subprocesses
# against the analysed repository: a default ``sketch`` runs local git
# (fingerprinting, repo identity), a real gitleaks secret scan, and a
# rust-analyzer ``--version`` probe. ``runtime-cli-no-subprocess`` stays true
# by declaring that capability through these wrappers, not by rewording the
# claim with a carve-out ("except read-only repo inspection"): a carve-out
# with nothing enforcing its bounds weakens a shipped security claim until it
# is true by meaning less, while the wrappers keep the boundary
# machine-checked. (history: WI-fasuv)
#
# WHAT UNITES THESE THREE, since it is not what they read. It is what they
# CANNOT do: none writes to the host filesystem, none takes a network action on
# the user's behalf, and none executes code originating in the analysed
# repository. That last one is the load-bearing property, and it is not a
# property of the program alone: git starts programs its configuration names
# (fsmonitor, hooks, filters, diff drivers, gpg, the transport for a lazy
# fetch), and a version manager starts the program a version file names. So
# :func:`repo_inspect_git` owns git's hardening (the subcommands it runs, the
# ``-c`` overrides, the environment it scrubs), and the callers of
# :func:`repo_inspect_probe` and :func:`repo_inspect_scan` resolve the
# program outside the repository and run it from a directory outside it
# (``tool_probe`` from the filesystem root, ``gitleaks`` from an empty
# scratch directory). What each of them does not close is in its docstring.
#
# THREE WRAPPERS, NOT ONE, despite near-identical bodies. This mirrors the
# existing cache_write / user_out_write / tmp_artifact_write split: the taint
# machinery keys on the FUNCTION, so separate names let a future claim
# prohibit one activity while permitting another. One wrapper would collapse
# "reads your git metadata" and "reads every byte of your source" into a single
# indistinguishable permission.
#
# RE-EVALUATION TRIGGER (a KEEP verdict needs one): if anything is added to
# this zone that reads repository CONTENT and acts on it -- rather than
# reporting on it -- split the zone before adding it.


#: ``-c key=value`` given to every git process, before the subcommand.
#: Command-line configuration is read last, so it beats the repository's own
#: ``.git/config`` and every file that config pulls in with ``include.path`` /
#: ``includeIf`` (both attacker text in an analysed tree that ships ``.git``).
_GIT_CONFIG_OVERRIDES = (
    "core.fsmonitor=false",
    "core.hooksPath=/dev/null",
    "core.pager=cat",
    "credential.helper=",
    "log.showSignature=false",
    "protocol.allow=never",
    "safe.bareRepository=explicit",
)

#: ``GIT_*`` variables never passed on to git (:func:`repo_inspect_git` says
#: why, group by group). ``GIT_CONFIG_KEY_<n>`` / ``GIT_CONFIG_VALUE_<n>``
#: go with ``GIT_CONFIG_COUNT`` (:data:`_GIT_ENV_DROPPED_PREFIXES`).
_GIT_ENV_DROPPED = frozenset({
    # Point git at another repository, work tree, index, object store or attribute source.
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_COMMON_DIR", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
    "GIT_SHALLOW_FILE", "GIT_ATTR_SOURCE", "GIT_QUARANTINE_PATH",
    # Inject configuration at command-line precedence.
    "GIT_CONFIG", "GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT",
    # Name a program for git to start.
    "GIT_EXTERNAL_DIFF", "GIT_SSH", "GIT_SSH_COMMAND", "GIT_SSH_VARIANT",
    "GIT_ASKPASS", "GIT_PROXY_COMMAND", "GIT_EDITOR", "GIT_SEQUENCE_EDITOR",
    "GIT_PAGER", "GIT_EXEC_PATH", "GIT_TEMPLATE_DIR",
    # Loosen the transport rule set below.
    "GIT_PROTOCOL_FROM_USER", "GIT_PROTOCOL",
})
_GIT_ENV_DROPPED_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")

#: Set on every git process, over any value the environment had.
_GIT_ENV_SET = (
    ("GIT_NO_LAZY_FETCH", "1"),
    ("GIT_ALLOW_PROTOCOL", ""),
    ("GIT_TERMINAL_PROMPT", "0"),
    ("GIT_OPTIONAL_LOCKS", "0"),
)

#: Each git subcommand hypergumbo runs, and the options it is always given
#: right after its name. A subcommand not listed is refused: one is added only
#: after the sweep in :func:`repo_inspect_git`'s docstring is done for it.
_GIT_SUBCOMMANDS: "Mapping[str, tuple[str, ...]]" = {
    "check-ignore": (),
    "config": (),
    "for-each-ref": (),
    "log": ("--no-ext-diff", "--no-textconv", "--no-show-signature"),
    "ls-files": (),
    "ls-tree": (),
    "rev-list": (),
    "rev-parse": (),
    "show": ("--no-ext-diff", "--no-textconv", "--no-show-signature"),
}


def _git_launch(
    argv: "list[str]", cwd: Any, env: "Mapping[str, str] | None", *, named: bool = False,
) -> "tuple[list[str], dict[str, str]]":
    """The argv and environment :func:`repo_inspect_git` starts git with.

    ``argv`` is ``["git", ("-C", dir)*, subcommand, args...]``. Its first word
    names the program and no more: git is resolved here by
    :func:`hypergumbo_core.tool_path.resolve_outside`, over the ``PATH``
    entries that are absolute and outside the directory git is asked about
    (``cwd``, then each ``-C``), and refused when it resolves inside it. That
    directory reaches git as ONE absolute ``-C``, so git means the same by
    every relative path in the arguments while the process itself starts
    elsewhere (:func:`repo_inspect_git`). ``env`` (the caller's, else the
    process's) is scrubbed the same way either way.

    ``named`` says the caller's directory is the one the user named on the
    command line. When it is, and it is itself a bare repository (``HEAD``,
    ``objects/`` and ``refs/`` and no ``.git``), ``--git-dir=.`` follows the
    ``-C``, which ``safe.bareRepository=explicit`` counts as explicit. A bare
    repository git only finds (one committed inside the analysed tree, a
    directory no user named) stays refused. An explicit ``--git-dir`` also
    skips git's ownership check (``safe.directory``): a bare repository the
    user names is read even when another user owns it. That starts nothing:
    the ownership check guards against a repository's configuration running
    a program, and every such key the subcommands reach is overridden or
    closed here (the second review's sweep of a bare all-keys trap, named
    to ``jank``, wrote no marker).
    """
    if not argv or os.path.basename(str(argv[0])) != "git":
        raise ValueError(f"repo_inspect_git runs git, not {argv[:1]!r}")
    # The process's own working directory is read only when nothing names
    # an absolute directory: it may have been deleted under a run that names
    # the repository absolutely, and need not exist for that run.
    where = None if cwd is None else Path(cwd)
    i = 1
    while i + 1 < len(argv) and argv[i] == "-C":
        where = Path(argv[i + 1]) if where is None else where / argv[i + 1]
        i += 2
    if where is None or not where.is_absolute():
        where = Path(os.getcwd()) / (where or "")
    sub = argv[i] if i < len(argv) else ""
    if sub not in _GIT_SUBCOMMANDS:
        raise ValueError(
            f"repo_inspect_git does not run 'git {sub}': a subcommand is added only "
            "after the configuration that can make it start a program is swept")
    base = os.environ if env is None else env
    git, refused = resolve_outside("git", where, base)
    if git is None:
        raise FileNotFoundError(refused or "'git' is not on PATH")
    child = {
        k: v for k, v in base.items()
        if k not in _GIT_ENV_DROPPED and not k.startswith(_GIT_ENV_DROPPED_PREFIXES)
    }
    child.update(_GIT_ENV_SET)
    child["PATH"] = outside_path(where, base)
    options = [word for pair in _GIT_CONFIG_OVERRIDES for word in ("-c", pair)]
    explicit = ["--git-dir=."] if named and _is_bare_repository(where) else []
    return ([git, *options, "--no-pager", "-C", str(where), *explicit, sub,
             *_GIT_SUBCOMMANDS[sub], *argv[i + 1:]], child)


def _is_bare_repository(path: Path) -> bool:
    """``path`` has a bare repository's layout and is no work tree's top."""
    return (not (path / ".git").exists() and (path / "HEAD").is_file()
            and (path / "objects").is_dir() and (path / "refs").is_dir())


def repo_inspect_git(argv: list[str], **kwargs: Any) -> "subprocess.CompletedProcess[Any]":
    """Run a local, read-only ``git`` command against the analysed repository.

    SAFETY ZONE: ``repo_inspection``. THE ONE PLACE hypergumbo starts git for
    an analysed repository, and the place that makes it safe to: an analysed
    tree may ship its own ``.git``, and its config is attacker text. So the
    hardening lives here, not in the callers, and a caller cannot forget it.
    A caller passes ``["git", ("-C", dir)*, subcommand, args...]`` and its
    usual ``subprocess.run`` keywords; a caller's ``env=`` is scrubbed too.
    ``named_by_user=True`` says that directory is the one the user named
    (``jank``'s): a bare repository there is then named to git explicitly
    (:func:`_git_launch`).

    THE SUBCOMMANDS, and who runs them (``_GIT_SUBCOMMANDS``; any other is
    refused with ``ValueError``):

    * ``rev-parse HEAD`` (``repo_fingerprint``), ``rev-list --max-parents=0
      HEAD`` and ``config --get remote.origin.url`` (``repo_cache``,
      repository identity), on every default run;
    * ``ls-tree HEAD`` and ``check-ignore --no-index -z --stdin`` (discovery's
      submodule, committed-directory and ignored-and-untracked checks), on
      every default run;
    * ``ls-files -s --error-unmatch`` and ``ls-tree HEAD`` (an in-repo
      catalogue's committed / modified state, ``in_repo_catalogues``), with
      in-repo catalogues opted in;
    * ``log --first-parent --raw --numstat``, ``for-each-ref --merged HEAD``
      and ``show HEAD:.git-blame-ignore-revs`` (``jank``).

    ``status`` is NOT one of them and cannot be: it compares the work tree
    with the index, which runs the clean filter ``.gitattributes`` names
    (``filter.<name>.clean``), and the attacker picks the name, so no option
    overrides it.

    WHAT CAN MAKE THESE START A PROGRAM, AND HOW EACH IS CLOSED (each pinned
    by a trap repository in ``test_repo_inspect_git_traps.py``, whose
    control arm shows the trap fires on plain git):

    * lazy fetch from a promisor remote (``extensions.partialClone``,
      ``remote.<name>.uploadpack``; every command that reads an object HEAD
      lacks: ``rev-list``, ``ls-tree``, ``log``, ``for-each-ref``, ``show``):
      ``GIT_NO_LAZY_FETCH=1`` stops the fetch; ``GIT_ALLOW_PROTOCOL`` set
      empty refuses every transport, over ``protocol.<name>.allow`` (which
      the repository can set, and which beats ``protocol.allow``);
      ``-c protocol.allow=never`` as well. That also closes every key read
      only by a transport: ``core.sshCommand``, ``core.gitProxy``,
      ``core.askPass``, ``credential.helper`` (also emptied),
      ``core.alternateRefsCommand``, ``remote.<name>.vcs`` helpers;
    * ``core.fsmonitor`` (``ls-files`` reads the index and runs it, also when
      an ``include.path`` file sets it): ``-c core.fsmonitor=false``;
    * hooks (``post-index-change`` on an index write, ``reference-transaction``):
      ``-c core.hooksPath=/dev/null``, and ``GIT_OPTIONAL_LOCKS=0`` so no
      read writes the index;
    * ``log.showSignature`` with ``gpg.program`` (``log`` on a signed commit):
      ``-c log.showSignature=false`` and ``--no-show-signature``;
    * ``diff.<name>.textconv`` and ``diff.external`` (a patch from ``log`` or
      ``show``; ``--raw --numstat`` reaches neither on git 2.43, and a blob
      ``show`` does not convert): ``--no-textconv --no-ext-diff`` on ``log``
      and ``show``, since the driver name is free;
    * pagers (``core.pager``, ``pager.<cmd>``; only on a terminal, and every
      caller captures output): ``--no-pager`` and ``-c core.pager=cat``;
    * a bare repository inside the analysed tree, found by discovery from a
      subdirectory, with config of its own: ``-c safe.bareRepository=explicit``;
    * the git binary itself: resolved here over the absolute ``PATH``
      entries outside the directory git is asked about (a relative entry
      such as ``.`` or ``bin`` would find the repository's ``./git``), and
      the child's ``PATH`` is the same;
    * a version-manager shim for git (asdf and its kind pick the real
      program from a ``.tool-versions`` they look for from their working
      directory upward, and the repository can ship one naming
      ``path:/proc/self/cwd/evil``): git is started in the filesystem root
      (``tool_path.neutral_directory``) and pointed at the repository with
      ``-C``, so a shim reads only ``/`` and the user's own global file.
      COST, accepted: a git chosen per project by a version manager (a
      version pinned only in the project's ``.tool-versions``, none set
      globally) is not used, since that pin is the repository's text
      choosing the program; the shim then refuses every call. That is said,
      not read as "no repository": discovery prints that ignore rules were
      not applied and git's reason (``discovery.vcs_unanswered``), and
      ``jank`` prints git's error. Set a global version or put a real git on
      ``PATH``;
    * git's stdin (``include.path = /dev/stdin`` in the shipped config made
      every git read hypergumbo's stdin to end of file): ``DEVNULL`` unless
      the caller hands git ``input``.

    THE ENVIRONMENT. Dropped: the variables that point git at another
    repository, work tree, index or object store (``GIT_DIR``,
    ``GIT_WORK_TREE``, ``GIT_INDEX_FILE``, ``GIT_OBJECT_DIRECTORY``,
    ``GIT_COMMON_DIR``, ``GIT_ALTERNATE_OBJECT_DIRECTORIES``,
    ``GIT_NAMESPACE``, ``GIT_SHALLOW_FILE``, ``GIT_ATTR_SOURCE``,
    ``GIT_QUARANTINE_PATH``: an ambient hook environment must not aim the
    query at another repository); the ones that inject configuration with
    command-line precedence (``GIT_CONFIG``, ``GIT_CONFIG_PARAMETERS``,
    ``GIT_CONFIG_COUNT`` / ``_KEY_<n>`` / ``_VALUE_<n>``); the ones that name a
    program (``GIT_EXTERNAL_DIFF``, ``GIT_SSH``, ``GIT_SSH_COMMAND``,
    ``GIT_SSH_VARIANT``, ``GIT_ASKPASS``, ``GIT_PROXY_COMMAND``,
    ``GIT_EDITOR``, ``GIT_SEQUENCE_EDITOR``, ``GIT_PAGER``, ``GIT_EXEC_PATH``,
    ``GIT_TEMPLATE_DIR``: none of these commands should start one, so a value
    is unused or a hole); and ``GIT_PROTOCOL`` / ``GIT_PROTOCOL_FROM_USER``.
    Set: ``GIT_NO_LAZY_FETCH=1``, ``GIT_ALLOW_PROTOCOL=`` (empty),
    ``GIT_TERMINAL_PROMPT=0``, ``GIT_OPTIONAL_LOCKS=0``. Kept, as the user's
    own: ``GIT_CONFIG_GLOBAL`` / ``GIT_CONFIG_SYSTEM`` / ``GIT_CONFIG_NOSYSTEM``
    (their config files; the overrides above beat them too),
    ``GIT_CEILING_DIRECTORIES``, ``GIT_DISCOVERY_ACROSS_FILESYSTEM``, the
    ``GIT_TRACE*`` family, the pathspec switches, and everything not named
    ``GIT_*``.

    NOT CLOSED HERE. ``safe.directory`` is the user's (git refuses a tree
    another user owns, and these commands then fail). ``core.worktree`` in
    the shipped config can point the work tree elsewhere: it changes an
    answer, it starts nothing. A ``PATH`` entry that is absolute and inside
    the repository the run analyses is left out whatever directory git is
    asked about (``tool_path.set_analysis_root``: discovery asks about
    ``web`` when it checks ``web/dist``); that root is the repository holding
    the directory the command names (``tool_path.enclosing_repository``), so
    an entry elsewhere in the same work tree is left out too, except in the
    limits ``tool_path``'s docstring states (a superproject above a named
    submodule or a subdirectory holding any entry named ``.git``, a bare
    repository, a repository at or above the home directory). Every
    other key in the shipped config reaches none of the listed commands on
    the sweep's reading of git's documentation; a new git that wires a new
    program-starting key into one of them would need a new row.
    """
    _safety_zone_barrier()
    named = bool(kwargs.pop("named_by_user", False))
    argv, kwargs["env"] = _git_launch(argv, kwargs.get("cwd"), kwargs.get("env"), named=named)
    kwargs["cwd"] = neutral_directory()
    # ``input=None`` is no input (``discovery._repo_git`` always passes the
    # keyword): git's stdin is then closed, never hypergumbo's.
    if kwargs.get("input") is None and "stdin" not in kwargs:
        kwargs.pop("input", None)
        kwargs["stdin"] = subprocess.DEVNULL
    return subprocess.run(argv, **kwargs)  # noqa: S603  # nosec B603


def repo_inspect_scan(argv: list[str], **kwargs: Any) -> "subprocess.CompletedProcess[Any]":
    """Run a read-only scanner over repository content.

    SAFETY ZONE: ``repo_inspection``. Today this is the ``gitleaks`` secret
    scan, which reads source content on stdin and reports findings on stdout.
    It is the widest-reading member of the zone -- it sees every byte handed to
    it -- and the one whose disclosure matters most to a user deciding whether
    to run hypergumbo on a private repository. The caller picks the program:
    ``gitleaks.get_gitleaks_path`` resolves it outside the analysed
    repository (``tool_path.resolve_outside``) and the scan runs in an empty
    scratch directory, so the repository supplies neither the scanner nor
    its configuration.
    """
    _safety_zone_barrier()
    return subprocess.run(argv, **kwargs)  # noqa: S603  # nosec B603


def repo_inspect_probe(argv: list[str], **kwargs: Any) -> "subprocess.CompletedProcess[Any]":
    """Ask an external tool whether it is installed and what version it is.

    SAFETY ZONE: ``repo_inspection``. Reads nothing -- not the repository, not
    the environment. The narrowest member of the zone.

    WHAT RUNS IS THE CALLER'S RESOLUTION. This wrapper launches ``argv[0]``
    with whatever working directory and environment it is handed; from a
    directory inside the analysed repository a relative ``PATH`` entry or a
    version-manager shim (the rustup proxy reading ``rust-toolchain.toml``)
    can make that a program of the repository's. Every probe a run makes
    therefore comes through :mod:`hypergumbo_core.tool_probe`: the binary is
    resolved over the ``PATH`` entries that are absolute and outside the
    repository root (an answer inside it is refused), and ``--version`` runs
    from the filesystem root with that ``PATH``. rust-analyzer,
    scip-python and scip-java go through ``tool_probe.unavailable_reason``;
    scip-typescript, which also checks ``node``, and scip-go, which also
    asks for ``go``, call its ``version_answer``. Every caller that analyses a repository passes its
    root; the ones that name none (``install-* --check``, ``add-extras``'
    status table) have no repository to keep out; the run's declared root
    (``tool_path.set_analysis_root``) is kept out as well: the repository
    holding the directory the command names
    (``tool_path.enclosing_repository``), declared by ``cli._main`` before
    anything of the run can start a program, so analysing a subdirectory
    keeps out a ``PATH`` entry elsewhere in the same repository for every
    probe, the ``--backend`` binary check included (it is handed the
    declared root). NOT CLOSED: the limits ``tool_path``'s docstring states
    (a superproject above a named submodule or a subdirectory holding any
    entry named ``.git``, the rest of a bare repository, a repository at or
    above the home directory) are outside; a shim still reads a version
    file at ``/`` and the user's own global one.

    THE DISTINCTION THIS PRESERVES IS THE MOST IMPORTANT ONE IN THE ZONE.
    rust-analyzer executes the analysed project's ``build.rs`` and proc macros
    when it INDEXES; that is the single most dangerous capability reachable
    from this tree. A run with no yes for it (flag, variable, grant or the
    answer at ``backend_consent``'s question) probes ``--version`` and never
    asks it to index, so no code from the analysed repository is executed.
    ``test_repo_inspection_zone.py::TestTheProbeDoesNotIndex`` pins that, and
    if it goes red the disclosure in SECURITY.md is wrong.
    """
    _safety_zone_barrier()
    return subprocess.run(argv, **kwargs)  # noqa: S603  # nosec B603


def backend_index_scip_python(argv: list[str], **kwargs: Any) -> "subprocess.CompletedProcess[Any]":
    """Run ``scip-python index`` over the analysed repository.

    SAFETY ZONE: ``analyser_backend``. Reached whenever scip-python is
    installed: it is on by default, and off with ``--backend tree-sitter``,
    ``HYPERGUMBO_SCIP_PYTHON=0``, or ``[backends] scip_python = false`` in the
    user's config.toml. The analysed repository's own ``.hypergumbo.toml`` may
    not carry the key (ADR-0045 ruling 3; the registration declares
    ``starts_programs_in_project``). Static inference: it reads every Python
    file and runs none of the project's code, so a run does not ask first.
    It does launch programs of its own. Run without ``--environment``, which
    hypergumbo does not pass, scip-python 0.6.6 changes into the project
    directory and runs ``pip3`` (else ``pip``) ``list --format=json``, then
    ``python3`` (else ``python``) on a package-metadata script it writes under
    the system temp directory and removes, falling back to ``pip show -f``.
    scip-python itself is the caller's resolution outside the repository
    (``tool_path``), and the child's ``PATH`` holds no relative entry and no
    entry inside the repository, so pip and python are not found there
    through ``PATH`` -- except the ``bin`` of a virtual environment the user
    activated (``VIRTUAL_ENV`` set, its ``bin`` on the caller's ``PATH``),
    which is kept in front even inside the repository: without the project's
    installed packages the index types about half the calls, and activating
    that environment is already the user's decision to run its programs
    (``hypergumbo_lang_scip_python.invoke.index_environment``). They run with the project as working
    directory, where a version manager's shim (asdf, mise and the like) picks
    its program from the project's own version file. So which python that is
    gets settled first, from a neutral directory, and scip-python finds
    starters for that one ahead of everything else on its ``PATH``
    (``hypergumbo_lang_scip_python.invoke.settle_python``).
    It writes its index into a ``tmp_artifact`` scratch directory.

    The launch always carries ``PIP_DISABLE_PIP_VERSION_CHECK=1``, over any
    value the user set. pip without the exemption that spares ``list`` its
    weekly upgrade check (upstream 24.0; 26.2.2 has it) connects to the
    package index during ``pip3 list``, and ``runtime-cli-no-network`` says
    analysis makes no network request.
    """
    _safety_zone_barrier()
    env = kwargs.pop("env", None)
    env = dict(os.environ if env is None else env)
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    return subprocess.run(argv, env=env, **kwargs)  # noqa: S603  # nosec B603


def backend_index_scip_typescript(argv: list[str], **kwargs: Any) -> "subprocess.CompletedProcess[Any]":
    """Run ``scip-typescript index`` over the analysed repository.

    SAFETY ZONE: ``analyser_backend``. Reached whenever the scip-typescript
    binary is installed and the backend is not turned off: it is ON BY
    DEFAULT (``backend_selection.SCIP_TYPESCRIPT_DEFAULT``), and
    ``--backend tree-sitter``, ``HYPERGUMBO_SCIP_TYPESCRIPT=0`` or
    ``[backends] scip_typescript = false`` in the user's config.toml OR the
    analysed repo's own ``.hypergumbo.toml`` turns it off, so a repository
    can turn this launch on or off for itself. Static inference: the
    TypeScript compiler reads the project's ``tsconfig.json`` files and every
    TypeScript and JavaScript file they or hypergumbo's own scratch project
    name, and runs none of the project's code, which is why a preference
    opt-in is ADR-0045-consistent.

    As hypergumbo invokes it, scip-typescript 0.4.0 launches no program and
    writes one file, its index, into a ``tmp_artifact`` scratch directory.
    The process's working directory is the analysed repository's root, where
    the compiler looks for ``node_modules/@types``; it writes nothing there.
    Four of its flags would change that and are never passed:
    ``--yarn-workspaces`` (and its deprecated alias
    ``--yarn-berry-workspaces``) and ``--pnpm-workspaces`` run ``yarn`` and
    ``pnpm`` in the project, and ``--infer-tsconfig`` writes a
    ``tsconfig.json`` into the project directory. The program launched, and
    the ``node`` it runs, are the caller's resolution outside the repository
    (``tool_path``), and the child's ``PATH`` holds no entry inside it.
    """
    _safety_zone_barrier()
    return subprocess.run(argv, **kwargs)  # noqa: S603  # nosec B603


def backend_index_scip_go(argv: list[str], **kwargs: Any) -> "subprocess.CompletedProcess[Any]":
    """Run ``scip-go`` over one Go module of the analysed repository.

    SAFETY ZONE: ``analyser_backend``. Reached whenever the scip-go backend
    runs: it is ON BY DEFAULT once installed
    (``backend_selection.SCIP_GO_DEFAULT``), and ``--backend tree-sitter``,
    ``HYPERGUMBO_SCIP_GO=0`` or ``[backends] scip_go = false`` in the user's
    config.toml turns it off. The analysed repository's own
    ``.hypergumbo.toml`` may not carry the key (ADR-0045 ruling 3; the
    registration declares ``starts_programs_in_project``). Static inference:
    the Go type checker reads the module's Go files and runs none of the
    project's code, so a run does not ask first.

    It does launch a program of its own: scip-go starts ``go list`` with the
    module as its directory, to learn which packages the module has. What
    that ``go`` may do is set by the environment the caller hands over
    (``hypergumbo_lang_scip_go.invoke.GO_SETTINGS``): ``GOPROXY=off``,
    ``GOSUMDB=off``, ``GONOPROXY=none``, ``GOVCS=*:off``, ``GOTOOLCHAIN=local``,
    ``CGO_ENABLED=0``, ``GOFLAGS=-buildvcs=false``, ``GOWORK=off`` and a build
    cache under hypergumbo's own cache folder. So no module and no toolchain is
    downloaded, no C compiler and no version-control program is started in
    the repository, and nothing is written into the repository. This wrapper
    launches what it is given and adds none of them itself.

    scip-go and the ``go`` it runs are the caller's resolution outside the
    repository (``tool_path``), and the child's ``PATH`` holds no entry
    inside it.
    """
    _safety_zone_barrier()
    return subprocess.run(argv, **kwargs)  # noqa: S603  # nosec B603


def backend_index_scip_java(argv: list[str], **kwargs: Any) -> "subprocess.CompletedProcess[Any]":
    """Run ``scip-java index`` over the analysed repository.

    SAFETY ZONE: ``analyser_backend``. Like rust-analyzer's, THIS LAUNCH
    EXECUTES THE ANALYSED REPOSITORY'S CODE: scip-java runs the project's own
    Maven or Gradle build with a compiler plugin attached, and the build runs
    the repository's build scripts (``build.gradle(.kts)``,
    ``settings.gradle(.kts)``), the plugins its ``pom.xml`` binds, and the
    build tool its wrapper names (``gradlew`` / ``mvnw`` download and run a
    distribution). The build tool downloads the dependencies and plugins the
    build declares: that network access is the build's, made by the build
    tool's own process, not by hypergumbo. It is reached only when the
    scip-java backend is selected -- ``--backend scip-java``,
    ``HYPERGUMBO_SCIP_JAVA=1``, a ``trust-backend scip-java`` grant, or a yes
    at ``backend_consent``'s question (ADR-0045); never by a config file.

    The build writes where a build writes: ``target/`` or ``build/`` in the
    repository (cleaned first: the default goals begin with ``clean``), and
    the build tool's caches (``~/.m2``, ``~/.gradle``). scip-java's own
    output, the index and its semanticdb directory, goes into a
    ``tmp_artifact`` scratch directory.

    The same wrapper runs ``scip-java aggregate`` over that scratch
    directory when a failed build left per-file shards but no index; it
    reads the shards and writes the index, and runs no build.

    The launcher is the caller's resolution outside the repository
    (``tool_path``), and the build's ``PATH`` holds no entry inside it; a
    wrapper the build names (``gradlew``, ``mvnw``) is the grant's.
    """
    _safety_zone_barrier()
    return subprocess.run(argv, **kwargs)  # noqa: S603  # nosec B603


def backend_index_rust_analyzer(argv: list[str], **kwargs: Any) -> "subprocess.CompletedProcess[Any]":
    """Run ``rust-analyzer scip`` over the analysed workspace.

    SAFETY ZONE: ``analyser_backend``. THE MOST DANGEROUS LAUNCH IN THIS TREE:
    indexing EXECUTES the analysed project's ``build.rs`` and proc macros. It
    is reached only when the rust-analyzer backend is selected -- by
    ``--backend rust-analyzer``, by ``HYPERGUMBO_RUST_ANALYZER=1``, by a
    ``trust-backend`` grant, or by a yes at ``backend_consent``'s question
    (ADR-0045); those are ALTERNATIVES, so the flag or the variable alone
    launches it. A run with none of these only probes ``--version`` through
    :func:`repo_inspect_probe`. The program
    launched is the caller's resolution outside the workspace (``tool_path``),
    and the child's ``PATH`` holds no entry inside it; what cargo runs from
    there is the grant's.
    """
    _safety_zone_barrier()
    return subprocess.run(argv, **kwargs)  # noqa: S603  # nosec B603


def user_state_write(path: Path, content: str, *, private: bool) -> None:
    """Write a per-user decision under ``$XDG_STATE_HOME/hypergumbo/``.

    SAFETY ZONE: ``user_state``. The trust store (ADR-0045), the in-repo
    catalogue grants (ADR-0061 ruling 4) and the repo-tier offer's answer
    (ADR-0047 ruling 9). Creates the parent directory. ``private`` is the
    caller's statement, not a default: a trust grant is ``0o600`` because which
    repositories someone agreed to execute is theirs, while the offer's answer
    is a display preference and deliberately is not.

    A private file is ``0o600`` BEFORE its content lands: ``touch`` creates a new
    one at that mode and ``chmod`` narrows one an older version left wider, so
    the grant is never readable at the umask's mode, not even between two lines.
    """
    _safety_zone_barrier()
    path.parent.mkdir(parents=True, exist_ok=True)
    if private:
        path.touch(mode=0o600)
        path.chmod(0o600)
    path.write_text(content, encoding="utf-8")


def user_state_update(path: Path, change: Callable[[str], str], *, patience_s: float = 2.0) -> None:
    """Replace a file under ``$XDG_STATE_HOME/hypergumbo/`` by ``change`` of its text.

    SAFETY ZONE: ``user_state``. For a file several processes write
    (``memory_reservations``): one at a time, under a lock on ``<path>.lock``,
    and whole, so a reader never meets half of one. ``change`` is given ``""``
    for a file that is not there; what it raises is passed on and the file
    stays as it was. ``0o600``, since it names what the user analyses.

    Raises ``TimeoutError`` when the lock is not free within ``patience_s``,
    and ``ImportError`` where there is no ``fcntl``.
    """
    import fcntl

    _safety_zone_barrier()
    path.parent.mkdir(parents=True, exist_ok=True)
    give_up = time.monotonic() + patience_s
    with open(os.open(f"{path}.lock", os.O_RDWR | os.O_CREAT, 0o600), "w") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > give_up:
                    raise TimeoutError(f"{path} is in use") from None
                time.sleep(0.02)
        changed = change(path.read_text(encoding="utf-8") if path.exists() else "")
        scratch = path.with_name(f"{path.name}.tmp")
        scratch.touch(mode=0o600)
        scratch.write_text(changed, encoding="utf-8")
        os.replace(scratch, path)


def user_config_mkdir(path: Path, *, mode: int = 0o777) -> None:
    """Create a directory of the user's catalogue home, parents included.

    SAFETY ZONE: ``user_config``. Written by the commands that manage the
    catalogue home, ``init-catalogs`` and the ``social`` ones that keep a list
    or install an overlay (ADR-0047 ruling 4: never during analysis). Not
    zone-enforced, because ``--home`` lets the user name any directory.
    ``mode`` is ``Path.mkdir``'s: it applies to ``path`` alone, and only when
    this call creates it; the umask narrows it.
    """
    _safety_zone_barrier()
    path.mkdir(mode=mode, parents=True, exist_ok=True)


def user_config_write(path: Path, content: str) -> None:
    """Write a file into the user's catalogue home. SAFETY ZONE: ``user_config``."""
    _safety_zone_barrier()
    path.write_text(content, encoding="utf-8")


def user_config_publish(path: Path, content: str) -> None:
    """Replace a file of the user's catalogue home whole.

    SAFETY ZONE: ``user_config``. Used for the lists the user keeps with
    ``social follow``, ``relays add`` and the like: a write that dies part-way
    leaves the old list, not half of one. The text goes to the sibling with
    the suffix ``.tmp``, which is then moved over ``path``. That name is fixed,
    unlike :func:`_scratch_sibling`'s, so two writers of one file at one
    moment share it. A symlink at ``path`` is replaced, not followed.
    """
    _safety_zone_barrier()
    scratch = path.with_suffix(".tmp")
    scratch.write_text(content, encoding="utf-8")
    os.replace(scratch, path)


def user_config_create_private(path: Path, content: str) -> None:
    """Create a file only its owner can read, in the user's catalogue home.

    SAFETY ZONE: ``user_config``. The signing key ``social init`` makes. One
    ``os.open`` both creates the file and sets ``0o600``, so it never exists
    with wider permissions. ``O_EXCL`` raises ``FileExistsError`` when anything
    is at ``path`` already, a dangling symlink included: a key is never
    replaced, and never written through a link.
    """
    _safety_zone_barrier()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)


def user_config_unlink(path: Path, zone_root: Path) -> None:
    """Delete one file from the user's catalogue home.

    SAFETY ZONE: ``user_config``. Used by ``social pull`` to remove an overlay
    it installed whose author is no longer followed.

    ENFORCED, by name (:func:`_require_within_zone_by_name`): ``path`` must be
    spelled below ``zone_root``, the catalogue home the caller is working in.
    A channel directory the user linked in from elsewhere still works, and a
    ``path`` that is itself a symlink loses the link, not its target.
    """
    _safety_zone_barrier()
    _require_within_zone_by_name(path, zone_root, "user_config")
    path.unlink()


def developer_checkout_write(path: Path, content: str) -> None:
    """Write an example file under ``~/hypergumbo/.hypergumbo-examples/``.

    SAFETY ZONE: ``developer_checkout``. Reached only on a "y" to the
    repo-tier offer, made only on a TTY, once, and never while the analysed
    path overlaps the checkout. Creates the parent directory. The caller
    asserts containment (``write_repo_tier_examples``).
    """
    _safety_zone_barrier()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def worker_pipe_write(fd: int, data: bytes | memoryview) -> int:
    """Write ``data`` to the pipe a forked worker reports its result on.

    SAFETY ZONE: ``worker_pipe``. ``forked_workers`` and ``parallel_parity``
    make a pipe, fork, and the child writes its pickled result to the write
    end; the bytes go to this process's parent, never to a file. Zone-
    enforced: ``fd`` must be a pipe (``S_ISFIFO``), so a descriptor of a
    file, socket or device raises :class:`SafetyZoneViolation` and nothing
    is written. Returns what ``os.write`` returns.
    """
    _safety_zone_barrier()
    if not stat.S_ISFIFO(os.fstat(fd).st_mode):
        raise SafetyZoneViolation(f"worker_pipe_write: descriptor {fd} is not a pipe")
    return os.write(fd, data)
