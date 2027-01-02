import { expect, test, type Page } from "@playwright/test";
import type { ExecutionPlan, Job, ManagedSession, NewJob } from "../../src/types/operator";

const credential = "validation-safety-operator";
const now = "2026-12-10T00:00:00Z";

function session(id: string): ManagedSession {
  return {
    id,
    name: id,
    workspace_id: "alpha",
    thread_id: "thread-" + id,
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

async function fixture(page: Page) {
  const model = {
    sessions: [session("a"), session("b")],
    jobs: [] as Job[],
    submissions: [] as NewJob[],
    plans: [] as ExecutionPlan[],
    holdNextSubmission: false,
    releaseSubmission: null as (() => void) | null,
  };
  await page.route("**/health", (route) =>
    route.fulfill({
      json: { status: "ok", mode: "write-enabled", managed_threads: [] },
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
            static_teams: true,
            dynamic_teams: true,
            hook_continuation: false,
            manual_composition: true,
            agent_lifecycle: true,
            profile_assets: false,
            ai_planning: false,
            plan_revisions: false,
            workflow_reports: false,
            summary_jobs: false,
            manual_approvals: false,
            runtime_text: true,
            facts: false,
            model_selection: false,
            provider_selection: false,
            reusable_threads: true,
            conversation_history: true,
            schedule_editing: false,
            automatic_summary: false,
          },
          model_providers: [],
          workspaces: [{ id: "alpha", label: "Alpha", policy: "read-only" }],
        },
      });
    if (path === "threads")
      return route.fulfill({
        json: {
          configured_threads: [],
          role_threads: {},
          default_thread: null,
          threads: model.sessions.map((item) => ({
            thread_id: item.thread_id,
            busy: false,
            active_turn: null,
          })),
          capture_text: true,
          approvals_enabled: false,
        },
      });
    if (path === "sessions") return route.fulfill({ json: { sessions: model.sessions } });
    if (path.startsWith("sessions/") && path.endsWith("/history")) {
      const item = model.sessions.find((value) => value.id === path.split("/")[1]);
      return route.fulfill({
        json: {
          session_id: item?.id,
          thread_id: item?.thread_id,
          capture_text: true,
          entries: model.jobs
            .filter((job) => job.session === item?.thread_id)
            .map((job) => ({ job, runtime: null })),
          next_cursor: null,
        },
      });
    }
    if (path === "facts") return route.fulfill({ json: { providers: [] } });
    if (path === "approvals") return route.fulfill({ json: { pending: [], history: [] } });
    if (path === "teams/dynamic") return route.fulfill({ json: { enabled: true, workflows: [] } });
    if (path === "plans") {
      model.plans.push(request.postDataJSON() as ExecutionPlan);
      return route.fulfill({ status: 400, json: {} });
    }
    if (path === "jobs" && request.method() === "POST") {
      const body = request.postDataJSON() as NewJob;
      model.submissions.push(body);
      if (model.holdNextSubmission) {
        model.holdNextSubmission = false;
        await new Promise<void>((resolve) => {
          model.releaseSubmission = resolve;
        });
      }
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
      model.jobs.push(job);
      return route.fulfill({ json: job });
    }
    if (path === "jobs") return route.fulfill({ json: { jobs: model.jobs } });
    return route.fulfill({ status: 404, json: {} });
  });
  return model;
}

async function unlock(page: Page): Promise<void> {
  await page.goto("/");
  await page.getByTestId("operator-token").fill(credential);
  await page.getByTestId("operator-unlock").click();
  await expect(page.getByTestId("operator-unlock")).toBeHidden();
}

async function composition(page: Page): Promise<void> {
  await page.getByTestId("nav-teams").click();
  await page.getByTestId("team-composition").click();
  await page.getByTestId("plan-objective").fill("O");
  await page.getByTestId("plan-failure-policy").selectOption("continue_independent");
  await page.getByTestId("plan-add-role").click();
  await page.getByTestId("plan-role-name").fill("R");
  await page.getByTestId("plan-role-base").fill("B");
  await page.getByTestId("plan-add-agent").click();
  await page.getByTestId("plan-stage").fill("S");
  await page.getByTestId("plan-task").fill("T");
  await page.getByTestId("plan-acceptance").fill("C");
  await expect(page.getByTestId("plan-review")).toBeEnabled();
}

