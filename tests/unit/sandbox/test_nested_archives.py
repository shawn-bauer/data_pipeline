"""Nested archives go through the bounded wrappers and share one budget (AC-2.5.3, WU16 follow-up
for PMC OA ``.tar.gz`` packages)."""

from __future__ import annotations

import gzip
import io
import random
import tarfile
from pathlib import Path

import pytest

from kras.connectors.pmc_oa import list_pmc_package
from kras.sandbox.limits import (
    DecompressionLimitExceeded,
    ParserInput,
    SandboxLimits,
)
from tests.support.sandbox_fixtures import write_zip

KIB = 1024
MIB = KIB * KIB
LIMITS = SandboxLimits(
    max_input_bytes=8 * MIB,
    max_decompressed_bytes=1 * MIB,
    max_decompression_ratio=50,
    ratio_grace_bytes=64 * KIB,
    max_archive_members=5,
)


def gz(data: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0, compresslevel=9) as fh:
        fh.write(data)
    return buf.getvalue()


def make_tar(
    path: Path,
    members: list[tuple[str, bytes]],
    *,
    gzip_it: bool = True,
    extra: list[tarfile.TarInfo] | None = None,
) -> Path:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 0
            tar.addfile(info, io.BytesIO(data))
        for info in extra or []:
            tar.addfile(info)
    raw = buf.getvalue()
    path.write_bytes(gz(raw) if gzip_it else raw)
    return path


# traces: AC-2.5.3
@pytest.mark.parametrize("gzip_it", [True, False])
def test_tar_members_streams_regular_files_of_plain_and_gzip_tars(
    tmp_path: Path, gzip_it: bool
) -> None:
    path = make_tar(
        tmp_path / "p.tar.gz",
        [("PMC1/a.nxml", b"<a/>"), ("PMC1/fig.jpg", b"\xff\xd8binary")],
        gzip_it=gzip_it,
    )
    with ParserInput(path, LIMITS) as inp:
        seen = {name: (size, stream.read()) for name, size, stream in inp.tar_members()}
    assert seen == {
        "PMC1/a.nxml": (4, b"<a/>"),
        "PMC1/fig.jpg": (8, b"\xff\xd8binary"),
    }


# traces: AC-2.5.3
def test_tar_members_skips_links_and_directories(tmp_path: Path) -> None:
    link = tarfile.TarInfo("PMC1/link")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    directory = tarfile.TarInfo("PMC1/dir")
    directory.type = tarfile.DIRTYPE
    path = make_tar(tmp_path / "p.tar.gz", [("PMC1/a", b"x")], extra=[link, directory])
    with ParserInput(path, LIMITS) as inp:
        assert [n for n, _, _ in inp.tar_members()] == ["PMC1/a"]


# traces: AC-2.5.3
@pytest.mark.parametrize("name", ["../evil", "/abs/evil", "a/../../b"])
def test_tar_members_refuses_unsafe_member_names(tmp_path: Path, name: str) -> None:
    path = make_tar(tmp_path / "p.tar.gz", [(name, b"x")])
    with (
        ParserInput(path, LIMITS) as inp,
        pytest.raises(ValueError, match="unsafe archive member name"),
    ):
        list(inp.tar_members())


# traces: AC-2.5.3
def test_tar_member_count_is_limited(tmp_path: Path) -> None:
    path = make_tar(tmp_path / "p.tar.gz", [(f"m{i}", b"x") for i in range(6)])
    with (
        ParserInput(path, LIMITS) as inp,
        pytest.raises(DecompressionLimitExceeded, match="member count"),
    ):
        for _name, _size, stream in inp.tar_members():
            stream.read()


# traces: AC-2.5.3
def test_declared_member_sizes_are_limited_before_they_are_read(tmp_path: Path) -> None:
    path = make_tar(tmp_path / "p.tar", [("big", bytes(2 * MIB))], gzip_it=False)
    with (
        ParserInput(path, LIMITS) as inp,
        pytest.raises(DecompressionLimitExceeded, match="declared uncompressed size"),
    ):
        next(iter(inp.tar_members()))


# traces: AC-2.5.3
def test_a_bomb_as_the_outer_gzip_layer_of_a_package_is_stopped(tmp_path: Path) -> None:
    path = make_tar(tmp_path / "p.tar.gz", [("zeros", bytes(2 * MIB))])
    assert path.stat().st_size < 64 * KIB
    with ParserInput(path, LIMITS) as inp, pytest.raises(DecompressionLimitExceeded):
        for _n, _s, stream in inp.tar_members():
            while stream.read(64 * KIB):
                pass


