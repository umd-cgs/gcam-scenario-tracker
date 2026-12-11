import { test, expect } from "@playwright/test";

const scenarios = [
  { id: "a", scenario_name: "Baseline" },
  { id: "b", scenario_name: "Policy" },
];

async function showComparison(page, rows) {
  await page.route("**/api/**", (route) => route.fulfill({
    json: new URL(route.request().url()).pathname === "/api/comparisons"
      ? { scenarios, rows }
      : { scenarios, input_files: [], projects: [] },
  }));
  await page.goto("/compare?ids=a,b");
}

for (const width of [1440, 390]) {
  test(`comparison navigation skips matching rows and wraps at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const rows = Array.from({ length: 90 }, (_, index) => [
      { path: `input/shared-${index}.xml` },
      { path: `input/shared-${index}.xml` },
    ]);
    rows[3] = [{ path: "input/missing.xml", missing: true }, null];
    rows[40] = [{ path: "input/moved.xml", reordered: true }, null];
    rows[75] = [null, { path: "input/moved.xml", reordered: true }];
    await showComparison(page, rows);

    await expect(page.locator("mark", { hasText: "Yellow" })).toHaveCSS("background-color", "rgb(255, 255, 0)");
    await expect(page.locator("mark", { hasText: "Green" })).toHaveCSS("background-color", "rgb(146, 208, 80)");
    const next = page.getByRole("button", { name: "Next discrepancy" });
    await expect(page.getByRole("status")).toHaveText("3 discrepant rows");
    for (const [step, rowIndex] of [3, 40, 75, 3].entries()) {
      await next.click();
      await expect(page.getByRole("status")).toHaveText(`Discrepancy ${step % 3 + 1} of 3`);
      const row = page.locator("tbody tr[aria-current='true']");
      await expect(row).toHaveCount(1);
      await expect(page.locator("tbody tr").nth(rowIndex)).toHaveAttribute("aria-current", "true");
      await expect(next).toBeFocused();
      const visible = await row.evaluate((element) => {
        const bounds = element.getBoundingClientRect();
        const scroller = element.closest(".table-scroll");
        const viewport = scroller.getBoundingClientRect();
        const header = scroller.querySelector("thead").getBoundingClientRect();
        return bounds.top >= header.bottom && bounds.bottom <= viewport.bottom;
      });
      expect(visible).toBe(true);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  });
}

for (const rows of [[], [[{ path: "input/shared.xml" }, { path: "input/shared.xml" }]]]) {
  test(`comparison disables navigation for ${rows.length ? "matching" : "empty"} configurations`, async ({ page }) => {
    await showComparison(page, rows);
    await expect(page.getByRole("button", { name: "Next discrepancy" })).toBeDisabled();
    await expect(page.getByRole("status")).toHaveText("No discrepancies");
  });
}
