import { defineConfig } from "@playwright/test";
import { delimiter } from "node:path";

export default defineConfig({
  testDir: "./tests",
  workers: 1,
  use: {
    baseURL: "http://127.0.0.1:3011",
    channel: process.env.PLAYWRIGHT_BROWSER_CHANNEL || undefined,
  },
  webServer: [
    {
      command: "python -B tests/browser_server.py",
      cwd: "..",
      env: { PYTHONPATH: [".", process.env.PYTHONPATH].filter(Boolean).join(delimiter) },
      url: "http://127.0.0.1:8009/api/v1/configuration",
      timeout: 60000,
    },
    {
      command: "npm run dev -- --port 3011",
      env: { PATCHPILOT_API_ORIGIN: "http://127.0.0.1:8009", NEXT_TELEMETRY_DISABLED: "1" },
      url: "http://127.0.0.1:3011",
      timeout: 90000,
    },
  ],
});
