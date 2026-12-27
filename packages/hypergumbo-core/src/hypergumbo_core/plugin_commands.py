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
import the package, depend on it, or even name it. Discovery by entry point
keeps every package name out of this module: core reads one group and calls
what it finds. Dispatching before
``build_parser`` keeps an optional command's flags from colliding with the
root parser's (``--debug``, ``--backend``) or with the did-you-mean refusal
that treats an unknown first word as a typo.

A BUILT-IN COMMAND ALWAYS WINS. A package cannot take over ``sketch`` by
registering it: :func:`plugin_command` is given the built-in names and refuses
them, so installing an optional package can only ever add commands.
"""

from __future__ import annotations

from importlib.metadata import entry_points
from typing import Callable, Collection, List, Optional, Sequence

__all__ = ["GROUP", "plugin_command"]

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
