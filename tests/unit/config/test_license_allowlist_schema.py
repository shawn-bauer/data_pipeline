"""``selection.license_allowlist`` accepts only license classes the gate can produce (WU16 QA
round 1, finding 2): the sentinel classes ``MISSING`` and ``UNKNOWN``, the refusal class
``NO-CC`` and any invented class make the configuration refuse to load, so a typo or a bad edit
can never turn "no license" into "allowed"."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from kras.config import schema
from kras.config.loader import read_raw
from kras.config.types import SchemaError
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import REAL_CONFIG, load

pytestmark = pytest.mark.unit

KEY = "selection.license_allowlist"


def with_allowlist(value: Any) -> dict[str, Any]:
    raw = copy.deepcopy(read_raw(REAL_CONFIG)[0])
    raw["selection"]["license_allowlist"] = value
    return raw


# traces: AC-10.1.4
@pytest.mark.parametrize(
    "bad",
    [
        ["CC0", "UNKNOWN"],
        ["MISSING"],
        ["NO-CC"],
        ["CC-BY", "Made-Up-Class"],
        ["cc-by"],  # classes are spelled exactly as the gate produces them
        ["CC-BY-4.0"],
        ["pubmed-abstract-2"],
    ],
)
def test_sentinel_refusal_and_invented_classes_are_refused_at_load(
    bad: list[str],
) -> None:
    with pytest.raises(SchemaError, match=KEY):
        schema.validate_config(with_allowlist(bad))


# traces: AC-10.1.4
@pytest.mark.parametrize(
    "good",
    [
        ["CC0"],
        ["CC0", "CC-BY", "CC-BY-SA", "CC-BY-NC", "CC-BY-NC-SA", "pubmed-abstract"],
        ["CC-BY-ND", "CC-BY-NC-ND", "pubmed-abstract"],
    ],
)
def test_every_class_the_gate_can_allow_is_accepted(good: list[str]) -> None:
    schema.validate_config(with_allowlist(good))


# traces: AC-10.1.4
def test_the_real_selection_config_still_loads_and_holds_only_allowlistable_classes() -> (
    None
):
    cfg = load(FakeWorld(), REAL_CONFIG)
    allowlist = cfg.get(KEY)
    assert "pubmed-abstract" in allowlist
    assert set(allowlist) <= set(schema.ALLOWLISTABLE_LICENSE_CLASSES)
