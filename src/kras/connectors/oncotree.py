"""OncoTree release resolution and gated download (WU23, AC-0.7.1, AC-0.7.2).

``resolve_release`` reads the small ``/api/versions`` reply (capped at 1 MiB) and returns the
immutable dated twin of ``oncotree_latest_stable``. ``fetch_release`` downloads
``/api/tumorTypes?version=<twin>`` through the WU16 ``Downloader`` in its opt-in cap mode (the API
sends neither ``Content-Length`` nor an md5), as ``oncotree/oncotree_tumor_types_<D>.json``.

The only host is ``oncotree.mskcc.org``. ``fetch_release`` checks the URL against ``ALLOWED_HOSTS``
itself, and ``build_fetch_clients`` builds the transport with exactly that allowlist, so a redirect
cannot leave the host either. Use ``build_fetch_clients`` to wire a ``Downloader``: a transport
with a wider allowlist would let a redirect leave the host. No OncoKB host is reachable and no
OncoKB content is fetched.

The downloaded file is parsed only in the sandbox. The one JSON document parsed on the host is
the capped ``/api/versions`` reply. Importing this module, or building the clients, starts no
network activity.
"""

from __future__ import annotations

import http.client
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from kras.connectors.fetch import (
    DEFAULT_CHUNK,
    Downloader,
    FetchError,
    Transport,
    UrllibTransport,
    check_url,
    require_mounted_volume,
)
from kras.connectors.oncotree_canonical import (
    TUMOR_TYPES_CAP,
    no_duplicate_keys,
    refuse_constant,
)

__all__ = [
    "ALLOWED_HOSTS",
    "API_BASE",
    "ONCOTREE_HOST",
    "TUMOR_TYPES_CAP",
    "VERSIONS_CAP",
    "OncotreeRelease",
    "build_fetch_clients",
    "fetch_release",
    "resolve_release",
]

ONCOTREE_HOST = "oncotree.mskcc.org"
ALLOWED_HOSTS = frozenset({ONCOTREE_HOST})
API_BASE = "https://oncotree.mskcc.org/api"
VERSIONS_CAP = 1 * 1024 * 1024
STABLE = "oncotree_latest_stable"
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_TWIN = re.compile(r"oncotree_[0-9]{4}_[0-9]{2}_[0-9]{2}")


def _twin_name(release_date: str) -> str:
    return "oncotree_" + release_date.replace("-", "_")


def _valid_date(value: str) -> bool:
    if _DATE.fullmatch(value) is None:
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


@dataclass(frozen=True)
class OncotreeRelease:
    """A release date and its dated API identifier; they must agree."""

    release_date: str
    api_identifier: str

    def __post_init__(self) -> None:
        if not _valid_date(self.release_date):
            raise ValueError(f"bad release date {self.release_date!r}")
        if self.api_identifier != _twin_name(self.release_date):
            raise ValueError(
                f"api identifier {self.api_identifier!r} does not match release date "
                f"{self.release_date!r}"
            )


def _read_capped(transport: Transport, url: str) -> bytes:
    response = transport.get(url, {})
    try:
        if response.status != 200:  # noqa: PLR2004
            raise FetchError(f"{url} returned status {response.status}")
        chunks: list[bytes] = []
        total = 0
        try:
            while True:
                chunk = response.read(min(DEFAULT_CHUNK, VERSIONS_CAP + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if total > VERSIONS_CAP:
                    raise FetchError(f"{url}: reply exceeds {VERSIONS_CAP} bytes")
        except (http.client.HTTPException, OSError) as exc:
            raise FetchError(f"{url}: read failed ({type(exc).__name__})") from exc
        return b"".join(chunks)
    finally:
        response.close()


def _parse_versions(body: bytes) -> list[Any]:
    try:
        doc = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=no_duplicate_keys,
            parse_constant=refuse_constant,
        )
    except (ValueError, RecursionError) as exc:  # includes UnicodeDecodeError
        raise FetchError(f"/api/versions is not acceptable JSON: {exc}") from exc
    if not isinstance(doc, list):
        raise FetchError("/api/versions is not a JSON list")
    if not all(isinstance(e, dict) for e in doc):
        raise FetchError("/api/versions has an entry that is not an object")
    return doc


# traces: AC-0.7.2
def resolve_release(transport: Transport) -> OncotreeRelease:
    """The dated release that ``oncotree_latest_stable`` points to (see the design, Approach 1).

    Raises ``FetchError`` for any reply that is not exactly as specified; nothing is retried.
    """
    url = check_url(f"{API_BASE}/versions", ALLOWED_HOSTS)
    entries = _parse_versions(_read_capped(transport, url))
    stable = [e for e in entries if e.get("api_identifier") == STABLE]
    if len(stable) != 1:
        raise FetchError(f"expected one {STABLE} entry, found {len(stable)}")
    entry = stable[0]
    if entry.get("visible") is not True:
        raise FetchError(f"{STABLE} is not visible")
    stable_date = entry.get("release_date")
    if not isinstance(stable_date, str) or not _valid_date(stable_date):
        raise FetchError(f"{STABLE} has no valid release_date")
    twins = []
    for e in entries:
        ident = e.get("api_identifier")
        if not isinstance(ident, str) or _TWIN.fullmatch(ident) is None:
            continue  # development, candidate and legacy entries are not checked
        twin_date = e.get("release_date")
        if not isinstance(twin_date, str):
            raise FetchError(f"{ident} has no string release_date")
        if twin_date == stable_date:
            twins.append(ident)
    if len(twins) != 1:
        raise FetchError(
            f"expected one dated release for {stable_date}, found {len(twins)}"
        )
    if twins[0] != _twin_name(stable_date):
        raise FetchError(
            f"dated release {twins[0]!r} does not match release date {stable_date}"
        )
    return OncotreeRelease(stable_date, twins[0])


# traces: AC-0.7.1, AC-0.7.2
def fetch_release(downloader: Downloader, release: OncotreeRelease) -> Path:
    """Download the dated release to ``oncotree/oncotree_tumor_types_<D>.json`` (cap mode)."""
    url = f"{API_BASE}/tumorTypes?version={release.api_identifier}"
    # before the Downloader, whatever its own allowlist is
    check_url(url, ALLOWED_HOSTS)
    return downloader.download(
        url,
        "oncotree",
        f"oncotree_tumor_types_{release.release_date}.json",
        unverified_length_cap=TUMOR_TYPES_CAP,
    )


# traces: AC-0.7.1
def build_fetch_clients(
    raw_dir: Path,
    *,
    mount_check: Callable[[Path], Path] = require_mounted_volume,
    timeout: float = 60.0,
    transport_factory: Callable[..., Transport] = UrllibTransport,
) -> tuple[Transport, Downloader]:
    """The supported wiring: a transport and a Downloader that both allow only OncoTree."""
    transport = transport_factory(ALLOWED_HOSTS, timeout=timeout)
    downloader = Downloader(
        transport, raw_dir, allowed_hosts=ALLOWED_HOSTS, mount_check=mount_check
    )
    return transport, downloader
