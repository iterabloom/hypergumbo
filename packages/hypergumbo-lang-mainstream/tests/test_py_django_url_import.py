# SPDX-License-Identifier: AGPL-3.0-or-later
"""A ``path()`` call is a Django route only when the file took ``path`` from
Django.

The Python analyzer mints an HTTP route marker for every ``path("x", f)``,
``re_path(...)`` and ``url(...)`` call whose first argument is a string. A
build script of a monorepo that defines its own ``path(name, handler)``
helper became ``GET /compile`` with no framework in the repository at all.
The call is a route registration when the name was imported from Django's
URL modules (``django.urls``, ``django.conf.urls``), under any alias, or is
written through one (``urls.path``, ``django.urls.path``), the rule the
Starlette ``Route`` extractor already follows. Tornado's ``url()`` from
``tornado.web`` is recorded by the same extractor.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from hypergumbo_lang_mainstream.py import analyze_python


def _routes(tmp_path: Path, src: str) -> list[str]:
    (tmp_path / "urls.py").write_text(
        "def index(request):\n    return None\n\n" + src,
    )
    res = analyze_python(tmp_path)
    return sorted(
        s.name for s in res.symbols if (s.meta or {}).get("framework_role") == "route"
    )


@pytest.mark.parametrize(
    "head, call",
    [
        ("from django.urls import path\n", "path('home/', index)"),
        ("from django.urls import re_path\n", "re_path(r'^home/$', index)"),
        ("from django.conf.urls import url\n", "url(r'^home/$', index)"),
        ("from django.urls import path as p\n", "p('home/', index)"),
        ("from django import urls\n", "urls.path('home/', index)"),
        ("import django.urls\n", "django.urls.path('home/', index)"),
        ("from tornado.web import url\n", "url(r'/home', index)"),
    ],
)
def test_a_django_url_function_is_a_route(tmp_path: Path, head: str, call: str) -> None:
    assert len(_routes(tmp_path, head + f"urlpatterns = [{call}]\n")) == 1


def test_an_own_path_helper_is_not(tmp_path: Path) -> None:
    src = (
        "def path(name, handler):\n    return (name, handler)\n\n"
        "def url(name, handler):\n    return (name, handler)\n\n"
        "STEPS = [path('compile', index), url('x', index)]\n"
    )
    assert _routes(tmp_path, src) == []


def test_a_path_from_another_module_is_not(tmp_path: Path) -> None:
    src = "from os import path\nfrom tools.steps import url\n" \
          "STEPS = [path.join('a', 'b'), url('x', index)]\n"
    assert _routes(tmp_path, src) == []
