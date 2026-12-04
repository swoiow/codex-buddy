# Codex Buddy · 0.5.0 development candidate

Local-first Codex control plane using Bee-ASGI, Python 3.14, SQLite and Vue 3. Default remains read-only.

## Install and observe

Install Bee-ASGI 0.5 from an authorized wheel/index first if it is not available on your configured index. No private framework source is bundled.

    python -m pip install -e ".[test]"
    python -m uvicorn codex_buddy.app:create_app --factory --host 127.0.0.1 --port 32009 --workers 1 --lifespan on

Before starting, set BUDDY_HOOK_TOKEN and BUDDY_READ_TOKEN to distinct random values (at least 32 characters) in the server environment. Set BUDDY_CONFIG to config.example.toml or a local copy if needed. Environment overrides TOML. The hook subprocess needs BUDDY_HOOK_TOKEN, BUDDY_URL (defaults to loopback), and buddy-hook on PATH. Copy/merge hooks.example.json into ~/.codex/hooks.json and use /hooks to inspect and trust commands. On Windows use an absolute path to buddy-hook.exe if necessary. Do not overwrite unrelated hooks.

    cd web
    npm install
    npm run dev

Open http://127.0.0.1:5173 and enter the read token. Vite proxies API and WS locally. For remote use, serve the compiled UI via a trusted TLS reverse proxy on the same origin; configure BUDDY_ORIGINS exactly and restrict access with a private network. Never expose upstream Codex directly. No OIDC browser integration yet.

## Optional App Server observer and operator

Use a dedicated thread, with no simultaneous TUI or other writer:

    codex app-server --listen ws://127.0.0.1:32008

Configure BUDDY_APP_SERVER_URL and BUDDY_THREAD_ID with an existing dedicated thread ID. Buddy resumes that thread and observes its notifications. App Server transport is experimental; verify installed schemas with codex app-server generate-json-schema --out schemas. The operator workspace lists connected owned threads. Optional role_threads binds additional existing threads; opt-in dynamic teams can provision new threads. Global discovery and arbitrary RPC forwarding remain disabled. Explicitly set BUDDY_ENABLE_WRITE=1 and a distinct BUDDY_OPERATOR_TOKEN to enable the operator API. The queue supports role prompts, dependencies, one-shot due times and manual evidence-based review. By default a successful runtime turn becomes verifying, not accepted. For a standalone App Server operator job, explicitly set completion_policy=runtime_completed if the next instruction should be dispatched automatically after a successful matching turn without business/artifact validation. The ledger records that limitation. Team roles, Hook jobs, and auditors cannot use this policy. A dependent job may then dispatch automatically when all predecessors are accepted. A transport failure becomes uncertain and blocks further dispatch in that session. No automatic retry or approval bypass. Steer and interrupt target an exact observed active turn, not a new turn. Manual approvals additionally require enable_approvals=true. See [owned controls and approvals](docs/CONTROL.md).

For ordinary TUI sessions, optionally add a second synchronous Stop command, buddy-stop, to the existing Stop matcher in hooks.json and set BUDDY_STOP_WRITE=1 in Codex's environment. Queue a hook job with its exact session and predecessor turn ID. Only the matched Stop can claim it, and stop_hook_active prevents continuation loops. The decision is marked uncertain immediately because delivery is not proven by HTTP success; review actual execution before accepting. An already idle CLI cannot be awakened through hooks. Do not use Hook and App Server dispatch for the same session.

## Schedule and team

Enable write mode and configure a dedicated App Server thread. Define five-field cron schedules in the explicitly selected TOML file; timezone defaults to UTC. One occurrence per UTC minute, no missed-run catch-up, no implicit retries. Review queues to avoid accumulation. One-shot due times must be ISO-8601 with timezone. Enqueue dependencies in topological order; examples/team-workflow.json demonstrates five roles. For independent roles configure role_threads in TOML, then submit examples/team-dag.json to POST /api/v1/teams using the operator token. The server validates the DAG and inserts it atomically; each role owns a separate App Server thread, and accepted evidence is passed across dependency edges. Independent branches may run concurrently. This is multi-thread orchestration, not native Subagent spawning; use separate worktrees for concurrent writers. For static teams, the operator provisions thread IDs and corresponding worktrees before enabling dispatch. For dynamic read-only teams, configure dynamic_workspace and submit [examples/dynamic-team.json](examples/dynamic-team.json) to POST /api/v1/teams/dynamic. Each step receives its own persistent thread, including steps with the same role. Provisioning persists before external thread creation and never retries an ambiguous creation. Both modes use the same acceptance-gated DAG. See [dynamic team workflow](docs/DYNAMIC-TEAMS.md). An optional generic MCP fact adapter supports deployment-configured Plan-X, Codatlas and gad-mem providers over Streamable HTTP. Install with python -m pip install -e '.[facts]'. Each provider must configure a known read-only tool and a read-only credential in the local TOML/environment. Use the operator fact pane to retrieve a bounded result and digest, inspect it and cite it in review evidence. No raw fact result is persisted automatically; the adapter does not auto-accept tasks or implement provider-specific status mappings. Real provider protocol compatibility has not been tested. Review decisions are operator attestation, not cryptographic proof or automated validation.

## Security and limitations

Metadata only by default; text capture requires explicit opt-in (both hook and server for hook text). When capture_text is enabled, terminal turns can project bounded assistant output from thread/items/list into a separate runtime-evidence record, with source selection and a digest. This is not acceptance evidence unless independently reviewed. Captured content and prompts may contain secrets; no automatic secret scanner is promised. No tool arguments, tool output, environment, transcript paths or working directories are sent by hooks. Hook outbox is local and retried on later events; no guarantee if the process dies before writing. Protect and periodically prune local event DB/outbox. WS replay uses a committed cursor; it is not an execution ACK. Browser token stays in memory. Single ASGI worker only; do not run multiple instances against one DB. Unsupported App Server server requests receive an error, not approval. Supported approval requests decline by default unless explicit manual approval is enabled and the authenticated operator decides on the exact displayed payload. Decisions are connection-bound; no session-wide automatic grants. Keep normal Codex sandbox and approval configuration. Only loopback development or trusted TLS deployments are supported. This is development code: real Bee-ASGI/Codex end-to-end validation and frontend build must pass before release.

## Tests

    python -m pip install -e '.[test]'
    python -m pytest
    cd web && npm run build

Official contracts: https://learn.chatgpt.com/docs/hooks and https://learn.chatgpt.com/docs/app-server.
