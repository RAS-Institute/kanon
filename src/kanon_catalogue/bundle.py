"""Pack a bundle into a deterministic tar.gz, and unpack one received over the network.

`pack` gives the same bytes for the same files on every run: names sorted, times, owners and
modes fixed, no gzip timestamp or file name. `unpack` treats its input as hostile (bundles are
uploaded to the server): it decompresses within a size limit, reads members into memory only,
and refuses absolute paths, `..`, links, device files and anything over the limits before the
catalogue loader sees a byte of it.
"""

import gzip
import io
import tarfile
import zlib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from kanon_catalogue.errors import ArchiveRefusedError
from kanon_catalogue.loader import Bundle, load_files, read_tree

_MIB = 1024 * 1024


@dataclass(frozen=True)
class ArchiveLimits:
    """`max_total_bytes` bounds the decompressed archive, headers included."""

    max_members: int
    max_member_bytes: int
    max_total_bytes: int


# A catalogue is a few hundred small YAML files and a handful of source snapshots; the largest
# snapshot, a long guidance document as text, is a few megabytes.
DEFAULT_LIMITS = ArchiveLimits(
    max_members=5000, max_member_bytes=16 * _MIB, max_total_bytes=64 * _MIB
)


def pack(source: Path | Bundle) -> bytes:
    """The files of a bundle directory, or of a loaded bundle, as a deterministic tar.gz."""
    files = source.files if isinstance(source, Bundle) else read_tree(source)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for name in sorted(files):
            content = files[name]
            # Fixed values for everything the file system would otherwise put in the header.
            info = tarfile.TarInfo(name).replace(
                mtime=0, mode=0o644, uid=0, gid=0, uname="", gname="", deep=False
            )
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return gzip.compress(buffer.getvalue(), compresslevel=9, mtime=0)


def unpack(data: bytes, limits: ArchiveLimits = DEFAULT_LIMITS) -> Bundle:
    """Load a packed bundle; raise `ArchiveRefusedError` for an unsafe archive."""
    return load_files(_members(_decompress(data, limits), limits))


def _decompress(data: bytes, limits: ArchiveLimits) -> bytes:
    decompressor = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
    try:
        archive = decompressor.decompress(data, limits.max_total_bytes + 1)
    except zlib.error as error:
        msg = f"not a gzip archive: {error}"
        raise ArchiveRefusedError(msg) from error
    if len(archive) > limits.max_total_bytes:
        msg = f"the archive unpacks to more than {limits.max_total_bytes} bytes"
        raise ArchiveRefusedError(msg)
    if not decompressor.eof or decompressor.unused_data:
        msg = "the gzip stream is truncated or followed by other data"
        raise ArchiveRefusedError(msg)
    return archive


def _members(archive: bytes, limits: ArchiveLimits) -> dict[str, bytes]:
    # The archive is already in memory and bounded, so members are sliced out of it rather than
    # extracted: nothing is written to disk, and a member is exactly the bytes its header names.
    files: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as tar:
            for member in tar:
                if member.isdir():
                    continue
                name = _checked_name(member, files)
                _check_member(member, limits, len(files))
                files[name] = archive[member.offset_data : member.offset_data + member.size]
    except tarfile.TarError as error:
        msg = f"not a tar archive: {error}"
        raise ArchiveRefusedError(msg) from error
    return files


def _checked_name(member: tarfile.TarInfo, seen: dict[str, bytes]) -> str:
    path = PurePosixPath(member.name)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        msg = f"{member.name}: only relative paths inside the bundle are allowed"
        raise ArchiveRefusedError(msg)
    name = path.as_posix()
    if name in seen:
        msg = f"{name}: appears twice in the archive"
        raise ArchiveRefusedError(msg)
    return name


def _check_member(member: tarfile.TarInfo, limits: ArchiveLimits, count: int) -> None:
    if member.issym() or member.islnk():
        msg = f"{member.name}: links are not allowed"
        raise ArchiveRefusedError(msg)
    if not member.isreg() or member.issparse():
        msg = f"{member.name}: only regular files are allowed, not device files or other kinds"
        raise ArchiveRefusedError(msg)
    if member.size > limits.max_member_bytes:
        msg = f"{member.name}: larger than {limits.max_member_bytes} bytes"
        raise ArchiveRefusedError(msg)
    if count >= limits.max_members:
        msg = f"more than {limits.max_members} files in the archive"
        raise ArchiveRefusedError(msg)
