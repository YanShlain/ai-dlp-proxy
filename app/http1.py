"""HTTP/1.1 parsing, bounded body reading and response relay (FR-2, FR-9, FR-16, NFR-7, NFR-9)."""

from __future__ import annotations

import asyncio
import json
import re
import zlib
from dataclasses import dataclass
from http import HTTPStatus

MAX_HEAD = 65_536
COPY_SIZE = 65_536

_TOKEN = re.compile(rb"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_TARGET = re.compile(rb"[\x21-\x7e]+")
_DIGITS = re.compile(r"[0-9]+")
_HEX = re.compile(rb"[0-9A-Fa-f]{1,16}")
_STATUS = re.compile(rb"[0-9]{3}")
_BAD_VALUE = re.compile(rb"[\x00-\x08\x0a-\x1f\x7f]")

HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-connection",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "expect",
    }
)
# End-to-end headers a client's Connection list may not remove: without them the upstream gets
# no Host, or reads the body as a different type than the proxy scanned.
_KEEP = frozenset({"host", "content-type"})
_DECODERS = {"gzip": 31, "deflate": 15}  # zlib wbits: gzip wrapper, zlib wrapper


class ProxyError(Exception):
    """A proxy-generated error response (A6: always sent with Connection: close)."""

    status = 500
    err_type = "internal_error"
    message = "Internal error"


class BadRequest(ProxyError):
    status, err_type, message = 400, "invalid_request", "Malformed request"


class Blocked(ProxyError):
    status, err_type = 403, "blocked_by_dlp"
    message = "Blocked by the DLP proxy: the request contains sensitive data"


def blocked_message(data_types: list[str]) -> str:
    """The 403 text: type names only, never values. Claude Code shows any 403 with a
    "Please run /login" hint and resends the whole history, so say how to recover."""
    return (
        f"Blocked by the DLP proxy: the request contains {', '.join(data_types)}. "
        "Your login is fine. Remove the data and clear the conversation "
        "(in Claude Code: /clear), because the history is resent with every message."
    )


class BodyTooLarge(ProxyError):
    status, err_type = 413, "request_too_large"
    message = "Request body exceeds the inspection limit"


class UnsupportedEncoding(ProxyError):
    status, err_type, message = 415, "unsupported_encoding", "Content-Encoding cannot be inspected"


class HeadTooLarge(ProxyError):
    status, err_type, message = 431, "request_header_too_large", "Request headers too large"


class UpgradeNotSupported(ProxyError):
    status, err_type, message = 501, "not_implemented", "Protocol upgrade is not supported"


class BadGateway(ProxyError):
    status, err_type, message = 502, "bad_gateway", "Upstream connection failed"


