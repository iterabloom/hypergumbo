# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTTP over the onion router: a minimal SOCKS5 client for the one request publishing needs.

WHAT IT SPEAKS. RFC 1928 CONNECT with the destination given as a HOST NAME
(address type 3, "SOCKS5h"), so the onion address is resolved by the onion router and never
by the local resolver, and RFC 1929 username/password authentication. Nothing
else: no BIND, no UDP, no IPv4/IPv6 destinations. That is the whole of what
``publish --via-onion`` needs, and it is small enough to test in-process against
a fake proxy, which is why the package carries no SOCKS dependency.

WHY USERNAME/PASSWORD. The onion router isolates streams by their SOCKS credentials
(``IsolateSOCKSAuth``, on by default): streams that present different
credentials never share a circuit. :func:`isolation_credentials` gives each
relay of one publish session its own random pair, so uploads to two relays
cannot be linked by sharing a circuit, and nothing about the user is in the
credentials. The onion router accepts any value; they are never stored.

HTTP ON TOP. :class:`SocksHTTPConnection` is ``http.client.HTTPConnection`` with
its ``connect`` replaced, so the HTTP framing is the standard library's.
"""

from __future__ import annotations

import http.client
import secrets
import socket
import struct
from typing import Optional, Tuple

__all__ = [
    "SocksError",
    "SocksHTTPConnection",
    "isolation_credentials",
    "open_tunnel",
    "post",
]

_VERSION = 5
_AUTH_USERPASS = 2
_NO_ACCEPTABLE = 0xFF
_CMD_CONNECT = 1
_ATYP_IPV4, _ATYP_DOMAIN, _ATYP_IPV6 = 1, 3, 4

_REPLIES = {
    1: "general SOCKS server failure",
    2: "connection not allowed by ruleset",
    3: "network unreachable",
    4: "host unreachable",
    5: "connection refused",
    6: "TTL expired",
    7: "command not supported",
    8: "address type not supported",
}


class SocksError(OSError):
    """The proxy refused, or answered something that is not SOCKS5."""


def isolation_credentials() -> Tuple[str, str]:
    """A fresh random (username, password) pair: one onion router circuit per pair."""
    return secrets.token_hex(8), secrets.token_hex(8)


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise SocksError("proxy closed the connection mid-reply")
        data += chunk
    return data


def open_tunnel(
    proxy: Tuple[str, int], host: str, port: int,
    credentials: Tuple[str, str], timeout: Optional[float] = 120.0,
) -> socket.socket:
    """A socket connected through the SOCKS5 proxy to ``host:port``."""
    try:
        encoded = host.encode("ascii")
    except UnicodeEncodeError as exc:
        raise SocksError("host name must be ASCII (onion addresses are)") from exc
    user, password = (c.encode("utf-8") for c in credentials)
    if not 0 < len(encoded) < 256 or not 0 < len(user) < 256 or not 0 < len(password) < 256:
        raise SocksError("host name or credentials too long for SOCKS5")
    sock = socket.create_connection(proxy, timeout=timeout)
    try:
        sock.sendall(bytes([_VERSION, 1, _AUTH_USERPASS]))
        version, method = _recv_exact(sock, 2)
        if version != _VERSION:
            raise SocksError("proxy is not a SOCKS5 server")
        if method != _AUTH_USERPASS:
            raise SocksError("proxy refused username/password authentication")
        sock.sendall(bytes([1, len(user)]) + user + bytes([len(password)]) + password)
        _, status = _recv_exact(sock, 2)
        if status != 0:
            raise SocksError("proxy rejected the stream-isolation credentials")
        sock.sendall(bytes([_VERSION, _CMD_CONNECT, 0, _ATYP_DOMAIN, len(encoded)])
                     + encoded + struct.pack(">H", port))
        version, reply, _, atyp = _recv_exact(sock, 4)
        if version != _VERSION:
            raise SocksError("malformed SOCKS5 reply")
        if reply != 0:
            raise SocksError(f"proxy could not connect: {_REPLIES.get(reply, reply)}")
        if atyp == _ATYP_IPV4:
            _recv_exact(sock, 4 + 2)
        elif atyp == _ATYP_IPV6:
            _recv_exact(sock, 16 + 2)
        elif atyp == _ATYP_DOMAIN:
            (length,) = _recv_exact(sock, 1)
            _recv_exact(sock, length + 2)
        else:
            raise SocksError(f"unknown address type {atyp} in SOCKS5 reply")
    except BaseException:
        sock.close()
        raise
    return sock


class SocksHTTPConnection(http.client.HTTPConnection):
    """An HTTP connection whose socket is a SOCKS5 tunnel."""

    def __init__(self, host: str, port: int, proxy: Tuple[str, int],
                 credentials: Tuple[str, str], timeout: float = 120.0) -> None:
        super().__init__(host, port, timeout=timeout)
        self._proxy = proxy
        self._credentials = credentials

    def connect(self) -> None:
        self.sock = open_tunnel(self._proxy, self.host, self.port,
                                self._credentials, self.timeout)


def post(
    proxy: Tuple[str, int], host: str, path: str, body: bytes,
    credentials: Tuple[str, str], port: int = 80, timeout: float = 120.0,
) -> Tuple[int, str]:
    """POST ``body`` as JSON to ``http://host:port/path`` through the proxy.

    Returns (HTTP status, response text). Plain HTTP is right here: the onion
    service connection is already end-to-end encrypted and authenticated by
    the onion address itself.
    """
    conn = SocksHTTPConnection(host, port, proxy, credentials, timeout)
    try:
        conn.request("POST", path, body=body,
                     headers={"Content-Type": "application/json",
                              "Connection": "close"})
        response = conn.getresponse()
        return response.status, response.read(4096).decode("utf-8", "replace")
    finally:
        conn.close()
