---
title: MCP Connectors
type: prd
project: y-agent
feature: mcp-connectors
status: active
---

# MCP Connectors

## Motivation

Claude Code-backed y-agent sessions exclude ambient MCP configuration, so users cannot centrally connect an external MCP server, authorize it, select its tools, and make them available across their bots. Configuring a server manually on a VM provides no authoritative owner-scoped switch, web authorization flow, or clear launch explanation. This PRD synthesizes the completed requirements interview for todo 3796; Roy confirmed Q1-Q10 including required OAuth in v1 on 2026-09-30.

## Decisions

- Provide an MCP connector module for remote HTTPS Streamable HTTP servers, with Alpha Vantage as the first preset; web and CLI management use the same authoritative state and validation. One switch applies to all of the owner's Claude Code-backed bots, with no per-bot or per-chat override in v1; non-Claude-Code inline backends stay unchanged.
- Changes apply at the next actual process launch, including resume; running processes are not interrupted or reconfigured. Steer and monitor handoff retain the launch snapshot; credential refresh may occur without widening it. Disconnect or removal can make a running connector fail auth; there is no hot revocation promise.
- Desired enablement, authentication readiness, last test result, and applied launch state are separate facts; a saved switch is not evidence of connection, and a test is an observation, not continuous health.
- Module and host boundary: the module owns web/CLI management and its API facade. Worker-consumed connector state, authorization transactions, central credentials, runtime enforcement, and launch integration stay in the host runtime kernel, exposed through narrow versioned owner-bound capabilities; no module bundle is imported into the worker. Public payloads use public identifiers. Migrations remain maintainer-applied. Module disable or rollback is not credential revocation.
- Authentication mode is explicit and mutually exclusive: OAuth, static header secret, or no-auth. OAuth uses authorization code with S256 PKCE and short-lived single-use state bound to the initiating owner, connector, and redirect; the redirect is an RFC 8252 loopback URI caught by a one-shot listener in the CLI connect command, which submits the result to a JWT-authenticated route (no anonymous host callback route; web UI directs to CLI). Credentials are stored centrally as plaintext at rest (no encryption, Roy 2026-10-01), write-only, redacted, and excluded from ordinary reads, logs, artifacts, chat history, and process records; automatic refresh is supported, rotated refresh tokens persist atomically, late writes cannot resurrect disconnected auth, and static bearer tokens are manual. Public surfaces see only authorization URLs and sanitized outcomes. Secrets never appear in URLs, command arguments, generated bundles, or git. An agent under the same VM OS user is not isolated from readable files; make no stronger sandbox claim. Disconnect removes reusable credentials (and reports provider revocation failures honestly); disable preserves authorization.
- Tool authority: authenticated discovery precedes approval; approval is explicit by connector-scoped tool identity, empty approval means no tools, Select all covers only currently discovered tools, and new provider tools are excluded until approved. Removed approved tools stay unavailable. The approved subset is enforced in real MCP discovery and dispatch even though the harness runs with bypassPermissions; approved tools run unattended without per-call prompts; resources, prompts, or alternate dispatch cannot bypass the boundary. V1 exposes tools only and provider annotations are hints, not safety guarantees. Endpoint or authentication identity changes require fresh validation and tool approval. Failed tool calls return errors, never invented results, results from another service, or ambient configuration. Failures are isolated, sanitized reasons are visible with reconnect/retry, and connection/refresh attempts are bounded.
- Network boundary: only remote HTTPS Streamable HTTP endpoints; validate destinations for calls, OAuth discovery, registration, exchange, and redirects, blocking loopback, link-local/metadata, and private/internal addresses including DNS and redirect bypass. Credentials bind to validated origins and are not forwarded across unapproved redirects. Provider metadata, descriptions, and errors are untrusted content.
- Alpha Vantage acceptance uses the MCP endpoint (not its landing page) and must exercise OAuth end to end; static API key mode is optional and uses the supported header rather than query string. Credentials are entered only through the approved setup surface, never interview messages or committed docs. Implementation must establish the live contract before reporting success.
- Security and isolation are strict: supply only the host-resolved launch configuration, do not enable ambient user/project MCP config or alter global Claude Code settings, use protected per-launch material rather than secret-bearing arguments, and enforce both real tool allowlist and refresh semantics (a launch-only bearer token or prompt-level rule is insufficient).

## Out of Scope

- Other execution backends, per-bot/per-chat overrides, public multi-user sharing, or a marketplace.
- Stdio servers, local command execution, legacy SSE transport, and private-network endpoints.
- Immediate hot reload, guaranteed in-flight cancellation, or hot revocation of running sessions.
- Per-call human approval, automatic approval of new tools, or treating provider annotations as proof of safety.
- VM-local OAuth login, independent CLI token stores, provider-specific OAuth scripts, or universal OAuth compatibility.
- MCP resources/prompts, arbitrary tool execution as a connection test, or automatic provider replacement.
- General chat lifecycle, routing, and steer mechanics (owned by [chat-core](chat-core.md), [bot-routing](bot-routing.md), [chat-steer](chat-steer.md)); module packaging and rollback (owned by [module-system](module-system.md)).
