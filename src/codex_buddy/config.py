"""Environment overrides explicit TOML overrides defaults."""

import os
import tomllib
from dataclasses import dataclass
from urllib.parse import urlsplit

from .jobs import ROLES
from .models import validate_providers
from .network import default_origins, local_ports
from .workspaces import workspace_catalog


@dataclass(frozen=True)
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
    schedules: tuple = ()
    role_threads: tuple[tuple[str, str], ...] = ()
    fact_providers: tuple = ()
    enable_approvals: bool = False
    approval_timeout: int = 120
    request_timeout: int = 15
    dynamic_workspace: str = ""
    workspaces: tuple = ()
    model_providers: tuple = ()

    @classmethod
    def load(cls):
        """Load explicit TOML settings and apply environment overrides."""
        path = os.getenv("BUDDY_CONFIG")
        doc = {}
        if path:
            with open(path, "rb") as f:
                doc = tomllib.load(f)
        settings = doc.get("server", {})
        api_port, web_port = local_ports()

        def setting(key, default):
            return os.getenv("BUDDY_" + key.upper(), settings.get(key, default))

        def flag(key):
            return str(setting(key, "false")).lower() in ("true", "1")

        declared = settings.get("model_providers", [])
        if not isinstance(declared, list):
            raise ValueError("model_providers must be an array of provider IDs")
        override = os.getenv("BUDDY_MODEL_PROVIDERS")
        providers = declared if override is None else (override.split(",") if override else [])
        cfg = cls(
            str(setting("database", "data/buddy.sqlite3")),
            str(setting("hook_token", "")),
            str(setting("read_token", "")),
            tuple(
                x.strip()
                for x in str(setting("origins", ",".join(default_origins(web_port)))).split(",")
            ),
            flag("capture_text"),
            flag("enable_write"),
            str(setting("operator_token", "")),
            str(setting("app_server_url", "")),
            str(setting("thread_id", "")),
            tuple(doc.get("schedules", [])),
            tuple(doc.get("role_threads", {}).items()),
            tuple(doc.get("facts", {}).items()),
            flag("enable_approvals"),
            int(setting("approval_timeout", 120)),
            int(setting("request_timeout", 15)),
            str(setting("dynamic_workspace", "")),
            tuple(doc.get("workspaces", {}).items()),
            tuple(providers),
        ).validated()
        if cfg.app_server_url and urlsplit(cfg.app_server_url).port in (api_port, web_port):
            raise ValueError("App Server port conflicts with the Buddy API or frontend port")
        return cfg

    @property
    def managed_threads(self):
        """Return the unique thread IDs owned by this control plane."""
        return tuple(
            dict.fromkeys(t for t in (self.thread_id, *(v for _, v in self.role_threads)) if t)
        )

    def validated(self):
        """Validate authentication and thread ownership before startup."""
        if (
            min(len(self.hook_token), len(self.read_token)) < 32
            or self.hook_token == self.read_token
        ):
            raise ValueError("Configure distinct hook/read tokens of at least 32 characters")
        if self.enable_write and (
            len(self.operator_token) < 32
            or self.operator_token in (self.hook_token, self.read_token)
        ):
            raise ValueError("Write mode needs a distinct operator token")
        if self.enable_approvals and not (self.enable_write and self.app_server_url):
            raise ValueError("Manual approvals require App Server write mode")
        if not 5 <= self.approval_timeout <= 600 or not 1 <= self.request_timeout <= 120:
            raise ValueError("Invalid RPC or approval timeout")
        validate_providers(self.model_providers)
        catalog = workspace_catalog(self)
        if catalog and (not self.enable_write or not self.app_server_url):
            raise ValueError("Dynamic teams need explicit local workspaces and write mode")
        if self.thread_id and not self.app_server_url:
            raise ValueError("Dedicated thread requires App Server URL")
        if self.app_server_url and not (self.thread_id or catalog):
            raise ValueError("Configure a dedicated thread or an authorized workspace")
        if self.app_server_url:
            url = urlsplit(self.app_server_url)
            if (
                url.scheme != "ws"
                or url.hostname not in ("127.0.0.1", "::1", "localhost")
                or url.username
                or url.password
            ):
                raise ValueError("App Server must be a local WS endpoint")
        if self.role_threads:
            if not self.app_server_url:
                raise ValueError("Role threads require App Server")
            keys = [k for k, v in self.role_threads]
            values = [v for k, v in self.role_threads]
            if (
                len(keys) != len(set(keys))
                or any(k not in ROLES for k in keys)
                or any(not isinstance(v, str) or not 0 < len(v) <= 256 for v in values)
                or len(values) != len(set(values))
            ):
                raise ValueError("Configure distinct, valid role threads")
        return self
