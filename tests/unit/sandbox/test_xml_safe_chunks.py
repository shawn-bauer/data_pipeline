"""The allowlist-mode guard of ``xml_safe`` at tiny chunk sizes (WU16 QA round 1, finding 5):
an over-long partial entity name must not lose its ``&`` at a chunk boundary, and the UTF-16
check must see the first four bytes even when the stream is read one byte at a time."""

from __future__ import annotations

import io

import pytest

from kras.sandbox.xml_safe import NLM_DOCTYPES, XmlMalformed, iterparse

PUBMED_DOCTYPE = (
    b'<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2026//EN" '
    b'"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_260101.dtd">'
)


def doc(body: bytes) -> bytes:
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + PUBMED_DOCTYPE + b"\n" + body


def run(data: bytes, chunk_size: int) -> None:
    list(iterparse(io.BytesIO(data), chunk_size=chunk_size, doctypes=NLM_DOCTYPES))


# traces: AC-2.5.1
@pytest.mark.parametrize("chunk_size", [1, 3, 64, 100])
@pytest.mark.parametrize("name_len", [255, 256, 257, 300, 1000])
@pytest.mark.parametrize("where", ["text", "attribute"])
def test_a_long_named_reference_split_across_chunks_is_refused_not_dropped(
    chunk_size: int, name_len: int, where: str
) -> None:
    """In an attribute value expat drops the reference without telling the default handler, so
    only the raw-byte guard can catch it: it must not lose the ``&`` of a long partial name."""
    name = b"a" * name_len
    body = (
        b"<PubmedArticleSet>x&" + name + b";y</PubmedArticleSet>"
        if where == "text"
        else b'<PubmedArticleSet a="x&' + name + b';y"/>'
    )
    with pytest.raises(XmlMalformed):
        run(doc(body), chunk_size)


# traces: AC-2.5.1
@pytest.mark.parametrize("chunk_size", range(1, 12))
def test_a_short_named_reference_in_an_attribute_is_refused_at_every_chunk_boundary(
    chunk_size: int,
) -> None:
    """A chunk can end right after the ``&`` (nothing of the name seen yet): the guard must
    still carry that ``&`` into the next chunk."""
    body = b'<PubmedArticleSet a="x&eacute;y" b="&alpha;"/>'
    with pytest.raises(XmlMalformed, match="named entity"):
        run(doc(body), chunk_size)


# traces: AC-2.5.1
@pytest.mark.parametrize("chunk_size", [1, 3])
def test_ampersand_and_a_long_name_without_a_semicolon_is_refused_not_ignored(
    chunk_size: int,
) -> None:
    body = b"<PubmedArticleSet>x&" + b"a" * 400 + b" y</PubmedArticleSet>"
    with pytest.raises(XmlMalformed):
        run(doc(body), chunk_size)


# traces: AC-2.5.1
@pytest.mark.parametrize("chunk_size", [1, 3, 7])
def test_the_predefined_and_numeric_references_still_pass_at_tiny_chunk_sizes(
    chunk_size: int,
) -> None:
    body = b"<PubmedArticleSet>&amp; &lt; &#955; &#x3bb; &quot;</PubmedArticleSet>"
    run(doc(body), chunk_size)


# traces: AC-2.5.1
@pytest.mark.parametrize("chunk_size", [1, 2, 3, 4, 5])
@pytest.mark.parametrize(
    "data",
    [
        "<a/>".encode("utf-16"),  # BOM, little endian
        "<a/>".encode("utf-16-be"),  # no BOM: starts \x00<
        "<a/>".encode("utf-16-le"),  # no BOM: starts <\x00
        b"\xfe\xff\x00<\x00a\x00/\x00>",  # BOM, big endian
    ],
    ids=["bom-le", "no-bom-be", "no-bom-le", "bom-be"],
)
def test_utf16_is_refused_at_every_chunk_size(data: bytes, chunk_size: int) -> None:
    with pytest.raises(XmlMalformed, match="UTF-8"):
        run(data, chunk_size)


# traces: AC-2.5.1
@pytest.mark.parametrize("chunk_size", [1, 3])
def test_utf8_documents_with_a_bom_or_without_still_parse_at_tiny_chunk_sizes(
    chunk_size: int,
) -> None:
    run(doc(b"<PubmedArticleSet/>"), chunk_size)
    run(b"\xef\xbb\xbf" + doc(b"<PubmedArticleSet/>"), chunk_size)
