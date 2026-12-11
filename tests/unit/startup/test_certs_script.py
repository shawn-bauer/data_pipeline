"""docker/certs/generate.sh: real openssl into a temp dir, then a real loopback TLS handshake."""

from __future__ import annotations

import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import threading
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from kras.startup.checks import check_no_demo_security
from kras.startup.probes import pem_cert_fingerprints, probe_tls
from tests.unit.startup.facts import good_opensearch

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "docker" / "certs" / "generate.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("openssl") is None, reason="openssl not installed"
)


def _generate(out: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPT), str(out)],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
        check=False,
        env={**os.environ, "KRAS_CA_BITS": "2048"},  # smaller keys keep the test fast
    )


@pytest.fixture(scope="module")
def certs(tmp_path_factory: pytest.TempPathFactory) -> Path:
    out = tmp_path_factory.mktemp("certs") / "out"
    proc = _generate(out)
    assert proc.returncode == 0, proc.stderr
    return out


# traces: AC-11.4.3
def test_script_writes_ca_and_every_server_and_admin_certificate(certs: Path) -> None:
    names = sorted(p.name for p in certs.iterdir())
    assert names == [
        "api-key.pem",
        "api.pem",
        "ca-key.pem",
        "ca.pem",
        "keycloak-key.pem",
        "keycloak.pem",
        "opensearch-admin-key.pem",
        "opensearch-admin.pem",
        "opensearch-node-key.pem",
        "opensearch-node.pem",
        "postgres-key.pem",
        "postgres.pem",
    ]


# traces: AC-11.4.3
def test_ca_key_and_output_directory_are_private(certs: Path) -> None:
    assert stat.S_IMODE((certs / "ca-key.pem").stat().st_mode) == 0o600
    assert stat.S_IMODE(certs.stat().st_mode) == 0o700


# traces: AC-11.4.3
def test_only_the_keys_a_container_mounts_are_group_and_world_readable(
    certs: Path,
) -> None:
    modes = {
        p.name: stat.S_IMODE(p.stat().st_mode) for p in sorted(certs.glob("*-key.pem"))
    }
    assert modes == {
        "api-key.pem": 0o600,
        "ca-key.pem": 0o600,
        "keycloak-key.pem": 0o644,  # mounted into Keycloak (uid 1000)
        "opensearch-admin-key.pem": 0o600,
        "opensearch-node-key.pem": 0o644,  # mounted into OpenSearch (uid 1000)
        "postgres-key.pem": 0o600,  # mounted, read by the root entrypoint, then copied
    }
    certs_modes = {
        p.name: stat.S_IMODE(p.stat().st_mode)
        for p in sorted(certs.glob("*.pem"))
        if not p.name.endswith("-key.pem")
    }
    assert set(certs_modes.values()) == {0o644}


