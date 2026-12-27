import { expect, test, type Page } from "@playwright/test";
import type {
  Job,
  NewJob,
  WorkflowManifest,
  TeamWorkflow,
  ApprovalRequest,
  ManagedSession,
  ExecutionPlan,
  Profile,
  ProfileSave,
  PlanningRequest,
  PlanningResult,
  RevisionState,
  RevisionRequest,
  RevisionSnapshot,
  StopInteraction,
} from "../../src/types/operator";

const credential = "fixture-operator";
const now = "2026-12-04T18:00:00Z";
const approval: ApprovalRequest = {
  id: "fixture-approval",
  method: "item/commandExecution/requestApproval",
  thread_id: "primary-thread",
  turn_id: "fixture-turn",
  digest: "a".repeat(64),
  params: { command: "echo fixture", cwd: "/fixture" },
  expires_in: 90,
  allowed_decisions: ["accept", "decline"],
  accept_error: null,
};
function jobFrom(body: NewJob): Job {
  return {
    ...body,
    state: "queued",
    turn: null,
    evidence: null,
    workflow: null,
    dependencies: JSON.stringify(body.depends_on ?? []),
    due: body.due ?? now,
    created: now,
    after_turn: body.after_turn ?? null,
    completion_policy: body.completion_policy ?? "manual",
  };
}
async function fixture(page: Page, mode: "read-only" | "write-enabled" = "write-enabled") {
  const model = {
    mode,
    jobs: [] as Job[],
    workflows: [] as TeamWorkflow[],
    requests: [] as string[],
    submissions: [] as NewJob[],
    teams: [] as WorkflowManifest[],
    reviews: [] as { id: string; decision: string; evidence: string }[],
    approvals: [approval],
    decisions: [] as object[],
    failNextSubmission: false,
    hookEnabled: true,
    interactiveEnabled: false,
    stopInteractions: [] as StopInteraction[],
    stopDecisions: [] as { id: string; action: string; prompt?: string }[],
    activeTurn: null as string | null,
    controls: [] as object[],
    rejectControl: false,
    rejectApproval: false,
    authorized: true,
    offline: false,
    captureText: true,
    truncatedEvidence: false,
    factProviders: [] as { name: string; tool: string }[],
    factRequests: [] as object[],
    failFact: false,
    staticThreads: true,
    compositionEnabled: false,
    profilesEnabled: false,
    planningEnabled: false,
    planningCapabilityOverride: false,
    revisionsEnabled: false,
    revision: null as RevisionState | null,
    revisionHistory: new Map<number, RevisionSnapshot>(),
    revisionRequests: [] as RevisionRequest[],
    revisionControls: [] as string[],
    planning: [] as PlanningResult[],
    planningRequests: [] as PlanningRequest[],
    profiles: [] as Profile[],
    profileHistory: new Map<string, Profile>(),
    profileSaves: [] as ProfileSave[],
    plans: [] as ExecutionPlan[],
    reportsEnabled: false,
    summaryRequests: [] as { session: string }[],
    reportPolicy: null as ExecutionPlan["failure_policy"] | null,
    summaryAvailable: true,
    modelsEnabled: false,
    discoveries: [] as (string | null)[],
    rejectDiscovery: false,
    sessions: [] as ManagedSession[],
    codexHealth: null as null | {
      version: string | null;
      platform_os: string | null;
      verified: boolean | null;
      level: string | null;
    },
    creations: [] as object[],
    lifecycle: [] as string[],
    prunes: [] as object[],
  };
  await page.route("**/health", (route) =>
    model.offline
      ? route.abort("failed")
      : route.fulfill({
          json: {
            status: "ok",
            mode: model.mode,
            managed_threads: ["primary-thread"],
            codex: model.codexHealth,
          },
        }),
  );
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.slice("/api/v1/".length);
    model.requests.push(request.method() + " " + path);
    if (model.mode === "read-only") return route.fulfill({ status: 403, json: {} });
    if (!model.authorized || request.headers().authorization !== "Bearer " + credential)
      return route.fulfill({ status: 401, json: {} });
    const body = request.method() === "POST" ? request.postDataJSON() : null;
    if (path === "capabilities")
      return route.fulfill({
        json: {
          contract: 1,
          features: {
            static_jobs: model.staticThreads,
            hook_continuation: model.hookEnabled,
            interactive_stop: model.interactiveEnabled,
            static_teams: model.staticThreads,
            dynamic_teams: true,
            manual_composition: model.compositionEnabled,
            agent_lifecycle: model.compositionEnabled,
            profile_assets: model.profilesEnabled,
            ai_planning:
              model.planningEnabled && (model.captureText || model.planningCapabilityOverride),
            plan_revisions: model.revisionsEnabled,
            manual_approvals: true,
            runtime_text: model.captureText,
            facts: model.factProviders.length > 0,
            model_selection: model.modelsEnabled,
            provider_selection: model.modelsEnabled,
            reusable_threads: true,
            schedule_editing: false,
            automatic_summary: false,
            workflow_reports: model.reportsEnabled,
            summary_jobs: model.reportsEnabled,
          },
          model_providers: model.modelsEnabled ? ["local-a", "local-b"] : [],
          workspaces: [
            { id: "alpha", label: "Alpha workspace", policy: "read-only" },
            { id: "beta", label: "Beta workspace", policy: "read-only" },
          ],
        },
      });
    if (path === "models/discover") {
      model.discoveries.push(body.provider);
      if (model.rejectDiscovery) return route.fulfill({ status: 502, json: {} });
      const id = body.provider === "local-b" ? "model-b" : "model-a";
      return route.fulfill({
        json: {
          provider: body.provider,
          models: [
            {
              model: id,
              label: id,
              default: true,
              efforts: ["low", "high"],
              default_effort: "low",
            },
          ],
        },
      });
    }
    if (path === "sessions" && body) {
      model.creations.push(body);
      const item: ManagedSession = {
        ...body,
        thread_id: null,
        state: "queued",
        created: now,
        updated: now,
        available: false,
        configuration_available: true,
        connected: false,
        busy: false,
        can_pause: false,
        can_resume: false,
        can_retire: true,
      };
      model.sessions.unshift(item);
      return route.fulfill({ json: item });
    }
    if (path === "sessions")
      return route.fulfill({
        json: {
          sessions: model.sessions.map((item) => {
            const idle = !model.jobs.some(
              (job) =>
                job.session === item.thread_id &&
                !["accepted", "failed", "cancelled"].includes(job.state),
            );
            const recoverable = item.configuration_available && !item.recovery_error;
            return {
              ...item,
              available: item.state === "ready" && recoverable,
              can_pause: item.state === "ready" && idle,
              can_resume: item.state === "paused" && idle && recoverable,
              can_retire: ["queued", "ready", "paused"].includes(item.state) && idle,
              can_prune: item.state === "ready" && idle && recoverable && !!item.thread_id,
            };
          }),
        },
      });
    if (path.startsWith("sessions/") && path.endsWith("/history")) {
      const session = model.sessions.find((item) => item.id === path.split("/")[1]);
      if (!session) return route.fulfill({ status: 404, json: {} });
      const all = model.jobs
        .filter((job) => job.session === session.thread_id && job.kind !== "superseded")
        .sort((a, b) => a.created.localeCompare(b.created) || a.id.localeCompare(b.id));
      const query = new URL(request.url()).searchParams;
      const end = query.has("cursor") ? Number(query.get("cursor")) : all.length;
      const start = Math.max(0, end - Number(query.get("limit") ?? 30));
      return route.fulfill({
        json: {
          session_id: session.id,
          thread_id: session.thread_id,
          capture_text: model.captureText,
          entries: all.slice(start, end).map((job) => ({
            job,
            runtime: job.turn
              ? {
                  thread_id: job.session,
                  turn_id: job.turn,
                  turn_status: "completed",
                  state: "complete",
                  selection: "final_answer",
                  text: model.captureText ? "Fixture result " + job.id : null,
                  digest: "b".repeat(64),
                  truncated: false,
                }
              : null,
          })),
          next_cursor: start ? String(start) : null,
        },
      });
    }
    if (path.startsWith("sessions/") && path.endsWith("/prune/preview")) {
      const item = model.sessions.find((session) => session.id === path.split("/")[1])!;
      return route.fulfill({
        json: {
          session_id: item.id,
          source_thread_id: item.thread_id,
          keep_turns: 10,
          estimate_method: "response-item chars/4",
          turns_total: 13,
          turns_pruned: 3,
          tool_pairs_removed: 3,
          reasoning_removed: 3,
          commentary_removed: 3,
          records_before: 100,
          records_after: 70,
          estimated_tokens_before: 9000,
          estimated_tokens_after: 3000,
        },
      });
    }
    if (path.startsWith("sessions/") && path.endsWith("/prune")) {
      const item = model.sessions.find((session) => session.id === path.split("/")[1])!;
      model.prunes.push(body);
      const source = item.thread_id;
      item.thread_id = "pruned-thread";
      return route.fulfill({
        json: {
          session_id: item.id,
          source_thread_id: source,
          new_thread_id: "pruned-thread",
          keep_turns: 10,
          estimate_method: "response-item chars/4",
          turns_total: 13,
          turns_pruned: 3,
          tool_pairs_removed: 3,
          reasoning_removed: 3,
          commentary_removed: 3,
          records_before: 100,
          records_after: 70,
          estimated_tokens_before: 9000,
          estimated_tokens_after: 3000,
        },
      });
    }
    if (path.startsWith("sessions/") && path.endsWith("/lifecycle")) {
      const item = model.sessions.find((session) => session.id === path.split("/")[1])!;
      model.lifecycle.push(body.action);
      item.state =
        body.action === "pause" ? "paused" : body.action === "resume" ? "ready" : "retired";
      return route.fulfill({ json: item });
    }
    if (path === "threads" && !model.staticThreads)
      return route.fulfill({
        json: {
          threads: [],
          configured_threads: [],
          default_thread: null,
          role_threads: {},
          capture_text: true,
          approvals_enabled: true,
        },
      });
    if (path === "threads")
      return route.fulfill({
        json: {
          threads: [
            {
              thread_id: "primary-thread",
              busy: Boolean(model.activeTurn),
              active_turn: model.activeTurn,
            },
          ],
          configured_threads: [
            "primary-thread",
            "architect-thread",
            "analyst-thread",
            "backend-thread",
            "frontend-thread",
            "auditor-thread",
          ],
          default_thread: "primary-thread",
          role_threads: {
            architect: "architect-thread",
            analyst: "analyst-thread",
            backend: "backend-thread",
            frontend: "frontend-thread",
            auditor: "auditor-thread",
          },
          capture_text: model.captureText,
          approvals_enabled: true,
        },
      });
    if (path === "stop/interactions")
      return route.fulfill({ json: { interactions: model.stopInteractions } });
    if (path === "stop/decide") {
      const target = model.stopInteractions.find((item) => item.id === body.id);
      if (!target || Date.parse(target.expires_at) <= Date.now())
        return route.fulfill({ status: 409, json: {} });
      model.stopDecisions.push(body);
      model.stopInteractions = model.stopInteractions.filter((item) => item.id !== body.id);
      if (body.action === "continue") {
        model.jobs.unshift({
          ...jobFrom({
            id: "fixture-hook-claim",
            session: target.session_id,
            transport: "hook",
            role: "operator",
            after_turn: target.turn_id,
            prompt: body.prompt,
          }),
          state: "uncertain",
        });
      }
      return route.fulfill({ json: { status: "decision_recorded" } });
    }
    if (path === "jobs" && body) {
      model.submissions.push(body);
      const job = jobFrom(body);
      model.jobs.unshift(job);
      if (model.failNextSubmission) {
        model.failNextSubmission = false;
        return route.abort("failed");
      }
      return route.fulfill({ json: job });
    }
    if (path === "jobs") return route.fulfill({ json: { jobs: model.jobs } });
    if (path.startsWith("jobs/") && path.endsWith("/review")) {
      const id = path.split("/")[1],
        job = model.jobs.find((item) => item.id === id)!;
      model.reviews.push({ id, ...body });
      job.state = body.decision;
      job.evidence = body.evidence;
      return route.fulfill({ json: job });
    }
    if (path === "facts") return route.fulfill({ json: { providers: model.factProviders } });
    if (path.startsWith("facts/")) {
      model.factRequests.push({
        provider: path.split("/")[1],
        arguments: body,
      });
      if (model.failFact) return route.fulfill({ status: 502, json: {} });
      return route.fulfill({
        json: {
          provider: path.split("/")[1],
          tool: "query",
          sha256: "c".repeat(64),
          retrieved_at: now,
          data: { text: ["fixture evidence"] },
        },
      });
    }
    if (path === "approvals")
      return route.fulfill({ json: { pending: model.approvals, history: [] } });
    if (path === "approvals/decide") {
      model.decisions.push(body);
      if (model.rejectApproval) return route.fulfill({ status: 409, json: {} });
      model.approvals = [];
      return route.fulfill({ json: { status: "decision_recorded" } });
    }
    if (path === "profiles" && body) {
      const current = model.profiles.find((item) => item.id === body.id);
      if ((current?.revision ?? 0) !== body.expected_revision)
        return route.fulfill({ status: 409, json: {} });
      model.profileSaves.push(body);
      const saved = {
        id: body.id,
        kind: body.kind,
        name: body.name,
        content: body.content,
        revision: body.expected_revision + 1,
        updated: now,
      } as Profile;
      model.profiles = model.profiles.filter((item) => item.id !== saved.id);
      model.profiles.push(saved);
      model.profileHistory.set(saved.id + ":" + saved.revision, saved);
      return route.fulfill({ json: saved });
    }
    if (path === "profiles")
      return route.fulfill({
        json: { profiles: model.profiles.map(({ content, ...meta }) => meta) },
      });
    if (path.startsWith("profiles/")) {
      const parts = path.split("/");
      const item =
        parts[2] === "revisions"
          ? model.profileHistory.get(parts[1] + ":" + parts[3])
          : model.profiles.find((profile) => profile.id === parts[1]);
      return item ? route.fulfill({ json: item }) : route.fulfill({ status: 404, json: {} });
    }
    if (path === "planning" && body) {
      model.planningRequests.push(body);
      const item: PlanningResult = {
        request: body,
        state: "queued",
        proposal: null,
        digest: null,
      };
      model.planning.push(item);
      return route.fulfill({ json: item });
    }
    if (path === "planning") return route.fulfill({ json: { requests: model.planningRequests } });
    if (path.startsWith("planning/")) {
      const item = model.planning.find((item) => item.request.id === path.split("/")[1]);
      return item ? route.fulfill({ json: item }) : route.fulfill({ status: 404, json: {} });
    }
    if (path.startsWith("plans/") && path.includes("/revision")) {
      const state = model.revision;
      if (!state || state.plan.id !== path.split("/")[1])
        return route.fulfill({ status: 409, json: {} });
      if (path.includes("/revisions/")) {
        const snapshot = model.revisionHistory.get(Number(path.split("/").at(-1)));
        return snapshot
          ? route.fulfill({ json: snapshot })
          : route.fulfill({ status: 404, json: {} });
      }
      if (path.endsWith("/control")) {
        if (state.revision !== body.expected_revision)
          return route.fulfill({ status: 409, json: {} });
        model.revisionControls.push(body.action);
        state.held = body.action === "hold";
        state.can_revise = state.held;
        state.can_resume = state.held;
        model.workflows[0].held = state.held;
        return route.fulfill({ json: state });
      }
      if (body) {
        if (
          !state.held ||
          state.revision !== body.expected_revision ||
          state.boundary !== body.boundary
        )
          return route.fulfill({ status: 409, json: {} });
        model.revisionRequests.push(body);
        state.plan = { ...state.plan, assignments: body.assignments };
        state.revision++;
        state.boundary = "next-boundary";
        state.history.push({
          revision: state.revision,
          created: now,
          reason: body.reason,
        });
        model.revisionHistory.set(state.revision, {
          revision: state.revision,
          plan: state.plan,
          request: body,
          evidence: [],
        });
        model.workflows[0].plan_revision = state.revision;
      }
      return route.fulfill({ json: state });
    }
    if (path === "plans" && body) {
      model.plans.push(body);
      const workflow: TeamWorkflow = {
        id: body.id,
        workspace_id: body.workspace_id,
        execution_mode: "native",
        state: "queued",
        threads: body.assignments.map((item: { id: string }) => ({
          step: item.id,
          state: "queued",
          thread_id: null,
        })),
      };
      model.workflows.unshift(workflow);
      return route.fulfill({ json: workflow });
    }
    if (path === "teams/dynamic" && body) {
      model.teams.push(body);
      const workflow: TeamWorkflow = {
        id: body.id,
        workspace_id: body.workspace_id,
        selection: body.selection,
        state: "queued",
        threads: body.steps.map((step: { id: string }) => ({
          step: step.id,
          state: "queued",
          thread_id: null,
        })),
      };
      model.workflows.unshift(workflow);
      return route.fulfill({ json: workflow });
    }
    if (path === "teams/dynamic")
      return route.fulfill({
        json: { enabled: true, workflows: model.workflows },
      });
    if (path === "teams" && body) {
      model.teams.push(body);
      const jobs: Job[] = body.steps.map(
        (step: { id: string; role: Job["role"]; prompt: string }) => ({
          ...jobFrom({
            id: step.id,
            session: step.role + "-thread",
            transport: "app-server",
            role: step.role,
            prompt: step.prompt,
          }),
          workflow: body.id,
        }),
      );
      model.jobs.unshift(...jobs);
      return route.fulfill({ json: { jobs } });
    }
    if (path.startsWith("workflows/")) {
      const workflow = path.split("/")[1];
      const sources = model.jobs.filter(
        (job) => job.workflow === workflow && job.kind !== "summary",
      );
      const summary = model.jobs.find((job) => job.workflow === workflow && job.kind === "summary");
      const accepted = sources.length > 0 && sources.every((job) => job.state === "accepted");
      const partial = Boolean(
        model.reportPolicy &&
        sources.some((job) => job.state === "accepted") &&
        sources.some((job) => ["failed", "cancelled"].includes(job.state)) &&
        sources.every((job) => ["accepted", "failed", "cancelled"].includes(job.state)),
      );
      const canSummarize = (accepted || partial) && !summary && model.summaryAvailable;
      const entry = (job: Job) => ({
        job,
        dependencies: JSON.parse(job.dependencies),
        unaccepted_dependencies: JSON.parse(job.dependencies).filter(
          (id: string) => !sources.some((item) => item.id === id && item.state === "accepted"),
        ),
        runtime: null,
      });
      if (path.endsWith("/summary")) {
        if (!canSummarize || body.session !== "primary-thread")
          return route.fulfill({ status: 409, json: {} });
        model.summaryRequests.push(body);
        const job: Job = {
          ...jobFrom({
            id: "summary-fixture",
            session: body.session,
            transport: "app-server",
            role: "operator",
            prompt: "Synthesize",
            depends_on: sources.filter((item) => item.state === "accepted").map((item) => item.id),
          }),
          workflow,
          kind: "summary",
        };
        model.jobs.unshift(job);
        return route.fulfill({ json: job });
      }
      const counts: Record<string, number> = {};
      for (const job of sources) counts[job.state] = (counts[job.state] ?? 0) + 1;
      return route.fulfill({
        json: {
          workflow_id: workflow,
          source_state: partial
            ? "partial"
            : accepted
              ? sources.some((job) => job.completion_policy === "runtime_completed")
                ? "completed"
                : "accepted"
              : "verifying",
          source_counts: counts,
          source_total: sources.length,
          failure_policy: model.reportPolicy,
          preparation: model.workflows.find((item) => item.id === workflow) ?? null,
          sources: sources.map(entry),
          summary: summary ? entry(summary) : null,
          summary_targets: canSummarize
            ? [{ session: "primary-thread", label: "Independent summary" }]
            : [],
          can_summarize: canSummarize,
        },
      });
    }
    if (path === "turns/control") {
      model.controls.push(body);
      if (
        model.rejectControl ||
        body.thread_id !== "primary-thread" ||
        body.turn_id !== model.activeTurn
      )
        return route.fulfill({ status: 409, json: {} });
      return route.fulfill({ json: { status: "acknowledged" } });
    }
    if (path === "turns/evidence")
      return route.fulfill({
        json: {
          thread_id: body.thread_id,
          turn_id: body.turn_id,
          turn_status: "completed",
          state: "complete",
          selection: "final_answer",
          text: "Fixture assistant result. Tests still require independent review.",
          digest: "b".repeat(64),
          truncated: model.truncatedEvidence,
        },
      });
    return route.fulfill({ status: 404, json: {} });
  });
  return model;
}
async function unlock(page: Page) {
  await page.getByTestId("operator-token").fill(credential);
  await page.getByTestId("operator-unlock").click();
  await page.getByTestId("nav-tasks").click();
  await expect(page.getByTestId("task-composer")).toBeVisible();
}

