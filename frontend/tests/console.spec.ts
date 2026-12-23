import { test, expect } from "@playwright/test";
for (const width of [1440, 390])
  test("Operator session " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 920 });
    const teams = [
      "Support",
      "Logistics",
      "Merchant success",
      "Search",
      "Payments",
    ].map((name, i) => ({
      id: "team" + i,
      name,
      default_routing_policy: "cheapest",
      blocked_topics: [],
      active: true,
    }));
    const traffic = teams.map((t, i) => ({
      team_id: t.id,
      confirmed_inr: String([125.37, 94.05, 62.81, 33.92, 14.64][i]),
      requests: 200,
    }));
    const fixtures: Record<string, unknown> = {
      teams,
      metrics: {
        teams: traffic,
        requests: 1000,
        confirmed_inr: "330.79",
        p50_ms: 729,
        p95_ms: 1610,
        errors: 8,
        error_rate: 0.008,
        cache_hit_rate: 0.28,
        hits: 280,
        fallbacks: 16,
        unconfirmed_attempts: 0,
        providers: [
          {
            provider: "azure_openai",
            accounting_attempts: 499,
            confirmed_inr: "290.01",
          },
          {
            provider: "gemini",
            accounting_attempts: 237,
            confirmed_inr: "40.78",
          },
        ],
      },
      traces: {
        items: teams.map((t, i) => ({
          ...t,
          request_id: "trace" + i,
          team_id: t.id,
          route: "primary",
          provider: i % 2 ? "gemini" : "azure_openai",
          http_status: 200,
          latency_ms: 612 + i * 173,
          occurred_at: new Date(Date.now() - i * 20000).toISOString(),
        })),
      },
      "teams/team0/keys": [{ id: "k", active: true, name: "Demo", rpm: 60 }],
      "teams/team0/prompts": {
        items: [{ id: "p", name: "Refund classifier", production_version: 1 }],
      },
      "teams/team0/prompts/p/versions": { items: [{ version: 2, id: "v" }] },
      "teams/team0/datasets": { items: [{ id: "d", name: "Refunds" }] },
      "teams/team0/evaluations": {
        items: [
          {
            id: "r",
            team_id: "team0",
            status: "completed",
            spec: { models: ["primary", "gemini"], versions: [1, 2] },
            created_at: new Date().toISOString(),
          },
        ],
      },
      "teams/team0/evaluations/r/comparison": [
        {
          prompt_version: 1,
          model: "primary",
          expected: 16,
          correct: 16,
          end_to_end_accuracy: 1,
          p95_latency_ms: 1600,
          confirmed_inr: "0.54",
        },
      ],
      "teams/team0/evaluations/r/results": {
        items: [
          {
            case_identifier: "delay",
            score_reason: "value_mismatch",
            model: "primary",
            prompt_version: 2,
          },
        ],
      },
    };
    await page.route("**/admin/**", async (route) => {
      expect(route.request().headers().authorization).toBe("Bearer sample");
      const path = new URL(route.request().url()).pathname.slice(7);
      await route.fulfill({ json: fixtures[path] ?? { items: [] } });
    });
    await page.goto("/");
    await page.getByLabel("Administrator token").fill("sample");
    const click = (name: string) =>
      page.getByRole("button", { name, exact: true }).first().click();
    await click("Sign in");
    await expect(page.getByText("₹330.79")).toBeVisible();
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(width);
    if (process.env.SHOTS)
      await page.screenshot({
        path: "/tmp/ui" + width + ".png",
        fullPage: true,
      });
    const nav = async (name: string) => {
      if (width < 1024) await click("Menu");
      await click(name);
    };
    await click("All traces");
    await click("Inspect");
    await click("Close");
    await page.getByLabel("Team scope").selectOption("team0");
    await nav("Teams & keys");
    await click("Edit");
    await click("Close");
    await nav("Prompts");
    await click("Manage");
    await page.getByText("Version 2").click();
    await expect(page.getByText("Promote v2")).toBeVisible();
    await click("Close");
    await nav("Datasets");
    await expect(page.getByText("Refunds")).toBeVisible();
    await nav("Evaluations");
    await click("Compare");
    await expect(page.getByText("value_mismatch")).toBeVisible();
    await click("Close");
    await nav("Sign out");
    await expect(page.getByLabel("Administrator token")).toBeVisible();
  });

test("Policy updates and paid execution require explicit actions", async ({
  page,
}) => {
  const writes: {
    path: string;
    body: Record<string, unknown>;
    key?: string;
  }[] = [];
  const fixtures: Record<string, unknown> = {
    teams: [
      {
        id: "t",
        name: "Support",
        active: true,
        default_routing_policy: "fastest",
        blocked_topics: [],
      },
    ],
    metrics: { requests: 0, providers: [], teams: [] },
    "teams/t/keys": [{ id: "k", name: "Demo", active: true }],
    "teams/t/prompts": { items: [{ id: "p", name: "Prompt" }] },
    "teams/t/datasets": { items: [{ id: "d", name: "Dataset" }] },
    "teams/t/datasets/d/snapshots": {
      items: [{ id: "s", version: 1, case_count: 16 }],
    },
    "evaluations/ready": { models: { primary: {}, gemini: {} } },
  };
  await page.route("**/admin/**", async (route) => {
    const req = route.request(),
      path = new URL(req.url()).pathname.slice(7);
    if (req.method() !== "GET")
      writes.push({
        path,
        body: req.postDataJSON(),
        key: req.headers()["idempotency-key"],
      });
    await route.fulfill({ json: fixtures[path] ?? { items: [] } });
  });
  await page.goto("/");
  await page.getByLabel("Administrator token").fill("sample");
  const click = (name: string) =>
    page.getByRole("button", { name, exact: true }).click();
  await click("Sign in");
  await page.getByLabel("Team scope").selectOption("t");
  await click("Teams & keys");
  await page.getByLabel("INR limit").fill("9.25");
  await click("Save team settings");
  await expect(page.getByRole("status")).toBeVisible();
  expect(writes[0].body.budget_inr).toBe("9.25");
  await click("Evaluations");
  await click("New comparison");
  await page.getByLabel("Team key").selectOption("k");
  await page.getByRole("combobox", { name: "Dataset" }).selectOption("d");
  await expect(page.getByLabel("Snapshot")).toHaveValue("s");
  page.once("dialog", (d) => d.dismiss());
  await click("Review paid run");
  expect(writes).toHaveLength(1);
  page.once("dialog", async (d) => {
    expect(d.message()).toContain("64 paid");
    await d.accept();
  });
  await click("Review paid run");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  expect(writes[1].key).toBeTruthy();
  expect(writes[1].body).toEqual({
    key_id: "k",
    prompt_id: "p",
    versions: [1, 2],
    models: ["primary", "gemini"],
    snapshot_id: "s",
  });
});
