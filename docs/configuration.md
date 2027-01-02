# Configuration Reference

Buddy configuration is one TOML file plus environment overrides. The
annotated starting point is [config.example.toml](../config.example.toml);
this reference is the complete key list. A test pins this document against
the loader, so a new loadable setting without an entry here fails CI.

## Loading and precedence

- `BUDDY_CONFIG` selects the TOML file. Without it, Buddy runs on defaults
  plus environment values.
- Precedence, highest first: **environment > TOML > default**.
- `[server]` keys map to environment variables named `BUDDY_<KEY>` in
  upper case (for example `enable_write` → `BUDDY_ENABLE_WRITE`), except
  where the table below says otherwise.
- Ports are environment-only: `BUDDY_API_PORT` (default `32102`) and
  `BUDDY_WEB_PORT` (default `32103`). Set them consistently in both the
  Buddy and frontend launch environments. The App Server port is chosen
  by the `codex app-server --listen` argument, conventionally `32101`.
- `BUDDY_WEB_ALLOWED_HOSTS` is a frontend-launch environment variable: a
  comma-separated list of additional hostnames Vite accepts in the
  `Host` header for the dev and preview servers, for example
  `BUDDY_WEB_ALLOWED_HOSTS=buddy.example.com`. Unset or empty keeps
  Vite's defaults (localhost only). It does not change the frontend bind
  address, which stays on loopback; a LAN or domain name must still reach
  the frontend through a reverse proxy or port forward. Pair it with
  `[server] origins` (or `BUDDY_ORIGINS`) containing the exact browser
  origin for that hostname.

## Secrets and the startup warning

Secret keys are `hook_token`, `read_token` and `operator_token` in
`[server]`, and `bot_token` and `app_token` in `[slack]`.

- Deployment posture: supply secrets through the environment
  (`BUDDY_HOOK_TOKEN`, `BUDDY_READ_TOKEN`, `BUDDY_OPERATOR_TOKEN`,
  `BUDDY_SLACK_BOT_TOKEN`, `BUDDY_SLACK_APP_TOKEN`).
- Development convenience: secrets may live in a gitignored local TOML
  file. Environment values still override TOML, so moving a secret to the
  environment later is a config edit, not a code change.
- When a secret's effective value comes from TOML, Buddy logs **one**
  startup warning naming the keys — never the values:

  ```text
  config.secrets_from_toml keys=hook_token,read_token detail=secrets loaded from the config file; environment variables are preferred for deployment
  ```

  No warning is logged for environment-supplied secrets, absent secrets,
  or a disabled `[slack]` section.

## `[server]`

| Key | Type | Default | Environment | Notes |
| --- | --- | --- | --- | --- |
| `database` | string | `data/buddy.sqlite3` | `BUDDY_DATABASE` | SQLite ledger path. |
| `hook_token` | string | — required | `BUDDY_HOOK_TOKEN` | Native CLI hook authority. At least 32 characters, distinct from `read_token`. |
| `read_token` | string | — required | `BUDDY_READ_TOKEN` | Read-only observation authority. At least 32 characters, distinct from `hook_token`. |
| `operator_token` | string | `""` | `BUDDY_OPERATOR_TOKEN` | Write authority. Required, at least 32 characters and distinct, when `enable_write = true`. |
| `origins` | string | local frontend origins | `BUDDY_ORIGINS` | Comma-separated exact browser origins. Default is `http://127.0.0.1:<web-port>` and `http://localhost:<web-port>`; an explicit value replaces the defaults. Use exact origins for HTTPS ingress. |
| `capture_text` | boolean | `false` | `BUDDY_CAPTURE_TEXT` | Capture assistant text deltas as evidence. Off means metadata only. |
| `enable_write` | boolean | `false` | `BUDDY_ENABLE_WRITE` | Unlock operator write actions. Off is pure observation. |
| `enable_approvals` | boolean | `false` | `BUDDY_ENABLE_APPROVALS` | Manual approval decisions. Requires `enable_write` and `app_server_url`. |
| `approval_timeout` | integer | `120` | `BUDDY_APPROVAL_TIMEOUT` | Approval decision window in seconds, 5–600. |
| `request_timeout` | integer | `15` | `BUDDY_REQUEST_TIMEOUT` | App Server RPC timeout in seconds, 1–120. |
| `app_server_url` | string | `""` | `BUDDY_APP_SERVER_URL` | Local WebSocket endpoint, for example `ws://127.0.0.1:32101`. Host must be loopback; credentials in the URL are rejected. Requires `thread_id` or a workspace catalog. |
| `thread_id` | string | `""` | `BUDDY_THREAD_ID` | Existing dedicated App Server thread. Requires `app_server_url`. |
| `dynamic_workspace` | string | `""` | `BUDDY_DYNAMIC_WORKSPACE` | Legacy single workspace root; becomes catalog entry `default`. Prefer `[workspaces.<id>]`. |
| `observe_native_permission_profile` | bool | `false` | `BUDDY_OBSERVE_NATIVE_PERMISSION_PROFILE` | Opt managed native connections into reporting permission profile provenance in operator thread snapshots. Does not change Codex authorization. |
| `model_providers` | array of string | `[]` | `BUDDY_MODEL_PROVIDERS` | Allowlist of Codex-configured provider IDs for explicit selection in Buddy, at most 16. Environment form is comma-separated. Omit for the native model; unset means threads inherit App Server defaults. |
| `stop_wait_seconds` | integer | `0` | `BUDDY_STOP_WAIT_SECONDS` | Interactive Stop wait, 0–120. `0` disables the live wait. A positive value requires `enable_write`. |
| `drain_outbox` | boolean | `false` | `BUDDY_DRAIN_OUTBOX` | Recover hook observations from the outbox. Recovery never replays a continuation decision. |
| `push_key_file` | string | `""` | `BUDDY_PUSH_KEY_FILE` | Web Push VAPID private key PEM path. Requires the `notifications` extra. |
| `push_subject` | string | `""` | `BUDDY_PUSH_SUBJECT` | Web Push subject, `mailto:` form. `push_key_file` and `push_subject` are required together and need write mode. |

