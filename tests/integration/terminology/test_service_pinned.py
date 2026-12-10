"""The terminology service on real Postgres: versioned loads, pinned lookups (AC-11.5.1).

Everything is loaded from the synthetic fixtures through Bronze; the Postgres reader must give
the same answers as the in-memory reader for the same pins.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from kras.db.migrations import Migration, MigrationError, discover, migrate
from kras.terminology.service import (
    InMemoryTerminology,
    PostgresTerminology,
    UnknownVersion,
    VersionConflict,
    store_vocabulary,
)
from kras.terminology.synonyms import export_synonyms
from tests.integration.terminology.conftest import TerminologyDb
from tests.support.terminology_files import PINS

pytestmark = pytest.mark.integration

V2 = {**PINS, "hgnc": "2026-11-01"}


# traces: AC-11.5.1
def test_migrations_are_recorded_once_with_their_checksums(db: TerminologyDb) -> None:
    assert migrate(db.conn) == []  # already applied by the fixture
    rows = db.conn.execute(
        "SELECT version, name, sha256 FROM schema_migrations ORDER BY 1"
    ).fetchall()
    assert rows == [(m.version, m.name, m.sha256) for m in discover()]
    with pytest.raises(MigrationError, match="edited after it was applied"):
        migrate(db.conn, [Migration(1, "terminology", "SELECT 1")])


# traces: AC-11.5.1
@pytest.mark.parametrize("pins", [PINS, V2], ids=["hgnc-v1", "hgnc-v2"])
def test_postgres_and_memory_readers_agree_on_every_concept(
    db: TerminologyDb, pins: dict[str, str]
) -> None:
    pg = PostgresTerminology(db.conn, pins)
    mem = InMemoryTerminology(db.loads, pins)
    assert pg.versions == mem.versions == pins
    from_pg, from_mem = list(pg.iter_concepts()), list(mem.iter_concepts())
    assert from_pg == from_mem and len(from_pg) >= 20
    for concept in from_mem:
        assert pg.get(concept.concept_id) == concept
    for text in ("k-ras", "AMG 510", "nsclc", "ras1", "benign tumors", "nothing"):
        assert pg.find(text) == mem.find(text)
        assert pg.find(text, scopes=("exact", "related")) == mem.find(
            text, scopes=("exact", "related")
        )
    for db_name, ident in (
        ("MESH", "D002289"),
        ("NCBIGene", "3845"),
        ("NCBIGene", "0"),
    ):
        assert pg.by_xref(db_name, ident) == mem.by_xref(db_name, ident)
    for cid in ("MONDO:0099999", "HGNC:99001", "HGNC:6407", "HGNC:0"):
        assert pg.resolve(cid) == mem.resolve(cid)
    # the stored xref qualifier survives the round trip (H1)
    for cid, qualifier in (
        ("MONDO:0005233", "MONDO:equivalentTo"),
        ("MONDO:0100001", "MONDO:relatedTo"),
    ):
        for reader in (pg, mem):
            got = reader.get(cid)
            assert got is not None
            assert {x.qualifier for x in got.xrefs if x.db == "MESH"} == {qualifier}


# traces: AC-11.5.1
def test_a_pinned_version_returns_id_name_synonyms_hierarchy_xrefs_and_orthologs(
    db: TerminologyDb,
) -> None:
    pg = PostgresTerminology(db.conn, PINS)
    kras = pg.get("HGNC:6407")
    assert kras is not None
    assert (kras.preferred_name, kras.vocab_version, kras.species_taxid) == (
        "KRAS",
        "2026-10-01",
        9606,
    )
    assert "RASK2" in kras.exact_synonyms
    assert ("UniProt", "P01116") in {(x.db, x.id) for x in kras.xrefs}
    assert kras.orthologs == ("NCBIGene:16653", "NCBIGene:24525")  # mouse, rat
    mouse = pg.get("NCBIGene:16653")
    assert mouse is not None and mouse.species_taxid == 10090
    assert mouse.orthologs == ("HGNC:6407",)
    nsclc, lung = pg.get("MONDO:0005233"), pg.get("MONDO:0008903")
    assert nsclc is not None and nsclc.parents == ("MONDO:0008903",)
    assert lung is not None and lung.children == ("MONDO:0005233",)
    assert lung.parents == ("MONDO:0004992",)
    # obsolete IDs say what replaced them
    gene = pg.resolve("HGNC:99001")
    assert gene is not None and gene.concept_id == "HGNC:6407"


# traces: AC-11.5.1
def test_two_versions_of_a_vocabulary_are_both_stored_and_pinning_chooses(
    db: TerminologyDb,
) -> None:
    old, new = PostgresTerminology(db.conn, PINS), PostgresTerminology(db.conn, V2)
    a, b = old.get("HGNC:6407"), new.get("HGNC:6407")
    assert a is not None and b is not None
    assert "RASK2" in a.exact_synonyms and "RASK2" not in b.exact_synonyms
    assert "KRAS4B" in b.exact_synonyms and "KRAS4B" not in a.exact_synonyms
    assert old.get("HGNC:99001") is not None and new.get("HGNC:99001") is None
    counts = dict(
        db.conn.execute(
            "SELECT version, concept_count FROM vocabulary_load WHERE vocab = 'hgnc'"
        ).fetchall()
    )
    assert counts == {"2026-10-01": 5, "2026-11-01": 4}


# traces: AC-11.5.1
def test_the_bronze_object_of_every_load_is_recorded(db: TerminologyDb) -> None:
    rows = dict(
        (v, (k, s))
        for v, k, s in db.conn.execute(
            "SELECT vocab || '@' || version, bronze_key, source_sha256 FROM vocabulary_load"
        ).fetchall()
    )
    for load in db.loads:
        assert rows[f"{load.vocab}@{load.version}"] == (
            load.bronze_key,
            load.source_sha256,
        )
    assert str(rows["hgnc@2026-10-01"][0]).startswith("bronze/hgnc/")
    assert rows["ncbi_gene@2026-12-01"][0] is None  # two files, no single object


# traces: AC-11.5.1
def test_an_unloaded_pin_is_refused_and_an_unpinned_vocabulary_is_invisible(
    db: TerminologyDb,
) -> None:
    with pytest.raises(UnknownVersion, match="hgnc@1999-01-01"):
        PostgresTerminology(db.conn, {"hgnc": "1999-01-01"})
    only = PostgresTerminology(db.conn, {"mondo": "2026-12-01"})
    assert only.get("HGNC:6407") is None
    assert {c.vocab for c in only.iter_concepts()} == {"mondo"}


# traces: AC-11.5.1
def test_loading_again_is_a_no_op_and_different_bytes_for_a_version_conflict(
    db: TerminologyDb,
) -> None:
    load = next(
        ld for ld in db.loads if (ld.vocab, ld.version) == ("mondo", "2026-12-01")
    )
    before = db.conn.execute("SELECT count(*) FROM concept").fetchone()
    assert store_vocabulary(db.conn, load) is False
    with pytest.raises(VersionConflict):
        store_vocabulary(db.conn, replace(load, source_sha256="1" * 64))
    assert db.conn.execute("SELECT count(*) FROM concept").fetchone() == before


# traces: AC-11.5.2
def test_the_ambiguity_table_is_stored_and_read_back_like_the_in_memory_one(
    db: TerminologyDb,
) -> None:
    pg = PostgresTerminology(db.conn, PINS, ambiguity_set=db.export.set_id)
    mem = InMemoryTerminology(db.loads, PINS, ambiguities=db.export.ambiguities)
    assert db.export.ambiguities  # RAS1 on HRAS and NRAS
    for form in ("RAS1", "ras1", "  Ras1 ", "kras", "nothing"):
        assert pg.candidates(form) == mem.candidates(form)
    found = pg.candidates("ras1")
    assert [(c.candidate_id, c.vocab, c.species_taxid) for c in found] == [
        ("HGNC:5173", "hgnc", 9606),
        ("HGNC:7989", "hgnc", 9606),
    ]
    # another set (here: with an override that settles the form) has its own rows
    assert PostgresTerminology(db.conn, PINS).candidates("ras1") == ()
    other = PostgresTerminology(db.conn, PINS, ambiguity_set="0" * 16)
    assert other.candidates("ras1") == ()
    # the synonym file generated from Postgres equals the one from memory
    from_pg = export_synonyms(PostgresTerminology(db.conn, PINS))
    assert from_pg.text() == db.export.text()
