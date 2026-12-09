"""Safe XML parsing: DTDs, entities and external references are refused (AC-2.5.1)."""

from __future__ import annotations

import io
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import cast
from xml.etree.ElementTree import Element

import pytest

from kras.sandbox.xml_safe import (
    DEFAULT_MAX_TEXT_BYTES,
    DtdRefused,
    XmlMalformed,
    XmlRefused,
    _build_expat,
    fromstring,
    iterparse,
    parse,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "sandbox"

REFUSED = [
    "xxe_file.xml",
    "xxe_parameter_entity.xml",
    "billion_laughs.xml",
    "quadratic_blowup.xml",
    "entity_declaration_internal.xml",
    "doctype_public_no_subset.xml",
]


class _Trickle(io.RawIOBase):
    """Binary stream that hands out at most ``n`` bytes per read (chunk-boundary tests)."""

    def __init__(self, data: bytes, n: int) -> None:
        self._buf = io.BytesIO(data)
        self._n = n

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(min(size, self._n) if size >= 0 else self._n)


# traces: AC-2.5.1
@pytest.mark.parametrize("name", REFUSED)
def test_hostile_fixture_is_refused_with_a_clear_error(name: str) -> None:
    data = (FIXTURES / name).read_bytes()
    with pytest.raises(DtdRefused) as err:
        fromstring(data)
    assert err.value.code == "XML_DTD_REFUSED"
    assert "DOCTYPE" in str(err.value) or "DTD" in str(err.value)


# traces: AC-2.5.1
@pytest.mark.parametrize("name", REFUSED)
def test_streaming_parse_refuses_the_same_fixtures(name: str) -> None:
    with (FIXTURES / name).open("rb") as fh, pytest.raises(XmlRefused):
        list(iterparse(fh))


# traces: AC-2.5.1
def test_refusal_does_not_read_the_whole_stream() -> None:
    # The DOCTYPE is refused as soon as it is seen: a huge document after it is never read.
    head = b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY e "x">]><a>'
    src = io.BytesIO(head + b"<b/>" * 1_000_000)
    with pytest.raises(DtdRefused):
        list(iterparse(src, chunk_size=1024))
    assert src.tell() <= 2048


# traces: AC-2.5.1
def test_doctype_is_refused_wherever_it_appears() -> None:
    # After a comment and a processing instruction, with a BOM, and split across chunks.
    cases = [
        b'<?xml version="1.0"?><!-- c --><?pi x?><!DOCTYPE a><a/>',
        b'\xef\xbb\xbf<?xml version="1.0"?><!DOCTYPE a SYSTEM "a.dtd"><a/>',
        "<!DOCTYPE a><a/>".encode("utf-16"),
    ]
    for data in cases:
        with pytest.raises(XmlRefused):
            fromstring(data)
    split = b'<?xml version="1.0"?><!DOC' + b'TYPE a [<!ENTITY e "x">]><a>&e;</a>'
    with pytest.raises(XmlRefused):
        list(iterparse(_Trickle(split, 3)))


# traces: AC-2.5.1
def test_doctype_after_the_root_element_is_not_accepted() -> None:
    with pytest.raises((XmlRefused, XmlMalformed)):
        fromstring(b"<a/><!DOCTYPE a>")


# traces: AC-2.5.1
def test_undeclared_entity_reference_is_an_error_not_an_expansion() -> None:
    with pytest.raises(XmlMalformed):
        fromstring(b"<a>&xxe;</a>")
    with pytest.raises(XmlMalformed):
        fromstring(b"<a>&nbsp;</a>")


# traces: AC-2.5.1
def test_predefined_and_character_references_are_expanded() -> None:
    root = fromstring(b"<a>x &amp; y &lt; &#65;&#x42;</a>")
    assert root.text == "x & y < AB"


# traces: AC-2.5.1
def test_well_formed_document_parses_to_the_expected_tree() -> None:
    root = fromstring((FIXTURES / "article_ok.xml").read_bytes())
    assert root.tag == "PubmedArticleSet"
    pmids = [e.text for e in root.iter("PMID")]
    assert pmids == ["111", "222"]
    title = root.find(".//ArticleTitle")
    assert title is not None
    # mixed content: text, child and tail all survive
    assert title.text == "KRAS G12C & sotorasib "
    child = title[0]
    assert (child.tag, child.text, child.tail) == ("i", "in vitro", None)
    second = root.findall(".//ArticleTitle")[1]
    assert second.attrib == {"link": "x", "{http://www.w3.org/1999/xlink}href": "h"}


