"""Golden outputs: a digest of what a parser or the chunker makes of a fixture, recorded per
version, so that a change of output without a change of version fails a test.

Passages are derived from the parser's blocks and the chunker's cuts, and each passage records both
versions; a document is read again only when a version moves. Output that changes under an unchanged
version would leave documents read before and after the change with different passages under one
generation (docs/ARCHITECTURE.md constraint 9). Each golden test records the digest of its fixture's
output under each version it has had; the current version's entry must match.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence

from kanon.documents.chunking import PassageDraft
from kanon.documents.parsing.blocks import ParsedBlock


def blocks_digest(blocks: Sequence[ParsedBlock]) -> str:
    """SHA-256 of every field of every block, in order."""
    return _digest([[b.text, b.page, list(b.heading_path), b.kind.value] for b in blocks])


def passages_digest(passages: Sequence[PassageDraft]) -> str:
    """SHA-256 of every field of every passage, in order (the text through its hash)."""
    return _digest(
        [[p.ordinal, p.text_hash, list(p.heading_path), p.page_start, p.page_end] for p in passages]
    )


def golden_mismatch(
    digest: str, recorded: Mapping[str, str], version: str, version_name: str
) -> str | None:
    """None when `digest` is the one recorded for `version`; otherwise what to do about it."""
    expected = recorded.get(version)
    if expected == digest:
        return None
    if expected is None:
        return (
            f"No golden digest is recorded for {version_name} {version!r}. "
            f"Record {digest!r} under it."
        )
    return (
        f"The output for this fixture changed, but {version_name} is still {version!r}. Bump "
        f"it, then record {digest!r} under the new version. If the change was not "
        "meant, find what changed it (code or a library upgrade in uv.lock)."
    )


def _digest(value: object) -> str:
    encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()
