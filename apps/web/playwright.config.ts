import { defineConfig, devices } from "@playwright/test";

/**
 * Playwright E2E configuration for TerraCase.
 *
 * Prerequisites (local run):
 *   1. docker compose up -d postgres redis api worker web
 *   2. seed demo data:  cd apps/api && python -m app.scripts.seed_demo
 *
 * Then:  npx playwright test
 */
export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  expect: { timeout: 10_000 },
  fullyParallel: false, // lifecycle test is strictly sequential
  retries: process.env.CI ? 2 : 0,
  workers: 1,
  reporter: process.env.CI ? "github" : "list",
  use: {
    baseURL: process.env.E2E_BASE_URL ?? "http://localhost:3000",
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
  },
  projects: [
    { name: "chromium", use: { ...devices["Desktop Chrome"] } },
  ],
});
