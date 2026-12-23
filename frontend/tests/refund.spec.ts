import { test, expect } from "@playwright/test";

function gate() {
  let release!: () => void;
  const ready = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { ready, release };
}

for (const width of [390, 1440])
  test("Refund flow " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const order = {
      order_id: "T-201",
      item: "Dosa",
      delivered_at: "2026-12-23T12:00:00Z",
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
    const first = gate(),
      second = gate();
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
        const turn = turns++;
        expect(body.conversation_id).toBe(turn ? "cid" : undefined);
        expect(body.message).toBe(
          turn ? "Okay\nproceed" : "My item was missing",
        );
        await (turn ? second : first).ready;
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
    const composer = page.getByLabel("Message", { exact: true });
    const send = page.getByRole("button", { name: "Send", exact: true });
    const log = page.getByRole("log");
    try {
      await click("Send");
      await expect(
        log.getByText("My item was missing", { exact: true }),
      ).toBeVisible();
      await expect(composer).toHaveValue("");
      await expect(log.getByText("Checking the order…")).toBeVisible();
      await expect(log.getByText("Offer ready")).toHaveCount(0);
      await expect(send).toBeDisabled();
      await composer.fill("Okay");
      await composer.press("Shift+Enter");
      await composer.pressSequentially("proceed");
      await expect(composer).toHaveValue("Okay\nproceed");
      await composer.press("Enter");
      await expect.poll(() => turns).toBe(1);
    } finally {
      first.release();
    }
    await expect(page.getByText("Offer ready")).toBeVisible();
    await expect(page.getByText(/get_order|Trace 1/)).toHaveCount(0);
    await expect(composer).toHaveValue("Okay\nproceed");
    try {
      await composer.press("Enter");
      await expect(
        log.getByText("Okay proceed", { exact: true }),
      ).toBeVisible();
      await expect(composer).toHaveValue("");
      await expect(log.getByText("Checking the order…")).toBeVisible();
      await expect(log.getByText("Offer ready")).toHaveCount(1);
    } finally {
      second.release();
    }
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

test("Failed messages stay visible and preserve the conversation", async ({
  page,
}) => {
  const order = {
    order_id: "T-201",
    item: "Dosa",
    amount_paise: 18000,
    state: "open",
    eligibility: "eligible",
    delivered_at: "2026-12-23T12:00:00Z",
  };
  const failed = gate();
  let turns = 0;
  await page.route("**/refund/**", async (r) => {
    const path = new URL(r.request().url()).pathname;
    if (path.endsWith("/session"))
      return r.fulfill({
        json: {
          token: "customer",
          expires_at: new Date(Date.now() + 1800000).toISOString(),
        },
      });
    if (path.endsWith("/orders")) return r.fulfill({ json: [order] });
    expect(path).toBe("/refund/chat");
    const turn = turns++;
    const body = r.request().postDataJSON();
    expect(body.conversation_id).toBe(
      turn === 0 || turn === 4 ? undefined : "cid",
    );
    if (turn === 1) {
      await failed.ready;
      return r.fulfill({ status: 502, json: {} });
    }
    if (turn === 3) return r.fulfill({ status: 410, json: {} });
    return r.fulfill({
      json: { order, conversation_id: "cid", message: "Reply " + turn },
    });
  });
  await page.goto("/refund");
  await page.getByRole("button", { name: /Kabir/ }).click();
  const composer = page.getByRole("textbox", { name: "Message" });
  const log = page.getByRole("log");
  const send = page.getByRole("button", { name: "Send", exact: true });
  await composer.fill("Refund policy");
  await composer.press("Enter");
  await expect(log.getByText("Reply 0")).toBeVisible();
  try {
    await composer.fill("What is my refund status?");
    await send.click();
    await expect(
      log.getByText("What is my refund status?", { exact: true }),
    ).toBeVisible();
    await expect(composer).toHaveValue("");
    await expect(log.getByText("Checking the order…")).toBeVisible();
  } finally {
    failed.release();
  }
  await expect(log.getByRole("alert")).toContainText("Refresh orders");
  await expect(log.getByText("Checking the order…")).toHaveCount(0);
  await expect(
    log.getByText("What is my refund status?", { exact: true }),
  ).toBeVisible();
  expect(turns).toBe(2);
  await log.getByRole("button", { name: "Edit message" }).click();
  await expect(composer).toHaveValue("What is my refund status?");
  expect(turns).toBe(2);
  await send.click();
  await expect(log.getByText("Reply 2")).toBeVisible();
  await composer.fill("Explain that");
  await composer.press("Enter");
  await expect(
    log.getByText("Conversation expired. Start a new conversation."),
  ).toBeVisible();
  await expect(send).toBeDisabled();
  await page.getByRole("button", { name: "Start new conversation" }).click();
  await expect(log.getByText("Reply 2")).toHaveCount(0);
  await composer.fill("Refund status");
  await composer.press("Enter");
  await expect(log.getByText("Reply 4")).toBeVisible();
});
