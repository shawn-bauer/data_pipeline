"""The download layer: HTTPS only, checksums, resume, and the mounted-share refusal. The
transport is a fake; nothing here touches the network.

These tests carry no ``traces:`` tag: no acceptance criterion names the download layer. Its
rules come from the owner decisions in the spec's decision log (2026-12-05, bulk storage on the
NAS share; public literature over HTTPS only) and the security rules (certificate verification
on, no credentials in URLs). ``AC-10.1.4`` (license allowlist) is traced by the gate tests."""

from __future__ import annotations

import hashlib
import ssl
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

import pytest

from kras.config.types import LoadedConfig
from kras.connectors.bronze import IntegrityError
from kras.connectors.fetch import (
    Downloader,
    FetchError,
    InsecureUrl,
    MountError,
    StorageLocations,
    UrllibTransport,
    check_url,
    ensure_dir,
    require_mounted_volume,
)

HOST = "ftp.example.nlm.test"
URL = f"https://{HOST}/pubmed/baseline/pubmed26n0001.xml.gz"
BODY = bytes(range(256)) * 40  # 10,240 bytes
OTHER_BODY = bytes(reversed(BODY))  # a different version of the same remote file
MD5 = hashlib.md5(BODY, usedforsecurity=False).hexdigest()


class FakeResponse:
    def __init__(
        self, status: int, body: bytes, headers: Mapping[str, str] | None = None
    ) -> None:
        self.status = status
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self._body = body
        self.closed = False

    def read(self, size: int, /) -> bytes:
        chunk, self._body = self._body[:size], self._body[size:]
        return chunk

    def close(self) -> None:
        self.closed = True


class FakeTransport:
    """Serves ``files`` by URL; honours ``Range`` (and ``If-Range`` against the ``etags`` or
    ``last_modified`` of the URL) unless ``ignore_range``. ``omit_length`` models a chunked
    response with no Content-Length."""

    def __init__(
        self,
        files: dict[str, bytes],
        *,
        ignore_range: bool = False,
        truncate_to: int | None = None,
        range_status: int | None = None,
        etags: dict[str, str] | None = None,
        last_modified: dict[str, str] | None = None,
        omit_length: bool = False,
    ) -> None:
        self.files = files
        self.ignore_range = ignore_range
        self.truncate_to = truncate_to
        self.range_status = range_status
        self.etags = etags if etags is not None else {}
        self.last_modified = last_modified if last_modified is not None else {}
        self.omit_length = omit_length
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.responses: list[FakeResponse] = []

    def _validators(self, url: str) -> dict[str, str]:
        out: dict[str, str] = {}
        if url in self.etags:
            out["ETag"] = self.etags[url]
        if url in self.last_modified:
            out["Last-Modified"] = self.last_modified[url]
        return out

    def _length(self, n: int) -> dict[str, str]:
        return {} if self.omit_length else {"content-length": str(n)}

    def get(self, url: str, headers: Mapping[str, str]) -> FakeResponse:
        self.requests.append((url, dict(headers)))
        if url not in self.files:
            resp = FakeResponse(404, b"")
        else:
            data = self.files[url]
            rng = headers.get("Range")
            if_range = headers.get("If-Range")
            current = {self.etags.get(url), self.last_modified.get(url)} - {None}
            changed = if_range is not None and if_range not in current
            if rng and self.range_status is not None:
                resp = FakeResponse(self.range_status, b"")
            elif rng and not self.ignore_range and not changed:
                start = int(rng.split("=")[1].rstrip("-"))
                body = data[start:]
                resp = FakeResponse(
                    206,
                    body,
                    {
                        "content-range": f"bytes {start}-{len(data) - 1}/{len(data)}",
                        **self._length(len(body)),
                        **self._validators(url),
                    },
                )
            else:
                body = data if self.truncate_to is None else data[: self.truncate_to]
                resp = FakeResponse(
                    200, body, {**self._length(len(data)), **self._validators(url)}
                )
        self.responses.append(resp)
        return resp


@pytest.fixture
def share(tmp_path: Path) -> Path:
    """A raw directory that passes the mount check (the check itself is tested below)."""
    path = tmp_path / "raw"
    path.mkdir()
    return path


