# SPDX-License-Identifier: AGPL-3.0-or-later
"""Native-messaging frames: a 32-bit length in native byte order, then UTF-8 JSON.

Chrome and Firefox use the same framing, so one reader and one writer serve
both. Both browsers refuse a message larger than 1 MB from the host, so
:func:`write_message` refuses one before it is sent rather than letting the
browser drop the connection; a reply that could be larger (a whole map) is
cut into chunks by the caller. Messages *to* the host can be far larger in
both browsers (64 MiB in Chrome); the bridge never needs more than a report's
text, so :func:`read_message` refuses anything over :data:`MAX_IN` to bound
what one request can make the host hold in memory.

The frame is read whole or not at all: a stream that ends inside a frame is
a closed connection, not a short message.
"""
from __future__ import annotations

import json
import struct
from typing import IO, Any, Optional

#: The most a host may send in one message (both browsers).
MAX_OUT = 1024 * 1024
#: The most this host accepts in one message.
MAX_IN = 4 * 1024 * 1024

_LEN = struct.Struct("=I")


class WireError(ValueError):
    """A frame that is too large or is not a JSON object."""


def _read_exact(stream: IO[bytes], size: int) -> Optional[bytes]:
    chunks = []
    remaining = size
    while remaining:
        chunk = stream.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_message(stream: IO[bytes]) -> Optional["dict[str, Any]"]:
    """The next message, or None when the browser closed the stream."""
    head = _read_exact(stream, _LEN.size)
    if head is None:
        return None
    (size,) = _LEN.unpack(head)
    if size > MAX_IN:
        raise WireError(f"a {size}-byte message is larger than the {MAX_IN} this host reads")
    body = _read_exact(stream, size)
    if body is None:
        return None
    try:
        message = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WireError(f"the message is not JSON: {exc}") from exc
    if not isinstance(message, dict):
        raise WireError("the message is not a JSON object")
    return message


def encode(message: "dict[str, Any]") -> bytes:
    """``message`` as one frame; :class:`WireError` if a browser would refuse it."""
    body = json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_OUT:
        raise WireError(f"a {len(body)}-byte reply is larger than the {MAX_OUT} a browser accepts")
    return _LEN.pack(len(body)) + body


def write_message(stream: IO[bytes], message: "dict[str, Any]") -> None:
    """Send ``message`` and flush, so the browser sees it at once."""
    stream.write(encode(message))
    stream.flush()
