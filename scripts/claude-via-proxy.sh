#!/usr/bin/env bash
# Run Claude Code through the DLP proxy (start it first: uv run dlp-proxy --config config.yaml).
# TLS verification stays on: Node trusts the proxy CA through NODE_EXTRA_CA_CERTS.
set -euo pipefail
export HTTPS_PROXY="http://127.0.0.1:3636"
NODE_EXTRA_CA_CERTS="$(uv run dlp-proxy --config config.yaml --print-ca-path)"
export NODE_EXTRA_CA_CERTS
exec claude "$@"
