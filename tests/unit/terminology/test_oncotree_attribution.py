"""The CC BY 4.0 attribution and release provenance on every OncoTree output (WU23)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from kras.connectors.bronze import read_fetch_records
from kras.runner import InMemoryObjectStore
from kras.terminology.loader import OncotreeConnector
from kras.terminology.model import VocabularyLoad
from kras.terminology.oncotree import (
    ONCOTREE_ATTRIBUTION,
    OncotreeLinkSet,
    build_oncotree_links,
    provenance_from_fetch_records,
    vocabulary_attribution,
)
from kras.terminology.service import InMemoryTerminology
from tests.support.terminology_files import (
    ONCOTREE_DIGEST,
    ONCOTREE_PINS,
    build_oncotree_loads,
)

LITERAL = {
    "credit": "OncoTree, Memorial Sloan Kettering Cancer Center (MSK)",
    "data_url": "https://oncotree.mskcc.org",
    "license": "CC BY 4.0",
    "license_url": "https://creativecommons.org/licenses/by/4.0/",
    "license_source": (
        "cBioPortal/oncotree GitHub repository (README 'License', LICENSE.md), "
        "checked 2026-12-10; oncotree.mskcc.org and its API state no license"
    ),
    "modifications": (
        "Codes prefixed ONCOTREE:; NCIt and UMLS references normalised; retired codes "
        "derived from precursors, history and revocations; MONDO links computed by this "
        "project and not part of OncoTree."
    ),
}
PROVENANCE_KEYS = {
    "attribution",
    "release_date",
    "api_identifier",
    "source_sha256",
    "canonical_sha256",
    "oncotree_version",
    "mondo_version",
}


@pytest.fixture(scope="module")
def built(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[list[VocabularyLoad], InMemoryObjectStore]:
    return build_oncotree_loads(tmp_path_factory.mktemp("raw"))


@pytest.fixture(scope="module")
def link_set(
    built: tuple[list[VocabularyLoad], InMemoryObjectStore],
) -> OncotreeLinkSet:
    records = read_fetch_records(built[1], "oncotree")
    prov = provenance_from_fetch_records(records, "2026-11-20", "2026-12-05")
    return build_oncotree_links(InMemoryTerminology(built[0], ONCOTREE_PINS), prov)


def test_the_attribution_literal_is_pinned() -> None:
    # traces: AC-0.7.1
    assert vars(ONCOTREE_ATTRIBUTION) == LITERAL


def test_the_connector_is_cc_by_and_named_oncotree() -> None:
    # traces: AC-0.7.1
    assert OncotreeConnector.source == "oncotree"
    assert OncotreeConnector.license_tag == "CC-BY"
    assert OncotreeConnector.kinds == frozenset({"tumor_types"})


def test_vocabulary_attribution_returns_the_record_for_oncotree_only() -> None:
    # traces: AC-0.7.9
    assert vocabulary_attribution("oncotree") == ONCOTREE_ATTRIBUTION
    for other in ("mondo", "hgnc", "mesh", "ONCOTREE", ""):
        assert vocabulary_attribution(other) is None


def test_the_bronze_record_carries_the_license_tag_and_identifiers(
    built: tuple[list[VocabularyLoad], InMemoryObjectStore],
) -> None:
    # traces: AC-0.7.1, AC-0.7.2
    (rec,) = read_fetch_records(built[1], "oncotree")
    assert rec["license_tag"] == "CC-BY"
    assert rec["storage"] == "object"
    assert rec["identifiers"] == {
        "version": "2026-11-20",
        "api_identifier": "oncotree_2026_11_20",
        "canonical_sha256": ONCOTREE_DIGEST,
    }


def test_every_artifact_embeds_the_attribution_and_the_release_provenance(
    link_set: OncotreeLinkSet,
    built: tuple[list[VocabularyLoad], InMemoryObjectStore],
) -> None:
    # traces: AC-0.7.7, AC-0.7.9
    (rec,) = read_fetch_records(built[1], "oncotree")
    artifacts = link_set.artifacts()
    assert set(artifacts) == {
        "oncotree_mondo_links",
        "oncotree_unlinked",
        "oncotree_retired",
    }
    for name, data in artifacts.items():
        doc: dict[str, Any] = json.loads(data)
        assert set(doc) == {"provenance", "rows"}, name
        prov = doc["provenance"]
        assert set(prov) == PROVENANCE_KEYS, name
        assert prov["attribution"] == LITERAL, name
        assert prov["release_date"] == "2026-11-20", name
        assert prov["api_identifier"] == "oncotree_2026_11_20", name
        assert prov["source_sha256"] == rec["sha256"], name
        assert prov["canonical_sha256"] == ONCOTREE_DIGEST, name
        assert prov["oncotree_version"] == "2026-11-20", name
        assert prov["mondo_version"] == "2026-12-05", name
        assert doc["rows"], name


def test_the_raw_and_canonical_sha_are_different_values(
    link_set: OncotreeLinkSet,
) -> None:
    # traces: AC-0.7.9
    p = link_set.provenance
    assert p.source_sha256 != p.canonical_sha256


def test_no_artifact_mentions_oncokb(link_set: OncotreeLinkSet) -> None:
    # traces: AC-0.7.1
    for data in link_set.artifacts().values():
        assert b"oncokb" not in data.lower()


def test_provenance_cannot_be_built_without_a_fetch_record() -> None:
    # traces: AC-0.7.9
    with pytest.raises(ValueError, match="no oncotree fetch record"):
        provenance_from_fetch_records([], "2026-11-20", "2026-12-05")
