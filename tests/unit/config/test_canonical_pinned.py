"""D-2 canonical JSON and pinned hashes. Any canonicalization change must fail here."""

from __future__ import annotations

import hashlib
from decimal import Decimal
from pathlib import Path

import pytest

from kras.config import canonical
from kras.config.canonical import canonical_decimal, canonical_json
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import REPO_ROOT, load

pytestmark = pytest.mark.unit

PINNED_DIR = REPO_ROOT / "tests" / "fixtures" / "config_pinned"

# Pinned literals (design D-2). The fixture carries decimals with trailing zeros ("80.00",
# "100.0"), exponent forms ("2E+1", "1E-12"), a negative zero ("-0.00") and non-ASCII NFC
# text ("révisé", role "Réviseur"). Changing canonicalization changes these on purpose.
PINNED_CONFIG_VERSION = (
    "sha256:61951e1376f21a8f2db0bdbae4b4415226a732dd7a2ca30155015d524606c4b2"
)
# WU17 re-pin: the new `terminology` section (terminology.synonym_overrides, three sample
# overrides in the fixture) changes the overall config version and nothing else.
# WU16 re-pin: the fixture gained operations.raw_download_path and operations.archive_path
# (two new required schema keys), which changes the overall config version and nothing else
# (the roles, access-audit and budgets-section pins below are unchanged).
PINNED_KEY_VERSION_ROLES = (
    "sha256:278ccf8e8e20bf5f3157022c4ea9a36d0623ab5826c4b945668138de789ec270"
)
PINNED_AUDIT_CONFIG_ACCESS = (
    "sha256:8b9a9e12be64e78dcf5bf3922c976cc9e54fec7f8bcceb996e947c4a9ac0e657"
)
PINNED_SECTION_BUDGETS = (
    "sha256:430f1fb5019208b548c27b5ad6b9ae302688dd3ff95badf32ceb16330d952f09"
)


def test_pinned_fixture_hashes_to_pinned_literals() -> None:
    # traces: AC-11.1.2
    cfg = load(FakeWorld(), PINNED_DIR)
    assert cfg.version == PINNED_CONFIG_VERSION
    assert cfg.key_version("access.roles") == PINNED_KEY_VERSION_ROLES
    assert cfg.audit_versions["config:access"] == PINNED_AUDIT_CONFIG_ACCESS
    assert cfg.section_versions["budgets"] == PINNED_SECTION_BUDGETS


def test_fixture_really_covers_the_required_value_shapes() -> None:
    cfg = load(FakeWorld(), PINNED_DIR)
    assert (
        str(cfg.get("budgets.batch_usd")) == "80.00"
    )  # trailing zeros kept in the value
    assert cfg.get("budgets.interactive_usd") == Decimal("2E+1")  # exponent form
    assert cfg.get("quality.plausibility.percentage_min").is_signed()  # negative zero
    assert "révisé" in cfg.get("guardrails.limitations_notice")
    assert "Réviseur" in cfg.get("access.roles")


def test_equal_decimals_hash_equal() -> None:
    a = canonical.sha256_version({"x": Decimal("1.50")})
    b = canonical.sha256_version({"x": Decimal("1.5")})
    c = canonical.sha256_version({"x": Decimal("15E-1")})
    assert a == b == c


def test_canonical_json_bytes_and_independent_hash() -> None:
    obj = {"b": Decimal("1.50"), "a": "é", "c": [True, None, 3]}
    text = canonical_json(obj)
    assert text == '{"a":"é","b":"1.5","c":[true,null,3]}'
    expected = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    assert canonical.sha256_version(obj) == expected
    # Independently computed once with hashlib over these exact bytes.
    assert canonical.sha256_version({"a": "é"}) == (
        "sha256:" + hashlib.sha256('{"a":"é"}'.encode()).hexdigest()
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("1.50", "1.5"),
        ("1E+2", "100"),
        ("-0.00", "0"),
        ("0", "0"),
        ("0.00", "0"),
        ("-0", "0"),
        ("100", "100"),
        ("0.068", "0.068"),
        ("0.0680", "0.068"),
        ("1E-12", "0.000000000001"),
        ("-12.50", "-12.5"),
        ("123456789012345678901234567.8", "123456789012345678901234567.8"),
    ],
)
def test_canonical_decimal_examples(value: str, expected: str) -> None:
    assert canonical_decimal(Decimal(value)) == expected


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity", "sNaN"])
def test_canonical_decimal_rejects_non_finite(bad: str) -> None:
    with pytest.raises(ValueError, match="non-finite"):
        canonical_decimal(Decimal(bad))


