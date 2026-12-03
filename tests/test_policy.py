"""Policy precedence: block beats redact beats log (FR-10)."""

from __future__ import annotations

import itertools

import pytest

from app.policy import decide

ACTIONS = ["redact", "block", "log"]
RANK = {"log": 1, "redact": 2, "block": 3}
FOUND_SETS: list[list[str]] = [[], ["email"], ["ssn"], ["email", "ssn"]]


def test_example_decide_mixed_actions_redact_beats_log() -> None:
    # Given email on log and ssn on redact (scenario 16)
    policy = {"email": "log", "ssn": "redact"}
    # When both types are found
    action = decide(["email", "ssn"], policy)
    # Then the request is redacted
    assert action == "redact"


def test_example_decide_nothing_found_allows() -> None:
    # Given any policy, when nothing is found, then the request is allowed
    assert decide([], {"email": "block", "ssn": "block"}) == "allow"


@pytest.mark.parametrize(
    ("email_action", "ssn_action", "found"),
    [(e, s, f) for (e, s), f in itertools.product(itertools.product(ACTIONS, ACTIONS), FOUND_SETS)],
)
def test_edge_decide_every_action_combination(
    email_action: str, ssn_action: str, found: list[str]
) -> None:
    policy = {"email": email_action, "ssn": ssn_action}
    expected = max((policy[t] for t in found), key=RANK.__getitem__, default="allow")
    assert decide(found, policy) == expected
