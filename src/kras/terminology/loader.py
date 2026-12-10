"""Vocabulary loads: Bronze, sandboxed parsers and assembly (WU17, AC-11.5.1).

Each vocabulary is stored in Bronze through the WU16 connector machinery (bytes exactly as
received at ``bronze/<source>/<sha256>.dat`` with a fetch record, via ``put_if_absent``), parsed
in the sandbox into canonical JSON lines, and assembled into a ``VocabularyLoad`` that
``kras.terminology.service`` stores under a pinned version label.

==============  =====================================  ============================  ===========
vocabulary      file on the raw share                  parser                        version
==============  =====================================  ============================  ===========
``hgnc``        ``hgnc_complete_set_<date>.json[.gz]``  ``parse_hgnc_complete_set``   the date
``ncbi_gene``   ``gene_info_<date>.tsv[.gz]``           ``parse_ncbi_gene_info``      the date
``ncbi_gene``   ``gene_orthologs_<date>.tsv[.gz]``      ``parse_ncbi_orthologs``      the date
``mondo``       ``mondo_<date>.obo[.gz]``               ``parse_mondo_obo``           the date
``mesh``        ``desc<year>.xml`` (WU16 connector)     ``parse_mesh_concepts``       the year
``chembl``      ``chembl_<N>.db`` (WU16 connector)      ``extract_chembl_compounds``  ``ChEMBL_<N>``
``oncotree``    ``oncotree_tumor_types_<date>.json``    ``parse_oncotree_tumor_types``  the date
==============  =====================================  ============================  ===========

``oncotree`` (WU23) is a cross-reference vocabulary (``ONCOTREE:<code>``, entity type
``cancer_type``), loaded from the dated release that ``kras.connectors.oncotree`` downloads. Its
identity is the release date plus the canonical sha256 (nodes sorted by code), because the API
returns nodes in varying order; the version comes from the fetch record only.

The ``<date>`` in a file name is the release date the owner records when placing a file on the
share (HGNC, NCBI and MONDO publish "latest" files without a version in the name). There are no
fetchers here: files come from the raw share (WU16 owns downloading).

Entity IDs: ``HGNC:6407``, ``NCBIGene:16653``, ``MONDO:0005233``, ``MESH:D009369`` and the
ChEMBL ID itself (``CHEMBL4535757``). Parser output is untrusted-input derived, so every line is
validated again in ``build_load``.

Everything here is standard library plus ``kras`` modules the sandbox image already carries;
nothing imports ``psycopg``.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any
from xml.etree.ElementTree import Element

from kras.config.canonical import canonical_bytes
from kras.connectors.bronze import (
    SCHEMA_VERSION,
    IntegrityError,
    ParserQuarantined,
    SourceConnector,
    SourceFile,
    _raw_path,
    meta_key,
    read_fetch_records,
)
from kras.connectors.bronze import bronze_key as bronze_object_key
from kras.connectors.chembl import ChemblConnector
from kras.connectors.mesh import MeshConnector
from kras.connectors.oncotree_canonical import (
    TUMOR_TYPES_CAP,
    canonical_sha256,
    parse_nodes,
)
from kras.runner import Item, ObjectStore, Stage
from kras.sandbox import xml_safe
from kras.sandbox.limits import ParserInput
from kras.terminology.model import (
    EXACT,
    ConceptRecord,
    Synonym,
    VersionConflict,
    VocabularyLoad,
    Xref,
    clean_text,
    make_concept,
)

log = logging.getLogger(__name__)

HUMAN = 9606
# Non-human species whose NCBI Gene records are loaded (design: other species link to HGNC):
# fruit fly, zebrafish, mouse, rat. Human genes come from HGNC. Widening this is a code change
# with a version bump of the parse stage, so that a load is reproducible.
NCBI_SPECIES = (7227, 7955, 10090, 10116)
VOCABS = ("hgnc", "ncbi_gene", "mondo", "mesh", "chembl", "oncotree")

_DATE_IN_NAME = r"(?P<date>\d{4}-\d{2}-\d{2})"
_HGNC_SEE = re.compile(r"\bsee (HGNC:\d+)")
_HGNC_ID = re.compile(r"HGNC:\d+")


# -- parsed lines ----------------------------------------------------------------------------


def _concept_line(c: ConceptRecord, tree_numbers: Sequence[str] = ()) -> bytes:
    return canonical_bytes(
        {
            "type": "concept",
            "id": c.concept_id,
            "entity_type": c.entity_type,
            "name": c.preferred_name,
            "species": c.species_taxid,
            "obsolete": c.obsolete,
            "replaced_by": list(c.replaced_by),
            "synonyms": [[s.text, s.scope] for s in c.synonyms],
            "parents": list(c.parents),
            "xrefs": [[x.db, x.id, x.qualifier] for x in c.xrefs],
            "tree_numbers": sorted(set(tree_numbers)),
        }
    )


def _lines(lines: Iterable[bytes]) -> bytes:
    return b"\n".join(lines) + b"\n"


def _summary(concepts: int, **extra: int) -> bytes:
    return canonical_bytes({"type": "summary", "concepts": concepts, **extra})


def _as_list(value: object) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(v, str | int) for v in value):
        return [str(v) for v in value]
    if isinstance(value, int) and not isinstance(value, bool):
        return [str(value)]
    raise ValueError(f"expected a string or a list of strings, got {value!r}")


def _text_lines(fh: Any) -> Iterator[str]:
    """Decoded lines of a binary stream (strict UTF-8: a bad byte quarantines the file)."""
    yield from io.TextIOWrapper(fh, encoding="utf-8", errors="strict", newline="\n")


# -- HGNC --------------------------------------------------------------------------------------


# traces: AC-11.5.1
def parse_hgnc_complete_set(inp: ParserInput) -> bytes:
    """Sandbox parser: HGNC ``hgnc_complete_set.json`` (``response.docs``) to concept lines.

    The approved symbol is the preferred name; the approved name, alias and previous symbols and
    names are exact synonyms of the same gene. An entry whose status is not ``Approved`` is
    obsolete, and ``replaced_by`` is read from a ``see HGNC:<n>`` note in its name (that
    withdrawn-entry layout is assumed, not checked against a real file; see the hand-back).
    """
    with inp.open() as fh:
        doc = json.load(fh)
    docs = doc["response"]["docs"]
    if not isinstance(docs, list):
        raise ValueError("HGNC response.docs is not a list")
    out: list[bytes] = []
    for d in sorted(docs, key=lambda x: str(x["hgnc_id"])):
        hgnc_id = str(d["hgnc_id"])
        if not _HGNC_ID.fullmatch(hgnc_id):
            raise ValueError(f"bad HGNC id {hgnc_id!r}")
        name = str(d.get("name") or "")
        obsolete = d.get("status", "Approved") != "Approved"
        see = _HGNC_SEE.search(name) if obsolete else None
        syn: list[Synonym] = []
        if name and not obsolete:
            syn.append(Synonym(clean_text(name)))
        for field in ("alias_symbol", "alias_name", "prev_symbol", "prev_name"):
            syn.extend(Synonym(t) for t in map(clean_text, _as_list(d.get(field))) if t)
        xrefs: list[Xref] = []
        for field, db in (
            ("entrez_id", "NCBIGene"),
            ("ensembl_gene_id", "Ensembl"),
            ("uniprot_ids", "UniProt"),
            ("omim_id", "OMIM"),
            ("mgd_id", "MGI"),
        ):
            xrefs.extend(Xref(db, v) for v in _as_list(d.get(field)))
        out.append(
            _concept_line(
                make_concept(
                    hgnc_id,
                    "gene",
                    str(d["symbol"]),
                    species_taxid=HUMAN,
                    obsolete=obsolete,
                    replaced_by=[see.group(1)] if see else [],
                    synonyms=syn,
                    xrefs=xrefs,
                )
            )
        )
    out.append(_summary(len(docs)))
    return _lines(out)


# -- NCBI Gene -----------------------------------------------------------------------------------

_GENE_INFO_COLUMNS = 12


def _ncbi_split(value: str) -> list[str]:
    return [] if value in ("", "-") else [v for v in value.split("|") if v]


# traces: AC-11.5.1
def parse_ncbi_gene_info(inp: ParserInput) -> bytes:
    """Sandbox parser: NCBI ``gene_info`` rows of the species in ``NCBI_SPECIES``."""
    out: list[bytes] = []
    with inp.open() as fh:
        for raw in _text_lines(fh):
            line = raw.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            cols = line.split("\t")
            if len(cols) < _GENE_INFO_COLUMNS:
                raise ValueError(f"gene_info row with {len(cols)} columns")
            taxid = int(cols[0])
            if taxid not in NCBI_SPECIES:
                continue
            syn = [Synonym(t) for t in _ncbi_split(cols[4])]
            for text in (cols[8], cols[10], cols[11]):
                if text not in ("", "-"):
                    syn.append(Synonym(text))
            xrefs = []
            for ref in _ncbi_split(cols[5]):
                db, _, ident = ref.partition(":")
                if db and ident:
                    xrefs.append(Xref(db, ident))
            out.append(
                _concept_line(
                    make_concept(
                        f"NCBIGene:{int(cols[1])}",
                        "gene",
                        cols[2],
                        species_taxid=taxid,
                        synonyms=syn,
                        xrefs=xrefs,
                    )
                )
            )
    out.sort()
    out.append(_summary(len(out)))
    return _lines(out)


# traces: AC-11.5.1
def parse_ncbi_orthologs(inp: ParserInput) -> bytes:
    """Sandbox parser: ``gene_orthologs`` pairs of ``NCBI_SPECIES`` genes with a human gene."""
    pairs: set[tuple[str, str]] = set()
    with inp.open() as fh:
        for raw in _text_lines(fh):
            line = raw.rstrip("\n")
            if not line or line.startswith("#"):
                continue
            cols = line.split("\t")
            if len(cols) < 5:  # noqa: PLR2004 (tax, gene, relationship, other tax, other gene)
                raise ValueError(f"gene_orthologs row with {len(cols)} columns")
            if (
                cols[2] == "Ortholog"
                and int(cols[0]) in NCBI_SPECIES
                and int(cols[3]) == HUMAN
            ):
                pairs.add((f"NCBIGene:{int(cols[1])}", f"NCBIGene:{int(cols[4])}"))
    lines = [
        canonical_bytes({"type": "ortholog", "id": a, "human_id": b})
        for a, b in sorted(pairs)
    ]
    lines.append(_summary(0, orthologs=len(pairs)))
    return _lines(lines)


# -- MONDO (OBO) ---------------------------------------------------------------------------------

_OBO_SYNONYM = re.compile(
    r'"(?P<text>(?:[^"\\]|\\.)*)"\s+(?P<scope>EXACT|RELATED|BROAD|NARROW)\b'
)
_OBO_UNESCAPE = re.compile(r"\\(.)")
_OBO_TRAILER = re.compile(r"\s*(?:\{[^}]*\}|!.*)$")
_MONDO_ID = re.compile(r"MONDO:\d+")


_OBO_BRACES = re.compile(r"\{([^}]*)\}")
_OBO_SOURCE = re.compile(r'source="([^"]*)"')


def _obo_xref_qualifier(line: str) -> str:
    """The ``source`` values of an xref's ``{...}`` trailer, sorted and joined with ``|``.

    MONDO writes ``xref: MESH:D1 {source="MONDO:equivalentTo"}``; the qualifier says whether
    the mapping is an exact match. Not verified against a real MONDO release.
    """
    sources = {
        s
        for block in _OBO_BRACES.findall(line.partition("!")[0])
        for s in _OBO_SOURCE.findall(block)
        if s and "|" not in s
    }
    return "|".join(sorted(sources))


def _obo_value(line: str) -> str:
    return _OBO_TRAILER.sub("", line.partition(":")[2].strip()).strip()


def _apply_obo_line(stanza: dict[str, Any], key: str, rest: str, line: str) -> None:
    """Fold one ``key: value`` line of a ``[Term]`` stanza into ``stanza``."""
    if key in ("id", "name"):
        stanza[key] = rest.strip()
    elif key == "is_obsolete":
        stanza["obsolete"] = rest.strip() == "true"
    elif key == "replaced_by":
        stanza["replaced_by"].append(_obo_value(line))
    elif key == "is_a":
        stanza["parents"].append(_obo_value(line))
    elif key == "xref":
        db, _, ident = _obo_value(line).partition(":")
        if db and ident:
            stanza["xrefs"].append(
                Xref(db, ident.split(" ")[0], _obo_xref_qualifier(line))
            )
    elif key == "synonym":
        m = _OBO_SYNONYM.match(rest.strip())
        if m:
            text = clean_text(_OBO_UNESCAPE.sub(r"\1", m["text"]))
            if text:
                stanza["synonyms"].append(Synonym(text, m["scope"].lower()))


# traces: AC-11.5.1
def parse_mondo_obo(inp: ParserInput) -> bytes:
    """Sandbox parser: MONDO ``[Term]`` stanzas to disease concepts.

    ``is_a`` gives the parents; ``synonym:`` scopes map to ours (only EXACT is a same-ID
    equivalent); ``xref:`` values become cross-references; ``is_obsolete`` and ``replaced_by``
    map to ``obsolete`` and ``replaced_by``. Stanzas of other ontologies are skipped.
    """
    out: list[bytes] = []
    header_version = ""
    stanza: dict[str, Any] | None = None

    def flush() -> None:
        nonlocal stanza
        s, stanza = stanza, None
        if s is None or not _MONDO_ID.fullmatch(s["id"]) or not s["name"]:
            return
        out.append(
            _concept_line(
                make_concept(
                    s["id"],
                    "disease",
                    s["name"],
                    obsolete=s["obsolete"],
                    replaced_by=s["replaced_by"],
                    synonyms=s["synonyms"],
                    parents=s["parents"],
                    xrefs=s["xrefs"],
                )
            )
        )

    in_term = False
    with inp.open() as fh:
        for raw in _text_lines(fh):
            line = raw.strip()
            if line.startswith("["):
                flush()
                in_term = line == "[Term]"
                stanza = (
                    {
                        "id": "",
                        "name": "",
                        "obsolete": False,
                        "replaced_by": [],
                        "synonyms": [],
                        "parents": [],
                        "xrefs": [],
                    }
                    if in_term
                    else None
                )
                continue
            key, _, rest = line.partition(":")
            if stanza is None:
                if not in_term and key == "data-version":
                    header_version = rest.strip()
                continue
            _apply_obo_line(stanza, key, rest, line)
    flush()
    out.sort()
    out.insert(0, canonical_bytes({"type": "header", "version": header_version}))
    out.append(_summary(len(out) - 1))
    return _lines(out)


# -- MeSH ----------------------------------------------------------------------------------------


def _text(el: Element | None) -> str:
    return "" if el is None else clean_text("".join(el.itertext()))


# traces: AC-11.5.1
def parse_mesh_concepts(inp: ParserInput) -> bytes:
    """Sandbox parser: MeSH descriptors with their entry terms and tree numbers.

    Terms of the preferred concept are same-ID synonyms (``exact``). Terms of the other
    concepts of a descriptor are narrower or related (``related``), stored but never exported.
    ``kras.connectors.mesh`` (WU16) keeps only UI, name and tree numbers; this parser reads the
    same file for the terminology service.
    """
    out: list[bytes] = []
    root_tag: str | None = None
    with inp.open() as fh:
        for event, el in xml_safe.iterparse(
            fh, ("start", "end"), detach_depth=1, doctypes=xml_safe.NLM_DOCTYPES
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
            syn: list[Synonym] = []
            for concept in el.findall("ConceptList/Concept"):
                scope = EXACT if concept.get("PreferredConceptYN") == "Y" else "related"
                for term in concept.findall("TermList/Term/String"):
                    text = _text(term)
                    if text:
                        syn.append(Synonym(text, scope))
            trees = [_text(t) for t in el.findall("TreeNumberList/TreeNumber")]
            out.append(
                _concept_line(
                    make_concept(
                        f"MESH:{ui}",
                        "mesh_descriptor",
                        _text(el.find("DescriptorName/String")),
                        synonyms=syn,
                    ),
                    trees,
                )
            )
    out.sort()
    out.append(_summary(len(out)))
    return _lines(out)


# -- ChEMBL ----------------------------------------------------------------------------------------


# traces: AC-11.5.1
def extract_chembl_compounds(inp: ParserInput) -> bytes:
    """Sandbox parser: every ChEMBL molecule that has a preferred name or a synonym.

    The ChEMBL ID is the concept ID. All ``molecule_synonyms`` of a molecule (trade names,
    research codes, INN) are exact synonyms: one molecule, one ID. Opened read-only and
    immutable like the WU16 extractor. Full-scale size is not yet exercised (``max_output_bytes``
    and the input limit need raising for the real database).
    """
    if inp.kind != "plain":
        raise ValueError("expected an unpacked ChEMBL SQLite database, not an archive")
    uri = Path(inp.path).resolve().as_uri() + "?mode=ro&immutable=1"
    con = sqlite3.connect(uri, uri=True)
    try:
        con.execute("PRAGMA query_only = ON")
        row = con.execute("SELECT name FROM version").fetchone()
        if row is None:
            raise ValueError("ChEMBL database has no version row")
        names: dict[int, list[str]] = {}
        for molregno, text in con.execute(
            "SELECT molregno, synonyms FROM molecule_synonyms ORDER BY molregno, synonyms"
        ):
            if isinstance(text, str):
                names.setdefault(int(molregno), []).append(text)
        out: list[bytes] = []
        for molregno, chembl_id, pref in con.execute(
            "SELECT molregno, chembl_id, pref_name FROM molecule_dictionary ORDER BY chembl_id"
        ):
            syn = [
                Synonym(t) for t in map(clean_text, names.get(int(molregno), [])) if t
            ]
            label = clean_text(pref) if isinstance(pref, str) else ""
            if not label and not syn:
                continue
            out.append(
                _concept_line(
                    make_concept(
                        str(chembl_id),
                        "compound",
                        label or str(chembl_id),
                        synonyms=syn,
                    )
                )
            )
    finally:
        con.close()
    header = canonical_bytes({"type": "header", "version": str(row[0])})
    return _lines([header, *out, _summary(len(out))])


# -- OncoTree ----------------------------------------------------------------------------------

_ONC_CODE = re.compile(r"[A-Z0-9][A-Z0-9_/-]{0,31}")
_ONC_NCI = re.compile(r"C[0-9]+")
_ONC_UMLS = re.compile(r"C[LN]?[0-9]+")
_ONC_NCIT_PREFIX = "NCIT:"
_HEX64 = re.compile(r"[0-9a-f]{64}")


def _onc_refs(code: str, node: Mapping[str, Any], counts: dict[str, int]) -> list[Xref]:
    """``NCIT:`` and ``UMLS:`` cross-references of a node; malformed values are counted."""
    refs = node.get("externalReferences")
    if refs is None:
        return []
    if not isinstance(refs, dict):
        raise ValueError(f"{code}: externalReferences is not an object")
    out: list[Xref] = []
    for key, db, pattern, counter in (
        ("NCI", "NCIT", _ONC_NCI, "nci_dropped"),
        ("UMLS", "UMLS", _ONC_UMLS, "umls_dropped"),
    ):
        values = refs.get(key)
        if values is None:
            continue
        if not isinstance(values, list):
            counts[counter] += 1
            continue
        for value in values:
            if not isinstance(value, str):
                counts[counter] += 1
                continue
            if key == "NCI":
                text = value.removeprefix(_ONC_NCIT_PREFIX)
            else:
                text = value.strip()
            if pattern.fullmatch(text):
                out.append(Xref(db, text))
            else:
                counts[counter] += 1
    return out


def _onc_retired(
    code: str, node: Mapping[str, Any], field: str, counts: dict[str, int]
) -> set[str]:
    """The accepted code strings of ``history``/``precursors``/``revocations``."""
    raw = node.get(field)
    if raw is None:
        return set()
    if not isinstance(raw, list) or not all(isinstance(v, str) for v in raw):
        raise ValueError(f"{code}: {field} is not a list of strings")
    kept: set[str] = set()
    for value in raw:
        trimmed = value.strip()
        if _ONC_CODE.fullmatch(trimmed):
            kept.add(trimmed)
            if trimmed != value:
                counts["retired_values_trimmed"] += 1
        else:
            counts["retired_values_dropped"] += 1
    return kept


def _onc_live_concept(
    node: Mapping[str, Any], live: set[str], counts: dict[str, int]
) -> ConceptRecord:
    code = node["code"]
    name = node.get("name")
    if not isinstance(name, str) or not clean_text(name):
        raise ValueError(f"{code}: missing or empty name")
    parent = node.get("parent")
    if parent is not None and not isinstance(parent, str):
        raise ValueError(f"{code}: parent is not a string")
    parents: list[str] = []
    if parent is not None:
        if parent in live:
            parents.append(f"ONCOTREE:{parent}")
        else:
            counts["parents_dropped"] += 1
    return make_concept(
        f"ONCOTREE:{code}",
        "cancer_type",
        name,
        parents=parents,
        xrefs=_onc_refs(code, node, counts),
    )


# traces: AC-0.7.3, AC-0.7.4
def parse_oncotree_tumor_types(inp: ParserInput) -> bytes:
    """Sandbox parser: an OncoTree ``tumorTypes`` release to ``ONCOTREE:`` concept lines.

    Live nodes become ``cancer_type`` concepts with NCIt and UMLS cross-references and a parent
    when it is a live node. Codes that live nodes list in ``precursors``, ``history`` or
    ``revocations`` and that are not live become obsolete concepts (replaced, split or revoked).
    Line 1 is the header with the canonical sha256 only: the release date comes from the fetch
    record, never from the input's name (in the container the file is always ``input``).
    """
    if inp.kind != "plain":
        raise ValueError("expected a plain JSON file, not an archive")
    with inp.open() as fh:
        raw = fh.read()
    nodes = sorted(parse_nodes(raw), key=lambda n: str(n["code"]))
    digest = canonical_sha256(raw)
    for node in nodes:
        if not _ONC_CODE.fullmatch(node["code"]):
            raise ValueError(f"malformed OncoTree code {node['code']!r}")
    live = {n["code"] for n in nodes}
    counts = dict.fromkeys(
        (
            "nci_dropped",
            "umls_dropped",
            "parents_dropped",
            "retired_values_dropped",
            "retired_values_trimmed",
            "retired_listed_live",
        ),
        0,
    )
    replacers: defaultdict[str, set[str]] = defaultdict(set)
    revoked: set[str] = set()
    out: list[tuple[str, bytes]] = []
    for node in nodes:
        concept = _onc_live_concept(node, live, counts)
        out.append((concept.concept_id, _concept_line(concept)))
        for field in ("history", "precursors", "revocations"):
            for listed in _onc_retired(node["code"], node, field, counts):
                if listed in live:
                    counts["retired_listed_live"] += 1
                    log.info(
                        "oncotree %s lists live code %s in %s",
                        node["code"],
                        listed,
                        field,
                    )
                elif field == "revocations":
                    revoked.add(listed)
                else:
                    replacers[listed].add(node["code"])
    retired = sorted(set(replacers) | revoked)
    for code in retired:
        out.append(
            (
                f"ONCOTREE:{code}",
                _concept_line(
                    make_concept(
                        f"ONCOTREE:{code}",
                        "cancer_type",
                        code,
                        obsolete=True,
                        replaced_by=[f"ONCOTREE:{r}" for r in sorted(replacers[code])]
                        if code in replacers
                        else [],
                    )
                ),
            )
        )
    out.sort()
    lines = [
        canonical_bytes({"type": "header", "canonical_sha256": digest}),
        *(line for _, line in out),
        _summary(len(out), retired=len(retired), **counts),
    ]
    return _lines(lines)


# -- connectors --------------------------------------------------------------------------------


def _release_date(name: str, pattern: re.Pattern[str], what: str) -> str:
    m = pattern.fullmatch(name)
    if m is None:
        raise ValueError(f"{name!r} is not a {what} file name")
    try:
        return date.fromisoformat(m["date"]).isoformat()
    except ValueError as exc:
        raise ValueError(f"{name!r}: {exc}") from exc


class HgncConnector(SourceConnector):
    """Bronze and parse stages for the HGNC complete set (CC0)."""

    source = "hgnc"
    license_tag = "CC0"
    kinds = frozenset({"complete_set"})
    _NAME = re.compile(rf"hgnc_complete_set_{_DATE_IN_NAME}\.json(?:\.gz)?")

    def identifiers(self, f: SourceFile) -> dict[str, Any]:
        return {
            "version": _release_date(
                f.name,
                self._NAME,
                "HGNC complete set (hgnc_complete_set_YYYY-MM-DD.json)",
            )
        }

    def concepts_stage(self) -> Stage:
        return self.parse_stage(
            "parse-hgnc",
            "kras.terminology.loader:parse_hgnc_complete_set",
            kinds=["complete_set"],
        )


_NCBI_NAMES = {
    "gene_info": re.compile(rf"gene_info_{_DATE_IN_NAME}\.tsv(?:\.gz)?"),
    "gene_orthologs": re.compile(rf"gene_orthologs_{_DATE_IN_NAME}\.tsv(?:\.gz)?"),
}


class NcbiGeneConnector(SourceConnector):
    """Bronze and parse stages for NCBI ``gene_info`` and ``gene_orthologs`` (public domain)."""

    source = "ncbi_gene"
    license_tag = "public"
    kinds = frozenset({"gene_info", "gene_orthologs"})

    def identifiers(self, f: SourceFile) -> dict[str, Any]:
        return {
            "version": _release_date(
                f.name, _NCBI_NAMES[f.kind], f"NCBI {f.kind} (<kind>_YYYY-MM-DD.tsv)"
            )
        }

    def gene_info_stage(self) -> Stage:
        return self.parse_stage(
            "parse-ncbi-gene-info",
            "kras.terminology.loader:parse_ncbi_gene_info",
            kinds=["gene_info"],
        )

    def orthologs_stage(self) -> Stage:
        return self.parse_stage(
            "parse-ncbi-orthologs",
            "kras.terminology.loader:parse_ncbi_orthologs",
            kinds=["gene_orthologs"],
        )


class MondoConnector(SourceConnector):
    """Bronze and parse stages for the MONDO OBO release (CC BY 4.0)."""

    source = "mondo"
    license_tag = "CC-BY"
    kinds = frozenset({"ontology"})
    _NAME = re.compile(rf"mondo_{_DATE_IN_NAME}\.obo(?:\.gz)?")

    def identifiers(self, f: SourceFile) -> dict[str, Any]:
        return {
            "version": _release_date(f.name, self._NAME, "MONDO (mondo_YYYY-MM-DD.obo)")
        }

    def concepts_stage(self) -> Stage:
        return self.parse_stage(
            "parse-mondo",
            "kras.terminology.loader:parse_mondo_obo",
            kinds=["ontology"],
        )


_ONCOTREE_NAME = re.compile(
    r"oncotree_tumor_types_(?P<date>[0-9]{4}-[0-9]{2}-[0-9]{2})\.json"
)
_ONCOTREE_WHAT = "OncoTree tumor types (oncotree_tumor_types_YYYY-MM-DD.json)"
_ONCOTREE_PARSER = "kras.connectors.oncotree_canonical:canonical_digest"


def _retrieved_at(record: Mapping[str, Any]) -> datetime:
    label = f"oncotree/{record.get('sha256')}.{record.get('file_name')}"
    value = record.get("retrieved_at")
    if not isinstance(value, str):
        raise ValueError(f"fetch record {label} has no retrieved_at string")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"fetch record {label}: bad retrieved_at: {exc}") from exc
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError(f"fetch record {label}: retrieved_at has no time zone")
    return moment


# traces: AC-0.7.2
def select_release_record(
    records: Iterable[Mapping[str, Any]], version: str
) -> Mapping[str, Any] | None:
    """The fetch record that stands for OncoTree release ``version``, or ``None``.

    Records of other versions are ignored. The release identity is (version, canonical sha256),
    so several records with equal canonical sha256 (a refetch with reordered bytes) are one
    release: the earliest ``retrieved_at`` wins, then the smaller raw sha256, as "first retrieval
    wins" does in Bronze. Different canonical values under one version raise ``VersionConflict``.
    """
    matching = [
        r for r in records if str(r.get("identifiers", {}).get("version")) == version
    ]
    if not matching:
        return None
    canonical = {str(r["identifiers"].get("canonical_sha256")) for r in matching}
    if len(canonical) != 1:
        raise VersionConflict(
            f"oncotree@{version} has fetch records with different canonical "
            f"sha256 values: {sorted(canonical)}"
        )
    if len(matching) > 1:
        log.info("oncotree@%s: %d equivalent fetch records", version, len(matching))
    return min(matching, key=lambda r: (_retrieved_at(r), str(r["sha256"])))


class OncotreeConnector(SourceConnector):
    """Bronze and parse stages for an OncoTree release (CC BY 4.0, WU23).

    The release is identified by its date (from the file name, host side) and the canonical
    sha256 computed in the sandbox; the raw bytes vary between fetches of one release.
    """

    source = "oncotree"
    license_tag = "CC-BY"
    kinds = frozenset({"tumor_types"})

    def identifiers(self, f: SourceFile) -> dict[str, Any]:
        version = _release_date(f.name, _ONCOTREE_NAME, _ONCOTREE_WHAT)
        return {
            "version": version,
            "api_identifier": "oncotree_" + version.replace("-", "_"),
        }

    def concepts_stage(self) -> Stage:
        return self.parse_stage(
            "parse-oncotree",
            "kras.terminology.loader:parse_oncotree_tumor_types",
            kinds=["tumor_types"],
        )

    # traces: AC-0.7.2
    def _bronze(self, item: Item) -> bytes:
        if self._sandbox is None:
            raise RuntimeError("oncotree: no sandbox configured for parsing")
        f = SourceFile.from_item(item)
        if f.source != self.source or f.kind not in self.kinds:
            raise ValueError(f"{f.item_id} does not belong to connector {self.source}")
        ids = self.identifiers(f)
        version = str(ids["version"])
        if f.size > min(self._max_object_bytes, TUMOR_TYPES_CAP):
            raise ValueError(
                f"{f.name} is {f.size} bytes, over the OncoTree limit of "
                f"{min(self._max_object_bytes, TUMOR_TYPES_CAP)}"
            )
        data = _raw_path(self._raw_dir, f.source, f.name).read_bytes()
        if hashlib.sha256(data).hexdigest() != f.sha256 or len(data) != f.size:
            raise IntegrityError(f"{f.name} no longer matches its recorded checksum")
        digest = self._canonical_digest(f)
        found = select_release_record(
            read_fetch_records(self._store, self.source), version
        )
        if found is not None:
            if found["identifiers"].get("canonical_sha256") != digest:
                raise VersionConflict(
                    f"oncotree@{version} is already in Bronze with other content "
                    f"(canonical sha256 {found['identifiers'].get('canonical_sha256')}, "
                    f"this file {digest})"
                )
            # Same release: write nothing, return the stored record bytes.
            stored = self._store.get(
                meta_key(self.source, str(found["sha256"]), str(found["file_name"]))
            )
            if stored is None:
                raise FileNotFoundError(
                    f"fetch record of oncotree@{version} is missing"
                )
            return stored
        key = bronze_object_key(f.source, f.sha256)
        self._store.put_if_absent(key, data)
        record = {
            "schema_version": SCHEMA_VERSION,
            "source": f.source,
            "file_name": f.name,
            "kind": f.kind,
            "sha256": f.sha256,
            "size_bytes": f.size,
            "md5": f.md5,
            "retrieved_at": self._clock().isoformat(),
            "license_tag": self.license_tag,
            "release": f.release,
            "identifiers": {**ids, "canonical_sha256": digest},
            "storage": "object",
            "bronze_key": key,
            "raw_path": f.raw_path,
        }
        out = canonical_bytes(record)
        self._store.put_if_absent(meta_key(f.source, f.sha256, f.name), out)
        log.info("bronze oncotree: %s stored (canonical %s)", f.name, digest)
        return out

    def _canonical_digest(self, f: SourceFile) -> str:
        assert self._sandbox is not None  # checked by the caller
        path = _raw_path(self._raw_dir, f.source, f.name)
        result = self._sandbox.run(
            _ONCOTREE_PARSER,
            path,
            item_id=f.item_id,
            run_id=self.run_id,
            stage="bronze-oncotree",
        )
        if not result.ok or result.output is None:
            reason = (
                result.quarantine.reason.value if result.quarantine else "no output"
            )
            raise ParserQuarantined(
                f"oncotree:{f.name} quarantined: {reason}; if the download was cut off, "
                f"remove oncotree/{f.name} from the raw share "
                "(operations.raw_download_path) and fetch again"
            )
        if result.input_sha256 != f.sha256:
            raise IntegrityError(f"{f.name} changed between Bronze and hashing")
        try:
            digest = result.output.decode("ascii")
        except UnicodeDecodeError as exc:
            raise IntegrityError("canonical digest is not ASCII") from exc
        if not _HEX64.fullmatch(digest):
            raise IntegrityError("canonical digest is not a sha256 hex string")
        return digest


def mesh_concepts_stage(connector: MeshConnector) -> Stage:
    """The terminology parse stage on the WU16 MeSH connector's Bronze files."""
    return connector.parse_stage(
        "parse-mesh-concepts",
        "kras.terminology.loader:parse_mesh_concepts",
        kinds=["descriptors"],
    )


