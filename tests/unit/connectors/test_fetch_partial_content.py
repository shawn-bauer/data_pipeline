"""A 206 is only trusted when it provably continues the bytes on disk (QA run 2, finding 1)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from kras.connectors.fetch import FetchError
from tests.unit.connectors.test_fetch import (
    BODY,
    MD5,
    OTHER_BODY,
    URL,
    FakeResponse,
    FakeTransport,
    downloader,
    share,  # noqa: F401  (fixture)
)

NAME = "f.xml.gz"


class IgnoresIfRange(FakeTransport):
    """Honours ``Range`` but ignores ``If-Range``: it answers 206 with the tail of whatever the
    file is now, with the validator headers in ``reply_headers`` (a broken or old server)."""

    def __init__(self, *a: Any, reply_headers: dict[str, str] | None = None, **kw: Any):
        super().__init__(*a, **kw)
        self.reply_headers = reply_headers if reply_headers is not None else {}

    def get(self, url: str, headers: Mapping[str, str]) -> FakeResponse:
        rng = headers.get("Range")
        if not rng or self.truncate_to is not None:
            return super().get(url, headers)
        self.requests.append((url, dict(headers)))
        data = self.files[url]
        start = int(rng.split("=")[1].rstrip("-"))
        body = data[start:]
        resp = FakeResponse(
            206,
            body,
            {
                "content-range": f"bytes {start}-{len(data) - 1}/{len(data)}",
                "content-length": str(len(body)),
                **self.reply_headers,
            },
        )
        self.responses.append(resp)
        return resp


CHANGED = [
    pytest.param({"etags": {URL: '"v1"'}}, {"ETag": '"v2"'}, id="etag-differs"),
    pytest.param({"etags": {URL: '"v1"'}}, {}, id="etag-absent"),
    pytest.param({"etags": {URL: '"v1"'}}, {"ETag": 'W/"v1"'}, id="etag-weak"),
    pytest.param(
        {"last_modified": {URL: "Mon, 07 Dec 2026 10:00:00 GMT"}},
        {"Last-Modified": "Tue, 08 Dec 2026 10:00:00 GMT"},
        id="last-modified-differs",
    ),
    pytest.param(
        {"last_modified": {URL: "Mon, 07 Dec 2026 10:00:00 GMT"}},
        {},
        id="last-modified-absent",
    ),
]


# traces: AC-10.1.15
@pytest.mark.parametrize(("first", "reply"), CHANGED)
def test_a_206_from_a_server_that_ignores_if_range_on_a_changed_file_is_not_spliced(
    share: Path,  # noqa: F811
    first: dict[str, Any],
    reply: dict[str, str],
) -> None:
    seed = FakeTransport({URL: BODY}, truncate_to=3000, **first)
    dl = downloader(seed, share)
    with pytest.raises(FetchError, match="received 3000 bytes"):
        dl.download(URL, "pubmed", NAME)  # no md5: only the validator ties the bytes
    # the remote changed; the server ignores If-Range but honours Range
    liar = IgnoresIfRange({URL: OTHER_BODY}, reply_headers=reply)
    dl = downloader(liar, share)
    path = dl.download(URL, "pubmed", NAME)
    # restarted from 0, never BODY[:3000] + a tail
    assert path.read_bytes() == OTHER_BODY
    assert liar.requests[0][1].get("Range") == "bytes=3000-"
    assert liar.requests[-1][1] == {}  # the restart is a plain request
    assert [p.name for p in path.parent.iterdir()] == [NAME]


# traces: AC-10.1.15
def test_a_206_with_the_stored_strong_etag_still_resumes(share: Path) -> None:  # noqa: F811
    seed = FakeTransport({URL: BODY}, truncate_to=3000, etags={URL: '"v1"'})
    dl = downloader(seed, share)
    with pytest.raises(FetchError, match="received 3000 bytes"):
        dl.download(URL, "pubmed", NAME)
    server = IgnoresIfRange({URL: BODY}, reply_headers={"ETag": '"v1"'})
    path = downloader(server, share).download(URL, "pubmed", NAME)
    assert path.read_bytes() == BODY
    assert len(server.requests) == 1  # one ranged request, no restart


# traces: AC-10.1.15
def test_a_206_matching_the_stored_last_modified_resumes(share: Path) -> None:  # noqa: F811
    lm = "Mon, 07 Dec 2026 10:00:00 GMT"
    seed = FakeTransport({URL: BODY}, truncate_to=3000, last_modified={URL: lm})
    with pytest.raises(FetchError, match="received 3000 bytes"):
        downloader(seed, share).download(URL, "pubmed", NAME)
    server = IgnoresIfRange({URL: BODY}, reply_headers={"Last-Modified": lm})
    path = downloader(server, share).download(URL, "pubmed", NAME)
    assert path.read_bytes() == BODY
    assert len(server.requests) == 1


class Scripted(FakeTransport):
    """Answers every request with one fixed response."""

    def __init__(self, status: int, body: bytes, headers: dict[str, str]) -> None:
        super().__init__({})
        self._reply = (status, body, headers)

    def get(self, url: str, headers: Mapping[str, str]) -> FakeResponse:
        self.requests.append((url, dict(headers)))
        status, body, hdrs = self._reply
        return FakeResponse(status, body, hdrs)


def with_part(share: Path, size: int = 5) -> None:  # noqa: F811
    folder = share / "pubmed"
    folder.mkdir()
    (folder / f"{NAME}.part").write_bytes(BODY[:size])


# traces: AC-10.1.15
@pytest.mark.parametrize(
    ("content_range", "length"),
    [
        ("bytes 5-7/10", "3"),  # short sub-range, Content-Length agrees
        ("bytes 5-9/10", "3"),  # Content-Length disagrees with the range
        ("bytes 5-9/8", "5"),  # end beyond the total
        ("bytes 5-4/10", "0"),  # end before start
        ("bytes 5-/10", None),  # malformed
        ("items 5-9/10", "5"),  # wrong unit
        ("bytes */10", None),  # unsatisfied-range form is not a 206 body
        ("", None),  # missing
    ],
)
def test_a_206_with_an_inconsistent_content_range_is_refused(
    share: Path,  # noqa: F811
    content_range: str,
    length: str | None,
) -> None:
    with_part(share)
    headers = {"content-range": content_range}
    if length is not None:
        headers["content-length"] = length
    transport = Scripted(206, b"x" * int(length or 3), headers)
    with pytest.raises(FetchError, match="Content-Range"):
        # md5 given so the part may be resumed; the answer itself is what is refused
        downloader(transport, share).download(URL, "pubmed", NAME, md5=MD5)
    assert (share / "pubmed" / f"{NAME}.part").read_bytes() == BODY[:5]  # not extended


# traces: AC-10.1.15
def test_a_206_with_unknown_total_and_matching_length_is_accepted(
    share: Path,  # noqa: F811
) -> None:
    with_part(share, 4000)
    tail = BODY[4000:]
    transport = Scripted(
        206,
        tail,
        {
            "content-range": f"bytes 4000-{len(BODY) - 1}/*",
            "content-length": str(len(tail)),
        },
    )
    path = downloader(transport, share).download(URL, "pubmed", NAME, md5=MD5)
    assert path.read_bytes() == BODY


# traces: AC-10.1.15
def test_a_206_to_a_request_that_sent_no_range_is_refused(share: Path) -> None:  # noqa: F811
    transport = Scripted(
        206,
        BODY,
        {"content-range": f"bytes 0-{len(BODY) - 1}/{len(BODY)}"}
        | {"content-length": str(len(BODY))},
    )
    with pytest.raises(FetchError, match="no Range"):
        downloader(transport, share).download(URL, "pubmed", NAME, md5=MD5)
    assert transport.requests == [(URL, {})]
    assert not (share / "pubmed" / NAME).exists()
