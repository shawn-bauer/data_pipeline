"""Object store boundary: write rule, key safety and the S3 client against a fake transport."""

from __future__ import annotations

import hashlib
import http.client
import re
import ssl
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote

import pytest

from kras.runner import (
    InMemoryObjectStore,
    ObjectConflict,
    ObjectStoreError,
    S3ObjectStore,
)
from kras.runner.objectstore import deadletter_key, manifest_key, output_key, safe_key
from kras.s3sig import sigv4_authorization

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 6, 9, 0, 0, tzinfo=UTC)


class FakeS3:
    """Minimal S3 semantics behind the client's transport seam; records requests."""

    def __init__(self, *, honour_if_none_match: bool = True, page: int = 2) -> None:
        self.objects: dict[str, bytes] = {}
        self.requests: list[tuple[str, str, Mapping[str, str]]] = []
        self.honour = honour_if_none_match
        self.page = page
        self.status_override: int | None = None

    def __call__(  # noqa: PLR0911
        self, method: str, target: str, headers: Mapping[str, str], body: bytes
    ) -> tuple[int, bytes]:
        self.requests.append((method, target, dict(headers)))
        if self.status_override is not None:
            return self.status_override, b""
        path, _, query = target.partition("?")
        key = path.split("/", 2)[2] if path.count("/") >= 2 else ""
        if method == "HEAD":
            return (200, b"") if key in self.objects else (404, b"")
        if method == "GET" and not key:
            return self._list(query)
        if method == "GET":
            return (200, self.objects[key]) if key in self.objects else (404, b"")
        if method == "PUT" and not key:
            return 200, b""
        if method == "PUT":
            if (
                self.honour
                and headers.get("If-None-Match") == "*"
                and key in self.objects
            ):
                return 412, b""
            self.objects[key] = body
            return 200, b""
        return 405, b""

    def _list(self, query: str) -> tuple[int, bytes]:
        params = {
            unquote(k): unquote(v) for k, v in (p.split("=") for p in query.split("&"))
        }
        prefix = params["prefix"]
        after = params.get("continuation-token", "")
        keys = sorted(k for k in self.objects if k.startswith(prefix) and k > after)
        shown, more = keys[: self.page], len(keys) > self.page
        xml = "".join(f"<Contents><Key>{k}</Key></Contents>" for k in shown)
        xml += f"<IsTruncated>{'true' if more else 'false'}</IsTruncated>"
        if more:
            xml += f"<NextContinuationToken>{shown[-1]}</NextContinuationToken>"
        return 200, xml.encode()


def client(fake: FakeS3, endpoint: str = "http://127.0.0.1:8333") -> S3ObjectStore:
    return S3ObjectStore(
        endpoint,
        "kras-pipeline",
        "AKIDEXAMPLE",
        "s3cr3t-value",
        now=lambda: NOW,
        transport=fake,
    )


def test_in_memory_store_never_overwrites_with_different_bytes() -> None:
    # traces: AC-11.5.4
    s = InMemoryObjectStore()
    assert s.put_if_absent("a/b", b"1") == "created"
    assert s.put_if_absent("a/b", b"1") == "exists"
    with pytest.raises(ObjectConflict):
        s.put_if_absent("a/b", b"2")
    assert s.get("a/b") == b"1" and s.get("a/none") is None


def test_s3_put_get_and_write_rule() -> None:
    # traces: AC-11.5.4
    fake = FakeS3()
    c = client(fake)
    assert c.put_if_absent("outputs/s/1/x", b"data") == "created"
    assert c.put_if_absent("outputs/s/1/x", b"data") == "exists"
    with pytest.raises(ObjectConflict):
        c.put_if_absent("outputs/s/1/x", b"other")
    assert c.get("outputs/s/1/x") == b"data"
    assert c.get("outputs/s/1/missing") is None
    assert fake.objects["outputs/s/1/x"] == b"data"


def test_s3_race_on_a_store_that_enforces_if_none_match() -> None:
    # traces: AC-11.5.4
    fake = FakeS3()
    fake.objects["k"] = b"winner"  # another writer got there first
    c2 = client(fake)
    with pytest.raises(ObjectConflict):
        c2.put_if_absent("k", b"loser")
    assert fake.objects["k"] == b"winner"
    assert c2.put_if_absent("k", b"winner") == "exists"
    # The conflict path is PUT (412) then one GET to compare; no HEAD or GET beforehand.
    assert [r[0] for r in fake.requests] == ["PUT", "GET", "PUT", "GET"]


def test_s3_new_object_costs_one_put_and_no_get() -> None:
    # traces: AC-11.5.4
    fake = FakeS3()
    assert client(fake).put_if_absent("k", b"v") == "created"
    assert [r[0] for r in fake.requests] == ["PUT"]


