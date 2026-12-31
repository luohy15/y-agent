# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Weekly release cadence since 0.5.1: one `0.5.x` per ISO week (Mon–Sun), dated to that
week's final day. The current week's in-progress entry sits under `[Unreleased]` until
that Sunday, when it is stamped with the next version and date. Backlog between
2026-02-15 and 2026-04-23 was reconstructed from git history.

## [Unreleased]

### Added

- **User node lifecycle management (5124)**: `y node provision <user>` (with `--dry-run`, `--mode tenant|developer`, `--revision`, `--region`, `--instance-type`, `--volume-size`), `y node upgrade|rollback|health` (forwarded to the control plane), `y node audit`, `y node quota` and `y node destroy --user <id>` (`--dry-run`, `--confirm`, `--keep-snapshot`) now maintain one default EC2 node per user as idempotent, tagged, auditable operations; `GET /api/node-lifecycle/audit` and `/quota` are maintainer-only, a read-only `node_health_check` runs every five minutes in the control-plane scheduler (`NODE_HEALTH_CHECK_ENABLED`), and `migration/5124_node_lifecycle_audit.sql` adds the append-only `node_lifecycle_audit` table. Provisioning generates or imports a per-user ed25519 key stored encrypted in `vm_config.api_token`, validates the subnet's NAT egress and instance template, uses a dedicated control-plane-only security group (8080/22) with no RDS path for tenant nodes, writes mode-0600 node `.env` with `Y_AGENT_FILE_SERVICE_SIGNING_SECRET` in both modes, installs NOPASSWD sudo, initializes the file service and sleep hook, and registers `vm_config`; destruction refuses while chats or processes are running, disables entry first, terminates the instance without a snapshot unless `--keep-snapshot`, and removes the security group, key pair, RDS rules and `vm_config` row. Design is recorded in `docs/prd/user-node-management.md`.

- **Usage per-user isolation and admin statistics (5126)**: every usage-window source, including `openrouter`, is now rolled up per user from the request ledger; `POST /api/usage/sync` always targets the caller, and `model-daily`, `model-hourly`, `daily-totals`, `model-activity` and `rate` return only the caller's rows by default while accepting an optional public `user` parameter (admin-only for another user, 403 otherwise, 404 for unknown ids). OpenRouter account analytics is read-only and never writes user windows; `GET /api/usage/users` and `y usage users [--time|--from|--to] [--json]` show each user's all-source tokens and requests plus paid-only cost with its cost basis, and `usage-context.show_account_usage` gates the module user selector. `migration/5126_usage_per_user_isolation.sql` is a data migration that rebuilds per-user `source='openrouter'` rows from the ledger and requires explicit user approval.

- **Structured dev callbacks, todo open and trace context (5118)**: `y chat` dispatch accepts `--callback-phase|verdict|candidate|evidence|worktree`, validated as a single `[dev-callback] {"phase":...,"verdict":...}` line appended to the dispatch prompt (dispatch-shaped messages only, rejected on tag handoffs and interactive mode), and the web renders a trailing marker as a structured footer with verdict tone, truncated metadata and a short filename evidence chip while keeping the stored line verbatim. `POST /api/todo/open` and `y todo open <id> [--chat-id]` claim and activate a todo in one locked transaction (never reopening completed or deleted work) with full detail; `y todo get --trace-context` appends a best-effort summary of trace chats, dev worktrees/deliveries and release slots/waiters. Dev-release grant receipts collapse same-coordinate wakeups within 180 seconds (`deduped`), record `self_acquired` when the enqueueing owner chat already holds the undelegated grant, and include target, candidate and publisher state in the notice; `migration/5118_dev_release_waiter_delivery_states.sql` widens the waiter delivery-state check constraint.

- **Dev-release atomic dispatch and delegate binding (5117)**: `POST /api/dev-release/dispatch` creates an empty idle chat, binds it as publisher in one generation-checked transition, and only then delivers the execution turn (a failed bind discards the chat; an exact retry reuses the bound chat); enqueue accepts `delegate_chat_id` and `delegate_message` so a grant binds that pre-created chat as publisher and delivers its message. `migration/5117_dev_release_delegate.sql` adds the two nullable waiter columns.

- **Markdown table of contents includes h1 headings when no h2/h3 exist (5106)**: the shared heading extractor lists every `h1` only when a document has no `h2`/`h3`, keeping `h4`-`h6` out.

- **Weekly and monthly usage aggregation and browser-timezone bucketing (5155)**: `GET /api/usage/model-weekly` and `GET /api/usage/model-monthly` fold day windows server-side into local Monday or first-of-month rows; `model-daily`, `model-weekly`, `model-monthly` and `daily-totals` accept a browser IANA `tz` and re-bucket covered day rows from hour windows (gap dates keep stored day rows and mixed dates carry `mixed: true`), while `model-hourly` is capped at seven calendar days (168 hour buckets) and derives `partial` from the server instant. The web usage Over-time averages row is hidden at W/M views.

- **Ctrl+R keyboard region refresh (5158)**: on Apple platforms, Ctrl+R refreshes the current region (left sidebar, right sidebar, chat or centre tab) instead of reloading the page; the region follows the most recent pointer press or keyboard-driven focus change, falls back to the visible centre surface when the candidate is hidden, renders a quiet inset cyan outline on the selected sidebar content area, and triggers that region's own refresh (sidebar panel refresh, chat reload, per-tab refresh preserving unsaved edits).

- **Direct messages between Managers (5190)**: `y chat --role manager --tag <tag> -m ...` (without `--new`) sends a one-way internal message from any active root Manager (general or any registered tag) to another Manager, with no parent/child hierarchy limit; self-delivery (same identity as source) is rejected with 400, the target's active session is ensured and receives the message with its source chat link, `general` ensure sessions use `skill='manager'`, and Manager-to-Manager messages never mirror to or reply on IM.

- **Per-routine bot selection (5165)**: routines accept a per-routine `--bot` name (`bot_name`) that overrides the policy `slow` bot for the directly triggered chat, falling back to the policy `slow` bot (or literal `slow`) when unset; the routine `--backend` setting is removed with the triggered chat's backend left unset, and a legacy `backend` field from an old client is ignored.

- **Recently opened ordering in the file search palette (5176)**: the web file search palette now lists recently opened files and modules in one most-recent-first order (capped at 20, cached browser-locally and persisted in the workspace payload with legacy `recentFiles` migration), groups them under a Recently opened section, and shows keyboard shortcut hints in the palette footer.

- **Image-input fallback routing (5194)**: an image turn routes only to provider routes on the same bot that serve the backend, pass the subscription quota gate and can accept images, where image capability requires an OpenRouter ingestion pipe (recognized from the route base URL/key, never the route label) and a catalog model declaring `image` input; the existing pin is kept when image-capable, otherwise a deterministic weighted draw selects an eligible route (source `image`) and writes it as an automatic `chat.provider_route` pin, overriding an unusable explicit creation pin and clearing its explicit provenance so later text turns stay on that route; no eligible image-capable route fails the launch before start with an error naming the model and provider/route, and image fallback never crosses bots.

- **Gateway entry chat and unified input/output record (5197)**: a new `role='entry'` chat is the gateway layer's channel-neutral input/output record (never enqueues turns, stays idle, splits historical rows at 1000 messages or 1 MB, exposes only the latest row through `GET /api/chat/entry`, and is excluded from default chat lists, search and CLI list, which gains `--role entry`); accepted Telegram, WeChat and web inputs and explicit `gateway.send` outputs are written through one `storage.service.entry_chat` writer, the WeChat outbox writes back only the delivery state of the same entry outbound by `delivery_id`, and `POST /api/chat/message` targeting an entry chat records a web inbound and forwards the stripped body and media to the resolved target (general Manager, chat, todo leader or tag Manager) without running a turn on the entry chat or echoing a channel reply. The web adds a sidebar Entry row above the ordinary chat list and a leftmost sixth mobile bottom-bar entry button. Entry shortcuts (5211) add Command+E (macOS) or Alt+E (other platforms) to switch to chat mode and select the entry chat, pin the entry as the first search row with its keycap, and show the same keycap on the sidebar row.

- **Entry chat left/right bubble layout (5208)**: the live entry chat renders user messages on the right in a solid base02 bubble and received messages on the left in a translucent bubble, centers the reading column at 820px, shows timestamps above each bubble, caps rows at 78% (92% on narrow screens), uses a 65% desktop cap (85% narrow) for pure-text bubbles, and fills the media cap for messages with images, files or voice; attached images render above text, two or more images use a 2-column center-cropped square grid with an odd trailing image spanning both columns, and long todo titles truncate instead of widening the bubble. Only the live entry chat uses this layout; other chats, read-only snapshots and public shares keep the single-column timeline.

- **Route prefix chips and inline route recognition (5202, 5206)**: route tokens (`/<tag>`, `/<todo_id>`, `/<chat_id>`) render as clickable chips on both received and user messages, with a separate open badge (navigating to the corresponding chat) and copy button; inline route prefixes on user messages are recognized, and a todo prefix shows the todo's truncated title line so a wrong id is visible.

- **Todo closeout, trace entry derivation and closeout guard (5203, 5205)**: `y todo closeout <id> --note "<sentence>" -m "<one-line gateway notice>"` writes awaiting with the note, sends the explicit gateway notice with todo and chat route ids, then releases the leader claim, stopping at the first failed step; `y todo release` refuses an `active` todo without `--handoff` (HTTP 422). The stored `handle_chat` pointer is retired: a trace's entry chat is derived from its chats (awaiting opens the newest leader chat; other statuses open the newest leader or attention chat, falling back to the newest trace chat), `y todo handle`/`/api/todo/handle` remain no-op compatibility shims, and status `--chat` is accepted but ignored. A completed leader turn gets a one-shot closeout guard that leaves an otherwise idle-claimed active trace active with one non-human reminder to close out, or reminds the leader to add the explicit gateway notice when awaiting has no `notified` history entry since the turn started; child chats never trigger it.

- **Automatic skill reload on changed SKILL.md (5222)**: a launch hashes `<view>/skills/<skill>/SKILL.md` over SFTP and compares it with the hash recorded on the chat after its last successful launch; a fresh session records the hash, and a resumed session whose hash is missing or stale gets one instruction prepended to its prompt naming the skill and absolute SKILL.md path to reload the latest version, while an unreadable file skips the check and keeps the recorded hash. Works across agy, claude_code, codex, dsh and pi.

- **File preview/edit toggle shortcut (5219)**: Cmd+Shift+V on Apple platforms or Ctrl+Shift+V elsewhere toggles preview/edit in the File module for `.md`, `.csv`, `.html` and `.htm` files, forwarding a per-tab toggle nonce to the file detail and ignoring mixed modifiers, key repeat, IME composition and already-handled events.

- **Mobile history navigation for chat and file views (5215)**: mobile fullscreen keeps the chat shell header and the file path bar's back/forward history arrows visible, adds a `file.historyStep` host command, and passes per-tab back/forward availability to the file detail.

- **Right-sidebar panels scoped to the selected todo and slimmer left sidebar (5247)**: every right sidebar panel stays scoped to the host-selected todo, Chat and Link lock to its trace with no global entry row, File roots at the todo's active worktree (latest updated when several) or its workspace `assets/<todo-id>-*` directory, and Diff roots at that worktree, with a selection prompt when no todo is selected and a no-worktree notice for Diff. `GET /api/dev-worktree/list` gains a `todo_id` filter (canonicalized to the todo id), the left rail keeps the `todo`, `chat`, `file` shortcuts plus the always-present `module` manager while the Entry row moves to the left sidebar, and selection-dependent modules (`email`, `link`, `dev`, `entity`, `im`, `learning`, `mcp`, `tag`, `travel`, `vault`, `voice`) open as center detail views that carry their own list or selector. A `file.reveal` for a path outside the right root routes to the workspace-rooted left Files panel instead of retargeting the root, and a routine-filter intent restores the selected chat intent once the left Chat panel has consumed it.

- **Ctrl+P palette reference shortcuts and row ordering (5240)**: the palette parses `#<digits>` as a todo shorthand and a standalone 6-character alphanumeric string as a chat id, adds direct tag search rows (open tag and tag-chat), and shows module/tag/chat/type rows before file results when a query is present while preserving the entry pin and relative order inside each group; module and tag rows use the activity-bar icons (artifact icons with scaled stroke width), and module rows offer Module (Enter), Tag (Shift+Enter) and Chat (Cmd/Ctrl+Enter) action buttons. Tag row matching stays on exact slug matches, and 6-character chat shorthand resolves only an exact chat id.

