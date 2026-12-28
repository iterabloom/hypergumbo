# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which catalogue families may be shared, and how an overlay is checked.

WHICH FAMILIES. Exactly the ones hypergumbo-core's registry marks
user-extensible: a ``user_channel`` in ``yaml_catalogs.YAML_CATALOGS``
(:func:`accepted_families`). The list is read from the registry, never kept
here, so a family that gains or loses its channel is accepted or refused with
no edit in this package. A test pins that every accepted family has a
validator below, so a newly extensible family fails loudly here instead of
being published unchecked.

HOW AN OVERLAY IS CHECKED. Through the family's OWN loader in core, the code
that will read the file once it is installed (:func:`validate_overlay`).
``dataflow_patterns`` is the exception: its loader has no per-file entry point,
so the file is read with core's ``read_catalogue_yaml`` and must name its
``language:``, and ``fields.py`` holds its rows to the shape that loader
requires. A second, hand-written schema here would drift from the loader and
pass files the loader refuses; asking the loader means a malformed overlay is
refused before it leaves the publisher's machine, and again before it reaches a
reader's catalogue home. Several of these readers are module-private in core (taint's
per-file loaders, function summaries' ``_read_summary_file``,
library_signatures' ``_rows_from``): they are the only per-file entry points
those families have, and the tests here call them for real, so a rename in core
fails this package's tests rather than passing a bad overlay.

WHAT A FILE MAY HOLD comes first (``fields.py``): the loaders accept any text
in most fields and quote what they refuse, so :func:`validate_overlay` runs the
field allowlist before the loader. The loader's own refusal is quoted only for
the author's own file (``own_file``, which ``publish`` passes). For a file
someone else wrote, the caller learns that it does not load and nothing the
file says: that message is output an AI agent may read. :func:`community_text`
is the one way from another person's payload to the text ``pull`` installs and
the experiment runs on. It checks the payload as signed, because a duplicate
key or an alias is gone once the text is re-emitted, and then the stamped text,
because that is what the loader will read.

THE TIER STAMP. :func:`stamp_community` rewrites an overlay so its top-level
``provenance:`` says ``community``. The loaders take a file's trust tier from
that line (ADR-0061 ruling 3): community rows can add a detection but never
count as examined, while a file with NO line counts as vouched for by the user.
Everything ``pull`` installs goes through this stamp, whatever the payload
claimed, so a network peer can never vouch on the reader's behalf. The overlay
is re-emitted from its parsed form, which also drops comments and any YAML
tags or anchors the author wrote; what lands on disk is plain data.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Callable, Dict, Mapping, Optional, Sequence, Tuple

import yaml
from hypergumbo_core.safety_zones import tmp_artifact_dir, tmp_artifact_write_bytes

__all__ = [
    "VALIDATORS",
    "OverlayError",
    "accepted_families",
    "community_text",
    "plain_data",
    "shipped_state_sha256",
    "shown_family",
    "stamp_community",
    "validate_overlay",
]

COMMUNITY = "community"


class OverlayError(ValueError):
    """An overlay is for a family that cannot be shared, or does not load."""


def accepted_families() -> Tuple[str, ...]:
    """The user-extensible families, from core's registry, sorted."""
    from hypergumbo_core.yaml_catalogs import YAML_CATALOGS

    return tuple(sorted(s.directory for s in YAML_CATALOGS if s.user_channel))


def shown_family(family: str) -> str:
    """``family`` as a message may print it: its name when it is one that can
    be shared, else a fixed phrase. A record states its family in words of the
    signer's own choosing, and this client accepts one it does not know."""
    return family if family in accepted_families() else "a family that cannot be shared"


def shipped_state_sha256(family: str) -> str:
    """The hash of the catalogue ``family`` ships in the installed hypergumbo-core.

    sha256 over one ``<relative path>\\0<file sha256>\\n`` line per shipped
    ``.yaml`` file, sorted by path. It is the default parent of an envelope
    (see ``envelope.py``): the catalogue state an overlay is written against.
    Two installs of the same core give the same hash.
    """
    import hypergumbo_core

    root = Path(hypergumbo_core.__file__).parent / family
    lines = sorted(
        f"{p.relative_to(root).as_posix()}\0{hashlib.sha256(p.read_bytes()).hexdigest()}\n"
        for p in root.rglob("*.yaml") if p.is_file())
    return hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()


def _names_its_target(data: Dict[str, object], key: str, path: Path) -> None:
    """A pulled file is installed under a name of its own, so the loader can
    only tell what it is for from ``key`` (``id:`` or ``language:``)."""
    from hypergumbo_core.yaml_catalogs import CatalogueError

    if not isinstance(data.get(key), str) or not data[key]:
        raise CatalogueError(
            f"{path}: a shared file must say what it is for with a '{key}:' line.")


def _frameworks(path: Path) -> None:
    from hypergumbo_core.framework_patterns import FrameworkPatternDef
    from hypergumbo_core.yaml_catalogs import read_catalogue_yaml

    data = read_catalogue_yaml(path, what="framework pattern file")
    _names_its_target(data, "id", path)
    FrameworkPatternDef.from_dict(data)


