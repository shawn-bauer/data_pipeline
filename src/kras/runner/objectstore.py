"""Object store boundary of the pipeline runner: S3 layout on SeaweedFS (WU15).

The runner talks to a small ``ObjectStore`` protocol, so unit tests use an in-memory fake and
only the real client touches the network. The real client is stdlib only: HTTPS verified
against the local CA (``SSL_CERT_FILE`` or an explicit ``ca_file``; verification is never
turned off) and SigV4 signing from ``kras.s3sig``.

Write rule: an existing object is not replaced by different bytes. ``put_if_absent`` returns
``"created"`` or ``"exists"`` (identical bytes already there) and raises ``ObjectConflict``
when the key holds different bytes. Keys are built from content or run identifiers, so a
conflict means a real inconsistency.

Precondition, single writer per stage: the S3 client sends ``If-None-Match: *`` and the
pinned SeaweedFS answers 412 for an existing key (checked by the integration test
``test_if_none_match_on_an_existing_key``), so concurrent writers are refused per object.
The guarantee rests on that server behaviour, not on this code: a store that ignored the
header would let a racing writer replace an object, and the in-memory fake has no race at
all. The runner is designed for one writer per stage at a time; do not run two runners on
one stage concurrently.

Key layout, one bucket (default ``kras-pipeline``):

* ``outputs/<stage>/<stage_version>/<item_fingerprint>``  stage output of one item
* ``manifests/<stage>/<run_id>.json``                      run manifest
* ``deadletter/<stage>/<run_id>/<sha256(item_id)>.json``   failed item with its reason
"""

from __future__ import annotations

import hashlib
import html
import http.client
import ipaddress
import re
import ssl
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import quote, urlsplit

from kras.s3sig import sigv4_authorization

DEFAULT_BUCKET = "kras-pipeline"
REGION = "us-east-1"
OUTPUTS_PREFIX = "outputs"
MANIFESTS_PREFIX = "manifests"
DEADLETTER_PREFIX = "deadletter"
# Plain HTTP is accepted only for the loopback interface and for the compose-internal service
# name (the isolated `objects` network of docker/compose.yaml); everything else must be HTTPS.
PLAIN_HTTP_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "objectstore"})

_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_SAFE_KEY = re.compile(r"[A-Za-z0-9._/-]{1,512}")
_KEY_TAG = re.compile(r"<Key>([^<]*)</Key>")
_TOKEN_TAG = re.compile(r"<NextContinuationToken>([^<]*)</NextContinuationToken>")
_HTTP_OK = 200
_HTTP_NOT_FOUND = 404
_HTTP_CONFLICT = 409
_HTTP_PRECONDITION_FAILED = 412


class ObjectStoreError(Exception):
    """The object store failed or refused a request (infrastructure, not an item problem)."""


class ObjectConflict(Exception):
    """A key already holds different bytes; the existing object was left untouched."""


PutResult = Literal["created", "exists"]


class ObjectStore(Protocol):
    """What the runner needs from an object store."""

    def get(self, key: str) -> bytes | None:
        """Bytes at ``key``, or ``None`` when absent."""
        ...

    def exists(self, key: str) -> bool:
        """Whether ``key`` holds an object (no body is transferred)."""
        ...

    def put_if_absent(self, key: str, data: bytes) -> PutResult:
        """Write ``data`` unless ``key`` exists. Identical bytes: ``"exists"``; different
        bytes: ``ObjectConflict``. Does not replace an object, given the single-writer
        precondition in the module docstring."""
        ...

    def list_keys(self, prefix: str) -> list[str]:
        """Every key starting with ``prefix``, sorted."""
        ...


def safe_name(value: str, what: str) -> str:
    """Validate a stage name, stage version or run id for use inside an object key."""
    if not _SAFE_NAME.fullmatch(value):
        raise ValueError(f"{what} {value!r} must match {_SAFE_NAME.pattern}")
    return value


def safe_key(key: str) -> str:
    """Validate a full object key (no empty or dot segments, restricted characters)."""
    if not _SAFE_KEY.fullmatch(key) or any(
        seg in ("", ".", "..") for seg in key.split("/")
    ):
        raise ValueError(f"unsafe object key {key!r}")
    return key