# traces: AC-2.5.1
def test_tail_text_and_whitespace_follow_elementtree_semantics() -> None:
    root = fromstring(b"<a>t0<b>in</b>t1<c/>t2</a>")
    assert root.text == "t0"
    assert [(e.tag, e.text, e.tail) for e in root] == [
        ("b", "in", "t1"),
        ("c", None, "t2"),
    ]


# traces: AC-2.5.1
def test_iterparse_yields_start_and_end_events_incrementally() -> None:
    data = b"<r><a>1</a><b>2</b></r>"
    events = [(ev, el.tag) for ev, el in iterparse(_Trickle(data, 2), ("start", "end"))]
    assert events == [
        ("start", "r"),
        ("start", "a"),
        ("end", "a"),
        ("start", "b"),
        ("end", "b"),
        ("end", "r"),
    ]


# traces: AC-2.5.1
def test_iterparse_default_is_end_events_and_elements_are_complete() -> None:
    data = b"<r><a>one<x/>two</a></r>"
    seen: dict[str, str | None] = {}
    for ev, el in iterparse(io.BytesIO(data)):
        assert ev == "end"
        seen[el.tag] = el.text
    assert seen == {"x": None, "a": "one", "r": None}


# traces: AC-2.5.1
def test_iterparse_allows_clearing_processed_elements() -> None:
    n = 2000
    data = b"<r>" + b"<it><v>x</v></it>" * n + b"</r>"
    count = 0
    root_children_seen = 0
    for _, el in iterparse(io.BytesIO(data), chunk_size=512):
        if el.tag == "it":
            count += 1
            el.clear()
        if el.tag == "r":
            root_children_seen = len(el)
    assert count == n
    assert root_children_seen == n  # cleared, but still children of the root


# traces: AC-2.5.1
def test_unknown_event_name_is_rejected() -> None:
    with pytest.raises(ValueError, match="event"):
        list(iterparse(io.BytesIO(b"<a/>"), ("comment",)))


# traces: AC-2.5.1
@pytest.mark.parametrize(
    "data",
    [b"", b"<a>", b"<a></b>", b"<a/><b/>", b"not xml", b"<a b=1/>", b"<\xff/>"],
)
def test_malformed_input_raises_xml_malformed(data: bytes) -> None:
    with pytest.raises(XmlMalformed) as err:
        fromstring(data)
    assert err.value.code == "PARSER_ERROR"


# traces: AC-2.5.1
def test_nesting_depth_is_bounded() -> None:
    deep = b"<a>" * 200 + b"</a>" * 200
    assert fromstring(deep).tag == "a"
    with pytest.raises(XmlMalformed, match="deeper"):
        fromstring(deep, max_depth=100)


# traces: AC-2.5.1
def test_text_input_and_declared_encodings() -> None:
    assert fromstring("<a>café</a>").text == "café"
    latin1 = '<?xml version="1.0" encoding="ISO-8859-1"?><a>café</a>'.encode("latin-1")
    assert fromstring(latin1).text == "café"
    assert fromstring("<a>é</a>".encode("utf-16")).text == "é"


# traces: AC-2.5.1
def test_parse_reads_a_binary_stream_and_rejects_text_streams() -> None:
    assert parse(io.BytesIO(b"<a><b/></a>")).tag == "a"
    with pytest.raises(TypeError):
        parse(io.StringIO("<a/>"))  # type: ignore[arg-type]


# traces: AC-2.5.1
def test_large_document_streams_in_bounded_chunks() -> None:
    n = 50_000
    data = b"<r>" + b"<it>v</it>" * n + b"</r>"
    seen = 0
    for _, el in iterparse(_Trickle(data, 4096)):
        if el.tag == "it":
            seen += 1
            el.clear()
    assert seen == n


def _records(n: int, body: bytes = b"<v>x</v>") -> bytes:
    return b"<r>" + (b"<it>" + body + b"</it>") * n + b"</r>"