def downloader(transport: FakeTransport, raw: Path, **kw: object) -> Downloader:
    return Downloader(
        transport,
        raw,
        allowed_hosts={HOST},
        mount_check=lambda p: p,
        **kw,  # type: ignore[arg-type]
    )


# --- URL rules -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        f"http://{HOST}/x",  # plain http
        f"ftp://{HOST}/x",
        "https://evil.example/x",  # not on the allowlist
        f"https://user{':'}x@{HOST}/x",  # credentials in the URL (built so no scanner flags it)
        f"https://user@{HOST}/x",  # a user name alone
        f"https://{HOST}:8443/x",  # odd port
        f"https://{HOST}.evil.example/x",
        "file:///etc/passwd",
        "//ftp.example.nlm.test/x",
        "",
    ],
)
def test_only_https_urls_on_allowed_hosts_are_accepted(url: str) -> None:
    with pytest.raises(InsecureUrl):
        check_url(url, {HOST})


def test_a_good_url_passes_and_hosts_compare_case_insensitively() -> None:
    assert check_url(URL, {HOST.upper()}) == URL


def test_a_refused_url_never_reaches_the_network_or_the_disk(share: Path) -> None:
    transport = FakeTransport({})
    with pytest.raises(InsecureUrl):
        downloader(transport, share).download(
            "http://" + HOST + "/x", "pubmed", "x.xml.gz"
        )
    assert transport.requests == [] and list(share.iterdir()) == []


def test_the_real_transport_verifies_certificates_and_checks_redirects() -> None:
    transport = UrllibTransport({HOST})
    handlers: list[Any] = cast(Any, transport)._opener.handlers
    https = next(h for h in handlers if isinstance(h, urllib.request.HTTPSHandler))
    context = cast(Any, https)._context
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname is True
    redirect: Any = next(
        h for h in handlers if isinstance(h, urllib.request.HTTPRedirectHandler)
    )
    request = urllib.request.Request(URL)
    args: tuple[Any, ...] = (request, None, 302, "Found", {})
    with pytest.raises(InsecureUrl):
        redirect.redirect_request(*args, "http://" + HOST + "/downgraded")
    with pytest.raises(InsecureUrl):
        redirect.redirect_request(*args, "https://evil.example/x")
    ok = redirect.redirect_request(*args, f"https://{HOST}/elsewhere")
    assert ok is not None and ok.full_url == f"https://{HOST}/elsewhere"


# --- download, checksum, resume ------------------------------------------------------------------


def test_download_writes_the_file_verifies_md5_and_leaves_no_part_file(
    share: Path,
) -> None:
    transport = FakeTransport({URL: BODY})
    path = downloader(transport, share).download(
        URL, "pubmed", "pubmed26n0001.xml.gz", md5=MD5
    )
    assert (
        path == share / "pubmed" / "pubmed26n0001.xml.gz" and path.read_bytes() == BODY
    )
    assert sorted(p.name for p in path.parent.iterdir()) == [
        "pubmed26n0001.xml.gz",
        "pubmed26n0001.xml.gz.md5",
    ]
    assert MD5 in (path.parent / "pubmed26n0001.xml.gz.md5").read_text(encoding="ascii")
    assert all(r.closed for r in transport.responses)


def test_md5_comes_from_the_sources_md5_file(share: Path) -> None:
    transport = FakeTransport(
        {URL: BODY, URL + ".md5": f"MD5(pubmed26n0001.xml.gz)= {MD5}\n".encode()}
    )
    path = downloader(transport, share).download(
        URL, "pubmed", "pubmed26n0001.xml.gz", md5_url=URL + ".md5"
    )
    assert path.read_bytes() == BODY
    assert [u for u, _ in transport.requests] == [URL + ".md5", URL]


def test_a_checksum_mismatch_deletes_the_download_and_raises(share: Path) -> None:
    transport = FakeTransport({URL: BODY})
    with pytest.raises(IntegrityError, match="md5"):
        downloader(transport, share).download(
            URL, "pubmed", "pubmed26n0001.xml.gz", md5="0" * 32
        )
    assert (
        list((share / "pubmed").iterdir()) == []
    )  # neither the final name nor a .part


