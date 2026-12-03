"""Test helpers: a test PKI, a mock upstream (HTTP and HTTPS), raw socket clients, log readers."""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import ipaddress
import json
import logging
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

OK_BODY = b'{"ok":true}'

# --------------------------------------------------------------------------- PKI


@dataclass(frozen=True)
class Pki:
    ca_cert: Path
    server_cert: Path
    server_key: Path


def make_test_pki(folder: Path) -> Pki:
    """A test CA plus a server cert for localhost (SAN DNS:localhost, IP:127.0.0.1, IP:::1)."""
    folder.mkdir(parents=True, exist_ok=True)
    now = dt.datetime.now(dt.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "dlp-proxy test upstream CA")])
    ca_ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(hours=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(ca_ski, critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(hours=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
                    x509.IPAddress(ipaddress.ip_address("::1")),
                ]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski),
            critical=False,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    pki = Pki(folder / "test-ca.pem", folder / "server.pem", folder / "server-key.pem")
    pki.ca_cert.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    pki.server_cert.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    pki.server_key.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return pki


def client_context(cafile: Path) -> ssl.SSLContext:
    """A verifying client context (CERT_REQUIRED, check_hostname) trusting only `cafile`."""
    ctx = ssl.create_default_context(cafile=str(cafile))
    ctx.set_alpn_protocols(["http/1.1"])
    return ctx


def server_context(pki: Pki) -> ssl.SSLContext:
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(str(pki.server_cert), str(pki.server_key))
    ctx.set_alpn_protocols(["http/1.1"])
    return ctx


# --------------------------------------------------------------------------- HTTP parsing


@dataclass
class RecordedRequest:
    method: str
    target: str
    headers: list[tuple[str, str]]
    body: bytes

    def header_values(self, name: str) -> list[str]:
        return [v for k, v in self.headers if k.lower() == name.lower()]

    def has_header(self, name: str) -> bool:
        return bool(self.header_values(name))


def _parse_headers(lines: list[bytes]) -> list[tuple[str, str]]:
    headers: list[tuple[str, str]] = []
    for line in lines:
        name, _, value = line.decode("latin-1").partition(":")
        headers.append((name.strip(), value.strip()))
    return headers


async def _read_chunked(reader: asyncio.StreamReader) -> bytes:
    body = bytearray()
    while True:
        size_line = await reader.readuntil(b"\r\n")
        size = int(size_line.split(b";")[0].strip(), 16)
        if size == 0:
            while (await reader.readuntil(b"\r\n")) != b"\r\n":
                pass
            return bytes(body)
        body += await reader.readexactly(size)
        await reader.readexactly(2)


# --------------------------------------------------------------------------- mock upstream


class MockUpstream:
    """Records every request and answers 200 {"ok":true}.

    Modes (set as attributes before sending): `delay` seconds before answering, `never_answer`,
    and `sse` (a chunked text/event-stream: first event, 1.5 s pause, second event).
    """

    SSE_FIRST = b"data: first\n\n"
    SSE_SECOND = b"data: second\n\n"

    def __init__(self) -> None:
        self.requests: list[RecordedRequest] = []
        self.delay = 0.0
        self.never_answer = False
        self.sse = False
        self.port = 0
        self._servers: list[asyncio.Server] = []
        self._tasks: set[asyncio.Task[Any]] = set()
        self._writers: set[asyncio.StreamWriter] = set()

    async def start(self, tls: ssl.SSLContext | None = None) -> MockUpstream:
        first = await asyncio.start_server(self._handle, "127.0.0.1", 0, ssl=tls, limit=1 << 20)
        self._servers.append(first)
        self.port = first.sockets[0].getsockname()[1]
        # Same port on ::1 so that "localhost" never waits on a refused IPv6 connect.
        with contextlib.suppress(OSError):
            self._servers.append(
                await asyncio.start_server(self._handle, "::1", self.port, ssl=tls, limit=1 << 20)
            )
        return self

    async def close(self) -> None:
        for server in self._servers:
            server.close()
        for task in list(self._tasks):
            task.cancel()
        for writer in list(self._writers):
            writer.close()
        for server in self._servers:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(server.wait_closed(), 2)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        self._writers.add(writer)
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                lines = head[:-4].split(b"\r\n")
                method, target, _ = lines[0].decode("latin-1").split(" ", 2)
                headers = _parse_headers(lines[1:])
                lower = {k.lower(): v for k, v in headers}
                if lower.get("transfer-encoding", "").lower() == "chunked":
                    body = await _read_chunked(reader)
                elif "content-length" in lower:
                    body = await reader.readexactly(int(lower["content-length"]))
                else:
                    body = b""
                self.requests.append(RecordedRequest(method, target, headers, body))
                if self.never_answer:
                    await asyncio.Event().wait()
                if self.delay:
                    await asyncio.sleep(self.delay)
                if self.sse:
                    writer.write(
                        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                        b"Transfer-Encoding: chunked\r\n\r\n"
                    )
                    writer.write(b"%x\r\n%s\r\n" % (len(self.SSE_FIRST), self.SSE_FIRST))
                    await writer.drain()
                    await asyncio.sleep(1.5)
                    writer.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(self.SSE_SECOND), self.SSE_SECOND))
                    await writer.drain()
                    continue
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Content-Length: %d\r\n\r\n%s" % (len(OK_BODY), OK_BODY)
                )
                await writer.drain()
        except (
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
            ConnectionError,
            ssl.SSLError,
            ValueError,
            OSError,
        ):
            pass
        finally:
            self._writers.discard(writer)
            writer.close()
            if task is not None:
                self._tasks.discard(task)


