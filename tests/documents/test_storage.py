"""Stored files: random names under the organisation's directory, never a path from input."""

import errno
import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from kanon.documents.errors import InvalidStorageNameError, StoredFileMissingError
from kanon.documents.storage import open_stored, path_of, store
from tests.factories import make_organisation


@pytest.mark.django_db
@pytest.mark.parametrize(
    "name", ["../../etc/passwd", "policy.pdf", "", "0" * 31, "0" * 33, "A" * 32]
)
def test_a_name_store_could_not_have_produced_never_becomes_a_path(name: str) -> None:
    with pytest.raises(InvalidStorageNameError):
        path_of(make_organisation(), name)


@pytest.mark.django_db
def test_store_writes_a_file_only_its_owner_can_read(media_root: Path) -> None:
    organisation = make_organisation()

    stored = store(organisation, [b"first ", b"second"])

    path = path_of(organisation, stored.storage_name)
    assert path.read_bytes() == b"first second"
    assert stored.size_bytes == len(b"first second")
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.parent == media_root


@pytest.mark.django_db
def test_a_failed_write_leaves_no_partial_file(media_root: Path) -> None:
    def chunks_that_fail() -> Iterator[bytes]:
        yield b"partial"
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    with pytest.raises(OSError, match=os.strerror(errno.ENOSPC)):
        store(make_organisation(), chunks_that_fail())

    assert [path for path in media_root.rglob("*") if path.is_file()] == []


@pytest.mark.django_db
def test_opening_a_missing_file_is_a_specific_error() -> None:
    with pytest.raises(StoredFileMissingError):
        open_stored(make_organisation(), "0" * 32)
