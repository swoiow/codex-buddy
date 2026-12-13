"""TOML-held secrets warn once at startup, by key name only."""

import logging

import pytest

from codex_buddy.config import Config


SECRET_ENV = (
    "BUDDY_HOOK_TOKEN",
    "BUDDY_READ_TOKEN",
    "BUDDY_OPERATOR_TOKEN",
    "BUDDY_SLACK_BOT_TOKEN",
    "BUDDY_SLACK_APP_TOKEN",
)
OTHER_ENV = (
    "BUDDY_API_PORT",
    "BUDDY_WEB_PORT",
    "BUDDY_ORIGINS",
    "BUDDY_MODEL_PROVIDERS",
    "BUDDY_ENABLE_WRITE",
    "BUDDY_ENABLE_APPROVALS",
    "BUDDY_APP_SERVER_URL",
    "BUDDY_THREAD_ID",
    "BUDDY_DYNAMIC_WORKSPACE",
    "BUDDY_STOP_WAIT_SECONDS",
    "BUDDY_DRAIN_OUTBOX",
    "BUDDY_PUSH_KEY_FILE",
    "BUDDY_PUSH_SUBJECT",
)

TOML = """
[server]
hook_token = "{hook}"
read_token = "{read}"
operator_token = "{operator}"
enable_write = true

[slack]
enabled = true
node_name = "test-node"
channel_id = "C0123456789"
allowed_users = ["U0123456789"]
bot_token = "{bot}"
app_token = "{app}"
"""


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in (*SECRET_ENV, *OTHER_ENV):
        monkeypatch.delenv(key, raising=False)


def load(tmp_path, monkeypatch, **values):
    defaults = {
        "hook": "h" * 32,
        "read": "r" * 32,
        "operator": "o" * 32,
        "bot": "xoxb-toml-bot-token",
        "app": "xapp-toml-app-token",
    }
    defaults.update(values)
    path = tmp_path / "buddy.toml"
    path.write_text(TOML.format(**defaults), encoding="utf-8")
    monkeypatch.setenv("BUDDY_CONFIG", str(path))
    return Config.load()


def warnings(caplog):
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING and "config.secrets_from_toml" in record.getMessage()
    ]


def test_toml_secrets_warn_once_naming_keys_not_values(tmp_path, monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger="codex_buddy.config"):
        load(tmp_path, monkeypatch)
    messages = warnings(caplog)
    assert len(messages) == 1
    message = messages[0]
    assert "keys=hook_token,read_token,operator_token,slack.bot_token,slack.app_token" in message
    assert "environment variables are preferred for deployment" in message
    for value in ("h" * 32, "r" * 32, "o" * 32, "xoxb-toml-bot-token", "xapp-toml-app-token"):
        assert value not in message


def test_env_secrets_do_not_warn(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("BUDDY_HOOK_TOKEN", "H" * 32)
    monkeypatch.setenv("BUDDY_READ_TOKEN", "R" * 32)
    monkeypatch.setenv("BUDDY_OPERATOR_TOKEN", "O" * 32)
    monkeypatch.setenv("BUDDY_SLACK_BOT_TOKEN", "xoxb-env-bot-token")
    monkeypatch.setenv("BUDDY_SLACK_APP_TOKEN", "xapp-env-app-token")
    with caplog.at_level(logging.WARNING, logger="codex_buddy.config"):
        cfg = load(tmp_path, monkeypatch)
    assert warnings(caplog) == []
    assert cfg.hook_token == "H" * 32
    assert cfg.slack.bot_token == "xoxb-env-bot-token"


def test_mixed_sources_name_only_toml_keys(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("BUDDY_READ_TOKEN", "R" * 32)
    monkeypatch.setenv("BUDDY_OPERATOR_TOKEN", "O" * 32)
    monkeypatch.setenv("BUDDY_SLACK_APP_TOKEN", "xapp-env-app-token")
    with caplog.at_level(logging.WARNING, logger="codex_buddy.config"):
        load(tmp_path, monkeypatch)
    messages = warnings(caplog)
    assert len(messages) == 1
    assert "keys=hook_token,slack.bot_token " in messages[0] + " "
    assert "read_token" not in messages[0]
    assert "operator_token" not in messages[0]
    assert "slack.app_token" not in messages[0]


def test_disabled_slack_tokens_do_not_warn(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("BUDDY_HOOK_TOKEN", "H" * 32)
    monkeypatch.setenv("BUDDY_READ_TOKEN", "R" * 32)
    monkeypatch.setenv("BUDDY_OPERATOR_TOKEN", "O" * 32)
    path = tmp_path / "buddy.toml"
    path.write_text(
        "[server]\nenable_write = true\n\n[slack]\nenabled = false\n"
        'bot_token = "xoxb-toml-bot-token"\napp_token = "xapp-toml-app-token"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("BUDDY_CONFIG", str(path))
    with caplog.at_level(logging.WARNING, logger="codex_buddy.config"):
        Config.load()
    assert warnings(caplog) == []
