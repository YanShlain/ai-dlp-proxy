"""Detector unit tests: scenarios 1, 2, 17-21, 28-29 (detector level) and FM-12."""

from __future__ import annotations

import time

import pytest

from app.detectors import DETECTORS, Match, find_emails, find_ssns


def test_example_find_emails_returns_type_offsets_and_value() -> None:
    # Given a text with a plus-addressed email on a multi-part TLD
    text = "contact jane.doe+ai@example.co.uk now"
    # When find_emails runs
    found = find_emails(text)
    # Then it returns one match with str offsets (end exclusive) and the value
    assert found == [Match(type="email", start=8, end=33, value="jane.doe+ai@example.co.uk")]


def test_example_find_ssns_returns_type_offsets_and_value() -> None:
    # Given a text with an SSN followed by a full stop
    text = "SSN 123-45-6789."
    # When find_ssns runs
    found = find_ssns(text)
    # Then it returns one match
    assert found == [Match(type="ssn", start=4, end=15, value="123-45-6789")]


def test_example_detectors_registry_has_both_types() -> None:
    # Given the registry, when looked up by type, then each type maps to its detector
    assert set(DETECTORS) == {"email", "ssn"}
    assert DETECTORS["email"]("a@b.io") == find_emails("a@b.io")
    assert DETECTORS["ssn"]("123-45-6789") == find_ssns("123-45-6789")


@pytest.mark.parametrize(
    "text",
    ["000-12-3456", "666-12-3456", "900-12-3456", "999-12-3456", "123-00-6789", "123-45-0000"],
)
def test_edge_ssn_impossible_numbers_not_found(text: str) -> None:
    assert find_ssns(text) == []


@pytest.mark.parametrize("text", ["899-12-3456", "665-01-0001", "001-01-0001", "123-45-6789"])
def test_edge_ssn_valid_numbers_near_the_rules_found(text: str) -> None:
    assert find_ssns(text) == [Match(type="ssn", start=0, end=11, value=text)]


@pytest.mark.parametrize(
    "text",
    ["1123-45-6789", "123-45-67890", "123-45-6789-1", "1-123-45-6789", "123456789", "123 45 6789"],
)
def test_edge_ssn_digit_neighbours_not_found(text: str) -> None:
    assert find_ssns(text) == []


@pytest.mark.parametrize("text", ["x123-45-6789y", "(123-45-6789)"])
def test_edge_ssn_non_digit_neighbours_found(text: str) -> None:
    assert find_ssns(text) == [Match(type="ssn", start=1, end=12, value="123-45-6789")]


def test_edge_ssn_non_ascii_digits_not_found() -> None:
    assert find_ssns("١٢٣-٤٥-٦٧٨٩") == []


@pytest.mark.parametrize(
    ("text", "value"),
    [("a@b.io.", "a@b.io"), ("<a@b.io>", "a@b.io")],
)
def test_edge_email_trailing_punctuation_excluded(text: str, value: str) -> None:
    found = find_emails(text)
    assert [m.value for m in found] == [value]
    assert text[found[0].start : found[0].end] == value


@pytest.mark.parametrize(
    "text", ["foo@bar", "@example.com", "foo@.com", "foo@example.c", "foo@-x.com"]
)
def test_edge_email_invalid_forms_not_found(text: str) -> None:
    assert find_emails(text) == []


@pytest.mark.parametrize("text", ["UPPER@EXAMPLE.COM", "a_b%c@sub-1.example.org"])
def test_edge_email_valid_forms_found(text: str) -> None:
    assert find_emails(text) == [Match(type="email", start=0, end=len(text), value=text)]


def test_edge_email_offsets_are_str_indices_in_non_ascii_text() -> None:
    text = "écrire à jane@example.com"
    found = find_emails(text)
    assert len(found) == 1
    assert found[0].start == 9
    assert text[found[0].start : found[0].end] == found[0].value == "jane@example.com"


def test_edge_overlapping_ssn_and_email_both_detected() -> None:
    text = "123-45-6789@example.com"
    assert find_emails(text) == [Match(type="email", start=0, end=23, value=text)]
    assert find_ssns(text) == [Match(type="ssn", start=0, end=11, value="123-45-6789")]


def test_edge_several_emails_sorted_with_right_offsets() -> None:
    text = "a@b.io and c@d.io"
    assert find_emails(text) == [
        Match(type="email", start=0, end=6, value="a@b.io"),
        Match(type="email", start=11, end=17, value="c@d.io"),
    ]


def test_risk_fm12_detector_backtracking() -> None:
    """FM-12: catastrophic backtracking in the detectors on pathological 2 MB inputs."""
    cases = [
        (find_emails, "a" * 2_000_000),
        (find_emails, "a@" + "a." * 500_000),
        (find_ssns, "1-" * 1_000_000),
    ]
    for detector, text in cases:
        start = time.perf_counter()
        found = detector(text)
        elapsed = time.perf_counter() - start
        assert found == []
        assert elapsed < 2.0, (detector.__name__, elapsed)
