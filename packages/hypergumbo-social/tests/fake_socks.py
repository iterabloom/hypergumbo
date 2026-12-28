# SPDX-License-Identifier: AGPL-3.0-or-later
"""An in-process SOCKS5 proxy standing in for the onion router's SOCKS port.

It answers username/password auth and CONNECT-by-host-name, records what it was
asked, and forwards every CONNECT to one local target (the relay under test)
whatever onion address was requested. ``script`` makes it misbehave on purpose
for the client's error paths.
"""

from __future__ import annotations

import socket
import socketserver
import struct
import threading


class FakeSocks:
    def __init__(self, target, script=None):
        self.target = target      # (host, port) every CONNECT goes to
        self.script = script or {}
        self.requests = []        # (host, port, (user, password))
        outer = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                outer._handle(self.request)

        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.address = self.server.server_address
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def _recv(self, sock, n):
        data = b""
        while len(data) < n:
            chunk = sock.recv(n - len(data))
            if not chunk:
                raise ConnectionError
            data += chunk
        return data

    def _handle(self, sock):
        s = self.script
        try:
            ver, nmethods = self._recv(sock, 2)
            self._recv(sock, nmethods)
            if s.get("close_early"):
                return
            sock.sendall(bytes([s.get("version", 5), s.get("method", 2)]))
            if s.get("method", 2) != 2 or s.get("version", 5) != 5:
                return
            _, ulen = self._recv(sock, 2)
            user = self._recv(sock, ulen).decode()
            (plen,) = self._recv(sock, 1)
            password = self._recv(sock, plen).decode()
            sock.sendall(bytes([1, s.get("auth_status", 0)]))
            if s.get("auth_status", 0):
                return
            ver, cmd, _, atyp, length = self._recv(sock, 5)
            host = self._recv(sock, length).decode()
            (port,) = struct.unpack(">H", self._recv(sock, 2))
            self.requests.append((host, port, (user, password)))
            reply_atyp = s.get("atyp", 1)
            bound = {1: b"\0" * 4, 4: b"\0" * 16, 3: b"\x03abc", 9: b""}[reply_atyp]
            sock.sendall(bytes([s.get("reply_version", 5), s.get("reply", 0), 0,
                                reply_atyp]) + bound + b"\0\0")
            if s.get("reply", 0) or reply_atyp == 9 or s.get("reply_version", 5) != 5:
                return
            upstream = socket.create_connection(self.target)
            self._pipe(sock, upstream)
        except (ConnectionError, OSError):
            pass
        finally:
            sock.close()

    @staticmethod
    def _pipe(a, b):
        def pump(src, dst):
            try:
                while True:
                    data = src.recv(65536)
                    if not data:
                        break
                    dst.sendall(data)
            except OSError:
                pass
            finally:
                try:
                    dst.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

        t = threading.Thread(target=pump, args=(b, a), daemon=True)
        t.start()
        pump(a, b)
        t.join(10)
        b.close()
