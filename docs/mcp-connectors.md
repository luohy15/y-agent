# MCP connectors: deployment and operations

Requirements: [MCP Connectors PRD](prd/mcp-connectors.md). Management UI/CLI live in the `mcp` module repository. Host backend contract **v22** is required by the module. This runbook records rollout constraints and secrecy policy, not evidence that production OAuth or a model-driven tool call has succeeded.

## Boundary and configuration

The API owns OAuth, central credentials, provider connections and the runtime gateway. The worker mints an owner/process-scoped launch grant and stages a fixed adapter on the VM; the adapter calls the API with that grant, never with provider credentials. Module publication or rollback does not change host credential state.

Deployment values are non-secret configuration through the existing GitHub environment `CONFIG` JSON or the manual deploy environment; both paths pass the same SAM parameters, authoritative in `template.yaml`. Provider tokens, static headers and client secrets must never go there. URLs, including the gateway URL, are explicitly configured, never inferred from a request Host header; with a CloudFront-generated hostname, override the gateway explicitly once the distribution is known. The worker, not just the API, needs the gateway URL and the maintainer gate; connectors of a non-maintainer owner are skipped at launch (`maintainer_required`).

Deploy helpers forward only nonempty environment values. Unsetting a value is not an emergency revocation method and does not reliably clear an existing stack parameter; clearing a parameter needs a reviewed deployment change set. Use connector disconnect/stop for access removal.

## OAuth redirect

There is no API-hosted callback and no callback configuration. `y mcp connect <id>` runs a one-shot loopback listener on an ephemeral port; the browser that consents must run on the same machine as the CLI. The host consumes the single-use state and keeps the PKCE verifier, then exchanges the code centrally. The web UI only shows the CLI command. A manually registered OAuth client must have a loopback redirect that accepts any port (RFC 8252); a provider pinning one exact port cannot be used.

## Credential storage, logging and observation

Credentials (static headers, OAuth client secrets, tokens), the in-flight PKCE verifier and runtime upstream session state are stored as **plaintext** JSON in PostgreSQL (Roy, 2026-10-01: no encryption at rest, no KMS). Database access, backups and `psql` sessions are therefore secret-bearing. Kept protections: management reads are write-only (no API, CLI or UI surface returns a secret), logs and error payloads are redacted, rows are owner-bound, and the launch grant is stored only as a digest. The plaintext occupies the existing credential column, so no schema change was made; an unreadable stored value answers `reconnect_required`. Application egress rejects private/loopback/link-local/metadata destinations, pins DNS results and verifies TLS; do not disable those checks to repair connectivity.

Gateway operation budgets are 10s (ordinary operations) and 30s (`tools/call`); startup probes have a separate 15s selection budget. Keep any added proxy timeout above 30s with response-overhead headroom. An `excluded` connector was left out of this launch and cannot be revived in place by a late probe result.

The template deliberately has no CloudFront access logging. Before enabling any distribution, real-time, WAF, reverse-proxy, tracing or request-capture logging, arrange exclusion/redaction **before persistence** for Authorization/Cookie headers and request/response bodies on MCP paths (OAuth completion carries a one-time code and state). Do not log provider payloads, consent URLs, state, codes, token responses or launch context files; application filtering cannot sanitize upstream infrastructure logs, and retrofitting redaction after data is logged is not protection. Observe only public connector/launch IDs, sanitized outcome/error codes, duration and HTTP status. Never paste a consent or loopback redirect URL, grant or raw provider failure into chats, todo progress, screenshots or deployment diagnostics.

## VM adapter and process boundary

The worker's deployed AgentLayer includes the adapter; each launch copies those exact bytes with private config/context, so the worker build/commit is the adapter version. Updating a repository on the VM alone does not upgrade it; keep API and worker artifacts from the same reviewed host candidate.

