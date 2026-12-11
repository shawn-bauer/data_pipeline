"""D-1 strict schema: no coercion, no unknown keys, NaN/inf, NFC, secrets, decimals."""

from __future__ import annotations

import copy
import decimal
import re
import unicodedata
from datetime import date, datetime
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Any

import pytest

from kras.config import schema
from kras.config.loader import read_raw
from kras.config.types import SchemaError
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import REAL_CONFIG, copy_config, edit, load

pytestmark = pytest.mark.unit


def good_raw() -> dict[str, Any]:
    return copy.deepcopy(read_raw(REAL_CONFIG)[0])


def reject(raw: dict[str, Any], fragment: str) -> None:
    with pytest.raises(SchemaError) as info:
        schema.validate_config(raw)
    assert any(fragment in e for e in info.value.errors), info.value.errors


def test_real_config_validates_and_parses_decimals() -> None:
    # traces: AC-11.1.1
    data = schema.validate_config(good_raw())
    assert data["budgets"]["batch_usd"] == Decimal("80")
    assert isinstance(data["scoring"]["priority_weights"]["severity"], Decimal)
    assert data["access"]["roles"]["Reader"]["permissions"] == [
        "search",
        "read_content",
    ]


def test_unknown_key_rejected() -> None:
    raw = good_raw()
    raw["review"]["surprise"] = 1
    reject(raw, "review.surprise: unknown key")


def test_missing_key_rejected_no_defaults_in_code() -> None:
    # traces: AC-11.1.1
    raw = good_raw()
    del raw["review"]["tier1_priority_min"]
    reject(raw, "review.tier1_priority_min: missing required key")


@pytest.mark.parametrize(
    ("section", "key", "value", "fragment"),
    [
        ("access", "token_lifespan_minutes", True, "expected integer"),
        ("access", "token_lifespan_minutes", "15", "expected integer"),
        ("access", "token_lifespan_minutes", 15.0, "expected integer"),
        ("access", "token_lifespan_minutes", 0, ">= 1"),
        ("retrieval", "support_check_enabled", 1, "expected boolean"),
        ("retrieval", "support_check_enabled", "true", "expected boolean"),
        ("budgets", "batch_usd", 80, "expected decimal string"),
        ("budgets", "batch_usd", 80.5, "expected decimal string"),
        ("budgets", "batch_usd", "-1", ">= 0"),
        ("budgets", "monthly_total_cap_usd", "0", "> 0"),
        ("selection", "license_allowlist", [], "at least 1"),
        ("selection", "license_allowlist", ["CC-BY", "CC-BY"], "duplicate"),
        ("selection", "license_allowlist", "CC-BY", "expected array"),
        ("selection", "date_window_start_year", 1850, ">= 1900"),
        ("guardrails", "limitations_notice", "", "must not be empty"),
        ("guardrails", "limitations_notice", "a\x00b", "control character"),
        ("pricing", "currency", "EUR", "must be one of"),
        ("review", "qc_double_review_rate", "1.5", "<= 1"),
    ],
)
def test_no_coercion_and_range_checks(
    section: str, key: str, value: Any, fragment: str
) -> None:
    raw = good_raw()
    raw[section][key] = value
    reject(raw, fragment)


@pytest.mark.parametrize(
    "text",
    [
        "NaN",
        "nan",
        "inf",
        "-Infinity",
        "sNaN",
        "",
        " 1",
        "1 ",
        "1,5",
        "0x10",
        "1e",
        ".",
        "١٢",
        "1" * 29,
    ],
)
def test_bad_decimal_strings_rejected(text: str) -> None:
    raw = good_raw()
    raw["budgets"]["batch_usd"] = text
    with pytest.raises(SchemaError):
        schema.validate_config(raw)


def test_pathological_exponent_rejected() -> None:
    raw = good_raw()
    raw["budgets"]["backfill_cap_usd"] = "1E+999999"
    reject(raw, "exponent out of range")


def test_decimal_forms_accepted() -> None:
    raw = good_raw()
    raw["budgets"]["batch_usd"] = "1E+1"
    raw["budgets"]["interactive_usd"] = ".5"
    raw["budgets"]["backfill_cap_usd"] = "800.00"
    data = schema.validate_config(raw)
    assert data["budgets"]["batch_usd"] == Decimal("10")
    assert data["budgets"]["interactive_usd"] == Decimal("0.5")


