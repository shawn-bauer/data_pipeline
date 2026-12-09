"""Size and decompression limits are enforced while streaming (AC-2.5.3)."""

from __future__ import annotations

import gzip
import io
import zipfile
from pathlib import Path

import pytest

from kras.sandbox.limits import (
    READ_CHUNK,
    DecompressionLimitExceeded,
    InputTooLarge,
    ParserInput,
    SandboxLimits,
    sniff,
)
from kras.sandbox.quarantine import QuarantineReason
from tests.support.sandbox_fixtures import (
    gzip_bomb,
    oversize_file,
    write_gzip,
    write_zip,
    zip_bomb,
)

MIB = 1024 * 1024


def lim(**kw: int) -> SandboxLimits:
    base = {
        "max_input_bytes": 64 * MIB,
        "max_decompressed_bytes": 8 * MIB,
        "max_decompression_ratio": 50,
        "ratio_grace_bytes": 64 * 1024,
        "max_archive_members": 5,
    }
    return SandboxLimits(**{**base, **kw})


def text(n: int) -> bytes:
    """Deterministic, poorly compressible text of n bytes."""
    out = bytearray()
    x = 12345
    while len(out) < n:
        x = (x * 1103515245 + 12345) & 0x7FFFFFFF
        out += b"%08x " % x
    return bytes(out[:n])


# traces: AC-2.5.3
@pytest.mark.parametrize(
    "bad", [0, -1, True, 1.5, "7"], ids=["zero", "neg", "bool", "float", "str"]
)
def test_limits_reject_non_positive_or_non_integer_values(bad: object) -> None:
    with pytest.raises(ValueError, match="cpu_seconds"):
        SandboxLimits(cpu_seconds=bad)  # type: ignore[arg-type]


# traces: AC-2.5.3
def test_limits_round_trip_and_unknown_keys() -> None:
    limits = lim(cpu_seconds=7)
    assert SandboxLimits.from_dict(limits.to_dict()) == limits
    with pytest.raises(ValueError, match="unknown limit"):
        SandboxLimits.from_dict({"cpu_secs": 1})


# traces: AC-2.5.3
def test_oversize_input_is_refused_before_anything_is_read(tmp_path: Path) -> None:
    path = oversize_file(tmp_path / "big.bin", 2 * MIB + 1)
    with pytest.raises(InputTooLarge) as err:
        ParserInput(path, lim(max_input_bytes=2 * MIB))
    assert err.value.reason is QuarantineReason.SIZE_LIMIT
    assert err.value.observed == {"input_bytes": 2 * MIB + 1}


# traces: AC-2.5.3
def test_input_exactly_at_the_size_limit_is_accepted(tmp_path: Path) -> None:
    path = oversize_file(tmp_path / "edge.bin", MIB)
    with ParserInput(path, lim(max_input_bytes=MIB)) as inp:
        assert inp.size == MIB


# traces: AC-2.5.3
def test_kind_comes_from_magic_bytes_not_the_file_name(tmp_path: Path) -> None:
    gz = write_gzip(tmp_path / "looks_plain.txt", b"hello")
    plain = tmp_path / "looks_gzip.gz"
    plain.write_bytes(b"hello")
    zp = write_zip(tmp_path / "x.dat", {"a": b"1"})
    assert (sniff(gz), sniff(plain), sniff(zp)) == ("gzip", "plain", "zip")


# traces: AC-2.5.3
def test_plain_file_streams_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "a.xml"
    path.write_bytes(b"<a/>")
    with ParserInput(path, lim()) as inp, inp.open() as fh:
        assert fh.read() == b"<a/>"
    assert inp.kind == "plain"


# traces: AC-2.5.3
def test_gzip_content_is_decompressed_and_counted(tmp_path: Path) -> None:
    data = text(200_000)
    path = write_gzip(tmp_path / "a.gz", data)
    with ParserInput(path, lim()) as inp:
        with inp.open() as fh:
            assert fh.read() == data
        assert inp.decompressed_bytes == len(data)


# traces: AC-2.5.3
def test_multi_member_gzip_is_read_through(tmp_path: Path) -> None:
    path = tmp_path / "multi.gz"
    path.write_bytes(
        gzip.compress(b"first ", mtime=0) + gzip.compress(b"second", mtime=0)
    )
    with ParserInput(path, lim()) as inp, inp.open() as fh:
        assert fh.read() == b"first second"


