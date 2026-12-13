"""Shared exception identities for scheduler adapters."""

class SafetyError(RuntimeError):
    pass


class PendingError(RuntimeError):
    pass


class TaskUnavailable(PendingError):
    """A positively unavailable task has not sent any irreversible action."""


class ArenaQuotaExhausted(TaskUnavailable):
    """All original actions settled and home verified; unmet rewards are explicit."""


class LeaseBlocked(RuntimeError):
    pass


def require_verified(condition, detail: str) -> None:
    """Missing positive evidence must leave the current operation pending."""
    if not condition:
        raise PendingError(detail)


def pending_if(blocked, detail: str) -> None:
    """A known blocker is never a completion or a reason to repeat input."""
    if blocked:
        raise PendingError(detail)
