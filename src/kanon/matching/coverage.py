"""Coverage of one requirement: a pure function of its evidence examples and the latest state of
each proposal for it (docs/ARCHITECTURE.md section 4).

Pure: no I/O, no Django, no other Kanon module (an import-linter contract holds it to that).
Coverage is never stored; it is computed again on every read from proposals and decisions, so
there is nothing to keep in sync.

The four statuses are the complete list (docs/ARCHITECTURE.md constraint 1). None of them says, or
may be read as saying, that an organisation meets a requirement: they describe what a person has
accepted as evidence and what still awaits review.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum


class CoverageStatus(StrEnum):
    # No proposal is accepted and none awaits review.
    NO_EVIDENCE_FOUND = "no_evidence_found"
    # At least one proposal awaits review; none is accepted.
    EVIDENCE_PROPOSED = "evidence_proposed"
    # At least one proposal is accepted; at least one evidence example has no accepted one.
    PARTIAL = "partial"
    # At least one proposal is accepted and every evidence example has one.
    EVIDENCE_ACCEPTED = "evidence_accepted"


class ReviewState(StrEnum):
    """A proposal's state by its latest decision; a reset returns it to undecided."""

    UNDECIDED = "undecided"
    ACCEPTED = "accepted"
    REJECTED = "rejected"


@dataclass(frozen=True)
class ReviewedProposal:
    """A proposal's id, its state, and the evidence examples its acceptance names (by id).

    Examples count only while the proposal is accepted; an acceptance that names none is
    evidence for the requirement in general."""

    proposal_id: int
    state: ReviewState
    evidence_example_ids: frozenset[int] = field(default_factory=frozenset)


@dataclass(frozen=True)
class Coverage:
    """The requirement's status; the accepted proposals, in the order given; and for each
    evidence example, in the order given, the accepted proposals that name it (none when it has
    no accepted match)."""

    status: CoverageStatus
    accepted: tuple[int, ...]
    covering: dict[int, tuple[int, ...]]


def coverage(
    evidence_example_ids: Sequence[int], proposals: Iterable[ReviewedProposal]
) -> Coverage:
    """The coverage of a requirement with these evidence examples and these proposals.

    A requirement with no evidence examples needs one accepted proposal to be
    `evidence_accepted`: with nothing to cover, every example is covered."""
    proposals = list(proposals)
    accepted = [proposal for proposal in proposals if proposal.state == ReviewState.ACCEPTED]
    covering = {
        example_id: tuple(
            proposal.proposal_id
            for proposal in accepted
            if example_id in proposal.evidence_example_ids
        )
        for example_id in evidence_example_ids
    }
    return Coverage(
        _status(accepted, proposals, covering),
        tuple(proposal.proposal_id for proposal in accepted),
        covering,
    )


def _status(
    accepted: Sequence[ReviewedProposal],
    proposals: Sequence[ReviewedProposal],
    covering: dict[int, tuple[int, ...]],
) -> CoverageStatus:
    if accepted and all(covering.values()):
        return CoverageStatus.EVIDENCE_ACCEPTED
    if accepted:
        return CoverageStatus.PARTIAL
    if any(proposal.state == ReviewState.UNDECIDED for proposal in proposals):
        return CoverageStatus.EVIDENCE_PROPOSED
    return CoverageStatus.NO_EVIDENCE_FOUND
