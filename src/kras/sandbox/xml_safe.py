"""Safe XML parsing: no DTD, no entity declarations, no external references (AC-2.5.1).

Source documents are untrusted. This module wraps the standard library's expat parser (no
third-party dependency) with handlers that raise as soon as a ``<!DOCTYPE`` is seen,
wherever it appears, so internal entities (billion laughs, quadratic blow-up), external
entities (XXE) and external DTDs never get a chance to be processed. External parameter
entity parsing is switched off as well, and the entity and external-reference handlers
refuse too, as a second line of defence if the DOCTYPE handler is ever bypassed.

API (elements are ``xml.etree.ElementTree.Element``, tags use the ``{uri}local`` form):

* ``iterparse(stream, events)``: incremental, ``("start", elem)`` / ``("end", elem)`` events,
  reads the stream in chunks.
* ``parse(stream)`` / ``fromstring(data)``: whole document, returns the root element.

Large streams (PubMed baseline files are hundreds of MB and millions of records) must not be
built into one tree. ``elem.clear()`` alone is NOT enough: it empties a record but the empty
element stays in its parent, so the root still grows by one node per record. Two supported
ways to keep memory bounded:

* ``iterparse(..., detach_depth=1)``: a completed record (an element at that depth, root is
  depth 0) is removed from its parent as it ends, before you see it. The root never grows;
  you receive each record complete and own it.
* the root pattern: take the root from the first ``"start"`` event and call ``root.clear()``
  after handling each record::

      events = iterparse(fh, ("start", "end"))
      _, root = next(events)
      for event, elem in events:
          if event == "end" and elem.tag == "PubmedArticle":
              handle(elem)
              root.clear()

Either way, memory is bounded by one input chunk's worth of records plus one record.

``max_text_bytes`` (default 16 MiB) caps one text node (text or tail, counted in UTF-8
bytes) and one attribute value. Text is checked as it arrives, so a gigantic text node is
refused early; an attribute value is checked when its start tag completes (expat holds a tag
whole), so the container memory limit remains the backstop for that one case.

Errors (all ``XmlError``, a ``ValueError``), each with a machine-readable ``code`` that the
sandbox maps to a quarantine reason:

* ``XmlRefused`` (``DtdRefused``, ``ExternalEntityRefused``): code ``XML_DTD_REFUSED``.
* ``XmlMalformed``: not well-formed, undeclared entity reference, nesting too deep, a text
  node or attribute value over ``max_text_bytes``; code ``PARSER_ERROR``.

Opt-in for NLM files (WU16, owner decision 2026-12-08, "PubMed/MeSH public DOCTYPE"). Real
PubMed baseline and update files and the MeSH descriptor file begin with a ``<!DOCTYPE ...>``
line that names an NLM DTD. The default stays strict: every DOCTYPE is refused. A caller that
reads those files passes ``doctypes=NLM_DOCTYPES`` (or its own ``DoctypeId`` set) to
``iterparse`` / ``parse`` / ``fromstring``. A DOCTYPE is then accepted only when ALL hold:

* its root name and its exact PUBLIC and SYSTEM identifiers (``None`` where the file has none)
  are one of the allowed ``DoctypeId`` entries (no pattern matching, no normalisation);
* it has no internal subset (no ``[`` ... ``]``), so it cannot declare anything itself.

Everything else is unchanged: the DTD is never fetched (parameter-entity parsing stays NEVER,
the external-entity handler refuses), every entity or notation declaration is refused, and
a second DOCTYPE is refused (the allowlist is consulted once per document).

One expat behaviour needs a guard. In a document that has a DOCTYPE with an external DTD,
expat does not treat an undeclared named entity reference (``&alpha;``) as an error, because
the unread DTD might have declared it: it silently DROPS the reference (text and attribute
values lose characters). Without a DOCTYPE the same input is an error. In allowlist mode this
module therefore (a) scans the raw bytes for any named entity reference other than the five
predefined ones and raises ``XmlMalformed`` (a conservative text scan, so it also trips on
such text inside comments or CDATA, which fails loudly rather than corrupting silently),
(b) installs a default handler that raises if expat reports a skipped entity, and (c) accepts
only UTF-8 (a UTF-16 BOM or an ``encoding=`` other than UTF-8 is refused), so the scan in (a)
sees ASCII as written. PubMed and MeSH files are UTF-8 and use numeric character references
and the five predefined entities, so none of this triggers on them (see the WU16 notes in
``kras.connectors.pubmed``).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterator, Sequence
from typing import NamedTuple, Protocol
from xml.etree.ElementTree import Element
from xml.parsers import expat

DEFAULT_CHUNK_SIZE = 64 * 1024
DEFAULT_MAX_DEPTH = 512
DEFAULT_MAX_TEXT_BYTES = 16 * 1024 * 1024  # PubMed abstracts are ~KB; this is generous
EVENTS = ("start", "end")
CODE_REFUSED = "XML_DTD_REFUSED"
CODE_MALFORMED = "PARSER_ERROR"

Event = tuple[str, Element]
_DoctypeHandler = Callable[[str, str | None, str | None, int], None]


class DoctypeId(NamedTuple):
    """A DOCTYPE as expat reports it: root element name and the exact external identifiers
    (``None`` when the DOCTYPE has no PUBLIC or no SYSTEM identifier)."""

    root: str
    public: str | None
    system: str | None


def _pubmed_doctypes() -> frozenset[DoctypeId]:
    # PubMed annotates every annual DTD revision with its own date (pubmed_YY0101.dtd).
    # A new year needs one reviewed line here: an unknown id is refused, not guessed.
    return frozenset(
        DoctypeId(
            "PubmedArticleSet",
            f"-//NLM//DTD PubMedArticle, 1st January {year}//EN",
            f"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_{year % 100:02d}0101.dtd",
        )
        for year in range(2019, 2028)
    )


def _mesh_doctypes() -> frozenset[DoctypeId]:
    # MeSH descriptor files use a SYSTEM-only DOCTYPE with a dated DTD name. The owner
    # verified it on 2026-12-09 against the real desc2026.xml: SYSTEM-only
    # https://www.nlm.nih.gov/databases/dtd/nlmdescriptorrecordset_20260101.dtd
    return frozenset(
        DoctypeId(
            "DescriptorRecordSet",
            None,
            f"https://www.nlm.nih.gov/databases/dtd/nlmdescriptorrecordset_{year}0101.dtd",
        )
        for year in range(2024, 2028)
    )


# The fixed allowlist of known NLM DTDs (WU16 owner decision). Kept small on purpose:
# PubMed article sets 2019-2027 and MeSH descriptor sets 2024-2027, nothing else.
NLM_DOCTYPES: frozenset[DoctypeId] = _pubmed_doctypes() | _mesh_doctypes()

# Any reference name, not only ASCII ones: XML names may hold non-ASCII characters (the bytes
# are UTF-8 here), and expat drops an undeclared reference in an attribute value silently.
# "&#...;" numeric references are not named references and stay allowed.
_NAME_BYTES = rb"[^\s&;<>\"'#]"
_NAMED_ENTITY = re.compile(rb"&(?!(?:amp|lt|gt|quot|apos);)" + _NAME_BYTES + rb"+;")
# A reference that may continue in the next chunk: "&" alone (the chunk ended right after it)
# or "&" and the name so far.
_PARTIAL_REF = re.compile(rb"&" + _NAME_BYTES + rb"*$")
# UTF-16 and UTF-32 starts, with or without a BOM (an XML document never starts with a NUL).
_NON_UTF8_STARTS = (b"\xff\xfe", b"\xfe\xff", b"\x00\x00", b"\x00<", b"<\x00")
_HEAD_BYTES = 4  # the encoding is judged on the first four bytes (XML Appendix F)
_MAX_REF_NAME = 256


class ByteSource(Protocol):
    """Anything with a binary ``read(size)``: files, ``io.BytesIO``, the sandbox streams."""

    def read(self, size: int, /) -> bytes: ...


class XmlError(ValueError):
    """Base of every error this module raises. ``code`` is the quarantine reason name."""

    code: str = CODE_MALFORMED


class XmlRefused(XmlError):
    """The document uses a construct that is refused outright (DTD, entities)."""

    code = CODE_REFUSED


class DtdRefused(XmlRefused):
    """A DOCTYPE declaration, entity declaration or notation declaration was found."""


class ExternalEntityRefused(XmlRefused):
    """An external entity or external DTD reference was found."""


class XmlMalformed(XmlError):
    """Not well-formed XML (includes undeclared entity references and excessive nesting)."""

    code = CODE_MALFORMED


class _TreeBuilder:
    """Builds ElementTree elements from expat callbacks and queues start/end events."""

    def __init__(
        self,
        max_depth: int,
        max_text_bytes: int = DEFAULT_MAX_TEXT_BYTES,
        detach_depth: int | None = None,
    ) -> None:
        if max_text_bytes < 1:
            raise ValueError("max_text_bytes must be positive")
        if detach_depth is not None and detach_depth < 1:
            raise ValueError("detach_depth must be at least 1 (the root is depth 0)")
        self.max_depth = max_depth
        self.max_text_bytes = max_text_bytes
        self.detach_depth = detach_depth
        self.events: list[Event] = []
        self.root: Element | None = None
        self._stack: list[Element] = []
        self._text: list[str] = []
        self._text_bytes = 0
        self._last: Element | None = None  # last closed child of the open element
        self.guard: _EntityGuard | None = None  # set in allowlist mode only

    @staticmethod
    def _name(name: str) -> str:
        # namespace_separator="}" gives "uri}local"; ElementTree wants "{uri}local".
        return "{" + name if "}" in name else name

    def _flush_text(self) -> None:
        if not self._text:
            return
        data = "".join(self._text)
        self._text.clear()
        self._text_bytes = 0
        if not self._stack:
            return  # whitespace outside the root element
        if self._last is not None:
            self._last.tail = data
        else:
            self._stack[-1].text = data

    def start(self, name: str, attrs: dict[str, str]) -> None:
        self._flush_text()
        if len(self._stack) >= self.max_depth:
            raise XmlMalformed(f"element nesting deeper than {self.max_depth}")
        for value in attrs.values():
            if len(value) > self.max_text_bytes // 4 and (
                len(value.encode("utf-8")) > self.max_text_bytes
            ):
                raise XmlMalformed(
                    f"attribute value over max_text_bytes={self.max_text_bytes}"
                )
        elem = Element(self._name(name), {self._name(k): v for k, v in attrs.items()})
        if self._stack:
            self._stack[-1].append(elem)
        elif self.root is None:
            self.root = elem
        self._stack.append(elem)
        self._last = None
        self.events.append(("start", elem))

    def end(self, _name: str) -> None:
        self._flush_text()
        elem = self._stack.pop()
        self._last = elem
        depth = len(self._stack)  # elem's depth: the root is 0 and is never detached
        if self.detach_depth == depth:
            parent = self._stack[-1]
            # elem is normally its parent's last child (O(1)); a consumer that cleared the
            # parent mid-record (clear() on a "start" event) leaves nothing, or something
            # else, there: never delete a child that is not elem.
            if parent and parent[-1] is elem:
                del parent[-1]
        self.events.append(("end", elem))

    def data(self, text: str) -> None:
        # Text arrives in pieces (expat buffers up to its buffer size), so check the running
        # total of the node: a huge text node is refused long before it is all in memory.
        self._text_bytes += len(text) if text.isascii() else len(text.encode("utf-8"))
        if self._text_bytes > self.max_text_bytes:
            raise XmlMalformed(f"text node over max_text_bytes={self.max_text_bytes}")
        self._text.append(text)


def _refuse_doctype(
    name: str, sysid: str | None, pubid: str | None, has_internal_subset: int
) -> None:
    del sysid, pubid, has_internal_subset
    raise DtdRefused(f"DOCTYPE declarations are refused (found DOCTYPE {name!r})")


def _allowlisted_doctype(allowed: frozenset[DoctypeId]) -> _DoctypeHandler:
    """DOCTYPE handler for the opt-in: accept one known NLM DOCTYPE without internal subset."""
    seen = False

    def handler(
        name: str, sysid: str | None, pubid: str | None, has_internal_subset: int
    ) -> None:
        nonlocal seen
        if seen:
            raise DtdRefused("a second DOCTYPE declaration is refused")
        seen = True
        if has_internal_subset:
            raise DtdRefused(
                f"DOCTYPE {name!r} has an internal subset, which is always refused"
            )
        if DoctypeId(name, pubid, sysid) not in allowed:
            raise DtdRefused(
                f"DOCTYPE {name!r} is not on the allowlist of known NLM DTDs "
                f"(public {pubid!r}, system {sysid!r})"
            )

    return handler


class _EntityGuard:
    """Raw-byte guard for allowlist mode: no named entity references, UTF-8 only (see the
    module docstring: expat silently drops them when a DOCTYPE names an external DTD)."""

    def __init__(self) -> None:
        self._tail = b""
        self._first = True

    def check(self, chunk: bytes) -> None:
        """Check one chunk. The first chunk must hold at least ``_HEAD_BYTES`` bytes unless it
        is the whole document (``iterparse`` holds bytes back until then), so the encoding
        check does not depend on the chunk size."""
        if self._first:
            self._first = False
            if chunk.startswith(_NON_UTF8_STARTS):
                raise XmlMalformed(
                    "only UTF-8 is accepted for documents with a DOCTYPE"
                )
        data = self._tail + chunk
        hit = _NAMED_ENTITY.search(data)
        if hit:
            raise XmlMalformed(
                f"named entity reference {hit.group()[:64 * 4].decode('utf-8', 'replace')!r} is not "
                "defined (the DTD is never read; only the five predefined entities and "
                "numeric references are accepted)"
            )
        partial = _PARTIAL_REF.search(data)
        if partial is not None and len(partial.group()) > _MAX_REF_NAME:
            # Cutting it to the last _MAX_REF_NAME bytes would drop its "&", and the rest of
            # the name would never be recognised as a reference. No real name is this long.
            raise XmlMalformed(
                f"entity reference name longer than {_MAX_REF_NAME - 1} bytes"
            )
        self._tail = partial.group() if partial else b""


def _refuse_skipped_entity(data: str) -> None:
    """Default handler (allowlist mode): expat reports a skipped entity as ``&name;``."""
    if len(data) > 2 and data[0] == "&" and data[-1] == ";":  # noqa: PLR2004
        raise XmlMalformed(
            f"named entity reference {data[:64]!r} is not defined (the DTD is never read)"
        )


def _only_utf8(version: str, encoding: str | None, standalone: int) -> None:
    del version, standalone
    if encoding is not None and encoding.lower().replace("_", "-") not in (
        "utf-8",
        "utf8",
    ):
        raise XmlMalformed(
            f"only UTF-8 is accepted for documents with a DOCTYPE, not {encoding!r}"
        )


def _refuse_entity_decl(name: str, *_rest: object) -> None:
    raise DtdRefused(f"entity declarations are refused (found entity {name!r})")


def _refuse_notation_decl(name: str, *_rest: object) -> None:
    raise DtdRefused(f"notation declarations are refused (found notation {name!r})")


def _refuse_external_entity(*_args: object) -> int:
    raise ExternalEntityRefused("external entity references are refused")


def _build_expat(
    max_depth: int,
    max_text_bytes: int = DEFAULT_MAX_TEXT_BYTES,
    detach_depth: int | None = None,
    doctypes: Collection[DoctypeId] | None = None,
) -> tuple[_TreeBuilder, expat.XMLParserType]:
    """An expat parser wired to a tree builder with every DTD feature refused. With
    ``doctypes`` (opt-in) exactly those DOCTYPEs are accepted; see the module docstring."""
    builder = _TreeBuilder(max_depth, max_text_bytes, detach_depth)
    parser = expat.ParserCreate(namespace_separator="}")
    parser.buffer_text = True
    parser.ordered_attributes = False
    parser.StartElementHandler = builder.start
    parser.EndElementHandler = builder.end
    parser.CharacterDataHandler = builder.data
    if doctypes is None:
        parser.StartDoctypeDeclHandler = _refuse_doctype
    else:
        parser.StartDoctypeDeclHandler = _allowlisted_doctype(frozenset(doctypes))
        parser.DefaultHandler = _refuse_skipped_entity
        parser.XmlDeclHandler = _only_utf8
        builder.guard = _EntityGuard()
    parser.EntityDeclHandler = _refuse_entity_decl
    parser.NotationDeclHandler = _refuse_notation_decl
    parser.ExternalEntityRefHandler = _refuse_external_entity
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.UseForeignDTD(False)
    return builder, parser


def _feed(
    parser: expat.XMLParserType,
    data: bytes | str,
    final: bool,
    guard: _EntityGuard | None = None,
) -> None:
    try:
        parser.Parse(data, final)
        # After expat has seen the chunk, so a refused DOCTYPE or declaration is reported as
        # such first; the guard only has to catch what expat lets through.
        if guard is not None:
            guard.check(data.encode("utf-8") if isinstance(data, str) else data)
    except expat.ExpatError as exc:
        raise XmlMalformed(f"not well-formed XML: {exc}") from exc


# traces: AC-2.5.1
def iterparse(
    source: ByteSource,
    events: Sequence[str] = ("end",),
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_text_bytes: int = DEFAULT_MAX_TEXT_BYTES,
    detach_depth: int | None = None,
    doctypes: Collection[DoctypeId] | None = None,
) -> Iterator[Event]:
    """Parse a binary stream incrementally, yielding ``(event, element)`` pairs.

    A DOCTYPE anywhere raises ``DtdRefused`` before the rest of the stream is read, unless the
    caller opted in with ``doctypes`` (exact known NLM DOCTYPEs only, see the module docstring).
    ``events`` is any non-empty subset of ``"start"`` and ``"end"``. At ``"start"`` the element has
    attributes but no text or children yet; at ``"end"`` it is complete (its tail is not).
    ``detach_depth`` (see the module docstring) removes completed elements at that depth from
    their parent, so a huge stream of records does not accumulate under the root.
    """
    wanted = frozenset(events)
    if not wanted or not wanted <= set(EVENTS):
        raise ValueError(
            f"events must be a non-empty subset of {EVENTS}, got {events!r}"
        )
    if chunk_size < 1:
        raise ValueError("chunk_size must be positive")
    builder, parser = _build_expat(max_depth, max_text_bytes, detach_depth, doctypes)

    def drain() -> Iterator[Event]:
        queued, builder.events = builder.events, []
        for event in queued:
            if event[0] in wanted:
                yield event

    # Allowlist mode judges the encoding on the first bytes: hold them back until there are
    # enough (or the stream ends), so a one-byte chunk size cannot slip UTF-16 past the guard.
    held: bytes | None = b"" if builder.guard is not None else None
    while True:
        chunk = source.read(chunk_size)
        if not isinstance(chunk, bytes | bytearray | memoryview):
            raise TypeError("source must be a binary stream (read() must return bytes)")
        if held is not None:
            held += bytes(chunk)
            if chunk and len(held) < _HEAD_BYTES:
                continue
            chunk, held = held, None
        if not chunk:
            _feed(parser, b"", True)
            yield from drain()
            return
        _feed(parser, bytes(chunk), False, builder.guard)
        yield from drain()


# traces: AC-2.5.1
def parse(
    source: ByteSource,
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_text_bytes: int = DEFAULT_MAX_TEXT_BYTES,
    doctypes: Collection[DoctypeId] | None = None,
) -> Element:
    """Parse a whole binary stream and return the root element."""
    root: Element | None = None
    for _event, elem in iterparse(
        source,
        ("start",),
        chunk_size=chunk_size,
        max_depth=max_depth,
        max_text_bytes=max_text_bytes,
        doctypes=doctypes,
    ):
        if root is None:
            root = elem
    if root is None:  # expat reports an empty document itself; this is a safety net
        raise XmlMalformed("no root element")
    return root


# traces: AC-2.5.1
def fromstring(
    data: bytes | str,
    *,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_text_bytes: int = DEFAULT_MAX_TEXT_BYTES,
    doctypes: Collection[DoctypeId] | None = None,
) -> Element:
    """Parse a document held in memory (``str`` is encoded as UTF-8) and return its root."""
    builder, parser = _build_expat(max_depth, max_text_bytes, None, doctypes)
    _feed(parser, data, False, builder.guard)
    _feed(parser, b"", True)
    if builder.root is None:
        raise XmlMalformed("no root element")
    return builder.root


__all__ = [
    "CODE_MALFORMED",
    "CODE_REFUSED",
    "DEFAULT_MAX_TEXT_BYTES",
    "NLM_DOCTYPES",
    "ByteSource",
    "DoctypeId",
    "DtdRefused",
    "ExternalEntityRefused",
    "XmlError",
    "XmlMalformed",
    "XmlRefused",
    "fromstring",
    "iterparse",
    "parse",
]
