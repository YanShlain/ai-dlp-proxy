# Run Claude Code through the DLP proxy (start it first: uv run dlp-proxy --config config.yaml).
# TLS verification stays on: Node trusts the proxy CA through NODE_EXTRA_CA_CERTS.
$ErrorActionPreference = "Stop"
$env:HTTPS_PROXY = "http://127.0.0.1:3636"
$env:NODE_EXTRA_CA_CERTS = (uv run dlp-proxy --config config.yaml --print-ca-path)
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
claude @args
