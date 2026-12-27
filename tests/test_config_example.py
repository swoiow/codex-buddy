"""The example config is a contract: complete, current and default-accurate."""

import ast
import re
import tomllib
from dataclasses import MISSING, fields
from pathlib import Path

from codex_buddy import config as config_module
from codex_buddy.config import Config
from codex_buddy.domain.roles import DEFAULT_ROLE_PROMPTS


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "config.example.toml"
CONFIG_DOC = ROOT / "docs" / "configuration.md"

# Every Config field must be consciously classified below. A new field fails
# the classification test until it is declared loadable, table-backed or
# internal; a new load() setting fails the documentation test until the
# example mentions it.
INTERNAL_FIELDS = {"execution_root", "workspace_catalog", "codex_version_state"}
TABLE_FIELDS = {
    "schedules": "schedules",
    "role_threads": "role_threads",
    "fact_providers": "facts",
    "workspaces": "workspaces",
    "role_prompts": "roles",
    "slack": "slack",
}
# Fixed nested schemas. role_threads/roles keys are role names instead and
# are checked against the packaged role set.
NESTED_KEYS = {
    "workspaces": {"label", "path"},
    "schedules": {"id", "cron", "timezone", "role", "prompt"},
    "facts": {"url", "tool", "token_env"},
    "slack": {"enabled", "node_name", "channel_id", "allowed_users", "bot_token", "app_token"},
}
ROLE_TABLES = {"role_threads", "roles"}

TABLE_HEADER = re.compile(r"^\s*#?\s*\[{1,2}([a-z][a-z0-9_.-]*)\]{1,2}\s*$")
ASSIGNMENT = re.compile(r"^\s*#?\s*([a-z][a-z0-9_]*)\s*=")
ENV_NAME = re.compile(r"\bBUDDY_([A-Z][A-Z0-9_]*)\b")


