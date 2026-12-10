"""Boundary tests for ``xml_safe`` allowlist mode and ``ParserInput.tar_members`` (WU16 mutation
run 1, round 4)."""

from __future__ import annotations

import io
import threading
from pathlib import Path

import pytest

from kras.sandbox import xml_safe
from kras.sandbox.limits import DecompressionLimitExceeded, ParserInput, SandboxLimits
from kras.sandbox.xml_safe import NLM_DOCTYPES, XmlMalformed, iterparse
from tests.unit.sandbox.test_nested_archives import make_tar
from tests.unit.sandbox.test_xml_safe_chunks import PUBMED_DOCTYPE, doc

TAR_LIMITS = SandboxLimits(
    max_input_bytes=8 * 1024 * 1024,
    max_decompressed_bytes=64 * 1024,
    max_decompression_ratio=1000,
    ratio_grace_bytes=1024 * 1024,
    max_archive_members=5,
)


# traces: AC-2.5.1
def test_a_300_character_reference_name_split_at_chunk_size_one_is_refused() -> None:
    body = b"<PubmedArticleSet>x&" + b"a" * 300 + b";</PubmedArticleSet>"
    with pytest.raises(XmlMalformed, match="longer than"):
        list(iterparse(io.BytesIO(doc(body)), chunk_size=1, doctypes=NLM_DOCTYPES))


# traces: AC-2.5.1
def test_a_completed_reference_followed_by_long_plain_text_parses_at_chunk_size_one() -> (
    None
):
    body = b"<PubmedArticleSet>a&amp;" + b"x=1" * 100 + b"</PubmedArticleSet>"
    events = list(iterparse(io.BytesIO(doc(body)), chunk_size=1, doctypes=NLM_DOCTYPES))
    assert events


# traces: AC-2.5.1
def test_a_300_byte_non_ascii_reference_name_is_refused_with_a_bounded_message() -> (
    None
):
    name = "é" * 150  # 300 bytes
    body = b"<PubmedArticleSet>x&" + name.encode() + b";y</PubmedArticleSet>"
    with pytest.raises(XmlMalformed) as info:
        list(iterparse(io.BytesIO(doc(body)), chunk_size=4096, doctypes=NLM_DOCTYPES))
    message = str(info.value)
    assert "named entity" in message
    assert "é" in message  # decoded, not mojibake
    assert message.count("é") <= 128  # at most 256 bytes of the name
    assert "�" not in message


# traces: AC-2.5.1
@pytest.mark.parametrize(
    ("name", "message"),
    [
        ("a" * 255, "named entity"),  # the longest name the guard still names
        ("a" * 256, "longer than"),  # one more: over the cap
        ("é" * 127, "named entity"),  # 254 bytes: the cap counts bytes, not characters
        ("é" * 128, "longer than"),  # 256 bytes
    ],
    ids=["ascii-255", "ascii-256", "utf8-254-bytes", "utf8-256-bytes"],
)
def test_the_reference_name_cap_at_chunk_size_one(name: str, message: str) -> None:
    body = b"<PubmedArticleSet>x&" + name.encode() + b";y</PubmedArticleSet>"
    with pytest.raises(XmlMalformed, match=message):
        list(iterparse(io.BytesIO(doc(body)), chunk_size=1, doctypes=NLM_DOCTYPES))


# traces: AC-2.5.1
@pytest.mark.parametrize("chunk_size", [1, 2, 3, 64, 4096])
@pytest.mark.parametrize(
    "body",
    [
        '<PubmedArticleSet a="x&é;y"/>'.encode(),
        "<PubmedArticleSet>x&é;y</PubmedArticleSet>".encode(),
        '<PubmedArticleSet a="&日本;"/>'.encode(),
        "<PubmedArticleSet>&Ünï-1.x;</PubmedArticleSet>".encode(),
    ],
    ids=["attribute", "text", "cjk-attribute", "mixed-name"],
)
def test_a_non_ascii_named_reference_is_refused_not_dropped(
    body: bytes, chunk_size: int
) -> None:
    with pytest.raises(XmlMalformed, match="named entity"):
        list(
            iterparse(
                io.BytesIO(doc(body)), chunk_size=chunk_size, doctypes=NLM_DOCTYPES
            )
        )


# traces: AC-2.5.1
@pytest.mark.parametrize("chunk_size", [1, 3, 4096])
def test_numeric_and_predefined_references_still_parse_next_to_the_wider_guard(
    chunk_size: int,
) -> None:
    body = (
        '<PubmedArticleSet a="&amp;&lt;&gt;&quot;&apos;&#955;&#x3bb;é">'
        "&amp; &#233; &#xE9; é</PubmedArticleSet>"
    ).encode()
    events = list(
        iterparse(io.BytesIO(doc(body)), chunk_size=chunk_size, doctypes=NLM_DOCTYPES)
    )
    root = events[-1][1]
    assert root.get("a") == "&<>\"'λλé"
    assert root.text == "& é é é"


