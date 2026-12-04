"""Launch one local development ASGI worker on the configured API port."""

import uvicorn

from .network import local_ports


def main():
    """Start Buddy on a fixed loopback port, without fallback or port scanning."""
    api, _ = local_ports()
    uvicorn.run(
        "codex_buddy.app:create_app",
        factory=True,
        host="127.0.0.1",
        port=api,
        workers=1,
        lifespan="on",
    )


if __name__ == "__main__":
    main()
