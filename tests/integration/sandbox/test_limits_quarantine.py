"""Size, decompression, CPU, memory and time limits lead to quarantine with a reason, and
DTD/XXE inputs are refused inside the sandbox (AC-2.5.1, AC-2.5.3), on the local Docker engine."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from kras.sandbox.harness import SandboxConfigError
from kras.sandbox.quarantine import QuarantineReason, quarantine_key
from tests.integration.sandbox.conftest import MIB, TEST_LIMITS, SandboxFactory
from tests.support.sandbox_fixtures import (
    gzip_bomb,
    oversize_file,
    write_gzip,
    zip_bomb,
)
from tests.unit.sandbox.conftest import FIXTURES

pytestmark = pytest.mark.integration

PARSER = "sbx_parsers"
RUN = {"run_id": "run-1", "stage": "it"}


def stored(store_objects: dict[str, bytes], key: str | None) -> dict[str, object]:
    assert key is not None
    data = json.loads(store_objects[key])
    assert isinstance(data, dict)
    return data


# traces: AC-2.5.3
def test_oversize_file_is_quarantined_as_size_limit(
    make_sandbox: SandboxFactory, tmp_path: Path
) -> None:
    sbx, store = make_sandbox()
    big = oversize_file(tmp_path / "big.bin", TEST_LIMITS.max_input_bytes + 1)
    result = sbx.run(f"{PARSER}:echo", big, item_id="big-1", **RUN)
    rec = result.quarantine
    assert rec is not None
    assert rec.reason is QuarantineReason.SIZE_LIMIT
    assert rec.observed["input_bytes"] == TEST_LIMITS.max_input_bytes + 1
    assert rec.limits["max_input_bytes"] == TEST_LIMITS.max_input_bytes
    assert result.quarantine_key == quarantine_key("it", "run-1", "big-1")
    assert stored(store.objects, result.quarantine_key)["reason"] == "SIZE_LIMIT"


# traces: AC-2.5.3
def test_gzip_bomb_is_quarantined_as_decompression_limit(
    make_sandbox: SandboxFactory, tmp_path: Path
) -> None:
    sbx, store = make_sandbox()
    bomb = gzip_bomb(tmp_path / "bomb.gz", 256 * MIB)
    assert bomb.stat().st_size < 1 * MIB
    result = sbx.run(f"{PARSER}:echo", bomb, item_id="bomb-1", **RUN)
    rec = result.quarantine
    assert rec is not None
    assert rec.reason is QuarantineReason.DECOMPRESSION_LIMIT
    assert isinstance(rec.observed["decompressed_bytes"], int)
    seen = rec.observed["decompressed_bytes"]  # stopped early, not after 256 MiB
    assert isinstance(seen, int)
    assert seen < 16 * MIB
    assert rec.input_bytes == bomb.stat().st_size
    assert rec.input_sha256 is not None
    assert stored(store.objects, result.quarantine_key)["item_id"] == "bomb-1"


# traces: AC-2.5.3
def test_zip_bomb_is_quarantined_as_decompression_limit(
    make_sandbox: SandboxFactory, tmp_path: Path
) -> None:
    sbx, _ = make_sandbox()
    bomb = zip_bomb(tmp_path / "bomb.zip", 8 * MIB, members=1)
    result = sbx.run(f"{PARSER}:read_all_members", bomb, item_id="zbomb-1", **RUN)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.DECOMPRESSION_LIMIT


# traces: AC-2.5.3
def test_zip_with_too_many_members_is_quarantined(
    make_sandbox: SandboxFactory, tmp_path: Path
) -> None:
    sbx, _ = make_sandbox()
    members = TEST_LIMITS.max_archive_members + 1
    many = zip_bomb(tmp_path / "many.zip", 10, members=members)
    result = sbx.run(f"{PARSER}:read_all_members", many, item_id="many-1", **RUN)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.DECOMPRESSION_LIMIT
    assert "member count" in result.quarantine.message


# traces: AC-2.5.3
def test_cpu_limit_quarantines_a_parser_that_spins(
    make_sandbox: SandboxFactory, tmp_path: Path
) -> None:
    sbx, _ = make_sandbox(replace(TEST_LIMITS, cpu_seconds=1, wall_seconds=60))
    path = tmp_path / "x"
    path.write_bytes(b"x")
    result = sbx.run(f"{PARSER}:spin", path, item_id="spin-1", **RUN)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.CPU_LIMIT
    assert result.quarantine.limits["cpu_seconds"] == 1


# traces: AC-2.5.3
def test_wall_clock_limit_quarantines_a_parser_that_never_finishes(
    make_sandbox: SandboxFactory, tmp_path: Path
) -> None:
    sbx, _ = make_sandbox(replace(TEST_LIMITS, wall_seconds=3))
    path = tmp_path / "x"
    path.write_bytes(b"x")
    result = sbx.run(f"{PARSER}:sleep_forever", path, item_id="sleep-1", **RUN)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.TIME_LIMIT
    assert result.quarantine.limits["wall_seconds"] == 3


# traces: AC-2.5.3
def test_memory_limit_quarantines_a_parser_that_allocates_too_much(
    make_sandbox: SandboxFactory, tmp_path: Path
) -> None:
    sbx, _ = make_sandbox(replace(TEST_LIMITS, memory_bytes=64 * MIB, wall_seconds=60))
    path = tmp_path / "x"
    path.write_bytes(b"x")
    result = sbx.run(f"{PARSER}:hog_memory", path, item_id="mem-1", **RUN)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.MEMORY_LIMIT
    assert result.quarantine.limits["memory_bytes"] == 64 * MIB


# traces: AC-2.5.3
def test_output_over_the_limit_is_quarantined(
    make_sandbox: SandboxFactory, tmp_path: Path
) -> None:
    sbx, _ = make_sandbox()
    path = tmp_path / "x"
    path.write_bytes(b"x")
    result = sbx.run(f"{PARSER}:big_output", path, item_id="out-1", **RUN)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.OUTPUT_LIMIT


# traces: AC-2.5.3
def test_parser_exception_is_quarantined_as_parser_error(
    make_sandbox: SandboxFactory, tmp_path: Path
) -> None:
    sbx, _ = make_sandbox()
    path = tmp_path / "x"
    path.write_bytes(b"x")
    result = sbx.run(f"{PARSER}:raises", path, item_id="raise-1", **RUN)
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.PARSER_ERROR
    assert result.quarantine.message == "ValueError: boom"


# traces: AC-2.5.1
@pytest.mark.parametrize(
    "name",
    [
        "xxe_file.xml",
        "xxe_parameter_entity.xml",
        "billion_laughs.xml",
        "quadratic_blowup.xml",
        "doctype_public_no_subset.xml",
    ],
)
def test_xxe_and_entity_expansion_files_are_refused_in_the_sandbox(
    name: str, make_sandbox: SandboxFactory
) -> None:
    sbx, store = make_sandbox()
    result = sbx.run(f"{PARSER}:xml_titles", FIXTURES / name, item_id=name, **RUN)
    assert result.output is None
    assert result.quarantine is not None
    assert result.quarantine.reason is QuarantineReason.XML_DTD_REFUSED
    assert stored(store.objects, result.quarantine_key)["reason"] == "XML_DTD_REFUSED"


# traces: AC-2.5.1
def test_well_formed_xml_plain_and_gzipped_parses_in_the_sandbox(
    make_sandbox: SandboxFactory, tmp_path: Path
) -> None:
    sbx, store = make_sandbox()
    xml = FIXTURES / "article_ok.xml"
    gz = write_gzip(tmp_path / "article.xml.gz", xml.read_bytes())
    for item, path in (("plain", xml), ("gzip", gz)):
        result = sbx.run(f"{PARSER}:xml_titles", path, item_id=item, **RUN)
        assert result.ok, result.quarantine
        assert result.output is not None
        assert result.output.decode().splitlines() == [
            "KRAS G12C & sotorasib in vitro",
            "Second",
        ]
    assert store.objects == {}


# traces: AC-2.5.3
def test_unloadable_parser_is_an_operator_error_not_a_quarantine(
    make_sandbox: SandboxFactory, tmp_path: Path
) -> None:
    sbx, store = make_sandbox()
    path = tmp_path / "x"
    path.write_bytes(b"x")
    with pytest.raises(SandboxConfigError, match="cannot load parser"):
        sbx.run("no_such_module:f", path, item_id="cfg-1", **RUN)
    assert store.objects == {}
