# SPDX-License-Identifier: AGPL-3.0-or-later
"""How ``hypergumbo --help`` is laid out.

Subcommands are listed in groups: ``_set_subparser_group`` tags each subparser,
``GroupedSubcommandHelpFormatter`` renders the groups with a dashed line between
them, and ``print_all_help`` (``--help --all``) prints every subcommand's help in
the same order, under group headings. ``_HypergumboParser`` is the parser class
the whole command line is built from; it lets a broken pipe out of a help write.
"""
import argparse
import sys
from typing import Any, Dict, List


# =============================================================================
# Custom Help Formatter for Grouped Subcommands
# =============================================================================


class GroupedSubcommandHelpFormatter(argparse.RawDescriptionHelpFormatter):
    """Help formatter that groups subcommands with visual separators.

    Subcommands can be assigned to groups by setting a 'group' attribute on the
    subparser's _ChoicesPseudoAction. Groups are displayed in order by their
    'group_order' attribute, with a visual separator between groups.

    Example:
        sub = parser.add_subparsers()
        p = sub.add_parser('sketch', help='...')
        _set_subparser_group(sub, 'sketch', 'core', 0)
    """

    def _format_action(self, action: argparse.Action) -> str:
        """Format an action, with special handling for subparsers."""
        # Only customize subparser actions
        if not isinstance(action, argparse._SubParsersAction):
            return super()._format_action(action)

        # Get all subactions (the individual subcommands)
        subactions = list(action._get_subactions())

        # Group subactions by their 'group' attribute
        groups: Dict[str, Dict[str, Any]] = {}
        for subaction in subactions:
            group_name = getattr(subaction, "group", "default")
            group_order = getattr(subaction, "group_order", 999)
            suborder = getattr(subaction, "suborder", 0)
            if group_name not in groups:
                groups[group_name] = {"order": group_order, "actions": []}
            groups[group_name]["actions"].append((suborder, subaction))

        # Sort actions within each group by suborder
        for info in groups.values():
            info["actions"].sort(key=lambda x: x[0])
            info["actions"] = [action for _, action in info["actions"]]

        # Sort groups by (order, name)
        sorted_groups = sorted(groups.items(), key=lambda x: (x[1]["order"], x[0]))

        # Build the formatted output
        parts = []

        # Calculate max width for alignment
        max_length = 0
        for _, info in sorted_groups:
            for subaction in info["actions"]:
                invocation = self._format_action_invocation(subaction)
                max_length = max(max_length, len(invocation))

        # Add some padding
        action_width = max_length + 2

        for idx, (_, info) in enumerate(sorted_groups):
            # Add separator between groups (not before first group)
            if idx > 0:
                separator = " " * self._current_indent
                separator += "-" * action_width
                separator += "  "
                separator += "-" * 26
                parts.append(separator + "\n")

            # Format each subaction in this group
            for subaction in info["actions"]:
                parts.append(self._format_subaction(subaction, action_width))

        return "".join(parts)

    def _format_subaction(self, action: argparse.Action, action_width: int) -> str:
        """Format a single subcommand action."""
        # Get the command name
        invocation = self._format_action_invocation(action)

        # Get help text
        help_text = action.help or ""

        # Build the line with proper indentation and alignment
        indent = " " * self._current_indent
        # Pad invocation to action_width for alignment
        padded_invocation = invocation.ljust(action_width)

        return f"{indent}{padded_invocation}{help_text}\n"


#: The heading ``--help --all`` prints over each group of subcommands. A
#: subcommand's group must be one of these keys (test_cli_docs_prose_gate).
HELP_GROUP_LABELS = {
    "core": "CORE ANALYSIS COMMANDS",
    "extras": "INSTALLATION & MAINTENANCE COMMANDS",
    "trust": "TRUST, CACHE & CATALOGUE COMMANDS",
}


def _set_subparser_group(
    subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]",
    name: str,
    group: str,
    group_order: int,
    suborder: int = 0,
) -> None:
    """Set the group for a subparser by name.

    Args:
        subparsers: The _SubParsersAction from add_subparsers()
        name: The name of the subparser (e.g., 'sketch')
        group: The group name (e.g., 'core', 'extras')
        group_order: Sort order for the group (lower = earlier)
        suborder: Sort order within the group (lower = earlier, default 0)
    """
    # Find the _ChoicesPseudoAction for this subparser
    for choice_action in subparsers._choices_actions:
        if choice_action.dest == name:
            # argparse's _ChoicesPseudoAction has no group/group_order/suborder
            # attributes; we stash them here and read them back in
            # _get_subparsers_by_group. The typeshed Action stub does not model
            # these dynamic attributes, so the attr-defined is a stub gap.
            choice_action.group = group  # type: ignore[attr-defined]
            choice_action.group_order = group_order  # type: ignore[attr-defined]
            choice_action.suborder = suborder  # type: ignore[attr-defined]
            return
    # If we get here, the subparser wasn't found (shouldn't happen)
    raise ValueError(f"Subparser '{name}' not found")  # pragma: no cover