# --------------------------------------------------------------------------- raw client


@dataclass
class RawResponse:
    status: int
    headers: list[tuple[str, str]]
    body: bytes
    head: bytes = field(default=b"", repr=False)

    def header(self, name: str) -> str | None:
        for k, v in self.headers:
            if k.lower() == name.lower():
                return v
        return None

    def json(self) -> Any:
        return json.loads(self.body)


def _parse_chunked_body(data: bytes) -> tuple[bytes, int] | None:
    pos = 0
    body = bytearray()
    while True:
        end = data.find(b"\r\n", pos)
        if end < 0:
            return None
        size = int(data[pos:end].split(b";")[0].strip(), 16)
        pos = end + 2
        if size == 0:
            while True:
                end = data.find(b"\r\n", pos)
                if end < 0:
                    return None
                line = data[pos:end]
                pos = end + 2
                if line == b"":
                    return bytes(body), pos
        if len(data) < pos + size + 2:
            return None
        body += data[pos : pos + size]
        pos += size + 2


def parse_response(
    data: bytes, eof: bool, connect: bool = False
) -> tuple[RawResponse, int] | None:
    """Parse one complete response from the start of `data`; None if more bytes are needed.

    `connect=True` means the request was CONNECT: a 2xx answer ends at the blank line
    (RFC 9110 section 8.6, no body and no Content-Length).
    """
    end = data.find(b"\r\n\r\n")
    if end < 0:
        return None
    lines = data[:end].split(b"\r\n")
    status = int(lines[0].split(b" ")[1])
    headers = _parse_headers(lines[1:])
    lower = {k.lower(): v for k, v in headers}
    start = end + 4
    head = data[:start]
    if 100 <= status < 200 or status in (204, 304) or (connect and 200 <= status < 300):
        return RawResponse(status, headers, b"", head), start
    if lower.get("transfer-encoding", "").lower() == "chunked":
        parsed = _parse_chunked_body(data[start:])
        if parsed is None:
            return None
        body, used = parsed
        return RawResponse(status, headers, body, head), start + used
    if "content-length" in lower:
        length = int(lower["content-length"])
        if len(data) < start + length:
            return None
        return RawResponse(status, headers, data[start : start + length], head), start + length
    if not eof:
        return None
    return RawResponse(status, headers, data[start:], head), len(data)


