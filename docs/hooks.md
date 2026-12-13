# Native CLI Hooks

Hooks connect a native Codex CLI session to Buddy. In observation mode,
Buddy records bounded lifecycle metadata from the CLI and streams it to
the web **Observer** view. In interactive Stop mode, Buddy can also hold a
native Stop briefly while an operator chooses whether Codex continues.

Hooks are optional. Buddy-dispatched App Server work does not need them;
it is observed through the App Server notification stream instead.

## How information reaches the web UI

```text
Native Codex CLI
  -> buddy-hook (or buddy-stop for interactive Stop)
  -> POST /api/v1/hooks (or /api/v1/stop), authenticated with the hook token
  -> committed event ledger
  -> /ws/v1/events, authenticated with the read token
  -> web Observer view
```

`buddy-hook` first projects the native payload onto Buddy's permitted
event fields and writes that projection to a local outbox. It then posts
the event to Buddy and removes the outbox record only after Buddy returns
the committed ledger sequence number. The server validates the envelope
again before appending it. The browser receives committed events in
sequence order; it does not connect to the CLI or the hook process
directly.

The same event stream also carries App Server and Buddy events. The
Observer view can filter by session and search by event kind. It displays
the latest 200 matching rows from a browser buffer of at most 5,000
events.

## Observation setup

### 1. Start Buddy and connect the observer

Start `buddy-server` and the frontend as described in the
[Quickstart](quickstart.md). Open the web UI, go to **Settings**, and
connect the observer with the **read token**. The read token is separate
from the hook token: the hook token writes observations into Buddy, while
the read token lets the browser read the committed event stream.

### 2. Merge the hook commands into Codex

Merge the `hooks` object from
[hooks.example.json](../hooks.example.json) into the Codex hooks
configuration that Codex loads for the user or project. Merge it with any
hooks already present rather than replacing the whole configuration. The
example registers `buddy-hook` for every observation event with a
three-second native hook timeout.

`buddy-hook` is installed with the Buddy Python package and must be on
the `PATH` inherited by the Codex process. After editing the
configuration, start Codex and use `/hooks` to review the registered
commands before relying on them.

### 3. Give the CLI process the hook token

Set `BUDDY_HOOK_TOKEN` in the environment of the process that launches
Codex. Hook subprocesses inherit that environment. The value must match
the server's `hook_token`, be at least 32 characters, and differ from the
read and operator tokens.

Linux or Git Bash:

```sh
export BUDDY_HOOK_TOKEN="<the-server-hook-token>"
codex
```

Windows PowerShell:

```powershell
$env:BUDDY_HOOK_TOKEN = "<the-server-hook-token>"
echo $env:BUDDY_HOOK_TOKEN
codex
```

In PowerShell, both setting and reading an environment variable require
the `$env:` prefix. `$BUDDY_HOOK_TOKEN` without `env:` is an unrelated
PowerShell variable. Environment variables also live only in the window
that set them, so set the token in the same window that launches Codex.

By default, hooks post to `http://127.0.0.1:32102`. If Buddy uses a
different API port, set the same `BUDDY_API_PORT` in the CLI environment,
or set `BUDDY_URL` to the explicit Buddy API base URL. Plain HTTP is
accepted only on loopback; use HTTPS for a non-loopback destination.
Redirects are refused so the bearer token cannot be forwarded to another
origin.

### 4. Verify

Start a new native CLI session and run a short turn, then open
**Observer** in the web UI. That sequence typically produces
`SessionStart`, `UserPromptSubmit`, any `PreToolUse` / `PostToolUse`
pair, and `Stop`. Filter by the session ID
or search for an event kind to isolate the CLI session from App Server
and Buddy events.

If nothing arrives, check these in order:

1. The observer is connected in **Settings** with the read token.
2. `/hooks` shows the `buddy-hook` commands.
3. `buddy-hook` is on the `PATH` inherited by Codex.
4. `BUDDY_HOOK_TOKEN` in the CLI environment matches the server
   `hook_token`.
5. The hook destination reaches the Buddy API (`BUDDY_API_PORT` or
   `BUDDY_URL`).

## Events shown in Observer

