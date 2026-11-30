"""Stamping records with the configuration version (AC-11.1.2, OC-1).

One stamping API for every later unit. In Phase 0 it covers pipeline-run records;
alignment runs, KB releases and Q&A answers adopt it when they are built.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from kras.config.types import LoadedConfig

STAMP_KEYS = ("config_version", "config_sections", "config_vcs")


# traces: AC-11.1.2
def stamp_record(record: Mapping[str, Any], cfg: LoadedConfig) -> dict[str, Any]:
    """Return a copy of ``record`` with ``config_version``, ``config_sections`` (the full
    section versions, D-3) and ``config_vcs`` added.

    Refuses a record that already carries a stamp key, so a stale stamp is never
    overwritten silently. ``audit_versions`` are never stamped (D-3).
    """
    clash = [k for k in STAMP_KEYS if k in record]
    if clash:
        raise ValueError(f"record already has stamp key(s): {clash}")
    stamped = dict(record)
    stamped["config_version"] = cfg.version
    stamped["config_sections"] = dict(cfg.section_versions)
    stamped["config_vcs"] = cfg.vcs.to_record()
    return stamped
