"""Content and bundle hashes.

A validation decision is bound to a record's content hash, so the hash must
change exactly when the content does: not with the order of keys in a file, the way YAML folds
a line, or a soft hyphen left by text extraction.

A bundle hash answers a different question: which rows did this bundle leave on the server? A report
cites it (docs/ARCHITECTURE.md constraint 7), and an import that finds the hash it already holds
writes nothing. So it covers, besides each record's content hash, everything the server stores from
the bundle: each record's position and its exact text, before normalisation, and every field of
`catalogue.yaml`. Reordering or reflowing a record changes the bundle hash and leaves its content
hash, and with it any sign-off, alone. Were only the
content hashes covered, two servers could hold different rows under one hash.

Lines that are not a record's `key:content_hash` start with '@', which no key can, so the two
kinds never collide.
"""

import hashlib
import json
from collections.abc import Iterable

from pydantic import JsonValue

from kanon_catalogue.loader import Bundle, NationalLayer, Record
from kanon_catalogue.normalise import normalise


def canonical_json(value: JsonValue) -> bytes:
    """Keys sorted, every string normalised, no insignificant whitespace, UTF-8."""
    return json.dumps(
        _normalised(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def content_hash(record: Record) -> str:
    """SHA-256, in hexadecimal, of the record's canonical JSON."""
    return hashlib.sha256(canonical_json(record.content)).hexdigest()


def exact_hash(value: JsonValue) -> str:
    """SHA-256 of the value's JSON with keys sorted and its strings exactly as written."""
    exact = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(exact.encode("utf-8")).hexdigest()


def bundle_hash(bundle: Bundle) -> str:
    """The catalogue's hash: SHA-256 of the sorted lines of its records, each record's
    `key:content_hash` line and its stored-form line, and one line for `catalogue.yaml`.

    National records are not in it: a layer is versioned on its own, and
    a new layer version must leave the catalogue's hash, which reports cite, unchanged.
    """
    catalogue_file = exact_hash(bundle.catalogue.model_dump(mode="json", exclude_none=True))
    return _hash_lines(
        [f"@catalogue-file:{catalogue_file}", *_record_lines(bundle.catalogue_records())]
    )


def layer_hash(bundle: Bundle, layer: NationalLayer) -> str:
    """One national layer's hash: the same line rule over the layer's own records, plus a line
    for the layer file and one for the catalogue hash the layer was built against.

    The catalogue hash is bound in because a layer version sits on one catalogue version: its
    provisions point at requirement keys whose text that catalogue defines, so the same
    provisions over a changed requirement are a different layer. The two extra lines start
    with '@', which no record key can, so they never collide with a record's line.
    """
    layer_file = hashlib.sha256(canonical_json(layer.layer.model_dump(mode="json"))).hexdigest()
    lines = [
        f"@catalogue:{bundle_hash(bundle)}",
        f"@layer:{layer_file}",
        *_record_lines(bundle.layer_records(layer)),
    ]
    return _hash_lines(lines)


def layer_hashes(bundle: Bundle) -> dict[str, str]:
    """The hash of every national layer of the bundle, by Member State."""
    return {layer.layer.member_state: layer_hash(bundle, layer) for layer in bundle.layers}


def _record_lines(records: Iterable[Record]) -> list[str]:
    """Two lines per record: its content hash, and its stored form (position and exact text)."""
    lines = []
    for record in records:
        position = "" if record.position is None else str(record.position)
        lines.append(f"{record.key}:{content_hash(record)}")
        lines.append(f"@stored:{record.key}:{position}:{exact_hash(record.content)}")
    return lines


def _hash_lines(lines: list[str]) -> str:
    return hashlib.sha256("\n".join(sorted(lines)).encode("utf-8")).hexdigest()


def _normalised(value: JsonValue) -> JsonValue:
    if isinstance(value, str):
        return normalise(value)
    if isinstance(value, dict):
        return {normalise(key): _normalised(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_normalised(item) for item in value]
    return value