test("acceptance boundaries expose the invalid field and recover without losing the draft", async ({
  page,
}) => {
  const model = await fixture(page);
  await unlock(page);
  await composition(page);
  const criteria = page.getByTestId("plan-acceptance");
  const thirteen = Array.from({ length: 13 }, (_, index) => "Criterion " + index).join("\n");
  await criteria.fill(thirteen);
  await expect(criteria).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByTestId("plan-review")).toBeDisabled();
  await page.getByTestId("nav-settings").click();
  await page.getByTestId("nav-teams").click();
  await expect(criteria).toHaveValue(thirteen);
  await criteria.fill(thirteen.split("\n").slice(0, 12).join("\n"));
  await expect(criteria).toHaveAttribute("aria-invalid", "false");
  await expect(page.getByTestId("plan-review")).toBeEnabled();
  await criteria.fill("C".repeat(1001));
  await expect(criteria).toHaveAttribute("aria-invalid", "true");
  await expect(page.getByTestId("plan-review")).toBeDisabled();
  await criteria.fill("C".repeat(1000));
  await expect(criteria).toHaveAttribute("aria-invalid", "false");
  await page.getByTestId("plan-review").click();
  await expect(page.getByTestId("plan-preview-assignment")).toHaveCount(1);
  expect(model.plans).toHaveLength(0);
});

test("individually valid fields respect the combined runtime context budget", async ({ page }) => {
  const model = await fixture(page);
  await unlock(page);
  await composition(page);
  // Independently checked with Python AgentContext.render: six one-character
  // fields produce 112 characters, including 106 characters of prompt framing.
  await page.getByTestId("plan-role-base").fill("B".repeat(8000));
  await page.getByTestId("plan-objective").fill("O".repeat(7891));
  await expect(page.getByTestId("plan-objective")).toHaveAttribute("aria-invalid", "false");
  await expect(page.getByTestId("plan-role-base")).toHaveAttribute("aria-invalid", "false");
  await expect(page.getByTestId("plan-review")).toBeDisabled();
  await expect(page.getByTestId("plan-validation")).toBeVisible();
  await page.getByTestId("plan-objective").fill("O".repeat(7890));
  await expect(page.getByTestId("plan-review")).toBeEnabled();
  await page.getByTestId("plan-review").click();
  await expect(page.getByTestId("plan-preview-assignment")).toHaveCount(1);
  expect(model.plans).toHaveLength(0);
});

test("composition Enter and Shift Enter never send a message, ordinary Enter queues once", async ({
  page,
}) => {
  const model = await fixture(page);
  await unlock(page);
  await page.getByTestId("nav-conversations").click();
  await page.getByTestId("managed-thread-a").getByTestId("open-conversation").click();
  const input = page.getByTestId("conversation-instruction");
  await input.fill("Draft a reply");
  await input.dispatchEvent("compositionstart");
  await input.press("Enter");
  await input.dispatchEvent("compositionend");
  expect(model.submissions).toHaveLength(0);
  const before = await input.inputValue();
  await input.press("Shift+Enter");
  await expect(input).toHaveValue(before + "\n");
  expect(model.submissions).toHaveLength(0);
  await input.press("Enter");
  await expect.poll(() => model.submissions.length).toBe(1);
  await expect(input).toHaveValue("");
  expect(model.submissions[0]).toMatchObject({
    session: "thread-a",
    prompt: "Draft a reply",
    completion_policy: "runtime_completed",
  });
});

test("a delayed response cannot clear newer drafts in either conversation", async ({ page }) => {
  const model = await fixture(page);
  await unlock(page);
  await page.getByTestId("nav-conversations").click();
  await page.getByTestId("managed-thread-a").getByTestId("open-conversation").click();
  const input = page.getByTestId("conversation-instruction");
  await input.fill("First authorized message");
  model.holdNextSubmission = true;
  await page.getByTestId("conversation-send").click();
  await expect.poll(() => model.submissions.length).toBe(1);
  await input.fill("The next draft for A");
  await page.getByTestId("managed-thread-b").getByTestId("open-conversation").click();
  await input.fill("An independent draft for B");
  model.releaseSubmission!();
  await expect.poll(() => model.jobs.length).toBe(1);
  await expect(page.getByTestId("conversation-send")).toBeEnabled();
  await expect(input).toHaveValue("An independent draft for B");
  await page.getByTestId("managed-thread-a").getByTestId("open-conversation").click();
  await expect(input).toHaveValue("The next draft for A");
  expect(model.submissions).toHaveLength(1);
});