def _get_subparsers_by_group(
    subparsers_action: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> List[tuple[str, argparse.ArgumentParser, str, bool]]:
    """Get subparser names ordered by group.

    Returns:
        List of (name, subparser, group, is_new_group) tuples ordered by
        (group_order, suborder) within each group.
    """
    # Build list with group info
    items = []
    for choice_action in subparsers_action._choices_actions:
        name = choice_action.dest
        group = getattr(choice_action, "group", "default")
        order = getattr(choice_action, "group_order", 999)
        suborder = getattr(choice_action, "suborder", 0)
        subparser = subparsers_action.choices.get(name)
        if subparser:
            items.append((order, group, suborder, name, subparser))

    # Sort by (group_order, group, suborder)
    items.sort(key=lambda x: (x[0], x[1], x[2]))

    # Return just (name, subparser) pairs with group info for separators
    result = []
    prev_group = None
    for _order, group, _suborder, name, subparser in items:
        result.append((name, subparser, group, group != prev_group))
        prev_group = group

    return result


def _verify_claims_boundary_vocabulary_help() -> str:
    """The ``boundary:`` vocabulary block of ``verify-claims --help``, DERIVED.

    ONE CLOSED SET, ONE HOME (WI-jizil). The help tells a claim author which
    ``constraint.boundary`` values are legal and promises that any other value
    fails with exit 2. ``load_claims`` keeps that promise against
    ``KNOWN_IO_BOUNDARIES``, which is ``all_io_boundary_names()`` over the
    io-boundary registry (ADR-0050). A hand-written copy of the same set in the
    help would drift by default: an author adding a boundary edits the
    registry and has no reason to suspect prose in cli_parser.py restates it, so the
    validator would accept a value the help does not list (INV-dadu).

    Built from the registry when the parser is constructed, so the help and the
    validator cannot name different sets. Sorted, the order the validator's
    "unknown boundary" error prints. Only the enumeration is derived; the
    meaning of each value lives with the registry, and the help points at
    ``--show boundaries``, which prints the registry's own descriptions, and
    not at ``docs/concept-axes.md``: a ``pip install`` carries no ``docs/``.
    """
    import textwrap

    from .io_boundary_types import all_io_boundary_names

    names = textwrap.fill(
        ", ".join(sorted(all_io_boundary_names())),
        width=78,
        initial_indent="  ",
        subsequent_indent="  ",
        break_on_hyphens=False,
        break_long_words=False,
    )
    return (
        "Boundary values -- `boundary:` must be one of:\n"
        f"{names}\n"
        "This list is generated from the io-boundary registry, the\n"
        "set the validator checks; `verify-claims --show boundaries` gives\n"
        "each value's meaning.\n"
    )


def print_all_help(parser: argparse.ArgumentParser) -> None:
    """Print help for main parser and all subcommands."""
    # Print main help
    parser.print_help()
    print("\n" + "=" * 78)
    print("DETAILED SUBCOMMAND HELP")
    print("=" * 78)

    # Get subparsers
    # pylint: disable=protected-access
    subparsers_action = None
    subparsers_group = parser._subparsers
    if subparsers_group is None:  # pragma: no cover - the top parser always has subparsers
        return
    for action in subparsers_group._actions:
        if isinstance(action, argparse._SubParsersAction):
            subparsers_action = action
            break

    if subparsers_action is None:
        return  # pragma: no cover

    group_labels = HELP_GROUP_LABELS

    # Print help for each subcommand, ordered by group
    for name, subparser, group, is_new_group in _get_subparsers_by_group(
        subparsers_action
    ):
        # Print group header when entering a new group
        if is_new_group:
            label = group_labels[group]
            print(f"\n{'=' * 78}")
            print(f"  {label}")
            print("=" * 78)

        print(f"\n{'─' * 78}")
        print(f"  hypergumbo {name}")
        print("─" * 78)
        subparser.print_help()


class _HypergumboParser(argparse.ArgumentParser):
    """An ArgumentParser whose help and usage writes let a broken pipe out.

    argparse writes help, usage and errors through ``_print_message``, which
    on Python 3.11+ swallows any ``OSError`` from the write. A text that
    fits the stream's buffer is still answered: the write lands in the
    buffer and ``main``'s flush meets the dead pipe. A text larger than the
    buffer (``hypergumbo --help`` past 8 KiB, every long subcommand help) is
    written through at once, the ``BrokenPipeError`` is swallowed, the
    buffer is left empty, and the run exited 0 into a pipe nobody read.
    Letting ``BrokenPipeError`` out sends every size to ``main``'s
    broken-pipe arm, as Python 3.10's argparse already did; any other write
    error is still swallowed as argparse intends. Subcommand parsers are
    built from the parent's class, so one override covers the whole CLI.
    """

    def _print_message(self, message: str, file: Any = None) -> None:
        if not message:
            return
        try:
            (file or sys.stderr).write(message)
        except BrokenPipeError:
            raise
        except (AttributeError, OSError):
            pass
