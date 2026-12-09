"""The opt-in NLM DOCTYPE allowlist of ``xml_safe`` (WU16 owner decision 2026-12-08).

Allowed: a DOCTYPE whose root name AND exact PUBLIC and SYSTEM identifiers are on the fixed
list, with no internal subset. Everything else, and the default API, stays strict."""

from __future__ import annotations

import io
from pathlib import Path
from xml.parsers import expat

import pytest

from kras.sandbox import xml_safe
from kras.sandbox.xml_safe import (
    NLM_DOCTYPES,
    DoctypeId,
    DtdRefused,
    XmlMalformed,
    fromstring,
    iterparse,
    parse,
)

SOURCES = Path(__file__).resolve().parents[2] / "fixtures" / "sources"
PUBMED_DOCTYPE = (
    b'<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2026//EN" '
    b'"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_260101.dtd">'
)


def doc(
    doctype: bytes, body: bytes = b"<PubmedArticleSet><A>x</A></PubmedArticleSet>"
) -> bytes:
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + doctype + b"\n" + body


# --- the fixed list ---------------------------------------------------------------------------


# traces: AC-2.5.1
def test_the_allowlist_is_small_fixed_and_exact() -> None:
    pubmed = {d for d in NLM_DOCTYPES if d.root == "PubmedArticleSet"}
    mesh = {d for d in NLM_DOCTYPES if d.root == "DescriptorRecordSet"}
    assert len(NLM_DOCTYPES) == len(pubmed) + len(mesh) == 9 + 4
    assert (
        DoctypeId(
            "PubmedArticleSet",
            "-//NLM//DTD PubMedArticle, 1st January 2026//EN",
            "https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_260101.dtd",
        )
        in pubmed
    )
    assert all(
        d.public and d.system and d.system.startswith("https://dtd.nlm.nih.gov/")
        for d in pubmed
    )
    assert all(
        d.public is None and d.system and d.system.startswith("https://") for d in mesh
    )
    assert isinstance(NLM_DOCTYPES, frozenset)


# --- accepted ---------------------------------------------------------------------------------


# traces: AC-2.5.1
def test_a_listed_pubmed_doctype_is_accepted_with_the_opt_in() -> None:
    root = fromstring(doc(PUBMED_DOCTYPE), doctypes=NLM_DOCTYPES)
    assert root.tag == "PubmedArticleSet" and root[0].text == "x"


# traces: AC-2.5.1
def test_a_listed_mesh_doctype_with_system_only_is_accepted() -> None:
    mesh = (
        b"<!DOCTYPE DescriptorRecordSet SYSTEM "
        b'"https://www.nlm.nih.gov/databases/dtd/nlmdescriptorrecordset_20260101.dtd">'
    )
    root = fromstring(doc(mesh, b"<DescriptorRecordSet/>"), doctypes=NLM_DOCTYPES)
    assert root.tag == "DescriptorRecordSet"


# traces: AC-2.5.1
@pytest.mark.parametrize(
    "path",
    [
        SOURCES / "pubmed" / "pubmed26n0001.xml",
        SOURCES / "pubmed" / "pubmed26n0003.xml",
        SOURCES / "mesh" / "desc2026.xml",
    ],
    ids=lambda p: p.name,
)
def test_realistic_nlm_fixtures_parse_with_the_opt_in_and_are_refused_by_default(
    path: Path,
) -> None:
    with path.open("rb") as fh:
        assert parse(fh, doctypes=NLM_DOCTYPES).tag in {
            "PubmedArticleSet",
            "DescriptorRecordSet",
        }
    with path.open("rb") as fh, pytest.raises(DtdRefused):
        parse(fh)  # the default API is unchanged


# traces: AC-2.5.1
def test_a_document_without_a_doctype_still_parses_with_the_opt_in() -> None:
    assert fromstring(b"<a/>", doctypes=NLM_DOCTYPES).tag == "a"


