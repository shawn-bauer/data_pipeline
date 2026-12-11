"""Corpus selection, discovery Paths 1 to 3 (WU18; AC-10.1.5 to AC-10.1.9, AC-10.1.14).

The selected set is the union of three discovery paths over parsed source data (design,
Corpus selection). Everything here is a pure function of its inputs: no network, no clock, no
randomness, so the same inputs select the same records in the same order.

* **Path 1, PubTator** (``scan_pubtator``): KRAS annotated in any species (the NCBI Gene IDs of
  human KRAS and of every ortholog the terminology service rolls up to ``HGNC:6407``) or a
  ``kras_mechanism`` compound named in a chemical annotation, **and** a cancer concept (a MeSH
  descriptor of the Neoplasms tree, by ID).
* **Path 2, title, abstract and MeSH** (``Path2Matcher``): on the local PubMed records.
  (a) a KRAS term of the versioned term list in the title or abstract (path ``title_abstract``)
  or a KRAS supplementary concept among the MeSH terms (path ``mesh``); and (b) a cancer MeSH
  heading or a cancer term in the text. A short variant form (``G12C``) never counts alone, and
  the family-level RAS descriptors never count on their own (they also cover HRAS and NRAS), so
  a record with only those is not selected. A record with a family-level RAS descriptor **and**
  a KRAS text term is credited to both ``title_abstract`` and ``mesh`` (owner decision
  2026-12-10). Text is compared after the dash characters U+2010 to U+2013 and U+2212 are
  replaced by ``-`` (``citation_readings``), so "K", U+2011, "Ras" matches ``K-Ras``. A text
  with a soft hyphen U+00AD is read twice, with it removed and with it replaced by ``-``; the
  KRAS, variant, compound and cancer evidence of the two readings is pooled (QA L-b).
* **Path 3, ChEMBL** (``parse_chembl_extract``): the source documents of the KRAS-target
  bioactivities of the pinned release, matched to PubMed records by PMID or DOI. The extract
  lists the compounds behind each document (``document_compound`` rows), and a document selects
  a paper only through a compound flagged ``kras_mechanism`` (``run_paths``).

Only records that exist in the live PubMed set (deletions applied) can be selected, because the
title and abstract are the minimum that is imported (AC-10.1.13). Annotations or documents of
PMIDs that PubMed does not have are counted, not selected. OncoTree is never used here
(AC-0.7.8): selection reads the term list, MeSH, PubTator and ChEMBL only.

Compounds: only entries flagged ``kras_mechanism`` select papers, in every path (AC-10.1.7).
``SelectionParams`` checks that the term list was built from exactly the flagged entries of the
pilot list, so a compound without the flag cannot slip in through the term list.
``reconcile_pilot_compounds`` proposes additions and removals against the ChEMBL extract for the
owner to review; it returns a report and never writes configuration.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, TextIO

from kras.config.canonical import canonical_bytes
from kras.config.types import LoadedConfig
from kras.connectors.pubmed import ParsedFile, ResolvedCitations, iter_rows
from kras.terminology.service import TerminologyReader
from kras.terminology.termlist import (
    KRAS_GENE_IDS,
    PilotCompound,
    TermList,
    TermListError,
)

# selection-rules-6: rules-5 (masking in shared coordinates, the empty-term refusal) plus
# family-RAS-only records leaving the control pool
RULES_VERSION = "selection-rules-6"

PATH_PUBTATOR = "pubtator"
PATH_TITLE_ABSTRACT = "title_abstract"
PATH_MESH = "mesh"
PATH_CHEMBL = "chembl"
ALL_PATHS = (PATH_PUBTATOR, PATH_TITLE_ABSTRACT, PATH_MESH, PATH_CHEMBL)
PATH2_PATHS = frozenset({PATH_TITLE_ABSTRACT, PATH_MESH})

# Cancer words for the title/abstract condition (b). Versioned with the rules: changing the
# tuple changes ``SelectionParams.digest`` and so every manifest's parameter digest.
DEFAULT_CANCER_TERMS = (
    "cancer",
    "cancers",
    "carcinoma",
    "carcinomas",
    "adenocarcinoma",
    "adenocarcinomas",
    "tumor",
    "tumors",
    "tumour",
    "tumours",
    "neoplasm",
    "neoplasms",
    "neoplasia",
    "malignancy",
    "malignancies",
    "leukemia",
    "leukemias",
    "leukaemia",
    "lymphoma",
    "lymphomas",
    "melanoma",
    "melanomas",
    "sarcoma",
    "sarcomas",
    "glioma",
    "gliomas",
    "myeloma",
    "myelomas",
    "oncology",
)

# One- to three-word phrases that contain a cancer term but are not cancer evidence. A cancer
# match inside one of them does not count (``Path2Matcher``); the phrases are matched
# separator-insensitively and without case, longest first. DRAFT for owner review; versioned
# with the rules and recorded in the parameters, so any change changes the digest. When in
# doubt a phrase is left out, because masking costs recall.
NON_CANCER_PHRASES = (
    # the cytokine TNF, whatever the spelling or number
    "tumor necrosis factor",
    "tumor necrosis factors",
    "tumour necrosis factor",
    "tumour necrosis factors",
    # the expansion of the gene names KRAS and HRAS, not a sarcoma
    "Kirsten rat sarcoma",
    "Harvey rat sarcoma",
)

MAX_PUBTATOR_LINE = 1_000_000
MIN_PUBTATOR_COLUMNS = 3  # PMID, type, concept ID
MENTIONS_COLUMN = 3
MIN_EXTRACT_ROWS = 2  # release and summary
_DOI_PREFIXES = (
    "https://doi.org/",
    "http://doi.org/",
    "https://dx.doi.org/",
    "doi:",
)
_SPLIT = re.compile(r"[;|]")
_MESH_PREFIX = "MESH:"


class SelectionError(ValueError):
    """The selection inputs are inconsistent (fail closed, never a guess)."""


# --------------------------------------------------------------------------------------------
# MeSH sets and parameters
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class MeshSets:
    """The MeSH IDs the paths use.

    ``cancer_descriptors``: descriptors of the Neoplasms tree (derive them with
    ``cancer_descriptors_from_mesh``). ``kras_supplementary``: supplementary concepts that are
    KRAS (count on their own). ``family_ras_descriptors``: the family-level RAS protein and RAS
    gene descriptors (never count alone). The two RAS sets are confirmed against the current
    MeSH release in Phase 0 and passed in; they have no defaults here on purpose.
    """

    cancer_descriptors: frozenset[str]
    kras_supplementary: frozenset[str]
    family_ras_descriptors: frozenset[str]


def mesh_rows(data: bytes) -> Iterator[dict[str, Any]]:
    """Descriptor rows of the MeSH parse output; a missing summary is an error."""
    rows = [json.loads(line) for line in data.splitlines() if line.strip()]
    if not rows or rows[-1].get("type") != "summary":
        raise SelectionError("MeSH parse output has no summary row (truncated?)")
    body = rows[:-1]
    if rows[-1]["descriptors"] != len(body):
        raise SelectionError("MeSH parse output does not match its summary")
    yield from body


# traces: AC-10.1.8
def cancer_descriptors_from_mesh(data: bytes) -> frozenset[str]:
    """Descriptor UIs with a tree number in the Neoplasms tree (``C04`` or ``C04.…``)."""
    return frozenset(
        row["ui"]
        for row in mesh_rows(data)
        if any(t == "C04" or t.startswith("C04.") for t in row["tree_numbers"])
    )


@dataclass(frozen=True)
class SelectionParams:
    """The versioned parameters of the selection query (AC-10.1.1, AC-10.1.5)."""

    date_window_start_year: int
    pilot_compounds: tuple[PilotCompound, ...]
    mesh: MeshSets
    cancer_terms: tuple[str, ...] = DEFAULT_CANCER_TERMS
    non_cancer_phrases: tuple[str, ...] = NON_CANCER_PHRASES

    def flagged_compounds(self) -> tuple[str, ...]:
        """ChEMBL IDs of the pilot compounds flagged ``kras_mechanism`` (the only ones that
        select papers)."""
        return tuple(
            sorted(c.chembl_id for c in self.pilot_compounds if c.kras_mechanism)
        )

    def record(self) -> dict[str, Any]:
        """JSON-ready, order-independent description (goes into the manifest header)."""
        return {
            "rules_version": RULES_VERSION,
            "date_window_start_year": self.date_window_start_year,
            "pilot_compounds": [
                {"chembl_id": c.chembl_id, "kras_mechanism": c.kras_mechanism}
                for c in sorted(self.pilot_compounds, key=lambda c: c.chembl_id)
            ],
            "cancer_terms": sorted(self.cancer_terms),
            "non_cancer_phrases": sorted(self.non_cancer_phrases),
            "mesh_cancer_descriptors": sorted(self.mesh.cancer_descriptors),
            "mesh_kras_supplementary": sorted(self.mesh.kras_supplementary),
            "mesh_family_ras_descriptors": sorted(self.mesh.family_ras_descriptors),
        }

    @property
    def digest(self) -> str:
        return hashlib.sha256(canonical_bytes(self.record())).hexdigest()


# traces: AC-10.1.5
def params_from_config(
    cfg: LoadedConfig,
    mesh: MeshSets,
    *,
    pilot_compounds: Sequence[PilotCompound] | None = None,
    cancer_terms: Sequence[str] = DEFAULT_CANCER_TERMS,
    non_cancer_phrases: Sequence[str] = NON_CANCER_PHRASES,
) -> SelectionParams:
    """Parameters from ``selection.*`` of the configuration. ``pilot_compounds`` overrides the
    configured list (tests pass it; ``selection.pilot_compounds`` stays empty until the owner
    has reviewed the ChEMBL reconciliation)."""
    if pilot_compounds is None:
        # the entry's ``name`` is for people; the ChEMBL ID is what selection uses
        pilot_compounds = [
            PilotCompound(str(p["chembl_id"]), bool(p["kras_mechanism"]))
            for p in cfg.get("selection.pilot_compounds")
        ]
    return SelectionParams(
        date_window_start_year=int(cfg.get("selection.date_window_start_year")),
        pilot_compounds=tuple(pilot_compounds),
        mesh=mesh,
        cancer_terms=tuple(cancer_terms),
        non_cancer_phrases=tuple(non_cancer_phrases),
    )


def check_term_list(params: SelectionParams, term_list: TermList) -> None:
    """Raise unless the compounds of the term list are exactly the flagged pilot compounds
    (AC-10.1.7: a compound without the flag never selects a paper)."""
    in_list = {r.entity_id for r in term_list.rows if r.kind == "compound"}
    flagged = set(params.flagged_compounds())
    if in_list != flagged:
        raise SelectionError(
            "the term list does not match the pilot compounds flagged kras_mechanism: "
            f"unexpected {sorted(in_list - flagged)}, missing {sorted(flagged - in_list)}"
        )


# --------------------------------------------------------------------------------------------
# Text matching
# --------------------------------------------------------------------------------------------


# Pieces of a term: a run of letters, a run of digits, a run of spaces and hyphens, or one
# other character.
_PIECE = re.compile(r"[^\W\d_]+|\d+|[\s-]+|.", re.DOTALL)
_SEPARATOR = re.compile(r"[\s-]+")
_GAP = r"[\s-]+"  # one or more spaces, line breaks or hyphens
_GAP_OR_NONE = r"[\s-]*"  # the same, or nothing


def _term_pattern(term: str) -> str:
    """The regex of one term, separator-insensitive (owner decision 2026-12-10): where the term
    has a space or hyphen, any run of whitespace and hyphens matches ("AMG 510", "AMG-510",
    "AMG  510"); where a letter meets a digit or a digit meets a letter, the gap may also be
    empty ("AMG510"). Two letters never meet through the gap rule ("K ras" is not "Kras").
    The case rule is the caller's."""
    out: list[str] = []
    previous: str | None = None
    separated = False
    for piece in _PIECE.findall(term):
        if _SEPARATOR.fullmatch(piece):
            separated = True
            continue
        kind = "L" if piece.isalpha() else "D" if piece.isdigit() else "O"
        if previous is not None:
            if {previous, kind} == {"L", "D"}:
                out.append(_GAP_OR_NONE)
            elif separated:
                out.append(_GAP)
        out.append(re.escape(piece))
        previous, separated = kind, False
    return "".join(out)


