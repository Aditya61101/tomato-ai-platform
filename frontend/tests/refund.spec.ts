import { test, expect } from "@playwright/test";

for (const width of [390, 1440]) test("Refund flow " + width, async ({page}) => {
  await page.setViewportSize({width, height: 900});
  const order = {order_id:"T-201", item:"Dosa", amount_paise:18000, state:"open", eligibility:"eligible"};
  const pending = {...order,state:"pending",reference:"offer",expires_at:new Date(Date.now()+600000).toISOString()};
  let turns = 0, actions = 0;
  await page.route("**/admin/**", async r => {
    expect(r.request().headers().authorization).toBe("Bearer operator");
    const path = new URL(r.request().url()).pathname;
    await r.fulfill({json: path.endsWith("/teams") ? [] : path.includes("/traces/abc") ? {provider:"gemini"} : {items:[],teams:[],providers:[],requests:0}});
  });
  await page.route("**/refund/**", async r => {
    expect(r.request().headers().authorization).toBe("Bearer customer");
    const path = new URL(r.request().url()).pathname;
    if (path.endsWith("/orders")) return r.fulfill({json:[order]});
    const body = r.request().postDataJSON();
    if (path.endsWith("/chat")) {
      expect(body.conversation_id).toBe(turns++ ? "cid" : undefined);
      return r.fulfill({json:{order:pending,conversation_id:"cid",message:"Offer ready",
        tool_events:[{name:"get_order",status:"ok",latency_ms:10}],gateway_request_ids:["abc"]}});
    }
    expect(body).toEqual({order_id:"T-201",reference:"offer"});
    actions++;
    const decision = width===390 ? "decline" : "confirm";
    expect(path).toBe("/refund/"+decision);
    await r.fulfill({json:{...pending,state:decision==="confirm"?"refunded":"declined"}});
  });
  const click = (name:string) => page.getByRole("button",{name,exact:true}).click();
  await page.goto("/");
  await page.getByLabel("Administrator token").fill("operator");
  await click("Sign in");
  if(width===390) await click("Menu");
  await click("Refund agent");
  await page.getByLabel("Customer token").fill("customer");
  await click("Load orders");
  await click("My item was missing");
  await click("Send");
  await page.locator("summary").first().click();
  await click("Trace 1 · abc");
  await expect(page.getByText(/gemini/)).toBeVisible();
  await page.keyboard.press("Escape");
  await page.getByLabel("Message",{exact:true}).fill("Okay proceed");
  await click("Send");
  await expect(page.getByText("Offer ready")).toHaveCount(2);
  expect(actions).toBe(0);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
  await click(width===390?"Decline":"Confirm mock refund");
  await expect(page.getByRole("status").first()).toHaveText(width===390?"declined":"refunded");
  expect(actions).toBe(1);
  await click("Switch customer");
  await expect(page.getByLabel("Customer token")).toHaveValue("");
  await expect(page.getByText("Offer ready")).toHaveCount(0);
});
