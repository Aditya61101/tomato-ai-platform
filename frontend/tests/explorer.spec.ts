import { test, expect } from "@playwright/test";

for (const width of [320, 390, 768, 1024, 1440]) {
  test("MCP discovery and execution " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const name = "Operations".repeat(12);
    const result = { teams: [{ team_name: name, confirmed_inr: "12.30" }] };
    let runs = 0;
    await page.route("**/admin/**", async route => {
      const req = route.request();
      if (!req.url().endsWith("/mcp/explorer"))
        return route.fulfill({ json: req.url().endsWith("/teams") ? [] : { requests: 0, teams: [], providers: [], items: [], next_offset: null } });
      expect(req.headers().authorization).toBe("Bearer sample");
      if (req.method() === "GET") return route.fulfill({ json: [{
        name: "rank_teams_by_spend", description: "Rank confirmed spend",
        inputSchema: { properties: {
          period: { type: "string", enum: ["today", "yesterday"], default: "yesterday" },
          limit: { type: "integer", minimum: 1, maximum: 50, default: 5 },
        } },
      }] });
      expect(req.postDataJSON()).toEqual({
        name: "rank_teams_by_spend", arguments: { period: "today", limit: 5 },
      });
      if (++runs === 1 && width === 320)
        return route.fulfill({ status: 503, json: { error: { message: "Temporary error " + "reference".repeat(30) } } });
      return route.fulfill({ json: result });
    });
    await page.addInitScript(() => {
      Object.defineProperty(navigator, "clipboard", {value:{
        writeText: async (value:string) => {
          Object.defineProperty(window, "copiedJson", {value, configurable:true});
        }
      }, configurable:true});
    });
    await page.goto("/");
    await page.getByLabel("Administrator token").fill("sample");
    const click = (name: string) => page.getByRole("button", { name, exact: true }).click();
    await click("Sign in");
    if (width < 1024) await click("Menu");
    await click("MCP Explorer");
    await page.getByLabel("Period").selectOption("today");
    await click("Run tool");
    if (width === 320) {
      await expect(page.getByRole("alert")).toContainText("Temporary error");
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      await click("Run tool");
    }
    await expect(page.getByText("₹12.30", { exact: true })).toBeVisible();
    await page.getByText("Raw JSON").click();
    await expect(page.locator("pre")).toContainText(name);
    await click("Copy JSON");
    await expect(page.getByText("Copied", {exact:true})).toBeVisible();
    const copied = await page.evaluate(() => (window as unknown as {copiedJson:string}).copiedJson);
    expect(JSON.parse(copied)).toEqual(result);
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  });
}
