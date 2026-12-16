# SPDX-License-Identifier: AGPL-3.0-or-later
"""The UI map: which server code a page element's events probably run.

``hypergumbo ui-map REPO --out ui_map.json`` writes the map the HyperGumbo
DevTools extension reads (schema ``hypergumbo.ui_map/1``). The package
splits the work three ways so each part can be tested on small text:

* :mod:`.source_text` reads Elixir, HEEx and JS source text that the
  survey does not model: template tags and their attributes, ``JS.push``
  arguments, function clause heads, ``case`` arms.
* :mod:`.effects` types the calls in a cascade (database write, file
  delete, broadcast, ...), so the extension's plain-language text comes
  from fixed templates rather than from free text.
* :mod:`.build` joins those readings to the survey's call graph and writes
  the map, with ``how_found`` and ``confidence`` on every claim.

Phoenix LiveView is the only framework read so far; the map's
``frameworks`` list says which were found, so a reader can tell an empty
map from a map of an unsupported app.
"""
from .build import SCHEMA, build_ui_map

__all__ = ["SCHEMA", "build_ui_map"]
