"""Local CA and per-host leaf certificates for the MITM path (FR-4, NFR-5, NFR-6)."""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import ssl
import tempfile
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from app.config import ConfigError

_PEM = serialization.Encoding.PEM


def _key_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        _PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


def _create_ca(cert_path: Path, key_path: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "AI DLP Proxy Local CA")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(hours=1))
        .not_valid_after(now + dt.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    # Owner-only key file (on Windows the mode only sets read-only: an OS limit, NFR-6).
    fd = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(_key_pem(key))
    cert_path.write_bytes(cert.public_bytes(_PEM))


class CertAuthority:
    def __init__(self, cert: x509.Certificate, key: ec.EllipticCurvePrivateKey, cert_path: Path):
        self.cert_path = cert_path
        self._cert = cert
        self._key = key
        self._leaf_key = ec.generate_private_key(ec.SECP256R1())  # one leaf key per process (A9)
        self._contexts: dict[str, ssl.SSLContext] = {}

    @classmethod
    def load_or_create(cls, ca_dir: Path) -> CertAuthority:
        ca_dir = ca_dir.resolve()
        cert_path, key_path = ca_dir / "ca.pem", ca_dir / "ca-key.pem"
        if not cert_path.exists() and not key_path.exists():
            _create_ca(cert_path, key_path)
        problem = ConfigError(f"CA files in {ca_dir} are incomplete or do not match")
        try:
            cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
            key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        except (OSError, ValueError, TypeError):
            raise problem from None
        if not isinstance(key, ec.EllipticCurvePrivateKey) or (
            key.public_key().public_bytes(_PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
            != cert.public_key().public_bytes(_PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        ):
            raise problem
        return cls(cert, key, cert_path)

    def server_context(self, host: str) -> ssl.SSLContext:
        # Check and insert with no await in between: synchronous on the event loop thread, so
        # concurrent first use still yields one certificate per host (NFR-5, FM-13).
        ctx = self._contexts.get(host)
        if ctx is None:
            ctx = self._make_context(host)
            self._contexts[host] = ctx
        return ctx

    def _make_context(self, host: str) -> ssl.SSLContext:
        try:
            san: x509.GeneralName = x509.IPAddress(ipaddress.ip_address(host))
        except ValueError:
            san = x509.DNSName(host)
        subject = x509.Name(
            [x509.NameAttribute(NameOID.COMMON_NAME, host)] if len(host) <= 64 else []
        )
        ski = self._cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
        now = dt.datetime.now(dt.UTC)
        leaf = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(self._cert.subject)
            .public_key(self._leaf_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(hours=1))
            .not_valid_after(now + dt.timedelta(days=365))
            .add_extension(x509.SubjectAlternativeName([san]), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(
                x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski),
                critical=False,
            )
            .sign(self._key, hashes.SHA256())
        )
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.set_alpn_protocols(["http/1.1"])  # no HTTP/2 bypass
        # load_cert_chain needs files: write them to a temp dir and delete right after.
        with tempfile.TemporaryDirectory() as tmp:
            chain, key = Path(tmp) / "leaf.pem", Path(tmp) / "leaf-key.pem"
            chain.write_bytes(leaf.public_bytes(_PEM))
            key.write_bytes(_key_pem(self._leaf_key))
            ctx.load_cert_chain(chain, key)
        return ctx