# traces: AC-11.4.3
@pytest.mark.parametrize(
    "name", ["opensearch-node", "opensearch-admin", "keycloak", "api", "postgres"]
)
def test_every_leaf_certificate_verifies_against_the_local_ca(
    certs: Path, name: str
) -> None:
    proc = subprocess.run(
        [
            "openssl",
            "verify",
            "-CAfile",
            str(certs / "ca.pem"),
            str(certs / f"{name}.pem"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.stdout.strip() == f"{certs / (name + '.pem')}: OK"


# traces: AC-11.4.3
def test_certificates_carry_no_demo_names(certs: Path) -> None:
    for pem in certs.glob("*.pem"):
        if pem.name.endswith("-key.pem"):
            continue
        text = subprocess.run(
            ["openssl", "x509", "-in", str(pem), "-noout", "-subject", "-issuer"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for marker in ("kirk", "example.com", "Example Com", "OU=SSL", "O=Test"):
            assert marker not in text, (pem.name, text)


def test_second_run_keeps_the_existing_ca_unless_forced(
    certs: Path, tmp_path: Path
) -> None:
    out = tmp_path / "out"
    assert _generate(out).returncode == 0
    first = (out / "ca.pem").read_bytes()
    again = _generate(out)
    assert again.returncode == 0
    assert "already holds a CA" in again.stderr
    assert (out / "ca.pem").read_bytes() == first


def test_no_private_key_is_tracked_or_staged_by_the_script_location() -> None:
    # The script itself and the README are the only things under docker/certs in git.
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", "docker/certs/out/ca-key.pem"],
        cwd=ROOT,
        check=False,
    )
    assert ignored.returncode == 0


@pytest.fixture
def tls_server(certs: Path) -> Iterator[int]:
    """A loopback TLS server presenting the generated OpenSearch node certificate."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(
        certs / "opensearch-node.pem", certs / "opensearch-node-key.pem"
    )
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    srv.settimeout(0.1)
    stop = threading.Event()

    def serve() -> None:
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            try:
                with ctx.wrap_socket(conn, server_side=True):
                    pass
            except (OSError, ssl.SSLError):
                pass

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    yield int(srv.getsockname()[1])
    stop.set()
    srv.close()
    t.join(timeout=5)


# traces: AC-11.4.3, AC-11.4.4
def test_tls_probe_verifies_the_generated_certificate_and_the_check_accepts_it(
    certs: Path, tls_server: int
) -> None:
    probe = probe_tls("127.0.0.1", tls_server, certs / "ca.pem")
    assert probe.verified is True
    assert probe.subject == "O=KRAS local stack,CN=opensearch.kras.local"
    assert probe.issuer == "O=KRAS local stack,CN=KRAS local CA"
    assert re.fullmatch(r"[0-9a-f]{64}", probe.sha256)
    assert probe.sha256 == _openssl_sha256(certs / "opensearch-node.pem")
    assert check_no_demo_security(replace(good_opensearch(), served_cert=probe)).ok


# traces: AC-11.4.3
def test_tls_probe_rejects_a_certificate_from_another_ca(
    certs: Path, tls_server: int, tmp_path: Path
) -> None:
    other = tmp_path / "other"
    assert _generate(other).returncode == 0
    probe = probe_tls("127.0.0.1", tls_server, other / "ca.pem")
    assert probe.verified is False
    assert probe.error.startswith("SSLCertVerificationError")
    # the certificate is still read (not trusted), so a demo certificate is recognisable
    assert probe.subject == "O=KRAS local stack,CN=opensearch.kras.local"
    assert probe.sha256 == _openssl_sha256(certs / "opensearch-node.pem")


# traces: AC-11.4.4
def test_tls_probe_rejects_a_hostname_the_certificate_does_not_cover(
    certs: Path, tls_server: int
) -> None:
    probe = probe_tls(
        "127.0.0.1", tls_server, certs / "ca.pem", server_hostname="evil.example"
    )
    assert probe.verified is False
    assert "hostname" in probe.error.lower()


# traces: AC-11.4.4
def test_tls_probe_accepts_the_service_host_names_the_api_uses(
    certs: Path, tls_server: int
) -> None:
    for name in ("opensearch", "localhost"):
        probe = probe_tls(
            "127.0.0.1", tls_server, certs / "ca.pem", server_hostname=name
        )
        assert probe.verified is True, (name, probe.error)


def _openssl_sha256(pem: Path) -> str:
    out = subprocess.run(
        ["openssl", "x509", "-in", str(pem), "-noout", "-fingerprint", "-sha256"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return out.split("=", 1)[1].replace(":", "").strip().lower()


def _demo_like(base: Path) -> tuple[Path, Path, Path]:
    """A CA and a server certificate that carry the stock demo names (but are not the demo certs)."""
    ca, key, crt = base / "ca.pem", base / "key.pem", base / "node.pem"
    base.mkdir(parents=True, exist_ok=True)
    subj_ca = "/DC=com/DC=example/O=Example Com Inc./OU=Example Com Inc. Root CA/CN=Example Com Inc. Root CA"
    subj = "/C=de/L=test/O=node/OU=node/CN=node-0.example.com"

    def run(*a: str) -> None:
        subprocess.run(["openssl", *a], capture_output=True, check=True, cwd=base)

    run(
        "req",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        "ca-key.pem",
        "-out",
        "ca.pem",
        "-days",
        "2",
        "-subj",
        subj_ca,
    )
    run(
        "req",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-keyout",
        "key.pem",
        "-out",
        "n.csr",
        "-subj",
        subj,
    )
    (base / "ext").write_text("subjectAltName=DNS:localhost,IP:127.0.0.1\n")
    run(
        "x509",
        "-req",
        "-in",
        "n.csr",
        "-CA",
        "ca.pem",
        "-CAkey",
        "ca-key.pem",
        "-CAcreateserial",
        "-days",
        "2",
        "-extfile",
        "ext",
        "-out",
        "node.pem",
    )
    return ca, key, crt


def _serve(
    crt: Path, key: Path
) -> tuple[int, threading.Event, threading.Thread, socket.socket]:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(crt, key)
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    srv.settimeout(0.1)
    stop = threading.Event()

    def serve() -> None:
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            try:
                with ctx.wrap_socket(conn, server_side=True):
                    pass
            except (OSError, ssl.SSLError):
                pass

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    return int(srv.getsockname()[1]), stop, t, srv


# traces: AC-11.4.3
def test_a_served_certificate_with_demo_names_is_caught_by_name_in_both_trust_cases(
    certs: Path, tmp_path: Path
) -> None:
    ca, key, crt = _demo_like(tmp_path / "demo")
    port, stop, t, srv = _serve(crt, key)
    try:
        trusted = probe_tls(
            "127.0.0.1", port, ca
        )  # chain validates: getpeercert() path
        untrusted = probe_tls("127.0.0.1", port, certs / "ca.pem")  # DER fallback path
    finally:
        stop.set()
        srv.close()
        t.join(timeout=5)
    want = "C=de,L=test,O=node,OU=node,CN=node-0.example.com"
    assert trusted.verified is True and untrusted.verified is False
    assert trusted.subject == untrusted.subject == want
    assert (
        trusted.issuer
        == untrusted.issuer
        == (
            "DC=com,DC=example,O=Example Com Inc.,OU=Example Com Inc. Root CA,"
            "CN=Example Com Inc. Root CA"
        )
    )
    assert trusted.sha256 == untrusted.sha256 == _openssl_sha256(crt)
    for probe in (trusted, untrusted):
        problems = check_no_demo_security(
            replace(good_opensearch(), served_cert=probe)
        ).problems
        assert (
            "served certificate subject carries demo name 'CN=node-0.example.com'"
            in problems
        )
        assert (
            "served certificate subject carries demo name 'OU=node,O=node'" in problems
        )
        assert (
            "served certificate issuer carries demo name '*Example Com Inc*'"
            in problems
        )


# traces: AC-11.4.3
def test_pem_fingerprints_match_openssl_and_skip_private_keys(certs: Path) -> None:
    text = (certs / "ca.pem").read_text() + (certs / "api.pem").read_text()
    text += (certs / "api-key.pem").read_text()
    assert pem_cert_fingerprints(text) == [
        _openssl_sha256(certs / "ca.pem"),
        _openssl_sha256(certs / "api.pem"),
    ]
    assert pem_cert_fingerprints("not a certificate") == []
