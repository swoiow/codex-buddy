"""Domain failures with declared semantics; only transport loss permits reconnect.

Every BuddyError subclass declares its full semantics on the class itself:
the failure kind, the HTTP surface (status and whether the message may be
shown to an operator) and the recovery policy. This module is the single
source for those semantics — the HTTP layer translates through them instead
of improvising a mapping per handler, and the runtime reads recovery from
them instead of hard-coding which failures may reconnect or park.
"""

from dataclasses import dataclass
from enum import StrEnum


class FailureKind(StrEnum):
    """What a failure means, independent of which module raised it."""

    MALFORMED = "malformed"
    CONFLICT = "conflict"
    PRECONDITION = "precondition"
    AUTHORITY = "authority"
    TRANSPORT = "transport"
    PROTOCOL = "protocol"
    REJECTED = "rejected"
    BLOCKED = "blocked"
    INTERNAL = "internal"


class RecoveryPolicy(StrEnum):
    """What the system may do after a failure, without an operator decision."""

    RETRY = "retry"
    PARK = "park"
    TERMINAL = "terminal"
    OPERATOR_ACTION = "operator-action"


@dataclass(frozen=True, slots=True)
class ErrorSemantics:
    """The declared kind, HTTP surface and recovery policy of one failure."""

    kind: FailureKind
    status: int
    exposable: bool
    recovery: RecoveryPolicy


class BuddyError(Exception):
    """Base for explicitly classified application failures."""

    semantics = ErrorSemantics(FailureKind.INTERNAL, 500, False, RecoveryPolicy.TERMINAL)


class DomainError(BuddyError, ValueError):
    """Explicitly rejected business command or authority, not an internal fault."""

    semantics = ErrorSemantics(FailureKind.CONFLICT, 409, False, RecoveryPolicy.OPERATOR_ACTION)


class InputError(DomainError):
    """Malformed external command at a decoding boundary."""

    semantics = ErrorSemantics(FailureKind.MALFORMED, 400, False, RecoveryPolicy.TERMINAL)


class RuntimeTransportError(BuddyError, ConnectionError):
    """Native transport disconnected or timed out; delivery may be uncertain."""

    semantics = ErrorSemantics(FailureKind.TRANSPORT, 502, False, RecoveryPolicy.RETRY)


class RuntimeProtocolError(BuddyError, ValueError):
    """External response violates the known protocol or execution binding."""

    semantics = ErrorSemantics(FailureKind.PROTOCOL, 502, False, RecoveryPolicy.TERMINAL)


class RuntimeAuthorityError(DomainError):
    """A requested native operation is not authorized by local policy.

    Raised both for unauthorized providers and for the catalog precondition
    (selection submitted before discovery); the declared surface is the
    precondition one, because its message is the operator's next action.
    """

    semantics = ErrorSemantics(FailureKind.PRECONDITION, 409, True, RecoveryPolicy.OPERATOR_ACTION)


class RuntimeRejected(BuddyError, RuntimeError):
    """The native server explicitly rejected a request."""

    semantics = ErrorSemantics(FailureKind.REJECTED, 502, False, RecoveryPolicy.TERMINAL)


class RecoveryBlocked(BuddyError, RuntimeError):
    """Native history is unavailable; retry cannot prove recovery."""

    semantics = ErrorSemantics(FailureKind.BLOCKED, 503, False, RecoveryPolicy.PARK)


class PlanningConflict(DomainError):
    """The planner command is invalid or conflicts with planner state."""

    semantics = ErrorSemantics(FailureKind.MALFORMED, 400, False, RecoveryPolicy.TERMINAL)


class EvidenceUnavailable(BuddyError, ValueError):
    """The native history response cannot establish turn evidence."""

    semantics = ErrorSemantics(FailureKind.PROTOCOL, 502, False, RecoveryPolicy.TERMINAL)


