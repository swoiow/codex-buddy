"""Hook delivery failures, owned by the hooks package that raises them."""

from codex_buddy.domain.errors import BuddyError, ErrorSemantics, FailureKind, RecoveryPolicy


class HookDeliveryError(BuddyError):
    """The hook transport or its acknowledgment could not be validated."""

    semantics = ErrorSemantics(FailureKind.TRANSPORT, 502, False, RecoveryPolicy.RETRY)