@pytest.mark.parametrize("token", ["nan", "inf", "-inf"])
def test_nan_and_inf_floats_rejected_from_toml(tmp_path: Path, token: str) -> None:
    cfg = copy_config(tmp_path)
    edit(cfg, "retrieval.toml", "rrf_k = 60", f"rrf_k = {token}")
    with pytest.raises(SchemaError, match="NaN and infinity are not allowed"):
        load(FakeWorld(), cfg)


def test_plain_float_rejected_even_when_finite(tmp_path: Path) -> None:
    cfg = copy_config(tmp_path)
    edit(cfg, "budgets.toml", 'batch_usd = "80"', "batch_usd = 80.0")
    with pytest.raises(SchemaError, match="expected decimal string"):
        load(FakeWorld(), cfg)


@pytest.mark.parametrize(
    "toml_value",
    ["2026-11-29", "2026-11-29T12:00:00Z", "12:00:00"],
)
def test_toml_datetimes_rejected(tmp_path: Path, toml_value: str) -> None:
    cfg = copy_config(tmp_path)
    edit(cfg, "budgets.toml", 'approved_on = ""', f"approved_on = {toml_value}")
    with pytest.raises(SchemaError, match="TOML datetimes are not allowed"):
        load(FakeWorld(), cfg)


def test_datetime_objects_rejected_in_raw_tree() -> None:
    raw = good_raw()
    raw["budgets"]["backfill_approval"]["approved_on"] = datetime(2026, 1, 1)
    reject(raw, "TOML datetimes are not allowed")
    raw["budgets"]["backfill_approval"]["approved_on"] = date(2026, 1, 1)
    reject(raw, "TOML datetimes are not allowed")


def test_iso_date_strings_validated() -> None:
    raw = good_raw()
    raw["budgets"]["backfill_approval"] = {
        "approved": True,
        "approved_by": "owner",
        "approved_on": "2026-02-30",
    }
    reject(raw, "not a real calendar date")
    raw["budgets"]["backfill_approval"]["approved_on"] = "20261129"
    reject(raw, "not an ISO date")
    raw["budgets"]["backfill_approval"]["approved_on"] = "2026-11-29"
    assert (
        schema.validate_config(raw)["budgets"]["backfill_approval"]["approved"] is True
    )


def test_non_nfc_value_rejected() -> None:
    raw = good_raw()
    decomposed = unicodedata.normalize("NFD", "café")
    assert decomposed != "café"
    raw["guardrails"]["limitations_notice"] = decomposed
    reject(raw, "guardrails.limitations_notice: string is not in Unicode NFC")


def test_nfc_value_accepted() -> None:
    raw = good_raw()
    raw["guardrails"]["limitations_notice"] = "café"
    assert schema.validate_config(raw)["guardrails"]["limitations_notice"] == "café"


def test_non_nfc_key_rejected() -> None:
    raw = good_raw()
    raw["access"]["roles"][unicodedata.normalize("NFD", "Curéator")] = {
        "permissions": ["search"]
    }
    reject(raw, "key is not in Unicode NFC")


@pytest.mark.parametrize(
    "key",
    [
        "auth_token",
        "token",
        "db_password",
        "my_secret_value",
        "api_key",
        "apikey",
        "private_key",
        "access_key",
        "credentials",
        "Password1",
        "secrets",
    ],
)
def test_secret_like_key_rejected(key: str) -> None:
    raw = good_raw()
    raw["guardrails"][key] = "x"
    reject(raw, "looks like a secret")


def test_secret_like_role_name_rejected() -> None:
    raw = good_raw()
    raw["access"]["roles"]["Secret keeper"] = {"permissions": ["search"]}
    reject(raw, "looks like a secret")


def test_token_lifespan_minutes_is_accepted() -> None:
    # The real config carries access.token_lifespan_minutes and validates.
    assert not schema.is_secret_like_key("token_lifespan_minutes")
    assert schema.validate_config(good_raw())["access"]["token_lifespan_minutes"] == 15


def test_secret_check_runs_on_unknown_keys_too() -> None:
    raw = good_raw()
    raw["mystery"] = {"client_secret": "x"}
    reject(raw, "mystery.client_secret: key name looks like a secret")


