"""Domain-specific failures; only transport loss permits automatic reconnect."""


class BuddyError(Exception):
    """Base for explicitly classified application failures."""


class RuntimeTransportError(BuddyError, ConnectionError):
    """Native transport disconnected or timed out; delivery may be uncertain."""


class RuntimeProtocolError(BuddyError, ValueError):
    """External response violates the known protocol or execution binding."""


class RuntimeAuthorityError(BuddyError, ValueError):
    """A requested native operation is not authorized by local policy."""


class RuntimeRejected(BuddyError, RuntimeError):
    """The native server explicitly rejected a request."""


class RecoveryBlocked(BuddyError, RuntimeError):
    """Native history is unavailable; retry cannot prove recovery."""


class PlanningConflict(BuddyError, ValueError):
    """The planner command conflicts with existing authority or state."""


class EvidenceUnavailable(BuddyError, ValueError):
    """The native history response cannot establish turn evidence."""


class JobConflict(BuddyError, ValueError):
    """Job state, dependency or immutable identity conflicts with the command."""


class SessionConflict(BuddyError, ValueError):
    """The requested session action conflicts with current ownership or state."""


class ProvisioningConflict(BuddyError, ValueError):
    """Workflow preparation conflicts with authorization, binding or capacity."""


class RevisionConflict(BuddyError, ValueError):
    """Plan revision conflicts with accepted history or current authorization."""
