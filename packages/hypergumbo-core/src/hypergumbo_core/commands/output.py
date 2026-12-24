# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the commands share when they report their result.

The schema envelope of the JSON views, the closing summary of written
artifacts, writing a file the user named, and the display forms of a symbol's
name and path.
"""
import argparse
import sys
from pathlib import Path
from typing import Any, Dict, Mapping

from ..safety_zones import user_out_mkdir, user_out_write


def _write_out_file(path: Path, text: str) -> None:
    """Write ``text`` at a path the user named with ``--out``, creating its
    folder when it is not there.

    Every command that writes a user-named file creates the folder first:
    the flag means "put it there", and a missing folder is not the user's
    mistake to be told about (it used to be an "internal error", exit 70, on
    the commands that skipped the step). A command with one text to write
    goes through here; ``test_cli_out_creates_its_folder`` checks that every
    function calling a ``user_out`` writer creates the folder.
    """
    user_out_mkdir(path.parent, parents=True, exist_ok=True)
    user_out_write(path, text)


def _print_output_summary(
    command: str,
    artifacts: list[Path] | None = None,
    stdout_output: bool = False,
    file: Any = None,
    embeddings_dir: Path | None = None,
    cached_artifacts: set[Path] | None = None,
) -> None:
    """Print consistent output summary at end of command execution.

    Always prints as the last thing, even if no artifacts generated.

    Args:
        command: The hypergumbo subcommand name (e.g., "sketch", "survey")
        artifacts: List of generated file paths (None or empty for stdout-only)
        stdout_output: If True, indicate output went to stdout
        file: Output file (default: sys.stdout). Use sys.stderr for JSON output
            modes to avoid breaking JSON parsing.
        embeddings_dir: If provided, show where embeddings are cached.
        cached_artifacts: Set of artifact paths that were pre-existing (not freshly
            generated). These will be marked with "[cached]" in the output.
    """
    if file is None:
        file = sys.stdout

    cached_set = cached_artifacts or set()
    generated_count = 0
    cached_count = 0

    seen: set[Path] = set()
    deduped: list[Path] = []
    if artifacts:
        for artifact_path in artifacts:
            resolved = artifact_path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            deduped.append(artifact_path)
            if artifact_path in cached_set:
                cached_count += 1
            else:
                generated_count += 1

    # Build summary line
    parts = []
    if generated_count > 0:
        parts.append(f"Generated {generated_count} artifact(s)")
    if cached_count > 0:
        parts.append(f"Using {cached_count} cached")
    if not parts:
        parts.append("Generated 0 artifact(s)")

    print(f"\n[hypergumbo {command}] {', '.join(parts)}", file=file)

    for artifact_path in deduped:
        prefix = "[cached] " if artifact_path in cached_set else ""
        print(f"  {prefix}{artifact_path.resolve()}", file=file)
    if stdout_output:
        print("  Output: stdout", file=file)
    if embeddings_dir:  # pragma: no cover - only when embeddings available
        print(f"  Embeddings cached: {embeddings_dir.resolve()}", file=file)


def _format_symbol_display_name(node: Dict[str, Any] | None, fallback_id: str = "") -> str:
    """Format a symbol for display, handling file-level symbols gracefully.

    File-level symbols (kind="file") represent module-level code (imports,
    top-level statements). Instead of showing the raw symbol ID like
    "python:/path/to/file.py:1-1:file:file", we show "<module level>".

    Args:
        node: The symbol node dict, or None if not found.
        fallback_id: The raw symbol ID to use as fallback.

    Returns:
        A human-readable display name for the symbol.
    """
    if node is None:
        # Node not found - check if fallback_id looks like a file-level symbol
        # Format: {lang}:{path}:{start}-{end}:{name}:{kind}
        if fallback_id.endswith(":file:file"):
            return "<module level>"
        return fallback_id

    kind = node.get("kind", "")
    name = node.get("name", "")

    # File-level symbols have kind="file" and name="file"
    if kind == "file" and name == "file":
        return "<module level>"

    # Normal symbol - use the name, falling back to ID if empty
    return name if name else fallback_id


def _extract_path_from_symbol_id(symbol_id: str) -> str:
    """Extract the file path from a symbol ID.

    Symbol ID format: {lang}:{path}:{start}-{end}:{name}:{kind}
    Example: python:/home/user/project/src/main.py:1-10:foo:function

    Args:
        symbol_id: The full symbol ID string.

    Returns:
        The file path extracted from the ID, or empty string if parsing fails.
    """
    if not symbol_id:
        return ""

    # Split on first colon to separate language from rest
    parts = symbol_id.split(":", 1)
    if len(parts) < 2:
        return ""

    rest = parts[1]  # Everything after "lang:"

    # The path ends before the line range (e.g., ":1-10:")
    # Find the pattern ":digits-digits:" from the end
    import re
    match = re.search(r":(\d+-\d+):[^:]+:[^:]+$", rest)
    if match:
        # Everything before the match is the path
        return rest[: match.start()]

    return ""


def _sanitize_filename_part(s: str, max_len: int = 50) -> str:
    """Sanitize a string for use in a filename.

    Replaces unsafe characters and truncates to max_len.
    """
    import re
    # Replace non-alphanumeric (except dash, underscore, dot) with underscore
    safe = re.sub(r"[^a-zA-Z0-9_.-]", "_", s)
    # Collapse multiple underscores
    safe = re.sub(r"_+", "_", safe)
    # Strip leading/trailing underscores
    safe = safe.strip("_")
    return safe[:max_len] if safe else "unnamed"


def add_schema_envelope(
    payload: Mapping[str, Any], *, view: str, schema_version: str
) -> dict[str, Any]:
    """Wrap a read-view JSON payload in the canonical top-level envelope.

    The single source of the CLI read-view wire shape (WI-gogif / cli-output
    F1). Per spec Appendix C ("Schema compatibility contract") the envelope is
    ``schema_version`` + ``view`` with the payload **spread at top level** — NOT
    nested under a ``data`` key. ``schema_version`` is per-view (each read view
    carries its own: a substrate echo, a wire constant, or a placeholder), so
    the caller passes the value that view emits; this helper does not unify them
    (that is a separate, breaking version-policy change — WI-bobog). Key order
    is ``schema_version``, ``view``, then payload keys.

    (The ``io-boundaries`` view is deliberately NOT wrapped here: its frozen
    wire contract omits ``view`` and carries its own ``IO_BOUNDARIES_SCHEMA_VERSION``.)
    """
    return {"schema_version": schema_version, "view": view, **payload}


def _read_view_wants_json(args: argparse.Namespace) -> bool:
    """True when a read subcommand should emit JSON rather than text.

    Unifies the two flag spellings a JSON-capable read view may carry
    (WI-kitud): the canonical ``--format json`` shared with the other read
    views (``cache-status`` / ``catalog`` / ``config`` / ``dead-code-maybe`` /
    ``repeat-finder`` / ``routes`` / ``test-coverage`` and more) and the
    ``--json`` boolean, a back-compat
    alias on ``io-boundaries`` / ``verify-claims``.
    Either selects JSON; ``--json`` wins when both are present. ``getattr`` defaults keep this safe for the many in-process
    tests that build a bare ``FakeArgs`` without a ``format`` attribute.
    """
    return (
        getattr(args, "format", "text") == "json"
        or getattr(args, "json_output", False)
    )