class _Alive:
    """Counts record elements that are still referenced somewhere (no gc needed: no cycles)."""

    def __init__(self) -> None:
        self.refs: weakref.WeakSet[Element] = weakref.WeakSet()
        self.peak = 0

    def seen(self, elem: Element) -> None:
        self.refs.add(elem)
        self.peak = max(self.peak, len(self.refs))


# traces: AC-2.5.1
def test_root_clear_pattern_keeps_memory_bounded_over_many_records() -> None:
    # The documented pattern: keep the root from the first start event, handle each
    # completed record, then root.clear() so processed records are not kept by their parent.
    n = 20_000
    alive = _Alive()
    root: Element | None = None
    handled = 0
    widest = 0
    for ev, el in iterparse(io.BytesIO(_records(n)), ("start", "end"), chunk_size=4096):
        if root is None:
            root = el  # first start event is the root
            continue
        if ev == "end" and el.tag == "it":
            handled += 1
            alive.seen(el)
            widest = max(widest, len(root))
            root.clear()
    assert handled == n
    # one 4 KiB chunk holds at most ~4096/22 records; nowhere near n
    assert widest < 400
    assert alive.peak < 400


# traces: AC-2.5.1
def test_detach_depth_drops_completed_records_from_their_parent() -> None:
    n = 20_000
    alive = _Alive()
    root: Element | None = None
    handled = 0
    for ev, el in iterparse(
        io.BytesIO(_records(n)),
        ("start", "end"),
        chunk_size=4096,
        detach_depth=1,
    ):
        if root is None:
            root = el
            continue
        if ev == "end" and el.tag == "it":
            handled += 1
            alive.seen(el)
            assert el.find("v") is not None  # still complete when the consumer sees it
    assert handled == n
    assert root is not None
    assert len(root) == 0  # the root never kept a completed record
    assert alive.peak < 400


# traces: AC-2.5.1
def test_detach_depth_leaves_nested_elements_and_other_depths_intact() -> None:
    seen: dict[str, int] = {}
    for _, el in iterparse(io.BytesIO(_records(3)), detach_depth=1):
        if el.tag == "it":
            seen["children"] = len(el)  # v is not detached from it
    assert seen == {"children": 1}
    with pytest.raises(ValueError, match="detach_depth"):
        list(iterparse(io.BytesIO(b"<a/>"), detach_depth=0))


# traces: AC-2.5.1
@pytest.mark.parametrize("chunk_size", [1, 7, 4096])
def test_detach_keeps_mixed_content_text_on_the_record_tail_never_the_parent_text(
    chunk_size: int,
) -> None:
    doc = b"<r>lead<it>a</it>mid1<it>b</it>mid2<it>c</it>trail</r>"
    root: Element | None = None
    records: list[Element] = []
    for ev, el in iterparse(
        io.BytesIO(doc), ("start", "end"), chunk_size=chunk_size, detach_depth=1
    ):
        if root is None:
            root = el
        elif ev == "end" and el.tag == "it":
            records.append(el)
    assert root is not None
    assert len(root) == 0  # every record detached
    assert root.text == "lead"  # text between records never lands in parent.text
    assert [r.text for r in records] == ["a", "b", "c"]
    assert [r.tail for r in records] == ["mid1", "mid2", "trail"]


# traces: AC-2.5.1
@pytest.mark.parametrize("chunk_size", [1, 5, 4096])
def test_detach_works_for_namespaced_records(chunk_size: int) -> None:
    doc = (
        b'<r xmlns="urn:d" xmlns:p="urn:p"><p:it>a</p:it>t1<p:it>b</p:it>'
        b"<it>c</it></r>"
    )
    root: Element | None = None
    records: list[Element] = []
    for ev, el in iterparse(
        io.BytesIO(doc), ("start", "end"), chunk_size=chunk_size, detach_depth=1
    ):
        if root is None:
            root = el
        elif ev == "end" and el is not root:
            records.append(el)
    assert root is not None
    assert root.tag == "{urn:d}r"
    assert len(root) == 0
    assert [(r.tag, r.text) for r in records] == [
        ("{urn:p}it", "a"),
        ("{urn:p}it", "b"),
        ("{urn:d}it", "c"),
    ]
    assert records[0].tail == "t1"


