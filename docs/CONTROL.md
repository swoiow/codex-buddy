# Owned thread control and manual approvals

The durable Jobs ledger remains the sole dispatcher. ThreadConnections
projects the currently owned connections. POST /api/v1/turns/control accepts
thread_id, turn_id, action (steer or interrupt), and text for steer.
It requires operator authentication, write mode and a matching observed
active turn. Acknowledgment is not completion. Never automatically retry an
ambiguous control result.

Manual approval requires enable_write and enable_approvals, both default
false. GET /api/v1/approvals returns exact bounded pending parameters to the
operator plus metadata-only audit history. POST /api/v1/approvals/decide
requires id, digest and explicit accept or decline. Approval is single-turn;
no session-wide auto-approval. Requests expire to decline, and are never
replayed after restart. The RPC reader continues correlating responses during
human review. SQLite stores no raw command or permission payload.
Do not expose operator credentials or the control plane on an untrusted
network. Verify permission response shapes against the installed Codex
generated schema and the actual runtime before production deployment.
