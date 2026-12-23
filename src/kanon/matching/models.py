"""Embedding spaces and the vectors stored in them; assessment runs, the proposals they make,
and the review decisions people take on them.

An embedding space is a frozen copy of everything that shaped a set of vectors: the embed profile
that gave them and its settings, the chunker version and the parser versions that cut the passages,
and, in the fingerprint alone, the rule for the text sent to the model (`kanon.matching.spaces`).
Vectors of two spaces are never compared or mixed, so every query over a vector names one space.
Vectors are derived data: deleting them and running the embedding jobs again gives them back
(docs/ARCHITECTURE.md section 4).

The vector columns have no fixed dimension: spaces of different dimensions share
them, and search is an exact scan filtered by space, so no index needs one.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from django.conf import settings
from django.db import models
from django.db.models.functions import Length
from django.db.models.lookups import LessThanOrEqual
from django.utils.functional import Promise
from django.utils.translation import gettext_lazy as _
from pgvector.django import VectorField  # type: ignore[import-untyped]  # pgvector ships no type information

from kanon.accounts.append_only import AppendOnly
from kanon.accounts.scoping import OrganisationScoped
from kanon.ai.identity import EmbedProfileIdentity, ModelNameSource
from kanon.ai.models import ModelProfile
from kanon.catalogue.models import (
    CatalogueVersion,
    EvidenceExample,
    NationalLayerVersion,
    RecordType,
    Requirement,
)
from kanon.documents.models import Document, Passage, PassageGeneration
from kanon.matching.coverage import CoverageStatus


class EmbeddingSpace(models.Model):
    """What produced a set of vectors, copied when the space was first used.

    The copy, not the profile row, says what a vector is: the identity a job passes to the
    gateway is built from these fields, so a profile whose settings
    changed since is refused instead of adding other vectors to this space. `fingerprint` is
    the hash of all of them and of the text rule (`kanon.matching.spaces`); one space per
    fingerprint.

    `parser_versions` maps each media type to the version of its parser. `floor_score` stays
    null until a member of staff sets it from an evaluation's figures (`services.floor`).
    """

    model_profile = models.ForeignKey(ModelProfile, on_delete=models.PROTECT, related_name="+")
    profile_public_id = models.UUIDField()
    model_name = models.CharField(max_length=200)
    dimensions = models.PositiveIntegerField()
    query_prefix = models.CharField(max_length=100, blank=True)
    passage_prefix = models.CharField(max_length=100, blank=True)
    max_input_chars = models.PositiveIntegerField()
    chunker_version = models.CharField(max_length=20)
    parser_versions = models.JSONField()
    fingerprint = models.CharField(max_length=64, unique=True)
    floor_score = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("id",)
        constraints = (
            models.CheckConstraint(
                condition=models.Q(fingerprint__regex=r"^[0-9a-f]{64}$"),
                name="matching_embeddingspace_fingerprint_hex",
            ),
        )

    def __str__(self) -> str:
        return f"{self.model_name} ({self.fingerprint[:12]})"

    def expected_identity(self) -> EmbedProfileIdentity:
        """The embed profile identity every gateway call for this space expects."""
        return EmbedProfileIdentity(
            public_id=self.profile_public_id,
            model_name=self.model_name,
            dimensions=self.dimensions,
            query_prefix=self.query_prefix,
            passage_prefix=self.passage_prefix,
            max_input_chars=self.max_input_chars,
        )

    def generation_for(self, media_type: str) -> PassageGeneration | None:
        """The passage generation of a document of this media type whose passages belong in
        this space; None for a media type the space knows no parser of."""
        parser_version = self.parser_versions.get(media_type)
        if parser_version is None:
            return None
        return PassageGeneration(self.chunker_version, parser_version)


class PassageEmbedding(OrganisationScoped):
    """The vector of one passage in one space. Deleted with its passage, so with its document
    (docs/ARCHITECTURE.md section 10)."""

    passage = models.ForeignKey(Passage, on_delete=models.CASCADE, related_name="+")
    space = models.ForeignKey(EmbeddingSpace, on_delete=models.PROTECT, related_name="+")
    vector = VectorField()

    class Meta:
        ordering = ("space_id", "passage_id")
        constraints = (
            models.UniqueConstraint(
                fields=("passage", "space"), name="matching_passageembedding_unique_in_space"
            ),
        )

    def __str__(self) -> str:
        return f"passage {self.passage_id} in space {self.space_id}"


class EmbeddingFailure(OrganisationScoped):
    """Why the latest attempt to embed a document in a space failed, with a reason a user can
    read and no text of the document. A failed attempt writes it and a successful one deletes
    it, so there is at most one per document and space, and none once it is embedded.

    The sweep tries the document again until `given_up`: the job's worker died too often, so
    only a person's request starts another attempt (`services.embed.retry_embedding`).
    """

    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="+")
    space = models.ForeignKey(EmbeddingSpace, on_delete=models.PROTECT, related_name="+")
    reason = models.TextField()
    given_up = models.BooleanField(default=False)

    class Meta:
        ordering = ("space_id", "document_id")
        constraints = (
            models.UniqueConstraint(
                fields=("document", "space"), name="matching_embeddingfailure_unique_in_space"
            ),
            models.CheckConstraint(
                condition=models.Q(reason__gt=""), name="matching_embeddingfailure_has_reason"
            ),
        )

    def __str__(self) -> str:
        return f"document {self.document_id} in space {self.space_id}"


class CatalogueEmbedding(models.Model):
    """The vector of one catalogue record's verbatim text, normalised, in one space, embedded as
    a query.

    `content_hash` is the record's when it was embedded: a record whose hash is unchanged is not
    embedded again, and a record of another version with the same hash and type takes the same
    vector without a model call.
    """

    space = models.ForeignKey(EmbeddingSpace, on_delete=models.PROTECT, related_name="+")
    record_type = models.CharField(max_length=30, choices=RecordType.choices)
    record_id = models.PositiveBigIntegerField()
    content_hash = models.CharField(max_length=64)
    vector = VectorField()

    class Meta:
        ordering = ("space_id", "record_type", "record_id")
        constraints = (
            models.UniqueConstraint(
                fields=("space", "record_type", "record_id"),
                name="matching_catalogueembedding_unique_in_space",
            ),
            models.CheckConstraint(
                condition=models.Q(record_type__in=RecordType.values),
                name="matching_catalogueembedding_record_type_valid",
            ),
        )
        indexes = (
            models.Index(
                fields=("space", "record_type", "content_hash"),
                name="matching_ce_space_hash",
            ),
        )

    def __str__(self) -> str:
        return f"{self.record_type} {self.record_id} in space {self.space_id}"


class RunState(models.TextChoices):
    QUEUED = "queued", _("Queued")
    RUNNING = "running", _("Running")
    READY = "ready", _("Ready")
    FAILED = "failed", _("Failed")


class AssessmentRun(OrganisationScoped):
    """One ranking of an organisation's documents against a published catalogue version.

    Its inputs are frozen when it is created: the catalogue version, the exact
    national layer versions it uses, the documents, the embedding space
    and the parameters. The space fixes which passage generation of each document the run
    reads, so a later generation never changes its proposals.

    `document_count` is how many documents the run was created with. A document deleted since takes
    its row of `documents` with it, and this number, which names none, is what is left to say so.

    `rerank_model_name` is the model name the rerank calls answered with, and
    `rerank_model_name_source` how that name is known;
    both are None when nothing was reranked. `floor_score` is the space's floor score when the run
    was ranked, None when it had none: the space's may change later, and the run says what
    produced its proposals. `failure_reason` is shown to the
    person who started the run; it is set only while the run is `failed`.
    """

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    name = models.CharField(_("name"), max_length=200)
    catalogue_version = models.ForeignKey(
        CatalogueVersion, on_delete=models.PROTECT, related_name="+"
    )
    national_layers = models.ManyToManyField(NationalLayerVersion, related_name="+")
    documents: "models.ManyToManyField[Document, RunDocument]" = models.ManyToManyField(
        Document, through="RunDocument", related_name="+"
    )
    document_count = models.PositiveIntegerField()
    space = models.ForeignKey(EmbeddingSpace, on_delete=models.PROTECT, related_name="+")
    rerank_model_name = models.CharField(  # noqa: DJ001 -- None means nothing was reranked
        max_length=200, null=True, blank=True
    )
    rerank_model_name_source = models.CharField(  # noqa: DJ001 -- None means nothing was reranked, as for the name
        max_length=30,
        choices=[(source.value, source.value) for source in ModelNameSource],
        null=True,
        blank=True,
    )
    parameters = models.JSONField()
    floor_score = models.FloatField(null=True, blank=True)
    state = models.CharField(
        _("state"), max_length=20, choices=RunState.choices, default=RunState.QUEUED
    )
    failure_reason = models.TextField(_("why the run failed"), blank=True)
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("organisation_id", "id")
        constraints = (
            models.CheckConstraint(
                condition=models.Q(state__in=RunState.values),
                name="matching_assessmentrun_state_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(state=RunState.FAILED, failure_reason__gt="")
                | (~models.Q(state=RunState.FAILED) & models.Q(failure_reason="")),
                name="matching_assessmentrun_reason_only_when_failed",
            ),
            models.CheckConstraint(
                condition=models.Q(rerank_model_name__isnull=True, rerank_model_name_source=None)
                | models.Q(
                    rerank_model_name__isnull=False,
                    rerank_model_name_source__in=[source.value for source in ModelNameSource],
                ),
                name="matching_assessmentrun_rerank_name_with_source",
            ),
        )

    def __str__(self) -> str:
        return self.name

    def locked(self) -> "AssessmentRun":
        """The run read again and locked until the end of the transaction: what reviewing and
        ranking the run again take in turn, so that neither sees the other half done."""
        return (
            AssessmentRun.objects.for_organisation(self.organisation)
            .select_for_update()
            .get(pk=self.pk)
        )


class RunDocument(OrganisationScoped):
    """A document an assessment run reads. Scoped, with the same-organisation keys on both
    sides, so the database refuses a run that reads another organisation's document."""

    run = models.ForeignKey(AssessmentRun, on_delete=models.CASCADE, related_name="+")
    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="+")

    class Meta:
        ordering = ("run_id", "document_id")
        constraints = (
            models.UniqueConstraint(
                fields=("run", "document"), name="matching_rundocument_unique_in_run"
            ),
        )

    def __str__(self) -> str:
        return f"document {self.document_id} of run {self.run_id}"


