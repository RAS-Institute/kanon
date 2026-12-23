"""Why was this proposed? A chat model's short explanation of a proposal.

A person asks (`request`), which stores a `pending` rationale and queues the job; the worker writes
it (`generate`), because a chat call may take minutes and a request may not. The explanation is
untrusted machine output: nothing here or anywhere else reads it back into a status, a score, a rank
or a report (docs/ARCHITECTURE.md constraint 3). With no chat profile active (the default), nothing
asks and nothing calls a chat model.

The requirement's text and the passage's text go to the model only through `gateway.explain`, which
applies the residency policy (docs/ARCHITECTURE.md constraint 4); a refusal, like any failure of the
call, leaves the rationale `failed` with the gateway's message.
"""

from typing import Final

from django.db import transaction
from django.utils.translation import gettext as _
from procrastinate.contrib.django import app

from kanon.accounts.errors import CapabilityRequiredError
from kanon.accounts.models import User
from kanon.accounts.permissions import Capability
from kanon.accounts.services import require_capability
from kanon.ai import gateway
from kanon.ai.errors import AiError
from kanon.ai.models import ModelRole
from kanon.matching.errors import ChatModelNotActiveError
from kanon.matching.models import Proposal, Rationale, RationaleState
from kanon.matching.prompts import MAX_TOKENS, SYSTEM_PROMPT, user_message

# The name the worker knows the job by; `kanon.matching.tasks` registers it. A stored job
# carries its name, so it is not renamed while jobs may be queued.
EXPLAIN_TASK: Final = "matching.explain"


def explanations_offered() -> bool:
    """Whether the review page offers explanations: only while a chat profile is active."""
    return gateway.active_identity(ModelRole.CHAT) is not None


def request(proposal: Proposal, actor: User) -> Rationale:
    """Ask for an explanation of the proposal: store a `pending` rationale and queue its job,
    in one transaction. While one is pending, asking again returns it and queues nothing.

    Refused unless the actor may decide in the proposal's organisation and a chat profile is
    active."""
    require_capability(actor, proposal.organisation, Capability.DECIDE)
    if not explanations_offered():
        raise ChatModelNotActiveError
    organisation = proposal.organisation
    with transaction.atomic():
        # Two people asking at once wait for each other here, so one rationale is pending.
        Proposal.objects.for_organisation(organisation).select_for_update().get(pk=proposal.pk)
        pending = _pending(proposal)
        if pending is not None:
            return pending
        rationale = Rationale.objects.create(organisation=organisation, proposal=proposal)
        app.configure_task(
            EXPLAIN_TASK, allow_unknown=False, lock=f"{EXPLAIN_TASK}:{proposal.pk}"
        ).defer(proposal_id=proposal.pk, organisation_id=organisation.pk, actor_id=actor.pk)
    return rationale


def generate(proposal: Proposal, actor: User) -> Rationale | None:
    """Write the proposal's pending rationale: `ready` with the reply and the model name the
    call returned, or `failed` with a reason the person can read. None
    when nothing is pending, so a job run twice calls the model once.

    The actor's capability and the chat profile are checked again: either may have changed
    since the person asked."""
    rationale = _pending(proposal)
    if rationale is None:
        return None
    try:
        require_capability(actor, proposal.organisation, Capability.DECIDE)
        explanation = _explain(proposal)
    except (AiError, CapabilityRequiredError, ChatModelNotActiveError) as error:
        rationale.state = RationaleState.FAILED
        rationale.failure_reason = str(error)
        rationale.save(update_fields=["state", "failure_reason"])
        return rationale
    rationale.state = RationaleState.READY
    rationale.text = explanation.text
    rationale.model_name = explanation.answered_by.profile.model_name
    rationale.save(update_fields=["state", "text", "model_name"])
    return rationale


def generate_for(proposal_id: int, organisation_id: int, actor_id: int) -> Rationale | None:
    """`generate`, for the job, which names the proposal, its organisation and the person who
    asked by id. A proposal that is not the organisation's, or no longer exists (a new ranking
    or a deleted document took it, and its rationale with it), has nothing to write."""
    proposal = _proposal_of_organisation(proposal_id, organisation_id)
    if proposal is None:
        return None
    return generate(proposal, User.objects.get(pk=actor_id))


def record_rationale_failure(proposal_id: int, organisation_id: int, reason: str) -> None:
    """Mark the proposal's pending rationale `failed`, with `reason`, so that its page stops
    waiting for it and the person can ask again."""
    proposal = _proposal_of_organisation(proposal_id, organisation_id)
    rationale = None if proposal is None else _pending(proposal)
    if rationale is None:
        return
    rationale.state = RationaleState.FAILED
    rationale.failure_reason = reason
    rationale.save(update_fields=["state", "failure_reason"])


def fault_reason() -> str:
    """The reason shown when the job stopped on a defect in Kanon rather than on the call."""
    return _(
        "Kanon could not write this explanation because of a fault in Kanon itself. Ask again; "
        "if it fails again, ask your administrator, who can find the details in the worker's log."
    )


def _explain(proposal: Proposal) -> gateway.Explanation:
    expected = gateway.active_identity(ModelRole.CHAT)
    if expected is None:
        raise ChatModelNotActiveError
    return gateway.explain(
        expected,
        SYSTEM_PROMPT,
        user_message(proposal.requirement.text, proposal.passage.text),
        MAX_TOKENS,
    )


def _pending(proposal: Proposal) -> Rationale | None:
    return (
        Rationale.objects.for_organisation(proposal.organisation)
        .filter(proposal=proposal, state=RationaleState.PENDING)
        .first()
    )


def _proposal_of_organisation(proposal_id: int, organisation_id: int) -> Proposal | None:
    return (
        Proposal.objects.for_organisation_id(organisation_id)
        .select_related("requirement", "passage")
        .filter(pk=proposal_id)
        .first()
    )