def load_contract() -> tuple[set[str], set[str], set[str], dict[str, object]]:
    """Extract server settings, tables, constructor fields and literal defaults.

    The contract is read from Config.load itself, so adding a setting or
    table there without updating the example (or the classification above)
    turns this suite red instead of drifting silently.
    """
    tree = ast.parse(Path(config_module.__file__).read_text(encoding="utf-8"))
    config_class = next(
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Config"
    )
    load = next(
        node
        for node in config_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "load"
    )
    settings: set[str] = set()
    tables: set[str] = set()
    constructor_fields: set[str] = set()
    defaults: dict[str, object] = {}
    for node in ast.walk(load):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id in {"setting", "flag"}:
            if node.args and isinstance(node.args[0], ast.Constant):
                key = node.args[0].value
                if isinstance(key, str):
                    settings.add(key)
                    if node.func.id == "flag":
                        defaults[key] = False
                    elif len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
                        defaults[key] = node.args[1].value
        elif (
            isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and isinstance(node.func.value, ast.Name)
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            if node.func.value.id == "settings":
                settings.add(node.args[0].value)
            elif node.func.value.id == "doc":
                tables.add(node.args[0].value)
        elif isinstance(node.func, ast.Name) and node.func.id == "cls":
            constructor_fields.update(keyword.arg for keyword in node.keywords if keyword.arg)
    return settings, tables, constructor_fields, defaults


def example_contract() -> tuple[set[str], set[str], set[str], dict[str, set[str]], dict]:
    """Extract documented settings/tables/nested keys and the active document."""
    text = EXAMPLE.read_text(encoding="utf-8")
    lines = text.splitlines()
    header = []
    for line in lines:
        if TABLE_HEADER.match(line):
            break
        header.append(line)
    # Tokens are documented as required environment names in the header
    # (and as commented dev-only TOML keys); map the header names back to
    # their setting names.
    required_env = {
        name.lower() for line in header for name in ENV_NAME.findall(line) if name != "CONFIG"
    }
    server_keys: set[str] = set()
    tables: set[str] = set()
    nested: dict[str, set[str]] = {}
    current_root: str | None = None
    for line in lines:
        header_match = TABLE_HEADER.match(line)
        if header_match:
            current_root = header_match.group(1).split(".")[0]
            tables.add(current_root)
            continue
        assignment = ASSIGNMENT.match(line)
        if assignment and current_root is not None:
            key = assignment.group(1)
            if current_root == "server":
                server_keys.add(key)
            else:
                nested.setdefault(current_root, set()).add(key)
    documented = server_keys | required_env
    return documented, server_keys, tables, nested, tomllib.loads(text)


def test_every_config_field_is_classified() -> None:
    settings, tables, constructor_fields, _ = load_contract()
    field_names = {item.name for item in fields(Config)}
    table_field_names = set(TABLE_FIELDS)
    assert not settings & table_field_names
    assert not settings & INTERNAL_FIELDS
    assert not table_field_names & INTERNAL_FIELDS
    assert field_names == settings | table_field_names | INTERNAL_FIELDS
    assert tables == {"server", *TABLE_FIELDS.values()}
    # Internal fields are derived/injected after load, never constructor
    # inputs from TOML or the environment.
    assert constructor_fields == field_names - INTERNAL_FIELDS


def test_example_documents_every_loadable_setting_and_table() -> None:
    settings, tables, _, _ = load_contract()
    documented, _, documented_tables, _, _ = example_contract()
    assert documented == settings
    assert documented_tables == tables


def test_example_has_no_zombie_keys() -> None:
    settings, tables, _, _ = load_contract()
    _, server_keys, documented_tables, nested, active = example_contract()
    assert server_keys <= settings
    assert documented_tables <= tables
    assert set(active) <= tables
    assert set(active.get("server", {})) <= settings
    assert set(nested) <= set(NESTED_KEYS) | ROLE_TABLES
    for root, keys in nested.items():
        allowed = NESTED_KEYS.get(root, set(DEFAULT_ROLE_PROMPTS))
        assert keys <= allowed, f"unknown {root} keys: {sorted(keys - allowed)}"


def test_example_active_scalars_match_defaults() -> None:
    _, _, _, load_defaults = load_contract()
    _, _, _, _, active = example_contract()
    expected = {item.name: item.default for item in fields(Config) if item.default is not MISSING}
    expected.update(load_defaults)
    for key, value in active["server"].items():
        if isinstance(value, (str, int, float, bool)) and key in expected:
            assert type(value) is type(expected[key]), key
            assert value == expected[key], key


def test_required_token_environment_is_declared_at_the_top() -> None:
    text = EXAMPLE.read_text(encoding="utf-8")
    header = text.split("[server]", 1)[0]
    for name in ("BUDDY_CONFIG", "BUDDY_HOOK_TOKEN", "BUDDY_READ_TOKEN", "BUDDY_OPERATOR_TOKEN"):
        assert name in header
    # Two-tier stance: deployment tokens come from the environment only;
    # a gitignored local TOML may hold them for development debugging.
    assert "Deployment: tokens come from the environment only" in header
    assert "gitignored local copy" in header
    assert "environment" in header and "override TOML" in header
    # Dev-only token keys are shown commented out, never active.
    assert '# hook_token = "..."' in text
    assert '# read_token = "..."' in text
    assert '# operator_token = "..."' in text


def test_configuration_doc_covers_every_loadable_setting() -> None:
    """A new loadable setting without a reference entry fails here."""
    settings, tables, _, _ = load_contract()
    doc = CONFIG_DOC.read_text(encoding="utf-8")
    for key in sorted(settings):
        assert f"`{key}`" in doc, f"configuration.md is missing [server] key {key}"
        assert f"BUDDY_{key.upper()}" in doc, f"configuration.md is missing env for {key}"
    for table in sorted(tables - {"server"}):
        assert f"[{table}" in doc, f"configuration.md is missing table {table}"
    for root, keys in NESTED_KEYS.items():
        for key in sorted(keys):
            assert f"`{key}`" in doc, f"configuration.md is missing {root} key {key}"
    for name in (
        "BUDDY_CONFIG",
        "BUDDY_API_PORT",
        "BUDDY_WEB_PORT",
        "BUDDY_WEB_ALLOWED_HOSTS",
        "BUDDY_SLACK_BOT_TOKEN",
        "BUDDY_SLACK_APP_TOKEN",
    ):
        assert name in doc, f"configuration.md is missing {name}"