def chembl_concepts_stage(connector: ChemblConnector) -> Stage:
    """The terminology parse stage on the WU16 ChEMBL connector's unpacked database."""
    return connector.parse_stage(
        "parse-chembl-compounds",
        "kras.terminology.loader:extract_chembl_compounds",
        kinds=["database"],
    )


# -- assembly ----------------------------------------------------------------------------------


def _version_label(source: str, record: Mapping[str, Any]) -> str:
    ids = record["identifiers"]
    if source == "mesh":
        return str(ids["mesh_year"])
    if source == "chembl":
        return f"ChEMBL_{ids['chembl_version']}"
    return str(ids["version"])


def combine_sha256(shas: Iterable[str]) -> str:
    """One checksum for a load made of several files: the file's own for one, else the digest
    of the sorted checksums."""
    ordered = sorted(set(shas))
    if len(ordered) == 1:
        return ordered[0]
    return hashlib.sha256("\n".join(ordered).encode("ascii")).hexdigest()


def _str_list(value: object) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError("expected a list of strings")
    return list(value)


# traces: AC-11.5.1
def build_load(
    vocab: str,
    version: str,
    parsed: Sequence[bytes],
    *,
    source_sha256: str,
    bronze_key: str | None,
) -> VocabularyLoad:
    """Assemble parser output (JSON lines, one blob per file) into a ``VocabularyLoad``.

    Re-validates every line, derives MeSH parents from tree numbers, drops parents that are not
    in the load, and refuses duplicate concept IDs.
    """
    if vocab not in VOCABS:
        raise ValueError(f"unknown vocabulary {vocab!r}")
    concepts: dict[str, ConceptRecord] = {}
    trees: dict[str, list[str]] = {}
    pairs: set[tuple[str, str]] = set()
    for blob in parsed:
        for raw in blob.splitlines():
            row = json.loads(raw)
            kind = row["type"]
            if kind == "concept":
                rec = make_concept(
                    str(row["id"]),
                    str(row["entity_type"]),
                    str(row["name"]),
                    species_taxid=row["species"],
                    obsolete=bool(row["obsolete"]),
                    replaced_by=_str_list(row["replaced_by"]),
                    synonyms=[Synonym(t, s) for t, s in row["synonyms"]],
                    parents=_str_list(row["parents"]),
                    xrefs=[Xref(str(x[0]), str(x[1]), str(x[2])) for x in row["xrefs"]],
                )
                if rec.concept_id in concepts:
                    raise ValueError(f"duplicate concept id {rec.concept_id}")
                concepts[rec.concept_id] = rec
                trees[rec.concept_id] = _str_list(row["tree_numbers"])
            elif kind == "ortholog":
                pairs.add((str(row["id"]), str(row["human_id"])))
            elif kind not in ("header", "summary"):
                raise ValueError(f"unknown parsed line type {kind!r}")
    by_tree = {t: cid for cid, ts in trees.items() for t in ts}
    final: list[ConceptRecord] = []
    dropped = 0
    for cid in sorted(concepts):
        rec = concepts[cid]
        parents = set(rec.parents)
        for t in trees[cid]:
            parent_tree = t.rpartition(".")[0]
            if parent_tree and parent_tree in by_tree:
                parents.add(by_tree[parent_tree])
        kept = {p for p in parents if p in concepts}
        dropped += len(parents - kept)
        final.append(
            make_concept(
                rec.concept_id,
                rec.entity_type,
                rec.preferred_name,
                species_taxid=rec.species_taxid,
                obsolete=rec.obsolete,
                replaced_by=rec.replaced_by,
                synonyms=rec.synonyms,
                parents=sorted(kept),
                xrefs=rec.xrefs,
            )
        )
    if dropped:
        log.info(
            "%s %s: %d parent links outside the load were dropped",
            vocab,
            version,
            dropped,
        )
    return VocabularyLoad(
        vocab=vocab,
        version=version,
        source_sha256=source_sha256,
        bronze_key=bronze_key,
        concepts=tuple(final),
        orthologs=tuple(sorted(p for p in pairs if p[0] in concepts)),
    )


