"""Synthetic corpus-selection fixtures in the real source formats (WU18).

Everything is made up: PubMed XML (baseline plus an update with a deletion), PubTator
bioconcepts TSV (gzip), the PMC OA file-list CSV (two lists), a ChEMBL-shaped SQLite database
and the MeSH descriptor XML. The files are put on a fake raw share and run through the real
WU16 connectors, Bronze and the in-process sandbox (no Docker, no network); the terminology is
the WU17 synthetic set. ``build_world`` returns what the selection code consumes.

MeSH IDs of the family-level RAS descriptor and the KRAS supplementary concept are synthetic
(``D900001``, ``C900001``): the real ones are confirmed against the MeSH release in Phase 0.
"""

from __future__ import annotations

import gzip
import json
import sqlite3
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from xml.sax.saxutils import escape

from kras.config.types import LoadedConfig
from kras.connectors.bronze import outputs_as_items
from kras.connectors.chembl import ChemblConnector
from kras.connectors.license_gate import LicenseGate
from kras.connectors.mesh import MeshConnector
from kras.connectors.pmc_oa import PmcOaConnector, decision_rows
from kras.connectors.pubmed import (
    ParsedFile,
    PubmedConnector,
    ResolvedCitations,
    parsed_file_from_item,
    resolve_citations,
)
from kras.connectors.pubtator import PubtatorConnector
from kras.connectors.snapshot import SourceSnapshot, collect_snapshot
from kras.runner import InMemoryObjectStore, Item, PipelineRunner, Stage
from kras.selection.manifest import Manifest
from kras.selection.paths import (
    CitationFile,
    MeshSets,
    PathOutcome,
    SelectionParams,
    cancer_descriptors_from_mesh,
    citation_file,
    params_from_config,
)
from kras.selection.run import SelectionInputs, SelectionRun, build_selection
from kras.selection.run import run_selection as production_run_selection
from kras.terminology.service import InMemoryTerminology
from kras.terminology.termlist import PilotCompound, TermList, build_term_list
from tests.support.sandbox_fixtures import write_gzip
from tests.support.source_files import LocalSandbox, StepClock, stage_file
from tests.support.terminology_files import PINS, build_loads, real_config

FAMILY_RAS = "D900001"  # synthetic family-level RAS descriptor
KRAS_SUPPL = "C900001"  # synthetic KRAS supplementary concept
NEOPLASMS = "D009369"
PILOT = (
    PilotCompound("CHEMBL9201", True),  # sotorasib
    PilotCompound("CHEMBL9202", True),  # adagrasib
    PilotCompound("CHEMBL9203", False),  # trametinib (MEK): not kras_mechanism
)


@dataclass(frozen=True)
class Rec:
    """One synthetic PubMed record."""

    pmid: int
    title: str
    abstract: str = ""
    year: int | None = 2021
    mesh: tuple[tuple[str, str], ...] = ()
    suppl: tuple[tuple[str, str], ...] = ()
    doi: str | None = None
    pmc: str | None = None


NEO = ((NEOPLASMS, "Neoplasms"),)


def record_xml(rec: Rec) -> str:
    year = "" if rec.year is None else f"<PubDate><Year>{rec.year}</Year></PubDate>"
    abstract = (
        f'<Abstract><AbstractText Label="RESULTS" NlmCategory="RESULTS">'
        f"{escape(rec.abstract)}</AbstractText></Abstract>"
        if rec.abstract
        else ""
    )
    mesh = "".join(
        f'<MeshHeading><DescriptorName UI="{ui}" MajorTopicYN="N">{escape(name)}'
        "</DescriptorName></MeshHeading>"
        for ui, name in rec.mesh
    )
    suppl = "".join(
        f'<SupplMeshName Type="Protocol" UI="{ui}">{escape(name)}</SupplMeshName>'
        for ui, name in rec.suppl
    )
    ids = f'<ArticleId IdType="pubmed">{rec.pmid}</ArticleId>'
    if rec.doi:
        ids += f'<ArticleId IdType="doi">{escape(rec.doi)}</ArticleId>'
    if rec.pmc:
        ids += f'<ArticleId IdType="pmc">{rec.pmc}</ArticleId>'
    return (
        '<PubmedArticle><MedlineCitation Status="MEDLINE" Owner="NLM">'
        f'<PMID Version="1">{rec.pmid}</PMID><Article PubModel="Print">'
        f"<Journal><JournalIssue>{year}</JournalIssue></Journal>"
        f"<ArticleTitle>{escape(rec.title)}</ArticleTitle>{abstract}"
        "<Language>eng</Language></Article>"
        f"<MeshHeadingList>{mesh}</MeshHeadingList>"
        f"<SupplMeshList>{suppl}</SupplMeshList></MedlineCitation>"
        f"<PubmedData><ArticleIdList>{ids}</ArticleIdList></PubmedData></PubmedArticle>"
    )


