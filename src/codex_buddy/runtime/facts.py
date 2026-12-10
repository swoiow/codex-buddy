"""MCP fact retrieval with explicit deployment-owned provider allowlist.

Provider tools must be read-only by server policy and credential scope. No
external result automatically accepts a task or changes a workflow.
"""

import asyncio
import hashlib
import os
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx2
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult

from codex_buddy.clock import utcnow
from codex_buddy.domain.errors import InputError
from codex_buddy.runtime.errors import FactRejected, FactResultError, FactTransportError
from codex_buddy.wire import construct_record, encode
from mcp import Client, MCPError


@dataclass(frozen=True, slots=True, kw_only=True)
class FactProvider:
    """Deployment-authorized MCP endpoint, single tool and credential source."""

    url: str
    tool: str
    token_env: str | None = None

    def __post_init__(self) -> None:
        """Establish endpoint and credential authority once at configuration ingress."""
        if type(self.url) is not str:
            raise ValueError("Fact provider URL must be text")
        parsed = urlsplit(self.url)
        loopback = parsed.hostname in ("localhost", "127.0.0.1", "::1")
        if (
            not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.fragment
            or parsed.query
            or (parsed.scheme != "https" and not (parsed.scheme == "http" and loopback))
        ):
            raise ValueError("Fact provider must use HTTPS or loopback")
        if type(self.tool) is not str or not 0 < len(self.tool) <= 128:
            raise ValueError("Configure exactly one allowed fact tool")
        if self.token_env is not None and (
            type(self.token_env) is not str or not self.token_env.isidentifier()
        ):
            raise ValueError("Invalid token environment key")
        if not loopback and not self.token_env:
            raise ValueError("Remote fact provider requires explicit read credential")


@dataclass(frozen=True, slots=True, kw_only=True)
class FactEvidence:
    """Bounded externally retrieved data and its independently computed digest."""

    provider: str
    tool: str
    retrieved_at: str
    sha256: str
    data: object


def prepare_providers(
    settings: tuple[tuple[str, object], ...],
) -> dict[str, FactProvider]:
    """Return authorized immutable provider declarations keyed by deployment identity."""
    providers: dict[str, FactProvider] = {}
    for name, spec in settings:
        if type(name) is not str or not 0 < len(name) <= 80 or name in providers:
            raise ValueError("Invalid fact provider identity")
        providers[name] = construct_record(FactProvider, spec)
    return providers


def normalize(name: str, tool: str, result: CallToolResult) -> FactEvidence:
    """Normalize bounded provider data and compute its evidence digest."""
    if result.is_error:
        raise FactRejected("Fact provider returned an error")
    body = result.structured_content
    if body is None:
        body = {"text": [b.text for b in result.content if b.type == "text"]}
    text = encode(body)
    raw = text.encode("utf-8")
    if len(raw) > 64000:
        raise FactResultError("Fact result exceeds 64 KB; narrow the query")
    return FactEvidence(
        provider=name,
        tool=tool,
        retrieved_at=utcnow(),
        sha256=hashlib.sha256(raw).hexdigest(),
        data=body,
    )


async def retrieve(name: str, provider: FactProvider, arguments: dict[str, object]) -> FactEvidence:
    """Read one allowlisted MCP tool with bounded arguments and time."""
    if len(encode(arguments).encode()) > 16000:
        raise InputError("Invalid fact arguments")
    token = os.getenv(provider.token_env) if provider.token_env else None
    if provider.token_env and not token:
        raise FactTransportError("Configured provider credential unavailable")
    headers = {"Authorization": "Bearer " + token} if token else {}
    try:
        async with asyncio.timeout(15):
            async with httpx2.AsyncClient(
                headers=headers, timeout=httpx2.Timeout(5.0, read=10.0), trust_env=False
            ) as http:
                transport = streamable_http_client(
                    provider.url, http_client=http, max_sse_event_size=128000
                )
                async with Client(transport) as client:
                    result = await client.call_tool(provider.tool, arguments)
    except (MCPError, httpx2.HTTPError, TimeoutError, OSError) as exc:
        raise FactTransportError("Fact provider request failed") from exc
    return normalize(name, provider.tool, result)
