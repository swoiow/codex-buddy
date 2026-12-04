# Milestone and acceptance register

| Milestone | Implemented candidate | Release gate |
| --- | --- | --- |
| v0.1 Hook observer | Metadata ingestion, local outbox, SQLite replay, Vue | Real CLI hook and disconnect/replay smoke |
| v0.2 App Server observer | Dedicated thread WS JSON-RPC, event metadata and optional deltas | Installed protocol schema, real thread and reconnect test |
| v0.3 Remote input | Operator API, queue and exact Stop predecessor claim | Real TUI continuation and lost response tests |
| v0.4 Scheduler | One-shot due time, cron and durable ledger, manual acceptance | Clock/DST, crash and protocol fault injection |
| v0.5 Team | Role-bound independent threads, transactional DAG, evidence handoff and operator review | Generic optional MCP fact adapter exists; real multi-thread concurrency, native subagents, and provider-specific status mappings/compatibility remain open |

Do not tag stable v0.5.0 until these gates are closed. The package version is a development candidate, not a verified release.

Standalone operator jobs may explicitly opt into runtime-only completion chains; team steps remain evidence-gated. See SMOKE.md for live acceptance checks.
