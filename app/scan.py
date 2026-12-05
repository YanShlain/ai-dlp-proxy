"""Body inspection: JSON or text, scan, redact, counts and masked hints (FR-8, FR-11, FR-12)."""

from __future__ import annotations

import json
import re
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass, field

from app.detectors import Match, detectors_for
from app.http1 import BadRequest

TOKENS = {"email": "[REDACTED_EMAIL]", "ssn": "[REDACTED_SSN]"}
MAX_HINTS = 3
# Sniffed JSON (A12): optional UTF-8 BOM, JSON whitespace, then { or [.
_JSON_SNIFF = re.compile(rb"\A(?:\xef\xbb\xbf)?[ \t\r\n]*[\[{]")


# Forms that hide a value from the detectors: invisible format characters (soft hyphen,
# zero-width space and joiners, word joiner, BOM) are removed; full-width ASCII, the small
# commercial at, %40 and &#64; become plain ASCII; the Unicode dashes (U+2010-U+2015, minus
# sign U+2212) become "-" one for one (FR-26).
_DISGUISED = re.compile(
    r"[\u00ad\u180e\u200b-\u200f\u2060-\u2064\ufeff]|[\uff01-\uff5e]|\ufe6b|%40|&#64;"
    r"|[\u2010-\u2015\u2212]"
)
SpanMap = Callable[[int, int], tuple[int, int]]


def _plain(piece: str) -> str:
    if len(piece) > 1 or piece == "\ufe6b":
        return "@"  # %40, &#64; or the small commercial at
    if "\uff01" <= piece <= "\uff5e":
        return chr(ord(piece) - 0xFEE0)  # full-width ASCII
    if "\N{HYPHEN}" <= piece <= "\N{HORIZONTAL BAR}" or piece == "\N{MINUS SIGN}":
        return "-"  # Unicode dash or minus sign
    return ""  # invisible format character


def normalize(text: str) -> tuple[str, SpanMap]:
    """Return the text the detectors see, and a map from its spans back to `text`."""
    if text.isascii() and "%40" not in text and "&#64;" not in text:
        return text, lambda start, end: (start, end)
    parts: list[str] = []
    # One entry per replaced piece: normalized start, original start, new and old length.
    norm_at: list[int] = []
    pieces: list[tuple[int, int, int]] = []
    pos = npos = 0
    for m in _DISGUISED.finditer(text):
        parts.append(text[pos : m.start()])
        npos += m.start() - pos
        new = _plain(m.group())
        parts.append(new)
        norm_at.append(npos)
        pieces.append((m.start(), len(new), m.end() - m.start()))
        npos += len(new)
        pos = m.end()
    if not pieces:
        return text, lambda start, end: (start, end)
    parts.append(text[pos:])

    def to_orig(i: int, *, end: bool) -> int:
        # For an end offset, place the last character, then step past it.
        k = bisect_right(norm_at, i - end) - 1
        if k < 0:
            return i
        orig, new_len, old_len = pieces[k]
        inside = norm_at[k] + new_len
        if i - end < inside:
            return orig + (old_len if end else 0)
        return orig + old_len + (i - inside)

    return "".join(parts), lambda start, end: (to_orig(start, end=False), to_orig(end, end=True))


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
    ssn_strict: bool = False
    counts: dict[str, int] = field(default_factory=dict)
    hints: dict[str, list[str]] = field(default_factory=dict)
    changed: bool = False
    repeated: bool = False

    def text(self, text: str) -> str:
        # Detect on the normalized text, redact the matching span of the original text.
        norm, to_orig = normalize(text)
        matches = [m for detect in detectors_for(self.ssn_strict) for m in detect(norm)]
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
        pos = npos = 0
        for m in chosen:
            if m.start < npos:
                continue
            start, end = to_orig(m.start, m.end)
            parts += [text[pos:start], TOKENS[m.type]]
            pos, npos = end, m.end
        if not parts:
            return text
        self.changed = True
        parts.append(text[pos:])
        return "".join(parts)

    def walk(self, obj: object) -> object:
        if isinstance(obj, str):
            return self.text(obj)
        if isinstance(obj, _Pairs):
            # Every pair is scanned, keys too, so values of repeated keys are never skipped.
            # FR-28: a dict only when no scanned key repeats; otherwise keep every pair in order.
            pairs = _Pairs((self.text(k), self.walk(v)) for k, v in obj)
            rebuilt = dict(pairs)
            if len(rebuilt) == len(pairs):
                return rebuilt
            self.repeated = True
            return pairs
        if isinstance(obj, list):
            return [self.walk(v) for v in obj]
        return obj


