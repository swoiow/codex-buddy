"""Authenticated capability projection from the authoritative configuration."""

from collections.abc import Mapping

from codex_buddy.config import Config
from codex_buddy.domain.workspaces import WorkspaceCatalog, public_workspaces
from codex_buddy.runtime.facts import FactProvider


def ai_planning_enabled(cfg: Config, catalog: WorkspaceCatalog) -> bool:
    """Single predicate behind the planning gate and its projection below."""
    return bool(catalog and cfg.capture_text)


def capabilities(
    cfg: Config,
    catalog: WorkspaceCatalog,
    providers: Mapping[str, FactProvider],
) -> dict[str, object]:
    """Describe supported configured operations, not claims of runtime connectivity."""
    return {
        "contract": 1,
        "features": {
            "static_jobs": bool(cfg.managed_threads),
            "hook_continuation": cfg.enable_write,
            "interactive_stop": cfg.enable_write and cfg.stop_wait_seconds > 0,
            "web_push": cfg.enable_write and bool(cfg.push_key_file),
            "static_teams": bool(cfg.role_threads),
            "dynamic_teams": bool(catalog),
            "manual_composition": bool(catalog),
            "agent_lifecycle": bool(catalog),
            "profile_assets": cfg.enable_write,
            "ai_planning": ai_planning_enabled(cfg, catalog),
            "plan_revisions": bool(catalog),
            "manual_approvals": cfg.enable_approvals,
            "runtime_text": cfg.capture_text,
            "facts": bool(providers),
            "model_selection": bool(catalog and cfg.app_server_url),
            "provider_selection": bool(catalog and cfg.model_providers),
            "reusable_threads": bool(catalog),
            "schedule_editing": False,
            "automatic_summary": False,
            "workflow_reports": cfg.enable_write,
            "summary_jobs": bool(cfg.enable_write and cfg.app_server_url),
        },
        "workspaces": public_workspaces(catalog),
        "model_providers": list(cfg.model_providers),
    }