def _word_regex(terms: Iterable[str], *, ignore_case: bool) -> re.Pattern[str] | None:
    ordered = sorted(set(terms), key=lambda t: (-len(t), t))
    if not ordered:
        return None
    patterns = []
    for t in ordered:
        pattern = _term_pattern(t)
        if not pattern:
            raise SelectionError(
                f"the term {t!r} has nothing to match (only spaces or hyphens, or empty)"
            )
        patterns.append(pattern)
    body = "|".join(patterns)
    return re.compile(rf"(?<!\w)(?:{body})(?!\w)", re.IGNORECASE if ignore_case else 0)


def _canon(form: str) -> str:
    """A form of a term in one spelling, for species lookups: every run of spaces and hyphens
    is one hyphen, and the hyphen between a letter and a digit is dropped."""
    form = _SEPARATOR.sub("-", form)
    return re.sub(r"(?<=[^\W\d_])-(?=\d)|(?<=\d)-(?=[^\W\d_])", "", form)


# U+2010 hyphen, U+2011 non-breaking hyphen, U+2012 figure dash, U+2013 en dash and U+2212
# minus sign read as ``-`` (owner decision 2026-12-10). The soft hyphen U+00AD is handled
# separately, because it can be either invisible ("KR", U+00AD, "AS" is KRAS) or a line-break
# point in a hyphenated word ("KRAS", U+00AD, "mutant" is KRAS-mutant).
_DASHES = {0x2010: "-", 0x2011: "-", 0x2012: "-", 0x2013: "-", 0x2212: "-"}
_SOFT_HYPHEN = chr(0x00AD)


