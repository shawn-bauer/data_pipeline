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

Note for WU16 (PubMed and MeSH files): real PubMed baseline and update files begin with a
``<!DOCTYPE PubmedArticleSet PUBLIC "..." "https://dtd.nlm.nih.gov/...">`` line, so they are
refused today, deliberately. Do not relax this module's default. If the owner approves, the
connector should add an explicit, tested allowance that accepts exactly one known public
DOCTYPE (root name plus the exact PUBLIC and SYSTEM identifiers on a fixed list), with no
internal subset (no ``[``), never fetches the DTD, and still refuses every entity declaration.
Because undeclared entity references stay errors, files that rely on DTD-defined entities
would need an explicit decision too. Until then, strip nothing and parse nothing with a DOCTYPE.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Protocol
from xml.etree.ElementTree import Element
from xml.parsers import expat

DEFAULT_CHUNK_SIZE = 64 * 1024
DEFAULT_MAX_DEPTH = 512
DEFAULT_MAX_TEXT_BYTES = 16 * 1024 * 1024  # PubMed abstracts are ~KB; this is generous
EVENTS = ("start", "end")
CODE_REFUSED = "XML_DTD_REFUSED"
CODE_MALFORMED = "PARSER_ERROR"

Event = tuple[str, Element]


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
) -> tuple[_TreeBuilder, expat.XMLParserType]:
    """An expat parser wired to a tree builder with every DTD feature refused."""
    builder = _TreeBuilder(max_depth, max_text_bytes, detach_depth)
    parser = expat.ParserCreate(namespace_separator="}")
    parser.buffer_text = True
    parser.ordered_attributes = False
    parser.StartElementHandler = builder.start
    parser.EndElementHandler = builder.end
    parser.CharacterDataHandler = builder.data
    parser.StartDoctypeDeclHandler = _refuse_doctype
    parser.EntityDeclHandler = _refuse_entity_decl
    parser.NotationDeclHandler = _refuse_notation_decl
    parser.ExternalEntityRefHandler = _refuse_external_entity
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.UseForeignDTD(False)
    return builder, parser


def _feed(parser: expat.XMLParserType, data: bytes | str, final: bool) -> None:
    try:
        parser.Parse(data, final)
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
) -> Iterator[Event]:
    """Parse a binary stream incrementally, yielding ``(event, element)`` pairs.

    A DOCTYPE anywhere raises ``DtdRefused`` before the rest of the stream is read.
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
    builder, parser = _build_expat(max_depth, max_text_bytes, detach_depth)

    def drain() -> Iterator[Event]:
        queued, builder.events = builder.events, []
        for event in queued:
            if event[0] in wanted:
                yield event

    while True:
        chunk = source.read(chunk_size)
        if not isinstance(chunk, bytes | bytearray | memoryview):
            raise TypeError("source must be a binary stream (read() must return bytes)")
        if not chunk:
            _feed(parser, b"", True)
            yield from drain()
            return
        _feed(parser, bytes(chunk), False)
        yield from drain()


# traces: AC-2.5.1
def parse(
    source: ByteSource,
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_text_bytes: int = DEFAULT_MAX_TEXT_BYTES,
) -> Element:
    """Parse a whole binary stream and return the root element."""
    root: Element | None = None
    for _event, elem in iterparse(
        source,
        ("start",),
        chunk_size=chunk_size,
        max_depth=max_depth,
        max_text_bytes=max_text_bytes,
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
) -> Element:
    """Parse a document held in memory (``str`` is encoded as UTF-8) and return its root."""
    builder, parser = _build_expat(max_depth, max_text_bytes)
    _feed(parser, data, False)
    _feed(parser, b"", True)
    if builder.root is None:
        raise XmlMalformed("no root element")
    return builder.root


__all__ = [
    "CODE_MALFORMED",
    "CODE_REFUSED",
    "DEFAULT_MAX_TEXT_BYTES",
    "ByteSource",
    "DtdRefused",
    "ExternalEntityRefused",
    "XmlError",
    "XmlMalformed",
    "XmlRefused",
    "fromstring",
    "iterparse",
    "parse",
]