function chatSession(): ManagedSession {
  return {
    id: "chat",
    name: "Fixture conversation",
    workspace_id: "alpha",
    thread_id: "primary-thread",
    state: "ready",
    created: now,
    updated: now,
    available: true,
    configuration_available: true,
    connected: true,
    busy: false,
    can_pause: true,
    can_resume: false,
    can_retire: true,
  };
}

test("conversation pages older work, preserves reading position and hides captured output on revocation", async ({
  page,
}) => {
  const model = await fixture(page);
  model.sessions.push(chatSession());
  model.sessions.push({
    ...chatSession(),
    id: "chat-b",
    name: "Second conversation",
    thread_id: "secondary-thread",
  });
  for (let index = 0; index < 65; index++) {
    model.jobs.push({
      ...jobFrom({
        id: "history-" + index,
        session: "primary-thread",
        transport: "app-server",
        role: "operator",
        prompt: "Fixture message " + index,
      }),
      created: new Date(Date.UTC(2026, 11, 1, 0, index)).toISOString(),
      state: "accepted",
      turn: "turn-" + index,
    });
  }
  await page.goto("/");
  await page.getByTestId("operator-token").fill(credential);
  await page.getByTestId("operator-unlock").click();
  await expect(page.getByTestId("nav-tasks")).toHaveAttribute("aria-current", "page");
  await page.getByTestId("nav-conversations").click();
  await page.getByTestId("managed-thread-chat").getByTestId("open-conversation").click();
  const rows = page.locator('[data-testid^="message-history-"]');
  await expect(rows).toHaveCount(30);
  await page.getByTestId("history-older").click();
  await expect(rows).toHaveCount(60);
  await page.getByTestId("history-older").click();
  await expect(rows).toHaveCount(65);
  await expect(page.getByTestId("history-older")).toHaveCount(0);
  const scroller = page.getByTestId("conversation-scroll");
  await scroller.evaluate((element) => {
    element.scrollTop = 140;
    element.dispatchEvent(new Event("scroll"));
  });
  await page.getByTestId("nav-tasks").click();
  await page.getByTestId("nav-conversations").click();
  await expect(rows).toHaveCount(65);
  await expect.poll(() => scroller.evaluate((element) => element.scrollTop)).toBeCloseTo(140, 0);
  await page.getByTestId("managed-thread-chat-b").getByTestId("open-conversation").click();
  await expect(rows).toHaveCount(0);
  await page.getByTestId("managed-thread-chat").getByTestId("open-conversation").click();
  await expect(rows).toHaveCount(65);
  await expect.poll(() => scroller.evaluate((element) => element.scrollTop)).toBeCloseTo(140, 0);
  model.captureText = false;
  await page.getByTestId("threads-refresh").click();
  await expect(page.getByTestId("message-response")).toHaveCount(0);
  await expect(page.getByTestId("conversation-capture-warning")).toBeVisible();
});

test("reviewing older paginated work updates it beyond the recent task window", async ({
  page,
}) => {
  const model = await fixture(page);
  model.sessions.push(chatSession());
  for (let index = 0; index < 235; index++) {
    model.jobs.push({
      ...jobFrom({
        id: "older-" + index,
        session: "primary-thread",
        transport: "app-server",
        role: "operator",
        prompt: "Historical instruction " + index,
      }),
      created: new Date(Date.UTC(2026, 11, 1, 0, index)).toISOString(),
      state: index ? "accepted" : "verifying",
      turn: "older-turn-" + index,
    });
  }
  await page.route("**/api/v1/jobs", (route) =>
    route.request().method() === "GET"
      ? route.fulfill({ json: { jobs: model.jobs.slice(-200) } })
      : route.fallback(),
  );
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-conversations").click();
  await page.getByTestId("open-conversation").click();
  await expect(page.locator('[data-testid^="message-older-"]')).toHaveCount(30);
  for (let loaded = 30; loaded < 235; loaded += 30) {
    await page.getByTestId("history-older").click();
    await expect(page.locator('[data-testid^="message-older-"]')).toHaveCount(
      Math.min(235, loaded + 30),
    );
  }
  const message = page.getByTestId("message-older-0");
  await message.getByTestId("message-review").click();
  await message
    .getByTestId("review-evidence")
    .fill("Verified the older exact-turn evidence independently");
  page.once("dialog", (dialog) => dialog.accept());
  await message.getByTestId("review-accept").click();
  await expect.poll(() => model.jobs[0].state).toBe("accepted");
  await expect(message).toBeVisible();
  await expect(message.getByTestId("message-review")).toHaveCount(0);
  await expect(message.getByTestId("review-accept")).toHaveCount(0);
});

test("continuous conversation queues on its fixed thread and offers inline independent review", async ({
  page,
}) => {
  const model = await fixture(page);
  model.sessions.push(chatSession());
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-conversations").click();
  await page.getByTestId("open-conversation").click();
  await page.getByTestId("conversation-instruction").fill("First message");
  await page.getByTestId("conversation-send").click();
  await expect.poll(() => model.submissions.length).toBe(1);
  expect(model.submissions[0]).toMatchObject({
    session: "primary-thread",
    role: "operator",
    completion_policy: "runtime_completed",
  });
  await expect(page.getByTestId("conversation-instruction")).toHaveValue("");
  model.jobs[0].state = "running";
  model.activeTurn = "current-turn";
  model.jobs[0].turn = model.activeTurn;
  await page.getByTestId("threads-refresh").click();
  await page.getByTestId("conversation-policy").selectOption("manual");
  await page.getByTestId("conversation-instruction").fill("Second message");
  await page.getByTestId("conversation-send").click();
  await expect.poll(() => model.submissions.length).toBe(2);
  expect(new Set(model.submissions.map((job) => job.id)).size).toBe(2);
  expect(model.submissions[1]).toMatchObject({
    session: "primary-thread",
    completion_policy: "manual",
  });
  expect(model.controls).toHaveLength(0);
  const second = model.jobs.find((job) => job.id === model.submissions[1].id)!;
  second.state = "verifying";
  second.turn = "second-turn";
  model.activeTurn = null;
  await page.getByTestId("threads-refresh").click();
  await page.getByTestId("history-refresh").click();
  await page
    .getByTestId("message-" + second.id)
    .getByTestId("message-review")
    .click();
  await expect(page.getByTestId("review-accept")).toBeDisabled();
  await page.getByTestId("review-evidence").fill("Independently verified fixture result");
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("review-accept").click();
  await expect.poll(() => model.reviews.length).toBe(1);
  expect(model.reviews[0].id).toBe(second.id);
});

