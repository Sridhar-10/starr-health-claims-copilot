"""Claim status workflow with explicit, validated transitions."""

RECEIVED = "received"
PROCESSING = "processing"
ADJUDICATED = "adjudicated"        # engine/officer decision ready, not yet sent
REVIEW_REQUIRED = "review_required"  # QUERY: an officer must act
SUBMITTED = "submitted"            # decision sent to the core system (terminal)
FAILED = "failed"                  # processing error; may be retried

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    RECEIVED: {PROCESSING},
    PROCESSING: {ADJUDICATED, REVIEW_REQUIRED, FAILED},
    ADJUDICATED: {PROCESSING, SUBMITTED},
    REVIEW_REQUIRED: {PROCESSING, ADJUDICATED, SUBMITTED},
    FAILED: {PROCESSING},
    SUBMITTED: set(),
}


class InvalidTransition(Exception):
    def __init__(self, current: str, target: str):
        self.current = current
        self.target = target
        super().__init__(f"Claim cannot move from '{current}' to '{target}'")


def can_transition(current: str, target: str) -> bool:
    return target in ALLOWED_TRANSITIONS.get(current, set())


def transition(claim, target: str) -> str:
    """Move ``claim`` to ``target`` or raise :class:`InvalidTransition`."""
    previous = claim.status

    if previous == target:
        return previous
    if not can_transition(previous, target):
        raise InvalidTransition(previous, target)

    claim.status = target
    return previous