def error_response(
    status: int, err_type: str, message: str, data_types: list[str] | None = None
) -> bytes:
    # Built from constants plus sorted type names only: never a sensitive value (FM-9).
    error: dict[str, object] = {"type": err_type, "message": message}
    if data_types is not None:
        error["data_types"] = data_types
    body = json.dumps({"type": "error", "error": error}, separators=(",", ":")).encode()
    head = (
        f"HTTP/1.1 {status} {HTTPStatus(status).phrase}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    )
    return head.encode("ascii") + body


@dataclass
class Message:
    """A request or response head."""

    start: list[str]
    headers: list[tuple[str, str]]

    def values(self, name: str) -> list[str]:
        return [v for k, v in self.headers if k.lower() == name]

    def get(self, name: str) -> str | None:
        found = self.values(name)
        return ", ".join(found) if found else None

    def tokens(self, name: str) -> set[str]:
        return {t.strip().lower() for v in self.values(name) for t in v.split(",") if t.strip()}


def _parse_headers(lines: list[bytes]) -> list[tuple[str, str]]:
    headers: list[tuple[str, str]] = []
    for line in lines:
        name, sep, value = line.partition(b":")
        value = value.strip(b" \t")
        if not sep or not _TOKEN.fullmatch(name) or _BAD_VALUE.search(value):
            raise BadRequest
        headers.append((name.decode("ascii"), value.decode("latin-1")))
    return headers


async def read_request_head(reader: asyncio.StreamReader, timeout: float) -> Message | None:
    """Next request head, or None on a clean close between requests."""
    try:
        async with asyncio.timeout(timeout):
            raw = await reader.readuntil(b"\r\n\r\n")
    except asyncio.IncompleteReadError:
        return None
    except asyncio.LimitOverrunError:
        raise HeadTooLarge from None  # the reader's limit is MAX_HEAD (FM-11)
    lines = raw.lstrip(b"\r\n")[:-4].split(b"\r\n")
    parts = lines[0].split(b" ")
    if (
        len(parts) != 3
        or not _TOKEN.fullmatch(parts[0])
        or not _TARGET.fullmatch(parts[1])
        or parts[2] not in (b"HTTP/1.1", b"HTTP/1.0")
    ):
        raise BadRequest
    return Message([p.decode("ascii") for p in parts], _parse_headers(lines[1:]))


@dataclass
class Body:
    data: bytes
    framed: bool  # the request declared a body (Content-Length or chunked)
    decoded: bool  # a Content-Encoding was removed
    raw: bytes  # as received after de-chunking, before decompression (`data` when not decoded)


async def read_body(
    req: Message,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    limit: int,
    timeout: float,
) -> Body:
    """The full decoded body within `limit`, or BadRequest / BodyTooLarge / UnsupportedEncoding.

    Nothing unscanned is ever forwarded: the caller only gets bytes that were fully read and
    decoded under the limit (FR-16).
    """
    te = req.values("transfer-encoding")
    cl = {v.strip() for raw in req.values("content-length") for v in raw.split(",")}
    # Request smuggling: CL+TE, TE other than exactly chunked, differing CLs (FM-10).
    if te and (cl or len(te) != 1 or te[0].strip().lower() != "chunked"):
        raise BadRequest
    if len(cl) > 1 or (cl and not _DIGITS.fullmatch(next(iter(cl)))):
        raise BadRequest
    # FR-21 check (FM-20): one Content-Type at most, with no comma in its media type, so the
    # proxy and the upstream cannot disagree on the body type.
    content_types = req.values("content-type")
    if len(content_types) > 1 or (content_types and "," in content_types[0].split(";", 1)[0]):
        raise BadRequest
    chunked = bool(te)
    length = int(next(iter(cl))) if cl else 0

    encoding = (req.get("content-encoding") or "identity").strip().lower()
    if encoding != "identity" and encoding not in _DECODERS:
        raise UnsupportedEncoding
    if length > limit:
        raise BodyTooLarge  # before reading any byte and without 100 Continue (FM-2)
    if (chunked or length) and "100-continue" in req.tokens("expect"):
        writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")

    async with asyncio.timeout(timeout):
        await writer.drain()
    try:
        if chunked:
            raw = await _read_chunked(reader, limit, timeout)
        else:
            raw = await _read_exact(reader, length, timeout)
    except (asyncio.LimitOverrunError, ValueError):
        raise BadRequest from None
    if encoding == "identity" or not raw:
        return Body(raw, chunked or bool(cl), False, raw)
    return Body(_decode(raw, _DECODERS[encoding], limit), True, True, raw)


async def _read_exact(reader: asyncio.StreamReader, n: int, timeout: float) -> bytes:
    async with asyncio.timeout(timeout):
        return await reader.readexactly(n) if n else b""


async def _read_chunked(reader: asyncio.StreamReader, limit: int, timeout: float) -> bytes:
    body = bytearray()
    while True:
        async with asyncio.timeout(timeout):
            line = await reader.readuntil(b"\r\n")
        size_text = line[:-2].split(b";", 1)[0].strip()
        if not _HEX.fullmatch(size_text):
            raise BadRequest
        size = int(size_text, 16)
        if len(body) + size > limit:
            raise BodyTooLarge  # checked at each chunk header (FM-3)
        if size == 0:
            break
        async with asyncio.timeout(timeout):
            body += await reader.readexactly(size)
            if await reader.readexactly(2) != b"\r\n":
                raise BadRequest
    trailer_bytes = 0
    while True:  # trailers are read and discarded
        async with asyncio.timeout(timeout):
            line = await reader.readuntil(b"\r\n")
        trailer_bytes += len(line)
        if trailer_bytes > MAX_HEAD:
            raise BadRequest
        if line == b"\r\n":
            return bytes(body)


def _decode(raw: bytes, wbits: int, limit: int) -> bytes:
    # max_length bounds the output to limit + 1 bytes, so a gzip bomb never expands (FM-4).
    decoder = zlib.decompressobj(wbits)
    try:
        out = decoder.decompress(raw, limit + 1)
    except zlib.error:
        raise BadRequest from None
    if len(out) > limit:
        raise BodyTooLarge
    if not decoder.eof or decoder.unused_data:
        raise BadRequest
    return out


def upstream_head(req: Message, path: str, authority: str, body: Body, data: bytes) -> bytes:
    """Upstream request head built from the final body bytes (FR-9, FM-15)."""
    drop = HOP_BY_HOP | (req.tokens("connection") - _KEEP) | {"content-length"}
    if body.decoded and data is not body.raw:
        drop |= {"content-encoding"}  # the decoded (redacted) bytes are sent
    lines = [f"{req.start[0]} {path} HTTP/1.1"]
    if req.get("host") is None:
        lines.append(f"Host: {authority}")
    lines += [f"{k}: {v}" for k, v in req.headers if k.lower() not in drop]
    # Exactly one Content-Length, equal to the bytes sent (omitted for a bodyless GET/HEAD).
    if data or body.framed or req.start[0] not in ("GET", "HEAD"):
        lines.append(f"Content-Length: {len(data)}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")


@dataclass
class ResponseHead:
    raw: bytes
    status: int
    head: Message


async def read_response_head(reader: asyncio.StreamReader, timeout: float) -> ResponseHead:
    async with asyncio.timeout(timeout):
        raw = await reader.readuntil(b"\r\n\r\n")
    lines = raw[:-4].split(b"\r\n")
    parts = lines[0].split(b" ", 2)
    if len(parts) < 2 or not parts[0].startswith(b"HTTP/1.") or not _STATUS.fullmatch(parts[1]):
        raise ValueError("bad status line")
    headers: list[tuple[str, str]] = []
    for line in lines[1:]:
        name, _, value = line.decode("latin-1").partition(":")
        headers.append((name.strip(), value.strip()))
    return ResponseHead(raw, int(parts[1]), Message([], headers))


async def relay_body(
    resp: ResponseHead,
    method: str,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    timeout: float,
) -> bool:
    """Relay the response body as it arrives (A5). Returns True when it was close-delimited."""
    if method == "HEAD" or resp.status < 200 or resp.status in (204, 304):
        return False
    te = resp.head.tokens("transfer-encoding")
    if te:
        if resp.head.values("transfer-encoding")[-1].strip().lower().endswith("chunked"):
            await _relay_chunked(reader, writer, timeout)
            return False
        await _copy(reader, writer, None, timeout)
        return True
    length = resp.head.get("content-length")
    if length is None:
        await _copy(reader, writer, None, timeout)
        return True
    await _copy(reader, writer, int(length), timeout)
    return False


async def _relay_chunked(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, timeout: float
) -> None:
    while True:
        async with asyncio.timeout(timeout):
            line = await reader.readuntil(b"\r\n")
        writer.write(line)
        size = int(line[:-2].split(b";", 1)[0].strip(), 16)
        if size == 0:
            while True:
                async with asyncio.timeout(timeout):
                    line = await reader.readuntil(b"\r\n")
                writer.write(line)
                if line == b"\r\n":
                    break
            async with asyncio.timeout(timeout):
                await writer.drain()
            return
        await _copy(reader, writer, size + 2, timeout)


async def _copy(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, n: int | None, timeout: float
) -> None:
    """Copy n bytes (or until EOF when n is None), flushing each piece as it arrives."""
    while n is None or n > 0:
        async with asyncio.timeout(timeout):
            data = await reader.read(COPY_SIZE if n is None else min(n, COPY_SIZE))
        if not data:
            if n is None:
                return
            raise asyncio.IncompleteReadError(b"", n)
        writer.write(data)
        if n is not None:
            n -= len(data)
        async with asyncio.timeout(timeout):
            await writer.drain()
