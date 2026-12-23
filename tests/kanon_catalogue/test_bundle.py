"""Packing is deterministic; unpacking refuses unsafe or oversized archives."""

import gzip
import io
import tarfile
from pathlib import Path

import pytest

from kanon_catalogue.bundle import ArchiveLimits, pack, unpack
from kanon_catalogue.errors import ArchiveRefusedError, BundleInvalid
from kanon_catalogue.loader import read_tree
from tests.kanon_catalogue.fixture_bundle import MINIMAL, minimal_copy

SMALL_LIMITS = ArchiveLimits(max_members=20, max_member_bytes=4096, max_total_bytes=64 * 1024)


def archive_of(*members: tarfile.TarInfo, content: bytes = b"text") -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for member in members:
            if member.isreg():
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))
            else:
                archive.addfile(member)
    return gzip.compress(buffer.getvalue())


def member(name: str, kind: bytes = tarfile.REGTYPE, target: str = "") -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = target
    return info


def refusal(data: bytes, limits: ArchiveLimits = SMALL_LIMITS) -> str:
    with pytest.raises(ArchiveRefusedError) as raised:
        unpack(data, limits)
    return str(raised.value)


def test_pack_twice_gives_identical_bytes() -> None:
    assert pack(MINIMAL) == pack(MINIMAL)


def test_pack_of_unpack_of_pack_is_pack() -> None:
    packed = pack(MINIMAL)

    assert pack(unpack(packed)) == packed


def test_unpack_gives_back_every_file_exactly() -> None:
    assert dict(unpack(pack(MINIMAL)).files) == read_tree(MINIMAL)


def test_pack_does_not_depend_on_file_times(tmp_path: Path) -> None:
    root = minimal_copy(tmp_path)
    for path in root.rglob("*"):
        path.touch()

    assert pack(root) == pack(MINIMAL)


def test_packed_members_carry_no_times_or_owners() -> None:
    with tarfile.open(fileobj=io.BytesIO(pack(MINIMAL)), mode="r:gz") as archive:
        members = archive.getmembers()

    assert [info.name for info in members] == sorted(info.name for info in members)
    assert {(info.mtime, info.uid, info.gid, info.uname, info.gname) for info in members} == {
        (0, 0, 0, "", "")
    }


def test_unpack_refuses_a_path_traversal() -> None:
    assert refusal(archive_of(member("../evil.yaml"))) == (
        "../evil.yaml: only relative paths inside the bundle are allowed"
    )


def test_unpack_refuses_an_absolute_path() -> None:
    assert refusal(archive_of(member("/etc/evil.yaml"))) == (
        "/etc/evil.yaml: only relative paths inside the bundle are allowed"
    )


def test_unpack_refuses_a_symbolic_link() -> None:
    link = member("catalogue.yaml", tarfile.SYMTYPE, "/etc/passwd")

    assert refusal(archive_of(link)) == "catalogue.yaml: links are not allowed"


def test_unpack_refuses_a_hard_link() -> None:
    link = member("catalogue.yaml", tarfile.LNKTYPE, "sources/a.yaml")

    assert refusal(archive_of(link)) == "catalogue.yaml: links are not allowed"


def test_unpack_refuses_a_device_file() -> None:
    assert refusal(archive_of(member("catalogue.yaml", tarfile.CHRTYPE))) == (
        "catalogue.yaml: only regular files are allowed, not device files or other kinds"
    )


def test_unpack_refuses_a_name_that_appears_twice() -> None:
    archive = archive_of(member("catalogue.yaml"), member("./catalogue.yaml"))

    assert refusal(archive) == "catalogue.yaml: appears twice in the archive"


def test_unpack_refuses_an_oversized_member() -> None:
    archive = archive_of(member("snapshots/big.txt"), content=b"x" * 5000)

    assert refusal(archive) == "snapshots/big.txt: larger than 4096 bytes"


def test_unpack_refuses_too_many_members() -> None:
    archive = archive_of(*(member(f"sources/s{index}.yaml") for index in range(21)))

    assert refusal(archive) == "more than 20 files in the archive"


def test_unpack_refuses_an_archive_that_decompresses_past_the_total_limit() -> None:
    limits = ArchiveLimits(max_members=20, max_member_bytes=4096, max_total_bytes=10_000)
    archive = archive_of(*(member(f"sources/s{index}.yaml") for index in range(10)))

    assert refusal(archive, limits) == "the archive unpacks to more than 10000 bytes"


def test_unpack_refuses_data_that_is_not_gzip() -> None:
    assert refusal(b"plain text").startswith("not a gzip archive: ")


def test_unpack_refuses_gzip_that_is_not_tar() -> None:
    assert refusal(gzip.compress(b"plain text")).startswith("not a tar archive: ")


def test_unpack_refuses_a_truncated_archive() -> None:
    packed = pack(MINIMAL)

    assert refusal(packed[: len(packed) // 2]) == (
        "the gzip stream is truncated or followed by other data"
    )


def test_unpack_refuses_data_after_the_archive() -> None:
    assert refusal(pack(MINIMAL) + b"more") == (
        "the gzip stream is truncated or followed by other data"
    )


def test_unpack_skips_directory_entries() -> None:
    archive = archive_of(member("sources", tarfile.DIRTYPE))

    with pytest.raises(BundleInvalid) as raised:
        unpack(archive, SMALL_LIMITS)
    assert [problem.message for problem in raised.value.problems] == [
        "the bundle has no catalogue.yaml"
    ]
