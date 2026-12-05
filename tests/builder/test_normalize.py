"""Normalization before detection: hidden characters and encoded forms cannot hide a value."""

from __future__ import annotations

import pytest

from app.scan import inspect_body, normalize

BOTH = frozenset({"email", "ssn"})
ZWSP, SHY, FW_AT = "\u200b", "\u00ad", "\uff20"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"mail ja{ZWSP}ne@example.com now", "mail [REDACTED_EMAIL] now"),
        (f"mail jane@exa{SHY}mple.com now", "mail [REDACTED_EMAIL] now"),
        (f"mail jane{FW_AT}example.com now", "mail [REDACTED_EMAIL] now"),
        ("mail jane%40example.com now", "mail [REDACTED_EMAIL] now"),
        ("mail jane&#64;example.com now", "mail [REDACTED_EMAIL] now"),
        ("ssn \uff11\uff12\uff13-45-6789 x", "ssn [REDACTED_SSN] x"),
        (f"ssn 123-45-{ZWSP}6789 x", "ssn [REDACTED_SSN] x"),
    ],
)
def test_edge_hidden_and_encoded_forms_are_redacted(text: str, expected: str) -> None:
    out = inspect_body(text.encode(), "text/plain", BOTH)
    assert out.body.decode() == expected


def test_edge_hint_uses_the_normalized_value() -> None:
    out = inspect_body(f"ja{ZWSP}ne{FW_AT}example.com".encode(), "text/plain", BOTH)
    assert out.counts == {"email": 1}
    assert out.hints == {"email": ["j***@example.com"]}


def test_edge_json_string_with_hidden_char_is_redacted() -> None:
    body = ('{"m":"a ja' + ZWSP + 'ne@example.com b"}').encode()
    out = inspect_body(body, "application/json", BOTH)
    assert out.body == b'{"m":"a [REDACTED_EMAIL] b"}'


def test_edge_text_around_matches_is_kept_byte_for_byte() -> None:
    text = f"\u00e9t\u00e9 {ZWSP}x {FW_AT} y jane%40example.com z \u05e9\u05dc\u05d5\u05dd"
    out = inspect_body(text.encode(), "text/plain", BOTH)
    assert out.body.decode() == f"\u00e9t\u00e9 {ZWSP}x {FW_AT} y [REDACTED_EMAIL] z \u05e9\u05dc\u05d5\u05dd"


def test_edge_clean_text_with_hidden_chars_is_returned_unchanged() -> None:
    body = f"no data{ZWSP} here {FW_AT} 100%40".encode()
    out = inspect_body(body, "text/plain", BOTH)
    assert out.body is body
    assert out.counts == {}


@pytest.mark.parametrize(
    ("text", "norm"),
    [
        ("plain ascii", "plain ascii"),
        (f"a{ZWSP}b{SHY}c", "abc"),
        (f"x{FW_AT}y", "x@y"),
        ("x%40y&#64;z", "x@y@z"),
    ],
)
def test_example_normalize_text(text: str, norm: str) -> None:
    assert normalize(text)[0] == norm


def test_example_normalize_maps_spans_back() -> None:
    text = f"a{ZWSP}b%40c"
    norm, to_orig = normalize(text)
    assert norm == "ab@c"
    assert to_orig(0, 4) == (0, len(text))
    assert to_orig(2, 3) == (3, 6)  # "@" comes from "%40"
    assert to_orig(1, 2) == (2, 3)  # "b" is after the removed ZWSP
