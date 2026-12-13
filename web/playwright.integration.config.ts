import { defineConfig } from "@playwright/test";
import { existsSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import process from "node:process";

// Browsers are pinned in workspace/bin on the dev VM; elsewhere Playwright's
// default cache applies. An explicit PLAYWRIGHT_BROWSERS_PATH always wins.
const pinnedBrowsers = join(homedir(), "workspace", "bin", "playwright");
if (!process.env.PLAYWRIGHT_BROWSERS_PATH && existsSync(pinnedBrowsers))
  process.env.PLAYWRIGHT_BROWSERS_PATH = pinnedBrowsers;

export default defineConfig({
  testDir: "./tests/integration",
  workers: 1,
  retries: 0,
  timeout: 60000,
  use: {
    baseURL: "http://127.0.0.1:32120",
    browserName: "chromium",
    launchOptions: process.env.BUDDY_BROWSER_EXECUTABLE
      ? { executablePath: process.env.BUDDY_BROWSER_EXECUTABLE }
      : undefined,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  webServer: [
    {
      command: "python ../tests/browser_runtime.py",
      url: "http://127.0.0.1:32119/health",
      reuseExistingServer: false,
      timeout: 30000,
    },
    {
      command: "npm run preview -- --host 127.0.0.1 --port 32120 --strictPort",
      env: { BUDDY_API_PORT: "32119", BUDDY_WEB_PORT: "32120" },
      url: "http://127.0.0.1:32120",
      reuseExistingServer: false,
      timeout: 30000,
    },
  ],
});
