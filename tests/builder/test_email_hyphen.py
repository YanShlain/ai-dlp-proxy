"""An email followed by a hyphen is still found: `jane@corp.com-based` must not leak."""

from __future__ import annotations

import pytest

from app.detectors import Match, find_emails


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("jane@corp.com-based team", "jane@corp.com"),
        ("write to jane@corp.com- now", "jane@corp.com"),
        ("jane@sub.corp.co.uk-x", "jane@sub.corp.co.uk"),
    ],
)
def test_email_followed_by_hyphen_found(text: str, value: str) -> None:
    start = text.index(value)
    assert find_emails(text) == [Match("email", start, start + len(value), value)]


def test_hyphenated_domain_still_matched_whole() -> None:
    assert [m.value for m in find_emails("jane@my-corp.co-op.org")] == ["jane@my-corp.co-op.org"]
