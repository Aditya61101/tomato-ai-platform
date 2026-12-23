import { test, expect } from "@playwright/test";

for (const width of [390, 1440])
  test("Refund flow " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const order = {
      order_id: "T-201",
      item: "Dosa",
      amount_paise: 18000,
      state: "open",
      eligibility: "eligible",
    };
    const pending = {
      ...order,
      state: "pending",
      reference: "offer",
      expires_at: new Date(Date.now() + 600000).toISOString(),
    };
    let turns = 0,
      actions = 0;
    const admin: string[] = [];
    page.on("request", (r) => {
      if (new URL(r.url()).pathname.startsWith("/admin")) admin.push(r.url());
    });
    await page.route("**/refund/**", async (r) => {
      const path = new URL(r.request().url()).pathname;
      if (path === "/refund/") return r.continue();
      if (path.endsWith("/session")) {
        expect(r.request().headers().authorization).toBeUndefined();
        expect(r.request().postDataJSON()).toEqual({ persona: "kabir" });
        return r.fulfill({
          json: {
            token: "customer",
            expires_at: new Date(Date.now() + 1800000).toISOString(),
          },
        });
      }
      expect(r.request().headers().authorization).toBe("Bearer customer");
      if (path.endsWith("/orders")) return r.fulfill({ json: [order] });
      const body = r.request().postDataJSON();
      if (path.endsWith("/chat")) {
        expect(body.conversation_id).toBe(turns++ ? "cid" : undefined);
        return r.fulfill({
          json: {
            order: pending,
            conversation_id: "cid",
            message: "Offer ready",
            tool_events: [{ name: "get_order", status: "ok", latency_ms: 10 }],
            gateway_request_ids: ["abc"],
          },
        });
      }
      expect(body).toEqual({ order_id: "T-201", reference: "offer" });
      actions++;
      const decision = width === 390 ? "decline" : "confirm";
      expect(path).toBe("/refund/" + decision);
      await r.fulfill({
        json: {
          ...pending,
          state: decision === "confirm" ? "refunded" : "declined",
        },
      });
    });
    const click = (name: string) =>
      page.getByRole("button", { name, exact: true }).click();
    await page.goto("/refund");
    await page.getByRole("button", { name: /Kabir/ }).click();
    await click("My item was missing");
    await click("Send");
    await expect(page.getByText("Offer ready")).toBeVisible();
    await expect(page.getByText(/get_order|Trace 1/)).toHaveCount(0);
    await page.getByLabel("Message", { exact: true }).fill("Okay proceed");
    await click("Send");
    await expect(page.getByText("Offer ready")).toHaveCount(2);
    expect(actions).toBe(0);
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(width);
    await click(width === 390 ? "Decline" : "Confirm refund");
    await expect(page.getByRole("status").first()).toHaveText(
      width === 390 ? "declined" : "refunded",
    );
    expect(actions).toBe(1);
    await click("Switch customer");
    await expect(page.getByText("Who needs help?")).toBeVisible();
    expect(admin).toEqual([]);
    await expect(page.getByText("Offer ready")).toHaveCount(0);
  });
