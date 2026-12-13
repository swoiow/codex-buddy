# Slack Decision Channel

The Slack channel is Buddy's remote control for the two decisions that
cannot wait until someone is at the web UI:

- **Stop window opened** — a native CLI session is waiting at Stop. The
  message offers **Continue** and **Allow stop**. Continue sends the
  fixed prompt `Continue with the current task.`; the message states this
  exactly, because a button cannot collect a free-text prompt.
- **Approval requested** — an App Server approval is pending. The message
  offers **Approve** and **Decline**, with a bounded summary (method,
  reason, command and directory where applicable). When acceptance is
  barred, only **Decline** is offered and the message says why.

Slack is a decision input, not a console: there is no free-text input, no
conversation messaging and no planning objective entry. The web UI remains
the full operator surface.

The channel is **single-node**: run it on one Buddy node. Multi-node
decision relay is not implemented, and Socket Mode distributes events
among connections, so enabling the same Slack app on two nodes can route
a button click to a node that does not own the decision.

## How it connects

Buddy dials out to Slack over Socket Mode (a WebSocket opened with the
app-level token). No public webhook endpoint is needed and Buddy keeps
its loopback bind. Outbound messages use the Slack Web API with the bot
token.

## Slack app setup

1. Create a Slack app in your workspace at
   <https://api.slack.com/apps>.
2. Enable **Socket Mode**. Create an app-level token with the
   `connections:write` scope; this is the `xapp-` token.
3. Under **OAuth & Permissions**, add the bot scope `chat:write` and
   install the app to the workspace; this yields the `xoxb-` bot token.
4. Enable **Interactivity** (Socket Mode delivers the button payloads; no
   request URL is required).
5. Create or choose a **private** channel and invite the bot to it.
   Approval summaries are visible to channel members, so membership is
   part of the security boundary.
6. Collect the IDs: channel ID (`C…`, from the channel details) and the
   user IDs (`U…`, from each member's profile) of everyone allowed to
   decide.

## Configuration

```toml
[server]
enable_write = true
# ... tokens and the rest of the server configuration

[slack]
enabled = true
node_name = "windows-main"
channel_id = "C0123456789"
allowed_users = ["U0123456789"]
bot_token = "xoxb-..."
app_token = "xapp-..."
```

- Tokens may live in the local TOML file for development convenience;
  keep the file gitignored. `BUDDY_SLACK_BOT_TOKEN` and
  `BUDDY_SLACK_APP_TOKEN` override the TOML values, so moving tokens to
  the environment for deployment is a config edit. Secrets loaded from
  TOML are named in the one startup warning described in the
  [configuration reference](configuration.md#secrets-and-the-startup-warning).
- `node_name` labels every message with its source node.
- An enabled channel requires `enable_write = true`, a node name, a
  channel, a non-empty allowlist and both tokens; startup fails closed
  otherwise. Unknown `[slack]` keys are rejected.

## Authority and security

The `allowed_users` allowlist is **operator-grade authority**: a listed
user can continue a stopped session and approve commands. Treat Slack
account security accordingly.

- The allowlist and the configured channel are checked in the service
  layer before any decision is applied. A click from anyone else, or in
  another channel, changes no state and receives a private rejection.
- Each button carries only the exact live-object identity plus its
  digest — never a prompt, command or other execution authority. The
  decision itself goes through the same interaction and approval
  services as the web UI, with the same digest binding and decide-once
  semantics.
- Keep the channel private and its membership minimal: summaries can
  include command text and working directories.

## Behavior

- **Decide once.** The first valid decision wins. Later clicks — expired
  window, already decided, decided in the web UI — receive a private
  explanation, never silence and never a second decision.
- **Outcome updates.** When a window or approval closes, by Slack click
  or anywhere else, the posted message is replaced with the outcome and
  its buttons are removed.
- **Expiry.** Messages show the decision deadline. An expired window is
  retired as expired; clicking it afterwards is answered privately.
- **Failure isolation.** Slack outages, send failures and reconnects
  never block dispatch, approvals or the Stop window itself. Ambiguous
  send failures are surfaced in logs rather than retried into duplicate
  decision messages.
- **No replay.** Windows that opened before a Buddy restart are not
  re-posted; the channel projects live decisions only.

## Limitations

- Single node only; multi-node relay is future work.
- Button decisions only; no free-text or slash-command input.
- Team and job completion notices are not sent; the channel carries
  decision windows, not status reporting.
