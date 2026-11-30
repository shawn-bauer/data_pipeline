"""The configuration loader (design D-1, D-2, D-5).

``load_config`` is the single entry point: it reads ``config/``, validates it strictly,
hashes it, stamps the VCS state, audits changes through the injected protocols and returns
an immutable ``LoadedConfig``. Only the production factory (WU3) may call it; a static
test enforces that (AC-0.1.4).
"""

from __future__ import annotations

import logging
import os
import tomllib
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from kras.config import schema, vcs
from kras.config.canonical import compute_versions
from kras.config.change_detection import AuditView, activate
from kras.config.types import (
    _ISSUER_KEY,
    ActivationStore,
    AuditLogReader,
    AuditSink,
    ConfigError,
    LoadedConfig,
    SchemaError,
)

log = logging.getLogger("kras.config")

MANIFEST_NAME = "manifest.toml"
_MAX_FILE_BYTES = 1024 * 1024


def _read_toml(path: Path) -> dict[str, Any]:
    if path.is_symlink():
        raise ConfigError(f"{path.name}: symlinks are not allowed in config/")
    if not path.is_file():
        raise ConfigError(f"{path.name}: listed file is missing")
    if path.stat().st_size > _MAX_FILE_BYTES:
        raise ConfigError(f"{path.name}: larger than {_MAX_FILE_BYTES} bytes")
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:  # includes duplicate keys within one file
        raise ConfigError(f"{path.name}: invalid TOML: {exc}") from exc


def read_raw(root: Path) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    """Read exactly the files the manifest lists (D-1).

    Returns the merged top-level tree, ``{section: file name}`` and the listed file names. Refuses a missing
    listed file, an unlisted ``*.toml`` anywhere under ``root``, and a section that
    appears in two files.
    """
    if not root.is_dir():
        raise ConfigError(f"config root {root} is not a directory")
    names = schema.validate_manifest(_read_toml(root / MANIFEST_NAME))
    # Defence in depth behind the manifest filename pattern: a listed file must resolve
    # to a direct child of the config root, whatever the schema accepted.
    real_root = root.resolve()
    for name in names:
        entry = root / name
        # A symlinked entry gets its own, clearer refusal in _read_toml.
        if not entry.is_symlink() and entry.resolve().parent != real_root:
            raise ConfigError(f"{name}: manifest entry resolves outside config/")

    listed = {n.lower() for n in names} | {MANIFEST_NAME}
    unlisted = sorted(
        str(p.relative_to(root))
        for p in root.rglob("*")
        if p.suffix.lower() == ".toml"
        and str(p.relative_to(root)).lower() not in listed
    )
    if unlisted:
        raise ConfigError(f"unlisted *.toml file(s) in config/: {unlisted}")

    raw: dict[str, Any] = {}
    section_files: dict[str, str] = {}
    errors: list[str] = []
    for name in names:
        for section, value in _read_toml(root / name).items():
            if section in raw:
                errors.append(
                    f"{section}: top-level key appears in both {section_files[section]} and {name}"
                )
                continue
            raw[section] = value
            section_files[section] = name
    if errors:
        raise SchemaError(errors)
    return raw, section_files, names


# traces: AC-11.1.1, AC-11.1.2, AC-1.1.4, AC-0.1.2, AC-0.1.4, AC-0.6.1
def load_config(
    root: Path,
    *,
    audit_sink: AuditSink,
    activation_store: ActivationStore,
    audit_log_reader: AuditLogReader,
    identity: str,
    clock: Callable[[], datetime],
    allow_dirty: bool = False,
    initialize: bool = False,
) -> LoadedConfig:
    """Load, validate, version, audit and activate ``root`` (the ``config/`` directory).

    Fails closed: any problem raises and nothing partial is activated. ``allow_dirty``
    overrides the VCS refusal rule (D-2); ``initialize`` permits a first activation when
    the store is missing and the audit log knows nothing (AC-0.6.1).
    """
    if not isinstance(identity, str) or not identity:
        raise ConfigError("identity must be a non-empty string")
    root = Path(root)

    # Step 1: validate.
    raw, section_files, listed_files = read_raw(root)
    data = schema.validate_config(raw)
    config_version, section_versions, audit_versions, audit_values = compute_versions(
        data, schema.NAMED_AUDIT_KEYS
    )
    vcs_info = vcs.resolve_vcs(
        root, config_version, os.environ, [MANIFEST_NAME, *listed_files]
    )
    vcs.enforce_refusal(vcs_info, allow_dirty)

    # Claimed authors are resolved once per section file, before the lock is taken, so no
    # git process runs while the activation lock is held.
    authors = vcs.claimed_authors(root, sorted(set(section_files.values())))

    def author_of(resource: str) -> str | None:
        section = schema.resource_section(resource)
        if section is None or section not in section_files:
            return None
        return authors.get(section_files[section])

    # Steps 2 to 7: lock, repair, detect, emit, record, release.
    outcome = activate(
        AuditView(config_version, section_versions, audit_versions, audit_values),
        sink=audit_sink,
        store=activation_store,
        reader=audit_log_reader,
        identity=identity,
        clock=clock,
        initialize=initialize,
        author_of=author_of,
    )
    log.info(
        "config %s activated (%d change event(s))",
        config_version,
        outcome.events_emitted,
    )

    return LoadedConfig._issue(
        _ISSUER_KEY,
        version=config_version,
        section_versions=section_versions,
        audit_versions=audit_versions,
        vcs=vcs_info,
        data=data,
        audit_values=audit_values,
        section_files=section_files,
    )
