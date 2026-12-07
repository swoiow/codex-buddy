"""Optional MCP fact retrieval with explicit deployment-owned provider allowlist.

Provider tools must be read-only by server policy and credential scope. No
external result automatically accepts a task or changes a workflow.
"""

import asyncio
import hashlib
import os
from urllib.parse import urlsplit


try:
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
except ImportError as exc:
    # Optional installation is resolved once; configured adapters fail explicitly.
    FACT_CLIENT_IMPORT_ERROR = exc
else:
    FACT_CLIENT_IMPORT_ERROR = None

from .jobs import utcnow
from .store import encode


def prepare_providers(settings):
    """Validate deployment-owned read-only MCP provider bindings."""
    providers = {}
    for name, spec in settings:
        if (
            not isinstance(name, str)
            or not 0 < len(name) <= 80
            or name in providers
            or not isinstance(spec, dict)
        ):
            raise ValueError("Invalid fact provider")
        url = spec["url"]
        tool = spec["tool"]
        token_env = spec.get("token_env")
        parsed = urlsplit(url)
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
        if not isinstance(tool, str) or not 0 < len(tool) <= 128:
            raise ValueError("Configure exactly one allowed fact tool")
        if token_env is not None and (
            not isinstance(token_env, str) or not token_env.isidentifier()
        ):
            raise ValueError("Invalid token environment key")
        if not loopback and not token_env:
            raise ValueError("Remote fact provider requires explicit read credential")
        providers[name] = {"url": url, "tool": tool, "token_env": token_env}
    return providers


def normalize(name, tool, result):
    """Normalize bounded provider data and compute its evidence digest."""
    if result.is_error:
        raise RuntimeError("Fact provider returned an error")
    body = result.structured_content
    if body is None:
        body = {"text": [b.text for b in result.content if b.type == "text"]}
    text = encode(body)
    raw = text.encode("utf-8")
    if len(raw) > 64000:
        raise ValueError("Fact result exceeds 64 KB; narrow the query")
    return {
        "provider": name,
        "tool": tool,
        "retrieved_at": utcnow(),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "data": body,
    }


async def retrieve(name, provider, arguments):
    """Read one allowlisted MCP tool with bounded arguments and time."""
    if not isinstance(arguments, dict) or len(encode(arguments).encode()) > 16000:
        raise ValueError("Invalid fact arguments")
    if FACT_CLIENT_IMPORT_ERROR is not None:
        raise ImportError(
            "Install codex-buddy[facts] to enable MCP fact retrieval"
        ) from FACT_CLIENT_IMPORT_ERROR

    token = os.environ[provider["token_env"]] if provider["token_env"] else None
    headers = {"Authorization": "Bearer " + token} if token else {}
    async with asyncio.timeout(15):
        async with httpx2.AsyncClient(
            headers=headers, timeout=httpx2.Timeout(5.0, read=10.0), trust_env=False
        ) as http:
            transport = streamable_http_client(
                provider["url"], http_client=http, max_sse_event_size=128000
            )
            async with Client(transport) as client:
                result = await client.call_tool(provider["tool"], arguments)
                return normalize(name, provider["tool"], result)
