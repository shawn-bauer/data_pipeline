"""Boundary and hardening tests for the download layer (WU16 mutation run 1, round 4).

No ``traces:`` tag: no acceptance criterion names the download layer (see ``test_fetch.py``)."""

from __future__ import annotations

from pathlib import Path

import pytest

from kras.connectors.bronze import IntegrityError
from kras.connectors.fetch import FetchError, InsecureUrl, check_url
from tests.unit.connectors.test_fetch import (
    BODY,
    HOST,
    MD5,
    URL,
    FakeTransport,
    downloader,
    share,  # noqa: F401  (fixture)
)
from tests.unit.connectors.test_fetch_partial_content import (
    NAME,
    Scripted,
    with_part,
)

CAP = 256  # the validator length cap


@pytest.mark.parametrize(
    "md5_url",
    [f"http://{HOST}/x.md5", "https://evil.example/x.md5"],
    ids=["plain-http", "other-host"],
)
def test_a_bad_md5_url_is_refused_before_any_request(
    share: Path,  # noqa: F811
    md5_url: str,
) -> None:
    transport = FakeTransport({URL: BODY})
    with pytest.raises(InsecureUrl):
        downloader(transport, share).download(URL, "pubmed", NAME, md5_url=md5_url)
    assert transport.requests == []
    assert list(share.iterdir()) == []