# traces: AC-2.5.1
def test_detach_survives_a_consumer_that_clears_the_parent_mid_record() -> None:
    # chunk_size=1 delivers each record's start event while the record is still open, so
    # the consumer's root.clear() removes the open record from its parent before it ends.
    doc = _records(3, b"<v>x</v>")
    seen: list[str | None] = []
    root: Element | None = None
    for ev, el in iterparse(
        io.BytesIO(doc), ("start", "end"), chunk_size=1, detach_depth=1
    ):
        if root is None:
            root = el
        elif ev == "start" and el.tag == "it":
            root.clear()
        elif ev == "end" and el.tag == "it":
            v = el.find("v")
            seen.append(None if v is None else v.text)
    assert seen == ["x", "x", "x"]  # no IndexError, every record complete


# traces: AC-2.5.1
def test_detach_never_removes_a_sibling_the_consumer_put_in_the_records_place() -> None:
    doc = b"<r><g><m/><it>a</it><it>b</it></g></r>"
    keep: list[Element] = []
    seen: list[str | None] = []
    group: Element | None = None
    for ev, el in iterparse(
        io.BytesIO(doc), ("start", "end"), chunk_size=1, detach_depth=2
    ):
        if ev == "start" and el.tag == "g":
            group = el
        elif ev == "start" and el.tag == "it":
            assert group is not None
            group.clear()  # drops the open record and the <m/> marker...
            marker = Element("keep")
            group.append(marker)  # ...and leaves a different last child behind
            keep.append(marker)
        elif ev == "end" and el.tag == "it":
            seen.append(el.text)
    assert seen == ["a", "b"]
    assert group is not None
    assert [c.tag for c in group] == ["keep"]  # the consumer's element was not deleted
    assert len(keep) == 2


# traces: AC-2.5.1
def test_without_detach_or_clear_completed_records_stay_attached_to_the_root() -> None:
    # The default is unchanged: parse() and fromstring() return the whole tree.
    root = fromstring(_records(5))
    assert len(root) == 5


# traces: AC-2.5.1
def test_oversized_text_node_is_refused_even_when_split_across_chunks() -> None:
    limit = 1000
    ok = b"<a>" + b"x" * limit + b"</a>"
    assert fromstring(ok, max_text_bytes=limit).text == "x" * limit
    big = b"<a>" + b"x" * (limit + 1) + b"</a>"
    with pytest.raises(XmlMalformed, match="max_text_bytes") as err:
        fromstring(big, max_text_bytes=limit)
    assert err.value.code == "PARSER_ERROR"
    with pytest.raises(XmlMalformed, match="max_text_bytes"):
        list(iterparse(_Trickle(big, 7), max_text_bytes=limit))


# traces: AC-2.5.1
def test_text_limit_counts_utf8_bytes_and_each_node_separately() -> None:
    with pytest.raises(XmlMalformed, match="max_text_bytes"):
        fromstring("<a>" + "é" * 600 + "</a>", max_text_bytes=1000)  # 1200 bytes
    # many small nodes, each under the limit, are fine in total (tails count separately)
    many = b"<a>" + b"<b>" + b"y" * 900 + b"</b>" + b"z" * 900 + b"</a>"
    assert len(fromstring(many, max_text_bytes=1000)) == 1


# traces: AC-2.5.1
def test_oversized_attribute_value_is_refused() -> None:
    limit = 1000
    ok = fromstring(b'<a k="' + b"v" * limit + b'"/>', max_text_bytes=limit)
    assert ok.attrib["k"] == "v" * limit
    with pytest.raises(XmlMalformed, match="max_text_bytes"):
        fromstring(b'<a k="' + b"v" * (limit + 1) + b'"/>', max_text_bytes=limit)


# traces: AC-2.5.1
def test_default_text_limit_is_sensible_and_validated() -> None:
    assert 1024 * 1024 <= DEFAULT_MAX_TEXT_BYTES <= 64 * 1024 * 1024
    with pytest.raises(ValueError, match="max_text_bytes"):
        fromstring(b"<a/>", max_text_bytes=0)
    with pytest.raises(ValueError, match="max_text_bytes"):
        list(iterparse(io.BytesIO(b"<a/>"), max_text_bytes=-1))