# A reading of the text and, when it is shorter than the source text (the soft hyphens were
# removed), the source position of each of its characters; ``None`` means the same positions.
_Reading = tuple[str, list[int] | None]


def _source_text(row: Mapping[str, Any]) -> str:
    """Title and abstract as one string, with the dash characters above replaced by ``-``
    (soft hyphens kept)."""
    parts = [row["title"]["text"], *(p["text"] for p in row["abstract"]["parts"])]
    return "\n".join(p for p in parts if p).translate(_DASHES)


def _readings(source: str) -> list[_Reading]:
    """One reading when there is no soft hyphen; with one, two: the soft hyphen removed, then
    the soft hyphen replaced by ``-`` (owner decision 2026-12-10, QA L-b)."""
    if _SOFT_HYPHEN not in source:
        return [(source, None)]
    kept = [i for i, c in enumerate(source) if c != _SOFT_HYPHEN]
    joined = "".join(source[i] for i in kept)
    return [(joined, kept), (source.replace(_SOFT_HYPHEN, "-"), None)]


def citation_readings(row: Mapping[str, Any]) -> tuple[str, ...]:
    """The texts Path 2 matches on (see ``_readings``). Offsets into a reading are not
    offsets into the source."""
    return tuple(text for text, _ in _readings(_source_text(row)))


