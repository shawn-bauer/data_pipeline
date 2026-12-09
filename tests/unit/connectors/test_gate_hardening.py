"""License gate hardening (WU16 QA round 1): URL normalisation that cannot fail open, an
allowlist that cannot name sentinel classes, and a gate that cannot drift from the runner's
configuration."""

from __future__ import annotations

from pathlib import Path

import pytest

from kras.config.types import LoadedConfig
from kras.connectors import license_gate
from kras.connectors.license_gate import (
    ABSTRACT_CLASS,
    CLASS_MISSING,
    CLASS_NO_CC,
    CLASS_UNKNOWN,
    LicenseGate,
    normalise_license,
)
from kras.connectors.pmc_oa import PmcOaConnector
from kras.connectors.pubmed import PubmedConnector
from tests.support.source_files import LocalSandbox, StepClock
from tests.unit.connectors.conftest import config_with_allowlist

# --- finding 1: a CC URL decides only when it is the whole string ----------------------------------


# traces: AC-10.1.4
@pytest.mark.parametrize(
    "raw",
    [
        "CC BY-NC-ND (formerly creativecommons.org/licenses/by/4.0/)",
        "CC BY-NC-ND creativecommons.org/licenses/by/4.0/",
        "see https://creativecommons.org/licenses/by/4.0/ for the terms",
        "https://creativecommons.org/licenses/by/4.0/ and publisher terms",
        "https://creativecommons.org/licenses/by/4.0/?utm=x",
    ],
)
def test_a_cc_url_embedded_in_other_text_does_not_decide_the_class(raw: str) -> None:
    assert normalise_license(raw) == CLASS_UNKNOWN


# traces: AC-10.1.4
@pytest.mark.parametrize(
    "raw",
    [
        "evilcreativecommons.org/licenses/by/",
        "https://evilcreativecommons.org/licenses/by/4.0/",
        "https://creativecommons.org.evil.example/licenses/by/4.0/",
        "https://example.com/creativecommons.org/licenses/by/4.0/",
        "https://notcreativecommons.org/publicdomain/zero/1.0/",
    ],
)
def test_a_look_alike_host_is_unknown(raw: str) -> None:
    assert normalise_license(raw) == CLASS_UNKNOWN


# traces: AC-10.1.4
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://creativecommons.org/licenses/by/4.0/", "CC-BY"),
        ("creativecommons.org/licenses/by/", "CC-BY"),
        ("http://www.creativecommons.org/licenses/by-sa/3.0", "CC-BY-SA"),
        ("HTTPS://CREATIVECOMMONS.ORG/LICENSES/BY-NC/2.5/", "CC-BY-NC"),
        ("  https://creativecommons.org/licenses/by-nc-sa/4.0/  ", "CC-BY-NC-SA"),
        ("https://creativecommons.org/licenses/by-nd/4.0/legalcode", "CC-BY-ND"),
        ("https://creativecommons.org/publicdomain/zero/1.0/", "CC0"),
        ("https://creativecommons.org/publicdomain/zero/1.0", "CC0"),
        ("creativecommons.org/publicdomain/zero/", "CC0"),
    ],
)
def test_a_whole_string_cc_url_still_maps_to_its_class(raw: str, expected: str) -> None:
    assert normalise_license(raw) == expected


# --- finding 2: the allowlist cannot name sentinel or invented classes -----------------------------


# traces: AC-10.1.4
@pytest.mark.parametrize(
    "bad",
    [
        CLASS_MISSING,
        CLASS_UNKNOWN,
        CLASS_NO_CC,
        "cc-by",
        "CC-BY-4.0",
        "Made-Up",
        "",
        "pubmed-abstractx",
    ],
)
def test_the_gate_refuses_to_be_built_with_a_sentinel_or_unknown_class(
    bad: str,
) -> None:
    with pytest.raises(ValueError, match="allowlist"):
        LicenseGate(["CC0", bad])


# traces: AC-10.1.4
def test_a_gate_over_every_allowlistable_class_is_built_and_matches_the_normaliser() -> (
    None
):
    spellings = [
        "CC0",
        "CC BY",
        "CC BY-SA",
        "CC BY-NC",
        "CC BY-NC-SA",
        "CC BY-ND",
        "CC BY-NC-ND",
        "NO-CC CODE",
        "nonsense",
        None,
    ]
    produced = {normalise_license(s) for s in spellings}
    expected = (produced - {CLASS_MISSING, CLASS_UNKNOWN, CLASS_NO_CC}) | {
        ABSTRACT_CLASS
    }
    allowlistable = license_gate.ALLOWLISTABLE_CLASSES
    assert set(allowlistable) == expected
    assert LicenseGate(allowlistable).allowlist == expected


# traces: AC-10.1.4
def test_the_real_selection_config_builds_a_gate(cfg: LoadedConfig) -> None:
    assert LicenseGate(cfg.get("selection.license_allowlist")).allowlist


# --- finding 3: the gate and the runner's config cannot drift --------------------------------------


def connectors(
    raw_dir: Path, store: object, sandbox: LocalSandbox
) -> list[PubmedConnector | PmcOaConnector]:
    kw = {
        "raw_dir": raw_dir,
        "store": store,
        "clock": StepClock(),
        "run_id": "run-001",
        "sandbox": sandbox,
    }
    return [PubmedConnector(**kw), PmcOaConnector(**kw)]  # type: ignore[arg-type]


# traces: AC-10.1.4
def test_a_gate_that_differs_from_the_runner_config_is_refused_at_stage_build(
    tmp_path: Path,
    raw_dir: Path,
    store: object,
    cfg: LoadedConfig,
    sandbox: LocalSandbox,
) -> None:
    narrower = config_with_allowlist(tmp_path, ["CC0", "pubmed-abstract"])
    drifted = LicenseGate(narrower.get("selection.license_allowlist"))
    for conn in connectors(raw_dir, store, sandbox):
        with pytest.raises(ValueError, match="does not match"):
            conn.decisions_stage(drifted, cfg)


# traces: AC-10.1.4
def test_a_gate_built_from_the_runner_config_is_accepted(
    raw_dir: Path, store: object, cfg: LoadedConfig, sandbox: LocalSandbox
) -> None:
    gate = LicenseGate(cfg.get("selection.license_allowlist"))
    for conn in connectors(raw_dir, store, sandbox):
        stage = conn.decisions_stage(gate, cfg)
        assert stage.config_keys == ("selection.license_allowlist",)
