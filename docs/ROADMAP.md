# Milestone and acceptance register

| Milestone | Implemented candidate | Release gate |
| --- | --- | --- |
| v0.1 Hook observer | Metadata ingestion, local outbox, SQLite replay, Vue | Real CLI hook and disconnect/replay smoke |
| v0.2 App Server observer | Dedicated thread WS JSON-RPC, event metadata and optional deltas | Installed protocol schema, real thread and reconnect test |
| v0.3 Remote input | Operator API, queue and exact Stop predecessor claim | Real TUI continuation and lost response tests |
| v0.4 Scheduler | One-shot due time, cron and durable ledger, manual acceptance | Clock/DST, crash and protocol fault injection |
| v0.5 Team | Static role-bound threads, dynamic per-step read-only provisioning, transactional DAG, evidence handoff and operator review | Real multi-thread execution, restart recovery and provider-specific mappings/compatibility remain open |

## Additive protocol and operator increment

Manual approval broker, active-turn control, bounded persisted turn evidence,
dynamic team preparation, and modular operator UI are implemented candidates.
The public regression suite exercises decision digest and expiry, nonblocking
RPC routing, turn preconditions, paginated evidence, dynamic allocations and
all-predecessor acceptance. Live Bee-ASGI, Codex, MCP and browser acceptance
remain separate. Native subagent spawning, writable dynamic worktree
allocation, mixed-provider teams, partial joins, and the full cockpit layout
remain extensions, not release claims.

Do not tag stable v0.5.0 until these gates are closed. The package version is a development candidate, not a verified release.

Standalone operator jobs may explicitly opt into runtime-only completion chains; team steps remain evidence-gated. See SMOKE.md for live acceptance checks.
