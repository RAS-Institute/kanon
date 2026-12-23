"""The gap report's Builder (docs/ARCHITECTURE.md section 8): assembles the snapshot part by part
from what `matching.selectors` and `catalogue.selectors` read.

It computes nothing about coverage: the statuses, the accepted evidence and the examples that have
it come from `run_overview`, as the run's page shows them. Nothing here reads a rationale
(docs/ARCHITECTURE.md constraint 3).
"""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime

from kanon import __version__
from kanon.ai.identity import ModelNameSource
from kanon.catalogue.models import (
    EvidenceExample,
    NationalLayerVersion,
    NationalProvision,
    Source,
    ValidationState,
    VersionState,
)
from kanon.catalogue.selectors import (
    RecordValidation,
    ValidatedRecord,
    latest_decisions,
    summary_of,
    validated_records,
)
from kanon.documents.models import Document
from kanon.matching.models import AssessmentRun, Decision, Proposal
from kanon.matching.selectors import OverviewRow, run_overview
from kanon.reports.disclaimer import DISCLAIMER
from kanon.reports.schema import (
    SCHEMA_VERSION,
    AcceptedEvidence,
    CatalogueProvenance,
    EmbeddingModel,
    GapReportSnapshot,
    MemberStateProvisions,
    NationalLayerProvenance,
    PassageLocator,
    Provenance,
    ProvisionSummary,
    QuotationSource,
    ReportedDocument,
    ReportedEvidenceExample,
    ReportedOrganisation,
    ReportedProvision,
    ReportedRequirement,
    ReportedRun,
    RerankingModel,
    ValidationCounts,
)
from kanon_catalogue.schema import Relation, SummaryOrigin