test("conversation remains usable at narrow width without horizontal overflow", async ({
  page,
}) => {
  const model = await fixture(page);
  model.sessions.push(chatSession());
  model.jobs.push({
    ...jobFrom({
      id: "long",
      session: "primary-thread",
      transport: "app-server",
      role: "operator",
      prompt: "x".repeat(1000),
    }),
    state: "accepted",
    turn: "long-turn",
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await page.getByTestId("operator-token").fill(credential);
  await page.getByTestId("operator-unlock").click();
  await page.getByTestId("nav-conversations").click();
  await page.getByTestId("open-conversation").click();
  await expect(page.getByTestId("conversation-send")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
    true,
  );
  await page.getByTestId("conversation-back").click();
  await expect(page.getByTestId("open-conversation")).toBeVisible();
  await expect(page.getByTestId("conversation-workspace")).not.toBeVisible();
});

test("read-only and invalid credentials do not expose or call protected operations", async ({
  page,
}) => {
  const model = await fixture(page, "read-only");
  await page.goto("/");
  await expect(page.getByTestId("read-only-gate")).toBeVisible();
  await page.getByTestId("nav-teams").click();
  await expect(page.getByTestId("read-only-gate")).toBeVisible();
  expect(model.requests).toEqual([]);
  model.mode = "write-enabled";
  await page.getByTestId("connections").click();
  await page.getByTestId("check-backend").click();
  await page.getByTestId("nav-tasks").click();
  await page.getByTestId("operator-token").fill("wrong-fixture-token");
  await page.getByTestId("operator-unlock").click();
  await expect(page.getByTestId("operator-error")).toBeVisible();
  expect(model.requests).toEqual(["GET capabilities"]);
  await unlock(page);
  expect(model.requests).toContain("GET jobs");
  model.mode = "read-only";
  await page.getByTestId("connections").click();
  await page.getByTestId("check-backend").click();
  await page.getByTestId("nav-tasks").click();
  await expect(page.getByTestId("read-only-gate")).toBeVisible();
  await expect(page.getByTestId("queue-task")).toHaveCount(0);
});

test("single task selects owned target, shows output, and accepts only with independent evidence", async ({
  page,
}) => {
  const model = await fixture(page);
  await page.goto("/");
  await unlock(page);
  await expect(page.getByTestId("execution-target")).toHaveValue("primary-thread");
  await page.getByTestId("task-instruction").fill("Review the fixture architecture");
  await page.getByTestId("queue-task").click();
  await expect.poll(() => model.submissions.length).toBe(1);
  expect(model.submissions[0].session).toBe("primary-thread");
  expect(model.submissions[0].completion_policy).toBeUndefined();
  model.jobs[0].state = "verifying";
  model.jobs[0].turn = "fixture-turn";
  await page.getByTestId("task-refresh").click();
  await expect(page.getByTestId("runtime-output")).toBeVisible();
  expect(model.reviews).toHaveLength(0);
  await page.getByTestId("open-review").click();
  await expect(page.getByTestId("review-accept")).toBeDisabled();
  await page.getByTestId("review-evidence").fill("Independent fixture test passed.");
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("review-accept").click();
  await expect.poll(() => model.reviews.length).toBe(1);
  expect(model.reviews[0]).toMatchObject({
    id: model.jobs[0].id,
    decision: "accepted",
    evidence: "Independent fixture test passed.",
  });
  await expect(page.getByTestId("recorded-review")).toBeVisible();
});

test("ambiguous submission blocks additional commands without retrying", async ({ page }) => {
  const model = await fixture(page);
  model.failNextSubmission = true;
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("task-instruction").fill("Submit once despite lost response");
  await page.getByTestId("queue-task").click();
  await expect(page.getByTestId("delivery-uncertain")).toBeVisible();
  await expect(page.getByTestId("queue-task")).toBeDisabled();
  await expect.poll(() => model.submissions.length).toBe(1);
  await expect(page.getByTestId("task-row-" + model.jobs[0].id)).toBeVisible();
});

test("visual dynamic team builder submits explicit dependency graph", async ({ page }) => {
  const model = await fixture(page);
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-teams").click();
  await page.getByTestId("team-mode-dynamic").click();
  await page.getByTestId("team-workspace-select").selectOption("beta");
  await page.getByTestId("team-template-review").click();
  await expect(page.getByTestId("team-step")).toHaveCount(3);
  await page.getByTestId("add-step").click();
  await expect(page.getByTestId("team-step")).toHaveCount(4);
  await page.getByTestId("team-step").nth(3).getByTestId("remove-step").click();
  await page.getByTestId("team-objective").fill("Assess fixture risks");
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("queue-team").click();
  await expect.poll(() => model.teams.length).toBe(1);
  expect(model.teams[0].workspace_id).toBe("beta");
  const steps = model.teams[0].steps;
  expect(steps.map((step) => step.role)).toEqual(["analyst", "analyst", "auditor"]);
  expect(steps[2].depends_on).toEqual([steps[0].id, steps[1].id]);
  expect(steps.every((step) => step.prompt.includes("Assess fixture risks"))).toBe(true);
  await expect(page.getByTestId("thread-preparation")).toBeVisible();
});

test("approval decision carries the exact displayed request digest", async ({ page }) => {
  const model = await fixture(page);
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-approvals").click();
  await expect(page.getByTestId("approval-" + approval.id)).toBeVisible();
  page.once("dialog", (dialog) => dialog.accept());
  await page
    .getByTestId("approval-" + approval.id)
    .getByTestId("approve-once")
    .click();
  await expect.poll(() => model.decisions.length).toBe(1);
  expect(model.decisions[0]).toEqual({
    id: approval.id,
    digest: approval.digest,
    decision: "accept",
  });
  await expect(page.getByTestId("approval-" + approval.id)).toHaveCount(0);
});

test("observer reconnect reuses cursor and deduplicates replayed events", async ({ page }) => {
  await fixture(page, "read-only");
  const cursors: number[] = [];
  const row = {
    seq: 1,
    source: "hook" as const,
    session_id: "fixture-session",
    kind: "SessionStart",
    at: now,
  };
  await page.routeWebSocket("**/ws/v1/events", (socket) => {
    socket.onMessage((message) => {
      const auth = JSON.parse(String(message));
      cursors.push(auth.after);
      if (cursors.length === 1) {
        socket.send(JSON.stringify({ events: [row] }));
        setTimeout(() => socket.close({ code: 1011 }), 200);
      } else socket.send(JSON.stringify({ events: [row, { ...row, seq: 2, kind: "Stop" }] }));
    });
  });
  await page.goto("/");
  await expect(page.getByTestId("read-only-gate")).toBeVisible();
  await page.getByTestId("connections").click();
  await page.getByTestId("observer-token").fill("fixture-read");
  await page.getByTestId("connect-observer").click();
  await expect.poll(() => cursors.length).toBe(2);
  expect(cursors).toEqual([0, 1]);
  await page.getByTestId("nav-observer").click();
  await expect(page.getByTestId("event-1")).toHaveCount(1);
  await expect(page.getByTestId("event-2")).toHaveCount(1);
});

test("phone viewport keeps navigation and task controls usable", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const model = await fixture(page);
  model.approvals = [
    {
      ...approval,
      allowed_decisions: ["decline"],
      accept_error: "Unsupported permission",
    },
  ];
  await page.goto("/");
  await unlock(page);
  await expect(page.getByTestId("task-instruction")).toBeVisible();
  await expect(page.getByTestId("queue-task")).toBeVisible();
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
  ).toBeTruthy();
  await page.getByTestId("nav-teams").click();
  await expect(page.getByTestId("team-builder")).toBeVisible();
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
  ).toBeTruthy();
  await page.getByTestId("nav-approvals").click();
  const row = page.getByTestId("approval-" + approval.id);
  await expect(row.getByTestId("approve-once")).toBeDisabled();
  await expect(row.getByTestId("decline-approval")).toBeInViewport();
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
  ).toBeTruthy();
  await row.getByTestId("decline-approval").click();
  await expect(row).toHaveCount(0);
  expect(model.decisions).toEqual([
    { id: approval.id, digest: approval.digest, decision: "decline" },
  ]);
});

test("new task selects an authorized workspace without any configured thread", async ({ page }) => {
  const model = await fixture(page);
  model.staticThreads = false;
  await page.goto("/");
  await unlock(page);
  await expect(page.getByTestId("mode-existing")).toBeDisabled();
  await expect(page.getByTestId("mode-workspace")).toHaveAttribute("aria-pressed", "true");
  await page.getByTestId("task-workspace-select").selectOption("beta");
  await page.getByTestId("task-instruction").fill("Analyze the workspace");
  await page.getByTestId("queue-task").click();
  await expect.poll(() => model.teams.length).toBe(1);
  expect(model.teams[0].workspace_id).toBe("beta");
  expect(model.teams[0].steps).toHaveLength(1);
  expect(model.teams[0].steps[0]).toMatchObject({
    role: "operator",
    prompt: "Analyze the workspace",
  });
  expect(model.submissions).toHaveLength(0);
  await expect(page.getByTestId("thread-preparation")).toBeVisible();
});

test("reusable thread creation, two tasks, pause resume and retirement", async ({ page }) => {
  const model = await fixture(page);
  model.staticThreads = false;
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-conversations").click();
  await page.getByTestId("thread-name").fill("Research thread");
  await page.getByTestId("thread-workspace-select").selectOption("beta");
  await page.getByTestId("create-thread").click();
  await expect.poll(() => model.creations.length).toBe(1);
  expect(model.creations[0]).toMatchObject({
    name: "Research thread",
    workspace_id: "beta",
  });
  await expect(page.getByTestId("managed-thread-" + model.sessions[0].id)).toBeVisible();
  await expect(page.getByTestId("use-thread")).toHaveCount(0);
  model.sessions[0].state = "ready";
  model.sessions[0].thread_id = "owned-reusable-thread";
  await page.getByTestId("threads-refresh").click();
  await page.getByTestId("use-thread").click();
  await expect(page.getByTestId("execution-target")).toHaveValue("owned-reusable-thread");
  for (const instruction of ["First research task", "Continue prior conversation"]) {
    await page.getByTestId("task-instruction").fill(instruction);
    await page.getByTestId("queue-task").click();
    await expect.poll(() => model.submissions.some((job) => job.prompt === instruction)).toBe(true);
    await expect(page.getByTestId("task-instruction")).toHaveValue("");
    await expect(page.getByTestId("task-instruction")).toBeEnabled();
  }
  expect(model.submissions.map((job) => job.session)).toEqual([
    "owned-reusable-thread",
    "owned-reusable-thread",
  ]);
  expect(new Set(model.submissions.map((job) => job.id)).size).toBe(2);
  expect(model.creations).toHaveLength(1);
  await page.getByTestId("nav-conversations").click();
  await expect(page.getByTestId("pause-thread")).toBeDisabled();
  for (const job of model.jobs) job.state = "accepted";
  await page.getByTestId("threads-refresh").click();
  await page.getByTestId("pause-thread").click();
  await expect(page.getByTestId("resume-thread")).toBeVisible();
  await page.getByTestId("resume-thread").click();
  await expect(page.getByTestId("use-thread")).toBeVisible();
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("retire-thread").click();
  await expect(page.getByTestId("managed-thread-" + model.sessions[0].id)).toHaveCount(0);
  await page.getByTestId("show-retired").check();
  await expect(page.getByTestId("managed-thread-" + model.sessions[0].id)).toBeVisible();
  expect(model.lifecycle).toEqual(["pause", "resume", "retire"]);
  expect(model.sessions[0].thread_id).toBe("owned-reusable-thread");
});

test("provider-scoped model selection cannot silently fall back or bypass discovery", async ({
  page,
}) => {
  const model = await fixture(page);
  model.modelsEnabled = true;
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-conversations").click();
  await page.getByTestId("thread-name").fill("Selected runtime");
  const provider = page.getByTestId("model-provider");
  const picker = page.getByTestId("runtime-model");
  await provider.selectOption("local-a");
  await expect(picker.locator('option[value="model-a"]')).toHaveCount(1);
  await expect(page.getByTestId("create-thread")).toBeDisabled();
  await picker.selectOption("model-a");
  await provider.selectOption("local-b");
  await expect(picker.locator('option[value="model-b"]')).toHaveCount(1);
  await expect(picker.locator('option[value="model-a"]')).toHaveCount(0);
  await expect(page.getByTestId("create-thread")).toBeDisabled();
  await picker.selectOption("model-b");
  model.rejectDiscovery = true;
  await page.getByTestId("create-thread").click();
  await expect(page.getByTestId("operator-error")).toBeVisible();
  expect(model.creations).toHaveLength(0);
  expect(model.discoveries).toContain("local-b");
  model.rejectDiscovery = false;
  await page.getByTestId("create-thread").click();
  await expect.poll(() => model.creations.length).toBe(1);
  expect(model.creations[0]).toMatchObject({
    selection: { provider: "local-b", model: "model-b" },
  });
  await expect(page.getByTestId("managed-thread-" + model.sessions[0].id)).toBeVisible();
});

test("workflow report gates summary on independent review and preserves source identity", async ({
  page,
}) => {
  const model = await fixture(page);
  model.reportsEnabled = true;
  const workflow = "workflow-fixture";
  const sourceA: Job = {
    ...jobFrom({
      id: "source-a",
      session: "analyst-thread",
      transport: "app-server",
      role: "analyst",
      prompt: "Analyze",
    }),
    workflow,
    state: "accepted",
    evidence: "Verified analysis",
  };
  const sourceB: Job = {
    ...jobFrom({
      id: "source-b",
      session: "auditor-thread",
      transport: "app-server",
      role: "auditor",
      prompt: "Audit",
      depends_on: [sourceA.id],
    }),
    workflow,
    state: "verifying",
    turn: "audit-turn",
  };
  model.jobs.push(sourceA, sourceB);
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("task-row-" + workflow).click();
  await page.getByTestId("toggle-report").click();
  await expect(page.getByTestId("report-source-" + sourceA.id)).toBeVisible();
  await expect(page.getByTestId("report-source-" + sourceB.id)).toBeVisible();
  await expect(page.getByTestId("queue-summary")).toBeDisabled();
  expect(model.summaryRequests).toHaveLength(0);
  sourceB.state = "accepted";
  sourceB.evidence = "Verified audit";
  await page.getByTestId("task-refresh").click();
  await expect(page.getByTestId("summary-target")).toBeEnabled();
  await page.getByTestId("summary-target").selectOption("primary-thread");
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("queue-summary").click();
  await expect(page.getByTestId("report-summary")).toBeVisible();
  expect(model.summaryRequests).toEqual([{ session: "primary-thread" }]);
  const summary = model.jobs.find((job) => job.kind === "summary")!;
  expect(new Set(JSON.parse(summary.dependencies))).toEqual(new Set([sourceA.id, sourceB.id]));
  summary.state = "verifying";
  summary.turn = "summary-turn";
  await page.getByTestId("task-refresh").click();
  const report = page.getByTestId("report-summary");
  await report.getByTestId("open-review").click();
  await report.getByTestId("review-evidence").fill("Independent synthesis verification");
  page.once("dialog", (dialog) => dialog.accept());
  await report.getByTestId("review-accept").click();
  await expect.poll(() => summary.state).toBe("accepted");
  await expect(page.getByTestId("queue-summary")).toHaveCount(0);
  expect(model.summaryRequests).toHaveLength(1);
  expect(model.reviews.at(-1)?.id).toBe(summary.id);
});

