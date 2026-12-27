"""Codex version lock: parse, assess, warn once, expose (ADR-0009)."""

from dataclasses import replace

import pytest

from codex_buddy.app import BuddyController
from codex_buddy.config import Config, ConfigurationError
from codex_buddy.runtime.version_lock import (
    CodexVersionState,
    assess,
    parse_server_info,
    validate_version_specs,
)


def info(agent: object) -> object:
    return parse_server_info(
        {"userAgent": agent, "codexHome": "/x", "platformFamily": "unix", "platformOs": "linux"}
    )


def test_parse_user_agent_variants() -> None:
    live = info("codex_buddy/0.164.0-alpha.9 (Ubuntu 24.4.0; x86_64) unknown (codex_buddy; 0.7.9)")
    assert live.version == "0.164.0-alpha.9"
    assert live.platform_family == "unix"
    assert live.platform_os == "linux"
    assert info("probe/0.177.1 (macOS 15; arm64)").version == "0.177.1"
    assert info("probe/1.2 (x)").version == "1.2"


@pytest.mark.parametrize(
    "result",
    [
        None,
        "nope",
        {},
        {"userAgent": None},
        {"userAgent": 42},
        {"userAgent": ""},
        {"userAgent": "no-version-here"},
        {"userAgent": "name/ (platform)"},
        {"userAgent": "name/abc (platform)"},
    ],
)
def test_parse_malformed_is_unknown_never_raises(result: object) -> None:
    parsed = parse_server_info(result)
    assert parsed.version is None
    assert assess(parsed).verified is None


def test_assess_builtin_levels_and_outside() -> None:
    live = assess(info("codex_buddy/0.164.0-alpha.9 (x)"))
    assert (live.verified, live.level) == (True, "live")
    assert assess(info("codex_buddy/0.164.7 (x)")).verified is True
    regression = assess(info("codex_buddy/0.177.1 (x)"))
    assert (regression.verified, regression.level) == (True, "regression")
    # The regression entry is a patch prefix, not the whole minor line.
    assert assess(info("codex_buddy/0.177.2 (x)")).verified is False
    assert assess(info("codex_buddy/0.180.0 (x)")).verified is False


def test_assess_operator_specs_extend_builtin() -> None:
    extended = assess(info("codex_buddy/0.180.3 (x)"), ("0.180",))
    assert (extended.verified, extended.level) == (True, "operator")
    # Built-in entries still apply alongside operator specs.
    assert assess(info("codex_buddy/0.164.0 (x)"), ("0.180",)).level == "live"


def test_validate_version_specs() -> None:
    assert validate_version_specs(["0.180", "1.2.3"]) == ("0.180", "1.2.3")
    for bad in (["0"], ["0.180.x"], ["v0.180"], [180], ["0.180", "0.180"], "0.180"):
        with pytest.raises(ValueError):
            validate_version_specs(bad)


def test_state_warns_once_per_distinct_version() -> None:
    state = CodexVersionState()
    assert state.snapshot() is None
    _, warn = state.observe(info("codex_buddy/0.180.0 (x)"))
    assert warn is True
    _, warn = state.observe(info("codex_buddy/0.180.0 (x)"))
    assert warn is False
    _, warn = state.observe(info("garbage"))
    assert warn is True
    assessment, warn = state.observe(info("codex_buddy/0.164.0 (x)"))
    assert warn is False
    assert state.snapshot() == {
        "version": "0.164.0",
        "platform_os": "linux",
        "verified": True,
        "level": "live",
    }
    assert assessment.verified is True


def make_cfg(**overrides: object) -> Config:
    values = {
        "database": ":memory:",
        "hook_token": "h" * 32,
        "read_token": "r" * 32,
        "origins": (),
    }
    values.update(overrides)
    return Config(**values).validated()


def test_config_rejects_invalid_verified_versions() -> None:
    with pytest.raises(ConfigurationError):
        make_cfg(codex_verified_versions=("not-a-version",))


def test_config_env_override_extends_verified_versions(monkeypatch, tmp_path) -> None:
    path = tmp_path / "buddy.toml"
    path.write_text(
        '[server]\nhook_token = "' + "h" * 32 + '"\nread_token = "' + "r" * 32 + '"\n'
        'codex_verified_versions = ["0.180"]\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("BUDDY_CONFIG", str(path))
    assert Config.load().codex_verified_versions == ("0.180",)
    monkeypatch.setenv("BUDDY_CODEX_VERIFIED_VERSIONS", "0.181,0.182.1")
    assert Config.load().codex_verified_versions == ("0.181", "0.182.1")


@pytest.mark.asyncio
async def test_health_exposes_codex_verdict() -> None:
    cfg = make_cfg()
    controller = BuddyController(cfg)
    assert (await controller.health(None))["codex"] is None
    cfg.codex_version_state.observe(info("codex_buddy/0.180.0 (x)"))
    health = await controller.health(None)
    assert health["codex"]["version"] == "0.180.0"
    assert health["codex"]["verified"] is False


def test_version_state_shared_across_replace_copies() -> None:
    # Supervision binds execution_root with replace(); observations made
    # through that copy must reach the health payload on the original.
    cfg = make_cfg()
    bound = replace(cfg, execution_root="/tmp/ws")
    bound.codex_version_state.observe(info("codex_buddy/0.164.0-alpha.9 (x)"))
    snapshot = cfg.codex_version_state.snapshot()
    assert snapshot is not None
    assert snapshot["version"] == "0.164.0-alpha.9"
    assert snapshot["verified"] is True
