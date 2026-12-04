import pytest

from codex_buddy.config import Config
from codex_buddy.network import hook_base_url, local_ports, origin_allowed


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


def test_default_and_custom_ports(monkeypatch):
    assert local_ports() == (32009, 32010)
    assert hook_base_url() == "http://127.0.0.1:32009"
    assert Config.load().origins == ("http://127.0.0.1:32010", "http://localhost:32010")
    monkeypatch.setenv("BUDDY_API_PORT", "32109")
    monkeypatch.setenv("BUDDY_WEB_PORT", "32110")
    assert local_ports() == (32109, 32110)
    assert hook_base_url() == "http://127.0.0.1:32109"
    assert Config.load().origins == ("http://127.0.0.1:32110", "http://localhost:32110")
    monkeypatch.setenv("BUDDY_URL", "https://buddy.example")
    assert hook_base_url() == "https://buddy.example"


def test_port_conflicts_and_invalid_values(monkeypatch):
    monkeypatch.setenv("BUDDY_WEB_PORT", "32009")
    with pytest.raises(ValueError, match="distinct"):
        local_ports()
    monkeypatch.setenv("BUDDY_WEB_PORT", "65536")
    with pytest.raises(ValueError, match="TCP port"):
        local_ports()
    monkeypatch.setenv("BUDDY_WEB_PORT", "32010")
    monkeypatch.setenv("BUDDY_APP_SERVER_URL", "ws://127.0.0.1:32009")
    monkeypatch.setenv("BUDDY_THREAD_ID", "dedicated")
    with pytest.raises(ValueError, match="conflicts"):
        Config.load()


def test_origin_admission_and_explicit_override(monkeypatch):
    origins = Config.load().origins
    assert origin_allowed([(b"origin", b"http://127.0.0.1:32010")], origins)
    assert origin_allowed([(b"Origin", b"http://localhost:32010")], origins)
    assert not origin_allowed([(b"origin", b"http://localhost:5173")], origins)
    assert not origin_allowed([], origins)
    assert not origin_allowed([(b"origin", b"http://localhost:32010")] * 2, origins)
    assert not origin_allowed([(b"origin", b"https://foreign.example")], origins)
    monkeypatch.setenv("BUDDY_ORIGINS", "https://buddy.example")
    assert Config.load().origins == ("https://buddy.example",)
