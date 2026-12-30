# SPDX-License-Identifier: AGPL-3.0-or-later
"""The four things the sync job asks of GitHub's API, and how the token is kept.

git carries the commits; this carries what git cannot: a commit status (read and
posted) and a pull request (opened, or found again). Standard library only.

THE TOKEN turns the required check green, so it is handled as that:

* it is read from the file the settings name each time a :class:`Forge` is made, and
  held nowhere else. It is never an argument of a command and never printed: an error
  says what GitHub answered, not what was sent;
* it is sent to the API address of the settings and to no other. A redirect is not
  followed (:class:`_NoRedirect`): the library would carry the ``Authorization`` header
  to wherever the answer pointed;
* the address must be ``https``. Plain ``http`` is taken for this machine's own loopback
  address alone, which is what a test's stand-in listens on.

Every call returns ``(code, body)`` and never raises for what the network or GitHub
did: ``code`` is the HTTP status, or ``0`` when no answer came, and ``body`` is the
decoded JSON, or ``None`` when there was none to decode. The caller decides what an
answer means; a status that could not be read is "not known", never "green".
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

#: The longest description GitHub takes for a status.
DESCRIPTION_LIMIT = 140
_LOOPBACK = ("127.0.0.1", "localhost", "::1")


class ForgeError(RuntimeError):
    """The settings give no usable API address or token."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class Forge:
    """GitHub's API for one repository."""

    def __init__(self, api: str, slug: str, token_file: str, timeout: float = 30.0) -> None:
        parts = urllib.parse.urlsplit(api)
        if parts.scheme != "https" and not (
                parts.scheme == "http" and parts.hostname in _LOOPBACK):
            raise ForgeError(f"the API address must be https: {api!r}")
        if not token_file:
            raise ForgeError("the settings name no token file (github_token_file)")
        try:
            token = Path(token_file).read_text(encoding="utf-8").strip()
        except OSError as error:
            raise ForgeError(f"the token file cannot be read: {error}") from error
        if not token:
            raise ForgeError(f"the token file is empty: {token_file}")
        self._base = f"{api.rstrip('/')}/repos/{slug}"
        self._token = token
        self._timeout = timeout
        self._opener = urllib.request.build_opener(_NoRedirect)
        self.owner = slug.split("/", 1)[0]

    def request(self, method: str, path: str, body: dict[str, Any] | None = None,
                ) -> tuple[int, Any]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        asked = urllib.request.Request(  # noqa: S310 -- the scheme is checked in __init__
            f"{self._base}/{path}", data=data, method=method, headers={
                "Authorization": f"token {self._token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
                "User-Agent": "hg-sync"})
        try:
            try:
                with self._opener.open(asked, timeout=self._timeout) as answer:
                    code, raw = answer.status, answer.read()
            except urllib.error.HTTPError as error:
                code, raw = error.code, error.read()
        except (OSError, ValueError, http.client.HTTPException):
            return 0, None      # no answer, or one cut short: not an answer
        try:
            return code, json.loads(raw.decode("utf-8", "replace")) if raw else None
        except ValueError:
            return code, None

    # ── statuses ────────────────────────────────────────────────────────────

    def status_of(self, commit: str, context: str) -> tuple[str, str] | None:
        """The state of ``context`` on ``commit`` (``success``, ``failure``, ``pending``,
        ``error``) and its description, by which a reader tells who posted it;
        ``("", "")`` when GitHub says the commit carries none, or does not have the
        commit. ``None`` WHEN GITHUB DID NOT SAY: that is not "none", and a caller that
        took it for one would post over a status it could not see."""
        code, body = self.request("GET", f"commits/{commit}/status")
        if code in (404, 422):
            return "", ""           # GitHub does not have the commit
        if code != 200 or not isinstance(body, dict):
            return None
        for status in body.get("statuses") or []:
            if isinstance(status, dict) and status.get("context") == context:
                return str(status.get("state", "")), str(status.get("description") or "")
        return "", ""

    def post_status(self, commit: str, context: str, state: str, description: str) -> str:
        """Post a status; ``""`` when GitHub took it, otherwise what it answered. The
        commit must already be on GitHub."""
        code, body = self.request("POST", f"statuses/{commit}", {
            "state": state, "context": context,
            "description": description[:DESCRIPTION_LIMIT]})
        return "" if code == 201 else _said(code, body)

    # ── pull requests ───────────────────────────────────────────────────────

    def open_pull(self, head: str, base: str, title: str, body: str) -> tuple[int, str]:
        """Open a pull request from ``head`` into ``base``, or find the open one there
        already is; its number, or ``0`` and what GitHub answered."""
        code, answer = self.request("POST", "pulls", {
            "title": title, "head": head, "base": base, "body": body})
        if code == 201 and isinstance(answer, dict):
            return int(answer.get("number", 0)), ""
        first = _said(code, answer)
        query = urllib.parse.urlencode({"head": f"{self.owner}:{head}", "base": base,
                                        "state": "open"})
        code, answer = self.request("GET", f"pulls?{query}")
        if code == 200 and isinstance(answer, list) and answer and isinstance(answer[0], dict):
            return int(answer[0].get("number", 0)), ""
        return 0, first


    def pull_is_open(self, number: int) -> bool:
        """Whether pull request ``number`` is open. One GitHub says nothing of is taken
        for open: a second pull request is not opened on an answer that did not come."""
        code, body = self.request("GET", f"pulls/{number}")
        return not (code == 200 and isinstance(body, dict) and body.get("state") != "open")


def _said(code: int, body: Any) -> str:
    """What an answer that was not the wanted one said, in a line."""
    if code == 0:
        return "no answer from the API"
    message = body.get("message", "") if isinstance(body, dict) else ""
    return f"HTTP {code}: {message}" if message else f"HTTP {code}"