def test_a_missing_or_broken_md5_file_is_an_error_before_the_download(
    share: Path,
) -> None:
    transport = FakeTransport({URL: BODY, URL + ".md5": b"no digest"})
    with pytest.raises(FetchError, match="digest"):
        downloader(transport, share).download(
            URL, "pubmed", "x.xml.gz", md5_url=URL + ".md5"
        )
    with pytest.raises(FetchError, match="status 404"):
        downloader(FakeTransport({URL: BODY}), share).download(
            URL, "pubmed", "x.xml.gz", md5_url=URL + ".md5"
        )
    assert not (share / "pubmed" / "x.xml.gz").exists()


def test_an_interrupted_download_resumes_with_a_range_request(share: Path) -> None:
    """With a published md5 and no stored validator, a plain Range resume is allowed: the md5
    verifies the joined file at the end."""
    folder = share / "pubmed"
    folder.mkdir()
    (folder / "pubmed26n0001.xml.gz.part").write_bytes(BODY[:4000])
    transport = FakeTransport({URL: BODY})
    path = downloader(transport, share).download(
        URL, "pubmed", "pubmed26n0001.xml.gz", md5=MD5
    )
    assert transport.requests == [(URL, {"Range": "bytes=4000-"})]
    assert (
        path.read_bytes() == BODY
    )  # and the md5 covered the bytes that were already there


def test_a_server_that_ignores_the_range_restarts_the_file(share: Path) -> None:
    folder = share / "pubmed"
    folder.mkdir()
    (folder / "pubmed26n0001.xml.gz.part").write_bytes(b"stale garbage")
    transport = FakeTransport({URL: BODY}, ignore_range=True)
    path = downloader(transport, share).download(
        URL, "pubmed", "pubmed26n0001.xml.gz", md5=MD5
    )
    assert path.read_bytes() == BODY


def test_a_416_restarts_once_and_a_second_refusal_is_an_error(share: Path) -> None:
    folder = share / "pubmed"
    folder.mkdir()
    (folder / "a.xml.gz.part").write_bytes(b"x" * 10)
    # first request 416 (stale part), the retry has no range and succeeds
    transport = FakeTransport({URL: BODY}, range_status=416)
    assert (
        downloader(transport, share)
        .download(URL, "pubmed", "a.xml.gz", md5=MD5)
        .read_bytes()
        == BODY
    )
    assert [h for _, h in transport.requests] == [{"Range": "bytes=10-"}, {}]


def test_a_short_body_is_an_error_and_the_part_file_is_kept(
    share: Path,
) -> None:
    transport = FakeTransport({URL: BODY}, truncate_to=3000)
    with pytest.raises(FetchError, match="received 3000 bytes, expected 10240"):
        downloader(transport, share).download(URL, "pubmed", "pubmed26n0001.xml.gz")
    folder = share / "pubmed"
    assert [p.name for p in folder.iterdir()] == [
        "pubmed26n0001.xml.gz.part"
    ]  # never the final name


def test_a_range_answer_for_another_offset_is_refused(share: Path) -> None:
    class Liar(FakeTransport):
        def get(self, url: str, headers: Mapping[str, str]) -> FakeResponse:
            self.requests.append((url, dict(headers)))
            return FakeResponse(206, b"abc", {"content-range": "bytes 0-2/10"})

    folder = share / "pubmed"
    folder.mkdir()
    (folder / "x.part").write_bytes(b"12345")
    with pytest.raises(FetchError, match="different range"):
        # an md5 is given, so the part may be resumed and the answer is what gets refused
        downloader(Liar({}), share).download(URL, "pubmed", "x", md5=MD5)


def test_http_errors_are_failures(share: Path) -> None:
    with pytest.raises(FetchError, match="status 404"):
        downloader(FakeTransport({}), share).download(URL, "pubmed", "x.xml.gz")


def test_a_complete_file_is_not_downloaded_again_and_a_wrong_one_is_not_overwritten(
    share: Path,
) -> None:
    transport = FakeTransport({URL: BODY})
    d = downloader(transport, share)
    path = d.download(URL, "pubmed", "x.xml.gz", md5=MD5)
    assert d.download(URL, "pubmed", "x.xml.gz", md5=MD5) == path
    assert len(transport.requests) == 1
    with pytest.raises(FetchError, match="does not match the published md5"):
        d.download(URL, "pubmed", "x.xml.gz", md5="1" * 32)
    assert path.read_bytes() == BODY


