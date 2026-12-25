# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tests for scripts/generate-security-md.

Verifies determinism (byte-identical output on consecutive runs) and
that the splice preserves the vulnerability-reporting content below
the sentinel block.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "generate-security-md"


def _load_script_module():
    loader = importlib.machinery.SourceFileLoader(
        "generate_security_md_under_test", str(SCRIPT_PATH),
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def test_check_mode_passes_on_committed_state() -> None:
    """When SECURITY.md matches the YAML, --check exits 0."""
    result = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--check"],
        capture_output=True, text=True, check=False,
    )
    # If this fails, the SECURITY.md committed in the repo is out of sync
    # with docs/hypergumbo.claims.yaml — regenerate via the script.
    assert result.returncode == 0, (
        f"SECURITY.md drifted from claims YAML.\nstderr: {result.stderr}"
    )


def test_first_time_insert_creates_sentinel_block(tmp_path: Path) -> None:
    """When SECURITY.md has no sentinel markers yet, the script
    inserts the generated block after the H1 title."""
    mod = _load_script_module()

    fresh = (
        "<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->\n"
        "# Security Policy\n"
        "\n"
        "## Reporting a Vulnerability\n"
        "\n"
        "Email security@example.com.\n"
    )
    generated_block = mod._render_full_generated_block({
        "claims": [],
    })
    spliced = mod._splice_into_security_md(fresh, generated_block)
    assert mod.BEGIN_MARKER in spliced
    assert mod.END_MARKER in spliced
    # Vulnerability-reporting content preserved.
    assert "Email security@example.com." in spliced
    # The H1 title remains.
    assert "# Security Policy" in spliced


def test_splice_replaces_existing_sentinel_block(tmp_path: Path) -> None:
    """When SECURITY.md already has a sentinel block, the script
    replaces it without touching surrounding content."""
    mod = _load_script_module()
    existing = (
        "# Security Policy\n\n"
        f"{mod.BEGIN_MARKER}\nOLD CONTENT\n{mod.END_MARKER}\n\n"
        "## Reporting\n\nEmail us.\n"
    )
    new_block = mod._render_full_generated_block({
        "claims": [{
            "id": "demo-claim",
            "text": "demo claim text",
            "constraint": {
                "taint_flow": {
                    "source_taint": "demo_source",
                    "prohibited_sink_zone": "demo_zone",
                },
            },
        }],
    })
    spliced = mod._splice_into_security_md(existing, new_block)
    assert "OLD CONTENT" not in spliced
    assert "demo-claim" in spliced
    # Surrounding content preserved.
    assert "## Reporting" in spliced
    assert "Email us." in spliced


def test_renders_with_no_claims(tmp_path: Path) -> None:
    """Generator survives an empty claims list (defensive)."""
    mod = _load_script_module()
    block = mod._render_full_generated_block({"claims": []})
    assert "(no claims declared)" in block
    assert mod.BEGIN_MARKER in block
    assert mod.END_MARKER in block


