import { test, expect } from "@playwright/test";

test("Copilot keeps one conversation and clears it explicitly", async ({ page }) => {
  const ids: string[] = [];
  await page.route("**/admin/**", async route => {
    const req = route.request();
    if (!req.url().endsWith("/mcp/chat")) {
      return route.fulfill({ json: req.url().endsWith("/teams") ? [] :
        { requests: 0, providers: [], teams: [], items: [], next_offset: null } });
    }
    expect(req.headers().authorization).toBe("Bearer sample");
    ids.push(req.postDataJSON().conversation_id);
    if (req.method() === "DELETE") return route.fulfill({ json: { cleared: true } });
    if (req.postDataJSON().message === "How much budget does that team have remaining?") {
      return route.fulfill({ json: { answer: "Which team would you like me to check?",
        tools: [], gateway_request_ids: [] } });
    }
    return route.fulfill({ json: { answer: "Support spent ₹12.", gateway_request_ids: ["trace-one"],
      tools: [{ name: "rank_teams_by_spend", latency_ms: 20, arguments: {}, result: {} }] } });
  });
  await page.goto("/");
  await page.getByLabel("Administrator token").fill("sample");
  const click = (name: string) => page.getByRole("button", { name, exact: true }).click();
  await click("Sign in");
  await click("Platform Copilot");
  const input = page.getByLabel("Question", { exact: true });
  for (const question of ["Highest spender?", "What about today?"]) {
    await input.fill(question);
    await input.press("Enter");
    await expect(input).toHaveValue("");
    await expect(page.getByText(question, { exact: true })).toBeVisible();
    await expect(page.getByText("Support spent ₹12.").last()).toBeVisible();
  }
  await expect(page.locator("summary")).toHaveCount(2);
  await page.locator("summary").last().click();
  await expect(page.locator("pre").last()).toContainText("trace-one");
  await click("Clear chat");
  await expect(page.getByText("Ask about your gateway")).toBeVisible();
  expect(ids).toHaveLength(3);
  expect(new Set(ids).size).toBe(1);
  await input.fill("How much budget does that team have remaining?");
  await input.press("Enter");
  await expect(page.getByText("Which team would you like me to check?")).toBeVisible();
  await expect(page.getByText("No tool or gateway request used")).toBeVisible();
  await expect(page.locator("summary")).toHaveCount(0);
  expect(ids).toHaveLength(4);
  expect(ids[3]).not.toBe(ids[0]);
});
