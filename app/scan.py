"""Body inspection: JSON or text, scan, redact, counts and masked hints (FR-8, FR-11, FR-12)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from app.detectors import DETECTORS, Match
from app.http1 import BadRequest

TOKENS = {"email": "[REDACTED_EMAIL]", "ssn": "[REDACTED_SSN]"}
MAX_HINTS = 3
# Sniffed JSON (A12): optional UTF-8 BOM, JSON whitespace, then { or [.
_JSON_SNIFF = re.compile(rb"\A(?:\xef\xbb\xbf)?[ \t\r\n]*[\[{]")


@dataclass(frozen=True)
class ScanOutcome:
    body: bytes
    counts: dict[str, int]
    hints: dict[str, list[str]]


def mask(m: Match) -> str:
    if m.type == "email":
        local, _, domain = m.value.rpartition("@")
        return f"{local[:1]}***@{domain}"
    return f"***-**-{m.value[-4:]}"


@dataclass
class _Scanner:
    redact_types: frozenset[str]
    counts: dict[str, int] = field(default_factory=dict)
    hints: dict[str, list[str]] = field(default_factory=dict)
    changed: bool = False

    def text(self, text: str) -> str:
        matches = [m for detect in DETECTORS.values() for m in detect(text)]
        if not matches:
            return text
        for m in matches:
            self.counts[m.type] = self.counts.get(m.type, 0) + 1
            hints = self.hints.setdefault(m.type, [])
            if len(hints) < MAX_HINTS:
                hints.append(mask(m))
        # Overlaps: earliest start, then longest, wins the span.
        chosen = sorted(
            (m for m in matches if m.type in self.redact_types),
            key=lambda m: (m.start, m.start - m.end),
        )
        parts: list[str] = []
        pos = 0
        for m in chosen:
            if m.start < pos:
                continue
            parts += [text[pos : m.start], TOKENS[m.type]]
            pos = m.end
        if not parts:
            return text
        self.changed = True
        parts.append(text[pos:])
        return "".join(parts)

    def walk(self, obj: object) -> object:
        if isinstance(obj, str):
            return self.text(obj)
        if isinstance(obj, _Pairs):
            # Every pair is scanned, keys too, so values of repeated keys are never skipped;
            # the rebuilt dict keeps the later value of a repeated or colliding key.
            return {self.text(k): self.walk(v) for k, v in obj}
        if isinstance(obj, list):
            return [self.walk(v) for v in obj]
        return obj


class _Pairs(list[tuple[str, object]]):
    """A JSON object as all of its (key, value) pairs, duplicates included."""


def _is_json(content_type: str | None) -> bool:
    media = (content_type or "").split(";", 1)[0].strip().lower()
    return media == "application/json" or media.endswith("+json")


def _charset_is_utf8(content_type: str | None) -> bool:
    for param in (content_type or "").split(";")[1:]:
        name, _, value = param.partition("=")
        if name.strip().lower() == "charset":
            return value.strip().strip('"').lower() in ("utf-8", "utf8")
    return True  # no charset: JSON is UTF-8 (RFC 8259)


def _inspect_json(body: bytes, redact_types: frozenset[str]) -> ScanOutcome:
    # NaN/Infinity are parsed (lenient upstreams accept them), so their strings get scanned too.
    # utf-8-sig strips a leading BOM, so BOM-prefixed JSON is decoded and scanned too.
    obj = json.loads(body.decode("utf-8-sig"), object_pairs_hook=_Pairs)
    scanner = _Scanner(redact_types)
    new = scanner.walk(obj)
    if not scanner.changed:
        return ScanOutcome(body, scanner.counts, scanner.hints)  # unchanged: same bytes object
    try:
        out = json.dumps(new, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        encoded = out.encode("utf-8")
    except ValueError:
        # NaN, 1e999 or a lone \ud800: the redaction cannot be applied, so fail closed
        # (A7 row 15).
        raise BadRequest() from None
    return ScanOutcome(encoded, scanner.counts, scanner.hints)


def inspect_body(
    body: bytes, content_type: str | None, redact_types: frozenset[str]
) -> ScanOutcome:
    """Scan as JSON when declared or sniffed (FR-20, A12), else as text.

    Raises BadRequest for JSON that was parsed but cannot be fully inspected and redacted
    (A7 rows 15-17).
    """
    declared = _is_json(content_type)
    # FR-20: the Content-Type is not trusted; a body that looks like JSON is parsed as JSON.
    if declared or _JSON_SNIFF.match(body):
        if declared and not _charset_is_utf8(content_type):
            # UTF-16 or another charset cannot be decoded and scanned here: fail closed (row 17).
            raise BadRequest()
        try:
            return _inspect_json(body, redact_types)
        except (json.JSONDecodeError, UnicodeDecodeError):
            pass  # not JSON or not UTF-8 (nothing was decoded): scan as text
        except (RecursionError, ValueError):
            # Too deep, or a valid number json.loads refuses (over 4300 digits): its \u escapes
            # cannot be scanned, so fail closed (A7 row 15).
            raise BadRequest() from None
    scanner = _Scanner(redact_types)
    new = scanner.text(body.decode("utf-8", "surrogateescape"))
    if not scanner.changed:
        return ScanOutcome(body, scanner.counts, scanner.hints)
    return ScanOutcome(new.encode("utf-8", "surrogateescape"), scanner.counts, scanner.hints)