def test_a_planted_validator_symlink_is_not_written_through(
    share: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("precious\n", encoding="ascii")
    folder = share / "pubmed"
    folder.mkdir()
    (folder / f"{NAME}.part.validator").symlink_to(outside)
    transport = FakeTransport({URL: BODY}, etags={URL: '"v1"'})
    path = downloader(transport, share).download(URL, "pubmed", NAME, md5=MD5)
    assert path.read_bytes() == BODY
    assert outside.read_text(encoding="ascii") == "precious\n"


def test_a_symlinked_validator_file_is_ignored_and_the_download_restarts(
    share: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text('"v1"\n', encoding="ascii")  # a perfectly good validator
    folder = share / "pubmed"
    folder.mkdir()
    (folder / f"{NAME}.part").write_bytes(b"\x99" * 4000)
    (folder / f"{NAME}.part.validator").symlink_to(outside)
    transport = FakeTransport({URL: BODY}, etags={URL: '"v1"'})
    path = downloader(transport, share).download(URL, "pubmed", NAME)  # no md5
    assert transport.requests == [(URL, {})]  # no Range, no If-Range
    assert path.read_bytes() == BODY


@pytest.mark.parametrize(
    "etag",
    ['"' + "e" * CAP + '"', '"a\rb"'],
    ids=["over-the-cap", "carriage-return"],
)
def test_an_unusable_etag_is_neither_stored_nor_sent(
    share: Path,  # noqa: F811
    etag: str,
) -> None:
    transport = FakeTransport({URL: BODY}, truncate_to=3000, etags={URL: etag})
    dl = downloader(transport, share)
    with pytest.raises(FetchError, match="received 3000 bytes"):
        dl.download(URL, "pubmed", NAME, md5=MD5)
    assert not (share / "pubmed" / f"{NAME}.part.validator").exists()
    transport.truncate_to = None
    path = dl.download(URL, "pubmed", NAME, md5=MD5)
    assert transport.requests[-1][1] == {"Range": "bytes=3000-"}  # no If-Range
    assert path.read_bytes() == BODY


def test_an_etag_of_exactly_the_cap_is_stored_and_sent(share: Path) -> None:  # noqa: F811
    etag = '"' + "e" * (CAP - 2) + '"'
    assert len(etag) == CAP
    transport = FakeTransport({URL: BODY}, truncate_to=3000, etags={URL: etag})
    dl = downloader(transport, share)
    with pytest.raises(FetchError, match="received 3000 bytes"):
        dl.download(URL, "pubmed", NAME, md5=MD5)
    transport.truncate_to = None
    dl.download(URL, "pubmed", NAME, md5=MD5)
    assert transport.requests[-1][1] == {"Range": "bytes=3000-", "If-Range": etag}


@pytest.mark.parametrize(
    "stored",
    ['"' + "e" * CAP + '"', '"a\rb"', ""],
    ids=["over-the-cap", "carriage-return", "empty"],
)
def test_an_unusable_validator_file_on_disk_is_not_sent(
    share: Path,  # noqa: F811
    stored: str,
) -> None:
    folder = share / "pubmed"
    folder.mkdir()
    (folder / f"{NAME}.part").write_bytes(BODY[:3000])
    (folder / f"{NAME}.part.validator").write_bytes(stored.encode("ascii") + b"\n")
    transport = FakeTransport({URL: BODY})
    path = downloader(transport, share).download(URL, "pubmed", NAME, md5=MD5)
    assert transport.requests == [(URL, {"Range": "bytes=3000-"})]
    assert path.read_bytes() == BODY


def test_a_malformed_md5_is_refused(share: Path) -> None:  # noqa: F811
    with pytest.raises(ValueError, match="32 hex"):
        downloader(FakeTransport({URL: BODY}), share).download(
            URL, "pubmed", NAME, md5="xyz"
        )


@pytest.mark.parametrize(
    "md5", ["0" * 33, "x" + "0" * 32, "0" * 32 + "x"], ids=["33", "x-first", "x-last"]
)
def test_an_md5_that_is_not_exactly_32_hex_characters_is_refused(
    share: Path,  # noqa: F811
    md5: str,
) -> None:
    transport = FakeTransport({URL: BODY})
    with pytest.raises(ValueError, match="32 hex"):
        downloader(transport, share).download(URL, "pubmed", NAME, md5=md5)
    assert transport.requests == []


# Superscript two, Arabic-Indic 3 and 5, empty, text.
ARABIC_INDIC = str.maketrans("0123456789", "".join(chr(0x660 + i) for i in range(10)))
BAD_LENGTHS = [
    "\xb2",
    "3".translate(ARABIC_INDIC),
    "",
    "12a",
    "5".translate(ARABIC_INDIC),
]


@pytest.mark.parametrize("length", BAD_LENGTHS, ids=repr)
def test_a_non_ascii_or_malformed_content_length_on_a_206_is_a_fetch_error(
    share: Path,  # noqa: F811
    length: str,
) -> None:
    with_part(share)
    transport = Scripted(
        206, b"x" * 5, {"content-range": "bytes 5-9/10", "content-length": length}
    )
    with pytest.raises(FetchError, match="Content-Length"):
        downloader(transport, share).download(URL, "pubmed", NAME, md5=MD5)


@pytest.mark.parametrize(
    "length",
    [*BAD_LENGTHS[:4], str(len(BODY)).translate(ARABIC_INDIC)],
    ids=repr,
)
def test_a_malformed_content_length_is_not_a_length_so_an_md5_less_download_is_refused(
    share: Path,  # noqa: F811
    length: str,
) -> None:
    transport = Scripted(200, BODY, {"content-length": length})
    with pytest.raises(FetchError, match="unverifiable"):
        downloader(transport, share).download(URL, "pubmed", NAME)


@pytest.mark.parametrize("length", [*BAD_LENGTHS[:2], BAD_LENGTHS[3]], ids=repr)
def test_a_malformed_content_length_does_not_stop_an_md5_verified_200(
    share: Path,  # noqa: F811
    length: str,
) -> None:
    transport = Scripted(200, BODY, {"content-length": length})
    path = downloader(transport, share).download(URL, "pubmed", NAME, md5=MD5)
    assert path.read_bytes() == BODY


@pytest.mark.parametrize("length", [*BAD_LENGTHS[:2], BAD_LENGTHS[3]], ids=repr)
def test_a_malformed_content_length_with_a_wrong_md5_is_an_integrity_error(
    share: Path,  # noqa: F811
    length: str,
) -> None:
    transport = Scripted(200, BODY, {"content-length": length})
    with pytest.raises(IntegrityError, match="md5"):
        downloader(transport, share).download(URL, "pubmed", NAME, md5="0" * 32)


def test_an_existing_final_file_without_an_md5_is_returned_without_a_request(
    share: Path,  # noqa: F811
) -> None:
    folder = share / "pubmed"
    folder.mkdir()
    (folder / NAME).write_bytes(b"already here")
    transport = FakeTransport({URL: BODY})
    path = downloader(transport, share).download(URL, "pubmed", NAME)
    assert path == folder / NAME and path.read_bytes() == b"already here"
    assert transport.requests == []


def test_the_default_https_port_is_accepted() -> None:
    url = f"https://{HOST}:443/x"
    assert check_url(url, {HOST}) == url


def test_a_content_range_with_trailing_text_is_refused(share: Path) -> None:  # noqa: F811
    with_part(share)
    transport = Scripted(
        206, b"x" * 5, {"content-range": "bytes 5-9/10 x", "content-length": "5"}
    )
    with pytest.raises(FetchError, match="Content-Range"):
        downloader(transport, share).download(URL, "pubmed", NAME, md5=MD5)