# traces: AC-2.5.1
@pytest.mark.parametrize(
    ("data", "raises"),
    [
        ("&foo;", True),
        ("&a;", True),  # the shortest name
        ("&" + "a" * 70 + ";", True),
        ("&;", False),  # too short to be a reference
        ("&foo", False),  # not closed
        ("foo;", False),  # not opened
        ("text", False),
    ],
)
def test_the_skipped_entity_handler_refuses_only_a_closed_named_reference(
    data: str, raises: bool
) -> None:
    """The handler is private: no input is known that reaches it without the raw-byte guard
    seeing the reference first, so it is pinned directly."""
    handler = xml_safe._refuse_skipped_entity
    if raises:
        with pytest.raises(XmlMalformed, match="named entity"):
            handler(data)
    else:
        handler(data)


# traces: AC-2.5.1
def test_a_truncated_document_in_allowlist_mode_ends_in_xml_malformed_not_a_hang() -> (
    None
):
    outcome: list[BaseException | None] = []

    def run() -> None:
        try:
            list(iterparse(io.BytesIO(b"<a"), doctypes=NLM_DOCTYPES))
            outcome.append(None)
        except BaseException as exc:  # reported to the main thread
            outcome.append(exc)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(timeout=10)
    assert not worker.is_alive(), "iterparse hung on a truncated document"
    assert len(outcome) == 1 and isinstance(outcome[0], XmlMalformed)


# traces: AC-2.5.1
@pytest.mark.parametrize("encoding", ["UTF-8", "utf-8", "UTF_8", "utf8"])
def test_spellings_of_utf8_in_the_xml_declaration_are_accepted(encoding: str) -> None:
    data = (
        f'<?xml version="1.0" encoding="{encoding}"?>\n'.encode()
        + PUBMED_DOCTYPE
        + b"<PubmedArticleSet/>"
    )
    list(iterparse(io.BytesIO(data), doctypes=NLM_DOCTYPES))


# traces: AC-2.5.1
def test_the_encoding_hook_refuses_other_encodings_and_accepts_the_underscore_spelling() -> (
    None
):
    only_utf8 = xml_safe._only_utf8
    only_utf8("1.0", "UTF_8", -1)
    only_utf8("1.0", None, -1)
    with pytest.raises(XmlMalformed, match="only UTF-8"):
        only_utf8("1.0", "ISO-8859-1", -1)


# traces: AC-2.5.3
def test_tar_with_exactly_the_member_limit_is_accepted(tmp_path: Path) -> None:
    path = make_tar(tmp_path / "p.tar.gz", [(f"m{i}", b"x") for i in range(5)])
    with ParserInput(path, TAR_LIMITS) as inp:
        assert [n for n, _s, _f in inp.tar_members()] == [f"m{i}" for i in range(5)]


# traces: AC-2.5.3
def test_tar_with_declared_sizes_exactly_at_the_limit_is_accepted_one_more_is_not(
    tmp_path: Path,
) -> None:
    # The outer stream is charged for the tar's own bytes (tarfile reads 10 KiB at a time), so
    # the limit is one read block; a single member declared at exactly the limit is yielded
    # before any of its data is read, which is what the declared-size check decides.
    limit = 10240
    limits = SandboxLimits(
        max_input_bytes=8 * 1024 * 1024,
        max_decompressed_bytes=limit,
        max_decompression_ratio=1000,
        ratio_grace_bytes=1024 * 1024,
        max_archive_members=5,
    )
    ok = make_tar(tmp_path / "ok.tar", [("a", b"x" * limit)], gzip_it=False)
    with ParserInput(ok, limits) as inp:
        (name, size, _stream) = next(iter(inp.tar_members()))
        assert (name, size) == ("a", limit)
    over = make_tar(tmp_path / "over.tar", [("a", b"x" * (limit + 1))], gzip_it=False)
    with (
        ParserInput(over, limits) as inp,
        pytest.raises(DecompressionLimitExceeded, match="declared uncompressed size"),
    ):
        next(iter(inp.tar_members()))


# traces: AC-2.5.3
def test_tar_member_with_an_empty_name_is_refused(tmp_path: Path) -> None:
    path = make_tar(tmp_path / "p.tar.gz", [("", b"x")])
    with (
        ParserInput(path, TAR_LIMITS) as inp,
        pytest.raises(ValueError, match="unsafe archive member name"),
    ):
        list(inp.tar_members())
