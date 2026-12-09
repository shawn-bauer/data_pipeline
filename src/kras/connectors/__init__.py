"""Source connectors, Bronze snapshot and the license gate (WU16, AC-10.1.4, AC-10.1.13).

Sources: PubMed (baseline, updates, deletions), PubTator, the PMC OA file list and packages,
ChEMBL and MeSH. No COSMIC connector: COSMIC is out of scope for Phase 0 (owner decision
2026-12-05) and the manifest header records it as ``not used``.

A connector takes files that are already on the raw-download share and runs as idempotent
``kras.runner`` stages; downloading is a separate, injectable layer (``kras.connectors.fetch``).
"""

from kras.connectors.bronze import (
    IntegrityError,
    ParserQuarantined,
    SourceConnector,
    SourceFile,
    describe_file,
    outputs_as_items,
    read_fetch_records,
)
from kras.connectors.chembl import ChemblConnector
from kras.connectors.license_gate import (
    ABSTRACT_CLASS,
    ImportDecision,
    LicenseGate,
    normalise_license,
)
from kras.connectors.mesh import MeshConnector
from kras.connectors.pmc_oa import PmcOaConnector
from kras.connectors.pubmed import PubmedConnector
from kras.connectors.pubtator import PubtatorConnector
from kras.connectors.snapshot import SourceSnapshot, collect_snapshot

__all__ = [
    "ABSTRACT_CLASS",
    "ChemblConnector",
    "ImportDecision",
    "IntegrityError",
    "LicenseGate",
    "MeshConnector",
    "ParserQuarantined",
    "PmcOaConnector",
    "PubmedConnector",
    "PubtatorConnector",
    "SourceConnector",
    "SourceFile",
    "SourceSnapshot",
    "collect_snapshot",
    "describe_file",
    "normalise_license",
    "outputs_as_items",
    "read_fetch_records",
]
