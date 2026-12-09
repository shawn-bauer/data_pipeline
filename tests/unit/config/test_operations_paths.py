"""``operations.raw_download_path`` and ``operations.archive_path`` (WU16; owner decision
2026-12-05, bulk storage on the NAS share): required keys, absolute paths only, in the
inventory, and carried by the real config."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from kras.config import schema
from kras.config.loader import read_raw
from kras.config.types import SchemaError
from tests.fakes.audit import FakeWorld
from tests.fakes.config_dirs import REAL_CONFIG, copy_config, edit, load

pytestmark = pytest.mark.unit

KEYS = ("operations.raw_download_path", "operations.archive_path")


def with_value(key: str, value: Any) -> dict[str, Any]:
    raw = copy.deepcopy(read_raw(REAL_CONFIG)[0])
    section, leaf = key.split(".")
    raw[section][leaf] = value
    return raw


# traces: AC-11.1.1
def test_both_keys_are_in_the_schema_and_carry_the_owner_defaults() -> None:
    assert set(KEYS) <= set(schema.field_paths())
    cfg = load(FakeWorld(), REAL_CONFIG)
    assert (
        cfg.get("operations.raw_download_path") == "/Volumes/home/pipeline_storage/raw"
    )
    assert (
        cfg.get("operations.archive_path") == "/Volumes/home/pipeline_storage/archive"
    )


# traces: AC-11.1.1
@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize(
    "value",
    [
        "/Volumes/home/pipeline_storage/raw",
        "/Volumes/My Share/pipeline storage/raw",
        "/mnt/nas/raw",
        "/data",
    ],
)
def test_absolute_paths_are_accepted(key: str, value: str) -> None:
    schema.validate_config(with_value(key, value))


# traces: AC-11.1.1
@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize(
    "value",
    [
        "",
        "raw",
        "./raw",
        "~/raw",
        "/",
        "/Volumes/home/",
        "/Volumes//home",
        "/Volumes/../etc",
        "/Volumes/home/./raw",
        "/Volumes/home/..",
        "/Volumes/home\n/raw",
        "/Volumes/home/\x00raw",
        "C:\\data\\raw",
    ],
)
def test_relative_traversing_or_control_character_paths_are_refused(
    key: str, value: str
) -> None:
    with pytest.raises(SchemaError, match=key):
        schema.validate_config(with_value(key, value))


# traces: AC-11.1.1
@pytest.mark.parametrize("key", KEYS)
def test_a_path_must_be_a_string(key: str) -> None:
    for bad in (5, ["/a"], None):
        with pytest.raises(SchemaError, match=key):
            schema.validate_config(with_value(key, bad))


# traces: AC-11.1.1
def test_changing_a_path_is_a_config_change_that_changes_the_version(
    tmp_path: Any,
) -> None:
    before = load(FakeWorld(), REAL_CONFIG)
    directory = copy_config(tmp_path)
    edit(
        directory,
        "operations.toml",
        "/Volumes/home/pipeline_storage/raw",
        "/Volumes/other/raw",
    )
    after = load(FakeWorld(), directory)
    assert after.get("operations.raw_download_path") == "/Volumes/other/raw"
    assert after.version != before.version
    assert after.get("operations.archive_path") == before.get("operations.archive_path")