# traces: AC-2.5.1
def test_streaming_parse_works_across_tiny_chunks() -> None:
    data = doc(PUBMED_DOCTYPE)
    events = list(iterparse(io.BytesIO(data), chunk_size=7, doctypes=NLM_DOCTYPES))
    assert [e.tag for _, e in events] == ["A", "PubmedArticleSet"]


# --- refused ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "doctype",
    [
        # wrong year in the SYSTEM id only
        b'<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2026//EN" '
        b'"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_260102.dtd">',
        # wrong PUBLIC id only
        b'<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2026//XX" '
        b'"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_260101.dtd">',
        # right ids, wrong root name
        b'<!DOCTYPE Other PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2026//EN" '
        b'"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_260101.dtd">',
        # http instead of https
        b'<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2026//EN" '
        b'"http://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_260101.dtd">',
        # a SYSTEM-only DOCTYPE where the list has PUBLIC and SYSTEM
        b'<!DOCTYPE PubmedArticleSet SYSTEM "https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_260101.dtd">',
        # an unrelated host
        b'<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2026//EN" '
        b'"https://evil.example/pubmed_260101.dtd">',
        # a local file as the DTD
        b'<!DOCTYPE PubmedArticleSet SYSTEM "file:///etc/passwd">',
        # a year not on the list (a new annual DTD needs a reviewed addition)
        b'<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2031//EN" '
        b'"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_310101.dtd">',
        # case differs
        b'<!DOCTYPE PubmedArticleSet PUBLIC "-//nlm//dtd pubmedarticle, 1st january 2026//en" '
        b'"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_260101.dtd">',
    ],
)
def test_any_doctype_not_exactly_on_the_list_is_refused(doctype: bytes) -> None:
    with pytest.raises(DtdRefused, match="not on the allowlist"):
        fromstring(doc(doctype), doctypes=NLM_DOCTYPES)
    with pytest.raises(DtdRefused):
        fromstring(doc(doctype))  # and of course by default


# traces: AC-2.5.1
def test_an_internal_subset_is_refused_even_with_an_allowed_id() -> None:
    allowed_with_subset = PUBMED_DOCTYPE[:-1] + b" [ <!ELEMENT A (#PCDATA)> ]>"
    with pytest.raises(DtdRefused, match="internal subset"):
        fromstring(doc(allowed_with_subset), doctypes=NLM_DOCTYPES)


# traces: AC-2.5.1
@pytest.mark.parametrize(
    "subset",
    [
        b'<!ENTITY e "boom">',
        b'<!ENTITY % p SYSTEM "file:///etc/passwd">',
        b'<!ENTITY x SYSTEM "file:///etc/passwd">',
        b"<!NOTATION n SYSTEM 'x'>",
    ],
)
def test_entity_and_notation_declarations_are_refused(subset: bytes) -> None:
    hostile = PUBMED_DOCTYPE[:-1] + b" [" + subset + b"]>"
    with pytest.raises(DtdRefused):
        fromstring(
            doc(hostile, b"<PubmedArticleSet>&e;</PubmedArticleSet>"),
            doctypes=NLM_DOCTYPES,
        )


# traces: AC-2.5.1
def test_a_second_doctype_is_refused() -> None:
    with pytest.raises(xml_safe.XmlError):  # expat itself rejects it: not well-formed
        fromstring(doc(PUBMED_DOCTYPE + b"\n" + PUBMED_DOCTYPE), doctypes=NLM_DOCTYPES)


# traces: AC-2.5.1
def test_the_dtd_is_never_fetched_and_parameter_entities_stay_off() -> None:
    builder, parser = xml_safe._build_expat(10, doctypes=NLM_DOCTYPES)
    del builder
    calls: list[tuple[object, ...]] = []

    def record(*args: object) -> int:
        calls.append(args)
        return 1

    parser.ExternalEntityRefHandler = record
    parser.Parse(doc(PUBMED_DOCTYPE), True)
    assert calls == []  # expat never asked for the external DTD


# --- named entities: expat would silently drop them under a DOCTYPE ---------------------------


