"""Self-signed TLS for edgeflow: encrypted channels with fingerprint pinning.

Same idea as SSH host keys: the first pairing records the peer fingerprint, and
anything that changes later is refused loudly.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import ipaddress
import os
import ssl
import tempfile

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID


def _write_private(path: str, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


def ensure_cert(cert_path: str, key_path: str) -> None:
    """Create an EC P-256 self-signed cert on first run."""
    if os.path.exists(cert_path) and os.path.exists(key_path):
        return
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "edgeflow")])
    now = _dt.datetime.now(_dt.timezone.utc)
    san = [x509.DNSName("edgeflow.local"),
           x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    cert = (x509.CertificateBuilder()
            .subject_name(name).issuer_name(name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - _dt.timedelta(minutes=5))
            .not_valid_after(now + _dt.timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName(san), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    os.makedirs(os.path.dirname(cert_path) or ".", exist_ok=True)
    _write_private(key_path, key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    with open(cert_path, "wb") as fh:
        fh.write(cert.public_bytes(serialization.Encoding.PEM))


def fingerprint(cert_path: str) -> str:
    """Stable short fingerprint, e.g. 'A1B2-C3D4-E5F6-7890'."""
    with open(cert_path, "rb") as fh:
        der = ssl.PEM_cert_to_DER_cert(fh.read().decode("ascii"))
    digest = hashlib.sha256(der).hexdigest()[:16].upper()
    return "-".join(digest[i:i + 4] for i in range(0, 16, 4))


def fingerprint_from_der(der: bytes | None) -> str:
    if not der:
        return ""
    digest = hashlib.sha256(der).hexdigest()[:16].upper()
    return "-".join(digest[i:i + 4] for i in range(0, 16, 4))


def server_context(cert_path: str, key_path: str) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert_path, key_path)
    return ctx


def client_context(cert_path: str, expected_fp: str | None) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE  # we pin the fingerprint ourselves
    if expected_fp:
        ctx._edgeflow_expected_fp = expected_fp  # type: ignore[attr-defined]
    return ctx


def peer_fingerprint(sock: ssl.SSLSocket) -> str:
    """Fingerprint of the peer's certificate, or "" if it presented none.

    Clients present no certificate (they prove identity with the pairing HMAC),
    so on the server side this is normally empty.
    """
    try:
        return fingerprint_from_der(sock.getpeercert(binary_form=True))
    except (ValueError, ssl.SSLError):
        return ""


class TempCert:
    """Ephemeral cert pair, for tests."""

    def __enter__(self):
        self.dir = tempfile.mkdtemp(prefix="edgeflow-cert-")
        self.cert = os.path.join(self.dir, "cert.pem")
        self.key = os.path.join(self.dir, "key.pem")
        ensure_cert(self.cert, self.key)
        return self.cert, self.key

    def __exit__(self, *exc):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)
        return False
