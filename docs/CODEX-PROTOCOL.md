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
| Discovery / history | thread/list, thread/loaded/list, thread/read, thread/turns/list, thread/items/list | Planned; no public RPC proxy |
| Goals and hooks | thread/goal/get, hooks/list | Planned read projections |
| Lifecycle management | thread/start, thread/fork, turn/steer, turn/interrupt | Planned typed commands; not currently exposed |
| Native queue | thread/queue/* | Experimental; not used for durable scheduling |
| MCP | mcpServerStatus/list, mcpServer/resource/read, mcpServer/tool/call | Not exposed through Codex RPC; separate configured fact adapter |
| Filesystem/process/account/config | fs/*, command/*, process/*, account/*, config/* | Not exposed |
| Server notifications | turn/started, turn/completed, item/agentMessage/delta | Existing candidate; verify against generated schema separately |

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

Discovery and read-only history projections precede new typed write commands.
Thread creation, steering, interruption and native queue experiments require
separate ownership and approval contracts. The upstream queue is not yet a
replacement for Buddy's durable dependency and acceptance ledger.
