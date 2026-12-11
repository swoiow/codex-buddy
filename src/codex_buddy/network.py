"""Local network defaults and exact browser-origin admission."""

import os
from dataclasses import dataclass
from typing import Self

from cells.cli import Argument, ArgumentSpec

from codex_buddy.domain.stop import validate_stop_wait


STOP_WAIT = ArgumentSpec(
    "stop_wait_seconds", int, Argument(env="BUDDY_STOP_WAIT_SECONDS", validate=validate_stop_wait)
)

DEFAULT_API_PORT = 32102
DEFAULT_WEB_PORT = 32103


def validate_tcp_port(port: int) -> None:
    """Reject integer ports outside the TCP endpoint range."""
    if not 1 <= port <= 65535:
        raise ValueError("TCP port must be from 1 to 65535")


@dataclass(frozen=True, slots=True)
class LocalPorts:
    """Distinct loopback API and browser development endpoints."""

    api: int
    web: int

    def __post_init__(self) -> None:
        """Prevent the two services from binding the same endpoint."""
        if self.api == self.web:
            raise ValueError("BUDDY_API_PORT and BUDDY_WEB_PORT must be distinct")

    @classmethod
    def load(cls) -> Self:
        """Resolve typed environment settings with Cells-cli converters."""
        return cls(
            api=_api_port(),
            web=WEB_PORT.convert(os.getenv("BUDDY_WEB_PORT", str(DEFAULT_WEB_PORT))),
        )


API_PORT = ArgumentSpec("api_port", int, Argument(env="BUDDY_API_PORT", validate=validate_tcp_port))
WEB_PORT = ArgumentSpec("web_port", int, Argument(env="BUDDY_WEB_PORT", validate=validate_tcp_port))


def default_origins(web_port: int) -> tuple[str, str]:
    """Allow only the two explicit local browser names at the configured port."""
    return (f"http://127.0.0.1:{web_port}", f"http://localhost:{web_port}")


def _api_port() -> int:
    """Parse the shared local API port from the environment, once per call."""
    return API_PORT.convert(os.getenv("BUDDY_API_PORT", str(DEFAULT_API_PORT)))


def hook_base_url() -> str:
    """Use an explicit hook destination or the shared local API port."""
    override = os.getenv("BUDDY_URL")
    if override is not None:
        return override
    return f"http://127.0.0.1:{_api_port()}"


def origin_allowed(headers, allowed):
    """Reject missing, duplicate or nonallowlisted WebSocket origins."""
    origins = [value.decode("latin1") for key, value in headers if key.lower() == b"origin"]
    return len(origins) == 1 and origins[0] in allowed