test("phone composition keeps custom roles and stage authorization usable", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const model = await fixture(page);
  model.compositionEnabled = true;
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-teams").click();
  await page.getByTestId("team-composition").click();
  await page.getByTestId("plan-objective").fill("Improve an English speaking response");
  await page.getByTestId("plan-add-role").click();
  const role = page.getByTestId("plan-role");
  await role.getByTestId("plan-role-name").fill("Conversation coach");
  await role.getByTestId("plan-role-base").fill("Give evidence-based language feedback");
  await role.getByTestId("plan-add-agent").click();
  await role.getByTestId("plan-add-agent").click();
  const items = page.getByTestId("plan-assignment");
  await expect(items).toHaveCount(2);
  await expect(page.getByTestId("plan-review")).toBeDisabled();
  for (const [i, stage] of ["Practice", "Feedback"].entries()) {
    const item = items.nth(i);
    await item.getByTestId("plan-stage").fill(stage);
    await item.getByTestId("plan-task").fill("Work on " + stage);
    await item.getByTestId("plan-acceptance").fill("Provide a concrete example");
  }
  await items.nth(1).getByTestId("plan-dependency").check();
  await expect(page.getByTestId("plan-review")).toBeDisabled();
  await page.getByTestId("plan-completion-policy").first().selectOption("manual");
  await page.getByTestId("plan-failure-policy").selectOption("continue_independent");
  await page.getByTestId("plan-review").click();
  await expect(page.getByTestId("plan-preview-assignment")).toHaveCount(2);
  expect(model.plans).toHaveLength(0);
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
  ).toBeTruthy();
  await page.getByTestId("plan-authorize").click();
  await expect.poll(() => model.plans.length).toBe(1);
  const plan = model.plans[0];
  expect(plan.roles).toHaveLength(1);
  expect(plan.agents).toHaveLength(2);
  expect(new Set(plan.agents.map((item) => item.id)).size).toBe(2);
  expect(plan.agents.every((item) => item.role_id === plan.roles[0].id)).toBe(true);
  expect(plan.failure_policy).toBe("continue_independent");
  expect(plan.assignments[0].completion_policy).toBe("manual");
  expect(plan.assignments[1].completion_policy).toBe("runtime_completed");
  expect(plan.assignments[1].depends_on).toEqual([plan.assignments[0].id]);
  expect(plan.assignments.map((item) => item.agent_id)).toEqual(plan.agents.map((item) => item.id));
  expect(model.teams).toHaveLength(0);
});

test("agent stages reuse identity and selected providers are preflighted before authorization", async ({
  page,
}) => {
  const model = await fixture(page);
  model.compositionEnabled = true;
  model.modelsEnabled = true;
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-teams").click();
  await page.getByTestId("team-composition").click();
  await page.getByTestId("plan-objective").fill("Practice and improve");
  await page.getByTestId("plan-add-role").click();
  const role = page.getByTestId("plan-role");
  await role.getByTestId("plan-role-name").fill("Coach");
  await role.getByTestId("plan-role-base").fill("Guide practice");
  await role.getByTestId("plan-add-agent").click();
  await role.getByTestId("plan-add-agent").click();
  const agents = page.getByTestId("plan-agent");
  await expect(agents).toHaveCount(2);
  for (const [i, provider, modelId] of [
    [0, "local-a", "model-a"],
    [1, "local-b", "model-b"],
  ] as const) {
    const agent = agents.nth(i);
    await agent.getByTestId("model-provider").selectOption(provider);
    await expect(
      agent.getByTestId("runtime-model").locator('option[value="' + modelId + '"]'),
    ).toHaveCount(1);
    await agent.getByTestId("runtime-model").selectOption(modelId);
  }
  await agents.nth(0).getByTestId("plan-add-stage").click();
  const items = page.getByTestId("plan-assignment");
  await expect(items).toHaveCount(3);
  for (const [i, stage] of ["Practice", "Review", "Improve"].entries()) {
    const item = items.nth(i);
    await item.getByTestId("plan-stage").fill(stage);
    await item.getByTestId("plan-task").fill("Perform " + stage);
    await item.getByTestId("plan-acceptance").fill("Demonstrate a result");
  }
  await expect(items.nth(2).getByTestId("plan-required-dependency")).toBeChecked();
  await expect(items.nth(2).getByTestId("plan-required-dependency")).toBeDisabled();
  await items.nth(2).getByTestId("plan-dependency").check();
  await page.getByTestId("plan-failure-policy").selectOption("continue_independent");
  await page.getByTestId("plan-review").click();
  await expect(page.getByTestId("plan-preview-assignment")).toHaveCount(3);
  model.rejectDiscovery = true;
  await page.getByTestId("plan-authorize").click();
  await expect(page.getByTestId("operator-error")).toBeVisible();
  expect(model.plans).toHaveLength(0);
  model.rejectDiscovery = false;
  await page.getByTestId("plan-authorize").click();
  await expect.poll(() => model.plans.length).toBe(1);
  const plan = model.plans[0];
  expect(plan.agents).toHaveLength(2);
  expect(plan.agents.map((agent) => agent.selection)).toEqual([
    { provider: "local-a", model: "model-a", effort: null },
    { provider: "local-b", model: "model-b", effort: null },
  ]);
  expect(plan.assignments[2].agent_id).toBe(plan.assignments[0].agent_id);
  expect(plan.assignments[1].agent_id).not.toBe(plan.assignments[0].agent_id);
  expect(new Set(plan.assignments[2].depends_on)).toEqual(
    new Set(plan.assignments.slice(0, 2).map((item) => item.id)),
  );
});

test("refreshing a failed model catalog preserves explicit intent instead of selecting default", async ({
  page,
}) => {
  const model = await fixture(page);
  model.modelsEnabled = true;
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-conversations").click();
  await page.getByTestId("thread-name").fill("Preserve explicit model");
  await page.getByTestId("discover-models").click();
  const picker = page.getByTestId("runtime-model");
  await expect(picker.locator('option[value="model-a"]')).toHaveCount(1);
  await picker.selectOption("model-a");
  model.rejectDiscovery = true;
  await page.getByTestId("discover-models").click();
  await expect(page.getByTestId("model-discovery-error")).toBeVisible();
  await expect(page.getByTestId("create-thread")).toBeDisabled();
  await expect(picker).toHaveValue("model-a");
  expect(model.creations).toHaveLength(0);
  model.rejectDiscovery = false;
  await page.getByTestId("discover-models").click();
  await expect(page.getByTestId("create-thread")).toBeEnabled();
  await expect(picker).toHaveValue("model-a");
  await page.getByTestId("create-thread").click();
  await expect.poll(() => model.creations.length).toBe(1);
  expect(model.creations[0]).toMatchObject({
    selection: { provider: null, model: "model-a" },
  });
});

test("role assets are explicit copies and revisions do not implicitly execute", async ({
  page,
}) => {
  const model = await fixture(page);
  model.compositionEnabled = true;
  model.profilesEnabled = true;
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-teams").click();
  await page.getByTestId("team-composition").click();
  await page.getByTestId("plan-add-role").click();
  const roles = page.getByTestId("plan-role");
  await roles.nth(0).getByTestId("plan-role-name").fill("Coach");
  await roles.nth(0).getByTestId("plan-role-base").fill("Teach through examples");
  expect(model.profiles).toHaveLength(0);
  await page.getByTestId("profile-name").fill("Language coach");
  await page.getByTestId("profile-save-new").click();
  await expect.poll(() => model.profiles.length).toBe(1);
  const id = model.profiles[0].id;
  await expect(
    page.getByTestId("profile-select").locator('option[value="' + id + '"]'),
  ).toHaveCount(1);
  await page.getByTestId("profile-load").click();
  await expect(roles).toHaveCount(2);
  await roles.nth(1).getByTestId("plan-role-base").fill("Teach with verified examples");
  await expect(page.getByTestId("profile-save-revision")).toBeEnabled();
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("profile-save-revision").click();
  await expect.poll(() => model.profiles[0].revision).toBe(2);
  expect(model.profileSaves[1].expected_revision).toBe(1);
  expect(model.profileSaves[1].id).toBe(id);
  expect(model.plans).toHaveLength(0);
  expect(model.jobs).toHaveLength(0);
  expect(model.creations).toHaveLength(0);
  await expect(roles.nth(0).getByTestId("plan-role-base")).toHaveValue("Teach through examples");
  await page.getByTestId("profile-select").selectOption(id);
  await page.getByTestId("profile-version").selectOption("1");
  await page.getByTestId("profile-inspect-version").click();
  await expect(page.getByTestId("profile-version-1")).toBeVisible();
  await expect(page.getByTestId("profile-version-2")).toBeVisible();
  await page.getByTestId("profile-load").click();
  await expect(roles).toHaveCount(3);
  await expect(roles.nth(2).getByTestId("plan-role-base")).toHaveValue("Teach through examples");
  await expect(page.getByTestId("profile-save-revision")).toBeDisabled();
  expect(model.profileSaves).toHaveLength(2);
  expect(model.profiles[0].revision).toBe(2);
  await page.getByTestId("profile-name").fill("Historical coach copy");
  await page.getByTestId("profile-save-new").click();
  await expect.poll(() => model.profiles.length).toBe(2);
  const copy = model.profiles.find((item) => item.id !== id)!;
  expect(copy.revision).toBe(1);
  expect(copy.content).toEqual(model.profileHistory.get(id + ":1")!.content);
  expect(model.profiles.find((item) => item.id === id)?.revision).toBe(2);
  expect(model.profileSaves.at(-1)?.expected_revision).toBe(0);
  expect(model.plans).toHaveLength(0);
});

test("team asset import remaps identities and strips execution context before authorization", async ({
  page,
}) => {
  const model = await fixture(page);
  model.compositionEnabled = true;
  model.profilesEnabled = true;
  const content = {
    roles: [{ id: "coach", name: "Coach", base_prompt: "Teach" }],
    agents: [{ id: "agent", role_id: "coach" }],
    assignments: [
      {
        id: "a",
        agent_id: "agent",
        stage: "Practice",
        task: "Practice",
        acceptance: ["Example"],
        depends_on: [],
      },
      {
        id: "b",
        agent_id: "agent",
        stage: "Review",
        task: "Review",
        acceptance: ["Feedback"],
        depends_on: ["a"],
      },
    ],
  };
  model.profiles.push({
    id: "template-1",
    kind: "team",
    name: "Practice team",
    revision: 1,
    updated: now,
    content,
  });
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-teams").click();
  await page.getByTestId("team-composition").click();
  await page.getByTestId("plan-workspace").selectOption("beta");
  await page.getByTestId("plan-objective").fill("Current speaking task");
  await page.getByTestId("profile-kind").selectOption("team");
  await page.getByTestId("profile-select").selectOption("template-1");
  await page.getByTestId("profile-load").click();
  await expect(page.getByTestId("plan-assignment")).toHaveCount(2);
  await expect(page.getByTestId("plan-agent")).toHaveCount(1);
  await expect(page.getByTestId("plan-workspace")).toHaveValue("beta");
  await expect(page.getByTestId("plan-objective")).toHaveValue("Current speaking task");
  await page.getByTestId("profile-name").fill("Practice variant");
  await page.getByTestId("profile-save-new").click();
  await expect.poll(() => model.profileSaves.length).toBe(1);
  const saved = model.profileSaves[0];
  expect(saved.kind).toBe("team");
  expect(Object.keys(saved.content).sort()).toEqual(["agents", "assignments", "roles"]);
  expect(model.plans).toHaveLength(0);
  await page.getByTestId("plan-failure-policy").selectOption("continue_independent");
  await page.getByTestId("plan-review").click();
  await page.getByTestId("plan-authorize").click();
  await expect.poll(() => model.plans.length).toBe(1);
  const plan = model.plans[0];
  expect(plan.agents[0].id).not.toBe(content.agents[0].id);
  expect(plan.roles[0].id).not.toBe(content.roles[0].id);
  expect(plan.agents[0].role_id).toBe(plan.roles[0].id);
  expect(plan.assignments.every((item) => item.agent_id === plan.agents[0].id)).toBe(true);
  expect(plan.assignments[1].depends_on).toEqual([plan.assignments[0].id]);
  expect(plan.workspace_id).toBe("beta");
  expect(plan.selection).toBeUndefined();
});

