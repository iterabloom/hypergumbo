# SPDX-License-Identifier: AGPL-3.0-or-later
"""Commands that optional packages add to ``hypergumbo``, found by entry point.

HOW IT WORKS. An installed package declares a command in the entry-point group
:data:`GROUP` (``[project.entry-points."hypergumbo.commands"]`` in its
``pyproject.toml``): the entry point's name is the command word and its value
is a callable taking the remaining arguments and returning an exit code.
``cli._main`` asks :func:`plugin_command` about ``argv[0]`` before its own parser
reads the command line; when a package claims the word, the whole command line
after it is that package's, and hypergumbo's own parser never sees it.

WHY BY ENTRY POINT, AND WHY BEFORE PARSING. Some commands must stay out of
core entirely. ``hypergumbo social`` talks to the onion router, and many of
the Party's security policies ban software that touches it, so core may not
import the package or depend on it. Discovery by entry point keeps that true:
core reads one group and calls what it finds, and installing core alone
installs none of it. Core may NAME such a command in a message, and does so
only when it is installed (:func:`vouch_hint`), which it learns from the
packages' metadata without loading anything. Dispatching before the command
line is parsed keeps an optional command's flags from colliding with the
root parser's (``--debug``, ``--backend``) or with the did-you-mean refusal
that treats an unknown first word as a typo.

A BUILT-IN COMMAND ALWAYS WINS. A package cannot take over ``sketch`` by
registering it: :func:`plugin_command` is given the built-in names and refuses
them, so installing an optional package can only ever add commands.
"""

from __future__ import annotations

import re
from functools import lru_cache
from importlib.metadata import entry_points
from pathlib import PurePath
from typing import Callable, Collection, FrozenSet, Iterable, List, Optional, Sequence, Union

__all__ = ["GROUP", "installed_commands", "plugin_command", "pulled_file_id", "vouch_hint"]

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


#: The name a pull gives a file it installs: two digits, the word, the first
#: eight hex digits of the author's key and of the assertion's hash. The last
#: group is the id the vouch command takes. Both are hex hypergumbo computed,
#: so a command built from one holds no text of the file's author.
_PULLED_NAME = re.compile(r"\A\d\d-social--[0-9a-f]{8}--([0-9a-f]{8})\.ya?ml\Z")

def pulled_file_id(name: Union[str, PurePath]) -> Optional[str]:
    """The id of the file a pull installed under ``name`` (a file name or a
    path), or None when the name is not one a pull gives.

    Core asks it where a pulled file must be told from one the reader wrote
    whatever its ``provenance:`` line says: the frameworks loader, for which a
    pulled file holds rows to add and never a definition that replaces."""
    match = _PULLED_NAME.match(PurePath(str(name)).name)
    return match[1] if match else None


#: How many whole commands a hint spells out before it counts the rest.
_COMMANDS_SHOWN = 3


def vouch_hint(files: Iterable[Union[str, PurePath]] = ()) -> str:
    """One sentence naming the command that vouches for a pulled file, or
    ``""`` when no installed package registered it.

    A message that tells the reader to vouch for a community file appends
    this, so a reader who has the command is told of it and a reader who
    has not is never pointed at a command that does not exist.

    ``files`` are the names (or paths) of the files the message is about.
    For each one a pull installed, the sentence holds the whole command, id
    included, so the reader copies it instead of looking the id up; past
    :data:`_COMMANDS_SHOWN` of them it says how many more there are and
    which command lists them. With no pulled file among them it names the
    command alone."""
    word, subcommand = _VOUCH_COMMAND
    if word not in installed_commands():
        return ""
    ids = sorted({ident for name in files if (ident := pulled_file_id(name))})
    if not ids:
        return (f" For a file a pull installed, `hypergumbo {word} {subcommand}` shows "
                "its rows and does it for you.")
    shown = ", ".join(f"`hypergumbo {word} {subcommand} {ident}`" for ident in ids[:_COMMANDS_SHOWN])
    more = len(ids) - _COMMANDS_SHOWN
    rest = (f", and {more} more (`hypergumbo {_LISTING_COMMAND[0]} {_LISTING_COMMAND[1]}` lists them)"
            if more > 0 else "")
    return f" To see a pulled file's rows and vouch for it: {shown}{rest}."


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
