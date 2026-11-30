"""Canonical JSON and version hashing (design D-2).

Canonical JSON is UTF-8, keys sorted, separators ``(",", ":")``,
``ensure_ascii=False``, ``allow_nan=False``. Each ``Decimal`` is written as the JSON
string ``format(d.normalize(), "f")`` (``"-0"`` becomes ``"0"``). Floats are never
canonicalised: the schema rejects them, and this module refuses them too.

Any change to this module's output is a deliberate act: the pinned-hash tests
(``tests/unit/config/test_canonical_pinned.py``) fail on it.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from decimal import ROUND_HALF_EVEN, Context, Decimal
from typing import Any

# normalize() works in the default 28-digit context and would round longer values, so
# canonical_decimal refuses them instead of hashing a silently rounded number.
MAX_DECIMAL_DIGITS = 28

# Explicit context: the ambient decimal context (getcontext().prec) must never change a version.
DECIMAL_CONTEXT = Context(prec=MAX_DECIMAL_DIGITS, rounding=ROUND_HALF_EVEN)


def canonical_decimal(d: Decimal) -> str:
    """Return ``format(d.normalize(), "f")``, with ``"-0"`` written as ``"0"`` (D-2)."""
    if not d.is_finite():
        raise ValueError(f"cannot canonicalise non-finite decimal {d!r}")
    if len(d.as_tuple().digits) > MAX_DECIMAL_DIGITS:
        raise ValueError(
            f"decimal has more than {MAX_DECIMAL_DIGITS} significant digits"
        )
    text = format(d.normalize(DECIMAL_CONTEXT), "f")
    return "0" if text == "-0" else text


def _plain(obj: Any) -> Any:
    """Convert to plain JSON types; ``Decimal`` becomes its canonical string."""
    if isinstance(obj, Decimal):
        return canonical_decimal(obj)
    if obj is None or isinstance(obj, bool | int | str):
        return obj
    if isinstance(obj, float):
        raise TypeError("floats cannot be canonicalised; use a decimal string")
    if isinstance(obj, Mapping):
        out: dict[str, Any] = {}
        for key, value in obj.items():
            if not isinstance(key, str):
                raise TypeError(
                    f"canonical JSON keys must be str, got {type(key).__name__}"
                )
            out[key] = _plain(value)
        return out
    if isinstance(obj, list | tuple):
        return [_plain(v) for v in obj]
    raise TypeError(f"cannot canonicalise {type(obj).__name__}")


def canonical_json(obj: Any) -> str:
    """Canonical JSON text of ``obj`` (D-2)."""
    return json.dumps(
        _plain(obj),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def canonical_bytes(obj: Any) -> bytes:
    """UTF-8 bytes of :func:`canonical_json`."""
    return canonical_json(obj).encode("utf-8")


def sha256_version(obj: Any) -> str:
    """``"sha256:" + hex(SHA-256(canonical JSON of obj))``."""
    return "sha256:" + hashlib.sha256(canonical_bytes(obj)).hexdigest()


def key_version(dotted_key: str, value: Any) -> str:
    """Version of one key: the same hash over ``{dotted_key: value}`` (D-2)."""
    return sha256_version({dotted_key: value})


def idempotency_key(
    resource: str, old: str | None, new: str | None, prev_key: str | None
) -> str:
    """D-5 key: SHA-256 over canonical JSON of ``[resource, old, new, prev_key]``."""
    return sha256_version([resource, old, new, prev_key])


def audit_resource_for_section(section: str) -> str:
    return f"config:{section}"


def compute_versions(
    data: Mapping[str, Any], named_audit_keys: Mapping[str, str]
) -> tuple[str, dict[str, str], dict[str, str], dict[str, str]]:
    """Compute every version of a validated config (D-2, D-3).

    ``named_audit_keys`` maps an audit resource (``config:roles``) to the dotted key it
    audits (``access.roles``). Returns ``(config_version, section_versions,
    audit_versions, audit_values)`` where ``audit_values[resource]`` is the canonical
    JSON of the object that was hashed, so ``sha256(audit_values[r]) == audit_versions[r]``.
    """
    config_version = sha256_version(data)
    section_versions = {name: sha256_version({name: data[name]}) for name in data}

    removed: dict[str, set[str]] = {}
    audit_objects: dict[str, Any] = {}
    for resource, dotted in named_audit_keys.items():
        section, _, rest = dotted.partition(".")
        if not rest or "." in rest:
            raise ValueError(f"named audit key must be '<section>.<key>': {dotted!r}")
        removed.setdefault(section, set()).add(rest)
        audit_objects[resource] = {dotted: data[section][rest]}
    for name, section_value in data.items():
        drop = removed.get(name, set())
        audit_objects[audit_resource_for_section(name)] = {
            name: {k: v for k, v in section_value.items() if k not in drop}
        }

    audit_values = {r: canonical_json(o) for r, o in audit_objects.items()}
    audit_versions = {r: sha256_version(o) for r, o in audit_objects.items()}
    return config_version, section_versions, audit_versions, audit_values