class ProposalOrigin(models.TextChoices):
    MACHINE = "machine", _("Proposed by ranking")
    MANUAL = "manual", _("Added by a person")


class Proposal(OrganisationScoped):
    """A passage proposed as evidence for a requirement in a run. Never evidence by itself: only a
    person's decision makes it so (docs/ARCHITECTURE.md constraint 2).

    `similarity` is the highest cosine similarity of the passage to any query of the requirement;
    `rerank_score` the rerank model's score, when the run reranked; `rank` the position, from 1, in
    the order the run gave. `drivers` lists the up to three queries (requirement text, evidence
    example, national provision) most similar to the passage. Deleted with its passage, so with its
    document (docs/ARCHITECTURE.md section 10).

    A proposal a person added (`manual`) was found by a search, not by
    the ranking: it has no similarity and no drivers, and ranks after the run's own.
    """

    run = models.ForeignKey(AssessmentRun, on_delete=models.CASCADE, related_name="+")
    requirement = models.ForeignKey(Requirement, on_delete=models.PROTECT, related_name="+")
    passage = models.ForeignKey(Passage, on_delete=models.CASCADE, related_name="+")
    rank = models.PositiveIntegerField()
    similarity = models.FloatField(null=True, blank=True)
    rerank_score = models.FloatField(null=True, blank=True)
    drivers = models.JSONField()
    origin = models.CharField(max_length=10, choices=ProposalOrigin.choices)

    class Meta:
        ordering = ("run_id", "requirement_id", "rank", "passage_id")
        constraints = (
            models.UniqueConstraint(
                fields=("run", "requirement", "passage"),
                name="matching_proposal_unique_in_run",
            ),
            models.CheckConstraint(
                condition=models.Q(origin__in=ProposalOrigin.values),
                name="matching_proposal_origin_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(rank__gte=1), name="matching_proposal_rank_from_one"
            ),
            models.CheckConstraint(
                condition=models.Q(origin=ProposalOrigin.MANUAL)
                | models.Q(similarity__isnull=False),
                name="matching_proposal_machine_has_similarity",
            ),
        )

    def __str__(self) -> str:
        return f"passage {self.passage_id} for requirement {self.requirement_id} (#{self.rank})"


