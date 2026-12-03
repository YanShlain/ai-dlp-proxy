"""Email and US SSN detectors (FR-5, FR-6).

Email trade-offs: the pattern catches the addresses people actually type, including
plus-addressing, subdomains and multi-part TLDs. It misses quoted local parts, IP-literal domains
and internationalized (non-ASCII) addresses, and accepts some RFC-invalid forms such as
`a..b@x.io`. For a DLP gate, over-matching costs a redaction and under-matching costs a leak.

Both patterns use ASCII classes only and anchoring lookbehinds, so a scan is linear (FM-12).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

_EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@"
    r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}(?![A-Za-z0-9-])"
)
# Area not 000, 666 or 9xx; group not 00; serial not 0000; no digit neighbours.
_SSN = re.compile(
    r"(?<![0-9])(?<![0-9]-)(?!000|666|9[0-9]{2})[0-9]{3}-(?!00)[0-9]{2}-(?!0000)[0-9]{4}(?!-?[0-9])"
)


@dataclass(frozen=True)
class Match:
    type: str
    start: int  # str index
    end: int  # exclusive
    value: str


def _find(kind: str, pattern: re.Pattern[str], text: str) -> list[Match]:
    return [Match(kind, m.start(), m.end(), m.group()) for m in pattern.finditer(text)]


def find_emails(text: str) -> list[Match]:
    return _find("email", _EMAIL, text)


def find_ssns(text: str) -> list[Match]:
    return _find("ssn", _SSN, text)


DETECTORS: dict[str, Callable[[str], list[Match]]] = {"email": find_emails, "ssn": find_ssns}