Launch private directories are mode 0700 and files 0600; only the private context holds the grant and command arguments carry file paths. Never inspect or archive them for support. The same VM OS user can read them; this is not a sandbox against that user. Cleanup removes the launch's exact directory on normal exit and failed staging; interrupt/self-kill and stale-relaunch use a chat-hash prefix scan, and preflight housekeeping runs the same scan best-effort without delaying a launch. After a VM crash, remove only confirmed orphan directories through an approved cleanup, never a blanket deletion while sessions run.

Fresh and resumed processes use strict host MCP config, falling back to strict empty MCP config with a sanitized warning while built-in tools remain available. Steer and monitor handoff retain the existing launch. Completion/stop revokes the grant; a lost monitor leads to 30-minute idle expiry. Disconnect removes reusable central auth but does not cancel a provider operation already in flight.

## Ordered rollout (separate authorization required)

1. Freeze repository, target environment/ref, baseline/candidate SHAs and included todos, including the separate `mcp` module candidate. Obtain rollout authorization and the publication slot. Provider redirect acceptance, VM prerequisites and quota-consuming acceptance must be explicit; PRD approval is not permission.
2. **Manual DDL before host deploy.** The maintainer applies the additive, local-only migration SQL with backup and catalog verification; SAM/CI/admin never run it automatically. Record its checksum and confirmation. Every new Claude Code launch touches MCP tables, even with no connectors enabled; deploying the host first produces connector-load warnings on ordinary chats.
3. Deploy the reviewed host API and worker together (AgentLayer and SAM parameters). Check contract v22 before publishing the module: a v21 module's Connect fails on a v22 host, so publish the v22 module right after the host. Do not print all Lambda environment variables.
4. Verify VM prerequisites, then run deterministic fixture gates; fixture traffic is not live provider acceptance. Publish the separately reviewed `mcp` module under its own authorized candidate and slot. Host deployment enables no connector automatically.
5. **Alpha Vantage prerequisite:** the provider must accept the loopback redirect with an arbitrary port for the registered (DCR or manual) client, confirmed from provider source or deployed evidence before live acceptance. Do not ask for a wildcard domain; metadata advertising OAuth is not evidence of consent.
6. Live acceptance is manual: Roy connects on a machine with a browser, consents and discovers tools; approve one deliberately chosen bounded read-only flat tool and enable it; a fresh Claude Code process must list and execute only the approved tool despite bypassPermissions, and a relay-backed bot is checked too. Built-in `--tools` selection must not hide MCP tools. Keep the process across token expiry to confirm central refresh without widening policy, then alter approval/disable and observe the next-launch notice. Separately test write-only static `apikey` header mode, replacement/clear/disconnect; static-key success does not satisfy OAuth acceptance. Record only sanitized observations.

## Recovery, rollback and evidence

- `not_ready`/Connect unavailable: check metadata reachability without capturing payloads and that the CLI listener port is reachable from the local browser. `reconnect_required` needs fresh consent (also the answer for an unreadable stored credential). A transient provider failure may be retried explicitly; never automatically repeat an uncertain `tools/call`. A launch marked `excluded` requires stop/resend.
- Disable preserves credentials and affects next launches. For immediate removal of reusable auth, disconnect/remove and stop affected chats; provider-side revocation is separate and may fail even though local auth was destroyed. Stop/resend is the explicit process boundary; nothing cancels already-executing upstream work. Module disable/rollback alone does not revoke credentials or grants.
- Before an authorized host rollback, stop MCP-backed processes and disconnect or disable selected connectors. Keep the additive schema intact; older module versions cannot roll back central state. A host below contract v22 makes the v22 module incompatible; the pre-round-2 host (v21) expects KMS envelopes, so plaintext credentials are unreadable there (`key_unavailable`); roll back only together with a disconnect. Retain old deployed artifacts for separately authorized recovery rather than deleting tables.
- Local-only fixture tests are not committed under project policy, and they do not prove live provider consent, external log redaction, VM networking or actual model tool exposure; keep those as explicit rollout evidence.