def pubmed_xml(recs: list[Rec], deletions: tuple[int, ...] = ()) -> str:
    body = "".join(record_xml(r) for r in recs)
    if deletions:
        body += (
            "<DeleteCitation>"
            + "".join(f'<PMID Version="1">{p}</PMID>' for p in deletions)
            + "</DeleteCitation>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2026//EN" '
        '"https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_260101.dtd">\n'
        f"<PubmedArticleSet>{body}</PubmedArticleSet>\n"
    )


# The seeded records (AC-10.1.6 to AC-10.1.8, AC-10.1.14) ------------------------------------

MOUSE = 300001  # mouse Kras (NCBIGene:16653) + cancer, found by PubTator only
MEK = 300002  # MEK inhibitor + cancer, no KRAS mention
K_RAS = 300003  # "K-Ras" + Neoplasms heading, no PubTator KRAS annotation
KRAS_MESH = 300004  # KRAS supplementary concept + a cancer term in the text
G12C = 300005  # "G12C" alone
FAMILY = 300006  # family-level RAS descriptor only
COMPOUND = 300007  # sotorasib + cancer term, also a ChEMBL document
CHEMBL_DOI = 300008  # no KRAS text; ChEMBL document matched by DOI only
OLD = 300009  # KRAS + cancer, published 2010
DELETED = 300010  # KRAS + cancer, deleted by the update file
DUPLICATE = 300012  # same DOI as K_RAS; PubTator human KRAS + cancer
BULK_FIRST = 301000  # BULK_COUNT further KRAS + cancer records
BULK_COUNT = 15
GENERIC_FIRST = 302000  # oncology records without KRAS (control pool)
GENERIC_COUNT = 6
NO_YEAR = 300013  # KRAS + cancer, no publication year
UNFLAGGED_DOC = 300014  # ChEMBL KRAS-target document whose only compound is unflagged


def base_records() -> list[Rec]:
    recs = [
        Rec(
            MOUSE,
            "Oncogene activation in a murine lung tumour model",
            "Tumours arose in genetically engineered mice.",
            mesh=NEO,
            doi="10.0000/sel.300001",
            pmc="PMC9100001",
        ),
        Rec(
            MEK,
            "Trametinib in melanoma",
            "Trametinib reduced melanoma growth in a xenograft model.",
            mesh=NEO,
        ),
        Rec(
            K_RAS,
            "Signalling in colorectal tumours",
            "Mutant K-Ras signalling was studied in colorectal tumours.",
            mesh=NEO,
            doi="10.0000/sel.300003",
            pmc="PMC9100003",
        ),
        Rec(
            KRAS_MESH,
            "A cohort study",
            "A study of pancreatic carcinoma cohorts.",
            suppl=((KRAS_SUPPL, "KRAS protein, synthetic"),),
        ),
        Rec(
            G12C,
            "Substitution screening",
            "The G12C substitution was examined in tumours.",
            mesh=NEO,
        ),
        Rec(
            FAMILY,
            "RAS proteins in malignancy",
            "Small GTPases were reviewed.",
            mesh=(*NEO, (FAMILY_RAS, "ras Proteins, synthetic")),
        ),
        Rec(
            COMPOUND,
            "A covalent inhibitor",
            "Sotorasib was given to patients with advanced cancer.",
            doi="10.0000/sel.300007",
            pmc="PMC9100007",
        ),
        Rec(
            CHEMBL_DOI,
            "Binding kinetics",
            "Biochemical assay of a ligand.",
            doi="10.0000/sel.300008",
        ),
        Rec(OLD, "Old KRAS work", "KRAS in cancer.", year=2010, mesh=NEO),
        Rec(DELETED, "Deleted record", "KRAS in cancer.", mesh=NEO),
        Rec(
            DUPLICATE,
            "Signalling in colorectal tumours (duplicate record)",
            "Duplicate of the K-Ras record.",
            mesh=NEO,
            doi="10.0000/SEL.300003",
        ),
        Rec(NO_YEAR, "Undated KRAS work", "KRAS in cancer.", year=None, mesh=NEO),
        Rec(
            UNFLAGGED_DOC,
            "Kinase inhibitor profiling",
            "Profiling across cancer cell panels.",
            mesh=NEO,
        ),
    ]
    recs += [
        Rec(
            BULK_FIRST + i,
            f"KRAS dependence {i}",
            "KRAS mutations occur in lung cancer.",
            mesh=NEO,
        )
        for i in range(BULK_COUNT)
    ]
    recs += [
        Rec(
            GENERIC_FIRST + i,
            f"Breast cancer trial {i}",
            "A randomised trial in breast cancer.",
            mesh=NEO,
        )
        for i in range(GENERIC_COUNT)
    ]
    return recs