def _source_span(span: tuple[int, int], positions: list[int] | None) -> tuple[int, int]:
    """A match span in a reading, as a span of the source text (a removed soft hyphen inside
    the match is inside the source span)."""
    start, end = span
    if positions is None:
        return span
    return positions[start], positions[end - 1] + 1


def citation_text(row: Mapping[str, Any]) -> str:
    """The first reading of ``citation_readings`` (soft hyphen removed)."""
    return citation_readings(row)[0]


@dataclass(frozen=True, slots=True)
class Path2Result:
    """What Path 2 found in one citation."""

    paths: frozenset[str]  # empty when the record is not selected by Path 2
    species: frozenset[int]
    oncology: bool
    kras_signal: bool  # any KRAS-specific evidence, whether or not it selects
    variant_only: bool  # a variant form with no KRAS or compound term
    family_ras_only: bool  # a family-level RAS descriptor and no KRAS evidence

    @property
    def selected(self) -> bool:
        return bool(self.paths)


class Path2Matcher:
    """Path 2 over parsed PubMed citations, for one term list and one set of parameters."""

    def __init__(self, term_list: TermList, params: SelectionParams) -> None:
        check_term_list(params, term_list)
        self._params = params
        self.term_list_version = term_list.version
        gene = [r for r in term_list.rows if r.kind in ("gene_symbol", "gene_alias")]
        self._gene_re = _word_regex((r.term for r in gene), ignore_case=True)
        self._gene_exact: dict[str, set[int]] = {}
        self._gene_folded: dict[str, set[int]] = {}
        for r in gene:
            species = {r.species} if r.species is not None else set()
            self._gene_exact.setdefault(_canon(r.term), set()).update(species)
            self._gene_folded.setdefault(_canon(r.term).casefold(), set()).update(
                species
            )
        self._compound_re = _word_regex(
            (r.term for r in term_list.rows if r.kind == "compound"), ignore_case=True
        )
        self._variant_re = _word_regex(
            (r.term for r in term_list.rows if r.kind == "variant"), ignore_case=False
        )
        self._cancer_re = _word_regex(params.cancer_terms, ignore_case=True)
        self._masked_re = _word_regex(params.non_cancer_phrases, ignore_case=True)

    def _cancer_in(self, readings: list[_Reading]) -> bool:
        """A cancer term that is not inside a masked non-cancer phrase. Masking is in shared
        (source) coordinates: the phrase spans of every reading are combined, and each
        reading's cancer hits are tested against the combined spans, so a soft hyphen that
        splits a phrase in one reading cannot defeat the mask."""
        if self._cancer_re is None:
            return False
        masked: list[tuple[int, int]] = []
        if self._masked_re is not None:
            for text, positions in readings:
                masked += [
                    _source_span(m.span(), positions)
                    for m in self._masked_re.finditer(text)
                ]
        for text, positions in readings:
            for m in self._cancer_re.finditer(text):
                a, b = _source_span(m.span(), positions)
                if not any(x <= a and b <= y for x, y in masked):
                    return True
        return False

    def _gene_species(self, matches: Iterable[str]) -> set[int]:
        found: set[int] = set()
        for m in matches:
            # An exact-case form names its own species; otherwise any form that folds to it.
            form = _canon(m)
            exact = self._gene_exact.get(form)
            found |= exact or self._gene_folded.get(form.casefold(), set())
        return found

    # traces: AC-10.1.6, AC-10.1.7, AC-10.1.8, AC-10.1.14
    def evaluate(self, row: Mapping[str, Any]) -> Path2Result:
        mesh = self._params.mesh
        genes: list[str] = []
        compounds: list[str] = []
        variants: list[str] = []
        # Pooled evidence: a kind of evidence counts when any reading of the text has it, and
        # the rules below run once on the pooled evidence (one record, so KRAS from one
        # reading and a cancer word from the other combine). A text with no soft hyphen has
        # one reading.
        readings = _readings(_source_text(row))
        for text, _ in readings:
            genes += self._gene_re.findall(text) if self._gene_re else []
            compounds += self._compound_re.findall(text) if self._compound_re else []
            variants += self._variant_re.findall(text) if self._variant_re else []
        cancer_in_text = self._cancer_in(readings)
        descriptors = {d["ui"] for d in row["mesh_descriptors"]}
        suppl = {s["ui"] for s in row["supplementary_concepts"]}
        kras_suppl = bool(suppl & mesh.kras_supplementary)
        text_kras = bool(genes or compounds)
        cancer = bool(descriptors & mesh.cancer_descriptors) or cancer_in_text
        paths: set[str] = set()
        if cancer and text_kras:
            paths.add(PATH_TITLE_ABSTRACT)
            if descriptors & mesh.family_ras_descriptors:
                # family RAS heading plus a KRAS text term: credited to both (owner, 2026-12-10)
                paths.add(PATH_MESH)
        if cancer and kras_suppl:
            paths.add(PATH_MESH)
        signal = text_kras or kras_suppl
        return Path2Result(
            paths=frozenset(paths),
            species=frozenset(self._gene_species(genes)) if paths else frozenset(),
            oncology=cancer,
            kras_signal=signal or bool(variants),
            variant_only=bool(variants) and not signal,
            family_ras_only=bool(descriptors & mesh.family_ras_descriptors)
            and not signal
            and not variants,
        )


