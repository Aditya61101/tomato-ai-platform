import { expect, test } from "@playwright/test";

for (const demo of [false, true]) {
  test(`${demo ? "Demo" : "Administrator"} modal navigation on mobile`, async ({ page }) => {
    const width = demo ? 390 : 320;
    await page.setViewportSize({ width, height: 560 });
    const prefix = demo ? "/admin/mcp/demo" : "/admin";
    const token = demo ? "judge_" + "a".repeat(64) : "sample";
    let teamRequests = 0;
    await page.route("**/admin/**", async (route) => {
      const request = route.request();
      const path = new URL(request.url()).pathname;
      expect(path.startsWith(prefix + "/")).toBe(true);
      if (demo && path === prefix + "/session") {
        expect(request.method()).toBe("POST");
        expect(request.headers().authorization).toBeUndefined();
        return route.fulfill({ json: { token, expires_in: 1800 } });
      }
      expect(request.method()).toBe("GET");
      expect(request.headers().authorization).toBe("Bearer " + token);
      if (path === prefix + "/teams") {
        teamRequests++;
        return route.fulfill({ json: [{
          id: "team-one",
          name: (demo ? "PublishedDemoTeam" : "OperatorTeam").repeat(8),
          active: true,
          default_routing_policy: "cheapest",
          blocked_topics: [],
        }] });
      }
      if (path === prefix + "/teams/team-one/keys") {
        expect(demo).toBe(false);
        return route.fulfill({ json: [] });
      }
      return route.fulfill({
        json: path.endsWith("/metrics") ? { requests: 0, providers: [], teams: [] } : { items: [] },
      });
    });
    await page.goto("/");
    if (!demo) await page.getByLabel("Administrator token").fill(token);
    await page.getByRole("button", { name: demo ? "Explore live demo" : "Sign in" }).click();

    const menu = page.getByRole("button", { name: "Menu", exact: true });
    const drawer = page.getByRole("dialog", { name: "Navigation" });
    const refresh = page.locator("header button[aria-label=Refresh]");
    const backdrop = page.locator('[data-slot="dialog-overlay"]');
    const scrollY = () => page.evaluate(() => window.scrollY);
    await expect(menu).toBeVisible();
    await page.getByLabel("Team scope").selectOption("team-one");
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);

    await menu.click();
    await expect(drawer).toBeInViewport();
    await expect(backdrop).toBeVisible();
    await expect(drawer.getByRole("button", { name: "Close navigation" })).toBeFocused();
    await page.keyboard.press("Shift+Tab");
    await expect(drawer.getByRole("button", { name: "Sign out" })).toBeFocused();
    await page.keyboard.press("Tab");
    await expect(drawer.getByRole("button", { name: "Close navigation" })).toBeFocused();

    const refreshBox = (await refresh.boundingBox())!;
    const outside = { x: refreshBox.x + refreshBox.width / 2, y: refreshBox.y + refreshBox.height / 2 };
    const requestsBeforeDismissal = teamRequests;
    await page.mouse.move(outside.x, outside.y);
    await page.mouse.wheel(0, 500);
    await expect(page.locator("body")).toHaveCSS("overflow", "hidden");
    await expect.poll(scrollY).toBe(0);
    // Click the backdrop directly over Refresh to verify the background action is blocked.
    await page.mouse.click(outside.x, outside.y);
    await expect(drawer).toHaveCount(0);
    await expect(menu).toBeFocused();
    expect(teamRequests).toBe(requestsBeforeDismissal);
    await page.mouse.wheel(0, 500);
    await expect.poll(scrollY).toBeGreaterThan(0);

    await menu.click();
    await page.keyboard.press("Escape");
    await expect(drawer).toHaveCount(0);
    await expect(menu).toBeFocused();

    await menu.click();
    const teamPage = demo ? "Teams" : "Teams & keys";
    const target = drawer.getByRole("button", { name: teamPage, exact: true });
    await expect(target).toBeInViewport();
    // A normal click requires Playwright's hit test to reach the drawer above the backdrop.
    await target.click();
    await expect(drawer).toHaveCount(0);
    await expect(page.getByRole("heading", { level: 1, name: teamPage })).toBeVisible();
    await expect(menu).toBeFocused();
    if (demo) {
      await expect(page.getByRole("button", { name: "View overview" })).toBeVisible();
      await expect(page.getByRole("button", { name: "Save team settings" })).toHaveCount(0);
    } else {
      await expect(page.getByRole("button", { name: "Save team settings" })).toBeVisible();
    }
    await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);

    await menu.click();
    await expect(drawer.getByRole("button", { name: teamPage, exact: true })).toHaveAttribute("aria-current", "page");
    await page.setViewportSize({ width: 1024, height: 760 });
    await expect(drawer).toHaveCount(0);
    await expect(menu).toBeHidden();
    const desktopNav = page.getByRole("navigation", { name: "Console" });
    await desktopNav.getByRole("button", { name: "Traces" }).click();
    await expect(desktopNav.getByRole("button", { name: "Traces" })).toHaveAttribute("aria-current", "page");
    await expect(page.getByRole("heading", { level: 1, name: "Traces" })).toBeVisible();

    await page.setViewportSize({ width, height: 560 });
    await menu.click();
    await drawer.getByRole("button", { name: "Close navigation" }).click();
    await expect(menu).toBeFocused();
    await menu.click();
    const refund = page.waitForEvent("popup");
    await drawer.getByRole("link", { name: /Refund agent/ }).click();
    await expect(drawer).toHaveCount(0);
    await expect((await refund).getByRole("heading", { name: "Who needs help?" })).toBeVisible();
  });
}