def pubtator_text() -> str:
    """bioconcepts2pubtator-style rows: PMID, type, concept ID, mentions, resource."""
    rows = [
        (MOUSE, "Gene", "16653", "Kras"),
        (MOUSE, "Disease", f"MESH:{NEOPLASMS}", "tumours"),
        (MEK, "Chemical", "MESH:C560077", "trametinib"),
        (MEK, "Disease", f"MESH:{NEOPLASMS}", "melanoma"),
        (DUPLICATE, "Gene", "3845", "KRAS;K-Ras"),
        (DUPLICATE, "Disease", f"MESH:{NEOPLASMS}", "tumours"),
        (COMPOUND, "Chemical", "MESH:C000001", "sotorasib"),  # no cancer annotation
        (399998, "Gene", "3845", "KRAS"),  # not in PubMed
        (399998, "Disease", f"MESH:{NEOPLASMS}", "cancer"),
    ]
    rows.sort(key=lambda r: r[0])  # the bulk files are grouped by ascending PMID
    return "".join(f"{p}\t{t}\t{c}\t{m}\tPubTator3\n" for p, t, c, m in rows)


CHEMBL_SQL = """
CREATE TABLE version (name TEXT, creation_date TEXT, comments TEXT);
INSERT INTO version VALUES ('ChEMBL_99', '2026-11-01', 'synthetic fixture');
CREATE TABLE target_dictionary (tid INTEGER PRIMARY KEY, chembl_id TEXT, pref_name TEXT);
CREATE TABLE target_components (tid INTEGER, component_id INTEGER);
CREATE TABLE component_sequences (component_id INTEGER PRIMARY KEY, accession TEXT);
INSERT INTO target_dictionary VALUES (1, 'CHEMBL_T1', 'GTPase KRas');
INSERT INTO target_dictionary VALUES (2, 'CHEMBL_T2', 'MAP kinase');
INSERT INTO target_components VALUES (1, 10);
INSERT INTO target_components VALUES (2, 20);
INSERT INTO component_sequences VALUES (10, 'P01116');
INSERT INTO component_sequences VALUES (20, 'P28482');
CREATE TABLE molecule_dictionary (molregno INTEGER PRIMARY KEY, chembl_id TEXT, pref_name TEXT, max_phase REAL);
INSERT INTO molecule_dictionary VALUES (201, 'CHEMBL9201', 'SOTORASIB', 4.0);
INSERT INTO molecule_dictionary VALUES (202, 'CHEMBL9202', 'ADAGRASIB', 4.0);
INSERT INTO molecule_dictionary VALUES (203, 'CHEMBL9203', 'TRAMETINIB', 4.0);
INSERT INTO molecule_dictionary VALUES (204, 'CHEMBL9204', 'NEWCIB', 1.0);
INSERT INTO molecule_dictionary VALUES (205, 'CHEMBL9205', 'PRECLINIB', 0.5);
INSERT INTO molecule_dictionary VALUES (206, 'CHEMBL9206', 'RETIRECIB', 4.0);
CREATE TABLE drug_mechanism (mec_id INTEGER PRIMARY KEY, molregno INTEGER, tid INTEGER, action_type TEXT, mechanism_of_action TEXT);
INSERT INTO drug_mechanism VALUES (1, 201, 1, 'INHIBITOR', 'GTPase KRas inhibitor');
INSERT INTO drug_mechanism VALUES (2, 202, 1, 'INHIBITOR', 'GTPase KRas inhibitor');
INSERT INTO drug_mechanism VALUES (3, 203, 2, 'INHIBITOR', 'MAP kinase inhibitor');
INSERT INTO drug_mechanism VALUES (4, 204, 1, 'INHIBITOR', 'GTPase KRas inhibitor');
INSERT INTO drug_mechanism VALUES (5, 205, 1, 'INHIBITOR', 'GTPase KRas inhibitor');
CREATE TABLE docs (doc_id INTEGER PRIMARY KEY, chembl_id TEXT, doi TEXT, pubmed_id INTEGER, year INTEGER);
INSERT INTO docs VALUES (1, 'CHEMBL_D1', '10.0000/sel.300007', 300007, 2021);
INSERT INTO docs VALUES (2, 'CHEMBL_D2', '10.0000/sel.300008', NULL, 2021);
INSERT INTO docs VALUES (3, 'CHEMBL_D3', '10.0000/not.in.pubmed', 399999, 2020);
INSERT INTO docs VALUES (4, 'CHEMBL_D4', NULL, 300002, 2021);
INSERT INTO docs VALUES (5, 'CHEMBL_D5', NULL, 300014, 2021);
CREATE TABLE assays (assay_id INTEGER PRIMARY KEY, tid INTEGER, doc_id INTEGER);
INSERT INTO assays VALUES (1, 1, 1);
INSERT INTO assays VALUES (2, 1, 2);
INSERT INTO assays VALUES (3, 1, 3);
INSERT INTO assays VALUES (4, 2, 4);
INSERT INTO assays VALUES (5, 1, 5);
CREATE TABLE activities (activity_id INTEGER PRIMARY KEY, assay_id INTEGER, molregno INTEGER, doc_id INTEGER);
INSERT INTO activities VALUES (1, 1, 201, 1);
INSERT INTO activities VALUES (2, 2, 202, 2);
INSERT INTO activities VALUES (3, 3, 204, 3);
INSERT INTO activities VALUES (4, 4, 203, 4);
INSERT INTO activities VALUES (5, 5, 203, 5);
"""

