"""License normalisation and the import gate (AC-10.1.4)."""

from __future__ import annotations

import json
import logging
from pathlib import Path

import pytest

from kras.config.types import LoadedConfig
from kras.connectors.license_gate import (
    CLASS_MISSING,
    CLASS_NO_CC,
    CLASS_UNKNOWN,
    ImportDecision,
    LicenseGate,
    decisions_key,
    normalise_license,
    write_decisions,
)
from kras.connectors.pmc_oa import PmcOaConnector
from kras.runner import InMemoryObjectStore, Item, PipelineRunner
from tests.support.source_files import LocalSandbox, StepClock, stage_pmc_list
from tests.unit.connectors.conftest import config_with_allowlist


# traces: AC-10.1.4
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # PMC OA file list spellings
        ("CC BY", "CC-BY"),
        ("CC BY-SA", "CC-BY-SA"),
        ("CC BY-NC", "CC-BY-NC"),
        ("CC BY-NC-SA", "CC-BY-NC-SA"),
        ("CC BY-ND", "CC-BY-ND"),
        ("CC BY-NC-ND", "CC-BY-NC-ND"),
        ("CC0", "CC0"),
        ("NO-CC CODE", CLASS_NO_CC),
        # other spellings
        ("cc-by", "CC-BY"),
        ("CC_BY_4.0", "CC-BY"),
        ("cc by 3.0", "CC-BY"),
        ("CC-BY-SA-4.0", "CC-BY-SA"),
        ("  CC BY-NC  ", "CC-BY-NC"),
        ("cc-by-nc-nd/4.0", "CC-BY-NC-ND"),
        ("CC0 1.0", "CC0"),
        ("cc0-universal", "CC0"),
        ("https://creativecommons.org/licenses/by/4.0/", "CC-BY"),
        ("http://creativecommons.org/licenses/by-nc-sa/3.0/", "CC-BY-NC-SA"),
        ("https://creativecommons.org/licenses/by-nd/4.0/legalcode", "CC-BY-ND"),
        ("https://creativecommons.org/publicdomain/zero/1.0/", "CC0"),
        ("other", CLASS_NO_CC),
        ("None", CLASS_NO_CC),
        # missing
        (None, CLASS_MISSING),
        ("", CLASS_MISSING),
        ("   \t", CLASS_MISSING),
        # unknown: never guessed
        ("Publisher custom terms", CLASS_UNKNOWN),
        ("public domain", CLASS_UNKNOWN),
        ("CC BY 3.0 US", CLASS_UNKNOWN),
        ("cc-by-xyz", CLASS_UNKNOWN),
        ("CC0-evil", CLASS_UNKNOWN),
        (
            "pubmed-abstract",
            CLASS_UNKNOWN,
        ),  # a source string cannot claim the abstract class
        ("GPL-3.0", CLASS_UNKNOWN),
        ("CC BY/", "CC-BY"),  # a trailing separator is not part of the class
        ("CC BY 4.0 NC", CLASS_UNKNOWN),  # a term after the version is not guessed
        ("https://creativecommonsXorg/licenses/by/", CLASS_UNKNOWN),  # look-alike host
    ],
)
def test_normalisation_table(raw: str | None, expected: str) -> None:
    assert normalise_license(raw) == expected


# traces: AC-10.1.4
def test_normalisation_is_deterministic_and_idempotent_on_its_classes() -> None:
    for raw in ("CC BY-NC", "cc by-nc", "CC_BY_NC", "CC-BY-NC-4.0"):
        assert normalise_license(raw) == "CC-BY-NC"
    for cls in ("CC0", "CC-BY", "CC-BY-SA", "CC-BY-NC", "CC-BY-NC-SA", "CC-BY-ND"):
        assert normalise_license(cls) == cls


# traces: AC-10.1.4
def test_default_allowlist_allows_the_six_classes_and_refuses_the_rest(
    cfg: LoadedConfig,
) -> None:
    gate = LicenseGate(cfg.get("selection.license_allowlist"))
    assert gate.allowlist == {
        "CC0",
        "CC-BY",
        "CC-BY-SA",
        "CC-BY-NC",
        "CC-BY-NC-SA",
        "pubmed-abstract",
    }
    allowed = {
        raw: gate.decide(doc_id=f"PMC:{i}", source="pmc_oa", license_raw=raw).allowed
        for i, raw in enumerate(
            [
                "CC BY",
                "CC BY-NC",
                "CC BY-NC-SA",
                "CC0",
                "CC BY-ND",
                "CC BY-NC-ND",
                "NO-CC CODE",
                None,
                "weird",
            ]
        )
    }
    assert [k for k, v in allowed.items() if v] == [
        "CC BY",
        "CC BY-NC",
        "CC BY-NC-SA",
        "CC0",
    ]