test("AI planning proposal remains a draft until independent plan authorization", async ({
  page,
}) => {
  const model = await fixture(page);
  model.compositionEnabled = true;
  model.planningEnabled = true;
  model.profilesEnabled = true;
  model.sessions.push({
    id: "planner",
    name: "Planning thread",
    workspace_id: "alpha",
    thread_id: "planner-thread",
    state: "ready",
    created: now,
    updated: now,
    available: true,
    configuration_available: true,
    connected: true,
    busy: false,
    can_pause: true,
    can_resume: false,
    can_retire: true,
  });
  model.profiles.push({
    id: "reference",
    kind: "role",
    name: "Coach",
    revision: 2,
    updated: now,
    content: { name: "Coach", base_prompt: "Teach" },
  });
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-teams").click();
  await page.getByTestId("team-composition").click();
  await page.getByTestId("plan-objective").fill("Improve speaking");
  await page.getByTestId("planner-thread").selectOption("planner-thread");
  await page.getByTestId("planner-agent-budget").fill("0");
  await expect(page.getByTestId("planner-generate")).toBeDisabled();
  await page.getByTestId("planner-agent-budget").fill("1");
  await page.getByTestId("planner-stage-budget").fill("33");
  await expect(page.getByTestId("planner-generate")).toBeDisabled();
  await page.getByTestId("planner-stage-budget").fill("2");
  await page.getByTestId("planner-profile").check();
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("planner-generate").click();
  await expect.poll(() => model.planningRequests.length).toBe(1);
  expect(model.planningRequests[0]).toMatchObject({
    session: "planner-thread",
    workspace_id: "alpha",
    max_agents: 1,
    max_stages: 2,
    profiles: [{ id: "reference", revision: 2 }],
  });
  expect(model.plans).toHaveLength(0);
  await expect(page.getByTestId("planner-result")).toBeVisible();
  const item = model.planning[0];
  for (const state of ["invalid", "failed", "uncertain", "cancelled", "unavailable"] as const) {
    item.state = state;
    await page.getByTestId("planner-refresh").click();
    await expect(page.getByTestId("planner-import")).toHaveCount(0);
    expect(model.plans).toHaveLength(0);
    expect(model.planningRequests).toHaveLength(1);
  }
  item.state = "proposed";
  item.digest = "a".repeat(64);
  item.proposal = {
    rationale: "One coach",
    roles: [{ id: "coach", name: "Coach", base_prompt: "Teach" }],
    agents: [{ id: "agent", role_id: "coach" }],
    assignments: [
      {
        id: "practice",
        agent_id: "agent",
        stage: "Practice",
        task: "Practice speaking",
        acceptance: ["Example"],
        depends_on: [],
      },
    ],
  };
  await page.getByTestId("planner-refresh").click();
  await expect(page.getByTestId("planner-import")).toBeEnabled();
  await page.getByTestId("plan-objective").fill("Different objective");
  await expect(page.getByTestId("planner-proposal-stale")).toBeVisible();
  await expect(page.getByTestId("planner-import")).toBeDisabled();
  // Capture revocation must clear the still-mounted panel even with a stale capability flag.
  model.planningCapabilityOverride = true;
  model.captureText = false;
  await expect(page.getByTestId("planner-result")).toHaveCount(0, { timeout: 7000 });
  await expect(page.getByTestId("planning-panel")).toBeVisible();
  model.planningCapabilityOverride = false;
  await expect(page.getByTestId("planning-panel")).toHaveCount(0, {
    timeout: 7000,
  });
  expect(model.plans).toHaveLength(0);
  model.captureText = true;
  await expect(page.getByTestId("planning-panel")).toBeVisible({
    timeout: 7000,
  });
  await expect(page.getByTestId("planner-proposal")).toHaveCount(0);
  await page.getByTestId("plan-objective").fill("Improve speaking");
  await page.getByTestId("planner-request").selectOption(item.request.id);
  await expect(page.getByTestId("planner-import")).toBeEnabled();
  await page.getByTestId("planner-import").click();
  await expect(page.getByTestId("plan-agent")).toHaveCount(1);
  await expect(page.getByTestId("plan-assignment")).toHaveCount(1);
  expect(model.plans).toHaveLength(0);
  expect(model.profileSaves).toHaveLength(0);
  await page
    .getByTestId("plan-assignment")
    .getByTestId("plan-task")
    .fill("Practice with user-selected examples");
  await page.getByTestId("plan-failure-policy").selectOption("continue_independent");
  await page.getByTestId("plan-review").click();
  expect(model.plans).toHaveLength(0);
  await page.getByTestId("plan-authorize").click();
  await expect.poll(() => model.plans.length).toBe(1);
  const plan = model.plans[0];
  expect(plan.id).not.toBe(item.request.id);
  expect(plan.agents[0].id).not.toBe("agent");
  expect(plan.assignments[0].agent_id).toBe(plan.agents[0].id);
  expect(plan.assignments[0].task).toBe("Practice with user-selected examples");
  expect(plan.objective).toBe("Improve speaking");
});

test("phone revision preserves accepted stages and requires separate hold, authorization and resume", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const model = await fixture(page);
  model.revisionsEnabled = true;
  const workflow = "revision-fixture";
  const plan: ExecutionPlan = {
    id: workflow,
    version: 2,
    workspace_id: "alpha",
    objective: "Practice",
    roles: [{ id: "coach", name: "Coach", base_prompt: "Teach" }],
    agents: [{ id: "agent", role_id: "coach" }],
    assignments: [
      {
        id: "first",
        agent_id: "agent",
        stage: "First",
        task: "Accepted task",
        acceptance: ["Example"],
        depends_on: [],
      },
      {
        id: "second",
        agent_id: "agent",
        stage: "Second",
        task: "Future task",
        acceptance: ["Feedback"],
        depends_on: ["first"],
      },
      {
        id: "third",
        agent_id: "agent",
        stage: "Third",
        task: "Obsolete work",
        acceptance: ["Old output"],
        depends_on: ["second"],
      },
    ],
  };
  model.workflows.push({
    id: workflow,
    workspace_id: "alpha",
    state: "submitted",
    plan_revision: 1,
    held: false,
    threads: [],
  });
  model.revisionHistory.set(1, {
    revision: 1,
    plan,
    request: null,
    evidence: [],
  });
  model.revision = {
    plan,
    revision: 1,
    held: false,
    boundary: "boundary-1",
    can_revise: false,
    can_resume: false,
    stages: [
      {
        id: "first",
        job_id: "accepted-job",
        state: "accepted",
        turn: "first-turn",
        evidence: "Verified example",
      },
      {
        id: "second",
        job_id: "queued-job",
        state: "queued",
        turn: null,
        evidence: null,
      },
      {
        id: "third",
        job_id: "obsolete-job",
        state: "queued",
        turn: null,
        evidence: null,
      },
    ],
    history: [{ revision: 1, created: now, reason: "Original" }],
  };
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("task-row-" + workflow).click();
  await page.getByTestId("revision-toggle").click();
  await expect(page.getByTestId("revision-evidence")).toBeVisible();
  await expect(page.getByTestId("revision-edit")).toBeDisabled();
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("revision-hold").click();
  await expect(page.getByTestId("revision-edit")).toBeEnabled();
  await page.getByTestId("revision-edit").click();
  model.revision!.boundary = "boundary-fresh";
  await page.getByTestId("revision-refresh").click();
  await expect(page.getByTestId("revision-stale")).toBeVisible();
  await expect(page.getByTestId("revision-preview")).toBeDisabled();
  expect(model.revisionRequests).toHaveLength(0);
  await page.getByTestId("revision-discard").click();
  await page.getByTestId("revision-edit").click();
  await expect(page.getByTestId("revision-locked-stage")).toHaveCount(1);
  await expect(page.getByTestId("revision-locked-stage").getByTestId("revision-task")).toHaveCount(
    0,
  );
  await page
    .getByTestId("revision-future-stage")
    .first()
    .getByTestId("revision-task")
    .fill("Revise future work");
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("revision-future-stage").nth(1).getByTestId("revision-remove").click();
  await page.getByTestId("revision-add").click();
  const replacement = page.getByTestId("revision-future-stage").nth(1);
  await replacement.getByTestId("revision-stage").fill("Replacement");
  await replacement.getByTestId("revision-task").fill("Verify the revised deliverable");
  await replacement.getByTestId("revision-acceptance").fill("Independent test evidence");
  await expect(replacement.getByTestId("revision-required-dependency")).toBeChecked();
  await page.getByTestId("revision-reason").fill("Use reviewed example");
  await page.getByTestId("revision-preview").click();
  await expect(page.getByTestId("revision-preview-panel")).toBeVisible();
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
  ).toBeTruthy();
  expect(model.revisionRequests).toHaveLength(0);
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("revision-apply").click();
  await expect.poll(() => model.revisionRequests.length).toBe(1);
  expect(model.revisionRequests[0].boundary).toBe("boundary-fresh");
  expect(model.revisionRequests[0].assignments[0]).toEqual(plan.assignments[0]);
  expect(model.revisionRequests[0].assignments[1].task).toBe("Revise future work");
  const added = model.revisionRequests[0].assignments[2];
  expect(added.id).not.toBe("third");
  expect(added.depends_on).toEqual(["second"]);
  expect(model.revisionRequests[0].assignments.some((item) => item.id === "third")).toBe(false);
  expect(model.revision?.held).toBe(true);
  expect(model.revisionControls).toEqual(["hold"]);
  await page.getByTestId("revision-history-open").click();
  await page.getByTestId("revision-history-select").selectOption("1");
  await page.getByTestId("revision-history-inspect").click();
  await expect(page.getByTestId("revision-history-result")).toBeVisible();
  await expect(
    page.getByTestId("revision-diff-first").getByTestId("revision-change-unchanged"),
  ).toBeVisible();
  await expect(
    page.getByTestId("revision-diff-second").getByTestId("revision-change-modified"),
  ).toBeVisible();
  await expect(
    page.getByTestId("revision-diff-third").getByTestId("revision-change-removed"),
  ).toBeVisible();
  await expect(
    page.getByTestId("revision-diff-" + added.id).getByTestId("revision-change-added"),
  ).toBeVisible();
  expect(model.revisionRequests).toHaveLength(1);
  await expect(page.getByTestId("revision-resume")).toBeEnabled();
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("revision-resume").click();
  await expect.poll(() => model.revision?.held).toBe(false);
  expect(model.revisionControls).toEqual(["hold", "resume"]);
});

test("partial delivery waits for settled branches and an authorized synthesis target", async ({
  page,
}) => {
  const model = await fixture(page);
  model.reportsEnabled = true;
  model.reportPolicy = "continue_independent";
  model.summaryAvailable = false;
  const workflow = "partial-workflow";
  model.approvals = [{ ...approval, thread_id: "auditor-thread" }];
  model.workflows.push({
    id: workflow,
    state: "submitted",
    execution_mode: "native",
    threads: [],
  });
  const done: Job = {
    ...jobFrom({
      id: "runtime-done",
      session: "analyst-thread",
      transport: "app-server",
      role: "analyst",
      prompt: "Analyze",
      completion_policy: "runtime_completed",
    }),
    workflow,
    state: "accepted",
    evidence: "Runtime completion",
    turn: "done-turn",
  };
  const failed: Job = {
    ...jobFrom({
      id: "failed-source",
      session: "backend-thread",
      transport: "app-server",
      role: "backend",
      prompt: "Check implementation",
    }),
    workflow,
    state: "failed",
    turn: "failed-turn",
  };
  const pending: Job = {
    ...jobFrom({
      id: "pending-source",
      session: "frontend-thread",
      transport: "app-server",
      role: "frontend",
      prompt: "Check interface",
      depends_on: [failed.id],
    }),
    workflow,
  };
  const running: Job = {
    ...jobFrom({
      id: "running-source",
      session: "auditor-thread",
      transport: "app-server",
      role: "operator",
      prompt: "Review",
      completion_policy: "manual",
    }),
    workflow,
    state: "running",
    turn: "fixture-turn",
  };
  model.jobs.push(done, failed, pending, running);
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("task-row-" + workflow).click();
  await expect(page.getByTestId("workflow-execution-mode")).toBeVisible();
  await expect(page.getByTestId("workflow-open-approvals")).toBeEnabled();
  await page.getByTestId("workflow-open-approvals").click();
  await expect(page.getByTestId("approval-" + approval.id)).toBeVisible();
  await page.getByTestId("nav-tasks").click();
  await page.getByTestId("toggle-report").click();
  await expect(page.getByTestId("queue-summary")).toBeDisabled();
  pending.state = "cancelled";
  running.state = "accepted";
  running.evidence = "Reviewed";
  await page.getByTestId("task-refresh").click();
  await expect(page.getByTestId("report-partial")).toBeVisible();
  await expect(page.getByTestId("report-no-summary-target")).toBeVisible();
  await expect(page.getByTestId("queue-summary")).toBeDisabled();
  model.summaryAvailable = true;
  await page.getByTestId("refresh-report").click();
  await expect(page.getByTestId("summary-target")).toBeEnabled();
  await page.getByTestId("summary-target").selectOption("primary-thread");
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("queue-summary").click();
  await expect(page.getByTestId("report-summary")).toBeVisible();
  const summary = model.jobs.find((job) => job.kind === "summary")!;
  expect(new Set(JSON.parse(summary.dependencies))).toEqual(new Set([done.id, running.id]));
  expect(model.summaryRequests).toHaveLength(1);
  expect(failed.state).toBe("failed");
  expect(pending.state).toBe("cancelled");
});

test("recovery blockage remains visible and prevents a new task on the original binding", async ({
  page,
}) => {
  const model = await fixture(page);
  model.staticThreads = false;
  const workflow = "blocked-workflow";
  const stage: Job = {
    ...jobFrom({
      id: "blocked-stage",
      session: "blocked-agent-thread",
      transport: "app-server",
      role: "operator",
      prompt: "Research",
    }),
    workflow,
  };
  model.jobs.push(stage);
  model.workflows.push({
    id: workflow,
    state: "submitted",
    execution_mode: "native",
    threads: [
      {
        step: "agent",
        state: "ready",
        thread_id: stage.session,
        recovery_error: "history_unavailable",
      },
    ],
  });
  model.sessions.push({
    id: "blocked-session",
    name: "Research session",
    workspace_id: "alpha",
    thread_id: "blocked-reusable-thread",
    state: "ready",
    created: now,
    updated: now,
    available: false,
    configuration_available: true,
    connected: false,
    busy: false,
    can_pause: true,
    can_resume: false,
    can_retire: true,
    recovery_error: "history_unavailable",
  });
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("task-row-" + workflow).click();
  await expect(page.getByTestId("runtime-recovery-blocked")).toBeVisible();
  await expect(page.getByTestId("runtime-recovery-agent")).toBeVisible();
  await expect(page.getByTestId("open-review")).toBeEnabled();
  await page.getByTestId("nav-conversations").click();
  await expect(page.getByTestId("session-recovery-blocked")).toBeVisible();
  await expect(page.getByTestId("use-thread")).toBeDisabled();
  await expect(page.getByTestId("retire-thread")).toBeEnabled();
  expect(model.submissions).toHaveLength(0);
  expect(model.creations).toHaveLength(0);
  expect(stage.turn).toBeNull();
  expect(stage.state).toBe("queued");
});