MESH_XML = f"""<?xml version="1.0"?>
<!DOCTYPE DescriptorRecordSet SYSTEM "https://www.nlm.nih.gov/databases/dtd/nlmdescriptorrecordset_20260101.dtd">
<DescriptorRecordSet LanguageCode="eng">
<DescriptorRecord DescriptorClass="1"><DescriptorUI>{NEOPLASMS}</DescriptorUI>
<DescriptorName><String>Neoplasms</String></DescriptorName>
<TreeNumberList><TreeNumber>C04</TreeNumber></TreeNumberList></DescriptorRecord>
<DescriptorRecord DescriptorClass="1"><DescriptorUI>D008175</DescriptorUI>
<DescriptorName><String>Lung Neoplasms</String></DescriptorName>
<TreeNumberList><TreeNumber>C04.588.100</TreeNumber><TreeNumber>C08.381.540</TreeNumber></TreeNumberList></DescriptorRecord>
<DescriptorRecord DescriptorClass="1"><DescriptorUI>D006258</DescriptorUI>
<DescriptorName><String>Head and Neck Neoplasms look-alike</String></DescriptorName>
<TreeNumberList><TreeNumber>C040.1</TreeNumber></TreeNumberList></DescriptorRecord>
<DescriptorRecord DescriptorClass="1"><DescriptorUI>{FAMILY_RAS}</DescriptorUI>
<DescriptorName><String>ras Proteins, synthetic</String></DescriptorName>
<TreeNumberList><TreeNumber>D12.644.360.100</TreeNumber></TreeNumberList></DescriptorRecord>
</DescriptorRecordSet>
"""


