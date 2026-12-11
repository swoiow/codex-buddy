"""Modeled persistence failures; sqlite types never cross the storage boundary.

Services decide recovery from these classes (quarantine a deterministic
constraint failure, retain on an unclassified outage) without importing
sqlite3. The raw driver error stays chained as __cause__ for diagnosis
and is never part of the operator surface.
"""

from codex_buddy.domain.errors import BuddyError, ErrorSemantics, FailureKind, RecoveryPolicy


class StorageError(BuddyError):
    """Unclassified persistence failure at the storage boundary."""

    semantics = ErrorSemantics(FailureKind.INTERNAL, 500, False, RecoveryPolicy.OPERATOR_ACTION)


class StorageConstraintError(StorageError):
    """Deterministic constraint failure: the record itself is rejected.

    Same operator surface as StorageError; the subclass exists so callers
    can tell "this record will never persist" from a transient outage.
    """

    semantics = ErrorSemantics(FailureKind.INTERNAL, 500, False, RecoveryPolicy.OPERATOR_ACTION)
