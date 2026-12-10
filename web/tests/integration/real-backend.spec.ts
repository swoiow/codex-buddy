import { expect, test } from "@playwright/test";
import { createHash, randomUUID } from "node:crypto";
import type { Job, ManagedSession, TurnEvidence } from "../../src/types/operator";

test("compiled UI, real Bee and controlled native runtime deliver an independently reviewed task", async ({
  page,
}) => {
  const headers = { Authorization: "Bearer " + "o".repeat(32) };
  const instruction = "Inspect unique evidence " + randomUUID();
  await page.goto("/");
  await page.getByTestId("operator-token").fill("o".repeat(32));
  await page.getByTestId("operator-unlock").click();
  await page.getByTestId("nav-tasks").click();
  await expect(page.getByTestId("task-composer")).toBeVisible();
  await page.getByTestId("connections").click();
  await page.getByTestId("observer-token").fill("r".repeat(32));
  await page.getByTestId("connect-observer").click();
  await page.getByTestId("nav-conversations").click();
  await page.getByTestId("new-conversation").click();
  await page.getByTestId("thread-name").fill("Browser contract session");
  const created = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/v1/sessions") && response.request().method() === "POST",
  );
  await page.getByTestId("create-thread").click();
  const creation = await created;
  expect(creation.ok()).toBeTruthy();
  const session = (await creation.json()) as ManagedSession;
  const row = page.getByTestId("managed-thread-" + session.id);
  await expect(row.getByTestId("use-thread")).toBeEnabled({ timeout: 20000 });
  await row.getByTestId("use-thread").click();
  const thread = await page.getByTestId("execution-target").inputValue();
  expect(thread).not.toBe("");
  await page.getByTestId("task-instruction").fill(instruction);
  const submitted = page.waitForResponse(
    (response) => response.url().endsWith("/api/v1/jobs") && response.request().method() === "POST",
  );
  await page.getByTestId("queue-task").click();
  const submission = await submitted;
  expect(submission.ok()).toBeTruthy();
  const job = (await submission.json()) as Job;
  expect(job.session).toBe(thread);
  await expect(page.getByTestId("runtime-output")).toBeVisible({
    timeout: 25000,
  });
  const ledger = async () => {
    const response = await page.request.get("/api/v1/jobs", { headers });
    expect(response.ok()).toBeTruthy();
    return ((await response.json()) as { jobs: Job[] }).jobs.find((item) => item.id === job.id)!;
  };
  await expect.poll(async () => (await ledger()).state, { timeout: 25000 }).toBe("verifying");
  const completed = await ledger();
  expect(completed.state).toBe("verifying");
  expect(completed.session).toBe(thread);
  expect(completed.turn).toBeTruthy();
  const projection = await page.request.post("/api/v1/turns/evidence", {
    headers,
    data: { thread_id: thread, turn_id: completed.turn },
  });
  expect(projection.ok()).toBeTruthy();
  const evidence = (await projection.json()) as TurnEvidence;
  expect(evidence.text).toContain(instruction);
  expect(evidence.digest).toBe(createHash("sha256").update(evidence.text!).digest("hex"));
  await page.getByTestId("open-review").click();
  await expect(page.getByTestId("review-accept")).toBeDisabled();
  const attestation = "Independently compared evidence " + evidence.digest;
  await page.getByTestId("review-evidence").fill(attestation);
  page.once("dialog", (dialog) => dialog.accept());
  await page.getByTestId("review-accept").click();
  await expect.poll(async () => (await ledger()).state).toBe("accepted");
  expect((await ledger()).evidence).toBe(attestation);
  await page.getByTestId("nav-observer").click();
  await expect(page.locator('[data-testid^="event-"]').first()).toBeVisible({
    timeout: 10000,
  });
});

test("real observer selects an exact CLI predecessor and Stop claims once without replay", async ({
  page,
}) => {
  const headers = { Authorization: "Bearer " + "o".repeat(32) };
  const hookHeaders = { Authorization: "Bearer " + "h".repeat(32) };
  const session = "cli-" + randomUUID();
  const turn = "turn-" + randomUUID();
  const instruction = "Continue exact " + randomUUID();
  const event = {
    source: "hook",
    kind: "UserPromptSubmit",
    id: randomUUID(),
    session_id: session,
    turn_id: turn,
    at: new Date().toISOString(),
  };
  await page.goto("/");
  await page.getByTestId("operator-token").fill("o".repeat(32));
  await page.getByTestId("operator-unlock").click();
  await page.getByTestId("nav-tasks").click();
  await expect(page.getByTestId("task-composer")).toBeVisible();
  await page.getByTestId("connections").click();
  await page.getByTestId("observer-token").fill("r".repeat(32));
  await page.getByTestId("connect-observer").click();
  await page.getByTestId("nav-observer").click();
  const inserted = await page.request.post("/api/v1/hooks", {
    headers: hookHeaders,
    data: event,
  });
  expect(inserted.ok()).toBeTruthy();
  const { seq } = await inserted.json();
  await expect(page.getByTestId("event-" + seq)).toBeVisible({
    timeout: 10000,
  });
  await page.getByTestId("nav-tasks").click();
  await page.getByTestId("mode-hook").click();
  await page.getByTestId("hook-target").selectOption(String(seq));
  await page.getByTestId("task-instruction").fill(instruction);
  const submitted = page.waitForResponse(
    (response) => response.url().endsWith("/api/v1/jobs") && response.request().method() === "POST",
  );
  await page.getByTestId("queue-task").click();
  const response = await submitted;
  expect(response.ok()).toBeTruthy();
  const job = (await response.json()) as Job;
  expect(job.session).toBe(session);
  expect(job.after_turn).toBe(turn);
  const ledger = async () => {
    const result = await page.request.get("/api/v1/jobs", { headers });
    expect(result.ok()).toBeTruthy();
    return ((await result.json()) as { jobs: Job[] }).jobs.find((item) => item.id === job.id)!;
  };
  const stop = async (target: string, active: boolean) => {
    const result = await page.request.post("/api/v1/stop", {
      headers: hookHeaders,
      data: {
        ...event,
        id: randomUUID(),
        kind: "Stop",
        turn_id: target,
        stop_hook_active: active,
      },
    });
    expect(result.ok()).toBeTruthy();
    return await result.json();
  };
  expect(await stop("other-" + turn, false)).toEqual({});
  expect(await stop(turn, true)).toEqual({});
  expect((await ledger()).state).toBe("queued");
  const claimed = await stop(turn, false);
  expect(claimed.decision).toBe("block");
  expect(claimed.reason).toContain(instruction);
  expect((await ledger()).state).toBe("uncertain");
  expect(await stop(turn, false)).toEqual({});
  expect((await ledger()).state).toBe("uncertain");
});
