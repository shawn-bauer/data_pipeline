"""The generated synonym file works in a real OpenSearch ``synonym_graph`` filter (AC-11.5.2).

A test-only index (not the A1 index, which WU10 owns) uses ``analysis/kras_synonyms.txt`` in a
search-time analyzer. The file generated from the Postgres terminology service is copied into
the running container with ``docker cp`` and picked up with
``_plugins/_refresh_search_analyzers``. The compose file is untouched.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from kras.terminology.service import PostgresTerminology
from kras.terminology.synonyms import SynonymOverride, export_synonyms
from tests.integration.conftest import Stack
from tests.integration.terminology.conftest import OpenSearch, TerminologyDb
from tests.support.terminology_files import PINS

pytestmark = pytest.mark.integration

INDEX = "kras-synonym-test"
CONFIG_DIR = "/usr/share/opensearch/config"
SETTINGS: dict[str, Any] = {
    "settings": {
        "index": {"number_of_shards": 1, "number_of_replicas": 0},
        "analysis": {
            "filter": {
                "syn": {
                    "type": "synonym_graph",
                    "synonyms_path": "analysis/kras_synonyms.txt",
                    "updateable": True,
                }
            },
            "analyzer": {
                "index_plain": {"tokenizer": "standard", "filter": ["lowercase"]},
                # No word-splitting filter in front of the synonym filter (design A1 v0.2).
                "search_syn": {"tokenizer": "standard", "filter": ["lowercase", "syn"]},
            },
        },
    },
    "mappings": {
        "properties": {
            "text": {
                "type": "text",
                "analyzer": "index_plain",
                "search_analyzer": "search_syn",
            }
        }
    },
}


def copy_into_container(stack: Stack, directory: Path, text: str) -> None:
    """Write ``text`` as ``analysis/kras_synonyms.txt`` in the container's config directory.
    ``docker cp`` runs in the daemon (no container capability needed) and creates the files
    root-owned and readable."""
    target = directory / "kras_synonyms.txt"
    target.write_text(text, encoding="utf-8")
    target.chmod(0o644)
    done = subprocess.run(
        [
            "docker",
            "cp",
            str(directory),
            f"{stack.container_id('opensearch')}:{CONFIG_DIR}",
        ],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def tokens(os_: OpenSearch, text: str) -> list[str]:
    status, body = os_.call(
        "POST", f"/{INDEX}/_analyze", {"analyzer": "search_syn", "text": text}
    )
    assert status == 200, body
    return [t["token"] for t in body["tokens"]]


@pytest.fixture(scope="module")
def index(
    stack: Stack,
    opensearch: OpenSearch,
    db: TerminologyDb,
    tmp_path_factory: pytest.TempPathFactory,
) -> Any:
    directory = tmp_path_factory.mktemp("os") / "analysis"
    directory.mkdir()
    directory.chmod(0o755)
    export = export_synonyms(PostgresTerminology(db.conn, PINS))
    copy_into_container(stack, directory, export.text())
    opensearch.call("DELETE", f"/{INDEX}")
    status, body = opensearch.call("PUT", f"/{INDEX}", SETTINGS)
    assert status == 200, body
    yield {"directory": directory, "export": export}
    opensearch.call("DELETE", f"/{INDEX}")


# traces: AC-11.5.2
def test_same_id_forms_expand_to_each_other(opensearch: OpenSearch, index: Any) -> None:
    # the standard tokenizer reads "AMG-510" as "amg 510"
    got = set(tokens(opensearch, "AMG-510"))
    assert {"sotorasib", "lumakras", "lumykras"} <= got
    assert {"kras", "ki", "rask2"} <= set(tokens(opensearch, "K-RAS"))  # human aliases
    # mouse Kras rolled up to the human gene: its own alias reaches the human symbol, and back
    assert "kras" in tokens(opensearch, "c-Ki-ras")
    assert "ki" in tokens(opensearch, "RASK2") and "c" in tokens(opensearch, "RASK2")
    # MeSH entry terms rolled up to the MONDO concept
    mondo = set(tokens(opensearch, "malignant neoplasm"))
    assert {"cancer", "malignancy", "neoplasms"} <= mondo


# traces: AC-11.5.2
def test_a_comma_inside_a_form_survives_the_synonym_parser(
    opensearch: OpenSearch, index: Any
) -> None:
    # "carcinomas\, non-small-cell lung" is one form of the NSCLC line ...
    assert "nsclc" in tokens(opensearch, "Carcinomas, Non-Small-Cell Lung")
    # ... and was not split at the comma into the loose words "carcinomas" and "non-small-cell lung"
    assert tokens(opensearch, "carcinomas") == ["carcinomas"]


# traces: AC-11.5.2
def test_parents_and_children_are_not_synonyms_of_each_other(
    opensearch: OpenSearch, index: Any
) -> None:
    child = set(tokens(opensearch, "NSCLC"))
    assert {"carcinoma", "nsclc"} <= child
    # the parent lines' words
    assert child.isdisjoint({"pulmonary", "neoplasms", "malignancy"})
    parent = set(tokens(opensearch, "lung neoplasm"))
    assert {"pulmonary", "neoplasms"} <= parent
    assert parent.isdisjoint({"nsclc", "carcinoma", "adenocarcinoma"})  # child's words
    # related, broad and narrow terms of the vocabularies are not in the file at all
    assert tokens(opensearch, "lung adenocarcinoma") == ["lung", "adenocarcinoma"]
    assert tokens(opensearch, "benign tumors") == ["benign", "tumors"]


# traces: AC-11.5.2
def test_an_ambiguous_form_is_not_expanded(opensearch: OpenSearch, index: Any) -> None:
    assert tokens(opensearch, "RAS1") == ["ras1"]  # an alias of both HRAS and NRAS
    assert index["export"].ambiguities  # kept for entity linking, not for the analyzer


# traces: AC-11.5.2
def test_an_override_changes_the_file_and_a_refresh_picks_it_up_without_reindexing(
    stack: Stack, opensearch: OpenSearch, db: TerminologyDb, index: Any
) -> None:
    ov = SynonymOverride(
        "resolve", "ras1", "HGNC:7989", 0, "NRAS wins", "owner", "2026-12-10"
    )
    export = export_synonyms(PostgresTerminology(db.conn, PINS), overrides=[ov])
    assert export.overrides[0].applied
    copy_into_container(stack, index["directory"], export.text())
    status, body = opensearch.call(
        "POST", f"/_plugins/_refresh_search_analyzers/{INDEX}"
    )
    assert status == 200, body
    assert {"ras1", "nras", "n", "nras1"} <= set(tokens(opensearch, "RAS1"))
    assert "hras1" not in tokens(opensearch, "RAS1")  # HRAS does not get it