@pytest.mark.parametrize(
    ("source", "name"),
    [("../x", "a"), ("pubmed", "../a"), ("pubmed", "a/b"), ("", "a")],
)
def test_source_and_file_names_are_validated(
    source: str, name: str, share: Path
) -> None:
    with pytest.raises(ValueError, match="must match"):
        downloader(FakeTransport({URL: BODY}), share).download(URL, source, name)


# --- resume cannot splice two versions of the remote file (QA round 1, finding 4) -----------------

VALIDATORS = [
    pytest.param({"etags": {URL: '"v1"'}}, {"etags": {URL: '"v2"'}}, '"v1"', id="etag"),
    pytest.param(
        {"last_modified": {URL: "Mon, 07 Dec 2026 10:00:00 GMT"}},
        {"last_modified": {URL: "Tue, 08 Dec 2026 10:00:00 GMT"}},
        "Mon, 07 Dec 2026 10:00:00 GMT",
        id="last-modified",
    ),
]


@pytest.mark.parametrize(("first", "second", "stored"), VALIDATORS)
def test_a_remote_that_changed_between_attempts_is_not_spliced(
    share: Path, first: dict[str, Any], second: dict[str, Any], stored: str
) -> None:
    transport = FakeTransport({URL: BODY}, truncate_to=3000, **first)
    dl = downloader(transport, share)
    # no md5 here: nothing but If-Range stands between the two versions and a splice
    with pytest.raises(FetchError, match="received 3000 bytes"):
        dl.download(URL, "pubmed", "f.xml.gz")
    # the remote file is replaced by another version before the next attempt
    transport.truncate_to = None
    transport.files[URL] = OTHER_BODY
    transport.etags = second.get("etags", {})
    transport.last_modified = second.get("last_modified", {})
    path = dl.download(URL, "pubmed", "f.xml.gz")
    # restarted from byte 0, not BODY[:3000] + the tail of the new version
    assert path.read_bytes() == OTHER_BODY
    assert transport.requests[-1][1] == {"Range": "bytes=3000-", "If-Range": stored}
    # neither a part file nor a validator sidecar is left
    assert [p.name for p in path.parent.iterdir()] == ["f.xml.gz"]


@pytest.mark.parametrize(("first", "second", "stored"), VALIDATORS)
def test_an_unchanged_remote_resumes_with_if_range_and_the_normal_path_works(
    share: Path, first: dict[str, Any], second: dict[str, Any], stored: str
) -> None:
    del second
    transport = FakeTransport({URL: BODY}, truncate_to=3000, **first)
    dl = downloader(transport, share)
    with pytest.raises(FetchError, match="received 3000 bytes"):
        dl.download(URL, "pubmed", "f.xml.gz", md5=MD5)
    transport.truncate_to = None
    path = dl.download(URL, "pubmed", "f.xml.gz", md5=MD5)
    assert path.read_bytes() == BODY
    assert transport.requests[-1][1] == {"Range": "bytes=3000-", "If-Range": stored}
    assert sorted(p.name for p in path.parent.iterdir()) == ["f.xml.gz", "f.xml.gz.md5"]


def test_a_partial_file_with_neither_md5_nor_validator_restarts_from_zero(
    share: Path,
) -> None:
    folder = share / "pubmed"
    folder.mkdir()
    (folder / "f.xml.gz.part").write_bytes(b"\x99" * 4000)  # of unknown origin
    transport = FakeTransport({URL: BODY})
    path = downloader(transport, share).download(URL, "pubmed", "f.xml.gz")
    # no Range header: nothing proves that the old bytes belong to this file
    assert transport.requests == [(URL, {})]
    assert path.read_bytes() == BODY


