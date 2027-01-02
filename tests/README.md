# Verification procedures

## Unit and HTTP contract tests

The conversation history suite covers stable pagination beyond the recent jobs
window, exact-turn evidence, capture redaction, cursor isolation and HTTP
authorization. Hook tests cover conflicting observation identities; outbox
recovery distinguishes deterministic constraints from retryable or unknown
storage failures. Push restoration isolates malformed stored endpoints.

## Browser behavior tests

With Node.js >=24.19.0 <25, from web/, run `npm install`, `npm run build`,
`npx playwright install chromium`, then `npm run test:browser`.
The Chromium tests use the built UI and controlled HTTP/WebSocket fixtures.
They cover authority, read-only and offline gating, exact turn controls,
Stop continuation selection, task cancellation and reconciliation, one-shot
scheduling, static and dynamic team dependencies, approval restrictions,
provider-scoped model selection, evidence and capture policy, fact references,
immutable profile copies and stale edits, plan revision add/remove and history,
bounded AI planning with capture revocation and unsuccessful proposals, observer
controls, reusable session lifecycle, conversation pagination and scroll retention,
review of older jobs, same-thread message queueing, capture revocation, and
phone-sized conversation, task, approval, composition and revision controls.
Interactive Stop fixtures also cover authenticated live-window refresh, exact
operator decisions, replay rejection, verified context and mismatch gating,
ledger reconciliation and notification navigation. The root page defaults to Tasks; Conversations is explicitly selected.
These tests do not prove compatibility with a real Bee-ASGI or Codex runtime.

## Browser contract integration

In the authorized Bee environment, build the web client and install Chromium,
then run from `web/`:

```sh
npm run test:browser:integration
```

The test launches a real Bee-ASGI server on loopback port 32119 and the built
frontend on 32120 with an isolated temporary database and an ephemeral local
controlled Codex WebSocket peer. No deployment credentials, existing database
or real model inference are used. It exercises browser authentication, reusable
thread allocation, task dispatch, evidence and independent review, and the real
observer stream. A second scenario submits authenticated synthetic Hook events,
selects the exact predecessor in the browser, and verifies one Stop claim and
no replay through the actual HTTP endpoint. This does not execute the installed
native CLI hooks, installed Codex or real MCP acceptance.

## Live acceptance

Use an authorized Bee-ASGI wheel matching [the dependency declaration](../pyproject.toml), Python 3.14 and the installed Codex CLI.
Run the unit suite before enabling write mode. Record observed outcomes and installed versions in Plan-X rather than in this procedure.
Before App Server testing, record `codex --version` and run
`codex app-server generate-json-schema --out schemas` to check the installed protocol.

1. Local ports: start the API with `buddy-server` and Vite with `npm run dev`.
   Check /health directly and through the frontend; test both default local
   Origins, a rejected foreign Origin, and a deliberate port collision.
   Confirm custom port settings propagate to proxy, hook and Origin policy.
2. Read-only: configure distinct random hook/read tokens, start Buddy on
   loopback, run Codex CLI with the sample hooks. Confirm SessionStart,
   UserPromptSubmit, tool and Stop events; no change to Codex output.
3. Replay: disconnect the browser, execute another turn, reconnect from its
   last cursor; confirm no missing or duplicate sequence.
4. Observer isolation: disable Buddy, run a Codex turn, restart Buddy, trigger
   another hook and verify the local outbox drains. No prompt or tool arguments
   should appear with capture_text disabled.
5. App Server: generate local JSON schemas, provision a dedicated thread,
   observe a real turn, verify notification IDs/status and reconnect behavior.
6. Writes: enable operator token and enqueue two ordinary tasks. Explicitly
   authorize runtime_completed on the first only if runtime completion is
   sufficient; verify the second dispatches exactly once after matching
   completion. Confirm default manual policy blocks until review.
7. Stop: install buddy-stop separately, enqueue an exact predecessor turn,
   check one continuation only; simulate a lost response and verify uncertain.
8. Crash: stop the server during dispatch and verify that the ledger blocks
   further work until explicit reconciliation. Never repeat an ambiguous job.
