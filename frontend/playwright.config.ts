import { defineConfig } from "@playwright/test";

export default defineConfig({
  testDir: "./e2e",
  timeout: 300_000,
  expect: {
    timeout: 15_000,
  },
  fullyParallel: false,
  retries: 0,
  workers: 1,
  reporter: "list",
  use: {
    baseURL: "http://127.0.0.1:18765",
    headless: true,
    viewport: { width: 1360, height: 880 },
    trace: "off",
  },
  webServer: {
    command: "..\\.venv\\Scripts\\python.exe e2e/start_sim_server.py",
    url: "http://127.0.0.1:18765/api/health",
    reuseExistingServer: false,
    timeout: 60_000,
  },
});