# traces: AC-0.7.2, AC-0.7.3, AC-11.5.1
def _oncotree_load(store: ObjectStore, items: Sequence[Item]) -> VocabularyLoad:
    """The OncoTree branch of ``load_from_items``.

    The release date comes from the item's file name on the host and from the fetch record
    (never from the parser output); the load's checksum is the canonical sha256, so a refetch
    with reordered bytes is the same load.
    """
    if len(items) != 1:
        raise ValueError(f"oncotree loads take exactly one item, got {len(items)}")
    item = items[0]
    source, _, name = item.item_id.partition(":")
    if source != "oncotree":
        raise ValueError(f"{item.item_id} is not an oncotree item")
    version = _release_date(name, _ONCOTREE_NAME, _ONCOTREE_WHAT)
    records = [
        r for r in read_fetch_records(store, "oncotree") if r["file_name"] == name
    ]
    for r in records:
        if str(r["identifiers"].get("version")) != version:
            raise ValueError(
                f"fetch record of {name} has version "
                f"{r['identifiers'].get('version')!r}, expected {version}"
            )
    rec = select_release_record(records, version)
    if rec is None:
        raise ValueError(f"{item.item_id} has no fetch record in the oncotree Bronze")
    header = json.loads(item.data.split(b"\n", 1)[0])
    sha = header.get("canonical_sha256") if header.get("type") == "header" else None
    if not isinstance(sha, str) or not _HEX64.fullmatch(sha):
        raise ValueError("oncotree parser output has no valid header line")
    recorded = rec["identifiers"].get("canonical_sha256")
    if sha != recorded:
        raise VersionConflict(
            f"oncotree@{version}: parsed canonical sha256 {sha} differs from the "
            f"fetch record's {recorded}"
        )
    return build_load(
        "oncotree",
        _version_label("oncotree", rec),
        [item.data],
        source_sha256=sha,
        bronze_key=str(rec["bronze_key"]),
    )


