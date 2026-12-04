# Codex Buddy

A local-first Codex execution control plane using Bee-ASGI, Python 3.14, SQLite and Vue 3. The first milestone is read-only: Codex hook subprocess → authenticated HTTP → durable event log → browser WebSocket.

## Start

Install Bee-ASGI 0.5 from an authorized wheel/index first if it is not available on your configured package index. No private framework source is bundled.

    python -m pip install -e ".[test]"
    python -m uvicorn codex_buddy.app:create_app --factory --host 127.0.0.1 --port 32009 --workers 1 --lifespan on

Before starting, set BUDDY_HOOK_TOKEN and BUDDY_READ_TOKEN to distinct random values (at least 32 characters) in the server environment. Set BUDDY_CONFIG to config.example.toml or a local copy if needed. The hook subprocess needs BUDDY_HOOK_TOKEN, BUDDY_URL (defaults to loopback), and buddy-hook on PATH. Copy/merge hooks.example.json into ~/.codex/hooks.json and use /hooks to inspect and trust the commands. On Windows use the absolute path to buddy-hook.exe when needed. Do not overwrite other hooks.

    cd web
    npm install
    npm run dev

Open http://127.0.0.1:5173 and enter the read token. Vite proxies the API and WS locally. For remote use, serve the compiled UI with a trusted TLS reverse proxy on the same origin, configure BUDDY_ORIGINS exactly, and restrict access with a private network. Never expose the upstream Codex listener.

## Boundaries

Metadata only by default; text capture requires explicit opt-in on both hook and server. Text may contain secrets; no automatic secret scanner is promised. No tool arguments, tool output, environment, transcript paths or working directories are sent. Hook outbox is local and retried on later events; no guaranteed delivery if the hook dies before writing. Protect and periodically prune local event DB/outbox. WS replay uses committed cursor; it is not an execution ACK. Single ASGI worker only. No remote input in this milestone.

## Roadmap

- 0.1 Hook observer
- 0.2 App Server observer
- 0.3 Remote input and Stop continuation
- 0.4 Durable scheduler and approval
- 0.5 Role-based team orchestration with external fact adapters

Run python -m pytest and npm run build in web. Live Codex/Bee integration must be verified against the installed versions before release.

Official contracts: https://learn.chatgpt.com/docs/hooks and https://learn.chatgpt.com/docs/app-server.
