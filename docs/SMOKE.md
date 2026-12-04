# Acceptance checklist

Use an authorized Bee-ASGI 0.5 wheel, Python 3.14 and the installed Codex CLI.
Run the unit suite before enabling write mode. The following live checks have
not been executed by the initial repository author.

1. Read-only: configure distinct random hook/read tokens, start Buddy on
   loopback, run Codex CLI with the sample hooks. Confirm SessionStart,
   UserPromptSubmit, tool and Stop events; no change to Codex output.
2. Replay: disconnect the browser, execute another turn, reconnect from its
   last cursor; confirm no missing or duplicate sequence.
3. Observer isolation: disable Buddy, run a Codex turn, restart Buddy, trigger
   another hook and verify the local outbox drains. No prompt or tool arguments
   should appear with capture_text disabled.
4. App Server: generate local JSON schemas, provision a dedicated thread,
   observe a real turn, verify notification IDs/status and reconnect behavior.
5. Writes: enable operator token and enqueue two ordinary tasks. Explicitly
   authorize runtime_completed on the first only if runtime completion is
   sufficient; verify the second dispatches exactly once after matching
   completion. Confirm default manual policy blocks until review.
6. Stop: install buddy-stop separately, enqueue an exact predecessor turn,
   check one continuation only; simulate a lost response and verify uncertain.
7. Crash: stop the server during dispatch and verify that the ledger blocks
   further work until explicit reconciliation. Never repeat an ambiguous job.
8. Team: use five dedicated threads and isolated worktrees; submit the sample
   DAG, accept architecture and analysis evidence, confirm frontend/backend
   concurrency and that the auditor waits for both accepted results.
9. Fact adapters: configure a real read-only credential and tool per source,
   verify negotiated MCP protocol and digest. Confirm retrieval does not
   accept any task or store raw provider content.
10. Remote deployment: use a private network/TLS, exact Origin allowlist and
    separate credentials; verify rejected unauthorized ingress and WS.