9. Team: use five dedicated threads and isolated worktrees; submit the sample
   DAG, accept architecture and analysis evidence, confirm frontend/backend
   concurrency and that the auditor waits for both accepted results.
10. Fact adapters: configure a real read-only credential and tool per source,
    verify negotiated MCP protocol and digest. Confirm retrieval does not
    accept any task or store raw provider content.
11. Remote deployment: use a private network/TLS, exact Origin allowlist and
    separate credentials; verify rejected unauthorized ingress and WS.

12. Manual approval: enable approvals on a dedicated static thread; trigger
    a known benign approval request. Verify exact payload/digest, decline
    and accept-once responses, timeout, disconnect, stale request rejection,
    and continued notification/response routing during review. Never use an
    unsafe command merely to test approval.
13. Active-turn control: steer a known test turn and interrupt a second test
    turn. Verify the exact turn ID precondition and that the API acknowledgment
    does not mark runtime completion. A stale turn must be rejected.
14. Evidence: enable capture_text, complete a benign turn, read the stored
    projection, compare its digest and selected item with Codex history.
    Disable capture and verify no new text is retained. Failed turns or
    missing output must not become accepted.
15. Dynamic team: opt in to a local read-only test workspace and submit
    [the dynamic team example](../examples/dynamic-team.json) with a fresh workflow UUID. Confirm distinct
    thread IDs for both analyst steps and the audit step. Verify the join
    cannot start before both predecessor decisions are accepted. Interrupt
    provisioning to verify uncertain state and no automatic recreation.
    Check reported sandbox/approval policy on create and resume. Configure
    two named workspace roots and verify separate workflows use their exact
    selected cwd on creation, resume and turn start; reject unknown IDs and
    arbitrary paths. Repeat with no preconfigured thread ID.
16. Browser: exercise the operator workspace using the target browser or
    local CDP: reconnect the observer, inspect approval details, issue a
    deliberate control command, submit a dynamic workflow, and inspect
    runtime evidence separately from manual review. A successful Vite build
    alone does not prove these interactions.

17. Reusable session: create a named thread in a configured workspace. Wait
    for allocation, queue two benign tasks, and verify the same thread ID
    is used with its prior context after independent acceptance. Confirm
    pause/retire are blocked during queued, running, verifying, uncertain
    or evidence-pending work. Pause, restart Buddy, resume, and verify
    thread/resume uses the same ID, cwd and read-only policy with
    `excludeTurns=true`, without another thread/start or full-history hydration. Retire locally, confirm new jobs and Hook dispatch are
    rejected and native Codex history remains. Change the workspace root
    or App Server URL, and confirm reuse is blocked. Simulate lost creation
    response; no duplicate allocation may be attempted.

18. Model/provider: using the installed schema, verify model/list supports
    provider-scoped pagination and thread/start and thread/resume report model
    and modelProvider. Configure two authorized provider IDs in Buddy that
    already exist in Codex. Discover and select a model, create a named thread,
    queue a benign task and check actual inference completion. Restart Buddy,
    resume and dispatch another task with the same selection. If the catalog
    advertises reasoning efforts, choose an explicit option and check
    `turn/start.effort` on both dispatches; an omitted option leaves the runtime
    default untouched. Reject an option absent from the selected catalog. Repeat for a
    fresh task and dynamic team; test unknown provider, unavailable model,
    missing/mismatched response and changed allowlist. Discovery alone is not
    a successful inference test. No credentials or raw provider config should
    be returned to the browser.

19. Workflow report and summary: run a multi-step team with independent
    review. Check the report during preparation, runtime completion and
    partial acceptance; a summary must not be authorized until the chosen
    completion and failure policies permit delivery. Select a distinct eligible thread (for
    dynamic work, a reusable thread in the same workspace). Queue once,
    verify the same job identity on replay, confirm the handoff references
    accepted sources and identifies omitted failed/cancelled sources without
    their unaccepted runtime text, complete the summary turn
    and independently review it. Verify that a failed summary does not
    change accepted source jobs. Disable capture and check that retained
    runtime text is suppressed in the report.

