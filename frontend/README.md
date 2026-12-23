# Tomato operator console

React, strict TypeScript, Vite, Tailwind CSS, shadcn/ui (New York Button and Dialog with individual Radix packages), Lucide and TanStack Query. Inter is bundled locally. The console calls only the control plane. It contains no provider credentials or demo data.

## Local setup

Start the Phase 4 control service on 127.0.0.1:8001 with migrations applied. Use Node 22.12+ or 24 and run these commands from the repository root.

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

Tests intercept /admin with synthetic responses and exercise desktop and mobile navigation, policy changes and payment confirmation without provider calls. Set CHROMIUM_PATH to use a compatible installed executable. Stop any existing dev server on port 8080 before running tests.

## Hosting

Serve dist/ over HTTPS and route /admin/** to the control service on the same origin before any SPA fallback. Disable caching for admin responses. The development proxy is not part of the static build. This is a privileged console. Use separate restricted access for a public demo. No backend changes or deployment are included here.