The supplied example registers these native events:

| Event | Meaning in the stream |
| --- | --- |
| `SessionStart` | A native CLI session started. |
| `SessionEnd` | A native CLI session ended. |
| `UserPromptSubmit` | The user submitted a prompt. |
| `PreToolUse` | A tool call is about to run. |
| `PostToolUse` | A tool call finished. |
| `SubagentStart` | A subagent started. |
| `SubagentStop` | A subagent stopped. |
| `Stop` | Codex reached a stopping point. |
| `Interrupt` | The turn was interrupted. |
| `PermissionRequest` | Codex requested permission. This event is an observation; `buddy-hook` does not grant or deny it. |
| `PreCompact` | Context compaction is about to run. |
| `PostCompact` | Context compaction finished. |

Each Observer row shows the event kind, committed sequence number and
time, session ID, turn ID when present, and a status, tool name or agent
type when one is available. Buddy may also retain bounded agent ID and
model metadata from the payload.

Hook projection is deliberately narrow. Buddy does not project tool
arguments, tool outputs, environment values, transcript paths or working
directories from hook payloads. Metadata strings are bounded to 256
characters.

### Text capture

Text capture is off by default and requires opt-in on **both** sides:

- Set `BUDDY_CAPTURE_TEXT=1` in the CLI process environment so
  `buddy-hook` includes text fields in its projection.
- Set `capture_text = true` in Buddy's `[server]` configuration (or
  `BUDDY_CAPTURE_TEXT` in the server environment) so the server retains
  them.

If either side is off, prompt and assistant text are stripped. When both
are on, Buddy retains at most 16,000 characters of each supported text
field: `prompt`, `last_assistant_message` and `delta` when the native
payload supplies them.

The Observer view renders captured text only when the operator snapshot
positively confirms that server capture is enabled. An observer-only
browser session therefore shows metadata even if text was captured.
Captured text is stored in the Buddy database and may contain secrets;
protect both the database and the hook outbox accordingly.

## Interactive Stop continuation

Interactive mode turns a native Stop into a bounded decision window. It
requires write mode and does not require the App Server.

### Setup

1. Use
   [hooks.interactive.example.json](../hooks.interactive.example.json)
   instead of the observation example. It keeps `buddy-hook` for the
   other events and registers `buddy-stop` as the only `Stop` command,
   with a 130-second native timeout. Only one command should own the
   `Stop` event.
2. Configure the server with write mode and a positive wait:

   ```toml
   [server]
   enable_write = true
   stop_wait_seconds = 60
   ```

   `stop_wait_seconds` accepts 0–120. `0` disables the live wait; a
   positive value requires `enable_write = true`.
3. Set the matching values in the CLI process environment:

   ```sh
   export BUDDY_HOOK_TOKEN="<the-server-hook-token>"
   export BUDDY_STOP_WRITE=1
   export BUDDY_STOP_WAIT_SECONDS=60
   codex
   ```

   ```powershell
   $env:BUDDY_HOOK_TOKEN = "<the-server-hook-token>"
   $env:BUDDY_STOP_WRITE = "1"
   $env:BUDDY_STOP_WAIT_SECONDS = "60"
   codex
   ```

The effective wait is the lesser of the CLI's declared wait and the
server's configured maximum. The 130-second native hook timeout leaves
room for the 120-second maximum wait plus HTTP allowance.

### Deciding in web or Slack

When an eligible native session stops, Buddy first claims any already
authorized work queued for that exact session and predecessor turn. If
no such work wins and the Stop observation is fresh and eligible, a live
window opens in the web UI's Stop interaction panel. The panel shows the
session and turn, the remaining time, and the captured last assistant
message when text capture is enabled and its digest verifies. Enter the
next instruction and choose **Continue**, or choose **Allow stop**.

If the [Slack decision channel](slack.md) is enabled, the same window is
also posted to Slack with **Continue** and **Allow stop** buttons. Slack
Continue sends the fixed prompt `Continue with the current task.`,
because a button cannot collect free text. Web and Slack use the same
decision service.

