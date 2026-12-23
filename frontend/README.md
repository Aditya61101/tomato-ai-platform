# Tomato operator console

Run the control API on 127.0.0.1:8001 and start the console from the repository root with Node 20+.

    node frontend/server.mjs

Open http://127.0.0.1:8080 and enter the administrator bearer token without the Bearer prefix. Refresh or sign out to clear it. The loopback proxy serves static files and forwards only admin requests to the local control plane. For hosting, serve the three static assets with a same-origin HTTPS /admin/** rewrite to the control service. Never bundle an admin token or publish it as a demo login. This is a privileged operator console.

Overview uses the last 24 hours. Select a team to edit policies, issue or disable keys, create immutable prompt versions and labelled snapshots, promote or roll back, and compare models. Inspect trace details from Traces or a comparison. Refresh runs manually. New comparisons require explicit confirmation and incur provider charges. If submission times out, check the runs list before opening a new submission. The same form retries with the same idempotency key.

Local smoke check: sign in, review spend, change scope, inspect a trace, open a prompt version and open a historical comparison. Verify that signing out returns to the login page. No paid calls are necessary.

Run `node --test frontend/console.test.mjs` from the repository root for mock rendering and loopback proxy checks. These tests do not connect to deployed providers.
