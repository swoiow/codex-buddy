"""The error model is total: every classified failure declares its semantics."""

import ast
import importlib
import pkgutil
from pathlib import Path

import codex_buddy
from codex_buddy.config import ConfigurationError
from codex_buddy.domain.errors import (
    BuddyError,
    DomainError,
    ErrorSemantics,
    FailureKind,
    PlanningConflict,
    PlanningError,
    PolicyAuthorityError,
    RecoveryPolicy,
)
from codex_buddy.domain.interaction import InteractionConflict
from codex_buddy.domain.profiles import ProfileConflict
from codex_buddy.domain.push import PushConflict
from codex_buddy.hooks.errors import HookDeliveryError
from codex_buddy.runtime.errors import CatalogPreconditionError, RpcError


# The one module a [test]-only install cannot import: the optional
# notifications extra (app.py tolerates its absence the same way). It is not
# exempt from the completeness check — see the AST fallback below.
_OPTIONAL_MODULES = {"codex_buddy.runtime.web_push"}


def _import_whole_package():
    """Import every module in the package so no subclass stays unregistered.

    A BuddyError subclass registers itself by being defined; importing only
    the modules a test happens to name would let a subclass in any other
    module escape the semantics checks below. Walking the whole package
    closes that hole: a new module is covered the day it lands.
    """
    imported, failed = [], {}
    for info in pkgutil.walk_packages(codex_buddy.__path__, prefix="codex_buddy."):
        try:
            importlib.import_module(info.name)
        except ImportError as exc:  # optional-extra absence only, checked below
            failed[info.name] = exc
        else:
            imported.append(info.name)
    assert set(failed) <= _OPTIONAL_MODULES, failed
    return imported, failed


def _subclasses(cls):
    for child in cls.__subclasses__():
        yield child
        yield from _subclasses(child)


def _all_error_classes():
    imported, failed = _import_whole_package()
    # The walk must actually cover the package, not silently shrink to the
    # modules this file imports by name.
    assert len(imported) + len(failed) >= 70
    classes = set(_subclasses(BuddyError))
    # A module that could not be imported (optional extra absent) must not
    # hide a subclass: scan its source for any class deriving from a known
    # error class and fail if one exists unchecked.
    known = {cls.__name__ for cls in classes} | {"BuddyError"}
    for name in failed:
        spec = importlib.util.find_spec(name)
        tree = ast.parse(Path(spec.origin).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                bases = {
                    base.id if isinstance(base, ast.Name) else getattr(base, "attr", None)
                    for base in node.bases
                }
                assert not bases & known, (name, node.name, bases & known)
    return classes


def test_every_classified_failure_declares_its_own_semantics():
    classes = _all_error_classes()
    # The taxonomy spans the partitioned homes: domain kernel and conflicts,
    # runtime errors (incl. RpcError), hooks and the composition root.
    assert len(classes) >= 33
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
    for cls in _all_error_classes() | {BuddyError}:
        semantics = cls.semantics
        if semantics.recovery is RecoveryPolicy.RETRY:
            assert semantics.kind is FailureKind.TRANSPORT, cls.__name__
        if semantics.recovery is RecoveryPolicy.PARK:
            assert semantics.kind is FailureKind.BLOCKED, cls.__name__


def test_exposable_failures_carry_operator_actionable_messages():
    # An exposable surface is a promise that str(exc) is safe and useful for
    # an operator; the authority pair (catalog precondition and policy
    # refusal) and pruning refusals make that promise, all at 409. Pruning
    # messages name the refusal reason and carry no transcript content.
    exposable = sorted(cls.__name__ for cls in _all_error_classes() if cls.semantics.exposable)
    assert exposable == ["CatalogPreconditionError", "PolicyAuthorityError", "PruningError"]


def test_kind_names_match_declared_semantics():
    # M6-2/M6-3: a class named *Conflict declares the conflict kind at 409,
    # the malformed planning family stays 400, capacity conflicts ride the
    # conflict classes, and AUTHORITY is the policy refusal kind while the
    # catalog precondition keeps its own.
    for cls in (PlanningConflict, ProfileConflict, PushConflict, InteractionConflict):
        assert cls.semantics.kind is FailureKind.CONFLICT, cls.__name__
        assert cls.semantics.status == 409, cls.__name__
        assert cls.semantics.recovery is RecoveryPolicy.OPERATOR_ACTION, cls.__name__
    assert PlanningError.semantics.kind is FailureKind.MALFORMED
    assert PlanningError.semantics.status == 400
    assert PolicyAuthorityError.semantics.kind is FailureKind.AUTHORITY
    assert PolicyAuthorityError.semantics.status == 409
    assert CatalogPreconditionError.semantics.kind is FailureKind.PRECONDITION
    assert CatalogPreconditionError.semantics.status == 409


def test_error_classes_live_with_their_owners():
    # M6-4 partition: policy refusal is domain, the catalog precondition and
    # RPC rejection are runtime, hook delivery is hooks, configuration is
    # the composition root. The authority pair is split, not parent/child:
    # neither catch covers the other.
    assert PolicyAuthorityError.__module__ == "codex_buddy.domain.errors"
    assert issubclass(PolicyAuthorityError, DomainError)
    assert CatalogPreconditionError.__module__ == "codex_buddy.runtime.errors"
    assert not issubclass(CatalogPreconditionError, DomainError)
    assert not issubclass(PolicyAuthorityError, CatalogPreconditionError)
    assert not issubclass(CatalogPreconditionError, PolicyAuthorityError)
    # ValueError is retained on the catalog side so malformed-input catches
    # that historically covered it keep working.
    assert issubclass(CatalogPreconditionError, ValueError)
    assert RpcError.__module__ == "codex_buddy.runtime.errors"
    assert HookDeliveryError.__module__ == "codex_buddy.hooks.errors"
    assert ConfigurationError.__module__ == "codex_buddy.config"
    # Configuration parents on BuddyError directly, not DomainError, with
    # its semantics unchanged.
    assert not issubclass(ConfigurationError, DomainError)
    assert ConfigurationError.semantics.kind is FailureKind.PRECONDITION
    assert ConfigurationError.semantics.status == 503
    assert not ConfigurationError.semantics.exposable
