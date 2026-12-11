from urllib.parse import urlsplit

import pytest

from codex_buddy.config import Config, ConfigurationError
from codex_buddy.network import LocalPorts, hook_base_url, origin_allowed


@pytest.fixture(autouse=True)
def clean_network_env(monkeypatch):
    for key in (
        "BUDDY_CONFIG",
        "BUDDY_API_PORT",
        "BUDDY_WEB_PORT",
        "BUDDY_ORIGINS",
        "BUDDY_URL",
        "BUDDY_APP_SERVER_URL",
        "BUDDY_THREAD_ID",
        "BUDDY_ENABLE_WRITE",
        "BUDDY_ENABLE_APPROVALS",
        "BUDDY_DYNAMIC_WORKSPACE",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("BUDDY_HOOK_TOKEN", "h" * 32)
    monkeypatch.setenv("BUDDY_READ_TOKEN", "r" * 32)


@pytest.mark.parametrize("ports", [None, (32109, 32110)])
def test_hook_and_browser_use_distinct_configured_ports(monkeypatch, ports):
    if ports:
        monkeypatch.setenv("BUDDY_API_PORT", str(ports[0]))
        monkeypatch.setenv("BUDDY_WEB_PORT", str(ports[1]))
    resolved = LocalPorts.load()
    api, web = resolved.api, resolved.web
    assert api != web
    if ports:
        assert (api, web) == ports
    assert urlsplit(hook_base_url()).port == api
    origins = Config.load().origins
    for host in ("127.0.0.1", "localhost"):
        browser = f"http://{host}:{web}".encode()
        hook = f"http://{host}:{api}".encode()
        assert origin_allowed([(b"origin", browser)], origins)
        assert not origin_allowed([(b"origin", hook)], origins)
    remote = "https://buddy.example"
    monkeypatch.setenv("BUDDY_URL", remote)
    assert urlsplit(hook_base_url()).hostname == urlsplit(remote).hostname


def test_port_conflicts_and_invalid_values(monkeypatch):
    monkeypatch.setenv("BUDDY_WEB_PORT", "32102")
    with pytest.raises(ValueError):
        LocalPorts.load()
    monkeypatch.setenv("BUDDY_WEB_PORT", "65536")
    with pytest.raises(ValueError):
        LocalPorts.load()
    monkeypatch.setenv("BUDDY_WEB_PORT", "32103")
    monkeypatch.setenv("BUDDY_APP_SERVER_URL", "ws://127.0.0.1:32102")
    monkeypatch.setenv("BUDDY_THREAD_ID", "dedicated")
    with pytest.raises(ConfigurationError):
        Config.load()


def test_origin_admission_and_explicit_override(monkeypatch):
    origins = Config.load().origins
    assert origin_allowed([(b"origin", b"http://127.0.0.1:32103")], origins)
    assert origin_allowed([(b"Origin", b"http://localhost:32103")], origins)
    assert not origin_allowed([(b"origin", b"http://localhost:5173")], origins)
    assert not origin_allowed([], origins)
    assert not origin_allowed([(b"origin", b"http://localhost:32103")] * 2, origins)
    assert not origin_allowed([(b"origin", b"https://foreign.example")], origins)
    monkeypatch.setenv("BUDDY_ORIGINS", "https://buddy.example")
    origins = Config.load().origins
    assert origin_allowed([(b"origin", b"https://buddy.example")], origins)
    assert not origin_allowed([(b"origin", b"http://localhost:32103")], origins)