# traces: AC-2.5.1
@pytest.mark.parametrize(
    "body",
    [
        b"<PubmedArticleSet>caf&eacute;</PubmedArticleSet>",
        b'<PubmedArticleSet a="&alpha;"/>',
        b"<PubmedArticleSet>&nbsp;</PubmedArticleSet>",
        b"<PubmedArticleSet><!-- &x; --></PubmedArticleSet>",  # conservative: even in comments
    ],
)
def test_undefined_named_entities_are_an_error_not_silently_dropped(
    body: bytes,
) -> None:
    with pytest.raises(XmlMalformed, match="named entity"):
        fromstring(doc(PUBMED_DOCTYPE, body), doctypes=NLM_DOCTYPES)


# traces: AC-2.5.1
def test_the_silent_drop_is_real_without_the_guard() -> None:
    """Documents WHY the guard exists: bare expat drops the reference and reports no error."""
    parser = expat.ParserCreate()
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.ExternalEntityRefHandler = lambda *a: 0
    out: list[str] = []
    parser.CharacterDataHandler = out.append
    parser.Parse(
        doc(PUBMED_DOCTYPE, b"<PubmedArticleSet>caf&eacute;!</PubmedArticleSet>"), True
    )
    assert "".join(out) == "caf!"


# traces: AC-2.5.1
def test_without_a_doctype_the_default_still_reports_undeclared_entities() -> None:
    with pytest.raises(XmlMalformed):
        fromstring(b"<a>&eacute;</a>")


# traces: AC-2.5.1
def test_predefined_entities_numeric_references_and_utf8_are_accepted() -> None:
    body = "<PubmedArticleSet>&amp; &lt; &gt; &quot; &apos; &#955; &#x3bb; é λ</PubmedArticleSet>".encode()
    root = fromstring(doc(PUBMED_DOCTYPE, body), doctypes=NLM_DOCTYPES)
    assert root.text == "& < > \" ' λ λ é λ"


# traces: AC-2.5.1
def test_an_entity_reference_split_across_chunks_is_still_caught() -> None:
    data = doc(PUBMED_DOCTYPE, b"<PubmedArticleSet>x&ea" + b"cute;y</PubmedArticleSet>")
    for size in (1, 2, 3, 5, 11):
        with pytest.raises(XmlMalformed, match="named entity"):
            list(iterparse(io.BytesIO(data), chunk_size=size, doctypes=NLM_DOCTYPES))


# traces: AC-2.5.1
@pytest.mark.parametrize(
    "data",
    [
        '<?xml version="1.0" encoding="ISO-8859-1"?>\n'.encode("ascii")
        + PUBMED_DOCTYPE
        + b"<a/>",
        b"\xff\xfe<\x00a\x00/\x00>\x00",
    ],
)
def test_only_utf8_is_accepted_in_allowlist_mode(data: bytes) -> None:
    with pytest.raises(XmlMalformed, match="UTF-8"):
        fromstring(data, doctypes=NLM_DOCTYPES)


# traces: AC-2.5.1
def test_the_default_api_refuses_every_hostile_fixture_as_before() -> None:
    fixtures = Path(__file__).resolve().parents[2] / "fixtures" / "sandbox"
    for name in (
        "doctype_public_no_subset.xml",
        "entity_declaration_internal.xml",
        "xxe_file.xml",
        "billion_laughs.xml",
    ):
        with pytest.raises(DtdRefused):
            fromstring((fixtures / name).read_bytes())


# traces: AC-2.5.1
def test_the_hostile_fixtures_stay_refused_under_the_opt_in_too() -> None:
    fixtures = Path(__file__).resolve().parents[2] / "fixtures" / "sandbox"
    for name in (
        "entity_declaration_internal.xml",
        "xxe_file.xml",
        "xxe_parameter_entity.xml",
        "billion_laughs.xml",
        "quadratic_blowup.xml",
    ):
        with pytest.raises(DtdRefused):
            fromstring((fixtures / name).read_bytes(), doctypes=NLM_DOCTYPES)
