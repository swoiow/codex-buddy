"""Persistable runtime identity; live transport resources never belong to this model."""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True, slots=True)
class BindingOwner:
    """Discriminate plan agent, legacy stage and independent reusable session."""

    kind: Literal["agent", "legacy_stage", "session"]
    owner_id: str
    workflow_id: str | None = None


@dataclass(frozen=True, slots=True)
class ModelSelection:
    """Explicit model and provider selection; absent means native defaults."""

    model: str
    provider: str | None

    def as_dict(self):
        """Return the existing model selection wire shape."""
        return {"model": self.model, "provider": self.provider}


@dataclass(frozen=True, slots=True)
class RuntimeBinding:
    """A durable reference to a Codex thread, not a connection or copied history."""

    owner: BindingOwner
    thread_id: str
    runtime_url: str
    workspace_id: str | None
    workspace_root: str
    execution_mode: Literal["native", "read-only"]
    selection: ModelSelection | None = None

    def selection_params(self):
        """Return the existing optional selection contract."""
        return self.selection.as_dict() if self.selection else {}
