# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser bridge: a native-messaging host for the hypergumbo DevTools extension.

The extension (``extensions/devtools``) reads ``ui_map.json`` on its own. The
bridge is the optional half that needs the developer's machine: it rebuilds
the map from a repository, says which commit that repository is at so the
extension can show drift, opens a clause in the user's editor, and files a
report in the repository's tracker. A browser starts it for the extension
and talks to it over stdin and stdout with length-prefixed JSON (native
messaging, the same wire in Chrome and Firefox), so it opens no port.

How it is kept narrow, and why each piece is where it is:

- ``hosts`` knows where each browser looks for a host manifest and what a
  manifest says. The browser lets only the extensions a manifest lists start
  the host; ``hosts.caller`` checks the caller again from the arguments the
  browser passes, because that costs a few lines.
- ``config`` holds what ``install`` decided: the extension id per browser,
  the repositories the bridge may act on, and the editor. The extension
  names a repository by the key ``install`` gave it, never by a path, so
  nothing a web page puts in front of the extension can point the bridge at
  a directory.
- ``wire`` reads and writes the frames, and refuses one larger than a
  browser accepts.
- ``server`` answers each request. Strings from the extension are looked
  up, compared or passed as one argument; none reaches a shell or names a
  path outside a registered repository.
- ``install`` writes the launcher, the settings and the browser's manifest,
  all through :func:`hypergumbo_core.safety_zones.browser_host_write`.
- ``tracker`` turns a report into one tracker item per handler clause: the
  first report adds the item, later ones add discussion to it.

Every effect outside the process goes through a ``safety_zones`` wrapper of
its own zone (``browser_host``, ``editor_launch``, ``tracker_launch``,
``repo_inspection``, ``user_cache``), declared in
``docs/hypergumbo-self-catalog/`` and bounded by the browser-bridge claims in
``docs/hypergumbo.claims.yaml``.
"""
