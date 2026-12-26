# Tomato operator console

React, strict TypeScript, Vite, Tailwind CSS, shadcn/ui (New York Button and Dialog with individual Radix packages), Lucide and TanStack Query. Inter is bundled locally. The console calls the control plane and the optional refund service. It contains no provider credentials or demo data.

## Local setup

Start the integrated control service on 127.0.0.1:8001 with migrations applied. Use Node 22.12+ or 24 and run these commands from the repository root.

    cd frontend
    npm ci
    npm run dev

Open http://127.0.0.1:8080 and sign in with the admin token alone. Vite proxies /admin to the local control service. Sign out or reload to clear the in-memory session. Keys are displayed once after issuance. Never put credentials in VITE variables, screenshots, test fixtures or a published demo login.

## Workflows

Overview and traces show the preceding 24 hours. Spend is confirmed INR. The provider chart counts accounting attempts, including retries. Select a team to narrow the dashboard or edit routing, budgets, blocked topics and keys. Clearing a budget removes its cap.

Use Prompts and Datasets to publish immutable JSON revisions. Promote a prompt from its version details, including a previous version for rollback. Promotions send the currently displayed version as a concurrency check.

Evaluations requires a running worker, gateway, active team key, labelled snapshot, two versions and two enabled model aliases. Review the paid cell count before submitting. Provider retries may incur additional charges. A retry within the same open form reuses its idempotency key. Check the runs list after a timeout before opening a fresh form. Runs refresh every five seconds while viewing Evaluations. Open Compare for accuracy, latency, confirmed spend, scoring reasons and trace links. Older results may have no scoring reason.

## Verification

    npm run build
    npx playwright install chromium
    npm test

Tests intercept /admin and /refund with synthetic responses and exercise desktop and mobile navigation, policy changes and payment confirmation without provider calls. Set `CHROMIUM_PATH` to use a compatible installed executable. Set `PLAYWRIGHT_PORT` to a free port when the local dev server is already using 8080.

Run the navigation tests against the optimized CSS after `npm run build`. In PowerShell, set `$env:PLAYWRIGHT_PREVIEW = "1"` and run `npm test -- navigation.spec.ts`. This serves the built bundle with Vite preview and uses the same mocked API routes.

## Hosting

Use the [release topology](../README.md#run-the-applications-behind-one-origin) to serve the built apps and proxy their APIs on one origin. The outer TLS ingress must preserve authorization and restrict operator access. Vite's local proxy is for development.

## Phase 5B · Customer support

Apply the integrated Alembic migrations, set `REFUND_DEMO_ENABLED=true` in the backend `.env` and run `docker compose --profile refund up -d --build`. Keep the refund team key and both legacy customer tokens server-side. Start Vite as above.

- Open http://127.0.0.1:8080/refund directly in an incognito window. No admin login is required. Select Asha or Kabir to start a fresh 30-minute demo. The bearer and last 30 exchanges per order live in memory. Switching customer or reloading discards them. Existing tokens expire server-side.
- Select an order, fill a suggestion and send it with Enter or the send button. Shift+Enter inserts a newline. The message appears immediately and the composer clears while support checks the order. You can draft another message during that check, with sending disabled until it completes. Chat uses the team's gateway budget. Only the explicit confirmation button completes a mock refund. Refresh orders after an uncertain response. Asha has eligible, review and expired-window examples. Kabir has one eligible order.
- A failed chat keeps the submitted message and error together. Edit message copies the text into an empty composer for manual recovery. Failed requests do not erase the last successful conversation ID or automatically retry paid calls.
- Open /admin or / for the operator sign-in. The Refund agent link opens the customer page separately. Inspect gateway activity in Traces using the refund team filter. Customers see no tool or trace controls.

For static hosting, serve the SPA at /refund, /refund/, /admin and /. Proxy /refund/demo/session, /refund/orders, /refund/chat, /refund/confirm and /refund/decline to the refund service (local port 8002). Proxy admin API subpaths to the control service. Preserve Authorization, disable API response caching and allow 105 seconds for chat. Protect the admin API and rate-limit public demo traffic. Vite proxies are development-only.

Verification passed the production build and five Chromium tests including desktop and mobile confirmation/decline, customer switching, conversation continuity and absence of admin requests. An additional browser smoke test used Vite, FastAPI, PostgreSQL and a mocked gateway at 390px and 1440px. No paid provider calls were made.

The chat submission follow-up passed the production build and all six Chromium tests. Deferred responses verified immediate bubbles and composer clearing before either a button- or Enter-submitted request completes, next-draft preservation, multiline input and prevention of overlapping sends at both viewport widths. An added failure test verified message retention, explicit editing, conversation ID reuse and recovery after conversation expiry. These tests used mocked responses and did not make paid calls.