class ReviewVerdict(models.TextChoices):
    ACCEPTED = "accepted", _("Accepted")
    REJECTED = "rejected", _("Rejected")
    RESET = "reset", _("Reset to undecided")


@dataclass(frozen=True)
class StatusWording:
    """How a coverage status is named and defined to a person."""

    label: Promise
    definition: Promise


# The one wording of the four statuses (docs/ARCHITECTURE.md constraint 1), which the run's page and
# the gap report both read. It is here because `kanon.matching.coverage` imports no Django, gettext
# included.
COVERAGE_STATUS_WORDING: Final[Mapping[CoverageStatus, StatusWording]] = MappingProxyType(
    {
        CoverageStatus.NO_EVIDENCE_FOUND: StatusWording(
            _("No evidence found"), _("No proposal is accepted and none awaits review.")
        ),
        CoverageStatus.EVIDENCE_PROPOSED: StatusWording(
            _("Evidence proposed"), _("At least one proposal awaits review; none is accepted.")
        ),
        CoverageStatus.PARTIAL: StatusWording(
            _("Partial"),
            _(
                "At least one proposal is accepted; at least one evidence example has no "
                "accepted proposal."
            ),
        ),
        CoverageStatus.EVIDENCE_ACCEPTED: StatusWording(
            _("Evidence accepted"),
            _(
                "At least one proposal is accepted and every evidence example has an accepted "
                "proposal."
            ),
        ),
    }
)