# --------------------------------------------------------------------------------------------
# Path 1: PubTator
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PubtatorEvidence:
    """The annotations of one PMID that matter to Path 1 (only PMIDs with KRAS or a flagged
    compound are kept)."""

    kras_species: frozenset[int]
    kras: bool
    compound: bool
    cancer: bool

    @property
    def selected(self) -> bool:
        return self.cancer and (self.kras or self.compound)


def kras_gene_taxa(
    reader: TerminologyReader, gene_ids: Sequence[str] = KRAS_GENE_IDS
) -> dict[str, int | None]:
    """``NCBIGene:<id>`` of KRAS in every species the terminology service rolls up to the
    human gene (human, mouse, rat, ...), with the organism of each."""
    out: dict[str, int | None] = {}
    for gid in gene_ids:
        gene = reader.resolve(gid)
        if gene is None or gene.obsolete:
            raise TermListError(
                f"gene {gid} is not a live concept in the pinned versions"
            )
        for x in gene.xrefs:
            if x.db == "NCBIGene":
                out[f"NCBIGene:{x.id}"] = gene.species_taxid
        for other in gene.orthologs:
            ortholog = reader.get(other)
            if other.startswith("NCBIGene:") and ortholog and not ortholog.obsolete:
                out[other] = ortholog.species_taxid
    return out


def open_pubtator(path: Path) -> Iterator[str]:
    """Lines of a PubTator bulk file (plain or gzip), streamed. A line longer than
    ``MAX_PUBTATOR_LINE`` characters is an error, not truncated."""
    opener = gzip.open if path.suffix == ".gz" else open
    fh: TextIO
    with opener(path, "rt", encoding="utf-8", newline="") as fh:
        for line in fh:
            if len(line) > MAX_PUBTATOR_LINE:
                raise SelectionError(f"{path.name}: a PubTator line is too long")
            yield line


def _concept_ids(raw: str) -> list[str]:
    return [c.strip() for c in re.split(r"[;,]", raw) if c.strip()]


