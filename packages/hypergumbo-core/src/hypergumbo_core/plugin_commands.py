# SPDX-License-Identifier: AGPL-3.0-or-later
"""Commands that optional packages add to ``hypergumbo``, found by entry point.

HOW IT WORKS. An installed package declares a command in the entry-point group
:data:`GROUP` (``[project.entry-points."hypergumbo.commands"]`` in its
``pyproject.toml``): the entry point's name is the command word and its value
is a callable taking the remaining arguments and returning an exit code.
``cli._main`` asks :func:`plugin_command` about ``argv[0]`` before it builds its
own parser; when a package claims the word, the whole command line after it is
that package's, and hypergumbo's own parser never sees it.

WHY BY ENTRY POINT, AND WHY BEFORE THE PARSER. Some commands must stay out of
core entirely. ``hypergumbo social`` talks to the onion router, and many of
the Party's security policies ban software that touches it, so core may not
import the package or depend on it. Discovery by entry point keeps that true:
core reads one group and calls what it finds, and installing core alone
installs none of it. Core may NAME such a command in a message, and does so
only when it is installed (:func:`vouch_hint`), which it learns from the
packages' metadata without loading anything. Dispatching before
``build_parser`` keeps an optional command's flags from colliding with the
root parser's (``--debug``, ``--backend``) or with the did-you-mean refusal
that treats an unknown first word as a typo.

A BUILT-IN COMMAND ALWAYS WINS. A package cannot take over ``sketch`` by
registering it: :func:`plugin_command` is given the built-in names and refuses
them, so installing an optional package can only ever add commands.
"""

from __future__ import annotations

from functools import lru_cache
from importlib.metadata import entry_points
from typing import Callable, Collection, FrozenSet, List, Optional, Sequence

__all__ = ["GROUP", "installed_commands", "plugin_command", "vouch_hint"]

#: The entry-point group optional packages register commands in.
GROUP = "hypergumbo.commands"

CommandHandler = Callable[[List[str]], int]


def plugin_command(
    argv: Sequence[str], builtin: Collection[str] = (),
) -> Optional[CommandHandler]:
    """The handler an installed package registered for ``argv[0]``, or ``None``.

    ``None`` when ``argv`` is empty, when its first word is a built-in command
    (``builtin``), or when no installed package claims the word. Only the
    matching entry point is loaded, so an unrelated broken plugin cannot break
    every hypergumbo command.
    """
    if not argv or argv[0] in builtin:
        return None
    for ep in entry_points(group=GROUP):
        if ep.name == argv[0]:
            handler: CommandHandler = ep.load()
            return handler
    return None


@lru_cache(maxsize=None)
def installed_commands() -> FrozenSet[str]:
    """The command words installed packages registered in :data:`GROUP`.

    Read from the packages' metadata; no entry point is loaded, so asking
    runs no code of an optional package."""
    return frozenset(ep.name for ep in entry_points(group=GROUP))


#: The command that shows a pulled catalogue file's rows and lets the reader
#: vouch for it: the registered word, then its subcommand.
_VOUCH_COMMAND = ("social", "vouch")


def vouch_hint() -> str:
    """One sentence naming the command that vouches for a pulled file, or
    ``""`` when no installed package registered it.

    A message that tells the reader to vouch for a community file appends
    this, so a reader who has the command is told of it and a reader who
    has not is never pointed at a command that does not exist."""
    word, subcommand = _VOUCH_COMMAND
    if word not in installed_commands():
        return ""
    return (f" For a file a pull installed, `hypergumbo {word} {subcommand}` shows "
            "its rows and does it for you.")


#: The command that lists the catalogue files a pull installed.
_LISTING_COMMAND = ("social", "vouched")


def shared_files_hint() -> str:
    """One sentence naming the command that lists the shared catalogue files
    installed, or ``""`` when no installed package registered it
    (:func:`vouch_hint`'s rule)."""
    word, subcommand = _LISTING_COMMAND
    if word not in installed_commands():
        return ""
    return f" `hypergumbo {word} {subcommand}` lists them."
