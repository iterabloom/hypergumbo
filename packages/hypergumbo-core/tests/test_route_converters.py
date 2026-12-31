# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/http.py
"""A route parameter that states a converter is matched like one that does not.

``/orders/<int:oid>`` (Flask, Django) and ``/orders/{oid:int}`` (Starlette)
matched no request at all: the matcher knew only the bare forms, and read the
``:oid`` inside the first as an Express parameter. A ``path`` converter takes
slashes; every other takes one segment, and its name is not checked against
the value.
"""
from __future__ import annotations

import pytest

from hypergumbo_core.linkers.http import _match_route_pattern


@pytest.mark.parametrize(("request_path", "route", "matches"), [
    ("/api/orders/3", "/api/orders/<int:oid>", True),
    ("/api/orders/3", "/api/orders/{oid:int}", True),
    ("/api/orders/3/lines", "/api/orders/<int:oid>", False),
    ("/api/orders/3/lines", "/api/orders/{oid:int}", False),
    ("/api/orders/3/lines/9", "/api/orders/<int:oid>/lines/<uuid:line>", True),
    ("/files/a/b.txt", "/files/<path:name>", True),
    ("/files/a/b.txt", "/files/{name:path}", True),
    ("/files/a/b.txt", "/files/{name}", False),
    ("/files/a/b.txt", "/files/{path}", False),
    ("/files/a/b/raw", "/files/{name:path}/raw", True),
    ("/v1.0/orders/3", "/v1.0/orders/<int:oid>", True),
    ("/v1x0/orders/3", "/v1.0/orders/<int:oid>", False),
])
def test_a_converter_is_part_of_the_parameter(
        request_path: str, route: str, matches: bool) -> None:
    assert _match_route_pattern(request_path, route) is matches