class _Pairs(list[tuple[str, object]]):
    """A JSON object as all of its (key, value) pairs, duplicates included."""


def _dump(obj: object) -> str:
    """Compact JSON like json.dumps, but an object given as _Pairs keeps repeated keys (FR-28)."""
    if isinstance(obj, (dict, _Pairs)):  # _Pairs before list: it subclasses list
        items = obj.items() if isinstance(obj, dict) else obj
        inner = ",".join(f"{json.dumps(k, ensure_ascii=False)}:{_dump(v)}" for k, v in items)
        return "{" + inner + "}"
    if isinstance(obj, list):
        return "[" + ",".join(_dump(v) for v in obj) + "]"
    return json.dumps(obj, ensure_ascii=False, allow_nan=False)


def _is_json(content_type: str | None) -> bool:
    media = (content_type or "").split(";", 1)[0].strip().lower()
    return media == "application/json" or media.endswith("+json")


def _charset_is_utf8(content_type: str | None) -> bool:
    for param in (content_type or "").split(";")[1:]:
        name, _, value = param.partition("=")
        if name.strip().lower() == "charset":
            return value.strip().strip('"').lower() in ("utf-8", "utf8")
    return True  # no charset: JSON is UTF-8 (RFC 8259)


def _inspect_json(body: bytes, redact_types: frozenset[str], ssn_strict: bool) -> ScanOutcome:
    # NaN/Infinity are parsed (lenient upstreams accept them), so their strings get scanned too.
    # utf-8-sig strips a leading BOM, so BOM-prefixed JSON is decoded and scanned too.
    obj = json.loads(body.decode("utf-8-sig"), object_pairs_hook=_Pairs)
    scanner = _Scanner(redact_types, ssn_strict)
    new = scanner.walk(obj)
    if not scanner.changed:
        return ScanOutcome(body, scanner.counts, scanner.hints)  # unchanged: same bytes object
    try:
        if scanner.repeated:
            out = _dump(new)  # repeated keys: the pair-preserving encoder (FR-28)
        else:
            out = json.dumps(new, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        encoded = out.encode("utf-8")
    except ValueError:
        # NaN, 1e999 or a lone \ud800: the redaction cannot be applied, so fail closed
        # (A7 row 15).
        raise BadRequest() from None
    return ScanOutcome(encoded, scanner.counts, scanner.hints)


def inspect_body(
    body: bytes,
    content_type: str | None,
    redact_types: frozenset[str],
    ssn_strict: bool = False,
) -> ScanOutcome:
    """Scan as JSON when declared or sniffed (FR-20, A12), else as text.

    Raises BadRequest for JSON that was parsed but cannot be fully inspected and redacted
    (A7 rows 15-17), and for a complete JSON value followed by more text (FR-27).
    """
    declared = _is_json(content_type)
    # FR-20: the Content-Type is not trusted; a body that looks like JSON is parsed as JSON.
    if declared or _JSON_SNIFF.match(body):
        if declared and not _charset_is_utf8(content_type):
            # UTF-16 or another charset cannot be decoded and scanned here: fail closed (row 17).
            raise BadRequest()
        try:
            return _inspect_json(body, redact_types, ssn_strict)
        except json.JSONDecodeError as exc:
            if exc.msg == "Extra data":
                # FR-27: JSON followed by trailing text is never text-scanned: fail closed.
                raise BadRequest() from None
            # not JSON: scan as text
        except UnicodeDecodeError:
            pass  # not UTF-8 (nothing was decoded): scan as text
        except (RecursionError, ValueError):
            # Too deep, or a valid number json.loads refuses (over 4300 digits): its \u escapes
            # cannot be scanned, so fail closed (A7 row 15).
            raise BadRequest() from None
    scanner = _Scanner(redact_types, ssn_strict)
    new = scanner.text(body.decode("utf-8", "surrogateescape"))
    if not scanner.changed:
        return ScanOutcome(body, scanner.counts, scanner.hints)
    return ScanOutcome(new.encode("utf-8", "surrogateescape"), scanner.counts, scanner.hints)