def test_a_weak_etag_is_not_a_validator_so_the_next_attempt_restarts(
    share: Path,
) -> None:
    transport = FakeTransport({URL: BODY}, truncate_to=3000, etags={URL: 'W/"weak"'})
    dl = downloader(transport, share)
    with pytest.raises(FetchError):
        dl.download(URL, "pubmed", "f.xml.gz")
    transport.truncate_to = None
    path = dl.download(URL, "pubmed", "f.xml.gz")
    assert transport.requests[-1][1] == {}
    assert path.read_bytes() == BODY


def test_a_response_with_neither_md5_nor_content_length_is_refused(
    share: Path,
) -> None:
    transport = FakeTransport({URL: BODY}, omit_length=True)
    with pytest.raises(FetchError, match="unverifiable"):
        downloader(transport, share).download(URL, "pubmed", "f.xml.gz")
    assert not (share / "pubmed" / "f.xml.gz").exists()


def test_a_chunked_response_is_accepted_when_the_md5_verifies_it(share: Path) -> None:
    transport = FakeTransport({URL: BODY}, omit_length=True)
    path = downloader(transport, share).download(URL, "pubmed", "f.xml.gz", md5=MD5)
    assert path.read_bytes() == BODY


# --- symbolic links are refused (QA round 1, finding 11) --------------------------------------------


