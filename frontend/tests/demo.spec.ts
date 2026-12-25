import { test, expect } from "@playwright/test";

for (const width of [390, 1440]) {
  test("Read-only judge session " + width, async ({ page }) => {
    await page.setViewportSize({width, height: 920});
    const prefix = "/admin/mcp/demo/";
    const token = "judge_" + "a".repeat(64);
    const team = { id: "demo", name: "Refund Intelligence", active: true };
    let revoked = false;
    let remaining = 1;
    await page.route("**/admin/**", async route => {
      const req = route.request();
      const path = new URL(req.url()).pathname;
      expect(path.startsWith(prefix)).toBeTruthy();
      const name = path.slice(prefix.length);
      if (name === "session" && req.method() === "POST") {
        expect(req.headers().authorization).toBeUndefined();
        return route.fulfill({json: {token, expires_in: 1800}});
      }
      expect(req.headers().authorization).toBe("Bearer " + token);
      if (name === "session" && req.method() === "DELETE") {
        revoked = true;
        return route.fulfill({status: 204});
      }
      if (name === "mcp/chat" && req.method() === "POST") {
        remaining -= 1;
        return route.fulfill({json:{answer:"Example answer",tools:[],gateway_request_ids:[]}});
      }
      expect(req.method()).toBe("GET");
      const fixtures: Record<string,unknown> = {
        session: {chat_limit:20,remaining},
        teams: [team, {...team,id:"two",name:"Support"}],
        metrics: {requests: 0, teams: [], providers: [], hits: 0, errors: 0},
        "mcp/explorer": [],
        "teams/demo/prompts": {items: [{id:"p", name:"Classifier", identifier:"demo"}]},
      };
      return route.fulfill({json:fixtures[name] ?? {items:[]}});
    });
    const click = (name:string) => page.getByRole("button",{name,exact:true}).click();
    await page.goto("/");
    await click("Explore live demo");
    await expect(page.getByText(/Read-only demo · All demo teams/)).toBeVisible();
    const navigate = async (name:string) => {
      if (width < 1024) await click("Menu");
      await click(name);
    };
    const scope = page.getByLabel("Team scope");
    await expect(scope).toHaveValue("");
    await expect(scope.locator("option")).toHaveCount(3);
    await scope.selectOption("two");
    await expect(page.getByText(/Read-only demo · Support/)).toBeVisible();
    await scope.selectOption("demo");
    await navigate("Prompts");
    await click("View");
    await expect(page.getByText("Publish immutable revision")).toHaveCount(0);
    await page.keyboard.press("Escape");
    await navigate("Evaluations");
    await expect(page.getByText("New comparison")).toHaveCount(0);
    await navigate("Platform Copilot");
    await expect(page.getByText(/All demo teams · Read-only/)).toBeVisible();
    await expect(page.getByText("1 of 20 questions remaining")).toBeVisible();
    await page.getByLabel("Question", {exact:true}).fill("Highest spend?");
    await click("Send");
    await expect(page.getByText("0 of 20 questions remaining")).toBeVisible();
    await expect(page.getByRole("button", {name:"Send", exact:true})).toBeDisabled();
    expect(await page.evaluate(() => localStorage.length + sessionStorage.length)).toBe(0);
    if (width < 1024) await click("Menu");
    await click("Sign out");
    await expect.poll(() => revoked).toBeTruthy();
    await expect(page.getByLabel("Administrator token")).toBeVisible();
  });
}