def pmc_list_csv(rows: list[tuple[str, str, str]]) -> str:
    """The PMC OA file-list CSV: (PMCID, PMID or "", license) per row."""
    lines = [
        "File,Article Citation,Accession ID,Last Updated (YYYY-MM-DD HH:MM:SS),PMID,License,Retracted"
    ]
    for pmcid, pmid, lic in rows:
        shown = f"PMID:{pmid}" if pmid else ""
        lines.append(
            f"oa_package/00/{pmcid}.tar.gz,Synth J. 2021,{pmcid},2026-11-20 10:00:00,{shown},{lic},no"
        )
    return "\n".join(lines) + "\n"


# comm list: agrees on 300001 and 300007; 300003 appears without a PMID (CC BY-NC) here and
# with PMID 300003 and CC BY in the other list (a disagreement across lists, WU16 Low 6).
PMC_COMM = [
    ("PMC9100001", "300001", "CC BY"),
    ("PMC9100003", "", "CC BY-NC"),
    ("PMC9100007", "300007", "CC BY"),
]
PMC_OTHER = [
    ("PMC9100003", "300003", "CC BY"),
]


@dataclass
class SelectionWorld:
    """What the selection code consumes, built through the real connectors."""

    cfg: LoadedConfig
    reader: InMemoryTerminology
    term_list: TermList
    pilot: tuple[PilotCompound, ...]
    files: list[ParsedFile]
    resolved: ResolvedCitations
    mesh_data: bytes
    pubtator_lines: list[str]
    chembl_data: bytes
    pmc_decisions: list[dict[str, object]]
    snapshot: SourceSnapshot
    store: InMemoryObjectStore
    parsed_names: list[str] = field(default_factory=list)


def build_world(
    raw_dir: Path,
    *,
    extra: list[Rec] | None = None,
    pilot: tuple[PilotCompound, ...] = PILOT,
    update_deletions: tuple[int, ...] = (DELETED,),
) -> SelectionWorld:
    """Run every fixture through its WU16 connector and assemble a ``SelectionWorld``."""
    cfg = real_config()
    store = InMemoryObjectStore()
    sandbox = LocalSandbox(store)
    runs = count(1)

    def run(stage: Stage, items: list[Item]) -> list[Item]:
        runner = PipelineRunner(
            store,
            cfg,
            clock=StepClock(),
            new_run_id=lambda: f"run-sel-{next(runs):03d}",
        )
        result = runner.run_stage(stage, items)
        assert result.count("failed") == 0, result.manifest
        return outputs_as_items(store, result)

    kw = {
        "raw_dir": raw_dir,
        "store": store,
        "clock": StepClock(),
        "run_id": "run-sel",
        "sandbox": sandbox,
    }
    # PubMed: a baseline file and an update file that deletes one record
    folder = raw_dir / "pubmed"
    folder.mkdir(parents=True, exist_ok=True)
    names = ["pubmed26n0001.xml.gz", "pubmed26n0002.xml.gz"]
    write_gzip(
        folder / names[0],
        pubmed_xml([*base_records(), *(extra or [])]).encode("utf-8"),
    )
    write_gzip(folder / names[1], pubmed_xml([], update_deletions).encode("utf-8"))
    pm = PubmedConnector(**kw)  # type: ignore[arg-type]
    items = [
        pm.describe(names[0], "baseline").to_item(),
        pm.describe(names[1], "update").to_item(),
    ]
    run(pm.bronze_stage(), items)
    files = [parsed_file_from_item(i) for i in run(pm.parse_files_stage(), items)]
    # PubTator (stored as received; WU18 reads it)
    pt = PubtatorConnector(**kw)  # type: ignore[arg-type]
    pt_name = "bioconcepts_sel.tsv.gz"
    folder = raw_dir / "pubtator"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / pt_name).write_bytes(gzip.compress(pubtator_text().encode(), mtime=0))
    run(pt.bronze_stage(), [pt.describe(pt_name, "bulk", release="2026-11").to_item()])
    # MeSH
    mesh = MeshConnector(**kw)  # type: ignore[arg-type]
    stage_file(raw_dir, "mesh", "desc2026.xml", MESH_XML.encode("utf-8"))
    item = mesh.describe("desc2026.xml", "descriptors").to_item()
    run(mesh.bronze_stage(), [item])
    mesh_data = run(mesh.parse_descriptors_stage(), [item])[0].data
    # ChEMBL
    ch = ChemblConnector(**kw)  # type: ignore[arg-type]
    chdir = raw_dir / "chembl"
    chdir.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(chdir / "chembl_99.db")
    try:
        con.executescript(CHEMBL_SQL)
        con.commit()
    finally:
        con.close()
    item = ch.describe("chembl_99.db", "database").to_item()
    run(ch.bronze_stage(), [item])
    chembl_data = run(ch.extract_stage(), [item])[0].data
    # PMC OA: two lists, decided by the real gate
    pmc = PmcOaConnector(**kw)  # type: ignore[arg-type]
    gate = LicenseGate(cfg.get("selection.license_allowlist"))
    decisions: list[dict[str, object]] = []
    for fname, rows in (("oa_comm.csv", PMC_COMM), ("oa_other.csv", PMC_OTHER)):
        stage_file(raw_dir, "pmc_oa", fname, pmc_list_csv(rows).encode("utf-8"))
        item = pmc.describe(fname, "file-list", release="2026-11-20").to_item()
        run(pmc.bronze_stage(), [item])
        parsed = run(pmc.parse_list_stage(), [item])[0].data
        decisions += [json.loads(x) for x in decision_rows(gate, parsed).splitlines()]
    snapshot = collect_snapshot(store, parsed_pubmed=names)
    terms_raw = raw_dir / "terminology-raw"
    terms_raw.mkdir(parents=True, exist_ok=True)
    loads, _ = build_loads(terms_raw)
    reader = InMemoryTerminology(loads, PINS)
    return SelectionWorld(
        cfg=cfg,
        reader=reader,
        term_list=build_term_list(reader, pilot_compounds=pilot),
        pilot=pilot,
        files=files,
        resolved=resolve_citations(files),
        mesh_data=mesh_data,
        pubtator_lines=pubtator_text().splitlines(keepends=True),
        chembl_data=chembl_data,
        pmc_decisions=decisions,
        snapshot=snapshot,
        store=store,
        parsed_names=names,
    )