20. Agent lifecycle: authorize a version-2 execution plan with two distinct
    agents and three stage assignments, including two on one agent. Choose
    distinct authorized runtime selections. Verify only two threads are
    created, the later same-agent stage waits for accepted predecessor
    evidence, and it uses the same Codex thread and model binding after
    restart. Verify provider revocation prevents affected execution and an
    ambiguous creation does not allocate a replacement thread.

21. Profile assets: save a custom role and a multi-stage team explicitly;
    confirm no runtime allocation occurs. Load a copy, change role/stage
    instructions, save a revision and verify stale edits conflict. Import
    the team into a new plan, verify fresh identities and new workspace
    and runtime authorization. Confirm an already authorized plan retains
    its copied instructions after asset revision. Verify restart persistence
    and operator-only access; no actual inference is needed for asset CRUD.

22. AI planning: enable runtime text capture, create an idle dedicated reusable
    planner thread in an authorized workspace, choose a small agent/stage budget
    and optionally reference saved profile revisions. Generate a proposal;
    confirm only one planner turn is dispatched and no team workflow is created.
    Verify the installed runtime returns a complete final-answer JSON item.
    Import, edit, preview and explicitly authorize the resulting plan. Repeat
    with invalid JSON, over-budget graph, interrupted turn and capture disabled.
    No invalid output may dispatch a team; fixture tests do not verify inference.

23. Evidence-driven revision: hold an executing version-2 workflow before
    accepting its first completed stage; verify new dispatches remain held
    after acceptance and restart. Revise only never-dispatched stages,
    add or remove a future stage, check immutable evidence/history and
    reject stale revision or reuse of removed stage ID. Authorize while held,
    explicitly resume, verify the effective report and actual thread reuse.
    Never rewrite uncertain or failed runtime history.

24. Native composition and terminal delivery: use a disposable configured
    workspace and an installed Codex with known sandbox/approval settings.
    Authorize a plan with independent agents, a runtime-completed stage,
    a manual decision gate and an explicitly selected failure policy. Confirm
    thread/start, thread/resume and turn/start do not override native permissions;
    when testing optional native permission provenance, enable the setting
    and compare the live operator snapshot with the returned profile ID and
    optional parent on create and resume. Missing provenance is unknown,
    not a permission change; disconnect removes the live observation.
    trigger a benign approval, verify it waits for the authenticated operator,
    and verify independent work can continue. Repeat with each failure policy,
    preserving running work and reporting only accepted results with omitted
    source IDs; confirm settled allocations release Buddy capacity. Verify old
    plans and reusable sessions retain their original restricted posture.
    Run a real Plan-X and GAD-MEM MCP retrieval through the installed runtime
    using non-sensitive test data; check actual results reach the consuming
    agent and final summary. Record installed version, real tool-call evidence
    and observed outcome separately from controlled WS/browser fixtures.

25. Creator connection and binding recovery: use a fresh local database and
    an installed Codex App Server. Create a team with a root and a
    dependency-waiting member; ensure the first turn uses the original
    connection, not a synthetic warm-up turn. With the first member still
    executing, stop Buddy or disconnect the waiting member before its first
    turn. Verify that a native missing-rollout rejection preserves the
    original binding and queued jobs, stops repeating resume, and projects
    the recovery blockage. Explicitly cancel the affected queued work to
    release capacity according to the selected failure policy; never
    automatically recreate the thread. Repeat with an existing usable
    thread and confirm same-thread recovery. Change the App Server endpoint
    in an isolated deployment and confirm the old binding is not dispatched.
    Migration from old rows with unknown runtime identity preserves history
    but blocks execution until separately reconciled.

26. Interactive CLI and mobile notification: use the interactive hooks example
    with one Stop handler, opt in to the bounded wait and connect through the
    configured HTTPS origin. On an iPhone Home Screen installation, register
    Web Push and verify a real CLI Stop notification. Test both cold and warm
    notification opens: Tasks is the default and operator authorization is
    required before a decision. Continue once with a benign instruction; verify
    native delivery independently and reconcile the uncertain ledger claim.
    Repeat for explicit Stop, timeout, peer disconnect and replay; no closed
    window may authorize work. Verify App Server Conversations still queues
    messages on its own managed thread. Disable notification or interactive
    configuration and verify the corresponding capability is unavailable.
