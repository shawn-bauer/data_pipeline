"""Strict configuration schema (design D-1, D-6) as a small hand-written validator.

Q3 decision: standard library only, no runtime dependency. The validator
  * rejects unknown keys and missing keys (no defaults live in code),
  * does no type coercion (``True`` is not an int, ``1`` is not a decimal string),
  * rejects NaN and infinity, floats in general, and TOML datetimes,
  * rejects any string, key or value, that is not in Unicode NFC,
  * parses money and prices from decimal strings into ``Decimal``,
  * rejects secret-like key names.

The schema is the single list of what the configuration can hold. ``field_paths()``
(the inventory's key set), the audit resources (D-5) and the section list all derive
from it, so they change only with code.

Seam for WU2 (permissions): ``access.roles`` is validated *structurally* here (role names,
a ``permissions`` list of well-formed, unique tokens). WU2 tightens it by replacing the body
of ``validate_access_roles`` below with a call into ``kras.config.permissions`` (closed
vocabulary, wildcards, read-bypass, the reserved ``Pipeline service`` identity). That
function is the only place that needs to change, and the loader, the hashes and the
audit resources stay as they are.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    Inexact,
    InvalidOperation,
)
from typing import Any

from kras.config.canonical import MAX_DECIMAL_DIGITS
from kras.config.types import SchemaError

# ------------------------------------------------------------------ raw-tree scanning

# D-1 "No secrets": a key whose lowercased name matches this, or contains password or secret.
_SECRET_KEY_RE = re.compile(
    r"(^|_)(password|passwd|secret|secrets|apikey|api_key|private_key|access_key"
    r"|credential|credentials|token)$"
)


def is_secret_like_key(name: str) -> bool:
    lowered = name.lower()
    return (
        bool(_SECRET_KEY_RE.search(lowered))
        or "password" in lowered
        or "secret" in lowered
    )


def _join(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def scan_raw(node: Any, path: str, errs: list[str]) -> None:
    """Checks that apply to every key and value of the raw TOML tree, known or not."""
    if isinstance(node, Mapping):
        for key, value in node.items():
            key_path = _join(path, str(key))
            if unicodedata.normalize("NFC", key) != key:
                errs.append(f"{key_path}: key is not in Unicode NFC")
            if is_secret_like_key(key):
                errs.append(
                    f"{key_path}: key name looks like a secret; credentials never live in config"
                )
            scan_raw(value, key_path, errs)
    elif isinstance(node, list):
        for i, value in enumerate(node):
            scan_raw(value, f"{path}[{i}]", errs)
    elif isinstance(node, str):
        if unicodedata.normalize("NFC", node) != node:
            errs.append(f"{path}: string is not in Unicode NFC")
    elif isinstance(node, float):
        if math.isnan(node) or node in (float("inf"), float("-inf")):
            errs.append(f"{path}: NaN and infinity are not allowed")
    elif isinstance(node, datetime | date | time):
        errs.append(f"{path}: TOML datetimes are not allowed; use an ISO string")


# ---------------------------------------------------------------------- node classes

_BAD: Any = object()


class Node:
    def validate(
        self, value: Any, path: str, errs: list[str]
    ) -> Any:  # pragma: no cover
        raise NotImplementedError

    def leaf_paths(self, prefix: str) -> list[str]:
        return [prefix]


def _type_error(path: str, expected: str, value: Any, errs: list[str]) -> Any:
    errs.append(f"{path}: expected {expected}, got {type(value).__name__}")
    return _BAD


@dataclass(frozen=True)
class Str(Node):
    pattern: re.Pattern[str] | None = None
    allow_empty: bool = False
    multiline: bool = False
    max_len: int = 20000

    def validate(self, value: Any, path: str, errs: list[str]) -> Any:
        if not isinstance(value, str):
            return _type_error(path, "string", value, errs)
        if not value and not self.allow_empty:
            errs.append(f"{path}: must not be empty")
            return _BAD
        if len(value) > self.max_len:
            errs.append(f"{path}: longer than {self.max_len} characters")
            return _BAD
        for ch in value:
            if unicodedata.category(ch) == "Cc" and not (self.multiline and ch == "\n"):
                errs.append(f"{path}: contains a control character")
                return _BAD
        if self.pattern is not None and value and not self.pattern.fullmatch(value):
            errs.append(f"{path}: does not match {self.pattern.pattern!r}")
            return _BAD
        return value


@dataclass(frozen=True)
class Int(Node):
    min: int | None = None
    max: int | None = None

    def validate(self, value: Any, path: str, errs: list[str]) -> Any:
        if type(value) is not int:  # bool is an int subclass and is rejected
            return _type_error(path, "integer", value, errs)
        if self.min is not None and value < self.min:
            errs.append(f"{path}: must be >= {self.min}")
            return _BAD
        if self.max is not None and value > self.max:
            errs.append(f"{path}: must be <= {self.max}")
            return _BAD
        return value


@dataclass(frozen=True)
class Bool(Node):
    def validate(self, value: Any, path: str, errs: list[str]) -> Any:
        if type(value) is not bool:
            return _type_error(path, "boolean", value, errs)
        return value


_DECIMAL_RE = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_MAX_ADJUSTED = 40  # guards pathological exponents such as "1E+999999"


@dataclass(frozen=True)
class Dec(Node):
    """A decimal string, parsed to ``Decimal``. Rejects NaN, infinity, numbers, long digits."""

    min: Decimal | None = None
    max: Decimal | None = None
    min_exclusive: bool = False

    def validate(self, value: Any, path: str, errs: list[str]) -> Any:  # noqa: PLR0911
        if not isinstance(value, str):
            return _type_error(path, "decimal string", value, errs)
        if not _DECIMAL_RE.fullmatch(value):
            errs.append(f"{path}: not a decimal string ({value!r})")
            return _BAD
        try:
            d = Decimal(value)
        except InvalidOperation:  # pragma: no cover - the regex already guards this
            errs.append(f"{path}: not a decimal string ({value!r})")
            return _BAD
        if not d.is_finite():  # pragma: no cover - the regex excludes nan/inf
            errs.append(f"{path}: NaN and infinity are not allowed")
            return _BAD
        if len(d.as_tuple().digits) > MAX_DECIMAL_DIGITS:
            errs.append(f"{path}: more than {MAX_DECIMAL_DIGITS} significant digits")
            return _BAD
        if d != 0 and abs(d.adjusted()) > _MAX_ADJUSTED:
            errs.append(f"{path}: exponent out of range")
            return _BAD
        if self.min is not None and (
            d < self.min or (self.min_exclusive and d == self.min)
        ):
            rel = ">" if self.min_exclusive else ">="
            errs.append(f"{path}: must be {rel} {self.min}")
            return _BAD
        if self.max is not None and d > self.max:
            errs.append(f"{path}: must be <= {self.max}")
            return _BAD
        return d


_ISO_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


@dataclass(frozen=True)
class IsoDate(Node):
    """A calendar date as an ISO ``YYYY-MM-DD`` string (TOML datetimes are rejected)."""

    allow_empty: bool = False

    def validate(self, value: Any, path: str, errs: list[str]) -> Any:
        if not isinstance(value, str):
            return _type_error(path, "ISO date string", value, errs)
        if value == "" and self.allow_empty:
            return value
        if not _ISO_DATE_RE.fullmatch(value):
            errs.append(f"{path}: not an ISO date YYYY-MM-DD ({value!r})")
            return _BAD
        try:
            date.fromisoformat(value)
        except ValueError:
            errs.append(f"{path}: not a real calendar date ({value!r})")
            return _BAD
        return value


@dataclass(frozen=True)
class Choice(Node):
    values: tuple[str, ...] = ()

    def validate(self, value: Any, path: str, errs: list[str]) -> Any:
        if not isinstance(value, str):
            return _type_error(path, "string", value, errs)
        if value not in self.values:
            errs.append(f"{path}: must be one of {list(self.values)}")
            return _BAD
        return value


@dataclass(frozen=True)
class ListOf(Node):
    item: Node = field(default_factory=Str)
    min_len: int = 0
    unique: bool = False
    unique_by: str | None = (
        None  # for lists of tables: a key whose value must be unique
    )

    def validate(self, value: Any, path: str, errs: list[str]) -> Any:
        if not isinstance(value, list):
            return _type_error(path, "array", value, errs)
        if len(value) < self.min_len:
            errs.append(f"{path}: needs at least {self.min_len} item(s)")
            return _BAD
        out: list[Any] = []
        bad = False
        for i, element in enumerate(value):
            converted = self.item.validate(element, f"{path}[{i}]", errs)
            if converted is _BAD:
                bad = True
            out.append(converted)
        if bad:
            return _BAD
        if self.unique or self.unique_by:
            seen: set[Any] = set()
            for i, element in enumerate(out):
                ident = element[self.unique_by] if self.unique_by else element
                if ident in seen:
                    errs.append(f"{path}[{i}]: duplicate {ident!r}")
                    bad = True
                seen.add(ident)
        return _BAD if bad else out


@dataclass(frozen=True)
class MapOf(Node):
    """A table with arbitrary keys (validated by ``key``) and one value schema."""

    value: Node = field(default_factory=Str)
    key: Str = field(default_factory=Str)

    def validate(self, value: Any, path: str, errs: list[str]) -> Any:
        if not isinstance(value, dict):
            return _type_error(path, "table", value, errs)
        out: dict[str, Any] = {}
        bad = False
        for k, v in value.items():
            if self.key.validate(k, f"{path}.<key {k!r}>", errs) is _BAD:
                bad = True
                continue
            converted = self.value.validate(v, _join(path, k), errs)
            if converted is _BAD:
                bad = True
            out[k] = converted
        return _BAD if bad else out


@dataclass(frozen=True)
class Table(Node):
    """A table with a fixed key set. ``unit=True`` makes it one inventory key."""

    fields: Mapping[str, Node] = field(default_factory=dict)
    unit: bool = False
    check: Callable[[dict[str, Any]], list[str]] | None = None

    def validate(self, value: Any, path: str, errs: list[str]) -> Any:
        if not isinstance(value, dict):
            return _type_error(path, "table", value, errs)
        out: dict[str, Any] = {}
        bad = False
        for key in value:
            if key not in self.fields:
                errs.append(f"{_join(path, key)}: unknown key")
                bad = True
        for key, node in self.fields.items():
            if key not in value:
                errs.append(
                    f"{_join(path, key)}: missing required key (no defaults in code)"
                )
                bad = True
                continue
            converted = node.validate(value[key], _join(path, key), errs)
            if converted is _BAD:
                bad = True
            out[key] = converted
        if bad:
            return _BAD
        if self.check is not None:
            problems = self.check(out)
            for problem in problems:
                errs.append(f"{path or '<root>'}: {problem}")
            if problems:
                return _BAD
        return out

    def leaf_paths(self, prefix: str) -> list[str]:
        if self.unit:
            return [prefix]
        paths: list[str] = []
        for key, node in self.fields.items():
            paths.extend(node.leaf_paths(_join(prefix, key)))
        return paths


class RolesMap(MapOf):
    """``access.roles``: structural validation here, semantics from WU2 (see module doc)."""

    def validate(self, value: Any, path: str, errs: list[str]) -> Any:
        converted = super().validate(value, path, errs)
        if converted is _BAD:
            return _BAD
        problems = validate_access_roles(converted)
        for problem in problems:
            errs.append(f"{path}: {problem}")
        return _BAD if problems else converted


def validate_access_roles(roles: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """WU2 seam: semantic role validation, returning error messages.

    WU1 returns no messages: structure is already enforced. WU2 replaces this body with
    ``return kras.config.permissions.validate_roles(roles)`` (closed ``Permission``
    vocabulary, no wildcards, no read-bypass, no ``Pipeline service`` role).
    """
    return []


# ------------------------------------------------------------------------- the schema

_D = Decimal
# Exact arithmetic for validation: _MONEY values have <= 28 digits and adjusted exponent within
# +-40, so exact sums need ~110 digits; prec=200 is exact, and Inexact traps (fail closed) if
# that is ever violated. The ambient getcontext() never participates.
_EXACT = Context(prec=200, rounding=ROUND_HALF_EVEN, traps=[Inexact])
_IDENT_RE = re.compile(r"[a-z][a-z0-9_]*")
_PERMISSION_RE = _IDENT_RE  # shape only; the closed vocabulary is WU2's
_ROLE_NAME_RE = re.compile(r"\S(?:.{0,62}\S)?")
_LICENSE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}")
# The license classes an allowlist may name: what ``kras.connectors.license_gate`` can produce
# and the owner may allow (the CC classes) plus ``pubmed-abstract`` (assigned by the PubMed
# connector). The sentinels ``MISSING`` and ``UNKNOWN`` and the refusal class ``NO-CC`` are
# deliberately absent: naming one would import documents with no usable license. A test keeps
# this tuple equal to the gate's own set.
ALLOWLISTABLE_LICENSE_CLASSES: tuple[str, ...] = (
    "CC0",
    "CC-BY",
    "CC-BY-SA",
    "CC-BY-NC",
    "CC-BY-NC-SA",
    "CC-BY-ND",
    "CC-BY-NC-ND",
    "pubmed-abstract",
)
_FILENAME_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.toml")

# An absolute path with no "." or ".." segment and no trailing slash (storage locations, D-6
# "operations"). Control characters are already refused by Str.
_ABS_PATH_RE = re.compile(r"/(?:(?!\.\.?(?:/|$))[^/]+/)*(?!\.\.?$)[^/]+")

_FRACTION = Dec(min=_D(0), max=_D(1))
_MONEY = Dec(min=_D(0))

# A standard concept ID as the terminology service writes it (HGNC:6407, NCBIGene:16653,
# MONDO:0005233, MESH:D009369, CHEMBL4535757). Whether the ID exists in the pinned
# vocabularies is checked when the synonym file is generated, not here.
_CONCEPT_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}")

# A ChEMBL molecule ID: "CHEMBL" and a number without leading zero (CHEMBL4535757).
_CHEMBL_COMPOUND_ID_RE = re.compile(r"CHEMBL[1-9][0-9]{0,11}")


def _check_synonym_override(v: dict[str, Any]) -> list[str]:
    """One manual synonym override (WU17). ``species`` 0 means "not scoped to a species"."""
    problems: list[str] = []
    form: str = v["form"]
    if form != " ".join(form.split()):
        problems.append("form must have single spaces and no leading or trailing space")
    if "=>" in form or form.startswith("#"):
        problems.append("form must not contain '=>' or start with '#'")
    if v["kind"] in ("map", "resolve") and not v["id"]:
        problems.append(f"kind {v['kind']!r} needs an id")
    if v["species"] and v["kind"] != "map":
        problems.append("species applies to kind 'map' only")
    return problems


def _check_terminology(v: dict[str, Any]) -> list[str]:
    seen: set[tuple[str, str, str, int]] = set()
    problems: list[str] = []
    for i, o in enumerate(v["synonym_overrides"]):
        key = (o["kind"], " ".join(o["form"].casefold().split()), o["id"], o["species"])
        if key in seen:
            problems.append(f"synonym_overrides[{i}]: duplicate override {key[:3]!r}")
        seen.add(key)
    return problems


def _check_selection(v: dict[str, Any]) -> list[str]:
    """Pilot compound names are for people but must still tell the entries apart (the
    ChEMBL ID uniqueness is checked by the list itself)."""
    seen: set[str] = set()
    problems: list[str] = []
    for i, c in enumerate(v["pilot_compounds"]):
        if c["name"] in seen:
            problems.append(f"pilot_compounds[{i}]: duplicate name {c['name']!r}")
        seen.add(c["name"])
    return problems


def _check_budgets(v: dict[str, Any]) -> list[str]:
    try:
        total = _EXACT.add(v["batch_usd"], v["interactive_usd"])
    except ArithmeticError:  # Inexact: cannot prove the sum fits, so refuse
        return ["batch_usd + interactive_usd cannot be summed exactly"]
    if total > v["monthly_total_cap_usd"]:
        return ["batch_usd + interactive_usd must not exceed monthly_total_cap_usd"]
    return []


def _check_backfill_approval(v: dict[str, Any]) -> list[str]:
    if v["approved"]:
        if not v["approved_by"] or not v["approved_on"]:
            return ["approved = true requires approved_by and approved_on"]
    elif v["approved_by"] or v["approved_on"]:
        return ["approved = false requires approved_by and approved_on to be empty"]
    return []


def _check_fact_types(v: dict[str, Any]) -> list[str]:
    extra = sorted(set(v["high_impact"]) - set(v["priority"]))
    return [f"high_impact lists types not in priority: {extra}"] if extra else []


def _check_priority_weights(v: dict[str, Any]) -> list[str]:
    total = _D(0)
    try:
        for weight in v.values():  # explicit exact context: independent of getcontext()
            total = _EXACT.add(total, weight)
    except ArithmeticError:
        return ["priority weights cannot be summed exactly"]
    return [f"priority weights must sum to 1, got {total}"] if total != 1 else []


def _check_plausibility(v: dict[str, Any]) -> list[str]:
    problems = []
    if v["molar_potency_min_molar"] > v["molar_potency_max_molar"]:
        problems.append(
            "molar_potency_min_molar must not exceed molar_potency_max_molar"
        )
    if v["percentage_min"] > v["percentage_max"]:
        problems.append("percentage_min must not exceed percentage_max")
    return problems


def _display_entry() -> Table:
    return Table({"default": Bool(), "by_license": MapOf(Bool(), key=Str(_LICENSE_RE))})


def _decimals(*names: str, node: Dec = _FRACTION) -> dict[str, Node]:
    return {n: node for n in names}


# traces: AC-11.1.1 (every configurable value is declared here and read from config/)
SCHEMA = Table(
    {
        # --- access -------------------------------------------------- [P0] AC-1.1.2, AC-1.1.4
        "access": Table(
            {
                "token_lifespan_minutes": Int(min=1),
                "roles": RolesMap(
                    value=Table(
                        {"permissions": ListOf(Str(_PERMISSION_RE), unique=True)}
                    ),
                    key=Str(_ROLE_NAME_RE),
                ),
            }
        ),
        # --- budgets ------------------------------------------------- [P0] AC-10.2.2, AC-10.2.4
        "budgets": Table(
            {
                "monthly_total_cap_usd": Dec(min=_D(0), min_exclusive=True),
                "batch_usd": _MONEY,
                "interactive_usd": _MONEY,
                "backfill_cap_usd": _MONEY,
                "backfill_approval": Table(
                    {
                        "approved": Bool(),
                        "approved_by": Str(allow_empty=True, max_len=200),
                        "approved_on": IsoDate(allow_empty=True),
                    },
                    unit=True,
                    check=_check_backfill_approval,
                ),
            },
            check=_check_budgets,
        ),
        # --- pricing ------------------------------------------------- [P0] AC-10.1.3
        "pricing": Table(
            {
                "currency": Choice(("USD",)),
                "models": MapOf(
                    Table(
                        {
                            "input_usd_per_million": _MONEY,
                            "output_usd_per_million": _MONEY,
                        }
                    ),
                    key=Str(re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}")),
                ),
            }
        ),
        # --- selection ----------------------------------------------- [P0] R10
        "selection": Table(
            {
                "date_window_start_year": Int(min=1900, max=2200),
                "license_allowlist": ListOf(
                    Choice(ALLOWLISTABLE_LICENSE_CLASSES), min_len=1, unique=True
                ),
                # name is for people; selection uses chembl_id (the owner reviews both when
                # the list is filled in; nothing is resolved by name at run time)
                "pilot_compounds": ListOf(
                    Table(
                        {
                            "name": Str(max_len=200),
                            "chembl_id": Str(_CHEMBL_COMPOUND_ID_RE),
                            "kras_mechanism": Bool(),
                        }
                    ),
                    unique_by="chembl_id",
                ),
                "cost_model_sample_size": Int(min=1),
                "path2_precision_sample_size": Int(min=1),
                "path2_precision_min": _FRACTION,
            },
            check=_check_selection,
        ),
        # --- terminology --------------------------------------------- [P0] AC-11.5.2 (WU17)
        "terminology": Table(
            {
                # Owner/curator-maintained manual overrides of the generated synonym file
                # (owner decision 2026-12-10). Empty until a curator adds one.
                "synonym_overrides": ListOf(
                    Table(
                        {
                            "kind": Choice(("map", "suppress", "resolve")),
                            "form": Str(max_len=200),
                            "id": Str(_CONCEPT_ID_RE, allow_empty=True),
                            "species": Int(min=0),
                            "reason": Str(max_len=500),
                            "approved_by": Str(max_len=200),
                            "approved_on": IsoDate(),
                        },
                        check=_check_synonym_override,
                    )
                ),
            },
            check=_check_terminology,
        ),
        # --- fact_types ---------------------------------------------- [P0] AC-10.1.5
        "fact_types": Table(
            {
                "priority": ListOf(Str(_IDENT_RE), min_len=1, unique=True),
                "high_impact": ListOf(Str(_IDENT_RE), unique=True),
            },
            check=_check_fact_types,
        ),
        # --- scoring ------------------------------------------------- [P1] OC-2
        "scoring": Table(
            {
                "priority_weights": Table(
                    _decimals("severity", "impact", "low_confidence", "usage"),
                    unit=True,
                    check=_check_priority_weights,
                ),
                "severity_values": Table(
                    _decimals(
                        "polarity_flip_or_entity_change",
                        "modifier_or_large_value_change",
                        "context_certainty_or_conflict",
                        "small_or_unharmonizable_value_change",
                        "not_reproduced",
                        "new_without_conflict",
                        "error_field_only",
                        "match",
                    ),
                    unit=True,
                ),
                "impact_values": Table(
                    _decimals("high_impact", "other_kras", "other"), unit=True
                ),
                "value_change_large_fold": Dec(min=_D(1), min_exclusive=True),
            }
        ),
        # --- review -------------------------------------------------- [P1] OC-2
        "review": Table(
            {
                **_decimals(
                    "tier1_curated_severity_min",
                    "tier1_priority_min",
                    "tier2_priority_min",
                    "auto_confirm_confidence_min",
                    "auto_confirm_sample_rate",
                    "auto_confirm_error_rate_limit",
                    "tier1_curated_fraction_limit",
                    "qc_double_review_rate",
                ),
                "not_reproduced_hide_after_runs": Int(min=1),
            }
        ),
        # --- verification -------------------------------------------- [P1]
        "verification": Table(
            {
                "kb_release_sample": Table(
                    {"fraction": _FRACTION, "minimum": Int(min=1)}, unit=True
                ),
                "back_extraction_agreement_min": _FRACTION,
            }
        ),
        # --- quality ------------------------------------------------- [P1]
        "quality": Table(
            {
                "plausibility": Table(
                    {
                        "molar_potency_min_molar": _MONEY,
                        "molar_potency_max_molar": _MONEY,
                        "percentage_min": Dec(),
                        "percentage_max": Dec(),
                    },
                    unit=True,
                    check=_check_plausibility,
                ),
                "chembl_conflict_fold": Dec(min=_D(1), min_exclusive=True),
                "entity_candidate_min_confidence": _FRACTION,
            }
        ),
        # --- display ------------------------------------------------- [P1] OC-2
        "display": Table(
            {
                "policy": Table(
                    {
                        "abstract": _display_entry(),
                        "metadata": _display_entry(),
                        "full_text_excerpt": _display_entry(),
                    },
                    unit=True,
                )
            }
        ),
        # --- guardrails ---------------------------------------------- [P1] OC-2
        "guardrails": Table(
            {
                "verbatim_copy_max_run_tokens": Int(min=1),
                "limitations_notice": Str(multiline=True, max_len=5000),
            }
        ),
        # --- retrieval ----------------------------------------------- [P1]
        "retrieval": Table(
            {
                "rrf_k": Int(min=1),
                "support_check_enabled": Bool(),
                "latency_targets_seconds": Table(
                    {
                        "search_p95_no_rerank": Int(min=1),
                        "search_p95_rerank": Int(min=1),
                        "qa_first_output": Int(min=1),
                        "qa_full_p95": Int(min=1),
                    },
                    unit=True,
                ),
            }
        ),
        # --- operations ---------------------------------------------- [P1]
        "operations": Table(
            {
                "full_reextraction_min_interval_months": Int(min=1),
                "full_reindex_chunk_fraction": _FRACTION,
                # WU16, owner decision 2026-12-05: bulk storage on the NAS share. Raw source
                # downloads and archives are config, not hard-coded; the fetch layer refuses to
                # write unless the share is mounted (kras.connectors.fetch).
                "raw_download_path": Str(_ABS_PATH_RE, max_len=1024),
                "archive_path": Str(_ABS_PATH_RE, max_len=1024),
            }
        ),
    }
)

SECTIONS: tuple[str, ...] = tuple(SCHEMA.fields)

# D-2 / D-5: audit resources that name a key. Every other resource is ``config:<section>``.
NAMED_AUDIT_KEYS: Mapping[str, str] = {
    "config:roles": "access.roles",
    "config:budgets.backfill_approval": "budgets.backfill_approval",
}

# D-5 "Resources and events"
ACTION_ROLES = "role_config_change"
ACTION_BACKFILL = "backfill_approval_change"
ACTION_SECTION = "config_section_change"
NAMED_AUDIT_ACTIONS: Mapping[str, str] = {
    "config:roles": ACTION_ROLES,
    "config:budgets.backfill_approval": ACTION_BACKFILL,
}


def audit_resources() -> tuple[str, ...]:
    """Every audited resource, derived from the schema (changes only with code)."""
    return tuple(sorted([*NAMED_AUDIT_KEYS, *(f"config:{s}" for s in SECTIONS)]))


def field_paths() -> tuple[str, ...]:
    """Dotted path of every configurable key (a ``unit`` table counts as one key)."""
    return tuple(SCHEMA.leaf_paths(""))


def resource_section(resource: str) -> str | None:
    """Section whose file holds ``resource``; ``None`` if the schema no longer knows it."""
    if resource in NAMED_AUDIT_KEYS:
        return NAMED_AUDIT_KEYS[resource].partition(".")[0]
    if resource.startswith("config:") and resource[len("config:") :] in SECTIONS:
        return resource[len("config:") :]
    return None


def action_for(resource: str) -> str:
    return NAMED_AUDIT_ACTIONS.get(resource, ACTION_SECTION)


MANIFEST_SCHEMA = Table({"files": ListOf(Str(_FILENAME_RE), min_len=1, unique=True)})


def _validate(schema: Table, raw: Mapping[str, Any]) -> Any:
    errs: list[str] = []
    scan_raw(raw, "", errs)
    data = schema.validate(dict(raw), "", errs)
    if errs:
        raise SchemaError(errs)
    return data


def validate_config(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Validate the merged config tree; return it with decimals parsed. Raises SchemaError."""
    return _validate(SCHEMA, raw)  # type: ignore[no-any-return]


def validate_manifest(raw: Mapping[str, Any]) -> list[str]:
    """Validate ``manifest.toml`` (structural, never hashed); return the listed file names."""
    data = _validate(MANIFEST_SCHEMA, raw)
    names: list[str] = data["files"]
    if "manifest.toml" in (n.lower() for n in names):
        raise SchemaError(["files: manifest.toml must not list itself"])
    return names
