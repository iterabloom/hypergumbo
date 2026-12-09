# SPDX-License-Identifier: AGPL-3.0-or-later
"""Schema validation tests.

These tests close the TDD loop for the JSON Schema:
1. Verify that hypergumbo output validates against docs/schema.json
2. Verify that docs/schema.json is up-to-date with the dataclasses

This ensures the schema is a contract that both implementation and tests verify.

Philosophy: "Spec Driven Development" - tests are specifications of behavior.
The JSON Schema is a formal spec that both implementation and tests verify.
"""

import copy
import json
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import jsonschema
import pytest
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012
from hypergumbo_core.identity_schemes import SHAPE_ID_PREFIX, STABLE_ID_PREFIX


def _has_hypergumbo_meta() -> bool:
    """Check if hypergumbo meta-package is installed."""
    try:
        import hypergumbo
        del hypergumbo
        return True
    except ImportError:
        return False

# Find repo root by walking up until we find .git
def _find_repo_root() -> Path:
    current = Path(__file__).parent
    while current != current.parent:
        if (current / ".git").exists():
            return current
        current = current.parent
    raise RuntimeError("Could not find repo root")

REPO_ROOT = _find_repo_root()
sys.path.insert(0, str(REPO_ROOT / "scripts"))


def load_schema() -> dict:
    """Load the JSON Schema from docs/schema.json."""
    schema_path = REPO_ROOT / "docs" / "schema.json"
    return json.loads(schema_path.read_text(encoding="utf-8"))


def make_validator(schema: dict, sub_schema_name: str | None = None):
    """Create a validator with proper $ref resolution.

    Args:
        schema: The full schema dict
        sub_schema_name: If provided, validate against $defs/{sub_schema_name}
    """
    # Create a registry with the schema
    schema_id = schema.get("$id", "https://example.com/schema")
    resource = Resource.from_contents(schema, default_specification=DRAFT202012)
    registry = Registry().with_resource(schema_id, resource)

    # Get the sub-schema if requested - use absolute URI so resolver can find it
    if sub_schema_name:
        # Use absolute URI so nested references like #/$defs/Span still resolve
        target_schema = {"$ref": f"{schema_id}#/$defs/{sub_schema_name}"}
    else:
        target_schema = schema

    return jsonschema.Draft202012Validator(target_schema, registry=registry)


