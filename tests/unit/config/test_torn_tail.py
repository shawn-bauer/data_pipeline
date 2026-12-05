"""D-5 test 9 for both files; AC-0.2.1, AC-0.3.1, AC-0.3.2."""

from __future__ import annotations

import errno
import logging
import os
from pathlib import Path

import pytest

from kras.config.state_files import StateLocationRefused
from kras.config.types import StoreCorrupt
from tests.fakes.state import (
    FileWorld,
    event_line,
    file_world,
    mode_of,
    sample_activation,
    store_line,
)

pytestmark = pytest.mark.unit

STAMP = "20261129T120000.000000Z"  # FIXED_NOW with microseconds


class Kind:
    """One of the two files, with its valid line and its repair entry point."""

    def __init__(self, name: str, world: FileWorld) -> None:
        self.name = name
        self.world = world
        self.path = (
            world.layout.store_path if name == "store" else world.layout.audit_path
        )
        self.line = store_line() if name == "store" else event_line()

    def write(self, data: bytes) -> None:
        self.path.write_bytes(data)
        self.path.chmod(0o600)

    def repair(self) -> object:
        with self.world.store.lock():
            if self.name == "store":
                return self.world.store.last_activated()
            self.world.sink.repair_tail()
            return None

    def copies(self) -> list[Path]:
        return sorted(self.path.parent.glob(f"{self.path.name}.torn-*"))


@pytest.fixture(params=["store", "audit"])
def kind(request: pytest.FixtureRequest, state: Path, project: Path) -> Kind:
    return Kind(request.param, file_world(state, project))


# ------------------------------------------------------------------------ torn tails


def test_unterminated_unparseable_tail_is_copied_then_truncated(
    kind: Kind, caplog: pytest.LogCaptureFixture
) -> None:
    # traces: AC-0.2.1, AC-0.3.1
    tail = b'{"user":"svc-kr'
    kind.write(kind.line + tail)
    with caplog.at_level(logging.WARNING, logger="kras.config"):
        kind.repair()
    assert kind.path.read_bytes() == kind.line
    (copy,) = kind.copies()
    assert copy.name == f"{kind.path.name}.torn-{STAMP}"
    assert copy.read_bytes() == tail
    assert mode_of(copy) == 0o600
    assert [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING] == [
        f"torn tail of {kind.path}: {len(tail)} bytes copied to {copy}, then truncated"
    ]


def test_a_file_that_is_only_a_torn_tail_becomes_empty(kind: Kind) -> None:
    # traces: AC-0.1.3, AC-0.3.1
    kind.write(b'{"config_ver')
    result = kind.repair()
    assert kind.path.read_bytes() == b""
    assert result is None
    assert kind.copies()[0].read_bytes() == b'{"config_ver'


def test_the_store_returns_the_last_good_record_after_repair(
    state: Path, project: Path
) -> None:
    # traces: AC-0.2.1
    k = Kind("store", file_world(state, project))
    second = store_line(sample_activation(config_version="sha256:two"))
    k.write(k.line + second + b'{"conf')
    got = k.world.store
    with got.lock():
        last = got.last_activated()
    assert last is not None and last.config_version == "sha256:two"
    assert k.path.read_bytes() == k.line + second


def test_invalid_utf8_tail_is_torn_not_corrupt(kind: Kind) -> None:
    # traces: AC-0.3.1
    tail = b'{"a":"\xff\xfe'
    kind.write(kind.line + tail)
    kind.repair()
    assert kind.path.read_bytes() == kind.line
    assert kind.copies()[0].read_bytes() == tail


def test_many_good_lines_then_a_torn_tail(kind: Kind) -> None:
    # traces: AC-0.3.1
    kind.write(kind.line * 3 + b"{")
    kind.repair()
    assert kind.path.read_bytes() == kind.line * 3
    assert kind.copies()[0].read_bytes() == b"{"