def mesh_sets(world: SelectionWorld) -> MeshSets:
    """Cancer descriptors from the parsed MeSH file; the two RAS sets are synthetic IDs."""
    return MeshSets(
        cancer_descriptors=cancer_descriptors_from_mesh(world.mesh_data),
        kras_supplementary=frozenset({KRAS_SUPPL}),
        family_ras_descriptors=frozenset({FAMILY_RAS}),
    )


def make_params(world: SelectionWorld) -> SelectionParams:
    """Parameters from the real configuration (date window) with the explicit pilot list."""
    return params_from_config(world.cfg, mesh_sets(world), pilot_compounds=world.pilot)


def citation_files(world: SelectionWorld) -> list[CitationFile]:
    """The world's parsed PubMed files as lazy references."""
    return [citation_file(pf) for pf in world.files]


def inputs_of(world: SelectionWorld) -> SelectionInputs:
    """The production run inputs of the world (explicit pilot list)."""
    return SelectionInputs(
        cfg=world.cfg,
        reader=world.reader,
        term_list=world.term_list,
        mesh=mesh_sets(world),
        pubtator_lines=world.pubtator_lines,
        chembl_data=world.chembl_data,
        files=citation_files(world),
        resolved=world.resolved,
        snapshot=world.snapshot,
        pmc_decisions=lambda: world.pmc_decisions,
        pilot_compounds=world.pilot,
    )


def selection_run(world: SelectionWorld) -> SelectionRun:
    """The production ``run_selection`` over the world."""
    return production_run_selection(inputs_of(world))


def run_selection(world: SelectionWorld) -> tuple[PathOutcome, SelectionParams]:
    """Paths 1 to 3 over the world's live citations, through the production wiring."""
    run = selection_run(world)
    return run.outcome, run.params


def build(world: SelectionWorld) -> Manifest:
    """The manifest of the world (the whole selection), through the production wiring."""
    return build_selection(inputs_of(world))
