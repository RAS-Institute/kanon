"""Check every quotation against its source's snapshot, and every snapshot against its hash.

This is the check that stops a paraphrase or an invented quotation from entering the
catalogue: a `verbatim` must occur, after normalisation, in the text that
was fetched from the source it names.
"""

import hashlib

from kanon_catalogue.errors import QuoteProblem
from kanon_catalogue.loader import Bundle, snapshot_path
from kanon_catalogue.normalise import normalise


def verify_quotes(bundle: Bundle) -> list[QuoteProblem]:
    """Every problem found, sorted by file, key and pointer; an empty list when all hold."""
    problems = _snapshot_hash_problems(bundle)
    normalised_snapshots = {
        source.record.key: normalise(bundle.snapshot(source.record.key).decode("utf-8"))
        for source in bundle.sources
    }
    for site in bundle.quotations():
        source_key = site.quotation.source
        if normalise(site.quotation.verbatim) not in normalised_snapshots[source_key]:
            message = f"the verbatim text does not occur in the snapshot of source {source_key!r}"
            problems.append(QuoteProblem(site.file, site.key, f"{site.pointer}/verbatim", message))
    return sorted(problems)


def _snapshot_hash_problems(bundle: Bundle) -> list[QuoteProblem]:
    problems = []
    for located in bundle.sources:
        source = located.record
        actual = hashlib.sha256(bundle.snapshot(source.key)).hexdigest()
        if actual != source.snapshot_sha256:
            message = (
                f"{snapshot_path(source.key)} has SHA-256 {actual}, "
                f"not the declared {source.snapshot_sha256}"
            )
            problems.append(QuoteProblem(located.file, source.key, "/snapshot_sha256", message))
    return problems