# traces: AC-11.5.1
def load_from_items(
    store: ObjectStore, vocab: str, items: Sequence[Item]
) -> VocabularyLoad:
    """Build a load from the output items of a vocabulary's parse stage(s).

    Each item is ``<source>:<file name>``; the fetch record in Bronze gives its checksum,
    Bronze key and version. All items must belong to one version of one vocabulary.
    """
    if not items:
        raise ValueError(f"no parsed items for {vocab}")
    if vocab == "oncotree":
        return _oncotree_load(store, items)
    records = {r["file_name"]: r for r in read_fetch_records(store, vocab)}
    versions: set[str] = set()
    shas: list[str] = []
    keys: list[str] = []
    for item in items:
        source, _, name = item.item_id.partition(":")
        if source != vocab or name not in records:
            raise ValueError(
                f"{item.item_id} has no fetch record in the {vocab} Bronze"
            )
        rec = records[name]
        versions.add(_version_label(vocab, rec))
        shas.append(str(rec["sha256"]))
        if rec["bronze_key"]:
            keys.append(str(rec["bronze_key"]))
    if len(versions) != 1:
        raise ValueError(f"{vocab} items span several versions: {sorted(versions)}")
    return build_load(
        vocab,
        versions.pop(),
        [i.data for i in items],
        source_sha256=combine_sha256(shas),
        bronze_key=sorted(keys)[0] if len(keys) == 1 else None,
    )