class SnapshotBuilder:
    """Builds the snapshot of one run. What the parts share is read once, on creation, so the
    validation counts and the validation states shown agree."""

    def __init__(
        self, run: AssessmentRun, documents: Sequence[Document], generated_at: datetime
    ) -> None:
        self._run = run
        self._documents = documents
        self._generated_at = generated_at
        self._overview = run_overview(run)
        self._catalogue = latest_decisions(validated_records(run.catalogue_version))
        self._states: dict[ValidatedRecord, ValidationState] = {}
        self._examples: dict[int, list[EvidenceExample]] = defaultdict(list)
        for validation in self._catalogue:
            self._states[validation.record] = validation.state
            if isinstance(validation.record, EvidenceExample):
                self._examples[validation.record.requirement_id].append(validation.record)

    def build(self) -> GapReportSnapshot:
        return GapReportSnapshot(
            schema_version=SCHEMA_VERSION,
            provenance=self._provenance(),
            disclaimer=str(DISCLAIMER),
            organisation=ReportedOrganisation(name=self._run.organisation.name),
            run=ReportedRun(id=self._run.public_id, name=self._run.name),
            documents=[_document(document) for document in self._documents],
            deleted_documents=self._run.document_count - len(self._documents),
            requirements=[self._requirement(row) for row in self._overview.rows],
        )

    def _provenance(self) -> Provenance:
        run = self._run
        version = run.catalogue_version
        return Provenance(
            kanon_version=__version__,
            generated_at=self._generated_at,
            catalogue=CatalogueProvenance(
                framework=version.framework,
                version=version.version,
                bundle_hash=version.bundle_hash,
                withdrawn=version.state == VersionState.WITHDRAWN,
                validation=_counts(self._catalogue),
            ),
            national_layers=[
                self._national_layer(column, layer)
                for column, layer in enumerate(self._overview.layers)
            ],
            embedding_model=EmbeddingModel(
                name=run.space.model_name, space_fingerprint=run.space.fingerprint
            ),
            reranking_model=_reranking_model(run),
            run_parameters=run.parameters,
            floor_score=run.floor_score,
            chunker_version=run.space.chunker_version,
        )

    def _national_layer(self, column: int, layer: NationalLayerVersion) -> NationalLayerProvenance:
        """The layer of the overview's column, whose cells together hold all its provisions."""
        return NationalLayerProvenance(
            member_state=layer.member_state,
            version=layer.version,
            bundle_hash=layer.bundle_hash,
            withdrawn=layer.state == VersionState.WITHDRAWN,
            validation=_counts(
                [validation for row in self._overview.rows for validation in row.national[column]]
            ),
        )

    def _requirement(self, row: OverviewRow) -> ReportedRequirement:
        entry = row.coverage
        requirement = entry.requirement
        covered = entry.accepted_example_ids
        return ReportedRequirement(
            key=requirement.key,
            locator=requirement.locator,
            title=requirement.title,
            text=requirement.text,
            source=_source(requirement.source, requirement.source_locator),
            validation_state=self._states[requirement],
            status=entry.coverage.status,
            accepted_evidence=[
                self._evidence(proposal, decision)
                for proposal, decision in entry.accepted_with_decisions
            ],
            uncovered_evidence_examples=[
                self._evidence_example(example)
                for example in self._examples[requirement.pk]
                if example.pk not in covered
            ],
            rejected_proposals=entry.rejected,
            undecided_proposals=entry.undecided,
            national=[
                MemberStateProvisions(
                    member_state=layer.member_state,
                    # Every record of a layer is a provision; the test tells the type checker.
                    provisions=[
                        _provision(validation.record, validation.state)
                        for validation in validations
                        if isinstance(validation.record, NationalProvision)
                    ],
                )
                for layer, validations in zip(self._overview.layers, row.national, strict=True)
            ],
        )

    def _evidence(self, proposal: Proposal, decision: Decision) -> AcceptedEvidence:
        passage = proposal.passage
        named = {example.pk for example in decision.evidence_examples.all()}
        return AcceptedEvidence(
            passage_text=passage.text,
            document_title=passage.document.title,
            document_sha256=passage.document.sha256,
            locator=PassageLocator.model_validate(passage.locator),
            reviewer=decision.reviewer.shown_name,
            decided_at=decision.created_at,
            note=decision.note,
            evidence_examples=[
                # The catalogue's rows, read once with their sources, not the decision's.
                self._evidence_example(example)
                for example in self._examples[proposal.requirement_id]
                if example.pk in named
            ],
        )

    def _evidence_example(self, example: EvidenceExample) -> ReportedEvidenceExample:
        return ReportedEvidenceExample(
            key=example.key,
            text=example.text,
            source=_source(example.source, example.source_locator),
            validation_state=self._states[example],
        )


def _counts(validations: Sequence[RecordValidation]) -> ValidationCounts:
    summary = summary_of(validations)
    return ValidationCounts(
        unvalidated=summary.unvalidated, accepted=summary.accepted, rejected=summary.rejected
    )


def _reranking_model(run: AssessmentRun) -> RerankingModel | None:
    """None when the run reranked nothing: the database holds a name and its source together or
    neither (`matching_assessmentrun_rerank_name_with_source`)."""
    if run.rerank_model_name is None or run.rerank_model_name_source is None:
        return None
    return RerankingModel(
        name=run.rerank_model_name, name_source=ModelNameSource(run.rerank_model_name_source)
    )


def _document(document: Document) -> ReportedDocument:
    return ReportedDocument(
        title=document.title,
        original_filename=document.original_filename,
        sha256=document.sha256,
    )


def _source(source: Source, locator: str) -> QuotationSource:
    return QuotationSource(identifier=source.identifier, url=source.url, locator=locator)


def _provision(provision: NationalProvision, state: ValidationState) -> ReportedProvision:
    return ReportedProvision(
        locator=provision.locator,
        text=provision.text,
        source=None
        if provision.source is None
        else _source(provision.source, provision.source_locator),
        note=provision.note,
        relation=Relation(provision.relation),
        summary=ProvisionSummary(
            text=provision.summary, origin=SummaryOrigin(provision.summary_origin)
        )
        if provision.summary
        else None,
        validation_state=state,
    )
