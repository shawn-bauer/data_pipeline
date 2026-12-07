"""The hardened SeaweedFS (non-root user, read-only root filesystem, internal services on
loopback, ``objects`` network) really stores data, and still refuses unauthenticated access.

Runs against the real stack from the ``stack`` fixture (unique project, removed on teardown).
Requests are signed with the stdlib SigV4 helper the startup checks use; no extra dependency.
"""

from __future__ import annotations

import hashlib
import http.client
import re
from datetime import UTC, datetime

import pytest

from kras.s3sig import sigv4_authorization
from kras.startup.probes import run_docker
from tests.integration.conftest import Stack
from tests.integration.startup.conftest import wait_until

pytestmark = pytest.mark.integration

Credentials = tuple[str, str]


def _s3(
    port: int,
    method: str,
    path: str,
    body: bytes = b"",
    *,
    credentials: Credentials | None,
) -> tuple[int, bytes]:
    """One S3 request to 127.0.0.1:port, SigV4-signed with ``credentials`` or unsigned."""
    payload_hash = hashlib.sha256(body).hexdigest()
    headers: dict[str, str] = {}
    if credentials is not None:
        amz_date = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        headers = {
            "Host": f"127.0.0.1:{port}",
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        headers["Authorization"] = sigv4_authorization(
            method=method,
            path=path,
            headers=headers,
            payload_sha256=payload_hash,
            access_key=credentials[0],
            secret_key=credentials[1],
            region="us-east-1",
            service="s3",
            amz_date=amz_date,
        )
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.request(method, path, body=body or None, headers=headers)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


def _keys(stack: Stack) -> Credentials:
    return (stack.env["OBJECTSTORE_ACCESS_KEY"], stack.env["OBJECTSTORE_SECRET_KEY"])


# A few KB, and larger than the volume server's small-file handling (2 MiB).
_OBJECTS = {
    "small.bin": bytes(range(256)) * 16,
    "large.bin": hashlib.sha256(b"seed").digest() * (2 * 1024 * 1024 // 32 + 1),
}


# traces: AC-11.4.4
def test_hardened_object_store_stores_lists_returns_and_deletes_data_and_survives_restart(
    stack: Stack,
) -> None:
    port = stack.ports["objectstore"]
    keys = _keys(stack)
    bucket = "kras-it-" + stack.project.rsplit("-", 1)[-1]
    created = False
    try:
        status, body = _s3(port, "PUT", f"/{bucket}", credentials=keys)
        assert status == 200, body[:300]
        created = True
        for name, data in _OBJECTS.items():
            status, body = _s3(port, "PUT", f"/{bucket}/{name}", data, credentials=keys)
            assert status == 200, (name, body[:300])
        assert len(_OBJECTS["large.bin"]) > 2 * 1024 * 1024

        for name, data in _OBJECTS.items():
            status, body = _s3(port, "GET", f"/{bucket}/{name}", credentials=keys)
            assert status == 200 and body == data, name

        status, body = _s3(port, "GET", f"/{bucket}", credentials=keys)
        assert status == 200
        listed = re.findall(rb"<Key>([^<]+)</Key>", body)
        assert sorted(k.decode() for k in listed) == sorted(_OBJECTS)

        # Unsigned and wrong-key requests for the same operations are refused.
        wrong = (keys[0], "x" * 40)
        for cred in (None, wrong):
            for method, path, data in (
                ("PUT", f"/{bucket}/denied.bin", b"nope"),
                ("GET", f"/{bucket}/small.bin", b""),
                ("GET", f"/{bucket}", b""),
                ("DELETE", f"/{bucket}/small.bin", b""),
                ("PUT", f"/{bucket}-other", b""),
                ("DELETE", f"/{bucket}", b""),
            ):
                got, _ = _s3(port, method, path, data, credentials=cred)
                assert got == 403, (cred is None, method, path, got)
        assert _s3(port, "GET", f"/{bucket}/denied.bin", credentials=keys)[0] == 404
        status, body = _s3(port, "GET", f"/{bucket}/small.bin", credentials=keys)
        assert status == 200 and body == _OBJECTS["small.bin"]

        # Data survives a stop/start of the object-store container (named volume, read-only rootfs).
        stack.compose("stop", "objectstore", timeout=120)
        up = stack.compose("start", "objectstore", timeout=120)
        assert up.returncode == 0, up.stderr[-2000:]

        def back() -> bool:
            try:
                return (
                    _s3(port, "GET", f"/{bucket}/small.bin", credentials=keys)[0] == 200
                )
            except OSError:
                return False

        wait_until(
            back, timeout=120, what="the object store to serve data after a restart"
        )
        for name, data in _OBJECTS.items():
            status, body = _s3(port, "GET", f"/{bucket}/{name}", credentials=keys)
            assert status == 200 and body == data, ("after restart", name)
        health = run_docker(
            ["inspect", "-f", "{{.State.Running}}", stack.container_id("objectstore")]
        )
        assert health.strip() == "true"
    finally:
        if created:
            # Clean-up with the real operations (also proves DeleteObject and DeleteBucket).
            for name in _OBJECTS:
                status, _ = _s3(port, "DELETE", f"/{bucket}/{name}", credentials=keys)
                assert status in (200, 204), (name, status)
            status, _ = _s3(port, "DELETE", f"/{bucket}", credentials=keys)
            assert status in (200, 204), status
            assert _s3(port, "GET", f"/{bucket}/small.bin", credentials=keys)[0] == 404