def test_idempotent_when_no_changes(tmp_path: Path, monkeypatch) -> None:
    """Running the script twice produces byte-identical SECURITY.md
    (and second run reports `(no changes)`)."""
    # Sandbox: copy the claims + SECURITY.md into tmp_path so we don't
    # touch the real repo state during the test.
    mod = _load_script_module()
    sec_path = tmp_path / "SECURITY.md"
    sec_path.write_text(
        "<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->\n"
        "# Security Policy\n\n## Reporting\n\nEmail us.\n",
        encoding="utf-8",
    )
    claims_path = tmp_path / "claims.yaml"
    claims_path.write_text(
        "claims:\n"
        "  - id: c1\n"
        "    text: example\n"
        "    constraint:\n"
        "      taint_flow:\n"
        "        source_taint: src\n"
        "        prohibited_sink_zone: zone\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "SECURITY_PATH", sec_path)
    monkeypatch.setattr(mod, "CLAIMS_PATH", claims_path)
    monkeypatch.setattr(sys, "argv", ["generate-security-md"])
    rc1 = mod.main()
    assert rc1 == 0
    first = sec_path.read_text(encoding="utf-8")
    rc2 = mod.main()
    assert rc2 == 0
    second = sec_path.read_text(encoding="utf-8")
    assert first == second


def test_check_mode_detects_drift(tmp_path: Path, monkeypatch) -> None:
    """When the YAML has changed but SECURITY.md hasn't, --check fails."""
    mod = _load_script_module()
    sec_path = tmp_path / "SECURITY.md"
    sec_path.write_text(
        "# Security Policy\n\nminimal\n", encoding="utf-8",
    )
    claims_path = tmp_path / "claims.yaml"
    claims_path.write_text(
        "claims:\n"
        "  - id: c1\n"
        "    text: example\n"
        "    constraint: {taint_flow: {source_taint: s, prohibited_sink_zone: z}}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(mod, "SECURITY_PATH", sec_path)
    monkeypatch.setattr(mod, "CLAIMS_PATH", claims_path)
    monkeypatch.setattr(sys, "argv", ["generate-security-md", "--check"])
    rc = mod.main()
    assert rc == 1


def test_missing_claims_yaml_errors(tmp_path: Path, monkeypatch) -> None:
    mod = _load_script_module()
    monkeypatch.setattr(mod, "CLAIMS_PATH", tmp_path / "missing.yaml")
    monkeypatch.setattr(sys, "argv", ["generate-security-md"])
    rc = mod.main()
    assert rc == 1


def test_missing_security_md_errors(tmp_path: Path, monkeypatch) -> None:
    mod = _load_script_module()
    claims_path = tmp_path / "c.yaml"
    claims_path.write_text("claims: []\n", encoding="utf-8")
    monkeypatch.setattr(mod, "CLAIMS_PATH", claims_path)
    monkeypatch.setattr(mod, "SECURITY_PATH", tmp_path / "missing.md")
    monkeypatch.setattr(sys, "argv", ["generate-security-md"])
    rc = mod.main()
    assert rc == 1


# ---------------------------------------------------------------------------
# WI-kozos: the audit must state WHICH execution context it covers.
#
# The entry-point claims declare python cmd_* handlers as sources, and the
# repo-content claims the analysed repository as seen by the installed CLI's
# discovery — the INSTALLED CLI's behaviour either way. The artifact was silent about every other way code in this
# repository runs, so a reader could take "hypergumbo's safety claims are
# checked by running hypergumbo against its own source" as a claim about the
# repository rather than about the shipped CLI. The smaller statement is the
# true one, and it is the one everything else here is built on.
# ---------------------------------------------------------------------------


def test_scope_section_is_generated() -> None:
    mod = _load_script_module()
    block = mod._render_full_generated_block({"claims": []})
    assert "### What this audit covers" in block


def test_scope_names_the_covered_context_explicitly() -> None:
    """'The installed CLI' is the whole point — it must be unmissable."""
    mod = _load_script_module()
    block = mod._render_full_generated_block({"claims": []})
    assert "installed CLI" in block


def test_scope_names_every_uncovered_context() -> None:
    """A scope statement that omits an uncovered context is worse than none:
    it reads as completeness. Each row here is a way code in this repo runs
    that the self-claims say nothing about."""
    mod = _load_script_module()
    block = mod._render_full_generated_block({"claims": []})
    for uncovered in ("conftest", "hooks", "CI", "build.rs"):
        assert uncovered in block, f"scope table omits {uncovered!r}"


def test_scope_states_that_conftest_runs_at_collection() -> None:
    """The pytest row is stronger than it looks and the wording must carry
    that: conftest executes at COLLECTION, so `pytest --collect-only` runs it
    with no test selected — before any selection logic could exclude it."""
    mod = _load_script_module()
    block = mod._render_full_generated_block({"claims": []})
    assert "collection" in block.lower()


def test_scope_discloses_that_test_sourced_flows_are_discarded() -> None:
    """WI-bifob discards test-sourced flows — right for the shipped-tool
    threat model, exactly backwards for 'is this repo safe to run tests in'.
    The artifact never said which model it served; now it must."""
    mod = _load_script_module()
    block = mod._render_full_generated_block({"claims": []})
    assert "threat model" in block.lower()


def test_scope_marks_the_md_txt_finding_as_configuration_not_structure() -> None:
    """Verified safe, but revocable by one line in pyproject.toml. Recording
    it as a structural guarantee would be the overclaim this section exists
    to prevent."""
    mod = _load_script_module()
    block = mod._render_full_generated_block({"claims": []})
    assert "configuration" in block.lower()


# ---------------------------------------------------------------------------
# WI-vumum: the independent I/O allowlist gate is named in SECURITY.md, with
# the sites it records as FINDINGS listed by tracker id — generated from the
# allowlist, so a finding added or cleared there cannot drift from this text.
# ---------------------------------------------------------------------------


def _allowlist(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "allow.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_independent_gate_section_names_the_script() -> None:
    mod = _load_script_module()
    block = mod._render_full_generated_block({"claims": []})
    assert "### Independent check: the I/O allowlist" in block
    assert "scripts/check-io-allowlist" in block
    assert "docs/hypergumbo.io-allowlist.yaml" in block


def test_independent_gate_lists_findings_from_the_allowlist(
        tmp_path: Path, monkeypatch) -> None:
    mod = _load_script_module()
    monkeypatch.setattr(mod, "IO_ALLOWLIST_PATH", _allowlist(tmp_path, (
        "version: 1\n"
        "modules:\n"
        "  pkg.a:\n"
        "    finding: INV-aaaa\n"
        "    sites:\n"
        "    - {function: f, primitive: subprocess.run, family: process, count: 2}\n"
        "  pkg.b:\n"
        "    sites:\n"
        "    - {function: g, primitive: '*.mkdir', family: fs_write, count: 1,\n"
        "       finding: INV-bbbb}\n"
        "    - {function: h, primitive: '*.mkdir', family: fs_write, count: 1}\n"
    )))
    text = "\n".join(mod._render_independent_gate_section())
    # Counts are deliberately NOT rendered (they move with every tracker
    # write and would make this file churn); families with no site are,
    # because that is a statement a reader can rely on.
    assert "call site(s)" not in text
    assert "code_exec" in text and "process" not in text.split("no site")[1]
    assert "INV-aaaa" in text and "pkg.a.f" in text
    assert "INV-bbbb" in text and "pkg.b.g" in text
    assert "pkg.b.h" not in text


def test_independent_gate_section_survives_missing_allowlist(
        tmp_path: Path, monkeypatch) -> None:
    mod = _load_script_module()
    monkeypatch.setattr(mod, "IO_ALLOWLIST_PATH", tmp_path / "missing.yaml")
    text = "\n".join(mod._render_independent_gate_section())
    assert "not found" in text


# ---------------------------------------------------------------------------
# The typed map's verdicts are read from the typed snapshot, not written by hand.
# ---------------------------------------------------------------------------

def test_typed_verdicts_that_all_agree_with_the_default_map_say_so() -> None:
    mod = _load_script_module()
    both = {"a": "confirmed_with_caveats", "b": "confirmed_with_caveats"}
    assert mod._typed_verdicts_phrase(both, both) == (
        "the typed map's verdicts, all ``confirmed_with_caveats`` as well,")


def test_typed_verdicts_that_agree_among_themselves_only_drop_as_well() -> None:
    mod = _load_script_module()
    typed = {"a": "confirmed_with_caveats", "b": "confirmed_with_caveats"}
    default = {"a": "confirmed_with_caveats", "b": "inconclusive"}
    assert mod._typed_verdicts_phrase(typed, default) == (
        "the typed map's verdicts, all ``confirmed_with_caveats``,")


def test_typed_verdicts_that_differ_are_counted_by_value() -> None:
    """The sentence was once fixed text saying "all ``confirmed_with_caveats``
    as well". With one typed verdict violated it must say so."""
    mod = _load_script_module()
    typed = {"a": "confirmed_with_caveats", "b": "violated", "c": "confirmed_with_caveats"}
    assert mod._typed_verdicts_phrase(typed, typed) == (
        "the typed map's verdicts (2 ``confirmed_with_caveats``, 1 ``violated``),")


def test_no_typed_snapshot_claims_nothing_about_its_verdicts() -> None:
    mod = _load_script_module()
    assert mod._typed_verdicts_phrase({}, {"a": "confirmed"}) == "the typed map's verdicts"


def test_the_typed_sentence_is_built_from_the_typed_snapshot(tmp_path, monkeypatch) -> None:
    mod = _load_script_module()
    typed = tmp_path / "typed.json"
    typed.write_text('{"a": {"verdict": "violated"}, "b": "confirmed_with_caveats"}')
    import yaml

    claims = yaml.safe_load(mod.CLAIMS_PATH.read_text(encoding="utf-8"))
    # Reach: on the committed snapshots the sentence is rendered at all.
    assert "the typed map's verdicts, all " in mod._render_full_generated_block(claims)
    monkeypatch.setattr(mod, "TYPED_VERDICTS_PATH", typed)
    block = mod._render_full_generated_block(claims)
    assert "(1 ``confirmed_with_caveats``, 1 ``violated``), are pinned in" in block
    monkeypatch.setattr(mod, "TYPED_VERDICTS_PATH", tmp_path / "absent.json")
    assert "the typed map's verdicts are pinned in" in mod._render_full_generated_block(claims)


def test_scope_says_the_social_commands_are_covered_and_the_relay_is_not() -> None:
    mod = _load_script_module()
    rows = [line for line in mod._render_scope_section() if line.startswith("| `hypergumbo")]
    social = next(r for r in rows if r.startswith("| `hypergumbo social"))
    relay = next(r for r in rows if r.startswith("| `hypergumbo-social-relay`"))
    assert social.endswith("| **yes** |") and "`social-*` claims" in social
    assert relay.endswith("| no |")
