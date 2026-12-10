"""Download layer: HTTPS only, verified, resumable, onto the mounted share (WU16).

Rules, each enforced in code and tested:

* HTTPS only, certificate verification always on (``ssl.create_default_context()``; there is
  no switch to turn it off. Behind a corporate TLS proxy point ``SSL_CERT_FILE`` at the CA
  bundle). Redirects are followed only to URLs that pass the same checks (HTTPS, allowed host),
  so a redirect cannot downgrade or leave the allowlist. No credentials in URLs.
* Only hosts on an explicit allowlist (``allowed_hosts``, passed by the caller; the connectors
  never download by themselves).
* Raw downloads go to ``operations.raw_download_path`` and archives to
  ``operations.archive_path`` (owner decision 2026-12-05: the NAS share). The download is
  refused unless the share is really mounted there, so data never lands in an empty local
  mount point (``require_mounted_volume``).
* A partial file is kept as ``<name>.part`` and resumed with an HTTP ``Range`` request, but
  only when the bytes on disk can be tied to the remote file. The strong ``ETag`` (else the
  ``Last-Modified``) of the response that started the download is stored in
  ``<name>.part.validator`` and sent back as ``If-Range``: a remote file that changed in
  between answers 200 with the whole new body, which restarts the file from byte 0 (two
  versions are never joined). A partial file with no stored validator is resumed only when a
  checksum is known (the md5 then catches a splice); with neither, it is restarted from 0.
  A server that ignores the range also restarts the file.
* A ``206`` is trusted only when it provably continues the bytes on disk. It must answer a
  request that sent a ``Range`` (else refused). Its ``Content-Range`` must be exactly
  ``bytes <start>-<end>/<total>`` (total may be ``*``) with ``start`` equal to the offset
  requested, ``end >= start``, ``end + 1 == total`` when the total is known, and
  ``Content-Length`` (when present) equal to ``end - start + 1``; otherwise ``FetchError``
  and the partial file is left untouched. When a validator was stored and sent as
  ``If-Range``, the 206 must carry the same strong ``ETag`` (or the same ``Last-Modified``,
  when that was the stored validator); a missing or different one means the server ignored
  ``If-Range`` on a changed file, so the partial file is discarded and the download restarts
  from byte 0 (once; a second such answer is an error). Guarantees: WITH a checksum the
  finished file is the published file (the md5 covers every byte, including the old ones).
  WITHOUT one, bytes are joined only under a matching stored validator, and the body length
  is checked against ``Content-Length``; that is as strong as the remote's ETag or
  Last-Modified, and no stronger (there is no end-to-end digest).
* When a checksum is known (an explicit ``md5=``, or the source's ``.md5`` file, as PubMed
  publishes) the finished file must match it or it is deleted and ``IntegrityError`` is
  raised. Without a checksum the only check is the body length, so a response with neither an
  md5 nor a ``Content-Length`` (for example chunked) is refused as unverifiable and its
  partial file deleted. The file only gets its final name after it is complete and verified
  (atomic rename), so a final-named file is always whole. The md5 of a verified file is
  written next to it as ``<name>.md5`` for ``describe_file``.
* ``raw/<source>``, the ``.part`` file and the final file must not be symbolic links (a link
  could send the write, or the "already downloaded" answer, somewhere else).
* The transport is injected (``Transport``), so tests never touch the network.
* Opt-in cap mode (``unverified_length_cap=N``, WU23, used by ``kras.connectors.oncotree`` only):
  for a source that sends neither a checksum nor a ``Content-Length``, a body that ends within
  ``N`` bytes is accepted without an end-to-end check. It is the only way to get past the
  "unverifiable download" refusal above and it is off by default. Cap mode never resumes (no
  ``Range``, no validator, status 200 only), reads at most ``N + 1`` bytes, deletes the ``.part``
  file on every failure, and holds a non-blocking ``flock`` on ``<name>.lock`` so that two
  downloads of one file cannot interleave. It cannot be combined with ``md5``/``md5_url``.

No download is started by importing this module or by building a ``Downloader``.
"""

