# Dynamic team workflow

Enable write mode and set server.dynamic_workspace to an absolute local
workspace path. Dynamic workflows reuse the same step IDs, dependency graph,
acceptance gates and Jobs ledger as static teams. POST /api/v1/teams/dynamic
accepts the same DAG shape as POST /api/v1/teams (up to 8 steps). GET
/api/v1/teams/dynamic reports preparation state and allocated thread IDs.

Each step receives an independent persistent thread, including two steps
with the same role. Thread creation is a durable preparation operation,
not a competing execution scheduler. The workflow is enqueued atomically
only after every thread is allocated. Ambiguous creation is marked uncertain
and never retried blindly; inspect the runtime before submitting a new
workflow. Up to 16 preparing/active thread slots are available.

This initial dynamic mode requests Codex read-only sandbox, no sandbox
network access and approval policy never. It checks the effective policy
after thread/start and thread/resume, and applies the restriction to each
turn/start. No dynamic approval escalation is supported. These are Codex
execution constraints, not a complete sandbox for configured external tools.
Writable engineering worktrees, model/provider overrides, fork, and partial
join policies remain separate extensions. The default join requires accepted
evidence from all predecessors. Uncertain workflows are not automatically
reconciled and allocated threads are not deleted automatically.

Existing role_threads static mode is unchanged. Both modes use the same
supervise_connection, Jobs.claim, acceptance and evidence projection.
