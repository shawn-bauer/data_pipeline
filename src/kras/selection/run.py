"""The selection run: the one place that wires the paths to their inputs (WU18; AC-10.1.1,
AC-10.1.5 to AC-10.1.9).

``run_selection`` builds the parameters from the configuration, checks the term list against
them, runs Path 1 (PubTator), Path 2 (title, abstract, MeSH) and Path 3 (ChEMBL) in that order
over the live PubMed citations, and returns the outcome with the parameters it ran under.
``build_selection`` turns that into the manifest. Callers (the pipeline, the tests) go through
these two functions, so the guards that live here and in ``paths`` (term list against the
flagged pilot compounds, outcome against parameters) cannot be bypassed by wiring the pieces by
hand.

Memory: the live citations are read one parse-output file at a time (``CitationFile``), PMC
decisions are streamed and only the rows that touch a selected work are held, and the PubTator
lines are streamed. What is held for the whole run is the list of control-pool members
(one small slotted record per in-window oncology record with no KRAS evidence), the candidates,
and the PubTator evidence of the PMIDs that have KRAS or a flagged compound. The control pool
cannot be bounded further without changing the sample: the exact pool size goes into the
manifest header, and which pool members are eligible and how they merge is known only after
the whole stream (see ``manifest._control``). Owner decision 2026-12-10: this bound is
accepted and the exact draw and pool count are kept. The bound is per-record:

* A pool member is slotted (no ``__dict__``) and measures 254 bytes with typical PMID, PMCID
  and DOI strings (``sys.getsizeof`` of the object and its field values); a test holds it to
  320 bytes. Ten million members held: about 2.5 GB.
* ``build_manifest`` adds a peak on top of the held pool. Measured with ``tracemalloc`` on 20,000
  members (30% with a PMCID or DOI, a few duplicates): 320 bytes per member. It was 664 before
  three changes: only members with a PMCID or DOI go into the merge map, the pool is no longer
  indexed by PMID, and the draw keeps k hashes instead of one per member. A test holds it to
  400 bytes. Ten
  million members: about 3.2 GB extra, so the whole step peaks near 5.7 GB (it was near 9.2 GB).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from kras.config.types import LoadedConfig
from kras.connectors.pubmed import ResolvedCitations
from kras.connectors.snapshot import SourceSnapshot
from kras.selection.manifest import (
    Manifest,
    build_manifest,
    known_nodes,
    relevant_decisions,
)
from kras.selection.paths import (
    ChemblExtract,
    CitationFile,
    MeshSets,
    Path2Matcher,
    PathOutcome,
    SelectionParams,
    kras_gene_taxa,
    live_citations,
    params_from_config,
    parse_chembl_extract,
    run_paths,
    scan_pubtator,
)
from kras.terminology.service import TerminologyReader
from kras.terminology.termlist import PilotCompound, TermList


def _no_decisions() -> Iterable[Mapping[str, Any]]:
    return ()


@dataclass(frozen=True)
class SelectionInputs:
    """Everything one selection run reads.

    ``pubtator_lines`` is consumed once. ``pmc_decisions`` is a factory that returns a fresh
    stream of PMC OA decision rows each time it is called (the manifest step may read the
    stream more than once). ``pilot_compounds`` is ``None`` to use ``selection.pilot_compounds``
    from the configuration."""

    cfg: LoadedConfig
    reader: TerminologyReader
    term_list: TermList
    mesh: MeshSets
    pubtator_lines: Iterable[str]
    chembl_data: bytes
    files: Iterable[CitationFile]
    resolved: ResolvedCitations
    snapshot: SourceSnapshot
    pmc_decisions: Callable[[], Iterable[Mapping[str, Any]]] = field(
        default=_no_decisions
    )
    pilot_compounds: Sequence[PilotCompound] | None = None


@dataclass(frozen=True)
class SelectionRun:
    outcome: PathOutcome
    params: SelectionParams
    chembl: ChemblExtract


# traces: AC-10.1.1, AC-10.1.5, AC-10.1.6, AC-10.1.7, AC-10.1.8, AC-10.1.14
def run_selection(inputs: SelectionInputs) -> SelectionRun:
    """Paths 1 to 3 over the live citations, under the parameters of the configuration."""
    params = params_from_config(
        inputs.cfg, inputs.mesh, pilot_compounds=inputs.pilot_compounds
    )
    # scan_pubtator checks the term list against the flagged compounds before it reads names
    pubtator, malformed = scan_pubtator(
        inputs.pubtator_lines,
        kras_genes=kras_gene_taxa(inputs.reader),
        cancer_descriptors=params.mesh.cancer_descriptors,
        params=params,
        term_list=inputs.term_list,
    )
    chembl = parse_chembl_extract(inputs.chembl_data)
    outcome = run_paths(
        live_citations(inputs.files, inputs.resolved),
        matcher=Path2Matcher(inputs.term_list, params),
        params=params,
        pubtator=pubtator,
        chembl_documents=chembl.documents,
    )
    outcome.stats["pubtator_malformed_lines"] = malformed
    outcome.stats = dict(sorted(outcome.stats.items()))
    return SelectionRun(outcome, params, chembl)


# traces: AC-10.1.1, AC-10.1.2, AC-10.1.5, AC-10.1.9, AC-10.1.15
def build_selection(inputs: SelectionInputs) -> Manifest:
    """The manifest of the whole selection."""
    run = run_selection(inputs)
    decisions, source_present = relevant_decisions(
        inputs.pmc_decisions, known_nodes(run.outcome, run.chembl)
    )
    return build_manifest(
        run.outcome,
        cfg=inputs.cfg,
        params=run.params,
        term_list=inputs.term_list,
        snapshot=inputs.snapshot,
        chembl=run.chembl,
        pmc_decisions=decisions,
        pmc_source_present=source_present,
    )
