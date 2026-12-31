# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ``hypergumbo`` subcommands, one module per command or family of commands.

Each ``cmd_*`` function takes the parsed arguments and returns the exit code.
:mod:`hypergumbo_core.cli_parser` binds them to their subcommands, and
:mod:`hypergumbo_core.cli` runs them and re-exports their names.

The modules import ``.cfg`` / ``.io_boundary`` / ``.taint`` only INSIDE function
bodies, for startup cost and cycle avoidance, and take their types under
``TYPE_CHECKING``.

- Analysis: :mod:`.survey` (``run_survey``, with :mod:`.supply_chain_summary`
  and :mod:`.handler_slices`), :mod:`.sketch`.
- Graph queries: :mod:`.slice`, :mod:`.search`, :mod:`.routes`,
  :mod:`.explain`, :mod:`.symbols`, :mod:`.compact`, :mod:`.coverage`
  (``test-coverage``), :mod:`.repeat_finder`, :mod:`.dead_code` (with
  :mod:`.dead_code_evidence`), :mod:`.impact` (over :mod:`.impact_model`),
  :mod:`.jank`.
- Boundaries and claims: :mod:`.io_boundaries`, :mod:`.verify_claims` (with
  :mod:`.taint_coverage`), both over :mod:`.io_catalogs`.
- Setup and introspection: :mod:`.catalogs`, :mod:`.backends`, :mod:`.extras`,
  :mod:`.cache` (over :mod:`.cache_housekeeping`).
- Shared: :mod:`.substrate` loads the survey a command reads, :mod:`.output`
  reports what it wrote.

Imports run one way: ``cli`` imports ``cli_parser``, which imports these
modules, which import ``cli_arguments``, :mod:`.output` and :mod:`.substrate`.
No module here imports ``hypergumbo_core.cli``.

Replacing a name in a test
--------------------------
A function looks a name up in the module it is defined in. To replace what
``cmd_cache_status`` calls, patch ``hypergumbo_core.commands.cache.<name>``:
the module that looks the name up, which is not always the one that defines
it. A patch on ``hypergumbo_core.cli.<name>`` also works, because that module
forwards a replaced name to every module here that binds it
(``cli._CliModule``); it is how the tests written against one ``cli.py`` keep
working, and a new test has no need of it.
"""
