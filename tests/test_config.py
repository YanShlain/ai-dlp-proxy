"""Config and CLI: scenario 25 (startup errors), scenario 15 (--print-ca-path), defaults."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec

from app.config import ConfigError, load_config
from app.main import main

VALID: dict[str, Any] = {
    "listen_port": 0,
    "ai_hosts": ["api.anthropic.com"],
    "policy": {"email": "redact", "ssn": "block"},
}


def write_yaml(path: Path, data: dict[str, Any]) -> Path:
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def run_main(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    code = main(argv)
    out, err = capsys.readouterr()
    return code, out, err


def assert_config_error(code: int, err: str, keywords: list[str]) -> None:
    assert code == 2
    lines = err.strip().splitlines()
    assert len(lines) == 1, err
    assert lines[0].startswith("config error:")
    assert any(k.lower() in lines[0].lower() for k in keywords), (lines[0], keywords)


def test_example_print_ca_path_creates_and_prints_the_ca(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Given a valid config file with a fresh ca_dir
    cfg = write_yaml(tmp_path / "c.yaml", {**VALID, "ca_dir": str(tmp_path / "ca")})
    # When main runs with --print-ca-path
    code, out, _ = run_main(["--config", str(cfg), "--print-ca-path"], capsys)
    # Then it exits 0 and prints an absolute path to a PEM CA certificate, key next to it
    assert code == 0
    printed = Path(out.strip())
    assert printed.is_absolute()
    assert printed.name == "ca.pem"
    assert printed.resolve() == (tmp_path / "ca" / "ca.pem").resolve()
    cert = x509.load_pem_x509_certificate(printed.read_bytes())
    assert (printed.parent / "ca-key.pem").exists()
    basic = cert.extensions.get_extension_for_class(x509.BasicConstraints)
    assert basic.critical and basic.value.ca
    usage = cert.extensions.get_extension_for_class(x509.KeyUsage)
    assert usage.critical and usage.value.key_cert_sign
    assert isinstance(cert.public_key(), ec.EllipticCurvePublicKey)


def test_api_config_print_ca_path_reuses_existing_ca(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = write_yaml(tmp_path / "c.yaml", {**VALID, "ca_dir": str(tmp_path / "ca")})
    _, first, _ = run_main(["--config", str(cfg), "--print-ca-path"], capsys)
    pem = Path(first.strip()).read_bytes()
    code, second, _ = run_main(["--config", str(cfg), "--print-ca-path"], capsys)
    assert code == 0
    assert second == first
    assert Path(second.strip()).read_bytes() == pem


def test_api_config_ca_dir_defaults_to_data_dir(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    cfg = write_yaml(tmp_path / "c.yaml", VALID)
    code, out, _ = run_main(["--config", str(cfg), "--print-ca-path"], capsys)
    assert code == 0
    assert Path(out.strip()).resolve() == (tmp_path / "data" / "ca" / "ca.pem").resolve()


def test_api_config_incomplete_ca_files_are_a_startup_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ca_dir = tmp_path / "ca"
    cfg = write_yaml(tmp_path / "c.yaml", {**VALID, "ca_dir": str(ca_dir)})
    run_main(["--config", str(cfg), "--print-ca-path"], capsys)
    (ca_dir / "ca-key.pem").unlink()
    code, _, err = run_main(["--config", str(cfg), "--print-ca-path"], capsys)
    assert_config_error(code, err, ["CA files"])


def test_api_config_defaults_and_lower_cased_hosts(tmp_path: Path) -> None:
    cfg = load_config(
        write_yaml(
            tmp_path / "c.yaml",
            {"ai_hosts": ["API.Anthropic.com"], "policy": {"email": "log", "ssn": "redact"}},
        )
    )
    assert cfg.listen_host == "127.0.0.1"
    assert cfg.listen_port == 3636
    assert cfg.max_body_bytes == 10_485_760
    assert cfg.idle_timeout_seconds == 60
    assert cfg.shutdown_grace_seconds == 5
    assert list(cfg.ai_hosts) == ["api.anthropic.com"]


CONFIG_ERRORS: list[tuple[str, str | None, list[str]]] = [
    ("missing-file", None, ["missing.yaml", "not found", "no such", "does not exist"]),
    ("invalid-yaml", "ai_hosts: [unclosed\npolicy: {email: redact", ["yaml"]),
    ("policy-without-ssn", "ai_hosts: []\npolicy: {email: redact}\n", ["ssn"]),
    ("unknown-type", "ai_hosts: []\npolicy: {email: redact, ssn: log, phone: block}\n", ["phone"]),
    ("unknown-action", "ai_hosts: []\npolicy: {email: drop, ssn: log}\n", ["drop", "email"]),
    (
        "unknown-top-level-key",
        "ai_hosts: []\npolicy: {email: redact, ssn: log}\ncolour: blue\n",
        ["colour"],
    ),
    ("missing-ai-hosts", "policy: {email: redact, ssn: log}\n", ["ai_hosts"]),
]


@pytest.mark.parametrize(
    ("content", "keywords"),
    [(c, k) for _, c, k in CONFIG_ERRORS],
    ids=[i for i, _, _ in CONFIG_ERRORS],
)
def test_api_config_errors_exit_2_with_one_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], content: str | None, keywords: list[str]
) -> None:
    path = tmp_path / "missing.yaml"
    if content is not None:
        path.write_text(f"listen_port: 0\n{content}", encoding="utf-8")
    code, _, err = run_main(["--config", str(path)], capsys)
    assert_config_error(code, err, keywords)
    with pytest.raises(ConfigError):
        load_config(path)


@pytest.mark.parametrize(
    "host", ["https://api.x.com", "api.x.com/v1", "api.x.com:443", "*.x.com", "", "a b"]
)
def test_api_config_rejects_malformed_ai_host(tmp_path: Path, host: str) -> None:
    path = write_yaml(tmp_path / "c.yaml", {**VALID, "ai_hosts": [host]})
    with pytest.raises(ConfigError):
        load_config(path)
