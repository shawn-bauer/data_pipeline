"""Real-stack fixtures for the terminology tests: Postgres with the migrated terminology tables
and a small OpenSearch client.

Postgres: the tests connect as the stack's own database user (``POSTGRES_USER=kras``, database
``kras``) with the per-run random password the ``stack`` fixture generated; nothing is created
outside the stack's init pattern and the whole database goes away with the stack's volumes.
The application role, FORCE RLS and the like belong to WU6.
"""

from __future__ import annotations

import base64
import http.client
import json
import ssl
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pytest

from kras.db.migrations import migrate
from kras.terminology.model import VocabularyLoad
from kras.terminology.service import (
    InMemoryTerminology,
    store_ambiguities,
    store_vocabulary,
)
from kras.terminology.synonyms import SynonymExport, export_synonyms
from tests.integration.conftest import Stack
from tests.support.terminology_files import HGNC_V1, HGNC_V2, PINS, build_loads


@dataclass(frozen=True)
class TerminologyDb:
    conn: psycopg.Connection[Any]
    loads: list[VocabularyLoad]
    export: SynonymExport  # of PINS, no overrides; its ambiguity table is stored
    memory: InMemoryTerminology


@pytest.fixture(scope="session")
def db(
    stack: Stack, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[TerminologyDb]:
    raw = tmp_path_factory.mktemp("terminology-raw")
    loads, _ = build_loads(raw, hgnc_files=(HGNC_V1, HGNC_V2))
    memory = InMemoryTerminology(loads, PINS)
    export = export_synonyms(memory)
    with psycopg.connect(
        host="127.0.0.1",
        port=stack.ports["postgres"],
        dbname="kras",
        user="kras",
        password=stack.env["POSTGRES_PASSWORD"],
        autocommit=True,
        connect_timeout=30,
    ) as conn:
        migrate(conn)
        for load in loads:
            store_vocabulary(conn, load)
        store_ambiguities(conn, export.set_id, export.ambiguities)
        yield TerminologyDb(conn, loads, export, memory)


class OpenSearch:
    """Just enough of the REST API over the stack's TLS port (stdlib, verified against the
    stack's CA)."""

    def __init__(self, stack: Stack) -> None:
        self._port = stack.ports["opensearch"]
        self._ctx = ssl.create_default_context(cafile=str(stack.ca_file))
        token = "admin:" + stack.env["OPENSEARCH_ADMIN_PASSWORD"]
        self._auth = "Basic " + base64.b64encode(token.encode()).decode()

    def call(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPSConnection(
            "localhost", self._port, context=self._ctx, timeout=60
        )
        headers = {"Authorization": self._auth, "Content-Type": "application/json"}
        try:
            conn.request(
                method,
                path,
                body=None if body is None else json.dumps(body),
                headers=headers,
            )
            resp = conn.getresponse()
            raw = resp.read()
            return resp.status, json.loads(raw) if raw else {}
        finally:
            conn.close()


@pytest.fixture(scope="session")
def opensearch(stack: Stack) -> OpenSearch:
    return OpenSearch(stack)


@pytest.fixture
def synonym_dir(tmp_path: Path) -> Path:
    """A local ``analysis`` directory, world-readable so the OpenSearch user can read the file
    after ``docker cp`` (which creates it root-owned)."""
    path = tmp_path / "analysis"
    path.mkdir()
    path.chmod(0o755)
    return path