def test_s3_412_with_the_key_absent_is_an_error() -> None:
    # traces: AC-11.5.4
    def odd(m: str, t: str, h: Mapping[str, str], b: bytes) -> tuple[int, bytes]:
        return (412, b"") if m == "PUT" else (404, b"")

    c = S3ObjectStore("http://localhost:1", "b", "a", "s", transport=odd)
    with pytest.raises(ObjectStoreError, match="412"):
        c.put_if_absent("k", b"v")


# traces: AC-11.5.4
@pytest.mark.parametrize(
    ("status", "expected"), [(200, True), (404, False)], ids=["200", "404"]
)
def test_exists_maps_head_status(status: int, expected: bool) -> None:
    fake = FakeS3()
    fake.status_override = status
    assert client(fake).exists("outputs/s/1/x") is expected
    assert fake.requests[0][0] == "HEAD"


@pytest.mark.parametrize("status", [301, 403, 500])
def test_exists_other_status_is_an_error(status: int) -> None:
    # traces: AC-11.5.4
    fake = FakeS3()
    fake.status_override = status
    with pytest.raises(ObjectStoreError, match=f"HEAD.*{status}"):
        client(fake).exists("k")


def test_ensure_bucket_accepts_409_only_when_the_bucket_is_reachable() -> None:
    # traces: AC-11.5.4
    def make(head_status: int) -> S3ObjectStore:
        def t(m: str, tgt: str, h: Mapping[str, str], b: bytes) -> tuple[int, bytes]:
            return (409, b"") if m == "PUT" else (head_status, b"")

        return S3ObjectStore("http://localhost:1", "b", "a", "s", transport=t)

    make(200).ensure_bucket()
    with pytest.raises(ObjectStoreError, match="403"):
        make(403).ensure_bucket()


def test_in_memory_exists() -> None:
    # traces: AC-11.5.4
    s = InMemoryObjectStore()
    s.put_if_absent("a/b", b"")
    assert s.exists("a/b") and not s.exists("a/c")
    with pytest.raises(ValueError):
        s.exists("../x")


def test_s3_requests_are_signed_and_never_log_the_secret() -> None:
    # traces: AC-11.4.4
    fake = FakeS3()
    c = client(fake)
    c.put_if_absent("outputs/s/1/x", b"data")
    for _, _, headers in fake.requests:
        assert headers["Authorization"].startswith(
            "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20261206/"
        )
        assert re.fullmatch(r"[0-9a-f]{64}", headers["x-amz-content-sha256"])
        assert "s3cr3t-value" not in "".join(headers.values())
    put = next(r for r in fake.requests if r[0] == "PUT")
    assert put[2]["x-amz-content-sha256"] == hashlib.sha256(b"data").hexdigest()
    assert put[2]["If-None-Match"] == "*"
    assert "s3cr3t-value" not in repr(c) and "AKIDEXAMPLE" not in repr(c)


def test_signature_depends_on_the_query_string() -> None:
    # traces: AC-11.4.4
    kw = {
        "method": "GET",
        "path": "/b",
        "headers": {"Host": "h", "x-amz-date": "20261206T090000Z"},
        "payload_sha256": "0" * 64,
        "access_key": "a",
        "secret_key": "s",
        "region": "us-east-1",
        "service": "s3",
        "amz_date": "20261206T090000Z",
    }
    assert sigv4_authorization(**kw) != sigv4_authorization(**kw, query="prefix=x")  # type: ignore[arg-type]


def test_list_keys_paginates_and_filters() -> None:
    # traces: AC-11.5.4
    fake = FakeS3(page=2)
    c = client(fake)
    for i in range(5):
        c.put_if_absent(f"deadletter/s/r/{i}.json", b"x")
    c.put_if_absent("manifests/s/r.json", b"y")
    assert c.list_keys("deadletter/") == [f"deadletter/s/r/{i}.json" for i in range(5)]
    assert c.list_keys("nothing/") == []


@pytest.mark.parametrize("status", [403, 500])
def test_http_errors_raise_object_store_error(status: int) -> None:
    # traces: AC-11.5.4
    fake = FakeS3()
    fake.status_override = status
    c = client(fake)
    for call in (
        lambda: c.get("k"),
        lambda: c.put_if_absent("k", b"1"),
        lambda: c.list_keys(""),
    ):
        with pytest.raises(ObjectStoreError, match=str(status)):
            call()
    with pytest.raises(ObjectStoreError):
        c.ensure_bucket()


def test_plain_http_only_for_loopback_and_the_internal_service() -> None:
    # traces: AC-11.4.4
    for ok in (
        "http://127.0.0.1:8333",
        "http://localhost:8333",
        "http://objectstore:8333",
        "https://s3.example.org",
    ):
        S3ObjectStore(ok, "b", "a", "s")
    for bad in ("http://s3.example.org", "http://10.0.0.5:8333", "ftp://x", "http://"):
        with pytest.raises(ValueError):
            S3ObjectStore(bad, "b", "a", "s")
    with pytest.raises(ValueError, match="credentials"):
        S3ObjectStore("https://s3.example.org", "b", "", "s")


