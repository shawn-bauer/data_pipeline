"""ChEMBL bulk dump: Bronze, version, and the minimal KRAS extract WU18 needs.

ChEMBL (CC BY-SA) is released as a SQLite database inside ``chembl_<N>_sqlite.tar.gz``
(several GB). Two kinds of file are handled:

* ``dump`` (``chembl_<N>_sqlite.tar.gz``): stored in Bronze as received (above the object-store
  size rule, so ``storage: "share"``) with the release number from the name.
* ``database`` (``chembl_<N>.db``): the SQLite file itself. Unpacking the dump to this file is
  a separate step that this unit does not perform: it needs several GB of scratch space and a
  bounded streaming extract of one member to the raw share, which is an owner decision
  (hand-back). The extractor below runs in the sandbox on the unpacked file, opened read-only
  and immutable (nothing can be written or locked), and needs a sandbox whose
  ``max_input_bytes`` is raised above the database size.

Extract (``extract_chembl_kras``), deliberately minimal and read-only, one canonical-JSON line
each; every value is an integer or a string (``max_phase`` is a decimal string, since ChEMBL
stores it as a real number):

* ``release``: the ``version.name`` of the database (``ChEMBL_35``);
* ``compound``: ChEMBL molecule ID, preferred name, ``max_phase``, and for compounds with a
  mechanism of action on a KRAS target its action type and mechanism text (``mechanisms``)
  plus the number of KRAS-target activities (``kras_activities``);
* ``document``: source documents (ChEMBL doc ID, DOI, PMID, year) of the KRAS-target
  activities, so WU18 Path 3 can match papers by DOI or PMID;
* ``document_compound``: ``{"document": <doc ChEMBL ID>, "compound": <molecule ChEMBL ID>}``
  for each compound with a KRAS-target activity in that document (WU18, owner decision
  2026-12-10), so Path 3 keeps a paper only through a ``kras_mechanism`` compound.

"KRAS target" means a ChEMBL target with a component whose UniProt accession is one of
``KRAS_ACCESSIONS`` (human KRAS ``P01116`` and mouse Kras ``P32883``; the design selects KRAS
in any species). WU18 reconciles the pilot compound list against this (target KRAS, max phase
at least 1); the owner reviews additions and removals.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

from kras.config.canonical import canonical_bytes
from kras.connectors.bronze import SourceConnector, SourceFile
from kras.runner import Stage
from kras.sandbox.limits import ParserInput

SOURCE = "chembl"
DUMP_NAME = re.compile(r"chembl_(?P<n>\d{1,3})_sqlite\.tar\.gz")
DB_NAME = re.compile(r"chembl_(?P<n>\d{1,3})\.db")
PARSER_REF = "kras.connectors.chembl:extract_chembl_kras"
EXTRACT_STAGE = "extract-chembl-kras"
# Version 2 adds the ``document_compound`` rows (WU18); extracts stored under version 1 lack
# them and must not be reused.
EXTRACT_STAGE_VERSION = "2"
KRAS_ACCESSIONS = ("P01116", "P32883")

_TARGETS = """
SELECT DISTINCT td.tid
FROM target_dictionary td
JOIN target_components tc ON tc.tid = td.tid
JOIN component_sequences cs ON cs.component_id = tc.component_id
WHERE cs.accession IN ({marks})
"""

_COMPOUNDS = """
SELECT md.chembl_id, md.pref_name, md.max_phase, md.molregno
FROM molecule_dictionary md
WHERE md.molregno IN (
    SELECT molregno FROM drug_mechanism WHERE tid IN ({tids})
  UNION
    SELECT act.molregno FROM activities act
    JOIN assays a ON a.assay_id = act.assay_id WHERE a.tid IN ({tids})
)
ORDER BY md.chembl_id
"""

_MECHANISMS = """
SELECT molregno, action_type, mechanism_of_action FROM drug_mechanism
WHERE tid IN ({tids}) ORDER BY molregno, mec_id
"""

_ACTIVITY_COUNTS = """
SELECT act.molregno, COUNT(*) FROM activities act
JOIN assays a ON a.assay_id = act.assay_id
WHERE a.tid IN ({tids}) GROUP BY act.molregno
"""

_DOCUMENTS = """
SELECT DISTINCT d.chembl_id, d.doi, d.pubmed_id, d.year
FROM docs d JOIN activities act ON act.doc_id = d.doc_id
JOIN assays a ON a.assay_id = act.assay_id
WHERE a.tid IN ({tids}) ORDER BY d.chembl_id
"""

_DOCUMENT_COMPOUNDS = """
SELECT DISTINCT d.chembl_id, md.chembl_id
FROM docs d JOIN activities act ON act.doc_id = d.doc_id
JOIN assays a ON a.assay_id = act.assay_id
JOIN molecule_dictionary md ON md.molregno = act.molregno
WHERE a.tid IN ({tids}) ORDER BY d.chembl_id, md.chembl_id
"""


def _phase(value: object) -> str | None:
    """``max_phase`` as a decimal string ("4", "0.5"); canonical JSON has no floats."""
    if value is None:
        return None
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
    return str(value)


def _nullable_int(value: object) -> int | None:
    return value if isinstance(value, int) else None


def _str_or_none(value: object) -> str | None:
    return str(value) if value is not None else None


# traces: AC-10.1.15
def extract_chembl_kras(inp: ParserInput) -> bytes:
    """Sandbox parser: the KRAS compounds, mechanisms and source documents of a ChEMBL DB."""
    if inp.kind != "plain":
        raise ValueError("expected an unpacked ChEMBL SQLite database, not an archive")
    uri = Path(inp.path).resolve().as_uri() + "?mode=ro&immutable=1"
    con = sqlite3.connect(uri, uri=True)
    try:
        con.execute("PRAGMA query_only = ON")
        row = con.execute("SELECT name FROM version").fetchone()
        if row is None:
            raise ValueError("ChEMBL database has no version row")
        marks = ",".join("?" * len(KRAS_ACCESSIONS))
        tids = [
            r[0] for r in con.execute(_TARGETS.format(marks=marks), KRAS_ACCESSIONS)
        ]
        lines: list[bytes] = [
            canonical_bytes({"type": "release", "version": str(row[0])})
        ]
        compounds = documents = 0
        if tids:
            t = ",".join("?" * len(tids))
            mech: dict[int, list[dict[str, Any]]] = {}
            for molregno, action, text in con.execute(_MECHANISMS.format(tids=t), tids):
                mech.setdefault(molregno, []).append(
                    {
                        "action_type": _str_or_none(action),
                        "mechanism": _str_or_none(text),
                    }
                )
            counts = dict(con.execute(_ACTIVITY_COUNTS.format(tids=t), tids).fetchall())
            for chembl_id, name, phase, molregno in con.execute(
                _COMPOUNDS.format(tids=t), tids + tids
            ):
                lines.append(
                    canonical_bytes(
                        {
                            "type": "compound",
                            "chembl_id": chembl_id,
                            "name": _str_or_none(name),
                            "max_phase": _phase(phase),
                            "mechanisms": mech.get(molregno, []),
                            "kras_activities": int(counts.get(molregno, 0)),
                        }
                    )
                )
                compounds += 1
            for doc_id, doi, pmid, year in con.execute(_DOCUMENTS.format(tids=t), tids):
                lines.append(
                    canonical_bytes(
                        {
                            "type": "document",
                            "chembl_id": doc_id,
                            "doi": _str_or_none(doi),
                            "pmid": _nullable_int(pmid),
                            "year": _nullable_int(year),
                        }
                    )
                )
                documents += 1
            # Which compounds each document reports on a KRAS target, so that Path 3 can keep
            # a paper only through a ``kras_mechanism`` compound (AC-10.1.7). Separate rows:
            # the ``document`` and ``summary`` rows keep their shape.
            for doc_id, compound_id in con.execute(
                _DOCUMENT_COMPOUNDS.format(tids=t), tids
            ):
                lines.append(
                    canonical_bytes(
                        {
                            "type": "document_compound",
                            "document": doc_id,
                            "compound": compound_id,
                        }
                    )
                )
        lines.append(
            canonical_bytes(
                {
                    "type": "summary",
                    "kras_targets": len(tids),
                    "compounds": compounds,
                    "documents": documents,
                }
            )
        )
    finally:
        con.close()
    return b"\n".join(lines) + b"\n"


class ChemblConnector(SourceConnector):
    """Bronze and extract stages for the ChEMBL dump."""

    source = SOURCE
    license_tag = "CC-BY-SA"  # design source table
    kinds = frozenset({"dump", "database"})

    def identifiers(self, f: SourceFile) -> dict[str, Any]:
        pattern = DUMP_NAME if f.kind == "dump" else DB_NAME
        m = pattern.fullmatch(f.name)
        if m is None:
            raise ValueError(
                f"{f.name!r} is not a ChEMBL {f.kind} name (chembl_<N>_sqlite.tar.gz, chembl_<N>.db)"
            )
        return {"chembl_version": int(m["n"])}

    def extract_stage(self) -> Stage:
        return self.parse_stage(
            EXTRACT_STAGE,
            PARSER_REF,
            kinds=["database"],
            version=EXTRACT_STAGE_VERSION,
        )
