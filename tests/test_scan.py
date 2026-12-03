"""Body scan tests at `inspect_body` level: scenarios 8-9, 16, 26-31, mask() and hints."""

from __future__ import annotations

import json

import pytest

from app.detectors import Match
from app.scan import inspect_body, mask

BOTH = frozenset({"email", "ssn"})


def test_example_unchanged_json_is_returned_as_the_same_object() -> None:
    # Given a JSON body with no findings and unusual spacing
    body = b'{ "a" : 1.10 , "b":"x" }'
    # When it is inspected with both types on redact
    outcome = inspect_body(body, "application/json", BOTH)
    # Then the very same bytes object comes back and nothing is counted
    assert outcome.body is body
    assert outcome.counts == {}
    assert outcome.hints == {}


def test_example_json_key_is_redacted() -> None:
    # Given an email used as a JSON object key
    body = b'{"jane@example.com":"x"}'
    # When inspected with redact
    outcome = inspect_body(body, "application/json", BOTH)
    # Then the key is replaced and the body is compact JSON
    assert outcome.body == b'{"[REDACTED_EMAIL]":"x"}'
    assert outcome.counts == {"email": 1}


def test_example_nested_json_values_redacted_with_counts_and_hints() -> None:
    # Given the Anthropic-style body of scenario 3
    body = b'{"messages":[{"role":"user","content":"mail jane@example.com ssn 123-45-6789"}]}'
    # When inspected with both types on redact
    outcome = inspect_body(body, "application/json", BOTH)
    # Then the nested string is redacted, counts and masked hints are reported
    assert json.loads(outcome.body) == {
        "messages": [{"role": "user", "content": "mail [REDACTED_EMAIL] ssn [REDACTED_SSN]"}]
    }
    assert outcome.counts == {"email": 1, "ssn": 1}
    assert outcome.hints == {"email": ["j***@example.com"], "ssn": ["***-**-6789"]}


def test_example_only_redact_types_are_replaced() -> None:
    # Given email on log and ssn on redact (scenario 16)
    body = b"a@b.io 123-45-6789"
    # When inspected with only ssn in redact_types
    outcome = inspect_body(body, "text/plain", frozenset({"ssn"}))
    # Then the email stays, the SSN is replaced, and both are counted
    assert outcome.body == b"a@b.io [REDACTED_SSN]"
    assert outcome.counts == {"email": 1, "ssn": 1}


def test_example_nothing_to_redact_returns_input_object_but_counts() -> None:
    # Given findings but an empty redact set (log or block policy)
    body = b"a@b.io 123-45-6789"
    # When inspected
    outcome = inspect_body(body, "text/plain", frozenset())
    # Then the input object is returned and the findings are counted
    assert outcome.body is body
    assert outcome.counts == {"email": 1, "ssn": 1}


def test_example_mask_formats() -> None:
    # Given matches of each type, when masked, then only a hint remains
    assert mask(Match(type="email", start=0, end=20, value="jane.doe@example.com")) == (
        "j***@example.com"
    )
    assert mask(Match(type="ssn", start=0, end=11, value="123-45-6789")) == "***-**-6789"


@pytest.mark.parametrize(
    "content_type",
    ["application/json", "Application/JSON; charset=utf-8", "application/vnd.api+json"],
)
def test_edge_json_escaped_value_scanned_on_decoded_string(content_type: str) -> None:
    body = b'{"m":"a\\u0040b.io"}'
    outcome = inspect_body(body, content_type, BOTH)
    assert outcome.body == b'{"m":"[REDACTED_EMAIL]"}'
    assert outcome.counts == {"email": 1}


def test_edge_key_collision_later_key_wins() -> None:
    outcome = inspect_body(b'{"a@x.io":1,"b@y.io":2}', "application/json", BOTH)
    assert outcome.body == b'{"[REDACTED_EMAIL]":2}'
    assert outcome.counts == {"email": 2}


def test_edge_overlap_earliest_longest_match_wins() -> None:
    outcome = inspect_body(b"123-45-6789@example.com", "text/plain", BOTH)
    assert outcome.body == b"[REDACTED_EMAIL]"
    assert set(outcome.counts) == {"email", "ssn"}


def test_edge_several_matches_keep_offsets_right() -> None:
    outcome = inspect_body(b"a@b.io and c@d.io", "text/plain", BOTH)
    assert outcome.body == b"[REDACTED_EMAIL] and [REDACTED_EMAIL]"
    assert outcome.counts == {"email": 2}


def test_edge_invalid_utf8_bytes_outside_matches_preserved() -> None:
    outcome = inspect_body(b"\xff\xfe a@b.io", "text/plain", BOTH)
    assert outcome.body == b"\xff\xfe [REDACTED_EMAIL]"


def test_edge_declared_json_that_does_not_parse_is_scanned_as_text() -> None:
    outcome = inspect_body(b"not json a@b.io", "application/json", BOTH)
    assert outcome.body == b"not json [REDACTED_EMAIL]"


def test_edge_missing_content_type_is_scanned_as_text() -> None:
    outcome = inspect_body(b"mail a@b.io", None, BOTH)
    assert outcome.body == b"mail [REDACTED_EMAIL]"


def test_edge_redacted_json_keeps_non_ascii_and_is_compact() -> None:
    body = '{"n": 1, "m": "été a@b.io"}'.encode()
    outcome = inspect_body(body, "application/json", BOTH)
    assert outcome.body == '{"n":1,"m":"été [REDACTED_EMAIL]"}'.encode()


def test_edge_hints_capped_at_three_per_type() -> None:
    body = " ".join(f"user{i}@example.com" for i in range(5)).encode()
    outcome = inspect_body(body, "text/plain", BOTH)
    assert outcome.counts == {"email": 5}
    assert len(outcome.hints["email"]) == 3
    assert all(h == "u***@example.com" for h in outcome.hints["email"])
