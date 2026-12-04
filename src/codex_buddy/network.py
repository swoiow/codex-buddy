"""Local network defaults and exact browser-origin admission."""

import os
import re


DEFAULT_API_PORT = 32009
DEFAULT_WEB_PORT = 32010


def port_from_env(name, default):
    """Resolve an explicit TCP port without silently changing invalid input."""
    value = os.getenv(name, str(default))
    if not re.fullmatch(r"[0-9]+", value) or not 1 <= int(value) <= 65535:
        raise ValueError(f"{name} must be a TCP port from 1 to 65535")
    return int(value)


def local_ports():
    """Return distinct API and frontend development ports."""
    api = port_from_env("BUDDY_API_PORT", DEFAULT_API_PORT)
    web = port_from_env("BUDDY_WEB_PORT", DEFAULT_WEB_PORT)
    if api == web:
        raise ValueError("BUDDY_API_PORT and BUDDY_WEB_PORT must be distinct")
    return api, web


def default_origins(web_port):
    """Allow only the two explicit local browser names at the configured port."""
    return (f"http://127.0.0.1:{web_port}", f"http://localhost:{web_port}")


def hook_base_url():
    """Use an explicit hook destination or the shared local API port."""
    override = os.getenv("BUDDY_URL")
    if override is not None:
        return override
    return f"http://127.0.0.1:{port_from_env('BUDDY_API_PORT', DEFAULT_API_PORT)}"


def origin_allowed(headers, allowed):
    """Reject missing, duplicate or nonallowlisted WebSocket origins."""
    origins = [value.decode("latin1") for key, value in headers if key.lower() == b"origin"]
    return len(origins) == 1 and origins[0] in allowed