class JobConflict(DomainError):
    """Job state, dependency or immutable identity conflicts with the command."""

    semantics = ErrorSemantics(FailureKind.CONFLICT, 409, False, RecoveryPolicy.OPERATOR_ACTION)


class SessionConflict(DomainError):
    """The requested session action conflicts with current ownership or state."""

    semantics = ErrorSemantics(FailureKind.CONFLICT, 409, False, RecoveryPolicy.OPERATOR_ACTION)


class ProvisioningConflict(DomainError):
    """Workflow preparation conflicts with authorization, binding or capacity."""

    semantics = ErrorSemantics(FailureKind.CONFLICT, 409, False, RecoveryPolicy.OPERATOR_ACTION)


class RevisionConflict(DomainError):
    """Plan revision conflicts with accepted history or current authorization."""

    semantics = ErrorSemantics(FailureKind.CONFLICT, 409, False, RecoveryPolicy.OPERATOR_ACTION)


class CompositionError(DomainError):
    """Invalid team composition or collaboration contract."""

    semantics = ErrorSemantics(FailureKind.MALFORMED, 400, False, RecoveryPolicy.TERMINAL)


class WorkspaceError(DomainError):
    """Invalid or unavailable deployment workspace binding."""

    semantics = ErrorSemantics(FailureKind.MALFORMED, 400, False, RecoveryPolicy.TERMINAL)


class ApprovalError(DomainError):
    """Invalid, expired or unsupported approval operation."""

    semantics = ErrorSemantics(FailureKind.CONFLICT, 409, False, RecoveryPolicy.OPERATOR_ACTION)


class ProfileError(DomainError):
    """Invalid or unavailable reusable profile revision."""

    semantics = ErrorSemantics(FailureKind.MALFORMED, 400, False, RecoveryPolicy.TERMINAL)


class WorkflowError(DomainError):
    """Invalid workflow manifest or execution binding."""

    semantics = ErrorSemantics(FailureKind.MALFORMED, 400, False, RecoveryPolicy.TERMINAL)


class SummaryConflict(DomainError):
    """Summary cannot be authorized from the available evidence."""

    semantics = ErrorSemantics(FailureKind.CONFLICT, 409, False, RecoveryPolicy.OPERATOR_ACTION)


class TurnConflict(DomainError):
    """Turn action conflicts with current native ownership or activity."""

    semantics = ErrorSemantics(FailureKind.CONFLICT, 409, False, RecoveryPolicy.OPERATOR_ACTION)


class FactResultError(BuddyError, ValueError):
    """A provider result is not usable within the bounded evidence contract."""

    semantics = ErrorSemantics(FailureKind.PROTOCOL, 502, False, RecoveryPolicy.TERMINAL)


class FactRejected(BuddyError, RuntimeError):
    """The remote fact tool explicitly rejected its invocation."""

    semantics = ErrorSemantics(FailureKind.REJECTED, 502, False, RecoveryPolicy.TERMINAL)


class FactTransportError(BuddyError, RuntimeError):
    """The configured fact provider could not be reached or authenticated."""

    semantics = ErrorSemantics(FailureKind.TRANSPORT, 502, False, RecoveryPolicy.RETRY)


class PushError(DomainError):
    """Malformed browser Push subscription or endpoint."""

    semantics = ErrorSemantics(FailureKind.MALFORMED, 400, False, RecoveryPolicy.TERMINAL)


class InteractionError(DomainError):
    """Malformed live Stop interaction decision."""

    semantics = ErrorSemantics(FailureKind.MALFORMED, 400, False, RecoveryPolicy.TERMINAL)


class ConfigurationError(DomainError):
    """Configured deployment precondition is not satisfied at startup."""

    semantics = ErrorSemantics(FailureKind.PRECONDITION, 503, False, RecoveryPolicy.OPERATOR_ACTION)


class HookDeliveryError(BuddyError):
    """The hook transport or its acknowledgment could not be validated."""

    semantics = ErrorSemantics(FailureKind.TRANSPORT, 502, False, RecoveryPolicy.RETRY)
