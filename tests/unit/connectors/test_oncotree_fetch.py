"""OncoTree release resolution, gated download and the opt-in cap mode of the Downloader (WU23).

A fake ``Transport`` serves every reply; nothing here touches the network.
"""

from __future__ import annotations

import copy
import errno
import fcntl
import http.client
import json
import os
import socket
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from kras.connectors import oncotree
from kras.connectors.fetch import (
    DEFAULT_CHUNK,
    Downloader,
    FetchError,
    InsecureUrl,
    Transport,
)
from kras.connectors.oncotree import (
    ALLOWED_HOSTS,
    ONCOTREE_HOST,
    TUMOR_TYPES_CAP,
    VERSIONS_CAP,
    OncotreeRelease,
    build_fetch_clients,
    fetch_release,
    resolve_release,
)
from tests.support.terminology_files import ONCOTREE_FIXTURES

FULLWIDTH_2026 = "".join(chr(c) for c in (0xFF12, 0xFF10, 0xFF12, 0xFF16))
VERSIONS_URL = f"https://{ONCOTREE_HOST}/api/versions"
RELEASE = OncotreeRelease("2026-11-20", "oncotree_2026_11_20")
TYPES_URL = f"https://{ONCOTREE_HOST}/api/tumorTypes?version=oncotree_2026_11_20"
FIXTURE_VERSIONS: list[dict[str, Any]] = json.loads(
    (ONCOTREE_FIXTURES / "versions.json").read_bytes()
)


class FakeResponse:
    """A response with scripted behaviour; records every requested read size."""

    def __init__(
        self,
        body: bytes = b"",
        *,
        status: int = 200,
        headers: Mapping[str, str] | None = None,
        fail_after: int | None = None,
        error: Exception | None = None,
    ) -> None:
        self.status = status
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self._body = body
        self._fail_after = fail_after
        self._error = error
        self.served = 0
        self.requests: list[int] = []
        self.closed = False

    def read(self, size: int, /) -> bytes:
        self.requests.append(size)
        if self._fail_after is not None and self.served >= self._fail_after:
            assert self._error is not None
            raise self._error
        limit = size
        if self._fail_after is not None:
            limit = min(size, self._fail_after - self.served)
        chunk, self._body = self._body[:limit], self._body[limit:]
        self.served += len(chunk)
        return chunk

    def close(self) -> None:
        self.closed = True


class FakeTransport:
    def __init__(self, responses: Mapping[str, FakeResponse] | None = None) -> None:
        self.responses = dict(responses or {})
        self.calls: list[tuple[str, dict[str, str]]] = []

    def get(self, url: str, headers: Mapping[str, str]) -> FakeResponse:
        self.calls.append((url, dict(headers)))
        return self.responses[url]


def versions_body(mutate: Callable[[list[Any]], Any] | None = None) -> bytes:
    entries = copy.deepcopy(FIXTURE_VERSIONS)
    if mutate is not None:
        replaced = mutate(entries)
        entries = replaced if replaced is not None else entries
    return json.dumps(entries).encode()


def resolve(body: bytes, **kw: Any) -> tuple[OncotreeRelease, FakeResponse]:
    response = FakeResponse(body, **kw)
    release = resolve_release(FakeTransport({VERSIONS_URL: response}))
    return release, response


def stable(entries: list[Any]) -> dict[str, Any]:
    return next(e for e in entries if e["api_identifier"] == "oncotree_latest_stable")


def twin(entries: list[Any]) -> dict[str, Any]:
    return next(e for e in entries if e["api_identifier"] == "oncotree_2026_11_20")


# -- resolution --------------------------------------------------------------------------------


def test_the_stable_release_resolves_to_its_dated_twin() -> None:
    # traces: AC-0.7.2
    release, response = resolve(versions_body())
    assert release == RELEASE
    assert response.closed


def test_the_twin_may_have_any_visibility() -> None:
    # traces: AC-0.7.2
    def show(entries: list[Any]) -> None:
        twin(entries)["visible"] = True

    assert resolve(versions_body(show))[0] == RELEASE


