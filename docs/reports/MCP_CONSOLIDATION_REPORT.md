# MCP package consolidation

Base: main at `224901a181b69f4adb4227d7b2e573408f9b8971`.

## Scope and architecture

Moved the read-only MCP server, Explorer bridge, Copilot, demo authorization,
shared LangChain gateway adapter and existing verification modules into
`tomato/platform_mcp`. Imports are package-qualified and the refund service
uses the same adapter. The old independent Dockerfile, Compose project,
requirements file and source directory are removed. The operational guide
is now [PLATFORM_MCP.md](../PLATFORM_MCP.md).

Added MCP 1.29.0 to the root project and regenerated uv.lock. The lock adds
nine packages (including a platform-conditional dependency); no preexisting
locked dependency version changed. This deliberately uses the backend's
existing HTTPX, Redis, JSON Schema and Uvicorn versions in MCP rather than
maintaining separate version pins.

The MCP process remains independent from gateway, control, refund and
workers. It uses the shared backend image, the optional development mcp
Compose profile and the existing private network. Only loopback 8090 is
published, with read-only filesystem, all capabilities dropped and
no-new-privileges. The service receives its dedicated operator MCP secret,
control bearer, scoped Copilot gateway key and Redis/session configuration.
It does not receive provider credentials or direct PostgreSQL credentials.
The external five MCP tool names, HTTP routes, guest authorization,
memory, quota behavior and gateway-only model calls remain unchanged.
No database migration or frontend API changes are needed.

## Release and rollback

The production release script selects managed MCP when MCP_HOST is configured
and validates its settings before stopping the prior release. Its service
health endpoint returns only a status and is not forwarded by public Nginx.
The release includes the managed process in stop, start and rollback,
checking its health before recording a successful release.

The first cutover identifies the legacy container by the exact
tomato-operations/platform-mcp Compose labels, stops it to free port 8090,
and retains it for rollback. A retained pre-consolidation backend image
uses that legacy container rather than starting a module absent from that
image. Recovery checks its unauthorized MCP response, not the new health
endpoint. The legacy container must not be removed while such rollback
is supported. Managed-to-managed releases use the selected immutable
backend image. If MCP is explicitly disabled, the core stack can still
be deployed; configured public demo teams require MCP. See
[deployment procedure](../DEPLOYMENT.md#managed-mcp-cutover).

The root-only production environment, existing database, Redis data and
Copilot/refund keys remain unchanged. No paid calls or live production
changes were made.

## Verification

- Python 3.13.15, uv 0.13.15: locked dependency sync and lock check passed.
- Ruff check and format check passed.
- Full non-live suite: **368 passed, zero skipped, five live tests
  deselected**, in 91.90 seconds. Real, isolated PostgreSQL 17.12,
  pgvector 0.8.0, and Redis 8.0.2 were started on loopback using extracted
  Debian packages; no development or production stores were accessed.
  These versions differ from the pinned production containers
  (pgvector 0.8.2/PostgreSQL 17 and Redis 7.4.12). CI retains the pinned images.
- Five new standard pytest cases exercise SDK discovery and read-only
  invocation, mocked Copilot dialogue, mocked public session authorization,
  real Redis context/lease/expiry, and real Redis demo sessions. Existing
  gateway adapter, refund, schema, accounting and routing tests passed.
- All 18 release-script harness cases passed using a private user/mount
  namespace with synthetic commands; four new cases cover MCP cutover,
  readiness failure and legacy recovery, preflight failure before shutdown,
  and rollback to a managed image.
- Docker Compose CLI 2.26.1-4 validated both development and production
  configurations. Resolved production config confirmed shared image,
  loopback 8090, read-only root, dropped capabilities, private service
  dependencies, and no provider/database credential environment entries.
- Bash syntax and diff whitespace checks passed.

The Docker engine is unavailable in this workspace. No actual image build,
running Compose rollout, live public browser check or paid model check was
performed. CI now builds the shared image, runs the release harness and
protocol smoke test inside it, and runs the complete selected pytest suite
against its pinned stores; review its actual result before merging.
The MCP SDK emits the previously observed nonfatal Pydantic lifespan
forward-reference warning. This was not changed by the packaging refactor.

## Operator acceptance

After CI passes, use the updated [local setup](../PLATFORM_MCP.md) and
[production cutover](../DEPLOYMENT.md#managed-mcp-cutover). Verify unauthenticated
MCP returns 401, the official client discovers all five named tools,
the judge console has only published teams, and the Copilot conversation
uses the existing budgeted gateway service key. Recheck the refund agent.
Only the optional paid dialogue verification incurs provider usage.
