import { expect, test, type Page } from "@playwright/test";
import { createHash, randomUUID } from "node:crypto";
import type {
  ConversationEntry,
  ConversationHistory,
  Job,
  ManagedSession,
} from "../../src/types/operator";

const headers = { Authorization: "Bearer " + "o".repeat(32) };

async function unlock(page: Page): Promise<void> {
  await page.getByTestId("operator-token").fill("o".repeat(32));
  await page.getByTestId("operator-unlock").click();
  await expect(page.getByTestId("nav-conversations")).toHaveAttribute("aria-current", "page");
}

async function readHistory(
  page: Page,
  session: string,
  params: Record<string, string | number> = {},
): Promise<ConversationHistory> {
  const response = await page.request.get("/api/v1/sessions/" + session + "/history", {
    headers,
    params,
  });
  expect(response.ok()).toBeTruthy();
  return (await response.json()) as ConversationHistory;
}

async function sendMessage(
  page: Page,
  prompt: string,
  policy: Job["completion_policy"],
): Promise<Job> {
  await page.getByTestId("conversation-policy").selectOption(policy);
  await page.getByTestId("conversation-instruction").fill(prompt);
  await expect(page.getByTestId("conversation-send")).toBeEnabled({ timeout: 20000 });
  const submitted = page.waitForResponse(
    (response) => response.url().endsWith("/api/v1/jobs") && response.request().method() === "POST",
  );
  await page.getByTestId("conversation-send").click();
  const response = await submitted;
  expect(response.ok()).toBeTruthy();
  const job = (await response.json()) as Job;
  expect(job.completion_policy).toBe(policy);
  expect(job.prompt).toBe(prompt);
  await expect(page.getByTestId("conversation-instruction")).toHaveValue("");
  return job;
}

async function completedEntry(
  page: Page,
  session: string,
  job: Job,
  state: Job["state"],
): Promise<ConversationEntry> {
  await expect
    .poll(
      async () => {
        const entry = (await readHistory(page, session)).entries.find(
          (item) => item.job.id === job.id,
        );
        return { state: entry?.job.state, runtime: entry?.runtime?.state };
      },
      { timeout: 25000 },
    )
    .toEqual({ state, runtime: "complete" });
  const entry = (await readHistory(page, session)).entries.find((item) => item.job.id === job.id);
  if (!entry?.runtime?.text) throw new Error("Completed turn has no persisted captured evidence");
  expect(entry.runtime.thread_id).toBe(job.session);
  expect(entry.runtime.turn_id).toBe(entry.job.turn);
  expect(entry.runtime.turn_status).toBe("completed");
  expect(entry.runtime.text).toContain(job.prompt);
  expect(entry.runtime.digest).toBe(createHash("sha256").update(entry.runtime.text).digest("hex"));
  return entry;
}

test("compiled conversations continue twice, review the exact third turn inline and restore persisted history", async ({
  page,
}) => {
  test.setTimeout(90000);
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto("/");
  await unlock(page);
  await page.getByTestId("new-conversation").click();
  await page.getByTestId("thread-name").fill("Conversation " + randomUUID());
  const created = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/v1/sessions") && response.request().method() === "POST",
  );
  await page.getByTestId("create-thread").click();
  const creation = await created;
  expect(creation.ok()).toBeTruthy();
  const session = (await creation.json()) as ManagedSession;
  const sessionRow = page.getByTestId("managed-thread-" + session.id);
  await expect(sessionRow.getByTestId("open-conversation")).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByTestId("conversation-instruction")).toBeEnabled({ timeout: 20000 });

  const automatic: ConversationEntry[] = [];
  for (let index = 0; index < 2; index++) {
    const job = await sendMessage(page, "Continue request " + randomUUID(), "runtime_completed");
    const entry = await completedEntry(page, session.id, job, "accepted");
    if (automatic.length) expect(job.session).toBe(automatic[0]!.job.session);
    automatic.push(entry);
    await page.getByTestId("history-refresh").click();
    await expect(page.getByTestId("message-" + job.id).getByTestId("message-response")).toBeVisible(
      {
        timeout: 15000,
      },
    );
  }

  const manual = await sendMessage(page, "Review request " + randomUUID(), "manual");
  expect(manual.session).toBe(automatic[0]!.job.session);
  const pending = await completedEntry(page, session.id, manual, "verifying");
  expect(new Set([...automatic, pending].map((entry) => entry.job.turn)).size).toBe(3);
  await page.getByTestId("history-refresh").click();
  const message = page.getByTestId("message-" + manual.id);
  await expect(message.getByTestId("message-response")).toBeVisible({ timeout: 15000 });
  await message.getByTestId("message-review").click();
  await expect(message.getByTestId("review-accept")).toBeDisabled();
  const attestation =
    "Compared exact captured turn " + pending.job.turn + " digest " + pending.runtime!.digest;
  await message.getByTestId("review-evidence").fill(attestation);
  const reviewed = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/v1/jobs/" + manual.id + "/review") &&
      response.request().method() === "POST",
  );
  page.once("dialog", (dialog) => dialog.accept());
  await message.getByTestId("review-accept").click();
  expect((await reviewed).ok()).toBeTruthy();
  const accepted = await completedEntry(page, session.id, manual, "accepted");
  expect(accepted.job.evidence).toBe(attestation);
  await expect(page.getByTestId("nav-conversations")).toHaveAttribute("aria-current", "page");

  const ids = [...automatic.map((entry) => entry.job.id), manual.id];
  const newest = await readHistory(page, session.id, { limit: 2 });
  expect(newest.thread_id).toBe(manual.session);
  expect(newest.capture_text).toBe(true);
  expect(newest.entries.map((entry) => entry.job.id)).toEqual(ids.slice(1));
  expect(newest.next_cursor).toBeTruthy();
  const older = await readHistory(page, session.id, { limit: 2, cursor: newest.next_cursor! });
  expect(older.entries.map((entry) => entry.job.id)).toEqual(ids.slice(0, 1));
  expect(older.next_cursor).toBeNull();

  await page.reload();
  await unlock(page);
  await page
    .getByTestId("managed-thread-" + session.id)
    .getByTestId("open-conversation")
    .click();
  for (const id of ids) {
    await expect(page.getByTestId("message-" + id).getByTestId("message-response")).toBeVisible({
      timeout: 15000,
    });
  }
  const restored = await readHistory(page, session.id);
  expect(restored.entries.map((entry) => entry.job.id)).toEqual(ids);
  expect(restored.entries.every((entry) => entry.job.state === "accepted")).toBe(true);
  expect(restored.entries.find((entry) => entry.job.id === manual.id)!.job.evidence).toBe(
    attestation,
  );
});
