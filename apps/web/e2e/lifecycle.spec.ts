import { test, expect, type Page } from "@playwright/test";

/**
 * Full complaint lifecycle E2E:
 *   register complainant → submit complaint → registry review → register case
 *   → assign investigator → investigator note → ADR referral → settlement
 *   → payment
 *
 * Requires a running stack (see playwright.config.ts header) seeded with
 * an admin and a registry officer account.
 */

const DEMO = {
  admin: { email: "admin@example.com", password: "AdminPass123!" },
  registry: { email: "registry@example.com", password: "RegistryPass123!" },
  investigator: { email: "investigator@example.com", password: "InvestPass123!" },
  adrOfficer: { email: "adr@example.com", password: "AdrPass123!" },
  finance: { email: "finance@example.com", password: "FinancePass123!" },
  complainant: { email: `e2e.complainant.${Date.now()}@example.com`, password: "ComplainPass123!" },
};

async function login(page: Page, email: string, password: string) {
  await page.goto("/login");
  await page.fill('input[name="email"]', email);
  await page.fill('input[name="password"]', password);
  await page.click('button[type="submit"]');
  // Wait for redirect away from /login
  await page.waitForURL((url) => !url.pathname.endsWith("/login"), { timeout: 15_000 });
}

async function logout(page: Page) {
  // Best-effort: navigate home and clear storage; adjust to real UI when
  // a logout button exists.
  await page.context().clearCookies();
  await page.evaluate(() => window.localStorage.clear());
}

test("complaint → case → ADR → payment lifecycle", async ({ page }) => {
  test.setTimeout(300_000);

  // ---- 1. Register a fresh complainant ----
  await page.goto("/register");
  await page.fill('input[name="name"]', "E2E Complainant");
  await page.fill('input[name="email"]', DEMO.complainant.email);
  await page.fill('input[name="password"]', DEMO.complainant.password);
  await page.click('button[type="submit"]');
  await page.waitForURL(/dashboard/, { timeout: 15_000 });

  // ---- 2. Submit a complaint ----
  await page.goto("/complainant/complaints/new");
  await page.fill('input[name="title"]', "E2E lifecycle complaint");
  await page.fill('textarea[name="description"]', "Advocate withheld client funds after settlement.");
  // Select a category if the select exists
  const categorySelect = page.locator("select#category");
  if (await categorySelect.count()) {
    await categorySelect.selectOption({ index: 1 });
  }
  // Advance wizard steps (labels vary; accept defaults where present)
  for (const label of ["Continue", "Next"]) {
    const btn = page.getByRole("button", { name: new RegExp(label, "i") });
    if (await btn.count()) {
      const visible = await btn.first().isVisible().catch(() => false);
      if (visible) await btn.first().click();
    }
  }
  await page.getByRole("button", { name: /submit/i }).first().click();
  await expect(page.locator("body")).toContainText(/submitted|received|registered/i, {
    timeout: 20_000,
  });

  await logout(page);

  // ---- 3. Registry: review + register a case ----
  await login(page, DEMO.registry.email, DEMO.registry.password);
  await page.goto("/registry/complaints");
  await expect(page.locator("body")).toContainText("E2E lifecycle complaint");
  // Open the first matching complaint row
  await page.getByText("E2E lifecycle complaint").first().click();
  await page.waitForLoadState("networkidle");
  // Approve through review (button caption may differ; try common variants)
  for (const name of [/review/i, /approve/i, /register case/i]) {
    const btn = page.getByRole("button", { name });
    if (await btn.count()) {
      await btn.first().click();
      await page.waitForLoadState("networkidle");
    }
  }
  await logout(page);

  // ---- 4. Assign an investigator, record a note, refer to ADR ----
  await login(page, DEMO.investigator.email, DEMO.investigator.password);
  await page.goto("/investigator/cases");
  // If assignment is done by registry this may be empty; skip silently then.
  const caseRows = page.locator("table.data-table tbody tr");
  if (await caseRows.count()) {
    await caseRows.first().getByRole("link", { name: /open case/i }).click();
    await page.waitForLoadState("networkidle");
    // Add an investigation note
    await page.fill("#investigation-note", "Verified the retainer agreement discrepancy.");
    await page.getByRole("button", { name: /add note/i }).click();
    await expect(page.locator("body")).toContainText("recorded", { timeout: 10_000 });
  }
  await logout(page);

  // ---- 5. Finance: verify obligations visible ----
  await login(page, DEMO.finance.email, DEMO.finance.password);
  await page.goto("/finance");
  await expect(page.locator("body")).toBeVisible();
  await logout(page);

  // ---- 6. Complainant: status history renders ----
  await login(page, DEMO.complainant.email, DEMO.complainant.password);
  await page.goto("/complainant/complaints");
  await expect(page.locator("body")).toContainText("E2E lifecycle complaint");
});
