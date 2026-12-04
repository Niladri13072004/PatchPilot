import { defineConfig } from "@playwright/test";
import { delimiter } from "node:path";

function port(name: string, fallback: number) {
  const value = Number(process.env[name] ?? fallback);
  if (!Number.isInteger(value) || value < 1024 || value > 65535) throw new Error(`Invalid ${name}`);
  return value;
}

const studioPort = port("PATCHPILOT_BROWSER_STUDIO_PORT", 3011);
const apiPort = port("PATCHPILOT_BROWSER_API_PORT", 8009);
if (studioPort === apiPort) throw new Error("Studio and API tests require different ports");
const apiOrigin = `http://127.0.0.1:${apiPort}`;
const studioOrigin = `http://127.0.0.1:${studioPort}`;

export default defineConfig({
  testDir: "./tests",
  workers: 1,
  use: {
    baseURL: studioOrigin,
    channel: process.env.PLAYWRIGHT_BROWSER_CHANNEL || undefined,
  },
  webServer: [
    {
      command: "python -B tests/browser_server.py",
      cwd: "..",
      env: { PYTHONPATH: [".", process.env.PYTHONPATH].filter(Boolean).join(delimiter),
        PATCHPILOT_BROWSER_API_PORT: String(apiPort) },
      url: `${apiOrigin}/api/v1/configuration`,
      timeout: 60000,
    },
    {
      command: `npm run dev -- --port ${studioPort}`,
      env: { PATCHPILOT_API_ORIGIN: apiOrigin, NEXT_TELEMETRY_DISABLED: "1" },
      url: studioOrigin,
      timeout: 90000,
    },
  ],
});
