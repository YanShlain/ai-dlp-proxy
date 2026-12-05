"""ProxyServer: listener, CONNECT tunnel or MITM, the inspection pipeline, graceful stop."""

from __future__ import annotations

import asyncio
import contextlib
import ssl
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from app import http1, logs, scan
from app.config import Config
from app.http1 import BadGateway, BadRequest, Message, ProxyError
from app.mitm import CertAuthority
from app.policy import decide

OFFLOAD_BYTES = 65_536  # bodies this big or bigger are scanned in a worker thread (FR-7)
UPSTREAM_READ_LIMIT = 1 << 20
# No Content-Length: RFC 9110 section 8.6 forbids it on a 2xx answer to CONNECT.
_ESTABLISHED = b"HTTP/1.1 200 Connection Established\r\n\r\n"


def _split_authority(authority: str, default_port: int | None) -> tuple[str, int]:
    """`host:port` (IPv6 in brackets) to (lower-cased host without trailing dot, port)."""
    host, port_text = authority, ""
    if authority.startswith("["):
        end = authority.find("]")
        if end < 0:
            raise BadRequest
        host, rest = authority[1:end], authority[end + 1 :]
        if rest:
            if not rest.startswith(":"):
                raise BadRequest
            port_text = rest[1:]
    elif ":" in authority:
        host, port_text = authority.rsplit(":", 1)
    if port_text:
        if not port_text.isascii() or not port_text.isdigit():
            raise BadRequest
        port = int(port_text)
    elif default_port is not None:
        port = default_port
    else:
        raise BadRequest
    host = host.lower().rstrip(".")
    if not host or not 1 <= port <= 65535 or "@" in host:
        raise BadRequest
    return host, port


@dataclass(frozen=True)
class _Target:
    """Where a request goes upstream."""

    host: str
    port: int
    tls: bool
    path: str
    authority: str


