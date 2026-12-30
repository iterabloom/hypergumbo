# SPDX-License-Identifier: AGPL-3.0-or-later
"""The verdicts on Intl, the library's helper interfaces and the DOM types.

With a type backend on, a call on a value of a built-in type names the type
as its module, and a module nobody read withholds verify-claims' all-clear.
Each name here was read (``docs/surveys/javascript-builtin-and-dom-type-io-
verdicts.md``) and is either GRANTED, with a row for each member that crosses
a boundary, or WITHHELD, with its reason in the catalogue's own comment.

Pinned:

- every granted name is granted, for JavaScript and TypeScript alike, and a
  grant is of that name alone (``Intl`` does not vouch for ``Intl.Collator``);
- every withheld name is not granted, and the catalogue's "deliberately
  withheld" comment names it, so the reason is where a reader of the grants
  looks;
- the survey's table and the catalogue agree, name for name;
- the rows a grant rests on: the Intl service constructions read the host
  under both names a call can carry, ``DateTimeFormat.format`` reads the
  clock, a ``Storage`` is the store its globals are, and each has a control
  beside it that reads nothing.
"""
# covers: packages/hypergumbo-core/src/hypergumbo_core/io_primitives/javascript.yaml
from __future__ import annotations

import re
from pathlib import Path

import pytest

from hypergumbo_core.io_boundary import load_catalog

CATALOGUE = Path(load_catalog.__code__.co_filename).parent / "io_primitives" / "javascript.yaml"
SURVEY = (Path(__file__).resolve().parents[3] / "docs" / "surveys"
          / "javascript-builtin-and-dom-type-io-verdicts.md")

SERVICES = ("Collator DateTimeFormat DisplayNames DurationFormat ListFormat NumberFormat "
            "PluralRules RelativeTimeFormat Segmenter").split()
GRANTED = (
    "Intl Intl.Collator Intl.DateTimeFormat Intl.DisplayNames Intl.ListFormat Intl.Locale "
    "Intl.NumberFormat Intl.PluralRules Intl.RelativeTimeFormat Intl.Segmenter Intl.Segments "
    "Intl.SegmentIterator "
    "DisposableStack AsyncDisposableStack SuppressedError Disposable AsyncDisposable Iterable "
    "AsyncIterable ArrayLike ArrayBufferView ConcatArray IArguments TemplateStringsArray "
    "RegExpMatchArray RegExpExecArray RegExpIndicesArray PropertyDescriptor "
    "TypedPropertyDescriptor ProxyHandler PromiseWithResolvers ReadonlySetLike "
    "URL URLSearchParams TextDecoder TextDecoderCommon TextEncoder TextEncoderCommon "
    "AbortController AbortSignal Event UIEvent KeyboardEvent NodeList NodeListOf "
    "MutationObserver Storage localStorage sessionStorage CustomElementRegistry customElements"
).split()
WITHHELD = (
    "Function GeneratorFunction AsyncGeneratorFunction ImportMeta "
    "Node ParentNode ChildNode Element HTMLElement HTMLTextAreaElement Document DOMTokenList "
    "EventTarget XMLHttpRequest XMLHttpRequestUpload WebSocket Body Response Request Headers "
    "Blob ReadableStream ReadableStreamDefaultReader ReadableStreamDefaultController Worker "
    "SharedWorker MessagePort self window globalThis WebAssembly Intl.DurationFormat"
).split()


def _withheld_comment() -> str:
    text = CATALOGUE.read_text()
    start = text.index("  # DELIBERATELY WITHHELD, and why:\n  #   Function:")
    return text[start:text.index("  - module: Array\n", start)]


@pytest.mark.parametrize("language", ["javascript", "typescript"])
@pytest.mark.parametrize("module", GRANTED)
def test_a_name_read_and_granted(language: str, module: str) -> None:
    assert load_catalog(language).module_io_is_enumerated(module)


@pytest.mark.parametrize("language", ["javascript", "typescript"])
@pytest.mark.parametrize("module", WITHHELD)
def test_a_name_withheld_is_not_granted(language: str, module: str) -> None:
    assert not load_catalog(language).module_io_is_enumerated(module)


@pytest.mark.parametrize("module", [m for m in WITHHELD if m != "Intl.DurationFormat"])
def test_the_catalogue_says_why_each_is_withheld(module: str) -> None:
    """``Intl.DurationFormat`` is the one exception: it is not in the
    library the grants were read from, which its construction row says."""
    assert re.search(rf"(?<![\w.]){re.escape(module)}(?![\w])", _withheld_comment()), module


def test_a_grant_is_of_one_name() -> None:
    """Control: nothing is inferred from a prefix, in either direction."""
    catalog = load_catalog("javascript")
    assert catalog.module_io_is_enumerated("Intl")
    assert not catalog.module_io_is_enumerated("Intl.DurationFormat")
    assert not catalog.module_io_is_enumerated("Intl.Temporal")
    assert not catalog.module_io_is_enumerated("URL.prototype")


