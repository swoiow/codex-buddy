"""Loopback Bee-ASGI and deterministic native WebSocket peer for browser contract tests."""

import asyncio
import tempfile
from pathlib import Path
from uuid import uuid4

import uvicorn
from cells import json
from websockets.asyncio.server import ServerConnection, serve

from codex_buddy.app import create_app
from codex_buddy.config import Config
from codex_buddy.domain.workspaces import WorkspaceSpec
from codex_buddy.wire import encode


class ControlledRuntime:
    def __init__(self) -> None:
        self.roots: dict[str, str] = {}
        self.outputs: dict[tuple[str, str], str] = {}

    async def handle(self, ws: ServerConnection) -> None:
        async for raw in ws:
            message = json.loads(raw)
            if "id" not in message:
                continue
            method = message["method"]
            params = message["params"]
            result = {}
            completion = None
            if method == "initialize":
                pass
            elif method in ("thread/start", "thread/resume"):
                if method == "thread/start":
                    thread = str(uuid4())
                    self.roots[thread] = params["cwd"]
                else:
                    thread = params["threadId"]
                result = {
                    "thread": {"id": thread, "status": {"type": "idle"}},
                    "cwd": self.roots[thread],
                    "sandbox": {"type": "readOnly", "networkAccess": False},
                    "approvalPolicy": "never",
                }
            elif method == "turn/start":
                thread = params["threadId"]
                assert thread in self.roots
                turn = str(uuid4())
                text = params["input"][0]["text"]
                self.outputs[(thread, turn)] = "Verified request: " + text
                result = {"turn": {"id": turn}}
                completion = {
                    "method": "turn/completed",
                    "params": {"threadId": thread, "turn": {"id": turn, "status": "completed"}},
                }
            elif method == "thread/items/list":
                thread, turn = params["threadId"], params["turnId"]
                result = {
                    "data": [
                        {
                            "id": "answer-" + turn,
                            "type": "agentMessage",
                            "phase": "final_answer",
                            "text": self.outputs[(thread, turn)],
                        }
                    ],
                    "nextCursor": None,
                }
            else:
                await ws.send(
                    encode(
                        {
                            "id": message["id"],
                            "error": {"code": -32601, "message": "Unsupported fixture method"},
                        }
                    )
                )
                continue
            await ws.send(encode({"id": message["id"], "result": result}))
            if completion is not None:
                await ws.send(encode(completion))


async def main() -> None:
    runtime = ControlledRuntime()
    with tempfile.TemporaryDirectory(prefix="buddy-browser-") as root:
        async with serve(runtime.handle, "127.0.0.1", 0) as peer:
            port = peer.sockets[0].getsockname()[1]
            cfg = Config(
                database=str(Path(root) / "ledger.sqlite3"),
                hook_token="h" * 32,
                read_token="r" * 32,
                origins=("http://127.0.0.1:32120",),
                enable_write=True,
                operator_token="o" * 32,
                app_server_url=f"ws://127.0.0.1:{port}",
                capture_text=True,
                workspaces=(WorkspaceSpec(id="browser", path=root, label="Browser workspace"),),
            )
            app = create_app(cfg)
            server = uvicorn.Server(
                uvicorn.Config(app, host="127.0.0.1", port=32119, lifespan="on")
            )
            await server.serve()


if __name__ == "__main__":
    asyncio.run(main())
