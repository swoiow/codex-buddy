# Quickstart

Codex Buddy is a local-first control plane for Codex CLI and App Server.
This guide brings up the three local services on Windows or Linux:

| Service          | Default                  | Started by              |
| ---------------- | ------------------------ | ----------------------- |
| Codex App Server | `ws://127.0.0.1:32101`   | `codex app-server`      |
| Buddy API        | `http://127.0.0.1:32102` | `buddy-server`          |
| Buddy frontend   | `http://127.0.0.1:32103` | `npm run dev` in `web/` |

The App Server has no authentication of its own and its RPC callers can
widen sandbox and approval policy beyond the Codex configuration file.
Keep it on loopback, on the same machine as Buddy, and never expose port
32101 to a LAN. Buddy is the authenticated boundary; the App Server is
not.

## Prerequisites

- Python 3.14
- Node.js `>=24.19.0 <25` for the frontend
- Muse, for the App Server and native CLI hooks
- An authorized Bee-ASGI wheel or package index matching [the dependency declaration](../pyproject.toml)

## Install

From the repository root, on either platform:

```sh
python -m pip install -e .
cd web
npm install
cd ..
```

## Configure

Copy [config.example.toml](../config.example.toml) to a local file that is
not committed — `config.toml` and `buddy.toml` in the repository root are
gitignored — and adapt it. A minimal operator configuration:

```toml
[server]
database = "data/buddy.sqlite3"
capture_text = true
enable_write = true
enable_approvals = true
app_server_url = "ws://127.0.0.1:32101"
stop_wait_seconds = 60

# Local development only: distinct random values, at least 32 characters.
hook_token = "<random-32+-characters>"
read_token = "<different-random-32+-characters>"
operator_token = "<another-different-random-32+-characters>"

[workspaces.project_a]
label = "Project A"
path = "/absolute/path/to/project-a"
```

On Windows use forward slashes in paths, for example
`path = "D:/CodeHub/project-a"`. Workspace paths must be existing
absolute directories.

### Tokens: TOML for development, environment for deployment

Three tokens separate the authority levels: `hook_token` (native CLI hook
reports), `read_token` (read-only observation) and `operator_token`
(write actions: dispatch, approvals, planning acceptance). All three must
differ; hook and read are always required, operator is required when
`enable_write = true`.

For local development the tokens may live in the gitignored TOML file, as
above. Buddy logs one startup warning naming any secret keys loaded from
TOML (never the values), so the convenience stays visible. For deployment,
supply tokens through the environment instead; environment values always
override TOML:

```sh
# Linux / Git Bash
export BUDDY_HOOK_TOKEN="<random-32+-characters>"
export BUDDY_READ_TOKEN="<different-random-32+-characters>"
export BUDDY_OPERATOR_TOKEN="<another-different-random-32+-characters>"
```

```powershell
# Windows PowerShell — note the $env: prefix for both set and read;
# $BUDDY_HOOK_TOKEN without env: is an unrelated PowerShell variable.
# Variables live only in the window that set them.
$env:BUDDY_HOOK_TOKEN = [guid]::NewGuid().ToString()
$env:BUDDY_READ_TOKEN = [guid]::NewGuid().ToString()
$env:BUDDY_OPERATOR_TOKEN = [guid]::NewGuid().ToString()
echo $env:BUDDY_HOOK_TOKEN
```

## Start

Three terminals. Order is not critical; App Server first is convenient.

Terminal 1 — Codex App Server (loopback only; do not change the bind
address to `0.0.0.0`):

```sh
codex app-server --listen ws://127.0.0.1:32101
```

Terminal 2 — Buddy API. `BUDDY_CONFIG` selects the configuration file:

```sh
# Linux / Git Bash
export BUDDY_CONFIG="/absolute/path/to/buddy.toml"
buddy-server
```

```powershell
# Windows PowerShell
$env:BUDDY_CONFIG = "M:/CodeHub/codex-buddy/config.toml"
buddy-server
```

Terminal 3 — frontend:

```sh
cd web
npm run dev
```

## Verify

1. Open <http://127.0.0.1:32103>.
2. In **Settings**, connect the observer with the read token. Thread and
   task state should sync.
3. Unlock the operator workspace with the operator token.
4. In **Conversations**, create a conversation in a configured workspace
   and send a message. The reply streams back and the execution is tracked
   in the ledger.

If startup fails with `Configure distinct hook/read tokens`, the hook and
read tokens are missing, identical, or shorter than 32 characters. The
same rule applies to the operator token in write mode.

### LAN or domain access to the frontend

The frontend binds loopback only. To open it through a LAN hostname or
domain (for example behind a reverse proxy), two settings must name the
same host:

1. In the frontend launch environment, allow the hostname in Vite:

   ```sh
   # Linux / Git Bash
   export BUDDY_WEB_ALLOWED_HOSTS="buddy.example.com"
   cd web
   npm run dev
   ```

   ```powershell
   # Windows PowerShell
   $env:BUDDY_WEB_ALLOWED_HOSTS = "buddy.example.com"
   cd web
   npm run dev
   ```

   The value is a comma-separated hostname list. Without it, Vite
   rejects non-localhost hosts with `Blocked request. This host ... is
   not allowed.`
2. In `buddy.toml`, add the exact browser origin for that hostname so
   the Buddy API accepts requests from it:

   ```toml
   [server]
   origins = "http://buddy.example.com:32103"
   ```

   Use the scheme, hostname and port exactly as the browser sees them
   (for HTTPS ingress, the `https://` origin without the frontend port).

`BUDDY_WEB_ALLOWED_HOSTS` only controls which `Host` headers Vite
accepts; it does not expose the frontend or the App Server on the LAN.
Keep the App Server on loopback and expose only Buddy through your
proxy.

## Optional: native CLI hooks

Hooks report native CLI activity to Buddy and, in interactive mode, open a
decision window when Codex stops. See
[Native CLI hooks](hooks.md) for setup, Observer behavior, text capture,
reliability and limitations.

- Observation: merge [hooks.example.json](../hooks.example.json) into your
  Codex hooks configuration, set `BUDDY_HOOK_TOKEN` in the Codex process
  environment, and review the commands with `/hooks`.
- Interactive Stop continuation: use
  [hooks.interactive.example.json](../hooks.interactive.example.json), set
  `stop_wait_seconds` (1–120) in `[server]` with `enable_write = true`,
  and set `BUDDY_STOP_WRITE=1` plus a matching
  `BUDDY_STOP_WAIT_SECONDS` in the CLI process environment.

Hooks fire for native CLI sessions. Turns dispatched through the App
Server do not fire configured hooks; the App Server notification stream is
the observation channel for those.

## Third-party models

`model_providers` in `[server]` is an allowlist for explicit provider and
model selection inside Buddy. Each listed ID must already be defined in
the Codex configuration (`[model_providers.<id>]`). With the native Codex
model, omit `model_providers` entirely: new threads inherit the App
Server configuration defaults.

Some third-party gateways reject Codex's standard `client_metadata`
request field. If full turns fail against such a gateway while single
requests succeed, place a stripping shim (for example RelayForge) between
Codex and the gateway and point the provider `base_url` at the shim.

## Next

- [Configuration reference](configuration.md) — every key, default and
  environment override.
- [Native CLI hooks](hooks.md) — feed native CLI activity into the web
  Observer and decide interactive Stop windows.
- [Slack decision channel](slack.md) — Stop and approval decisions from
  Slack buttons.
- [Contracts and decisions](README.md) — current behavior contracts.