def _dataflow_patterns(path: Path) -> None:
    from hypergumbo_core.yaml_catalogs import read_catalogue_yaml

    # The loader reads only ``library_patterns`` from a user file
    # (dataflow._with_user_library_patterns) and refuses it unless it is a
    # list of mappings, which ``fields.check_fields`` has already required.
    _names_its_target(read_catalogue_yaml(path, what="dataflow pattern file"),
                      "language", path)


def _io_primitives(path: Path) -> None:
    from hypergumbo_core.io_boundary import load_overlay_catalog

    load_overlay_catalog(path)


def _taint_sources(path: Path) -> None:
    from hypergumbo_core.taint import _load_source_yaml

    _load_source_yaml(path)


def _taint_sinks(path: Path) -> None:
    from hypergumbo_core.taint import _load_sink_yaml

    _load_sink_yaml(path)


def _taint_sanitizers(path: Path) -> None:
    from hypergumbo_core.taint import _load_sanitizer_yaml

    _load_sanitizer_yaml(path)


def _function_summaries(path: Path) -> None:
    from hypergumbo_core.function_summaries import _read_summary_file

    _read_summary_file(path)


def _library_signatures(path: Path) -> None:
    from hypergumbo_core.library_signatures import _rows_from
    from hypergumbo_core.yaml_catalogs import read_catalogue_yaml

    _names_its_target(read_catalogue_yaml(path, what="library signature file"),
                      "language", path)
    for section in ("signatures", "package_variables", "tuple_returns", "member_types"):
        _rows_from(path, section)


#: family -> a check that raises when the file would not load.
VALIDATORS: Dict[str, Callable[[Path], None]] = {
    "frameworks": _frameworks,
    "dataflow_patterns": _dataflow_patterns,
    "io_primitives": _io_primitives,
    "taint_sources": _taint_sources,
    "taint_sinks": _taint_sinks,
    "taint_sanitizers": _taint_sanitizers,
    "function_summaries": _function_summaries,
    "library_signatures": _library_signatures,
}


def validate_overlay(family: str, text: str, *, own_file: bool = False,
                     applies_to: Optional[Sequence[Mapping[str, str]]] = None) -> None:
    """Raise :class:`OverlayError` unless ``text`` is a ``family`` overlay that
    may be shared (``fields.check_fields``, with the record's ``applies_to``
    when the caller has one) and loads.

    ``own_file`` says the person running this wrote ``text``: only then does the
    error carry the loader's message, which quotes the text it refuses, and
    the family's name when it is not one core knows.
    """
    from .fields import check_fields

    if family not in accepted_families():
        named = f"family {family!r}" if own_file else "a file of that family"
        raise OverlayError(f"{named} cannot be shared; shareable families: "
                           f"{', '.join(accepted_families())}")
    validator = VALIDATORS.get(family)
    if validator is None:  # pragma: no cover - pinned by test_every_family_has_a_validator
        raise OverlayError(f"no validator for family {family!r}")
    check_fields(family, text, applies_to)
    refusal: Optional[Exception] = None
    with tmp_artifact_dir(prefix="hg-social-") as tmp:
        path = Path(tmp) / "overlay.yaml"
        tmp_artifact_write_bytes(path, text.encode("utf-8"))
        try:
            validator(path)
        except Exception as exc:  # every loader refusal, whatever its type
            refusal = exc
    if refusal is None:
        return
    if own_file:
        raise OverlayError(f"{family} overlay does not load: {refusal}") from refusal
    # Raised outside the except block, so the loader's exception is not its context.
    raise OverlayError(f"{family} overlay does not load: its family's loader refuses it")


def community_text(family: str, payload: str,
                   applies_to: Optional[Sequence[Mapping[str, str]]] = None) -> str:
    """What ``pull`` installs for another person's ``payload``, checked
    (with the record's ``applies_to``, for a frameworks file that names its
    own package).

    Raises :class:`OverlayError`, whose message holds nothing of ``payload``.
    """
    validate_overlay(family, payload, applies_to=applies_to)
    text = stamp_community(payload)
    validate_overlay(family, text, applies_to=applies_to)
    return text


def _mapping(text: str) -> "Dict[str, object]":
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise OverlayError(f"overlay is not YAML ({exc})") from exc
    if not isinstance(data, dict):
        raise OverlayError("overlay is not a YAML mapping")
    return data


def plain_data(text: str) -> str:
    """``text`` re-emitted from its parsed form: the data and nothing else.

    What ``publish`` sends. Comments, blank lines, quoting style, anchors and
    tags exist only in the author's file, and a comment can hold a name, an
    email address or an internal path; none of them leaves the machine. Keys
    keep their order. Raises :class:`OverlayError` for a document that is not
    a mapping.
    """
    return str(yaml.safe_dump(_mapping(text), sort_keys=False, allow_unicode=True))


def stamp_community(text: str) -> str:
    """``text`` re-emitted with ``provenance: community`` at the top level.

    Raises :class:`OverlayError` for a document that is not a mapping, which no
    family's loader accepts anyway.
    """
    data = _mapping(text)
    stamped: Dict[str, object] = {"provenance": COMMUNITY}
    stamped.update((k, v) for k, v in data.items() if k != "provenance")
    header = "# Installed by `hypergumbo social pull`. `hypergumbo social vouch` shows\n" \
             "# these rows and, if you say so, makes them count as your own.\n"
    return header + str(yaml.safe_dump(stamped, sort_keys=False, allow_unicode=True))