- **Localized reference type display labels (5250)**: `GET /api/reference/types` rows now carry `label` and `label_zhs` (null for host types, the active module version's published labels for module carriers), and host reference surfaces resolve display names through host i18n or the carrier labels instead of the raw `entity_type`, so chips, tooltips, `aria-label`s and the palette type picker show localized names.

- **Owner-bound calendar events host capability (5267)**: backend contract v71 adds `calendar_events(user_id, *, tag=None, from_=None, to=None, limit=200)` for the active owner only, returning `{events, truncated}` with calendar list semantics (tag descendant expansion, `from`/`to` date filters, limit 1..500) and a whitelisted event dict that omits `user_id`; the Travel module uses it to render related schedules. Deploy host v71 before publishing Travel with `min_backend_version: 71`.

- **Module catalog translations and module-owned UI text coverage (5257, 5268, 5269, 5272)**: the host `en` / `zhs` catalogs gain the Library module keys (kind/status/field/cover/history/rating/filter and error strings, merged module catalog keys from module panels and shared UI components), and the Library status label `dropped` is renamed `shelved` ("吃灰"). The language-preference PRD records that every module panel's visible UI text is now localized through the host catalog while persisted ids, status tokens, provider names and raw error excerpts stay unchanged.

### Changed

- **Entry chat history and time-filtered entry views (5274)**: backend contract v72 adds an optional `include_entry_history` flag to the host `chat_list` capability, returning every historical entry row for `role=entry` instead of only the latest while keeping the default latest-only and ignoring it for other roles; `y chat entry` exposes `--chat-id`, `--list`, `--search` and shared `--on`/`--from`/`--to` time filters (message timestamps in view mode, merging split entry rows chronologically when filtered, entry-row `updated_at` filters in list/search). Deploy host v72 before publishing a chat module that declares `min_backend_version: 72`.

- **@y/ui design package migration and 0.7.0 controls/charts (5263, 5265, 5275)**: the host and module SDK now consume the renamed `@y/ui` package (0.5.0 → 0.6.0 → 0.7.0) instead of `@y/design`; `@y/ui` CSS artifacts (`tokens.css`, `theme.css`, `base.css`, `host.css`) move into the package and the module builds import `@y/ui/theme.css`, browser contract 51 records the CSS artifact contract, and the SDK resolves both the root and `@y/ui/charts` entries with recursive dist staging and relative-path digests. The host adopts the 0.7.0 `Select`, `Segmented`, `Tabs`, `SearchInput` and `TableScrollPane` controls and chart modules and scans the new dist JS entries for Tailwind utilities; design-language docs in the repo are removed and point to the separate `y-ui` project.

- **Todo id copy badge on detail header (5241)**: the todo detail header's `#id` is now a click-to-copy badge matching the chat id style (gray base02 chip, copy icon, hover and focus ring) that shows the copied checkmark confirmation for 1.2 seconds, and the separate header copy button is removed.

- **Todo list search sort without chat aggregation (5258)**: todo list queries sorted explicitly by `todo_id` or `sla_due_at`, and text-searches that do not order by `effective_updated`, skip the chat aggregation query (using a correlated per-row max instead of aggregating every chat row).

- **Explicit-only gateway output and awaiting inbox notes (5197)**: todo awaiting `--note` writes only to the inbox/detail view and history and never automatically sends, DMs or pushes on any status transition; every user-visible output is produced by an explicit `gateway.send` call, worker turns no longer mirror final replies or images automatically, and terminal error/timeout delivery routes to a parent session or the guarded stalled-claim path without automatic DM. `gateway.send` emits one canonical copyable prefix line `/<tag> /<todo_id> /<chat_id>` (available tokens in fixed order, plus a truncated todo title line) and strips legacy prefix forms on inbound, only the main entry chat accepts web input (other session views and the degraded fallback are read-only and fail closed until the entry role is confirmed), and Manager creation is restricted to gateway/user entry, the active default Manager, or the same identity's `--new` self restart while leaders may message existing Managers.

- **Slash routing, tag Managers and unified manager skill (5197, 5199, 5223)**: input routing uses `/<chat_id>` (6 hex), `/<todo_id>` (digits, including closed todos, routed to the trace leader chat) and `/<tag>`/`tag:<tag>` for registered tags, with combined `/<tag> /<todo_id> /<chat_id>` blocks stripped and routed by chat, then tag, then todo; `general` is an ordinary tag word (no built-in Manager route), `/tag <message>` routes to the tag identity `tag`, and the channel slash commands `/clear` and `/checkin` are dropped. `chat.manager_identity` uses the internal default sentinel `@default` (migration `migration/5223_general_default_identity.sql` rewrites old `general` Manager rows), all root Managers load the single `manager` skill (`tag-manager`/`module-manager` stay runtime aliases), and outbound prefixes include a routable root Manager `/<tag>` alongside todo/chat tokens.

- **Chat input restricted to the entry chat (5200)**: every non-entry web chat view is read-only, hiding the composer while keeping history, header and read-only tools; the empty state offers no ordinary new-chat composer except the dedicated "continue in new chat" handoff composer, and the degraded fallback applies the same fail-closed rule.

- **Registered-reference search in the Ctrl+P palette (5229)**: the palette no longer calls the removed full-directory file-search route (`GET /api/module/file/search` is gone from the file service); it searches registered reference types (`/api/reference/types` and per-type `/api/reference/search`) plus the note inventory, parses explicit type prefixes (`todo #5228`, `待办 5228`, `photo <id>`), offers type matching, debounced object results and a per-type drill-down bar, while keeping tabs, modules, entry pin and open-file results.

- **Entry chat snapshot latency (5216)**: chat detail reads bot configs on demand through a projected query that opens only the routing and gate fields (never api_key, prompts, description or effort_evidence), entry chats without a bot name skip config reads entirely, activity reads are column-projected, and snapshot cache hits validate row version concurrently with the fresh detail config and activity reads, discarding prefetched values on a miss. Origin gzip precompression was later reverted.

- **dsh tmux caller context and terminal `from_role` (5198)**: the dsh tmux shim injects a whitelist of caller context variables (`Y_CHAT_ID`, `Y_TRACE_ID`, `Y_ROLE`, `Y_FROM_CHAT`, `Y_AGENT_HOME`, `Y_AGENT_WORKSPACE`, `Y_AGENT_LANGUAGE`, `Y_AGENT_TIMEZONE`, `Y_USER_ID`) into `new-session` panes as `-e KEY=VALUE`, and CLI dispatch resolves `from_chat_id` first so an explicit or environment chat id suppresses the terminal `manager` default.

- **Control-plane file relay and per-user file routing (5115, 5124)**: CloudFront `/api/module/file/*` now goes to the control plane and nginx proxies `^~ /api/module/file/` to `y-agent-file-relay` on `127.0.0.1:8090` (independent of the blue/green API slots); the relay verifies the caller credential (bearer/query JWT, HMAC photo token or signed photo request, HMAC upload token), checks user admission, binds the request to the user's default `vm_config` node and EC2 instance, performs database-backed note rename/delete guards and upload-job lease/state transitions on the control plane, and streams to that node's file service with a short-lived signed internal request context (method, path, user, instance, verified photo/upload payload) instead of a database lookup on the node. Tenant nodes therefore need no database credentials, tenant master key or RDS path; developer default nodes keep the direct-DB file-service mode. File requests still stop at a hibernating node with 502/503/504 handled by client wake retries, and missing credentials, unadmitted users or stopped/unreachable nodes return 401/403/503. The earlier CloudFront KVS `file-origin-router` path and `FileServiceOrigin` origins remain only as rollback components.

- **Photo and upload storage on user nodes (5103)**: photo originals and pins live on the owner's default node in `Y_AGENT_PHOTO_STORE_DIR` (`$Y_AGENT_HOME/assets/photo-store`) behind signed `/api/module/file/photo/*` routes with host-side node wake; uploads no longer use an S3 staging bucket or SQS upload queue and place bytes through the signed multipart placement route when targeting the user's default node (verifying the token instance plus the control-plane binding against `Y_AGENT_FILE_SERVICE_INSTANCE_ID`), or through the control-plane `POST /api/upload/content` temporary spool and SSH/SFTP placement for other nodes. File-service database calls run through `asyncio.to_thread`, and the installed sleep hook restarts the service after EC2 hibernate/resume.

- **Web static site on control-plane nginx and local deploys (5103, 5112)**: the public static site is served from `/opt/y-agent/web/` by the control-plane nginx through the CloudFront default behavior, with immutable release directories, an atomic `current` symlink, append-only `assets/` caching (`max-age=31536000, immutable`) and `REVISION`/`REVISION_PREVIOUS`/`PREVIOUS` records. `scripts/deploy-web.sh` replaces the GitHub Actions workflow, builds `web/dist` locally (or restores a whole-bundle cache keyed by tree SHAs, web env digests, effective `VITE_*` values and Node version), streams and verifies the asset manifest, waits for reloaded nginx workers before its self-check, and restores the previous release and config on failure; the Web build upgrades to Vite 8 with the Rolldown bundler.

- **Zero-downtime control-plane deploys, two API slots and monitor continuity (5101, 5105)**: nginx listens on 8080 and proxies to fixed blue/green slots (`127.0.0.1:8081`/`8082`) selected by an atomic upstream include, with two API workers per slot; deploys verify the target slot before stopping its old counterpart, the job-only SQS worker long-polls with 120-second visibility and 30-second renewal, drains on SIGTERM and returns unfinished messages, and the detached monitor starts in standby with warmed imports and a readiness marker before taking over with the same lease owner. A redelivered queue message drops a duplicate reservation when a process record exists, defers a fresh claim, or reclaims a stale pre-launch claim older than 90 seconds when no process was registered (`run_claimed_at`), and the deployment scripts handle `set -u` timeouts and read bootstrap policy values from the control-plane env.

- **Chat snapshot embed, reference skip and messages cache (5116)**: backend contract v67 embeds a `detail` object with the same shape as `GET /api/chat/detail` in `GET /api/chat/messages/snapshot`, adds `include_references=false` to skip synchronous reference extraction (returning `references: {}`), and caches serialized snapshot message bytes per process (64 MiB total, 4 MiB per entry, validated by `updated_at`/`updated_at_unix`/`xmin`); detail, the resume gate and reference existence stay fresh on every request. `migration/5116_chat_request_usage_session_idx.sql` adds a composite index for the legacy stored-row fallback. Deploy host v67 before publishing the chat module declaring `min_backend_version: 67`.

- **Provider route failover on terminal upstream faults (5108)**: a terminal turn error matching a retryable upstream fault now fails over automatic routes (hashed assignment, quota pin or an earlier failover pin; an explicit creation-time `--provider` pin never fails over) to the next eligible route for the turn's backend, ordered by provider name, skipping already-tried and subscription-quota-excluded providers; a turn with usable output relaunches with an internal continuation prompt when a recoverable same-backend session id exists, while a turn without usable output replays its unanswered input. Each eligible route is tried at most once per turn and the chosen provider is written as an automatic pin on `chat.provider_route` (`provider_route_explicit` marks creation pins; legacy rows read as automatic).

- **Usage metric definitions and request timing (5102)**: Over-time and Live share five metrics (Tokens | Cost | Requests | Speed | Price); ledger Speed is timed output tokens divided by summed model-request wall time, with dsh recording the model phase from `step_start` to the first committed assistant event and full step wall clock only for provider attribution, pi recording one row per assistant response with its `durationMs`, Claude Code timing the API-request gap and inline calls timing their own span; agy and codex have no request-level event and their turn-level rows stay out of the Speed denominator. OpenRouter keeps its labeled `provider_aggregate` p50 generation-only basis, cache hit is `cache_read / (input + cache_read + cache_write)`, paid price is paid tokens divided by paid cost (paid rows only), inline ledger input stores cache-exclusive prompt tokens, and mixed-basis speed aggregates are marked as estimates.

- **dsh Fireworks session affinity (5131)**: every dsh launch receives a host-owned `dsh-session-affinity` plugin that injects the chat id as `x-session-affinity` on requests to `api.fireworks.ai` before the response is awaited, leaving other hosts and headers untouched and substituting any bundle-declared plugin with the same id; a launch with no chat id passes through unchanged.

- **API event-loop offloading, read coalescing and latency/usage sync speedups (5096, 5113, 5099)**: synchronous database and file work in hot endpoints moves to `asyncio.to_thread` (including share, trace, chat, note, link and module routes), concurrent identical async reads coalesce in-process, and chat snapshot/detail runs bot-config resolution once from a prefetched list; API latency capture writes through a bounded background queue with execution on the file service recorded too, API latency hot aggregates cache for 30 seconds with single-flight loading and read pipeline markers in one query, and a full web-panel usage sync with `if_stale_seconds=300` returns a compatible skipped envelope without rewriting `last_synced_at`. `migration/5113_api_latency_event_autovacuum.sql` lowers `api_latency_event` insert autovacuum thresholds for index-only scans.

- **Usage tables simplified and activity rollups consolidated (5146)**: usage storage now splits into three tables with one job each: `model_request_usage` as the only per-request ledger, `model_usage_window` as the worker-maintained hour/day cache, and `chat_model_activity` as the chat/session summary for the token window, context summary, trace usage and resume-gate fallback. Ledger and window naming becomes `provider` (routing provider), `upstream_provider` (observed upstream) and `model_vendor`; the ledger adds nullable `session_id` and `effort` with unique key `(user_id, request_id)`. `chat_model_activity` request aggregates are recomputed idempotently from the ledger on transcript upload and closeout; the retired message-derived model-activity panel (`/api/usage/model-activity`), Live Sessions/Turns/Avg requests columns and activity backfill are removed. `y todo usage` reports activity-based chat/session summaries plus per-model ledger aggregation, `y usage flat-rate list` reads `cache_create_tokens` from the window DTO, and the Provider list documents each subscription's monthly usage and price.

- **OpenRouter price repricing for the 2026-12-05 spike (5141)**: `model_pricing.provider_prices.openrouter` prices `deepseek-v4.1-flash-1017` and `deepseek-v4.1-flash-1214` at the DeepSeek official high-peak standard rate instead of the OpenRouter catalog list price; the one-time historical reprice recomputed 17,729 `estimated` 1017 ledger rows and updated the 92 affected `openrouter` window rows by the same-bucket ledger delta.

- **Vulnerable Python and web dependency upgrades (5185)**: requirements raise `PyJWT` to `>=2.13.0`, `requests` to `>=2.33.0`, `python-multipart` to `>=0.0.26`, `python-dotenv` to `>=1.2.2` and `Pillow` to `12.3.0`, while the web bundle upgrades `dompurify`, `mermaid`, `react-router` and `vitest` and adds `katex` / `postcss-selector-parser` overrides.

### Fixed

- **Telegram photo album merging (5210)**: a private-chat photo album is merged by `media_group_id` within a 1.0s quiet window across API workers through a shared flock-guarded spool; each webhook update is acknowledged immediately and a single background finalizer records one inbound entry and routes once, joining non-empty captions in message order, emitting one placeholder for a captionless album and downloading every photo into one images list, while late updates after the quiet window stay separate messages.

- **Mobile chat pinned to bottom after late layout reflow (5214)**: the chat turn list uses layout-effect re-pinning, re-observes the inner content node across scope switches, and runs a bounded settle window after mount or switch so late font and layout reflow keep the viewport at the latest message bottom without pulling back after a manual scroll-up.

- **Mobile content drawer layering and search panel padding (ec4acae7, 97b2dc00)**: the mobile content drawer stays above the bottom bar, and the global search panel gets mobile padding.

- **Session fault notice continue hint (5203)**: idle and session-end fault notices append a localized hint naming `/<todo_id> <message>` as the entry-chat way to continue.

- **Control-plane memory safeguards and payload size limits (5232)**: the control plane is resized to t3.large with a 2 GB swapfile, sysctl tuning, CloudWatch agent metrics/alarms, a 10-second PSI/top-RSS host-metrics timer, and per-unit cgroup memory limits with `OOMPolicy=continue`; Codex export import is bounded to 20 MB compressed / 100 MB decompressed, module bundle uploads to 20 MB read with a limited buffer, and image normalization rejects edges over 10,000 px or 25 MP; bootstrap resizes an existing instance in place, and the monitor auto-activates the slot recorded in `/opt/y-agent/ACTIVE_SLOT` on startup or while in standby.

- **Upload placement lease idempotency (4fc0b05c)**: `begin_upload` re-attaches an already `transferring` row with its existing lease instead of returning 409, and `finish_placement` preserves an existing terminal `saved`/`failed` outcome instead of overwriting it with a later `did_not_finish`.

- **Strict shared time-range grammar and validation (5128)**: `parse_time_range` now accepts only the closed date/week/quarter/fiscal/relative grammar (adding the `last month` alias), raises on unknown tokens, invalid calendar dates and inverted ranges, and usage API endpoints return 422 for invalid ranges while the CLI reports a click error; `GET /api/usage/range` is removed.

- **Chat image sizing, scroll stability and entity chip verification (5109)**: chat attachment, Markdown and inline thumbnail images render in a fixed 16rem-tall box whose width follows the image's natural aspect ratio (capped by container width with `object-contain`), and loading placeholders use the same height so loading never shifts vertical layout; chat images pre-decode before display, the turn list keeps bottom-stick only while the user has not scrolled up and no longer re-sticks on late content growth, and entity reference chips render the final inert geometry while verification is pending so completion never reflows the message.

- **Idle-stop probe closes cached SSH connections (5100)**: the SSH pool expires idle connections after 120 seconds and the idle-stop probe closes a node's pooled connections before probing, so a cached session no longer keeps the node busy during hibernation.

- **Control-plane bootstrap policy reads and S3 bucket-audit permissions (5098, 5114)**: `scripts/control-plane-bootstrap.sh` reads existing policy values from `/etc/y-agent/control-plane.env` instead of the local shell environment, and the bucket policy allows `GetBucketPublicAccessBlock`, `GetBucketVersioning` and `GetEncryptionConfiguration` for `voice_store` bucket-audit reads.

- **Desktop pane state and file search close button (5074)**: switching the centre between files and chat only closes mobile drawers and never collapses desktop panes or enters full view by itself; the file search open-tab close button moves to the row start and is enlarged.

- **Flat subscription start date for monthly usage (5162)**: a `flat_subscriptions.<source>` entry accepts an optional `started_at` (`YYYY-MM-DD`, deployment-timezone inclusive), so monthly usage folds only day windows on or after that date while older window rows stay untouched; `y usage flat-rate list` records include `started_at`, and host v69 adds `flat_subscription_starts` so the Provider page prorates MTD subscription cost by active days and filters speed rows by the same date.

- **Chat scroll re-pins to bottom on inner growth (5150)**: a conversation that finishes loading stays pinned at the latest message bottom, re-pins while pinned when inner content grows asynchronously, and is not pulled back after a manual scroll-up.

- **Pinned file tabs stay pinned when reopened (5148)**: reopening an already-open pinned file tab only activates it and no longer enters the preview slot or evicts the current preview.

- **Long-running jobs survive dsh turns via the data-plane tmux socket (5152, 5166)**: dsh bash calls run in a transient user systemd scope that is terminated when the turn ends, so long-running jobs now use the dedicated `y-agent-work` socket (`tmux -L y-agent-work`) with `<purpose>-<todo_id>` session names, `remain-on-exit`, an `EXIT=$?` marker and the completion callback, while harness `cc-*` sessions stay on `y-agent`; a dsh launch stages a `tmux` shim at `/tmp/cc-<chat_id>.dsh-bin/tmux` that routes bare `tmux` to `y-agent-work`, bootstraps the `y-agent-tmux-data` transient user unit, refuses `kill-server` for `y-agent` and passes other explicit sockets through. The runtime probe and cleanup paths enumerate `y-agent`, `y-agent-work` and `default`; active todo reads (list, detail and trace chats) also perform a read-through probe so a short-lived tmux job shows while it runs, and any non-dead job session takes display precedence ahead of a running chat in the todo UI and `y todo get`.

- **HTML preview iframe host shortcut interception (5187)**: the HTML preview keyboard bridge forwards the workspace state to its sandboxed iframe, so host shortcuts such as Ctrl+1-9 are intercepted only when the host actually consumes them.

- **Mobile drawer closes on active bottom bar tap (5171)**: on mobile, tapping the already-active files or chat mode in the bottom bar also closes any open content drawer; desktop clicking of the active mode keeps the layout as is.

- **Image lightbox loading state and control layering (5172)**: lightbox loading now derives from the image `src` rather than a boolean, so cached or prefetched images no longer stick on the spinner, and the close/previous/next controls stack above the media layer.

- **HTML viewer scrollbars match the design language (5e773d74)**: the sandboxed HTML preview document receives injected design-language scrollbar styles and follows the host solarized light/dark polarity through the theme bridge.

### Removed

- **Full-directory file search endpoint removed (5229)**: the host file service no longer exposes `GET /api/module/file/search`; the Ctrl+P palette now searches registered references instead.

- **Channel slash commands `/clear`, `/new` and `/checkin` removed (5223)**: Telegram and WeChat no longer intercept `/clear`, `/new` or `/checkin`; those words resolve as ordinary tag candidates or message text, the `/checkin` module inbound dispatch is deleted, and read-only conversation replies no longer suggest `/clear`.

- **Lambda control plane remnants, S3 web/staging buckets and GitHub Actions retired (5098, 5103, 5110)**: the Lambda functions, layers, 21 EventBridge schedules, SQS event-source mappings, Function URL and Lambda-only `template.yaml` parameters are removed (`scripts/control-plane-cutover.sh` is gone and production stack updates run through `scripts/deploy.sh`), the upload staging, photo and `WebBucket` S3 buckets plus the upload SQS queue are dropped (uploads and photos now live on user nodes and the Web site on control-plane nginx), and the GitHub Actions deploy backend, deploy-web, lint and publish workflows are removed with lint moved to local pre-commit checks (`scripts/lint.sh`, `.githooks/pre-commit`).

- **OpenRouter Analytics legacy paths retired (5138)**: account-level Analytics reads (`OPENROUTER_MANAGEMENT_KEY`, `model_usage_analytics`, `y usage provider --analytics` reconciliation), `y todo usage` OpenRouter provider cost overlays and the pre-5126 account-wide window path are removed; OpenRouter usage is ledger-rollup only, the 2026-12-27 23:02 Asia/Shanghai cutover is documented with no Provider-page UI annotation, and `y usage provider` reads only the request ledger's observed upstream dimension.

- **Automatic retention maintenance removed (5145)**: the `retention_maintenance` worker step, retention repository/service and its scheduler entry are removed (the control-plane scheduler now runs 20 worker/admin actions), and the request ledger is retained permanently with no automatic expiry (5144).

## [0.5.40] - 2026-12-27

### Added

- **Persistent EC2 control plane and fast systemd deploys (5093)**: the API, SQS worker and scheduler now run on an always-on control-plane EC2 (t3.medium, 4 GB, AL2023, private subnet), while the default execution node keeps the workspace, hibernation and `/api/module/file/*`. CloudFront routes `/api/*` and `/api/mcp/*` to a private VPC origin on the control plane (port 8080 reachable only from CloudFront's origin-facing prefix list; SSH only from the default node), with a matching `FileServiceOrigin` for the file service. `scripts/control-plane-bootstrap.sh` idempotently creates or reuses the IAM role/profile, security group and instance and writes the local `.env` keys; `scripts/control-plane-cutover.sh` writes `/etc/y-agent/control-plane.env`, disables Lambda triggers before starting the control plane, and restores them on failure; `scripts/deploy-control-plane.sh` rsyncs source over a multiplexed SSH connection with `uv sync --locked` only when dependencies change and 0.1-second `/api/health` polling, keeping the previous snapshot for `--rollback` and supporting `--initial-install`. The in-process scheduler mirrors the 20 existing worker/admin EventBridge schedules with overlap protection (excluding `warm_api`, replaced by the local health check), the worker long-polls both SQS queues with visibility renewal and a stable monitor lease owner, and the API runs four uvicorn workers. SAM now owns only the CloudFront VPC origins and behavior switch; `deploy.yml` runs SAM/CloudFormation only on manual `deploy_infra` dispatch, which passes the required `CONTROL_PLANE_INSTANCE_ID` and `CONTROL_PLANE_ORIGIN_DOMAIN` repository variables. The control plane is a single instance with no HA, ALB or autoscaling, and Lambda remains the rollback path during the observation window.

- **Mobile sidebar remembers last module panel (5077)**: on mobile the menu launchers open the left drawer directly on the remembered module panel (persisted locally, defaulting to the todo panel) instead of the module list, clicking the launcher again closes it, and the left drawer gains a Back to modules control; a missing, disabled or detail-only remembered panel falls back to the module list after the catalog loads.

- **EC2 file service and direct CloudFront file path (5087)**: `api/src/api/file_service` serves the `/api/module/file/*` routes on the default node behind a CloudFront VPC origin (17 file routes plus `/health`, `X-File-Service-Timing` stage headers, bounded read/search/git-history work and preserved `touch` mtime), with `scripts/file_service_install.sh` and a systemd unit. `POST /api/vm/wake` starts only the caller's default node and returns `status` plus `retry_after`; `authFetch` retries file-service 502/503/504 responses within a 120-second cap, coalescing wake calls and never retrying a non-idempotent 504. Idle-stop no longer runs a file-mirror catch-up before hibernation.

- **Composer image uploads resolved into Message.images (5086)**: `POST /api/chat/attachments/authorize` now carries `kind` (`file` or `image`): images accept only `.jpg`, `.jpeg`, `.png`, `.gif` and `.webp` up to 10,485,760 bytes and stage under `<Y_AGENT_IMAGE_DIR>/chat/<batch_id>`, while other files stay at 200,000,000 bytes under `<Y_AGENT_ATTACHMENTS_DIR>/chat/<batch_id>`; images and files share the ten-upload-per-message limit. The create and message endpoints accept `image_upload_ids` and resolve each owner-scoped saved upload into `Message.images` (so the model receives image blocks) alongside `attachment_upload_ids` into `Message.files`, rejecting rows whose path leaves its chat upload root or carries a disallowed image suffix; the legacy inline `image_uploads` field stays for older clients.

- **Tag hierarchy and family tag reads (5048)**: `tag_vocabulary.parent_id` adds a single-parent tag hierarchy (`migration/5048_tag_vocabulary_parent.sql`, additive). `tag_list_vocabulary` rows add `parent` while `count` stays the direct usage count; owner-bound `tag_set_vocabulary_parent(tag, parent=None)` (backend contract v64) sets or clears a parent and refuses unknown tags, cross-owner parents, self-parenting and cycles. Exact tag reads (`tag_get`, `tag_ids_for_exact_tag`, carrier `--tag` filters and chat/email tag filters) expand to all descendants and de-duplicate a carrier tagged with both parent and child, while legacy `--prefix` stays unchanged. Deleting a vocabulary tag is refused while child tags remain, and tag rename/merge migrates children and parents (blocking parent conflicts and cycles). Deploy host v64 before publishing the tag module that declares `min_backend_version: 64`.

- **English vocabulary spaced review and cached definitions (5036)**: the English Unknown queue becomes an Anki-style spaced review on the seven-step ladder `[10m, 1d, 3d, 7d, 14d, 30d, 60d]`; `GET /api/english/vocab/review` lists due Unknown cards (never-scheduled first, then due time, frequency rank and insertion order), `POST /api/english/vocab/review/grade` records `again` / `good` / `easy` / `known`, and `/stats` reports unknown count, due count and next due time. `POST /api/english/vocab/review/definition` returns cached English and Simplified Chinese definitions and lazily generates and stores them through the owner's `inline` bot when missing (500-character limit per language; a missing bot, model failure or malformed reply writes nothing and returns 502). CLI gains `y english vocab due`, `grade` and `definition`; list and stats follow the review model. Apply `migration/5036_english_word_review.sql` and `migration/5036_english_word_definition.sql` before deploying host v61/v62.

- **Tag detail hydration fields (5068)**: `tag_get` batch-hydrates each carrier type with its native list-row fields (backend contract v65): todo gains `status`, `priority`, `due_date`, `pinned`, `updated_at`; note gains `updated_at`; entity gains `type`; chat gains role, skill, bot name, trace, routine, backend, execution target, origin, status, attention and timestamps; calendar_event, reminder, routine, link and email gain their sidebar fields (email `snippet` capped at 200 plain-text characters); missing rows stay bare `{"id"}`. Deploy host v65 before publishing the tag module that declares `min_backend_version: 65`.

- **Chat inline image attachments (5057)**: chat messages render supported local image files (`.jpg`, `.jpeg`, `.png`, `.gif`, `.webp`) under the workspace home or relative `assets/` root as inline clickable thumbnails in user messages and assistant Markdown links, inline code, local links and local images; the thumbnail shares the attachment visibility gate, authenticated fetch, pending export marker and lightbox, falls back to the original chip/link/image on failure or missing capability, and public or read-only views fetch nothing. Local chat image bytes, including Markdown inline images, load from the same owner-authenticated `GET /api/module/file/raw` route through the direct CloudFront-to-EC2 file service and share the `authFetch` wake retry on 502/503/504 (todo 5087); there is no S3/CDN signed URL path and no image mirroring. Long user-message clamp measurement excludes inline images and expanding or collapsing remounts them so the visibility observer re-admits the placeholder.

- **Mermaid flowcharts in Markdown previews (5070)**: a shared `MarkdownMermaidBlock` leaf (browser contract v50) renders fenced `mermaid` `flowchart` / `graph` blocks in `MarkdownPreview` and module Markdown viewers using the lazy `mermaid` bundle, Solarized theme tokens and DOMPurify sanitization; only flowchart/graph fences render, other diagram types and parse or render failures keep the code-block fallback, and chat-inline mermaid fences remain ordinary code blocks. Deploy host before publishing a file module declaring `min_host_version: 50`.

- **Always-on mobile fullscreen with bottom control bar (5074)**: below 768px while signed in, the mobile layout is always fullscreen: it hides the mobile navigation row, centre mode switcher and the file tab strip or chat shell header while keeping the file path bar and content, with no non-fullscreen state, enter/exit controls or persisted fullscreen state. A fixed bottom bar (a layout child so content reserves its height; it stays above open mobile drawers, which stop above it) carries menu, files, chat, search and chat list buttons in that order with a shared dim base03 surface, base02 border and base01 icon and no active highlight; files and chat switch mode directly, search results stay in the fullscreen layout, and the file search dialog's open-tab rows gain a dim close button that closes without selecting the row.

- **Email structured filters (5027)**: `GET /api/email/list` and `GET /api/email/threads` accept `from_addr`, `to_addr`, `subject` and `words` substring filters (`words` matches subject, from address or content).

- **Handoff source link and `y chat get` timestamps (5026)**: a fresh root `manager` or `leader` chat created with `--new` from the same role's `from_chat` inserts `[会话 <from_chat>](chat://<from_chat>)` on its own line after the trace prefix and before the body; a general-Manager-to-tag-Manager handoff starts with the same source link unless it already contains it. `y chat get` renders each message as `role [YYYY-MM-DD HH:MM]: <content>` in local time when a timestamp exists (`--full` and shared-todo views too), and the shared trace message projection carries `timestamp`.

- **Codex Desktop chat import and todo linking (4988)**: `scripts/codex_desktop_export.py` exports Codex Desktop threads as gzip JSON (thread metadata plus ordered items, reasoning and injected environment context dropped, every text message and tool call/result preserved), and `y chat import-codex --file <export> [--todo <id>] [--title] [--require-todo] [--dry-run]` converts one export into a read-only archive chat (`origin=codex_desktop`, backend `codex`, execution target `mac`) and links it to a todo by explicit `--todo`, else workspace task cwd (`/Users/roy/luohy15/assets/<id>-<slug>`, nested reports `cwd_ancestor`), else an `assets|Downloads/<id>-<slug>` path in user prompts; a link lives in the new `chat_todo_link` table instead of `chat.trace_id`, so dispatch, share, watchdog and phase-worker queries stay unaffected. `POST /api/chat/import-codex` reads an export from S3 under `tmp/mac-codex-sync/threads/<thread_id>/`, imports or updates it idempotently (deleting the S3 object afterwards) and requires a matched todo; `GET /api/trace/chats` and backend contract v58 `chat_list(include_linked=true)` include linked archive chats with `origin` and `read_only`, and chat detail rejects writes to imported archives. Apply `migration/4988_codex_chat_import.sql` when deploying (adds `chat.origin` and `chat_todo_link`). Backend contract v58 requires host v58 before publishing the chat module.

- **Screen assistant ask, step and reply endpoints (4997, 5003)**: owner-authenticated `POST /api/assistant/ask` answers one read-only question about one screenshot, `POST /api/assistant/step` returns one validated action decision (`act`, `confirm`, `needs_user`, `done`, `blocked`, `failed`) for a client-driven observe/act/verify loop, validating normalized coordinates, allowed action kinds (`move_pointer`, `click`, `type_text`, `press_key`, `scroll`), key and modifier aliases, history and step bounds (at most 8 steps), and `POST /api/assistant/reply` classifies the user's natural-language answer to a paused confirm/handoff prompt as `approve` / `deny` / `scope_change` / `handoff_done` / `ambiguous` with a `reason_code`; `needs_user` carries one handoff reason code (`login_or_captcha`, `credential_entry`, `system_dialog`, `user_judgment`, `other`) and the model is the sole judge of confirmation through context-driven rules with a synced confirm reason enum (historic `browser_address_bar` / `browser_text_input` codes still accepted). `/step` accepts an optional bounded `session_context` as non-authorizing reference history (8000 bytes) and logs invalid decision reasons through a closed enum; the step policy stops immediately when the goal is already met or the goal is meta/complete/stop, step generation uses an 8192-token output budget, a `length` finish reports `output_truncated` with a bounded 500-character `invalid_output_excerpt`, and logs record content-free response metadata (finish reason, content type/chars, output tokens); images are bounded (1.5 MB decoded, 1280×1280, PNG/JPEG) and sent at low detail to the user's `inline` bot with a 25-second timeout and disconnect cancellation. Nothing is persisted except a content-free request-ledger usage row with `assistant` / `assistant-step` / `assistant-reply` request ids, and client-visible errors are sanitized.

- **Chat entity references, reference APIs and composer picker (5011, 5028)**: the chat composer gains an always-visible two-row structure with an Add menu offering files and an internal-reference picker (level one lists the ten host taggable types plus enabled module `tag_carriers`, level two searches up to six candidates with total count and keyboard navigation); host reference endpoints `GET /api/reference/types`, `/search`, `/exists` and `/note-path` back the picker and existence checks, with module carrier search delegated to `POST /tag-carriers/<type>/search` and any module failure degrading to an empty result (backend contract v60; deploy host v60 before publishing carrier modules and the chat module). Sent references are Markdown links `[label](<entity_type>://<id>)` appended to the message body; the renderer recognizes them plus typed inline code and prose (`todo #5011`, `待办 #5011`, `chat <id>`, `note <path>`) in assistant, user and history messages as entity chips (final label-less style under Changed), and inline-code or prose note paths in `content_key` or workspace absolute form, including file-shaped `assets/` paths, also resolve to note references and open through note navigation with a basename chip label; paths that are not a live note or existing file under a note root or assets root keep their plain rendering, and public shares or read-only views render inert chips without verification requests. Browser contract v47 exports `remarkEntityReferences`, entity href parsing and `onOpenEntity` / `verifyEntity` capabilities on the chat presenter and turn list, while the voice controls' labels and errors move to the host i18n catalog.

- **Desktop search entry and module row actions (5006, 5012)**: the desktop header search button is always visible (not only on pointer-coarse devices), and `Cmd/Ctrl+Enter` on a focused or selected open-tab module row in the search dialog opens that module's Chat with the shortcut shown in the button title; module rows carry translated Full view / Chat actions in both catalogs.

- **Pi backend routing, effort, usage and dsh alignment (4961)**: `pi` now accepts provider routes (the route entry's key is sent as `Y_PI_API_KEY`, and route backends include `pi`), supports bot-declared reasoning effort up to `max` via `--thinking` with adaptive-thinking metadata, and emits `maxTokens` plus `contextWindow` resolved through the owner's model aliases. Every pi launch injects the composed agents view (`AGENTS.md` appended to the system prompt, native skills from the view, kernel version prefix) and the fixed tool allowlist `read,bash,edit,write,grep,find`, while pi turns record observed request usage, model and wall-clock duration (when output tokens are positive) and fill the chat context window.

- **Persistent tag Manager identities and handoff (4959, 4967, 5051, 5079)**: root Manager chats now carry a write-once `chat.manager_identity` (`general` or a registered tag name; module names equal their tag), with at most one active manager per identity and same-identity release on creation. Any non-general vocabulary tag can be a tag Manager; validation checks only the vocabulary (no module-table requirement or `y-agent-*` prefix), `general` is reserved, and a missing tag fails ensure/identity requests with 400 without creating a vocabulary entry. Tag Managers use the `tag-manager` skill (old `module-manager` rows alias at runtime until the one-shot backfill), carry their bare tag as a `chat` entity_tag, receive `Y_MANAGER_IDENTITY` / `Y_MANAGER_TAG`, and stay web-only; general Manager lookup, singleton release, IM delivery and routines bind only to `general`. `POST /api/chat/manager/ensure` accepts `{tag}` or `{identity}` (mutually exclusive aliases) and returns or creates an identity's idle session; `y chat --role manager --tag <tag> -m ...` (`--identity` is the accepted alias; without `--new`) performs a one-way handoff from the caller's Manager chat (a web or IM general Manager, or a parent tag Manager only to its direct child tag in the tag vocabulary hierarchy; routine sources rejected) that delivers the summary to the tag Manager without creating a trace or switching the user's page, while `--new` creates a root Manager of that tag and releases only that identity's prior active session. `y chat list` accepts `identity`, tag filters match the trace todo or the chat's own bare tag, and backend contract v63 exposes `manager_identity` / `manager_tag` (both return the bare tag for non-general rows, `manager_tag` empty for general and non-root). Tag rename/merge moves bound `chat.manager_identity` rows to the target in the same transaction including historical rows, keeping the target active and archiving the source on conflict; tag vocabulary deletion is rejected while any chat is still bound. Apply `migration/4959_manager_identity.sql` before deploying; `migration/5051_tag_manager_skill.sql` is a data backfill that rewrites existing `module-manager` skill rows and needs explicit user approval after host v63 is deployed.

- **Web module header and module Manager chat (4959, 4966, 4968, 5030, 5039)**: every sidebar module panel and module page header shares one header row with full-view, Chat and refresh controls; the Context buttons and participant-context entry points are removed (5030), and module tabs close without a confirmation prompt after that guard was reverted (5039). Browser contract v48 adds the `module.openManagerChat` host command (`{ slug }`, extended in v49 to `{ slug }` or `{ tag }`) that ensures and opens a module/tag Manager chat, and the Dev module's Chinese label is `研发`.

- **dsh backend version pinning (4974)**: a new chat can pin a dsh version with `y chat --new --backend dsh --backend-version <version>` (API `backend_version`), stored write-once on the chat and resolved on the node to `<DSH_VERSIONS_DIR or /Users/roy/luohy15/agent/dsh-versions>/<version>/node_modules/.bin/dsh`; the launch probes `--version` and requires an exact match before starting, existing chats reject a supplied version, and `backend_version` / `backend_version_launched` are exposed on chat detail and backend contract v57. Apply `migration/4974_chat_backend_version.sql` before deploying.

- **`y skills list` inventory (4973)**: new read-only command lists skills and commands from the kernel and user zones (`--source` / `--user` narrow to one zone) with zone, kind, name, lenient front-matter description and optional `--json` `{entries: [...]}` output.

- **AI Ping provider route and usage source (4929)**: a bot pointing at `aiping.cn` resolves the `aiping` provider route (protocol mounts `/api/v1/anthropic` on `claude_code`, `dsh` and `pi`, `/api/v1` on `codex` and `openai`), records usage under its own ledger-rolled-up `aiping` source, and accepts `y usage sync --source aiping`; its dsh launch disables the same two DeepSeek request-extension plugins as OpenCode, and its Claude Code launch joins the prefix-stable branch (attribution off, per-chat `x-session-affinity`, empty `ANTHROPIC_API_KEY`, every model slot pinned to the route model). AI Ping's colon routing suffix (`model:latency:provider=...`) is stripped from recorded model ids and the bare `deepseek-v4.1-flash-1214` slug aliases to the OpenRouter catalog id, so route, provider and transcript spellings roll up to one model. The API deployment now passes `AIPING_API_KEY` (`AipingApiKey` parameter).

- **Follow-up check-in host support (4610)**: backend contract v55 adds owner-bound `gateway_send` (forces `message_type="checkin"` on the delivery ledger) and `gateway_delivery_status` (reads one owner-scoped delivery row by id); deploy host v55 before publishing a checkin module that declares `min_backend_version: 55`. Telegram webhook and WeChat inbound recognize the `/checkin ...` command before chat routing, bind the authenticated owner and call the published `checkin` module's `POST /inbound` route in-process, delivering the module's receipt on the same channel with an availability notice when the module is inactive, the caller is not the maintainer or the call fails; no chat or LLM turn is involved. The admin Lambda gains a `tick_checkins` action triggered every minute, which calls the module's `POST /api/module/checkin/tick` route with a maintainer JWT and logs failures without surfacing a scheduler error.

- **CodeEditor `insertRequest` on the browser contract (4930)**: browser contract v46 adds `insertRequest` to `CodeEditor`, which replaces the current selection with `text` (or inserts at the cursor when the selection is empty), places the cursor after the text, focuses and scrolls it into view; each new `id` applies once, including when the lazy editor mounts after the request was set. Deploy host v46 before publishing a module that uses it.

- **Daily RSS digest (4927)**: a scheduled 08:30 Asia/Shanghai worker step turns each day's RSS links into a Chinese Markdown digest over the `[D-1 08:00, D 08:00)` ingest window: same-day matching titles merge into one item, entries whose local original publish date is earlier than D-1 are skipped as backfill, each entry is summarized by the user's `inline` bot (concurrency 5, untrusted article data only) with a Chinese title, conclusion-first summary, fixed category, controlled tags and importance, and a deterministic page assembles top-3 highlights, the six category sections and `其他快讯` with a reading time and each entry's local original publish date (`原文 MM-DD`). Digests are stored in the tenant-wrapped link S3 prefix under `_digest/daily/<user_id>/` (the user id stays in the key even with tenant encryption off, so users sharing a plaintext prefix cannot read or overwrite each other's digests) with no new table or migration; `GET /api/link/digest` returns the latest or `?date=` digest, `GET /api/link/digest/days` lists available dates, `POST /api/link/digest/generate` queues manual generation, and `y link digest list|get|generate [--date] [--notify] [--wait]` drives them from the CLI. Only the scheduled run pushes one `link_digest` gateway notice (date, `MM-DD 08:00–MM-DD 08:00` coverage window, count), and only when at least one entry was digested; invalid output or a failed entry degrades to the original title instead of dropping the item.

- **Time-window model aliases at write time (4926)**: a `model_pricing.aliases` entry may now be a non-overlapping list of `{from, to?, model}` windows (inclusive start, exclusive end, open upper bound allowed; date-only bounds mean deployment-timezone midnight and ISO datetimes must carry a timezone). Malformed or overlapping windows are refused on write and ignored with a warning on read. Window aliases resolve from the write's request time (ledger occurrence, usage-window bucket, chat request, message timestamp) before static aliases and built-in tables, and a write without a time never matches a window; a configured `deepseek-flash` alias can therefore switch from `deepseek-v4.1-flash-1017` to `deepseek-v4.1-flash-1214` at a cutoff with both versioned ids priced at the documented official rate.

- **Owner-bound flat subscription fees host capability (4906)**: backend contract v53 adds `flat_subscription_fees`, returning the request owner's validated `model_pricing.flat_subscriptions` source to monthly-fee (USD) mapping with bad configuration ignored and non-finite or negative fees dropped. Deploy host v53 before publishing a Bot module that declares `min_backend_version: 53`.

### Changed

- **Batched reference existence and snapshot references (5084)**: backend contract v66 adds `POST /api/reference/exists/batch` (deduplicated, at most 200 unique `{entity_type, id}` references, batched host SQL per type, one node stat for note file candidates and one `resolve` call per module carrier type with ids chunked at 200) and returns a `references` map in the chat messages snapshot for host-DB-decidable references extracted from user/assistant text (note path candidates that may exist only on the owner's node and module carriers stay omitted for the client's batched check); the web existence cache seeds from the snapshot and only batch-checks unresolvable and uncached references, caching confirmed present or absent answers while a transient failure retries later. Deploy host v66 before publishing the chat and file modules that declare `min_backend_version: 66`. Download-task activity lookup is also scoped by user id.

- **Lazy tab mounts and hidden-effect suppression (5083)**: host workspace tabs, left/right/mobile panels and public share-page modes mount on first activation and stay mounted inside React 19.2 `<Activity>` where state must survive, so never-activated surfaces send no request and hidden surfaces pause effects; request gating covers tab-specific SWR keys, `authFetch`, timers, polling and SSE, responsive duplicate right-panel views mount only the visible side, dirty state of hidden tabs is snapshotted before deactivation, and the rule is documented for module surfaces. The HTML preview scroll bridge reports restoration so a preview re-applies its saved offset after an `<Activity>` lazy remount (todo 4803).

- **Unified narrow-screen table of contents (5091)**: below 48rem chat and file preview share a 40px top-right rounded-square TOC trigger with the panel 8px below, and at 48-64rem a 32px top-right trigger with the panel 8px below; append-only host CSS classes `.y-toc-trigger` (with `--mobile` / `--tablet`), `.y-toc-panel`, `.y-toc-heading` and `.y-toc-row` let host file preview and module chat share the control, with backdrop/Escape/row close and `aria-label` / `aria-expanded`.

- **API warm pool and lazy imports (5080)**: the admin Lambda gains a `warm_api` action run every minute that sends two concurrent unauthenticated `/api/health` pings to keep API containers warm, and heavy boto3, Pillow/HEIF and httpx imports move behind lazy paths so the API import path stays light; page boot and tab resume do not trigger an eager default-node wake, preserving EC2 idle-stop.

- **Faster reference chat search and linked chat list (5013, 5016)**: reference chat search checks the exact `chat_id` index first, uses the pg_bigm expression indexes for case-insensitive substring matching over title and `search_text` (patterns shorter than two characters check title only since they have no index entries), and keeps `search_text` out of the Python projection so it is never detoasted; chat list with `include_linked=true` materializes linked archive chat ids into a Python list so the planner indexes the `trace_id` and `(user_id, chat_id)` branches instead of scanning with a hashed subquery.

- **Note association entry points and refresh hooks (5002)**: the authenticated todo detail always renders its Related Notes section, showing a no-linked-notes state with an action that switches the right sidebar to Notes and publishes a one-time link-existing-note picker request; the host listens for note relation changes and revalidates the trace detail and todo-scoped detail caches, while public trace shares keep the section hidden when empty and offer no link action.

- **Faster monitor meta/routes and usage sync (4983)**: API latency storage metadata on PostgreSQL estimates the raw event count from `pg_stat_user_tables` (flagging `event_count_estimated`) and counts distinct routes from rollups plus only post-rollup delta events; `migration/4983_api_latency_event_cover_idx.sql` adds a covering index on `api_latency_event(started_at)`. Usage sync reads the user's watermark, fact-version and sync-state preferences in one query, reuses the `model_pricing` overrides for aliases and flat subscriptions, runs the HTTP sync endpoint in a worker thread, and atomically replaces a source's usage window with batched upserts; the HTTP path skips the deleted-chat activity orphan sweep that the scheduled worker still owns, and flat-month recompute can reuse an already resolved public user id without reading the row back.

- **Workbench context and chat transition shell (4996, 5043)**: the trace API attaches `runtime` evidence, and chat navigation from todo and chat entries keeps the old centre surface masked by a loading/error gate until the target resolves (with a retry action), keeps the chat shell mounted and hidden across transitions so drafts and shell state survive, and bypasses the gate for direct `chat.open` selections. Authenticated todo detail removes the read-only `Next step` summary block and restores pre-4996 styling (smaller type, `base01`/`base0` secondary text, compact controls), while public trace shares keep the post-4996 styling (5043). Authenticated detail chat rows become a compact two-line layout: copyable id, role/skill and colored bot-name badges, a single-line truncated title and a `MM-DD HH:mm` end time with full timestamp tooltip; the row itself opens the chat and has no per-row Context button (5043). Chat message and prompt contrast changes stay.

- **Chat reference chips, inline code and compact typography (5034, 5038, 5052)**: entity reference chips are label-less dotless badges (4px radius, no border, 0.857em mono medium matching chat inline code): clickable chips use cyan text on a cyan/12 tint with cyan/22 hover and a 2px cyan focus outline at 1px offset, non-clickable chips use base0 gray on base01/10 with default cursor and no hover or focus, and the entity type appears only in the tooltip/aria-label (`<type> · <target>`) with note basenames, chat 6-hex ids, todo `#id`, and other types' title with the localized type prefix stripped. Chat message and Markdown-preview inline code shares the chip geometry: ordinary code uses neutral base01/15 with base1 text, clickable path code the cyan recipe with the copy control on hover, and inert code base01/10 with gray text; `.y-markdown-inline-code` is the added append-only host CSS contract for host and module Markdown articles, while fenced code blocks and inline code inside links keep their existing state. Message body and prompt use the compact 0.775rem scale at every width (inline code 0.857em, timestamp 0.65rem, system 0.7rem, turn title 0.725rem).

- **Faster CLI startup, SSH reuse and git status (4963)**: built-in CLI commands and groups load lazily through proxy placeholders so `y --help` no longer imports heavy command modules; `ssh_exec` borrows and returns pooled connections per VM (detecting stale idle transports and discarding timed-out or cancelled calls) instead of connecting per command; the git status endpoint runs one `git status --porcelain -uall` instead of expanding untracked directories with follow-up `find` calls.

- **Faster chat lookup, usage sync and module UI (4980, 4981)**: chat list checks an exact id against the unique `(user_id, chat_id)` index before falling back to text search and materializes tagged todo/chat ids for literal `IN` filters; usage sync aggregates hourly totals in SQL (with batched window replacement) instead of loading ledger rows into Python; `GET /api/chat/exists` provides a cheap owner-scoped chat-id check, module Manager ensure prefetches on hover/focus with a short cache, and hidden module/file detail contexts plus chat turn rendering stay memoized. Apply `migration/4980_model_request_usage_source_idx.sql` before deploying.

- **Routine chats dispatched to the slow bot (4945)**: a routine's directly triggered chat is now created with the policy's `slow` bot (the literal bot `slow` when the policy is absent or malformed), without a `y bot resolve` call or an availability check; the worker's existing fail-open resolution still falls back with a warning when that bot is missing or disabled, sub-dispatches a routine's skill starts keep resolver routing, and `vm_command` routines are unchanged.

- **agy turn duration for subscription throughput (4935)**: an agy result turn now records its wall-clock span from launch to closeout as the request ledger's `duration_ms`, so agy throughput is turn-level (including tool wait and multiple model requests, never decode-only) and joins the timed-output throughput basis; only a turn with observed positive output tokens records a duration, missing-counter turns stay untimed and earlier rows are not backfilled.

- **Subscription usage separated from pay-as-you-go cost (4918)**: subscription sources (`agy`, `codex`, `grok`, `opencode`, `vercel` plus configured `flat_subscriptions` keys) are now token-only in usage windows with cost 0 and `unknown` basis, and the `model_flat_usage` snapshot is an independent monthly subscription cost record (fee may be absent) that never feeds window cost. Usage window payloads carry a `subscription` flag, daily totals keep tokens and requests from every source but aggregate cost and cost_basis only from non-subscription rows, and `y usage flat-rate list` prints a missing fee as `-`. Backend contract v54 adds owner-bound `flat_subscription_monthly_usage`, returning this month's token totals per subscription source; deploy host v54 before publishing a Bot module that declares `min_backend_version: 54`.

### Fixed

- **Switching files and chat closes both sidebars (5090)**: switching the centre between files and chat closes the desktop left/right panes and the mobile content drawers so the switched centre opens unobstructed; clicking the already-active mode keeps the layout unchanged.

- **Right-panel refresh deduplicated across dual mount (5082)**: the tab refresh registry stages one bound SWR mutate per cache key, so duplicate mounts of the same key no longer clear `FETCH[key]` and send a second request.

- **Top mode tabs drop the new-chat plus button (5078)**: the centre mode switcher contains only the files and chat buttons; a new chat starts from the empty composer instead.

- **Settings modal centered in the mobile viewport (5076)**: the modal portals to the document body, constrains its height to the viewport with internal scrolling, and tightens field typography and the close control on narrow screens.

- **Soft-deleted todo detail remains viewable (5063)**: the authenticated detail of a soft-deleted todo shows its name, status, description, progress, history, chats and associations instead of the unavailable panel; only a missing or malformed todo is unavailable, and a public share of a deleted todo stays unavailable.

- **Non-interactive context usage indicator keys restored (5062)**: the `chat.usage.*` i18n keys (`open`, input/output/cache read/cache write, turns) ship in both catalogs again so the composer's non-interactive context usage indicator shows window percent with a hover token breakdown and turn count, with no Context entry point.

- **Context handoff tip label renamed to handoff reminder (5015)**: the transcript tip label now reads "Context handoff reminder" (`上下文交接提醒` in `zhs`) instead of claiming the context was handed off to a new session.

- **Landing page request access, chart labels and narrow layout (4991)**: the hero now offers a single primary Request access action while the header keeps Sign in (secondary), chart labels (`now`, year ticks, caption, legend, footnote) render as HTML text with adjusted contrast instead of SVG text, and the record table switches to stacked per-record cards below 640px.

- **Freeze-contaminated API latency samples dropped (4990)**: a lazily started daemon watchdog samples `time.monotonic()` every 0.25 seconds and records freeze gaps of at least 1 second, so an API latency capture attempt whose measured span overlaps a detected freeze is discarded with one bounded diagnostic warning instead of stored with an inflated duration; watchdog failures never affect capture or responses, and samples over 60 seconds still log the outlier warning when not discarded.

- **Non-default node chat dispatch temporarily disabled (4992)**: only the default node accepts new or resumed chat turns behind the `NON_DEFAULT_CHAT_DISPATCH_ENABLED = False` switch, covering new chats, resumed or steered turns, attachment authorization, inbound Telegram/WeChat messages, scheduled wakeups, publication-grant waiters, handoffs and death notices, including existing chats pinned to a non-default node; `y chat --on` rejects non-default names up front and IM channels reply with a notice to start on the default node. Node registration, listing, SSH control, idle-stop and existing launch/monitor/stop paths remain intact so restoring the feature needs only flipping the switch.

- **Image-only messages launch instead of returning silently (4993)**: a launch whose prompt text is empty but that carries images now starts with a fixed instruction to look at the attached images, and a launch with neither text nor images fails fast with a clear error instead of logging and silently returning.

- **Mobile sidebar collapses after opening a chat from it (4999)**: opening a chat from the mobile left sidebar (chat row or module Manager button) closes the left drawer instead of leaving it covering the conversation.

- **Vercel Token Pass in the subscription quota gate**: subscription routes now include `vercel` alongside `opencode`, with provider-specific health windows (`five_hour`, `one_week` and `monthly` below 90% for OpenCode Go; `monthly` only for Vercel Token Pass). Unhealthy Vercel routes are excluded and the paid route is pinned once like OpenCode, so a fresh chat does not land on an over-limit Vercel route.

- **xAI billing without a percentage and management key in deploy (4906)**: a recognized xAI billing payload that exposes no usage percentage in either the plain or credits shape now records an unreported `billing_period` window with availability `unavailable`, no provider error and the period reset preserved (credits `currentPeriod.end` preferred, else `billingPeriodEnd`) instead of `parse_failed` or a fabricated 0%. The API deployment now passes `XAI_MANAGEMENT_API_KEY`.

- **dsh prompt passed through a stdin file (4922)**: a dsh launch writes its task text (including the attached-images block) via SFTP to `/tmp/cc-<chat_id>.stdin` and redirects that file into `dsh -`, so the prompt never enters the tmux command and a large prompt cannot exceed the tmux command-length limit.

### Removed

- **S3 file mirror and signed chat-image CDN retired (5087)**: the S3 file mirror, `files-v/` pointers, file-delivery stop marker, file mirror backfill worker step, the signed chat-image URL path (`POST /api/chat/image-urls`, CloudFront OAC/key group/OAC response headers, `scripts/chat_image_cdn_grant.sh`) and image mirroring are removed in favor of direct CloudFront-to-EC2 file service delivery.

- **English vocabulary top-10k scan retired (5036)**: the v1 seed-and-scan flow (`POST /api/english/vocab/seed`, `max_rank`/tier filters, tier progress in `/stats`, `y english vocab seed` and `--tier`) is removed from API, CLI and docs; historical `unseen`/`known` rows, the status enum, historical captures and packaged frequency data remain unchanged.

- **Retired RSS host compatibility removed (5032)**: the host drops the `rss` module icon key, `rss` activity-bar/panel mappings, `ui:rss` tab and activity-bar pin migrations to `link`, the `rss.open` host command, RSS navigation utilities and RSS i18n keys; legacy RSS state no longer redirects or shows the moved notice. The retired RSS module was merged into `link` and deleted (todos 4797 / 5032).

- **Unread/read state removed from todos and chats (5000)**: chat attention is now binary (`needs_attention` or `none`); completion no longer marks a chat unread, opening a chat never changes attention, accepting a new user message clears attention only, and list projections report running state without unread flags. The read/unread endpoints (`/api/chat/read`, `/api/chat/trace/read`, `/trace/read_bulk`, `/trace/unread`, `/trace/read_all`) and chat unread list dot are removed; `migration/5000_drop_chat_unread.sql` is a destructive optional follow-up that drops the dead `chat.unread` column after the host deploy and requires user approval.

## [0.5.39] - 2026-12-20

### Added

- **Chat provider route pinning (4912)**: a new chat can pin one provider route at creation with `y chat --new --bot <bot> --backend <backend> --provider <name>` (API field `provider_route` on `/api/chat` and `/api/chat/message`), and an explicit bot is required. The bot must carry that route and the route must serve the chat's backend; validation runs before any chat write and returns 400 otherwise, and an existing chat rejects the field rather than changing its pin. The normalized provider name is stored on `chat.provider_route` at creation, so the pin wins over the hashed draw and the subscription quota exclusion, and failover skips a pinned chat; `chat_get` returns the chat's stored `backend` and its currently resolved `provider_route`.

- **Usage limits snapshot contract v51 and Vercel Token Pass reader (4906)**: backend contract v51 adds owner-bound `usage_limits_snapshot`, returning normalized subscription-limit items for every backend, including `opencode` from its newest persisted observation in any attempt, with one deterministic item per backend (newest `observed_at` wins). A server-side Vercel AI Gateway reader reads the Token Pass monthly allowance from `https://ai-gateway.vercel.sh/v1/credits` with the bot route's API key, stores only a short non-secret key fingerprint, normalizes the monthly `token_pass` allowance (an optional `five_hour` window is kept), marks non-positive remaining as `limit_reached`, and records unavailable rows with closed error codes rather than zero windows. Deploy host v51 before publishing a Bot module that declares `min_backend_version: 51`.

- **Canonical WeChat original links for scrape feeds**: scrape feeds can opt in through `scrape_config.resolve_wechat_original` (`y rss update --resolve-wechat-original` / `--no-resolve-wechat-original`), and new items are resolved from a reposted page to the query-stripped `mp.weixin.qq.com` original using JSON-LD `citation` first, then an `mp.weixin.qq.com` anchor after the visible `本文来自微信公众号` label. `guid` stays the original URL so staged and existing items keep their links, query-keyed identities upsert by base URL instead of host-slug matching, `_article_url` preserves queries and strips fragments, and scrape updates merge into the existing `scrape_config`.

- **OpenCode Go dsh route and broader provider failover matching (4890)**: a bot pointing at `opencode.ai` now resolves the `opencode` provider route, whose protocol mount comes from the host table (`/inference/go/anthropic` on `claude_code`, `dsh` and `pi`, `/inference/go/openai/v1` on `codex`), and the dsh launch patch gains a third `opencode` route variant that keeps the official native route rows, disables `session-log-deepseek` and `plugin-package-inventory-deepseek` (OpenCode rejects their extension fields with a 400) and neither inserts nor stages the OpenRouter usage normalizer; the legacy `openrouter` boolean stays accepted with an explicit `pipe` winning. Provider failover now also treats 402 / payment required, quota and monthly / weekly / daily / usage / allowance limits, insufficient balance or credits, and transport or fetch failures as retryable, dsh preserves the provider error code and status beside the display message so an empty message still matches, and the shared matcher runs ahead of the `claude_code` matcher.

- **Flat subscription effective token pricing (4891)**: a flat-fee source such as `opencode` configures a monthly fee in the `model_pricing` preference under `flat_subscriptions.<source>.monthly_fee_usd`, and each sync records one `model_flat_usage` snapshot per owner / source / local calendar month holding the fee, the four token counters, total tokens and the derived USD-per-token price (always stored, since the fee is mutable config and the ledger keeps 180 days). The open month is recomputed every sync and the first sync after a month closes finalizes the prior month from its stored fee snapshot; flat-source windows charge `bucket_tokens × unit price` at `estimated` basis (or zero at `unknown` when the month has no unit price), the ledger stays append-only with catalog estimates suppressed unless the provider reported a real cost, and sync only rewrites the current and newly finalized months. `y usage flat-rate list [--source] [--month YYYY-MM] [--json]` reads the snapshots, `y usage sync --source` accepts `baseten`, `fireworks`, `opencode` and `unknown`. Apply `migration/4891_flat_subscription_usage.sql` (additive, `model_flat_usage`) before deploy.

- **Owner-bound speech object storage on the module host (4857)**: backend contract v50 adds owner-bound `voice_put_speech` / `voice_get_speech`. Each speech object is immutable, 1 to 16,000,000 bytes, `audio/mpeg` or `audio/wav`, stored under the caller's own `voice/<public>/<speech_id>/original` key with version pinning, tenant sealing and prefix deletion reused from the voice store; an identical retry returns the existing object and different bytes conflict. Reads require the exact pinned version. Deploy this host before publishing a Voice module that declares `min_backend_version: 50`.

- **Link download tasks with cancel and retry (4807)**: a new owner-scoped `link_download_task` table (`migration/4807_link_download_task.sql`, additive, apply before deploy) keeps one current row per link-level or query-URL activity-level download unit: status (`queued` / `downloading` / `done` / `failed` / `canceled`), `attempts`, a normalized `error_code` (`timeout`, `http`, `auth`, `blocked`, `parse`, `too_large`, `source_api`, `network`, `interrupted`, `unknown`) and a 300-character raw `error_message`. `GET /api/link/download/tasks?status=&page=&page_size=` returns the paginated envelope with per-status counts, `POST /api/link/download/tasks/{id}/cancel` restores the link status (an RSS auto-download link becomes `canceled` so it is not re-picked), `.../retry` re-queues failed or canceled rows and resets `crawl_fail_count`, and `.../clear` deletes only terminal rows. The worker records every lifecycle transition, checks cancellation before each attempt and treats a `downloading` row past its 900-second lease as failed `interrupted`; `y link fetch --json` adds `error_code`, and the host catalogs carry the new `link.downloads.*` strings.

- **Link list pagination and analytics (4801)**: `GET /api/link/list` now accepts `page` and `page_size` (1 to 200) and returns `{total, page, page_size, total_pages, items}` for the owner's links, with `download_status=done|failed|pending|not_downloaded` added as a filter; callers that pass `limit` or `offset` keep the legacy array response, and combining the two families is a 422. `GET /api/link/analytics` aggregates link activity over `from` / `to` (with `tz` and `source`) for the module dashboard. `y link list` pages through the API internally at 200 per request up to its `--limit` count, and `--json` prints the collected items array. Apply `migration/4801_link_activity_indexes.sql` (concurrent composite and covering indexes plus `VACUUM ANALYZE link_activity`) before deploying.

- **Bilibili cookie cache and Mac cookie queue (4811)**: `y link fetch --cookies-from-mac` now caches validated Bilibili cookies on the host at `~/.y-agent/link-cookie-cache/bilibili-cookies.json` (0700 directory, 0600 file, lock file, 12-hour TTL capped at the earliest cookie expiry minus 60 seconds), so repeated fetches no longer call the Mac each time. `--refresh-cookies` ignores the cache and overwrites it from the Mac, and `--no-cookie-cache` bypasses it without reading, writing or deleting it; a Bilibili auth error on cached cookies invalidates the cache and retries once with fresh cookies. The Mac side gains the file-queue watcher and LaunchAgent under `scripts/mac/link-cookie-queue/` (`inbox/`, `outbox/`, `heartbeat.json`), which the host reaches over fixed `ssh mac` commands.

- **YouTube content reuse and cleaner captions (4823)**: `y link fetch` now canonicalizes YouTube video URLs to `https://youtu.be/<video_id>` (`/shorts/` URLs keep their form), looks up any existing link or content for that video id through the new `GET /api/link/resolve-youtube`, and reuses that content without an Oxylabs request, a new visit or a content rewrite; `--refresh` forces a fetch that overwrites existing content, and `POST /api/link/content-meta` refuses to overwrite existing content unless `force` is set (reporting `reused: true`). `--lang` now defaults to `auto`, which prefers the original uploader track over auto-generated ones and excludes AI-translated tracks when an undeclared track exists, while an explicit language code keeps the exact / prefix / sorted fallback; caption cues are emitted with `[HH:MM:SS.mmm --> HH:MM:SS.mmm]` timestamps, the description is read from `attributedDescription`, and `--json` adds `link_id` and `reused`.

- **Configurable model aliases and provider prices (4785)**: owner overrides for usage model identity and provider pricing live in the `model_pricing` user preference (`aliases` and `provider_prices`), managed by `y usage pricing show|set|clear` over the existing `/api/user-preference` route. A configured alias is matched case-insensitively on the full id, the vendor-less id, or a Fireworks trailing slug and wins over the built-in `PROVIDER_MODEL_ALIASES` table; a configured price overrides `PROVIDER_PRICES` for the same `(source, canonical model)` before the OpenRouter catalog fallback, so a new model or rate needs no code change. The payload is validated on write (unknown keys, wrong types and non-finite or negative prices are refused) and ignored with a warning on read, so malformed config never breaks a usage write.

- **Right-side file reveal with workDir (4787)**: `file.reveal` (browser contract v44, no new `@y/host` export) accepts optional `location` (`left` by default, or `right`) and `workDir`. A right reveal retargets the right Files context to that root, switches to the Files panel, expands it and opens the mobile right drawer on narrow viewports, leaving the left panel and activity-bar pins untouched; a left reveal keeps its existing behavior. A module that sends either field sets `min_host_version: 44`, and an older host ignores them and treats the reveal as left; deploy host v44 before publishing such a module.

- **Redundant todo file associations rejected and hidden (4792)**: file associations on a todo now follow one redundancy rule (backend contract v48): a relation whose normalized `content_key` lives under another relation's directory key on the same todo (`covered_by_dir`) or duplicates another relation's key (`duplicate_key`, keeping the smallest `note_id`) is rejected on write and filtered from `note_list_by_todo` / `note_relations_by_todo`. Adding a directory association reports or, with `y assoc file --prune`, removes the file relations it covers; `y assoc prune [--todo <id>] [--apply]` reports per-category counts and samples and deletes only with `--apply`. Removing a directory warns that previously covered file links were never stored. No migration; deploy the host before publishing a note module built against v48.

- **Shared time range on link list (4822)**: `GET /api/link/list` also accepts a shared `time` token plus optional `tz` in the same grammar the other list endpoints use, narrowing the `timestamp` bounds by inclusive local-day dates; `all` or an empty token is unbounded and an unrecognized token filters nothing while reporting `recognized: false`. `time` is mutually exclusive with `on` / `from` / `to` (422 together), the paged envelope includes `time_range` only when `time` was sent, and the legacy `limit` / `offset` array shape is unchanged.

- **Todo links and CLI reference hints (4824)**: `GET /api/todo` now includes the todo's related `links` with tags, and `y todo get` prints them alongside notes; `y link get` prints the link's `Activity ID` and `y link list --help` documents the lookup flags (`-q`, `-t`, `--tag`, `--show-id`). A CLI request that hits an unknown route (a 404 with a bare `Not Found` detail) now appends a hint that the endpoint may not exist.

- **dsh provider routing and service tier from bot config (4752)**: an OpenRouter-routed dsh bot can now pin its endpoint pool and ask for a service tier through the free-form `openrouter_config` JSON column (no migration). Writes funnel through one strict validator: `provider` accepts only `order` / `only` / `ignore` / `allow_fallbacks` / `sort` / `require_parameters` (slug lists of 1-16 entries, `sort` in price/throughput/latency, booleans for the two flags) and `service_tier` in default/flex/priority/fast/ultrafast, with an unknown key or bad value surfacing as the existing 422. Reads are lenient, so a malformed stored row means "no config" and logs one line instead of failing a launch, and only an explicit row injects anything. The values ride the host-rendered `dsh-openrouter-usage` plugin config, which adds `provider` and `service_tier` to each Messages POST and validates each field on its own, so a host/plugin version mix degrades to no injection. A pinned `only` / `order` or a tier conflicts with the `:nitro` throughput suffix, so that suffix drops from the launch's request model (the pi provider definition follows the same rule), while a lone `provider.sort` leaves the model string alone. Unconfigured launches keep their patch and request bytes, and clearing the config rolls back.

- **Wake-word voice copy in the web i18n catalogs (4753)**: `en` and `zhs` now carry the `chat.wake.*` keys, so the voice-wake control's toggle, standby hints, chime countdown, recording/submit/discard actions, working state, and microphone / unsupported-browser / backgrounded-page / send-failure notices render from the host catalogs instead of inline English, with the usual `zhs -> en -> key` fallback.

- **Associated files and directories on todo notes (4778)**: a todo note row can now point at a directory, so `y assoc file` (and `assoc note`, kept as its alias) accepts a path that resolves to one and labels the locator ` (dir)` / ` (png)` / ` (file)`. Note rows returned by `GET /api/todo` and `GET /api/trace/chats` carry read-time metadata for every non-Markdown path: `kind`, `exists`, `size_bytes` (a file's own size, a directory's direct-child total), millisecond `mtime`, and for directories `file_count` / `dir_count` / `truncated` / up to 50 direct `entries`, all from one batch `stat` on the owner's node. A failed stat degrades that row to `exists=None` + `unavailable=True` instead of failing the payload, paths outside `Y_AGENT_HOME` are never statted, `.md` rows keep their payload byte-for-byte, and an older API leaves the CLI line unchanged. `y todo get` shows the size and local mtime (or `(missing)` / `(unavailable)`), and the trace notes panel renders file and folder rows with size, counts, a collapsible entry list and the usual `zhs -> en -> key` strings. Directories are not shareable bodies: a todo share or public note read rejects an explicitly named one, drops it from an `all` expansion, and omits directory rows from the public payload and direct note read.

- **Link records as workspace tabs (4774)**: a saved link now opens as its own tab keyed `link:<link_id>`, labelled from the link title with a disambiguating id suffix, instead of replacing the single aggregate Link tab; the tab metadata persists (capped at 200 entries) and the breadcrumb row is hidden there. The aggregate `ui:link` view stays the browsing surface and becomes a searchable list with newest / oldest ordering served by `GET /api/link`'s new `order=asc|desc` (only the plain library list honours it; a feed or source list keeps its X-thread grouping). The legacy `localStorage` selection keys and the reload fallback are gone, and the palette lists link tabs beside file tabs.

- **Chat reference recognition on the browser contract (4730)**: contract v42 exports `remarkChatReferences` and `parseChatHref`, so a module Markdown surface recognizes chat ids with the chat bubble's own rules: recognised inline code gains `data-chat-id` for `MarkdownPathCode.chatId`, prose `chat <id>` becomes a `chat://<id>` link, and fenced blocks, link text and uppercase / wrong-length hex stay plain. The fix also re-derives the id from the raw span when the plugin marker is dropped anywhere along the mdast -> DOM -> caller chain, and inline code inside a link's text never nests a second link. Existence validation and the open action stay caller-supplied, so a module mounting the plugin sets `min_host_version: 42`.

- **RSS panel sort and search strings (4769)**: the `en` and `zhs` catalogs now carry the `rss.panel.*` search placeholder, sort label and updated / name directions, and the no-match message, so the RSS feed panel renders its sort and search controls from the host catalogs.

- **English vocabulary capture from translate and inline lookup (4833)**: words and short phrases (1-4 tokens) from the English module's translate save path and yovy inline translate/lookup now enter the Unknown study queue. `/api/inline` accepts an optional action manifest id and stores it in `chat.inline_action`, so capture resolves the action first and only old clients fall back to matching the preset instruction text. Captures write `english_word_capture` rows unique on `(user_id, source, source_ref)` and re-queue existing words as `unknown`; `ignored_at` hides a word and blocks recapture. New routes `POST /api/english/vocab/ignore`, `GET /api/english/vocab/import/preview` and `POST /api/english/vocab/import`, CLI `y english vocab ignore` and `y english vocab import [--dry-run|--apply]`, and backend contract v49 `english_vocab_capture`. Apply `migration/4833_english_word_capture.sql` and `migration/4833_2_chat_inline_action.sql` (both additive) before deploy.

- **In-page find bar for HTML previews (4832)**: Cmd+F on Apple platforms or Ctrl+F elsewhere opens a find bar scoped to a visible HTML preview iframe, with match count and next / previous navigation, anchored inside the preview container; when no preview is visible, Ctrl+F keeps its existing full-view toggle (on macOS Ctrl+F stays the full-view toggle, Cmd+F is find).

### Changed

- **Vercel AI Gateway routes on Claude Code and Codex (4897)**: the provider host table maps `ai-gateway.vercel.sh` to `/claude-code` on `claude_code`, `/codex/v1` on `codex` and the bare origin on `dsh`, and usage records its `vercel` source. Vercel Claude Code launches drop the per-turn attribution block, send `x-session-affinity`, keep `ANTHROPIC_API_KEY` empty and pin every Claude Code model slot to the route model because Token Pass covers featured models only.

- **Subscription-aware routing, quota fallback and narrow auto-tagging (4893)**: subscription routes are recognized by route provider (currently `opencode`, behind an extensible provider set) rather than bot name, so any policy bot (`default`, `fast`, `slow`) may carry zero, one or several subscription routes alongside paid routes. Before drawing a route for an unpinned chat, the worker reads each subscription route's newest meter observation matched by provider and key fingerprint; a healthy meter (available, not limit-reached, at most 60 minutes old, all three windows below 90% used, matching key) leaves the normal hashed draw, while an unhealthy, absent, stale or mismatched route excludes that provider, pins the paid route on `chat.provider_route` once so a later recovery does not break the prompt-prefix cache, and falls back to the row-level connection with a warning if no eligible route remains. Todo creation and untagged-to-`active` activation auto-tag only the extremes: `high` receives `urgent` when the `fast` policy bot carries a healthy positive-weight subscription route, `low` receives `not-urgent` when `slow` does, and `medium` / `none` / unset gets no tag and stays `default`. The OpenCode Go `rolling` / `weekly` / `monthly` meters are read server-side from bot route API keys and persisted each sweep as `five_hour` / `one_week` / `monthly` observations (visible through `y usage limit-history --backend opencode`) even when the VM is asleep. The default bot fallback is now named `default`, and a pointer default can be deleted.

- **Agent instructions and PRDs slimmed (4883, 4879, 4881, 4869, 4867)**: `AGENTS.md` is now a slim always-on core with detail moved to on-demand references (`docs/agents/architecture.md`, `docs/agents/maintenance.md`), the PRDs are trimmed to non-derivable decisions with a rebuilt `docs/prd/README.md` index, the routing PRD documents provider routes and failover, the orchestration runbook / skills / secondary READMEs are trimmed, and `check-zones` source-tree mode plus the `compose-zones` wording are documented.

- **Dual-zone agents view and simplified kernel publishing (4836)**: the agents tree is now a self-contained versioned kernel publisher: `y skills check|export|publish` validates the tree (`global-instructions.md`, date `VERSION`, matching `CHANGELOG.md`, leak scan, reference closure, no symlinks or cache entries) and builds a deterministic archive with a `KERNEL.sha256` manifest; `--namespace` and `--full-tree` are retired and fail with a migration error. Host-side namespace selection is retired: `y node --namespace` is deprecated and stored only as a legacy display label, and `vm_config.namespace` no longer selects published files. The worker and CLI `--skill` preflight now read the combined runtime view for skills and instructions (fresh Codex/pi/agy skill preambles name the absolute `<view>/skills/<name>/SKILL.md` and dsh sets `DSH_AGENTS_HOME` to the view root).

- **Fixed workspace agent directories and SSH-streamed kernel install (4858)**: all nodes use the fixed base `/Users/roy/luohy15` for kernel (`/Users/roy/luohy15/.agents`), user zone (`/Users/roy/luohy15/.agents-user`), view (`/Users/roy/luohy15/.agents-view`) and sync metadata (`.agents-sync`), with `AGENTS_KERNEL`/`AGENTS_USER`/`AGENTS_VIEW` overrides for drills; install and `compose-zones` create missing directories automatically (base/user/view chowned to `SUDO_UID`, user/view 0700). `compose-zones` (`orchestration/bin/compose-zones`) builds the view's `AGENTS.md` from the user zone first, then the overlay marker, then the kernel entrypoint, links both zones' skills into the view with kernel names reserved, and points `~/.claude/CLAUDE.md`, `~/.claude/skills` and (when `~/.codex` exists) `~/.codex/skills` at the view. `y skills publish --run` uploads the archive to S3 with local rclone for history, then streams it over SSH to each target's stdin receiver after a precheck; targets need no rclone or S3 credentials. Kernel directories normalize to `0755` regardless of umask while files keep manifest `0644`/`0755`, and `check-zones` defaults the expected kernel owner to the effective user and reports `clean`.

- **Todo details open in dedicated workspace record tabs (4816)**: a todo detail is now a host-owned workspace tab keyed `todo:<id>` with label `#<id>`, instead of replacing the `ui:todo` overview. `ui:todo` keeps the kanban, Load, table, Shared and Public views; each detail tab reuses the file / link record-tab preview and pin mechanism (single click takes the italic preview slot, double-click pins, open tabs and the active tab persist through `fileWorkspace`), carries its own `ArtifactMount`, `TraceView`, refresh registry and unsaved-changes guard through the existing `detailContext` channel (`{todoId, active}`, contract v8, no new export), and every entry point (`todo.openTrace`, `chat.openTrace`, `/trace/:id`, the header trace chip, and `todo.open` when a todo has no chat) converges on it. A persisted legacy `viewSelection:todo.todoId` migrates once into a record tab, and a disabled module drops its tabs with the dead-tab fallback. Deploy the host first, then publish the Todo module.

- **Unified link list and RSS retirement (4797)**: `rss` is folded into `link` (browser contract v45): the host adds the `link.openList` command (`source`, `authorId`, `notice`, `reset`) and latches source / author filters and the `rss-moved` notice on the `link-list` intent, a generic `ui:link` open preserves those filters, and legacy `rss.open` / `rss_feed` tag navigation redirects to the merged list with the moved notice. Restored `ui:rss` tabs, `artifact:rss` sidebar keys and stored `rss` activity-bar pins migrate to `link`, `module.openView` no longer lists `rss`, and `GET /api/link/content?link_id=<id>` returns `source` and `source_feed_id` for the author chip. Publish the merged `link` module after deploying host v45, then disable `rss` (kept rollback-reachable).

- **Link activity dedupe and faster analytics queries (4801)**: link visit dedupe is keyed by `(user_id, link_id)` instead of exact URL, so same-link query-string variants within a five-minute burst collapse to the earliest visit. Link analytics scope by the content `timestamp` rather than `created_at_unix`, list counts and analytics aggregates run in parallel sessions with index-only scans, and the link panel analytics trend copy was updated. The one-shot duplicate cleanup before the `4801` indexes (`migration/4801_link_activity_cleanup_duplicates.sql` and `..._link_duplicates.sql`) is separate, approved data work and is never run automatically.

- **OpenRouter routing moves to presets; the bot-table config is retired (4762)**: provider routing, `service_tier` and generation parameters are now maintained only in an OpenRouter preset referenced from the model string as `<vendor>/<model>@preset/<slug>`, so one model string routes the same way on `claude_code`, `codex` and `dsh`. `bot_config.openrouter_config` stops being read and written: the write funnel rejects every non-empty value with its existing 422 naming the preset alternative, while a row stored before the change stays readable through `BotConfig`. The dsh launch path no longer renders `provider_prefs` / `service_tier` into the `dsh-openrouter-usage` plugin config, the host fallback copy of that plugin drops the same rewriting, the implicit `provider.sort: throughput` default for OpenRouter bots is gone, the pi provider definition no longer appends `:nitro`, and the inline `openai` backend no longer sends a `provider` object. Launch patches and request bodies are byte-identical to the previous release for a bot without the column. The column itself is not dropped yet, and the bot module's provider exclusion list has to be repointed at the preset before it can write again.

- **Inline artifact rendering removed (4772)**: `mermaid`, `vega-lite` and `artifact-svg` fences are now ordinary code blocks with Copy in both the chat bubble and the fallback message view, and `svg` fences were never rendered anyway. The chart renderer, the in-memory `artifact:` tab path, the mermaid / vega-embed dependencies and the artifact skill entry points are gone, and the browser contract goes v42 → v43: `ArtifactView`, `ArtifactType`, `ArtifactMode` and the turns' `onOpenArtifact` prop leave `@y/host`, so a module that still imports them is built against a contract this host no longer serves. The Telegram / WeChat placeholder rewrite (`[chart]` / `[diagram]` / `[svg]`) stays, and chat visualizations are HTML.

- **Link downloads run in Worker Lambda with `link_download_task` as the single queue (4830, 4825)**: `y link fetch` now submits `POST /api/link/fetch` and polls `GET /api/link/download/tasks/{task_id}` to a terminal state, keeping its JSON / human output; `--markdown-stdin` still writes directly through `/api/link/content-meta`. Source fetchers for page, WeChat, YouTube, Bilibili and X run in-process under `worker/downloaders/sources/`: X uses the owner's `grok-x` bot, and the Zhihu-specific branch is gone so Zhihu URLs take the generic page path. Interactive `page` / `lang` / `captions` / `refresh` options ride the new nullable `link_download_task.options` column (`migration/4830_link_download_options.sql`); the CLI cookie cache and `--cookies-*` flags are replaced by owner-shared `link_cookie_state` / `link_cookie_request` tables (`migration/4830_link_cookie_store.sql`) that the Mac LaunchAgent polls through `/api/link/cookies/*` with browser User-Agent requests instead of `ssh mac`. The batch worker claims queued task rows (manual before RSS) under an owned atomic batch lock, commits terminal state on the task row and continues within the wall-clock budget. Apply both additive migrations before deploy.

### Fixed

- **Backend usage model canonicalized through owner aliases**: turn-level backend usage rows (codex / agy / dsh) now canonicalize `model` with the configured owner aliases before storage, matching the request ledger and usage windows. OpenCode Go's routed ids `deepseek-v4.1-flash` and `deepseek-v4.1-flash-fast` normalize to `deepseek-v4.1-flash-1214` instead of splitting into separate model rows.

- **Global `AGENTS.md` in Codex and kernel version injected on every backend (4851)**: Codex now loads the composed global instructions through `$CODEX_HOME/AGENTS.md` linked to the agents view; app-server keeps its staged home, and the exec harness stages a private `CODEX_HOME` (real `$HOME/.codex/sessions` symlinked, removed on exit) when no explicit `CODEX_HOME` is pinned. Launches on `dsh`, `claude_code` and `codex` read the node's `VERSION` and `CHANGELOG.md` once before staging, validate them with the publisher's rules, and prepend `[y-agent] Kernel version: <version>` to the fresh or resumed prompt; a missing, malformed or mismatched pair omits the line after a warning.

- **Homepage Google sign-in as one button (4779)**: the homepage Google sign-in now renders one host-drawn button (the multicolour G on a white tile plus the localized label) over a near-invisible Google Identity Services click layer, instead of exposing GIS's English-only button and signed-in account block. The GIS iframe keeps pointer events while the rest of the overlay does not, and a failed GIS render falls back to the visible button.

- **Shares survive moved todo artifacts (4782)**: an `items`-mode todo share now reads its notes from the stored share items rather than current todo relations, so a note whose artifact file relation moved stays visible; re-sharing without a new selection reuses stored items after checking that each note, chat and link still exists, while a new explicit selection still resolves only current related items.

- **Panel resize works over iframes (4793)**: dragging a panel separator keeps tracking when the pointer crosses an iframe. The shared `startPanelResize` helper adds `body.y-panel-resizing` (which disables pointer events on iframes), listens for `pointermove` in the parent document, and cleans up on `pointerup`, `pointercancel` or window blur.

- **HTML preview scroll preserved across mode switches (4803)**: switching between file tabs or chat / file modes keeps an HTML preview's scroll position. A scroll bridge inside the sandboxed preview reports the iframe offset and the host re-applies it once the iframe is visible again, per mounted instance, so each file keeps its own offset and a refresh starts at the top.

- **Running self-dispatch callbacks rejected and Y_FROM_CHAT exposed (4810)**: a callback sent by a running chat to itself is now rejected with a 400 that points at `$Y_FROM_CHAT` as `--chat-id`, instead of being echoed into the live turn; an idle self-send stays allowed for the deploy-time deferred wake-up. The worker exports `Y_FROM_CHAT` from the newest dispatch prefix for `claude_code`, `codex`, `pi`, `agy` and `dsh`, so a leaf can address its parent without parsing the prefix.

- **Absolute agents root for skill preambles and dsh (4820)**: fresh skill preambles and dsh skill discovery now use one absolute agents root. The worker resolves `Y_AGENTS_ROOT`, else `$Y_AGENT_WORKSPACE/.agents`, else the expanded local `~/.agents`, injects `<root>/skills/<name>/SKILL.md` into every fresh skill preamble, and sets `DSH_AGENTS_HOME` to the same root, so no `~/.agents` path reaches a Linux or Mac node.

- **YouTube reuse status and guard isolation (4823)**: reusing an explicit `--link-id` / `--activity-id` target now marks that target done with the reused content key, and link lookup / status updates take the requesting user id and support explicit activity-level updates, so a reused video cannot update another owner's row or the wrong activity.

- **Scheduled routines no longer keep the host awake (4754)**: a `vm_command` routine runs with `activity=False`, so it stops renewing `vm_config.last_active_at`; a ten-minute disk-space monitor was the reason the default host could not hibernate since 2026-11-26. `routine.wake_vm` (new, `y routine add|update --wake/--no-wake`, default TRUE = today's behaviour) makes such a routine skip a stopped node and record `skipped: node asleep` instead of starting it. A routine command holds a per-instance `node-routine:` lock for its run plus a minute and refuses while the idle-stop lock is live; the five-minute sweep holds its lock and refuses while any routine lock on that instance is live, so neither cuts the other in half. The sweep also runs a new optional `vm_config.idle_guard` argv over SSH on the probe connection: exit 0 means the host has no work of its own, anything else yields `guard_busy` and blocks hibernation (fail closed, dry run included). Apply `migration/4754_routine_wake_vm.sql` (additive: `routine.wake_vm`, `vm_config.idle_guard`) before deploying.

- **Native copy inside the HTML preview (4780)**: the sandboxed preview's keyboard bridge forwarded every Ctrl/Cmd combination to the host, which cancelled the browser's own copy and made Cmd+C inside a preview copy nothing. It now leaves `c` / `v` / `x` / `a` / `z` to the iframe and forwards the rest unchanged, so copy, paste, cut, select-all and undo are native again while the app shortcuts (Ctrl+`, Ctrl+F, Ctrl+1-9, Cmd/Ctrl+P, Cmd/Ctrl+Shift+P, Cmd/Ctrl+W, Cmd+[ / ]) still reach the host. Only the in-app preview enables the bridge, so public shares are unaffected.

### Removed

- **`bot_config.openrouter_config` is gone (4762)**: the retired JSON column left the `BotConfigEntity` mapping, the `BotConfig` DTO and its dictionary round-trip, the bot-config repository, the tenant-encryption field list and the `storage.dto` exports, taking `normalize_openrouter_config` and the caller-free `strip_nitro` helper with it. `migration/4762_drop_bot_openrouter_config.sql` drops the physical column by hand and must be applied only after this release is deployed; it is destructive, and no production bot row carried a value, so no routing configuration is lost. The bot module keeps refusing the retired write field with a 422 naming the preset.

- **English correction retired into the English module polish history (4839)**: the host correction routes, CLI correction subcommands, scan service and watermark, storage entity / DTO / repository / service, and the `english.open` web command are removed. Non-dismissed rows were copied into `english_polish` with `entry_point='chat'` before the removal; the physical `english_correction` table and its migration stay in place without a host ORM entity. The correction PRD is marked retired.

## [0.5.38] - 2026-12-13

### Added

- **TOC-gutter CSS helpers for modules (4689)**: host `web/src/style.css` now ships append-only `.y-reading-toc-host` / `.y-reading-toc-gutter` / `.y-reading-toc-overlay` helpers (desktop `>=64rem`) so a module can keep its reading column centred while its table of contents sits in a reserved gutter, independent of the TOC expand/collapse state. `--y-toc-gutter` is set by the consuming module and has no host default, so a module that never opts in pays nothing. The module-system contract also documents the alternative page-centred overlay shape, where the TOC sets its own `max-width` from `--y-reading-column` and must not set `--y-toc-gutter`; the expanded markdown reader keeps its own `--reader-toc-reserve` instead.

- **Simplified Chinese UI and localized notices (4653)**: the web app now renders from one host-owned i18n runtime with flat `en` / `zhs` catalogs, exported as `LanguageProvider` and `useI18n` on `@y/host` (browser contract v36) so modules consume the host language instead of shipping their own. The signed-in user's `user_preference.language` is the only source: `zhs` is the ISO 639-3 code for Simplified Chinese, the first release's `zh` normalizes to it on read and write without a row rewrite, and `y preference set language en|zhs` is the set surface (`zh` stays accepted as a legacy alias). Fully localized in this pass are the host shell (nav, centre tabs, menus, settings, login, list states, status/priority/action labels) plus the `todo` and `chat` modules; the other module panels keep their English strings and are reported as remaining coverage. Every lookup falls back `zhs -> en -> key`, and a key missing from both catalogs renders the key, is collected once in `window.__y_i18n_missing`, and warns in the console. A module may declare an optional `module.json` `label_zhs` (or `--label-zhs`), carried by `y module publish` into the additive nullable `module_version.label_zhs` and resolved under `zhs` before the host catalog and the published English label; apply `migration/4653_module_label_zhs.sql` before deploying the host. The same pass adds `formatDate` / `formatTime` / `formatDateTime` on `@y/host` (v37): `en` keeps the compact numeric form, `zhs` uses the zh-CN Intl form, both on a 24-hour clock, and every host surface now formats through them instead of inline. `storage.service.notice_text` adds the handoff crossing, todo-share notice, reminder, routine failure, inbound `chat` route-not-found, captionless media placeholders and the todo SLA digest to the localized catalogs, each falling back to English per sentence; `validate_notice` still counts 200 Unicode codepoints, so a CJK notice is bounded by characters rather than bytes.

- **Context handoff markers render as a tip (4673)**: the web transcript no longer shows a stored `[context-handoff-reminder]` block or `[context-handoff-turn]` dispatch as if the user had typed it. The presenter splits a leading reminder block (marker line, blank line, then the body) and a handoff turn off the bubble and renders one collapsed "context handed off" tip whose expanded detail is the stored marker text; the legacy trailing-reminder shape is recognised too. Detection is display-only and string-based, so historical rows are covered as well, while the stored message, `y chat get`, the channel mirror and the assembled model request stay byte-identical, and any content that does not match the stored shape renders unchanged.

- **One upstream provider per chat (4727)**: a bot can now carry `routes`, a list of providers serving the same model over the same backend protocol, and every chat runs on exactly one of them instead of whichever base URL the row names. The route comes from a weighted `sha256(chat_id)` bucket over routes sorted by provider, so listing order never moves a live chat and the happy path writes nothing. A terminal retryable upstream error (5xx, 429 / rate limit, a dropped connection; 4xx configuration errors never qualify) pins the other route on `chat.provider_route` and relaunches the same turn once, and the pin then lasts for the chat's lifetime so a chat cannot alternate routes and lose its provider-side prefix cache. The `claude_code`, `codex` and `dsh` launch builders take the route's `base_url` / `model` / `api_key`, a routed `claude_code` launch sends `x-session-affinity: <chat_id>` (OpenRouter keeps `x-session-id`), `GET /api/chat/detail` reports the chat's current route as `provider_route` for the chat shell header, and the usage ledger attributes each request to the route's provider (`baseten` / `fireworks` join the rollup sources). A bot whose routes serve no requested backend fails the launch instead of falling back to its row connection. Apply `migration/4727_chat_provider_route.sql` (additive: `chat.provider_route` and encrypted `bot_config.routes`) before deploying.

- **dsh authorizes Baseten with a Bearer token too (4727)**: dsh 0.2.2-rc.5 authenticates its `deepseek-official` route with a single `x-api-key` header, which `https://inference.baseten.co` rejects with 401 while a request carrying both headers is accepted. The `agent` module bundle now ships a `dsh-bearer-auth` plugin, staged beside the launch patch as `cc-<chat_id>-bearer.mjs`, that wraps the turn's fetch and adds `Authorization: Bearer` derived from the launch's own `DEEPSEEK_API_KEY` to a request that already carries `x-api-key` and no `authorization`. The route row, base URL and existing headers are unchanged, other requests pass through untouched, and the plugin is inserted on both routes with no host fallback, so a Baseten launch still fails without the bundle. Publish the `agent` module after the host.

- **Chat ids in message Markdown open the chat (4730)**: an inline-code span that is exactly a six-character lowercase id (`` `f74409` ``), or carries a `chat:` / `chat id:` / `chat_id:` / `#` prefix, and prose shaped `chat f74409` / `chat_id: f74409` / `会话 f74409`, now render as a link through the shared Markdown leaf and open that chat via the existing `chat.open` host command, with a copy-chat-id affordance. Fenced blocks and link text are never scanned, bare prose hex stays text, and an id no chat resolves stays plain text, so no dead `chat://` href reaches the DOM. Host browser contract v41 adds the chat target plus `verifyChat` / `onOpenChat` to the path-link leaf; a module built before it degrades to plain text.

- **Back/forward across the chat view (4736)**: the host now keeps a session-scoped chat back/forward stack, the chat twin of the file viewer's tab history. Cmd+`[` / Cmd+`]` (Apple), Alt+Left/Right and mouse buttons 3/4 step it whenever the chat surface is visible and step the active file tab's history when the file viewer is; a press is only swallowed when that surface actually has a step. Reselecting the chat already shown is not a step, a chat created from the empty composer replaces that entry so back returns to the chat the user came from, an explicit clear is a step back to the empty composer, and a chat that 404s on load only drops the selection. Stacks cap at 32 entries, empty on sign-out and die with the reload. The arrow pair reaches the chat shell as `chatHistory` availability on the selected-chat intent and steps through the new `chat.historyStep` host command (the tenth chat command).

### Changed

- **Three-tier tag routing (4727)**: the `bot_resolution` policy row is now exactly `{"default": …, "fast": …, "slow": …}` and the chat's trace alone picks the bot: an open todo tagged `urgent` resolves every new chat on that trace to `fast`, `not-urgent` resolves to `slow`, and no tag / no trace / a closed or unreadable todo resolves to `default` (`urgent` wins on a dual-tagged todo). The chat class (`manager` / `leader` / `dev` / `interactive`) no longer selects a bot, so a tagless `manager` now gets `default`; `class` survives only as diagnostics in `y bot resolve --json` and `GET /api/chat/bot-resolution`, which also echoes the new `tag` field. **Schema break, no migration**: the two-key row, the deleted five-key row and any row whose keys are not exactly `default`/`fast`/`slow` with three nonempty, pairwise different bot names read as policy off and name `deepseek` for everyone until the three-key row is written with `y bot policy set --default deepseek --fast deepseek-fast --slow deepseek-slow`.

- **Faster web startup and repeat visits (4704)**: the host entry bundle no longer carries the app routes or the chart libraries. `App` and the landing/share views load as lazy chunks behind a suspense fallback, and recharts / lightweight-charts are registered on demand only when an artifact bundle names them. Logged-in startup reads all host preference keys in one `/api/user-preference/batch` call (deduped, capped at 50 keys, falling back to per-key reads on a 404 during rollout) in parallel with the App chunk, sharing one in-flight request inside a commit, failing closed when the JWT changes, and reading the network freshly after the preload window. `resolve_maintainer` caches a successful record for 60 s per configured env value and never caches an empty or failed lookup. Deploys sync hashed assets as immutable (one year) and root files as `must-revalidate`, keeping old chunks for visitors on a cached `index.html`; the CloudFront distribution serves HTTP/2 and HTTP/3, and Cloudflare Rocket Loader is told not to touch the module entry script.

- **agy tool surface narrowed to four tools (4705)**: an agy turn no longer sees `schedule`, subagent/swarm or browser tools. agy has no `--tools` flag and `init.tools` is only the CLI registry, so the launch stages an idempotent custom agent definition (`$HOME/.gemini/config/agents/y-agent/agent.md`, sha-verified) whose frontmatter grants `read_file`, `write_file`, `edit_file` and `run_command`, and passes `--agent y-agent` on every launch including resume. Each launch audits `init.agent` and the registry and warns on drift; a staging failure falls back to the default surface instead of failing the turn. `manage_task` is framework-injected and cannot be removed, so the definition asks for foreground commands instead.

- **Voice finalize fast path (4700)**: `voice_store.finalize_parts` now reads the part set with bounded concurrency (HEAD, GET, decrypt and SHA-256 per part, capped at 8), still validating metadata and offsets in index order and re-raising the lowest failing index so error codes stay deterministic, and it reads the owner's key state once per finalize instead of once per part. The transient part cleanup moved beside the response into a daemon thread, so a slow S3 delete no longer sits between the pinned original and the answer; its failure stays silent as before. A fresh commit now returns `data`, the assembled WAV bytes, and backend contract v47 passes it through `voice_finalize_parts`, so the Voice module transcribes in-process without re-reading the object it just wrote. A replay or lost commit race omits `data` and the module falls back to `voice_get_object`, so an older host or a rollback keeps working. Uploaded bytes, transcript path, STT and polish models are unchanged.

- **`--tag` means the trace todo's tag (4651)**: `y chat list --tag` and `y chat search --tag` are now one filter, an exact tag on the todo of the chat's trace (`chat.trace_id == todo_id`), matched by one storage predicate. Chats have no tag authoring surface and `entity_tag` holds no `chat` rows in practice, so the old chat-entity match is gone. Backend contract v45 adds the optional `chat_list` `trace_tag`; v46 makes `tag` mean the same thing and keeps `trace_tag` as an accepted alias for module builds still rollback-reachable. Deploy the v46 host before publishing the chat module.

- **Structured context handoff (4652)**: the `--handoff` budget rises from 1000 to 1500 characters, and a handoff over 1000 must now carry `facts=` and `changed=` (the state a successor cannot re-derive and the old values this phase invalidated). The release CLI help and the machine `[context-handoff-turn]` dispatch spell out the five fields (`done=` / `next=` / `children=` / `facts=` / `changed=`) and the real limit, so a successor gets durable state instead of a vague summary.

- **Host header keeps only the trace id and workdir (4656)**: the web desktop header no longer carries an execution-node picker or a bot switch, and the selection state behind them is gone: the host always uses the default node and sends with no explicit bot, so the backend default applies. File, git, terminal, search and note contexts publish both halves on the default node. Node choice and bot switching remain available through `y chat --on` / `y chat --bot`, and the chat module header still shows the open chat's stored node and bot. Because the live chat module still falls back to the removed picker's stored key for `vm_name`, the host clears that key once on mount so a browser that once chose another node cannot keep sending it invisibly.

- **Post-turn handoff turn inside the gate headroom (4648 P3)**: a normally completed turn whose chat settles at or above `gate - min(20k, 20% of the gate)` now enqueues exactly one machine `[context-handoff-turn]` dispatch back into that chat, so the session can record durable state and hand off instead of silently turning read-only on the next message. A `leader` chat releases its claim (when it holds it) and spawns one successor; any other chat ends with its normal terminal callback. The dispatch goes through the ordinary message path carrying the chat's `work_dir` (so the backend resumes the same session), and the handoff reminder and the 85% notice ride along once. `chat.handoff_dispatch_at` (JSON only, claimed under the chat row lock) keeps it to one per chat and lets a failed append release the claim. The trigger has no upper bound: a chat that overshot the gate in one turn is still inside the acceptance warm window, and a real refusal by the gate releases the marker through the ordinary `ChatReadOnly` path. It never fires for a `manager`/untraced chat, an interrupted or errored turn, or while another chat on the same trace is running (a pending child callback).
- **Proactive handoff before the resume gate (4648)**: the `[context-handoff-reminder]` threshold is now clamped below the chat's resume gate, `min(50% of the window, 200k, gate - headroom)` with headroom = min(20k, 20% of the gate), in both the accepted-message reminder and the reuse advisory. A 1M-window chat whose gate is 100k therefore sees the reminder at 80k instead of never; the gate's own refusal threshold is unchanged. The reuse advisory now also covers a `leader`/`manager` target when the sender is a human or manager dispatch (never a worker callback), and the owner gets one gateway notice per user-facing chat on the first accepted message at 85% of the gate, naming the `y chat --new` handoff command. The notice marker is `chat.handoff_notified_at` (JSON only, claimed under the chat row lock); a notice no channel delivers releases it for the next accepted send. Doc corrections drop the stale 50%-context/50-turn auto-restart claim.

- **Bot Usage over-time read path (4674)**: the 12-month hourly fetch behind the Bot Usage over-time page now builds its payload once, through an explicit-column select in the repository, plain payload dicts in the service and a `UnicodeJSONResponse` that skips FastAPI's encoder, instead of rebuilding all 15 fields per row through the ORM entity, DTO and `jsonable_encoder`. Day totals now fold in one SQL group-by on the local date, with the former Python rollup kept as the fallback when the timezone is not resolvable. Response keys, values, row count and order are unchanged, with no DDL, new index or module change.

### Fixed

- **Diff tabs survive a refresh (4701)**: a diff tab's key (`diff:<path>`) is now the durable record of the tab, so a reload restores it instead of rendering an empty patch or an unknown tab. Each open tab's worktree is persisted beside the workspace in browser-local storage (`diff.workDirs.v1`, pruned to the open tabs and cleared on account switch), which keeps the URL free of view state. `GET /api/git/diff` now returns `available` plus `reason` (`worktree` / `missing` / `no_changes`), and the viewer shows that message when the file or worktree is gone. The new strings ship in both `en` and `zhs`.

- **Expanded markdown reader stays page-centred (4635)**: the expanded reader now reserves the rendered TOC width as a transparent left border inside the article's border-box, so its content box is symmetric about the page centre and expanding or collapsing the TOC no longer moves the column. Below 86rem the desktop TOC degrades to the tablet popover and drops the reserve, so the body keeps its 46rem measure instead of being squeezed; the width transition is disabled while expanded and the compact view keeps its own 64rem breakpoint.

- **Language preference applied at every launch (4664)**: the chat owner's language is now resolved at the kernel launch boundary and applied to every detached backend (`claude_code`, `codex`, `pi`, `agy`, `dsh`): the launch exports `Y_AGENT_LANGUAGE` and prepends a one-line `[y-agent]` directive to the prompt, so new todo fields, replies, awaiting `--note`, notes and dispatch callbacks follow the preference instead of the node's login. A preference read fault falls back to the default and never fails the launch. `y preference get language` prefers the launch snapshot and falls back to the authenticated API read, so the always-loaded rule is also correct on a node whose login is not the chat owner.

- **WeChat outbound window reported honestly (4661)**: the provider accepts a bounded number of sends per `context_token` and the token ages out, both as the same `ret=-2`, so the channel now counts its own sends (`wechat_context.sent_count`, reset by every inbound) and parks a row without a provider call once the allowance is spent (10) or the token is older than 24 hours. A proactive notice that cannot go out now writes no outbox row: `notify_user` returns `deferred` and `y gateway send` tries the user's other bound channel in the same send, failing with `deferred:wechat_window(quota|token_expired|no_context)` only when none delivers. `y wechat send` reports `queued` or `blocked` with the current window instead of a bare success, and `y wechat status` shows the window state, sends used, blocked count, oldest unsent age and last send error. Rows keep `error_code` / `last_error` (`send_blocked:*`, `outbox_stale`, `outbox_evicted`), expire 30 minutes after enqueue instead of being delivered stale, retry with 30 s doubling up to 600 s, and a user's own reply evicts the oldest queued row at the 100-row cap rather than failing the turn. Apply `migration/4661_wechat_window.sql` (additive) before deploying.

- **dsh image references capped at 16 on OpenRouter (4654)**: a dsh turn on the OpenRouter pipe accumulated one image block per retained `read_image` result, and the 17th made the provider reject the whole turn with `Too many file references: 17 exceed the 16-reference limit per request`. The `llm-deepseek` route row now renders `maxImagesPerRequest: 16` with `imageOffloadCountQuantum: 1` (dsh refuses the quantum being above the bound), so its `compaction-image-offload` replaces the oldest occurrences with placeholder text that still names the saved path and retries. The official `api.deepseek.com` route is unchanged; a running turn keeps the old rows and the next launch picks up the fix.

- **Routed providers keep one usage row per model (4727)**: Baseten's `deepseek-ai/DeepSeek-V4.1-Flash-1017-Fast` (and the vendor-less spelling a Claude Code transcript records) and Fireworks' `accounts/fireworks/{routers,models}/deepseek-v4p1-flash-1017[-ultrafast]` path ids now canonicalize to `deepseek/deepseek-v4.1-flash-1017`, matched case-insensitively after the routing-suffix strip and on the Fireworks trailing slug, so the request ledger, the hour/day rollup and the model lists land on one row instead of splitting one set of weights across several and leaving unpriced rows whose `unknown` cost collapsed the model's real spend. A routed request is priced from the serving provider's own fast-tier rates (`PROVIDER_PRICES`, Baseten and Fireworks) before the OpenRouter catalog, so its cost basis is `estimated` rather than missing. Stored historical rows are untouched: the ledger stays insert-only and no backfill is added.

- **RSS fetch failures retry after an hour (4737)**: `RSS_FAIL_COOLDOWN_SECONDS` now defaults to 3600 instead of 86400, so a feed that reached `RSS_FAIL_THRESHOLD` consecutive fetch failures is retried an hour later instead of the next day. The threshold and the environment override are unchanged.

### Removed

## [0.5.37] - 2026-12-06

### Added

- **Trace usage cost overlay (4587)**: `GET /api/trace/usage` and `y todo usage` now show OpenRouter's provider-measured USD cost and request coverage for the chats it saw, queried at read time by chat session. A missing management key, a provider error or a window beyond the 31-day session limit keeps the transcript-only report; nothing is written.

- **X account feeds**: an RSS feed can now follow an X profile through the official X API v2 user timeline (`y rss add --type x https://x.com/<handle>`). Post, list and other non-profile URLs are rejected. Set `X_API_BEARER_TOKEN` to enable it; an empty value skips X feeds.

- **Bot usage ledger (4570)**: every measured LLM request now lands in a durable request-detail ledger (`model_request_usage`) from Claude Code transcripts, Codex/agy turns and inline backends, and a merged hour/day `model_usage_window` feeds the Bot Usage views. OpenRouter Analytics supplies real cost and latency; other sources roll up from the ledger, with cost estimated from the public OpenRouter catalog (`real` / `estimated` / `unknown`). Live shows the current-hour run rate again, window-derived inside y-agent: `GET /api/usage/rate` / `y usage rate [--json]` sum the hour's window rows into RPM/TPM over elapsed minutes (floored at 1), with no relay, credentials, or external call on the read path. Apply `migration/4570_usage_ledger_window.sql` before deploying; it creates the new tables and copies the relay's remaining history.

- **dsh overrides from the agent module (4598)**: the dsh launch patch and its prompt/steer plugins now come from the `agent` module's published overrides bundle, read at each launch from the active `api.zip` in the shared bucket (sha-verified, maintainer-gated, `overrides/*` only, per-owner 60 s cache). A prose or plugin edit is `y module publish agent` and applies at the next launch with no worker redeploy. The host still renders every route row and validates each plugin; when the bundle is unavailable it renders the base patch with no prompt/steer plugins and only the built-in OpenRouter null-cache fallback, and logs one `dsh_overrides_unavailable` warning.

- **dsh image input (4590)**: an image-bearing chat on the dsh tier2 default now works with no routing or manager special case. y-agent stages the image on the node, names each path in the prompt, and the model reads it through dsh's own `read_image` tool; on the OpenRouter route the host also emits `llm-deepseek.models` with the model's `inputModalities` on every launch, because the adapter refuses an uncatalogued model and a resumed session replays its image blocks. The list comes from the new nullable `model_context_window.input_modalities` (OpenRouter `architecture.input_modalities`, NULL reads text-only); apply `migration/4590_model_input_modalities.sql` before deploying, and the daily sync fills existing rows. A turn with images whose model does not declare image fails the launch with one error naming the model. Backend contract v44 adds the optional `image_input` render parameter.

- **dsh tool allowlist (4600)**: a dsh turn now sees exactly `bash`, `edit`, `glob`, `grep`, `read`, `read_image`, `skill` and `write`. The subagent, workflow/job, working-directory, goal, todo and web plugin rows are disabled, and `bash` is narrowed to foreground-only, emitted by the host on every launch for both provider routes and the bundle-less base patch, so a published module bundle cannot widen the surface.

- **Composer file attachments (4642)**: the chat composer can now attach any file, not just images. The bytes go through the existing S3 upload control plane and the message carries up to ten upload ids; the API resolves each one owner-scoped to the node path and puts it in `Message.files`, so an unknown id is a 400 and a still-transferring one a 409 instead of a silently dropped file. File attachments need a direct VM node, and jump nodes reject them like images.

### Changed

- **Explicit bot resolution (4588)**: a new chat no longer applies the `bot_resolution` policy implicitly. Without `--bot` it keeps the worker default (the tier2 `deepseek` bot, dsh preferred and `claude_code` second); a dispatcher that wants the speed route runs the new top-level `y bot resolve` and passes the printed name as `--bot`. Creation paths call no resolution code; only the advisory preview remains. `deepseek-fast` and `deepseek-throughput` are tier2-only name pins (weight 0), so an explicit pin records its declared tier. Image input on the dsh default is unsupported until todo 4590, with no image-specific creation fallback. The policy row is managed with `y bot policy show|set|clear`; an existing legacy policy key is renamed by `migration/4588_rename_bot_resolution_preference.sql`.

- **Bot resolution always names a bot (4593)**: `y bot resolve` and `GET /api/chat/bot-resolution` now always return a bot name — the policy route when one applies, otherwise the default bot — with a new `source` field (`policy`/`default`/`none`); an empty answer remains only for a subscription node and the existing explicit tier/effort/backend and stored-bot guards. Creation paths are unchanged (print-only contract).

- **Two-bot lineage (4594)**: the `bot_resolution` policy row is now exactly `{"default": "deepseek", "fast": "deepseek-fast"}`. `manager` resolves to `fast` and every other class to `default`, at any clock; the DeepSeek peak window, the `speed`/`nitro` route split, `speed_when`, `nitro_for` and the `trace` class are deleted, so `y bot resolve` and `GET /api/chat/bot-resolution` carry `bot`/`source`/`class`/`policy` only. **Schema break, no migration**: the old 5-key row and the legacy `fast`/`fast_for`/`fast_when` row are rejected, which reads as policy off and names `deepseek` for everyone until the 2-key row is written with `y bot policy set --default deepseek --fast deepseek-fast`.

- **README refresh (4525)**: the README now describes the four agent CLI backends (`claude_code`, `codex`, `pi`, `agy`), the channel gateway, the current default setup, and the execution-node choice.

- **Direct OpenRouter path (4570)**: bots talk to their provider directly. `OPENROUTER_API_KEY` is the inference, voice-transcription and balance key, and the new `OPENROUTER_MANAGEMENT_KEY` powers usage analytics (both API and worker). `OpenRouterInferenceApiKey`, `Y_AGENT_RELAY_CREDENTIAL_MODE` and `Y_AGENT_RELAY_ORIGINS` are removed from deployment.

- **Subscription limits (4570)**: the Live snapshot is derived from the latest successful attempt in `subscription_limit_attempt` / `subscription_limit_observation`; the `usage_limits_latest` preference is no longer written.

- **Urgent traces use the fast bot (4643)**: an open todo tagged `urgent` now makes every new chat on that trace resolve to the policy `fast` bot, whatever its class, so the tag alone is the urgency signal. Resolution also runs for an otherwise unclassifiable traced chat, and an unreadable todo reads as not urgent. Existing chats keep their stored bot.

- **dsh effort on OpenRouter (4616)**: an OpenRouter-routed dsh launch now sends the requested effort level as adaptive thinking on each outbound request, instead of leaving the DeepSeek route's disabled thinking in place. The official DeepSeek route keeps dsh's native mapping; an old bundle or invalid level degrades to no thinking, never a 400.

- **dsh session log (4623)**: OpenRouter-routed dsh launches now disable dsh's session-log upload row, which was putting a 48.5 KB copy of the session in an 80.5 KB first-turn body that OpenRouter ignores. The official route keeps it, and resume is unaffected because it replays the local session file.

- **dsh reported turn cost and session affinity (4597)**: on the OpenRouter route the staged usage plugin now sends `x-session-id: <chat_id>` on every Messages request, restoring per-chat prefix-cache affinity, and spools each reported request cost per chat. A dsh closeout writes the turn's reported total with `cost_basis='real'`, apportioned across its steps by billable tokens; a turn with no reported cost keeps the catalog estimate.

- **Deploy configuration guard (4639)**: both deploy paths now refuse to run with an empty `OPENROUTER_API_KEY` or `OPENROUTER_MANAGEMENT_KEY`, which previously landed as empty env vars and broke voice transcription and usage sync silently. The API and worker also log one `config_missing` line per absent required key at cold start without raising, and the reader-less `FETCHER_URL` is dropped.

- **Markdown reader layout (4635)**: an expanded markdown file or entity read now renders as a centred, bounded reading column with a wider table of contents that highlights the section at the reading position, instead of spanning the whole window. It is a host-internal layout signal, so no module or browser-contract change is needed, and the compact view in public and sidebar mounts is unchanged.

### Fixed

- **dsh context window and badge (4601)**: a dsh turn now fills `chat.context_window` from the `model_context_window` row for the model it resolved, so the session UI shows a context badge again. The numerator is the final step's prompt-side counters, an approximation because headless dsh sums retried attempts; the resume gate and handoff reminder stay inert on dsh.

- **Direct OpenRouter prompt cache (4585)**: Claude Code launches on the OpenRouter pipe disable the per-turn attribution block and send the chat id as the sticky `x-session-id`, restoring the byte-stable prompt prefix and per-chat provider stickiness that the removed relay provided. Official DeepSeek and Anthropic launches are unchanged.

- Link downloads get one immediate retry before being counted as a failure, so a transient error no longer marks the link failed or advances its failure count on the first attempt.

- **RSS fetch failure (4539)**: the stage-1 XML upload no longer raises `AttributeError` on every fetch, which previously auto-paused each feed after three consecutive failures.

- **Launch preflight (4529)**: housekeeping failures during a detached launch (reset, stale markers, images, advisory MCP staging scan) now log a warning instead of aborting the launch. Only a surviving stale tmux session still aborts, and errors carry the phase with a clean retry message.

- **X thread order (4553)**: the feed listing keeps one X thread contiguous, root first and replies in post-id order, instead of interleaving threads by time. Reapply `migration/4553_link_thread_order.sql` before deploying, then run `y rss update <id> --reset-x-since` to backfill metadata onto existing rows.

- **dsh through the Cloudflare AI Gateway (4595)**: the OpenRouter null-cache-counter normalization now also recognizes `gateway.ai.cloudflare.com` OpenRouter mounts, so those turns no longer end with `MALFORMED_RESPONSE: invalid cache_read_input_tokens` before producing any text. Other gateway ids and lookalike hosts are untouched.

- **dsh cross-model replay (4599)**: resuming a dsh chat after its bot's model changed no longer fails with `Invalid Anthropic Messages API request`. A host-owned fetch plugin, staged on every launch and in the bundle-less base patch, drops assistant thinking blocks whose signature is missing before sending, and same-model replay bytes are untouched.

- **dsh stream truncation and resume provenance (4618)**: assistant text is held after the last tool boundary and replaced by the lossless `final.text`, cut tool output is marked, and the held text and reasoning survive a Lambda handoff. A dsh closeout writes `dsh_request` provenance from the final observed step counters, so the resume gate sees a real measurement, and the session-title LLM call is disabled on every launch.

- **Day throughput (4614)**: a model usage day row now folds its throughput from the hour rows as an output-token-weighted mean (a plain mean when every hour has zero output, NULL when no hour has a value), instead of keeping the last hour's provider p50. Hour rows keep their reported values.

- **Link batch ids (4630)**: `save_links_batch` now mints ids that are free against every stored row and screens the whole candidate pool in one query, so a rare id collision no longer aborts the entire atomic batch.

- **Chrome sync (4630)**: `y link sync-chrome` now retries a transient batch once and keeps advancing past a failed one, copies the History journal and WAL sidecars, retries a malformed snapshot once, and reports `Synced N of M` with a non-zero exit instead of ending the hourly run silently.

- **agent module dispatch scope (4638)**: a non-maintainer authenticated owner now reads the maintainer's published `agent` overrides bundle when the active version declares `dispatch_scope=authenticated`, after an admission re-check. Owner scoping and every fallback to the host base patch are unchanged.

- **WeChat stale-context sends (4640)**: an outbound notice rejected with `ret=-2` is now queued as `blocked_on_context` instead of failing, so it consumes no retry budget and is delivered after the recipient's next inbound refreshes the token. `-2 invalid arguments` stays an ordinary failure, `-14` still stops the account's poller, and a successful send clears the stale error.

### Removed

- **claude-relay-service runtime (4570)**: the relay credential API / CLI / service, `/api/usage/availability`, `y usage crs-creds`, and the separate daily/hourly usage tables are gone. Usage is measured directly; relay history is imported once by `migration/4570_usage_ledger_window.sql`. The run rate stays, now computed from the stored usage window instead of the relay dashboard.

## [0.5.36] - 2026-11-29

### Added

- Recipients can open one selected shared note or chat, read-only, through `GET /api/todo/shared/item`.

- The todo share icon manages both public links and private recipients. Owners can edit or revoke each share and choose its chats, notes, and links. Reapply `migration/4422_todo_share.sql` before deploying the host.

- **Private todo sharing (4422)**: an owner can grant one todo to one admitted user and choose which related notes, chats, and links travel with it. Recipients get a redacted read-only row; note bodies are sealed snapshots, and a logged-in visit to a public todo share is kept for the Public list. `y todo share|unshare|shares|shared|public`. Apply `migration/4422_todo_share.sql` before deploy.
- **Gateway prompt replies (4406)**: `y gateway send --reply-chat <chat_id>` prefixes the prompt with `/<chat_id>`. Start a Telegram or WeChat reply with that prefix to send it back to the specified chat.
- **Channel bindings (4409)**: `y gateway channels status|bind|unbind` shows which channels are connected, guides setup, and asks for confirmation before disconnecting one. WeChat management remains maintainer-only.
- A five-minute worker sweep hibernates idle EC2 execution nodes after checking
  activity across owners, including jump anchors. It never falls back to a plain stop.

- **Approval-based homepage admission (4396)**: sign-in now requires a per-verified-email admission record instead of an allowlist of existing user rows. A visitor can request access from the landing page with their Google account; the request is recorded once, queues a private Telegram notice to the maintainer, and failed sends are retried. Only the maintainer can list applications and approve one, and every protected API request and bound Telegram action re-checks admission, so an existing user no longer implies approval. `y access list|approve|inventory` manage the same records and print a clear refusal when the caller is not the maintainer.
- **Daily model context window sync**: a daily admin job adds missing `model_context_window` rows for enabled bot models from the OpenRouter catalog without changing existing rows, and reports model IDs the catalog cannot resolve.
- **Resume gate for every agentic backend (4447)**: a resumed `claude_code`, `codex` or `pi` chat is refused only when its trusted final-request measurement is over the limit and strictly older than the warm window. The limit is the bot's own `resume_context_limit`, else `Y_AGENT_RESUME_CONTEXT_LIMIT` (100000, `0` disables); the grace period is `Y_AGENT_RESUME_WARM_WINDOW_SECONDS` (300, `0` disables it). The worker re-checks with its own clock right before launch, so a warm request that ages out while queued is still refused, and unknown or future timestamps never refuse. Codex rollout and Pi turn usage now persist their own occupancy and observation time, and the refusal reason is `resume_context_limit`.
- **Todo open chat (4448)**: opening a todo lands on a chat that can answer. The stored handle is used only while its chat is running or needs attention, or the todo is awaiting; otherwise it falls back to the newest leader chat, then the newest chat. `y todo audit` adds a read-only stale-handle section that prints the `y todo handle` command to repoint one, and the trace detail shows the resolved open chat.
- **Antigravity (agy) backend (4460)**: a bot with backend `agy` runs the Antigravity CLI headlessly on the node's own Google login, with no relay or API key. It streams events, resumes its conversation, and records turn usage. Reasoning effort uses the CLI's own `--effort` flag (low through xhigh; `max` is refused), and image input is rejected.
- **agy usage and limits (4461, 4463, 4465)**: `y usage limits` reads Antigravity's five-hour and weekly windows as a third source beside Claude and Codex. agy turns record usage rows tagged with the backend and roll up as a non-relay `agy` source, so Requests and Tokens count them and an unknown cost shows as unknown instead of `$0.00`. Usage refreshes every five minutes and agy rolls up at turn closeout.
- **Mid-turn steer on Codex and Pi (4476)**: a message sent while the turn runs now adjusts the running turn instead of ending it. Codex runs one `app-server --listen stdio://` per turn behind the stdin pipe and accepts `turn/steer`; Pi runs `--mode rpc` behind the stdin pipe and retires its inputs when it settles. Steer image staging, handoff and teardown use the same paths.
- **Inbound voice on WeChat and Telegram (4484, 4489)**: a voice note from an admitted peer arrives as text: the channel audio is downloaded, decoded to 16 kHz mono PCM16, transcribed through the voice module as that user, and the take lands in their archive. The resulting message records its take and duration, the chat bubble shows a voice control, and one message can carry several takes. Shared and public views stay text-only, and every rejection sends one channel notice.
- **WeChat media and quotes (4477, 4480)**: WeChat peers can send images and files, which reach the model as message images and files under the same 20 MB cap, sanitized names and one notice per rejection; every file type is accepted. A reply or selected quote reaches the model as quoted context, resolved strictly within the same account, peer and user, with media and old quotes shown as explicit placeholders.
- **`/<todo-id>` routing on every channel (4471)**: a leading `/<todo_id>` opens that todo's chat on WeChat as well as Telegram, preferring the todo handle chat and falling back to the latest trace chat. A miss sends an ownership, sharing or closed notice and opens no turn.
- **Unified todo shares (4478)**: public `/t/<share_id>` links and private per-recipient grants now use one table, one selection model, and one sealed note-snapshot path. Apply `migration/4478_todo_share_merge.sql` and `migration/4478_followup_share_selection.sql` before deploy, then the two drop migrations after the public read is smoke-verified.
- **Todo global id (4467)**: every todo gets a globally unique 6-hex `global_id`, and every `--todo` input accepts either the per-user number or the global id. Stored references stay numeric, and shared reads resolve a live `share_id` first, then the granted todo's `global_id`. Apply `migration/4467_todo_global_id.sql` before deploy.
- **Per-user language preference (4492)**: `y preference get|set language` picks `en` (default) or `zh` for stored todo and dispatch text and for agent-authored notices. Existing users and todos stay English until the preference is set.
- **Saved view (4468)**: the open tab, panel selection and file workspace persist per user through user preference and restore on reload.
- **Gateway fallback visibility (4466)**: a send delivered on the non-preferred channel records `fallback_from` with a reason and logs the channel used, so an automatic fallback is never silent.
- **Chinese awaiting notices (4481)**: an awaiting gateway DM now renders as `【进度】<id>` with the caller's Chinese summary, and the watchdog and session-end fault sentences are localized. The manager DM and parent-chat death dispatch stay English.
- **WeChat per-user bot account (4496)**: each admitted user binds their own iLink bot from `y login` (or `y wechat bind`), and every QR scan mints a new bot. One relay bridge polls every active account in one process, with one thread and cursor per account, authenticated by `Y_AGENT_WECHAT_BRIDGE_KEY`; `POST /api/wechat/bridge/accounts` returns the active inventory, and a user never receives their bot token. Unbind and revoke affect only the caller's own peer and account. Apply `migration/4496_wechat_per_user_account.sql` before enabling the multi-account routes.

### Changed

- **Idle-stop schedule default (4407)**: `IdleStopNodesEnabled` now defaults to `ENABLED`. The live five-minute sweep is already on, and the next deploy keeps it on instead of restoring the old disabled default. Set the parameter to `DISABLED` only to pause it.
- **Todo handle chat (4441)**: the awaiting pointer becomes `handle_chat`, the one conversation a todo opens into. It now survives pending, active and awaiting; only completed or deleted clears it. `y todo status <id> awaiting --chat <id>` moves it, an awaiting write without a chat leaves it, and `y todo get` (as `Handle:`) and the list Chat column read it.
- **Codex window for unknown models (4435)**: a model slug the Codex CLI does not know now clones the first bundled catalog template that exists (`gpt-5.2`, then `gpt-5.5`, otherwise the first entry except `codex-auto-review`) and still reports its real `model_context_window`, so those bots keep a usable context badge instead of depending on one template being present. Recognized slugs keep their own prompt.
- **Codex app-server default (4476)**: the worker template sets `Y_CODEX_HARNESS=app-server`, so mid-turn steer is the deployed default. The code default stays `exec`, and `Y_CODEX_HARNESS=exec` (or unset) rolls back.
- **Bot usage reset display (4488)**: each subscription-limit window shows the time until its reset as days and hours (`resets in 2d 5h`), recomputed on refresh, and the cell header shows only `limit reached` or `reset due` instead of repeating the percent.

### Fixed

- **Access notice race (4396)**: an application approved while its notice send is in flight is marked skipped instead of retried, so approval does not leave a pending notification.
- **Tenant key flush**: the key model registers its user foreign-key target before the first flush, so a fresh process such as the one-account migration no longer fails to resolve `tenant_key.user_id`.
- **Worktree name re-add (4450)**: re-adding a worktree name whose row was soft-removed revives that row in place with its original ID and a recreated history entry instead of failing with a 500. An active duplicate still returns 409.
- **Dead stdout reader (4451)**: when the stdout reader of a detached Claude Code turn dies mid-turn, for example because `/tmp` filled up, the turn ends at once with a named error instead of idling until the hard timeout.
- **Detached-turn disk guard**: a launch garbage-collects stale attempts to a 1 GiB budget, refuses to stage below a 500/700 MB free-space floor, cleans Codex homes on the kill path, and reports ENOSPC as an explicit result instead of a vanished tmux session. Cleanup is per-chat lock-authoritative and the launch fails closed when the lock cannot be confirmed.
- **Backend teardown (4472)**: teardown captures each pane's process group and escalates TERM to KILL before reporting the session gone, so an agy turn that ignores SIGHUP cannot outlive it or start beside the next turn. The orphan reaper recognises non-stdin detached wrappers.
- **agy request accounting (4483)**: every agy launch with usable output records a request row, carried across Lambda handoffs and hard timeouts, and Requests are counted from attributed assistant messages so Requests never fall below Turns. Apply `migration/4483_chat_model_activity_requests.sql`.
- **WeChat re-bind (4490)**: a non-maintainer QR start sends the active account's existing bot token so the provider re-attaches that bot instead of minting a new one. The token is never logged.
- **Shared todo reads (4467)**: shared chat projections drop empty assistant stubs, `y todo shared open` takes `--summary`/`--full`, and shared note and chat reads move to `y note list|get --share` and `y chat list|get --share`.
- **Codex app-server hardening (4476)**: the staged private `CODEX_HOME` is exported into the launch so approval and sandbox isolation apply, steer responses and item completions share one lock, a cancellation keeps its terminal event, and a stale resumed usage notification is ignored.

### Removed

## [0.5.35] - 2026-11-22

### Added

- **Dormant tenant encryption**: classified columns and blobs can be sealed with AES-256-GCM under a per-tenant data key wrapped by a server-held 32-byte master key, so no customer-managed KMS key or paid key service is created. The master key resolves from the environment, then a private file outside the checkout, then an explicitly named SSM parameter (production `/y-agent/tenant/master-key`); a present but invalid source fails closed instead of fallthrough, and an untargeted process stays dormant rather than reading SSM. Key rows are re-read on every encrypted read, and voice parts are sealed too. `y tenant-encryption status` reports `master_key_configured` and the current `master_key_id` without key bytes. It is inactive: existing accounts stay plaintext, the API enable operation stays refused, and no tenant can be enabled until the owner-scoped read gate lands.
- **Detail-only modules (4360)**: browser contract v33 accepts a module with a detail view and no sidebar panel. Its activity-bar entry opens a tab, and saved sidebar selections fall back when the panel is unavailable.
- **Pi backend (4357)**: `pi` runs pi.dev in detached sessions, resumes its own session, streams tool/text events, and ends the turn on steer. Completion waits for retries to settle. Host contract v38 accepts up to three bot connection entries; provider credentials stay off argv.

- **Codex backend (4304)**: a bot with backend `codex` runs `codex exec` on the chat's node, streams Bash and file-change tool calls into the chat, and resumes its Codex thread on the next turn. A message sent mid-run ends that turn and is answered on the same thread, the same way a Claude Code steer adjusts course without waiting. The bot must set a relay `base_url` and `api_key`. Claude Code chats are unchanged.
- **Namespaced agents publishing (4235, 4240, 4250)**: `y skills check|export|publish` builds an agents tree from `~/.agents` by composing the registered namespace chain. `work` reads namespace module rules and fails closed when the module is unavailable, and publish stays dry-run unless `--run` is passed. `private/` is the reserved overlay directory, and a stale `local/` reference fails closed.
- **Chat list execution target (4246)**: chat list rows carry `execution_target` (backend contract v34), so the sidebar can badge the node without opening the chat. An empty value means the default node.
- **Dispatch prefix metadata**: a leading dispatch, trace or routine prefix renders in the badge row and its raw bracket line is hidden, falling back to the raw text when the prefix is malformed or partial.
- **Todo completion SLA (4279)**: a non-pinned todo gets a completion date, defaulting to 3 days for high, 7 for medium or unset, and 14 for low, never more than 14 days out. Pinning clears the promise. `y todo renew` sets a fresh date, `y todo audit` and the daily digest list overdue and due-today items, and the list can filter overdue work and sort by the due date.
- **File attachments (4283)**: a private Telegram document is stored and shown on the message as a file chip, the same way images are. Clicking the chip opens the host File tab instead of downloading the bytes. Oversize, executable, failed, and jump-node files are rejected with a Telegram reply.
- **Chunked voice upload (4275)**: a voice take uploads as ordered PCM or WAV parts and finalizes into one WAV (host contract v35). Settings can pick a microphone for the voice composer; choosing Default clears the saved input, and the picker does not ask for microphone permission.
- **Command palette modules (4285)**: Ctrl+P lists open tabs and modules that are not already open. Choosing a module opens it, typing filters both, and Enter on an empty list still searches files.
- **Per-chat launch environment (4307)**: `y chat --new --env KEY=VALUE` sets environment variables for a new chat (repeat the flag for more than one). They are stored with the chat and reused on later Claude Code and Codex launches. Sending `--env` to an existing chat, or combining it with `--chat-id`, `-i` or `--at`, is rejected. Reserved runtime and credential keys (`PATH`, `HOME`, `TMPDIR`, and names starting with `Y_`, `OPENAI_`, `ANTHROPIC_`, `CLAUDE_` or `_CLAUDE_`) are refused. This routes the process environment; it is not a sandbox or a place for secrets. Inline backends are unchanged.
- **Codex turn usage (4318)**: a successful Codex turn records one usage row and shows it as turn-level trace usage. The chat context badge uses the `model_context_window` row for that exact model. A model with no row leaves the window unset, and a failed lookup keeps the stored window. Interrupted or failed turns without completion usage are not recorded.
- **Link list dates and JSON**: `y link list` prints `[YYYY-MM-DD HH:MM]` in the configured timezone instead of a bare time, so visits from different days are distinguishable. `--json` prints the raw `/api/link/list` payload as one JSON line (`timestamp` stays epoch milliseconds).

### Changed

- **Node namespace field**: the node field, API and CLI rename `data_scope` to `namespace`. `personal` and `work` are rejected instead of aliased, and an empty value or `default` means the personal tree.
- **Publication commands (4248)**: release-grant messages print one human-readable line without waiter, event, claim or generation identifiers; the preflight and schema check accept a commit range and skip the endpoint proof for non-schema changes; `y module publish` defaults the slug from the current directory, the source SHA from HEAD and the description from the HEAD subject, keeping the live-tip and clean-input checks.
- **Chat wording for traces (4287)**: user-facing trace labels, including the todo detail section, say Chat, and that section uses the chat module icon. Internal names, routes, and flags stay the same.
- **Protocol base URL (4334)**: relay (`cr_` key), DeepSeek and OpenRouter ignore a stored path and use the mount for that provider and backend. An unknown host is left unchanged, and no bot row is rewritten.
- **Same-backend continuations (4328)**: a later turn stays on the chat's stored backend. A bot on another backend, or a stored bot that now resolves to another backend, is rejected with 409 before the message is written. The error names the chat, both backends, and the two remedies: start a new chat, or pick a bot that stays on the stored backend. A running chat still accepts a steer. When the stored bot is gone and nobody named a replacement, a substitute is drawn only from that chat's own backend pool.
- **Link content on S3 (4325)**: link bodies and summaries under `lifelog/link/` are read from S3, and only the API writes them. `y link fetch` uploads the object and no longer writes a local content file. A missing object comes back empty, an S3 failure returns 503 with no VM fallback, and other keys still read from the VM.
- **Codex exam isolation (4317)**: a launch whose environment sets `CODEX_ISOLATION=exam` omits `--ignore-user-config` and `--dangerously-bypass-approvals-and-sandbox`, so the exam reads its per-run `CODEX_HOME`. Any other value keeps those flags.

### Fixed

- **Chat route ownership (4371)**: chat stop, messages, read and share routes check that the caller owns the chat, and bot and VM lookups no longer fall back to a default user. An unowned chat or unresolvable configuration fails with an explicit error instead of using another account's settings.
- **Tab icon**: the browser tab icon follows the page theme from the first paint. The light and dark marks are separate static files because browsers ignore a color query inside an SVG favicon.
- **Public todo chat frame (4363)**: public todo shares use the same collapsible Chat section as internal detail, with the waterfall inside it; participant rows and Context actions remain private.
- **Explicit bot pin admission (4252)**: an explicitly named bot that is unknown, disabled or outside the requested tier is rejected with a 400 before any image upload, chat write or enqueue, instead of failing later in the worker.
- **Canonical tags (4277)**: adding tags checks the whole batch against the existing vocabulary before any write. New tag names are flat lowercase words with hyphens, at most 40 characters, and a new name of 20 or more characters with no hyphen needs an explicit acknowledgement.
- **Awaiting during a machine wait (4278)**: an active todo with a live machine wait still moves to awaiting when the only remaining work is an idle chat waiting on the user. The newest such chat is the pointer.
- **Sign-in and empty shares (4286)**: Google Identity Services initializes once per page, and a trace with no share returns an empty 200 instead of a 404.
- **Date filters without Fava (4288)**: shared relative date parsing no longer depends on Fava internals, so a Fava upgrade cannot break CLI startup or time filters. The previous range grammar is unchanged.
- **Codex startup errors (4326)**: a Codex turn that ends with no result now includes the exit status and a short stderr excerpt, with credential-shaped text redacted. Before resuming, an archived rollout is restored into the launch's `CODEX_HOME` when available, without overwriting an existing rollout. If resume is refused because that thread has no rollout, the same input runs once more as a fresh turn, and the transcript notes that native continuity was lost. A second refusal does not retry.
- **Diff tab refresh**: refreshing a diff tab now remounts its viewer and refetches `/api/git/diff` with HTTP caching disabled, instead of spinning with no request. A special tab with no refresh registry still gets its nonce bumped.

### Removed

- **Electron desktop client (4245)**: removed the unused Electron desktop client source and build files.

## [0.5.34] - 2026-11-08

### Added

- **Persistent todo conversation (4185)**: `y todo handle <todo_id> --chat <chat_id>` sets the conversation opened with a todo, and Todo detail exposes it as a "Talk to" link. The pointer survives status changes and replies, clearing only on completion or deletion; without a valid pointer, opening falls back to the coordinator or newest chat.
- **Voice object storage (4165)**: backend contract v30 adds owner- and maintainer-bound voice put/get/delete over the private S3 bucket, with RIFF/WAVE, size, duration and checksum validation and pinned-version reads. Deployments pass a separate API-only `OPENROUTER_INFERENCE_API_KEY` so voice inference does not share the management key.
- **RSS moved article URLs (4163)**: a new feed URL that matches an existing same-host, same-slug link only on a redirect or an equal title and published time moves the existing URL instead of inserting a duplicate.
- **Publication grant recovery (4168)**: a two-minute worker schedule retries a pending release-grant wakeup instead of relying on the single post-commit delivery.
- **Execution nodes (4204)**: `y node list|add|show|enable|disable` manages owner-scoped `vm_config` nodes. `y chat --on <name>` starts a chat on a registered node through the existing EC2 SSH anchor, keeping the same chat interface and a sticky target. Generic file/git/terminal commands remain on the default node.
- **Code block copy (4198)**: every non-artifact fenced code block has a Copy button in its upper-right corner, copying the raw parsed code. It shows on hover and focus and stays visible on touch pointers.
- **Publish schema preflight (4218)**: `y dev commit` runs `scripts/preflight-publish` from the worktree before pushing, and a non-zero exit refuses the push. This repository's wrapper runs `scripts/schema_check.py`, which compares ORM columns against the production catalog. Repositories without the file are unaffected.
- **Per-node Claude auth mode**: `vm_config.auth_mode` chooses how a node authenticates. `relay` injects the bot relay environment, while `subscription` strips `ANTHROPIC_BASE_URL`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_API_KEY` and the assume-first-party flag so the node uses its own Claude login. `y node add|list|show` expose the field.

### Changed

- **Same-phase chat worker (4159)**: a role-free dispatch carrying a trace, work directory and a `<phase> phase` token now delivers into the existing same-phase worker rather than creating a second chat. `--new` (or the hidden `--fresh` alias) forces a new chat.
- **`y todo hold` (4207)**: `y todo hold` is the canonical command for declaring a bounded machine wait on an active todo. `y todo wait` remains a hidden alias with identical behavior.
- **Auth-mode-aware bot pools**: a subscription execution node draws only bots with a `subscription_weight`, and `bot_config.subscription_tiers` sets a per-tier weight map shaped like relay tiers. A zero-weight bot is never drawn automatically, even as the sole candidate, while an explicit pin still selects it. `sub_ref_bot_name` lets a pointer bot resolve its relay target on relay nodes and its subscription target on subscription nodes; an unset value falls back to the tier2 subscription pool and a dangling target fails closed.

### Fixed

- **Shared node workspaces (4204)**: workspace lookup now selects only the owner's default node, so nodes can share a filesystem path without ambiguous routing. A separately applied migration removes the legacy per-owner workspace uniqueness constraint; node-name uniqueness remains intact.
- **RSS item relabeling (4163)**: a browser visit is reused for an RSS link only when it is already an `rss` activity, so a plain visit stays a visit and the RSS row is inserted beside it.
- **Context handoff reuse warning (4211)**: reusing an existing chat now returns a handoff state, and when that chat is over the threshold the CLI prints the prompt tokens, usage ratio and a `--new` recommendation while still accepting the message. Handoff checks read measured prompt tokens, and the reminder is placed after any trace metadata.
- **ToolSearch allowlist (4197)**: `ToolSearch` stays in the fixed Claude Code tool allowlist, so OpenRouter-backed relay models no longer receive a deferred tool placeholder that fails with HTTP 400.
- **Restored tab labels (4201)**: a restored `ui:` tab uses the cached module label while the enabled-module list is still resolving, instead of falling back to the slug.
- **Restored Food tabs (4203)**: open, active and preview tabs pointing at `ui:eat` migrate to `ui:food` once Food is enabled. A module list that only has `eat` is left unchanged.
- **Pruned session restore (4226)**: resuming a pruned session now looks it up by id under `lifelog/sessions/claude-code/projects` and keeps the archived project directory name, instead of reading the removed `assets/claude-code` path. Jump nodes stay a no-op.

### Removed

- **Skill registry (4234)**: the skill publish registry is withdrawn before release: its `y skill publish|list|show|status|install|upgrade|rollback|uninstall` CLI, `/api/skill/*` routes, skill/version/install storage and the per-launch `CLAUDE_CONFIG_DIR` overlay are removed. Node launches read the `~/.agents` tree directly, which a one-way sync publisher maintains; the three registry tables are dropped only after explicit confirmation.
- **Bounded Mac browser jobs and Machines panel (4204)**: removed `y remote-job`, `/api/remote-jobs`, their runner, supervisor and storage implementation, and the UI-only Machine module's authoring source. Deleting the deployed module is the final step of that retirement. Legacy queue deliveries are logged and dropped for one release; the `remote_job` and `execution_target` tables and their data remain untouched. Mac chats now require a registered `vm_config` row instead of the transitional environment fallback.

## [0.5.33] - 2026-11-01

### Added

- **Hyphenated module imports (4143)**: published Python package names replace slug hyphens with underscores, supporting `family-finance` without changing its public slug.
- **Todo detail trace section (4154)**: the authenticated Todo detail now wraps its waterfall and participant chat rows in a collapsible `Trace (N)` frame that matches the neighboring sections. Chat rows use the right sidebar's two-line hierarchy (badges and Context above the title and segment-end time), sort newest first, and pin only the newest leader row on top. Public trace shares keep the bare waterfall.

### Changed

- **Family Finance replacement (4143)**: removed the Household CLI/API aliases. Each entry point resolves only its own source or module; after source replacement `y household` is unknown, and the retained disabled Household module returns HTTP 403 rather than forwarding to Family Finance.
- **Over Time model filter (4146)**: a non-empty Filter models query now narrows the whole Over-time section (chart, averages strip, heatmap or hourly grid, and history table) to one model set, so the surfaces cannot disagree. An empty query leaves every surface unfiltered, a legend click still isolates only the chart, and Usage Live stays outside the filter.
- **Bot Usage account balance credentials (4151)**: deployment now passes `OPENROUTER_API_KEY` and `DEEPSEEK_API_KEY` to the API Lambda (NoEcho SAM parameters) so Bot Usage Live can read remaining account credit. A missing key reports `not_configured` instead of a zero balance.

### Fixed

- **CLI without pymupdf**: a missing `pymupdf` no longer crashes every `y` command. PDF parse imports it only when used, and the dependency stays in the 1.x range.
- **Todo detail history (4026)**: todo detail history is newest first, including on public shares. Stored history and other todo lists are unchanged.
- **Todo detail related links (4153)**: trace payloads resolve link relations by activity id, so a todo's associated links appear in both the detail section and the new right-sidebar Links category. Rows with an activity id open the Link module detail; public shares and rows without one stay external links.

### Removed

- **Provider service health (4157)**: the Anthropic Statuspage webhook receiver, its worker reconciliation schedule, the `provider_status_*` tables, and the bot host-contract queries are retired.

## [0.5.32] - 2026-10-25

### Added

- **Session context analysis (3844)**: local transcript context analyzer, `chat_context_*` storage, `POST/GET /api/usage/context` ingest and read API, a run-end ingest trigger in the worker, and TraceView participants linking to chat Context.
- **Tablet composer newline (3860)**: Return inserts a newline in the fallback chat composer on tablets. Send stays one line tall, vertically centered, at the far right of the input row (including on a phone).
- **Module SVG sidebar icons (3861)**: `module.json` `icon` may be a `ui/*.svg` path. Publish validates and stores the normalized SVG; the activity bar renders it sanitized. Host contract v27.
- **Landing tour (3864)**: the logged-out landing is an anatomy-style tour ("dispatch anywhere, all data linked"), in English.
- **Todo list sort (3867)**: todo list accepts `sort` (`todo_id`, `priority`, `updated_at`) and `order` (`asc` or `desc`) over the full filtered result. Pinned rows stay first.
- **Files tree reveal (3906)**: clicking a directory path reveals that path in the Files tree (`file.reveal`).
- **Photo decode and original downloads (3879)**: the API decodes photo bytes within bounds. Original attachment downloads are signed with safe filenames.

### Changed

- **Todo detail header (3859)**: single-row header with id, copy, and share as an icon button.
- **Activity bar shortcuts are opt-in (3869)**: left-rail module icons show only when pinned. Nothing is pinned by default; Modules stays on the rail so recovery does not depend on a pin. The previous hidden-slug list is no longer read.
- **`y email` is module-owned (3866)**: the email CLI group moved out of the host into the email module. `y email` commands are unchanged.
- **RSS stored body (3900)**: a link download prefers a usable feed-embedded body and falls back to fetching the page. Content already stored is left as-is.
- **Markdown metadata card (3884)**: shared through host contract v28.
- **Chat presenters (3892)**: host contract v29 and v30 share the chat message, Markdown body (article column and TOC), turn list, and process summary across public and authenticated views. TOC and chat text sizes stay visible inside module scopes.
- **Module publish gate (3886)**: `y module publish` requires `--source-sha` and runs only when the canonical checkout HEAD matches the live `origin/main` tip.
- **`y dev` is module-owned (3941)**: the dev CLI group moved out of the host into the Dev module. Active worktree lists with no limit return every active row (removed and all still default to 50; a nonpositive limit is rejected). Host contract v26 adds owner-bound `dev_worktree_*` reads. Compatibility `/api/dev-worktree/*` routes, worktree storage, and the release kernel stay on the host.

### Fixed

- **Manager restart tier (3982)**: restarting the manager session no longer pins `tier1`. It uses default bot tier resolution.
- **SSH keepalive and chat stop (3976)**: long-lived SSH clients send a 30-second keepalive so an idle timeout does not drop the tail during a silent model turn. Stopping a chat confirms the session is gone before reporting stopped; `y chat stop` prints "Stopped" only when teardown is confirmed.
- **Mobile sidebars (3960)**: below 768px, content sidebars fill the viewport and dismiss without a backdrop. Saved desktop widths and the layout at 768px and above stay as they are.
- **`y dev release` errors (3855)**: API error bodies are surfaced instead of a `KeyError`.
- **Link URL association (3907)**: associating a URL no longer attaches another link's activity. `y assoc link` echoes the attached activity id. The link list collapses only repeat visits to the same activity URL within five minutes, so query-distinct pages that share a base URL or title stay visible.
- **Page extraction (3889)**: structured extraction keeps body text that lives in `div` / `br` markup.
- **Browser cookie sync (3896)**: export pins a browser profile (Chromium defaults to Default), writes the jar without a network request, and reports expiry from sign-in cookies instead of short-lived tracking cookies.

### Removed

- **Public `/docs` (3864)**: the logged-out docs site, its build, and its routes are gone (`/docs` redirects to `/`). Maintainer runbooks and `docs/prd` stay.

## [0.5.31] - 2026-10-11

### Added

- **Private photo objects and module tag carriers (3838)**: host contract v23 adds owner-bound private photo primitives (presigned upload, version pinning, batch signed reads, cleanup), `published_module_json`, and module-declared tag carriers. The web host resolves module `openRecord` intents and carrier tag navigation.

### Changed

### Fixed

### Removed

## [0.5.30] - 2026-10-04

### Added
- **Reminder and routine module host support (3708)**: browser contract v20 adds `bell` and `clock` icon keys and the `chat.setRoutineFilter` command. The built-in Reminders and Routines panels are retired; persisted `reminder` and `routine` sidebar keys move to `artifact:reminder` and `artifact:routine`.
- **Module full view command (3816)**: `module.openView` host command opens a module's full view.
- **Exact chat id search (3810)**: chat list search matches an exact chat id; the trigram index is documented.

### Changed
- **Usage request upload is set-based (3805)**: `POST /api/usage/requests` writes a batch in a few statements instead of three database round trips per row. Accept, conflict, and merge results are unchanged.
- **Link TLDR uses the inline bot (3789)**: `POST /api/link/tldr` reads the `inline` bot config (same bot as `POST /api/inline` and English refine) instead of a separate `tldr` bot. Prompt, timeout, and token cap stay on the endpoint.
- **Host and SDK design package 0.4.0 (3695)**: vendored `@y/design` moves from 0.2.0 through 0.3.0 (Combobox) to 0.4.0 (`freeText` Combobox). The host Tailwind scan includes `dist/combobox.js`.
- **Faster list reads (3808, 3818, 3822)**: module list batches active version reads, API Server-Timing is snapshotted with duplicate tool arguments dropped, and selective todo list flags fold into the query with prewarmed shapes.

### Fixed
- **Turn process cleanup (3819)**: agent releases turn processes and reaps orphan wrappers.
- **Usage reset times (3812)**: Claude reset times are parsed in their printed timezone.

### Removed

## [0.5.29] - 2026-09-27

### Added
- **Generic tab refresh (3674, 3680)**: every module detail tab gets the centre-tab refresh control unconditionally. The host revalidates every SWR key that tab subscribes to, then remounts that tab's subtree, so refresh works in every internal view with no module opt-in. `@y/host` browser contract v18 adds `useTabDirty(dirty)` to confirm before a refresh discards a draft (cancelling starts neither stage); the v17 `useTabRefresh` registration is now a no-op kept for rollback-reachable module versions. Contract v19 extends the same control to left-sidebar panels: built-in panels revalidate only (pagination, filters, and open forms stay), and a module panel gets a refresh control on its existing Open-full-view row.
- **Per-user activity-bar visibility (3676)**: hide or show modules on the left rail without disabling them or changing order; a Modules recovery action stays in the account menu. Browser contract v16.
- **Registered chat wakeups (3655)**: `y chat --at` schedules a durable, owner-scoped message to an existing traced chat; pending wakeups count as watchdog liveness evidence until delivery or the grace deadline.
- **Telegram reply context (3648)**: inbound replies and selected quotes include the referenced message as a blockquote for the agent.
- **Food diary module icon (3659)**: the module catalog supports a utensils icon.
- **Shared design package in SDK builds (3657)**: host and module builds inline the vendored `@y/design` package.
- **Visibility-triggered chat images (3612)**: message attachments and
  markdown images in a chat transcript start loading only on positive
  overlap with the chat scrollport (`@y/host` contract v15:
  `ChatImageScope`, `ChatImage`, `ChatMessageImages`). Preview no longer
  prefetches neighbors; PNG export waits for deferred local images.
- **Awaiting as a first-class todo status (3506)**: `awaiting` transitions
  (owner-locked liveness/fault claims, human-reply auto-resume in the accept
  transaction) now live directly on todo status, with host list/detail
  projections, open-work filters, and a cyan status badge.
- **Opt-in compact tool-output snapshots (3515)**: `GET /api/chat/messages`
  and `/messages/snapshot` accept `tool_content_limit=<n>` to truncate large
  `role="tool"` results, with a new `GET /api/chat/messages/content` route to
  fetch the full result for one `tool_call_id` on demand; `y chat --wait`
  polls at a 4096-char limit and resolves a truncated last tool message in
  full before printing.
- **Atomic publication ownership and authorized waiter queue (3493)**: one
  persistent release slot per canonical repository serializes publication across
  worktrees. Authorized coordinators can acquire or enter a durable FIFO, with
  idempotent wakeups, ownership handoff/delegation, and worker recovery.
- **Todo awaiting inbox and trace liveness (3458, 3484, 3495)**: atomic
  awaiting-state transitions (`question` / `review` / `external`), bounded runtime
  recovery, owner-safe death delivery, new CLI/API filters, host detail badges,
  explicit review-wait reset on resumed work, and concise owner Telegram notices
  when a todo newly needs a question answered or review. The scheduled watchdog
  stays disabled pending rollout gates.
- **Todo auto-unpin on status change (3464)**: any status transition now
  clears a todo's pinned flag automatically.
- **Sandboxed HTML note previews (3406)**: shared notes with `.html`/`.htm`
  `content_key` render through a host-owned `HtmlPreview` leaf
  (`sandbox=allow-scripts` only, dvh viewport sizing, scoped client-side
  title/og metadata), exported via browser contract v13.
- **Client-timezone usage range resolution (3346)**: `GET /api/usage/range`
  resolves time range bounds using the caller's timezone.
- **Vocabulary-aware tag rename and delete (contract 16)**: tag rename now
  respects the owner-scoped vocabulary, empty-only vocabulary entries can be
  deleted, and vocabulary writers share a transaction-scoped PostgreSQL owner
  advisory lock.
- **Touch drag to reorder file tabs (3396)**: long-press a `FileViewer` tab on
  touch devices to drag and reorder it, matching desktop drag-and-drop.
- **`tag_get` note rows carry `created_at` (3387)**: backend module host
  contract bumped to v15 so modules can read a tag's note creation time.

### Changed
- **Awaiting notice heading (3645)**: todo notices use a concise single-line heading.
- **Trace liveness detection (3641, 3677)**: a trace that already has chats is idle as soon as live machine evidence is gone; zero-chat traces still wait out the 24-hour backstop.
- **Faster VM wake and trace reads (3616, 3626, 3627)**: concurrent VM wake requests share one stale-wake prelude, cold-wake polling is reduced, no-wake module execution is available, and authenticated trace reads omit unused message bodies.
- **Todo await/resume unified into status (3514)**: every explicit
  source/target status transition is now legal through the single
  `update_status` writer; the dedicated `await_todo`/`resume_todo` wrappers,
  the `/api/todo/await` + `/api/todo/resume` routes, and the `y todo
  await`/`y todo resume` CLI commands were removed in favor of `y todo
  status <id> awaiting|active`.
- **Telegram delivery retired to manager-DM only (3468)**: dropped the forum
  group and per-topic `tg_topic` binding surface; only the manager-topic
  session gets automatic Telegram delivery (final replies, pre-run mirrors,
  immediate image attachments).

### Fixed
- **Grok usage attribution (3662)**: grok-4.7 chat activity is attributed to its relay usage ID.
- **Live context accounting (3660)**: context usage derives from the latest complete request rather than incomplete stream data.
- **Messages during turn closeout (3643)**: user messages accepted while a turn finishes are delivered instead of being stranded.
- **Awaiting notices drop the reply-in-chat hint (3506)**: fault and
  awaiting notice text no longer tells the owner to answer inside a chat
  that may already be dead.
- **Completed worker turns no longer replay (3496)**: detached process recovery
  preserves completed-turn state so a finished user message is not run again.
- **CLI surfaces API error detail instead of traceback (3467)**: `api_request`
  now raises with the response's `detail` (or truncated body) instead of a
  bare `HTTPStatusError`; awaiting-field rejection messages were also
  sharpened.
- **Telegram image uploads sent as explicit bytes on Lambda (3474)**: fixes
  image delivery failing under the Lambda runtime.
- **Upload duration units (3445)**: advertised POST expiry, worker leases,
  recovery/abandonment, and active discovery now use millisecond timestamps
  matching stored Unix times. API status no longer invents a `failed` job
  while the browser is still uploading.
- **Front-matter parsing guarded to markdown files (3408)**: `y note import` /
  `y entity import` only attempt front-matter parsing on markdown files,
  avoiding spurious parse attempts on other file types.
- **Todo detail ID copy feedback (3390)**: copying a todo ID from
  `TraceView` now shows visible copy confirmation.

### Removed

## [0.5.28] - 2026-09-06

### Added
- **English panel Refine tab (3345)**: type or paste a sentence in the English
  panel Refine sub-tab; `POST /api/english/refine` uses the `inline` bot and
  writes a changed result into `english_correction` (`chat_id="refine"`). Already
  natural text is returned without a new row.
- **Client-timezone date ranges (3346)**: time filters and usage endpoints take an
  optional `tz` so calendar days are interpreted in the caller's zone. LinkList
  sends the browser timezone; ReminderList submits UTC instants.
- **`y pdf export` alias for markdown-to-PDF export (3371)**: host alias that
  lazily resolves the same file-module command as `y file export-pdf`; the SDK
  runtime gained renderer dependencies and `api_request` a timeout parameter.
- **`tag_get` todo rows carry `created_at` (3384)**: backend module host contract
  bumped to v14 so modules can sort/filter tag results by creation time.

### Changed

### Fixed

### Removed

## [0.5.27] - 2026-08-30

### Added
- **English vocabulary scan-and-mark (2903)**: host-owned `english_word` inventory of
  a frequency-ranked top-10k list. `y english vocab seed` inserts per-user rows;
  scan-and-mark (`unseen` / `known` / `unknown`) lives in the English panel
  Vocabulary sub-tab and `y english vocab` (`seed` / `list` / `mark` / `stats`).
  Tiers 3k/5k/10k are derived from rank.
- **Tablet file-search button (3330)**: the desktop header cluster shows a
  touch-only Ctrl+P search control on coarse pointers, so file search is reachable
  on tablets without a keyboard.
- **Per-event calendar timezone (3320)**: calendar events store and accept an
  explicit timezone in storage, API, and CLI, so timed events are not forced
  through a single implicit zone.
- **Maximize-center header toggle (3317)**: the desktop header bar (and demo shell)
  gains a linked maximize-center control that hides the side and bottom chrome in
  one click.
- **Owner-scoped tag vocabulary (3290)**: the host persists each owner's canonical
  tag vocabulary and exposes `tag_create_vocabulary`, allowing modules to validate
  and create vocabulary entries without depending solely on active tag carriers.
- **Shared tag chip editor (3285)**: browser contract v12 exports `TagsEditor` on
  `@y/host` so the file-module note surface and host todo detail share one chip
  implementation. Passing `suggestions` opens a filtered keyboard/mouse
  autocomplete; `allowNew={false}` (used by both surfaces) rejects values outside
  that vocabulary.
- **Email module host prerequisites (3270)**: browser contract v11 adds the `mail`
  icon and exports `sanitizeEmailHtml` on `@y/host` so the forthcoming email UI
  module can sanitize HTML without bundling DOMPurify. An additive `openEmailThread`
  helper is present but unused until the host entry points switch.
- **Provider service health (3266)**: host-owned Anthropic Statuspage ingestion now
  accepts a secret-protected, redacted webhook receipt and reconciles official current
  and recent incident data for the Bot Provider view. Setup remains manual and the
  status is explicitly upstream-reported rather than y-agent availability. Webhook
  receipts now persist on PostgreSQL (`RETURNING` instead of `rowcount`), and Uvicorn
  access logs redact the opaque webhook path.

### Changed
- **Per-tab file navigation history (3288)**: File workspace tabs now retain their
  own back/forward path history, so navigation in one tab does not replace another
  tab's context.
- **Email thread tag carrier (3292)**: email tags are stored and resolved at the
  thread level rather than on individual messages, keeping a conversation's tags
  consistent across its messages.

### Fixed
- **Theme reconciliation on failed preference reads (3298)**: a failed or offline
  account-preference read is now treated as unknown rather than confirmed absence,
  so the web UI no longer resets to the default theme when the server read
  errors.

### Removed

## [0.5.26] - 2026-08-23

### Added
- **xAI web and X search bots (3206)**: `grok-web` and `grok-x` provide one-shot,
  source-grounded searches through xAI's native Responses API, return URL citations
  as message links, and can be explicitly selected like other model bots.
- **API latency monitoring (3211)**: a privacy-safe outer ASGI middleware captures
  bounded API-attempt telemetry, including streaming duration and resolved module
  routes. Worker rollups retain hourly and daily aggregates for the maintainer-only
  monitor module, which now has a distinct activity icon in the host panel catalog.
- **Coordinated tag rename capability (3219)**: the host now offers plan-and-apply
  rename operations that update supported tag carriers together while preserving
  validation and collision handling.
- **Preference compare-and-set (3200)**: user preferences support conditional writes
  for concurrency-safe UI state updates.

### Changed
- **Local Source typography (3236)**: the web app keeps a monospace body while
  preferring locally installed Source Sans and Source Han Sans faces, with explicit
  platform-appropriate fallbacks and matching SDK theme tokens.
- **Persisted usage-limit snapshot (3226)**: ordinary `GET /api/usage/limits` reads
  now come from a worker-refreshed snapshot instead of an on-request SSH scrape,
  with explicit `?refresh=true` retries sharing the same guarded refresh path. The
  scheduled sweep is owner-scoped to users with their own default VM config and
  bounded with concurrency, per-attempt, and run budgets so one slow user cannot
  starve the rest.
- **Monitor route filters in SQL (3226)**: API latency detail queries push route and
  attribute filters into repository selects instead of filtering loaded rows in
  Python.
- **Batched tag carrier hydration (3226)**: tag lookup hydrates carriers in one
  batch per entity type, removing the per-row resolver N+1.
- **Single public demo route (3158)**: demos now use one `/demo` full-shell route,
  simplifying the public demo surface and its module integration contract.

### Fixed
- **Platform-aware file-tab closing shortcut (3237)**: Apple platforms keep the
  original Cmd/Ctrl+W close-tab binding (labelled ⌘W); other platforms use Alt+W
  so Ctrl+W stays with the browser, without intercepting ordinary close-window
  shortcuts or a modifier-key repeat.
- **Repeated CLI tag options (3245)**: `-t/--tags` now unions every occurrence
  (including comma-separated lists) instead of silently keeping only the last
  value on `y todo add/update` and `y english add`.
- **SSE streams skipped by latency telemetry (3224)**: long-lived chat SSE responses
  are excluded from API latency capture so streaming duration does not inflate
  monitor histograms.
- **Durable API latency rollups (3211)**: collection start and last-run markers are
  protected by a pipeline lock, avoiding duplicate work and preserving rollup progress
  across worker runs.

### Removed

## [0.5.25] - 2026-08-16

### Added
- **Tag module cutover (3164)**: Tags now ship as the authenticated `tag` module:
  `/api/module/tag/*`, lazy `y tag`, and the `artifact:tag` panel replace the
  built-in controller, CLI group, and panel. The host retains the `entity_tag`
  projection, normalization, carrier synchronization and cleanup, resolver
  hydration, exact-tag filtering, and the `tag.open` navigation adapter.
- **Todo recency for modules (3169)**: host-contract `tag_get` todo rows now
  include `updated_at_unix` so module UIs can sort todos by client-side recency.
- **Public demo shared shell (3158)**: public demos compose modules inside the
  shared app shell chrome (header, activity bars, centre tabs, file strip), with
  a full-shell module surface contract and public entry paths pointed at the
  shared shell.
- **Live relay run rate (3111, 3121)**: `y usage rate` and `GET /api/usage/rate`
  expose the relay's system-wide RPM/TPM. The API proxies the CRS admin dashboard
  directly with DB-stored `crs_admin` credentials, replacing the earlier on-request
  compute path and the short-lived VM-precomputed store path.
- **Three-state chat attention model (3137)**: chats track `needs_attention` /
  `unread` / `none` instead of a plain unread flag, with repository, service, API,
  and CLI (`y chat attention`) support plus Telegram delivery wired to the new
  states (host half; worker/UI consumption tracked separately).
- **Server-side chat list sorting (3152)**: chat list accepts closed `sort_by`
  (`updated_at` / `created_at`) and `sort_order` (`asc` / `desc`) on the
  repository, service, and host-contract `chat_list` path, defaulting to
  latest-updated-first.
- **TraceView host leaf (3179, browser contract v10)**: host exports `TraceView`
  as a reusable browser-contract leaf so module UIs can mount the trace waterfall
  without bundling host internals; includes the todo-detail-view feature home.

### Changed
- **Todo detail as trace entry point (3179)**: authenticated trace links and the
  retired `trace.md` workspace tab now open the Todo detail view, consolidating
  trace context with its task rather than splitting it across a separate file tab.
- **Unified chat message delivery API (3167)**: `POST /api/chat/notify` is
  removed; send and dispatch both go through the single union route
  `POST /api/chat/message`. Dispatch-shaped requests (any of `trace_id` /
  `from_topic` / `from_chat_id` / `topic` / `skill` / `force_new`) get the
  `[trace:… to_chat:…]` prefix, root-topic rejection, and may create a chat
  without `chat_id`. CLI installs upgrade in lockstep, so no compatibility
  alias was kept.
- **Host UI control convergence (3115)**: host surfaces share a design-language
  control kit (`--radius`, Solarized-aware `shadow-float`, host-owned
  `.y-check` / `.y-field`), with radii and floating elevation normalized across
  lists, dialogs, and settings.
- **Local-only tests**: package and web unit/e2e tests stay untracked and out of
  CI, with local discovery documented as the verification path.

### Fixed
- **Tag module icon glyph (3164)**: restore the tag glyph in the host module
  icon registry after the built-in panel cutover.
- **Chat ID collision overwrites**: creating a chat is insert-only and raises on
  `(user_id, chat_id)` collisions instead of silently overwriting an existing row
  via upsert, with callers and a scan script updated accordingly.
- **Per-file workspace tabs (3084, 3138, browser contract v8)**: FileViewer
  restores a host-managed tab strip for ordinary files, including close and
  switch actions, path search, and module detail mounting scoped to the selected
  file. Open tabs now persist through a backend user preference and avoid a
  stale-tab flash before workspace reconciliation.
- **Chat list latest-updated-first ordering (3141)**: restore the default chat
  list order after earlier attention work left listing unsorted / wrong order.
- **Worker auto-resume on terminal API 5xx (3155)**: when a Claude Code session
  ends on a terminal API 5xx, the worker auto-resumes once, and the retry
  counter survives steer relaunch.

### Removed
- **Non-Solarized themes**: the web app now ships only the Solarized light/dark
  themes, trimming the theme picker, code editor theme, and related styling to match.

## [0.5.24] - 2026-08-09

### Added
- **Chat full-stack module and shell surface (3042, contract v5)**: chat browsing now
  runs from the versioned `chat` module (`panel`, detail browser, and the live shell),
  while the host retains the runtime, cross-session dispatch primitive, and a compact
  degraded renderer for public shares and missing-module fallback. Module versions can
  also be associated with traces, and the host contract now supplies request-bound chat
  plus owner-bound note capabilities.
- **File full-stack module (3068, contract v7)**: the versioned `file` module now owns
  the authenticated VM file API, `y file upload` / `download`, Files panel, and ordinary
  file workspace. It uses host file intents and the host-provided `CodeEditor` leaf to
  keep the module bundle below the size ceiling while retaining editing, preview, and
  file-management behavior.
- **Module-aware right activity rail (3046)**: the horizontal right sidebar is restored
  as a module-aware activity rail, with panel-location-aware trace filtering.
- **Note full-stack module (3071, contract v5)**: authenticated note listing, editing,
  deletion, relation APIs, the `y note` CLI, and the Notes panel now run from the
  versioned `note` module. The host keeps public sharing, trace rendering, and the
  cross-domain `y assoc note` content-path authority.
- **Isolated uv worktree environments**: `y dev wt add` provisions a locked local
  `.venv` for root uv projects, rather than linking one shared environment across
  worktrees.
- **Bot management module and backend contract v2 (3028, 3031)**: bot management now
  runs through the versioned `bot` module at `/api/module/bot/*`, with the local `y bot`
  CLI resolving from its canonical module source. The module uses narrowly scoped,
  request-bound `bot_config_*` host-contract functions instead of importing host
  repositories, while the worker hot path and runtime bot configuration remain kernel
  owned. Production bot **v12** has v11 as its full-stack rollback twin.
- **Hot-loadable module system (3020)**: modules use the canonical
  `$Y_AGENT_HOME/modules/<slug>/` source layout and a single `y module` lifecycle
  (`create` / `list` / `schema-sql` / `publish` / `versions` / `activate` / `rollback` /
  `enable` / `disable` / `delete`). A publish creates one immutable API+UI version with
  hash verification and schema preflight; migrations remain maintainer-applied SQL, and
  rollback or deletion never changes tables or authoring source. Every publish and
  backend dispatch is gated to `Y_AGENT_MODULE_MAINTAINER_USER_ID` (fail-closed when
  unset), local CLI groups resolve lazily, and `routine vm_command` runs deterministic
  module commands on the owner's VM. `common` is the conventional shared module for
  shared tables and is vendored into consumer bundles. The system is live and deployed.

### Changed
- **Canonical module source layout (3073)**: module authoring source now lives only at
  the fixed `code/y-module/<slug>/` location, independent of `Y_AGENT_HOME`; local
  module discovery, creation, SDK documentation, and host references use this single
  path.
- **Module activity-bar icons (3083)**: declared module icons are restored in the
  activity rail, with the module SDK and host contract kept in sync.
- **File workspace recovery (3068, 3084)**: the file module restores ordinary-file
  loading after a cancelled read effect and restores a responsive table of contents in
  Markdown preview.
- **Finance full-stack module cutover (3020)**: finance is now the reference live
  full-stack module. Production serves finance **v20** (with **v19** as the immediate
  full-stack rollback twin, identical API/UI hashes) at `/api/module/finance/*`;
  `y finance` resolves from `$Y_AGENT_HOME/modules/finance`. Built-in finance API
  controller, storage entities/services/repos, CLI group, and dead worker step are
  deleted. Known limitation / follow-up: finance Refresh is still a synchronous
  four-command VM orchestration and exceeds the ~30s Cloudflare edge timeout (browser
  sees 504 while server-side writes still complete). Legacy `vm_config.finance_config`
  remains intentionally as a physical column for a later expand/contract and is not
  dropped.

### Fixed
- **Public chat-share rendering (3061, 3063)**: the host fallback renderer restores
  per-turn compaction in public shares and consistently applies Solarized dark styling
  on share routes.
- **Todo default chat selection**: todo navigation now selects the intended default chat.
- **Module artifact discovery**: normalize the module-list payload at the web host
  boundary, so published module panels render correctly when the API returns its
  envelope rather than a bare list.

### Removed
- **Built-in file domain (3068)**: deleted the host authenticated file controller,
  transfer CLI implementation, Files panel, and ordinary-file workspace after the
  versioned file module was cut over. The host retains VM execution, note-pointer guards,
  special/public file views, and module mount infrastructure.
- **Built-in chat presentation surface (3042)**: deleted host chat browsing commands and
  the live conversation presentation stack after the `chat` module cutover; runtime chat
  creation, delivery, streaming, and dispatch remain host-owned.
- **Built-in bot management surface (3028)**: deleted host `/api/bot/*` management
  routes, the built-in `y bot` command implementation, pricing service, and associated
  tests. `GET /api/chat/bot-options` remains host-owned, read-only routing selection
  for every authenticated user, so chat bot picking continues to work independently of
  module availability or maintainer-only management access.
- **Built-in finance stack (3020 cutover)**: host `api/controller/finance.py`,
  `cli/commands/finance` + `cli/commands/beancount`, storage finance entities /
  repositories / services / DTOs, and the unreferenced `worker/steps/sync_finance.py`
  are deleted after the full-stack module path was verified live.
- **`y todo get --history` (3044)**: the CLI flag is gone; full history display belongs
  in the web UI only, and the API/DB still keep the underlying history data unchanged.
  `y todo get` now surfaces a compact `Dev-claim:` line (the most recent `[dev-claim]`
  marker, computed server-side) so the dev coordinator's claim/ownership check keeps
  working without a full-history CLI dump.

## [0.5.23] - 2026-08-02

### Added
- **Dynamic UI artifacts (2412)**: user-owned versioned React panels that live outside the app bundle. `y ui` CLI (`create`/`publish`/`list`/`versions`/`activate`/`rollback`/`enable`/`click`) builds `.tsx` sources with esbuild, stores immutable versions, and activates/rolls back by pointer; the web host loads published modules at runtime via integrity-checked dynamic import, mounts them in the ActivityBar next to built-ins, and exposes a shared `@y/host` contract (React, SWR, auth fetch, theme, badges, list states) so artifacts share the host instance instead of rebundling it.
- **English correction subsystem (2871)**: new `english_correction` entity/repository/service/controller plus `y english` CLI (`add`/`list`/`get`/`dismiss`/`pending`/`mark-scanned`) and a web `EnglishList`/`EnglishView` panel with inline word-diff rendering, for hourly offline grammar-correction scans of the user's own chat prose.
- **Tags panel (2838)**: read-only Tags activity-bar panel over the `entity_tag` store, with a slash-hierarchy vocabulary tree, search, prefix roll-up counts, and click-to-navigate drill-down across all ten carrier types.

- **Routine pre-fire guards (2871)**: routines gain an optional `guard` field (a `module:func` dotted path taking `user_id`) that the admin `tick_routines` Lambda evaluates before dispatching; a falsy guard stamps `skipped: guard` and advances the schedule without spawning a chat, while a raising guard fails open so a broken path cannot silently stall a routine. Manual `y routine run` always fires, bypassing the guard. `y routine add/update --guard` and the create/update API expose the field. The english-correction routine uses `storage.service.english_correction:has_new_chats_since_watermark`, a single indexed EXISTS check, so the hourly loop stops spinning up an agent session when no chat has been touched since the scan watermark.
- **Provider subscription usage cards (2872)**: `y usage limits [--json] [--refresh]` reads Claude/Codex/Grok subscription usage directly from each provider (Claude via a revived `/usage` TUI scrape, Codex via `GET /backend-api/codex/usage`, Grok via `GET /v1/billing?format=credits`), backed by a locked credential store at `$Y_AGENT_HOME/.credentials/provider-usage.json` with per-provider token refresh and `y usage login <openai|xai>` / `y usage credentials`. `/api/usage/limits` now SSHes into the VM CLI instead of reading claude-relay-service, with `billing_period` as a first-class window kind and a per-user TTL memo that serves the last good snapshot as stale rather than blanking the card on failure. The web BotViewer renders one card per provider with per-provider window kinds (Grok's billing period vs Claude/Codex's 5h/1w windows), an actionable `reauth_required` state with human-readable copy, and a manual-retry button wired to a one-shot refresh so it can't replay a memoized SWR failure.
- **Live price-series endpoint (finance)**: `/api/finance/price-series` and `y finance price-series` pass through live per-range quote data (`1w`/`1m`/`3m`/`ytd`/`1y`/`5y`/`all`) with matching granularity, independent of the beancount snapshot.
- **`y ui delete` (2941)**: hard-deletes a dynamic UI artifact and all of its version rows, best-effort cleans up the stored bundle bytes, and leaves the VM authoring source (`.tsx`/`.json`/parts directory) untouched.
- **Context handoff reminder (2951)**: inbound user messages get an appended reminder once a chat's used tokens exceed `min(50% of context window, 200k tokens)`, wired at all five existing-chat write sites (API send + notify, Telegram routed / DM steer / DM append). Wording states the session's actual usage percentage and token count, chat-creation sites are skipped, and `english_correction` strips the trailing reminder block so an injected nag is never scored as the user's own prose.
- **Per-version UI artifact descriptions (2991)**: `y ui publish -d/--desc` sets a write-once `description` on `ui_artifact_version`, auto-tagged with `[<Y_TRACE_ID>] ` by the CLI.
- **Retained artifact intent channel (2979, contract v3)**: `@y/host` gains `useArtifactIntent`/`openArtifactDetail` so built-in host code (a trace click, a tag drill-down) can navigate into a dynamic UI artifact across the module boundary; Calendar is migrated onto the dynamic `calendar` artifact using it (agenda panel + week grid, drag/resize, event modal, all three inbound navigation paths retargeted).
- **Bot usage over-time legend + click-to-filter (2981)**: the "Tokens over time" chart gains a top-5-plus-`Other` legend row with color swatches; clicking an entry filters the chart to that model (click again to clear), with `aria-pressed` toggle state and a caption disclosing the filtered model and the `Other` bucket's scope. The table below the chart stays unfiltered.

### Changed
- **Re-bot an existing chat mid-conversation (2930)**: naming a different bot on a chat that already has one no longer logs "ignoring bot_name change": the chat switches to it. The new bot's name and tier are persisted (they leave the write-once identity set), `external_id` is kept, and the Claude Code session resumes under the new bot's `--model` and relay credentials, so a live conversation can move up to a stronger model or down to a cheaper one without losing its context. The chat's `backend` is still fixed: a bot on a different backend is refused with a log and the chat keeps its current bot, because the inline `perplexity` / `openai` backends have no session to resume. A change is only honored when the requested name actually resolves to a runnable bot; a mistyped, disabled, or wrong-tier name leaves the chat where it is instead of landing it on the tier2 fallback, so a stale bot name cannot silently downgrade a live conversation. Surfaced through `y chat --chat-id <id> --bot <name>` and the web bot picker, which now acts on the selected chat instead of only on new ones.
- **`y todo get` History opt-in**: History is hidden by default (it drowned out todo content on long tasks) and only shown when `--history` is passed.
- **Bot usage daily-tokens heatmap rebucketed to absolute thresholds (2982)**: bucket boundaries move from a share of the window's max value to absolute per-metric thresholds (100M tokens / $100 cost / 1,000 requests, five steps to a `5x` ceiling), with days above the ceiling on a linear ramp interpolated to the window max; colors move from alpha-over-card steps to opaque greens sampled off one gradient per theme mode, since alpha steps flip direction with the theme and cannot continue past `alpha=1`. A quiet window no longer self-normalizes to a full-scale spread.
- **Bot usage dashboard caption cleanup (2988)**: removed the small explanatory captions beside dashboard titles across Subscription limits, the daily heatmap, the over-time chart, and the history table.

### Fixed
- **English correction pending scan (2871)**: `y english pending` returned zero messages for every window, because the scan expected `chat.json_content` to be a bare message list when it is really `Chat.to_dict()` (an object with a `messages` key), so the hourly loop could never produce a correction. A wide `--since` also OOM-killed the API Lambda: the scan now streams chats in batches (public id + content columns only) and keeps just the oldest `--limit` candidates, so peak memory stays flat instead of scaling with the window, and batch dedup is a single keyed query rather than one lookup per candidate.
- **English correction quoted-text filtering (2871)** — pending scans now remove web UI `<selection>` and `<instruction>` blocks before eligibility checks and persist only the remaining authored prose, while malformed wrapper markup is skipped safely.
- **English correction dispatch-prefix filtering (2871)**: the leading meta-prefix skip is generalized from `[trace:...]` / `[routine:...]` only to any bracketed block carrying dispatch/routine meta keys (`trace:` / `from:` / `to:` / `from_chat:` / `to_chat:` / `routine:`, each immediately followed by a non-space character), so no-trace-id fan-out dispatches relayed as `[from:... from_chat:... to_chat:...]` are skipped; authored prose that opens with a plain bracket (e.g. `[draft] ...`) or with a meta-looking key followed by a space (e.g. `[note to: myself] ...`) is still scanned. Pure key=value machine-payload bodies (every whitespace token contains `=`) are also rejected as non-prose, while prose that merely contains `=` is kept.
- **Daily tokens heatmap week start**: BotViewer Daily tokens heatmap weeks now start Monday (Mon-top / Sun-bottom columns, padding, close-on-Sunday, weekday gutter labels) instead of Sunday.
- **Usage relative time tokens (2872)**: the write path stamped `usage_date` in the configured timezone while the read path resolved relative tokens (`today`/`ytd`/`day-7`) against process-local UTC, so between 00:00–08:00 local the Live usage tab (and `/api/finance/*` / `y finance --time ...`, which share the parser) requested the wrong day. A shared `local_today()` helper now backs both paths.
- **Dynamic UI artifact tabs (2943)**: artifact (`ui:`) tabs now participate in the persisted open-tabs/order state instead of always reopening last after a reload; the `/ui/<slug>` route is retired (redirects to `/`) in favor of root-level tab restore.
- **Dynamic UI artifact SDK gaps**: the artifact host type stub now declares a JSX namespace so artifact source type-checks, and the SDK tsconfig covers multi-file `ui/<slug>/` parts directories, not just the top-level entry.
- **Chat session-resume authority (2930)**: a refused `claude -p -r` resume is now detected from the error result event instead of the no-result branch, and the persisted `external_id` column (not its `json_content` copy) is the sole authority for which session handle to drop, so only a handle the CLI has affirmatively refused is cleared instead of any handle absent a result.
- **Bot usage daily-tokens heatmap empty-cell color (2980)**: the no-usage level was the same color as the card border and table header, so empty cells vanished under solarized-light; level 0 is now a neutral gray derived per theme, GitHub-style, computed under `useThemeColors()` so it repaints on a live theme toggle instead of freezing at import.
- **Claude Code context window for unrecognized custom models (2993)**: a chat on a plain (non-`[1m]`-suffixed) custom model id reported a 200K context window because Claude Code treats an unknown model id as a 200K variant; every Claude Code subprocess now launches with `CLAUDE_CODE_MAX_CONTEXT_TOKENS=1000000` so unrecognized custom model ids report and use a 1M window without needing the model-string suffix, while known Claude models keep their registered windows. Supersedes the earlier per-bot `[1m]`-suffix workaround (2989) as the active mechanism; the handoff reminder threshold stays capped at 200K used tokens.

### Removed
- **Non-`claude_code` agentic backends (2930)**: the `codex`, `gemini_cli`, `grok_build`, and `pi_cli` agentic CLI backends are gone — 6 agent modules, their per-backend runner/monitor integration, and ~3.2k lines of per-backend tests. `claude_code` is the only detached backend; `_start_detached` rejects anything else with an explicit unsupported-backend error instead of falling through. The two steer delivery families collapse to one: live `tail -f` stdin injection, retiring the kill-and-resume restart path and its offset bookkeeping. The non-agentic inline backends `perplexity` (`y chat --bot px`) and `openai` (`POST /api/inline`, `POST /api/link/tldr`) are unchanged, and the codex/grok bot configs are only disabled, not deleted, so the subscription-limit cards and spend ingestion keep their relay keys. `migration/2930_drop_non_claude_code_backends.sql` repoints persisted `chat.backend` pins to `claude_code` and NULLs `external_id` on those rows (a foreign CLI's session id is not resumable by `claude -p -r`), so those chats continue on a fresh Claude session with their y-agent transcript intact.
- **Built-in Finance web surface**: `FinanceViewer`, `FinancePanel`, `lib/finance*.ts`, and the ActivityBar Finance entry are deleted now that the dynamic `finance` UI artifact has been verified live; Finance in the web UI depends entirely on the published artifact, and `y ui rollback finance` is the only recovery path for a broken one.
- **Built-in Bot web surface (2970)**: `BotList`, `BotViewer`, and their vitest coverage are deleted now that the dynamic `bot` UI artifact is the only bot surface (config + usage); `y ui rollback bot` is the recovery path for a broken artifact.
- **Built-in Calendar web surface (2979)**: `CalendarViewer` and `ScheduleList` are deleted now that Calendar runs entirely on the dynamic `calendar` UI artifact; `y ui rollback calendar` is the recovery path for a broken artifact.

## [0.5.22] - 2026-07-26

### Added
- **PRD tab in note sidebar (2855)**: NoteList gains a PRD tab that scans `code/*/docs/prd` and lists feature PRD docs next to other note surfaces.
- **File-tree Delete (2831)**: right-click Delete on files in the web FileTree with a confirm dialog, plus a safe backend delete endpoint that refuses paths outside `Y_AGENT_HOME`, directories, and the home root itself.
- **File-tree Rename (2888)**: right-click Rename on files and directories in the web FileTree, with a dialog prefilled to the current name (only the stem preselected, so the extension survives an accidental Enter) and open tabs following the renamed path. The backend refuses the rename when any note's `content_key` still points at the target path, naming the blocking note(s) instead of silently breaking them.
- **`y file upload` / `y file download` (2833)**: bidirectional rsync-over-SSH transfers against the API default VmConfig host (`--host`, `--dest`, dry-run, mirror, checksum, exclude); replaces the standalone `y upload` command.
- **Unified tag system (2838)**: new queryable `entity_tag` store with `y tag` CLI/API (`list`/`get`/`add`/`rm`), tag projection and generic add/rm write support for note/todo/entity, tag support extended to chat/calendar/reminder/routine and link/email/rss_feed carriers, plus an idempotent `y tag backfill` for note/entity/todo authoring surfaces.
- **In-app image lightbox (2845)**: ChatView images now open in a sanitized in-app lightbox instead of a new browser tab.
- **Filter chat list by bot (2847)**: `y chat list` and the web chat panel can filter conversations by bot.
- Touch feedback when long-pressing to copy a file path in the mobile FileTree.

### Changed

### Fixed
- **Link archive path**: new link content and summary keys are written under `lifelog/link/<link_id>/` (legacy `links/` rows remain readable until data is moved).
- **Mobile FileTree long-press**: restored selection handling, fixed iOS drag interference, and corrected opening file actions on long-press.

### Removed
- **Standalone `y upload` CLI**: superseded by `y file upload` under the grouped `y file` transfer surface.
- **`claude_tui` backend and Claude subscription usage tooling (2873)**: removed the interactive-TUI-over-tmux backend, its runner/monitor integration, backend selection references, and the `y claude usage` scraper CLI/parser; unset or unknown detached backends now default to (or explicitly reject in favor of) `claude_code` instead of silently falling back to the removed backend. Preserves all other backends, generic tmux detach, steer/PollLoop resilience, Claude status monitoring, and the provider/model usage-limit subsystem. Persisted `claude_tui` config/chat/routine rows are migrated to `claude_code` via `migration/2873_remove_claude_tui_backend.sql`.

## [0.5.21] - 2026-07-19

### Added
- **Multi-theme web UI (2827)** — four CSS-variable palettes with runtime switching, localStorage persistence, and a Settings picker; Recharts, CodeMirror, Mermaid/Vega-Lite artifacts, and scrollbars are theme-aware, with a visual QA sweep, residual hard-coded color leak fixes, and Stop-button polish to match sibling chat controls. Settings modal now offers Codex-style system/light/dark mode plus per-mode variant dropdowns with "Aa" preview swatches.
- **`y upload` CLI** — push valuable Mac files to the EC2 backup host over SSH/rsync; simplified to a basic file/dir upload (`y upload SOURCE... [--host] [--dest] [-n|--dry-run] [--mirror] [--checksum] [--exclude]`), dropping the earlier named-groups model.
- **Server-rendered PDF export (2784)** — Markdown files can now be downloaded as server-rendered PDFs with real PDF outlines, CJK font support, and a table of contents positioned after the document H1.
- **Shared-note navigation** — shared notes now include an on-page table of contents with a responsive mobile menu for easier long-document navigation.
- **API-backed `y bot` management** — all bot CLI commands now use the authenticated API rather than direct database access, so they work without local `DATABASE_URL` / `Y_USER_ID` configuration; bot responses also expose OpenRouter presence and model pricing.
- **Grok Build intermediate streaming and tool steps (2813)** — Grok turns now flush text/thought segments at step boundaries and surface tool calls/results live from the ACP `updates.jsonl` side channel, instead of buffering everything until the terminal `end` event; end-event usage is also captured.

### Changed
- **Grok relay routing** — Grok Build bots with a custom relay URL now configure the Grok CLI through `~/.grok/config.toml`, preserving the account-login path; the setup hook now resolves `$HOME` correctly so it retains existing config tables.

### Fixed

### Removed

## [0.5.20] - 2026-07-12

### Added
- **Persisted chat dispatch tiers (2766)** — chats now retain their resolved routing tier, expose it in API responses, and can be filtered with `y chat list --tier` to audit per-tier bot/backend sessions.
- **Smooth weighted tier bot routing (2765)** — tier-routed new chats now use persisted smooth weighted round-robin selection, balancing short runs predictably while keeping each conversation pinned to its chosen bot and backend.
- **Bot usage limit windows and Live dashboard (2754 / 2758)** — bot configuration now exposes live Claude/Codex subscription limit-window status through a new API, with responsive limit cards, usage-over-time views, and clearer model/table presentation.
- **Desktop quick prompts** — the desktop client now supports configurable quick-prompt shortcuts for faster recurring requests.
- **Per-dispatch reasoning-effort override** — `y chat` and the chat API accept `--reasoning-effort` / `--effort` for individual dispatches without changing the bot's saved default.
- **`grok_build` agent backend (2734)** — xAI's Grok Build CLI added as a supported agent backend (`agent/src/agent/grok_build.py`), alongside `claude_code` / `codex` / `gemini_cli` / `pi_cli` / `claude_tui`: streaming-json converter (`text`/`thought`/`end`/`error` events), detached tmux launcher + tailer, `--resume` session continuity, worker runner/monitor wiring, and web/CLI backend pickers.
- **FileViewer file history link (2679)** — non-todo/calendar/link/etc. file previews (and link previews with a content key) show a "History" link to the file's commit history on GitHub, path corrected to be y-history-repo-relative rather than workDir-absolute.
- **Ctrl+S save shortcut in FileViewer** — CodeEditor now saves the current file on Ctrl/Cmd+S instead of triggering the browser's save dialog.
- **SWR-backed optimistic todo mutations (2676)** — TodoList/TodoViewer/TodoContextMenu/BotViewer/DevViewer migrated to SWR with a persisted cache and a shared `optimisticMutate` helper, plus reusable loading/error/empty list states.
- **Bot-name-first tier/dispatch routing (2696, 2698, 2708)** — `resolve_bot_config` now checks an explicit bot-name pin before the backend pin, `--tier` accepts `tier3` explicitly (skills without a tier default to `tier3`), `y bot update --clear-tier` resets a bot's tier to NULL, and a `derive_tier()` helper centralizes skill-to-tier lookup for `--tier` CLI overrides.
- **Cmd+F in-file search in FileViewer** — CodeEditor wires in CodeMirror's search extension (Solarized-themed find panel with next/prev, select-all, case/regex/word toggles, and replace).

### Changed
- **Unified bot dispatch-tier routing** — bot configuration, CLI overrides, and worker dispatch now use one filter-resolution path for consistent tier selection.
- **Telegram root-topic steer instead of overflow chat (2661)** — when the `manager` root chat is already mid-turn, an incoming Telegram message now steers into the running chat instead of spawning a parallel overflow chat.
- **Claude Code background tasks disabled in worker sessions** — `claude_code` and `claude_tui` session env now sets `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1` so remote turns don't spawn detached background subprocesses.

### Fixed
- **Web crash containment (2767)** — application and panel-level error boundaries now show a recoverable fallback instead of leaving the entire web app blank after a component error.
- **Bot usage account deduplication** — limit cards now select one deterministic, best available account per backend so duplicate or unavailable relay-key snapshots do not obscure live usage.
- **Agent self-termination reporting** — intentionally self-killed tmux sessions no longer surface misleading "Codex exited before producing output" errors.
- **Telegram `/clear` for manager** — clearing the manager topic now reliably starts a fresh manager session rather than leaving stale topic state.
- **Steer race dropping end-of-turn messages (2662)** — a user message sent right as a claude_code turn ends could be silently dropped: added a lock + final drain before tmux teardown, delivery-confirmed steer writes, gathered all trailing user messages (not just the latest) when seeding a fresh turn, a monitor-side safety-net reconciliation that relaunches the turn if any trailing message wasn't confirmed delivered, an unclaim on paste failure, and poll-loop resilience hardening.
- **Gate google_login signup behind SIGNUP_ALLOWLIST (security)** — new-user creation via Google OAuth login is now blocked unless the email is on the allowlist, closing an open-signup gap; existing users can still log in.
- **Relay base URL restores 1M context window** — `claude_code` and `claude_tui` relay sessions now set `_CLAUDE_CODE_ASSUME_FIRST_PARTY_BASE_URL=1`, since the CLI otherwise treats a relay host as third-party and caps natively-1M models (e.g. fable) at a 200k window.
- **Persisted SWR cache freeze on localStorage quota overflow** — the persisted SWR cache no longer locks up when writes exceed the browser's localStorage quota.

### Removed

## [0.5.19] - 2026-07-05

### Added
- **Bot usage contribution heatmap (2632)** — redesigned bot usage Live view with a GitHub-style month-aligned daily contribution heatmap (squarish cells + hover outline) and a carded responsive table; the heatmap is decoupled from the time filter via `/api/usage/daily-totals` and fills width on wide screens.
- **HTML file preview (2634)** — FileViewer renders `.html` / `.htm` files as a sandboxed iframe preview, forwarding Ctrl/Cmd keyboard shortcuts out of the iframe.
- **Message copy button (2654)** — hover-revealed copy button on each chat message in MessageBubble.

### Changed

### Fixed

### Removed

## [0.5.18] - 2026-06-28

### Added
- **claude_tui backend (2514)** — new tmux-backed Claude Code TUI backend that drives the interactive `claude` TUI on EC2 over the subscription login (no `base_url` / API key), parallel to the existing `claude -p` path.
- **Claude `/usage` scrape (2515)** — `y claude usage` CLI plus a `claude-usage-check` alert skill that scrapes the claude_tui `/usage` TUI for current limit-window usage and notifies via Telegram above a threshold.
- **Daily Claude usage persistence (2588)** — daily Claude (CRS) limit-window usage is persisted into a `model_usage_daily` table.
- **Codex per-bot credentials (2590)** — the codex backend honors per-bot `base_url` / `api_key` via `-c` provider injection.
- **Calendar editor save hotkey (2585)** — cmd+s / ctrl+s saves in the calendar event editor.
- **Claude status RSS monitor (2529)** — worker monitor that polls Claude's status RSS feed and pushes Telegram notifications on new incidents.
- **Auto-generated showcase screenshots (2541)** — `/showcase` skill generates panel screenshots via Playwright, with chat added as a 6th showcased capability.
- **Calendar event view / add in web (2572)** — CalendarViewer surfaces a shared view/edit/add form with a 30-minute time-picker dropdown, in-modal event view/add, pointer cursor, and an optimistic preview while saving.
- **Bot credentials in web panel (2567)** — bot list and detail views surface each bot's `base_url` plus a masked `api_key`.
- **Bot per-model usage view (2606, 2607, 2610, 2611, 2615, 2619, 2620, 2622)** — new bot-page model-usage view with Live | Over-time tabs at daily granularity, wired to `model_usage_daily`; a Live time-range selector with independent Live vs Over-time range storage (routed through finance's shared time grammar); a single/multi-pie metric breakdown (Requests/Tokens/Cost toggle, CRS-style bottom legend) plus a 3-card totals summary and a consolidated Live-totals header strip; the Live table's `provider` column is replaced with a sort-relative `%` column; per-column totals row, independent clickable-column sorting, a refresh button that triggers a CRS sync, and an over-time history table that opens scrolled to the most-recent columns. Pie chart polished: totals moved into the donut center via HTML overlay, legend sorted by share descending and wrapped 3-per-row below the chart, plus tooltip animation/z-index and box-sizing fixes.
- **CRS usage sync + backfill (2608)** — sync CRS model-usage as a global per-model aggregate across all `cr_` keys, plus `y usage backfill` for dated-window historical sync.
- **Calendar schedule list (2613)** — a Google-Calendar-style schedule list (one event per row, grouped by day) in the main left sidebar (ScheduleList), showing all future events.
- **Finance large-transactions panel (2614)** — finance-mode left panel with quick-stats and large-transactions endpoints, filtered to Income/Expenses events (internal transfers excluded), sized by Income/Expenses posting magnitude, with a USD 100 threshold and full-display wrapping for long entries; entries are classified as income / expense / investment with distinct colors and signed amounts.
- **FileViewer Ctrl+number tab switching (2630)** — Ctrl+1–8 select FileViewer tabs by position and Ctrl+9 jumps to the last tab.
- **FileViewer download for all file types (2605)** — download is now allowed for all file types, not just markdown.

### Changed
- **MCP disabled on agent launch (2549, 2550)** — both the `claude -p` and claude_tui launch paths now disable MCP (`--strict-mcp-config`), and claude_tui launches are restricted to a tool allowlist.
- **Docs refresh (2541)** — capabilities / CLI / getting-started docs refreshed with a clearer client-vs-server framing.

### Fixed
- **Mermaid artifact rendering (2551)** — mermaid artifacts no longer render as an empty box (relaxed the over-strict `sanitizeSvg` DOMPurify config), and scroll jitter / snap-to-top is fixed via `scrollbar-gutter: stable`, a render-once cache, and a stick-to-bottom guard on the chat scroll container.
- **HTML comments in markdown** — HTML comments are now hidden when rendering markdown.
- **claude_tui idle-turn finalization** — stuck idle turns in claude_tui sessions now finalize instead of hanging.
- **claude_tui default backend fallback (2518)** — worker default agent backend now falls back to `claude_tui` instead of `claude -p`.
- **claude_tui `/usage` scrape scrollback (2515)** — capture full tmux scrollback so the windows block is reliably read.
- **ChatList badge filter guard (2517)** — badge filters no-op under `hideFilters` so the trace sidebar can't get stuck on one topic.
- **Calendar click-to-add slot (2570)** — click-to-add now uses a Google-Calendar-style 30-minute slot anchored at the cursor, snapping the start past any overlapping event in the clicked hour while still allowing overlap.
- **Note list flicker on open (2573)** — opening a note no longer flickers the list; the loading UI is gated on `isLoading` only.
- **pi_cli backend option (2568)** — `pi_cli` is now selectable in the bot list and detail backend selector.
- **Finance to-date semantics (2592)** — YTD / MTD / QTD ranges now include today so same-day entries show, and the net-worth-over-time chart applies the realtime overlay so the current period matches the table.
- **Calendar editor delete confirmation (2586)** — deleting an event from the editor no longer happens without confirmation.
- **Link list load-more (2624)** — `load more` now appends without a full reload (preserving scroll) and dedupes by `activity_id` to stop duplicate keys, scroll reset, and repeated rows.
- **Chat scroll-to-bottom button (2626)** — the scroll-to-bottom button now jumps instantly instead of smooth-scrolling.

### Removed

## [0.5.17] - 2026-06-14

### Added
- **Inline calendar event editing (2446)** — CalendarViewer now supports editing, creating, and deleting calendar events inline.
- **Calendar drag interactions (2450, 2451)** — drag an event's top/bottom border to resize its time range, drag the whole event to move it, with a live time label shown during the drag.
- **Calendar Today button (2454)** — the Today button now scrolls the time grid to the current hour.
- **Export chat messages as long-image (2487)** — export selected chat messages as a Solarized long-image, with a single delivery channel per platform (desktop download / mobile share sheet) and a yovy.app footer.
- **Gmail-style email viewing (2489, 2490, 2491)** — two-pane email layout (list in sidebar, single-email detail viewer), thread grouping (list shows thread head + count badge; detail stacks the thread chronologically), a collapsed conversation view that folds all-but-first/latest messages into one-line rows with click-to-expand, a recipient-details dropdown (Gmail-style triangle popover with from/to/cc/date/subject/mailed-by metadata), and Gmail-style recipient/date lines ("to me, Aria"; weekday-prefixed dates).
- **HTML email bodies (2498)** — EmailViewer renders sanitized HTML email bodies in a shadow DOM (DOMPurify, light background), with a unified plain-text snippet for list and collapsed rows.
- **Multi-account Gmail sync (2499)** — per-account IMAP app passwords in a new `email_account` table, `y email sync-gmail` fans out over all registered accounts, account management via API/CLI/web, and per-account filtering in list views.
- **Calendar events in trace view (2501)** — trace info API now includes associated calendar events; TraceView renders them in a collapsible Calendar Events section, with click-to-navigate to the calendar panel at the event's date/time.
- **Chat-list routine & skill filters (2485, 2488)** — filter the chat list by triggering routine (name) and skill, with click-to-filter trace/topic/routine/skill badges, wired end-to-end across storage/API/CLI/web.
- **Chat-less todo click opens fileview + trace (2467)** — clicking a todo with no chat now switches to the file view and shows its trace.
- **`y chat --wait/--wait-timeout` (2472)** — generic synchronous one-shot dispatch flags for `y chat`.
- **`y link` fetch channel + source filter (2460, 2463)** — `y link fetch` is now recorded as a third visit channel (`source=fetch`), and `y link list` gains a `--source` filter (sync/rss/fetch).
- **CI test workflow (2484)** — added `test.yml` running per-package Python unittest + web vitest on push/PR, with new coverage for trace/notify, CLI dispatch trace-flags, post-hooks, the claude_code stream converter, and telegram webhook routing.
- **FileTree new-file button (2505)** — a new-file button next to upload in the FileTree toolbar: enter a path, the file is created via `POST /api/file/touch` and opened in the FileViewer.

### Changed
- **Finance over-time table sorting (2452)** — the income-statement and income/expense category over-time tables now default-sort by range-sum descending.

### Fixed
- **Calendar week grid rendering (2445)** — always render the week grid and show the empty state as an in-grid hint instead of replacing the grid.
- **Calendar event todo-id navigation (2500)** — clicking a calendar event's todo id now navigates to the trace view.
- **Telegram General-topic fallback (2471)** — fall back to the forum General topic when a topic has no `tg_topic` binding.
- **Dateless RSS entries (2462)** — stop dropping dateless RSS entries during stage-2 ingest.
- **Mobile chat-list drawer tint (2428)** — `display:none` the mobile right chat-list drawer when closed to stop iOS 26 Safari chrome tint sampling.
- **Agent no-result death & stream robustness (2510)** — check tmux session liveness before declaring a detached run dead on no-result, anchor the deadline pkill to the session, make the tail watcher self-terminating, and surface stream errors instead of swallowing them (with updated stream-converter tests).

### Removed

## [0.5.16] - 2026-06-07

### Added
- **pi.dev (pi_cli) agent backend** — added pi.dev as a new agent backend, wired its base URL through the OpenRouter gateway via `models.json`.
- **Bot config CLI** — added `y bot get <name>` to show a bot's full config and `y bot prices` to live-fetch OpenRouter per-1M prices, with those prices now shown inline in `y bot list` / `y bot get`. `y bot list` now defaults to compact columns (name/backend/model) with `--full` for all columns and a `--type` filter.
- **Multi-tier bot routing** — added 3-tier model-pool routing (tier0 uniform, tier1/tier2 inverse-square price load balancing), an explicit `route_weight` field replacing `price_override`, a bot `type` dimension (agent/model), and a `--tier` flag on `y chat` for tier selection.
- **Bot enable/disable (2362)** — bots can now be enabled or disabled, with routing and UI support.
- **Ref/pointer bots** — added a `ref_bot_name` field so a bot can point at another (e.g. default → codex).
- **Bot table UX** — moved the web bot table into BotViewer with a sortable price table, persisted sort state in localStorage, and OpenRouter providers sorted by throughput.
- **Trace bot badges** — trace skill badges now show the bot name.
- **Viewer TOC h3 headings** — file/link viewer TOC now includes h3 headings so TLDR sections get a table of contents.
- **Todo sidebar batch actions** — select mode in the todo sidebar now supports batch pin / status / priority actions; mark-read folded into the sidebar actions dropdown.
- **Public trace projection (2419)** — rebuilt the public trace share `/t/:shareId` as a read-only projection of the authed app: reuses ChatList + icon tabs in the right sidebar, a left balance rail, a centered todo-title page header, Ctrl+` to toggle FileViewer/ChatView, todo-detail rendered via the trace.md FileViewer view, and view state persisted per shareId.
- **Batch-share trace notes (2416)** — sharing a trace now batch-shares its associated notes in a single backend call.
- **Stable share links (2420)** — share links stay stable across unshare/reshare via soft-revoke.
- **Close-all-open-files mobile button (2427)** — added a close-all-open-files action to the mobile top bar.
- **Upload overwrite confirmation (2435)** — uploading a file with the same name as an existing one now prompts for confirmation before overwriting.

### Changed
- **Finance Transactions page revamp** — reworked the finance Transactions page with an IBKR-inspired layout.
- **ChatView header** — now shows the bot name before the backend.
- **pi models.json sync on bot CRUD (2377)** — bot create/update/delete now syncs the pi `models.json`, guarded for empty API keys, and `BotConfig.base_url` defaults to an empty string.
- **Docs migration** — migrated `CLAUDE.md` to `AGENTS.md` with a symlink and updated Maintenance references accordingly.
- **Unified trace & note shareviews (2417)** — unified trace and note shareviews with an in-place note overlay.
- **Lambda API cold-start latency (2423)** — cut API cold-start latency cheaply by lazy-importing the agent layer (after reverting an ineffective API memory bump).

### Fixed
- **Precise no-result error (2405)** — agent now derives a precise "no result" error message from the subprocess exit code.
- **Chat process error guards** — `run_chat` now guards bot-resolve failures with a fallback to the default bot and wraps all core chat process errors with a `running=False` fallback so a chat never gets stuck running.
- **pi_cli log noise** — suppressed `message_start` / `message_update` DEBUG logs from the pi_cli backend.
- **Unshare cascade to note shares (2418)** — unsharing a trace now cascades to revoke its associated note shares in the backend.
- **Mobile chat horizontal swipe lock (2431)** — locked the mobile chat view against horizontal swipe via `overflow-x-hidden`, with wide tables made independently scrollable.
- **iOS Safari chrome tint drift (2428)** — mobile left drawers are now `display:none` when closed so iOS 26 Safari stops sampling them for chrome bar tint on sidebar toggle.
- **Share-page TOC scoping (2434)** — share-page TOC heading lookup is now scoped to the active tab's article.
- **Remote upload/write NameError (2439)** — remote file upload/write now uses `_get_cmd_runner_cls()` to fix a `_CmdRunner` NameError.

### Removed

## [0.5.15] - 2026-05-31

### Added
- **Finance Investment Returns tab (2277)** — added an Investment Returns view splitting realized/unrealized/total P&L with MTD/YTD/over-time ranges, plus a sortable positions table (default Unrealized desc).
- **Forex sub-tab in finance notes sidebar (2279)** — the finance notes sidebar now nests a forex sub-tab under notes → forex → tickers.
- **Finance positions CLI and reusable service (2243)** — added `y finance positions` / click wiring plus a storage-level positions service so the API and CLI share realtime quote overlays, P&L math, and allocation output.
- **Chat artifacts rendering (1390 / 2237)** — chat messages can now render Markdown artifact fences, including Mermaid diagrams and HTML/CSS/JS previews, with a dedicated artifact viewer route and safer parser/test coverage for nested fences.
- **Finance realtime quotes and P&L display (2229)** — finance APIs now persist Alpha Vantage realtime quotes, overlay them into holding positions, pass the API key through deploy/CI wiring, parse quote timestamps in US Eastern time, and show holdings P&L with separate amount and percent columns.
- **Cross-machine YouTube cookie sync (2228)** — added `y cookies` CLI/API support for syncing browser cookies across machines, including multi-domain matching, language-aware subtitles, filtered link fetches, and lean JSON output.
- **Link list and viewer controls (2226 / 2227)** — link listing now supports a tri-state downloaded filter, while link/file viewers copy titles and URLs from the detail view without changing list selection behavior.
- **OpenRouter bot config hardening (2224 / 2225)** — bot config flows now honor custom OpenRouter-compatible base URLs and allow optional model/base URL fields in bot detail forms and storage defaults.
- **Manager bot (2217)** — added a `manager` bot config for Claude Code over OpenRouter GLM-4.7.
- **Finance risk and performance views (2189 / 2191 / 2198 / 2201)** — FinanceViewer now adds richer portfolio performance/range controls, YTD/MTD/QTD/1M/3M/1Y/ALL aliases, backend-resolved price ranges, future-price filtering, risky allocation percentages per period, and consistent risky-only allocation math.
- **Finance FIRE and config-backed analytics (2184 / 2185 / 2196)** — finance sync and APIs now expose config-backed FIRE/derived analytics, realized/unrealized holding calculations, normalized price/transaction/holding fields, and expanded tests for Beancount-derived portfolio data.
- **Responsive sidebar/list layout polish (2192)** — app navigation and sidebar lists now better support compact layouts with shared responsive behavior across notes, links, chats, reminders, routines, RSS feeds, todos, traces, dev, entity, file tree, and git panels.
- **Shared list error handling (2200)** — list panels now use a common error state component, including clean suppression for aborted list fetches.

### Changed
- **Friendly finance CLI tables (2274)** — the six DB-backed `y finance` commands (balance-sheet, income-statement, holdings, transactions, prices, fire-progress) now print human-readable tables by default, with the raw JSON envelope behind an explicit `--json` flag; `y finance beancount` is unchanged.
- **Chat/todo list query indexes (2238)** — chat list ordering now uses `updated_at_unix` so the new composite indexes can cover hot chat and todo list paths.
- **Bot sidebar and local path handling (2216 / 2220)** — bot sidebar rows are capped to two lines, and API/CLI link asset paths now resolve from `Y_AGENT_HOME` instead of hard-coded home-directory assumptions.
- **Finance snapshots storage model (2184)** — the earlier finance snapshot persistence path was replaced by direct holdings, prices, and transactions storage as the durable source of synced finance data.
- **Trace fetching and rendering stability (2199)** — detached agent handling and TraceView fetching/rendering were hardened to avoid noisy focus revalidation and preserve inline note-share metadata.
- **Worker deployment cleanup (2184)** — removed obsolete Lambda template and handler wiring that no longer participates in the finance sync path.
- **Finance over-time bucket labels (2288)** — weekly over-time buckets are now labeled with their Monday date instead of an ISO week number.

### Fixed
- **Finance holdings over-time fully-sold tickers (2285)** — holdings over-time no longer drops tickers that were fully sold within the range (e.g. QQQ).
- **Chat local file rendering (2219)** — Claude Code chat/file-link handling and shared chat rendering now resolve local file references more consistently across normal and shared views.
- **Finance price filtering (2184 / 2191)** — finance price queries now parse `from_date` before filtering, ignore future-dated prices, resolve time ranges on the backend, and default charts to YTD.
- **Trace shared-note metadata (2184)** — trace payloads now inline note share metadata so shared note links render correctly in trace todo details.

### Removed

## [0.5.14] - 2026-05-24

### Added
- **Note sharing (2164 / 2165 / 2171)** — notes can now be shared via S3-backed snapshots at `/n/:shareId`, with optional password protection, share management, refresh-to-resnapshot, linked shared-note URLs in trace todo details, and a generated table of contents on shared note pages.
- **Telegram assistant image delivery metadata (2112)** — assistant image delivery now records durable Telegram delivery metadata for follow-up chat rendering and monitoring.
- **Claude Code resume session restoration** — Claude Code resume launches now restore missing session JSONL files from the backup-projects archive before starting `claude -r`, recovering chats pruned by Claude's cleanup window.
- **Finance snapshots, holdings, prices, and transactions (2184)** — Beancount finance sync now persists snapshots, holdings, prices, and transactions through storage entities/repositories/services, adds matching CLI commands and API wiring, and expands FinanceViewer to browse the synced data.

### Changed

### Fixed
- **EC2 wake before SSH connect (2149)** — detached runs and pooled SSH connections now wake stale EC2 VMs before connecting, wait longer for SSH readiness, and use explicit connect timeouts.
- **Absolute file reads over SSH (2151)** — `read_file` and `raw_file` no longer prepend stale `work_dir` values for absolute or home-relative paths, preventing empty reads when the cwd is missing.
- **EC2 detached-run heartbeat (2121)** — detached tmux runs now keep `/tmp/ec2-ssh-last-seen` fresh during long executions and stop the heartbeat after command exit, preventing premature hibernation while preserving exit status.
- **Tail cancellation resume state (2120)** — Codex, Claude, and Gemini tailers now return resumable monitoring state on cancellation, preserving offsets, message ids, sessions, and consumed steer ids for the next monitor pass.
- **Attached image duplicate delivery (2115)** — chat image attachments are now delivered once per request instead of being duplicated through the API handoff path.
- **Worker timeout resume session ids** — worker monitor metadata now falls back to the stored process session/thread id when a timeout or error result omits it, keeping resumed Claude/Codex/Gemini chats linked to the correct session.
- **Local file link handling (2183)** — local file URL normalization, opening, and CodeEditor/FileViewer navigation now handle additional path shapes consistently across chat messages and tests.

### Removed

## [0.5.13] - 2026-05-17

### Added
- **Bot list sidebar (2085)** — ActivityBar gains a dedicated bot list sidebar backed by the bot-config API.
- **Image attachment delivery hardening (2107 / 2108 / 2110)** — Codex, Claude, and Gemini launches accept staged image paths from Telegram/API/CLI chat flows; image handling now supports Telegram, EC2-only paths, S3 fallback, and chat rendering for attached/generated images.
- **`y note delete` + `y note update --front-matter` (2009)** — new `y note delete` CLI command + `POST /api/note/delete` endpoint with safe-delete guards (refuses when an entity backs the note; requires `--force` to unlink live `note_todo` relations before soft-deleting). `y note update` now accepts `--front-matter` to re-parse and replace the stored YAML front-matter from the file at `content_key`.
- **Finance `topics` sub-tab** — NoteList's finance tab gains a fourth `topics` sub-tab alongside `notes` / `weekly` / `tickers`, persisted via `noteListFinanceSubTab`.
- **Skills tab in NoteList (2045)** — new top-level Skills tab with search, backed by a new `GET /api/file/skills` endpoint that lists `~/.claude/skills/`.
- **Front-matter preview card in FileViewer (2046)** — markdown files with YAML front-matter render a collapsible card above the body, with the raw front-matter still toggleable.
- **Risky positions toggle in FinanceViewer (2028)** — FinanceViewer adds a switch to hide/show high-risk holdings in the balance sheet view.
- **ReminderList sidebar (2048 / 2049 / 2057)** — full-featured reminder panel in the sidebar with create/edit/cancel, sort by trigger time, and filtering.
- **`y telegram` CLI (2047)** — new `y telegram send` / `click` subcommands + matching `POST /api/telegram/{send,click}` endpoints; worker telegram code refactored into `storage/service/telegram.py` and shared with the CLI.
- **Todo mark-all-as-read (2060)** — bulk "mark all read" action in TodoList with a new repo/service/controller path; complements the existing per-todo toggle.
- **Editable trace todo detail (2058)** — TraceTodoDetail rewritten with full inline edit for status / priority / due / tags / description / progress; shared between TraceView (editable) and ShareTraceView (read-only). Textareas now expand and autosize robustly for longer description / progress edits. Extends the 0.5.12 inline-progress edit (1995).
- **LinkList sidebar time filter (2053)** — time-range filter chips on the link sidebar, matching the unified `--on/--from/--to` semantics.
- **Unified `y ... list` time filter flags** — canonical `--on / --from / --to` plus prefixed `--created-* / --updated-*` overrides on every list CLI (todo, note, chat, link, calendar, reminder, email, rss, entity, routine) and the matching API controllers, with a shared `apply_time_filter` helper. Date `--to` is closed-day; datetime `--to` is half-open. Hard cut on old `--completed-*` / `--start` / `--end` / `--date` flags and link list's `today/yesterday/Nd` relative tokens. Web list views (LinkList, CalendarViewer) re-aligned to the new params (2061).
- **Gemini CLI backend** — new Gemini CLI agent backend with stream conversion, monitor/runner integration, bot and routine CLI wiring, docs, and headless-run handling.
- **Bot backend identity (2072 / 2074)** — chats now persist/display the selected bot name, bot configs carry an explicit backend field, and runner paths resolve resumed chats through the stored backend.
- **Codex tool detail rendering (2081)** — Codex stream conversion and chat/share message parsing now expose richer tool details in the UI.
- **Local file links in chat and FileViewer (2083)** — local file path references are parsed into clickable links across FileViewer and chat messages.
- **Bot config OpenRouter clearing** — `y bot update --clear-openrouter` clears OpenRouter settings from an existing bot config.
- **Inline bot routing + desktop popup refinement** — `/api/inline` now routes through each user's named `inline` bot, while the macOS desktop app has been converted to TS/React with a three-section popup, more reliable selection capture, and the new `⌘⌃Y` shortcut.
- **Image attachments for chat + telegram** — chat input, `y chat click`, `y telegram send`, and telegram/API controllers now accept uploaded images; backend launchers pass staged image paths through Claude/Codex/Gemini runners, pasted/attached images render in chat, and completed image chats clear the running state durably (2104).
- **OpenAI image provider** — `y image generate` can use an OpenAI-backed image provider in addition to the existing generation path.

### Changed
- **Release publishing config (2111)** — CLI packaging metadata and the publish workflow were refreshed for the next release path.
- **TodoContextMenu status options inlined (1994)** — status choices moved out of the "Status" submenu into an inline radio row at the top of the context menu, refining the 0.5.12 submenu version.
- **TodoContextMenu pin/unpin (2054)** — pin/unpin moved into the right-click menu; TodoList and TodoViewer route through the menu action.
- **Note sidebar drops the "Weekly" tab (2064)** — NoteList top-level Weekly tab removed; weekly notes still reachable through Finance → weekly.
- **Chat read/unread no longer bumps `updated_at` (2051)** — `set_chat_unread` / `mark_chats_read_by_trace` / `mark_latest_chat_unread_by_trace` switched to raw SQL so SQLAlchemy's `onupdate` doesn't bump the chat row, keeping the chat list order stable when toggling read state.
- **`y chat --bot` replaces `--backend`** — both interactive and one-shot chat CLI modes now select named bot configs instead of raw backend flags.
- **Todo read controls (2095 / 2101)** — Todo context menu now toggles read/unread based on current unread state, and TodoList adds select mode plus bulk mark-read via `POST /api/chat/trace/read_bulk`.

### Fixed
- **Telegram resume preserves `work_dir` (2011)** — `_handle_message` and `_handle_routed_message` now forward the chat's `work_dir` when re-queuing, so the worker resumes the existing claude-code session under the same cwd instead of falling back to the VM default.
- **Backend launch and resume reliability** — backend launch errors are persisted, resumed chats prefer their stored backend, flexible backend defaults are preserved, and Gemini headless runs are treated as trusted.
- **Codex blocker detection (2077)** — Codex monitor/runner handling better surfaces blocked sessions and tool events.
- **`y bot list -v` OpenRouter crash** — verbose bot listing no longer raises `UnboundLocalError` when OpenRouter config is absent.
- **Telegram image staging** — telegram image uploads are staged under Lambda `/tmp` and passed through the API send path reliably.

### Removed

## [0.5.12] - 2026-05-10

### Added
- **macOS desktop inline rewrites** — new Electron app under `desktop/` plus `POST /api/inline` endpoint (Claude Haiku 4.5): `Alt+Space` captures the current selection via AppleScript `Cmd+C`, an input window calls `/api/inline`, and the result is pasted back via `Cmd+V` or shown in a copy popover. Includes macOS Accessibility permission docs and in-app permission-error surfacing.
- **Finance tab in NoteList** — new top-level "Finance" tab with `notes` / `weekly` / `tickers` sub-tabs reading from `~/finance/`; `notes` uses access-time sort, `weekly` reverse-lex, `tickers` lex.
- **`FINANCE_MONTHLY_EXPENSE` config override (1993)** — `y beancount fire-progress` resolves `monthly_expense` with precedence `config.toml` → `position.json` → `fire_target.json` → default 5000, and reports the resolved source so the FIRE tab and weekly rebalance can share the value via `~/.y-agent/config.toml`.
- **Todo `completed_at` date filters (1998)** — `GET /api/todo/list` and `y todo list` accept `--completed-on` / `--completed-since` / `--completed-until` (local-tz `YYYY-MM-DD`) to scope completed todos to a single day or range.
- **Inline trace progress edit (1995)** — TraceView's todo progress field is now editable with a dirty-aware draft + Save flow; shared between TraceView and ShareTraceView via a new `TraceTodoDetail` component (read-only on the share view).

### Changed
- **TodoContextMenu status submenu (1994)** — status transitions consolidated into a single "Status" submenu with color-coded options and the current status disabled, replacing the per-status flat action list.

### Fixed

### Removed

## [0.5.11] - 2026-05-03

### Added
- **Recursive session tree alignment (1876)** — `chat.skill` column added, decoupled from `topic`; `chat.role` column dropped (root vs non-root now derives from `topic == 'manager'`). Badges, docs, and comments reframed around the new model.
- **`y notify` merged into top-level `y chat` (1890 / 1891)** — `y chat -m "..."` is now the default fire-and-forget dispatch; `y chat -i` opens the interactive REPL. `--topic` / `--skill` / `--chat-id` are independently optional; bare `y chat -m` creates an anonymous chat. API endpoint moved from `/api/notify` to `/api/chat/notify`.
- **`y chat list --trace-id <id>` (1899)** — list every chat in a trace, sorted chronologically; list response now includes `skill`.
- **TraceView waterfall grouped by skill** — per-session waterfall layout; `desc` rendered as markdown in TraceView and ShareTraceView.
- **Todo read/unread tracking (1882)** — right-click context menu to toggle read/unread; sidebar badge integration.
- **Topic singleton enforcement (1888)** — repository-level guard ensures one active chat per topic; Telegram and notify paths honor it.
- **ChatList items show `skill` instead of `backend` (1903)** — backend remains in chat detail.
- **`y image` CLI** — image generation and tinify sub-commands.
- **`y fetch` CLI (1961)** — new top-level `y fetch` command group with `get` / `click` subcommands and bilibili / oxylabs / youtube fetchers.
- **Routine system (1910)** — `routine` entity + repo/service, REST controller, `y routine` CLI (`add` / `list` / `get` / `update` / `enable` / `disable` / `delete` / `run`), admin Lambda scheduler wired up via EventBridge, and a web `RoutineList` panel with sidebar handoff to the chat list.
- **Landing page redesign (1947)** — dedicated `Landing` component with hero image and demo trace matching README, extracted `GoogleSignInButton`, `DocsView` with sidebar + TOC, `getting-started` doc, and `scripts/build-docs.sh` integrated into web deploy.
- **Avatar / user menu (1948)** — `UserMenu` + `UserInfoModal` replace the inline avatar button in ActivityBar.
- **CodeMirror 6 FileViewer (1933)** — FileViewer rewritten on CodeMirror 6 with language detection and a Solarized theme, plus follow-ups for save concurrency, scroll restoration, and cursor jump.
- **Telegram DM smart routing (1938 / 1939)** — DM messages auto-route to the right topic chat; todo references inside a DM resolve to the topic that owns the todo.
- **Cross-device activity bar order (1930)** — new `user_preference` entity + REST controller; `useUserPreference` syncs ActivityBar layout across devices.
- **FileTree upload (1927)** — drag-and-drop and click-to-upload directly in FileTree.
- **Sidebar filter unification (1923)** — shared filter state between todo and chat lists, with repo-level filtering.
- **Sidebar `running` filter (1926)** — ChatList exposes a "running" filter chip.
- **Click-to-reload chat (1925)** — re-clicking the selected chat re-fetches it.
- **`y pdf` CLI (1924)** — PDF parsing skill + CLI command group.
- **Todo priority submenu (1943)** + **viewport-aware context menu flip (1944)** + **mark-as-read on top of context menu (1922)** — TodoContextMenu polish pass.
- **Todo long-press on touch (1976)** — TodoList opens the context menu on a 500ms long-press on touch devices, with movement/cancel guards so a tap still selects the todo.
- **Sidebar sort (1921)** — repo-level ordering for the sidebar todo list.
- **Blog tab in NoteList (1929)** — separate tab for blog-tagged pages.
- **Chat header skill label (1928)** — chat header shows the skill name.
- README: Architecture section with ASCII session-tree diagram; dev/plan/impl/review skill-per-task example; demo image bumped to v4 with trace URL refresh; copy simplified (1941).

### Changed
- **Manager-topic callback rule made explicit (1887)** — API rejects callbacks aimed at root topics (root sessions are conversations, not function calls).
- **Trace propagation made permissive (1886)** — MessageBubble accepts inherited `trace_id` even when the participant chat predates the trace.
- **API restructure (1891)** — notify endpoints folded into `api/controller/chat.py`; `controller/notify.py` deleted.
- Worker `run_chat` signature: `role` argument removed; skill defaulted from topic when not explicitly set.
- **`y image tinify` writes `<stem>.min<ext>` by default** — original is preserved; `-i/--in-place` restores the old overwrite behavior.
- **API keys loaded from `~/.y-agent/config.toml`** — `y image generate` / `tinify` and `y beancount alphavantage` read `GOOGLE_API_KEY` / `TINIFY_API_KEY` / `ALPHAVANTAGE_API_KEY` from the central config instead of an implicit `.env`.
- **Shared `migration/` across worktrees (1932)** — `worktree/post-create.sh` symlinks `migration` to the main repo so SQL written in a worktree survives `wt rm`.
- **`y dev wt rm` made idempotent (1934)** — safe to re-run when residual state lingers.
- **Link download consolidated into `y fetch get` (1965)** — fetch path handles link download with dry-run support; worker downloaders pruned (`httpx.py` / `oxylabs.py` removed, `router.py` simplified, `link/download.py` retired).
- **README + docs restructure (1959)** — README slimmed down; `docs/capabilities.md`, `docs/cli.md`, `docs/self-host.md` split out for self-host details. Internal `lambda-detached-mode.md` doc dropped from the repo.

### Fixed
- **Telegram routing tightened (worker)** — `_resolve_telegram_target` only DMs the `manager` topic; non-root topics without a `tg_topic` binding no longer fall back to DM.
- **Routine see-chats handoff** — left-side click no longer clears the right-side ChatList's trace filter.
- **ShareTraceView TOC + mobile polish (1958 / 1962)** — TOC scroll behavior, centering layout, and mobile overflow fixes on the public share page.

## [0.5.10] - 2026-04-26

### Added
- **RSS subscription pipeline** — `y rss` CLI, admin-side scheduling, worker scrape with two-stage fetch, unified S3 storage for feed content, and a web feed viewer
- **Entity (knowledge graph)** — new entity table plus note and rss relations, frontend sidebar integration
- **Entity ↔ Link relations** — entity-link relation table; entity viewer lists associated links
- **Shareable trace pages with password protection**
- `y trace unshare` — CLI + UI + backend delete for shared traces
- Link `published_at` extracted during scrape; link list shows title + URL; internal link-click navigation
- Full-path breadcrumbs in the file viewer
- Unified link viewer (centered layout in `links/` markdown files)
- RSS feed fail cooldown and dedup
- **Activity bar overhaul (1848 / 1850 / 1855)** — dedicated reminder slot, unified active/icon styling, reorder, todo checkbox icon
- **Finance F.I.R.E. progress tab (1858 / 1860)** — `y beancount fire-progress` CLI + frontend tab
- **Activity source label (1844)** — surfaces which downloader produced an activity

### Changed
- Immutable `trace_id` — align notify/steer on a single trace identifier
- Restore S3 as backing store for link content (supersedes the 0.5.9 local-filesystem attempt)
- **RSS via oxylabs (1843 / 1845 / 1849 / 1851)** — OpenAI and WeChat feeds now scrape through oxylabs; every RSS item gets an activity row; OpenAI skipped from direct download path
- Finance panel cleanup (1853)

### Fixed
- Share popover bug (1806)
- Note pages workdir resolution
- RSS EventBridge schedule type (`Schedule`, not `ScheduleV2`)
- **Codex resume bug (1834)** — session resume now picks up the right offset
- Activity bar reorder edge cases (1850)

### Removed
- Stale root `todo.md`

## [0.5.9] - 2026-04-19

### Added
- **Note system** — `note` entity + `note_todo_relation`, `content_key` file pointer with front-matter JSON, Notes sidebar panel with Journals/Pages tabs, year/month filters, pages atime display, refresh button
- **Reminder system** — entity, API, admin scheduler, and `y reminder` CLI
- **Steer (mid-conversation messages)** — send user messages to a running Claude Code session; works in detach mode via `tail -f` stdin pipe
- `y chat stop` CLI command
- Auto-restart DM session when context usage exceeds 50% or turn count exceeds 50 (detached path included)
- Chat status + unread tracking with frontend filters; auto-mark-as-read on SSE fetch
- FileViewer edit mode with syntax highlighting, line numbers, and unsaved-edits preview
- Global `~/.y-agent/config.toml` replaces scattered `.env` files
- Notify 400 errors now include actionable hints
- Concurrent DM handling; rejection of DM notify callbacks

### Changed
- `skill` field split into `role (manager/worker) + topic`; skill-manager renamed to `hr`, dev-manager to `cto`
- Replaced S3 with local filesystem for link content storage (reverted in 0.5.10)
- Chat initial load uses REST snapshot instead of SSE replay
- Interrupt watchdog thread added for immediate stop during LLM wait
- Claude `-p` uses `--tools` allowlist (disallows `AskUserQuestion` / `EnterPlanMode`)

### Removed
- AskUserQuestion / EnterPlanMode / WebSearch / WebFetch / Agent display code from MessageBubble
- Auto-ack and Telegram notification on DM session restart

### Fixed
- Steer detach variable ordering, Lambda handoff dedup, result wait window
- Lease release for cancelled tasks before SQS continuation
- Stale-chat overwrite in notify after `append_message`

## [0.5.8] - 2026-04-12

### Added
- **Codex CLI as a second coding backend** — `y notify --backend codex|claude_code`, backend field surfaced in chat detail/list/trace APIs
- **Lambda worker detached process management** with event loop; SSH connection pool for monitoring detached processes
- **Context usage telemetry** — token usage displayed on chat sessions, detailed tooltip breakdown, auto-restart DM session over 50% context or 50 turns
- Todo pin/unpin, backend pagination + search, right-click context menu
- Worktree lifecycle management — todo linkage, server state tracking, GC
- Command palette (⌘K)
- Calendar auto-scroll to current time + smart week persistence
- Google Analytics on the web frontend
- Bilibili subtitle download

### Changed
- Normalized `api_type` to `claude_code` (underscore), display consolidated in bot selector

### Removed
- Agent loop, codex backend loop, and local subprocess runner — claude_code/codex subprocesses are the only execution paths

### Fixed
- Lambda continuation when tail tasks are already reaped; lease release on pause
- Detached mode routing, tail leak, offset save on deadline
- Relative markdown link resolution in chat view
- Codex tool call display: strip shell wrapper, match results

## [0.5.7] - 2026-04-05

### Added
- **Personal Information Hub (Phase 1)** — link download/archiving via SSH, Twitter/X post + article support
- Link preview panel with markdown content fetching; raw/preview toggle in FileViewer
- "Add to link" button for `pages/` files in FileViewer
- Desktop header bar with panel toggles; bottom terminal panel
- Activity-level `download_status` for URLs with query parameters
- `FETCHER_URL` and `Y_AGENT_S3_BUCKET` surfaced as SAM parameters
- **ID Convention** section added to CLAUDE.md

### Changed
- Link relations use `activity_id` instead of `link_id`; S3 upload moved to worker
- Activity bar reorder — terminal first, then todo and links
- Link viewer turned into a sidebar mode with FileViewer preview

### Fixed
- DM callback resolves to the latest session instead of stale `from_chat`
- Balance-sheet date filter made cumulative, not period-only
- Finance API maps remote command failures to 502 instead of 500

## [0.5.6] - 2026-03-29

### Added
- **Shareable trace pages** — todo trace waterfall + chat viewer, TOC navigation, trace prefix badges on user messages, unified badge color/style system
- Navigate to a trace page from `#id` clicks in todo / chat / trace lists
- Collapsible tablet panels — chat list, TOC, ChatToc, scroll-to-bottom
- `y dev commit` supports a dynamic target branch
- **Telegram DM callback short-circuit** at API layer — replies without invoking the LLM
- Portfolio tracker for finance
- AskUserQuestion tool display in ChatView
- Diff viewer scrollbar change markers; per-file discard improvements in git panel

### Changed
- Unified todo status management; `completed_at` cleared on deactivate
- Simplified notify flow; `send_chat_message` moved to service layer
- Removed `channel_id` from chat in favor of skill-based Telegram routing
- Base font size bumped to 110%
- TraceView drops inline messages; skill labels clickable to open the chat

### Fixed
- ShareTraceView defaults to earliest chat; mobile waterfall shows only start/end labels
- Trace participant resolution: prefer participant chat_id, then skill lookup, then create new
- `work_dir` validation on resume
- NotifyResponse `trace_id` made optional (prevents 500s)

## [0.5.5] - 2026-03-22

### Added
- **Trace system (phase 1)** — `trace_id` as a first-class concept across notify / chat / worker, TraceView with waterfall + messages, mobile trace list, trace-id badges with copy
- **Notify hub** — default skill is DM, trace/from meta line on notify messages, Telegram push routed to the target skill's topic, notify supports `chat_id` for callback/resume
- **EC2 auto-wake** with `last_up` tracking and `ssh_exec` integration — replaces Sprites VM runner
- **Telegram session management** — `/clear` command, forum topic support
- Chat search with a dedicated `search_text` column
- DevViewer, process summary, ChatView TOC, todo history, inline skill content

### Changed
- Trace context passed via env vars instead of message content
- Trace decoupled from notify — participants registered in `run_chat`
- One trace segment per message round (simplified segmentation)
- Dev workflow: remove `chat dev`, add commit flag, use registry in hooks
- Replace `sleep(10)` with an SSH connectivity check after EC2 wake

### Fixed
- `wt rm` leaving residual directories under `code/`
- Notify user-id propagation; CLI reinstall quirks; process leak in monitor
- TOC jump, notify prefix, DiffViewer full-file rendering

## [0.5.4] - 2026-03-15

### Added
- **`y dev` commands with worktree support + todo-linked sessions**, plan and implement modes
- Auto commit and PR submission after dev chat completes; worktree post-create symlink script
- **Telegram bot** — webhook with secret verification, bind/unbind, reply post-hook, markdown → HTML conversion
- Telegram photo support — download, store as base64, materialize on target machine for Claude Code
- **Kanban board view** with drag-and-drop; due date display; search filter
- Git panel with diff viewer (`@pierre/diffs`) and per-file discard
- Chat search + get CLI commands
- Terminal `clear` command + `Ctrl+L` shortcut
- Mobile VM/dir buttons, `y image splice` command
- GitHub secrets helper script

### Changed
- Bumped minimum Python to 3.11
- Post-completion hooks (commit/PR, plan save) moved from CLI to worker
- File directory follows chat selection; VM selector + dir toggle moved to left activity bar
- Permission system removed — simplified CLI chat with a streaming client
- Clear chat when VM changes instead of disabling the selector

### Removed
- Public `/set-webhook` endpoint (security)

### Fixed
- Markdown table placeholder bug in Telegram HTML converter
- TodoDetail modal ergonomics — remove close button, auto-size textareas, cap history scroll

## [0.5.3] - 2026-03-08

### Added
- **Finance** — beancount balance sheet and income statement
- **Investment portfolio management** — market data, holdings, position tracking, investment plan
- **Email management** with Gmail sync
- **Link management** with Chrome bookmark sync
- **Web terminal** feature
- Markdown preview and enhanced file search in the web UI

### Removed
- **Sprites VM** support — replaced by EC2 + SSH architecture

### Fixed
- Batch link sync duplicate timestamp collision within the same batch
- Batch link sync switched to bulk queries (removes per-item lookups)
- App file detection uses `endsWith` to support `apps/` subdirectory

## [0.5.2] - 2026-03-01

### Added
- File upload endpoint and upload button in FileTree; loading states for move/upload
- `Y_AGENT_TIMEZONE` env var for calendar timezone-aware filtering
- Claude Code history import with incremental sync (skip unchanged files via mtime)
- Headless login (`--token`, `--no-browser`)
- Clickable file paths in chat messages to open in the file editor
- `/cle` alias for the clear command
- VPC configuration for Lambda to reach RDS

### Changed
- **CLI `todo` and `calendar` commands use the API** instead of direct DB access
- Switched from `psycopg2` to `psycopg` v3
- Timezone conversion moved from server to CLI side
- API entrypoint renamed `main.py` → `app.py`; port 8001
- `.env` loaded consistently from `Y_AGENT_HOME`
- Chat list refresh, work_dir display, and todo sorting improvements
- Don't steal input focus when the user has text selected

### Fixed
- Todo list sort order for completed and unfiltered views
- Treat empty `due_date` as NULL in todo sort

## [0.5.1] - 2026-02-22

### Added
- **Todo system** — full-stack CRUD, TodoViewer with inline expanded rows, ESC to close, completed filter tab
- **Calendar event management** across the full stack, with current-time ticker
- **SSH exec tool** (paramiko-based) — subprocess stdout limit fix
- **Claude Code worker backend** with session resume support
- **Branch preview deployments** — per-branch SAM stacks, git tags, `list-previews` script
- File upload staging, work_dir tracking + mismatch handling
- File tree refresh, locate-in-tree / copy-path, VSCode excludes for file filtering
- File search powered by `git ls-files` (respects `.gitignore`), wrap-around navigation
- 3-level message filtering (process/detail toggle buttons)
- Landing page with demo and sign-in; share copy feedback
- Right-click context menu (copy path, skip non-printable entries)
- Text wrapping in tool-call displays; running-cursor indicator
- `selected_message_id` field on Chat for message tree branching
- VM selector always visible, even with a single default VM
- Git worktree setup guide in CLAUDE.md
- Auto-resize textarea for mobile chat input; larger touch targets on mobile

### Changed
- Timestamps standardized to UTC ISO 8601 with `unix_timestamp` fields
- Chat layout preferences persisted in localStorage
- Sidebar hamburger replaced with a folder icon showing the work directory
- Input bar hidden during run; always pinned to bottom
- Logo click resets selected chat
- Skip SAM deploy for web-only changes; skip deploy workflow for markdown-only changes

### Removed
- Preview GitHub Actions workflows (now deploy locally)

### Fixed
- CloudFront CNAME error when DomainName is empty
- IME composition triggering message submit on Enter
- Share button clipboard copy on Safari
- Mobile paste, mobile chat-list drawer visibility
- Process interruption: `kill()` for local, `channel.close()` for SSH
- Horizontal overflow in chat view and code blocks
- Calendar `todo_id` type switched from int FK to string external ID

## [0.5.0] - 2026-02-15

### Added
- **Web UI**: Full React web frontend with Solarized theme, markdown rendering, and CLI-style messages
- **Serverless backend**: AWS SAM-based API (Lambda) and Celery task queue worker
- **Google OAuth authentication** for multi-user support
- **Agent package**: Autonomous tool-use loop with `LoopResult` and unified CLI/worker runners
- **Skill discovery**: Auto-detect and load agent skills
- **Remote VM execution** via Sprites API backend with configurable `VmBackend` parameter
- **Chat sharing**: Public share view with DB-backed deduplication and `/share/:shareId` route
- **Tool approval system**: Per-tool-call approval modal, auto-approve toggle, deny-with-message, and tool status display
- **Chat interrupt/stop** functionality across full stack (CLI, API, and web)
- **SQLite local storage** and D1 export command
- **Intent analyzer** for smart routing and dependency cleanup
- **One-off prompt mode** for non-interactive usage
- **Responsive mobile UI**: Hamburger menu sidebar, dvh viewport units, zoom prevention on input focus
- **Running cursor indicator** in message list during agent execution
- **User isolation**: `user_id` support in bot config for multi-user environments
- Perplexity links display support
- GitHub link icon in Header and ShareView

### Changed
- **Project renamed** to y-agent
- **Major restructure**: Multi-package workspace with `cli`, `storage`, `admin`, `api`, `agent`, and `worker` packages
- Replaced DynamoDB cache with DB-backed chat state and Celery task queue
- Consolidated API routes under `/api` prefix
- Refactored user management and service layer abstractions
- Refactored tool approval flow with separate rejected/cancelled backfill modes
- Refactored `MessageList` into shared component with improved tool display
- Improved web deployment pipeline with SWR replacing manual polling
- Auto-allow read-only bash commands for smoother agent experience
- Moved Google sign-in button from header to chat view landing page
- Made header logo clickable to start new chat

### Removed
- MCP daemon and deprecated features
- VPC config from Lambda functions (simplified networking)

## [0.4.0] - 2025-06-09

### Added
- Cloudflare D1 storage integration as a new storage_type option
- Chat import command for migrating between storage types
- Enhanced Message model with parent_id field for message relationships
- Enhanced Chat model with new fields for content tracking and message selection
- Documentation for Cloudflare D1 setup and usage

### Changed
- Replaced Cloudflare KV/R2 storage with more robust Cloudflare D1 database solution
- Updated repository factory to support D1 database
- Refactored chat service HTML generation for better TOC integration
- Improved list_chats to support more advanced filtering options

### Removed
- Cloudflare Worker backup functionality (replaced by D1's built-in reliability)
- Legacy Cloudflare KV/R2 storage implementation

## [0.3.13] - 2025-03-25

### Added
- Cloudflare storage integration for chat data with KV and R2 support
- MCP daemon for persistent MCP server connections between sessions
- Prompt configuration management system with customizable prompts
- Asynchronous repository operations for improved performance
- Repository factory pattern for flexible storage selection
- Cloudflare worker script for automated backups
- Detailed documentation for new features

### Changed
- Refactored chat repository into modular structure
- Updated chat manager to support async repository operations
- Enhanced message models with MCP tool execution information
- Improved logging with loguru integration
- Updated system architecture documentation
- Optimized display manager for tool execution representation

## [0.3.10] - 2025-02-25

### Added
- Topia Orchestration Provider support
- Memory bank documentation structure
- Project rules documentation (.clinerules)
- Immediate chat ID generation for better session management
- New utility function for ID generation

### Changed
- Updated default model from claude-3.5-sonnet to claude-3.7-sonnet
- Improved README with new features and demo visuals
- Enhanced display manager to better handle structured content
- Updated chat service to support pre-generated chat IDs

## [0.3.7] - 2025-02-13

### Changed
- Use bot name as provider if not provider info

## [0.3.6] - 2025-02-13

### Fixed
- Fixed reasoning content output

## [0.3.5] - 2025-02-13

### Fixed
- Fixed bot config print_speed

## [0.3.4] - 2025-02-13

### Fixed
- Fixed infinite recursion bug in bot configuration service when ensuring default config exists

## [0.3.3] - 2025-02-12

### Changed
- Refactored MCP server configuration system
- Renamed mcp_setting package to mcp_server for better clarity
- Simplified MCP server configuration structure

## [0.3.2] - 2025-02-11

### Added
- New visual documentation with interactive chat and multiple bot screenshots

### Changed
- Refactored ChatApp initialization to use BotConfig for better configuration management
- Improved README documentation with visual examples

## [0.3.1] - 2025-02-11

### Changed
- Modified bot configuration defaults handling for better flexibility

## [0.3.0] - 2025-02-11

### Added
- Bot configuration system
- MCP server settings integration with bot configs
- New CLI commands for managing bot configurations (`bot add`, `bot list`, `bot delete`)
- Improved chat list filtering by model and provider
- Dynamic terminal width handling for better display

### Changed
- Major project restructuring with dedicated packages for bot, chat, and CLI components
- Moved CLI components to dedicated cli package
- Updated configuration system to use bot configs
- Improved error handling and user feedback
- Enhanced system prompt with current time

## [0.2.5] - 2025-02-08

### Added
- Smooth output print with rate-limited streaming (30 chars/sec)

## [0.2.4] - 2025-02-08

### Fixed
- Fix list -k error
- Fix scrolling error using vertical_overflow="visible"

## [0.2.3] - 2025-02-06

### Added
- Support deepseek-r1 reasoning content
- Add model, provider info

## [0.2.2] - 2025-02-06

### Fixed
- Prevent saving system message

## [0.2.0] - 2025-02-06

### Added
- Add MCP client support for integrating with Model Context Protocol servers
- Add cache_control for prompt caching

## [0.1.1] - 2025-02-05

### Fixed
- Fix fcntl compatible issue

### Added
- Support copy command when chat: use 0 for entire message, 1-n for specific code blocks
- Support OpenRouter indexed db file import
