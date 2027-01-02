# Codex Buddy

Local-first control plane for Codex CLI and App Server, built with Bee-ASGI,
Python 3.14, SQLite and Vue 3. Observe execution, queue authorized input,
schedule work, coordinate independent agent threads and review their results.

## Quick start

Use Python 3.14 and an authorized Bee-ASGI wheel or package index matching [the dependency declaration](pyproject.toml).
Install the application from this checkout:

```sh
python -m pip install -e ".[test]"
```

Set distinct random `BUDDY_HOOK_TOKEN` and `BUDDY_READ_TOKEN` values of at
least 32 characters. Optionally set `BUDDY_CONFIG` to your local copy of
[config.example.toml](config.example.toml). Start one local worker:

```sh
buddy-server
```

In a separate terminal:

```sh
cd web
# Node.js >=24.19.0 <25
npm install
npm run dev
```

Open http://127.0.0.1:32103. The task workspace reads backend capabilities;
connect the observer in Settings using the observer token. To receive CLI
events, merge [hooks.example.json](hooks.example.json) into your Codex
hooks configuration, set the hook token in the Codex environment and use
`/hooks` to review the commands.

For remote CLI interaction with an existing HTTPS domain, see the
[interactive Stop contract](docs/contracts/WORKFLOW-CONTRACT.md#cli-continuation)
and [direct domain ingress](docs/contracts/OBSERVATION-CONTRACT.md#access-and-data).

## Local endpoints

| Service          | Default                  |
| ---------------- | ------------------------ |
| Codex App Server | `ws://127.0.0.1:32101`   |
| Buddy API        | `http://127.0.0.1:32102` |
| Buddy frontend   | `http://127.0.0.1:32103` |

See the [network configuration contract](docs/contracts/OBSERVATION-CONTRACT.md)
for port overrides, allowed Origins and connection diagnostics.

## Optional operator capabilities

Start a local Codex App Server:

```sh
codex app-server --listen ws://127.0.0.1:32101
```

Configure its URL and an existing dedicated thread, or authorized
read-only workspace roots, in the local TOML. For fresh independent
threads, configure named `[workspaces.<id>]` entries in the example TOML;
no preexisting thread ID is required. Optional `server.model_providers`
selects allowed Codex-configured provider IDs; discover models in the UI
before selecting a runtime for a new thread. In Conversations, create a named reusable
read-only thread, send or queue messages on that thread, and inspect its
Buddy-managed history. Pause or retire local management without deleting
the Codex history. See the [conversation contract](docs/contracts/APP-SERVER-CONTRACT.md#managed-conversation-history)
for completion policies and text capture. Explicitly enable write mode and set a separate operator token
to unlock the operator workspace. Tasks and teams use configured execution
targets and a visual workflow editor; results and review evidence are separate.
See the contracts for ownership, approval
and deployment requirements before enabling controls.

- [Static team example](examples/team-dag.json)
- [Dynamic read-only team example](examples/dynamic-team.json)
- [Documentation](docs/README.md)

Write access and text capture are disabled by default. Use a private network
and trusted TLS for remote access; do not expose App Server directly.

## Local Codex configuration builder

Run `buddy-config help` for the complete AI operator guide (available offline
from the installed package). Use `buddy-config init`, `import`, `build`,
`check`, and `apply` to
compose native Codex profiles, section-based AGENTS and model instructions
without running the Buddy server. See the
[configuration builder contract](docs/contracts/CONFIG-BUILDER-CONTRACT.md)
for editable source, catalog references, platform permission compatibility,
and explicit application.

## Development

See [engineering instructions](AGENTS.md) and [verification procedures](.github/GH-Action-README.md).
This is development software; consult the verification procedures before
relying on a particular Codex or Bee-ASGI runtime.

For a submitted team workflow, open its Workflow report in Tasks to inspect
source results and review evidence, then explicitly queue a summary on an
eligible independent thread after all sources are accepted.