class TestSchemaValidation:
    """Tests that verify output validates against the schema."""

    def test_empty_behavior_map_validates(self):
        """An empty behavior map from new_behavior_map() validates."""
        from hypergumbo_core.schema import new_behavior_map

        schema = load_schema()
        behavior_map = new_behavior_map()

        # Should not raise
        jsonschema.validate(behavior_map, schema)

    def test_not_captured_description_marks_it_universal_static(self):
        """WI-togop: limits.not_captured is a universal static disclaimer, NOT a
        per-repo measurement of constructs THIS repo contains-but-skipped. Its
        schema description must say so, so a consumer never misreads it as a
        repo-specific finding."""
        schema = load_schema()
        desc = schema["$defs"]["Limits"]["properties"]["not_captured"]["description"]
        low = desc.lower()
        assert "universal" in low or "not a per-repo" in low, desc

    def test_edge_meta_has_no_evidence_spans_property(self):
        """WI-vozar / ADR-0040: the published schema drops the evidence_spans
        sub-property under Edge.meta (a dead, never-populated field); evidence_lang
        stays (kept + central-stamped)."""
        schema = load_schema()
        meta_props = schema["$defs"]["Edge"]["properties"]["meta"]["properties"]
        assert "evidence_spans" not in meta_props
        assert "evidence_lang" in meta_props

    def test_view_enum_accepts_all_projected_views(self):
        """The published schema pins ``view`` to an enum of all projected
        view names (not a ``const`` of 'behavior_map'), so compact/tiered
        outputs validate too (WI-tagaj)."""
        from hypergumbo_core.schema import VIEW_NAMES

        schema = load_schema()
        view_schema = schema["properties"]["view"]
        assert "const" not in view_schema, "view must be an enum, not a const"
        assert set(view_schema["enum"]) == set(VIEW_NAMES)
        # every projected view name validates against the view sub-schema
        for name in ("behavior_map", "compact", "tiered"):
            jsonschema.validate(name, view_schema)
        # a bogus view is rejected
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate("bogus_view", view_schema)

    @pytest.mark.skipif(
        not _has_hypergumbo_meta(),
        reason="requires hypergumbo meta-package"
    )
    def test_real_analysis_output_validates(self, tmp_path: Path):
        """Real analysis output validates against the schema."""
        # Create a simple Python file to analyze
        py_file = tmp_path / "example.py"
        py_file.write_text(dedent('''
            def hello():
                """Say hello."""
                print("Hello, world!")

            def goodbye():
                """Say goodbye."""
                hello()
                print("Goodbye!")

            class Greeter:
                def greet(self):
                    hello()
        '''))

        # Run hypergumbo analysis
        output_file = tmp_path / "results.json"
        result = subprocess.run(
            [sys.executable, "-m", "hypergumbo", "run", str(tmp_path),
             "--out", str(output_file)],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"hypergumbo run failed: {result.stderr}"

        # Load and validate
        schema = load_schema()
        behavior_map = json.loads(output_file.read_text(encoding="utf-8"))

        # Should not raise
        jsonschema.validate(behavior_map, schema)

        # Verify we got actual content
        assert len(behavior_map["nodes"]) >= 3  # hello, goodbye, Greeter
        assert len(behavior_map["edges"]) >= 2  # goodbye->hello, greet->hello

    def test_symbol_with_all_fields_validates(self):
        """A Symbol with all optional fields validates."""
        from hypergumbo_core.ir import Span, Symbol

        schema = load_schema()

        symbol = Symbol(
            id="test::func::1-5",
            name="test_func",
            kind="function",
            language="python",
            path="/path/to/file.py",
            span=Span(start_line=1, end_line=5, start_col=0, end_col=10),
            origin="python",
            origin_run_id="uuid:12345",
            stable_id=f"{STABLE_ID_PREFIX}stable123",
            shape_id=f"{SHAPE_ID_PREFIX}shape456",
            qualified_name="module.test_func",
            fingerprint="sha256:content789",
            quality={"score": 0.95, "reason": "well-documented"},
            meta={"decorator": "@pytest.fixture"},
            supply_chain_tier=1,
            supply_chain_reason="matches ^src/",
        )

        validator = make_validator(schema, "Symbol")
        validator.validate(symbol.to_dict())

    def test_external_boundary_symbol_validates(self):
        """A synthetic external boundary Symbol (kind=external_symbol,
        path=<external>, meta.external_boundary=True) validates against
        the schema. These nodes appear in behavior_map['nodes'], so any
        consumer JSON-schema-validating the output must accept them.
        """
        from hypergumbo_core.ir import Span, Symbol

        schema = load_schema()
        boundary = Symbol(
            id="python:urllib.request:0-0:urlopen:unresolved",
            name="urlopen",
            kind="external_symbol",
            language="python",
            path="<external>",
            span=Span(start_line=0, end_line=0, start_col=0, end_col=0),
            meta={"external_boundary": True},
            supply_chain_tier=3,
            supply_chain_reason="unresolved external reference",
        )
        validator = make_validator(schema, "Symbol")
        validator.validate(boundary.to_dict())

    def test_edge_with_all_fields_validates(self):
        """An Edge with all optional fields validates."""
        from hypergumbo_core.ir import Edge

        schema = load_schema()

        edge = Edge.create(
            src="test::caller::1-5",
            dst="test::callee::10-15",
            edge_type="calls",
            line=3,
            origin="python",
            origin_run_id="uuid:12345",
            evidence_type="ast_call_direct",
            confidence=0.95,
            evidence_lang="python",
        )
        edge.meta = {"call_style": "direct"}

        validator = make_validator(schema, "Edge")
        validator.validate(edge.to_dict())

    def test_edge_with_empty_derived_from_validates(self):
        """``derived_from=[]`` is a linker's positive "consumed no graph
        record" (both ends minted from a file scan), distinct from ``null``,
        so the schema must accept an empty list (INV-rukor)."""
        from hypergumbo_core.ir import Edge

        edge = Edge.create(
            src="a", dst="b", edge_type="calls", line=1,
            origin="ipc-linker", origin_run_id="uuid:1", derived_from=[],
        )
        assert edge.to_dict()["derived_from"] == []
        make_validator(load_schema(), "Edge").validate(edge.to_dict())

    def test_analysis_run_validates(self):
        """An AnalysisRun validates."""
        from hypergumbo_core.ir import AnalysisRun

        schema = load_schema()

        run = AnalysisRun.create(
            pass_id="python",
            version="0.1.0",
        )
        run.files_analyzed = 10
        run.duration_ms = 500

        validator = make_validator(schema, "AnalysisRun")
        validator.validate(run.to_dict())

    def test_invalid_edge_type_fails_validation(self):
        """An edge with an invalid type fails validation."""
        schema = load_schema()

        invalid_edge = {
            "id": "edge:test",
            "src": "a",
            "dst": "b",
            "type": "invalid_type_that_does_not_exist",
            "line": 1,
            "confidence": 0.5,
        }

        validator = make_validator(schema, "Edge")
        with pytest.raises(jsonschema.ValidationError):
            validator.validate(invalid_edge)

    def test_arbitrary_symbol_kind_passes_validation_until_phase_4b(self):
        """Per ADR-0028 §"Path B", Symbol.kind's schema enum is OPEN
        (`type: "string"` without enum constraint) until per-cluster
        Phase 4b producer migrations land. While the L3 producer-
        coherence linter gates registry membership at the producer
        side, the JSON Schema itself accepts arbitrary strings, so it
        claims no constraint it does not enforce.

        When Phase 4b ships and the enum closes per cluster, replace
        this test with one that verifies a known-invalid value is
        rejected."""
        schema = load_schema()

        symbol_with_unregistered_kind = {
            "id": "test::sym",
            "name": "test",
            "kind": "kind_value_not_in_registry",
            "language": "python",
            "path": "/test.py",
            "span": {"start_line": 1, "end_line": 1, "start_col": 0, "end_col": 4},
        }

        # The schema accepts the unregistered kind — open enum posture.
        validator = make_validator(schema, "Symbol")
        validator.validate(symbol_with_unregistered_kind)

        # But the registry-derived x-axis-of-values map does NOT contain
        # it (consistency with the registry is documented through the
        # extension annotation, not through enum validation).
        kind_node = schema["$defs"]["Symbol"]["properties"]["kind"]
        assert "kind_value_not_in_registry" not in kind_node[
            "x-axis-of-values"
        ]


class TestSchemaUpToDate:
    """Tests that verify the schema is in sync with the dataclasses."""

    def test_schema_matches_generated(self):
        """docs/schema.json matches what generate-schema would produce.

        This ensures the schema stays in sync with the dataclasses.
        If this test fails, run: ./scripts/generate-schema
        """
        # Import the generation function
        # We need to run it as a subprocess since the script modifies sys.path
        result = subprocess.run(
            [sys.executable, str(REPO_ROOT / "scripts" / "generate-schema"), "--check"],
            capture_output=True,
            text=True,
        )

        if result.returncode != 0:
            pytest.fail(
                f"Schema is out of date. Run: ./scripts/generate-schema\n"
                f"Output: {result.stdout}\n{result.stderr}"
            )

    def test_schema_version_matches_code(self):
        """schema.json schema_version matches schema.py SCHEMA_VERSION."""
        from hypergumbo_core.schema import SCHEMA_VERSION

        schema = load_schema()
        schema_version_in_json = schema["properties"]["schema_version"]["const"]

        assert schema_version_in_json == SCHEMA_VERSION, (
            f"Schema version mismatch: schema.json has {schema_version_in_json}, "
            f"but schema.py has {SCHEMA_VERSION}. Run: ./scripts/generate-schema"
        )

    def test_all_edge_types_in_schema(self):
        """All edge types used in linkers are in the schema enum."""
        schema = load_schema()
        edge_types_in_schema = set(schema["$defs"]["Edge"]["properties"]["type"]["enum"])

        # Known edge types from linkers and analyzers. Bridge / IPC / route /
        # DI / publish-family linkers emit canonical 'calls' / 'dispatches_to'
        # / 'event_publishes' edges rather than per-shape types
        # (WI-vomoj-suhaz).
        known_edge_types = {
            # From analyzers
            "calls", "imports", "instantiates", "extends", "implements",
            "references", "depends_on", "links", "sources",
            # Canonical fold targets for long-tail linker relationships
            # (WI-pumav)
            "event_publishes",  # async producer→consumer
            "dispatches_to",   # runtime dispatch indirection
            "includes", "contains", "data_flows_to",
            # Resolver/OpenAPI/RPC relationships use canonical
            # implements/references + meta, so they need no types of their
            # own (audit-findings 0016; WI-sumik / WI-pusuv).
        }

        missing = known_edge_types - edge_types_in_schema
        assert not missing, (
            f"Edge types missing from schema: {missing}. "
            f"Update scripts/generate-schema and run it."
        )

    def test_schema_kind_is_open_string_until_phase_4b(self):
        """Per ADR-0028 §"Path B", the Symbol.kind schema enum is
        intentionally OPEN (`type: "string"` without an `enum`
        constraint) until per-cluster Phase 4b producer migrations
        land. Registry membership is gated at the producer side by the
        L3 producer-coherence linter
        (``scripts/check-producer-axis-coherence``), not by the schema.
        """
        schema = load_schema()
        kind_node = schema["$defs"]["Symbol"]["properties"]["kind"]
        assert kind_node["type"] == "string"
        assert "enum" not in kind_node, (
            "Symbol.kind schema enum must stay OPEN until Phase 4b "
            "producer migrations land. If you closed the enum, you "
            "either (a) have shipped Phase 4b for at least one cluster, "
            "in which case update this test to reflect the new closure "
            "policy, or (b) have introduced a regression — re-open it."
        )

    def test_schema_kind_carries_axis_annotations(self):
        """Per ADR-0024, the registry's x-axis-of-values annotation
        documents every Symbol.kind value's axis classification, in
        place of a closed-enum constraint (ADR-0028 §"Path B")."""
        from hypergumbo_core.symbol_kinds import (
            VALID_AXES,
            all_symbol_kind_names,
        )

        schema = load_schema()
        kind_node = schema["$defs"]["Symbol"]["properties"]["kind"]
        assert "x-axis-of-values" in kind_node, (
            "Symbol.kind must carry an x-axis-of-values annotation "
            "per ADR-0024."
        )
        annotations = kind_node["x-axis-of-values"]
        assert set(annotations.keys()) == set(all_symbol_kind_names()), (
            "x-axis-of-values keys must exactly match the registry."
        )
        for name, axis in annotations.items():
            assert axis in VALID_AXES, (
                f"{name}: axis {axis!r} is not a valid axis name"
            )

    def test_schema_evidence_type_is_open_string_until_phase_4b(self):
        """Per ADR-0028 §"Path B", the Edge.evidence_type schema is
        OPEN (`type: "string"` without enum) until per-cluster Phase
        4b producer migrations land; as with Symbol.kind, registry
        membership is gated at the producer side, not by the schema."""
        schema = load_schema()
        evidence_node = (
            schema["$defs"]["Edge"]["properties"]["meta"]
            ["properties"]["evidence_type"]
        )
        assert evidence_node["type"] == "string"
        assert "enum" not in evidence_node, (
            "Edge.evidence_type schema enum must stay OPEN until "
            "Phase 4b producer migrations land."
        )

    def test_schema_evidence_type_carries_axis_annotations(self):
        """The Edge.evidence_type schema property's x-axis-of-values
        map exactly mirrors the canonical registry."""
        from hypergumbo_core.evidence_types import (
            VALID_AXES,
            all_evidence_type_names,
        )

        schema = load_schema()
        evidence_node = (
            schema["$defs"]["Edge"]["properties"]["meta"]
            ["properties"]["evidence_type"]
        )
        assert "x-axis-of-values" in evidence_node, (
            "Edge.evidence_type must carry an x-axis-of-values "
            "annotation per ADR-0024."
        )
        annotations = evidence_node["x-axis-of-values"]
        assert set(annotations.keys()) == set(all_evidence_type_names())
        for name, axis in annotations.items():
            assert axis in VALID_AXES, (
                f"{name}: axis {axis!r} is not a valid axis name"
            )

    def test_schema_edge_is_resolved_present(self):
        """Per ADR-0028 §"Sibling-field design call-out", the
        ``is_resolved`` sibling field appears at the top level of Edge
        with default True."""
        schema = load_schema()
        is_resolved = schema["$defs"]["Edge"]["properties"]["is_resolved"]
        assert is_resolved["type"] == "boolean"
        assert is_resolved["default"] is True


class TestSchemaDataclassSync:
    """The $defs must track the dataclasses (WI-kufib / WI-kutas).

    These tests pin the introspection-driven generator contract: every
    $def's property set, nullability, and required-ness derive from the
    dataclass (via the generator's serialization specs), so a field
    add / remove / retype cannot silently drift docs/schema.json.
    """

    def test_symbol_language_nullable(self):
        """ADR-0031 Class B stand-ins emit language=None; the schema
        must tolerate null (WI-kufib)."""
        schema = load_schema()
        symbol_def = schema["$defs"]["Symbol"]
        validator = make_validator(schema, "Symbol")

        class_b_node = {
            "id": "python:app.py:3-3:SELECT users:call_site",
            "name": "SELECT users",
            "kind": "call_site",
            "language": None,
            "path": "app.py",
            "span": {"start_line": 3, "end_line": 3, "start_col": 0, "end_col": 0},
            "discovery_language": "python",
            "protocol_origin": "database_query",
        }
        validator.validate(class_b_node)  # should not raise
        assert "language" not in symbol_def.get("required", [])

    def test_symbol_canonical_name_absent(self):
        """Symbol.canonical_name is not a dataclass field (ADR-0032), so
        the schema must not declare it."""
        schema = load_schema()
        assert "canonical_name" not in schema["$defs"]["Symbol"]["properties"]

    def test_symbol_axis_sibling_fields_present(self):
        """The four ADR-0031/0032 typed sibling fields are emitted on
        every node and must be declared."""
        schema = load_schema()
        props = schema["$defs"]["Symbol"]["properties"]
        for field_name in (
            "discovery_language", "protocol_origin",
            "display_label", "qualified_name",
        ):
            assert field_name in props, f"missing {field_name}"

    def test_analysis_run_failed_files_and_pass_version_present(self):
        """AnalysisRun emits failed_files and pass_version on every run;
        the schema must declare them."""
        schema = load_schema()
        props = schema["$defs"]["AnalysisRun"]["properties"]
        assert "failed_files" in props
        assert "pass_version" in props

    def test_to_dict_keys_match_schema_properties(self):
        """Round-trip writer contract: for each $def, a fully-populated
        instance's to_dict() key set equals the schema property set."""
        from hypergumbo_core.ir import AnalysisRun, Edge, ExternalRef, Span, Symbol

        schema = load_schema()
        span = Span(start_line=1, end_line=2, start_col=0, end_col=1)
        # The AnalysisRun reporting lists are conditional (omitted when empty),
        # so populate them for the fully-populated key-set comparison (INV-virik).
        run_sample = AnalysisRun.create(pass_id="python", version="1.0")
        run_sample.skipped_passes = [{"pass": "p", "reason": "r"}]
        run_sample.failed_files = [{"path": "x.py", "reason": "boom"}]
        run_sample.warnings = ["w"]
        # silence_reason is conditional too — omitted when the pass emitted
        # something (NOT APPLICABLE), so a productive sample would not carry
        # the key. Populate it for the fully-populated comparison (INV-bikaj).
        run_sample.silence_reason = "unreported"
        # node.quality is conditional (omitted when None), so populate it for
        # the fully-populated key-set comparison (INV-nuzal).
        symbol_sample = Symbol(
            id="python:a.py:1-2:f:function", name="f", kind="function",
            language="python", path="a.py", span=span,
            origin=["python"], origin_run_id="uuid:1",
        )
        symbol_sample.quality = {"score": 0.9, "reason": "sample"}
        # The provenance slot is conditional on both Symbol and Edge — present
        # only on a record the merge pass folded (ADR-0057 §6; WI-binis).
        symbol_sample.attribution = {"kind": ["python"]}
        symbol_sample.alternatives = {"kind": [{"value": "method", "origin": ["pyscip"]}]}
        edge_sample = Edge.create(
            src="a", dst="b", edge_type="calls", line=1,
            origin="python", origin_run_id="uuid:1",
            evidence_lang="python",
            dst_ref=ExternalRef(lang="python", module_path="os", name="getcwd"),
            derived_from=["sym:1"],
        )
        edge_sample.attribution = {"confidence": ["python", "pyscip"]}
        edge_sample.alternatives = {"confidence": [{"value": 0.5, "origin": ["python"]}]}
        samples = {
            "Span": span,
            "Symbol": symbol_sample,
            "Edge": edge_sample,
            "AnalysisRun": run_sample,
        }
        for def_name, instance in samples.items():
            schema_keys = set(schema["$defs"][def_name]["properties"])
            dict_keys = set(instance.to_dict())
            assert dict_keys == schema_keys, (
                f"{def_name}: to_dict() and schema disagree. "
                f"only-in-to_dict={sorted(dict_keys - schema_keys)}, "
                f"only-in-schema={sorted(schema_keys - dict_keys)}"
            )

    def test_generator_rejects_stale_decoration(self):
        """A decoration for a field the dataclass does not have must
        fail generation, so a removed field cannot linger in the schema."""
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        gen = __import__("generate_schema_lib")
        spec = gen.spec_for("Symbol")
        spec.decorations["definitely_not_a_field"] = {"description": "stale"}
        with pytest.raises(gen.SchemaDriftError, match="definitely_not_a_field"):
            gen.build_def(spec)

    def test_generator_rejects_undecorated_field(self):
        """A dataclass field with no decoration / override / composite
        must fail generation, so a new field cannot be silently omitted
        from the schema."""
        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        gen = __import__("generate_schema_lib")
        spec = gen.spec_for("Symbol")
        del spec.decorations["docstring"]
        with pytest.raises(gen.SchemaDriftError, match="docstring"):
            gen.build_def(spec)

    def test_generator_maps_a_str_newtype_as_str(self):
        """A field typed with ``NewType("X", str)`` is a ``str`` on the wire.

        The id NewTypes (``StableId`` and its siblings) change no byte of
        output, so the generator must give a NewType field exactly the
        schema it gives a ``str`` field, required-ness and nullability
        included. Before it unwrapped ``__supertype__`` it raised
        "no JSON Schema mapping" on the NewType object.
        """
        import dataclasses
        from typing import NewType, Optional

        sys.path.insert(0, str(REPO_ROOT / "scripts"))
        gen = __import__("generate_schema_lib")
        Sid = NewType("Sid", str)
        Outer = NewType("Outer", Sid)
        Count = NewType("Count", int)

        assert gen.python_type_to_json_schema(Sid) == {"type": "string"}
        assert gen.python_type_to_json_schema(Outer) == {"type": "string"}
        assert gen.python_type_to_json_schema(Count) == {"type": "integer"}
        assert gen.python_type_to_json_schema(Optional[Sid]) == (
            gen.python_type_to_json_schema(Optional[str])
        )

        @dataclasses.dataclass
        class WithStr:
            a: str
            b: Optional[str]
            c: str = ""

        @dataclasses.dataclass
        class WithNewType:
            a: Sid
            b: Optional[Sid]
            c: Sid = Sid("")

        decorations = {k: {"description": k} for k in ("a", "b", "c")}
        built = [
            gen.build_def(
                gen.ClassSpec(
                    cls=cls,
                    description="d",
                    decorations=copy.deepcopy(decorations),
                )
            )
            for cls in (WithStr, WithNewType)
        ]
        assert built[0] == built[1]
        assert built[1]["required"] == ["a"]

    @pytest.mark.skipif(
        not _has_hypergumbo_meta(),
        reason="requires hypergumbo meta-package"
    )
    def test_linker_synthetic_output_validates(self, tmp_path: Path):
        """End-to-end fixture-blindness closure: an analysis whose input
        triggers a protocol linker (Class B language=None stand-ins)
        validates whole-document. A single-file pure-Python fixture
        fires no linker, so it cannot catch schema drift in
        linker-emitted nodes (WI-kufib).
        """
        (tmp_path / "schema.sql").write_text(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT);\n"
        )
        (tmp_path / "app.py").write_text(dedent('''
            import sqlite3

            def fetch_users():
                conn = sqlite3.connect("app.db")
                cursor = conn.cursor()
                cursor.execute("SELECT * FROM users")
                return cursor.fetchall()
        '''))

        output_file = tmp_path / "results.json"
        result = subprocess.run(
            [sys.executable, "-m", "hypergumbo", "run", str(tmp_path),
             "--out", str(output_file)],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, f"hypergumbo run failed: {result.stderr}"

        behavior_map = json.loads(output_file.read_text(encoding="utf-8"))
        class_b_nodes = [
            n for n in behavior_map["nodes"] if n.get("language") is None
        ]
        assert class_b_nodes, (
            "fixture failed to produce a Class B (language=None) synthetic "
            "stand-in; the conformance gate is blind to linker output again"
        )
        jsonschema.validate(behavior_map, load_schema())


class TestTopLevelBlockTyping:
    """Top-level blocks are typed and every emitted key is declared (WI-kutas).

    Each block (metrics / limits / features) has a real schema, and each
    test pins the schema's key set to the actual producer's output so the
    block cannot silently drift.
    """

    def test_missing_top_level_keys_declared(self):
        """reproducibility_context / symbol_fingerprint_scheme /
        validation_report are emitted on every run, so they must be
        declared in the schema's top-level properties."""
        schema = load_schema()
        for key in (
            "reproducibility_context",
            "symbol_fingerprint_scheme",
            "validation_report",
        ):
            assert key in schema["properties"], f"missing top-level {key}"

    def test_new_behavior_map_keys_all_declared(self):
        """Every key new_behavior_map() emits is declared in the schema."""
        from hypergumbo_core.schema import new_behavior_map

        schema = load_schema()
        missing = set(new_behavior_map()) - set(schema["properties"])
        assert not missing, f"emitted but undeclared: {sorted(missing)}"

    def test_limits_def_matches_to_dict(self):
        """The limits block references a Limits $def whose property set
        equals Limits.to_dict() output (conditionals populated)."""
        from hypergumbo_core.limits import Limits

        schema = load_schema()
        assert schema["properties"]["limits"].get("$ref") == "#/$defs/Limits"
        limits_def = schema["$defs"]["Limits"]
        lim = Limits(
            max_tier_applied=2,
            max_files_per_analyzer=10,
            test_files_excluded=True,
            partial_results_reason="one or more passes crashed; results are partial",
            # The diagnostic reporting lists are conditional (omitted when
            # empty), so populate them for the fully-populated comparison
            # (INV-virik).
            truncated_files=["big.py"],
            skipped_languages=["haskell"],
        )
        lim.add_failed_file(path="broken.py", reason="SyntaxError", analyzer="python")
        lim.add_tier_filtered_file("dist/bundle.min.js")
        assert set(lim.to_dict()) == set(limits_def["properties"])

    def test_limits_block_validates_real_output(self):
        """A fully-populated Limits.to_dict() validates against the $def."""
        from hypergumbo_core.limits import Limits

        schema = load_schema()
        lim = Limits(
            max_tier_applied=2,
            max_files_per_analyzer=10,
            test_files_excluded=True,
        )
        lim.add_failed_file("a.py", "boom", "python")
        lim.add_skipped_language("cobol")
        lim.add_truncated_file("big.py", 10_000_000, "too large")
        lim.add_classification_failure("weird.py", "outside repo")
        lim.add_ambiguous_path("vendor/x.py", 3, "vendored?")
        validator = make_validator(schema, "Limits")
        validator.validate(lim.to_dict())

    def test_supply_chain_summary_has_no_phantom_by_tier(self):
        """supply_chain_summary must not declare a `by_tier` wrapper the
        producer never emits — `_compute_supply_chain_summary` keys tiers
        (first_party / internal_dep / external_dep, plus derived_skipped) at the
        top level, each carrying {files, symbols} (external_dep also an
        `ecosystem` sub-bucket). (WI-vafid)"""
        schema = load_schema()
        scs = schema["properties"]["supply_chain_summary"]
        assert "by_tier" not in scs.get("properties", {}), (
            "phantom by_tier wrapper: producer emits tier names at the top level"
        )
        # A real producer-shaped summary validates against the declared schema.
        real = {
            "first_party": {"files": 3, "symbols": 10},
            "internal_dep": {"files": 0, "symbols": 0},
            "external_dep": {
                "files": 1, "symbols": 2, "ecosystem": {"stdlib": 2},
            },
            "derived_skipped": {"files": 0, "paths": []},
            "installed_deps_skipped": {
                "dirs": 1, "packages": 81,
                "entries": [{
                    "path": "deps", "ecosystem": "Mix", "packages": 81,
                    "traced": [],
                }],
            },
            "generated_output_skipped": {
                "dirs": 1, "entries": [{"path": "target", "tool": "Cargo build"}],
            },
            "vendored_analysed": {
                "dirs": 1,
                "entries": [{"path": "a/vendor", "languages": ["c"], "files": 4}],
            },
        }
        jsonschema.Draft202012Validator(scs).validate(real)
        # ADR-0004 point 3a (WI-pasan): the vendored bucket's shape is pinned.
        bad = dict(real, vendored_analysed={"dirs": 1, "entries": [{"path": "x"}]})
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.Draft202012Validator(scs).validate(bad)
        # ADR-0004 point 7: the generated-output bucket's shape is pinned too.
        bad = dict(real, generated_output_skipped={"dirs": 1, "entries": [{"path": "x"}]})
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.Draft202012Validator(scs).validate(bad)
        # ADR-0004 §"Installed dependency source": the bucket's shape is pinned,
        # not just its name.
        real["installed_deps_skipped"] = {"dirs": 1, "packages": 1}
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.Draft202012Validator(scs).validate(real)

    def test_metrics_edge_confidence_validates_and_states_scope(self):
        """The edge-confidence distribution block validates against its
        declared schema (populated and empty), and both confidence summaries
        say they are over EDGES (nodes carry no confidence). (WI-zimor)"""
        from hypergumbo_core.metrics import compute_metrics

        schema = load_schema()
        props = schema["properties"]["metrics"]["properties"]
        dist_schema = props["edge_confidence"]
        populated = compute_metrics(
            [], [{"confidence": 0.4}, {"confidence": 0.85}, {"confidence": 0.85}],
        )["edge_confidence"]
        empty = compute_metrics([], [])["edge_confidence"]
        validator = jsonschema.Draft202012Validator(dist_schema)
        validator.validate(populated)
        validator.validate(empty)
        # A malformed histogram (non-integer count) is rejected: the schema
        # pins the shape, not just the key name.
        with pytest.raises(jsonschema.ValidationError):
            validator.validate({"histogram": {"0.40": "3"}, "median": 0.4})
        assert "edge" in props["avg_confidence"]["description"].lower()
        assert "edge" in dist_schema["description"].lower()

    def test_metrics_properties_match_compute_metrics(self):
        """The metrics block's property set equals compute_metrics() output."""
        from hypergumbo_core.metrics import compute_metrics

        schema = load_schema()
        metrics_props = schema["properties"]["metrics"]["properties"]
        metrics = compute_metrics(
            [{"id": "n1", "language": "python", "path": "a.py", "kind": "function",
              "supply_chain": {"tier_name": "first_party"}}],
            [{"src": "n1", "dst": "n2", "confidence": 0.9}],
            profile={"languages": {"python": {"files": 1}}},
        )
        # ``repository`` and ``scope`` are a view's keys (WI-lokuj, WI-kojof):
        # the full map has neither.
        assert set(metrics) == set(metrics_props) - {"repository", "scope"}
        # debug sub-block keys declared too
        debug_props = metrics_props["debug"]["properties"]
        assert set(metrics["debug"]) <= set(debug_props)
        # A view's block is declared key for key as well.
        from hypergumbo_core.metrics import view_metrics
        view = view_metrics([], [], metrics)
        assert set(view) <= set(metrics_props)
        assert "repository" in view
        assert view["scope"] == "view"
        assert set(view["repository"]) == set(
            metrics_props["repository"]["properties"])

    def test_feature_def_matches_slice_result(self):
        """features[] items reference a Feature $def whose property set
        equals SliceResult.to_dict() output (conditionals populated)."""
        from hypergumbo_core.slice import SliceQuery, SliceResult

        schema = load_schema()
        assert (
            schema["properties"]["features"]["items"].get("$ref")
            == "#/$defs/Feature"
        )
        feature_def = schema["$defs"]["Feature"]
        result = SliceResult(
            entry_nodes=["n1"],
            node_ids={"n1", "n2"},
            edge_ids={"e1"},
            query=SliceQuery(
                entrypoint="main",
                max_tier=2,
                language="python",
                hub_threshold=50,
                exclude_imports=True,
                dataflow=True,
            ),
            limits_hit=["hop_limit"],
            # slice_graph sizes every limit it names (WI-mibuj).
            limits_detail={"hop_limit": {"cap": 1, "nodes_omitted": 1}},
            node_depths={"n1": 0},
            node_tiers={"n1": 1},
            admission_stats={"admitted_writer_src": 1},
        )
        feature = result.to_dict()
        assert set(feature) == set(feature_def["properties"])
        # the nested query shape is pinned via the SliceQuery $def
        assert set(feature["query"]) <= set(
            schema["$defs"]["SliceQuery"]["properties"]
        )
        validator = make_validator(schema, "Feature")
        validator.validate(feature)

    def test_validation_report_block(self):
        """validation_report carries schema_version, violations
        ($ref ValidationViolation matching asdict output), and
        violations_by_class."""
        from dataclasses import asdict

        from types import SimpleNamespace

        from hypergumbo_core.spec_validator import (
            ValidationViolation,
            build_validation_report,
            compute_name_slot_stats,
        )

        schema = load_schema()
        vr_props = schema["properties"]["validation_report"]["properties"]
        assert set(vr_props) == {
            "schema_version", "violations", "violations_by_class",
            "wired_checks", "stable_id_stats", "name_slot_stats",
        }
        assert (
            vr_props["violations"]["items"].get("$ref")
            == "#/$defs/ValidationViolation"
        )
        violation = ValidationViolation(
            severity="warning",
            validator_class="cross_field",
            message="m",
        )
        vv_def = schema["$defs"]["ValidationViolation"]
        assert set(asdict(violation)) == set(vv_def["properties"])
        report = build_validation_report([violation])
        # full report validates against the top-level property schema
        sub = {"$ref": f"{schema['$id']}#/properties/validation_report"}
        resource = Resource.from_contents(
            schema, default_specification=DRAFT202012,
        )
        registry = Registry().with_resource(schema["$id"], resource)
        jsonschema.Draft202012Validator(sub, registry=registry).validate(report)
        # a populated name_slot_stats block validates too (ADR-0036 Ruling 1)
        stats = compute_name_slot_stats([SimpleNamespace(
            id="javascript:a.js:1-2:_cb_map@1:function", name="_cb_map",
            kind="function", origin=["javascript"], language="javascript",
        )])
        assert stats["by_producer"]
        jsonschema.Draft202012Validator(sub, registry=registry).validate(
            build_validation_report([violation], name_slot_stats=stats)
        )

    def test_reproducibility_context_block(self):
        """reproducibility_context's schema matches the builder output."""
        from hypergumbo_core.schema import build_reproducibility_context

        schema = load_schema()
        rc_props = schema["properties"]["reproducibility_context"]["properties"]
        rc = build_reproducibility_context()
        assert set(rc) | {"byte_reproducible"} == set(rc_props)
        flagged = build_reproducibility_context(byte_reproducible=True)
        assert set(flagged) == set(rc_props)
        captured_props = rc_props["captured"]["properties"]
        assert set(rc["captured"]) <= set(captured_props)

    def test_repro_implications_reference_capturable_fields(self):
        """The implications text must only direct consumers at fields the
        behavior map actually carries: captured.* keys or the explicit
        analysis_runs[].pass_version pointer -- never a
        captured.pass_versions key, which captured does not carry."""
        from hypergumbo_core.schema import build_reproducibility_context

        rc = build_reproducibility_context()
        implications = rc["implications"]
        assert "pass_versions" not in implications, (
            "implications references 'pass_versions' which captured never "
            "carries; point at analysis_runs[].pass_version instead"
        )
        assert "analysis_runs[].pass_version" in implications
        for named in ("hypergumbo_version", "python_version"):
            assert named in rc["captured"]


class TestRegisteredMetaKeysAreDocumented:
    """The schema documents its own registered vocabulary (WI-zisig / WI-zamum).

    ``axis_meta_keys.META_KEYS`` is the registry of every meta key hypergumbo
    emits. The schema's ``meta`` blocks derive their documented keys from that
    registry rather than hand-listing them, which drifts; otherwise a consumer
    reading ``docs/schema.json`` could not learn that registered, emitted keys
    such as ``resolution_quality`` or ``channel`` exist.

    These are ratchets, not one-off assertions: registering a new key without
    regenerating the schema fails here.
    """

    def _meta_props(self, schema: dict, defn: str) -> dict:
        return (
            schema["$defs"][defn]["properties"]["meta"].get("properties") or {}
        )

    @pytest.mark.parametrize(
        "defn,axis_name",
        [("Edge", "AXIS_EDGE_META"), ("Symbol", "AXIS_SYMBOL_META")],
    )
    def test_every_registered_meta_key_is_documented(
        self, defn: str, axis_name: str
    ) -> None:
        from hypergumbo_core import axis_meta_keys as amk

        axis = getattr(amk, axis_name)
        registered = {spec.name for spec in amk.meta_keys_on_axis(axis)}
        assert registered, f"{axis_name} registry is empty — vacuous assertion"

        documented = set(self._meta_props(load_schema(), defn))
        missing = sorted(registered - documented)
        assert not missing, (
            f"{defn}.meta does not document registered {axis_name} key(s): "
            f"{missing}. The schema's meta properties are derived from the "
            f"registry by generate_schema_lib.registry_meta_properties; run "
            f"./scripts/generate-schema after registering a key (WI-zisig)."
        )

    def test_meta_blocks_stay_open_so_documenting_cannot_constrain(self) -> None:
        """The documented keys must not become a closed whitelist.

        Entries are description-only and ``additionalProperties`` stays open on
        purpose: ``MetaKeySpec`` records no type, and the values are genuinely
        mixed (``refresh``/``disambiguation_fallback`` are booleans,
        ``referring_paths`` is a list, most are strings). Emitting a type — or
        closing the object — would turn a documentation fix into a wrong
        constraint that rejects valid maps.
        """
        # Hand-curated entries carry real per-key knowledge (evidence_type
        # ships the ADR-0028 axiom plus the x-axis-of-values map). They are
        # allowed to constrain; the point of this guard is that the
        # REGISTRY-DERIVED entries must not.
        curated = {"evidence_type", "evidence_lang"}
        schema = load_schema()
        for defn in ("Edge", "Symbol"):
            meta = schema["$defs"][defn]["properties"]["meta"]
            assert meta.get("additionalProperties") is not False, (
                f"{defn}.meta closed additionalProperties; the registry does not "
                f"enumerate every emitted key and carries no types, so closing "
                f"it would reject valid maps."
            )
            derived = {
                name: prop
                for name, prop in (meta.get("properties") or {}).items()
                if name not in curated
            }
            assert derived, f"{defn}.meta has no registry-derived entries"
            for name, prop in derived.items():
                assert "type" not in prop, (
                    f"{defn}.meta.{name} declares a type the MetaKeySpec "
                    f"registry cannot support (it records no type, and values "
                    f"are mixed str/bool/list). Keep entries description-only."
                )
