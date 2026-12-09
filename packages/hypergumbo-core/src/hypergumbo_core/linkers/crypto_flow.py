# SPDX-License-Identifier: AGPL-3.0-or-later
"""Protocol linker: crypto-flow for detecting encryption/decryption boundary crossings.

Detects data-mediated coupling through cryptographic APIs where key material
flows between derivation, encryption, and decryption sites across files.
Creates ``data_flows_to`` edges (tagged ``meta.detection_pattern="crypto_api"``)
enabling ``slice --dataflow`` to trace through encryption boundaries. (The
bespoke ``crypto_flow`` type was folded onto ``data_flows_to`` per the
audit-findings 0014 consolidation.)

Two API surfaces are covered:

**WebCrypto API (JavaScript/TypeScript):**
- Write (produce ciphertext/keys): ``crypto.subtle.encrypt()``,
  ``crypto.subtle.deriveKey()``, ``crypto.subtle.deriveBits()``,
  ``crypto.subtle.importKey()``, ``crypto.subtle.generateKey()``,
  ``crypto.subtle.wrapKey()``
- Read (consume ciphertext/keys): ``crypto.subtle.decrypt()``,
  ``crypto.subtle.unwrapKey()``, ``crypto.subtle.exportKey()``

**Rust crypto crates (hkdf, aes-gcm, aes-gcm-siv, chacha20poly1305):**
- Write (produce key material/ciphertext): ``Hkdf::new()``,
  ``Aes256Gcm::new()``, ``Aes256GcmSiv::new()``, ``ChaCha20Poly1305::new()``,
  ``.encrypt()``, ``.encrypt_in_place()``
- Read (consume key material/ciphertext): ``.expand()``,
  ``.decrypt()``, ``.decrypt_in_place()``

How it works
------------
The file list is the set of paths of JavaScript/TypeScript/Rust symbols
already in the graph. Each file is checked for a crypto keyword
(``crypto.subtle``; ``Hkdf`` / ``Aes256Gcm`` / ``encrypt`` / ... for Rust) in
the RAW text before anything is parsed (WI-kakov): most files cannot match,
and parsing them first never finished on nextjs. Survivors go through
``mask_doc_regions``, which blanks comments and docstrings so a crypto call
mentioned only in prose is not a site, then the keyword test runs again and
the per-line patterns run on the masked text.

Every write site is paired with every read site of the same API surface
(webcrypto or rust_crypto) in a DIFFERENT file; a write/read pair in one
file is not cross-component coupling and is skipped. Each paired site
becomes a synthetic ``function`` symbol (``framework_role`` ``crypto_producer``
or ``crypto_consumer``, ``protocol_origin="crypto_flow"``) so the edge has
endpoints, and the edge carries confidence 0.75. The run's
``silence_reason`` comes from ``silence_reason_for_candidates`` over the sites
found, so a silent run says whether no crypto call was seen or calls were
seen but nothing paired.

Why This Design
---------------
Applications with layered encryption (like PlazaFlow's three-tier DEK model
via HKDF→AES-GCM) often split key derivation and encryption/decryption across
modules. Standard call-graph analysis cannot connect these — the key material
flows through variables, not direct calls. This linker creates explicit edges
between crypto API call sites, so an agent asking "why can't a visitor read
navigation data?" can trace the key derivation chain.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from ..analyze.base import make_symbol_id, mint_stand_in_fingerprint
from ..ir import AnalysisRun, Edge, PASS_VERSION, Span, Symbol, make_pass_id
from ._text_filters import (
    js_ts_language_from_path,
    mask_doc_regions,
    read_source_text,
)
from .registry import (
    LinkerActivation,
    LinkerContext,
    LinkerResult,
    register_linker,
)
from ..pass_silence import silence_reason_for_candidates

if TYPE_CHECKING:
    pass

PASS_ID = make_pass_id("crypto-flow-linker")

# Languages supported by this linker
_CRYPTO_LANGUAGES = ("javascript", "typescript", "rust")

# ---- WebCrypto API patterns (JS/TS) ----

# Writes: operations that produce key material or ciphertext
# Group 1: the specific SubtleCrypto method name
_WEBCRYPTO_WRITE_PATTERN = re.compile(
    r"""crypto\.subtle\.(encrypt|deriveKey|deriveBits|importKey|generateKey|wrapKey)\s*\(""",
)

# Reads: operations that consume ciphertext or export key material
_WEBCRYPTO_READ_PATTERN = re.compile(
    r"""crypto\.subtle\.(decrypt|unwrapKey|exportKey)\s*\(""",
)

# ---- Rust crypto crate patterns ----

# Writes: HKDF init, AEAD cipher init, encrypt operations
_RUST_CRYPTO_WRITE_PATTERN = re.compile(
    r"""(?:"""
    r"""Hkdf(?:::<[^>]+>)?::new\s*\("""           # hkdf::Hkdf::<Sha256>::new(...)
    r"""|"""
    r"""(?:Aes256Gcm(?:Siv)?|ChaCha20Poly1305)::new\s*\("""  # AEAD cipher init
    r"""|"""
    r"""\.encrypt(?:_in_place)?\s*\("""            # cipher.encrypt(...) or encrypt_in_place
    r""")""",
)

# Reads: HKDF expand, AEAD decrypt operations
_RUST_CRYPTO_READ_PATTERN = re.compile(
    r"""(?:"""
    r"""\.expand\s*\("""                           # hkdf.expand(...)
    r"""|"""
    r"""\.decrypt(?:_in_place)?\s*\("""            # cipher.decrypt(...) or decrypt_in_place
    r""")""",
)

# Quick bailout keywords — if none present, skip file
_BAILOUT_JS = ("crypto.subtle",)
_BAILOUT_RUST = ("Hkdf", "Aes256Gcm", "ChaCha20Poly1305", "encrypt", "decrypt", ".expand(")

# Channel names for Rust write patterns
_RUST_WRITE_CHANNELS = {
    "Hkdf": "hkdf_new",
    "Aes256Gcm": "aead_new",
    "Aes256GcmSiv": "aead_new",
    "ChaCha20Poly1305": "aead_new",
    "encrypt_in_place": "aead_encrypt",
    "encrypt": "aead_encrypt",
}

# Channel names for Rust read patterns
_RUST_READ_CHANNELS = {
    "expand": "hkdf_expand",
    "decrypt_in_place": "aead_decrypt",
    "decrypt": "aead_decrypt",
}


@dataclass
class CryptoSite:
    """A source location where a crypto API call was detected."""

    kind: str       # "write" or "read"
    channel: str    # API method name (e.g., "encrypt", "hkdf_new")
    file_path: str  # relative path
    line: int       # 1-indexed
    api: str        # "webcrypto" or "rust_crypto"


def _scan_file_for_crypto_patterns(
    file_path: Path,
    rel_path: str,
    language: str,
) -> list[CryptoSite]:
    """Scan a source file for crypto API patterns.

    Detects WebCrypto API calls in JS/TS files and Rust crypto crate calls
    in .rs files. Returns CryptoSite objects for each detected pattern.
    """
    try:
        raw = read_source_text(file_path, errors="replace")
    except OSError:  # pragma: no cover
        return []

    is_js_ts = language in ("javascript", "typescript")
    is_rust = language == "rust"

    # Quick bailout, on the RAW text and BEFORE the tree-sitter mask
    # (WI-kakov). Masking only removes text, so a keyword absent from the raw
    # file is absent from the masked one and the verdict is unchanged; the
    # parse is skipped for every file that cannot match. Masking first cost
    # a full parse + walk of every JS/TS/Rust file, including binary assets
    # js-module-linker labels javascript, and never finished on nextjs.
    if is_js_ts and not any(kw in raw for kw in _BAILOUT_JS):
        return []
    if is_rust and not any(kw in raw for kw in _BAILOUT_RUST):
        return []
    content = mask_doc_regions(
        raw, language, cache_key=(str(file_path), language),
    )
    # A keyword seen only in a comment or docstring is masked away here.
    if is_js_ts and not any(kw in content for kw in _BAILOUT_JS):
        return []
    if is_rust and not any(kw in content for kw in _BAILOUT_RUST):
        return []

    sites: list[CryptoSite] = []
    lines = content.split("\n")

    for i, line_text in enumerate(lines):
        line_num = i + 1

        if is_js_ts:
            # WebCrypto write patterns
            for m in _WEBCRYPTO_WRITE_PATTERN.finditer(line_text):
                sites.append(CryptoSite(
                    kind="write", channel=m.group(1),
                    file_path=rel_path, line=line_num, api="webcrypto",
                ))

            # WebCrypto read patterns
            for m in _WEBCRYPTO_READ_PATTERN.finditer(line_text):
                sites.append(CryptoSite(
                    kind="read", channel=m.group(1),
                    file_path=rel_path, line=line_num, api="webcrypto",
                ))

        elif is_rust:
            # Rust crypto write patterns
            for m in _RUST_CRYPTO_WRITE_PATTERN.finditer(line_text):
                matched = m.group(0)
                # Determine channel from matched text
                channel = "aead_encrypt"  # default
                for key, ch in _RUST_WRITE_CHANNELS.items():
                    if key in matched:
                        channel = ch
                        break
                sites.append(CryptoSite(
                    kind="write", channel=channel,
                    file_path=rel_path, line=line_num, api="rust_crypto",
                ))

            # Rust crypto read patterns
            for m in _RUST_CRYPTO_READ_PATTERN.finditer(line_text):
                matched = m.group(0)
                channel = "aead_decrypt"  # default
                for key, ch in _RUST_READ_CHANNELS.items():
                    if key in matched:
                        channel = ch
                        break
                sites.append(CryptoSite(
                    kind="read", channel=channel,
                    file_path=rel_path, line=line_num, api="rust_crypto",
                ))

    return sites


def link_crypto_flow(
    repo_root: Path,
    symbols: list[Symbol],
) -> LinkerResult:
    """Link crypto write sites to crypto read sites across files.

    Creates ``data_flows_to`` edges (``meta.detection_pattern="crypto_api"``)
    between encryption/key-derivation sites (writers) and decryption/
    key-extraction sites (readers) in different files within the same API
    surface.

    Args:
        repo_root: Repository root path.
        symbols: All symbols from all analyzers.

    Returns:
        LinkerResult with ``data_flows_to`` edges
        (``meta.ref_construct="crypto"``) and synthetic symbols.
    """
    start_time = time.time()
    run = AnalysisRun.create(pass_id=PASS_ID, version=PASS_VERSION)

    result_edges: list[Edge] = []
    result_symbols: list[Symbol] = []

    # Collect unique file paths for crypto-capable languages
    seen_paths: set[str] = set()
    file_paths: list[tuple[Path, str, str]] = []  # (abs, rel, language)
    for sym in symbols:
        if sym.language not in _CRYPTO_LANGUAGES:
            continue
        if sym.path in seen_paths:  # pragma: no cover
            continue
        seen_paths.add(sym.path)
        abs_path = Path(sym.path)
        if not abs_path.is_absolute():
            abs_path = repo_root / sym.path
        file_paths.append((abs_path, sym.path, sym.language))

    # Scan all files for crypto patterns
    all_writes: list[CryptoSite] = []
    all_reads: list[CryptoSite] = []

    for abs_path, rel_path, language in file_paths:
        if not abs_path.exists():
            continue
        sites = _scan_file_for_crypto_patterns(abs_path, rel_path, language)
        for site in sites:
            if site.kind == "write":
                all_writes.append(site)
            else:
                all_reads.append(site)

    if not all_writes or not all_reads:
        run.duration_ms = int((time.time() - start_time) * 1000)
        # This branch fires for TWO unrelated reasons: nothing found at
        # all, or one side found and the other absent. Only the first is
        # an absent construct -- in the second the construct IS present
        # and merely unpaired, and claiming otherwise would put a fresh
        # false claim in the axis declared to cure false claims.
        run.silence_reason = silence_reason_for_candidates(
            all_writes + all_reads)
        return LinkerResult(edges=[], symbols=[], run=run)

    # Match writers to readers by API surface
    seen_edges: set[tuple[str, int, str, int]] = set()
    seen_sym_ids: set[str] = set()

    for write in all_writes:
        for read in all_reads:
            # Same file is not cross-component coupling
            if write.file_path == read.file_path:
                continue

            # Match by API surface: webcrypto↔webcrypto, rust_crypto↔rust_crypto
            if write.api != read.api:
                continue

            dedup = (write.file_path, write.line, read.file_path, read.line)
            if dedup in seen_edges:  # pragma: no cover
                continue
            seen_edges.add(dedup)

            # WI-dovog: each site carries ITS OWN file's language (ADR-0031
            # Class B via js_ts_language_from_path). The single `lang` taken
            # from the WRITE site's api kind minted `typescript:` ids for every
            # .js site and gave a .ts read the write's language.
            pub_lang = js_ts_language_from_path(Path(write.file_path)) if write.api == "webcrypto" else "rust"
            sub_lang = js_ts_language_from_path(Path(read.file_path)) if read.api == "webcrypto" else "rust"
            # ADR-0036 Ruling 2: the kind slot is the Symbol's kind. The role
            # used to sit there; it is in the NAME, ``crypto_producer:<op>``,
            # and the name is the name slot (Ruling 1; the operation itself is
            # ``meta["channel"]``), so a producer and a consumer on one line,
            # or a stand-in and a one-line ``encrypt`` function the analyzer
            # declared, keep distinct ids.
            pub_name = f"crypto_producer:{write.channel}"
            sub_name = f"crypto_consumer:{read.channel}"
            pub_id = make_symbol_id(
                pub_lang, write.file_path, write.line, write.line,
                pub_name, "function",
            )
            sub_id = make_symbol_id(
                sub_lang, read.file_path, read.line, read.line,
                sub_name, "function",
            )

            if pub_id not in seen_sym_ids:
                seen_sym_ids.add(pub_id)
                # ADR-0031 Class B: synthetic stand-in for a crypto-flow
                # producer. Was CONDITIONAL-LITERAL ("typescript" or "rust"
                # based on write.api). The conditional value remains as
                # discovery_language (it IS the host language of the API
                # family); protocol_origin classifies the crypto family.
                result_symbols.append(Symbol(
                    id=pub_id,
                    stable_id=None,
                    shape_id=None,
                    display_label=f"crypto.{write.channel}",  # ADR-0032
                    fingerprint=mint_stand_in_fingerprint(pub_id),
                    # ADR-0027 Phase 3 / audit-findings 0013: framework-role
                    # leak.
                    kind="function",
                    name=pub_name,
                    path=write.file_path,
                    language=None,
                    discovery_language=pub_lang,
                    protocol_origin="crypto_flow",
                    span=Span(
                        start_line=write.line, end_line=write.line,
                        start_col=0, end_col=0,
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta={
                        "crypto_api": write.api,
                        "channel": write.channel,
                        "framework_role": "crypto_producer",
                    },
                    supply_chain_tier=1,
                    supply_chain_reason=f"crypto {write.api} producer",
                ))

            if sub_id not in seen_sym_ids:
                seen_sym_ids.add(sub_id)
                # ADR-0031 Class B: synthetic stand-in for a crypto-flow
                # consumer.
                result_symbols.append(Symbol(
                    id=sub_id,
                    stable_id=None,
                    shape_id=None,
                    display_label=f"crypto.{read.channel}",  # ADR-0032
                    fingerprint=mint_stand_in_fingerprint(sub_id),
                    # ADR-0027 Phase 3 / audit-findings 0013: framework-role
                    # leak.
                    kind="function",
                    name=sub_name,
                    path=read.file_path,
                    language=None,
                    discovery_language=sub_lang,
                    protocol_origin="crypto_flow",
                    span=Span(
                        start_line=read.line, end_line=read.line,
                        start_col=0, end_col=0,
                    ),
                    origin=PASS_ID,
                    origin_run_id=run.execution_id,
                    meta={
                        "crypto_api": read.api,
                        "channel": read.channel,
                        "framework_role": "crypto_consumer",
                    },
                    supply_chain_tier=1,
                    supply_chain_reason=f"crypto {read.api} consumer",
                ))

            # ADR-0028 Phase 3 / audit-findings 0014: pattern-detection leak.
            # crypto_api_pattern is a pattern shape, not a framework — fold
            # uses meta["detection_pattern"]="crypto_api".
            result_edges.append(Edge.create(
                src=pub_id,
                dst=sub_id,
                edge_type="data_flows_to",
                line=write.line,
                confidence=0.75,
                origin=PASS_ID,
                origin_run_id=run.execution_id,
                evidence_type="ast_call_direct",
                data_direction="src_to_dst",
                channel=write.channel,
                meta={"detection_pattern": "crypto_api", "ref_construct": "crypto"},
                # derived-from consumed-none: both site nodes are minted from a file scan and joined
                #   on the API string
                derived_from=[],
            ))

    run.duration_ms = int((time.time() - start_time) * 1000)
    # Reached only PAST the bail, so both sides were non-empty: candidates
    # found, no pair matched.
    run.silence_reason = silence_reason_for_candidates(all_writes + all_reads)

    return LinkerResult(
        edges=result_edges, symbols=result_symbols, run=run,
    )


@register_linker(
    "crypto-flow-linker",
    priority=86,  # After framework linkers, near Yjs linker
    activation=LinkerActivation(always=True),
    requirements=[],
    # CNF (WI-zujan): the linker has no glob of its own -- every file it scans
    # is the path of a ``ctx.symbols`` entry in ``_CRYPTO_LANGUAGES``, so the
    # passes emitting those languages are a structural requirement: without
    # them the file list is empty. javascript covers typescript; javascript and
    # rust have two producers each. The ten-language clause this replaced described the world.
    depends_on=[["javascript", "rust", "rust_analyzer", "scip_typescript"]],
)
def crypto_flow_linker(ctx: LinkerContext) -> LinkerResult:
    """Run the crypto-flow linker."""
    return link_crypto_flow(ctx.repo_root, ctx.symbols)