@pytest.mark.parametrize(
    ("roles", "fragment"),
    [
        ({"Reader": {"permissions": ["*"]}}, "does not match"),
        ({"Reader": {"permissions": ["Search"]}}, "does not match"),
        ({"Reader": {"permissions": ["search", "search"]}}, "duplicate"),
        ({"Reader": {}}, "missing required key"),
        ({"Reader": {"permissions": ["search"], "extra": 1}}, "unknown key"),
        ({"": {"permissions": []}}, "must not be empty"),
        ({" Reader": {"permissions": []}}, "does not match"),
        ({"Reader": ["search"]}, "expected table"),
    ],
)
def test_roles_are_structurally_validated(roles: dict[str, Any], fragment: str) -> None:
    raw = good_raw()
    raw["access"]["roles"] = roles
    reject(raw, fragment)


def test_roles_semantic_seam_is_the_single_tightening_point(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WU2 tightens access.roles by replacing validate_access_roles; nothing else changes."""
    monkeypatch.setattr(
        schema, "validate_access_roles", lambda roles: ["no roles allowed"]
    )
    reject(good_raw(), "access.roles: no roles allowed")


@pytest.mark.parametrize(
    ("mutate", "fragment"),
    [
        (
            lambda r: r["budgets"].update(batch_usd="90"),
            "must not exceed monthly_total_cap_usd",
        ),
        (
            lambda r: r["fact_types"].update(high_impact=["unknown_type"]),
            "not in priority",
        ),
        (lambda r: r["fact_types"].update(priority=["a", "a"]), "duplicate"),
        (
            lambda r: r["scoring"]["priority_weights"].update(usage="0.20"),
            "must sum to 1",
        ),
        (
            lambda r: r["quality"]["plausibility"].update(percentage_min="101"),
            "percentage_min must not exceed",
        ),
        (
            lambda r: r["quality"]["plausibility"].update(molar_potency_min_molar="2"),
            "molar_potency_min_molar must not exceed",
        ),
        (
            lambda r: r["budgets"]["backfill_approval"].update(approved=True),
            "requires approved_by",
        ),
        (
            lambda r: r["budgets"]["backfill_approval"].update(approved_by="owner"),
            "to be empty",
        ),
        (
            lambda r: r["selection"].update(
                pilot_compounds=[
                    {"name": "a", "chembl_id": "CHEMBL1", "kras_mechanism": True},
                    {"name": "b", "chembl_id": "CHEMBL1", "kras_mechanism": False},
                ]
            ),
            "duplicate",
        ),
        (
            lambda r: r["selection"].update(
                pilot_compounds=[{"name": "a", "chembl_id": "CHEMBL1"}]
            ),
            "missing required key",
        ),
        (
            lambda r: r["selection"].update(
                pilot_compounds=[{"name": "a", "kras_mechanism": True}]
            ),
            "chembl_id: missing required key",
        ),
        (
            lambda r: r["display"]["policy"].pop("abstract"),
            "display.policy.abstract: missing",
        ),
        (
            lambda r: r["pricing"].update(models={"m": {"input_usd_per_million": "1"}}),
            "missing required key",
        ),
    ],
)
def test_cross_field_and_nested_rules(mutate: Any, fragment: str) -> None:
    raw = good_raw()
    mutate(raw)
    reject(raw, fragment)


def test_pricing_entry_accepted_and_parsed() -> None:
    raw = good_raw()
    raw["pricing"]["models"] = {
        "example.model-v1:0": {
            "input_usd_per_million": "3.00",
            "output_usd_per_million": "15",
        }
    }
    data = schema.validate_config(raw)
    assert data["pricing"]["models"]["example.model-v1:0"][
        "input_usd_per_million"
    ] == Decimal("3")


def test_every_error_is_reported_not_just_the_first() -> None:
    raw = good_raw()
    raw["access"]["token_lifespan_minutes"] = "x"
    raw["review"]["surprise"] = 1
    with pytest.raises(SchemaError) as info:
        schema.validate_config(raw)
    assert len(info.value.errors) >= 2


def test_section_and_audit_resource_sets_derive_from_the_schema() -> None:
    assert set(schema.SECTIONS) == {
        "access",
        "budgets",
        "pricing",
        "selection",
        "fact_types",
        "scoring",
        "review",
        "verification",
        "quality",
        "display",
        "guardrails",
        "retrieval",
        "operations",
        "terminology",
    }
    resources = schema.audit_resources()
    assert (
        "config:roles" in resources and "config:budgets.backfill_approval" in resources
    )
    assert len(resources) == len(schema.SECTIONS) + 2
    assert schema.action_for("config:roles") == "role_config_change"
    assert (
        schema.action_for("config:budgets.backfill_approval")
        == "backfill_approval_change"
    )
    assert schema.action_for("config:review") == "config_section_change"
    assert schema.resource_section("config:roles") == "access"
    assert schema.resource_section("config:nope") is None


# ------------------------------------------------- context-independent exact arithmetic


@pytest.fixture
def low_precision() -> Any:
    saved = decimal.getcontext().copy()
    decimal.getcontext().prec = 5
    decimal.getcontext().rounding = ROUND_DOWN
    try:
        yield
    finally:
        decimal.setcontext(saved)


def test_tight_budget_overrun_is_refused() -> None:
    # traces: AC-11.1.1
    raw = good_raw()
    raw["budgets"]["batch_usd"] = "100"
    raw["budgets"]["interactive_usd"] = "1E-30"
    reject(raw, "must not exceed monthly_total_cap_usd")


def test_budget_overrun_refused_under_low_ambient_precision(low_precision: Any) -> None:
    # traces: AC-11.1.1
    raw = good_raw()
    raw["budgets"]["batch_usd"] = "80.004"
    raw["budgets"]["interactive_usd"] = "20"
    reject(raw, "must not exceed monthly_total_cap_usd")


def test_budget_at_the_cap_still_accepted_under_low_ambient_precision(
    low_precision: Any,
) -> None:
    # traces: AC-11.1.1
    assert schema.validate_config(good_raw())["budgets"]["batch_usd"] == Decimal("80")


def test_priority_weights_sum_is_context_independent(low_precision: Any) -> None:
    # traces: AC-11.1.1
    raw = good_raw()
    raw["scoring"]["priority_weights"]["severity"] = "0.450000000000000000000000001"
    reject(raw, "must sum to 1")


# ------------------------------------------------------------------ round 4: mutation kills


def _approval(approved: bool, by: str, on: str) -> dict[str, Any]:
    raw = good_raw()
    raw["budgets"]["backfill_approval"] = {
        "approved": approved,
        "approved_by": by,
        "approved_on": on,
    }
    return raw


@pytest.mark.parametrize(("by", "on"), [("owner", ""), ("", "2026-11-29"), ("", "")])
def test_approved_true_needs_both_fields(by: str, on: str) -> None:
    # traces: AC-11.1.1
    reject(_approval(True, by, on), "requires approved_by and approved_on")


@pytest.mark.parametrize(("by", "on"), [("", "2026-11-29"), ("owner", "")])
def test_approved_false_needs_both_fields_empty(by: str, on: str) -> None:
    # traces: AC-11.1.1
    reject(_approval(False, by, on), "approved = false requires")


def test_approved_true_with_both_fields_accepted() -> None:
    # traces: AC-11.1.1
    data = schema.validate_config(_approval(True, "owner", "2026-11-29"))
    assert data["budgets"]["backfill_approval"]["approved"] is True


def test_nfd_string_inside_a_list_is_rejected() -> None:
    # traces: AC-11.1.1
    raw = good_raw()
    raw["selection"]["pilot_compounds"] = [
        {
            "name": unicodedata.normalize("NFD", "é"),
            "chembl_id": "CHEMBL1",
            "kras_mechanism": True,
        }
    ]
    reject(raw, "selection.pilot_compounds[0].name: string is not in Unicode NFC")


def test_pilot_compound_entries_carry_name_and_a_valid_chembl_id() -> None:
    # traces: AC-10.1.5
    raw = good_raw()
    raw["selection"]["pilot_compounds"] = [
        {"name": "sotorasib", "chembl_id": "CHEMBL4535757", "kras_mechanism": True},
        {"name": "MRTX1133", "chembl_id": "CHEMBL5314958", "kras_mechanism": False},
    ]
    data = schema.validate_config(raw)
    assert [c["chembl_id"] for c in data["selection"]["pilot_compounds"]] == [
        "CHEMBL4535757",
        "CHEMBL5314958",
    ]


def test_a_chembl_id_may_have_twelve_digits_but_not_thirteen() -> None:
    # traces: AC-10.1.5
    for digits, ok in (("1" * 12, True), ("1" * 13, False)):
        raw = good_raw()
        raw["selection"]["pilot_compounds"] = [
            {"name": "x", "chembl_id": f"CHEMBL{digits}", "kras_mechanism": True}
        ]
        if ok:
            schema.validate_config(raw)
        else:
            with pytest.raises(SchemaError):
                schema.validate_config(raw)


def test_pilot_compound_names_must_be_unique_too() -> None:
    # traces: AC-10.1.5
    raw = good_raw()
    raw["selection"]["pilot_compounds"] = [
        {"name": "sotorasib", "chembl_id": "CHEMBL1", "kras_mechanism": True},
        {"name": "sotorasib", "chembl_id": "CHEMBL2", "kras_mechanism": True},
    ]
    reject(raw, "pilot_compounds[1]: duplicate name 'sotorasib'")


@pytest.mark.parametrize(
    "bad",
    ["", "chembl4535757", "CHEMBL", "CHEMBL0", "CHEMBL12x", "4535757", " CHEMBL1"],
)
def test_pilot_compound_chembl_id_format_is_checked(bad: str) -> None:
    # traces: AC-10.1.5
    raw = good_raw()
    raw["selection"]["pilot_compounds"] = [
        {"name": "x", "chembl_id": bad, "kras_mechanism": True}
    ]
    with pytest.raises(SchemaError):
        schema.validate_config(raw)


def test_secret_like_key_inside_a_table_in_a_list_is_rejected() -> None:
    # traces: AC-11.1.1
    raw = good_raw()
    raw["selection"]["pilot_compounds"] = [
        {"name": "x", "chembl_id": "CHEMBL1", "kras_mechanism": True, "api_token": "t"}
    ]
    reject(raw, "selection.pilot_compounds[0].api_token: key name looks like a secret")


@pytest.mark.parametrize(
    ("section", "key", "value", "ok"),
    [
        ("access", "token_lifespan_minutes", 1, True),
        ("selection", "date_window_start_year", 2200, True),
        ("selection", "date_window_start_year", 2201, False),
        ("selection", "date_window_start_year", 1900, True),
        ("budgets", "backfill_cap_usd", "1" * 28, True),
        ("budgets", "backfill_cap_usd", "1" * 29, False),
        ("budgets", "backfill_cap_usd", "1E+40", True),
        ("budgets", "backfill_cap_usd", "1E+41", False),
        ("budgets", "backfill_cap_usd", "1E-40", True),
        ("budgets", "backfill_cap_usd", "1E-41", False),
        ("guardrails", "limitations_notice", "x" * 5000, True),
        ("guardrails", "limitations_notice", "x" * 5001, False),
    ],
)
def test_numeric_and_length_boundaries(
    section: str, key: str, value: Any, ok: bool
) -> None:
    # traces: AC-11.1.1
    raw = good_raw()
    raw[section][key] = value
    if ok:
        assert schema.validate_config(raw)[section][key] is not None
    else:
        with pytest.raises(SchemaError) as info:
            schema.validate_config(raw)
        expected = "exponent out of range|significant digits|must be <=|longer than"
        assert any(
            re.search(expected, e) and f"{section}.{key}" in e
            for e in info.value.errors
        ), info.value.errors


@pytest.mark.parametrize("name", ["manifest.toml", "MANIFEST.toml"])
def test_manifest_must_not_list_itself(name: str) -> None:
    # traces: AC-11.1.1
    with pytest.raises(SchemaError, match="must not list itself"):
        schema.validate_manifest({"files": [name]})


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ("../outside.toml", "does not match"),
        ("sub/dir.toml", "does not match"),
        ("a/../../x.toml", "does not match"),
        ("/abs/path.toml", "does not match"),
        ("a\\b.toml", "does not match"),
        ("notatoml.txt", "does not match"),
        (".hidden.toml", "does not match"),
        ("", "must not be empty"),
    ],
)
def test_manifest_entry_must_be_a_plain_toml_filename(bad: str, message: str) -> None:
    # traces: AC-11.1.1
    with pytest.raises(SchemaError, match=message):
        schema.validate_manifest({"files": [bad]})


@pytest.mark.parametrize(
    ("pair", "low", "high", "ok"),
    [
        ("percentage", "50", "50", True),
        ("percentage", "50", "49", False),
        ("molar_potency", "1E-6", "1E-6", True),
        ("molar_potency", "2", "1", False),
    ],
)
def test_plausibility_bounds_are_inclusive(
    pair: str, low: str, high: str, ok: bool
) -> None:
    # traces: AC-11.1.1
    raw = good_raw()
    plaus = raw["quality"]["plausibility"]
    suffix = "" if pair == "percentage" else "_molar"
    plaus[f"{pair}_min{suffix}"] = low
    plaus[f"{pair}_max{suffix}"] = high
    if ok:
        schema.validate_config(raw)
    else:
        reject(raw, f"{pair}_min{suffix} must not exceed {pair}_max{suffix}")