def output_key(stage: str, stage_version: str, item_fingerprint: str) -> str:
    return f"{OUTPUTS_PREFIX}/{safe_name(stage, 'stage')}/{safe_name(stage_version, 'stage version')}/{item_fingerprint.removeprefix('sha256:')}"


def manifest_key(stage: str, run_id: str) -> str:
    return f"{MANIFESTS_PREFIX}/{safe_name(stage, 'stage')}/{safe_name(run_id, 'run id')}.json"


def deadletter_key(stage: str, run_id: str, item_id: str) -> str:
    digest = hashlib.sha256(item_id.encode("utf-8")).hexdigest()
    return f"{DEADLETTER_PREFIX}/{safe_name(stage, 'stage')}/{safe_name(run_id, 'run id')}/{digest}.json"


class InMemoryObjectStore:
    """Dict-backed store with the same write rule as the real one (tests and dry runs)."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def get(self, key: str) -> bytes | None:
        return self.objects.get(safe_key(key))

    def exists(self, key: str) -> bool:
        return safe_key(key) in self.objects

    def put_if_absent(self, key: str, data: bytes) -> PutResult:
        existing = self.objects.get(safe_key(key))
        if existing is None:
            self.objects[key] = bytes(data)
            return "created"
        if existing == data:
            return "exists"
        raise ObjectConflict(f"{key} already holds different bytes")

    def list_keys(self, prefix: str) -> list[str]:
        return sorted(k for k in self.objects if k.startswith(prefix))


Response = tuple[int, bytes]
Transport = Callable[[str, str, Mapping[str, str], bytes], Response]


class S3ObjectStore:
    """SigV4-signed S3 client for the SeaweedFS gateway (path-style addressing)."""

    def __init__(
        self,
        endpoint: str,
        bucket: str,
        access_key: str,
        secret_key: str,
        *,
        ca_file: Path | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        transport: Transport | None = None,
        timeout: float = 30.0,
    ) -> None:
        parts = urlsplit(endpoint)
        host = parts.hostname or ""
        if parts.scheme not in ("http", "https") or not host:
            raise ValueError("endpoint must be an http(s) URL with a host")
        if parts.scheme == "http" and not _plain_http_allowed(host):
            raise ValueError(
                f"plain HTTP is only allowed for {sorted(PLAIN_HTTP_HOSTS)}; use https for {host!r}"
            )
        if not access_key or not secret_key:
            raise ValueError("object store credentials must be non-empty")
        self._scheme = parts.scheme
        self._host = host
        self._port = parts.port or (443 if parts.scheme == "https" else 80)
        self._bucket = safe_name(bucket, "bucket")
        self._access_key = access_key
        self._secret_key = secret_key
        self._ca_file = ca_file
        self._now = now
        self._timeout = timeout
        self._ssl_ctx: ssl.SSLContext | None = None
        self._transport: Transport = transport or self._send

    def __repr__(self) -> str:  # never show the keys
        return (
            f"S3ObjectStore({self._scheme}://{self._host}:{self._port}/{self._bucket})"
        )

    # --- protocol -----------------------------------------------------------------------

    def get(self, key: str) -> bytes | None:
        status, body = self._request("GET", f"/{self._bucket}/{quote(safe_key(key))}")
        if status == _HTTP_NOT_FOUND:
            return None
        if status != _HTTP_OK:
            raise ObjectStoreError(f"GET {key}: HTTP {status}")
        return body

    def exists(self, key: str) -> bool:
        status, _ = self._request("HEAD", f"/{self._bucket}/{quote(safe_key(key))}")
        if status == _HTTP_NOT_FOUND:
            return False
        if status != _HTTP_OK:
            raise ObjectStoreError(f"HEAD {key}: HTTP {status}")
        return True

    def put_if_absent(self, key: str, data: bytes) -> PutResult:
        # The pinned SeaweedFS answers 412 to a PUT with ``If-None-Match: *`` on an existing
        # key (integration test), so the PUT itself is the atomic existence check. Only the
        # conflict path (412) fetches the stored bytes, to compare them with ``data``.
        status, _ = self._request(
            "PUT",
            f"/{self._bucket}/{quote(safe_key(key))}",
            body=data,
            extra={"If-None-Match": "*"},
        )
        if status == _HTTP_PRECONDITION_FAILED:
            raced = self.get(key)
            if raced is None:
                raise ObjectStoreError(f"PUT {key}: HTTP 412 but the key is absent")
            return self._compare(key, raced, data)
        if status != _HTTP_OK:
            raise ObjectStoreError(f"PUT {key}: HTTP {status}")
        return "created"

    def list_keys(self, prefix: str) -> list[str]:
        keys: list[str] = []
        token = ""
        seen_tokens: set[str] = set()
        while True:
            params = {"list-type": "2", "prefix": prefix}
            if token:
                params["continuation-token"] = token
            query = "&".join(
                f"{quote(k, safe='')}={quote(v, safe='')}"
                for k, v in sorted(params.items())
            )
            status, body = self._request("GET", f"/{self._bucket}", query=query)
            if status != _HTTP_OK:
                raise ObjectStoreError(f"LIST {prefix}: HTTP {status}")
            text = body.decode("utf-8")
            keys.extend(html.unescape(k) for k in _KEY_TAG.findall(text))
            more = _TOKEN_TAG.search(text)
            if "<IsTruncated>true</IsTruncated>" not in text:
                return sorted(keys)
            # A truncated page must say where to continue, and never twice the same way:
            # otherwise a silent short (or endless) listing would pass for a complete one.
            if more is None:
                raise ObjectStoreError(f"LIST {prefix}: truncated without a token")
            token = html.unescape(more.group(1))
            if token in seen_tokens:
                raise ObjectStoreError(f"LIST {prefix}: continuation token repeated")
            seen_tokens.add(token)

    def ensure_bucket(self) -> None:
        """Create the bucket if it does not exist. SeaweedFS answers 409 for a bucket that
        already exists; that counts as success only if a HEAD shows the bucket is ours."""
        status, _ = self._request("PUT", f"/{self._bucket}")
        if status == _HTTP_CONFLICT:
            status, _ = self._request("HEAD", f"/{self._bucket}")
        if status != _HTTP_OK:
            raise ObjectStoreError(f"create bucket {self._bucket}: HTTP {status}")

    # --- internals ----------------------------------------------------------------------

    @staticmethod
    def _compare(key: str, existing: bytes, data: bytes) -> PutResult:
        if existing == data:
            return "exists"
        raise ObjectConflict(f"{key} already holds different bytes")

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: bytes = b"",
        query: str = "",
        extra: Mapping[str, str] | None = None,
    ) -> Response:
        payload_hash = hashlib.sha256(body).hexdigest()
        amz_date = self._now().strftime("%Y%m%dT%H%M%SZ")
        default_port = 443 if self._scheme == "https" else 80
        host = (
            self._host if self._port == default_port else f"{self._host}:{self._port}"
        )
        headers = {
            "Host": host,
            "x-amz-content-sha256": payload_hash,
            "x-amz-date": amz_date,
        }
        headers["Authorization"] = sigv4_authorization(
            method=method,
            path=path,
            query=query,
            headers=headers,
            payload_sha256=payload_hash,
            access_key=self._access_key,
            secret_key=self._secret_key,
            region=REGION,
            service="s3",
            amz_date=amz_date,
        )
        headers.update(extra or {})
        target = f"{path}?{query}" if query else path
        return self._transport(method, target, headers, body)

    def _send(
        self, method: str, target: str, headers: Mapping[str, str], body: bytes
    ) -> Response:
        conn: http.client.HTTPConnection
        if self._scheme == "https":
            if self._ssl_ctx is None:
                self._ssl_ctx = ssl.create_default_context(
                    cafile=str(self._ca_file) if self._ca_file else None
                )
            conn = http.client.HTTPSConnection(
                self._host, self._port, timeout=self._timeout, context=self._ssl_ctx
            )
        else:
            conn = http.client.HTTPConnection(
                self._host, self._port, timeout=self._timeout
            )
        try:
            conn.request(method, target, body=body or None, headers=dict(headers))
            resp = conn.getresponse()
            return resp.status, resp.read()
        except (OSError, http.client.HTTPException) as exc:
            raise ObjectStoreError(
                f"{method} {target.partition('?')[0]}: {type(exc).__name__}"
            ) from exc
        finally:
            conn.close()


def _plain_http_allowed(host: str) -> bool:
    if host in PLAIN_HTTP_HOSTS:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