# traces: AC-10.1.4
def test_decision_records_id_license_and_reason_and_logs_a_refusal(
    cfg: LoadedConfig, caplog: pytest.LogCaptureFixture
) -> None:
    gate = LicenseGate(cfg.get("selection.license_allowlist"))
    with caplog.at_level(logging.INFO, logger="kras.connectors.license_gate"):
        denied = gate.decide(
            doc_id="PMID:7#fulltext", source="pmc_oa", license_raw="CC BY-NC-ND"
        )
        allowed = gate.decide(
            doc_id="PMID:8#fulltext", source="pmc_oa", license_raw="CC BY"
        )
    assert (denied.allowed, denied.license_class) == (False, "CC-BY-NC-ND")
    assert denied.license_raw == "CC BY-NC-ND"
    assert denied.reason == "license class CC-BY-NC-ND is not on the license allowlist"
    assert allowed.allowed and allowed.reason == "license is on the allowlist"
    logged = [r.getMessage() for r in caplog.records]
    assert len(logged) == 1  # only the refusal is logged
    assert "PMID:7#fulltext" in logged[0] and "CC BY-NC-ND" in logged[0]
    assert "not on the license allowlist" in logged[0]


# traces: AC-10.1.4
@pytest.mark.parametrize(
    ("raw", "fragment"),
    [
        (None, "license is missing"),
        ("", "license is missing"),
        ("Publisher custom terms", "is not recognised"),
        ("NO-CC CODE", "class NO-CC is not on the license allowlist"),
    ],
)
def test_missing_and_unknown_licenses_are_not_imported_with_a_reason(
    gate: LicenseGate, raw: str | None, fragment: str
) -> None:
    decision = gate.decide(doc_id="PMC:1", source="pmc_oa", license_raw=raw)
    assert decision.allowed is False and fragment in decision.reason


# traces: AC-10.1.4
def test_log_and_record_escape_control_characters_from_remote_data(
    gate: LicenseGate, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="kras.connectors.license_gate"):
        decision = gate.decide(
            doc_id="PMC:1\nINFO forged", source="pmc_oa", license_raw="x\ny\x1b[0m"
        )
    assert decision.license_raw == "x\\x0ay\\x1b[0m"
    line = caplog.records[0].getMessage()
    assert "\n" not in line and "\x1b" not in line


# traces: AC-10.1.4
def test_overlong_license_text_is_truncated_in_the_record(gate: LicenseGate) -> None:
    decision = gate.decide(doc_id="PMC:1", source="pmc_oa", license_raw="x" * 5000)
    assert decision.license_raw is not None and len(decision.license_raw) < 300
    assert decision.license_raw == "x" * 200 + "...[truncated]"
    assert len(decision.license_raw) == 200 + len("...[truncated]")


# traces: AC-10.1.4
def test_license_text_of_exactly_the_cap_is_kept_whole(gate: LicenseGate) -> None:
    raw = "x" * 200
    decision = gate.decide(doc_id="PMC:1", source="pmc_oa", license_raw=raw)
    assert decision.license_raw == raw


# traces: AC-10.1.4
def test_changing_the_allowlist_changes_the_decision_with_no_code_change(
    tmp_path: Path, cfg: LoadedConfig
) -> None:
    """The same gate code and the same documents; only configuration differs."""
    docs = ["CC BY", "CC BY-NC", "CC BY-ND", "NO-CC CODE"]
    default = LicenseGate(cfg.get("selection.license_allowlist"))
    narrowed_cfg = config_with_allowlist(tmp_path, ["CC0", "CC-BY", "pubmed-abstract"])
    widened_cfg = config_with_allowlist(
        tmp_path / "w",
        [
            "CC0",
            "CC-BY",
            "CC-BY-SA",
            "CC-BY-NC",
            "CC-BY-NC-SA",
            "CC-BY-ND",
            "pubmed-abstract",
        ],
    )

    def verdicts(config: LoadedConfig) -> list[bool]:
        gate = LicenseGate(config.get("selection.license_allowlist"))
        return [
            gate.decide(doc_id=f"D:{i}", source="x", license_raw=d).allowed
            for i, d in enumerate(docs)
        ]

    assert verdicts(cfg) == [True, True, False, False]
    assert verdicts(narrowed_cfg) == [
        True,
        False,
        False,
        False,
    ]  # CC BY-NC no longer imported
    assert verdicts(widened_cfg) == [True, True, True, False]  # ND now imported
    assert (
        default.allowlist
        != LicenseGate(narrowed_cfg.get("selection.license_allowlist")).allowlist
    )