# traces: AC-2.5.3
def test_a_gzip_bomb_nested_inside_a_member_is_stopped_by_gunzip(
    tmp_path: Path,
) -> None:
    inner = gz(
        bytes(2 * MIB)
    )  # a few KB, expands to 2 MiB: over the 1 MiB absolute limit
    path = make_tar(tmp_path / "p.tar.gz", [("PMC1/data.csv.gz", inner)])
    with ParserInput(path, LIMITS) as inp:
        (_, _, member) = next(iter(inp.tar_members()))
        reader = inp.gunzip(member)
        with pytest.raises(DecompressionLimitExceeded):
            while reader.read(64 * KIB):
                pass


# traces: AC-2.5.3
def test_nested_layers_share_one_absolute_budget(tmp_path: Path) -> None:
    # Incompressible content, so only the absolute limit (not the ratio) can trip. The outer
    # tar member is 600 KiB and the inner gzip member's content is another 600 KiB: each is
    # under the 1 MiB limit, together they are over it.
    outer = random.Random(1).randbytes(600 * KIB)
    inner = random.Random(2).randbytes(600 * KIB)
    path = make_tar(tmp_path / "p.tar.gz", [("PMC1/plain.bin", outer)])
    with ParserInput(path, LIMITS) as inp:
        for _name, _size, stream in inp.tar_members():
            assert len(stream.read()) == 600 * KIB
        assert 600 * KIB <= inp.decompressed_bytes < 700 * KIB
        reader = inp.gunzip(io.BytesIO(gz(inner)))
        with pytest.raises(DecompressionLimitExceeded, match="max_decompressed_bytes"):
            while reader.read(64 * KIB):
                pass


# traces: AC-2.5.3
def test_gunzip_applies_the_ratio_limit_with_the_compressed_bytes_read(
    tmp_path: Path,
) -> None:
    path = tmp_path / "plain.bin"
    path.write_bytes(b"x")
    limits = SandboxLimits(
        max_decompressed_bytes=64 * MIB,
        max_decompression_ratio=20,
        ratio_grace_bytes=64 * KIB,
    )
    bomb = gz(bytes(1 * MIB))  # ratio about 1000
    with (
        ParserInput(path, limits) as inp,
        pytest.raises(DecompressionLimitExceeded, match="ratio"),
    ):
        reader = inp.gunzip(io.BytesIO(bomb))
        while reader.read(64 * KIB):
            pass


# traces: AC-2.5.3
def test_limited_charges_every_read_to_the_shared_budget(tmp_path: Path) -> None:
    path = tmp_path / "plain.bin"
    path.write_bytes(b"x")
    with ParserInput(path, LIMITS) as inp:
        stream = inp.limited(io.BytesIO(bytes(300 * KIB)))
        assert len(stream.read()) == 300 * KIB
        assert inp.decompressed_bytes == 300 * KIB
        with pytest.raises(DecompressionLimitExceeded):
            inp.limited(io.BytesIO(bytes(800 * KIB))).read()


# traces: AC-2.5.3
def test_tar_members_is_refused_on_a_zip_input(tmp_path: Path) -> None:
    path = write_zip(tmp_path / "a.zip", {"a": b"x"})
    with ParserInput(path, LIMITS) as inp, pytest.raises(ValueError, match="zip"):
        list(inp.tar_members())


# traces: AC-2.5.3
def test_package_listing_parser_uses_the_wrappers_and_hashes_members(
    tmp_path: Path,
) -> None:
    inner = gz(b"col\n1\n2\n")
    path = make_tar(
        tmp_path / "PMC9000001.tar.gz",
        [("PMC9000001/a.nxml", b"<article/>"), ("PMC9000001/t.csv.gz", inner)],
    )
    with ParserInput(path, LIMITS) as inp:
        out = list_pmc_package(inp)
    lines = out.decode().splitlines()
    assert '"name":"PMC9000001/a.nxml"' in lines[0]
    assert (
        '"decompressed_size":8' in lines[1]
    )  # the nested gzip member was read, bounded
    assert lines[-1] == '{"members":2,"type":"summary"}'


# traces: AC-2.5.3
def test_package_listing_parser_stops_a_nested_bomb(tmp_path: Path) -> None:
    path = make_tar(
        tmp_path / "PMC9000001.tar.gz", [("PMC9000001/t.csv.gz", gz(bytes(2 * MIB)))]
    )
    with ParserInput(path, LIMITS) as inp, pytest.raises(DecompressionLimitExceeded):
        list_pmc_package(inp)