Boolean environment values are parsed strictly: only `true` and `1`
(case-insensitive) enable a flag.

## `[workspaces.<id>]`

Authorized workspace roots for fresh threads and dynamic teams. A
non-empty catalog requires `enable_write = true` and `app_server_url`.
At most 32 workspaces; IDs and roots must be distinct.

| Key | Type | Default | Notes |
| --- | --- | --- | --- |
| `path` | string | — required | Existing absolute directory. |
| `label` | string | the workspace ID | Display label, at most 100 characters. |

```toml
[workspaces.project_a]
label = "Project A"
path = "/absolute/path/to/project-a"
```

## `[[schedules]]`

Recurring jobs, active only in write mode. Each entry pre-authorizes its
prompt locally; there is no missed-run catch-up.

| Key | Type | Default | Notes |
| --- | --- | --- | --- |
| `id` | string | — required | Distinct schedule identity. Requires a managed `thread_id`. |
| `cron` | string | — required | Five-field cron expression. |
| `prompt` | string | — required | Job prompt, at most 16000 characters. |
| `timezone` | string | `UTC` | IANA timezone name. |
| `role` | string | `operator` | Must name a configured role prompt. |

## `[role_threads]`

Independent thread ownership per role: role name → existing thread ID.
Requires `app_server_url`. Role names must exist in the role prompt set,
and thread IDs must be distinct.

```toml
[role_threads]
architect = "ARCHITECT_THREAD"
auditor = "AUDITOR_THREAD"
```

## `[facts.<id>]`

Deployment-authorized MCP fact adapters. The named tool must be read-only
by server policy and credential scope.

| Key | Type | Default | Notes |
| --- | --- | --- | --- |
| `url` | string | — required | HTTPS endpoint, or HTTP on loopback. No credentials, query or fragment. |
| `tool` | string | — required | The single allowed read tool. |
| `token_env` | string | — | Name of the environment variable holding the read credential. Required for non-loopback endpoints. |

## `[roles]`

Overrides for the packaged legacy routing prompts: role name → prompt
text. Composed teams retain their own role instructions.

```toml
[roles]
auditor = "Review against the agreed contract; report evidence and limitations."
```

## `[slack]`

Single-node Slack decision channel; see [Slack](slack.md) for setup and
behavior. Disabled unless `enabled = true`; an enabled channel requires
write mode and fails startup when its decision boundary is incomplete.

| Key | Type | Default | Environment | Notes |
| --- | --- | --- | --- | --- |
| `enabled` | boolean | `false` | — | Enable the channel. |
| `node_name` | string | `""` | — | Node label shown in messages. Required when enabled. |
| `channel_id` | string | `""` | — | Slack channel ID (`C…` or `G…`). Required when enabled. |
| `allowed_users` | array of string | `[]` | — | Slack user IDs allowed to decide, at most 32. Required non-empty when enabled. This allowlist is operator-grade authority. |
| `bot_token` | string | `""` | `BUDDY_SLACK_BOT_TOKEN` | Bot token, `xoxb-` form. Required when enabled. |
| `app_token` | string | `""` | `BUDDY_SLACK_APP_TOKEN` | App-level token, `xapp-` form. Required when enabled, distinct from `bot_token`. |

Unknown `[slack]` keys are rejected at startup.

## Hook-process environment

The native CLI hook entry points read their own environment, separate
from the server configuration:

| Variable | Default | Notes |
| --- | --- | --- |
| `BUDDY_HOOK_TOKEN` | — | Must match the server `hook_token`. |
| `BUDDY_URL` | `http://127.0.0.1:<api-port>` | Explicit Buddy API base URL for hook reports. |
| `BUDDY_CAPTURE_TEXT` | unset | `1` enables text capture in hook reports. |
| `BUDDY_STOP_WRITE` | unset | `1` enables the interactive Stop hook path. |
| `BUDDY_STOP_WAIT_SECONDS` | `0` | Stop wait in the CLI process; match the server value. |
| `BUDDY_OUTBOX` | `~/.codex-buddy/outbox` | Shared outbox directory for observation recovery. Use the same trusted account and directory in both processes. |

## Validation

Configuration fails closed at startup. In particular: tokens must be
distinct and long enough for their authority; approvals, dynamic teams,
Slack and Web Push each require write mode; the App Server endpoint must
be a local WebSocket URL and must not collide with the Buddy API or
frontend port; workspace roots must exist. A configuration error names
the violated precondition and the server does not start.