from __future__ import annotations

import fcntl
import hashlib
import http.client
import logging
import os
import re
import ssl
import urllib.error
import urllib.request
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, cast
from urllib.parse import urlsplit

from kras.config.types import LoadedConfig
from kras.connectors.bronze import IntegrityError
from kras.runner.objectstore import safe_name

log = logging.getLogger(__name__)

VOLUMES_ROOT = Path("/Volumes")
DEFAULT_CHUNK = 1024 * 1024
MD5_SIDECAR_CAP = 4096
_MIN_PARTS = 2  # a volume and a folder inside it
_MD5 = re.compile(r"[0-9a-fA-F]{32}")
# Not str.isdigit(): that accepts "\xb2" and other scripts, and int() then raises ValueError.
_DIGITS = re.compile(r"[0-9]+")
_CONTENT_RANGE = re.compile(r"bytes ([0-9]+)-([0-9]+)/([0-9]+|\*)")
_OK, _PARTIAL, _RANGE_NOT_SATISFIABLE = 200, 206, 416
_VALIDATOR_CAP = 256
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


class FetchError(Exception):
    """A download was refused or failed."""


class _RestartDownload(Exception):
    """Internal: the partial file cannot be continued; discard it and start from byte 0."""


class MountError(FetchError):
    """The configured storage path is not on a mounted volume."""


class InsecureUrl(FetchError):
    """The URL is not an acceptable HTTPS URL on an allowed host."""


# --------------------------------------------------------------------------------------------
# Storage location and mount check
# --------------------------------------------------------------------------------------------


def require_mounted_volume(
    path: Path,
    *,
    volumes_root: Path = VOLUMES_ROOT,
    is_mount: Callable[[Path], bool] = os.path.ismount,
) -> Path:
    """Return ``path`` if it is inside a volume that is really mounted, else raise ``MountError``.

    The path must be ``<volumes_root>/<volume>/<folder>/...`` (``/Volumes/home/pipeline_storage/raw``):
    ``<volumes_root>/<volume>`` must be a mount point (``os.path.ismount``: its device differs
    from its parent's, which an unmounted, empty mount-point directory never satisfies) and not a
    symlink, and no directory below it may be a symlink (a link to local disk would defeat the
    check). The folder chain below the volume may be missing only at its last component, which
    ``ensure_dir`` creates.
    """
    candidate = Path(os.path.abspath(path))
    try:
        relative = candidate.relative_to(volumes_root)
    except ValueError:
        raise MountError(
            f"{path} is not under {volumes_root}; refusing to use it"
        ) from None
    if len(relative.parts) < _MIN_PARTS:
        raise MountError(
            f"{path} must be a folder inside a mounted volume, not the volume itself"
        )
    root = volumes_root / relative.parts[0]
    if root.is_symlink() or not is_mount(root):
        raise MountError(
            f"{root} is not a mounted volume (is the share connected?); "
            f"refusing to write {path} to local disk"
        )
    current = root
    parts = relative.parts[1:]
    for index, part in enumerate(parts):
        current = current / part
        if current.is_symlink():
            raise MountError(f"{current} is a symbolic link; refusing to follow it")
        if not current.exists():
            if index != len(parts) - 1:
                raise MountError(f"{current.parent} does not exist on the share")
            break
    return candidate


def ensure_dir(
    path: Path,
    *,
    mount_check: Callable[[Path], Path] = require_mounted_volume,
) -> Path:
    """Check the mount, then create the last component of ``path`` if it is missing."""
    checked = mount_check(path)
    checked.mkdir(exist_ok=True)
    return checked


@dataclass(frozen=True)
class StorageLocations:
    """The raw-download and archive folders from configuration."""

    raw: Path
    archive: Path

    @classmethod
    def from_config(cls, cfg: LoadedConfig) -> StorageLocations:
        return cls(
            raw=Path(str(cfg.get("operations.raw_download_path"))),
            archive=Path(str(cfg.get("operations.archive_path"))),
        )


# --------------------------------------------------------------------------------------------
# Transport
# --------------------------------------------------------------------------------------------


