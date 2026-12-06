"""Authenticated capability projection from the authoritative configuration."""

from .workspaces import public_workspaces


def capabilities(cfg, catalog, providers):
    """Describe supported configured operations, not claims of runtime connectivity."""
    return {
        "contract": 1,
        "features": {
            "static_jobs": bool(cfg.managed_threads),
            "hook_continuation": cfg.enable_write,
            "static_teams": bool(cfg.role_threads),
            "dynamic_teams": bool(catalog),
            "manual_approvals": cfg.enable_approvals,
            "runtime_text": cfg.capture_text,
            "facts": bool(providers),
            "model_selection": False,
            "provider_selection": False,
            "reusable_threads": bool(catalog),
            "schedule_editing": False,
            "automatic_summary": False,
        },
        "workspaces": public_workspaces(catalog),
    }
