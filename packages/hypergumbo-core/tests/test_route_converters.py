# SPDX-License-Identifier: AGPL-3.0-or-later
# covers: packages/hypergumbo-core/src/hypergumbo_core/linkers/http.py
"""A route parameter that states a converter is matched like one that does not.

``/orders/<int:oid>`` (Flask, Django) and ``/orders/{oid:int}`` (Starlette)
matched no request at all: the matcher knew only the bare forms, and read the
``:oid`` inside the first as an Express parameter. A ``path`` converter takes
slashes; every other takes one segment. A number's or a UUID's converter
refuses a segment that is another word: ``/user/bob`` is ``/user/<name>``'s
and not ``/user/<int:id>``'s. A part of the URL that was not read may be one.
"""
from __future__ import annotations

import pytest

from hypergumbo_core.linkers.http import _match_route_pattern


@pytest.mark.parametrize(("request_path", "route", "matches"), [
    ("/api/orders/3", "/api/orders/<int:oid>", True),
    ("/api/orders/3", "/api/orders/{oid:int}", True),
    ("/api/orders/3/lines", "/api/orders/<int:oid>", False),
    ("/api/orders/3/lines", "/api/orders/{oid:int}", False),
    ("/api/orders/3/lines/9", "/api/orders/<int:oid>/lines/<int:line>", True),
    ("/files/a/b.txt", "/files/<path:name>", True),
    ("/files/a/b.txt", "/files/{name:path}", True),
    ("/files/a/b.txt", "/files/{name}", False),
    ("/files/a/b.txt", "/files/{path}", False),
    ("/files/a/b/raw", "/files/{name:path}/raw", True),
    ("/v1.0/orders/3", "/v1.0/orders/<int:oid>", True),
    ("/v1x0/orders/3", "/v1.0/orders/<int:oid>", False),
    ("/user/bob", "/user/<int:uid>", False),
    ("/user/bob", "/user/{uid:int}", False),
    ("/user/b0b", "/user/<int:uid>", False),
    ("/user/bob", "/user/<string:name>", True),
    ("/user/bob", "/user/<slug:name>", True),
    ("/user/{}", "/user/<int:uid>", True),
    ("/user/${user.id}", "/user/<int:uid>", True),
    ("/user/:id", "/user/<int:uid>", True),
    ("/user/%s", "/user/<int:uid>", True),
    ("/at/1.5", "/at/<float:x>", True),
    ("/at/2", "/at/{x:float}", True),
    ("/at/new", "/at/<float:x>", False),
    ("/run/new", "/run/<uuid:run>", False),
    ("/run/0b0e7f4e-94a3-4a53-8d3c-0f5f3a0c9d11", "/run/<uuid:run>", True),
])
def test_a_converter_is_part_of_the_parameter(
        request_path: str, route: str, matches: bool) -> None:
    assert _match_route_pattern(request_path, route) is matches
