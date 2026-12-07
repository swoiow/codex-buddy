"""Domain-specific failures; only transport loss permits automatic reconnect."""


class BuddyError(Exception):
    """Base for explicitly classified application failures."""


class DomainError(BuddyError, ValueError):
    """Explicitly rejected business command or authority, not an internal fault."""


class InputError(DomainError):
    """Malformed external command at a decoding boundary."""


class RuntimeTransportError(BuddyError, ConnectionError):
    """Native transport disconnected or timed out; delivery may be uncertain."""


class RuntimeProtocolError(BuddyError, ValueError):
    """External response violates the known protocol or execution binding."""


class RuntimeAuthorityError(DomainError):
    """A requested native operation is not authorized by local policy."""


class RuntimeRejected(BuddyError, RuntimeError):
    """The native server explicitly rejected a request."""


class RecoveryBlocked(BuddyError, RuntimeError):
    """Native history is unavailable; retry cannot prove recovery."""


class PlanningConflict(DomainError):
    """The planner command conflicts with existing authority or state."""


class EvidenceUnavailable(BuddyError, ValueError):
    """The native history response cannot establish turn evidence."""


class JobConflict(DomainError):
    """Job state, dependency or immutable identity conflicts with the command."""


class SessionConflict(DomainError):
    """The requested session action conflicts with current ownership or state."""


class ProvisioningConflict(DomainError):
    """Workflow preparation conflicts with authorization, binding or capacity."""


class RevisionConflict(DomainError):
    """Plan revision conflicts with accepted history or current authorization."""


class CompositionError(DomainError):
    """Invalid team composition or collaboration contract."""


class WorkspaceError(DomainError):
    """Invalid or unavailable deployment workspace binding."""


class ApprovalError(DomainError):
    """Invalid, expired or unsupported approval operation."""


class ProfileError(DomainError):
    """Invalid or unavailable reusable profile revision."""


class WorkflowError(DomainError):
    """Invalid workflow manifest or execution binding."""


class SummaryConflict(DomainError):
    """Summary cannot be authorized from the available evidence."""


class TurnConflict(DomainError):
    """Turn action conflicts with current native ownership or activity."""


class FactResultError(BuddyError, ValueError):
    """A provider result is not usable within the bounded evidence contract."""


class FactRejected(BuddyError, RuntimeError):
    """The remote fact tool explicitly rejected its invocation."""


class FactTransportError(BuddyError, RuntimeError):
    """The configured fact provider could not be reached or authenticated."""


class HookDeliveryError(BuddyError):
    """The hook transport or its acknowledgment could not be validated."""