class RawConn(asyncio.Protocol):
    """A raw TCP client that keeps every byte received, even if the peer resets afterwards."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.transport: asyncio.Transport | None = None
        self.closed = asyncio.Event()
        self._data = asyncio.Event()

    @classmethod
    async def connect(cls, port: int) -> RawConn:
        loop = asyncio.get_running_loop()
        _, proto = await loop.create_connection(cls, "127.0.0.1", port)
        return proto

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        assert isinstance(transport, asyncio.Transport)
        self.transport = transport

    def data_received(self, data: bytes) -> None:
        self.buf += data
        self._data.set()

    def eof_received(self) -> bool | None:
        self._data.set()
        return None

    def connection_lost(self, exc: Exception | None) -> None:
        self.closed.set()
        self._data.set()

    def send(self, data: bytes) -> None:
        assert self.transport is not None
        self.transport.write(data)

    async def response(self, timeout: float = 5.0, connect: bool = False) -> RawResponse:
        async with asyncio.timeout(timeout):
            while True:
                parsed = parse_response(bytes(self.buf), eof=self.closed.is_set(), connect=connect)
                if parsed is not None:
                    resp, used = parsed
                    del self.buf[:used]
                    return resp
                if self.closed.is_set():
                    raise ConnectionError(f"closed before a complete response: {bytes(self.buf)!r}")
                self._data.clear()
                await self._data.wait()

    async def wait_closed(self, timeout: float = 2.0) -> None:
        await asyncio.wait_for(self.closed.wait(), timeout)

    async def start_tls(self, ctx: ssl.SSLContext, server_hostname: str) -> ssl.SSLObject:
        assert self.transport is not None
        loop = asyncio.get_running_loop()
        new = await loop.start_tls(self.transport, self, ctx, server_hostname=server_hostname)
        assert new is not None
        self.transport = new
        obj = new.get_extra_info("ssl_object")
        assert isinstance(obj, ssl.SSLObject)
        return obj

    def close(self) -> None:
        if self.transport is not None:
            self.transport.close()


def request_bytes(
    method: str,
    target: str,
    host: str,
    headers: list[tuple[str, str]] | None = None,
    body: bytes | None = None,
) -> bytes:
    """A raw HTTP/1.1 request; Content-Length is added when `body` is given."""
    lines = [f"{method} {target} HTTP/1.1", f"Host: {host}"]
    lines += [f"{k}: {v}" for k, v in headers or []]
    if body is not None:
        lines.append(f"Content-Length: {len(body)}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + (body or b"")


async def raw_exchange(proxy_port: int, data: bytes, timeout: float = 5.0) -> RawResponse:
    conn = await RawConn.connect(proxy_port)
    try:
        conn.send(data)
        return await conn.response(timeout)
    finally:
        conn.close()


# --------------------------------------------------------------------------- misc


def closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        port: int = s.getsockname()[1]
    return port


async def eventually(pred: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while not pred():
        if time.monotonic() > deadline:
            raise AssertionError(f"condition not met within {timeout} s")
        await asyncio.sleep(0.01)


def error_envelope(err_type: str, message: str) -> dict[str, Any]:
    return {"type": "error", "error": {"type": err_type, "message": message}}


ERRORS: dict[int, tuple[str, str]] = {
    400: ("invalid_request", "Malformed request"),
    413: ("request_too_large", "Request body exceeds the inspection limit"),
    415: ("unsupported_encoding", "Content-Encoding cannot be inspected"),
    431: ("request_header_too_large", "Request headers too large"),
    501: ("not_implemented", "Protocol upgrade is not supported"),
    502: ("bad_gateway", "Upstream connection failed"),
}


def assert_proxy_error(
    status: int, headers: list[tuple[str, str]], body: bytes, expected_status: int
) -> None:
    """Check a proxy-generated error: status, envelope, JSON type, Content-Length, close."""
    assert status == expected_status, (status, body)
    lower = {k.lower(): v for k, v in headers}
    assert lower.get("content-type", "").startswith("application/json")
    assert lower.get("content-length") == str(len(body))
    assert lower.get("connection", "").lower() == "close"
    err_type, message = ERRORS[expected_status]
    assert json.loads(body) == error_envelope(err_type, message)


def log_events(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    """Every JSON log message from the `dlp_proxy` logger."""
    events: list[dict[str, Any]] = []
    for rec in caplog.records:
        if rec.name == "dlp_proxy" or rec.name.startswith("dlp_proxy."):
            with contextlib.suppress(ValueError):
                value = json.loads(rec.getMessage())
                if isinstance(value, dict):
                    events.append(value)
    return events


def all_log_text(caplog: pytest.LogCaptureFixture) -> str:
    """Message plus formatted exception and stack of every captured record."""
    fmt = logging.Formatter()
    parts: list[str] = []
    for rec in caplog.records:
        parts.append(rec.getMessage())
        if rec.exc_info:
            parts.append(fmt.formatException(rec.exc_info))
        if rec.exc_text:
            parts.append(rec.exc_text)
        if rec.stack_info:
            parts.append(rec.stack_info)
    return "\n".join(parts)