# traces: AC-10.1.6, AC-10.1.7
def scan_pubtator(
    lines: Iterable[str],
    *,
    kras_genes: Mapping[str, int | None],
    cancer_descriptors: frozenset[str],
    params: SelectionParams,
    term_list: TermList,
) -> tuple[dict[int, PubtatorEvidence], int]:
    """Path 1 evidence per PMID, and the number of malformed lines skipped.

    Lines: ``PMID<TAB>type<TAB>concept ID<TAB>mentions<TAB>resource``, grouped by PMID in
    ascending order (as the bulk files are; a PMID that comes back after a larger one is an
    error). Gene concept IDs are NCBI Gene numbers; a disease is a cancer concept when its
    ``MESH:`` ID is a descriptor of the Neoplasms tree; a chemical counts when one of its
    mentions is a name of a ``kras_mechanism`` compound (compared without case).

    The compound names are read from ``term_list`` only after ``check_term_list`` has shown it
    holds exactly the compounds flagged in ``params`` (AC-10.1.7), so no caller can pass a name
    of an unflagged compound; a mismatch raises ``SelectionError``.
    """
    check_term_list(params, term_list)
    names = {r.term.casefold() for r in term_list.rows if r.kind == "compound"}
    out: dict[int, PubtatorEvidence] = {}
    malformed = 0
    current: int | None = None
    last = -1
    species: set[int] = set()
    kras = compound = cancer = False

    def flush() -> None:
        if current is not None and (kras or compound):
            out[current] = PubtatorEvidence(frozenset(species), kras, compound, cancer)

    for raw in lines:
        parts = raw.rstrip("\r\n").split("\t")
        if (
            len(parts) < MIN_PUBTATOR_COLUMNS
            or not parts[0].isascii()
            or not parts[0].isdigit()
        ):
            if raw.strip():
                malformed += 1
            continue
        pmid = int(parts[0])
        if pmid != current:
            if pmid < last:
                raise SelectionError(
                    f"PubTator lines are not grouped by ascending PMID ({pmid} after {last})"
                )
            flush()
            current, last = pmid, pmid
            species, kras, compound, cancer = set(), False, False, False
        kind, ids = parts[1], _concept_ids(parts[2])
        mentions = parts[MENTIONS_COLUMN] if len(parts) > MENTIONS_COLUMN else ""
        if kind == "Gene":
            for gid in ids:
                key = gid if gid.startswith("NCBIGene:") else f"NCBIGene:{gid}"
                if key in kras_genes:
                    kras = True
                    taxon = kras_genes[key]
                    if taxon is not None:
                        species.add(taxon)
        elif kind == "Disease":
            cancer = cancer or any(
                c.startswith(_MESH_PREFIX)
                and c[len(_MESH_PREFIX) :] in cancer_descriptors
                for c in ids
            )
        elif kind == "Chemical":
            compound = compound or any(
                m.strip().casefold() in names for m in _SPLIT.split(mentions)
            )
    flush()
    return out, malformed


# --------------------------------------------------------------------------------------------
# Path 3: ChEMBL
# --------------------------------------------------------------------------------------------


def normalise_doi(doi: str | None) -> str | None:
    """A DOI in one form: no URL or ``doi:`` prefix, lower case, trimmed."""
    if doi is None:
        return None
    text = doi.strip().lower()
    for prefix in _DOI_PREFIXES:
        if text.startswith(prefix):
            text = text[len(prefix) :]
    return text or None


@dataclass(frozen=True)
class ChemblDocument:
    chembl_id: str
    doi: str | None
    pmid: int | None
    year: int | None
    # ChEMBL IDs of the compounds reported on KRAS targets in this document
    compounds: tuple[str, ...] = ()


@dataclass(frozen=True)
class ChemblCompound:
    chembl_id: str
    name: str | None
    max_phase: str | None
    kras_mechanism_rows: int
    kras_activities: int


@dataclass(frozen=True)
class ChemblExtract:
    release: str
    compounds: tuple[ChemblCompound, ...]
    documents: tuple[ChemblDocument, ...]


def parse_chembl_extract(data: bytes) -> ChemblExtract:
    """The output of ``kras.connectors.chembl.extract_chembl_kras``."""
    rows = [json.loads(line) for line in data.splitlines() if line.strip()]
    if (
        len(rows) < MIN_EXTRACT_ROWS
        or rows[0].get("type") != "release"
        or rows[-1].get("type") != "summary"
    ):
        raise SelectionError(
            "ChEMBL extract has no release or summary row (truncated?)"
        )
    body = rows[1:-1]
    compounds = tuple(
        ChemblCompound(
            r["chembl_id"],
            r["name"],
            r["max_phase"],
            len(r["mechanisms"]),
            int(r["kras_activities"]),
        )
        for r in body
        if r["type"] == "compound"
    )
    by_doc: dict[str, list[str]] = {}
    for r in body:
        if r["type"] == "document_compound":
            by_doc.setdefault(r["document"], []).append(r["compound"])
    known = {r["chembl_id"] for r in body if r["type"] == "document"}
    unknown = sorted(set(by_doc) - known)
    if unknown:
        raise SelectionError(
            f"ChEMBL extract links compounds to unknown documents: {unknown[:3]}"
        )
    unlinked = sorted(known - set(by_doc))
    if unlinked:
        raise SelectionError(
            "ChEMBL extract has documents without document_compound rows "
            f"(an extract from before WU18?): {unlinked[:3]}"
        )
    documents = tuple(
        ChemblDocument(
            r["chembl_id"],
            normalise_doi(r["doi"]),
            r["pmid"],
            r["year"],
            tuple(sorted(set(by_doc[r["chembl_id"]]))),
        )
        for r in body
        if r["type"] == "document"
    )
    summary = rows[-1]
    if summary["compounds"] != len(compounds) or summary["documents"] != len(documents):
        raise SelectionError("ChEMBL extract does not match its summary")
    return ChemblExtract(str(rows[0]["version"]), compounds, documents)