Decisions are decide-once: the first valid decision wins, and later
attempts are rejected as no longer active. If the window expires, the
CLI disconnects, or Buddy restarts, the live authority is gone and
native Stop is allowed. Windows are process-local and are not restored
after a restart. A decision is recorded before native delivery is
proven, so a claimed continuation remains subject to the ledger's
uncertain-execution rules; see the
[workflow contract](contracts/WORKFLOW-CONTRACT.md#cli-continuation).

### Recursion guard

When Codex reports `stop_hook_active = true`, the session has already
been continued by a Stop hook. Buddy records the observation and allows
the native Stop; it does not open another window or recursively continue
the session. The same observe-and-allow behavior applies when
`BUDDY_STOP_WRITE` is not `1`.

An idle CLI cannot be awakened by this mechanism. Interactive Stop only
answers a Stop that the native CLI has already reached.

## Reliability and failure behavior

Observation delivery is best-effort with local recovery, not guaranteed
delivery:

- `buddy-hook` writes the projected event to the outbox before posting
  it. The default outbox is `~/.codex-buddy/outbox`; `BUDDY_OUTBOX`
  overrides it.
- A successful post returns the committed sequence number, and only then
  is the outbox record removed.
- If delivery fails, the record remains. Later hook invocations replay
  pending records in bounded batches, isolating failures per event.
- With `drain_outbox = true`, Buddy also runs a supervised drainer over
  the shared outbox. Use this only when Buddy and the CLI share the same
  trusted account and the same `BUDDY_OUTBOX` directory.
- Malformed pending records and deterministic persistence failures are
  quarantined with an `.invalid` suffix. Transient failures keep the
  original record for a later scan.
- Recovery revalidates observations and applies the current capture
  policy. It never replays a Stop decision.

The hook commands are designed to fail open for the native caller.
`buddy-hook` emits no control output; on transport, validation or
unexpected failure it prints a short diagnostic to stderr without the raw
payload or credential and returns without steering Codex. `buddy-stop`
emits exactly one JSON decision; known failures and unexpected faults
allow the native Stop rather than emitting an unverified continuation.
An ordinary observation HTTP request has a 0.5-second transport timeout,
inside the example's three-second native hook timeout.

For an interactive Stop, the observation is held outside the replay
queue while the request is in flight. If the request fails or is
abandoned, only the observation is released for later recovery. The
control request is never replayed.

## Authority and limitations

- **Native CLI only.** Configured hooks fire for native CLI sessions.
  Turns dispatched through the App Server do not fire configured hooks
  (verified against Codex 0.164 and 0.177.1). Buddy-dispatched work is
  observed through App Server notifications, evidence and the ledger.
- **Hook token scope.** The hook token authorizes hook observation
  ingress and Stop signals. It is not read authority and not operator
  authority: it cannot read the Observer stream, dispatch work, approve
  commands or decide a Stop window. A Stop signal can claim work that an
  operator already authorized for that exact predecessor turn, or open a
  window for an operator decision; it cannot create that authorization.
- **One Stop owner.** Do not register both `buddy-hook` and `buddy-stop`
  for `Stop`. Use the observation example or the interactive example.
- **Managed sessions are observe-only at Stop.** Sessions owned or
  provisioned by Buddy do not open native interactive windows; their
  Stop observation is recorded and native Stop is allowed.
- **Bounded windows.** At most one live window per session and 32
  overall are admitted. A window also requires prior hook evidence for
  the session and a fresh, timezone-aware Stop timestamp.
- **No transcript channel.** Hooks report lifecycle metadata and, with
  dual opt-in, bounded prompt/assistant text. They are not a substitute
  for the Codex transcript or rollout history.

## Related documents

- [Quickstart](quickstart.md) — install, configure and start Buddy.
- [Configuration reference](configuration.md#hook-process-environment) —
  hook-process environment variables and server keys.
- [Slack decision channel](slack.md) — decide Stop windows from Slack.
- [Configuration and observation contract](contracts/OBSERVATION-CONTRACT.md)
  — ingress, outbox and Observer stream semantics.
- [Workflow contract](contracts/WORKFLOW-CONTRACT.md#cli-continuation) —
  CLI continuation and interactive Stop semantics.