def test_unrelated_malformed_entries_do_not_stop_the_fetch() -> None:
    # traces: AC-0.7.2
    def add(entries: list[Any]) -> None:
        entries.append({"api_identifier": 5})
        entries.append({"api_identifier": "oncotree_development", "release_date": None})
        entries.append({"api_identifier": "oncotree_legacy_1.0", "visible": "x"})
        entries.append({})

    assert resolve(versions_body(add))[0] == RELEASE


def _drop_stable(entries: list[Any]) -> None:
    entries.remove(stable(entries))


def _dup_stable(entries: list[Any]) -> None:
    entries.append(copy.deepcopy(stable(entries)))


def _set(entry: Callable[[list[Any]], dict[str, Any]], key: str, value: Any) -> Any:
    def mutate(entries: list[Any]) -> None:
        entry(entries)[key] = value

    return mutate


def _del(entry: Callable[[list[Any]], dict[str, Any]], key: str) -> Any:
    def mutate(entries: list[Any]) -> None:
        del entry(entries)[key]

    return mutate


def _no_twin(entries: list[Any]) -> None:
    entries.remove(twin(entries))


def _two_twins(entries: list[Any]) -> None:
    other = copy.deepcopy(twin(entries))
    other["api_identifier"] = "oncotree_2026_11_21"
    entries.append(other)


def _twin_named_wrongly(entries: list[Any]) -> None:
    twin(entries)["api_identifier"] = "oncotree_2026_11_21"


REFUSED_VERSIONS: list[tuple[str, Callable[[list[Any]], Any]]] = [
    ("missing stable", _drop_stable),
    ("duplicate stable", _dup_stable),
    ("visible 1", _set(stable, "visible", 1)),
    ("visible 'true'", _set(stable, "visible", "true")),
    ("visible missing", _del(stable, "visible")),
    ("visible false", _set(stable, "visible", False)),
    ("bad calendar date", _set(stable, "release_date", "2026-13-40")),
    ("no dashes", _set(stable, "release_date", "20261120")),
    ("non-ascii digits", _set(stable, "release_date", FULLWIDTH_2026 + "-11-20")),
    ("release_date not a str", _set(stable, "release_date", 20261120)),
    ("release_date missing", _del(stable, "release_date")),
    ("no twin", _no_twin),
    ("two twins", _two_twins),
    ("twin name differs from the date", _twin_named_wrongly),
    ("twin release_date not a str", _set(twin, "release_date", 5)),
    ("entry not a dict", lambda entries: entries.append("oncotree_latest_stable")),
    ("top level not a list", lambda entries: {"versions": entries}),
]


@pytest.mark.parametrize(
    "mutate", [m for _, m in REFUSED_VERSIONS], ids=[n for n, _ in REFUSED_VERSIONS]
)
def test_a_reply_that_is_not_exactly_as_specified_is_refused(
    mutate: Callable[[list[Any]], Any],
) -> None:
    # traces: AC-0.7.2
    response = FakeResponse(versions_body(mutate))
    transport = FakeTransport({VERSIONS_URL: response})
    with pytest.raises(FetchError):
        resolve_release(transport)
    assert len(transport.calls) == 1  # nothing is retried
    assert response.closed


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not json",
        b"\xff\xfe[]",
        b'[{"api_identifier": "a", "api_identifier": "b"}]',
        b'[{"api_identifier": "oncotree_latest_stable", "x": NaN}]',
        b"[" * 200_000 + b"]" * 200_000,
        b"[" + b"0" * 5000 + b"]",  # Python's integer digit limit raises ValueError
    ],
    ids=[
        "empty",
        "not-json",
        "bad-utf8",
        "duplicate-keys",
        "nan",
        "nesting-bomb",
        "huge-int",
    ],
)
def test_an_undecodable_reply_is_refused(body: bytes) -> None:
    # traces: AC-0.7.2
    response = FakeResponse(body)
    with pytest.raises(FetchError):
        resolve_release(FakeTransport({VERSIONS_URL: response}))
    assert response.closed


@pytest.mark.parametrize("status", [301, 404, 500])
def test_a_status_other_than_200_is_refused(status: int) -> None:
    # traces: AC-0.7.2
    response = FakeResponse(versions_body(), status=status)
    with pytest.raises(FetchError, match=str(status)):
        resolve_release(FakeTransport({VERSIONS_URL: response}))
    assert response.closed