class _FailingConnection:
    """Stands in for http.client.HTTPConnection: the 'network' raises, no socket opens."""

    exc: Exception = OSError("connection refused")

    def __init__(self, *args: object, **kwargs: object) -> None:
        pass

    def request(self, *args: object, **kwargs: object) -> None:
        raise self.exc

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    "exc", [OSError("connection refused SECRET"), http.client.BadStatusLine("SECRET")]
)
def test_network_failure_is_an_object_store_error_without_secrets(
    monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    # traces: AC-11.5.4
    _FailingConnection.exc = exc
    monkeypatch.setattr(http.client, "HTTPConnection", _FailingConnection)
    c = S3ObjectStore("http://127.0.0.1:1", "b", "AKID", "SECRET")
    with pytest.raises(ObjectStoreError) as err:
        c.get("k")
    assert "SECRET" not in str(err.value) and type(exc).__name__ in str(err.value)


class _OkResponse:
    status = 200

    def read(self) -> bytes:
        return b"ok"


class _RecordingHttps:
    contexts: list[object] = []  # noqa: RUF012

    def __init__(
        self, host: str, port: int, *, timeout: float, context: object
    ) -> None:
        self.contexts.append(context)

    def request(self, *args: object, **kwargs: object) -> None:
        pass

    def getresponse(self) -> _OkResponse:
        return _OkResponse()

    def close(self) -> None:
        pass


def test_ca_file_reaches_the_ssl_context_and_the_context_is_cached(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # traces: AC-11.4.4
    sentinel = object()
    calls: list[dict[str, object]] = []

    def fake_ctx(**kwargs: object) -> object:
        calls.append(kwargs)
        return sentinel

    _RecordingHttps.contexts = []
    monkeypatch.setattr(ssl, "create_default_context", fake_ctx)
    monkeypatch.setattr(http.client, "HTTPSConnection", _RecordingHttps)
    ca = tmp_path / "ca.pem"
    c = S3ObjectStore("https://s3.example.org", "b", "a", "s", ca_file=ca)
    assert c.get("k") == b"ok" and c.get("k") == b"ok"
    assert calls == [{"cafile": str(ca)}]  # verification on, our CA, built once
    assert _RecordingHttps.contexts == [sentinel, sentinel]


def test_without_ca_file_the_system_default_trust_is_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # traces: AC-11.4.4
    calls: list[dict[str, object]] = []

    def fake_ctx(**kwargs: object) -> object:
        calls.append(kwargs)
        return object()

    monkeypatch.setattr(ssl, "create_default_context", fake_ctx)
    monkeypatch.setattr(http.client, "HTTPSConnection", _RecordingHttps)
    S3ObjectStore("https://s3.example.org", "b", "a", "s").get("k")
    assert calls == [{"cafile": None}]


def _list_transport(*pages: str) -> S3ObjectStore:
    it = iter(pages)

    def t(m: str, tgt: str, h: Mapping[str, str], b: bytes) -> tuple[int, bytes]:
        return 200, next(it).encode()

    return S3ObjectStore("http://localhost:1", "b", "a", "s", transport=t)


def test_list_truncated_without_a_token_is_an_error() -> None:
    # traces: AC-11.5.4
    c = _list_transport(
        "<Contents><Key>a</Key></Contents><IsTruncated>true</IsTruncated>"
    )
    with pytest.raises(ObjectStoreError, match="without a token"):
        c.list_keys("")


def test_list_repeated_token_is_an_error() -> None:
    # traces: AC-11.5.4
    page = (
        "<Contents><Key>a</Key></Contents><IsTruncated>true</IsTruncated>"
        "<NextContinuationToken>t1</NextContinuationToken>"
    )
    with pytest.raises(ObjectStoreError, match="repeated"):
        _list_transport(page, page, page).list_keys("")


@pytest.mark.parametrize(
    "key", ["", "/a", "a//b", "a/../b", "a/./b", "a b", "é", "a?x", "a" * 600]
)
def test_unsafe_keys_are_refused(key: str) -> None:
    # traces: AC-11.5.4
    with pytest.raises(ValueError):
        safe_key(key)
    with pytest.raises(ValueError):
        InMemoryObjectStore().put_if_absent(key, b"x")


def test_key_layout() -> None:
    # traces: AC-11.5.4
    assert output_key("parse", "2", "sha256:ab") == "outputs/parse/2/ab"
    assert manifest_key("parse", "r1") == "manifests/parse/r1.json"
    dl = deadletter_key("parse", "r1", "item/é")
    assert re.fullmatch(r"deadletter/parse/r1/[0-9a-f]{64}\.json", dl)
    safe_key(dl)
