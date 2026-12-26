import { test, expect } from "@playwright/test";

function gate() {
  let release!: () => void;
  const ready = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { ready, release };
}

for (const width of [320, 390, 768, 1024, 1440])
  test("Refund flow " + width, async ({ page, context }) => {
    await page.setViewportSize({ width, height: 900 });
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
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
    const reviewOrder = {
      ...order,
      order_id: "7fe3e915-d517-4959-9303-6af857f63043",
      item: "PaneerSpecial".repeat(7),
      eligibility: "review",
    };
    const receipt = "review-40d9ebda-c374-4ee6-af69-b8114ce17292";
    const decline = width < 1024;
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
      if (path.endsWith("/orders")) return r.fulfill({ json: [order, reviewOrder] });
      const body = r.request().postDataJSON();
      if (path.endsWith("/chat")) {
        const turn = turns++;
        if (turn === 2) {
          expect(body).toEqual({ order_id: reviewOrder.order_id, message: "Human review" });
          return r.fulfill({ json: {
            order: { ...reviewOrder, state: "escalated", reference: receipt },
            conversation_id: "review-conversation",
            message: "Escalation recorded.",
          } });
        }
        expect(body.conversation_id).toBe(turn ? "cid" : undefined);
        expect(body.message).toBe(
          turn ? "Okay\nproceed" : "My item was missing",
        );
        await (turn ? second : first).ready;
        return r.fulfill({
          json: {
            order: pending,
            conversation_id: "cid",
            message: "Offer ready\n" + "Some details about the order.\n".repeat(36),
            tool_events: [{ name: "get_order", status: "ok", latency_ms: 10 }],
            gateway_request_ids: ["abc"],
          },
        });
      }
      expect(body).toEqual({ order_id: "T-201", reference: "offer" });
      actions++;
      const decision = decline ? "decline" : "confirm";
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
    const fits = async () => {
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    };
    await fits();
    await page.getByRole("button", { name: /Kabir/ }).click();
    await click("My item was missing");
    const composer = page.getByLabel("Message", { exact: true });
    const send = page.getByRole("button", { name: "Send", exact: true });
    const log = page.getByRole("log");
    await expect(composer).toBeFocused();
    await fits();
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
      await expect.poll(() => log.evaluate(el => el.scrollHeight - el.clientHeight - el.scrollTop))
        .toBeLessThanOrEqual(1);
      await log.evaluate(el => { el.scrollTop = 0; });
      await expect.poll(() => log.evaluate(el => el.scrollTop)).toBe(0);
    } finally {
      second.release();
    }
    await expect(page.getByText("Offer ready")).toHaveCount(2);
    await expect.poll(() => log.evaluate(el => el.scrollTop)).toBe(0);
    expect(actions).toBe(0);
    await fits();
    await click(decline ? "Decline" : "Confirm refund");
    await expect(page.getByRole("status").first()).toHaveText(
      decline ? "declined" : "refunded",
    );
    expect(actions).toBe(1);
    if (!decline) await expect(page.getByText(/Demo refund confirmed for/)).toBeVisible();
    await page.getByRole("button", { name: new RegExp(reviewOrder.order_id) }).click();
    await expect(page.getByRole("heading", { name: new RegExp(reviewOrder.order_id) })).toBeVisible();
    await expect(log.getByText("Offer ready")).toHaveCount(0);
    await expect(composer).toHaveValue("");
    await fits();
    await composer.fill("Human review");
    await send.click();
    await expect(page.getByText("Sent for human review. Keep the reference below.")).toBeVisible();
    await click("Copy reference");
    await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe(receipt);
    await fits();
    await page.getByRole("button", { name: /T-201/ }).click();
    await expect(log.getByText("Offer ready")).toHaveCount(2);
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