def test_canonical_decimal_refuses_what_normalize_would_round() -> None:
    with pytest.raises(ValueError, match="significant digits"):
        canonical_decimal(Decimal("1." + "0" * 10 + "1" * 20))


def test_canonical_json_rejects_floats_nan_and_non_string_keys() -> None:
    with pytest.raises(TypeError):
        canonical_json({"x": 1.5})
    with pytest.raises(TypeError):
        canonical_json({"x": float("nan")})
    with pytest.raises(TypeError):
        canonical_json({1: "a"})
    with pytest.raises(TypeError):
        canonical_json({"x": object()})


def test_audit_value_hashes_to_audit_version_and_excludes_named_keys() -> None:
    cfg = load(FakeWorld(), PINNED_DIR)
    for resource, version in cfg.audit_versions.items():
        digest = hashlib.sha256(cfg.audit_value(resource).encode("utf-8")).hexdigest()
        assert version == "sha256:" + digest
    access = cfg.audit_value("config:access")
    assert "roles" not in access and "token_lifespan_minutes" in access
    assert "backfill_approval" not in cfg.audit_value("config:budgets")
    assert cfg.audit_value("config:budgets.backfill_approval") == (
        '{"budgets.backfill_approval":{"approved":false,"approved_by":"","approved_on":""}}'
    )


def test_section_versions_use_full_section_but_audit_versions_do_not() -> None:
    cfg = load(FakeWorld(), PINNED_DIR)
    full = canonical.sha256_version({"access": dict(cfg.get("access"))})
    assert cfg.section_versions["access"] == full
    assert cfg.audit_versions["config:access"] != full


def test_key_version_is_hash_over_dotted_key_and_value() -> None:
    cfg = load(FakeWorld(), PINNED_DIR)
    assert cfg.key_version("retrieval.rrf_k") == canonical.sha256_version(
        {"retrieval.rrf_k": 60}
    )
    with pytest.raises(KeyError):
        cfg.key_version("retrieval.nope")


def test_editing_one_named_key_changes_exactly_one_audit_version(
    tmp_path: Path,
) -> None:
    import shutil

    from tests.fakes.config_dirs import edit

    dest = tmp_path / "config"
    shutil.copytree(PINNED_DIR, dest)
    before = load(FakeWorld(), dest)
    edit(dest, "access.toml", '["search", "read_content"]', '["search"]')
    after = load(FakeWorld(), dest)
    changed = {
        r
        for r in before.audit_versions
        if before.audit_versions[r] != after.audit_versions[r]
    }
    assert changed == {"config:roles"}  # a single edit never produces two events


def test_ambient_decimal_context_cannot_change_versions() -> None:
    # traces: AC-11.1.2
    import decimal

    saved = decimal.getcontext().copy()
    try:
        decimal.getcontext().prec = 5
        decimal.getcontext().rounding = decimal.ROUND_DOWN
        cfg = load(FakeWorld(), PINNED_DIR)  # includes the weights-sum check at load
        assert cfg.version == PINNED_CONFIG_VERSION
        assert cfg.key_version("access.roles") == PINNED_KEY_VERSION_ROLES
        assert cfg.audit_versions["config:access"] == PINNED_AUDIT_CONFIG_ACCESS
        assert cfg.section_versions["budgets"] == PINNED_SECTION_BUDGETS
        assert (
            canonical_decimal(Decimal("123456789.123456789")) == "123456789.123456789"
        )
    finally:
        decimal.setcontext(saved)


def test_idempotency_key_pinned_literal() -> None:
    # traces: AC-0.5.1
    assert canonical.idempotency_key("config:a", None, "sha256:x", None) == (
        "sha256:e3c5ba953e447b9d4d859151baf90d67902cff65c251c4e700408497699970d2"
    )


def test_canonical_decimal_boundary_of_28_and_29_digits() -> None:
    # traces: AC-11.1.2
    assert canonical_decimal(Decimal("1" * 28)) == "1" * 28
    with pytest.raises(ValueError, match="significant digits"):
        canonical_decimal(Decimal("1" * 29))


@pytest.mark.parametrize("dotted", ["access", "a.b.c"])
def test_compute_versions_rejects_malformed_named_audit_keys(dotted: str) -> None:
    # traces: AC-11.1.2
    with pytest.raises(ValueError, match="named audit key"):
        canonical.compute_versions({"a": {"b": {}}}, {"config:x": dotted})
