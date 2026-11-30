# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-lang-mainstream/src/hypergumbo_lang_mainstream/php.py
"""A Blade template's file node is in the ``blade:`` slot (WI-luroj).

The PHP analyzer parses every ``*.php`` file, ``.blade.php`` templates
included, and minted each one's file node as ``php:<path>``; the one-file-
node pass keeps the node in the file's own language, which
``taxonomy.get_language`` now reads as ``blade``. The PHP analyzer mints a
template's node in that slot, as the JavaScript analyzer does for a Vue
component's, and the PHP a template holds folds that node's stable id.
"""
from pathlib import Path
from unittest.mock import patch

from hypergumbo_core.analyze.base import make_file_id, make_file_stable_id
from hypergumbo_lang_mainstream import php as php_module
from hypergumbo_lang_mainstream.php import analyze_php


def _tree(tmp_path: Path) -> Path:
    views = tmp_path / "resources" / "views"
    views.mkdir(parents=True)
    (views / "welcome.blade.php").write_text(
        "<?php\nuse App\\Models\\User;\nfunction helper_in_blade() { return 1; }\n?>\n"
        "@yield('content')\n")
    (tmp_path / "plain.php").write_text(
        "<?php\nuse App\\Models\\User;\nfunction plain() { return 1; }\n")
    return tmp_path


def test_a_blade_templates_file_node_is_in_the_blade_slot(tmp_path: Path) -> None:
    result = analyze_php(_tree(tmp_path))
    files = {s.path.rsplit("/", 1)[-1]: s for s in result.symbols if s.kind == "file"}
    assert set(files) == {"welcome.blade.php", "plain.php"}  # reach
    blade = files["welcome.blade.php"]
    assert blade.language == "blade"
    assert blade.id == make_file_id("blade", blade.path)
    assert blade.id.startswith("blade:") and blade.id.endswith(":1-1:file:file")
    # Control: a plain PHP file keeps the php slot.
    plain = files["plain.php"]
    assert plain.language == "php" and plain.id == make_file_id("php", plain.path)
    # The template's PHP keeps its own language; its edges start at the node.
    helper = next(s for s in result.symbols if s.name == "helper_in_blade")
    assert helper.language == "php" and helper.id.startswith("php:")
    imports = {e.src for e in result.edges if e.edge_type == "imports"}
    assert imports == {blade.id, plain.id}


def test_the_templates_php_folds_the_blade_file_stable_id(tmp_path: Path) -> None:
    tree = _tree(tmp_path)
    with patch.object(
        php_module, "make_file_stable_id", wraps=make_file_stable_id,
    ) as spy:
        analyze_php(tree)
    anchors = {call.args for call in spy.call_args_list}
    assert ("blade", "resources/views/welcome.blade.php") in anchors
    assert ("php", "plain.php") in anchors
    assert ("php", "resources/views/welcome.blade.php") not in anchors
