import { expect, test, type Page } from "@playwright/test";
import type { Job, ManagedSession, NewJob, WorkspaceOption } from "../../src/types/operator";

const credential = "draft-safety-operator";
const now = "2026-12-10T00:00:00Z";

function managedSession(id: string, thread: string): ManagedSession {
  return {
    id,
    name: thread,
    workspace_id: "alpha",
    thread_id: thread,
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

/** A small controlled API: each test changes only the state its interaction observes. */
async function fixture(page: Page) {
  const model = {
    offline: false,
    sessions: [] as ManagedSession[],
    jobs: [] as Job[],
    submissions: [] as NewJob[],
    discoveries: [] as (string | null)[],
    workspaces: [
      { id: "alpha", label: "Alpha", policy: "read-only" },
      { id: "beta", label: "Beta", policy: "read-only" },
    ] as WorkspaceOption[],
  };
  await page.route("**/health", (route) =>
    model.offline
      ? route.abort("failed")
      : route.fulfill({
          json: { status: "ok", mode: "write-enabled", managed_threads: ["primary-thread"] },
        }),
  );
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    if (request.headers().authorization !== "Bearer " + credential)
      return route.fulfill({ status: 401, json: {} });
    const path = new URL(request.url()).pathname.slice("/api/v1/".length);
    if (path === "capabilities")
      return route.fulfill({
        json: {
          contract: 1,
          features: {
            static_jobs: true,
            hook_continuation: false,
            static_teams: true,
            dynamic_teams: true,
            manual_composition: false,
            manual_approvals: false,
            runtime_text: true,
            facts: false,
            model_selection: true,
            provider_selection: true,
            reusable_threads: true,
            conversation_history: true,
            schedule_editing: false,
            automatic_summary: false,
          },
          model_providers: ["local-a", "local-b"],
          workspaces: model.workspaces,
        },
      });
    if (path === "threads")
      return route.fulfill({
        json: {
          configured_threads: ["primary-thread"],
          default_thread: "primary-thread",
          role_threads: {},
          threads: [{ thread_id: "primary-thread", busy: false, active_turn: null }],
          capture_text: true,
          approvals_enabled: false,
        },
      });
    if (path === "sessions") return route.fulfill({ json: { sessions: model.sessions } });
    if (path.startsWith("sessions/") && path.endsWith("/history")) {
      const session = model.sessions.find((item) => item.id === path.split("/")[1]);
      return route.fulfill({
        json: {
          session_id: session?.id,
          thread_id: session?.thread_id,
          capture_text: true,
          entries: [],
          next_cursor: null,
        },
      });
    }
    if (path === "facts") return route.fulfill({ json: { providers: [] } });
    if (path === "approvals") return route.fulfill({ json: { pending: [], history: [] } });
    if (path === "teams/dynamic") return route.fulfill({ json: { enabled: true, workflows: [] } });
    if (path === "models/discover") {
      const body = request.postDataJSON() as { provider: string | null };
      model.discoveries.push(body.provider);
      const id = body.provider === "local-b" ? "model-b" : "model-a";
      return route.fulfill({
        json: { provider: body.provider, models: [{ model: id, label: id, default: true }] },
      });
    }
    if (path === "jobs" && request.method() === "POST") {
      const body = request.postDataJSON() as NewJob;
      model.submissions.push(body);
      const job: Job = {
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
      model.jobs.unshift(job);
      return route.fulfill({ json: job });
    }
    if (path === "jobs") return route.fulfill({ json: { jobs: model.jobs } });
    return route.fulfill({ status: 404, json: {} });
  });
  return model;
}

async function openTasks(page: Page): Promise<void> {
  await page.getByTestId("nav-tasks").click();
  await page.getByTestId("operator-token").fill(credential);
  await page.getByTestId("operator-unlock").click();
  await expect(page.getByTestId("task-composer")).toBeVisible();
}

test("task draft survives navigation and temporary backend loss, and lock removes it", async ({
  page,
}) => {
  const model = await fixture(page);
  await page.goto("/");
  await openTasks(page);
  const instruction = "Retain this unsent instruction across navigation and reconnect";
  await page.getByTestId("task-instruction").fill(instruction);
  await page.getByTestId("task-scheduling").click();
  await page.getByTestId("task-due").fill("2030-04-05T06:07");
  await page.getByTestId("runtime-only").check();
  await page.getByTestId("nav-teams").click();
  await page.getByTestId("nav-tasks").click();
  await expect(page.getByTestId("task-instruction")).toHaveValue(instruction);
  await expect(page.getByTestId("execution-target")).toHaveValue("primary-thread");
  await expect(page.getByTestId("task-due")).toHaveValue("2030-04-05T06:07");
  await expect(page.getByTestId("runtime-only")).toBeChecked();

  model.offline = true;
  await page.getByTestId("connections").click();
  await page.getByTestId("check-backend").click();
  await expect(page.getByTestId("backend-offline")).toBeVisible();
  await page.getByTestId("nav-tasks").click();
  await expect(page.getByTestId("task-composer")).toHaveCount(0);
  model.offline = false;
  await page.getByTestId("connections").click();
  await page.getByTestId("check-backend").click();
  await page.getByTestId("nav-tasks").click();
  await expect(page.getByTestId("task-instruction")).toHaveValue(instruction);
  await expect(page.getByTestId("execution-target")).toHaveValue("primary-thread");
  await expect(page.getByTestId("queue-task")).toBeEnabled();

  await page.getByTestId("connections").click();
  await page.getByTestId("lock-operator").click();
  await openTasks(page);
  await expect(page.getByTestId("task-instruction")).toHaveValue("");
  await expect(page.getByTestId("task-due")).toHaveValue("");
  await expect(page.getByTestId("runtime-only")).not.toBeChecked();
  expect(model.submissions).toHaveLength(0);
});

test("unavailable selected thread retains its identity until the user chooses another", async ({
  page,
}) => {
  const model = await fixture(page);
  model.sessions.push(
    managedSession("session-a", "thread-a"),
    managedSession("session-b", "thread-b"),
  );
  await page.goto("/");
  await openTasks(page);
  const instruction = "This instruction belongs to the explicitly selected thread";
  await page.getByTestId("execution-target").selectOption("thread-a");
  await page.getByTestId("task-instruction").fill(instruction);
  model.sessions[0]!.available = false;
  model.sessions[0]!.recovery_error = "history_unavailable";
  await page.getByTestId("task-refresh").click();
  await expect(page.getByTestId("task-target-error")).toBeVisible();
  await expect(page.getByTestId("execution-target")).toHaveValue("thread-a");
  await expect(page.getByTestId("task-instruction")).toHaveValue(instruction);
  await expect(page.getByTestId("queue-task")).toBeDisabled();
  expect(model.submissions).toHaveLength(0);
  await page.getByTestId("nav-teams").click();
  await page.getByTestId("nav-tasks").click();
  await expect(page.getByTestId("execution-target")).toHaveValue("thread-a");
  await page.getByTestId("execution-target").selectOption("thread-b");
  await page.getByTestId("queue-task").click();
  await expect.poll(() => model.submissions.length).toBe(1);
  expect(model.submissions[0]).toMatchObject({ session: "thread-b", prompt: instruction });
  await expect(page.getByTestId("task-instruction")).toHaveValue("");
});

test("explicit model and unfinished provider selection survive composer remount", async ({
  page,
}) => {
  const model = await fixture(page);
  await page.goto("/");
  await openTasks(page);
  await page.getByTestId("mode-workspace").click();
  await page.getByTestId("task-instruction").fill("Keep explicit runtime intent");
  await page.getByTestId("model-provider").selectOption("local-a");
  await expect(page.getByTestId("runtime-model").locator('option[value="model-a"]')).toHaveCount(1);
  await page.getByTestId("runtime-model").selectOption("model-a");
  await page.getByTestId("nav-teams").click();
  await page.getByTestId("nav-tasks").click();
  await expect(page.getByTestId("model-provider")).toHaveValue("local-a");
  await expect(page.getByTestId("runtime-model")).toHaveValue("model-a");
  await expect(page.getByTestId("queue-task")).toBeEnabled();
  expect(
    model.discoveries.filter((provider) => provider === "local-a").length,
  ).toBeGreaterThanOrEqual(2);

  await page.getByTestId("model-provider").selectOption("local-b");
  await expect(page.getByTestId("runtime-model").locator('option[value="model-b"]')).toHaveCount(1);
  await expect(page.getByTestId("queue-task")).toBeDisabled();
  await page.getByTestId("nav-teams").click();
  await page.getByTestId("nav-tasks").click();
  await expect(page.getByTestId("model-provider")).toHaveValue("local-b");
  await expect(page.getByTestId("runtime-model")).toHaveValue("");
  await expect(page.getByTestId("queue-task")).toBeDisabled();
  await page.getByTestId("runtime-model").selectOption("model-b");
  await expect(page.getByTestId("queue-task")).toBeEnabled();
  expect(model.submissions).toHaveLength(0);
});

test("unavailable workspace is retained instead of changing the destination of a draft", async ({
  page,
}) => {
  const model = await fixture(page);
  await page.goto("/");
  await openTasks(page);
  await page.getByTestId("mode-workspace").click();
  await page
    .getByTestId("task-instruction")
    .fill("Keep this instruction on its original workspace");
  await expect(page.getByTestId("task-workspace-select")).toHaveValue("alpha");
  model.workspaces = model.workspaces.filter((workspace) => workspace.id !== "alpha");
  await page.getByTestId("task-refresh").click();
  await expect(page.getByTestId("task-target-error")).toBeVisible();
  await expect(page.getByTestId("task-workspace-select")).toHaveValue("alpha");
  await expect(page.getByTestId("queue-task")).toBeDisabled();
  await page.getByTestId("nav-teams").click();
  await page.getByTestId("nav-tasks").click();
  await expect(page.getByTestId("task-workspace-select")).toHaveValue("alpha");
  await page.getByTestId("task-workspace-select").selectOption("beta");
  await expect(page.getByTestId("queue-task")).toBeEnabled();
  expect(model.submissions).toHaveLength(0);
});
