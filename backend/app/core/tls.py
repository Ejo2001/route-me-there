"""Self-signed X.509 certificate generation for standalone TLS."""
from __future__ import annotations

import ipaddress
import logging
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

log = logging.getLogger("rmt.tls")

CERT_FILE = "cert.pem"
KEY_FILE = "key.pem"


def detect_local_ip() -> str | None:
    """Best-effort detection of the primary outbound interface IP without sending traffic."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))
            return sock.getsockname()[0]
    except OSError:
        return None


def build_san_entries(extra_hosts: tuple[str, ...] = ()) -> list[x509.GeneralName]:
    names: list[x509.GeneralName] = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
    ]
    seen_dns = {"localhost"}
    seen_ip = {"127.0.0.1"}

    def add(value: str) -> None:
        value = value.strip()
        if not value:
            return
        try:
            ip = ipaddress.ip_address(value)
        except ValueError:
            if value.lower() not in seen_dns:
                seen_dns.add(value.lower())
                names.append(x509.DNSName(value))
            return
        if str(ip) not in seen_ip:
            seen_ip.add(str(ip))
            names.append(x509.IPAddress(ip))

    hostname = socket.gethostname()
    add(hostname)
    try:
        add(socket.getfqdn())
    except OSError:
        pass
    local_ip = detect_local_ip()
    if local_ip:
        add(local_ip)
    for host in extra_hosts:
        add(host)
    return names


def generate_self_signed_cert(cert_path: Path, key_path: Path, extra_hosts: tuple[str, ...] = ()) -> None:
    key = rsa.generate_private_key(public_exponent=65537, key_size=4096)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "RMT"),
            x509.NameAttribute(NameOID.COMMON_NAME, "rmt"),
        ]
    )
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.SubjectAlternativeName(build_san_entries(extra_hosts)), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_encipherment=True,
                content_commitment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path.parent.mkdir(parents=True, exist_ok=True)
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    try:
        key_path.chmod(0o600)
    except OSError:
        pass
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))


def ensure_self_signed_cert(cert_dir: Path, extra_hosts: tuple[str, ...] = ()) -> tuple[Path, Path]:
    """Ensure cert.pem/key.pem exist in cert_dir, generating them if missing."""
    cert_path = cert_dir / CERT_FILE
    key_path = cert_dir / KEY_FILE
    if cert_path.is_file() and key_path.is_file():
        return cert_path, key_path
    log.info("Generating self-signed TLS certificate in %s", cert_dir)
    generate_self_signed_cert(cert_path, key_path, extra_hosts)
    return cert_path, key_path