# Characters. Room for a few paragraphs; a passage is about as long. A note is quoted in every
# report on its proposal, and the PDF's layout time grows with the longest text in it.
NOTE_MAX_LENGTH: Final = 2000


class Decision(OrganisationScoped, AppendOnly):
    """A reviewer's verdict on a proposal. The proposal's state is its latest decision; `reset`
    returns it to undecided. Only an accepted proposal counts as evidence (docs/ARCHITECTURE.md
    constraint 2).

    Decisions are events: a new one supersedes an older one, which stays as history. The model
    refuses to save an existing row or delete one; migration 0003 installs a trigger that refuses
    `UPDATE`, and one that refuses, at commit, the `DELETE` of a decision whose proposal still
    exists. Decisions go only with their proposal, so with its document (docs/ARCHITECTURE.md
    section 10): the check waits for the commit because Django deletes the decisions before the
    proposal.

    `evidence_examples` are the examples of the proposal's requirement the reviewer ticked on
    accepting; none means evidence for the requirement in general. Only an acceptance has any.
    They are as fixed as the row: migration 0005 refuses adding them in any transaction but the
    one that records the decision, and changing or removing them while the decision exists.
    """

    proposal = models.ForeignKey(Proposal, on_delete=models.CASCADE, related_name="+")
    verdict = models.CharField(max_length=10, choices=ReviewVerdict.choices)
    evidence_examples = models.ManyToManyField(EvidenceExample, blank=True, related_name="+")
    note = models.TextField(blank=True, max_length=NOTE_MAX_LENGTH)
    reviewer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("proposal_id", "id")
        constraints = (
            models.CheckConstraint(
                condition=models.Q(verdict__in=ReviewVerdict.values),
                name="matching_decision_verdict_valid",
            ),
            models.CheckConstraint(
                condition=LessThanOrEqual(Length("note"), NOTE_MAX_LENGTH),
                name="matching_decision_note_length",
            ),
        )

    def __str__(self) -> str:
        return f"{self.verdict} on proposal {self.proposal_id}"


class RationaleState(models.TextChoices):
    PENDING = "pending", _("Being written")
    READY = "ready", _("Written")
    FAILED = "failed", _("Not written")


class Rationale(OrganisationScoped):
    """A chat model's short explanation of why a passage was proposed for a requirement. Asked for
    by a person and written by the worker: `pending` until the job ends, then `ready` with the text
    and the model name the call returned, or `failed` with a reason a user can read.

    It is untrusted machine output (docs/ARCHITECTURE.md constraint 3): shown escaped and labelled,
    never read by ranking, coverage or a report. Deleting every row changes nothing else. Deleted
    with its proposal. At most one is pending per proposal, so asking twice makes one call.
    """

    proposal = models.ForeignKey(Proposal, on_delete=models.CASCADE, related_name="+")
    state = models.CharField(
        max_length=10, choices=RationaleState.choices, default=RationaleState.PENDING
    )
    text = models.TextField(blank=True)
    model_name = models.CharField(max_length=200, blank=True)
    failure_reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("proposal_id", "id")
        constraints = (
            models.CheckConstraint(
                condition=models.Q(state__in=RationaleState.values),
                name="matching_rationale_state_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(state=RationaleState.FAILED, failure_reason__gt="")
                | (~models.Q(state=RationaleState.FAILED) & models.Q(failure_reason="")),
                name="matching_rationale_reason_only_when_failed",
            ),
            models.CheckConstraint(
                condition=models.Q(state=RationaleState.READY, model_name__gt="")
                | (~models.Q(state=RationaleState.READY) & models.Q(text="", model_name="")),
                name="matching_rationale_text_only_when_ready",
            ),
            models.UniqueConstraint(
                fields=("proposal",),
                condition=models.Q(state=RationaleState.PENDING),
                name="matching_rationale_one_pending_per_proposal",
            ),
        )

    def __str__(self) -> str:
        return f"rationale {self.pk} of proposal {self.proposal_id} ({self.state})"