class Response(Protocol):
    @property
    def status(self) -> int: ...

    @property
    def headers(self) -> Mapping[str, str]:  # keys lower-cased
        ...

    def read(self, size: int, /) -> bytes: ...

    def close(self) -> None: ...


class Transport(Protocol):
    """Boundary: one HTTP GET. Implementations must not follow redirects off ``check_url``."""

    def get(self, url: str, headers: Mapping[str, str]) -> Response: ...


def check_url(url: str, allowed_hosts: Collection[str]) -> str:
    """Accept only ``https://<allowed host>/...`` without credentials or a custom port."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https":
        raise InsecureUrl(f"only https URLs are allowed, got scheme {parts.scheme!r}")
    if not host or host not in {h.lower() for h in allowed_hosts}:
        raise InsecureUrl(f"host {host!r} is not on the download allowlist")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise InsecureUrl("URLs with credentials are refused")
    if parts.port not in (None, 443):
        raise InsecureUrl("only the default HTTPS port is allowed")
    return url


class _HttpResponse:
    def __init__(
        self, inner: urllib.response.addinfourl | urllib.error.HTTPError
    ) -> None:
        self._inner = inner
        self.status = int(inner.status or inner.getcode() or 0)
        self.headers = {k.lower(): v for k, v in inner.headers.items()}

    def read(self, size: int, /) -> bytes:
        return self._inner.read(size)

    def close(self) -> None:
        self._inner.close()


class UrllibTransport:
    """The real transport: urllib over TLS with full verification and checked redirects."""

    def __init__(
        self, allowed_hosts: Collection[str], *, timeout: float = 60.0
    ) -> None:
        self._timeout = timeout
        allowed = frozenset(h.lower() for h in allowed_hosts)

        class _Redirects(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args: Any) -> Any:
                # (req, fp, code, msg, headers, newurl). Raises InsecureUrl: a redirect off
                # https or off the allowlist is not followed.
                check_url(args[5], allowed)
                return super().redirect_request(*args)

        context = (
            ssl.create_default_context()
        )  # verification and hostname check stay on
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPSHandler(context=context), _Redirects()
        )

    def get(self, url: str, headers: Mapping[str, str]) -> Response:
        request = urllib.request.Request(url, headers=dict(headers), method="GET")
        try:
            return _HttpResponse(self._opener.open(request, timeout=self._timeout))
        except (
            urllib.error.HTTPError
        ) as err:  # 4xx/5xx carry a status the caller handles
            return _HttpResponse(err)
        except (urllib.error.URLError, OSError) as exc:
            raise FetchError(f"request failed: {type(exc).__name__}") from exc


# --------------------------------------------------------------------------------------------
# Downloader
# --------------------------------------------------------------------------------------------


class Downloader:
    """Downloads files into ``<raw_dir>/<source>/<name>`` (see the module docstring)."""

    def __init__(
        self,
        transport: Transport,
        raw_dir: Path,
        *,
        allowed_hosts: Collection[str],
        mount_check: Callable[[Path], Path] = require_mounted_volume,
        chunk_size: int = DEFAULT_CHUNK,
    ) -> None:
        if chunk_size < 1:
            raise ValueError("chunk_size must be positive")
        self._transport = transport
        self._raw_dir = raw_dir
        self._allowed = frozenset(allowed_hosts)
        self._mount_check = mount_check
        self._chunk = chunk_size

    def download(
        self,
        url: str,
        source: str,
        name: str,
        *,
        md5: str | None = None,
        md5_url: str | None = None,
        unverified_length_cap: int | None = None,
    ) -> Path:
        """Fetch ``url`` as ``<source>/<name>``; return its path. Skips a file already complete.

        ``md5`` or ``md5_url`` (a small ``.md5`` file next to it) supplies the checksum the
        result must match. Order of checks: URL, mount, then network.

        ``unverified_length_cap`` (default ``None``: the rules above) switches to cap mode, see
        the module docstring. It is a positive ``int`` and excludes ``md5``/``md5_url``
        (``ValueError``).
        """
        check_url(url, self._allowed)
        if md5_url is not None:
            check_url(md5_url, self._allowed)
        if unverified_length_cap is not None:
            _check_cap(unverified_length_cap, md5, md5_url)
        safe_name(source, "source")
        safe_name(name, "file name")
        if unverified_length_cap is not None:
            return self._download_capped(url, source, name, unverified_length_cap)
        raw = ensure_dir(self._raw_dir, mount_check=self._mount_check)
        folder = raw / source
        final = folder / name
        part = folder / (name + ".part")
        # all three, before anything is created, read or written
        for path in (folder, part, final):
            if path.is_symlink():
                raise FetchError(f"{path} is a symbolic link; refusing to follow it")
        folder.mkdir(exist_ok=True)
        if md5 is None and md5_url is not None:
            md5 = self._fetch_md5(md5_url)
        if md5 is not None and not _MD5.fullmatch(md5):
            raise ValueError("md5 must be 32 hex characters")
        expected = md5.lower() if md5 else None
        if final.exists():
            if expected is None or _md5_of(final) == expected:
                log.info("already downloaded: %s/%s", source, name)
                return final
            raise FetchError(
                f"{source}/{name} exists and does not match the published md5; "
                "remove it on purpose to download again"
            )
        self._fetch_into(url, part, expected)
        os.replace(part, final)
        _validator_path(part).unlink(missing_ok=True)
        if expected is not None:
            (folder / (name + ".md5")).write_text(
                f"MD5({name})= {expected}\n", encoding="ascii"
            )
        log.info("downloaded %s/%s", source, name)
        return final

    # traces: AC-0.7.2
    def _download_capped(self, url: str, source: str, name: str, cap: int) -> Path:
        """Cap mode of ``download``: single attempt, locked, bounded, never resumed."""
        raw = ensure_dir(self._raw_dir, mount_check=self._mount_check)
        folder = raw / source
        final = folder / name
        part = folder / (name + ".part")
        lock = folder / (name + ".lock")
        for path in (folder, part, final, lock):
            if path.is_symlink():
                raise FetchError(f"{path} is a symbolic link; refusing to follow it")
        try:
            folder.mkdir(exist_ok=True)
            # O_NOFOLLOW: a symlink planted after the check above fails with ELOOP
            fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError as exc:
            raise FetchError(
                f"cannot open the lock for {source}/{name}: {exc}"
            ) from exc
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise FetchError(
                    f"another download of {source}/{name} is in progress"
                ) from None
            except OSError as exc:
                raise FetchError(f"cannot lock {source}/{name}: {exc}") from exc
            # Under the lock: a second run started after the first finished lands here.
            if final.exists():
                log.info("already downloaded: %s/%s", source, name)
                return final
            _discard(part)
            self._stream_capped(url, part, cap)
            try:
                os.replace(part, final)
            except OSError as exc:
                _discard(part)
                raise FetchError(f"cannot finish {source}/{name}: {exc}") from exc
            log.info("downloaded %s/%s (cap mode)", source, name)
            return final
        finally:
            # The lock file is not unlinked: removing a held lock would let a third process
            # lock a new inode. Closing the descriptor releases the lock.
            os.close(fd)

    def _stream_capped(self, url: str, part: Path, cap: int) -> None:
        """Write the body to ``part`` (at most ``cap`` bytes) or raise ``FetchError``; the
        ``.part`` file and its validator never survive a failure."""
        try:
            response = self._transport.get(url, {})
            try:
                self._write_capped(response, part, cap)
            finally:
                response.close()
        except BaseException:
            _discard(part)
            raise

    def _write_capped(self, response: Response, part: Path, cap: int) -> None:
        if response.status != _OK:
            raise FetchError(f"download failed with status {response.status}")
        length = response.headers.get("content-length")
        declared = int(length) if length and _DIGITS.fullmatch(length) else None
        if declared is not None and declared > cap:
            raise FetchError(f"{part.name}: declared length {declared} exceeds the cap")
        written = 0
        try:
            with part.open("wb") as fh:
                while chunk := response.read(min(self._chunk, cap - written + 1)):
                    written += len(chunk)
                    if written > cap:
                        raise FetchError(
                            f"{part.name}: body exceeds the {cap} byte cap"
                        )
                    fh.write(chunk)
                fh.flush()
                os.fsync(fh.fileno())
        except (http.client.HTTPException, OSError) as exc:
            raise FetchError(
                f"{part.name}: download interrupted ({type(exc).__name__})"
            ) from exc
        if declared is not None and declared != written:
            raise FetchError(
                f"{part.name}: received {written} bytes, expected {declared}"
            )

    def _fetch_md5(self, md5_url: str) -> str:
        response = self._transport.get(md5_url, {})
        try:
            if response.status != _OK:
                raise FetchError(f"md5 file returned status {response.status}")
            body = response.read(MD5_SIDECAR_CAP)
        finally:
            response.close()
        hit = _MD5.search(body.decode("ascii", errors="replace"))
        if hit is None:
            raise FetchError("md5 file does not contain a digest")
        return hit.group().lower()

    def _fetch_into(self, url: str, part: Path, expected_md5: str | None) -> None:
        validator_file = _validator_path(part)
        for attempt in (1, 2):
            offset = part.stat().st_size if part.exists() else 0
            validator = _read_validator(validator_file)
            if offset and validator is None and expected_md5 is None:
                # Nothing ties these bytes to the remote file and nothing would catch a
                # splice of two versions at the end: start again.
                part.unlink()
                offset = 0
            headers: dict[str, str] = {}
            if offset:
                headers["Range"] = f"bytes={offset}-"
                if validator is not None:
                    headers["If-Range"] = validator
            response = self._transport.get(url, headers)
            try:
                if response.status == _RANGE_NOT_SATISFIABLE and attempt == 1:
                    part.unlink(
                        missing_ok=True
                    )  # stale or complete-but-unverifiable: restart
                    validator_file.unlink(missing_ok=True)
                    continue
                digest = self._write(
                    response, part, offset, expected_md5 is not None, validator
                )
            except _RestartDownload:
                if attempt != 1:
                    raise FetchError(
                        "server answered a ranged request for a changed file twice"
                    ) from None
                part.unlink(missing_ok=True)
                validator_file.unlink(missing_ok=True)
                continue
            finally:
                response.close()
            if expected_md5 is not None and digest != expected_md5:
                part.unlink(missing_ok=True)
                validator_file.unlink(missing_ok=True)
                raise IntegrityError(
                    f"{part.name}: md5 is {digest}, the source published {expected_md5}"
                )
            return
        raise FetchError("server rejected the download range twice")

    def _write(
        self,
        response: Response,
        part: Path,
        offset: int,
        has_md5: bool,
        sent_validator: str | None = None,
    ) -> str:
        """Write the body to ``part``; return the md5 of the whole file.

        ``offset`` is also what was asked for: a ``Range`` was sent iff it is non-zero.
        """
        if response.status == _OK:
            # Either a fresh download, or the server ignored the Range header or answered
            # If-Range with the (changed) whole file: start over and remember which version.
            offset = 0
            _store_validator(_validator_path(part), _validator_of(response.headers))
        elif response.status == _PARTIAL:
            _check_partial(response.headers, offset, sent_validator)
        else:
            raise FetchError(f"download failed with status {response.status}")
        md = hashlib.md5(usedforsecurity=False)
        mode = "ab" if offset else "wb"
        if offset:  # the digest covers the bytes already on disk too
            with part.open("rb") as old:
                while chunk := old.read(self._chunk):
                    md.update(chunk)
        written = offset
        with part.open(mode) as fh:
            while chunk := response.read(self._chunk):
                fh.write(chunk)
                md.update(chunk)
                written += len(chunk)
            fh.flush()
            os.fsync(fh.fileno())
        length = response.headers.get("content-length")
        has_length = length is not None and _DIGITS.fullmatch(length) is not None
        if has_length and written - offset != int(cast(str, length)):
            raise FetchError(
                f"{part.name}: received {written - offset} bytes, expected {length} "
                "(the partial file is kept; it is resumed only if the stored validator "
                "or the md5 allows)"
            )
        if not has_length and not has_md5:
            part.unlink(missing_ok=True)
            _validator_path(part).unlink(missing_ok=True)
            raise FetchError(
                f"{part.name}: unverifiable download (no md5 and no Content-Length, so a "
                "cut-off body cannot be told from a complete one); not kept"
            )
        return md.hexdigest()


def _check_partial(
    headers: Mapping[str, str], offset: int, sent_validator: str | None
) -> None:
    """Accept a 206 only when it continues the bytes on disk (see the module docstring).

    Raises ``FetchError`` for an unrequested or inconsistent range and ``_RestartDownload``
    when the validator of the file changed or is not confirmed.
    """
    if not offset:
        raise FetchError("server answered 206 to a request that sent no Range")
    hit = _CONTENT_RANGE.fullmatch(headers.get("content-range", ""))
    if hit is None:
        raise FetchError("invalid Content-Range in a 206 answer")
    start, end, total = int(hit.group(1)), int(hit.group(2)), hit.group(3)
    if start != offset:
        raise FetchError(
            f"server answered with a different range than requested: Content-Range "
            f"starts at {start}, expected {offset}"
        )
    if end < start or (total != "*" and end + 1 != int(total)):
        raise FetchError(
            f"inconsistent Content-Range {headers.get('content-range')!r}: "
            "the answer does not run to the end of the file"
        )
    length = headers.get("content-length")
    if length is not None and (
        _DIGITS.fullmatch(length) is None or int(length) != end - start + 1
    ):
        raise FetchError(
            f"Content-Range {start}-{end} disagrees with Content-Length {length!r}"
        )
    if sent_validator is not None:
        etag = headers.get("etag")
        confirmed = {headers.get("last-modified")}
        if etag and not etag.startswith("W/"):
            confirmed.add(etag)
        if sent_validator.strip() not in {c.strip() for c in confirmed if c}:
            raise _RestartDownload  # If-Range was ignored and the file may have changed


def _check_cap(cap: object, md5: str | None, md5_url: str | None) -> None:
    if type(cap) is not int or cap < 1:
        raise ValueError("unverified_length_cap must be a positive int")
    if md5 is not None or md5_url is not None:
        raise ValueError("unverified_length_cap cannot be combined with md5 or md5_url")


def _discard(part: Path) -> None:
    """Remove a ``.part`` file and its validator (a stale pair is never resumed in cap mode)."""
    for path in (part, _validator_path(part)):
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            raise FetchError(f"cannot remove {path.name}: {exc}") from exc


def _validator_path(part: Path) -> Path:
    return part.with_name(part.name + ".validator")


def _validator_of(headers: Mapping[str, str]) -> str | None:
    """The value to send as ``If-Range``: a strong ``ETag``, else ``Last-Modified``. A weak
    ETag (``W/"..."``) is not allowed in ``If-Range``. Values with control characters are
    ignored (the value goes back into a request header)."""
    etag = headers.get("etag")
    value = etag if etag and not etag.startswith("W/") else headers.get("last-modified")
    if not value or len(value) > _VALIDATOR_CAP or _CONTROL.search(value):
        return None
    return value.strip()


def _store_validator(path: Path, validator: str | None) -> None:
    # unlink first: a planted symlink is removed, never written through
    path.unlink(missing_ok=True)
    if validator is not None:
        path.write_text(validator + "\n", encoding="ascii", errors="ignore")


def _read_validator(path: Path) -> str | None:
    if path.is_symlink() or not path.is_file():
        return None
    value = path.read_text(encoding="ascii", errors="replace").strip()
    if not value or len(value) > _VALIDATOR_CAP or _CONTROL.search(value):
        return None
    return value


def _md5_of(path: Path) -> str:
    md = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as fh:
        while chunk := fh.read(DEFAULT_CHUNK):
            md.update(chunk)
    return md.hexdigest()