# traces: AC-2.5.3
def test_gzip_bomb_hits_the_absolute_limit_while_streaming(tmp_path: Path) -> None:
    path = gzip_bomb(tmp_path / "bomb.gz", 64 * MIB)
    assert path.stat().st_size < 100_000  # a tiny file that would expand to 64 MiB
    # The ratio limit is raised out of the way so the absolute limit is what trips.
    limits = lim(max_decompression_ratio=10**9, max_decompressed_bytes=2 * MIB)
    with ParserInput(path, limits) as inp, inp.open() as fh:
        with pytest.raises(DecompressionLimitExceeded) as err:
            fh.read()
    assert err.value.reason is QuarantineReason.DECOMPRESSION_LIMIT
    seen = err.value.observed["decompressed_bytes"]
    assert isinstance(seen, int)
    # stopped within one chunk of the limit
    assert 2 * MIB < seen <= 2 * MIB + READ_CHUNK


# traces: AC-2.5.3
def test_gzip_bomb_hits_the_ratio_limit_long_before_the_absolute_one(
    tmp_path: Path,
) -> None:
    path = gzip_bomb(tmp_path / "bomb.gz", 64 * MIB)
    with (
        ParserInput(path, lim(max_decompressed_bytes=1024 * MIB)) as inp,
        inp.open() as fh,
    ):
        with pytest.raises(DecompressionLimitExceeded, match="ratio") as err:
            fh.read()
    observed = err.value.observed
    out, packed, ratio = (
        observed["decompressed_bytes"],
        observed["compressed_bytes"],
        observed["ratio"],
    )
    assert isinstance(out, int)
    assert isinstance(packed, int)
    assert isinstance(ratio, int)
    assert out < 4 * MIB
    assert ratio >= 50
    assert packed <= path.stat().st_size


# traces: AC-2.5.3
def test_ratio_limit_does_not_apply_below_the_grace_size(tmp_path: Path) -> None:
    path = write_gzip(tmp_path / "small.gz", bytes(32 * 1024))  # ratio far above 50
    with ParserInput(path, lim(ratio_grace_bytes=64 * 1024)) as inp, inp.open() as fh:
        assert len(fh.read()) == 32 * 1024


# traces: AC-2.5.3
def test_normal_compression_ratio_passes(tmp_path: Path) -> None:
    data = text(3 * MIB)
    path = write_gzip(tmp_path / "ok.gz", data)
    with ParserInput(path, lim()) as inp, inp.open() as fh:
        assert fh.read() == data


# traces: AC-2.5.3
def test_truncated_gzip_is_an_error_not_a_hang(tmp_path: Path) -> None:
    path = write_gzip(tmp_path / "t.gz", text(100_000))
    path.write_bytes(path.read_bytes()[:-20])
    with ParserInput(path, lim()) as inp, inp.open() as fh, pytest.raises(EOFError):
        fh.read()


# traces: AC-2.5.3
def test_zip_members_are_listed_and_streamed(tmp_path: Path) -> None:
    path = write_zip(tmp_path / "a.zip", {"x.txt": b"xx", "d/y.txt": b"yyy"})
    with ParserInput(path, lim()) as inp:
        assert inp.members() == ["x.txt", "d/y.txt"]
        with inp.open_member("d/y.txt") as fh:
            assert fh.read() == b"yyy"
        assert inp.decompressed_bytes == 3


# traces: AC-2.5.3
def test_zip_open_and_gzip_member_misuse_is_refused(tmp_path: Path) -> None:
    zp = write_zip(tmp_path / "a.zip", {"x": b"1"})
    plain = tmp_path / "p.txt"
    plain.write_bytes(b"1")
    with ParserInput(zp, lim()) as inp:
        with pytest.raises(ValueError, match="zip"):
            inp.open()
        with pytest.raises(ValueError, match="no such archive member"):
            inp.open_member("../../etc/passwd")
    with ParserInput(plain, lim()) as inp, pytest.raises(ValueError, match="not a zip"):
        inp.members()


# traces: AC-2.5.3
def test_zip_bomb_is_refused_by_declared_ratio(tmp_path: Path) -> None:
    path = zip_bomb(tmp_path / "bomb.zip", 16 * MIB)
    with ParserInput(path, lim(max_decompressed_bytes=1024 * MIB)) as inp:
        with pytest.raises(DecompressionLimitExceeded, match="ratio") as err:
            inp.members()
    assert err.value.observed["decompressed_bytes"] == 16 * MIB


# traces: AC-2.5.3
def test_zip_declared_total_over_the_limit_is_refused(tmp_path: Path) -> None:
    path = write_zip(
        tmp_path / "a.zip", {f"m{i}": text(MIB) for i in range(4)}, deflate=False
    )
    with ParserInput(path, lim(max_decompressed_bytes=3 * MIB)) as inp:
        with pytest.raises(DecompressionLimitExceeded, match="declared uncompressed"):
            inp.members()


