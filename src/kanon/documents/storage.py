"""Where uploaded files live: `KANON_MEDIA_ROOT/<organisation uuid>/<random 32 hex>`.

No path is ever built from user input. The directory comes from the organisation's own UUID and
the file name from `secrets`; the name the user gave the file stays in the database only. A
stored name read back from the database is checked against the same pattern before use, so a
row edited by hand cannot point outside the organisation's directory.
"""

import hashlib
import os
import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from io import BufferedReader
from pathlib import Path

from django.conf import settings

from kanon.accounts.models import Organisation
from kanon.documents.errors import InvalidStorageNameError, StoredFileMissingError

_STORAGE_NAME = re.compile(r"[0-9a-f]{32}")
# Readable and writable by the server's own user only.
_FILE_MODE = 0o600
_DIRECTORY_MODE = 0o700


@dataclass(frozen=True)
class StoredFile:
    storage_name: str
    sha256: str
    size_bytes: int


def store(organisation: Organisation, chunks: Iterable[bytes]) -> StoredFile:
    """Write the chunks to a new file under a random name, hashing them on the way."""
    directory = _organisation_directory(organisation)
    directory.mkdir(mode=_DIRECTORY_MODE, parents=True, exist_ok=True)
    storage_name = secrets.token_hex(16)
    path = directory / storage_name
    digest = hashlib.sha256()
    size = 0
    # O_EXCL: a name that somehow exists already is an error, never an overwrite.
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _FILE_MODE)
    try:
        with os.fdopen(descriptor, "wb") as output:
            for chunk in chunks:
                digest.update(chunk)
                size += len(chunk)
                output.write(chunk)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return StoredFile(storage_name=storage_name, sha256=digest.hexdigest(), size_bytes=size)


def open_stored(organisation: Organisation, storage_name: str) -> BufferedReader:
    """Open a stored file for reading; the caller closes it."""
    try:
        return path_of(organisation, storage_name).open("rb")
    except FileNotFoundError as error:
        raise StoredFileMissingError from error


def remove(organisation: Organisation, storage_name: str) -> None:
    """Delete a stored file. A file that is already gone is not an error."""
    path_of(organisation, storage_name).unlink(missing_ok=True)


def path_of(organisation: Organisation, storage_name: str) -> Path:
    """The path of a stored file. Refuses any name `store` could not have produced."""
    if not _STORAGE_NAME.fullmatch(storage_name):
        raise InvalidStorageNameError(storage_name)
    return _organisation_directory(organisation) / storage_name


def _organisation_directory(organisation: Organisation) -> Path:
    return Path(settings.MEDIA_ROOT) / str(organisation.public_id)