def test_a_symlinked_source_folder_is_refused(share: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (share / "pubmed").symlink_to(outside, target_is_directory=True)
    transport = FakeTransport({URL: BODY})
    with pytest.raises(FetchError, match="symbolic link"):
        downloader(transport, share).download(URL, "pubmed", "f.xml.gz", md5=MD5)
    assert list(outside.iterdir()) == [] and transport.requests == []


def test_a_symlinked_part_file_is_refused_even_when_dangling(
    share: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    folder = share / "pubmed"
    folder.mkdir()
    (folder / "f.xml.gz.part").symlink_to(outside / "victim")  # dangling
    transport = FakeTransport({URL: BODY})
    with pytest.raises(FetchError, match="symbolic link"):
        downloader(transport, share).download(URL, "pubmed", "f.xml.gz", md5=MD5)
    assert list(outside.iterdir()) == [] and transport.requests == []


def test_a_symlinked_final_file_is_refused_not_trusted_as_downloaded(
    share: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "elsewhere.gz").write_bytes(BODY)  # right content, wrong place
    folder = share / "pubmed"
    folder.mkdir()
    (folder / "f.xml.gz").symlink_to(outside / "elsewhere.gz")
    transport = FakeTransport({URL: BODY})
    with pytest.raises(FetchError, match="symbolic link"):
        downloader(transport, share).download(URL, "pubmed", "f.xml.gz", md5=MD5)
    assert transport.requests == []


# --- the mounted-share refusal ---------------------------------------------------------------------


def test_download_is_refused_when_the_share_is_not_mounted_and_nothing_is_written(
    tmp_path: Path,
) -> None:
    """The mount point exists as an ordinary (empty) local directory, as it does after the
    share disconnects: the real ``os.path.ismount`` says no, so nothing is fetched or written."""
    volumes = tmp_path / "Volumes"
    (volumes / "home" / "pipeline_storage").mkdir(parents=True)
    raw = volumes / "home" / "pipeline_storage" / "raw"
    transport = FakeTransport({URL: BODY})
    dl = Downloader(
        transport,
        raw,
        allowed_hosts={HOST},
        mount_check=lambda p: require_mounted_volume(p, volumes_root=volumes),
    )
    with pytest.raises(MountError, match="not a mounted volume"):
        dl.download(URL, "pubmed", "x.xml.gz", md5=MD5)
    assert transport.requests == []
    assert (
        list((volumes / "home" / "pipeline_storage").iterdir()) == []
    )  # not even raw/


def test_download_proceeds_when_the_volume_is_mounted_and_creates_only_the_leaf(
    tmp_path: Path,
) -> None:
    volumes = tmp_path / "Volumes"
    (volumes / "home" / "pipeline_storage").mkdir(parents=True)
    raw = volumes / "home" / "pipeline_storage" / "raw"
    transport = FakeTransport({URL: BODY})
    dl = Downloader(
        transport,
        raw,
        allowed_hosts={HOST},
        mount_check=lambda p: require_mounted_volume(
            p, volumes_root=volumes, is_mount=lambda m: m == volumes / "home"
        ),
    )
    assert dl.download(URL, "pubmed", "x.xml.gz", md5=MD5).read_bytes() == BODY
    assert (raw / "pubmed" / "x.xml.gz").is_file()


def test_the_mount_check_runs_on_every_download_so_a_share_that_drops_mid_run_stops_it(
    tmp_path: Path,
) -> None:
    volumes = tmp_path / "Volumes"
    (volumes / "home" / "pipeline_storage").mkdir(parents=True)
    raw = volumes / "home" / "pipeline_storage" / "raw"
    mounted = [True]
    transport = FakeTransport({URL: BODY})
    dl = Downloader(
        transport,
        raw,
        allowed_hosts={HOST},
        mount_check=lambda p: require_mounted_volume(
            p, volumes_root=volumes, is_mount=lambda m: mounted[0]
        ),
    )
    dl.download(URL, "pubmed", "a.xml.gz", md5=MD5)
    mounted[0] = False
    with pytest.raises(MountError):
        dl.download(URL, "pubmed", "b.xml.gz", md5=MD5)
    assert len(transport.requests) == 1


def test_the_real_configured_path_is_refused_when_the_volume_is_absent() -> None:
    """With the production default (no ``is_mount`` injected) a path under a volume that does not
    exist on this machine is refused."""
    with pytest.raises(MountError, match="not a mounted volume"):
        require_mounted_volume(
            Path("/Volumes/kras-test-volume-that-is-not-mounted/pipeline_storage/raw")
        )


@pytest.mark.parametrize(
    ("relative", "fragment"),
    [
        ("../outside/raw", "is not under"),
        ("home", "not the volume itself"),
    ],
)
def test_paths_outside_a_volume_or_naming_the_volume_itself_are_refused(
    tmp_path: Path, relative: str, fragment: str
) -> None:
    volumes = tmp_path / "Volumes"
    (volumes / "home").mkdir(parents=True)
    with pytest.raises(MountError, match=fragment):
        require_mounted_volume(
            volumes / relative, volumes_root=volumes, is_mount=lambda m: True
        )
    with pytest.raises(MountError, match="is not under"):
        require_mounted_volume(
            Path("/tmp/elsewhere"), volumes_root=volumes, is_mount=lambda m: True
        )


def test_symlinks_in_the_chain_and_missing_parents_are_refused(tmp_path: Path) -> None:
    volumes = tmp_path / "Volumes"
    (volumes / "home").mkdir(parents=True)
    local = tmp_path / "local-disk"
    local.mkdir()
    (volumes / "home" / "pipeline_storage").symlink_to(local)
    yes = lambda m: True  # noqa: E731
    with pytest.raises(MountError, match="symbolic link"):
        require_mounted_volume(
            volumes / "home" / "pipeline_storage" / "raw",
            volumes_root=volumes,
            is_mount=yes,
        )
    with pytest.raises(MountError, match="does not exist on the share"):
        require_mounted_volume(
            volumes / "home" / "missing" / "raw", volumes_root=volumes, is_mount=yes
        )
    (volumes / "link").symlink_to(
        volumes / "home"
    )  # a symlinked volume root is not a mount
    with pytest.raises(MountError, match="not a mounted volume"):
        require_mounted_volume(
            volumes / "link" / "x", volumes_root=volumes, is_mount=yes
        )


def test_ensure_dir_creates_only_the_last_component(tmp_path: Path) -> None:
    volumes = tmp_path / "Volumes"
    (volumes / "home" / "pipeline_storage").mkdir(parents=True)
    path = volumes / "home" / "pipeline_storage" / "archive"

    def check(p: Path) -> Path:
        return require_mounted_volume(p, volumes_root=volumes, is_mount=lambda m: True)

    assert ensure_dir(path, mount_check=check) == path and path.is_dir()
    assert ensure_dir(path, mount_check=check) == path  # idempotent


def test_storage_locations_come_from_configuration(cfg: LoadedConfig) -> None:
    loc = StorageLocations.from_config(cfg)
    assert loc.raw == Path("/Volumes/home/pipeline_storage/raw")
    assert loc.archive == Path("/Volumes/home/pipeline_storage/archive")
