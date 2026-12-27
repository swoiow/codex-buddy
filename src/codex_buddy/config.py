"""Environment overrides explicit TOML overrides defaults."""

import logging
import os
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Self
from urllib.parse import urlsplit

from cells.cli import get_env, parse_bool

from codex_buddy.domain.errors import BuddyError, ErrorSemantics, FailureKind, RecoveryPolicy
from codex_buddy.domain.models import validate_providers
from codex_buddy.domain.roles import load_role_prompts
from codex_buddy.domain.slack import SlackConfig, SlackError, decode_slack_config
from codex_buddy.domain.stop import validate_stop_wait
from codex_buddy.domain.workspaces import (
    WorkspaceCatalog,
    WorkspaceSpec,
    build_workspace_catalog,
    decode_workspace_specs,
)
from codex_buddy.network import STOP_WAIT, LocalPorts, default_origins
from codex_buddy.runtime.version_lock import CodexVersionState, validate_version_specs


log = logging.getLogger(__name__)


class ConfigurationError(BuddyError):
    """Configured deployment precondition is not satisfied at startup.

    A composition-root failure, not a domain rejection: it parents directly
    on BuddyError (no DomainError/ValueError), so malformed-input catches do
    not swallow a broken deployment. Semantics are unchanged from its former
    domain home: precondition, 503, not exposable, operator action.
    """

    semantics = ErrorSemantics(FailureKind.PRECONDITION, 503, False, RecoveryPolicy.OPERATOR_ACTION)