@dataclass(frozen=True)
class PilotProposal:
    chembl_id: str
    name: str | None
    max_phase: str | None
    reason: str


@dataclass(frozen=True)
class PilotReconciliation:
    """Proposed changes to the pilot compound list, for the owner to review. Never written to
    configuration by this code."""

    release: str
    additions: tuple[PilotProposal, ...]
    removals: tuple[PilotProposal, ...]
    kept: tuple[str, ...]
    unresolved_seed_names: tuple[str, ...]

    def to_record(self) -> dict[str, Any]:
        def proposals(items: Sequence[PilotProposal]) -> list[dict[str, Any]]:
            return [
                {
                    "chembl_id": p.chembl_id,
                    "name": p.name,
                    "max_phase": p.max_phase,
                    "reason": p.reason,
                }
                for p in items
            ]

        return {
            "release": self.release,
            "additions": proposals(self.additions),
            "removals": proposals(self.removals),
            "kept": list(self.kept),
            "unresolved_seed_names": list(self.unresolved_seed_names),
        }


def _phase_at_least(value: str | None, minimum: Decimal) -> bool:
    try:
        return value is not None and Decimal(value) >= minimum
    except InvalidOperation:
        return False


# traces: AC-10.1.5, AC-10.1.7
def reconcile_pilot_compounds(
    extract: ChemblExtract,
    *,
    current: Sequence[PilotCompound] = (),
    seed_names: Sequence[str] = (),
    min_phase: Decimal = Decimal(1),
) -> PilotReconciliation:
    """Compare the pilot list with ChEMBL: a compound is proposed when ChEMBL records a
    mechanism of action on a KRAS target and its max phase is at least ``min_phase`` (owner
    decision 2026-12-05). Flagged entries that do not meet this are proposed for removal.
    ``seed_names`` (the owner's seed list, by name) that match no proposed or current compound
    are reported, never guessed. Writes nothing."""
    by_id = {c.chembl_id: c for c in extract.compounds}
    qualifies = {
        c.chembl_id: c
        for c in extract.compounds
        if c.kras_mechanism_rows > 0 and _phase_at_least(c.max_phase, min_phase)
    }
    flagged = {c.chembl_id for c in current if c.kras_mechanism}
    additions = tuple(
        PilotProposal(
            cid,
            c.name,
            c.max_phase,
            "KRAS-target mechanism, max phase at least " + str(min_phase),
        )
        for cid, c in sorted(qualifies.items())
        if cid not in flagged
    )
    removals: list[PilotProposal] = []
    for cid in sorted(flagged - set(qualifies)):
        c = by_id.get(cid)
        if c is None:
            reason = "not in the ChEMBL KRAS extract"
        elif c.kras_mechanism_rows == 0:
            reason = "no mechanism of action on a KRAS target"
        else:
            reason = f"max phase {c.max_phase} is below {min_phase}"
        name, phase = (c.name, c.max_phase) if c else (None, None)
        removals.append(PilotProposal(cid, name, phase, reason))
    known = {(c.name or "").casefold() for c in qualifies.values() if c.name} | {
        (by_id[i].name or "").casefold() for i in flagged if i in by_id
    }
    unresolved = tuple(sorted(n for n in seed_names if n.casefold() not in known))
    return PilotReconciliation(
        extract.release,
        additions,
        tuple(removals),
        tuple(sorted(flagged & set(qualifies))),
        unresolved,
    )


# --------------------------------------------------------------------------------------------
# Running the paths
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CitationFile:
    """A parsed PubMed file by reference: its name and number, and a loader that reads its
    parse output. Nothing is loaded until the file is reached."""

    name: str
    number: int
    load: Callable[[], bytes]


def citation_file(parsed: ParsedFile) -> CitationFile:
    """A ``CitationFile`` over a parse output already in memory."""
    data = parsed.data
    return CitationFile(parsed.name, parsed.number, lambda: data)


def live_citations(
    files: Iterable[CitationFile], resolved: ResolvedCitations
) -> Iterator[dict[str, Any]]:
    """Citations of the live version of each PMID (deletions applied), in file-number order.

    One file is loaded at a time, when the previous one is used up, so memory holds a single
    parse output (not the whole baseline)."""
    for ref in sorted(files, key=lambda f: f.number):
        data = ref.load()
        for row in iter_rows(data):
            if row["type"] == "citation" and resolved.live.get(row["pmid"]) == (
                ref.name,
                row["version"],
            ):
                yield row
        del data


@dataclass(slots=True)
class Candidate:
    """A selected PubMed record before duplicates are merged."""

    pmid: int
    doi: str | None
    pmcid: str | None
    year: int
    paths: set[str] = field(default_factory=set)
    species: set[int] = field(default_factory=set)


