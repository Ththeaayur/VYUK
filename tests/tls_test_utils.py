import datetime
import ipaddress
import shutil
import ssl
import subprocess
from pathlib import Path


_CACHED = None


def _write_certificate(directory: Path):
    global _CACHED
    key_path = directory / "loopback-key.pem"
    cert_path = directory / "loopback-cert.pem"
    if _CACHED is not None:
        key_path.write_bytes(_CACHED[0])
        cert_path.write_bytes(_CACHED[1])
        return key_path, cert_path
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError:
        openssl = shutil.which("openssl")
        if openssl is None:
            raise
        subprocess.run(
            [openssl, "req", "-x509", "-newkey", "rsa:2048",
             "-keyout", str(key_path), "-out", str(cert_path),
             "-days", "1", "-nodes",
             "-subj", "/CN=VYUK test loopback",
             "-addext", "basicConstraints=critical,CA:TRUE",
             "-addext",
             "subjectAltName=IP:127.0.0.1,DNS:localhost"],
            check=True, capture_output=True)
        _CACHED = (key_path.read_bytes(), cert_path.read_bytes())
        return key_path, cert_path
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([
        x509.NameAttribute(NameOID.COMMON_NAME, "VYUK test loopback"),
    ])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None),
                       critical=True)
        .add_extension(x509.SubjectAlternativeName([
            x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
            x509.DNSName("localhost"),
        ]), critical=False)
        .sign(key, hashes.SHA256())
    )
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    ))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    _CACHED = (key_path.read_bytes(), cert_path.read_bytes())
    return key_path, cert_path


def create_test_tls_contexts(directory: Path):
    """Create a short-lived loopback certificate and its trusted contexts."""
    directory = Path(directory)
    key_path, cert_path = _write_certificate(directory)
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(str(cert_path), str(key_path))
    client_context = ssl.create_default_context(cafile=str(cert_path))
    return server_context, client_context
