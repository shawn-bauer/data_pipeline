"""MeSH descriptor XML (``desc<YYYY>.xml`` or ``.gz``): Bronze and a minimal parse.

The MeSH year comes from the file name and is recorded as the snapshot's ``mesh_year``
(AC-10.1.15). The sandboxed parser opts in to the NLM DOCTYPE allowlist (the MeSH DOCTYPE
entries there are unverified against a real file, see ``kras.sandbox.xml_safe``) and writes
one JSON line per descriptor: UI, preferred name and tree numbers. That is enough to confirm
that the file parses and to let WU17 (terminology) and WU18 (the MeSH Neoplasms tree for the
cancer filter) start from it; synonyms and concepts are WU17's to read from Bronze.

Do MeSH files rely on DTD-defined entities? Not as far as can be established offline:
MeSH XML is UTF-8, and the descriptor files are known to use only the predefined entities and
numeric character references. As with PubMed, any other named entity makes ``xml_safe``
raise (the file is quarantined), it is never silently dropped. To be confirmed on the first
real file.
"""

from __future__ import annotations

import re
from typing import Any
from xml.etree.ElementTree import Element

from kras.config.canonical import canonical_bytes
from kras.connectors.bronze import SourceConnector, SourceFile
from kras.runner import Stage
from kras.sandbox import xml_safe
from kras.sandbox.limits import ParserInput

SOURCE = "mesh"
FILE_NAME = re.compile(r"desc(?P<year>\d{4})\.(?:xml|gz|xml\.gz)")
PARSER_REF = "kras.connectors.mesh:parse_mesh_descriptors"
PARSE_STAGE = "parse-mesh"


def _text(el: Element | None) -> str:
    return "" if el is None else "".join(el.itertext()).strip()


# traces: AC-10.1.15, AC-2.5.1
def parse_mesh_descriptors(inp: ParserInput) -> bytes:
    """Sandbox parser: MeSH descriptor records to canonical JSON lines plus a summary."""
    lines: list[bytes] = []
    root_tag: str | None = None
    with inp.open() as fh:
        for event, el in xml_safe.iterparse(
            fh,
            ("start", "end"),
            detach_depth=1,
            doctypes=xml_safe.NLM_DOCTYPES,
        ):
            if event == "start":
                if root_tag is None:
                    root_tag = el.tag
                    if root_tag != "DescriptorRecordSet":
                        raise ValueError(f"unexpected root element {root_tag!r}")
                continue
            if el.tag != "DescriptorRecord":
                continue
            ui = _text(el.find("DescriptorUI"))
            if not ui:
                raise ValueError("DescriptorRecord without DescriptorUI")
            lines.append(
                canonical_bytes(
                    {
                        "type": "descriptor",
                        "ui": ui,
                        "name": _text(el.find("DescriptorName/String")),
                        "tree_numbers": sorted(
                            _text(t) for t in el.findall("TreeNumberList/TreeNumber")
                        ),
                    }
                )
            )
    lines.append(
        canonical_bytes(
            {"type": "summary", "root": root_tag, "descriptors": len(lines)}
        )
    )
    return b"\n".join(lines) + b"\n"


class MeshConnector(SourceConnector):
    """Bronze and parse stages for the MeSH descriptor file."""

    source = SOURCE
    license_tag = "public"
    kinds = frozenset({"descriptors"})

    def identifiers(self, f: SourceFile) -> dict[str, Any]:
        m = FILE_NAME.fullmatch(f.name)
        if m is None:
            raise ValueError(
                f"{f.name!r} is not a MeSH descriptor file name (descYYYY.xml)"
            )
        return {"mesh_year": int(m["year"])}

    def parse_descriptors_stage(self) -> Stage:
        return self.parse_stage(PARSE_STAGE, PARSER_REF, kinds=["descriptors"])
