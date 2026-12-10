"""Native-runtime failures: transport, protocol, catalog and fact providers.

These classes live with the runtime that raises them; the shared semantics
kernel (BuddyError, FailureKind, ErrorSemantics, RecoveryPolicy) stays in
domain.errors, which this module imports and domain never imports back.
"""

from collections.abc import Mapping

from codex_buddy.domain.errors import BuddyError, ErrorSemantics, FailureKind, RecoveryPolicy
from codex_buddy.domain.models import ModelSelection, runtime_params


class RuntimeTransportError(BuddyError, ConnectionError):
    """Native transport disconnected or timed out; delivery may be uncertain."""

    semantics = ErrorSemantics(FailureKind.TRANSPORT, 502, False, RecoveryPolicy.RETRY)


class RuntimeProtocolError(BuddyError, ValueError):
    """External response violates the known protocol or execution binding."""

    semantics = ErrorSemantics(FailureKind.PROTOCOL, 502, False, RecoveryPolicy.TERMINAL)


class CatalogPreconditionError(BuddyError, ValueError):
    """The catalog precondition for a native operation is not yet satisfied.

    Raised when a selection is submitted before discovery; the message is
    exposable because it is the operator's exact next action. This is the
    runtime half of the former RuntimeAuthorityError: pure policy refusals
    are domain PolicyAuthorityError, and the two are no longer related by
    inheritance, so a catch naming one does not silently cover the other.
    ValueError is retained so existing malformed-input catches keep working.
    """

    semantics = ErrorSemantics(FailureKind.PRECONDITION, 409, True, RecoveryPolicy.OPERATOR_ACTION)


class RuntimeRejected(BuddyError, RuntimeError):
    """The native server explicitly rejected a request."""

    semantics = ErrorSemantics(FailureKind.REJECTED, 502, False, RecoveryPolicy.TERMINAL)


class RpcError(RuntimeRejected):
    """A structured server rejection; callers must not log its raw payload."""

    semantics = ErrorSemantics(FailureKind.REJECTED, 502, False, RecoveryPolicy.TERMINAL)

    def __init__(self, error: object) -> None:
        """Normalize error fields once without exposing raw server payloads."""
        fields = error if isinstance(error, dict) else {}
        code, message = fields.get("code"), fields.get("message")
        self.code = code if type(code) is int else None
        self.message = message if isinstance(message, str) else ""
        super().__init__("App Server rejected request")


class RecoveryBlocked(BuddyError, RuntimeError):
    """Native history is unavailable; retry cannot prove recovery."""

    semantics = ErrorSemantics(FailureKind.BLOCKED, 503, False, RecoveryPolicy.PARK)


class EvidenceUnavailable(BuddyError, ValueError):
    """The native history response cannot establish turn evidence."""

    semantics = ErrorSemantics(FailureKind.PROTOCOL, 502, False, RecoveryPolicy.TERMINAL)


class FactResultError(BuddyError, ValueError):
    """A provider result is not usable within the bounded evidence contract."""

    semantics = ErrorSemantics(FailureKind.PROTOCOL, 502, False, RecoveryPolicy.TERMINAL)


class FactRejected(BuddyError, RuntimeError):
    """The remote fact tool explicitly rejected its invocation."""

    semantics = ErrorSemantics(FailureKind.REJECTED, 502, False, RecoveryPolicy.TERMINAL)


class FactTransportError(BuddyError, RuntimeError):
    """The configured fact provider could not be reached or authenticated."""

    semantics = ErrorSemantics(FailureKind.TRANSPORT, 502, False, RecoveryPolicy.RETRY)


def verify_selection(response: Mapping[str, object], selection: ModelSelection | None) -> None:
    """Block explicit selection mismatch before attaching an execution connection."""
    if not isinstance(response, Mapping) or any(
        response.get(key) != value for key, value in runtime_params(selection).items()
    ):
        raise RuntimeProtocolError("App Server did not confirm model/provider selection")
