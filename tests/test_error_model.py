"""The error model is total: every classified failure declares its semantics."""

import codex_buddy.domain.profiles  # noqa: F401  (registers ProfileConflict)
import codex_buddy.runtime.rpc  # noqa: F401  (registers RpcError)
from codex_buddy.domain.errors import (
    BuddyError,
    ErrorSemantics,
    FailureKind,
    RecoveryPolicy,
)


def _subclasses(cls):
    for child in cls.__subclasses__():
        yield child
        yield from _subclasses(child)


def test_every_classified_failure_declares_its_own_semantics():
    classes = set(_subclasses(BuddyError))
    # The taxonomy is larger than the errors module alone: ProfileConflict
    # lives with the profile contracts and RpcError with the RPC adapter.
    assert len(classes) >= 25
    for cls in classes:
        # Inherited semantics would silently reuse another failure's surface;
        # each class must declare its own in its own class body.
        assert "semantics" in cls.__dict__, cls.__name__
        semantics = cls.__dict__["semantics"]
        assert isinstance(semantics, ErrorSemantics), cls.__name__
        assert isinstance(semantics.kind, FailureKind), cls.__name__
        assert isinstance(semantics.recovery, RecoveryPolicy), cls.__name__
        assert 400 <= semantics.status <= 599, cls.__name__


def test_recovery_policies_match_the_classified_kinds():
    # Project policy: only classified transport loss may reconnect, and only
    # a blocked failure may park its supervisor instead of exiting.
    for cls in set(_subclasses(BuddyError)) | {BuddyError}:
        semantics = cls.semantics
        if semantics.recovery is RecoveryPolicy.RETRY:
            assert semantics.kind is FailureKind.TRANSPORT, cls.__name__
        if semantics.recovery is RecoveryPolicy.PARK:
            assert semantics.kind is FailureKind.BLOCKED, cls.__name__


def test_exposable_failures_carry_operator_actionable_messages():
    # An exposable surface is a promise that str(exc) is safe and useful for
    # an operator; today only the catalog precondition makes that promise.
    exposable = [cls.__name__ for cls in set(_subclasses(BuddyError)) if cls.semantics.exposable]
    assert exposable == ["RuntimeAuthorityError"]