# traces: AC-2.5.1
def test_entity_and_external_hooks_refuse_even_if_expat_reached_them() -> None:
    # Defence in depth, so this is the one test that uses the private _build_expat: the
    # handlers are installed on the expat object, and no public input reaches them because
    # the DOCTYPE handler always fires first. A DOCTYPE handler regression would still be
    # stopped by these: that is exactly what is pinned here.
    _, parser = _build_expat(max_depth=10)
    entity = cast(Callable[..., object], parser.EntityDeclHandler)
    external = cast(Callable[..., object], parser.ExternalEntityRefHandler)
    notation = cast(Callable[..., object], parser.NotationDeclHandler)
    with pytest.raises(DtdRefused):
        entity("e", 0, "v", None, None, None, None)
    with pytest.raises(XmlRefused):
        external("ctx", None, "sys", None)
    with pytest.raises(DtdRefused):
        notation("n", None, "sys", None)


# traces: AC-2.5.1
@pytest.mark.parametrize("chunk_size", [1, 3, 7, 4096])
def test_end_of_stream_is_final_so_a_truncated_document_is_malformed(
    chunk_size: int,
) -> None:
    # Mutant X30: if the end of the stream were fed as "not final", a document cut off
    # mid-element would parse silently and yield the records that did arrive.
    truncated = b"<r><it>a</it><it>b"
    with pytest.raises(XmlMalformed) as err:
        list(iterparse(_Trickle(truncated, chunk_size), chunk_size=chunk_size))
    assert err.value.code == "PARSER_ERROR"
    with pytest.raises(XmlMalformed):
        parse(_Trickle(b"<a>", chunk_size), chunk_size=chunk_size)


# traces: AC-2.5.1
def test_truncated_bytesio_streams_are_malformed() -> None:
    with pytest.raises(XmlMalformed):
        list(iterparse(io.BytesIO(b"<r><it>a</it><it>b")))
    with pytest.raises(XmlMalformed):
        parse(io.BytesIO(b"<a>"))


# traces: AC-2.5.1
def test_depth_limit_boundary_accepts_exactly_max_depth_and_refuses_one_more() -> None:
    # Mutant X4
    assert fromstring(b"<a><b><c/></b></a>", max_depth=3).tag == "a"
    with pytest.raises(XmlMalformed, match="deeper than 3"):
        fromstring(b"<a><b><c><d/></c></b></a>", max_depth=3)


# traces: AC-2.5.1
def test_attribute_limit_counts_utf8_bytes_not_characters() -> None:
    # Mutant X6: 300 characters of 4 bytes = 1200 bytes > 1000, though 300 < 1000 characters.
    value = "\U0001f600" * 300
    assert len(value.encode("utf-8")) == 1200
    with pytest.raises(XmlMalformed, match="attribute value"):
        fromstring(f'<a k="{value}"/>'.encode(), max_text_bytes=1000)
    exact = "\U0001f600" * 250  # exactly 1000 bytes: accepted
    root = fromstring(f'<a k="{exact}"/>'.encode(), max_text_bytes=1000)
    assert root.get("k") == exact


# traces: AC-2.5.1
def test_external_dtd_subset_is_never_requested_without_the_doctype_handler() -> None:
    # Mutant X23 (parameter-entity parsing switched on). Private helper justified: no public
    # path reaches this, because the DOCTYPE handler always fires first. With that handler
    # cleared, the external subset must still never be fetched.
    _, parser = _build_expat(max_depth=10)
    parser.StartDoctypeDeclHandler = None
    calls: list[tuple[object, ...]] = []

    def record_call(*args: object) -> int:
        calls.append(args)
        return 1

    parser.ExternalEntityRefHandler = record_call
    parser.Parse(b'<!DOCTYPE a SYSTEM "x.dtd"><a/>', True)
    assert calls == []


# traces: AC-2.5.1
def test_events_must_be_a_non_empty_subset() -> None:
    # Mutant X27
    with pytest.raises(ValueError, match="events"):
        list(iterparse(io.BytesIO(b"<a/>"), ()))


# traces: AC-2.5.1
def test_chunk_size_must_be_positive() -> None:
    # Mutant X28
    with pytest.raises(ValueError, match="chunk_size"):
        list(iterparse(io.BytesIO(b"<a/>"), chunk_size=0))


# traces: AC-2.5.1
def test_text_stream_is_rejected_with_a_message_naming_binary_streams() -> None:
    # Mutant X29
    with pytest.raises(TypeError, match="binary stream"):
        list(iterparse(io.StringIO("<a/>")))  # type: ignore[arg-type]