@dataclass(frozen=True, slots=True, kw_only=True)
class Config:
    """Represent the immutable server and execution configuration."""

    database: str
    hook_token: str
    read_token: str
    origins: tuple[str, ...]
    capture_text: bool = False
    enable_write: bool = False
    operator_token: str = ""
    app_server_url: str = ""
    thread_id: str = ""
    schedules: tuple[Mapping[str, object], ...] = ()
    role_threads: tuple[tuple[str, str], ...] = ()
    fact_providers: tuple[tuple[str, object], ...] = ()
    enable_approvals: bool = False
    approval_timeout: int = 120
    request_timeout: int = 15
    dynamic_workspace: str = ""
    workspaces: tuple[WorkspaceSpec, ...] = ()
    model_providers: tuple[str, ...] = ()
    role_prompts: Mapping[str, str] = field(default_factory=load_role_prompts)
    workspace_catalog: WorkspaceCatalog = field(init=False, repr=False)
    # @AI/HUMAN: internal execution binding, not a loadable setting.
    # Supervision injects the authorized workspace per thread with
    # replace(); Config.load never reads this from TOML or the environment.
    execution_root: str = ""
    stop_wait_seconds: int = 0
    # Terminal ledger rows older than this many days are pruned; 0 keeps
    # everything. Open, verifying and uncertain rows are never pruned.
    retention_days: int = 90
    # Codex home holding sessions/ rollouts; empty resolves CODEX_HOME
    # then ~/.codex. Only rollout pruning reads it (ADR-0007).
    codex_home: str = ""
    # Operator-declared verified Codex version prefixes, extending the
    # built-in lock set (ADR-0009) after a local e2e pass.
    codex_verified_versions: tuple[str, ...] = ()
    # @AI/HUMAN: internal observed state, not a loadable setting (load()
    # never sets it). Every App Server connection records its initialize
    # version here; the health payload reads it. Must stay init=True:
    # supervision binds execution_root via replace(), and an init=False
    # field would be rebuilt fresh on the copy, so dispatch-path
    # observations would never reach the health payload.
    codex_version_state: CodexVersionState = field(repr=False, default_factory=CodexVersionState)
    drain_outbox: bool = False
    push_key_file: str = ""
    push_subject: str = ""
    slack: SlackConfig = field(default_factory=SlackConfig)

    @property
    def runtime_root(self) -> str:
        """Return the bound runtime root, not a new deployment workspace declaration."""
        return self.execution_root or self.dynamic_workspace

    def __post_init__(self) -> None:
        """Build the immutable workspace authority once for this configuration."""
        object.__setattr__(
            self,
            "workspace_catalog",
            build_workspace_catalog(self.workspaces, self.dynamic_workspace),
        )

    @classmethod
    def load(cls) -> Self:
        """Load explicit TOML settings and apply environment overrides."""
        path = get_env("BUDDY_CONFIG")
        doc = {}
        if path:
            with open(path, "rb") as f:
                doc = tomllib.load(f)
        settings = doc.get("server", {})
        ports = LocalPorts.load()

        def setting(key, default):
            return os.getenv("BUDDY_" + key.upper(), settings.get(key, default))

        def flag(key):
            return str(setting(key, "false")).lower() in ("true", "1")

        declared = settings.get("model_providers", [])
        if not isinstance(declared, list):
            raise ConfigurationError("model_providers must be an array of provider IDs")
        try:
            slack = decode_slack_config(
                doc.get("slack"),
                bot_token_env=os.getenv("BUDDY_SLACK_BOT_TOKEN"),
                app_token_env=os.getenv("BUDDY_SLACK_APP_TOKEN"),
            )
        except SlackError as exc:
            raise ConfigurationError(str(exc)) from exc
        override = os.getenv("BUDDY_MODEL_PROVIDERS")
        providers = declared if override is None else (override.split(",") if override else [])
        declared_versions = settings.get("codex_verified_versions", [])
        if not isinstance(declared_versions, list):
            raise ConfigurationError("codex_verified_versions must be an array of version prefixes")
        versions_override = os.getenv("BUDDY_CODEX_VERIFIED_VERSIONS")
        verified_versions = (
            declared_versions
            if versions_override is None
            else (versions_override.split(",") if versions_override else [])
        )
        cfg = cls(
            database=str(setting("database", "data/buddy.sqlite3")),
            hook_token=str(setting("hook_token", "")),
            read_token=str(setting("read_token", "")),
            origins=tuple(
                x.strip()
                for x in str(setting("origins", ",".join(default_origins(ports.web)))).split(",")
            ),
            capture_text=flag("capture_text"),
            enable_write=flag("enable_write"),
            operator_token=str(setting("operator_token", "")),
            app_server_url=str(setting("app_server_url", "")),
            thread_id=str(setting("thread_id", "")),
            schedules=tuple(doc.get("schedules", [])),
            role_threads=tuple(doc.get("role_threads", {}).items()),
            fact_providers=tuple(doc.get("facts", {}).items()),
            enable_approvals=flag("enable_approvals"),
            approval_timeout=int(setting("approval_timeout", 120)),
            request_timeout=int(setting("request_timeout", 15)),
            dynamic_workspace=str(setting("dynamic_workspace", "")),
            workspaces=decode_workspace_specs(doc.get("workspaces", {})),
            model_providers=tuple(providers),
            role_prompts=load_role_prompts(doc.get("roles")),
            stop_wait_seconds=STOP_WAIT.convert(setting("stop_wait_seconds", 0)),
            retention_days=int(setting("retention_days", 90)),
            codex_home=str(setting("codex_home", "")),
            codex_verified_versions=tuple(verified_versions),
            drain_outbox=parse_bool(setting("drain_outbox", False)),
            push_key_file=str(setting("push_key_file", "")),
            push_subject=str(setting("push_subject", "")),
            slack=slack,
        ).validated()
        if cfg.app_server_url and urlsplit(cfg.app_server_url).port in (ports.api, ports.web):
            raise ConfigurationError(
                "App Server port conflicts with the Buddy API or frontend port"
            )
        # @AI/HUMAN: TOML-held secrets are a development convenience, not a
        # deployment posture. Warn once at startup, naming keys only, so the
        # convenience stays visible in logs without ever logging a value.
        toml_secrets = [
            key
            for key in ("hook_token", "read_token", "operator_token")
            if os.getenv("BUDDY_" + key.upper()) is None and settings.get(key)
        ]
        slack_raw = doc.get("slack")
        if cfg.slack.enabled and isinstance(slack_raw, dict):
            toml_secrets.extend(
                f"slack.{key}"
                for key, env in (
                    ("bot_token", "BUDDY_SLACK_BOT_TOKEN"),
                    ("app_token", "BUDDY_SLACK_APP_TOKEN"),
                )
                if os.getenv(env) is None and slack_raw.get(key)
            )
        if toml_secrets:
            log.warning(
                "config.secrets_from_toml keys=%s detail=%s",
                ",".join(toml_secrets),
                "secrets loaded from the config file; "
                "environment variables are preferred for deployment",
            )
        return cfg

    @property
    def managed_threads(self) -> tuple[str, ...]:
        """Return the unique thread IDs owned by this control plane."""
        return tuple(
            dict.fromkeys(t for t in (self.thread_id, *(v for _, v in self.role_threads)) if t)
        )

    def validated(self) -> Self:
        """Validate authentication and thread ownership before startup."""
        if (
            min(len(self.hook_token), len(self.read_token)) < 32
            or self.hook_token == self.read_token
        ):
            raise ConfigurationError(
                "Configure distinct hook/read tokens of at least 32 characters"
            )
        if self.enable_write and (
            len(self.operator_token) < 32
            or self.operator_token in (self.hook_token, self.read_token)
        ):
            raise ConfigurationError("Write mode needs a distinct operator token")
        if self.enable_approvals and not (self.enable_write and self.app_server_url):
            raise ConfigurationError("Manual approvals require App Server write mode")
        if not 5 <= self.approval_timeout <= 600 or not 1 <= self.request_timeout <= 120:
            raise ConfigurationError("Invalid RPC or approval timeout")
        if type(self.stop_wait_seconds) is not int:
            raise ConfigurationError("Stop wait must be an integer")
        validate_stop_wait(self.stop_wait_seconds)
        if self.stop_wait_seconds and not self.enable_write:
            raise ConfigurationError("Interactive Stop requires write mode")
        if type(self.retention_days) is not int or not (
            self.retention_days == 0 or 7 <= self.retention_days <= 3650
        ):
            raise ConfigurationError("Retention days must be 0 (keep all) or 7-3650")
        if bool(self.push_key_file) != bool(self.push_subject):
            raise ConfigurationError("Configure both Web Push key file and subject")
        if self.push_key_file and (
            not self.enable_write
            or not self.push_subject.startswith("mailto:")
            or "@" not in self.push_subject
        ):
            raise ConfigurationError("Web Push requires write mode and a mailto subject")
        try:
            self.slack.validate_enabled()
        except SlackError as exc:
            raise ConfigurationError(str(exc)) from exc
        if self.slack.enabled and not self.enable_write:
            # Button decisions are operator authority; a read-only
            # deployment must not grow a second write surface via Slack.
            raise ConfigurationError("Slack decisions require write mode")
        validate_providers(self.model_providers)
        try:
            validate_version_specs(self.codex_verified_versions)
        except ValueError as exc:
            raise ConfigurationError(str(exc)) from exc
        catalog = self.workspace_catalog
        if catalog and (not self.enable_write or not self.app_server_url):
            raise ConfigurationError("Dynamic teams need explicit local workspaces and write mode")
        if self.thread_id and not self.app_server_url:
            raise ConfigurationError("Dedicated thread requires App Server URL")
        if self.app_server_url and not (self.thread_id or catalog):
            raise ConfigurationError("Configure a dedicated thread or an authorized workspace")
        if self.app_server_url:
            url = urlsplit(self.app_server_url)
            if (
                url.scheme != "ws"
                or url.hostname not in ("127.0.0.1", "::1", "localhost")
                or url.username
                or url.password
            ):
                raise ConfigurationError("App Server must be a local WS endpoint")
        if self.role_threads:
            if not self.app_server_url:
                raise ConfigurationError("Role threads require App Server")
            keys = [k for k, v in self.role_threads]
            values = [v for k, v in self.role_threads]
            if (
                len(keys) != len(set(keys))
                or any(k not in self.role_prompts for k in keys)
                or any(not isinstance(v, str) or not 0 < len(v) <= 256 for v in values)
                or len(values) != len(set(values))
            ):
                raise ConfigurationError("Configure distinct, valid role threads")
        return self