# traces: AC-10.1.4
def test_a_stage_rerun_after_an_allowlist_change_decides_again(
    tmp_path: Path,
    raw_dir: Path,
    store: InMemoryObjectStore,
    cfg: LoadedConfig,
    sandbox: LocalSandbox,
) -> None:
    """End to end through the runner: the decision stage declares the allowlist key, so the
    outputs of a run under the old allowlist are not reused under the new one."""
    name = stage_pmc_list(raw_dir)
    conn = PmcOaConnector(
        raw_dir=raw_dir,
        store=store,
        clock=StepClock(),
        run_id="run-001",
        sandbox=sandbox,
    )
    f = conn.describe(name, "file-list", release="2026-12-01")
    parsed = PipelineRunner(
        store, cfg, clock=StepClock(), new_run_id=lambda: "run-001"
    ).run_stage(conn.parse_list_stage(), [f.to_item()])
    parsed_item = Item(f.item_id, store.objects[parsed.outcomes[0].output_key or ""])

    def decide(config: LoadedConfig, run_id: str) -> dict[str, bool]:
        gate = LicenseGate(config.get("selection.license_allowlist"))
        runner = PipelineRunner(
            store, config, clock=StepClock(), new_run_id=lambda: run_id
        )
        result = runner.run_stage(conn.decisions_stage(gate, config), [parsed_item])
        rows = [
            json.loads(line)
            for line in store.objects[result.outcomes[0].output_key or ""].splitlines()
        ]
        return {r["doc_id"]: r["allowed"] for r in rows}

    default = decide(cfg, "run-d1")
    nc_off = decide(
        config_with_allowlist(
            tmp_path, ["CC0", "CC-BY", "CC-BY-SA", "pubmed-abstract"]
        ),
        "run-d2",
    )
    assert default["PMID:100001#fulltext"] is True  # CC BY-NC
    assert nc_off["PMID:100001#fulltext"] is False  # the same document, config only
    assert (
        default["PMC:PMC9000004#fulltext"] is True
        and nc_off["PMC:PMC9000004#fulltext"] is True
    )
    # and a repeat under the same config is a skip (idempotent), not a second decision
    again = PipelineRunner(
        store, cfg, clock=StepClock(), new_run_id=lambda: "run-d3"
    ).run_stage(
        conn.decisions_stage(LicenseGate(cfg.get("selection.license_allowlist")), cfg),
        [parsed_item],
    )
    assert again.outcomes[0].status == "skipped"


# traces: AC-10.1.4
def test_decisions_are_recorded_for_every_document_allowed_or_not(
    gate: LicenseGate, store: InMemoryObjectStore
) -> None:
    decisions: list[ImportDecision] = [
        gate.decide(doc_id="PMID:1#fulltext", source="pmc_oa", license_raw="CC BY"),
        gate.decide(doc_id="PMID:2#fulltext", source="pmc_oa", license_raw="CC BY-ND"),
    ]
    key = write_decisions(store, "pmc_oa", "run-001", decisions)
    assert key == decisions_key("pmc_oa", "run-001")
    rows = json.loads(store.objects[key])
    assert [(r["doc_id"], r["allowed"]) for r in rows] == [
        ("PMID:1#fulltext", True),
        ("PMID:2#fulltext", False),
    ]
    assert rows[1]["license_class"] == "CC-BY-ND" and rows[1]["work_id"] == "PMID:2"


# traces: AC-10.1.4
def test_decision_keys_are_validated() -> None:
    with pytest.raises(ValueError, match="run id"):
        decisions_key("pmc_oa", "../x")
