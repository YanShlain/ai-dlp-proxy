"""`ssn_strict`: with the filter off, every AAA-GG-SSSS is an SSN; with it on, never-issued are not."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.config import Config, load_config
from app.detectors import find_ssns
from app.scan import inspect_body

FAKE = ["000-12-3456", "666-12-3456", "900-12-3456", "123-00-6789", "123-45-0000"]
BOTH = frozenset({"email", "ssn"})


def test_default_is_loose_in_config() -> None:
    cfg = Config.model_validate(
        {"ai_hosts": ["x.test"], "policy": {"email": "redact", "ssn": "block"}}
    )
    assert cfg.ssn_strict is False


def test_config_key_is_read(tmp_path: Path) -> None:
    path = tmp_path / "c.yaml"
    path.write_text(
        "ai_hosts: [x.test]\npolicy: {email: redact, ssn: block}\nssn_strict: true\n",
        encoding="utf-8",
    )
    assert load_config(path).ssn_strict is True


@pytest.mark.parametrize("text", FAKE)
def test_find_ssns_filter_off_matches_never_issued(text: str) -> None:
    assert [m.value for m in find_ssns(text, strict=False)] == [text]


@pytest.mark.parametrize("text", FAKE)
def test_find_ssns_filter_on_skips_never_issued(text: str) -> None:
    assert find_ssns(text, strict=True) == []
    assert find_ssns(text) == []  # strict stays the default for direct calls


def test_inspect_body_follows_the_flag() -> None:
    body = b'{"v": "ssn 900-12-3456"}'
    loose = inspect_body(body, "application/json", BOTH)  # default follows the config default
    strict = inspect_body(body, "application/json", BOTH, ssn_strict=True)
    assert loose.counts == {"ssn": 1}
    assert b"[REDACTED_SSN]" in loose.body
    assert strict.counts == {}
    assert strict.body == body
