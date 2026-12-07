"""Launch one local development ASGI worker on the configured API port."""

import uvicorn

from .network import LocalPorts


def main():
    """Start Buddy on a fixed loopback port, without fallback or port scanning."""
    ports = LocalPorts.load()
    uvicorn.run(
        "codex_buddy.app:create_app",
        factory=True,
        host="127.0.0.1",
        port=ports.api,
        workers=1,
        lifespan="on",
    )


if __name__ == "__main__":
    main()