@dataclass(frozen=True, slots=True)
class PoolMember:
    """A non-KRAS oncology record the control sample may draw from."""

    pmid: int
    doi: str | None
    pmcid: str | None
    year: int


@dataclass(slots=True)
class PathOutcome:
    """What the paths selected, with the parameter digest and term-list version they ran
    under; ``build_manifest`` refuses an outcome whose two do not match the ones it is given."""

    candidates: dict[int, Candidate]
    control_pool: list[PoolMember]
    stats: dict[str, int]
    params_digest: str
    term_list_version: str


# traces: AC-10.1.1, AC-10.1.6, AC-10.1.7, AC-10.1.8, AC-10.1.9, AC-10.1.14
def run_paths(
    citations: Iterable[Mapping[str, Any]],
    *,
    matcher: Path2Matcher,
    params: SelectionParams,
    pubtator: Mapping[int, PubtatorEvidence],
    chembl_documents: Sequence[ChemblDocument],
) -> PathOutcome:
    """Run the three paths over the live citations (one pass) and collect the candidates.

    The year is checked first: a record outside the date window or without a year is counted
    (``excluded_outside_window``, ``excluded_no_year``: every such live record, selected or
    not) and no path is run on it. The control pool gets every in-window oncology record with
    no KRAS or RAS evidence of any kind: none in the text, MeSH or PubTator, not a ChEMBL
    document, and not a record whose only RAS evidence is a family-level RAS descriptor
    (owner decision 2026-12-11; such a record is counted in ``family_ras_only_not_selected``).
    """
    flagged = set(params.flagged_compounds())
    # Path 3 keeps a paper only through a kras_mechanism compound (AC-10.1.7)
    kept_docs = [d for d in chembl_documents if flagged.intersection(d.compounds)]
    chembl_pmids = {d.pmid for d in kept_docs if d.pmid is not None}
    chembl_dois = {d.doi for d in kept_docs if d.doi is not None}
    # ... but any KRAS-target document marks a record as KRAS-related for the control pool
    any_pmids = {d.pmid for d in chembl_documents if d.pmid is not None}
    any_dois = {d.doi for d in chembl_documents if d.doi is not None}
    stats = {
        "citations_scanned": 0,
        "excluded_outside_window": 0,
        "excluded_no_year": 0,
        "variant_only_not_selected": 0,
        "family_ras_only_not_selected": 0,
    }
    candidates: dict[int, Candidate] = {}
    pool: list[PoolMember] = []
    seen_pmids: set[int] = set()
    seen_dois: set[str] = set()
    for row in citations:
        stats["citations_scanned"] += 1
        pmid = int(row["pmid"])
        seen_pmids.add(pmid)
        ids = row["article_ids"]
        doi = normalise_doi(ids.get("doi"))
        pmcid = ids.get("pmc") or None
        if doi:
            seen_dois.add(doi)
        year = row["pub_year"]
        if year is None:
            stats["excluded_no_year"] += 1
            continue
        if year < params.date_window_start_year:
            stats["excluded_outside_window"] += 1
            continue
        p2 = matcher.evaluate(row)
        paths = set(p2.paths)
        species = set(p2.species)
        evidence = pubtator.get(pmid)
        if evidence is not None and evidence.selected:
            paths.add(PATH_PUBTATOR)
            species |= evidence.kras_species
        in_chembl = pmid in chembl_pmids or (doi is not None and doi in chembl_dois)
        if in_chembl:
            paths.add(PATH_CHEMBL)
        if paths:
            candidates[pmid] = Candidate(pmid, doi, pmcid, year, paths, species)
            continue
        if p2.variant_only:
            stats["variant_only_not_selected"] += 1
        if p2.family_ras_only:
            stats["family_ras_only_not_selected"] += 1
        if (
            p2.oncology
            and not p2.kras_signal
            and pmid not in pubtator
            and not p2.family_ras_only
            and pmid not in any_pmids
            and (doi is None or doi not in any_dois)
        ):
            pool.append(PoolMember(pmid, doi, pmcid, year))
    stats["pubtator_selected_not_in_pubmed"] = sum(
        1 for p, e in pubtator.items() if e.selected and p not in seen_pmids
    )
    stats["chembl_documents_not_in_pubmed"] = sum(
        1
        for d in kept_docs
        if (d.pmid is None or d.pmid not in seen_pmids)
        and (d.doi is None or d.doi not in seen_dois)
    )
    stats["chembl_documents_without_flagged_compound"] = len(chembl_documents) - len(
        kept_docs
    )
    stats["control_pool"] = len(pool)
    return PathOutcome(
        candidates,
        pool,
        dict(sorted(stats.items())),
        params.digest,
        matcher.term_list_version,
    )