test("active turn controls preserve exact identity and never mark runtime complete", async ({
  page,
}) => {
  const model = await fixture(page);
  const job = jobFrom({
    id: "running-fixture",
    session: "primary-thread",
    transport: "app-server",
    role: "operator",
    prompt: "Controlled turn",
  });
  job.state = "running";
  job.turn = "turn-a";
  model.jobs.push(job);
  model.activeTurn = "turn-a";
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("task-row-" + job.id).click();
  await page.getByTestId("open-turn-control").click();
  await expect(page.getByTestId("steer-turn")).toBeDisabled();
  await page.getByTestId("steering-input").fill("Check the evidence");
  await page.getByTestId("steer-turn").click();
  await expect.poll(() => model.controls.length).toBe(1);
  expect(model.controls[0]).toEqual({
    thread_id: "primary-thread",
    turn_id: "turn-a",
    action: "steer",
    text: "Check the evidence",
  });
  await expect(page.getByTestId("steering-input")).toHaveValue("");
  expect(job.state).toBe("running");
  model.rejectControl = true;
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("interrupt-turn").click();
  await expect(page.getByTestId("operator-error")).toBeVisible();
  expect(model.controls[1]).toEqual({
    thread_id: "primary-thread",
    turn_id: "turn-a",
    action: "interrupt",
  });
  expect(job.state).toBe("running");
  await page.getByTestId("steering-input").fill("Stale input");
  job.turn = "turn-b";
  model.activeTurn = "turn-b";
  model.rejectControl = false;
  await page.getByTestId("task-refresh").click();
  await expect(page.getByTestId("steering-input")).toHaveValue("");
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("interrupt-turn").click();
  await expect.poll(() => model.controls.length).toBe(3);
  expect(model.controls[2]).toEqual({
    thread_id: "primary-thread",
    turn_id: "turn-b",
    action: "interrupt",
  });
  expect(job.state).toBe("running");
  model.activeTurn = null;
  await page.getByTestId("task-refresh").click();
  await expect(page.getByTestId("open-turn-control")).toHaveCount(0);
});

test("decline-only and expired approvals never send unauthorized acceptance", async ({ page }) => {
  const model = await fixture(page);
  model.approvals = [
    {
      ...approval,
      allowed_decisions: ["decline"],
      accept_error: "Unsupported permission",
    },
  ];
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-approvals").click();
  const row = page.getByTestId("approval-" + approval.id);
  await expect(row.getByTestId("approval-restriction")).toBeVisible();
  await expect(row.getByTestId("approve-once")).toBeDisabled();
  expect(model.decisions).toHaveLength(0);
  model.rejectApproval = true;
  await row.getByTestId("decline-approval").click();
  await expect(page.getByTestId("operator-error")).toBeVisible();
  expect(model.decisions[0]).toEqual({
    id: approval.id,
    digest: approval.digest,
    decision: "decline",
  });
  model.rejectApproval = false;
  model.approvals = [{ ...model.approvals[0], expires_in: 0 }];
  await expect(row.getByTestId("decline-approval")).toBeDisabled({
    timeout: 6000,
  });
  expect(model.decisions).toHaveLength(1);
  model.approvals = [{ ...model.approvals[0], expires_in: 90 }];
  await expect(row.getByTestId("decline-approval")).toBeEnabled({
    timeout: 6000,
  });
  await row.getByTestId("decline-approval").click();
  await expect(row).toHaveCount(0);
  expect(model.decisions).toHaveLength(2);
});

test("queued cancellation and uncertain failure require independent evidence", async ({ page }) => {
  const model = await fixture(page);
  const queued = jobFrom({
    id: "cancel-fixture",
    session: "primary-thread",
    transport: "app-server",
    role: "operator",
    prompt: "Cancel before dispatch",
  });
  const uncertain = jobFrom({
    id: "fail-fixture",
    session: "primary-thread",
    transport: "app-server",
    role: "operator",
    prompt: "Reconcile failure",
  });
  uncertain.state = "uncertain";
  model.jobs.push(queued, uncertain);
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("task-row-" + queued.id).click();
  await page.getByTestId("open-review").click();
  await expect(page.getByTestId("review-cancel")).toBeDisabled();
  await page.getByTestId("review-evidence").fill("Cancelled before dispatch");
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("review-cancel").click();
  await expect.poll(() => queued.state).toBe("cancelled");
  expect(model.reviews[0]).toEqual({
    id: queued.id,
    decision: "cancelled",
    evidence: "Cancelled before dispatch",
  });
  await page.getByTestId("task-row-" + uncertain.id).click();
  await page.getByTestId("open-review").click();
  await expect(page.getByTestId("review-fail")).toBeDisabled();
  await page.getByTestId("review-evidence").fill("Verified runtime did not deliver");
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("review-fail").click();
  await expect.poll(() => uncertain.state).toBe("failed");
  expect(model.reviews[1]).toEqual({
    id: uncertain.id,
    decision: "failed",
    evidence: "Verified runtime did not deliver",
  });
  expect(model.submissions).toHaveLength(0);
});

test("CLI continuation uses exact observed turn and respects advertised capability", async ({
  page,
}) => {
  const model = await fixture(page);
  model.hookEnabled = false;
  const base = { source: "hook", kind: "UserPromptSubmit", at: now };
  await page.routeWebSocket("**/ws/v1/events", (socket) => {
    socket.onMessage(() =>
      socket.send(
        JSON.stringify({
          events: [
            { ...base, seq: 1, session_id: "cli-session", turn_id: "cli-turn" },
            {
              ...base,
              seq: 2,
              session_id: "primary-thread",
              turn_id: "managed-turn",
            },
          ],
        }),
      ),
    );
  });
  await page.goto("/");
  await unlock(page);
  await expect(page.getByTestId("mode-hook")).toBeDisabled();
  await page.getByTestId("connections").click();
  await page.getByTestId("observer-token").fill("fixture-read");
  await page.getByTestId("connect-observer").click();
  await page.getByTestId("nav-observer").click();
  await expect(page.getByTestId("event-1")).toBeVisible();
  model.hookEnabled = true;
  await page.getByTestId("nav-tasks").click();
  await page.getByTestId("task-refresh").click();
  await page.getByTestId("mode-hook").click();
  await expect(page.getByTestId("hook-target").locator("option")).toHaveCount(2);
  await page.getByTestId("hook-target").selectOption("1");
  await page.getByTestId("task-instruction").fill("Continue the observed turn");
  await page.getByTestId("queue-task").click();
  await expect.poll(() => model.submissions.length).toBe(1);
  expect(model.submissions[0]).toMatchObject({
    session: "cli-session",
    transport: "hook",
    after_turn: "cli-turn",
  });
  await page.getByTestId("task-instruction").fill("Must not submit after revocation");
  model.hookEnabled = false;
  await page.getByTestId("task-refresh").click();
  await expect(page.getByTestId("mode-hook")).toBeDisabled();
  await expect(page.getByTestId("queue-task")).toBeDisabled();
  expect(model.submissions).toHaveLength(1);
});

test("ambiguous delivery reconciliation clears only the UI warning without replay", async ({
  page,
}) => {
  const model = await fixture(page);
  model.failNextSubmission = true;
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("task-instruction").fill("Inspect before new work");
  await page.getByTestId("queue-task").click();
  await expect(page.getByTestId("delivery-uncertain")).toBeVisible();
  await expect(page.getByTestId("queue-task")).toBeDisabled();
  const firstDialog = page.waitForEvent("dialog");
  const firstClick = page.getByTestId("reconcile-delivery").click();
  await (await firstDialog).dismiss();
  await firstClick;
  await expect(page.getByTestId("delivery-uncertain")).toBeVisible();
  await expect(page.getByTestId("reconcile-delivery")).toBeEnabled();
  const secondDialog = page.waitForEvent("dialog");
  const secondClick = page.getByTestId("reconcile-delivery").click();
  await (await secondDialog).accept();
  await secondClick;
  await expect(page.getByTestId("delivery-uncertain")).toHaveCount(0);
  expect(model.submissions).toHaveLength(1);
  await expect(page.getByTestId("task-row-" + model.jobs[0].id)).toBeVisible();
});

test("backend offline and revoked operator credentials block mutations until fresh authorization", async ({
  page,
}) => {
  const model = await fixture(page);
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("task-instruction").fill("Protected action");
  await expect(page.getByTestId("queue-task")).toBeEnabled();
  model.offline = true;
  await page.getByTestId("connections").click();
  await page.getByTestId("check-backend").click();
  await expect(page.getByTestId("backend-offline")).toBeVisible();
  await page.getByTestId("nav-tasks").click();
  await expect(page.getByTestId("queue-task")).toHaveCount(0);
  model.offline = false;
  model.authorized = false;
  await page.getByTestId("connections").click();
  await page.getByTestId("check-backend").click();
  await page.getByTestId("nav-tasks").click();
  await expect(page.getByTestId("operator-token")).toBeVisible();
  expect(model.submissions).toHaveLength(0);
  model.authorized = true;
  await unlock(page);
  await page.getByTestId("task-instruction").fill("Authorized after recheck");
  await expect(page.getByTestId("queue-task")).toBeEnabled();
  await page.getByTestId("connections").click();
  await page.getByTestId("lock-operator").click();
  await page.getByTestId("nav-tasks").click();
  await expect(page.getByTestId("operator-token")).toBeVisible();
  expect(model.submissions).toHaveLength(0);
});

test("scheduled task preserves UTC, predecessor and explicit runtime policy then cancels", async ({
  page,
}) => {
  const model = await fixture(page);
  const prior = jobFrom({
    id: "prior-accepted",
    session: "primary-thread",
    transport: "app-server",
    role: "operator",
    prompt: "Accepted predecessor",
  });
  prior.state = "accepted";
  model.jobs.push(prior);
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("task-instruction").fill("Future task with an accepted predecessor");
  await page.getByTestId("task-scheduling").click();
  const local = "2030-04-15T10:30";
  const utc = await page.evaluate((value) => new Date(value).toISOString(), local);
  await page.getByTestId("task-due").fill(local);
  await page.getByTestId("predecessor-" + prior.id).check();
  await page.getByTestId("runtime-only").check();
  await page.getByTestId("queue-task").click();
  await expect.poll(() => model.submissions.length).toBe(1);
  expect(model.submissions[0]).toMatchObject({
    due: utc,
    depends_on: [prior.id],
    completion_policy: "runtime_completed",
  });
  const job = model.jobs[0];
  await page.getByTestId("nav-schedules").click();
  await expect(page.getByTestId("scheduled-" + job.id)).toBeVisible();
  await page
    .getByTestId("scheduled-" + job.id)
    .getByTestId("scheduled-open")
    .click();
  await page.getByTestId("open-review").click();
  await page.getByTestId("review-evidence").fill("Scheduled work no longer required");
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("review-cancel").click();
  await expect.poll(() => job.state).toBe("cancelled");
  await page.getByTestId("nav-schedules").click();
  await expect(page.getByTestId("scheduled-" + job.id)).toHaveCount(0);
});

test("fact lookup validates JSON, handles provider failure and never submits or reviews a job", async ({
  page,
}) => {
  const model = await fixture(page);
  model.factProviders = [{ name: "plan-x", tool: "query" }];
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("connections").click();
  await page.getByTestId("fact-provider").selectOption("plan-x");
  await page.getByTestId("fact-arguments").fill("[]");
  await page.getByTestId("read-fact").click();
  await expect(page.getByTestId("fact-error")).toBeVisible();
  expect(model.factRequests).toHaveLength(0);
  await page.getByTestId("fact-arguments").fill('{"work_item":"audit"}');
  model.failFact = true;
  await page.getByTestId("read-fact").click();
  await expect(page.getByTestId("fact-error")).toBeVisible();
  expect(model.factRequests[0]).toEqual({
    provider: "plan-x",
    arguments: { work_item: "audit" },
  });
  model.failFact = false;
  await page.getByTestId("read-fact").click();
  await expect(page.getByTestId("fact-result")).toBeVisible();
  expect(model.factRequests).toHaveLength(2);
  expect(model.submissions).toHaveLength(0);
  expect(model.reviews).toHaveLength(0);
  await page.getByTestId("lock-operator").click();
  await expect(page.getByTestId("fact-result")).toHaveCount(0);
});

test("five-role static template sends correct fanout and audit join", async ({ page }) => {
  const model = await fixture(page);
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-teams").click();
  await page.getByTestId("team-mode-static").click();
  await page.getByTestId("team-template-engineering").click();
  await expect(page.getByTestId("team-step")).toHaveCount(5);
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("queue-team").click();
  await expect.poll(() => model.teams.length).toBe(1);
  const steps = model.teams[0].steps;
  expect(steps.map((item) => item.role)).toEqual([
    "architect",
    "analyst",
    "backend",
    "frontend",
    "auditor",
  ]);
  expect(steps[0].depends_on).toEqual([]);
  expect(steps[1].depends_on).toEqual([steps[0].id]);
  expect(steps[2].depends_on).toEqual([steps[1].id]);
  expect(steps[3].depends_on).toEqual([steps[1].id]);
  expect(new Set(steps[4].depends_on)).toEqual(new Set([steps[2].id, steps[3].id]));
  expect(model.teams[0].workspace_id).toBeUndefined();
});

