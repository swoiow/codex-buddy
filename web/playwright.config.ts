import { defineConfig } from "@playwright/test";
import process from "node:process";

const port = Number(process.env.BUDDY_BROWSER_TEST_PORT ?? "32110");
if (!Number.isInteger(port) || port < 1 || port > 65535)
  throw new Error("BUDDY_BROWSER_TEST_PORT must be a TCP port from 1 to 65535");
const origin = "http://127.0.0.1:" + port;

export default defineConfig({
  testDir: "./tests/browser",
  fullyParallel: true,
  workers: 2,
  retries: 0,
  timeout: 30000,
  use: {
    baseURL: origin,
    browserName: "chromium",
    launchOptions: process.env.BUDDY_BROWSER_EXECUTABLE
      ? { executablePath: process.env.BUDDY_BROWSER_EXECUTABLE }
      : undefined,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  webServer: {
    command: "npm run preview -- --host 127.0.0.1 --port " + port + " --strictPort",
    url: origin,
    reuseExistingServer: false,
    timeout: 20000,
  },
});