def test_the_copy_exists_with_full_content_before_the_truncate(
    kind: Kind, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.3.1 (copy first, truncate second)
    tail = b'{"half'
    kind.write(kind.line + tail)
    real = os.ftruncate
    seen: list[tuple[list[bytes], int]] = []

    def spy(fd: int, length: int) -> None:
        seen.append(([c.read_bytes() for c in kind.copies()], length))
        real(fd, length)

    monkeypatch.setattr(os, "ftruncate", spy)
    kind.repair()
    assert seen == [([tail], len(kind.line))]


# ------------------------------------------------------------------------- fail closed


def test_unparseable_non_final_line_is_store_corrupt_and_file_unchanged(
    kind: Kind,
) -> None:
    # traces: AC-0.3.2
    data = kind.line + b"this is not json\n" + kind.line
    kind.write(data)
    with pytest.raises(StoreCorrupt, match=rf"{kind.path.name} line 2 is invalid"):
        kind.repair()
    assert kind.path.read_bytes() == data
    assert kind.copies() == []


def test_a_blank_line_is_store_corrupt(kind: Kind) -> None:
    # traces: AC-0.3.2
    data = kind.line + b"\n" + kind.line
    kind.write(data)
    with pytest.raises(StoreCorrupt, match="line 2 is invalid"):
        kind.repair()
    assert kind.path.read_bytes() == data


def test_a_json_line_of_the_wrong_shape_is_store_corrupt(kind: Kind) -> None:
    # traces: AC-0.3.2
    data = kind.line + b'{"x":1}\n'
    kind.write(data)
    with pytest.raises(StoreCorrupt, match="line 2 is invalid"):
        kind.repair()
    assert kind.path.read_bytes() == data


def test_a_corrupt_line_before_a_torn_tail_changes_nothing(kind: Kind) -> None:
    # traces: AC-0.3.2
    data = b"garbage\n" + kind.line + b'{"half'
    kind.write(data)
    with pytest.raises(StoreCorrupt):
        kind.repair()
    assert kind.path.read_bytes() == data
    assert kind.copies() == []


def test_parseable_unterminated_final_line_is_store_corrupt_and_file_unchanged(
    kind: Kind,
) -> None:
    # traces: AC-0.3.2
    data = kind.line + kind.line[:-1]  # a complete record that lost only its newline
    kind.write(data)
    with pytest.raises(StoreCorrupt) as exc:
        kind.repair()
    assert str(exc.value) == (
        f"{kind.path.name}: the final line parses but has no trailing newline; "
        "restore the file or move it aside"
    )
    assert kind.path.read_bytes() == data
    assert kind.copies() == []


@pytest.mark.parametrize("tail", [b"123", b"null", b'"s"', b"[]", b"{}"])
def test_any_parseable_unterminated_tail_is_kept_fail_closed(
    kind: Kind, tail: bytes
) -> None:
    # traces: AC-0.3.2
    data = kind.line + tail
    kind.write(data)
    with pytest.raises(StoreCorrupt, match="parses but has no trailing newline"):
        kind.repair()
    assert kind.path.read_bytes() == data
    assert kind.copies() == []


def test_the_only_line_unterminated_but_parseable_is_store_corrupt(kind: Kind) -> None:
    # traces: AC-0.3.2
    kind.write(kind.line[:-1])
    with pytest.raises(StoreCorrupt):
        kind.repair()
    assert kind.path.read_bytes() == kind.line[:-1]


# --------------------------------------------------------------------- copy failure


def test_copy_failure_truncates_nothing_and_fails_closed(
    kind: Kind, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.3.1
    data = kind.line + b'{"half'
    kind.write(data)
    real_open = os.open

    def deny(path: str | os.PathLike[str], flags: int, *a: int, **k: int) -> int:
        if ".torn-" in os.fspath(path):
            raise OSError(errno.ENOSPC, "no space left")
        return real_open(path, flags, *a, **k)

    monkeypatch.setattr(os, "open", deny)
    with pytest.raises(StoreCorrupt) as exc:
        kind.repair()
    monkeypatch.undo()
    assert str(exc.value) == (
        f"{kind.path.name}: torn tail of 6 bytes could not be copied aside "
        "([Errno 28] no space left); nothing was truncated"
    )
    assert kind.path.read_bytes() == data
    assert kind.copies() == []


def test_a_short_copy_write_removes_the_partial_copy_and_truncates_nothing(
    kind: Kind, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.3.1
    data = kind.line + b'{"half'
    kind.write(data)
    real_write = os.write
    monkeypatch.setattr(os, "write", lambda fd, b: real_write(fd, b[:2]))
    with pytest.raises(StoreCorrupt, match="could not be copied aside"):
        kind.repair()
    monkeypatch.undo()
    assert kind.path.read_bytes() == data
    assert kind.copies() == []


def test_a_failed_fsync_of_the_copy_truncates_nothing(
    kind: Kind, monkeypatch: pytest.MonkeyPatch
) -> None:
    # traces: AC-0.3.1
    data = kind.line + b'{"half'
    kind.write(data)

    def boom(fd: int) -> None:
        raise OSError(errno.EIO, "io error")

    monkeypatch.setattr(os, "fsync", boom)
    with pytest.raises(StoreCorrupt, match="nothing was truncated"):
        kind.repair()
    monkeypatch.undo()
    assert kind.path.read_bytes() == data
    assert kind.copies() == []


def test_a_name_collision_on_the_copy_fails_closed(kind: Kind) -> None:
    # traces: AC-0.3.1 (O_EXCL: an earlier copy is never overwritten)
    data = kind.line + b'{"half'
    kind.write(data)
    earlier = kind.path.with_name(f"{kind.path.name}.torn-{STAMP}")
    earlier.write_bytes(b"earlier evidence")
    with pytest.raises(StoreCorrupt, match="nothing was truncated"):
        kind.repair()
    assert kind.path.read_bytes() == data
    assert earlier.read_bytes() == b"earlier evidence"


# ----------------------------------------------------------------------------- no-ops


def test_a_clean_file_is_left_alone_without_warning(
    kind: Kind, caplog: pytest.LogCaptureFixture
) -> None:
    # traces: AC-0.2.1
    kind.write(kind.line * 2)
    with caplog.at_level(logging.DEBUG, logger="kras.config"):
        kind.repair()
    assert kind.path.read_bytes() == kind.line * 2
    assert kind.copies() == []
    assert caplog.records == []


def test_a_missing_file_is_a_no_op(kind: Kind) -> None:
    # traces: AC-0.2.1
    kind.repair()
    assert not kind.path.exists()
    assert kind.copies() == []


def test_a_second_repair_after_a_repair_is_a_no_op(kind: Kind) -> None:
    # traces: AC-0.2.1
    kind.write(kind.line + b"{")
    kind.repair()
    kind.repair()
    assert kind.path.read_bytes() == kind.line
    assert len(kind.copies()) == 1


def test_repair_refuses_a_world_writable_file_without_touching_it(kind: Kind) -> None:
    # traces: AC-0.3.1
    data = kind.line + b"{"
    kind.write(data)
    kind.path.chmod(0o666)
    with pytest.raises(StateLocationRefused):
        kind.repair()
    assert kind.path.read_bytes() == data
    assert kind.copies() == []
