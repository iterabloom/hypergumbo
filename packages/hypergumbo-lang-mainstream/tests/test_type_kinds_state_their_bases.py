# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which type declarations record their supertypes, per judging language.

The overload choice by argument type (``argument_fit`` rule (c)) says "an
``A`` is no ``B``" from ``A``'s recorded ancestors, so it is right only
where the producer records them. A kind whose producer records none is
listed in the language's table (``LanguageTypes.kinds_without_bases``) and
is never judged that way.

For every type kind the Java, Kotlin and C# analyzers emit, a declaration
that implements a repository interface is analysed: it records the
interface exactly when its kind is NOT in the table. A producer that starts
recording a listed kind's supertypes fails here until the table entry goes;
one that stops recording a kind fails until the entry is added.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from hypergumbo_core.argument_fit import TABLES
from hypergumbo_core.cli import run_behavior_map

_JAVA = """\
package app;

interface Shape { void draw(); }
class JClass implements Shape { public void draw() {} }
abstract class JAbstract implements Shape {}
enum JEnum implements Shape { A; public void draw() {} }
record JRecord(int x) implements Shape { public void draw() {} }
interface JInterface extends Shape {}
class Outer { static class JNested implements Shape { public void draw() {} } }
"""

_KOTLIN = """\
package app

interface Shape { fun draw() }
class KClass : Shape { override fun draw() {} }
data class KData(val x: Int) : Shape { override fun draw() {} }
enum class KEnum : Shape { A; override fun draw() {} }
sealed class KSealed : Shape
interface KInterface : Shape
fun interface KFunInterface : Shape
object KObject : Shape { override fun draw() {} }
class KOuter { class KNested : Shape { override fun draw() {} } }
"""

_CSHARP = """\
namespace App
{
    public interface Shape { void Draw(); }
    public class CClass : Shape { public void Draw() {} }
    public record CRecord(int X) : Shape { public void Draw() {} }
    public record struct CRecordStruct(int X) : Shape { public void Draw() {} }
    public struct CStruct : Shape { public void Draw() {} }
    public interface CInterface : Shape {}
    public class COuter { public class CNested : Shape { public void Draw() {} } }
}
"""


@pytest.mark.parametrize(("language", "file", "source", "count"), [
    ("java", "src/app/Shapes.java", _JAVA, 6),
    ("kotlin", "src/app/Shapes.kt", _KOTLIN, 8),
    ("csharp", "src/App/Shapes.cs", _CSHARP, 6),
])
def test_a_kind_records_its_supertypes_unless_the_table_says_not(
    tmp_path: Path, language: str, file: str, source: str, count: int,
) -> None:
    repo = tmp_path / "repo"
    (repo / file).parent.mkdir(parents=True)
    (repo / file).write_text(source)
    out = tmp_path / "hg.json"
    run_behavior_map(repo_root=repo, out_path=out, include_sketch_precomputed=False)
    implementers = {
        node["name"].rsplit(".", 1)[-1]: node
        for node in json.loads(out.read_text())["nodes"]
        if node.get("language") == language and node["name"].rsplit(".", 1)[-1][1:2].isupper()
        and node["name"].rsplit(".", 1)[-1][:1] in "JKC" and "Outer" not in node["name"].rsplit(".", 1)[-1]
    }
    # Reach: every declaration of the fixture that implements Shape is a node.
    assert len(implementers) == count, sorted(implementers)
    unstated = TABLES[language].kinds_without_bases
    for name, node in implementers.items():
        records = (node.get("meta") or {}).get("base_classes") == ["Shape"]
        assert records == (node["kind"] not in unstated), (name, node["kind"])
    # The table lists no kind the fixture does not exercise.
    assert unstated <= {node["kind"] for node in implementers.values()}
