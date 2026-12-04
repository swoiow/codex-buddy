# Codex App Server protocol scope

Baseline: user-provided Codex WebSocket API capability inventory, generated
2026-12-02 from codex-rs/app-server-protocol/src/protocol/common.rs.
Actual inventory count: 194 unique methods, 124 stable, 70 experimental.
The request union is shared by stdio, Unix socket and WebSocket; this does
not mean every capability is enabled on a given installation. This inventory
does not enumerate notifications or server-to-client requests.

| Capability | Method(s) | Buddy status |
| --- | --- | --- |
| Handshake | initialize (plus initialized notification) | Implemented candidate |
| Dedicated thread subscription | thread/resume | Implemented candidate; changes loaded state |
| User input | turn/start | Opt-in write only |
| Persisted output | thread/items/list | Bounded, exact-turn projection with capture opt-in |
| Discovery / history | thread/list, thread/loaded/list, thread/read, thread/turns/list | Planned; connected owned threads projected locally |
| Goals and hooks | thread/goal/get, hooks/list | Planned read projections |
| Thread provisioning | thread/start | Opt-in restricted dynamic team only |
| Active-turn control | turn/steer, turn/interrupt | Exact owned active turn; operator only |
| Thread fork | thread/fork | Planned, not exposed |
| Native queue | thread/queue/* | Experimental; not used for durable scheduling |
| MCP | mcpServerStatus/list, mcpServer/resource/read, mcpServer/tool/call | Not exposed through Codex RPC; separate configured fact adapter |
| Filesystem/process/account/config | fs/*, command/*, process/*, account/*, config/* | Not exposed |
| Server notifications | turn/started, turn/completed, item/agentMessage/delta, serverRequest/resolved | Implemented candidate |
| Manual approvals | item/commandExecution/requestApproval, item/fileChange/requestApproval, item/permissions/requestApproval | Connection-bound broker; default deny, exact manual decision |

Do not confuse stable with safe/read-only. In particular thread/resume loads
state; thread/inject_items mutates history without a user turn, and
process/spawn is experimental and unsandboxed. Buddy never offers a generic
RPC forwarding endpoint. The internal request policy defaults to denial.

## Contract verification

On the target machine, record codex --version and generate local schemas:

    codex app-server generate-json-schema --out schemas

Check exact request/response types and notification names, status enums, and
server-initiated approval requests against the installed build. The supplied
inventory lists method names, not parameter schemas. No experimental API is
required for Buddy's core observer or scheduling logic. Do not claim live
compatibility merely because a method exists in the source inventory.

## Next increments

Global discovery, permission profile selection, fork, writable dynamic
worktrees and model/provider overrides remain extensions. The upstream queue
is not a replacement for Buddy's durable dependency and acceptance ledger.
The protocol types were cross-checked against the upstream v2 thread, turn,
item and permissions definitions; live compatibility still requires the
installed build.
