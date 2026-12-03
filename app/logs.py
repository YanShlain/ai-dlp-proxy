"""JSON log lines (FR-12, NFR-8).

Every helper accepts only host, method, action, types, counts, masked hints, status and
exception class names, so no full email or SSN value can reach a log record.
"""

from __future__ import annotations

import json
import logging

logger = logging.getLogger("dlp_proxy")


def _emit(level: int, fields: dict[str, object]) -> None:
    logger.log(level, json.dumps(fields, separators=(",", ":")))


def listening(host: str, port: int, ca: str) -> None:
    _emit(logging.INFO, {"event": "listening", "host": host, "port": port, "ca": ca})


def request(
    host: str,
    method: str,
    action: str,
    types: dict[str, int],
    hints: dict[str, list[str]],
    status: int,
    duration_ms: int,
) -> None:
    _emit(
        logging.INFO,
        {
            "event": "request",
            "host": host,
            "method": method,
            "action": action,
            "types": types,
            "hints": hints,
            "status": status,
            "duration_ms": duration_ms,
        },
    )


def _error(level: int, event: str, host: str, exc: BaseException) -> None:
    # Only the class name: str(exc) may carry the request body (FM-1).
    _emit(level, {"event": event, "host": host, "error": type(exc).__name__})


def inspection_error(host: str, exc: BaseException) -> None:
    _error(logging.ERROR, "inspection_error", host, exc)


def oversize_skipped(host: str, reason: str) -> None:
    """A body over the limit was forwarded without inspection (reason is a fixed word)."""
    _emit(logging.ERROR, {"event": "oversize_skipped", "host": host, "reason": reason})


def upstream_error(host: str, exc: BaseException) -> None:
    _error(logging.WARNING, "upstream_error", host, exc)


def client_tls_error(host: str, exc: BaseException) -> None:
    _error(logging.WARNING, "client_tls_error", host, exc)


def protocol_error(host: str, exc: BaseException) -> None:
    _error(logging.INFO, "protocol_error", host, exc)