class TestTheSurveyAndTheCatalogueAgree:
    def _table(self) -> dict[str, str]:
        rows = re.findall(r"^\| `([^`]+)` \| (granted|withheld) \|", SURVEY.read_text(), re.M)
        assert len(rows) == len(dict(rows)), "a name twice in the table"
        return dict(rows)

    def test_every_name_of_this_file_has_its_verdict_there(self) -> None:
        table = self._table()
        assert {n for n, v in table.items() if v == "granted"} == set(GRANTED)
        assert {n for n, v in table.items() if v == "withheld"} == set(WITHHELD)

    def test_every_grant_dated_that_day_is_in_the_table(self) -> None:
        """The other direction: a grant added to the catalogue with that
        retrieval date and no verdict in the survey would be unexplained."""
        dated = set(re.findall(
            r'- module: (\S+)\n    completeness: complete\n    retrieved: "2026-12-30"',
            CATALOGUE.read_text()))
        assert dated == set(GRANTED)


class TestTheRowsTheIntlGrantsRestOn:
    @pytest.mark.parametrize("name", SERVICES)
    def test_a_service_construction_reads_the_host_under_either_name(self, name: str) -> None:
        """``Intl.<Type>`` as the syntax names a construction, ``Intl`` as a
        type backend names one and as a call without ``new`` is written."""
        catalog = load_catalog("javascript")
        for module in (f"Intl.{name}", "Intl"):
            found = catalog.lookup_with_module(name, module, call_construct="constructor")
            assert found is not None and found.boundary == "host_info_read", module
        called = catalog.lookup_with_module(name, "Intl", call_construct="function")
        assert called is not None and called.boundary == "host_info_read"

    @pytest.mark.parametrize("name", ["format", "formatToParts"])
    def test_a_date_format_with_no_argument_reads_the_clock(self, name: str) -> None:
        found = load_catalog("javascript").lookup_with_module(
            name, "Intl.DateTimeFormat", call_construct="method")
        assert found is not None and found.boundary == "host_info_read"

    @pytest.mark.parametrize(("module", "name", "construct"), [
        ("Intl.DateTimeFormat", "formatRange", "method"),
        ("Intl.DateTimeFormat", "resolvedOptions", "method"),
        ("Intl.NumberFormat", "format", "method"),
        ("Intl.RelativeTimeFormat", "format", "method"),
        ("Intl.Collator", "compare", "method"),
        ("Intl.Collator", "supportedLocalesOf", "method"),
        ("Intl.Locale", "maximize", "method"),
        ("Intl", "Locale", "constructor"),
        ("Intl", "getCanonicalLocales", "function"),
        ("Intl", "supportedValuesOf", "function"),
    ])
    def test_what_computes_on_what_was_captured_is_no_read(
            self, module: str, name: str, construct: str) -> None:
        assert load_catalog("javascript").lookup_with_module(
            name, module, call_construct=construct) is None


class TestTheRowsTheDomGrantsRestOn:
    @pytest.mark.parametrize(("name", "boundary"), [
        ("setItem", "browser_storage_write"), ("removeItem", "browser_storage_write"),
        ("clear", "browser_storage_write"),
        ("getItem", "browser_storage_read"), ("key", "browser_storage_read"),
    ])
    def test_a_storage_is_the_store_its_globals_are(self, name: str, boundary: str) -> None:
        catalog = load_catalog("typescript")
        found = catalog.lookup_with_module(name, "Storage", call_construct="method")
        assert found is not None and found.boundary == boundary
        on_global = catalog.lookup_with_module(name, "localStorage", call_construct="function")
        assert on_global is not None and on_global.boundary == boundary

    def test_the_two_attribute_rows(self) -> None:
        rows = {(p.module, p.name): p.boundary for p in load_catalog("javascript").primitives
                if p.kind == "attribute"}
        assert rows[("Storage", "length")] == "browser_storage_read"
        assert rows[("Event", "timeStamp")] == "host_info_read"

    @pytest.mark.parametrize(("module", "name"), [
        ("URL", "createObjectURL"), ("URLSearchParams", "get"), ("TextDecoder", "decode"),
        ("AbortSignal", "addEventListener"), ("AbortController", "abort"),
        ("Event", "preventDefault"), ("NodeListOf", "forEach"), ("MutationObserver", "observe"),
        ("CustomElementRegistry", "define"), ("DisposableStack", "defer"),
    ])
    def test_a_granted_type_s_other_members_cross_nothing(self, module: str, name: str) -> None:
        assert load_catalog("javascript").lookup_with_module(
            name, module, call_construct="method") is None
