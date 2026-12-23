"""The JSON the API answers the `kanon` CLI with: the catalogue routes and the evaluation routes.

The server builds these models from its rows and django-ninja serialises them; the CLI parses
the server's replies with the same models. One definition means the two cannot drift apart,
and a reply the CLI does not understand fails as a validation error, never as a missing key
deep in the printing code.
"""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from kanon_catalogue.loader import RecordKind

# What the upload route takes and the CLI sends: the packed bundle (`kanon_catalogue.bundle`).
BUNDLE_MEDIA_TYPE = "application/gzip"


class VersionState(StrEnum):
    """A catalogue or national layer version's state. The server's models take their values
    from here."""

    DRAFT = "draft"
    PUBLISHED = "published"
    WITHDRAWN = "withdrawn"


class ValidationState(StrEnum):
    """A record's validation state: the verdict of its latest decision on its current text and
    source, else unvalidated. The server's models take their values from here."""

    UNVALIDATED = "unvalidated"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


class Outcome(StrEnum):
    """What an upload did to a version."""

    CREATED = "created"
    REPLACED = "replaced"
    UNCHANGED = "unchanged"


class WireModel(BaseModel):
    model_config = ConfigDict(frozen=True)


class ValidationCounts(WireModel):
    """How many of a version's records are in each validation state."""

    unvalidated: int
    accepted: int
    rejected: int


class VersionFields(WireModel):
    version: str
    state: VersionState
    bundle_hash: str
    validation: ValidationCounts


class LayerVersion(VersionFields):
    member_state: str


class CatalogueVersion(VersionFields):
    framework: str
    national_layers: list[LayerVersion]


class LayerImport(LayerVersion):
    outcome: Outcome


class BundleImport(VersionFields):
    """The reply to an upload: what the server holds now, and whether the upload created,
    replaced or left unchanged each version."""

    framework: str
    outcome: Outcome
    national_layers: list[LayerImport]


class RecordValidation(WireModel):
    """A record's validation state: the latest decision on its current text, if any.

    `validator` is the deciding validator's email address, given to staff only; it is None for
    an unvalidated record and for every other reader."""

    record_type: RecordKind
    key: str
    content_hash: str
    state: ValidationState
    validator: str | None
    decided_at: datetime | None
    note: str


class LayerValidation(LayerVersion):
    records: list[RecordValidation]


class CatalogueValidation(VersionFields):
    framework: str
    records: list[RecordValidation]
    national_layers: list[LayerValidation]


class EvaluationState(StrEnum):
    """How far an evaluation run is; `kanon.matching.models.RunState` has the same values."""

    QUEUED = "queued"
    RUNNING = "running"
    READY = "ready"
    FAILED = "failed"


class FiguresAtK(WireModel):
    """What the first `k` passages of each requirement's ranking hold of the gold pairs.

    `found` counts the gold pairs in them; `recall_micro` is that count over all gold pairs, and
    `recall_macro` the mean over requirements of each one's own share. `reciprocal_rank` is the
    mean over requirements of 1 / the rank of the first gold passage, 0 when none is in the
    first `k`. Both means leave out a requirement with no gold pair. Each figure is rounded to
    three decimals, and None when there is no gold pair at all."""

    k: int
    found: int
    recall_micro: float | None
    recall_macro: float | None
    reciprocal_rank: float | None


class Figures(WireModel):
    """The figures over a set of gold pairs, of `requirements` different requirements."""

    gold_pairs: int
    requirements: int
    at: list[FiguresAtK]


class LanguageFigures(Figures):
    """The figures over the gold pairs whose passage is in a document of one language; None
    stands for the documents whose language is not set. A passage keeps its rank among the
    passages of all documents."""

    language: str | None
    documents: int


class FloorFigures(WireModel):
    """How many retrieved passages a floor score would cut, before any reranking."""

    floor_score: float
    gold_pairs_cut: int
    others_cut: int


class Calibration(WireModel):
    """The passages retrieved for each requirement with no floor score applied: how many are
    gold pairs, how many are not, and what each candidate floor would cut of them."""

    gold_pairs_retrieved: int
    others_retrieved: int
    floors: list[FloorFigures]


class EvaluationMetrics(WireModel):
    """What an evaluation measured. `documents` were there to rank; `documents_deleted` of the
    gold set were not, and their labels are gone with them. `requirements` counts every
    requirement of the catalogue version, with a gold pair or without."""

    documents: int
    documents_deleted: int
    requirements: int
    labellers: int
    overall: Figures
    languages: list[LanguageFigures]
    calibration: Calibration


class EvaluationProvenance(WireModel):
    """What produced an evaluation's figures. `rerank_model` is None when nothing was reranked,
    and `rerank_model_declared` says that its name is the operator's declaration. `floor_score`
    is the floor the figures were computed under, None when there was none. `labels_imported_by`
    is the person who imported the gold set's labels from a file, None when they were made at the
    server."""

    catalogue_framework: str
    catalogue_version: str
    catalogue_hash: str
    catalogue_withdrawn: bool
    embedding_model: str
    space_fingerprint: str
    rerank_model: str | None
    rerank_model_declared: bool
    floor_score: float | None
    parameters: dict[str, int]
    kanon_version: str
    labels_imported_by: str | None


class EvaluationResults(WireModel):
    provenance: EvaluationProvenance
    metrics: EvaluationMetrics


class EvaluationRun(WireModel):
    """An evaluation of a frozen gold set. `results` is there once it is ready, and
    `failure_reason` says why when it failed. `page` is the path of its results page."""

    id: UUID
    gold_set: str
    state: EvaluationState
    failure_reason: str
    page: str
    results: EvaluationResults | None


class BundleProblem(WireModel):
    """One problem the server found in an uploaded bundle. `key` names the record or source at
    fault when the problem is a quotation or a snapshot."""

    file: str
    pointer: str
    message: str
    key: str | None = None


class ErrorDetail(WireModel):
    """Kanon's error shape, `{"error": {"code", "message"}}`; an upload refused for its
    content adds every problem found."""

    code: str
    message: str
    problems: list[BundleProblem] = []


class ErrorReply(WireModel):
    error: ErrorDetail
