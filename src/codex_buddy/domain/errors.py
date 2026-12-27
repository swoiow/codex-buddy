"""Domain failures and the shared error-semantics kernel.

Runtime, hook and configuration failures live with their owners
(runtime.errors, hooks.errors, config) and import the kernel from here;
only transport loss permits reconnect.

Every BuddyError subclass declares its full semantics on the class itself:
the failure kind, the HTTP surface (status and whether the message may be
shown to an operator) and the recovery policy. The HTTP layer translates
through those declarations instead of improvising a mapping per handler,
and the runtime reads recovery from them instead of hard-coding which
failures may reconnect or park.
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


class PolicyAuthorityError(DomainError):
    """Local policy does not authorize the requested native operation.

    Same operator surface as the runtime catalog precondition (409,
    exposable: the message names what policy refused), but the kind is
    authority, not a missing precondition the operator can satisfy by
    discovering first. The two are unrelated by inheritance: a catch naming
    one does not cover the other.
    """

    semantics = ErrorSemantics(FailureKind.AUTHORITY, 409, True, RecoveryPolicy.OPERATOR_ACTION)


class PlanningError(DomainError):
    """Malformed planner command at a decoding or invariant boundary."""

    semantics = ErrorSemantics(FailureKind.MALFORMED, 400, False, RecoveryPolicy.TERMINAL)


class PlanningConflict(PlanningError):
    """The planner command conflicts with current planner or session state."""

    semantics = ErrorSemantics(FailureKind.CONFLICT, 409, False, RecoveryPolicy.OPERATOR_ACTION)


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


class PruningError(DomainError):
    """Rollout pruning refused: invariant, state or nothing-to-prune.

    Exposable: the message names why pruning refused (busy session,
    inconsistent rollout, kept window covers everything), which is the
    operator's next action, and carries no transcript content.
    """

    semantics = ErrorSemantics(FailureKind.CONFLICT, 409, True, RecoveryPolicy.OPERATOR_ACTION)


class PushError(DomainError):
    """Malformed browser Push subscription or endpoint."""

    semantics = ErrorSemantics(FailureKind.MALFORMED, 400, False, RecoveryPolicy.TERMINAL)


class InteractionError(DomainError):
    """Malformed live Stop interaction decision."""

    semantics = ErrorSemantics(FailureKind.MALFORMED, 400, False, RecoveryPolicy.TERMINAL)
