"""`kanon eval run`: evaluate a frozen gold set at the server and print what it measured.

The server's worker does the work, so the command asks until the evaluation has ended, for a bounded
time. The Markdown it then prints carries, with the figures, what they count and what produced them,
so that it can be pasted elsewhere and still be read. The figures are printed as the server rounded
them, with no word that grades them (docs/ARCHITECTURE.md constraint 1).
"""

import time
from collections.abc import Iterator, Sequence
from typing import Final, TextIO
from urllib.parse import urljoin
from uuid import UUID

from kanon.cli.client import KanonClient
from kanon.cli.config import Connection
from kanon.cli.errors import EvaluationFailedError, EvaluationUnfinishedError, ExitCode
from kanon_catalogue import wire

# The first evaluation in an embedding space also embeds the catalogue, on a CPU by default.
WAIT_SECONDS: Final = 900
POLL_SECONDS: Final = 2
RECALL_AT: Final = 5

HEADER: Final = (
    "Document language",
    "Documents",
    "Requirements",
    "Requirements with a gold pair",
    "Gold pairs",
    f"Found in the top {RECALL_AT}",
    f"Recall at {RECALL_AT} (micro)",
    f"Recall at {RECALL_AT} (macro)",
)


def run(gold_set: UUID, connection: Connection, out: TextIO) -> ExitCode:
    """Start an evaluation, wait for it, and print its figures as Markdown."""
    client = KanonClient(connection)
    ended = _ended(client, client.start_evaluation(gold_set), connection.server)
    if ended.results is None:
        raise EvaluationFailedError(ended.failure_reason)
    out.write("\n".join(_markdown(ended.gold_set, ended.results)) + "\n")
    return ExitCode.OK


def _ended(client: KanonClient, started: wire.EvaluationRun, server: str) -> wire.EvaluationRun:
    """The evaluation once it is ready or failed, asked for every `POLL_SECONDS`."""
    deadline = time.monotonic() + WAIT_SECONDS
    current = started
    while current.state in {wire.EvaluationState.QUEUED, wire.EvaluationState.RUNNING}:
        if time.monotonic() >= deadline:
            raise EvaluationUnfinishedError(
                current.state, WAIT_SECONDS, urljoin(server, current.page)
            )
        time.sleep(POLL_SECONDS)
        current = client.evaluation(current.id)
    return current


def _markdown(gold_set: str, results: wire.EvaluationResults) -> Iterator[str]:
    metrics = results.metrics
    yield f"# Evaluation: {gold_set}"
    yield ""
    if metrics.documents_deleted:
        yield (
            f"**Not the whole gold set:** {metrics.documents_deleted} of its "
            f"{metrics.documents + metrics.documents_deleted} documents were deleted, and their "
            "labels with them. The figures cover the rest."
        )
        yield ""
    yield _row(HEADER)
    yield _row(["---"] + ["---:"] * (len(HEADER) - 1))
    languages = ", ".join(_language(each.language) for each in metrics.languages)
    yield _figures_row(f"All: {languages}", metrics.documents, metrics, metrics.overall)
    for each in metrics.languages:
        yield _figures_row(_language(each.language), each.documents, metrics, each)
    yield ""
    yield (
        "A gold pair is a requirement and a passage that at least one labeller marked as evidence "
        f"for it. Labellers: {metrics.labellers}. A requirement with no gold pair is left out of "
        "the macro figure, which is the mean over requirements. A language's row counts the gold "
        "pairs in documents of that language, ranked among all documents; “not set” is the "
        "documents with no language given."
    )
    yield ""
    yield _provenance(results.provenance)


def _figures_row(
    label: str, documents: int, metrics: wire.EvaluationMetrics, figures: wire.Figures
) -> str:
    (at,) = (each for each in figures.at if each.k == RECALL_AT)
    return _row(
        [
            label,
            str(documents),
            str(metrics.requirements),
            str(figures.requirements),
            str(figures.gold_pairs),
            str(at.found),
            _share(at.recall_micro),
            _share(at.recall_macro),
        ]
    )


def _row(cells: Sequence[str]) -> str:
    return f"| {' | '.join(cells)} |"


def _language(code: str | None) -> str:
    return "not set" if code is None else code


def _share(value: float | None) -> str:
    return "not defined" if value is None else f"{value:.3f}"


def _provenance(made_by: wire.EvaluationProvenance) -> str:
    withdrawn = ", withdrawn" if made_by.catalogue_withdrawn else ""
    floor = "none" if made_by.floor_score is None else f"{made_by.floor_score:.2f}"
    importer = made_by.labels_imported_by
    labels = "" if importer is None else f"labels imported from a file by {importer}; "
    parameters = ", ".join(f"{name}={value}" for name, value in sorted(made_by.parameters.items()))
    return (
        f"Produced by: {labels}catalogue {made_by.catalogue_framework} {made_by.catalogue_version} "
        f"(hash {made_by.catalogue_hash}{withdrawn}), no national layer; embedding model "
        f"{made_by.embedding_model} (space {made_by.space_fingerprint}); rerank model "
        f"{_rerank_model(made_by)}; floor score {floor}; {parameters}; "
        f"Kanon {made_by.kanon_version}."
    )


def _rerank_model(made_by: wire.EvaluationProvenance) -> str:
    if made_by.rerank_model is None:
        return "none"
    declared = " (name declared by the operator)" if made_by.rerank_model_declared else ""
    return f"{made_by.rerank_model}{declared}"