test("task search and state filter expose correct records without mutating ledger", async ({
  page,
}) => {
  const model = await fixture(page);
  const queued = jobFrom({
    id: "search-queued",
    session: "primary-thread",
    transport: "app-server",
    role: "operator",
    prompt: "Compile alpha",
  });
  const completed = jobFrom({
    id: "search-finished",
    session: "primary-thread",
    transport: "app-server",
    role: "operator",
    prompt: "Inspect beta",
  });
  completed.state = "accepted";
  model.jobs.push(queued, completed);
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("task-filter-active").click();
  await expect(page.getByTestId("task-row-" + queued.id)).toBeVisible();
  await expect(page.getByTestId("task-row-" + completed.id)).toHaveCount(0);
  await page.getByTestId("task-filter-finished").click();
  await expect(page.getByTestId("task-row-" + completed.id)).toBeVisible();
  await page.getByTestId("task-search").fill("alpha");
  await expect(page.getByTestId("task-row-" + completed.id)).toHaveCount(0);
  await page.getByTestId("task-filter-all").click();
  await expect(page.getByTestId("task-row-" + queued.id)).toBeVisible();
  expect(model.reviews).toHaveLength(0);
  expect(model.submissions).toHaveLength(0);
});

test("task fact reference is explicitly appended without automatic acceptance", async ({
  page,
}) => {
  const model = await fixture(page);
  model.factProviders = [{ name: "plan-x", tool: "query" }];
  const job = jobFrom({
    id: "fact-review",
    session: "primary-thread",
    transport: "app-server",
    role: "operator",
    prompt: "Inspect external evidence",
  });
  job.state = "verifying";
  job.turn = "fact-turn";
  model.jobs.push(job);
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("task-row-" + job.id).click();
  await page.getByTestId("open-review").click();
  const panel = page.getByTestId("fact-panel");
  await panel.getByTestId("fact-provider").selectOption("plan-x");
  await panel.getByTestId("fact-arguments").fill('{"id":"external-work"}');
  await panel.getByTestId("read-fact").click();
  await expect(panel.getByTestId("fact-digest")).toBeVisible();
  await expect(page.getByTestId("review-accept")).toBeDisabled();
  expect(model.reviews).toHaveLength(0);
  await panel.getByTestId("fact-reference").click();
  const value = await page.getByTestId("review-evidence").inputValue();
  expect(value).toContain("c".repeat(64));
  expect(value).toContain("plan-x/query");
  expect(value).not.toContain("fixture evidence");
  expect(model.reviews).toHaveLength(0);
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("review-accept").click();
  await expect.poll(() => job.state).toBe("accepted");
  expect(model.reviews[0]).toEqual({
    id: job.id,
    decision: "accepted",
    evidence: value,
  });
});

test("live output is replaced by terminal evidence and suppressed when capture is revoked", async ({
  page,
}) => {
  const model = await fixture(page);
  const job = jobFrom({
    id: "live-fixture",
    session: "primary-thread",
    transport: "app-server",
    role: "operator",
    prompt: "Observe exact turn",
  });
  job.state = "running";
  job.turn = "live-turn";
  model.jobs.push(job);
  model.activeTurn = "live-turn";
  await page.routeWebSocket("**/ws/v1/events", (socket) =>
    socket.onMessage(() =>
      socket.send(
        JSON.stringify({
          events: [
            {
              seq: 1,
              source: "app-server",
              kind: "item/agentMessage/delta",
              at: now,
              session_id: job.session,
              turn_id: job.turn,
              delta: "Live part",
            },
            {
              seq: 2,
              source: "app-server",
              kind: "item/agentMessage/delta",
              at: now,
              session_id: job.session,
              turn_id: "different-turn",
              delta: "Different result",
            },
          ],
        }),
      ),
    ),
  );
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("connections").click();
  await page.getByTestId("observer-token").fill("fixture-read");
  await page.getByTestId("connect-observer").click();
  await page.getByTestId("nav-tasks").click();
  await page.getByTestId("task-row-" + job.id).click();
  await expect(page.getByTestId("live-output")).toBeVisible();
  expect(await page.getByTestId("live-output").locator("pre").innerText()).toBe("Live part");
  model.truncatedEvidence = true;
  job.state = "verifying";
  model.activeTurn = null;
  await page.getByTestId("task-refresh").click();
  await expect(page.getByTestId("runtime-output")).toBeVisible();
  await expect(page.getByTestId("output-truncated")).toBeVisible();
  await expect(page.getByTestId("live-output")).toHaveCount(0);
  model.captureText = false;
  await page.getByTestId("task-refresh").click();
  await expect(page.getByTestId("runtime-output")).toHaveCount(0);
  await expect(page.getByTestId("live-output")).toHaveCount(0);
  expect(model.reviews).toHaveLength(0);
});

test("observer filters by session and event, disconnects and clears the buffer", async ({
  page,
}) => {
  await fixture(page);
  const requests: number[] = [];
  await page.routeWebSocket("**/ws/v1/events", (socket) =>
    socket.onMessage((message) => {
      requests.push(JSON.parse(String(message)).after);
      socket.send(
        JSON.stringify({
          events: [
            {
              seq: 1,
              source: "hook",
              kind: "UserPromptSubmit",
              at: now,
              session_id: "alpha",
            },
            {
              seq: 2,
              source: "hook",
              kind: "Stop",
              at: now,
              session_id: "beta",
            },
          ],
        }),
      );
    }),
  );
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("connections").click();
  await page.getByTestId("observer-token").fill("fixture-read");
  await page.getByTestId("connect-observer").click();
  await page.getByTestId("nav-observer").click();
  await expect(page.getByTestId("event-1")).toBeVisible();
  await page.getByTestId("observer-session").selectOption("beta");
  await expect(page.getByTestId("event-1")).toHaveCount(0);
  await expect(page.getByTestId("event-2")).toBeVisible();
  await page.getByTestId("observer-kind").fill("UserPromptSubmit");
  await expect(page.getByTestId("event-2")).toHaveCount(0);
  await page.getByTestId("connections").click();
  await page.getByTestId("disconnect-observer").click();
  await page.getByTestId("nav-observer").click();
  await expect(page.getByTestId("event-1")).toBeVisible();
  await page.getByTestId("connections").click();
  await page.getByTestId("clear-observer").click();
  await page.getByTestId("nav-observer").click();
  await expect(page.getByTestId("event-1")).toHaveCount(0);
  await expect(page.getByTestId("event-2")).toHaveCount(0);
  expect(requests).toEqual([0]);
});

test("stale profile edits never overwrite a newer saved asset", async ({ page }) => {
  const model = await fixture(page);
  model.compositionEnabled = true;
  model.profilesEnabled = true;
  const original: Profile = {
    id: "existing-profile",
    revision: 1,
    kind: "role",
    name: "Reviewer",
    updated: now,
    content: { name: "Reviewer", base_prompt: "Review first version" },
  };
  model.profiles.push(original);
  model.profileHistory.set(original.id + ":1", original);
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-teams").click();
  await page.getByTestId("team-composition").click();
  await page.getByTestId("profile-select").selectOption(original.id);
  await page.getByTestId("profile-load").click();
  await expect(page.getByTestId("profile-save-revision")).toBeEnabled();
  await page.getByTestId("plan-role-base").fill("Unsaved local edit");
  const concurrent: Profile = {
    ...original,
    revision: 2,
    content: { name: "Reviewer", base_prompt: "Concurrent reviewed version" },
  };
  model.profiles[0] = concurrent;
  model.profileHistory.set(original.id + ":2", concurrent);
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("profile-save-revision").click();
  await expect(page.getByTestId("operator-error")).toBeVisible();
  expect(model.profiles[0]).toEqual(concurrent);
  expect(model.profileSaves).toHaveLength(0);
  await page.getByTestId("profile-refresh").click();
  await page.getByTestId("profile-load").click();
  await expect(page.getByTestId("plan-role")).toHaveCount(2);
  await expect(page.getByTestId("plan-role-base").nth(1)).toHaveValue(
    concurrent.content.base_prompt,
  );
  await page.getByTestId("plan-role-base").nth(1).fill("Reviewed third version");
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("profile-save-revision").click();
  await expect.poll(() => model.profiles[0].revision).toBe(3);
  expect(model.profileSaves[0].expected_revision).toBe(2);
  expect(model.profileHistory.get(original.id + ":1")).toEqual(original);
  expect(model.profileHistory.get(original.id + ":2")).toEqual(concurrent);
  expect(model.plans).toHaveLength(0);
  expect(model.creations).toHaveLength(0);
});

test("mobile Stop events refresh authority and lead to explicit ledger reconciliation", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const model = await fixture(page);
  model.interactiveEnabled = true;
  let sendEvent: ((kind: string, seq: number) => void) | undefined;
  await page.routeWebSocket("**/ws/v1/events", (socket) => {
    socket.onMessage(() => {
      socket.send(JSON.stringify({ events: [] }));
      sendEvent = (kind, seq) =>
        socket.send(
          JSON.stringify({
            events: [
              {
                seq,
                source: "buddy",
                kind,
                session_id: "native-cli",
                turn_id: "native-turn",
                at: now,
              },
            ],
          }),
        );
    });
  });
  await page.goto("/");
  await expect(page.getByTestId("nav-tasks")).toHaveAttribute("aria-current", "page");
  await expect(page.getByTestId("stop-continue")).toHaveCount(0);
  await page.getByTestId("operator-token").fill(credential);
  await page.getByTestId("operator-unlock").click();
  await expect(page.getByTestId("stop-empty")).toBeVisible();
  await page.getByTestId("connections").click();
  await page.getByTestId("observer-token").fill("fixture-read");
  await page.getByTestId("connect-observer").click();
  await expect.poll(() => Boolean(sendEvent)).toBe(true);
  await page.getByTestId("nav-tasks").click();
  const target = {
    id: "live-stop",
    session_id: "native-cli",
    turn_id: "native-turn",
    expires_at: new Date(Date.now() + 60_000).toISOString(),
    observation_id: "live-stop-observation",
    context_digest: "fixture-digest",
    source: "hook" as const,
    chain: 0,
  };
  model.stopInteractions = [target];
  sendEvent?.("interaction.opened", 1);
  await expect(page.getByTestId("stop-target")).toHaveValue(target.id);
  await expect(page.getByTestId("stop-continue")).toBeEnabled();
  await page.getByTestId("stop-prompt").fill("Run the integration checks");
  await page.getByTestId("stop-continue").click();
  await expect(page.getByTestId("stop-empty")).toBeVisible();
  expect(model.stopDecisions).toEqual([
    { id: target.id, action: "continue", prompt: "Run the integration checks" },
  ]);
  await page.getByTestId("stop-review-fixture-hook-claim").click();
  await page.getByTestId("open-review").click();
  await expect(page.getByTestId("review-accept")).toBeDisabled();
  await page.getByTestId("review-evidence").fill("Verified the CLI result locally");
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("review-accept").click();
  await expect(page.getByTestId("stop-reconciliation")).toHaveCount(0);
  expect(model.reviews).toEqual([
    {
      id: "fixture-hook-claim",
      decision: "accepted",
      evidence: "Verified the CLI result locally",
    },
  ]);
});

test("replayed Stop events cannot restore a closed window; Allow stop sends one decision", async ({
  page,
}) => {
  const model = await fixture(page);
  model.interactiveEnabled = true;
  let connectionCount = 0;
  let disconnect: (() => void) | undefined;
  const target = {
    id: "replay-stop",
    session_id: "native-cli",
    turn_id: "native-turn",
    expires_at: new Date(Date.now() + 60_000).toISOString(),
    observation_id: "replay-stop-observation",
    context_digest: "fixture-digest",
    source: "hook" as const,
    chain: 0,
  };
  model.stopInteractions = [target];
  const row = {
    seq: 1,
    source: "buddy",
    kind: "interaction.opened",
    session_id: target.session_id,
    turn_id: target.turn_id,
    at: now,
  };
  await page.routeWebSocket("**/ws/v1/events", (socket) => {
    socket.onMessage(() => {
      connectionCount++;
      socket.send(JSON.stringify({ events: [row] }));
      disconnect = () => socket.close({ code: 1011 });
    });
  });
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("connections").click();
  await page.getByTestId("observer-token").fill("fixture-read");
  await page.getByTestId("connect-observer").click();
  await expect.poll(() => connectionCount).toBe(1);
  await page.getByTestId("nav-tasks").click();
  await expect(page.getByTestId("stop-target")).toHaveValue(target.id);
  await page.getByTestId("stop-allow").click();
  await expect(page.getByTestId("stop-empty")).toBeVisible();
  disconnect?.();
  await expect.poll(() => connectionCount).toBe(2);
  await expect(page.getByTestId("stop-target")).toHaveCount(0);
  await expect(page.getByTestId("stop-continue")).toHaveCount(0);
  expect(model.stopDecisions).toEqual([{ id: target.id, action: "stop" }]);
  expect(model.jobs).toHaveLength(0);
});

test("App Server continuation window continues with the default prompt", async ({ page }) => {
  const model = await fixture(page);
  model.interactiveEnabled = true;
  const target = {
    id: "app-server-stop",
    session_id: "thread-1",
    turn_id: "turn-1",
    expires_at: new Date(Date.now() + 60_000).toISOString(),
    observation_id: "app-server-observation",
    context_digest: "fixture-digest",
    source: "app-server" as const,
    chain: 1,
  };
  model.stopInteractions = [target];
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-tasks").click();
  await expect(page.getByTestId("stop-target")).toHaveValue(target.id);
  await expect(page.getByTestId("stop-context-mismatch")).toHaveCount(0);
  await expect(page.getByTestId("stop-continue")).toBeEnabled();
  await page.getByTestId("stop-continue").click();
  await expect(page.getByTestId("stop-empty")).toBeVisible();
  expect(model.stopDecisions).toEqual([{ id: target.id, action: "continue", prompt: "" }]);
});

