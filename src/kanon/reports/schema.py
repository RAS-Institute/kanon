"""The content of a gap report: one JSON snapshot, which every export renders.

`schemas/gap-report-1.json` is the JSON Schema of `GapReportSnapshot`, generated from these
models and committed for readers of the exported JSON; `tests/reports/test_builder.py` fails
when the two part and gives the command that writes the file again. An issued report is never
rewritten, so a change that an existing snapshot does not satisfy is a new `SCHEMA_VERSION`
with a file of its own.

The docstrings of the models are the descriptions in that file: they are written for its reader.
"""

import json
from datetime import datetime
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from kanon.ai.identity import ModelNameSource
from kanon.catalogue.models import ValidationState
from kanon.matching.coverage import CoverageStatus
from kanon_catalogue.schema import MemberState, Relation, Sha256, SummaryOrigin

SCHEMA_VERSION: Final = 1

Count = Annotated[int, Field(ge=0)]


class SnapshotModel(BaseModel):
    """Base of every part: an unknown key is an error, and nothing is edited once built. An error
    does not quote its input, which is a passage's text: the worker logs its errors."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class ValidationCounts(SnapshotModel):
    """How many of a version's records a validator accepted, rejected, or has not signed off."""

    unvalidated: Count
    accepted: Count
    rejected: Count


class CatalogueProvenance(SnapshotModel):
    """The catalogue version the run read, and whether it had been withdrawn when the report was
    generated."""

    framework: str
    version: str
    bundle_hash: Sha256
    withdrawn: bool
    validation: ValidationCounts


class NationalLayerProvenance(SnapshotModel):
    """The exact version of a Member State's national layer the run read, and whether it had been
    withdrawn when the report was generated."""

    member_state: MemberState
    version: str
    bundle_hash: Sha256
    withdrawn: bool
    validation: ValidationCounts


class EmbeddingModel(SnapshotModel):
    """The model that ordered passages by similarity, and the fingerprint of the embedding space:
    the model with every setting and version that shaped its vectors."""

    name: str
    space_fingerprint: Sha256


class RerankingModel(SnapshotModel):
    """The model that reordered the candidates. A name `declared_by_operator` is the operator's
    statement, which the provider did not confirm."""

    name: str
    name_source: ModelNameSource


class Provenance(SnapshotModel):
    """What produced the report. `reranking_model` is null when the run reranked nothing.
    `floor_score` is the similarity under which a passage was not proposed, null when the run was
    ranked without one."""

    kanon_version: str
    generated_at: datetime
    catalogue: CatalogueProvenance
    national_layers: list[NationalLayerProvenance]
    embedding_model: EmbeddingModel
    reranking_model: RerankingModel | None
    run_parameters: dict[str, int]
    floor_score: float | None
    chunker_version: str


class ReportedOrganisation(SnapshotModel):
    """The organisation whose documents the run read."""

    name: str


class ReportedRun(SnapshotModel):
    """The assessment run the report is of."""

    id: UUID
    name: str


class ReportedDocument(SnapshotModel):
    """A document the run read."""

    title: str
    original_filename: str
    sha256: Sha256


class QuotationSource(SnapshotModel):
    """Where a text is quoted from: the source document's official identifier and URL, and the
    place in it."""

    identifier: str
    url: str
    locator: str


class ReportedEvidenceExample(SnapshotModel):
    """An example of evidence from the catalogue, quoted from published guidance."""

    key: str
    text: str
    source: QuotationSource
    validation_state: ValidationState


class PassageLocator(SnapshotModel):
    """Where a passage is in its document: its pages, where the format has them, and the
    headings above it, outermost first."""

    page_start: int | None
    page_end: int | None
    heading_path: list[str]


class AcceptedEvidence(SnapshotModel):
    """A passage a person accepted as evidence for the requirement, and the evidence examples
    that person said it covers; none means evidence for the requirement in general."""

    passage_text: str
    document_title: str
    document_sha256: Sha256
    locator: PassageLocator
    reviewer: str
    decided_at: datetime
    note: str
    evidence_examples: list[ReportedEvidenceExample]


class ProvisionSummary(SnapshotModel):
    """A short description of a provision, written by a machine or a person. Not legal text."""

    text: str
    origin: SummaryOrigin


class ReportedProvision(SnapshotModel):
    """A provision of national law linked to the requirement. With the relation `none_found`,
    the search found no provision: the locator and the text are empty, the source is null, and
    the note says where the search was made."""

    locator: str
    text: str
    source: QuotationSource | None
    note: str
    relation: Relation
    summary: ProvisionSummary | None
    validation_state: ValidationState


class MemberStateProvisions(SnapshotModel):
    """The provisions of one Member State's national layer linked to the requirement."""

    member_state: MemberState
    provisions: list[ReportedProvision]


class ReportedRequirement(SnapshotModel):
    """A requirement, the status of its evidence, and that evidence. Proposals a person rejected
    or has not decided on are counted, never listed."""

    key: str
    locator: dict[str, str]
    title: str
    text: str
    source: QuotationSource
    validation_state: ValidationState
    status: CoverageStatus
    accepted_evidence: list[AcceptedEvidence]
    uncovered_evidence_examples: list[ReportedEvidenceExample]
    rejected_proposals: Count
    undecided_proposals: Count
    national: list[MemberStateProvisions]


class GapReportSnapshot(SnapshotModel):
    """A gap report of an organisation's documents against a requirement catalogue: per
    requirement, the evidence a person confirmed and the examples of evidence still without a
    confirmed passage. `documents` are those the run read that still existed when the report was
    generated; `deleted_documents` is how many it read that had been deleted since."""

    schema_version: Literal[1]
    provenance: Provenance
    disclaimer: str
    organisation: ReportedOrganisation
    run: ReportedRun
    documents: list[ReportedDocument]
    deleted_documents: Count
    requirements: list[ReportedRequirement]


def json_schema_text() -> str:
    """The text of `schemas/gap-report-1.json`. The enumerations' docstrings are written for
    Kanon's own code, not for the file's reader, so they are left out."""
    schema = GapReportSnapshot.model_json_schema(mode="serialization")
    for definition in schema["$defs"].values():
        if "enum" in definition:
            definition.pop("description", None)
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