# traces: AC-2.5.3
def test_zip_member_count_is_limited(tmp_path: Path) -> None:
    path = write_zip(tmp_path / "many.zip", {f"m{i}": b"x" for i in range(6)})
    with ParserInput(path, lim(max_archive_members=5)) as inp:
        with pytest.raises(DecompressionLimitExceeded, match="member count") as err:
            inp.members()
    assert err.value.observed == {"archive_members": 6}


# traces: AC-2.5.3
def test_zip_streamed_bytes_count_against_the_shared_budget(tmp_path: Path) -> None:
    path = write_zip(
        tmp_path / "two.zip", {"a": text(MIB), "b": text(MIB)}, deflate=False
    )
    limits = lim(max_decompressed_bytes=MIB + MIB // 2)
    # declared total is 2 MiB: refused up front, before any streaming
    with ParserInput(path, limits) as inp, pytest.raises(DecompressionLimitExceeded):
        inp.members()
    # raise the declared check out of the way: with equal limits, streaming trips on the second member
    limits2 = lim(max_decompressed_bytes=2 * MIB - 1)
    with ParserInput(path, limits2) as inp, pytest.raises(DecompressionLimitExceeded):
        for name in ("a", "b"):
            with inp.open_member(name) as fh:
                fh.read()


# traces: AC-2.5.3
def test_corrupt_zip_is_an_ordinary_error(tmp_path: Path) -> None:
    path = write_zip(tmp_path / "a.zip", {"x": b"1"})
    path.write_bytes(path.read_bytes()[:30])
    with ParserInput(path, lim()) as inp, pytest.raises(zipfile.BadZipFile):
        inp.members()


# traces: AC-2.5.3
def test_gzip_read_ahead_stays_within_the_bound_documented_in_limits() -> None:
    # The gzip ratio check charges the compressed bytes taken from the file, so how far the
    # gzip reader reads ahead matters. limits.py documents: at most 128 KiB (Python 3.12+;
    # 8 KiB on 3.11). Measure the stdlib reader itself, independent of our wrapper.
    class Counting(io.RawIOBase):
        def __init__(self, data: bytes) -> None:
            self._buf = io.BytesIO(data)
            self.taken = 0

        def readable(self) -> bool:
            return True

        def readinto(self, b: bytearray | memoryview) -> int:  # type: ignore[override]
            n = self._buf.readinto(b) or 0
            self.taken += n
            return n

    payload = text(4 * MIB)
    packed = io.BytesIO()
    with gzip.GzipFile(fileobj=packed, mode="wb", mtime=0) as gz:
        gz.write(payload)
    src = Counting(packed.getvalue())
    reader = gzip.GzipFile(fileobj=io.BufferedReader(src, buffer_size=1), mode="rb")
    assert reader.read(1) == payload[:1]
    assert src.taken <= 128 * 1024


# traces: AC-2.5.3
def test_gzip_decompressing_to_exactly_the_absolute_limit_passes(
    tmp_path: Path,
) -> None:
    # Mutant L5: the limit is "over", not "at".
    data = text(MIB)
    path = write_gzip(tmp_path / "edge.gz", data)
    with (
        ParserInput(path, lim(max_decompressed_bytes=MIB)) as inp,
        inp.open() as fh,
    ):
        assert fh.read() == data
    with (
        ParserInput(path, lim(max_decompressed_bytes=MIB - 1)) as inp,
        inp.open() as fh,
        pytest.raises(DecompressionLimitExceeded),
    ):
        fh.read()


# traces: AC-2.5.3
def test_zip_with_exactly_the_member_limit_is_accepted(tmp_path: Path) -> None:
    # Mutant L15
    path = write_zip(tmp_path / "five.zip", {f"m{i}": b"x" for i in range(5)})
    with ParserInput(path, lim(max_archive_members=5)) as inp:
        assert len(inp.members()) == 5


# traces: AC-2.5.3
def test_stored_zip_member_beyond_the_read_chunk_streams_fully_at_default_limits(
    tmp_path: Path,
) -> None:
    # Mutants L20-L22: a stored (ratio 1) member much larger than one 64 KiB read, and
    # larger than the 1 MiB default ratio grace, must list and stream without raising.
    data = text(3 * MIB)
    assert len(data) > READ_CHUNK
    path = write_zip(tmp_path / "stored.zip", {"big.bin": data}, deflate=False)
    with ParserInput(path, SandboxLimits()) as inp:
        assert inp.members() == ["big.bin"]
        with inp.open_member("big.bin") as fh:
            assert fh.read() == data
        assert inp.decompressed_bytes == len(data)


# traces: AC-2.5.3
def test_close_releases_every_stream(tmp_path: Path) -> None:
    path = write_gzip(tmp_path / "a.gz", b"abc")
    inp = ParserInput(path, lim())
    stream = inp.open()
    inp.close()
    assert stream.closed