def test_a_reply_over_one_mebibyte_is_refused_after_reading_one_byte_too_many() -> None:
    # traces: AC-0.7.2
    response = FakeResponse(b" " * (VERSIONS_CAP + 5000))
    with pytest.raises(FetchError, match="exceeds"):
        resolve_release(FakeTransport({VERSIONS_URL: response}))
    assert response.served == VERSIONS_CAP + 1
    assert all(r <= DEFAULT_CHUNK for r in response.requests)
    assert response.closed


def test_a_reply_of_exactly_the_cap_is_read_whole() -> None:
    # traces: AC-0.7.2
    body = versions_body()
    padded = body[:-1] + b" " * (VERSIONS_CAP - len(body)) + body[-1:]
    assert len(padded) == VERSIONS_CAP
    assert resolve(padded)[0] == RELEASE


@pytest.mark.parametrize(
    "error", [http.client.IncompleteRead(b"x"), TimeoutError(), OSError("reset")]
)
def test_a_read_error_is_a_fetch_error_and_the_response_is_closed(
    error: Exception,
) -> None:
    # traces: AC-0.7.2
    response = FakeResponse(versions_body(), fail_after=10, error=error)
    with pytest.raises(FetchError, match="read failed"):
        resolve_release(FakeTransport({VERSIONS_URL: response}))
    assert response.closed


@pytest.mark.parametrize(
    ("date_text", "identifier"),
    [
        ("2026-11-20", "oncotree_2026_11_21"),
        ("2026-13-01", "oncotree_2026_13_01"),
        ("2026-11-2", "oncotree_2026_11_2"),
        ("20261120", "oncotree_20261120"),
        ("2026-11-20", "oncotree_2026_11_20 "),
    ],
)
def test_a_release_object_cannot_mismatch_its_name(
    date_text: str, identifier: str
) -> None:
    # traces: AC-0.7.2
    with pytest.raises(ValueError, match=r"release date|api identifier"):
        OncotreeRelease(date_text, identifier)