class ProxyServer:
    def __init__(self, config: Config, *, upstream_ssl: ssl.SSLContext | None = None) -> None:
        self._config = config
        # Upstream TLS is always verified: the system default or an injected verifying context.
        if upstream_ssl is None:
            upstream_ssl = ssl.create_default_context()
            upstream_ssl.set_alpn_protocols(["http/1.1"])  # design.md: ALPN on both MITM sides
        self._upstream_ssl = upstream_ssl
        self._ai_hosts = frozenset(config.ai_hosts)
        self._policy: dict[str, str] = dict(config.policy.model_dump())
        self._redact_types = frozenset(t for t, a in self._policy.items() if a == "redact")
        # Only a non-default option is passed, so the call keeps its three-argument form (the
        # tests replace inspect_body with a three-argument fake).
        self._scan_options: dict[str, bool] = {"ssn_strict": True} if config.ssn_strict else {}
        self._timeout = config.idle_timeout_seconds
        self._server: asyncio.Server | None = None
        self._port = 0
        self._ca: CertAuthority | None = None
        self._conns: set[asyncio.Task[object]] = set()
        self._idle: set[asyncio.Task[object]] = set()
        self._stopping = False
        self._stopped = asyncio.Event()

    # ------------------------------------------------------------------ lifecycle

    async def start(self) -> None:
        self._ca = CertAuthority.load_or_create(self._config.ca_dir)
        self._server = await asyncio.start_server(
            self._on_client,
            self._config.listen_host,
            self._config.listen_port,
            limit=http1.MAX_HEAD,
        )
        self._port = self._server.sockets[0].getsockname()[1]

    @property
    def port(self) -> int:
        return self._port

    @property
    def ca(self) -> CertAuthority:
        assert self._ca is not None
        return self._ca

    @property
    def active_connections(self) -> int:
        return len(self._conns)

    async def serve_forever(self) -> None:
        await self._stopped.wait()

    async def stop(self) -> None:
        """Refuse new connections, let in-flight requests finish within the grace period (FR-15)."""
        if self._server is None or self._stopping:
            return
        self._stopping = True
        self._server.close()
        for task in list(self._idle):
            task.cancel()
        if self._conns:
            _, pending = await asyncio.wait(
                set(self._conns), timeout=self._config.shutdown_grace_seconds
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.wait(pending)
        self._stopped.set()

    # ------------------------------------------------------------------ connections

    async def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._conns.add(task)
        try:
            await self._serve(reader, writer, None)
        except Exception as exc:  # never let a connection error escape the task
            logs.protocol_error("", exc)
        finally:
            writer.close()
            self._conns.discard(task)
            self._idle.discard(task)

    async def _serve(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        mitm: tuple[str, int] | None,
    ) -> None:
        """Request loop on one client connection (keep-alive, NFR-7)."""
        task = asyncio.current_task()
        assert task is not None
        while not self._stopping:
            self._idle.add(task)
            try:
                req = await http1.read_request_head(reader, self._timeout)
            except ProxyError as err:
                await self._send_error(writer, err)
                return
            except (TimeoutError, OSError):
                return
            finally:
                self._idle.discard(task)
            if req is None:
                return
            try:
                keep = await self._handle(req, reader, writer, mitm)
            except ProxyError as err:
                logs.protocol_error(mitm[0] if mitm else "", err)
                await self._send_error(writer, err)
                return
            if not keep:
                return

    async def _send_error(
        self, writer: asyncio.StreamWriter, err: ProxyError, data_types: list[str] | None = None
    ) -> None:
        message = err.message
        if isinstance(err, http1.Blocked) and data_types:
            message = http1.blocked_message(data_types)
        writer.write(http1.error_response(err.status, err.err_type, message, data_types))
        with contextlib.suppress(OSError, TimeoutError):
            async with asyncio.timeout(self._timeout):
                await writer.drain()

    async def _handle(
        self,
        req: Message,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        mitm: tuple[str, int] | None,
    ) -> bool:
        method, target, version = req.start

        if method == "CONNECT" and mitm is None:
            await self._connect(target, reader, writer)
            return False

        if mitm is not None:
            if not target.startswith("/"):
                raise BadRequest
            host, port = mitm
            to = _Target(host, port, True, target, f"{host}:{port}")
            inspect = True  # Man-In-The-Middle exists only for AI hosts
        else:
            # Plain proxy: absolute-form http:// only; origin-form to the proxy itself is a 400.
            url = urlsplit(target)
            if url.scheme.lower() != "http" or not url.netloc or "@" in url.netloc:
                raise BadRequest
            host, port = _split_authority(url.netloc, 80)
            path = (url.path or "/") + (f"?{url.query}" if url.query else "")
            to = _Target(host, port, False, path, url.netloc)

            # Inspect the AI hosts only, decided per request from the URI host (where
            # the proxy connects), never from the Host header.
            inspect = to.host in self._ai_hosts

        if req.values("upgrade"):
            raise http1.UpgradeNotSupported

        if inspect:
            limit = self._config.max_body_bytes
            body = await http1.read_body(
                req, reader, writer, limit, self._timeout, self._config.on_oversize == "pass"
            )
        else:
            body = await http1.read_passthrough(req, writer, self._timeout)

        return await self._forward(req, body, to, version, reader, writer, inspect)

    async def _scan(
        self, req: Message, body: http1.Body, host: str
    ) -> tuple[bytes, str, dict[str, int], dict[str, list[str]]]:
        """Scan the body and decide: (data to send, action, counts, hints) (FR-29)."""
        data = body.data
        action = "allow"
        counts: dict[str, int] = {}
        hints: dict[str, list[str]] = {}
        try:
            # scan.inspect_body is looked up at call time (tests monkeypatch it).
            if len(data) >= OFFLOAD_BYTES:
                outcome = await asyncio.to_thread(
                    scan.inspect_body,
                    data,
                    req.get("content-type"),
                    self._redact_types,
                    **self._scan_options,
                )
            else:
                outcome = scan.inspect_body(
                    data, req.get("content-type"), self._redact_types, **self._scan_options
                )
            action = decide(outcome.counts, self._policy)
            counts, hints = outcome.counts, outcome.hints
            data = outcome.body
        except ProxyError:
            raise  # JSON that cannot be fully redacted is a 400, never fail-open
        except Exception as exc:
            # Fail open (FR-13): forward the original body.
            logs.inspection_error(host, exc)
            data, action = body.data, "allow"
        if data is body.data:
            # Unchanged by the scan, or fail-open: forward the original bytes, still
            # compressed if they came compressed. Bytes change only after a redaction.
            data = body.raw
        return data, action, counts, hints

    async def _forward(
        self,
        req: Message,
        body: http1.Body,
        to: _Target,
        version: str,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        inspect: bool,
    ) -> bool:
        started = time.monotonic()
        host = to.host
        method = req.start[0]
        data = body.data
        action: str = "allow"
        counts: dict[str, int] = {}
        hints: dict[str, list[str]] = {}
        skip = body.skip
        if not inspect:
            action = "passthrough"  # non-AI host: never scanned, bytes streamed as sent (FR-25)
        elif skip is not None:
            # Over the limit with on_oversize "pass": fail open, forward unscanned, log it.
            logs.oversize_skipped(host, skip.reason)
            action = "skipped"
        elif data:
            data, action, counts, hints = await self._scan(req, body, host)

        def log(status: int) -> None:
            duration = int((time.monotonic() - started) * 1000)
            logs.request(host, method, action, counts, hints, status, duration)

        if action == "block":
            # Decided before any upstream connection exists: zero bytes leave (FR-11).
            await self._send_error(writer, http1.Blocked(), sorted(counts))
            log(403)
            return False

        framing: str | None = None
        if skip is not None:
            framing, data = http1.skipped_request_start(skip, data)
        head = http1.upstream_head(req, to.path, to.authority, body, data, framing)
        up_writer: asyncio.StreamWriter | None = None
        try:
            try:
                async with asyncio.timeout(self._timeout):
                    up_reader, up_writer = await asyncio.open_connection(
                        host,
                        to.port,
                        ssl=self._upstream_ssl if to.tls else None,
                        server_hostname=host if to.tls else None,
                        limit=UPSTREAM_READ_LIMIT,
                    )
                    up_writer.write(head + data)
                    await up_writer.drain()
                if skip is not None:  # the rest of an unread body, piece by piece
                    await http1.relay_request_rest(skip, reader, up_writer, self._timeout)
                # The model may think for minutes before the head: its own, longer timeout.
                wait = self._config.upstream_response_timeout_seconds
                resp = await http1.read_response_head(up_reader, wait)
                while 100 <= resp.status < 200:  # interim responses are relayed as they come
                    writer.write(resp.raw)
                    resp = await http1.read_response_head(up_reader, wait)
            except (OSError, TimeoutError, EOFError, ValueError, asyncio.LimitOverrunError) as exc:
                logs.upstream_error(host, exc)
                await self._send_error(writer, BadGateway())
                log(502)
                return False
            writer.write(resp.raw)
            try:
                close_delimited = await http1.relay_body(
                    resp, method, up_reader, writer, self._timeout
                )
            except (OSError, TimeoutError, EOFError, ValueError, asyncio.LimitOverrunError) as exc:
                logs.upstream_error(host, exc)
                log(resp.status)
                return False
            log(resp.status)
        finally:
            if up_writer is not None:
                up_writer.close()
        return (
            not close_delimited
            and version == "HTTP/1.1"
            and "close" not in req.tokens("connection")
            and "close" not in resp.head.tokens("connection")
        )

    # ------------------------------------------------------------------ CONNECT

    async def _connect(
        self, target: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        host, port = _split_authority(target, None)
        if host in self._ai_hosts:
            writer.write(_ESTABLISHED)
            async with asyncio.timeout(self._timeout):
                await writer.drain()
            try:
                await writer.start_tls(
                    self.ca.server_context(host), ssl_handshake_timeout=self._timeout
                )
            except (OSError, TimeoutError, EOFError) as exc:
                logs.client_tls_error(host, exc)
                return
            await self._serve(reader, writer, (host, port))
            return
        try:
            async with asyncio.timeout(self._timeout):
                up_reader, up_writer = await asyncio.open_connection(host, port)
        except (OSError, TimeoutError) as exc:
            logs.upstream_error(host, exc)
            await self._send_error(writer, BadGateway())
            return
        try:
            writer.write(_ESTABLISHED)
            # Not an AI host: a raw byte pipe, nothing is inspected (FR-3). The tunnel is idle
            # only when neither direction moved for the idle timeout: one silent side (a client
            # waiting on a long download) must not cut the other.
            last_seen = [time.monotonic()]
            pipes = {
                asyncio.create_task(self._pipe(reader, up_writer, last_seen)),
                asyncio.create_task(self._pipe(up_reader, writer, last_seen)),
                asyncio.create_task(self._idle_watch(last_seen)),
            }
            try:
                await asyncio.wait(pipes, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for pipe in pipes:
                    pipe.cancel()
                await asyncio.wait(pipes)
        finally:
            up_writer.close()

    async def _pipe(
        self, src: asyncio.StreamReader, dst: asyncio.StreamWriter, last_seen: list[float]
    ) -> None:
        with contextlib.suppress(OSError, TimeoutError):
            while True:
                data = await src.read(http1.COPY_SIZE)  # idle is judged by _idle_watch
                if not data:
                    return
                last_seen[0] = time.monotonic()
                dst.write(data)
                async with asyncio.timeout(self._timeout):
                    await dst.drain()

    async def _idle_watch(self, last_seen: list[float]) -> None:
        """Returns once no byte moved in either direction for the idle timeout."""
        while (left := last_seen[0] + self._timeout - time.monotonic()) > 0:
            await asyncio.sleep(left)
