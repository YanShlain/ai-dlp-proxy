"""YAML config loaded with `yaml.safe_load` and validated by pydantic (FR-10, NFR-6)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

DataType = Literal["email", "ssn"]
Action = Literal["redact", "block", "log"]

_BAD_HOST_CHARS = ("://", "/", ":", "*")


class ConfigError(Exception):
    """A startup problem; the message is one line and never contains a sensitive value."""


class Policy(BaseModel):
    # Both keys are required and nothing else is allowed: the proxy never runs with a partial
    # policy (FR-10).
    model_config = ConfigDict(extra="forbid", frozen=True)
    email: Action
    ssn: Action


def _default_ca_dir() -> Path:
    return Path(os.environ.get("DATA_DIR", "data")) / "ca"


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    listen_host: str = "127.0.0.1"
    listen_port: int = Field(3636, ge=0, le=65535)
    ai_hosts: tuple[str, ...]
    policy: Policy
    max_body_bytes: int = Field(10_485_760, ge=1)
    # Over max_body_bytes: "pass" forwards the request unscanned and logs an error (fail open, as
    # the brief asks); "reject" answers 413.
    on_oversize: Literal["pass", "reject"] = "pass"
    # false: every AAA-GG-SSSS is an SSN (the brief). true: skip never-issued numbers (area 000,
    # 666 or 9xx, group 00, serial 0000).
    ssn_strict: bool = False
    ca_dir: Path = Field(default_factory=_default_ca_dir)
    idle_timeout_seconds: float = Field(60, gt=0)
    # Wait for the upstream response head: a non-streaming model call can think for minutes.
    upstream_response_timeout_seconds: float = Field(600, gt=0)
    shutdown_grace_seconds: float = Field(5, ge=0)

    @field_validator("ai_hosts")
    @classmethod
    def _bare_hosts(cls, hosts: tuple[str, ...]) -> tuple[str, ...]:
        out: list[str] = []
        for host in hosts:
            if not host or any(c in host for c in _BAD_HOST_CHARS) or any(
                c.isspace() for c in host
            ):
                raise ValueError(f"invalid ai_hosts entry {host!r}: use a bare host name")
            # Exact match, case-insensitive, trailing dot ignored (A10).
            out.append(host.lower().rstrip("."))
        return tuple(out)


def _one_line(errors: ValidationError) -> str:
    parts = []
    for err in errors.errors():
        loc = ".".join(str(p) for p in err["loc"]) or "config"
        parts.append(f"{loc}: {err['msg']}")
    return "; ".join(parts).replace("\n", " ")


def load_config(path: Path) -> Config:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {path}") from None
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {type(exc).__name__}") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        raise ConfigError(f"invalid YAML in {path}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must hold a YAML mapping")
    try:
        return Config.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(_one_line(exc)) from None