test("notification navigation requires operator authorization before exposing live controls", async ({
  page,
}) => {
  const model = await fixture(page);
  model.interactiveEnabled = true;
  model.stopInteractions = [
    {
      id: "push-stop",
      session_id: "native-cli",
      turn_id: "native-turn",
      expires_at: new Date(Date.now() + 60_000).toISOString(),
      observation_id: "push-stop-observation",
      context_digest: "fixture-digest",
      source: "hook" as const,
      chain: 0,
    },
  ];
  await page.goto("/");
  await page.getByTestId("nav-observer").click();
  await page.evaluate(() => {
    navigator.serviceWorker.dispatchEvent(
      new MessageEvent("message", {
        data: { type: "buddy.notification" },
      }),
    );
  });
  await expect(page.getByTestId("operator-token")).toBeVisible();
  await expect(page.getByTestId("stop-continue")).toHaveCount(0);
  expect(model.requests).toHaveLength(0);
  await unlock(page);
  await page.getByTestId("nav-observer").click();
  await page.evaluate(() => {
    navigator.serviceWorker.dispatchEvent(
      new MessageEvent("message", {
        data: { type: "buddy.notification" },
      }),
    );
  });
  await expect(page.getByTestId("stop-target")).toHaveValue("push-stop");
  expect(model.stopDecisions).toHaveLength(0);
});

test("Stop context shows only the exact verified observation and blocks conflicting text", async ({
  page,
}) => {
  const model = await fixture(page);
  model.interactiveEnabled = true;
  let publish: ((events: object[]) => void) | undefined;
  await page.routeWebSocket("**/ws/v1/events", (socket) => {
    socket.onMessage(() => {
      socket.send(JSON.stringify({ events: [] }));
      publish = (events) => socket.send(JSON.stringify({ events }));
    });
  });
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("connections").click();
  await page.getByTestId("observer-token").fill("fixture-read");
  await page.getByTestId("connect-observer").click();
  await expect.poll(() => Boolean(publish)).toBe(true);
  await page.getByTestId("nav-tasks").click();
  const text = "Verified assistant context";
  const digest = await page.evaluate(async (value) => {
    const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value));
    return Array.from(new Uint8Array(bytes), (byte) => byte.toString(16).padStart(2, "0")).join("");
  }, text);
  const target = {
    id: "context-window",
    session_id: "native-cli",
    turn_id: "native-turn",
    expires_at: new Date(Date.now() + 60_000).toISOString(),
    observation_id: "verified-observation",
    context_digest: digest,
    source: "hook" as const,
    chain: 0,
  };
  const event = {
    seq: 1,
    id: target.observation_id,
    source: "hook" as const,
    kind: "Stop",
    session_id: target.session_id,
    turn_id: target.turn_id,
    at: now,
    last_assistant_message: text,
  };
  model.stopInteractions = [target];
  publish?.([
    event,
    { ...event, seq: 2, id: "other-observation", last_assistant_message: "Other" },
  ]);
  await expect(page.getByTestId("stop-context")).toBeVisible();
  // Exact runtime evidence, not cosmetic UI copy.
  expect((await page.getByTestId("stop-context").textContent())?.trim()).toBe(text);
  await page.getByTestId("stop-prompt").fill("Continue after verified context");
  await expect(page.getByTestId("stop-continue")).toBeEnabled();
  model.stopInteractions = [{ ...target, observation_id: "other-observation" }];
  publish?.([{ ...event, seq: 3, source: "buddy", kind: "interaction.opened", id: "hint" }]);
  await expect(page.getByTestId("stop-context-mismatch")).toBeVisible();
  await expect(page.getByTestId("stop-context")).toHaveCount(0);
  await expect(page.getByTestId("stop-continue")).toBeDisabled();
  await expect(page.getByTestId("stop-allow")).toBeEnabled();
  expect(model.stopDecisions).toHaveLength(0);
});

test("language defaults to English, switches to Chinese and persists across reload", async ({
  page,
}) => {
  await fixture(page);
  await page.goto("/");
  await expect(page.getByTestId("nav-tasks")).toContainText("Tasks");
  await expect(page.getByTestId("locale-en")).toHaveAttribute("aria-pressed", "true");
  await page.getByTestId("locale-zh-CN").click();
  await expect(page.getByTestId("nav-tasks")).toContainText("任务");
  await expect(page.getByTestId("nav-settings")).toContainText("设置");
  await expect(page.getByTestId("locale-zh-CN")).toHaveAttribute("aria-pressed", "true");
  await page.reload();
  await expect(page.getByTestId("nav-tasks")).toContainText("任务");
  await page.getByTestId("locale-en").click();
  await expect(page.getByTestId("nav-tasks")).toContainText("Tasks");
  await page.reload();
  await expect(page.getByTestId("nav-tasks")).toContainText("Tasks");
});

test("settings connected threads lists a busy thread whose session is unavailable", async ({
  page,
}) => {
  const model = await fixture(page);
  // A connected, busy thread whose managed session is not available
  // (recovery error) must still be listed and steerable in Settings;
  // hiding it makes the panel claim nothing is connected.
  model.sessions.push({ ...chatSession(), recovery_error: "binding lost", busy: true });
  model.activeTurn = "fixture-turn";
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("connections").click();
  const panel = page.getByTestId("connected-threads");
  await expect(panel).toContainText("Connected threads");
  await expect(panel).not.toContainText("No owned App Server thread is currently connected.");
  await expect(panel.locator("select")).toHaveValue("primary-thread");
  await expect(panel).toContainText("Active turn: fixture-turn");
  await expect(page.getByTestId("active-turn-steering")).toBeVisible();
  // Layout: the panel hugs its content in the Settings grid instead of
  // stretching to the taller sibling panel's row height.
  await page.setViewportSize({ width: 1280, height: 900 });
  expect(["start", "flow-start", "flex-start"]).toContain(
    await panel.evaluate((el) => getComputedStyle(el).alignSelf),
  );
  const panelBox = await panel.boundingBox();
  const siblingBox = await page.locator("main section.panel").first().boundingBox();
  expect(panelBox!.height).toBeLessThan(siblingBox!.height);
  await page.getByTestId("locale-zh-CN").click();
  await expect(panel).toContainText("已连接的 thread");
  await page.getByTestId("locale-en").click();
  // Disconnect: the empty state appears and the stale selection is dropped,
  // so reconnecting selects the thread again instead of a blank control.
  model.staticThreads = false;
  model.activeTurn = null;
  await expect(panel).toContainText("No owned App Server thread is currently connected.", {
    timeout: 10000,
  });
  model.staticThreads = true;
  model.activeTurn = "fixture-turn";
  await expect(panel.locator("select")).toHaveValue("primary-thread", { timeout: 10000 });
  await expect(page.getByTestId("active-turn-steering")).toBeVisible();
});

test("background polling does not override explicit mode selection or jump the page", async ({
  page,
}) => {
  const model = await fixture(page);
  // Owner configuration: dynamic teams available, no configured role
  // threads. The builder auto-defaults to Independent threads, but an
  // explicit click on Configured roles must stick across poll ticks
  // instead of bouncing back and reflowing the page every 2.5s.
  model.staticThreads = false;
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-teams").click();
  await expect(page.getByTestId("team-mode-dynamic")).toHaveAttribute("aria-pressed", "true");
  await page.getByTestId("team-mode-static").click();
  await expect(page.getByTestId("team-mode-static")).toHaveAttribute("aria-pressed", "true");
  const builder = page.getByTestId("team-builder");
  const before = await builder.boundingBox();
  await page.waitForTimeout(5600);
  await expect(page.getByTestId("team-mode-static")).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByTestId("team-workspace-select")).toHaveCount(0);
  const after = await builder.boundingBox();
  expect(Math.abs(after!.y - before!.y)).toBeLessThanOrEqual(1);
  expect(Math.abs(after!.height - before!.height)).toBeLessThanOrEqual(1);
  await page.getByTestId("locale-zh-CN").click();
  await expect(page.getByTestId("team-mode-static")).toContainText("已配置角色");
  await expect(page.getByTestId("team-mode-static")).toHaveAttribute("aria-pressed", "true");
  await page.getByTestId("locale-en").click();
  // Same poll ticks in another view: explicit transport choice and typed
  // input survive background refreshes.
  await page.getByTestId("nav-tasks").click();
  await page.getByTestId("mode-hook").click();
  await expect(page.getByTestId("mode-hook")).toHaveAttribute("aria-pressed", "true");
  await page.getByTestId("task-instruction").fill("keep this draft");
  await page.waitForTimeout(5600);
  await expect(page.getByTestId("mode-hook")).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByTestId("task-instruction")).toHaveValue("keep this draft");
});

test("failed turn shows bounded native error reason in conversation and task detail", async ({
  page,
}) => {
  const model = await fixture(page);
  model.sessions.push(chatSession());
  model.captureText = false;
  const reason = "Usage limit exceeded. " + "Quota detail ".repeat(60);
  model.jobs.push({
    ...jobFrom({
      id: "quota-failed",
      session: "primary-thread",
      transport: "app-server",
      role: "operator",
      prompt: "Run until quota",
    }),
    state: "failed",
    turn: "quota-turn",
    error_message: reason,
    error_info: "usageLimitExceeded",
  });
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-conversations").click();
  await page.getByTestId("open-conversation").click();
  const messageReason = page.getByTestId("message-failure-reason");
  await expect(messageReason).toBeVisible();
  await expect(messageReason).toContainText("usageLimitExceeded");
  await expect(messageReason).toContainText("Usage limit exceeded");
  await messageReason.locator("summary").click();
  await expect(messageReason.locator("pre")).toContainText(reason);
  await page.getByTestId("locale-zh-CN").click();
  await expect(messageReason).toContainText("失败原因");
  await page.getByTestId("locale-en").click();
  await page.getByTestId("message-open-task").click();
  const taskReason = page.getByTestId("task-failure-reason");
  await expect(taskReason).toBeVisible();
  await expect(taskReason).toContainText("Usage limit exceeded");
});

test("conversation composer switches model effort per turn and survives polling", async ({
  page,
}) => {
  const model = await fixture(page);
  model.modelsEnabled = true;
  model.sessions.push({
    ...chatSession(),
    selection: { model: "model-a", provider: "local-a", effort: "low" },
  });
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("nav-conversations").click();
  await page.getByTestId("open-conversation").click();
  const composer = page.getByTestId("conversation-composer");
  // Seeded once from the session default.
  await expect(composer.getByTestId("model-provider")).toHaveValue("local-a");
  await expect(composer.getByTestId("runtime-model")).toHaveValue("model-a");
  await expect(composer.getByTestId("reasoning-effort")).toHaveValue("low");
  await composer.getByTestId("reasoning-effort").selectOption("high");
  // More than two operator poll cycles (2.5s) must not clobber the choice.
  await page.waitForTimeout(5600);
  await expect(composer.getByTestId("reasoning-effort")).toHaveValue("high");
  await expect(composer.getByTestId("runtime-model")).toHaveValue("model-a");
  await page.getByTestId("conversation-instruction").fill("Think harder this turn");
  await page.getByTestId("conversation-send").click();
  await expect.poll(() => model.submissions.length).toBe(1);
  expect(model.submissions[0].selection).toEqual({
    model: "model-a",
    provider: "local-a",
    effort: "high",
  });
  // The ledger entry shows what actually ran for that turn.
  await page.getByTestId("history-refresh").click();
  await expect(page.getByTestId("message-selection")).toContainText("model-a");
  await expect(page.getByTestId("message-selection")).toContainText("high");
  // Clearing runs one turn on native defaults.
  await composer.getByTestId("reset-model-selection").click();
  await page.getByTestId("conversation-instruction").fill("Native defaults this turn");
  await page.getByTestId("conversation-send").click();
  await expect.poll(() => model.submissions.length).toBe(2);
  expect(model.submissions[1].selection).toEqual({});
});

test("pruning previews statistics, confirms with the previewed source and rebinds", async ({
  page,
}) => {
  const model = await fixture(page);
  model.sessions.push(chatSession());
  await page.goto("/");
  await page.getByTestId("operator-token").fill(credential);
  await page.getByTestId("operator-unlock").click();
  await page.getByTestId("nav-conversations").click();
  await page.getByTestId("managed-thread-chat").getByTestId("open-conversation").click();
  await page.getByTestId("prune-history").click();
  await expect(page.getByTestId("prune-preview")).toBeVisible();
  await expect(page.getByTestId("prune-stats")).toContainText("3");
  await expect(page.getByTestId("prune-estimate")).toContainText("9000");
  await page.getByTestId("prune-cancel").click();
  await expect(page.getByTestId("prune-preview")).toHaveCount(0);
  expect(model.prunes).toEqual([]);
  await page.getByTestId("prune-history").click();
  await expect(page.getByTestId("prune-preview")).toBeVisible();
  await page.getByTestId("prune-confirm").click();
  await expect(page.getByTestId("prune-preview")).toHaveCount(0);
  expect(model.prunes).toEqual([{ source_thread_id: "primary-thread" }]);
  await expect(page.getByTestId("conversation-workspace")).toContainText("pruned-thr");
});

test("settings shows codex version lock verdict and warns when unverified", async ({ page }) => {
  const model = await fixture(page);
  model.codexHealth = { version: "0.180.0", platform_os: "linux", verified: false, level: null };
  await page.goto("/");
  await page.getByTestId("connections").click();
  const row = page.getByTestId("codex-version");
  await expect(row).toBeVisible();
  await expect(row).toContainText("0.180.0");
  await expect(row).toContainText("unverified");
  model.codexHealth = {
    version: "0.164.0-alpha.9",
    platform_os: "linux",
    verified: true,
    level: "live",
  };
  await page.getByTestId("check-backend").click();
  await expect(row).toContainText("0.164.0-alpha.9");
  await expect(row).toContainText("verified");
  await expect(row).not.toContainText("unverified");
});