# -- allowlist ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "base",
    [
        "https://www.oncokb.org/api/v1",
        "https://oncokb.org/api",
        "https://evil.example/api",
        "https://oncotree.mskcc.org.evil.example/api",
        "http://oncotree.mskcc.org/api",
        "https://oncotree.mskcc.org:8443/api",
        "https://user:pw@oncotree.mskcc.org/api",  # pragma: allowlist secret
    ],
)
def test_other_hosts_are_refused_before_any_request(
    base: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # traces: AC-0.7.1
    monkeypatch.setattr(oncotree, "API_BASE", base)
    transport = FakeTransport()
    wide = Downloader(
        transport,
        tmp_path,
        allowed_hosts={"evil.example", "oncokb.org", "www.oncokb.org", *ALLOWED_HOSTS},
        mount_check=lambda p: p,
    )
    with pytest.raises(InsecureUrl):
        fetch_release(wide, RELEASE)
    with pytest.raises(InsecureUrl):
        resolve_release(transport)
    assert transport.calls == []
    assert not (tmp_path / "oncotree").exists()


def test_the_allowlist_is_exactly_the_oncotree_host() -> None:
    # traces: AC-0.7.1
    assert frozenset({"oncotree.mskcc.org"}) == ALLOWED_HOSTS


def test_build_fetch_clients_confines_the_transport_and_the_downloader(
    tmp_path: Path,
) -> None:
    # traces: AC-0.7.1
    seen: list[tuple[Any, ...]] = []
    fake = FakeTransport()

    def factory(hosts: Any, *, timeout: float) -> Transport:
        seen.append((hosts, timeout))
        return fake

    transport, downloader = build_fetch_clients(
        tmp_path, mount_check=lambda p: p, timeout=7.0, transport_factory=factory
    )
    assert transport is fake
    assert seen == [(ALLOWED_HOSTS, 7.0)]
    assert fake.calls == []  # building a client starts nothing
    with pytest.raises(InsecureUrl):
        downloader.download("https://www.oncokb.org/api/x", "oncotree", "x.json")
    assert fake.calls == []


def test_importing_and_building_the_real_clients_opens_no_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.7.2
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("network access")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    transport, downloader = build_fetch_clients(tmp_path, mount_check=lambda p: p)
    assert transport is not None and downloader is not None


def test_fetch_release_downloads_the_dated_release_in_cap_mode(tmp_path: Path) -> None:
    # traces: AC-0.7.1, AC-0.7.2
    body = b'[{"code": "A"}]'
    transport = FakeTransport({TYPES_URL: FakeResponse(body)})  # no Content-Length
    downloader = Downloader(
        transport, tmp_path, allowed_hosts=ALLOWED_HOSTS, mount_check=lambda p: p
    )
    path = fetch_release(downloader, RELEASE)
    assert path == tmp_path / "oncotree" / "oncotree_tumor_types_2026-11-20.json"
    assert path.read_bytes() == body
    assert transport.calls == [(TYPES_URL, {})]
    assert TUMOR_TYPES_CAP == 5 * 1024 * 1024


# -- cap mode ----------------------------------------------------------------------------------


class Capped:
    """A Downloader over a one-URL fake transport, for cap-mode tests."""

    def __init__(self, tmp_path: Path, response: FakeResponse | None = None) -> None:
        self.url = TYPES_URL
        self.transport = FakeTransport({TYPES_URL: response} if response else {})
        self.raw = tmp_path
        self.folder = tmp_path / "oncotree"
        self.downloader = Downloader(
            self.transport,
            tmp_path,
            allowed_hosts=ALLOWED_HOSTS,
            mount_check=lambda p: p,
            chunk_size=100,
        )

    def run(self, cap: Any = 1000, **kw: Any) -> Path:
        return self.downloader.download(
            self.url, "oncotree", "f.json", unverified_length_cap=cap, **kw
        )

    def leftovers(self) -> list[str]:
        if not self.folder.exists():
            return []
        return sorted(p.name for p in self.folder.iterdir() if p.name != "f.json.lock")


def test_a_body_within_the_cap_is_kept_without_length_or_md5(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    cap = Capped(tmp_path, FakeResponse(b"x" * 1000))
    assert cap.run().read_bytes() == b"x" * 1000
    assert cap.leftovers() == ["f.json"]
    assert cap.transport.calls == [(TYPES_URL, {})]  # no Range, no If-Range


def test_a_body_over_the_cap_is_aborted_and_nothing_is_left(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    response = FakeResponse(b"x" * 5000)
    cap = Capped(tmp_path, response)
    with pytest.raises(FetchError, match="cap"):
        cap.run()
    assert cap.leftovers() == []
    assert response.served == 1001  # never more than cap + 1 bytes are read
    assert all(r <= 100 for r in response.requests)
    assert response.closed


def test_reads_ask_for_no_more_than_the_remaining_cap_plus_one(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    response = FakeResponse(b"x" * 250)
    cap = Capped(tmp_path, response)
    cap.run(cap=250)
    assert response.requests == [100, 100, 51, 1]


def test_a_declared_length_over_the_cap_is_refused_before_reading(
    tmp_path: Path,
) -> None:
    # traces: AC-0.7.2
    response = FakeResponse(b"x" * 10, headers={"Content-Length": "1001"})
    cap = Capped(tmp_path, response)
    with pytest.raises(FetchError, match="declared"):
        cap.run()
    assert response.requests == []
    assert cap.leftovers() == []


@pytest.mark.parametrize(
    "error", [http.client.IncompleteRead(b"x"), OSError("reset"), TimeoutError()]
)
def test_a_read_error_mid_stream_leaves_no_part_file(
    tmp_path: Path, error: Exception
) -> None:
    # traces: AC-0.7.2
    cap = Capped(tmp_path, FakeResponse(b"x" * 500, fail_after=150, error=error))
    with pytest.raises(FetchError, match="interrupted"):
        cap.run()
    assert cap.leftovers() == []


def test_a_content_length_mismatch_leaves_no_part_file(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    cap = Capped(tmp_path, FakeResponse(b"x" * 500, headers={"Content-Length": "600"}))
    with pytest.raises(FetchError, match="expected 600"):
        cap.run()
    assert cap.leftovers() == []


def test_a_non_digit_content_length_counts_as_missing(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    ok = Capped(tmp_path, FakeResponse(b"x" * 10, headers={"Content-Length": "abc"}))
    assert ok.run().read_bytes() == b"x" * 10
    other = tmp_path / "other"
    other.mkdir()
    big = Capped(other, FakeResponse(b"x" * 5000, headers={"Content-Length": "-1"}))
    with pytest.raises(FetchError, match="cap"):
        big.run()  # the cap still applies


@pytest.mark.parametrize("status", [206, 404, 500])
def test_only_status_200_is_accepted(tmp_path: Path, status: int) -> None:
    # traces: AC-0.7.2
    cap = Capped(tmp_path, FakeResponse(b"x", status=status))
    with pytest.raises(FetchError, match=str(status)):
        cap.run()
    assert cap.leftovers() == []


def test_a_416_is_one_call_and_an_error_not_a_retry(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    cap = Capped(tmp_path, FakeResponse(b"", status=416))
    with pytest.raises(FetchError, match="416"):
        cap.run()
    assert len(cap.transport.calls) == 1
    assert cap.leftovers() == []


def test_a_stale_part_file_is_removed_and_nothing_is_resumed(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    cap = Capped(tmp_path, FakeResponse(b"fresh"))
    cap.folder.mkdir()
    (cap.folder / "f.json.part").write_bytes(b"stale bytes")
    (cap.folder / "f.json.part.validator").write_text('"etag-1"\n')
    assert cap.run().read_bytes() == b"fresh"
    assert cap.transport.calls == [(TYPES_URL, {})]
    assert cap.leftovers() == ["f.json"]


def test_a_second_download_holding_the_lock_is_refused_before_any_request(
    tmp_path: Path,
) -> None:
    # traces: AC-0.7.2
    cap = Capped(tmp_path, FakeResponse(b"x"))
    cap.folder.mkdir()
    (cap.folder / "f.json.part").write_bytes(b"other download in progress")
    fd = os.open(cap.folder / "f.json.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(FetchError, match="in progress"):
            cap.run()
    finally:
        os.close(fd)
    assert cap.transport.calls == []
    assert (cap.folder / "f.json.part").read_bytes() == b"other download in progress"
    assert not (cap.folder / "f.json").exists()
    # the lock is released with the descriptor: the next run goes through
    assert cap.run().read_bytes() == b"x"


def test_the_lock_is_released_after_a_failed_download(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    cap = Capped(tmp_path, FakeResponse(b"x" * 5000))
    with pytest.raises(FetchError):
        cap.run()
    cap.transport.responses[TYPES_URL] = FakeResponse(b"ok")
    assert cap.run().read_bytes() == b"ok"


def test_an_existing_complete_file_is_not_downloaded_again(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    cap = Capped(tmp_path, FakeResponse(b"new"))
    cap.folder.mkdir()
    (cap.folder / "f.json").write_bytes(b"old")
    assert cap.run().read_bytes() == b"old"
    assert cap.transport.calls == []


@pytest.mark.parametrize("bad", [True, False, 0, -1, "5", 1.5, 2**0.5])
def test_an_invalid_cap_is_refused_before_mount_filesystem_or_network(
    tmp_path: Path, bad: Any
) -> None:
    # traces: AC-0.7.2
    def no_mount(path: Path) -> Path:
        raise AssertionError("mount checked before the cap")

    transport = FakeTransport()
    downloader = Downloader(
        transport, tmp_path / "raw", allowed_hosts=ALLOWED_HOSTS, mount_check=no_mount
    )
    with pytest.raises(ValueError, match="positive int"):
        downloader.download(TYPES_URL, "oncotree", "f.json", unverified_length_cap=bad)
    assert transport.calls == []


@pytest.mark.parametrize(
    "kw",
    [
        {"md5": "0" * 32},
        {"md5_url": f"https://{ONCOTREE_HOST}/api/x.md5"},
    ],
)
def test_a_cap_cannot_be_combined_with_a_checksum(
    tmp_path: Path, kw: dict[str, str]
) -> None:
    # traces: AC-0.7.2
    cap = Capped(tmp_path, FakeResponse(b"x"))
    with pytest.raises(ValueError, match="cannot be combined"):
        cap.run(**kw)
    assert cap.transport.calls == []


def test_without_a_cap_a_stream_with_no_length_is_still_refused(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    transport = FakeTransport({TYPES_URL: FakeResponse(b"x" * 10)})
    downloader = Downloader(
        transport, tmp_path, allowed_hosts=ALLOWED_HOSTS, mount_check=lambda p: p
    )
    with pytest.raises(FetchError, match="unverifiable"):
        downloader.download(TYPES_URL, "oncotree", "f.json")
    assert not (tmp_path / "oncotree" / "f.json").exists()
    assert not (tmp_path / "oncotree" / "f.json.part").exists()


def test_a_planted_symlink_for_the_lock_or_part_is_refused(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_bytes(b"keep")
    for victim in ("f.json.lock", "f.json.part"):
        raw = tmp_path / victim.replace(".", "_")
        cap = Capped(raw, FakeResponse(b"x"))
        cap.folder.mkdir(parents=True)
        (cap.folder / victim).symlink_to(elsewhere)
        with pytest.raises(FetchError, match="symbolic link"):
            cap.run()
        assert cap.transport.calls == []
    assert elsewhere.read_bytes() == b"keep"


def test_a_lock_symlink_planted_after_the_check_is_refused_by_o_nofollow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.7.2
    cap = Capped(tmp_path, FakeResponse(b"x"))
    cap.folder.mkdir()
    target = tmp_path / "elsewhere"
    target.write_bytes(b"keep")
    real_open = os.open

    def planting(path: Any, flags: int, mode: int = 0o777) -> int:
        if str(path).endswith(".lock"):
            Path(path).symlink_to(target)
        return real_open(path, flags, mode)

    monkeypatch.setattr(os, "open", planting)
    with pytest.raises(FetchError, match="lock") as info:
        cap.run()
    assert isinstance(info.value.__cause__, OSError)
    assert info.value.__cause__.errno == errno.ELOOP
    assert cap.transport.calls == []


def test_a_declared_length_equal_to_the_cap_and_body_is_accepted(
    tmp_path: Path,
) -> None:
    # traces: AC-0.7.2
    cap = Capped(
        tmp_path, FakeResponse(b"x" * 1000, headers={"Content-Length": "1000"})
    )
    assert cap.run().read_bytes() == b"x" * 1000
    assert cap.leftovers() == ["f.json"]


def test_a_planted_symlink_for_the_final_file_is_refused(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_bytes(b"keep")
    cap = Capped(tmp_path / "raw", FakeResponse(b"x"))
    cap.folder.mkdir(parents=True)
    (cap.folder / "f.json").symlink_to(elsewhere)
    with pytest.raises(FetchError, match="symbolic link"):
        cap.run()
    assert cap.transport.calls == []
    assert elsewhere.read_bytes() == b"keep"


def test_a_symlinked_source_directory_is_refused(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    real = tmp_path / "real"
    real.mkdir()
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "oncotree").symlink_to(real, target_is_directory=True)
    cap = Capped(raw, FakeResponse(b"x"))
    with pytest.raises(FetchError, match="symbolic link"):
        cap.run()
    assert cap.transport.calls == []
    assert list(real.iterdir()) == []  # not even the lock file was created


def test_a_failed_rename_is_a_fetch_error_and_leaves_no_part_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.7.2
    def refuse(src: Any, dst: Any) -> None:
        raise OSError(errno.EXDEV, "cross-device link")

    monkeypatch.setattr(os, "replace", refuse)
    cap = Capped(tmp_path, FakeResponse(b"x" * 10))
    with pytest.raises(FetchError, match="cannot finish"):
        cap.run()
    assert cap.leftovers() == []  # no f.json, no f.json.part


def test_an_os_error_on_the_part_file_is_a_fetch_error(tmp_path: Path) -> None:
    # traces: AC-0.7.2
    cap = Capped(tmp_path, FakeResponse(b"x"))
    cap.folder.mkdir()
    (cap.folder / "f.json.part").mkdir()  # cannot be replaced by a file
    with pytest.raises(FetchError, match="cannot remove"):
        cap.run()
    assert cap.transport.calls == []
