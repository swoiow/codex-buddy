"""Environment overrides explicit TOML overrides defaults."""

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
from codex_buddy.domain.stop import validate_stop_wait
from codex_buddy.domain.workspaces import (
    WorkspaceCatalog,
    WorkspaceSpec,
    build_workspace_catalog,
    decode_workspace_specs,
)
from codex_buddy.network import STOP_WAIT, LocalPorts, default_origins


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
    drain_outbox: bool = False
    push_key_file: str = ""
    push_subject: str = ""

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
        override = os.getenv("BUDDY_MODEL_PROVIDERS")
        providers = declared if override is None else (override.split(",") if override else [])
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
            drain_outbox=parse_bool(setting("drain_outbox", False)),
            push_key_file=str(setting("push_key_file", "")),
            push_subject=str(setting("push_subject", "")),
        ).validated()
        if cfg.app_server_url and urlsplit(cfg.app_server_url).port in (ports.api, ports.web):
            raise ConfigurationError(
                "App Server port conflicts with the Buddy API or frontend port"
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
        if bool(self.push_key_file) != bool(self.push_subject):
            raise ConfigurationError("Configure both Web Push key file and subject")
        if self.push_key_file and (
            not self.enable_write
            or not self.push_subject.startswith("mailto:")
            or "@" not in self.push_subject
        ):
            raise ConfigurationError("Web Push requires write mode and a mailto subject")
        validate_providers(self.model_providers)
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
