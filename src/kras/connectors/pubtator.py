"""PubTator 3 bulk annotation files: Bronze and fetch records.

PubTator 3 (NCBI) publishes pre-computed gene, chemical, disease and variant annotations as
bulk files (tab-separated, usually gzip). WU16 stores them exactly as received and records the
release; the annotations are read by the selection path in WU18 (Path 1), not here, so there
is no parse stage and nothing is parsed on the host.

The release label has no standard place inside the files, so the caller gives it
(``release="2026-11"``, from the download index or the file's ``Last-Modified``); a PubTator
file without a release is refused, because the manifest header must name it (AC-10.1.15).
The PubTator files are far above the object-store size rule of ``kras.connectors.bronze``, so
they are recorded with ``storage: "share"`` (checksum and path, bytes stay on the raw share).
"""

from __future__ import annotations

import re
from typing import Any

from kras.connectors.bronze import SourceConnector, SourceFile

SOURCE = "pubtator"
_RELEASE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


class PubtatorConnector(SourceConnector):
    """Bronze stage for PubTator bulk files."""

    source = SOURCE
    license_tag = "public"  # design source table: "Public"
    kinds = frozenset({"bulk"})

    def identifiers(self, f: SourceFile) -> dict[str, Any]:
        if f.release is None or not _RELEASE.fullmatch(f.release):
            raise ValueError("a PubTator file needs a release label such as '2026-11'")
        return {"pubtator_release": f.release}
