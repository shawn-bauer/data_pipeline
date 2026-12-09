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
@pytest.mark.parametrize(
    ("data", "raises"),
    [
        ("&foo;", True),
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
